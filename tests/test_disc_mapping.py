"""Operator-confirmed disc contents; synthetic scan, no physical disc."""
import json
import tempfile
import unittest
from pathlib import Path

from uarm.catalogue_search import record, refine_category
from uarm.disc_mapping import confirm, playlists, propose
from uarm.masterlists import load
from uarm.store import Store

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / 'state'
STATE.mkdir(exist_ok=True)
LABELS = {'2': 'Star Trek Season 1: Disc 4', '32': 'STAR_TREK_S1D4'}


def titles(lists):
    rows = []
    for index, (playlist, minutes) in enumerate(lists):
        rows.append({'source_id': index, 'attributes': {'9': f'0:{minutes:02d}:30', '16': playlist}})
    return rows


MAIN = [('00000.mpls', 50), ('00000.mpls', 50), ('00001.mpls', 50), ('00001.mpls', 50),
        ('00002.mpls', 50), ('00002.mpls', 50), ('00003.mpls', 50), ('00003.mpls', 50),
        ('00009.mpls', 2), ('00164.m2ts', 10)]


def evidence(lists=MAIN, **extra):
    return {'simulated': False, 'video_metadata_observations': {
        'scan': {'disc_attributes': LABELS, 'titles': titles(lists)}},
        'video_catalogue_search': {'parsed': {'identity': 'Star Trek', 'season': 1, 'disc': 4}}, **extra}


