"""Production/benchmark execution after verified extraction into detention."""
import asyncio
import json
import time
from pathlib import Path

from .policy import disagreement, evaluate
from .store import Store
from .workflow import release


async def assess_cycle(store, cycle, *, mode, publish_root, masterlist=None,
                        engram=None, explicit_assignments=None, third=None):
    if mode not in ('benchmark', 'production'):
        raise ValueError('invalid execution mode')
    row = store.cycle(cycle)
    if not row or row['state'] != 'review' or json.loads(row['evidence']).get('simulated') is not False:
        raise ValueError('only a detained real review cycle can be assessed')
    store.record(cycle, 'execution_mode', mode)
    if mode == 'production':
        from .production_policy import assess
        return await assess(store, cycle, publish_root=publish_root,
            masterlist=masterlist, engram=engram, third=third,
            explicit_assignments=explicit_assignments)
    scope = json.loads(row['evidence'])
    observations = scope.get('recognition', [])
    if not isinstance(observations, list):
        observations = []
    report = []
    for source in store.sources(cycle):
        sid = source['source_id']
        kwargs = dict(masterlist=masterlist, snapshot=scope.get('snapshot_reference'),
                      publish_root=publish_root, explicit_assignments=explicit_assignments)
        base = evaluate(store, cycle, sid, observations, **kwargs)
        should_invoke = (row['category'] in ('movie', 'tv')) and (mode == 'benchmark' or
            base['classification'] == 'REMAIN_DETAINED')
        result = None
        if should_invoke:
            engram_started = time.monotonic()
            if engram is None:
                result = {'status': 'unavailable', 'error': 'Engram not configured'}
            else:
                try:
                    def import_copy():
                        # SQLite connections are thread-bound. Engram operates
                        # only on a separate read connection after detention.
                        with Store(store.path) as reader:
                            return engram.analyze(reader, cycle, sid)
                    result = await asyncio.to_thread(import_copy)
                except Exception as exc:
                    result = {'status': 'unavailable', 'error': type(exc).__name__}
            store.record(cycle, f'engram_source_{sid}', result)
            store.record(cycle, f'seconds_engram_{sid}', round(time.monotonic() - engram_started, 3))
        outcome = evaluate(store, cycle, sid, observations, engram=result, **kwargs)
        if row['category'] not in ('movie', 'tv'):
            outcome['engram_use'] = 'not_applicable_audio'
        if mode == 'benchmark' and result is not None:
            outcome['engram_use'] = ('benchmark_only' if base['classification'] in
                                     ('DIRECT_PUBLISH_VISION', 'DIRECT_PUBLISH_MASTERLIST') or
                                     not disagreement(row['category'], observations)
                                     else 'production_fallback')
            # A direct path is fixed before running the diagnostic: Engram
            # cannot retroactively change its predicted production decision.
            if base['classification'] in ('DIRECT_PUBLISH_VISION', 'DIRECT_PUBLISH_MASTERLIST'):
                outcome['classification'] = base['classification']
                outcome['rule'] = base['rule']
                outcome['facts'] = base.get('facts')
                outcome['target'] = base.get('target')
                outcome['blockers'] = base['blockers']
        if mode == 'production' and outcome['classification'] != 'REMAIN_DETAINED':
            try:
                target = release(store, cycle, sid, publish_root, row['category'], outcome['facts'])
                outcome['published_path'] = str(target)
            except (ValueError, OSError, KeyError) as exc:
                outcome.update(classification='REMAIN_DETAINED', rule='RULE_4',
                               blockers=[f'publication failed: {type(exc).__name__}: {exc}'])
        report.append(outcome)
        store.record(cycle, f'policy_source_{sid}', outcome)
    if mode == 'production' and report and all(r['classification'] != 'REMAIN_DETAINED' for r in report):
        store.state(cycle, 'done')
    return report
