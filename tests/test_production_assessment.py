import asyncio
import hashlib
import json
import tempfile
import unittest
from presentation_fixtures import confirm_single
from pathlib import Path

from uarm.production_policy import assess
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class ProductionAssessmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'uarm.db')
        self.scan = self.root / 'scans' / 'fixture'
        self.scan.mkdir(parents=True)
        (self.scan / 'scan.txt').write_text('fixture scan, never a disc')
        self.photo = self.root / 'snapshots' / 'disc-fixture.jpg'
        self.photo.parent.mkdir()
        self.photo.write_bytes(b'\xff\xd8' + b'x' * 500 + b'\xff\xd9')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def make_cycle(self, observations, *, category='movie', confirmed=True):
        cycle = self.store.create('/dev/fixture', category, {
            'simulated': False, 'scan_reference': str(self.scan),
            'snapshot_reference': str(self.photo), 'photo_disc_confirmed': confirmed,
            'photo_scan_associated': confirmed, 'disc_format': 'dvd',
            'disc_structure': {'source_inventory': [{'source_id': 1, 'duration': 7200}]},
            'source_plan': {'selected': [1], 'deferred': []},
            'recognition': observations})
        path = self.root / 'detention' / cycle / 'source-1' / f'DETAINED_{cycle}_source1.mkv'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'synthetic bytes, not media')
        self.store.reserve(cycle, 1, path)
        self.store.source_state(cycle, 1, 'complete', {'verified': True, 'process_exit': 0,
            'bytes': path.stat().st_size, 'duration': 7200,
            'streams': [{'codec_type': 'video'}], 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        self.store.state(cycle, 'review')
        confirm_single(self.store, cycle, 1)
        return cycle, path

    def vision(self, model, title=None, **kw):
        return {'model': model, 'fields': {'category': 'movie', **({'title': title} if title else {}), **kw}}

    def engram_result(self, title='Film', status='complete'):
        return {'status': status, 'sources': {'1': {
            'facts': {'title': title, 'source_id': 1}, 'source_mapping_verified': True,
            'support': {'independent': True, 'kind': 'subtitle-match', 'confidence': .96}}}}

    def assess(self, cycle, *, engram=None, masterlist=None):
        return asyncio.run(assess(self.store, cycle, publish_root=self.root / 'released',
                                  engram=engram, masterlist=masterlist))[0]

    def test_unconfirmed_photo_association_never_publishes(self):
        cycle, path = self.make_cycle([self.vision('one', 'Film'), self.vision('two', 'Film')],
                                      confirmed=False)
        outcome = self.assess(cycle)
        self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
        self.assertIn('fresh photo and scan association missing', outcome['blockers'])
        self.assertTrue(path.is_file())
        self.assertFalse((self.root / 'released').exists())

    def test_trusted_masterlist_precedes_engram_in_production_only(self):
        obs = [{'model': 'one', 'fields': {'category': 'tv', 'series': 'Star Trek: Voyager', 'season': 1, 'disc': 1}},
               {'model': 'two', 'fields': {'category': 'tv', 'series': 'Star Trek', 'season': 1, 'disc': 1}}]
        cycle, path = self.make_cycle(obs, category='tv')
        ref = {'id': 'voyager', 'trusted': True, 'facts': {'media_type': 'tv', 'series': 'Star Trek: Voyager',
               'season': 1, 'disc': 1}, 'sources': {'1': {'source_id': 1, 'episode': 2}}}
        class NeverEngram:
            def analyze(self, *args):
                raise AssertionError('independent fallback is unnecessary for qualified masterlist')
        outcome = self.assess(cycle, masterlist=[ref], engram=NeverEngram())
        self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
        self.assertTrue(path.exists())

    def test_production_direct_skips_engram_and_conflict_uses_it(self):
        class FakeEngram:
            calls = 0
            def analyze(inner, *args):
                inner.calls += 1
                return self.engram_result('Second')
        service = FakeEngram()
        cycle, path = self.make_cycle([self.vision('one', 'Film'), self.vision('two', 'Film')])
        outcome = self.assess(cycle, engram=service)
        self.assertEqual(outcome['classification'], 'AUTO_PUBLISH', outcome['blockers'])
        self.assertEqual(service.calls, 0)
        self.assertFalse(path.exists())
        other, _ = self.make_cycle([self.vision('one', 'Second'), self.vision('two', 'Other')])
        outcome = self.assess(other, engram=service)
        self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
        self.assertEqual(service.calls, 1)


if __name__ == '__main__':
    unittest.main()
