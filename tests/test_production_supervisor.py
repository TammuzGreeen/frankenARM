"""Synthetic supervisor integration; never qualifies a physical drive or camera."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.benchmark_runner import run_forever, wait_for_readiness
from uarm.config import load
from uarm.tray import TrayTransitionError


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class SupervisorIntegrationTests(unittest.TestCase):
    def test_missing_drive_keeps_supervisor_alive_and_exposes_recovery(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            config = load(root / '.synthetic-env', environ={
                'UARM_STATE': str(root), 'UARM_DRIVE_SERIAL': 'KLUK3TA3337',
                'UARM_DRIVE': '/dev/sr0', 'UARM_GENERIC': '/dev/sg0'})
            checks = [{'check': 'drive device', 'ok': False,
                       'correction': 'restore designated /dev/sr0'}]
            async def interrupted(_interval):
                state = json.loads((root / 'runtime' / 'monitor-status.json').read_text())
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
                    asyncio.run(wait_for_readiness(config))
            with patch('uarm.benchmark_runner.preflight',
                       return_value=[{'check': 'drive device', 'ok': True,
                                      'correction': ''}]), patch(
                       'uarm.benchmark_runner.resolve_drive', return_value=('/dev/sr3', '/dev/sg6')):
                selected = asyncio.run(wait_for_readiness(config))
                self.assertEqual((selected.drive, selected.generic), ('/dev/sr3', '/dev/sg6'))

    def test_reconnect_resolves_new_paths_in_same_waiting_task(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            config = load(root / '.synthetic-env', environ={
                'UARM_STATE': str(root), 'UARM_DRIVE_SERIAL': 'KLUK3TA3337',
                'UARM_DRIVE': '/dev/sr0', 'UARM_GENERIC': '/dev/sg0'})
            async def reconnect(_interval):
                status = json.loads((root / 'runtime' / 'monitor-status.json').read_text())
                self.assertEqual(status['state'], 'waiting_for_optical_drive')
            with (patch('uarm.benchmark_runner.resolve_drive',
                        side_effect=[None, ('/dev/sr2', '/dev/sg5')]) as identity,
                  patch('uarm.benchmark_runner.preflight',
                        return_value=[{'check': 'ownership', 'ok': True}]) as preflight,
                  patch('uarm.benchmark_runner.asyncio.sleep', reconnect)):
                selected = asyncio.run(wait_for_readiness(config))
            self.assertEqual((selected.drive, selected.generic), ('/dev/sr2', '/dev/sg5'))
            self.assertEqual(identity.call_count, 2)
            self.assertEqual(preflight.call_args.args[0].drive, '/dev/sr2')

    def test_fresh_calibration_capture_close_and_one_production_cycle(self):
        self.run_one_cycle(fail=False)

    def test_failed_cycle_keeps_its_reason_after_later_status_reports(self):
        self.run_one_cycle(fail=True)

    def test_failed_eject_after_a_failed_cycle_asks_for_a_manual_eject(self):
        self.run_one_cycle(fail=True, eject_error=ValueError('optical medium mounted'))

    def test_audio_disc_starts_vision_only_when_the_rip_asks_for_it(self):
        self.run_one_cycle(fail=False, media=100, extra={'UARM_METADATA_PROVIDER': 'musicbrainz'})

    def test_tray_that_cannot_close_waits_for_a_manual_close_and_continues(self):
        seen = {}
        self.run_one_cycle(fail=False, close_error=TrayTransitionError('close', 2, 2), seen=seen)
        self.assertEqual(seen['after_failed_close']['state'], 'tray_manual_close')
        self.assertIn('by hand', seen['after_failed_close']['operator_action'])

    def run_one_cycle(self, *, fail, eject_error=None, media=101, extra=None,
                      close_error=None, seen=None):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            (root / 'snapshots').mkdir()
            (root / 'detained').mkdir()
            (root / 'released').mkdir()
            photo = root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
            for file in (photo, photo.with_name(photo.stem + '-second.jpg')):
                file.write_bytes(b'\xff\xd8' + b'x' * 600 + b'\xff\xd9')
            config = load(root / '.synthetic-env', environ={
                'UARM_STATE': str(root), 'UARM_DETENTION_DIR': str(root / 'detained'),
                'UARM_LIBRARY_DIR': str(root / 'released'), 'UARM_DRIVE': '/dev/sr0',
                'UARM_GENERIC': '/dev/sg0', 'UARM_CAMERA': '/dev/video0', **(extra or {})})
            events, completed, ejects = [], {}, []
            def eject(drive, generic, **_kwargs):
                ejects.append((drive, generic))
                if eject_error:
                    raise eject_error
                return {'action': 'open', 'observed_status': 2}

            class Reader:
                def __init__(self, _drive):
                    pass

                def __call__(self):
                    return 4

                def disc_type(self):
                    return media

                def command(self, action):
                    events.append(action)
                    if close_error:
                        raise close_error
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
                        if close_error:  # The operator pushes the tray in by hand.
                            seen['after_failed_close'] = json.loads(
                                (root / 'runtime' / 'monitor-status.json').read_text())
                        return await self.process(photo)
                    if self.steps == 5:
                        completed.update(json.loads(
                            (root / 'runtime' / 'monitor-status.json').read_text()))
                        return 'post_rip_open'  # Overwrites the cycle status.
                    raise asyncio.CancelledError()

            async def vision(*_args, **_kwargs):
                events.append('vision')
                return [{'error': 'synthetic unavailable'}]

            async def rip(store, _root, **kwargs):
                events.append('rip')
                await asyncio.sleep(.01)  # An eagerly started recognition runs meanwhile.
                self.assertEqual(kwargs['snapshot'], photo.name)
                self.assertTrue(kwargs['auto_association'])
                cycle = store.create('/dev/sr0', 'movie', {'simulated': False,
                    'no_extraction_reason': 'No title was extracted. Title #1 was skipped.'})
                store.state(cycle, 'review')
                if fail:
                    raise ValueError('physical video format unresolved; no ripping attempted.')
                return cycle, None

            with (patch('uarm.benchmark_runner.LinuxTrayReader', Reader),
                  patch('uarm.benchmark_runner.TrayMonitor', Monitor),
                  patch('uarm.benchmark_runner.qualify_drive', lambda *_: None),
                  patch('uarm.benchmark_runner.load_masterlists', lambda *_: {}),
                  patch('uarm.benchmark_runner.two_local', vision),
                  patch('uarm.benchmark_runner.rip_once', rip),
                  patch('uarm.benchmark_runner.eject_scsi', eject)):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(run_forever(makemkv='unused', makemkv_settings='unused',
                        ollama='http://127.0.0.1:11434', models=('one', 'two'),
                        engram=None, poll_seconds=0, config=config))
            self.assertEqual(events.count('close'), 1)
            self.assertEqual(events.count('rip'), 1)
            self.assertEqual('vision' in events, media != 100)
            self.assertFalse((root / 'runtime' / 'cycle-active.json').exists())
            if fail:
                last = json.loads((root / 'runtime' / 'last-disc.json').read_text())
                self.assertEqual(last['outcome'], 'failed')
                self.assertIn('physical video format unresolved', last['reason'])
                self.assertEqual(ejects, [('/dev/sr0', '/dev/sg0')])
                self.assertIn('eject it by hand' if eject_error else 'The disc was ejected.',
                              last['reason'])
                return
            later = json.loads((root / 'runtime' / 'monitor-status.json').read_text())
            self.assertEqual(later['state'], 'awaiting_empty_tray_reset')
            status = completed
            self.assertEqual(status['mode'], 'production')
            self.assertEqual(status['state'], 'completed_or_blocked')
            self.assertEqual(status['outcome'], 'nothing_extracted')
            self.assertEqual(status['rip_phase'], 'failed')  # explicit, not inferred by the UI
            self.assertIn('Title #1 was skipped', status['error'])
            last = json.loads((root / 'runtime' / 'last-disc.json').read_text())
            self.assertEqual((last['outcome'], last['cycle']), ('nothing_extracted', status['cycle']))
            self.assertEqual(last['reason'], status['error'])
            self.assertFalse(status['engram_enabled'])
            self.assertIn('commit', status['software'])
            self.assertEqual(ejects, [])  # The rip itself owns the normal eject.
