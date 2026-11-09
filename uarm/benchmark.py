"""Durable, narrowly scoped benchmark media manifest and guarded cleanup."""
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path


class BenchmarkMode:
    """Explicit opt-in survives restarts; no automatic switch to production."""
    def __init__(self, state):
        state = Path(state).resolve()
        approved = Path(os.environ.get('UARM_STATE',
                            Path(__file__).resolve().parents[1] / 'state')).resolve()
        if not state.is_relative_to(approved):
            from .config import load
            approved = load().path('state')
        if not state.is_relative_to(approved) or state == approved:
            raise ValueError('benchmark configuration must live in isolated repository state')
        self.root = state
        self.path = state / 'benchmark-mode.json'

    def enabled(self):
        if not self.path.exists():
            return False
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError('unsafe benchmark configuration')
        data = json.loads(self.path.read_text())
        return data.get('enabled') is True

    def enable(self, *, drive, generic, camera):
        if not all(isinstance(x, str) and x.startswith('/dev/') for x in (drive, generic, camera)):
            raise ValueError('explicit designated devices required')
        if self.path.is_symlink():
            raise ValueError('unsafe benchmark configuration')
        if self.path.exists():
            previous = json.loads(self.path.read_text())
            if previous.get('enabled') and any(previous.get(k) != value for k, value in
                    (('drive', drive), ('generic', generic), ('camera', camera))):
                raise ValueError('cannot change devices in an active benchmark mode')
        durable_json(self.path, {'enabled': True, 'drive': drive, 'generic': generic,
                                 'camera': camera, 'started_at': time.time()})

    def disable(self):
        # Called only on an explicit operator end-benchmark instruction.
        data = json.loads(self.path.read_text())
        data['enabled'] = False
        data['ended_at'] = time.time()
        durable_json(self.path, data)


class InsertionGate:
    """One event per stable open->closed transition; fail closed on restart."""
    def __init__(self, *, samples=3, require_fresh_opening=False):
        self.samples = samples
        self.candidate = None
        self.count = 0
        self.known = None
        self.opened = False
        self.photo = None
        self.require_fresh_opening = require_fresh_opening
        self.closed_seen = False
        self.await_empty_return = False
        self.post_run_opened = False

    def poll(self, raw):
        state = 'open' if raw == 2 else 'disc' if raw == 4 else 'empty' if raw == 1 else 'unknown'
        if state == 'unknown':
            self.count = 0
            return None
        self.count = self.count + 1 if self.candidate == state else 1
        self.candidate = state
        if self.count < self.samples or state == self.known:
            return None
        self.known = state
        if state == 'open':
            if self.await_empty_return:
                self.post_run_opened = True
                self.opened = False
                self.photo = None
                return 'post_rip_open'  # Ejected disc may still occupy the tray.
            if self.require_fresh_opening and not self.closed_seen:
                return None  # Require an observed empty close before calibration.
            self.opened = True
            self.photo = None
            return 'open'
        if state == 'empty':
            self.closed_seen = True
            if self.await_empty_return and self.post_run_opened:
                self.await_empty_return = False
                self.post_run_opened = False
        if state == 'empty' and self.opened and self.photo is not None:
            return 'waiting_for_disc_ready'  # Optical drive may take time to spin up.
        if self.opened:
            self.opened = False
            if state == 'disc' and self.photo:
                self.await_empty_return = True
                self.post_run_opened = False
                return 'inserted'
            return 'closed_without_photo'
        return None


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def durable_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        with temporary.open('x') as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def load_masterlists(folder):
    """Load only local bounded references; legacy approval is never a release gate."""
    from .masterlists import load
    return load(folder)


