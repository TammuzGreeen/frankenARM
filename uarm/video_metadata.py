"""Observation-only video evidence. No identity reconciliation or policy inputs."""
import copy
import json


KEY = 'video_metadata_observations'


def scan_report(cycle, inventory, disc_metadata, scan_reference, snapshot_reference):
    """Keep actual robot attributes/codes; never decode labels into identity."""
    titles = [{
        'source_id': title.source_id,
        'attributes': copy.deepcopy(title.attributes),
        'streams': copy.deepcopy(title.streams),
        'angle': title.angle,
        'presentation_ambiguous': title.presentation_ambiguous,
    } for title in inventory]
    return {
        'schema': 1, 'cycle_id': cycle, 'observational_only': True,
        'scan': {
            'source': 'MakeMKV robot info',
            'reference': str(scan_reference) if scan_reference is not None else None,
            'status': 'observed' if disc_metadata or any(
                title['attributes'] or title['streams'] for title in titles) else 'unavailable',
            'disc_attributes': copy.deepcopy(disc_metadata),
            'titles': titles,
            'uncertainty': 'Raw attribute codes and values, not verified movie/TV identity; '
                           'absent attributes are unavailable, not inferred.',
        },
        'recognition': {
            'status': 'pending', 'claims': [],
            'snapshot_reference': str(snapshot_reference) if snapshot_reference else None,
        },
    }


def record_recognition(store, cycle, result=None, *, error=None, interrupted=False):
    """Archive each claim separately; do not reconcile conflicts or change inputs."""
    report = json.loads(store.cycle(cycle)['evidence'])[KEY]
    claims = []
    # Legacy/non-engine output is preserved too, without inventing an engine/model.
    rows = result if isinstance(result, list) else [result] if isinstance(result, dict) and result else []
    for index, row in enumerate(rows):
        fields = row.get('fields') if isinstance(row, dict) else None
        claims.append({
            'index': index,
            'engine': row.get('engine') if isinstance(row, dict) else None,
            'model': row.get('model') if isinstance(row, dict) else None,
            'status': ('error' if isinstance(row, dict) and row.get('error') else
                       'observed' if isinstance(fields, dict) and fields else 'unavailable'),
            'ambiguous': fields.get('ambiguous') if isinstance(fields, dict) else None,
            'uncertainty': fields.get('uncertainty') if isinstance(fields, dict) else None,
            'observation': copy.deepcopy(row),
        })
    status = ('observed' if any(c['status'] == 'observed' for c in claims) else
              'error' if any(c['status'] == 'error' for c in claims) else 'unavailable')
    report['recognition'].update({
        'source': 'cycle recognition output',
        'status': ('interrupted' if interrupted else 'error' if error is not None else
                   status),
        'claims': claims, 'error': error,
        'uncertainty': 'Engine claims are unverified observations; missing values remain '
                       'missing and contradictory claims are retained separately.',
    })
    store.record(cycle, KEY, report)
