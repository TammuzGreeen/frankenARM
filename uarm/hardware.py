"""Opt-in, host-side single-drive runner. Importing this module never opens devices.

The existing Docker Web service deliberately has no device mappings. This runner
is a separate, foreground operation: it must not be launched from that Web UI.
"""
import argparse
import asyncio
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

from .camera import Webcam
from .extract import AudioCD, MakeMKV, audio_inventory, unlock_drive
from .real import run_real
from .scan import IncompleteScanError, scan_problems, unknown_disc_key
from .store import Store
from .vision import two_local


class QualificationError(RuntimeError):
    pass


def bookworm_linkage_command(install, image):
    """Check the *same* private library search path used for the actual rip."""
    return ['sudo', '-n', 'docker', 'run', '--rm', '--network', 'none',
            '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--mount',
            f'type=bind,src={install},dst=/uarm-tools,readonly',
            '-e', 'LD_LIBRARY_PATH=/uarm-tools/lib',
            '--entrypoint', '/usr/bin/ldd', image,
            '/uarm-tools/bin/makemkvcon']


def optical_processes(proc=Path('/proc')):
    """Detect orphaned readers before starting; never infer a dead job is done."""
    names = {'makemkvcon', 'mmgplsrv', 'cdparanoia', 'abcde'}
    for entry in proc.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            name = (entry / 'comm').read_text().strip()
        except FileNotFoundError:
            continue  # Process exited while listing.
        except OSError as exc:
            raise QualificationError('unable to inspect host process ownership') from exc
        if name in names:
            raise QualificationError('optical extraction process already running')


