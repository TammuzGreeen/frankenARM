"""Independent optical extraction primitives; no device use without explicit enable.

This adapter deliberately has no ARM API, database or process dependency. A
trusted supervisor must verify exclusive ownership before enabling hardware.
"""
import asyncio
import collections
import csv
import errno
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

from .scan import IncompleteScanError, parse_info


class ExtractionError(RuntimeError):
    pass


class ProcessStalled(ExtractionError):
    """A child went silent or outran its deadline."""


class DriveFault(ExtractionError):
    """The drive itself is failing: read nothing further from this disc."""


def unlock_drive(device, *, runner=subprocess.run):
    """Clear the door lock (prevent-medium-removal) MakeMKV may leave set.

    Best effort: returns whether ``eject -i off`` succeeded, never raises.
    """
    if not device:
        return False
    try:
        return runner(['eject', '-i', 'off', str(device)], capture_output=True,
                      text=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def progress(line):
    """MakeMKV robot PRGV:current,total,max; not a percentage string."""
    if not line.startswith('PRGV:'):
        return None
    try:
        current, total, maximum = next(csv.reader([line[5:]]))[:3]
        current, total, maximum = int(current), int(total), int(maximum)
        if maximum <= 0 or min(current, total) < 0:
            return None
        return {'current': current, 'total': total, 'maximum': maximum,
                'percent': min(100, round(total * 100 / maximum, 1))}
    except (ValueError, IndexError, csv.Error):
        return None


async def run_process(argv, *, cwd, env=None, timeout=7200, stall=600, on_line=None,
                      capture=None, on_abort=None):
    """Bound runtime and output silence; terminate the entire child process group."""
    if timeout <= 0 or stall <= 0:
        raise ValueError('positive timeouts required')
    proc = await asyncio.create_subprocess_exec(*argv, cwd=str(cwd), env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True, limit=1024 * 1024)
    started = time.monotonic()
    lines = []
    error = None
    try:
        while True:
            remain = timeout - (time.monotonic() - started)
            if remain <= 0:
                raise ProcessStalled('process deadline exceeded')
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=min(stall, remain))
            except asyncio.TimeoutError as exc:
                raise ProcessStalled('process stalled or deadline exceeded') from exc
            if not raw:
                break
            if capture is not None:
                if capture.write(raw) != len(raw):
                    raise OSError(errno.EIO, 'short transcript write')
                capture.flush()
            line = raw.decode('utf-8', errors='replace').rstrip()[:8192]
            if len(lines) < 2000:
                lines.append(line)
            if on_line:
                on_line(line)
        remain = timeout - (time.monotonic() - started)
        if remain <= 0:
            raise ProcessStalled('process deadline exceeded')
        await asyncio.wait_for(proc.wait(), timeout=remain)
    except BaseException as exc:
        error = exc
        if on_abort:
            # Stop what the signals below cannot reach (the root-owned
            # container), or the wait for its output lasts as long as it does.
            try:
                await asyncio.to_thread(on_abort)
            except Exception:
                pass  # Keep the original reason.
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=8)
        except asyncio.TimeoutError:
            pass
        # Leader exit does not imply its helper processes exited. Kill any
        # stragglers in the dedicated process group even after a quick wait().
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=8)
        except asyncio.TimeoutError:
            # Uninterruptible drive I/O or an unsignallable child: give up
            # waiting so the cycle can end and warn the operator.
            proc._transport.close()
        async def drain():
            while await proc.stdout.read(65536):
                pass
        try:
            await asyncio.wait_for(drain(), timeout=2)
        except asyncio.TimeoutError:
            pass
        raise
    finally:
        if error is not None and proc.stdout:
            proc.stdout.close() if hasattr(proc.stdout, 'close') else None
    # A successful leader exit is insufficient if a helper survived and still
    # holds the drive or writes media. Reject completion and terminate the group.
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        await asyncio.sleep(.2)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        raise ExtractionError('child process survived its extraction parent')
    if proc.returncode != 0:
        raise ExtractionError(f'process exited {proc.returncode}: {lines[-1] if lines else "no output"}')
    return {'process_exit': proc.returncode, 'lines': lines}


