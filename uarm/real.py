"""Durable, detained real extraction coordinator; callers own device qualification.

This module never constructs an enabled device adapter. A hardware supervisor
must prove ownership and capture trustworthy source/photograph evidence first.
"""
import asyncio
from pathlib import Path

from .selection import select


async def run_real(store, state_root, category, inventory, extractor, recognize,
                   *, drive, disc_index=0):
    """Overlap recognition and extraction, but never auto-release real output.

    ``extractor`` is a previously qualified MakeMKV or AudioCD instance.
    ``recognize`` receives the cycle ID; observations never create an automatic
    episode-to-source mapping. Partial files remain in detention on every error.
    """
    if category not in ('movie', 'tv', 'music', 'audiobook'):
        raise ValueError('unsupported real category')
    if not inventory or not drive or drive == 'simulated-drive':
        raise ValueError('physical inventory and drive required')
    if not extractor.enabled:
        raise PermissionError('physical extraction is disabled')
    root = Path(state_root).resolve()
    plan = select(inventory, category) if category in ('movie', 'tv') else None
    chosen = tuple(plan.selected) if plan else tuple(t.source_id for t in inventory)
    if len(set(chosen)) != len(chosen):
        raise ValueError('duplicate source ID')
    cycle = store.create(drive, category, {'simulated': False})
    source_plan = {'selected': list(chosen),
                   'deferred': list(plan.deferred) if plan else [],
                   'skipped': list(plan.skipped) if plan else [],
                   'reason': plan.reason if plan else 'physical CD TOC order',
                   'source_inventory': [{'source_id': t.source_id, 'duration': t.duration}
                                        for t in inventory]}
    store.record(cycle, 'source_plan', source_plan)
    store.decisions(cycle, source_plan)
    store.state(cycle, 'extracting')

    async def write(title):
        source = title.source_id
        folder = root / 'detention' / cycle / f'source-{source}'
        extension = '.mkv' if category in ('movie', 'tv') else '.flac'
        path = folder / f'DETAINED_{cycle}_source{source}{extension}'
        store.reserve(cycle, source, path)
        store.source_state(cycle, source, 'writing')
        try:
            if category in ('movie', 'tv'):
                def progress(event):
                    store.record(cycle, f'progress_source_{source}', event)
                actual, evidence = await extractor.extract(
                    disc_index, source, cycle, folder, on_progress=progress,
                    expected_duration=title.duration)
            else:
                actual, evidence = await extractor.extract(
                    source, cycle, folder, expected_duration=title.duration)
            if Path(actual) != path or not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
                raise ValueError('unexpected, empty or unsafe detained output')
            if (evidence.get('process_exit') != 0 or evidence.get('verified') is not True
                    or evidence.get('simulated')):
                raise ValueError('real media verification missing')
            store.source_state(cycle, source, 'complete', evidence)
        except Exception as exc:
            store.source_state(cycle, source, 'failed', {'error': str(exc)[:500]})

    async def findings():
        try:
            result = await recognize(cycle)
            store.record(cycle, 'recognition', result)
        except Exception as exc:
            store.record(cycle, 'recognition_error', str(exc)[:500])

    selected = [title for title in inventory if title.source_id in chosen]
    try:
        await asyncio.gather(findings(), *(write(title) for title in selected))
    except BaseException:
        # Even cancellation never interprets an orphaned file as verified.
        store.state(cycle, 'interrupted')
        raise
    # Real release requires separate human source-bound identity and an explicit
    # release call. A verified rip can remain detained indefinitely.
    store.state(cycle, 'review')
    return cycle, plan
