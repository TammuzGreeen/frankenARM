"""Host runtime state shared by the supervisor, camera service and Web."""
import errno
import json
import os
import shutil
import sqlite3
import uuid
from pathlib import Path


def runtime_dir(state):
    """Status, tray markers and insertion records, below private UARM state."""
    return Path(state) / 'runtime'


class InsertionGate:
    """One event per stable open->closed transition; fail closed on restart."""
    def __init__(self, *, samples=3, require_fresh_opening=False):
        self.samples = samples
        self.candidate = None
        self.count = 0
        self.known = None
        self.opened = False
        self.photo = None
        self.require_fresh_opening = require_fresh_opening
        self.closed_seen = False
        self.await_empty_return = False
        self.post_run_opened = False

    def poll(self, raw):
        state = 'open' if raw == 2 else 'disc' if raw == 4 else 'empty' if raw == 1 else 'unknown'
        if state == 'unknown':
            self.count = 0
            return None
        self.count = self.count + 1 if self.candidate == state else 1
        self.candidate = state
        if self.count < self.samples or state == self.known:
            return None
        self.known = state
        if state == 'open':
            if self.await_empty_return:
                self.post_run_opened = True
                self.opened = False
                self.photo = None
                return 'post_rip_open'  # Ejected disc may still occupy the tray.
            if self.require_fresh_opening and not self.closed_seen:
                return None  # Require an observed empty close before calibration.
            self.opened = True
            self.photo = None
            return 'open'
        if state == 'empty':
            self.closed_seen = True
            if self.await_empty_return and self.post_run_opened:
                self.await_empty_return = False
                self.post_run_opened = False
        if state == 'empty' and self.opened and self.photo is not None:
            return 'waiting_for_disc_ready'  # Optical drive may take time to spin up.
        if self.opened:
            self.opened = False
            if state == 'disc' and self.photo:
                self.await_empty_return = True
                self.post_run_opened = False
                return 'inserted'
            return 'closed_without_photo'
        return None


def durable_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        with temporary.open('x') as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


STORAGE_ERRNOS = (errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS)


def is_storage_error(exc):
    """True for out-of-space / disk I/O failures that a supervisor must survive."""
    if isinstance(exc, sqlite3.OperationalError):
        return True
    return isinstance(exc, OSError) and exc.errno in STORAGE_ERRNOS


def free_space_report(**roots):
    """Free bytes per named root; an unreadable root reports None, never raises."""
    report = {}
    for name, root in roots.items():
        path = Path(root)
        while not path.exists() and path != path.parent:
            path = path.parent
        try:
            report[name] = shutil.disk_usage(path).free
        except OSError:
            report[name] = None
    return report
