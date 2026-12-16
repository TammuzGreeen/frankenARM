"""Field-level, provenance-preserving identity decisions; no numeric vote wins."""
import re
import unicodedata

from .vision import compatible
from .masterlists import match_references

IDENTITY = {
    'tv': ('series', 'season'),
    'movie': ('title',),
    'music': ('album', 'artist'),
    'audiobook': ('book', 'author'),
}
DECISIVE = {'category', 'title', 'series', 'season', 'disc', 'episodes',
            'episode_names', 'edition', 'album', 'artist', 'book', 'author'}


NUMBER_WORDS = {1: ('one', 'first', 'eins', 'i'), 2: ('two', 'second', 'zwei', 'ii'),
                3: ('three', 'third', 'drei', 'iii'), 4: ('four', 'fourth', 'vier', 'iv'),
                5: ('five', 'fifth', 'funf', 'fuenf', 'v'), 6: ('six', 'sixth', 'sechs', 'vi'),
                7: ('seven', 'seventh', 'sieben', 'vii'), 8: ('eight', 'eighth', 'acht', 'viii'),
                9: ('nine', 'ninth', 'neun', 'ix'), 10: ('ten', 'tenth', 'zehn', 'x')}
NUMBER_LABELS = {
    'season': r'season|staffel|saison|temporada|series',
    'disc': r'disc|disk|dvd|bd|blu ray|bluray|cd|volume|vol',
    'part': r'part|teil|disc|disk|cd',
}
TEXT_FIELDS = ('title', 'series', 'album', 'artist', 'author', 'book', 'edition')
TITLE_FIELDS = ('title', 'series', 'album', 'book')


def same_identity(field, a, b):
    """Series prefixes are different identities, not corroborating readings."""
    if field in TEXT_FIELDS and isinstance(a, str) and isinstance(b, str):
        return _text_key(a) == _text_key(b)
    return compatible(field, a, b)


def _text_key(text):
    text = ''.join(c for c in unicodedata.normalize('NFKD', str(text)).casefold()
                   if not unicodedata.combining(c))
    return ' ' + ' '.join(re.sub(r'[\W_]+', ' ', text).split()) + ' '


def grounded(field, value, text):
    """True only when independently transcribed text literally supports the value.

    ``text`` must come from a source other than the model that produced ``value``
    (GLM-OCR, embedded disc metadata). Model self-reports never ground a field.
    """
    if not text or value in (None, '', []):
        return False
    haystack = _text_key(text)
    if field in TEXT_FIELDS and isinstance(value, str):
        needle = _text_key(value).strip()
        if field in TITLE_FIELDS:
            # Match an entire printed line, not a franchise prefix or a sequel's
            # base title. Only explicit disc/season metadata may trail the title.
            for line in str(text).splitlines():
                segment = _text_key(line).strip()
                segment = re.split(
                    r'\s+(?:(?:season|staffel|disc|disk|dvd|bd|cd)\s+\d|s\d+\s*d\d+)',
                    segment, maxsplit=1)[0].strip()
                if len(needle) >= 2 and needle == segment:
                    return True
            return False
        return len(needle) >= 2 and ' ' + needle + ' ' in haystack
    if field in NUMBER_LABELS and type(value) is int:
        words = '|'.join((str(value),) + NUMBER_WORDS.get(value, ()))
        labelled = rf' (?:{NUMBER_LABELS[field]}) 0*(?:{words}) '
        compact = {'season': rf' s0*{value}(?: |d\d| ?e\d)', 'disc': rf' s\d+ ?d0*{value} ',
                   'part': rf' (?:pt|p)0*{value} '}[field]
        return bool(re.search(labelled, haystack) or re.search(compact, haystack))
    return False


def normalize(field, value):
    if isinstance(value, str):
        return re.sub(r'\s+', ' ', ''.join(c for c in
            unicodedata.normalize('NFKD', value).casefold() if not
            unicodedata.combining(c)).replace(':', ' ').replace('-', ' ')).strip()
    if isinstance(value, list):
        return tuple(sorted(value))
    return value


PRIMARY_ENGINES = ('primary', 'engine_1')
FORMAT_CATEGORIES = {'cd': ('music', 'audiobook'), 'dvd': ('movie', 'tv'),
                     'bluray': ('movie', 'tv'), 'bd': ('movie', 'tv'), 'blu-ray': ('movie', 'tv'),
                     'uhd': ('movie', 'tv')}
# Tier 3 = operator; 2 = independently supported (OCR-grounded primary reading,
# disc metadata, exact-disc masterlist, strong Engram, anchored blind fallback); 1 = an
# uncorroborated reading or suggestion. Model self-confidence is never a tier.
TIER_NAMES = {1: 'uncertain suggestion', 2: 'supported', 3: 'authoritative'}
_TV_LABEL = re.compile(r'^(?P<series>.+?)[\s:,\-–]*(?:season|staffel|series)\s*(?P<season>\d{1,2})'
                       r'[\s:,\-–]*(?:disc|disk|dvd|bd)\s*(?P<disc>\d{1,2})\b', re.I)
