"""Foreground persistent benchmark monitor; never starts without explicit mode.

Closing an already-closed drive on restart cannot start another run. No tray
motor controls, ejection, production publication or library mounts exist here.
"""
import argparse
import asyncio
import hashlib
import json
import os
import socket
import time
import uuid
from pathlib import Path

from .benchmark import BenchmarkMode, InsertionGate, durable_json, history, load_masterlists, reconcile_runs, run_benchmark
from .config import load
from .engram import EngramClient
from .extract import AudioCD
from .camera import Baseline, difference, frame_quality
from .hardware import DriveLease, checked_snapshot, qualify_drive, eject_scsi, rip_once
from .tray import LinuxTrayReader
from .supervision import await_continue, continue_run, inspect, process_start
from .vision import two_local


async def retain_pair(state, samples):
    """Retain both stable originals/crops before any tray close command."""
    from .camera import Webcam
    if len(samples) != 2:
        raise ValueError('two stable samples required')
    folder = Path(state) / 'snapshots'
    name = 'disc-' + uuid.uuid4().hex
    provenance = []
    from .live_camera import derivative
    for i, sample in enumerate(samples):
        _, crop, original = sample[:3]
        suffix = '' if i == 0 else '-second'
        Webcam.save(crop, folder, name + suffix + '.jpg')
        Webcam.save(original, folder, name + suffix + '-full.jpg')
        # The model input retains its historical name and bytes. Inspection is
        # separate from both it and the untouched native camera JPEG.
        if original.startswith(b'\xff\xd8') and len(original) > 10000:
            inspection = derivative(original, rotation=sample[3].get('rotation', 180) if len(sample)>3 else 180)
            Webcam.save(inspection, folder, name + suffix + '-inspection.jpg')
            provenance.append({'original': name+suffix+'-full.jpg', 'original_sha256': hashlib.sha256(original).hexdigest(),
                'model_input': name+suffix+'.jpg', 'model_input_sha256': hashlib.sha256(crop).hexdigest(),
                'inspection': name+suffix+'-inspection.jpg', 'inspection_sha256': hashlib.sha256(inspection).hexdigest(),
                'rotation': sample[3].get('rotation', 180) if len(sample)>3 else 180,
                'model_roi': sample[3].get('roi', (0.15,0.1,0.85,0.9)) if len(sample)>3 else None,
                'model_width': 1280,
                'quality': sample[3] if len(sample)>3 else None})
    if provenance:
        for item in provenance:
            if item['quality']:
                item['quality'] = {k:v for k,v in item['quality'].items() if k != 'motion_view'}
        durable_json(folder / (name + '.json'), {'samples': provenance, 'capture': 'shared native MJPEG'})
    return checked_snapshot(state, name + '.jpg')


