"""Build attempt-specific manifests from approved scan-bound local references.

References supply the independent expected inventory and known-footage anchors.
Only the retained extraction supplies hashes, decoded frames and integrity
evidence. Neither OCR nor title/angle ordering can create an approved mapping.
"""
import asyncio
import copy
import hashlib
import json
import math
import re
import time
import uuid
from pathlib import Path

from .extract import ExtractionError, run_process
from .presentations import manifest_inventory, verify

FRAME_ALGORITHM = 'ffmpeg-rgb24-sha256-v1'


class MappingMismatch(ValueError):
    def __init__(self, message, frames):
        super().__init__(message)
        self.frames = frames


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024), b''):
            digest.update(block)
    return digest.hexdigest()


def prepare(store, cycle, inventory, references):
    """Persist a recipe snapshot; return no recipe rather than guess a mapping."""
    try:
        scope = json.loads(store.cycle(cycle)['evidence'])
        scan = Path(scope['scan_reference'])/'scan.txt'
        root = store.path.parent.resolve()
        if (scan.parent.parent != root/'scans' or
                any(p.is_symlink() for p in (scan, *scan.parents))):
            raise ValueError('presentation scan is not an owned retained scan')
        scan_sha = file_sha256(scan)
        if not isinstance(references, (list,tuple)) or len(references) > 100:
            raise ValueError('bounded local presentation-reference list required')
        matches = {}
        for reference in references:
            if not isinstance(reference, dict) or reference.get('presentation_authorized') is not True:
                continue
            template = reference.get('presentation_plan')
            if not isinstance(template, dict) or template.get('scan_sha256') != scan_sha:
                continue
            fingerprint = hashlib.sha256(json.dumps(template, sort_keys=True).encode()).hexdigest()
            matches[fingerprint] = reference
        if len(matches) != 1:
            raise ValueError('unknown presentation mapping: need one authorized, exact-scan reference')
        reference = next(iter(matches.values()))
        recipe = copy.deepcopy(reference['presentation_plan'])
        recipe['cycle_id'] = cycle
        authority = recipe.get('authority', {})
        if (authority.get('approved_for_automatic_publication') is not True or
                not authority.get('confirmed_by') or recipe.get('frame_hash_algorithm') != FRAME_ALGORITHM):
            raise ValueError('presentation reference lacks explicit authority or supported frame anchors')
        if not isinstance(recipe.get('sources'), list) or not 1 <= len(recipe['sources']) <= 200:
            raise ValueError('bounded expected presentation source list required')
        missing = {e['source_id'] for e in recipe['sources']} - {t.source_id for t in inventory}
        if missing:
            raise ValueError('missing expected presentation sources in current scan: ' +
                             ', '.join(map(str, sorted(missing))))
        plan = {'selected':[e['source_id'] for e in recipe['sources']],
                'source_inventory':[{'source_id':t.source_id} for t in inventory]}
        parsed, _, entries = manifest_inventory(recipe, cycle, scan, plan)
        for title in inventory:
            actual = parsed[title.source_id]
            if any(getattr(title, key) != getattr(actual, key) for key in
                   ('duration','chapters','playlist','angle','segments','streams','presentation_ambiguous')):
                raise ValueError('production inventory differs from retained presentation scan')
        for entry in entries:
            label = entry['label_evidence']
            frames = label['frame_sha256']
            if (label.get('kind') not in ('known-footage', 'human-confirmed') or
                    not label.get('reference') or not isinstance(frames, dict) or not 1 <= len(frames) <= 8):
                raise ValueError('unknown version mapping: independent known-footage anchors required')
            normalized = {}
            for stamp, digest in frames.items():
                position = float(stamp)
                if (not math.isfinite(position) or not 0 < position < entry['duration_seconds'] or
                        not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
                    raise ValueError('invalid known-footage anchor')
                key = f'{position:.6f}'
                if key in normalized or float(key) <= 0:
                    raise ValueError('ambiguous or out-of-range frame sampling position')
                normalized[key] = digest
            label['frame_sha256'] = normalized
        origin = {'reference_id':reference.get('id'), 'file':reference.get('file'),
                  'reference_sha256':reference.get('presentation_reference_sha256'),
                  'scan_sha256':scan_sha, 'frame_hash_algorithm':FRAME_ALGORITHM}
        recipe['origin'] = origin
        store.record(cycle, 'presentation_recipe', recipe)
        store.record(cycle, 'presentation_authoring', {'status':'planned', **origin})
        return recipe
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        store.record(cycle, 'presentation_authoring', {'status':'blocked', 'reason':str(exc)[:220]})
        return None


async def capture_frame(media, stamp, folder, *, timeout=60, threads=2):
    """Retain a PNG and hash its canonical native-resolution RGB24 pixels."""
    media, folder = Path(media), Path(folder)
    position = float(stamp)
    if not math.isfinite(position) or position <= 0:
        raise ValueError('invalid frame sampling position')
    stamp = f'{position:.6f}'
    if not media.is_file() or media.is_symlink():
        raise ValueError('frame capture requires retained regular media, never a drive')
    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
    png = folder/'frame.png'
    started = time.monotonic()
    def remaining():
        budget = timeout-(time.monotonic()-started)
        if budget <= 0:
            raise ExtractionError('frame verification deadline exceeded')
        return budget
    await run_process(['ffmpeg', '-nostdin', '-v', 'error', '-xerror',
        '-threads', str(threads), '-ss', str(stamp), '-i', str(media),
        '-map', '0:v:0', '-frames:v', '1', '-threads', '1', '-c:v', 'png', '-n', str(png)],
        cwd=folder, timeout=remaining(), stall=remaining())
    if png.is_symlink() or not png.is_file() or not 0 < png.stat().st_size <= 64*1024**2:
        raise ValueError('bounded distinguishing frame unavailable')
    result = await run_process(['ffmpeg', '-nostdin', '-v', 'error', '-threads', str(threads),
        '-i', str(png), '-map', '0:v:0', '-frames:v', '1', '-pix_fmt', 'rgb24',
        '-threads', '1', '-c:v', 'rawvideo', '-f', 'hash', '-hash', 'sha256', '-'],
        cwd=folder, timeout=remaining(), stall=remaining())
    hashes = [line.partition('=')[2] for line in result['lines'] if
              re.fullmatch(r'SHA256=[0-9a-f]{64}', line)]
    if len(hashes) != 1:
        raise ValueError('canonical frame hash unavailable')
    return {'position_seconds':str(stamp), 'path':str(png), 'pixel_sha256':hashes[0],
            'image_sha256':file_sha256(png), 'algorithm':FRAME_ALGORITHM}


async def prove_output(store, cycle, row, entry, *, timeout, threads):
    scope = json.loads(store.cycle(cycle)['evidence'])
    detention = Path(scope['detention_root'])
    media = Path(row['path'])
    expected = detention/cycle/f"source-{row['source_id']}"/f"DETAINED_{cycle}_source{row['source_id']}.mkv"
    if (media != expected or media.is_symlink() or not media.is_file() or
            any(p.is_symlink() for p in media.parents)):
        raise ValueError('presentation proof requires the exact owned detained source')
    evidence = json.loads(row['evidence'])
    video = next((s for s in evidence['streams'] if s.get('codec_type') == 'video'), {})
    width, height = video.get('width'), video.get('height')
    if (type(width) is not int or type(height) is not int or min(width,height) <= 0 or
            width > 4096 or height > 2160):
        raise ValueError('unknown or excessive frame dimensions; no unbounded decode')
    if await asyncio.to_thread(file_sha256, media) != evidence['sha256']:
        raise ValueError('presentation changed before verification')
    started = time.monotonic()
    def remaining():
        budget = timeout-(time.monotonic()-started)
        if budget <= 0:
            raise ExtractionError('presentation verification deadline exceeded')
        return budget
    # Decode the complete retained video/audio presentation, after optical reads
    # and recognition have finished. Nothing is reencoded into the media file.
    await run_process(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-err_detect', 'explode',
        '-threads', str(threads), '-i', str(media), '-map', '0:v', '-map', '0:a',
        '-sn', '-dn', '-threads', str(threads), '-f', 'null', '-'],
        cwd=media.parent, timeout=remaining(), stall=remaining())
    base = store.path.parent.resolve()/'presentation-evidence'/cycle/f"source-{row['source_id']}"
    if any(p.is_symlink() for p in (base, *base.parents)):
        raise ValueError('unsafe presentation evidence destination')
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    samples, frames = [], {}
    for stamp, expected_hash in entry['label_evidence']['frame_sha256'].items():
        sample = await capture_frame(media, stamp, base/uuid.uuid4().hex,
                                     timeout=remaining(), threads=threads)
        samples.append(sample)
        frames[stamp] = sample['pixel_sha256']
        if sample['pixel_sha256'] != expected_hash:
            raise MappingMismatch(
                f"unknown version/episode mapping for source {row['source_id']}: known footage differs", samples)
    if await asyncio.to_thread(file_sha256, media) != evidence['sha256']:
        raise ValueError('presentation changed during verification')
    return {'segments_verified':True, 'sample_source_sha256':evidence['sha256'], 'sample_frames':frames,
            'presentation_check':{'status':'verified', 'method':'full-video-audio-decode-and-known-footage',
                'source_sha256':evidence['sha256'], 'frames':samples, 'threads':threads,
                'elapsed_seconds':round(time.monotonic()-started, 3)}}


