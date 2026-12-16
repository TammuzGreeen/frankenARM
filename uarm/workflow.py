"""Software-only cycle executor. Hardware adapters are deliberately absent."""
import asyncio
import hashlib
import os
import re
import stat
from pathlib import Path

from .selection import select


def safe_name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('missing identity field')
    cleaned = re.sub(r'\s*:+\s*', ' - ', value.strip(' :'))
    cleaned = ' '.join(re.sub(r'[\\/\x00-\x1f<>"|?*]+', ' ', cleaned).split()).strip(' .')
    if not cleaned or cleaned in ('.', '..'):
        raise ValueError('unsafe name')
    return cleaned[:120].rstrip(' .')


def edition(facts):
    """The edition/version label, or '' when none is given. An edition is optional:
    empty and placeholder values such as N/A mean 'no edition'."""
    value = facts.get('version')
    if not isinstance(value, str) or re.sub(r'[\s./_-]+', '', value).casefold() in ('', 'na', 'none', 'null', 'unknown'):
        return ''
    return value.strip()


def destination(category, facts, source_id):
    """Only populated, source-bound identity can generate a release destination."""
    if 'position' in facts and (category != 'tv' or type(facts['position']) is not int or
                               not 1 <= facts['position'] <= 99):
        raise ValueError('invalid TV presentation position')
    if category == 'movie':
        if facts.get('source_id') != source_id:
            raise ValueError('movie identity must identify its source')
        title = safe_name(facts['title'])
        version = safe_name(edition(facts)) if edition(facts) else ''
        name = title + (' - ' + version if version else '')
        return Path('movies') / title / (name + '.mkv')
    if category == 'tv':
        series, season, episode = safe_name(facts['series']), facts['season'], facts['episode']
        if not all(type(n) is int and n > 0 for n in (season, episode)) or facts.get('source_id') != source_id:
            raise ValueError('TV mapping not established for this source')
        version = ' - ' + safe_name(edition(facts)) if edition(facts) else ''
        prefix = f"{facts['position']:02d} - " if 'position' in facts else ''
        return Path('tv') / series / f'Season {season:02d}' / f'{prefix}{series} - S{season:02d}E{episode:02d}{version}.mkv'
    if category == 'music':
        artist, album = safe_name(facts['artist']), safe_name(facts['album'])
        track = facts['track']
        if type(track) is not int or track < 1 or facts.get('source_id') != source_id:
            raise ValueError('music track mapping missing')
        return Path('music') / artist / album / f'{track:02d} - {safe_name(facts.get("track_title") or "Track")}.flac'
    if category == 'audiobook':
        book = safe_name(facts['book'])
        author = safe_name(facts['author']) if facts.get('author') else None
        part, track = facts.get('part'), facts['track']
        if (type(track) is not int or track < 1 or
                (part is not None and (type(part) is not int or part < 1)) or
                facts.get('source_id') != source_id):
            raise ValueError('audiobook disc/track mapping missing')
        folder = Path('audiobooks') / author / book if author else Path('audiobooks') / book
        if part is not None:
            folder /= f'Disc {part:02d}'
        return folder / f'{track:02d} - {safe_name(facts.get("track_title") or "Track")}.flac'
    raise ValueError('unsupported category')


def _make_release_dirs(parent):
    """Create missing release directories 0755 regardless of the process umask.

    The UARM cleanup helper refuses group/other-writable paths; existing
    directories are never touched here.
    """
    missing = []
    while not parent.exists() and not parent.is_symlink():
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o755)
        os.chmod(directory, 0o755)


def _drop_group_other_write(path):
    """Published files must not be group/other writable (cleanup helper requirement)."""
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o022:
        try:
            os.chmod(path, mode & ~0o022)
        except PermissionError:
            pass  # not our file: publication proceeds, cleanup will later refuse it


