import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm import deletion
from uarm.benchmark import durable_json
from uarm.manual import apply, process_requests, request
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class Crash(BaseException):
    pass


class FaultConnection:
    """One actual SQLite execute/commit boundary fails, before or after commit."""
    def __init__(self, connection, *, sql=None, occurrence=1, commit=None, after_commit=False):
        self.connection = connection
        self.sql, self.occurrence, self.fail_commit = sql, occurrence, commit
        self.matches, self.commits, self.after_commit = 0, 0, after_commit

    def __getattr__(self, key):
        return getattr(self.connection, key)

    def execute(self, sql, args=()):
        if self.sql and sql.startswith(self.sql):
            self.matches += 1
            if self.matches == self.occurrence:
                raise sqlite3.OperationalError('injected SQLite write failure')
        return self.connection.execute(sql, args)

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        if kind:
            self.connection.rollback()
            return False
        self.commits += 1
        if self.commits == self.fail_commit:
            if self.after_commit:
                self.connection.commit()
            else:
                self.connection.rollback()
            raise sqlite3.OperationalError('injected SQLite commit acknowledgement failure')
        self.connection.commit()


class DeleteRecoveryTests(unittest.TestCase):
    def make_fixture(self, root):
        store = Store(root/'uarm.db')
        photo = root/'snapshots'/'fixture.jpg'
        photo.parent.mkdir()
        photo.write_bytes(b'retained synthetic photograph')
        other = root/'detained'/'other-job'/'other.mkv'
        other.parent.mkdir(parents=True)
        other.write_bytes(b'other attempt; do not delete')
        cycle = store.create('fixture-drive', 'movie', {'simulated':False,
            'detention_root':str(root/'detained'), 'snapshot_reference':str(photo),
            'identification':{'title':'Keep this record'}})
        path = root/'detained'/cycle/'source-1'/f'DETAINED_{cycle}_source1.mkv'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'disposable media, NEVER a physical rip')
        store.reserve(cycle, 1, path)
        store.source_state(cycle, 1, 'failed',
                           {'retained_media':True, 'verified':False, 'technical':'retain me'})
        store.state(cycle, 'review')
        result = request(root, store, cycle, 1, 'delete', actor='fixture-reviewer')
        request_path = root/'manual-requests'/(result['id']+'.json')
        entry = json.loads(request_path.read_text())
        durable_json(request_path, {**entry, 'state':'attempted'})
        return store, cycle, path, entry, request_path

    def restart_and_check(self, store, root, cycle, path, entry, request_path):
        interrupted = deletion.operation(store, entry['id'])
        if interrupted:
            pending = json.loads(store.source(cycle,1)['evidence'])
            if interrupted['phase'] == 'prepared':
                self.assertTrue(pending['retained_media'])
                self.assertTrue(path.exists())
            elif interrupted['phase'] == 'committed':
                self.assertIsNone(pending['retained_media'])
                self.assertTrue(pending['deletion']['cleanup_pending'])
                audit = json.loads(store.cycle(cycle)['evidence'])['manual_delete_1']
                self.assertEqual(audit['phase'], 'committed')
                self.assertEqual(audit['request_id'], entry['id'])
            else:
                self.assertFalse(pending['retained_media'])
        store.close()
        process_requests(root, root/'released')
        with Store(root/'uarm.db') as reader:
            source = reader.source(cycle, 1)
            evidence = json.loads(source['evidence'])
            scope = json.loads(reader.cycle(cycle)['evidence'])
            journal = deletion.operation(reader, entry['id'])
            self.assertEqual(evidence['technical'], 'retain me')
            self.assertEqual(scope['identification']['title'], 'Keep this record')
            self.assertEqual(Path(scope['snapshot_reference']).read_bytes(), b'retained synthetic photograph')
            self.assertEqual((root/'detained'/'other-job'/'other.mkv').read_bytes(), b'other attempt; do not delete')
            if journal:
                self.assertEqual(journal['phase'], 'completed')
                self.assertEqual(source['state'], 'deleted')
                self.assertFalse(evidence['retained_media'])
                self.assertFalse(path.exists())
                self.assertFalse(Path(journal['staged']).exists())
                audit = scope['manual_deleted_1']
                self.assertEqual(audit['actor'], 'fixture-reviewer')
                self.assertEqual(audit['request_id'], entry['id'])
                self.assertEqual(audit['at'], journal['completed_at'])
                self.assertEqual(audit['requested_at'], journal['requested_at'])
                self.assertEqual(audit['committed_at'], journal['committed_at'])
                self.assertLessEqual(audit['requested_at'], audit['committed_at'])
                self.assertLessEqual(audit['committed_at'], audit['completed_at'])
                self.assertEqual(json.loads(request_path.read_text())['state'], 'completed')
            else:
                # No durable authorization committed: no media was touched.
                self.assertEqual(source['state'], 'failed')
                self.assertTrue(evidence['retained_media'])
                self.assertTrue(path.is_file())
                self.assertNotIn('manual_deleted_1', scope)
            self.assertEqual(len(scope['manual_history']), 1)
        # A second recovery is idempotent, not another deletion/audit action.
        process_requests(root, root/'released')

    def test_sql_write_and_commit_failures_at_every_journal_phase(self):
        faults = [
            *({'sql':'BEGIN IMMEDIATE', 'occurrence':n} for n in (1,2,3)),
            {'sql':'INSERT INTO manual_deletions'},
            *({'sql':sql, 'occurrence':n} for sql in (
                'UPDATE sources SET state=', 'UPDATE cycles SET evidence=',
                'UPDATE manual_deletions SET phase=') for n in (1,2,3)),
            *({'commit':n, 'after_commit':after} for n in (1,2,3) for after in (False,True)),
        ]
        for fault in faults:
            with self.subTest(fault=fault), tempfile.TemporaryDirectory(dir=STATE) as tmp:
                root = Path(tmp)
                store, cycle, path, entry, request_path = self.make_fixture(root)
                store.db = FaultConnection(store.db, **fault)
                with self.assertRaises(sqlite3.OperationalError):
                    apply(root, store, entry, root/'released')
                self.restart_and_check(store, root, cycle, path, entry, request_path)

    def test_filesystem_errors_and_crashes_at_each_boundary(self):
        boundaries = ['prepare', 'link', 'file_fsync', 'stage_fsync', 'commit_decision',
                      'original_unlink', 'original_fsync', 'staged_unlink', 'staged_fsync', 'finish']
        for boundary in boundaries:
            for after in (False, True):
                with self.subTest(boundary=boundary, after=after), tempfile.TemporaryDirectory(dir=STATE) as tmp:
                    root = Path(tmp)
                    store, cycle, original, entry, request_path = self.make_fixture(root)
                    target = {
                        'prepare':'uarm.deletion.prepare',
                        'link':'uarm.deletion.os.link',
                        'file_fsync':'uarm.deletion.os.fsync',
                        'stage_fsync':'uarm.deletion.sync_directory',
                        'commit_decision':'uarm.deletion.commit_decision',
                        'original_unlink':'uarm.deletion.Path.unlink',
                        'original_fsync':'uarm.deletion.sync_directory',
                        'staged_unlink':'uarm.deletion.Path.unlink',
                        'staged_fsync':'uarm.deletion.sync_directory',
                        'finish':'uarm.deletion.finish',
                    }[boundary]
                    real = {
                        'prepare':deletion.prepare, 'link':deletion.os.link,
                        'file_fsync':deletion.os.fsync, 'stage_fsync':deletion.sync_directory,
                        'commit_decision':deletion.commit_decision, 'original_unlink':Path.unlink,
                        'original_fsync':deletion.sync_directory, 'staged_unlink':Path.unlink,
                        'staged_fsync':deletion.sync_directory, 'finish':deletion.finish,
                    }[boundary]
                    occurrence = {'original_fsync':2, 'staged_fsync':3, 'staged_unlink':2}.get(boundary, 1)
                    calls = 0
                    def fail(*args, **kwargs):
                        nonlocal calls
                        calls += 1
                        if calls == occurrence:
                            if after:
                                real(*args, **kwargs)
                                raise Crash('interrupted just after ' + boundary)
                            raise OSError('injected filesystem/boundary failure')
                        return real(*args, **kwargs)
                    with patch(target, side_effect=fail, autospec=True):
                        with self.assertRaises((OSError, Crash)):
                            apply(root, store, entry, root/'released')
                    self.restart_and_check(store, root, cycle, original, entry, request_path)

    def test_worker_recovers_blocked_delete_and_lost_result_write(self):
        for failure in ('commit', 'result'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir=STATE) as tmp:
                root = Path(tmp)
                store, cycle, original, entry, request_path = self.make_fixture(root)
                store.close()
                durable_json(request_path, entry)
                calls = 0
                def write(path, value):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        raise OSError('lost result JSON write')
                    return durable_json(path, value)
                context = (patch('uarm.deletion.commit_decision',
                                 side_effect=sqlite3.OperationalError('commit unavailable')) if
                           failure == 'commit' else patch('uarm.manual.durable_json', side_effect=write))
                with context:
                    process_requests(root, root/'released')
                with Store(root/'uarm.db') as reader:
                    journal = deletion.operation(reader, entry['id'])
                    self.assertIn(journal['phase'], ('prepared','completed'))
                process_requests(root, root/'released')
                with Store(root/'uarm.db') as reader:
                    self.assertEqual(reader.source(cycle, 1)['state'], 'deleted')
                    self.assertFalse(original.exists())
                    self.assertEqual(json.loads(request_path.read_text())['state'], 'completed')

    def test_recovery_refuses_replacement_and_keeps_both_files(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            store, cycle, original, entry, request_path = self.make_fixture(root)
            journal = deletion.prepare(store, entry)
            staged = Path(journal['staged'])
            staged.write_bytes(b'unrelated occupant; never delete')
            store.close()
            report = process_requests(root, root/'released')
            self.assertTrue(any(r['state'] == 'deletion_pending' for r in report))
            self.assertTrue(original.is_file())
            self.assertEqual(staged.read_bytes(), b'unrelated occupant; never delete')
            with Store(root/'uarm.db') as reader:
                self.assertTrue(json.loads(reader.source(cycle,1)['evidence'])['retained_media'])
                self.assertNotIn('manual_deleted_1', json.loads(reader.cycle(cycle)['evidence']))

    def test_published_source_and_deleting_intent_cannot_be_repurposed(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            store, cycle, original, entry, _ = self.make_fixture(root)
            try:
                store.source_state(cycle, 1, 'released', {'retained_media':True})
                with self.assertRaisesRegex(ValueError, 'published'):
                    apply(root, store, entry, root/'released')
                self.assertTrue(original.is_file())
                store.source_state(cycle, 1, 'failed', {'retained_media':True})
                deletion.prepare(store, entry)
                for action in ('publish','delete','detain'):
                    with self.assertRaises(ValueError):
                        store.set_intent(cycle, 1, action)
            finally:
                store.close()

    def test_recovery_does_not_unlink_a_source_whose_state_became_published(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            store, cycle, original, entry, _ = self.make_fixture(root)
            try:
                deletion.prepare(store, entry)
                store.source_state(cycle, 1, 'released', {'retained_media':True})
            finally:
                store.close()
            report = process_requests(root, root/'released')
            self.assertTrue(any(r['state'] == 'deletion_pending' for r in report))
            self.assertTrue(original.exists())

    def test_metadata_is_full_synchronous_and_preparation_is_reconciled_safely(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            store, cycle, original, entry, _ = self.make_fixture(root)
            try:
                self.assertEqual(store.db.execute('PRAGMA synchronous').fetchone()[0], 2)
                deletion.prepare(store, entry)
                store.reconcile()
                self.assertEqual(store.source(cycle, 1)['state'], 'deleting')
                self.assertTrue(original.exists())
            finally:
                store.close()
            process_requests(root, root/'released')
            with Store(root/'uarm.db') as reader:
                self.assertEqual(reader.source(cycle,1)['state'], 'deleted')

    def test_stale_recovery_snapshot_is_idempotent_and_keeps_original_audit_times(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            store, cycle, original, entry, _ = self.make_fixture(root)
            try:
                snapshot = deletion.prepare(store, entry)
                deletion.resume(store, snapshot)
                journal = deletion.operation(store, entry['id'])
                audit = json.loads(store.cycle(cycle)['evidence'])['manual_deleted_1']
                self.assertEqual(deletion.resume(store, snapshot)['state'], 'completed')
                self.assertEqual(deletion.operation(store, entry['id']), journal)
                self.assertEqual(json.loads(store.cycle(cycle)['evidence'])['manual_deleted_1'], audit)
                self.assertFalse(original.exists())
            finally:
                store.close()

    def test_abrupt_process_exit_recovers_wal_and_filesystem_boundaries(self):
        child = '''
import json, os, sys
from pathlib import Path
from uarm import deletion
from uarm.manual import apply
from uarm.store import Store
root, boundary = Path(sys.argv[1]), sys.argv[2]
entry = json.loads(next((root/'manual-requests').glob('*.json')).read_text())
if boundary in ('prepare','commit_decision'):
    real = getattr(deletion, boundary)
    def stop(*args, **kwargs):
        real(*args, **kwargs)
        os._exit(91)
    setattr(deletion, boundary, stop)
elif boundary == 'link':
    real = deletion.os.link
    def stop(*args, **kwargs):
        real(*args, **kwargs)
        os._exit(91)
    deletion.os.link = stop
elif boundary in ('original_unlink','staged_unlink'):
    real = Path.unlink
    def stop(path, *args, **kwargs):
        real(path, *args, **kwargs)
        if path.name.startswith('.delete-') == (boundary == 'staged_unlink'):
            os._exit(91)
    Path.unlink = stop
else:
    def stop(store, row):
        store.db.execute('BEGIN IMMEDIATE')
        deletion._metadata(store, row, 'completed')
        os._exit(91)  # deliberately abandon an uncommitted SQLite transaction
    deletion.finish = stop
with Store(root/'uarm.db') as store:
    apply(root, store, entry, root/'released')
'''
        for boundary in ('prepare','link','commit_decision','original_unlink','staged_unlink','final_sql'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory(dir=STATE) as tmp:
                root = Path(tmp)
                store, cycle, original, entry, request_path = self.make_fixture(root)
                store.close()
                result = subprocess.run([sys.executable, '-c', child, str(root), boundary],
                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 91, result.stderr)
                store = Store(root/'uarm.db')
                self.restart_and_check(store, root, cycle, original, entry, request_path)