async def finalize(store, cycle, recipe, *, timeout=7200, threads=2):
    """Bind extracted proofs to the recipe; never fabricate technical booleans."""
    if not recipe:
        return
    results, reasons = [], []
    for entry in recipe['sources']:
        sid = entry['source_id']
        row = store.source(cycle, sid)
        if not row or row['state'] != 'writing' or json.loads(row['evidence']).get('verified') is not True:
            reasons.append(f'required presentation source {sid} did not finish extraction')
            continue
        evidence = json.loads(row['evidence'])
        try:
            proof = await prove_output(store, cycle, row, entry, timeout=timeout, threads=threads)
            evidence.update(proof)
            entry['label_evidence']['source_sha256'] = evidence['sha256']
            result = {'source_id':sid, 'status':'verified'}
        except (OSError, ValueError, KeyError, TypeError, ExtractionError) as exc:
            reason = str(exc)[:220]
            evidence['presentation_check'] = {'status':'blocked', 'reason':reason,
                'source_sha256':evidence['sha256'], 'frames':getattr(exc, 'frames', [])}
            evidence.pop('segments_verified', None)
            evidence.pop('sample_frames', None)
            evidence.pop('sample_source_sha256', None)
            reasons.append(reason)
            result = {'source_id':sid, 'status':'blocked', 'reason':reason}
        with store.db:
            store.db.execute('BEGIN IMMEDIATE')
            current = store.source(cycle, sid)
            if current['state'] != 'writing' or current['path'] != row['path']:
                raise ValueError('presentation source state changed during verification')
            store.db.execute("UPDATE sources SET state='complete',evidence=? WHERE cycle_id=? AND source_id=?",
                             (json.dumps(evidence), cycle, sid))
        results.append(result)
    if not reasons:
        store.record(cycle, 'presentation_manifest', recipe)
        report = verify(store, cycle)
        reasons.extend(report['blockers'])
    store.record(cycle, 'presentation_authoring', {
        'status':'blocked' if reasons else 'verified', 'origin':recipe.get('origin'),
        'source_results':results, 'blockers':reasons})