async def probe_media(path, kind, *, expected_duration=None, ffprobe='ffprobe', flac='flac'):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        raise ExtractionError('missing, empty or symlinked output')
    if kind == 'audio':
        await run_process([flac, '--test', '--silent', str(path)], cwd=path.parent, timeout=900, stall=900)
    result = await run_process([ffprobe, '-v', 'error', '-show_entries',
        'format=duration,size:stream=index,codec_type,codec_name,profile,channels,sample_rate,width,height,pix_fmt:stream_tags=language:chapter=id,start_time,end_time',
        '-of', 'json', str(path)], cwd=path.parent, timeout=90, stall=90)
    try:
        data = json.loads('\n'.join(result['lines']))
        streams = data['streams']
        duration = float(data['format']['duration'])
        size = int(data['format']['size'])
        required = 'audio' if kind == 'audio' else 'video'
        if duration <= 0 or size <= 0 or not any(s.get('codec_type') == required for s in streams):
            raise ValueError('invalid streams/duration')
        if expected_duration and duration < expected_duration * .8:
            raise ValueError('output shorter than expected source')
    except (KeyError, ValueError, TypeError) as exc:
        raise ExtractionError('invalid media probe') from exc
    return {'verified': True, 'bytes': size, 'duration': duration, 'streams': streams,
            'chapters':len(data['chapters']) if isinstance(data.get('chapters'), list) else None}


def makemkv_scan_command(executable, disc_index=0, *, cache=1, min_length=0):
    if type(disc_index) is not int or not 0 <= disc_index < 16:
        raise ValueError('invalid MakeMKV drive index')
    if type(cache) is not int or cache < 0 or type(min_length) is not int or min_length < 0:
        raise ValueError('invalid MakeMKV scan options')
    return [executable, '--robot', '--messages=-stdout', 'info', f'--cache={cache}',
            f'disc:{disc_index}', f'--minlength={min_length}']


def makemkv_title_command(executable, disc_index, source_id, folder, *, min_length=0):
    if type(source_id) is not int or not 0 <= source_id < 100000:
        raise ValueError('invalid MakeMKV title ID')
    if type(disc_index) is not int or not 0 <= disc_index < 16:
        raise ValueError('invalid MakeMKV drive index')
    if type(min_length) is not int or min_length < 0:
        raise ValueError('invalid MakeMKV title option')
    return [executable, '--robot', '--messages=-stdout', '--progress=-same', 'mkv',
            f'--minlength={min_length}', f'disc:{disc_index}', str(source_id), str(folder)]


def managed_settings(content, data_dir):
    """Licensed settings with UARM's own app_DataDir; the key line is never parsed."""
    if '"' in data_dir or '\n' in data_dir:
        raise ExtractionError('unsafe MakeMKV data directory')
    lines = [line for line in content.splitlines(keepends=True)
             if not re.match(rb'\s*app_DataDir\s*=', line)]
    if lines and not lines[-1].endswith(b'\n'):
        lines[-1] += b'\n'
    return b''.join(lines) + f'app_DataDir = "{data_dir}"\n'.encode()


