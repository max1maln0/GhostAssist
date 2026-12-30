"""Verify our own windows' affinity flags without capturing any screen content."""

import ctypes
import gc
import sys
import tkinter as tk
import unittest
from ctypes import wintypes
from unittest.mock import Mock, call, patch

from ui.dashboard_theme import ERROR
from ui.transcript_review import TranscriptReview
from ui.window_privacy import (
    WDA_EXCLUDEFROMCAPTURE,
    WDA_MONITOR,
    WindowPrivacy,
    _apply_affinity,
    apply_window_privacy,
    window_handle,
)


class AffinityTests(unittest.TestCase):
    def apply(self, actual, *, supported=True, written=(True,), read=True):
        def verify(hwnd, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD))[0] = actual
            return read

        self.api = Mock()
        self.api.SetWindowDisplayAffinity.side_effect = written
        self.api.GetWindowDisplayAffinity.side_effect = verify
        return _apply_affinity(12, self.api, supports_exclusion=supported)

    def test_confirmed_exclusion(self):
        result = self.apply(WDA_EXCLUDEFROMCAPTURE)
        self.assertIs(result, WindowPrivacy.EXCLUDED)
        self.assertEqual(result.warning, "")
        self.api.SetWindowDisplayAffinity.assert_called_once_with(
            12, WDA_EXCLUDEFROMCAPTURE
        )

    def test_monitor_fallback_and_legacy_windows_are_distinct(self):
        result = self.apply(WDA_MONITOR, written=(False, True))
        self.assertIs(result, WindowPrivacy.MONITOR)
        self.assertIn("чёрное", result.warning)
        self.assertEqual(
            self.api.SetWindowDisplayAffinity.call_args_list,
            [call(12, WDA_EXCLUDEFROMCAPTURE), call(12, WDA_MONITOR)],
        )
        self.assertIs(self.apply(WDA_MONITOR, supported=False), WindowPrivacy.MONITOR)
        self.api.SetWindowDisplayAffinity.assert_called_once_with(12, WDA_MONITOR)
        self.assertIs(self.apply(WDA_MONITOR), WindowPrivacy.MONITOR)

    def test_failure_unconfirmed_and_non_windows_are_not_success(self):
        self.assertIs(self.apply(0, written=(False, False)), WindowPrivacy.UNAVAILABLE)
        self.api.GetWindowDisplayAffinity.assert_not_called()
        self.assertIs(self.apply(0), WindowPrivacy.UNAVAILABLE)
        self.assertIs(
            self.apply(WDA_EXCLUDEFROMCAPTURE, read=False), WindowPrivacy.UNAVAILABLE
        )
        self.api.SetWindowDisplayAffinity.assert_called_once()
        with patch("ui.window_privacy.sys", platform="darwin"):
            root = Mock()
            self.assertIs(apply_window_privacy(root), WindowPrivacy.UNSUPPORTED)
            self.assertTrue(WindowPrivacy.UNSUPPORTED.warning)
            root.update_idletasks.assert_not_called()


class ReviewTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            if "display" in str(exc).lower():
                self.skipTest("Tk display unavailable")
            raise
        self.addCleanup(self.close)
        self.root.withdraw()
        self.send, self.cancel = Mock(), Mock()
        self.review = TranscriptReview(self.root, " Вопрос? ", self.send, self.cancel)
        self.review.root.update()

    def close(self):
        if hasattr(self, "review"):
            self.review.destroy()
            del self.review
        self.root.destroy()
        del self.root
        gc.collect()

    def test_edit_invalid_question_and_retry(self):
        editor = self.review.editor
        editor.delete("1.0", "end")
        editor.insert("1.0", "   ")
        self.review.root.update()
        self.review.submit()
        self.send.assert_not_called()
        self.assertEqual(editor.cget("highlightcolor"), ERROR)
        self.assertIn("Введите вопрос", self.review.notice.cget("text"))
        editor.insert("end", "Новый вопрос?")
        self.review.root.update()
        self.assertNotEqual(editor.cget("highlightcolor"), ERROR)
        self.review.submit()
        self.send.assert_called_once_with("Новый вопрос?")

    def test_editor_shortcuts_do_not_insert_newline_and_cancel_once(self):
        editor = self.review.editor
        # Invoke Tk's widget binding without sending system-wide key events.
        editor.focus_force()
        self.review.root.update()
        editor.event_generate("<Control-Return>")
        self.assertEqual(editor.get("1.0", "end-1c"), " Вопрос? ")
        self.send.assert_called_once_with("Вопрос?")
        editor.event_generate("<Escape>")
        self.review.destroy()
        self.review._cancel()
        self.review.submit()
        self.cancel.assert_called_once_with()
        self.send.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "Windows window flags only")
    def test_windows_flag_readback_on_own_toplevel(self):
        actual = wintypes.DWORD()
        hwnd = window_handle(self.review.root)
        ok = ctypes.windll.user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(actual))
        state = self.review.window_privacy
        if not ok or not actual.value:
            self.assertIs(state, WindowPrivacy.UNAVAILABLE)
            self.assertTrue(state.warning)
        elif actual.value == WDA_EXCLUDEFROMCAPTURE:
            self.assertIs(state, WindowPrivacy.EXCLUDED)
        else:
            self.assertEqual(actual.value, WDA_MONITOR)
            self.assertIs(state, WindowPrivacy.MONITOR)
