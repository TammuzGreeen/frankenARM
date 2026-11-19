"""Synthetic drive identity tests; no actual optical node is opened."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from uarm.drive_identity import DriveIdentityError, resolve


class DriveIdentityTests(unittest.TestCase):
    def test_changed_node_numbers_require_serial_and_matching_generic(self):
        from test_production_supervisor import STATE
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root = Path(temp)
            sysroot, devroot = root / 'sys', root / 'dev'
            device = root / 'scsi'
            sysroot.mkdir()
            devroot.mkdir()
            device.mkdir()
            (device / 'vendor').write_text('ASUS\n')
            (device / 'model').write_text('BW-16D1HT\n')
            (device / 'generic').symlink_to(devroot / 'sg7')
            (devroot / 'sr4').touch()
            (devroot / 'sg7').touch()
            drive = sysroot / 'sr4'
            drive.mkdir()
            (drive / 'device').symlink_to(device)
            def udev(command, **_kwargs):
                self.assertEqual(command[-1], '--name=' + str(devroot / 'sr4'))
                return subprocess.CompletedProcess(command, 0, 'ID_SERIAL_SHORT=KLUK3TA3337\n', '')
            self.assertEqual(resolve('KLUK3TA3337', sysroot=sysroot, devroot=devroot,
                                     runner=udev), (str(devroot / 'sr4'), str(devroot / 'sg7')))
            with self.assertRaisesRegex(DriveIdentityError, 'serial'):
                resolve('OTHER12345', sysroot=sysroot, devroot=devroot, runner=udev)
            (sysroot / 'sr5').mkdir()
            with self.assertRaisesRegex(DriveIdentityError, 'more than one'):
                resolve('KLUK3TA3337', sysroot=sysroot, devroot=devroot, runner=udev)
            (sysroot / 'sr5').rmdir()
            (device / 'generic').unlink()
            (device / 'generic').symlink_to(devroot / 'sg8')
            with self.assertRaisesRegex(DriveIdentityError, 'identity unavailable'):
                resolve('KLUK3TA3337', sysroot=sysroot, devroot=devroot, runner=udev)

    def test_absent_drive_never_selects_other_device(self):
        from test_production_supervisor import STATE
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            sysroot = Path(temp)
            self.assertIsNone(resolve('KLUK3TA3337', sysroot=sysroot))
            with self.assertRaisesRegex(DriveIdentityError, 'serial'):
                resolve('', sysroot=sysroot)
