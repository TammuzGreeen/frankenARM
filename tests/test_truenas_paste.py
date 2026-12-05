"""Standalone-paste checks; optional real Docker startup uses disposable binds."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "make_paste_compose", ROOT / "truenas/make_paste_compose.py")
generator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generator)


class PasteTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="paste-", dir=state)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "empty-project"
        self.project.mkdir()
        self.compose = self.project / "compose.yaml"
        self.compose.write_text(generator.render(), encoding="utf-8")
        # No .env file and no inherited interpolation from the old stack.
        self.env = {k: v for k, v in os.environ.items()
                    if k not in {*generator.HOST_DEFAULTS, "UARM_NFS_EXPORT",
                                 "RUN_UID", "RUN_GID", "EXTRA_GID",
                                 "PULLER_DRY_RUN", "CLEANUP_DRY_RUN"}}

    def config(self, env=None):
        if not shutil.which("docker"):
            self.skipTest("Docker Compose CLI not installed")
        result = subprocess.run(
            ["docker", "compose", "--env-file", "/dev/null", "-f",
             str(self.compose), "config", "--format", "json"],
            cwd=self.project, env=env or self.env, text=True,
            capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_generated_artifact_is_current(self):
        self.assertEqual((ROOT / "truenas/compose.paste-dry-run.yaml").read_text(),
                         generator.render())

    def test_empty_project_needs_no_build_or_companion_files(self):
        config = self.config()
        self.assertEqual(list(self.project.iterdir()), [self.compose])
        for service in config["services"].values():
            self.assertNotIn("build", service)
            self.assertEqual(service["image"], "python:3.12-alpine")
            self.assertEqual(service["network_mode"], "none")
            for mount in service.get("volumes", []):
                if mount["type"] == "bind":
                    self.assertTrue(mount["source"].startswith("/mnt/niffler/"))
        for service, filename in (("uarm-puller", "uarm_pull_client.py"),
                                  ("uarm-cleanup", "uarm_cleanup_client.py")):
            definition = config["services"][service]
            self.assertEqual(definition["entrypoint"], ["python3", "-u", "-c"])
            # Compose config preserves its escaped dollars; the container gets
            # single dollars (including regex end anchors).
            program = definition["command"][0].replace("$$", "$")
            _banner, embedded = program.split("\n", 1)
            self.assertEqual(hashlib.sha256(embedded.encode()).hexdigest(),
                             generator.REVIEWED[filename])
            compile(program, f"<{service}-inline>", "exec")
        self.assertEqual(config["services"]["uarm-cleanup"]["command"][1:],
                         ["--db", "/state/transfers.sqlite"])

    def test_old_environment_cannot_disable_first_dry_run(self):
        env = dict(self.env, PULLER_DRY_RUN="0", CLEANUP_DRY_RUN="0",
                   UARM_NFS_EXPORT="/srv/arm-vision/beta/released", MOVIES_DIR="/wrong")
        config = self.config(env)
        self.assertEqual(config["services"]["uarm-puller"]["environment"]["PULLER_DRY_RUN"], "1")
        self.assertEqual(config["services"]["uarm-cleanup"]["environment"]["CLEANUP_DRY_RUN"], "1")
        self.assertNotIn("puller_state", config["volumes"])
        self.assertNotIn("released_source", config["volumes"])
        self.assertEqual(config["volumes"]["uarm_paste_source_9302c91"]["driver_opts"]["device"],
                         ":/srv/uarm/released")
        self.assertIn(generator.HOST_DEFAULTS["MOVIES_DIR"],
                      [v["source"] for v in config["services"]["uarm-puller"]["volumes"]])

    @unittest.skipUnless(os.environ.get("UARM_TEST_PASTE_DOCKER") == "1",
                         "opt-in real container startup (sudo -n docker)")
    def test_actual_startup_from_single_file_with_disposable_bind_source(self):
        # No NFS mount/export is configured or touched by this local smoke test.
        # Only replace the NFS driver's source with an isolated bind volume.
        source = self.root / "released"
        for category in ("movies", "tv", "music", "audiobooks"):
            (source / category).mkdir(parents=True)
            dest = self.root / ("dest-" + category)
            dest.mkdir()
            self.env[category.upper() + "_DIR"] = str(dest)
        media = source / "movies/Fixture/Fixture.mkv"
        media.parent.mkdir()
        payload = b"disposable standalone paste fixture\n"
        media.write_bytes(payload)
        os.utime(media, (time.time() - 3600, time.time() - 3600))
        text = self.compose.read_text()
        old_driver = (
            '      type: nfs\n'
            '      o: *nfs-options\n'
            '      device: *nfs-export')
        self.assertIn(old_driver, text)
        text = text.replace(
            old_driver, f'      type: none\n      o: bind\n      device: "{source}"')
        self.env.update(RUN_UID=str(os.getuid()), RUN_GID=str(os.getgid()),
                        EXTRA_GID=str(os.getgid()))
        # Substitute ONLY the host-settings anchors for disposable test paths.
        # Production inline code and service commands are unchanged.
        for key, default in generator.HOST_DEFAULTS.items():
            if key in self.env:
                text = text.replace('"' + default + '"', '"' + self.env[key] + '"')
        text = text.replace('&app-user "568:568"',
                            f'&app-user "{os.getuid()}:{os.getgid()}"')
        text = text.replace('&extra-group "950"', f'&extra-group "{os.getgid()}"')
        self.compose.write_text(text)
        project = "uarm-aila281-paste-" + uuid.uuid4().hex[:12]
        command = ["sudo", "-n", "docker", "compose", "--env-file", "/dev/null",
                   "-p", project, "-f", str(self.compose)]

        def compose(*args, check=True):
            return subprocess.run(command + list(args), cwd=self.project,
                                  env=self.env, capture_output=True, text=True,
                                  timeout=120, check=check)

        try:
            # --no-build proves there is no local image build dependency.
            up = compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "30")
            logs = compose("logs", "--no-color").stdout
            self.assertIn("reviewed 9302c91 dry-run starting", logs)
            # Execute exactly the embedded command once, foreground, rather than
            # waiting/polling a long-running loop for the first candidate line.
            once = compose("run", "--rm", "--no-deps", "uarm-puller",
                           self.config(self.env)["services"]["uarm-puller"]["command"][0],
                           "--once")
            self.assertIn("DRY-RUN movies/Fixture/Fixture.mkv", once.stdout)
            self.assertEqual(media.read_bytes(), payload)
            self.assertEqual(list((self.root / "dest-movies").rglob("*.mkv")), [])
            self.assertEqual(list(self.project.iterdir()), [self.compose])
            evidence = ROOT / "state/paste-container-smoke.txt"
            evidence.write_text(
                "Disposable binds substituted for NFS; no build or live NAS.\n"
                + up.stdout + up.stderr + logs + once.stdout + once.stderr)
        except subprocess.CalledProcessError as error:
            self.fail(f"container smoke failed:\n{error.stdout}\n{error.stderr}")
        finally:
            # Only this randomly named test project's own containers/volumes.
            compose("down", "--volumes", "--remove-orphans")
