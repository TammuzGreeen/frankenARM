import asyncio
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from uarm.benchmark_runner import disc_outcome
from uarm.extract import AudioCD, DriveFault, ExtractionError, MakeMKV, ProcessStalled, run_process
from uarm.hardware import QualificationError, set_read_speed
from uarm.real import run_real
from uarm.scan import Title
from uarm.store import Store

CYCLE = 'a' * 32


def script(folder, body):
    path = Path(folder) / 'tool'
    path.write_text('#!/bin/sh\n' + body)
    path.chmod(0o700)
    return str(path)


class ExtractorFaultTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def extract(self, body, **options):
        extractor = MakeMKV(script(self.root, body), enabled=True, home=self.root / 'home', **options)
        return asyncio.run(extractor.extract(0, 1, CYCLE, self.root / 'out'))

    def message(self, kind):
        return ('echo "MSG:2003,0,3,\\"Error \'Scsi error - ' + kind +
                '\' occurred while reading \'x\'\\""\n')

    def test_hardware_error_stops_the_running_reader_at_once(self):
        began = time.monotonic()
        with self.assertRaisesRegex(DriveFault, 'HARDWARE ERROR:TIMEOUT ON LOGICAL UNIT'):
            self.extract(self.message('HARDWARE ERROR:TIMEOUT ON LOGICAL UNIT') + 'exec sleep 60\n')
        self.assertLess(time.monotonic() - began, 20)

    def test_failed_to_open_disc_is_a_drive_fault(self):
        with self.assertRaisesRegex(DriveFault, 'Failed to open disc'):
            self.extract('echo "MSG:5010,0,0,\\"Failed to open disc\\""\nexec sleep 60\n')

    def test_repeated_invalid_field_in_cdb_is_a_drive_fault(self):
        line = self.message('ILLEGAL REQUEST:INVALID FIELD IN CDB')
        with self.assertRaisesRegex(DriveFault, 'INVALID FIELD IN CDB'):
            self.extract(line * 3 + 'exec sleep 60\n')

    def test_medium_error_fails_only_the_title(self):
        with self.assertRaises(ExtractionError) as caught:
            self.extract(self.message('MEDIUM ERROR:L-EC UNCORRECTABLE ERROR'))
        self.assertNotIsInstance(caught.exception, DriveFault)

    def test_vanished_drive_is_a_drive_fault(self):
        with self.assertRaisesRegex(DriveFault, 'disappeared'):
            self.extract('exit 1\n', device=str(self.root / 'sr0'))

    def test_unreachable_child_cannot_block_the_abort_forever(self):
        # Like the root-owned container: outside the killed process group,
        # still holding the output pipe.
        began = time.monotonic()
        with self.assertRaises(ProcessStalled):
            asyncio.run(run_process(['sh', '-c', 'setsid sleep 40 & exec sleep 40'],
                                    cwd=self.root, timeout=30, stall=.3))
        self.assertLess(time.monotonic() - began, 25)

    def test_abort_hook_runs_before_waiting_for_the_child(self):
        pid = self.root / 'pid'
        def stop():
            subprocess.run(['kill', pid.read_text().strip()], check=True)
        began = time.monotonic()
        with self.assertRaises(ProcessStalled):
            asyncio.run(run_process(['sh', '-c', f'setsid sleep 40 & echo $! > {pid}; exec sleep 40'],
                                    cwd=self.root, timeout=30, stall=.5, on_abort=stop))
        self.assertLess(time.monotonic() - began, 6)

    def test_cd_speed_cap_is_passed_to_the_reader(self):
        log = self.root / 'args'
        reader = script(self.root, f'echo "$@" > {log}\nexit 1\n')
        audio = AudioCD('/dev/null', enabled=True, reader=reader, speed=8)
        with self.assertRaises(ExtractionError):
            asyncio.run(audio.extract(1, CYCLE, self.root / 'track'))
        self.assertIn('-S 8 --never-skip 1', log.read_text())

    def test_video_speed_cap_refusal_prevents_reading(self):
        calls = []
        def runner(argv, **_):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 1 if len(calls) > 1 else 0, '', 'no')
        set_read_speed('/dev/sr0', 8, runner=runner)
        self.assertEqual(calls[0], ['eject', '-x', '8', '/dev/sr0'])
        with self.assertRaises(QualificationError):
            set_read_speed('/dev/sr0', 8, runner=runner)


