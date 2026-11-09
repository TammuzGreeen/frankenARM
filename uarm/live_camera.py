"""On-demand, bounded host-only MJPEG preview over a private Unix socket.

The Web container proxies bytes; it never receives a camera device. No frame is
saved. A single viewer owns the camera for at most 20 seconds per connection.
"""
import os
import json
import re
import signal
import socketserver
import stat
import subprocess
import threading
import time
from pathlib import Path


def benchmark_enabled(state_root):
    marker = Path(state_root) / 'benchmark' / 'benchmark-mode.json'
    if marker.is_symlink():
        raise ValueError('unsafe benchmark mode marker')
    return marker.exists() and json.loads(marker.read_text()).get('enabled') is not False


class Preview(socketserver.UnixStreamServer):
    allow_reuse_address = True

    def __init__(self, socket_path, device, *, rotation=0, roi='0,0,1,1',
                 width=3840, height=2160, fps=15, input_format='mjpeg'):
        if not re.fullmatch(r'/dev/video\d+', device) or not stat.S_ISCHR(os.stat(device).st_mode):
            raise ValueError('qualified host camera required')
        if rotation not in (0, 180):
            raise ValueError('invalid rotation')
        x1, y1, x2, y2 = (float(v) for v in roi.split(','))
        if not 0 <= x1 < x2 <= 1 or not 0 <= y1 < y2 <= 1:
            raise ValueError('invalid region')
        if (not 640 <= width <= 4096 or not 480 <= height <= 2160 or
                not 1 <= fps <= 30 or input_format not in ('mjpeg', 'yuyv422')):
            raise ValueError('invalid capture format')
        self.device = device
        self.width, self.height, self.fps, self.input_format = width, height, fps, input_format
        self.filter = (('hflip,vflip,' if rotation else '') +
            f'crop=iw*{x2-x1}:ih*{y2-y1}:iw*{x1}:ih*{y1},scale=640:-2,fps=3')
        self.busy = threading.Lock()
        path = Path(socket_path)
        if path.is_symlink() or path.exists() or not path.parent.is_dir() or path.parent.is_symlink():
            raise ValueError('preview socket path unavailable')
        if benchmark_enabled(path.parent):
            raise ValueError('stop and disable benchmark mode before host preview')
        self.state_root = path.parent
        super().__init__(str(path), PreviewHandler)
        os.chmod(path, 0o600)

    def server_close(self):
        path = self.server_address
        super().server_close()
        Path(path).unlink(missing_ok=True)


class PreviewHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        if self.request.recv(8) != b'PREVIEW\n' or not self.server.busy.acquire(False):
            return
        process = None
        try:
            if benchmark_enabled(self.server.state_root):
                return
            from .hardware import owner_free
            owner_free((Path(self.server.device),))
            process = subprocess.Popen(['ffmpeg', '-hide_banner', '-loglevel', 'error',
                '-f', 'v4l2', '-input_format', self.server.input_format, '-video_size',
                f'{self.server.width}x{self.server.height}', '-framerate', str(self.server.fps),
                '-i', self.server.device, '-vf', self.server.filter,
                '-q:v', '6', '-f', 'mjpeg', 'pipe:1'], stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True)
            self.request.sendall(b'READY\n')
            until = time.monotonic() + 20
            buffer = bytearray()
            while time.monotonic() < until and process.poll() is None:
                # select prevents an unresponsive camera from pinning the handler.
                import select
                readable = select.select([process.stdout, self.request], [], [],
                                         min(1, max(0, until-time.monotonic())))[0]
                if self.request in readable:
                    break  # Viewer left; close FFmpeg before a physical photo.
                if process.stdout not in readable:
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                buffer.extend(chunk)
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
                    frame = bytes(buffer[:end+2]); del buffer[:end+2]
                    if 500 <= len(frame) <= 1024*1024:
                        self.request.sendall(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                            str(len(frame)).encode() + b'\r\n\r\n' + frame + b'\r\n')
                if len(buffer) > 1024*1024:
                    break
        except (BrokenPipeError, ConnectionError, OSError, ValueError, RuntimeError):
            pass
        finally:
            if process:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            self.server.busy.release()


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--socket', required=True)
    parser.add_argument('--camera', required=True)
    parser.add_argument('--rotation', type=int, default=0)
    parser.add_argument('--roi', default='0,0,1,1')
    parser.add_argument('--width', type=int, default=3840)
    parser.add_argument('--height', type=int, default=2160)
    parser.add_argument('--fps', type=int, default=15)
    parser.add_argument('--input-format', default='mjpeg')
    args = parser.parse_args()
    with Preview(args.socket, args.camera, rotation=args.rotation, roi=args.roi,
                 width=args.width, height=args.height, fps=args.fps,
                 input_format=args.input_format) as server:
        signal.signal(signal.SIGTERM, lambda _sig, _frame:
                      threading.Thread(target=server.shutdown, daemon=True).start())
        server.serve_forever()


if __name__ == '__main__':
    main()
