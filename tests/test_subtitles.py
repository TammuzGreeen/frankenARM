import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from uarm.benchmark import cleanup, manifest
from uarm.store import Store
from uarm.subtitles import analyze_subtitles

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class SubtitleTests(unittest.TestCase):
    def test_text_evidence_and_image_codec_are_distinct_and_scoped(self):
        with tempfile.TemporaryDirectory(dir=STATE) as temp:
            root = Path(temp)
            with Store(root / 'uarm.db') as store:
                cycle = store.create('/dev/fixture', 'movie', {'simulated': False})
                folder = root / 'detention' / cycle / 'source-2'
                folder.mkdir(parents=True)
                path = folder / f'DETAINED_{cycle}_source2.mkv'
                path.write_bytes(b'synthetic not media')
                store.reserve(cycle, 2, path)
                store.source_state(cycle, 2, 'complete', {'verified': True,
                    'streams': [{'index': 3, 'codec_type': 'subtitle', 'codec_name': 'subrip',
                                 'tags': {'language': 'eng'}},
                                {'index': 4, 'codec_type': 'subtitle', 'codec_name': 'hdmv_pgs_subtitle'}]})
                async def fake_process(argv, *, cwd, **kwargs):
                    self.assertEqual(argv[argv.index('-map') + 1], '0:3')
                    Path(argv[-1]).write_bytes(b'1\n00:00:01,000 --> 00:00:02,000\nFixture\n')
                with patch('uarm.subtitles.run_process', fake_process):
                    records = asyncio.run(analyze_subtitles(store, cycle, root))
                self.assertEqual(records[0]['status'], 'extracted')
                self.assertEqual(records[1]['kind'], 'image; OCR unavailable')
                self.assertNotIn('path', records[1])
                store.record(cycle, 'subtitle_evidence', records)
                items = manifest(store, cycle, root)
                subtitle = next(i for i in items if i.get('kind') == 'subtitle')
                self.assertTrue(Path(subtitle['path']).is_file())
                terminal = [{'engram': {'status': 'complete', 'job': {'state': 'completed'}}}]
                result = cleanup(root, cycle, items, evidence_saved=True, reports=terminal)
                self.assertIn(subtitle['path'], result['removed'])
                self.assertFalse(Path(subtitle['path']).exists())
