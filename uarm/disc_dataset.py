"""Photo-only V3 webcam dataset; never reads optical media or calls inference."""
import hashlib
import json
import os
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .benchmark import durable_json

FIELDS = ('media_type', 'title', 'franchise', 'series', 'season',
          'disc_number', 'episode_range', 'edition')
EXTRA_FIELDS = {'movie': ('release_year',),
                'music': ('artist', 'album', 'track_count', 'track_number', 'track_title'),
                'audiobook': ('book_title', 'author', 'track_count', 'track_number', 'track_title')}
ID = re.compile(r'[0-9a-f]{32}\Z')
MAX_IMAGES = 8


class Dataset:
    def __init__(self, state):
        self.root = Path(state) / 'benchmark-v3-webcam'
        if self.root.is_symlink():
            raise ValueError('unsafe dataset root')
        self.root.mkdir(exist_ok=True)
        self.drafts = self.root / 'drafts'
        self.images = self.root / 'images'
        self.derived = self.root / 'derived'
        for folder in (self.drafts, self.images, self.derived):
            if folder.is_symlink():
                raise ValueError('unsafe dataset directory')
            folder.mkdir(exist_ok=True)
        self.manifest = self.root / 'manifest.json'

    def _draft(self, draft_id):
        if not isinstance(draft_id, str) or not ID.fullmatch(draft_id):
            raise ValueError('invalid draft ID')
        path = self.drafts / (draft_id + '.json')
        if path.is_symlink() or not path.is_file():
            raise ValueError('draft unavailable')
        doc = json.loads(path.read_text())
        if doc.get('draft_id') != draft_id or not isinstance(doc.get('images'), list):
            raise ValueError('invalid draft record')
        return path, doc

    def new(self):
        draft_id = uuid.uuid4().hex
        durable_json(self.drafts / (draft_id + '.json'),
                     {'draft_id': draft_id, 'images': [], 'created_utc': datetime.now(timezone.utc).isoformat()})
        return self.get(draft_id)

    def get(self, draft_id):
        _, doc = self._draft(draft_id)
        return doc

    def add(self, draft_id, data, camera, inspection, crop=None):
        path, doc = self._draft(draft_id)
        if len(doc['images']) >= MAX_IMAGES:
            raise ValueError('maximum snapshots per disc reached')
        if (not isinstance(data, bytes) or not 500 <= len(data) <= 20 * 1024 * 1024 or
                not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9') or
                not isinstance(camera, dict) or camera.get('full_frame_unprocessed') is not True or
                not re.fullmatch(r'/dev/video\d+', str(camera.get('camera_device'))) or
                not isinstance(camera.get('negotiated'), dict) or
                camera['negotiated'].get('pixel_format') != 'MJPG' or
                (camera['negotiated'].get('width'), camera['negotiated'].get('height')) != (3840, 2160) or
                not isinstance(camera['negotiated'].get('fps'), (int, float)) or
                not isinstance(camera.get('qualification'), dict) or
                camera['qualification'].get('status') != 'qualified' or
                camera['qualification'].get('stable_count', 0) < 16 or
                camera['qualification'].get('frames_examined', 0) < 16 or
                camera['qualification'].get('selected_metrics', {}).get('sharpness', 0) <
                    camera['qualification'].get('sharpness_floor', 20) or
                camera['qualification'].get('selected_metrics', {}).get('stable') is not True or
                not isinstance(inspection, bytes) or not 500 <= len(inspection) <= 20 * 1024 * 1024 or
                not inspection.startswith(b'\xff\xd8') or not inspection.endswith(b'\xff\xd9')):
            raise ValueError('unqualified host camera frame')
        if crop is not None and (not isinstance(crop, bytes) or
                not 500 <= len(crop) <= 8 * 1024 * 1024 or
                not crop.startswith(b'\xff\xd8') or not crop.endswith(b'\xff\xd9')):
            raise ValueError('invalid disc crop')
        image_id = uuid.uuid4().hex
        directory = self.drafts / draft_id
        if directory.is_symlink():
            raise ValueError('unsafe draft image directory')
        directory.mkdir(exist_ok=True)
        image = directory / (image_id + '.jpg')
        with image.open('xb') as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        inspection_path = directory / (image_id + '-inspection.jpg')
        with inspection_path.open('xb') as output:
            output.write(inspection)
            output.flush()
            os.fsync(output.fileno())
        if crop is not None:
            with (directory / (image_id + '-crop.jpg')).open('xb') as output:
                output.write(crop)
                output.flush()
                os.fsync(output.fileno())
        row = {'image_id': image_id, 'sha256': hashlib.sha256(data).hexdigest(),
               'bytes': len(data), 'capture_metadata': camera,
               'inspection': {'bytes': len(inspection),
                               'sha256': hashlib.sha256(inspection).hexdigest()}}
        if crop is not None:
            row['crop'] = {'bytes': len(crop), 'sha256': hashlib.sha256(crop).hexdigest()}
        doc['images'].append(row)
        durable_json(path, doc)
        return row

    def remove(self, draft_id, image_id):
        path, doc = self._draft(draft_id)
        if not isinstance(image_id, str) or not ID.fullmatch(image_id):
            raise ValueError('invalid image ID')
        row = next((r for r in doc['images'] if r.get('image_id') == image_id), None)
        if row is None:
            raise ValueError('image not in draft')
        image = self.drafts / draft_id / (image_id + '.jpg')
        inspected = self.drafts / draft_id / (image_id + '-inspection.jpg')
        self._verify(image, row)
        if 'inspection' in row:
            self._verify(inspected, row['inspection'])
        crop_path = self.drafts / draft_id / (image_id + '-crop.jpg')
        if 'crop' in row:
            self._verify(crop_path, row['crop'])
        image.unlink()
        if 'inspection' in row:
            inspected.unlink()
        if 'crop' in row:
            crop_path.unlink()
        doc['images'].remove(row)
        durable_json(path, doc)
        return doc

    @staticmethod
    def _verify(path, row):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_size != row['bytes'] or hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']):
            raise ValueError('image differs from captured bytes')

    def _manifest(self):
        if self.manifest.is_symlink():
            raise ValueError('unsafe manifest')
        if not self.manifest.exists():
            return {'schema_version': 1, 'dataset_id': 'uarm-v3-physical-webcam',
                    'purpose': 'Operator-validated physical-disc webcam photographs; no inference or rip',
                    'images': []}
        doc = json.loads(self.manifest.read_text())
        if (doc.get('schema_version') != 1 or doc.get('dataset_id') != 'uarm-v3-physical-webcam' or
                not isinstance(doc.get('images'), list)):
            raise ValueError('unknown dataset manifest')
        return doc

    @staticmethod
    def _source(source):
        if not isinstance(source, dict) or source.get('kind') not in ('visible', 'independent'):
            raise ValueError('field provenance required')
        if source['kind'] == 'visible':
            image_id = source.get('image_id')
            if not isinstance(image_id, str) or not ID.fullmatch(image_id):
                raise ValueError('visible evidence needs a snapshot ID')
            return {'source_type': 'user_confirmation',
                'evidence': 'visible on physical disc in snapshot ' + image_id,
                'image_id': image_id, 'provenance_kind': 'visible'}
        reference = source.get('reference')
        if not isinstance(reference, str) or not reference.strip() or len(reference) > 500:
            raise ValueError('independent confirmation needs provenance')
        return {'source_type': 'user_confirmation', 'reference': reference.strip(),
                'provenance_kind': 'independent'}

    @staticmethod
    def _truth(fields):
        if not isinstance(fields, dict) or set(fields) != set(FIELDS):
            raise ValueError('all V3 fields require explicit status')
        truth = {}
        for key in FIELDS:
            item = fields[key]
            if not isinstance(item, dict) or item.get('status') not in ('validated', 'unknown'):
                raise ValueError('invalid truth status: ' + key)
            status, value, source = item['status'], item.get('value'), item.get('source')
            if status == 'unknown':
                if value is not None or source is not None:
                    raise ValueError('unknown field must have null value and source')
                truth[key] = {'status': 'unknown', 'value': None, 'sources': []}
                continue
            if key in ('season', 'disc_number'):
                if type(value) is not int or not 1 <= value <= 999:
                    raise ValueError('invalid number: ' + key)
            elif key == 'episode_range':
                if (not isinstance(value, dict) or set(value) != {'start', 'end'} or
                        not any(value.values()) or any(type(n) is not int or not 1 <= n <= 999
                            for n in value.values() if n is not None) or
                        (value['start'] and value['end'] and value['start'] > value['end'])):
                    raise ValueError('invalid episode range')
            elif not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValueError('invalid field value: ' + key)
            if key == 'media_type' and value not in ('movie', 'tv'):
                raise ValueError('invalid media type')
            try:
                provenance = Dataset._source(source)
            except ValueError as exc:
                raise ValueError(key + ': ' + str(exc)) from exc
            truth[key] = {'status': status, 'value': value, 'sources': [provenance]}
        return truth

    def save(self, draft_id, fields, *, disc_format, printed_identifier=None, notes='',
             media_category=None, media_category_source=None, additional_fields=None):
        path, draft = self._draft(draft_id)
        if not draft['images'] or len(draft['images']) > MAX_IMAGES:
            raise ValueError('one to eight snapshots required')
        if not isinstance(disc_format, dict) or disc_format.get('status') not in ('unknown', 'validated'):
            raise ValueError('invalid disc format')
        if disc_format['status'] == 'unknown':
            if disc_format.get('value') is not None or disc_format.get('source') is not None:
                raise ValueError('unknown disc format must have no provenance')
            format_value, format_source = 'unknown', None
        else:
            if disc_format.get('value') not in ('dvd', 'blu-ray', 'cd'):
                raise ValueError('invalid disc format')
            format_value, format_source = disc_format['value'], self._source(disc_format.get('source'))
        if not isinstance(notes, str) or len(notes) > 1000:
            raise ValueError('invalid optional metadata')
        truth = self._truth(fields)
        category = media_category or truth['media_type']['value']
        if category not in ('tv', 'movie', 'music', 'audiobook'):
            raise ValueError('select a media category')
        if category in ('music', 'audiobook'):
            if truth['media_type']['status'] != 'unknown':
                raise ValueError('V3 media type must remain unknown for music or audiobook')
        elif truth['media_type']['status'] == 'validated' and truth['media_type']['value'] != category:
            raise ValueError('media category disagrees with validated media type')
        if media_category_source is not None:
            category_source = self._source(media_category_source)
        else:
            category_source = None
        if additional_fields is None:
            additional_fields = {}
        if not isinstance(additional_fields, dict) or set(additional_fields) - set(EXTRA_FIELDS.get(category, ())):
            raise ValueError('invalid additional ground-truth field')
        extra = {}
        for key in EXTRA_FIELDS.get(category, ()):
            item = additional_fields.get(key, {'status': 'unknown', 'value': None, 'source': None})
            if not isinstance(item, dict) or item.get('status') not in ('unknown', 'validated'):
                raise ValueError('invalid additional truth status: ' + key)
            if item['status'] == 'unknown':
                if item.get('value') is not None or item.get('source') is not None:
                    raise ValueError('unknown field must have null value and source')
                extra[key] = {'status': 'unknown', 'value': None, 'sources': []}
            else:
                value = item.get('value')
                if key in ('track_number', 'track_count', 'release_year'):
                    if type(value) is not int or not 1 <= value <= (9999 if key == 'release_year' else 999):
                        raise ValueError('invalid ' + key)
                elif not isinstance(value, str) or not value.strip() or len(value) > 200:
                    raise ValueError('invalid additional field value: ' + key)
                try:
                    provenance = self._source(item.get('source'))
                except ValueError as exc:
                    raise ValueError(key + ': ' + str(exc)) from exc
                extra[key] = {'status': 'validated', 'value': value,
                              'sources': [provenance]}
        ids = {r['image_id'] for r in draft['images']}
        printed = None
        if printed_identifier is not None:
            if (not isinstance(printed_identifier, dict) or
                    not isinstance(printed_identifier.get('value'), str) or
                    not 1 <= len(printed_identifier['value'].strip()) <= 200):
                raise ValueError('invalid printed identifier')
            printed = {'value': printed_identifier['value'].strip(),
                       'source': self._source(printed_identifier.get('source'))}
        for provenance in ([p for field in truth.values() for p in field['sources']] +
                [p for field in extra.values() for p in field['sources']] +
                ([category_source] if category_source else []) +
                ([printed['source']] if printed else []) + ([format_source] if format_source else [])):
            if provenance.get('provenance_kind') == 'visible' and provenance['image_id'] not in ids:
                raise ValueError('visible evidence must refer to a retained snapshot')
        doc = self._manifest()
        if any(r.get('physical_disc_id') == draft_id for r in doc['images']):
            raise ValueError('disc already saved')
        rows = []
        for image in draft['images']:
            if (image.get('capture_metadata', {}).get('qualification', {}).get('status') != 'qualified' or
                    not isinstance(image.get('inspection'), dict)):
                raise ValueError('legacy or unqualified snapshot: delete / retake before saving')
            name = image['image_id'] + '.jpg'
            source = self.drafts / draft_id / name
            target = self.images / name
            inspection_name = image['image_id'] + '-inspection.jpg'
            inspection_source = self.drafts / draft_id / inspection_name
            inspection_target = self.derived / inspection_name
            crop_name = image['image_id'] + '-crop.jpg'
            crop_source = self.drafts / draft_id / crop_name
            crop_target = self.derived / crop_name
            if source.exists() and not source.is_symlink():
                self._verify(source, image)
                if target.exists() or target.is_symlink():
                    raise ValueError('image destination already used')
            elif target.exists() and not target.is_symlink():
                # A previous attempt may have moved an image before the manifest
                # could be durably written. Only this draft's exact hash resumes.
                self._verify(target, image)
            else:
                raise ValueError('image destination already used')
            if inspection_source.exists() and not inspection_source.is_symlink():
                self._verify(inspection_source, image['inspection'])
                if inspection_target.exists() or inspection_target.is_symlink():
                    raise ValueError('inspection destination already used')
            elif inspection_target.exists() and not inspection_target.is_symlink():
                self._verify(inspection_target, image['inspection'])
            else:
                raise ValueError('inspection image unavailable')
            if 'crop' in image:
                if crop_source.exists() and not crop_source.is_symlink():
                    self._verify(crop_source, image['crop'])
                    if crop_target.exists() or crop_target.is_symlink():
                        raise ValueError('crop destination already used')
                elif crop_target.exists() and not crop_target.is_symlink():
                    self._verify(crop_target, image['crop'])
                else:
                    raise ValueError('crop unavailable')
            rows.append({'image_id': image['image_id'], 'image_path': 'images/' + name,
                         'sha256': image['sha256'], 'physical_disc_id': draft_id,
                         'physical_disc_group_status': 'verified', 'ground_truth': truth,
                         'verification': [], 'visible_contents': [],
                         'capture_metadata': {**image['capture_metadata'], 'disc_format': format_value,
                             'disc_format_source': format_source,
                             'printed_disc_identifier': printed,
                             'notes': notes, 'original_bytes': image['bytes'],
                              'inspection_image_path': 'derived/' + inspection_name,
                              'inspection_sha256': image['inspection']['sha256'],
                              **({'disc_crop_path': 'derived/' + crop_name,
                                  'disc_crop_sha256': image['crop']['sha256']} if 'crop' in image else {}),
                              'source_dataset': 'uarm-physical-webcam',
                              'selected_media_category': category,
                              'media_category_source': category_source,
                              'additional_ground_truth': extra}})
        for image in draft['images']:
            source = self.drafts / draft_id / (image['image_id'] + '.jpg')
            if source.exists():
                source.rename(self.images / (image['image_id'] + '.jpg'))
            derived = self.drafts / draft_id / (image['image_id'] + '-inspection.jpg')
            if derived.exists():
                derived.rename(self.derived / (image['image_id'] + '-inspection.jpg'))
            cropped = self.drafts / draft_id / (image['image_id'] + '-crop.jpg')
            if cropped.exists():
                cropped.rename(self.derived / (image['image_id'] + '-crop.jpg'))
        doc['images'].extend(rows)
        durable_json(self.manifest, doc)
        path.unlink()
        (self.drafts / draft_id).rmdir()
        return {'physical_disc_id': draft_id, 'images': len(rows), 'manifest': str(self.manifest)}
