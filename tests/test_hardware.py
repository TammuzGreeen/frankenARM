import asyncio
import json
import stat
import tempfile
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.extract import parse_cd_discid
from uarm.hardware import (DriveLease, QualificationError, capture_snapshot,
                            checked_snapshot, owner_free, qualify_drive, require_space,
                            require_unmounted, eject_scsi, rip_once, qualify_when_free)
from uarm.benchmark_runner import disc_outcome
from uarm.scan import IncompleteScanError, Title, scan_problems
from uarm.store import Store
from uarm.config import load
from uarm.tray import TrayTransitionError


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class HardwareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        (self.root / 'detention').mkdir()
        (self.root / 'released').mkdir()
        self.config = load(self.root / '.synthetic-env', environ={
            'UARM_STATE': str(self.root), 'UARM_DETENTION_DIR': str(self.root / 'detention'),
            'UARM_LIBRARY_DIR': str(self.root / 'released'), 'UARM_TRAY_AUTO': '0'})

    def tearDown(self):
        self.tmp.cleanup()

    def video_settings(self):
        folder = self.root / 'private'
        folder.mkdir(exist_ok=True)
        settings = folder / 'makemkv-settings.conf'
        settings.write_text('synthetic fixture only')
        settings.chmod(0o600)
        return settings

    def test_lease_rejects_simultaneous_jobs(self):
        with DriveLease(self.root):
            with self.assertRaises(QualificationError):
                with DriveLease(self.root):
                    pass
        with DriveLease(self.root):
            pass

    def test_storage_capacity_fails_before_scanning(self):
        with patch('uarm.hardware.shutil.disk_usage', return_value=SimpleNamespace(free=100)):
            with self.assertRaises(QualificationError):
                require_space(self.root, minimum_bytes=101)

    def test_drive_identity_and_owner_checks_with_fake_nodes(self):
        sysroot = self.root / 'sys'
        device = sysroot / 'sr0' / 'device'
        device.mkdir(parents=True)
        (device / 'sg0').touch()
        # sysfs generic is a symlink to the generic device; no device is opened.
        (device / 'generic').symlink_to('sg0')
        init = self.root / 'comm'
        init.write_text('systemd\n')
        dev = self.root / 'dev'
        dev.mkdir()
        for name in ('sr0', 'sg0'):
            (dev / name).touch()
        original = Path.lstat
        def pretend_node(path):
            info = original(path)
            if path.parent == dev and path.name in ('sr0', 'sg0'):
                mode = stat.S_IFBLK if path.name == 'sr0' else stat.S_IFCHR
                return SimpleNamespace(st_mode=mode)
            return info
        def no_owners(argv, **kwargs):
            self.assertEqual(argv[:2], ['sudo', '-n'])
            return SimpleNamespace(returncode=0 if argv[-1] == 'true' else 1)
        with patch.object(Path, 'lstat', pretend_node):
            self.assertEqual(qualify_drive(dev / 'sr0', dev / 'sg0', root=sysroot,
                             dev_root=dev, pid1=init, fuser=no_owners,
                             processes=lambda: None)['disc_index'], 0)
            with self.assertRaises(QualificationError):
                qualify_drive(dev / 'sr0', dev / 'sg0', root=sysroot, dev_root=dev,
                               pid1=init, fuser=lambda *a, **k: SimpleNamespace(returncode=0),
                               processes=lambda: None)
            (sysroot / 'sr1').mkdir()
            with self.assertRaises(QualificationError):
                qualify_drive(dev / 'sr0', dev / 'sg0', root=sysroot, dev_root=dev,
                              pid1=init, fuser=no_owners, processes=lambda: None)

    def test_privilege_failure_is_not_an_empty_owner_list(self):
        with self.assertRaises(QualificationError):
            owner_free(['/dev/fake'], runner=lambda *a, **k: SimpleNamespace(returncode=1))
        def sudo_denied(argv, **kwargs):
            return (SimpleNamespace(returncode=0) if argv[-1] == 'true' else
                    SimpleNamespace(returncode=1, stderr=b'sudo: not authorized'))
        with self.assertRaises(QualificationError):
            owner_free(['/dev/fake'], runner=sudo_denied)

    def test_eject_mount_check_fails_closed(self):
        call = lambda result: require_unmounted('/dev/sr0', runner=lambda *args, **kw: result)
        call(SimpleNamespace(returncode=1, stdout='', stderr=''))
        with self.assertRaisesRegex(QualificationError, 'mounted'):
            call(SimpleNamespace(returncode=0, stdout='/dev/sr0\n', stderr=''))
        with self.assertRaisesRegex(QualificationError, 'mount check failed'):
            call(SimpleNamespace(returncode=2, stdout='', stderr='permission denied'))

    def test_scsi_eject_checks_owner_mount_and_observed_transition(self):
        steps = []
        def qualify(*args): steps.append('qualified')
        status = iter((4, 4, 4, 2))
        def reader(): return next(status)
        def run(argv, **kwargs):
            if argv[:3] == ['eject', '-i', 'off']:
                steps.append('unlock')
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            self.assertEqual(argv, ['eject', '-s', '-m', '-M', '-v', '/dev/sr0'])
            steps.append('command')
            return SimpleNamespace(returncode=0, stdout='SCSI eject succeeded', stderr='')
        with patch('uarm.hardware.require_unmounted', side_effect=lambda *_: steps.append('unmounted')), \
             patch('uarm.hardware.time.sleep'):
            result = eject_scsi('/dev/sr0', '/dev/sg0', qualify=qualify, runner=run,
                                reader=reader, timeout=1, interval=.1)
        self.assertEqual(steps, ['qualified', 'unmounted', 'unlock', 'command'])
        self.assertTrue(result['physically_confirmed'])
        self.assertEqual(result['observed_status'], 2)

    def test_locked_drive_is_unlocked_and_eject_retried_once(self):
        calls = []
        def run(argv, **kwargs):
            calls.append(argv[1])
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        status = iter((4, 4, 2))  # first eject: tray stays; second: opens
        with patch('uarm.hardware.require_unmounted'), \
             patch('uarm.hardware.time.monotonic', side_effect=[0, 1, 1, 2, 2, 2]), \
             patch('uarm.hardware.time.sleep'):
            result = eject_scsi('/dev/sr0', '/dev/sg0', qualify=lambda *_: None, runner=run,
                                reader=lambda: next(status), timeout=.5)
        self.assertEqual(calls, ['-i', '-s', '-i', '-s'])
        self.assertEqual(result['attempts'], 2)
        self.assertTrue(result['physically_confirmed'])

    def test_still_locked_after_retry_raises_tray_error(self):
        run = lambda *a, **k: SimpleNamespace(returncode=0, stdout='', stderr='')
        with patch('uarm.hardware.require_unmounted'), \
             patch('uarm.hardware.time.monotonic', side_effect=[0, 1, 1, 2]), \
             patch('uarm.hardware.time.sleep'):
            with self.assertRaises(TrayTransitionError):
                eject_scsi('/dev/sr0', '/dev/sg0', qualify=lambda *_: None, runner=run,
                           reader=lambda: 4, timeout=.5)

    def test_recover_drive_unlocks_and_waits_for_ready_disc(self):
        from uarm.hardware import recover_drive
        seen = []
        run = lambda argv, **k: seen.append(argv) or SimpleNamespace(returncode=0, stdout='', stderr='')
        status = iter((5, 4))
        with patch('uarm.hardware.time.sleep'):
            self.assertTrue(recover_drive('/dev/sr0', '/dev/sg0', qualify=lambda *_: None,
                                          runner=run, reader=lambda: next(status)))
        self.assertEqual(seen[0], ['eject', '-i', 'off', '/dev/sr0'])

    def test_scsi_eject_never_submits_when_busy_or_mounted(self):
        def forbidden(*args, **kwargs): self.fail('unsafe eject submitted')
        with self.assertRaisesRegex(QualificationError, 'busy'):
            eject_scsi('/dev/sr0', '/dev/sg0', qualify=lambda *_: (_ for _ in ()).throw(
                QualificationError('device busy')), runner=forbidden)
        with patch('uarm.hardware.require_unmounted', side_effect=QualificationError('mounted')):
            with self.assertRaisesRegex(QualificationError, 'mounted'):
                eject_scsi('/dev/sr0', '/dev/sg0', qualify=lambda *_: None, runner=forbidden)

    def test_scsi_eject_exit_success_without_open_status_is_not_confirmed(self):
        with patch('uarm.hardware.require_unmounted'), \
             patch('uarm.hardware.time.monotonic', side_effect=[0, 1, 1, 2]), patch('uarm.hardware.time.sleep'):
            with self.assertRaises(TrayTransitionError):
                eject_scsi('/dev/sr0', '/dev/sg0', qualify=lambda *_: None,
                    runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout='', stderr=''),
                    reader=lambda: 4, timeout=.5)
        with patch('uarm.hardware.require_unmounted'):
            with self.assertRaisesRegex(QualificationError, 'exit 1'):
                eject_scsi('/dev/sr0', '/dev/sg0', qualify=lambda *_: None,
                    runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout='', stderr='locked'),
                    reader=lambda: 4)

    def test_mock_camera_capture_and_retained_photo_validation(self):
        dev = self.root / 'dev'
        dev.mkdir()
        camera = dev / 'video0'
        camera.touch()
        pid1 = self.root / 'comm'
        pid1.write_text('systemd\n')
        original = Path.lstat
        def pretend_camera(path):
            return (SimpleNamespace(st_mode=stat.S_IFCHR) if path == camera
                    else original(path))
        class FakeWebcam:
            def __init__(self, device, enabled):
                self.asserted = enabled and device == str(camera)
            async def capture(self):
                assert self.asserted
                return b'\xff\xd8' + b'x' * 500 + b'\xff\xd9', bytes(64 * 64)
            @staticmethod
            def save(frame, folder, name):
                folder.mkdir(parents=True)
                path = folder / name
                path.write_bytes(frame)
                return path
        def no_owners(argv, **kwargs):
            return SimpleNamespace(returncode=0 if argv[-1] == 'true' else 1)
        with patch.object(Path, 'lstat', pretend_camera), \
             patch('uarm.hardware.shutil.which', return_value='/mock/ffmpeg'):
            photo = asyncio.run(capture_snapshot(self.root, camera, fuser=no_owners,
                pid1=pid1, webcam=FakeWebcam, dev_root=dev))
        self.assertEqual(checked_snapshot(self.root, photo.name), photo)
        with self.assertRaises(QualificationError):
            checked_snapshot(self.root, '../disc-fake.jpg')
        photo.write_bytes(b'not a jpeg' * 60)
        with self.assertRaises(QualificationError):
            checked_snapshot(self.root, photo.name)

    def test_physical_photo_uses_existing_shared_camera_without_opening_device(self):
        import cv2
        import numpy as np
        import socket
        from uarm.camera import Webcam
        dev = self.root / 'dev'
        dev.mkdir()
        camera = dev / 'video0'
        camera.touch()
        pid1 = self.root / 'comm'
        pid1.write_text('systemd\n')
        real_lstat = Path.lstat
        def pretend_camera(path):
            return SimpleNamespace(st_mode=stat.S_IFCHR) if path == camera else real_lstat(path)
        crop = cv2.imencode('.jpg', np.full((720,1280,3),120,np.uint8))[1].tobytes()
        original = b'\xff\xd8' + b'untouched-native-frame'*60 + b'\xff\xd9'
        inspection = b'\xff\xd8' + b'full-resolution-inspection'*60 + b'\xff\xd9'
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.root / 'camera-preview.sock'))
            with patch.object(Path,'lstat',pretend_camera), \
                 patch('uarm.hardware.shutil.which',return_value='/mock/ffmpeg'), \
                 patch('uarm.camera_client.capture_host_frame',return_value=(
                     original,{'camera_device':str(camera)},inspection,crop)) as receive:
                photo = asyncio.run(capture_snapshot(self.root,camera, pid1=pid1,
                    webcam=Webcam,dev_root=dev, fuser=lambda *_a,**_kw:
                        self.fail('camera must not be opened twice')))
            receive.assert_called_once()
        self.assertEqual(photo.read_bytes(),crop)
        self.assertEqual(photo.with_name(photo.stem+'-full.jpg').read_bytes(),original)
        self.assertEqual(photo.with_name(photo.stem+'-inspection.jpg').read_bytes(),inspection)

    def test_two_photo_models_are_called_but_do_not_auto_publish_unbound_disc(self):
        photo = self.root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
        photo.parent.mkdir()
        photo.write_bytes(b'\xff\xd8' + b'x' * 500 + b'\xff\xd9')
        class FakeMaker:
            enabled = True
            def __init__(self, *a, **k):
                pass
            async def scan(self, disc, scan):
                scan.mkdir(parents=True)
                (scan / 'scan.txt').write_text('fixture')
                return {1: 'Blu-ray disc'}, [Title(2, 7200)], []
            async def extract(self, disc, source, cycle, folder, **kw):
                folder.mkdir(parents=True)
                path = folder / f'DETAINED_{cycle}_source{source}.mkv'
                path.write_bytes(b'fixture')
                return path, {'process_exit': 0, 'verified': True, 'bytes': path.stat().st_size,
                              'duration': 7200, 'streams': [{'codec_type': 'video'}]}
        executable = self.root / 'bin' / 'makemkvcon'
        executable.parent.mkdir()
        (self.root / 'lib').mkdir()
        executable.write_text('fixture')
        executable.chmod(0o700)
        called = []
        async def fake_models(endpoint, models, images, **kwargs):
            called.append((endpoint, models, images))
            return [{'model': model, 'fields': {'category': 'movie', 'title': 'Film'}}
                    for model in models]
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', FakeMaker), \
             patch('uarm.hardware.two_local', fake_models), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/mock/tool'):
            cycle, _ = asyncio.run(rip_once(store, self.root, category='movie',
                drive='/dev/sr0', generic='/dev/sg0', makemkv=str(executable),
                makemkv_settings=self.video_settings(),
                snapshot=photo.name, ollama='http://127.0.0.1:11434', models=('one', 'two'),
                qualify=lambda *_: {'drive':'/dev/sr0', 'generic':'/dev/sg0', 'disc_index':0},
                config=self.config))
            self.assertEqual(called, [('http://127.0.0.1:11434', ('one', 'two'), [photo])])
            self.assertEqual(store.source(cycle, 2)['state'], 'complete')
            self.assertEqual(list((self.root / 'released').iterdir()), [])

    def test_audio_scan_to_detention_uses_seconds_and_serial_tracks(self):
        class FakeCD:
            enabled = True
            active = False
            seen = []
            def __init__(self, device, enabled=False, **kwargs):
                self.device = device
            async def toc(self, path):
                return parse_cd_discid('abcd1234 2 150 15150 302')
            async def extract(self, source, cycle, folder, *, expected_duration):
                if self.active:
                    raise AssertionError('two commands accessed one drive concurrently')
                self.active = True
                try:
                    self.seen.append(expected_duration)
                    folder.mkdir(parents=True, exist_ok=False)
                    out = folder / f'DETAINED_{cycle}_source{source}.flac'
                    out.write_bytes(b'fixture only')
                    await asyncio.sleep(.002)
                    return out, {'verified': True, 'process_exit': 0, 'duration': expected_duration,
                                 'bytes': out.stat().st_size, 'streams': [{'codec_type': 'audio'}]}
                finally:
                    self.active = False
        async def recognize(_):
            return {}
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.AudioCD', FakeCD), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            cycle, _ = asyncio.run(rip_once(store, self.root, category='music',
                drive='/dev/sr0', generic='/dev/sg0', makemkv='', recognize=recognize,
                qualify=lambda *_: {'drive':'/dev/sr0','generic':'/dev/sg0','disc_index':0},
                config=self.config))
            self.assertEqual(FakeCD.seen, [200, 100])
            self.assertNotIn('video_metadata_observations',
                             json.loads(store.cycle(cycle)['evidence']))
            self.assertEqual([s['state'] for s in store.sources(cycle)], ['complete', 'complete'])
            self.assertEqual(store.cycle(cycle)['state'], 'review')

    def test_video_scan_and_title_rip_with_fake_binary(self):
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('fixture only')
        executable.chmod(0o700)
        calls = []
        class FakeMaker:
            enabled = True
            def __init__(self, binary, enabled, library_path, settings_path, **kwargs):
                self.binary = binary
                self.library_path = library_path
            async def scan(self, disc_index, work):
                calls.append('scan')
                work.mkdir(parents=True)
                (work / 'scan.txt').write_text('synthetic fixture')
                return {1: 'Blu-ray disc'}, [Title(7, 7200)], []
            async def extract(self, disc_index, source, cycle, folder, *, on_progress, expected_duration):
                calls.append(('extract', source, expected_duration))
                folder.mkdir(parents=True, exist_ok=False)
                out = folder / f'DETAINED_{cycle}_source{source}.mkv'
                out.write_bytes(b'not a real rip')
                on_progress({'percent': 100})
                return out, {'process_exit': 0, 'verified': True, 'duration': expected_duration,
                             'bytes': out.stat().st_size, 'streams': [{'codec_type': 'video'}]}
        def qualify(*_):
            calls.append('qualified')
            return {'drive': '/dev/sr0', 'generic': '/dev/sg0', 'disc_index': 0}
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', FakeMaker), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            cycle, plan = asyncio.run(rip_once(store, self.root, category='movie',
                drive='/dev/sr0', generic='/dev/sg0', makemkv=str(executable),
                makemkv_settings=self.video_settings(), qualify=qualify, config=self.config))
            self.assertEqual(plan.selected, (7,))
            self.assertEqual(calls, ['qualified', 'scan', 'qualified', ('extract', 7, 7200)])
            report = json.loads(store.cycle(cycle)['evidence'])['video_metadata_observations']
            self.assertEqual(report['cycle_id'], cycle)
            self.assertEqual(report['scan']['disc_attributes'], {'1': 'Blu-ray disc'})
            self.assertEqual(report['recognition']['status'], 'unavailable')
            self.assertEqual(store.source(cycle, 7)['state'], 'complete')
            self.assertEqual(store.cycle(cycle)['state'], 'review')

    def test_incomplete_scan_stops_before_selection_with_durable_reason(self):
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('fixture only; never executed')
        executable.chmod(0o700)
        reason = 'incomplete MakeMKV scan: TCOUNT declares 67 titles but parsed 4 title IDs; no title selection'
        calls = []
        class FakeMaker:
            def __init__(self, *args, **kwargs):
                pass
            async def scan(self, disc_index, work):
                calls.append('scan')
                work.mkdir(parents=True)
                (work / 'scan.txt').write_text('TCOUNT:67\n')
                raise IncompleteScanError(reason)
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', FakeMaker), \
             patch('uarm.hardware.run_real') as selection_and_extraction, \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            with self.assertRaisesRegex(QualificationError, 'incomplete MakeMKV scan'):
                asyncio.run(rip_once(store, self.root, category='movie',
                    drive='/dev/fixture-sr', generic='/dev/fixture-sg', makemkv=str(executable),
                    makemkv_settings=self.video_settings(),
                    qualify=lambda *_: {'drive':'/dev/fixture-sr',
                                        'generic':'/dev/fixture-sg','disc_index':0},
                    config=self.config))
            selection_and_extraction.assert_not_called()
        self.assertEqual(calls, ['scan'])
        report, = (self.root / 'format-attempts').glob('*.json')
        self.assertEqual(json.loads(report.read_text())['reason'], reason)
        self.assertEqual(list((self.root / 'scans').glob('*/scan.txt'))[0].read_text(), 'TCOUNT:67\n')

    def test_partial_real_capture_boundary_never_reaches_coordinator(self):
        from uarm.extract import MakeMKV
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('#!' + sys.executable + '\n'
                              'print("TCOUNT:8")\n'
                              'print(\'TINFO:0,9,0,"0:50:30"\')\n')
        executable.chmod(0o700)
        maker = MakeMKV(str(executable), enabled=True)
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', return_value=maker), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'), \
             patch('uarm.hardware.run_real') as coordinator:
            with self.assertRaisesRegex(QualificationError, 'TCOUNT declares 8 titles but parsed 1'):
                asyncio.run(rip_once(store, self.root, category='movie',
                    drive='/dev/fixture', generic='/dev/fixture-generic', makemkv=str(executable),
                    makemkv_settings=self.video_settings(), config=self.config,
                    qualify=lambda *_: {'drive': '/dev/fixture', 'generic': '/dev/fixture-generic',
                                        'disc_index': 0}))
            coordinator.assert_not_called()
            self.assertEqual(store.db.execute('SELECT count(*) FROM cycles').fetchone()[0], 0)
            scans = list((self.root / 'scans').glob('*/scan.txt'))
            self.assertEqual(len(scans), 1)
            status = json.loads(scans[0].with_name('scan-status.json').read_text())
            self.assertIs(status['inventory_usable'], False)

    def test_brief_device_owner_is_retried_but_persistent_or_other_failures_are_not(self):
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        def run(errors):
            clock[0], calls = 0.0, []
            def qualify(*_):
                calls.append(1)
                error = errors(len(calls))
                if error:
                    raise QualificationError(error)
                return 'qualified'
            try:
                result = qualify_when_free('/dev/sr0', '/dev/sg0', qualify=qualify,
                                           clock=lambda: clock[0], sleep=sleep)
            except QualificationError as exc:
                result = exc
            return result, len(calls)
        busy = 'device owner detected or ownership check failed'
        self.assertEqual(run(lambda n: busy if n < 4 else None), ('qualified', 4))
        result, calls = run(lambda n: busy)
        self.assertIsInstance(result, QualificationError)
        self.assertEqual(calls, 11)
        result, calls = run(lambda n: 'SCSI generic node does not belong to optical drive')
        self.assertIsInstance(result, QualificationError)
        self.assertEqual(calls, 1)

    def test_unreadable_long_titles_leave_a_stated_reason(self):
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('fixture only')
        executable.chmod(0o700)
        messages = [
            'MSG:2003,0,3,"Error occurred","Error \'%1\'","Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR","BD-RE FIXTURE","3633313792"',
            'MSG:3015,0,2,"Title #1 (2:36:06) was skipped due to navigation error","Title #%1 (%2) was skipped","1","2:36:06"',
            'MSG:5011,0,0,"Operation successfully completed","Operation successfully completed"']
        class FakeMaker:
            enabled = True
            def __init__(self, *args, **kwargs):
                pass
            async def scan(self, disc_index, work):
                work.mkdir(parents=True)
                (work / 'scan.txt').write_text('synthetic fixture')
                return {1: 'DVD disc'}, [Title(0, 12)], messages
            async def extract(inner, *args, **kwargs):
                self.fail('a 12 second title must not be extracted')
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', FakeMaker), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            cycle, plan = asyncio.run(rip_once(store, self.root, category='movie',
                drive='/dev/sr0', generic='/dev/sg0', makemkv=str(executable),
                makemkv_settings=self.video_settings(), config=self.config,
                qualify=lambda *_: {'drive': '/dev/sr0', 'generic': '/dev/sg0', 'disc_index': 0}))
            self.assertEqual(plan.selected, ())
            evidence = json.loads(store.cycle(cycle)['evidence'])
            reason = evidence['no_extraction_reason']
            self.assertIn('longest 0:00:12', reason)
            self.assertIn('Title #1 (2:36:06) was skipped due to navigation error', reason)
            self.assertIn('Read error at byte 3633313792', reason)
            self.assertNotIn('BD-RE FIXTURE', reason)
            outcome = disc_outcome(store.sources(cycle), evidence)
            self.assertEqual((outcome['outcome'], outcome['reason']), ('nothing_extracted', reason))

    def test_ambiguous_disc_is_detained_after_checking_space_for_its_titles(self):
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('fixture only')
        executable.chmod(0o700)
        class FakeMaker:
            enabled = True
            def __init__(self, *args, **kwargs):
                pass
            async def scan(self, disc_index, work):
                work.mkdir(parents=True)
                (work / 'scan.txt').write_text('synthetic fixture')
                return {1: 'Blu-ray disc'}, [Title(3, 6598, attributes={11: '1000'}),
                                             Title(16, 3429, attributes={11: '500'})], []
            async def extract(inner, disc_index, source, cycle, folder, **kwargs):
                folder.mkdir(parents=True, exist_ok=False)
                out = folder / f'DETAINED_{cycle}_source{source}.mkv'
                out.write_bytes(b'not a real rip')
                return out, {'process_exit': 0, 'verified': True,
                             'duration': kwargs['expected_duration'],
                             'bytes': out.stat().st_size, 'streams': [{'codec_type': 'video'}]}
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', FakeMaker), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space') as space, \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            cycle, plan = asyncio.run(rip_once(store, self.root, category='movie',
                drive='/dev/sr0', generic='/dev/sg0', makemkv=str(executable),
                makemkv_settings=self.video_settings(), config=self.config,
                qualify=lambda *_: {'drive': '/dev/sr0', 'generic': '/dev/sg0', 'disc_index': 0}))
            self.assertEqual(plan.selected, (3, 16))
            self.assertEqual([s['state'] for s in store.sources(cycle)], ['complete'] * 2)
            detention = self.config.path('detention_dir')
            self.assertEqual((space.call_args.args[0], space.call_args.kwargs['minimum_bytes']),
                             (detention, self.config.min_free_gb * 1024**3 + 1500))
            evidence = json.loads(store.cycle(cycle)['evidence'])
            self.assertNotIn('no_extraction_reason', evidence)
            for source in (3, 16):
                self.assertEqual(evidence[f'policy_source_{source}']['classification'],
                                 'REMAIN_DETAINED')

    def test_unknown_aacs_key_is_its_own_failure_with_remedy(self):
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('fixture only')
        executable.chmod(0o700)
        messages = ['MSG:1011,0,1,"Using LibreDrive mode","x"',
            'MSG:3303,0,0,"The volume key is unknown for this disc - video can\'t be decrypted","x"',
            'MSG:5010,0,0,"Failed to open disc","Failed to open disc"']
        class FakeMaker:
            enabled = True
            def __init__(self, *args, **kwargs):
                pass
            async def scan(self, disc_index, work):
                work.mkdir(parents=True)
                return {}, [], messages
        async def no_sleep(_):
            return None
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.MakeMKV', FakeMaker), \
             patch('uarm.hardware.asyncio.sleep', no_sleep), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            with self.assertRaises(QualificationError) as raised:
                asyncio.run(rip_once(store, self.root, category='movie',
                    drive='/dev/sr0', generic='/dev/sg0', makemkv=str(executable),
                    makemkv_settings=self.video_settings(), config=self.config,
                    qualify=lambda *_: {'drive': '/dev/sr0', 'generic': '/dev/sg0', 'disc_index': 0}))
        self.assertIn('AACS key unknown', str(raised.exception))
        self.assertIn('import-makemkv-keys', str(raised.exception))
        self.assertNotIn('physical video format unresolved', str(raised.exception))
        attempts = list((self.root / 'format-attempts').glob('*.json'))
        self.assertEqual(len(attempts), 1)
        self.assertTrue(json.loads(attempts[0].read_text())['reason'].startswith('AACS key unknown'))

    def test_unknown_disc_key_is_stated(self):
        problems = scan_problems([
            'MSG:3303,16777216,0,"The volume key is unknown for this disc - video can\'t be decrypted","x"',
            'MSG:5010,0,0,"Failed to open disc","Failed to open disc"'])
        self.assertEqual(problems, ["The volume key is unknown for this disc - video can't be decrypted",
                                    'Failed to open disc'])

    def test_copy_protection_probe_is_hidden_only_when_direct_access_follows(self):
        probe = ('MSG:2003,0,3,"x","x","Scsi error - ILLEGAL REQUEST:READ OF SCRAMBLED SECTOR '
                 'WITHOUT AUTHENTICATION","DRIVE","1048576"')
        direct = 'MSG:3007,0,0,"Using direct disc access mode","Using direct disc access mode"'
        self.assertEqual(scan_problems([probe, direct]), [])
        self.assertEqual(len(scan_problems([probe])), 1)
        self.assertEqual(len(scan_problems([direct, probe])), 1)

    def test_extraction_output_is_kept_and_explains_a_missing_file(self):
        executable = self.root / 'private' / 'bin' / 'makemkvcon'
        executable.parent.mkdir(parents=True)
        (executable.parent.parent / 'lib').mkdir()
        executable.write_text('fixture only')
        executable.chmod(0o700)
        output = ['PRGV:1,1,65536',
            'MSG:2003,0,3,"x","x","Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR","DRIVE","3873112064"',
            'MSG:5003,0,2,"Failed to save title 0 to file title_t00.mkv","x","0","title_t00.mkv"',
            'MSG:5004,0,2,"0 titles saved, 1 failed","x","0","1"']
        async def process(command, *, on_line=None, **kwargs):
            if on_line:
                for line in output:
                    on_line(line)
            return {'process_exit': 0, 'lines': output}
        async def scan(maker, disc_index, work):
            work.mkdir(parents=True)
            (work / 'scan.txt').write_text('synthetic fixture')
            return {1: 'DVD disc'}, [Title(0, 7200)], []
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.extract.run_process', process), \
             patch('uarm.hardware.MakeMKV.scan', scan), \
             patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok')), \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/test/tool'):
            cycle, _ = asyncio.run(rip_once(store, self.root, category='movie',
                drive='/dev/sr0', generic='/dev/sg0', makemkv=str(executable),
                makemkv_settings=self.video_settings(), config=self.config,
                qualify=lambda *_: {'drive': '/dev/sr0', 'generic': '/dev/sg0', 'disc_index': 0}))
            source = store.source(cycle, 0)
            evidence = json.loads(source['evidence'])
            self.assertEqual(source['state'], 'failed')
            for text in ('MakeMKV produced no file', '0 titles saved, 1 failed',
                         'Read error at byte 3873112064'):
                self.assertIn(text, evidence['error'])
            log = Path(evidence['makemkv_log'])
            self.assertEqual(log.parent, self.root / 'extraction-logs')
            self.assertIn('Failed to save title 0', log.read_text())
            self.assertNotIn('PRGV', log.read_text())
            self.assertIn('0 titles saved', disc_outcome(store.sources(cycle), {})['reason'])

    def test_partial_extraction_is_reported_as_failed_with_source_errors(self):
        rows = [{'source_id': 1, 'state': 'complete', 'evidence': '{}'},
                {'source_id': 2, 'state': 'failed', 'evidence': '{"error": "read stalled"}'}]
        outcome = disc_outcome(rows, {})
        self.assertEqual((outcome['outcome'], outcome['verified'], outcome['failed']),
                         ('extraction_failed', 1, 1))
        self.assertIn('source 2: read stalled', outcome['reason'])
        self.assertEqual(disc_outcome(rows[:1], {})['outcome'], 'extracted')

    def test_video_refuses_missing_private_settings_before_drive_or_binary(self):
        with Store(self.root / 'uarm.db') as store, \
             patch('uarm.hardware.require_space'), \
             patch('uarm.hardware.shutil.which', return_value='/mock/tool'):
            with self.assertRaisesRegex(QualificationError, 'UARM-only MakeMKV settings'):
                asyncio.run(rip_once(store, self.root, category='movie',
                    drive='/dev/sr0', generic='/dev/sg0', makemkv='/fake/makemkv',
                    qualify=lambda *_: self.fail('drive qualification reached before private settings'),
                    config=self.config))
            settings = self.video_settings()
            settings.chmod(0o644)
            with self.assertRaises(QualificationError):
                asyncio.run(rip_once(store, self.root, category='movie',
                    drive='/dev/sr0', generic='/dev/sg0', makemkv='/fake/makemkv',
                    makemkv_settings=settings,
                    qualify=lambda *_: self.fail('drive qualification reached before private settings'),
                    config=self.config))


if __name__ == '__main__':
    unittest.main()
