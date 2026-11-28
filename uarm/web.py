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
from .store import Store
from .version import consistent, software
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

    def model_status(self):
        url = self.config.ollama_url.rstrip('/')
        models = (self.config.vision_model_1, self.config.vision_model_2)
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
                'engram_enabled': monitor_status.get('engram_enabled')}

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
                    models=(self.config.vision_model_1, self.config.vision_model_2),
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
    def _benchmark_preview(self):
        root = self.server.config.path('benchmark_state_root')
        preview, session = root / 'preview.jpg', root / 'preview-session.json'
        try:
            from .benchmark import BenchmarkMode
            if (not BenchmarkMode(root).enabled() or preview.is_symlink() or
                    session.is_symlink() or not preview.is_file() or not session.is_file()):
                return None
            started = json.loads(session.read_text())['started_at']
            if (type(started) not in (float, int) or
                    not 0 <= time.time() - preview.stat().st_mtime <= 30 or
                    preview.stat().st_mtime < started or
                    not 500 <= preview.stat().st_size <= 8 * 1024 * 1024):
                return None
            return preview
        except (OSError, ValueError, KeyError, TypeError):
            return None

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
            from .benchmark import BenchmarkMode
            try:
                dataset = Dataset(self.server.state_root)
                doc = dataset._manifest()
                self._send({'image_count': len(doc['images']),
                    'disc_count': len({r['physical_disc_id'] for r in doc['images']}),
                    'capture_available': (not BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled() and
                        (self.server.state_root / 'camera-preview.sock').is_socket()),
                    'manifest': 'benchmark-v3-webcam/manifest.json'})
            except (ValueError, OSError, KeyError):
                self._send({'error': 'dataset unavailable'}, 409)
            return
        if route.path == '/api/camera/live':
            from .benchmark import BenchmarkMode
            if (BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled() or
                    'physical' in self.server.active):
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
        if route.path.startswith('/api/benchmark/snapshots/'):
            name = route.path.removeprefix('/api/benchmark/snapshots/')
            if not re.fullmatch(r'disc-[0-9a-f]{32}(?:-full)?\.jpg', name):
                self._send({'error': 'invalid benchmark photo'}, 400)
                return
            try:
                from .hardware import checked_snapshot
                if name.endswith('-full.jpg'):
                    root = self.server.config.path('benchmark_state_root') / 'snapshots'
                    path = root / name
                    if root.is_symlink() or path.is_symlink() or not path.is_file() or not 500 <= path.stat().st_size <= 8 * 1024 * 1024:
                        raise ValueError('full frame unavailable')
                else:
                    path = checked_snapshot(self.server.config.path('benchmark_state_root'), name)
                data = path.read_bytes()
                if not (data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9')):
                    raise ValueError('invalid photo')
            except (OSError, ValueError):
                self._send({'error': 'benchmark photo unavailable'}, 404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path == '/api/benchmark/preview.jpg':
            preview = self._benchmark_preview()
            try:
                if preview is None:
                    raise ValueError('preview unavailable')
                data = preview.read_bytes()
                if not (data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9')):
                    raise ValueError('invalid preview')
            except (OSError, ValueError):
                self._send({'error': 'no recent tray preview'}, 404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route.path == '/api/status':
            from .benchmark import BenchmarkMode, history
            benchmark_state = self.server.config.path('benchmark_state_root')
            mode = BenchmarkMode(benchmark_state)
            benchmark_on = mode.enabled()
            monitor = benchmark_state / 'monitor-status.json'
            try:
                monitor_status = json.loads(monitor.read_text()) if monitor.is_file() and not monitor.is_symlink() else {}
            except (OSError, ValueError):
                monitor_status = {'state': 'unreadable monitor status'}
            tray_status = {}
            for filename, label in (('tray-last-action.json', 'automatic'), ('tray-request.json', 'manual')):
                path = benchmark_state / filename
                try:
                    if path.is_file() and not path.is_symlink():
                        tray_status[label] = json.loads(path.read_text())
                except (OSError, ValueError):
                    tray_status[label] = {'state': 'unreadable'}
            preview_recent = self._benchmark_preview() is not None
            marker = mode.root / 'benchmark-mode.json'
            try:
                approved = json.loads(marker.read_text()) if benchmark_on and marker.is_file() and not marker.is_symlink() else {}
            except (OSError, ValueError):
                approved = {}
            host_state = monitor_status.get('state', 'not running')
            last_run = monitor_status.get('run_id', '')
            if isinstance(last_run, str) and re.fullmatch('[0-9a-f]{32}', last_run):
                insertion = benchmark_state / 'insertions' / (last_run + '.json')
                try:
                    if insertion.is_file() and not insertion.is_symlink():
                        photo = json.loads(insertion.read_text()).get('photo')
                    else:
                        photo = None
                except (OSError, ValueError):
                    photo = None
            else:
                photo = None
            host = {'state': host_state, 'last_reported_at': monitor_status.get('at'),
                     'drive': (None if host_state == 'waiting_for_optical_drive' else
                               monitor_status.get('drive', approved.get('drive'))),
                     'generic': (None if host_state == 'waiting_for_optical_drive' else
                                 monitor_status.get('generic', approved.get('generic'))),
                     'camera': monitor_status.get('camera', approved.get('camera')),
                     'tray_observed': monitor_status.get('tray_observed'),
                     'publication_root': monitor_status.get('publication_root'),
                     'detention_root': monitor_status.get('detention_root'),
                    'drive_availability': 'not independently measured by Web',
                    'camera_status': ('photo retained for reported run' if photo or monitor_status.get('photo') else
                                      'no current capture reported; availability unmeasured'),
                    'makemkv': 'host-run evidence only; Web cannot test MakeMKV',
                     'engram': engram_summary(monitor_status, self.server.config.engram_enabled)}
            config = self.server.config
            blockers = []
            if monitor_status.get('mode') not in ('production', 'benchmark'):
                blockers.append('host hardware supervisor is not configured for production')
            if host_state == 'blocked':
                if isinstance(monitor_status.get('error'), str):
                    blockers.append(monitor_status['error'][:180])
                if isinstance(monitor_status.get('recovery'), list):
                    blockers.extend(message[:180] for message in monitor_status['recovery'][:12]
                                    if isinstance(message, str))
            if host_state == 'waiting_for_optical_drive':
                blockers.append('Waiting for optical drive')
                if isinstance(monitor_status.get('recovery'), list):
                    blockers.extend(message[:180] for message in monitor_status['recovery'][:12]
                                    if isinstance(message, str))
            if host_state not in ('monitoring', 'ready_for_disc', 'calibrating_empty_tray',
                                  'disc_detected_settling', 'scanning_and_recognizing',
                                  'waiting_for_optical_drive') or (
                    not isinstance(monitor_status.get('at'), (int, float)) or
                    time.time() - monitor_status['at'] > 30):
                blockers.append('host hardware supervisor is not reporting a current heartbeat')
            tray_error = monitor_status.get('error', '')
            if host_state == 'completed_or_blocked' and isinstance(last_run, str) and re.fullmatch('[0-9a-f]{32}', last_run):
                report_path = benchmark_state / 'runs' / last_run / 'report.json'
                try:
                    if report_path.is_file() and not report_path.is_symlink():
                        reported = json.loads(report_path.read_text()).get('evidence', {})
                        tray_error = reported.get('tray_open_error') or (
                            'Previous eject command did not verify physical opening; check tray before another disc'
                            if reported.get('tray_open') and not reported['tray_open'].get('physically_confirmed') else tray_error)
                except (OSError, ValueError):
                    pass
            with self._store() as store:
                rows = [dict(r) for r in store.db.execute(
                    "SELECT id,category,state,created_at FROM cycles ORDER BY created_at DESC,id DESC LIMIT 5")]
            armed = self.server.hardware_enabled and bool(self.server.hardware_drive and self.server.hardware_generic)
            self._send({'deployment': self.server.deployment(monitor_status),
                        'mode': 'Web device access isolated; host ' + str(monitor_status.get('mode', 'not running')) +
                          '; host benchmark ' + ('enabled' if benchmark_on else 'disabled'),
                         'production_blockers': blockers,
                         'hardware_armed': armed,
                         'host_supervisor': host,
                         'drive': host['drive'] or 'no approved host drive reported',
                         'camera': host['camera_status'] if host['camera'] else 'no approved host camera reported',
                         'makemkv': host['makemkv'],
                         'audio': 'host audio extraction not measured by Web',
                         'vision': self.server.model_status(),
                         'engram': host['engram'],
                         'benchmark_enabled': benchmark_on,
                         'benchmark_runs': len(history(benchmark_state)),
                         'benchmark_monitor': monitor_status.get('state', 'not running'),
                          'benchmark_error': tray_error,
                          'benchmark_run_id': monitor_status.get('run_id') if
                               monitor_status.get('state') == 'awaiting_operator' else None,
                          'benchmark_empty_tray_session': monitor_status.get('empty_tray_session') if
                               host_state == 'awaiting_empty_tray' else None,
                          'benchmark_live_run_id': monitor_status.get('run_id') if
                              monitor_status.get('state') in ('auto_continuing', 'completed_or_blocked') else None,
                         'benchmark_calibration': monitor_status.get('calibration', ''),
                         'benchmark_operator_action': monitor_status.get('operator_action', ''),
                    'benchmark_preview_available': preview_recent,
                    'camera_stream_available': (not benchmark_on and
                        not (self.server.state_root / 'camera-preview.sock').is_symlink() and
                        (self.server.state_root / 'camera-preview.sock').is_socket()),
                          'benchmark_tray': tray_status,
                          'benchmark_tray_auto_configured': self.server.config.tray_auto,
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
        if route.path == '/api/benchmark/history':
            from .benchmark import history
            self._send({'items': history(self.server.config.path('benchmark_state_root'))[-50:]})
            return
        if route.path == '/api/benchmark/masterlists':
            from .benchmark import load_masterlists
            root = self.server.config.path('benchmark_state_root')
            folder = self.server.config.path('masterlist_dir') or root / 'masterlists'
            if not folder.resolve().is_relative_to(root.resolve()):
                self._send({'error': 'masterlist directory is outside benchmark state'}, 403)
                return
            try:
                self._send({'items': load_masterlists(folder)})
            except (OSError, ValueError):
                self._send({'error': 'masterlists unavailable'}, 409)
            return
        if route.path == '/api/benchmark/masterlists/export':
            from .masterlist_export import individual, bundle
            root = self.server.config.path('benchmark_state_root')
            folder = self.server.config.path('masterlist_dir') or root / 'masterlists'
            if folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
                self._send({'error': 'unsafe masterlist directory'}, 403)
                return
            args = parse_qs(route.query)
            try:
                if 'id' in args and len(args['id']) == 1:
                    fmt = args.get('format', ['json'])[0]
                    data = individual(folder, args['id'][0], fmt)
                    kind, name = ('application/json', 'masterlist.json') if fmt == 'json' else (
                        'application/yaml', 'masterlist.yaml')
                elif not args:
                    data, kind, name = bundle(folder, root), 'application/zip', 'uarm-masterlists.zip'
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
        if route.path.startswith('/api/benchmark/masterlists/discdb-export/'):
            export_id = route.path.removeprefix('/api/benchmark/masterlists/discdb-export/')
            if not re.fullmatch(r'[0-9a-f]{32}', export_id):
                self._send({'error': 'invalid export ID'}, 400)
                return
            root = self.server.config.path('benchmark_state_root') / 'exports'
            output = root / (export_id + '.json')
            if root.is_symlink() or output.is_symlink() or not output.is_file():
                self._send({'error': 'export unavailable'}, 404)
                return
            try:
                self._send(json.loads(output.read_text()))
            except (OSError, ValueError):
                self._send({'error': 'export unreadable'}, 500)
            return
        if route.path.startswith('/api/benchmark/live/'):
            from .benchmark_view import inventory
            try:
                self._send(inventory(self.server.config.path('benchmark_state_root'),
                                     route.path.removeprefix('/api/benchmark/live/')))
            except (ValueError, OSError, json.JSONDecodeError):
                self._send({'error': 'run inventory unavailable'}, 404)
            return
        if route.path.startswith('/api/benchmark/pending/'):
            from .supervision import inspect
            run_id = route.path.removeprefix('/api/benchmark/pending/')
            try:
                pending = inspect(self.server.config.path('benchmark_state_root'), run_id)
                from .masterlists import match_references
                observations = pending.get('vision') or []
                categories = [o.get('fields', {}).get('category') for o in observations
                              if isinstance(o, dict) and isinstance(o.get('fields'), dict)]
                preview = match_references(pending.get('masterlist_candidates', []), observations,
                    categories[0] if len(categories) == 2 and categories[0] == categories[1] else None)
                self._send({'run_id': run_id, 'state': pending['state'],
                             'photo_url': '/api/benchmark/snapshots/' + pending['photo'],
                             'full_photo_url': '/api/benchmark/snapshots/' + pending['photo'].removesuffix('.jpg') + '-full.jpg',
                            'vision': pending.get('vision'),
                             'masterlist_candidates': pending.get('masterlist_candidates'),
                             'masterlist_preview': {k: v for k, v in preview.items() if k != 'reference'},
                            'disc_readiness': pending.get('disc_readiness'),
                             'operator_action': ('inspect photo and results; then continue this exact run ID'
                                                 if pending['state'] == 'awaiting_operator'
                                                 else 'diagnostic only; automatic benchmark has no photo attestation')})
            except (ValueError, KeyError, OSError):
                self._send({'error': 'pending insertion unavailable'}, 404)
            return
        if route.path.startswith('/api/benchmark/runs/'):
            run_id = route.path.removeprefix('/api/benchmark/runs/')
            if not re.fullmatch(r'[0-9a-f]{32}', run_id):
                self._send({'error': 'invalid run'}, 400)
                return
            root = self.server.config.path('benchmark_state_root') / 'runs' / run_id
            report, cleanup = root / 'report.json', root / 'cleanup.json'
            if root.is_symlink() or report.is_symlink() or cleanup.is_symlink() or not report.is_file():
                self._send({'error': 'report unavailable'}, 404)
                return
            try:
                self._send({'report': json.loads(report.read_text()),
                            'cleanup': json.loads(cleanup.read_text()) if cleanup.is_file() else {'state': 'pending'}})
            except (OSError, ValueError):
                self._send({'error': 'report unreadable'}, 500)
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
            from .benchmark import BenchmarkMode
            try:
                if BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled():
                    raise ValueError('benchmark mode active')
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
            from .benchmark import BenchmarkMode
            try:
                if BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled():
                    raise ValueError('physical-disc capture unavailable during rip benchmark mode')
                dataset = Dataset(self.server.state_root)
                if self.path == '/api/dataset/new':
                    if body:
                        raise ValueError('new draft takes no fields')
                    with self.server.lock:
                        result = dataset.new()
                elif self.path == '/api/dataset/capture':
                    if set(body) != {'draft_id'}:
                        raise ValueError('draft ID required')
                    diagnostic = self.server.config.path('benchmark_state_root') / 'diagnostic-mode.json'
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
            from .benchmark import BenchmarkMode
            if BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled():
                self._send({'error': 'persistent benchmark mode forbids production hardware'}, 403)
                return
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
        if self.path == '/api/benchmark/continue':
            from .supervision import continue_run
            if set(body) != {'run_id'}:
                self._send({'error': 'exact run ID required'}, 400)
                return
            try:
                from .benchmark import BenchmarkMode
                if not BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled():
                    raise ValueError('benchmark mode disabled')
                self._send(continue_run(self.server.config.path('benchmark_state_root'), body['run_id']), 202)
            except (ValueError, OSError):
                self._send({'error': 'run is not awaiting an operator'}, 409)
            return
        if self.path == '/api/benchmark/empty-tray-confirm':
            from .supervision import confirm_empty_tray
            from .benchmark import BenchmarkMode
            if set(body) != {'session', 'empty'} or body['empty'] is not True:
                self._send({'error': 'explicit empty-tray confirmation required'}, 400)
                return
            try:
                root = self.server.config.path('benchmark_state_root')
                if not BenchmarkMode(root).enabled():
                    raise ValueError('benchmark disabled')
                self._send(confirm_empty_tray(root, body['session']), 202)
            except (ValueError, OSError, KeyError):
                self._send({'error': 'empty-tray checkpoint unavailable'}, 409)
            return
        if self.path == '/api/benchmark/mode':
            from .benchmark import BenchmarkMode
            if set(body) != {'enabled'} or type(body['enabled']) is not bool:
                self._send({'error': 'explicit enabled boolean required'}, 400)
                return
            mode = BenchmarkMode(self.server.config.path('benchmark_state_root'))
            with self.server.lock:
                if self.server.active or (mode.root / 'cycle-active.json').exists():
                    self._send({'error': 'Web job active'}, 409)
                    return
                monitor = mode.root / 'monitor-status.json'
                try:
                    status = json.loads(monitor.read_text()) if monitor.is_file() and not monitor.is_symlink() else {}
                    if status.get('state') in (
                             'recognizing', 'auto_continuing', 'awaiting_operator',
                             'disc_detected_settling', 'disc_photo_captured', 'tray_closing',
                             'scanning_and_recognizing', 'ready_for_disc'):
                        raise ValueError('wait for the current disc cycle to finish before changing mode')
                    if body['enabled'] and not mode.enabled():
                        if status.get('engram_configured') is not True and not self.server.config.engram_enabled:
                            raise ValueError('benchmark requires configured eligible video Engram fallback')
                        if (status.get('drive') and status.get('generic') and status.get('camera')
                                and time.time() - status.get('at', 0) < 30):
                            devices = {key: status[key] for key in ('drive', 'generic', 'camera')}
                        elif self.server.config.hardware_enabled:
                            devices = {key: getattr(self.server.config, key) for key in ('drive', 'generic', 'camera')}
                        elif mode.path.is_file() and not mode.path.is_symlink():
                            # Re-enable only the same, previously approved devices;
                            # Web may have no hardware access while the host monitor does.
                            saved = json.loads(mode.path.read_text())
                            devices = {key: saved[key] for key in ('drive', 'generic', 'camera')}
                        else:
                            raise ValueError('no previously approved benchmark devices; configure qualified host first')
                        mode.enable(**devices)
                    elif not body['enabled'] and mode.enabled():
                        mode.disable()
                    self._send({'enabled': mode.enabled(),
                                'monitor': 'mode persisted; a separately qualified host supervisor must run'})
                except (ValueError, OSError, KeyError) as exc:
                    self._send({'error': str(exc)}, 409)
            return
        if self.path == '/api/diagnostic/mode':
            from .benchmark import BenchmarkMode, durable_json
            if set(body) != {'enabled'} or type(body['enabled']) is not bool:
                self._send({'error': 'explicit enabled boolean required'}, 400)
                return
            root = self.server.config.path('benchmark_state_root')
            if body['enabled'] and BenchmarkMode(root).enabled():
                self._send({'error': 'disable benchmark mode before diagnostic photography'}, 409)
                return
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
        if self.path == '/api/benchmark/tray':
            from .benchmark import BenchmarkMode, durable_json
            import uuid
            if set(body) != {'action'} or body['action'] not in ('open', 'close'):
                self._send({'error': 'explicit open or close required'}, 400)
                return
            mode = BenchmarkMode(self.server.config.path('benchmark_state_root'))
            status_file, request_file = mode.root / 'monitor-status.json', mode.root / 'tray-request.json'
            try:
                with self.server.lock:
                    if not mode.enabled() or status_file.is_symlink() or request_file.is_symlink():
                        raise ValueError('benchmark mode or monitor unavailable')
                    status = json.loads(status_file.read_text())
                    if status.get('state') not in ('monitoring', 'blocked', 'ready_for_disc',
                                                   'disc_photo_captured', 'completed_or_blocked'):
                        raise ValueError('active disc operation; manual tray command refused')
                    if request_file.is_file() and json.loads(request_file.read_text()).get('state') == 'requested':
                        raise ValueError('tray command already pending')
                    request = {'state': 'requested', 'action': body['action'],
                               'id': uuid.uuid4().hex, 'at': time.time()}
                    durable_json(request_file, request)
                self._send({'requested': request['id'], 'action': request['action'],
                            'status': 'queued for qualified host supervisor; not yet executed'}, 202)
            except (ValueError, OSError, KeyError):
                self._send({'error': 'manual tray request blocked'}, 409)
            return
        if self.path == '/api/benchmark/review':
            from .benchmark_view import save_review
            if set(body) != {'run_id', 'source_id', 'facts'}:
                self._send({'error': 'exact run, source and facts required'}, 400)
                return
            try:
                with self.server.lock:
                    result = save_review(self.server.config.path('benchmark_state_root'),
                                         body['run_id'], body['source_id'], body['facts'])
                self._send(result)
            except (ValueError, OSError, KeyError, TypeError, json.JSONDecodeError):
                self._send({'error': 'invalid run-scoped metadata review'}, 400)
            return
        if self.path == '/api/benchmark/masterlists/import':
            from .masterlists import expand
            from .benchmark import durable_json
            if (set(body) not in ({'document'}, {'text', 'format'}) or
                    ('document' in body and not isinstance(body['document'], dict))):
                self._send({'error': 'JSON/YAML masterlist document required'}, 400)
                return
            root = self.server.config.path('benchmark_state_root')
            folder = self.server.config.path('masterlist_dir') or root / 'masterlists'
            if folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
                self._send({'error': 'unsafe masterlist directory'}, 403)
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
                refs = expand(document, 'web-import')
                if not refs or len(refs) > 100:
                    raise ValueError('empty or oversized masterlist')
                # Preserve original provenance losslessly. The importer file
                # prefix is an explicit unverified policy gate, not approval.
                record = dict(document)
                import uuid
                folder.mkdir(parents=True, exist_ok=True)
                from .benchmark import load_masterlists
                existing = {ref['id'] for ref in load_masterlists(folder)}
                if any(ref['id'] in existing for ref in refs):
                    raise ValueError('masterlist ID already exists; no overwrite')
                name = 'import-' + uuid.uuid4().hex + '.json'
                durable_json(folder / name, record)
                self._send({'file': name, 'references': len(refs),
                            'publication_status': 'unverified; no publication authority'}, 201)
            except (ValueError, OSError, TypeError):
                self._send({'error': 'invalid masterlist'}, 400)
            return
        if self.path == '/api/benchmark/masterlists/discdb-export':
            from .masterlist_export import discdb_handoff
            from .benchmark import durable_json, load_masterlists
            import uuid
            if set(body) != {'id'} or not isinstance(body['id'], str):
                self._send({'error': 'reference ID or all required'}, 400)
                return
            root = self.server.config.path('benchmark_state_root')
            folder = self.server.config.path('masterlist_dir') or root / 'masterlists'
            if folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
                self._send({'error': 'unsafe masterlist directory'}, 403)
                return
            try:
                references = load_masterlists(folder)
                selected = references if body['id'] == 'all' else [r for r in references if r['id'] == body['id']]
                if not selected or (body['id'] != 'all' and len(selected) != 1):
                    raise ValueError('reference unavailable or ambiguous')
                document = discdb_handoff(selected)
                export_id = uuid.uuid4().hex
                export_root = root / 'exports'
                if export_root.is_symlink():
                    raise ValueError('unsafe export directory')
                durable_json(export_root / (export_id + '.json'), document)
                self._send({'export_id': export_id, 'records': len(document['records']),
                            'compatible': sum(r['disc_data'] is not None for r in document['records']),
                            'errors': {r['reference_id']: r['errors'] for r in document['records'] if r['errors']},
                            'url': '/api/benchmark/masterlists/discdb-export/' + export_id}, 201)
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
        if self.path == '/api/manual/action':
            from .manual import request
            try:
                if set(body) - {'cycle','source_id','action','category','facts'} or not {
                        'cycle','source_id','action'} <= set(body) or type(body['source_id']) is not int:
                    raise ValueError('cycle, source ID and explicit action required')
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
                    from .benchmark import BenchmarkMode
                    if BenchmarkMode(self.server.config.path('benchmark_state_root')).enabled() and self.path == '/api/release':
                        raise ValueError('benchmark mode forbids publication')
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
                            str(destination(category, facts, source)))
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
