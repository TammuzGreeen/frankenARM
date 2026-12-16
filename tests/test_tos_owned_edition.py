"""AILA-370: TOS catalogues reconciled with the owned 2019 DE box; import into the live catalogue."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from uarm.catalogue_search import report
from uarm.masterlists import import_document, load, match_references, scoped_source
from uarm.video_metadata import scan_report

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / 'references' / 'masterlists'
FILES = sorted(FOLDER.glob('tos-s0*-paramount-2009.json'))
sys.path.insert(0, str(ROOT / 'tools'))
import import_masterlists  # noqa: E402

# Observed on cycle 69e0b02ae0e643c3b2501b2f0755b894 (the S1D4 run of AILA-369).
S1D4_LABELS = {2: 'Star Trek Season 1: Disc 4', 32: 'STAR_TREK_S1D4'}
VOYAGER_S1D4 = {'id': 'star_trek_voyager_s1_de_split_dvd',
                'series': 'Star Trek: Voyager', 'season': 1,
                'discs': [{'id': 'voyager_s1_d4', 'number': 4,
                           'episodes': [{'number': 9, 'title': 'Emanations'}]}]}


class ReconciledCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.refs = load(FOLDER)

    def test_twenty_discs_and_seventy_nine_aired_order_episodes(self):
        self.assertEqual(len(self.refs), 20)
        for season, count in ((1, 29), (2, 26), (3, 24)):
            numbers = [n for ref in self.refs if ref['facts']['season'] == season
                       for n in ref['facts']['episodes']]
            self.assertEqual(sorted(numbers), list(range(1, count + 1)))
            self.assertEqual(numbers, sorted(numbers))  # disc order is aired order
        for path in FILES:
            data = json.loads(path.read_text())
            self.assertEqual(data['numbering'], 'aired-NBC')
            self.assertEqual(data['owned_edition']['id'], 'tos_de_2019_ean_5053083086268')
            self.assertFalse(data['owned_edition']['same_edition'])
            self.assertFalse(data['owned_edition']['authorizes_publication'])
            self.assertFalse(data['vfx_order_rule']['authorizes_publication'])
            self.assertEqual(data['vfx_order_rule']['angle_versions'], ['enhanced', 'original'])
        s1d4 = next(ref for ref in self.refs if ref['id'].endswith('/s1d4'))
        self.assertEqual(s1d4['episode_names'], {'14': 'Balance of Terror', '15': 'Shore Leave',
                                                 '16': 'The Galileo Seven', '17': 'The Squire of Gothos'})
        s1d1 = next(ref for ref in self.refs if ref['id'].endswith('/s1d1'))
        self.assertEqual(s1d1['descriptive_disc']['playlist_map'],
                         {'00000.mpls': 3, '00001.mpls': 1, '00002.mpls': 4, '00003.mpls': 2})
        self.assertEqual([ref['id'] for ref in self.refs if 'playlist_map' in ref['descriptive_disc']],
                         ['tos_s01_paramount_2009_catalogue/s1d1',
                          'tos_s01_paramount_2009_catalogue/s1d4'])  # only where evidence exists
        menagerie = next(ref for ref in self.refs if ref['id'].endswith('/s1d3'))
        self.assertEqual(menagerie['episode_names']['11'], 'The Menagerie, Part I')
        self.assertEqual(menagerie['episode_names']['12'], 'The Menagerie, Part II')

    def test_s1d4_proposal_maps_only_the_confirmed_galileo_seven_playlist(self):
        s1d4 = next(ref for ref in self.refs if ref['id'].endswith('/s1d4'))
        disc = s1d4['descriptive_disc']
        self.assertEqual(disc['playlist_map'], {'00000.mpls': 16})  # 00000 -> E16
        self.assertEqual(s1d4['episode_names']['16'], 'The Galileo Seven')
        for playlist in ('00001.mpls', '00002.mpls', '00003.mpls'):
            self.assertNotIn(playlist, disc['playlist_map'])  # no Engram result yet
        self.assertIn('AILA-380', disc['playlist_map_source'])
        self.assertIn('manual confirmation by Linus', disc['playlist_map_source'])
        self.assertFalse(s1d4['trusted'])  # descriptive prior only, nothing published
        self.assertEqual(s1d4['sources'], {})

    def test_vfx_rule_is_operator_verified_but_still_never_publication_authority(self):
        for path in FILES:
            rule = json.loads(path.read_text())['vfx_order_rule']
            self.assertEqual(rule['status'], 'operator_verified')
            self.assertIn('AILA-380', rule['verification'])
            self.assertIn('angle 1 = Enhanced, angle 2 = Original', rule['verification'])
            self.assertIn('applies to the whole box', rule['verification'])
            self.assertEqual(rule['angle_versions'], ['enhanced', 'original'])
            self.assertIn('angle 1) is EnhancedVFX', rule['rule'])
            self.assertFalse(rule['authorizes_publication'])

    def test_vfx_rule_and_owned_pressing_are_descriptive_priors_only(self):
        for ref in self.refs:
            disc = ref['descriptive_disc']
            self.assertEqual(disc['owned_pressing']['edition_id'], 'tos_de_2019_ean_5053083086268')
            if ref['facts']['episodes']:
                self.assertEqual(disc['angle_versions'], ['enhanced', 'original'])
            else:
                self.assertNotIn('angle_versions', disc)  # S3D6: extras only
            self.assertFalse(ref['trusted'])
            self.assertFalse(ref['presentation_authorized'])
            self.assertEqual(ref['sources'], {})
            self.assertIsNone(ref['presentation_plan'])
            self.assertIsNone(scoped_source(ref, 0, 'not-a-real-scan'))
        s1d4 = next(ref for ref in self.refs if ref['id'].endswith('/s1d4'))
        pressing = s1d4['descriptive_disc']['owned_pressing']
        self.assertEqual(pressing['status'], 'optical_label_observed')
        self.assertEqual(s1d4['descriptive_disc']['observed_volume_labels'], ['STAR_TREK_S1D4'])
        self.assertEqual({row['value'] for row in pressing['optical_labels']},
                         set(S1D4_LABELS.values()))
        self.assertEqual([row['kind'] for row in s1d4['descriptive_disc']['catalogue_items']],
                         ['episode'] * 4 + ['Extras'])
        # A unique catalogue hit never becomes an evidence-level match or source map.
        observations = [{'model': 'm', 'fields': {'category': 'tv', 'season': 1, 'disc': 4,
                         'series': 'Star Trek: The Original Series', 'episodes': [14, 15, 16, 17]}}]
        self.assertEqual(match_references(self.refs, observations, 'tv')['status'], 'unmatched')

    def test_s1d4_label_and_tos_observation_yield_exactly_tos_s1d4(self):
        archive = scan_report('69e0b02ae0e643c3b2501b2f0755b894', [], S1D4_LABELS, 'fixture-scan', None)
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'voyager.json').write_text(json.dumps(VOYAGER_S1D4))
            refs = self.refs + load(folder)
        label_only = report(archive, refs)
        self.assertEqual(label_only['parsed'], {'identity': 'Star Trek', 'season': 1, 'disc': 4,
                                                'content_hint': 'episodic'})
        self.assertEqual(label_only['candidate_count'], 2)  # broad "Star Trek": TOS and Voyager
        observations = [{'engine': 'engine_1', 'fields': {
            'series': 'Star Trek: The Original Series', 'category': 'tv', 'season': 1, 'disc': 4}},
            {'engine': 'engine_2', 'fields': {'series': 'Star Trek', 'category': 'tv'}}]
        result = report(archive, refs, observations)
        self.assertEqual(result['status'], 'search_leads')
        self.assertEqual(result['candidate_count'], 1)
        self.assertEqual(result['candidates'][0]['id'], 'tos_s01_paramount_2009_catalogue/s1d4')
        self.assertEqual(result['candidates'][0]['canonical_name'], 'TOS S1D4')
        self.assertEqual([row['kind'] for row in result['candidates'][0]['naming_preview']],
                         ['episode'] * 4 + ['Extras'])
        self.assertIn('None', result['decision_effect'])


class LiveImportToolTests(unittest.TestCase):
    NOW = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)
        self.folder = self.state / 'masterlists'
        self.folder.mkdir()
        (self.folder / 'voyager.json').write_text(json.dumps(VOYAGER_S1D4))

    def tearDown(self):
        self.temporary.cleanup()

    def test_backup_then_import_then_idempotent(self):
        dry = import_masterlists.run(FILES, self.state, dry_run=True)
        self.assertEqual([row['action'] for row in dry['files']], ['import'] * 3)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ['voyager.json'])
        self.assertFalse((self.state / 'backups').exists())

        result = import_masterlists.run(FILES, self.state, now=self.NOW)
        self.assertEqual((result['before_references'], result['after_references']), (1, 21))
        backup = Path(result['backup'])
        self.assertEqual(backup.name, 'masterlists-20261215T180000Z')
        self.assertEqual(sorted(p.name for p in backup.iterdir()), ['voyager.json'])
        self.assertEqual(sorted(p.name for p in self.folder.glob('import-*.json')), [
            'import-tos-s01-paramount-2009.json', 'import-tos-s02-paramount-2009.json',
            'import-tos-s03-paramount-2009.json'])
        for path in FILES:  # lossless copy of the reviewed document
            stored = self.folder / ('import-' + path.stem + '.json')
            self.assertEqual(json.loads(stored.read_text()), json.loads(path.read_text()))

        again = import_masterlists.run(FILES, self.state, now=self.NOW)
        self.assertEqual([row['action'] for row in again['files']], ['already_imported'] * 3)
        self.assertIsNone(again['backup'])
        self.assertEqual(len(load(self.folder)), 21)

    def test_refuses_to_overwrite_a_differing_copy(self):
        import_masterlists.run(FILES[:1], self.state, now=self.NOW)
        edited = json.loads(FILES[0].read_text())
        edited['provenance'].append('local edit')
        (self.folder / 'import-tos-s01-paramount-2009.json').write_text(json.dumps(edited))
        before = sorted(p.name for p in self.folder.iterdir())
        with self.assertRaisesRegex(ValueError, 'refusing to overwrite'):
            import_masterlists.run(FILES, self.state, now=self.NOW)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), before)
        self.assertEqual(json.loads((self.folder / 'import-tos-s01-paramount-2009.json').read_text()),
                         edited)

    def test_import_document_rejects_duplicates_bad_names_and_empty_lists(self):
        document = json.loads(FILES[0].read_text())
        import_document(document, self.folder, 'import-a.json')
        for args, message in (((document, self.folder, 'import-b.json'), 'already exists'),
                              (({'discs': []}, self.folder, 'import-c.json'), 'empty'),
                              ((document, self.folder, '../escape.json'), 'file name')):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                import_document(*args)
        self.assertFalse((self.state / 'escape.json').exists())


if __name__ == '__main__':
    unittest.main()
