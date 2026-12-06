"""Offline executable fixtures only: no optical device, media or service access."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm.extract import MakeMKV, run_process
from uarm.scan import IncompleteScanError, parse_info
from uarm.selection import select

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def transcript():
    lines = ['TCOUNT:67', 'CINFO:1,0,"Blu-ray disc"']
    # Announcements survive the old cap, but all title records and angle
    # associations are deliberately late (matching the physical failure mode).
    for sid in range(8):
        lines.append(f'MSG:3307,0,0,"File {sid // 2:05}.mpls (angle {sid % 2 + 1}) '
                     f'was added as title #{sid}"')
    lines += ['PRGV:0,1,100'] * 2100
    for sid in range(67):
        lines += [f'TINFO:{sid},9,0,"00:50:00"',
                  f'TINFO:{sid},16,0,"{sid // 2:05}.mpls"',
                  f'TINFO:{sid},26,0,"{sid},100,101"',
                  f'SINFO:{sid},0,1,0,"Video"']
    # Raw output must not inherit the 8,192-character diagnostic line limit.
    lines += ['MSG:fixture,' + 'x' * 9000, 'SINFO:66,0,7,0,"FINAL_RECORD"']
    return ('\r\n'.join(lines) + '\r\n').encode()


class CompleteScanTests(unittest.TestCase):
    def fixture(self, root, data, *, exit_code=0, suffix=''):
        source = root / 'fixture.bin'
        source.write_bytes(data)
        executable = root / 'fake-makemkv'
        executable.write_text(
            '#!' + sys.executable + '\nimport sys,time\n'
            f'sys.stdout.buffer.write(open({str(source)!r},"rb").read())\n'
            'sys.stdout.buffer.flush()\n' + suffix + f'\nsys.exit({exit_code})\n')
        executable.chmod(0o700)
        return MakeMKV(str(executable), enabled=True, scan_timeout=3)

    def test_complete_raw_capture_late_titles_and_angles_and_bounded_diagnostics(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            raw = transcript()
            self.assertGreater(len(raw.splitlines()), 2000)
            maker = self.fixture(root, raw)
            disc, titles, _ = asyncio.run(maker.scan(0, root / 'scan'))
            self.assertEqual((root / 'scan/scan.txt').read_bytes(), raw)
            self.assertEqual(titles[-1].streams[0][7], 'FINAL_RECORD')
            self.assertEqual([t.source_id for t in titles], list(range(67)))
            self.assertEqual([(t.playlist, t.angle) for t in titles[:8]],
                             [(f'{i // 2:05}.mpls', i % 2 + 1) for i in range(8)])
            self.assertEqual(titles[7].segments, (7, 100, 101))
            result = asyncio.run(run_process([maker.executable], cwd=root))
            self.assertEqual(len(result['lines']), 2000)
            self.assertTrue(all(len(line) <= 8192 for line in result['lines']))
            self.assertEqual(disc[1], 'Blu-ray disc')

    def test_incomplete_capture_cannot_reach_selection(self):
        complete = transcript()
        cases = {
            'old-cap': (b'\n'.join(complete.splitlines()[:2000]), 0),
            'nonzero-even-with-complete-output': (complete, 3),
            'missing-count': (b'TINFO:0,9,0,"00:50:00"\n', 0),
            'partial-last-title': (b'TCOUNT:2\nTINFO:0,9,0,"00:50:00"\n'
                                   b'SINFO:1,0,1,0,"Video"\n', 0),
        }
        for name, (raw, exit_code) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=STATE) as tmp:
                root = Path(tmp)
                maker = self.fixture(root, raw, exit_code=exit_code)
                async def capture_then_select():
                    _, titles, _ = await maker.scan(0, root / 'scan')
                    return select(titles)
                with patch(__name__ + '.select') as selection:
                    with self.assertRaisesRegex(IncompleteScanError, 'incomplete MakeMKV scan'):
                        asyncio.run(capture_then_select())
                    selection.assert_not_called()
                self.assertEqual((root / 'scan/scan.txt').read_bytes(), raw)

    def test_stalled_capture_keeps_partial_raw_evidence(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            raw = b'TCOUNT:67\n'
            maker = self.fixture(root, raw, suffix='time.sleep(30)\n')
            maker.scan_timeout = .3
            with self.assertRaisesRegex(IncompleteScanError, 'capture failed'):
                asyncio.run(maker.scan(0, root / 'scan'))
            self.assertEqual((root / 'scan/scan.txt').read_bytes(), raw)

    def test_announced_angle_and_title_must_be_accounted_for(self):
        base = 'TCOUNT:1\nTINFO:0,9,0,"00:50:00"\nTINFO:0,16,0,"00000.mpls"\n'
        for extra in (
            'MSG:0,0,0,"File 00000.mpls (angle 2) was added as title #1"',
            'MSG:0,0,0,"File 00001.mpls (angle 2) was added as title #0"',
            'TCOUNT:1', 'TINFO:bad', 'TCOUNT:-1',
        ):
            with self.subTest(extra=extra):
                with self.assertRaisesRegex(IncompleteScanError, 'no title selection'):
                    parse_info(base + extra + '\n', require_complete=True)

    def test_cancelled_capture_keeps_partial_raw_evidence(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            raw = b'TCOUNT:67\n'
            maker = self.fixture(root, raw, suffix='time.sleep(30)\n')
            async def exercise():
                task = asyncio.create_task(maker.scan(0, root / 'scan'))
                # Wait for the synthetic writer's output, not a physical device.
                for _ in range(100):
                    await asyncio.sleep(.01)
                    path = root / 'scan/scan.txt'
                    if path.exists() and path.read_bytes() == raw:
                        break
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            asyncio.run(exercise())
            self.assertEqual((root / 'scan/scan.txt').read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()
