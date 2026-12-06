"""History entries, retained photographs and operator corrections; no hardware."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from uarm.hardware import QualificationError, checked_snapshot
from uarm.store import Store
from uarm.web import App

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)
JPEG = b'\xff\xd8' + b'fixture-only' * 70 + b'\xff\xd9'


class FindingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.photo = self.root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
        self.photo.parent.mkdir()
        self.photo.write_bytes(JPEG)
        os.utime(self.photo, (time.time() - 86400,) * 2)
        with Store(self.root / 'uarm.db') as store:
            self.cycle = store.create('/dev/sr0', 'movie', {'simulated': False,
                'snapshot_reference': str(self.photo), 'disc_format': 'dvd', 'recognition': [
                    {'engine': 'engine_1', 'model': 'one:9b', 'error': 'ValueError: unparsable'},
                    {'engine': 'engine_2', 'model': 'two:8b', 'raw': 'secret transcript',
                     'fields': {'category': 'tv', 'series': 'Fixture', 'season': 1}}]})
            store.state(self.cycle, 'review')
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as response:
            return response.read()

    def post(self, data):
        request = urllib.request.Request(self.base + '/api/findings', json.dumps(data).encode(),
                                         {'Content-Type': 'application/json'})
        with urllib.request.urlopen(request) as response:
            return json.load(response)

    def test_old_photograph_is_viewable_but_cannot_authorize_hardware(self):
        self.assertEqual(self.get('/api/snapshots/' + self.photo.name), JPEG)
        with self.assertRaisesRegex(QualificationError, 'recent'):
            checked_snapshot(self.root, self.photo.name)

    def test_unsafe_or_damaged_photographs_stay_unavailable(self):
        link = self.photo.with_name('disc-' + 'b' * 32 + '.jpg')
        link.symlink_to(self.photo)
        broken = self.photo.with_name('disc-' + 'c' * 32 + '.jpg')
        broken.write_bytes(b'x' * 600)
        for name in (link.name, broken.name, 'disc-' + 'd' * 32 + '.jpg', '../uarm.db'):
            with self.subTest(name=name), self.assertRaises(urllib.error.HTTPError) as error:
                self.get('/api/snapshots/' + name)
            error.exception.close()

    def test_history_and_status_carry_photo_and_engine_readings(self):
        for rows in (json.loads(self.get('/api/history'))['items'],
                     json.loads(self.get('/api/status'))['recent']):
            row = rows[0]
            self.assertEqual((row['photo'], row['disc_format']), (self.photo.name, 'dvd'))
            self.assertEqual(row['engines'][0]['error'], 'ValueError: unparsable')
            self.assertEqual(row['engines'][1]['fields']['series'], 'Fixture')
            self.assertNotIn('secret transcript', json.dumps(rows))
            self.assertIsNone(row['corrected'])

    def test_correction_is_recorded_without_publishing_or_replacing_engine_evidence(self):
        record = self.post({'cycle': self.cycle, 'category': 'tv',
                            'facts': {'series': ' Right Series ', 'season': 2, 'episodes': [3, 1, 3]}})
        self.assertEqual(record['facts'], {'series': 'Right Series', 'season': 2, 'episodes': [1, 3]})
        row = json.loads(self.get('/api/history'))['items'][0]
        self.assertEqual(row['corrected']['facts'], record['facts'])
        self.assertEqual(row['engines'][1]['fields']['series'], 'Fixture')
        self.assertEqual(row['state'], 'review')
        self.assertFalse((self.root / 'manual-requests').exists())

    def test_invalid_or_active_corrections_are_refused(self):
        valid = {'cycle': self.cycle, 'category': 'tv', 'facts': {'season': 1}}
        for change in ({'category': 'game'}, {'facts': {'title': 'not a tv field'}},
                       {'facts': {'season': '1'}}, {'facts': {'series': '  '}},
                       {'facts': {'episodes': [0]}}, {'cycle': 'f' * 32}, {'extra': 1}):
            with self.subTest(change=change), self.assertRaises(urllib.error.HTTPError) as error:
                self.post({**valid, **change})
            self.assertEqual(error.exception.code, 409)
            error.exception.close()
        with Store(self.root / 'uarm.db') as store:
            store.state(self.cycle, 'extracting')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post(valid)
        error.exception.close()
        with Store(self.root / 'uarm.db') as store:
            self.assertNotIn('operator_findings', json.loads(store.cycle(self.cycle)['evidence']))

    def test_future_catalogue_search_is_visible_and_rescoped_on_correction(self):
        from uarm.catalogue_search import KEY, record
        from uarm.masterlists import load
        from uarm.video_metadata import KEY as ARCHIVE, scan_report
        folder = self.root / 'masterlists'
        folder.mkdir()
        (folder / 'fixture.json').write_text(json.dumps({
            'id': 'voyager-s1d1', 'facts': {'series': 'Star Trek: Voyager',
            'media_type': 'tv', 'season': 1, 'disc': 1}}))
        with Store(self.root / 'uarm.db') as store:
            store.record(self.cycle, 'recognition', [])
            store.record(self.cycle, ARCHIVE, scan_report(
                self.cycle, [], {2: 'Star Trek Season 1: Disc 1', 32: 'STAR_TREK_S1D1'},
                None, self.photo))
            record(store, self.cycle, load(folder))
        row = json.loads(self.get('/api/history'))['items'][0]
        self.assertEqual(row['catalogue_search']['status'], 'search_leads')
        self.assertEqual(row['catalogue_search']['candidate_count'], 1)
        self.post({'cycle': self.cycle, 'category': 'tv',
                   'facts': {'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 1}})
        row = json.loads(self.get('/api/history'))['items'][0]
        self.assertEqual(row['catalogue_search']['status'], 'missing_reference')
        self.assertEqual(row['catalogue_search']['candidate_count'], 0)
        self.assertEqual(row['catalogue_search']['label_count'], 1)
        self.assertEqual(row['engines'], [])
        self.assertEqual(row['state'], 'review')
        self.assertFalse((self.root / 'manual-requests').exists())


if __name__ == '__main__':
    unittest.main()
