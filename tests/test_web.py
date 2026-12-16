import shutil
import asyncio
import base64
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from presentation_fixtures import confirm_single
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from uarm.web import App
from uarm.disc_dataset import FIELDS
from uarm.store import Store
from uarm.hardware import DriveLease
from uarm.runtime import durable_json

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class WebTests(unittest.TestCase):
    def test_saved_identity_preview_requires_separate_publish_and_rejects_stale_tokens(self):
        from uarm.workflow import destination
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('/dev/fixture', 'tv', {'simulated': False})
            store.state(cycle, 'review')
            facts = {'source_id': 0, 'series': 'Fixture', 'season': 1, 'episode': 7}
            store.reserve(cycle, 0, Path(self.tmp.name) / 'not-mounted.mkv')
            store.source_state(cycle, 0, 'complete', {'bytes': 1, 'sha256': 'x' * 64})
            store.set_intent(cycle, 0, 'correct', {'request_id': None, 'category': 'tv', 'facts': facts})
        preview = self.post('/api/manual/preview-corrected', {'cycle': cycle})
        self.assertEqual(preview['items'][0]['filename'], str(destination('tv', facts, 0)))
        self.assertTrue(preview['host_verification_pending'])
        self.assertFalse((Path(self.tmp.name) / 'manual-requests').exists())
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            newer = {**facts, 'episode': 8}
            store.set_intent(cycle, 0, 'correct', {'request_id': None, 'category': 'tv', 'facts': newer})
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/manual/publish-preview', {'cycle': cycle, 'preview_token': preview['preview_token']})
        self.assertEqual(error.exception.code, 409); error.exception.close()
        self.assertFalse((Path(self.tmp.name) / 'manual-requests').exists())
        fresh = self.post('/api/manual/preview-corrected', {'cycle': cycle})
        result = self.post('/api/manual/publish-preview', {'cycle': cycle, 'preview_token': fresh['preview_token']})
        self.assertEqual(result['items'][0]['state'], 'requested')
        identifier = result['items'][0]['id']
        queued = json.loads((Path(self.tmp.name) / 'manual-requests' / (identifier + '.json')).read_text())
        self.assertEqual(queued['facts']['episode'], 8)
        self.assertEqual(queued['action'], 'release_corrected')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/manual/publish-preview', {'cycle': cycle, 'preview_token': fresh['preview_token']})
        self.assertEqual(error.exception.code, 409); error.exception.close()
        self.assertEqual(len(list((Path(self.tmp.name) / 'manual-requests').glob('*.json'))), 1)

    def test_saved_identity_preview_excludes_deferred_failed_and_simulated(self):
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('/dev/fixture', 'tv', {'simulated': False, 'source_plan': {'deferred': [0]}})
            store.state(cycle, 'review')
            for sid in (0, 1):
                store.reserve(cycle, sid, Path(self.tmp.name) / f'not-mounted-{sid}.mkv')
                if sid == 0:
                    store.source_state(cycle, sid, 'complete', {})
                else:
                    store.source_state(cycle, sid, 'failed', {'error': 'fixture failure'})
            simulated = store.create('fixture-simulated', 'tv', {'simulated': True})
            store.state(simulated, 'review')
        preview = self.post('/api/manual/preview-corrected', {'cycle': cycle})
        self.assertFalse(any(i['eligible'] for i in preview['items']))
        result = self.post('/api/manual/publish-preview', {'cycle': cycle, 'preview_token': preview['preview_token']})
        self.assertTrue(all(i['state'] == 'skipped' for i in result['items']))
        self.assertFalse((Path(self.tmp.name) / 'manual-requests').exists())
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/manual/preview-corrected', {'cycle': simulated})
        self.assertEqual(error.exception.code, 409); error.exception.close()

    def test_cycle_exposes_observation_only_video_metadata(self):
        from uarm.video_metadata import KEY, record_recognition, scan_report
        from uarm.scan import Title
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('/dev/fixture', 'movie')
            store.record(cycle, KEY, scan_report(
                cycle, [Title(1, 7200)], {2: 'Unverified label'}, None, None))
            record_recognition(store, cycle, [])
            expected = json.loads(store.cycle(cycle)['evidence'])[KEY]
        response = self.get('/api/cycles/' + cycle)
        self.assertEqual(response['evidence'][KEY], expected)
        self.assertEqual(response['category'], 'movie')
        self.assertEqual(response['evidence'][KEY]['recognition']['status'], 'unavailable')

    def test_history_sort_never_includes_wide_evidence_rows(self):
        """Sorting whole rows spills to a temp file, which fails on the read-only container."""
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            ids = [store.create(f'/dev/fixture{n}', 'movie') for n in range(3)]
            for cycle in ids:
                store.record(cycle, 'padding', 'x' * 300_000)
        statements = []
        original = Store.__init__

        def traced(store, *args, **kwargs):
            original(store, *args, **kwargs)
            store.db.set_trace_callback(statements.append)
        with patch.object(Store, '__init__', traced):
            page = self.get('/api/history?limit=2&offset=1')
            everything = self.get('/api/history')
        self.assertEqual(len(page['items']), 2)
        self.assertEqual([r['id'] for r in page['items']],
                         [r['id'] for r in everything['items']][1:3])
        self.assertEqual({r['id'] for r in everything['items']}, set(ids))
        sorts = [s for s in statements if 'ORDER BY created_at' in s]
        self.assertTrue(sorts)
        for statement in sorts:
            self.assertNotIn('*', statement)

    def test_masterlist_import_never_inherits_approval_or_scope(self):
        document = {'id': 'fixture', 'series': 'Star Trek: Voyager', 'season': 1,
                    'approved': True, 'provenance': 'operator-confirmed',
                    'scan_sha256': 'x' * 64,
                    'discs': [{'number': 1, 'episodes': [{'number': 1, 'title': 'Caretaker'}]}]}
        result = self.post('/api/masterlists/import', {'document': document})
        self.assertEqual(result['publication_status'], 'unverified; no publication authority')
        saved = json.loads((Path(self.tmp.name) / 'masterlists' / result['file']).read_text())
        self.assertEqual(saved['provenance'], 'operator-confirmed')
        self.assertIn('scan_sha256', saved)  # Lossless archive, not policy approval.
        refs = self.get('/api/masterlists')['items']
        self.assertFalse(refs[0]['trusted'])
        self.assertEqual(refs[0]['facts']['series'], 'Star Trek: Voyager')
        self.assertEqual(refs[0]['episode_names']['1'], 'Caretaker')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/masterlists/import', {'document': document})
        self.assertEqual(error.exception.code, 400); error.exception.close()

    def test_disc_mapping_proposal_and_one_click_confirmation(self):
        document = {'id': 'fixture-s1d4', 'facts': {'media_type': 'tv', 'series': 'Star Trek: The Original Series',
                    'season': 1, 'disc': 4}, 'provenance': ['test-only'],
                    'descriptive_disc': {'canonical_name': 'TOS S1D4', 'angle_versions': ['enhanced', 'original'],
                                         'catalogue_contents': ['Balance of Terror', 'Shore Leave']}}
        self.post('/api/masterlists/import', {'document': document})
        titles = [{'source_id': i, 'attributes': {'9': '0:50:30', '16': f'0000{i // 2}.mpls'}} for i in range(4)]
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('/dev/sr0', 'movie', {'simulated': False, 'video_metadata_observations': {
                'scan': {'titles': titles}}, 'video_catalogue_search': {'parsed': {
                    'identity': 'Star Trek', 'season': 1, 'disc': 4}}})
            store.state(cycle, 'review')
        proposal = self.get('/api/disc-mapping?cycle=' + cycle)
        self.assertEqual(proposal['status'], 'proposed')
        self.assertEqual(proposal['rows'][1]['versions'], {'2': 'enhanced', '3': 'original'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.get('/api/disc-mapping?cycle=' + '0' * 32)
        self.assertEqual(error.exception.code, 404); error.exception.close()
        body = {'cycle': cycle, 'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 4,
                'assignments': [{'sources': r['sources'], 'title': r['title'], 'number': None,
                                 'versions': r['versions']} for r in proposal['rows']]}
        result = self.post('/api/disc-mapping/confirm', body)
        self.assertFalse(result['mapping']['authoritative_for_publication'])
        self.assertEqual(self.get('/api/disc-mapping?cycle=' + cycle)['confirmed']['actor'], 'local-operator')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/disc-mapping/confirm', {**body, 'assignments': [{'sources': [9], 'title': 'x'}]})
        self.assertEqual(error.exception.code, 409); error.exception.close()

    def test_masterlist_export_and_local_discdb_status(self):
        document = {'id': 'fixture', 'facts': {'media_type': 'tv', 'series': 'Fixture',
                    'season': 1, 'disc': 2}, 'sources': {'0': {'source_id': 0, 'episode': 1}},
                    'provenance': ['test-only']}
        self.post('/api/masterlists/import', {'document': document})
        with urllib.request.urlopen(self.base + '/api/masterlists/export?id=fixture&format=json') as reply:
            exported = json.load(reply)
        self.assertEqual(exported, document)
        with urllib.request.urlopen(self.base + '/api/masterlists/export?id=fixture&format=yaml') as reply:
            self.assertIn(b'Fixture', reply.read())
        with urllib.request.urlopen(self.base + '/api/masterlists/export') as reply:
            self.assertEqual(reply.headers['Content-Type'], 'application/zip')
        status = self.post('/api/masterlists/discdb-export', {'id': 'all'})
        self.assertEqual(status['compatible'], 0)
        self.assertIn('fixture', status['errors'])
        self.assertEqual(self.get(status['url'])['supported_engram_write_api'], False)
        yaml_text = 'id: yaml-fixture\nfacts:\n  media_type: movie\n  title: Sample Film\nprovenance:\n  - fixture only\n'
        imported = self.post('/api/masterlists/import', {'text': yaml_text, 'format': 'yaml'})
        self.assertEqual(imported['publication_status'], 'unverified; no publication authority')
        self.assertIn('yaml-fixture', [r['id'] for r in self.get('/api/masterlists')['items']])

    def test_confirm_click_saves_episodes_and_special_end_to_end(self):
        """Synthetic import -> HTTP proposal -> actual UI submit -> HTTP -> DB."""
        for disc, (explicit, select) in enumerate(((True, False), (False, True), (False, False)), 4):
            with self.subTest(explicit=explicit, select=select):
                document = {'id': f'fixture-special-{disc}', 'facts': {
                    'media_type': 'tv', 'series': 'Star Trek', 'season': 1,
                    'disc': disc}, 'provenance': ['test-only'],
                    'episode_names': {'14': 'Balance of Terror', '15': 'Shore Leave'},
                    'descriptive_disc': {'playlist_map': {'00000.mpls': 15, '00001.mpls': 14},
                        'catalogue_items': [{'kind': 'Extras', 'title': 'Special',
                                             **({'playlist': '00009.mpls'} if explicit else {})}]}}
                self.post('/api/masterlists/import', {'document': document})
                titles = [{'source_id': i, 'attributes': {'9': '0:50:30', '16': f'0000{i // 2}.mpls'}}
                          for i in range(4)]
                titles += [{'source_id': 4, 'attributes': {'9': '0:02:30', '16': '00009.mpls'}}]
                with Store(Path(self.tmp.name) / 'uarm.db') as store:
                    cycle = store.create('/dev/fixture', 'movie', {'simulated': False,
                        'video_metadata_observations': {'scan': {'titles': titles}},
                        'video_catalogue_search': {'parsed': {'identity': 'Star Trek',
                            'season': 1, 'disc': disc}}})
                    store.state(cycle, 'review')
                run = subprocess.run(['node', str(STATE.parent / 'tests/test_disc_mapping_ui.js'),
                    '--api', self.base, cycle, '[4]' if explicit else '',
                    '[4]' if select else ''], capture_output=True, text=True, timeout=20)
                self.assertEqual(run.returncode, 0, run.stderr)
                displayed = json.loads(run.stdout)['assignments']
                assigned = explicit or select
                self.assertEqual([a['number'] for a in displayed], [15, 14] + ([None] if assigned else []))
                with Store(Path(self.tmp.name) / 'uarm.db') as store:
                    row = store.cycle(cycle)
                    saved = json.loads(row['evidence'])
                    mapping = saved['operator_mapping']
                    self.assertEqual([a['sources'] for a in mapping['assignments']],
                                     [[0, 1], [2, 3]] + ([[4]] if assigned else []))
                    if assigned:
                        self.assertEqual(mapping['assignments'][-1]['title'], 'Special')
                        self.assertEqual(mapping['assignments'][-1]['kind'], 'extra')
                    self.assertEqual(saved['operator_findings']['facts']['episodes'], [14, 15])
                    self.assertFalse(mapping['authoritative_for_publication'])
                    self.assertEqual(store.sources(cycle), [])
                    self.assertEqual(row['state'], 'review')
                    self.assertNotIn('presentation_manifest', saved)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as response:
            return json.load(response)

    def post(self, path, data, origin=None):
        request = urllib.request.Request(self.base + path, json.dumps(data).encode(),
                   {'Content-Type': 'application/json', **({'Origin': origin} if origin else {})})
        with urllib.request.urlopen(request) as response:
            return json.load(response)

    def test_local_dashboard_history_and_review(self):
        with urllib.request.urlopen(self.base) as response:
            html = response.read()
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertIn(b'Universal Autonomous Ripping Machine', html)
            self.assertIn(b'id="camera-tile"', html)
            self.assertIn(b'id="live-preview"', html)
        self.assertEqual(self.get('/api/status')['drive'], 'no approved host drive reported')
        self.assertEqual(self.get('/api/status')['host_supervisor']['drive_availability'],
                         'not independently measured by Web')
        self.assertNotIn(b'benchmark', html.lower())
        self.assertNotIn(b'SOFTWARE-ONLY DEVELOPMENT', html)
        with self.assertRaises(urllib.error.HTTPError) as removed:
            self.post('/api/benchmark/mode', {'enabled': True})
        self.assertEqual(removed.exception.code, 404)
        removed.exception.close()
        self.post('/api/simulate', {'category': 'movie'})
        for _ in range(40):
            rows = self.get('/api/history?limit=2')['items']
            if rows and rows[0]['state'] == 'review':
                break
            time.sleep(.1)
        self.assertEqual(rows[0]['state'], 'review')
        cycle = rows[0]['id']
        job = self.get('/api/cycles/' + cycle)
        self.assertEqual(job['sources'][0]['state'], 'complete')
        self.assertIn('DETAINED_', job['sources'][0]['path'])
        assignment = {'cycle': cycle, 'source_id': 0, 'category': 'movie',
                      'facts': {'title': 'Manual Film', 'source_id': 0}}
        preview = self.post('/api/preview', assignment)
        self.assertIn('Manual Film.mkv', preview['filename'])
        assignment['preview_token'] = preview['preview_token']
        self.assertIn('released-simulated', self.post('/api/release', assignment)['filename'])
        self.assertEqual(self.get('/api/cycles/' + cycle)['sources'][0]['state'], 'released')

    def test_cross_origin_and_bad_cycle_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/simulate', {'category': 'tv'}, origin='https://bad.example')
        self.assertEqual(err.exception.code, 403)
        err.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.get('/api/cycles/../not-a-cycle')
        self.assertIn(err.exception.code, (400, 404))
        err.exception.close()

    def test_hardware_endpoint_disabled_by_default(self):
        self.assertFalse(self.get('/api/status')['hardware_armed'])
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/physical/start', {'category': 'movie'})
        self.assertEqual(err.exception.code, 403)
        err.exception.close()

    def test_diagnostic_mode_requires_explicit_entry_and_blocks_mode_change_during_cycle(self):
        root = Path(self.tmp.name) / 'runtime'
        draft = self.post('/api/dataset/new', {})['draft_id']
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/dataset/capture', {'draft_id': draft})
        self.assertEqual(err.exception.code, 409)
        err.exception.close()
        self.assertTrue(self.post('/api/diagnostic/mode', {'enabled': True})['enabled'])
        (root / 'cycle-active.json').write_text('{"run_id":"fixture"}')
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/diagnostic/mode', {'enabled': False})
        self.assertEqual(err.exception.code, 409)
        err.exception.close()
        (root / 'cycle-active.json').unlink()
        self.assertFalse(self.post('/api/diagnostic/mode', {'enabled': False})['enabled'])

    def test_host_startup_blocker_shows_specific_recovery_in_web_status(self):
        root = Path(self.tmp.name) / 'runtime'
        durable_json(root / 'monitor-status.json', {'state': 'blocked', 'mode': 'production',
            'at': time.time(), 'error': 'startup dependency checks failed',
            'recovery': ['set UARM_DRIVE to the qualified device node',
                         'verify the local Ollama URL and installed models']})
        status = self.get('/api/status')
        self.assertIn('set UARM_DRIVE to the qualified device node',
                      status['production_blockers'])
        self.assertIn('verify the local Ollama URL and installed models',
                      status['production_blockers'])

    def test_waiting_for_optical_drive_shows_live_waiting_state(self):
        root = Path(self.tmp.name) / 'runtime'
        durable_json(root / 'monitor-status.json', {
            'state': 'waiting_for_optical_drive', 'mode': 'production', 'at': time.time(),
            'error': 'Waiting for optical drive',
            'recovery': ['reconnect the approved optical drive']})
        status = self.get('/api/status')
        self.assertEqual(status['host_supervisor']['state'], 'waiting_for_optical_drive')
        self.assertIn('Waiting for optical drive', status['production_blockers'])
        self.assertNotIn('host hardware supervisor is not reporting a current heartbeat',
                         status['production_blockers'])
        with urllib.request.urlopen(self.base + '/app.js') as response:
            self.assertIn(b'Waiting for optical drive', response.read())

    def test_status_reports_the_last_disc_outcome(self):
        self.assertIsNone(self.get('/api/status')['last_disc'])
        record = {'outcome': 'nothing_extracted', 'reason': 'Title #1 was skipped', 'at': 1.0}
        durable_json(Path(self.tmp.name) / 'runtime' / 'last-disc.json', record)
        self.assertEqual(self.get('/api/status')['last_disc'], record)

    def test_dataset_screen_capture_retakes_and_save_never_calls_hardware(self):
        with urllib.request.urlopen(self.base) as response:
            html = response.read()
            self.assertIn(b'Physical-disc dataset capture', html)
            self.assertNotIn(b'dataset-disc-attest', html)
            self.assertIn(b'dataset-extra-fields', html)
            self.assertIn(b'dataset-advanced-fields', html)
            self.assertIn(b'Enter only what you know', html)
        with urllib.request.urlopen(self.base+'/app.js') as response:
            script = response.read()
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertIn(b'image.naturalWidth', script)
            self.assertIn(b'additional_fields:additionalFields', script)
            self.assertNotIn(b'dataset-disc-attest', script)
            self.assertIn(b'AbortController', script)
            self.assertIn(b'Saving disc and ground truth', script)
            self.assertIn(b'field-error', script)
            self.assertIn(b"$('dataset-category').value", script)
            self.assertIn(b"if (activeTab === 'dataset') {", script)
            self.assertIn(b'Dataset saves have separate confirmation', script)
            self.assertNotIn(b'Cannot reach UARM:', script)
            self.assertIn(b"['media_type','franchise'].includes(name)", script)
            self.assertIn(b"-inspection.jpg?v=", script)
            self.assertIn(b'image.naturalWidth', script)
            self.assertNotIn(b"fieldControl('franchise'", script)
        draft = self.post('/api/dataset/new', {})['draft_id']
        self.post('/api/diagnostic/mode', {'enabled':True})
        self.assertEqual(self.get('/api/dataset/save-status?draft_id='+draft)['state'], 'draft')
        jpeg = b'\xff\xd8' + b'fixture-webcam-frame' * 50 + b'\xff\xd9'
        camera = {'camera_device':'/dev/video0', 'width':3840,'height':2160,
                  'captured_utc':'2026-11-09T00:00:00+00:00','full_frame_unprocessed':True,
                  'negotiated':{'width':3840,'height':2160,'fps':15,'pixel_format':'MJPG'},
                  'qualification':{'status':'qualified','stable_count':16,'frames_examined':31,
                                   'selected_metrics':{'sharpness':730,'stable':True}}}
        inspection = b'\xff\xd8' + b'rotated-frame' * 50 + b'\xff\xd9'
        with patch('uarm.web.capture_host_frame', return_value=(jpeg, camera, inspection, inspection)) as capture:
            first = self.post('/api/dataset/capture', {'draft_id':draft})
            second = self.post('/api/dataset/capture', {'draft_id':draft})
        self.assertEqual(capture.call_count, 2)
        self.post('/api/dataset/delete', {'draft_id':draft, 'image_id':second['image_id']})
        with urllib.request.urlopen(self.base+f'/api/dataset/draft/{draft}/{first["image_id"]}.jpg') as response:
            self.assertEqual(response.read(), jpeg)
        with urllib.request.urlopen(self.base+f'/api/dataset/draft/{draft}/{first["image_id"]}-inspection.jpg') as response:
            self.assertEqual(response.read(), inspection)
        with urllib.request.urlopen(self.base+f'/api/dataset/draft/{draft}/{first["image_id"]}-crop.jpg') as response:
            self.assertEqual(response.read(), inspection)
        fields = {name:{'status':'unknown','value':None,'source':None} for name in FIELDS}
        fields['media_type'] = {'status':'validated','value':'movie',
            'source':{'kind':'visible','image_id':first['image_id']}}
        fields['title'] = {'status':'validated','value':'Fixture Disc',
            'source':{'kind':'independent','reference':'Operator catalogue entry 12'}}
        payload = {'draft_id':draft,'fields':fields,'disc_format':{'status':'validated','value':'blu-ray',
                   'source':{'kind':'visible','image_id':first['image_id']}},
                    'printed_identifier':None,'notes':'Fixture only; no physical media'}
        saved = self.post('/api/dataset/save', payload)
        self.assertEqual(saved['images'], 1)
        self.assertEqual(self.get('/api/dataset/save-status?draft_id='+draft)['state'], 'saved')
        self.assertEqual(self.get('/api/dataset/save-status?draft_id='+draft)['images'], 1)
        with self.assertRaises(urllib.error.HTTPError) as duplicate:
            self.post('/api/dataset/save', payload)
        duplicate.exception.close()
        self.assertEqual(self.get('/api/dataset/status')['disc_count'], 1)
        self.assertFalse((Path(self.tmp.name) / 'released').exists())
        self.assertFalse((Path(self.tmp.name) / 'detention').exists())

    def test_failed_tv_provenance_and_legacy_image_preserve_draft_without_manifest(self):
        from uarm.disc_dataset import Dataset
        root = Path(self.tmp.name)
        dataset = Dataset(root)
        draft = dataset.new()['draft_id']
        data = b'\xff\xd8' + b'fixture-photo' * 65 + b'\xff\xd9'
        camera = {'camera_device':'/dev/video0','full_frame_unprocessed':True,
            'negotiated':{'width':3840,'height':2160,'fps':15,'pixel_format':'MJPG'},
            'qualification':{'status':'qualified','stable_count':16,'frames_examined':20,
                             'selected_metrics':{'sharpness':85,'stable':True}}}
        row = dataset.add(draft,data,camera,data,data)
        fields = {name:{'status':'unknown','value':None,'source':None} for name in FIELDS}
        fields['media_type']={'status':'validated','value':'tv',
            'source':{'kind':'independent','reference':''}}
        fields['series']={'status':'validated','value':'Voyager',
            'source':{'kind':'visible','image_id':row['image_id']}}
        payload={'draft_id':draft,'fields':fields,'media_category':'tv',
                 'media_category_source':fields['media_type']['source'],
                 'disc_format':{'status':'unknown','value':None,'source':None},
                 'printed_identifier':None,'notes':''}
        with self.assertRaises(urllib.error.HTTPError) as failed:
            self.post('/api/dataset/save', payload)
        self.assertIn(b'media_type: independent confirmation needs provenance', failed.exception.read())
        failed.exception.close()
        self.assertFalse(dataset.manifest.exists())
        self.assertEqual(self.get('/api/dataset/save-status?draft_id='+draft)['state'],'draft')
        self.assertEqual((dataset.drafts/draft/(row['image_id']+'.jpg')).read_bytes(),data)
        fields['media_type']['source']['reference']='Operator-confirmed disc category'
        dataset.get(draft)['images']  # Draft and submitted fields have not been destroyed.
        legacy = dataset.get(draft)
        legacy['images'][0]['capture_metadata'].pop('qualification')
        (dataset.drafts/(draft+'.json')).write_text(json.dumps(legacy))
        with self.assertRaises(urllib.error.HTTPError) as failed:
            self.post('/api/dataset/save', payload)
        self.assertIn(b'legacy or unqualified', failed.exception.read())
        failed.exception.close()
        self.assertFalse(dataset.manifest.exists())

    def test_dataset_music_category_keeps_v3_media_type_unknown_and_sourced_track(self):
        draft = self.post('/api/dataset/new', {})['draft_id']
        self.post('/api/diagnostic/mode', {'enabled':True})
        jpeg = b'\xff\xd8' + b'fixture-music-webcam-frame' * 50 + b'\xff\xd9'
        camera = {'camera_device':'/dev/video0', 'captured_utc':'2026-11-09T00:00:00+00:00',
                  'full_frame_unprocessed':True,
                  'negotiated':{'width':3840,'height':2160,'fps':15,'pixel_format':'MJPG'},
                  'qualification':{'status':'qualified','stable_count':16,'frames_examined':31,
                                   'selected_metrics':{'sharpness':730,'stable':True}}}
        with patch('uarm.web.capture_host_frame', return_value=(jpeg, camera, jpeg, jpeg)):
            row = self.post('/api/dataset/capture', {'draft_id':draft})
        fields = {name:{'status':'unknown','value':None,'source':None} for name in FIELDS}
        payload = {'draft_id':draft, 'fields':fields, 'media_category':'music',
                   'additional_fields':{'artist':{'status':'validated','value':'Fixture Artist',
                       'source':{'kind':'visible','image_id':row['image_id']}}},
                   'disc_format':{'status':'validated','value':'cd',
                       'source':{'kind':'visible','image_id':row['image_id']}},
                   'printed_identifier':None, 'notes':''}
        self.assertEqual(self.post('/api/dataset/save', payload)['images'], 1)
        saved = json.loads((Path(self.tmp.name)/'benchmark-v3-webcam'/'manifest.json').read_text())['images'][0]
        self.assertEqual(saved['ground_truth']['media_type']['status'], 'unknown')
        self.assertEqual(saved['capture_metadata']['additional_ground_truth']['artist']['value'], 'Fixture Artist')
        self.assertEqual(saved['capture_metadata']['disc_format'], 'cd')
        self.assertNotIn('operator_attested_physical_disc', saved['capture_metadata'])

    def test_default_tv_category_serialization_and_optional_format_create_manifest(self):
        from uarm.disc_dataset import Dataset
        dataset = Dataset(self.tmp.name)
        draft = dataset.new()['draft_id']
        image = dataset.add(draft, b'\xff\xd8'+b'voyager-fixture'*60+b'\xff\xd9',
            {'camera_device':'/dev/video0','full_frame_unprocessed':True,
             'negotiated':{'width':3840,'height':2160,'fps':15,'pixel_format':'MJPG'},
             'qualification':{'status':'qualified','frames_examined':20,'stable_count':16,
                              'selected_metrics':{'sharpness':80,'stable':True}}},
            b'\xff\xd8'+b'upright-fixture'*60+b'\xff\xd9')
        fields = {key:{'status':'unknown','value':None,'source':None} for key in FIELDS}
        fields['series']={'status':'validated','value':'Star Trek: Voyager',
                          'source':{'kind':'visible','image_id':image['image_id']}}
        fields['season']={'status':'validated','value':2,
                          'source':{'kind':'visible','image_id':image['image_id']}}
        fields['disc_number']={'status':'validated','value':1,
                               'source':{'kind':'visible','image_id':image['image_id']}}
        fields['episode_range']={'status':'validated','value':{'start':1,'end':4},
                                 'source':{'kind':'visible','image_id':image['image_id']}}
        payload={'draft_id':draft,'fields':fields,'media_category':'tv',
                 'media_category_source':None,'additional_fields':{},
                 'disc_format':{'status':'validated','value':'dvd',
                                'source':{'kind':'visible','image_id':image['image_id']}},
                 'printed_identifier':None,'notes':''}
        self.assertEqual(self.post('/api/dataset/save',payload)['images'],1)
        self.assertEqual(self.get('/api/dataset/save-status?draft_id='+draft)['state'],'saved')
        saved = dataset._manifest()['images'][0]
        self.assertEqual(saved['ground_truth']['series']['value'],'Star Trek: Voyager')
        self.assertEqual(saved['ground_truth']['title']['status'],'unknown')
        self.assertEqual(saved['capture_metadata']['disc_format'],'dvd')
        self.assertEqual(saved['capture_metadata']['selected_media_category'],'tv')
        with self.assertRaises(urllib.error.HTTPError) as retry:
            self.post('/api/dataset/save',payload)
        retry.exception.close()
        self.assertEqual(len(dataset._manifest()['images']),1)

    def test_real_manual_release_requires_current_preview_and_verified_bytes(self):
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            scan = Path(self.tmp.name) / 'scans' / 'fixture'
            scan.mkdir(parents=True)
            (scan / 'scan.txt').write_text('fixture only')
            cycle = store.create('/dev/sr0', 'movie',
                                 {'simulated': False, 'scan_reference': str(scan)})
            path = Path(self.tmp.name) / 'detention' / cycle / 'source-2' / f'DETAINED_{cycle}_source2.mkv'
            path.parent.mkdir(parents=True)
            content = b'not physical media; fixture only'
            path.write_bytes(content)
            store.reserve(cycle, 2, path)
            store.source_state(cycle, 2, 'complete', {'verified': True, 'process_exit': 0,
                'bytes': len(content), 'duration': 7200, 'streams': [{'codec_type':'video'}],
                'sha256': hashlib.sha256(content).hexdigest()})
            store.state(cycle, 'review')
            confirm_single(store, cycle, 2, identity={'title':'Fixture'})
        body = {'cycle': cycle, 'source_id': 2, 'category': 'movie',
                'facts': {'title': 'Fixture', 'source_id': 2}}
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/release', body)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()
        token = self.post('/api/preview', body)['preview_token']
        body['preview_token'] = token
        modified = {**body, 'facts': {'title': 'Changed', 'source_id': 2}}
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/release', modified)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()
        path.write_bytes(content + b'changed')
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/release', body)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()
        path.write_bytes(content)
        self.assertIn('queued for host publication',
                      self.post('/api/release', body)['filename'])
        self.assertTrue(path.exists())  # The device-free Web service never touches media.

    def test_corrected_video_category_publishes_verified_production_only(self):
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            scan = Path(self.tmp.name) / 'scans' / 'fixture'
            scan.mkdir(parents=True)
            (scan / 'scan.txt').write_text('fixture only')
            cycle = store.create('/dev/sr0', 'movie',
                                 {'simulated': False, 'scan_reference': str(scan)})
            path = Path(self.tmp.name) / 'detention' / cycle / 'source-2' / f'DETAINED_{cycle}_source2.mkv'
            path.parent.mkdir(parents=True)
            content = b'fixture only; not a physical rip'
            path.write_bytes(content)
            store.reserve(cycle, 2, path)
            store.source_state(cycle, 2, 'complete', {'verified': True, 'process_exit': 0,
                'bytes': len(content), 'duration': 7200, 'streams': [{'codec_type': 'video'}],
                'sha256': hashlib.sha256(content).hexdigest()})
            store.state(cycle, 'review')
            confirm_single(store, cycle, 2, category='tv',
                           identity={'series':'Fixture', 'season':1, 'episode':2})
        body = {'cycle':cycle, 'source_id':2, 'category':'tv',
                'facts':{'series':'Fixture', 'season':1, 'episode':2, 'source_id':2}}
        preview = self.post('/api/preview', body)
        self.assertIn('released/tv/Fixture/Season 01/Fixture - S01E02.mkv', preview['filename'])
        wrong = {**body, 'category':'music', 'facts':{'artist':'Fixture', 'album':'Other', 'track':2, 'source_id':2}}
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/preview', wrong)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()
        body['preview_token'] = preview['preview_token']
        self.assertIn('queued for host publication', self.post('/api/release', body)['filename'])
        self.assertTrue(path.exists())
        from uarm.manual import process_requests
        result = process_requests(Path(self.tmp.name), Path(self.tmp.name) / 'released')
        self.assertEqual(result[0]['state'], 'completed', result)
        self.assertFalse(path.exists())
        self.assertEqual(Path(result[0]['path']).read_bytes(), content)
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/preview', body)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()

    def test_live_camera_requires_host_socket(self):
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(self.base + '/api/camera/live', timeout=5)
        self.assertEqual(err.exception.code, 503)
        err.exception.close()

    def test_real_audio_release_is_blocked_pending_tagging(self):
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            scan = Path(self.tmp.name) / 'scans' / 'audio-fixture'
            scan.mkdir(parents=True)
            (scan / 'toc.json').write_text('{}')
            cycle = store.create('/dev/sr0', 'music',
                                 {'simulated': False, 'scan_reference': str(scan)})
            path = Path(self.tmp.name) / 'detention' / cycle / 'source-1' / f'DETAINED_{cycle}_source1.flac'
            path.parent.mkdir(parents=True)
            content = b'fixture only'
            path.write_bytes(content)
            store.reserve(cycle, 1, path)
            store.source_state(cycle, 1, 'complete', {'verified': True, 'process_exit': 0,
                'bytes': len(content), 'duration': 100, 'streams': [{'codec_type':'audio'}],
                'sha256': hashlib.sha256(content).hexdigest()})
            store.state(cycle, 'review')
        body = {'cycle': cycle, 'source_id': 1, 'category': 'music',
                'facts': {'artist': 'Fixture', 'album': 'Fixture', 'track': 1, 'source_id': 1}}
        body['preview_token'] = self.post('/api/preview', body)['preview_token']
        self.assertIn('queued for host publication', self.post('/api/release', body)['filename'])
        from uarm.manual import process_requests
        report = process_requests(Path(self.tmp.name), Path(self.tmp.name) / 'released')
        self.assertEqual(report[0]['state'], 'blocked', report)
        self.assertTrue(path.is_file())

    def test_explicitly_armed_endpoint_uses_configured_device_not_http_path(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        settings = {'UARM_MODE':'simulation', 'UARM_HARDWARE_ENABLED':'1', 'UARM_DRIVE':'/dev/sr0',
                    'UARM_GENERIC':'/dev/sg0', 'UARM_CAMERA':'/dev/video0',
                    'UARM_OLLAMA_URL':'http://127.0.0.1:11434',
                    'UARM_VISION_MODEL_1':'fixture-one', 'UARM_VISION_MODEL_2':'fixture-two',
                    'UARM_MAKEMKV_PATH':'/private/makemkvcon'}
        with patch.dict(os.environ, settings):
            self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        args = []
        async def fake_rip(store, root, **kw):
            args.append(kw)
        with patch('uarm.hardware.rip_once', fake_rip):
            self.assertTrue(self.get('/api/status')['hardware_armed'])
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.post('/api/physical/start', {'category':'music', 'drive':'/dev/sr9'})
            self.assertEqual(err.exception.code, 400)
            err.exception.close()
            self.post('/api/physical/start', {'category':'music'})
            for _ in range(30):
                if args and not self.get('/api/status')['physical_active']:
                    break
                time.sleep(.01)
        self.assertEqual(args[0]['drive'], '/dev/sr0')
        self.assertEqual(args[0]['category'], 'music')

    def test_physical_cancel_cancels_worker_without_device_access(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        settings = {'UARM_MODE':'simulation', 'UARM_HARDWARE_ENABLED': '1', 'UARM_DRIVE': '/dev/sr0',
                    'UARM_GENERIC': '/dev/sg0', 'UARM_CAMERA': '/dev/video0',
                    'UARM_OLLAMA_URL': 'http://127.0.0.1:11434',
                    'UARM_VISION_MODEL_1': 'fixture-one', 'UARM_VISION_MODEL_2': 'fixture-two'}
        with patch.dict(os.environ, settings):
            self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        started = threading.Event()
        cancelled = threading.Event()
        async def fake_rip(*args, **kwargs):
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise
        with patch('uarm.hardware.rip_once', fake_rip):
            self.post('/api/physical/start', {'category':'music'})
            self.assertTrue(started.wait(timeout=3))
            self.post('/api/physical/cancel', {})
            self.assertTrue(cancelled.wait(timeout=3))
        self.server.hardware_thread.join(timeout=3)
        self.assertFalse(self.get('/api/status')['physical_active'])
        self.assertEqual(self.get('/api/status')['physical_error'], 'cancelled')

    def test_armed_photo_preview_and_start_require_same_server_capture(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        settings = {'UARM_MODE':'simulation', 'UARM_HARDWARE_ENABLED': '1', 'UARM_DRIVE': '/dev/sr0',
                    'UARM_GENERIC': '/dev/sg0', 'UARM_CAMERA': '/dev/video0',
                    'UARM_OLLAMA_URL': 'http://127.0.0.1:11434',
                    'UARM_VISION_MODEL_1': 'fixture-one', 'UARM_VISION_MODEL_2': 'fixture-two'}
        with patch.dict(os.environ, settings):
            self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        photo = Path(self.tmp.name) / 'snapshots' / ('disc-' + 'c' * 32 + '.jpg')
        photo.parent.mkdir()
        photo.write_bytes(b'\xff\xd8' + b'x' * 500 + b'\xff\xd9')
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/physical/start', {'category': 'movie', 'snapshot': photo.name})
        self.assertEqual(err.exception.code, 400)
        err.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/physical/photo', {'device': '/dev/video1'})
        self.assertEqual(err.exception.code, 403)
        err.exception.close()
        async def fake_capture(root, camera):
            self.assertEqual(camera, '/dev/video0')
            return photo
        seen = []
        async def fake_rip(store, root, **kwargs):
            seen.append(kwargs)
        with patch('uarm.hardware.capture_snapshot', fake_capture), \
             patch('uarm.hardware.rip_once', fake_rip):
            reply = self.post('/api/physical/photo', {})
            self.assertEqual(reply['snapshot'], photo.name)
            with urllib.request.urlopen(self.base + reply['url']) as response:
                self.assertEqual(response.read(), photo.read_bytes())
            self.post('/api/physical/start', {'category':'movie', 'snapshot': photo.name})
            self.server.hardware_thread.join(timeout=3)
        self.assertEqual(seen[0]['snapshot'], photo.name)
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/physical/start', {'category': 'movie', 'snapshot': photo.name})
        self.assertEqual(err.exception.code, 400)
        err.exception.close()

    def test_restart_reconciles_before_accepting_new_cycle(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('simulated-drive', 'movie')
            store.state(cycle, 'extracting')
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.assertEqual(self.get('/api/cycles/' + cycle)['state'], 'interrupted')
        self.post('/api/simulate', {'category': 'movie'})

    def test_restart_never_marks_active_hardware_job_interrupted(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            cycle = store.create('/dev/sr0', 'movie')
            store.state(cycle, 'extracting')
        with DriveLease(self.tmp.name):
            # The dashboard must come up during a long rip without touching it.
            self.server = App(('127.0.0.1', 0), self.tmp.name)
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
            self.base = f'http://127.0.0.1:{self.server.server_port}'
            self.assertEqual(self.get('/api/status')['recent'][0]['state'], 'extracting')
            self.assertEqual(self.get('/api/cycles/' + cycle)['state'], 'extracting')
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            self.assertEqual(store.cycle(cycle)['state'], 'interrupted')

    def test_start_without_unfinished_work_never_requests_the_hardware_lease(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        lock = Path(self.tmp.name) / '.hardware.lock'
        lock.unlink(missing_ok=True)
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            store.state(store.create('/dev/sr0', 'movie'), 'review')
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.assertFalse(lock.exists())

    def test_lan_requires_password_for_pages_static_and_api(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.server = App(('127.0.0.2', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.2:{self.server.server_port}'
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for route in ('/', '/app.js', '/api/status'):
            with self.subTest(route=route), self.assertRaises(urllib.error.HTTPError) as error:
                opener.open(self.base + route)
            self.assertEqual(error.exception.code, 401)
            error.exception.close()
        password_file = Path(self.tmp.name) / '.web-password'
        self.assertEqual(password_file.stat().st_mode & 0o077, 0)
        token = base64.b64encode(('uarm:' + password_file.read_text().strip()).encode()).decode()
        request = urllib.request.Request(self.base + '/api/status', headers={'Authorization': 'Basic ' + token})
        with opener.open(request) as response:
            self.assertEqual(json.load(response)['drive'], 'no approved host drive reported')
        request = urllib.request.Request(self.base + '/api/status', headers={
            'Authorization': 'Basic ' + token, 'Host': 'attacker.example'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            opener.open(request)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()



class IdentityEvidenceViewTests(unittest.TestCase):
    """AILA-396: Engram replaces the Engine 2 column; Engine 2 stays in the audit view."""
    def test_identity_evidence_view(self):
        if shutil.which('node') is None:
            self.skipTest('node not installed')
        run = subprocess.run(['node', str(Path(__file__).with_name('test_identity_evidence_ui.js'))],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)

if __name__ == '__main__':
    unittest.main()
