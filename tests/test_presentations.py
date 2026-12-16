import asyncio
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from uarm.manual import apply, request
from uarm.presentations import verify
from uarm.production_policy import assess
from uarm.scan import parse_info
from uarm.selection import select
from uarm.store import Store
from uarm.workflow import release

STATE = Path(__file__).resolve().parents[1]/'state'
STATE.mkdir(exist_ok=True)
STREAMS = [{'codec_type':'video', 'codec_name':'h264'},
           {'codec_type':'audio', 'codec_name':'dts', 'tags':{'language':'eng'}},
           {'codec_type':'subtitle', 'codec_name':'hdmv_pgs_subtitle', 'tags':{'language':'eng'}}]


class PresentationTests(unittest.TestCase):
    """Structural fixtures and fake verification records, NOT physical-rip evidence."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root/'uarm.db')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def fixture(self, *, pair=True, ambiguous=False, expected_pair=None, angle_messages=True):
        scan = self.root/'scans'/'fixture'
        scan.mkdir(parents=True, exist_ok=True)
        lines = []
        for source in range(2 if pair else 1):
            lines.extend([f'TINFO:{source},9,0,"0:50:00"', f'TINFO:{source},8,0,"5"',
                          f'TINFO:{source},16,0,"00000.mpls"', f'TINFO:{source},26,0,"1,2,3"'])
            if pair and angle_messages:
                # Deliberately put OriginalVFX on angle 2, not inferred angle 1.
                lines.append(f'MSG:100,0,0,"File 00000.mpls (angle {2-source}) was added as title #{source}"')
        if ambiguous:
            lines.append('MSG:File 00000.mpls (Winkel 1) was added as title #0')
        (scan/'scan.txt').write_text('\n'.join(lines))
        _, titles, _ = parse_info((scan/'scan.txt').read_text())
        photo = self.root/'snapshots'/'fixture.jpg'
        photo.parent.mkdir(exist_ok=True)
        photo.write_bytes(b'fixture photograph; no hardware used')
        observations = [{'engine':engine, 'model':engine, 'fields':{
            'category':'tv', 'series':'Star Trek TOS', 'season':1, 'disc':6, 'episodes':[1]},
            'ocr':[{'raw_text':'STAR TREK TOS SEASON 1 DISC 6'}]} for engine in ('primary',)]
        cycle = self.store.create('fixture-drive', 'tv', {'simulated':False,
            'scan_reference':str(scan), 'snapshot_reference':str(photo), 'photo_scan_associated':True,
            'disc_format':'bluray', 'recognition':observations,
            'source_plan':{'selected':[t.source_id for t in titles], 'deferred':[],
                'source_inventory':[{'source_id':t.source_id, 'duration':t.duration} for t in titles],
                'title_decisions':list(select(titles, 'tv').evidence)}})
        self.store.state(cycle, 'review')
        manifest = {'schema_version':1, 'cycle_id':cycle, 'category':'tv',
            'scan_sha256':hashlib.sha256((scan/'scan.txt').read_bytes()).hexdigest(),
            'authority':{'kind':'structure-inspection', 'reference':'synthetic fixture inventory',
                         'complete_inventory':True},
            'expected':[{'program':'S01E01', 'version':v} for v in
                (('OriginalVFX','EnhancedVFX') if (pair if expected_pair is None else expected_pair)
                 else ('OriginalVFX',))], 'sources':[]}
        for title in titles:
            sid = title.source_id
            path = self.root/'detention'/cycle/f'source-{sid}'/f'DETAINED_{cycle}_source{sid}.mkv'
            path.parent.mkdir(parents=True)
            path.write_bytes(f'SYNTHETIC presentation {sid}; not a physical rip'.encode())
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            self.store.reserve(cycle, sid, path)
            self.store.source_state(cycle, sid, 'complete', {'verified':True, 'process_exit':0,
                'source_id':sid, 'bytes':path.stat().st_size, 'sha256':sha, 'duration':3000,
                'chapters':5, 'segments_verified':True, 'streams':copy.deepcopy(STREAMS),
                'sample_source_sha256':sha,
                'sample_frames':{'120.0':hashlib.sha256(f'synthetic distinct frame {sid}'.encode()).hexdigest()}})
            manifest['sources'].append({'source_id':sid, 'program':'S01E01',
                'version':'OriginalVFX' if sid == 0 else 'EnhancedVFX',
                'playlist':title.playlist, 'angle':title.angle, 'segments':list(title.segments),
                'duration_seconds':3000, 'chapters':5, 'streams':copy.deepcopy(STREAMS),
                'identity':{'series':'Star Trek TOS', 'season':1, 'episode':1},
                'label_evidence':{'kind':'known-footage', 'reference':'synthetic labeled frame at 120s',
                                  'source_sha256':sha}})
        self.store.record(cycle, 'presentation_manifest', manifest)
        return cycle, manifest

    def mutate_source(self, cycle, source, mutate):
        row = self.store.source(cycle, source)
        evidence = json.loads(row['evidence'])
        mutate(evidence)
        self.store.source_state(cycle, source, row['state'], evidence)

    def assert_detained(self, cycle, text=None):
        report = verify(self.store, cycle)
        self.assertEqual(report['status'], 'incomplete', report)
        if text:
            self.assertIn(text, '; '.join(report['blockers']))
        outcomes = asyncio.run(assess(self.store, cycle, publish_root=self.root/'released'))
        self.assertTrue(outcomes)
        self.assertTrue(all(r['classification'] == 'REMAIN_DETAINED' for r in outcomes), outcomes)
        self.assertTrue(all(Path(r['path']).is_file() for r in self.store.sources(cycle)))
        return outcomes

    def test_confirmed_single_version_verifies_and_publishes(self):
        cycle, _ = self.fixture(pair=False)
        self.assertEqual(verify(self.store, cycle)['status'], 'verified')
        outcome = asyncio.run(assess(self.store, cycle, publish_root=self.root/'released'))[0]
        self.assertEqual(outcome['classification'], 'AUTO_PUBLISH', outcome)
        self.assertTrue(Path(outcome['published_path']).name.endswith('S01E01 - OriginalVFX.mkv'))

    def test_complete_pair_same_episode_independent_names_and_angle_labels(self):
        cycle, _ = self.fixture()
        report = verify(self.store, cycle)
        self.assertEqual(report['status'], 'verified', report)
        self.assertEqual([s['episode'] for s in report['sources'].values()], [1,1])
        outcomes = asyncio.run(assess(self.store, cycle, publish_root=self.root/'released'))
        self.assertEqual([r['classification'] for r in outcomes], ['AUTO_PUBLISH','AUTO_PUBLISH'], outcomes)
        self.assertEqual({Path(r['published_path']).name for r in outcomes},
            {'Star Trek TOS - S01E01 - OriginalVFX.mkv', 'Star Trek TOS - S01E01 - EnhancedVFX.mkv'})
        self.assertEqual(self.store.cycle(cycle)['state'], 'done')

    def test_one_visible_of_two_expected_versions_is_detained(self):
        cycle, _ = self.fixture(pair=False, expected_pair=True)
        self.assert_detained(cycle, 'missing, extra or duplicate expected presentation')

    def test_no_angle_message_is_not_confirmation_of_a_single_version(self):
        cycle, _ = self.fixture(pair=False)
        self.store.record(cycle, 'presentation_manifest', None)
        self.assert_detained(cycle, 'manifest missing')

    def test_two_same_length_titles_without_angle_message_are_detained(self):
        for mapping in ('strict', 'source-order'):
            with self.subTest(mapping=mapping):
                cycle, _ = self.fixture(pair=True, angle_messages=False)
                self.store.record(cycle, 'presentation_manifest', None)
                kwargs = {} if mapping == 'strict' else {'publication_mapping': mapping}
                outcomes = asyncio.run(assess(self.store, cycle,
                    publish_root=self.root/'released', **kwargs))
                self.assertEqual(len(outcomes), 2)
                self.assertTrue(all(r['classification'] == 'REMAIN_DETAINED' for r in outcomes), outcomes)
                self.assertFalse((self.root/'released').exists() and any((self.root/'released').rglob('*.mkv')))

    def movie(self, **kw):
        cycle, _ = self.fixture(**kw)
        self.store.db.execute("UPDATE cycles SET category='movie' WHERE id=?", (cycle,))
        self.store.db.commit()
        self.store.record(cycle, 'presentation_manifest', None)
        return cycle

    def test_single_movie_source_without_edition_needs_no_manifest(self):
        from uarm.presentations import require_release
        from uarm.workflow import destination
        cycle = self.movie(pair=False)
        self.assertEqual(verify(self.store, cycle)['status'], 'verified')
        for version in (None, '', 'N/A', 'n/a'):
            facts = {'source_id':0, 'title':'Die Odyssee', 'version':version}
            require_release(self.store, cycle, 0, 'movie', facts)
            self.assertEqual(destination('movie', facts, 0).name, 'Die Odyssee.mkv')

    def test_single_movie_source_with_explicit_edition_is_honoured(self):
        from uarm.presentations import require_release
        from uarm.workflow import destination
        cycle = self.movie(pair=False)
        facts = {'source_id':0, 'title':'Die Odyssee', 'version':'Director Cut'}
        require_release(self.store, cycle, 0, 'movie', facts)
        self.assertEqual(destination('movie', facts, 0).name, 'Die Odyssee - Director Cut.mkv')

    def test_movie_with_several_cuts_and_no_choice_is_still_refused(self):
        cycle = self.movie()
        report = verify(self.store, cycle)
        self.assertEqual(report['status'], 'incomplete', report)
        self.assertIn('manifest missing', '; '.join(report['blockers']))

    def test_movie_single_selection_with_alternate_cut_in_scan_is_refused(self):
        cycle = self.movie()
        plan = json.loads(self.store.cycle(cycle)['evidence'])['source_plan']
        self.store.record(cycle, 'source_plan', {**plan, 'selected':[0]})
        report = verify(self.store, cycle)
        self.assertEqual(report['status'], 'incomplete', report)

    def real_shape_movie(self, *, extras, near_cut=None):
        """Shape of the Odyssey cycle: one 10355 s feature on an .mpls, dozens of short
        extras all deferred, MakeMKV bookkeeping messages (no angle messages), and every
        title decision carrying the global presentation_ambiguous flag."""
        scan = self.root/'scans'/'odyssey'
        scan.mkdir(parents=True)
        specs = [(f'{i:05d}.m2ts', [300+i], d) for i, d in enumerate(extras)]
        specs.insert(4, ('00801.mpls', [1, 2, 3], 10355))
        if near_cut:
            specs.append(('00802.mpls', [9], near_cut))
        lines = []
        for sid, (playlist, segments, duration) in enumerate(specs):
            h, m, sec = duration//3600, duration//60 % 60, duration % 60
            lines += [f'TINFO:{sid},9,0,"{h}:{m:02d}:{sec:02d}"', f'TINFO:{sid},16,0,"{playlist}"',
                      f'TINFO:{sid},26,0,"{",".join(map(str, segments))}"']
            if playlist.endswith('.mpls'):
                lines.append(f'MSG:3307,0,2,"File {playlist} was added as title #{sid}","File %1 was added as title #%2"')
        lines.append('MSG:3309,0,2,"Title 00800.mpls is equal to title 00801.mpls and was skipped","x"')
        (scan/'scan.txt').write_text('\n'.join(lines))
        _, titles, _ = parse_info((scan/'scan.txt').read_text())
        self.assertTrue(all(t.presentation_ambiguous for t in titles))  # the real flag
        feature = next(t.source_id for t in titles if t.playlist == '00801.mpls')
        cycle = self.store.create('fixture-drive', 'movie', {'simulated':False,
            'scan_reference':str(scan), 'source_plan':{'selected':[feature],
            'deferred':[t.source_id for t in titles if t.source_id != feature],
            'reason':'one dominant feature; alternative cuts require review',
            'source_inventory':[{'source_id':t.source_id, 'duration':t.duration} for t in titles],
            'title_decisions':[{'source_id':t.source_id, 'duration':t.duration, 'angle':None,
                                'presentation_ambiguous':True} for t in titles]}})
        self.store.state(cycle, 'review')
        path = self.root/'detention'/cycle/f'source-{feature}'/'x.mkv'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'synthetic')
        self.store.reserve(cycle, feature, path)
        self.store.source_state(cycle, feature, 'complete', {'verified':True, 'source_id':feature,
            'sha256':hashlib.sha256(b'synthetic').hexdigest()})
        return cycle, feature

    def test_real_shape_feature_with_many_deferred_extras_publishes_without_edition(self):
        from uarm.presentations import require_release
        cycle, feature = self.real_shape_movie(extras=[14,14,14,120,21,21,21,257,130,10]+[60]*40)
        self.assertEqual(verify(self.store, cycle)['status'], 'verified')
        require_release(self.store, cycle, feature, 'movie',
                        {'source_id':feature, 'title':'Die Odyssee', 'version':'N/A'})

    def test_real_shape_deferred_near_equal_length_cut_is_refused(self):
        for length in (10355, 9000, 7300):  # same length, -13 %, just over the 70 % limit
            with self.subTest(length=length):
                cycle, _ = self.real_shape_movie(extras=[14,120,257]+[60]*10, near_cut=length)
                report = verify(self.store, cycle)
                self.assertEqual(report['status'], 'incomplete', report)
                self.assertIn('alternate cut', '; '.join(report['blockers']))
                self.tearDown(); self.setUp()

    def test_real_shape_long_extra_below_limit_does_not_block(self):
        cycle, _ = self.real_shape_movie(extras=[14,120]+[60]*10, near_cut=7000)
        self.assertEqual(verify(self.store, cycle)['status'], 'verified')

    def test_localized_scan_cannot_be_approved_by_single_version_manifest(self):
        cycle, _ = self.fixture(pair=False, ambiguous=True)
        scan = Path(json.loads(self.store.cycle(cycle)['evidence'])['scan_reference'])/'scan.txt'
        _, titles, _ = parse_info(scan.read_text())
        self.assertIsNone(titles[0].angle)
        self.assertTrue(titles[0].presentation_ambiguous)
        self.assert_detained(cycle, 'ambiguous or unparsed')

    def test_changed_playlist_message_detains_even_with_updated_scan_digest(self):
        cycle, manifest = self.fixture(pair=False)
        scan = Path(json.loads(self.store.cycle(cycle)['evidence'])['scan_reference'])/'scan.txt'
        scan.write_text(scan.read_text() + '\nMSG:Playlist 00000.mpls has alternate presentations')
        manifest['scan_sha256'] = hashlib.sha256(scan.read_bytes()).hexdigest()
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'ambiguous or unparsed')

    def test_conflicting_explicit_angle_messages_are_not_last_write_wins(self):
        cycle, manifest = self.fixture()
        scan = Path(json.loads(self.store.cycle(cycle)['evidence'])['scan_reference'])/'scan.txt'
        scan.write_text(scan.read_text() + '\nMSG:File 00000.mpls (angle 1) was added as title #0')
        manifest['scan_sha256'] = hashlib.sha256(scan.read_bytes()).hexdigest()
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'ambiguous or unparsed')

    def test_wrong_cycle_and_modified_scan_cannot_reuse_manifest(self):
        cycle, manifest = self.fixture()
        manifest['cycle_id'] = '0'*32
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'cycle or category mismatch')
        manifest['cycle_id'] = cycle
        manifest['scan_sha256'] = '0'*64
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'does not match retained scan')

    def test_failed_angle_prevents_publication_of_its_good_sibling(self):
        cycle, _ = self.fixture()
        row = self.store.source(cycle, 1)
        self.store.source_state(cycle, 1, 'failed', json.loads(row['evidence']))
        self.assert_detained(cycle, 'failed extraction')

    def test_incorrect_angle_mapping_and_guessed_labels_are_detained(self):
        cycle, manifest = self.fixture()
        manifest['sources'][0]['angle'] = 1
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'mapping differs')
        manifest['sources'][0]['angle'] = 2
        manifest['sources'][0]['label_evidence']['kind'] = 'angle-order-guess'
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'label has no source-bound')

    def test_wrong_canonical_episode_mapping_is_not_a_second_episode(self):
        cycle, manifest = self.fixture()
        manifest['sources'][1]['identity']['episode'] = 2
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'different canonical programs')

    def test_audio_subtitles_chapters_and_segments_are_required(self):
        for fault in ('audio','subtitle','chapters','segments'):
            with self.subTest(fault=fault):
                cycle, _ = self.fixture()
                def mutate(evidence):
                    if fault in ('audio','subtitle'):
                        evidence['streams'] = [s for s in evidence['streams'] if s['codec_type'] != fault]
                    elif fault == 'chapters':
                        evidence['chapters'] = 4
                    else:
                        evidence['segments_verified'] = False
                self.mutate_source(cycle, 1, mutate)
                self.assert_detained(cycle)

    def test_identical_frames_or_unbound_frames_do_not_prove_two_versions(self):
        cycle, _ = self.fixture()
        first = json.loads(self.store.source(cycle, 0)['evidence'])
        self.mutate_source(cycle, 1, lambda e:e.update(sample_frames=first['sample_frames']))
        self.assert_detained(cycle, 'genuine presentation differences')
        self.mutate_source(cycle, 1, lambda e:e.update(sample_source_sha256='0'*64))
        self.assert_detained(cycle, 'not bound')

    def test_identical_files_are_not_distinct_presentations(self):
        cycle, manifest = self.fixture()
        first = json.loads(self.store.source(cycle, 0)['evidence'])
        source = Path(self.store.source(cycle, 1)['path'])
        source.write_bytes(Path(self.store.source(cycle, 0)['path']).read_bytes())
        self.mutate_source(cycle, 1, lambda e:e.update(sha256=first['sha256'], bytes=source.stat().st_size))
        manifest['sources'][1]['label_evidence']['source_sha256'] = first['sha256']
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'identical files')

    def test_changed_sibling_bytes_block_the_entire_pair_before_first_release(self):
        cycle, _ = self.fixture()
        path = Path(self.store.source(cycle, 1)['path'])
        content = path.read_bytes()
        path.write_bytes(content[:-1] + b'!')  # Same length, different hash.
        self.assert_detained(cycle, 'file hash changed')

    def test_manifest_cannot_hide_visible_alternate_as_an_extra(self):
        cycle, manifest = self.fixture()
        manifest['expected'] = manifest['expected'][:1]
        manifest['sources'] = manifest['sources'][:1]
        manifest['excluded_sources'] = [{'source_id':1, 'reason':'extra',
                                        'evidence':'unsupported exclusion'}]
        plan = json.loads(self.store.cycle(cycle)['evidence'])['source_plan']
        plan['selected'] = [0]
        self.store.record(cycle, 'source_plan', plan)
        self.store.record(cycle, 'presentation_manifest', manifest)
        self.assert_detained(cycle, 'cannot be excluded')

    def test_identified_episode_set_cannot_exceed_confirmed_presentations(self):
        cycle, _ = self.fixture(pair=False)
        observations = json.loads(self.store.cycle(cycle)['evidence'])['recognition']
        for observation in observations:
            observation['fields']['episodes'] = [1,2]
        self.store.record(cycle, 'recognition', observations)
        self.assertEqual(verify(self.store, cycle)['status'], 'verified')
        outcomes = asyncio.run(assess(self.store, cycle, publish_root=self.root/'released'))
        self.assertEqual(outcomes[0]['classification'], 'REMAIN_DETAINED')
        self.assertIn('identified episode set', '; '.join(outcomes[0]['blockers']))

    def test_direct_release_gate_cannot_bypass_missing_manifest(self):
        cycle, _ = self.fixture(pair=False)
        self.store.record(cycle, 'presentation_manifest', None)
        with self.assertRaisesRegex(ValueError, 'manifest missing'):
            release(self.store, cycle, 0, self.root/'released', 'tv',
                    {'source_id':0,'series':'Star Trek TOS','season':1,'episode':1,'version':'OriginalVFX'})
        self.assertTrue(Path(self.store.source(cycle,0)['path']).exists())

    def test_explicit_incomplete_manual_override_still_works_and_is_audited(self):
        cycle, _ = self.fixture(pair=False, expected_pair=True)
        self.assert_detained(cycle)
        result = request(self.root, self.store, cycle, 0, 'publish', 'tv',
            {'source_id':0, 'series':'Star Trek TOS', 'season':1, 'episode':1,'version':'OriginalVFX'},
            actor='fixture-human')
        entry = json.loads((self.root/'manual-requests'/(result['id']+'.json')).read_text())
        published = apply(self.root, self.store, entry, self.root/'released')
        self.assertEqual(published['state'], 'completed')
        audit = json.loads(self.store.cycle(cycle)['evidence'])['manual_release_0']
        self.assertEqual(audit['actor'], 'fixture-human')
        self.assertEqual(audit['action'], 'publish')

    def test_benchmark_dry_run_does_not_authorize_real_override_publication(self):
        cycle, _ = self.fixture(pair=False)
        self.store.record(cycle, 'execution_mode', 'benchmark')
        with self.assertRaisesRegex(ValueError, 'benchmark media cannot be published'):
            release(self.store, cycle, 0, self.root/'released', 'tv',
                {'source_id':0, 'series':'Star Trek TOS', 'season':1, 'episode':1},
                manual_correction=True, manual_override=True)
