"""Standalone CD TOC / optional MusicBrainz metadata, never ARM-derived.

Adapted from recognition_helper.audio_metadata: a catalogue candidate is
evidence only when disc ID, TOC order and individual durations corroborate.
When every candidate for this disc is corroborated and they agree, the catalogue
is authoritative for audio identity and outranks the vision engines.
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
    url = 'https://musicbrainz.org/ws/2/discid/' + identifier + '?inc=recordings+artist-credits+release-groups&fmt=json'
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


SPOKEN = re.compile(r'\b(horspiel|hoerspiel|audio drama|audio play|audiobooks?|spoken ?word)\b')
QUALIFIER = r'\b(volume|vol|part|book|band|teil|folge|chapter|disc|cd|cut|fassung|episode)\b'
EDITION = (r'\b(edition|ausgabe|anniversary|collector|collectors|deluxe|remaster(?:ed)?|live|'
           r'unabridged|uncut|ungek[uü]rzt|complete readings)\b')


def common_work_title(values):
    """A supplied title shared by all candidates; only edition subtitles may differ."""
    if not values or any(not isinstance(v, str) or not v.strip() for v in values):
        return None
    shortest = min(values, key=lambda v: (len(_norm(v).split()), len(v)))
    if all(_norm(v) == _norm(shortest) for v in values):
        return shortest
    suffixes = [v.split(':', 1)[1] for v in values if ':' in v]
    if not suffixes or any(re.search(QUALIFIER, s, re.IGNORECASE) or
                           not re.search(EDITION, s, re.IGNORECASE) for s in suffixes):
        return None
    bases = [v.split(':', 1)[0].strip() for v in values]
    return bases[0] if all(_norm(v) == _norm(bases[0]) for v in bases) else None


def artist_credit(release):
    """Performer credit exactly as listed; it is not proof of authorship."""
    credits = release.get('artist-credit')
    if not isinstance(credits, list):
        return release.get('artist-credit-phrase')
    parts = []
    for credit in credits:
        if isinstance(credit, str):
            parts.append(credit)
        elif isinstance(credit, dict):
            name = credit.get('name') or (credit.get('artist') or {}).get('name') or ''
            parts.append(str(name) + str(credit.get('joinphrase') or ''))
    return ''.join(parts).strip() or None


def _agreed(candidates, field):
    values = [c.get(field) for c in candidates]
    if all(v not in (None, '') for v in values) and len({_norm(v) for v in values}) == 1:
        return values[0]
    return None


def authority(candidates, unverified, sources):
    """Identity fields the catalogue settles alone, or None."""
    if not candidates or unverified:
        return None
    album = common_work_title([c['album'] for c in candidates])
    artist = _agreed(candidates, 'artist')
    if not album or not artist:
        return None
    titles = {}
    for number in sources:
        values = [c['track_titles'].get(str(number)) for c in candidates]
        if len({_norm(v) for v in values if v}) > 1:
            return None  # Candidates disagree on what a physical track is.
        if all(values):
            titles[str(number)] = values[0]
    facts = {'album': album, 'artist': artist, 'track_titles': titles}
    for field in ('year', 'disc', 'disc_total'):
        value = _agreed(candidates, field)
        if value is not None:
            facts[field] = value
    return facts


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
    candidates, unverified = [], 0
    for release in catalogue.get('releases', []):
        if not isinstance(release, dict):
            continue
        for medium in release.get('media', []):
            if not isinstance(medium, dict) or medium.get('format') != 'CD':
                continue
            if not any(isinstance(d, dict) and d.get('id') == disc_id for d in medium.get('discs', [])):
                continue
            offsets = [d.get('offsets') for d in medium['discs']
                       if isinstance(d, dict) and d.get('id') == disc_id and d.get('offsets')]
            if any(value != toc['offsets_frames'] for value in offsets):
                continue
            tracks = medium.get('tracks', [])
            try:
                numbers = [int(t['number']) for t in tracks]
                if sorted(numbers) != sorted(sources) or len(set(numbers)) != len(numbers):
                    continue
                lengths = [t.get('length') or t.get('recording', {}).get('length') for t in tracks]
                if any(millis is not None and abs(float(millis) / 1000 -
                        sources[number]['duration_frames'] / 75) > 2
                       for number, millis in zip(numbers, lengths)):
                    continue  # Contradicts the physical disc.
                if any(millis is None for millis in lengths):
                    unverified += 1  # Plausible, so no other candidate may win by default.
                    continue
                year = str(release.get('date') or '')[:4]
                candidates.append({'release_id': release.get('id'), 'album': release.get('title'),
                    'artist': artist_credit(release),
                    'year': int(year) if year.isdecimal() else None,
                    'disc': medium.get('position'), 'disc_total': len(release.get('media', [])) or None,
                    'spoken': bool(SPOKEN.search(_norm(' '.join([str(release.get('title') or ''),
                        *map(str, (release.get('release-group') or {}).get('secondary-types') or [])])))),
                    'track_titles': {str(t['number']): t.get('recording', {}).get('title') or t.get('title')
                                     for t in tracks}})
            except (KeyError, ValueError, TypeError, AttributeError):
                unverified += 1
    report['catalogue'] = {'status': 'corroborated' if candidates else 'unmatched',
                           'disc_id': disc_id, 'candidates': candidates}
    settled = authority(candidates, unverified, sources)
    if settled:
        spoken = any(c['spoken'] for c in candidates) or facts.get('category') == 'audiobook' and bool(SPOKEN.search(text))
        for field in [*settled, 'category', 'book']:
            conflicts.pop(field, None)
        facts.update(settled, category='audiobook' if spoken else 'music')
        for field in (*settled, 'category'):
            provenance[field] = 'physically corroborated MusicBrainz disc ID'
        if spoken:
            facts['book'] = facts['album']
            provenance['book'] = provenance['album']
        report['conflicts'] = conflicts = {}
        report['authoritative'] = True
        return report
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