class BenchmarkMonitor:
    def __init__(self, reader, capture, process, *, samples=3, interval=2, sample=None, settle=0,
                   threshold=14, calibration_timeout=60, stable_samples=1,
                   require_empty_confirmation=False, capture_pair=None,
                   require_fresh_opening=False, calibration_samples=3):
        self.reader, self.capture, self.process = reader, capture, process
        self.gate = InsertionGate(samples=samples, require_fresh_opening=require_fresh_opening)
        self.interval = interval
        self.last_photo = 0
        self.sample = sample
        self.baseline = Baseline(detection_threshold=threshold) if sample else None
        self.empty_frames = []
        self.settle, self.opened_at = settle, None
        self.calibration_timeout, self.stable_samples = calibration_timeout, stable_samples
        self.calibration_expired = False
        self.last_disc_frame, self.stable_disc_frames = None, 0
        self.require_empty_confirmation = require_empty_confirmation
        self.empty_verified = not require_empty_confirmation
        self.capture_pair = capture_pair
        self.disc_samples = []
        self.calibration_samples = calibration_samples
        self.closed_at = None
        self.baseline_sharpness = None
        self.last_motion_view = None
        self.empty_motion_view = None

    async def step(self, *, now=None):
        now = time.monotonic() if now is None else now
        raw = self.reader()
        signal = self.gate.poll(raw)
        if signal == 'waiting_for_disc_ready':
            self.closed_at = now
        if (raw == 1 and self.gate.opened and self.gate.photo is not None and
                self.closed_at is not None and now - self.closed_at > 60):
            self.gate.opened = False
            self.gate.photo = None
            return 'disc_ready_timeout'
        if signal == 'open' and self.baseline:
            self.baseline.reference = None
            self.empty_frames.clear()
            self.opened_at = now
            self.calibration_expired = False
            self.last_disc_frame, self.stable_disc_frames = None, 0
            self.empty_verified = not self.require_empty_confirmation
            self.disc_samples = []
            self.closed_at = None
            self.baseline_sharpness = None
            self.last_motion_view = None
            self.empty_motion_view = None
        if signal == 'post_rip_open' and self.baseline:
            self.baseline.reference = None
            self.empty_frames.clear()
            self.opened_at = None
            self.disc_samples.clear()
            self.last_disc_frame, self.stable_disc_frames = None, 0
            self.baseline_sharpness = None
            self.last_motion_view = None
            self.empty_motion_view = None
        if self.baseline and raw == 2 and self.gate.known == 'open' and self.gate.opened:
            if not self.empty_verified:
                return signal if signal == 'open' else 'awaiting_empty_tray_confirmation'
            if self.gate.photo is not None:
                return signal  # Retained pair owns this opening; never sample/capture again.
            if self.calibration_expired:
                return signal
            if (self.baseline.reference is None and self.opened_at is not None and
                    now - self.opened_at > self.calibration_timeout):
                self.calibration_expired = True
                self.gate.photo = None
                return 'empty_calibration_failed'
            if self.opened_at is None or now - self.opened_at < self.settle:
                return signal
            reading = await self.sample()
            gray = reading[0] if isinstance(reading, tuple) else reading
            from .capture_quality import SEVERE_BLUR_FLOOR
            row = reading[3] if isinstance(reading, tuple) and len(reading) > 3 else None
            quality = (row['usable'] and row['sharpness'] >=
                (max(SEVERE_BLUR_FLOOR, min(40., (self.baseline_sharpness or 80.) * .5))
                 if self.baseline.reference is not None else SEVERE_BLUR_FLOOR)
                if row is not None else frame_quality(gray) if self.capture_pair else True)
            if self.baseline.reference is None:
                if not quality:
                    self.empty_frames.clear()
                    return signal
                if self.empty_frames and difference(self.empty_frames[-1], gray) > 8:
                    self.empty_frames.clear()
                self.empty_frames.append(gray)
                if len(self.empty_frames) >= self.calibration_samples:
                    try:
                        self.baseline.calibrate(self.empty_frames[-self.calibration_samples:])
                        if row is not None:
                            self.baseline_sharpness = row['sharpness']
                            self.empty_motion_view = row['motion_view']
                        return 'ready_empty_tray'
                    except ValueError:
                        self.empty_frames = self.empty_frames[-(self.calibration_samples - 1):]
                return signal
            if row is not None and self.empty_motion_view is not None:
                import numpy as np
                current = np.frombuffer(row['motion_view'],dtype=np.uint8).astype(np.float32)
                empty = np.frombuffer(self.empty_motion_view,dtype=np.uint8).astype(np.float32)
                row['change_fraction'] = round(float(np.mean(np.abs(current-empty)>25)),4)
                present = row['change_fraction'] > .12
            else:
                present = self.baseline.inserted(gray)
            if not present:
                self.gate.photo = None
                self.last_disc_frame, self.stable_disc_frames = None, 0
                self.disc_samples.clear()
                return signal
            if row is not None:
                import numpy as np
                small = np.frombuffer(row['motion_view'], dtype=np.uint8)
                stable = (self.last_motion_view is not None and
                    float(np.mean(np.abs(small.astype(np.float32) - self.last_motion_view))) < 3)
                self.last_motion_view = small.astype(np.float32)
            else:
                stable = self.last_disc_frame is not None and difference(self.last_disc_frame, gray) < 3
            self.stable_disc_frames = (self.stable_disc_frames + 1 if quality and stable
                                       else 1 if quality else 0)
            if self.stable_disc_frames <= 1:
                self.disc_samples.clear()  # No frame from a previous stable streak may enter the pair.
            self.last_disc_frame = gray
            if self.capture_pair:
                if self.stable_disc_frames >= 12 and self.stable_disc_frames <= 16:
                    self.disc_samples.append(reading)
                if self.stable_disc_frames < 16:
                    return 'disc_detected_settling'
                if len(self.disc_samples) < 2:
                    self.disc_samples.clear()
                    return 'disc_detected_settling'
                if row is not None:
                    selected = sorted(self.disc_samples, key=lambda sample: sample[3]['sharpness'], reverse=True)[:2]
                    self.gate.photo = await self.capture_pair(selected)
                else:
                    # Preserve legacy fixture behavior; real camera samples use
                    # the shared OpenCV quality row above.
                    self.gate.photo = await self.capture_pair((self.disc_samples[0], self.disc_samples[-1]))
                self.disc_samples.clear()
                return 'disc_photo_captured'
            if self.stable_disc_frames < self.stable_samples:
                return 'disc_detected_settling'
        captured_photo = False
        if raw == 2 and self.gate.known == 'open' and self.gate.opened and self.gate.photo is None and (
                signal == 'open' or now - self.last_photo >= self.interval):
            try:
                captured = await self.capture()
                if self.baseline:
                    photo, gray = captured
                    self.gate.photo = photo if self.baseline.inserted(gray) else None
                else:
                    self.gate.photo = captured
                captured_photo = self.gate.photo is not None
                self.last_photo = now
            except (OSError, ValueError, PermissionError):
                self.gate.photo = None
        if signal == 'inserted':
            return await self.process(self.gate.photo)
        if captured_photo:
            return 'disc_photo_captured'
        return signal


