import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from uarm import eject
from uarm.tray import LinuxTrayReader
from uarm.web import App


class FakeReader:
    def __init__(self, calls, fail=None):
        self.calls, self.fail = calls, fail

    def command(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if self.fail:
            raise self.fail
        return {'action': action, 'observed_status': 2, 'physically_confirmed': True}


class EjectRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_request_is_deduplicated_while_pending(self):
        first = eject.request(self.root)
        self.assertEqual(eject.request(self.root)['id'], first['id'])
        self.assertEqual(len(list((self.root / 'eject-requests').glob('*.json'))), 1)

    def test_host_opens_tray_unconditionally_once(self):
        row = eject.request(self.root)
        calls = []
        done = eject.process(self.root, lambda: FakeReader(calls))
        self.assertEqual(calls, [('open', {'unconditional': True})])
        self.assertEqual(done[0]['state'], 'opened')
        self.assertEqual(eject.status(self.root, row['id'])['state'], 'opened')
        self.assertEqual(eject.process(self.root, lambda: FakeReader(calls)), [])  # never replayed
        self.assertEqual(len(calls), 1)

    def test_failure_is_reported_not_retried(self):
        row = eject.request(self.root)
        calls = []
        eject.process(self.root, lambda: FakeReader(calls, OSError('locked')))
        got = eject.status(self.root, row['id'])
        self.assertEqual(got['state'], 'failed')
        self.assertIn('locked', got['reason'])
        eject.process(self.root, lambda: FakeReader(calls, OSError('locked')))
        self.assertEqual(len(calls), 1)

    def test_stale_request_is_never_executed(self):
        row = eject.request(self.root)
        calls = []
        done = eject.process(self.root, lambda: FakeReader(calls), now=row['at'] + eject.EXPIRES + 1)
        self.assertEqual((calls, done[0]['state']), ([], 'expired'))

    def test_unconditional_open_skips_disc_ready_check_only(self):
        statuses = []

        class Reader(LinuxTrayReader):
            def __call__(self):
                return statuses.pop(0)
        with patch('uarm.tray.os.open', return_value=99), patch('uarm.tray.os.close'), \
                patch('uarm.tray.fcntl.ioctl') as ioctl:
            statuses[:] = [3]  # drive busy reading: the guarded command refuses
            with self.assertRaises(ValueError):
                Reader('/dev/none').command('open')
            statuses[:] = [3, 2]  # the button press goes through; tray observed open
            result = Reader('/dev/none').command('open', unconditional=True, timeout=1)
        self.assertTrue(result['physically_confirmed'])
        self.assertEqual(ioctl.call_args_list[-1].args[1], 0x5309)
        statuses[:] = [3]
        with self.assertRaises(ValueError):  # close is never unconditional
            Reader('/dev/none').command('close', unconditional=True)


class EjectWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = App(('127.0.0.1', 0), self.tmp.name)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            self.addCleanup(e.close)
            return e.code, json.load(e)

    def test_web_only_records_a_request(self):
        status, row = self.call('/api/drive/eject', {})
        self.assertEqual((status, row['state']), (202, 'requested'))
        self.assertEqual(self.call('/api/drive/eject/' + row['id'])[1]['state'], 'requested')
        self.assertEqual(self.call('/api/drive/eject/not-an-id')[0], 404)
        eject.process(self.tmp.name, lambda: FakeReader([]))
        self.assertEqual(self.call('/api/drive/eject/' + row['id'])[1]['state'], 'opened')

    def test_status_exposes_rip_phase(self):
        from uarm.runtime import runtime_dir
        runtime = runtime_dir(Path(self.tmp.name)); runtime.mkdir(parents=True, exist_ok=True)
        (runtime / 'monitor-status.json').write_text(json.dumps({'state': 'completed_or_blocked', 'rip_phase': 'finished'}))
        self.assertEqual(self.call('/api/status')[1]['host_supervisor']['rip_phase'], 'finished')


if __name__ == '__main__':
    unittest.main()
