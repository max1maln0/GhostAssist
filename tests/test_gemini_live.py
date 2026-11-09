import unittest
from contextlib import asynccontextmanager
from queue import Queue
from types import SimpleNamespace

from google.genai import types

from config.settings import Settings
from core.contracts import CancellationSignal
from providers.gemini_live import GeminiLiveSTT, LiveUnavailable


class GeminiLiveTests(unittest.TestCase):
    def test_pcm_interim_final_reconnect_and_close(self):
        events, statuses, frames, closed = [], [], [], []
        cancel = CancellationSignal()
        sent = Queue()
        sent.put(b"\x00\x00" * 320)

        class Session:
            async def send_realtime_input(self, *, audio):
                frames.append((audio.mime_type, audio.data))

            async def receive(self):
                import asyncio

                while not frames:
                    await asyncio.sleep(0.001)
                yield types.LiveServerMessage(
                    server_content=types.LiveServerContent(
                        interim_input_transcription=types.Transcription(text="How")
                    )
                )
                yield types.LiveServerMessage(
                    server_content=types.LiveServerContent(
                        input_transcription=types.Transcription(
                            text="How does it work?"
                        )
                    )
                )
                if len(closed) == 0:
                    yield types.LiveServerMessage(go_away=types.LiveServerGoAway())
                else:
                    cancel.cancel()

        @asynccontextmanager
        async def connect(**kwargs):
            self.assertEqual(kwargs["model"], "gemini-3.5-transcribe-live")
            self.assertEqual(kwargs["config"].response_modalities, ["TEXT"])
            try:
                yield Session()
            finally:
                closed.append(True)

        @asynccontextmanager
        async def api():
            yield SimpleNamespace(live=SimpleNamespace(connect=connect))

        settings = Settings(_env_file=None)
        provider = GeminiLiveSTT(settings, lambda **_: SimpleNamespace(aio=api()))
        provider.run(
            lambda: None if sent.empty() else sent.get_nowait(),
            events.append,
            statuses.append,
            cancel,
        )
        self.assertEqual([event.final for event in events], [False, True, False, True])
        self.assertEqual([event.utterance_id for event in events], [0, 0, 1, 1])
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][0], "audio/pcm;rate=16000")
        self.assertEqual(len(closed), 2)
        self.assertIn("LIVE · ПЕРЕПОДКЛЮЧЕНИЕ", statuses)

    def test_unavailable_after_bounded_attempts(self):
        attempts = []

        def connect(**kwargs):
            attempts.append(True)
            raise OSError("private")

        provider = GeminiLiveSTT(Settings(_env_file=None), connect)
        with self.assertRaisesRegex(LiveUnavailable, "Gemini Live недоступен"):
            provider.run(
                lambda: None, lambda _: None, lambda _: None, CancellationSignal()
            )
        self.assertEqual(len(attempts), 3)
