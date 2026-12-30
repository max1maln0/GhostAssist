"""Dashboard 2.0 composition: widgets on Tk thread, bounded background jobs."""

# ruff: noqa: E402 - protect native imports with the process boundary first.
if __name__ == "__main__":
    from platform_adapters.runtime import guarded_entry

    def _bootstrap(shutdown_notify):
        from ui.dashboard import main

        return main(shutdown_notify)

    raise SystemExit(guarded_entry(_bootstrap))

import signal
import sys
from collections import deque
from queue import Queue
from threading import Event
from time import perf_counter

import customtkinter as ctk

from config.settings import (
    ENV_FILE,
    HOTKEY_LABELS,
    PROFILES,
    Settings,
    format_hotkey,
    load_settings,
    service_signature,
)
from platform_adapters.desktop import SystemAudio, SystemHotkeys
from platform_adapters.runtime import SingleInstance
from ui.dashboard_actions import SettingsActions
from ui.dashboard_components import ScrollablePage, button, label
from ui.dashboard_hotkeys import HotkeyActions
from ui.dashboard_jobs import JobRunner
from ui.dashboard_pages import (
    audio,
    hotkeys,
    overview,
    profiles,
    providers,
    screen,
    system,
)
from ui.dashboard_profiles import ProfileActions
from ui.dashboard_service import ServiceActions
from ui.dashboard_settings import SavedChange, SettingsDraft, cleanup_change
from ui.dashboard_theme import (
    ACCENT_GREEN,
    BG_DARK,
    ERROR,
    SURFACE_CARD,
    TEXT_MUTED,
    VERSION,
)
from ui.tray import Tray
from ui.window_privacy import apply_window_privacy

PAGES = {
    "overview": ("Обзор", overview),
    "providers": ("Провайдеры", providers),
    "audio": ("Аудио и VAD", audio),
    "screen": ("Экран и HUD", screen),
    "hotkeys": ("Горячие клавиши", hotkeys),
    "profiles": ("Профили и память", profiles),
    "system": ("Система", system),
}