class DiscStopTests(unittest.TestCase):
    def run_disc(self, behaviour, **options):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        calls, ejects = [], []

        class Extractor:
            enabled = True

            async def extract(self, source, cycle, folder, **_):
                calls.append(source)
                await behaviour()

        async def recognize(_):
            return []

        async def eject(cycle):
            ejects.append(cycle)

        with Store(root / 'uarm.db') as store:
            cycle, _ = asyncio.run(run_real(
                store, root, 'music', [Title(i, 100) for i in (1, 2, 3)], Extractor(), recognize,
                drive='/dev/test', on_disc_reads_finished=eject, **options))
            sources = store.sources(cycle)
            evidence = json.loads(store.cycle(cycle)['evidence'])
        self.assertEqual(ejects, [cycle])
        self.assertEqual([row['state'] for row in sources], ['failed'] * 3)
        return calls, sources, evidence

    def run_disc_recovering(self, behaviour, recover):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)

        class Extractor:
            enabled = True

            async def extract(self, source, cycle, folder, **_):
                await behaviour(cycle, source)
                folder = Path(folder)
                folder.mkdir(parents=True)
                path = folder / f'DETAINED_{cycle}_source{source}.flac'
                path.write_bytes(b'x' * 10)
                return path, {'process_exit': 0, 'verified': True, 'bytes': 10, 'duration': 100,
                              'streams': [{'codec_type': 'audio'}]}

        async def recognize(_):
            return []

        with Store(root / 'uarm.db') as store:
            cycle, _ = asyncio.run(run_real(
                store, root, 'music', [Title(i, 100) for i in (1, 2, 3)], Extractor(), recognize,
                drive='/dev/test', recover_drive=recover))
            sources = store.sources(cycle)
            evidence = json.loads(store.cycle(cycle)['evidence'])
        return None, sources, evidence

    def test_drive_fault_skips_remaining_titles_and_warns(self):
        async def fault():
            raise DriveFault('drive reported trouble')
        calls, sources, evidence = self.run_disc(fault)
        self.assertEqual(calls, [1])
        self.assertIn('not read', sources[2]['evidence'])
        reason = disc_outcome(sources, evidence)['reason']
        self.assertTrue(reason.startswith('WARNING: reading stopped'), reason)
        self.assertIn('Remove the disc by hand', reason)

    def test_recovered_drive_retries_only_failed_sources(self):
        reads = []
        async def fault_once(cycle, source):
            reads.append(source)
            if source == 2 and reads.count(2) == 1:
                raise DriveFault('drive reported trouble')
        recovered = []
        async def recover(cycle):
            recovered.append(cycle)
            return True
        calls, sources, evidence = self.run_disc_recovering(fault_once, recover)
        self.assertEqual(reads, [1, 2, 2, 3])
        self.assertEqual([r['state'] for r in sources], ['complete'] * 3)
        self.assertEqual(len(recovered), 1)
        self.assertIsNone(evidence['drive_fault'])
        self.assertIn('trouble', evidence['drive_fault_recovered'])

    def test_unrecovered_drive_keeps_old_stop_behavior(self):
        reads = []
        async def fault_once(cycle, source):
            reads.append(source)
            if source == 2:
                raise DriveFault('drive reported trouble')
        async def recover(cycle):
            return False
        _, sources, evidence = self.run_disc_recovering(fault_once, recover)
        self.assertEqual(reads, [1, 2])
        self.assertEqual([r['state'] for r in sources], ['complete', 'failed', 'failed'])
        self.assertIn('trouble', evidence['drive_fault'])

    def test_ordinary_failure_still_tries_every_title(self):
        async def fail():
            raise ExtractionError('no file')
        calls, _, evidence = self.run_disc(fail)
        self.assertEqual(calls, [1, 2, 3])
        self.assertNotIn('drive_fault', evidence)

    def test_disc_time_limit_cancels_the_read_and_stops(self):
        async def hang():
            await asyncio.sleep(60)
        calls, _, evidence = self.run_disc(hang, read_deadline=time.monotonic() + .5)
        self.assertEqual(calls, [1])
        self.assertIn('time limit', evidence['drive_fault'])


if __name__ == '__main__':
    unittest.main()
