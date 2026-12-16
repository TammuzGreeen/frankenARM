import tempfile
import os
import unittest
import json
import socket
import threading
import subprocess
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.live_camera import Preview, PreviewHandler, apply_camera_settings, derivative
from uarm.capture_quality import Selection, WIDTH, HEIGHT, analyze, metrics


class LiveCameraTests(unittest.TestCase):
    def test_full_frame_capture_protocol_passes_through_without_hardware(self):
        frame = b'\xff\xd8' + b'unmodified-host-frame' * 40 + b'\xff\xd9'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'camera-preview.sock'
            real_stat = os.stat
            def stat(path, *args, **kwargs):
                return SimpleNamespace(st_mode=0) if str(path) == '/dev/video0' else real_stat(path, *args, **kwargs)
            with patch('uarm.live_camera.os.stat', side_effect=stat), \
                 patch('uarm.live_camera.stat.S_ISCHR', return_value=True), \
                 patch.object(Preview, '_camera_loop', lambda server: server.stop.wait(4)):
                with Preview(path, '/dev/video0') as server:
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    try:
                        with patch('uarm.hardware.owner_free'), patch.object(PreviewHandler, 'capture',
                                autospec=True) as capture:
                            def send(handler):
                                meta = json.dumps({'frame_encoding':'mjpeg_passthrough',
                                    'qualification':{'status':'qualified'}}).encode()
                                handler.request.sendall(b'FRAME\n' + len(meta).to_bytes(4,'big') + meta +
                                    len(frame).to_bytes(4,'big') + frame +
                                    len(frame).to_bytes(4,'big') + frame)
                            capture.side_effect = send
                            with socket.socket(socket.AF_UNIX) as client:
                                client.settimeout(3)
                                client.connect(str(path))
                                client.sendall(b'CAPTURE\n')
                                def exact(length):
                                    data = bytearray()
                                    while len(data) < length:
                                        data.extend(client.recv(length-len(data)))
                                    return bytes(data)
                                self.assertEqual(exact(6), b'FRAME\n')
                                size = int.from_bytes(exact(4), 'big')
                                metadata = json.loads(exact(size))
                                self.assertEqual(metadata['frame_encoding'], 'mjpeg_passthrough')
                                self.assertEqual(exact(int.from_bytes(exact(4), 'big')), frame)
                                self.assertEqual(exact(int.from_bytes(exact(4), 'big')), frame)
                            capture.assert_called_once()
                    finally:
                        server.shutdown()
                        worker.join(timeout=4)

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

    def test_stable_streak_selects_sharpest_after_warmup_and_rejects_blur(self):
        import random
        rng = random.Random(4)
        texture = bytes(rng.randrange(50, 190) for _ in range(WIDTH * HEIGHT))
        blur = bytes([100] * (WIDTH * HEIGHT))
        selection = Selection(warmup=2)
        for i in range(6):
            self.assertFalse(selection.observe(blur, b'blur', i * .2))
        for i in range(17):
            selected = selection.observe(texture, b'original-jpeg-' + str(i).encode(), 2.1 + i * .1)
        self.assertTrue(selected)
        report = selection.report()
        self.assertEqual(report['status'], 'qualified')
        self.assertGreaterEqual(report['selected_frame'], 18)
        self.assertEqual(report['frames_examined'], 23)
        self.assertEqual(selection.best['original'], b'original-jpeg-12')
        rejected = Selection(warmup=0)
        for i in range(20):
            rejected.observe(blur, b'blur', i)
        self.assertEqual(rejected.report()['status'], 'rejected')

    def test_label_sharpness_recorded_and_soft_frames_rejected(self):
        import random
        from uarm.capture_quality import fine_sharpness
        rng = random.Random(5)
        texture = bytes(rng.randrange(50, 190) for _ in range(WIDTH * HEIGHT))
        selection = Selection(warmup=0)
        for i in range(40):
            # Frames 3 and 9 are soft (autofocus hunting); the rest are sharp.
            fine = 12. if i in (3, 9) else 400. + i
            selection.observe(texture, b'jpeg%d' % i, i, fine)
        report = selection.report()
        self.assertGreaterEqual(report['soft_frames_rejected'], 2)
        self.assertEqual(report['peak_label_sharpness'], 439.)
        self.assertIn('label_sharpness', report['selected_metrics'])
        self.assertGreaterEqual(report['selected_metrics']['label_sharpness'], 400.)
        self.assertEqual(report['status'], 'qualified')
        self.assertTrue(callable(fine_sharpness))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_fine_sharpness_distinguishes_blur_at_native_resolution(self):
        import cv2
        import numpy as np
        rng = np.random.default_rng(1)
        sharp = (rng.integers(0, 256, (2160, 3840), dtype=np.uint8))
        soft = cv2.GaussianBlur(sharp, (0, 0), 4)
        from uarm.capture_quality import fine_sharpness
        enc = lambda img: cv2.imencode('.jpg', img)[1].tobytes()
        self.assertGreater(fine_sharpness(enc(sharp)), 10 * fine_sharpness(enc(soft)))

    def test_motion_breaks_qualification_streak(self):
        import random
        rng = random.Random(3)
        first = bytes(rng.randrange(50, 190) for _ in range(WIDTH * HEIGHT))
        second = bytes(255 - value for value in first)
        selection = Selection(warmup=0)
        for i in range(30):
            selection.observe(first if i % 2 else second, b'jpeg', i)
        self.assertEqual(selection.report()['status'], 'rejected')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_rotated_derivative_is_full_size_and_original_is_unchanged(self):
        source = subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i',
            'color=black:s=64x32:d=1','-vf','drawbox=x=0:y=0:w=16:h=16:color=white:t=fill',
            '-frames:v','1','-f','image2pipe','pipe:1'],capture_output=True,check=True).stdout
        result = subprocess.run(['ffmpeg','-loglevel','error','-i','pipe:0','-vf','hflip,vflip',
            '-frames:v','1','-q:v','2','-f','image2pipe','pipe:1'],input=source,capture_output=True,check=True)
        def pixels(data):
            return subprocess.run(['ffmpeg','-loglevel','error','-i','pipe:0',
                '-frames:v','1','-pix_fmt','gray','-f','rawvideo','pipe:1'],
                input=data,capture_output=True,check=True).stdout
        before, after = pixels(source), pixels(result.stdout)
        self.assertEqual(len(before), 64*32)
        self.assertEqual(len(after), len(before))
        self.assertGreater(before[4*64+4], 200)
        self.assertLess(after[4*64+4], 60)
        self.assertGreater(after[27*64+59], 200)

    def test_calibration_is_explicit_and_verified_on_restart(self):
        from uarm import focus
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / 'benchmark-v3-webcam' / 'camera-calibration'
            directory.mkdir(parents=True)
            path = directory / 'optimal.json'
            path.write_text(json.dumps({'device':'/dev/video0','controls':
                {'focus_automatic_continuous':0,'focus_absolute':70,'auto_exposure':3}}))
            supported = {'focus_automatic_continuous': {'value':0},
                         'focus_absolute': {'min':0,'max':255,'step':1,'value':70,'inactive':False}}
            with patch('uarm.focus.controls', return_value=supported), patch('uarm.focus.apply') as apply:
                self.assertEqual(apply_camera_settings(root, '/dev/video0')['mode'], 'auto')
                self.assertEqual(apply.call_args.args[1]['manual_position'], 70)
                focus.persist(focus.paths(root)[0],
                    {'device':'/dev/video0','mode':'manual','manual_position':80})
                self.assertEqual(apply_camera_settings(root, '/dev/video0')['manual_position'],80)
            with self.assertRaises(ValueError):
                focus.validate({'mode':'manual','manual_position':256},supported)
            supported['focus_absolute']['step'] = 5
            with self.assertRaises(ValueError):
                focus.validate({'mode':'manual','manual_position':71},supported)

    def test_sparse_print_is_qualified_but_gaussian_blur_is_not(self):
        import cv2
        import numpy as np
        sparse = np.full((HEIGHT, WIDTH), 230, np.uint8)
        cv2.putText(sparse, 'DISC 1', (140,170), cv2.FONT_HERSHEY_SIMPLEX, .55, 30, 1, cv2.LINE_AA)
        blur = cv2.GaussianBlur(sparse, (0,0), 3)
        for image, passed in ((sparse, True), (blur, False)):
            with self.subTest(passed=passed):
                selection = Selection(warmup=0)
                for i in range(17):
                    selection.observe(image, b'\xff\xd8sparse\xff\xd9', i*.1)
                self.assertEqual(selection.report()['status'] == 'qualified', passed)
        self.assertLess(metrics(sparse)['sharpness'], 550)

    def test_native_jpeg_rotation_crop_and_bounded_fresh_frame(self):
        import cv2
        import numpy as np
        native = np.full((2160,3840,3), 30, np.uint8)
        native[:300,:300] = 255
        ok, encoded = cv2.imencode('.jpg', native)
        self.assertTrue(ok)
        original = encoded.tobytes()
        rotated = derivative(original)
        crop = derivative(original, roi=(.15,.1,.85,.9), width=1280)
        self.assertEqual(original, encoded.tobytes())
        self.assertEqual(cv2.imdecode(np.frombuffer(rotated,np.uint8),1).shape[:2], (2160,3840))
        self.assertEqual(cv2.imdecode(np.frombuffer(crop,np.uint8),1).shape[1], 1280)
        before = cv2.imdecode(np.frombuffer(original,np.uint8),1)
        after = cv2.imdecode(np.frombuffer(rotated,np.uint8),1)
        self.assertGreater(before[50,50,0], 240)
        self.assertGreater(after[-50,-50,0], 240)
        self.assertLess(after[50,50,0], 60)
        self.assertEqual(analyze(original).shape, (360,640))
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/'camera-preview.sock'
            real_stat = os.stat
            def fake_stat(path,*a,**kw):
                return SimpleNamespace(st_mode=0) if str(path)=='/dev/video0' else real_stat(path,*a,**kw)
            with patch('uarm.live_camera.os.stat', side_effect=fake_stat), patch('uarm.live_camera.stat.S_ISCHR', return_value=True):
                with Preview(p,'/dev/video0') as server:
                    with server.condition:
                        server.sequence=50
                        server.latest=(50, __import__('time').monotonic()-2, original)
                    self.assertIsNone(server.fresh(49, timeout=.01))
                    with server.condition:
                        server.sequence=51
                        server.latest=(51, __import__('time').monotonic(), original)
                    self.assertEqual(server.fresh(50, timeout=.01)[2], original)

    def test_camera_disconnect_clears_old_frame_and_reconnects_without_hardware(self):
        first, second = b'\xff\xd8'+b'first'*120+b'\xff\xd9', b'\xff\xd8'+b'second'*120+b'\xff\xd9'
        release = threading.Event()
        launches = []
        class FakeProcess:
            def __init__(self, frame, keep_open=False):
                self.frame = frame
                out_read, out_write = os.pipe()
                err_read, err_write = os.pipe()
                self.stdout = os.fdopen(out_read, 'rb', buffering=0)
                self.stderr = os.fdopen(err_read, 'rb', buffering=0)
                os.write(out_write, frame)
                self.writer = out_write if keep_open else None
                if not keep_open:
                    os.close(out_write)
                os.close(err_write)
            def poll(self):return None if self.writer is not None else 0
            def kill(self):
                if self.writer is not None:
                    os.close(self.writer)
                    self.writer = None
            def wait(self, timeout=5):return 0
        def launch(*args, **kwargs):
            if len(launches) == 1:
                release.wait(3)
            if len(launches) >= 2:
                raise OSError('no third fake stream')
            process = FakeProcess((first,second)[len(launches)], keep_open=len(launches)==1)
            launches.append(process)
            return process
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'camera-preview.sock'
            real_stat=os.stat
            def fake_stat(name,*args,**kwargs):
                return SimpleNamespace(st_mode=0) if str(name)=='/dev/video0' else real_stat(name,*args,**kwargs)
            with patch('uarm.live_camera.os.stat',side_effect=fake_stat), \
                 patch('uarm.live_camera.stat.S_ISCHR',return_value=True), \
                 patch('uarm.hardware.owner_free'), patch('uarm.live_camera.subprocess.Popen',side_effect=launch):
                with Preview(path,'/dev/video0') as server:
                    worker=threading.Thread(target=server.serve_forever,daemon=True)
                    worker.start()
                    try:
                        with server.condition:
                            self.assertTrue(server.condition.wait_for(lambda:server.sequence>=1, timeout=3))
                            self.assertTrue(server.condition.wait_for(lambda:server.latest is None, timeout=3))
                        self.assertIsNone(server.fresh(0,.01))
                        release.set()
                        with server.condition:
                            self.assertTrue(server.condition.wait_for(lambda:server.sequence>=2, timeout=4))
                        self.assertEqual(server.fresh(1,.1)[2],second)
                        self.assertEqual(len(launches),2)
                    finally:
                        release.set()
                        server.shutdown()
                        worker.join(timeout=4)

    def test_one_mocked_stream_serves_preview_manual_and_automatic_samples(self):
        import cv2
        import numpy as np
        image = np.full((2160,3840,3), 120, np.uint8)
        cv2.putText(image,'DISC 1',(1350,930),cv2.FONT_HERSHEY_SIMPLEX,6,(250,250,250),18)
        ok, encoded = cv2.imencode('.jpg',image)
        self.assertTrue(ok)
        native = encoded.tobytes()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'camera-preview.sock'
            real_stat = os.stat
            def fake_stat(name,*args,**kwargs):
                return SimpleNamespace(st_mode=0) if str(name)=='/dev/video0' else real_stat(name,*args,**kwargs)
            def mock_stream(server):
                server.input_log = 'Stream #0:0: Video: mjpeg, yuvj422p, 3840x2160, 15 fps'
                while not server.stop.wait(.07):
                    with server.condition:
                        server.sequence += 1
                        server.latest = (server.sequence,__import__('time').monotonic(),native)
                        server.condition.notify_all()
            def exact(conn,n):
                data=bytearray()
                while len(data)<n:
                    part=conn.recv(n-len(data))
                    if not part:raise ValueError('mock stream disconnected')
                    data.extend(part)
                return bytes(data)
            with patch('uarm.live_camera.os.stat',side_effect=fake_stat), \
                 patch('uarm.live_camera.stat.S_ISCHR',return_value=True), \
                 patch.object(Preview,'_camera_loop',mock_stream), \
                 patch('uarm.live_camera.subprocess.Popen') as popen, \
                 patch('uarm.live_camera.subprocess.run',
                       return_value=SimpleNamespace(returncode=0,stdout='')) as controls:
                with Preview(path,'/dev/video0') as server:
                    worker=threading.Thread(target=server.serve_forever,daemon=True)
                    worker.start()
                    try:
                        with socket.socket(socket.AF_UNIX) as preview:
                            preview.settimeout(8);preview.connect(str(path));preview.sendall(b'PREVIEW\n')
                            self.assertEqual(exact(preview,6),b'READY\n')
                            self.assertIn(b'--frame',preview.recv(80))
                        with socket.socket(socket.AF_UNIX) as capture:
                            capture.settimeout(45);capture.connect(str(path));capture.sendall(b'CAPTURE\n')
                            self.assertEqual(exact(capture,6),b'FRAME\n')
                            meta=json.loads(exact(capture,int.from_bytes(exact(capture,4),'big')))
                            self.assertEqual(meta['qualification']['status'],'qualified')
                            self.assertEqual(exact(capture,int.from_bytes(exact(capture,4),'big')),native)
                            inspection=exact(capture,int.from_bytes(exact(capture,4),'big'))
                            self.assertEqual(cv2.imdecode(np.frombuffer(inspection,np.uint8),1).shape[:2],(2160,3840))
                            crop=exact(capture,int.from_bytes(exact(capture,4),'big'))
                            self.assertEqual(cv2.imdecode(np.frombuffer(crop,np.uint8),1).shape[1],1280)
                        # The supervisor samples the same stream; no mode gates it.
                        with socket.socket(socket.AF_UNIX) as sample:
                            sample.settimeout(8);sample.connect(str(path));sample.sendall(b'SAMPLE\n')
                            self.assertEqual(exact(sample,5),b'SAMP\n')
                            report=json.loads(exact(sample,int.from_bytes(exact(sample,4),'big')))
                            self.assertEqual(report['negotiated']['pixel_format'],'MJPG')
                            self.assertEqual(len(exact(sample,4096)),4096)
                            self.assertEqual(len(exact(sample,16000)),16000)
                            crop=exact(sample,int.from_bytes(exact(sample,4),'big'))
                            self.assertEqual(cv2.imdecode(np.frombuffer(crop,np.uint8),1).shape[1],1280)
                            self.assertEqual(exact(sample,int.from_bytes(exact(sample,4),'big')),native)
                        popen.assert_not_called()
                        controls.assert_called()
                    finally:
                        server.shutdown()
                        worker.join(timeout=4)
