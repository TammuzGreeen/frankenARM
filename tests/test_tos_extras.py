"""Disposable catalogue imports/previews. No physical-disc qualification."""
import copy
import json
import re
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from uarm.catalogue_names import preview
from uarm.masterlists import load, match_references, scoped_source
from uarm.publication import video_assignments
from uarm.web import App
from uarm.workflow import destination

ROOT = Path(__file__).resolve().parents[1]


class TOSExtrasTests(unittest.TestCase):
    def test_disc_positions_and_counts(self):
        refs = load(ROOT / 'references' / 'masterlists')
        s2 = [ref for ref in refs if ref['facts']['season'] == 2]
        s3 = [ref for ref in refs if ref['facts']['season'] == 3]
        self.assertEqual([ref['facts']['disc'] for ref in s2], list(range(1, 8)))
        self.assertEqual([ref['facts']['disc'] for ref in s3], list(range(1, 7)))
        self.assertEqual([len(preview(ref)) for ref in s2], [4, 5, 5, 3, 4, 4, 3])
        self.assertEqual([len(preview(ref)) for ref in s3], [5, 5, 5, 5, 4, 3])
        for ref in s2 + s3:
            disc = ref['descriptive_disc']
            self.assertEqual(disc['canonical_name'],
                             f"TOS S{ref['facts']['season']}D{ref['facts']['disc']}")
            self.assertEqual(disc['observed_volume_labels'], [])
            self.assertIn('2009', disc['edition'])
            self.assertEqual(disc['catalogue_source'], ref['reference_origin']['url'])
            self.assertFalse(ref['trusted'])
            self.assertFalse(ref['presentation_authorized'])
            self.assertEqual(len(ref['facts']['episodes']),
                             sum(row['kind'] == 'episode' for row in preview(ref)))
            self.assertEqual(ref['sources'], {})
            self.assertIsNone(scoped_source(ref, 0, 'not-a-real-scan'))
        self.assertEqual(sum(row['kind'] == 'episode' for ref in s2 for row in preview(ref)), 26)
        self.assertEqual(sum(row['kind'] == 'episode' for ref in s3 for row in preview(ref)), 24)

    def test_disposable_http_import_and_individual_extra_names(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'state') as temporary:
            state = Path(temporary)
            server = App(('127.0.0.1', 0), state)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                docs = []
                for season, count in ((2, 7), (3, 6)):
                    doc = json.loads((ROOT / 'references' / 'masterlists' /
                                      f'tos-s0{season}-paramount-2009.json').read_text())
                    docs.append(doc)
                    request = urllib.request.Request(
                        f'http://127.0.0.1:{server.server_port}/api/masterlists/import',
                        json.dumps({'document': doc}).encode(), {'Content-Type': 'application/json'})
                    with urllib.request.urlopen(request) as response:
                        result = json.load(response)
                        self.assertEqual(response.status, 201)
                    self.assertEqual(result['references'], count)
                    self.assertIn('no publication authority', result['publication_status'])
                stored = [json.loads(path.read_text()) for path in (state / 'masterlists').glob('*.json')]
                self.assertEqual({doc['id']: doc for doc in stored}, {doc['id']: doc for doc in docs})
                refs = load(state / 'masterlists')
                d4 = next(ref for ref in refs if ref['id'].endswith('/s2d4'))
                d6 = next(ref for ref in refs if ref['id'].endswith('/s3d6'))
                names2, names3 = preview(d4), preview(d6)
                self.assertEqual([(row['title'], row['kind']) for row in names2], [
                    ('The Trouble with Tribbles', 'episode'),
                    ('More Tribbles, More Troubles', 'Extras'),
                    ('Trials and Tribble-ations', 'Extras')])
                self.assertEqual([row['title'] for row in names3],
                                 ['The Cage', 'The Cage', 'Where No Man Has Gone Before'])
                self.assertEqual([row['version_text'] for row in names3],
                                 ['', 'Extended Version', 'The Unaired Alternate Version of the Pilot'])
                extras = [row for row in names2 + names3 if row['kind'] == 'Extras']
                self.assertEqual(len(extras), 5)
                self.assertEqual(len({row['preview_name'].casefold() for row in extras}), 5)
                for row in extras:
                    self.assertTrue(row['preview_name'].startswith('Extras/'))
                    self.assertIn(row['title'], row['preview_name'])
                    self.assertIn(row['version_text'], row['preview_name'])
                    self.assertFalse(re.search(r'S\d+E\d+', row['preview_name']))
                    self.assertTrue(set(row).isdisjoint({'episode', 'number', 'season', 'source_id',
                                                        'version', 'vfx', 'presentation_plan'}))
                    self.assertFalse(row['authoritative'])
                    with self.assertRaises((KeyError, ValueError)):
                        destination('tv', row, 0)
                self.assertFalse((state / 'released').exists())
                # Imported catalogue order is never an explicit scanned-source map.
                for ref in (d4, d6):
                    fields = {'category': 'tv', 'series': 'Star Trek: The Original Series',
                              'season': ref['facts']['season'], 'disc': ref['facts']['disc'],
                              'episodes': [1, 2, 3]}
                    observations = [{'model': f'fixture-{n}', 'fields': copy.deepcopy(fields)}
                                    for n in (1, 2)]
                    self.assertEqual(video_assignments('tv', [0, 1, 2], observations), {})
                    self.assertNotEqual(match_references(refs, observations, 'tv')['status'], 'matched')
                    self.assertIsNone(scoped_source(ref, 0, 'not-a-real-scan'))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_preview_refuses_injected_mapping_vfx_and_collisions(self):
        base = {'descriptive_disc': {'canonical_name': 'TOS S3D6', 'catalogue_items': [
            {'kind': 'Extras', 'title': 'The Cage'}]}}
        for key in ('episode', 'number', 'source_id', 'version', 'vfx'):
            ref = copy.deepcopy(base)
            ref['descriptive_disc']['catalogue_items'][0][key] = 1
            with self.subTest(key=key), self.assertRaises(ValueError):
                preview(ref)
        ref = copy.deepcopy(base)
        ref['descriptive_disc']['catalogue_items'] *= 2
        with self.assertRaisesRegex(ValueError, 'collision'):
            preview(ref)
        unknown = {'descriptive_disc': {'canonical_name': 'Unknown disc',
                                       'catalogue_contents': ['The Cage']}}
        self.assertEqual(preview(unknown)[0]['kind'], 'unclassified')
        for disc in ('malformed', {'canonical_name': 'Disc', 'catalogue_contents': None}):
            with self.subTest(disc=disc), self.assertRaises(ValueError):
                preview({'descriptive_disc': disc})
