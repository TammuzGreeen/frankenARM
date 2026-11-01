"""Lossless helper exports and offline TheDiscDB handoffs; no network writes."""
import copy
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .masterlists import expand


def source_documents(folder):
    root = Path(folder)
    if root.is_symlink():
        raise ValueError('unsafe masterlist folder')
    result = []
    for path in sorted(root.iterdir()) if root.is_dir() else []:
        if path.suffix.lower() not in ('.json', '.yaml', '.yml'):
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError('unsafe masterlist')
        raw = path.read_bytes()
        if path.suffix.lower() == '.json':
            document = json.loads(raw)
        else:
            import yaml
            document = yaml.safe_load(raw)
        references = expand(document, path.name)
        result.append({'file': path.name, 'document': document, 'raw': raw,
                       'ids': [r['id'] for r in references],
                       'sha256': hashlib.sha256(raw).hexdigest()})
    return result


def individual(folder, reference_id, fmt='json'):
    if fmt not in ('json', 'yaml') or not isinstance(reference_id, str):
        raise ValueError('invalid export request')
    matches = [row for row in source_documents(folder) if reference_id in row['ids']]
    if len(matches) != 1:
        raise ValueError('reference ID missing or ambiguous')
    row = matches[0]
    data = copy.deepcopy(row['document'])
    if isinstance(data.get('discs'), list) and len(data['discs']) > 1:
        discs = [disc for disc in data['discs'] if reference_id.endswith('/' + str(disc.get('id', disc.get('number', 'partial'))))]
        if len(discs) != 1:
            raise ValueError('ambiguous disc selection')
        data['discs'] = discs
    if fmt == 'json':
        raw = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()
    else:
        import yaml
        raw = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode()
    if reference_id not in [r['id'] for r in expand(json.loads(raw) if fmt == 'json' else yaml.safe_load(raw), row['file'])]:
        raise ValueError('export cannot reimport without identity loss')
    return raw


def bundle(folder, benchmark_root=None):
    """ZIP of original helper-compatible documents and separate review records."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for row in source_documents(folder):
            archive.writestr('masterlists/' + row['file'], row['raw'])
        if benchmark_root is not None:
            root = Path(benchmark_root) / 'runs'
            if root.is_dir() and not root.is_symlink():
                for run in sorted(root.iterdir()):
                    if not re.fullmatch('[0-9a-f]{32}', run.name) or run.is_symlink():
                        continue
                    review = run / 'metadata-review.json'
                    if review.is_file() and not review.is_symlink() and review.stat().st_size <= 1024 * 1024:
                        archive.writestr('reviews/' + run.name + '.json', review.read_bytes())
    return buffer.getvalue()


def discdb_handoff(references):
    """Match Engram's exporter v1.1 fields only when a REAL MakeMKV hash exists.

    Engram exposes no supported TheDiscDB write/import API; this never submits.
    """
    rows, seen = [], {}
    for reference in references:
        facts = reference.get('facts', {})
        if not isinstance(facts, dict) or facts.get('media_type') not in ('movie', 'tv'):
            continue
        digest = reference.get('disc_content_hash')
        mappings = reference.get('sources')
        errors = []
        if reference.get('trusted') is not True:
            errors.append('reference is not a trusted, source-verified masterlist')
        if (not isinstance(digest, str) or not re.fullmatch('[0-9a-fA-F]{32}', digest) or
                reference.get('content_hash_origin') != 'makemkv-scan'):
            errors.append('verified MakeMKV disc ContentHash (MD5) unavailable; MKV SHA256 is not interchangeable')
        if not isinstance(mappings, dict) or not mappings:
            errors.append('explicit disc title-index/source-to-episode assignments unavailable')
        titles = []
        if isinstance(mappings, dict):
            episodes = set()
            for key, value in sorted(mappings.items(), key=lambda item: str(item[0])):
                if (not re.fullmatch(r'0|[1-9][0-9]*', str(key)) or not isinstance(value, dict) or
                        type(value.get('source_id')) is not int or str(value['source_id']) != key):
                    errors.append('invalid or conflicting source ID')
                    break
                ep, season = value.get('episode'), value.get('season', facts.get('season'))
                if facts['media_type'] == 'tv':
                    if (type(ep) is not int or ep < 1 or type(season) is not int or season < 1 or
                            (season, ep) in episodes):
                        errors.append('invalid or duplicate explicit episode mapping')
                        break
                    episodes.add((season, ep))
                titles.append({'index': value['source_id'], 'source_filename': None,
                    'duration_seconds': None, 'size_bytes': None, 'chapter_count': None,
                    'segment_count': None, 'segment_map': None,
                    'title_type': 'Episode' if facts['media_type'] == 'tv' else 'MainMovie',
                    'season': season if facts['media_type'] == 'tv' else None,
                    'episode': ep if facts['media_type'] == 'tv' else None,
                    'match_confidence': value.get('confidence'), 'match_source': 'uarm-masterlist',
                    'edition': facts.get('edition'), 'extra_description': None})
        if (isinstance(digest, str) and re.fullmatch('[0-9a-fA-F]{32}', digest) and
                reference.get('content_hash_origin') == 'makemkv-scan'):
            fingerprint = digest.upper()
            previous = seen.get(fingerprint)
            identity = (facts.get('media_type'), facts.get('series') or facts.get('title'),
                        facts.get('season'), facts.get('disc'), tuple((t['index'], t['episode']) for t in titles))
            if previous is not None:
                errors.append('duplicate ContentHash' if previous == identity else 'conflicting ContentHash identities')
            else:
                seen[fingerprint] = identity
        payload = None
        if not errors:
            payload = {'engram_version': 'uarm-handoff; not an Engram-generated export',
                'export_version': '1.1', 'exported_at': datetime.now(timezone.utc).isoformat(),
                'contribution_tier': None,
                'disc': {'content_hash': digest.upper(), 'volume_label': reference.get('verified_volume_label'),
                         'content_type': facts['media_type'], 'disc_number': facts.get('disc'),
                         'release_id': None},
                'identification': {'tmdb_id': None, 'detected_title': facts.get('series') or facts.get('title'),
                                   'detected_season': facts.get('season'), 'classification_source': 'uarm-masterlist',
                                   'classification_confidence': None},
                'titles': titles, 'upc': None, 'asin': None, 'release_date': None,
                'images': [], 'scan_log': None}
        rows.append({'reference_id': reference.get('id'), 'trusted': reference.get('trusted') is True,
                     'aliases': reference.get('aliases', []), 'provenance': reference.get('provenance'),
                     'errors': errors, 'disc_data': payload})
    return {'format': 'uarm-thediscdb-handoff-v1', 'supported_engram_write_api': False,
            'submission': 'disabled; local export only', 'records': rows}
