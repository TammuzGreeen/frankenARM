"""What recorded Engram results establish, per source (AILA-396).

Engram compares a ripped file's dialogue against external reference subtitles.
A strong, episode-specific match is genuine content evidence for the series,
season and episode of that file, and may set the file-to-episode mapping
without an operator click. A weak match stays a suggestion: it may support an
identity but is never promoted to an authoritative mapping. Engram never
establishes a disc number, and never publishes anything.

Two recorders exist: the automatic per-source import in the publication
assessment (``engram_source_<sid>``) and the operator's "Verify with Engram"
(``engram_verification``). Both are read here; nothing is invented.
"""

# Fraction of sampled chunks that must vote for the matched episode.
VOTE_MAJORITY = 0.6
EPISODE_SPECIFIC = ('engram', 'subtitle', 'subtitle-match', 'audio', 'audio-fingerprint')


def _code(season, episode):
    return f'S{season}E{episode}'


def _competitors(match):
    """Runner-up episodes other than the matched one (Engram lists the winner too)."""
    own = _code(match.get('season'), match.get('episode'))
    others = []
    for item in (match.get('details') or {}).get('runner_ups') or []:
        text = str(item).upper().replace('S0', 'S').replace('E0', 'E')
        if text and text != own.upper():
            others.append(item)
    return others


def strength(match, threshold):
    """Return ('strong'|'weak'|'none', reasons) for one matched Engram result."""
    if not isinstance(match, dict) or match.get('status') != 'matched':
        return 'none', ['no Engram episode match']
    reasons = []
    confidence = match.get('confidence')
    if not isinstance(confidence, (int, float)) or confidence < threshold:
        reasons.append(f'confidence {confidence} below {threshold}')
    details = match.get('details') or {}
    votes, target = details.get('vote_count'), details.get('target_votes')
    if not (type(votes) is int and type(target) is int and target > 0 and votes / target >= VOTE_MAJORITY):
        reasons.append(f'chunk votes {votes}/{target} are not a clear majority')
    if _competitors(match):
        reasons.append('competing episode candidates: ' + ', '.join(map(str, _competitors(match))))
    if not (type(details.get('reference_count')) is int and details['reference_count'] > 0):
        reasons.append('no external reference subtitles')
    if str(match.get('match_source') or '').lower() not in EPISODE_SPECIFIC:
        reasons.append(f'match source {match.get("match_source")!r} is not episode-specific')
    if type(match.get('season')) is not int or type(match.get('episode')) is not int:
        reasons.append('no season/episode in the match')
    return ('weak' if reasons else 'strong'), reasons


def _from_auto(result, source_id):
    if not isinstance(result, dict):
        return None
    if isinstance(result.get('sources'), list):
        # "Verify with Engram" stores its per-playlist row under the same key.
        if result.get('source_id') == source_id or source_id in result['sources']:
            return {**result, 'origin': 'operator-requested verification'}
        return None
    entry = (result.get('sources') or {}).get(str(source_id))
    if not isinstance(entry, dict):
        return None
    match = entry.get('match')
    if isinstance(match, dict):
        return {**match, 'origin': 'automatic', 'job_id': result.get('job_id')}
    facts, support = entry.get('facts') or {}, entry.get('support') or {}
    if not entry.get('source_mapping_verified'):
        return None
    # Pre-AILA-396 automatic records carry no chunk votes: at most weak.
    return {'status': 'matched', 'origin': 'automatic', 'job_id': result.get('job_id'),
            'tmdb_name': facts.get('series'), 'season': facts.get('season'),
            'episode': facts.get('episode'), 'confidence': support.get('confidence'),
            'match_source': support.get('kind'), 'details': {}}


def _from_verification(record, source_id):
    for row in (record or {}).get('playlists') or []:
        if not isinstance(row, dict):
            continue
        if row.get('source_id') == source_id or source_id in (row.get('sources') or []):
            return {**row, 'origin': 'operator-requested verification'}
    return None


def matches(scope, source_id, automatic=None):
    """All recorded Engram results that cover this source (newest automatic first)."""
    found = []
    for candidate in (_from_auto(automatic, source_id),
                      _from_auto(scope.get(f'engram_source_{source_id}'), source_id),
                      _from_verification(scope.get('engram_verification'), source_id)):
        if candidate and candidate not in found:
            found.append(candidate)
    return found


def evaluate(scope, source_id, threshold, automatic=None, *, category='tv'):
    """Summarise what Engram establishes for one source.

    Returns ``{'identity': {...facts with tier}, 'mapping': episode|None,
    'proposal': episode|None, 'role': 'identity'|'mapping'|'both'|None, ...}``.
    """
    rows = matches(scope, source_id, automatic)
    matched = [m for m in rows if m.get('status') == 'matched']
    summary = {'source_id': source_id, 'results': rows, 'identity': {}, 'mapping': None,
               'proposal': None, 'role': None, 'strength': 'none', 'reasons': []}
    if not matched:
        summary['reasons'] = ['no recorded Engram match']
        return summary
    episodes = {(m.get('season'), m.get('episode')) for m in matched}
    graded = [(m, *strength(m, threshold)) for m in matched]
    best = max(graded, key=lambda g: (g[1] == 'strong', g[0].get('confidence') or 0))
    match, grade, reasons = best
    if len(episodes) > 1:
        grade, reasons = 'weak', reasons + ['recorded Engram results disagree for this source']
    summary.update(strength=grade, reasons=reasons, match=match,
                   confidence=match.get('confidence'), details=match.get('details') or {},
                   competitors=_competitors(match))
    tier = 2 if grade == 'strong' else 1
    series = match.get('tmdb_name') or match.get('detected_title')
    if category == 'tv':
        if series:
            summary['identity']['series'] = {'value': series, 'tier': tier}
        if type(match.get('season')) is int:
            summary['identity']['season'] = {'value': match['season'], 'tier': tier}
        if type(match.get('episode')) is int:
            summary['identity']['episodes'] = {'value': [match['episode']], 'tier': tier}
        if grade == 'strong':
            summary['mapping'] = match['episode']
        else:
            summary['proposal'] = match.get('episode')
    elif series:
        # A film match names a title only; it is never content-proven here.
        summary['identity']['title'] = {'value': series, 'tier': 1}
    summary['role'] = ('both' if summary['mapping'] is not None and summary['identity'] else
                       'identity' if summary['identity'] else None)
    return summary


def ambiguous_mappings(evaluations, playlists):
    """Sources whose accepted episode is also claimed by a different playlist."""
    owner, clash = {}, set()
    for sid, item in evaluations.items():
        episode = item.get('mapping')
        if episode is None:
            continue
        playlist = playlists.get(sid, sid)
        for other_sid, (other_episode, other_playlist) in owner.items():
            if other_episode == episode and other_playlist != playlist:
                clash.update((sid, other_sid))
        owner[sid] = (episode, playlist)
    return clash
