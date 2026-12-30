import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

if os.name != "nt":
    raise unittest.SkipTest("Windows keyboard hook integration")

from pynput import keyboard
from pynput._util.win32 import SystemHook

from platform_adapters.windows.hotkeys import (
    VerifiedGlobalHotKeys,
    WindowsHotkeyBackend,
)
from ui.dashboard import DashboardApp


class HookLifecycleTests(unittest.TestCase):
    def test_run_defers_ready_until_tk_is_running(self):
        from config.settings import Settings
        from main import GhostAssistApp

        app = Mock()
        app.settings = Settings(_env_file=None)
        app.listener_failed = False
        with patch("main.signal.signal"):
            GhostAssistApp.run(app, managed=False)
        app._start_input.assert_called_once()
        app._announce_ready.assert_not_called()
        app.hud.root.after_idle.assert_called_once_with(app._announce_ready)
        app.hud.run.assert_called_once()

    def test_ready_waits_for_live_keyboard_hook(self):
        from threading import Event

        from main import GhostAssistApp

        hook = Mock()
        hook.is_alive.return_value = True
        app = SimpleNamespace(
            closing=False,
            close_requested=Event(),
            listeners=[hook],
            hud=Mock(),
            controller=SimpleNamespace(context=SimpleNamespace(mode="TEST")),
            managed=False,
        )
        GhostAssistApp._announce_ready(app)
        app.hud.update_text.assert_called_once()
        self.assertIn("ГОТОВО", app.hud.update_text.call_args.args[1])

    def test_ready_is_not_reported_when_hook_stopped(self):
        from threading import Event

        from main import GhostAssistApp

        hook = Mock()
        hook.is_alive.return_value = False
        app = SimpleNamespace(
            closing=False,
            close_requested=Event(),
            listeners=[hook],
            hud=Mock(),
            managed=True,
            listener_failed=False,
            close=Mock(),
        )
        with patch("main.report_diagnostic") as report:
            GhostAssistApp._announce_ready(app)
        app.hud.update_text.assert_not_called()
        app.close.assert_called_once()
        report.assert_called_once_with(True, "hotkeys", "keyboard_stopped")
        self.assertTrue(app.listener_failed)

    def test_audio_default_avoids_amd_overlay_and_old_binding_still_loads(self):
        from config.settings import Settings, validate_hotkeys

        defaults = Settings(_env_file=None)
        self.assertEqual(defaults.hotkey_audio, "<ctrl>+<shift>+<f11>")
        validate_hotkeys(defaults)
        old = Settings(_env_file=None, hotkey_audio="<alt>+r")
        self.assertEqual(old.hotkey_audio, "<alt>+r")
        validate_hotkeys(old)

    def test_new_audio_shortcut_dispatches_and_releases(self):
        from config.settings import Settings

        action = Mock()
        listener = VerifiedGlobalHotKeys(
            {Settings(_env_file=None).hotkey_audio: action}
        )
        keys = (keyboard.Key.ctrl_l, keyboard.Key.shift, keyboard.Key.f11)
        for key in keys:
            listener._on_press(key, False)
        for key in reversed(keys):
            listener._on_release(key, False)
        for key in keys:
            listener._on_press(key, False)
        self.assertEqual(action.call_count, 2)

    def test_latin_hotkey_has_virtual_key_fallback_under_cyrillic_layout(self):
        listener = VerifiedGlobalHotKeys({"<alt>+r": lambda: None})
        key = keyboard.KeyCode(vk=ord("R"), char="к")
        self.assertEqual(listener.canonical(key), keyboard.KeyCode.from_char("r"))
        explicit = VerifiedGlobalHotKeys({"<alt>+к": lambda: None})
        self.assertEqual(explicit.canonical(key), keyboard.KeyCode.from_char("к"))

    def test_startup_retries_keyboard_and_keeps_it_when_mouse_fails(self):
        from main import GhostAssistApp

        broken, keyboard_hook, mouse_hook = Mock(), Mock(), Mock()
        broken.start_verified.side_effect = OSError("private")
        mouse_hook.start_verified.side_effect = OSError("private")
        app = SimpleNamespace(
            hotkeys=SimpleNamespace(
                create_keyboard=Mock(side_effect=[broken, keyboard_hook]),
                create_mouse=Mock(return_value=mouse_hook),
            ),
            listeners=[],
            managed=True,
        )
        with patch("main.report_diagnostic") as report:
            GhostAssistApp._start_input(app, {}, lambda: None)
        self.assertEqual(app.listeners, [keyboard_hook])
        report.assert_called_once_with(True, "hotkeys", "mouse_hook")

    def test_missing_editor_release_cannot_disable_input_permanently(self):
        from threading import Event

        from main import GhostAssistApp

        app = SimpleNamespace(
            hotkeys_suspended=Event(), hotkeys_suspended_until=20, enqueue=Mock()
        )
        app.hotkeys_suspended.set()
        action = Mock()
        with patch("main.monotonic", side_effect=[19, 20]):
            GhostAssistApp._dispatch_hotkey(app, action)
            app.enqueue.assert_not_called()
            GhostAssistApp._dispatch_hotkey(app, action)
        app.enqueue.assert_called_once_with(action)

    def test_hook_exception_is_reported_without_sticking_listener(self):
        class RaisingHook:
            def __init__(self, *_):
                pass

            def __enter__(self):
                raise OSError("private detail")

            def __exit__(self, *_):
                pass

        listener = VerifiedGlobalHotKeys({"<ctrl>+<shift>+<f9>": lambda: None})
        with patch("platform_adapters.windows.hotkeys.SystemHook", RaisingHook):
            with self.assertRaises(OSError) as error:
                listener.start_verified()
        self.assertNotIn("private detail", str(error.exception))
        self.assertFalse(listener.hook_installed)
        self.assertFalse(listener.is_alive())

    def test_null_windows_hook_is_reported_and_thread_stops(self):
        class FailedHook:
            def __init__(self, *_):
                pass

            def __enter__(self):
                return SimpleNamespace(_hook=0)

            def __exit__(self, *_):
                pass

        listener = VerifiedGlobalHotKeys({"<ctrl>+<shift>+<f9>": lambda: None})
        with patch("platform_adapters.windows.hotkeys.SystemHook", FailedHook):
            with self.assertRaisesRegex(OSError, "hook"):
                listener.start_verified()
        self.assertFalse(listener.is_alive())

    def test_failed_hook_keeps_previous_dashboard_listener_and_settings(self):
        import tempfile
        from pathlib import Path

        from dashboard_test_support import TransactionHarness, finish

        class FailedHook:
            def __init__(self, *_):
                pass

            def __enter__(self):
                return SimpleNamespace(_hook=0)

            def __exit__(self, *_):
                pass

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {}, clear=True),
        ):
            app = TransactionHarness(Path(directory) / ".env")
            initial, old = app.settings, Mock()
            app.dashboard_hotkey, app.hotkeys = old, WindowsHotkeyBackend()
            app.prepare_hotkeys = lambda settings, changes: (
                DashboardApp._create_dashboard_hotkey(app, settings)
            )
            with (
                patch("platform_adapters.windows.hotkeys.SystemHook", FailedHook),
                patch("ui.dashboard_settings.update_env") as update,
            ):
                app.request_save({"HOTKEY_DASHBOARD": "<alt>+<home>"})
                finish(app.save_jobs)
            update.assert_not_called()
            old.stop.assert_not_called()
            self.assertIs(app.dashboard_hotkey, old)
            self.assertIs(app.settings, initial)
            app.save_jobs.close()

    def test_real_hook_starts_and_stops(self):
        listener = VerifiedGlobalHotKeys({"<ctrl>+<shift>+<f9>": lambda: None})
        listener.start_verified()
        self.assertTrue(listener.hook_installed)
        listener.stop()
        listener.join(timeout=2)
        self.assertFalse(listener.is_alive())
        self.assertNotIn(listener.ident, SystemHook._HOOKS)


if __name__ == "__main__":
    unittest.main()