def restrict_private_tree(root):
    """MakeMKV creates 0666 files in its home; keep its key data owner-only."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        return
    for path in [root, *root.rglob('*')]:
        try:
            info = path.lstat()
            if info.st_uid != os.getuid() or stat.S_ISLNK(info.st_mode):
                continue
            path.chmod(0o700 if stat.S_ISDIR(info.st_mode) else 0o600)
        except OSError:
            continue


class MakeMKV:
    def __init__(self, executable='makemkvcon', enabled=False, library_path=None,
                  settings_path=None, cache=1, min_length=0, scan_timeout=1200,
                  extract_timeout=21600, home=None, container=None, device=None):
        self.device = device
        self.executable, self.enabled = executable, enabled
        self.library_path = library_path
        self.settings_path = settings_path
        self.cache, self.min_length = cache, min_length
        self.scan_timeout, self.extract_timeout = scan_timeout, extract_timeout
        self.home = Path(home) if home else None
        self.container = container

    def command(self, argv, work, home):
        """Run one MakeMKV command in a device-limited Bookworm container."""
        if not self.container:
            return argv, self.environment(home)
        scope = Path(self.container['production_root']).resolve()
        work = Path(work).resolve()
        detention = Path(self.container['detention_root']).resolve()
        owned_scan = work.parent == scope / 'scans' and re.fullmatch(
            r'[0-9a-f]{32}', work.name)
        owned_source = work.parent.parent == detention and re.fullmatch(
            r'[0-9a-f]{32}', work.parent.name) and re.fullmatch(r'source-[0-9]+', work.name)
        if (not (owned_scan or owned_source) or work.is_symlink() or
                not re.fullmatch(r'[0-9a-f]{32}', self.container['run_id'])):
            raise ExtractionError('MakeMKV work directory outside owned run')
        install = Path(self.container['install']).resolve()
        executable = Path(self.executable).resolve()
        if executable != install / 'bin' / 'makemkvcon':
            raise ExtractionError('private MakeMKV binary outside configured installation')
        translate = self.container_path
        cid = work / '.uarm-container.cid'
        if cid.exists() or cid.is_symlink():
            raise ExtractionError('MakeMKV container ID already reserved')
        drive, generic = self.container['drive'], self.container['generic']
        image = self.container['image']
        cid_label = self.container['run_id']
        network = self.container.get('network', 'none')
        if network not in ('none', 'bridge'):
            raise ExtractionError('unsupported MakeMKV container network')
        # Never the host network: UARM's loopback services stay unreachable.
        # Without search domains, outside names cannot resolve to local hosts.
        online = ['--dns-search=.'] if network == 'bridge' else []
        # Mount only this run's work folder and the MakeMKV home, never the
        # state tree, its database and secrets, or other detained media.
        shared = [work]
        if home and not Path(home).resolve().is_relative_to(work):
            shared.append(Path(home).resolve())
        mounts = [part for path in shared for part in
                  ('--mount', f'type=bind,src={path},dst={translate(path)}')]
        command = ['sudo', '-n', 'docker', 'run', '--rm', '--network', network, *online,
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--group-add', str(Path(drive).stat().st_gid),
            '--device', drive, '--device', generic,
            '--tmpfs', '/tmp:size=64m,nosuid,nodev',
            *mounts,
            '--mount', f'type=bind,src={install},dst=/uarm-tools,readonly',
            '--cidfile', str(cid), '--label', f'org.uarm.rip.run={cid_label}',
            '-e', f'HOME={translate(home)}', '-e', 'LD_LIBRARY_PATH=/uarm-tools/lib',
            '--entrypoint', '/uarm-tools/bin/makemkvcon', image]
        translated = [translate(part) for part in argv[1:]]
        return command + translated, self.environment()

    def container_path(self, item):
        """Path as the Bookworm container sees it; host path without a container."""
        path = Path(item)
        if not self.container or not path.is_absolute():
            return str(item)
        scope = Path(self.container['production_root']).resolve()
        detention = Path(self.container['detention_root']).resolve()
        resolved = path.resolve()
        if resolved.is_relative_to(detention):
            return '/detention/' + str(resolved.relative_to(detention))
        if not resolved.is_relative_to(scope):
            raise ExtractionError('MakeMKV output outside owned UARM state')
        return '/production/' + str(resolved.relative_to(scope))

    async def invoke(self, argv, *, cwd, home, timeout, stall, on_line=None, capture=None):
        command, env = self.command(argv, cwd, home)
        stop = {'on_abort': lambda: self.stop_owned_container(cwd)} if self.container else {}
        try:
            return await run_process(command, cwd=cwd, env=env, **stop,
                                     timeout=timeout, stall=stall, on_line=on_line, capture=capture)
        except BaseException:
            if self.container:
                try:
                    await asyncio.to_thread(self.stop_owned_container, cwd)
                except (OSError, subprocess.SubprocessError):
                    pass  # A hung container must not replace the original error.
            raise
        finally:
            if self.device:
                # MakeMKV can exit with the door lock still set; release it.
                await asyncio.to_thread(unlock_drive, self.device)
            if home:
                restrict_private_tree(Path(home) / '.MakeMKV')

    def stop_owned_container(self, work):
        """Only stop a container with this run's exact CID and ownership label."""
        cid = Path(work) / '.uarm-container.cid'
        if cid.is_symlink() or not cid.is_file():
            return
        text = cid.read_text().strip()
        if not re.fullmatch(r'[0-9a-f]{64}', text):
            return
        info = subprocess.run(['sudo', '-n', 'docker', 'inspect', '--format',
            '{{index .Config.Labels "org.uarm.rip.run"}}', text],
            capture_output=True, text=True, timeout=15, check=False)
        if info.returncode != 0 or info.stdout.strip() != self.container['run_id']:
            return
        subprocess.run(['sudo', '-n', 'docker', 'stop', '--time', '8', text],
                       capture_output=True, timeout=20, check=False)

    def private_home(self, work):
        home = self.home or Path(work) / '.makemkv-home'
        if home.is_symlink():
            raise ExtractionError('unsafe dedicated MakeMKV HOME')
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        prefs_dir = home / '.MakeMKV'
        if prefs_dir.is_symlink():
            raise ExtractionError('unsafe dedicated MakeMKV settings directory')
        prefs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        prefs = prefs_dir / 'settings.conf'
        if prefs.is_symlink():
            raise ExtractionError('unsafe dedicated MakeMKV settings')
        if self.settings_path:
            settings = Path(self.settings_path)
            if (settings.is_symlink() or not settings.is_file() or
                    settings.stat().st_mode & 0o077):
                raise ExtractionError('private MakeMKV settings unavailable')
            # The application reads the licensed configuration only at runtime;
            # never emit contents in errors, reports, image layers or logs.
            content = settings.read_bytes()
            # UARM owns the data folder: MakeMKV keeps its hashed-key archive
            # (_private_data.tar) there, which an operator may import.
            data = prefs_dir / 'data'
            if data.is_symlink():
                raise ExtractionError('unsafe dedicated MakeMKV data directory')
            data.mkdir(exist_ok=True, mode=0o700)
            content = managed_settings(content, self.container_path(data.resolve()))
            if prefs != settings:
                with prefs.open('wb') as output:
                    output.write(content)
                prefs.chmod(0o600)
        elif not prefs.exists():
            prefs.touch(mode=0o600)
        return home

    def environment(self, home=None):
        env = dict(os.environ)
        if self.library_path:
            env['LD_LIBRARY_PATH'] = str(self.library_path)
        if home:
            env['HOME'] = str(home)
        return env

    def require_device(self):
        if not self.enabled:
            raise PermissionError('physical extraction disabled until qualified handoff and exclusive ownership')

    async def scan(self, disc_index, work):
        self.require_device()
        work = Path(work)
        work.mkdir(parents=True, exist_ok=False)
        from .runtime import durable_json, is_storage_error
        transcript, status = work / 'scan.txt', work / 'scan-status.json'
        try:
            durable_json(status, {'status': 'capturing', 'inventory_usable': False})
            home = self.private_home(work)
            fd = os.open(transcript, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb', buffering=0) as capture:
                try:
                    await self.invoke(makemkv_scan_command(self.executable, disc_index,
                        cache=self.cache, min_length=self.min_length), cwd=work,
                        home=home, timeout=self.scan_timeout, stall=240, capture=capture)
                except BaseException:
                    try:
                        os.fsync(capture.fileno())
                    except OSError:
                        pass  # Keep original error/cancellation and available bytes.
                    raise
                os.fsync(capture.fileno())
            with transcript.open(encoding='utf-8') as capture:
                result = parse_info(capture, require_complete=True)
            durable_json(status, {'status': 'complete', 'inventory_usable': True,
                                 'title_count': len(result[1]),
                                 'transcript_bytes': transcript.stat().st_size})
            return result
        except BaseException as exc:
            reason = (str(exc) if isinstance(exc, IncompleteScanError) else
                      f'incomplete MakeMKV scan: capture failed ({type(exc).__name__}: '
                      f'{str(exc)[:300]}); raw scan retained')
            try:
                durable_json(status, {'status': 'incomplete', 'inventory_usable': False,
                                     'reason': reason})
            except OSError:
                pass
            if isinstance(exc, asyncio.CancelledError):
                raise
            if is_storage_error(exc):
                raise OSError(exc.errno, reason) from exc
            if not isinstance(exc, Exception):
                raise
            raise IncompleteScanError(reason + f'; retained capture: {transcript}') from exc

    async def extract(self, disc_index, source_id, cycle_id, folder, *, private_settings=None,
                       on_progress=None, expected_duration=None):
        self.require_device()
        if private_settings is not None and Path(private_settings) != self.settings_path:
            raise ExtractionError('per-extraction settings override is not supported')
        if not re.fullmatch(r'[0-9a-f]{32}', cycle_id):
            raise ValueError('invalid cycle')
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=False)
        home = self.private_home(folder)
        events = []
        # Bounded transcript without progress records; the end explains failures.
        head, tail = [], collections.deque(maxlen=1500)
        self.last_transcript = []
        invalid_cdb = 0
        def on_line(line):
            nonlocal invalid_cdb
            if line.startswith('MSG:') and 'Failed to open disc' in line:
                raise DriveFault('drive no longer opens the disc (Failed to open disc)')
            if line.startswith('MSG:') and 'INVALID FIELD IN CDB' in line:
                invalid_cdb += 1
                if invalid_cdb >= 3:
                    raise DriveFault('drive reported repeated SCSI INVALID FIELD IN CDB read errors')
            if not line.startswith('PRG'):
                (head if len(head) < 500 else tail).append(line)
                self.last_transcript = head + list(tail)
            if line.startswith('MSG:') and 'Scsi error - HARDWARE ERROR' in line:
                reason = line[line.index('Scsi error - '):].split("'")[0][:120]
                raise DriveFault(f'drive reported {reason}')
            event = progress(line)
            if event:
                events.append(event)
                if on_progress:
                    on_progress(event)
        try:
            result = await self.invoke(makemkv_title_command(self.executable, disc_index, source_id, folder,
                                       min_length=self.min_length),
                                        cwd=folder, home=home,
                                        timeout=self.extract_timeout, stall=900, on_line=on_line)
            files = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == '.mkv']
            if len(files) != 1:
                raise ExtractionError(('MakeMKV produced no file' if not files else
                    f'MakeMKV produced {len(files)} files instead of one') + '; retained for review')
        except ExtractionError as exc:
            # Never delete scratch or partial MKVs on failure.
            raise drive_fault(exc, self.device) from exc
        verified = await probe_media(files[0], 'video', expected_duration=expected_duration)
        target = folder / f'DETAINED_{cycle_id}_source{source_id}.mkv'
        if files[0] != target:
            if target.exists() or target.is_symlink():
                raise ExtractionError('reserved output already exists')
            files[0].rename(target)
        # MakeMKV in the container writes with umask 000; never leave
        # detained media writable by other users.
        target.chmod(target.stat().st_mode & 0o755)
        return target, {**verified, 'process_exit': result['process_exit'],
                          'progress_events': len(events), 'source_id': source_id}


