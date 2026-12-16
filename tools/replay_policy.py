"""Historical publication-policy replay (AILA-396). Never touches production media.

Step 1, once per policy implementation (run with that checkout first on sys.path):

    python tools/replay_policy.py run --code <checkout> --db <production uarm.db>
        --masterlists <dir> --out <result.json>

The production database is copied with SQLite's backup API into a private
temporary directory and only the copy is written. Publication (``release``) is
stubbed for dry runs and real runs, so no file is linked, moved or deleted.
Presentation verification is NOT re-run (it reads media); the report recorded
for the cycle is replayed instead. No Engram job, model or fallback is called:
only Engram results that were actually recorded are used.

Step 2:  python tools/replay_policy.py compare --db ... --current a.json --proposed b.json --out report.json
"""
import argparse
import asyncio
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

STUB_ROOT = Path('/nonexistent/uarm-replay-stub')


def copy_database(source, target):
    with sqlite3.connect(f'file:{source}?mode=ro', uri=True) as src, sqlite3.connect(target) as dst:
        src.backup(dst)


def recorded_presentation(store, cycle):
    """The verification report saved at the time; never re-reads media."""
    scope = json.loads(store.cycle(cycle)['evidence'])
    report = scope.get('presentation_verification')
    if not isinstance(report, dict):
        return {'status': 'incomplete', 'blockers': ['replay: no recorded presentation verification'],
                'sources': {}}
    sources = {int(k): v for k, v in (report.get('sources') or {}).items()}
    return {**report, 'sources': sources, 'blockers': list(report.get('blockers') or [])}


def stub_release(store, cycle, source, publish_root, category, facts, dry_run=False):
    return STUB_ROOT / cycle / f'source-{source}'


def run(args):
    sys.path.insert(0, str(Path(args.code).resolve()))
    from uarm.store import Store
    from uarm.masterlists import load
    from uarm import production_policy
    references = load(Path(args.masterlists))
    results = {'code': str(Path(args.code).resolve()), 'masterlists': len(references), 'sources': []}
    with tempfile.TemporaryDirectory(prefix='uarm-replay-') as temp:
        copy = Path(temp) / 'uarm.db'
        copy_database(args.db, copy)
        with Store(copy) as store:
            cycles = [dict(r) for r in store.db.execute(
                "SELECT id, category, state FROM cycles ORDER BY created_at")]
            for row in cycles:
                scope = json.loads(store.cycle(row['id'])['evidence'])
                if not any(k.startswith('policy_source_') for k in scope):
                    continue  # Never assessed: not part of the 114-source baseline.
                # Replay the decision as at assessment time: a verified source that was
                # later released or deleted by hand counts as technically complete again.
                for source in store.sources(row['id']):
                    evidence = json.loads(source['evidence'])
                    if source['state'] in ('released', 'deleted') and evidence.get('verified') is True:
                        store.db.execute("UPDATE sources SET state='complete' WHERE cycle_id=? AND source_id=?",
                                         (row['id'], source['source_id']))
                store.db.execute("UPDATE cycles SET state='review' WHERE id=?", (row['id'],))
                store.db.commit()
                kwargs = dict(publish_root=STUB_ROOT, masterlist=references, engram=None, third=None,
                              publication_mapping=scope.get('publication_mapping', 'strict'))
                with patch.object(production_policy, 'release', stub_release), \
                        patch('uarm.presentations.verify', recorded_presentation):
                    try:
                        outcomes = asyncio.run(production_policy.assess(store, row['id'], **kwargs))
                    except Exception as exc:  # Report, never hide, a replay failure.
                        import traceback; results["sources"].append({"cycle": row["id"], "error": repr(exc)[:300], "trace": traceback.format_exc()[-1500:]})
                        continue
                for outcome in outcomes:
                    decision = outcome.get('field_evidence') or {}
                    results['sources'].append({
                        'cycle': row['id'], 'category': row['category'],
                        'source_id': outcome['source_id'],
                        'classification': outcome['classification'],
                        'confidence': outcome['confidence'], 'blockers': outcome['blockers'],
                        'facts': outcome.get('facts'), 'fields': decision.get('fields'),
                        'unresolved': decision.get('unresolved'), 'missing': decision.get('missing'),
                        'unsupported': decision.get('unsupported'),
                        'insufficient': decision.get('insufficient'),
                        'support': decision.get('support'),
                        'overruled': {k: [r.get('value') for r in v] for k, v in
                                      (decision.get('overruled') or {}).items()},
                        'engram': {k: (decision.get('engram') or {}).get(k) for k in
                                   ('strength', 'mapping', 'proposal', 'role', 'confidence', 'reasons')}
                                  if decision.get('engram') else None,
                        'engram_mapping_accepted': outcome.get('engram_mapping_accepted'),
                        'fallback': (outcome.get('third') or {}).get('status')})
    Path(args.out).write_text(json.dumps(results, indent=1, default=str))
    print(json.dumps({'replayed_sources': len(results['sources']),
                      'auto_publish': sum(s.get('classification') == 'AUTO_PUBLISH' for s in results['sources']),
                      'errors': sum('error' in s for s in results['sources'])}))


