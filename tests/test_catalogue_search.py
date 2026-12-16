"""Synthetic search fixtures, not a physical-disc qualification."""
import copy
import unittest

from uarm.catalogue_search import report
from uarm.evidence import reconcile
from uarm.video_metadata import scan_report


def reference(name, season, disc):
    return {'id': f'{name}/{season}/{disc}', 'file': 'fixture.json',
            'facts': {'series': name, 'season': season, 'disc': disc, 'media_type': 'tv'}}


REFS = [reference('Star Trek: Voyager', 1, 1),
        reference('Star Trek: The Original Series', 1, 6),
        reference('Star Trek: The Original Series', 2, 1),
        reference('Borgia', 1, 1)]
TOS = {'engine': 'engine_1', 'model': 'fixture',
       'fields': {'category': 'tv', 'series': 'Star Trek: The Original Series',
                  'season': 1, 'disc': 1}}


def search(labels=None, observations=(), refs=REFS, correction=None):
    archive = scan_report('fixture-cycle', [], labels, 'fixture-scan', 'fixture.jpg')
    return report(archive, refs, list(observations), correction)


class CatalogueSearchTests(unittest.TestCase):
    def test_false_unique_voyager_lead_then_missing_tos(self):
        labels = {2: 'Star Trek Season 1: Disc 1', 32: 'STAR_TREK_S1D1'}
        original = copy.deepcopy((labels, REFS, TOS))
        lead = search(labels)
        self.assertEqual([x['remaining'] for x in lead['filters']], [3, 2, 1, 1])
        self.assertEqual(lead['status'], 'search_leads')
        self.assertEqual(lead['label_leads'][0]['identity'], 'Star Trek: Voyager')
        self.assertEqual(lead['candidate_count'], 1)
        missing = search(labels, [TOS])
        self.assertEqual(missing['status'], 'missing_reference')
        self.assertEqual(missing['label_count'], 1)
        self.assertEqual(missing['candidate_count'], 0)
        self.assertEqual(missing['disagreements'], [])
        self.assertEqual((labels, REFS, TOS), original)
        for row in (lead, missing):
            self.assertFalse(row['authoritative'])
            self.assertEqual(row['source_count'], 1)
            self.assertEqual(row['cycle_id'], 'fixture-cycle')
            self.assertEqual(row['scan_reference'], 'fixture-scan')
            self.assertEqual(row['snapshot_reference'], 'fixture.jpg')

    def test_opaque_absent_generic_malformed_and_malicious_no_gain(self):
        for value in (None, '', 'EU_104279', 'DISC', 'DISC1', 'Disc 2', 'S1D1',
                      'Star Trek S1D1-2', 'Star Trek Season 1/2 Disc 1',
                      '../Star_Trek_S1D1', '<script>alert(1)</script>',
                      '$(touch bad)_S1D1', 'Star Trek\nSeason 1: Disc 1',
                      '\u202eSTAR_TREK_S1D1', 'X' * 201):
            with self.subTest(value=value):
                result = search({2: value, 32: value}, [TOS])
                self.assertEqual(result['status'], 'no_gain')
                self.assertEqual(result['before_count'], result['label_count'])
                self.assertEqual(result['parsed'], {})
                self.assertLessEqual(len(result['labels'][0]['text']), 200)
        voyager_refs = [reference('Star Trek: Voyager', 1, n) for n in (1, 2, 3)]
        result = search({2: 'EU_104279'}, refs=voyager_refs)
        self.assertEqual((result['before_count'], result['label_count']), (3, 3))

    def test_aliases_one_source_and_conflicting_aliases_disable_filters(self):
        one = search({2: 'Star Trek Season 1: Disc 1'})
        two = search({2: 'Star Trek Season 1: Disc 1', 32: 'STAR_TREK_S1D1'})
        self.assertEqual(one['candidate_count'], two['candidate_count'])
        self.assertEqual(two['source_count'], 1)
        conflict = search({2: 'Star Trek Season 1: Disc 1', 32: 'STAR_TREK_S2D1'})
        self.assertEqual(conflict['status'], 'conflict')
        self.assertEqual(conflict['parsed'], {})
        self.assertEqual(conflict['filters'], [])

    def test_actual_disagreement_is_not_catalogue_gap(self):
        # Another series is still a conflict; season/disc numbering is label-first.
        result = search({2: 'Borgia Season 1: Disc 1'}, [TOS])
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual(result['disagreements'][0]['field'], 'identity')
        self.assertEqual(result['disagreements'][0]['source'], 'engine_1')
        result = search({2: 'Star Trek Season 1: Disc 1'}, [TOS],
                        correction={'category': 'tv', 'facts': {'series': 'Borgia'}})
        self.assertEqual(result['status'], 'conflict')
        self.assertTrue(any(x.get('source') == 'operator' for x in result['disagreements']))

    def test_film_disc_is_not_tv_and_missing_numbers_stay_absent(self):
        film = {'id': 'film-disc2', 'facts': {'title': 'Long Film', 'disc': 2, 'media_type': 'movie'}}
        result = search({2: 'Long Film Disc 2'}, refs=[film])
        self.assertEqual(result['candidate_count'], 1)
        self.assertEqual(result['parsed'], {'identity': 'Long Film', 'disc': 2})
        self.assertNotIn('season', result['parsed'])
        self.assertNotIn('category', result['parsed'])
        result = search({2: 'Voyager'})
        self.assertEqual(result['parsed'], {'identity': 'Voyager'})

    def test_no_decision_inputs_modified_and_no_mapping_or_version_fabricated(self):
        observations = [copy.deepcopy(TOS)]
        before = reconcile(observations, category='tv', disc_format='bluray', masterlists=REFS)
        for labels in ({2: 'Star Trek Season 1: Disc 1'}, {2: 'EU_104279'},
                       {2: 'Borgia Season 3: Disc 1'}):
            result = search(labels, observations)
            self.assertEqual(before, reconcile(observations, category='tv',
                                              disc_format='bluray', masterlists=REFS))
            for key in ('confidence', 'episode', 'episodes', 'mapping', 'version',
                        'presentation_plan', 'approved_for_automatic_publication'):
                self.assertNotIn(key, result)

    def test_unknown_reference_fields_retained_and_no_references_explicit(self):
        result = search({2: 'Star Trek Season 1: Disc 1'},
                        refs=[{'id': 'partial', 'facts': {'series': 'Star Trek: Voyager'}}])
        self.assertEqual(result['candidate_count'], 1)
        result = search({2: 'Star Trek Season 1: Disc 1'}, refs=[])
        self.assertEqual(result['status'], 'missing_reference')
        self.assertEqual(result['before_count'], 0)


