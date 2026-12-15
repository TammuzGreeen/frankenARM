#!/usr/bin/env python3
"""Two-hour cleanup of UARM sources, only behind a held ZFS snapshot.

CLEANUP_ENABLE_DELETE=0 (default): audit only, no spool writes, no network, no
deletion; unchanged fail-closed behaviour. With CLEANUP_ENABLE_DELETE=1 a row
that is past the 7,200 s delay is processed by a state machine:
  1 request  -> spool/requests/<id>.json (client writes)
  2 held     <- spool/proofs/<id>.json (root host script: snapshot + zfs hold)
  3 verify the file INSIDE the read-only .zfs/snapshot view (size + SHA-256)
  4 recheck  -> spool/rechecks/<id>.json (fresh challenge)
  5 confirm  <- spool/confirmations/<id>.json (host script re-checked the hold,
                HMAC-signed with a key this container never sees)
  6 delete-v2 over SSH; the UARM helper re-verifies everything before unlinking.
Any missing/stale/mismatching step retains the source.
"""
import argparse
import hashlib
import json
import re
import secrets
import subprocess
import sqlite3
import stat
import sys
import os
import time

RETENTION_SECONDS = 7200
CATEGORIES = {"movies", "tv", "music", "audiobooks"}
CONFIRMATION_MAX_AGE = 600  # helper accepts 900 s; request fresh well before
SNAP_RE = re.compile(r"^uarm-cleanup-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")
ID_RE = re.compile(r"^[0-9a-f]{32}$")
DEFAULT_LAYOUT = {
    "movies": {"snap_root": "/snap/video", "subdir": "movies"},
    "tv": {"snap_root": "/snap/video", "subdir": "tv"},
    "music": {"snap_root": "/snap/music", "subdir": ""},
    "audiobooks": {"snap_root": "/snap/audiobooks", "subdir": ""},
}


def sha256_stable(path):
    """Hash a regular destination file and reject replacement/mutation while reading."""
    before = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("destination is not a regular file")
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("destination changed before hashing")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    current = os.stat(path, follow_symlinks=False)
    identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if identity(before) != identity(after) or identity(after) != identity(current):
        raise ValueError("destination changed during hashing")
    return after, digest.hexdigest()


def eligible_rows(db):
    """Yield the existing puller ledger's transfer rows, including confirmation time."""
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            """SELECT t.category, t.relative_path, t.source_size,
                      t.source_mtime_ns, t.target_path, t.checksum, t.confirmed_at
               FROM transferred AS t
               LEFT JOIN uarm_cleanup_client_history AS c
                 ON c.category=t.category AND c.relative_path=t.relative_path
               WHERE c.category IS NULL"""
        )
        # Release the read transaction before any history writes. SQLite's
        # rollback-journal reader lock otherwise blocks our own commits.
        materialized = rows.fetchall()
    finally:
        connection.close()
    yield from materialized


def confirmation_epoch(value):
    # SQLite's legacy ledger stores UTC ISO-8601 timestamps.
    from datetime import datetime, timezone
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def validate_transfer(row, now, verify_destination=True):
    relative = row["relative_path"]
    parts = relative.split("/")
    if (row["category"] not in CATEGORIES or not parts or parts[0] != row["category"]
            or any(not p or p.startswith(".") or p in (".", "..") or "\\" in p for p in parts)):
        raise ValueError("invalid ledger path")
    if now < confirmation_epoch(row["confirmed_at"]) + RETENTION_SECONDS:
        return None
    if verify_destination:
        info, digest = sha256_stable(row["target_path"])
        if info.st_size != row["source_size"] or digest != row["checksum"]:
            raise ValueError("destination does not match verified transfer")
    return {
        "v": 1,
        "relative_path": relative,
        "size": row["source_size"],
        "mtime_ns": row["source_mtime_ns"],
        "sha256": row["checksum"],
    }


def request_delete(request, host, port, key, known_hosts, dry_run):
    """Compatibility entry point, fail-closed until protected commit exists.

    Do not add a boolean override, chmod, flock, read-only bind, or another hash
    as a substitute for enforced NAS-side protection. Those do not stop other
    writers replacing/modifying the last verified destination.
    """
    if dry_run:
        print("DRY-RUN eligible; source retained (no enforced NAS protection):",
              request["relative_path"])
        return None
    raise DestinationNotProtected(
        "NAS destination has no enforced immutable snapshot/retention backend; "
        "source retained; no delete-v1 sent")


class DestinationNotProtected(RuntimeError):
    """The available NAS configuration cannot guarantee a surviving copy."""


class Waiting(Exception):
    """A protected-cleanup step is not complete yet; the source is retained."""


def _read_json(path, limit=16384):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        data = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise ValueError("file too large")
    return json.loads(data)


