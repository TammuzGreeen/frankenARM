"""AILA-378: operator-requested Engram episode verification of a TV cycle.

The Web UI only queues a request (it never mounts production media). The host
supervisor runs it: for each main playlist it copies ONE verified angle into
Engram's isolated staging, waits for Engram's episode match, deletes the copy
and records the outcome. Playlists are checked one at a time, and only when the
staging disk can hold the copy plus a safety margin.

Engram's answer is evidence for the operator, never publication authority: the
cycle stays detained, and nothing here touches the detained or published file.
"""
import json
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .disc_mapping import disc_identity, playlists
from .runtime import durable_json

FOLDER = 'engram-requests'
RECORD = 'engram_verification'
MARGIN_BYTES = 5 * 1024 ** 3
OPEN = ('requested', 'running')


def _now():
    return datetime.now(timezone.utc).isoformat()


def _folder(state):
    folder = Path(state) / FOLDER
    if folder.is_symlink():
        raise ValueError('unsafe Engram request folder')
    return folder


def eligible(evidence, category):
    if evidence.get('simulated') is not False or evidence.get('execution_mode') == 'benchmark':
        raise ValueError('real cycle required')
    if category != 'tv':
        raise ValueError('Engram episode verification needs a TV cycle')
    if not playlists(evidence):
        raise ValueError('no main playlists scanned for this cycle')


def request(state, store, cycle, *, actor='local-operator'):
    """Queue one verification; the host supervisor runs it."""
    if not isinstance(cycle, str) or not re.fullmatch(r'[0-9a-f]{32}', cycle):
        raise ValueError('cycle required')
    row = store.cycle(cycle)
    if row is None:
        raise ValueError('cycle not found')
    evidence = json.loads(row['evidence'])
    eligible(evidence, row['category'])
    if (evidence.get(RECORD) or {}).get('state') in OPEN:
        raise ValueError('an Engram verification is already queued or running for this cycle')
    identifier = uuid.uuid4().hex
    entry = {'id': identifier, 'cycle': cycle, 'state': 'requested', 'actor': actor, 'at': _now()}
    durable_json(_folder(state) / (identifier + '.json'), entry)
    store.record(cycle, RECORD, {**entry, 'request_id': identifier, 'playlists': []})
    return {'state': 'requested', 'id': identifier}


def pick_source(store, cycle, group, detention):
    """The first angle of a playlist whose file is still verified, detained or published."""
    for sid in group['sources']:
        row = store.source(cycle, sid)
        if row is None:
            continue
        evidence = json.loads(row['evidence'] or '{}')
        if evidence.get('verified') is not True or not isinstance(evidence.get('sha256'), str):
            continue
        if row['state'] == 'complete':
            path = Path(row['path'])
            if (detention and path.parent.resolve() == Path(detention).resolve() / cycle / f'source-{sid}'
                    and path.is_file() and not path.is_symlink()):
                return sid, path, 'detained', evidence
        elif row['state'] == 'released' and row.get('released_path'):
            path = Path(row['released_path'])
            if path.is_file() and not path.is_symlink():
                return sid, path, 'published', evidence
    return None


def series_year(disc, references):
    """First-air year from the one catalogue entry for this disc; Engram needs it to
    tell same-name shows apart ("Star Trek" 1966 vs 2009) without a review prompt."""
    from .catalogue_search import compatible
    years = {(r.get('facts') or {}).get('series_year') for r in references
             if isinstance(disc.get('series'), str) and (r.get('facts') or {}).get('series') and
             compatible(disc['series'], r['facts']['series']) and
             r['facts'].get('season') == disc.get('season') and r['facts'].get('disc') == disc.get('disc')}
    years.discard(None)
    year = years.pop() if len(years) == 1 else None
    return year if type(year) is int and 1900 <= year <= 2100 else None


