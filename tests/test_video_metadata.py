"""Disposable observation-only fixtures, not physical video qualification."""
import asyncio
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from presentation_fixtures import confirm_single
from uarm.evidence import reconcile
from uarm.production_policy import assess
from uarm.real import run_real
from uarm.scan import Title
from uarm.store import Store
from uarm.video_metadata import KEY, record_recognition, scan_report


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def vision(engine, **fields):
    return {'engine': engine, 'model': engine, 'fields': fields,
            'raw': json.dumps(fields)}


class FixtureExtractor:
    enabled = True

    async def extract(self, disc, source, cycle, folder, *, on_progress, expected_duration):
        folder.mkdir(parents=True)
        path = folder / f'DETAINED_{cycle}_source{source}.mkv'
        path.write_bytes(b'disposable video stand-in, not physical media')
        return path, {'verified': True, 'process_exit': 0, 'duration': expected_duration,
                      'bytes': path.stat().st_size, 'streams': [{'codec_type': 'video'}]}


class VideoMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'uarm.db')
        self.addCleanup(self.store.close)
        self.inventory = [Title(1, 7200, attributes={2: 'UNVERIFIED_LABEL', 999: 'unknown'},
                                streams={3: {1: 'Video', 3: 'eng'}}, angle=2,
                                presentation_ambiguous=True)]
        self.metadata = {1: 'Blu-ray disc', 2: 'NOT_THE_ENGINE_TITLE'}

    def report(self, cycle, observations, *, inventory=None):
        self.store.record(cycle, KEY, scan_report(
            cycle, self.inventory if inventory is None else inventory, self.metadata,
            'fixture-scan', 'fixture-photo.jpg'))
        record_recognition(self.store, cycle, observations)
        return json.loads(self.store.cycle(cycle)['evidence'])[KEY]

    def test_lossless_provenance_uncertainty_and_conflicting_claims_survive_reopen(self):
        observations = [
            vision('engine_1', category='movie', title='First', ambiguous=True,
                   uncertainty='Title partly obscured', evidence='Only FIRST visible'),
            vision('engine_2', category='tv', series='Second', season=2),
            {'engine': 'engine_3', 'model': 'failed', 'error': 'unavailable'}]
        original = copy.deepcopy((observations, self.inventory, self.metadata))
        cycle = self.store.create('/dev/fixture', 'movie')
        report = self.report(cycle, observations)
        self.assertEqual((observations, self.inventory, self.metadata), original)
        with Store(self.store.path) as reader:
            retained = json.loads(reader.cycle(cycle)['evidence'])[KEY]
        self.assertEqual(retained, report)
        self.assertEqual(report['cycle_id'], cycle)
        self.assertIs(report['observational_only'], True)
        self.assertEqual(report['scan']['source'], 'MakeMKV robot info')
        self.assertEqual(report['scan']['reference'], 'fixture-scan')
        self.assertEqual(report['scan']['disc_attributes']['2'], 'NOT_THE_ENGINE_TITLE')
        title = report['scan']['titles'][0]
        self.assertEqual(title['source_id'], 1)
        self.assertEqual(title['attributes']['999'], 'unknown')
        self.assertEqual(title['streams']['3']['3'], 'eng')
        self.assertEqual(title['angle'], 2)
        self.assertIs(title['presentation_ambiguous'], True)
        claims = report['recognition']['claims']
        self.assertEqual([r['observation'] for r in claims], observations)
        self.assertIs(claims[0]['ambiguous'], True)
        self.assertEqual(claims[0]['uncertainty'], 'Title partly obscured')
        self.assertIsNone(claims[1]['uncertainty'])
        self.assertNotIn('title', claims[1]['observation']['fields'])
        self.assertEqual(claims[2]['status'], 'error')
        other = self.store.create('/dev/other-fixture', 'movie')
        self.assertNotIn(KEY, json.loads(self.store.cycle(other)['evidence']))

    def test_missing_values_are_explicit_without_guessed_identity_or_provenance(self):
        report = scan_report('fixture', [Title(1, 7200)], None, None, None)
        self.assertEqual(report['scan']['status'], 'unavailable')
        self.assertIsNone(report['scan']['disc_attributes'])
        self.assertIsNone(report['scan']['reference'])
        self.assertIsNone(report['recognition']['snapshot_reference'])
        for result in (None, {}, [], [{'fields': {}}], ['unparsed']):
            with self.subTest(result=result):
                cycle = self.store.create('/dev/' + str(result), 'movie')
                self.store.record(cycle, KEY, report)
                record_recognition(self.store, cycle, result)
                saved = json.loads(self.store.cycle(cycle)['evidence'])[KEY]['recognition']
                for claim in saved['claims']:
                    self.assertIsNone(claim['engine'])
                    self.assertIsNone(claim['model'])
                    self.assertEqual(claim['status'], 'unavailable')
                if not result:
                    self.assertEqual(saved['status'], 'unavailable')
                    self.assertEqual(saved['claims'], [])

    def test_real_coordinator_records_before_recognition_and_keeps_original_results(self):
        seen = []
        observations = [vision('engine_1', category='movie', title='Engine title'),
                        vision('engine_2', category='movie', title='Engine title')]
        async def recognize(cycle):
            scope = json.loads(self.store.cycle(cycle)['evidence'])
            seen.append(scope[KEY])
            return observations
        # A scan label changes only the sidecar, not the selection/recognition.
        plans = []
        for index, metadata in enumerate((None, self.metadata)):
            cycle, plan = asyncio.run(run_real(
                self.store, self.root, 'movie', [Title(1, 7200)], FixtureExtractor(),
                recognize, drive=f'/dev/fixture-{index}', disc_format='dvd',
                disc_metadata=metadata))
            plans.append(plan)
            scope = json.loads(self.store.cycle(cycle)['evidence'])
            self.assertEqual(scope['recognition'], observations)
            self.assertEqual(scope[KEY]['cycle_id'], cycle)
            self.assertEqual(scope[KEY]['recognition']['claims'][0]['observation'], observations[0])
            self.assertEqual(self.store.cycle(cycle)['category'], 'movie')
            self.assertEqual(self.store.cycle(cycle)['state'], 'review')
        self.assertEqual(plans[0], plans[1])
        self.assertTrue(all(r['recognition']['status'] == 'pending' for r in seen))
        self.assertFalse((self.root / 'released').exists())

    def test_failed_and_cancelled_recognition_retains_scan_and_reports_unavailability(self):
        async def failed(_):
            raise RuntimeError('fixture recognition failure')
        async def cancelled(_):
            raise asyncio.CancelledError
        cycle, _ = asyncio.run(run_real(
            self.store, self.root, 'movie', [Title(1, 7200)], FixtureExtractor(),
            failed, drive='/dev/fixture', disc_metadata=self.metadata))
        scope = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertEqual(scope[KEY]['recognition']['status'], 'error')
        self.assertEqual(scope[KEY]['recognition']['error'], scope['recognition_error'])
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(run_real(
                self.store, self.root, 'movie', [Title(1, 7200)], FixtureExtractor(),
                cancelled, drive='/dev/fixture-cancel', disc_metadata=self.metadata))
        row = dict(self.store.db.execute(
            "SELECT * FROM cycles WHERE drive='/dev/fixture-cancel'").fetchone())
        report = json.loads(row['evidence'])[KEY]
        self.assertEqual(report['scan']['disc_attributes']['2'], self.metadata[2])
        self.assertEqual(report['recognition']['status'], 'interrupted')
        self.assertEqual(row['state'], 'interrupted')

    def policy_cycle(self, category, observations, reference, record):
        photo = self.root / 'snapshots' / 'fixture.jpg'
        photo.parent.mkdir(exist_ok=True)
        photo.write_bytes(b'\xff\xd8' + b'x' * 500 + b'\xff\xd9')
        scan = self.root / 'scans' / 'fixture'
        scan.mkdir(parents=True, exist_ok=True)
        (scan / 'scan.txt').write_text('fixture, not an optical transcript')
        cycle = self.store.create('/dev/policy-fixture', category, {
            'simulated': False, 'disc_format': 'dvd', 'scan_reference': str(scan),
            'snapshot_reference': str(photo), 'photo_scan_associated': True,
            'source_plan': {'selected': [1], 'deferred': []}, 'recognition': observations})
        path = self.root / 'detention' / cycle / 'source-1' / f'DETAINED_{cycle}_source1.mkv'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'disposable fixture')
        self.store.reserve(cycle, 1, path)
        self.store.source_state(cycle, 1, 'complete', {
            'verified': True, 'process_exit': 0, 'bytes': path.stat().st_size,
            'duration': 7200, 'streams': [{'codec_type': 'video'}],
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        self.store.state(cycle, 'review')
        if reference:
            confirm_single(self.store, cycle, 1, category=category,
                           identity=({'title': 'Film'} if category == 'movie' else
                                     {'series': 'Show', 'season': 1, 'episode': 1}))
        if record:
            self.report(cycle, observations)
        return cycle, path

    def test_policy_confidence_precedence_and_reference_requirements_unchanged(self):
        cases = [
            ('movie', [vision('engine_1', category='movie', title='Film'),
                       vision('engine_2', category='movie', title='Film')], True, 'HIGH', 'AUTO_PUBLISH'),
            ('movie', [vision('engine_1', category='movie', title='Film')], True, 'MEDIUM', 'REMAIN_DETAINED'),
            ('movie', [vision('engine_1', category='movie', title='Film'),
                       vision('engine_2', category='movie', title='Other')], True, 'LOW', 'REMAIN_DETAINED'),
            ('movie', [], True, 'MEDIUM', 'REMAIN_DETAINED'),
            ('movie', [vision('engine_1', category='movie', title='Film'),
                       vision('engine_2', category='movie', title='Film')], False, 'HIGH', 'REMAIN_DETAINED'),
            ('tv', [vision('engine_1', category='tv', series='Show', season=1, episodes=[1]),
                    vision('engine_2', category='tv', series='Show', season=1, episodes=[1])],
             False, 'HIGH', 'REMAIN_DETAINED'),
            ('tv', [vision('engine_1', category='tv', series='Show', season=1, episodes=[1]),
                    vision('engine_2', category='tv', series='Show', season=1, episodes=[1])],
             True, 'HIGH', 'AUTO_PUBLISH'),
        ]
        for index, (category, observations, reference, confidence, classification) in enumerate(cases):
            with self.subTest(case=index):
                outcomes = []
                decisions = []
                for record in (False, True):
                    cycle, path = self.policy_cycle(category, observations, reference, record)
                    scope = json.loads(self.store.cycle(cycle)['evidence'])
                    decisions.append(reconcile(scope['recognition'], category=category, disc_format='dvd'))
                    outcome = asyncio.run(assess(
                        self.store, cycle, publish_root=self.root / f'library-{index}-{record}'))[0]
                    self.assertEqual(outcome['confidence'], confidence)
                    self.assertEqual(outcome['classification'], classification, outcome['blockers'])
                    self.assertEqual(path.exists(), classification != 'AUTO_PUBLISH')
                    outcome.pop('cycle')
                    outcome.pop('published_path', None)
                    outcomes.append(outcome)
                self.assertEqual(decisions[0], decisions[1])
                self.assertEqual(outcomes[0], outcomes[1])

    def test_rerip_history_does_not_disclose_archive_to_adjudication(self):
        observations = [vision('engine_1', category='movie', title='Film'),
                        vision('engine_2', category='movie', title='Other')]
        original = {'recognition': observations, 'unrelated_history': 'preserve me'}
        prior = self.store.create('/dev/previous', 'movie', original)
        self.store.state(prior, 'done')
        self.report(prior, observations)
        self.store.record(prior, 'video_catalogue_search', {'label_leads': ['must not reach model']})
        cycle, _ = self.policy_cycle('movie', observations, True, True)
        self.store.record(cycle, 'manual_rerip', prior)
        calls = []
        class Third:
            def verify(inner, store, cycle, current, photos, *, contradiction, history):
                calls.append((current, contradiction, history))
                return {'status': 'unresolved'}
        outcome = asyncio.run(assess(
            self.store, cycle, publish_root=self.root / 'released', third=Third()))[0]
        self.assertEqual(calls, [(observations, True, original)])
        self.assertEqual(outcome['confidence'], 'LOW')
        self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
        # Only the disclosed copy is filtered; the durable review archive stays.
        self.assertIn(KEY, json.loads(self.store.cycle(prior)['evidence']))

    def test_search_leads_missing_reference_and_opaque_label_cannot_release_or_map(self):
        from uarm.catalogue_search import KEY as SEARCH_KEY, record as record_search
        references = [
            {'id': 'voyager-s1d1', 'facts': {'series': 'Star Trek: Voyager',
             'media_type': 'tv', 'season': 1, 'disc': 1}},
            {'id': 'tos-s1d6', 'facts': {'series': 'Star Trek: The Original Series',
             'media_type': 'tv', 'season': 1, 'disc': 6}}]
        tos = [vision('engine_1', category='tv', series='Star Trek: The Original Series',
                      season=1, disc=1)]
        for observations, label, expected in (
                ([], 'Star Trek Season 1: Disc 1', 'search_leads'),
                (tos, 'Star Trek Season 1: Disc 1', 'missing_reference'),
                (tos, 'EU_104279', 'no_gain'),
                (tos, 'Borgia Season 3: Disc 1', 'conflict')):
            with self.subTest(expected=expected):
                cycle, path = self.policy_cycle('tv', observations, False, False)
                baseline = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'library',
                                              masterlist=references))[0]
                scope = json.loads(self.store.cycle(cycle)['evidence'])
                archive = scan_report(cycle, self.inventory, {2: label},
                                      scope['scan_reference'], scope['snapshot_reference'])
                self.store.record(cycle, KEY, archive)
                before = reconcile(observations, category='tv', disc_format='dvd',
                                   masterlists=references)
                record_search(self.store, cycle, references)
                scope = json.loads(self.store.cycle(cycle)['evidence'])
                self.assertEqual(scope[SEARCH_KEY]['status'], expected)
                self.assertEqual(scope['recognition'], observations)
                self.assertEqual(before, reconcile(scope['recognition'], category='tv',
                                                  disc_format='dvd', masterlists=references))
                outcome = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'library',
                                             masterlist=references))[0]
                self.assertEqual(outcome['confidence'], before['confidence'])
                self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
                self.assertEqual(outcome, baseline)
                self.assertTrue(path.exists())
                self.assertFalse((self.root / 'library').exists())

    def test_future_cycle_search_and_operator_correction_are_separate_from_identity(self):
        from uarm.catalogue_search import KEY as SEARCH_KEY
        from uarm.findings import correct, summary
        references = [
            {'id': 'voyager', 'facts': {'series': 'Star Trek: Voyager',
             'media_type': 'tv', 'season': 1, 'disc': 1}},
            {'id': 'tos', 'facts': {'series': 'Star Trek: The Original Series',
             'media_type': 'tv', 'season': 1, 'disc': 6}}]
        async def recognize(cycle):
            scope = json.loads(self.store.cycle(cycle)['evidence'])
            self.assertEqual(scope[SEARCH_KEY]['status'], 'search_leads')
            return []
        cycle, _ = asyncio.run(run_real(
            self.store, self.root, 'tv', [Title(1, 7200)], FixtureExtractor(), recognize,
            drive='/dev/fixture', disc_metadata={2: 'Star Trek Season 1: Disc 1'},
            presentation_references=references))
        correct(self.store, cycle, 'tv', {'series': 'Star Trek: The Original Series',
                'season': 1, 'disc': 1}, actor='fixture', references=references)
        scope = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertEqual(scope[SEARCH_KEY]['status'], 'missing_reference')
        self.assertEqual(scope['recognition'], [])
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')
        review = summary(self.store, self.store.cycle(cycle), self.root)
        self.assertEqual(review['catalogue_search'], scope[SEARCH_KEY])
        other = self.store.create('/dev/old-fixture', 'tv')
        self.store.state(other, 'review')
        correct(self.store, other, 'tv', {'series': 'Show'}, actor='fixture')
        self.assertNotIn(SEARCH_KEY, json.loads(self.store.cycle(other)['evidence']))
        from uarm.catalogue_search import record as record_search
        self.store.record(cycle, 'scan_reference', 'different-scan')
        record_search(self.store, cycle, references)
        scope = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertEqual(scope[SEARCH_KEY]['status'], 'unavailable')
        self.assertEqual(scope[SEARCH_KEY]['candidate_count'], 0)

    def test_external_tos_catalogue_corroboration_cannot_change_release_or_mapping(self):
        from uarm.catalogue_search import KEY as SEARCH_KEY, record as record_search
        from uarm.masterlists import load
        references = load(Path(__file__).resolve().parents[1] / 'references' / 'masterlists')
        references.append({'id': 'voyager-fixture', 'facts': {
            'series': 'Star Trek: Voyager', 'season': 1, 'disc': 1, 'media_type': 'tv'}})
        tos = [vision('engine_1', category='tv', series='Star Trek: The Original Series', season=1, disc=1),
               vision('engine_2', category='tv', series='Star Trek: The Original Series', season=1, disc=1)]
        for observations in ([], tos[:1], tos):
            with self.subTest(engine_count=len(observations)):
                cycle, path = self.policy_cycle('tv', observations, False, False)
                baseline = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'library',
                                              masterlist=references))[0]
                scope = json.loads(self.store.cycle(cycle)['evidence'])
                original_plan = copy.deepcopy(scope['source_plan'])
                self.store.record(cycle, KEY, scan_report(
                    cycle, self.inventory, {2: 'Star Trek Season 1: Disc 1', 32: 'STAR_TREK_S1D1'},
                    scope['scan_reference'], scope['snapshot_reference']))
                record_search(self.store, cycle, references)
                scope = json.loads(self.store.cycle(cycle)['evidence'])
                search = scope[SEARCH_KEY]
                self.assertEqual(search['label_count'], 2)
                self.assertEqual(search['candidate_count'], 1 if observations else 2)
                if observations:
                    self.assertTrue(search['review_support'][0]['fields'])
                else:
                    self.assertEqual(search['review_support'], [])
                self.assertEqual(scope['recognition'], observations)
                self.assertEqual(scope['source_plan'], original_plan)
                outcome = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'library',
                                             masterlist=references))[0]
                self.assertEqual(outcome, baseline)
                self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
                self.assertTrue(path.exists())
                self.assertFalse((self.root / 'library').exists())

    def test_extras_naming_previews_do_not_authorize_release(self):
        from uarm.catalogue_search import KEY as SEARCH_KEY, record as record_search
        from uarm.masterlists import load
        references = load(Path(__file__).resolve().parents[1] / 'references' / 'masterlists')
        for season, disc in ((2, 4), (3, 6)):
            observations = [vision(f'engine_{n}', category='tv',
                                   series='Star Trek: The Original Series',
                                   season=season, disc=disc) for n in (1, 2)]
            cycle, path = self.policy_cycle('tv', observations, False, False)
            baseline = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'library',
                                          masterlist=references))[0]
            scope = json.loads(self.store.cycle(cycle)['evidence'])
            self.store.record(cycle, KEY, scan_report(
                cycle, self.inventory, {2: f'Star Trek Season {season}: Disc {disc}'},
                scope['scan_reference'], scope['snapshot_reference']))
            record_search(self.store, cycle, references)
            search = json.loads(self.store.cycle(cycle)['evidence'])[SEARCH_KEY]
            names = search['candidates'][0]['naming_preview']
            self.assertEqual(sum(row['kind'] == 'Extras' for row in names), 2 if season == 2 else 3)
            outcome = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'library',
                                         masterlist=references))[0]
            self.assertEqual(outcome, baseline)
            self.assertEqual(outcome['classification'], 'REMAIN_DETAINED')
            self.assertTrue(path.exists())
