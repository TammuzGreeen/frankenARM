"""Operator-confirmed disc contents: a proposal from a catalogue, never an automatic mapping.

A proposal pairs each main playlist (one episode; its angles are version
variants of that playlist, not separate episodes) with the catalogue's explicit
playlist map, or its episode order as a labelled guess. Nothing is recorded
until the operator confirms or corrects it. The confirmation is a
human statement; it does not publish, bypass technical checks or create a
presentation-manifest authority.

Proposal sources are plain functions ``(disc, references) -> [entry, ...]``
listed in PROVIDERS. A future reference-file importer only has to add one.
Exactly one matching entry gives an episode proposal (one click to confirm);
specials without a unique source reference remain unassigned. None or several
matching entries leave the manual path.

A reference may declare ``descriptive_disc.angle_versions`` (for example
``["enhanced", "original"]``): the label of the first, second, ... angle of
every playlist. Without it every angle stays "unverified".
``descriptive_disc.playlist_map`` maps playlist filenames to integer episode
numbers in ``episode_names``. Only a complete, one-to-one map is used; otherwise
the positional proposal remains explicitly labelled as a guess.
An Extras catalogue item may name a ``playlist``. Only a unique scanned match
is preselected; a name or runtime alone never identifies the special's source.
"""
import json
import re
from datetime import datetime, timezone

from .catalogue_search import compatible, text

MIN_SECONDS, MAX_SECONDS = 900, 7200
VERSIONS = ('unverified', 'enhanced', 'original')
MAX_ROWS = 100


def seconds(value):
    match = re.fullmatch(r'(\d+):([0-5]\d):([0-5]\d)', value) if isinstance(value, str) else None
    return int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]) if match else None


def playlists(evidence, *, main_only=True):
    """Scanned titles grouped by playlist; main-length only unless requested."""
    archive = evidence.get('video_metadata_observations') or {}
    groups = {}
    for title in (archive.get('scan') or {}).get('titles') or []:
        attributes = title.get('attributes') or {}
        length = seconds(attributes.get('9'))
        if (length is None or length <= 0 or
                (main_only and not MIN_SECONDS <= length <= MAX_SECONDS) or
                type(title.get('source_id')) is not int):
            continue
        key = attributes.get('16') or f"title-{title['source_id']}"
        group = groups.setdefault(key, {'playlist': text(key), 'duration_seconds': length, 'sources': []})
        group['sources'].append(title['source_id'])
    rows = sorted(groups.values(), key=lambda g: min(g['sources']))
    for row in rows:
        row['sources'].sort()
    return rows[:MAX_ROWS]


def disc_identity(evidence, typed=None):
    """What disc this is: operator-typed values beat the label, which beats vision."""
    parsed = (evidence.get('video_catalogue_search') or {}).get('parsed') or {}
    saved = (evidence.get('operator_findings') or {}).get('facts') or {}
    result = {'series': parsed.get('identity'), 'season': parsed.get('season'), 'disc': parsed.get('disc')}
    for layer in (saved, typed or {}):
        for key in result:
            if layer.get(key) not in (None, ''):
                result[key] = layer[key]
    return result


