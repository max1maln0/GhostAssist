"""Reusable cards, labelled fields and disclosure sections."""

import tkinter

import customtkinter as ctk

from ui.dashboard_theme import (
    ACCENT_GREEN,
    ACCENT_HOVER,
    BORDER_COLOR,
    FONT,
    SURFACE_CARD,
    SURFACE_INNER,
    TEXT,
    TEXT_MUTED,
)


class DeferredOptionMenu(ctk.CTkOptionMenu):
    """Paint without recursively flushing the entire application's layout.

    CTk 5.2.2 _draw ends with canvas.update_idletasks(). Let the normal Tk
    event loop perform that work once after page construction instead.
    Only this canvas is affected, never tkinter or other widgets globally.
    """

    def _draw(self, no_color_updates=False):
        flush = self._canvas.update_idletasks
        self._canvas.update_idletasks = lambda: None
        try:
            super()._draw(no_color_updates)
        finally:
            self._canvas.update_idletasks = flush


class ScrollbarBridge:
    """Coalesce scroll telemetry outside Tk idle/layout callbacks.

    CTk 5.2.2 scrollbar.set calls update_idletasks, which can recursively invoke
    yscrollcommand during layout. A single timed callback breaks that recursion.
    """

    def __init__(self, owner, scrollbar):
        self.owner, self.scrollbar = owner, scrollbar
        self.root = owner.winfo_toplevel()
        self.pending = self.current = self.scheduled = None
        self.closed = False

    def set(self, first, last):
        if self.closed or getattr(self.root, "destroying", False):
            return
        values = (float(first), float(last))
        if values == self.current and self.pending is None:
            return
        self.pending = values
        if self.scheduled is None:
            self.scheduled = self.owner.after(16, self.flush)

    def close(self):
        self.closed = True
        if self.scheduled is not None:
            self.owner.after_cancel(self.scheduled)
            self.scheduled = None
        self.pending = None

    def flush(self):
        values, self.pending = self.pending, None
        self.current = values
        try:
            self.scrollbar.set(*values)
        finally:
            self.scheduled = None
        pending, self.pending = self.pending, None
        if pending is not None and pending != values:
            self.set(*pending)


class ScrollablePage(ctk.CTkScrollableFrame):
    def __init__(self, master, **kwargs):
        self._page_bindings = []
        super().__init__(master, **kwargs)
        # Until the first canvas Configure, Tk sizes the window to its labels.
        # Constrain it up front or wrapping shrinks the entire page repeatedly.
        scale = self._get_widget_scaling()
        viewport = master.winfo_width()
        if viewport <= 1:
            viewport = int(getattr(master, "initial_width", 760) * scale)
        width = max(1, viewport - self._scrollbar.winfo_reqwidth())
        self._parent_canvas.itemconfigure(self._create_window_id, width=width)
        self.scroll_bridge = ScrollbarBridge(self, self._scrollbar)
        self._parent_canvas.configure(yscrollcommand=self.scroll_bridge.set)

    def bind_all(self, sequence=None, func=None, add=None):
        # CTk installs wheel and Shift callbacks during construction. Python
        # 3.10's bind_all leaves those Tcl commands unowned, even at shutdown.
        if not callable(func):
            return super().bind_all(sequence, func, add)
        command = self._bind(("bind", "all"), sequence, func, add, True)
        self._page_bindings.append((sequence, command))
        return command

    def finish_build(self):
        # Stacked pages remain mapped. Tab must never reach an editor behind
        # the active page, especially a masked API-key input.
        self.active = False

        def take_focus(_path):
            return "" if self.active else 0

        predicate = self.register(take_focus)
        pending = list(self.winfo_children())
        while pending:
            child = pending.pop()
            if isinstance(child, (tkinter.Entry, tkinter.Text)):
                child.configure(takefocus=predicate)
            pending.extend(child.winfo_children())

    def show(self):
        if not self._parent_frame.grid_info():
            self.grid(row=0, column=0, sticky="nsew")
        self._parent_frame.tkraise()
        self.active = True

    def destroy(self):
        self.scroll_bridge.close()
        # Drop only this page's scripts, including after a failed build.
        # On 3.10 unbind_all would also remove the working pages' shortcuts.
        for sequence, command in self._page_bindings:
            target = ("bind", "all", sequence)
            script = self.tk.call(*target)
            prefix = f'if {{"[{command} '
            kept = [line for line in script.splitlines() if not line.startswith(prefix)]
            self.tk.call(*target, "\n".join(kept))
        self._page_bindings.clear()
        # Frame.destroy deletes the registered Tcl commands.
        super().destroy()


