import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm import focus
from uarm.live_camera import Preview


class FocusTests(unittest.TestCase):
    def test_supported_range_and_unsupported_controls(self):
        listing = '''focus_absolute 0x009a090a (int) : min=10 max=250 step=5 default=10 value=70 flags=has-min-max
focus_automatic_continuous 0x009a090c (bool) : default=1 value=0'''
        with patch('uarm.focus.subprocess.run') as run:
            run.return_value.stdout = listing
            supported = focus.controls('/dev/video0')
        self.assertEqual(supported['focus_absolute']['step'], 5)
        self.assertNotIn('focus_auto', supported)
        focus.validate({'mode':'manual','manual_position':70}, supported)
        for value in (11, 255, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                focus.validate({'mode':'manual','manual_position':value}, supported)

    def test_switch_rollback_and_reset_without_stream_restart(self):
        supported = {'focus_automatic_continuous': {'value':1},
                     'focus_absolute': {'min':0,'max':255,'step':1,'value':70,'inactive':False}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            real_stat = os.stat
            def fake_stat(name, *args, **kwargs):
                return (SimpleNamespace(st_mode=0) if str(name) == '/dev/video0'
                        else real_stat(name, *args, **kwargs))
            with patch('uarm.live_camera.os.stat', side_effect=fake_stat), \
                 patch('uarm.live_camera.stat.S_ISCHR', return_value=True):
                with Preview(root/'camera-preview.sock','/dev/video0') as server:
                    with patch('uarm.focus.controls', return_value=supported), \
                         patch('uarm.focus.apply') as apply:
                        server.configure_focus('save', {'mode':'manual','manual_position':85})
                        self.assertEqual(server.focus_config['manual_position'],85)
                        self.assertEqual(json.loads(focus.paths(root)[1].read_text())['manual_position'],70)
                        self.assertEqual(server.configure_focus('restore')['config']['mode'],'auto')
                        self.assertEqual(server.configure_focus('reset')['config']['mode'],'auto')
                        self.assertEqual(apply.call_count,3)
                        with server.busy:
                            with self.assertRaisesRegex(ValueError,'capture'):
                                server.configure_focus('save', {'mode':'manual','manual_position':90})
