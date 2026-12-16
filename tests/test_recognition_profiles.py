import asyncio
import http.client
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from uarm.config import load, ConfigurationError
from uarm.recognition import compact_ocr, recognize
from uarm.scan import parse_info, Title
from uarm.selection import select

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class RecognitionProfilesTests(unittest.TestCase):
    def config(self, **values):
        return load(STATE / '.no-profile-env', environ={
            'UARM_STATE': str(STATE), 'UARM_RECOGNITION_PROFILE': 'current-nuc', **values})

    def test_named_defaults_and_explicit_overrides(self):
        c = self.config(UARM_MODEL_THREADS='2')
        self.assertEqual(c.vision_model_1, 'qwen3.5:9b-q4_K_M')
        self.assertEqual(c.primary_recognition_model, 'qwen3.5:9b-q4_K_M')
        self.assertEqual(c.vision_model_2, '')  # Engine 2 is gone from every profile.
        self.assertEqual((c.model_context, c.model_predict, c.model_timeout, c.model_images),
                         (16384, 8192, 1500, 1))
        self.assertEqual((c.engine_1_pipeline, c.ocr_model), ('workflow-e', 'glm-ocr:q8_0'))
        self.assertTrue(c.primary_thinking and c.ocr_enrichment)
        self.assertEqual(c.model_threads, 2)
        self.assertEqual(c.model_gpu_layers, 0)
        self.assertEqual(c.model_keep_alive, 0)
        self.assertEqual(c.deprecated, ())
        for name in ('gpu-performance', 'gpu-qwen-alternative'):
            gpu = self.config(UARM_RECOGNITION_PROFILE=name)
            self.assertGreater(gpu.model_gpu_layers, 0)

    def test_role_keys_and_deprecated_engine_two(self):
        c = self.config(UARM_PRIMARY_RECOGNITION_MODEL='other-vlm:7b',
                        UARM_IDENTITY_FALLBACK_PROVIDER='claude-code',
                        UARM_IDENTITY_FALLBACK_MODEL='claude-test', UARM_VISION_MODEL_2='minicpm')
        self.assertEqual((c.vision_model_1, c.engine_1_model), ('other-vlm:7b', 'other-vlm:7b'))
        self.assertEqual((c.third_provider, c.third_model), ('claude-code', 'claude-test'))
        self.assertEqual(len(c.deprecated), 1)
        self.assertIn('UARM_VISION_MODEL_2 is deprecated', c.deprecated[0])
        self.assertEqual(c.engram_mapping_threshold, 0.85)
        with self.assertRaises(ConfigurationError):
            self.config(UARM_ENGRAM_MAPPING_THRESHOLD='1.5')

    def test_unknown_profile_rejected(self):
        with self.assertRaises(ConfigurationError):
            self.config(UARM_RECOGNITION_PROFILE='invented')

    def test_compact_normalization_keeps_no_repeated_text(self):
        records = [{'raw_text': '  STAR   TREK\nDisc 1\nstar trek\n'},
                   {'raw_text': 'Disc 1\nSeason 1'}]
        original = json.dumps(records)
        self.assertEqual(compact_ocr(records), 'STAR TREK\nDisc 1\nSeason 1')
        self.assertEqual(json.dumps(records), original)
        self.assertLessEqual(len(compact_ocr([{'raw_text': 'x' * 20000}])), 6000)

    def workflow(self, stage_a, stage_b, ocr='STAR TREK SEASON 1 DISC 6'):
        calls = []
        def observe(endpoint, model, images, **kwargs):
            calls.append((model, list(images), kwargs))
            if kwargs.get('ocr_only'):
                return {'raw': ocr, 'image_sha256': ['photo'], 'latency_seconds': 1}
            fields = stage_a if len(calls) == 1 else stage_b
            return {'fields': fields, 'model': model, 'raw': json.dumps(fields),
                    'image_sha256': ['photo'], 'think': kwargs.get('think'),
                    'thinking': 'reasoned', 'prompt': kwargs.get('prompt')}
        with patch('uarm.recognition.observe', side_effect=observe):
            results = asyncio.run(recognize(self.config(), ['original.jpg', 'second.jpg']))
        return calls, results

    def test_workflow_e_stage_a_is_blind_and_thinking_is_enabled(self):
        calls, results = self.workflow({'category': 'tv', 'series': 'Star Trek', 'season': 6},
                                       {'category': 'tv', 'series': 'Star Trek', 'season': 1, 'disc': 6})
        self.assertEqual(len(results), 1)
        self.assertEqual([c[0] for c in calls], ['qwen3.5:9b-q4_K_M', 'glm-ocr:q8_0', 'qwen3.5:9b-q4_K_M'])
        for model, images, kwargs in calls:
            self.assertEqual(images, ['original.jpg'])  # The original photograph only.
        self.assertTrue(calls[0][2]['think'] and calls[2][2]['think'])
        self.assertNotIn('STAR TREK SEASON', calls[0][2]['prompt'])  # No OCR in stage A.
        self.assertIn('Stage A identification', calls[2][2]['prompt'])
        self.assertIn('STAR TREK SEASON 1 DISC 6', calls[2][2]['prompt'])
        result = results[0]
        self.assertEqual(result['engine'], 'primary')
        self.assertEqual(set(result['stages']), {'A', 'B'})
        self.assertEqual(result['stages']['A']['fields']['season'], 6)  # Preserved independently.
        self.assertEqual(result['ocr'][0]['raw_text'], 'STAR TREK SEASON 1 DISC 6')
        workflow = result['workflow_e']
        self.assertTrue(workflow['thinking'])
        self.assertEqual(workflow['independent_model_votes'], 1)
        # Stage A's season 6 is not in the OCR text; stage B's season 1 is: corrected.
        self.assertEqual(result['fields']['season'], 1)
        self.assertEqual(workflow['corrected'], [{'field': 'season', 'stage_a': 6, 'stage_b': 1}])
        self.assertEqual(workflow['added'], ['disc'])

    def test_ocr_enrichment_never_overrides_a_supported_photo_finding(self):
        _, results = self.workflow({'category': 'tv', 'series': 'Star Trek', 'season': 1, 'disc': 6},
                                   {'category': 'tv', 'series': 'Star Trek', 'season': 1, 'disc': 2,
                                    'title': 'Invented Title'})
        result = results[0]
        self.assertEqual(result['fields']['disc'], 6)
        self.assertNotIn('title', result['fields'])  # Not literally in the OCR text.
        self.assertEqual(result['workflow_e']['contradicted'],
                         [{'field': 'disc', 'stage_a': 6, 'stage_b': 2, 'decisive': True}])
        self.assertEqual(result['workflow_e']['unsupported_new'], [{'field': 'title', 'value': 'Invented Title'}])
        self.assertIn('season', result['workflow_e']['confirmed'])

    def test_ocr_failure_keeps_stage_a(self):
        def observe(endpoint, model, images, **kwargs):
            if kwargs.get('ocr_only'):
                raise ValueError('ocr down')
            return {'fields': {'category': 'movie', 'title': 'Alien'}, 'model': model, 'raw': '{}',
                    'image_sha256': ['photo'], 'think': True}
        with patch('uarm.recognition.observe', side_effect=observe) as model:
            results = asyncio.run(recognize(self.config(), ['original.jpg']))
        self.assertEqual(model.call_count, 2)
        self.assertEqual(results[0]['fields']['title'], 'Alien')
        self.assertEqual(results[0]['workflow_e']['stage_b'], 'ocr unavailable')

    def test_rejected_answer_keeps_raw_and_is_one_failed_engine(self):
        rejected = ValueError('vision response contains no unique parseable identity')
        rejected.raw = 'not json at all'
        with patch('uarm.recognition.observe', side_effect=rejected) as model:
            results = asyncio.run(recognize(self.config(), ['original.jpg']))
        self.assertEqual(model.call_count, 1)  # current-nuc: no retries
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['raw'], 'not json at all')
        self.assertFalse(results[0]['remote_uncertain'])

    def test_uncertain_transport_failure_is_not_retried(self):
        for failure in (urllib.error.URLError('timed out'), ConnectionResetError(),
                        http.client.IncompleteRead(b''), TimeoutError('timeout')):
            with self.subTest(failure=failure), patch('uarm.recognition.observe',
                    side_effect=failure) as model:
                results = asyncio.run(recognize(self.config(UARM_ENGINE_RETRIES='2'), ['original.jpg']))
                self.assertEqual(model.call_count, 1)
                self.assertTrue(results[0]['remote_uncertain'])

    def test_explicit_angles_retained_as_two_sources_without_effects_guess(self):
        transcript = '\n'.join([
            'MSG:100,0,0,"File 00000.mpls (angle 1) was added as title #0"',
            'MSG:100,0,0,"File 00000.mpls (angle 2) was added as title #1"',
            'TINFO:0,9,0,"0:50:00"', 'TINFO:1,9,0,"0:50:00"',
            'TINFO:0,26,0,"1,2,3"', 'TINFO:1,26,0,"1,2,3"'])
        _, titles, _ = parse_info(transcript)
        self.assertEqual([t.angle for t in titles], [1, 2])
        plan = select(titles, 'tv')
        self.assertEqual(plan.selected, (0, 1))
        self.assertFalse(plan.skipped)
        self.assertNotIn('EnhancedVFX', plan.reason)

    def test_similar_playlists_with_different_video_never_skipped(self):
        plan = select([Title(0, 3000, segments=(1, 2, 3)),
                       Title(1, 3000, segments=(1, 4, 3))], 'tv')
        self.assertFalse(plan.skipped)
        self.assertEqual(plan.deferred, (0, 1))
