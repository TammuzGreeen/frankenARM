"""Synthetic evidence cases; never physical qualification."""
import asyncio
import hashlib
import json
import sqlite3
import tempfile
import unittest
from presentation_fixtures import confirm_single
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from uarm.evidence import reconcile
from uarm.manual import apply, process_requests, request
from uarm.production_policy import assess, previous_disc, completeness
from uarm.store import Store
from uarm.third_engine import ThirdEngine
from uarm.vision import PROMPT, observe, recover
from uarm.recognition import recognize
from uarm.hardware import video_format
from uarm.config import load

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def obs(engine, **fields):
    return {'engine':engine, 'model':engine, 'raw':json.dumps(fields), 'fields':fields}


def primary(ocr=None, **fields):
    """The one primary engine; ``ocr`` is the independent GLM-OCR transcription."""
    found = obs('primary', **fields)
    if ocr:
        found['ocr'] = [{'raw_text': ocr, 'ocr': 'glm-ocr:q8_0'}]
    return found


def engram_record(source_id, *, season=1, episode=16, confidence=.92, votes=9, runner_ups=None,
                  series='Star Trek'):
    """An operator-requested Engram verification, as recorded by AILA-378."""
    return {'state': 'completed', 'playlists': [{
        'playlist': '00000.mpls', 'sources': [source_id], 'source_id': source_id,
        'status': 'matched', 'tmdb_name': series, 'match_source': 'engram',
        'confidence': confidence, 'season': season, 'episode': episode,
        'code': f'S{season:02d}E{episode:02d}',
        'details': {'vote_count': votes, 'target_votes': 10, 'matches_found': votes,
                    'reference_count': 29, 'runner_ups': runner_ups or [f'S{season}E{episode}']}}]}


