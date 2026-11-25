"""Explicit synthetic inspection evidence. Never used by the application."""
import hashlib
import json
from pathlib import Path


def confirm_single(store, cycle, source, *, category='movie', identity=None):
    identity = identity or {'title':'Film'}
    row = store.source(cycle, source)
    evidence = json.loads(row['evidence'])
    duration = int(evidence['duration'])
    streams = [{'codec_type':'video', 'codec_name':'h264'},
               {'codec_type':'audio', 'codec_name':'aac'}]
    evidence.update(source_id=source, streams=streams, chapters=1, segments_verified=True)
    store.source_state(cycle, source, row['state'], evidence)
    scan = Path(json.loads(store.cycle(cycle)['evidence'])['scan_reference'])/'scan.txt'
    scan.write_text(f'TINFO:{source},9,0,"{duration//3600}:{duration//60%60:02d}:{duration%60:02d}"\n'
                    f'TINFO:{source},8,0,"1"\n')
    store.record(cycle, 'source_plan', {'selected':[source], 'deferred':[],
        'source_inventory':[{'source_id':source, 'duration':duration}]})
    manifest = {'schema_version':1, 'cycle_id':cycle, 'category':category,
        'scan_sha256':hashlib.sha256(scan.read_bytes()).hexdigest(),
        'authority':{'kind':'structure-inspection', 'reference':'synthetic disposable fixture; not physical verification',
                     'complete_inventory':True},
        'expected':[{'program':'main', 'version':'Main'}],
        'sources':[{'source_id':source, 'program':'main', 'version':'Main', 'playlist':None, 'angle':None,
                    'segments':[], 'duration_seconds':duration, 'chapters':1, 'streams':streams,
                    'identity':identity, 'label_evidence':{'kind':'human-confirmed',
                        'reference':'synthetic fixture label', 'source_sha256':evidence['sha256']}}]}
    store.record(cycle, 'presentation_manifest', manifest)
    return manifest
