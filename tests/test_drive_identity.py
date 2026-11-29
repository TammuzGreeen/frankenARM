"""Synthetic drive identity tests; no actual optical node is opened."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from uarm.drive_identity import DriveIdentityError, resolve
from uarm.hardware import QualificationError

SERIAL = 'KLUK3TA3337'
PLACEHOLDER = '0123456789ABCDEF'


class FakeDrive:
    """Fake sysfs/dev tree behind a USB bridge that reports a placeholder serial."""
    def __init__(self, root):
        self.sysroot, self.devroot = root / 'sys', root / 'dev'
        self.usb = root / 'usb'
        self.sysroot.mkdir()
        self.devroot.mkdir()
        self.usb.mkdir()
        (self.usb / 'busnum').write_text('2\n')
        (self.usb / 'devnum').write_text('3\n')
        self.cache, self.commands, self.qualified = {}, [], []
        self.reported, self.returncode, self.output = SERIAL, 0, None
        self.attach('sr0', 'sg0')

    def attach(self, name, generic):
        for old in self.sysroot.iterdir():
            (old / 'device').unlink()
            old.rmdir()
        self.name = name
        self.device = self.usb / ('scsi-' + name)
        self.device.mkdir(exist_ok=True)
        (self.device / 'vendor').write_text('ASUS    \n')
        (self.device / 'model').write_text('BW-16D1HT\n')
        link = self.device / 'generic'
        link.unlink(missing_ok=True)
        link.symlink_to(self.devroot / generic)
        (self.devroot / name).touch()
        (self.devroot / generic).touch()
        (self.sysroot / name).mkdir()
        (self.sysroot / name / 'device').symlink_to(self.device)

    def listing(self):
        return ('MSG:1005,0,1,"MakeMKV started","%1 started","MakeMKV"\n'
                f'DRV:0,2,999,12,"BD-RE ASUS BW-16D1HT 3.01 {self.reported}",'
                f'"A \\"QUOTED\\", DISC","{self.devroot / self.name}"\n'
                'DRV:1,256,999,0,"","",""\nTCOUNT:0\n')

    def runner(self, command, **_kwargs):
        self.commands.append(command)
        if command[0] == 'udevadm':
            return subprocess.CompletedProcess(command, 0, f'ID_SERIAL_SHORT={PLACEHOLDER}\n', '')
        output = self.listing() if self.output is None else self.output
        return subprocess.CompletedProcess(command, self.returncode, output, '')

    def probes(self):
        return [c for c in self.commands if 'run' in c]

    def resolve(self, serial=SERIAL, **overrides):
        options = {'install': '/opt/makemkv', 'image': 'image:test', 'sysroot': self.sysroot,
                   'devroot': self.devroot, 'runner': self.runner, 'cache': self.cache,
                   'qualify': lambda *pair, **_kwargs: self.qualified.append(pair)}
        return resolve(serial, **{**options, **overrides})

    def pair(self, name='sr0', generic='sg0'):
        return str(self.devroot / name), str(self.devroot / generic)


class DriveIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.drive = FakeDrive(Path(temporary.name))

    def refused(self, message, **kwargs):
        with self.assertRaisesRegex(DriveIdentityError, message):
            self.drive.resolve(**kwargs)
        self.assertEqual(self.drive.cache, {})

    def test_bridge_placeholder_with_matching_firmware_serial_resolves(self):
        self.assertEqual(self.drive.resolve(), self.drive.pair())
        self.assertEqual(self.drive.qualified, [self.drive.pair()])
        [command] = self.drive.commands  # udev is never an identity source.
        self.assertEqual(command[:4], ['sudo', '-n', 'docker', 'run'])
        self.assertEqual(command[-3:], ['-r', 'info', 'disc:9999'])
        for option in ('--read-only', '--network', 'ALL', *self.drive.pair(),
                       'type=bind,src=/opt/makemkv,dst=/uarm-tools,readonly'):
            self.assertIn(option, command)

    def test_wrong_or_placeholder_firmware_serial_is_refused(self):
        for reported in ('OTHER12345', PLACEHOLDER):
            self.drive.reported = reported
            self.refused('not confirmed')

    def test_placeholder_is_never_an_approved_serial(self):
        self.drive.reported = PLACEHOLDER
        self.refused('configured', serial=PLACEHOLDER)
        self.refused('configured', serial='')
        self.assertEqual(self.drive.commands, [])

    def test_missing_unparsable_or_ambiguous_entry_is_refused(self):
        node = self.drive.pair()[0]
        entry = f'DRV:0,2,999,12,"BD-RE ASUS BW-16D1HT 3.01 {SERIAL}","","{node}"\n'
        for output in ('', 'TCOUNT:0\n', entry.replace(node, node + '9'),
                       entry.replace('999,', ''), entry.rstrip()[:-1], entry * 2,
                       f'DRV:0,2,999,12,"","","{node}"\n'):
            with self.subTest(output=output):
                self.drive.output = output
                self.refused('not reported')

    def test_failed_probe_is_refused_and_its_container_removed(self):
        self.drive.returncode = 1
        self.refused('probe failed')
        run, remove = self.drive.commands
        self.assertEqual(remove, ['sudo', '-n', 'docker', 'rm', '-f',
                                  run[run.index('--name') + 1]])

    def test_timeout_and_missing_executable_are_refused(self):
        for error in (subprocess.TimeoutExpired('docker', 1), OSError('no sudo')):
            commands = []
            def broken(command, **_kwargs):
                commands.append(command)
                raise error
            self.refused('identity unavailable', runner=broken)
            self.assertEqual(commands[-1][3:5], ['rm', '-f'])

    def test_refusal_is_not_cached(self):
        self.drive.reported = 'OTHER12345'
        self.refused('not confirmed')
        self.drive.reported = SERIAL
        self.assertEqual(self.drive.resolve(), self.drive.pair())
        self.assertEqual(len(self.drive.probes()), 2)

    def test_cache_hit_does_not_run_anything(self):
        self.drive.resolve()
        self.assertEqual(self.drive.resolve(), self.drive.pair())
        self.assertEqual(len(self.drive.commands), 1)
        self.assertEqual(len(self.drive.qualified), 1)
        self.refused('not confirmed', serial='OTHER12345')

    def test_new_usb_device_number_is_probed_again(self):
        self.drive.resolve()
        (self.drive.usb / 'devnum').write_text('4\n')
        self.drive.reported = 'OTHER12345'
        self.refused('not confirmed')
        self.assertEqual(len(self.drive.probes()), 2)

    def test_replug_with_new_node_numbers_resolves(self):
        self.drive.resolve()
        self.drive.attach('sr4', 'sg7')
        self.assertEqual(self.drive.resolve(), self.drive.pair('sr4', 'sg7'))
        self.assertEqual(len(self.drive.probes()), 2)

    def test_removal_forgets_confirmation(self):
        self.drive.resolve()
        (self.drive.sysroot / 'sr0' / 'device').unlink()
        (self.drive.sysroot / 'sr0').rmdir()
        self.assertIsNone(self.drive.resolve())
        self.assertEqual(self.drive.cache, {})

    def test_reattach_during_probe_is_refused(self):
        def replugging(command, **kwargs):
            (self.drive.usb / 'devnum').write_text('9\n')
            return self.drive.runner(command, **kwargs)
        self.refused('reattached', runner=replugging)

    def test_two_drives_are_refused(self):
        self.drive.resolve()
        (self.drive.sysroot / 'sr5').mkdir()
        self.refused('more than one')
        self.assertEqual(len(self.drive.commands), 1)

    def test_owned_drive_is_not_probed(self):
        def busy(*_pair, **_kwargs):
            raise QualificationError('device owner detected')
        self.refused('device owner detected', qualify=busy)
        self.assertEqual(self.drive.commands, [])

    def test_held_hardware_lease_prevents_probe(self):
        from uarm.hardware import DriveLease
        state = self.drive.usb / 'state'
        with DriveLease(state):
            self.refused('another UARM hardware job', state=state)
        self.assertEqual(self.drive.commands, [])

    def test_wrong_model_or_generic_node_is_not_probed(self):
        (self.drive.device / 'model').write_text('OTHER\n')
        self.refused('differs from approved')
        (self.drive.device / 'model').write_text('BW-16D1HT\n')
        (self.drive.devroot / 'sg0').unlink()
        self.refused('identity unavailable')
        self.assertEqual(self.drive.commands, [])

    def test_unidentified_attachment_or_runtime_is_refused(self):
        self.refused('requires the bookworm-container', install=None)
        (self.drive.usb / 'busnum').unlink()
        self.refused('attachment cannot be identified')
        self.assertEqual(self.drive.commands, [])


if __name__ == '__main__':
    unittest.main()
