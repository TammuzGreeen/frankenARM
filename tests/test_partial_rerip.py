import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from uarm import rerip
from uarm.extract import DriveFault
from uarm.real import run_real
from uarm.scan import Title
from uarm.store import Store

EPISODES = [Title(i, 2700 + i * 7, segments=(100 + i,)) for i in range(8)]


class Extractor:
    """Writes verifiable output; ``fail`` sources raise a drive fault."""
    enabled = True

    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    async def extract(self, disc_index, source, cycle, folder, **_):
        self.calls.append(source)
        if source in self.fail:
            raise DriveFault('Scsi error - INVALID FIELD IN CDB')
        folder = Path(folder)
        folder.mkdir(parents=True)
        path = folder / f'DETAINED_{cycle}_source{source}.mkv'
        path.write_bytes(b'episode-%d' % source)
        return path, {'process_exit': 0, 'verified': True, 'bytes': path.stat().st_size,
                      'duration': 2700, 'streams': [{'codec_type': 'video'}]}


async def recognize(_):
    return []


class PartialReripTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / 'uarm.db')
        self.addCleanup(self.store.close)

    def rip(self, extractor, inventory=EPISODES, **options):
        options.setdefault('disc_format', 'bluray')
        options.setdefault('disc_metadata', {'name': 'S1D6'})
        cycle, _ = asyncio.run(run_real(self.store, self.root, 'tv', inventory, extractor,
                                        recognize, drive='/dev/test', **options))
        return cycle

    def s1d6(self):
        """Sources 0-5 verified; 6 faults and 7 is never read."""
        first = self.rip(Extractor(fail={6}))
        states = {s['source_id']: s['state'] for s in self.store.sources(first)}
        self.assertEqual(states, {**{i: 'complete' for i in range(6)}, 6: 'failed', 7: 'failed'})
        self.assertEqual(self.store.cycle(first)['state'], 'review')
        return first

    def evidence(self, cycle):
        return json.loads(self.store.cycle(cycle)['evidence'])

    def test_s1d6_reinsert_rips_only_failed_sources(self):
        first = self.s1d6()
        again = Extractor()
        second = self.rip(again, manual_rerip=first)
        self.assertEqual(again.calls, [6, 7])
        sources = {s['source_id']: s for s in self.store.sources(second)}
        self.assertEqual({sid: row['state'] for sid, row in sources.items()},
                         {i: 'complete' for i in range(8)})
        for sid in range(6):
            evidence = json.loads(sources[sid]['evidence'])
            old = Path(self.store.source(first, sid)['path'])
            new = Path(sources[sid]['path'])
            self.assertEqual(new.parent, self.root / 'detention' / second / f'source-{sid}')
            self.assertEqual(new.stat().st_ino, old.stat().st_ino)  # linked, not copied
            self.assertEqual(evidence['reused_from']['cycle'], first)
            self.assertEqual(evidence['reused_from']['source_id'], sid)
            self.assertEqual(evidence['sha256'], json.loads(
                self.store.source(first, sid)['evidence'])['sha256'])
        for sid in (6, 7):
            self.assertNotIn('reused_from', json.loads(sources[sid]['evidence']))
        record = self.evidence(second)[rerip.KEY]
        self.assertEqual(record['status'], 'partial')
        self.assertEqual(sorted(record['reused']), [str(i) for i in range(6)])
        self.assertEqual(self.evidence(second)['manual_rerip'], first)
        superseded = self.evidence(first)['superseded_by']
        self.assertEqual(superseded[0]['cycle'], second)
        self.assertEqual(superseded[0]['reused'], list(range(6)))
        # The earlier cycle's records and files are untouched.
        self.assertEqual(self.store.cycle(first)['state'], 'review')
        self.assertTrue(all(Path(s['path']).is_file() for s in self.store.sources(first)
                            if s['state'] == 'complete'))

    def test_inventory_mismatch_reads_whole_disc(self):
        first = self.s1d6()
        changed = [*EPISODES[:7], Title(7, 2900, segments=(107,))]
        again = Extractor()
        second = self.rip(again, inventory=changed, manual_rerip=first)
        self.assertEqual(again.calls, list(range(8)))
        record = self.evidence(second)[rerip.KEY]
        self.assertEqual(record['status'], 'full')
        self.assertIn('inventory differs', record['reason'])
        self.assertNotIn('superseded_by', self.evidence(first))

    def test_segment_or_metadata_or_format_mismatch_reads_whole_disc(self):
        first = self.s1d6()
        for options, reason in (
                ({'inventory': [*EPISODES[:7], Title(7, EPISODES[7].duration, segments=(999,))]},
                 'inventory differs'),
                ({'disc_metadata': {'name': 'S1D5'}}, 'metadata differs'),
                ({'disc_format': 'dvd'}, 'format differs')):
            again = Extractor()
            second = self.rip(again, manual_rerip=first, **options)
            self.assertEqual(len(again.calls), 8)
            self.assertIn(reason, self.evidence(second)[rerip.KEY]['reason'])

    def test_missing_video_disc_metadata_reads_whole_disc(self):
        first = self.rip(Extractor(fail={6}), disc_metadata=None)
        again = Extractor()
        second = self.rip(again, manual_rerip=first, disc_metadata=None)
        self.assertEqual(len(again.calls), 8)
        self.assertIn('disc identity unknown', self.evidence(second)[rerip.KEY]['reason'])

    def test_superseded_output_cannot_be_published_from_earlier_cycle(self):
        from uarm.workflow import release
        first = self.s1d6()
        second = self.rip(Extractor(), manual_rerip=first)
        with self.assertRaisesRegex(ValueError, 'superseded by re-rip cycle ' + second):
            release(self.store, first, 0, self.root / 'library', 'tv',
                    {'series': 'S', 'season': 1, 'episode': 1, 'source_id': 0}, dry_run=True)

    def test_changed_output_is_read_again(self):
        first = self.s1d6()
        Path(self.store.source(first, 2)['path']).write_bytes(b'episode-X')  # same size
        again = Extractor()
        second = self.rip(again, manual_rerip=first)
        self.assertEqual(again.calls, [2, 6, 7])
        record = self.evidence(second)[rerip.KEY]
        self.assertIn('changed since its verification', record['read_again']['2'])
        self.assertNotIn('reused_from', json.loads(self.store.source(second, 2)['evidence']))
        self.assertEqual(self.store.source(second, 2)['state'], 'complete')

    def test_missing_output_is_read_again(self):
        first = self.s1d6()
        Path(self.store.source(first, 4)['path']).unlink()
        again = Extractor()
        self.rip(again, manual_rerip=first)
        self.assertEqual(again.calls, [4, 6, 7])

    def test_pending_manual_action_is_not_reused(self):
        first = self.s1d6()
        self.store.set_intent(first, 1, 'correct', {'title': 'x'})
        again = Extractor()
        self.rip(again, manual_rerip=first)
        self.assertEqual(again.calls, [1, 6, 7])

    def test_published_earlier_cycle_reads_whole_disc(self):
        first = self.s1d6()
        with self.store.db:
            self.store.db.execute("UPDATE sources SET state='released' WHERE cycle_id=? AND source_id=0",
                                  (first,))
        again = Extractor()
        second = self.rip(again, manual_rerip=first)
        self.assertEqual(len(again.calls), 8)
        self.assertIn('published', self.evidence(second)[rerip.KEY]['reason'])

    def test_fresh_disc_without_reinsert_has_no_rerip_record(self):
        cycle = self.rip(Extractor())
        self.assertNotIn(rerip.KEY, self.evidence(cycle))

    def test_photo_and_structure_reinsert_is_detected_without_operator(self):
        snapshots = self.root / 'snapshots'
        snapshots.mkdir()
        photo = snapshots / 'disc.jpg'
        photo.write_bytes(b'\xff\xd8' + b'0' * 600 + b'\xff\xd9')
        first = self.rip(Extractor(fail={6}), snapshot_reference=str(photo))
        again = Extractor()
        second = self.rip(again, snapshot_reference=str(photo))
        self.assertEqual(again.calls, [6, 7])
        self.assertEqual(self.evidence(second)[rerip.KEY]['of'], first)

    def test_fault_during_partial_rerip_retries_only_failed_new_reads(self):
        first = self.s1d6()
        again = Extractor(fail={6})

        async def recover(_cycle):
            again.fail.clear()
            return True
        second = self.rip(again, manual_rerip=first, recover_drive=recover)
        self.assertEqual(again.calls, [6, 6, 7])  # 7 unread after the fault
        self.assertEqual({s['state'] for s in self.store.sources(second)}, {'complete'})