def _write_json_atomic(directory, name, document):
    tmp = os.path.join(directory, f".{name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w") as stream:
        json.dump(document, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, os.path.join(directory, name))


def _spool(args, name):
    path = os.path.join(args.spool, name)
    os.makedirs(path, exist_ok=True) if name in ("requests", "rechecks", "verified") else None
    return path


def find_request(args, row):
    """Newest outstanding request for this ledger row, or None."""
    directory = os.path.join(args.spool, "requests")
    best = None
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return None
    for name in names:
        if not name.endswith(".json") or not ID_RE.match(name[:-5]):
            continue
        try:
            doc = _read_json(os.path.join(directory, name))
        except (OSError, ValueError):
            continue
        if (doc.get("id") == name[:-5] and doc.get("category") == row["category"]
                and doc.get("relative_path") == row["relative_path"]
                and doc.get("sha256") == row["checksum"]
                and doc.get("size") == row["source_size"]):
            if best is None or doc.get("requested_at", 0) >= best.get("requested_at", 0):
                best = doc
    return best


def snapshot_file(args, row, snapshot_name):
    layout = args.layout[row["category"]]
    rest = row["relative_path"].split("/", 1)[1]
    if not SNAP_RE.match(snapshot_name):
        raise ValueError("invalid snapshot name in proof")
    parts = [layout["snap_root"], ".zfs", "snapshot", snapshot_name]
    if layout.get("subdir"):
        parts.append(layout["subdir"])
    return os.path.join(*parts, *rest.split("/"))


def check_proof_fields(doc, request, kind):
    for key in ("category", "relative_path", "size", "sha256"):
        if doc.get(key) != request.get(key):
            raise ValueError(f"{kind} does not match request ({key})")
    if doc.get("kind") != kind or doc.get("request_id") != request["id"]:
        raise ValueError(f"{kind} is for a different request")
    if doc.get("tag") != "uarm-cleanup":
        raise ValueError(f"{kind} names the wrong hold tag")


def ssh_delete(args, relative, size, mtime_ns, sha256, confirmation):
    payload = json.dumps({
        "v": 2, "relative_path": relative, "size": size, "mtime_ns": mtime_ns,
        "sha256": sha256, "proof": confirmation}).encode()
    command = [args.ssh_bin, "-i", args.key, "-p", str(args.port),
               "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", "StrictHostKeyChecking=yes",
               "-o", f"UserKnownHostsFile={args.known_hosts}",
               "-o", "ConnectTimeout=20", "-T", args.host, "delete-v2"]
    done = subprocess.run(command, input=payload, capture_output=True,
                          timeout=args.ssh_timeout, check=False)
    try:
        reply = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        reply = {}
    return done.returncode, reply


def _rotate_recheck(args, rid):
    _write_json_atomic(_spool(args, "rechecks"), rid + ".json",
                       {"v": 1, "request_id": rid, "challenge": secrets.token_hex(16)})


def advance(row, args, now):
    """One state-machine step for one eligible row. Returns a status string."""
    request_view = validate_transfer(row, now, verify_destination=False)
    if request_view is None:
        return "waiting:delay"
    request = find_request(args, row)
    if request is None:
        validate_transfer(row, now)  # independent destination hash first
        request = {"v": 1, "id": secrets.token_hex(16), "category": row["category"],
                   "relative_path": row["relative_path"], "size": row["source_size"],
                   "sha256": row["checksum"], "requested_at": int(now)}
        _write_json_atomic(_spool(args, "requests"), request["id"] + ".json", request)
        return "requested"
    rid = request["id"]
    try:
        held = _read_json(os.path.join(args.spool, "proofs", rid + ".json"))
    except FileNotFoundError:
        return "waiting:host-snapshot"
    if held.get("kind") == "rejected":
        raise ValueError("host script rejected the request: " + str(held.get("reason")))
    check_proof_fields(held, request, "held")
    marker = os.path.join(_spool(args, "verified"), rid + ".json")
    if not os.path.exists(marker):
        path = snapshot_file(args, row, held.get("snap_name", ""))
        info, digest = sha256_stable(path)
        if info.st_size != row["source_size"] or digest != row["checksum"]:
            raise ValueError("file inside the held snapshot does not match the ledger")
        _write_json_atomic(os.path.dirname(marker), rid + ".json",
                           {"snap_name": held["snap_name"], "verified_at": int(now)})
    else:
        if _read_json(marker).get("snap_name") != held.get("snap_name"):
            raise ValueError("snapshot changed after verification")
    recheck_path = os.path.join(_spool(args, "rechecks"), rid + ".json")
    try:
        recheck = _read_json(recheck_path)
    except FileNotFoundError:
        recheck = None
    confirmation = None
    if recheck is not None:
        try:
            confirmation = _read_json(os.path.join(args.spool, "confirmations", rid + ".json"))
        except FileNotFoundError:
            confirmation = None
    fresh = (confirmation is not None and confirmation.get("challenge") == recheck["challenge"]
             and 0 <= now - int(confirmation.get("issued_at", 0)) <= CONFIRMATION_MAX_AGE)
    if not fresh:
        stale = (confirmation is not None and recheck is not None
                 and confirmation.get("challenge") == recheck["challenge"])
        if recheck is None or stale:
            # No recheck yet, or its confirmation aged out: ask the host again.
            _rotate_recheck(args, rid)
            return "recheck-requested"
        return "waiting:host-recheck"
    check_proof_fields(confirmation, request, "confirmation")
    if confirmation.get("snapshot", "").split("@")[-1] != held["snap_name"]:
        raise ValueError("confirmation names a different snapshot")
    code, reply = ssh_delete(args, row["relative_path"], row["source_size"],
                             row["source_mtime_ns"], row["checksum"], confirmation)
    status = reply.get("status")
    if code == 0 and status in ("deleted", "already_missing"):
        with sqlite3.connect(args.db) as db:
            db.execute("INSERT OR REPLACE INTO uarm_cleanup_client_history VALUES (?,?,?,?)",
                       (row["category"], row["relative_path"], status,
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))))
        return status
    _rotate_recheck(args, rid)  # a consumed/expired confirmation is never resent
    raise RuntimeError(f"helper refused: {reply.get('reason') or reply.get('error') or code}")


