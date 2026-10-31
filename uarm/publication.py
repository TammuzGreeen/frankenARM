"""Conservative video identity proposals. Never make source IDs from artwork alone."""
from .vision import compatible


def video_assignments(category, selected, observations, *, explicit=None):
    """Return source-bound facts only when two distinct successful locals agree.

    A missing, failed or duplicate provider is not a second vote. Explicit
    associations may resolve TV source order but cannot override a disagreement
    between the independent observations.
    """
    if category not in ('movie', 'tv') or not isinstance(observations, list) or len(observations) != 2:
        return {}
    a, b = observations
    if (not all(isinstance(o, dict) and isinstance(o.get('fields'), dict) and
                isinstance(o.get('model'), str) and o['model'] and not o.get('error')
                for o in observations) or a['model'] == b['model']):
        return {}
    first, second = a['fields'], b['fields']
    if any(o.get('category') != category for o in (first, second)):
        return {}
    sources = sorted(selected)
    if not sources or len(sources) != len(set(sources)):
        return {}
    required = ('title',) if category == 'movie' else ('series', 'season', 'episodes')
    if any(not first.get(field) or not second.get(field) or
           not compatible(field, first[field], second[field]) for field in required):
        return {}
    for field in ('title',) if category == 'movie' else ('series',):
        if str(first[field]).strip().casefold() != str(second[field]).strip().casefold():
            return {}  # Broad/franchise matches are insufficient for auto release.
    if first.get('edition') != second.get('edition'):
        return {}
    version = {'version': first['edition']} if first.get('edition') else {}
    if category == 'movie':
        if len(sources) != 1:
            return {}
        return {sources[0]: {'title': first['title'], 'source_id': sources[0], **version}}
    episodes = first['episodes']
    if (not isinstance(episodes, list) or episodes != second['episodes'] or
            any(type(n) is not int or n < 1 for n in episodes) or
            len(episodes) != len(sources) or len(set(episodes)) != len(episodes) or
            type(first['season']) is not int or first['season'] < 1):
        return {}
    if explicit is None:
        mapping = dict(zip(sources, sorted(episodes)))
    else:
        if set(explicit) != set(sources) or sorted(explicit.values()) != sorted(episodes):
            return {}
        mapping = explicit
    return {source: {'series': first['series'], 'season': first['season'],
                     'episode': mapping[source], 'source_id': source, **version}
            for source in sources}
