"""Non-authoritative disc-label search. Never an evidence vote or source mapping."""
import re
import unicodedata

from .masterlists import ALIASES, normalize

KEY = 'video_catalogue_search'
FIELDS = ('identity', 'season', 'disc', 'content_hint')


def text(value):
    """Bound untrusted display text; originals remain in the observation archive."""
    return ''.join(c for c in value[:200] if not unicodedata.category(c).startswith('C')) \
        if isinstance(value, str) else ''


def identity(value):
    name = normalize(value)
    return ALIASES['aliases'].get(name, name)


def compatible(left, right):
    left, right = identity(left), identity(right)
    return (left == right or right in ALIASES['broad_identities'].get(left, []) or
            left in ALIASES['broad_identities'].get(right, []))


def parse(value, known):
    if not isinstance(value, str) or not value or len(value) > 200 or text(value) != value:
        return {}, 'absent, oversized or control-bearing label'
    # Full-string grammar: no paths, markup, ambiguous ranges or executable syntax.
    if not re.fullmatch(r"[\w :'\-]+", value) or not re.search(r'[A-Za-z]', value):
        return {}, 'unsupported label syntax'
    patterns = (
        r"(.+?) +Season +([1-9]\d?) *:?[ ]*Disc +([1-9]\d?)",
        r"(.+?)_S([1-9]\d?)D([1-9]\d?)",
        r"(.+?) +Season +([1-9]\d?)",
        r"(.+?) +Disc +([1-9]\d?)",
    )
    for index, pattern in enumerate(patterns):
        match = re.fullmatch(pattern, value, re.I)
        if not match:
            continue
        name = match[1].replace('_', ' ').strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z :'\-]*", name):
            return {}, 'unsupported identity syntax'
        fields = {'identity': name}
        fields['disc' if index == 3 else 'season'] = int(match[2])
        if index < 2:
            fields['disc'] = int(match[3])
        if index in (0, 2):
            fields['content_hint'] = 'episodic'
            return fields, 'explicit Season token supports episodic content, not verified category; edition unknown'
        return fields, 'unverified label interpretation; edition and media type unknown'
    if identity(value) in known:
        return {'identity': value}, 'identity text only; numbering and edition unknown'
    return {}, 'generic, opaque or ambiguous label; no usable fields'