def history(state):
    """Cumulative on-disk report index; never reads or returns retained media."""
    runs = BenchmarkMode(state).root / 'runs'
    if not runs.is_dir() or runs.is_symlink():
        return []
    rows = []
    for folder in sorted(runs.iterdir()):
        if not re.fullmatch(r'[0-9a-f]{32}', folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        report, cleaned = folder / 'report.json', folder / 'cleanup.json'
        if report.is_symlink() or cleaned.is_symlink():
            continue
        if report.is_file():
            try:
                data = json.loads(report.read_text())
                status = json.loads(cleaned.read_text()) if cleaned.is_file() else {'state': 'pending'}
                if data.get('run_id') != folder.name:
                    continue
                from .benchmark_summary import summarize
                rows.append({'run_id': folder.name, 'started_at': data['started_at'],
                    'category': data['category'], 'drive': data['drive'],
                    'classification': [r.get('classification') if isinstance(r, dict) else None
                                       for r in data.get('results', [])],
                    'total_bytes': sum(f['bytes'] for f in data.get('manifest', [])),
                     'cleanup': status, 'summary': summarize(data, status)})
            except (OSError, ValueError, KeyError, TypeError):
                rows.append({'run_id': folder.name, 'state': 'report unreadable; inspect retained run'})
        else:
            rows.append({'run_id': folder.name, 'state': 'incomplete; inspect retained run',
                         'error_recorded': (folder / 'error.json').is_file()})
    return sorted(rows, key=lambda row: (row.get('started_at', 0), row['run_id']))


def reconcile_runs(state):
    """Record interrupted runs without guessing that their media is complete."""
    outstanding = []
    for row in history(state):
        if row.get('state') or row.get('cleanup', {}).get('state') == 'pending' or (
                row.get('cleanup', {}).get('blocked')):
            outstanding.append(row['run_id'])
    if outstanding:
        durable_json(BenchmarkMode(state).root / 'reconciliation.json',
                     {'outstanding_run_ids': outstanding, 'action': 'retained for inspection; no media deleted'})
    return outstanding


def manifest(store, cycle, run_root):
    """Enumerate only files inside an exact cycle/source detention folder."""
    run_root = Path(run_root).resolve()
    if store.path.parent.resolve() != run_root:
        raise ValueError('benchmark state root mismatch')
    files = []
    for row in store.sources(cycle):
        source = row['source_id']
        folder = run_root / 'detention' / cycle / f'source-{source}'
        if folder.is_symlink() or not folder.is_dir():
            continue
        for path in folder.iterdir():
            if (path.suffix.lower() not in ('.mkv', '.wav', '.flac') or
                    path.name != f'DETAINED_{cycle}_source{source}{path.suffix}' or
                    path.is_symlink() or not path.is_file()):
                continue
            # The final verified media must be the exact path reserved by this
            # source. Temporary WAVs may coexist with a verified FLAC, but
            # partial/unknown files stay for manual review.
            if path != Path(row['path']) and not (path.suffix.lower() == '.wav' and
                    Path(row['path']).suffix.lower() == '.flac' and
                    json.loads(row['evidence']).get('verified') is True):
                continue
            info = path.stat()
            files.append({'path': str(path), 'source_id': source, 'dev': info.st_dev,
                          'inode': info.st_ino, 'bytes': info.st_size, 'sha256': _hash(path)})
    for entry in json.loads(store.cycle(cycle)['evidence']).get('subtitle_evidence', []):
        if entry.get('status') != 'extracted':
            continue
        source, index = entry.get('source_id'), entry.get('index')
        if type(source) is not int or type(index) is not int or index < 0:
            continue
        folder = run_root / 'subtitles' / cycle / f'source-{source}'
        path = folder / f'DETAINED_{cycle}_source{source}_stream{index}.srt'
        if (folder.is_symlink() or path.is_symlink() or not path.is_file() or
                entry.get('path') != str(path) or entry.get('sha256') != _hash(path)):
            continue
        info = path.stat()
        files.append({'path': str(path), 'source_id': source, 'stream_index': index,
                      'kind': 'subtitle', 'dev': info.st_dev, 'inode': info.st_ino,
                      'bytes': info.st_size, 'sha256': entry['sha256']})
    return files


def terminal_engram(reports):
    """Do not clean if an import failed, timed out or remains in human review."""
    return bool(reports) and all(
        isinstance(r, dict) and (r.get('engram_use') == 'not_applicable_audio' or (
        isinstance(r.get('engram'), dict) and
        r['engram'].get('status') in ('complete', 'unresolved') and
        r['engram'].get('job', {}).get('state') in ('completed', 'failed')))
        for r in reports)


def cleanup(run_root, cycle, entries, *, evidence_saved, reports, sources=None):
    """Never recurse; remove only immutable manifest matches inside this run."""
    result = {'removed': [], 'residual': [], 'blocked': []}
    if not evidence_saved:
        result['blocked'].append('diagnostic report not durably saved')
    if not terminal_engram(reports):
        result['blocked'].append('Engram has no verified terminal result for every output')
    if sources is not None and (not sources or any(row['state'] != 'complete' or
            json.loads(row['evidence']).get('verified') is not True for row in sources)):
        result['blocked'].append('one or more extracted sources are not verified complete')
    if result['blocked']:
        result['residual'] = [item['path'] for item in entries]
        return result
    root = Path(run_root).resolve()
    for item in entries:
        path = Path(item['path'])
        source = item['source_id']
        subtitle = item.get('kind') == 'subtitle' and type(item.get('stream_index')) is int
        expected = (root / 'subtitles' / cycle / f'source-{source}' if subtitle else
                    root / 'detention' / cycle / f'source-{source}')
        name = (f'DETAINED_{cycle}_source{source}_stream{item["stream_index"]}.srt'
                if subtitle else f'DETAINED_{cycle}_source{source}{path.suffix}')
        if (not re.fullmatch(r'[0-9a-f]{32}', cycle) or
                path.parent != expected or expected.is_symlink() or
                expected.resolve() != expected or
                path.name != name or
                path.suffix.lower() not in (('.srt',) if subtitle else ('.mkv', '.wav', '.flac')) or
                path.is_symlink() or
                not path.is_file()):
            result['residual'].append(str(path))
            continue
        try:
            info = path.stat()
            if ((info.st_dev, info.st_ino, info.st_size) !=
                    (item['dev'], item['inode'], item['bytes']) or _hash(path) != item['sha256']):
                result['residual'].append(str(path))
                continue
            path.unlink()
            result['removed'].append(str(path))
        except OSError:
            result['residual'].append(str(path))
    return result


async def run_benchmark(state, *, camera, snapshot, rip, engram, run_id=None, **kwargs):
    """One approved run. Never publish; errors leave media and mode intact."""
    mode = BenchmarkMode(state)
    if not mode.enabled():
        raise PermissionError('persistent benchmark mode is disabled')
    config = json.loads(mode.path.read_text())
    if (kwargs.get('drive') != config['drive'] or kwargs.get('generic') != config['generic'] or
            camera != config['camera'] or not snapshot):
        raise ValueError('benchmark device/photo differs from approved configuration')
    # Copy a retained photo into this unique run; the original remains for
    # provenance, while checked_snapshot accepts only run-owned filenames.
    original = Path(snapshot)
    from .hardware import checked_snapshot
    verified = checked_snapshot(mode.root, original.name)
    if verified != original.resolve():
        raise ValueError('photo not owned by benchmark state')
    run_id = uuid.uuid4().hex if run_id is None else run_id
    if not re.fullmatch(r'[0-9a-f]{32}', run_id):
        raise ValueError('invalid benchmark insertion ID')
    root = mode.root / 'runs' / run_id
    root.mkdir(parents=True, exist_ok=False)
    started = time.time()
    photo = root / 'snapshots' / original.name
    photo.parent.mkdir()
    with verified.open('rb') as src, photo.open('xb') as dst:
        for block in iter(lambda: src.read(1024 * 1024), b''):
            dst.write(block)
    full = verified.with_name(verified.stem + '-full.jpg')
    full_copy = None
    if full.is_file() and not full.is_symlink() and 500 <= full.stat().st_size <= 8 * 1024 * 1024:
        with full.open('rb') as image:
            if image.read(2) == b'\xff\xd8':
                image.seek(-2, 2)
                if image.read(2) == b'\xff\xd9':
                    full_copy = photo.with_name(full.name)
                    with full.open('rb') as src, full_copy.open('xb') as dst:
                        for block in iter(lambda: src.read(1024 * 1024), b''):
                            dst.write(block)
    for suffix in ('-second.jpg', '-second-full.jpg'):
        second = verified.with_name(verified.stem + suffix)
        if (second.is_file() and not second.is_symlink() and
                500 <= second.stat().st_size <= 8 * 1024 * 1024):
            with second.open('rb') as src, photo.with_name(photo.stem + suffix).open('xb') as dst:
                for block in iter(lambda: src.read(1024 * 1024), b''):
                    dst.write(block)
    from .store import Store
    with Store(root / 'uarm.db') as store:
        try:
            cycle, _ = await rip(store, root, snapshot=photo.name, mode='benchmark',
                                 engram=engram, **kwargs)
            evidence = store.cycle(cycle)
            records = json.loads(evidence['evidence'])
            results = [records.get(f'policy_source_{r["source_id"]}') for r in store.sources(cycle)]
            entries = manifest(store, cycle, root)
            document = {'run_id': run_id, 'started_at': started, 'finished_at': time.time(),
                          'drive': config['drive'], 'camera': config['camera'],
                          'full_frame_photo': full_copy.name if full_copy else None,
                         'model_input_photos': [p.name for p in
                             (photo, photo.with_name(photo.stem + '-second.jpg')) if p.is_file()],
                         'original_photos': [p.name for p in
                             (photo.with_name(photo.stem + '-full.jpg'),
                              photo.with_name(photo.stem + '-second-full.jpg')) if p.is_file()],
                        'category': evidence['category'], 'cycle': cycle,
                        'cycle_state': evidence['state'], 'evidence': records,
                        'sources': store.sources(cycle), 'manifest': entries,
                        'results': results}
            report_path = root / 'report.json'
            durable_json(report_path, document)
            imported_cleanup = []
            organized_cleanup = []
            if terminal_engram(results) and engram is not None:
                for item in results:
                    if not isinstance(item.get('engram'), dict):
                        continue  # Audio is never sent to Engram.
                    source = item['source_id']
                    try:
                        staged_result = engram.cleanup_job_copy(cycle, source, item['engram'])
                        imported_cleanup.append({'source_id': source, 'result': staged_result})
                        if staged_result.get('status') == 'cleaned' and hasattr(engram, 'cleanup_organized'):
                            matches = [entry for entry in entries if entry['source_id'] == source and
                                       Path(entry['path']).suffix == '.mkv' and entry.get('kind') != 'subtitle']
                            if len(matches) == 1 and item['engram'].get('titles'):
                                organized_cleanup.append({'source_id': source,
                                    'result': engram.cleanup_organized(cycle, source, item['engram'], matches[0])})
                    except Exception as exc:
                        imported_cleanup.append({'source_id': source,
                            'result': {'status': 'residual', 'error': type(exc).__name__}})
            durable_json(root / 'engram-cleanup.json', imported_cleanup)
            durable_json(root / 'cleanup.json', {'state': 'pending', 'manifest': entries,
                'reason': 'cleanup outcome not yet confirmed; inspect files before recovery'})
            cleanup_result = cleanup(root, cycle, entries, evidence_saved=True,
                                     reports=results, sources=store.sources(cycle))
            subtitle_root = root / 'subtitles' / cycle
            if subtitle_root.is_dir() and not subtitle_root.is_symlink():
                owned = {item['path'] for item in entries}
                cleanup_result['unmanifested_subtitle_residuals'] = [str(p) for p in subtitle_root.glob('source-*/*.srt')
                    if str(p) not in owned and (p.exists() or p.is_symlink())]
            cleanup_result['engram_copies'] = imported_cleanup
            cleanup_result['engram_organized'] = organized_cleanup
            organized_removed = {item['result'].get('path') for item in organized_cleanup
                                 if item['result'].get('status') == 'cleaned'}
            cleanup_result['engram_organized_residuals'] = [
                {'source_id': item['source_id'], 'job_id': item['engram'].get('job_id'),
                 'path': title['organized_to'], 'ownership': 'unverified; do not delete'}
                for item in results if isinstance(item, dict) and isinstance(item.get('engram'), dict)
                for title in item['engram'].get('titles', []) if isinstance(title, dict) and
                title.get('organized_to') and title['organized_to'] not in organized_removed]
            if any(entry['result'].get('status') != 'cleaned' for entry in imported_cleanup):
                cleanup_result['blocked'].append('one or more Engram staging copies were not verified cleaned')
            if cleanup_result['engram_organized_residuals']:
                cleanup_result['blocked'].append('Engram organized-library copies require separate ownership proof')
            durable_json(root / 'cleanup.json', cleanup_result)
            store.record(cycle, 'benchmark_cleanup', cleanup_result)
            return document, cleanup_result
        except BaseException as exc:
            durable_json(root / 'error.json', {'run_id': run_id, 'started_at': started,
                          'error': type(exc).__name__ + ': ' + str(exc)[:200],
                          'media_cleanup': 'blocked; inspect run before retry'})
            raise
