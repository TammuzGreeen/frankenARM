import json
import tempfile
import threading
import urllib.error
import urllib.request
import unittest
from pathlib import Path

from uarm.store import Store
from uarm.ui_api import overview
from uarm.web import App


class UiOverviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'uarm.db')
        self.addCleanup(self.store.db.close)

    def test_no_cycles(self):
        self.assertIsNone(overview(self.store)['job'])

    def test_progress_only_from_real_measurements(self):
        cycle = self.store.create('/dev/x', 'tv', {'simulated': False, 'source_plan': {'selected': [1, 2]}})
        for sid in (1, 2):
            self.store.reserve(cycle, sid, f'/tmp/{cycle}-{sid}.mkv')
        self.store.state(cycle, 'extracting')
        self.store.source_state(cycle, 1, 'complete')
        job = overview(self.store)['job']
        self.assertEqual(job['progress'], {'percent': None, 'done': 1, 'total': 2})
        self.store.record(cycle, 'progress_source_2', {'percent': 50.0})
        self.assertEqual(overview(self.store)['job']['progress']['percent'], 75.0)

    def test_publish_requires_saved_operator_identity(self):
        cycle = self.store.create('/dev/x', 'tv', {'simulated': False, 'source_plan': {'selected': [1]}})
        self.store.reserve(cycle, 1, f'/tmp/{cycle}-1.mkv')
        self.store.source_state(cycle, 1, 'complete')
        self.store.state(cycle, 'review')
        self.assertFalse(overview(self.store)['job']['publish_candidate'])
        self.store.record(cycle, 'operator_findings', {'category': 'tv', 'facts': {'series': 'S', 'season': 1}})
        job = overview(self.store)['job']
        # video needs a saved human assignment per finished title, not just a disc identity
        self.assertFalse(job['publish_candidate'])
        self.assertEqual(job['publish_route'], 'release-corrected')
        self.assertEqual(job['facts'], {'series': 'S', 'season': 1})
        self.store.set_intent(cycle, 1, 'correct', {'category': 'tv', 'facts': {'source_id': 1}})
        self.assertTrue(overview(self.store)['job']['publish_candidate'])

    def test_audio_publish_needs_only_saved_disc_identity_and_named_cycle(self):
        cycle = self.store.create('/dev/x', 'music', {'simulated': False, 'source_plan': {'selected': [1]}})
        self.store.reserve(cycle, 1, f'/tmp/{cycle}-1.flac')
        self.store.source_state(cycle, 1, 'complete')
        self.store.state(cycle, 'review')
        self.store.record(cycle, 'operator_findings', {'category': 'music', 'facts': {'artist': 'A', 'album': 'B'}})
        self.store.create('/dev/y', 'movie')
        job = overview(self.store, cycle)['job']
        self.assertEqual((job['id'], job['publish_route'], job['publish_candidate']), (cycle, 'publish-all', True))

    def test_recognition_placeholders_are_not_identity(self):
        cycle = self.store.create('/dev/x', 'unknown', {'recognition': [
            {'engine': 'v', 'model': 'm', 'fields': {'category': 'movie', 'title': 'unknown', 'year': 1999}}]})
        job = overview(self.store)['job']
        self.assertEqual(job['facts'], {'year': 1999})
        self.assertEqual(job['identity_origin'], 'recognition')
        self.assertEqual(json.loads(self.store.cycle(cycle)['evidence'])['recognition'][0]['fields']['title'], 'unknown')


class UiServingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def fetch(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            self.addCleanup(e.close)
            return e.code, e.headers, e.read()

    def test_overview_endpoint_and_legacy_console_untouched(self):
        status, _, body = self.fetch('/api/ui/overview')
        self.assertEqual(status, 200)
        self.assertIsNone(json.loads(body)['job'])
        status, _, body = self.fetch('/')
        self.assertEqual((status, b'Local Console' in body), (200, True))

    def test_ui_path_serves_shell_without_traversal(self):
        ui = Path(__file__).resolve().parents[1] / 'uarm' / 'static' / 'ui'
        if not (ui / 'index.html').is_file():
            self.skipTest('UI not built (cd ui && npm run build)')
        for path in ('/ui', '/ui/', '/ui/settings'):
            status, headers, body = self.fetch(path)
            self.assertEqual(status, 200)
            self.assertIn(b'<div id="root">', body)
            self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        self.assertEqual(self.fetch('/ui/assets/../../../../web.py')[0], 404)
        self.assertEqual(self.fetch('/ui/assets/%2e%2e/%2e%2e/web.py')[0], 404)

    def test_pwa_files_served_and_api_never_cached_by_worker(self):
        ui = Path(__file__).resolve().parents[1] / 'uarm' / 'static' / 'ui'
        if not (ui / 'index.html').is_file():
            self.skipTest('UI not built (cd ui && npm run build)')
        status, headers, body = self.fetch('/ui/sw.js')
        self.assertEqual(status, 200)
        self.assertIn('javascript', headers['Content-Type'])
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn(b"url.pathname.startsWith('/api/')", body)
        for name in ('icon-192.png', 'icon-512.png', 'icon-maskable-512.png'):
            status, headers, body = self.fetch('/ui/' + name)
            self.assertEqual((status, headers['Content-Type']), (200, 'image/png'))
            self.assertEqual(body[:8], b'\x89PNG\r\n\x1a\n')
        status, _, body = self.fetch('/ui/manifest.webmanifest')
        self.assertIn(b'"purpose": "maskable"', body)


if __name__ == '__main__':
    unittest.main()