def bridge_textbox(widget):
    widget.scroll_bridges = (
        ScrollbarBridge(widget, widget._y_scrollbar),
        ScrollbarBridge(widget, widget._x_scrollbar),
    )
    widget._textbox.configure(
        yscrollcommand=widget.scroll_bridges[0].set,
        xscrollcommand=widget.scroll_bridges[1].set,
    )
    tkinter.Misc.bind(
        widget,
        "<Destroy>",
        lambda event: (
            [bridge.close() for bridge in widget.scroll_bridges]
            if event.widget is widget
            else None
        ),
        add="+",
    )
    return widget


def label(parent, text, *, muted=False, size=14, bold=False):
    widget = ctk.CTkLabel(
        parent,
        text=text,
        text_color=TEXT_MUTED if muted else TEXT,
        font=(FONT[0], size, "bold" if bold else "normal"),
        anchor="w",
        justify="left",
        wraplength=480,
        height=0,
    )

    def resize(event):
        # CTkLabel.bind targets its text/canvas children. Binding the actual
        # frame avoids text-size feedback and double scaling on high-DPI screens.
        width = max(120, int(event.width / widget._get_widget_scaling()) - 4)
        if widget.cget("wraplength") != width:
            widget.configure(wraplength=width)

    tkinter.Misc.bind(widget, "<Configure>", resize, add="+")
    return widget


def card(parent, title, note=None):
    frame = ctk.CTkFrame(
        parent,
        fg_color=SURFACE_CARD,
        border_color=BORDER_COLOR,
        border_width=1,
        corner_radius=12,
    )
    frame.pack(fill="x", pady=(0, 16))
    label(frame, title, size=16, bold=True).pack(fill="x", padx=20, pady=(18, 8))
    if note:
        label(frame, note, muted=True, size=12).pack(fill="x", padx=20, pady=(0, 12))
    body = ctk.CTkFrame(frame, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=20, pady=(0, 18))
    return body


def button(parent, text, command, *, primary=False, width=160):
    return ctk.CTkButton(
        parent,
        text=text,
        command=command,
        height=36,
        width=width,
        corner_radius=8,
        font=FONT,
        fg_color=ACCENT_GREEN if primary else BORDER_COLOR,
        hover_color=ACCENT_HOVER if primary else "#334155",
        text_color="#021c14" if primary else TEXT,
        text_color_disabled="#8497AF",
    )


def row(parent, text, hint=None):
    frame = ctk.CTkFrame(parent, fg_color="transparent")
    frame.pack(fill="x", pady=7)
    frame.grid_columnconfigure(0, weight=1)
    label(frame, text).grid(row=0, column=0, sticky="ew", padx=(0, 12))
    if hint:
        label(frame, hint, muted=True, size=12).grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(5, 0)
        )
    return frame


def entry(app, parent, key, text, unit, hint=None):
    frame = row(parent, text + (f", {unit}" if unit else ""), hint)
    widget = ctk.CTkEntry(
        frame,
        textvariable=app.variable(key),
        width=150,
        height=36,
        fg_color=SURFACE_INNER,
        border_color=BORDER_COLOR,
        font=FONT,
    )
    widget.grid(row=0, column=1, sticky="e")
    app.form_widgets.append(widget)
    return widget


def choice(app, parent, key, text, values, hint=None, command=None):
    frame = row(parent, text, hint)
    widget = DeferredOptionMenu(
        frame,
        variable=app.variable(key),
        values=list(values),
        width=220,
        height=36,
        font=FONT,
        fg_color=SURFACE_INNER,
        button_color=BORDER_COLOR,
        button_hover_color="#334155",
        dropdown_fg_color=SURFACE_CARD,
        dynamic_resizing=False,
        command=command,
    )
    widget.grid(row=0, column=1, sticky="e")
    app.form_widgets.append(widget)
    return widget


def switch(app, parent, key, text, hint=None):
    frame = row(parent, text, hint)
    widget = ctk.CTkSwitch(
        frame,
        text="",
        variable=app.variable(key),
        onvalue="true",
        offvalue="false",
        width=48,
        progress_color=ACCENT_GREEN,
    )
    widget.grid(row=0, column=1, sticky="e")
    app.form_widgets.append(widget)
    return widget


def disclosure(parent, text="Дополнительно"):
    host = ctk.CTkFrame(parent, fg_color="transparent")
    host.pack(fill="x", pady=(0, 16))
    body = ctk.CTkFrame(host, fg_color=SURFACE_INNER, corner_radius=10)
    opened = False

    def toggle():
        nonlocal opened
        opened = not opened
        if opened:
            body.pack(fill="x", pady=(8, 0))
        else:
            body.pack_forget()
        control.configure(text=("▾ " if opened else "▸ ") + text)

    control = button(host, "▸ " + text, toggle)
    control.pack(anchor="w")
    inner = ctk.CTkFrame(body, fg_color="transparent")
    inner.pack(fill="x", padx=16, pady=12)
    return inner
