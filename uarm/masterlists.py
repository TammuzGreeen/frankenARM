"""Bounded, descriptive Recognition Helper references; no implicit release approval."""
import copy
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

ALIASES = json.loads(Path(__file__).with_name('identity_aliases.json').read_text())

# Pin the two real references in Recognition Helper's repository. The Cedar
# Valley example is intentionally synthetic and is never a trusted reference.
TRUSTED_HELPER = {
    'helper-tos-s01d06.json': (
        'tests/fixtures/historical/arm-season-queue/examples/masterlist-drafts/tos/arm_vision_masterlist_v2.json',
        '2410a8a37497e872fe25401b037eb3c7744066e890b0e04a4c4a8a67094e67ad'),
    'helper-tng-s02.json': (
        'tests/fixtures/historical/arm-season-queue/examples/masterlists/verified-metadata/tng/tng_season_02.json',
        'f5efaed5f4714cca9043eaa169a826c89f858cc340c6149561a94211cf7820be'),
}


def normalize(value):
    text = unicodedata.normalize('NFKD', str(value)).casefold()
    return re.sub(r'[^\w]+', ' ', text).strip()


def expand(data, source):
    if not isinstance(data, dict):
        raise ValueError('masterlist must be an object')
    if 'facts' in data:
        return [{**data, 'id': str(data.get('id', source)), 'file': source}]
    if 'discs' not in data or not isinstance(data['discs'], list):
        return [{**data, 'file': source}]
    if len(data['discs']) > 100:
        raise ValueError('too many masterlist discs')
    result = []
    for disc in data['discs']:
        if not isinstance(disc, dict):
            raise ValueError('invalid masterlist disc')
        episodes = disc.get('episodes', [])
        if not isinstance(episodes, list):
            raise ValueError('invalid masterlist episodes')
        facts = {key: data[key] for key in ('series', 'season', 'edition', 'series_year', 'title')
                 if data.get(key) is not None}
        facts['media_type'] = 'tv' if facts.get('series') else 'movie'
        if disc.get('number') is not None:
            facts['disc'] = disc['number']
        facts['episodes'] = [ep['number'] for ep in episodes
                             if isinstance(ep, dict) and type(ep.get('number')) is int]
        result.append({'id': str(data.get('id', source)) + '/' + str(disc.get('id', disc.get('number', 'partial'))),
                       'facts': facts, 'aliases': data.get('title_aliases', []),
                       'episode_names': {str(ep['number']): ep['title'] for ep in episodes
                                         if isinstance(ep, dict) and type(ep.get('number')) is int
                                         and isinstance(ep.get('title'), str)},
                       'expected_count': len(episodes), 'sources': disc.get('sources', {}),
                       'provenance': data.get('provenance', []), 'file': source,
                       'legacy_approved': data.get('approved'),
                       'unresolved': disc.get('unresolved', []),
                       'descriptive_disc': copy.deepcopy(disc),
                       'edition_name': data.get('edition_name'),
                       'disc_totals': copy.deepcopy(data.get('disc_totals', {})),
                        'historical_source_pairs': copy.deepcopy(data.get('historical_source_pairs', [])),
                        'presentation_plan': copy.deepcopy(disc.get('presentation_plan')),
                        'reference_origin': copy.deepcopy(data.get('reference_origin'))})
        # Historical source pairs/printed inventory are descriptive, never a
        # current-disc title-index assignment without exact scan scope.
    return result


def load(folder):
    root = Path(folder)
    if not root.is_dir() or root.is_symlink():
        return []
    files = sorted(path for path in root.rglob('*') if path.suffix.lower() in ('.json', '.yaml', '.yml'))
    if len(files) > 100:
        raise ValueError('too many masterlists')
    result = []
    for path in files:
        if (path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or
                not path.is_file() or path.stat().st_size > 1024 * 1024):
            raise ValueError('unsafe masterlist file')
        raw = path.read_bytes()
        if len(raw) > 1024*1024:
            raise ValueError('oversized masterlist file')
        if path.suffix.lower() == '.json':
            content = json.loads(raw)
        else:
            try:
                import yaml
            except ImportError as exc:
                raise ValueError('PyYAML required to import YAML masterlists') from exc
            content = yaml.safe_load(raw.decode())
        records = expand(content, path.name)
        pinned = TRUSTED_HELPER.get(path.name)
        trusted = bool(pinned and path.suffix.lower() == '.json' and
                       hashlib.sha256(raw).hexdigest() == pinned[1])
        for record in records:
            # This is a separate, explicit local authoring decision, never the
            # historical helper's "approved" flag or a second recognition vote.
            recipe = record.get('presentation_plan')
            authority = recipe.get('authority', {}) if isinstance(recipe, dict) else {}
            info = path.stat()
            record['presentation_authorized'] = bool(
                info.st_uid == os.geteuid() and not info.st_mode & 0o022 and
                authority.get('approved_for_automatic_publication') is True and
                isinstance(authority.get('confirmed_by'), str) and authority['confirmed_by'].strip() and
                authority.get('complete_inventory') is True and
                authority.get('kind') in ('human-confirmed', 'structure-inspection'))
            if record['presentation_authorized']:
                record['presentation_reference_sha256'] = hashlib.sha256(raw).hexdigest()
            record['trusted'] = trusted
            if trusted:
                record['trusted_origin'] = 'recognition-helper/' + pinned[0]
                record['trusted_sha256'] = pinned[1]
            result.append(record)
    # Recognition Helper collapses identical imported descriptive references,
    # without treating a second copy as an independent corroborating source.
    unique = {}
    for record in result:
        fingerprint = json.dumps({k: record.get(k) for k in ('id', 'facts', 'aliases',
            'episode_names', 'sources', 'edition_name', 'disc_totals', 'presentation_plan',
            'presentation_authorized')}, sort_keys=True, default=str)
        previous = unique.get(fingerprint)
        if previous is None:
            unique[fingerprint] = record
        else:
            previous.setdefault('additional_sources', []).append(record['file'])
            if record.get('trusted'):
                previous.update(trusted=True, trusted_origin=record['trusted_origin'],
                                trusted_sha256=record['trusted_sha256'])
    return list(unique.values())


