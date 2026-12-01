"""Subscription recognition regressions: inert fixtures only, no client or credentials.

For the launch boundary the "client" is a generated script that logs its
invocations and returns canned text. The pinned hashes and the module location
are patched to point at fixtures, so neither an installed client nor the
checkout's .opencode config is touched.
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uarm import opencode_isolation, subscription
from uarm.benchmark_runner import run_forever
from uarm.config import load
from uarm.hardware import QualificationError, rip_once
from uarm.store import Store
from uarm.third_engine import ThirdEngine
from uarm.web import App

PHOTO = b'\xff\xd8' + b'a' * 120 + b'\xff\xd9'
MODEL = 'openai/fixture-model'
BLIND = '{"category": "movie", "title": "Fixture Film"}'
ADJUDICATION = json.dumps({'category': 'movie', 'title': 'Fixture Film',
                           'reasoning': 'The photographed label spells out Fixture Film.'})
DIAGNOSTICS = [['--version'], ['--standalone', 'debug', 'config']]

CLIENT = '''#!{python} -I
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
stdin = sys.stdin.buffer.read().decode()
config = os.environ['OPENCODE_CONFIG']
record = {{'args': args, 'stdin': stdin, 'env': sorted(os.environ)}}
if 'run' in args:
    record['photos'] = [Path(args[i + 1]).read_bytes().hex()
                        for i, arg in enumerate(args) if arg == '--file']
    record['settings'] = json.loads(Path(config).read_text())
with open({log!r}, 'a') as log:
    log.write(json.dumps(record) + '\\n')
if args == ['--version']:
    print({version!r})
elif 'debug' in args:
    info = json.loads(Path(config).read_text())
    info.update({extra_settings!r})
    sources = [
        {{'type': 'directory', 'path': os.path.join(os.environ['XDG_CONFIG_HOME'], 'opencode')}},
        {{'type': 'document', 'path': config, 'info': info}}]
    print(json.dumps(sources + {extra_sources!r}))
else:
    text = {adjudication!r} if '"current":' in stdin else {blind!r}
    print(json.dumps({{'type': 'text', 'part': {{'text': text}}}}))
    print(json.dumps({{'type': 'step_finish', 'part': {{'reason': 'stop'}}}}))
'''


class Untouchable:
    """Photograph list which fails the test on any access."""

    def __getitem__(self, _):
        raise AssertionError('photographs accessed before qualification')

    __iter__ = __len__ = lambda self: self[0]


@unittest.skipUnless(sys.platform == 'linux', 'qualified contract is Linux only')
class Fixture(unittest.TestCase):
    def setUp(self):
        # Outside the checkout: its own .opencode config must not be an ancestor.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.photo = self.root / 'disc.jpg'
        self.photo.write_bytes(PHOTO)
        self.log = self.root / 'invocations.jsonl'
        self.program = self.root / 'bin' / 'opencode'
        self.program.parent.mkdir()
        self.project_config = self.root / '.opencode' / 'opencode.jsonc'
        self.project_config.parent.mkdir()
        self.project_config.write_text('{"inert": "audited fixture"}')
        self.client()
        self.patch(opencode_isolation, '__file__',
                   str(self.root / 'uarm' / 'opencode_isolation.py'))
        self.patch(opencode_isolation, 'PROJECT_CONFIG_SHA256',
                   opencode_isolation.digest(self.project_config))
        # The host's managed configuration must not decide the outcome here.
        present = opencode_isolation.present
        self.patch(opencode_isolation, 'present', lambda path: (
            False if str(path).startswith('/etc/') else present(path)))
        self.config = load(self.root / '.env', environ={
            'UARM_STATE': str(self.state), 'UARM_OPENCODE_EXECUTABLE': str(self.program),
            'UARM_THIRD_PROVIDER': 'opencode', 'UARM_THIRD_MODEL': MODEL,
            'UARM_THIRD_RETRIES': '0'})

    def patch(self, target, name, value):
        patcher = patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def client(self, *, version=opencode_isolation.VERSION, extra_settings=None,
               extra_sources=None):
        """Write the inert client and treat exactly these bytes as qualified."""
        self.program.write_text(CLIENT.format(
            python=sys.executable, log=str(self.log), version=version,
            extra_settings=extra_settings or {}, extra_sources=extra_sources or [],
            blind=BLIND, adjudication=ADJUDICATION))
        self.program.chmod(0o700)
        self.patch(opencode_isolation, 'BINARY_SHA256', opencode_isolation.digest(self.program))

    def invocations(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def observe(self, images=None):
        return subscription.observe_subscription(
            self.config, 'opencode', MODEL, [self.photo] if images is None else images,
            timeout=30)


class LaunchTests(Fixture):
    def test_unchanged_qualification_launches_once_and_parses_fields(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'inert', 'OPENCODE_CONFIG_DIR': 'inert',
                                     'XDG_CONFIG_HOME': str(self.root / 'parent-config')}):
            result = self.observe()
        self.assertEqual(result['fields'], {'category': 'movie', 'title': 'Fixture Film'})
        self.assertEqual(result['client_sha256'], opencode_isolation.BINARY_SHA256)
        calls = self.invocations()
        self.assertEqual([c['args'] for c in calls[:2]], DIAGNOSTICS)
        self.assertEqual(len(calls), 3)
        run = calls[2]
        self.assertEqual(run['args'][:2], ['--standalone', 'run'])
        self.assertEqual(run['photos'], [PHOTO.hex()])
        self.assertEqual(run['settings'], opencode_isolation.settings())
        for call in calls:
            self.assertNotIn('OPENAI_API_KEY', call['env'])
            self.assertNotIn('OPENCODE_CONFIG_DIR', call['env'])
        for call in calls[:2]:
            self.assertEqual(call['stdin'], '')


class PrePhotoRejectionTests(Fixture):
    def assert_rejected(self, reason, expected_calls):
        with patch.object(subscription, '_observe') as photographs:
            with self.assertRaisesRegex(ValueError, reason):
                self.observe(Untouchable())
        photographs.assert_not_called()
        self.assertEqual([c['args'] for c in self.invocations()], expected_calls)

    def test_unqualified_binary_is_never_invoked(self):
        with self.program.open('a') as stream:
            stream.write('# changed\n')
        self.assert_rejected('unqualified client binary', [])

    def test_ancestor_plugin_directory_blocks_diagnostics(self):
        for name in ('plugin', 'plugins'):
            with self.subTest(name=name):
                directory = self.project_config.parent / name
                directory.mkdir()
                self.assert_rejected('unmanaged ancestor plugin directory', [])
                directory.rmdir()

    def test_unexpected_or_changed_ancestor_config_blocks_diagnostics(self):
        extra = self.state / 'opencode.json'
        extra.write_text('{}')
        self.assert_rejected('unexpected ancestor configuration', [])
        extra.unlink()
        self.project_config.write_text('{"plugin": ["inert"]}')
        self.assert_rejected('unexpected ancestor configuration', [])

    def test_system_config_blocks_diagnostics(self):
        self.patch(opencode_isolation, 'present', lambda path: str(path) == '/etc/opencode')
        self.assert_rejected('system/managed', [])

    def test_version_mismatch_is_rejected(self):
        self.client(version='opencode v0.0.0')
        self.assert_rejected('client version differs', DIAGNOSTICS[:1])

    def test_unexpected_effective_settings_are_rejected(self):
        self.client(extra_settings={'plugin': ['inert']})
        self.assert_rejected('unexpected config sources', DIAGNOSTICS)

    def test_unexpected_effective_source_is_rejected(self):
        self.client(extra_sources=[{'type': 'directory', 'path': '/inert'}])
        self.assert_rejected('unexpected config sources', DIAGNOSTICS)


class QualificationToLaunchMutationTests(Fixture):
    def assert_fails_closed(self, mutate, reason):
        """Mutate after the photograph is read, before the recognition Popen."""
        schema = subscription.schema
        mutated = []

        def during_preparation():
            requests = list((self.state / 'recognition-cli').glob('isolated-*'))
            self.assertEqual(len(requests), 1)
            self.assertEqual([c['args'] for c in self.invocations()], DIAGNOSTICS)
            mutate(requests[0])
            mutated.append(True)
            return schema()

        with patch.object(subscription, 'schema', during_preparation):
            with self.assertRaisesRegex(ValueError, reason):
                self.observe()
        self.assertEqual(mutated, [True])
        self.assertEqual([c['args'] for c in self.invocations()], DIAGNOSTICS)

    def test_binary_content_changed(self):
        def mutate(_):
            with self.program.open('a') as stream:
                stream.write('# changed after qualification\n')
        self.assert_fails_closed(mutate, 'changed before launch')

    def test_binary_replaced_by_symlink_to_identical_content(self):
        def mutate(_):
            copy = self.program.with_name('copy')
            self.program.rename(copy)
            self.program.symlink_to(copy)
        self.assert_fails_closed(mutate, 'changed before launch')

    def test_binary_removed(self):
        self.assert_fails_closed(lambda _: self.program.unlink(), 'changed before launch')

    def test_settings_changed(self):
        def mutate(work):
            changed = {**opencode_isolation.settings(), 'plugin': ['inert']}
            (work / 'recognition.json').write_text(json.dumps(changed))
        self.assert_fails_closed(mutate, 'changed before launch')

    def test_settings_replaced_by_symlink_to_identical_content(self):
        def mutate(work):
            config = work / 'recognition.json'
            config.rename(work / 'copy.json')
            config.symlink_to(work / 'copy.json')
        self.assert_fails_closed(mutate, 'changed before launch')

    def test_settings_removed(self):
        self.assert_fails_closed(lambda work: (work / 'recognition.json').unlink(),
                                 'changed before launch')

    def test_audited_ancestor_config_changed(self):
        self.assert_fails_closed(
            lambda _: self.project_config.write_text('{"plugin": ["inert"]}'),
            'unexpected ancestor configuration')

    def test_ancestor_config_added(self):
        for relative in ('opencode.json', 'state/opencode.jsonc',
                         'state/recognition-cli/.opencode/opencode.json'):
            with self.subTest(relative=relative):
                added = self.root / relative

                def mutate(_):
                    added.parent.mkdir(exist_ok=True)
                    added.write_text('{}')

                self.assert_fails_closed(mutate, 'unexpected ancestor configuration')
                added.unlink()
                self.log.unlink()

    def test_ancestor_plugin_directory_added(self):
        self.assert_fails_closed(
            lambda work: (work / '.opencode' / 'plugins').mkdir(parents=True),
            'unmanaged ancestor plugin directory')

    def test_ancestor_private_directory_symlinked(self):
        self.assert_fails_closed(
            lambda _: (self.state / '.opencode').symlink_to(self.root / 'bin'),
            'symlinked ancestor')

    def test_system_config_added(self):
        def mutate(_):
            self.patch(opencode_isolation, 'present',
                       lambda path: str(path) == '/etc/xdg/opencode')
        self.assert_fails_closed(mutate, 'system/managed')

    def test_redirected_config_gains_file(self):
        def mutate(work):
            directory = work / 'empty-config' / 'opencode'
            directory.mkdir(exist_ok=True)
            (directory / 'opencode.json').write_text('{}')
        self.assert_fails_closed(mutate, 'no longer empty')

    def test_redirected_config_gains_symlink(self):
        self.assert_fails_closed(
            lambda work: (work / 'empty-config' / 'plugins').symlink_to(self.root / 'bin'),
            'no longer empty')

    def test_redirected_config_replaced_by_symlink(self):
        def mutate(work):
            (work / 'empty-config').rmdir()
            (work / 'empty-config').symlink_to(self.root / 'bin')
        self.assert_fails_closed(mutate, 'redirected config directory changed')

    def test_redirected_config_removed(self):
        self.assert_fails_closed(lambda work: (work / 'empty-config').rmdir(),
                                 'redirected config directory changed')

    def test_launch_environment_redirected(self):
        qualified = opencode_isolation.qualified_request
        launches = []

        def capture(*args, **kwargs):
            context = qualified(*args, **kwargs)
            enter = context.__enter__

            class Captured:
                def __enter__(_):
                    launches.append(enter())
                    return launches[-1]

                __exit__ = staticmethod(context.__exit__)

            return Captured()

        self.patch(opencode_isolation, 'qualified_request', capture)
        self.assert_fails_closed(
            lambda _: launches[0]['env'].update(XDG_CONFIG_HOME=str(self.root)),
            'differs from the verified launcher')


class ThirdBlindOrderingTests(Fixture):
    def setUp(self):
        super().setUp()
        self.store = Store(self.state / 'uarm.db')
        self.addCleanup(self.store.close)
        self.cycle = self.store.create('/dev/fixture', 'movie', {})
        self.prior = [{'fields': {'category': 'movie', 'title': 'Fixture Film'},
                       'raw': 'prior-claim-marker'}]

    def evidence(self):
        # A separate connection sees only what has been committed.
        with Store(self.store.path) as reader:
            return json.loads(reader.cycle(self.cycle)['evidence'])

    def verify(self, before_request):
        request = subscription.observe_subscription
        prompts = []

        def observed(config, provider, model, images, **kwargs):
            prompts.append(kwargs['prompt'])
            before_request(len(prompts))
            return request(config, provider, model, images, **kwargs)

        with patch.object(subscription, 'observe_subscription', observed):
            outcome = ThirdEngine(self.config).verify(
                self.store, self.cycle, self.prior, [self.photo])
        return outcome, prompts

    def test_blind_answer_is_committed_before_adjudication(self):
        seen = []
        outcome, prompts = self.verify(lambda _: seen.append(self.evidence()))
        self.assertEqual(outcome['status'], 'resolved')
        self.assertEqual(len(prompts), 2)
        self.assertNotIn('third_blind', seen[0])
        self.assertEqual(seen[1]['third_blind']['raw'].strip(), BLIND)
        self.assertNotIn('third_adjudication', seen[1])
        self.assertNotIn('prior-claim-marker', prompts[0])
        self.assertIn('prior-claim-marker', prompts[1])
        runs = [c for c in self.invocations() if 'run' in c['args']]
        self.assertNotIn('prior-claim-marker', runs[0]['stdin'])
        self.assertIn('prior-claim-marker', runs[1]['stdin'])

    def test_blind_answer_survives_interrupted_adjudication(self):
        class Interrupted(Exception):
            pass

        def interrupt(number):
            if number == 2:
                raise Interrupted

        with self.assertRaises(Interrupted):
            self.verify(interrupt)
        evidence = self.evidence()
        self.assertEqual(evidence['third_blind']['raw'].strip(), BLIND)
        self.assertNotIn('third_adjudication', evidence)


class Reached(Exception):
    """Raised by the first step after a model gate, so no device is ever touched."""


SUBSCRIPTIONS = {1: ('claude-code', 'fixture-claude'), 2: ('opencode', MODEL)}


class EngineSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def config(self, *local, url=''):
        """Both engines on a subscription, except those named in ``local``."""
        values = {'UARM_STATE': str(self.root), 'UARM_OLLAMA_URL': url,
                  'UARM_DETENTION_DIR': str(self.root / 'detained'),
                  'UARM_LIBRARY_DIR': str(self.root / 'library')}
        for engine, (provider, model) in SUBSCRIPTIONS.items():
            if engine in local:
                provider, model = 'ollama', f'fixture-local-{engine}'
            # Legacy names must give way to the engine's own model.
            values.update({f'UARM_VISION_MODEL_{engine}': f'fixture-legacy-{engine}',
                           f'UARM_ENGINE_{engine}_PROVIDER': provider,
                           f'UARM_ENGINE_{engine}_MODEL': model})
        return load(self.root / '.env', environ=values)

    def rip(self, config):
        for name in ('detained', 'library', 'snapshots'):
            (self.root / name).mkdir(exist_ok=True)
        photo = self.root / 'snapshots' / ('disc-' + 'a' * 32 + '.jpg')
        photo.write_bytes(b'\xff\xd8' + b'a' * 1000 + b'\xff\xd9')

        def qualify(*_):
            raise Reached

        with Store(self.root / 'uarm.db') as store, \
                patch('uarm.hardware.require_space'), \
                patch('uarm.hardware.shutil.which', return_value='/inert/tool'):
            asyncio.run(rip_once(
                store, self.root, category='music', drive='/dev/fixture-sr',
                generic='/dev/fixture-sg', makemkv='unused', snapshot=photo.name,
                ollama=config.ollama_url,
                models=(config.vision_model_1, config.vision_model_2),
                config=config, qualify=qualify))

    def supervise(self, config):
        with patch('uarm.benchmark_runner.LinuxTrayReader'), \
                patch('uarm.benchmark_runner.TrayMonitor', side_effect=Reached):
            asyncio.run(run_forever(
                makemkv='unused', makemkv_settings='unused', engram=None,
                ollama=config.ollama_url,
                models=(config.vision_model_1, config.vision_model_2), config=config))

    def test_legacy_model_names_carry_the_subscription_engine_models(self):
        config = self.config()
        self.assertEqual((config.vision_model_1, config.vision_model_2),
                         ('fixture-claude', MODEL))
        self.assertEqual((config.engine_1_model, config.engine_2_model),
                         (config.vision_model_1, config.vision_model_2))

    def test_two_subscription_engines_need_no_ollama_url(self):
        for start in (self.rip, self.supervise):
            with self.subTest(start=start.__name__), self.assertRaises(Reached):
                start(self.config())

    def test_local_engine_without_ollama_url_is_rejected(self):
        for local in ((1,), (2,), (1, 2)):
            for start, error, reason in (
                    (self.rip, QualificationError, 'two distinct vision models'),
                    (self.supervise, ValueError, 'two distinct recognition models')):
                with self.subTest(local=local, start=start.__name__):
                    with self.assertRaisesRegex(error, reason):
                        start(self.config(*local))

    def status(self, config):
        return App.model_status(SimpleNamespace(config=config, lock=threading.Lock(),
                                                _model_checked=float('-inf'),
                                                _model_status=''))

    def test_model_status_reports_subscription_engines_without_querying_ollama(self):
        for local, expected in (
                ((), f'claude-code:fixture-claude, opencode:{MODEL}'),
                ((1,), f'ollama:fixture-local-1, opencode:{MODEL}'),
                ((2,), 'claude-code:fixture-claude, ollama:fixture-local-2')):
            with self.subTest(local=local), \
                    patch('uarm.web.urllib.request.urlopen') as query:
                status = self.status(self.config(*local, url='http://127.0.0.1:9'))
                self.assertTrue(status.startswith('configured ('), status)
                self.assertTrue(status.endswith(': ' + expected), status)
                query.assert_not_called()

    def test_model_status_still_queries_ollama_for_two_local_engines(self):
        with patch('uarm.web.urllib.request.urlopen', side_effect=OSError) as query:
            status = self.status(self.config(1, 2, url='http://127.0.0.1:9'))
        self.assertEqual(status, 'unavailable')
        query.assert_called_once()


if __name__ == '__main__':
    unittest.main()
