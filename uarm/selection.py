"""Conservative technical source decisions, not editorial identity."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    kind: str
    selected: tuple[int, ...]
    deferred: tuple[int, ...]
    skipped: tuple[int, ...]
    reason: str
    evidence: tuple[dict, ...] = ()


def select(titles, kind='unknown', movie_min=600, tv_min=900):
    if kind not in ('unknown', 'movie', 'tv'):
        raise ValueError('invalid video category')
    rows = sorted(titles, key=lambda t: t.source_id)
    if len({t.source_id for t in rows}) != len(rows):
        raise ValueError('duplicate source IDs')
    # Segment IDs do not include clip in/out points or alternate angle clips.
    # Equal coarse inventories are candidates, NOT proof of identical video.
    duplicate = set()
    unique = [t for t in rows if t.source_id not in duplicate]
    candidates = [t for t in unique if tv_min <= t.duration <= 4500]
    clusters = [[t for t in candidates if seed.duration <= t.duration <= seed.duration * 1.2]
                for seed in candidates]
    cluster = max(clusters, key=len, default=[])
    independent = bool(cluster) and all(t.segments for t in cluster) and all(
        not set(a.segments) & set(b.segments)
        for i, a in enumerate(cluster) for b in cluster[i+1:])
    overlap = any(set(a.segments) & set(b.segments)
                  for i, a in enumerate(cluster) for b in cluster[i+1:])
    strong_tv = len(cluster) >= 3 and not overlap and (independent or len(cluster) >= 4)
    combined = set()
    possible = set()
    # Inspect long-form programmes as well: Borgia-style 80+ minute episodes
    # cannot be excluded merely because they exceed the ordinary TV window.
    # Only an exact, disjoint segment union establishes the compilation.
    for long in unique:
        if long.duration <= 4500 or not long.segments:
            continue
        parts = [t for t in unique if t is not long and tv_min <= t.duration < long.duration * .6
                 and t.segments and set(t.segments).issubset(long.segments)]
        if len(parts) < 3 or len({segment for t in parts for segment in t.segments}) != sum(len(t.segments) for t in parts):
            continue
        if abs(sum(t.duration for t in parts) - long.duration) > max(5, long.duration * .02):
            continue
        chapters_match = (long.chapters is not None and all(t.chapters is not None for t in parts)
                          and long.chapters == sum(t.chapters for t in parts))
        distinct_playlist = not long.playlist or all(t.playlist != long.playlist for t in parts)
        if (set(long.segments) == set().union(*(set(t.segments) for t in parts))
                and chapters_match and distinct_playlist):
            combined.add(long.source_id)
            # Explicitly established individual programme sources, even with a
            # misleading movie label. No episode identities are inferred.
            if not cluster or len(parts) > len(cluster):
                cluster = parts
                strong_tv = True
                independent = True
        else:
            possible.add(long.source_id)
    for t in unique:
        if t in cluster or len(cluster) < 3:
            continue
        if abs(t.duration - sum(c.duration for c in cluster)) <= max(5, sum(c.duration for c in cluster) * .02):
            union = set().union(*(set(c.segments) for c in cluster))
            if independent and t.segments and set(t.segments) == union:
                combined.add(t.source_id)
            else:
                # Duration/chapter agreement alone does not prove a segment union.
                possible.add(t.source_id)
    if kind == 'unknown' and strong_tv and not possible and not any(
            t.duration > max(c.duration for c in cluster) * 1.5 and t.source_id not in combined
            for t in unique if t not in cluster):
        kind = 'tv'
    eligible = [t for t in unique if t.source_id not in combined]
    competing_long = bool(cluster) and any(t not in cluster and t.source_id not in combined and
        t.duration > max(c.duration for c in cluster) * 1.5 for t in unique)
    selected = []
    reason = ''
    if strong_tv and combined and not possible and len(cluster) >= 3:
        selected = [t.source_id for t in cluster if t.duration >= tv_min]
        reason = 'disjoint episode segments and chapter/duration sum establish combined Play All; identities pending'
    elif strong_tv and not possible and not competing_long and len(cluster) >= 4:
        selected = [t.source_id for t in cluster if t.duration >= tv_min]
        reason = 'four or more distinct similarly sized programme titles; movie hint cannot suppress technical cluster'
    elif kind == 'tv' and strong_tv and not possible:
        # Only freeze a cluster when technical evidence distinguishes its combined title.
        selected = [t.source_id for t in cluster if t.duration >= tv_min]
        reason = 'independent episode-duration cluster; identity and episode mapping still pending'
    elif kind == 'movie' or kind == 'unknown':
        features = sorted((t for t in eligible if t.duration >= movie_min), key=lambda t: -t.duration)
        # Several programme-length sources plus a much longer combined title is
        # not a clear movie, even if the episodes exceed the normal TV window.
        programme_peers = [t for t in features if t is not features[0] and
                           t.duration >= tv_min and t.duration <= features[0].duration * .8]
        resembles_combined = len(programme_peers) >= 3 and abs(
            sum(t.duration for t in programme_peers) - features[0].duration
        ) <= max(5, features[0].duration * .02)
        if features and not cluster and not possible and not resembles_combined and (len(features) == 1 or all(
                t.duration < features[0].duration * .5 and features[0].duration - t.duration >= 600
                for t in features[1:])):
            selected = [features[0].source_id]
            reason = 'one dominant feature; alternative cuts require review'
    angle_groups = {}
    for title in rows:
        if title.playlist and title.angle is not None:
            angle_groups.setdefault(title.playlist, []).append(title)
    alternatives = [t for group in angle_groups.values()
                    if len({p.angle for p in group}) > 1 for t in group
                    if t.duration >= movie_min]
    if alternatives:
        selected = sorted(set(selected) | {t.source_id for t in alternatives})
        reason = 'explicit playlist angles retained independently; version labels and episode mapping require evidence'
    if not selected:
        reason = 'ambiguous source structure: wait for additional evidence, not arbitrary selection'
    skipped = duplicate | combined
    details = tuple({'source_id': t.source_id,
        'status': 'selected' if t.source_id in selected else 'excluded' if t.source_id in skipped else 'deferred',
        'reason': ('duplicate segment/stream source' if t.source_id in duplicate else
                   'established combined Play All by disjoint segment union and chapter/duration sum'
                   if t.source_id in combined else 'possible compilation; relationship not established'
                   if t.source_id in possible else reason if t.source_id in selected else
                   'technical candidate unresolved; retain for review'),
        'duration': t.duration, 'playlist': t.playlist, 'segments': t.segments,
        'chapters': t.chapters, 'streams': t.streams, 'angle': t.angle,
        'presentation_ambiguous':t.presentation_ambiguous} for t in rows)
    return Plan(kind, tuple(sorted(selected)), tuple(t.source_id for t in rows
                 if t.source_id not in skipped and t.source_id not in selected),
                 tuple(sorted(skipped)), reason, details)
