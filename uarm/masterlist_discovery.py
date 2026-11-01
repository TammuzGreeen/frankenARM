"""Additive discovery of known local ARM reference paths, never private state."""
import hashlib
import json
from pathlib import Path

from .benchmark import durable_json
from .masterlists import expand, load


ARM_PATTERNS = (
    'arm-season-queue/examples/masterlist-drafts/**/*.json',
    'arm-season-queue/examples/masterlists/verified-metadata/**/*.json',
    'arm-season-queue/examples/*.yaml',
    'diagnostics/*/arm_vision_masterlist_v2.json',
)


def discover(arm_root, folder, *, report_path=None):
    """Copy original bytes of valid disc references; never replace existing IDs."""
    arm_root, folder = Path(arm_root), Path(folder)
    if arm_root.is_symlink() or folder.is_symlink():
        raise ValueError('unsafe discovery root')
    existing = load(folder)
    ids = {ref['id'] for ref in existing}
    digests = {hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()
               if p.is_file() and not p.is_symlink() and p.suffix.lower() in ('.json', '.yaml', '.yml')} if folder.is_dir() else set()
    paths = sorted({p for pattern in ARM_PATTERNS for p in arm_root.glob(pattern)})
    report = {'project': 'ARM-ripper-vision', 'project_path': str(arm_root),
              'documents_discovered': len(paths), 'records_imported': 0,
              'documents_imported': 0, 'duplicated': 0, 'skipped': 0, 'sources': []}
    for path in paths:
        item = {'source_path': str(path), 'status': 'skipped'}
        report['sources'].append(item)
        if (path.is_symlink() or not path.resolve().is_relative_to(arm_root.resolve()) or
                not path.is_file() or path.stat().st_size > 1024 * 1024):
            item['reason'] = 'unsafe or oversized source'; report['skipped'] += 1
            continue
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        item['sha256'] = digest
        try:
            if path.suffix.lower() == '.json':
                document = json.loads(raw)
            else:
                import yaml
                document = yaml.safe_load(raw)
            if not isinstance(document, dict) or not isinstance(document.get('discs'), list) or not document['discs']:
                raise ValueError('not a disc masterlist; summary or unsupported schema')
            refs = expand(document, path.name)
            if (not isinstance(document.get('id'), str) or len(refs) != len({r['id'] for r in refs}) or
                    any(not isinstance(r.get('facts'), dict) or
                        r['facts'].get('media_type') not in ('movie', 'tv') or
                        not isinstance(r['facts'].get('series') or r['facts'].get('title'), str) or
                        type(r['facts'].get('disc')) is not int or r['facts']['disc'] < 1 or
                        (r['facts']['media_type'] == 'tv' and type(r['facts'].get('season')) is not int)
                        for r in refs)):
                raise ValueError('incomplete disc identity; preserved at source, not imported')
        except (ValueError, TypeError, KeyError) as exc:
            item['reason'] = str(exc)[:120]; report['skipped'] += 1
            continue
        item['records'] = len(refs)
        if digest in digests or any(r['id'] in ids for r in refs):
            item['status'] = 'duplicate'; item['reason'] = 'bytes or reference ID already present; preserve UARM corrections'
            report['duplicated'] += 1
            continue
        name = 'arm-' + digest[:16] + path.suffix.lower()
        target = folder / name
        if target.exists() or target.is_symlink():
            item['reason'] = 'destination collision'; report['skipped'] += 1
            continue
        folder.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as output:
            output.write(raw)
            output.flush()
            import os
            os.fsync(output.fileno())
        digests.add(digest)
        ids.update(r['id'] for r in refs)
        item.update(status='imported', file=name,
                    evidence='original document preserved; approval/order are descriptive; no inferred source mapping')
        report['records_imported'] += len(refs)
        report['documents_imported'] += 1
    report['missing_evidence'] = ('No current disc fingerprint/content hash or scan-backed title-index '
        'mapping is inferred from source order; partial references remain descriptive.')
    if report_path is not None:
        if Path(report_path).is_symlink():
            raise ValueError('unsafe discovery report path')
        durable_json(report_path, report)
    return report
