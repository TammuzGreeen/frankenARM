"""Partial re-rip: a re-inserted disc reads only what its earlier cycle lacks.

A re-insert is the earlier cycle named by ``manual_rerip`` (operator) or found by
``production_policy.previous_disc`` (same retained photograph, structure and
format). Reuse additionally requires a strictly identical scan inventory, disc
metadata, format, category family and source selection; any difference reads
the whole disc again. A reused output is hard-linked into the new cycle and its
SHA-256 and size are re-measured against the earlier verification first (FLAC is copied, as publication tags it in place); a
changed, missing or unlinkable file is simply read again. The earlier cycle and
its files are never modified, only annotated with ``superseded_by``.

The operator arms a one-shot re-rip from the Web UI (``arm``); the host
supervisor consumes it for the next inserted disc (``take``).
"""
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from .runtime import durable_json

KEY = 'partial_rerip'
FOLDER = 'rerip-requests'
ARMED = 'armed.json'
EXPIRES = 3600  # an armed re-rip older than this is not applied to a new disc
REUSABLE_PREVIOUS = ('review', 'interrupted')
# Proofs bound to the earlier cycle's presentation manifest; the new cycle re-proves.
CYCLE_BOUND = ('segments_verified', 'sample_frames', 'sample_source_sha256', 'presentation_check')


def structure(inventory):
    """The exact scan inventory as stored in ``disc_structure`` (JSON-normalised)."""
    return json.loads(json.dumps([{'source_id': t.source_id, 'duration': t.duration,
                                   'segments': list(t.segments)} for t in inventory]))


def family(category):
    return 'video' if category in ('movie', 'tv') else 'audio'


def mismatch(previous, current, chosen):
    """Why the earlier cycle's outputs must not be reused, or None if all is identical."""
    before = json.loads(previous['evidence'])
    now = json.loads(current['evidence'])
    if previous['state'] not in REUSABLE_PREVIOUS:
        return f'earlier cycle is {previous["state"]}, not review'
    if family(previous['category']) != family(current['category']):
        return 'media kind differs'
    if before.get('simulated') is not False:
        return 'earlier cycle is not a physical extraction'
    if not before.get('disc_format') or before.get('disc_format') != now.get('disc_format'):
        return 'disc format differs or is unknown'
    old = before.get('disc_structure', {}).get('source_inventory')
    if not old or old != now.get('disc_structure', {}).get('source_inventory'):
        return 'scan source inventory differs'
    if family(current['category']) == 'video':
        if not before.get('drive_disc_metadata') or not now.get('drive_disc_metadata'):
            return 'disc identity unknown: drive disc metadata missing'
        if before['drive_disc_metadata'] != now['drive_disc_metadata']:
            return 'drive disc metadata differs'
    elif now.get('manual_rerip') != previous['id']:
        # A CD TOC (track count and lengths) is too weak to identify a disc alone.
        return 'audio disc identity rests on track lengths only; the operator must name the cycle'
    if sorted(before.get('source_plan', {}).get('selected', [])) != sorted(chosen):
        return 'source selection differs'
    if Path(before.get('detention_root', '')) != Path(now.get('detention_root', '')):
        return 'detention root differs'
    return None


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def reusable(store, previous, source, detention, extension):
    """(old row, old evidence) of a verified, unpublished earlier output, else a reason."""
    row = store.source(previous['id'], source)
    if not row or row['state'] != 'complete':
        return None, 'not verified in the earlier cycle'
    evidence = json.loads(row['evidence'])
    if (evidence.get('verified') is not True or evidence.get('process_exit') != 0 or
            evidence.get('simulated') or not isinstance(evidence.get('bytes'), int) or
            not isinstance(evidence.get('sha256'), str) or len(evidence['sha256']) != 64):
        return None, 'earlier technical verification incomplete'
    intent = store.intent(previous['id'], source)
    if intent and intent['intent'] != 'detain':
        return None, f'earlier output has a pending manual {intent["intent"]} action'
    expected = (detention / previous['id'] / f'source-{source}' /
                f'DETAINED_{previous["id"]}_source{source}{extension}')
    path = Path(row['path'])
    if (path != expected or path.is_symlink() or path.parent.is_symlink() or
            path.parent.resolve() != expected.parent or not path.is_file()):
        return None, 'earlier output missing or outside its detained cycle'
    return (row, evidence), None


def adopt(store, cycle, previous, source, detention, extension, keep_writing):
    """Link a verified earlier output into ``cycle``; return a reason if it cannot be reused."""
    found, reason = reusable(store, previous, source, detention, extension)
    if reason:
        return reason
    row, evidence = found
    old = Path(row['path'])
    folder = detention / cycle / f'source-{source}'
    path = folder / f'DETAINED_{cycle}_source{source}{extension}'
    try:
        folder.mkdir(parents=True, exist_ok=False)
        if extension == '.flac':
            # Publication tags FLAC in place; a shared inode would alter the earlier record.
            shutil.copyfile(old, path)
        else:
            os.link(old, path)  # Same inode: no copy of a large video, earlier record intact.
    except OSError as exc:
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
        return f'earlier output could not be linked: {type(exc).__name__}'
    # Measure the linked file itself, so the check and the reused bytes cannot diverge.
    if ((extension != '.flac' and path.stat().st_ino != old.stat().st_ino) or
            path.stat().st_size != evidence['bytes'] or
            sha256(path) != evidence['sha256']):
        path.unlink()
        folder.rmdir()
        return 'earlier output changed since its verification'
    origin = {'cycle': previous['id'], 'source_id': source, 'path': str(old),
              'sha256': evidence['sha256'], 'bytes': evidence['bytes'],
              'checked_at': time.time()}
    evidence = {k: v for k, v in evidence.items() if k not in CYCLE_BOUND}
    store.reserve(cycle, source, path)
    store.source_state(cycle, source, 'writing' if keep_writing else 'complete',
                       {**evidence, 'source_id': source, 'reused_from': origin})
    return None


