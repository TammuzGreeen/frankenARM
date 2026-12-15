import importlib.util
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / 'scripts' / 'check-web-auth.py'
spec = importlib.util.spec_from_file_location('check_web_auth', MODULE)
auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth)


class FakeHandler(BaseHTTPRequestHandler):
    received = []

    def do_GET(self):
        self.received.append((self.path, self.headers.get('Authorization', '')))
        code = (302 if self.headers.get('Authorization') == 'Basic Zml4dHVyZTpyZWRpcmVjdA==' else
                200 if self.headers.get('Authorization') == 'Basic Zml4dHVyZTpmaXh0dXJl' else 401)
        self.send_response(code)
        if code == 302:
            self.send_header('Location', 'https://not-uarm.example/steal')
        self.end_headers()

    def log_message(self, *args):
        pass


class AuthCheckTests(unittest.TestCase):
    def test_local_check_reports_status_only_and_does_not_follow_redirect(self):
        server = HTTPServer(('127.0.0.1', 0), FakeHandler)
        FakeHandler.received = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/api/status'
            self.assertEqual(auth.check(url, 'fixture', 'fixture'), (200, True))
            self.assertEqual(auth.check(url, 'fixture', 'incorrect'), (401, False))
            self.assertEqual(auth.check(url, 'fixture', 'redirect'), (302, False))
            self.assertEqual(len(FakeHandler.received), 3)
            with self.assertRaises(ValueError):
                auth.check(url.replace('/api/status', '/redirect'), 'fixture', 'fixture')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
