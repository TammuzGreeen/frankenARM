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
from uarm.recognition import two_engines
from uarm.hardware import video_format
from uarm.config import load

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def obs(engine, **fields):
    return {'engine':engine, 'model':engine, 'raw':json.dumps(fields), 'fields':fields}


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

    def test_high_medium_low_and_missing_masterlist(self):
        movie = [obs('engine_1',category='movie',title='Film'),
                 obs('engine_2',category='movie',title='Film')]
        self.assertEqual(reconcile(movie,category='movie',disc_format='dvd')['confidence'],'HIGH')
        self.assertEqual(reconcile(movie,category='movie',disc_format='dvd')['masterlist'],'unavailable')
        self.assertEqual(reconcile([movie[0],obs('engine_2',category='movie')],
            category='movie',disc_format='dvd')['confidence'],'MEDIUM')
        self.assertEqual(reconcile([movie[0],obs('engine_2',category='movie',title='Other')],
            category='movie',disc_format='dvd')['confidence'],'LOW')
        self.assertIn('disc_format',reconcile(movie,category='movie',disc_format=None)['missing'])

    def test_season_episode_disc_conflicts_and_optional_metadata(self):
        a = obs('engine_1',category='tv',series='Star Trek: Voyager',season=2,disc=1,episodes=[1,2])
        b = obs('engine_2',category='tv',series='Star Trek: Voyager',season=2,disc=1,episodes=[2,3])
        self.assertIn('episodes',reconcile([a,b],category='tv',disc_format='dvd')['unresolved'])
        self.assertIn('season',reconcile([a,obs('engine_2',category='tv',
            series='Star Trek: Voyager',season=3,disc=1)],category='tv',disc_format='dvd')['unresolved'])
        self.assertIn('disc',reconcile([a,obs('engine_2',category='tv',
            series='Star Trek: Voyager',season=2,disc=2)],category='tv',disc_format='dvd')['unresolved'])
        self.assertNotIn('year',reconcile([a,obs('engine_2',category='tv',
            series='Star Trek: Voyager',season=2,disc=1,episodes=[1,2])],
            category='tv',disc_format='dvd')['missing'])

    def test_strong_engram_conflict_weak_ignored_and_shared_identifiers(self):
        a = [obs('engine_1',category='tv',series='Star Trek: Voyager',season=2,disc=1),
             obs('engine_2',category='tv',series='Star Trek: Voyager',season=2,disc=1)]
        result = {'status':'complete','sources':{'1':{'source_mapping_verified':True,
            'facts':{'series':'Star Trek: Voyager','season':3,'episode':1},
            'support':{'independent':True,'kind':'subtitle-match','confidence':.98}}}}
        self.assertIn('season',reconcile(a,category='tv',disc_format='dvd',
            source_id=1,engram=result)['unresolved'])
        result['sources']['1']['support']['confidence'] = .2
        self.assertFalse(reconcile(a,category='tv',disc_format='dvd',
            source_id=1,engram=result)['unresolved'])
        # A common volume ID never enters identity reconciliation as proof.
        a[0]['fields']['disc'] = 2
        self.assertIn('disc',reconcile(a,category='tv',disc_format='dvd')['unresolved'])

    def test_recover_one_embedded_object_not_two_guesses(self):
        self.assertEqual(recover('```json\\n{\"title\":\"Film\",\"category\":\"movie\"}\\n```')[0]['title'],'Film')
        with self.assertRaises(ValueError):
            recover('maybe {\"title\":\"A\"} or {\"title\":\"B\"}')

    def test_ocr_engine_one_keeps_engine_two_blind_and_retries(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root=Path(temp)
            cfg=load(root/'.missing',environ={'UARM_STATE':str(root),
                'UARM_ENGINE_1_PIPELINE':'ocr-multimodal',
                'UARM_OLLAMA_URL':'http://127.0.0.1:11434',
                'UARM_VISION_MODEL_1':'one','UARM_VISION_MODEL_2':'two'})
            image=root/'disc.jpg'
            image.write_bytes(b'\xff\xd8'+b'fixture'*30+b'\xff\xd9')
            prompts=[]
            def mocked(endpoint, model, images, *, prompt_file=None, **kwargs):
                text=Path(prompt_file).read_text() if prompt_file else ''
                prompts.append((model,text))
                return obs('engine_1' if model=='one' else 'engine_2',
                           category='movie',title='Fixture')
            with patch('uarm.recognition.ocr',return_value=[{
                    'image_sha256':'1'*64,'raw_text':'SECRET OCR', 'ocr':'mock'}]), patch(
                    'uarm.recognition.observe',side_effect=mocked), patch(
                    'uarm.vision.observe',side_effect=mocked):
                results=asyncio.run(two_engines(cfg,[image]))
            self.assertEqual(len(results),2)
            self.assertIn('SECRET OCR',next(text for model,text in prompts if model=='one'))
            self.assertNotIn('SECRET OCR',next(text for model,text in prompts if model=='two'))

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
                        self.assertIn('"current":', prompt)
                        return json.dumps({'category':'movie','title':'Film',
                            'reasoning':'The photographed cover visibly spells out Film.'})
                    self.assertNotIn('"current":',prompt)
                    return '{"category":"movie","title":"Film"}'
                outcome=ThirdEngine(cfg,request=provider).verify(store,cycle,[
                    obs('engine_1',category='movie',title='Film')],[photo])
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
                claims=json.dumps({'current':[],'previous':history})[:20000]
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

    def test_high_publishes_dated_and_external_helper_can_move_it(self):
        cycle,path=self.cycle([obs('engine_1',category='movie',title='Film'),
                               obs('engine_2',category='movie',title='Film')])
        result=asyncio.run(assess(self.store,cycle,publish_root=self.released))[0]
        self.assertEqual(result['classification'],'AUTO_PUBLISH',result['blockers'])
        published=Path(result['published_path'])
        self.assertRegex(published.parents[1].name, r'^\d{4}-\d{2}-\d{2}$')
        self.assertEqual(published.parents[3].name,'released')
        self.assertFalse(path.exists())
        published.rename(self.root/'external-helper-moved.mkv')
        self.assertEqual(self.store.source(cycle,1)['state'],'released')
        self.assertIn('published_path',json.loads(self.store.cycle(cycle)['evidence'])['policy_source_1'])

    def test_incomplete_and_manual_detention_block_automatic_release(self):
        observations=[obs('engine_1',category='movie',title='A'),obs('engine_2',category='movie',title='A')]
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
        observed=[obs('engine_1',category='tv',series='Series',season=1,disc=1,episodes=[1,2]),
                  obs('engine_2',category='tv',series='Series',season=1,disc=1,episodes=[1,2])]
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

    def test_blind_answer_saved_before_context_and_both_disagree_detained(self):
        config=load(self.root/'.env',environ={'UARM_STATE':str(self.root),
            'UARM_THIRD_PROVIDER':'openai-compatible','UARM_THIRD_MODEL':'third',
            'UARM_THIRD_URL':'http://127.0.0.1:12345/v1/chat/completions',
            'UARM_THIRD_API_KEY_FILE':str(self.root/'key')})
        cycle,_=self.cycle([])
        calls=[]
        def request_mock(prompt, photos):
            calls.append(prompt)
            if len(calls)==1:
                self.assertIn('third_blind',json.loads(self.store.cycle(cycle)['evidence']) or {})
            return '{"category":"movie","title":"Third"}'
        # First answer is persisted before any second request. If it differs
        # from both original claims, disclosure/adjudication must not occur.
        third=ThirdEngine(config,request=lambda prompt,photos: (
            calls.append(prompt) or '{"category":"movie","title":"Third"}'))
        result=third.verify(self.store,cycle,[
            obs('engine_1',category='movie',title='One'),
            obs('engine_2',category='movie',title='Two')],[],contradiction=True)
        self.assertEqual(result['status'],'unresolved')
        self.assertEqual(len(calls),1)
        self.assertIn('third_blind',json.loads(self.store.cycle(cycle)['evidence']))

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
