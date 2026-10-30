"""Software-only cycle executor. Hardware adapters are deliberately absent."""
import asyncio
import os
import re
from pathlib import Path

from .selection import select


def safe_name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('missing identity field')
    cleaned = re.sub(r'[\\/\x00-\x1f<>:"|?*]+', ' ', value).strip(' .')
    if not cleaned or cleaned in ('.', '..'):
        raise ValueError('unsafe name')
    return cleaned[:120]


def destination(category, facts, source_id):
    """Only populated, source-bound identity can generate a release destination."""
    if category == 'movie':
        if facts.get('source_id') != source_id:
            raise ValueError('movie identity must identify its source')
        title = safe_name(facts['title'])
        version = safe_name(facts['version']) if facts.get('version') else ''
        name = title + (' - ' + version if version else '')
        return Path('movies') / title / (name + '.mkv')
    if category == 'tv':
        series, season, episode = safe_name(facts['series']), facts['season'], facts['episode']
        if not all(type(n) is int and n > 0 for n in (season, episode)) or facts.get('source_id') != source_id:
            raise ValueError('TV mapping not established for this source')
        version = ' - ' + safe_name(facts['version']) if facts.get('version') else ''
        return Path('tv') / series / f'Season {season:02d}' / f'{series} - S{season:02d}E{episode:02d}{version}.mkv'
    if category == 'music':
        artist, album = safe_name(facts['artist']), safe_name(facts['album'])
        track = facts['track']
        if type(track) is not int or track < 1 or facts.get('source_id') != source_id:
            raise ValueError('music track mapping missing')
        return Path('music') / artist / album / f'{track:02d} - {safe_name(facts.get("track_title") or "Track")}.flac'
    if category == 'audiobook':
        author, book = safe_name(facts['author']), safe_name(facts['book'])
        part, track = facts['part'], facts['track']
        if any(type(n) is not int or n < 1 for n in (part, track)) or facts.get('source_id') != source_id:
            raise ValueError('audiobook disc/track mapping missing')
        return Path('audiobooks') / author / book / f'Disc {part:02d}' / f'{track:02d} - {safe_name(facts.get("track_title") or "Track")}.flac'
    raise ValueError('unsupported category')


def release(store, cycle, source, root, category, facts, *, simulation=False):
    row = store.source(cycle, source)
    if row is None or row['state'] != 'complete':
        raise ValueError('only technically completed sources can be released')
    import json
    evidence = json.loads(row['evidence'])
    if simulation:
        if not evidence.get('simulated'):
            raise ValueError('simulation cannot release non-simulated output')
    elif not (evidence.get('process_exit') == 0 and evidence.get('verified') is True and
              not evidence.get('simulated')):
        raise ValueError('missing real technical verification')
    original = Path(row['path'])
    root = Path(root).resolve()
    if not original.is_file() or original.is_symlink() or not original.name.startswith('DETAINED_'):
        raise ValueError('detained file missing or unsafe')
    if original.stat().st_size == 0:
        raise ValueError('empty file')
    relative = destination(category, facts, source)
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.resolve() != target.parent or target.parent.is_symlink():
        raise ValueError('unsafe release directory')
    # Exclusive link: no overwrite. This early prototype supports same-filesystem roots only.
    before = original.stat()
    os.link(original, target, follow_symlinks=False)
    try:
        linked = target.stat()
        if (before.st_dev, before.st_ino) != (linked.st_dev, linked.st_ino):
            raise ValueError('source replaced during release')
        with store.db:
            cur = store.db.execute("UPDATE sources SET state='released',released_path=? WHERE cycle_id=? AND source_id=? AND state='complete'",
                                   (str(target), cycle, source))
            if cur.rowcount != 1:
                raise RuntimeError('release state changed')
    except BaseException:
        target.unlink()
        raise
    # If interrupted here, both links remain; recovery must reconcile; no overwrite occurs.
    if (original.stat().st_dev, original.stat().st_ino) == (linked.st_dev, linked.st_ino):
        original.unlink()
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