class LabelPrecedenceTests(unittest.TestCase):
    SWAPPED = {'engine': 'engine_1', 'model': 'fixture',
               'fields': {'category': 'tv', 'series': 'Star Trek: The Original Series',
                          'season': 4, 'disc': 1}}
    LABELS = {2: 'Star Trek Season 1: Disc 4', 32: 'STAR_TREK_S1D4'}

    def test_explicit_label_numbering_outranks_swapped_vision_numbers(self):
        result = search(self.LABELS, [self.SWAPPED], [reference('Star Trek: The Original Series', 1, 4)])
        self.assertEqual(result['disagreements'], [])
        self.assertEqual({row['field']: row['label_value'] for row in result['label_precedence']},
                         {'season': 1, 'disc': 4})
        self.assertEqual(result['parsed']['season'], 1)
        self.assertEqual(result['parsed']['disc'], 4)
        self.assertEqual(result['status'], 'search_leads')
        self.assertEqual(result['candidate_count'], 1)
        self.assertFalse(result['authoritative'])

    def test_vision_engines_disagreeing_with_each_other_do_not_beat_the_label(self):
        other = {'engine': 'engine_2', 'model': 'fixture',
                 'fields': {'category': 'tv', 'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 1}}
        result = search(self.LABELS, [self.SWAPPED, other])
        self.assertEqual(result['disagreements'], [])
        self.assertTrue(result['label_precedence'])

    def test_label_with_only_a_disc_number_gets_no_precedence(self):
        result = search({2: 'Star Trek Disc 4'}, [self.SWAPPED])
        self.assertEqual(result['label_precedence'], [])
        self.assertEqual(result['status'], 'conflict')

    def test_recognized_season_selects_tv(self):
        from uarm.catalogue_search import recognized_season
        label = search(self.LABELS)
        self.assertEqual(recognized_season(label), (1, 'disc label'))
        self.assertEqual(recognized_season({}, [self.SWAPPED]), (4, 'engine_1'))
        self.assertEqual(recognized_season({}, [{'engine': 'e', 'fields': {'category': 'movie', 'season': 2}}]),
                         (None, None))
        self.assertEqual(recognized_season(search({2: 'Star Trek Disc 4'})), (None, None))
