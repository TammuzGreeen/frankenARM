"""One host-owned native MJPEG stream for preview, manual stills and benchmark samples.

The socket never grants the Web container a camera device. JPEGs are bounded,
fresh, and stream-copied from V4L2; only inspection/model derivatives are encoded.
"""
import json
import os
import re
import signal
import socketserver
import stat
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from .capture_quality import Selection, analyze, metrics
from . import focus
from .version import software


def benchmark_enabled(state_root):
    marker = Path(state_root) / 'benchmark' / 'benchmark-mode.json'
    if marker.is_symlink():
        raise ValueError('unsafe benchmark mode marker')
    return marker.exists() and json.loads(marker.read_text()).get('enabled') is not False


def apply_camera_settings(state_root, device):
    """Select persisted focus (autofocus by default) before opening the stream."""
    supported = focus.controls(device)
    row = focus.selected(state_root, device)
    focus.apply(device, row, supported)
    return row


def derivative(original, *, rotation=180, roi=(0., 0., 1., 1.), width=None):
    frame = cv2.imdecode(np.frombuffer(original, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None or frame.shape[:2] != (2160, 3840):
        raise ValueError('invalid native camera frame')
    if rotation == 180:
        frame = cv2.rotate(frame, cv2.ROTATE_180)
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = roi
    frame = frame[int(y1*h):int(y2*h), int(x1*w):int(x2*w)]
    if not frame.size:
        raise ValueError('empty disc region')
    if width:
        frame = cv2.resize(frame, (width, max(2, round(width*frame.shape[0]/frame.shape[1]))))
    ok, encoded = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 94])
    if not ok:
        raise ValueError('inspection encoding failed')
    return encoded.tobytes()


