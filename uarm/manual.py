"""Host-side execution of explicit Web requests; Web never mounts production media."""
import json
import re
import sqlite3
import uuid
from pathlib import Path

from .runtime import durable_json
from .store import Store
from .audio_tags import planned_tags
from .findings import correct
from .workflow import destination, release


def request(root, store, cycle, source, action, category=None, facts=None, *, actor='local-operator'):
    if action not in ('detain','correct','publish','delete') or not re.fullmatch('[0-9a-f]{32}', cycle):
        raise ValueError('invalid manual request')
    row = store.source(cycle, source)
    if not row or row['state'] in ('released', 'deleted', 'deleting'):
        raise ValueError('source is not an unpublished detained item')
    scope = json.loads(store.cycle(cycle)['evidence'])
    if scope.get('execution_mode') == 'benchmark':
        raise ValueError('benchmark media cannot be published')
    if action != 'detain' and row['state'] in ('queued','writing'):
        raise ValueError('media processing must finish before this action')
    if action in ('correct','publish') and (
            category not in ('movie','tv','music','audiobook') or
            not isinstance(facts, dict) or facts.get('source_id') != source):
        raise ValueError('explicit category and source-bound identity required')
    payload = {'cycle':cycle, 'source_id':source, 'action':action,
               'category':category, 'facts':facts or {}, 'state':'requested', 'actor':actor}
    identifier = uuid.uuid4().hex
    store.set_intent(cycle, source, action, {
        'request_id': identifier if action != 'detain' else None,
        'category':category, 'facts':facts or {}, 'actor':actor,
        'outstanding_technical': json.loads(row['evidence']) if action == 'publish' else None})
    if action == 'detain':
        return {'state':'detained', 'cycle':cycle, 'source_id':source}
    folder = Path(root) / 'manual-requests'
    durable_json(folder / (identifier + '.json'), {'id':identifier, **payload})
    return {'state':'requested', 'id': identifier}


def publish_all(root, store, cycle, category, facts, *, actor='local-operator'):
    """Queue every finished track of an audio disc as a verified, tagged release.

    Everything is checked before anything is queued; the host still verifies and
    publishes each track on its own.
    """
    if category not in ('music', 'audiobook'):
        raise ValueError('publishing all tracks is for audio discs')
    record = correct(store, cycle, category, facts, actor=actor)
    sources = store.sources(cycle)
    tracks = [row['source_id'] for row in sources if row['state'] == 'complete']
    if not tracks:
        raise ValueError('no finished track is waiting for publication')
    audio = json.loads(store.cycle(cycle)['evidence']).get('audio_metadata', {})
    titles = audio.get('facts', {}).get('track_titles', {})
    items = {}
    for track in tracks:
        item = {**{k: v for k, v in record['facts'].items() if k != 'episodes'},
                'source_id': track, 'track': track, 'track_total': len(sources)}
        if titles.get(str(track)):
            item['track_title'] = titles[str(track)]
        destination(category, item, track)
        planned_tags(category, item)
        items[track] = item
    queued, refused = [], []
    for track, item in items.items():
        try:
            queued.append(request(root, store, cycle, track, 'correct', category, item,
                                  actor=actor)['id'])
        except (ValueError, KeyError) as exc:
            refused.append({'source_id': track, 'reason': str(exc)[:160]})
    return {'queued': queued, 'refused': refused, 'not_ready': len(sources) - len(tracks)}


def apply(root, store, entry, publish_root):
    cycle, source = entry['cycle'], entry['source_id']
    row = store.source(cycle, source)
    intent = store.intent(cycle, source)
    if (not row or not intent or intent['intent'] != entry['action'] or
            json.loads(intent['facts']).get('request_id') != entry['id']):
        raise ValueError('manual request superseded or source missing')
    action = entry['action']
    if row['state'] == 'released':
        if action == 'delete':
            raise ValueError('published media cannot be deleted')
        return {'state':'completed', 'path':row['released_path']}
    if action == 'delete':
        from .deletion import delete
        return delete(store, entry)
    if action == 'correct' and row['state'] != 'complete':
        return {'state':'detained', 'reason':'technical verification incomplete; correction retained'}
    facts, category = entry['facts'], entry['category']
    target = release(store, cycle, source, publish_root, category, facts,
        manual_correction=True, manual_override=action == 'publish', request_id=entry['id'])
    store.record(cycle, 'manual_release_' + str(source), {
        'action':action, 'path':str(target), 'category':category, 'facts':facts,
        'outstanding_technical': json.loads(row['evidence']) if action == 'publish' else None,
        'request_id':entry['id'], 'actor':entry.get('actor')})
    return {'state':'completed', 'path':str(target)}


