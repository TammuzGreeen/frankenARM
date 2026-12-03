import unittest

from uarm.vision import observe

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


if __name__ == '__main__':
    unittest.main()
