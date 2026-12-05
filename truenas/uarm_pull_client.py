#!/usr/bin/env python3
"""Copy verified UARM releases to TrueNAS and confirm them in SQLite."""
import argparse
import hashlib
import os
import sqlite3
import stat
import tempfile
import time
from datetime import datetime, timezone

CATEGORIES = ("movies", "tv", "music", "audiobooks")
EXTENSIONS = {
    ".mkv", ".mp4", ".m4v", ".avi", ".flac", ".mp3", ".m4a", ".m4b",
    ".aac", ".opus", ".ogg", ".wav", ".srt", ".ass", ".ssa", ".vtt",
    ".sub", ".idx", ".nfo", ".jpg", ".jpeg", ".png", ".cue", ".m3u",
    ".m3u8",
}


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def hash_regular(path):
    before = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"not a regular file: {path}")
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError(f"file replaced before hashing: {path}")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    current = os.stat(path, follow_symlinks=False)
    if identity(before) != identity(after) or identity(after) != identity(current):
        raise ValueError(f"file changed while hashing: {path}")
    return after, digest.hexdigest()


def initialize_ledger(db_path):
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    with sqlite3.connect(db_path, timeout=30) as db:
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


def destination_parent(dest_root, category, relative_parts):
    """Create and verify destination directories without following symlinks."""
    os.makedirs(dest_root, exist_ok=True)
    root_info = os.stat(dest_root, follow_symlinks=False)
    if not stat.S_ISDIR(root_info.st_mode):
        raise ValueError(f"unsafe destination root: {dest_root}")
    category_root = os.path.join(dest_root, category)
    try:
        os.mkdir(category_root)
    except FileExistsError:
        pass
    category_info = os.stat(category_root, follow_symlinks=False)
    if not stat.S_ISDIR(category_info.st_mode):
        raise ValueError(f"unsafe destination category: {category_root}")
    current = category_root
    for component in relative_parts[:-1]:
        current = os.path.join(current, component)
        try:
            os.mkdir(current)
        except FileExistsError:
            pass
        info = os.stat(current, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"unsafe destination directory: {current}")
    return current


def copy_verified(source_path, dest_path, dry_run=False):
    source_before = os.stat(source_path, follow_symlinks=False)
    if not stat.S_ISREG(source_before.st_mode) or source_before.st_size <= 0:
        raise ValueError("source is not a nonempty regular file")
    if dry_run:
        return source_before.st_size, source_before.st_mtime_ns, None

    parent = os.path.dirname(dest_path)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".uarm-puller-", dir=parent,
                                         delete=False) as tmp:
            tmp_path = tmp.name
            digest = hashlib.sha256()
            count = 0
            with open(source_path, "rb") as source:
                opened = os.fstat(source.fileno())
                if (opened.st_dev, opened.st_ino) != (source_before.st_dev,
                                                       source_before.st_ino):
                    raise ValueError("source changed before copy")
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    tmp.write(block)
                    digest.update(block)
                    count += len(block)
                source_after = os.fstat(source.fileno())
            if identity(source_before) != identity(source_after) or count != source_before.st_size:
                raise ValueError("source changed during copy")
            os.utime(tmp_path, ns=(source_before.st_atime_ns, source_before.st_mtime_ns))
            tmp.flush()
            os.fsync(tmp.fileno())
        source_current = os.stat(source_path, follow_symlinks=False)
        if identity(source_before) != identity(source_current):
            raise ValueError("source changed after copy")
        expected_digest = digest.hexdigest()

        try:
            os.link(tmp_path, dest_path, follow_symlinks=False)
        except FileExistsError:
            dest_info, dest_digest = hash_regular(dest_path)
            if (dest_info.st_size, dest_digest) != (source_before.st_size, expected_digest):
                raise ValueError(f"destination collision: {dest_path}")
        dir_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        dest_info, dest_digest = hash_regular(dest_path)
        if (dest_info.st_size, dest_digest) != (source_before.st_size, expected_digest):
            raise ValueError(f"destination verification failed: {dest_path}")
        return source_before.st_size, source_before.st_mtime_ns, dest_digest
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass


