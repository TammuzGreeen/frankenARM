"""Tiny fake Ollama endpoint for offline vision tests."""
import json
import tempfile
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


@contextmanager
def fake_model(content, done=True, done_reason='stop', thinking=None, requests=None):
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            received = self.rfile.read(int(self.headers['Content-Length']))
            if requests is not None:
                requests.append(json.loads(received))
            message = {'content': content, **({'thinking': thinking} if thinking else {})}
            body = json.dumps({'done': done, 'done_reason': done_reason,
                               'message': message}).encode()
            self.send_response(200); self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)
        def log_message(self, *_):
            pass
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        image = Path(tmp) / 'disc.jpg'
        image.write_bytes(b'\xff\xd8' + b'a' * 110 + b'\xff\xd9')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Model)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', image
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)
