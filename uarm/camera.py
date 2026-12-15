"""Opt-in one-frame webcam capture and automatic empty-tray baseline.

No continuous footage is stored; camera device access is disabled by default.
"""
import asyncio
import os
import re
import signal
from pathlib import Path


WIDTH = HEIGHT = 64


def frame_metrics(gray):
    if len(gray) != WIDTH * HEIGHT:
        raise ValueError('wrong grayscale frame size')
    mean = sum(gray) / len(gray)
    contrast = sum(abs(int(gray[i]) - int(gray[i - 1])) for i in range(1, len(gray))) / (len(gray) - 1)
    return {'brightness': mean, 'edge_strength': contrast}


def difference(a, b):
    if len(a) != len(b) or len(a) != WIDTH * HEIGHT:
        raise ValueError('incompatible webcam frames')
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def frame_quality(gray):
    """Original helper's light/contrast/white-fraction checks on sampled ROI."""
    if len(gray) != WIDTH * HEIGHT:
        return False
    mean = sum(gray) / len(gray)
    variance = sum((v - mean) ** 2 for v in gray) / len(gray)
    return (5 < mean < 250 and variance > 64 and
            sum(v > 250 for v in gray) / len(gray) < .55 and
            frame_metrics(gray)['edge_strength'] > 3)


class Baseline:
    def __init__(self, *, detection_threshold=14):
        self.reference = None
        self.detection_threshold = detection_threshold

    def calibrate(self, empty_frames):
        self.reference = None
        if len(empty_frames) < 3:
            raise ValueError('three stable empty-tray frames required')
        if any(len(f) != WIDTH * HEIGHT for f in empty_frames):
            raise ValueError('invalid camera frame')
        if max(difference(empty_frames[0], f) for f in empty_frames[1:]) > 8:
            raise ValueError('empty tray unstable; close, wait ten seconds, reopen empty')
        self.reference = bytes(sum(frame[i] for frame in empty_frames) // len(empty_frames)
                               for i in range(WIDTH * HEIGHT))
        return True

    def inserted(self, frame):
        if self.reference is None:
            raise RuntimeError('empty tray not calibrated')
        metrics = frame_metrics(frame)
        return (difference(self.reference, frame) >= self.detection_threshold and
                15 < metrics['brightness'] < 240 and metrics['edge_strength'] > 3)


class Webcam:
    def __init__(self, device, *, enabled=False, rotation=0, roi='0,0,1,1',
                 width=3840, height=2160, fps=15, input_format='mjpeg'):
        self.device = device
        self.enabled = enabled
        if rotation not in (0, 180):
            raise ValueError('unsupported camera rotation')
        x1, y1, x2, y2 = (float(x) for x in roi.split(','))
        if not 0 <= x1 < x2 <= 1 or not 0 <= y1 < y2 <= 1:
            raise ValueError('invalid camera region')
        if (type(width) is not int or type(height) is not int or type(fps) is not int or
                not 640 <= width <= 4096 or not 480 <= height <= 2160 or
                width % 2 or height % 2 or not 1 <= fps <= 30 or
                input_format not in ('mjpeg', 'yuyv422')):
            raise ValueError('invalid explicit webcam capture format')
        self.rotation, self.roi = rotation, (x1, y1, x2, y2)
        self.width, self.height, self.fps, self.input_format = width, height, fps, input_format

    async def capture(self, *, with_original=False):
        if not self.enabled:
            raise PermissionError('camera unavailable until verified exclusive ownership')
        if not Path(self.device).is_char_device():
            raise ValueError('configured camera is not a video device')
        process = await asyncio.create_subprocess_exec('ffmpeg', '-hide_banner', '-loglevel', 'error',
            '-f', 'v4l2', '-input_format', self.input_format, '-video_size',
            f'{self.width}x{self.height}', '-framerate', str(self.fps),
            '-i', self.device, '-frames:v', '1', '-q:v', '2', '-f', 'mjpeg', 'pipe:1',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
        try:
            frame, _ = await asyncio.wait_for(process.communicate(), timeout=15)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            raise
        if process.returncode != 0 or not 500 <= len(frame) <= 8 * 1024 * 1024 or not (
                 frame.startswith(b'\xff\xd8') and frame.endswith(b'\xff\xd9')):
            raise ValueError('camera failed to return a usable JPEG')
        original = frame if with_original else None
        x1, y1, x2, y2 = self.roi
        if self.rotation or self.roi != (0.0, 0.0, 1.0, 1.0):
            transform = ('hflip,vflip,' if self.rotation == 180 else '') + (
                f'crop=iw*{x2-x1}:ih*{y2-y1}:iw*{x1}:ih*{y1},scale=1280:-2')
            converted = await asyncio.create_subprocess_exec('ffmpeg', '-hide_banner', '-loglevel', 'error',
                '-i', 'pipe:0', '-vf', transform, '-frames:v', '1', '-f', 'mjpeg', 'pipe:1',
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
            try:
                transformed, _ = await asyncio.wait_for(converted.communicate(frame), timeout=10)
            except BaseException:
                try:
                    os.killpg(converted.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await converted.wait()
                raise
            if converted.returncode != 0 or not 500 <= len(transformed) <= 8 * 1024 * 1024 or not (
                    transformed.startswith(b'\xff\xd8') and transformed.endswith(b'\xff\xd9')):
                raise ValueError('camera region preprocessing failed')
            frame = transformed
        convert = await asyncio.create_subprocess_exec('ffmpeg', '-hide_banner', '-loglevel', 'error',
             '-i', 'pipe:0', '-vf', 'scale=64:64,format=gray', '-frames:v', '1',
            '-f', 'rawvideo', 'pipe:1', stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
        try:
            gray, _ = await asyncio.wait_for(convert.communicate(frame), timeout=10)
        except BaseException:
            try:
                os.killpg(convert.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await convert.wait()
            raise
        if convert.returncode != 0 or len(gray) != WIDTH * HEIGHT:
            raise ValueError('unable to analyze webcam frame')
        return (frame, gray, original) if with_original else (frame, gray)

    @staticmethod
    def save(snapshot, folder, name):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        if not re.fullmatch(r'disc-[a-zA-Z0-9_-]+\.jpg', name):
            raise ValueError('invalid snapshot name')
        path = folder / name
        with path.open('xb') as handle:
            handle.write(snapshot)
            handle.flush()
            os.fsync(handle.fileno())
        return path
