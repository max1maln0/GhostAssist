"""Measure local Live pipeline latency using timed fake speech and a fake LLM."""

import json
import sys
from pathlib import Path
from statistics import median
from time import monotonic, sleep
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import Settings  # noqa: E402
from core.controller import ApplicationController  # noqa: E402
from core.orchestrator import TaskOrchestrator  # noqa: E402
from core.streaming_stt import Transcript  # noqa: E402


def percentiles(samples):
    ordered = sorted(samples)
    return {
        "samples": len(ordered),
        "p50_ms": round(median(ordered), 2),
        "p95_ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 2),
    }


def main():
    def capture(stop, cancel, *args, **options):
        stop.wait()

    def generate(data, mime, prompt, publish, cancel, **options):
        cancel.wait(0.03)
        publish("Offline answer")
        cancel.wait(0.02)
        return "Offline answer"

    dependencies = SimpleNamespace(
        orchestrator=TaskOrchestrator(),
        audio=SimpleNamespace(record=capture),
        streaming_stt=SimpleNamespace(run=lambda take, emit, status, stop: stop.wait()),
        llm=SimpleNamespace(generate=generate),
    )
    settings = Settings(_env_file=None, audio_mode="live_auto")
    controller = ApplicationController(settings, dependencies)
    try:
        controller.start_live()
        source = controller.live
        for index in range(20):
            source._speech()
            sleep(0.05)
            source.emit(Transcript(index, monotonic(), "Explain query", False))
            controller.poll()
            source.emit(Transcript(index, monotonic(), f"Explain query {index}", True))
            deadline = monotonic() + 3
            while len(controller.live_timings["answer_ms"]) <= index:
                if monotonic() > deadline:
                    raise TimeoutError("Offline response did not complete")
                controller.poll()
                sleep(0.005)
        result = {
            name: percentiles(samples)
            for name, samples in controller.live_timings.items()
        }
        result["first_interim_ms"] = percentiles(source.first_interim_ms)
        result["lost"] = source.lost + controller.live_answer_drops
        result["duplicate_questions"] = controller.live_detector.duplicates
        print(json.dumps(result, indent=2))
    finally:
        controller.close()
        controller._source.shutdown(wait=True)
        controller._stt.shutdown(wait=True)
        controller.orchestrator.close(timeout=2)


if __name__ == "__main__":
    main()
