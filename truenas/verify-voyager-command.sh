sudo docker exec -i ix-puller-uarm-puller-1 python3 - <<'UARM_VERIFY'
CORE_SHA256 = "109d8f0973437311743135cc40363f7fd2f35e15af9cfa705b27aab178aca942"

SEASON = "tv/2026-11-29/Star Trek Voyager/Season 02"

EPISODES = [f"{SEASON}/Star Trek Voyager - S02E{number:02d}.mkv" for number in range(1, 5)]

RECEIPT = "voyager-copy-polls-v1.json"

def process_stamp(pid):
    with open(f"/proc/{pid}/stat") as stream:
        ticks = stream.read().rpartition(")")[2].split()[19]
    with open("/proc/sys/kernel/random/boot_id") as stream:
        return [stream.read().strip(), ticks]

def sample(path):
    info = os.stat(path, follow_symlinks=False)
    import stat
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"not a regular file: {path}")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

def safe_path(root, relative):
    import stat
    current = root
    for part in [""] + relative.split("/"):
        current = os.path.join(current, part) if part else current
        info = os.stat(current, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"symlink in path: {current}")
    return current

def season_inventory(dest_root):
    import stat
    parent = os.path.join(dest_root, SEASON)
    result = {}
    try:
        safe_path(dest_root, SEASON)
    except FileNotFoundError:
        return result
    for base, directories, files in os.walk(
            parent, followlinks=False, onerror=lambda error: (_ for _ in ()).throw(error)):
        for name in directories + files:
            path = os.path.join(base, name)
            info = os.stat(path, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"unverifiable symlink in season: {path}")
            if stat.S_ISREG(info.st_mode):
                result[os.path.relpath(path, dest_root)] = sample(path)
    return result

"""Read-only verification inside the running puller container; no remote deletes."""
import hashlib
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing

# These are inlined with this verifier in the one-paste command.
# process_stamp, sample, safe_path, season_inventory, EPISODES, CORE_SHA256


def stable_hash(path):
    before = sample(path)
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != tuple(before[:2]):
            raise ValueError(f"replaced while opening {path}")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if sample(path) != before:
        raise ValueError(f"changed while hashing {path}")
    return digest.hexdigest()


def verify(document, producer_pid=1):
    if (document.get("version") != 1 or document.get("core_sha256") != CORE_SHA256
            or document.get("producer_pid") != producer_pid
            or document.get("process_stamp") != process_stamp(producer_pid)):
        raise ValueError("receipt is not from this running reviewed worker")
    polls = document.get("polls", [])
    if len(polls) != 2:
        raise ValueError("need two completed VOYAGER_POLL cycles; retry after next cycle")
    first, second = polls
    if (second["sequence"] != first["sequence"] + 1
            or first["dry_run"] or second["dry_run"]
            or first["error"] or second["error"]):
        raise ValueError("polls are not consecutive, copy-enabled and error-free")
    for key in ("source_root", "dest_root", "db_path"):
        if first[key] != second[key]:
            raise ValueError("mount/ledger configuration changed between polls")
    if second["copy_attempts"]:
        raise ValueError(f"second poll re-entered copy pipeline: {second['copy_attempts']}")
    for poll in polls:
        if not set(EPISODES) <= set(poll["completed"]):
            raise ValueError("a source was deferred/skipped (check conflict/permission logs)")
    for key in ("source", "target", "season_inventory"):
        if first[key] != second[key]:
            raise ValueError(f"{key} changed between polls")
    source, dest, db = (second[k] for k in ("source_root", "dest_root", "db_path"))
    if season_inventory(dest) != second["season_inventory"]:
        raise ValueError("season files added/replaced/rewritten after recorded poll")
    rows = {}
    with closing(sqlite3.connect("file:" + db + "?mode=ro", uri=True)) as connection:
        for row in connection.execute(
                "SELECT relative_path, source_size, source_mtime_ns, target_path, checksum "
                "FROM transferred WHERE category='tv'"):
            if row[0] in EPISODES:
                if row[0] in rows:
                    raise ValueError("duplicate ledger rows")
                rows[row[0]] = row
    digests, sizes, cache = {}, {}, {}
    for relative in EPISODES:
        src = safe_path(source, relative)
        target = safe_path(dest, relative)
        if (sample(src) != second["source"][relative]
                or sample(target) != second["target"][relative]):
            raise ValueError("source or target identity changed since poll")
        src_hash, dest_hash = stable_hash(src), stable_hash(target)
        row = rows.get(relative)
        if (src_hash != dest_hash or row is None
                or tuple(row[1:]) != (os.stat(src).st_size, os.stat(src).st_mtime_ns,
                                     target, src_hash)):
            raise ValueError(f"checksum/ledger mismatch or missing transfer: {relative}")
        if src_hash in digests:
            raise ValueError("source episodes have identical bytes; uniqueness is ambiguous")
        digests[src_hash] = relative
        sizes[relative] = os.stat(src).st_size
        cache[target] = dest_hash
        print(f"MATCH {relative} sha256={src_hash}", flush=True)
    # Detect pre-existing duplicate content even under another filename in TV.
    # Ignore only ZFS snapshot views (retention is not a live-library duplicate).
    counts = dict.fromkeys(EPISODES, 0)
    def walk_error(error):
        raise error
    for base, directories, files in os.walk(
            os.path.join(dest, "tv"), followlinks=False, onerror=walk_error):
        directories[:] = [name for name in directories if name != ".zfs"]
        for name in directories:
            if os.path.islink(os.path.join(base, name)):
                raise ValueError("TV has symlink directories; duplicate scope unverifiable")
        for name in files:
            path = os.path.join(base, name)
            info = os.stat(path, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("TV contains non-regular entries; duplicate scope unverifiable")
            if name.startswith(".uarm-puller-"):
                raise ValueError("copy still in progress or abandoned partial present")
            if info.st_size in sizes.values():
                digest = cache.get(path) or stable_hash(path)
                if digest in digests:
                    counts[digests[digest]] += 1
    if any(count != 1 for count in counts.values()):
        raise ValueError(f"pre-existing/additional checksum-matching live TV files: {counts}")
    for relative in EPISODES:
        if (sample(safe_path(source, relative)) != second["source"][relative]
                or sample(safe_path(dest, relative)) != second["target"][relative]):
            raise ValueError("source/target changed during final verification")
    preexisting = sum(value is not None for value in first["preexisting"].values())
    print(f"VOYAGER_COPY_PASS episodes=4 sha256_match=4 live_tv_copies_each=1 "
          f"polls={first['sequence']},{second['sequence']} second_copy_attempts=0 "
          f"rewrites=0 sources_retained=4 preexisting_targets={preexisting} cleanup=DISABLED")


def main():
    try:
        print("Verifying four sources and NAS copies; large-file hashing may take minutes.",
              flush=True)
        with open("/state/" + RECEIPT) as stream:
            document = json.load(stream)
        verify(document)
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            sqlite3.Error) as error:
        print("VOYAGER_COPY_UNVERIFIABLE:", error, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

UARM_VERIFY
