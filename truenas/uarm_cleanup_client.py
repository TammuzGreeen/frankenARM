#!/usr/bin/env python3
"""TrueNAS-side delayed cleanup client for UARM's released-file SSH helper."""
import argparse
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time

RETENTION_SECONDS = 7200
CATEGORIES = {"movies", "tv", "music", "audiobooks"}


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


def validate_transfer(row, now):
    relative = row["relative_path"]
    parts = relative.split("/")
    if (row["category"] not in CATEGORIES or not parts or parts[0] != row["category"]
            or any(not p or p.startswith(".") or p in (".", "..") or "\\" in p for p in parts)):
        raise ValueError("invalid ledger path")
    if now < confirmation_epoch(row["confirmed_at"]) + RETENTION_SECONDS:
        return None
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
    if dry_run:
        print("DRY-RUN eligible:", request["relative_path"])
        return None
    completed = subprocess.run(
        ["ssh", "-p", str(port), "-i", key, "-o", "BatchMode=yes",
         "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + known_hosts,
         host, "delete-v1"],
        input=json.dumps(request, separators=(",", ":")).encode(),
        # Released movie files can be large; bound hangs without cutting off
        # normal source-side hashing on slower storage.
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=1800,
    )
    try:
        response = json.loads(completed.stdout)
    except (json.JSONDecodeError, UnicodeDecodeError):
        response = None
    if completed.returncode:
        error_kind = (response.get("error", "unknown")
                      if isinstance(response, dict) else "no structured response")
        raise RuntimeError(
            f"UARM delete-v1 rejected ({error_kind}); inspect UARM cleanup "
            "recovery state (for example .cleanup-pending); request remains retryable")
    if not isinstance(response, dict):
        raise RuntimeError("UARM delete-v1 returned no valid JSON; request remains retryable")
    if response != {"v": 1, "status": "deleted"} and response != {
            "v": 1, "status": "already_missing"}:
        raise RuntimeError("unexpected cleanup response")
    return response["status"]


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
            request = validate_transfer(row, now)
            if request is None:
                continue
            result = request_delete(request, args.host, args.port, args.key,
                                    args.known_hosts, args.dry_run)
            if result is not None:
                with sqlite3.connect(args.db) as db:
                    db.execute("INSERT OR REPLACE INTO uarm_cleanup_client_history VALUES (?,?,?,?)",
                               (row["category"], row["relative_path"], result,
                                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        except (OSError, ValueError, RuntimeError, sqlite3.Error,
                subprocess.TimeoutExpired) as error:
            print("cleanup deferred:", row["relative_path"], str(error), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="persistent puller SQLite ledger")
    parser.add_argument("--host", default=os.environ.get(
        "CLEANUP_HOST", "media-cleaner@192.168.9.119"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CLEANUP_PORT", "22")))
    parser.add_argument("--key", default=os.environ.get("CLEANUP_KEY", "/ssh/id_ed25519"))
    parser.add_argument("--known-hosts", default=os.environ.get(
        "CLEANUP_KNOWN_HOSTS", "/ssh/known_hosts"))
    parser.add_argument("--dry-run", action="store_true",
                        default=os.environ.get("CLEANUP_DRY_RUN", "1") != "0")
    parser.add_argument("--interval", type=int, default=int(
        os.environ.get("CLEANUP_INTERVAL_SECONDS", "3600")))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    while True:
        run(args)
        if args.once:
            return 0
        time.sleep(max(args.interval, 1))


if __name__ == "__main__":
    raise SystemExit(main())