def report(archive, references=(), observations=(), correction=None):
    """Pure review/reconciliation side channel; never returns confirmed facts."""
    refs = [ref for ref in list(references)[:10000] if isinstance(ref, dict) and
            isinstance(ref.get('facts'), dict)]
    known = set(ALIASES['broad_identities'])
    for ref in refs:
        facts = ref.get('facts', {})
        aliases = ref.get('aliases')
        known.update(identity(v) for v in [facts.get('series'), facts.get('title'),
                                          *(aliases if isinstance(aliases, list) else [])]
                     if isinstance(v, str))
    scan = archive.get('scan', {})
    attributes = scan.get('disc_attributes') or {}
    labels = []
    for code in (2, 32):
        value = attributes.get(str(code), attributes.get(code))
        fields, reason = parse(value, known)
        labels.append({'attribute_code': code, 'text': text(value), 'fields': fields,
                       'uncertainty': reason})
    parsed, disagreements = {}, []
    for field in FIELDS:
        values = [label['fields'][field] for label in labels if field in label['fields']]
        if values and any(not compatible(values[0], v) if field == 'identity' else
                          values[0] != v for v in values[1:]):
            disagreements.append({'field': field, 'sources': ['CINFO:2', 'CINFO:32'],
                                  'reason': 'conflicting aliases from one disc'})
        elif values:
            parsed[field] = values[0]
    if disagreements:
        parsed = {}  # Do not silently choose an alias or cherry-pick its numbering.
    independent = []
    for index, row in enumerate(observations if isinstance(observations, list) else []):
        if not isinstance(row, dict) or row.get('error'):
            continue
        fields = row.get('fields')
        if isinstance(fields, dict):
            independent.append((text(row.get('engine')) or f'observation_{index}', fields))
    if isinstance(correction, dict) and isinstance(correction.get('facts'), dict):
        independent.append(('operator', {**correction['facts'],
                                         'category': correction.get('category')}))
    # An explicit label numbering (Season N: Disc M, or S<N>D<M>) is printed by the
    # disc itself, so it outranks a vision engine's season/disc reading, which is
    # the known weak point (a swapped 'season 4, disc 1' for a 'Season 1: Disc 4').
    explicit = bool(parsed) and 'season' in parsed and 'disc' in parsed and any(
        'season' in label['fields'] and 'disc' in label['fields'] for label in labels)
    precedence = []
    def settle(field, row):
        if explicit and field in ('season', 'disc'):
            precedence.append({**row, 'field': field, 'label_value': parsed[field],
                               'reason': 'explicit label numbering outranks the vision reading'})
            return True
        return False
    for index, (source, fields) in enumerate(independent):
        for other_source, other in independent[index + 1:]:
            for field in ('series', 'title', 'season', 'disc', 'category'):
                if fields.get(field) is not None and other.get(field) is not None and (
                        not compatible(fields[field], other[field]) if field in ('series', 'title')
                        else fields[field] != other[field]):
                    if settle(field, {'sources': [source, other_source]}):
                        continue
                    disagreements.append({'field': field, 'sources': [source, other_source],
                                          'reason': 'independent observations disagree'})
    for source, fields in independent:
        for field in FIELDS:
            observed = (fields.get('series') or fields.get('title') if field == 'identity' else
                        ('episodic' if fields.get('category') == 'tv' else fields.get('category'))
                        if field == 'content_hint' else fields.get(field))
            if field in parsed and observed is not None and (
                    not compatible(parsed[field], observed) if field == 'identity' else
                    parsed[field] != observed):
                row = {'source': source,
                       'observed': text(observed) if isinstance(observed, str) else observed}
                if settle(field, row):
                    continue
                disagreements.append({'field': field, **row,
                                      'reason': 'label disagrees with independent observation'})
    candidates, steps = refs, []
    for field, value in parsed.items():
        candidates = [ref for ref in candidates if (
            compatible(value, ref.get('facts', {}).get('series') or ref.get('facts', {}).get('title', ''))
            if field == 'identity' else ref.get('facts', {}).get('media_type') in (None, 'tv')
            if field == 'content_hint' else ref.get('facts', {}).get(field) in (None, value))]
        steps.append({'field': field, 'value': value, 'remaining': len(candidates)})
    leads, independent_steps = candidates, []
    for source, fields in independent:
        for field in ('series', 'title', 'season', 'disc', 'category'):
            if fields.get(field) is None:
                continue
            if explicit and field in ('season', 'disc'):
                continue  # The label already scoped these; the vision value lost.
            def matches(ref):
                facts = ref.get('facts', {})
                actual = facts.get('media_type' if field == 'category' else field)
                return actual is None or (compatible(fields[field], actual)
                                          if field in ('series', 'title') else fields[field] == actual)
            candidates = [ref for ref in candidates if matches(ref)]
            independent_steps.append({'source': source, 'field': field,
                                      'value': text(fields[field]) if isinstance(fields[field], str)
                                      else fields[field], 'remaining': len(candidates)})
    status = ('conflict' if disagreements else 'no_gain' if not parsed else
              'missing_reference' if not candidates else 'search_leads')
    def naming(row):
        from .catalogue_names import preview
        try:
            return preview(row)
        except ValueError:
            return []  # Invalid descriptive names cannot disrupt a real cycle.
    def show(rows):
        return [{'id': text(row.get('id')), 'file': text(row.get('file')),
                 'naming_preview': naming(row),
                 'canonical_name': text(row.get('descriptive_disc', {}).get('canonical_name')),
                 'edition': text(row.get('facts', {}).get('edition')),
                 'identity': text(row.get('facts', {}).get('series') or
                                  row.get('facts', {}).get('title'))} for row in rows[:100]]
    support = []
    for ref in candidates[:100] if parsed and not disagreements else []:
        origin = ref.get('reference_origin')
        origin = origin if isinstance(origin, dict) else {}
        origin_fields = origin.get('fields')
        origin_fields = origin_fields if isinstance(origin_fields, list) else []
        external = (origin.get('kind') == 'external-catalogue' and
                    origin.get('independence') == 'external-to-uarm' and
                    not origin.get('scan_reference') and not origin.get('derived_from_scan') and
                    not ref.get('disc_observation') and not ref.get('source_observations'))
        facts = ref['facts']
        for source, fields in independent:
            # A broad franchise claim, generated name or current-scan copy cannot
            # provide independent series corroboration, even for one search hit.
            if not fields.get('series') or identity(fields['series']) != identity(facts.get('series', '')):
                continue
            matches = []
            if external:
                for field in ('series', 'season', 'disc', 'category', 'edition'):
                    key = 'media_type' if field == 'category' else field
                    if (key in origin_fields and fields.get(field) is not None and
                            facts.get(key) is not None and
                            (identity(fields[field]) == identity(facts[key])
                             if field == 'series' else fields[field] == facts[key])):
                        matches.append({'field': field, 'value': fields[field] if field in ('season', 'disc')
                                        else text(fields[field])})
            support.append({'reference_id': text(ref.get('id')), 'observation_source': source,
                            'source_url': text(origin.get('url')),
                            'fields': matches,
                            'reason': ('External catalogue agrees with independently observed fields; '
                                       'edition is not established unless independently matched.'
                                       if matches else 'No independent external field provenance; '
                                       'generated names and same-scan copies are not corroboration.'),
                            'additional_observation_count': 0, 'decision_effect': 'None'})
    return {'schema': 1, 'cycle_id': archive.get('cycle_id'),
            'scan_reference': scan.get('reference'),
            'snapshot_reference': archive.get('recognition', {}).get('snapshot_reference'),
            'source_count': 1, 'authoritative': False, 'status': status,
            'labels': labels, 'parsed': parsed, 'disagreements': disagreements,
            'label_precedence': precedence[:20],
            'before_count': len(refs), 'label_count': len(leads), 'candidate_count': len(candidates),
            'display_limit': 100, 'reference_limit': 10000,
            'filters': steps, 'label_leads': show(leads) if parsed else [],
            'independent_filters': independent_steps,
            'candidates': show(candidates) if parsed else [],
            'review_support': support,
            'coverage': 'Incomplete local catalogue; uniqueness is not corroboration. '
                        'No matching reference is not evidence against identity.',
            'decision_effect': 'None: no confidence, identity, mapping, VFX or release authority.'}


