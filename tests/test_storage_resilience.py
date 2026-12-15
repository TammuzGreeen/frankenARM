"""Disk-full and SQLite I/O errors report a state and never exit the supervisor."""
import asyncio
import errno
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.benchmark_runner import run_forever, wait_for_readiness
from uarm.config import load
from uarm.runtime import free_space_report, is_storage_error

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def make_config(root):
    for name in ('detained', 'released'):
        (root / name).mkdir(exist_ok=True)
    return load(root / '.synthetic-env', environ={
        'UARM_STATE': str(root), 'UARM_DETENTION_DIR': str(root / 'detained'),
        'UARM_LIBRARY_DIR': str(root / 'released'), 'UARM_DRIVE': '/dev/sr0',
        'UARM_GENERIC': '/dev/sg0', 'UARM_CAMERA': '/dev/video0'})


class StorageResilienceTests(unittest.TestCase):
    def test_classification(self):
        self.assertTrue(is_storage_error(OSError(errno.ENOSPC, 'No space left on device')))
        self.assertTrue(is_storage_error(sqlite3.OperationalError('disk I/O error')))
        self.assertFalse(is_storage_error(FileNotFoundError(errno.ENOENT, 'missing')))
        self.assertFalse(is_storage_error(ValueError('x')))

    def test_free_space_report_never_raises(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            report = free_space_report(a=temporary, b=Path(temporary) / 'missing' / 'deeper')
            self.assertGreater(report['a'], 0)
            self.assertGreater(report['b'], 0)

    def test_readiness_survives_enospc_and_sqlite_errors_then_resumes(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            config = make_config(root)
            failures = [OSError(errno.ENOSPC, 'No space left on device'),
                        sqlite3.OperationalError('disk I/O error')]
            seen = []
            def process(*_args):
                if failures:
                    raise failures.pop(0)
            async def sleep(_interval):
                seen.append(json.loads((root / 'runtime' / 'monitor-status.json').read_text()))
            with (patch('uarm.manual.process_requests', process),
                  patch('uarm.benchmark_runner.resolve_drive', return_value=('/dev/sr1', '/dev/sg1')),
                  patch('uarm.benchmark_runner.preflight', return_value=[{'check': 'x', 'ok': True}]),
                  patch('uarm.benchmark_runner.asyncio.sleep', sleep)):
                selected = asyncio.run(wait_for_readiness(config))
            self.assertEqual(selected.drive, '/dev/sr1')
            self.assertEqual([s['state'] for s in seen], ['storage_unavailable'] * 2)
            self.assertIn('No space left', seen[0]['error'])
            self.assertEqual(set(seen[0]['free_bytes']), {'state', 'detention', 'release'})
            self.assertGreater(seen[0]['free_bytes']['detention'], 0)

    def test_monitor_loop_survives_storage_error_and_resumes(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            root = Path(temporary)
            config = make_config(root)
            calls, states = [], []
            def process(*_args):
                calls.append(1)
                if len(calls) == 1:
                    raise OSError(errno.ENOSPC, 'No space left on device')
            class Monitor:
                def __init__(self, *_a, **_k):
                    self.gate = SimpleNamespace(photo=None, known='x')
                async def step(self):
                    states.append(json.loads(
                        (root / 'runtime' / 'monitor-status.json').read_text())['state'])
                    raise asyncio.CancelledError()
            with (patch('uarm.manual.process_requests', process),
                  patch('uarm.benchmark_runner.LinuxTrayReader', lambda _d: None),
                  patch('uarm.benchmark_runner.TrayMonitor', Monitor),
                  patch('uarm.benchmark_runner.qualify_drive', lambda *_: None),
                  patch('uarm.benchmark_runner.load_masterlists', lambda *_: {})):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(run_forever(makemkv='u', makemkv_settings='u',
                        ollama='http://127.0.0.1:11434', models=('one', 'two'),
                        engram=None, poll_seconds=0, config=config))
            self.assertEqual(len(calls), 2)  # The loop retried after the error cleared.
            self.assertEqual(states, ['storage_unavailable'])


if __name__ == '__main__':
    unittest.main()
