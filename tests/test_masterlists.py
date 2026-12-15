import json
import tempfile
import unittest
from pathlib import Path

from uarm.masterlists import compare, expand, load, import_helper, match_references, scoped_source
from uarm.masterlist_export import individual, bundle, discdb_handoff

STATE = Path(__file__).resolve().parents[1] / 'state'


class MasterlistTests(unittest.TestCase):
    def test_recursive_deployed_references_deduplicate_identical_disc_records(self):
        with tempfile.TemporaryDirectory(dir=STATE) as location:
            folder = Path(location)
            document = {'id': 'voyager-fixture', 'series': 'Voyager', 'season': 2,
                        'discs': [{'number': 1, 'episodes': [{'number': 1}]}]}
            for child in ('legacy', 'github/masterlist-drafts/voyager'):
                target = folder / child / 'voyager.json'
                target.parent.mkdir(parents=True)
                target.write_text(json.dumps(document))
            references = load(folder)
            self.assertEqual(len(references), 1)
            self.assertEqual(len(references[0]['additional_sources']), 1)

    def test_exact_disc_signature_only_allows_explicit_episode_association(self):
        with tempfile.TemporaryDirectory(dir=STATE) as location:
            scan = Path(location) / 'scan.txt'
            scan.write_text('CINFO:2,0,"EU_FIXTURE"\nTINFO:0,9,0,"01:21:00"\n'
                            'TINFO:1,9,0,"01:21:01"\n')
            ref = {'facts': {'media_type': 'tv', 'series': 'Borgia', 'season': 1,
                             'episodes': [1, 2]},
                   'disc_observation': {'label': 'EU_FIXTURE', 'source_signature': [
                       {'source_id': 0, 'duration_seconds': 4860},
                       {'source_id': 1, 'duration_seconds': 4861}]},
                   'source_observations': [{'source_id': 0, 'assignment': {'kind': 'tv', 'number': 2}}]}
            self.assertEqual(scoped_source(ref, 0, scan)['episode'], 2)
            self.assertIsNone(scoped_source(ref, 1, scan))
            ref['disc_observation']['label'] = 'OTHER'
            self.assertIsNone(scoped_source(ref, 0, scan))
    def test_pinned_helper_import_repeatable_and_lossless(self):
        helper = Path(__file__).resolve().parents[2] / 'recognition-helper'
        if not helper.is_dir():
            self.skipTest('sibling Recognition Helper repository unavailable')
        with tempfile.TemporaryDirectory(dir=STATE) as root:
            folder = Path(root) / 'masterlists'
            first = import_helper(helper, folder)
            self.assertEqual(len(first), 2)
            self.assertEqual(sum(item['disc_references'] for item in first), 4)
            self.assertEqual({item['action'] for item in import_helper(helper, folder)}, {'already_imported'})
            references = load(folder)
            self.assertTrue(all(r['trusted'] for r in references))
            self.assertEqual(len(references), 4)
            exported = individual(folder, 'tng_s02_de_dvd_reference_v1/s02d01', 'json')
            self.assertEqual(len(json.loads(exported)['discs']), 1)
            import zipfile, io
            with zipfile.ZipFile(io.BytesIO(bundle(folder))) as archive:
                self.assertEqual(len(archive.namelist()), 2)
                self.assertEqual(archive.read('masterlists/helper-tng-s02.json'), (folder / 'helper-tng-s02.json').read_bytes())
            changed = json.loads((folder / first[0]['file']).read_text())
            changed['provenance'].append('locally changed fixture')
            (folder / first[0]['file']).write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                import_helper(helper, folder)
            self.assertFalse(next(r for r in load(folder) if r['file'] == first[0]['file'])['trusted'])

    def test_unique_disc_anchor_broad_alias_conflict_and_ambiguity(self):
        ref = {'id': 'voyager/s1d1', 'trusted': True,
               'facts': {'media_type': 'tv', 'series': 'Star Trek: Voyager', 'season': 1, 'disc': 1},
               'aliases': ['Voyager']}
        vision = lambda model, series, disc=1: {'model': model, 'fields': {
            'category': 'tv', 'series': series, 'season': 1, 'disc': disc}}
        result = match_references([ref], [vision('one', 'Voyager'), vision('two', 'Star Trek')], 'tv')
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['id'], ref['id'])
        self.assertEqual(match_references([ref], [vision('one', 'Star Trek')], 'tv')['status'], 'unmatched')
        self.assertEqual(match_references([ref, {**ref, 'id': 'other'}],
            [vision('one', 'Voyager')], 'tv')['status'], 'ambiguous')
        self.assertEqual(match_references([ref], [vision('one', 'Voyager'),
            vision('two', 'Star Trek: The Next Generation')], 'tv')['status'], 'unmatched')
        self.assertEqual(match_references([ref], [vision('one', 'Voyager', 2)], 'tv')['status'], 'unmatched')

    def test_discdb_handoff_requires_real_disc_hash_and_explicit_assignments(self):
        ref = {'id': 'fixture', 'trusted': True, 'facts': {'media_type': 'tv',
               'series': 'Series', 'season': 1, 'disc': 2}, 'aliases': ['S'],
               'provenance': ['operator'], 'sources': {'0': {'source_id': 0, 'episode': 2}}}
        blocked = discdb_handoff([ref])['records'][0]
        self.assertIsNone(blocked['disc_data'])
        self.assertIn('ContentHash', blocked['errors'][0])
        ready = {**ref, 'disc_content_hash': 'a' * 32, 'content_hash_origin': 'makemkv-scan'}
        payload = discdb_handoff([ready])['records'][0]['disc_data']
        self.assertEqual(payload['export_version'], '1.1')
        self.assertEqual(payload['titles'][0]['episode'], 2)
        self.assertEqual(payload['titles'][0]['match_source'], 'uarm-masterlist')
        self.assertEqual(discdb_handoff([ready, {**ready, 'id': 'duplicate'}])['records'][1]['errors'], ['duplicate ContentHash'])
        conflict = {**ready, 'id': 'conflict', 'sources': {'0': {'source_id': 0, 'episode': 3}}}
        self.assertEqual(discdb_handoff([ready, conflict])['records'][1]['errors'], ['conflicting ContentHash identities'])
        missing = {**ready, 'sources': {}}
        self.assertIsNone(discdb_handoff([missing])['records'][0]['disc_data'])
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