def drive_fault(exc, device):
    """Tell a failing drive from a title that merely could not be saved."""
    if isinstance(exc, DriveFault):
        return exc
    if isinstance(exc, ProcessStalled):
        return DriveFault(f'drive stopped responding ({exc})')
    if device and not Path(device).exists():
        return DriveFault(f'optical drive disappeared during reading ({exc})')
    return exc


def parse_cd_discid(text):
    """cd-discid output: CDDB ID, track count, frame offsets, leadout seconds."""
    fields = text.strip().split()
    if len(fields) < 4:
        raise ValueError('incomplete physical TOC')
    count = int(fields[1])
    if not 1 <= count <= 99 or len(fields) != count + 3:
        raise ValueError('invalid TOC track count')
    offsets = [int(v) for v in fields[2:-1]]
    leadout_seconds = int(fields[-1])
    if any(b <= a for a, b in zip(offsets, offsets[1:])):
        raise ValueError('invalid track ordering')
    # cd-discid final field is total disc length in seconds; offsets are frames.
    end = leadout_seconds * 75
    if end <= offsets[-1]:
        raise ValueError('invalid leadout')
    return {'cddb_id': fields[0], 'track_count': count, 'offsets_frames': offsets,
             'length_seconds': leadout_seconds,
             'tracks': [{'source_id': i + 1, 'start_frame': off,
                         'duration_frames': (offsets + [end])[i + 1] - off}
                        for i, off in enumerate(offsets)]}