def reuse(store, cycle, previous, chosen, detention, extension, keep_writing=False):
    """Adopt every reusable earlier output; return the cycle's ``partial_rerip`` record."""
    record = {'of': previous['id'], 'status': 'full', 'reused': {}, 'read_again': {}}
    reason = mismatch(previous, store.cycle(cycle), chosen)
    if reason:
        record['reason'] = reason + '; the whole disc is read again'
        store.record(cycle, KEY, record)
        return record
    if any(s['state'] in ('released', 'deleted', 'deleting', 'queued', 'writing')
           for s in store.sources(previous['id'])):
        record['reason'] = 'earlier cycle has published, deleted or unfinished outputs; the whole disc is read again'
        store.record(cycle, KEY, record)
        return record
    for source in chosen:
        try:
            why = adopt(store, cycle, previous, source, detention, extension, keep_writing)
        except OSError as exc:  # Unreadable earlier output: read the source again.
            why = f'earlier output could not be checked: {type(exc).__name__}'
            stale = detention / cycle / f'source-{source}' / f'DETAINED_{cycle}_source{source}{extension}'
            if not store.source(cycle, source) and stale.is_file() and not stale.is_symlink():
                stale.unlink()
                stale.parent.rmdir()
        if why:
            record['read_again'][str(source)] = why
        else:
            record['reused'][str(source)] = {'cycle': previous['id'], 'source_id': source}
    record['status'] = 'partial' if record['reused'] else 'full'
    store.record(cycle, KEY, record)
    if record['reused']:
        before = json.loads(store.cycle(previous['id'])['evidence']).get('superseded_by', [])
        store.record(previous['id'], 'superseded_by', [*before, {
            'cycle': cycle, 'reused': sorted(int(s) for s in record['reused']), 'at': time.time()}])
    return record


def _folder(state):
    folder = Path(state) / FOLDER
    if folder.is_symlink():
        raise ValueError('unsafe re-rip request folder')
    return folder


def arm(state, store, cycle, *, actor='local-operator'):
    """Name the earlier cycle the next inserted disc continues. Replaces an armed one."""
    row = store.cycle(cycle) if isinstance(cycle, str) else None
    if not row or row['state'] not in REUSABLE_PREVIOUS:
        raise ValueError('only a cycle in review can be re-ripped')
    if json.loads(row['evidence']).get('simulated') is not False:
        raise ValueError('only a physical extraction can be re-ripped')
    sources = store.sources(cycle)
    if not any(s['state'] in ('failed', 'interrupted') for s in sources):
        raise ValueError('this cycle has no failed source to re-rip')
    request = {'id': uuid.uuid4().hex, 'state': 'armed', 'cycle': cycle,
               'at': time.time(), 'actor': actor}
    durable_json(_folder(state) / ARMED, request)
    return request


def armed(state, *, now=None):
    """The armed request, or None when there is none or it expired."""
    path = _folder(state) / ARMED
    if path.is_symlink() or not path.is_file():
        return None
    try:
        request = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    now = time.time() if now is None else now
    if request.get('state') != 'armed' or now - request.get('at', 0) >= EXPIRES:
        return None
    return request


def summary(state, store, *, now=None):
    """The armed request for display: disc name, titles to read, expiry; or None."""
    request = armed(state, now=now)
    if not request:
        return None
    row = store.cycle(request['cycle'])
    if not row:
        return None
    evidence = json.loads(row['evidence'])
    # The drive's own disc name; a vision guess may be wrong.
    metadata = evidence.get('drive_disc_metadata')
    name = metadata.get('2') or metadata.get('30') if isinstance(metadata, dict) else None
    return {**request, 'expires_at': request['at'] + EXPIRES, 'label': name or None,
            'titles': [s['source_id'] for s in store.sources(request['cycle'])
                       if s['state'] in ('failed', 'interrupted')]}


def disarm(state):
    path = _folder(state) / ARMED
    if path.is_file() and not path.is_symlink():
        path.unlink()


def take(state, insertion, *, now=None):
    """Host side: consume the armed request for one insertion; return the earlier cycle ID."""
    request = armed(state, now=now)
    path = _folder(state) / ARMED
    if path.is_file() and not path.is_symlink():
        # One-shot: an expired or unreadable request is discarded, never applied later.
        try:
            stored = json.loads(path.read_text())
        except (OSError, ValueError):
            stored = {}
        stored = stored if isinstance(stored, dict) else {}
        name = stored.get('id') if isinstance(stored.get('id'), str) and stored['id'].isalnum() else uuid.uuid4().hex
        durable_json(_folder(state) / f'{name}.json', {**stored,
                     'state': 'consumed' if request else 'expired',
                     'insertion': insertion, 'consumed_at': time.time()})
        path.unlink()
    return request['cycle'] if request else None
