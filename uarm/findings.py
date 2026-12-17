"""Disc-level identity findings: what each engine read and what the operator says."""
import json
from datetime import datetime, timezone
from pathlib import Path

# Editable identity fields per category. Per-title episode assignment is made
# when a title is published, never inferred here.
FIELDS = {'movie': ('title', 'year', 'edition'),
          'tv': ('series', 'season', 'disc', 'episodes', 'edition'),
          'music': ('artist', 'album', 'disc', 'year'),
          'audiobook': ('author', 'book', 'narrator', 'performer', 'part', 'disc')}
NUMBERS = ('year', 'season', 'disc', 'part')
SHOWN = ('category', 'title', 'series', 'season', 'disc', 'episodes', 'year', 'edition',
         'artist', 'album', 'author', 'book', 'narrator', 'performer', 'part', 'ambiguous')
ACTIVE = ('captured', 'scanning', 'extracting', 'recognizing')


def engines(evidence):
    rows = evidence.get('recognition')
    result = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        fields = row.get('fields') if isinstance(row.get('fields'), dict) else {}
        result.append({'engine': str(row.get('engine', ''))[:40],
                       'model': str(row.get('model', 'unknown model'))[:100],
                       'error': str(row['error'])[:200] if row.get('error') else '',
                       'fields': {key: fields[key] for key in SHOWN if key in fields}})
    return result


def catalogue(evidence):
    audio = evidence.get('audio_metadata')
    if not isinstance(audio, dict) or audio.get('authoritative') is not True:
        return None
    facts = audio.get('facts', {})
    return {key: facts[key] for key in ('category', 'album', 'artist', 'year', 'disc') if key in facts}


def summary(store, row, state_root):
    """One history entry: photograph, engine readings, corrections and outcome."""
    from .hardware import retained_snapshot, QualificationError
    evidence = json.loads(row['evidence'])
    photo = Path(str(evidence.get('snapshot_reference') or '')).name
    try:
        retained_snapshot(state_root, photo)
    except (QualificationError, OSError):
        photo = None
    sources = {}
    for source in store.sources(row['id']):
        sources[source['state']] = sources.get(source['state'], 0) + 1
    return {'id': row['id'], 'category': row['category'], 'state': row['state'],
            'category_pending': evidence.get('category_pending') is True,
            'created_at': row['created_at'], 'photo': photo,
            'disc_format': evidence.get('disc_format'), 'simulated': evidence.get('simulated') is True,
            'engines': engines(evidence),
            'recognition_error': str(evidence.get('recognition_error') or '')[:200],
            'corrected': evidence.get('operator_findings'), 'sources': sources,
            'catalogue': catalogue(evidence),
            'catalogue_search': evidence.get('video_catalogue_search'),
            'problem': str(evidence.get('no_extraction_reason') or '')[:900]}


def correct(store, cycle, category, facts, *, actor, references=()):
    """Record the operator's identification. Never publishes or moves media."""
    row = store.cycle(cycle) if isinstance(cycle, str) else None
    if not row:
        raise ValueError('cycle not found')
    if row['state'] in ACTIVE:
        raise ValueError('wait for this disc to finish before correcting it')
    if category not in FIELDS or not isinstance(facts, dict) or set(facts) - set(FIELDS[category]):
        raise ValueError('unknown category or field')
    clean = {}
    for name, value in facts.items():
        if name in NUMBERS:
            if type(value) is not int or not 0 <= value <= 9999:
                raise ValueError('invalid ' + name)
        elif name == 'episodes':
            if (not isinstance(value, list) or not 0 < len(value) <= 200 or
                    any(type(v) is not int or not 1 <= v <= 9999 for v in value)):
                raise ValueError('invalid episodes')
            value = sorted(set(value))
        elif not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise ValueError('invalid ' + name)
        else:
            value = value.strip()
        clean[name] = value
    record = {'category': category, 'facts': clean, 'actor': actor,
              'at': datetime.now(timezone.utc).isoformat()}
    store.record(cycle, 'operator_findings', record)
    if (row['state'] == 'review' and category in ('movie', 'tv')
            and row['category'] in ('movie', 'tv') and row['category'] != category):
        store.set_video_category(cycle, category)
    if 'video_catalogue_search' in json.loads(row['evidence']):
        from .catalogue_search import record as record_search
        record_search(store, cycle, references)
    return record
