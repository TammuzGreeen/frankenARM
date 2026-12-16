"""Compact, read-only view model for the v0.4 web UI.

Additive: derived entirely from existing cycle evidence; no new state, no hardware access.
"""
import json
from pathlib import Path

from .findings import ACTIVE, FIELDS, catalogue, engines

CATEGORIES = tuple(FIELDS)
UNINFORMATIVE = ('', 'n/a', 'unknown', 'null')


def _facts(evidence):
    """(category, facts, origin): operator correction > authoritative catalogue > first reading."""
    found = evidence.get('operator_findings')
    if isinstance(found, dict) and isinstance(found.get('facts'), dict):
        return found.get('category'), found['facts'], 'operator'
    cat = catalogue(evidence)
    if cat:
        return 'music', {k: v for k, v in cat.items() if k != 'category'}, 'catalogue'
    for engine in engines(evidence):
        fields = {k: v for k, v in engine['fields'].items()
                  if k not in ('category', 'ambiguous') and v is not None and v is not False
                  and str(v).strip().lower() not in UNINFORMATIVE}
        if fields:
            return engine['fields'].get('category'), fields, 'recognition'
    return None, {}, None


def _percent(evidence, source, state):
    if state in ('complete', 'released'):
        return 100.0
    event = evidence.get(f'progress_source_{source}')
    value = event.get('percent') if isinstance(event, dict) else None
    return float(value) if type(value) in (int, float) else None


def current_job(store, cycle=None):
    """The newest cycle (or the named one) as the UI shows it, or None."""
    if cycle is not None:
        found = store.db.execute('SELECT id FROM cycles WHERE id=?', (cycle,)).fetchone()
    else:
        found = store.db.execute('SELECT id FROM cycles ORDER BY created_at DESC,id DESC LIMIT 1').fetchone()
    if not found:
        return None
    row = store.cycle(found[0])
    evidence = json.loads(row['evidence'])
    category, facts, origin = _facts(evidence)
    if category not in CATEGORIES:
        category = row['category'] if row['category'] in CATEGORIES else None
    plan = evidence.get('source_plan') if isinstance(evidence.get('source_plan'), dict) else {}
    selected = [s for s in plan.get('selected', []) if type(s) is int]
    sources = []
    for source in store.sources(row['id']):
        sid = source['source_id']
        info = json.loads(source['evidence'] or '{}')
        sources.append({'id': sid, 'state': source['state'], 'selected': sid in selected,
                        'percent': _percent(evidence, sid, source['state']),
                        'error': str(info.get('error') or '')[:300] or None,
                        'reused_from': (info.get('reused_from') or {}).get('cycle')
                            if isinstance(info.get('reused_from'), dict) else None})
    counted = [s for s in sources if s['selected']]
    total = len(selected) or None
    done = sum(s['state'] in ('complete', 'released') for s in counted)
    percents = [s['percent'] for s in counted]
    # Only report a percentage when every selected source has a real measurement.
    percent = (round(sum(percents) / len(percents), 1)
               if total and len(percents) == total and None not in percents else None)
    photo = Path(str(evidence.get('snapshot_reference') or '')).name or None
    real = evidence.get('simulated') is False
    complete = [s for s in sources if s['state'] in ('complete', 'released')]
    published = bool(counted) and all(s['state'] == 'released' for s in counted)
    audio = category in ('music', 'audiobook')
    if audio:
        saved = origin == 'operator'
    else:  # video releases need a saved human assignment for every finished title
        saved = bool(complete) and all(
            (store.intent(row['id'], s['id']) or {}).get('intent') in ('correct', 'publish', 'release_corrected')
            for s in complete if s['state'] == 'complete')
    return {'id': row['id'], 'state': row['state'], 'active': row['state'] in ACTIVE,
            'created_at': row['created_at'], 'category': category,
            'category_pending': evidence.get('category_pending') is True,
            'identity_origin': origin, 'facts': facts, 'editable_fields': list(FIELDS.get(category, ())),
            'photo': photo, 'simulated': not real, 'engines': engines(evidence),
            'recognition_error': str(evidence.get('recognition_error') or '')[:200],
            'problem': str(evidence.get('no_extraction_reason') or '')[:900],
            'superseded_by': [str(x.get('cycle')) for x in evidence.get('superseded_by') or ()
                              if isinstance(x, dict) and x.get('cycle')],
            'sources': sources, 'progress': {'percent': percent, 'done': done, 'total': total},
            'published': published,
            'publish_route': 'publish-all' if audio else 'release-corrected',
            # Hint only: the backend re-validates on every publish request.
            'publish_candidate': real and row['state'] in ('review', 'done') and bool(complete)
                                 and saved and not published}


def overview(store, cycle=None):
    return {'job': current_job(store, cycle), 'categories': list(CATEGORIES),
            'fields': {name: list(fields) for name, fields in FIELDS.items()}}