def audio_inventory(toc):
    """Convert physical TOC frames to the seconds expected by media probes."""
    from .scan import Title
    tracks = toc['tracks']
    if toc['track_count'] != len(tracks) or not tracks:
        raise ValueError('incomplete physical TOC')
    numbers = [t['source_id'] for t in tracks]
    if numbers != list(range(1, len(numbers) + 1)):
        raise ValueError('non-sequential physical track IDs')
    if any(type(t['duration_frames']) is not int or t['duration_frames'] <= 0 for t in tracks):
        raise ValueError('invalid physical track duration')
    return [Title(t['source_id'], t['duration_frames'] / 75) for t in tracks]


class AudioCD:
    def __init__(self, device, enabled=False, *, discid='cd-discid', reader='cdparanoia', encoder='flac', speed=0):
        self.device, self.enabled, self.speed = device, enabled, speed
        self.discid, self.reader, self.encoder = discid, reader, encoder

    def require_device(self):
        if not self.enabled:
            raise PermissionError('audio drive disabled until qualified ownership')

    async def toc(self, work):
        self.require_device()
        result = await run_process([self.discid, self.device], cwd=work, timeout=30, stall=30)
        toc = parse_cd_discid('\n'.join(result['lines']))
        (Path(work) / 'toc.json').write_text(json.dumps(toc, indent=2))
        return toc

    async def extract(self, track, cycle_id, folder, *, expected_duration=None):
        """Direct CDDA to FLAC. `abcde` is optional; no patched abcde required."""
        self.require_device()
        if not re.fullmatch(r'[0-9a-f]{32}', cycle_id) or type(track) is not int or not 1 <= track <= 99:
            raise ValueError('invalid cycle/track')
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=False)
        wav = folder / f'DETAINED_{cycle_id}_source{track}.wav'
        out = folder / f'DETAINED_{cycle_id}_source{track}.flac'
        # Distinct command boundaries; WAV is retained until verified FLAC exists.
        limit = ['-S', str(self.speed)] if self.speed else []
        try:
            # cdparanoia ends no output line while reading: allow a long
            # track at least real time before calling the drive hung.
            try:
                await run_process([self.reader, '-d', self.device, *limit, '--never-skip',
                                   str(track), str(wav)], cwd=folder, timeout=7200,
                                  stall=max(900, (expected_duration or 0) + 300))
            except ExtractionError as exc:
                raise drive_fault(exc, self.device) from exc
            if not wav.is_file() or wav.stat().st_size <= 44:
                raise ExtractionError('CDDA reader produced no usable WAV')
            await run_process([self.encoder, '-8', '--verify', '-o', str(out), str(wav)],
                              cwd=folder, timeout=1200, stall=600)
            result = await probe_media(out, 'audio', expected_duration=expected_duration, flac=self.encoder)
            wav.unlink()  # Only after FLAC verification; failed WAV/FLAC preserved.
            return out, {**result, 'process_exit': 0, 'track': track}
        except BaseException:
            raise
