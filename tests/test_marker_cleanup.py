"""Marker cleanup: NAS-side marker writer (embedded in the paste YAML) + UARM timer job.

Disposable files under the ignored state/ directory only. No NFS, NAS or systemd.
"""
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MARKERS = ROOT / "deploy/cleanup-markers"
spec = importlib.util.spec_from_file_location("marker_cleanup", ROOT / "scripts/uarm-marker-cleanup.py")
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)

PAYLOAD = b"disposable released media fixture\n"
REL = "movies/2026-12-05/Die Odyssee/Die Odyssee.mkv"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
T0 = 1_800_000_000.0


def marker_doc(relative_path=REL, size=len(PAYLOAD), sha256=DIGEST):
    return {"v": 1, "relative_path": relative_path, "size": size, "sha256": sha256}


class JobBase(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="marker-cleanup-", dir=state)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        ancestors = {(p.stat().st_dev, p.stat().st_ino) for p in self.root.parents}
        original = job.trusted

        def fixture_trusted(info, directory=False):
            if directory and (info.st_dev, info.st_ino) in ancestors:
                return
            return original(info, directory)

        patcher = mock.patch.object(job, "trusted", side_effect=fixture_trusted)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.released = self.root / "released"
        self.source = self.released / REL
        for d in (self.released, self.released / "movies", self.released / "movies/2026-12-05",
                  self.source.parent):
            d.mkdir(mode=0o700, exist_ok=True)
        self.source.write_bytes(PAYLOAD)
        self.source.chmod(0o644)
        self.markers = self.root / "markers"
        self.markers.mkdir()
        self.db = str(self.root / "state" / "markers.sqlite")
        self.enable = self.root / "delete-enabled"
        self.lines = []

    def put(self, doc=None, name=None, raw=None):
        doc = doc or marker_doc()
        name = name or hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:40] + ".json"
        (self.markers / name).write_bytes(raw if raw is not None else json.dumps(doc).encode())
        return name

    def run_job(self, now):
        return job.run(str(self.markers), str(self.released), self.db, str(self.enable),
                       now=now, log=self.lines.append)

    def switch(self, on):
        self.enable.write_text("1\n" if on else "0\n")

    def status(self):
        with sqlite3.connect(self.db) as db:
            return db.execute("SELECT relative_path, status, detail FROM markers").fetchall()

    def assertRetained(self):
        self.assertEqual(self.source.read_bytes(), PAYLOAD)


