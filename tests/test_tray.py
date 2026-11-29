import unittest
from unittest.mock import patch
from uarm.tray import TrayCycle, LinuxTrayReader, TrayTransitionError


class TrayTests(unittest.TestCase):
    def test_commands_require_confirmed_status_and_never_repeat(self):
        reader = LinuxTrayReader('/dev/fixture')
        status = [2]
        commands = []
        def ioctl(fd, opcode, arg):
            if opcode == 0x5326:
                return status[0]
            commands.append(opcode)
            status[0] = 4 if opcode == 0x5319 else 2
            return 0
        with patch('uarm.tray.os.open', return_value=42), patch('uarm.tray.os.close'), \
             patch('uarm.tray.fcntl.ioctl', side_effect=ioctl):
            self.assertEqual(reader.command('close')['previous_status'], 2)
            with self.assertRaises(ValueError): reader.command('close')
            self.assertEqual(reader.command('open')['previous_status'], 4)
            with self.assertRaises(ValueError): reader.command('open')
            with self.assertRaises(ValueError): reader.command('unknown')
        self.assertEqual(commands, [0x5319, 0x5309])

    def test_open_command_requires_observed_open_after_fd_closes(self):
        reader = LinuxTrayReader('/dev/fixture')
        values = iter([4, 4, 4, 2])
        commands = []
        def ioctl(fd, opcode, arg):
            if opcode == 0x5326: return next(values)
            commands.append(opcode)
            return 0
        with patch('uarm.tray.os.open', return_value=42), patch('uarm.tray.os.close') as close, \
             patch('uarm.tray.fcntl.ioctl', side_effect=ioctl), patch('uarm.tray.time.sleep'):
            result = reader.command('open', timeout=1, interval=.1)
        self.assertEqual(result['observed_status'], 2)
        self.assertTrue(result['physically_confirmed'])
        self.assertEqual(commands, [0x5309])
        self.assertGreaterEqual(close.call_count, 4)

    def test_successful_ioctl_with_closed_tray_is_not_success(self):
        reader = LinuxTrayReader('/dev/fixture')
        def ioctl(fd, opcode, arg): return 4 if opcode == 0x5326 else 0
        with patch('uarm.tray.os.open', return_value=42), patch('uarm.tray.os.close'), \
             patch('uarm.tray.fcntl.ioctl', side_effect=ioctl), \
             patch('uarm.tray.time.monotonic', side_effect=[0, 1]), patch('uarm.tray.time.sleep'):
            with self.assertRaises(TrayTransitionError) as error:
                reader.command('open', timeout=.5)
        self.assertEqual(error.exception.observed_status, 4)
        self.assertIn('not reach expected', str(error.exception))

    def close_with(self, statuses):
        """Run a close against a fake clock; statuses(t) is the drive status."""
        reader = LinuxTrayReader('/dev/fixture')
        clock, closed = [0.0], []
        def ioctl(fd, opcode, arg):
            if opcode == 0x5326:
                return statuses(clock[0]) if closed else 2
            closed.append(opcode)
            return 0
        def sleep(seconds):
            clock[0] += seconds
        with patch('uarm.tray.os.open', return_value=42), patch('uarm.tray.os.close'), \
             patch('uarm.tray.fcntl.ioctl', side_effect=ioctl), \
             patch('uarm.tray.time.monotonic', side_effect=lambda: clock[0]), \
             patch('uarm.tray.time.sleep', side_effect=sleep):
            try:
                return reader.command('close'), clock[0], closed
            except TrayTransitionError as exc:
                return exc, clock[0], closed

    def test_close_waits_while_the_disc_spins_up(self):
        result, elapsed, closed = self.close_with(lambda t: 3 if t < 15 else 4)
        self.assertEqual(result['observed_status'], 4)
        self.assertGreaterEqual(elapsed, 15)
        self.assertEqual(closed, [0x5319])

    def test_close_fails_after_bounded_spin_up_or_if_tray_never_moves(self):
        result, elapsed, _ = self.close_with(lambda t: 3)
        self.assertEqual(result.observed_status, 3)
        self.assertAlmostEqual(elapsed, 45, delta=1)
        result, elapsed, _ = self.close_with(lambda t: 2)
        self.assertEqual(result.observed_status, 2)
        self.assertAlmostEqual(elapsed, 4, delta=1)

    def test_failed_ioctl_never_claims_open(self):
        reader = LinuxTrayReader('/dev/fixture')
        def ioctl(fd, opcode, arg):
            if opcode == 0x5326: return 4
            raise OSError('device busy')
        with patch('uarm.tray.os.open', return_value=42), patch('uarm.tray.os.close'), \
             patch('uarm.tray.fcntl.ioctl', side_effect=ioctl):
            with self.assertRaisesRegex(OSError, 'busy'): reader.command('open')

    def test_manual_open_requires_transition_and_no_post_rip_retrigger(self):
        values = iter([1] * 3 + [2] * 3 + [1] * 3 + [2] * 3 + [1] * 3 + [2] * 3)
        tray = TrayCycle(lambda: next(values), min_interval=0)
        events = []
        for i in range(3):
            events.append(tray.poll(now=i + 1)['event'])
        self.assertNotIn('manual_empty_open', events)  # No invented initial transition.
        events = [tray.poll(now=i + 4)['event'] for i in range(3)]
        self.assertEqual(events.count('manual_empty_open'), 1)
        tray.captured('cycle-a'); tray.ripping('cycle-a')
        for i in range(3):
            tray.poll(now=i + 7)
        tray.mark_ejected('cycle-a')
        events = [tray.poll(now=i + 10)['event'] for i in range(3)]
        self.assertNotIn('manual_empty_open', events)
        events = [tray.poll(now=i + 13)['event'] for i in range(3)]
        self.assertEqual(events.count('completed_disc_removed'), 1)
        events = [tray.poll(now=i + 16)['event'] for i in range(3)]
        self.assertEqual(events.count('manual_empty_open'), 1)

    def test_unknown_samples_do_not_hide_transition(self):
        values = iter([1, 1, 1, 0, 2, 2, 2])
        tray = TrayCycle(lambda: next(values), min_interval=0)
        events = [tray.poll(now=i + 1)['event'] for i in range(7)]
        self.assertEqual(events.count('manual_empty_open'), 1)


if __name__ == '__main__':
    unittest.main()