def from_masterlist(disc, references):
    """Episode order from local references' disc contents (descriptive, not authoritative)."""
    entries = []
    for ref in references:
        facts = ref.get('facts') or {}
        if (not isinstance(disc.get('series'), str) or not facts.get('series') or
                not compatible(disc['series'], facts['series']) or
                facts.get('season') != disc.get('season') or facts.get('disc') != disc.get('disc')):
            continue
        descriptive = ref.get('descriptive_disc') or {}
        names = ref.get('episode_names') or {}
        episodes = [{'position': i, 'number': int(n), 'title': text(t)}
                    for i, (n, t) in enumerate(sorted(names.items(), key=lambda kv: int(kv[0])), 1)]
        items = descriptive.get('catalogue_items') or [
            {'kind': descriptive.get('catalogue_contents_kind', 'unclassified'), 'title': t}
            for t in descriptive.get('catalogue_contents') or []]
        items = [item for item in items if isinstance(item, dict)]
        if not episodes:
            episodes = [{'position': i, 'number': None, 'title': text(item.get('title'))}
                        for i, item in enumerate(
                            (item for item in items if item.get('kind') in ('episode', 'unclassified')), 1)]
        if episodes:
            origin = ref.get('reference_origin') if isinstance(ref.get('reference_origin'), dict) else {}
            labels = descriptive.get('angle_versions')
            entries.append({'reference_id': text(ref.get('id')), 'file': text(ref.get('file')),
                'kind': text(origin.get('kind')) or 'local-reference', 'url': text(origin.get('url')),
                'episodes': episodes[:MAX_ROWS], 'playlist_map': descriptive.get('playlist_map'),
                 'extras': [text(item.get('title')) for item in items if item.get('kind') == 'Extras'][:MAX_ROWS],
                 'extra_items': [item for item in items if item.get('kind') == 'Extras'][:MAX_ROWS],
                'angle_versions': [v for v in labels if v in VERSIONS] if isinstance(labels, list) and
                                  all(v in VERSIONS for v in labels) else []})
    return entries


PROVIDERS = (from_masterlist,)


def propose(evidence, references=(), typed=None):
    disc = disc_identity(evidence, typed)
    lists = playlists(evidence)
    scanned = playlists(evidence, main_only=False)
    result = {'schema': 1, 'authoritative': False, 'disc': disc, 'playlists': lists,
              'scanned_playlists': scanned, 'extra_rows': [],
              'versions': list(VERSIONS), 'rows': [], 'source': None,
              'confirmed': evidence.get('operator_mapping')}
    if not (isinstance(disc['series'], str) and type(disc['season']) is int and type(disc['disc']) is int):
        return {**result, 'status': 'disc_unknown',
                'note': 'Type the series, season and disc to look up the disc contents.'}
    entries = [e for provider in PROVIDERS for e in provider(disc, list(references)[:10000])]
    if not entries:
        return {**result, 'status': 'no_reference',
                'note': 'No catalogue lists this disc; assign the playlists by hand.'}
    if len(entries) > 1:
        return {**result, 'status': 'ambiguous_reference', 'candidates': [
                    {k: e[k] for k in ('reference_id', 'file', 'kind')} for e in entries[:10]],
                'note': f'{len(entries)} catalogue entries match this disc; nothing is prefilled.'}
    entry = entries[0]
    result['source'] = {k: entry[k] for k in ('reference_id', 'file', 'kind', 'url')}
    result['episodes'], result['extras'] = entry['episodes'], entry['extras']
    for item in entry['extra_items']:
        matches = [p for p in scanned if p['playlist'] == item.get('playlist')]
        unique = (len(matches) == 1 and len(matches[0]['sources']) == 1 and
                  sum(i.get('playlist') == item.get('playlist') for i in entry['extra_items']) == 1)
        result['extra_rows'].append({'title': text(item.get('title')), 'kind': 'extra',
                                     'sources': matches[0]['sources'] if unique else []})
    if len(lists) != len(entry['episodes']):
        return {**result, 'status': 'count_mismatch',
                'note': f"{len(lists)} main playlists but the catalogue lists {len(entry['episodes'])} "
                        'items; assign by hand.'}
    def angles(sources):
        return {str(source): (entry['angle_versions'][i] if i < len(entry['angle_versions']) else 'unverified')
                for i, source in enumerate(sources)}
    playlist_map = entry.get('playlist_map')
    episodes_by_number = {e['number']: e for e in entry['episodes'] if e['number'] is not None}
    mapped_numbers = ([playlist_map.get(p['playlist']) for p in lists]
                      if isinstance(playlist_map, dict) else [])
    complete_map = (bool(lists) and len(mapped_numbers) == len(lists) and
                    all(type(n) is int and n in episodes_by_number for n in mapped_numbers) and
                    len(set(mapped_numbers)) == len(lists))
    ordered = ([episodes_by_number[n] for n in mapped_numbers] if complete_map else entry['episodes'])
    result['order_basis'] = 'reference_map' if complete_map else 'positional_guess'
    result['rows'] = [{'playlist': p['playlist'], 'sources': p['sources'],
                       'duration_seconds': p['duration_seconds'], 'position': e['position'],
                        'number': e['number'], 'title': e['title'], 'versions': angles(p['sources']),
                        'field_sources': {'number': 'Masterlist', 'title': 'Masterlist',
                                          'versions': 'Masterlist' if entry['angle_versions'] else None}}
                      for p, e in zip(lists, ordered)]
    return {**result, 'status': 'proposed',
            'note': ('Playlist assignments follow the reference map. '
                     if complete_map else
                     'Playlist order is a guess: no complete valid reference map is available; '
                     'runtimes may not match the catalogue. ') +
                    'Check every row against the disc before confirming.' +
                    (' Angle labels follow the reference\'s angle rule; no footage was compared.'
                     if entry['angle_versions'] else '')}


