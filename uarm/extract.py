"""Independent optical extraction primitives; no device use without explicit enable.

This adapter deliberately has no ARM API, database or process dependency. A
trusted supervisor must verify exclusive ownership before enabling hardware.
"""
import asyncio
import csv
import json
import os
import re
import shutil
import signal
import time
from pathlib import Path

from .scan import parse_info


class ExtractionError(RuntimeError):
    pass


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


async def run_process(argv, *, cwd, env=None, timeout=7200, stall=600, on_line=None):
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
                raise ExtractionError('process deadline exceeded')
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=min(stall, remain))
            except asyncio.TimeoutError as exc:
                raise ExtractionError('process stalled or deadline exceeded') from exc
            if not raw:
                break
            line = raw.decode('utf-8', errors='replace').rstrip()[:8192]
            if len(lines) < 2000:
                lines.append(line)
            if on_line:
                on_line(line)
        remain = timeout - (time.monotonic() - started)
        if remain <= 0:
            raise ExtractionError('process deadline exceeded')
        await asyncio.wait_for(proc.wait(), timeout=remain)
    except BaseException as exc:
        error = exc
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
        await proc.wait()
        try:
            await asyncio.wait_for(proc.stdout.read(), timeout=2)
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
        'format=duration,size:stream=index,codec_type,codec_name:stream_tags=language',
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
    return {'verified': True, 'bytes': size, 'duration': duration, 'streams': streams}


def makemkv_scan_command(executable, disc_index=0):
    if type(disc_index) is not int or not 0 <= disc_index < 16:
        raise ValueError('invalid MakeMKV drive index')
    return [executable, '--robot', '--messages=-stdout', 'info', '--cache=1',
            f'disc:{disc_index}', '--minlength=0']


def makemkv_title_command(executable, disc_index, source_id, folder):
    if type(source_id) is not int or not 0 <= source_id < 100000:
        raise ValueError('invalid MakeMKV title ID')
    if type(disc_index) is not int or not 0 <= disc_index < 16:
        raise ValueError('invalid MakeMKV drive index')
    return [executable, '--robot', '--messages=-stdout', 'mkv',
            f'--minlength=0', f'disc:{disc_index}', str(source_id), str(folder)]


class MakeMKV:
    def __init__(self, executable='makemkvcon', enabled=False, library_path=None,
                 settings_path=None):
        self.executable, self.enabled = executable, enabled
        self.library_path = library_path
        self.settings_path = settings_path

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
        result = await run_process(makemkv_scan_command(self.executable, disc_index), cwd=work,
                                   env=self.environment(), timeout=1200, stall=240)
        transcript = '\n'.join(result['lines'])
        (work / 'scan.txt').write_text(transcript)
        return parse_info(transcript)

    async def extract(self, disc_index, source_id, cycle_id, folder, *, private_settings=None,
                      on_progress=None, expected_duration=None):
        self.require_device()
        if not re.fullmatch(r'[0-9a-f]{32}', cycle_id):
            raise ValueError('invalid cycle')
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=False)
        home = folder / '.makemkv-home'
        prefs = home / '.MakeMKV' / 'settings.conf'
        prefs.parent.mkdir(parents=True, exist_ok=False)
        settings = private_settings or self.settings_path
        base = Path(settings).read_text() if settings else ''
        # Only a dedicated UARM key/configuration, never ARM's shared HOME.
        prefs.write_text(base + '\napp_DefaultSelectionString = "+sel:all"\n'
                         f'app_DefaultOutputFileName = "DETAINED_{cycle_id}_source{source_id}"\n')
        prefs.chmod(0o600)
        events = []
        def on_line(line):
            event = progress(line)
            if event:
                events.append(event)
                if on_progress:
                    on_progress(event)
        try:
            result = await run_process(makemkv_title_command(self.executable, disc_index, source_id, folder),
                                       cwd=folder, env=self.environment(home),
                                       timeout=21600, stall=900, on_line=on_line)
            files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == '.mkv']
            if len(files) != 1 or not files[0].name.startswith(f'DETAINED_{cycle_id}_source{source_id}'):
                raise ExtractionError('unexpected MakeMKV output filename/count; retained for review')
            verified = await probe_media(files[0], 'video', expected_duration=expected_duration)
            return files[0], {**verified, 'process_exit': result['process_exit'],
                              'progress_events': len(events), 'source_id': source_id}
        except BaseException:
            # Never delete scratch or partial MKVs on failure.
            raise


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
    def __init__(self, device, enabled=False):
        self.device, self.enabled = device, enabled

    def require_device(self):
        if not self.enabled:
            raise PermissionError('audio drive disabled until qualified ownership')

    async def toc(self, work):
        self.require_device()
        result = await run_process(['cd-discid', self.device], cwd=work, timeout=30, stall=30)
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
        try:
            await run_process(['cdparanoia', '-d', self.device, '--never-skip', str(track), str(wav)],
                              cwd=folder, timeout=7200, stall=900)
            if not wav.is_file() or wav.stat().st_size <= 44:
                raise ExtractionError('CDDA reader produced no usable WAV')
            await run_process(['flac', '-8', '--verify', '-o', str(out), str(wav)],
                              cwd=folder, timeout=1200, stall=600)
            result = await probe_media(out, 'audio', expected_duration=expected_duration)
            wav.unlink()  # Only after FLAC verification; failed WAV/FLAC preserved.
            return out, {**result, 'process_exit': 0, 'track': track}
        except BaseException:
            raise