def import_helper(repository, folder):
    """Copy only pinned originals; never replace local edits or corrections."""
    repository, folder = Path(repository), Path(folder)
    if repository.is_symlink() or folder.is_symlink():
        raise ValueError('unsafe masterlist root')
    imports = []
    for name, (relative, digest) in TRUSTED_HELPER.items():
        source = repository / relative
        if (source.is_symlink() or not source.is_file() or source.stat().st_size > 1024 * 1024):
            raise ValueError('trusted helper reference unavailable')
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest or not expand(json.loads(raw), name):
            raise ValueError('helper masterlist differs from pinned reference')
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        if target.is_symlink():
            raise ValueError('unsafe imported masterlist')
        if target.exists():
            if not target.is_file() or target.read_bytes() != raw:
                raise ValueError('existing UARM reference differs; refusing overwrite')
            action = 'already_imported'
        else:
            with target.open('xb') as output:
                output.write(raw)
                output.flush()
                import os
                os.fsync(output.fileno())
            action = 'imported'
        imports.append({'file': name, 'action': action, 'sha256': digest,
                        'disc_references': len(expand(json.loads(raw), name))})
    return imports


def import_document(document, folder, name=None):
    """The reviewed masterlist import (web and operator tool): validate, never overwrite.

    The stored document keeps its original provenance losslessly. The import-
    file prefix is an explicit unverified policy gate, not approval.
    """
    import uuid
    from .runtime import durable_json
    folder = Path(folder)
    if folder.is_symlink():
        raise ValueError('unsafe masterlist root')
    if not isinstance(document, dict):
        raise ValueError('masterlist must be an object')
    name = name or 'import-' + uuid.uuid4().hex + '.json'
    if not re.fullmatch(r'import-[a-z0-9][a-z0-9-]{0,80}\.json', name):
        raise ValueError('invalid import file name')
    refs = expand(document, 'web-import')
    if not refs or len(refs) > 100:
        raise ValueError('empty or oversized masterlist')
    folder.mkdir(parents=True, exist_ok=True)
    existing = {ref['id'] for ref in load(folder)}
    if any(ref['id'] in existing for ref in refs):
        raise ValueError('masterlist ID already exists; no overwrite')
    target = folder / name
    if target.exists() or target.is_symlink():
        raise ValueError('masterlist file already exists; no overwrite')
    durable_json(target, dict(document))
    return {'file': name, 'references': len(refs)}


