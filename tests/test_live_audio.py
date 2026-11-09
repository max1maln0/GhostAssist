import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from config.settings import Settings
from core.controller import ApplicationController
from core.live_audio import LiveAudio
from core.orchestrator import TaskOrchestrator
from core.question_detector import Decision, QuestionDetector
from core.streaming_stt import Transcript


class QuestionTests(unittest.TestCase):
    def test_independent_finals_inside_debounce_are_two_questions(self):
        detector = QuestionDetector()
        first = "Explain TCP flow control"
        second = "Как работает HTTP кэш"
        self.assertIsNone(detector.add(first, 1))
        self.assertEqual(detector.add(second, 1.2), first)
        self.assertIsNone(detector.take(1.3))
        self.assertEqual(detector.take(2), second)

    def test_cumulative_final_and_conjunction_preserve_compound_question(self):
        detector = QuestionDetector()
        self.assertIsNone(detector.add("Explain HTTP caching", 1))
        self.assertIsNone(detector.add("Explain HTTP caching rules", 1.2))
        self.assertIsNone(detector.add("and explain conditional requests", 1.4))
        self.assertEqual(
            detector.take(2),
            "Explain HTTP caching rules and explain conditional requests",
        )

    def test_bilingual_requests_noise_and_service_checks(self):
        detector = QuestionDetector()
        for text in ("А чем отличается LEFT JOIN от INNER JOIN", "Explain hash joins"):
            self.assertIs(detector.classify(text), Decision.ANSWER)
        for text in ("Привет, меня слышно?", "Понятно, спасибо", "I bought apples"):
            self.assertIs(detector.classify(text), Decision.IGNORE)
        self.assertIs(detector.classify("Расскажи про..."), Decision.WAIT)

    def test_debounce_multisegment_and_duplicate(self):
        detector = QuestionDetector(0.5)
        detector.add("Расскажи про...", 1)
        self.assertIsNone(detector.take(2))
        detector.add("индексы PostgreSQL и когда их использовать", 3)
        detector.observe_speech(3.2)
        self.assertIsNone(detector.take(3.6))
        text = detector.take(3.8)
        self.assertIn("индексы PostgreSQL", text)
        detector.add(text.upper(), 5)
        self.assertIsNone(detector.take(6))
        self.assertEqual(detector.duplicates, 1)

    def test_expired_fragment_does_not_join_unrelated_speech(self):
        detector = QuestionDetector()
        detector.add("Расскажи про...", 1)
        detector.add("Я включил камеру", 10)
        detector.add("новый микрофон работает", 11)
        self.assertIsNone(detector.take(12))
        self.assertEqual(detector.pending, "")


