"""Fail-closed, scan-bound expected-presentation manifests for video publication.

An absence of an angle message proves nothing. A trusted independent inventory
must explicitly state even a single expected version. Model output cannot create
this manifest. The technical/frame records are supplied by verification, not OCR.
"""
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

from .scan import parse_info


def _sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)


def _streams(values):
    if not isinstance(values, list) or not values:
        raise ValueError('explicit expected video/audio/subtitle stream inventory required')
    result = []
    for stream in values:
        kind, codec = stream['codec_type'], stream['codec_name']
        if kind not in ('video', 'audio', 'subtitle') or not isinstance(codec, str) or not codec:
            raise ValueError('invalid stream inventory')
        result.append((kind, codec, stream.get('tags', {}).get('language', 'und'),
            *(stream.get(key) for key in ('profile','channels','sample_rate','width','height','pix_fmt'))))
    return Counter(result)


def verify(store, cycle):
    """Validate the entire required set before allowing any of its sources out."""
    try:
        return _verify(store, cycle)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {'status':'incomplete', 'sources':{}, 'blockers':['presentation verification: ' + str(exc)[:220]]}


def _verify(store, cycle):
    scope = json.loads(store.cycle(cycle)['evidence'])
    plan = scope.get('source_plan', {})
    manifest = scope.get('presentation_manifest')
    if manifest is None and store.cycle(cycle)['category'] == 'movie':
        return _single_movie(store, cycle, scope, plan)
    inventory, expected, entries = manifest_inventory(
        manifest, cycle, Path(scope['scan_reference']) / 'scan.txt', plan)
    source_ids = [p['source_id'] for p in entries]
    rows = {r['source_id']:r for r in store.sources(cycle)}
    if set(rows) != set(source_ids):
        raise ValueError('required presentation extraction missing')
    return _verify_outputs(manifest, inventory, expected, entries, rows)


def _single_movie(store, cycle, scope, plan):
    """A film needs no edition/version. Without a manifest, one selected source is
    publishable only when the retained scan shows no alternate cut or angle."""
    selected = plan.get('selected', [])
    if len(selected) != 1 or type(selected[0]) is not int or plan.get('deferred') or plan.get('technical_fallback'):
        raise ValueError('explicit expected-presentation manifest missing (several candidate cuts, none chosen)')
    sid = selected[0]
    scan = Path(scope['scan_reference']) / 'scan.txt'
    if scan.is_symlink() or scan.parent.is_symlink() or not scan.is_file():
        raise ValueError('retained scan missing or unsafe')
    _, titles, _ = parse_info(scan.read_bytes().decode('utf-8', errors='replace'))
    chosen = [t for t in titles if t.source_id == sid]
    if not titles or len(chosen) != 1 or any(t.presentation_ambiguous or t.angle is not None for t in titles) or any(
            t.get('presentation_ambiguous') or t.get('angle') is not None for t in plan.get('title_decisions', [])):
        raise ValueError('explicit expected-presentation manifest missing (ambiguous or alternate presentation in scan)')
    for other in titles:
        if other is not chosen[0] and ((other.playlist and other.playlist == chosen[0].playlist) or
                                       set(other.segments) & set(chosen[0].segments)):
            raise ValueError('explicit expected-presentation manifest missing (alternate cut shares playlist or segments)')
    rows = {r['source_id']: r for r in store.sources(cycle)}
    if set(rows) != {sid}:
        raise ValueError('required presentation extraction missing')
    row = rows[sid]
    evidence = json.loads(row['evidence'])
    if (row['state'] not in ('complete', 'released') or evidence.get('verified') is not True or
            not _sha(evidence.get('sha256')) or evidence.get('source_id') != sid):
        raise ValueError(f'source {sid}: extraction/source binding unverified')
    return {'status':'verified', 'sources':{sid:{'category':'movie', 'source_id':sid, 'unmanifested':True}},
            'blockers':[]}


