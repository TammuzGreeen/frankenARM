import asyncio
import hashlib
import json
import tempfile
import unittest
from presentation_fixtures import confirm_single
from pathlib import Path

from uarm.modes import assess_cycle
from uarm.policy import evaluate
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class ModeTests(unittest.TestCase):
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

    def test_audio_direct_policy_requires_two_models_toc_and_complete_source_facts(self):
        observations = [{'model': model, 'fields': {
            'category': 'music', 'artist': 'Fixture Artist', 'album': 'Fixture Album'}}
            for model in ('one', 'two')]
        cycle = self.store.create('/dev/fixture', 'music', {
            'simulated': False, 'scan_reference': str(self.scan),
            'snapshot_reference': str(self.photo), 'photo_scan_associated': True,
            'execution_mode': 'production', 'recognition': observations,
            'audio_metadata': {'facts': {'category': 'music', 'artist': 'Fixture Artist',
                'album': 'Fixture Album', 'tracks': [1]}, 'conflicts': {},
                'physical_track_numbers': [1]}})
        path = self.root / 'detention' / cycle / 'source-1' / f'DETAINED_{cycle}_source1.flac'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'synthetic FLAC fixture, dry-run only')
        self.store.reserve(cycle, 1, path)
        self.store.source_state(cycle, 1, 'complete', {'verified': True,
            'process_exit': 0, 'bytes': path.stat().st_size, 'duration': 180,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'streams': [{'codec_type': 'audio'}]})
        self.store.state(cycle, 'review')
        outcome = evaluate(self.store, cycle, 1, observations, snapshot=str(self.photo),
                           publish_root=self.root / 'released')
        self.assertEqual(outcome['classification'], 'DIRECT_PUBLISH_VISION')
        self.assertIn('/Fixture Artist/Fixture Album/', outcome['target'])
        self.assertFalse((self.root / 'released').exists())
        missing = evaluate(self.store, cycle, 1, [observations[0], {'error': 'timeout'}],
                           snapshot=str(self.photo), publish_root=self.root / 'released')
        self.assertEqual(missing['classification'], 'REMAIN_DETAINED')
        self.store.record(cycle, 'audio_metadata', {'facts': {'category': 'music',
            'artist': 'Fixture Artist', 'album': 'Fixture Album'},
            'physical_track_numbers': [1], 'conflicts': {'album': ['A', 'B']}})
        self.assertEqual(evaluate(self.store, cycle, 1, observations,
            snapshot=str(self.photo), publish_root=self.root / 'released')
            ['classification'], 'REMAIN_DETAINED')

    def vision(self, model, title=None, **kw):
        return {'model': model, 'fields': {'category': 'movie', **({'title': title} if title else {}), **kw}}

    def masterlist(self):
        return {'category': 'movie', 'provenance': 'independent-catalog',
                'scan_sha256': hashlib.sha256((self.scan / 'scan.txt').read_bytes()).hexdigest(),
                'snapshot_sha256': hashlib.sha256(self.photo.read_bytes()).hexdigest(),
                'sources': {'1': {'title': 'Film', 'source_id': 1}}}

    def engram_result(self, title='Film', status='complete'):
        return {'status': status, 'sources': {'1': {
            'facts': {'title': title, 'source_id': 1}, 'source_mapping_verified': True,
            'support': {'independent': True, 'kind': 'subtitle-match', 'confidence': .96}}}}

    def assess(self, cycle, *, mode, engram=None, masterlist=None):
        return asyncio.run(assess_cycle(self.store, cycle, mode=mode,
            publish_root=self.root / 'released', engram=engram, masterlist=masterlist))[0]

    def test_benchmark_runs_engram_after_detention_for_vision_A(self):
        obs = [self.vision('one', 'Film'), self.vision('two', 'Film')]
        cycle, path = self.make_cycle(obs)
        class FakeEngram:
            calls = 0
            def analyze(inner, store, got, source):
                inner.calls += 1
                self.assertEqual(store.source(got, source)['state'], 'complete')
                return self.engram_result('Other')
        service = FakeEngram()
        result = self.assess(cycle, mode='benchmark', engram=service)
        self.assertEqual((result['classification'], result['engram_use']),
                         ('DIRECT_PUBLISH_VISION', 'benchmark_only'))
        self.assertEqual(result['disagreements']['engram'], 'disagrees')
        self.assertEqual(service.calls, 1)
        self.assertTrue(path.exists())
        self.assertFalse((self.root / 'released').exists())

    def test_auto_photo_scan_association_is_hypothetical_in_benchmark_and_real_in_production(self):
        cycle, path = self.make_cycle([self.vision('one', 'Film'),
                                       self.vision('two', 'Film')], confirmed=False)
        self.store.record(cycle, 'photo_scan_associated', True)
        outcome = self.assess(cycle, mode='benchmark')
        self.assertEqual(outcome['classification'], 'DIRECT_PUBLISH_VISION')
        self.assertTrue(path.is_file())
        self.assertFalse((self.root / 'released').exists())
        cycle2, _ = self.make_cycle([self.vision('one', 'Film'),
                                     self.vision('two', 'Film')], confirmed=False)
        self.store.record(cycle2, 'photo_scan_associated', True)
        result = self.assess(cycle2, mode='production')
        self.assertEqual(result['classification'], 'REMAIN_DETAINED')
        self.assertIn('additional verification', ' '.join(result['blockers']))

    def test_one_failed_vision_model_can_be_qualified_only_by_independent_engram(self):
        obs = [self.vision('one', 'Film'), {'model': 'two', 'error': 'unavailable'}]
        cycle, path = self.make_cycle(obs)
        class FakeEngram:
            def analyze(inner, store, got, source):
                return self.engram_result()
        result = self.assess(cycle, mode='benchmark', engram=FakeEngram())
        self.assertEqual(result['classification'], 'DETENTION_ENGRAM_PUBLISH')
        self.assertTrue(path.is_file())
        self.assertFalse((self.root / 'released').exists())
        weak, _ = self.make_cycle(obs)
        class WeakEngram:
            def analyze(inner, store, got, source):
                report = self.engram_result()
                report['sources']['1']['support']['confidence'] = 0.0
                return report
        self.assertEqual(self.assess(weak, mode='benchmark', engram=WeakEngram())
                         ['classification'], 'REMAIN_DETAINED')

    def test_benchmark_masterlist_B_not_modified_by_engram(self):
        cycle, path = self.make_cycle([self.vision('one', 'Film'), {'model': 'two', 'error': 'timeout'}])
        class FakeEngram:
            def analyze(inner, *args):
                return self.engram_result('Other')
        result = self.assess(cycle, mode='benchmark', engram=FakeEngram(), masterlist=self.masterlist())
        self.assertEqual(result['classification'], 'DIRECT_PUBLISH_MASTERLIST')
        self.assertTrue(path.exists())
        self.assertNotIn('published_path', result)

    def test_trusted_disc_masterlist_resolves_broad_vision_only_with_mapping(self):
        observations = [
            {'model': 'one', 'fields': {'category': 'tv', 'series': 'Star Trek: Voyager',
                                        'season': 1, 'disc': 1}},
            {'model': 'two', 'fields': {'category': 'tv', 'series': 'Star Trek',
                                        'season': 1, 'disc': 1}}]
        cycle, path = self.make_cycle(observations, category='tv')
        reference = {'id': 'voyager/s1d1', 'trusted': True,
                     'facts': {'media_type': 'tv', 'series': 'Star Trek: Voyager', 'season': 1, 'disc': 1},
                     'sources': {'1': {'source_id': 1, 'episode': 3}},
                     'provenance': ['operator-verified fixture']}
        result = self.assess(cycle, mode='benchmark', masterlist=[reference])
        self.assertEqual(result['classification'], 'DIRECT_PUBLISH_MASTERLIST')
        self.assertEqual(result['facts']['series'], 'Star Trek: Voyager')
        self.assertEqual(result['facts']['episode'], 3)
        self.assertEqual(result['trusted_masterlist']['id'], 'voyager/s1d1')
        self.assertTrue(path.exists())
        self.assertFalse((self.root / 'released').exists())
        for refs in ([{**reference, 'sources': {}}],
                     [reference, {**reference, 'id': 'ambiguous'}],
                     [{**reference, 'sources': {'1': {'source_id': 1, 'episode': 3},
                                                 '2': {'source_id': 2, 'episode': 3}}}]):
            other, existing = self.make_cycle(observations, category='tv')
            rejected = self.assess(other, mode='benchmark', masterlist=refs)
            self.assertEqual(rejected['classification'], 'REMAIN_DETAINED')
            self.assertTrue(existing.exists())

    def test_trusted_reference_cannot_release_without_photo_attestation(self):
        obs = [{'model': 'one', 'fields': {'category': 'tv', 'series': 'Series', 'season': 1, 'disc': 2}},
               {'model': 'two', 'fields': {'category': 'tv', 'series': 'Series', 'season': 1, 'disc': 2}}]
        cycle, path = self.make_cycle(obs, category='tv', confirmed=False)
        ref = {'id': 'a', 'trusted': True, 'facts': {'media_type': 'tv', 'series': 'Series', 'season': 1, 'disc': 2},
               'sources': {'1': {'source_id': 1, 'episode': 1}}}
        self.assertEqual(self.assess(cycle, mode='benchmark', masterlist=[ref])['classification'], 'REMAIN_DETAINED')
        self.assertTrue(path.exists())

    def test_trusted_masterlist_precedes_engram_in_production_only(self):
        obs = [{'model': 'one', 'fields': {'category': 'tv', 'series': 'Star Trek: Voyager', 'season': 1, 'disc': 1}},
               {'model': 'two', 'fields': {'category': 'tv', 'series': 'Star Trek', 'season': 1, 'disc': 1}}]
        cycle, path = self.make_cycle(obs, category='tv')
        ref = {'id': 'voyager', 'trusted': True, 'facts': {'media_type': 'tv', 'series': 'Star Trek: Voyager',
               'season': 1, 'disc': 1}, 'sources': {'1': {'source_id': 1, 'episode': 2}}}
        class NeverEngram:
            def analyze(self, *args):
                raise AssertionError('independent fallback is unnecessary for qualified masterlist')
        outcome = self.assess(cycle, mode='production', masterlist=[ref], engram=NeverEngram())
        self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
        self.assertTrue(path.exists())

    def test_benchmark_audio_never_calls_engram(self):
        cycle, path = self.make_cycle([], category='music')
        class NeverEngram:
            def analyze(self, *args):
                raise AssertionError('audio import must never be attempted')
        outcome = self.assess(cycle, mode='benchmark', engram=NeverEngram())
        self.assertEqual(outcome['engram_use'], 'not_applicable_audio')
        self.assertTrue(path.exists())

    def test_conflict_engram_C_and_failed_mapping_D(self):
        obs = [self.vision('one', 'Film'), self.vision('two', 'Other')]
        cycle, path = self.make_cycle(obs)
        class FakeEngram:
            def analyze(inner, *args):
                return self.engram_result()
        result = self.assess(cycle, mode='benchmark', engram=FakeEngram())
        self.assertEqual(result['classification'], 'DETENTION_ENGRAM_PUBLISH')
        self.assertEqual(result['engram_use'], 'production_fallback')
        self.assertTrue(path.exists())
        second, path2 = self.make_cycle(obs)
        class WeakEngram:
            def analyze(inner, *args):
                return self.engram_result(status='unavailable')
        result = self.assess(second, mode='benchmark', engram=WeakEngram())
        self.assertEqual(result['classification'], 'REMAIN_DETAINED')
        self.assertTrue(result['blockers'])
        self.assertTrue(path2.exists())

    def test_production_direct_skips_engram_and_conflict_uses_it(self):
        class FakeEngram:
            calls = 0
            def analyze(inner, *args):
                inner.calls += 1
                return self.engram_result('Second')
        service = FakeEngram()
        cycle, path = self.make_cycle([self.vision('one', 'Film'), self.vision('two', 'Film')])
        outcome = self.assess(cycle, mode='production', engram=service)
        self.assertEqual(outcome['classification'], 'AUTO_PUBLISH', outcome['blockers'])
        self.assertEqual(service.calls, 0)
        self.assertFalse(path.exists())
        other, _ = self.make_cycle([self.vision('one', 'Second'), self.vision('two', 'Other')])
        outcome = self.assess(other, mode='production', engram=service)
        self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
        self.assertEqual(service.calls, 1)

    def test_unconfirmed_photo_or_collision_never_publishes(self):
        cycle, path = self.make_cycle([self.vision('one', 'Film'), self.vision('two', 'Film')], confirmed=False)
        result = self.assess(cycle, mode='benchmark')
        self.assertEqual(result['classification'], 'REMAIN_DETAINED')
        self.assertIn('photo-to-scan association missing', result['blockers'])
        self.assertTrue(path.exists())
        other, source = self.make_cycle([self.vision('one', 'Film'), self.vision('two', 'Film')])
        target = self.root / 'released/movies/Film/Film.mkv'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'existing media, do not overwrite')
        result = self.assess(other, mode='benchmark')
        self.assertEqual(result['classification'], 'REMAIN_DETAINED')
        self.assertTrue(source.exists())
        self.assertEqual(target.read_bytes(), b'existing media, do not overwrite')
