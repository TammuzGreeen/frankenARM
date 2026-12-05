#!/usr/bin/env python3
"""TrueNAS host script (root cron job): ZFS snapshot + hold for UARM cleanup.

Container <-> script hand-off through a spool directory:
  requests/<id>.json      written by the cleanup container (UNTRUSTED input)
  proofs/<id>.json        written here: snapshot taken + held + file verified inside it
  rechecks/<id>.json      written by the container: fresh challenge
  confirmations/<id>.json written here: hold re-checked now, HMAC-signed for the UARM helper

This script NEVER releases a hold and never destroys a snapshot. Releasing holds
is a documented manual step. A missing/failed step writes nothing usable, so the
source on UARM is retained.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time

TAG = "uarm-cleanup"
CATEGORIES = ("movies", "tv", "music", "audiobooks")
ID_RE = re.compile(r"^[0-9a-f]{32}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def log(message):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), message, flush=True)


def canonical(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def sign(key, body):
    body = {k: v for k, v in body.items() if k != "mac"}
    return hmac.new(key, canonical(body), hashlib.sha256).hexdigest()


def read_json(path, limit=16384):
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


def write_json(directory, name, document):
    tmp = os.path.join(directory, f".{name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w") as stream:
        json.dump(document, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, os.path.join(directory, name))


def sha256_file(path):
    before = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("not a regular file")
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("file replaced before hashing")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    key = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if key(before) != key(after):
        raise ValueError("file changed while hashing")
    return after.st_size, digest.hexdigest()


class Zfs:
    def __init__(self, binary):
        self.binary = binary

    def call(self, *args):
        done = subprocess.run([self.binary, *args], capture_output=True, text=True,
                              timeout=300, check=False)
        if done.returncode:
            raise RuntimeError(f"zfs {args[0]} failed: {done.stderr.strip()[:200]}")
        return done.stdout

    def filesystems(self):
        rows = []
        for line in self.call("list", "-H", "-t", "filesystem", "-o", "name,mountpoint").splitlines():
            name, mountpoint = line.split("\t")
            if mountpoint.startswith("/"):
                rows.append((name, mountpoint))
        return rows

    def snapshot(self, full):
        self.call("snapshot", full)

    def hold(self, full):
        self.call("hold", TAG, full)

    def has_hold(self, full):
        for line in self.call("holds", "-H", full).splitlines():
            fields = line.split("\t")
            if len(fields) >= 2 and fields[0] == full and fields[1] == TAG:
                return True
        return False

    def guid(self, full):
        return self.call("get", "-H", "-p", "-o", "value", "guid", full).strip()


def host_path(config, request):
    root = os.path.realpath(config["categories"][request["category"]])
    rest = request["relative_path"].split("/", 1)[1].split("/")
    current = root
    for part in rest:
        current = os.path.join(current, part)
        if stat.S_ISLNK(os.lstat(current).st_mode):
            raise ValueError("symlink in destination path")
    return current


def load_request(path, name):
    doc = read_json(path)
    if (not name.endswith(".json") or not ID_RE.match(name[:-5]) or not isinstance(doc, dict)
            or not {"v", "id", "category", "relative_path", "size", "sha256"} <= set(doc)
            or doc["v"] != 1 or doc["id"] != name[:-5] or doc["category"] not in CATEGORIES
            or type(doc["size"]) is not int or doc["size"] <= 0
            or not isinstance(doc["sha256"], str) or not DIGEST_RE.match(doc["sha256"])
            or not isinstance(doc["relative_path"], str)):
        raise ValueError("invalid request")
    parts = doc["relative_path"].split("/")
    if (parts[0] != doc["category"] or len(parts) < 2 or any(
            not p or p.startswith(".") or "\\" in p or any(ord(c) < 32 for c in p)
            for p in parts)):
        raise ValueError("invalid request path")
    return doc


def ensure_spool(config):
    spool = config["spool"]
    for name, client_writable in (("requests", True), ("rechecks", True),
                                  ("proofs", False), ("confirmations", False)):
        path = os.path.join(spool, name)
        os.makedirs(path, exist_ok=True)
        if client_writable:
            if os.geteuid() == 0:
                os.chown(path, config["client_uid"], config["client_gid"])
            os.chmod(path, 0o770 if os.geteuid() == 0 else 0o700)
        else:
            os.chmod(path, 0o755)
    return spool


def load_key(config):
    info = os.stat(config["key_file"], follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
        raise RuntimeError("HMAC key must be a regular file owned by this user, mode 0600")
    with open(config["key_file"], "rb") as stream:
        key = stream.read().strip()
    if len(key) < 32:
        raise RuntimeError("HMAC key too short")
    return key


def dataset_for(zfs, path):
    best = None
    for name, mountpoint in zfs.filesystems():
        mount = os.path.realpath(mountpoint)
        if path == mount or path.startswith(mount.rstrip("/") + "/"):
            if best is None or len(mount) > len(best[1]):
                best = (name, mount)
    if best is None:
        raise ValueError("no ZFS dataset contains the destination")
    return best


def reject(spool, rid, reason, snapshot=None):
    """Terminal outcome: a rejected proof stops further automatic attempts.

    To retry, an operator removes spool/requests/<id>.json (and the rejected proof);
    the container then files a new request. Never retried automatically, so a
    persistent problem cannot create a new held snapshot every cron run.
    """
    log(f"rejected {rid}: {reason}" + (f" (snapshot {snapshot} left in place)" if snapshot else ""))
    document = {"v": 2, "kind": "rejected", "request_id": rid, "reason": reason}
    if snapshot:
        document["snapshot"] = snapshot
    write_json(os.path.join(spool, "proofs"), rid + ".json", document)


def issue_held(config, zfs, key, now):
    spool = config["spool"]
    pending = {}
    for name in sorted(os.listdir(os.path.join(spool, "requests"))):
        if name.startswith("."):
            continue
        rid = name[:-5]
        if os.path.exists(os.path.join(spool, "proofs", name)):
            continue
        try:
            request = load_request(os.path.join(spool, "requests", name), name)
            path = host_path(config, request)
            size, digest = sha256_file(path)
            if (size, digest) != (request["size"], request["sha256"]):
                reject(spool, rid, "destination_hash_mismatch")
                continue
            dataset, mount = dataset_for(zfs, os.path.realpath(path))
        except (OSError, ValueError, RuntimeError) as error:
            reject(spool, rid, f"invalid_or_unverifiable:{error.__class__.__name__}")
            continue
        pending.setdefault((dataset, mount), []).append((request, path))
    for (dataset, mount), items in pending.items():
        snap_name = "uarm-cleanup-%s-%s" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)),
                                            secrets.token_hex(4))
        full = f"{dataset}@{snap_name}"
        try:
            zfs.snapshot(full)
        except RuntimeError as error:
            # Nothing was created: safe to retry on the next run.
            log(f"snapshot failed for {dataset}: {error}; requests stay pending")
            continue
        try:
            zfs.hold(full)
            if not zfs.has_hold(full):
                raise RuntimeError("hold not present after zfs hold")
            guid = zfs.guid(full)
        except RuntimeError as error:
            # A snapshot now exists. Stop: no new snapshot for these requests.
            log(f"hold failed for {full}: {error}")
            for request, _path in items:
                reject(spool, request["id"], "snapshot_hold_failed", full)
            continue
        for request, path in items:
            relative = os.path.relpath(os.path.realpath(path), mount)
            inside = os.path.join(mount, ".zfs", "snapshot", snap_name, relative)
            try:
                size, digest = sha256_file(inside)
            except (OSError, ValueError) as error:
                log(f"{request['id']}: file not readable inside {full}: {error}")
                # Terminal: the snapshot stays held (never released); no retry loop.
                reject(spool, request["id"], "snapshot_file_unreadable", full)
                continue
            if (size, digest) != (request["size"], request["sha256"]):
                reject(spool, request["id"], "snapshot_hash_mismatch", full)
                continue
            held = {"v": 2, "kind": "held", "request_id": request["id"],
                    "category": request["category"], "relative_path": request["relative_path"],
                    "size": size, "sha256": digest, "dataset": dataset, "snapshot": full,
                    "snap_name": snap_name, "guid": guid, "tag": TAG,
                    "issued_at": int(now)}
            held["mac"] = sign(key, held)
            write_json(os.path.join(spool, "proofs"), request["id"] + ".json", held)
            log(f"held {request['relative_path']} in {full}")


def issue_confirmations(config, zfs, key, now):
    spool = config["spool"]
    for name in sorted(os.listdir(os.path.join(spool, "rechecks"))):
        if name.startswith(".") or not name.endswith(".json") or not ID_RE.match(name[:-5]):
            continue
        rid = name[:-5]
        try:
            recheck = read_json(os.path.join(spool, "rechecks", name))
            challenge = recheck["challenge"]
            if (recheck.get("request_id") != rid or not isinstance(challenge, str)
                    or not re.fullmatch("[0-9a-f]{32}", challenge)):
                raise ValueError("bad recheck")
            held = read_json(os.path.join(spool, "proofs", name))
            if held.get("kind") != "held" or not hmac.compare_digest(
                    held.get("mac", ""), sign(key, held)):
                continue
            try:
                done = read_json(os.path.join(spool, "confirmations", name))
                if done.get("challenge") == challenge:
                    continue
            except FileNotFoundError:
                pass
            full = held["snapshot"]
            # The hold must exist NOW and be the same snapshot (guid unchanged).
            if not zfs.has_hold(full) or zfs.guid(full) != held["guid"]:
                log(f"{rid}: hold missing or snapshot replaced; no confirmation")
                continue
            confirmation = {k: held[k] for k in (
                "v", "request_id", "category", "relative_path", "size", "sha256",
                "dataset", "snapshot", "snap_name", "guid", "tag")}
            confirmation.update(kind="confirmation", challenge=challenge,
                                nonce=secrets.token_hex(16), issued_at=int(now))
            confirmation["mac"] = sign(key, confirmation)
            write_json(os.path.join(spool, "confirmations"), name, confirmation)
            log(f"confirmed {held['relative_path']} ({full})")
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            log(f"{rid}: recheck not processed: {error.__class__.__name__}: {error}")


def run(config, now=None):
    now = time.time() if now is None else now
    ensure_spool(config)
    key = load_key(config)
    zfs = Zfs(config.get("zfs", "zfs"))
    issue_held(config, zfs, key, now)
    issue_confirmations(config, zfs, key, now)


def main(argv):
    if len(argv) != 2:
        print("usage: uarm-snapshot-hold.py CONFIG.json", file=sys.stderr)
        return 2
    with open(argv[1]) as stream:
        config = json.load(stream)
    run(config)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
