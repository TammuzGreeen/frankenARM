import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from uarm.extract import (AudioCD, ExtractionError, MakeMKV, audio_inventory, makemkv_scan_command,
                          makemkv_title_command, parse_cd_discid, progress, run_process)

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class ExtractionTests(unittest.TestCase):
    def test_hardware_disabled_by_default(self):
        with self.assertRaises(PermissionError):
            asyncio.run(MakeMKV().scan(0, '/tmp/never-make-a-real-scan'))
        with self.assertRaises(PermissionError):
            asyncio.run(AudioCD('/dev/sr0').toc('/tmp/never-read-toc'))

    def test_commands_preserve_numeric_ids(self):
        self.assertEqual(makemkv_scan_command('mkv', 3)[-2], 'disc:3')
        command = makemkv_title_command('mkv', 2, 14, '/safe')
        self.assertEqual(command[-3:], ['disc:2', '14', '/safe'])
        self.assertNotIn('all', command)
        with self.assertRaises(ValueError):
            makemkv_title_command('mkv', 0, '../evil', '/safe')

    def test_robot_progress(self):
        self.assertEqual(progress('PRGV:10,500,1000')['percent'], 50)
        self.assertIsNone(progress('PRGV:0,0,0'))
        self.assertIsNone(progress('MSG:foo'))

    def test_physical_cd_toc_frame_order(self):
        toc = parse_cd_discid('abcd1234 3 150 15150 30150 602')
        self.assertEqual([t['source_id'] for t in toc['tracks']], [1, 2, 3])
        self.assertEqual(toc['tracks'][0]['duration_frames'], 15000)
        with self.assertRaises(ValueError):
            parse_cd_discid('abcd1234 2 300 150 602')

    def test_audio_inventory_converts_frames_to_seconds(self):
        toc = parse_cd_discid('abcd1234 2 150 15150 302')
        self.assertEqual([t.duration for t in audio_inventory(toc)], [200, 100])
        with self.assertRaises(ValueError):
            audio_inventory({'track_count': 2, 'tracks': toc['tracks'][:1]})

    def test_process_success_error_stall_and_cancel(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            async def check():
                result = await run_process([sys.executable, '-c', 'print("PRGV:1,3,5")'], cwd=tmp)
                self.assertEqual(result['process_exit'], 0)
                with self.assertRaises(ExtractionError):
                    await run_process([sys.executable, '-c', 'exit(4)'], cwd=tmp)
                with self.assertRaises(ExtractionError):
                    await run_process([sys.executable, '-c', 'import time;time.sleep(3)'],
                                      cwd=tmp, timeout=1, stall=.1)
            asyncio.run(check())

    def test_fake_makemkv_scan_and_partial_preserved(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            script = Path(tmp) / 'fake-mkv'
            script.write_text('#!' + sys.executable + '\n'
                'import os,sys\n'
                'if "info" in sys.argv:\n'
                ' print("TINFO:0,9,0,\\"01:30:00\\"")\n'
                'else:\n'
                ' open(os.path.join(sys.argv[-1],"DETAINED_"+os.environ.get("UARM_TEST_ID", "partial")+".mkv"),"wb").write(b"partial")\n'
                ' exit(3)\n')
            script.chmod(0o700)
            async def check():
                maker = MakeMKV(str(script), enabled=True)  # fake executable, no device access
                _, titles, _ = await maker.scan(0, Path(tmp) / 'scan')
                self.assertEqual(titles[0].duration, 5400)
                with self.assertRaises(ExtractionError):
                    await maker.extract(0, 0, 'a' * 32, Path(tmp) / 'output')
                self.assertTrue(list((Path(tmp) / 'output').glob('*.mkv')))
            asyncio.run(check())

    def test_stall_kills_child_process_group(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            pid_file = Path(tmp) / 'child.pid'
            code = ('import subprocess,sys,time; '
                    'p=subprocess.Popen([sys.executable,"-c",'
                    '"import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(30)"]);'
                    f'open({str(pid_file)!r},"w").write(str(p.pid)); time.sleep(30)')
            async def check():
                with self.assertRaises(ExtractionError):
                    await run_process([sys.executable, '-c', code], cwd=tmp, stall=.3, timeout=2)
            asyncio.run(check())
            self.assertTrue(pid_file.exists())
            pid = int(pid_file.read_text())
            stat = Path(f'/proc/{pid}/stat')
            for _ in range(20):
                if not stat.exists() or stat.read_text().split()[2] == 'Z':
                    break
                time.sleep(.05)
            self.assertTrue(not stat.exists() or stat.read_text().split()[2] == 'Z',
                            'child survived process group cancellation')

    def test_successful_leader_with_surviving_helper_is_not_complete(self):
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            pid_file = Path(tmp) / 'child.pid'
            code = ('import subprocess,sys; p=subprocess.Popen([sys.executable,"-c",'
                    '"import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(30)"],'
                    'stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);'
                    f'open({str(pid_file)!r},"w").write(str(p.pid))')
            with self.assertRaises(ExtractionError):
                asyncio.run(run_process([sys.executable, '-c', code], cwd=tmp, stall=2, timeout=4))
            pid = int(pid_file.read_text())
            stat = Path(f'/proc/{pid}/stat')
            for _ in range(20):
                if not stat.exists() or stat.read_text().split()[2] == 'Z':
                    break
                time.sleep(.05)
            self.assertTrue(not stat.exists() or stat.read_text().split()[2] == 'Z')


if __name__ == '__main__':
    unittest.main()