def confirm(store, cycle, body, references=(), *, actor):
    """Save the operator's disc identity and per-playlist assignment in one action."""
    from .findings import correct
    row = store.cycle(cycle) if isinstance(cycle, str) else None
    if not row:
        raise ValueError('cycle not found')
    evidence = json.loads(row['evidence'])
    if evidence.get('simulated') is not False or evidence.get('execution_mode') == 'benchmark':
        raise ValueError('real detained cycle required')
    if not isinstance(body, dict) or set(body) - {'series', 'season', 'disc', 'assignments', 'override_engram'}:
        raise ValueError('series, season, disc and assignments only')
    override = body.get('override_engram', False)
    if type(override) is not bool:
        raise ValueError('override_engram must be true or false')
    disc = {key: body.get(key) for key in ('series', 'season', 'disc')}
    if (not isinstance(disc['series'], str) or not disc['series'].strip() or len(disc['series']) > 200 or
            any(type(disc[k]) is not int or not 1 <= disc[k] <= 99 for k in ('season', 'disc'))):
        raise ValueError('series, season and disc are required')
    disc['series'] = disc['series'].strip()
    known = {tuple(g['sources']): g for g in playlists(evidence, main_only=False)}
    main = {tuple(g['sources']) for g in playlists(evidence)}
    assignments = body.get('assignments')
    if not isinstance(assignments, list) or not 0 < len(assignments) <= MAX_ROWS:
        raise ValueError('at least one playlist assignment required')
    clean, used_sources, used_episodes = [], set(), set()
    for item in assignments:
        if (not isinstance(item, dict) or set(item) - {'sources', 'title', 'number', 'versions', 'kind'} or
                not isinstance(item.get('sources'), list) or
                any(type(s) is not int for s in item['sources']) or
                tuple(item['sources']) not in known):
            raise ValueError('assignment must name the sources of a scanned playlist of this disc')
        kind = item.get('kind', 'episode')
        if kind not in ('episode', 'extra') or (kind == 'episode' and tuple(item['sources']) not in main):
            raise ValueError('episode assignment requires a main playlist')
        title = item.get('title')
        number = item.get('number')
        versions = item.get('versions', {})
        if (not isinstance(title, str) or not title.strip() or len(title) > 200 or text(title) != title or
                (number is not None and (kind == 'extra' or type(number) is not int or not 1 <= number <= 999)) or
                not isinstance(versions, dict) or set(versions) - {str(x) for x in item['sources']} or
                any(v not in VERSIONS for v in versions.values())):
            raise ValueError('invalid assignment title, number or angle version')
        sources = tuple(item['sources'])
        if used_sources & set(sources) or (number is not None and number in used_episodes):
            raise ValueError('a playlist or episode is assigned twice')
        used_sources.update(sources)
        if number is not None:
            used_episodes.add(number)
        clean.append({'playlist': known[sources]['playlist'], 'sources': list(sources),
                      'title': title.strip(), 'number': number,
                       'versions': {str(x): versions.get(str(x), 'unverified') for x in sources}})
        if kind == 'extra':
            clean[-1]['kind'] = 'extra'
    # AILA-378: a row Engram contradicts is never confirmed by the same one click;
    # the operator has to repeat the confirmation with an explicit override.
    from .engram_verify import disagreements
    contradicted = disagreements(evidence, clean, disc['season'])
    if contradicted and not override:
        raise ValueError('Engram disagrees on ' + ', '.join(
            f"{d['playlist']} (confirming E{d['confirmed']}, Engram {d['engram']})" for d in contradicted) +
            '; correct the rows or confirm again with the Engram override')
    # The disc identity goes through the existing correction, so history and the
    # catalogue search both see it; episodes are saved only when every number is known.
    facts = dict(disc)
    if used_episodes and len(used_episodes) == sum(a.get('kind') != 'extra' for a in clean):
        facts['episodes'] = sorted(used_episodes)
    saved = correct(store, cycle, 'tv', facts, actor=actor, references=references)
    mapping = {'basis': 'operator-confirmed', 'authoritative_for_publication': False,
               'actor': actor, 'at': datetime.now(timezone.utc).isoformat(), 'disc': disc,
               'assignments': clean, 'source': (propose(evidence, references, disc).get('source')),
               'engram_overridden': contradicted if override else [],
               'note': 'Human statement. Version labels other than unverified are the operator\'s; '
                       'no frame or footage evidence was compared.'}
    store.record(cycle, 'operator_mapping', mapping)
    return {'findings': saved, 'mapping': mapping,
            'identities': save_identities(store, cycle, disc, clean, actor=actor)}