class DashboardApp(
    SettingsActions, HotkeyActions, ProfileActions, ServiceActions, ctk.CTk
):
    def __init__(
        self,
        instance=None,
        *,
        settings_path=ENV_FILE,
        profiles_directory=PROFILES,
        start_integrations=True,
        shutdown_notify=None,
    ):
        started = perf_counter()
        ctk.set_appearance_mode("dark")
        super().__init__(fg_color=BG_DARK)
        self.window_privacy = apply_window_privacy(self)
        self.timings = {
            "tk_ms": (perf_counter() - started) * 1000,
            "pages_ms": {},
            "navigation_ms": deque(maxlen=128),
        }
        settings_started = perf_counter()
        self.shutdown_notify = shutdown_notify or (lambda: None)
        self.instance, self.settings_path = instance, settings_path
        self.profiles_directory, self.integrations = (
            profiles_directory,
            start_integrations,
        )
        self.last_error = ""
        try:
            self.settings = load_settings(settings_path)
        except (ValueError, OSError):
            self.settings = Settings.model_construct()
            self.last_error = "Конфигурация недоступна или некорректна. Исправьте .env перед запуском службы."
        self.timings["settings_ms"] = (perf_counter() - settings_started) * 1000
        self.draft = SettingsDraft(self.settings)
        self.variables, self.form_widgets, self.hotkey_buttons = {}, [], {}
        self.provider_controls, self.key_controls, self.tooltips = {}, {}, []
        self.syncing_form = True
        self.profile_dirty, self.profile_original = False, ""
        self.loaded_profile = self.settings.active_profile
        self.probe_revision, self.probe_states = 0, {}
        self.save_jobs, self.probe_jobs, self.device_jobs = (
            JobRunner(),
            JobRunner(),
            JobRunner(),
        )
        self.audio_capture, self.hotkeys = SystemAudio(), SystemHotkeys()
        self.tray_commands, self.service_updates = Queue(64), Queue(32)
        self.exit_requested = Event()
        self.tray, self.dashboard_hotkey = Tray(self._enqueue_tray), None
        self.dashboard_visible, self.capturing_hotkey = True, False
        self.active_hotkey = self.hotkey_capture = None
        self.hotkey_bindings, self.hotkey_warning = {}, False
        self.assistant_process = self.running_settings = self.starting_settings = (
            self.applied
        ) = None
        self.stopping_until = self.start_deadline = None
        self.service_state, self.external_service = "stopped", False
        self.restart_pending = self.closing = self.saving = False
        self.live_state, self.session_counts = None, (0, 0)
        self.conversation_state = None
        self.task_state = "idle"
        self.profile_restart = None
        self.current_page = None
        self.title("GhostAssist")
        scale = self._get_window_scaling()
        width = min(1100, int(self.winfo_screenwidth() / scale) - 40)
        height = min(750, int(self.winfo_screenheight() / scale) - 80)
        self.geometry(f"{width}x{height}+20+20")
        self.minsize(min(760, width), min(520, height))
        self._setup_layout(width)
        self.syncing_form = False
        self.sync_form()
        self.bind("<Configure>", self._resize_footer, add="+")
        self.protocol("WM_DELETE_WINDOW", self.on_closing)
        if self.integrations:
            try:
                self.tray.start()
            except Exception:  # noqa: BLE001 - never hide an unreachable window
                self.set_error(
                    "Значок недоступен. Управляйте приложением из Dashboard."
                )
            self._bind_dashboard_hotkey()
        self.timings["construction_ms"] = (perf_counter() - started) * 1000
        self.after(100, self._poll_process)

    def _setup_layout(self, width):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)
        sidebar = ctk.CTkFrame(self, width=190, corner_radius=0, fg_color=SURFACE_CARD)
        sidebar.grid(row=0, column=0, rowspan=3, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        label(sidebar, "◈ GhostAssist", size=21, bold=True).grid(
            row=0, column=0, padx=18, pady=(26, 4), sticky="ew"
        )
        label(sidebar, "РАБОЧЕЕ ПРОСТРАНСТВО", muted=True, size=10).grid(
            row=1, column=0, padx=18, pady=(0, 26), sticky="ew"
        )
        self.nav_buttons = {}
        for index, (key, (title, _)) in enumerate(PAGES.items(), 2):
            control = button(
                sidebar, title, lambda key=key: self.navigate(key), width=164
            )
            control.grid(row=index, column=0, padx=12, pady=5, sticky="ew")
            control.configure(
                fg_color="transparent",
                text_color=TEXT_MUTED,
                anchor="w",
                border_spacing=12,
                height=40,
            )
            self.nav_buttons[key] = control
        sidebar.grid_rowconfigure(10, weight=1)
        label(
            sidebar,
            "GhostAssist  /  " + VERSION.split(" · ", 1)[0].removeprefix("Stage "),
            muted=True,
            size=11,
        ).grid(row=11, column=0, padx=18, pady=22, sticky="sw")
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=1, sticky="ew", padx=24, pady=(20, 12))
        header.grid_columnconfigure(0, weight=1)
        self.page_title = label(header, "Обзор", size=25, bold=True)
        self.page_title.grid(row=0, column=0, sticky="ew")
        self.run_btn = button(
            header,
            "Запустить службу",
            self._run_or_configure,
            primary=True,
            width=190,
        )
        self.run_btn.grid(row=0, column=1, padx=(10, 0))
        self.status_text = label(header, "● Служба остановлена", muted=True, size=12)
        self.status_text.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.initial_width = width - 190 - 34
        self.content.grid(row=1, column=1, sticky="nsew", padx=(18, 16))
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_propagate(False)
        self.pages = {}
        # StringVars are cheap and keep draft state independent of page widgets.
        for name in type(self.settings).model_fields:
            if not name.endswith("api_key"):
                self.variable(name.upper())
        footer = ctk.CTkFrame(self, fg_color=SURFACE_CARD, corner_radius=0)
        footer.grid(row=2, column=1, sticky="ew")
        footer.grid_columnconfigure(0, weight=1)
        self.change_status = label(footer, "Настройки сохранены", muted=True, size=12)
        self.footer = footer
        self.change_status.grid(
            row=0, column=0, columnspan=3, sticky="ew", padx=20, pady=(12, 8)
        )
        self.save_button = button(
            footer, "Сохранить", self.request_save, primary=True, width=130
        )
        self.cancel_button = button(
            footer, "Отменить правки", self.discard_changes, width=165
        )
        self.apply_button = button(
            footer, "Применить и перезапустить", self.apply_and_restart, width=245
        )
        for column, control in enumerate(
            (self.save_button, self.cancel_button, self.apply_button)
        ):
            control.grid(
                row=1,
                column=column,
                padx=(20 if column == 0 else 6, 20 if column == 2 else 0),
                pady=(0, 14),
                sticky="w" if column == 0 else "e",
            )
        self.variable("ACTIVE_PROFILE")
        self.navigate("overview")

    def _run_or_configure(self):
        if not self._service_running() and not self.settings.has_api_key:
            self.navigate("providers")
            return
        self.toggle_assistant_process()

    def destroy(self):
        if getattr(self, "destroying", False):
            return
        self.destroying = True
        # Tcl timers can otherwise retain deleted widget callbacks across roots.
        for callback in self.tk.call("after", "info"):
            self.tk.call("after", "cancel", callback)
        super().destroy()
        # A Tcl variable trace outlives its widgets. Remove our form bindings on
        # the Tk thread while this interpreter still exists.
        for variable in self.variables.values():
            for modes, command in variable.trace_info():
                variable.trace_remove(modes, command)
        # CTk 5.2 keeps even destroyed roots in these two process-wide caches.
        appearance, scaling = ctk.AppearanceModeTracker, ctk.ScalingTracker
        if self in getattr(appearance, "app_list", ()):
            appearance.app_list.remove(self)
            if not appearance.app_list:
                appearance.update_loop_running = False
        getattr(scaling, "window_dpi_scaling_dict", {}).pop(self, None)
        if not scaling.window_widgets_dict:
            scaling.update_loop_running = False

    def _resize_footer(self, event):
        if event.widget is not self:
            return
        narrow = self.winfo_width() / self._get_window_scaling() < 1020
        if narrow == getattr(self, "_footer_narrow", None):
            return
        self._footer_narrow = narrow
        self.apply_button.grid_configure(
            row=2 if narrow else 1,
            column=0 if narrow else 2,
            columnspan=3 if narrow else 1,
            sticky="e",
        )

    def ensure_page(self, page):
        if page in self.pages:
            return self.pages[page]
        started = perf_counter()
        frame = ScrollablePage(self.content, fg_color=BG_DARK, corner_radius=0)
        previous_sync = self.syncing_form
        previous_widgets = len(self.form_widgets)
        self.syncing_form = True
        try:
            PAGES[page][1].build(self, frame)
            frame.finish_build()
        except Exception:
            del self.form_widgets[previous_widgets:]
            if page == "providers":
                self.provider_controls.clear()
                self.key_controls.clear()
            if page == "hotkeys":
                self.hotkey_buttons.clear()
            frame._parent_frame.destroy()
            raise
        finally:
            self.syncing_form = previous_sync
        self.pages[page] = frame
        if page == "profiles":
            self._load_profiles_list()
            self.load_selected_profile(
                self.variable("ACTIVE_PROFILE").get(), save=False
            )
        elif page == "audio":
            self.device_combo.set(self.variable("AUDIO_DEVICE").get() or "По умолчанию")
            if self.integrations:
                self._refresh_devices()
        self._summary_snapshot = None
        if page == "providers":
            self.refresh_key_states()
        self.timings["pages_ms"][page] = (perf_counter() - started) * 1000
        return frame

    def navigate(self, page):
        if page not in PAGES or page == self.current_page:
            return
        if self.current_page == "profiles" and not self.guard_profile():
            return
        started = perf_counter()
        self._end_hotkey_capture()
        try:
            frame = self.ensure_page(page)
        except Exception:  # noqa: BLE001 - keep the current page usable
            self.set_error(
                "Не удалось открыть страницу. Предыдущая страница сохранена."
            )
            return
        previous = self.current_page
        if previous is not None:
            # Move focus off the editor that is about to be covered.
            self.pages[previous].active = False
            self.content.focus_set()
            self.nav_buttons[previous].configure(
                fg_color="transparent", text_color=TEXT_MUTED
            )
        frame.show()
        self.current_page = page
        self.page_title.configure(text=PAGES[page][0])
        self.nav_buttons[page].configure(fg_color="#103934", text_color="#62EBC3")
        self._update_footer()
        self.refresh_summary()
        self.timings["navigation_ms"].append((perf_counter() - started) * 1000)

    def _update_footer(self):
        # Keep settings actions out of the way during a conversation.
        clean = not (self.draft.changes or self.saving or self.last_error)
        show = not clean or self._restart_needed()
        if show == getattr(self, "_show_footer", None):
            return
        self._show_footer = show
        if show:
            self.footer.grid()
        else:
            self.footer.grid_remove()

    def _restart_needed(self):
        return bool(
            self.applied
            and (
                self.applied["signature"] != service_signature(self.settings)
                or (
                    self.profile_restart is not None
                    and self.profile_restart is self.assistant_process
                )
            )
        )

    def set_error(self, text):
        self.last_error = text or "Не удалось выполнить операцию."
        self.refresh_summary()

    def clear_error(self):
        self.last_error = ""
        self.refresh_summary()

    def set_saving(self, value):
        self.saving = value
        state = "disabled" if value else "normal"
        for widget in [
            *self.form_widgets,
            *self.hotkey_buttons.values(),
            self.save_button,
            self.cancel_button,
            self.apply_button,
            *(
                [self.profile_selector, self.legend_textbox]
                if "profiles" in self.pages
                else []
            ),
            *(controls[0] for controls in self.key_controls.values()),
        ]:
            widget.configure(state=state)
        self.refresh_summary()

    def refresh_summary(self):
        if not hasattr(self, "room_buttons"):
            return
        snapshot = (
            self.external_service,
            self.service_state,
            self.saving,
            id(self.settings),
            tuple(self.draft.changes.items()),
            self.last_error,
            self.session_counts,
            tuple(self.live_state or ()),
            self.conversation_state,
            self.task_state,
            id(self.running_settings),
            id(self.profile_restart),
            bool(self.dashboard_hotkey),
            self.applied and self.applied["signature"],
        )
        if snapshot == getattr(self, "_summary_snapshot", None):
            return
        self._summary_snapshot = snapshot
        if "providers" in self.pages:
            self.refresh_provider_info()
        state = "external" if self.external_service else self.service_state
        text = {
            "stopped": "Служба остановлена",
            "starting": "Запуск службы и регистрация горячих клавиш…",
            "running": "Служба готова · горячие клавиши активны",
            "stopping": "Остановка службы…",
            "error": "Ошибка службы",
            "external": "Служба запущена отдельно",
        }[state]
        self.status_text.configure(
            text="● " + text,
            text_color=ACCENT_GREEN if state == "running" else TEXT_MUTED,
        )
        owned = self._service_running()
        self.run_btn.configure(
            text="Остановить службу"
            if owned
            else "Запустить службу"
            if self.settings.has_api_key
            else "Настроить ключ",
            fg_color="#512738" if owned else ACCENT_GREEN,
            hover_color="#723045" if owned else "#059669",
            text_color="#ffbbc6" if owned else "#021c14",
            state="disabled"
            if state in ("starting", "stopping", "external") or self.saving
            else "normal",
        )
        overview.render(self, state)
        if "audio" in self.pages:
            mode, activity = self.conversation_state or ("—", "idle")
            activity_label = {
                "idle": "остановлен",
                "paused": "пауза",
                "listening": "захват активен",
            }[activity]
            self.conversation_label.configure(
                text=f"{overview.MODES.get(mode, mode)} · {activity_label}"
            )
        session = f"Сессия  TEST {self.session_counts[0]} · INTERVIEW {self.session_counts[1]}"
        if "profiles" in self.pages:
            self.memory_status.configure(text=session + " · история только в RAM")
        if "screen" in self.pages:
            self.hud_status.configure(
                text=(
                    f"HUD: {'виден' if self.live_state[1] else 'скрыт'} · {'сверху' if self.live_state[2] else 'снизу'}"
                    if self.live_state
                    else "Статус HUD недоступен до запуска управляемой службы"
                )
            )
            for control in self.hud_buttons:
                control.configure(state="normal" if state == "running" else "disabled")
            self.screen_hotkeys.configure(
                text=" · ".join(
                    f"{HOTKEY_LABELS[key.lower()]}: {format_hotkey(getattr(self.running_settings or self.settings, key.lower()))}"
                    for key in ("HOTKEY_SCREEN", "HOTKEY_SNIP", "HOTKEY_HUD")
                )
            )
        diagnostic = self.last_error or "Ошибок не зарегистрировано"
        if "system" in self.pages:
            self.system_error.configure(
                text=diagnostic, text_color=ERROR if self.last_error else TEXT_MUTED
            )
        dirty = len(self.draft.changes)
        pending = self._restart_needed()
        self._update_footer()
        status_prefix = (
            "Последняя ошибка: " + self.last_error + "\n" if self.last_error else ""
        )
        self.change_status.configure(
            text=status_prefix
            + (
                "Сохранение…"
                if self.saving
                else f"Несохранённых полей: {dirty}"
                if dirty
                else "Сохранено · для службы требуется «Применить и перезапустить»"
                if pending
                else "Настройки сохранены"
            ),
            text_color=ERROR if self.last_error else TEXT_MUTED,
        )
        if "system" in self.pages:
            self.configuration_status.configure(
                text=f"Схема {self.settings.schema_version} · переменные окружения имеют приоритет над .env"
            )
        if "hotkeys" in self.pages:
            self.hotkey_runtime_status.configure(
                text="Dashboard: hook активен"
                if self.dashboard_hotkey
                else "Dashboard: hook не зарегистрирован"
            )

    def _bind_dashboard_hotkey(self):
        snapshot = self.settings.model_copy(deep=True)

        def prepare():
            started = perf_counter()
            try:
                listener = self._create_dashboard_hotkey(snapshot)
            except OSError:
                listener = self._create_dashboard_hotkey(snapshot)
            return listener, (perf_counter() - started) * 1000

        def finished(result, error):
            if error:
                self.set_error(
                    "Разрешите «Мониторинг ввода» в macOS, затем перезапустите GhostAssist."
                    if sys.platform == "darwin"
                    else "Не удалось зарегистрировать глобальную клавишу Dashboard."
                )
            else:
                listener, elapsed = result
                self.timings["hooks_ms"] = elapsed
                self._replace_dashboard_hotkey(listener)

        self.save_jobs.submit(
            prepare,
            finished,
            lambda result: (
                cleanup_change(SavedChange(snapshot, result[0])) if result else None
            ),
        )


def main(shutdown_notify=None):
    instance = SingleInstance("dashboard")
    if not instance.primary:
        try:
            instance.activate()
        finally:
            instance.close()
        return
    try:
        app = DashboardApp(instance, shutdown_notify=shutdown_notify)

        def interrupted(*_):
            app.shutdown_notify()
            app.exit_requested.set()

        previous_signal = signal.signal(signal.SIGINT, interrupted)
        try:
            app.mainloop()
        finally:
            signal.signal(signal.SIGINT, previous_signal)
    finally:
        instance.close()