def manifest_inventory(manifest, cycle, scan, plan):
    """Shared scan/expected-set checks, before extraction and before release."""
    if not isinstance(manifest, dict):
        raise ValueError('explicit expected-presentation manifest missing (single version is not inferred)')
    if (manifest.get('schema_version') != 1 or manifest.get('cycle_id') != cycle or
            manifest.get('category') not in ('tv', 'movie')):
        raise ValueError('manifest schema, cycle or category mismatch')
    authority = manifest.get('authority', {})
    if (authority.get('kind') not in ('human-confirmed', 'structure-inspection') or
            not authority.get('reference') or authority.get('complete_inventory') is not True):
        raise ValueError('complete independent presentation inventory is not confirmed')
    if scan.is_symlink() or scan.parent.is_symlink() or not scan.is_file():
        raise ValueError('retained scan missing or unsafe')
    raw_scan = scan.read_bytes()
    if hashlib.sha256(raw_scan).hexdigest() != manifest.get('scan_sha256'):
        raise ValueError('manifest does not match retained scan')
    _, titles, _ = parse_info(raw_scan.decode('utf-8', errors='replace'))
    if not titles or any(t.presentation_ambiguous for t in titles) or any(
            t.get('presentation_ambiguous') for t in plan.get('title_decisions', [])):
        raise ValueError('ambiguous or unparsed playlist/angle scan requires inspection')
    inventory = {t.source_id:t for t in titles}
    planned = [t['source_id'] for t in plan.get('source_inventory', [])]
    if len(planned) != len(set(planned)) or set(planned) != set(inventory):
        raise ValueError('retained scan and source inventory differ')
    expected = [(p['program'], p['version']) for p in manifest['expected']]
    if (not expected or len(set(expected)) != len(expected) or any(
            not isinstance(v, str) or not v.strip() or len(v) > 100 for pair in expected for v in pair)):
        raise ValueError('invalid or duplicate expected program/version')
    entries = manifest['sources']
    source_ids = [p['source_id'] for p in entries]
    if len(set(source_ids)) != len(source_ids) or any(type(s) is not int for s in source_ids):
        raise ValueError('ambiguous source-to-presentation mapping')
    actual = [(p['program'], p['version']) for p in entries]
    if Counter(actual) != Counter(expected):
        raise ValueError('missing, extra or duplicate expected presentation/version')
    excluded = manifest.get('excluded_sources', [])
    excluded_ids = [p['source_id'] for p in excluded]
    if (len(set(excluded_ids)) != len(excluded_ids) or set(source_ids) & set(excluded_ids) or
            any(not p.get('reason') or not p.get('evidence') for p in excluded) or
            set(source_ids) | set(excluded_ids) != set(inventory) or
            set(plan.get('selected', [])) != set(source_ids)):
        raise ValueError('presentation manifest does not account for every selected/scanned title')
    selected_playlists = {inventory[sid].playlist for sid in source_ids}
    if any(inventory[sid].playlist and inventory[sid].playlist in selected_playlists for sid in excluded_ids):
        raise ValueError('alternate presentations of a selected playlist cannot be excluded as extras/duplicates')
    return inventory, expected, entries


