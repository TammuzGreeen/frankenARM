import json
import tempfile
import unittest
from pathlib import Path

from uarm.masterlist_discovery import discover
from uarm.masterlists import load


class DiscoveryTests(unittest.TestCase):
    def test_additive_discovery_keeps_originals_and_blocks_duplicate_ids(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / 'state') as tmp:
            root = Path(tmp)
            project = root / 'ARM-ripper-vision'
            source = project / 'arm-season-queue/examples/masterlist-drafts/voyager'
            source.mkdir(parents=True)
            original = {'id': 'voyager-fixture', 'series': 'Star Trek: Voyager', 'season': 1,
                        'title_aliases': ['Raumschiff Voyager'], 'provenance': ['fixture-only'],
                        'discs': [{'number': 1, 'episodes': [{'number': 1, 'title': 'Pilot'}],
                                   'title_map': [{'makemkv_id': 3, 'episode_index': 0}]}]}
            raw = json.dumps(original).encode()
            (source / 'disc.json').write_bytes(raw)
            folder = root / 'benchmark/masterlists'
            report = discover(project, folder, report_path=root / 'benchmark/discovery.json')
            self.assertEqual((report['documents_imported'], report['records_imported']), (1, 1))
            self.assertEqual(next(folder.glob('*.json')).read_bytes(), raw)
            ref = load(folder)[0]
            self.assertFalse(ref['trusted'])
            self.assertEqual(ref['descriptive_disc']['title_map'][0]['makemkv_id'], 3)
            self.assertEqual(ref['sources'], {})  # A historical title map is not approved current media evidence.
            self.assertEqual(discover(project, folder)['duplicated'], 1)
            changed = {**original, 'provenance': ['changed fixture']}
            (source / 'other.json').write_text(json.dumps(changed))
            second = discover(project, folder)
            self.assertEqual(second['documents_imported'], 0)
            self.assertEqual(len(load(folder)), 1)

    def test_real_scoped_paths_are_descriptive_only(self):
        project = Path(__file__).resolve().parents[2] / 'ARM-ripper-vision'
        if not project.is_dir():
            self.skipTest('sibling ARM repository unavailable')
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / 'state') as tmp:
            result = discover(project, Path(tmp) / 'masterlists')
            self.assertGreaterEqual(result['documents_imported'], 17)
            self.assertTrue(any('voyager' in item['source_path'] for item in result['sources']
                                if item['status'] == 'imported'))
