import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/uarm-released-cleanup.py'
spec = importlib.util.spec_from_file_location('released_cleanup', SCRIPT)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class ReleasedCleanupTests(unittest.TestCase):
    def setUp(self):
        state = ROOT / 'state'
        state.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='cleanup-test-', dir=state)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # The existing checkout ancestors are group writable. Do not chmod user
        # directories: simulate trusted ancestry ONLY above the disposable root.
        # Every fixture directory/file and every other validation remain real.
        ancestors = {(p.stat().st_dev, p.stat().st_ino) for p in self.root.parents}
        original_trusted = cleanup.trusted

        def fixture_trusted(info, directory=False):
            if directory and (info.st_dev, info.st_ino) in ancestors:
                return
            return original_trusted(info, directory)

        self.trust_patch = patch.object(cleanup, 'trusted', side_effect=fixture_trusted)
        self.trust_patch.start()
        self.addCleanup(self.trust_patch.stop)
        self.file = self.root / 'movies/2026-12-04/Title/Title.mkv'
        for directory in [self.root / 'movies', self.root / 'movies/2026-12-04',
                          self.file.parent]:
            directory.mkdir(mode=0o700)
        self.file.write_bytes(b'disposable media fixture\n')
        self.file.chmod(0o600)
        self.request = {
            'v': 1, 'relative_path': self.file.relative_to(self.root).as_posix(),
            'size': self.file.stat().st_size,
            'mtime_ns': self.file.stat().st_mtime_ns,
            'sha256': hashlib.sha256(self.file.read_bytes()).hexdigest(),
        }

    def delete(self, request=None):
        return cleanup.delete(cleanup.request_from(json.dumps(request or self.request)),
                              str(self.root))

    def test_success_and_retry_keep_directories_and_other_files(self):
        other = self.file.with_name('Other.mkv')
        other.write_bytes(b'keep')
        self.assertEqual(self.delete(), 'deleted')
        self.assertFalse(self.file.exists())
        self.assertEqual(self.delete(), 'already_missing')
        self.assertTrue(self.file.parent.is_dir())
        self.assertEqual(other.read_bytes(), b'keep')

    def test_each_category_and_undated_unicode_names(self):
        for category in sorted(cleanup.CATEGORIES):
            file = self.root / category / 'Ä Book.flac'
            file.parent.mkdir(mode=0o700, exist_ok=True)
            file.write_bytes(b'fixture')
            file.chmod(0o600)
            request = dict(self.request, relative_path=f'{category}/Ä Book.flac',
                           size=file.stat().st_size, mtime_ns=file.stat().st_mtime_ns,
                           sha256=hashlib.sha256(file.read_bytes()).hexdigest())
            self.assertEqual(self.delete(request), 'deleted')

    def test_missing_descendant(self):
        self.request['relative_path'] = 'music/missing/track.flac'
        self.assertEqual(self.delete(), 'already_missing')

    def test_mismatches_preserve_file(self):
        for key, value in [('size', 1), ('mtime_ns', 0), ('sha256', '0' * 64)]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.delete(dict(self.request, **{key: value}))
                self.assertTrue(self.file.exists())

    def test_invalid_paths(self):
        for path in ['', '/movies/file', 'movies', 'detained/file', 'tv/../file',
                     'movies//file', 'movies/./file', 'movies/.pending-x',
                     'movies/a/', 'movies/a\\b', 'movies/a\nb', 'movies/\x00']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                cleanup.request_from(json.dumps(dict(self.request, relative_path=path)))
        self.assertTrue(self.file.exists())

    def test_invalid_requests(self):
        for update in [{'v': True}, {'v': 2}, {'size': True}, {'size': -1},
                       {'size': 1.0}, {'mtime_ns': -1}, {'mtime_ns': False},
                       {'sha256': 'A' * 64}, {'sha256': 1}, {'extra': 1},
                       {'relative_path': 1}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                cleanup.request_from(json.dumps(dict(self.request, **update)))
        for raw in ['[]', '{}', 'null', '{"v":1,"v":1}', '{} {}', 'x' * 16385]:
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                cleanup.request_from(raw)

    def test_symlink_leaf_and_directory(self):
        outside = self.root / 'outside.mkv'
        self.file.rename(outside)
        self.file.symlink_to(outside)
        with self.assertRaises(OSError):
            self.delete()
        self.file.unlink()
        self.file.parent.rmdir()
        self.file.parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            self.delete()
        self.assertTrue(outside.exists())

    def test_symlink_root(self):
        link = self.root / 'root-link'
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            cleanup.delete(self.request, str(link))

    def test_special_files_and_hardlinks(self):
        self.file.unlink()
        os.mkfifo(self.file)
        with self.assertRaises(ValueError):
            self.delete()
        self.file.unlink()
        self.file.mkdir()
        with self.assertRaises(ValueError):
            self.delete()
        self.file.rmdir()
        self.file.write_bytes(b'fixture')
        self.file.chmod(0o600)
        os.link(self.file, self.file.with_name('hardlink'))
        with self.assertRaises(ValueError):
            self.delete()

    def test_writable_directories_and_file(self):
        for path in [self.root, self.file.parent, self.file]:
            previous = path.stat().st_mode
            path.chmod(previous | 0o020)
            try:
                with self.assertRaises(ValueError):
                    self.delete()
            finally:
                path.chmod(previous)

    def test_untrusted_owner(self):
        info = self.file.stat()
        attributes = {key: getattr(info, key) for key in
                      ['st_mode', 'st_uid']}
        attributes['st_uid'] = max(os.geteuid(), 0) + 100000
        from types import SimpleNamespace
        with self.assertRaises(ValueError):
            cleanup.trusted(SimpleNamespace(**attributes))

    def test_real_writable_ancestor_rejected(self):
        self.trust_patch.stop()
        writable = self.root / 'unsafe'
        writable.mkdir(mode=0o700)
        writable.chmod(0o770)
        with self.assertRaises(ValueError):
            cleanup.trusted(writable.stat(), directory=True)

    def mutate_during_read(self, action):
        original_read = os.read
        changed = False

        def read(fd, count):
            nonlocal changed
            data = original_read(fd, count)
            if not changed:
                changed = True
                action()
            return data

        with patch.object(cleanup.os, 'read', side_effect=read):
            with self.assertRaises((ValueError, OSError)):
                self.delete()

    def test_replace_during_hash_preserves_replacement(self):
        replacement = b'replacement must survive'

        def replace():
            self.file.unlink()
            self.file.write_bytes(replacement)

        self.mutate_during_read(replace)
        self.assertEqual(self.file.read_bytes(), replacement)

    def test_mutation_during_hash(self):
        self.mutate_during_read(lambda: self.file.write_bytes(b'changed'))
        self.assertTrue(self.file.exists())

    def test_ctime_detects_restored_size_and_mtime(self):
        before = self.file.stat()

        def mutate():
            self.file.write_bytes(b'x' * before.st_size)
            os.utime(self.file, ns=(before.st_atime_ns, before.st_mtime_ns))

        self.mutate_during_read(mutate)
        self.assertTrue(self.file.exists())

    def test_rename_directory_during_hash(self):
        renamed = self.file.parent.with_name('Renamed')
        self.mutate_during_read(lambda: self.file.parent.rename(renamed))
        self.assertTrue((renamed / self.file.name).exists())

    def test_fsync_failure_then_retry(self):
        with patch.object(cleanup.os, 'fsync', side_effect=OSError('fixture fsync failure')):
            with self.assertRaises(OSError):
                self.delete()
        self.assertTrue(self.file.exists())
        with self.assertRaisesRegex(ValueError, 'pending cleanup'):
            self.delete()

    def test_unlink_failure_preserves_file(self):
        with patch.object(cleanup.os, 'unlink', side_effect=PermissionError('fixture')):
            with self.assertRaises(PermissionError):
                self.delete()
        self.assertFalse(self.file.exists())
        self.assertEqual((self.root / cleanup.PENDING / 'media').read_bytes(),
                         b'disposable media fixture\n')
        with self.assertRaisesRegex(ValueError, 'pending cleanup'):
            self.delete()

    def test_public_replacement_at_final_unlink_survives(self):
        original_unlink = os.unlink
        replacement = b'never verified replacement'

        def replace_then_unlink(name, *, dir_fd=None):
            if name == 'media':
                self.file.write_bytes(replacement)
                self.file.chmod(0o600)
            return original_unlink(name, dir_fd=dir_fd)

        with patch.object(cleanup.os, 'unlink', side_effect=replace_then_unlink):
            self.assertEqual(self.delete(), 'deleted')
        self.assertEqual(self.file.read_bytes(), replacement)
        self.assertFalse((self.root / cleanup.PENDING).exists())
        # A retry cannot claim success for the new, unverified public file.
        with self.assertRaises(ValueError):
            self.delete()
        self.assertEqual(self.file.read_bytes(), replacement)

    def test_replacement_at_claim_retained_and_cli_reports_error(self):
        original_rename = os.rename
        replacement = self.file.with_name('replacement')
        replacement.write_bytes(b'unverified replacement must survive')
        replacement.chmod(0o600)
        original_delete = cleanup.delete

        def replace_then_claim(src, dst, **kwargs):
            os.replace(replacement, self.file)
            return original_rename(src, dst, **kwargs)

        from types import SimpleNamespace
        output = io.StringIO()
        with patch.object(cleanup.os, 'rename', side_effect=replace_then_claim), \
                patch.object(cleanup, 'delete',
                             side_effect=lambda r: original_delete(r, str(self.root))), \
                patch.object(cleanup.sys, 'stdin', SimpleNamespace(
                    buffer=io.BytesIO(json.dumps(self.request).encode()))), \
                patch.object(cleanup.sys, 'stdout', output), \
                patch.object(cleanup.sys, 'argv', [str(SCRIPT)]), \
                patch.dict(os.environ, SSH_ORIGINAL_COMMAND='delete-v1'):
            self.assertEqual(cleanup.main(), 1)
        self.assertEqual(json.loads(output.getvalue())['status'], 'error')
        self.assertEqual((self.root / cleanup.PENDING / 'media').read_bytes(),
                         b'unverified replacement must survive')
        self.assertTrue((self.root / cleanup.PENDING / 'request.json').is_file())
        # A missing public name with retained media must never be reported as
        # already_missing by a retry.
        with self.assertRaisesRegex(ValueError, 'pending cleanup'):
            self.delete()

    def test_helper_serialization_lock(self):
        with patch.object(cleanup.fcntl, 'flock', wraps=cleanup.fcntl.flock) as lock:
            self.assertEqual(self.delete(), 'deleted')
        self.assertEqual(lock.call_count, 1)
        self.assertEqual(lock.call_args.args[1], cleanup.fcntl.LOCK_EX)

    def test_command_rejection_is_json_and_nonzero(self):
        for command in ['', 'sh', 'delete-v1 extra', ' delete-v1']:
            result = subprocess.run(
                [sys.executable, '-I', str(SCRIPT)], input='{}', text=True,
                capture_output=True, env=dict(os.environ, SSH_ORIGINAL_COMMAND=command))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)['status'], 'error')
            self.assertEqual(result.stderr, '')

    def test_cli_malformed_and_oversized_request(self):
        for raw in ['{', 'x' * 16385]:
            result = subprocess.run(
                [sys.executable, '-I', str(SCRIPT)], input=raw, text=True,
                capture_output=True, env=dict(os.environ, SSH_ORIGINAL_COMMAND='delete-v1'))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)['status'], 'error')


if __name__ == '__main__':
    unittest.main()
