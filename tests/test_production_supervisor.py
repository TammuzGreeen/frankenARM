"""Synthetic supervisor integration; never qualifies a physical drive or camera."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.benchmark import BenchmarkMode
from uarm.benchmark_runner import run_forever, wait_for_readiness
from uarm.config import load


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class SupervisorIntegrationTests(unittest.TestCase):
    def test_missing_drive_keeps_supervisor_alive_and_exposes_recovery(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            mode = BenchmarkMode(root / 'benchmark')
            config = load(root / '.synthetic-env', environ={
                'UARM_STATE': str(root), 'UARM_DRIVE_SERIAL': 'KLUK3TA3337',
                'UARM_DRIVE': '/dev/sr0', 'UARM_GENERIC': '/dev/sg0'})
            checks = [{'check': 'drive device', 'ok': False,
                       'correction': 'restore designated /dev/sr0'}]
            async def interrupted(_interval):
                state = json.loads((mode.root / 'monitor-status.json').read_text())
                self.assertEqual(state['state'], 'waiting_for_optical_drive')
                self.assertEqual(state['error'], 'Waiting for optical drive')
                self.assertEqual(state['recognition_profile'], 'custom')
                self.assertFalse(state['engram_enabled'])
                self.assertIn('commit', state['software'])
                raise asyncio.CancelledError()
            with (patch('uarm.benchmark_runner.preflight', return_value=checks),
                  patch('uarm.benchmark_runner.resolve_drive', return_value=None),
                  patch('uarm.benchmark_runner.asyncio.sleep', interrupted)):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(wait_for_readiness(mode, config))
            with patch('uarm.benchmark_runner.preflight',
                       return_value=[{'check': 'drive device', 'ok': True,
                                      'correction': ''}]), patch(
                       'uarm.benchmark_runner.resolve_drive', return_value=('/dev/sr3', '/dev/sg6')):
                selected = asyncio.run(wait_for_readiness(mode, config))
                self.assertEqual((selected.drive, selected.generic), ('/dev/sr3', '/dev/sg6'))

    def test_reconnect_resolves_new_paths_in_same_waiting_task(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            mode = BenchmarkMode(root / 'benchmark')
            config = load(root / '.synthetic-env', environ={
                'UARM_STATE': str(root), 'UARM_DRIVE_SERIAL': 'KLUK3TA3337',
                'UARM_DRIVE': '/dev/sr0', 'UARM_GENERIC': '/dev/sg0'})
            async def reconnect(_interval):
                status = json.loads((mode.root / 'monitor-status.json').read_text())
                self.assertEqual(status['state'], 'waiting_for_optical_drive')
            with (patch('uarm.benchmark_runner.resolve_drive',
                        side_effect=[None, ('/dev/sr2', '/dev/sg5')]) as identity,
                  patch('uarm.benchmark_runner.preflight',
                        return_value=[{'check': 'ownership', 'ok': True}]) as preflight,
                  patch('uarm.benchmark_runner.asyncio.sleep', reconnect)):
                selected = asyncio.run(wait_for_readiness(mode, config))
            self.assertEqual((selected.drive, selected.generic), ('/dev/sr2', '/dev/sg5'))
            self.assertEqual(identity.call_count, 2)
            self.assertEqual(preflight.call_args.args[0].drive, '/dev/sr2')

    def test_fresh_calibration_capture_close_and_one_production_cycle(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            mode = BenchmarkMode(root / 'benchmark')
            mode.root.mkdir()
            (mode.root / 'insertions').mkdir()
            (root / 'snapshots').mkdir()
            (root / 'detained').mkdir()
            (root / 'released').mkdir()
            photo = root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
            for file in (photo, photo.with_name(photo.stem + '-second.jpg')):
                file.write_bytes(b'\xff\xd8' + b'x' * 600 + b'\xff\xd9')
            config = load(root / '.synthetic-env', environ={
                'UARM_STATE': str(root), 'UARM_DETENTION_DIR': str(root / 'detained'),
                'UARM_LIBRARY_DIR': str(root / 'released'), 'UARM_DRIVE': '/dev/sr0',
                'UARM_GENERIC': '/dev/sg0', 'UARM_CAMERA': '/dev/video0'})
            events = []

            class Reader:
                def __init__(self, _drive):
                    pass

                def __call__(self):
                    return 4

                def disc_type(self):
                    return 101

                def command(self, action):
                    events.append(action)
                    return {'action': action, 'observed_status': 1}

            class Monitor:
                def __init__(self, _reader, _capture, process, **_kwargs):
                    self.process = process
                    self.gate = SimpleNamespace(photo=photo, known='disc')
                    self.steps = 0

                async def step(self):
                    self.steps += 1
                    if self.steps == 1:
                        return 'open'
                    if self.steps == 2:
                        return 'ready_empty_tray'
                    if self.steps == 3:
                        return 'disc_photo_captured'
                    if self.steps == 4:
                        return await self.process(photo)
                    raise asyncio.CancelledError()

            async def vision(*_args, **_kwargs):
                events.append('vision')
                return [{'error': 'synthetic unavailable'}]

            async def rip(store, _root, **kwargs):
                events.append('rip')
                self.assertEqual(kwargs['mode'], 'production')
                self.assertEqual(kwargs['snapshot'], photo.name)
                self.assertTrue(kwargs['auto_association'])
                cycle = store.create('/dev/sr0', 'movie', {'simulated': False})
                store.state(cycle, 'review')
                return cycle, None

            async def benchmark(*_args, **_kwargs):
                self.fail('production must not enter benchmark extraction')

            with (patch('uarm.benchmark_runner.LinuxTrayReader', Reader),
                  patch('uarm.benchmark_runner.BenchmarkMonitor', Monitor),
                  patch('uarm.benchmark_runner.qualify_drive', lambda *_: None),
                  patch('uarm.benchmark_runner.load_masterlists', lambda *_: {}),
                  patch('uarm.benchmark_runner.two_local', vision),
                  patch('uarm.benchmark_runner.rip_once', rip),
                  patch('uarm.benchmark_runner.run_benchmark', benchmark)):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(run_forever(mode, makemkv='unused', makemkv_settings='unused',
                        ollama='http://127.0.0.1:11434', models=('one', 'two'),
                        engram=None, poll_seconds=0, config=config))
            self.assertEqual(events.count('close'), 1)
            self.assertEqual(events.count('rip'), 1)
            self.assertFalse((mode.root / 'cycle-active.json').exists())
            status = json.loads((mode.root / 'monitor-status.json').read_text())
            self.assertEqual(status['mode'], 'production')
            self.assertEqual(status['state'], 'completed_or_blocked')
            self.assertFalse(status['engram_enabled'])
            self.assertIn('commit', status['software'])
