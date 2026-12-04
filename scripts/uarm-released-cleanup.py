#!/usr/bin/python3
"""Restricted, Linux-only SSH endpoint. Install root-owned; see deployment guide."""
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from contextlib import ExitStack


RELEASED_ROOT = '/srv/uarm/released'
CATEGORIES = {'movies', 'tv', 'music', 'audiobooks'}
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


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
    """Only call with validated requests. root override exists for isolated tests."""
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
        # POSIX has no compare-inode-and-unlink syscall. Trusted writers MUST obey
        # the immutability contract in the guide; checks alone cannot close that gap.
        os.unlink(parts[-1], dir_fd=parent)
        os.fsync(parent)
        return 'deleted'


def main():
    try:
        if len(sys.argv) != 1 or os.environ.get('SSH_ORIGINAL_COMMAND') != 'delete-v1':
            raise ValueError('only delete-v1 is permitted')
        request = request_from(sys.stdin.buffer.read(16385))
        result = {'v': 1, 'status': delete(request)}
        code = 0
    except (ValueError, OSError, UnicodeError) as error:
        result = {'v': 1, 'status': 'error', 'error': str(error.__class__.__name__)}
        code = 1
    print(json.dumps(result), flush=True)
    return code


if __name__ == '__main__':
    sys.exit(main())
