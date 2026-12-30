"""One operational view of the child process. No transcript or key travels over IPC."""

import sys

import customtkinter as ctk

from config.settings import format_hotkey
from ui.dashboard_components import button, label
from ui.dashboard_theme import (
    ACCENT_GREEN,
    BORDER_COLOR,
    ERROR,
    SURFACE_CARD,
    TEXT,
    TEXT_MUTED,
)

TASKS = {
    "recording": "Записываю вопрос",
    "review": "Проверьте текст в окне подтверждения",
    "processing": "Обрабатываю запрос",
    "streaming": "Готовлю ответ для HUD",
    "selecting": "Выделите область экрана",
}
MODES = {
    "push_to_talk": "Вручную",
    "live_auto": "Live Auto",
    "live_manual": "Live Manual",
}


def _block(parent, color=SURFACE_CARD, border=BORDER_COLOR):
    panel = ctk.CTkFrame(
        parent, fg_color=color, border_color=border, border_width=1, corner_radius=16
    )
    panel.pack(fill="x", pady=(0, 12))
    body = ctk.CTkFrame(panel, fg_color="transparent")
    body.pack(fill="x", padx=20, pady=16)
    return body


def _set(widget, **changes):
    delta = {key: value for key, value in changes.items() if widget.cget(key) != value}
    if delta:
        widget.configure(**delta)


def build(app, parent):
    room = _block(parent, "#0C2128", "#1B454A")
    room.grid_columnconfigure(0, weight=1)
    app.capture_badge = label(room, "", size=12, bold=True)
    app.capture_badge.grid(row=0, column=0, sticky="ew")
    app.overview_status = label(room, "", size=22, bold=True)
    app.overview_status.grid(row=1, column=0, sticky="ew", pady=(3, 0))
    app.mode_button = button(room, "", lambda: app.send_service(b"M"), width=148)
    app.mode_button.grid(row=0, column=1, rowspan=2, sticky="e", padx=(8, 0))
    app.guidance = label(room, "", muted=True, size=13)
    app.guidance.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(7, 14))

    actions = ctk.CTkFrame(room, fg_color="transparent")
    actions.grid(row=3, column=0, columnspan=2, sticky="ew")
    app.room_buttons = {}
    for col in range(3):
        actions.grid_columnconfigure(col, weight=1, uniform="control")
    for idx, (cmd, title) in enumerate(
        (
            (b"T", "Записать вопрос"),
            (b"B", "Начать Live"),
            (b"C", "Отменить задачу"),
            (b"A", "Ответить"),
            (b"P", "Пауза"),
            (b"L", "Включить Auto"),
        )
    ):

        def dispatch(code=cmd):
            active = (app.conversation_state or ("", "idle"))[1] != "idle"
            app.send_service(b"E" if code == b"B" and active else code)

        control = button(actions, title, dispatch, width=118)
        control.grid(
            row=idx // 3,
            column=idx % 3,
            padx=(0 if idx % 3 == 0 else 4, 0 if idx % 3 == 2 else 4),
            pady=(0, 8),
            sticky="ew",
        )
        app.room_buttons[cmd] = control
    app.shortcuts = label(room, "", size=12, muted=True)
    app.shortcuts.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(3, 0))

    config = _block(parent)
    config.grid_columnconfigure(0, weight=1)
    app.source_title = label(config, "", size=12, bold=True)
    app.source_title.grid(row=0, column=0, sticky="ew")
    app.session_status = label(config, "", size=12, muted=True)
    app.session_status.configure(width=190, anchor="e")
    app.session_status.grid(row=0, column=0, columnspan=2, sticky="e")
    app.details = {}
    for i, (page, title) in enumerate(
        (("providers", "Модели"), ("audio", "Звук"), ("profiles", "Профиль")), 1
    ):
        field = label(config, "", size=13)
        field.grid(row=i, column=0, sticky="ew", pady=4, padx=(0, 8))
        link = button(
            config, title + "  ›", lambda page=page: app.navigate(page), width=118
        )
        link.configure(height=30)
        link.grid(row=i, column=1, sticky="e", pady=3)
        app.details[page] = field
    app.overview_error = label(config, "", muted=True, size=12)
    app.overview_error.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(7, 0))