class Preview(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, socket_path, device, *, rotation=180, roi='0.15,0.1,0.85,0.9',
                 width=3840, height=2160, fps=15, input_format='mjpeg', release=None):
        if not re.fullmatch(r'/dev/video\d+', device) or not stat.S_ISCHR(os.stat(device).st_mode):
            raise ValueError('qualified host camera required')
        if rotation not in (0, 180):
            raise ValueError('invalid rotation')
        region = tuple(float(v) for v in roi.split(','))
        if len(region) != 4 or not 0 <= region[0] < region[2] <= 1 or not 0 <= region[1] < region[3] <= 1:
            raise ValueError('invalid region')
        if (width, height, fps, input_format) != (3840, 2160, 15, 'mjpeg'):
            raise ValueError('shared snapshot stream requires native 3840x2160 MJPEG at 15 fps')
        path = Path(socket_path)
        if path.is_symlink() or path.exists() or not path.parent.is_dir() or path.parent.is_symlink():
            raise ValueError('preview socket path unavailable')
        self.device, self.width, self.height, self.fps, self.input_format = device, width, height, fps, input_format
        self.rotation, self.roi = rotation, region
        self.state_root = path.parent
        self.software = release  # Read once by main(), before any later checkout.
        self.busy = threading.Lock()
        self.control_lock = threading.Lock()
        self.focus_config = focus.selected(self.state_root, device)
        self.focus_changed = time.monotonic()
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.latest = None
        self.sequence = 0
        self.process = None
        self.input_log = ''
        self.worker = None
        super().__init__(str(path), PreviewHandler)
        os.chmod(path, 0o600)

    def serve_forever(self, poll_interval=.5):
        self.worker = threading.Thread(target=self._camera_loop, name='uarm-native-mjpeg', daemon=True)
        self.worker.start()
        try:
            super().serve_forever(poll_interval=poll_interval)
        finally:
            self._stop_camera()

    def _stop_camera(self):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        process = self.process
        if process and process.poll() is None:
            process.kill()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=5)

    def shutdown(self):
        self._stop_camera()
        super().shutdown()

    def server_close(self):
        self._stop_camera()
        path = self.server_address
        super().server_close()
        Path(path).unlink(missing_ok=True)

    def _camera_loop(self):
        from .hardware import owner_free
        while not self.stop.is_set():
            process = None
            try:
                owner_free((Path(self.device),))
                command = ['ffmpeg', '-hide_banner', '-nostats', '-loglevel', 'info',
                    '-f', 'v4l2', '-input_format', 'mjpeg', '-video_size', '3840x2160',
                    '-framerate', '15', '-i', self.device, '-c:v', 'copy', '-f', 'mjpeg', 'pipe:1']
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           start_new_session=True)
                self.process = process
                log = bytearray()
                self.input_log = ''
                def drain():
                    while True:
                        chunk = os.read(process.stderr.fileno(), 4096)
                        if not chunk:
                            break
                        if len(log) < 8192:
                            log.extend(chunk[:8192-len(log)])
                        self.input_log = log.decode(errors='replace')
                reader = threading.Thread(target=drain, daemon=True)
                reader.start()
                buffer = bytearray()
                while not self.stop.is_set():
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    if len(buffer) > 22 * 1024 * 1024:
                        raise ValueError('oversized camera frame')
                    while True:
                        start = buffer.find(b'\xff\xd8')
                        if start < 0:
                            buffer.clear()
                            break
                        if start:
                            del buffer[:start]
                        end = buffer.find(b'\xff\xd9', 2)
                        if end < 0:
                            break
                        frame = bytes(buffer[:end+2])
                        del buffer[:end+2]
                        if 500 <= len(frame) <= 20 * 1024 * 1024:
                            with self.condition:
                                self.sequence += 1
                                self.latest = (self.sequence, time.monotonic(), frame)
                                self.condition.notify_all()
            except (OSError, ValueError, subprocess.SubprocessError):
                pass  # Camera reconnects; no stale frames are served.
            finally:
                with self.condition:
                    self.latest = None
                    self.condition.notify_all()
                if process:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                    if 'reader' in locals():
                        reader.join(timeout=2)
                    if process.stdout:
                        process.stdout.close()
                    if process.stderr:
                        process.stderr.close()
                self.process = None
            self.stop.wait(1)

    def fresh(self, after, timeout=2):
        deadline = time.monotonic() + timeout
        with self.condition:
            while not self.stop.is_set():
                if self.latest and self.latest[0] > after and time.monotonic()-self.latest[1] < 1:
                    return self.latest
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    return None
                self.condition.wait(remaining)
        return None

    def negotiated(self):
        log = self.input_log
        row = re.search(r'Video: mjpeg[^\n]*?(\d{3,4})x(\d{3,4})[^\n]*?(\d+(?:\.\d+)?) fps', log)
        if not row or (int(row[1]), int(row[2]), float(row[3])) != (3840, 2160, 15.):
            raise ValueError('native MJPEG 3840x2160 at 15 fps not confirmed')
        return {'width': 3840, 'height': 2160, 'pixel_format': 'MJPG', 'fps': 15.,
                'source': 'FFmpeg V4L2 negotiated input log'}

    def focus_status(self):
        with self.control_lock:
            supported = focus.controls(self.device)
            position = supported.get('focus_absolute', {}).get('value')
            reading = self.latest
            sharpness = None
            if reading and time.monotonic() - reading[1] < 1:
                sharpness = metrics(analyze(reading[2], rotation=self.rotation, roi=self.roi))['sharpness']
            return {'config': self.focus_config, 'controls': supported,
                    'position': position, 'sharpness': sharpness,
                    'autofocus_status': 'unsupported (no focus-status control)',
                    'single_shot': False, 'focus_lock': False,
                    'previous_available': focus.paths(self.state_root)[1].is_file()}

    def configure_focus(self, action, row=None):
        if benchmark_enabled(self.state_root) or not self.busy.acquire(False):
            raise ValueError('camera capture or benchmark active')
        try:
            with self.control_lock:
                current, previous, _ = focus.paths(self.state_root)
                old = dict(self.focus_config)
                supported = focus.controls(self.device)
                if action == 'save':
                    if not isinstance(row, dict) or set(row) != {'mode', 'manual_position'}:
                        raise ValueError('invalid camera settings')
                    target = {'device': self.device, **row}
                elif action == 'reset':
                    target = {**old, 'mode': 'auto'}
                elif action == 'restore':
                    if previous.is_symlink() or not previous.is_file():
                        raise ValueError('previous calibration unavailable')
                    target = json.loads(previous.read_text())
                    if target.get('device') != self.device:
                        raise ValueError('previous calibration device mismatch')
                else:
                    raise ValueError('invalid camera action')
                focus.validate(target, supported)
                try:
                    focus.apply(self.device, target, supported)
                    if target != old:
                        focus.persist(previous, old)
                        focus.persist(current, target)
                    self.focus_config = target
                    self.focus_changed = time.monotonic()
                except Exception:
                    focus.apply(self.device, old, supported)
                    raise
                return self.focus_status_unlocked(supported)
        finally:
            self.busy.release()

    def focus_status_unlocked(self, supported):
        return {'config': self.focus_config, 'controls': supported,
                'previous_available': focus.paths(self.state_root)[1].is_file()}


class PreviewHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        command = bytearray()
        while len(command) < 8 and not command.endswith(b'\n'):
            part = self.request.recv(1)
            if not part:
                return
            command.extend(part)
        command = bytes(command)
        if command not in (b'PREVIEW\n', b'CAPTURE\n', b'SAMPLE\n',
                           b'STATUS\n', b'SET\n', b'RESET\n', b'RESTORE\n', b'VERSION\n'):
            return
        if command == b'VERSION\n':  # Read-only; touches neither device nor stream.
            payload = json.dumps(self.server.software).encode()
            try:
                self.request.sendall(b'JSON\n' + len(payload).to_bytes(4, 'big') + payload)
            except OSError:
                pass
            return
        active = benchmark_enabled(self.server.state_root)
        if (active and command not in (b'SAMPLE\n', b'STATUS\n')) or (
                not active and command == b'SAMPLE\n'):
            return
        try:
            if command in (b'STATUS\n', b'SET\n', b'RESET\n', b'RESTORE\n'):
                if command == b'STATUS\n':
                    result = self.server.focus_status()
                else:
                    row = None
                    if command == b'SET\n':
                        size = int.from_bytes(self._exact(4), 'big')
                        if not 1 <= size <= 1024:
                            raise ValueError('invalid camera configuration size')
                        row = json.loads(self._exact(size))
                    result = self.server.configure_focus(
                        {b'SET\n': 'save', b'RESET\n': 'reset', b'RESTORE\n': 'restore'}[command], row)
                payload = json.dumps(result).encode()
                self.request.sendall(b'JSON\n' + len(payload).to_bytes(4, 'big') + payload)
            elif command == b'PREVIEW\n':
                self.preview()
            elif command == b'SAMPLE\n':
                self.sample()
            elif self.server.busy.acquire(False):
                try:
                    self.capture()
                finally:
                    self.server.busy.release()
        except (BrokenPipeError, ConnectionError, OSError, ValueError, RuntimeError,
                subprocess.SubprocessError) as exc:
            if command in (b'STATUS\n', b'SET\n', b'RESET\n', b'RESTORE\n'):
                try:
                    payload = json.dumps({'error': str(exc)[:150]}).encode()
                    self.request.sendall(b'FAIL\n' + len(payload).to_bytes(4, 'big') + payload)
                except OSError:
                    pass

    def _exact(self, count):
        data = bytearray()
        while len(data) < count:
            part = self.request.recv(count - len(data))
            if not part:
                raise ValueError('incomplete camera request')
            data.extend(part)
        return bytes(data)

    def preview(self):
        self.request.sendall(b'READY\n')
        seq, deadline, last = 0, time.monotonic() + 20, 0.
        while not self.server.stop.is_set() and time.monotonic() < deadline and not benchmark_enabled(self.server.state_root):
            reading = self.server.fresh(seq, 1)
            if reading is None:
                continue
            seq, _, original = reading
            if time.monotonic() - last < .32:
                continue
            image = derivative(original, rotation=self.server.rotation, roi=self.server.roi, width=640)
            self.request.sendall(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                str(len(image)).encode() + b'\r\n\r\n' + image + b'\r\n')
            last = time.monotonic()

    def sample(self):
        reading = self.server.fresh(-1, 3)
        if reading is None:
            return
        _, timestamp, original = reading
        if time.monotonic() - timestamp >= 1:
            return
        negotiated = self.server.negotiated()
        gray = analyze(original, rotation=self.server.rotation, roi=self.server.roi)
        small = cv2.resize(gray, (64, 64)).tobytes()
        motion = cv2.resize(gray, (160, 100)).tobytes()
        crop = derivative(original, rotation=self.server.rotation, roi=self.server.roi, width=1280)
        report = {'negotiated': negotiated, 'metrics': {k:v for k,v in metrics(gray).items() if k != 'small'},
                  'rotation': self.server.rotation, 'roi': self.server.roi}
        metadata = json.dumps(report).encode()
        self.request.sendall(b'SAMP\n' + len(metadata).to_bytes(4,'big') + metadata +
            small + motion + len(crop).to_bytes(4,'big') + crop +
            len(original).to_bytes(4,'big') + original)

    def capture(self):
        begin = time.monotonic()
        selection = Selection(warmup=2.0 + max(0., self.server.focus_changed - begin))
        seq = -1
        while not self.server.stop.is_set() and time.monotonic() - begin < 40 and selection.frames_examined < 180:
            if benchmark_enabled(self.server.state_root):
                self._reject({'status':'rejected','reason':'benchmark mode took camera ownership'})
                return
            reading = self.server.fresh(seq, 1)
            if reading is None:
                continue
            seq, _, original = reading
            try:
                gray = analyze(original, rotation=self.server.rotation, roi=self.server.roi)
            except ValueError:
                continue
            if selection.observe(gray, original, time.monotonic()):
                break
        report = selection.report()
        if report['status'] != 'qualified':
            report['duration_seconds'] = round(time.monotonic() - begin, 2)
            self._reject(report)
            return
        try:
            negotiated = self.server.negotiated()
            original = selection.best['original']
            inspection = derivative(original, rotation=self.server.rotation)
            crop = derivative(original, rotation=self.server.rotation, roi=self.server.roi, width=1280)
        except ValueError as exc:
            self._reject({**report, 'status':'rejected', 'reason':str(exc)})
            return
        controls = subprocess.run(['v4l2-ctl', '--device='+self.server.device,
            '--get-ctrl=focus_automatic_continuous,focus_absolute,auto_exposure,exposure_time_absolute,sharpness,gain,white_balance_automatic'],
            capture_output=True, text=True, timeout=5, check=False)
        report['duration_seconds'] = round(time.monotonic() - begin, 2)
        metadata = json.dumps({'captured_utc': datetime.now(timezone.utc).isoformat(),
            'camera_device': self.server.device,
            'requested': {'width': self.server.width, 'height': self.server.height,
                          'fps': self.server.fps, 'input_format': self.server.input_format},
            'negotiated': negotiated,
            'controls': controls.stdout.strip() if controls.returncode == 0 else 'unavailable',
            'frame_encoding': 'mjpeg_passthrough', 'full_frame_unprocessed': True,
            'inspection_transform': f'{self.server.rotation}-degree rotation; separate JPEG derivative',
            'crop_transform': {'rotation': self.server.rotation, 'roi': self.server.roi, 'width': 1280},
            'qualification': report}).encode()
        self.request.sendall(b'FRAME\n' + len(metadata).to_bytes(4,'big') + metadata +
            len(original).to_bytes(4,'big') + original +
            len(inspection).to_bytes(4,'big') + inspection +
            len(crop).to_bytes(4,'big') + crop)

    def _reject(self, report):
        data = json.dumps(report).encode()
        self.request.sendall(b'FAIL!\n' + len(data).to_bytes(4,'big') + data)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--socket', required=True)
    parser.add_argument('--camera', required=True)
    parser.add_argument('--rotation', type=int, default=180)
    parser.add_argument('--roi', default='0.15,0.1,0.85,0.9')
    parser.add_argument('--width', type=int, default=3840)
    parser.add_argument('--height', type=int, default=2160)
    parser.add_argument('--fps', type=int, default=15)
    parser.add_argument('--input-format', default='mjpeg')
    args = parser.parse_args()
    release = software()
    apply_camera_settings(Path(args.socket).parent, args.camera)
    with Preview(args.socket, args.camera, rotation=args.rotation, roi=args.roi,
                 width=args.width, height=args.height, fps=args.fps,
                 input_format=args.input_format, release=release) as server:
        signal.signal(signal.SIGTERM, lambda _sig, _frame:
                      threading.Thread(target=server.shutdown, daemon=True).start())
        server.serve_forever()


if __name__ == '__main__':
    main()
