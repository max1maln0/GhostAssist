"""Lazy-page and warm-navigation integration regression."""

import gc
import os
import tempfile
import unittest
import weakref
from pathlib import Path
from unittest.mock import Mock, call, patch

from ui.dashboard import PAGES, DashboardApp
from ui.dashboard_components import ScrollbarBridge


class LazyDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        directory = Path(self.temp.name)
        (directory / ".env").write_text("SCHEMA_VERSION=2\n", encoding="utf-8")
        self.app = DashboardApp(
            settings_path=directory / ".env",
            profiles_directory=directory,
            start_integrations=False,
        )
        self.app.update()
        self.addCleanup(self.close)

    def close(self):
        if not hasattr(self, "app"):
            return
        self.app.destroy()
        del self.app
        gc.collect()

    def test_destroy_releases_tcl_bindings_and_root(self):
        import customtkinter as ctk

        root = weakref.ref(self.app)
        self.app.destroy()
        self.assertFalse(any(var.trace_info() for var in self.app.variables.values()))
        self.assertFalse(ctk.ScalingTracker.update_loop_running)
        self.assertFalse(ctk.AppearanceModeTracker.update_loop_running)
        self.close()
        self.assertIsNone(root())

    def test_only_overview_constructed_and_100_transitions_reuse_widgets(self):
        self.assertEqual(tuple(self.app.pages), ("overview",))
        self.app.variable("MEMORY_DEPTH").set("4")
        for page in PAGES:
            self.app.navigate(page)
            self.app.update()
        identities = {key: id(frame) for key, frame in self.app.pages.items()}
        self.app.navigate("providers")
        self.app.pages["providers"]._parent_canvas.yview_moveto(0.5)
        scroll = self.app.pages["providers"]._parent_canvas.yview()
        self.app.navigate("overview")
        self.app.update()
        hidden = self.app.key_controls["gemini"][0]._entry
        self.assertEqual(int(self.app.tk.call("tk::FocusOK", hidden)), 0)
        for index in range(100):
            self.app.navigate(tuple(PAGES)[index % 7])
            self.app.update_idletasks()
        self.app.navigate("providers")
        self.app.update()
        self.assertEqual(int(self.app.tk.call("tk::FocusOK", hidden)), 1)
        self.assertEqual(
            identities, {key: id(frame) for key, frame in self.app.pages.items()}
        )
        self.assertEqual(self.app.variable("MEMORY_DEPTH").get(), "4")
        self.assertEqual(self.app.draft.changes["MEMORY_DEPTH"], "4")
        self.assertAlmostEqual(
            self.app.pages["providers"]._parent_canvas.yview()[0], scroll[0], delta=0.02
        )
        self.assertEqual(len(self.app.timings["navigation_ms"]), 108)

    def test_failed_page_keeps_previous_page_and_can_retry(self):
        def wheel():
            return self.app.bind_all("<MouseWheel>").strip()

        original = wheel()
        self.assertTrue(original)
        with patch.object(
            PAGES["providers"][1], "build", side_effect=RuntimeError("private")
        ):
            self.app.navigate("providers")
        self.assertEqual(self.app.current_page, "overview")
        self.assertEqual(wheel(), original)
        self.assertNotIn("providers", self.app.pages)
        self.assertNotIn("private", self.app.last_error)
        self.app.navigate("providers")
        self.assertEqual(self.app.current_page, "providers")
        self.assertIn(original, wheel())
        self.assertNotEqual(wheel(), original)

    def test_interview_room_uses_confirmed_state_and_explicit_commands(self):
        app = self.app
        self.assertTrue(
            all(b.cget("state") == "disabled" for b in app.room_buttons.values())
        )
        app.send_service = Mock()
        app.assistant_process = Mock()
        app.assistant_process.poll.return_value = None
        app.running_settings = app.settings.model_copy(
            update={"audio_device": "Headset"}
        )
        app.service_state = "running"
        app.live_state = ["INTERVIEW", True, True, False]
        app.conversation_state = ("live_manual", "idle")
        app.refresh_summary()
        self.assertIn("Headset", app.details["audio"].cget("text"))
        app.send_service.assert_not_called()
        app.room_buttons[b"T"].invoke()
        app.task_state = "recording"
        app.live_state[3] = True
        app.refresh_summary()
        self.assertIn("ИДЁТ ЗАПИСЬ", app.capture_badge.cget("text"))
        self.assertEqual(app.room_buttons[b"B"].cget("state"), "disabled")
        app.room_buttons[b"T"].invoke()
        app.task_state = "review"
        app.live_state[3] = False
        app.refresh_summary()
        self.assertIn("Проверьте текст", app.overview_status.cget("text"))
        self.assertEqual(app.room_buttons[b"T"].cget("state"), "disabled")
        app.room_buttons[b"C"].invoke()
        app.task_state = "idle"
        app.refresh_summary()
        app.room_buttons[b"B"].invoke()
        app.conversation_state = ("live_manual", "listening")
        app.refresh_summary()
        for key in (b"A", b"L", b"P"):
            app.room_buttons[key].invoke()
        app.conversation_state = ("live_auto", "paused")
        app.refresh_summary()
        self.assertEqual(app.room_buttons[b"P"].cget("text"), "Продолжить")
        self.assertEqual(app.room_buttons[b"A"].cget("state"), "disabled")
        app.room_buttons[b"B"].invoke()
        self.assertEqual(
            app.send_service.call_args_list, [call(bytes([key])) for key in b"TTCBALPE"]
        )
        app.external_service = True
        app.refresh_summary()
        self.assertTrue(
            all(b.cget("state") == "disabled" for b in app.room_buttons.values())
        )
        self.assertNotIn("Headset", app.details["audio"].cget("text"))

    def test_missing_key_opens_setup_and_unrelated_edits_do_not_rebuild_catalog(self):
        self.app.run_btn.invoke()
        self.assertEqual(self.app.current_page, "providers")
        menu, _ = self.app.provider_controls["generation"]
        with patch.object(menu, "configure", wraps=menu.configure) as update:
            self.app.variable("MEMORY_DEPTH").set("3")
            self.app.refresh_summary()
            update.assert_not_called()
        self.app.update()
        self.assertTrue(self.app.footer.winfo_ismapped())
        self.app.discard_changes()
        self.app.update()
        self.assertFalse(self.app.footer.winfo_ismapped())

    def test_scroll_bridge_cancels_timer_and_rejects_updates_after_close(self):
        from unittest.mock import Mock

        owner, scrollbar = Mock(), Mock()
        owner.winfo_toplevel.return_value.destroying = False
        owner.after.return_value = "owned-timer"
        bridge = ScrollbarBridge(owner, scrollbar)
        bridge.set(0, 0.5)
        bridge.set(0.1, 0.6)
        owner.after.assert_called_once()
        bridge.close()
        owner.after_cancel.assert_called_once_with("owned-timer")
        bridge.set(0, 1)
        owner.after.assert_called_once()
        self.assertIsNone(bridge.pending)

    def test_exit_during_async_registration_is_retried(self):
        from unittest.mock import Mock

        self.app.save_jobs = Mock(busy=True)
        self.app.exit_app()
        self.assertTrue(self.app.exit_requested.is_set())
        self.assertFalse(self.app.closing)
