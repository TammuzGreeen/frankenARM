"""TV source-order checklists. Acceptance is not independent content verification."""
import hashlib
import json
import math
from pathlib import Path

from .evidence import reconcile
from .scan import parse_info


def _inventory(store, scope):
    scan = Path(scope['scan_reference']) / 'scan.txt'
    if (scan.parent.parent != store.path.parent.resolve() / 'scans' or
            any(p.is_symlink() for p in (scan, *scan.parents))):
        raise ValueError('checklist requires an owned retained scan')
    raw = scan.read_bytes()
    _, titles, _ = parse_info(raw.decode('utf-8', errors='replace'))
    plan = scope['source_plan']
    ids = [t.source_id for t in titles]
    planned = [t['source_id'] for t in plan['source_inventory']]
    selected = plan['selected']
    if (not ids or len(planned) != len(set(planned)) or set(ids) != set(planned) or
            not selected or any(type(s) is not int for s in selected) or
            len(selected) != len(set(selected)) or not set(selected) <= set(ids)):
        raise ValueError('checklist scan/source inventory mismatch')
    if plan.get('technical_fallback') or plan.get('deferred'):
        raise ValueError('unresolved technical source selection prevents checklist fallback')
    if (any(t.presentation_ambiguous or t.angle is not None for t in titles) or
            any(t.get('presentation_ambiguous') or t.get('angle') is not None
                for t in plan.get('title_decisions', []))):
        raise ValueError('known alternate-version ambiguity prevents checklist fallback')
    for index, a in enumerate(titles):
        for b in titles[index + 1:]:
            if ((a.playlist and a.playlist == b.playlist) or
                    (a.source_id in selected and b.source_id in selected and
                     set(a.segments) & set(b.segments))):
                raise ValueError('known alternate-version ambiguity prevents checklist fallback')
    return hashlib.sha256(raw).hexdigest(), {t.source_id: t for t in titles}


def _identity(scope):
    decision = reconcile(scope.get('recognition', []), category='tv',
                         disc_format=scope.get('disc_format'))
    fields = decision['fields']
    episodes = fields.get('episodes', [])
    if (decision['confidence'] != 'HIGH' or decision['missing'] or decision['unresolved'] or
            type(fields.get('season')) is not int or fields['season'] < 1 or
            not episodes or any(type(e) is not int or e < 1 for e in episodes) or
            len(set(episodes)) != len(episodes)):
        raise ValueError('checklist needs established, non-conflicting TV identity and episodes')
    if len(episodes) != len(scope['source_plan']['selected']):
        raise ValueError('episode/source counts do not match')
    return fields


def prepare(store, cycle, *, explicit=None):
    """Persist once; never replace an independent manifest, recipe or checklist."""
    scope = json.loads(store.cycle(cycle)['evidence'])
    if (store.cycle(cycle)['category'] != 'tv' or
            scope.get('publication_mapping') != 'source-order' or
            scope.get('presentation_manifest') is not None or scope.get('presentation_recipe') or
            scope.get('publication_checklist') is not None):
        return
    try:
        scan_sha, _ = _inventory(store, scope)
        fields = _identity(scope)
        selected = sorted(scope['source_plan']['selected'])
        mapping = dict(explicit) if explicit is not None else {}
        if (any(type(k) is not int or type(v) is not int for k, v in mapping.items()) or
                not set(mapping) <= set(selected) or
                not set(mapping.values()) <= set(fields['episodes']) or
                len(set(mapping.values())) != len(mapping)):
            raise ValueError('explicit episode mapping is contradictory')
        # Explicit associations always win; apply order only to the remainder.
        remaining = sorted(set(fields['episodes']) - set(mapping.values()))
        assumed = sorted(set(selected) - set(mapping))
        mapping.update(zip(assumed, remaining))
        rows = {r['source_id']: r for r in store.sources(cycle)}
        if set(rows) != set(selected):
            raise ValueError('selected optical source inventory is incomplete')
        store.record(cycle, 'publication_checklist', {
            'schema_version': 1, 'cycle_id': cycle, 'category': 'tv',
            'scan_sha256': scan_sha, 'independently_verified': False,
            'version_completeness': 'not independently established',
            'series': fields['series'], 'season': fields['season'],
            'sources': [{'source_id': sid, 'episode': mapping[sid],
                         'mapping_basis': 'source-order-assumption' if sid in assumed else 'explicit-source-mapping',
                         'sha256': json.loads(rows[sid]['evidence']).get('sha256')}
                        for sid in selected]})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        store.record(cycle, 'publication_checklist_error', str(exc)[:220])


