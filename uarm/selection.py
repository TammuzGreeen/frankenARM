"""Conservative technical source decisions, not editorial identity."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    kind: str
    selected: tuple[int, ...]
    deferred: tuple[int, ...]
    skipped: tuple[int, ...]
    reason: str


def select(titles, kind='unknown', movie_min=600, tv_min=900):
    if kind not in ('unknown', 'movie', 'tv'):
        raise ValueError('invalid video category')
    rows = sorted(titles, key=lambda t: t.source_id)
    if len({t.source_id for t in rows}) != len(rows):
        raise ValueError('duplicate source IDs')
    duplicate = set()
    for i, title in enumerate(rows):
        if title.segments and any(title.segments == peer.segments and
              abs(title.duration - peer.duration) <= 2 and title.streams == peer.streams
              for peer in rows[:i]):
            duplicate.add(title.source_id)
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
    selected = []
    reason = ''
    if kind == 'tv' and strong_tv and not possible:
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
    if not selected:
        reason = 'ambiguous source structure: wait for additional evidence, not arbitrary selection'
    skipped = duplicate | combined
    return Plan(kind, tuple(sorted(selected)), tuple(t.source_id for t in rows
                if t.source_id not in skipped and t.source_id not in selected),
                tuple(sorted(skipped)), reason)
