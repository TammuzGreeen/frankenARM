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


def normalize(field, value):
    if isinstance(value, str):
        return re.sub(r'\s+', ' ', ''.join(c for c in
            unicodedata.normalize('NFKD', value).casefold() if not
            unicodedata.combining(c)).replace(':', ' ').replace('-', ' ')).strip()
    if isinstance(value, list):
        return tuple(sorted(value))
    return value


def reconcile(observations, *, category, disc_format, masterlists=(), engram=None,
              adjudication=None, source_id=None):
    """Return HIGH/MEDIUM/LOW and *all* conflicting claims, never fabricate gaps."""
    rows = []
    for index, observation in enumerate(observations[:2]):
        if not isinstance(observation, dict) or observation.get('error'):
            continue
        for field, value in observation.get('fields', {}).items():
            if value in (None, '', []) or field == 'ambiguous':
                continue
            rows.append({'field': field, 'value': value, 'normalized': normalize(field, value),
                'engine': observation.get('engine', f'engine_{index+1}'),
                'source': observation.get('model'), 'kind': 'directly_observed',
                'strength': 'primary', 'raw': observation.get('raw')})
    matching_report = match_references(masterlists, observations, category)
    matching = ([matching_report['reference']] if matching_report['status'] == 'matched' else [])
    if len(matching) == 1:
        ref = matching[0]
        for field, value in ref['facts'].items():
            if field == 'media_type' or value in (None, '', []):
                continue
            rows.append({'field': field, 'value': value, 'normalized': normalize(field, value),
                'engine': 'masterlist', 'source': ref.get('id'), 'kind': 'externally_matched',
                'strength': 'strong' if ref.get('exact_disc') is True else 'descriptive',
                'raw': ref})
    entry = (engram or {}).get('sources', {}).get(str(source_id), {})
    support = entry.get('support', {})
    if (engram or {}).get('status') == 'complete' and entry.get('source_mapping_verified'):
        for field, value in entry.get('facts', {}).items():
            if field == 'source_id' or value in (None, '', []):
                continue
            rows.append({'field': field, 'value': value, 'normalized': normalize(field, value),
                'engine': 'engram', 'source': 'engram', 'kind': 'externally_matched',
                'strength': ('strong' if support.get('independent') is True and
                             support.get('kind') in ('subtitle-match', 'audio-fingerprint') and
                             isinstance(support.get('confidence'), (float, int)) and
                             support['confidence'] >= .9 else 'weak'),
                'raw': entry})
    fields, conflicts = {}, {}
    for field in {r['field'] for r in rows}:
        claims = [r for r in rows if r['field'] == field]
        primary = [r for r in claims if r['engine'] in ('engine_1', 'engine_2')]
        strong = [r for r in claims if r['strength'] == 'strong']
        relevant = primary + strong
        if any((relevant[0]['value'] != item['value'] if field in ('episodes', 'episode_names')
                else not compatible(field, relevant[0]['value'], item['value']))
               for item in relevant[1:]) if relevant else False:
            conflicts[field] = relevant
        elif relevant:
            # A more specific compatible claim may add information; source is recorded.
            fields[field] = max(relevant, key=lambda r: len(str(r['value'])))['value']
        elif claims:
            fields[field] = claims[0]['value']
    if 'category' not in fields and not any(r['field'] == 'category' for r in rows):
        fields['category'] = category
    if disc_format:
        fields['disc_format'] = disc_format
    decisive_conflicts = {k:v for k,v in conflicts.items() if k in DECISIVE}
    required = list(IDENTITY.get(category, ()))
    if not any(r['field'] == 'category' and r['value'] == category and
               r['engine'] in ('engine_1','engine_2') for r in rows):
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
    if fields.get('category') != category:
        decisive_conflicts['category'] = [r for r in rows if r['field'] == 'category']
    primaries = [o for o in observations[:2] if isinstance(o, dict) and
                 isinstance(o.get('fields'), dict) and not o.get('error')]
    agreed = len(primaries) == 2 and primaries[0].get('model') != primaries[1].get('model') and all(
        o['fields'].get('category') == category for o in primaries) and all(
        any(r['engine'] == 'engine_1' for r in rows if r['field'] == key) and
        any(r['engine'] == 'engine_2' for r in rows if r['field'] == key)
        for key in IDENTITY.get(category, ())) and not decisive_conflicts
    confidence = 'LOW' if decisive_conflicts else 'HIGH' if agreed else 'MEDIUM'
    if adjudication and adjudication.get('status') == 'resolved':
        resolved = adjudication.get('fields', {})
        if resolved.get('category') == category and all(key in resolved for key in decisive_conflicts):
            fields.update(resolved)
            decisive_conflicts = {}
            missing = [key for key in missing if key not in resolved]
    return {'confidence': confidence, 'fields': fields, 'observations': rows,
            'conflicts': {key: value for key, value in conflicts.items()},
            'unresolved': list(decisive_conflicts), 'missing': missing,
            'masterlist': 'unique' if matching else
                          'unavailable' if not masterlists else matching_report['status']}