class AudioReuseTests(unittest.TestCase):
    def test_audio_reuse_copies_so_tagging_cannot_alter_the_earlier_record(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        calls = []

        class CD:
            enabled = True

            async def extract(self, source, cycle, folder, **_):
                calls.append(source)
                if source == 3 and len(calls) <= 3:
                    raise DriveFault('Failed to open disc')
                folder = Path(folder)
                folder.mkdir(parents=True)
                path = folder / f'DETAINED_{cycle}_source{source}.flac'
                path.write_bytes(b'track-%d' % source)
                return path, {'process_exit': 0, 'verified': True, 'bytes': path.stat().st_size,
                              'duration': 100, 'streams': [{'codec_type': 'audio'}]}
        tracks = [Title(i, 100) for i in (1, 2, 3)]
        with Store(root / 'uarm.db') as store:
            first, _ = asyncio.run(run_real(store, root, 'music', tracks, CD(), recognize,
                                            drive='/dev/test', disc_format='cd'))
            second, _ = asyncio.run(run_real(store, root, 'music', tracks, CD(), recognize,
                                             drive='/dev/test', disc_format='cd', manual_rerip=first))
            self.assertEqual(calls, [1, 2, 3, 3])
            old, new = (Path(store.source(c, 1)['path']) for c in (first, second))
            self.assertNotEqual(old.stat().st_ino, new.stat().st_ino)
            self.assertEqual(old.read_bytes(), new.read_bytes())
            self.assertEqual(json.loads(store.source(second, 1)['evidence'])['reused_from']['cycle'], first)


class AudioAutoDetectTests(unittest.TestCase):
    def test_audio_reinsert_without_operator_naming_reads_whole_disc(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / 'snapshots').mkdir()
        photo = root / 'snapshots' / 'cd.jpg'
        photo.write_bytes(b'\xff\xd8' + b'0' * 600 + b'\xff\xd9')
        calls = []

        class CD:
            enabled = True

            async def extract(self, source, cycle, folder, **_):
                calls.append(source)
                folder = Path(folder)
                folder.mkdir(parents=True)
                path = folder / f'DETAINED_{cycle}_source{source}.flac'
                path.write_bytes(b'track')
                return path, {'process_exit': 0, 'verified': True, 'bytes': 5, 'duration': 100,
                              'streams': [{'codec_type': 'audio'}]}
        tracks = [Title(i, 100) for i in (1, 2)]
        with Store(root / 'uarm.db') as store:
            for _ in range(2):
                cycle, _ = asyncio.run(run_real(store, root, 'music', tracks, CD(), recognize,
                    drive='/dev/test', disc_format='cd', snapshot_reference=str(photo)))
            record = json.loads(store.cycle(cycle)['evidence'])[rerip.KEY]
        self.assertEqual(calls, [1, 2, 1, 2])
        self.assertIn('operator must name', record['reason'])


class ArmTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / 'uarm.db')
        self.addCleanup(self.store.close)
        self.cycle = self.store.create('/dev/test', 'tv', {'simulated': False})
        self.store.reserve(self.cycle, 1, self.root / 'a')
        self.store.reserve(self.cycle, 2, self.root / 'b')
        self.store.source_state(self.cycle, 1, 'complete')
        self.store.source_state(self.cycle, 2, 'failed')
        self.store.state(self.cycle, 'review')

    def test_arm_is_consumed_once(self):
        request = rerip.arm(self.root, self.store, self.cycle, actor='op')
        self.assertEqual(rerip.armed(self.root)['id'], request['id'])
        self.assertEqual(rerip.take(self.root, 'insertion-1'), self.cycle)
        self.assertIsNone(rerip.armed(self.root))
        self.assertIsNone(rerip.take(self.root, 'insertion-2'))
        done = json.loads((self.root / rerip.FOLDER / (request['id'] + '.json')).read_text())
        self.assertEqual((done['state'], done['insertion']), ('consumed', 'insertion-1'))

    def test_expired_arm_is_discarded_not_applied(self):
        rerip.arm(self.root, self.store, self.cycle)
        self.assertIsNone(rerip.take(self.root, 'late', now=time.time() + rerip.EXPIRES + 1))
        self.assertFalse((self.root / rerip.FOLDER / rerip.ARMED).exists())

    def test_summary_names_disc_titles_and_expiry(self):
        self.store.record(self.cycle, 'drive_disc_metadata', {'2': 'Star Trek Season 1: Disc 6'})
        self.assertIsNone(rerip.summary(self.root, self.store))
        request = rerip.arm(self.root, self.store, self.cycle)
        shown = rerip.summary(self.root, self.store)
        self.assertEqual((shown['label'], shown['titles'], shown['cycle']),
                         ('Star Trek Season 1: Disc 6', [2], self.cycle))
        self.assertEqual(shown['expires_at'], request['at'] + rerip.EXPIRES)
        self.assertIsNone(rerip.summary(self.root, self.store, now=request['at'] + rerip.EXPIRES))

    def test_disarm(self):
        rerip.arm(self.root, self.store, self.cycle)
        rerip.disarm(self.root)
        self.assertIsNone(rerip.take(self.root, 'x'))

    def test_arm_requires_reviewable_physical_cycle_with_failed_source(self):
        with self.assertRaises(ValueError):
            rerip.arm(self.root, self.store, 'f' * 32)
        self.store.source_state(self.cycle, 2, 'complete')
        with self.assertRaises(ValueError):
            rerip.arm(self.root, self.store, self.cycle)
        simulated = self.store.create('/dev/test', 'tv', {'simulated': True})
        self.store.state(simulated, 'review')
        with self.assertRaises(ValueError):
            rerip.arm(self.root, self.store, simulated)


if __name__ == '__main__':
    unittest.main()
