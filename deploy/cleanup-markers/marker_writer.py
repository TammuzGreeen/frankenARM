"""Cleanup markers: written only after the NAS copy re-hashes to the ledger value.

Runs inside the puller process, after each scan, wrapping scan_once. A marker is
{"v":1,"relative_path","size","sha256"} written atomically (tmp + rename) to
UARM_MARKER_DIR. It is written for files this puller copied AND for files that
were already present identically (both end up as verified ledger rows). A size or
checksum discrepancy writes no marker. Nothing is ever deleted or modified here.
"""
import hashlib
import json
import os
import sqlite3
import tempfile


def _marker_name(relative_path, size, checksum):
    key = f"{relative_path}\0{size}\0{checksum}".encode()
    return hashlib.sha256(key).hexdigest()[:40] + ".json"


def _marker_current(path, document):
    try:
        with open(path, "rb") as stream:
            return json.loads(stream.read(4097)) == document
    except (OSError, ValueError):
        return False


def write_markers(namespace, db_path, dest_root, marker_dir):
    hash_regular = namespace["hash_regular"]
    with sqlite3.connect(db_path, timeout=30) as db:
        rows = db.execute("""SELECT category, relative_path, source_size, target_path, checksum
                             FROM transferred ORDER BY relative_path""").fetchall()
    written = []
    for category, relative_path, size, target_path, checksum in rows:
        document = {"v": 1, "relative_path": relative_path, "size": size, "sha256": checksum}
        name = _marker_name(relative_path, size, checksum)
        final = os.path.join(marker_dir, name)
        if _marker_current(final, document):
            continue
        expected = os.path.join(dest_root, *relative_path.split("/"))
        if target_path != expected:
            print(f"MARKER_SKIPPED {relative_path}: ledger target differs", flush=True)
            continue
        try:
            info, digest = hash_regular(target_path)   # fresh re-hash of the NAS copy
        except (OSError, ValueError) as problem:
            print(f"MARKER_SKIPPED {relative_path}: {problem}", flush=True)
            continue
        if info.st_size != size or digest != checksum:
            print(f"MARKER_SKIPPED {relative_path}: NAS copy does not match ledger", flush=True)
            continue
        with tempfile.NamedTemporaryFile("w", dir=marker_dir, prefix=".tmp-", delete=False) as tmp:
            temporary = tmp.name
            try:
                json.dump(document, tmp, sort_keys=True)
                tmp.flush()
                os.fsync(tmp.fileno())
            except BaseException:
                os.unlink(temporary)
                raise
        os.replace(temporary, final)
        written.append(relative_path)
        print(f"MARKER_WRITTEN {relative_path}", flush=True)
    return written


def install_marker_writer(namespace):
    marker_dir = os.environ.get("UARM_MARKER_DIR", "/markers")
    original_scan = namespace["scan_once"]

    def with_markers(source_root, dest_root, db_path, min_age_seconds=120,
                     dry_run=False, now=None):
        completed = original_scan(source_root, dest_root, db_path,
                                  min_age_seconds, dry_run, now)
        if dry_run:
            return completed
        try:
            namespace["markers_written_last"] = len(
                write_markers(namespace, db_path, dest_root, marker_dir))
        except (OSError, ValueError, sqlite3.Error) as problem:
            print(f"MARKER_ERROR {problem.__class__.__name__}: {problem}", flush=True)
        return completed

    namespace["scan_once"] = with_markers
