"""UI-independent scenarios. Public commands and poll run on one consumer thread."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from threading import Event
from time import monotonic
from uuid import UUID

from core.audio_queue import AudioError, SegmentQueue
from core.context_manager import ContextManager
from core.contracts import CancellationSignal, TaskError, TaskRequest, TaskStatus
from core.diagnostics import diagnostic_message
from core.live_audio import TERMINAL_ERRORS, AudioMode, LiveAudio
from core.orchestrator import AwaitInput, Lifecycle, TaskFailure
from core.platform_contracts import ScreenCaptureError
from core.provider_contracts import ProviderError
from core.question_detector import QuestionDetector, words
from core.session_manager import SessionManager


class ViewKind(str, Enum):
    DISPLAY = "display"
    SELECT = "select"
    REVIEW = "review"
    DISMISS = "dismiss"


@dataclass(frozen=True)
class ViewEvent:
    kind: ViewKind
    task_id: UUID | None = None
    text: str | None = field(default=None, repr=False)
    status: str | None = None
    diagnostic: tuple[str, str] | None = None


@dataclass
class Operation:
    request: TaskRequest
    kind: str
    mode: str
    generation: int
    prompt: str = field(repr=False)
    history: tuple = field(repr=False)
    stop: Event = field(default_factory=Event)
    question: str | None = field(default=None, repr=False)
    discard: bool = False
    queued_at: float = 0
    first_chunk: bool = False
    stage: str = "task"
    auto_submit: bool = False


class ApplicationController:
    def __init__(self, settings, dependencies):
        self.settings = settings
        self.dependencies = dependencies
        self.orchestrator = dependencies.orchestrator
        self.context = ContextManager(settings)
        self.sessions = SessionManager(depth=settings.memory_depth)
        self.active = None
        self._views = deque(maxlen=64)
        self._source = ThreadPoolExecutor(max_workers=1)
        self._stt = ThreadPoolExecutor(max_workers=1)
        self.live = None
        self.live_future = None
        self.live_mode = AudioMode(settings.audio_mode)
        self.live_paused = False
        self.live_until = 0
        self.live_requests = 0
        self.live_stt_attempts = 0
        self.live_transcripts = deque(maxlen=12)
        self.live_answers = deque()
        self.live_detector = QuestionDetector(settings.live_question_wait_ms / 1000)
        self.live_answer_drops = 0
        self.live_input_drops = 0
        self.live_seen = deque(maxlen=32)
        self.live_timings = {
            name: deque(maxlen=256)
            for name in ("question_ms", "first_token_ms", "answer_ms")
        }
        self.source_future = None
        self.source_stop = None
        self.segments = None
        self.source_error = None
        self.dropped = 0
        self.closing = False

    @property
    def monitoring(self):
        return self.source_future is not None and not self.source_stop.is_set()

    @property
    def busy(self):
        return (
            self.active is not None
            or self.orchestrator.busy
            or self.source_future is not None
            or self.segments is not None
            or self.live_future is not None
        )

    @property
    def stopped(self):
        return (
            self.active is None
            and not self.orchestrator.busy
            and self.source_future is None
            and self.live_future is None
        )

    def _display(self, text=None, status=None, diagnostic=None):
        self._views.append(
            ViewEvent(
                ViewKind.DISPLAY,
                self.active.request.task_id if self.active else None,
                text,
                status,
                diagnostic,
            )
        )

    def _begin(self, kind, segment=False):
        if self.closing or self.active is not None or self.orchestrator.busy:
            return False
        if not segment and (
            self.source_future is not None
            or self.live_future is not None
            or self.segments is not None
        ):
            return False
        if not segment:
            self.source_error = None
            self.dropped = 0
        mode = "INTERVIEW" if kind == "audio" else self.context.mode
        generation, history = self.sessions.snapshot(mode)
        mime = {"audio": "audio/wav", "live_answer": "text/plain"}
        request = TaskRequest("", mime.get(kind, "image/jpeg"))
        self.orchestrator.prepare(request)
        self.active = Operation(
            request,
            kind,
            mode,
            generation,
            self.context.get_system_prompt(mode),
            history if self.settings.memory_enabled else (),
            stage={"audio": "audio", "screen": "screen", "live_answer": "generation"}[
                kind
            ],
        )
        return True

    def _start(self, handler, timeout):
        def safe(request, cancel, publish):
            if cancel.is_set():
                return ""
            try:
                return handler(request, cancel, publish)
            except ProviderError as exc:
                raise TaskFailure(TaskError(exc.code.value, str(exc))) from None
            except (AudioError, ScreenCaptureError) as exc:
                raise TaskFailure(TaskError("capture", str(exc))) from None

        self.orchestrator.start(safe, timeout)

    def capture(self):
        if self._begin("screen"):
            self._screen()

    def snip(self):
        if self._begin("screen"):
            self._views.append(ViewEvent(ViewKind.SELECT, self.active.request.task_id))
            self._display("", "ВЫДЕЛИТЕ ОБЛАСТЬ")

    def selected(self, task_id, bbox):
        if (
            not self.active
            or self.active.request.task_id != task_id
            or self.orchestrator.state is not Lifecycle.CREATED
        ):
            return
        if bbox is None:
            self.cancel_current()
        else:
            self._screen(bbox)

    def _screen(self, bbox=None):
        operation = self.active
        self._display("", "СКАН ЭКРАНА")

        def work(request, cancel, publish):
            start = monotonic()
            data = (
                self.dependencies.screen.capture(bbox)
                if bbox is not None
                else self.dependencies.screen.capture()
            )
            if cancel.is_set():
                return ""
            operation.stage = "generation"
            return self.dependencies.llm.generate(
                data,
                "image/jpeg",
                operation.prompt,
                lambda text: publish(TaskStatus.CHUNK, text),
                cancel,
                history=operation.history,
                budget=self.settings.task_timeout - (monotonic() - start),
            )

        self._start(work, self.settings.task_timeout)

    def audio(self):
        if self.settings.vad_enabled:
            if self.source_future is not None:
                self.cancel()
            elif not self.busy and not self.closing:
                self._monitor()
            return
        self.push_to_talk(review=True, auto_submit=self.settings.auto_send_transcript)

    def push_to_talk(self, *, review=None, auto_submit=False):
        if (
            self.active
            and self.active.kind == "audio"
            and self.orchestrator.state is Lifecycle.RUNNING
        ):
            self.active.stop.set()
            return
        if self._begin("audio"):
            if review is None:
                review = self.settings.push_to_talk_review
            self.active.auto_submit = auto_submit
            self._transcribe(review=review)

    def _transcribe(self, data=None, *, review=True):
        operation = self.active
        status = (
            "СЛУШАЮ МИКРОФОН"
            if self.settings.audio_source == "microphone"
            else "СЛУШАЮ СИСТЕМУ"
        )
        self._display("", status if data is None else "VAD · ТРАНСКРИБАЦИЯ")

        def work(request, cancel, publish):
            audio = data
            if audio is None:
                options = {"vad_options": None}
                if self.settings.audio_source != "loopback":
                    options["source"] = self.settings.audio_source
                audio = self.dependencies.audio.record(
                    operation.stop,
                    cancel,
                    self.settings.audio_max_seconds,
                    self.settings.audio_max_mib * 1024 * 1024,
                    self.settings.audio_device,
                    **options,
                )
            if cancel.is_set():
                return ""
            operation.stop.set()
            operation.stage = "transcription"
            publish(TaskStatus.PROGRESS, "ТРАНСКРИБАЦИЯ")
            text = self.dependencies.llm.transcribe(audio, cancel)
            if cancel.is_set():
                return ""
            if not text or not text.strip():
                raise TaskFailure(TaskError("transcription", "Речь не распознана."))
            if review:
                return AwaitInput(text)
            operation.question = text.strip()
            return self._answer(operation, cancel, publish)

        timeout = self.settings.task_timeout + (
            self.settings.audio_max_seconds if data is None else 0
        )
        if not review:
            timeout += self.settings.task_timeout
        self._start(work, timeout)

    def _answer(self, operation, cancel, publish, context=()):
        operation.stage = "generation"
        content = operation.question
        if context:
            content = (
                "Контекст разговора:\n" + "\n".join(context) + "\n\nЗапрос: " + content
            )
        return self.dependencies.llm.generate(
            content.encode(),
            "text/plain",
            operation.prompt,
            lambda text: publish(TaskStatus.CHUNK, text),
            cancel,
            history=operation.history,
            instruction="Ответь на вопрос пользователя.",
            budget=self.settings.task_timeout,
        )

    def confirm(self, task_id, question):
        if (
            not self.active
            or self.active.request.task_id != task_id
            or self.orchestrator.state is not Lifecycle.WAITING
            or not question.strip()
        ):
            return False
        if self.orchestrator.future and not self.orchestrator.future.done():
            return False
        operation = self.active
        operation.question = question.strip()
        self._display(question, "ГЕНЕРАЦИЯ ОТВЕТА")

        def work(request, cancel, publish):
            return self._answer(operation, cancel, publish)

        self._start(work, self.settings.task_timeout)
        return True

    def _monitor(self):
        self.source_stop = CancellationSignal()
        self.source_error = None
        self.dropped = 0
        limit = self.settings.audio_max_mib * 1024 * 1024
        self.segments = SegmentQueue(limit - limit // 5)
        queue, stop = self.segments, self.source_stop
        self.source_future = self._source.submit(
            self.dependencies.audio.record,
            stop,
            stop,
            self.settings.audio_max_seconds,
            limit // 5,
            self.settings.audio_device,
            vad_options=self._vad_options(),
            on_segment=queue.put,
            source=self.settings.audio_source,
        )
        source = "МИКРОФОН" if self.settings.audio_source == "microphone" else "СИСТЕМА"
        self._display("", f"VAD · ЗАПИСЬ · {source}")

    def _vad_options(self):
        return {
            "min_speech_ms": self.settings.vad_min_speech_ms,
            "silence_ms": self.settings.vad_silence_ms,
            "max_seconds": self.settings.vad_max_seconds,
            "sensitivity": self.settings.vad_sensitivity,
        }

    def toggle_live(self):
        if self.live or self.live_paused:
            self.stop_live()
        else:
            self.start_live()

    def start_live(self):
        if (
            not self.live
            and not self.live_paused
            and not self.busy
            and not self.closing
        ):
            if self.live_mode is AudioMode.PUSH_TO_TALK:
                self.live_mode = AudioMode.LIVE_MANUAL
            self.live_until = monotonic() + self.settings.live_session_seconds
            self.live_requests = 0
            self.live_stt_attempts = 0
            for values in self.live_timings.values():
                values.clear()
            self._start_live()

    def _start_live(self):
        if self.closing or self.source_future or self.live_future:
            return
        if monotonic() >= self.live_until:
            self.stop_live()
            return
        self.live_paused = False
        self.source_error = None
        self.live = LiveAudio(
            self.settings, self.dependencies, attempts=self.live_stt_attempts
        )
        self.live_input_drops = 0
        self.source_stop = self.live.stop
        self.source_future = self._source.submit(self.live.capture, self._vad_options())
        self.live_future = self._stt.submit(self.live.transcribe)
        self._display("", "LIVE · ЗАХВАТ АКТИВЕН")

    def pause_live(self):
        if self.live:
            self._close_live_source()
            self.live_paused = True
            self._display(status="LIVE · ПАУЗА")
        elif self.live_paused:
            if self.busy:
                self._display(status="LIVE · ОСВОБОЖДАЮ УСТРОЙСТВО")
            else:
                self._start_live()

    def _close_live_source(self):
        if self.live:
            self.live.close()
            self.live_stt_attempts = self.live.attempts
            self.live = None
        if self.active and self.active.kind == "live_answer":
            self.cancel_current()
        self.live_answers.clear()
        self.live_seen.clear()
        self.live_detector.pending = ""

    def stop_live(self):
        if not self.live and not self.live_paused:
            return
        self._close_live_source()
        self.live_paused = False
        self.live_until = 0
        self.live_transcripts.clear()
        self.live_detector.recent.clear()
        self.live_answer_drops = 0
        self._display(status="LIVE · ОСТАНОВЛЕНО")

    @property
    def live_status(self):
        state = (
            "paused"
            if self.live_paused
            else "listening"
            if self.monitoring and self.live
            else "idle"
        )
        return self.live_mode.value, state

    def switch_live_mode(self):
        self.live_answers.clear()
        self.live_detector.pending = ""
        self.live_mode = (
            AudioMode.LIVE_MANUAL
            if self.live_mode is AudioMode.LIVE_AUTO
            else AudioMode.LIVE_AUTO
        )
        self._display(status=f"LIVE · {self.live_mode.name}")

    def answer_latest(self):
        if self.live and self.live_transcripts:
            # An explicit request during debounce takes ownership of that
            # turn. Otherwise Auto could issue another request after it ends.
            question = self.live_detector.pending or self.live_transcripts[-1]
            if self._queue_live_answer(question):
                self.live_detector.pending = ""

    def _queue_live_answer(self, text):
        identity = words(text)
        if (
            self.active
            and self.active.kind == "live_answer"
            and words(self.active.question) == identity
        ) or any(words(item[0]) == identity for item in self.live_answers):
            return False
        if len(self.live_answers) >= self.settings.live_queue_size:
            self.live_answer_drops += 1
            self._display(status="LIVE · ОЧЕРЕДЬ ОТВЕТОВ ЗАПОЛНЕНА")
            return False
        context = (
            tuple(self.live_transcripts)[-5:-1] if self.settings.memory_enabled else ()
        )
        self.live_answers.append((text, context, monotonic()))
        return True

    def _live_answer(self, text, context, queued_at):
        if self.live_requests >= self.settings.live_request_limit:
            self._display(status="LIVE · ЛИМИТ ОТВЕТОВ")
            return False
        if not self._begin("live_answer", segment=True):
            return False
        self.live_requests += 1
        operation = self.active
        operation.question = text
        operation.queued_at = queued_at
        self._display(text, "LIVE · ГЕНЕРАЦИЯ")
        self._start(
            lambda request, cancel, publish: self._answer(
                operation, cancel, publish, context
            ),
            self.settings.task_timeout,
        )
        return True

    def _poll_live(self):
        if self.live_future and self.live_future.done():
            self.live_future = None
        if not self.live:
            if self.live_paused and monotonic() >= self.live_until:
                self.stop_live()
            return
        status, interim, finals = self.live.drain()
        error = self.live.take_error()
        if self.live.stop.is_set() or monotonic() >= self.live_until:
            # A failure may race the drain. Stopping an in-flight answer also
            # clears its views, so report the terminal error after shutdown.
            error = self.live.take_error() or error
            self.stop_live()
            if error and error[1] in TERMINAL_ERRORS:
                self._display(
                    diagnostic_message(*error) or "Проверьте настройки провайдера.",
                    "ОШИБКА · LIVE ОСТАНОВЛЕНО",
                    error,
                )
            elif status and status.startswith("LIVE · ЛИМИТ"):
                self._display(status=status)
            return
        if error:
            self._display(diagnostic=error)
        if status and not self.active:
            self._display(status=status)
        if self.live.lost != self.live_input_drops and not self.active:
            self.live_input_drops = self.live.lost
            self._display(status=f"LIVE · ПРОПУЩЕНО: {self.live_input_drops}")
        now = monotonic()
        detect = (
            self.live_mode is AudioMode.LIVE_AUTO
            and self.settings.live_detect_questions
        )
        if interim and detect:
            self.live_detector.observe_speech(now)
        if interim and self.settings.live_show_interim and not self.active:
            self._display(interim.text, "LIVE · РЕЧЬ ОБНАРУЖЕНА")
        for event in finals:
            identity = words(event.text)
            if any(
                identity == previous
                and (number == event.utterance_id or event.timestamp - timestamp < 2)
                for number, timestamp, previous in self.live_seen
            ):
                continue
            self.live_seen.append((event.utterance_id, event.timestamp, identity))
            if detect:
                ready = self.live_detector.add(event.text, event.timestamp)
                if ready:
                    self._submit_detected_question(ready)
            self.live_transcripts.append(event.text)
            if not self.active:
                self._display(
                    event.text,
                    "LIVE · ОЖИДАНИЕ ВОПРОСА" if detect else "LIVE · ОЖИДАНИЕ КОМАНДЫ",
                )
        if detect:
            question = self.live_detector.take(now)
            if question:
                self.live_timings["question_ms"].append(
                    (now - self.live_detector.updated) * 1000
                )
                self._submit_detected_question(question)
        if self.live_answers and not self.active and not self.orchestrator.busy:
            self._live_answer(*self.live_answers.popleft())

    def _submit_detected_question(self, question):
        self._display(status="LIVE · ВОПРОС ОБНАРУЖЕН")
        if self.settings.live_auto_answer:
            self._queue_live_answer(question)

    def cancel_current(self):
        if self.active:
            self.active.discard = True
            self.active.stop.set()
            self.orchestrator.cancel()
            self._views.clear()
            self._views.append(ViewEvent(ViewKind.DISMISS, self.active.request.task_id))
            self._display("Задача отменена.", "ОТМЕНА")

    def cancel(self):
        if self.live or self.live_paused:
            self.stop_live()
        if self.source_stop:
            self.source_stop.cancel()
        if self.segments:
            self.segments.close()
            self.segments = None
        self.source_error = None
        self.cancel_current()

    def switch_mode(self):
        if not self.closing and (
            not self.busy
            or (self.live and not self.active and not self.orchestrator.busy)
        ):
            # The raw Live transcript ring and pending questions are also
            # context. Do not feed TEST speech into INTERVIEW or vice versa.
            self.live_answers.clear()
            self.live_transcripts.clear()
            self.live_seen.clear()
            self.live_detector.pending = ""
            self.live_detector.recent.clear()
            if self.live:
                self.live.discard_transcripts()
            mode = self.context.toggle_mode()
            self._display(f"Режим {mode}", f"[{mode}] ГОТОВО")

    def poll(self, cancellation=None):
        # Events are consumed on the caller thread; no callbacks enter GUI workers.
        if cancellation is not None and cancellation.is_set():
            self.cancel()
        operation = self.active
        for event in self.orchestrator.drain():
            if cancellation is not None and cancellation.is_set():
                self.cancel()
            if (
                not operation
                or event.task_id != operation.request.task_id
                or operation.discard
            ):
                continue
            if event.status is TaskStatus.CHUNK:
                if operation.queued_at and not operation.first_chunk:
                    self.live_timings["first_token_ms"].append(
                        (monotonic() - operation.queued_at) * 1000
                    )
                    operation.first_chunk = True
                self._display(event.text, "ГЕНЕРАЦИЯ ОТВЕТА")
            elif event.status is TaskStatus.PROGRESS:
                self._display(status=event.text)
            elif event.status is TaskStatus.WAITING:
                self._views.append(
                    ViewEvent(ViewKind.REVIEW, event.task_id, event.text)
                )
                self._display(event.text, "ПРОВЕРЬТЕ ТРАНСКРИПЦИЮ")
            elif event.status is TaskStatus.FAILED:
                if (
                    operation.kind == "live_answer"
                    and event.error.code in TERMINAL_ERRORS
                ):
                    self.stop_live()
                self._display(
                    event.error.message, "ОШИБКА", (operation.stage, event.error.code)
                )
            elif event.status is TaskStatus.COMPLETED:
                if operation.queued_at:
                    self.live_timings["answer_ms"].append(
                        (monotonic() - operation.queued_at) * 1000
                    )
                result = event.text or ""
                question, separator, answer = result.partition("Ответ:")
                if operation.question:
                    question = operation.question
                    answer = answer if separator else result
                elif separator and question.strip().startswith("Вопрос:"):
                    question = question.strip().removeprefix("Вопрос:")
                else:
                    question, answer = "", ""
                if self.settings.memory_enabled and question and answer:
                    self.sessions.add(
                        operation.mode,
                        question,
                        answer,
                        operation.generation,
                        cancellation if cancellation is not None else Event(),
                    )
                self._display(
                    result,
                    "LIVE · ОТВЕТ ГОТОВ · СЛУШАЮ"
                    if operation.kind == "live_answer" and self.monitoring
                    else "VAD · СЛУШАЮ"
                    if self.monitoring
                    else f"[{self.context.mode}] ГОТОВО",
                )
        if operation and not self.orchestrator.busy:
            self.active = None
        self._poll_live()
        if self.source_future is not None and self.source_future.done():
            try:
                self.source_future.result()
            except AudioError as exc:
                self.source_error = str(exc)
            except Exception:  # noqa: BLE001 - source boundary, no private details
                self.source_error = "Ошибка захвата звука."
            self.source_future = None
        if self.segments and not self.closing:
            self.dropped += self.segments.take_overflow()
            if self.active is None:
                segment = self.segments.get()
                if segment is not None and self._begin("audio", segment=True):
                    self.active.auto_submit = self.settings.auto_send_transcript
                    self._transcribe(segment[1])
                elif self.source_future is None:
                    self.segments.close()
                    self.segments = None
        if self.source_error:
            self._display(
                status=f"ОШИБКА ЗАХВАТА: {self.source_error}",
                diagnostic=("audio", "capture"),
            )
            self.source_error = None
        if self.dropped and self.segments is not None:
            self._display(status=f"ПРОПУЩЕНО СЕГМЕНТОВ: {self.dropped}")
        result = list(self._views)
        self._views.clear()
        return result

    def close(self):
        if not self.closing:
            self.closing = True
            self.cancel()
            self.orchestrator.close()
            self._source.shutdown(wait=False, cancel_futures=True)
            self._stt.shutdown(wait=False, cancel_futures=True)
            self.sessions.close()
            # Optional composition-owned resource owner. Active provider leases
            # unwind on the already-cancelled worker; this hook never joins it.
            close_dependencies = getattr(self.dependencies, "close", None)
            if close_dependencies is not None:
                close_dependencies()
