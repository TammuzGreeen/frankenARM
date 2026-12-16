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
import socket
import sqlite3
import re
import stat
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .scan import Title
from .config import load
from .findings import correct, summary
from .masterlists import load as load_references
from .runtime import durable_json, runtime_dir
from .store import Store
from .version import consistent, software
from .library_names import established
from .workflow import SimulatedExtractor, destination, release, run_simulated


def capture_host_frame(path):
    """The Web process receives bytes only; only the host opens the camera."""
    from .camera_client import capture_host_frame as receive
    return receive(path)


class App(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, state, config=None):
        if address[0] == '0.0.0.0':
            raise ValueError('bind an explicit interface instead of every interface')
        self.state_root = Path(state).resolve()
        self.config = config or load(path=self.state_root / '.no-env-for-tests',
                                     environ={**os.environ, 'UARM_STATE': str(self.state_root)})
        self.state_root.mkdir(parents=True, exist_ok=True)
        self._lock_file = (self.state_root / '.uarm-web.lock').open('a+')
        try:
            fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._lock_file.close()
            raise RuntimeError('another UARM server owns this state')
        try:
            self._reconcile_orphans()
        except BaseException:
            self._lock_file.close()
            raise
        self.active = set()
        self.lock = threading.Lock()
        self.hardware_enabled = self.config.hardware_enabled
        self.hardware_drive = self.config.drive
        self.hardware_generic = self.config.generic
        self.hardware_makemkv = self.config.makemkv_path
        self.hardware_makemkv_settings = self.config.makemkv_settings
        self.hardware_camera = self.config.camera
        self.captured_snapshots = set()
        self.hardware_task = None
        self.hardware_loop = None
        self.hardware_thread = None
        self.hardware_cancel_requested = False
        self.hardware_error = None
        self.software = software()
        self._model_checked = 0
        self._model_status = 'not configured'
        self.password = None
        self.preview_key = secrets.token_bytes(32)
        if address[0] != '127.0.0.1':
            password_file = self.config.path('web_password_file') or self.state_root / '.web-password'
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

    def _reconcile_orphans(self):
        """Mark jobs orphaned by a restart, never one the hardware owner is running.

        The lease is requested only when there is something to reconcile, so a
        Web start cannot take it away from a supervisor about to begin a cycle.
        While another process holds it, reconciliation is left to that owner,
        which reconciles its drive before each cycle.
        """
        with Store(self.state_root / 'uarm.db') as store:
            if not store.has_unfinished():
                return
            descriptor = os.open(self.state_root / '.hardware.lock',
                                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return
                store.reconcile()
            finally:
                os.close(descriptor)

    def model_status(self):
        if self.config.engine_1_provider != 'ollama':
            return ('configured (CLI sign-in/model access checked on request): '
                    f'{self.config.engine_1_provider}:{self.config.engine_1_model}')
        url = self.config.ollama_url.rstrip('/')
        models = (self.config.vision_model_1,)
        if self.config.engine_1_pipeline in ('workflow-e', 'glm-ocr-multimodal') and self.config.ocr_enrichment:
            models += (self.config.ocr_model,)
        if not url or not all(models):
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

    def deployment(self, monitor_status):
        """Commit of each service; the supervisor's is from its last status report."""
        from .camera_client import focus_request
        try:
            camera = focus_request(self.state_root / 'camera-preview.sock', 'version')
        except (OSError, ValueError, KeyError, TypeError):
            camera = None
        supervisor = monitor_status.get('software')
        return {'web': self.software, 'supervisor': supervisor, 'camera': camera,
                'consistent': consistent(self.software, supervisor, camera),
                'recognition_profile': monitor_status.get('recognition_profile'),
                'engram_enabled': monitor_status.get('engram_enabled'),
                'engram_verify': monitor_status.get('engram_verify')}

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
                    ollama=self.config.ollama_url,
                    models=(self.config.vision_model_1,),
                    config=self.config))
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


