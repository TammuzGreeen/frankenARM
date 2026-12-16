"""Read-only filename plans for saved human identities, never publication authority.

The Web process need not mount detained media. The host still performs all
technical, ownership, collision and privacy checks when an operator publishes.
"""
import json

from .library_names import established
from .workflow import destination


def plan(store, cycle):
    row = store.cycle(cycle)
    if not row or row['state'] not in ('review', 'done'):
        raise ValueError('cycle is not ready for review')
    evidence = json.loads(row['evidence'])
    if evidence.get('simulated') is not False or evidence.get('execution_mode') == 'benchmark':
        raise ValueError('real detained cycle required')
    deferred = evidence.get('source_plan', {}).get('deferred', [])
    items, snapshot = [], []
    for source in store.sources(cycle):
        sid = source['source_id']
        intent = store.intent(cycle, sid)
        snapshot.append([dict(source), dict(intent) if intent else None])
        item = {'source_id': sid, 'state': source['state']}
        if sid in deferred:
            items.append({**item, 'eligible': False, 'reason': 'Deferred; left untouched'})
            continue
        if source['state'] != 'complete':
            items.append({**item, 'eligible': False, 'reason': 'Not an unpublished complete file'})
            continue
        try:
            if not intent or intent['intent'] != 'correct':
                raise ValueError('saved human source correction required')
            saved = json.loads(intent['facts'])
            if saved.get('request_id'):
                raise ValueError('host action already pending; check publication results')
            facts, category = saved['facts'], saved['category']
            if facts.get('source_id') != sid:
                raise ValueError('source-bound correction required')
            name = str(destination(category, established(store, category, facts), sid))
            items.append({**item, 'eligible': True, 'filename': name})
        except (ValueError, KeyError, TypeError) as exc:
            items.append({**item, 'eligible': False, 'reason': str(exc)[:180]})
    # Include evidence and resolved names: changes to corrections, deferred sets,
    # library spelling or source technical state invalidate an issued preview.
    return {'cycle': cycle, 'items': items, 'host_verification_pending': True}, [
        row['state'], row['evidence'], snapshot, items]
