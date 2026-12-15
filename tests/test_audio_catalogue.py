"""An authoritative audio catalogue match outranks vision; synthetic audio only."""
import asyncio
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm.audio_metadata import musicbrainz_disc_id, reconcile
from uarm.config import ConfigurationError, load
from uarm.extract import parse_cd_discid
from uarm.hardware import rip_once
from uarm.manual import process_requests
from uarm.ollama_bridge import Bridge
from uarm.recognition import may_still_be_running
from uarm.store import Store
from uarm.web import App

STATE = Path(__file__).resolve().parents[1] / 'state'
STATE.mkdir(exist_ok=True)
TOC = parse_cd_discid('abcd1234 2 150 15150 302')
DISC = musicbrainz_disc_id(TOC)
JPEG = b'\xff\xd8' + b'fixture-only' * 70 + b'\xff\xd9'
TOOLS = all(shutil.which(name) for name in ('ffmpeg', 'ffprobe', 'flac', 'metaflac'))


def release(title='The Work', names=('Composer', 'Ensemble'), lengths=(200000, 100000), **extra):
    credit = [{'name': names[0], 'joinphrase': '; '}, {'artist': {'name': names[1]}, 'joinphrase': ''}]
    return {'id': title, 'title': title, 'date': '1984-01-01', 'artist-credit': credit,
            'media': [{'format': 'CD', 'position': 1, 'discs': [{'id': DISC, 'offsets': TOC['offsets_frames']}],
                       'tracks': [{'number': str(i), 'length': length, 'recording': {'title': f'Movement {i}'}}
                                  for i, length in enumerate(lengths, 1)]}], **extra}


def judge(*releases, observations=()):
    return reconcile(TOC, list(observations), {'releases': list(releases)}, DISC)


class AuthorityTests(unittest.TestCase):
    def test_unique_corroborated_match_beats_any_vision_reading(self):
        report = judge(release(), observations=[
            {'fields': {'category': 'movie', 'artist': 'Invented', 'album': 'Guess'}}] * 2)
        self.assertTrue(report['authoritative'])
        self.assertEqual(report['conflicts'], {})
        facts = report['facts']
        self.assertEqual((facts['category'], facts['album'], facts['artist'], facts['year'], facts['disc']),
                         ('music', 'The Work', 'Composer; Ensemble', 1984, 1))
        self.assertEqual(facts['track_titles'], {'1': 'Movement 1', '2': 'Movement 2'})

    def test_agreeing_editions_share_the_work_title(self):
        report = judge(release('The Work'), release('The Work: Anniversary Edition'))
        self.assertTrue(report['authoritative'])
        self.assertEqual(report['facts']['album'], 'The Work')

    def test_disagreement_or_weak_evidence_is_never_authoritative(self):
        incomplete = release()
        del incomplete['media'][0]['tracks'][0]['length']
        moved = release()
        moved['media'][0]['discs'][0]['offsets'] = [150, 15151]
        other_titles = release()
        other_titles['media'][0]['tracks'][0]['recording']['title'] = 'Something else'
        for releases in ((release(), release('Another Work')), (release('Work: Volume 1'), release('Work: Volume 2')),
                         (release(), release(names=('Other', 'People'))), (release(), incomplete),
                         (release(), other_titles), (release(lengths=(190000, 100000)),), (moved,), ()):
            with self.subTest(releases=[r['title'] for r in releases]):
                self.assertNotIn('authoritative', judge(*releases))

    def test_spoken_word_release_is_an_audiobook_without_invented_author(self):
        report = judge(release('Story (Hörspiel)', **{'release-group': {'secondary-types': ['Audio drama']}}))
        self.assertEqual(report['facts']['category'], 'audiobook')
        self.assertEqual(report['facts']['book'], 'Story (Hörspiel)')
        self.assertNotIn('author', report['facts'])


