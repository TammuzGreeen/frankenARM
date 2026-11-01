import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import tempfile

from uarm.benchmark import InsertionGate
from uarm.benchmark_runner import BenchmarkMonitor, detect_category

STATE = Path(__file__).resolve().parents[1] / 'state'


class InsertionGateTests(unittest.TestCase):
    def test_cddb_toc_never_classifies_a_data_disc_as_audio(self):
        observations = [{'fields': {'category': 'tv'}}, {'fields': {'category': 'tv'}}]
        with tempfile.TemporaryDirectory(dir=STATE) as root:
            with patch('uarm.benchmark_runner.AudioCD') as audio:
                self.assertEqual(asyncio.run(detect_category(root, '/dev/fixture', observations,
                    reader=SimpleNamespace(disc_type=lambda: 101))), 'tv')
                audio.assert_not_called()
                with self.assertRaisesRegex(ValueError, 'optical media type unavailable'):
                    asyncio.run(detect_category(root, '/dev/fixture', observations,
                        reader=SimpleNamespace(disc_type=lambda: 0)))
                audio.assert_not_called()
            class FakeAudio:
                def __init__(self, *args, **kwargs):
                    pass
                async def toc(self, work):
                    return {'track_count': 1}
            with patch('uarm.benchmark_runner.AudioCD', FakeAudio):
                self.assertEqual(asyncio.run(detect_category(root, '/dev/fixture', observations,
                    reader=SimpleNamespace(disc_type=lambda: 100))), 'music')

    def test_stable_open_close_once_and_restart_never_duplicates(self):
        gate = InsertionGate(samples=2)
        self.assertEqual([gate.poll(x) for x in (4, 4, 4)], [None, None, None])
        self.assertEqual([gate.poll(x) for x in (2, 2)], [None, 'open'])
        gate.photo = 'disc-test.jpg'
        self.assertEqual([gate.poll(x) for x in (4, 4, 4)], [None, 'inserted', None])
        restarted = InsertionGate(samples=2)
        self.assertEqual([restarted.poll(x) for x in (4, 4)], [None, None])
        self.assertEqual([restarted.poll(x) for x in (2, 2, 4, 4)],
                         [None, 'open', None, 'closed_without_photo'])

    def test_unknown_samples_do_not_trigger_duplicate(self):
        gate = InsertionGate(samples=2)
        for x in (4, 4, 2, 2):
            gate.poll(x)
        gate.photo = 'disc-test.jpg'
        self.assertEqual([gate.poll(x) for x in (0, 4, 0, 4, 4, 4)],
                         [None, None, None, None, 'inserted', None])

    def test_empty_close_never_starts_run(self):
        gate = InsertionGate(samples=2)
        for raw in (2, 2):
            gate.poll(raw)
        gate.photo = 'captured-while-open.jpg'
        self.assertEqual([gate.poll(raw) for raw in (1, 1)],
                         [None, 'closed_without_photo'])

    def test_monitor_starts_once_per_reinsertion_and_never_on_restart_closed(self):
        samples = iter((4, 4, 2, 2, 2, 4, 4, 4, 2, 2, 4, 4))
        photos, runs = [], []
        async def capture():
            photos.append('photo')
            return f'photo-{len(photos)}'
        async def process(photo):
            runs.append(photo)
            return {'photo': photo}
        monitor = BenchmarkMonitor(lambda: next(samples), capture, process,
                                   samples=2, interval=100)
        async def exercise():
            return [await monitor.step(now=i) for i in range(12)]
        events = asyncio.run(exercise())
        self.assertEqual([e['photo'] for e in events if isinstance(e, dict)],
                         ['photo-1', 'photo-2'])
        self.assertEqual(len(runs), 2)
        restarted = BenchmarkMonitor(lambda: 4, capture, process, samples=2)
        asyncio.run(restarted.step())
        asyncio.run(restarted.step())
        self.assertEqual(len(runs), 2)

    def test_camera_baseline_rejects_open_tray_photo_without_detected_disc(self):
        from uarm.camera import WIDTH, HEIGHT
        signals = iter((2, 2, 2, 2, 2, 4, 4))
        captured, runs = [], []
        async def sample():
            return bytes([100] * (WIDTH * HEIGHT))
        async def capture():
            captured.append(1)
            return 'photo.jpg', await sample()
        async def process(photo):
            runs.append(photo)
        monitor = BenchmarkMonitor(lambda: next(signals), capture, process,
                                   samples=2, sample=sample)
        async def exercise():
            return [await monitor.step(now=i) for i in range(7)]
        events = asyncio.run(exercise())
        self.assertIn('closed_without_photo', events)
        self.assertFalse(captured)
        self.assertFalse(runs)

    def test_restart_with_disc_in_open_tray_never_calibrates_as_empty(self):
        from uarm.camera import WIDTH, HEIGHT
        samples = iter([2] * 6)
        captures = []
        async def sample():
            captures.append('sample')
            return bytes([100] * (WIDTH * HEIGHT))
        async def photo():
            raise AssertionError('no photo before empty confirmation')
        monitor = BenchmarkMonitor(lambda: next(samples), photo, lambda _: None,
            samples=2, sample=sample, require_empty_confirmation=True)
        events = asyncio.run(self._steps(monitor, 5))
        self.assertIn('open', events)
        self.assertIn('awaiting_empty_tray_confirmation', events)
        self.assertFalse(captures)
        monitor.empty_verified = True  # Only the exact-session operator checkpoint does this.
        self.assertIsNone(monitor.baseline.reference)
        asyncio.run(monitor.step(now=6))
        self.assertEqual(captures, ['sample'])

    @staticmethod
    async def _steps(monitor, count):
        return [await monitor.step(now=i) for i in range(count)]

    def test_camera_baseline_accepts_detected_disc_once(self):
        from uarm.camera import WIDTH, HEIGHT
        signals = iter((2, 2, 2, 2, 2, 2, 2, 4, 4, 4))
        empty = bytes([100] * (WIDTH * HEIGHT))
        disc = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        frames = iter((empty, empty, empty, empty, disc, disc))
        runs = []
        async def sample():
            return next(frames)
        async def capture():
            return 'new-disc.jpg', disc
        async def process(photo):
            runs.append(photo)
        monitor = BenchmarkMonitor(lambda: next(signals), capture, process,
                                   samples=2, sample=sample, interval=2)
        async def exercise():
            return [await monitor.step(now=i) for i in range(10)]
        asyncio.run(exercise())
        self.assertEqual(runs, ['new-disc.jpg'])

    def test_disc_requires_stable_frames_before_retaining_one_photo(self):
        from uarm.camera import WIDTH, HEIGHT
        empty = bytes([100] * (WIDTH * HEIGHT))
        disc = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        signals = iter([2] * 9 + [4, 4])
        frames = iter([empty] * 4 + [disc] * 6)
        captures, runs = [], []
        async def sample():
            return next(frames)
        async def capture():
            captures.append(True)
            return 'stable-disc.jpg', disc
        async def process(photo):
            runs.append(photo)
        monitor = BenchmarkMonitor(lambda: next(signals), capture, process,
                                   samples=2, sample=sample, stable_samples=3)
        async def exercise():
            return [await monitor.step(now=i) for i in range(11)]
        events = asyncio.run(exercise())
        self.assertIn('ready_empty_tray', events)
        self.assertIn('disc_detected_settling', events)
        self.assertIn('disc_photo_captured', events)
        self.assertEqual(len(captures), 1)
        self.assertEqual(runs, ['stable-disc.jpg'])

    def test_camera_does_not_resample_closed_tray_before_debounce_finishes(self):
        from uarm.camera import WIDTH, HEIGHT
        empty = bytes([100] * (WIDTH * HEIGHT))
        disc = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        signals = iter([2] * 7 + [4, 4, 4])
        frames = iter([empty] * 3 + [disc] * 3)
        calls = []
        async def sample():
            calls.append('sample')
            return next(frames)
        async def capture():
            return 'open-disc.jpg', disc
        async def process(photo):
            calls.append(photo)
        monitor = BenchmarkMonitor(lambda: next(signals), capture, process,
                                   samples=3, sample=sample)
        async def exercise():
            return [await monitor.step(now=i) for i in range(10)]
        asyncio.run(exercise())
        self.assertEqual(calls[-1], 'open-disc.jpg')
