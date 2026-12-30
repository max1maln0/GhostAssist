import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from config.settings import Settings
from core.context_manager import ContextManager
from core.session_manager import Interaction, SessionManager


class SessionTests(unittest.TestCase):
    def test_interaction_repr_does_not_log_private_messages(self):
        self.assertNotIn(
            "private", repr(Interaction("private question", "private answer"))
        )

    def test_missing_profile_does_not_invent_experience(self):
        with TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.md"
            with patch("core.context_manager.profile_path", return_value=missing):
                context = ContextManager(
                    Settings(_env_file=None, active_profile=missing.name)
                )
        self.assertFalse(context.legend_text)
        self.assertIn("не указан", context.get_system_prompt("INTERVIEW"))

    def test_profile_only_applies_to_interview_and_example_is_identified(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "example_legend.md"
            path.write_text("test-only profile", encoding="utf-8")
            with patch("core.context_manager.profile_path", return_value=path):
                context = ContextManager(
                    Settings(_env_file=None, active_profile=path.name)
                )
        self.assertIn("Учебный пример", context.get_system_prompt("INTERVIEW"))
        self.assertIn("test-only profile", context.get_system_prompt("INTERVIEW"))
        self.assertNotIn("test-only profile", context.get_system_prompt("TEST"))

    def test_interview_start_and_concise_instruction_preserve_test_prompt(self):
        default = ContextManager(Settings(_env_file=None))
        custom = ContextManager(
            Settings(_env_file=None, start_mode="INTERVIEW", brief_answers=True)
        )
        self.assertEqual(default.mode, "TEST")
        self.assertEqual(custom.mode, "INTERVIEW")
        self.assertIn("2–3", custom.get_system_prompt())
        self.assertNotIn("2–3", default.get_system_prompt("INTERVIEW"))
        custom.toggle_mode()
        self.assertEqual(custom.get_system_prompt(), default.get_system_prompt())

    def test_limits_and_modes(self):
        manager = SessionManager(depth=2, max_chars=12)
        generation, history = manager.snapshot("TEST")
        self.assertEqual(history, ())
        cancel = threading.Event()
        for number in range(3):
            self.assertTrue(
                manager.add("TEST", str(number), "answer", generation, cancel)
            )
        _, history = manager.snapshot("TEST")
        self.assertEqual(history, (Interaction("2", "answer"),))
        self.assertEqual(manager.snapshot("INTERVIEW")[1], ())

    def test_cancel_reset_close(self):
        manager = SessionManager()
        generation, _ = manager.snapshot("TEST")
        cancel = threading.Event()
        cancel.set()
        self.assertFalse(manager.add("TEST", "q", "a", generation, cancel))
        cancel.clear()
        manager.reset()
        self.assertFalse(manager.add("TEST", "q", "a", generation, cancel))
        generation, _ = manager.snapshot("TEST")
        manager.close()
        self.assertFalse(manager.add("TEST", "q", "a", generation, cancel))
        manager.reset()
        self.assertEqual(manager.snapshot("TEST")[1], ())

    def test_concurrent_updates(self):
        manager = SessionManager(depth=10)
        generation, _ = manager.snapshot("INTERVIEW")
        cancel = threading.Event()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(
                    lambda n: manager.add(
                        "INTERVIEW", str(n), "ok", generation, cancel
                    ),
                    range(100),
                )
            )
        self.assertTrue(all(results))
        self.assertEqual(len(manager.snapshot("INTERVIEW")[1]), 10)


if __name__ == "__main__":
    unittest.main()