class FakeCD:
    """Writes a real, tiny FLAC for each TOC track."""
    enabled = True

    def __init__(self, *args, **kwargs):
        pass

    async def toc(self, path):
        (Path(path) / 'toc.json').write_text(json.dumps(TOC))
        return TOC

    async def extract(self, source, cycle, folder, *, expected_duration):
        folder.mkdir(parents=True)
        out = folder / f'DETAINED_{cycle}_source{source}.flac'
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
            f'sine=frequency={200 * source}:sample_rate=44100', '-t', '0.2', str(out)], check=True, timeout=20)
        return out, {'verified': True, 'process_exit': 0, 'duration': expected_duration,
                     'bytes': out.stat().st_size, 'streams': [{'codec_type': 'audio'}]}


@unittest.skipUnless(TOOLS, 'audio executables unavailable')
class AudioDiscTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=STATE)
        self.root = Path(self.tmp.name)
        for name in ('detention', 'released', 'snapshots'):
            (self.root / name).mkdir()
        self.photo = self.root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
        self.photo.write_bytes(JPEG)

    def tearDown(self):
        self.tmp.cleanup()

    def rip(self, catalogue):
        config = load(self.root / '.none', environ={'UARM_STATE': str(self.root),
            'UARM_DETENTION_DIR': str(self.root / 'detention'), 'UARM_LIBRARY_DIR': str(self.root / 'released'),
            'UARM_TRAY_AUTO': '0', 'UARM_METADATA_PROVIDER': 'musicbrainz'})
        asked = []
        async def recognize(_cycle):
            asked.append('vision')
            return [{'model': 'one', 'error': 'unavailable'}]
        async def category():
            asked.append('category')
            return 'music'
        def lookup(toc):
            if isinstance(catalogue, Exception):
                raise catalogue
            return catalogue, DISC
        with Store(self.root / 'uarm.db') as store, patch('uarm.hardware.AudioCD', FakeCD), \
             patch('uarm.hardware.require_space'), patch('uarm.hardware.shutil.which', return_value='/tool'), \
             patch('uarm.audio_metadata.lookup', lookup):
            cycle, _ = asyncio.run(rip_once(store, self.root, category='music', drive='/dev/sr0',
                generic='/dev/sg0', makemkv='', recognize=recognize, category_future=category,
                snapshot=self.photo.name, auto_association=True, ollama='http://127.0.0.1:1',
                models=('one', 'two'), config=config,
                qualify=lambda *_: {'drive': '/dev/sr0', 'generic': '/dev/sg0', 'disc_index': 0}))
            evidence = json.loads(store.cycle(cycle)['evidence'])
            return cycle, evidence, store.cycle(cycle), store.sources(cycle), asked

    def tag(self, path, name):
        return subprocess.run(['metaflac', f'--show-tag={name}', path], capture_output=True,
                              text=True, check=True).stdout.strip()

    def test_authoritative_disc_publishes_tagged_tracks_without_vision(self):
        _, evidence, cycle, sources, asked = self.rip({'releases': [release()]})
        self.assertEqual(asked, [])
        self.assertIn('MusicBrainz', evidence['vision_skipped'])
        self.assertEqual([s['state'] for s in sources], ['released', 'released'],
                         [evidence.get(f'policy_source_{i}', {}).get('blockers') for i in (1, 2)])
        self.assertEqual(cycle['state'], 'done')
        path = Path(sources[0]['released_path'])
        self.assertEqual((path.parts[-3], path.parts[-2], path.name),
                         ('Composer; Ensemble', 'The Work', '01 - Movement 1.flac'))
        self.assertEqual(self.tag(path, 'ARTIST'), 'ARTIST=Composer; Ensemble')
        self.assertEqual(self.tag(path, 'TITLE'), 'TITLE=Movement 1')
        self.assertEqual(self.tag(path, 'TRACKTOTAL'), 'TRACKTOTAL=2')

    def test_authoritative_spoken_word_publishes_as_audiobook(self):
        _, _, cycle, sources, _ = self.rip({'releases': [release('Story (Audiobook)')]})
        self.assertEqual(cycle['category'], 'audiobook')
        self.assertEqual([s['state'] for s in sources], ['released', 'released'])
        self.assertEqual(self.tag(sources[0]['released_path'], 'PERFORMER'), 'PERFORMER=Composer; Ensemble')
        self.assertEqual(self.tag(sources[0]['released_path'], 'AUTHOR'), '')

    def test_unknown_disc_or_unreachable_catalogue_uses_vision_and_detains(self):
        for catalogue in ({'releases': []}, urllib.error.URLError('offline')):
            with self.subTest(catalogue=catalogue):
                _, evidence, cycle, sources, asked = self.rip(catalogue)
                self.assertIn('vision', asked)
                self.assertNotIn('vision_skipped', evidence)
                self.assertEqual([s['state'] for s in sources], ['complete', 'complete'])

    def test_publish_all_queues_every_track_for_verified_tagged_release(self):
        cycle, *_ = self.rip({'releases': []})
        server = App(('127.0.0.1', 0), self.tmp.name)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def post(body):
            request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/api/manual/publish-all',
                json.dumps(body).encode(), {'Content-Type': 'application/json'})
            with urllib.request.urlopen(request) as response:
                return json.load(response)
        try:
            for bad in ({'category': 'movie', 'facts': {'title': 'x'}},
                        {'category': 'music', 'facts': {'album': 'No artist'}}):
                with self.subTest(bad=bad), self.assertRaises(urllib.error.HTTPError) as error:
                    post({'cycle': cycle, **bad})
                error.exception.close()
            self.assertFalse((self.root / 'manual-requests').exists())
            result = post({'cycle': cycle, 'category': 'music',
                           'facts': {'artist': 'Chosen Artist', 'album': 'Chosen Album'}})
            self.assertEqual((len(result['queued']), result['refused']), (2, []))
            repeat = post({'cycle': cycle, 'category': 'music', 'facts': {'artist': 'A', 'album': 'B'}})
            self.assertEqual((repeat['queued'], len(repeat['refused'])), ([], 2))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        reports = process_requests(self.root, self.root / 'released')
        self.assertEqual([r['state'] for r in reports], ['completed', 'completed'], reports)
        with Store(self.root / 'uarm.db') as store:
            sources = store.sources(cycle)
        self.assertEqual([s['state'] for s in sources], ['released', 'released'])
        self.assertEqual(self.tag(sources[1]['released_path'], 'ALBUM'), 'ALBUM=Chosen Album')


