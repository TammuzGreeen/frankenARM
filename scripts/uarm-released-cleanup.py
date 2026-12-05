#!/usr/bin/python3
"""SSH forced-command endpoint.

delete-v1: always refused (digest-only, no destination-protection proof).
delete-v2: deletes only with an HMAC-signed, single-use, fresh confirmation from
the TrueNAS snapshot/hold script that names the exact file (path, size, SHA-256),
the dataset snapshot and the hold tag. The helper does not trust the client: it
re-verifies the proof and then re-verifies the UARM source before the unlink.
"""
import fcntl
import hashlib
import hmac
import json
import time
import os
import re
import stat
import sys
from contextlib import ExitStack


RELEASED_ROOT = '/srv/uarm/released'
CATEGORIES = {'movies', 'tv', 'music', 'audiobooks'}
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
PENDING = '.cleanup-pending'
PROOF_KEY = '/etc/uarm-cleanup/proof.key'
USED_DIR = '/var/lib/uarm-cleanup/used'
HOLD_TAG = 'uarm-cleanup'
CONFIRMATION_MAX_AGE = 900
CLOCK_SKEW = 60
SNAPSHOT_RE = re.compile(
    r'^[A-Za-z0-9_.:-]+(/[A-Za-z0-9_.:-]+)*@uarm-cleanup-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$')
PROOF_FIELDS = {'v', 'kind', 'request_id', 'category', 'relative_path', 'size',
                'sha256', 'dataset', 'snapshot', 'snap_name', 'guid', 'tag',
                'nonce', 'challenge', 'issued_at', 'mac'}


class Refused(ValueError):
    """Request refused with a short machine-readable reason; source retained."""


def reject_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def request_from(raw):
    if len(raw) > 16384:
        raise ValueError('request too large')
    request = json.loads(raw, object_pairs_hook=reject_duplicates)
    if not isinstance(request, dict) or set(request) != {
            'v', 'relative_path', 'size', 'mtime_ns', 'sha256'}:
        raise ValueError('invalid request fields')
    if type(request['v']) is not int or request['v'] != 1:
        raise ValueError('unsupported version')
    for key in ('size', 'mtime_ns'):
        if type(request[key]) is not int or request[key] < 0:
            raise ValueError('invalid metadata')
    path = request['relative_path']
    if not isinstance(path, str) or len(path.encode('utf-8')) > 4096:
        raise ValueError('invalid path')
    parts = path.split('/')
    if (len(parts) < 2 or parts[0] not in CATEGORIES or
            any(not p or p.startswith('.') or '\\' in p or
                any(ord(c) < 32 or ord(c) == 127 for c in p) for p in parts)):
        raise ValueError('invalid path')
    if not isinstance(request['sha256'], str) or not re.fullmatch(
            '[0-9a-f]{64}', request['sha256']):
        raise ValueError('invalid digest')
    return request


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


def canonical(body):
    return json.dumps(body, sort_keys=True, separators=(',', ':')).encode()


def sign(key, body):
    body = {k: v for k, v in body.items() if k != 'mac'}
    return hmac.new(key, canonical(body), hashlib.sha256).hexdigest()


def request_v2_from(raw):
    if len(raw) > 16384:
        raise ValueError('request too large')
    request = json.loads(raw, object_pairs_hook=reject_duplicates)
    if not isinstance(request, dict) or set(request) != {
            'v', 'relative_path', 'size', 'mtime_ns', 'sha256', 'proof'}:
        raise ValueError('invalid request fields')
    if type(request['v']) is not int or request['v'] != 2:
        raise ValueError('unsupported version')
    proof = request.pop('proof')
    request['v'] = 1
    request = request_from(json.dumps(request).encode())
    if not isinstance(proof, dict):
        raise ValueError('invalid proof')
    return request, proof


