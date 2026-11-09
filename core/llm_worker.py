import re

from core.provider_contracts import (
    GenerationRequest,
    ProviderError,
    ProviderErrorCode,
    TranscriptionRequest,
)
from core.provider_routing import TRANSCRIPTION_INSTRUCTION, TRANSCRIPTION_PROMPT


def transcript_text(value):
    """Reject a known instruction echo before it reaches the HUD or history."""
    if not value:
        return None
    normalized = " ".join(re.findall(r"\w+", value.casefold()))
    for instruction in (
        TRANSCRIPTION_INSTRUCTION,
        TRANSCRIPTION_PROMPT,
        "Распознавай речь. Сохрани язык и слова говорящего.",
    ):
        if normalized == " ".join(re.findall(r"\w+", instruction.casefold())):
            return None
    return value.strip() or None


class LLMWorker:
    def __init__(self, settings, provider, transcription=None):
        self.settings = settings
        self.provider = provider
        self.transcription = transcription if transcription is not None else provider

    def generate(
        self,
        data,
        mime_type,
        prompt,
        publish,
        cancel,
        *,
        budget=None,
        history=(),
        instruction=None,
    ):
        request = GenerationRequest(
            data,
            mime_type,
            prompt,
            tuple(history),
            instruction,
            self.settings.task_timeout if budget is None else budget,
        )
        try:
            result = self.provider.generate_response(request, publish, cancel)
        except ProviderError as exc:
            if exc.code is ProviderErrorCode.CANCELLED:
                return None
            raise
        return None if result is None else result.text

    def transcribe(self, data, cancel, *, budget=None):
        try:
            result = self.transcription.transcribe_audio(
                TranscriptionRequest(
                    data, self.settings.task_timeout if budget is None else budget
                ),
                cancel,
            )
        except ProviderError as exc:
            if exc.code is ProviderErrorCode.CANCELLED:
                return None
            raise
        return None if result is None else transcript_text(result.text)
