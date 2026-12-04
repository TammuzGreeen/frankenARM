import importlib.util
import hashlib
import io
import os
import sqlite3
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

    def test_multiple_eligible_rows_skip_without_marking_any_cleaned(self):
        with sqlite3.connect(self.db) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            for n in range(2):
                db.execute("INSERT INTO transferred VALUES (?,?,?,?,?,?,?)",
                           ("music", f"music/Album/{n}.flac", len(b"fixture-media"),
                            123456789, self.destination, self.digest,
                            "2026-01-01T00:00:00+00:00"))
        args = SimpleNamespace(db=self.db, host="host", port=22, key="key",
                               known_hosts="known", dry_run=False)
        log = io.StringIO()
        with mock.patch("subprocess.run") as ssh, redirect_stderr(log):
            client.run(args, now=1767225600 + 7200)
        ssh.assert_not_called()
        self.assertEqual(log.getvalue().count("cleanup skipped:"), 3)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM uarm_cleanup_client_history").fetchone()[0], 0)

    def test_non_dry_run_legacy_entry_point_cannot_bypass_protection(self):
        request = client.validate_transfer(self.row, 1767225600 + 7200)
        with mock.patch("subprocess.run") as ssh:
            with self.assertRaisesRegex(client.DestinationNotProtected, "source retained"):
                client.request_delete(request, "host", 22, "key", "known", False)
        ssh.assert_not_called()

    def test_repeated_unprotected_skips_are_operator_visible_and_retryable(self):
        args = SimpleNamespace(db=self.db, host="host", port=22, key="key",
                               known_hosts="known", dry_run=False)
        log = io.StringIO()
        with mock.patch("subprocess.run") as ssh, redirect_stderr(log):
            client.run(args, now=1767225600 + 7200)
            client.run(args, now=1767225600 + 7201)
        ssh.assert_not_called()
        self.assertEqual(log.getvalue().count("cleanup skipped:"), 2)
        self.assertIn("immutable snapshot/retention backend", log.getvalue())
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
        log = io.StringIO()
        with mock.patch("subprocess.run") as ssh, redirect_stderr(log):
            client.run(cleanup_args, now=confirmed_epoch + 7199)
            self.assertEqual(log.getvalue(), "")
            self.assertTrue(os.path.exists(source_file),
                             "source must survive until two-hour eligibility")
            client.run(cleanup_args, now=confirmed_epoch + 7200)
        ssh.assert_not_called()
        self.assertIn("cleanup skipped:", log.getvalue())
        self.assertEqual(Path(source_file).read_bytes(), payload,
                         "mutable NAS has no guarantee: keep the UARM source")
        self.assertTrue(os.path.exists(target), "the verified TrueNAS copy must remain")
        with open(target, "rb") as stream:
            self.assertEqual(stream.read(), payload)
        with sqlite3.connect(db_path) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM uarm_cleanup_client_history").fetchone()[0], 0)
            self.assertEqual(db.execute(
                "SELECT confirmed_at FROM transferred WHERE relative_path=?",
                (relative,)).fetchone()[0], original_confirmed)


if __name__ == "__main__":
    unittest.main()
