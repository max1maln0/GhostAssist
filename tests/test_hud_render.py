"""Local Tk rendering and selection geometry, with no screen or provider access."""

import gc
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ui.snipping_tool import SnippingOverlay
from ui.stealth_hud import StealthHUD


class HudTests(unittest.TestCase):
    def setUp(self):
        try:
            with patch.object(StealthHUD, "_apply_win32_styles"):
                self.hud = StealthHUD(width=360, initial_height=90, max_height=300)
        except tk.TclError as exc:
            if "display" in str(exc).lower():
                self.skipTest("Tk display unavailable")
            raise
        self.root = self.hud.root
        self.addCleanup(self.close)
        self.root.attributes("-alpha", 0.0)
        self.widget = self.hud.text_widget
        self.errors = []
        self.root.report_callback_exception = lambda *args: self.errors.append(args)
        self.root.update()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def close(self):
        self.root.destroy()
        del self.widget, self.root, self.hud
        # Finalize cycles before another suite can run GC on a worker thread.
        gc.collect()

    def test_idle_render_coalesces_burst_and_preserves_scroll(self):
        answer = "".join(f"Строка {i}\n" for i in range(150))
        with patch.object(self.widget, "insert", wraps=self.widget.insert) as insert:
            for i in range(1, len(answer) + 1):
                self.hud.update_text(answer[:i], "ГЕНЕРАЦИЯ ОТВЕТА")
            self.root.update()
            insert.assert_called_once()
        self.assertEqual(self.widget.get("1.0", "end-1c"), answer)
        self.assertEqual(self.hud.current_height, self.hud.max_height)
        self.hud.scroll(1)
        self.root.update()
        anchor = self.widget.index("@0,0")
        self.assertNotEqual(anchor, "1.0")
        with (
            patch.object(self.widget, "delete", wraps=self.widget.delete) as delete,
            patch.object(self.widget, "insert", wraps=self.widget.insert) as insert,
            patch.object(self.widget, "count", wraps=self.widget.count) as count,
        ):
            self.hud.update_text(answer + "ещё")
            self.hud.update_text(answer + "ещё текст")
            self.root.update()
            self.hud.update_text(answer + "ещё текст", "ГОТОВО")
            self.root.update()
            delete.assert_not_called()
            insert.assert_called_once_with("end-1c", "ещё текст")
            count.assert_not_called()
        self.assertEqual(self.widget.index("@0,0"), anchor)
        self.hud.update_text("Другой ответ")
        self.root.update()
        self.assertEqual(self.widget.yview()[0], 0)
        self.assertEqual(self.hud.current_height, self.hud.initial_height)

    def test_variable_width_text_and_empty_lines_fit_before_height_cap(self):
        text = "Первая\n\nТабуляция\t漢字\n" + "W" * 60 + "\n"
        self.hud.update_text(text)
        self.root.update()
        self.assertEqual(self.widget.get("1.0", "end-1c"), text)
        self.assertGreater(self.hud.current_height, self.hud.initial_height)
        self.assertLess(self.hud.current_height, self.hud.max_height)
        self.assertEqual(self.widget.yview(), (0.0, 1.0))

    def test_clear_and_shutdown_drop_pending_partial_text(self):
        self.hud.update_text("Частичный ответ")
        self.hud.update_text("", "ОТМЕНА")
        self.root.update()
        self.assertEqual(self.widget.get("1.0", "end-1c"), "")
        self.hud.update_text("Другой ответ")
        self.widget.destroy()
        self.root.update()
        self.assertIsNone(self.hud._render_job)

    def test_native_mac_window_does_not_use_windows_api(self):
        with (
            patch("ui.stealth_hud.sys", platform="darwin"),
            patch("ui.stealth_hud.tk.Tk") as root,
            patch.object(StealthHUD, "_setup_widgets", autospec=True) as widgets,
            patch.object(StealthHUD, "_apply_win32_styles", side_effect=AssertionError),
        ):
            root.return_value.winfo_screenwidth.return_value = 1440
            root.return_value.winfo_screenheight.return_value = 900
            widgets.side_effect = lambda hud: setattr(hud, "text_widget", Mock())
            hud = StealthHUD()
            hud.toggle_visibility()
            hud.toggle_visibility()
            hud.root.withdraw.assert_called_once()
            hud.root.deiconify.assert_called_once()
            self.assertTrue(hud.is_visible)


class OverlayTests(unittest.TestCase):
    def make_overlay(self):
        with (
            patch("ui.snipping_tool.sys", platform="darwin"),
            patch("ui.snipping_tool.mss.mss") as mss,
            patch("ui.snipping_tool.tk.Toplevel") as top,
            patch("ui.snipping_tool.tk.Canvas") as canvas,
            patch("ui.snipping_tool.window_handle", side_effect=AssertionError),
        ):
            mss.return_value.__enter__.return_value.monitors = [
                {"left": -1000, "top": 0, "width": 2440, "height": 900},
                {"left": -1000, "top": 0, "width": 1000, "height": 800},
                {"left": 0, "top": 0, "width": 1440, "height": 900},
            ]
            canvas.return_value.winfo_rootx.return_value = 0
            canvas.return_value.winfo_rooty.return_value = 30
            overlay = SnippingOverlay(Mock(), Mock())
            top.return_value.geometry.assert_called_once_with("1440x900+0+0")
            return overlay

    def test_mac_selection_uses_primary_logical_points_and_canvas_offset(self):
        overlay = self.make_overlay()
        overlay.press(SimpleNamespace(x=1000, y=905))
        overlay.release(SimpleNamespace(x=-10, y=100))
        overlay.callback.assert_called_once_with(
            {"left": 0, "top": 130, "width": 1000, "height": 770}
        )
        overlay.finish(None)
        overlay.close()
        overlay.root.destroy.assert_called_once()
        overlay.callback.assert_called_once()

    def test_small_selection_cancels_and_cleanup_is_idempotent(self):
        overlay = self.make_overlay()
        overlay.press(SimpleNamespace(x=10, y=10))
        overlay.release(SimpleNamespace(x=24, y=100))
        overlay.callback.assert_called_once_with(None)
        overlay.root.destroy.assert_called_once()

    def test_failed_overlay_setup_releases_toplevel(self):
        with (
            patch("ui.snipping_tool.mss.mss") as mss,
            patch("ui.snipping_tool.tk.Toplevel") as top,
            patch("ui.snipping_tool.tk.Canvas", side_effect=tk.TclError("canvas")),
        ):
            mss.return_value.__enter__.return_value.monitors = [
                {},
                {"left": 0, "top": 0, "width": 640, "height": 480},
            ]
            with self.assertRaises(tk.TclError):
                SnippingOverlay(Mock(), Mock())
            top.return_value.destroy.assert_called_once()

    def test_negative_virtual_desktop_coordinates_are_not_clamped_to_primary(self):
        overlay = self.make_overlay()
        overlay.bounds = {"left": -1000, "top": -200, "width": 2440, "height": 1100}
        overlay.canvas.winfo_rootx.return_value = -1000
        overlay.canvas.winfo_rooty.return_value = -200
        overlay.press(SimpleNamespace(x=10, y=60))
        overlay.release(SimpleNamespace(x=1200, y=250))
        overlay.callback.assert_called_once_with(
            {"left": -990, "top": -140, "width": 1190, "height": 190}
        )
