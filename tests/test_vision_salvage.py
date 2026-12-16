import asyncio
import json
import unittest
from pathlib import Path

from uarm.config import load
from uarm.evidence import reconcile as evidence_reconcile
from uarm.recognition import recognize
from uarm.vision import observe, prefix_pairs, printed_episode_range, salvage, validate

from vision_serving import STATE, fake_model

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'vision_truncated'


def fixture(name):
    return json.loads((FIXTURES / (name + '.json')).read_text())['raw']



class IncompleteEvidenceTests(unittest.TestCase):
    def test_incomplete_answer_keeps_raw_text_for_evidence(self):
        text = '{"category": "tv", "title": "Synthetic", "visible_text": "1993, 1993, 19'
        with fake_model(text, done_reason='length') as (url, image):
            with self.assertRaises(ValueError) as caught:
                observe(url, 'm', [image])
        self.assertEqual(str(caught.exception), 'incomplete vision response')
        self.assertEqual(caught.exception.raw, text)

    def test_incomplete_raw_is_bounded(self):
        with fake_model('x' * 20000, done_reason='length') as (url, image):
            with self.assertRaises(ValueError) as caught:
                observe(url, 'm', [image])
        self.assertEqual(len(caught.exception.raw), 8000)


class PlaceholderTests(unittest.TestCase):
    def test_schema_filler_is_absence_not_identity(self):
        # Shape of the retained Die Odyssee answer: the grammar forced every key.
        fields = validate({'category': 'movie', 'title': 'Die Odyssee', 'series': 'N/A',
                           'season': 0, 'disc': 1, 'series_year': 0, 'disc_total': 1,
                           'artist': 'null', 'album': 'Unknown', 'author': ' none. '})
        self.assertEqual(fields, {'category': 'movie', 'title': 'Die Odyssee', 'disc': 1, 'disc_total': 1})

    def test_real_values_are_kept(self):
        fields = validate({'title': 'Nathan the Wise', 'series': 'Not Another Teen Movie', 'disc': 2})
        self.assertEqual(fields, {'title': 'Nathan the Wise', 'series': 'Not Another Teen Movie', 'disc': 2})

    def test_placeholder_never_makes_an_answer_invalid(self):
        self.assertEqual(validate({'category': 'null', 'title': 'Film'}), {'title': 'Film'})


class PartialParserTests(unittest.TestCase):
    def test_prefix_pairs_drop_the_cut_off_pair(self):
        self.assertEqual(prefix_pairs('{"a": 1, "b": [1, 2], "c": "te'), [('a', 1), ('b', [1, 2])])
        self.assertEqual(prefix_pairs('{"a": 1, "b": [1, 2'), [('a', 1)])
        self.assertEqual(prefix_pairs('{"a": 1, "b": 2'), [('a', 1)])  # 2 may be a cut-off 21
        self.assertEqual(prefix_pairs('{"a": 1, "b": 21,'), [('a', 1), ('b', 21)])
        self.assertEqual(prefix_pairs('no object'), [])
        self.assertEqual(prefix_pairs('{"a": 1} trailing {"b": 2}'), [('a', 1)])

    def test_cut_number_is_never_accepted(self):
        self.assertEqual(salvage('{"title": "T", "season": 2')['fields'], {'title': 'T'})

    def test_only_identity_scalars_are_salvaged(self):
        raw = ('{"category": "tv", "title": "T", "episode_titles": ["x"], "tracks": [1, 2], '
               '"artist": "A", "visible_text": "v", "season": 1, "disc": 2, "extras": ["e"], "ambig')
        result = salvage(raw)
        self.assertEqual(result['fields'], {'category': 'tv', 'title': 'T', 'season': 1, 'disc': 2})
        for key in ('episode_titles', 'tracks', 'artist', 'visible_text', 'extras'):
            self.assertEqual(result['dropped'][key], 'not salvageable')

    def test_duplicate_and_invalid_keys_are_dropped(self):
        result = salvage('{"title": "A", "title": "B", "season": -1, "disc": 3, "x": 1, ')
        self.assertEqual(result['fields'], {'disc': 3})
        self.assertEqual(result['dropped']['title'], 'duplicate')
        self.assertEqual(result['dropped']['season'], 'invalid season')

    def test_placeholders_are_not_salvaged(self):
        self.assertEqual(salvage('{"category": "movie", "series": "N/A", "season": 0, "disc": 1, "x"')['fields'],
                         {'category': 'movie', 'disc': 1})

    def test_garbage_yields_nothing(self):
        for raw in ('', None, '[1, 2', '{', '{"title"', '{"title":'):
            self.assertEqual(salvage(raw)['fields'], {})

    def test_retained_ds9_loop(self):
        result = salvage(fixture('987d15-main-1'))
        expected = {
            'category': 'tv', 'title': 'Star Trek: Deep Space Nine', 'series': 'Star Trek: Deep Space Nine',
            'series_year': 1993, 'season': 2, 'disc': 2, 'disc_total': 5, 'disc_total_scope': 'season', 'episodes': [5, 6, 7, 8]}
        self.assertEqual(result['fields'], expected)
        self.assertNotIn('tracks', result['fields'])
        self.assertEqual(result['fields'].get('episodes'), [5, 6, 7, 8])  # confirmed by the printed EPISODES 5-8
        self.assertNotIn('episode_titles', result['fields'])

    def test_retained_voyager_loop(self):
        fields = salvage(fixture('3e97cc-main-1'))['fields']
        self.assertEqual((fields['series'], fields['season'], fields['disc']), ('Star Trek: Voyager', 1, 1))

    def test_lists_first_order_loses_the_identity(self):
        # Why FIELDS stays identity-first: the same loop with lists first recovers nothing.
        self.assertEqual(salvage(fixture('987d15-main-listsfirst-1'))['fields'], {})

    def test_complete_retained_answers_need_no_salvage_flag(self):
        for name in ('987d15-bound-0', '3e97cc-bound-0', 'aae4bf-bound-0', 'da5744-bound-0'):
            with self.subTest(name=name):
                json.loads(fixture(name))


