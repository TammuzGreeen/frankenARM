import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ambiguous_fixtures import BC041A58, RC7_BLURAY
from test_real import FakeRealExtractor

from uarm.hardware import QualificationError
from uarm.production_policy import assess
from uarm.real import run_real
from uarm.scan import Title, parse_info
from uarm.store import Store

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)


def titles(excerpt):
    return parse_info(excerpt)[1]


class TechnicalFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'uarm.db')
        scan = self.root / 'scans' / 'fixture'
        scan.mkdir(parents=True)
        (scan / 'scan.txt').write_text(RC7_BLURAY)
        self.scan = scan
        self.photo = self.root / 'snapshots' / 'disc-fixture.jpg'
        self.photo.parent.mkdir()
        self.photo.write_bytes(b'\xff\xd8' + b'x' * 500 + b'\xff\xd9')
        self.estimates = []

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_disc(self, inventory, *, space=None):
        async def agreeing(_):
            # Even agreeing engines must not release an unresolved selection.
            return [{'model': name, 'fields': {'category': 'movie', 'title': 'Fixture'}}
                    for name in ('one', 'two')]
        cycle, plan = asyncio.run(run_real(self.store, self.root, 'movie', inventory,
            FakeRealExtractor(), agreeing, drive='/dev/sr0', auto_association=True,
            scan_reference=str(self.scan), snapshot_reference=str(self.photo),
            fallback_space=space or self.estimates.append))
        return cycle, plan, json.loads(self.store.cycle(cycle)['evidence'])['source_plan']

    def assert_detained(self, cycle, expected):
        outcomes = asyncio.run(assess(self.store, cycle, publish_root=self.root / 'released'))
        self.assertEqual([o['source_id'] for o in outcomes], expected)
        self.assertEqual({o['classification'] for o in outcomes}, {'REMAIN_DETAINED'})
        for row in self.store.sources(cycle):
            self.assertEqual(row['state'], 'complete')
            self.assertTrue(Path(row['path']).is_file())
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')
        self.assertFalse((self.root / 'released').exists())
        return outcomes

    def test_bc041a58_extracts_all_four_titles_into_detention(self):
        cycle, plan, recorded = self.run_disc(titles(BC041A58))
        self.assertEqual(plan.selected, (0, 1, 2, 3))
        # Current selection already resolves this structure; no fallback needed.
        self.assertNotIn('technical_fallback', recorded)
        self.assert_detained(cycle, [0, 1, 2, 3])

    def test_three_of_the_bc041a58_titles_use_the_fallback(self):
        cycle, _, recorded = self.run_disc(titles(BC041A58)[:3])
        self.assertEqual(recorded['technical_fallback'], [0, 1, 2])
        self.assert_detained(cycle, [0, 1, 2])

    def test_rc7_bluray_detains_both_long_titles_and_leaves_short_ones(self):
        inventory = titles(RC7_BLURAY)
        self.assertEqual(len(inventory), 18)
        cycle, plan, recorded = self.run_disc(inventory)
        self.assertEqual(plan.selected, (3, 16))
        self.assertEqual(recorded['technical_fallback'], [3, 16])
        self.assertEqual(recorded['deferred'], [s for s in range(18) if s not in (3, 16)])
        self.assertEqual(self.estimates, [29743669248 + 2470096896])
        self.assertIn('technical fallback', recorded['reason'])
        for outcome in self.assert_detained(cycle, [3, 16]):
            self.assertIn('technical fallback extraction: source selection unresolved',
                          outcome['blockers'])

    def test_single_fallback_title_is_blocked_from_publication(self):
        cycle, _, recorded = self.run_disc([Title(1, 3000), Title(2, 20)])
        self.assertEqual(recorded['technical_fallback'], [1])
        self.assert_detained(cycle, [1])

    def test_borgia_play_all_stays_excluded_with_the_fallback_enabled(self):
        episodes = [Title(i, 4900 + i, chapters=5, segments=(i + 1,)) for i in range(6)]
        play_all = Title(9, sum(t.duration for t in episodes), chapters=30,
                         segments=tuple(range(1, 7)))
        _, plan, recorded = self.run_disc(episodes + [play_all])
        self.assertEqual((plan.selected, plan.skipped), (tuple(range(6)), (9,)))
        self.assertNotIn('technical_fallback', recorded)
        self.assertEqual(self.estimates, [])

    def assert_nothing_extracted(self, cycle, plan, recorded, why):
        self.assertEqual(plan.selected, ())
        self.assertEqual(self.store.sources(cycle), [])
        self.assertNotIn('technical_fallback', recorded)
        self.assertIn('technical fallback extracted none', recorded['reason'])
        self.assertIn(why, recorded['reason'])
        self.assertEqual(self.store.cycle(cycle)['state'], 'review')

    def test_title_cap_overflow_extracts_nothing_and_says_so(self):
        # Overlapping segments leave thirteen programme titles unresolved.
        inventory = [Title(i, 2600, segments=(1,)) for i in range(13)]
        self.assert_nothing_extracted(*self.run_disc(inventory), 'limit of 12')
        self.assertEqual(self.estimates, [])

    def test_twelve_titles_are_within_the_cap(self):
        cycle, plan, _ = self.run_disc([Title(i, 2600, segments=(1,)) for i in range(12)])
        self.assertEqual(plan.selected, tuple(range(12)))
        self.assert_detained(cycle, list(range(12)))

    def test_space_shortage_extracts_nothing_and_says_so(self):
        def full(_):
            raise QualificationError('insufficient detention space')
        self.assert_nothing_extracted(*self.run_disc(titles(RC7_BLURAY), space=full),
                                      'insufficient detention space')

    def test_no_long_deferred_title_stays_unextracted(self):
        cycle, plan, recorded = self.run_disc([Title(0, 12), Title(1, 599)])
        self.assertEqual(plan.selected, ())
        self.assertEqual(self.estimates, [])
        self.assertNotIn('technical fallback', recorded['reason'])

    def test_fallback_is_off_without_the_production_space_check(self):
        async def nothing(_):
            return []
        cycle, plan = asyncio.run(run_real(self.store, self.root, 'movie', titles(RC7_BLURAY),
            FakeRealExtractor(), nothing, drive='/dev/sr0'))
        self.assertEqual(plan.selected, ())
        self.assertEqual(self.store.sources(cycle), [])


if __name__ == '__main__':
    unittest.main()
