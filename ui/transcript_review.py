"""Tk adapter for transcript review; callbacks run in the Tk thread."""

import tkinter as tk

from ui.dashboard_theme import (
    ACCENT_GREEN,
    ACCENT_HOVER,
    BG_DARK,
    BORDER_COLOR,
    ERROR,
    FONT,
    SURFACE_CARD,
    SURFACE_INNER,
    TEXT,
    TEXT_MUTED,
)
from ui.window_privacy import apply_window_privacy

SHORTCUT_HINT = "Ctrl+Enter — отправить     Esc — отменить"


class TranscriptReview:
    def __init__(self, parent, text, on_submit, on_cancel):
        self.on_submit = on_submit
        self.on_cancel = on_cancel
        self._closed = False
        self.root = tk.Toplevel(parent)
        try:
            self.root.withdraw()
            self._build(text)
            self.root.deiconify()
            self.editor.focus_set()
        except Exception:
            self.destroy()
            raise

    def _build(self, text):
        self.root.title("GhostAssist · Проверка вопроса")
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG_DARK, padx=18, pady=16)
        self.root.minsize(390, 265)
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(2, weight=1)
        self.window_privacy = apply_window_privacy(self.root)
        tk.Label(
            self.root,
            text="Проверьте распознанный вопрос",
            font=(FONT[0], 13, "bold"),
            bg=BG_DARK,
            fg=TEXT,
        ).grid(row=0, column=0, sticky="w")
        if self.window_privacy.warning:
            tk.Label(
                self.root,
                text=self.window_privacy.warning,
                font=(FONT[0], 10),
                bg=BG_DARK,
                fg="#f59e0b",
            ).grid(row=1, column=0, sticky="w", pady=(4, 0))
        body = tk.Frame(self.root, bg=SURFACE_INNER)
        body.grid(row=2, column=0, sticky="nsew", pady=(12, 4))
        self.editor = tk.Text(
            body,
            width=56,
            height=7,
            wrap="word",
            font=(FONT[0], 11),
            bg=SURFACE_INNER,
            fg=TEXT,
            insertbackground=TEXT,
            relief=tk.FLAT,
            padx=10,
            pady=9,
            highlightthickness=1,
            highlightbackground=BORDER_COLOR,
            highlightcolor=ACCENT_GREEN,
            undo=True,
        )
        scrollbar = tk.Scrollbar(body, command=self.editor.yview)
        scrollbar.pack(side="right", fill="y")
        self.editor.configure(yscrollcommand=scrollbar.set)
        self.editor.pack(fill="both", expand=True)
        self.editor.insert("1.0", text)
        self.editor.edit_reset()
        self.editor.edit_modified(False)
        self.notice = tk.Label(
            self.root,
            text=SHORTCUT_HINT,
            font=(FONT[0], 10),
            bg=BG_DARK,
            fg=TEXT_MUTED,
        )
        self.notice.grid(row=3, column=0, sticky="w", pady=(0, 10))
        controls = tk.Frame(self.root, bg=BG_DARK)
        controls.grid(row=4, column=0, sticky="e")
        for label, command, primary in (
            ("Отменить", self._cancel, False),
            ("Отправить", self.submit, True),
        ):
            tk.Button(
                controls,
                text=label,
                command=command,
                font=(FONT[0], 10, "bold"),
                relief=tk.FLAT,
                bd=0,
                padx=12,
                pady=6,
                bg=ACCENT_GREEN if primary else SURFACE_CARD,
                fg=BG_DARK if primary else TEXT,
                activebackground=ACCENT_HOVER if primary else BORDER_COLOR,
                activeforeground=TEXT,
            ).pack(side="left", padx=(8, 0))
        self.editor.bind("<<Modified>>", self._edited)
        # Widget bindings run before Text's default Return class binding.
        self.editor.bind("<Control-Return>", self._submit_key)
        self.root.bind("<Escape>", self._cancel)
        self.root.protocol("WM_DELETE_WINDOW", self._cancel)

    def _edited(self, event):
        if self.editor.edit_modified():
            self.editor.edit_modified(False)
            self.editor.config(
                highlightbackground=BORDER_COLOR, highlightcolor=ACCENT_GREEN
            )
            self.notice.config(text=SHORTCUT_HINT, fg=TEXT_MUTED)

    def _submit_key(self, event):
        self.submit()
        return "break"

    def _cancel(self, event=None):
        if not self._closed:
            self.on_cancel()
        return "break"

    def submit(self):
        if self._closed:
            return
        question = self.editor.get("1.0", "end-1c").strip()
        if question:
            self.on_submit(question)
        else:
            self.notice.config(text="Введите вопрос перед отправкой.", fg=ERROR)
            self.editor.config(highlightbackground=ERROR, highlightcolor=ERROR)
            self.editor.focus_set()

    def after(self, delay, callback):
        return self.root.after(delay, callback)

    def destroy(self):
        if not self._closed:
            self._closed = True
            self.root.destroy()
