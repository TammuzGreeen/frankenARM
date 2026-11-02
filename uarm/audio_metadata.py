"""Standalone CD TOC / optional MusicBrainz metadata, never ARM-derived.

Adapted from recognition_helper.audio_metadata: a catalogue candidate is
evidence only when disc ID, TOC order and individual durations corroborate.
"""
import base64
import hashlib
import json
import re
import unicodedata
import urllib.request


def musicbrainz_disc_id(toc):
    offsets = toc['offsets_frames']
    if len(offsets) != toc['track_count'] or not 1 <= len(offsets) <= 99:
        raise ValueError('unverified audio TOC')
    # MusicBrainz CD-ROM TOC digest: 1st, last, leadout, then 99 padded offsets.
    values = [1, len(offsets), toc['length_seconds'] * 75] + offsets + [0] * (99 - len(offsets))
    record = ''.join(f'{number:02X}' if i < 2 else f'{number:08X}'
                     for i, number in enumerate(values))
    digest = base64.b64encode(hashlib.sha1(record.encode('ascii')).digest()).decode('ascii')
    return digest.replace('+', '.').replace('/', '_').replace('=', '-')


def lookup(toc, *, opener=None):
    """Explicitly opted-in catalogue lookup; no photographs or files transmitted."""
    identifier = musicbrainz_disc_id(toc)
    url = 'https://musicbrainz.org/ws/2/discid/' + identifier + '?inc=recordings+artists&fmt=json'
    request = urllib.request.Request(url, headers={'User-Agent': 'UARM/1.0 (local optical identification)'})
    opener = opener or urllib.request.urlopen
    with opener(request, timeout=12) as response:
        data = response.read(512 * 1024 + 1)
    if len(data) > 512 * 1024:
        raise ValueError('oversized MusicBrainz response')
    return json.loads(data), identifier


def _norm(value):
    return ' '.join(''.join(c for c in unicodedata.normalize('NFKD', str(value)).casefold()
                            if not unicodedata.combining(c)).split())


def reconcile(toc, observations, catalogue=None, disc_id=None):
    """Preserve conflicts; no candidate supplies an unverified source mapping."""
    sources = {t['source_id']: t for t in toc['tracks']}
    if sorted(sources) != list(range(1, toc['track_count'] + 1)):
        raise ValueError('physical TOC track association unavailable')
    observations = [o.get('fields', {}) for o in observations if isinstance(o, dict)
                    and not o.get('error') and isinstance(o.get('fields'), dict)]
    facts, conflicts, provenance = {'tracks': sorted(sources)}, {}, {'tracks': 'physical CD TOC'}
    for field in ('category', 'artist', 'album', 'book', 'author', 'narrator', 'performer', 'disc'):
        values = [o[field] for o in observations if o.get(field) not in (None, '', [])]
        if values and len({_norm(v) for v in values}) == 1:
            facts[field] = values[0]
            provenance[field] = 'compatible local observations'
        elif values:
            conflicts[field] = values
    if facts.get('category') not in ('music', 'audiobook'):
        facts.pop('category', None)
    text = _norm(' '.join(str(o.get('visible_text') or '') for o in observations))
    if re.search(r'\b(horspiel|hoerspiel|audio drama|audio play|audiobook)\b', text):
        facts['category'] = 'audiobook'
        provenance['category'] = 'explicit spoken-word text'
    report = {'facts': facts, 'conflicts': conflicts, 'provenance': provenance,
              'catalogue': {'status': 'not_requested' if catalogue is None else 'unmatched'},
              'physical_track_numbers': sorted(sources)}
    if not isinstance(catalogue, dict) or disc_id is None:
        return report
    candidates = []
    for release in catalogue.get('releases', []):
        if not isinstance(release, dict):
            continue
        for medium in release.get('media', []):
            if not isinstance(medium, dict) or medium.get('format') != 'CD':
                continue
            if not any(isinstance(d, dict) and d.get('id') == disc_id for d in medium.get('discs', [])):
                continue
            tracks = medium.get('tracks', [])
            try:
                numbers = [int(t['number']) for t in tracks]
                if sorted(numbers) != sorted(sources) or len(set(numbers)) != len(numbers):
                    continue
                for t in tracks:
                    millis = t.get('length', t.get('recording', {}).get('length'))
                    if millis is None or abs(float(millis) / 1000 -
                            sources[int(t['number'])]['duration_frames'] / 75) > 2:
                        raise ValueError('duration mismatch')
            except (KeyError, ValueError, TypeError):
                continue
            candidates.append({'release_id': release.get('id'), 'album': release.get('title'),
                               'artist': release.get('artist-credit-phrase'),
                               'track_titles': {str(t['number']): t.get('recording', {}).get('title') or t.get('title')
                                                for t in tracks}})
    report['catalogue'] = {'status': 'corroborated' if candidates else 'unmatched',
                           'disc_id': disc_id, 'candidates': candidates}
    if candidates:
        for field in ('album', 'artist'):
            values = [c[field] for c in candidates]
            if all(isinstance(v, str) and v.strip() for v in values) and len({_norm(v) for v in values}) == 1:
                if field in conflicts or (facts.get(field) and _norm(facts[field]) != _norm(values[0])):
                    conflicts[field] = [facts.get(field), values[0]]
                    facts.pop(field, None)
                else:
                    facts[field] = values[0]
                    provenance[field] = 'all TOC-corroborated MusicBrainz candidates'
            elif len({_norm(v) for v in values if v}) > 1:
                conflicts[field] = values
                facts.pop(field, None)
        titles = {str(n): [c['track_titles'].get(str(n)) for c in candidates] for n in sources}
        facts['track_titles'] = {n: values[0] for n, values in titles.items()
                                 if all(values) and len({_norm(v) for v in values}) == 1}
        if any(len({_norm(v) for v in values if v}) > 1 for values in titles.values()):
            conflicts['track_titles'] = titles
    if facts.get('category') == 'audiobook' and not facts.get('book') and facts.get('album'):
        facts['book'] = facts['album']
        provenance['book'] = provenance.get('album')
    return report