def save_identities(store, cycle, disc, assignments, *, actor):
    """Turn the confirmed rows into each finished title's saved human identity.

    This is the same statement as the per-title correction form (series, season,
    episode and the angle's version), so "Release and publish" can publish the
    titles afterwards. Nothing is published or queued here. Two angles of one
    playlist need distinct version labels, otherwise they would share a filename.
    """
    from .workflow import destination
    saved, skipped = [], []
    def unresolved(sid, reason):
        # A newly unresolved mapping must not leave the previous mapping's
        # publishable identity behind. Detention revokes it without touching bytes.
        previous = store.intent(cycle, sid)
        if previous and previous['intent'] in ('correct', 'publish', 'release_corrected'):
            store.set_intent(cycle, sid, 'detain',
                             {'request_id': None, 'actor': actor, 'reason': reason},
                             expected_intent=previous)
        skipped.append({'source_id': sid, 'reason': reason})

    for item in assignments:
        labels = {sid: item['versions'].get(str(sid)) for sid in item['sources']}
        multi = len(item['sources']) > 1
        for sid in item['sources']:
            row = store.source(cycle, sid)
            if not row or row['state'] != 'complete':
                continue  # failed, unread or already published titles keep their state
            if item.get('kind') == 'extra' or type(item.get('number')) is not int:
                unresolved(sid, 'saved mapping has no publishable episode number')
                continue
            version = labels[sid] if labels[sid] in ('enhanced', 'original') else None
            if multi and (version is None or list(labels.values()).count(labels[sid]) > 1):
                unresolved(sid, 'angles need distinct Enhanced/Original labels')
                continue
            facts = {'source_id': sid, 'series': disc['series'], 'season': disc['season'],
                     'episode': item['number'], **({'version': version} if version else {})}
            try:
                destination('tv', facts, sid)
                store.set_intent(cycle, sid, 'correct', {'request_id': None, 'category': 'tv',
                                                         'facts': facts, 'actor': actor})
                saved.append(sid)
            except (ValueError, KeyError) as exc:
                unresolved(sid, str(exc)[:160])
    return {'saved': saved, 'skipped': skipped}
