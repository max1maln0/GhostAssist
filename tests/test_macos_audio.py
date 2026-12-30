"""Exercise the actual PCM/VAD path with a fake CoreAudio transport on any OS."""

import io
import sys
import unittest
import wave
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.audio_queue import AudioError
from platform_adapters.macos.audio import MacOSAudioCapture


class PortAudioError(Exception):
    pass


class CallbackStop(Exception):
    pass


def device(name, index, channels, rate=48000):
    return {
        "index": index,
        "name": name,
        "max_input_channels": channels,
        "default_samplerate": rate,
    }


class CoreAudioTests(unittest.TestCase):
    def setUp(self):
        self.capture = MacOSAudioCapture()
        self.stop, self.cancel = Event(), Event()
        self.devices = [
            device("Speakers", 1, 0),
            device("Mic", 4, 1),
            device("Virtual", 7, 16),
        ]
        self.stream = Mock(active=True)
        self.backend = SimpleNamespace(
            PortAudioError=PortAudioError,
            CallbackStop=CallbackStop,
            query_devices=Mock(
                side_effect=lambda kind=None: (
                    self.devices[1] if kind == "input" else self.devices
                )
            ),
            RawInputStream=Mock(return_value=self.stream),
        )
        audio = patch.dict(sys.modules, sounddevice=self.backend)
        audio.start()
        self.addCleanup(audio.stop)

    def feed(self, pcm, overflow=False):
        config = self.backend.RawInputStream.call_args.kwargs
        try:
            config["callback"](
                memoryview(pcm),
                len(pcm) // (config["channels"] * 2),
                None,
                SimpleNamespace(input_overflow=overflow),
            )
        except CallbackStop:
            self.stream.active = False

    def record(self, name="Virtual", limit=1024, seconds=1, **options):
        return self.capture.record(
            self.stop, self.cancel, seconds, limit, name, **options
        )

    def test_explicit_input_resolved_by_name_after_index_change_and_bounded(self):
        self.assertEqual(self.capture.list_devices(), ["Mic", "Virtual"])
        self.devices[2]["index"] = 9
        self.stream.start.side_effect = lambda: self.feed(b"abcd" * 50)
        data = self.record(limit=11)
        self.assertEqual(self.backend.RawInputStream.call_args.kwargs["device"], 9)
        with wave.open(io.BytesIO(data)) as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate()), (2, 48000))
            self.assertEqual(wav.readframes(50), b"abcdabcd")
        self.stream.close.assert_called_once()

    def test_loopback_never_uses_default_microphone_or_substring_match(self):
        self.devices.append(device("Virtual", 8, 2))
        for name in ("", "Gone", "Speakers", "Virt", "Virtual"):
            with self.subTest(name=name), self.assertRaises(AudioError):
                self.record(name)
        self.backend.RawInputStream.assert_not_called()
        self.assertTrue(
            all(not call.kwargs for call in self.backend.query_devices.call_args_list)
        )

    def test_local_microphone_probe_uses_default_and_closes(self):
        self.stream.start.side_effect = lambda: self.feed(b"ab" * 19200)
        self.assertIsNone(self.capture.check_device("microphone", ""))
        self.backend.query_devices.assert_called_once_with(kind="input")
        self.assertEqual(self.backend.RawInputStream.call_args.kwargs["device"], 4)
        self.stream.close.assert_called_once()

    def test_cancel_before_open_never_uses_device(self):
        self.cancel.set()
        self.assertEqual(self.record(), b"")
        self.backend.query_devices.assert_not_called()
        self.backend.RawInputStream.assert_not_called()

    def test_cancel_during_input_discards_wav(self):
        def start():
            self.feed(b"abcd")
            self.cancel.set()
            self.feed(b"efgh")

        self.stream.start.side_effect = start
        self.assertEqual(self.record(), b"")
        self.stream.close.assert_called_once()

    def test_overflow_is_not_sent_as_partial_recording(self):
        def start():
            self.feed(b"abcd")
            self.feed(b"efgh", overflow=True)

        self.stream.start.side_effect = start
        with self.assertRaisesRegex(AudioError, "аудиопотока"):
            self.record()
        self.stream.close.assert_called_once()

    def test_start_failure_closes_stream_without_exposing_backend_message(self):
        self.stream.start.side_effect = PortAudioError("sensitive details")
        with self.assertRaises(AudioError) as error:
            self.record()
        self.assertNotIn("sensitive", str(error.exception))
        self.stream.close.assert_called_once()

    def test_disconnect_and_stalled_callback_close_stream(self):
        self.stream.active = False
        with self.assertRaisesRegex(AudioError, "отключилось"):
            self.record()
        self.stream.active = True
        with (
            patch(
                "platform_adapters.macos.audio.time.monotonic", side_effect=[0, 0, 0, 4]
            ),
            self.assertRaisesRegex(AudioError, "отключилось"),
        ):
            self.record(seconds=60)
        self.assertEqual(self.stream.close.call_count, 2)

    def test_live_resamples_to_16khz_and_detects_two_phrases_in_one_callback(self):
        def start():
            speech = b"\x01\x00" * 1440
            self.feed((speech + bytes(len(speech))) * 2)
            self.stop.set()

        self.stream.start.side_effect = start
        speech = Mock()
        pcm = []
        segments = []
        detector = SimpleNamespace(is_speech=lambda frame, rate: frame[0] == 1)
        with patch.dict(sys.modules, webrtcvad=SimpleNamespace(Vad=lambda _: detector)):
            result = self.record(
                "Mic",
                limit=32000,
                source="microphone",
                vad_options={
                    "sensitivity": 2,
                    "min_speech_ms": 30,
                    "silence_ms": 30,
                    "max_seconds": 1,
                },
                on_segment=lambda *args: segments.append(args),
                on_pcm=pcm.append,
                on_speech=speech,
                continuous=True,
            )
        self.assertEqual(result, b"")
        self.assertEqual(len(b"".join(pcm)), 4 * 960)
        self.assertEqual(speech.call_count, 2)
        self.assertEqual([item[0] for item in segments], [1, 2])
        for _, data, silence in segments:
            with wave.open(io.BytesIO(data)) as wav:
                self.assertEqual((wav.getnchannels(), wav.getframerate()), (1, 16000))
                self.assertEqual(wav.getnframes(), 960)
            self.assertEqual(silence, 30)
        self.stream.close.assert_called_once()
