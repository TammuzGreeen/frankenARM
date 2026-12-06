"""Synthetic four-pair TV publication; no real media or physical qualification."""
import asyncio
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm.manual import apply, request
from uarm.presentations import verify
from uarm.production_policy import assess
from uarm.store import Store
from uarm.workflow import destination, release


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)
STREAMS = [{'codec_type': 'video', 'codec_name': 'h264'},
           {'codec_type': 'audio', 'codec_name': 'aac'}]


class ManifestPositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'uarm.db')
        self.addCleanup(self.store.close)

    def fixture(self, *, positions=True):
        scan = self.root / 'scans' / 'fixture'
        scan.mkdir(parents=True, exist_ok=True)
        photo = self.root / 'snapshots' / 'fixture.jpg'
        photo.parent.mkdir(exist_ok=True)
        photo.write_bytes(b'\xff\xd8' + b'x' * 600 + b'\xff\xd9')
        lines = ['TCOUNT:8']
        for sid in range(8):
            lines += [f'TINFO:{sid},9,0,"0:50:00"', f'TINFO:{sid},8,0,"5"',
                      f'TINFO:{sid},16,0,"{sid//2:05}.mpls"',
                      f'TINFO:{sid},26,0,"{sid},99"',
                      f'MSG:3308,0,0,"File {sid//2:05}.mpls (angle {sid%2+1}) '
                      f'was added as title #{sid}"']
        raw = '\n'.join(lines) + '\n'
        (scan / 'scan.txt').write_text(raw)
        observations = [{'engine': f'engine_{n}', 'model': f'fixture-{n}', 'fields': {
            'category': 'tv', 'series': 'Star Trek TOS', 'season': 1,
            'disc': 1, 'episodes': [1, 2, 3, 4]}} for n in (1, 2)]
        cycle = self.store.create('/dev/fixture', 'tv', {
            'simulated': False, 'disc_format': 'blu-ray', 'scan_reference': str(scan),
            'snapshot_reference': str(photo), 'photo_scan_associated': True,
            'recognition': observations,
            'source_plan': {'selected': list(range(8)), 'deferred': [],
                            'source_inventory': [{'source_id': sid, 'duration': 3000} for sid in range(8)]}})
        self.store.state(cycle, 'review')
        manifest = {
            'schema_version': 1, 'category': 'tv', 'cycle_id': cycle,
            'scan_sha256': hashlib.sha256(raw.encode()).hexdigest(),
            'authority': {'kind': 'structure-inspection', 'reference': 'synthetic four-pair inventory',
                          'complete_inventory': True},
            'expected': [{'program': f'S01E{ep:02d}', 'version': version}
                         for ep in range(1, 5) for version in ('EnhancedVFX', 'OriginalVFX')],
            'sources': []}
        # Source order is deliberately NOT episode order; angle 1 is Original.
        for sid in range(8):
            episode = (4, 2, 1, 3)[sid // 2]
            version = 'OriginalVFX' if sid % 2 == 0 else 'EnhancedVFX'
            path = self.root / 'detention' / cycle / f'source-{sid}' / f'DETAINED_{cycle}_source{sid}.mkv'
            path.parent.mkdir(parents=True)
            path.write_bytes(f'SYNTHETIC output {sid}; not a real rip'.encode())
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.store.reserve(cycle, sid, path)
            self.store.source_state(cycle, sid, 'complete', {
                'verified': True, 'process_exit': 0, 'source_id': sid, 'bytes': path.stat().st_size,
                'sha256': digest, 'duration': 3000, 'chapters': 5, 'segments_verified': True,
                'streams': copy.deepcopy(STREAMS), 'sample_source_sha256': digest,
                'sample_frames': {'120': hashlib.sha256(f'fixture frame {sid}'.encode()).hexdigest()}})
            entry = {
                'source_id': sid, 'program': f'S01E{episode:02d}', 'version': version,
                'playlist': f'{sid//2:05}.mpls', 'angle': sid % 2 + 1, 'segments': [sid, 99],
                'duration_seconds': 3000, 'chapters': 5, 'streams': copy.deepcopy(STREAMS),
                'identity': {'series': 'Star Trek TOS', 'season': 1, 'episode': episode},
                'label_evidence': {'kind': 'human-confirmed', 'reference': 'synthetic labelled fixture',
                                   'source_sha256': digest}}
            if positions:
                entry['position'] = 2 * (episode - 1) + (1 if version == 'EnhancedVFX' else 2)
            manifest['sources'].append(entry)
        self.store.record(cycle, 'presentation_manifest', manifest)
        return cycle, manifest

    def outcomes(self, cycle):
        with patch('uarm.workflow.datetime') as clock:
            clock.now.return_value.strftime.return_value = '2026-12-06'
            return asyncio.run(assess(self.store, cycle, publish_root=self.root / 'released'))

    def assert_detained(self, cycle):
        self.assertEqual(verify(self.store, cycle)['status'], 'incomplete')
        outcomes = self.outcomes(cycle)
        self.assertTrue(all(o['classification'] == 'REMAIN_DETAINED' for o in outcomes))
        self.assertTrue(all(Path(r['path']).is_file() for r in self.store.sources(cycle)))
        self.assertFalse(any((self.root / 'released').rglob('*.mkv')))

    def test_all_eight_verified_final_paths_follow_episode_and_vfx_not_source_order(self):
        cycle, _ = self.fixture()
        outcomes = self.outcomes(cycle)
        self.assertEqual({o['classification'] for o in outcomes}, {'AUTO_PUBLISH'})
        expected = [f'{n:02d} - Star Trek TOS - S01E{(n+1)//2:02d} - '
                    f'{"EnhancedVFX" if n%2 else "OriginalVFX"}.mkv' for n in range(1, 9)]
        actual = sorted(Path(o['published_path']).name for o in outcomes)
        self.assertEqual(actual, expected)
        for outcome in outcomes:
            facts = outcome['facts']
            self.assertEqual(Path(outcome['published_path']).relative_to(self.root / 'released'),
                             Path('tv') / '2026-12-06' / 'Star Trek TOS' / 'Season 01' /
                             expected[facts['position'] - 1])
            self.assertTrue(Path(outcome['published_path']).is_file())
            self.assertEqual(outcome['confidence'], 'HIGH')
        self.assertEqual(self.store.cycle(cycle)['state'], 'done')

    def test_manifests_without_positions_preserve_all_existing_paths(self):
        cycle, _ = self.fixture(positions=False)
        report = verify(self.store, cycle)
        self.assertEqual(report['status'], 'verified')
        self.assertTrue(all('position' not in p for p in report['sources'].values()))
        outcomes = self.outcomes(cycle)
        self.assertEqual({Path(o['published_path']).name for o in outcomes}, {
            f'Star Trek TOS - S01E{ep:02d} - {version}.mkv'
            for ep in range(1, 5) for version in ('EnhancedVFX', 'OriginalVFX')})
        self.assertTrue(all('position' not in o['facts'] for o in outcomes))

    def test_partial_duplicate_invalid_or_out_of_order_positions_detain_entire_set(self):
        def partial(entries):
            entries[0].pop('position')
        def duplicate(entries):
            entries[0]['position'] = entries[1]['position']
        def swap_pair(entries):
            entries[0]['position'], entries[1]['position'] = entries[1]['position'], entries[0]['position']
        def swap_episodes(entries):
            for a, b in ((0, 2), (1, 3)):
                entries[a]['position'], entries[b]['position'] = entries[b]['position'], entries[a]['position']
        changes = [partial, duplicate, swap_pair, swap_episodes]
        for value in (None, True, '8', 0, -1, 100):
            changes.append(lambda entries, value=value: entries[0].update(position=value))
        for index, change in enumerate(changes):
            with self.subTest(case=index):
                cycle, manifest = self.fixture()
                before = json.loads(self.store.cycle(cycle)['evidence'])['recognition']
                change(manifest['sources'])
                self.store.record(cycle, 'presentation_manifest', manifest)
                self.assert_detained(cycle)
                self.assertEqual(json.loads(self.store.cycle(cycle)['evidence'])['recognition'], before)

    def test_positions_cannot_supply_missing_identity_labels_or_outputs(self):
        mutations = [
            lambda m: m['sources'][0]['identity'].pop('episode'),
            lambda m: m['sources'][0]['label_evidence'].update(source_sha256='0' * 64),
            lambda m: m['sources'].pop(),
            lambda m: m['sources'][0].update(version='UnknownVFX'),
            lambda m: m['sources'][0]['identity'].update(position=8),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(case=index):
                cycle, manifest = self.fixture()
                mutate(manifest)
                self.store.record(cycle, 'presentation_manifest', manifest)
                self.assert_detained(cycle)

    def test_release_refuses_forged_positions_and_derives_omitted_verified_position(self):
        cycle, _ = self.fixture()
        expected = verify(self.store, cycle)['sources'][0]
        facts = {key: expected[key] for key in ('series', 'season', 'episode', 'version', 'source_id')}
        for value in (1, True, '8'):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, 'position differs'):
                    release(self.store, cycle, 0, self.root / 'released', 'tv', {**facts, 'position': value})
        original = copy.deepcopy(facts)
        path = release(self.store, cycle, 0, self.root / 'released', 'tv', facts)
        self.assertEqual(path.name, '08 - Star Trek TOS - S01E04 - OriginalVFX.mkv')
        self.assertEqual(facts, original)

    def test_unpositioned_manifest_or_manual_override_cannot_invent_position(self):
        cycle, _ = self.fixture(positions=False)
        expected = verify(self.store, cycle)['sources'][0]
        facts = {key: expected[key] for key in ('series', 'season', 'episode', 'version', 'source_id')}
        for override in (False, True):
            with self.subTest(override=override):
                with self.assertRaisesRegex(ValueError, 'position differs'):
                    release(self.store, cycle, 0, self.root / 'released', 'tv',
                            {**facts, 'position': 1}, manual_override=override)
        self.assertTrue(Path(self.store.source(cycle, 0)['path']).is_file())

    def test_verified_manual_correction_inherits_manifest_position(self):
        cycle, _ = self.fixture()
        expected = verify(self.store, cycle)['sources'][5]
        facts = {key: expected[key] for key in ('series', 'season', 'episode', 'version', 'source_id')}
        queued = request(self.root, self.store, cycle, 5, 'correct', 'tv', facts)
        entry = json.loads((self.root / 'manual-requests' / (queued['id'] + '.json')).read_text())
        result = apply(self.root, self.store, entry, self.root / 'released')
        self.assertEqual(Path(result['path']).name, '01 - Star Trek TOS - S01E01 - EnhancedVFX.mkv')

    def test_manual_warning_override_cannot_bypass_invalid_position_profile(self):
        cycle, manifest = self.fixture()
        expected = verify(self.store, cycle)['sources'][0]
        facts = {key: expected[key] for key in ('series', 'season', 'episode', 'version', 'source_id')}
        manifest['sources'][0]['position'] = 1  # Duplicate; caller omits position.
        self.store.record(cycle, 'presentation_manifest', manifest)
        with self.assertRaisesRegex(ValueError, 'positions must be complete'):
            release(self.store, cycle, 0, self.root / 'released', 'tv', facts, manual_override=True)
        self.assertTrue(Path(self.store.source(cycle, 0)['path']).is_file())

    def test_manual_publish_also_carries_only_verified_manifest_position(self):
        cycle, _ = self.fixture()
        expected = verify(self.store, cycle)['sources'][5]
        facts = {key: expected[key] for key in ('series', 'season', 'episode', 'version', 'source_id')}
        queued = request(self.root, self.store, cycle, 5, 'publish', 'tv', facts)
        entry = json.loads((self.root / 'manual-requests' / (queued['id'] + '.json')).read_text())
        result = apply(self.root, self.store, entry, self.root / 'released')
        self.assertEqual(Path(result['path']).name, '01 - Star Trek TOS - S01E01 - EnhancedVFX.mkv')

    def test_destination_position_never_supplies_episode_or_version(self):
        facts = {'series': 'Star Trek TOS', 'season': 1, 'episode': 1,
                 'source_id': 3, 'version': 'EnhancedVFX', 'position': 1}
        self.assertEqual(destination('tv', facts, 3).name,
                         '01 - Star Trek TOS - S01E01 - EnhancedVFX.mkv')
        with self.assertRaises(KeyError):
            destination('tv', {k: v for k, v in facts.items() if k != 'episode'}, 3)
        for value in (None, True, '1', 0, -1, 100):
            with self.assertRaises(ValueError):
                destination('tv', {**facts, 'position': value}, 3)
