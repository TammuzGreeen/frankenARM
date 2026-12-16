import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import tempfile

from uarm.runtime import InsertionGate
from uarm.benchmark_runner import TrayMonitor, detect_category, retain_pair

STATE = Path(__file__).resolve().parents[1] / 'state'


class InsertionGateTests(unittest.TestCase):
    def test_two_originals_and_exact_model_inputs_retained_before_close(self):
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            content = b'\xff\xd8' + b'not-real-image-test' * 70 + b'\xff\xd9'
            original = b'\xff\xd8' + b'full-only-test' * 70 + b'\xff\xd9'
            samples = [(b'gray', content, original), (b'gray2', content, original)]
            photo = asyncio.run(retain_pair(folder, samples))
            self.assertEqual(photo.read_bytes(), content)
            self.assertEqual(photo.with_name(photo.stem + '-second.jpg').read_bytes(), content)
            for suffix in ('-full.jpg', '-second-full.jpg'):
                self.assertEqual(photo.with_name(photo.stem + suffix).read_bytes(), original)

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
                         [None, 'waiting_for_disc_ready'])
        self.assertTrue(gate.opened)

    def test_monitor_starts_once_per_reinsertion_and_never_on_restart_closed(self):
        samples = iter((4, 4, 2, 2, 2, 4, 4, 4, 2, 2, 1, 1, 2, 2, 4, 4))
        photos, runs = [], []
        async def capture():
            photos.append('photo')
            return f'photo-{len(photos)}'
        async def process(photo):
            runs.append(photo)
            return {'photo': photo}
        monitor = TrayMonitor(lambda: next(samples), capture, process,
                                   samples=2, interval=100)
        async def exercise():
            return [await monitor.step(now=i) for i in range(16)]
        events = asyncio.run(exercise())
        self.assertEqual([e['photo'] for e in events if isinstance(e, dict)],
                         ['photo-1', 'photo-2'])
        self.assertEqual(len(runs), 2)
        restarted = TrayMonitor(lambda: 4, capture, process, samples=2)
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
        monitor = TrayMonitor(lambda: next(signals), capture, process,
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
        monitor = TrayMonitor(lambda: next(samples), photo, lambda _: None,
            samples=2, sample=sample, require_empty_confirmation=True)
        events = asyncio.run(self._steps(monitor, 5))
        self.assertIn('open', events)
        self.assertIn('awaiting_empty_tray_confirmation', events)
        self.assertFalse(captures)
        monitor.empty_verified = True  # Only the exact-session operator checkpoint does this.
        self.assertIsNone(monitor.baseline.reference)
        asyncio.run(monitor.step(now=6))
        self.assertEqual(captures, ['sample'])

    def test_fresh_opening_calibrates_and_retains_two_stable_frames_without_button(self):
        from uarm.camera import WIDTH, HEIGHT
        empty = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        disc = bytes([140, 200] * (WIDTH * HEIGHT // 2))
        frames = iter([(empty, b'empty-crop', b'empty-full')] * 3 +
                      [(disc, b'disc-crop', b'disc-full')] * 19)
        retained, processed = [], []
        async def sample(): return next(frames)
        async def save_pair(pairs):
            retained.extend(pairs)
            return 'two-photos.jpg'
        async def process(photo): processed.append(photo)
        reader = iter([4] * 3 + [2] * 22 + [4] * 3)
        monitor = TrayMonitor(lambda: next(reader), lambda: None, process,
            samples=2, sample=sample, capture_pair=save_pair)
        async def exercise():
            return [await monitor.step(now=i) for i in range(28)]
        events = asyncio.run(exercise())
        self.assertIn('ready_empty_tray', events)
        self.assertIn('disc_photo_captured', events)
        self.assertEqual(retained, [(disc, b'disc-crop', b'disc-full')] * 2)
        self.assertEqual(processed, ['two-photos.jpg'])

    def test_ten_calibration_frames_must_all_be_stable(self):
        from uarm.camera import WIDTH, HEIGHT
        a = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        b = bytes([110, 170] * (WIDTH * HEIGHT // 2))
        frames = iter([a] * 9 + [b] * 12)
        async def sample(): return next(frames), b'crop', b'original'
        async def save_pair(_): raise AssertionError('no disc present')
        signals = iter([4, 4, 2, 2] + [2] * 19)
        monitor = TrayMonitor(lambda: next(signals), lambda: None, lambda _: None,
            samples=2, sample=sample, capture_pair=save_pair, calibration_samples=10)
        events = asyncio.run(self._steps(monitor, 23))
        self.assertEqual(events.count('ready_empty_tray'), 1)
        self.assertIsNotNone(monitor.baseline.reference)

    def test_unstable_disc_frame_discards_previous_pair_candidate(self):
        from uarm.camera import WIDTH, HEIGHT
        empty = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        disc = bytes([140, 200] * (WIDTH * HEIGHT // 2))
        jitter = bytes([170, 230] * (WIDTH * HEIGHT // 2))
        frames = iter([empty] * 3 + [disc] * 12 + [jitter] + [disc] * 16)
        retained = []
        async def sample():
            gray = next(frames)
            return gray, b'crop', b'original'
        async def save_pair(pairs):
            retained.extend(pairs)
            return 'new-streak.jpg'
        signals = iter([4, 4, 2, 2] + [2] * 32)
        monitor = TrayMonitor(lambda: next(signals), lambda: None, lambda _: None,
            samples=2, sample=sample, capture_pair=save_pair)
        events = asyncio.run(self._steps(monitor, 36))
        self.assertEqual(events.count('disc_photo_captured'), 1)
        self.assertEqual(len(retained), 2)

    def test_shared_opencv_metrics_calibrate_empty_and_choose_two_best_stable_frames(self):
        from uarm.camera import WIDTH, HEIGHT
        empty = bytes([100] * (WIDTH * HEIGHT))
        disc = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        readings = []
        for _ in range(10):
            readings.append((empty,b'empty',b'empty-jpeg',
                {'usable':True,'sharpness':30.,'motion_view':bytes([100]*16000)}))
        for i in range(17):
            readings.append((disc,b'crop'+bytes([i]),b'original'+bytes([i]),
                {'usable':True,'sharpness':24. + (50 if i==12 else 40 if i==15 else i/10),
                 'motion_view':bytes([130]*16000)}))
        stream = iter(readings)
        retained=[]
        async def sample():return next(stream)
        async def save_pair(rows):
            retained.extend(rows)
            return 'shared-pair.jpg'
        signals=iter([4,4,2,2]+[2]*27)
        monitor=TrayMonitor(lambda:next(signals),lambda:None,lambda _:None,
            samples=2,sample=sample,capture_pair=save_pair,calibration_samples=10)
        events=asyncio.run(self._steps(monitor,31))
        self.assertIn('ready_empty_tray',events)
        self.assertEqual(monitor.baseline_sharpness,30.)
        self.assertEqual(events.count('disc_photo_captured'),1)
        self.assertEqual(len(retained),2)
        self.assertEqual({sample[2] for sample in retained},
                         {b'original'+bytes([12]), b'original'+bytes([15])})

    def _focus_run(self, fine_values):
        from uarm.camera import WIDTH, HEIGHT
        empty = bytes([100] * (WIDTH * HEIGHT))
        disc = bytes([70, 130] * (WIDTH * HEIGHT // 2))
        readings = [(empty, b'empty', b'empty-jpeg',
                     {'usable': True, 'sharpness': 30., 'motion_view': bytes([100]*16000)})
                    for _ in range(10)]
        for i, fine in enumerate(fine_values):
            readings.append((disc, b'crop'+bytes([i]), b'original'+bytes([i]),
                             {'usable': True, 'sharpness': 30., 'label_sharpness': fine,
                              'motion_view': bytes([130]*16000)}))
        stream = iter(readings)
        retained = []
        async def sample():
            return next(stream)
        async def save_pair(rows):
            retained.extend(rows)
            return 'pair.jpg'
        signals = iter([4, 4, 2, 2] + [2] * (len(readings) + 5))
        monitor = TrayMonitor(lambda: next(signals), lambda: None, lambda _: None, samples=2,
                              sample=sample, capture_pair=save_pair, calibration_samples=10)
        events = asyncio.run(self._steps(monitor, 4 + len(readings) - 1))
        return events, retained

    def test_pair_prefers_highest_label_sharpness(self):
        fine = [100.] * 17
        fine[12], fine[15] = 150., 140.
        events, retained = self._focus_run(fine)
        self.assertEqual(events.count('disc_photo_captured'), 1)
        self.assertEqual({sample[2] for sample in retained},
                         {b'original'+bytes([12]), b'original'+bytes([15])})

    def test_soft_frames_in_streak_are_retaken_not_retained(self):
        fine = [100.] * 17
        fine[13] = 20.  # autofocus hunting: far softer than the streak's best
        events, retained = self._focus_run(fine)
        self.assertNotIn('disc_photo_captured', events)
        self.assertEqual(retained, [])

    def test_sparse_label_change_fraction_detects_disc_without_high_whole_scene_difference(self):
        from uarm.camera import WIDTH, HEIGHT
        empty=bytes([100]*(WIDTH*HEIGHT))
        view=bytes([140]*2240+[100]*(16000-2240))  # 14% changed, only 64x64 grayscale remains sparse
        frames=iter([(empty,b'empty',b'original',
            {'usable':True,'sharpness':35.,'motion_view':bytes([100]*16000)})]*3+
            [(empty,b'sparse',b'native',
              {'usable':True,'sharpness':26.,'motion_view':view})]*17)
        captured=[]
        async def sample():return next(frames)
        async def save(rows):captured.extend(rows);return 'sparse.jpg'
        monitor=TrayMonitor(lambda:next(signals),lambda:None,lambda _:None,
            sample=sample,capture_pair=save,samples=2,calibration_samples=3)
        signals=iter([4,4,2,2]+[2]*20)
        events=asyncio.run(self._steps(monitor,24))
        self.assertIn('disc_photo_captured',events)
        self.assertEqual(len(captured),2)
        self.assertGreater(captured[0][3]['change_fraction'],.12)

    def test_already_open_startup_waits_for_close_and_fresh_opening(self):
        from uarm.runtime import InsertionGate
        gate = InsertionGate(samples=2, require_fresh_opening=True)
        self.assertEqual([gate.poll(raw) for raw in (2, 2, 2)], [None, None, None])
        self.assertFalse(gate.opened)
        self.assertEqual([gate.poll(raw) for raw in (4, 4, 2, 2)],
                         [None, None, None, None])  # Reopening a closed disc is not empty.
        self.assertEqual([gate.poll(raw) for raw in (1, 1, 2, 2)],
                         [None, None, None, 'open'])

    def test_post_eject_open_never_calibrates_until_disc_removed_and_empty_closed(self):
        gate = InsertionGate(samples=2, require_fresh_opening=True)
        self.assertEqual([gate.poll(raw) for raw in (1, 1, 2, 2)][-1], 'open')
        gate.photo = 'captured.jpg'
        self.assertEqual([gate.poll(raw) for raw in (4, 4)][-1], 'inserted')
        self.assertEqual([gate.poll(raw) for raw in (2, 2)][-1], 'post_rip_open')
        self.assertFalse(gate.opened)
        self.assertTrue(gate.await_empty_return)
        # A disc left in the tray and reclosed cannot qualify the next opening.
        self.assertEqual([gate.poll(raw) for raw in (4, 4, 2, 2)][-1], 'post_rip_open')
        self.assertTrue(gate.await_empty_return)
        self.assertEqual([gate.poll(raw) for raw in (1, 1, 2, 2)][-1], 'open')
        self.assertFalse(gate.await_empty_return)

    def test_monitor_never_samples_post_eject_disc_as_empty(self):
        from uarm.camera import WIDTH, HEIGHT
        samples = []
        async def sample():
            samples.append(True)
            return bytes([100] * (WIDTH * HEIGHT))
        signals = iter([2, 2, 2, 1, 1, 2, 2])
        monitor = TrayMonitor(lambda: next(signals), lambda: None,
                                   lambda _: None, samples=2, sample=sample,
                                   require_fresh_opening=True)
        for raw in (1, 1, 2, 2):
            monitor.gate.poll(raw)
        monitor.gate.photo = 'captured.jpg'
        for raw in (4, 4):
            monitor.gate.poll(raw)
        monitor.baseline.reference = bytes([100] * (WIDTH * HEIGHT))
        events = asyncio.run(self._steps(monitor, 3))
        self.assertEqual(events, [None, 'post_rip_open', None])
        self.assertEqual(samples, [])
        self.assertIsNone(monitor.baseline.reference)
        events = asyncio.run(self._steps(monitor, 4))
        self.assertIn('open', events)
        self.assertEqual(len(samples), 1)

    def test_delayed_disc_ready_does_not_lose_captured_photo_or_repeat_cycle(self):
        from uarm.runtime import InsertionGate
        gate = InsertionGate(samples=2)
        self.assertEqual([gate.poll(raw) for raw in (4, 4, 2, 2)][-1], 'open')
        gate.photo = 'retained-photo.jpg'
        self.assertEqual([gate.poll(raw) for raw in (1, 1)][-1], 'waiting_for_disc_ready')
        self.assertEqual(gate.photo, 'retained-photo.jpg')
        self.assertEqual([gate.poll(raw) for raw in (4, 4)][-1], 'inserted')
        self.assertFalse(gate.opened)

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
        monitor = TrayMonitor(lambda: next(signals), capture, process,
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
        monitor = TrayMonitor(lambda: next(signals), capture, process,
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
        monitor = TrayMonitor(lambda: next(signals), capture, process,
                                   samples=3, sample=sample)
        async def exercise():
            return [await monitor.step(now=i) for i in range(10)]
        asyncio.run(exercise())
        self.assertEqual(calls[-1], 'open-disc.jpg')
