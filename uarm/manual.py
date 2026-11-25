"""Host-side execution of explicit Web requests; Web never mounts production media."""
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .benchmark import durable_json
from .store import Store
from .workflow import release


def request(root, store, cycle, source, action, category=None, facts=None, *, actor='local-operator'):
    if action not in ('detain','correct','publish','delete') or not re.fullmatch('[0-9a-f]{32}', cycle):
        raise ValueError('invalid manual request')
    row = store.source(cycle, source)
    if not row or row['state'] in ('released', 'deleted'):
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


def apply(root, store, entry, publish_root):
    cycle, source = entry['cycle'], entry['source_id']
    row = store.source(cycle, source)
    intent = store.intent(cycle, source)
    if (not row or not intent or intent['intent'] != entry['action'] or
            json.loads(intent['facts']).get('request_id') != entry['id']):
        raise ValueError('manual request superseded or source missing')
    action = entry['action']
    if row['state'] == 'released':
        return {'state':'completed', 'path':row['released_path']}
    if action == 'delete':
        scope = json.loads(store.cycle(cycle)['evidence'])
        path = Path(row['path'])
        detention = Path(scope.get('detention_root', store.path.parent / 'detention'))
        if (not path.is_file() or path.is_symlink() or
                any(p.is_symlink() for p in path.parents) or
                path.parent.resolve() != detention / cycle / f'source-{source}' or
                path.name != f'DETAINED_{cycle}_source{source}{path.suffix}' or
                row['state'] not in ('complete','failed','interrupted')):
            raise ValueError('detained file ownership unavailable for deletion')
        with store.db:
            store.db.execute('BEGIN IMMEDIATE')
            current = store.source(cycle, source)
            current_intent = store.intent(cycle, source)
            if (current['state'] != row['state'] or not current_intent or
                    current_intent['intent'] != 'delete' or
                    json.loads(current_intent['facts']).get('request_id') != entry['id']):
                raise ValueError('source or deletion intent changed')
            path.unlink()
            evidence = {**json.loads(row['evidence']), 'retained_media': False}
            store.db.execute("UPDATE sources SET state='deleted',evidence=? "
                             "WHERE cycle_id=? AND source_id=?",
                             (json.dumps(evidence), cycle, source))
            scope['manual_deleted_' + str(source)] = {
                'path':str(path), 'request_id':entry['id'], 'actor':entry.get('actor'),
                'at': datetime.now(timezone.utc).isoformat()}
            store.db.execute('UPDATE cycles SET evidence=? WHERE id=?', (json.dumps(scope), cycle))
        return {'state':'completed', 'deleted':str(path)}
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
                if entry.get('state') != 'requested' or entry.get('id') != path.stem:
                    continue
                # Mark attempted before touching media, so a crash cannot replay
                # a non-idempotent publication or deletion.
                durable_json(path, {**entry, 'state':'attempted'})
                try:
                    result = apply(state, store, entry, publish_root)
                except (ValueError, OSError, KeyError) as exc:
                    result = {'state':'blocked', 'reason':str(exc)[:180]}
                durable_json(path, {**entry, **result})
                reports.append(result)
            except (ValueError, OSError, KeyError, TypeError):
                continue
    return reports