def process_requests(state, publish_root):
    """No drive needed. A failed request is retained, never replayed blindly."""
    folder = Path(state) / 'manual-requests'
    reports = []
    with Store(Path(state) / 'uarm.db') as store:
        from .deletion import operation, resume
        # Only durable deletion journals are resumable, including requests
        # marked attempted or blocked before a crash. Never replay publication.
        for journal in list(store.db.execute("SELECT * FROM manual_deletions WHERE phase!='completed'")):
            try:
                resume(store, dict(journal))
            except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
                reports.append({'state':'deletion_pending', 'id':journal['request_id'],
                                'reason':str(exc)[:180]})
        # Interrupted after SQL commit but before removing detained link:
        # only finish cleanup when the exact published inode still exists.
        for row in store.db.execute("SELECT * FROM sources WHERE state='released'"):
            original, target = Path(row['path']), Path(row['released_path'] or '')
            pending = target.parent / ('.pending-' + row['cycle_id'] + '-' + str(row['source_id']))
            if pending.is_symlink() or not pending.is_file() or target.is_symlink():
                continue
            if not target.is_file():
                # A missing final name might mean the external publication
                # helper already moved it. Never republish on guesswork.
                store.record(row['cycle_id'], 'publication_recovery_' + str(row['source_id']),
                    {'status':'requires_manual_review', 'reason':'pending link without final path',
                     'pending':str(pending), 'target':str(target)})
                continue
            if (pending.stat().st_dev, pending.stat().st_ino) != (
                    target.stat().st_dev, target.stat().st_ino):
                store.record(row['cycle_id'], 'publication_recovery_' + str(row['source_id']),
                    {'status':'requires_manual_review', 'reason':'destination occupied by different inode',
                     'pending':str(pending), 'target':str(target)})
                continue
            if original.is_file() and not original.is_symlink() and (
                    original.stat().st_dev, original.stat().st_ino) == (
                    pending.stat().st_dev, pending.stat().st_ino):
                original.unlink()
            pending.unlink()
        if not folder.is_dir() or folder.is_symlink():
            return reports
        for path in sorted(folder.glob('*.json')):
            if path.is_symlink() or not re.fullmatch(r'[0-9a-f]{32}\.json', path.name):
                continue
            try:
                entry = json.loads(path.read_text())
                if entry.get('id') != path.stem:
                    continue
                journal = operation(store, path.stem) if entry.get('action') == 'delete' else None
                if journal:
                    if journal['phase'] == 'completed' and entry.get('state') == 'completed':
                        continue
                    result = ({'state':'completed', 'deleted':journal['original']} if
                              journal['phase'] == 'completed' else
                              {'state':'deletion_pending', 'reason':'durable deletion recovery pending'})
                    durable_json(path, {**entry, **result})
                    reports.append(result)
                    continue
                if entry.get('state') != 'requested' or entry.get('id') != path.stem:
                    continue
                # Mark attempted before touching media, so a crash cannot replay
                # a non-idempotent publication or deletion.
                durable_json(path, {**entry, 'state':'attempted'})
                try:
                    result = apply(state, store, entry, publish_root)
                except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
                    result = {'state':'blocked', 'reason':str(exc)[:180]}
                    if entry.get('action') == 'delete':
                        try:
                            if operation(store, entry['id']):
                                result['state'] = 'deletion_pending'
                        except sqlite3.Error:
                            pass  # No unsafe retry when even the journal cannot be read.
                durable_json(path, {**entry, **result})
                reports.append(result)
            except (ValueError, OSError, KeyError, TypeError):
                continue
    return reports
