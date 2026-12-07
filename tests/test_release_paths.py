import json
import tempfile
import unittest
from pathlib import Path

from uarm.library_names import established
from uarm.store import Store
from uarm.workflow import destination, release, safe_name


class ReleaseNameTest(unittest.TestCase):
    def test_colon_becomes_dash_and_spaces_merge(self):
        self.assertEqual(safe_name('Star Trek: The Original Series'),
                         'Star Trek - The Original Series')
        self.assertEqual(safe_name('Star Trek :  Voyager'), 'Star Trek - Voyager')
        self.assertEqual(safe_name('AC / DC'), 'AC DC')
        self.assertEqual(safe_name(': Title:'), 'Title')
        for unsafe in (':', ' .. ', '/'):
            with self.assertRaises(ValueError):
                safe_name(unsafe)


class EstablishedSpellingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.db.close)
        self.count = 0

    def earlier(self, path):
        self.count += 1
        cycle = f'{self.count:032x}'
        self.store.db.execute("INSERT INTO cycles(id,drive,category,state) VALUES(?,?,?,?)",
                              (cycle, 'd', 'tv', 'done'))
        self.store.db.execute(
            "INSERT INTO sources(cycle_id,source_id,path,state,released_path) VALUES(?,?,?,?,?)",
            (cycle, 0, f'/x/{self.count}', 'released', path))
        self.store.db.commit()

    def spelled(self, category, **facts):
        return established(self.store, category, facts)

    def test_series_and_version_reuse_dated_legacy_release(self):
        base = '/srv/uarm/released/tv/2026-12-06/Star Trek  The Original Series/Season 01/'
        self.earlier(base + 'Star Trek  The Original Series - S01E01 - Enhanced.mkv')
        self.earlier(base + 'Star Trek  The Original Series - S01E02 - enhanced.mkv')
        facts = self.spelled('tv', series='star trek the original series', version='ENHANCED')
        self.assertEqual(facts, {'series': 'Star Trek - The Original Series', 'version': 'Enhanced'})

    def test_pinned_spelling_beats_history(self):
        self.earlier('/srv/uarm/released/tv/2026-11-29/Star Trek Voyager/Season 02/'
                     'Star Trek Voyager - S02E01.mkv')
        for entered in ('Star Trek Voyager', 'Star Trek: Voyager', 'Star Trek- Voyager'):
            self.assertEqual(self.spelled('tv', series=entered)['series'], 'Star Trek - Voyager')

    def test_other_categories_and_unrelated_names(self):
        self.earlier('/srv/uarm/released/movies/Die Odyssee/Die Odyssee - Final Cut.mkv')
        self.earlier('/srv/uarm/released/music/AC DC/Back in Black/01 - Track.flac')
        self.earlier('/srv/uarm/released/audiobooks/An Author/A Book/Disc 01/01 - Track.flac')
        self.earlier('/srv/uarm/released-simulated/movies/OTHER/OTHER.mkv')
        self.assertEqual(self.spelled('movie', title='die odyssee', version='final-cut'),
                         {'title': 'Die Odyssee', 'version': 'Final Cut'})
        self.assertEqual(self.spelled('music', artist='ac/dc', album='back in black'),
                         {'artist': 'AC DC', 'album': 'Back in Black'})
        self.assertEqual(self.spelled('audiobook', author='an author', book='a book'),
                         {'author': 'An Author', 'book': 'A Book'})
        self.assertEqual(self.spelled('movie', title='Other'), {'title': 'Other'})
        self.assertEqual(self.spelled('movie', title='Die Odyssee 2'), {'title': 'Die Odyssee 2'})

    def test_release_is_undated_and_keeps_entered_facts(self):
        self.earlier(str(self.root / 'released/movies/2026-12-05/Die Odyssee/Die Odyssee.mkv'))
        cycle = 'f' * 32
        detained = self.root / 'detention' / cycle / 'source-1'
        detained.mkdir(parents=True)
        original = detained / f'DETAINED_{cycle}_source1.mkv'
        original.write_bytes(b'fixture')
        self.store.db.execute(
            "INSERT INTO cycles(id,drive,category,state,evidence) VALUES(?,?,?,?,?)",
            (cycle, 'd', 'movie', 'review', json.dumps(
                {'simulated': False, 'execution_mode': 'production'})))
        self.store.db.execute(
            "INSERT INTO sources(cycle_id,source_id,path,state) VALUES(?,?,?,?)",
            (cycle, 1, str(original), 'complete'))
        self.store.db.execute(
            "INSERT INTO source_actions(cycle_id,source_id,intent) VALUES(?,?,'publish')", (cycle, 1))
        self.store.db.commit()
        facts = {'title': 'DIE ODYSSEE', 'source_id': 1}
        target = release(self.store, cycle, 1, self.root / 'released', 'movie', facts,
                         manual_correction=True, manual_override=True)
        self.assertEqual(target, self.root / 'released/movies/Die Odyssee/Die Odyssee.mkv')
        self.assertTrue(target.is_file())
        self.assertEqual(facts['title'], 'DIE ODYSSEE')


if __name__ == '__main__':
    unittest.main()
