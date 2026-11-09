"""Source-side contract for live speech, independent of SDK and GUI."""

from dataclasses import dataclass, field
from typing import Callable, Protocol

from core.contracts import CancellationSignal


@dataclass(frozen=True)
class Transcript:
    utterance_id: int
    timestamp: float
    text: str = field(repr=False)
    final: bool = False


class StreamingSTT(Protocol):
    def run(
        self,
        take_pcm: Callable[[], bytes | None],
        emit: Callable[[Transcript], None],
        status: Callable[[str], None],
        cancel: CancellationSignal,
    ) -> None: ...
