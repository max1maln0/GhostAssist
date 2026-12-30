import os
import tempfile
import unittest
from pathlib import Path

from config.env_file import update_env
from config.storage import configuration_lock


@unittest.skipUnless(os.name == "posix", "POSIX permissions")
class StorageTests(unittest.TestCase):
    def test_save_restricts_shared_template_before_writing_keys(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / ".env"
            path.write_text("# template\n")
            path.chmod(0o644)
            update_env({"GEMINI_API_KEY": "offline"}, path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_lock_does_not_follow_symlink(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / ".env"
            path.touch()
            Path(str(path) + ".lock").symlink_to(path)
            with self.assertRaises(OSError), configuration_lock(path):
                self.fail("unexpectedly acquired a symlink lock")