def record(store, cycle, references=()):
    import json
    from .video_metadata import KEY as OBSERVATIONS
    scope = json.loads(store.cycle(cycle)['evidence'])
    archive = scope.get(OBSERVATIONS)
    if not isinstance(archive, dict):
        return
    if (archive.get('cycle_id') != cycle or
            archive.get('scan', {}).get('reference') != scope.get('scan_reference') or
            archive.get('recognition', {}).get('snapshot_reference') != scope.get('snapshot_reference')):
        store.record(cycle, KEY, {'schema': 1, 'cycle_id': cycle, 'status': 'unavailable',
                                 'authoritative': False, 'candidate_count': 0,
                                 'coverage': 'Observation archive scope mismatch; search not used.',
                                 'decision_effect': 'None.'})
        return
    store.record(cycle, KEY, report(archive, references, scope.get('recognition', []),
                                   scope.get('operator_findings')))


def recognized_season(report_row, observations=()):
    """A season printed on the disc, or read by a vision engine that sees TV."""
    parsed = report_row.get('parsed') if isinstance(report_row, dict) else None
    if isinstance(parsed, dict) and type(parsed.get('season')) is int and parsed['season'] > 0:
        return parsed['season'], 'disc label'
    for row in observations if isinstance(observations, list) else []:
        fields = row.get('fields') if isinstance(row, dict) else None
        if (isinstance(fields, dict) and fields.get('category') == 'tv' and
                type(fields.get('season')) is int and fields['season'] > 0):
            return fields['season'], str(row.get('engine') or 'vision engine')[:40]
    return None, None


def refine_category(store, cycle):
    """A recognised season means TV, even when the operator started the cycle as movie.

    Only movie -> tv, only while extraction runs, and never when the operator
    has already stated the category.
    """
    import json
    row = store.cycle(cycle)
    scope = json.loads(row['evidence'])
    if row['category'] != 'movie' or row['state'] != 'extracting' or scope.get('operator_findings'):
        return None
    season, basis = recognized_season(scope.get(KEY) or {}, scope.get('recognition', []))
    if season is None:
        return None
    store.technical_category(cycle, 'tv')
    store.record(cycle, 'category_refinement', {'from': 'movie', 'to': 'tv', 'season': season,
                                                'basis': basis, 'authoritative': False})
    return 'tv'
