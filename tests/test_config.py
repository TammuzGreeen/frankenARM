import tempfile
import unittest
import io
import json
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from uarm.config import ConfigurationError, FIELDS, init_makemkv_settings, load, parse_env, preflight


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.env = Path(self.temp.name) / '.env'

    def tearDown(self):
        self.temp.cleanup()

    def test_example_declares_every_setting(self):
        example = Path(__file__).resolve().parents[1] / '.env.example'
        text = example.read_text()
        self.assertEqual(set(parse_env(example)), set(FIELDS))
        self.assertNotIn('registration_key=', text)

    def test_precedence_defaults_and_no_hardware_by_default(self):
        self.env.write_text('UARM_WEB_PORT=18739\nUARM_STATE=' + self.temp.name + '\n')
        config = load(self.env, environ={'UARM_WEB_PORT': '18740'})
        self.assertEqual(config.web_port, 18740)
        self.assertEqual(config.mode, 'production')
        self.assertFalse(config.hardware_enabled)
        self.assertTrue(config.tray_auto)
        self.assertFalse(load(self.env, environ={'UARM_TRAY_AUTO': '0'}).tray_auto)
        with patch('uarm.config.shutil.disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
            self.assertTrue(preflight(config)[0]['ok'])

    def test_invalid_values_and_missing_hardware_fail_without_leaking_values(self):
        self.env.write_text('UARM_MODE=simulation\nUARM_HARDWARE_ENABLED=1\nUARM_WEB_PORT=1234\n')
        with self.assertRaisesRegex(ConfigurationError, 'hardware prerequisites missing'):
            load(self.env, environ={})
        self.env.write_text('UARM_WEB_PORT=secret-token-value\n')
        with self.assertRaises(ConfigurationError) as caught:
            load(self.env, environ={})
        self.assertNotIn('secret-token-value', str(caught.exception))
        self.env.write_text('UARM_CAMERA_WIDTH=999999\n')
        with self.assertRaisesRegex(ConfigurationError, 'camera capture dimensions'):
            load(self.env, environ={})

    def test_local_verification_is_disabled_by_default_and_needs_model_and_url(self):
        self.env.write_text('')
        config = load(self.env, environ={})
        self.assertFalse(config.verify_enabled)
        self.assertEqual(config.verify_model, '')
        ollama = {'UARM_OLLAMA_URL': 'http://127.0.0.1:18738', 'UARM_VISION_MODEL_1': 'glm-ocr:q8_0',
                  'UARM_VISION_MODEL_2': 'minicpm-v:8b-2.6-q8_0'}
        for environ in ({'UARM_VERIFY_ENABLED': '1', 'UARM_VERIFY_MODEL': 'qwen3.5:9b-q4_K_M'},
                        {'UARM_VERIFY_ENABLED': '1', 'UARM_VERIFY_MODEL': ''} | ollama):
            with self.subTest(environ=environ), self.assertRaisesRegex(
                    ConfigurationError, 'local verification needs'):
                load(self.env, environ=environ)
        enabled = load(self.env, environ={'UARM_VERIFY_ENABLED': '1',
                                          'UARM_VERIFY_MODEL': 'qwen3.5:9b-q4_K_M', **ollama})
        self.assertTrue(enabled.verify_enabled)

    def test_removed_benchmark_mode_and_engram_audio_rejected(self):
        for entry in ('UARM_MODE=benchmark', 'UARM_BENCHMARK_ENABLED=1', 'UARM_ENGRAM_AUDIO=1'):
            self.env.write_text(entry + '\n')
            with self.subTest(entry=entry), self.assertRaises(ConfigurationError):
                load(self.env, environ={})

    def test_reject_unknown_duplicate_and_symlinked_configuration(self):
        for text in ('UARM_UNKNOWN=1\n', 'UARM_WEB_PORT=1\nUARM_WEB_PORT=2\n'):
            self.env.write_text(text)
            with self.assertRaises(ConfigurationError):
                parse_env(self.env)
        self.env.unlink()
        self.env.symlink_to(Path(self.temp.name) / 'missing')
        # Broken symlinks must not be silently treated as missing.
        with self.assertRaises(ConfigurationError):
            parse_env(self.env)

    def test_initializer_never_overwrites_private_settings(self):
        root = Path(self.temp.name)
        settings = root / 'private' / 'makemkv-settings.conf'
        config = load(self.env, environ={'UARM_STATE': str(root),
            'UARM_MAKEMKV_SETTINGS': str(settings)})
        self.assertEqual(init_makemkv_settings(config), settings)
        self.assertEqual(settings.read_bytes(), b'')
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ConfigurationError):
            init_makemkv_settings(config)

    def test_engram_staging_preflight_requires_runner_write_access(self):
        root = Path(self.temp.name)
        stage = root / 'engram' / 'staging'
        stage.mkdir(parents=True)
        c = load(self.env, environ={'UARM_STATE': str(root), 'UARM_ENGRAM_ENABLED': '1',
            'UARM_ENGRAM_URL': 'http://127.0.0.1:18737',
            'UARM_ENGRAM_STAGING': str(stage)})
        def reply(*args, **kwargs):
            return io.BytesIO(json.dumps({'models': [], 'enable_fingerprint_contributions': False,
                'discdb_contributions_enabled': False,
                'fingerprint_disclosure_accepted': False}).encode())
        with patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = reply
            with patch('uarm.config.os.access', return_value=False):
                checks = preflight(c, check_models=True)
            self.assertFalse(next(x for x in checks if x['check'] == 'Engram staging permissions')['ok'])
            checks = preflight(c, check_models=True)
            self.assertTrue(next(x for x in checks if x['check'] == 'Engram staging permissions')['ok'])

    def test_engram_automatic_evidence_enabled_when_unset(self):
        config = load(self.env, environ={'UARM_STATE': self.temp.name})
        self.assertTrue(config.engram_enabled)
        self.assertEqual(config.engram_url, 'http://127.0.0.1:18737')
        self.assertEqual(config.path('engram_staging'),
                         Path(self.temp.name) / 'engram' / 'staging')
        self.assertTrue(config.engram_privacy_required)
        self.assertFalse(config.engram_verify)

    def test_engram_explicit_zero_disables_automatic_evidence(self):
        self.env.write_text('UARM_ENGRAM_ENABLED=0\n')
        self.assertFalse(load(self.env, environ={}).engram_enabled)
        self.env.write_text('UARM_ENGRAM_ENABLED=1\n')
        config = load(self.env, environ={'UARM_ENGRAM_ENABLED': '0',
                                       'UARM_ENGRAM_URL': '', 'UARM_ENGRAM_STAGING': ''})
        self.assertFalse(config.engram_enabled)

    def test_engram_default_preserves_endpoint_staging_and_privacy_guards(self):
        for values in ({'UARM_ENGRAM_URL': ''}, {'UARM_ENGRAM_STAGING': ''},
                       {'UARM_ENGRAM_PRIVACY_REQUIRED': '0'},
                       {'UARM_ENGRAM_URL': 'https://example.com'}):
            with self.subTest(values=values), self.assertRaises(ConfigurationError):
                load(self.env, environ=values)

    def test_shipped_templates_enable_engram_and_allow_opt_out(self):
        repo = Path(__file__).resolve().parents[1]
        for template in (repo / '.env.example', repo / 'deploy/production.env.example'):
            values = parse_env(template)
            with self.subTest(template=template):
                self.assertTrue(load(self.env, environ=values).engram_enabled)
                self.assertFalse(load(self.env, environ={**values,
                                 'UARM_ENGRAM_ENABLED': '0'}).engram_enabled)
        overlay = (repo / 'deploy/compose.production.yaml').read_text()
        self.assertIn('UARM_ENGRAM_ENABLED: ${UARM_ENGRAM_ENABLED:-1}', overlay)
        self.assertIn('UARM_ENGRAM_STAGING: /state/engram/staging', overlay)

    def test_production_requires_explicit_separate_detention_and_publication(self):
        root = Path(self.temp.name)
        values = {'UARM_STATE':str(root), 'UARM_HARDWARE_ENABLED':'1',
                  'UARM_DRIVE':'/dev/sr0','UARM_GENERIC':'/dev/sg0',
                  'UARM_CAMERA':'/dev/video0','UARM_OLLAMA_URL':'http://127.0.0.1:11434',
                  'UARM_VISION_MODEL_1':'fixture-one','UARM_VISION_MODEL_2':'fixture-two'}
        with self.assertRaisesRegex(ConfigurationError,'explicit detention and publication'):
            load(self.env, environ=values)
        with self.assertRaisesRegex(ConfigurationError,'unsafe library_dir'):
            load(self.env, environ={**values,'UARM_DETENTION_DIR':'/srv/uarm/detained',
                                    'UARM_LIBRARY_DIR':'relative/path'})
        (root / 'redirect').symlink_to(root, target_is_directory=True)
        with self.assertRaisesRegex(ConfigurationError,'unsafe library_dir'):
            load(self.env, environ={**values,'UARM_DETENTION_DIR':'/srv/uarm/detained',
                                    'UARM_LIBRARY_DIR':str(root / 'redirect' / 'released')})
        with self.assertRaisesRegex(ConfigurationError,'must be separate'):
            load(self.env, environ={**values,'UARM_DETENTION_DIR':'/srv/uarm/detained',
                                    'UARM_LIBRARY_DIR':'/srv/uarm/detained/released'})
        config = load(self.env, environ={**values,'UARM_DETENTION_DIR':'/srv/uarm/detained',
                                         'UARM_LIBRARY_DIR':'/srv/uarm/released'})
        self.assertEqual(config.path('library_dir'),Path('/srv/uarm/released'))
