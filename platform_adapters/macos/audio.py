"""CoreAudio inputs via PortAudio. System audio requires an explicitly routed input."""

import time
from contextlib import contextmanager

from core.audio_queue import AudioError
from platform_adapters.audio_capture import AudioProbe, capture_pcm


def _backend():
    try:
        import sounddevice

        return sounddevice
    except (ImportError, OSError):
        raise AudioError("Не удалось загрузить sounddevice для CoreAudio.") from None


def _inputs(backend):
    return [d for d in backend.query_devices() if d["max_input_channels"] > 0]


def _select_input(backend, source, device_name):
    if source not in ("microphone", "loopback"):
        raise AudioError("Неизвестный источник аудио.")
    if not device_name:
        if source == "loopback":
            # PortAudio cannot distinguish a routed input from a physical mic.
            # Never substitute the system's default input for system audio.
            raise AudioError("Выберите виртуальный вход для системного звука macOS.")
        return backend.query_devices(kind="input")
    devices = [d for d in _inputs(backend) if d["name"] == device_name]
    if len(devices) != 1:
        raise AudioError("Выбранный аудиовход недоступен или неоднозначен.")
    return devices[0]


class MacOSAudioCapture(AudioProbe):
    def list_devices(self, source="loopback"):
        backend = _backend()
        try:
            return [device["name"] for device in _inputs(backend)]
        except (backend.PortAudioError, OSError, ValueError, KeyError):
            raise AudioError("Не удалось получить список входов CoreAudio.") from None

    def record(
        self,
        stop,
        cancel,
        seconds,
        max_bytes,
        device_name="",
        *,
        source="loopback",
        **options,
    ):
        if cancel.is_set():
            return b""
        backend = _backend()
        try:
            device = _select_input(backend, source, device_name)
            # A multichannel virtual device can expose dozens of unused channels.
            channels = min(2, int(device["max_input_channels"]))
            rate = int(device["default_samplerate"])

            @contextmanager
            def open_stream(consume):
                last_input = time.monotonic()

                def on_audio(data, frames, timing, status):
                    nonlocal last_input
                    last_input = time.monotonic()
                    if not consume(bytes(data), status.input_overflow):
                        raise backend.CallbackStop

                stream = backend.RawInputStream(
                    device=device["index"],
                    channels=channels,
                    samplerate=rate,
                    dtype="int16",
                    blocksize=1024,
                    callback=on_audio,
                )
                try:
                    stream.start()
                    # CoreAudio can stop delivering callbacks on unplug before
                    # the PortAudio stream reports itself inactive.
                    last_input = time.monotonic()
                    yield lambda: stream.active and time.monotonic() - last_input < 3
                finally:
                    stream.close()

            return capture_pcm(
                open_stream, channels, rate, stop, cancel, seconds, max_bytes, **options
            )
        except AudioError:
            raise
        except (
            backend.PortAudioError,
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            OverflowError,
        ):
            raise AudioError(
                "Не удалось записать звук. Проверьте вход CoreAudio и доступ к микрофону."
            ) from None
