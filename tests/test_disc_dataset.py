import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from uarm.disc_dataset import Dataset, FIELDS

STATE = Path(__file__).resolve().parents[1] / 'state'


def truth(image_id):
    fields = {name: {'status': 'unknown', 'value': None, 'source': None} for name in FIELDS}
    fields['media_type'] = {'status': 'validated', 'value': 'tv',
                            'source': {'kind': 'visible', 'image_id': image_id}}
    fields['series'] = {'status': 'validated', 'value': 'Example',
                        'source': {'kind': 'independent', 'reference': 'Operator-confirmed disc inventory entry 12'}}
    fields['season'] = {'status': 'validated', 'value': 2,
                        'source': {'kind': 'visible', 'image_id': image_id}}
    fields['episode_range'] = {'status': 'validated', 'value': {'start': 1, 'end': 4},
                               'source': {'kind': 'independent', 'reference': 'Verified printed episode guide, entry 12'}}
    return fields


def disc_format(image_id, value='dvd'):
    return {'status':'validated', 'value':value,
            'source':{'kind':'visible','image_id':image_id}}


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=STATE)
        self.dataset = Dataset(self.folder.name)
        self.jpeg = b'\xff\xd8' + b'unaltered-camera-fixture' * 50 + b'\xff\xd9'
        self.inspection = b'\xff\xd8' + b'rotated-inspection-fixture' * 50 + b'\xff\xd9'
        self.crop = b'\xff\xd8' + b'disc-region-fixture' * 50 + b'\xff\xd9'
        self.metadata = {'camera_device': '/dev/video0', 'width': 3840, 'height': 2160,
                          'fps': 15, 'input_format': 'mjpeg', 'frame_encoding': 'mjpeg_passthrough',
                          'captured_utc': '2026-11-09T00:00:00+00:00', 'full_frame_unprocessed': True,
                          'negotiated': {'width': 3840, 'height': 2160, 'pixel_format': 'MJPG', 'fps': 15},
                          'qualification': {'status': 'qualified', 'stable_count': 16,
                                            'frames_examined': 31, 'selected_metrics':
                                            {'sharpness': 730, 'stable': True}}}

    def tearDown(self):
        self.folder.cleanup()

    def test_two_originals_share_truth_without_prior_dataset_or_rip(self):
        draft = self.dataset.new()['draft_id']
        discarded = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
        self.dataset.remove(draft, discarded['image_id'])
        first = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection, self.crop)
        second_bytes = self.jpeg[:-2] + b'different-view\xff\xd9'
        second = self.dataset.add(draft, second_bytes, self.metadata, self.inspection)
        result = self.dataset.save(draft, truth(first['image_id']), disc_format=disc_format(first['image_id']),
            printed_identifier={'value':'ABC-12','source':{'kind':'visible','image_id':second['image_id']}},
            notes='Actual physical disc; fixture only')
        self.assertEqual(result['images'], 2)
        document = json.loads(self.dataset.manifest.read_text())
        self.assertEqual(document['schema_version'], 1)
        self.assertEqual({r['physical_disc_id'] for r in document['images']}, {draft})
        self.assertEqual({r['ground_truth']['season']['value'] for r in document['images']}, {2})
        for row, data in zip(document['images'], (self.jpeg, second_bytes)):
            self.assertEqual((self.dataset.root / row['image_path']).read_bytes(), data)
            self.assertEqual(row['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual((self.dataset.root / row['capture_metadata']['inspection_image_path']).read_bytes(), self.inspection)
            if row['image_id'] == first['image_id']:
                self.assertEqual((self.dataset.root / row['capture_metadata']['disc_crop_path']).read_bytes(), self.crop)
            self.assertEqual(row['capture_metadata']['disc_format'], 'dvd')
        self.assertFalse((self.dataset.drafts / (draft + '.json')).exists())
        with self.assertRaises(ValueError):
            self.dataset.save(draft, truth(first['image_id']), disc_format=disc_format(first['image_id']))

    def test_independent_provenance_and_visible_retained_image_required(self):
        draft = self.dataset.new()['draft_id']
        row = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
        fields = truth(row['image_id'])
        fields['series']['source']['reference'] = ''
        with self.assertRaises(ValueError):
            self.dataset.save(draft, fields, disc_format=disc_format(row['image_id']))
        fields = truth(row['image_id'])
        fields['season']['source']['image_id'] = 'f'*32
        with self.assertRaises(ValueError):
            self.dataset.save(draft, fields, disc_format=disc_format(row['image_id']))
        fields = truth(row['image_id'])
        fields['title'] = {'status': 'validated', 'value': 'Unknown without evidence', 'source': None}
        with self.assertRaises(ValueError):
            self.dataset.save(draft, fields, disc_format=disc_format(row['image_id'],'blu-ray'))
        self.assertFalse(self.dataset.manifest.exists())

    def test_rejects_changed_images_and_nonhost_capture(self):
        draft = self.dataset.new()['draft_id']
        with self.assertRaises(ValueError):
            self.dataset.add(draft, self.jpeg, {'camera_device': '/dev/video0'}, self.inspection)
        with self.assertRaises(ValueError):
            self.dataset.add(draft, self.jpeg, {**self.metadata, 'qualification': {'status': 'rejected'}}, self.inspection)
        row = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
        image = self.dataset.drafts / draft / (row['image_id'] + '.jpg')
        image.write_bytes(self.jpeg + b'changed')
        with self.assertRaises(ValueError):
            self.dataset.save(draft, truth(row['image_id']), disc_format=disc_format(row['image_id']))
        self.assertFalse(self.dataset.manifest.exists())

    def test_tampered_inspection_and_legacy_draft_cannot_enter_manifest(self):
        draft = self.dataset.new()['draft_id']
        row = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
        inspected = self.dataset.drafts / draft / (row['image_id'] + '-inspection.jpg')
        inspected.write_bytes(self.inspection + b'altered')
        with self.assertRaises(ValueError):
            self.dataset.save(draft, truth(row['image_id']), disc_format=disc_format(row['image_id']))
        self.assertFalse(self.dataset.manifest.exists())
        inspected.write_bytes(self.inspection)
        docpath = self.dataset.drafts / (draft + '.json')
        doc = json.loads(docpath.read_text())
        doc['images'][0]['capture_metadata'].pop('qualification')
        docpath.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, 'legacy or unqualified'):
            self.dataset.save(draft, truth(row['image_id']), disc_format=disc_format(row['image_id']))

    def test_tampered_crop_blocks_save_without_moving_original(self):
        draft = self.dataset.new()['draft_id']
        row = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection, self.crop)
        crop = self.dataset.drafts / draft / (row['image_id'] + '-crop.jpg')
        crop.write_bytes(self.crop + b'changed')
        with self.assertRaises(ValueError):
            self.dataset.save(draft, truth(row['image_id']), disc_format=disc_format(row['image_id']))
        self.assertFalse(self.dataset.manifest.exists())
        self.assertEqual((self.dataset.drafts / draft / (row['image_id'] + '.jpg')).read_bytes(), self.jpeg)

    def test_music_and_audiobook_use_sourced_supplemental_truth_without_false_v3_media_type(self):
        for category, field in (('music', 'artist'), ('audiobook', 'book_title')):
            with self.subTest(category=category):
                draft = self.dataset.new()['draft_id']
                image = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
                fields = {key: {'status':'unknown', 'value':None, 'source':None} for key in FIELDS}
                extra = {field: {'status':'validated', 'value':'Example',
                                 'source':{'kind':'visible', 'image_id':image['image_id']}}}
                self.dataset.save(draft, fields, media_category=category,
                    additional_fields=extra, disc_format={'status':'unknown','value':None,'source':None})
                row = self.dataset._manifest()['images'][-1]
                self.assertEqual(row['ground_truth']['media_type']['status'], 'unknown')
                self.assertEqual(row['capture_metadata']['selected_media_category'], category)
                self.assertEqual(row['capture_metadata']['additional_ground_truth'][field]['sources'][0]['image_id'], image['image_id'])
                for key, item in row['capture_metadata']['additional_ground_truth'].items():
                    if key != field:
                        self.assertEqual((item['status'], item['sources']), ('unknown', []))

    def test_supplemental_truth_requires_real_source_and_retained_snapshot(self):
        draft = self.dataset.new()['draft_id']
        row = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
        fields = {key: {'status':'unknown', 'value':None, 'source':None} for key in FIELDS}
        for source in (None, {'kind':'independent', 'reference':'  '},
                       {'kind':'visible', 'image_id':'f'*32}):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.dataset.save(draft, fields, media_category='music',
                    additional_fields={'artist':{'status':'validated','value':'Example','source':source}},
                    disc_format={'status':'unknown','value':None,'source':None})
        with self.assertRaises(ValueError):
            self.dataset.save(draft, fields, media_category='music',
                additional_fields={'artist': {'status':'unknown','value':'unsourced','source':None}},
                disc_format={'status':'unknown','value':None,'source':None})
        self.assertFalse(self.dataset.manifest.exists())

    def test_simplified_categories_preserve_v3_unknowns_and_new_optional_fields(self):
        samples = (
            ('tv', 'series', 'Star Trek: Voyager', 'episode_range', {'start':1,'end':4}),
            ('movie', 'title', 'Example Movie', 'release_year', 1996),
            ('music', 'artist', 'Example Artist', 'track_count', 12),
            ('audiobook', 'book_title', 'Example Drama', 'track_count', 8),
        )
        for category, main, value, extra_name, extra_value in samples:
            with self.subTest(category=category):
                draft = self.dataset.new()['draft_id']
                image = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection, self.crop)
                fields = {key: {'status':'unknown','value':None,'source':None} for key in FIELDS}
                extra = {}
                item = {'status':'validated','value':value,
                        'source':{'kind':'visible','image_id':image['image_id']}}
                if main in FIELDS:
                    fields[main] = item
                else:
                    extra[main] = item
                item = {'status':'validated','value':extra_value,
                        'source':{'kind':'independent','reference':'Operator catalogue'}}
                if extra_name in FIELDS:
                    fields[extra_name] = item
                else:
                    extra[extra_name] = item
                result = self.dataset.save(draft, fields, media_category=category,
                    additional_fields=extra,
                    disc_format={'status':'unknown','value':None,'source':None})
                self.assertEqual(result['images'], 1)
                row = self.dataset._manifest()['images'][-1]
                self.assertEqual(row['capture_metadata']['selected_media_category'],category)
                self.assertEqual(row['ground_truth']['franchise']['status'],'unknown')
                self.assertEqual(row['ground_truth']['media_type']['status'],'unknown')
                self.assertEqual(row['capture_metadata']['disc_format'],'unknown')
                self.assertEqual((self.dataset.root/row['image_path']).read_bytes(),self.jpeg)
                self.assertEqual((self.dataset.root/row['capture_metadata']['inspection_image_path']).read_bytes(),self.inspection)
                selected = (row['ground_truth'] if extra_name in FIELDS else
                            row['capture_metadata']['additional_ground_truth'])
                self.assertEqual(selected[extra_name]['value'],extra_value)
                self.assertEqual(selected[extra_name]['sources'][0]['provenance_kind'],'independent')

    def test_empty_optional_fields_do_not_invent_sources_or_values(self):
        draft = self.dataset.new()['draft_id']
        image = self.dataset.add(draft, self.jpeg, self.metadata, self.inspection)
        fields = {key: {'status':'unknown','value':None,'source':None} for key in FIELDS}
        result = self.dataset.save(draft, fields, media_category='movie',
            disc_format={'status':'unknown','value':None,'source':None})
        self.assertEqual(result['images'],1)
        row = self.dataset._manifest()['images'][0]
        self.assertEqual(row['capture_metadata']['additional_ground_truth']['release_year']['status'],'unknown')
        self.assertEqual(row['ground_truth']['title']['sources'],[])
        self.assertEqual(row['ground_truth']['episode_range']['value'],None)
