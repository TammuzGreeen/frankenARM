"""Bounded, descriptive Recognition Helper references; no implicit release approval."""
import json
import re
import unicodedata
from pathlib import Path

ALIASES = json.loads(Path(__file__).with_name('identity_aliases.json').read_text())


def normalize(value):
    text = unicodedata.normalize('NFKD', str(value)).casefold()
    return re.sub(r'[^\w]+', ' ', text).strip()


def expand(data, source):
    if not isinstance(data, dict):
        raise ValueError('masterlist must be an object')
    if 'facts' in data:
        return [{**data, 'id': str(data.get('id', source)), 'file': source}]
    if 'discs' not in data or not isinstance(data['discs'], list):
        return [{**data, 'file': source}]
    if len(data['discs']) > 100:
        raise ValueError('too many masterlist discs')
    result = []
    for disc in data['discs']:
        if not isinstance(disc, dict):
            raise ValueError('invalid masterlist disc')
        episodes = disc.get('episodes', [])
        if not isinstance(episodes, list):
            raise ValueError('invalid masterlist episodes')
        facts = {key: data[key] for key in ('series', 'season', 'edition', 'series_year', 'title')
                 if data.get(key) is not None}
        facts['media_type'] = 'tv' if facts.get('series') else 'movie'
        if disc.get('number') is not None:
            facts['disc'] = disc['number']
        facts['episodes'] = [ep['number'] for ep in episodes
                             if isinstance(ep, dict) and type(ep.get('number')) is int]
        result.append({'id': str(data.get('id', source)) + '/' + str(disc.get('id', disc.get('number', 'partial'))),
                       'facts': facts, 'aliases': data.get('title_aliases', []),
                       'episode_names': {str(ep['number']): ep['title'] for ep in episodes
                                         if isinstance(ep, dict) and type(ep.get('number')) is int
                                         and isinstance(ep.get('title'), str)},
                       'expected_count': len(episodes), 'sources': disc.get('sources', {}),
                       'provenance': data.get('provenance', []), 'file': source,
                       'legacy_approved': data.get('approved'),
                       'unresolved': disc.get('unresolved', [])})
    return result


def load(folder):
    root = Path(folder)
    if not root.is_dir() or root.is_symlink():
        return []
    files = sorted(path for path in root.iterdir() if path.suffix.lower() in ('.json', '.yaml', '.yml'))
    if len(files) > 100:
        raise ValueError('too many masterlists')
    result = []
    for path in files:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError('unsafe masterlist file')
        if path.suffix.lower() == '.json':
            content = json.loads(path.read_text())
        else:
            try:
                import yaml
            except ImportError as exc:
                raise ValueError('PyYAML required to import YAML masterlists') from exc
            content = yaml.safe_load(path.read_text())
        result.extend(expand(content, path.name))
    return result


def compare(reference, observations):
    """Descriptive match only: broad franchise ≠ independent series proof."""
    facts = reference.get('facts', {})
    if not isinstance(facts, dict):
        return {'status': 'invalid'}
    canonical = facts.get('series') or facts.get('title')
    if not isinstance(canonical, str) or not canonical.strip():
        return {'status': 'unmatched', 'reason': 'reference lacks canonical identity'}
    aliases = reference.get('aliases', [])
    if not isinstance(aliases, list):
        aliases = []
    names = {normalize(canonical)} | {normalize(a) for a in aliases if isinstance(a, str)}
    names.update(a for a, target in ALIASES['aliases'].items() if target == normalize(canonical))
    support, conflicts, broad = [], [], []
    for observation in observations if isinstance(observations, (list, tuple)) else []:
        fields = observation.get('fields') if isinstance(observation, dict) else None
        if not isinstance(fields, dict) or observation.get('error'):
            continue
        observed = fields.get('series') if facts.get('media_type') == 'tv' else fields.get('title')
        name = normalize(observed) if isinstance(observed, str) else ''
        if name in ALIASES['broad_identities'] and normalize(canonical) in ALIASES['broad_identities'][name]:
            broad.append(observation.get('model'))
        elif name in names and name == normalize(canonical):
            support.append(observation.get('model'))
        elif name in names:
            support.append(observation.get('model'))
        elif name:
            conflicts.append({'model': observation.get('model'), 'field': 'identity'})
        for key in ('season', 'disc'):
            if fields.get(key) is not None and facts.get(key) is not None and fields[key] != facts[key]:
                conflicts.append({'model': observation.get('model'), 'field': key})
    if conflicts:
        return {'status': 'conflict', 'conflicts': conflicts, 'support': support}
    if not support:
        return {'status': 'unmatched', 'broad_franchise_claims': broad}
    return {'status': 'compatible', 'support': support, 'broad_franchise_claims': broad,
            'canonical': canonical, 'reference_id': reference.get('id'),
            'confidence': 'descriptive only; provenance and exact source mapping unverified'}
