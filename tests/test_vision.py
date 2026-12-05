import asyncio
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from uarm.vision import compatible, observe, reconcile, schema, two_local, validate

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class VisionTests(unittest.TestCase):
    def test_partial_observation_enriched_by_unique_compatible_reference(self):
        ref = {'id': 'voyager/s2d1', 'facts': {'media_type': 'tv', 'series': 'Voyager',
                'season': 2, 'episodes': [1, 2], 'disc': 1}, 'aliases': []}
        observations = [{'model': 'one', 'fields': {'category': 'tv', 'series': 'Voyager',
                        'season': 2, 'disc': 1}}, {'model': 'two', 'error': 'invalid response'}]
        decision = reconcile(observations, references=[ref])
        self.assertEqual(decision['fields']['episodes'], [1, 2])
        self.assertEqual(decision['reference']['status'], 'compatible')
        self.assertEqual(decision['attribution']['episodes'], ['descriptive reference:voyager/s2d1'])

    def test_partial_compatible(self):
        a = {'model': 'a', 'fields': {'series': 'Star Trek', 'season': 2}}
        b = {'model': 'b', 'fields': {'series': 'Star Trek: Voyager', 'episodes': [1, 2]}}
        merged = reconcile([a, b])
        self.assertEqual(merged['fields']['series'], 'Star Trek: Voyager')
        self.assertEqual(merged['fields']['season'], 2)
        self.assertFalse(merged['conflicts'])

    def test_fallback_resolves_dispute_with_one_model(self):
        a = {'model': 'a', 'fields': {'season': 1, 'series': 'Voyager'}}
        b = {'model': 'b', 'fields': {'season': 2, 'series': 'Voyager'}}
        result = reconcile([a, b], {'model': 'external', 'fields': {'season': 2, 'episodes': [1, 2]}})
        self.assertEqual(result['fields']['season'], 2)
        self.assertEqual(result['fields']['episodes'], [1, 2])
        self.assertFalse(result['conflicts'])

    def test_unresolved_conflict_removed(self):
        result = reconcile([{'model': 'a', 'fields': {'series': 'Voyager'}},
                            {'model': 'b', 'fields': {'series': 'Deep Space Nine'}}])
        self.assertIn('series', result['conflicts'])
        self.assertNotIn('series', result['fields'])

    def test_schema_validation(self):
        with self.assertRaises(ValueError):
            validate({'season': True})
        with self.assertRaises(ValueError):
            validate({'episodes': [1, 1]})
        self.assertEqual(validate({'author': 'Author', 'performer': 'Not Author'}),
                         {'author': 'Author', 'performer': 'Not Author'})

    def test_bounded_two_model_requests(self):
        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                response = json.dumps({'done': True, 'message': {'content': json.dumps({
                    'category': 'movie', 'title': 'Synthetic Film' if body['model'] == 'a' else 'Synthetic Film'})}}).encode()
                self.send_response(200); self.send_header('Content-Length', str(len(response)))
                self.end_headers(); self.wfile.write(response)
            def log_message(self, *_):
                pass
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            image = Path(tmp) / 'disc.jpg'
            image.write_bytes(b'\xff\xd8' + b'a' * 110 + b'\xff\xd9')
            server = ThreadingHTTPServer(('127.0.0.1', 0), Model)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                with patch.dict(os.environ, {'http_proxy': 'http://127.0.0.1:1',
                                             'HTTP_PROXY': 'http://127.0.0.1:1',
                                             'no_proxy': '', 'NO_PROXY': ''}):
                    results = asyncio.run(two_local(f'http://127.0.0.1:{server.server_port}',
                                                    ['a', 'b'], [image]))
                self.assertEqual([r['model'] for r in results], ['a', 'b'])
                self.assertEqual(reconcile(results)['fields']['title'], 'Synthetic Film')
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=5)

    def test_rejects_deceptive_public_model_hosts_before_image_load(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            image = Path(tmp) / 'disc.jpg'
            image.write_bytes(b'x' * 150)
            for host in ('172.64.0.1', '10.example.org', '192.168.bad.example', '8.8.8.8'):
                with self.subTest(host=host), self.assertRaises(ValueError):
                    observe(f'http://{host}:11434', 'model', [image])

    def test_redirect_never_follows_photos_to_public_endpoint(self):
        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(302); self.send_header('Location', 'https://example.org/receive')
                self.end_headers()
            def log_message(self, *_):
                pass
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            image = Path(tmp) / 'disc.jpg'
            image.write_bytes(b'x' * 150)
            server = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                with self.assertRaises(ValueError):
                    observe(f'http://127.0.0.1:{server.server_port}', 'model', [image])
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=5)


class BoundedAnswerTests(unittest.TestCase):
    def test_long_literal_evidence_is_truncated_not_rejected(self):
        fields = validate({'category': 'tv', 'series': 'Show', 'season': 2, 'episodes': [5, 6],
                           'visible_text': 'x' * 900 + ' ' + 'y' * 5000,
                           'uncertainties': ['u' * 500] * 40})
        self.assertEqual(fields['series'], 'Show')
        self.assertEqual(len(fields['visible_text']), 2000)
        self.assertEqual((len(fields['uncertainties']), len(fields['uncertainties'][0])), (30, 200))

    def test_identity_fields_keep_strict_limits(self):
        with self.assertRaises(ValueError):
            validate({'category': 'tv', 'series': 'S' * 201})

    def test_schema_bounds_lists_and_text_for_the_model_grammar(self):
        properties = schema()['properties']
        self.assertEqual(properties['episodes']['maxItems'], 60)
        self.assertEqual(properties['tracks']['maxItems'], 99)
        self.assertEqual(properties['uncertainties']['maxItems'], 30)
        self.assertEqual(properties['visible_text']['maxLength'], 2000)
        self.assertEqual(properties['title']['maxLength'], 200)
