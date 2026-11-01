"""Durable operator checkpoint before the first physical benchmark extraction."""
import asyncio
import json
import os
import re
import time
from pathlib import Path

from .benchmark import durable_json


def _pending(root, run_id):
    if not isinstance(run_id, str) or not re.fullmatch('[0-9a-f]{32}', run_id):
        raise ValueError('invalid insertion ID')
    root = Path(root).resolve()
    return root / 'insertions' / (run_id + '.json')


def inspect(root, run_id):
    path = _pending(root, run_id)
    if path.is_symlink() or not path.is_file():
        raise ValueError('supervised insertion record unavailable')
    record = json.loads(path.read_text())
    if record.get('run_id') != run_id:
        raise ValueError('insertion record identity mismatch')
    return record


def process_start(pid):
    """Linux process birth tick, preventing approval after PID reuse on restart."""
    try:
        data = Path(f'/proc/{pid}/stat').read_text()
        return data.rsplit(')', 1)[1].split()[19]
    except (OSError, ValueError, IndexError):
        return None


def continue_run(root, run_id):
    """Record explicit approval; never start hardware from an HTTP/CLI request."""
    record = inspect(root, run_id)
    if record.get('state') != 'awaiting_operator' or not record.get('photo') or not record.get('session'):
        raise ValueError('run is not waiting for an operator')
    if (type(record.get('supervisor_pid')) is not int or
            not record.get('supervisor_start') or
            process_start(record['supervisor_pid']) != record['supervisor_start']):
        raise ValueError('supervisor no longer running; reinsert disc')
    approval = _pending(root, run_id).with_suffix('.continue.json')
    if approval.exists() or approval.is_symlink():
        raise ValueError('operator has already continued this insertion')
    approval.parent.mkdir(parents=True, exist_ok=True)
    with approval.open('x') as handle:
        json.dump({'run_id': run_id, 'session': record['session'],
                   'at': time.time(), 'photo_disc_confirmed': True}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    dir_fd = os.open(approval.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return {'run_id': run_id, 'approved': True}


def confirm_empty_tray(root, session):
    """Only a live, exact-session host supervisor may calibrate an empty tray."""
    root = Path(root).resolve()
    status_path, session_path = root / 'monitor-status.json', root / 'empty-tray.json'
    approval_path = root / 'empty-tray-confirm.json'
    if (not isinstance(session, str) or not re.fullmatch('[0-9a-f]{32}', session) or
            any(path.is_symlink() or not path.is_file() for path in (status_path, session_path)) or
            approval_path.is_symlink()):
        raise ValueError('empty-tray checkpoint unavailable')
    status, record = json.loads(status_path.read_text()), json.loads(session_path.read_text())
    if (status.get('state') != 'awaiting_empty_tray' or
            status.get('empty_tray_session') != session or record.get('session') != session or
            type(record.get('supervisor_pid')) is not int or
            record.get('supervisor_start') != process_start(record['supervisor_pid'])):
        raise ValueError('empty-tray supervisor/session changed')
    if approval_path.is_file() and json.loads(approval_path.read_text()).get('session') == session:
        raise ValueError('empty tray already confirmed for this opening')
    durable_json(approval_path, {'session': session, 'confirmed_at': time.time(),
                                'operator_confirmed_empty': True})
    return {'confirmed': True, 'session': session}


async def await_continue(root, run_id, *, reader, enabled, interval=1):
    """Never scan after disc removal, mode disablement or stale approval."""
    record = inspect(root, run_id)
    if (record.get('supervisor_pid') != os.getpid() or
            record.get('supervisor_start') != process_start(os.getpid())):
        raise ValueError('supervisor identity changed')
    approval = _pending(root, run_id).with_suffix('.continue.json')
    while enabled():
        if reader() != 4:
            durable_json(_pending(root, run_id), {**record, 'state': 'blocked',
                'error': 'disc no longer ready before operator continuation'})
            raise ValueError('disc no longer ready before operator continuation')
        if approval.is_symlink():
            raise ValueError('unsafe operator approval')
        if approval.is_file():
            content = json.loads(approval.read_text())
            if (content.get('run_id') != run_id or content.get('session') != record.get('session') or
                    content.get('photo_disc_confirmed') is not True):
                raise ValueError('approval does not match current insertion')
            durable_json(_pending(root, run_id), {**record, 'state': 'approved',
                'approved_at': content['at']})
            return True
        await asyncio.sleep(interval)
    raise PermissionError('benchmark mode disabled before continuation')
