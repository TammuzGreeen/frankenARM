"""Foreground persistent benchmark monitor; never starts without explicit mode.

Closing an already-closed drive on restart cannot start another run. No tray
motor controls, ejection, production publication or library mounts exist here.
"""
import argparse
import asyncio
import json
import os
import time
import uuid
from pathlib import Path

from .benchmark import BenchmarkMode, InsertionGate, durable_json, history, load_masterlists, reconcile_runs, run_benchmark
from .config import load
from .engram import EngramClient
from .extract import AudioCD
from .camera import Baseline, difference
from .hardware import DriveLease, capture_snapshot, checked_snapshot, qualify_drive, eject_scsi, rip_once
from .tray import LinuxTrayReader
from .supervision import await_continue, continue_run, inspect, process_start
from .vision import two_local


class BenchmarkMonitor:
    def __init__(self, reader, capture, process, *, samples=3, interval=2, sample=None, settle=0,
                  threshold=14, calibration_timeout=60, stable_samples=1,
                  require_empty_confirmation=False):
        self.reader, self.capture, self.process = reader, capture, process
        self.gate = InsertionGate(samples=samples)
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

    async def step(self, *, now=None):
        now = time.monotonic() if now is None else now
        raw = self.reader()
        signal = self.gate.poll(raw)
        if signal == 'open' and self.baseline:
            self.baseline.reference = None
            self.empty_frames.clear()
            self.opened_at = now
            self.calibration_expired = False
            self.last_disc_frame, self.stable_disc_frames = None, 0
            self.empty_verified = not self.require_empty_confirmation
        if self.baseline and raw == 2 and self.gate.known == 'open' and self.gate.opened:
            if not self.empty_verified:
                return signal if signal == 'open' else 'awaiting_empty_tray_confirmation'
            if self.calibration_expired:
                return signal
            if (self.baseline.reference is None and self.opened_at is not None and
                    now - self.opened_at > self.calibration_timeout):
                self.calibration_expired = True
                self.gate.photo = None
                return 'empty_calibration_failed'
            if self.opened_at is None or now - self.opened_at < self.settle:
                return signal
            gray = await self.sample()
            if self.baseline.reference is None:
                self.empty_frames.append(gray)
                if len(self.empty_frames) >= 3:
                    try:
                        self.baseline.calibrate(self.empty_frames[-3:])
                        return 'ready_empty_tray'
                    except ValueError:
                        self.empty_frames = self.empty_frames[-2:]
                return signal
            if not self.baseline.inserted(gray):
                self.gate.photo = None
                self.last_disc_frame, self.stable_disc_frames = None, 0
                return signal
            self.stable_disc_frames = (self.stable_disc_frames + 1
                if self.last_disc_frame is not None and difference(self.last_disc_frame, gray) < 3 else 1)
            self.last_disc_frame = gray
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
            models[0] == models[1] or engram is None):
        raise ValueError('benchmark requires enabled mode, two local models and isolated Engram')
    drive, generic, camera = (marker[key] for key in ('drive', 'generic', 'camera'))
    state = mode.root
    status = state / 'monitor-status.json'
    tray_request = state / 'tray-request.json'
    empty_session_path = state / 'empty-tray.json'
    empty_confirmation = state / 'empty-tray-confirm.json'
    preview = state / 'preview.jpg'
    outstanding = reconcile_runs(state)
    if outstanding:
        durable_json(status, {'state': 'reconciliation_required', 'outstanding_run_ids': outstanding})
    async def take_photo():
        return await capture_snapshot(state, camera, with_metrics=True,
            with_original=True,
            camera_options={'rotation': int(config.camera_rotation), 'roi': config.camera_roi,
                'width': config.camera_width, 'height': config.camera_height,
                'fps': config.camera_fps, 'input_format': config.camera_input_format})

    async def sample_camera():
        _, gray, frame = await capture_snapshot(state, camera, with_metrics=True,
            save=False, with_frame=True,
            camera_options={'rotation': int(config.camera_rotation), 'roi': config.camera_roi,
                'width': config.camera_width, 'height': config.camera_height,
                'fps': config.camera_fps, 'input_format': config.camera_input_format})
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
        return gray

    async def process(photo):
        begun = time.time()
        insertion_id = uuid.uuid4().hex
        session = uuid.uuid4().hex
        pending_path = state / 'insertions' / (insertion_id + '.json')
        pending = {'run_id': insertion_id, 'at': begun, 'photo': photo.name,
                   'session': session, 'supervisor_pid': os.getpid(),
                   'supervisor_start': process_start(os.getpid()),
                   'state': 'recognizing'}
        durable_json(pending_path, pending)
        durable_json(status, {'state': 'recognizing', 'run_id': insertion_id,
                              'photo': photo.name, 'at': begun})
        # The copied photo is the only image sent to the two local models.
        observations = await two_local(ollama, models, [photo],
            timeout=config.model_timeout if config else 90,
            prompt_file=config.path('prompt_file') if config else None,
            max_image_bytes=config.image_max_bytes if config else 8 * 1024 * 1024)
        durable_json(state / 'insertions' / (insertion_id + '-vision.json'),
                      {'run_id': insertion_id, 'at': begun, 'photo': str(photo),
                       'observations': observations})
        references = load_masterlists(masterlist_dir or state / 'masterlists')
        supervised = config.benchmark_supervised
        durable_json(pending_path, {**pending,
            'state': 'awaiting_operator' if supervised else 'recognized_auto_continue',
            'vision': observations, 'masterlist_candidates': references,
            'disc_readiness': ('CDS_DISC_OK; unqualified until operator checks photo' if supervised
                               else 'CDS_DISC_OK; no operator photo attestation')})
        durable_json(status, {'state': 'awaiting_operator' if supervised else 'auto_continuing',
                             'run_id': insertion_id, 'photo': photo.name, 'at': time.time()})
        if supervised:
            await await_continue(state, insertion_id, reader=LinuxTrayReader(drive),
                                 enabled=mode.enabled, interval=poll_seconds)
        if not mode.enabled() or LinuxTrayReader(drive)() != 4:
            raise ValueError('benchmark disabled or disc no longer ready after approval')
        qualify_drive(drive, generic)
        category = await detect_category(state, drive, observations)
        async def recorded(_cycle):
            return observations
        report, cleaned = await run_benchmark(state, camera=camera, snapshot=photo,
            run_id=insertion_id,
            rip=rip_once, engram=engram, drive=drive, generic=generic,
            category=category, makemkv=makemkv, makemkv_settings=makemkv_settings,
            ollama=ollama, models=models, recognize=recorded, confirm_photo_disc=supervised,
            masterlist=references, config=config)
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
                                 require_empty_confirmation=True)
    with DriveLease(state):
        durable_json(state / 'preview-session.json', {'started_at': time.time()})
        durable_json(status, {'state': 'monitoring', 'at': time.time(),
            'calibration': 'requires empty open tray; not yet verified',
            'operator_action': 'open tray while empty, allow stable calibration, then insert one disc'})
        while mode.enabled():
            try:
                qualify_drive(drive, generic)
                # Engram privacy is rechecked by the adapter before importing;
                # don't start another disc when the service is unavailable.
                config_result = await asyncio.to_thread(engram.request, 'GET', '/api/config')
                if (not isinstance(config_result, dict) or any(config_result.get(flag) is not False
                        for flag in ('enable_fingerprint_contributions',
                                     'discdb_contributions_enabled', 'fingerprint_disclosure_accepted'))):
                    raise ValueError('Engram privacy settings unavailable or enabled')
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
                if not monitor.empty_verified and empty_session_path.is_file() and not empty_session_path.is_symlink():
                    session = json.loads(empty_session_path.read_text())
                    if empty_confirmation.is_symlink():
                        raise ValueError('unsafe empty-tray confirmation')
                    if empty_confirmation.is_file():
                        approval = json.loads(empty_confirmation.read_text())
                        if (approval.get('operator_confirmed_empty') is True and
                                approval.get('session') == session.get('session') and
                                session.get('supervisor_pid') == os.getpid() and
                                session.get('supervisor_start') == process_start(os.getpid())):
                            monitor.empty_verified = True
                            monitor.opened_at = time.monotonic()  # Calibration timeout starts after operator confirms empty.
                            durable_json(status, {'state': 'calibrating_empty_tray', 'at': time.time(),
                                'calibration': 'operator confirmed empty tray; measuring stable frames'})
                event = await monitor.step()
                if isinstance(event, dict):
                    durable_json(status, {'state': 'completed_or_blocked', 'at': time.time(), **event})
                elif event == 'open':
                    session = uuid.uuid4().hex
                    durable_json(empty_session_path, {'session': session,
                        'supervisor_pid': os.getpid(), 'supervisor_start': process_start(os.getpid())})
                    durable_json(status, {'state': 'awaiting_empty_tray', 'at': time.time(),
                        'empty_tray_session': session,
                        'operator_action': 'remove the disc and confirm the open tray is empty before calibration'})
                elif event == 'awaiting_empty_tray_confirmation':
                    pass  # Keep the exact open-tray session; never calibrate an unconfirmed disc.
                elif event == 'ready_empty_tray':
                    durable_json(status, {'state': 'ready_for_disc', 'at': time.time(),
                        'calibration': 'three stable empty-tray frames; insert disc and wait for stable capture before closing'})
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
                        # No camera process remains after capture returned. Bind
                        # the exact retained JPEG before touching the drive.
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