class EvidenceTests(unittest.TestCase):
    def test_existing_database_schema_migrates_without_losing_history(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temporary:
            db=Path(temporary)/'uarm.db'
            with sqlite3.connect(db) as old:
                old.execute("CREATE TABLE cycles (id TEXT PRIMARY KEY, drive TEXT NOT NULL, "
                    "category TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL, "
                    "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
                old.execute("INSERT INTO cycles(id,drive,category,state,evidence) VALUES(?,?,?,?,?)",
                    ('a'*32,'/dev/fixture','movie','done','{"old":"preserved"}'))
            with Store(db) as migrated:
                self.assertEqual(json.loads(migrated.cycle('a'*32)['evidence'])['old'],'preserved')
                self.assertEqual(migrated.db.execute(
                    "SELECT name FROM sqlite_master WHERE name='source_actions'").fetchone()[0],
                    'source_actions')

    def test_one_engine_high_needs_independent_support_not_a_second_model(self):
        grounded = [primary('FILM\nA motion picture', category='movie', title='Film')]
        decision = reconcile(grounded, category='movie', disc_format='dvd')
        self.assertEqual(decision['confidence'], 'HIGH', decision['insufficient'])
        self.assertEqual(decision['support']['title']['sources'], ['primary'])
        self.assertEqual(decision['masterlist'], 'unavailable')
        # A complete model answer without independent support is not HIGH.
        bare = reconcile([primary(category='movie', title='Film')], category='movie', disc_format='dvd')
        self.assertEqual(bare['confidence'], 'MEDIUM')
        self.assertEqual(bare['unsupported'], ['title'])
        # A historical Engine 2 record is kept for audit but never decides.
        legacy = [obs('engine_1', category='movie', title='Film'),
                  obs('engine_2', category='movie', title='Other')]
        legacy[0]['ocr'] = [{'raw_text': 'FILM'}]
        old = reconcile(legacy, category='movie', disc_format='dvd')
        self.assertEqual(old['confidence'], 'HIGH')
        self.assertEqual(old['historical_observations'][0]['fields']['title'], 'Other')
        self.assertIn('disc_format', reconcile(grounded, category='movie', disc_format=None)['missing'])
        failed = reconcile([{'engine': 'primary', 'model': 'q', 'error': 'timeout'}],
                           category='movie', disc_format='dvd')
        self.assertIn('primary recognition failed or malformed', failed['insufficient'])

    def test_collection_rules_and_film_versus_tv(self):
        tv_on_cd = reconcile([primary('STAR TREK SEASON 1 DISC 1', category='tv', series='Star Trek',
                                      season=1, disc=1)], category='tv', disc_format='cd')
        self.assertEqual(tv_on_cd['confidence'], 'LOW')
        self.assertIn('category', tv_on_cd['unresolved'])
        film_with_season = reconcile([primary('ALIEN SEASON 2', category='movie', title='Alien',
                                              season=2)], category='movie', disc_format='bluray')
        self.assertIn('category', film_with_season['unresolved'])
        wrong = reconcile([primary('ALIEN', category='movie', title='Alien')], category='tv',
                          disc_format='bluray')
        self.assertIn('category', wrong['unresolved'])

    def test_title_grounding_rejects_franchise_and_sequel_prefixes(self):
        from uarm.evidence import grounded
        for field, short, full in (
                ('title', 'Toy Story', 'Toy Story 3'),
                ('title', 'The Matrix', 'The Matrix Reloaded'),
                ('series', 'Star Trek', 'Star Trek: The Next Generation'),
                ('book', 'Dune', 'Dune Messiah')):
            with self.subTest(full=full):
                self.assertFalse(grounded(field, short, full))
                self.assertTrue(grounded(field, full, full))
        decision = reconcile([primary('Star Trek: The Next Generation\nSeason 1\nDisc 1',
            category='tv', series='Star Trek', season=1, disc=1)],
            category='tv', disc_format='bluray')
        self.assertNotEqual(decision['confidence'], 'HIGH')

    def test_fallback_only_and_prefix_agreement_are_not_supported(self):
        for status in ('resolved', 'blind_only'):
            fallback = {'status': status, 'blind': {'fields': {'title': 'Other'}},
                        'fields': {'title': 'Other'}}
            decision = reconcile([primary(category='movie', title='Film')],
                category='movie', disc_format='dvd', adjudication=fallback)
            self.assertNotEqual(decision['confidence'], 'HIGH')
            self.assertEqual(next(r for r in decision['observations']
                if r['engine'] == 'fallback')['tier'], 1)
        decision = reconcile([primary(category='tv', series='Star Trek', season=1, disc=1)],
            category='tv', disc_format='bluray', adjudication={
                'status': 'resolved', 'blind': {'fields': {'series': 'Star Trek: Voyager'}},
                'fields': {'series': 'Star Trek: Voyager'}})
        self.assertIn('series', decision['unresolved'])

    def test_both_ocr_supported_stage_readings_remain_a_contradiction(self):
        observed = primary('STAR TREK\nSEASON 1\nDISC 6\nDISC 2',
                           category='tv', series='Star Trek', season=1, disc=6)
        observed['workflow_e'] = {'contradicted': [
            {'field': 'disc', 'stage_a': 6, 'stage_b': 2, 'decisive': True}]}
        decision = reconcile([observed], category='tv', disc_format='bluray')
        self.assertIn('disc', decision['unresolved'])
        self.assertEqual(decision['confidence'], 'LOW')

    def test_drive_metadata_supports_or_contradicts_season_and_disc(self):
        metadata = {'2': 'Star Trek Season 1: Disc 6', '32': 'STAR_TREK_S1D6'}
        # S1D6 read as "Season 6 Disc 2": the photo reading is unsupported; the disc's
        # own metadata is independent evidence and settles it, with the loser recorded.
        misread = [primary(category='tv', series='Star Trek', season=6, disc=2)]
        decision = reconcile(misread, category='tv', disc_format='bluray', drive_metadata=metadata)
        self.assertEqual((decision['fields']['season'], decision['fields']['disc']), (1, 6))
        self.assertEqual(decision['overruled']['season'][0]['value'], 6)
        self.assertEqual(decision['confidence'], 'HIGH', decision['insufficient'])
        # When OCR supports the photo reading too, two supported sources disagree: LOW.
        both = [primary('STAR TREK SEASON 2 DISC 2', category='tv', series='Star Trek', season=2, disc=2)]
        conflict = reconcile(both, category='tv', disc_format='bluray',
                             drive_metadata={'2': 'Star Trek Season 2: Disc 1'})
        self.assertEqual(conflict['unresolved'], ['disc'])
        self.assertEqual(conflict['confidence'], 'LOW')

    def test_workflow_e_stage_contradiction_needs_independent_evidence(self):
        observed = primary(category='tv', series='Star Trek', season=1, disc=6)
        observed['workflow_e'] = {'contradicted': [{'field': 'disc', 'stage_a': 6, 'stage_b': 2,
                                                    'decisive': True}]}
        self.assertIn('disc', reconcile([observed], category='tv', disc_format='bluray')['unresolved'])
        settled = reconcile([observed], category='tv', disc_format='bluray',
                            drive_metadata={'2': 'Star Trek Season 1: Disc 6'})
        self.assertNotIn('disc', settled['unresolved'])
        self.assertEqual(settled['fields']['disc'], 6)

    def test_engram_identity_evidence_strong_and_weak(self):
        observed = [primary('STAR TREK', category='tv', series='Star Trek', season=1, disc=4)]
        strong = {'engram_verification': engram_record(0)}
        decision = reconcile(observed, category='tv', disc_format='bluray', source_id=0, scope=strong)
        self.assertEqual(decision['engram']['strength'], 'strong')
        self.assertEqual(decision['engram']['mapping'], 16)
        self.assertEqual(decision['engram']['role'], 'both')
        # Engram establishes the season and the episode, but never the disc number.
        self.assertIn('engram', decision['support']['season']['sources'])
        self.assertEqual(decision['support']['season']['tier'], 2)
        self.assertEqual(decision['support']['episodes']['tier'], 2)
        self.assertEqual(decision['support']['disc']['tier'], 1)
        self.assertEqual(decision['confidence'], 'HIGH', decision['insufficient'])
        # Strong content evidence overrules an unsupported photo reading ...
        wrong = [primary('STAR TREK', category='tv', series='Star Trek', season=4, disc=1)]
        fixed = reconcile(wrong, category='tv', disc_format='bluray', source_id=0, scope=strong)
        self.assertEqual(fixed['fields']['season'], 1)
        # ... but not an OCR-supported one: that is a contradiction to escalate.
        read = [primary('STAR TREK SEASON 4', category='tv', series='Star Trek', season=4, disc=1)]
        self.assertIn('season', reconcile(read, category='tv', disc_format='bluray',
                                          source_id=0, scope=strong)['unresolved'])
        # Galileo Seven (0.726, 6/10): a proposal, never a mapping or support.
        weak = {'engram_verification': engram_record(0, confidence=.726, votes=6)}
        thin = reconcile(observed, category='tv', disc_format='bluray', source_id=0, scope=weak)
        self.assertEqual(thin['engram']['strength'], 'weak')
        self.assertIsNone(thin['engram']['mapping'])
        self.assertEqual(thin['engram']['proposal'], 16)
        self.assertEqual(thin['support']['season']['tier'], 1)
        self.assertNotEqual(thin['confidence'], 'HIGH')
        # A weak suggestion does not override the photo; disagreeing, it blocks.
        self.assertIn('season', reconcile(wrong, category='tv', disc_format='bluray',
                                          source_id=0, scope=weak)['unresolved'])

    def test_engram_mapping_criteria(self):
        from uarm.engram_evidence import evaluate, ambiguous_mappings
        def grade(**kw):
            return evaluate({'engram_verification': engram_record(0, **kw)}, 0, .85)
        self.assertEqual(grade()['strength'], 'strong')
        self.assertEqual(grade(confidence=.84)['strength'], 'weak')
        self.assertEqual(grade(votes=5)['strength'], 'weak')
        self.assertEqual(grade(runner_ups=['S1E16', 'S1E17'])['competitors'], ['S1E17'])
        self.assertEqual(grade(runner_ups=['S1E16', 'S1E17'])['strength'], 'weak')
        self.assertEqual(evaluate({}, 0, .85)['strength'], 'none')
        clash = ambiguous_mappings({0: {'mapping': 16}, 1: {'mapping': 16}, 2: {'mapping': 17}},
                                   {0: 'a.mpls', 1: 'b.mpls', 2: 'c.mpls'})
        self.assertEqual(clash, {0, 1})
        self.assertEqual(ambiguous_mappings({0: {'mapping': 16}, 1: {'mapping': 16}},
                                            {0: 'a.mpls', 1: 'a.mpls'}), set())

    def test_recover_one_embedded_object_not_two_guesses(self):
        self.assertEqual(recover('```json\\n{\"title\":\"Film\",\"category\":\"movie\"}\\n```')[0]['title'],'Film')
        with self.assertRaises(ValueError):
            recover('maybe {\"title\":\"A\"} or {\"title\":\"B\"}')

    def test_ocr_pipeline_runs_one_engine(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root=Path(temp)
            cfg=load(root/'.missing',environ={'UARM_STATE':str(root),
                'UARM_ENGINE_1_PIPELINE':'ocr-multimodal',
                'UARM_OLLAMA_URL':'http://127.0.0.1:11434','UARM_VISION_MODEL_1':'one'})
            image=root/'disc.jpg'
            image.write_bytes(b'\xff\xd8'+b'fixture'*30+b'\xff\xd9')
            prompts=[]
            def mocked(endpoint, model, images, *, prompt_file=None, **kwargs):
                prompts.append((model,Path(prompt_file).read_text() if prompt_file else ''))
                return obs('primary',category='movie',title='Fixture')
            with patch('uarm.recognition.ocr',return_value=[{
                    'image_sha256':'1'*64,'raw_text':'SECRET OCR', 'ocr':'mock'}]), patch(
                    'uarm.vision.observe',side_effect=mocked):
                results=asyncio.run(recognize(cfg,[image]))
            self.assertEqual(len(results),1)
            self.assertEqual([m for m,_ in prompts],['one'])
            self.assertIn('SECRET OCR',prompts[0][1])

    def test_format_cannot_be_guessed_from_label(self):
        self.assertEqual(video_format({1:'Blu-ray disc', 2:'Movie title'}),'blu-ray')
        self.assertIsNone(video_format({1:'My DVD movie', 2:'DVD disc'}))
        self.assertIsNone(video_format({2:'Blu-ray disc'}))

    def test_third_engine_requires_explicit_reasoning_and_blind_persistence(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root=Path(temp)
            cfg=load(root/'.missing',environ={'UARM_STATE':str(root),
                'UARM_THIRD_PROVIDER':'openai-compatible','UARM_THIRD_MODEL':'third',
                'UARM_THIRD_URL':'http://127.0.0.1:12345/v1/chat/completions',
                'UARM_THIRD_API_KEY_FILE':str(root/'key')})
            with Store(root/'uarm.db') as store:
                cycle=store.create('/dev/fixture','movie',{'simulated':False})
                photo=root/'disc.jpg'
                photo.write_bytes(b'\xff\xd8'+b'f'*200+b'\xff\xd9')
                prompts=[]
                def provider(prompt, _photos):
                    prompts.append(prompt)
                    if len(prompts)==2:
                        self.assertIn('third_blind',json.loads(store.cycle(cycle)['evidence']))
                        self.assertIn('"your_blind_answer":', prompt)
                        self.assertIn('Authoritative physical constraints', prompts[0])
                        return json.dumps({'category':'movie','title':'Film',
                            'reasoning':'The photographed cover visibly spells out Film.'})
                    self.assertNotIn('"your_blind_answer":',prompt)
                    self.assertNotIn('engine_1',prompt)
                    return '{"category":"movie","title":"Film"}'
                outcome=ThirdEngine(cfg,request=provider).verify(store,cycle,[
                    obs('engine_1',category='movie',title='Film')],[photo],
                    constraints={'disc_format':'dvd'})
                self.assertEqual(outcome['status'],'resolved')
                self.assertEqual(len(outcome['image_sha256'][0]),64)

    def test_ollama_third_engine_adjudicates_maximum_prior_claims(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root=Path(temp)
            bodies, blind_saved = [], []
            class Model(BaseHTTPRequestHandler):
                def do_POST(self):
                    bodies.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    with sqlite3.connect(root/'uarm.db') as saved:
                        blind_saved.append('third_blind' in json.loads(saved.execute(
                            'SELECT evidence FROM cycles').fetchone()[0]))
                    answer=json.dumps({'category':'movie','title':'Film',
                        'reasoning':'The photographed cover visibly spells out Film.'})
                    data=json.dumps({'done':True,'message':{'content':answer}}).encode()
                    self.send_response(200); self.end_headers(); self.wfile.write(data)
                def log_message(self, *_):
                    pass
            server=ThreadingHTTPServer(('127.0.0.1',0),Model)
            thread=Thread(target=server.serve_forever,daemon=True); thread.start()
            try:
                cfg=load(root/'.missing',environ={'UARM_STATE':str(root),
                    'UARM_THIRD_PROVIDER':'ollama','UARM_THIRD_MODEL':'third',
                    'UARM_OLLAMA_URL':f'http://127.0.0.1:{server.server_port}',
                    'UARM_THIRD_RETRIES':'0','UARM_VISION_MODEL_1':'one','UARM_VISION_MODEL_2':'two'})
                photo=root/'disc.jpg'
                photo.write_bytes(b'\xff\xd8'+b'f'*200+b'\xff\xd9')
                history={'notes':'x'*30000}
                claims=json.dumps({'your_blind_answer':{'category':'movie','title':'Film'},
                    'primary_recognition':[],'evidence':{},'earlier_cycle':history},default=str)[:20000]
                with Store(root/'uarm.db') as store:
                    cycle=store.create('/dev/fixture','movie',{'simulated':False})
                    outcome=ThirdEngine(cfg).verify(store,cycle,[],[photo],history=history)
                    self.assertIn('third_adjudication',json.loads(store.cycle(cycle)['evidence']))
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=5)
            self.assertEqual(outcome['status'],'resolved')
            self.assertEqual(blind_saved,[False,True])
            self.assertEqual(len(claims),20000)
            system=bodies[1]['messages'][0]['content']
            self.assertTrue(system.startswith(PROMPT))
            self.assertIn(claims+'\nSchema: ',system)
            self.assertNotIn(claims[:100],bodies[0]['messages'][0]['content'])
            self.assertEqual([body['options']['num_ctx'] for body in bodies],[16384,16384])

    def test_local_prompt_limits_stay_bounded(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            image=Path(temp)/'disc.jpg'
            image.write_bytes(b'\xff\xd8'+b'f'*200+b'\xff\xd9')
            prompt_file=Path(temp)/'prompt.txt'
            prompt_file.write_text('x'*16385)
            with patch('urllib.request.OpenerDirector.open') as network:
                for extra, message in (({'prompt_file':prompt_file},'unsafe local prompt file'),
                        ({'prompt':'x'*32769},'invalid local prompt'),
                        ({'prompt':''},'invalid local prompt'),
                        ({'prompt':'x','prompt_file':prompt_file},'invalid local prompt')):
                    with self.subTest(message=message), self.assertRaisesRegex(ValueError,message):
                        observe('http://127.0.0.1:11434','model',[image],**extra)
                network.assert_not_called()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.detention = self.root/'detained'
        self.detention.mkdir()
        self.released = self.root/'released'
        self.released.mkdir()
        self.scan = self.root/'scans'/'fixture'
        self.scan.mkdir(parents=True)
        (self.scan/'scan.txt').write_text('synthetic scan')
        self.store = Store(self.root/'uarm.db')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def cycle(self, observations, *, complete=True, photo_content=b'photo'):
        photo = self.root/'snapshots'/('disc-'+str(len(list((self.root/'snapshots').glob('*')) if
            (self.root/'snapshots').exists() else [])).zfill(32)+'.jpg')
        photo.parent.mkdir(exist_ok=True)
        photo.write_bytes(b'\xff\xd8'+photo_content*120+b'\xff\xd9')
        cycle = self.store.create('/dev/fixture','movie',{'simulated':False,
            'scan_reference':str(self.scan),'snapshot_reference':str(photo),
            'photo_scan_associated':True,'disc_format':'dvd',
            'disc_structure':{'source_inventory':[{'source_id':1,'duration':7200,'segments':[]}]},
            'source_plan':{'selected':[1],'deferred':[],'source_inventory':[
                {'source_id':1,'duration':7200}]},'recognition':observations,
            'detention_root':str(self.detention)})
        path=self.detention/cycle/'source-1'/f'DETAINED_{cycle}_source1.mkv'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'fixture-data-not-physical')
        self.store.reserve(cycle,1,path)
        self.store.source_state(cycle,1,'complete' if complete else 'failed',{
            'verified':complete,'process_exit':0 if complete else 1,
            'bytes':path.stat().st_size,'duration':7200,'streams':[{'codec_type':'video'}],
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
        self.store.state(cycle,'review')
        confirm_single(self.store, cycle, 1, identity={'title':next(
            (o.get('fields', {}).get('title') for o in observations if o.get('fields', {}).get('title')),
            'Corrected')})
        return cycle,path

    def test_high_publishes_undated_and_external_helper_can_move_it(self):
        cycle,path=self.cycle([primary('FILM',category='movie',title='Film')])
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released))[0]
        self.assertIsNone(result['third'])  # Supported identity: no fallback needed.
        self.assertEqual(result['classification'],'AUTO_PUBLISH',result['blockers'])
        published=Path(result['published_path'])
        self.assertEqual(published.parents[1].name, 'movies')
        self.assertEqual(published.parents[2].name,'released')
        self.assertFalse(path.exists())
        published.rename(self.root/'external-helper-moved.mkv')
        self.assertEqual(self.store.source(cycle,1)['state'],'released')
        self.assertIn('published_path',json.loads(self.store.cycle(cycle)['evidence'])['policy_source_1'])

    def test_incomplete_and_manual_detention_block_automatic_release(self):
        observations=[primary('ALPHA',category='movie',title='Alpha')]
        cycle,path=self.cycle(observations,complete=False)
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released))[0]
        self.assertEqual(result['classification'],'REMAIN_DETAINED')
        self.assertTrue(path.exists())
        other,_=self.cycle(observations,photo_content=b'other')
        request(self.root,self.store,other,1,'detain')
        self.assertIn('manual detention',asyncio.run(assess(
            self.store,other,publish_root=self.released))[0]['blockers'][0])

    def test_manual_override_incomplete_and_authoritative_correction(self):
        cycle,path=self.cycle([],complete=False)
        entry=request(self.root,self.store,cycle,1,'publish','movie',
                      {'title':'Human identified','source_id':1})
        request_file=self.root/'manual-requests'/(entry['id']+'.json')
        result=apply(self.root,self.store,json.loads(request_file.read_text()),self.released)
        self.assertEqual(result['state'],'completed')
        self.assertFalse(path.exists())
        audit=json.loads(self.store.cycle(cycle)['evidence'])['manual_release_1']
        self.assertFalse(audit['outstanding_technical']['verified'])
        other,_=self.cycle([],photo_content=b'different')
        correction=request(self.root,self.store,other,1,'correct','movie',
                           {'title':'Corrected','source_id':1})
        self.assertEqual(apply(self.root,self.store,json.loads(
            (self.root/'manual-requests'/(correction['id']+'.json')).read_text()),
            self.released)['state'],'completed')

    def test_rerip_requires_photo_and_structure_not_shared_identifier(self):
        observations=[obs('engine_1',category='movie',title='Film'),
                      obs('engine_2',category='movie',title='Film')]
        first,_=self.cycle(observations)
        second,_=self.cycle(observations,photo_content=b'different')
        self.assertIsNone(previous_disc(self.store,second))
        self.store.record(second,'manual_rerip',first)
        self.assertEqual(previous_disc(self.store,second)['id'],first)

    def test_required_failed_sibling_prevents_partial_automatic_publication(self):
        observed=[primary('SERIES SEASON 1 DISC 1',category='tv',series='Series',season=1,disc=1,
                          episodes=[1,2])]
        cycle,path=self.cycle(observed)
        self.store.db.execute("UPDATE cycles SET category='tv' WHERE id=?", (cycle,))
        self.store.db.commit()
        self.store.record(cycle,'source_plan',{'selected':[1,2],
            'deferred':[],'source_inventory':[{'source_id':1,'duration':180},
                                              {'source_id':2,'duration':190}]})
        sibling=self.detention/cycle/'source-2'/f'DETAINED_{cycle}_source2.mkv'
        sibling.parent.mkdir()
        sibling.write_bytes(b'incomplete synthetic stream')
        self.store.reserve(cycle,2,sibling)
        self.store.source_state(cycle,2,'failed',{'error':'fixture failure'})
        self.assertTrue(completeness(self.store,cycle,'tv'))
        report=asyncio.run(assess(self.store,cycle,publish_root=self.released,
                                  explicit_assignments={1:1,2:2}))
        self.assertEqual(report[0]['classification'],'REMAIN_DETAINED')
        self.assertEqual(report[1]['classification'],'REMAIN_DETAINED')
        self.assertTrue(path.exists())
        self.assertTrue(sibling.exists())
        self.assertEqual(self.store.source(cycle,2)['state'],'failed')

    def test_migration_preserves_old_rows_and_restart_retains_ambiguous_pending(self):
        cycle,path=self.cycle([])
        self.store.set_intent(cycle,1,'detain',{'reason':'operator review'})
        self.store.close()
        self.store=Store(self.root/'uarm.db')
        self.assertEqual(self.store.intent(cycle,1)['intent'],'detain')
        self.assertTrue(path.is_file())
        target=self.released/'movies'/'Film'/'Film.mkv'
        target.parent.mkdir(parents=True)
        pending=target.parent/('.pending-'+cycle+'-1')
        pending.hardlink_to(path)
        self.store.db.execute("UPDATE sources SET state='released',released_path=? WHERE cycle_id=?",
                              (str(target),cycle))
        self.store.db.commit()
        process_requests(self.root,self.released)
        self.assertFalse(target.exists()) # Cannot distinguish crash from external helper move.
        self.assertTrue(pending.exists())
        self.assertTrue(path.exists())
        record=json.loads(self.store.cycle(cycle)['evidence'])
        self.assertEqual(record['publication_recovery_1']['status'],'requires_manual_review')

    def fallback_config(self):
        return load(self.root/'.env',environ={'UARM_STATE':str(self.root),
            'UARM_IDENTITY_FALLBACK_PROVIDER':'openai-compatible',
            'UARM_IDENTITY_FALLBACK_MODEL':'stronger',
            'UARM_IDENTITY_FALLBACK_URL':'https://fallback.invalid/v1/chat/completions',
            'UARM_IDENTITY_FALLBACK_API_KEY_FILE':str(self.root/'key')})

    def test_blind_answer_saved_before_context_and_unexplained_reconciliation_is_blind_only(self):
        cycle,_=self.cycle([])
        calls=[]
        def answer(prompt, photos):
            calls.append(prompt)
            if len(calls)==2:
                self.assertIn('third_blind',json.loads(self.store.cycle(cycle)['evidence']))
            return '{"category":"movie","title":"Third"}'
        third=ThirdEngine(self.fallback_config(),request=answer)
        result=third.verify(self.store,cycle,[obs('primary',category='movie',title='One')],[],
                            constraints={'disc_format':'dvd'})
        self.assertEqual(result['status'],'blind_only')
        self.assertEqual(len(calls),2)
        self.assertNotIn('One',calls[0])  # Blind: the primary answer is not shown.
        self.assertIn('third_blind',json.loads(self.store.cycle(cycle)['evidence']))

    def test_unavailable_required_fallback_detains(self):
        cycle,path=self.cycle([primary(category='movie',title='Film')])  # No OCR support.
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released))[0]
        self.assertEqual(result['classification'],'REMAIN_DETAINED')
        self.assertTrue(any('identity fallback required but unavailable' in b for b in result['blockers']))
        self.assertTrue(path.exists())
        broken=ThirdEngine(self.fallback_config(),request=lambda *_: (_ for _ in ()).throw(OSError('down')))
        other,path=self.cycle([primary(category='movie',title='Film')],photo_content=b'other')
        result=asyncio.run(assess(self.store,other,publish_root=self.released,third=broken))[0]
        self.assertEqual(result['classification'],'REMAIN_DETAINED')
        self.assertEqual(result['third']['status'],'unavailable')
        self.assertTrue(path.exists())

    def test_fallback_blind_confirmation_supports_publication(self):
        cycle,path=self.cycle([primary(category='movie',title='Film')])
        answers=iter(['{"category":"movie","title":"Film"}',
            json.dumps({'category':'movie','title':'Film',
                        'reasoning':'The photographed label spells FILM in large letters.'})])
        third=ThirdEngine(self.fallback_config(),request=lambda *_: next(answers))
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released,third=third))[0]
        self.assertEqual(result['classification'],'AUTO_PUBLISH',result['blockers'])
        self.assertEqual(result['field_evidence']['support']['title']['sources'],['fallback','primary'])

    def test_fallback_that_changes_its_mind_does_not_support(self):
        cycle,path=self.cycle([primary(category='movie',title='Film')])
        answers=iter(['{"category":"movie","title":"Other Film"}',
            json.dumps({'category':'movie','title':'Film',
                        'reasoning':'After seeing the evidence I agree with the label reading.'})])
        third=ThirdEngine(self.fallback_config(),request=lambda *_: next(answers))
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released,third=third))[0]
        self.assertEqual(result['classification'],'REMAIN_DETAINED')
        self.assertTrue(path.exists())

    def test_fallback_is_not_called_when_identity_is_supported(self):
        cycle,_=self.cycle([primary('FILM',category='movie',title='Film')])
        called=[]
        third=ThirdEngine(self.fallback_config(),request=lambda *a: called.append(a) or '{}')
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released,third=third))[0]
        self.assertEqual(result['classification'],'AUTO_PUBLISH',result['blockers'])
        self.assertEqual(called,[])

    def test_reassessment_reuses_fallback_and_changed_photo_cannot_retry(self):
        cycle, path = self.cycle([primary(category='movie', title='Film')], complete=False)
        calls = []
        def answer(*_):
            calls.append(1)
            return json.dumps({'category': 'movie', 'title': 'Film',
                               'reasoning': 'The photographed label visibly spells FILM.'})
        third = ThirdEngine(self.fallback_config(), request=answer)
        first = asyncio.run(assess(self.store, cycle, publish_root=self.released, third=third))[0]
        self.assertEqual(first['third']['status'], 'resolved')
        # Reopen the store to exercise durable reuse rather than process-local caching.
        self.store.close()
        self.store = Store(self.root/'uarm.db')
        second = asyncio.run(assess(self.store, cycle, publish_root=self.released, third=third))[0]
        self.assertEqual(second['third'], first['third'])
        self.assertEqual(len(calls), 2)  # Blind plus reconciliation, once total.
        scope = json.loads(self.store.cycle(cycle)['evidence'])
        Path(scope['snapshot_reference']).write_bytes(b'changed photo')
        third_result = asyncio.run(assess(self.store, cycle,
            publish_root=self.released, third=third))[0]
        self.assertEqual(third_result['third']['status'], 'unavailable')
        self.assertEqual(len(calls), 2)
        self.assertTrue(path.exists())

    def test_interrupted_fallback_is_not_retried(self):
        cycle, _ = self.cycle([primary(category='movie', title='Film')])
        self.store.record(cycle, 'identity_fallback_attempt',
                          {'status': 'started', 'input_sha256': 'unknown'})
        calls = []
        third = ThirdEngine(self.fallback_config(), request=lambda *a: calls.append(a))
        result = asyncio.run(assess(self.store, cycle, publish_root=self.released, third=third))[0]
        self.assertEqual(result['classification'], 'REMAIN_DETAINED')
        self.assertEqual(calls, [])

    def test_recorded_weak_or_interrupted_engram_is_not_reimported(self):
        from unittest.mock import Mock
        for recorded in ('weak', 'started', 'unavailable'):
            with self.subTest(recorded=recorded):
                cycle, _ = self.cycle([primary(category='tv', series='Star Trek', season=1, disc=1)],
                                      complete=False, photo_content=recorded.encode())
                self.store.db.execute("UPDATE cycles SET category='tv' WHERE id=?", (cycle,))
                self.store.db.commit()
                if recorded == 'weak':
                    self.store.record(cycle, 'engram_verification',
                                      engram_record(1, confidence=.726, votes=6))
                else:
                    self.store.record(cycle, 'engram_source_1', {'status': recorded})
                engram = Mock()
                asyncio.run(assess(self.store, cycle, publish_root=self.released, engram=engram))
                engram.analyze.assert_not_called()

    def test_engram_mapping_cannot_disagree_with_explicit_assignment(self):
        cycle, _ = self.cycle([primary('STAR TREK\nSEASON 1\nDISC 1',
            category='tv', series='Star Trek', season=1, disc=1)], complete=False)
        self.store.db.execute("UPDATE cycles SET category='tv' WHERE id=?", (cycle,))
        self.store.db.commit()
        self.store.record(cycle, 'engram_verification', engram_record(1))
        result = asyncio.run(assess(self.store, cycle, publish_root=self.released,
                                    explicit_assignments={1: 17}))[0]
        self.assertIn('Engram mapping contradicts explicit or presentation episode', result['blockers'])
        self.assertIsNone(result['engram_mapping_accepted'])

    def test_pending_manual_action_rejects_double_click(self):
        cycle, path = self.cycle([])
        first = request(self.root, self.store, cycle, 1, 'delete')
        with self.assertRaisesRegex(ValueError, 'already pending'):
            request(self.root, self.store, cycle, 1, 'delete')
        self.assertTrue(path.exists())
        entry = json.loads((self.root/'manual-requests'/(first['id']+'.json')).read_text())
        entry['id'] = '0' * 32
        with self.assertRaisesRegex(ValueError, 'superseded'):
            apply(self.root, self.store, entry, self.released)
        self.assertTrue(path.exists())

    def test_delete_retains_metadata_actor_and_technical_evidence(self):
        cycle, path = self.cycle([])
        first = request(self.root, self.store, cycle, 1, 'delete', actor='reviewer')
        entry = json.loads((self.root/'manual-requests'/(first['id']+'.json')).read_text())
        apply(self.root, self.store, entry, self.released)
        self.assertFalse(path.exists())
        source = self.store.source(cycle, 1)
        self.assertEqual(source['state'], 'deleted')
        self.assertFalse(json.loads(source['evidence'])['retained_media'])
        self.assertIn('sha256', json.loads(source['evidence']))
        audit = json.loads(self.store.cycle(cycle)['evidence'])['manual_deleted_1']
        self.assertEqual(audit['actor'], 'reviewer')
        self.assertIn('at', audit)
        with self.assertRaises(ValueError):
            request(self.root, self.store, cycle, 1, 'delete')

    def test_multi_angle_completeness_never_silently_accepts_one_version(self):
        cycle, _ = self.cycle([])
        self.store.record(cycle, 'source_plan', {'selected':[1], 'deferred':[],
            'title_decisions':[{'source_id':1, 'angle':1, 'playlist':'00000.mpls'}]})
        self.assertTrue(completeness(self.store, cycle, 'tv'))
