"""Render shipped Compose configuration only; never start services or open devices."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from uarm.config import parse_env


REPO = Path(__file__).resolve().parents[1]
STATE = REPO / 'state'
STATE.mkdir(exist_ok=True)


@unittest.skipUnless(shutil.which('docker'), 'Docker Compose CLI not installed')
class EngramDeploymentDefaultsTests(unittest.TestCase):
    def test_compose_defaults_to_enabled_but_preserves_explicit_zero(self):
        plugin = subprocess.run(['docker', 'compose', 'version'], capture_output=True)
        if plugin.returncode:
            self.skipTest('Docker Compose plugin not installed')
        # Use only the public template, never the live deployment environment.
        values = parse_env(REPO / 'deploy/production.env.example')
        values.pop('UARM_ENGRAM_ENABLED')
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            env_file = Path(folder) / 'compose.env'
            env_file.write_text(''.join(f'{key}={value}\n' for key, value in values.items()))
            env = {'PATH': os.environ['PATH'], 'UARM_BUILD_COMMIT': 'synthetic-test'}
            for enabled, expected in ((None, '1'), ('0', '0')):
                with self.subTest(enabled=enabled):
                    rendered = subprocess.run(
                        ['docker', 'compose', '--env-file', str(env_file),
                         '-f', 'compose.yaml', '-f', 'deploy/compose.production.yaml',
                         'config', '--format', 'json'], cwd=REPO,
                        env=env if enabled is None else {**env, 'UARM_ENGRAM_ENABLED': enabled},
                        capture_output=True, text=True, check=True)
                    web = json.loads(rendered.stdout)['services']['web']['environment']
                    self.assertEqual(web['UARM_ENGRAM_ENABLED'], expected)
                    self.assertEqual(web['UARM_ENGRAM_URL'], 'http://127.0.0.1:18737')
                    self.assertEqual(web['UARM_ENGRAM_STAGING'], '/state/engram/staging')
