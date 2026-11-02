"""Read-only, run-scoped benchmark inventory and review-only annotations."""
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .benchmark import durable_json
from .workflow import destination


def run_folder(state, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{32}', run_id):
        raise ValueError('invalid run ID')
    root = Path(state) / 'runs'
    folder = root / run_id
    if root.is_symlink() or folder.is_symlink() or not folder.is_dir():
        raise ValueError('run unavailable')
    return folder


def inventory(state, run_id):
    folder = run_folder(state, run_id)
    db = folder / 'uarm.db'
    if db.is_symlink() or not db.is_file():
        return {'run_id': run_id, 'state': 'scan pending', 'sources': []}
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        cycle = conn.execute('SELECT id,category,state,evidence FROM cycles ORDER BY created_at DESC LIMIT 1').fetchone()
        if cycle is None:
            return {'run_id': run_id, 'state': 'scan pending', 'sources': []}
        evidence = json.loads(cycle['evidence'])
        plan = evidence.get('source_plan') or {}
        if not isinstance(plan, dict):
            plan = {}
        rows = {r['source_id']: r for r in conn.execute(
            'SELECT source_id,state,evidence FROM sources WHERE cycle_id=?', (cycle['id'],))}
        annotations = folder / 'metadata-review.json'
        reviews = {}
        if annotations.is_file() and not annotations.is_symlink():
            reviews = json.loads(annotations.read_text()).get('sources', {})
        sources = []
        for item in plan.get('source_inventory', []):
            source = item.get('source_id')
            if type(source) is not int or source < 0:
                continue
            row = rows.get(source)
            progress = evidence.get(f'progress_source_{source}', {})
            sources.append({'source_id': source, 'duration_seconds': item.get('duration'),
                'selection': next((name for name in ('selected', 'deferred', 'skipped')
                                   if source in plan.get(name, [])), 'unclassified'),
                'state': row['state'] if row else 'waiting',
                'progress_percent': progress.get('percent') if isinstance(progress, dict) else None,
                'detained_filename': f'DETAINED_{cycle["id"]}_source{source}' +
                    ('.mkv' if cycle['category'] in ('movie', 'tv') else '.flac'),
                'review': reviews.get(str(source))})
        return {'run_id': run_id, 'cycle': cycle['id'], 'category': cycle['category'],
                'state': cycle['state'], 'reason': plan.get('reason'), 'sources': sources,
                'note': 'Proposed detention filenames are fixed; manual reviews never rename, publish or affect policy.'}


def save_review(state, run_id, source, facts):
    """Persist an operator suggestion, never rewrite recognition or output paths."""
    if type(source) is not int or source < 0 or not isinstance(facts, dict):
        raise ValueError('invalid review')
    folder = run_folder(state, run_id)
    view = inventory(state, run_id)
    if not any(row['source_id'] == source for row in view['sources']):
        raise ValueError('source not in scan inventory')
    if set(facts) - {'title', 'series', 'season', 'episode', 'version', 'artist',
                     'album', 'track', 'track_title', 'author', 'book', 'part',
                     'narrator', 'performer', 'disc', 'disc_total', 'year'}:
        raise ValueError('unsupported review field')
    if any(type(v) is not str or len(v) > 120 for k, v in facts.items()
            if k not in ('season', 'episode', 'track', 'part', 'disc', 'disc_total', 'year')) or any(
           type(v) is not int or not 1 <= v <= 999 for k, v in facts.items()
            if k in ('season', 'episode', 'track', 'part', 'disc', 'disc_total', 'year')):
        raise ValueError('invalid review value')
    # A complete source-bound identity is required to display a suggested name.
    suggestion = destination(view['category'], {**facts, 'source_id': source}, source).name
    review_file = folder / 'metadata-review.json'
    if review_file.is_symlink():
        raise ValueError('unsafe review file')
    data = json.loads(review_file.read_text()) if review_file.is_file() else {'run_id': run_id, 'cycle': view['cycle'], 'sources': {}}
    if data.get('run_id') != run_id or data.get('cycle') != view['cycle'] or not isinstance(data.get('sources'), dict):
        raise ValueError('review belongs to another run')
    result = {'facts': facts, 'suggested_filename': 'DETAINED_' + suggestion,
              'status': 'operator suggestion only; not used for ripping, matching or publication'}
    data['sources'][str(source)] = result
    durable_json(review_file, data)
    return result
