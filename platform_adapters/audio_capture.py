"""Shared worker-side lifecycle for callback-driven 16-bit PCM inputs."""

import audioop
import io
import threading
import time
import wave
from array import array

from core.audio_queue import AudioError
from core.vad import VoiceSegmenter


def _wav_bytes(pcm, channels, rate):
    with io.BytesIO() as buffer:
        with wave.open(buffer, "wb") as wav:
            wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        return buffer.getvalue()


def _mono(data, channels):
    if channels == 1:
        return data
    if channels == 2:
        return audioop.tomono(data, 2, 0.5, 0.5)
    samples = array("h", data)
    return array(
        "h",
        (
            sum(samples[i : i + channels]) // channels
            for i in range(0, len(samples), channels)
        ),
    ).tobytes()


class AudioProbe:
    def check_device(self, source, device_name):
        # A local probe uses the same device resolution and cleanup as recording.
        self.record(
            threading.Event(),
            threading.Event(),
            0.4,
            1024 * 1024,
            device_name,
            source=source,
        )


def capture_pcm(
    open_stream,
    channels,
    rate,
    stop,
    cancel,
    seconds,
    max_bytes,
    vad_options=None,
    on_segment=None,
    on_pcm=None,
    on_speech=None,
    continuous=False,
):
    """Open an input once. Its callback returns True to continue or False to stop."""
    if cancel.is_set():
        return b""
    if channels < 1 or rate < 1:
        raise AudioError("Неверный формат аудиоустройства.")
    if stop.is_set():
        raise AudioError("Запись пуста. Повторите запись.")
    pcm = bytearray()
    complete = threading.Event()
    callback_error = threading.Event()
    segmenter = None
    resample_state = None
    segment_id = 0
    if vad_options:
        import webrtcvad

        detector = webrtcvad.Vad(vad_options["sensitivity"])

        def new_segmenter():
            return VoiceSegmenter(
                detector,
                min_speech_ms=vad_options["min_speech_ms"],
                silence_ms=vad_options["silence_ms"],
                max_seconds=min(vad_options["max_seconds"], max_bytes / 32000),
            )

        segmenter = new_segmenter()
    frame_size = channels * 2
    limit = min(max_bytes, int(seconds * rate) * frame_size)
    limit -= limit % frame_size

    def process_audio(data, overflow=False):
        nonlocal resample_state, segmenter, segment_id
        if stop.is_set() or cancel.is_set() or complete.is_set():
            return False
        try:
            if overflow or len(data) % frame_size:
                raise AudioError("Некорректный блок аудио.")
            if segmenter is None:
                pcm.extend(data[: limit - len(pcm)])
                if len(pcm) >= limit:
                    complete.set()
                    return False
                return True
            mono, resample_state = audioop.ratecv(
                _mono(data, channels), 2, 1, rate, 16000, resample_state
            )
            if on_pcm is not None:
                on_pcm(mono)
            while mono and not stop.is_set() and not cancel.is_set():
                was_active = segmenter.active
                segmenter.feed(mono)
                if on_speech is not None and segmenter.active and not was_active:
                    on_speech()
                if not segmenter.done:
                    break
                if on_segment is None:
                    complete.set()
                    return False
                segment_id += 1
                on_segment(
                    segment_id,
                    _wav_bytes(segmenter.result(), 1, 16000),
                    segmenter.silent * 30,
                )
                mono = bytes(segmenter.pending)
                segmenter = new_segmenter()
            return True
        except Exception:  # noqa: BLE001 - never unwind into the native callback
            callback_error.set()
            complete.set()
            return False

    # PortAudio serializes callbacks for a stream. Closing the stream joins the
    # native callback before the worker reads its buffer or returns to the pool.
    with open_stream(process_audio) as is_active:
        deadline = time.monotonic() + seconds
        while not (stop.is_set() or cancel.is_set() or complete.is_set()):
            if not is_active():
                if complete.is_set() or stop.is_set() or cancel.is_set():
                    break
                raise AudioError("Аудиоустройство отключилось.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Legacy VAD monitoring is user-controlled. A single utterance
                # (including silence) and Live always have a finite deadline.
                if not continuous and on_segment is not None:
                    deadline = time.monotonic() + seconds
                    continue
                break
            stop.wait(min(remaining, 0.05))

    if cancel.is_set():
        return b""
    if callback_error.is_set():
        raise AudioError("Ошибка обработки аудиопотока устройства.")
    if on_segment is not None:
        return b""
    if segmenter is not None:
        pcm = segmenter.result()
        channels = 1
        rate = 16000
    if not pcm or pcm.count(0) == len(pcm):
        raise AudioError("Запись пуста. Проверьте источник звука и повторите.")
    return _wav_bytes(pcm, channels, rate)
