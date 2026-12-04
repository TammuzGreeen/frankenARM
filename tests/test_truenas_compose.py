"""Validate the rendered deployment, without starting Docker services."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ComposeTests(unittest.TestCase):
    def test_both_workers_see_same_library_and_cleanup_cannot_write_it(self):
        if not shutil.which("docker"):
            self.skipTest("Docker Compose CLI not installed")
        version = subprocess.run(["docker", "compose", "version"],
                                 capture_output=True, check=False)
        if version.returncode:
            self.skipTest("Docker Compose CLI not installed")
        result = subprocess.run(
            ["docker", "compose", "--env-file", "truenas/.env.example",
             "-f", "truenas/compose.yaml", "config", "--format", "json"],
            cwd=ROOT, capture_output=True, text=True, check=True)
        config = json.loads(result.stdout)
        puller = config["services"]["uarm-puller"]
        cleanup = config["services"]["uarm-cleanup"]
        pull_volumes = {v["target"]: v for v in puller["volumes"]}
        clean_volumes = {v["target"]: v for v in cleanup["volumes"]}
        for category in ("movies", "tv", "music", "audiobooks"):
            target = "/dest/" + category
            self.assertEqual(pull_volumes[target]["source"], clean_volumes[target]["source"])
            self.assertTrue(clean_volumes[target]["read_only"])
            self.assertFalse(pull_volumes[target].get("read_only", False))
            self.assertFalse(pull_volumes[target]["bind"]["create_host_path"])
            self.assertFalse(clean_volumes[target]["bind"]["create_host_path"])
        self.assertEqual(pull_volumes["/state"]["source"], clean_volumes["/state"]["source"])
        self.assertTrue(pull_volumes["/source/released"]["read_only"])
        self.assertNotIn("/source/released", clean_volumes)
        self.assertEqual(puller["network_mode"], "none")
        self.assertEqual(cleanup["network_mode"], "none")
        self.assertNotIn("/ssh", clean_volumes)
        self.assertEqual(puller["user"], cleanup["user"])
        self.assertEqual(puller["group_add"], cleanup["group_add"])
        self.assertEqual(puller["environment"]["PULLER_DRY_RUN"], "1")
        self.assertEqual(cleanup["environment"]["CLEANUP_DRY_RUN"], "1")


if __name__ == "__main__":
    unittest.main()
