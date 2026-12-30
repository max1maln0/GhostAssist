import sys

from ui.dashboard_components import (
    DeferredOptionMenu,
    button,
    card,
    choice,
    entry,
    label,
    row,
    switch,
)
from ui.dashboard_theme import BORDER_COLOR, SURFACE_INNER


def build(app, parent):
    live = card(
        parent,
        "Live Conversation",
        "Запускайте захват только с необходимым согласием участников. "
        "Сохраните и примените параметры перед началом сессии.",
    )
    choice(
        app,
        live,
        "AUDIO_MODE",
        "Режим при запуске",
        ("push_to_talk", "live_manual", "live_auto"),
        "Клавиша записи задаётся на странице горячих клавиш. Live в режиме push_to_talk запускается как Manual.",
    )
    app.conversation_label = label(live, "Live остановлен", muted=True)
    app.conversation_label.pack(fill="x", pady=8)
    for title, command in (
        ("Начать Live", b"B"),
        ("Пауза / продолжить", b"P"),
        ("Остановить Live", b"E"),
        ("Ответить на реплику", b"A"),
    ):
        button(
            live, title, lambda command=command: app.send_service(command), width=220
        ).pack(anchor="w", pady=3)
    switch(app, live, "PUSH_TO_TALK_REVIEW", "Редактировать текст после записи")
    switch(app, live, "LIVE_DETECT_QUESTIONS", "Распознавать вопросы в Auto")
    switch(app, live, "LIVE_AUTO_ANSWER", "Автоматически отвечать в Auto")
    switch(app, live, "LIVE_SHOW_INTERIM", "Показывать промежуточный текст")
    entry(app, live, "LIVE_QUESTION_WAIT_MS", "Пауза перед ответом", "мс")
    entry(app, live, "LIVE_QUEUE_SIZE", "Максимум ожидающих ответов", "")
    entry(app, live, "LIVE_SESSION_SECONDS", "Максимальная длительность Live", "с")
    entry(
        app,
        live,
        "LIVE_REQUEST_LIMIT",
        "Лимит запросов за сессию",
        "",
        "Отдельный счётчик для ответов и пакетных WAV. Для Gemini Live действует лимит времени.",
    )
    recognition = card(parent, "Распознавание речи")
    choice(app, recognition, "TRANSCRIPTION_LANGUAGE", "Язык", ("auto", "ru", "en"))
    switch(
        app,
        recognition,
        "GEMINI_LIVE_ENABLED",
        "Потоковая транскрипция Gemini",
        "OpenAI и резервный режим используют модель WAV из раздела «Провайдеры».",
    )
    choice(
        app,
        recognition,
        "GEMINI_LIVE_MODEL",
        "Модель Gemini Live",
        ("gemini-3.5-transcribe-live",),
    )
    body = card(
        parent,
        "Устройство захвата",
        "Мониторинг начинается только после вашего действия. Учитывайте согласие участников разговора",
    )

    def source_changed(_):
        app.variable("AUDIO_DEVICE").set("")
        app.device_combo.set("По умолчанию")
        if app.integrations:
            app._refresh_devices()

    choice(
        app,
        body,
        "AUDIO_SOURCE",
        "Источник",
        ("loopback", "microphone"),
        "loopback — выберите виртуальный вход, на который направлен звук Mac. В списке есть и обычные микрофоны. Для микрофона выберите microphone."
        if sys.platform == "darwin"
        else "loopback — системный звук, microphone — микрофон.",
        command=source_changed,
    )
    app.variable("AUDIO_DEVICE")
    device_row = row(body, "Устройство")
    app.device_combo = DeferredOptionMenu(
        device_row,
        values=["По умолчанию"],
        width=220,
        height=36,
        fg_color=SURFACE_INNER,
        button_color=BORDER_COLOR,
        dynamic_resizing=False,
        command=app.device_selected,
    )
    app.device_combo.grid(row=0, column=1, sticky="e")
    app.form_widgets.append(app.device_combo)
    app.refresh_devices_button = button(
        body, "Обновить устройства", app._refresh_devices, width=220
    )
    app.refresh_devices_button.pack(anchor="w", pady=(8, 4))
    app.check_device_button = button(
        body, "Проверить аудиоустройство", app._check_audio_device, width=220
    )
    app.check_device_button.pack(anchor="w", pady=(4, 4))
    app.device_status = label(body, "Список ещё не обновлён", muted=True, size=12)
    app.device_status.pack(fill="x")
    entry(
        app,
        body,
        "AUDIO_MAX_SECONDS",
        "Максимальная ручная запись",
        "с",
        "От 1 до 60 секунд",
    )
    entry(
        app,
        body,
        "AUDIO_MAX_MIB",
        "Лимит аудиобуфера",
        "МиБ",
        "От 1 до 12 МиБ; очередь VAD остаётся ограниченной",
    )
    vad = card(
        parent,
        "Детектор речи VAD",
        "Захват продолжает работать во время обработки сегментов; реплики обрабатываются по FIFO",
    )
    switch(
        app, vad, "VAD_ENABLED", "Использовать прежний VAD при запуске через Mouse 5"
    )
    choice(
        app,
        vad,
        "VAD_SENSITIVITY",
        "Чувствительность детектора",
        ("0", "1", "2", "3"),
        "WebRTC: 0 — мягкая фильтрация, 3 — наиболее строгая",
    )
    entry(
        app,
        vad,
        "VAD_MIN_SPEECH_MS",
        "Минимальная речь",
        "мс",
        "30–3000 мс: короткие импульсы не становятся репликами",
    )
    entry(app, vad, "VAD_SILENCE_MS", "Пауза для завершения фразы", "мс", "100–5000 мс")
    entry(
        app,
        vad,
        "VAD_MAX_SECONDS",
        "Максимальный сегмент",
        "с",
        "1–60 с; также ограничен размером PCM-буфера",
    )
    switch(
        app,
        vad,
        "AUTO_SEND_TRANSCRIPT",
        "Автоматически отправлять распознанный текст",
        "При выключении текст можно проверить и отредактировать до отправки",
    )
