# Конфигурация GhostAssist

Настройки описаны в `config/settings.py`. Приоритет — аргументы Settings, переменные окружения, корневой `.env`, значения по умолчанию. Формат UTF-8, допустим BOM. Служба и Dashboard ищут файл рядом с проектом. Редактируйте файл при остановленных процессах. В Dashboard сохранение записывает только изменённые поля, а **Применить и перезапустить** обновляет снимок службы. При конфликте с переменной окружения Dashboard показывает имя поля.

Файл без версии или версии 1 валидируется и мигрирует на 2. Неизвестная или повторённая версия блокирует загрузку. Сохранение выполняется под блокировкой `.env.lock` с атомарной заменой и сохранением Windows DACL существующего файла. На Windows новый файл наследует разрешения каталога. Процессы одной Windows-сессии ожидают именованный mutex до получения файловой блокировки с общим предельным временем. На macOS используется flock, при замене права ограничиваются доступом владельца. Если после сбоя остался backup, закройте процессы и восстановите исходный файл локально. Staging и backup исключены из Git и содержат читаемые данные. Не удаляйте sidecar при работающих процессах. Markdown-профили не мигрируются.

## Привязки, профиль и общие параметры

| Поле | Тип, значение по умолчанию и допустимые значения |
| --- | --- |
| `SCHEMA_VERSION` | int, 2. Legacy без поля и 1 мигрируют |
| `AI_PROVIDER` | enum, gemini. Legacy fallback привязок |
| `GEMINI_API_KEY`, `OPENAI_API_KEY` | SecretStr, пусто. Нужен ключ каждого выбранного провайдера |
| `GEMINI_MODEL` | непустая строка, gemini-3.5-flash-lite. Legacy модель Gemini |
| `GENERATION_PROVIDER`, `TRANSCRIPTION_PROVIDER` | gemini/openai, отсутствующее поле наследует AI_PROVIDER |
| `GENERATION_MODEL`, `TRANSCRIPTION_MODEL` | непустая строка или отсутствует. Наследует Gemini legacy модель или OpenAI default соответствующей роли |
| `START_MODE` | TEST по умолчанию или INTERVIEW. Режим для экрана и Live после запуска службы |
| `BRIEF_ANSWERS` | bool false. В INTERVIEW добавляет просьбу об ответе в 2–3 предложениях |
| `ACTIVE_PROFILE` | имя Markdown в config/profiles, example_legend.md. Пути и зарезервированные имена Windows отклоняются |
| `MEMORY_ENABLED`, `MEMORY_DEPTH` | bool true, int 6 в диапазоне 1–10 |
| `CROP_WIDTH`, `CROP_HEIGHT` | int 1280 и 720, пределы 160–7680 и 120–4320 |
| `REQUEST_TIMEOUT` | float 12 с, 0,1–60 |
| `TASK_TIMEOUT` | float 30 с, 0,1–120 |
| `CLOSE_TO_TRAY` | bool true. Крестик скрывает Dashboard в трей |

## Аудио, Live и VAD

| Поле | Тип, значение по умолчанию и допустимые значения |
| --- | --- |
| `AUDIO_MODE` | enum push_to_talk, live_manual, live_auto. По умолчанию push_to_talk |
| `AUDIO_SOURCE` | enum loopback, microphone. По умолчанию loopback |
| `AUDIO_DEVICE` | строка, точное имя. Пустое значение выбирает системное устройство, кроме loopback на Mac, где требуется виртуальный вход |
| `AUDIO_MAX_SECONDS`, `AUDIO_MAX_MIB` | float 60 с (1–60), int 12 МиБ (1–12) |
| `PUSH_TO_TALK_REVIEW` | bool false. Опциональное окно редактирования для Ctrl+Shift+F11 |
| `TRANSCRIPTION_LANGUAGE` | enum auto, ru, en. По умолчанию auto |
| `GEMINI_LIVE_ENABLED`, `GEMINI_LIVE_MODEL` | bool true, единственный Live ID gemini-3.5-transcribe-live |
| `LIVE_SHOW_INTERIM` | bool true. Показ промежуточного текста при наличии |
| `LIVE_DETECT_QUESTIONS`, `LIVE_AUTO_ANSWER` | bool true. Локальное распознавание и отправка в Auto |
| `LIVE_QUESTION_WAIT_MS` | int 550 мс, 150–3000 |
| `LIVE_QUEUE_SIZE` | int 4, 1–16. Отдельно ограничивает WAV, финальные реплики и очередь ответов |
| `LIVE_SESSION_SECONDS` | int 900 с, 10–3600. Включает время паузы |
| `LIVE_REQUEST_LIMIT` | int 100, 1–1000. Считается отдельно для WAV и ответов, не отражает биллинг |
| `VAD_ENABLED`, `AUTO_SEND_TRANSCRIPT` | bool false. Прежний сценарий Mouse 5 |
| `VAD_MIN_SPEECH_MS`, `VAD_SILENCE_MS` | int 300 мс (30–3000) и 900 мс (100–5000) |
| `VAD_MAX_SECONDS`, `VAD_SENSITIVITY` | int 30 с (1–60), int 2 (0–3). Live использует серверную паузу и два уровня чувствительности |

