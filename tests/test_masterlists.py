import json
import tempfile
import unittest
from pathlib import Path

from uarm.masterlists import compare, expand, load

STATE = Path(__file__).resolve().parents[1] / 'state'


class MasterlistTests(unittest.TestCase):
    def test_historical_helper_disc_schema_is_descriptive_not_approval(self):
        data = {'id': 'voyager', 'series': 'Star Trek: Voyager', 'season': 1,
                'title_aliases': ['Voyager'], 'approved': True,
                'discs': [{'number': 1, 'episodes': [{'number': 1, 'title': 'Caretaker'},
                                                     {'number': 2, 'title': 'Parallax'}]}]}
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            (Path(folder) / 'reference.json').write_text(json.dumps(data))
            ref, = load(folder)
            self.assertEqual(ref['facts']['episodes'], [1, 2])
            self.assertEqual(ref['episode_names']['1'], 'Caretaker')
            self.assertEqual(ref['expected_count'], 2)
            self.assertEqual(ref['legacy_approved'], True)
            self.assertNotEqual(ref.get('provenance'), 'operator-confirmed')
        vote = lambda model, series, season=1: {'model': model, 'fields': {
            'category': 'tv', 'series': series, 'season': season, 'disc': 1}}
        result = compare(ref, [vote('one', 'Star Trek: Voyager'), vote('two', 'Star Trek')])
        self.assertEqual(result['status'], 'compatible')
        self.assertEqual(result['support'], ['one'])
        self.assertEqual(result['broad_franchise_claims'], ['two'])
        self.assertEqual(compare(ref, [vote('one', 'Star Trek')])['status'], 'unmatched')
        self.assertEqual(compare(ref, [vote('one', 'Star Trek: Voyager', 2)])['status'], 'conflict')

    def test_alias_can_match_but_cannot_supply_source_assignment(self):
        ref, = expand({'id': 'x', 'facts': {'media_type': 'tv', 'series': 'Star Trek: Voyager',
                      'season': 1}, 'aliases': ['Voyager']}, 'test.json')
        result = compare(ref, [{'model': 'one', 'fields': {'series': 'Voyager', 'season': 1}}])
        self.assertEqual(result['status'], 'compatible')
        self.assertNotIn('sources', ref)


if __name__ == '__main__':
    unittest.main()