_TV_VOLUME = re.compile(r'^(?P<series>[A-Z0-9_ ]+?)[_ ]S(?P<season>\d{1,2})[_ ]?D(?P<disc>\d{1,2})$', re.I)


def drive_claims(metadata):
    """Identity printed into the disc's own metadata (MakeMKV CINFO name/volume)."""
    if not isinstance(metadata, dict):
        return {}, ''
    texts = [str(metadata[k]) for k in ('2', '30', '32') if isinstance(metadata.get(k), str)]
    claims = {}
    for text in texts:
        match = _TV_LABEL.match(text.strip()) or _TV_VOLUME.match(text.strip())
        if match:
            series = match['series'].replace('_', ' ').strip(' :-')
            found = {'season': int(match['season']), 'disc': int(match['disc'])}
            if series:
                found['series'] = series
            for key, value in found.items():
                claims.setdefault(key, value)
    return claims, '\n'.join(texts)


def _primary(observations):
    for observation in observations:
        if isinstance(observation, dict) and observation.get('engine', 'engine_1') in PRIMARY_ENGINES:
            return observation
    first = observations[0] if observations and isinstance(observations[0], dict) else None
    return first if first and first.get('engine') is None else None


def _ocr_text(observation):
    return '\n'.join(str(r.get('raw_text', '')) for r in (observation or {}).get('ocr') or []
                     if isinstance(r, dict))


def _claims(by_field, value):
    return [r for r in by_field if r['value'] == value]