def compare(reference, observations):
    """Descriptive match only: broad franchise ≠ independent series proof."""
    facts = reference.get('facts', {})
    if not isinstance(facts, dict):
        return {'status': 'invalid'}
    canonical = facts.get('series') or facts.get('title')
    if not isinstance(canonical, str) or not canonical.strip():
        return {'status': 'unmatched', 'reason': 'reference lacks canonical identity'}
    aliases = reference.get('aliases', [])
    if not isinstance(aliases, list):
        aliases = []
    names = {normalize(canonical)} | {normalize(a) for a in aliases if isinstance(a, str)}
    names.update(a for a, target in ALIASES['aliases'].items() if target == normalize(canonical))
    support, conflicts, broad = [], [], []
    for observation in observations if isinstance(observations, (list, tuple)) else []:
        fields = observation.get('fields') if isinstance(observation, dict) else None
        if not isinstance(fields, dict) or observation.get('error'):
            continue
        if fields.get('category') is not None and fields['category'] != facts.get('media_type'):
            conflicts.append({'model': observation.get('model'), 'field': 'category'})
            continue
        observed = fields.get('series') if facts.get('media_type') == 'tv' else fields.get('title')
        name = normalize(observed) if isinstance(observed, str) else ''
        if name in ALIASES['broad_identities'] and normalize(canonical) in ALIASES['broad_identities'][name]:
            broad.append(observation.get('model'))
        elif name in names and name == normalize(canonical):
            support.append(observation.get('model'))
        elif name in names:
            support.append(observation.get('model'))
        elif name:
            conflicts.append({'model': observation.get('model'), 'field': 'identity'})
        for key in ('season', 'disc'):
            if fields.get(key) is not None and facts.get(key) is not None and fields[key] != facts[key]:
                conflicts.append({'model': observation.get('model'), 'field': key})
    if conflicts:
        return {'status': 'conflict', 'conflicts': conflicts, 'support': support}
    if not support:
        return {'status': 'unmatched', 'broad_franchise_claims': broad}
    return {'status': 'compatible', 'support': support, 'broad_franchise_claims': broad,
             'canonical': canonical, 'reference_id': reference.get('id'),
             'confidence': 'descriptive only; provenance and exact source mapping unverified'}


def scoped_source(reference, source, scan):
    """Recognition Helper's label + complete source/duration signature gate.

    A season name or historical source ID is never sufficient to bind current
    MakeMKV titles. This reads only the retained, exact run-owned scan.
    """
    scope = reference.get('disc_observation', {})
    rows = reference.get('source_observations', [])
    if not isinstance(scope, dict) or not isinstance(rows, list) or not rows or not scan:
        return None
    from .scan import parse_info
    disc, titles, _ = parse_info(Path(scan).read_text())
    signature = [{'source_id': t.source_id, 'duration_seconds': t.duration}
                 for t in titles]
    if (not scope.get('label') or scope['label'] != disc.get(2) or
            scope.get('source_signature') != signature):
        return None
    facts = reference.get('facts', {})
    if facts.get('media_type') != 'tv':
        return None
    seen, assignments = set(), {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get('source_id')) is not int:
            return None
        sid, assignment = row['source_id'], row.get('assignment')
        if sid not in {t.source_id for t in titles} or sid in assignments or not isinstance(assignment, dict):
            return None
        number = assignment.get('number')
        if (assignment.get('kind') not in ('tv', 'episode') or type(number) is not int or
                number not in facts.get('episodes', []) or
                not isinstance(facts.get('series'), str) or type(facts.get('season')) is not int):
            return None
        identity = (number, assignment.get('version'))
        if identity in seen:
            return None
        seen.add(identity)
        assignments[sid] = {'source_id': sid, 'series': facts['series'],
                            'season': facts['season'], 'episode': number,
                            **({'version': assignment['version']} if assignment.get('version') else {})}
    by_episode = {}
    for value in assignments.values():
        by_episode.setdefault(value['episode'], []).append(value)
    if any(len(values) > 1 and (any(not v.get('version') for v in values) or
            len({v['version'] for v in values}) != len(values)) for values in by_episode.values()):
        return None
    return assignments.get(source)


def match_references(references, observations, category):
    """Require a unique trusted series/season/disc anchor, not franchise/order."""
    candidates, conflicts = [], []
    for reference in references if isinstance(references, list) else []:
        if not isinstance(reference, dict) or reference.get('trusted') is not True:
            continue
        facts = reference.get('facts', {})
        if (not isinstance(facts, dict) or facts.get('media_type') != category or
                type(facts.get('disc')) is not int or facts['disc'] < 1 or
                (category == 'tv' and (type(facts.get('season')) is not int or facts['season'] < 1))):
            continue
        comparison = compare(reference, observations)
        if comparison['status'] == 'conflict':
            conflicts.append({'id': reference.get('id'), 'conflicts': comparison.get('conflicts', [])})
            continue
        if comparison['status'] != 'compatible':
            continue
        anchored = any(isinstance(o, dict) and isinstance(o.get('fields'), dict) and
                       not o.get('error') and
                       o.get('model') in comparison.get('support', []) and
                       o['fields'].get('category') == category and
                       o['fields'].get('disc') == facts['disc'] and
                       (category != 'tv' or o['fields'].get('season') == facts['season'])
                       for o in (observations if isinstance(observations, (list, tuple)) else []))
        if anchored:
            candidates.append(reference)
    if len(candidates) == 1:
        ref = candidates[0]
        return {'status': 'matched', 'reference': ref, 'id': ref.get('id'),
                'comparison': compare(ref, observations), 'conflicts': conflicts,
                'source_mapping': 'explicit only; not inferred from episode order'}
    return {'status': 'ambiguous' if candidates else 'unmatched',
            'candidates': [r.get('id') for r in candidates], 'conflicts': conflicts}
