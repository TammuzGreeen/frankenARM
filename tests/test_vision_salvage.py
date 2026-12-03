import unittest

from uarm.vision import observe, validate

from vision_serving import fake_model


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


if __name__ == '__main__':
    unittest.main()