def _verify_outputs(manifest, inventory, expected, entries, rows):
    sources = {}
    for entry in entries:
        sid = entry['source_id']
        row, title = rows[sid], inventory[sid]
        evidence = json.loads(row['evidence'])
        if row['state'] not in ('complete', 'released') or evidence.get('verified') is not True:
            raise ValueError(f'source {sid}: required presentation failed extraction/verification')
        if (not _sha(evidence.get('sha256')) or evidence.get('segments_verified') is not True or
                evidence.get('source_id') != sid):
            raise ValueError(f'source {sid}: source binding or segment integrity unverified')
        if row['state'] == 'complete':
            path = Path(row['path'])
            if (not path.is_file() or path.is_symlink() or any(p.is_symlink() for p in path.parents) or
                    path.stat().st_size != evidence.get('bytes')):
                raise ValueError(f'source {sid}: required presentation file missing or changed')
            digest = hashlib.sha256()
            with path.open('rb') as media:
                for block in iter(lambda:media.read(1024*1024), b''):
                    digest.update(block)
            if digest.hexdigest() != evidence['sha256']:
                raise ValueError(f'source {sid}: required presentation file hash changed')
        if (entry.get('playlist') != title.playlist or entry.get('angle') != title.angle or
                tuple(entry['segments']) != title.segments):
            raise ValueError(f'source {sid}: playlist/angle/segment mapping differs from scan')
        duration = entry['duration_seconds']
        if (type(duration) not in (int,float) or duration <= 0 or
                not math.isfinite(duration) or type(evidence.get('duration')) not in (int,float) or
                not math.isfinite(evidence['duration']) or
                abs(evidence['duration']-duration) > max(2, duration*.02) or
                abs(title.duration-duration) > max(2, duration*.02)):
            raise ValueError(f'source {sid}: presentation duration mismatch')
        chapters = entry['chapters']
        if (type(chapters) is not int or chapters < 0 or title.chapters != chapters or
                evidence.get('chapters') != chapters):
            raise ValueError(f'source {sid}: chapter completeness unverified')
        streams = _streams(entry['streams'])
        if (not any(s[0] == 'video' for s in streams) or not any(s[0] == 'audio' for s in streams) or
                _streams(evidence['streams']) != streams):
            raise ValueError(f'source {sid}: original video/audio/subtitle streams missing or changed')
        label = entry['label_evidence']
        if (label.get('kind') not in ('human-confirmed', 'known-footage') or
                not label.get('reference') or label.get('source_sha256') != evidence['sha256']):
            raise ValueError(f'source {sid}: version label has no source-bound independent evidence')
        identity = entry['identity']
        if manifest['category'] == 'tv':
            if (not identity.get('series') or type(identity.get('season')) is not int or
                    identity['season'] < 0 or type(identity.get('episode')) is not int or identity['episode'] < 1):
                raise ValueError('canonical TV episode association missing')
        elif not identity.get('title'):
            raise ValueError('canonical film identity missing')
        sources[sid] = {**identity, 'version':entry['version'], 'source_id':sid,
                        'category':manifest['category'], 'program':entry['program']}
    program_identities = []
    for program in {p[0] for p in expected}:
        group = [p for p in entries if p['program'] == program]
        if len({json.dumps(p['identity'], sort_keys=True) for p in group}) != 1:
            raise ValueError('alternate versions mapped to different canonical programs')
        canonical = json.dumps(group[0]['identity'], sort_keys=True)
        if canonical in program_identities:
            raise ValueError('one canonical program split across multiple presentation groups')
        program_identities.append(canonical)
        for index, a in enumerate(group):
            for b in group[index+1:]:
                first, second = (json.loads(rows[p['source_id']]['evidence']) for p in (a,b))
                if first['sha256'] == second['sha256']:
                    raise ValueError('identical files cannot prove distinct presentations')
                if any(e.get('sample_source_sha256') != e['sha256'] for e in (first, second)):
                    raise ValueError('distinguishing frames are not bound to the extracted files')
                fa, fb = first.get('sample_frames', {}), second.get('sample_frames', {})
                if not any(_sha(fa[t]) and _sha(fb[t]) and fa[t] != fb[t] for t in fa.keys() & fb.keys()
                           if 0 < float(t) < min(first['duration'], second['duration'])):
                    raise ValueError('genuine presentation differences at matched sample points unverified')
    return {'status':'verified', 'sources':sources, 'blockers':[]}


def require_release(store, cycle, source, category, facts):
    from .evidence import normalize
    presentation = verify(store, cycle)
    if presentation['status'] != 'verified':
        raise ValueError('; '.join(presentation['blockers']))
    expected = presentation['sources'].get(source, {})
    if expected.get('unmanifested'):
        return  # edition optional; facts (title, any given edition) are the operator's
    keys = ('title','version') if category == 'movie' else ('series','season','episode','version')
    if expected.get('category') != category or any(
            normalize(k, expected.get(k)) != normalize(k, facts.get(k) or (
                'Main' if k == 'version' else None)) for k in keys):
        raise ValueError('release facts differ from verified presentation manifest')