def verify(store, cycle, scope):
    """Revalidate the whole set, also under the existing publication write lock."""
    checklist = scope['publication_checklist']
    if scope.get('publication_mapping') != 'source-order':
        raise ValueError('strict mode requires independently verified presentations')
    if (checklist.get('schema_version') != 1 or checklist.get('cycle_id') != cycle or
            checklist.get('category') != 'tv' or store.cycle(cycle)['category'] != 'tv' or
            checklist.get('independently_verified') is not False):
        raise ValueError('invalid publication checklist authority or cycle')
    scan_sha, inventory = _inventory(store, scope)
    if checklist['scan_sha256'] != scan_sha:
        raise ValueError('publication checklist does not match retained scan')
    fields = _identity(scope)
    if fields['series'] != checklist['series'] or fields['season'] != checklist['season']:
        raise ValueError('publication checklist identity changed')
    entries = checklist['sources']
    selected = scope['source_plan']['selected']
    if (len(entries) != len(selected) or {e['source_id'] for e in entries} != set(selected) or
            any(type(e['episode']) is not int or e['episode'] < 1 or
                e['mapping_basis'] not in ('source-order-assumption', 'explicit-source-mapping') for e in entries) or
            sorted(e['episode'] for e in entries) != sorted(fields['episodes'])):
        raise ValueError('publication checklist episode/source coverage mismatch')
    assumed = sorted((e for e in entries if e['mapping_basis'] == 'source-order-assumption'),
                     key=lambda e: e['source_id'])
    if [e['episode'] for e in assumed] != sorted(e['episode'] for e in assumed):
        raise ValueError('source-order checklist mapping changed')
    rows = {r['source_id']: r for r in store.sources(cycle)}
    if set(rows) != set(selected):
        raise ValueError('required checklist extraction missing')
    sources = {}
    for entry in entries:
        sid = entry['source_id']
        row, title = rows[sid], inventory[sid]
        evidence = json.loads(row['evidence'])
        if (row['state'] not in ('complete', 'released') or evidence.get('verified') is not True or
                evidence.get('process_exit') != 0 or evidence.get('simulated') or
                evidence.get('source_id') != sid or not isinstance(entry['sha256'], str) or
                len(entry['sha256']) != 64 or entry['sha256'] != evidence.get('sha256')):
            raise ValueError(f'source {sid}: checklist extraction/source binding unverified')
        duration = evidence.get('duration')
        if (type(duration) not in (float, int) or not math.isfinite(duration) or duration <= 0 or
                title.duration <= 0 or abs(duration - title.duration) > max(2, title.duration * .02)):
            raise ValueError(f'source {sid}: checklist duration mismatch')
        if not {'video', 'audio'} <= {s.get('codec_type') for s in evidence.get('streams', [])}:
            raise ValueError(f'source {sid}: checklist video/audio streams missing')
        if title.chapters is not None and title.chapters != evidence.get('chapters'):
            raise ValueError(f'source {sid}: checklist chapters differ from scan')
        if row['state'] == 'complete':
            path = Path(row['path'])
            detention = Path(scope.get('detention_root', store.path.parent.resolve() / 'detention'))
            expected = detention / cycle / f'source-{sid}' / f'DETAINED_{cycle}_source{sid}.mkv'
            if (path != expected or any(p.is_symlink() for p in (path, *path.parents)) or
                    not path.is_file() or path.stat().st_size != evidence.get('bytes')):
                raise ValueError(f'source {sid}: checklist file missing or changed')
            digest = hashlib.sha256()
            with path.open('rb') as media:
                for block in iter(lambda: media.read(1024 * 1024), b''):
                    digest.update(block)
            if digest.hexdigest() != entry['sha256']:
                raise ValueError(f'source {sid}: checklist file hash changed')
        sources[sid] = {'series': checklist['series'], 'season': checklist['season'],
            'episode': entry['episode'], 'category': 'tv', 'source_id': sid,
            'version': 'Main', 'program': f"episode-{entry['episode']}"}
    return {'status': 'accepted_assumption', 'sources': sources, 'blockers': [],
            'independently_verified': False, 'scan_sha256': scan_sha}
