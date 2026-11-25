import asyncio
import json
import tempfile
import unittest
from presentation_fixtures import confirm_single
from pathlib import Path

from uarm.publication import video_assignments
from uarm.modes import assess_cycle
from uarm.real import run_real
from uarm.scan import Title
from uarm.store import Store


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def vision(model, **fields):
    return {'model': model, 'fields': fields}


class PublicationTests(unittest.TestCase):
    def test_two_distinct_successful_models_required(self):
        good = [vision('one', category='movie', title='Film'),
                vision('two', category='movie', title='Film')]
        self.assertIn(2, video_assignments('movie', [2], good))
        self.assertEqual(video_assignments('movie', [2], good[:1]), {})
        self.assertEqual(video_assignments('movie', [2], [good[0], {**good[1], 'model':'one'}]), {})
        self.assertEqual(video_assignments('movie', [2], [good[0], {**good[1], 'error':'timeout'}]), {})
        self.assertEqual(video_assignments('movie', [2], [good[0], vision('two', category='movie', title='Other')]), {})
        self.assertEqual(video_assignments('movie', [2], [good[0], vision('two', category='movie', title='Film', edition='cut')]), {})

    def test_tv_mapping_requires_confirmed_count_and_no_duplicate(self):
        good = [vision('one', category='tv', series='Series', season=2, episodes=[1, 2]),
                vision('two', category='tv', series='Series', season=2, episodes=[1, 2])]
        self.assertEqual(video_assignments('tv', [3, 7], good), {})
        self.assertEqual(video_assignments('tv', [3], good), {})
        self.assertEqual(video_assignments('tv', [3, 7], good, explicit={3: 1, 7: 1}), {})
        self.assertEqual(video_assignments('tv', [3, 7], good,
            explicit={3: 2, 7: 1})[3]['episode'], 2)

    def test_verified_video_publishes_independently_after_two_models(self):
        class FakeExtractor:
            enabled = True
            async def extract(self, disc, source, cycle, folder, *, on_progress, expected_duration):
                folder.mkdir(parents=True, exist_ok=False)
                output = folder / f'DETAINED_{cycle}_source{source}.mkv'
                output.write_bytes(b'fixture, not physical media')
                return output, {'process_exit': 0, 'verified': True,
                                'bytes': output.stat().st_size, 'duration': expected_duration,
                                'streams': [{'codec_type':'video'}]}
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            root = Path(tmp)
            scan = root / 'scans' / 'fixture'
            scan.mkdir(parents=True)
            (scan / 'scan.txt').write_text('fake robot output')
            photo = root / 'snapshots' / 'disc-fixture.jpg'
            photo.parent.mkdir()
            photo.write_bytes(b'\xff\xd8' + b'x' * 600 + b'\xff\xd9')
            observations = [vision('one', category='movie', title='Film'),
                            vision('two', category='movie', title='Film')]
            async def recognize(_cycle):
                return observations
            with Store(root / 'uarm.db') as store:
                cycle, _ = asyncio.run(run_real(store, root, 'movie', [Title(2, 7200)],
                    FakeExtractor(), recognize, drive='/dev/sr0', scan_reference=str(scan),
                    snapshot_reference=str(photo),
                    photo_disc_confirmed=True, auto_association=True))
                store.record(cycle, 'disc_format', 'dvd')
                confirm_single(store, cycle, 2)
                asyncio.run(assess_cycle(store, cycle, mode='production', publish_root=root / 'released'))
                self.assertEqual(store.source(cycle, 2)['state'], 'released')
                self.assertEqual(store.cycle(cycle)['state'], 'done')
                self.assertTrue(Path(store.source(cycle, 2)['released_path']).is_file())
                self.assertEqual(Path(store.source(cycle, 2)['released_path']).parents[3], root / 'released')
                self.assertIn('policy_source_2', json.loads(store.cycle(cycle)['evidence']))


if __name__ == '__main__':
    unittest.main()
