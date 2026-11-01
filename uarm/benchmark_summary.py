"""Read-only, evidence-labelled summaries of completed benchmark reports."""
import json


def verified(source):
    try:
        evidence = source.get('evidence') or '{}'
        return (json.loads(evidence) if isinstance(evidence, str) else evidence).get('verified')
    except (ValueError, AttributeError):
        return None


def summarize(report, cleanup):
    evidence = report.get('evidence', {})
    plan = evidence.get('source_plan', {})
    sources = report.get('sources', [])
    results = report.get('results', [])
    observations = evidence.get('recognition', [])
    classifications = [row.get('classification', 'REMAIN_DETAINED')
                       for row in results if isinstance(row, dict)]
    removed = cleanup.get('removed', [])
    residual = cleanup.get('residual', [])
    organized = cleanup.get('engram_organized_residuals', [])
    provisional = (report.get('category') == 'movie' and not sources and
                   any(o.get('fields', {}).get('category') == 'tv' for o in observations if isinstance(o, dict)))
    return {'run_id': report.get('run_id'), 'cycle': report.get('cycle'),
            'media_type': 'video; TV/movie unresolved' if provisional else report.get('category'),
            'run_category': report.get('category'),
            'physical_format': 'DVD/Blu-ray not distinguished by this report' if report.get('category') in ('tv', 'movie') else 'audio CD',
            'identity': 'unconfirmed' if not results else next((r.get('facts') for r in results
                if isinstance(r, dict) and r.get('facts')), 'unconfirmed'),
            'detected_sources': len(plan.get('source_inventory', [])),
            'selected_sources': len(plan.get('selected', [])),
            'extracted_sources': sum(s.get('state') == 'complete' for s in sources),
            'vision': [{'model': o.get('model'), 'fields': o.get('fields'), 'error': o.get('error')}
                       for o in observations if isinstance(o, dict)],
            'trusted_masterlists': [r.get('trusted_masterlist') for r in results
                                    if isinstance(r, dict) and r.get('trusted_masterlist')],
            'engram': [r.get('engram') for r in results if isinstance(r, dict) and r.get('engram')],
            'policy': {name: classifications.count(name) for name in ('DIRECT_PUBLISH_VISION',
                'DIRECT_PUBLISH_MASTERLIST', 'DETENTION_ENGRAM_PUBLISH', 'REMAIN_DETAINED')},
            'detention_reason': plan.get('reason') if not results else
                [r.get('blockers', []) for r in results if isinstance(r, dict)],
            'deferred_sources': plan.get('deferred', []),
            'failed_sources': [s.get('source_id') for s in sources if s.get('state') != 'complete'],
            'extraction_seconds': sum(evidence.get('seconds_source_' + str(s.get('source_id')), 0)
                                      for s in sources if isinstance(s, dict)),
            'file_sizes': [{'source_id': entry.get('source_id'), 'bytes': entry.get('bytes')}
                           for entry in report.get('manifest', []) if entry.get('kind') != 'subtitle'],
            'verification': [dict(source_id=s.get('source_id'), state=s.get('state'),
                                  verified=verified(s))
                             for s in sources if isinstance(s, dict)],
            'camera': 'retained photo' if evidence.get('snapshot_reference') else 'not recorded',
            'tray_close': 'see run-scoped host tray action; physical close not inferred',
            'tray_open': ('tray sensor reported open; operator physical qualification still pending'
                          if evidence.get('tray_open', {}).get('physically_confirmed') else
                          'command returned but physical opening was not verified' if evidence.get('tray_open') else
                          'opening failed or not attempted'),
            'device_errors': [evidence[k] for k in ('tray_open_error', 'recognition_error') if k in evidence],
            'cleanup': {'removed': removed, 'residual': residual,
                        'organized_residuals': organized, 'blocked': cleanup.get('blocked', [])}}