async def detect_category(root, drive, observations, *, reader=None):
    """Optical disc status decides audio versus data; a CDDB TOC never does."""
    disc_type = (reader or LinuxTrayReader(drive)).disc_type()
    if disc_type == 100:  # CDS_AUDIO: only this is confirmed CDDA.
        work = Path(root) / 'detection' / os.urandom(16).hex()
        work.mkdir(parents=True, exist_ok=False)
        await AudioCD(drive, enabled=True).toc(work)
        return ('audiobook' if all(isinstance(o, dict) and
                o.get('fields', {}).get('category') == 'audiobook' for o in observations)
                and len(observations) == 2 else 'music')
    if disc_type in (101, 102, 103, 104, 105):  # CDS_DATA_* / XA / MIXED
        return ('tv' if all(isinstance(o, dict) and o.get('fields', {}).get('category') == 'tv'
                 for o in observations) and len(observations) == 2 else 'movie')
    raise ValueError('optical media type unavailable; refusing to guess extraction mode')


async def run_forever(mode, *, makemkv, makemkv_settings, ollama, models, engram,
                      samples=3, poll_seconds=2, masterlist_dir=None, config=None):
    marker = json.loads(mode.path.read_text())
    if (not mode.enabled() or not ollama or len(models) != 2 or not all(models) or
            models[0] == models[1]):
        raise ValueError('benchmark requires enabled mode and two local models')
    drive, generic, camera = (marker[key] for key in ('drive', 'generic', 'camera'))
    state = mode.root
    status = state / 'monitor-status.json'
    tray_request = state / 'tray-request.json'
    preview = state / 'preview.jpg'
    outstanding = reconcile_runs(state)
    if outstanding:
        durable_json(status, {'state': 'reconciliation_required', 'outstanding_run_ids': outstanding})
    async def take_photo():
        # The automatic monitor must not open a second camera process.
        raise ValueError('shared camera samples are required for automatic capture')

    def receive_sample():
        path = mode.root.parent / 'camera-preview.sock'
        if path.is_symlink() or not path.is_socket():
            raise ValueError('shared host camera unavailable')
        def exact(conn, count):
            data = bytearray()
            while len(data) < count:
                chunk = conn.recv(min(65536, count-len(data)))
                if not chunk:
                    raise ValueError('camera sample incomplete')
                data.extend(chunk)
            return bytes(data)
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(8)
            conn.connect(str(path))
            conn.sendall(b'SAMPLE\n')
            if exact(conn, 5) != b'SAMP\n':
                raise ValueError('shared camera sample unavailable')
            size = int.from_bytes(exact(conn, 4), 'big')
            if not 1 <= size <= 4096:
                raise ValueError('invalid camera sample metadata')
            info = json.loads(exact(conn, size))
            if info.get('negotiated') != {'width': 3840, 'height': 2160, 'pixel_format': 'MJPG',
                                          'fps': 15., 'source': 'FFmpeg V4L2 negotiated input log'}:
                raise ValueError('native shared camera negotiation unavailable')
            gray = exact(conn, 4096)
            motion = exact(conn, 16000)
            size = int.from_bytes(exact(conn, 4), 'big')
            if not 500 <= size <= 8 * 1024 * 1024:
                raise ValueError('invalid camera crop')
            crop = exact(conn, size)
            size = int.from_bytes(exact(conn, 4), 'big')
            if not 500 <= size <= 20 * 1024 * 1024:
                raise ValueError('invalid native camera JPEG')
            original = exact(conn, size)
        return gray, crop, original, {**info['metrics'], 'motion_view': motion,
                                       'roi': info['roi'], 'rotation': info['rotation']}

    async def sample_camera():
        gray, frame, original, quality = await asyncio.to_thread(receive_sample)
        if preview.is_symlink():
            raise ValueError('unsafe benchmark preview path')
        temporary = state / ('.preview-' + uuid.uuid4().hex + '.jpg')
        try:
            with temporary.open('xb') as output:
                output.write(frame)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, preview)
        finally:
            temporary.unlink(missing_ok=True)
        return gray, frame, original, quality

    async def process(photo):
        begun = time.time()
        insertion_id = uuid.uuid4().hex
        pending_path = state / 'insertions' / (insertion_id + '.json')
        pending = {'run_id': insertion_id, 'at': begun, 'photo': photo.name,
                   'supervisor_pid': os.getpid(), 'state': 'scan_and_recognition'}
        durable_json(pending_path, pending)
        durable_json(status, {'state': 'scanning_and_recognizing', 'run_id': insertion_id,
                               'photo': photo.name, 'at': begun})
        second = photo.with_name(photo.stem + '-second.jpg')
        if not second.is_file() or second.is_symlink():
            raise ValueError('second stable model input unavailable')
        references = load_masterlists(masterlist_dir or state / 'masterlists')
        vision_task = asyncio.create_task(two_local(ollama, models, [photo, second],
            timeout=config.model_timeout if config else 90,
            prompt_file=config.path('prompt_file') if config else None,
            max_image_bytes=config.image_max_bytes if config else 8 * 1024 * 1024))
        reader = LinuxTrayReader(drive)
        try:
            ready = mode.enabled() and reader() == 4
            media = reader.disc_type() if ready else None
        except BaseException:
            vision_task.cancel()
            await asyncio.gather(vision_task, return_exceptions=True)
            raise
        if not ready:
            vision_task.cancel()
            await asyncio.gather(vision_task, return_exceptions=True)
            raise ValueError('benchmark disabled or disc no longer ready after closure')
        if media == 100:
            category = 'music'
        elif media in (101, 102, 103, 104, 105):
            category = 'movie'
        else:
            vision_task.cancel()
            await asyncio.gather(vision_task, return_exceptions=True)
            raise ValueError('optical media type unavailable; refusing scan')

        async def identified_category():
            observations = await vision_task
            if media == 100:
                return ('audiobook' if len(observations) == 2 and all(
                    o.get('fields', {}).get('category') == 'audiobook' for o in observations) else 'music')
            return ('tv' if len(observations) == 2 and all(
                o.get('fields', {}).get('category') == 'tv' for o in observations) else 'movie')

        async def recorded(_cycle):
            observations = await vision_task
            from .vision import reconcile
            decision = reconcile(observations, references=references)
            durable_json(state / 'insertions' / (insertion_id + '-vision.json'),
                {'run_id': insertion_id, 'at': begun, 'photo': str(photo), 'observations': observations})
            durable_json(state / 'insertions' / (insertion_id + '-decision.json'),
                {'run_id': insertion_id, 'decision': decision, 'at': time.time()})
            durable_json(pending_path, {**pending, 'state': 'observed',
                'vision': observations, 'vision_decision': decision,
                'masterlist_candidates': references})
            return observations
        try:
            report, cleaned = await run_benchmark(state, camera=camera, snapshot=photo,
                run_id=insertion_id, rip=rip_once, engram=engram, drive=drive, generic=generic,
                category=category, category_future=identified_category,
                makemkv=makemkv, makemkv_settings=makemkv_settings,
                ollama=ollama, models=models, recognize=recorded,
                auto_association=True, masterlist=references, config=config)
        finally:
            if not vision_task.done():
                vision_task.cancel()
                await asyncio.gather(vision_task, return_exceptions=True)
        from .benchmark_summary import summarize
        summary = summarize(report, cleaned)
        print(json.dumps({'benchmark_completed': summary}), flush=True)
        return {'run_id': report['run_id'], 'classification':
                [r['classification'] for r in report['results']], 'cleanup': cleaned,
                'summary': summary,
                'error': report['evidence'].get('tray_open_error', ''),
                'operator_action': ('tray did not confirm open; inspect mount/owner status and use guarded manual recovery'
                                    if report['evidence'].get('tray_open_error') else
                                    'remove ejected disc; wait for verified empty-tray calibration')}

    monitor = BenchmarkMonitor(LinuxTrayReader(drive), take_photo, process,
                                 samples=samples, interval=poll_seconds, sample=sample_camera,
                                 settle=config.camera_settle_seconds, threshold=config.recognition_threshold,
                                 calibration_timeout=config.camera_calibration_timeout,
                                  stable_samples=config.camera_stable_samples,
                                   capture_pair=lambda frames: retain_pair(state, frames),
                                   require_fresh_opening=True, calibration_samples=10)
    with DriveLease(state):
        durable_json(state / 'preview-session.json', {'started_at': time.time()})
        durable_json(status, {'state': 'monitoring', 'at': time.time(),
            'calibration': 'requires empty open tray; not yet verified',
            'operator_action': 'open tray while empty, allow stable calibration, then insert one disc'})
        while mode.enabled():
            try:
                qualify_drive(drive, generic)
                # EngramClient.analyze checks privacy before every import. A
                # disabled/unavailable service must not block optical access;
                # any failed import remains detained with no media cleanup.
                if tray_request.is_symlink():
                    raise ValueError('unsafe manual tray request')
                if tray_request.is_file():
                    request = json.loads(tray_request.read_text())
                    if request.get('state') == 'requested':
                        action = request.get('action')
                        if action not in ('open', 'close'):
                            raise ValueError('invalid manual tray request')
                        # Acknowledging before command prevents replay on restart.
                        durable_json(tray_request, {**request, 'state': 'attempting'})
                        try:
                            if action == 'close':
                                if monitor.gate.photo is None:
                                    raise ValueError('cannot close without this cycle’s retained photo')
                                checked_snapshot(state, monitor.gate.photo.name)
                                result = LinuxTrayReader(drive).command(action)
                            else:
                                result = eject_scsi(drive, generic)
                            durable_json(tray_request, {**request, **result, 'state': 'completed',
                                                        'finished_at': time.time(), 'drive': drive})
                        except (OSError, ValueError) as exc:
                            durable_json(tray_request, {**request, 'state': 'failed',
                                'error': type(exc).__name__ + ': ' + str(exc)[:160],
                                'finished_at': time.time()})
                        continue
                event = await monitor.step()
                if isinstance(event, dict):
                    durable_json(status, {'state': 'completed_or_blocked', 'at': time.time(), **event})
                elif event == 'open':
                    durable_json(status, {'state': 'calibrating_empty_tray', 'at': time.time(),
                        'calibration': 'fresh empty opening observed; measuring stable usable frames'})
                elif event == 'post_rip_open':
                    durable_json(status, {'state': 'awaiting_empty_tray_reset', 'at': time.time(),
                        'operator_action': 'remove ejected disc, close tray empty, then reopen empty for calibration'})
                elif event == 'ready_empty_tray':
                    durable_json(status, {'state': 'ready_for_disc', 'at': time.time(),
                        'calibration': 'ten stable empty-tray frames; insert disc and wait for stable capture before closing'})
                elif event == 'empty_calibration_failed':
                    durable_json(status, {'state': 'blocked', 'at': time.time(),
                        'error': 'empty tray did not calibrate within timeout; close, wait, reopen empty'})
                elif event == 'disc_detected_settling':
                    durable_json(status, {'state': 'disc_detected_settling', 'at': time.time(),
                        'calibration': 'disc detected; leave tray open while image stabilizes'})
                elif event == 'disc_photo_captured':
                    durable_json(status, {'state': 'disc_photo_captured', 'at': time.time(),
                        'operator_action': 'photograph retained; automatic close pending' if config.tray_auto
                                           else 'photograph retained; close tray to run both vision models'})
                    if config.tray_auto:
                        # The shared camera stays open. Bind the exact retained
                        # JPEG before the existing guarded drive transition.
                        checked_snapshot(state, monitor.gate.photo.name)
                        qualify_drive(drive, generic)
                        action = LinuxTrayReader(drive).command('close')
                        durable_json(state / 'tray-last-action.json', {**action, 'at': time.time(),
                            'photo': monitor.gate.photo.name, 'drive': drive})
                        durable_json(status, {'state': 'tray_closing', 'at': time.time(),
                            'photo': monitor.gate.photo.name, 'tray_action': 'close',
                            'operator_action': 'waiting for ready disc before recognition'})
                elif event == 'closed_without_photo':
                    durable_json(status, {'state': 'blocked', 'at': time.time(),
                                          'error': 'tray closed without a qualified photo'})
                elif event == 'disc_ready_timeout':
                    durable_json(status, {'state': 'blocked', 'at': time.time(),
                        'error': 'tray closed but disc never became ready; inspect drive before a fresh empty opening'})
            except Exception as exc:
                durable_json(status, {'state': 'blocked', 'at': time.time(),
                                       'error': type(exc).__name__ + ': ' + str(exc)[:160]})
            await asyncio.sleep(poll_seconds)


