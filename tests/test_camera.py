import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm.camera import Baseline, Webcam, WIDTH, HEIGHT

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class CameraTests(unittest.TestCase):
    def test_calibration_disc_detection_and_reset_error(self):
        empty = bytes([90] * (WIDTH * HEIGHT))
        disc = bytes([20 if (i // WIDTH + i % WIDTH) % 2 else 200
                      for i in range(WIDTH * HEIGHT)])
        baseline = Baseline()
        baseline.calibrate([empty] * 3)
        self.assertFalse(baseline.inserted(empty))
        self.assertTrue(baseline.inserted(disc))
        with self.assertRaises(ValueError):
            baseline.calibrate([empty, disc, empty])

    def test_camera_disabled_and_exclusive_snapshot(self):
        with self.assertRaises(PermissionError):
            asyncio.run(Webcam('/dev/video0').capture())
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            path = Webcam.save(b'fake-jpeg', tmp, 'disc-1.jpg')
            with self.assertRaises(FileExistsError):
                Webcam.save(b'replacement', tmp, 'disc-1.jpg')
            with self.assertRaises(ValueError):
                Webcam.save(b'unsafe', tmp, 'disc-../escape.jpg')
            self.assertEqual(path.read_bytes(), b'fake-jpeg')

    def test_converter_timeout_reaps_child(self):
        class FakeProcess:
            returncode = 0
            pid = 99999999
            def __init__(self, conversion=False):
                self.conversion = conversion
                self.waited = False
            async def communicate(self, *_):
                if self.conversion:
                    raise asyncio.TimeoutError
                return b'\xff\xd8' + b'x' * 600 + b'\xff\xd9', b''
            async def wait(self):
                self.waited = True
        converter = FakeProcess(conversion=True)
        processes = iter([FakeProcess(), converter])
        async def spawn(*args, **_kwargs):
            if '-input_format' in args:
                self.assertEqual(args[args.index('-input_format') + 1], 'mjpeg')
                self.assertEqual(args[args.index('-video_size') + 1], '3840x2160')
                self.assertEqual(args[args.index('-framerate') + 1], '15')
            return next(processes)
        with patch.object(Path, 'is_char_device', return_value=True), \
             patch('uarm.camera.asyncio.create_subprocess_exec', side_effect=spawn), \
             patch('uarm.camera.os.killpg'):
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(Webcam('/dev/video-test', enabled=True).capture())
        self.assertTrue(converter.waited)


if __name__ == '__main__':
    unittest.main()
