"""Serve built assets through the real Python handler, without production state."""
import sys
import tempfile
import socketserver
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from uarm.config import load
from uarm.web import App, Handler


# Synthetic, changing JPEGs only. This fixture never opens a camera or a drive.
frames = [
    subprocess.check_output([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c={color}:s=160x90',
        '-frames:v', '1', '-threads', '1', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-',
    ])
    for color in ('red', 'blue')
]
control = {'fail': False, 'connections': 0, 'frames': 0}


class TestCamera(socketserver.StreamRequestHandler):
    def handle(self):
        if self.rfile.readline(9) != b'PREVIEW\n':
            return
        control['connections'] += 1
        if control['fail']:
            return
        try:
            self.request.sendall(b'READY\n')
            until = time.monotonic() + 20
            while time.monotonic() < until:
                image = frames[control['frames'] % len(frames)]
                self.request.sendall(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                                     str(len(image)).encode() + b'\r\n\r\n' + image + b'\r\n')
                control['frames'] += 1
                time.sleep(.15)
        except OSError:
            pass


class TestHandler(Handler):
    def do_GET(self):
        if self.path.startswith('/__test/camera/'):
            action = self.path.rsplit('/', 1)[-1]
            if action == 'capture':
                self.server.active.add('physical')
            elif action == 'recover':
                self.server.active.discard('physical')
                control['fail'] = False
            elif action == 'fail':
                self.server.active.discard('physical')
                control['fail'] = True
            self._send(control)
            return
        super().do_GET()

state = ROOT / 'state' / 'benchmark-v4' / 'ui-browser'
state.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(dir=state) as directory:
    config = load(environ={
        'UARM_ENV_FILE': str(state / 'no-env-file'),
        'UARM_STATE': directory,
        'UARM_HARDWARE_ENABLED': '0',
        'UARM_MODE': 'simulation',
    })
    with socketserver.ThreadingUnixStreamServer(str(Path(directory) / 'camera-preview.sock'), TestCamera) as camera:
        camera.daemon_threads = True
        thread = threading.Thread(target=camera.serve_forever, daemon=True)
        thread.start()
        try:
            with App(('127.0.0.1', 18747), directory, config=config) as server:
                server.RequestHandlerClass = TestHandler
                server.serve_forever()
        finally:
            camera.shutdown()
            thread.join()