class EpisodeRangeTests(unittest.TestCase):
    def test_printed_range_variants(self):
        for text, expected in (('DISC 2 : EPISODES 5-8 PG', (5, 8)), ('Episodes 5 \u2013 8', (5, 8)),
                               ('Folgen 1 bis 4', (1, 4)), ('no range', None), ('Episodes 5-8 and Episodes 9-12', None),
                               ('Episodes 8-5', None)):
            self.assertEqual(printed_episode_range(text), expected, text)

    def salvaged(self, episodes, tail='"visible_text": "EPISODES 5-8'):
        return salvage('{"title": "T", "episodes": %s, %s' % (episodes, tail))['fields'].get('episodes')

    def test_range_ends_are_expanded_only_when_printed_text_confirms(self):
        self.assertEqual(self.salvaged('[5, 8]'), [5, 6, 7, 8])
        self.assertEqual(self.salvaged('[5, 6, 7, 8]'), [5, 6, 7, 8])
        self.assertEqual(self.salvaged('[5, 7, 8]'), [5, 6, 7, 8])

    def test_unconfirmed_gap_is_never_expanded(self):
        self.assertIsNone(self.salvaged('[5, 8]', '"visible_text": "no numbers'))
        self.assertIsNone(salvage('{"episodes": [5, 8], "x"')['fields'].get('episodes'))

    def test_list_contradicting_the_cover_is_dropped(self):
        # The bounded DS9 answer listed [5..9] although the cover prints 5-8.
        self.assertIsNone(self.salvaged('[5, 6, 7, 8, 9]'))
        self.assertIsNone(self.salvaged('[6, 8]'))
        self.assertIsNone(self.salvaged('[5]'))

    def test_other_identity_fields_survive_a_dropped_episode_list(self):
        fields = salvage('{"title": "T", "episodes": [1, 9], "season": 1, "disc": 1, "x"')['fields']
        self.assertEqual(fields, {'title': 'T', 'season': 1, 'disc': 1})

    def test_ocr_text_can_confirm_the_range(self):
        fields = salvage('{"title": "T", "episodes": [5, 8], "x"', 'EPISODES 5-8')['fields']
        self.assertEqual(fields['episodes'], [5, 6, 7, 8])


