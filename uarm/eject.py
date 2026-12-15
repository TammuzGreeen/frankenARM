"""Operator tray-eject requests: Web writes a request file, the host supervisor acts on it.

The Web container has no device access; it only records the request in the shared state
directory (like manual publication requests). The host opens the tray exactly as a hand
on the eject button would: one CDROMEJECT, no cancel handshake, no wait for the running
job. The supervisor then reacts through its existing manual tray-open detection.
"""
import asyncio
import json
import time
import uuid
from pathlib import Path

from .runtime import durable_json

FOLDER = 'eject-requests'
EXPIRES = 30  # a request older than this is never executed (e.g. after a supervisor restart)


def _folder(state):
    return Path(state) / FOLDER


def request(state, *, actor='local-operator'):
    """Record an eject request; a still-pending one is returned instead of queueing another."""
    folder = _folder(state)
    if folder.is_symlink():
        raise ValueError('unsafe eject request folder')
    folder.mkdir(exist_ok=True)
    now = time.time()
    for path in folder.glob('*.json'):
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if row.get('state') == 'requested' and now - row.get('at', 0) < EXPIRES:
            return row
    row = {'id': uuid.uuid4().hex, 'state': 'requested', 'at': now, 'actor': actor}
    durable_json(folder / (row['id'] + '.json'), row)
    return row


def status(state, identifier):
    path = _folder(state) / (identifier + '.json')
    if path.is_symlink() or not path.is_file():
        raise KeyError(identifier)
    return json.loads(path.read_text())


def process(state, reader_factory, *, now=None):
    """Host side: execute pending requests once. Returns the updated rows."""
    folder = _folder(state)
    if not folder.is_dir() or folder.is_symlink():
        return []
    now = time.time() if now is None else now
    done = []
    for path in sorted(folder.glob('*.json')):
        if path.is_symlink():
            continue
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if row.get('state') != 'requested':
            continue
        if now - row.get('at', 0) >= EXPIRES:
            row = {**row, 'state': 'expired', 'reason': 'not executed: request was too old'}
        else:
            # Never retried: a failed press is reported and the operator presses again.
            try:
                action = reader_factory().command('open', unconditional=True)
                row = {**row, 'state': 'opened', 'completed_at': time.time(),
                       'observed_status': action['observed_status']}
            except Exception as exc:  # report every failure; the drive may be locked or absent
                row = {**row, 'state': 'failed', 'completed_at': time.time(),
                       'reason': (type(exc).__name__ + ': ' + str(exc))[:240]}
        durable_json(path, row)
        done.append(row)
    return done


async def watch(state, reader_factory, *, interval=1):
    """Supervisor task, independent of the monitor/rip loop."""
    while True:
        try:
            await asyncio.to_thread(process, state, reader_factory)
        except Exception:
            pass  # a bad request must not stop the supervisor
        await asyncio.sleep(interval)
