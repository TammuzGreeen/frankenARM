import asyncio
import http.client
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from uarm.config import load, ConfigurationError
from uarm.recognition import compact_ocr, two_engines, uses_configured_engines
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
        self.assertEqual(c.vision_model_2, 'minicpm-v:8b-2.6-q8_0')
        self.assertEqual((c.model_context, c.model_predict, c.model_timeout, c.model_images),
                         (16384, 2048, 900, 1))
        self.assertEqual(c.engine_1_pipeline, 'multimodal')
        self.assertEqual(c.model_threads, 2)
        self.assertEqual(c.model_gpu_layers, 0)
        self.assertEqual(c.model_keep_alive, 0)
        self.assertTrue(c.recognition_sequential)
        for name in ('gpu-performance', 'gpu-qwen-alternative'):
            gpu = self.config(UARM_RECOGNITION_PROFILE=name)
            self.assertGreater(gpu.model_gpu_layers, 0)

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

    def test_glm_ocr_only_reaches_engine_one(self):
        calls = []
        def observe(endpoint, model, images, **kwargs):
            calls.append((model, list(images), kwargs))
            if kwargs.get('ocr_only'):
                return {'raw': 'DISC 1\nDisc 1', 'image_sha256': ['photo'],
                        'latency_seconds': 1}
            return {'fields': {'category': 'tv'}, 'model': model, 'raw': '{}'}
        with patch('uarm.recognition.observe', side_effect=observe):
            results = asyncio.run(two_engines(self.config(UARM_RECOGNITION_PROFILE='gpu-performance',
                UARM_MODEL_GPU_LAYERS='0'), ['original.jpg', 'crop.jpg']))
        self.assertEqual([c[0] for c in calls], [
            'glm-ocr:q8_0', 'glm-ocr:q8_0', 'minicpm-v:8b-2.6-q8_0', 'bonsai-2:9b'])
        self.assertEqual(calls[2][2]['evidence_text'], 'DISC 1')
        self.assertNotIn('evidence_text', calls[3][2])
        self.assertNotIn('ocr', results[1])
        self.assertEqual(results[0]['ocr'][0]['raw_text'], 'DISC 1\nDisc 1')
        for _, _, kwargs in calls:
            self.assertEqual(kwargs['keep_alive'], 0)
            self.assertEqual(kwargs['options']['num_gpu'], 0)

    def test_current_nuc_sends_one_photo_with_measured_settings_to_both_engines(self):
        calls = []
        def observe(endpoint, model, images, **kwargs):
            calls.append((model, list(images), kwargs))
            return {'fields': {}, 'model': model, 'raw': '{}'}
        config = self.config()
        self.assertTrue(uses_configured_engines(config))
        with patch('uarm.recognition.observe', side_effect=observe):
            asyncio.run(two_engines(config, ['first.jpg', 'second.jpg']))
        self.assertEqual([c[0] for c in calls], ['qwen3.5:9b-q4_K_M', 'minicpm-v:8b-2.6-q8_0'])
        for _, images, kwargs in calls:
            self.assertEqual(images, ['first.jpg'])
            self.assertEqual(kwargs['timeout'], 900)
            self.assertEqual(kwargs['options'], {'num_thread': 6, 'num_gpu': 0,
                                                 'num_ctx': 16384, 'num_predict': 2048})

    def test_rejected_or_refused_answer_still_runs_engine_two_and_keeps_raw(self):
        rejected = ValueError('vision response contains no unique parseable identity')
        rejected.raw = 'not json at all'
        refused = urllib.error.HTTPError('http://local', 500, 'runner failed', {}, None)
        for failure in (rejected, refused, KeyError('message')):
            with self.subTest(failure=failure), patch('uarm.recognition.observe',
                    side_effect=[failure, {'fields': {'category': 'tv'}, 'model': 'two'}]) as model:
                results = asyncio.run(two_engines(self.config(), ['original.jpg']))
                self.assertEqual(model.call_count, 2)
                self.assertFalse(results[0]['remote_uncertain'])
                self.assertEqual(results[1]['fields'], {'category': 'tv'})
                self.assertEqual(results[0].get('raw'), getattr(failure, 'raw', None))

    def test_uncertain_transport_failures_block_engine_two(self):
        for failure in (urllib.error.URLError('timed out'), ConnectionResetError(),
                        http.client.IncompleteRead(b'')):
            with self.subTest(failure=failure), patch('uarm.recognition.observe',
                    side_effect=failure) as model:
                results = asyncio.run(two_engines(self.config(), ['original.jpg']))
                self.assertEqual((model.call_count, results[1]['attempts']), (1, 0))

    def test_failed_engine_does_not_launch_competing_model(self):
        with patch('uarm.recognition.observe', side_effect=TimeoutError('timeout')) as model:
            results = asyncio.run(two_engines(self.config(), ['original.jpg']))
        self.assertEqual(model.call_count, 1)
        self.assertEqual(results[1]['attempts'], 0)
        self.assertIn('unconfirmed', results[1]['error'])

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