def reconcile(observations, *, category, disc_format, masterlists=(), engram=None,
              adjudication=None, source_id=None, drive_metadata=None, engram_threshold=0.85,
              scope=None):
    """Deterministic, field-level identity decision for ONE primary engine (AILA-396).

    HIGH needs every mandatory field at tier >= 2 (independently supported) with
    no unresolved decisive contradiction. Agreement of two models is not required,
    and a complete but unsupported model answer is not HIGH.
    """
    rows = []
    def add(field, value, engine, source, kind, tier, raw=None):
        if value in (None, '', []) or field in ('ambiguous', 'visible_text', 'uncertainties', 'source_id'):
            return
        rows.append({'field': field, 'value': value, 'normalized': normalize(field, value),
                     'engine': engine, 'source': source, 'kind': kind, 'tier': tier,
                     'strength': TIER_NAMES[tier], 'raw': raw})
    primary = _primary(observations)
    operational = bool(primary and not primary.get('error') and isinstance(primary.get('fields'), dict))
    metadata, metadata_text = drive_claims(drive_metadata)
    ground_text = '\n'.join(t for t in (_ocr_text(primary), metadata_text) if t)
    stage_conflicts = []
    if operational:
        for field, value in primary['fields'].items():
            tier = 2 if grounded(field, value, ground_text) else 1
            add(field, value, 'primary', primary.get('model'), 'directly_observed', tier, primary.get('raw'))
        workflow = primary.get('workflow_e') or {}
        for item in workflow.get('contradicted') or []:
            if item.get('decisive'):
                stage_conflicts.append(item['field'])
                add(item['field'], item['stage_b'], 'primary_stage_b', primary.get('model'),
                    'ocr_enrichment', 2 if grounded(item['field'], item['stage_b'], ground_text) else 1)
    historical = [o for o in observations if isinstance(o, dict) and o is not primary]
    if category in ('tv',):
        for field, value in metadata.items():
            add(field, value, 'drive_metadata', 'optical drive', 'disc_metadata', 2, drive_metadata)
    matching_report = match_references(masterlists, [primary] if primary else [], category)
    matching = ([matching_report['reference']] if matching_report['status'] == 'matched' else [])
    if len(matching) == 1:
        ref = matching[0]
        for field, value in ref['facts'].items():
            if field == 'media_type':
                continue
            add(field, value, 'masterlist', ref.get('id'), 'externally_matched',
                2 if ref.get('exact_disc') is True else 1, ref)
    engram_summary = None
    if category in ('tv', 'movie') and source_id is not None and (engram or scope):
        from .engram_evidence import evaluate
        engram_summary = evaluate(scope or {}, source_id, engram_threshold, engram, category=category)
        for field, item in engram_summary['identity'].items():
            add(field, item['value'], 'engram', 'engram', 'content_match', item['tier'],
                engram_summary.get('match'))
    if adjudication and adjudication.get('status') in ('resolved', 'blind_only'):
        blind = (adjudication.get('blind') or {}).get('fields') or {}
        final = adjudication.get('fields') or {}
        def anchored(field, value):
            return grounded(field, value, ground_text) or (
                operational and field in primary['fields'] and
                same_identity(field, primary['fields'][field], value))
        for field in set(blind) | set(final):
            if field in final and field in blind:
                same = same_identity(field, blind[field], final[field])
                add(field, final[field], 'fallback', adjudication.get('model'),
                     'fallback_blind_confirmed' if same else 'fallback_reconciled',
                     2 if same and anchored(field, final[field]) else 1)
            elif field in blind and adjudication['status'] == 'blind_only':
                add(field, blind[field], 'fallback', adjudication.get('model'), 'fallback_blind',
                    2 if anchored(field, blind[field]) else 1)
            elif field in final:
                add(field, final[field], 'fallback', adjudication.get('model'), 'fallback_reconciled', 1)
    fields, conflicts, support, overruled = {}, {}, {}, {}
    def agree(field, a, b):
        if field in ('episodes', 'episode_names'):
            return a == b or (field == 'episodes' and compatible(field, a, b))
        return same_identity(field, a, b)
    for field in sorted({r['field'] for r in rows}):
        claims = [r for r in rows if r['field'] == field]
        top = max(r['tier'] for r in claims)
        leaders = [r for r in claims if r['tier'] == top]
        if any(not agree(field, leaders[0]['value'], r['value']) for r in leaders[1:]):
            conflicts[field] = leaders
            continue
        value = max(leaders, key=lambda r: len(str(r['value'])))['value']
        losers = [r for r in claims if not agree(field, value, r['value'])]
        if losers and top < 2:
            conflicts[field] = claims  # Two suggestions disagree: nothing settles it.
            continue
        if losers:
            overruled[field] = losers
        fields[field] = value
        backers = [r for r in claims if agree(field, value, r['value'])]
        support[field] = {'tier': top, 'strength': TIER_NAMES[top],
                          'sources': sorted({r['engine'] for r in backers})}
    if disc_format:
        fields['disc_format'] = disc_format
    decisive_conflicts = {k: v for k, v in conflicts.items() if k in DECISIVE}
    category_claim = fields.get('category')
    allowed = FORMAT_CATEGORIES.get(str(disc_format or '').lower())
    if category_claim is not None and category_claim != category:
        decisive_conflicts['category'] = [r for r in rows if r['field'] == 'category']
    if allowed and category not in allowed:
        decisive_conflicts['category'] = [{'field': 'category', 'value': category,
            'engine': 'collection rule', 'kind': f'{disc_format} cannot hold {category}'}]
    if category == 'movie' and any(f in fields and support[f]['tier'] >= 2 for f in ('season', 'episodes')):
        decisive_conflicts['category'] = [r for r in rows if r['field'] in ('season', 'episodes')]
    if 'category' not in fields:
        fields['category'] = category
    required = list(IDENTITY.get(category, ()))
    if not operational or category_claim != category:
        required.append('media_category')
    if category == 'tv' and not (fields.get('disc') or fields.get('episodes')):
        required.append('disc or episodes')
    if category == 'audiobook' and fields.get('disc_total', 1) not in (None, 1) and not fields.get('disc'):
        required.append('disc')
    if category == 'movie' and not disc_format:
        required.append('disc_format')
    missing = [key for key in required if key in ('disc or episodes', 'media_category') or
               (key != 'disc or episodes' and fields.get(key) in (None, '', []))]
    if category in ('music', 'audiobook') and disc_format != 'cd':
        missing.append('physical CD format')
    needs = [k for k in IDENTITY.get(category, ()) if k not in missing]
    if category == 'tv' and 'disc or episodes' not in missing:
        needs.append('disc' if support.get('disc', {}).get('tier', 0) >= 2 or not fields.get('episodes')
                     else 'episodes')
    unsupported = [k for k in needs if k not in decisive_conflicts and support.get(k, {}).get('tier', 0) < 2]
    reasons = []
    if not operational:
        reasons.append('primary recognition failed or malformed')
    if primary and (primary.get('fields') or {}).get('ambiguous') is True:
        reasons.append('primary recognition marked the identity ambiguous')
    if unsupported:
        reasons.append('not independently supported: ' + ', '.join(unsupported))
    confidence = ('LOW' if decisive_conflicts else
                  'HIGH' if not missing and not reasons else 'MEDIUM')
    return {'confidence': confidence, 'fields': fields, 'observations': rows,
            'conflicts': {key: value for key, value in conflicts.items()},
            'unresolved': list(decisive_conflicts), 'missing': missing,
            'unsupported': unsupported, 'support': support, 'overruled': overruled,
            'insufficient': reasons, 'stage_conflicts': stage_conflicts,
            'engram': engram_summary, 'policy': 'one-engine-evidence-v1',
            'historical_observations': [{'engine': o.get('engine'), 'model': o.get('model'),
                                         'fields': o.get('fields'), 'error': o.get('error')}
                                        for o in historical],
            'masterlist': 'unique' if matching else
                          'unavailable' if not masterlists else matching_report['status']}
