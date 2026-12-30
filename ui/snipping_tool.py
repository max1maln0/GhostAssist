import sys
import tkinter as tk

import mss


def window_handle(root):
    import ctypes
    from ctypes import wintypes

    get_ancestor = ctypes.windll.user32.GetAncestor
    get_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
    get_ancestor.restype = wintypes.HWND
    return get_ancestor(root.winfo_id(), 2) or root.winfo_id()


def exclude_from_capture(hwnd):
    import ctypes
    from ctypes import wintypes

    affinity = ctypes.windll.user32.SetWindowDisplayAffinity
    affinity.argtypes = (wintypes.HWND, wintypes.DWORD)
    affinity.restype = wintypes.BOOL
    return affinity(hwnd, 0x11) or affinity(hwnd, 0x01)


class SnippingOverlay:
    def __init__(self, parent, callback):
        self.callback = callback
        self.start = None
        self.rect = None
        self._closed = False
        with mss.mss() as capture:
            monitors = capture.monitors
            if len(monitors) < 2:
                raise OSError("Нет доступных экранов.")
            if sys.platform == "win32":
                self.bounds = monitors[0]
            else:
                self.bounds = next(
                    (m for m in monitors[1:] if m["left"] == m["top"] == 0),
                    monitors[1],
                )
        self.root = tk.Toplevel(parent)
        try:
            self.root.protocol("WM_DELETE_WINDOW", lambda: self.finish(None))
            self.root.overrideredirect(True)
            self.root.attributes("-topmost", True)
            self.root.attributes("-alpha", 0.28)
            self.canvas = tk.Canvas(
                self.root, cursor="crosshair", bg="#000000", highlightthickness=0
            )
            self.canvas.pack(fill=tk.BOTH, expand=True)
            self.canvas.bind("<ButtonPress-1>", self.press)
            self.canvas.bind("<B1-Motion>", self.drag)
            self.canvas.bind("<ButtonRelease-1>", self.release)
            self.root.bind("<Escape>", lambda event: self.finish(None))
            if sys.platform == "win32":
                self._position_windows()
            else:
                # Quartz and Tk use points on the primary display. The pixel
                # dimensions returned by capture can be larger on Retina.
                b = self.bounds
                self.root.geometry(f"{b['width']}x{b['height']}+0+0")
                self.root.update_idletasks()
            self.root.focus_force()
        except Exception:
            self.close()
            raise

    def _position_windows(self):
        import ctypes
        from ctypes import wintypes

        self.root.update_idletasks()
        hwnd = window_handle(self.root)
        position = ctypes.windll.user32.SetWindowPos
        position.argtypes = (
            wintypes.HWND,
            wintypes.HWND,
            *([ctypes.c_int] * 4),
            wintypes.UINT,
        )
        b = self.bounds
        if not position(hwnd, -1, b["left"], b["top"], b["width"], b["height"], 0x40):
            raise OSError("SetWindowPos")
        exclude_from_capture(hwnd)

    def press(self, event):
        self.start = event.x, event.y
        if self.rect is not None:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(
            *self.start, *self.start, outline="#10b981", width=2, fill="#047857"
        )

    def drag(self, event):
        if self.start is not None:
            self.canvas.coords(self.rect, *self.start, event.x, event.y)

    def release(self, event):
        if self.start is None:
            return
        b = self.bounds
        # The menu bar or window manager may offset the visible canvas.
        left, top = self.canvas.winfo_rootx(), self.canvas.winfo_rooty()
        x1, x2 = sorted(
            max(b["left"], min(left + x, b["left"] + b["width"]))
            for x in (self.start[0], event.x)
        )
        y1, y2 = sorted(
            max(b["top"], min(top + y, b["top"] + b["height"]))
            for y in (self.start[1], event.y)
        )
        bbox = None
        if x2 - x1 > 15 and y2 - y1 > 15:
            bbox = {
                "left": x1,
                "top": y1,
                "width": x2 - x1,
                "height": y2 - y1,
            }
        self.finish(bbox)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.root.destroy()

    def finish(self, bbox):
        if self._closed:
            return
        self.close()
        self.callback(bbox)
