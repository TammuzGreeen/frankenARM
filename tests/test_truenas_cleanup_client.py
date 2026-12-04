import importlib.util
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "client", os.path.join(os.path.dirname(__file__), "../truenas/uarm_cleanup_client.py"))
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)
PULL_SPEC = importlib.util.spec_from_file_location(
    "puller", os.path.join(os.path.dirname(__file__), "../truenas/uarm_pull_client.py"))
puller = importlib.util.module_from_spec(PULL_SPEC)
PULL_SPEC.loader.exec_module(puller)
HELPER_SPEC = importlib.util.spec_from_file_location(
    "released_helper", os.path.join(os.path.dirname(__file__),
                                    "../scripts/uarm-released-cleanup.py"))
released_helper = importlib.util.module_from_spec(HELPER_SPEC)
HELPER_SPEC.loader.exec_module(released_helper)


class ClientTests(unittest.TestCase):
    def setUp(self):
        state = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "state"))
        os.makedirs(state, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="truenas-client-test-", dir=state)
        self.addCleanup(self.temp.cleanup)
        self.db = os.path.join(self.temp.name, "ledger.sqlite")
        self.destination = os.path.join(self.temp.name, "dest.mkv")
        with open(self.destination, "wb") as stream:
            stream.write(b"fixture-media")
        import hashlib
        self.digest = hashlib.sha256(b"fixture-media").hexdigest()
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE transferred (
                category TEXT, relative_path TEXT, source_size INTEGER,
                source_mtime_ns INTEGER, target_path TEXT, checksum TEXT,
                confirmed_at TEXT)""")
            db.execute("""CREATE TABLE uarm_cleanup_client_history (
                category TEXT, relative_path TEXT, status TEXT, completed_at TEXT,
                PRIMARY KEY(category, relative_path))""")
            db.execute("INSERT INTO transferred VALUES (?,?,?,?,?,?,?)",
                       ("movies", "movies/2026-01-01/Film.mkv", len(b"fixture-media"),
                        123456789, self.destination, self.digest,
                        "2026-01-01T00:00:00+00:00"))
        self.row = next(client.eligible_rows(self.db))

    def test_waits_until_two_hours_from_confirmation(self):
        confirmation = 1767225600
        self.assertIsNone(client.validate_transfer(self.row, confirmation + 7200 - 0.001))
        request = client.validate_transfer(self.row, confirmation + 7200)
        self.assertEqual(request["mtime_ns"], 123456789)
        self.assertEqual(request["sha256"], self.digest)

    def test_retries_do_not_reset_confirmation_timer(self):
        # A retry sees the original ledger confirmation, not a newly created timestamp.
        original = self.row["confirmed_at"]
        client.validate_transfer(self.row, 1767225600 + 7200)
        self.assertEqual(next(client.eligible_rows(self.db))["confirmed_at"], original)
        self.assertIsNotNone(client.validate_transfer(self.row, 1767225600 + 7200))

    def test_missing_or_changed_destination_blocks_deletion(self):
        os.unlink(self.destination)
        with self.assertRaises(FileNotFoundError):
            client.validate_transfer(self.row, 1767225600 + 7200)
        with open(self.destination, "wb") as stream:
            stream.write(b"changed")
        with self.assertRaises(ValueError):
            client.validate_transfer(self.row, 1767225600 + 7200)

    def test_dry_run_never_invokes_ssh(self):
        request = client.validate_transfer(self.row, 1767225600 + 7200)
        self.assertIsNone(client.request_delete(request, "host", 22, "key", "known", True))

    def test_multiple_successes_commit_without_reader_lock(self):
        with sqlite3.connect(self.db) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            for n in range(2):
                db.execute("INSERT INTO transferred VALUES (?,?,?,?,?,?,?)",
                           ("music", f"music/Album/{n}.flac", len(b"fixture-media"),
                            123456789, self.destination, self.digest,
                            "2026-01-01T00:00:00+00:00"))
        args = SimpleNamespace(db=self.db, host="host", port=22, key="key",
                               known_hosts="known", dry_run=False)
        success = SimpleNamespace(returncode=0, stdout=b'{"v":1,"status":"deleted"}')
        with mock.patch.object(client.subprocess, "run", return_value=success):
            client.run(args, now=1767225600 + 7200)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM uarm_cleanup_client_history").fetchone()[0], 3)

    def test_ssh_timeout_leaves_row_retryable_and_continues(self):
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO transferred VALUES (?,?,?,?,?,?,?)",
                       ("music", "music/Album/Track.flac", len(b"fixture-media"),
                        123456789, self.destination, self.digest,
                        "2026-01-01T00:00:00+00:00"))
        args = SimpleNamespace(db=self.db, host="host", port=22, key="key",
                               known_hosts="known", dry_run=False)
        success = SimpleNamespace(returncode=0, stdout=b'{"v":1,"status":"deleted"}')
        with mock.patch.object(client.subprocess, "run",
                               side_effect=[subprocess.TimeoutExpired("ssh", 1800), success]):
            client.run(args, now=1767225600 + 7200)
        with sqlite3.connect(self.db) as db:
            statuses = db.execute(
                "SELECT relative_path FROM uarm_cleanup_client_history").fetchall()
        self.assertEqual(statuses, [("music/Album/Track.flac",)])
        with mock.patch.object(client.subprocess, "run", return_value=success):
            client.run(args, now=1767225600 + 7201)
        with sqlite3.connect(self.db) as db:
            statuses = db.execute(
                "SELECT relative_path FROM uarm_cleanup_client_history").fetchall()
        self.assertCountEqual(statuses, [("movies/2026-01-01/Film.mkv",),
                                         ("music/Album/Track.flac",)])

    def test_repeated_pending_recovery_errors_are_operator_visible(self):
        args = SimpleNamespace(db=self.db, host="host", port=22, key="key",
                               known_hosts="known", dry_run=False)
        pending = SimpleNamespace(
            returncode=1,
            stdout=b'{"v":1,"status":"error","error":"ValueError"}',
            stderr=b"")
        log = io.StringIO()
        with mock.patch.object(client.subprocess, "run", return_value=pending), \
                redirect_stderr(log):
            client.run(args, now=1767225600 + 7200)
            client.run(args, now=1767225600 + 7201)
        self.assertEqual(log.getvalue().count(".cleanup-pending"), 2)
        self.assertIn("request remains retryable", log.getvalue())
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM uarm_cleanup_client_history").fetchone()[0], 0)

    def test_real_puller_restart_and_cleanup_share_empty_ledger(self):
        source_root = os.path.join(self.temp.name, "released")
        dest_root = os.path.join(self.temp.name, "library")
        os.makedirs(os.path.join(source_root, "movies", "2026-12-01", "Fixture"))
        source_file = os.path.join(source_root, "movies", "2026-12-01",
                                   "Fixture", "Fixture.mkv")
        payload = b"disposable UARM released-file fixture\n"
        with open(source_file, "wb") as stream:
            stream.write(payload)
        for parent, directories, _files in os.walk(source_root):
            os.chmod(parent, 0o700)
            for directory in directories:
                os.chmod(os.path.join(parent, directory), 0o700)
        os.chmod(source_file, 0o600)
        now = time.time()
        os.utime(source_file, (now - 3600, now - 3600))
        db_path = os.path.join(self.temp.name, "fresh-state", "transfers.sqlite")

        # Empty state: the real puller bootstraps the tables, copies, verifies,
        # and records confirmation only after destination verification.
        completed = puller.scan_once(source_root, dest_root, db_path,
                                     min_age_seconds=0, now=now)
        relative = "movies/2026-12-01/Fixture/Fixture.mkv"
        self.assertEqual(completed, [relative])
        target = os.path.join(dest_root, *relative.split("/"))
        with open(target, "rb") as stream:
            self.assertEqual(stream.read(), payload)
        with sqlite3.connect(db_path) as db:
            original_confirmed = db.execute(
                "SELECT confirmed_at FROM transferred WHERE relative_path=?",
                (relative,)).fetchone()[0]
        original_mtime_ns = os.stat(source_file).st_mtime_ns

        # Restart scan: the metadata/size fast path must not copy again or
        # reset the confirmation. Cleanup independently re-hashes at eligibility.
        target_before = os.stat(target)
        with mock.patch.object(puller, "copy_verified",
                               side_effect=AssertionError("repeat pull copied data")):
            self.assertEqual(puller.scan_once(source_root, dest_root, db_path,
                                              min_age_seconds=0, now=now + 10), [relative])
        self.assertEqual(os.stat(target).st_ino, target_before.st_ino)
        self.assertEqual(os.stat(target).st_mtime_ns, target_before.st_mtime_ns)
        self.assertEqual(list(Path(dest_root).rglob("*.mkv")), [Path(target)])
        self.assertEqual(list(Path(dest_root).rglob(".uarm-puller-*")), [])
        self.assertEqual(hashlib.sha256(Path(target).read_bytes()).hexdigest(),
                         hashlib.sha256(payload).hexdigest())
        with sqlite3.connect(db_path) as db:
            restarted_confirmed = db.execute(
                "SELECT confirmed_at FROM transferred WHERE relative_path=?",
                (relative,)).fetchone()[0]
        self.assertEqual(restarted_confirmed, original_confirmed)
        confirmed_epoch = client.confirmation_epoch(original_confirmed)

        cleanup_args = SimpleNamespace(
            db=db_path, host="media-cleaner@test", port=22, key="key",
            known_hosts="known_hosts", dry_run=False)
        calls = []
        wire_requests = []

        def local_ssh(argv, input, **_kwargs):
            self.assertEqual(argv[-1], "delete-v1")
            calls.append(argv)
            wire_requests.append(json.loads(input))
            # Isolated local transport: execute the shipped helper's actual
            # request parser and deletion function against this fixture root.
            request = released_helper.request_from(input)
            status = released_helper.delete(request, root=source_root)
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"v": 1, "status": status}).encode(),
                stderr=b"")

        fixture_ancestors = {
            (path.stat().st_dev, path.stat().st_ino)
            for path in Path(source_root).parents
        }
        original_trusted = released_helper.trusted

        def fixture_trusted(info, directory=False):
            if directory and (info.st_dev, info.st_ino) in fixture_ancestors:
                return
            return original_trusted(info, directory)

        with mock.patch.object(released_helper, "trusted", side_effect=fixture_trusted), \
                mock.patch.object(client.subprocess, "run", side_effect=local_ssh):
            client.run(cleanup_args, now=confirmed_epoch + 7199)
            self.assertEqual(calls, [])
            self.assertTrue(os.path.exists(source_file),
                            "source must survive until two-hour eligibility")
            client.run(cleanup_args, now=confirmed_epoch + 7200)

        self.assertEqual(len(calls), 1)
        self.assertFalse(os.path.exists(source_file),
                         "the real helper should remove the eligible UARM source")
        self.assertTrue(os.path.exists(target), "the verified TrueNAS copy must remain")
        with open(target, "rb") as stream:
            self.assertEqual(stream.read(), payload)
        self.assertEqual(wire_requests, [{
            "v": 1,
            "relative_path": relative,
            "size": len(payload),
            "mtime_ns": original_mtime_ns,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }])
        with sqlite3.connect(db_path) as db:
            status = db.execute(
                "SELECT status FROM uarm_cleanup_client_history WHERE relative_path=?",
                (relative,)).fetchone()[0]
        self.assertEqual(status, "deleted")


if __name__ == "__main__":
    unittest.main()
