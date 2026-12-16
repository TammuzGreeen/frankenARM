"""Production evidence assessment and publication decision."""
import hashlib
import json
from pathlib import Path

from .evidence import reconcile, same_identity
from .vision import compatible
from .workflow import release


def previous_disc(store, cycle):
    """Require multiple independent signals; common volume IDs are never enough."""
    current = store.cycle(cycle)
    scope = json.loads(current['evidence'])
    manual = scope.get('manual_rerip')
    if isinstance(manual, str) and store.cycle(manual) and manual != cycle:
        return store.cycle(manual)
    photo = scope.get('snapshot_reference')
    if not photo or not Path(photo).is_file():
        return None
    photo_hash = hashlib.sha256(Path(photo).read_bytes()).hexdigest()
    structure = scope.get('disc_structure', {}).get('source_inventory')
    if not structure:
        return None
    for row in store.db.execute('SELECT * FROM cycles WHERE id!=? AND state IN '
                                "('done','review') ORDER BY created_at DESC", (cycle,)):
        other = json.loads(row['evidence'])
        previous_photo = other.get('snapshot_reference')
        if (not previous_photo or not Path(previous_photo).is_file() or
                other.get('disc_structure', {}).get('source_inventory') != structure or
                other.get('disc_format') != scope.get('disc_format')):
            continue
        if hashlib.sha256(Path(previous_photo).read_bytes()).hexdigest() == photo_hash:
            return dict(row)
    return None


def completeness(store, cycle, category, presentation_report=None):
    scope = json.loads(store.cycle(cycle)['evidence'])
    plan = scope.get('source_plan', {})
    selected = plan.get('selected', [])
    sources = store.sources(cycle)
    problems = []
    if category in ('tv', 'movie'):
        from .presentations import verify
        presentation_report = presentation_report or verify(store, cycle)
        problems.extend(presentation_report['blockers'])
        authoring = scope.get('presentation_authoring', {})
        if presentation_report['status'] not in ('verified', 'accepted_assumption') and authoring.get('status') == 'blocked':
            problems.extend(authoring.get('blockers') or [authoring.get('reason', 'presentation authoring incomplete')])
    if plan.get('technical_fallback'):
        problems.append('technical fallback extraction: source selection unresolved')
    if not selected or sorted(selected) != sorted(row['source_id'] for row in sources):
        problems.append('selected optical source inventory is incomplete')
    if category in ('music','audiobook') and plan.get('deferred'):
        problems.append('physical CD tracks deferred')
    if category in ('music', 'audiobook'):
        audio = scope.get('audio_metadata', {})
        physical = audio.get('physical_track_numbers') if isinstance(audio, dict) else None
        if not isinstance(physical, list) or sorted(physical) != sorted(selected):
            problems.append('physical CD track-to-source mapping unconfirmed')
        if isinstance(audio, dict) and audio.get('conflicts'):
            problems.append('audio metadata contradictions unresolved')
    if category == 'tv' and any(row['duration'] >= 900 for row in
            plan.get('source_inventory', []) if row['source_id'] in plan.get('deferred', [])):
        problems.append('unresolved episode-length video sources deferred')
    if category == 'movie' and len(selected) != 1 and presentation_report['status'] != 'verified':
        problems.append('complete main feature not uniquely selected')
    return problems


def catalogue_identity(scope, category):
    """A decision settled by the catalogue alone; the vision engines are not consulted."""
    audio = scope.get('audio_metadata')
    if (category not in ('music', 'audiobook') or not isinstance(audio, dict) or
            audio.get('authoritative') is not True or
            audio.get('facts', {}).get('category') != category):
        return None
    fields = {**audio['facts'], 'disc_format': scope.get('disc_format')}
    return {'confidence': 'HIGH', 'fields': fields, 'observations': [], 'conflicts': {},
            'unresolved': [], 'masterlist': 'not needed',
            'missing': [] if scope.get('disc_format') == 'cd' else ['physical CD format'],
            'basis': 'physically corroborated MusicBrainz disc ID'}


