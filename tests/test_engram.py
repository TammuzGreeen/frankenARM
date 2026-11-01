import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from uarm.engram import EngramClient
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class EngramTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'uarm.db')
        self.cycle = self.store.create('/dev/fixture', 'tv', {'simulated': False})
        folder = self.root / 'detention' / self.cycle / 'source-3'
        folder.mkdir(parents=True)
        self.media = folder / f'DETAINED_{self.cycle}_source3.mkv'
        self.media.write_bytes(b'synthetic fixture, not a disc')
        self.store.reserve(self.cycle, 3, self.media)
        self.store.source_state(self.cycle, 3, 'complete', {'verified': True,
            'bytes': self.media.stat().st_size, 'sha256': hashlib.sha256(self.media.read_bytes()).hexdigest()})
        self.stage = self.root / 'engram' / 'staging'
        self.stage.mkdir(parents=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_privacy_failure_never_copies_original(self):
        def request(method, path, body=None):
            self.assertEqual(path, '/api/config')
            return {'enable_fingerprint_contributions': True}
        result = EngramClient('http://127.0.0.1:18737', self.stage,
                              request=request).analyze(self.store, self.cycle, 3)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(list(self.stage.iterdir()), [])
        self.assertTrue(self.media.exists())

    def test_mock_import_terminal_results_and_scoped_cleanup(self):
        calls = []
        path = '/staging/uarm-' + self.cycle + '-source-3'
        def request(method, route, body=None):
            calls.append((method, route))
            if route == '/api/config':
                return dict.fromkeys(('enable_fingerprint_contributions',
                     'discdb_contributions_enabled', 'fingerprint_disclosure_accepted'), False)
            if route == '/api/staging/import':
                self.assertEqual(body['staging_path'], path)
                self.assertEqual(body['content_type'], 'tv')
                self.assertEqual((self.stage / Path(path).name / self.media.name).read_bytes(), self.media.read_bytes())
                return {'status': 'created', 'job_id': 17}
            if route == '/api/jobs/17':
                return {'state': 'completed', 'content_type': 'tv',
                        'tmdb_name': 'Series', 'staging_path': path}
            if route == '/api/jobs/17/titles':
                return [{'organized_from': path + '/' + self.media.name,
                         'matched_episode': 'S01E02', 'match_source': 'subtitle',
                         'match_confidence': .96, 'organized_to': '/media/tv/Series.mkv'}]
            if route == '/api/staging/job/17' and method == 'DELETE':
                return {'deleted': True}
            raise AssertionError((method, route))
        client = EngramClient('http://127.0.0.1:18737', self.stage, request=request)
        result = client.analyze(self.store, self.cycle, 3)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['sources']['3']['facts']['episode'], 2)
        self.assertFalse(result['sources']['3']['support']['independent'])
        self.assertFalse(result['tmdb_configured'])
        self.assertTrue(self.media.is_file())
        cleaned = client.cleanup_job_copy(self.cycle, 3, result)
        self.assertEqual(cleaned['status'], 'cleaned')
        self.assertEqual(cleaned['organized_residual'], ['/media/tv/Series.mkv'])
        self.assertEqual(calls[-1], ('DELETE', '/api/staging/job/17'))

    def test_unknown_result_keeps_source_unresolved_and_reports_tmdb_absence(self):
        path = '/staging/uarm-' + self.cycle + '-source-3'
        def request(method, route, body=None):
            if route == '/api/config':
                return dict.fromkeys(('enable_fingerprint_contributions',
                    'discdb_contributions_enabled', 'fingerprint_disclosure_accepted'), False)
            if route == '/api/staging/import':
                return {'status': 'created', 'job_id': 5}
            if route == '/api/jobs/5':
                return {'state': 'completed', 'content_type': 'unknown', 'tmdb_name': None}
            if route == '/api/jobs/5/titles':
                return [{'job_id': 5, 'organized_from': path + '/' + self.media.name,
                         'organized_to': '/config/engram/movies/placeholder.mkv',
                         'match_confidence': 0}]
            if route == '/api/staging/job/5':
                return {'reason': 'Staging directory already removed'}
            raise AssertionError(route)
        client = EngramClient('http://127.0.0.1:18737', self.stage, request=request)
        result = client.analyze(self.store, self.cycle, 3)
        self.assertEqual(result['sources'], {})
        self.assertFalse(result['tmdb_configured'])
        self.assertEqual(client.cleanup_job_copy(self.cycle, 3, result)['status'], 'cleaned')
        self.assertEqual(client.cleanup_job_copy(self.cycle, 2, result)['status'], 'blocked')

    def test_only_exact_run_owned_isolated_organized_copy_can_be_removed(self):
        import os
        run = 'a' * 32
        cycle = self.cycle
        stage = self.root / 'engram' / 'staging'
        library = self.root / 'engram' / 'library' / 'tv' / 'Series'
        library.mkdir(parents=True)
        path = library / 'episode.mkv'
        path.write_bytes(self.media.read_bytes())
        old = self.root / 'engram' / 'config' / 'engram' / 'tv' / 'old.mkv'
        old.parent.mkdir(parents=True)
        old.write_bytes(b'unrelated historical media')
        original = (self.root / 'benchmark' / 'runs' / run / 'detention' / cycle /
                    'source-3' / f'DETAINED_{cycle}_source3.mkv')
        expected = f'/staging/uarm-{run}-{cycle}-source-3'
        copy = stage / expected.removeprefix('/staging/') / original.name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entry = {'path': str(original), 'source_id': 3, 'bytes': path.stat().st_size,
                 'sha256': digest}
        result = {'run_id': run, 'status': 'complete', 'job_id': 9,
                  'job': {'state': 'completed'}, 'staging_path': expected,
                  'staged_copy': str(copy), 'staged_sha256': digest,
                  'titles': [{'job_id': 9, 'state': 'completed',
                              'file_size_bytes': entry['bytes'],
                              'organized_from': expected + '/' + copy.name,
                              'organized_to': '/media/tv/Series/episode.mkv'}]}
        config = {'library_movies_path': '/media/movies', 'library_tv_path': '/media/tv'}
        client = EngramClient('http://127.0.0.1:18737', stage,
                              request=lambda method, route, body=None: config)
        self.assertEqual(client.cleanup_organized(cycle, 3, {**result, 'run_id': None}, entry)['status'], 'blocked')
        self.assertTrue(path.exists())
        path.write_bytes(b'changed')
        self.assertEqual(client.cleanup_organized(cycle, 3, result, entry)['status'], 'blocked')
        path.write_bytes(self.media.read_bytes())
        self.assertEqual(client.cleanup_organized(cycle, 3, result, {**entry, 'path': str(old)})['status'], 'blocked')
        self.assertTrue(path.exists())
        self.assertEqual(client.cleanup_organized(cycle, 3, result, entry)['status'], 'cleaned')
        self.assertFalse(path.exists())
        self.assertEqual(old.read_bytes(), b'unrelated historical media')

    def test_unverified_or_missing_source_never_imports(self):
        self.store.source_state(self.cycle, 3, 'failed', {'verified': False})
        def unavailable(*args):
            raise AssertionError('Engram called for unverified source')
        result = EngramClient('http://127.0.0.1:18737', self.stage,
                              request=unavailable).analyze(self.store, self.cycle, 3)
        self.assertEqual(result['status'], 'ineligible')
        self.assertTrue(self.media.exists())
