import unittest
from uarm.tray import TrayCycle


class TrayTests(unittest.TestCase):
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
