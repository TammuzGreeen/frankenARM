"""Rendered paste-ready cleanup YAML vs the live-copy YAML (no containers started)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = Path(os.environ.get("UARM_LIVE_COPY_YAML", ROOT / "truenas" / "compose.paste-live-copy.yaml"))
BUILT = ROOT / "truenas" / "compose.paste-cleanup.yaml"


def render(path):
    done = subprocess.run(["docker", "compose", "-f", str(path), "config", "--format", "json"],
                          capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


@unittest.skipUnless(shutil.which("docker") and LIVE.exists() and BUILT.exists(),
                     "docker compose CLI or YAML files unavailable")
class PasteYamlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.live, cls.new = render(LIVE), render(BUILT)

    def test_unchanged_parts_are_identical(self):
        for service in ("state-init", "uarm-puller"):
            self.assertEqual(self.live["services"][service], self.new["services"][service])
        self.assertEqual(self.live["volumes"]["uarm_paste_source_9302c91"],
                         self.new["volumes"]["uarm_paste_source_9302c91"])
        self.assertEqual(self.live["volumes"]["uarm_paste_state_9302c91"],
                         self.new["volumes"]["uarm_paste_state_9302c91"])
        self.assertEqual(self.new["services"]["uarm-puller"]["network_mode"], "none")
        text, live_text = BUILT.read_text(), LIVE.read_text()
        start = live_text.index("x-host-settings:")
        end = live_text.index("services:\n")
        self.assertIn(live_text[start:end], text, "x-host-settings must be byte-identical")

    def test_deletion_flag_is_off_and_export_read_only(self):
        cleanup = self.new["services"]["uarm-cleanup"]
        self.assertEqual(cleanup["environment"]["CLEANUP_ENABLE_DELETE"], "0")
        self.assertNotIn("CLEANUP_DRY_RUN", cleanup["environment"])
        self.assertIn("o: addr=192.168.9.119,nfsvers=4,ro,hard".replace("o: ", ""),
                      self.new["volumes"]["uarm_paste_source_9302c91"]["driver_opts"]["o"])
        self.assertNotIn("/source/released", {v["target"] for v in cleanup["volumes"]})

    def test_cleanup_mounts(self):
        volumes = {v["target"]: v for v in self.new["services"]["uarm-cleanup"]["volumes"]}
        for target in ("/dest/movies", "/dest/tv", "/dest/music", "/dest/audiobooks",
                       "/snap/xeno", "/snap/music", "/snap/audiobooks", "/ssh", "/tools"):
            self.assertTrue(volumes[target]["read_only"], target)
            self.assertFalse(volumes[target].get("bind", {}).get("create_host_path", False))
        self.assertNotIn("read_only", volumes["/spool"])
        self.assertNotEqual(self.new["services"]["uarm-cleanup"].get("network_mode"), "host")

    def test_embedded_client_equals_repo_client_and_compiles(self):
        command = self.new["services"]["uarm-cleanup"]["command"]
        code = command[0]
        body = (ROOT / "truenas/uarm_cleanup_client.py").read_text()
        # `docker compose config` renders a literal "$" as "$$".
        self.assertIn(body.strip(), code.replace("$$", "$"))
        compile(code.replace("$$", "$"), "embedded-cleanup", "exec")
        self.assertEqual(command[1:], ["--db", "/state/transfers.sqlite"])


if __name__ == "__main__":
    unittest.main()
