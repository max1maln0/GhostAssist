"""Bounded communication between capture, transcription and controller."""

from collections import deque
from enum import Enum
from queue import Empty, Full, Queue
from threading import Event, Lock
from time import monotonic

from core.audio_queue import SegmentQueue
from core.contracts import CancellationSignal
from core.llm_worker import transcript_text
from core.provider_contracts import ProviderError, ProviderErrorCode
from core.streaming_stt import Transcript


class AudioMode(str, Enum):
    PUSH_TO_TALK = "push_to_talk"
    LIVE_MANUAL = "live_manual"
    LIVE_AUTO = "live_auto"


# The provider already exhausted its own bounded retries. More queued speech
# cannot fix credentials, model selection or quota exhaustion.
TERMINAL_ERRORS = frozenset(
    code.value
    for code in (
        ProviderErrorCode.AUTH_FAILED,
        ProviderErrorCode.RATE_LIMIT,
        ProviderErrorCode.MODEL_UNAVAILABLE,
        ProviderErrorCode.UNKNOWN_MODEL,
        ProviderErrorCode.UNKNOWN_PROVIDER,
        ProviderErrorCode.INVALID_PROVIDER,
        ProviderErrorCode.UNKNOWN_CAPABILITY,
        ProviderErrorCode.CLOSED,
    )
)


class LiveAudio:
    def __init__(self, settings, dependencies, *, attempts=0):
        self.settings = settings
        self.dependencies = dependencies
        self.streaming = getattr(dependencies, "streaming_stt", None)
        self.stop = CancellationSignal()
        self.fallback = Event()
        if self.streaming is None:
            self.fallback.set()
        self.pcm = Queue(maxsize=64)
        self.segments = SegmentQueue(
            settings.audio_max_mib * 1024 * 1024 // 2,
            settings.live_queue_size,
        )
        self.finals = deque(maxlen=settings.live_queue_size)
        self.interim = None
        self.status = None
        self.error = None
        self.lock = Lock()
        self.lost = 0
        self.attempts = attempts
        self.speech_started = None
        self.first_interim_ms = deque(maxlen=256)
        self._generation = 0
        self._speech_generation = None
        self._stream_turn = None
        self._discard_turn = None

    def _pcm(self, frame):
        with self.lock:
            if self.fallback.is_set() or self.stop.is_set():
                return
            try:
                self.pcm.put_nowait(frame)
            except Full:
                self.lost += 1

    def _speech(self):
        with self.lock:
            self.speech_started = monotonic()
            self._speech_generation = self._generation

    def _take_pcm(self):
        try:
            return self.pcm.get_nowait()
        except Empty:
            return None

    def _segment(self, number, wav, silence_ms):
        with self.lock:
            generation, self._speech_generation = self._speech_generation, None
            if self.fallback.is_set() and generation in (None, self._generation):
                self.segments.put(number, wav, silence_ms)

    def capture(self, options):
        try:
            return self.dependencies.audio.record(
                self.stop,
                self.stop,
                self.settings.live_session_seconds,
                self.settings.audio_max_mib * 1024 * 1024 // 5,
                self.settings.audio_device,
                vad_options=options,
                on_segment=self._segment,
                on_pcm=self._pcm,
                on_speech=self._speech,
                continuous=True,
                source=self.settings.audio_source,
            )
        finally:
            self.stop.cancel()

    def set_status(self, status):
        with self.lock:
            self.status = status

    def set_error(self, stage, code):
        with self.lock:
            self.error = (stage, code)

    def take_error(self):
        with self.lock:
            error, self.error = self.error, None
            return error

    def emit(self, event, *, generation=None):
        text = transcript_text(event.text)
        if not text:
            return
        event = Transcript(
            event.utterance_id, event.timestamp, text[:4000], event.final
        )
        with self.lock:
            if self.stop.is_set():
                return
            if generation is not None:
                if generation != self._generation:
                    return
            elif event.utterance_id == self._discard_turn:
                if event.final:
                    self._discard_turn = None
                return
            else:
                self._stream_turn = None if event.final else event.utterance_id
            if event.final:
                if len(self.finals) == self.finals.maxlen:
                    self.lost += 1
                    return
                self.finals.append(event)
                self.interim = None
            else:
                if self.speech_started is not None:
                    self.first_interim_ms.append(
                        max(0.0, event.timestamp - self.speech_started) * 1000
                    )
                    self.speech_started = None
                self.interim = event

    def transcribe(self):
        if self.streaming is not None:
            try:
                self.streaming.run(
                    self._take_pcm, self.emit, self.set_status, self.stop
                )
            except Exception:  # noqa: BLE001 - sanitize transport failures
                pass
            if self.stop.is_set():
                return
            self.set_error("live", "fallback")
            self.fallback.set()
            while self._take_pcm() is not None:
                pass
        self.set_status("LIVE · ПАКЕТНАЯ ТРАНСКРИБАЦИЯ WAV")
        while not self.stop.is_set():
            with self.lock:
                item = self.segments.get()
                generation = self._generation
            if item is None:
                self.stop.wait(0.03)
                continue
            with self.lock:
                if self.stop.is_set():
                    return
                if generation != self._generation:
                    continue
                exhausted = self.attempts >= self.settings.live_request_limit
                if not exhausted:
                    self.attempts += 1
            if exhausted:
                self.set_status("LIVE · ЛИМИТ ЗАПРОСОВ")
                self.stop.cancel()
                return
            identity, wav, _ = item
            self.set_status("LIVE · ТРАНСКРИБАЦИЯ WAV")
            try:
                text = self.dependencies.llm.transcribe(wav, self.stop)
            except ProviderError as exc:
                if exc.code.value in TERMINAL_ERRORS:
                    with self.lock:
                        self.error = ("transcription", exc.code.value)
                        self.stop.cancel()
                    return
                self.set_error("transcription", exc.code.value)
                self.set_status("ОШИБКА · ТРАНСКРИБАЦИЯ WAV")
                continue
            except Exception:  # noqa: BLE001 - no network or speech details
                self.set_error("transcription", "handler")
                self.set_status("ОШИБКА · ТРАНСКРИБАЦИЯ WAV")
                continue
            if text:
                self.emit(
                    Transcript(identity[1], monotonic(), text, True),
                    generation=generation,
                )

    def drain(self):
        with self.lock:
            result = self.status, self.interim, tuple(self.finals)
            self.status = self.interim = None
            self.finals.clear()
            self.lost += self.segments.take_overflow()
            return result

    def discard_transcripts(self):
        """Invalidate buffered audio, in-flight WAV and known partial turns."""
        with self.lock:
            self._generation += 1
            if self._stream_turn is not None:
                self._discard_turn, self._stream_turn = self._stream_turn, None
            self.finals.clear()
            self.interim = None
            while self.segments.get() is not None:
                pass
            while self._take_pcm() is not None:
                pass

    def close(self):
        self.stop.cancel()
        self.segments.close()
        self.discard_transcripts()