def run(args, now=None):
    now = time.time() if now is None else now
    os.makedirs(os.path.dirname(os.path.abspath(args.db)), exist_ok=True)
    with sqlite3.connect(args.db) as db:
        # Either worker may start first against an empty persistent volume.
        # Match the puller's schema; never replace or reset existing rows.
        db.execute("""CREATE TABLE IF NOT EXISTS transferred (
            category TEXT NOT NULL, relative_path TEXT NOT NULL,
            source_size INTEGER NOT NULL, source_mtime_ns INTEGER NOT NULL,
            target_path TEXT NOT NULL, checksum TEXT NOT NULL,
            confirmed_at TEXT NOT NULL,
            PRIMARY KEY(category, relative_path))""")
        db.execute("""CREATE TABLE IF NOT EXISTS uarm_cleanup_client_history (
            category TEXT NOT NULL, relative_path TEXT NOT NULL,
            status TEXT NOT NULL, completed_at TEXT NOT NULL,
            PRIMARY KEY(category, relative_path))""")
    for row in eligible_rows(args.db):
        try:
            if getattr(args, "enable_delete", False) and not args.dry_run:
                outcome = advance(row, args, now)
                print("cleanup:", row["relative_path"], outcome, flush=True)
                continue
            request = validate_transfer(row, now)
            if request is None:
                continue
            result = request_delete(request, args.host, args.port, args.key,
                                    args.known_hosts, args.dry_run)
            # No completion record: an audit/skip is never evidence of deletion.
            if result is not None:
                raise RuntimeError("unexpected deletion result from audit-only client")
        except DestinationNotProtected as error:
            print("cleanup skipped:", row["relative_path"], str(error), file=sys.stderr)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            print("cleanup deferred:", row["relative_path"], str(error), file=sys.stderr)


def build_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    env = os.environ.get
    parser.add_argument("--db", required=True, help="persistent puller SQLite ledger")
    parser.add_argument("--host", default=env("CLEANUP_HOST", "media-cleaner@203.0.113.10"))
    parser.add_argument("--port", type=int, default=int(env("CLEANUP_PORT", "22")))
    parser.add_argument("--key", default=env("CLEANUP_KEY", "/ssh/id_ed25519"))
    parser.add_argument("--known-hosts", default=env("CLEANUP_KNOWN_HOSTS", "/ssh/known_hosts"))
    parser.add_argument("--ssh-bin", default=env("CLEANUP_SSH_BIN", "ssh"))
    parser.add_argument("--ssh-timeout", type=int, default=int(env("CLEANUP_SSH_TIMEOUT", "900")))
    parser.add_argument("--spool", default=env("CLEANUP_SPOOL", "/spool"))
    parser.add_argument("--layout", default=env("CLEANUP_LAYOUT", ""),
                        help="JSON: category -> {snap_root, subdir}")
    parser.add_argument("--enable-delete", action="store_true",
                        default=env("CLEANUP_ENABLE_DELETE", "0") == "1")
    parser.add_argument("--interval", type=int, default=int(env("CLEANUP_INTERVAL_SECONDS", "120")))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    args.layout = json.loads(args.layout) if args.layout else DEFAULT_LAYOUT
    # Deletion exists only behind the explicit flag; without it: audit only.
    args.dry_run = not args.enable_delete
    return args


def main():
    args = build_args()
    while True:
        run(args)
        if args.once:
            return 0
        time.sleep(max(args.interval, 1))


if __name__ == "__main__":
    raise SystemExit(main())
