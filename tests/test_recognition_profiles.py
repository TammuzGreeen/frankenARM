import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm.config import load, ConfigurationError
from uarm.recognition import compact_ocr, two_engines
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
        self.assertEqual(c.vision_model_1, 'minicpm-v:8b-2.6-q8_0')
        self.assertEqual(c.vision_model_2, 'bonsai-2:9b')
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
            results = asyncio.run(two_engines(self.config(), ['original.jpg', 'crop.jpg']))
        self.assertEqual([c[0] for c in calls], [
            'glm-ocr:q8_0', 'glm-ocr:q8_0', 'minicpm-v:8b-2.6-q8_0', 'bonsai-2:9b'])
        self.assertEqual(calls[2][2]['evidence_text'], 'DISC 1')
        self.assertNotIn('evidence_text', calls[3][2])
        self.assertNotIn('ocr', results[1])
        self.assertEqual(results[0]['ocr'][0]['raw_text'], 'DISC 1\nDisc 1')
        for _, _, kwargs in calls:
            self.assertEqual(kwargs['keep_alive'], 0)
            self.assertEqual(kwargs['options']['num_gpu'], 0)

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
