"""Keep one spelling per library name across releases.

Only release *paths* are affected; the audited identity facts stay as entered.
Names pinned in library_names.json win over release history, which wins over
the entered spelling. History comes from this UARM database only: folders made
by other tools on the NAS are invisible here and need a pinned entry.
"""
import json
import re
import unicodedata
from pathlib import Path, PurePosixPath

from .workflow import edition, safe_name

PINNED = Path(__file__).with_name('library_names.json')
FOLDERS = {'movie': 'movies', 'tv': 'tv', 'music': 'music', 'audiobook': 'audiobooks'}


def _key(name):
    """Comparison key ignoring case and punctuation."""
    text = unicodedata.normalize('NFKC', name).casefold()
    return ' '.join(''.join(' ' if unicodedata.category(c)[0] in 'PZ' else c
                            for c in text).split())


def _modern(name):
    """Older releases turned ': ' into two spaces; read that as the current ' - '."""
    return re.sub(r' {2,}', ' - ', name)


def _names(category, path):
    """The identity names a released path was built from, or {} if not that layout."""
    parts = list(PurePosixPath(path).parts)
    folder = FOLDERS[category]
    if folder not in parts or 'released-simulated' in parts:
        return {}
    parts = parts[len(parts) - parts[::-1].index(folder):]
    if parts and re.fullmatch(r'\d{4}-\d{2}-\d{2}', parts[0]) and len(parts) > 2:
        parts = parts[1:]  # dated layout used before the 1.1 layout change
    if len(parts) < 2:
        return {}
    dirs, stem = parts[:-1], PurePosixPath(parts[-1]).stem
    names, version = {}, None
    if category == 'tv' and len(dirs) == 2:
        names['series'] = dirs[0]
        match = re.search(r' - S\d{2,}E\d{2,} - (.+)$', stem)
        version = match and match[1]
    elif category == 'movie' and len(dirs) == 1:
        names['title'] = dirs[0]
        if stem.startswith(dirs[0] + ' - '):
            version = stem[len(dirs[0]) + 3:]
    elif category == 'music' and len(dirs) == 2:
        names['artist'], names['album'] = dirs
    elif category == 'audiobook':
        if re.fullmatch(r'Disc \d{2,}', dirs[-1]):
            dirs = dirs[:-1]
        if len(dirs) in (1, 2):
            names['book'] = dirs[-1]
            if len(dirs) == 2:
                names['author'] = dirs[0]
    if version:
        names['version'] = version
    return {field: _modern(value) for field, value in names.items()}


def established(store, category, facts):
    """Return a copy of facts using the spellings already present in the library."""
    if category not in FOLDERS:
        return facts
    history = [_names(category, row[0]) for row in store.db.execute(
        'SELECT released_path FROM sources WHERE released_path IS NOT NULL ORDER BY rowid')]
    pinned = json.loads(PINNED.read_text(encoding='utf-8'))
    result = dict(facts)

    def reuse(field, within=()):
        value = edition(result) if field == 'version' else result.get(field)
        if not isinstance(value, str) or not value.strip():
            return
        wanted = _key(safe_name(value))
        candidates = list(pinned.get(field, ()))
        candidates += [names[field] for names in history if field in names and
                       all(_key(names.get(parent, '')) == _key(safe_name(result[parent]))
                           for parent in within)]
        result[field] = next((name for name in candidates if wanted and _key(name) == wanted), value)

    if category == 'tv':
        reuse('series')
        reuse('version', within=('series',))
    elif category == 'movie':
        reuse('title')
        reuse('version', within=('title',))
    elif category == 'music':
        reuse('artist')
        reuse('album', within=('artist',))
    else:
        reuse('author')
        reuse('book')
    return result
