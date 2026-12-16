"""External catalogue comparisons; no physical qualification or publication grant."""
import copy
import unittest
from pathlib import Path

from uarm.catalogue_search import report
from uarm.evidence import reconcile
from uarm.masterlists import load, match_references, scoped_source
from uarm.video_metadata import scan_report


ROOT = Path(__file__).resolve().parents[1]
LABELS = {2: 'Star Trek Season 1: Disc 1', 32: 'STAR_TREK_S1D1'}


class TOSCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.references = [ref for ref in load(ROOT / 'references' / 'masterlists')
                           if ref['facts']['season'] == 1]
        self.archive = scan_report('fixture', [], LABELS, 'fixture-scan', None)
        self.observations = [{'engine': 'engine_1', 'model': 'fixture-camera',
                              'fields': {'series': 'Star Trek: The Original Series',
                                         'category': 'tv', 'season': 1, 'disc': 1}}]

    def test_positions_have_canonical_names_edition_and_independent_source(self):
        self.assertEqual(len(self.references), 7)
        for disc, ref in enumerate(self.references, 1):
            self.assertEqual(ref['descriptive_disc']['canonical_name'], f'TOS S1D{disc}')
            self.assertEqual(ref['facts']['disc'], disc)
            self.assertEqual(ref['facts']['season'], 1)
            self.assertIn('9781415748060', ref['facts']['edition'])
            self.assertIn('9781415748060', ref['descriptive_disc']['edition'])
            self.assertEqual(ref['reference_origin']['kind'], 'external-catalogue')
            self.assertEqual(ref['descriptive_disc']['catalogue_source'],
                             ref['reference_origin']['url'])
            self.assertEqual(ref['descriptive_disc']['observed_volume_labels'],
                             {1: ['STAR_TREK_S1D1'], 4: ['STAR_TREK_S1D4']}.get(disc, []))
            self.assertFalse(ref['trusted'])
            self.assertFalse(ref['presentation_authorized'])
            self.assertEqual(ref['facts']['episodes'], sorted(int(n) for n in ref['episode_names']))
            self.assertEqual(ref['sources'], {})
            self.assertIsNone(ref['presentation_plan'])
            self.assertIsNone(scoped_source(ref, 0, 'not-a-real-scan'))

    def test_broad_label_leaves_tos_and_voyager_then_independent_tos_scopes_it(self):
        voyager = {'id': 'voyager-s1d1', 'facts': {'series': 'Star Trek: Voyager',
                   'season': 1, 'disc': 1, 'media_type': 'tv'}}
        refs = self.references + [voyager]
        result = report(self.archive, refs)
        self.assertEqual(result['label_count'], 2)
        self.assertEqual(result['candidate_count'], 2)
        self.assertEqual(result['status'], 'search_leads')
        self.assertEqual(result['review_support'], [])
        self.assertEqual(result['parsed']['content_hint'], 'episodic')
        before = reconcile(self.observations, category='tv', disc_format='bluray', masterlists=refs)
        result = report(self.archive, refs, self.observations)
        self.assertEqual(result['candidate_count'], 1)
        self.assertEqual(result['candidates'][0]['canonical_name'], 'TOS S1D1')
        support = result['review_support'][0]
        self.assertEqual({row['field'] for row in support['fields']},
                         {'series', 'season', 'disc', 'category'})
        self.assertEqual(support['source_url'], 'https://aadl.org/catalog/record/10289134')
        self.assertNotIn('edition', {row['field'] for row in support['fields']})
        self.assertEqual(support['additional_observation_count'], 0)
        self.assertEqual(result['source_count'], 1)
        self.assertFalse(result['authoritative'])
        self.assertEqual(before, reconcile(self.observations, category='tv',
                                          disc_format='bluray', masterlists=refs))
        self.assertNotEqual(match_references(refs, self.observations, 'tv')['status'], 'matched')

    def test_generated_names_and_same_scan_reference_never_corroborate(self):
        for origin in ({}, {'kind': 'current-scan', 'scan_reference': 'fixture-scan'},
                       {**self.references[0]['reference_origin'], 'derived_from_scan': True},
                       {**self.references[0]['reference_origin'], 'scan_reference': 'fixture-scan'}):
            with self.subTest(origin=origin):
                ref = copy.deepcopy(self.references[0])
                ref['reference_origin'] = origin
                result = report(self.archive, [ref], self.observations)
                self.assertEqual(result['candidate_count'], 1)
                self.assertEqual(result['review_support'][0]['fields'], [])
                self.assertEqual(result['review_support'][0]['additional_observation_count'], 0)
        # A broad independent franchise finding still cannot corroborate TOS.
        observations = copy.deepcopy(self.observations)
        observations[0]['fields']['series'] = 'Star Trek'
        self.assertEqual(report(self.archive, self.references, observations)['review_support'], [])

    def test_season_is_episodic_evidence_but_disc_alone_is_not(self):
        tv = {'id': 'tv', 'facts': {'series': 'Same Name', 'media_type': 'tv', 'season': 1, 'disc': 1}}
        film = {'id': 'film', 'facts': {'title': 'Same Name', 'media_type': 'movie', 'disc': 1}}
        def search(label, observations=()):
            archive = scan_report('fixture', [], {2: label}, None, None)
            return report(archive, [tv, film], list(observations))
        result = search('Same Name Disc 1')
        self.assertEqual(result['candidate_count'], 2)
        self.assertNotIn('content_hint', result['parsed'])
        result = search('Same Name Season 1: Disc 1')
        self.assertEqual(result['candidate_count'], 1)
        self.assertEqual(result['parsed']['content_hint'], 'episodic')
        self.assertNotIn('category', result['parsed'])
        result = search('Same Name Season 1: Disc 1',
                        [{'engine': 'engine_1', 'fields': {'category': 'movie', 'title': 'Same Name'}}])
        self.assertEqual(result['status'], 'conflict')
        self.assertTrue(any(row['field'] == 'content_hint' for row in result['disagreements']))
