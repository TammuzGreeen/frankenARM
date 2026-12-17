"""Durable, detained real extraction coordinator; callers own device qualification.

This module never constructs an enabled device adapter. A hardware supervisor
must prove ownership and capture trustworthy source/photograph evidence first.
"""
import asyncio
import hashlib
import time
from dataclasses import replace
from pathlib import Path

from .extract import DriveFault
from .scan import extraction_messages
from .selection import select

# Technical fallback for a video disc on which nothing could be selected.
FALLBACK_MIN_SECONDS = 600
FALLBACK_MAX_TITLES = 12


def technical_fallback(plan, inventory, require_space):
    """Return (plan, source IDs) extracting every long deferred title, or none.

    ``require_space`` receives the scan's estimated output bytes and raises when
    detention cannot hold them. A refusal is stated in the plan reason; there is
    never a silent partial choice. Selection and exclusions are not revisited.
    """
    titles = [t for t in inventory if t.source_id in plan.deferred
              and t.duration >= FALLBACK_MIN_SECONDS]
    if plan.selected or not titles:
        return plan, ()
    def refused(why):
        return replace(plan, reason=f'{plan.reason}; technical fallback extracted none of '
                       f'{len(titles)} long titles: {why}'), ()
    if len(titles) > FALLBACK_MAX_TITLES:
        return refused(f'more than the limit of {FALLBACK_MAX_TITLES}')
    sizes = [t.attributes.get(11, '') for t in titles]
    try:
        # A title without a reported size is covered by the free-space reserve only.
        require_space(sum(int(size) for size in sizes if size.isdecimal()))
    except (OSError, RuntimeError) as exc:
        return refused(str(exc)[:160])
    chosen = tuple(sorted(t.source_id for t in titles))
    reason = (f'{plan.reason}; technical fallback: all {len(chosen)} deferred titles of at least '
              f'{FALLBACK_MIN_SECONDS} s extracted into detention for manual review')
    return replace(plan, selected=chosen, reason=reason,
        deferred=tuple(s for s in plan.deferred if s not in chosen),
        evidence=tuple({**row, 'status': 'selected', 'reason': reason}
                       if row['source_id'] in chosen else row for row in plan.evidence)), chosen


