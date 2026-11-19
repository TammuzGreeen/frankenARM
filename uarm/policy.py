"""Fixed, testable publication policy. Never treats diagnostics as votes."""
import hashlib
import json
from pathlib import Path

from .publication import video_assignments
from .workflow import release

LABELS = ('DIRECT_PUBLISH_VISION', 'DIRECT_PUBLISH_MASTERLIST',
          'DETENTION_ENGRAM_PUBLISH', 'REMAIN_DETAINED')


def claim(observation):
    if (not isinstance(observation, dict) or observation.get('error') or
            not isinstance(observation.get('fields'), dict)):
        return None
    return observation['fields']


def identity(category, fields):
    if not isinstance(fields, dict) or fields.get('category') != category:
        return None
    if category == 'movie':
        title = fields.get('title')
        return (category, title.strip().casefold(), fields.get('edition')) if isinstance(title, str) and title.strip() else None
    if category == 'tv':
        series, season = fields.get('series'), fields.get('season')
        if isinstance(series, str) and series.strip() and type(season) is int and season > 0:
            return category, series.strip().casefold(), season, fields.get('edition')
    return None


def disagreement(category, observations):
    identities = [identity(category, claim(o)) for o in observations]
    return bool(len(identities) == 2 and all(identities) and identities[0] != identities[1])


def _digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def masterlist_facts(reference, *, category, source, scan, snapshot, trusted_match=False):
    """Require independently sourced, exact scan/photo scope and explicit mapping."""
    if not isinstance(reference, dict):
        return None
    if trusted_match and reference.get('trusted') is True:
        anchor = reference.get('facts', {})
        if (not isinstance(anchor, dict) or anchor.get('media_type') != category or
                type(anchor.get('disc')) is not int or
                (category == 'tv' and (type(anchor.get('season')) is not int or
                                       not isinstance(anchor.get('series'), str))) or
                (category == 'movie' and not isinstance(anchor.get('title'), str))):
            return None
    elif ((isinstance(reference.get('file'), str) and reference['file'].startswith('import-')) or
          (not reference.get('source_observations') and (
           reference.get('provenance') not in ('operator-confirmed', 'independent-catalog') or
           not scan or not snapshot or reference.get('scan_sha256') != _digest(scan) or
           reference.get('snapshot_sha256') != _digest(snapshot)))):
        return None
    from .masterlists import scoped_source
    if reference.get('source_observations') and not snapshot:
        return None
    if reference.get('source_observations') and not (trusted_match and reference.get('trusted') is True):
        # A copied label and duration table are not independent proof of a
        # source identity. Untrusted lists remain descriptive review material.
        return None
    scoped = scoped_source(reference, source, scan) if reference.get('source_observations') else None
    if reference.get('source_observations') and scoped is None:
        return None
    mappings = reference.get('sources')
    if not isinstance(mappings, dict) and not scoped:
        return None
    facts = scoped or mappings.get(str(source))
    if not isinstance(facts, dict) or facts.get('source_id') != source:
        return None
    if trusted_match and reference.get('trusted') is True:
        anchor = reference['facts']
        facts = {**({'series': anchor['series'], 'season': anchor['season']}
                    if category == 'tv' else {'title': anchor['title']}), **facts}
        if anchor.get('edition') is not None:
            facts.setdefault('edition', anchor['edition'])
            facts.setdefault('version', anchor['edition'])
        if identity(category, {**facts, 'category': category}) != identity(category, {
                **anchor, 'category': category}):
            return None
    elif not scoped and reference.get('category') != category:
        return None
    if category == 'tv':
        if scoped:
            return facts  # The full-source uniqueness/version check was scoped above.
        if any(not isinstance(f, dict) or type(f.get('source_id')) is not int or
               str(f['source_id']) != str(key) for key, f in mappings.items()):
            return None
        episodes = [(f.get('series', anchor['series']) if trusted_match and reference.get('trusted') is True else f.get('series'),
                     f.get('season', anchor['season']) if trusted_match and reference.get('trusted') is True else f.get('season'),
                     f.get('episode'))
                    for f in mappings.values() if isinstance(f, dict)]
        if (len(episodes) != len(mappings) or
                any(not isinstance(series, str) or type(season) is not int or
                    type(ep) is not int or ep < 1 for series, season, ep in episodes) or
                len(set(episodes)) != len(episodes)):
            return None
    return facts


def resolve_engram(category, source, observations, result):
    """Require a completed independent supported match to ONE conflicting claim."""
    if not isinstance(result, dict) or result.get('status') != 'complete':
        return None
    evidence = result.get('sources', {}).get(str(source), {})
    facts, support = evidence.get('facts'), evidence.get('support', {})
    if (not isinstance(facts, dict) or facts.get('source_id') != source or
            not evidence.get('source_mapping_verified') or
            not isinstance(support, dict) or not support.get('independent') or
            support.get('kind') not in ('subtitle-match', 'audio-fingerprint') or
            not isinstance(support.get('confidence'), (int, float)) or
            support['confidence'] < .9):
        return None
    resolved = identity(category, {**facts, 'category': category})
    votes = [identity(category, claim(o)) for o in observations]
    if not resolved or votes.count(resolved) != 1:
        return None
    return facts