def verify_proof(request, proof, key, now):
    """Authenticate the confirmation and bind it to this exact request."""
    if set(proof) != PROOF_FIELDS:
        raise Refused('proof_fields')
    mac = proof['mac']
    if not isinstance(mac, str) or not hmac.compare_digest(mac, sign(key, proof)):
        raise Refused('proof_forged')
    category = request['relative_path'].split('/')[0]
    if (proof['v'] != 2 or proof['kind'] != 'confirmation'
            or proof['category'] != category
            or proof['relative_path'] != request['relative_path']
            or type(proof['size']) is not int or proof['size'] != request['size']
            or proof['sha256'] != request['sha256']):
        raise Refused('proof_mismatch')
    if proof['tag'] != HOLD_TAG:
        raise Refused('proof_wrong_hold')
    snapshot, dataset = proof['snapshot'], proof['dataset']
    if (not isinstance(snapshot, str) or not SNAPSHOT_RE.match(snapshot)
            or not isinstance(dataset, str) or not snapshot.startswith(dataset + '@')
            or snapshot.split('@', 1)[1] != proof['snap_name']):
        raise Refused('proof_snapshot')
    for field, pattern in (('nonce', '[0-9a-f]{32}'), ('challenge', '[0-9a-f]{32}'),
                           ('request_id', '[0-9a-f]{32}'), ('guid', '[0-9]{1,20}')):
        if not isinstance(proof[field], str) or not re.fullmatch(pattern, proof[field]):
            raise Refused('proof_' + field)
    issued = proof['issued_at']
    if type(issued) is not int or issued > now + CLOCK_SKEW or now - issued > CONFIRMATION_MAX_AGE:
        raise Refused('proof_expired')


def consume_nonce(nonce, used_dir):
    """Single use: record the nonce BEFORE any deletion; a replay is refused."""
    info = os.stat(used_dir, follow_symlinks=False)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        raise Refused('used_dir_untrusted')
    directory = os.open(used_dir, DIRECTORY)
    try:
        try:
            fd = os.open(nonce, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW |
                         os.O_CLOEXEC, 0o600, dir_fd=directory)
        except FileExistsError:
            raise Refused('proof_replayed')
        os.fsync(fd)
        os.close(fd)
        os.fsync(directory)
    finally:
        os.close(directory)


def delete_v2(request, proof, root=RELEASED_ROOT, key_path=PROOF_KEY,
              used_dir=USED_DIR, now=None):
    now = int(time.time()) if now is None else now
    key_info = os.stat(key_path, follow_symlinks=False)
    if not stat.S_ISREG(key_info.st_mode) or key_info.st_mode & 0o077 or \
            key_info.st_uid not in (0, os.geteuid()):
        raise Refused('key_untrusted')
    with open(key_path, 'rb') as stream:
        key = stream.read().strip()
    if len(key) < 32:
        raise Refused('key_short')
    verify_proof(request, proof, key, now)
    consume_nonce(proof['nonce'], used_dir)
    return delete(request, root)


def main():
    code = 1
    try:
        command = os.environ.get('SSH_ORIGINAL_COMMAND')
        if len(sys.argv) != 1 or command not in ('delete-v1', 'delete-v2'):
            raise ValueError('only delete-v1 or delete-v2 is permitted')
        raw = sys.stdin.buffer.read(16385)
        if command == 'delete-v1':
            request_from(raw)
            result = {
                'v': 1, 'status': 'skipped', 'reason': 'destination_not_protected',
                'message': 'source retained; delete-v1 has no enforced NAS retention proof',
            }
        else:
            request, proof = request_v2_from(raw)
            outcome = delete_v2(request, proof)
            result = {'v': 2, 'status': outcome}
            code = 0
    except Refused as error:
        result = {'v': 2, 'status': 'refused', 'reason': str(error)}
    except (ValueError, OSError, UnicodeError) as error:
        result = {'v': 2, 'status': 'error', 'error': str(error.__class__.__name__)}
    print(json.dumps(result), flush=True)
    return code


if __name__ == '__main__':
    sys.exit(main())