def owner_free(devices, *, runner=subprocess.run):
    """A missing sudo grant must never look like an owner-free device."""
    try:
        privilege = runner(['sudo', '-n', 'true'], timeout=10, check=False)
        if privilege.returncode != 0:
            raise QualificationError('privileged ownership inspection unavailable')
        owners = runner(['sudo', '-n', 'fuser', '-s', *map(str, devices)],
                        timeout=10, check=False, capture_output=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QualificationError('unable to inspect device owners') from exc
    if owners.returncode != 1 or getattr(owners, 'stderr', b''):
        raise QualificationError('device owner detected or ownership check failed')


def qualify_when_free(drive, generic, *, qualify=None, wait=20, interval=2,
                      clock=time.monotonic, sleep=time.sleep):
    """qualify_drive, tolerating a brief owner such as the OS probing a new disc.

    Only the ownership check is retried, for a bounded time; every attempt must
    pass all checks, so a persistent owner still fails closed.
    """
    qualify = qualify or qualify_drive
    deadline = clock() + wait
    while True:
        try:
            return qualify(drive, generic)
        except QualificationError as exc:
            if 'device owner detected' not in str(exc) or clock() >= deadline:
                raise
        sleep(interval)


def require_unmounted(drive, *, runner=subprocess.run):
    """Do not send CDROMEJECT when this exact block device is mounted."""
    try:
        result = runner(['findmnt', '-rn', '-S', str(drive), '-o', 'SOURCE'],
                        timeout=10, capture_output=True, text=True, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QualificationError('unable to inspect optical mounts') from exc
    if result.returncode == 0 and result.stdout.strip():
        raise QualificationError('optical medium mounted; refusing eject')
    if result.returncode != 1 or result.stderr:
        raise QualificationError('optical mount check failed')


def qualify_drive(drive, generic, *, root='/sys/class/block', dev_root='/dev',
                  fuser=subprocess.run, pid1=Path('/proc/1/comm'), processes=optical_processes):
    """Fail closed on mismatched nodes, multiple drives or uninspectable owners.

    fuser needs host visibility and root's ability to see other processes. The
    runner itself stays unprivileged and writes UARM state as its own user.
    This check is a preflight, not an OS-enforced reservation against legacy ARM.
    """
    drive, generic = Path(drive), Path(generic)
    if not re.fullmatch(r'sr\d+', drive.name) or not re.fullmatch(r'sg\d+', generic.name):
        raise QualificationError('only explicit /dev/srN and matching /dev/sgN accepted')
    if drive.parent != Path(dev_root) or generic.parent != Path(dev_root):
        raise QualificationError('device must be a direct node under /dev')
    if not stat.S_ISBLK(drive.lstat().st_mode) or not stat.S_ISCHR(generic.lstat().st_mode):
        raise QualificationError('invalid device node type or symlink')
    sysroot = Path(root)
    available = [p for p in sysroot.glob('sr*') if re.fullmatch(r'sr\d+', p.name)]
    if len(available) != 1 or available[0].name != drive.name:
        raise QualificationError('MakeMKV disc:0 requires exactly one optical drive')
    resolved = (sysroot / drive.name / 'device' / 'generic').resolve(strict=True)
    if resolved.name != generic.name or not (sysroot / drive.name / 'device' / 'generic').exists():
        raise QualificationError('SCSI generic node does not belong to optical drive')
    # In a container this would only inspect its own PID namespace: require the
    # host's real init as PID 1. No host PID sharing is added to Compose.
    if Path(pid1).read_text().strip() not in ('systemd', 'init'):
        raise QualificationError('host process namespace required for owner inspection')
    processes()
    owner_free((drive, generic), runner=fuser)
    return {'drive': str(drive), 'generic': str(generic), 'disc_index': 0}


def set_read_speed(drive, speed, *, runner=subprocess.run):
    """Ask the drive to cap its read speed (CD multiples); refuse to read if it cannot."""
    try:
        result = runner(['eject', '-x', str(speed), str(drive)],
                        capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QualificationError('unable to set the configured read speed') from exc
    if result.returncode != 0:
        raise QualificationError('drive refused the configured read speed: ' + result.stderr[-160:])


def eject_scsi(drive, generic, *, qualify=qualify_drive, runner=subprocess.run,
               reader=None, timeout=5, interval=.25):
    """Bounded non-forced SCSI eject; caller holds the UARM drive lease."""
    from .tray import LinuxTrayReader, TrayTransitionError
    qualify(drive, generic)
    require_unmounted(drive)
    reader = reader or LinuxTrayReader(drive)
    before = reader()
    if before != 4:
        raise QualificationError('disc not confirmed ready; refusing SCSI eject')
    unlocked = unlock_drive(drive, runner=runner)  # MakeMKV may leave the door locked.
    for attempt in (1, 2):
        try:
            command = runner(['eject', '-s', '-m', '-M', '-v', str(drive)],
                             capture_output=True, text=True, timeout=12, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise QualificationError('SCSI eject command unavailable or timed out') from exc
        output = {'method': 'eject -s (non-forced SCSI)', 'exit_code': command.returncode,
                  'stdout': command.stdout[-700:], 'stderr': command.stderr[-700:],
                  'unlocked_first': unlocked, 'attempts': attempt}
        if command.returncode != 0:
            raise QualificationError('SCSI eject failed: exit ' + str(command.returncode) +
                                     '; stderr: ' + output['stderr'][:160])
        deadline = time.monotonic() + timeout
        observed = None
        while True:
            try:
                observed = reader()
            except OSError:
                observed = None
            if observed == 2:
                return {'action': 'open', 'previous_status': before, 'observed_status': observed,
                        'physically_confirmed': True, **output}
            if time.monotonic() >= deadline:
                break
            time.sleep(min(interval, max(.001, deadline - time.monotonic())))
        if attempt == 2:
            raise TrayTransitionError('open', before, observed)
        # Accepted but the tray did not move: unlock once more and retry once.
        unlocked = unlock_drive(drive, runner=runner)


def recover_drive(drive, generic, *, qualify=qualify_drive, runner=subprocess.run,
                  reader=None, timeout=60, interval=1):
    """After a drive fault: unlock, re-qualify and wait until a disc reads as ready (4)."""
    from .tray import LinuxTrayReader
    reader = reader or LinuxTrayReader(drive)
    unlock_drive(drive, runner=runner)
    try:
        qualify(drive, generic)
    except QualificationError:
        return False
    deadline = time.monotonic() + timeout
    while True:
        try:
            if reader() == 4:
                return True
        except OSError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def require_space(root, *, minimum_bytes):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise QualificationError('unsafe detention root')
    if shutil.disk_usage(root).free < minimum_bytes:
        raise QualificationError('insufficient detention space')


AACS_KEY_UNKNOWN = 'AACS key unknown: MakeMKV has no hashed-key (HK) data for this disc'
AACS_KEY_REMEDY = ('import a current _private_data.tar from a desktop MakeMKV data folder '
                   'with "python3 -m uarm.config import-makemkv-keys --file <path>"; '
                   'no ripping attempted.')


def video_format(attributes):
    """Only a completed optical scan may establish a DVD/BD/UHD rip format."""
    label = str(attributes.get(1, '')).casefold().strip()
    return ({'ultra hd blu-ray disc':'uhd', 'uhd blu-ray disc':'uhd',
             'blu-ray disc':'blu-ray', 'bd-rom':'blu-ray',
             'dvd disc':'dvd', 'dvd-rom':'dvd'}.get(label))


async def capture_snapshot(state_root, camera, *, fuser=subprocess.run,
                           pid1=Path('/proc/1/comm'), webcam=Webcam, dev_root='/dev',
                            with_metrics=False, save=True, camera_options=None, with_frame=False,
                            with_original=False):
    """One operator-triggered photo; no drive/tray operation and no auto-close."""
    camera = Path(camera)
    if (camera.parent != Path(dev_root) or not re.fullmatch(r'video\d+', camera.name) or
            not stat.S_ISCHR(camera.lstat().st_mode) or
            Path(pid1).read_text().strip() not in ('systemd', 'init')):
        raise QualificationError('unqualified host camera device')
    if not shutil.which('ffmpeg'):
        raise QualificationError('camera encoder unavailable')
    shared_socket = Path(state_root).resolve() / 'camera-preview.sock'
    shared = not shared_socket.is_symlink() and shared_socket.is_socket()
    if not shared:
        owner_free((camera,), runner=fuser)
    folder = Path(state_root).resolve() / 'snapshots'
    if folder.is_symlink():
        raise QualificationError('unsafe snapshot directory')
    camera_reader = webcam(str(camera), enabled=True, **(camera_options or {}))
    if shared:
        from .camera_client import capture_host_frame
        import cv2
        import numpy as np
        original, metadata, inspection, frame = await asyncio.to_thread(capture_host_frame, shared_socket)
        if metadata['camera_device'] != str(camera):
            raise QualificationError('shared camera does not match configured device')
        decoded = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if decoded is None:
            raise QualificationError('shared disc crop unavailable')
        gray = cv2.resize(decoded, (64,64)).tobytes()
    elif with_original:
        frame, gray, original = await camera_reader.capture(with_original=True)
    else:
        frame, gray = await camera_reader.capture()
    saved = (webcam.save(frame, folder, 'disc-' + os.urandom(16).hex() + '.jpg')
             if save else None)
    if with_original and saved is not None:
        webcam.save(original, folder, saved.stem + '-full.jpg')
    if shared and saved is not None:
        if not with_original:
            webcam.save(original, folder, saved.stem + '-full.jpg')
        webcam.save(inspection, folder, saved.stem + '-inspection.jpg')
    return ((saved, gray, frame, original) if with_original else (saved, gray, frame)) if with_frame else (saved, gray) if with_metrics else saved


def retained_snapshot(root, filename):
    """A retained disc photograph of any age that is safe to read."""
    if not isinstance(filename, str) or not re.fullmatch(r'disc-[0-9a-f]{32}\.jpg', filename):
        raise QualificationError('invalid retained photo ID')
    folder = Path(root).resolve() / 'snapshots'
    snapshot = folder / filename
    if (folder.is_symlink() or not folder.is_dir() or snapshot.is_symlink() or not snapshot.is_file() or
            not 500 <= snapshot.stat().st_size <= 8 * 1024 * 1024):
        raise QualificationError('retained photo unavailable')
    with snapshot.open('rb') as image:
        if image.read(2) != b'\xff\xd8':
            raise QualificationError('invalid retained JPEG')
        image.seek(-2, 2)
        if image.read(2) != b'\xff\xd9':
            raise QualificationError('invalid retained JPEG')
    return snapshot


def checked_snapshot(root, filename):
    """A photograph fresh enough to authorize hardware work on its disc."""
    snapshot = retained_snapshot(root, filename)
    if not 0 <= time.time() - snapshot.stat().st_mtime <= 900:
        raise QualificationError('recent retained photo unavailable')
    return snapshot


class DriveLease:
    """Cooperating UARM processes cannot run two jobs on the same state/drive."""
    def __init__(self, root):
        self.path = Path(root) / '.hardware.lock'
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(self.fd)
            self.fd = None
            raise QualificationError('another UARM hardware job is running') from exc
        return self

    def __exit__(self, *_):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
        self.fd = None


async def rip_once(store, state_root, *, category, drive, generic, makemkv,
                   recognize=None, qualify=qualify_drive, snapshot=None,
                   ollama=None, models=(), makemkv_settings=None,
                    confirm_photo_disc=False, auto_association=False,
                    category_future=None, masterlist=None,
                     engram=None, config=None, on_disc_reads_finished=None, manual_rerip=None):
    """Scan once, then detain selected titles/tracks; no automatic publication.

    ``manual_rerip`` names an earlier cycle this disc continues (partial re-rip).
    """
    if category not in ('movie', 'tv', 'music', 'audiobook'):
        raise ValueError('explicit media category required')
    from .config import load
    config = config or load(path=Path(state_root) / '.no-env-for-tests', environ={})
    if confirm_photo_disc and not snapshot:
        raise QualificationError('photo confirmation requires a retained disc photograph')
    if auto_association and not snapshot:
        raise QualificationError('automatic association requires this cycle’s retained photograph')
    state_root = Path(state_root).resolve()
    scan_started = time.monotonic()
    with DriveLease(state_root):
        # Never reconcile a different in-flight process: the lease is held
        # before changing its database state.
        store.reconcile(str(drive))
        require_space(state_root, minimum_bytes=config.min_free_gb * 1024**3 if category in ('movie', 'tv')
                      else 2 * 1024**3)
        detention, library = config.path('detention_dir'), config.path('library_dir')
        if not detention or not library or not detention.is_dir() or not library.is_dir():
            raise QualificationError('production detention and publication roots must exist')
        if (detention.is_symlink() or library.is_symlink() or
                detention.stat().st_dev != library.stat().st_dev or
                not os.access(detention, os.W_OK) or not os.access(library, os.W_OK)):
            raise QualificationError('unsafe or incompatible production storage')
        require_space(detention, minimum_bytes=config.min_free_gb * 1024**3
                      if category in ('movie', 'tv') else 2 * 1024**3)
        tools = (('ffprobe', 'ffmpeg', 'fuser', 'sudo', 'ldd') if category in ('movie', 'tv') else
                  ('ffprobe', 'flac', 'metaflac', 'cd-discid', 'cdparanoia', 'fuser', 'sudo'))
        missing = [tool for tool in tools if not shutil.which(tool)]
        if missing:
            raise QualificationError('required runtime tools unavailable: ' + ', '.join(missing))
        photo = checked_snapshot(state_root, snapshot) if snapshot else None
        if photo and ((not ollama and any(
                getattr(config, f'engine_{i}_provider') == 'ollama' for i in (1, 2))) or
                len(models) != 2 or not all(models) or models[0] == models[1]):
            raise QualificationError('two distinct vision models required for photo')
        settings = None
        audio_toc = None
        if category in ('movie', 'tv'):
            settings = Path(makemkv_settings) if makemkv_settings else None
            if (settings is None or settings.is_symlink() or not settings.is_file() or
                      settings.parent.resolve() != state_root / 'private' or
                    settings.stat().st_mode & 0o077 or settings.stat().st_uid != os.geteuid()):
                raise QualificationError('private UARM-only MakeMKV settings (mode 0600) required')
        qualified = qualify(drive, generic)
        if qualified['drive'] != str(drive) or qualified['generic'] != str(generic):
            raise QualificationError('qualified device identity changed')
        if category in ('movie', 'tv'):
            if not Path(makemkv).is_file() or not os.access(makemkv, os.X_OK):
                raise QualificationError('private MakeMKV executable unavailable')
            libs = Path(makemkv).resolve().parent.parent / 'lib'
            if not libs.is_dir():
                raise QualificationError('private MakeMKV runtime libraries unavailable')
            container = None
            if config.makemkv_runtime == 'bookworm-container':
                install = Path(makemkv).resolve().parent.parent
                if config.path('makemkv_install') and config.path('makemkv_install') != install:
                    raise QualificationError('configured private MakeMKV installation differs from binary')
                if not shutil.which('docker'):
                    raise QualificationError('Bookworm container runtime unavailable')
                container = {'install': str(install), 'drive': str(drive),
                             'generic': str(generic), 'image': config.makemkv_image,
                             'network': config.makemkv_network,
                             'run_id': os.urandom(16).hex(),
                             'production_root': str(state_root),
                             'detention_root': str(config.path('detention_dir'))}
                linkage = subprocess.run(bookworm_linkage_command(install, config.makemkv_image),
                    capture_output=True, text=True, timeout=30, check=False)
            else:
                env = {**os.environ, 'LD_LIBRARY_PATH': str(libs)}
                linkage = subprocess.run(['ldd', str(makemkv)], env=env,
                                         capture_output=True, text=True, timeout=15, check=False)
            if linkage.returncode != 0 or 'not found' in linkage.stdout:
                raise QualificationError('MakeMKV runtime linkage incomplete')
            extractor = MakeMKV(str(makemkv), enabled=True, library_path=libs,
                                settings_path=settings, cache=config.makemkv_cache,
                                min_length=config.video_min_length,
                                scan_timeout=config.makemkv_scan_timeout,
                                extract_timeout=config.makemkv_extract_timeout,
                                home=config.path('makemkv_home') or
                                state_root / 'private' / 'makemkv-home',
                                container=container, device=str(drive))
            if config.video_read_speed:
                set_read_speed(drive, config.video_read_speed)
            attempts = []
            disc_format = None
            problems = []
            key_unknown = False
            for index in range(config.format_retries + 1):
                scan = state_root / 'scans' / os.urandom(16).hex()
                try:
                    disc_metadata, inventory, scan_messages = await extractor.scan(
                        qualified['disc_index'], scan)
                    problems = scan_problems(scan_messages)
                    key_unknown = key_unknown or unknown_disc_key(scan_messages)
                    disc_format = video_format(disc_metadata) if inventory else None
                    attempts.append({'scan_reference':str(scan), 'metadata':disc_metadata,
                                     'messages':scan_messages[:100], 'format':disc_format})
                    if disc_format:
                        break
                except IncompleteScanError as exc:
                    from .runtime import durable_json
                    durable_json(state_root / 'format-attempts' / (scan.name + '.json'), {
                        'scan_reference': str(scan), 'status': 'detained_without_ripping',
                        'reason': str(exc)})
                    raise QualificationError(str(exc)) from exc
                except (OSError, ValueError, RuntimeError) as exc:
                    from .runtime import is_storage_error
                    if is_storage_error(exc):
                        raise  # Keep errno-based supervisor recovery, never retry away I/O failure.
                    attempts.append({'scan_reference':str(scan), 'error':type(exc).__name__})
                if index < config.format_retries:
                    qualify(drive, generic)
                    await asyncio.sleep(2)
            if not disc_format:
                # Only the scan's explicit CINFO:1 media type is authoritative.
                from .runtime import durable_json
                reason = (AACS_KEY_UNKNOWN if key_unknown
                          else 'physical video format unresolved')
                durable_json(state_root / 'format-attempts' / (scan.name + '.json'), {
                    'drive': str(drive), 'attempts': attempts,
                    'status': 'detained_without_ripping', 'reason': reason})
                if key_unknown:
                    raise QualificationError(AACS_KEY_UNKNOWN + '; ' + AACS_KEY_REMEDY)
                raise QualificationError(' '.join(
                    [f'MakeMKV could not read this disc: {"; ".join(problems)}.' if problems else '',
                     'physical video format unresolved; no ripping attempted.']).strip())
        else:
            extractor = AudioCD(str(drive), enabled=True, discid=config.cd_disc_id,
                                reader=config.cd_paranoia, encoder=config.flac,
                                speed=config.cd_read_speed)
            scan = state_root / 'scans' / os.urandom(16).hex()
            scan.mkdir(parents=True, exist_ok=False)
            audio_toc = await extractor.toc(scan)
            inventory = audio_inventory(audio_toc)
            disc_format = 'cd'
        catalogue, disc_id, catalogue_error, settled = None, None, None, None
        if audio_toc is not None:
            from .audio_metadata import lookup, reconcile as reconcile_audio
            if config.metadata_provider == 'musicbrainz':
                try:
                    catalogue, disc_id = await asyncio.to_thread(lookup, audio_toc)
                    early = reconcile_audio(audio_toc, [], catalogue, disc_id)
                    if early.get('authoritative'):
                        settled = early['facts']
                except (OSError, ValueError, KeyError, TimeoutError) as exc:
                    catalogue_error = type(exc).__name__ + ': catalogue unavailable; vision engines used'
        # Recheck ownership after scanning; no other process may have taken the
        # drive in between. A cooperating UARM runner remains under the lease.
        qualify(drive, generic)
        async def no_identity(_cycle):
            return {}  # Never fabricate recognition from category alone.
        async def local_identity(_cycle):
            from .recognition import two_engines, uses_configured_engines
            if uses_configured_engines(config):
                return await two_engines(config, [photo])
            return await two_local(ollama, models, [photo], timeout=config.model_timeout,
                                     prompt_file=config.path('prompt_file'),
                                     max_image_bytes=config.image_max_bytes,
                                     retries=config.engine_retries)
        async def recover(_cycle):
            return await asyncio.to_thread(recover_drive, drive, generic, qualify=qualify)
        async def safe_eject(cycle_id):
            if not config.tray_auto:
                return
            # Extractors have returned and their subprocesses have exited.
            # Never eject if the device is busy, identity changed or status is
            # not a ready disc. DriveLease is still held by this run.
            store.record(cycle_id, 'tray_open_attempt', {'at': time.time(),
                'drive': str(drive), 'generic': str(generic), 'method': 'eject -s (non-forced SCSI)',
                'after': 'all selected optical reads stopped; mount/owner checks required'})
            action = eject_scsi(drive, generic, qualify=qualify)
            store.record(cycle_id, 'tray_open', {**action, 'at': time.time(),
                         'drive': str(drive), 'after': 'all selected optical reads stopped'})
        if settled:
            # The catalogue settles identity: vision would only cost time.
            category, category_future = settled['category'], None
            async def recognize(_cycle):
                return []
        cycle, plan = await run_real(store, state_root, category, inventory, extractor,
                              recognize or (local_identity if photo else no_identity),
                              drive=str(drive), disc_index=qualified['disc_index'],
                              read_deadline=scan_started + config.disc_read_timeout,
                               scan_reference=str(scan), snapshot_reference=str(photo) if photo else None,
                                publish_root=None, photo_disc_confirmed=confirm_photo_disc,
                                on_disc_reads_finished=on_disc_reads_finished or safe_eject,
                                recover_drive=recover, manual_rerip=manual_rerip,
                                  auto_association=auto_association,
                                  detention_root=config.path('detention_dir'),
                                     category_future=category_future, disc_format=disc_format,
                                     disc_metadata=disc_metadata if audio_toc is None else None,
                                    presentation_references=masterlist,
                                    presentation_timeout=config.presentation_verify_timeout,
                                    presentation_threads=config.presentation_verify_threads,
                                    fallback_space=lambda estimate: require_space(
                                        detention, minimum_bytes=config.min_free_gb * 1024**3 + estimate))
        store.record(cycle, 'disc_format', disc_format)
        store.record(cycle, 'disc_structure', {
            'source_inventory': [{'source_id': t.source_id, 'duration': t.duration,
                                  'segments': t.segments} for t in inventory],
            'scan_reference': str(scan)})
        if category in ('movie', 'tv'):
            store.record(cycle, 'drive_disc_metadata', disc_metadata)
            if problems:
                store.record(cycle, 'scan_problems', problems)
            if plan and not plan.selected:
                longest = max(int(title.duration or 0) for title in inventory)
                store.record(cycle, 'no_extraction_reason', ' '.join([
                    f'No title was extracted: MakeMKV listed {len(inventory)} title(s), the longest '
                    f'{longest // 3600}:{longest // 60 % 60:02d}:{longest % 60:02d}, '
                    f'and none could be selected ({plan.reason}).', *problems]))
        category = store.cycle(cycle)['category']
        store.record(cycle, 'seconds_scan_and_preflight', round(time.monotonic() - scan_started, 3))
        if audio_toc is not None:
            observations = json.loads(store.cycle(cycle)['evidence']).get('recognition', [])
            audio_report = reconcile_audio(audio_toc, observations, catalogue, disc_id)
            if catalogue_error:
                audio_report['catalogue_error'] = catalogue_error
            store.record(cycle, 'audio_metadata', audio_report)
            if settled:
                store.record(cycle, 'vision_skipped', 'MusicBrainz identifies this disc')
        if category in ('movie', 'tv'):
            from .subtitles import analyze_subtitles
            store.record(cycle, 'subtitle_evidence',
                         await analyze_subtitles(store, cycle, state_root))
        from .production_policy import assess
        from .third_engine import ThirdEngine
        await assess(store, cycle, publish_root=config.path('library_dir'),
                     masterlist=masterlist, engram=engram,
                     publication_mapping=config.publication_mapping,
                     third=ThirdEngine(config) if config.third_provider != 'none' else None)
        return cycle, plan


def main():
    parser = argparse.ArgumentParser(description='UARM opt-in host-side detained rip')
    parser.add_argument('--state', help='override UARM_STATE')
    parser.add_argument('--drive', help='override UARM_DRIVE')
    parser.add_argument('--generic', help='override UARM_GENERIC')
    parser.add_argument('--category', required=True, choices=('movie', 'tv', 'music', 'audiobook'))
    parser.add_argument('--makemkv')
    parser.add_argument('--makemkv-settings', help='private UARM-only settings.conf under state/private')
    parser.add_argument('--snapshot', help='basename of fresh photo under state/snapshots')
    parser.add_argument('--confirm-photo-disc', action='store_true',
                        help='operator attests the photographed disc is the one being scanned')
    parser.add_argument('--enable-hardware', action='store_true')
    parser.add_argument('--rerip-of', metavar='CYCLE',
                        help='earlier cycle this disc continues; only its missing sources are read')
    args = parser.parse_args()
    config = load()
    if not args.enable_hardware or not config.hardware_enabled:
        parser.error('hardware disabled: both --enable-hardware and UARM_HARDWARE_ENABLED=1 required')
    state = Path(args.state or config.state).resolve()
    engram = None
    if config.engram_enabled:
        from .engram import EngramClient
        engram = EngramClient(config.engram_url, config.engram_staging,
                              max_wait=config.engram_timeout,
                              poll_seconds=config.engram_poll_seconds)
    with Store(state / 'uarm.db') as store:
        cycle, plan = asyncio.run(rip_once(store, state, category=args.category,
                                            drive=args.drive or config.drive, generic=args.generic or config.generic,
                                            makemkv=args.makemkv or config.makemkv_path,
                                            makemkv_settings=args.makemkv_settings or config.makemkv_settings,
                                           snapshot=args.snapshot,
                                           confirm_photo_disc=args.confirm_photo_disc, engram=engram,
                                            ollama=config.ollama_url, manual_rerip=args.rerip_of,
                                            models=(config.vision_model_1, config.vision_model_2),
                                            config=config))
    print(json.dumps({'cycle': cycle, 'state': 'review',
                      'selected': list(plan.selected) if plan else 'physical TOC tracks'}))


if __name__ == '__main__':
    main()
