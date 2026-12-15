"""Disposable checks of the GNU ln recovery sequence; no production paths."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class RecoveryGuideTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / 'state'
        state.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='recovery-guide-', dir=state)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.media = self.root / 'media'
        self.media.write_bytes(b'retained replacement')

    def link(self, source, target):
        return subprocess.run(['ln', '-T', '--', str(source), str(target)],
                              capture_output=True, text=True)

    def test_explicit_free_name_preserves_inode_and_replacement_digest(self):
        journal = self.root / 'request.json'
        journal.write_text(json.dumps({
            'sha256': hashlib.sha256(b'journaled original').hexdigest()}))
        saved = self.root / 'retained.mkv'
        self.assertEqual(self.link(self.media, saved).returncode, 0)
        for attribute in ('st_dev', 'st_ino', 'st_size'):
            self.assertEqual(getattr(self.media.stat(), attribute),
                             getattr(saved.stat(), attribute))
        digest = hashlib.sha256(saved.read_bytes()).hexdigest()
        self.assertEqual(digest, hashlib.sha256(self.media.read_bytes()).hexdigest())
        self.assertNotEqual(digest, json.loads(journal.read_text())['sha256'])
        # Journal-only preservation uses the same explicit-filename operation.
        saved_journal = self.root / 'saved.request.json'
        self.assertEqual(self.link(journal, saved_journal).returncode, 0)
        self.assertEqual(journal.stat().st_ino, saved_journal.stat().st_ino)
        self.assertEqual(journal.read_bytes(), saved_journal.read_bytes())

    def test_existing_file_directory_and_symlink_are_not_clobbered(self):
        public = self.root / 'public.mkv'
        public.write_bytes(b'new public replacement')
        directory = self.root / 'occupied-directory'
        directory.mkdir()
        symlink = self.root / 'occupied-symlink'
        symlink.symlink_to(public)
        for target in (public, directory, symlink):
            with self.subTest(target=target.name):
                self.assertNotEqual(self.link(self.media, target).returncode, 0)
                self.assertEqual(public.read_bytes(), b'new public replacement')
                self.assertEqual(self.media.read_bytes(), b'retained replacement')
                self.assertTrue(symlink.is_symlink())
                self.assertEqual(list(directory.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