def record_transfer(db_path, category, relative_path, size, mtime_ns,
                    target_path, checksum, confirmed_at):
    with sqlite3.connect(db_path, timeout=30) as db:
        old = db.execute(
            """SELECT source_size, source_mtime_ns, target_path, checksum
               FROM transferred WHERE category=? AND relative_path=?""",
            (category, relative_path),
        ).fetchone()
        current = (size, mtime_ns, target_path, checksum)
        if old == current:
            return False
        db.execute(
            """INSERT INTO transferred
               (category, relative_path, source_size, source_mtime_ns,
                target_path, checksum, confirmed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(category, relative_path) DO UPDATE SET
                 source_size=excluded.source_size,
                 source_mtime_ns=excluded.source_mtime_ns,
                 target_path=excluded.target_path,
                 checksum=excluded.checksum,
                 confirmed_at=excluded.confirmed_at""",
            (category, relative_path, size, mtime_ns, target_path, checksum, confirmed_at),
        )
        # A changed generation at a reused relative path must be eligible anew.
        db.execute("DELETE FROM uarm_cleanup_client_history WHERE category=? AND relative_path=?",
                   (category, relative_path))
        return True


def already_transferred(db_path, category, relative_path, size, mtime_ns, target_path):
    """Cheap poll fast path; cleanup still re-hashes before any deletion request."""
    with sqlite3.connect(db_path, timeout=30) as db:
        row = db.execute(
            """SELECT source_size, source_mtime_ns, target_path
               FROM transferred WHERE category=? AND relative_path=?""",
            (category, relative_path),
        ).fetchone()
    if row != (size, mtime_ns, target_path):
        return False
    try:
        target = os.stat(target_path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(target.st_mode) and target.st_size == size


def scan_once(source_root, dest_root, db_path, min_age_seconds=120,
              dry_run=False, now=None):
    initialize_ledger(db_path)
    scan_time = time.time() if now is None else now
    copied = []
    for category in CATEGORIES:
        category_source = os.path.join(source_root, category)
        if not os.path.isdir(category_source) or os.path.islink(category_source):
            continue
        for parent, directories, filenames in os.walk(category_source, followlinks=False):
            directories[:] = sorted(
                d for d in directories
                if not d.startswith(".") and not os.path.islink(os.path.join(parent, d)))
            for filename in sorted(filenames):
                if filename.startswith(".") or os.path.splitext(filename)[1].lower() not in EXTENSIONS:
                    continue
                source_path = os.path.join(parent, filename)
                try:
                    source_info = os.stat(source_path, follow_symlinks=False)
                    if (not stat.S_ISREG(source_info.st_mode) or source_info.st_size <= 0
                            or scan_time - source_info.st_mtime < min_age_seconds):
                        continue
                    relative_category_path = os.path.relpath(source_path, category_source)
                    parts = relative_category_path.split(os.sep)
                    if any(not p or p.startswith(".") or p in (".", "..") for p in parts):
                        continue
                    relative_path = "/".join((category, *parts))
                    parent_dest = destination_parent(dest_root, category, parts)
                    dest_path = os.path.join(parent_dest, parts[-1])
                    if already_transferred(db_path, category, relative_path,
                                           source_info.st_size, source_info.st_mtime_ns,
                                           dest_path):
                        copied.append(relative_path)
                        continue
                    size, mtime_ns, checksum = copy_verified(source_path, dest_path, dry_run)
                    if dry_run:
                        copied.append(relative_path)
                        continue
                    # confirmed_at is written only after copy/link and destination
                    # checksum verification have completed successfully.
                    confirmation_time = time.time() if now is None else now
                    confirmed = datetime.fromtimestamp(
                        confirmation_time, timezone.utc).isoformat()
                    record_transfer(db_path, category, relative_path, size, mtime_ns,
                                    dest_path, checksum, confirmed)
                    copied.append(relative_path)
                except (OSError, ValueError, sqlite3.Error) as error:
                    print(f"pull deferred: {source_path}: {error}", file=__import__("sys").stderr)
    return copied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="/source/released")
    parser.add_argument("--dest", default="/dest")
    parser.add_argument("--db", default="/state/transfers.sqlite")
    parser.add_argument("--min-age", type=int,
                        default=int(os.environ.get("MIN_FILE_AGE_SECONDS", "120")))
    parser.add_argument("--poll", type=int,
                        default=int(os.environ.get("POLL_SECONDS", "60")))
    parser.add_argument("--dry-run", action="store_true",
                        default=os.environ.get("PULLER_DRY_RUN", "0") != "0")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    while True:
        for relative in scan_once(args.source, args.dest, args.db,
                                  args.min_age, args.dry_run):
            print(("DRY-RUN " if args.dry_run else "verified ") + relative, flush=True)
        if args.once:
            return 0
        time.sleep(max(args.poll, 1))


if __name__ == "__main__":
    raise SystemExit(main())