def s1d4_fixture(**changes):
    """Synthetic S1D4 reference with the operator's angle rule and the special."""
    ref = {'id': 'fixture/s1d4', 'file': 'fixture.json',
           'facts': {'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 4, 'media_type': 'tv'},
           'descriptive_disc': {'canonical_name': 'TOS S1D4', 'angle_versions': ['enhanced', 'original'],
                                'catalogue_items': [
                                    {'kind': 'episode', 'title': 'Balance of Terror'},
                                    {'kind': 'episode', 'title': 'Shore Leave'},
                                    {'kind': 'episode', 'title': 'The Galileo Seven'},
                                    {'kind': 'episode', 'title': 'The Squire of Gothos'},
                                    {'kind': 'Extras', 'title': 'Special'}]}}
    return {**ref, **changes}


class DiscMappingTests(unittest.TestCase):
    def setUp(self):
        self.refs = [r for r in load(ROOT / 'references' / 'masterlists') if r['facts']['season'] == 1]

    def test_angles_share_a_playlist_and_short_titles_are_not_episodes(self):
        found = playlists(evidence())
        self.assertEqual([p['playlist'] for p in found],
                         ['00000.mpls', '00001.mpls', '00002.mpls', '00003.mpls'])
        self.assertEqual([p['sources'] for p in found], [[0, 1], [2, 3], [4, 5], [6, 7]])

    def test_proposes_catalogue_order_with_reference_angle_versions(self):
        result = propose(evidence(), self.refs)
        self.assertEqual(result['status'], 'proposed')
        self.assertFalse(result['authoritative'])
        self.assertEqual(result['order_basis'], 'positional_guess')
        self.assertEqual([r['title'] for r in result['rows']],
                         ['Balance of Terror', 'Shore Leave', 'The Galileo Seven', 'The Squire of Gothos'])
        # AILA-380: the owned box's angle order is operator-verified (angle 1 Enhanced, angle 2 Original).
        self.assertEqual([r['versions'] for r in result['rows']][0], {'0': 'enhanced', '1': 'original'})
        # AILA-370 catalogues carry real episode numbers; the row order is still only a guess.
        self.assertEqual([r['number'] for r in result['rows']][0], 14)

    def test_count_mismatch_and_unknown_disc_propose_nothing(self):
        short = propose(evidence(MAIN[:6]), self.refs)
        self.assertEqual((short['status'], short['rows']), ('count_mismatch', []))
        none = propose({**evidence(), 'video_catalogue_search': {'parsed': {}}}, self.refs)
        self.assertEqual(none['status'], 'disc_unknown')
        typed = propose({**evidence(), 'video_catalogue_search': {'parsed': {}}}, self.refs,
                        {'series': 'Star Trek', 'season': 1, 'disc': 4})
        self.assertEqual(typed['status'], 'proposed')
        self.assertEqual(propose(evidence(), [])['status'], 'no_reference')

    def test_s1d1_non_positional_map_uses_episode_numbers(self):
        ref = s1d4_fixture(
            facts={'series': 'Star Trek', 'season': 1, 'disc': 1},
            episode_names={'1': 'The Man Trap', '2': 'Charlie X',
                           '3': 'Where No Man Has Gone Before', '4': 'The Naked Time'})
        ref['descriptive_disc']['playlist_map'] = {
            '00000.mpls': 3, '00001.mpls': 1, '00002.mpls': 4, '00003.mpls': 2}
        result = propose(evidence(), [ref], {'disc': 1})
        self.assertEqual(result['order_basis'], 'reference_map')
        self.assertEqual([r['number'] for r in result['rows']], [3, 1, 4, 2])
        self.assertEqual([r['title'] for r in result['rows']],
                         ['Where No Man Has Gone Before', 'The Man Trap', 'The Naked Time', 'Charlie X'])
        self.assertEqual([r['sources'] for r in result['rows']], [[0, 1], [2, 3], [4, 5], [6, 7]])
        self.assertEqual(result['rows'][0]['versions'], {'0': 'enhanced', '1': 'original'})
        self.assertNotIn('guess', result['note'])

    def test_invalid_or_incomplete_maps_fall_back_to_positional_guess(self):
        valid = {'00000.mpls': 14, '00001.mpls': 15, '00002.mpls': 16, '00003.mpls': 17}
        for mapping in (None, {}, [], {'00000.mpls': 14},
                        {**valid, '00003.mpls': 999}, {**valid, '00003.mpls': 14},
                        {**valid, '00000.mpls': '14'}, {**valid, '00000.mpls': True},
                        {**valid, '00000.mpls': []}):
            with self.subTest(mapping=mapping):
                ref = s1d4_fixture(episode_names={str(n): f'Episode {n}' for n in range(14, 18)})
                ref['descriptive_disc']['playlist_map'] = mapping
                result = propose(evidence(), [ref])
                self.assertEqual(result['order_basis'], 'positional_guess')
                self.assertEqual([r['number'] for r in result['rows']], [14, 15, 16, 17])
                self.assertIn('guess', result['note'])

    def test_single_match_is_fully_prefilled_with_angle_rule_and_special(self):
        result = propose(evidence(), [s1d4_fixture(), *self.refs[:3]])
        self.assertEqual(result['status'], 'proposed')
        self.assertEqual(result['disc'], {'series': 'Star Trek', 'season': 1, 'disc': 4})
        self.assertEqual([r['versions'] for r in result['rows']],
                         [{'0': 'enhanced', '1': 'original'}, {'2': 'enhanced', '3': 'original'},
                          {'4': 'enhanced', '5': 'original'}, {'6': 'enhanced', '7': 'original'}])
        self.assertEqual(result['extras'], ['Special'])
        self.assertEqual(result['source']['reference_id'], 'fixture/s1d4')

    def test_several_matches_prefill_nothing(self):
        other = s1d4_fixture(id='fixture/other')
        result = propose(evidence(), [s1d4_fixture(), other])
        self.assertEqual((result['status'], result['rows']), ('ambiguous_reference', []))
        self.assertEqual(len(result['candidates']), 2)

    def test_special_requires_explicit_unique_scanned_reference(self):
        for selector, expected in ((None, []), ('missing.mpls', []), ('00009.mpls', [8])):
            ref = s1d4_fixture()
            ref['descriptive_disc']['catalogue_items'][-1]['playlist'] = selector
            result = propose(evidence(), [ref])
            self.assertEqual(result['extra_rows'][0]['sources'], expected)
            self.assertEqual(len(result['scanned_playlists']), 6)
        ref['descriptive_disc']['catalogue_items'].append(
            {'kind': 'Extras', 'title': 'Another special', 'playlist': '00009.mpls'})
        self.assertEqual([r['sources'] for r in propose(evidence(), [ref])['extra_rows']], [[], []])
        ref['descriptive_disc']['catalogue_items'].pop()
        ambiguous = evidence([*MAIN, ('00009.mpls', 2)])
        self.assertEqual(propose(ambiguous, [ref])['extra_rows'][0]['sources'], [])

    def test_invalid_angle_rule_is_ignored(self):
        ref = s1d4_fixture()
        ref['descriptive_disc']['angle_versions'] = ['enhanced', 'bogus']
        result = propose(evidence(), [ref])
        self.assertEqual({v for r in result['rows'] for v in r['versions'].values()}, {'unverified'})

    def test_operator_typed_disc_beats_label(self):
        result = propose(evidence(), self.refs, {'disc': 3})
        self.assertEqual(result['disc']['disc'], 3)
        # Since AILA-370 the S1D3 catalogue exists; the typed disc's contents are proposed, not D4's.
        label = propose(evidence(), self.refs)
        self.assertNotEqual([r['title'] for r in result['rows']], [r['title'] for r in label['rows']])


class ConfirmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.store = Store(Path(self.tmp.name) / 'uarm.db').__enter__()
        self.cycle = self.store.create('/dev/sr0', 'movie', evidence())
        self.store.state(self.cycle, 'review')
        self.refs = [r for r in load(ROOT / 'references' / 'masterlists') if r['facts']['season'] == 1]
        self.body = {'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 4,
                     'assignments': [{'sources': [0, 1], 'title': 'Balance of Terror', 'number': 14},
                                     {'sources': [2, 3], 'title': 'Shore Leave', 'number': 15,
                                      'versions': {'2': 'enhanced', '3': 'original'}}]}

    def tearDown(self):
        self.store.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_one_confirmation_saves_identity_and_mapping_without_publishing(self):
        result = confirm(self.store, self.cycle, self.body, self.refs, actor='tester')
        saved = json.loads(self.store.cycle(self.cycle)['evidence'])
        self.assertEqual(saved['operator_findings']['category'], 'tv')
        self.assertEqual(saved['operator_findings']['facts'],
                         {'series': 'Star Trek: The Original Series', 'season': 1, 'disc': 4,
                          'episodes': [14, 15]})
        mapping = saved['operator_mapping']
        self.assertEqual(mapping['basis'], 'operator-confirmed')
        self.assertFalse(mapping['authoritative_for_publication'])
        self.assertEqual([a['versions'] for a in mapping['assignments']],
                         [{'0': 'unverified', '1': 'unverified'}, {'2': 'enhanced', '3': 'original'}])
        self.assertEqual(result['mapping']['actor'], 'tester')
        self.assertEqual(self.store.sources(self.cycle), [])
        self.assertEqual(propose(saved, self.refs)['confirmed']['actor'], 'tester')

    def test_invalid_confirmations_are_refused_and_nothing_is_saved(self):
        bad = [
            {**self.body, 'assignments': [{'sources': [0], 'title': 'x'}]},       # not a whole playlist
            {**self.body, 'assignments': [{'sources': [8], 'title': 'x'}]},       # short title
            {**self.body, 'assignments': [{'sources': [0, 1], 'title': ''}]},
            {**self.body, 'assignments': [{'sources': [0, 1], 'title': 'a', 'versions': {'0': 'bogus'}}]},
            {**self.body, 'assignments': [{'sources': [0, 1], 'title': 'a', 'versions': {'5': 'original'}}]},
            {**self.body, 'assignments': [{'sources': [0, 1], 'title': 'a', 'number': 1},
                                          {'sources': [2, 3], 'title': 'b', 'number': 1}]},
            {**self.body, 'season': 0},
            {**self.body, 'extra': 1},
            {**self.body, 'assignments': []},
            {**self.body, 'assignments': [{'kind': 'extra', 'sources': [99], 'title': 'Special'}]},
            {**self.body, 'assignments': [{'kind': 'extra', 'sources': [8], 'title': 'Special', 'number': 1}]},
            {**self.body, 'assignments': [*self.body['assignments'],
                                        {'kind': 'extra', 'sources': [0, 1], 'title': 'Special'}]},
        ]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ValueError):
                confirm(self.store, self.cycle, body, self.refs, actor='tester')
        saved = json.loads(self.store.cycle(self.cycle)['evidence'])
        self.assertNotIn('operator_mapping', saved)
        self.assertNotIn('operator_findings', saved)

    def test_one_click_accepts_the_prefilled_proposal(self):
        proposal = propose(evidence(), [s1d4_fixture()])
        body = {**proposal['disc'], 'series': 'Star Trek: The Original Series',
                'assignments': [{'sources': r['sources'], 'title': r['title'], 'number': r['number'],
                                 'versions': r['versions']} for r in proposal['rows']]}
        confirm(self.store, self.cycle, body, [s1d4_fixture()], actor='tester')
        saved = json.loads(self.store.cycle(self.cycle)['evidence'])
        self.assertEqual([a['title'] for a in saved['operator_mapping']['assignments']],
                         ['Balance of Terror', 'Shore Leave', 'The Galileo Seven', 'The Squire of Gothos'])
        self.assertEqual(saved['operator_mapping']['assignments'][3]['versions'],
                         {'6': 'enhanced', '7': 'original'})
        self.assertEqual(saved['operator_findings']['category'], 'tv')

    def test_missing_episode_number_saves_mapping_without_episode_list(self):
        body = {**self.body, 'assignments': [{'sources': [0, 1], 'title': 'Balance of Terror'}]}
        confirm(self.store, self.cycle, body, self.refs, actor='tester')
        saved = json.loads(self.store.cycle(self.cycle)['evidence'])
        self.assertNotIn('episodes', saved['operator_findings']['facts'])

    def test_unresolved_resave_revokes_previous_publishable_identities(self):
        from uarm.publication_preview import plan
        for sid in (2, 3):
            self.store.reserve(self.cycle, sid, Path(self.tmp.name) / f'source-{sid}.mkv')
            self.store.source_state(self.cycle, sid, 'complete')
        valid = {**self.body, 'assignments': [self.body['assignments'][1]]}
        confirm(self.store, self.cycle, valid, self.refs, actor='tester')
        self.assertEqual(self.store.intent(self.cycle, 2)['intent'], 'correct')
        unresolved = {**valid, 'assignments': [{**valid['assignments'][0], 'versions': {}}]}
        result = confirm(self.store, self.cycle, unresolved, self.refs, actor='tester')
        self.assertEqual(len(result['identities']['skipped']), 2)
        self.assertEqual(self.store.intent(self.cycle, 2)['intent'], 'detain')
        self.assertFalse(any(i['eligible'] for i in plan(self.store, self.cycle)[0]['items']))
        confirm(self.store, self.cycle, valid, self.refs, actor='tester')
        no_episode = {**valid, 'assignments': [{**valid['assignments'][0], 'number': None}]}
        confirm(self.store, self.cycle, no_episode, self.refs, actor='tester')
        self.assertEqual(self.store.intent(self.cycle, 3)['intent'], 'detain')
        self.assertFalse(any(i['eligible'] for i in plan(self.store, self.cycle)[0]['items']))

    def test_one_click_preserves_non_positional_reference_assignments(self):
        ref = s1d4_fixture(episode_names={str(n): f'Episode {n}' for n in range(14, 18)})
        ref['descriptive_disc']['playlist_map'] = {
            '00000.mpls': 16, '00001.mpls': 14, '00002.mpls': 17, '00003.mpls': 15}
        proposal = propose(evidence(), [ref])
        body = {**proposal['disc'],
                'assignments': [{k: r[k] for k in ('sources', 'title', 'number', 'versions')}
                                for r in proposal['rows']]}
        confirm(self.store, self.cycle, body, [ref], actor='tester')
        saved = json.loads(self.store.cycle(self.cycle)['evidence'])
        self.assertEqual([a['number'] for a in saved['operator_mapping']['assignments']], [16, 14, 17, 15])
        self.assertEqual(saved['operator_mapping']['assignments'][0]['title'], 'Episode 16')
        self.assertFalse(saved['operator_mapping']['authoritative_for_publication'])
        self.assertEqual(self.store.sources(self.cycle), [])

    def test_simulated_and_active_cycles_refuse(self):
        sim = self.store.create('simulated-drive', 'movie', {'simulated': True})
        with self.assertRaises(ValueError):
            confirm(self.store, sim, self.body, self.refs, actor='tester')
        self.store.state(self.cycle, 'extracting')
        with self.assertRaises(ValueError):
            confirm(self.store, self.cycle, self.body, self.refs, actor='tester')


class CategoryRefinementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.store = Store(Path(self.tmp.name) / 'uarm.db').__enter__()

    def tearDown(self):
        self.store.__exit__(None, None, None)
        self.tmp.cleanup()

    def make(self, category='movie', state='extracting', labels=LABELS, **extra):
        from uarm.video_metadata import KEY
        report = {'schema': 1, 'cycle_id': 'x', 'observational_only': True,
                  'scan': {'reference': 's', 'disc_attributes': labels, 'titles': []},
                  'recognition': {'snapshot_reference': None}}
        self.count = getattr(self, 'count', 0) + 1
        cycle = self.store.create(f'/dev/sr{self.count}', category, {'simulated': False, 'scan_reference': 's',
                                                         'snapshot_reference': None, **extra})
        report['cycle_id'] = cycle
        self.store.record(cycle, KEY, report)
        self.store.state(cycle, state)
        record(self.store, cycle, [])
        return cycle

    def test_season_on_label_makes_a_movie_cycle_tv(self):
        cycle = self.make()
        self.assertEqual(refine_category(self.store, cycle), 'tv')
        row = self.store.cycle(cycle)
        self.assertEqual(row['category'], 'tv')
        self.assertEqual(json.loads(row['evidence'])['category_refinement']['basis'], 'disc label')

    def test_no_season_operator_choice_and_other_states_leave_category(self):
        self.assertIsNone(refine_category(self.store, self.make(labels={'2': 'Some Film'})))
        self.assertIsNone(refine_category(self.store, self.make(state='review')))
        self.assertIsNone(refine_category(self.store, self.make(category='music')))
        stated = self.make(operator_findings={'category': 'movie', 'facts': {'title': 'X'}})
        self.assertIsNone(refine_category(self.store, stated))
        self.assertEqual(self.store.cycle(stated)['category'], 'movie')


if __name__ == '__main__':
    unittest.main()