def release_facts(category, fields, source, selected, *, explicit=None, engram=None, presentation=None):
    facts = {'source_id': source}
    if category == 'movie':
        facts.update(title=fields['title'])
        if fields.get('edition'):
            facts['version'] = fields['edition']
    elif category == 'tv':
        facts.update(series=fields['series'], season=fields['season'])
        episode = presentation['episode'] if presentation else (explicit or {}).get(source)
        if episode is None and type(engram) is int:
            # A strong, unambiguous Engram mapping accepted by assess() (AILA-396).
            episode = engram
        if episode is None and len(selected) == 1 and len(fields.get('episodes', [])) == 1:
            episode = fields['episodes'][0]
        if type(episode) is not int or episode < 1:
            raise ValueError('TV episode-to-source mapping unresolved')
        if fields.get('episodes') and episode not in fields['episodes']:
            raise ValueError('source episode contradicts disc episode evidence')
        facts['episode'] = episode
    elif category in ('music', 'audiobook'):
        facts['track'] = source
        title = fields.get('track_titles', {}).get(str(source))
        if title:
            facts.update(track_title=title, track_total=len(selected))
        for key in ('year', 'disc_total') + (('disc',) if category == 'music' else ()):
            if fields.get(key):
                facts[key] = fields[key]
        if category == 'music':
            facts.update(artist=fields['artist'], album=fields['album'])
        else:
            facts['book'] = fields['book']
            for key in ('author', 'artist'):  # The catalogue supplies performers, not authors.
                if fields.get(key):
                    facts[key] = fields[key]
            if fields.get('disc'):
                facts['part'] = fields['disc']
    if presentation:
        from .evidence import normalize
        if presentation['category'] != category:
            raise ValueError('presentation category contradicts optical identification')
        keys = ('title',) if category == 'movie' else ('series','season')
        if any(normalize(k, fields.get(k)) != normalize(k, presentation.get(k)) for k in keys):
            raise ValueError('canonical presentation identity contradicts identification')
        if category == 'tv':
            if fields.get('episodes') and presentation['episode'] not in fields['episodes']:
                raise ValueError('presentation episode contradicts identification')
            if explicit and source in explicit and explicit[source] != presentation['episode']:
                raise ValueError('episode assignment contradicts presentation manifest')
            facts['episode'] = presentation['episode']
            if 'position' in presentation:
                facts['position'] = presentation['position']
        if presentation['version'] != 'Main':
            facts['version'] = presentation['version']
    return facts


def engram_can_help(decision, category, mapping_needed):
    """Engram establishes TV series/season/episode from content; nothing else."""
    if category != 'tv':
        return False  # Film matches are title lookups, never content-proven here.
    helpful = {'series', 'season', 'episodes', 'disc or episodes'}
    gaps = set(decision['missing']) | set(decision['unresolved']) | set(decision.get('unsupported', []))
    return mapping_needed or bool(gaps & helpful)


def fallback_evidence(observations, decision_by_source, scope):
    """What the identity fallback may see after its blind answer."""
    from .evidence import _primary, _ocr_text, drive_claims
    primary = _primary(observations) or {}
    stages = primary.get('stages') or {}
    return {'primary_stage_a': (stages.get('A') or primary).get('fields'),
            'primary_stage_b': (stages.get('B') or {}).get('fields'),
            'workflow_e': {k: v for k, v in (primary.get('workflow_e') or {}).items()
                           if k in ('confirmed', 'added', 'corrected', 'contradicted')},
            'ocr_text': _ocr_text(primary)[:6000],
            'disc_metadata': drive_claims(scope.get('drive_disc_metadata'))[0],
            'disc_format': scope.get('disc_format'),
            'masterlist': next((d['masterlist'] for d in decision_by_source.values()), None),
            'engram': {str(sid): {k: (d.get('engram') or {}).get(k) for k in
                                  ('strength', 'identity', 'mapping', 'proposal', 'confidence')}
                       for sid, d in decision_by_source.items() if d.get('engram')}}


