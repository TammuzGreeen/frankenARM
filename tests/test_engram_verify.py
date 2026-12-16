"""AILA-378: Engram episode verification against a fake Engram API; no disc, no network."""
import hashlib
import json
import shutil
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

from tests.test_disc_mapping import MAIN, evidence
from uarm import engram_verify
from uarm.disc_mapping import confirm
from uarm.engram import EngramVerifier, hint_folder
from uarm.runtime import durable_json, runtime_dir
from uarm.store import Store
from uarm.web import App

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)
PRIVATE = dict.fromkeys(('enable_fingerprint_contributions', 'discdb_contributions_enabled',
                         'fingerprint_disclosure_accepted'), False)
EPISODES = {'00000.mpls': 16, '00001.mpls': 15, '00002.mpls': 17, '00003.mpls': 18}


class FakeEngram:
    """In-place import: Engram renames the staged file inside the stage folder."""

    def __init__(self, staging, *, matches=None, config=None, leftover=False, review=False):
        self.staging, self.calls, self.jobs, self.cleared = Path(staging), [], {}, []
        self.matches = matches or {}
        self.config = {**PRIVATE, 'tmdb_configured': True, **(config or {})}
        self.leftover, self.review = leftover, review

    def __call__(self, method, route, body=None):
        self.calls.append((method, route, body))
        if route == '/api/config':
            return dict(self.config)
        if route == '/api/import/start':
            assert body['destination_mode'] == 'in_place'
            staged = self.staging / body['path'].removeprefix('/staging/')
            assert staged.is_file(), staged
            job = len(self.jobs) + 1
            stage = staged.parents[1]
            source = int(stage.name.split('-source-')[1].split('-')[0])
            match = self.matches.get(source)
            target = stage / 'Show (1966)' / 'Season 01' / ('S01E%02d.mkv' % match if match else staged.name)
            target.parent.mkdir(parents=True)
            staged.rename(target)
            title = {'organized_from': staged.name, 'output_filename': f'{body["path"]}',
                     'organized_to': '/staging/' + str(target.relative_to(self.staging)),
                     'matched_episode': 'S01E%02d' % match if match else None,
                     'match_confidence': .73 if match else 0, 'match_source': 'engram',
                     'match_details': json.dumps({'vote_count': 6, 'runner_ups': [{'episode': 'S1E16'}]})}
            if self.leftover:
                title['organized_to'] = '/media/tv/Show/Season 1/x.mkv'
            self.jobs[job] = {'job': {'state': 'review_needed' if self.review else 'completed',
                                      'tmdb_name': 'Show', 'detected_title': staged.parent.name,
                                      'error_message': None if match else
                                      'no reference subtitles were available'}, 'titles': [title]}
            return {'job_ids': [job], 'blocked': []}
        if route.startswith('/api/jobs/') and route.endswith('/titles'):
            return self.jobs[int(route.split('/')[3])]['titles']
        if route.startswith('/api/jobs/') and method == 'DELETE':
            self.cleared.append(int(route.split('/')[3]))
            return {'status': 'cleared'}
        if route.startswith('/api/jobs/') and route.endswith('/cancel'):
            self.jobs[int(route.split('/')[3])]['job']['state'] = 'failed'
            return {'status': 'cancelled'}
        if route.startswith('/api/jobs/'):
            return dict(self.jobs[int(route.split('/')[3])]['job'])
        if route.startswith('/api/staging/job/') and method == 'DELETE':
            return {'deleted': False, 'reason': 'Staging directory already removed'}
        raise AssertionError((method, route))


class EngramVerifyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'uarm.db')
        detention = self.root / 'detained'
        self.cycle = self.store.create('/dev/sr0', 'tv', evidence(detention_root=str(detention),
                                                                  execution_mode='production'))
        self.files = {}
        for sid in range(8):
            folder = detention / self.cycle / f'source-{sid}'
            folder.mkdir(parents=True)
            media = folder / f'DETAINED_{self.cycle}_source{sid}.mkv'
            media.write_bytes(b'synthetic angle %d' % sid)
            self.store.reserve(self.cycle, sid, media)
            self.store.source_state(self.cycle, sid, 'complete', {'verified': True,
                'bytes': media.stat().st_size, 'sha256': hashlib.sha256(media.read_bytes()).hexdigest()})
            self.files[sid] = media
        self.store.state(self.cycle, 'review')
        self.staging = self.root / 'engram' / 'staging'
        self.staging.mkdir(parents=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def client(self, fake):
        return EngramVerifier('http://127.0.0.1:18737', self.staging, request=fake,
                              pause=lambda _: None, max_wait=5)

    def run_request(self, fake, **kwargs):
        engram_verify.request(self.root, self.store, self.cycle)
        reports = engram_verify.process_requests(self.root, self.client(fake),
            store_factory=lambda: Store(self.root / 'uarm.db'), **kwargs)
        return reports, json.loads(self.store.cycle(self.cycle)['evidence'])

    def test_hint_folder_carries_series_and_season(self):
        self.assertEqual(hint_folder('Star Trek: The Original Series', 1), 'Star Trek: The Original Series Season 1')
        self.assertEqual(hint_folder('a/b\x00', None), 'a b')
        self.assertIsNone(hint_folder('  ', 1))

    def test_agreement_one_angle_per_playlist_and_cleanup(self):
        fake = FakeEngram(self.staging, matches={0: 16, 2: 15, 4: 17, 6: 18})
        reports, saved = self.run_request(fake)
        record = saved['engram_verification']
        self.assertEqual(record['state'], 'completed')
        self.assertEqual([r['source_id'] for r in record['playlists']], [0, 2, 4, 6])
        self.assertEqual([r['episode'] for r in record['playlists']], [16, 15, 17, 18])
        self.assertTrue(all(r['cleanup']['status'] == 'cleaned' for r in record['playlists']))
        self.assertEqual(list(self.staging.iterdir()), [])
        imports = [c for c in fake.calls if c[1] == '/api/import/start']
        self.assertEqual(len(imports), 4)
        self.assertIn('/Star Trek Season 1/', imports[0][2]['path'])
        self.assertEqual(record['playlists'][0]['hint'], {'series': 'Star Trek', 'season': 1})
        # Privacy flags re-checked before every import (once before copying, once before import).
        self.assertEqual(sum(c[1] == '/api/config' for c in fake.calls), 8)
        self.assertFalse(saved['engram_source_0']['authoritative_for_publication'])
        for media in self.files.values():
            self.assertTrue(media.is_file())
        self.assertEqual(self.store.cycle(self.cycle)['state'], 'review')  # stays detained

        proposal = engram_verify.annotate({'disc': {'season': 1}, 'rows': [
            {'playlist': p, 'number': n} for p, n in EPISODES.items()]}, saved)
        self.assertEqual({r['engram']['verdict'] for r in proposal['rows']}, {'agree'})

    def test_label_name_is_preferred_over_catalogue_series(self):
        self.store.record(self.cycle, 'operator_findings', {'facts': {
            'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 4}})
        fake = FakeEngram(self.staging, matches={0: 16})
        self.run_request(fake)
        path = next(c[2]['path'] for c in fake.calls if c[1] == '/api/import/start')
        self.assertIn('/Star Trek Season 1/', path)

    def test_catalogue_series_year_is_added_to_the_hint(self):
        refs = [{'facts': {'series': 'Star Trek: The Original Series', 'series_year': 1966,
                           'season': 1, 'disc': 4}}]
        fake = FakeEngram(self.staging, matches={0: 16, 2: 14, 4: 17, 6: 15})
        engram_verify.request(self.root, self.store, self.cycle)
        engram_verify.process_requests(self.root, self.client(fake), references=refs,
                                       store_factory=lambda: Store(self.root / 'uarm.db'))
        path = next(c[2]['path'] for c in fake.calls if c[1] == '/api/import/start')
        self.assertIn('/Star Trek (1966) Season 1/', path)
        self.assertEqual(fake.cleared, [])  # completed jobs stay in Engram's job list
        self.assertIsNone(engram_verify.series_year({'series': 'Star Trek', 'season': 1, 'disc': 4},
                                                    refs + [{'facts': {**refs[0]['facts'], 'series_year': 2009}}]))

    def test_engram_match_prefills_rows_and_picks_the_year_matching_catalogue(self):
        from uarm.disc_mapping import propose
        tos = {'facts': {'series': 'Star Trek: The Original Series', 'series_year': 1966, 'season': 1, 'disc': 4},
               'episode_names': {'14': 'Balance of Terror', '15': 'Shore Leave', '16': 'The Galileo Seven',
                                 '17': 'The Squire of Gothos'},
               'descriptive_disc': {'angle_versions': ['enhanced', 'original']}}
        voyager = {'facts': {'series': 'Star Trek: Voyager', 'season': 1, 'disc': 4},
                   'episode_names': {'14': 'Faces'}, 'descriptive_disc': {}}
        refs = [tos, voyager]
        fake = FakeEngram(self.staging, matches={0: 16, 2: 14, 4: 17})  # 00003 has no match
        engram_verify.request(self.root, self.store, self.cycle)
        engram_verify.process_requests(self.root, self.client(fake), references=refs,
                                       store_factory=lambda: Store(self.root / 'uarm.db'))
        saved = json.loads(self.store.cycle(self.cycle)['evidence'])
        proposal = engram_verify.annotate(propose(saved, refs), saved, refs)
        self.assertEqual((proposal['status'], proposal['order_basis']), ('proposed', 'engram'))
        self.assertEqual(proposal['disc']['series'], 'Star Trek: The Original Series')
        self.assertEqual([(r['number'], r['title']) for r in proposal['rows']],
                         [(16, 'The Galileo Seven'), (14, 'Balance of Terror'), (17, 'The Squire of Gothos'),
                          (None, '')])
        self.assertEqual(proposal['rows'][0]['versions'], {'0': 'enhanced', '1': 'original'})
        self.assertEqual([r['engram']['verdict'] for r in proposal['rows']],
                         ['agree', 'agree', 'agree', 'no_match'])
        body = {'series': proposal['disc']['series'], 'season': 1, 'disc': 4, 'assignments': [
            {k: r[k] for k in ('sources', 'title', 'number', 'versions')} for r in proposal['rows'] if r['title']]}
        result = confirm(self.store, self.cycle, body, actor='op')
        self.assertFalse(result['mapping']['engram_overridden'])
        # Each finished angle gets its saved identity; publishing stays a separate click.
        self.assertEqual(result['identities'], {'saved': [0, 1, 2, 3, 4, 5], 'skipped': []})
        facts = json.loads(self.store.intent(self.cycle, 1)['facts'])['facts']
        self.assertEqual(facts, {'source_id': 1, 'series': 'Star Trek: The Original Series', 'season': 1,
                                 'episode': 16, 'version': 'original'})
        self.assertIsNone(self.store.intent(self.cycle, 6))
        self.assertEqual({s['state'] for s in self.store.sources(self.cycle)}, {'complete'})
        self.assertFalse((self.root / 'manual-requests').exists())

    def test_unlabelled_angles_are_not_given_one_shared_identity(self):
        from uarm.disc_mapping import save_identities
        result = save_identities(self.store, self.cycle, {'series': 'S', 'season': 1}, [
            {'sources': [0, 1], 'number': 16, 'versions': {'0': 'unverified', '1': 'unverified'}}], actor='op')
        self.assertEqual(result['saved'], [])
        self.assertEqual(len(result['skipped']), 2)

    def test_disagreement_blocks_one_click_confirmation(self):
        _, saved = self.run_request(FakeEngram(self.staging, matches={0: 16, 2: 15, 4: 17, 6: 18}))
        body = {'series': 'Star Trek', 'season': 1, 'disc': 4, 'assignments': [
            {'sources': [0, 1], 'title': 'Balance of Terror', 'number': 14},
            {'sources': [2, 3], 'title': 'Shore Leave', 'number': 15}]}
        with self.assertRaisesRegex(ValueError, 'Engram disagrees on 00000.mpls'):
            confirm(self.store, self.cycle, body, actor='op')
        self.assertNotIn('operator_mapping', json.loads(self.store.cycle(self.cycle)['evidence']))
        saved_mapping = confirm(self.store, self.cycle, {**body, 'override_engram': True}, actor='op')['mapping']
        self.assertEqual(saved_mapping['engram_overridden'][0]['engram'], 'S01E16')
        self.assertFalse(saved_mapping['authoritative_for_publication'])
        verdicts = engram_verify.annotate({'disc': {'season': 1}, 'rows': [
            {'playlist': '00000.mpls', 'number': 14}]}, saved)['rows'][0]['engram']
        self.assertEqual((verdicts['verdict'], verdicts['code']), ('disagree', 'S01E16'))

    def test_no_reference_subtitles_is_an_explicit_no_match(self):
        _, saved = self.run_request(FakeEngram(self.staging))
        rows = saved['engram_verification']['playlists']
        self.assertEqual({r['status'] for r in rows}, {'no_match'})
        self.assertEqual(rows[0]['reason'], 'no reference subtitles were available')
        verdict = engram_verify.compare({'number': 16}, rows[0])
        self.assertEqual(verdict['verdict'], 'no_match')

    def test_privacy_flags_on_never_copies_or_imports(self):
        fake = FakeEngram(self.staging, config={'discdb_contributions_enabled': True})
        _, saved = self.run_request(fake)
        rows = saved['engram_verification']['playlists']
        self.assertEqual({r['reason'] for r in rows}, {'Engram privacy settings not verified disabled'})
        self.assertFalse(any(c[1] == '/api/import/start' for c in fake.calls))
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_staging_collision_never_overwrites(self):
        request = engram_verify.request(self.root, self.store, self.cycle)
        taken = self.staging / f'uarm-{self.cycle}-source-0-{request["id"][:8]}'
        taken.mkdir()
        (taken / 'foreign.txt').write_text('not ours')
        fake = FakeEngram(self.staging, matches={2: 15})
        engram_verify.process_requests(self.root, self.client(fake),
                                       store_factory=lambda: Store(self.root / 'uarm.db'))
        rows = json.loads(self.store.cycle(self.cycle)['evidence'])['engram_verification']['playlists']
        self.assertEqual(rows[0]['reason'], 'staging location unsafe or already used')
        self.assertEqual(rows[1]['status'], 'matched')
        # A stage this run did not create is never deleted.
        self.assertEqual(rows[0]['cleanup']['status'], 'nothing_staged')
        self.assertEqual((taken / 'foreign.txt').read_text(), 'not ours')

    def test_library_copy_is_reported_as_leftover_and_review_job_is_ended(self):
        fake = FakeEngram(self.staging, matches={0: 16, 2: 15, 4: 17, 6: 18}, leftover=True, review=True)
        _, saved = self.run_request(fake)
        row = saved['engram_verification']['playlists'][0]
        self.assertEqual(row['cleanup']['status'], 'residual')
        self.assertEqual(row['cleanup']['leftovers'], ['/media/tv/Show/Season 1/x.mkv'])
        self.assertTrue(any(c[1].endswith('/cancel') for c in fake.calls))
        self.assertEqual(fake.cleared, [1, 2, 3, 4])  # cancelled jobs leave Engram's job list
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_insufficient_space_skips_copy(self):
        fake = FakeEngram(self.staging, matches={0: 16})
        engram_verify.request(self.root, self.store, self.cycle)
        with unittest.mock.patch.object(engram_verify.shutil, 'disk_usage',
                                        return_value=shutil._ntuple_diskusage(1, 1, 10)):
            engram_verify.process_requests(self.root, self.client(fake),
                                           store_factory=lambda: Store(self.root / 'uarm.db'))
        rows = json.loads(self.store.cycle(self.cycle)['evidence'])['engram_verification']['playlists']
        self.assertEqual({r['reason'] for r in rows}, {'not enough free staging space for a copy of this file'})
        self.assertEqual(fake.calls, [])

    def test_published_file_is_read_in_place_and_unchanged(self):
        published = self.root / 'released' / 'S01E16.mkv'
        published.parent.mkdir()
        shutil.move(self.files[0], published)
        before = published.read_bytes()
        self.store.db.execute("UPDATE sources SET state='released', released_path=? WHERE cycle_id=? AND source_id=0",
                              (str(published), self.cycle))
        self.store.db.commit()
        _, saved = self.run_request(FakeEngram(self.staging, matches={0: 16, 2: 15, 4: 17, 6: 18}))
        row = saved['engram_verification']['playlists'][0]
        self.assertEqual((row['origin'], row['status'], row['episode']), ('published', 'matched', 16))
        self.assertEqual(published.read_bytes(), before)

    def test_interrupted_run_is_cleaned_not_replayed(self):
        request = engram_verify.request(self.root, self.store, self.cycle)
        path = self.root / 'engram-requests' / (request['id'] + '.json')
        durable_json(path, {**json.loads(path.read_text()), 'state': 'running'})
        stale = self.staging / f'uarm-{self.cycle}-source-2-{request["id"][:8]}'
        stale.mkdir()
        fake = FakeEngram(self.staging)
        engram_verify.process_requests(self.root, self.client(fake),
                                       store_factory=lambda: Store(self.root / 'uarm.db'))
        self.assertFalse(stale.exists())
        self.assertEqual(json.loads(self.store.cycle(self.cycle)['evidence'])['engram_verification']['state'],
                         'interrupted')
        self.assertFalse(any(c[1] == '/api/import/start' for c in fake.calls))

    def test_second_processor_waits_for_the_lock(self):
        import fcntl
        engram_verify.request(self.root, self.store, self.cycle)
        fake = FakeEngram(self.staging, matches={0: 16})
        with (self.root / 'engram-requests' / '.process.lock').open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(engram_verify.process_requests(self.root, self.client(fake),
                             store_factory=lambda: Store(self.root / 'uarm.db')), [])
        self.assertEqual(fake.calls, [])

    def test_request_validation(self):
        engram_verify.request(self.root, self.store, self.cycle)
        with self.assertRaisesRegex(ValueError, 'already queued'):
            engram_verify.request(self.root, self.store, self.cycle)
        movie = self.store.create('/dev/sr1', 'movie', evidence())
        with self.assertRaisesRegex(ValueError, 'TV cycle'):
            engram_verify.request(self.root, self.store, movie)
        bench = self.store.create('/dev/sr2', 'tv', evidence(execution_mode='benchmark'))
        with self.assertRaisesRegex(ValueError, 'real cycle'):
            engram_verify.request(self.root, self.store, bench)


class EngramVerifyWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def call(self, path, data=None):
        request = urllib.request.Request(self.base + path, json.dumps(data).encode() if data else None,
                                         {'Content-Type': 'application/json'})
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)

    def test_queue_and_proposal_show_engram(self):
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('/dev/sr0', 'tv', evidence())
        status, proposal = self.call('/api/disc-mapping?cycle=' + cycle)
        self.assertFalse(proposal['engram_verify_available'])
        self.assertIsNone(proposal['engram'])
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.call('/api/engram/verify', {'cycle': cycle})  # supervisor not offering it
        self.assertEqual(error.exception.code, 409); error.exception.close()
        durable_json(runtime_dir(Path(self.tmp.name)) / 'monitor-status.json', {'engram_verify': True})
        self.assertTrue(self.call('/api/disc-mapping?cycle=' + cycle)[1]['engram_verify_available'])
        status, queued = self.call('/api/engram/verify', {'cycle': cycle})
        self.assertEqual((status, queued['state']), (202, 'requested'))
        self.assertTrue((Path(self.tmp.name) / 'engram-requests' / (queued['id'] + '.json')).is_file())
        self.assertEqual(self.call('/api/disc-mapping?cycle=' + cycle)[1]['engram']['state'], 'requested')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.call('/api/engram/verify', {'cycle': cycle})
        self.assertEqual(error.exception.code, 409); error.exception.close()


if __name__ == '__main__':
    unittest.main()
