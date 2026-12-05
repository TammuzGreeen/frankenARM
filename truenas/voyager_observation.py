"""Poll receipts for the live-copy check; no deletion and no ledger migration."""
import json
import os
import tempfile
import time
import uuid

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


def targets(dest_root):
    result = {}
    for relative in EPISODES:
        try:
            result[relative] = sample(safe_path(dest_root, relative))
        except FileNotFoundError:
            result[relative] = None
    return result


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


def write_receipt(path, document):
    parent = os.path.dirname(path)
    with tempfile.NamedTemporaryFile(mode="w", dir=parent, prefix=".voyager-poll-",
                                     delete=False) as stream:
        temporary = stream.name
        try:
            json.dump(document, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            os.unlink(temporary)
            raise
    try:
        os.replace(temporary, path)
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def install_poll_observer(namespace):
    """Wrap the exact reviewed scanner; record real worker polls, not probes."""
    original_scan = namespace["scan_once"]
    original_copy = namespace["copy_verified"]
    run_id = uuid.uuid4().hex
    stamp = process_stamp(os.getpid())
    recent = []
    sequence = 0

    def observed(source_root, dest_root, db_path, min_age_seconds=120,
                 dry_run=False, now=None):
        nonlocal sequence
        sequence += 1
        attempts = []
        preexisting = {}
        error = None
        try:
            preexisting = targets(dest_root)
        except (OSError, ValueError) as problem:
            error = str(problem)

        def tracked_copy(source_path, dest_path, *args, **kwargs):
            attempts.append(os.path.relpath(source_path, source_root))
            return original_copy(source_path, dest_path, *args, **kwargs)

        namespace["copy_verified"] = tracked_copy
        try:
            completed = original_scan(source_root, dest_root, db_path,
                                      min_age_seconds, dry_run, now)
        finally:
            namespace["copy_verified"] = original_copy
        try:
            record = {
                "sequence": sequence, "finished_at": time.time(),
                "dry_run": dry_run, "source_root": os.path.abspath(source_root),
                "dest_root": os.path.abspath(dest_root), "db_path": os.path.abspath(db_path),
                "copy_attempts": attempts, "completed": completed,
                "preexisting": preexisting, "error": error,
                "source": {rel: sample(safe_path(source_root, rel)) for rel in EPISODES},
                "target": targets(dest_root), "season_inventory": season_inventory(dest_root),
            }
            recent.append(record)
            del recent[:-2]
            document = {"version": 1, "core_sha256": CORE_SHA256,
                        "run_id": run_id, "producer_pid": os.getpid(),
                        "process_stamp": stamp, "polls": recent}
            write_receipt(os.path.join(os.path.dirname(db_path), RECEIPT), document)
            print(f"VOYAGER_POLL sequence={sequence} copy_attempts={len(attempts)} "
                  f"dry_run={int(dry_run)} evidence={RECEIPT}", flush=True)
        except (OSError, ValueError) as problem:
            # Never emit PASS or stale success when evidence cannot be saved.
            print(f"VOYAGER_UNVERIFIABLE sequence={sequence}: {problem}", flush=True)
        return completed

    namespace["scan_once"] = observed