def verify_cycle(store, cycle, client, request_id, *, free_bytes=None, on_progress=None,
                 margin=MARGIN_BYTES, references=()):
    """Check every main playlist once; return the per-playlist results."""
    row = store.cycle(cycle)
    evidence = json.loads(row['evidence'])
    disc = disc_identity(evidence)
    # Engram looks the name up on TMDB. The disc label's name ("Star Trek") is what
    # Engram is built around; a long catalogue name ("Star Trek: The Original Series")
    # resolved to a different TMDB entry without subtitles on the live S1D4 run.
    label = (evidence.get('video_catalogue_search') or {}).get('parsed') or {}
    series = next((name for name in (label.get('identity'), disc['series']) if isinstance(name, str)
                   and name.strip()), None)
    season = disc['season'] if type(disc['season']) is int else None
    year = series_year(disc, references)
    if series and year and str(year) not in series:
        series = f'{series} ({year})'
    hint = {'series': series, 'season': season}
    detention = evidence.get('detention_root')
    free_bytes = free_bytes or (lambda: shutil.disk_usage(client.staging).free)
    results = []
    for group in playlists(evidence):
        entry = {'playlist': group['playlist'], 'sources': group['sources'], 'hint': hint}
        picked = pick_source(store, cycle, group, detention)
        if picked is None:
            results.append({**entry, 'status': 'no_match',
                            'reason': 'no verified detained or published file for this playlist'})
        else:
            sid, path, origin, source_evidence = picked
            size = source_evidence.get('bytes')
            entry.update({'source_id': sid, 'origin': origin})
            if type(size) is not int or free_bytes() < size + max(margin, MARGIN_BYTES):
                results.append({**entry, 'status': 'no_match',
                                'reason': 'not enough free staging space for a copy of this file'})
            else:
                outcome = client.verify_copy(path, sha256=source_evidence['sha256'], size=size,
                    stage_name=f'uarm-{cycle}-source-{sid}-{request_id[:8]}', series=series, season=season)
                cleanup = client.discard(outcome)
                outcome = {k: v for k, v in outcome.items() if k != 'leftovers'}
                results.append({**entry, **outcome, 'cleanup': cleanup})
                store.record(cycle, f'engram_source_{sid}', {
                    'mode': 'verification', 'request_id': request_id, 'at': _now(),
                    'authoritative_for_publication': False, **results[-1]})
        if on_progress:
            on_progress(results)
    return results


def compare(row, result):
    """agree / disagree / no_match for one proposal or confirmation row."""
    if not result:
        return None
    base = {k: result.get(k) for k in ('status', 'code', 'confidence', 'reason', 'source_id', 'origin')}
    if result.get('status') != 'matched':
        return {**base, 'verdict': 'no_match'}
    expected = row.get('number')
    season = row.get('season')
    if type(expected) is not int:
        return {**base, 'verdict': 'no_match', 'reason': 'the row has no episode number to compare'}
    same = result.get('episode') == expected and (season is None or result.get('season') == season)
    return {**base, 'verdict': 'agree' if same else 'disagree'}


def season_catalogue(disc, references, year=None):
    """Episode titles of this series' season across all its discs, plus the series name.

    "Star Trek" is compatible with several series; the year Engram was given
    ("Star Trek (1966)") picks the catalogue that carries that series_year."""
    from .catalogue_search import compatible
    found = [r for r in references if isinstance(disc.get('series'), str) and
             (r.get('facts') or {}).get('series') and compatible(disc['series'], r['facts']['series']) and
             r['facts'].get('season') == disc.get('season') and r.get('episode_names')]
    if year is not None:
        found = [r for r in found if r['facts'].get('series_year') == year]
    names = {r['facts']['series'] for r in found}
    if len(names) != 1:
        return None, {}, []
    angles = [v for r in found if r['facts'].get('disc') == disc.get('disc')
              for v in [(r.get('descriptive_disc') or {}).get('angle_versions')] if isinstance(v, list)]
    titles = {}
    for r in found:
        for number, title in r['episode_names'].items():
            titles.setdefault(int(number), title)
    from .disc_mapping import VERSIONS
    labels = angles[0] if len(angles) == 1 and all(v in VERSIONS for v in angles[0]) else []
    return names.pop(), titles, labels