class LiveControllerTests(unittest.TestCase):
    def test_close_final_questions_queue_in_order_during_live_capture(self):
        self.app.switch_live_mode()
        self.app.start_live()
        self.assertTrue(self.capture_entered.wait(1))
        first, second = "Explain HTTP caching", "Explain TCP flow control"
        stamp = time.monotonic() - 1
        self.app.live.emit(Transcript(1, stamp, first, True))
        self.app.live.emit(Transcript(2, stamp + 0.1, second, True))
        self.app.poll()
        self.wait_answer()
        self.wait_answer()
        self.assertTrue(self.app.monitoring)
        history = self.app.sessions.snapshot("TEST")[1]
        self.assertEqual([turn.question for turn in history], [first, second])

    def test_context_mode_can_switch_while_listening(self):
        self.app.start_live()
        before = self.app.context.mode
        self.app.switch_mode()
        self.assertNotEqual(self.app.context.mode, before)
        self.assertTrue(self.app.monitoring)

    def setUp(self):
        self.settings = Settings(_env_file=None, audio_mode="live_manual")
        self.capture_entered = threading.Event()
        self.answer_entered = threading.Event()
        self.answer_release = threading.Event()
        self.answer_release.set()

        def capture(stop, cancel, *args, **kwargs):
            self.capture_entered.set()
            stop.wait(3)
            return b""

        def answer(data, mime, prompt, publish, cancel, **options):
            self.answer_entered.set()
            self.answer_release.wait(2)
            publish("Ответ")
            return "Ответ"

        self.deps = SimpleNamespace(
            orchestrator=TaskOrchestrator(),
            audio=SimpleNamespace(record=Mock(side_effect=capture)),
            llm=SimpleNamespace(generate=Mock(side_effect=answer)),
            streaming_stt=SimpleNamespace(
                run=lambda take, emit, status, stop: stop.wait(3)
            ),
        )
        self.app = ApplicationController(self.settings, self.deps)
        self.addCleanup(self.cleanup_app)

    def cleanup_app(self):
        self.answer_release.set()
        self.app.close()
        self.app._source.shutdown(wait=True)
        self.app._stt.shutdown(wait=True)
        self.app.orchestrator.close(timeout=2)

    def emit(self, index, text, *, final=True):
        self.app.live.emit(Transcript(index, time.monotonic() - 1, text, final))
        return self.app.poll()

    def wait_answer(self):
        self.app.orchestrator.future.result(2)
        return self.app.poll()

    def wait_source(self):
        for future in (self.app.source_future, self.app.live_future):
            if future:
                future.result(2)
        self.app.poll()

    def test_manual_requires_command_and_keeps_capture_during_generation(self):
        self.app.toggle_live()
        self.assertTrue(self.capture_entered.wait(1))
        self.emit(1, "How does PostgreSQL work?")
        self.deps.llm.generate.assert_not_called()
        self.answer_release.clear()
        self.app.answer_latest()
        self.app.poll()
        self.assertTrue(self.answer_entered.wait(1))
        self.emit(2, "This is a follow up")
        self.assertTrue(self.app.monitoring)
        self.assertEqual(len(self.app.live_transcripts), 2)
        self.answer_release.set()
        self.wait_answer()
        self.assertEqual(self.deps.llm.generate.call_count, 1)

    def test_auto_100_questions_and_20_start_stop_cycles(self):
        for _ in range(20):
            self.app.toggle_live()
            self.app.switch_live_mode()
            self.app.switch_live_mode()
            self.app.stop_live()
            self.wait_source()
            self.assertTrue(self.app.stopped)
        self.app.switch_live_mode()
        self.app.toggle_live()
        for number in range(100):
            self.emit(number, f"Explain query plan {number}")
            self.wait_answer()
        self.assertEqual(self.deps.llm.generate.call_count, 100)
        self.assertEqual(len(self.app.live_transcripts), 12)
        self.assertLessEqual(len(self.app.live_detector.recent), 32)
        self.emit(100, "Explain query plan 99")
        self.assertEqual(self.deps.llm.generate.call_count, 100)

    def test_queued_questions_and_late_outputs_are_discarded_on_cancel(self):
        self.app.switch_live_mode()
        self.app.toggle_live()
        self.answer_release.clear()
        self.emit(1, "Explain query one")
        self.assertTrue(self.answer_entered.wait(1))
        for index in range(2, 10):
            self.emit(index, f"Explain query number {index}")
        self.assertEqual(len(self.app.live_answers), self.settings.live_queue_size)
        self.assertGreater(self.app.live_answer_drops, 0)
        source = self.app.live
        self.app.cancel()
        source.emit(Transcript(99, time.monotonic(), "private late text", True))
        self.answer_release.set()
        self.wait_answer()
        self.wait_source()
        self.assertFalse(source.finals)
        self.assertFalse(self.app.live_answers)
        self.assertEqual(self.app.sessions.snapshot("TEST")[1], ())

    def test_pause_preserves_context_and_resume_releases_old_source(self):
        self.app.start_live()
        self.emit(1, "Explain database locks")
        old = self.app.live
        self.app.pause_live()
        self.wait_source()
        self.assertEqual(self.app.live_status[1], "paused")
        self.app.pause_live()
        self.assertIsNot(self.app.live, old)
        self.assertTrue(old.stop.is_set())
        self.assertEqual(list(self.app.live_transcripts), ["Explain database locks"])

    def test_transport_failure_falls_back_to_wav_and_enforces_limit(self):
        self.settings.live_request_limit = 1
        self.deps.streaming_stt.run = Mock(side_effect=OSError("private"))
        self.deps.llm.transcribe = Mock(return_value="Explain offline fallback")
        source = LiveAudio(self.settings, self.deps)
        self.addCleanup(source.close)
        worker = threading.Thread(target=source.transcribe, daemon=True)
        worker.start()
        self.assertTrue(source.fallback.wait(1))
        source._segment(1, b"wav", 900)
        source._segment(2, b"wav", 900)
        worker.join(2)
        self.assertFalse(worker.is_alive())
        status, _, finals = source.drain()
        self.assertEqual(status, "LIVE · ЛИМИТ ЗАПРОСОВ")
        self.assertEqual(len(finals), 1)
        self.deps.llm.transcribe.assert_called_once()

    def test_continuous_pcm_pressure_has_fixed_memory_and_clears(self):
        source = LiveAudio(self.settings, self.deps)
        frame = bytes(960)
        for _ in range(12000):
            source._pcm(frame)
        self.assertEqual(source.pcm.qsize(), 64)
        self.assertEqual(source.lost, 12000 - 64)
        source.close()
        self.assertTrue(source.pcm.empty())

    def test_transcript_instruction_echo_is_dropped(self):
        self.app.start_live()
        self.emit(1, "Распознавай речь. Сохрани язык и слова говорящего.")
        self.assertFalse(self.app.live_transcripts)
