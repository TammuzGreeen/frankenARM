import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from uarm.web import App
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class WebTests(unittest.TestCase):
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

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as response:
            return json.load(response)

    def post(self, path, data, origin=None):
        request = urllib.request.Request(self.base + path, json.dumps(data).encode(),
                   {'Content-Type': 'application/json', **({'Origin': origin} if origin else {})})
        with urllib.request.urlopen(request) as response:
            return json.load(response)

    def test_local_dashboard_history_and_review(self):
        with urllib.request.urlopen(self.base) as response:
            self.assertIn(b'Universal Autonomous Ripping Machine', response.read())
        self.assertEqual(self.get('/api/status')['drive'], 'DISABLED')
        self.post('/api/simulate', {'category': 'movie'})
        for _ in range(40):
            rows = self.get('/api/history?limit=2')['items']
            if rows and rows[0]['state'] == 'review':
                break
            time.sleep(.1)
        self.assertEqual(rows[0]['state'], 'review')
        cycle = rows[0]['id']
        job = self.get('/api/cycles/' + cycle)
        self.assertEqual(job['sources'][0]['state'], 'complete')
        self.assertIn('DETAINED_', job['sources'][0]['path'])
        assignment = {'cycle': cycle, 'source_id': 0, 'category': 'movie',
                      'facts': {'title': 'Manual Film', 'source_id': 0}}
        self.assertIn('Manual Film.mkv', self.post('/api/preview', assignment)['filename'])
        self.assertIn('released-simulated', self.post('/api/release', assignment)['filename'])
        self.assertEqual(self.get('/api/cycles/' + cycle)['sources'][0]['state'], 'released')

    def test_cross_origin_and_bad_cycle_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/simulate', {'category': 'tv'}, origin='https://bad.example')
        self.assertEqual(err.exception.code, 403)
        err.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.get('/api/cycles/../not-a-cycle')
        self.assertIn(err.exception.code, (400, 404))
        err.exception.close()

    def test_restart_reconciles_before_accepting_new_cycle(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('simulated-drive', 'movie')
            store.state(cycle, 'extracting')
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.assertEqual(self.get('/api/cycles/' + cycle)['state'], 'interrupted')
        self.post('/api/simulate', {'category': 'movie'})


if __name__ == '__main__':
    unittest.main()