class RelayTests(unittest.TestCase):
    def test_relay_timeout_must_exceed_model_timeout(self):
        env = {'UARM_STATE': str(STATE), 'UARM_OLLAMA_UPSTREAM': 'http://ollama:11434',
               'UARM_MODEL_TIMEOUT': '900'}
        self.assertEqual(load(STATE / '.none', environ=env).ollama_bridge_timeout, 1200)
        with self.assertRaisesRegex(ConfigurationError, 'BRIDGE_TIMEOUT'):
            load(STATE / '.none', environ={**env, 'UARM_OLLAMA_BRIDGE_TIMEOUT': '600'})

    def test_gateway_errors_leave_the_model_request_uncertain(self):
        def error(code):
            return urllib.error.HTTPError('http://local', code, 'x', {}, None)
        self.assertEqual([may_still_be_running(error(c)) for c in (500, 400, 502, 503, 504)],
                         [False, False, True, True, True])

    def test_relay_answers_504_when_upstream_does_not_reply_in_time(self):
        release_upstream = threading.Event()
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        class Slow(BaseHTTPRequestHandler):
            def do_GET(self):
                release_upstream.wait(5)
            def log_message(self, *_):
                pass
        upstream = ThreadingHTTPServer(('127.0.0.1', 0), Slow)
        relay = Bridge(('127.0.0.1', 0), f'http://127.0.0.1:{upstream.server_port}', timeout=0.3)
        threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (upstream, relay)]
        for thread in threads:
            thread.start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(f'http://127.0.0.1:{relay.server_port}/api/tags', timeout=4)
            self.assertEqual(error.exception.code, 504)
            error.exception.close()
        finally:
            release_upstream.set()
            for server in (relay, upstream):
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
