import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from uarm.audio_metadata import musicbrainz_disc_id, reconcile, lookup
from uarm.audio_tags import audio_frames_hash, planned_tags, tag_completed_flac
from uarm.store import Store
from uarm.workflow import release


STATE = Path(__file__).resolve().parents[1] / 'state'


class AudioMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.toc = {'track_count': 2, 'offsets_frames': [150, 7650],
                    'length_seconds': 202, 'tracks': [
                        {'source_id': 1, 'start_frame': 150, 'duration_frames': 7500},
                        {'source_id': 2, 'start_frame': 7650, 'duration_frames': 7500}]}

    def tearDown(self): self.tmp.cleanup()

    def test_toc_corroborates_all_catalogue_candidates_and_source_numbers(self):
        disc_id = musicbrainz_disc_id(self.toc)
        self.assertEqual(len(disc_id), 28)
        release = {'id': 'catalogue-fixture', 'title': 'Audio Drama', 'artist-credit-phrase': 'The Cast',
                   'media': [{'format': 'CD', 'discs': [{'id': disc_id}], 'tracks': [
                       {'number': '1', 'length': 100000, 'recording': {'title': 'Chapter One'}},
                       {'number': '2', 'length': 100000, 'recording': {'title': 'Chapter Two'}}]}]}
        observations = [{'fields': {'category': 'audiobook', 'book': 'Audio Drama',
                         'visible_text': 'Audio Drama'}}, {'error': 'missing response'}]
        record = reconcile(self.toc, observations, {'releases': [release]}, disc_id)
        self.assertEqual(record['catalogue']['status'], 'corroborated')
        self.assertEqual(record['facts']['tracks'], [1, 2])
        self.assertEqual(record['facts']['track_titles']['2'], 'Chapter Two')
        release['media'][0]['tracks'][0]['length'] = 70000
        self.assertEqual(reconcile(self.toc, observations, {'releases': [release]}, disc_id)
                         ['catalogue']['status'], 'unmatched')

    def test_optional_lookup_transmits_only_toc_disc_id(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self, _): return b'{"releases": []}'
        def open_request(request, timeout):
            self.assertEqual(timeout, 12)
            self.assertTrue(request.full_url.startswith('https://musicbrainz.org/ws/2/discid/'))
            self.assertIn(musicbrainz_disc_id(self.toc), request.full_url)
            self.assertNotIn('/dev/', request.full_url)
            return Response()
        self.assertEqual(lookup(self.toc, opener=open_request)[0], {'releases': []})

    def test_conflicting_album_or_roles_are_not_silently_promoted(self):
        record = reconcile(self.toc, [{'fields': {'album': 'First', 'artist': 'Singer'}},
                                      {'fields': {'album': 'Second', 'performer': 'Narrator'}}])
        self.assertNotIn('album', record['facts'])
        self.assertEqual(record['conflicts']['album'], ['First', 'Second'])
        tags = planned_tags('audiobook', {'track': 1, 'book': 'Story', 'performer': 'Reader'})
        self.assertNotIn('ARTIST', tags)
        self.assertNotIn('AUTHOR', tags)
        self.assertEqual(tags['PERFORMER'], 'Reader')

    @unittest.skipUnless(all(shutil.which(x) for x in ('ffmpeg', 'flac', 'metaflac')),
                         'audio tag executables unavailable')
    def test_guarded_audio_review_release_tags_without_changing_audio_frames(self):
        with Store(self.root / 'uarm.db') as store:
            scan = self.root / 'scans' / 'fixture'
            scan.mkdir(parents=True)
            (scan / 'toc.json').write_text(json.dumps(self.toc))
            cycle = store.create('/dev/sr0', 'audiobook', {'simulated': False,
                                  'scan_reference': str(scan)})
            store.state(cycle, 'review')
            folder = self.root / 'detention' / cycle / 'source-1'
            folder.mkdir(parents=True)
            path = folder / f'DETAINED_{cycle}_source1.flac'
            output = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'anullsrc=r=44100:cl=mono', '-t', '0.25', '-y', str(path)],
                check=False, capture_output=True, timeout=15)
            self.assertEqual(output.returncode, 0, output.stderr.decode(errors='replace'))
            import hashlib
            initial = audio_frames_hash(path)
            raw = path.read_bytes()
            store.reserve(cycle, 1, path)
            store.source_state(cycle, 1, 'complete', {'simulated': False, 'verified': True,
                'process_exit': 0, 'duration': .25, 'bytes': len(raw),
                'sha256': hashlib.sha256(raw).hexdigest(), 'streams': [{'codec_type': 'audio'}]})
            facts = {'source_id': 1, 'track': 1, 'book': 'Story', 'performer': 'Reader'}
            preview = release(store, cycle, 1, self.root / 'released', 'audiobook', facts, dry_run=True)
            self.assertFalse(preview.exists())
            self.assertEqual(path.read_bytes(), raw)
            result = release(store, cycle, 1, self.root / 'released', 'audiobook', facts)
            self.assertEqual(result, preview)
            self.assertEqual(audio_frames_hash(result), initial)
            self.assertEqual(store.source(cycle, 1)['state'], 'released')
            tags = subprocess.run(['metaflac', '--show-tag=ALBUM', str(result)],
                                  check=True, capture_output=True, text=True)
            self.assertEqual(tags.stdout.strip(), 'ALBUM=Story')
