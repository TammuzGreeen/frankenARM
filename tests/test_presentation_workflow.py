"""Disposable production-coordinator tests; optical commands/recognition are fake.

FFmpeg, ffprobe, full-output decoding, native frame hashing, authoring and release
are real. No optical drive, camera, Ollama or production media is accessed.
"""
import asyncio
import copy
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from uarm.config import load, ConfigurationError
from uarm.extract import ExtractionError, MakeMKV, probe_media, run_process
from uarm.hardware import rip_once
from uarm.manual import request
from uarm.masterlists import load as load_references
from uarm.presentation_authoring import FRAME_ALGORITHM, capture_frame
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1]/'state'
STATE.mkdir(exist_ok=True)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg/ffprobe required')
class PresentationWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.originals = {}
        (self.root/'known-media').mkdir()
        metadata = self.root/'known-media'/'chapters.txt'
        metadata.write_text(';FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Fixture\n')
        subtitles = self.root/'known-media'/'captions.srt'
        subtitles.write_text('1\n00:00:00,000 --> 00:00:01,800\nSynthetic fixture subtitle\n')
        for sid, color in enumerate(('red','blue')):
            media = self.root/'known-media'/f'{color}.mkv'
            subprocess.run(['ffmpeg','-nostdin','-v','error',
                '-f','lavfi','-i',f'color=c={color}:s=160x90:r=5:d=2',
                '-f','lavfi','-i','sine=frequency=440:sample_rate=8000:duration=2',
                '-f','ffmetadata','-i',str(metadata), '-i',str(subtitles),
                '-map','0:v','-map','1:a','-map','3:s','-map_metadata','2','-map_chapters','2',
                '-metadata:s:a:0','language=eng','-metadata:s:s:0','language=eng',
                '-c:v','ffv1','-threads','1','-c:a','pcm_s16le','-c:s','srt','-t','2','-n',str(media)],
                check=True, capture_output=True, timeout=30)
            self.originals[sid] = media
        for folder in ('detained','released','snapshots','masterlists'):
            (self.root/folder).mkdir()
        self.photo = self.root/'snapshots'/('disc-'+'a'*32+'.jpg')
        self.photo.write_bytes(b'\xff\xd8'+b'x'*600+b'\xff\xd9')
        self.binary = self.root/'private'/'bin'/'makemkvcon'
        self.binary.parent.mkdir(parents=True)
        (self.binary.parent.parent/'lib').mkdir()
        self.binary.write_text('fixture; NEVER executed')
        self.binary.chmod(0o700)
        self.settings = self.root/'private'/'settings.conf'
        self.settings.write_text('synthetic fixture; not credentials')
        self.settings.chmod(0o600)
        self.config = load(self.root/'.no-env', environ={'UARM_STATE':str(self.root),
            'UARM_DETENTION_DIR':str(self.root/'detained'), 'UARM_LIBRARY_DIR':str(self.root/'released'),
            'UARM_TRAY_AUTO':'0','UARM_PRESENTATION_VERIFY_TIMEOUT':'30',
            'UARM_PRESENTATION_VERIFY_THREADS':'2'})
        self.scan_text = self.transcript()
        self.fail_source = None
        self.drop_subtitles = None
        self.seen = []

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def transcript(pair=True):
        lines = [f'TCOUNT:{2 if pair else 1}', 'CINFO:1,0,"Blu-ray disc"',
                 'CINFO:2,0,"UARM_SYNTHETIC_PRESENTATIONS"']
        for sid in range(2 if pair else 1):
            lines += [f'TINFO:{sid},9,0,"0:00:02"', f'TINFO:{sid},8,0,"1"',
                      f'TINFO:{sid},16,0,"00000.mpls"', f'TINFO:{sid},26,0,"1,2,3"']
            if pair:
                lines.append(f'MSG:100,0,0,"File 00000.mpls (angle {2-sid}) was added as title #{sid}"')
        return '\n'.join(lines) + '\n'

    def reference(self, pair=True):
        recipe = {'schema_version':1, 'category':'tv',
            'scan_sha256':hashlib.sha256(self.scan_text.encode()).hexdigest(),
            'frame_hash_algorithm':FRAME_ALGORITHM,
            'authority':{'kind':'structure-inspection', 'reference':'generated disposable fixture inventory',
                'confirmed_by':'fixture-author', 'complete_inventory':True,
                'approved_for_automatic_publication':True},
            'expected':[{'program':'S01E01','version':v} for v in
                        (('OriginalVFX','EnhancedVFX') if pair else ('Main',))],
            'sources':[]}
        for sid in range(2 if pair else 1):
            probe = asyncio.run(probe_media(self.originals[sid], 'video'))
            known_frame = asyncio.run(capture_frame(self.originals[sid], '.5',
                self.root/'reference-frames'/str(sid), timeout=10))
            recipe['sources'].append({'source_id':sid, 'program':'S01E01',
                'version':('OriginalVFX' if sid == 0 else 'EnhancedVFX') if pair else 'Main',
                'playlist':'00000.mpls', 'angle':2-sid if pair else None, 'segments':[1,2,3],
                'duration_seconds':2, 'chapters':probe['chapters'], 'streams':probe['streams'],
                'identity':{'series':'Star Trek TOS','season':1,'episode':1},
                'label_evidence':{'kind':'known-footage','reference':'synthetic red/blue footage at 0.5s',
                                  'frame_sha256':{'0.5':known_frame['pixel_sha256']}}})
        document = {'id':'confirmed-fixture', 'facts':{'media_type':'tv','series':'Star Trek TOS',
            'season':1,'disc':1,'episodes':[1]}, 'presentation_plan':recipe}
        return document

    def save_reference(self, document):
        path = self.root/'masterlists'/'confirmed.json'
        path.write_text(json.dumps(document))
        path.chmod(0o600)
        return load_references(path.parent)

    def process(self, references, *, busy_check=False):
        owner = self
        class FixtureMakeMKV(MakeMKV):
            async def invoke(self, argv, *, cwd, **kwargs):
                # Only the optical subprocess boundary is simulated.
                if 'info' in argv:
                    owner.seen.append('scan')
                    kwargs['capture'].write(owner.scan_text.encode())
                    return {'process_exit':0, 'lines':owner.scan_text.splitlines()}
                sid = int(argv[-2])
                owner.seen.append(('extract',sid))
                if sid == owner.fail_source:
                    (Path(cwd)/f'DETAINED_{Path(cwd).parent.name}_source{sid}.mkv').write_bytes(
                        b'partial synthetic output; preserve me')
                    raise ExtractionError('fixture missing alternate presentation')
                if owner.drop_subtitles == sid:
                    await run_process(['ffmpeg','-nostdin','-v','error','-i',str(owner.originals[sid]),
                        '-map','0:v','-map','0:a','-c','copy','-map_chapters','0','-n',
                        str(Path(cwd)/'output.mkv')], cwd=cwd, timeout=10, stall=10)
                else:
                    shutil.copyfile(owner.originals[sid], Path(cwd)/'output.mkv')
                return {'process_exit':0, 'lines':['MSG:synthetic optical extraction complete']}
        async def recognize(_):
            return [{'engine':f'engine_{i}', 'model':f'fixture-model-{i}', 'fields':{
                'category':'tv', 'series':'Star Trek TOS','season':1,'disc':1,'episodes':[1]},
                'ocr':[{'raw_text':'STAR TREK TOS SEASON 1 DISC 1'}]} for i in (1,)]
        with Store(self.root/'uarm.db') as store:
            async def reads_finished(cycle):
                owner.seen.append('reads_finished')
                if busy_check:
                    for source in store.sources(cycle):
                        self.assertEqual(source['state'], 'writing')
                        for action in ('delete','publish'):
                            with self.assertRaisesRegex(ValueError, 'processing must finish'):
                                request(self.root, store, cycle, source['source_id'], action,
                                        'tv', {'source_id':source['source_id']})
            async def category():
                return 'tv'  # Initial photo classification must not suppress a variant.
            with patch('uarm.hardware.MakeMKV', FixtureMakeMKV), \
                 patch('uarm.hardware.subprocess.run', return_value=SimpleNamespace(returncode=0,stdout='ok')), \
                 patch('uarm.hardware.shutil.which', return_value='/synthetic/tool'), \
                 patch('uarm.hardware.require_space'), \
                 patch('uarm.subtitles.analyze_subtitles', new=AsyncMock(return_value={'status':'fixture'})):
                cycle, plan = asyncio.run(rip_once(store, self.root, category='movie',
                    drive='/dev/fixture-sr', generic='/dev/fixture-sg', makemkv=str(self.binary),
                    makemkv_settings=self.settings, snapshot=self.photo.name,
                    ollama='http://127.0.0.1:9', models=('fixture-model-1','fixture-model-2'),
                    recognize=recognize, auto_association=True, category_future=category,
                    qualify=lambda *_:{'drive':'/dev/fixture-sr','generic':'/dev/fixture-sg','disc_index':0},
                    masterlist=references, on_disc_reads_finished=reads_finished, config=self.config))
            row = store.cycle(cycle)
            return cycle, plan, json.loads(row['evidence']), store.sources(cycle), row['state']

    def test_verified_positions_survive_recipe_authoring_and_publication(self):
        document = self.reference()
        for entry in document['presentation_plan']['sources']:
            entry['position'] = 1 if entry['version'] == 'EnhancedVFX' else 2
        references = self.save_reference(document)
        _, _, evidence, sources, state = self.process(references)
        self.assertEqual(state, 'done')
        self.assertEqual(evidence['presentation_authoring']['status'], 'verified')
        self.assertEqual({e['position'] for e in evidence['presentation_manifest']['sources']}, {1, 2})
        self.assertEqual({Path(row['released_path']).name for row in sources}, {
            '01 - Star Trek TOS - S01E01 - EnhancedVFX.mkv',
            '02 - Star Trek TOS - S01E01 - OriginalVFX.mkv'})

    def test_authorized_scan_and_extraction_build_pair_and_release_same_episode(self):
        document = self.reference()
        references = self.save_reference(document)
        self.assertTrue(references[0]['presentation_authorized'])
        self.assertFalse(references[0]['trusted'])  # Not an extra recognition vote.
        cycle, plan, evidence, sources, state = self.process(references, busy_check=True)
        self.assertEqual(state, 'done', evidence.get('presentation_authoring'))
        self.assertEqual(plan.selected, (0,1))
        self.assertEqual(self.seen, ['scan',('extract',0),('extract',1),'reads_finished'])
        self.assertEqual(evidence['presentation_authoring']['status'], 'verified')
        manifest = evidence['presentation_manifest']
        self.assertEqual(manifest['cycle_id'], cycle)
        self.assertEqual(manifest['scan_sha256'], hashlib.sha256(self.scan_text.encode()).hexdigest())
        self.assertEqual(manifest['sources'][0]['angle'], 2)
        self.assertEqual(manifest['sources'][0]['version'], 'OriginalVFX')
        self.assertEqual({Path(s['released_path']).name for s in sources},
            {'Star Trek TOS - S01E01 - OriginalVFX.mkv','Star Trek TOS - S01E01 - EnhancedVFX.mkv'})
        for row in sources:
            self.assertEqual(row['state'], 'released')
            self.assertFalse(Path(row['path']).exists())
            output = Path(row['released_path'])
            self.assertEqual(output.read_bytes(), self.originals[row['source_id']].read_bytes())
            proof = json.loads(row['evidence'])
            self.assertTrue(proof['segments_verified'])
            self.assertEqual(proof['sample_source_sha256'], proof['sha256'])
            self.assertTrue(Path(proof['presentation_check']['frames'][0]['path']).is_file())
            self.assertEqual(proof['presentation_check']['threads'], 2)

    def test_unknown_footage_mapping_keeps_both_outputs_detained(self):
        document = self.reference()
        document['presentation_plan']['sources'][0]['label_evidence']['frame_sha256']['0.5'] = '0'*64
        _, _, evidence, sources, state = self.process(self.save_reference(document))
        self.assertEqual(state, 'review')
        self.assertEqual(evidence['presentation_authoring']['status'], 'blocked')
        self.assertNotIn('presentation_manifest', evidence)
        self.assertTrue(any('unknown version/episode mapping' in r for r in
                            evidence['presentation_authoring']['blockers']))
        for row in sources:
            self.assertEqual(row['state'], 'complete')
            self.assertTrue(Path(row['path']).is_file())
            self.assertEqual(evidence[f"policy_source_{row['source_id']}"]['classification'], 'REMAIN_DETAINED')
        failed = json.loads(sources[0]['evidence'])['presentation_check']
        self.assertTrue(Path(failed['frames'][0]['path']).exists())
        self.assertEqual(list((self.root/'released').iterdir()), [])

    def test_missing_extracted_version_never_releases_good_sibling(self):
        references = self.save_reference(self.reference())
        self.fail_source = 1
        _, _, evidence, sources, state = self.process(references)
        self.assertEqual(state, 'review')
        self.assertEqual([s['state'] for s in sources], ['complete','failed'])
        self.assertNotIn('presentation_manifest', evidence)
        self.assertTrue(any('did not finish extraction' in r for r in evidence['presentation_authoring']['blockers']))
        self.assertTrue(all(Path(s['path']).is_file() for s in sources))
        self.assertTrue(all(evidence[f"policy_source_{s['source_id']}"]['classification'] ==
                            'REMAIN_DETAINED' for s in sources))
        self.assertEqual(list((self.root/'released').iterdir()), [])

    def test_scan_missing_expected_title_does_not_downgrade_to_single(self):
        document = self.reference()
        self.scan_text = self.transcript(pair=False)
        document['presentation_plan']['scan_sha256'] = hashlib.sha256(self.scan_text.encode()).hexdigest()
        _, _, evidence, _, state = self.process(self.save_reference(document))
        self.assertEqual(state, 'review')
        self.assertNotIn('presentation_manifest', evidence)
        self.assertIn('missing expected presentation sources', evidence['presentation_authoring']['reason'])
        self.assertEqual(list((self.root/'released').iterdir()), [])

    def test_confirmed_single_version_is_authored_without_inventing_an_alternate(self):
        self.scan_text = self.transcript(pair=False)
        _, _, evidence, sources, state = self.process(self.save_reference(self.reference(pair=False)))
        self.assertEqual(state, 'done', evidence.get('presentation_authoring'))
        self.assertEqual(len(evidence['presentation_manifest']['expected']), 1)
        self.assertEqual(Path(sources[0]['released_path']).name, 'Star Trek TOS - S01E01.mkv')

    def test_unapproved_or_ambiguous_references_do_not_author_a_manifest(self):
        document = self.reference()
        document['presentation_authorized'] = True  # Self-assertion must be overwritten by the loader.
        document['approved'] = True  # Legacy approval is deliberately insufficient.
        document['presentation_plan']['authority']['approved_for_automatic_publication'] = False
        refs = self.save_reference(document)
        self.assertFalse(refs[0]['presentation_authorized'])
        _, _, evidence, _, state = self.process(refs)
        self.assertEqual(state, 'review')
        self.assertIn('unknown presentation mapping', evidence['presentation_authoring']['reason'])
        self.assertNotIn('presentation_manifest', evidence)

    def test_reference_loader_preserves_per_disc_authoring_and_rejects_writable_approval(self):
        document = self.reference()
        recipe = document['presentation_plan']
        path = self.root/'masterlists'/'disc.json'
        path.write_text(json.dumps({'series':'Star Trek TOS','season':1,
            'discs':[{'number':1,'episodes':[{'number':1}],'presentation_plan':recipe}]}))
        path.chmod(0o600)
        ref = load_references(path.parent)[0]
        self.assertTrue(ref['presentation_authorized'])
        self.assertEqual(ref['presentation_plan'], recipe)
        with patch('uarm.masterlists.os.geteuid', return_value=path.stat().st_uid+1):
            self.assertFalse(load_references(path.parent)[0]['presentation_authorized'])
        path.chmod(0o666)
        self.assertFalse(load_references(path.parent)[0]['presentation_authorized'])

    def test_missing_original_subtitles_block_entire_pair_after_decode(self):
        refs = self.save_reference(self.reference())
        self.drop_subtitles = 1
        _, _, evidence, sources, state = self.process(refs)
        self.assertEqual(state, 'review')
        self.assertEqual(evidence['presentation_authoring']['status'], 'blocked')
        self.assertTrue(any('streams missing or changed' in reason for reason in
                            evidence['presentation_authoring']['blockers']))
        self.assertTrue(all(s['state'] == 'complete' and Path(s['path']).exists() for s in sources))
        self.assertEqual(list((self.root/'released').iterdir()), [])

    def test_verifier_failure_cannot_invent_integrity_or_mapping_proofs(self):
        refs = self.save_reference(self.reference())
        with patch('uarm.presentation_authoring.run_process',
                   side_effect=ExtractionError('fixture full decoder failed')):
            _, _, evidence, sources, state = self.process(refs)
        self.assertEqual(state, 'review')
        self.assertNotIn('presentation_manifest', evidence)
        for source in sources:
            proof = json.loads(source['evidence'])
            self.assertNotIn('segments_verified', proof)
            self.assertEqual(proof['presentation_check']['status'], 'blocked')
            self.assertTrue(Path(source['path']).is_file())
        self.assertEqual(list((self.root/'released').iterdir()), [])

    def test_localized_playlist_scan_stays_ambiguous_despite_an_approved_plan(self):
        document = self.reference()
        self.scan_text += 'MSG:File 00000.mpls (Winkel 2) was added as title #0\n'
        document['presentation_plan']['scan_sha256'] = hashlib.sha256(self.scan_text.encode()).hexdigest()
        _, _, evidence, _, state = self.process(self.save_reference(document))
        self.assertEqual(state, 'review')
        self.assertIn('ambiguous or unparsed', evidence['presentation_authoring']['reason'])
        self.assertNotIn('presentation_manifest', evidence)
        self.assertEqual(list((self.root/'released').iterdir()), [])

    def test_conflicting_approved_references_do_not_select_an_arbitrary_mapping(self):
        document = self.reference()
        self.save_reference(document)
        other = copy.deepcopy(document)
        other['presentation_plan']['sources'][0]['version'] = 'UnconfirmedVersion'
        path = self.root/'masterlists'/'conflicting.json'
        path.write_text(json.dumps(other))
        path.chmod(0o600)
        _, _, evidence, _, state = self.process(load_references(path.parent))
        self.assertEqual(state, 'review')
        self.assertIn('need one authorized', evidence['presentation_authoring']['reason'])
        self.assertNotIn('presentation_manifest', evidence)


class PresentationBudgetTests(unittest.TestCase):
    def test_excessive_limits_are_rejected_without_tools(self):
        for key, value in (('UARM_PRESENTATION_VERIFY_THREADS','9'),
                           ('UARM_PRESENTATION_VERIFY_TIMEOUT','21601')):
            with self.subTest(key=key), self.assertRaises(ConfigurationError):
                load(STATE/'.no-config', environ={key:value, 'UARM_STATE':str(STATE)})
