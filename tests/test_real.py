import asyncio
import json
import tempfile
import unittest
from presentation_fixtures import confirm_single
from pathlib import Path

from uarm.real import run_real
from uarm.scan import Title
from uarm.store import Store
from uarm.tray import TrayTransitionError
from uarm.workflow import release


STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


class FakeRealExtractor:
    enabled = True

    async def extract(self, disc_index, source, cycle, folder, *, on_progress, expected_duration):
        folder.mkdir(parents=True, exist_ok=False)
        out = folder / f'DETAINED_{cycle}_source{source}.mkv'
        out.write_bytes(b'test fixture, not real media')
        on_progress({'percent': 50})
        await asyncio.sleep(.01)
        return out, {'verified': True, 'process_exit': 0, 'duration': expected_duration,
                     'bytes': out.stat().st_size, 'streams': [{'codec_type': 'video'}]}


class RealCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'uarm.db')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_disabled_adapter_creates_no_job(self):
        extractor = FakeRealExtractor()
        extractor.enabled = False
        with self.assertRaises(PermissionError):
            asyncio.run(run_real(self.store, self.root, 'movie', [Title(2, 7200)],
                                extractor, lambda _: None, drive='/dev/sr0'))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM cycles').fetchone()[0], 0)

    def test_cycle_shows_scan_format_and_pending_recognition_until_category_resolves(self):
        seen = {}
        async def category():
            evidence = json.loads(self.store.db.execute('SELECT evidence FROM cycles').fetchone()[0])
            seen.update(evidence)
            return 'tv'
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie', [Title(2, 7200)],
                                        FakeRealExtractor(), lambda _: None, drive='/dev/sr0',
                                        category_future=category, disc_format='dvd'))
        self.assertEqual((seen['disc_format'], seen['category_pending']), ('dvd', True))
        final = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertIs(final['category_pending'], False)
        self.assertEqual(self.store.cycle(cycle)['category'], 'tv')

    def test_verified_real_stays_detained_for_manual_review(self):
        async def recognize(_):
            await asyncio.sleep(.002)
            return {'fields': {'title': 'Fixture'}, 'attribution': {'title': ['test']}}
        cycle, plan = asyncio.run(run_real(self.store, self.root, 'movie',
                                           [Title(2, 7200)], FakeRealExtractor(), recognize,
                                           drive='/dev/sr0'))
        self.assertEqual(plan.selected, (2,))
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')
        source = self.store.source(cycle, 2)
        self.assertEqual(source['state'], 'complete')
        self.assertTrue(Path(source['path']).exists())
        self.assertIn('progress_source_2', json.loads(self.store.cycle(cycle)['evidence']))

    def test_automatic_cycle_extracts_four_ambiguous_main_titles_despite_movie_hint(self):
        titles = [Title(i, duration, chapters=8, streams={0: {1: 'Video'}})
                  for i, duration in enumerate((2627, 2636, 2629, 2633))]
        async def uncertain(_):
            return [{'fields': {'category': 'tv', 'series': 'Voyager'}},
                    {'error': 'invalid episodes'}]
        cycle, plan = asyncio.run(run_real(self.store, self.root, 'movie', titles,
            FakeRealExtractor(), uncertain, drive='/dev/sr0', auto_association=True, snapshot_reference=None))
        self.assertEqual(plan.selected, (0, 1, 2, 3))
        evidence = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertEqual(evidence['source_plan']['technical_selection_kind'], 'unknown')
        self.assertEqual([s['state'] for s in self.store.sources(cycle)], ['complete'] * 4)
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')
        self.assertFalse((self.root / 'released').exists())

    def test_borgia_scan_extracts_six_sources_into_detention_despite_movie_hint(self):
        episodes = [Title(i, 4900 + i, chapters=5, segments=(i + 1,)) for i in range(6)]
        play_all = Title(9, sum(t.duration for t in episodes), chapters=30,
                         segments=tuple(range(1, 7)))
        async def mistaken(_):
            return [{'model': 'one', 'fields': {'category': 'movie', 'title': 'Borgia'}},
                    {'model': 'two', 'fields': {'category': 'movie', 'title': 'Borgia'}}]
        cycle, plan = asyncio.run(run_real(self.store, self.root, 'movie', episodes + [play_all],
            FakeRealExtractor(), mistaken, drive='/dev/sr0', auto_association=True, snapshot_reference=None))
        self.assertEqual(plan.selected, tuple(range(6)))
        self.assertEqual(plan.skipped, (9,))
        evidence = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertEqual(evidence['source_plan']['title_decisions'][-1]['status'], 'excluded')
        self.assertEqual(len(self.store.sources(cycle)), 6)
        self.assertTrue(all(s['state'] == 'complete' for s in self.store.sources(cycle)))
        self.assertNotIn('manual_release_0', evidence)
        self.assertFalse((self.root / 'released').exists())

    def test_tray_hook_runs_after_extraction_before_slow_recognition(self):
        events = []
        async def recognize(_):
            await asyncio.sleep(.04)
            events.append('vision_done')
            return []
        async def eject(cycle):
            self.assertEqual(self.store.source(cycle, 2)['state'], 'complete')
            events.append('optical_reads_finished')
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie',
            [Title(2, 7200)], FakeRealExtractor(), recognize, drive='/dev/sr0',
            on_disc_reads_finished=eject))
        self.assertEqual(events, ['optical_reads_finished', 'vision_done'])

    def test_production_external_detention_and_category_refinement_overlap_optical_read(self):
        detention = self.root / 'external-detained'
        detention.mkdir()
        events = []
        class Extractor(FakeRealExtractor):
            async def extract(self, *args, **kwargs):
                events.append('extract_started')
                return await super().extract(*args, **kwargs)
        async def vision(_):
            await asyncio.sleep(.03)
            events.append('vision_finished')
            return [{'fields': {'category': 'tv'}}]
        async def category():
            await asyncio.sleep(.04)
            return 'tv'
        async def eject(_):
            events.append('disc_reads_finished')
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie',
            [Title(2, 7200)], Extractor(), vision, drive='/dev/sr0',
            detention_root=detention, category_future=category,
            on_disc_reads_finished=eject))
        source = self.store.source(cycle, 2)
        self.assertEqual(Path(source['path']).parent, detention / cycle / 'source-2')
        self.assertEqual(self.store.cycle(cycle)['category'], 'tv')
        self.assertEqual(events, ['extract_started', 'disc_reads_finished', 'vision_finished'])
        self.assertEqual(json.loads(self.store.cycle(cycle)['evidence'])['detention_root'],
                         str(detention))

    def test_vision_timeout_keeps_tv_established_by_disc_label(self):
        async def vision(_):
            return [{'engine': 'primary', 'error': 'TimeoutError: timed out'}]
        async def category():
            return None  # identified_category: no usable claim
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'tv',
            [Title(2, 7200)], FakeRealExtractor(), vision, drive='/dev/sr0',
            category_future=category))
        self.assertEqual(self.store.cycle(cycle)['category'], 'tv')
        evidence = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertIn('category_refinement_skipped', evidence)

    def test_late_movie_guess_never_downgrades_label_refined_tv(self):
        cycle = self.store.create('/dev/sr0', 'tv', {'category_refinement': {'to': 'tv'}})
        self.store.state(cycle, 'extracting')
        self.store.technical_category(cycle, 'movie')
        self.assertEqual(self.store.cycle(cycle)['category'], 'tv')
        self.assertIn('category_downgrade_refused',
                      json.loads(self.store.cycle(cycle)['evidence']))

    def test_operator_can_set_video_category_on_reviewed_cycle(self):
        from uarm.findings import correct
        cycle = self.store.create('/dev/sr0', 'movie', {})
        self.store.state(cycle, 'review')
        correct(self.store, cycle, 'tv', {}, actor='t')
        self.assertEqual(self.store.cycle(cycle)['category'], 'tv')
        music = self.store.create('/dev/sr0', 'music', {})
        self.store.state(music, 'review')
        with self.assertRaises(ValueError):
            self.store.set_video_category(music, 'tv')

    def test_category_correction_on_non_review_cycle_records_without_error(self):
        from uarm.findings import correct
        for state in ('done', 'failed'):
            cycle = self.store.create('/dev/sr0', 'movie', {})
            self.store.state(cycle, state)
            correct(self.store, cycle, 'tv', {}, actor='t')
            row = self.store.cycle(cycle)
            self.assertEqual(row['category'], 'movie')
            self.assertEqual(json.loads(row['evidence'])['operator_findings']['category'], 'tv')

    def test_external_detention_symlink_is_rejected_before_cycle_creation(self):
        alias = self.root / 'redirect'
        alias.symlink_to(self.root, target_is_directory=True)
        async def vision(_):
            return []
        with self.assertRaisesRegex(ValueError, 'unsafe'):
            asyncio.run(run_real(self.store, self.root, 'movie',
                [Title(2, 7200)], FakeRealExtractor(), vision,
                drive='/dev/sr0', detention_root=alias))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM cycles').fetchone()[0], 0)

    def test_verified_external_detention_exclusively_publishes_to_external_library(self):
        detention, library = self.root / 'external-detained', self.root / 'external-released'
        detention.mkdir()
        library.mkdir()
        scan = self.root / 'scans' / 'fixture'
        scan.mkdir(parents=True)
        (scan / 'scan.txt').write_text('synthetic scan fixture')
        async def vision(_):
            return []
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie',
            [Title(2, 7200)], FakeRealExtractor(), vision, drive='/dev/sr0',
            detention_root=detention, scan_reference=str(scan)))
        original = Path(self.store.source(cycle, 2)['path'])
        facts = {'title': 'Fixture Film', 'source_id': 2}
        confirm_single(self.store, cycle, 2, identity={'title':'Fixture Film'})
        target = release(self.store, cycle, 2, library, 'movie', facts)
        self.assertEqual(target, library / 'movies' / 'Fixture Film' / 'Fixture Film.mkv')
        self.assertTrue(target.is_file())
        self.assertFalse(original.exists())
        self.assertEqual(self.store.source(cycle, 2)['state'], 'released')
        another, _ = asyncio.run(run_real(self.store, self.root, 'movie',
            [Title(2, 7200)], FakeRealExtractor(), vision, drive='/dev/sr0',
            detention_root=detention, scan_reference=str(scan)))
        confirm_single(self.store, another, 2, identity={'title':'Fixture Film'})
        with self.assertRaises(FileExistsError):
            release(self.store, another, 2, library, 'movie', facts)
        self.assertTrue(Path(self.store.source(another, 2)['path']).is_file())

    def test_tray_hook_failure_does_not_mark_an_unsafe_eject(self):
        async def fail(_):
            raise OSError('device busy')
        async def recognize(_):
            return []
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie',
            [Title(2, 7200)], FakeRealExtractor(), recognize, drive='/dev/sr0',
            on_disc_reads_finished=fail))
        evidence = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertNotIn('tray_open', evidence)
        self.assertIn('tray_open_error', evidence)

    def test_accepted_ioctl_without_tray_transition_records_error(self):
        async def stayed_closed(_):
            raise TrayTransitionError('open', 4, 4)
        async def recognize(_):
            return []
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie',
            [Title(2, 7200)], FakeRealExtractor(), recognize, drive='/dev/sr0',
            on_disc_reads_finished=stayed_closed))
        evidence = json.loads(self.store.cycle(cycle)['evidence'])
        self.assertNotIn('tray_open', evidence)
        self.assertIn('last=4', evidence['tray_open_error'])

    def test_failure_preserves_partial(self):
        class Broken(FakeRealExtractor):
            async def extract(self, disc_index, source, cycle, folder, **kwargs):
                folder.mkdir(parents=True, exist_ok=False)
                (folder / f'DETAINED_{cycle}_source{source}.mkv').write_bytes(b'partial')
                raise RuntimeError('reader failed')
        async def recognize(_):
            return {}
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'movie',
                                        [Title(2, 7200)], Broken(), recognize, drive='/dev/sr0'))
        row = self.store.source(cycle, 2)
        self.assertEqual(row['state'], 'failed')
        self.assertTrue(Path(row['path']).exists())
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')

    def test_cancel_marks_interrupted_and_keeps_partial(self):
        class Paused(FakeRealExtractor):
            def __init__(self, ready):
                self.ready = ready
            async def extract(self, disc_index, source, cycle, folder, **kwargs):
                folder.mkdir(parents=True, exist_ok=False)
                (folder / f'DETAINED_{cycle}_source{source}.mkv').write_bytes(b'partial')
                self.ready.set()
                await asyncio.sleep(60)
        async def recognize(_):
            await asyncio.sleep(60)
        async def check():
            ready = asyncio.Event()
            task = asyncio.create_task(run_real(self.store, self.root, 'movie',
                [Title(2, 7200)], Paused(ready), recognize, drive='/dev/sr0'))
            await ready.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        asyncio.run(check())
        row = self.store.db.execute('SELECT id,state FROM cycles').fetchone()
        self.assertEqual(row['state'], 'interrupted')
        source = self.store.source(row['id'], 2)
        self.assertEqual(source['state'], 'interrupted')
        self.assertTrue(Path(source['path']).exists())
