"""Best-effort Windows display affinity for the application's own Tk windows."""

import ctypes
import sys
import tkinter as tk
from ctypes import wintypes
from enum import Enum

WDA_MONITOR = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x11


class WindowPrivacy(Enum):
    EXCLUDED = "excluded"
    MONITOR = "monitor"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"

    @property
    def warning(self) -> str:
        if self is WindowPrivacy.EXCLUDED:
            return ""
        if self is WindowPrivacy.MONITOR:
            return "Windows может показывать чёрное окно при захвате."
        return "Окно может быть видно при демонстрации экрана."


def window_handle(root):
    get_ancestor = ctypes.windll.user32.GetAncestor
    get_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
    get_ancestor.restype = wintypes.HWND
    hwnd = root.winfo_id()
    return get_ancestor(hwnd, 2) or hwnd


def _apply_affinity(hwnd, user32, *, supports_exclusion):
    write = user32.SetWindowDisplayAffinity
    write.argtypes = (wintypes.HWND, wintypes.DWORD)
    write.restype = wintypes.BOOL
    read = user32.GetWindowDisplayAffinity
    read.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    read.restype = wintypes.BOOL
    if not (supports_exclusion and write(hwnd, WDA_EXCLUDEFROMCAPTURE)):
        if not write(hwnd, WDA_MONITOR):
            return WindowPrivacy.UNAVAILABLE
    # Do not replace an accepted exclusion with a weaker setting if DWM
    # cannot report affinity for this window. Report that it is unverified.
    actual = wintypes.DWORD()
    if not read(hwnd, ctypes.byref(actual)):
        return WindowPrivacy.UNAVAILABLE
    if actual.value == WDA_EXCLUDEFROMCAPTURE and supports_exclusion:
        return WindowPrivacy.EXCLUDED
    if actual.value == WDA_MONITOR:
        return WindowPrivacy.MONITOR
    return WindowPrivacy.UNAVAILABLE


def apply_window_privacy(root) -> WindowPrivacy:
    if sys.platform != "win32":
        return WindowPrivacy.UNSUPPORTED
    try:
        root.update_idletasks()
        return _apply_affinity(
            window_handle(root),
            ctypes.windll.user32,
            supports_exclusion=sys.getwindowsversion().build >= 19041,
        )
    except (AttributeError, OSError, tk.TclError):
        return WindowPrivacy.UNAVAILABLE
