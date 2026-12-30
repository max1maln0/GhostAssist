"""Gemini transcription-only WebSocket transport."""

import asyncio
from contextlib import AsyncExitStack
from time import monotonic

from core.streaming_stt import Transcript


class LiveUnavailable(RuntimeError):
    pass


class GeminiLiveSTT:
    def __init__(self, settings, client_factory=None):
        self.settings = settings
        self.client_factory = client_factory

    def run(self, take_pcm, emit, status, cancel):
        async def until_cancelled():
            task = asyncio.create_task(self._run(take_pcm, emit, status, cancel))
            try:
                while not cancel.is_set():
                    done, _ = await asyncio.wait((task,), timeout=0.05)
                    if done:
                        return task.result()
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        asyncio.run(until_cancelled())

    async def _run(self, take_pcm, emit, status, cancel):
        from google import genai
        from google.genai import types

        make_client = self.client_factory or genai.Client
        sequence = 0
        for attempt in range(3):
            if cancel.is_set():
                return
            try:
                async with AsyncExitStack() as stack:
                    client = make_client(
                        api_key=self.settings.gemini_api_key.get_secret_value()
                    )
                    api = await stack.enter_async_context(client.aio)
                    session = await asyncio.wait_for(
                        stack.enter_async_context(
                            api.live.connect(
                                model=self.settings.gemini_live_model,
                                config=types.LiveConnectConfig(
                                    response_modalities=["TEXT"],
                                    input_audio_transcription=types.AudioTranscriptionConfig(
                                        language_codes=(
                                            None
                                            if self.settings.transcription_language
                                            == "auto"
                                            else [self.settings.transcription_language]
                                        ),
                                        mode="SMART",
                                    ),
                                    realtime_input_config=types.RealtimeInputConfig(
                                        automatic_activity_detection=types.AutomaticActivityDetection(
                                            silence_duration_ms=self.settings.vad_silence_ms,
                                            start_of_speech_sensitivity=(
                                                "START_SENSITIVITY_HIGH"
                                                if self.settings.vad_sensitivity < 2
                                                else "START_SENSITIVITY_LOW"
                                            ),
                                        )
                                    ),
                                ),
                            )
                        ),
                        timeout=self.settings.request_timeout,
                    )
                    status("LIVE · СЛУШАЮ")

                    async def send(session=session):
                        while not cancel.is_set():
                            frame = take_pcm()
                            if frame is None:
                                await asyncio.sleep(0.02)
                                continue
                            await asyncio.wait_for(
                                session.send_realtime_input(
                                    audio=types.Blob(
                                        data=frame, mime_type="audio/pcm;rate=16000"
                                    )
                                ),
                                self.settings.request_timeout,
                            )

                    async def receive(session=session):
                        nonlocal sequence
                        while not cancel.is_set():
                            seen = False
                            async for message in session.receive():
                                seen = True
                                if message.go_away:
                                    return
                                content = message.server_content
                                if not content:
                                    continue
                                final = content.input_transcription
                                interim = content.interim_input_transcription
                                item = final or interim
                                if item and item.text and not cancel.is_set():
                                    emit(
                                        Transcript(
                                            sequence,
                                            monotonic(),
                                            item.text[:4000],
                                            final is not None,
                                        )
                                    )
                                    if final is not None:
                                        sequence += 1
                            if not seen:
                                return

                    tasks = [
                        asyncio.create_task(send()),
                        asyncio.create_task(receive()),
                    ]
                    try:
                        while not cancel.is_set():
                            done, _ = await asyncio.wait(tasks, timeout=0.05)
                            if done:
                                for task in done:
                                    task.result()
                                break
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
            except Exception as exc:  # noqa: BLE001 - SDK boundary, never expose details
                code = getattr(exc, "code", None)
                if code in (400, 401, 403, 404, 429):
                    break
            if cancel.is_set():
                return
            if attempt < 2:
                status("LIVE · ПЕРЕПОДКЛЮЧЕНИЕ")
                # Do not replay PCM from an interrupted connection.
                for _ in range(64):
                    if take_pcm() is None:
                        break
                for _ in range(5 * (attempt + 1)):
                    if cancel.is_set():
                        return
                    await asyncio.sleep(0.05)
        raise LiveUnavailable("Gemini Live недоступен.") from None
