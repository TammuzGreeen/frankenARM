import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from uarm.scan import Title, parse_info
from uarm.selection import select
from uarm.store import Store
from uarm.workflow import SimulatedExtractor, destination, release, run_simulated

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class ScanTests(unittest.TestCase):
    def test_real_robot_fields_and_quoted_segments(self):
        disc, titles, messages = parse_info('CINFO:2,0,"Disc, Label"\nTINFO:4,9,0,"05:27:46"\n'
            'TINFO:4,8,0,"20"\nTINFO:4,26,0,"1,2,3"\nSINFO:4,7,4,0,"eng"\nMSG:ok')
        self.assertEqual(disc[2], 'Disc, Label')
        self.assertEqual((titles[0].source_id, titles[0].duration, titles[0].segments), (4, 19666, (1, 2, 3)))
        self.assertEqual(titles[0].streams[7][4], 'eng')
        self.assertEqual(messages, ['MSG:ok'])

    def test_bad_scan_does_not_invent_attributes(self):
        self.assertEqual(parse_info('TINFO:not-a-title,9,0,"x"')[1], [])


class SelectionTests(unittest.TestCase):
    def test_one_movie(self):
        self.assertEqual(select([Title(3, 7300), Title(8, 180)], 'unknown').selected, (3,))

    def test_borgia_style_play_all_is_not_movie(self):
        # Historical long form 5:27:46, synthetic segment relations and durations.
        episodes = [Title(i, 4916 if i != 6 else 4918, chapters=5, segments=(n,))
                    for n, i in enumerate((0, 3, 4, 6), 1)]
        combined = Title(9, 19666, chapters=20, segments=(1, 2, 3, 4))
        plan = select(episodes + [combined], 'unknown')
        self.assertEqual(plan.selected, (0, 3, 4, 6))  # exact disjoint segment/chapter relationship
        self.assertIn(9, plan.skipped)

    def test_six_borgia_episodes_over_75_minutes_override_wrong_movie_label(self):
        episodes = [Title(i, 4900 + i, chapters=5, segments=(i + 1,)) for i in range(6)]
        combined = Title(9, sum(t.duration for t in episodes), chapters=30,
                         segments=tuple(range(1, 7)))
        plan = select(episodes + [combined], 'movie')
        self.assertEqual(plan.selected, tuple(range(6)))
        self.assertEqual(plan.skipped, (9,))
        self.assertIn('Play All', plan.evidence[-1]['reason'])

    def test_uncorroborated_long_compilation_is_not_selected_as_movie(self):
        episodes = [Title(i, 4900 + i, segments=(i + 1,)) for i in range(6)]
        combined = Title(9, sum(t.duration for t in episodes), segments=tuple(range(1, 7)))
        plan = select(episodes + [combined], 'movie')
        self.assertEqual(plan.selected, ())
        self.assertEqual(plan.deferred, tuple(range(6)) + (9,))
        self.assertIn('possible compilation', plan.evidence[-1]['reason'])

    def test_genuine_single_movie_with_extra(self):
        plan = select([Title(2, 7300), Title(3, 180)], 'movie')
        self.assertEqual(plan.selected, (2,))
        self.assertEqual(plan.deferred, (3,))

    def test_four_episodes_with_play_all(self):
        episodes = [Title(i, 3000, chapters=5, segments=(n,)) for n, i in enumerate((0, 3, 4, 6), 1)]
        plan = select(episodes + [Title(9, 12000, chapters=20, segments=(1, 2, 3, 4))])
        self.assertEqual(plan.selected, (0, 3, 4, 6))
        self.assertEqual(plan.skipped, (9,))

    def test_equal_segment_ids_are_not_verified_duplicates(self):
        plan = select([Title(0, 7200, segments=(1, 2)), Title(1, 7200, segments=(1, 2))])
        self.assertEqual(plan.skipped, ())
        self.assertEqual(plan.deferred, (0, 1))

    def test_two_cuts_ambiguous(self):
        self.assertEqual(select([Title(0, 7200), Title(1, 7100)], 'movie').selected, ())

    def test_six_short_episodes(self):
        self.assertEqual(select([Title(i, 1000, segments=(i,)) for i in range(6)]).selected, tuple(range(6)))

    def test_four_similar_titles_with_wrong_movie_hint_are_still_candidates(self):
        titles = [Title(i, 2627 + i * 3, chapters=8) for i in range(4)]
        self.assertEqual(select(titles, 'movie').selected, (0, 1, 2, 3))


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'uarm.db')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_duplicate_drive_reservation(self):
        self.store.create('simulated-drive')
        with self.assertRaises(Exception):
            self.store.create('simulated-drive')

    def test_recovery_marks_inflight_as_interrupted_not_complete(self):
        cycle = self.store.create('simulated-drive')
        path = self.root / 'DETAINED_partial.mkv'
        path.write_bytes(b'partial')
        self.store.reserve(cycle, 0, path)
        self.store.source_state(cycle, 0, 'writing')
        self.store.close()
        self.store = Store(self.root / 'uarm.db')
        self.store.reconcile()
        self.assertEqual(self.store.source(cycle, 0)['state'], 'interrupted')
        self.assertTrue(path.exists())

    def test_drive_scoped_recovery_does_not_interrupt_other_jobs(self):
        one = self.store.create('/dev/sr0', 'movie')
        two = self.store.create('simulated-drive', 'movie')
        self.store.state(one, 'extracting')
        self.store.state(two, 'extracting')
        self.store.reserve(one, 1, self.root / 'one')
        self.store.reserve(two, 2, self.root / 'two')
        self.store.reconcile('/dev/sr0')
        self.assertEqual(self.store.cycle(one)['state'], 'interrupted')
        self.assertEqual(self.store.source(one, 1)['state'], 'interrupted')
        self.assertEqual(self.store.cycle(two)['state'], 'extracting')
        self.assertEqual(self.store.source(two, 2)['state'], 'queued')

    def test_parallel_recognition_first_and_extraction_first(self):
        for index, (vision_delay, rip_delay) in enumerate(((0, .05), (.05, 0))):
            async def identify(cycle):
                await asyncio.sleep(vision_delay)
                return {2: {'title': f'Example Movie {index}', 'source_id': 2}}
            cycle, plan, released = asyncio.run(run_simulated(self.store, self.root,
                [Title(2, 7200)], 'movie', identify, SimulatedExtractor(rip_delay)))
            self.assertEqual(plan.selected, (2,))
            self.assertEqual(len(released), 1)
            self.assertEqual(self.store.source(cycle, 2)['state'], 'released')

    def test_collision_keeps_detained(self):
        async def identify(_):
            return {0: {'title': 'Example Movie', 'source_id': 0}}
        a = asyncio.run(run_simulated(self.store, self.root, [Title(0, 7200)], 'movie', identify))
        b = asyncio.run(run_simulated(self.store, self.root, [Title(0, 7200)], 'movie', identify))
        self.assertEqual(len(a[2]), 1)
        self.assertEqual(len(b[2]), 0)
        self.assertEqual(self.store.source(b[0], 0)['state'], 'complete')

    def test_failure_preserves_partial(self):
        async def identify(_):
            return {0: {'title': 'Example Movie', 'source_id': 0}}
        cycle, _, released = asyncio.run(run_simulated(self.store, self.root,
            [Title(0, 7200)], 'movie', identify, SimulatedExtractor(fail=(0,))))
        self.assertFalse(released)
        row = self.store.source(cycle, 0)
        self.assertEqual(row['state'], 'failed')
        self.assertTrue(Path(row['path']).exists())

    def test_manual_release_requires_completion(self):
        cycle = self.store.create('simulated-drive')
        self.store.reserve(cycle, 1, self.root / 'DETAINED_incomplete.mkv')
        with self.assertRaises(ValueError):
            release(self.store, cycle, 1, self.root / 'released', 'movie', {'title': 'One'})

    def test_all_four_naming_requirements(self):
        self.assertEqual(destination('tv', {'series': 'Voyager', 'season': 2, 'episode': 3, 'source_id': 7}, 7).suffix, '.mkv')
        self.assertEqual(destination('music', {'artist': 'Artist', 'album': 'Album', 'track': 1, 'source_id': 1}, 1).suffix, '.flac')
        self.assertEqual(destination('audiobook', {'author': 'Author', 'book': 'Book', 'part': 1, 'track': 1, 'source_id': 1}, 1).suffix, '.flac')
        self.assertEqual(destination('audiobook', {'performer': 'Someone', 'book': 'Book', 'track': 1, 'source_id': 1}, 1),
                         Path('audiobooks/Book/01 - Track.flac'))

    def test_four_categories_simulated_end_to_end(self):
        samples = (
            ('movie', [Title(0, 7200)], {0: {'title': 'Film', 'source_id': 0}}),
            ('tv', [Title(i, 2500, segments=(i+1,)) for i in range(4)],
             {i: {'series': 'Series', 'season': 1, 'episode': i+1, 'source_id': i} for i in range(4)}),
            ('music', [Title(i, 180) for i in range(1, 3)],
             {i: {'artist': 'Artist', 'album': 'Album', 'track': i, 'source_id': i} for i in range(1, 3)}),
            ('audiobook', [Title(i, 180) for i in range(1, 3)],
             {i: {'author': 'Author', 'book': 'Book', 'part': 1, 'track': i, 'source_id': i} for i in range(1, 3)}),
        )
        for category, titles, facts in samples:
            async def identify(_cycle):
                return facts
            cycle, _, released = asyncio.run(run_simulated(self.store, self.root, titles, category, identify))
            self.assertEqual(len(released), len(titles), category)
            self.assertEqual(self.store.cycle(cycle)['state'], 'done')
            self.assertEqual(json.loads(self.store.cycle(cycle)['evidence'])['source_plan']['selected'],
                             [t.source_id for t in titles])

    def test_published_tree_is_not_group_or_world_writable_under_permissive_umask(self):
        import os
        import stat
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        titles = [Title(0, 7200)]

        async def identify(_cycle):
            return {0: {'title': 'Perm Film', 'source_id': 0}}
        _cycle, _plan, released = asyncio.run(run_simulated(
            self.store, self.root, titles, 'movie', identify,
            SimulatedExtractor()))
        path = Path(released[0])
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o022, 0)
        root = (self.root / 'released-simulated').resolve()
        for directory in [path.parent, *path.parent.parents]:
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode) & 0o022, 0, directory)
            if directory == root:
                break

    def test_real_release_refuses_unverified_simulation(self):
        cycle = self.store.create('simulated-drive')
        path = self.root / 'DETAINED_test.mkv'
        path.write_bytes(b'simulated')
        self.store.reserve(cycle, 0, path)
        self.store.source_state(cycle, 0, 'complete', {'simulated': True})
        with self.assertRaises(ValueError):
            release(self.store, cycle, 0, self.root / 'released', 'movie',
                    {'title': 'Film', 'source_id': 0})

    def test_ambiguous_cycle_remains_review_with_inventory(self):
        async def identify(_cycle):
            return {}
        cycle, plan, released = asyncio.run(run_simulated(self.store, self.root,
            [Title(0, 7200), Title(1, 7100)], 'movie', identify))
        self.assertFalse(released)
        self.assertEqual(plan.deferred, (0, 1))
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')
        self.assertEqual(json.loads(self.store.cycle(cycle)['evidence'])['source_plan']['deferred'], [0, 1])


if __name__ == '__main__':
    unittest.main()