Live PCM ограничен 64 входными блоками. Очередь WAV дополнительно ограничена половиной `AUDIO_MAX_MIB`, а сегмент WebRTC — примерно одной пятой. Слот interim хранит последнее значение. Ограничения буферов не включают все временные копии SDK. Детектор ждёт debounce после последнего финала или продолжения речи, объединяет финалы в окне max(4 с, 4 × debounce) и подавляет точные нормализованные повторы в окне 30 с с ограниченным кэшем.

## Хоткеи

Все значения — строки в синтаксисе pynput. Системные и конфликтующие назначения отклоняются. Неявные Live-комбинации при конфликте ищут свободный Ctrl+Alt+F1…F12, затем Ctrl+Alt+Shift+F1…F12. Оба набора исключают F4. Сверяйте фактические сочетания в Dashboard.

| Поле | Значение по умолчанию |
| --- | --- |
| `HOTKEY_DASHBOARD` | `<ctrl>+<shift>+<f9>` |
| `HOTKEY_SCREEN` | `<alt>+q` |
| `HOTKEY_SNIP` | `<alt>+s` |
| `HOTKEY_AUDIO` | `<ctrl>+<shift>+<f11>` |
| `HOTKEY_MODE` | `<alt>+m` |
| `HOTKEY_HUD` | `<alt>+x` |
| `HOTKEY_DOCK` | `<alt>+<down>` |
| `HOTKEY_CANCEL` | `<ctrl>+<shift>+<f12>` |
| `HOTKEY_PAGE_UP` | `<alt>+<page_up>` |
| `HOTKEY_PAGE_DOWN` | `<alt>+<page_down>` |
| `HOTKEY_LIVE` | `<ctrl>+<shift>+<f6>` |
| `HOTKEY_LIVE_PAUSE` | `<ctrl>+<shift>+<f7>` |
| `HOTKEY_LIVE_ANSWER` | `<ctrl>+<shift>+<f8>` |
| `HOTKEY_LIVE_MODE` | `<ctrl>+<shift>+<f10>` |

## Модели, ограничения и повторы

| Канал | Точные ID в приложении | Политика |
| --- | --- | --- |
| Gemini generation и WAV | gemini-3.5-flash-lite, gemini-3.1-flash-lite, gemini-3.6-flash | Текст/JPEG/WAV по роли. Inline лимит приложения 20 000 000 байт с учётом запроса. Резервные модели только внутри Gemini |
| Gemini Live | gemini-3.5-transcribe-live | Отдельный PCM WebSocket. До трёх соединений на запуск источника. После отказа — WAV выбранной привязки |
| OpenAI generation | gpt-5.6-terra | Responses SSE. Лимит входа 20 000 000 байт и запроса 40 000 000 байт |
| OpenAI WAV | gpt-transcribe | Audio Transcriptions, PCM WAV до 25 000 000 байт |

ID подтверждает поддержку формата приложением. Доступ и квоты проверяются в проекте. Gemini batch прекращает перебор при ошибках авторизации. При 404, 408, 429, 5xx, сетевых сбоях или неудачном ответе может перейти на следующую совместимую Gemini-модель. OpenAI использует до трёх попыток той же модели внутри общего бюджета для временных ошибок. Повтор может очистить частичный текст в HUD и выполнить дополнительный сетевой запрос. Обычный ответ имеет бюджет `TASK_TIMEOUT`, Ctrl+Shift+F11 без review получает общий предел захвата плюс два бюджета обработки. Live использует `REQUEST_TIMEOUT` при открытии соединения и отправке PCM, общий срок — `LIVE_SESSION_SECONDS`. [OpenAI](OPENAI_PROVIDER.md) · [Registry](PROVIDER_REGISTRY.md) · [Пример dotenv](../../.env.example)
