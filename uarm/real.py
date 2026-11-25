"""Durable, detained real extraction coordinator; callers own device qualification.

This module never constructs an enabled device adapter. A hardware supervisor
must prove ownership and capture trustworthy source/photograph evidence first.
"""
import asyncio
import hashlib
import time
from pathlib import Path

from .selection import select


async def run_real(store, state_root, category, inventory, extractor, recognize,
                    *, drive, disc_index=0, scan_reference=None,
                     snapshot_reference=None, publish_root=None, explicit_assignments=None,
                     photo_disc_confirmed=False, on_disc_reads_finished=None,
                       benchmark_selection=False, auto_association=False, detention_root=None,
                       category_future=None):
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
    if publish_root is not None:
        raise ValueError('publication must pass through the production policy after detention')
    root = Path(state_root).resolve()
    detention = Path(detention_root).resolve() if detention_root is not None else root / 'detention'
    if detention_root is not None and (Path(detention_root).is_symlink() or not detention.is_dir()):
        raise ValueError('production detention root unavailable or unsafe')
    if snapshot_reference:
        snapshot = Path(snapshot_reference)
        if (snapshot.is_symlink() or snapshot.parent.resolve() != root / 'snapshots' or
                snapshot.suffix.lower() not in ('.jpg', '.jpeg') or not snapshot.is_file() or
                not 500 <= snapshot.stat().st_size <= 8 * 1024 * 1024):
            raise ValueError('retained UARM snapshot required for automatic publication')
        with snapshot.open('rb') as image:
            if image.read(2) != b'\xff\xd8':
                raise ValueError('invalid retained JPEG')
            image.seek(-2, 2)
            if image.read(2) != b'\xff\xd9':
                raise ValueError('invalid retained JPEG')
    # Benchmark technical selection must not depend on an uncertain camera
    # category; identity and episode assignment are evaluated after detention.
    plan = select(inventory, 'unknown' if benchmark_selection else category) if category in ('movie', 'tv') else None
    chosen = tuple(plan.selected) if plan else tuple(t.source_id for t in inventory)
    if len(set(chosen)) != len(chosen):
        raise ValueError('duplicate source ID')
    cycle = store.create(drive, category, {'simulated': False,
                                           'scan_reference': scan_reference,
                                            'snapshot_reference': snapshot_reference,
                                            'photo_disc_confirmed': photo_disc_confirmed is True and bool(snapshot_reference),
                                             'photo_scan_associated': auto_association is True and bool(snapshot_reference)
                                                and bool(scan_reference),
                                             'detention_root': str(detention)})
    source_plan = {'selected': list(chosen),
                   'deferred': list(plan.deferred) if plan else [],
                   'skipped': list(plan.skipped) if plan else [],
                    'reason': plan.reason if plan else 'physical CD TOC order',
                    'technical_selection_kind': 'unknown' if benchmark_selection and plan else category,
                    'source_inventory': [{'source_id': t.source_id, 'duration': t.duration}
                                         for t in inventory],
                    'title_decisions': list(plan.evidence) if plan else []}
    store.record(cycle, 'source_plan', source_plan)
    store.decisions(cycle, source_plan)
    store.state(cycle, 'extracting')

    async def write(title):
        source = title.source_id
        began = time.monotonic()
        folder = detention / cycle / f'source-{source}'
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
            required = 'video' if category in ('movie', 'tv') else 'audio'
            if (evidence.get('bytes') != path.stat().st_size or
                    not isinstance(evidence.get('duration'), (int, float)) or evidence['duration'] <= 0 or
                    not isinstance(evidence.get('streams'), list) or
                    not any(s.get('codec_type') == required for s in evidence['streams'])):
                raise ValueError('probe evidence does not match detained output')
            digest = hashlib.sha256()
            with path.open('rb') as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(block)
            evidence = {**evidence, 'sha256': digest.hexdigest(), 'source_id':source}
            store.source_state(cycle, source, 'complete', evidence)
            store.record(cycle, f'seconds_source_{source}', round(time.monotonic() - began, 3))
        except asyncio.CancelledError:
            store.source_state(cycle, source, 'interrupted', {'error': 'cancelled'})
            raise
        except Exception as exc:
            store.source_state(cycle, source, 'failed', {'error': str(exc)[:500]})

    observations = None
    async def findings():
        nonlocal observations
        began = time.monotonic()
        try:
            observations = await recognize(cycle)
            store.record(cycle, 'recognition', observations)
        except Exception as exc:
            store.record(cycle, 'recognition_error', str(exc)[:500])
        finally:
            store.record(cycle, 'seconds_vision', round(time.monotonic() - began, 3))

    selected = [title for title in inventory if title.source_id in chosen]
    vision_task = asyncio.create_task(findings())
    try:
        # One optical drive cannot safely serve simultaneous extraction commands.
        # Recognition remains independent and overlaps the drive operation.
        for title in selected:
            await write(title)
        if on_disc_reads_finished is not None:
            try:
                await on_disc_reads_finished(cycle)
            except (OSError, ValueError, RuntimeError) as exc:
                store.record(cycle, 'tray_open_error', type(exc).__name__ + ': ' + str(exc)[:160])
        await vision_task
        if category_future is not None:
            try:
                refined = await category_future()
                store.technical_category(cycle, refined)
            except Exception as exc:
                store.record(cycle, 'category_refinement_error', type(exc).__name__)
    except BaseException:
        vision_task.cancel()
        await asyncio.gather(vision_task, return_exceptions=True)
        # Even cancellation never interprets an orphaned file as verified.
        store.state(cycle, 'interrupted')
        raise
    # Every real output reaches detention before an independent policy decision.
    store.state(cycle, 'review')
    return cycle, plan