def render(app, state):
    running = state == "running"
    known = not app.external_service and (
        not running or app.running_settings is not None
    )
    settings = app.running_settings or app.settings
    ready = settings.has_api_key
    mode, activity = app.conversation_state or (settings.audio_mode, "idle")
    task = app.task_state
    live = activity != "idle"
    recording = (
        bool(app.live_state and app.live_state[3])
        or task == "recording"
        or activity == "listening"
    )
    muted = activity == "paused"
    vad = recording and not live and task != "recording"
    context = app.live_state[0] if app.live_state else None
    status = TASKS.get(task) or (
        "Live на паузе"
        if muted
        else "Слушаю разговор"
        if live
        else "VAD слушает"
        if vad
        else "Можно задать вопрос"
    )
    guidance = "Запись начнётся только по вашей команде. Получите согласие участников."
    missing_input = (
        sys.platform == "darwin"
        and settings.audio_source == "loopback"
        and not settings.audio_device
    )
    if not running:
        status = {
            "starting": "Подключаю службу…",
            "stopping": "Завершаю работу…",
            "external": "Внешняя служба",
            "error": "Служба недоступна",
        }.get(state, "Начало сессии")
        if state == "starting":
            guidance = "Проверяю настройки и регистрирую горячие клавиши."
        elif state == "stopping":
            guidance = "Останавливаю запись и освобождаю устройства."
        elif state == "external":
            guidance = (
                "Управление доступно в том экземпляре, из которого запущена служба."
            )
        elif not ready:
            guidance = "Сначала настройте ключ API. После этого можно запустить службу."
        else:
            guidance = "Запустите службу, чтобы записать вопрос или начать Live."
    elif not known:
        guidance = "Параметры службы изменились при запуске. Проверьте конфигурацию и перезапустите службу."
    elif task == "recording":
        guidance = "Нажмите «Завершить запись» для распознавания или отмените задачу."
    elif task == "review":
        guidance = "Можно исправить вопрос перед отправкой или отменить задачу."
    elif task != "idle":
        guidance = "Результат появится в HUD. При необходимости отмените задачу."
    elif muted:
        guidance = "Захват остановлен. Продолжите разговор или завершите Live."
    elif live:
        guidance = (
            "Live отвечает на вопросы автоматически."
            if mode == "live_auto"
            and settings.live_auto_answer
            and settings.live_detect_questions
            else "Нажмите «Ответить», чтобы разобрать последнюю реплику."
        )
    elif vad:
        guidance = "Речь разбивается на реплики. Отмена остановит мониторинг."
    elif missing_input:
        guidance = "В разделе «Аудио и VAD» выберите виртуальный вход Mac или микрофон."
    badge = (
        "●  ИДЁТ ЗАПИСЬ"
        if recording
        else "●  ПАУЗА"
        if muted
        else "●  БЕЗ ЗАПИСИ"
        if running
        else "СЕССИЯ"
    )
    if known:
        badge += "    /    " + ("VAD" if vad else MODES[mode])
    _set(app.capture_badge, text=badge, text_color=ERROR if recording else ACCENT_GREEN)
    _set(app.overview_status, text=status)
    _set(app.guidance, text=guidance)
    _set(
        app.mode_button,
        text={"TEST": "Тест  ⇄", "INTERVIEW": "Интервью  ⇄"}.get(
            context,
            (
                "Старт · Интервью"
                if settings.start_mode == "INTERVIEW"
                else "Старт · Тест"
            )
            if known and not running
            else "Сменить режим",
        ),
        state="normal"
        if running and context and not vad and task == "idle"
        else "disabled",
    )
    idle = task == "idle"
    start_audio = idle and not recording and known and not missing_input
    enabled = {
        b"T": (start_audio and not live) or task == "recording",
        b"B": live or start_audio,
        b"P": live,
        b"A": activity == "listening" and idle,
        b"L": idle and known and not vad,
        b"C": not idle or recording or live,
    }
    titles = {
        b"T": "Завершить запись" if task == "recording" else "Записать вопрос",
        b"B": "Остановить Live" if live else "Начать Live",
        b"P": "Продолжить" if muted else "Пауза",
        b"L": "Включить Manual" if mode == "live_auto" else "Включить Auto",
    }
    for cmd, control in app.room_buttons.items():
        enabled_now = running and enabled[cmd]
        primary = enabled_now and cmd == (b"A" if live else b"T")
        _set(
            control,
            state="normal" if enabled_now else "disabled",
            text=titles.get(cmd, control.cget("text")),
            fg_color=ACCENT_GREEN if primary else BORDER_COLOR,
            text_color="#032419" if primary else TEXT,
        )
    keys = (
        (("Ответ", settings.hotkey_live_answer), ("Пауза", settings.hotkey_live_pause))
        if live
        else (("Запись", settings.hotkey_audio), ("Live", settings.hotkey_live))
    )
    _set(
        app.shortcuts,
        text="     ·     ".join(
            f"{title}   {format_hotkey(key)}"
            for title, key in (*keys, ("Отмена", settings.hotkey_cancel))
        )
        if known
        else "Сочетания службы неизвестны",
    )
    _set(
        app.source_title,
        text="АКТИВНЫЕ НАСТРОЙКИ" if running else "СОХРАНЁННЫЕ НАСТРОЙКИ",
        text_color=TEXT_MUTED,
    )
    _set(
        app.session_status,
        text=f"Тест  {app.session_counts[0]}    /    Интервью  {app.session_counts[1]}"
        if running
        else "",
    )
    bindings = app.applied or {
        key: settings.resolve_binding(key) for key in ("generation", "transcription")
    }
    ai = (
        "Ответ  ·  "
        + bindings["generation"][1]
        + "\nWAV  ·  "
        + bindings["transcription"][1]
    )
    if (
        known
        and bindings["transcription"][0] == "gemini"
        and settings.gemini_live_enabled
    ):
        ai += "\nLive  ·  " + settings.gemini_live_model
    audio = "Микрофон" if settings.audio_source == "microphone" else "Системный звук"
    device = settings.audio_device or (
        "выберите вход" if missing_input else "по умолчанию"
    )
    profile = (
        "Учебный пример"
        if settings.active_profile.casefold() == "example_legend.md"
        else settings.active_profile
    )
    memory = (
        f"глубина памяти · {settings.memory_depth}"
        if settings.memory_enabled
        else "память выключена"
    )
    _set(
        app.details["providers"],
        text=ai if not app.external_service else "Модели неизвестны",
    )
    _set(
        app.details["audio"],
        text=f"{audio}  ·  {device}" if known else "Источник звука неизвестен",
    )
    _set(
        app.details["profiles"],
        text=f"{profile}  ·  {memory}" if known else "Профиль неизвестен",
    )
    _set(
        app.overview_error,
        text=app.window_privacy.warning
        or "Запросы передаются выбранным AI-провайдерам. История остаётся в памяти.",
        text_color="#FBCB82" if app.window_privacy.warning else TEXT_MUTED,
    )
