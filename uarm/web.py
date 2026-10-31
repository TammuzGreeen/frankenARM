"""LAN-capable API and replaceable first UI. Does not own hardware."""
import asyncio
import base64
import binascii
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import signal
import stat
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .scan import Title
from .store import Store
from .workflow import SimulatedExtractor, destination, release, run_simulated


class App(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, state):
        if address[0] == '0.0.0.0':
            raise ValueError('bind an explicit interface instead of every interface')
        self.state_root = Path(state).resolve()
        self.state_root.mkdir(parents=True, exist_ok=True)
        self._lock_file = (self.state_root / '.uarm-web.lock').open('a+')
        try:
            fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._lock_file.close()
            raise RuntimeError('another UARM server owns this state')
        try:
            hardware_fd = os.open(self.state_root / '.hardware.lock',
                                  os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                try:
                    fcntl.flock(hardware_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise RuntimeError('hardware job active; cannot reconcile state') from exc
                with Store(self.state_root / 'uarm.db') as store:
                    store.reconcile()
            finally:
                os.close(hardware_fd)
        except BaseException:
            self._lock_file.close()
            raise
        self.active = set()
        self.lock = threading.Lock()
        self.hardware_enabled = os.environ.get('UARM_HARDWARE_ENABLED') == '1'
        self.hardware_drive = os.environ.get('UARM_DRIVE', '')
        self.hardware_generic = os.environ.get('UARM_GENERIC', '')
        self.hardware_makemkv = os.environ.get('UARM_MAKEMKV_PATH', '')
        self.hardware_makemkv_settings = os.environ.get('UARM_MAKEMKV_SETTINGS', '')
        self.hardware_camera = os.environ.get('UARM_CAMERA', '')
        self.captured_snapshots = set()
        self.hardware_task = None
        self.hardware_loop = None
        self.hardware_thread = None
        self.hardware_cancel_requested = False
        self.hardware_error = None
        self._model_checked = 0
        self._model_status = 'not configured'
        self.password = None
        self.preview_key = secrets.token_bytes(32)
        if address[0] != '127.0.0.1':
            password_file = self.state_root / '.web-password'
            try:
                descriptor = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                metadata = password_file.lstat()
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                    raise ValueError('LAN password file must be a private regular file')
            else:
                with os.fdopen(descriptor, 'w') as handle:
                    handle.write(secrets.token_urlsafe(32) + '\n')
            self.password = password_file.read_text().strip()
            if len(self.password) < 32:
                raise ValueError('LAN password must be at least 32 characters')
        super().__init__(address, Handler)

    def model_status(self):
        url = os.environ.get('UARM_OLLAMA_URL', '').rstrip('/')
        models = (os.environ.get('UARM_VISION_MODEL_1', ''),
                  os.environ.get('UARM_VISION_MODEL_2', ''))
        if not url or not all(models) or models[0] == models[1]:
            return 'not configured'
        with self.lock:
            if time.monotonic() - self._model_checked > 60:
                try:
                    with urllib.request.urlopen(url + '/api/tags', timeout=2) as response:
                        names = {m['name'] for m in json.load(response)['models']}
                    self._model_status = 'available: ' + ', '.join(models) if set(models) <= names else 'model missing'
                except (OSError, ValueError, KeyError):
                    self._model_status = 'unavailable'
                self._model_checked = time.monotonic()
            return self._model_status

    def preview_token(self, cycle, source, category, facts, evidence):
        payload = json.dumps([cycle, source, category, facts, evidence],
                             sort_keys=True, separators=(',', ':')).encode()
        return hmac.new(self.preview_key, payload, hashlib.sha256).hexdigest()

    def server_close(self):
        with self.lock:
            self.hardware_cancel_requested = True
            task, loop = self.hardware_task, self.hardware_loop
        if task and loop and loop.is_running():
            loop.call_soon_threadsafe(task.cancel)
        if self.hardware_thread and self.hardware_thread is not threading.current_thread():
            self.hardware_thread.join(timeout=20)
            if self.hardware_thread.is_alive():
                raise RuntimeError('hardware worker still active; refusing to release server state')
        super().server_close()
        fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)
        self._lock_file.close()

    def start_physical(self, category, snapshot=None):
        from .hardware import rip_once
        from .hardware import QualificationError

        def run():
            async def execute():
                loop = asyncio.get_running_loop()
                task = asyncio.create_task(rip_once(store, self.state_root,
                    category=category, drive=self.hardware_drive, generic=self.hardware_generic,
                    makemkv=self.hardware_makemkv,
                    makemkv_settings=self.hardware_makemkv_settings, snapshot=snapshot,
                    ollama=os.environ.get('UARM_OLLAMA_URL'),
                    models=(os.environ.get('UARM_VISION_MODEL_1'),
                            os.environ.get('UARM_VISION_MODEL_2'))))
                with self.lock:
                    self.hardware_task, self.hardware_loop = task, loop
                    if self.hardware_cancel_requested:
                        task.cancel()
                await task

            store = None
            try:
                store = Store(self.state_root / 'uarm.db')
                asyncio.run(execute())
            except BaseException as exc:
                # Do not print device paths or upstream tool transcripts to logs.
                with self.lock:
                    self.hardware_error = ('cancelled' if isinstance(exc, asyncio.CancelledError)
                                           else str(exc)[:250] if isinstance(exc, QualificationError)
                                           else type(exc).__name__)
            finally:
                if store is not None:
                    store.close()
                with self.lock:
                    self.hardware_task = self.hardware_loop = None
                    self.hardware_cancel_requested = False
                    self.active.discard('physical')
        self.hardware_thread = threading.Thread(target=run, name='uarm-physical', daemon=False)
        self.hardware_thread.start()


class Handler(BaseHTTPRequestHandler):
    def _authorized(self):
        expected = f'{self.server.server_address[0]}:{self.server.server_port}'
        if self.headers.get('Host') != expected:
            self._send({'error': 'invalid host'}, 403)
            return False
        if self.server.password is None:
            return True
        header = self.headers.get('Authorization', '')
        try:
            scheme, encoded = header.split(' ', 1)
            user, password = base64.b64decode(encoded, validate=True).decode().split(':', 1)
        except (ValueError, UnicodeError, binascii.Error):
            user, password, scheme = '', '', ''
        if scheme == 'Basic' and user == 'uarm' and secrets.compare_digest(password, self.server.password):
            return True
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="UARM LAN"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()
        return False

    def _store(self):
        return Store(self.server.state_root / 'uarm.db')

    def _send(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'")
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._authorized():
            return
        route = urlsplit(self.path)
        if route.path == '/':
            data = (Path(__file__).parent / 'static' / 'index.html').read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'")
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path in ('/app.js', '/style.css'):
            data = (Path(__file__).parent / 'static' / route.path[1:]).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/css; charset=utf-8' if route.path == '/style.css'
                             else 'text/javascript; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path.startswith('/api/snapshots/'):
            import re
            name = route.path.removeprefix('/api/snapshots/')
            if not re.fullmatch(r'disc-[0-9a-f]{32}\.jpg', name):
                self._send({'error': 'invalid snapshot'}, 400)
                return
            from .hardware import checked_snapshot, QualificationError
            try:
                path = checked_snapshot(self.server.state_root, name)
            except (ValueError, OSError, QualificationError):
                self._send({'error': 'snapshot unavailable'}, 404)
                return
            data = path.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path == '/api/status':
            with self._store() as store:
                rows = [dict(r) for r in store.db.execute(
                    "SELECT id,category,state,created_at FROM cycles ORDER BY created_at DESC,id DESC LIMIT 5")]
            armed = self.server.hardware_enabled and bool(self.server.hardware_drive and self.server.hardware_generic)
            self._send({'mode': 'hardware armed; not qualified' if armed else 'software-only',
                        'hardware_armed': armed,
                        'drive': self.server.hardware_drive if armed else 'DISABLED',
                        'camera': self.server.hardware_camera if armed and self.server.hardware_camera else 'DISABLED',
                        'makemkv': 'configured; unqualified' if armed else 'not connected',
                        'audio': 'configured; unqualified' if armed else 'not connected',
                        'vision': self.server.model_status(), 'engram': 'not configured',
                        'recent': rows, 'simulations_active': int('running' in self.server.active),
                        'physical_active': 'physical' in self.server.active,
                        'physical_error': self.server.hardware_error})
            return
        if route.path == '/api/history':
            args = parse_qs(route.query)
            try:
                limit = min(max(int(args.get('limit', ['20'])[0]), 1), 50)
                offset = min(max(int(args.get('offset', ['0'])[0]), 0), 100000)
            except ValueError:
                self._send({'error': 'invalid pagination'}, 400)
                return
            with self._store() as store:
                rows = [dict(r) for r in store.db.execute(
                    'SELECT id,category,state,created_at FROM cycles ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?',
                    (limit, offset))]
            self._send({'items': rows, 'limit': limit, 'offset': offset})
            return
        if route.path.startswith('/api/cycles/'):
            cycle = route.path.removeprefix('/api/cycles/')
            if len(cycle) != 32 or any(c not in '0123456789abcdef' for c in cycle):
                self._send({'error': 'invalid cycle'}, 400)
                return
            with self._store() as store:
                row = store.cycle(cycle)
                if row:
                    row['evidence'] = json.loads(row['evidence'])
                    row['sources'] = store.sources(cycle)
                    row['decisions'] = [dict(r) for r in store.db.execute(
                        'SELECT source_id,decision,reason FROM source_decisions WHERE cycle_id=? ORDER BY source_id', (cycle,))]
                    for source in row['sources']:
                        source['evidence'] = json.loads(source['evidence'])
            self._send(row if row else {'error': 'not found'}, 200 if row else 404)
            return
        self._send({'error': 'not found'}, 404)

    def do_POST(self):
        if not self._authorized():
            return
        # A browser on another origin cannot command this server.
        origin = self.headers.get('Origin')
        expected = f'http://{self.server.server_address[0]}:{self.server.server_port}'
        if origin and origin != expected:
            self._send({'error': 'foreign origin'}, 403)
            return
        if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            self._send({'error': 'JSON required'}, 415)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 <= length <= 16384:
                raise ValueError('request too large')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError('object required')
        except (ValueError, json.JSONDecodeError) as exc:
            self._send({'error': str(exc)}, 400)
            return
        if self.path == '/api/simulate':
            if body.get('category') not in ('movie', 'tv', 'music', 'audiobook'):
                self._send({'error': 'invalid category'}, 400)
                return
            with self.server.lock:
                if self.server.active:
                    self._send({'error': 'simulation already active'}, 409)
                    return
                self.server.active.add('running')
            def run():
                store = self._store()
                try:
                    category = body['category']
                    if category == 'tv':
                        titles = [Title(i, 2400, segments=(i + 1,)) for i in range(4)]
                    elif category == 'movie':
                        titles = [Title(0, 7200)]
                    else:
                        titles = [Title(i, 180) for i in range(1, 4)]
                    async def recognition(_cycle):
                        await asyncio.sleep(1)
                        return {}  # Intentional detention: no invented visual evidence.
                    asyncio.run(run_simulated(store, self.server.state_root, titles,
                                               category, recognition, SimulatedExtractor(2)))
                finally:
                    store.close()
                    with self.server.lock:
                        self.server.active.clear()
            threading.Thread(target=run, daemon=True).start()
            self._send({'started': True, 'simulation_only': True}, 202)
            return
        if self.path == '/api/physical/start':
            if not self.server.hardware_enabled or not self.server.hardware_drive or not self.server.hardware_generic:
                self._send({'error': 'hardware disabled by configuration'}, 403)
                return
            if body.get('category') not in ('movie', 'tv', 'music', 'audiobook') or not set(body) <= {'category', 'snapshot'}:
                self._send({'error': 'invalid category'}, 400)
                return
            snapshot = body.get('snapshot')
            if snapshot is not None and not isinstance(snapshot, str):
                self._send({'error': 'invalid snapshot'}, 400)
                return
            with self.server.lock:
                if self.server.active:
                    self._send({'error': 'another job is active'}, 409)
                    return
                if snapshot is not None and snapshot not in self.server.captured_snapshots:
                    self._send({'error': 'capture a fresh photo on this server first'}, 400)
                    return
                if snapshot is not None:
                    self.server.captured_snapshots.remove(snapshot)
                self.server.hardware_error = None
                self.server.hardware_cancel_requested = False
                self.server.active.add('physical')
            self.server.start_physical(body['category'], snapshot)
            self._send({'started': True, 'physical': True}, 202)
            return
        if self.path == '/api/physical/photo':
            if not self.server.hardware_enabled or not self.server.hardware_camera or body:
                self._send({'error': 'camera capture unavailable'}, 403)
                return
            with self.server.lock:
                if self.server.active:
                    self._send({'error': 'another job is active'}, 409)
                    return
                self.server.active.add('capture')
            try:
                from .hardware import capture_snapshot
                snapshot = asyncio.run(capture_snapshot(self.server.state_root, self.server.hardware_camera))
                with self.server.lock:
                    self.server.captured_snapshots.add(snapshot.name)
                self._send({'snapshot': snapshot.name, 'url': '/api/snapshots/' + snapshot.name})
            except (OSError, ValueError, PermissionError):
                self._send({'error': 'camera capture unavailable or unqualified'}, 409)
            finally:
                with self.server.lock:
                    self.server.active.discard('capture')
            return
        if self.path == '/api/physical/cancel':
            with self.server.lock:
                if 'physical' not in self.server.active:
                    self._send({'error': 'no physical job active'}, 409)
                    return
                self.server.hardware_cancel_requested = True
                task, loop = self.server.hardware_task, self.server.hardware_loop
            if task and loop and loop.is_running():
                loop.call_soon_threadsafe(task.cancel)
            self._send({'cancellation_requested': True}, 202)
            return
        if self.path == '/api/preview' or self.path == '/api/release':
            try:
                cycle, source, facts = body['cycle'], body['source_id'], body['facts']
                if not isinstance(cycle, str) or len(cycle) != 32 or type(source) is not int or not isinstance(facts, dict):
                    raise ValueError('invalid cycle/source/facts')
                with self._store() as store:
                    row = store.cycle(cycle)
                    if row is None:
                        raise ValueError('cycle not found')
                    category = body.get('category', row['category'])
                    name = str(destination(category, facts, source))
                    current = store.source(cycle, source)
                    if current is None or current['state'] != 'complete':
                        raise ValueError('source is not technically complete')
                    if row['state'] not in ('review', 'done'):
                        raise ValueError('cycle is not ready for review')
                    token = self.server.preview_token(cycle, source, category, facts,
                                                      [current['path'], current['state'], current['evidence']])
                    if self.path == '/api/release':
                        if not isinstance(body.get('preview_token'), str) or not hmac.compare_digest(
                                body['preview_token'], token):
                            raise ValueError('preview current filename before deliberate release')
                        simulation = bool(json.loads(row['evidence']).get('simulated'))
                        target = release(store, cycle, source,
                                         self.server.state_root / ('released-simulated' if simulation else 'released'),
                                         category, facts, simulation=simulation)
                        store.record(cycle, 'manual_release_' + str(source),
                                      {'category': category, 'facts': facts, 'path': str(target)})
                        name = str(target)
                self._send({'filename': name, 'preview_token': token if self.path == '/api/preview' else None,
                            'simulation_only': bool(json.loads(row['evidence']).get('simulated'))})
            except (KeyError, ValueError, OSError) as exc:
                self._send({'error': str(exc)}, 400)
            return
        self._send({'error': 'not found'}, 404)

    def log_message(self, fmt, *args):
        pass  # Do not log request bodies, credentials, or paths.


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', default='state')
    parser.add_argument('--port', type=int, default=18736)
    parser.add_argument('--host', default='127.0.0.1')
    args = parser.parse_args()
    with App((args.host, args.port), args.state) as server:
        def stop(_signal, _frame):
            # shutdown() must run off the serve_forever() thread.
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        print(f'UARM software-only UI http://{args.host}:{server.server_port}', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
