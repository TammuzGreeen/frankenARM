import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from uarm.benchmark import BenchmarkMode, cleanup, durable_json, history, manifest, reconcile_runs, run_benchmark
from uarm.store import Store
from uarm.benchmark_summary import summarize

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'uarm.db')
        self.cycle = self.store.create('/dev/fixture', 'movie', {'simulated': False})
        folder = self.root / 'detention' / self.cycle / 'source-1'
        folder.mkdir(parents=True)
        self.path = folder / f'DETAINED_{self.cycle}_source1.mkv'
        self.path.write_bytes(b'fixture media, not a rip')
        self.store.reserve(self.cycle, 1, self.path)
        self.store.source_state(self.cycle, 1, 'complete', {'verified': True})
        self.terminal = [{'engram': {'status': 'complete', 'job': {'state': 'completed'}}}]

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_durable_report_then_exact_manifest_cleanup(self):
        neighbor = self.path.parent / 'someone-elses-file.mkv'
        neighbor.write_bytes(b'untouched')
        entries = manifest(self.store, self.cycle, self.root)
        self.assertEqual(len(entries), 1)
        report = self.root / 'report.json'
        durable_json(report, {'cycle': self.cycle, 'manifest': entries, 'results': self.terminal})
        self.assertEqual(json.loads(report.read_text())['cycle'], self.cycle)
        outcome = cleanup(self.root, self.cycle, entries, evidence_saved=report.exists(),
                          reports=self.terminal)
        self.assertEqual(outcome['removed'], [str(self.path)])
        self.assertFalse(self.path.exists())
        self.assertEqual(neighbor.read_bytes(), b'untouched')

    def test_missing_diagnostics_or_pending_engram_keeps_all_media(self):
        entries = manifest(self.store, self.cycle, self.root)
        for saved, reports in ((False, self.terminal),
                               (True, [{'engram': {'status': 'unavailable'}}]),
                               (True, [{'engram': {'status': 'unresolved', 'job': {'state': 'review_needed'}}}])):
            result = cleanup(self.root, self.cycle, entries,
                             evidence_saved=saved, reports=reports)
            self.assertTrue(result['blocked'])
            self.assertTrue(self.path.exists())

    def test_missing_policy_and_failed_source_block_cleanup(self):
        entries = manifest(self.store, self.cycle, self.root)
        self.assertTrue(cleanup(self.root, self.cycle, entries, evidence_saved=True,
                                reports=[None])['blocked'])
        self.store.source_state(self.cycle, 1, 'failed', {'verified': False})
        outcome = cleanup(self.root, self.cycle, entries, evidence_saved=True,
                          reports=self.terminal, sources=self.store.sources(self.cycle))
        self.assertTrue(outcome['blocked'])
        self.assertTrue(self.path.exists())

    def test_changed_file_and_symlink_never_deleted(self):
        entries = manifest(self.store, self.cycle, self.root)
        self.path.write_bytes(b'changed since manifest')
        self.assertEqual(cleanup(self.root, self.cycle, entries, evidence_saved=True,
                                 reports=self.terminal)['residual'], [str(self.path)])
        self.path.unlink()
        outside = self.root / 'outside.mkv'
        outside.write_bytes(b'outside')
        self.path.symlink_to(outside)
        self.assertEqual(cleanup(self.root, self.cycle, entries, evidence_saved=True,
                                 reports=self.terminal)['residual'], [str(self.path)])
        self.assertEqual(outside.read_bytes(), b'outside')

    def test_enabled_configuration_survives_new_instance_and_requires_explicit_end(self):
        mode = BenchmarkMode(self.root)
        self.assertFalse(mode.enabled())
        mode.enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        self.assertTrue(BenchmarkMode(self.root).enabled())
        with self.assertRaises(ValueError):
            mode.enable(drive='/dev/sr1', generic='/dev/sg1', camera='/dev/video0')
        mode.disable()
        self.assertFalse(BenchmarkMode(self.root).enabled())

    def test_owned_run_persists_evidence_before_cleanup_without_release(self):
        mode = BenchmarkMode(self.root / 'isolated')
        mode.enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        photo = mode.root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
        photo.parent.mkdir()
        photo.write_bytes(b'\xff\xd8' + b'x' * 500 + b'\xff\xd9')
        async def fake_rip(store, root, **kwargs):
            self.assertEqual(kwargs['mode'], 'benchmark')
            cycle = store.create('/dev/sr0', 'movie', {'simulated': False})
            path = root / 'detention' / cycle / 'source-1' / f'DETAINED_{cycle}_source1.mkv'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'fixture')
            store.reserve(cycle, 1, path)
            store.source_state(cycle, 1, 'complete', {'verified': True})
            store.record(cycle, 'policy_source_1', {
                'source_id': 1,
                'classification': 'DIRECT_PUBLISH_VISION',
                'engram': {'status': 'complete', 'job': {'state': 'completed'}}})
            store.state(cycle, 'review')
            return cycle, None
        report, outcome = asyncio.run(run_benchmark(mode.root, camera='/dev/video0',
            snapshot=photo, rip=fake_rip, engram=object(), drive='/dev/sr0',
            generic='/dev/sg0', category='movie', makemkv=''))
        run = mode.root / 'runs' / report['run_id']
        self.assertEqual(len(outcome['removed']), 1)
        self.assertTrue((run / 'report.json').is_file())
        self.assertTrue((run / 'cleanup.json').is_file())
        self.assertFalse(Path(outcome['removed'][0]).exists())
        self.assertTrue(BenchmarkMode(mode.root).enabled())
        listed = history(mode.root)
        self.assertEqual([entry['run_id'] for entry in listed], [report['run_id']])
        self.assertEqual(listed[0]['total_bytes'], len(b'fixture'))
        self.assertEqual(reconcile_runs(mode.root), [report['run_id']])
        self.assertTrue(outcome['blocked'])  # Fixture has no proven Engram copy cleanup.

    def test_crash_journal_is_reported_without_deleting_media(self):
        mode = BenchmarkMode(self.root / 'isolated')
        run_id = 'a' * 32
        run = mode.root / 'runs' / run_id
        run.mkdir(parents=True)
        durable_json(run / 'report.json', {'run_id': run_id, 'started_at': 1,
             'category': 'movie', 'drive': '/dev/fixture', 'results': [], 'manifest': []})
        durable_json(run / 'cleanup.json', {'state': 'pending'})
        self.assertEqual(reconcile_runs(mode.root), [run_id])
        self.assertTrue(self.path.exists())

    def test_summary_exposes_ambiguous_run_without_claiming_a_rip(self):
        report = {'run_id': 'a' * 32, 'cycle': 'b' * 32, 'category': 'movie',
                  'evidence': {'snapshot_reference': '/state/snapshots/disc.jpg',
                               'recognition': [{'model': 'one', 'fields': {'series': 'Voyager'}},
                                               {'model': 'two', 'error': 'invalid episodes'}],
                               'source_plan': {'source_inventory': [{'source_id': i} for i in range(4)],
                                               'selected': [], 'deferred': [0, 1, 2, 3],
                                               'reason': 'ambiguous source structure'},
                               'tray_open': {'action': 'open'}},
                  'sources': [], 'manifest': [], 'results': []}
        summary = summarize(report, {'removed': [], 'residual': [], 'blocked': ['no verified output']})
        self.assertEqual(summary['detected_sources'], 4)
        self.assertEqual(summary['extracted_sources'], 0)
        self.assertEqual(summary['vision'][1]['error'], 'invalid episodes')
        self.assertIn('not yet qualified', summary['tray_open'])
        self.assertEqual(summary['detention_reason'], 'ambiguous source structure')
