"""Restart-safe deletion of exactly one detained source, never a directory.

SQL authorizes and journals the operation before filesystem changes. A durable
same-directory hard link preserves the media until the deletion decision and
audit commit. Only then are both links removed. Recovery resumes only journaled
deletions; an unrelated attempted Web action is never replayed.
"""
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('deletion requires a regular owned file')
    return [info.st_dev, info.st_ino, info.st_size]


def operation(store, request_id):
    row = store.db.execute('SELECT * FROM manual_deletions WHERE request_id=?',
                           (request_id,)).fetchone()
    return dict(row) if row else None


def _paths(store, row):
    source = store.source(row['cycle_id'], row['source_id'])
    scope = json.loads(store.cycle(row['cycle_id'])['evidence'])
    root = Path(scope.get('detention_root', store.path.parent / 'detention'))
    original, staged = Path(row['original']), Path(row['staged'])
    if (not re.fullmatch('[0-9a-f]{32}', row['request_id']) or
            not re.fullmatch('[0-9a-f]{32}', row['cycle_id']) or
            not source or source['path'] != str(original) or not root.is_absolute() or
            original.parent != root / row['cycle_id'] / f"source-{row['source_id']}" or
            original.name != f"DETAINED_{row['cycle_id']}_source{row['source_id']}{original.suffix}" or
            staged != original.parent / ('.delete-' + row['request_id'] + original.suffix) or
            any(p.is_symlink() for p in (original.parent, *original.parents))):
        raise ValueError('unsafe or changed deletion ownership')
    expected = json.loads(row['identity'])
    for path in (original, staged):
        if path.exists() or path.is_symlink():
            if identity(path) != expected:
                raise ValueError('deletion path occupied by a different file')
    return original, staged


def _metadata(store, row, phase):
    """Caller owns the SQL transaction; source retention and audit commit together."""
    cycle, source = row['cycle_id'], row['source_id']
    current = store.source(cycle, source)
    evidence = json.loads(current['evidence'])
    # Once cleanup is committed, existence is intentionally indeterminate
    # until recovery/finalization: never claim bytes are retained after an
    # interrupted unlink, nor claim absence while a staged link still exists.
    retained = True if phase == 'prepared' else False if phase == 'completed' else None
    evidence.update(retained_media=retained,
        deletion={'request_id':row['request_id'], 'phase':phase,
                  'cleanup_pending':phase == 'committed',
                  'retained_paths':[] if phase == 'completed' else [row['original'], row['staged']]})
    store.db.execute('UPDATE sources SET state=?,evidence=? WHERE cycle_id=? AND source_id=?',
        ('deleted' if phase == 'completed' else 'deleting', json.dumps(evidence), cycle, source))
    scope = json.loads(store.cycle(cycle)['evidence'])
    committed = row.get('committed_at')
    completed = row.get('completed_at')
    if phase == 'committed':
        committed = committed or datetime.now(timezone.utc).isoformat()
    if phase == 'completed':
        completed = completed or datetime.now(timezone.utc).isoformat()
    audit = {'path':row['original'], 'staged':row['staged'], 'request_id':row['request_id'],
             'actor':row['actor'], 'at':completed or committed or row['requested_at'],
             'requested_at':row['requested_at'], 'committed_at':committed, 'completed_at':completed, 'phase':phase,
             'retained_media':retained, 'cleanup_pending':phase == 'committed'}
    scope['manual_delete_' + str(source)] = audit
    if phase == 'completed':
        scope['manual_deleted_' + str(source)] = audit
    store.db.execute('UPDATE cycles SET evidence=? WHERE id=?', (json.dumps(scope), cycle))
    store.db.execute('UPDATE manual_deletions SET phase=?,committed_at=?,completed_at=? WHERE request_id=?',
                     (phase, committed, completed, row['request_id']))


def prepare(store, entry):
    """No filesystem mutation until this transaction has durably committed."""
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        cycle, source = entry['cycle'], entry['source_id']
        current = store.source(cycle, source)
        intent = store.intent(cycle, source)
        if (not current or current['state'] not in ('complete', 'failed', 'interrupted') or
                not intent or intent['intent'] != 'delete' or
                json.loads(intent['facts']).get('request_id') != entry['id']):
            raise ValueError('source or deletion intent changed')
        original = Path(current['path'])
        row = {'request_id':entry['id'], 'cycle_id':cycle, 'source_id':source,
               'phase':'prepared', 'original':str(original),
               'staged':str(original.parent / ('.delete-' + entry['id'] + original.suffix)),
               'identity':json.dumps(identity(original)), 'actor':json.loads(intent['facts']).get('actor'),
               'requested_at':datetime.now(timezone.utc).isoformat(), 'committed_at':None, 'completed_at':None}
        _paths(store, row)
        if Path(row['staged']).exists():
            raise ValueError('unjournaled deletion staging path already exists')
        store.db.execute('INSERT INTO manual_deletions '
            '(request_id,cycle_id,source_id,phase,original,staged,identity,actor,requested_at) VALUES (?,?,?,?,?,?,?,?,?)',
            tuple(row[key] for key in ('request_id','cycle_id','source_id','phase',
                                       'original','staged','identity','actor','requested_at')))
        _metadata(store, row, 'prepared')
    return row


def commit_decision(store, row):
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        row = operation(store, row['request_id'])
        if row['phase'] in ('committed', 'completed'):
            return
        current = store.source(row['cycle_id'], row['source_id'])
        if not current or current['state'] != 'deleting':
            raise ValueError('source state changed during staged deletion')
        _metadata(store, row, 'committed')


def finish(store, row):
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        row = operation(store, row['request_id'])
        if row['phase'] == 'completed':
            return
        if row['phase'] != 'committed':
            raise ValueError('deletion decision has not committed')
        if store.source(row['cycle_id'], row['source_id'])['state'] != 'deleting':
            raise ValueError('source state changed before deletion completion')
        _metadata(store, row, 'completed')


def resume(store, row):
    row = operation(store, row['request_id'])
    if row['phase'] == 'completed':
        return {'state':'completed', 'deleted':row['original']}
    if store.source(row['cycle_id'], row['source_id'])['state'] != 'deleting':
        raise ValueError('source state changed; deletion cleanup refused')
    original, staged = _paths(store, row)
    if row['phase'] == 'prepared':
        if not original.is_file():
            raise ValueError('prepared deletion lost original; staging retained for manual recovery')
        if not staged.exists():
            os.link(original, staged, follow_symlinks=False)
        descriptor = os.open(staged, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        sync_directory(original.parent)
        commit_decision(store, row)
        row = operation(store, row['request_id'])
        if row['phase'] == 'completed':
            return {'state':'completed', 'deleted':row['original']}
    if row['phase'] != 'committed':
        raise ValueError('unknown deletion journal phase')
    # Recheck identities after the metadata commit. Never unlink a replacement.
    original, staged = _paths(store, row)
    for path in (original, staged):
        if path.exists():
            if identity(path) != json.loads(row['identity']):
                raise ValueError('source replaced during deletion cleanup')
            path.unlink()
        # Also sync on recovery when the name is already absent: a previous
        # unlink may have succeeded just before its directory fsync failed.
        sync_directory(path.parent)
    finish(store, row)
    return {'state':'completed', 'deleted':str(original)}


def delete(store, entry):
    row = operation(store, entry['id']) or prepare(store, entry)
    return resume(store, row)
