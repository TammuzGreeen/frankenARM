import datetime
import io
import os
import stat
import tarfile
import tempfile
import unittest
from pathlib import Path

from uarm.extract import ExtractionError, MakeMKV, managed_settings, restrict_private_tree
from uarm.makemkv_keys import KeyImportError, import_archive, inspect_archive
from uarm.scan import unknown_disc_key

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def archive(path, members):
    with tarfile.open(path, 'w') as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


class ManagedSettingsTests(unittest.TestCase):
    def test_data_dir_is_replaced_and_other_lines_kept_verbatim(self):
        content = b'app_Key = "SECRET"\napp_DataDir = "/old"\n  app_DataDir="/x"\nother = 1'
        result = managed_settings(content, '/production/private/home/.MakeMKV/data')
        self.assertEqual(result, b'app_Key = "SECRET"\nother = 1\n'
                                 b'app_DataDir = "/production/private/home/.MakeMKV/data"\n')

    def test_unsafe_data_dir_is_refused(self):
        with self.assertRaises(ExtractionError):
            managed_settings(b'', '/a"b')

    def test_private_home_sets_container_data_dir(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            base = Path(temp).resolve()
            state = base / 'state'
            (state / 'private').mkdir(parents=True)
            settings = state / 'private' / 'makemkv-settings.conf'
            settings.write_bytes(b'app_Key = "K"\n')
            settings.chmod(0o600)
            home = state / 'private' / 'makemkv-home'
            maker = MakeMKV('makemkvcon', settings_path=settings, home=home, container={
                'production_root': str(state), 'detention_root': str(base / 'detained')})
            maker.private_home(state / 'scans' / ('a' * 32))
            written = (home / '.MakeMKV' / 'settings.conf').read_bytes()
            self.assertIn(b'app_Key = "K"\n', written)
            self.assertIn(b'app_DataDir = "/production/private/makemkv-home/.MakeMKV/data"', written)
            data = home / '.MakeMKV' / 'data'
            self.assertTrue(data.is_dir())
            self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)
            self.assertEqual(settings.read_bytes(), b'app_Key = "K"\n')  # source untouched

    def test_private_home_without_container_uses_host_path(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            base = Path(temp).resolve()
            settings = base / 'settings.conf'
            settings.write_bytes(b'')
            settings.chmod(0o600)
            maker = MakeMKV('makemkvcon', settings_path=settings, home=base / 'home')
            maker.private_home(base / 'work')
            written = (base / 'home' / '.MakeMKV' / 'settings.conf').read_text()
            self.assertEqual(written, f'app_DataDir = "{base / "home" / ".MakeMKV" / "data"}"\n')

    def test_world_writable_makemkv_files_become_owner_only(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root = Path(temp) / '.MakeMKV'
            (root / 'data').mkdir(parents=True)
            archive_file = root / 'data' / '_private_data.tar'
            archive_file.write_bytes(b'x')
            os.chmod(archive_file, 0o666)
            os.chmod(root / 'data', 0o777)
            restrict_private_tree(root)
            self.assertEqual(stat.S_IMODE(archive_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((root / 'data').stat().st_mode), 0o700)


class UnknownKeyTests(unittest.TestCase):
    def test_3303_is_detected(self):
        self.assertTrue(unknown_disc_key(['MSG:1011,0,1,"x"',
            'MSG:3303,0,0,"The volume key is unknown for this disc","x"']))
        self.assertFalse(unknown_disc_key(['MSG:5011,0,0,"Operation successfully completed"']))


class KeyImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.base = Path(self.temp.name)
        self.home = self.base / 'home'
        self.now = datetime.datetime(2026, 12, 1, 20, 0, tzinfo=datetime.timezone.utc)

    def tearDown(self):
        self.temp.cleanup()

    def good(self):
        return archive(self.base / 'good.tar', {'hkd_00000200.bin': b'k' * 16,
                                                '--index-F307A0D0.bin': b'i',
                                                'MKB20_v82_save.tgz': b'd'})

    def test_import_backs_up_and_installs_private_copy(self):
        data = self.home / '.MakeMKV' / 'data'
        data.mkdir(parents=True)
        (data / '_private_data.tar').write_bytes(b'old')
        result = import_archive(self.good(), self.home, busy=lambda: None, now=self.now)
        target = data / '_private_data.tar'
        self.assertEqual(target.read_bytes(), (self.base / 'good.tar').read_bytes())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        backup = data / '_private_data.tar.bak-20261201T200000Z'
        self.assertEqual(backup.read_bytes(), b'old')
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual((result['members'], result['hashed_keys']), (3, 1))
        self.assertEqual(sorted(p.name for p in data.iterdir()),
                         ['_private_data.tar', '_private_data.tar.bak-20261201T200000Z'])

    def test_only_newest_backups_are_kept(self):
        data = self.home / '.MakeMKV' / 'data'
        data.mkdir(parents=True)
        (data / '_private_data.tar').write_bytes(b'old')
        for day in range(1, 6):
            import_archive(self.good(), self.home, busy=lambda: None, keep=3,
                           now=self.now.replace(day=day))
        self.assertEqual(sorted(p.name for p in data.glob('*.bak-*')),
                         [f'_private_data.tar.bak-2026120{day}T200000Z' for day in (3, 4, 5)])

    def test_invalid_archive_leaves_no_backup_or_temp(self):
        data = self.home / '.MakeMKV' / 'data'
        data.mkdir(parents=True)
        (data / '_private_data.tar').write_bytes(b'old')
        empty = archive(self.base / 'empty.tar', {'--index-4EF7.bin': b'idx0'})
        with self.assertRaises(KeyImportError):
            import_archive(empty, self.home, busy=lambda: None)
        self.assertEqual([p.name for p in data.iterdir()], ['_private_data.tar'])

    def test_import_into_empty_home(self):
        result = import_archive(self.good(), self.home, busy=lambda: None, now=self.now)
        self.assertIsNone(result['backup'])
        self.assertTrue((self.home / '.MakeMKV' / 'data' / '_private_data.tar').is_file())

    def test_archive_without_hashed_keys_is_refused(self):
        # The %USERPROFILE%\.MakeMKV leftover holds only an empty index.
        empty = archive(self.base / 'empty.tar', {'--index-4EF7.bin': b'idx0' + b'\0' * 28})
        with self.assertRaisesRegex(KeyImportError, 'no hashed-key data'):
            import_archive(empty, self.home, busy=lambda: None)
        self.assertFalse((self.home / '.MakeMKV' / 'data' / '_private_data.tar').exists())

    def test_unsafe_members_and_non_tar_are_refused(self):
        for name in ('../hkd_00000200.bin', 'sub/hkd_00000200.bin', '/hkd_00000200.bin'):
            bad = archive(self.base / 'bad.tar', {'hkd_00000201.bin': b'k', name: b'x'})
            with self.assertRaises(KeyImportError):
                inspect_archive(bad)
        (self.base / 'plain.tar').write_bytes(b'not a tar')
        with self.assertRaises(KeyImportError):
            inspect_archive(self.base / 'plain.tar')

    def test_running_makemkv_blocks_import(self):
        def busy():
            raise RuntimeError('optical extraction process already running')
        data = self.home / '.MakeMKV' / 'data'
        data.mkdir(parents=True)
        (data / '_private_data.tar').write_bytes(b'old')
        with self.assertRaises(RuntimeError):
            import_archive(self.good(), self.home, busy=busy)
        self.assertEqual((data / '_private_data.tar').read_bytes(), b'old')

    def test_symlinked_data_folder_is_refused(self):
        (self.home / '.MakeMKV').mkdir(parents=True)
        (self.home / '.MakeMKV' / 'data').symlink_to(self.base)
        with self.assertRaises(KeyImportError):
            import_archive(self.good(), self.home, busy=lambda: None)


if __name__ == '__main__':
    unittest.main()
