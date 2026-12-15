"""Descriptive catalogue naming preview, never a scanned-source assignment."""
import unicodedata
from pathlib import PurePosixPath

from .workflow import safe_name


def _text(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 200 or
            any(unicodedata.category(c).startswith('C') for c in value)):
        raise ValueError('invalid catalogue naming text')
    return value.strip()


def preview(reference):
    """Return display-only names; do not write files or populate release facts.

    Catalogue position is not episode number. Version text describes an edit,
    not a VFX variant. Deliberately accept no source, episode or VFX fields.
    """
    disc = reference.get('descriptive_disc') or {}
    if not isinstance(disc, dict):
        raise ValueError('invalid catalogue disc')
    if not disc.get('canonical_name'):
        return []
    canonical = _text(disc['canonical_name'])
    items = disc.get('catalogue_items')
    if items is None:
        contents = disc.get('catalogue_contents', [])
        if not isinstance(contents, list) or len(contents) > 100:
            raise ValueError('invalid catalogue contents')
        items = [{'kind': disc.get('catalogue_contents_kind', 'unclassified'), 'title': title}
                 for title in contents]
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError('invalid catalogue items')
    result, seen = [], set()
    for item in items:
        if (not isinstance(item, dict) or set(item) - {'kind', 'title', 'version_text', 'origin_series'} or
                item.get('kind') not in ('episode', 'Extras', 'unclassified')):
            raise ValueError('catalogue naming cannot accept source, episode or VFX assignments')
        title = _text(item.get('title'))
        version_text = _text(item['version_text']) if 'version_text' in item else ''
        origin = _text(item['origin_series']) if 'origin_series' in item else ''
        suffix = ' (' + version_text + ')' if version_text else ''
        name = safe_name(canonical + ' - ' + title + suffix) + '.mkv'
        folder = {'Extras': 'Extras', 'episode': 'Episodes', 'unclassified': 'Unclassified'}[item['kind']]
        proposed = str(PurePosixPath(folder) / name)
        if proposed.casefold() in seen:
            raise ValueError('catalogue preview name collision')
        seen.add(proposed.casefold())
        result.append({'kind': item['kind'], 'title': title, 'version_text': version_text,
                       'origin_series': origin, 'preview_name': proposed,
                       'authoritative': False})
    return result