def engram_rows(proposal, record, references):
    """Rows prefilled from Engram's match (AILA-380: Engram may decide the mapping)."""
    by_playlist = {r.get('playlist'): r for r in record.get('playlists') or [] if isinstance(r, dict)}
    disc = proposal.get('disc') or {}
    matched = [r for r in by_playlist.values() if r.get('status') == 'matched']
    if (record.get('state') != 'completed' or not matched or type(disc.get('season')) is not int or
            not proposal.get('playlists')):
        return None
    if any(r.get('season') != disc['season'] for r in matched):
        return None
    years = {re.search(r'\((\d{4})\)', (r.get('hint') or {}).get('series') or '') for r in matched}
    year = {int(m[1]) if m else None for m in years}
    series, titles, labels = season_catalogue(disc, references, year.pop() if len(year) == 1 else None)
    rows = []
    for group in proposal.get('playlists') or []:
        result = by_playlist.get(group['playlist']) or {}
        number = result.get('episode') if result.get('status') == 'matched' else None
        rows.append({'playlist': group['playlist'], 'sources': group['sources'],
                     'duration_seconds': group.get('duration_seconds'), 'position': None,
                     'number': number, 'title': titles.get(number, f'Episode {number}') if number else '',
                     'versions': {str(sid): labels[i] for i, sid in enumerate(group['sources'])
                                   if i < len(labels) and len(group['sources']) > 1},
                     'field_sources': {'number': 'Engram' if number else None,
                                       'title': 'Masterlist' if number in titles else None,
                                       'versions': 'Masterlist' if labels else None}})
    if len({r['number'] for r in rows if r['number']}) != len([r for r in rows if r['number']]):
        return None  # Engram put two playlists on one episode: leave it to the operator.
    return series, rows


def annotate(proposal, evidence, references=()):
    """Add Engram's verdict to each proposal row and to the saved confirmation."""
    record = evidence.get(RECORD) or {}
    by_playlist = {r.get('playlist'): r for r in record.get('playlists') or [] if isinstance(r, dict)}
    prefill = engram_rows(proposal, record, references) if record else None
    if prefill:
        series, rows = prefill
        if series:
            proposal['disc'] = {**proposal['disc'], 'series': series}
        proposal.update({'rows': rows, 'status': 'proposed', 'order_basis': 'engram',
                         'note': 'Episode numbers come from Engram\'s match of each playlist. '
                                 'Rows without a match are left empty. Check every row before confirming.'})
    season = (proposal.get('disc') or {}).get('season')
    for row in proposal.get('rows') or []:
        row['engram'] = compare({**row, 'season': season if type(season) is int else None},
                                by_playlist.get(row.get('playlist')))
    proposal['engram'] = {k: record.get(k) for k in ('state', 'at', 'finished_at', 'actor', 'error')
                          } if record else None
    confirmed = proposal.get('confirmed')
    if isinstance(confirmed, dict):
        cseason = (confirmed.get('disc') or {}).get('season')
        for item in confirmed.get('assignments') or []:
            if isinstance(item, dict) and item.get('kind') != 'extra':
                item['engram'] = compare({**item, 'season': cseason}, by_playlist.get(item.get('playlist')))
    return proposal


def disagreements(evidence, assignments, season):
    """Episode rows the operator is about to confirm that Engram contradicts."""
    record = evidence.get(RECORD) or {}
    by_playlist = {r.get('playlist'): r for r in record.get('playlists') or [] if isinstance(r, dict)}
    found = []
    for item in assignments:
        if item.get('kind') == 'extra':
            continue
        verdict = compare({**item, 'season': season}, by_playlist.get(item.get('playlist')))
        if verdict and verdict['verdict'] == 'disagree':
            found.append({'playlist': item['playlist'], 'confirmed': item.get('number'),
                          'engram': verdict.get('code')})
    return found


def process_requests(state, client, *, store_factory=None, margin=MARGIN_BYTES, references=None):
    """Run queued requests one at a time. A request interrupted mid-run is not replayed."""
    from .store import Store
    folder = _folder(state)
    if client is None or not folder.is_dir():
        return []
    import fcntl
    lock = (folder / '.process.lock').open('a')
    try:
        # Supervisor loop and host CLI exclude each other: a second processor would
        # otherwise take a live "running" request for a crash and delete its stage.
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return []
    try:
        return _process_locked(folder, client, store_factory or (lambda: Store(Path(state) / 'uarm.db')),
                               margin, references)
    finally:
        lock.close()