class PartialObservationTests(unittest.TestCase):
    TRUNCATED = '{"category": "tv", "title": "Synthetic", "season": 1, "disc": 2, "tracks": [1, 2, 3, 4, 5'

    def test_flag_off_attaches_nothing(self):
        with fake_model(self.TRUNCATED, done_reason='length') as (url, image):
            with self.assertRaises(ValueError) as caught:
                observe(url, 'm', [image])
        self.assertFalse(hasattr(caught.exception, 'partial'))

    def test_flag_on_attaches_lower_trust_fields_to_the_error(self):
        with fake_model(self.TRUNCATED, done_reason='length') as (url, image):
            with self.assertRaises(ValueError) as caught:
                observe(url, 'm', [image], salvage_partial=True)
        self.assertEqual(caught.exception.partial['fields'], {'category': 'tv', 'title': 'Synthetic', 'season': 1, 'disc': 2})
        self.assertEqual(caught.exception.partial['done_reason'], 'length')

    def test_complete_answer_is_unaffected_by_the_flag(self):
        with fake_model('{"category": "movie", "title": "Film"}') as (url, image):
            result = observe(url, 'm', [image], salvage_partial=True)
        self.assertEqual(result['fields'], {'category': 'movie', 'title': 'Film'})
        self.assertNotIn('partial', result)

    def test_thinking_is_sent_and_its_trace_preserved(self):
        requests = []
        with fake_model('{"category": "movie", "title": "Film"}', thinking='I read FILM.',
                        requests=requests) as (url, image):
            result = observe(url, 'm', [image], think=True)
            plain = observe(url, 'm', [image])
            ocr = observe(url, 'ocr', [image], think=True, ocr_only=True)
        self.assertEqual([r['think'] for r in requests], [True, False, False])
        self.assertEqual((result['think'], result['thinking']), (True, 'I read FILM.'))
        self.assertNotIn('thinking', plain)
        self.assertFalse(ocr['think'])  # OCR transcription never reasons.

    def config(self, **values):
        return load(STATE / '.no-salvage-env', environ={'UARM_STATE': str(STATE), **values})

    def test_flag_defaults_off(self):
        self.assertIs(self.config().salvage_partial, False)
        self.assertIs(self.config(UARM_SALVAGE_PARTIAL='1').salvage_partial, True)

    def engines(self, flag):
        with fake_model(self.TRUNCATED, done_reason='length') as (url, image):
            config = self.config(UARM_OLLAMA_URL=url, UARM_ENGINE_RETRIES='0',
                                 UARM_VISION_MODEL_1='model-a', UARM_SALVAGE_PARTIAL=flag)
            return asyncio.run(recognize(config, [image]))

    def test_partial_engine_stays_a_failed_engine(self):
        (first,) = self.engines('1')
        for result in (first,):
            self.assertEqual(result['error'], 'ValueError: incomplete vision response')
            self.assertEqual(result['partial']['fields']['title'], 'Synthetic')
            self.assertNotIn('fields', result)
            self.assertEqual(result['raw'], self.TRUNCATED)

    def test_flag_off_engine_carries_no_partial(self):
        for result in self.engines('0'):
            self.assertNotIn('partial', result)
            self.assertEqual(result['raw'], self.TRUNCATED)

    def test_partial_never_corroborates_or_releases(self):
        partial = {'engine': 'engine_1', 'model': 'a', 'error': 'incomplete vision response',
                   'partial': {'fields': {'category': 'tv', 'title': 'Synthetic', 'season': 1}}}
        # Alone: nothing is established.
        decision = evidence_reconcile([partial, partial], category='tv', disc_format='dvd')
        self.assertEqual(set(decision['fields']) - {'category', 'disc_format'}, set())
        # A failed primary with a salvaged partial is a failed engine: nothing else
        # (even a legacy Engine 2 record) is promoted in its place.
        complete = {'engine': 'engine_2', 'model': 'b', 'fields': {'category': 'tv', 'title': 'Synthetic', 'season': 2}}
        decision = evidence_reconcile([partial, complete], category='tv', disc_format='dvd')
        self.assertIsNone(decision['fields'].get('season'))
        self.assertIn('primary recognition failed or malformed', decision['insufficient'])
        self.assertNotEqual(decision.get('confidence'), 'HIGH')


if __name__ == '__main__':
    unittest.main()
