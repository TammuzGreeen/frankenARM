import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "truenas" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


observer = load("voyager_observer_test", "voyager_observation.py")
verifier = load("voyager_verifier_test", "verify_voyager.py")
for name in ("process_stamp", "sample", "safe_path", "season_inventory",
             "EPISODES", "CORE_SHA256", "RECEIPT"):
    setattr(verifier, name, getattr(observer, name))
packager = load("voyager_packager_test", "make_live_copy.py")


class VoyagerTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="voyager-", dir=state)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.dest = self.root / "dest"
        self.ledger = self.root / "ledger"
        self.ledger.mkdir()
        self.db = self.ledger / "transfers.sqlite"
        for i, relative in enumerate(observer.EPISODES):
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"disposable Voyager episode {i}\n".encode())
            os.utime(path, (time.time() - 600, time.time() - 600))
        self.puller = load("live_puller_" + uuid.uuid4().hex, "uarm_pull_client.py")
        observer.install_poll_observer(self.puller.__dict__)

    def poll(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.puller.scan_once(str(self.source), str(self.dest), str(self.db))

    def document(self):
        return json.loads((self.ledger / observer.RECEIPT).read_text())

    def verify(self, document=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            verifier.verify(document or self.document(), producer_pid=os.getpid())
        return output.getvalue()

    def two(self):
        self.poll()
        self.poll()

    def test_two_real_polls_pass_without_second_copy(self):
        self.two()
        result = self.verify()
        self.assertIn("VOYAGER_COPY_PASS episodes=4", result)
        self.assertIn("second_copy_attempts=0", result)
        self.assertIn("sources_retained=4 preexisting_targets=0", result)
        self.assertEqual(len(list(self.dest.rglob("*.mkv"))), 4)

    def test_matching_preexisting_targets_are_reported_not_called_new(self):
        for relative in observer.EPISODES:
            target = self.dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((self.source / relative).read_bytes())
        self.two()
        self.assertIn("preexisting_targets=4", self.verify())

    def test_collision_never_passes_or_overwrites(self):
        target = self.dest / observer.EPISODES[0]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"existing different library file")
        self.two()
        with self.assertRaisesRegex(ValueError, "copy pipeline|deferred"):
            self.verify()
        self.assertEqual(target.read_bytes(), b"existing different library file")

    def test_preexisting_duplicate_under_another_name_is_detected(self):
        self.two()
        duplicate = self.dest / "tv/Elsewhere/duplicate.mkv"
        duplicate.parent.mkdir(parents=True)
        duplicate.write_bytes((self.source / observer.EPISODES[0]).read_bytes())
        with self.assertRaisesRegex(ValueError, "additional checksum"):
            self.verify()

    def test_missing_one_poll_is_not_a_pass(self):
        self.poll()
        with self.assertRaisesRegex(ValueError, "two completed"):
            self.verify()

    def test_dry_run_and_stale_receipt_are_not_a_pass(self):
        self.two()
        document = self.document()
        document["polls"][1]["dry_run"] = True
        with self.assertRaisesRegex(ValueError, "copy-enabled"):
            self.verify(document)
        document = self.document()
        document["process_stamp"] = ["old", "old"]
        with self.assertRaisesRegex(ValueError, "this running"):
            self.verify(document)

    def test_rewrite_after_poll_is_not_a_pass(self):
        self.two()
        target = self.dest / observer.EPISODES[0]
        target.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "after recorded poll"):
            self.verify()

    def test_second_copy_attempt_or_missing_ledger_cannot_pass(self):
        self.two()
        document = self.document()
        document["polls"][1]["copy_attempts"] = [observer.EPISODES[0]]
        with self.assertRaisesRegex(ValueError, "copy pipeline"):
            self.verify(document)
        with sqlite3.connect(self.db) as db:
            db.execute("DELETE FROM transferred")
        with self.assertRaisesRegex(ValueError, "checksum/ledger"):
            self.verify()

    def test_same_size_corrupt_target_behind_fast_path_is_not_a_pass(self):
        self.poll()
        target = self.dest / observer.EPISODES[0]
        target.write_bytes(b"x" * target.stat().st_size)
        self.poll()
        self.poll()
        self.assertEqual(self.document()["polls"][1]["copy_attempts"], [])
        with self.assertRaisesRegex(ValueError, "checksum/ledger"):
            self.verify()

    def test_live_packaging_preserves_volume_keys_and_cleanup_hold(self):
        text = packager.render()
        self.assertIn('PULLER_DRY_RUN: "0"', text)
        self.assertIn('CLEANUP_DRY_RUN: "1"', text)
        self.assertIn("uarm_paste_state_9302c91", text)
        self.assertIn("uarm_paste_source_9302c91", text)
        self.assertEqual((ROOT / "truenas/compose.paste-live-copy.yaml").read_text(), text)
        self.assertEqual((ROOT / "truenas/verify-voyager-command.sh").read_text(),
                         packager.verification_command("ix-puller-uarm-puller-1"))
        subprocess.run(["bash", "-n"], input=packager.verification_command("test"),
                       text=True, check=True, capture_output=True)
        self.assertNotIn("os.unlink", packager.verifier_program())
        self.assertNotIn("install_poll_observer", packager.verifier_program())

    def test_rendered_live_compose_preserves_verified_mounts_and_ledger(self):
        documents = []
        for name, text in (("dry", packager.base.render()), ("live", packager.render())):
            path = self.root / (name + ".yaml")
            path.write_text(text)
            result = subprocess.run(
                ["docker", "compose", "--env-file", "/dev/null", "-p", "uarm-voyager-render",
                 "-f", str(path), "config", "--format", "json"],
                text=True, capture_output=True, check=True)
            documents.append(json.loads(result.stdout))
        dry, live = documents
        self.assertEqual(dry["volumes"], live["volumes"])
        for service in ("state-init", "uarm-puller", "uarm-cleanup"):
            self.assertEqual(dry["services"][service]["volumes"],
                             live["services"][service]["volumes"])
            self.assertEqual(dry["services"][service]["user"], live["services"][service]["user"])
        self.assertEqual(live["services"]["uarm-puller"]["environment"]["PULLER_DRY_RUN"], "0")
        self.assertEqual(live["services"]["uarm-cleanup"]["environment"]["CLEANUP_DRY_RUN"], "1")
        self.assertEqual(live["services"]["uarm-cleanup"]["network_mode"], "none")
        compile(live["services"]["uarm-puller"]["command"][0], "<live-puller>", "exec")

    def test_symlink_duplicate_scope_is_not_a_pass(self):
        self.two()
        (self.dest / "tv/ambiguous").symlink_to(self.source / "tv", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink directories"):
            self.verify()

    @unittest.skipUnless(os.environ.get("UARM_TEST_PASTE_DOCKER") == "1",
                         "opt-in foreground container test")
    def test_actual_container_two_polls_and_verifier_on_disposable_mounts(self):
        self.dest.mkdir()
        # Execute two actual observed scans and the exact read-only verifier
        # inside one disposable PID-1 process (no wall-clock delay or live NAS).
        code = (packager.core() + packager.observer()
                + '\ninstall_poll_observer(globals())\n'
                  'scan_once("/source/released","/dest","/state/transfers.sqlite")\n'
                  'scan_once("/source/released","/dest","/state/transfers.sqlite")\n')
        code += packager.verifier_program()
        result = subprocess.run(
            ["sudo", "-n", "docker", "run", "--rm", "--network", "none", "--read-only",
             "--user", f"{os.getuid()}:{os.getgid()}",
             "-v", f"{self.source}:/source/released:ro",
             "-v", f"{self.dest}:/dest", "-v", f"{self.ledger}:/state",
             "python:3.12-alpine", "python3", "-u", "-c", code],
            text=True, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VOYAGER_COPY_PASS episodes=4", result.stdout)
        (ROOT / "state/voyager-copy-container.txt").write_text(result.stdout)