async def assess(store, cycle, *, publish_root, masterlist=None, engram=None,
                 third=None, explicit_assignments=None, publication_mapping='strict',
                 engram_threshold=0.85):
    from .store import Store
    import asyncio
    row = store.cycle(cycle)
    if not row or row['state'] != 'review':
        raise ValueError('only review cycles can be assessed')
    if publication_mapping not in ('source-order', 'strict'):
        raise ValueError('invalid publication mapping policy')
    store.record(cycle, 'execution_mode', 'production')
    store.record(cycle, 'publication_mapping', publication_mapping)
    scope = json.loads(row['evidence'])
    category = row['category']
    observations = scope.get('recognition', [])
    if not isinstance(observations, list):
        observations = []
    previous = previous_disc(store, cycle)
    store.record(cycle, 'rerip_of', previous['id'] if previous else None)
    prior = json.loads(previous['evidence']) if previous else None
    if prior is not None:
        # Rerip history is disclosed to the third engine. The observation
        # archive must not become a new recognition/adjudication input.
        from .video_metadata import KEY
        prior.pop(KEY, None)
        from .catalogue_search import KEY as SEARCH_KEY
        prior.pop(SEARCH_KEY, None)
    selected = scope.get('source_plan', {}).get('selected', [])
    if category == 'tv':
        # Collect all current-scan explicit associations before ordinal fallback.
        if explicit_assignments is None:
            from .masterlists import scoped_source, match_references
            match = match_references(masterlist or [], observations, category)
            if match['status'] == 'matched':
                mappings = {}
                for sid in selected:
                    try:
                        mapping = scoped_source(match['reference'], sid,
                            Path(scope['scan_reference']) / 'scan.txt')
                        if mapping:
                            mappings[sid] = mapping['episode']
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
                if mappings:
                    explicit_assignments = mappings
        from .publication_checklist import prepare
        prepare(store, cycle, explicit=explicit_assignments)
    presentation_report = None
    if category in ('movie', 'tv'):
        from .presentations import verify
        presentation_report = verify(store, cycle)
        store.record(cycle, 'presentation_verification', presentation_report)
    problems = completeness(store, cycle, category, presentation_report)
    checklist_error = json.loads(store.cycle(cycle)['evidence']).get('publication_checklist_error')
    if checklist_error and presentation_report and presentation_report['status'] == 'incomplete':
        problems.append(checklist_error)
    if scope.get('simulated') is not False:
        problems.append('physical extraction evidence missing')
    from .engram_evidence import ambiguous_mappings
    drive = scope.get('drive_disc_metadata')
    authoritative = catalogue_identity(scope, category)
    def decide(sid, automatic=None, adjudication=None):
        return reconcile(observations, category=category, disc_format=scope.get('disc_format'),
                         masterlists=masterlist or (), engram=automatic, adjudication=adjudication,
                         source_id=sid, drive_metadata=drive, engram_threshold=engram_threshold,
                         scope=scope)
    rows = list(store.sources(cycle))
    decisions, automatic = {}, {}
    # 1. Primary engine + deterministic evidence; Engram only where it can help.
    for row_source in rows:
        sid = row_source['source_id']
        if authoritative:
            decisions[sid] = authoritative
            continue
        decision = decide(sid)
        presented = (presentation_report or {}).get('sources', {}).get(sid) if presentation_report else None
        mapping_needed = (category == 'tv' and sid not in (explicit_assignments or {}) and not presented
                          and (decision.get('engram') or {}).get('mapping') is None)
        from .engram_evidence import matches
        recorded_engram = f'engram_source_{sid}' in scope or matches(scope, sid)
        if f'engram_source_{sid}' in scope:
            automatic[sid] = scope[f'engram_source_{sid}']
        if engram is not None and not recorded_engram and engram_can_help(decision, category, mapping_needed) and (
                decision['confidence'] != 'HIGH' or mapping_needed):
            def import_copy(sid=sid):
                with Store(store.path) as reader:
                    return engram.analyze(reader, cycle, sid)
            try:
                # Persist before invoking: a crash is not permission to import again.
                store.record(cycle, f'engram_source_{sid}', {'status': 'started'})
                result = await asyncio.to_thread(import_copy)
            except Exception as exc:
                result = {'status': 'unavailable', 'error': type(exc).__name__}
            store.record(cycle, f'engram_source_{sid}', result)
            automatic[sid] = result
            decision = decide(sid, result)
        decisions[sid] = decision
    # 2. An Engram episode claimed by two different playlists maps neither.
    playlists = {}
    try:
        from .disc_mapping import playlists as playlist_groups
        for group in playlist_groups(scope) or []:
            for member in group.get('sources') or []:
                playlists[member] = group.get('playlist')
    except (OSError, ValueError, KeyError, TypeError):
        playlists = {}  # Unknown grouping: every source is its own playlist (stricter).
    clash = ambiguous_mappings({sid: d.get('engram') or {} for sid, d in decisions.items()}, playlists)
    # 3. The identity fallback runs at most once per cycle, only when needed.
    fallback = None
    needing = [sid for sid, d in decisions.items() if not authoritative and d['confidence'] != 'HIGH']
    if needing:
        photo = scope.get('snapshot_reference')
        photos = [photo] if photo else []
        if third and photos:
            constraints = {'disc_format': scope.get('disc_format'),
                           'allowed_categories': list({'cd': ('music', 'audiobook')}.get(
                               scope.get('disc_format'), ('movie', 'tv')))}
            context = fallback_evidence(observations, decisions, scope)
            def run_fallback():
                # SQLite connections are per thread: the fallback records through its own.
                with Store(store.path) as writer:
                    return third.verify(writer, cycle, observations, photos,
                                        constraints=constraints, evidence=context, history=prior)
            try:
                fingerprint = hashlib.sha256(json.dumps({
                    'photos': [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in photos],
                    'observations': observations, 'constraints': constraints,
                    'evidence': context, 'history': prior, 'masterlists': masterlist,
                }, sort_keys=True, default=str).encode()).hexdigest()
                attempt = scope.get('identity_fallback_attempt')
                legacy = any(k.startswith('third_source_') for k in scope)
                if attempt:
                    fallback = (attempt.get('result') if attempt.get('input_sha256') == fingerprint
                                else None) or {'status': 'unavailable',
                        'reason': 'previous fallback attempt incomplete or evidence changed; manual review required'}
                elif legacy:
                    fallback = {'status': 'unavailable',
                                'reason': 'historical fallback attempt lacks input association; manual review required'}
                else:
                    attempt = {'input_sha256': fingerprint, 'status': 'started'}
                    store.record(cycle, 'identity_fallback_attempt', attempt)
                    try:
                        fallback = await asyncio.to_thread(run_fallback)
                    except Exception as exc:
                        fallback = {'status': 'unavailable', 'reason': type(exc).__name__}
                    store.record(cycle, 'identity_fallback_attempt',
                                 {**attempt, 'status': 'completed', 'result': fallback})
            except (OSError, ValueError, TypeError) as exc:
                fallback = {'status': 'unavailable', 'reason': type(exc).__name__}
        else:
            fallback = {'status': 'unavailable', 'reason': 'identity fallback not configured' if not third
                        else 'retained disc photograph missing'}
        for sid in needing:
            store.record(cycle, f'third_source_{sid}', fallback)
            if fallback.get('status') in ('resolved', 'blind_only'):
                decisions[sid] = decide(sid, automatic.get(sid), fallback)
    results = []
    for row_source in rows:
        sid = row_source['source_id']
        source_evidence = json.loads(row_source['evidence'])
        source_problems = list(problems)
        if row_source['state'] != 'complete' or source_evidence.get('verified') is not True:
            source_problems.append('source failed technical verification')
        decision = decisions[sid]
        result = automatic.get(sid)
        adjudication = fallback if sid in needing else None
        blockers = source_problems
        if scope.get('photo_scan_associated') is not True:
            blockers.append('fresh photo and scan association missing')
        if not scope.get('snapshot_reference') or not Path(scope['snapshot_reference']).is_file():
            blockers.append('retained disc photograph missing')
        if decision['missing']:
            blockers.append('mandatory identity fields missing: ' + ', '.join(decision['missing']))
        if decision['unresolved']:
            blockers.append('identity contradictions unresolved: ' + ', '.join(decision['unresolved']))
        if not authoritative and decision['confidence'] != 'HIGH':
            if decision.get('insufficient'):
                blockers.append('identity evidence insufficient: ' + '; '.join(decision['insufficient']))
            if not adjudication or adjudication.get('status') not in ('resolved', 'blind_only'):
                blockers.append('identity fallback required but unavailable: ' +
                                str((adjudication or {}).get('reason') or 'not run'))
        if category == 'tv' and presentation_report['status'] in ('verified', 'accepted_assumption') and decision['fields'].get('episodes'):
            covered = {p['episode'] for p in presentation_report['sources'].values()}
            if covered != set(decision['fields']['episodes']):
                blockers.append('presentation manifest does not cover the identified episode set')
        if category in ('music', 'audiobook') and not authoritative:
            metadata = scope.get('audio_metadata', {}).get('facts', {})
            for key in ('artist', 'album') if category == 'music' else ('author', 'book', 'disc'):
                if key in metadata and key in decision['fields'] and metadata[key] != decision['fields'][key]:
                    blockers.append('audio catalogue disagrees on ' + key)
        if previous and any(s['state'] == 'released' for s in store.sources(previous['id'])):
            blockers.append('previously published disc re-rip requires manual publication')
        intent = store.intent(cycle, sid)
        if intent and intent['intent'] in ('detain', 'delete'):
            blockers.append('manual detention override')
        engram_view = decision.get('engram') or {}
        engram_episode = engram_view.get('mapping')
        if engram_episode is not None:
            from .evidence import normalize as norm
            identity = engram_view.get('identity', {})
            fields_now = decision['fields']
            consistent = (sid not in clash and
                fields_now.get('season') == identity.get('season', {}).get('value') and
                same_identity('series', fields_now.get('series'), identity.get('series', {}).get('value')))
            if not consistent:
                engram_episode = None
                blockers.append('Engram mapping not accepted: ambiguous or inconsistent with the disc identity')
            # Engram may independently establish identity; consistency with that
            # identity is not an independent vote. Explicit mappings still must agree.
            mapped = (explicit_assignments or {}).get(sid)
            presented = (presentation_report or {}).get('sources', {}).get(sid)
            if ((mapped is not None and mapped != engram_view['mapping']) or
                    (presented and presented.get('episode') != engram_view['mapping'])):
                engram_episode = None
                blockers.append('Engram mapping contradicts explicit or presentation episode')
        facts = None
        if not blockers:
            try:
                facts = release_facts(category, decision['fields'], sid, selected,
                    explicit=explicit_assignments, engram=engram_episode,
                    presentation=presentation_report['sources'].get(sid) if presentation_report else None)
                release(store, cycle, sid, publish_root, category, facts, dry_run=True)
            except (ValueError, KeyError, OSError) as exc:
                blockers.append(str(exc)[:160])
        outcome = {'cycle': cycle, 'source_id': sid, 'confidence': decision['confidence'],
                   'field_evidence': decision, 'engram': result, 'third': adjudication,
                   'engram_role': engram_view.get('role'),
                   'engram_mapping_accepted': engram_episode,
                   'rerip_of': previous['id'] if previous else None, 'facts': facts,
                   'reused_from': source_evidence.get('reused_from'),
                   'classification': 'REMAIN_DETAINED' if blockers else 'AUTO_PUBLISH',
                   'blockers': blockers, 'policy': 'one-engine-evidence-v1'}
        if not blockers:
            try:
                outcome['published_path'] = str(release(store, cycle, sid, publish_root, category, facts))
            except (ValueError, OSError, KeyError) as exc:
                outcome['classification'] = 'REMAIN_DETAINED'
                outcome['blockers'] = ['publication failed: ' + str(exc)[:160]]
        store.record(cycle, f'policy_source_{sid}', outcome)
        results.append(outcome)
    if results and all(item['classification'] == 'AUTO_PUBLISH' for item in results):
        store.state(cycle, 'done')
    return results
