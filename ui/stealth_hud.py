import sys
import tkinter as tk

from ui.window_privacy import WindowPrivacy, apply_window_privacy, window_handle

# Win32 константы
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000  # Запрет перехвата фокуса клавиатуры
WS_EX_TRANSPARENT = 0x00000020  # Сквозной клик (мышь полностью игнорирует окно)


class StealthHUD:
    def __init__(self, width=820, initial_height=90, max_height=480):
        self.width = width
        self.initial_height = initial_height
        self.max_height = max_height
        self.is_visible = True
        self.current_height = initial_height
        self._render_job = None
        self._next_text = self._rendered_text = "Регистрация горячих клавиш..."
        self._status = "● ЗАПУСК"
        self._text_width = 0
        self.root = tk.Tk()
        self._setup_window()
        self._setup_widgets()
        self.window_privacy = WindowPrivacy.UNSUPPORTED
        if sys.platform == "win32":
            self._apply_win32_styles()
        self.text_widget.bind("<Configure>", self._on_layout)
        self.text_widget.bind("<Destroy>", self._cancel_render)

    def _setup_window(self):
        self.root.title("GhostHUD")
        if sys.platform == "win32":
            self.root.overrideredirect(True)
        else:
            self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)
        self.root.configure(bg="#030712")

        # Стартовая позиция: верх экрана по центру
        self.screen_w = self.root.winfo_screenwidth()
        self.screen_h = self.root.winfo_screenheight()
        self.width = max(1, min(self.width, self.screen_w - 32))
        self.max_height = max(1, min(self.max_height, self.screen_h - 64))
        self.initial_height = max(1, min(self.initial_height, self.max_height))
        self.current_height = self.initial_height
        self.pos_x = (self.screen_w - self.width) // 2
        self.pos_y = 16
        self.is_docked_top = True

        self.root.geometry(
            f"{self.width}x{self.initial_height}+{self.pos_x}+{self.pos_y}"
        )

    def _setup_widgets(self):
        self.border_frame = tk.Frame(self.root, bg="#1e293b", padx=1, pady=1)
        self.border_frame.pack(fill=tk.BOTH, expand=True)

        self.container = tk.Frame(self.border_frame, bg="#080e1a", padx=14, pady=8)
        self.container.pack(fill=tk.BOTH, expand=True)

        # Верхняя статусная строка
        self.header = tk.Frame(self.container, bg="#080e1a")
        self.header.pack(fill=tk.X, pady=(0, 4))

        self.status_label = tk.Label(
            self.header,
            text=self._status,
            font=("Consolas", 9, "bold"),
            fg="#f59e0b",
            bg="#080e1a",
        )
        self.status_label.pack(side=tk.LEFT)

        self.hint_label = tk.Label(
            self.header,
            text="GhostAssist",
            font=("Segoe UI", 8),
            fg="#475569",
            bg="#080e1a",
        )
        self.hint_label.pack(side=tk.RIGHT)

        # Моноширинное текстовое поле с автопереносом строк
        self.text_widget = tk.Text(
            self.container,
            font=("Consolas", 10) if sys.platform == "win32" else "TkFixedFont",
            fg="#cbd5e1",
            bg="#080e1a",
            bd=0,
            highlightthickness=0,
            wrap=tk.WORD,
        )
        self.text_widget.pack(fill=tk.BOTH, expand=True)
        self.text_widget.insert("1.0", self._rendered_text)
        self.text_widget.config(state=tk.DISABLED)

    def _apply_win32_styles(self):
        import ctypes
        from ctypes import wintypes

        self.root.update_idletasks()
        hwnd = window_handle(self.root)
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
        )
        self.window_privacy = apply_window_privacy(self.root)
        if self.window_privacy.warning:
            self.hint_label.configure(text=self.window_privacy.warning, fg="#f59e0b")

    def _on_layout(self, event):
        if event.width > 1 and event.width != self._text_width:
            self._schedule_render()

    def _schedule_render(self):
        if self._render_job is None:
            self._render_job = self.root.after_idle(self._render)

    def _cancel_render(self, event):
        if self._render_job is not None:
            self.root.after_cancel(self._render_job)
            self._render_job = None

    def _render(self):
        self._render_job = None
        text = self._next_text
        widget = self.text_widget
        width = widget.winfo_width()
        appended = text.startswith(self._rendered_text)
        if text != self._rendered_text:
            widget.config(state=tk.NORMAL)
            try:
                if appended:
                    widget.insert("end-1c", text[len(self._rendered_text) :])
                else:
                    widget.delete("1.0", tk.END)
                    widget.insert("1.0", text)
                    widget.yview_moveto(0)
            finally:
                widget.config(state=tk.DISABLED)
            self._rendered_text = text
        if width <= 1 or (
            appended
            and width == self._text_width
            and self.current_height >= self.max_height
        ):
            return
        self._text_width = width
        # Ask Tk for the actual wrapped height, including blank lines, tabs,
        # mixed scripts and the last display line. No recursive Tk update.
        pixels = widget.count("1.0", "end", "update", "ypixels") or 0
        chrome = self.root.winfo_height() - widget.winfo_height()
        padding = 2 * widget.winfo_pixels(widget.cget("pady"))
        height = max(
            self.initial_height, min(self.max_height, chrome + padding + pixels)
        )
        if height != self.current_height:
            self.current_height = height
            self._position()

    def _position(self):
        y = 16 if self.is_docked_top else self.screen_h - self.current_height - 35
        self.root.geometry(f"{self.width}x{self.current_height}+{self.pos_x}+{y}")

    def update_text(self, text=None, status=None):
        if status is not None and status != self._status:
            self._status = status
            color = "#10b981" if "ГОТОВО" in status else "#f59e0b"
            if status.startswith("ОШИБКА"):
                color = "#f43f5e"
            self.status_label.config(text=status, fg=color)
        if text is not None and text != self._next_text:
            self._next_text = text
            self._schedule_render()

    def toggle_visibility(self):
        self.is_visible = not self.is_visible
        if sys.platform == "win32":
            self.root.attributes("-alpha", 0.92 if self.is_visible else 0.0)
        elif self.is_visible:
            self.root.deiconify()
        else:
            self.root.withdraw()

    def toggle_dock_position(self):
        self.is_docked_top = not self.is_docked_top
        self._position()

    def scroll(self, pages):
        self.text_widget.yview_scroll(pages, "pages")

    def run(self):
        self.root.mainloop()
