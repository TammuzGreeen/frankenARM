import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from uarm.benchmark import durable_json
from uarm.supervision import await_continue, continue_run, inspect, process_start

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class SupervisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.temp.name)
        self.run_id = 'a' * 32
        self.pending = self.root / 'insertions' / (self.run_id + '.json')
        durable_json(self.pending, {'run_id': self.run_id, 'photo': 'disc-' + 'b' * 32 + '.jpg',
            'session': 'session-fixture', 'supervisor_pid': os.getpid(),
            'supervisor_start': process_start(os.getpid()),
            'state': 'awaiting_operator'})

    def tearDown(self):
        self.temp.cleanup()

    def test_approval_is_explicit_exactly_once_and_disc_must_remain_ready(self):
        async def scenario():
            task = asyncio.create_task(await_continue(self.root, self.run_id,
                reader=lambda: 4, enabled=lambda: True, interval=.01))
            await asyncio.sleep(.02)
            self.assertFalse(task.done())
            self.assertTrue(continue_run(self.root, self.run_id)['approved'])
            with self.assertRaises(ValueError):
                continue_run(self.root, self.run_id)
            self.assertTrue(await task)
        asyncio.run(scenario())
        self.assertEqual(inspect(self.root, self.run_id)['state'], 'approved')

    def test_disc_removed_or_stale_approval_never_continues(self):
        continue_run(self.root, self.run_id)
        async def removed():
            with self.assertRaisesRegex(ValueError, 'disc no longer ready'):
                await await_continue(self.root, self.run_id, reader=lambda: 1,
                                     enabled=lambda: True, interval=.01)
        asyncio.run(removed())
        self.assertEqual(inspect(self.root, self.run_id)['state'], 'blocked')

    def test_wrong_session_and_path_rejected(self):
        with self.assertRaises(ValueError):
            continue_run(self.root, '../wrong')
        approval = self.pending.with_suffix('.continue.json')
        durable_json(approval, {'run_id': self.run_id, 'session': 'old-session',
                                'photo_disc_confirmed': True})
        async def wrong():
            with self.assertRaisesRegex(ValueError, 'does not match'):
                await await_continue(self.root, self.run_id, reader=lambda: 4,
                                     enabled=lambda: True, interval=.01)
        asyncio.run(wrong())

    def test_stale_supervisor_birth_tick_rejected(self):
        record = inspect(self.root, self.run_id)
        durable_json(self.pending, {**record, 'supervisor_start': 'old-process'})
        with self.assertRaisesRegex(ValueError, 'supervisor no longer running'):
            continue_run(self.root, self.run_id)