def engram_summary(monitor_status, web_enabled):
    """The supervisor owns Engram use; Web configuration is only a fallback."""
    enabled = monitor_status.get('engram_enabled')
    if enabled is False:
        return 'disabled on host supervisor'
    if enabled is True or web_enabled:
        return 'configured; live availability unmeasured by Web'
    return 'disabled in Web configuration'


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
        if scheme == 'Basic' and user == self.server.config.web_auth_user and secrets.compare_digest(password, self.server.password):
            return True
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="UARM LAN"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()
        return False

    def _masterlists(self):
        """Configured reference folder, which must stay inside UARM state."""
        state = self.server.state_root
        folder = self.server.config.path('masterlist_dir') or state / 'masterlists'
        if folder.is_symlink() or not folder.resolve().is_relative_to(state):
            self._send({'error': 'unsafe masterlist directory'}, 403)
            return None
        return folder

    def _history(self, store, limit, offset):
        # Sort only the narrow key columns: sorting whole rows (evidence can be
        # megabytes) spills to a temp file, which fails on the read-only container.
        ids = [r[0] for r in store.db.execute(
            'SELECT id FROM cycles ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?', (limit, offset))]
        rows = []
        for cycle in ids:
            row = store.db.execute('SELECT * FROM cycles WHERE id=?', (cycle,)).fetchone()
            if row is not None:
                rows.append(summary(store, dict(row), self.server.state_root))
        return rows

    def _store(self):
        return Store(self.server.state_root / 'uarm.db')

    def _engram_verify_available(self):
        """Only the host supervisor runs Engram verification; it reports whether it can."""
        monitor = runtime_dir(self.server.state_root) / 'monitor-status.json'
        try:
            status = json.loads(monitor.read_text()) if monitor.is_file() and not monitor.is_symlink() else {}
        except (OSError, ValueError):
            return False
        return status.get('engram_verify') is True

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

    def _serve_ui(self, path):
        """Built v0.4 UI (uarm/static/ui); the legacy console at / stays untouched."""
        root = (Path(__file__).parent / 'static' / 'ui').resolve()
        rel = path.removeprefix('/ui').lstrip('/')
        static = rel.startswith('assets/') or rel in (
            'manifest.webmanifest', 'icon.svg', 'icon-192.png', 'icon-512.png',
            'icon-maskable-512.png', 'sw.js')
        target = (root / rel).resolve() if static else root / 'index.html'
        if root not in target.parents or not target.is_file():
            self._send({'error': 'ui not built'}, 404)
            return
        data = target.read_bytes()
        kind = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
                '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml',
                '.webmanifest': 'application/manifest+json', '.woff2': 'font/woff2',
                '.png': 'image/png'}.get(
                    target.suffix, 'application/octet-stream')
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store' if not static or not rel.startswith('assets/')
                         else 'public, max-age=31536000, immutable')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:")
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._authorized():
            return
        route = urlsplit(self.path)
        if route.path == '/api/dataset/save-status':
            from .disc_dataset import Dataset, ID
            try:
                draft_id = parse_qs(route.query).get('draft_id', [''])[0]
                if not ID.fullmatch(draft_id):
                    raise ValueError('invalid draft ID')
                dataset = Dataset(self.server.state_root)
                rows = [r for r in dataset._manifest()['images']
                        if r.get('physical_disc_id') == draft_id]
                self._send({'state': 'saved' if rows else
                            'draft' if (dataset.drafts / (draft_id + '.json')).is_file() else 'unknown',
                            'physical_disc_id': draft_id, 'images': len(rows)})
            except (ValueError, OSError, KeyError, TypeError):
                self._send({'error': 'dataset save status unavailable'}, 409)
            return
        if route.path == '/api/camera/settings':
            from .camera_client import focus_request
            try:
                self._send(focus_request(self.server.state_root / 'camera-preview.sock'))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._send({'error': str(exc)[:150]}, 503)
            return
        if route.path.startswith('/api/dataset/draft/'):
            from .disc_dataset import Dataset
            suffix = route.path.removeprefix('/api/dataset/draft/').split('/')
            try:
                if len(suffix) not in (1, 2):
                    raise ValueError('invalid draft path')
                dataset = Dataset(self.server.state_root)
                draft = dataset.get(suffix[0])
                if len(suffix) == 1:
                    self._send(draft)
                    return
                if (not re.fullmatch(r'[0-9a-f]{32}(?:-(?:inspection|crop))?\.jpg', suffix[1]) or
                        not any(suffix[1] in (r['image_id'] + '.jpg',
                             r['image_id'] + '-inspection.jpg',r['image_id'] + '-crop.jpg') for r in draft['images'])):
                    raise ValueError('image not in draft')
                image = dataset.drafts / suffix[0] / suffix[1]
                inspection = suffix[1].endswith('-inspection.jpg')
                row = next(r for r in draft['images'] if suffix[1] in
                           (r['image_id'] + '.jpg', r['image_id'] + '-inspection.jpg',r['image_id'] + '-crop.jpg'))
                if suffix[1].endswith('-crop.jpg'):
                    if 'crop' not in row:
                        raise ValueError('crop unavailable for legacy draft')
                    row = row['crop']
                elif inspection and 'inspection' not in row:
                    raise ValueError('inspection image unavailable for legacy draft')
                elif inspection:
                    row = row['inspection']
                dataset._verify(image, row)
                data = image.read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', 'image/jpeg')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ValueError, OSError, KeyError, TypeError):
                self._send({'error': 'draft image unavailable'}, 404)
            return
        if route.path == '/api/dataset/status':
            from .disc_dataset import Dataset
            try:
                dataset = Dataset(self.server.state_root)
                doc = dataset._manifest()
                self._send({'image_count': len(doc['images']),
                    'disc_count': len({r['physical_disc_id'] for r in doc['images']}),
                    'capture_available': (self.server.state_root / 'camera-preview.sock').is_socket(),
                    'manifest': 'benchmark-v3-webcam/manifest.json'})
            except (ValueError, OSError, KeyError):
                self._send({'error': 'dataset unavailable'}, 409)
            return
        if route.path == '/api/camera/live':
            if 'physical' in self.server.active:
                self._send({'error': 'camera preview paused during hardware work'}, 409)
                return
            path = self.server.state_root / 'camera-preview.sock'
            started = False
            try:
                if path.is_symlink() or not path.is_socket():
                    raise OSError('host preview unavailable')
                with socket.socket(socket.AF_UNIX) as preview:
                    preview.settimeout(6)
                    preview.connect(str(path))
                    preview.sendall(b'PREVIEW\n')
                    if preview.recv(6) != b'READY\n':
                        raise OSError('host preview busy')
                    self.send_response(200)
                    self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.end_headers()
                    started = True
                    until = time.monotonic() + 22
                    while time.monotonic() < until and 'physical' not in self.server.active:
                        frame = preview.recv(65536)
                        if not frame:
                            break
                        self.wfile.write(frame)
            except (OSError, ValueError, BrokenPipeError):
                if not started:
                    try:
                        self._send({'error': 'host preview unavailable'}, 503)
                    except OSError:
                        pass
            return
        if route.path == '/api/rerip':
            from .rerip import summary
            try:
                with self._store() as store:
                    self._send({'armed': summary(self.server.state_root, store)})
            except (OSError, ValueError, sqlite3.Error):
                self._send({'error': 're-rip request unavailable'}, 409)
            return
        if route.path.startswith('/api/drive/eject/'):
            from .eject import status as eject_status
            identifier = route.path.removeprefix('/api/drive/eject/')
            try:
                if not re.fullmatch(r'[0-9a-f]{32}', identifier):
                    raise KeyError(identifier)
                self._send(eject_status(self.server.state_root, identifier))
            except (KeyError, OSError, ValueError):
                self._send({'error': 'eject request unavailable'}, 404)
            return
        if route.path == '/api/ui/overview':
            from .ui_api import overview
            with self._store() as store:
                chosen = parse_qs(route.query).get('cycle', [None])[0]
                if chosen is not None and not re.fullmatch(r'[0-9a-f]{32}', chosen):
                    self._send({'error': 'invalid cycle'}, 400)
                    return
                from .rerip import summary
                try:
                    pending = summary(self.server.state_root, store)
                except (OSError, ValueError, sqlite3.Error):
                    pending = None
                self._send({**overview(store, chosen), 'rerip': pending})
            return
        if route.path == '/ui' or route.path.startswith('/ui/'):
            self._serve_ui(route.path)
            return
        if route.path == '/':
            data = (Path(__file__).parent / 'static' / 'index.html').read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'")
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path in ('/app.js', '/style.css', '/editor.css'):
            data = (Path(__file__).parent / 'static' / route.path[1:]).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/css; charset=utf-8' if route.path.endswith('.css')
                             else 'text/javascript; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path.startswith('/api/snapshots/'):
            name = route.path.removeprefix('/api/snapshots/')
            if not re.fullmatch(r'disc-[0-9a-f]{32}\.jpg', name):
                self._send({'error': 'invalid snapshot'}, 400)
                return
            from .hardware import retained_snapshot, QualificationError
            try:
                path = retained_snapshot(self.server.state_root, name)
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
            runtime = runtime_dir(self.server.state_root)
            monitor = runtime / 'monitor-status.json'
            try:
                monitor_status = json.loads(monitor.read_text()) if monitor.is_file() and not monitor.is_symlink() else {}
            except (OSError, ValueError):
                monitor_status = {'state': 'unreadable monitor status'}
            try:
                path = runtime / 'last-disc.json'
                last_disc = (json.loads(path.read_text())
                             if path.is_file() and not path.is_symlink() else None)
            except (OSError, ValueError):
                last_disc = {'outcome': 'unreadable', 'reason': 'last disc record is unreadable'}
            tray_status = {}
            path = runtime / 'tray-last-action.json'
            try:
                if path.is_file() and not path.is_symlink():
                    tray_status = json.loads(path.read_text())
            except (OSError, ValueError):
                tray_status = {'state': 'unreadable'}
            host_state = monitor_status.get('state', 'not running')
            last_run = monitor_status.get('run_id', '')
            photo = None
            if isinstance(last_run, str) and re.fullmatch('[0-9a-f]{32}', last_run):
                insertion = runtime / 'insertions' / (last_run + '.json')
                try:
                    if insertion.is_file() and not insertion.is_symlink():
                        photo = json.loads(insertion.read_text()).get('photo')
                except (OSError, ValueError):
                    photo = None
            waiting = host_state == 'waiting_for_optical_drive'
            heartbeat = monitor_status.get('heartbeat_at', monitor_status.get('at'))
            heartbeat_current = (type(heartbeat) in (int, float) and
                                 0 <= time.time() - heartbeat <= 30)
            observed = monitor_status.get('at')
            drive_ready = (host_state == 'ready_for_disc' and heartbeat_current and
                           not monitor_status.get('activity') and type(observed) in (int, float) and
                           0 <= time.time() - observed <= 30)
            host = {'state': host_state, 'last_reported_at': heartbeat,
                    'last_state_observed_at': observed, 'heartbeat_current': heartbeat_current,
                    'drive_ready': drive_ready, 'activity': monitor_status.get('activity'),
                    'rip_phase': monitor_status.get('rip_phase'),
                    'drive': None if waiting else monitor_status.get('drive'),
                    'generic': None if waiting else monitor_status.get('generic'),
                    'camera': monitor_status.get('camera'),
                    'tray_observed': monitor_status.get('tray_observed'),
                    'publication_root': monitor_status.get('publication_root'),
                    'detention_root': monitor_status.get('detention_root'),
                    'free_bytes': monitor_status.get('free_bytes'),
                    'drive_availability': 'not independently measured by Web',
                    'camera_status': ('photo retained for reported run' if photo or monitor_status.get('photo') else
                                      'no current capture reported; availability unmeasured'),
                    'makemkv': 'host-run evidence only; Web cannot test MakeMKV',
                    'engram': engram_summary(monitor_status, self.server.config.engram_enabled)}
            blockers = []
            if monitor_status.get('mode') != 'production':
                blockers.append('host hardware supervisor is not configured for production')
            if host_state == 'blocked':
                if isinstance(monitor_status.get('error'), str):
                    blockers.append(monitor_status['error'][:180])
                if isinstance(monitor_status.get('recovery'), list):
                    blockers.extend(message[:180] for message in monitor_status['recovery'][:12]
                                    if isinstance(message, str))
            if host_state == 'storage_unavailable':
                blockers.append(str(monitor_status.get('error', 'Storage unavailable'))[:180])
                if isinstance(monitor_status.get('recovery'), list):
                    blockers.extend(message[:180] for message in monitor_status['recovery'][:12]
                                    if isinstance(message, str))
            if waiting:
                blockers.append('Waiting for optical drive')
                if isinstance(monitor_status.get('recovery'), list):
                    blockers.extend(message[:180] for message in monitor_status['recovery'][:12]
                                    if isinstance(message, str))
            if not heartbeat_current:
                blockers.append('host hardware supervisor is not reporting a current heartbeat')
            with self._store() as store:
                rows = self._history(store, 5, 0)
            armed = self.server.hardware_enabled and bool(self.server.hardware_drive and self.server.hardware_generic)
            socket_path = self.server.state_root / 'camera-preview.sock'
            self._send({'deployment': self.server.deployment(monitor_status),
                        'mode': 'Web device access isolated; host ' + str(monitor_status.get('mode', 'not running')),
                        'production_blockers': blockers,
                        'hardware_armed': armed,
                        'host_supervisor': host,
                        'drive': host['drive'] or 'no approved host drive reported',
                        'camera': host['camera_status'] if host['camera'] else 'no approved host camera reported',
                        'makemkv': host['makemkv'],
                        'audio': 'host audio extraction not measured by Web',
                        'vision': self.server.model_status(),
                        'engram': host['engram'],
                        'monitor': host_state,
                        'monitor_error': monitor_status.get('error', ''),
                        'calibration': monitor_status.get('calibration', ''),
                        'operator_action': monitor_status.get('operator_action', ''),
                        'camera_stream_available': (not socket_path.is_symlink() and socket_path.is_socket()),
                        'tray': tray_status,
                        'last_disc': last_disc,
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
                rows = self._history(store, limit, offset)
            self._send({'items': rows, 'limit': limit, 'offset': offset})
            return
        if route.path.startswith('/api/manual/requests/'):
            identifier = route.path.removeprefix('/api/manual/requests/')
            if not re.fullmatch(r'[0-9a-f]{32}', identifier):
                self._send({'error':'invalid request'}, 400)
                return
            path = self.server.state_root / 'manual-requests' / (identifier + '.json')
            if not path.is_file() or path.is_symlink():
                self._send({'error':'request unavailable'}, 404)
                return
            try:
                self._send(json.loads(path.read_text()))
            except (ValueError, OSError):
                self._send({'error':'request unreadable'}, 500)
            return
        if route.path == '/api/disc-mapping':
            from .disc_mapping import propose
            args = parse_qs(route.query)
            cycle = args.get('cycle', [''])[0]
            typed = {}
            try:
                for key in ('season', 'disc'):
                    if args.get(key, [''])[0]:
                        typed[key] = int(args[key][0])
                if args.get('series', [''])[0]:
                    typed['series'] = args['series'][0][:200]
            except ValueError:
                self._send({'error': 'season and disc must be numbers'}, 400)
                return
            folder = self._masterlists()
            if folder is None:
                return
            try:
                with self._store() as store:
                    row = store.cycle(cycle) if re.fullmatch(r'[0-9a-f]{32}', cycle) else None
                    if row is None:
                        self._send({'error': 'cycle not found'}, 404)
                        return
                    from .engram_verify import annotate
                    evidence = json.loads(row['evidence'])
                    references = load_references(folder)
                    proposal = annotate(propose(evidence, references, typed), evidence, references)
                    proposal['engram_verify_available'] = self._engram_verify_available()
                    self._send(proposal)
            except (OSError, ValueError, sqlite3.Error):
                self._send({'error': 'disc mapping unavailable'}, 409)
            return
        if route.path == '/api/masterlists':
            folder = self._masterlists()
            if folder is None:
                return
            try:
                self._send({'items': load_references(folder)})
            except (OSError, ValueError):
                self._send({'error': 'masterlists unavailable'}, 409)
            return
        if route.path == '/api/masterlists/export':
            from .masterlist_export import individual, bundle
            folder = self._masterlists()
            if folder is None:
                return
            args = parse_qs(route.query)
            try:
                if 'id' in args and len(args['id']) == 1:
                    fmt = args.get('format', ['json'])[0]
                    data = individual(folder, args['id'][0], fmt)
                    kind, name = ('application/json', 'masterlist.json') if fmt == 'json' else (
                        'application/yaml', 'masterlist.yaml')
                elif not args:
                    data, kind, name = bundle(folder), 'application/zip', 'uarm-masterlists.zip'
                else:
                    raise ValueError('invalid export selection')
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Disposition', 'attachment; filename="' + name + '"')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ValueError, OSError, KeyError):
                self._send({'error': 'masterlist export unavailable'}, 400)
            return
        if route.path.startswith('/api/masterlists/discdb-export/'):
            export_id = route.path.removeprefix('/api/masterlists/discdb-export/')
            if not re.fullmatch(r'[0-9a-f]{32}', export_id):
                self._send({'error': 'invalid export ID'}, 400)
                return
            root = runtime_dir(self.server.state_root) / 'exports'
            output = root / (export_id + '.json')
            if root.is_symlink() or output.is_symlink() or not output.is_file():
                self._send({'error': 'export unavailable'}, 404)
                return
            try:
                self._send(json.loads(output.read_text()))
            except (OSError, ValueError):
                self._send({'error': 'export unreadable'}, 500)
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
        if self.path == '/api/camera/settings':
            from .camera_client import focus_request
            try:
                with self.server.lock:
                    if self.server.active:
                        raise ValueError('camera capture or physical job active')
                    action = body.get('action')
                    if action == 'save':
                        if set(body) != {'action', 'mode', 'manual_position'}:
                            raise ValueError('invalid camera settings')
                        row = {'mode': body['mode'], 'manual_position': body['manual_position']}
                    elif action in ('restore', 'reset') and set(body) == {'action'}:
                        row = None
                    else:
                        raise ValueError('invalid camera action')
                    self._send(focus_request(self.server.state_root / 'camera-preview.sock', action, row))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._send({'error': str(exc)[:150]}, 409)
            return
        if self.path.startswith('/api/dataset/'):
            from .disc_dataset import Dataset
            try:
                dataset = Dataset(self.server.state_root)
                if self.path == '/api/dataset/new':
                    if body:
                        raise ValueError('new draft takes no fields')
                    with self.server.lock:
                        result = dataset.new()
                elif self.path == '/api/dataset/capture':
                    if set(body) != {'draft_id'}:
                        raise ValueError('draft ID required')
                    diagnostic = runtime_dir(self.server.state_root) / 'diagnostic-mode.json'
                    if (diagnostic.is_symlink() or not diagnostic.is_file() or
                            json.loads(diagnostic.read_text()).get('enabled') is not True):
                        raise ValueError('enter diagnostic photography before capturing')
                    with self.server.lock:
                        if self.server.active:
                            raise ValueError('another camera or physical job active')
                        dataset.get(body['draft_id'])
                        self.server.active.add('dataset_capture')
                    try:
                        data, camera, inspection, crop = capture_host_frame(self.server.state_root / 'camera-preview.sock')
                        with self.server.lock:
                            result = dataset.add(body['draft_id'], data, camera, inspection, crop)
                    finally:
                        with self.server.lock:
                            self.server.active.discard('dataset_capture')
                elif self.path == '/api/dataset/delete':
                    if set(body) != {'draft_id', 'image_id'}:
                        raise ValueError('draft and image ID required')
                    with self.server.lock:
                        result = dataset.remove(body['draft_id'], body['image_id'])
                elif self.path == '/api/dataset/save':
                    if not {'draft_id', 'fields', 'disc_format', 'printed_identifier', 'notes'} <= set(body) or \
                            set(body) - {'draft_id', 'fields', 'disc_format', 'printed_identifier',
                                         'notes', 'media_category', 'media_category_source', 'additional_fields',
                                         'physical_disc_attested'}:
                        raise ValueError('complete disc record required')
                    with self.server.lock:
                        if self.server.active:
                            raise ValueError('camera or physical job active')
                        self.server.active.add('dataset_save')
                    try:
                        result = dataset.save(body['draft_id'], body['fields'],
                            disc_format=body['disc_format'], printed_identifier=body['printed_identifier'],
                            notes=body['notes'], media_category=body.get('media_category'),
                            media_category_source=body.get('media_category_source'),
                            additional_fields=body.get('additional_fields'))
                    finally:
                        with self.server.lock:
                            self.server.active.discard('dataset_save')
                else:
                    self._send({'error': 'not found'}, 404)
                    return
                self._send(result)
            except (ValueError, OSError, KeyError, TypeError, socket.timeout) as exc:
                self._send({'error': str(exc)[:180]}, 409)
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
        if self.path == '/api/diagnostic/mode':
            if set(body) != {'enabled'} or type(body['enabled']) is not bool:
                self._send({'error': 'explicit enabled boolean required'}, 400)
                return
            root = runtime_dir(self.server.state_root)
            marker = root / 'diagnostic-mode.json'
            active = root / 'cycle-active.json'
            with self.server.lock:
                if self.server.active or active.exists() or active.is_symlink() or marker.is_symlink():
                    self._send({'error': 'active hardware work or unsafe mode marker'}, 409)
                    return
                status = root / 'monitor-status.json'
                if (status.is_file() and not status.is_symlink() and
                        json.loads(status.read_text()).get('state') in (
                            'ready_for_disc', 'disc_detected_settling',
                            'disc_photo_captured', 'tray_closing', 'scanning_and_recognizing')):
                    self._send({'error': 'finish the current disc cycle before changing mode'}, 409)
                    return
                durable_json(marker, {'enabled': body['enabled'], 'at': time.time()})
            self._send({'enabled': body['enabled'],
                        'monitor': 'a fresh empty close and open is required after photography'})
            return
        if self.path == '/api/masterlists/import':
            from .masterlists import import_document
            if (set(body) not in ({'document'}, {'text', 'format'}) or
                    ('document' in body and not isinstance(body['document'], dict))):
                self._send({'error': 'JSON/YAML masterlist document required'}, 400)
                return
            folder = self._masterlists()
            if folder is None:
                return
            try:
                if 'text' in body:
                    if not isinstance(body['text'], str) or body['format'] not in ('json', 'yaml'):
                        raise ValueError('invalid text import')
                    if body['format'] == 'yaml':
                        import yaml
                        document = yaml.safe_load(body['text'])
                    else:
                        document = json.loads(body['text'])
                else:
                    document = body['document']
                imported = import_document(document, folder)
                self._send({**imported,
                            'publication_status': 'unverified; no publication authority'}, 201)
            except (ValueError, OSError, TypeError):
                self._send({'error': 'invalid masterlist'}, 400)
            return
        if self.path == '/api/masterlists/discdb-export':
            from .masterlist_export import discdb_handoff
            import uuid
            if set(body) != {'id'} or not isinstance(body['id'], str):
                self._send({'error': 'reference ID or all required'}, 400)
                return
            folder = self._masterlists()
            if folder is None:
                return
            try:
                references = load_references(folder)
                selected = references if body['id'] == 'all' else [r for r in references if r['id'] == body['id']]
                if not selected or (body['id'] != 'all' and len(selected) != 1):
                    raise ValueError('reference unavailable or ambiguous')
                document = discdb_handoff(selected)
                export_id = uuid.uuid4().hex
                export_root = runtime_dir(self.server.state_root) / 'exports'
                if export_root.is_symlink():
                    raise ValueError('unsafe export directory')
                durable_json(export_root / (export_id + '.json'), document)
                self._send({'export_id': export_id, 'records': len(document['records']),
                            'compatible': sum(r['disc_data'] is not None for r in document['records']),
                            'errors': {r['reference_id']: r['errors'] for r in document['records'] if r['errors']},
                            'url': '/api/masterlists/discdb-export/' + export_id}, 201)
            except (ValueError, OSError, TypeError, KeyError):
                self._send({'error': 'DiscDB handoff export blocked'}, 400)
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
        if self.path == '/api/drive/eject':
            from .eject import request as eject_request
            try:
                self._send(eject_request(self.server.state_root,
                    actor=self.server.config.web_auth_user if self.server.password else 'local-operator'), 202)
            except OSError:
                self._send({'error': 'eject request could not be recorded'}, 409)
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
        if self.path in ('/api/manual/preview-corrected', '/api/manual/publish-preview'):
            from .publication_preview import plan
            from .manual import request
            try:
                publishing = self.path == '/api/manual/publish-preview'
                expected = {'cycle', 'preview_token'} if publishing else {'cycle'}
                if set(body) != expected or not isinstance(body['cycle'], str):
                    raise ValueError('cycle and current preview required')
                with self.server.lock, self._store() as store:
                    result, snapshot = plan(store, body['cycle'])
                    token = self.server.preview_token(body['cycle'], 'saved-identities', None, {}, snapshot)
                    if publishing:
                        if not isinstance(body.get('preview_token'), str) or not hmac.compare_digest(
                                body['preview_token'], token):
                            raise ValueError('preview is stale; review corrections and preview again')
                        items = []
                        for item in result['items']:
                            if not item['eligible']:
                                items.append({**item, 'state': 'skipped'})
                                continue
                            sid = item['source_id']
                            intent = next(saved_intent for source, saved_intent in snapshot[2]
                                          if source['source_id'] == sid)
                            saved = json.loads(intent['facts'])
                            try:
                                pending = request(self.server.state_root, store, body['cycle'], sid,
                                    'release_corrected', saved['category'], saved['facts'],
                                    actor=self.server.config.web_auth_user if self.server.password else 'local-operator',
                                    expected_intent=intent)
                                items.append({**item, **pending})
                            except (ValueError, OSError) as exc:
                                items.append({**item, 'state': 'blocked', 'reason': str(exc)[:180]})
                        result = {'cycle': body['cycle'], 'items': items}
                    else:
                        result['preview_token'] = token
                self._send(result, 202 if publishing else 200)
            except (sqlite3.Error, KeyError, OSError, ValueError, TypeError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path == '/api/manual/release-corrected':
            from .manual import release_corrected
            try:
                if set(body) != {'cycle'} or not isinstance(body['cycle'], str):
                    raise ValueError('cycle required; only saved human corrections are used')
                with self.server.lock, self._store() as store:
                    result = release_corrected(self.server.state_root, store, body['cycle'],
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator')
                self._send(result, 202)
            except sqlite3.Error:
                self._send({'error': 'state storage unavailable; check host results before retrying'}, 409)
            except (KeyError, OSError, ValueError, TypeError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path == '/api/manual/publish-all':
            from .manual import publish_all
            try:
                if set(body) != {'cycle', 'category', 'facts'}:
                    raise ValueError('cycle, category and facts required')
                with self._store() as store:
                    row = store.cycle(body['cycle'])
                    if row is None or json.loads(row['evidence']).get('simulated') is not False:
                        raise ValueError('real detained cycle required')
                    result = publish_all(self.server.state_root, store, body['cycle'],
                        body['category'], body['facts'],
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator')
                self._send(result, 202)
            except sqlite3.Error:
                self._send({'error': 'state storage unavailable; check each track before retrying'}, 409)
            except (KeyError, OSError, ValueError, TypeError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path == '/api/findings':
            try:
                if set(body) != {'cycle', 'category', 'facts'}:
                    raise ValueError('cycle, category and facts required')
                with self._store() as store:
                    references = ()
                    row = store.cycle(body['cycle'])
                    if row and 'video_catalogue_search' in json.loads(row['evidence']):
                        folder = self._masterlists()
                        if folder is None:
                            return
                        references = load_references(folder)
                    record = correct(store, body['cycle'], body['category'], body['facts'],
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator',
                        references=references)
                self._send(record)
            except sqlite3.Error:
                self._send({'error': 'state storage unavailable; correction not saved'}, 409)
            except (KeyError, ValueError, TypeError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path in ('/api/rerip/arm', '/api/rerip/disarm'):
            # The host supervisor applies an armed re-rip to the next inserted disc only.
            from .rerip import arm, disarm
            try:
                if self.path == '/api/rerip/disarm':
                    disarm(self.server.state_root)
                    self._send({'armed': None})
                    return
                if set(body) != {'cycle'} or not isinstance(body['cycle'], str) or \
                        not re.fullmatch(r'[0-9a-f]{32}', body['cycle']):
                    raise ValueError('cycle required')
                with self._store() as store:
                    self._send({'armed': arm(self.server.state_root, store, body['cycle'],
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator')}, 202)
            except sqlite3.Error:
                self._send({'error': 'state storage unavailable'}, 409)
            except (OSError, ValueError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path == '/api/engram/verify':
            from .engram_verify import request as engram_request
            try:
                if set(body) != {'cycle'}:
                    raise ValueError('cycle required')
                if not self._engram_verify_available():
                    raise ValueError('Engram verification is not enabled on the host supervisor')
                with self._store() as store:
                    self._send(engram_request(self.server.state_root, store, body['cycle'],
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator'), 202)
            except sqlite3.Error:
                self._send({'error': 'state storage unavailable; verification not queued'}, 409)
            except (OSError, ValueError, TypeError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path == '/api/disc-mapping/confirm':
            from .disc_mapping import confirm
            try:
                if set(body) - {'cycle', 'series', 'season', 'disc', 'assignments', 'override_engram'} or 'cycle' not in body:
                    raise ValueError('cycle, disc and assignments required')
                folder = self._masterlists()
                if folder is None:
                    return
                with self._store() as store:
                    result = confirm(store, body['cycle'],
                        {k: v for k, v in body.items() if k != 'cycle'}, load_references(folder),
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator')
                self._send(result)
            except sqlite3.Error:
                self._send({'error': 'state storage unavailable; confirmation not saved'}, 409)
            except (KeyError, OSError, ValueError, TypeError) as exc:
                self._send({'error': str(exc)[:180]}, 409)
            return
        if self.path == '/api/manual/action':
            from .manual import request
            try:
                if set(body) - {'cycle','source_id','action','category','facts'} or not {
                        'cycle','source_id','action'} <= set(body) or type(body['source_id']) is not int:
                    raise ValueError('cycle, source ID and explicit action required')
                if body['action'] not in ('detain', 'correct', 'publish', 'delete'):
                    raise ValueError('invalid per-file action')
                with self._store() as store:
                    row = store.cycle(body['cycle'])
                    if row is None or json.loads(row['evidence']).get('simulated') is not False:
                        raise ValueError('real detained cycle required')
                    result = request(self.server.state_root, store, body['cycle'],
                        body['source_id'], body['action'], body.get('category'), body.get('facts'),
                        actor=self.server.config.web_auth_user if self.server.password else 'local-operator')
                self._send(result, 202)
            except sqlite3.Error:
                self._send({'error':'state storage unavailable; action not confirmed, edits should be retained'}, 409)
            except (KeyError, OSError, ValueError, TypeError) as exc:
                self._send({'error':str(exc)[:180]}, 409)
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
                    current = store.source(cycle, source)
                    if current is None or current['state'] != 'complete':
                        raise ValueError('source is not technically complete')
                    if row['state'] not in ('review', 'done'):
                        raise ValueError('cycle is not ready for review')
                    evidence = json.loads(row['evidence'])
                    if evidence.get('execution_mode') == 'benchmark' and self.path == '/api/release':
                        raise ValueError('benchmark media cannot be published')
                    simulation = bool(evidence.get('simulated'))
                    target_root = self.server.state_root / ('released-simulated' if simulation else 'released')
                    # The deployed Web container deliberately does not mount
                    # /srv/uarm/detained. If it can see a local fixture, check
                    # bytes now; otherwise the host must recheck on execution.
                    web_can_verify = Path(current['path']).is_file()
                    name = (str(destination(category, facts, source)) if
                            evidence.get('execution_mode') == 'benchmark' else
                            str(release(store, cycle, source, target_root, category, facts,
                                        simulation=simulation, dry_run=True, manual_correction=True))
                            if simulation or web_can_verify else
                            str(destination(category, established(store, category, facts), source)))
                    token = self.server.preview_token(cycle, source, category, facts,
                                                       [current['path'], current['state'], current['evidence']])
                    if self.path == '/api/release':
                        if not isinstance(body.get('preview_token'), str) or not hmac.compare_digest(
                                 body['preview_token'], token):
                            raise ValueError('preview current filename before deliberate release')
                        if simulation:
                            target = release(store, cycle, source,
                                             target_root, category, facts, simulation=True,
                                             manual_correction=True)
                            store.record(cycle, 'manual_release_' + str(source),
                                         {'category': category, 'facts': facts, 'path': str(target)})
                            name = str(target)
                        else:
                            from .manual import request
                            pending = request(self.server.state_root, store, cycle, source,
                                              'correct', category, facts)
                            name = 'queued for host publication: ' + pending['id']
                self._send({'filename': name, 'preview_token': token if self.path == '/api/preview' else None,
                            'host_verification_pending': not simulation and not web_can_verify,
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
    parser.add_argument('--state')
    parser.add_argument('--port', type=int)
    parser.add_argument('--host')
    args = parser.parse_args()
    config = load()
    host, port, state = args.host or config.web_host, args.port or config.web_port, args.state or config.state
    with App((host, port), state, config=config) as server:
        def stop(_signal, _frame):
            # shutdown() must run off the serve_forever() thread.
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        print(f'UARM software-only UI http://{host}:{server.server_port}', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
