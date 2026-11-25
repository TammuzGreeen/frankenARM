import asyncio
import base64
import hashlib
import json
import os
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
from uarm.benchmark import BenchmarkMode
from uarm.benchmark import durable_json
from uarm.supervision import process_start

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class WebTests(unittest.TestCase):
    def test_supervised_web_pending_photo_and_exact_run_approval(self):
        root = Path(self.tmp.name) / 'benchmark'
        BenchmarkMode(root).enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        run_id = 'a' * 32
        photo_name = 'disc-' + 'b' * 32 + '.jpg'
        photo = root / 'snapshots' / photo_name
        photo.parent.mkdir(parents=True)
        photo.write_bytes(b'\xff\xd8' + b'fixture-only' * 70 + b'\xff\xd9')
        durable_json(root / 'insertions' / (run_id + '.json'), {
            'run_id': run_id, 'photo': photo_name, 'state': 'awaiting_operator',
            'session': 'fixture-session', 'supervisor_pid': os.getpid(),
            'supervisor_start': process_start(os.getpid()),
            'vision': [{'model': 'fixture-1', 'fields': {}}, {'model': 'fixture-2', 'fields': {}}],
            'masterlist_candidates': [], 'disc_readiness': 'fixture; no hardware opened'})
        durable_json(root / 'monitor-status.json', {'state': 'awaiting_operator', 'run_id': run_id})
        self.assertEqual(self.get('/api/status')['benchmark_run_id'], run_id)
        self.assertEqual(len(self.get('/api/benchmark/pending/' + run_id)['vision']), 2)
        self.assertEqual(self.get('/api/benchmark/pending/' + run_id)['masterlist_preview']['status'], 'unmatched')
        with urllib.request.urlopen(self.base + '/api/benchmark/snapshots/' + photo_name) as response:
            self.assertEqual(response.read(), photo.read_bytes())
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/benchmark/continue', {'run_id': 'b' * 32})
        self.assertEqual(err.exception.code, 409)
        err.exception.close()
        self.assertTrue(self.post('/api/benchmark/continue', {'run_id': run_id})['approved'])
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/benchmark/continue', {'run_id': run_id})
        self.assertEqual(err.exception.code, 409)
        err.exception.close()

    def test_pending_masterlist_preview_is_descriptive_only(self):
        root = Path(self.tmp.name) / 'benchmark'
        run_id = 'e' * 32
        candidate = {'id': 'fixture/s1d1', 'trusted': True, 'facts': {
            'media_type': 'tv', 'series': 'Star Trek: Voyager', 'season': 1, 'disc': 1},
            'aliases': ['Voyager'], 'sources': {}}
        record = {'run_id': run_id, 'photo': 'fixture.jpg', 'state': 'awaiting_operator',
                  'vision': [{'model': 'one', 'fields': {'category': 'tv', 'series': 'Voyager', 'season': 1, 'disc': 1}},
                             {'model': 'two', 'fields': {'category': 'tv', 'series': 'Star Trek', 'season': 1, 'disc': 1}}],
                  'masterlist_candidates': [candidate]}
        durable_json(root / 'insertions' / (run_id + '.json'), record)
        response = self.get('/api/benchmark/pending/' + run_id)
        self.assertEqual(response['masterlist_preview']['id'], candidate['id'])
        self.assertNotIn('reference', response['masterlist_preview'])
        self.assertEqual(response['masterlist_preview']['source_mapping'],
                         'explicit only; not inferred from episode order')

    def test_open_tray_preview_only_when_benchmark_mode_is_enabled(self):
        root = Path(self.tmp.name) / 'benchmark'
        root.mkdir()
        preview = root / 'preview.jpg'
        preview.write_bytes(b'\xff\xd8' + b'synthetic-preview' * 60 + b'\xff\xd9')
        self.assertFalse(self.get('/api/status')['benchmark_preview_available'])
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(self.base + '/api/benchmark/preview.jpg')
        self.assertEqual(error.exception.code, 404)
        error.exception.close()
        BenchmarkMode(root).enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        durable_json(root / 'preview-session.json', {'started_at': time.time() - 1})
        self.assertTrue(self.get('/api/status')['benchmark_preview_available'])
        with urllib.request.urlopen(self.base + '/api/benchmark/preview.jpg') as response:
            self.assertEqual(response.read(), preview.read_bytes())
        durable_json(root / 'preview-session.json', {'started_at': time.time() + 1})
        self.assertFalse(self.get('/api/status')['benchmark_preview_available'])

    def test_empty_tray_checkpoint_requires_live_supervisor_and_exact_session(self):
        root = Path(self.tmp.name) / 'benchmark'
        BenchmarkMode(root).enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        session = 'f' * 32
        durable_json(root / 'empty-tray.json', {'session': session,
                     'supervisor_pid': os.getpid(), 'supervisor_start': process_start(os.getpid())})
        durable_json(root / 'monitor-status.json', {'state': 'awaiting_empty_tray',
                     'empty_tray_session': session, 'at': time.time()})
        self.assertEqual(self.get('/api/status')['benchmark_empty_tray_session'], session)
        with self.assertRaises(urllib.error.HTTPError) as bad:
            self.post('/api/benchmark/empty-tray-confirm', {'session': session, 'empty': False})
        self.assertEqual(bad.exception.code, 400); bad.exception.close()
        self.assertTrue(self.post('/api/benchmark/empty-tray-confirm',
                                 {'session': session, 'empty': True})['confirmed'])
        with self.assertRaises(urllib.error.HTTPError) as duplicate:
            self.post('/api/benchmark/empty-tray-confirm', {'session': session, 'empty': True})
        self.assertEqual(duplicate.exception.code, 409); duplicate.exception.close()

    def test_benchmark_live_inventory_and_scoped_review_never_release(self):
        root = Path(self.tmp.name) / 'benchmark'
        run = 'c' * 32
        folder = root / 'runs' / run
        folder.mkdir(parents=True)
        with Store(folder / 'uarm.db') as store:
            cycle = store.create('/dev/fixture', 'tv', {'execution_mode': 'benchmark'})
            store.record(cycle, 'source_plan', {'selected': [0], 'deferred': [1], 'skipped': [],
                         'source_inventory': [{'source_id': 0, 'duration': 2400},
                                              {'source_id': 1, 'duration': 60}]})
            store.record(cycle, 'progress_source_0', {'percent': 40})
            store.state(cycle, 'extracting')
        durable_json(root / 'monitor-status.json', {'state': 'auto_continuing', 'run_id': run})
        self.assertEqual(self.get('/api/status')['benchmark_live_run_id'], run)
        rows = self.get('/api/benchmark/live/' + run)['sources']
        self.assertEqual([r['selection'] for r in rows], ['selected', 'deferred'])
        self.assertEqual(rows[0]['progress_percent'], 40)
        self.assertEqual(rows[0]['detained_filename'], f'DETAINED_{cycle}_source0.mkv')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/review', {'run_id': 'd' * 32, 'source_id': 0,
                'facts': {'series': 'Fixture', 'season': 1, 'episode': 1}})
        self.assertEqual(error.exception.code, 400); error.exception.close()
        suggestion = self.post('/api/benchmark/review', {'run_id': run, 'source_id': 0,
            'facts': {'series': 'Fixture', 'season': 1, 'episode': 1}})
        self.assertEqual(suggestion['suggested_filename'], 'DETAINED_Fixture - S01E01.mkv')
        self.assertIsNotNone(self.get('/api/benchmark/live/' + run)['sources'][0]['review'])
        with Store(folder / 'uarm.db') as store:
            self.assertNotIn('metadata', store.cycle(cycle)['evidence'])
        self.assertFalse((folder / 'released').exists())
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.get('/api/benchmark/live/' + '../' + run)
        self.assertIn(error.exception.code, (400, 404)); error.exception.close()

    def test_benchmark_web_toggle_persists_without_opening_devices(self):
        root = Path(self.tmp.name) / 'benchmark'
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/mode', {'enabled': True})
        self.assertEqual(error.exception.code, 409); error.exception.close()
        self.server.config.values['UARM_HARDWARE_ENABLED'] = True
        self.server.config.values['UARM_ENGRAM_ENABLED'] = True
        self.server.config.values['UARM_DRIVE'] = '/dev/sr0'
        self.server.config.values['UARM_GENERIC'] = '/dev/sg0'
        self.server.config.values['UARM_CAMERA'] = '/dev/video0'
        self.assertTrue(self.post('/api/benchmark/mode', {'enabled': True})['enabled'])
        self.assertTrue(BenchmarkMode(root).enabled())
        status = self.get('/api/status')
        self.assertEqual(status['host_supervisor']['drive'], '/dev/sr0')
        self.assertEqual(status['drive'], '/dev/sr0')
        self.assertIn('isolated', status['mode'])
        self.assertIn('production_blockers', status)
        self.assertEqual(status['host_supervisor']['drive_availability'],
                         'not independently measured by Web')
        durable_json(root / 'monitor-status.json', {'state': 'auto_continuing'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/mode', {'enabled': False})
        self.assertEqual(error.exception.code, 409); error.exception.close()
        durable_json(root / 'monitor-status.json', {'state': 'completed_or_blocked'})
        self.assertFalse(self.post('/api/benchmark/mode', {'enabled': False})['enabled'])
        self.assertFalse(BenchmarkMode(root).enabled())
        self.server.config.values['UARM_HARDWARE_ENABLED'] = False
        self.server.config.values['UARM_ENGRAM_ENABLED'] = False
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/mode', {'enabled': True})
        self.assertEqual(error.exception.code, 409); error.exception.close()
        durable_json(root / 'monitor-status.json', {'state': 'completed_or_blocked',
                                                    'engram_configured': True})
        self.assertTrue(self.post('/api/benchmark/mode', {'enabled': True})['enabled'])
        self.assertEqual(json.loads((root / 'benchmark-mode.json').read_text())['drive'], '/dev/sr0')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/mode', {'enabled': False}, origin='https://foreign.example')
        self.assertEqual(error.exception.code, 403); error.exception.close()
        self.assertTrue(BenchmarkMode(root).enabled())

    def test_manual_tray_request_never_opens_hardware_from_web(self):
        root = Path(self.tmp.name) / 'benchmark'
        BenchmarkMode(root).enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        durable_json(root / 'monitor-status.json', {'state': 'auto_continuing'})
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/tray', {'action': 'open'})
        self.assertEqual(error.exception.code, 409); error.exception.close()
        durable_json(root / 'monitor-status.json', {'state': 'completed_or_blocked'})
        request = self.post('/api/benchmark/tray', {'action': 'open'})
        self.assertEqual(request['status'], 'queued for qualified host supervisor; not yet executed')
        self.assertEqual(json.loads((root / 'tray-request.json').read_text())['state'], 'requested')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/tray', {'action': 'close'})
        self.assertEqual(error.exception.code, 409); error.exception.close()

    def test_masterlist_import_never_inherits_approval_or_scope(self):
        document = {'id': 'fixture', 'series': 'Star Trek: Voyager', 'season': 1,
                    'approved': True, 'provenance': 'operator-confirmed',
                    'scan_sha256': 'x' * 64,
                    'discs': [{'number': 1, 'episodes': [{'number': 1, 'title': 'Caretaker'}]}]}
        result = self.post('/api/benchmark/masterlists/import', {'document': document})
        self.assertEqual(result['publication_status'], 'unverified; no publication authority')
        saved = json.loads((Path(self.tmp.name) / 'benchmark' / 'masterlists' / result['file']).read_text())
        self.assertEqual(saved['provenance'], 'operator-confirmed')
        self.assertIn('scan_sha256', saved)  # Lossless archive, not policy approval.
        refs = self.get('/api/benchmark/masterlists')['items']
        self.assertFalse(refs[0]['trusted'])
        self.assertEqual(refs[0]['facts']['series'], 'Star Trek: Voyager')
        self.assertEqual(refs[0]['episode_names']['1'], 'Caretaker')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.post('/api/benchmark/masterlists/import', {'document': document})
        self.assertEqual(error.exception.code, 400); error.exception.close()

    def test_masterlist_export_and_local_discdb_status(self):
        document = {'id': 'fixture', 'facts': {'media_type': 'tv', 'series': 'Fixture',
                    'season': 1, 'disc': 2}, 'sources': {'0': {'source_id': 0, 'episode': 1}},
                    'provenance': ['test-only']}
        self.post('/api/benchmark/masterlists/import', {'document': document})
        with urllib.request.urlopen(self.base + '/api/benchmark/masterlists/export?id=fixture&format=json') as reply:
            exported = json.load(reply)
        self.assertEqual(exported, document)
        with urllib.request.urlopen(self.base + '/api/benchmark/masterlists/export?id=fixture&format=yaml') as reply:
            self.assertIn(b'Fixture', reply.read())
        with urllib.request.urlopen(self.base + '/api/benchmark/masterlists/export') as reply:
            self.assertEqual(reply.headers['Content-Type'], 'application/zip')
        status = self.post('/api/benchmark/masterlists/discdb-export', {'id': 'all'})
        self.assertEqual(status['compatible'], 0)
        self.assertIn('fixture', status['errors'])
        self.assertEqual(self.get(status['url'])['supported_engram_write_api'], False)
        yaml_text = 'id: yaml-fixture\nfacts:\n  media_type: movie\n  title: Sample Film\nprovenance:\n  - fixture only\n'
        imported = self.post('/api/benchmark/masterlists/import', {'text': yaml_text, 'format': 'yaml'})
        self.assertEqual(imported['publication_status'], 'unverified; no publication authority')
        self.assertIn('yaml-fixture', [r['id'] for r in self.get('/api/benchmark/masterlists')['items']])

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
            self.assertIn(b'id="benchmark-live-preview"', html)
        self.assertEqual(self.get('/api/status')['drive'], 'no approved host drive reported')
        self.assertEqual(self.get('/api/status')['host_supervisor']['drive_availability'],
                         'not independently measured by Web')
        self.assertIn(b'type="checkbox" id="benchmark-toggle"', html)
        self.assertNotIn(b'SOFTWARE-ONLY DEVELOPMENT', html)
        self.assertEqual(html.count(b'id="benchmark-toggle"'), 1)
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
        root = self.server.config.path('benchmark_state_root')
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
        root = self.server.config.path('benchmark_state_root')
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
        root = self.server.config.path('benchmark_state_root')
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

    def test_dataset_capture_refuses_active_rip_benchmark_mode(self):
        draft = self.post('/api/dataset/new', {})['draft_id']
        BenchmarkMode(Path(self.tmp.name) / 'benchmark').enable(
            drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        with patch('uarm.web.capture_host_frame') as capture:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self.post('/api/dataset/capture', {'draft_id':draft})
            self.assertEqual(error.exception.code, 409)
            error.exception.close()
            capture.assert_not_called()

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

    def test_live_camera_requires_host_socket_and_benchmark_disabled(self):
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(self.base + '/api/camera/live', timeout=5)
        self.assertEqual(err.exception.code, 503)
        err.exception.close()
        BenchmarkMode(Path(self.tmp.name) / 'benchmark').enable(
            drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(self.base + '/api/camera/live', timeout=5)
        self.assertEqual(err.exception.code, 409)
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

    def test_benchmark_mode_blocks_web_manual_release_even_with_preview(self):
        mode = BenchmarkMode(Path(self.tmp.name) / 'benchmark')
        mode.enable(drive='/dev/sr0', generic='/dev/sg0', camera='/dev/video0')
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            scan = Path(self.tmp.name) / 'scans' / 'benchmark-fixture'
            scan.mkdir(parents=True)
            (scan / 'scan.txt').write_text('synthetic scan')
            cycle = store.create('/dev/sr0', 'movie', {'simulated': False,
                'scan_reference': str(scan), 'execution_mode': 'benchmark'})
            path = Path(self.tmp.name) / 'detention' / cycle / 'source-2' / f'DETAINED_{cycle}_source2.mkv'
            path.parent.mkdir(parents=True)
            content = b'synthetic fixture, not a rip'
            path.write_bytes(content)
            store.reserve(cycle, 2, path)
            store.source_state(cycle, 2, 'complete', {'verified': True, 'process_exit': 0,
                'bytes': len(content), 'duration': 7200, 'streams': [{'codec_type': 'video'}],
                'sha256': hashlib.sha256(content).hexdigest()})
            store.state(cycle, 'review')
        body = {'cycle': cycle, 'source_id': 2, 'category': 'movie',
                'facts': {'title': 'Fixture', 'source_id': 2}}
        body['preview_token'] = self.post('/api/preview', body)['preview_token']
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/release', body)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()
        self.assertTrue(path.exists())
        mode.disable()
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.post('/api/release', body)
        self.assertEqual(err.exception.code, 400)
        err.exception.close()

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
            with self.assertRaises(RuntimeError):
                App(('127.0.0.1', 0), self.tmp.name)
            with Store(Path(self.tmp.name) / 'uarm.db') as store:
                self.assertEqual(store.cycle(cycle)['state'], 'extracting')
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        with Store(Path(self.tmp.name) / 'uarm.db') as store:
            self.assertEqual(store.cycle(cycle)['state'], 'interrupted')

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


if __name__ == '__main__':
    unittest.main()
