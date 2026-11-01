import asyncio
import unittest

from uarm.benchmark import InsertionGate
from uarm.benchmark_runner import BenchmarkMonitor


class InsertionGateTests(unittest.TestCase):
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

    def test_camera_baseline_accepts_detected_disc_once(self):
        from uarm.camera import WIDTH, HEIGHT
        signals = iter((2, 2, 2, 2, 2, 4, 4, 4))
        empty = bytes([100] * (WIDTH * HEIGHT))
        disc = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        frames = iter((empty, empty, empty, empty, disc))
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
            return [await monitor.step(now=i) for i in range(8)]
        asyncio.run(exercise())
        self.assertEqual(runs, ['new-disc.jpg'])