async def run_real(store, state_root, category, inventory, extractor, recognize,
                    *, drive, disc_index=0, scan_reference=None,
                     snapshot_reference=None, publish_root=None, explicit_assignments=None,
                     photo_disc_confirmed=False, on_disc_reads_finished=None,
                       auto_association=False, detention_root=None,
                        category_future=None, presentation_references=None,
                        presentation_timeout=7200, presentation_threads=2,
                         fallback_space=None, disc_format=None, disc_metadata=None,
                         read_deadline=None, recover_drive=None, manual_rerip=None):
    """Overlap recognition and extraction, but never auto-release real output.

    ``extractor`` is a previously qualified MakeMKV or AudioCD instance.
    ``recognize`` receives the cycle ID; observations never create an automatic
    episode-to-source mapping. Partial files remain in detention on every error.
    Passing ``fallback_space`` (production) enables ``technical_fallback``.
    A ``DriveFault``, or reaching ``read_deadline`` (``time.monotonic``), ends
    all reading of this disc; the remaining titles are marked failed unread.
    If ``recover_drive`` (async, cycle -> bool) is given and returns true after
    a fault, only the failed or unread sources are retried once; verified
    sources are kept and failed partial output is moved aside, never deleted.
    A re-insert of an earlier cycle (``manual_rerip`` names it, or the
    production policy recognises it) with an identical scan inventory reuses
    that cycle's checksum-verified outputs and reads only the rest
    (``rerip.reuse``); any mismatch reads the whole disc.
    """
    if category not in ('movie', 'tv', 'music', 'audiobook'):
        raise ValueError('unsupported real category')
    if not inventory or not drive or drive == 'simulated-drive':
        raise ValueError('physical inventory and drive required')
    if len({t.source_id for t in inventory}) != len(inventory):
        raise ValueError('duplicate source ID')
    if not 0 < presentation_timeout <= 21600 or type(presentation_threads) is not int or not 1 <= presentation_threads <= 8:
        raise ValueError('bounded presentation verification limits required')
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
    # Automatic technical selection must not depend on an uncertain camera
    # category; identity and episode assignment are evaluated after detention.
    plan = select(inventory, 'unknown' if auto_association else category) if category in ('movie', 'tv') else None
    cycle = store.create(drive, category, {'simulated': False,
                                           'scan_reference': scan_reference,
                                            'snapshot_reference': snapshot_reference,
                                            'photo_disc_confirmed': photo_disc_confirmed is True and bool(snapshot_reference),
                                             'photo_scan_associated': auto_association is True and bool(snapshot_reference)
                                                and bool(scan_reference),
                                              'detention_root': str(detention),
                                              # Known from the scan before any recognition result.
                                              **({'disc_format': disc_format} if disc_format else {}),
                                               'category_pending': category_future is not None,
                                               **({'manual_rerip': manual_rerip}
                                                  if isinstance(manual_rerip, str) and manual_rerip else {})})
    video = category in ('movie', 'tv')
    if video:
        from .video_metadata import KEY, scan_report, record_recognition
        store.record(cycle, KEY, scan_report(
            cycle, inventory, disc_metadata, scan_reference, snapshot_reference))
        from .catalogue_search import record as record_search
        record_search(store, cycle, presentation_references or ())
    recipe = None
    if plan:
        from .presentation_authoring import prepare
        recipe = prepare(store, cycle, inventory, presentation_references or [])
        if recipe:
            selected_ids = {e['source_id'] for e in recipe['sources']}
            excluded = {e['source_id'] for e in recipe.get('excluded_sources', [])}
            reason = 'exact-scan presentation reference selects required variants; output proofs still pending'
            plan = replace(plan, selected=tuple(sorted(selected_ids)), deferred=(),
                skipped=tuple(sorted(excluded)), reason=reason,
                evidence=tuple({**row, 'status':'selected' if row['source_id'] in selected_ids else 'excluded',
                                'reason':reason} for row in plan.evidence))
    fallback = ()
    if plan and fallback_space is not None:
        plan, fallback = technical_fallback(plan, inventory, fallback_space)
    chosen = tuple(plan.selected) if plan else tuple(t.source_id for t in inventory)
    if len(set(chosen)) != len(chosen):
        raise ValueError('duplicate source ID')
    source_plan = {'selected': list(chosen),
                   'deferred': list(plan.deferred) if plan else [],
                   'skipped': list(plan.skipped) if plan else [],
                    'reason': plan.reason if plan else 'physical CD TOC order',
                    'technical_selection_kind': 'unknown' if auto_association and plan else category,
                    'source_inventory': [{'source_id': t.source_id, 'duration': t.duration}
                                         for t in inventory],
                    'title_decisions': list(plan.evidence) if plan else []}
    if fallback:
        source_plan['technical_fallback'] = list(fallback)
    store.record(cycle, 'source_plan', source_plan)
    store.decisions(cycle, source_plan)
    # Known from the scan; recorded before reading so a re-insert can be matched.
    from . import rerip
    store.record(cycle, 'disc_structure', {'source_inventory': rerip.structure(inventory),
                                           'scan_reference': scan_reference})
    if video and disc_metadata is not None:
        store.record(cycle, 'drive_disc_metadata', disc_metadata)
    store.state(cycle, 'extracting')
    reused = set()
    from .production_policy import previous_disc
    previous = previous_disc(store, cycle)
    if previous:
        record = rerip.reuse(store, cycle, previous, chosen, detention,
                             '.mkv' if video else '.flac', keep_writing=bool(recipe))
        reused = {int(source) for source in record['reused']}

    def keep_transcript(source):
        """Store this title's MakeMKV output in state; return its explanation."""
        lines = getattr(extractor, 'last_transcript', None)
        if not lines:
            return {}
        extractor.last_transcript = []
        log = root / 'extraction-logs' / f'{cycle}-source-{source}.txt'
        try:
            log.parent.mkdir(exist_ok=True, mode=0o700)
            log.write_text('\n'.join(lines) + '\n')
        except OSError as exc:  # Diagnostics never turn a good rip into a failure.
            store.record(cycle, f'extraction_log_error_{source}', str(exc)[:200])
            return {'messages': extraction_messages(lines)}
        return {'log': str(log), 'messages': extraction_messages(lines)}

    async def write(title, retry=False):
        source = title.source_id
        began = time.monotonic()
        folder = detention / cycle / f'source-{source}'
        extension = '.mkv' if category in ('movie', 'tv') else '.flac'
        path = folder / f'DETAINED_{cycle}_source{source}{extension}'
        if retry:
            if folder.exists():
                aside = folder.with_name(folder.name + '.failed-attempt')
                number = 1
                while aside.exists():
                    number += 1
                    aside = folder.with_name(f'{folder.name}.failed-attempt{number}')
                folder.rename(aside)  # Partial output stays retained for review.
            store.requeue(cycle, source)
        else:
            store.reserve(cycle, source, path)
        store.source_state(cycle, source, 'writing')
        async def read():
            if category in ('movie', 'tv'):
                def progress(event):
                    store.record(cycle, f'progress_source_{source}', event)
                return await extractor.extract(
                    disc_index, source, cycle, folder, on_progress=progress,
                    expected_duration=title.duration)
            return await extractor.extract(
                source, cycle, folder, expected_duration=title.duration)
        try:
            if read_deadline is None:
                actual, evidence = await read()
            else:
                limit = DriveFault('time limit for reading one disc reached')
                if time.monotonic() >= read_deadline:
                    raise limit
                try:
                    actual, evidence = await asyncio.wait_for(read(), read_deadline - time.monotonic())
                except asyncio.TimeoutError as exc:
                    raise limit from exc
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
            if recipe:
                # Remain busy until independent output verification finishes.
                # Worker/UI publish/delete requests cannot race this phase.
                for key in ('segments_verified','sample_frames','sample_source_sha256','presentation_check'):
                    evidence.pop(key, None)
            said = keep_transcript(source)
            if said.get('log'):
                evidence['makemkv_log'] = said['log']
            store.source_state(cycle, source, 'writing' if recipe else 'complete', evidence)
            store.record(cycle, f'seconds_source_{source}', round(time.monotonic() - began, 3))
        except asyncio.CancelledError:
            said = keep_transcript(source)
            store.source_state(cycle, source, 'interrupted', {'error': 'cancelled',
                **({'makemkv_log': said['log']} if said.get('log') else {})})
            raise
        except Exception as exc:
            said = keep_transcript(source)
            detail = ' '.join([str(exc)[:200], *(['MakeMKV:', *said['messages']]
                                                 if said.get('messages') else [])])
            store.source_state(cycle, source, 'failed', {'error': detail[:900],
                **({'makemkv_log': said['log']} if said.get('log') else {})})
            if isinstance(exc, DriveFault):
                return str(exc)[:200]

    observations = None
    async def findings():
        nonlocal observations
        began = time.monotonic()
        try:
            observations = await recognize(cycle)
            store.record(cycle, 'recognition', observations)
            if video:
                record_recognition(store, cycle, observations)
                record_search(store, cycle, presentation_references or ())
                try:
                    from .catalogue_search import refine_category
                    refine_category(store, cycle)
                except (ValueError, KeyError, TypeError) as exc:
                    store.record(cycle, 'category_refinement_error', type(exc).__name__)
        except asyncio.CancelledError:
            if video:
                record_recognition(store, cycle, interrupted=True)
            raise
        except Exception as exc:
            store.record(cycle, 'recognition_error', str(exc)[:500])
            if video:
                record_recognition(store, cycle, error=str(exc)[:500])
        finally:
            store.record(cycle, 'seconds_vision', round(time.monotonic() - began, 3))

    selected = [title for title in inventory
                if title.source_id in chosen and title.source_id not in reused]
    vision_task = asyncio.create_task(findings())
    try:
        # One optical drive cannot safely serve simultaneous extraction commands.
        # Recognition remains independent and overlaps the drive operation.
        async def read_all(titles, retry=False):
            fault = None
            for title in titles:
                if fault is None:
                    fault = await write(title, retry)
                    if fault:
                        store.record(cycle, 'drive_fault', fault)
                    continue
                source = title.source_id
                extension = '.mkv' if video else '.flac'
                if not retry:
                    store.reserve(cycle, source, detention / cycle / f'source-{source}' /
                                  f'DETAINED_{cycle}_source{source}{extension}')
                store.source_state(cycle, source, 'failed',
                                   {'error': 'not read: disc stopped after a drive fault'})
            return fault
        fault = await read_all(selected)
        if fault and recover_drive is not None:
            try:
                recovered = bool(await recover_drive(cycle))
            except (OSError, ValueError, RuntimeError) as exc:
                recovered = False
                store.record(cycle, 'drive_recovery_error', type(exc).__name__ + ': ' + str(exc)[:160])
            store.record(cycle, 'drive_recovery', {'fault': fault, 'recovered': recovered})
            if recovered:
                # Verified presentation sources stay 'writing' until finalize.
                pending = [t for t in selected
                           if store.source(cycle, t.source_id)['state'] == 'failed']
                store.record(cycle, 'drive_fault', None)
                store.record(cycle, 'drive_fault_recovered', fault)
                fault = await read_all(pending, retry=True)
        if on_disc_reads_finished is not None:
            try:
                await on_disc_reads_finished(cycle)
            except (OSError, ValueError, RuntimeError) as exc:
                store.record(cycle, 'tray_open_error', type(exc).__name__ + ': ' + str(exc)[:160])
        await vision_task
        if category_future is not None:
            try:
                refined = await category_future()
                if refined is None:
                    store.record(cycle, 'category_refinement_skipped', 'no usable vision claim')
                else:
                    store.technical_category(cycle, refined)
            except Exception as exc:
                store.record(cycle, 'category_refinement_error', type(exc).__name__)
            store.record(cycle, 'category_pending', False)
        if recipe:
            from .presentation_authoring import finalize
            await finalize(store, cycle, recipe, timeout=presentation_timeout, threads=presentation_threads)
    except BaseException:
        vision_task.cancel()
        await asyncio.gather(vision_task, return_exceptions=True)
        # Even cancellation never interprets an orphaned file as verified.
        store.state(cycle, 'interrupted')
        store.record(cycle, 'category_pending', False)
        raise
    # Every real output reaches detention before an independent policy decision.
    store.record(cycle, 'category_pending', False)
    store.state(cycle, 'review')
    return cycle, plan
