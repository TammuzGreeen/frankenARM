import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.extract import ExtractionError, MakeMKV
from uarm.hardware import bookworm_linkage_command

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class ContainerMakeMKVTests(unittest.TestCase):
    def test_linkage_preflight_uses_same_private_library_search_path(self):
        command = bookworm_linkage_command('/private/install', 'bookworm-image')
        self.assertEqual(command[command.index('-e') + 1], 'LD_LIBRARY_PATH=/uarm-tools/lib')
        self.assertIn('type=bind,src=/private/install,dst=/uarm-tools,readonly', command)
        self.assertNotIn('--device', command)

    def test_only_run_owned_paths_and_devices_are_mapped(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            base = Path(temp)
            root = base / 'state'
            work = root / 'scans' / ('a' * 32)
            work.mkdir(parents=True)
            detention = base / 'detained'
            detention.mkdir()
            bin_dir = base / 'private-tools' / 'bin'
            bin_dir.mkdir(parents=True)
            binary = bin_dir / 'makemkvcon'
            binary.touch()
            drive = base / 'fake-drive'
            drive.touch()
            maker = MakeMKV(str(binary), enabled=True, home=root / 'private' / 'home',
                container={'production_root': str(root), 'detention_root': str(detention),
                           'install': str(bin_dir.parent),
                           'drive': str(drive), 'generic': str(base / 'fake-generic'),
                           'image': 'fixture-bookworm', 'run_id': 'a' * 32})
            command, _ = maker.command([str(binary), '--robot', 'info', 'disc:0', str(work)],
                                       work, root / 'private' / 'home')
            self.assertIn('--network', command)
            self.assertEqual(command[command.index('--network') + 1], 'none')
            self.assertIn(str(drive), command)
            self.assertIn(str(base / 'fake-generic'), command)
            self.assertEqual(command[-1], '/production/scans/' + 'a' * 32)
            self.assertNotIn('/dev/sr0', command)
            with self.assertRaises(ExtractionError):
                maker.command([str(binary), '--robot', str(base / 'outside')],
                              work, root / 'private' / 'home')

    def test_forced_stop_requires_matching_run_label(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root = Path(temp)
            binary = root / 'bin' / 'makemkvcon'
            binary.parent.mkdir()
            binary.touch()
            cid = root / '.uarm-container.cid'
            cid.write_text('a' * 64)
            maker = MakeMKV(str(binary), container={'run_id': 'b' * 32})
            with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='someone-else')) as run:
                maker.stop_owned_container(root)
                self.assertEqual(run.call_count, 1)
            with patch('subprocess.run', side_effect=[SimpleNamespace(returncode=0, stdout='b' * 32),
                                                     SimpleNamespace(returncode=0)]) as run:
                maker.stop_owned_container(root)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args[0][0][3], 'stop')

    def test_production_container_maps_only_state_and_detention_never_library(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            base = Path(temp)
            state, detention, release = (base / name for name in ('state', 'detained', 'released'))
            scan = state / 'scans' / ('a' * 32)
            folder = detention / ('b' * 32) / 'source-4'
            for directory in (scan, folder, release):
                directory.mkdir(parents=True)
            binary = state / 'tools' / 'bin' / 'makemkvcon'
            binary.parent.mkdir(parents=True)
            binary.touch()
            drive = base / 'fake-drive'
            drive.touch()
            home = state / 'private' / 'makemkv-home'
            home.mkdir(parents=True)
            maker = MakeMKV(str(binary), enabled=True, container={
                'production_root': str(state), 'detention_root': str(detention),
                'install': str(binary.parent.parent), 'drive': str(drive),
                'generic': str(base / 'fake-generic'), 'image': 'fixture',
                'run_id': 'c' * 32})
            command, _ = maker.command([str(binary), 'mkv', str(folder)], folder, home)
            self.assertIn('type=bind,src=' + str(detention) + ',dst=/detention', command)
            self.assertEqual(command[-1], '/detention/' + 'b' * 32 + '/source-4')
            self.assertNotIn(str(release), ' '.join(command))
            self.assertNotIn('/released', ' '.join(command))
            with self.assertRaises(ExtractionError):
                maker.command([str(binary), str(release)], folder, home)
            with self.assertRaises(ExtractionError):
                maker.command([str(binary)], release, home)
            scan_command, _ = maker.command([str(binary), 'info'], scan, home)
            self.assertIn('/production/', ' '.join(scan_command))
