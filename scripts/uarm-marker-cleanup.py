#!/usr/bin/env python3
"""UARM timer job: delete released sources the NAS has confirmed (AILA-281 markers).

The TrueNAS puller drops a small JSON marker into /srv/uarm/cleanup-markers after
it re-hashed its NAS copy. Markers are UNTRUSTED input (the NAS can write that
directory). A source is deleted only if ALL hold:
  * the marker is a regular, non-symlink file with exactly {v, relative_path, size, sha256};
  * relative_path stays inside /srv/uarm/released/<category>/ (no hidden/traversal parts);
  * 7,200 s of LOCAL clock have passed since this job first saw the marker (not NAS mtime);
  * the source is a regular, non-symlink, single-link file whose size and SHA-256 match;
  * deletion is switched on (flag file), otherwise a dry-run is logged;
  * the verified claim/unlink primitive below succeeds.
Any doubt keeps the source. Results are recorded in a local SQLite file.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
from contextlib import ExitStack

RELEASED_ROOT = '/srv/uarm/released'
MARKER_DIR = '/srv/uarm/cleanup-markers'
CATEGORIES = {'movies', 'tv', 'music', 'audiobooks'}
DELAY_SECONDS = 7200
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
PENDING = '.cleanup-pending'
HOME = os.path.expanduser('~')
STATE_DB = os.path.join(HOME, '.local/state/uarm-cleanup/markers.sqlite')
ENABLE_FILE = os.path.join(HOME, '.config/uarm-cleanup/delete-enabled')
TERMINAL = {'deleted', 'already_missing'}
NAME_RE = re.compile(r'^[0-9a-f]{40}\.json$')
SHA_RE = re.compile(r'^[0-9a-f]{64}$')


# ---- verified claim/unlink primitive: identical to the reviewed helper code ----
def trusted(info, directory=False):
    # POSIX ACL write masks are reflected in the group mode bits.
    if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
        raise ValueError('untrusted ownership or write permissions')
    if directory and not stat.S_ISDIR(info.st_mode):
        raise ValueError('not a directory')


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def delete(request, root=RELEASED_ROOT):
    """Legacy SOURCE-namespace primitive, NOT a safe end-to-end cleanup API.

    The CLI deliberately cannot invoke this: it cannot establish NAS retention.
    Keep the primitive and tests for pending-state reconciliation of older runs.
    root override exists for isolated tests only.
    """
    parts = request['relative_path'].split('/')
    with ExitStack() as stack:
        def directory(name, parent=None):
            fd = os.open(name, DIRECTORY, dir_fd=parent)
            stack.callback(os.close, fd)
            trusted(os.fstat(fd), directory=True)
            return fd

        if not root.startswith('/') or any(p in ('.', '..', '') for p in root.split('/')[1:]):
            raise ValueError('invalid root')
        parent = directory('/')
        # Walk every ancestor without following symlinks, including the root.
        for component in root.split('/')[1:]:
            parent = directory(component, parent)
        root_fd = parent
        # Serialize all endpoint invocations without a client-selected lock path.
        fcntl.flock(root_fd, fcntl.LOCK_EX)
        # An interrupted claim is never silently treated as already missing.
        try:
            os.stat(PENDING, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError('pending cleanup requires local recovery')
        chain = []
        for component in parts[:-1]:
            try:
                child = directory(component, parent)
            except FileNotFoundError:
                return 'already_missing'
            chain.append((parent, component, os.fstat(child)))
            parent = child
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW |
                         os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        except FileNotFoundError:
            return 'already_missing'
        stack.callback(os.close, fd)
        before = os.fstat(fd)
        trusted(before)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError('not a single-link regular file')
        if (before.st_size, before.st_mtime_ns) != (request['size'], request['mtime_ns']):
            raise ValueError('metadata mismatch')
        digest = hashlib.sha256()
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            digest.update(block)
        if digest.hexdigest() != request['sha256']:
            raise ValueError('digest mismatch')
        if identity(os.fstat(fd)) != identity(before):
            raise ValueError('file changed during verification')
        # A detached/renamed subtree must not silently authorize another pathname.
        for ancestor, component, expected in chain:
            actual = os.stat(component, dir_fd=ancestor, follow_symlinks=False)
            trusted(actual, directory=True)
            if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
                raise ValueError('directory changed during verification')
        if identity(os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)) != identity(before):
            raise ValueError('file replaced during verification')
        # Claim the pathname atomically into a private, helper-owned directory.
        # A concurrent public-path replacement may be claimed instead: verify
        # again AFTER the rename and never unlink such an unverified claim.
        # A later replacement at the public name is completely untouched.
        os.mkdir(PENDING, mode=0o700, dir_fd=root_fd)
        claimed = directory(PENDING, root_fd)
        claim_info = os.fstat(claimed)
        if claim_info.st_uid != os.geteuid() or stat.S_IMODE(claim_info.st_mode) != 0o700:
            raise ValueError('unsafe private claim directory')
        journal = os.open('request.json', os.O_WRONLY | os.O_CREAT |
                          os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                          0o600, dir_fd=claimed)
        with os.fdopen(journal, 'w') as handle:
            json.dump(request, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.fsync(claimed)
        os.fsync(root_fd)
        os.rename(parts[-1], 'media', src_dir_fd=parent, dst_dir_fd=claimed)
        os.fsync(parent)
        os.fsync(claimed)
        captured = os.open('media', os.O_RDONLY | os.O_NOFOLLOW |
                           os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=claimed)
        stack.callback(os.close, captured)
        after = os.fstat(captured)
        # Rename updates ctime. All other pinned attributes must still agree.
        if identity(after)[:-1] != identity(before)[:-1]:
            raise ValueError('claimed file differs; retained for local recovery')
        digest = hashlib.sha256()
        while True:
            block = os.read(captured, 1024 * 1024)
            if not block:
                break
            digest.update(block)
        if (digest.hexdigest() != request['sha256'] or
                identity(os.fstat(captured)) != identity(after)):
            raise ValueError('claimed file changed; retained for local recovery')
        # Only the helper accesses this private namespace. Public-path writers
        # do not participate in this unlink, even if they ignore the root flock.
        os.unlink('media', dir_fd=claimed)
        os.fsync(claimed)
        os.unlink('request.json', dir_fd=claimed)
        os.fsync(claimed)
        os.rmdir(PENDING, dir_fd=root_fd)
        os.fsync(root_fd)
        return 'deleted'



# ---- marker handling -----------------------------------------------------------
class Refused(ValueError):
    """Marker or source not acceptable; the source is retained."""


def read_marker(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                 dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            raise Refused('marker_not_regular_or_large')
        data = os.read(fd, 4097)
    finally:
        os.close(fd)
    try:
        doc = json.loads(data.decode('utf-8'), object_pairs_hook=_no_duplicates)
    except (ValueError, UnicodeError):
        raise Refused('marker_unparseable')
    if not isinstance(doc, dict) or set(doc) != {'v', 'relative_path', 'size', 'sha256'}:
        raise Refused('marker_fields')
    if type(doc['v']) is not int or doc['v'] != 1:
        raise Refused('marker_version')
    if type(doc['size']) is not int or doc['size'] <= 0:
        raise Refused('marker_size')
    if not isinstance(doc['sha256'], str) or not SHA_RE.match(doc['sha256']):
        raise Refused('marker_digest')
    check_path(doc['relative_path'])
    return doc


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def check_path(path):
    if not isinstance(path, str) or len(path.encode('utf-8')) > 4096:
        raise Refused('marker_path')
    parts = path.split('/')
    if (len(parts) < 2 or parts[0] not in CATEGORIES or any(
            not p or p.startswith('.') or p in ('.', '..') or '\\' in p
            or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in parts)):
        raise Refused('marker_path')
    return parts


def inspect_source(root, doc, hash_it=True, cached=None):
    """Open the source without following symlinks and check type, links and size.

    Returns (mtime_ns, identity, verdict). identity is the stat identity
    (dev, ino, size, mtime_ns, ctime_ns). verdict is 'match'/'mismatch' for the
    SHA-256, or 'unhashed' when hash_it is false. If `cached` = (identity, verdict)
    from an earlier run still equals the current identity, the file is NOT read again.
    Raises Refused('source_missing') if absent.
    """
    parts = check_path(doc['relative_path'])
    with ExitStack() as stack:
        parent = os.open(root, DIRECTORY)
        stack.callback(os.close, parent)
        try:
            for component in parts[:-1]:
                parent = os.open(component, DIRECTORY, dir_fd=parent)
                stack.callback(os.close, parent)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
                         os.O_CLOEXEC, dir_fd=parent)
        except FileNotFoundError:
            raise Refused('source_missing')
        except OSError:
            raise Refused('source_path_unsafe')
        stack.callback(os.close, fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise Refused('source_not_single_regular')
        if before.st_size != doc['size']:
            raise Refused('source_size_mismatch')
        ident = '%d:%d:%d:%d:%d' % (before.st_dev, before.st_ino, before.st_size,
                                    before.st_mtime_ns, before.st_ctime_ns)
        if cached and cached[0] == ident and cached[1] in ('match', 'mismatch'):
            return before.st_mtime_ns, ident, cached[1]
        if not hash_it:
            return before.st_mtime_ns, ident, 'unhashed'
        digest = hashlib.sha256()
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            digest.update(block)
        after = os.fstat(fd)
        if identity(before) != identity(after):
            raise Refused('source_changed_while_hashing')
        verdict = 'match' if digest.hexdigest() == doc['sha256'] else 'mismatch'
        return before.st_mtime_ns, ident, verdict


def database(path):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("""CREATE TABLE IF NOT EXISTS markers (
        relative_path TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
        first_seen REAL NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
        updated REAL NOT NULL, identity TEXT, verdict TEXT,
        PRIMARY KEY (relative_path, size, sha256))""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(markers)")}
    for column in ('identity', 'verdict'):
        if column not in columns:
            db.execute(f"ALTER TABLE markers ADD COLUMN {column} TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS refused_markers (
        name TEXT PRIMARY KEY, reason TEXT NOT NULL, updated REAL NOT NULL)""")
    return db


def process(db, doc, now, enabled, root):
    key = (doc['relative_path'], doc['size'], doc['sha256'])
    row = db.execute("SELECT first_seen, status FROM markers WHERE relative_path=? AND size=? "
                     "AND sha256=?", key).fetchone()
    if row is None:
        db.execute("INSERT INTO markers (relative_path, size, sha256, first_seen, status, detail, "
                   "updated) VALUES (?,?,?,?,?,?,?)", (*key, now, 'seen', '', now))
        db.commit()
        first_seen, status = now, 'seen'
    else:
        first_seen, status = row
    if status in TERMINAL:
        return status
    if now < first_seen + DELAY_SECONDS:
        return record(db, key, now, 'waiting', f'{int(first_seen + DELAY_SECONDS - now)}s left')
    if os.path.lexists(os.path.join(root, PENDING)):
        # An interrupted claim: absence of the public name proves nothing.
        return record(db, key, now, 'retained', 'pending cleanup requires local recovery')
    cached = db.execute("SELECT identity, verdict FROM markers WHERE relative_path=? AND size=? "
                        "AND sha256=?", key).fetchone()
    try:
        # Enabled: no separate read; delete() verifies before the unlink. Disabled:
        # hash once and cache the verdict until the stat identity changes.
        mtime_ns, ident, verdict = inspect_source(root, doc, hash_it=not enabled, cached=cached)
    except Refused as error:
        if str(error) == 'source_missing':
            return record(db, key, now, 'already_missing', 'source absent')
        return record(db, key, now, 'retained', str(error))
    except OSError as error:
        return record(db, key, now, 'retained', 'source_unreadable:' + error.__class__.__name__)
    if verdict == 'mismatch':
        return record(db, key, now, 'retained', 'source_hash_mismatch', ident, verdict)
    if not enabled:
        return record(db, key, now, 'dry_run', 'would delete (deletion switch off)', ident, verdict)
    request = {'v': 1, 'relative_path': doc['relative_path'], 'size': doc['size'],
               'mtime_ns': mtime_ns, 'sha256': doc['sha256']}
    try:
        outcome = delete(request, root)
    except (ValueError, OSError) as error:
        if str(error) == 'digest mismatch':
            return record(db, key, now, 'retained', 'source_hash_mismatch', ident, 'mismatch')
        return record(db, key, now, 'retained', 'delete_failed:' + str(error)[:120])
    return record(db, key, now, outcome, '')


def record(db, key, now, status, detail, ident=None, verdict=None):
    if ident is None:
        db.execute("UPDATE markers SET status=?, detail=?, updated=? WHERE relative_path=? "
                   "AND size=? AND sha256=?", (status, detail, now, *key))
    else:
        db.execute("UPDATE markers SET status=?, detail=?, updated=?, identity=?, verdict=? "
                   "WHERE relative_path=? AND size=? AND sha256=?",
                   (status, detail, now, ident, verdict, *key))
    db.commit()
    return status


def run(markers=MARKER_DIR, root=RELEASED_ROOT, state=STATE_DB, enable_file=ENABLE_FILE,
        now=None, log=print):
    now = time.time() if now is None else now
    enabled = False
    try:
        enabled = open(enable_file).read().strip() == '1'
    except OSError:
        pass
    db = database(state)
    results = {}
    try:
        directory = os.open(markers, DIRECTORY)
    except OSError as error:
        log(f'marker directory unavailable: {error.__class__.__name__}')
        return results
    try:
        for name in sorted(os.listdir(directory)):
            if name.startswith('.'):
                continue
            try:
                if not NAME_RE.match(name):
                    raise Refused('marker_name')
                doc = read_marker(directory, name)
            except (Refused, OSError) as error:
                reason = str(error) if isinstance(error, Refused) else 'marker_unreadable'
                db.execute("INSERT OR REPLACE INTO refused_markers VALUES (?,?,?)",
                           (name, reason, now))
                db.commit()
                results[name] = 'refused:' + reason
                log(f'{name}: refused ({reason})')
                continue
            status = process(db, doc, now, enabled, root)
            results[name] = status
            if status not in TERMINAL:
                log(f"{doc['relative_path']}: {status}")
            elif status == 'deleted':
                log(f"{doc['relative_path']}: deleted")
    finally:
        os.close(directory)
        db.close()
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--markers', default=MARKER_DIR)
    parser.add_argument('--released', default=RELEASED_ROOT)
    args = parser.parse_args()
    run(args.markers, args.released)
    return 0


if __name__ == '__main__':
    sys.exit(main())