def evaluate(store, cycle, source, observations, *, masterlist=None, engram=None,
             snapshot=None, publish_root=None, explicit_assignments=None):
    """Dry-run the same release gates for every candidate; no filesystem writes."""
    row = store.cycle(cycle)
    if row is None:
        raise ValueError('unknown cycle')
    category = row['category']
    scope = json.loads(row['evidence'])
    photo_bound = scope.get('photo_disc_confirmed') is True or (
        scope.get('photo_scan_associated') is True and
        scope.get('execution_mode') in ('benchmark', 'production'))
    originals = observations if isinstance(observations, list) else []
    a, b = (originals + [None, None])[:2]
    conflict = disagreement(category, (a, b))
    report = {'cycle': cycle, 'source_id': source, 'vision_model_1': a,
              'vision_model_2': b, 'masterlist': masterlist, 'engram': engram,
              'disagreements': {'vision': conflict, 'engram': None},
              'classification': LABELS[3], 'rule': 'RULE_4', 'blockers': [],
              'engram_use': 'not_used', 'technical': store.source(cycle, source)}
    if report['technical'] is None:
        report['blockers'].append('source not registered')
        return report
    if engram is not None:
        eng = engram.get('sources', {}).get(str(source), {}) if isinstance(engram, dict) else {}
        eng_id = identity(category, {**eng.get('facts', {}), 'category': category})
        votes = [identity(category, claim(o)) for o in (a, b)]
        report['disagreements']['engram'] = (
            'supports_model_1' if eng_id and eng_id == votes[0] else
            'supports_model_2' if eng_id and eng_id == votes[1] else
            'disagrees' if eng_id and any(votes) else 'adds_information' if eng_id else 'no_resolved_identity')
    if category not in ('movie', 'tv'):
        audio = scope.get('audio_metadata', {})
        facts = audio.get('facts', {}) if isinstance(audio, dict) else {}
        conflicts = audio.get('conflicts', {}) if isinstance(audio, dict) else {}
        required = ('artist', 'album') if category == 'music' else ('book', 'author', 'disc')
        votes = [claim(o) for o in (a, b)]
        agreement = (len(originals) == 2 and all(isinstance(v, dict) and
            v.get('category') == category and
            all(v.get(field) == facts.get(field) and v.get(field) not in (None, '')
                for field in required) for v in votes))
        if (not photo_bound or not agreement or conflicts or
                facts.get('category') != category or
                source not in audio.get('physical_track_numbers', []) or
                not scope.get('scan_reference')):
            report['blockers'].append('audio identity, physical TOC or independent model agreement unresolved')
            return report
        release_facts = {field: facts[field] for field in required}
        release_facts.update(source_id=source, track=source,
                             track_total=len(audio['physical_track_numbers']))
        if category == 'audiobook':
            if type(facts.get('disc')) is not int or facts['disc'] < 1:
                report['blockers'].append('audiobook disc/part number unresolved')
                return report
            release_facts['part'] = facts['disc']
        else:
            titles = facts.get('track_titles', {})
            if isinstance(titles, dict) and isinstance(titles.get(str(source)), str):
                release_facts['track_title'] = titles[str(source)]
        try:
            if not publish_root:
                raise ValueError('publication destination not configured')
            target = release(store, cycle, source, publish_root, category, release_facts, dry_run=True)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            report['blockers'].append(f'{type(exc).__name__}: {exc}')
            return report
        report.update(classification=LABELS[0], rule='RULE_1', blockers=[],
                      target=str(target), facts=release_facts)
        return report
    selected = scope.get('source_plan', {}).get('selected', [])
    candidates = []
    from .masterlists import compare, match_references
    references = masterlist if isinstance(masterlist, list) else [masterlist]
    trusted_match = match_references(references, originals, category)
    report['trusted_masterlist'] = {k: v for k, v in trusted_match.items() if k != 'reference'}
    if snapshot and scope.get('scan_reference') and photo_bound:
        vision = video_assignments(category, selected, originals,
                                   explicit=explicit_assignments)
        if source in vision:
            candidates.append((LABELS[0], 'RULE_1', vision[source]))
    else:
        report['blockers'].append('photo-to-scan association missing')
    if any(claim(o) for o in (a, b)) and photo_bound:
        fitting = []
        for reference in references:
            if not isinstance(reference, dict):
                continue
            trusted = (trusted_match.get('status') == 'matched' and
                       trusted_match.get('reference') is reference)
            try:
                facts = masterlist_facts(reference, category=category, source=source,
                    scan=scope.get('scan_reference') and Path(scope['scan_reference']) / 'scan.txt',
                    snapshot=snapshot, trusted_match=trusted)
            except (OSError, ValueError):
                facts = None
            ref_facts = reference.get('facts') or (dict(facts, media_type=category) if facts else {})
            comparison = compare({**reference, 'facts': ref_facts}, (a, b))
            if (facts and comparison.get('status') == 'compatible' and
                    (reference.get('trusted') is not True or trusted) and
                    identity(category, {**facts, 'category': category}) ==
                    identity(category, {**ref_facts, 'category': category})):
                fitting.append((reference, facts))
        if len(fitting) == 1:
            report['masterlist_match'] = fitting[0][0]
            candidates.append((LABELS[1], 'RULE_2', fitting[0][1]))
        elif references != [None]:
            report['blockers'].append('masterlist scope, mapping, identity or uniqueness not corroborated')
    if conflict or (not candidates and engram is not None):
        report['engram_use'] = 'production_fallback'
        facts = (resolve_engram(category, source, (a, b), engram)
                  if photo_bound else None)
        if facts:
            candidates.append((LABELS[2], 'RULE_3', facts))
        else:
            report['blockers'].append('Engram did not independently resolve conflicting claims and source mapping')
    if not candidates:
        report['blockers'].append('no qualified publication identity and source mapping')
    for label, rule, facts in candidates:
        if not publish_root:
            report['blockers'].append('publication destination not configured')
            break
        try:
            target = release(store, cycle, source, publish_root, category, facts, dry_run=True)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            report['blockers'].append(f'{type(exc).__name__}: {exc}')
            continue
        report.update(classification=label, rule=rule, blockers=[],
                      target=str(target), facts=facts)
        break
    return report