def main():
    parser = argparse.ArgumentParser(description='Persistent, fail-closed UARM benchmark')
    parser.add_argument('action', choices=('enable', 'start', 'run', 'status', 'history', 'inspect', 'continue', 'disable'))
    parser.add_argument('--state', help='override isolated benchmark directory from .env')
    parser.add_argument('--drive', help='override qualified drive from .env')
    parser.add_argument('--generic', help='override matching generic node from .env')
    parser.add_argument('--camera', help='override qualified camera from .env')
    parser.add_argument('--makemkv', help='override private executable from .env')
    parser.add_argument('--makemkv-settings', help='override private settings from .env')
    parser.add_argument('--run-id', help='exact insertion ID shown for supervised continuation')
    args = parser.parse_args()
    config = load(validate=args.action in ('enable', 'start', 'run'))
    mode = BenchmarkMode(args.state or config.benchmark_state_root)
    if args.action == 'status':
        status_path = mode.root / 'monitor-status.json'
        observed = (json.loads(status_path.read_text()) if status_path.is_file() and
                    not status_path.is_symlink() else {'state': 'not running'})
        print(json.dumps({'enabled': mode.enabled(), 'root': str(mode.root),
                          'runs': len(history(mode.root)), 'monitor': observed}))
    elif args.action == 'history':
        print(json.dumps(history(mode.root), indent=2))
    elif args.action == 'inspect':
        try:
            record = inspect(mode.root, args.run_id)
            print(json.dumps({'run_id': args.run_id, 'state': record['state'],
                'photo': str(mode.root / 'snapshots' / record['photo']),
                'vision': record.get('vision'),
                'masterlist_candidates': record.get('masterlist_candidates'),
                'disc_readiness': record.get('disc_readiness')}, indent=2))
        except (ValueError, KeyError, OSError) as exc:
            parser.error('supervised insertion unavailable: ' + type(exc).__name__)
    elif args.action == 'continue':
        if not mode.enabled():
            parser.error('benchmark mode is not enabled')
        try:
            print(json.dumps(continue_run(mode.root, args.run_id)))
        except ValueError as exc:
            parser.error(str(exc))
    elif args.action == 'enable':
        if not config.benchmark_enabled or not config.benchmark_autorun:
            parser.error('UARM_BENCHMARK_ENABLED=1 and UARM_BENCHMARK_AUTORUN=1 required')
        config.validate(hardware=True)
        mode.enable(drive=args.drive or config.drive, generic=args.generic or config.generic,
                    camera=args.camera or config.camera)
        print('Benchmark mode persists across restarts; no devices accessed by enable.')
    elif args.action == 'disable':
        mode.disable()  # Explicit operator instruction only; never automatic.
    else:
        if not config.benchmark_enabled or not config.benchmark_autorun:
            parser.error('benchmark not enabled in .env')
        config.validate(hardware=True)
        engram = None
        if config.engram_enabled:
            engram = EngramClient(config.engram_url, config.engram_staging,
                                  max_wait=config.engram_timeout,
                                  poll_seconds=config.engram_poll_seconds)
        asyncio.run(run_forever(mode, makemkv=args.makemkv or config.makemkv_path,
            makemkv_settings=args.makemkv_settings or config.makemkv_settings,
            ollama=config.ollama_url,
            models=(config.vision_model_1, config.vision_model_2),
            engram=engram, samples=config.tray_samples,
            poll_seconds=config.poll_seconds,
            masterlist_dir=config.path('masterlist_dir'), config=config))


if __name__ == '__main__':
    main()
