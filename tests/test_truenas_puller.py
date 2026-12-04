"""Disposable integration regressions; no production mounts or SSH."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "truenas" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


puller = load("fixture_puller", "uarm_pull_client.py")
cleanup = load("fixture_cleanup", "uarm_cleanup_client.py")


class PullerTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="puller-", dir=state)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "released"
        self.dest = self.root / "library"
        self.db = self.root / "ledger" / "transfers.sqlite"
        self.now = time.time()
        self.relative = Path("movies/2026-12-04/Odyssey-fixture/fixture.mkv")
        self.original = self.source / self.relative
        self.original.parent.mkdir(parents=True)
        self.payload = b"disposable Odyssey stand-in, not physical-rip evidence\n"
        self.original.write_bytes(self.payload)
        os.utime(self.original, (self.now - 3600, self.now - 3600))
        self.target = self.dest / self.relative
        self.args = SimpleNamespace(
            db=str(self.db), host="unused", port=22, key="unused",
            known_hosts="unused", dry_run=False)

    def scan(self):
        return puller.scan_once(str(self.source), str(self.dest), str(self.db),
                                min_age_seconds=120, now=self.now)

    def assert_no_cleanup(self):
        with mock.patch("subprocess.run") as ssh, \
                redirect_stderr(io.StringIO()):
            cleanup.run(self.args, now=self.now + 7200)
        ssh.assert_not_called()
        self.assertEqual(self.original.read_bytes(), self.payload)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM uarm_cleanup_client_history").fetchone()[0], 0)

    def test_failed_transfer_preserves_source_and_never_becomes_cleanup_eligible(self):
        # Exercise the real copy pipeline up to publication, then fail delivery.
        with mock.patch.object(puller.os, "link",
                               side_effect=OSError("disposable transfer failure")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(self.scan(), [])
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.dest.rglob(".uarm-puller-*")), [])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM transferred").fetchone()[0], 0)
        self.assert_no_cleanup()

    def test_failed_destination_verification_preserves_source_and_ledger_stays_empty(self):
        # A delivered pathname alone is insufficient to confirm a transfer.
        with mock.patch.object(puller, "hash_regular",
                               side_effect=ValueError("injected checksum failure")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(self.scan(), [])
        self.assertEqual(self.target.read_bytes(), self.payload)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM transferred").fetchone()[0], 0)
        self.assert_no_cleanup()
        # Retry verifies the existing target, without producing a second copy.
        inode = self.target.stat().st_ino
        self.assertEqual(self.scan(), [self.relative.as_posix()])
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertEqual(list(self.dest.rglob("*.mkv")), [self.target])

    def test_same_size_corruption_after_transfer_blocks_cleanup(self):
        self.assertEqual(self.scan(), [self.relative.as_posix()])
        self.target.write_bytes(b"x" * len(self.payload))
        self.assert_no_cleanup()

    def test_destination_mutation_after_hash_keeps_intact_source(self):
        self.scan()
        original_validate = cleanup.validate_transfer

        def mutate_after_validation(row, now):
            request = original_validate(row, now)
            self.target.write_bytes(b"x" * len(self.payload))
            return request

        with mock.patch.object(cleanup, "validate_transfer",
                               side_effect=mutate_after_validation):
            self.assert_no_cleanup()
        self.assertEqual(self.target.read_bytes(), b"x" * len(self.payload))

    def test_destination_replacement_after_hash_keeps_intact_source(self):
        self.scan()
        original_validate = cleanup.validate_transfer
        replacement = self.target.with_name("replacement.mkv")
        replacement.write_bytes(b"unverified replacement")

        def replace_after_validation(row, now):
            request = original_validate(row, now)
            os.replace(replacement, self.target)
            return request

        with mock.patch.object(cleanup, "validate_transfer",
                               side_effect=replace_after_validation):
            self.assert_no_cleanup()
        self.assertEqual(self.target.read_bytes(), b"unverified replacement")

    def test_interrupted_transfer_ledger_commit_preserves_both_copies_and_retries(self):
        with mock.patch.object(puller, "record_transfer",
                               side_effect=sqlite3.OperationalError("interrupted commit")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(self.scan(), [])
        self.assertEqual(self.original.read_bytes(), self.payload)
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assert_no_cleanup()
        target_inode = self.target.stat().st_ino
        self.assertEqual(self.scan(), [self.relative.as_posix()])
        self.assertEqual(self.target.stat().st_ino, target_inode)
        self.assertEqual(list(self.dest.rglob("*.mkv")), [self.target])
        self.assert_no_cleanup()

    def test_missing_target_after_transfer_blocks_cleanup(self):
        self.scan()
        self.target.unlink()
        self.assert_no_cleanup()

    def test_conflicting_target_is_never_overwritten_or_duplicated(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"other library file")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.scan(), [])
        self.assertEqual(self.target.read_bytes(), b"other library file")
        self.assertEqual(list(self.dest.rglob("*.mkv")), [self.target])
        self.assert_no_cleanup()

    def test_cleanup_can_start_before_puller_with_empty_state(self):
        self.assert_no_cleanup()
        self.assertEqual(self.scan(), [self.relative.as_posix()])

    def test_all_categories_repeat_without_copy_or_confirmation_reset(self):
        for category in puller.CATEGORIES:
            source = self.source / category / "2026-12-04" / "Fixture" / "track.flac"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(self.payload)
            os.utime(source, (self.now - 3600, self.now - 3600))
        first = self.scan()
        self.assertEqual(len(first), 5)
        with sqlite3.connect(self.db) as db:
            rows_before = db.execute(
                "SELECT * FROM transferred ORDER BY category, relative_path").fetchall()
        inodes = {p.relative_to(self.dest): p.stat().st_ino
                  for p in self.dest.rglob("*") if p.is_file()}
        with mock.patch.object(puller, "copy_verified",
                               side_effect=AssertionError("repeat copied data")):
            self.assertEqual(self.scan(), first)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT * FROM transferred ORDER BY category, relative_path").fetchall(),
                rows_before)
        files = [p for p in self.dest.rglob("*") if p.is_file()]
        self.assertEqual(len(files), 5)
        for path in files:
            self.assertEqual(path.stat().st_ino, inodes[path.relative_to(self.dest)])
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(),
                             hashlib.sha256(self.payload).digest())


if __name__ == "__main__":
    unittest.main()
