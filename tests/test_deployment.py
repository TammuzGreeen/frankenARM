"""Release identity and the single production configuration; no hardware opened."""
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm import version
from uarm.camera_client import focus_request
from uarm.config import ConfigurationError, load, parse_env
from uarm.live_camera import Preview
from uarm.web import App

REPO = Path(__file__).resolve().parents[1]
STATE = REPO / 'state'
STATE.mkdir(exist_ok=True)
CLEAN = {'commit': 'a' * 40, 'tag': 'release', 'dirty': False}


class VersionTests(unittest.TestCase):
    def setUp(self):
        version.software.cache_clear()
        self.addCleanup(version.software.cache_clear)

    def test_image_build_environment_is_authoritative(self):
        with patch.dict('os.environ', {'UARM_BUILD_COMMIT': 'b' * 40, 'UARM_BUILD_TAG': 'v1'}):
            self.assertEqual(version.software(), {'commit': 'b' * 40, 'tag': 'v1', 'dirty': False})

    def test_missing_git_metadata_is_unknown_not_clean(self):
        with patch.dict('os.environ', {'UARM_BUILD_COMMIT': ''}), \
             patch('uarm.version.subprocess.run', side_effect=OSError):
            self.assertEqual(version.software(), {'commit': None, 'tag': None, 'dirty': None})

    def test_consistency_requires_identical_clean_commits(self):
        self.assertTrue(version.consistent(CLEAN, dict(CLEAN), dict(CLEAN)))
        for other in (None, {}, {**CLEAN, 'commit': 'c' * 40}, {**CLEAN, 'dirty': True},
                      {**CLEAN, 'dirty': None}, {**CLEAN, 'commit': None}):
            with self.subTest(other=other):
                self.assertFalse(version.consistent(CLEAN, CLEAN, other))


class ProductionConfigurationTests(unittest.TestCase):
    def example(self):
        return parse_env(REPO / 'deploy' / 'production.env.example')

    def test_example_is_valid_explicit_and_free_of_benchmark_files(self):
        values = self.example()
        config = load(REPO / '.no-env-for-tests', environ=values, hardware=True)
        self.assertEqual(config.recognition_profile, 'current-nuc')
        self.assertFalse(config.engram_enabled)
        self.assertEqual(config.third_provider, 'none')
        self.assertEqual(config.vision_model_1, 'qwen3.5:9b-q4_K_M')
        self.assertFalse([key for key, value in values.items() if 'benchmark' in value])

    def test_units_read_only_the_production_environment_and_one_checkout(self):
        hardware = (REPO / 'deploy' / 'uarm-hardware.service').read_text()
        self.assertEqual([line for line in hardware.splitlines()
                          if line.startswith('EnvironmentFile=')],
                         ['EnvironmentFile=%h/projects/UARM/state/production.env'])
        for name in ('uarm-hardware.service', 'uarm-camera-preview.service'):
            self.assertIn('WorkingDirectory=%h/projects/UARM/state/deployed\n',
                          (REPO / 'deploy' / name).read_text())

    def test_makemkv_home_must_stay_private(self):
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            root = Path(folder)
            env = {'UARM_STATE': folder, 'UARM_MAKEMKV_HOME': str(root / 'private' / 'home')}
            load(root / '.none', environ=env)
            for bad in (root / 'home', root / 'benchmark' / 'private' / 'home'):
                with self.subTest(bad=bad), self.assertRaisesRegex(ConfigurationError, 'MakeMKV HOME'):
                    load(root / '.none', environ=env | {'UARM_MAKEMKV_HOME': str(bad)})


class ServiceVersionTests(unittest.TestCase):
    def test_camera_reports_startup_commit_and_web_compares_all_three(self):
        # A short temporary directory keeps the AF_UNIX path within its limit.
        with tempfile.TemporaryDirectory() as folder:
            socket_path = Path(folder) / 'camera-preview.sock'
            real_stat = os.stat
            def fake_stat(name, *args, **kwargs):
                return (SimpleNamespace(st_mode=0) if str(name) == '/dev/video0'
                        else real_stat(name, *args, **kwargs))
            with patch('uarm.live_camera.os.stat', side_effect=fake_stat), \
                 patch('uarm.live_camera.stat.S_ISCHR', return_value=True), \
                 patch('uarm.web.software', return_value=CLEAN), \
                 patch.object(Preview, 'configure_focus') as configure:
                with Preview(socket_path, '/dev/video0', release=CLEAN) as camera:
                    thread = threading.Thread(target=camera.serve_forever, daemon=True)
                    thread.start()
                    web = App(('127.0.0.1', 0), folder)
                    try:
                        self.assertEqual(focus_request(socket_path, 'version'), CLEAN)
                        report = web.deployment({'software': CLEAN, 'engram_enabled': False,
                                                 'recognition_profile': 'current-nuc'})
                        self.assertTrue(report['consistent'])
                        self.assertFalse(report['engram_enabled'])
                        self.assertFalse(web.deployment({})['consistent'])
                        configure.assert_not_called()
                    finally:
                        web.server_close()
                        camera.shutdown()
                        thread.join(timeout=5)

    def test_status_endpoint_shows_supervisor_release_and_disabled_engram(self):
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            monitor = Path(folder) / 'runtime' / 'monitor-status.json'
            monitor.parent.mkdir()
            monitor.write_text(json.dumps({'state': 'ready_for_disc', 'software': CLEAN,
                'engram_enabled': False, 'recognition_profile': 'current-nuc'}))
            web = App(('127.0.0.1', 0), folder, load(Path(folder) / '.none',
                      environ={'UARM_STATE': folder}))
            thread = threading.Thread(target=web.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{web.server_port}/api/status'
                with urllib.request.urlopen(url) as response:
                    status = json.load(response)
                self.assertEqual(status['deployment']['supervisor'], CLEAN)
                self.assertEqual(status['deployment']['recognition_profile'], 'current-nuc')
                self.assertIsNone(status['deployment']['camera'])
                self.assertFalse(status['deployment']['consistent'])
                self.assertEqual(status['engram'], 'disabled on host supervisor')
            finally:
                web.shutdown()
                web.server_close()
                thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
