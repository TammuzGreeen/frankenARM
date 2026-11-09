import tempfile
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.live_camera import Preview


class LiveCameraTests(unittest.TestCase):
    def test_host_socket_validation_and_lifetime_without_opening_camera(self):
        with tempfile.TemporaryDirectory() as folder:
            socket = Path(folder) / 'camera-preview.sock'
            with self.assertRaises(ValueError):
                Preview(socket, '/tmp/video0')
            real_stat = os.stat
            def stat(path, *args, **kwargs):
                return SimpleNamespace(st_mode=0) if str(path) == '/dev/video0' else real_stat(path, *args, **kwargs)
            with patch('uarm.live_camera.os.stat', side_effect=stat), patch('uarm.live_camera.stat.S_ISCHR', return_value=True):
                with self.assertRaises(ValueError):
                    Preview(socket, '/dev/video0', roi='1,0,0,1')
                with Preview(socket, '/dev/video0'):
                    self.assertTrue(socket.exists())
                    with self.assertRaises(ValueError):
                        Preview(socket, '/dev/video0')
            self.assertFalse(socket.exists())