class MarkerCleanupTests(JobBase):
    def test_delay_hash_and_delete(self):
        self.switch(True)
        name = self.put()
        self.assertEqual(self.run_job(T0)[name], "waiting")
        self.assertEqual(self.run_job(T0 + 7199)[name], "waiting")
        self.assertRetained()
        self.assertEqual(self.run_job(T0 + 7200)[name], "deleted")
        self.assertFalse(self.source.exists())
        self.assertTrue(self.source.parent.is_dir(), "directories stay")
        self.assertEqual(self.run_job(T0 + 7300)[name], "deleted")   # terminal, no retry
        self.assertTrue((self.markers / name).exists(), "markers are not removed")

    def test_default_is_dry_run(self):
        name = self.put()                                  # no switch file at all
        self.run_job(T0)
        self.assertEqual(self.run_job(T0 + 7200)[name], "dry_run")
        self.assertRetained()
        self.switch(False)
        self.assertEqual(self.run_job(T0 + 7300)[name], "dry_run")
        self.assertRetained()

    def test_delay_uses_local_first_seen_not_marker_mtime(self):
        self.switch(True)
        name = self.put()
        os.utime(self.markers / name, (1, 1))              # NAS-side timestamp ancient
        self.assertEqual(self.run_job(T0)[name], "waiting")
        self.assertEqual(self.run_job(T0 + 100)[name], "waiting")
        self.assertRetained()

    def test_hash_mismatch_keeps_source(self):
        self.switch(True)
        self.put()
        self.run_job(T0)
        self.source.write_bytes(b"X" * len(PAYLOAD))
        self.source.chmod(0o644)
        name = next(iter(self.run_job(T0 + 7200)))
        self.assertEqual(self.status()[0][1:], ("retained", "source_hash_mismatch"))
        self.assertEqual(self.source.read_bytes(), b"X" * len(PAYLOAD))

    def test_size_mismatch_and_hardlinked_source_keep_source(self):
        self.switch(True)
        self.put(marker_doc(size=len(PAYLOAD) + 1))
        self.run_job(T0)
        self.run_job(T0 + 7200)
        self.assertEqual(self.status()[0][2], "source_size_mismatch")
        os.link(self.source, self.source.with_name("other.mkv"))
        self.put(marker_doc())
        self.run_job(T0 + 7300)
        self.run_job(T0 + 14600)
        self.assertIn("source_not_single_regular", [row[2] for row in self.status()])
        self.assertRetained()

    def test_forged_or_foreign_paths_are_refused(self):
        self.switch(True)
        outside = self.root / "outside.mkv"
        outside.write_bytes(PAYLOAD)
        for number, path in enumerate([
                "../outside.mkv", "movies/../../outside.mkv", "/etc/passwd",
                "movies/.hidden/x.mkv", "evil/2026/x.mkv", "movies", "movies//x.mkv",
                "movies/a\\b.mkv", "tv/x\n.mkv"]):
            self.put(marker_doc(relative_path=path), name=f"{number:040x}.json")
        results = self.run_job(T0)
        self.assertTrue(all(v.startswith("refused:") for v in results.values()), results)
        self.run_job(T0 + 7200)
        self.assertEqual(outside.read_bytes(), PAYLOAD)
        self.assertRetained()

    def test_symlinked_source_or_directory_is_not_followed(self):
        self.switch(True)
        real = self.root / "real.mkv"
        real.write_bytes(PAYLOAD)
        self.source.unlink()
        self.source.symlink_to(real)
        self.put()
        self.run_job(T0)
        self.run_job(T0 + 7200)
        self.assertEqual(real.read_bytes(), PAYLOAD)
        self.assertTrue(self.source.is_symlink())
        self.assertNotEqual(self.status()[0][1], "deleted")
        # symlinked directory component pointing outside the released tree
        shutil.rmtree(self.released / "tv", ignore_errors=True)
        outside_dir = self.root / "elsewhere"
        outside_dir.mkdir()
        (outside_dir / "x.mkv").write_bytes(PAYLOAD)
        (self.released / "tv").symlink_to(outside_dir)
        self.put(marker_doc(relative_path="tv/x.mkv"))
        self.run_job(T0 + 8000)
        self.run_job(T0 + 20000)
        self.assertEqual((outside_dir / "x.mkv").read_bytes(), PAYLOAD)

    def test_invalid_marker_files_are_refused(self):
        self.switch(True)
        self.put(raw=b"not json", name="a" * 40 + ".json")
        self.put(raw=json.dumps(dict(marker_doc(), extra=1)).encode(), name="b" * 40 + ".json")
        self.put(raw=b'{"v":1,"v":1,"relative_path":"x","size":1,"sha256":"' + b"0" * 64 + b'"}',
                 name="c" * 40 + ".json")
        self.put(raw=b"{" + b" " * 5000 + b"}", name="d" * 40 + ".json")
        self.put(marker_doc(), name="wrong-name.json")
        (self.markers / ("e" * 40 + ".json")).symlink_to(self.source)
        self.put(raw=json.dumps(marker_doc(sha256="G" * 64)).encode(), name="f" * 40 + ".json")
        results = self.run_job(T0)
        self.assertEqual(len(results), 7)
        self.assertTrue(all(v.startswith("refused:") for v in results.values()), results)
        self.run_job(T0 + 7200)
        self.assertRetained()
        self.assertEqual(self.status(), [])

    def test_interrupted_delete_retains_bytes_and_blocks_retry(self):
        self.switch(True)
        name = self.put()
        self.run_job(T0)
        real_unlink = os.unlink

        def crash(path, *a, **k):
            if path == "media":
                raise OSError("simulated crash")
            return real_unlink(path, *a, **k)

        with mock.patch.object(job.os, "unlink", side_effect=crash):
            self.assertEqual(self.run_job(T0 + 7200)[name], "retained")
        retained = self.released / ".cleanup-pending" / "media"
        self.assertEqual(retained.read_bytes(), PAYLOAD)
        self.assertEqual(self.status()[0][1], "retained")
        self.assertEqual(self.run_job(T0 + 8000)[name], "retained")      # pending blocks retry
        self.assertIn("pending", self.status()[0][2])
        self.assertEqual(retained.read_bytes(), PAYLOAD)

    def test_duplicate_markers_delete_once_and_stale_marker_is_harmless(self):
        self.switch(True)
        a = self.put(marker_doc(), name="1" * 40 + ".json")
        b = self.put(marker_doc(), name="2" * 40 + ".json")
        stale = self.put(marker_doc(sha256="0" * 64), name="3" * 40 + ".json")
        self.run_job(T0)
        results = self.run_job(T0 + 7200)
        self.assertEqual((results[a], results[b]), ("deleted", "deleted"))
        self.assertEqual(results[stale], "already_missing")
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM markers").fetchone()[0], 2,
                             "identical markers share one record")
        self.assertFalse(self.source.exists())

    def test_stale_marker_alone_never_deletes_a_different_file(self):
        self.switch(True)
        self.put(marker_doc(sha256="0" * 64))
        self.run_job(T0)
        self.run_job(T0 + 7200)
        self.assertRetained()

    def count_hashes(self):
        calls = []
        real = hashlib.sha256

        def counting(*a, **k):
            calls.append(1)
            return real(*a, **k)
        return calls, mock.patch.object(job.hashlib, "sha256", side_effect=counting)

    def test_unchanged_source_is_hashed_only_once_in_dry_run(self):
        self.put()
        self.run_job(T0)
        calls, patch = self.count_hashes()
        with patch:
            for offset in (7200, 7800, 8400):
                self.assertEqual(next(iter(self.run_job(T0 + offset).values())), "dry_run")
        self.assertEqual(len(calls), 1)
        # a changed identity (new mtime) forces one fresh hash
        os.utime(self.source, (1_700_000_000, 1_700_000_000))
        with patch:
            self.run_job(T0 + 9000)
        self.assertEqual(len(calls), 2)

    def test_hash_mismatch_is_cached_too_and_changed_source_is_rechecked(self):
        self.put(marker_doc(sha256="0" * 64))
        self.run_job(T0)
        calls, patch = self.count_hashes()
        with patch:
            for offset in (7200, 7800, 8400):
                self.run_job(T0 + offset)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.status()[0][2], "source_hash_mismatch")
        self.assertRetained()

    def test_enabled_deletion_reads_only_inside_the_primitive(self):
        self.switch(True)
        self.put()
        self.run_job(T0)
        calls, patch = self.count_hashes()
        with patch:
            self.assertEqual(next(iter(self.run_job(T0 + 7200).values())), "deleted")
        self.assertEqual(len(calls), 2, "delete() verifies twice; no extra pass before it")

    def test_enabled_mismatch_is_cached_after_first_attempt(self):
        self.switch(True)
        self.put(marker_doc(sha256="0" * 64))
        self.run_job(T0)
        calls, patch = self.count_hashes()
        with patch:
            for offset in (7200, 7800, 8400):
                self.run_job(T0 + offset)
        self.assertEqual(len(calls), 1)
        self.assertRetained()

    def test_old_database_without_cache_columns_is_migrated(self):
        os.makedirs(os.path.dirname(self.db))
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE markers (relative_path TEXT NOT NULL, size INTEGER NOT NULL,
                sha256 TEXT NOT NULL, first_seen REAL NOT NULL, status TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '', updated REAL NOT NULL,
                PRIMARY KEY (relative_path, size, sha256))""")
        self.put()
        self.run_job(T0)
        self.assertEqual(self.run_job(T0 + 7200)[next(iter(self.markers.iterdir())).name], "dry_run")

    def test_missing_marker_directory_is_harmless(self):
        shutil.rmtree(self.markers)
        self.assertEqual(self.run_job(T0), {})
        self.assertRetained()


# ---- marker writer embedded in the NAS puller ---------------------------------------
def embedded_namespace():
    """Execute the embedded puller code (without main) from the rendered paste YAML."""
    yaml_file = MARKERS / "compose.paste-markers.yaml"
    done = subprocess.run(["docker", "compose", "-f", str(yaml_file), "config", "--format", "json"],
                          capture_output=True, text=True, check=True)
    code = json.loads(done.stdout)["services"]["uarm-puller"]["command"][0].replace("$$", "$")
    cut = code.index("install_marker_writer(globals())\ninstall_poll_observer") if \
        "install_marker_writer(globals())\ninstall_poll_observer" in code else code.rindex(
            "install_marker_writer(globals())")
    namespace = {"__name__": "embedded_puller"}
    exec(compile(code[:cut], "embedded-puller", "exec"), namespace)
    namespace["install_marker_writer"] = namespace["install_marker_writer"]
    return namespace, code


@unittest.skipUnless(shutil.which("docker") and (MARKERS / "compose.paste-markers.yaml").exists(),
                     "docker compose CLI or built YAML unavailable")
class MarkerWriterTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="marker-writer-", dir=state)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.source_root, self.dest_root = root / "released", root / "nas"
        self.markers, self.db = root / "markers", str(root / "state" / "transfers.sqlite")
        self.markers.mkdir()
        self.source = self.source_root / REL
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(PAYLOAD)
        os.utime(self.source, (T0 - 9999, T0 - 9999))
        self.ns, _ = embedded_namespace()
        self.ns["install_marker_writer"]  # defined by the embedded block
        os.environ["UARM_MARKER_DIR"] = str(self.markers)
        self.addCleanup(os.environ.pop, "UARM_MARKER_DIR", None)
        self.ns["install_marker_writer"](self.ns)
        self.target = self.dest_root / REL

    def scan(self, **kw):
        with mock.patch("builtins.print"):
            return self.ns["scan_once"](str(self.source_root), str(self.dest_root), self.db,
                                        min_age_seconds=0, now=T0, **kw)

    def markers_written(self):
        return sorted(p for p in self.markers.iterdir())

    def test_marker_after_verified_copy_and_no_rewrite(self):
        self.scan()
        files = self.markers_written()
        self.assertEqual(len(files), 1)
        self.assertEqual(json.loads(files[0].read_text()), marker_doc())
        self.assertEqual(self.target.read_bytes(), PAYLOAD)
        before = files[0].stat().st_mtime_ns
        self.scan()
        self.assertEqual(self.markers_written(), files)
        self.assertEqual(files[0].stat().st_mtime_ns, before)
        self.assertEqual([p for p in self.markers.iterdir() if p.name.startswith(".")], [])
        # the UARM job accepts exactly this marker
        self.assertEqual(job.read_marker(os.open(self.markers, job.DIRECTORY), files[0].name),
                         marker_doc())

    def test_marker_for_already_present_identical_copy(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(PAYLOAD)
        self.scan()
        self.assertEqual(len(self.markers_written()), 1)

    def test_no_marker_on_conflicting_destination(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"different bytes")
        self.scan()
        self.assertEqual(self.markers_written(), [])

    def test_no_marker_when_nas_copy_changes_after_ledger(self):
        self.scan()
        for p in self.markers.iterdir():
            p.unlink()
        self.target.write_bytes(b"X" * len(PAYLOAD))          # same size, other bytes
        self.scan()
        self.assertEqual(self.markers_written(), [])

    def test_no_marker_in_dry_run_and_missing_dir_is_harmless(self):
        self.scan(dry_run=True)
        self.assertEqual(self.markers_written(), [])
        shutil.rmtree(self.markers)
        self.scan()      # must not raise


def full_embedded_namespace():
    """Run the complete embedded program up to (not including) main()."""
    _ns, code = embedded_namespace()
    cut = code.rindex("raise SystemExit(main())")
    namespace = {"__name__": "embedded_full"}
    exec(compile(code[:cut], "embedded-full", "exec"), namespace)
    return namespace


@unittest.skipUnless(shutil.which("docker") and (MARKERS / "compose.paste-markers.yaml").exists(),
                     "docker compose CLI or built YAML unavailable")
class PollLineTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="poll-line-", dir=state)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.markers = self.root / "markers"
        self.markers.mkdir()
        os.environ["UARM_MARKER_DIR"] = str(self.markers)
        self.addCleanup(os.environ.pop, "UARM_MARKER_DIR", None)
        self.ns = full_embedded_namespace()
        self.source, self.dest = self.root / "released", self.root / "nas"

    def poll(self):
        lines = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: lines.append(" ".join(map(str, a)))):
            self.ns["scan_once"](str(self.source), str(self.dest), str(self.root / "s" / "t.sqlite"),
                                 min_age_seconds=0, now=T0)
        return [line for line in lines if line.startswith("POLL ")], lines

    def test_poll_line_with_empty_released_tree(self):
        self.source.mkdir()
        polls, lines = self.poll()
        self.assertEqual(polls, ["POLL sequence=1 copied=0 markers_written=0 dry_run=0"])
        polls, _ = self.poll()
        self.assertEqual(polls, ["POLL sequence=2 copied=0 markers_written=0 dry_run=0"])
        self.assertFalse([l for l in lines if "UNVERIFIABLE" in l])

    def test_poll_line_without_released_directory_at_all(self):
        polls, lines = self.poll()
        self.assertEqual(len(polls), 1)

    def test_poll_line_counts_copy_and_marker_then_goes_quiet(self):
        source = self.source / REL
        source.parent.mkdir(parents=True)
        source.write_bytes(PAYLOAD)
        os.utime(source, (T0 - 9999, T0 - 9999))
        polls, _ = self.poll()
        self.assertEqual(polls, ["POLL sequence=1 copied=1 markers_written=1 dry_run=0"])
        polls, _ = self.poll()
        self.assertEqual(polls, ["POLL sequence=2 copied=0 markers_written=0 dry_run=0"])
        self.assertEqual(len(list(self.markers.iterdir())), 1)
        source.unlink()                                        # source cleaned up by UARM
        polls, lines = self.poll()
        self.assertEqual(polls, ["POLL sequence=3 copied=0 markers_written=0 dry_run=0"])
        self.assertFalse([l for l in lines if "UNVERIFIABLE" in l])

    def test_yaml_has_no_voyager_observer(self):
        text = (MARKERS / "compose.paste-markers.yaml").read_text()
        for needle in ("install_poll_observer", "EPISODES", "voyager-copy-polls", "VOYAGER_POLL",
                       "VOYAGER_UNVERIFIABLE", "CORE_SHA256"):
            self.assertNotIn(needle, text)


@unittest.skipUnless(shutil.which("docker"), "docker compose CLI unavailable")
class MarkerYamlTests(unittest.TestCase):
    def render(self, path):
        done = subprocess.run(["docker", "compose", "-f", str(path), "config", "--format", "json"],
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def test_no_cleanup_service_and_rest_unchanged(self):
        live_path = MARKERS / "compose.paste-live-copy.yaml"
        built = self.render(MARKERS / "compose.paste-markers.yaml")
        live = self.render(live_path)
        self.assertEqual(set(built["services"]), {"state-init", "uarm-puller"})
        self.assertEqual(built["services"]["state-init"], live["services"]["state-init"])
        puller, base = built["services"]["uarm-puller"], live["services"]["uarm-puller"]
        for key in ("image", "user", "group_add", "network_mode", "read_only", "restart", "tmpfs"):
            self.assertEqual(puller[key], base[key], key)
        self.assertEqual(puller["network_mode"], "none")
        self.assertEqual(set(built["volumes"]) - set(live["volumes"]), {"uarm_paste_markers"})
        for name in live["volumes"]:
            self.assertEqual(built["volumes"][name], live["volumes"][name], name)
        self.assertEqual(set(v["target"] for v in puller["volumes"])
                         - set(v["target"] for v in base["volumes"]), {"/markers"})
        text, live_text = (MARKERS / "compose.paste-markers.yaml").read_text(), live_path.read_text()
        start, end = live_text.index("x-host-settings:"), live_text.index("services:\n")
        self.assertIn(live_text[start:end], text, "x-host-settings must be byte-identical")
        self.assertNotIn("uarm-cleanup:", text.replace("uarm-cleanup: ", ""))
        self.assertNotIn("PrivateTmp", (MARKERS / "uarm-marker-cleanup.service").read_text())


if __name__ == "__main__":
    unittest.main()
