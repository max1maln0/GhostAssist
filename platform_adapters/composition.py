"""Explicit desktop composition; no service locator or DI framework."""

import ctypes
import sys
from dataclasses import dataclass

from core.llm_worker import LLMWorker
from core.orchestrator import TaskOrchestrator
from core.platform_contracts import AudioCapture, HotkeyBackend, ScreenCapture
from core.provider_contracts import AIProvider, TranscriptionProvider
from core.provider_registry import (
    ProviderBinding,
    ProviderRegistration,
    ProviderRegistry,
)
from core.provider_routing import BoundGeneration, BoundTranscription
from platform_adapters.desktop import SystemAudio, SystemHotkeys, SystemScreen
from providers.gemini_catalog import GEMINI_ADAPTER, GEMINI_MODEL_CAPABILITIES
from providers.gemini_live import GeminiLiveSTT
from providers.openai_catalog import OPENAI_ADAPTER, OPENAI_MODEL_CAPABILITIES


@dataclass
class Dependencies:
    orchestrator: TaskOrchestrator
    provider: AIProvider
    transcription: TranscriptionProvider
    screen: ScreenCapture
    audio: AudioCapture
    hotkeys: HotkeyBackend
    llm: LLMWorker
    registry: ProviderRegistry
    streaming_stt: GeminiLiveSTT | None = None

    def close(self):
        self.registry.close()


def build_dependencies(settings, *, registry=None, generation=None, transcription=None):
    if registry is None:
        # Native hooks and the UI should not wait for both vendor SDKs.
        def gemini(model):
            from providers.gemini import GeminiProvider

            return GeminiProvider(settings, model=model)

        def openai(model):
            from providers.openai_provider import OpenAIProvider

            return OpenAIProvider(settings, model)

        registry = ProviderRegistry()
        registry.register(
            ProviderRegistration(
                "gemini",
                gemini,
                GEMINI_ADAPTER,
                GEMINI_MODEL_CAPABILITIES,
            )
        )
        registry.register(
            ProviderRegistration(
                "openai",
                openai,
                OPENAI_ADAPTER,
                OPENAI_MODEL_CAPABILITIES,
            )
        )
    provider = BoundGeneration(
        registry, generation or ProviderBinding(*settings.resolve_binding("generation"))
    )
    transcriber = BoundTranscription(
        registry,
        transcription or ProviderBinding(*settings.resolve_binding("transcription")),
    )
    screen = SystemScreen(settings.crop_width, settings.crop_height)
    return Dependencies(
        orchestrator=TaskOrchestrator(),
        provider=provider,
        transcription=transcriber,
        screen=screen,
        audio=SystemAudio(),
        hotkeys=SystemHotkeys(),
        llm=LLMWorker(settings, provider=provider, transcription=transcriber),
        registry=registry,
        streaming_stt=(
            GeminiLiveSTT(settings)
            if transcriber.binding.provider_id == "gemini"
            and settings.gemini_live_enabled
            and settings.gemini_api_key.get_secret_value()
            else None
        ),
    )


def configure_dpi():
    if sys.platform != "win32":
        return
    set_dpi_context = getattr(
        ctypes.windll.user32, "SetProcessDpiAwarenessContext", None
    )
    if set_dpi_context is None or not set_dpi_context(ctypes.c_void_p(-4)):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