def release(store, cycle, source, root, category, facts, *, simulation=False, dry_run=False,
             manual_correction=False, manual_override=False, request_id=None, human_release=False):
    if human_release and (not manual_correction or manual_override or simulation or not request_id):
        raise ValueError('audited human release request required')
    row = store.source(cycle, source)
    if row is None or row['state'] in ('released', 'deleted', 'deleting') or (row['state'] != 'complete' and not manual_override):
        raise ValueError('only technically completed sources can be released')
    import json
    evidence = json.loads(row['evidence'])
    cycle_row = store.cycle(cycle)
    if cycle_row is None or cycle_row['state'] not in (('extracting', 'review', 'done')
                                                      if simulation else ('review', 'done')):
        raise ValueError('cycle is not ready for release')
    cycle_evidence = json.loads(cycle_row['evidence'])
    for later in cycle_evidence.get('superseded_by') or ():
        # A partial re-rip reuses this output; publish it from the later cycle only.
        if isinstance(later, dict) and source in (later.get('reused') or ()):
            raise ValueError(f'superseded by re-rip cycle {later.get("cycle")}; publish from that cycle')
    if human_release and source in cycle_evidence.get('source_plan', {}).get('deferred', []):
        raise ValueError('deferred source left untouched')
    if cycle_evidence.get('execution_mode') == 'benchmark' and not dry_run:
        raise ValueError('benchmark media cannot be published')
    video_correction = (manual_correction and category in ('movie', 'tv') and
                        cycle_row['category'] in ('movie', 'tv', 'unknown'))
    audio_correction = (manual_correction and category in ('music', 'audiobook') and
                        cycle_row['category'] in ('music', 'audiobook'))
    if category != cycle_row['category'] and not (video_correction or audio_correction):
        raise ValueError('release category differs from scanned cycle')
    if simulation:
        if not evidence.get('simulated') or not cycle_evidence.get('simulated'):
            raise ValueError('simulation cannot release non-simulated output')
    elif not manual_override and not (evidence.get('process_exit') == 0 and evidence.get('verified') is True and
               not evidence.get('simulated') and cycle_evidence.get('simulated') is False and
               cycle_evidence.get('scan_reference') and isinstance(evidence.get('bytes'), int) and
               isinstance(evidence.get('duration'), (int, float)) and evidence['duration'] > 0 and
               isinstance(evidence.get('sha256'), str) and len(evidence['sha256']) == 64 and
               isinstance(evidence.get('streams'), list)):
        raise ValueError('missing real technical verification')
    if not simulation and not manual_override:
        scan = Path(cycle_evidence['scan_reference'])
        expected_scans = store.path.parent.resolve() / 'scans'
        if (scan.parent.resolve() != expected_scans or scan.is_symlink() or
                not scan.is_dir() or not any((scan / name).is_file()
                                                 for name in ('scan.txt', 'toc.json'))):
            raise ValueError('physical scan evidence unavailable')
        if (not human_release and category in ('movie', 'tv') and
                cycle_evidence.get('execution_mode') != 'benchmark'):
            from .presentations import require_release
            presentation = require_release(store, cycle, source, category, facts)
            if 'position' in presentation:
                facts = {**facts, 'position': presentation['position']}
    if not simulation and manual_override:
        manifest = cycle_evidence.get('presentation_manifest')
        entries = manifest.get('sources', []) if isinstance(manifest, dict) else []
        positioned = isinstance(entries, list) and any(
            isinstance(entry, dict) and 'position' in entry for entry in entries)
        if positioned or 'position' in facts:
            # Opting into this filename profile never bypasses its verified
            # mapping, even via the manual warning-override publication path.
            from .presentations import require_release
            presentation = require_release(store, cycle, source, category, facts)
            if 'position' in presentation:
                facts = {**facts, 'position': presentation['position']}
    original = Path(row['path'])
    root = Path(root).resolve()
    detention = Path(cycle_evidence.get('detention_root', store.path.parent.resolve() / 'detention'))
    if not detention.is_absolute() or detention.is_symlink() or not detention.is_dir():
        raise ValueError('unsafe detention root')
    expected_parent = detention / cycle / f'source-{source}'
    if original.parent != expected_parent or original.parent.resolve() != expected_parent:
        raise ValueError('source is outside its detained cycle')
    if (not original.is_file() or original.is_symlink() or
            not original.name.startswith(f'DETAINED_{cycle}_source{source}.')):
        raise ValueError('detained file missing or unsafe')
    if original.suffix.lower() != ('.mkv' if category in ('movie', 'tv') else '.flac'):
        raise ValueError('detained media category mismatch')
    if original.stat().st_size == 0:
        raise ValueError('empty file')
    if not simulation and not manual_override and evidence['bytes'] != original.stat().st_size:
        raise ValueError('detained output changed after verification')
    if not simulation and not manual_override:
        required = 'video' if category in ('movie', 'tv') else 'audio'
        if not any(stream.get('codec_type') == required for stream in evidence['streams']):
            raise ValueError('required media stream missing')
        digest = hashlib.sha256()
        with original.open('rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != evidence['sha256']:
            raise ValueError('detained output changed after verification')
        if category in ('music', 'audiobook') and facts.get('track') != source:
            raise ValueError('physical TOC track number differs from source')
    from .library_names import established
    relative = destination(category, established(store, category, facts), source)
    if not simulation and not manual_override and category in ('music', 'audiobook'):
        from .audio_tags import planned_tags
        planned_tags(category, facts)  # Reject incomplete metadata in the preview too.
    # The external publication helper may move the visible file immediately.
    # The immutable database path/history must not depend on it remaining here.
    target = root / relative
    if dry_run:
        if target.exists() or target.is_symlink():
            raise FileExistsError('publication destination already exists')
        for parent in (target.parent, *target.parents):
            if parent == root.parent:
                break
            if parent.is_symlink():
                raise ValueError('unsafe release directory')
        return target
    if not simulation and not manual_override and category in ('music', 'audiobook'):
        # The preview was pure. Tag only a completed, hash-verified, TOC-bound
        # source after the destination has been checked for collisions.
        from .audio_tags import tag_completed_flac
        if target.exists() or target.is_symlink():
            raise FileExistsError('publication destination already exists')
        tag_record = tag_completed_flac(original, category, facts)
        with original.open('rb') as audio:
            new_hash = hashlib.sha256()
            for block in iter(lambda: audio.read(1024 * 1024), b''):
                new_hash.update(block)
        evidence.update(sha256=new_hash.hexdigest(), bytes=original.stat().st_size,
                        tagging=tag_record)
        store.source_state(cycle, source, 'complete', evidence)
        store.record(cycle, 'audio_tag_source_' + str(source), tag_record)
    _make_release_dirs(target.parent)
    _drop_group_other_write(original)
    if target.parent.resolve() != target.parent or target.parent.is_symlink():
        raise ValueError('unsafe release directory')
    # Pending links are not final publication paths. SQL commits first;
    # ambiguous interruptions retain both links for guarded recovery.
    before = original.stat()
    pending = target.parent / ('.pending-' + cycle + '-' + str(source))
    if pending.exists() or pending.is_symlink():
        raise ValueError('pending release requires recovery')
    if target.exists() or target.is_symlink():
        raise FileExistsError('publication destination already exists')
    store.db.execute('BEGIN IMMEDIATE')
    try:
        intent = store.intent(cycle, source)
        if request_id and (not intent or json.loads(intent['facts']).get('request_id') != request_id):
            raise ValueError('manual request superseded')
        if (intent and not manual_correction) or (
                manual_override and (not intent or intent['intent'] != 'publish')):
            raise ValueError('manual detention or publication intent prevents this release')
        if manual_correction and not simulation and (
                not intent or intent['intent'] != (
                    'release_corrected' if human_release else 'publish' if manual_override else 'correct')):
            raise ValueError('manual release intent unavailable')
        if human_release:
            saved = json.loads(intent['facts'])
            if saved.get('category') != category or saved.get('facts') != facts:
                raise ValueError('human release differs from saved correction')
        if not simulation and not human_release and category in ('movie','tv') and (
                not manual_override or 'position' in facts):
            # Revalidate the whole required set under the same write lock used
            # by deletion preparation. A sibling cannot disappear via a stale
            # worker/UI action between policy evaluation and publication.
            from .presentations import require_release
            require_release(store, cycle, source, category, facts)
        os.link(original, pending, follow_symlinks=False)
        linked = pending.stat()
        if (before.st_dev, before.st_ino) != (linked.st_dev, linked.st_ino):
            raise ValueError('source replaced during release')
        cur = store.db.execute("UPDATE sources SET state='released',released_path=? "
            "WHERE cycle_id=? AND source_id=? AND state=?",
            (str(target), cycle, source, row['state']))
        if cur.rowcount != 1:
            raise RuntimeError('release state changed')
        store.db.commit()
    except BaseException:
        store.db.rollback()
        pending.unlink(missing_ok=True)
        raise
    # No replace: another publisher may have claimed the final path.
    if target.exists() or target.is_symlink():
        raise FileExistsError('publication destination claimed during release; pending link retained')
    os.link(pending, target, follow_symlinks=False)
    if (original.stat().st_dev, original.stat().st_ino) == (linked.st_dev, linked.st_ino):
        original.unlink()
    pending.unlink()
    return target


class SimulatedExtractor:
    """Only writes synthetic bytes; never invokes external programs or devices."""
    def __init__(self, delay=0, fail=()):
        self.delay, self.fail = delay, set(fail)

    async def extract(self, source, path):
        await asyncio.sleep(self.delay)
        path.write_bytes(b'SIMULATED MEDIA (not a rip)\n' + str(source).encode())
        if source in self.fail:
            raise RuntimeError('simulated extraction failure')
        return {'simulated': True, 'bytes': path.stat().st_size}


async def run_simulated(store, state_root, titles, category, recognize, extractor=None):
    """Recognition and extraction overlap; no simulated output is a valid physical rip."""
    root = Path(state_root).resolve()
    cycle = store.create('simulated-drive', category, {'simulated': True, 'snapshots_saved': True})
    plan = select(titles, category) if category in ('movie', 'tv', 'unknown') else None
    selected = plan.selected if plan else tuple(t.source_id for t in titles)
    source_plan = {
        'selected': list(selected), 'deferred': list(plan.deferred) if plan else [],
        'skipped': list(plan.skipped) if plan else [],
        'reason': plan.reason if plan else 'simulated physical audio TOC order',
        'source_inventory': [{'source_id': t.source_id, 'duration': t.duration} for t in titles],
    }
    store.record(cycle, 'source_plan', source_plan)
    store.decisions(cycle, source_plan)
    store.state(cycle, 'extracting')
    extractor = extractor or SimulatedExtractor()

    async def write(source):
        folder = root / 'detention' / cycle / f'source-{source}'
        folder.mkdir(parents=True, exist_ok=False)
        ext = '.mkv' if category in ('movie', 'tv', 'unknown') else '.flac'
        path = folder / f'DETAINED_{cycle}_source{source}{ext}'
        store.reserve(cycle, source, path)
        store.source_state(cycle, source, 'writing')
        try:
            evidence = await extractor.extract(source, path)
            if not path.is_file() or not path.stat().st_size:
                raise ValueError('empty or missing output')
            store.source_state(cycle, source, 'complete', evidence)
        except Exception as exc:
            store.source_state(cycle, source, 'failed', {'error': str(exc)})
            # Preserve incomplete file for investigation.

    async def findings():
        return await recognize(cycle)

    # Start both independently; no recognition gate on a technically safe selection.
    results, _ = await asyncio.gather(findings(), asyncio.gather(*(write(s) for s in selected)))
    store.record(cycle, 'simulated_recognition', results)
    released = []
    for source, facts in results.items():
        if source in selected and store.source(cycle, source)['state'] == 'complete':
            try:
                released.append(release(store, cycle, source, root / 'released-simulated',
                                        category, facts, simulation=True))
            except (ValueError, KeyError, FileExistsError, OSError):
                pass  # Insufficient identity / collision: retain detention.
    store.state(cycle, 'review' if (plan and plan.deferred) or
                any(r['state'] != 'released' for r in store.sources(cycle)) else 'done')
    return cycle, plan, released
