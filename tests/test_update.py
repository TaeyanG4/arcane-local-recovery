"""Local update transactions against disposable files, never player saves."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from arcane import update


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root/'updates/test-release'
        self.pending = self.root/'updates/pending.json'
        self.files = {'runtime/ArcaneLocal.exe': (b'old-client', b'new-client'),
                      'arcane/example.py': (b'old-source', b'new-source'),
                      'tests/test_new.py': (None, b'new-test')}
        self.prepare()
        (self.root/'saves').mkdir()
        (self.root/'saves/arcane.sqlite3').write_bytes(b'untouched sentinel')

    def prepare(self):
        rows = []
        for name, (old, new) in self.files.items():
            if old is not None:
                target = self.root/name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(old)
            payload = self.bundle/'payload'/name
            payload.parent.mkdir(parents=True, exist_ok=True)
            payload.write_bytes(new)
            rows.append(dict(path=name, before=None if old is None else update.digest(old),
                             after=update.digest(new)))
        self.manifest = dict(version=1, bundle='test-release', files=rows)
        update.write_json(self.pending, self.manifest)

    def assert_old(self):
        for name, (old, _) in self.files.items():
            target = self.root/name
            self.assertEqual(target.read_bytes() if target.exists() else None, old)
        self.assertEqual((self.root/'saves/arcane.sqlite3').read_bytes(), b'untouched sentinel')

    def test_apply_backup_and_noop_second_start(self):
        self.assertTrue(update.apply_pending(self.root))
        self.assertFalse(self.pending.exists())
        for name, (old, new) in self.files.items():
            self.assertEqual((self.root/name).read_bytes(), new)
            if old is not None:
                self.assertEqual((self.bundle/'backup'/name).read_bytes(), old)
        self.assertFalse(update.apply_pending(self.root))
        self.assertEqual((self.root/'saves/arcane.sqlite3').read_bytes(), b'untouched sentinel')

    def test_payload_tamper_or_changed_install_refuses_before_write(self):
        payload = self.bundle/'payload/arcane/example.py'
        payload.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'payload changed'):
            update.apply_pending(self.root)
        self.assert_old()
        payload.write_bytes(b'new-source')
        target = self.root/'arcane/example.py'
        target.write_bytes(b'user edit')
        with self.assertRaisesRegex(ValueError, 'Installed file changed'):
            update.apply_pending(self.root)
        self.assertEqual(target.read_bytes(), b'user edit')
        self.assertEqual((self.root/'runtime/ArcaneLocal.exe').read_bytes(), b'old-client')

    def test_partial_install_rolls_back_and_can_retry(self):
        real = update.replace_bytes
        target = self.root/'arcane/example.py'
        def fail(path, data):
            if path == target and data == b'new-source':
                raise OSError('injected full disk')
            return real(path, data)
        with patch.object(update, 'replace_bytes', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'full disk'):
                update.apply_pending(self.root)
        self.assert_old()
        self.assertEqual(json.loads((self.bundle/'transaction.json').read_text())['status'], 'rolled_back')
        self.assertTrue(update.apply_pending(self.root))

    def test_new_file_is_removed_when_later_commit_fails(self):
        real = update.write_json
        def fail(path, value):
            if value.get('status') == 'applied':
                raise OSError('injected journal failure')
            return real(path, value)
        with patch.object(update, 'write_json', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'journal failure'):
                update.apply_pending(self.root)
        self.assert_old()

    def interrupted(self):
        for name, (old, _) in self.files.items():
            if old is not None:
                update.replace_bytes(self.bundle/'backup'/name, old)
        update.write_json(self.bundle/'transaction.json', dict(status='applying', manifest=self.manifest))
        (self.root/'runtime/ArcaneLocal.exe').write_bytes(b'new-client')

    def test_interrupted_update_recovers_before_retry(self):
        self.interrupted()
        self.assertTrue(update.apply_pending(self.root))
        self.assertEqual((self.root/'arcane/example.py').read_bytes(), b'new-source')

    def test_recovery_preserves_unrelated_edits_and_refuses_bad_backup(self):
        self.interrupted()
        target = self.root/'arcane/example.py'
        target.write_bytes(b'user edit')
        with self.assertRaisesRegex(ValueError, 'Recovery found a changed file'):
            update.apply_pending(self.root)
        self.assertEqual(target.read_bytes(), b'user edit')
        target.write_bytes(b'old-source')
        (self.bundle/'backup/arcane/example.py').write_bytes(b'damaged')
        with self.assertRaisesRegex(ValueError, 'backup changed'):
            update.apply_pending(self.root)

    def test_completed_journal_is_idempotent_after_pending_unlink_failure(self):
        self.assertTrue(update.apply_pending(self.root))
        update.write_json(self.pending, self.manifest)
        self.assertTrue(update.apply_pending(self.root))
        self.assertEqual((self.root/'runtime/ArcaneLocal.exe').read_bytes(), b'new-client')

    def test_paths_duplicates_and_updater_self_replacement_are_rejected(self):
        for name in ('../escape.py', 'arcane/../saves/a.py', '/arcane/a.py',
                     'saves/arcane.sqlite3', 'runtime/Arcane.cfg', 'arcane/update.py',
                     'arcane/x.py:stream', 'arcane\\x.py'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                update.target_path(self.root, name)
        self.manifest['files'].append(dict(self.manifest['files'][0]))
        update.write_json(self.pending, self.manifest)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            update.apply_pending(self.root)
        self.assert_old()

    def test_concurrent_updater_refuses(self):
        with update.update_lock(self.root/'updates/apply.lock'):
            with self.assertRaises(OSError):
                update.apply_pending(self.root)
        self.assert_old()

    @unittest.skipUnless(os.name == 'nt', 'Windows image-lock boundary')
    def test_running_image_is_refused_without_stopping_it(self):
        executable = Path(os.environ['SystemRoot'])/'System32/cmd.exe'
        self.files['runtime/ArcaneLocal.exe'] = (executable.read_bytes(), b'new-client')
        self.prepare()
        process = subprocess.Popen([str(self.root/'runtime/ArcaneLocal.exe'), '/d', '/c', 'pause'],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertIsNone(process.poll())
            with self.assertRaises(OSError):
                update.apply_pending(self.root)
            self.assertIsNone(process.poll())
            self.assert_old()
        finally:
            process.communicate(b'\n', timeout=10)


if __name__ == '__main__':
    unittest.main()