def _process_locked(folder, client, open_store, margin, references):
    reports = []
    for path in sorted(folder.glob('*.json'), key=lambda p: p.stat().st_mtime):
        if path.is_symlink() or not re.fullmatch(r'[0-9a-f]{32}\.json', path.name):
            continue
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if entry.get('id') != path.stem or entry.get('state') not in OPEN:
            continue
        cycle = entry.get('cycle')
        if not isinstance(cycle, str) or not re.fullmatch(r'[0-9a-f]{32}', cycle):
            continue
        with open_store() as store:
            if entry['state'] == 'running':
                # Crash or restart mid-run: clean what this request staged, never replay it.
                for stage in client.staging.glob(f'uarm-{cycle}-source-*-{entry["id"][:8]}'):
                    client.discard({'stage': str(stage), 'owned': True})  # request-id suffix: ours
                done = {**entry, 'state': 'interrupted', 'finished_at': _now()}
                durable_json(path, done)
                record = (json.loads(store.cycle(cycle)['evidence']).get(RECORD) or {})
                store.record(cycle, RECORD, {**record, 'state': 'interrupted',
                                             'finished_at': done['finished_at'],
                                             'error': 'supervisor restarted during verification; request again'})
                reports.append(done)
                continue
            running = {**entry, 'state': 'running', 'started_at': _now()}
            durable_json(path, running)
            base = {**running, 'request_id': entry['id'], 'playlists': []}
            store.record(cycle, RECORD, base)
            try:
                row = store.cycle(cycle)
                eligible(json.loads(row['evidence']), row['category'])
                results = verify_cycle(store, cycle, client, entry['id'], margin=margin,
                    references=references() if callable(references) else (references or ()),
                    on_progress=lambda r: store.record(cycle, RECORD, {**base, 'playlists': r}))
                final = {**base, 'state': 'completed', 'finished_at': _now(), 'playlists': results}
            except Exception as exc:  # Recorded for the operator; the request is not retried.
                final = {**base, 'state': 'failed', 'finished_at': _now(),
                         'error': type(exc).__name__ + ': ' + str(exc)[:160]}
            store.record(cycle, RECORD, final)
            durable_json(path, {**running, 'state': final['state'], 'finished_at': final['finished_at']})
            reports.append(final)
    return reports


def main(argv=None):
    """Host CLI: queue and/or run a verification without the Web UI."""
    import argparse
    from .config import load
    from .engram import EngramVerifier
    from .store import Store
    parser = argparse.ArgumentParser(description='Engram episode verification (AILA-378)')
    parser.add_argument('action', choices=('request', 'process'))
    parser.add_argument('--cycle')
    args = parser.parse_args(argv)
    config = load(validate=False)
    state = config.path('state')
    if args.action == 'request':
        with Store(state / 'uarm.db') as store:
            print(json.dumps(request(state, store, args.cycle, actor='host-cli')))
        return
    client = verifier(config, EngramVerifier)
    if client is None:
        raise SystemExit('UARM_ENGRAM_VERIFY=1 with UARM_ENGRAM_URL and UARM_ENGRAM_STAGING required')
    print(json.dumps(process_requests(state, client, margin=int(config.min_free_gb * 1024 ** 3),
                                      references=lambda: load_references(config)), indent=1))


def load_references(config):
    from .masterlists import load
    folder = config.path('masterlist_dir') or config.path('state') / 'masterlists'
    return load(folder) if folder.is_dir() and not folder.is_symlink() else []


def verifier(config, cls=None):
    if not getattr(config, 'engram_verify', False):
        return None
    if cls is None:
        from .engram import EngramVerifier as cls
    return cls(config.engram_url, config.path('engram_staging'),
               max_wait=config.engram_timeout, poll_seconds=config.engram_poll_seconds)


if __name__ == '__main__':
    main()
