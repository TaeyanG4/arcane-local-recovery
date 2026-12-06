"""Publication boundaries: ignore rules alone cannot protect tracked files."""
from pathlib import Path
import tempfile
import unittest

from check_publication import check_files, text_findings


class PublicationTests(unittest.TestCase):
    def test_rust_and_sql_sources_receive_the_same_secret_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('lib.rs', 'Cargo.lock', 'schema.sql'):
                (root / name).write_text('ghp_' + 'A' * 36, encoding='utf-8')
                self.assertEqual(check_files(root, [name])[0], [name + ':1: GitHub token'])

    def test_secret_report_does_not_echo_the_secret(self):
        value = "ghp_" + "A" * 36
        findings = text_findings("example.txt", "header\n" + value)
        self.assertEqual(findings, ["example.txt:2: GitHub token"])
        self.assertNotIn(value, str(findings))

    def test_tracked_save_and_original_executable_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "saves").mkdir()
            (root / "saves/private.sqlite3").write_bytes(b"fixture")
            (root / "Main.exe").write_bytes(b"fixture")
            findings, _ = check_files(root, ["saves/private.sqlite3", "Main.exe"])
            self.assertEqual(len(findings), 2)

    def test_existing_but_ignored_link_target_is_not_publishable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "README.md").write_text("[private](private.md)", encoding="utf-8")
            (root / "private.md").write_text("local only", encoding="utf-8")
            findings, _ = check_files(root, ["README.md"])
            self.assertIn("link target is not public", findings[0])
            self.assertEqual(check_files(root, ["README.md", "private.md"])[0], [])

    def test_tracked_env_file_is_rejected_without_known_token_pattern(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".env").write_text("PASSWORD=example", encoding="utf-8")
            findings, _ = check_files(root, [".env"])
            self.assertEqual(findings, [".env: private/generated file selected"])
