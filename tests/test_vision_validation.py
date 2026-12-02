import json
import unittest
from pathlib import Path

from uarm import vision

FIXTURE = Path(__file__).parent / 'fixtures' / 'vision_ds9_long_visible_text.json'


class VisionValidationTests(unittest.TestCase):
    def test_ds9_long_visible_text_is_truncated_not_rejected(self):
        raw = FIXTURE.read_text(encoding='utf-8')
        self.assertGreater(len(json.loads(raw)['visible_text']), 200)
        fields, method = vision.recover(raw)
        self.assertEqual(method, 'json')
        self.assertEqual((fields['category'], fields['series'], fields['season'], fields['disc']),
                         ('tv', 'Star Trek: Deep Space Nine', 2, 2))
        self.assertEqual(fields['episodes'], [5, 6, 7, 8])
        self.assertLessEqual(len(fields['visible_text']), vision.BOUNDS['visible_text'])
        self.assertTrue(fields['visible_text'].startswith('STAR TREK DEEP SPACE NINE'))

    def test_uncertainty_entries_truncated(self):
        fields = vision.validate({'uncertainties': ['x' * 900]})
        self.assertEqual(len(fields['uncertainties'][0]), vision.BOUNDS['identity_text'])

    def test_identity_fields_stay_strict(self):
        for field in ('title', 'series', 'artist', 'album'):
            with self.assertRaisesRegex(ValueError, f'invalid {field}'):
                vision.validate({field: 'x' * 201})
        with self.assertRaisesRegex(ValueError, 'invalid episode_titles'):
            vision.validate({'episode_titles': ['x' * 201]})

    def test_visible_text_must_still_be_string(self):
        with self.assertRaisesRegex(ValueError, 'invalid visible_text'):
            vision.validate({'visible_text': ['a']})

    def test_recover_surfaces_specific_error(self):
        raw = json.dumps({'category': 'tv', 'title': 'x' * 300})
        with self.assertRaisesRegex(ValueError, 'invalid title'):
            vision.recover(raw)
        with self.assertRaisesRegex(ValueError, 'invalid title'):
            vision.recover('Answer: ' + raw)
        with self.assertRaisesRegex(ValueError, 'no unique parseable identity'):
            vision.recover('not json at all')

    def test_prompt_forbids_invented_titles(self):
        self.assertIn('literally printed in the image', vision.PROMPT)
        self.assertIn('leave the list empty', vision.PROMPT)
        self.assertNotIn('internet searches', vision.PROMPT)


if __name__ == '__main__':
    unittest.main()
