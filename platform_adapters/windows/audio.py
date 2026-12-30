"""Bounded WASAPI capture. The calling worker owns all native resources."""

import threading
from contextlib import contextmanager

from core.audio_queue import AudioError
from platform_adapters.audio_capture import AudioProbe, capture_pcm


def list_loopback_devices():
    import pyaudiowpatch as audio

    try:
        with audio.PyAudio() as backend:
            return [
                item["name"] for item in backend.get_loopback_device_info_generator()
            ]
    except (OSError, RuntimeError, ValueError, KeyError):
        raise AudioError("Не удалось получить список устройств WASAPI.") from None


class WindowsAudioCapture(AudioProbe):
    def list_devices(self, source="loopback"):
        if source == "loopback":
            return list_loopback_devices()
        import pyaudiowpatch as audio

        try:
            with audio.PyAudio() as backend:
                host = backend.get_host_api_info_by_type(audio.paWASAPI)
                return [item["name"] for item in _microphones(backend, host)]
        except (OSError, RuntimeError, ValueError, KeyError):
            raise AudioError("Не удалось получить список микрофонов WASAPI.") from None

    def record(self, stop, cancel, seconds, max_bytes, device_name="", **options):
        return record_wav(stop, cancel, seconds, max_bytes, device_name, **options)


def _microphones(backend, host):
    for index in range(host["deviceCount"]):
        device = backend.get_device_info_by_host_api_device_index(host["index"], index)
        if device["maxInputChannels"] > 0 and not device.get("isLoopbackDevice"):
            yield device


def record_wav(
    stop: threading.Event,
    cancel: threading.Event,
    seconds: float,
    max_bytes: int,
    device_name: str = "",
    vad_options=None,
    on_segment=None,
    on_pcm=None,
    on_speech=None,
    continuous=False,
    source="loopback",
) -> bytes:
    if cancel.is_set():
        return b""
    import pyaudiowpatch as audio

    try:
        with audio.PyAudio() as backend:
            if source == "microphone":
                host = backend.get_host_api_info_by_type(audio.paWASAPI)
                if device_name:
                    devices = [
                        item
                        for item in _microphones(backend, host)
                        if item["name"] == device_name
                    ]
                    if len(devices) != 1:
                        raise AudioError(
                            "Выбранный микрофон недоступен или неоднозначен."
                        )
                    device = devices[0]
                else:
                    device = backend.get_device_info_by_index(
                        host["defaultInputDevice"]
                    )
            elif device_name:
                devices = [
                    item
                    for item in backend.get_loopback_device_info_generator()
                    if item["name"] == device_name
                ]
                if len(devices) != 1:
                    raise AudioError(
                        "Выбранное устройство недоступно или неоднозначно."
                    )
                device = devices[0]
            else:
                device = backend.get_default_wasapi_loopback()
            channels = int(device["maxInputChannels"])
            rate = int(device["defaultSampleRate"])

            @contextmanager
            def open_stream(consume):
                def on_audio(data, frames, timing, flags):
                    overflow = flags & getattr(audio, "paInputOverflow", 0)
                    running = consume(data, overflow)
                    return None, audio.paContinue if running else audio.paComplete

                stream = backend.open(
                    format=audio.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=device["index"],
                    frames_per_buffer=1024,
                    stream_callback=on_audio,
                )
                try:
                    yield stream.is_active
                finally:
                    stream.close()

            return capture_pcm(
                open_stream,
                channels,
                rate,
                stop,
                cancel,
                seconds,
                max_bytes,
                vad_options=vad_options,
                on_segment=on_segment,
                on_pcm=on_pcm,
                on_speech=on_speech,
                continuous=continuous,
            )
    except AudioError:
        raise
    except (OSError, RuntimeError, ValueError, KeyError, OverflowError):
        raise AudioError("Не удалось записать звук с устройства WASAPI.") from None
