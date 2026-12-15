"""Ported 20998334 capture regressions, using main's single acceptance path."""
import asyncio
import errno
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm.extract import MakeMKV, run_process
from uarm.scan import IncompleteScanError
from uarm.selection import select

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def robot_info():
    lines = ['TCOUNT:8', 'CINFO:1,0,"Blu-ray disc"']
    for source in range(8):
        lines.append(f'MSG:3308,0,3,"File {source//2:05}.mpls (angle {source%2+1}) '
                     f'was added as title #{source}","x","{source//2:05}.mpls","{source}","{source%2+1}"')
    lines += ['MSG:1000,0,0,"diagnostic filler","x"'] * 2300
    for source in range(8):
        lines += [
            f'TINFO:{source},9,0,"0:50:30"',
            f'TINFO:{source},16,0,"{source//2:05}.mpls"',
            f'TINFO:{source},26,0,"{source*2},99,{source*2+1}"',
            f'SINFO:{source},0,1,0,"Video"',
        ]
    lines.append('TINFO:7,999,0,"' + 'x' * 10000 + '"')
    return '\n'.join(lines) + '\n'


class ScanSafeguardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def maker(self, data, *, exit_code=0, suffix=''):
        binary = self.root / ('fake-info' + str(len(list(self.root.iterdir()))))
        binary.write_text('#!' + sys.executable + '\nimport sys\n'
                          f'sys.stdout.buffer.write({data!r}); sys.stdout.flush()\n'
                          + suffix + f'\nsys.exit({exit_code})\n')
        binary.chmod(0o700)
        return MakeMKV(str(binary), enabled=True)

    def test_complete_disk_capture_includes_late_titles_and_long_values(self):
        raw = robot_info().encode()
        work = self.root / 'scan'
        _, titles, messages = asyncio.run(self.maker(raw).scan(0, work))
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertEqual(len(titles), 8)
        self.assertEqual([(t.playlist, t.angle) for t in titles],
                         [(f'{i//2:05}.mpls', i%2+1) for i in range(8)])
        self.assertEqual(titles[7].attributes[999], 'x' * 10000)
        self.assertLessEqual(len(messages), 2000)
        self.assertTrue(all(len(line) <= 8192 for line in messages))
        self.assertEqual(select(titles, 'unknown').selected, tuple(range(8)))
        status = json.loads((work / 'scan-status.json').read_text())
        self.assertEqual(status['status'], 'complete')
        self.assertIs(status['inventory_usable'], True)
        self.assertEqual(status['title_count'], 8)
        self.assertEqual((work / 'scan.txt').stat().st_mode & 0o777, 0o600)

    def test_process_diagnostics_stay_bounded_while_capture_is_full(self):
        raw = robot_info().encode()
        async def exercise():
            path = self.root / 'raw.txt'
            with path.open('wb') as capture:
                result = await run_process([sys.executable, '-c',
                    f'import sys;sys.stdout.buffer.write({raw!r})'], cwd=self.root, capture=capture)
            return path, result
        path, result = asyncio.run(exercise())
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(len(result['lines']), 2000)
        self.assertTrue(all(len(line) <= 8192 for line in result['lines']))

    def test_successful_but_incomplete_capture_never_reaches_selection(self):
        cases = {
            'missing-titles': b'TCOUNT:8\nTINFO:0,9,0,"0:50:30"\n',
            'missing-count': b'TINFO:0,9,0,"0:50:30"\n',
            'conflicting-count': b'TCOUNT:1\nTCOUNT:2\nTINFO:0,9,0,"0:50:30"\n',
            'unterminated': b'TCOUNT:1\nTINFO:0,9,0,"0:50:30"',
            'malformed': b'TCOUNT:1\nTINFO:0,9,0,"unterminated\n',
            'orphan-stream': b'TCOUNT:1\nSINFO:0,0,1,0,"Video"\n',
            'missing-duration': b'TCOUNT:1\nTINFO:0,2,0,"Label"\n',
            'invalid-utf8': b'TCOUNT:1\nTINFO:0,9,0,"\xff"\n',
            'out-of-range': b'TCOUNT:1\nTINFO:1,9,0,"0:50:30"\n',
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                work = self.root / label
                async def pipeline():
                    _, inventory, _ = await self.maker(raw).scan(0, work)
                    return select(inventory, 'unknown')
                with patch(__name__ + '.select') as selection:
                    with self.assertRaisesRegex(IncompleteScanError, 'incomplete MakeMKV scan'):
                        asyncio.run(pipeline())
                    selection.assert_not_called()
                self.assertEqual((work / 'scan.txt').read_bytes(), raw)
                status = json.loads((work / 'scan-status.json').read_text())
                self.assertEqual(status['status'], 'incomplete')
                self.assertIs(status['inventory_usable'], False)

    def test_nonzero_process_preserves_transcript_even_if_count_is_accounted_for(self):
        raw = robot_info().encode()
        work = self.root / 'failed'
        with self.assertRaisesRegex(IncompleteScanError, 'process exited 3'):
            asyncio.run(self.maker(raw, exit_code=3).scan(0, work))
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)

    def test_partial_capture_on_timeout_is_retained_and_unusable(self):
        raw = b'TCOUNT:8\nTINFO:0,9,0,"0:50:30"\n'
        work = self.root / 'timeout'
        maker = self.maker(raw, suffix='import time;time.sleep(5)\n')
        maker.scan_timeout = .15
        with self.assertRaisesRegex(IncompleteScanError, 'incomplete MakeMKV scan'):
            asyncio.run(maker.scan(0, work))
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertEqual(json.loads((work / 'scan-status.json').read_text())['status'], 'incomplete')

    def test_capture_write_failure_preserves_prefix_and_storage_error_class(self):
        raw = robot_info().encode()
        original = run_process
        async def failing_process(*args, capture=None, **kwargs):
            class DiskFull:
                def write(inner, block):
                    capture.write(block[:8])
                    raise OSError(errno.ENOSPC, 'fixture full')
            return await original(*args, capture=DiskFull(), **kwargs)
        work = self.root / 'disk-full'
        with patch('uarm.extract.run_process', failing_process):
            with self.assertRaises(OSError) as caught:
                asyncio.run(self.maker(raw).scan(0, work))
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertIn('incomplete MakeMKV scan', str(caught.exception))
        self.assertEqual((work / 'scan.txt').read_bytes(), raw[:8])
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)

    def test_short_write_is_incomplete_not_a_usable_inventory(self):
        raw = robot_info().encode()
        original = run_process
        async def short_process(*args, capture=None, **kwargs):
            class ShortSink:
                def write(inner, block):
                    return capture.write(block[:3])
            return await original(*args, capture=ShortSink(), **kwargs)
        work = self.root / 'short'
        with patch('uarm.extract.run_process', short_process):
            with self.assertRaises(OSError) as caught:
                asyncio.run(self.maker(raw).scan(0, work))
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertEqual((work / 'scan.txt').read_bytes(), raw[:3])
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)

    def test_raw_fsync_failure_prevents_acceptance_even_with_complete_bytes(self):
        raw = robot_info().encode()
        work = self.root / 'fsync'
        original = os.fsync
        def fail_raw(fd):
            path = work / 'scan.txt'
            if path.exists() and os.fstat(fd).st_ino == path.stat().st_ino:
                raise OSError(errno.EIO, 'fixture fsync failure')
            return original(fd)
        with patch('uarm.extract.os.fsync', fail_raw):
            with self.assertRaises(OSError) as caught:
                asyncio.run(self.maker(raw).scan(0, work))
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)

    def test_complete_status_commit_failure_also_refuses_inventory(self):
        from uarm.runtime import durable_json
        raw = robot_info().encode()
        work = self.root / 'commit'
        def fail_complete(path, value):
            if value['status'] == 'complete':
                raise OSError(errno.ENOSPC, 'fixture status commit failure')
            return durable_json(path, value)
        with patch('uarm.runtime.durable_json', fail_complete):
            with self.assertRaises(OSError):
                asyncio.run(self.maker(raw).scan(0, work))
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)

    def test_cancellation_keeps_partial_capture_and_propagates(self):
        raw = b'TCOUNT:8\n'
        work = self.root / 'cancelled'
        maker = self.maker(raw, suffix='import time;time.sleep(5)\n')
        original = run_process
        async def cancel_after_capture(*args, capture=None, **kwargs):
            class CancelSink:
                def write(inner, block):
                    capture.write(block)
                    raise asyncio.CancelledError
            return await original(*args, capture=CancelSink(), **kwargs)
        with patch('uarm.extract.run_process', cancel_after_capture):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(maker.scan(0, work))
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertEqual(json.loads((work / 'scan-status.json').read_text())['status'], 'incomplete')

    def test_zero_declared_titles_is_a_complete_empty_inventory(self):
        _, titles, _ = asyncio.run(self.maker(b'TCOUNT:0\n').scan(0, self.root / 'empty'))
        self.assertEqual(titles, [])

    def test_missing_announcement_rejected_even_with_consistent_count_and_evicted_message(self):
        raw = (b'TCOUNT:1\nMSG:3307,0,0,"File 00001.mpls was added as title #1"\n'
               + b'MSG:1000,0,0,"filler","x"\n' * 2300
               + b'TINFO:0,9,0,"0:50:30"\n')
        work = self.root / 'missing-announcement'
        async def pipeline():
            _, titles, _ = await self.maker(raw).scan(0, work)
            return select(titles, 'unknown')
        with patch(__name__ + '.select') as selection:
            with self.assertRaisesRegex(IncompleteScanError, 'announced title #1 missing'):
                asyncio.run(pipeline())
            selection.assert_not_called()
        self.assertEqual((work / 'scan.txt').read_bytes(), raw)
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)

    def test_late_angle_declarations_after_diagnostic_limit_reach_selection(self):
        raw = (b'MSG:1000,0,0,"filler","x"\n' * 2300 + robot_info().encode())
        _, titles, messages = asyncio.run(self.maker(raw).scan(0, self.root / 'late-angles'))
        self.assertEqual(select(titles, 'unknown').selected, tuple(range(8)))
        self.assertEqual([t.angle for t in titles], [1, 2] * 4)
        self.assertLessEqual(len(messages), 2000)

    def test_conflicting_angle_announcements_survive_diagnostic_eviction(self):
        raw = (
            b'TCOUNT:1\n'
            b'MSG:3308,0,0,"File 00000.mpls (angle 1) was added as title #0"\n'
            b'MSG:3308,0,0,"File 00000.mpls (angle 2) was added as title #0"\n'
            + b'MSG:1000,0,0,"filler","x"\n' * 2300
            + b'TINFO:0,9,0,"0:50:30"\nTINFO:0,16,0,"00000.mpls"\n')
        work = self.root / 'conflicting-angles'
        with self.assertRaisesRegex(IncompleteScanError, 'announced angle mapping not accounted for'):
            asyncio.run(self.maker(raw).scan(0, work))
        self.assertIs(json.loads((work / 'scan-status.json').read_text())['inventory_usable'], False)