def truth(db):
    """What the operator actually did (not proof that every model field was right)."""
    found = {}
    with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as con:
        con.row_factory = sqlite3.Row
        for row in con.execute('SELECT id, evidence FROM cycles'):
            scope = json.loads(row['evidence'])
            for key, value in scope.items():
                if key.startswith('manual_release_') and isinstance(value, dict):
                    found[(row['id'], int(key.rsplit('_', 1)[1]))] = {
                        'action': value.get('action'), 'facts': value.get('facts') or {},
                        'authority': value.get('identity_authority')}
                elif key.startswith('manual_delete_') and isinstance(value, dict):
                    found.setdefault((row['id'], int(key.rsplit('_', 1)[1])), {'action': 'delete'})
    return found


def same_identity(category, facts, manual):
    from_norm = lambda v: ' '.join(str(v).casefold().replace(':', ' ').replace('-', ' ').split())
    keys = ('series', 'season', 'episode') if category == 'tv' else ('title',)
    checked = {k: (facts.get(k), manual.get(k)) for k in keys if manual.get(k) is not None}
    wrong = {k: v for k, v in checked.items() if v[0] is not None and from_norm(v[0]) != from_norm(v[1])}
    return not wrong and bool(checked), wrong


def bucket(blockers):
    text = ' | '.join(blockers)
    if 'technical verification' in text or 'publication failed' in text:
        return 'technical'
    if 'contradictions unresolved' in text:
        return 'identity contradiction'
    if 'mandatory identity fields missing' in text or 'identity evidence insufficient' in text:
        return 'identity uncertainty'
    if 'presentation' in text or 'episode-to-source mapping' in text or 'Engram mapping' in text:
        return 'mapping / presentation gap'
    if 'manual detention' in text or 're-rip' in text:
        return 'manual override / re-rip rule'
    if 'photo' in text or 'physical extraction' in text:
        return 'missing evidence'
    return 'other'


def compare(args):
    current = {(s['cycle'], s['source_id']): s for s in json.loads(Path(args.current).read_text())['sources']
               if 'error' not in s}
    proposed = {(s['cycle'], s['source_id']): s for s in json.loads(Path(args.proposed).read_text())['sources']
                if 'error' not in s}
    manual = truth(args.db)
    report = {'sources': len(proposed), 'current_auto': 0, 'proposed_auto': 0, 'newly_eligible': [],
              'lost_eligibility': [], 'proposed_auto_wrong': [], 'proposed_detained_by': {},
              'confidence': {'current': {}, 'proposed': {}}, 'fallback_required': 0,
              'engram': {'strong': 0, 'weak': 0, 'mapping_accepted': 0, 'identity_role': 0},
              'contradictions_settled_by_stronger_evidence': [], 'still_contradicted': 0}
    for key, new in proposed.items():
        old = current.get(key, {})
        for name, item in (('current', old), ('proposed', new)):
            level = item.get('confidence')
            report['confidence'][name][level] = report['confidence'][name].get(level, 0) + 1
        report['current_auto'] += old.get('classification') == 'AUTO_PUBLISH'
        report['proposed_auto'] += new['classification'] == 'AUTO_PUBLISH'
        if new['confidence'] != 'HIGH':
            report['fallback_required'] += 1
        engram = new.get('engram') or {}
        if engram.get('strength') in ('strong', 'weak'):
            report['engram'][engram['strength']] += 1
        report['engram']['mapping_accepted'] += new.get('engram_mapping_accepted') is not None
        report['engram']['identity_role'] += engram.get('role') in ('identity', 'both')
        if new.get('overruled'):
            report['contradictions_settled_by_stronger_evidence'].append(
                {'cycle': key[0][:8], 'source': key[1], 'overruled': new['overruled'],
                 'accepted': {k: new['fields'].get(k) for k in new['overruled']}})
        report['still_contradicted'] += bool(new.get('unresolved'))
        truth_row = manual.get(key, {})
        entry = {'cycle': key[0][:8], 'source': key[1], 'category': new.get('category'),
                 'facts': new.get('facts'), 'operator': truth_row}
        if new['classification'] == 'AUTO_PUBLISH':
            if old.get('classification') != 'AUTO_PUBLISH':
                report['newly_eligible'].append(entry)
            if truth_row.get('action') == 'delete':
                report['proposed_auto_wrong'].append({**entry, 'why': 'operator deleted this source'})
            elif truth_row.get('facts'):
                ok, wrong = same_identity(new.get('category'), new.get('facts') or {}, truth_row['facts'])
                if not ok:
                    report['proposed_auto_wrong'].append({**entry, 'why': wrong or 'no comparable fields'})
        else:
            if old.get('classification') == 'AUTO_PUBLISH':
                report['lost_eligibility'].append(entry)
            name = bucket(new['blockers'])
            report['proposed_detained_by'][name] = report['proposed_detained_by'].get(name, 0) + 1
    Path(args.out).write_text(json.dumps(report, indent=1, default=str))
    print(json.dumps({k: v for k, v in report.items() if not isinstance(v, list)}, indent=1))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='mode', required=True)
    one = sub.add_parser('run')
    one.add_argument('--code', required=True)
    one.add_argument('--db', required=True)
    one.add_argument('--masterlists', required=True)
    one.add_argument('--out', required=True)
    two = sub.add_parser('compare')
    for name in ('--db', '--current', '--proposed', '--out'):
        two.add_argument(name, required=True)
    args = parser.parse_args(argv)
    (run if args.mode == 'run' else compare)(args)


if __name__ == '__main__':
    main()
