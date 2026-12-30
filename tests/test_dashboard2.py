"""Dashboard 2.0 regression coverage, with local files and fake network only."""

import io
import json
import unittest
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ui.dashboard_service import ServiceActions, parse_status, read_service_status


class ServiceDashboardTests(unittest.TestCase):
    def test_diagnostic_ipc_maps_codes_and_rejects_untrusted_text(self):
        for code in ("auth_failed", "rate_limit", "model_unavailable", "timeout"):
            kind, message = parse_status(
                f"GHOST_ERROR v1 transcription {code}".encode()
            )
            self.assertEqual(kind, "error")
            self.assertIn(code, message)
        self.assertIsNone(parse_status(b"GHOST_ERROR v1 audio capture private"))
        self.assertIsNone(parse_status(b"GHOST_ERROR v1 private auth_failed"))

    def test_status_parser_rejects_unknown_or_secret_text(self):
        self.assertIsNone(parse_status(b"private-key error"))
        self.assertIsNone(parse_status(b'GHOST_STATE ["TEST", 1, false, false]'))
        self.assertIsNone(parse_status(b'GHOST_READY {"signature":"private"}'))
        self.assertEqual(
            parse_status(b'GHOST_STATE ["INTERVIEW", true, false, true]'),
            ("state", ["INTERVIEW", True, False, True]),
        )
        self.assertEqual(parse_status(b"GHOST_SESSION 3 4"), ("session", (3, 4)))
        self.assertEqual(
            parse_status(b"GHOST_LIVE live_auto listening"),
            ("conversation", ("live_auto", "listening")),
        )
        self.assertIsNone(parse_status(b"GHOST_LIVE live_auto private"))
        for code in (
            "idle",
            "recording",
            "review",
            "processing",
            "streaming",
            "selecting",
        ):
            self.assertEqual(
                parse_status(f"GHOST_TASK {code}".encode()), ("task", code)
            )
        self.assertIsNone(parse_status(b"GHOST_TASK unknown"))
        self.assertIsNone(parse_status(b"GHOST_TASK recording private"))

    def test_foreground_status_distinguishes_recording_transcription_and_review(self):
        from core.orchestrator import Lifecycle
        from main import task_status

        operation = SimpleNamespace(
            kind="audio", stage="audio", stop=Event(), discard=False
        )
        controller = SimpleNamespace(
            active=operation,
            orchestrator=SimpleNamespace(state=Lifecycle.RUNNING),
            segments=None,
        )
        self.assertEqual(task_status(controller), "recording")
        controller.segments = object()
        self.assertEqual(task_status(controller), "processing")
        controller.segments = None
        operation.stop.set()
        self.assertEqual(task_status(controller), "processing")
        operation.stage = "transcription"
        self.assertEqual(task_status(controller), "processing")
        controller.orchestrator.state = Lifecycle.WAITING
        self.assertEqual(task_status(controller), "review")
        controller.orchestrator.state = Lifecycle.RUNNING
        operation.stage = "generation"
        self.assertEqual(task_status(controller), "streaming")
        operation.discard = True
        self.assertEqual(task_status(controller), "processing")
        operation.discard = False
        operation.kind = "screen"
        controller.orchestrator.state = Lifecycle.CREATED
        self.assertEqual(task_status(controller), "selecting")
        controller.active = None
        controller.busy = True
        controller.monitoring = False
        self.assertEqual(task_status(controller), "processing")
        controller.monitoring = True
        self.assertEqual(task_status(controller), "idle")

    def test_managed_poll_only_reports_phase_changes_without_private_text(self):
        from config.settings import Settings
        from core.orchestrator import TaskOrchestrator
        from main import GhostAssistApp

        with patch("main.StealthHUD"):
            deps = Mock(orchestrator=TaskOrchestrator())
            app = GhostAssistApp(Settings(_env_file=None), dependencies=deps)
        self.addCleanup(app.close)
        app.managed = True
        with patch("main.print") as output, patch("main.SnippingOverlay"):
            app.poll()
            app.poll()
            app.snip()
            app.controller.active.question = "private transcript"
            app.poll()
            app.poll()
            app.cancel()
            app.poll()
        lines = [call.args[0] for call in output.call_args_list]
        self.assertNotIn("private transcript", str(lines))
        self.assertEqual(
            [line for line in lines if line.startswith("GHOST_TASK ")],
            ["GHOST_TASK idle", "GHOST_TASK selecting", "GHOST_TASK idle"],
        )

    def test_bounded_status_reader_drops_large_lines(self):
        process = SimpleNamespace(
            stdout=io.BytesIO(b"x" * 100000 + b"\nGHOST_SESSION 2 3\n")
        )
        queue = Queue(1)
        read_service_status(process, queue)
        self.assertEqual(queue.get_nowait(), (process, ("session", (2, 3))))
        self.assertTrue(process.stdout.closed)

    def test_apply_restarts_only_owned_service_after_save(self):
        app = SimpleNamespace(
            external_service=False,
            guard_profile=Mock(return_value=True),
            settings=SimpleNamespace(has_api_key=True),
            _service_running=Mock(return_value=True),
            _stop_process=Mock(),
            request_save=Mock(),
            restart_pending=False,
        )
        ServiceActions.apply_and_restart(app)
        app._stop_process.assert_not_called()
        app.request_save.call_args.kwargs["done"](True)
        app._stop_process.assert_called_once()
        self.assertTrue(app.restart_pending)

    def test_external_service_is_not_restarted(self):
        app = SimpleNamespace(
            external_service=True,
            set_error=Mock(),
            request_save=Mock(),
            _stop_process=Mock(),
        )
        ServiceActions.apply_and_restart(app)
        app.request_save.assert_not_called()
        app._stop_process.assert_not_called()

    def test_parent_hud_and_mode_commands_only_enqueue_main_thread_actions(self):
        import os
        from threading import Thread

        from main import GhostAssistApp

        reader, writer = os.pipe()
        app = SimpleNamespace(
            enqueue=Mock(),
            shutdown_notify=Mock(),
            hud=SimpleNamespace(
                toggle_visibility=object(), toggle_dock_position=object()
            ),
            switch_mode=object(),
            controller=SimpleNamespace(
                start_live=object(),
                pause_live=object(),
                stop_live=object(),
                answer_latest=object(),
                push_to_talk=object(),
                switch_live_mode=object(),
            ),
            close=object(),
        )
        thread = Thread(target=GhostAssistApp.watch_parent, args=(app, reader))
        try:
            thread.start()
            os.write(writer, b"HDMBPEATL?")
            os.close(writer)
            writer = None
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(
                [call.args[0] for call in app.enqueue.call_args_list],
                [
                    app.hud.toggle_visibility,
                    app.hud.toggle_dock_position,
                    app.switch_mode,
                    app.controller.start_live,
                    app.controller.pause_live,
                    app.controller.stop_live,
                    app.controller.answer_latest,
                    app.controller.push_to_talk,
                    app.controller.switch_live_mode,
                    app.close,
                ],
            )
        finally:
            if writer is not None:
                os.close(writer)
            os.close(reader)

    def test_real_control_commands_are_allowlisted(self):
        process = Mock()
        app = SimpleNamespace(
            service_state="running",
            _service_running=Mock(return_value=True),
            assistant_process=process,
            set_error=Mock(),
        )
        for command in (b"H", b"D", b"M", b"C", b"T", b"L"):
            self.assertTrue(ServiceActions.send_service(app, command))
        self.assertFalse(ServiceActions.send_service(app, b"unknown"))
        self.assertFalse(ServiceActions.send_service(app, b"TL"))
        app.service_state = "stopping"
        self.assertFalse(ServiceActions.send_service(app, b"T"))
        self.assertFalse(ServiceActions.send_service(app, b"L"))
        self.assertEqual(process.stdin.write.call_count, 6)


class ServiceStatusLifecycleTests(unittest.TestCase):
    def test_ready_and_latest_task_survive_status_flood(self):
        from config.settings import service_signature

        app = self.app()
        value = {
            "signature": service_signature(app.starting_settings),
            "generation": ["gemini", "gemini-3.5-flash-lite"],
            "transcription": ["gemini", "gemini-3.5-flash-lite"],
            "vad": False,
        }
        app.assistant_process.stdout = io.BytesIO(
            b"GHOST_READY "
            + json.dumps(value).encode()
            + b"\n"
            + b"GHOST_TASK processing\nGHOST_SESSION 2 3\n" * 100
            + b"GHOST_TASK review\n"
        )
        read_service_status(app.assistant_process, app.service_updates)
        self.assertLessEqual(app.service_updates.qsize(), 32)
        ServiceActions._poll_process(app)
        self.assertEqual(app.service_state, "running")
        self.assertEqual(app.task_state, "review")
        self.assertEqual(app.session_counts, (2, 3))

    def test_stale_child_and_late_recording_cannot_override_current_phase(self):
        app = self.app()
        app.service_updates.put((app.assistant_process, ("task", "processing")))
        app.service_updates.put((Mock(), ("task", "recording")))
        ServiceActions._poll_process(app)
        self.assertEqual(app.task_state, "processing")
        app._stop_process()
        self.assertEqual(app.task_state, "idle")
        app.service_updates.put((app.assistant_process, ("task", "recording")))
        ServiceActions._poll_process(app)
        self.assertEqual(app.task_state, "idle")

    def test_startup_timeout_proceeds_to_bounded_shutdown(self):
        app = self.app()
        app.start_deadline = 1
        ServiceActions._poll_process(app)
        self.assertEqual(app.service_state, "stopping")
        app.assistant_process.stdin.close.assert_called_once()
        app.stopping_until = 1
        ServiceActions._poll_process(app)
        app.assistant_process.kill.assert_called_once()
        app.set_error.assert_called_once()

    def test_stop_during_startup_resets_status_and_rejects_late_ready(self):
        app = self.app()
        app.start_deadline = 1
        app._stop_process()
        app.service_updates.put((app.assistant_process, ("ready", {})))
        ServiceActions._poll_process(app)
        self.assertIsNone(app.applied)
        self.assertIsNone(app.start_deadline)
        app.set_error.assert_not_called()

    def test_delete_credential_while_service_starting_stops_owned_process(self):
        from ui.dashboard_actions import SettingsActions

        app = self.app()
        app.key_controls = {"gemini": (Mock(), None, None)}
        app.request_save = lambda changes, done: done(True)
        app.applied_providers = lambda: ServiceActions.applied_providers(app)
        with patch("ui.dashboard_actions.messagebox.askyesno", return_value=True):
            SettingsActions.delete_key(app, "gemini")
        app.assistant_process.stdin.close.assert_called_once()

    def test_early_start_is_retried_after_background_registration(self):
        app = self.app()
        app.assistant_process = None
        app.service_state = "stopped"
        app.save_jobs.busy = True
        ServiceActions.toggle_assistant_process(app)
        self.assertTrue(app.start_requested)
        app.save_jobs.busy = False
        ServiceActions._poll_process(app)
        app.toggle_assistant_process.assert_called_once()

    def test_process_exit_preserves_specific_error(self):
        app = self.app()
        app.assistant_process.poll.return_value = 4
        diagnostic = parse_status(b"GHOST_ERROR v1 hotkeys keyboard_hook")
        app.service_updates.put((app.assistant_process, diagnostic))
        ServiceActions._poll_process(app)
        app.set_error.assert_called_once_with(diagnostic[1])

    def test_denied_mac_input_permission_survives_separate_process_exit_poll(self):
        app = self.app()
        app.assistant_process.poll.return_value = 7
        ServiceActions._poll_process(app)
        self.assertIn("Мониторинг ввода", app.set_error.call_args.args[0])

    def app(self):
        import threading

        from config.settings import Settings

        process = Mock()
        process.poll.return_value = None
        app = SimpleNamespace(
            save_jobs=Mock(),
            probe_jobs=Mock(),
            device_jobs=Mock(),
            closing=False,
            assistant_process=process,
            dashboard_hotkey=None,
            exit_requested=threading.Event(),
            instance=None,
            tray_commands=Queue(64),
            service_updates=Queue(32),
            stopping_until=None,
            start_deadline=10**20,
            starting_settings=Settings(_env_file=None),
            applied=None,
            running_settings=None,
            service_state="starting",
            task_state="idle",
            live_state=None,
            session_counts=(0, 0),
            integrations=False,
            external_service=False,
            tray=SimpleNamespace(
                running=False, externally_running=False, ready=threading.Event()
            ),
            set_error=Mock(),
            refresh_summary=Mock(),
            after=Mock(),
            _poll_process=Mock(),
            restart_pending=False,
            toggle_assistant_process=Mock(),
            _finish_exit=Mock(),
        )
        app._service_running = lambda: ServiceActions._service_running(app)
        app._stop_process = lambda: ServiceActions._stop_process(app)
        return app

    def test_ready_acknowledges_actual_config_and_stale_process_is_ignored(self):
        from config.settings import service_signature

        app = self.app()
        value = {
            "signature": service_signature(app.starting_settings),
            "generation": ["gemini", "gemini-3.5-flash-lite"],
            "transcription": ["gemini", "gemini-3.5-flash-lite"],
            "vad": False,
        }
        app.service_updates.put((Mock(), ("session", (99, 99))))
        app.service_updates.put((app.assistant_process, ("ready", value)))
        app.service_updates.put(
            (app.assistant_process, ("state", ["TEST", True, False, False]))
        )
        ServiceActions._poll_process(app)
        self.assertEqual(app.service_state, "running")
        self.assertIs(app.running_settings, app.starting_settings)
        self.assertEqual(app.session_counts, (0, 0))
        self.assertEqual(app.live_state[0], "TEST")

    def test_different_child_snapshot_does_not_claim_saved_settings_active(self):
        app = self.app()
        value = {
            "signature": "0" * 64,
            "generation": ["openai", "gpt-5.6-terra"],
            "transcription": ["openai", "gpt-transcribe"],
            "vad": False,
        }
        app.service_updates.put((app.assistant_process, ("ready", value)))
        ServiceActions._poll_process(app)
        self.assertIsNone(app.running_settings)
        self.assertEqual(app.applied["generation"][0], "openai")

    def test_stopping_rejects_late_results_and_watchdog_kills_only_owned_child(self):
        app = self.app()
        app.start_deadline = None
        app.stopping_until = 1
        app.service_state = "stopping"
        app.service_updates.put((app.assistant_process, ("session", (99, 99))))
        ServiceActions._poll_process(app)
        self.assertEqual(app.session_counts, (0, 0))
        app.assistant_process.kill.assert_called_once()

    def test_crash_resets_status_and_sessions(self):
        app = self.app()
        app.assistant_process.poll.return_value = 7
        app.assistant_process.stdin.close.side_effect = BrokenPipeError
        app.session_counts = (4, 2)
        app.task_state = "streaming"
        ServiceActions._poll_process(app)
        self.assertEqual(app.service_state, "error")
        self.assertIsNone(app.assistant_process)
        self.assertEqual(app.session_counts, (0, 0))
        self.assertEqual(app.task_state, "idle")
        app.set_error.assert_called_once()

    def test_restart_before_poll_reaps_dead_child_even_with_broken_pipe(self):
        from pathlib import Path

        app = self.app()
        process = app.assistant_process
        process.poll.return_value = 7
        process.stdin.close.side_effect = BrokenPipeError
        app.settings_path = Path("isolated-dashboard.env")
        app.save_jobs.busy = False
        ServiceActions.toggle_assistant_process(app)
        process.stdin.close.assert_called_once()
        self.assertIsNone(app.assistant_process)
        self.assertEqual(app.service_state, "stopped")

    def test_exit_during_job_callback_never_touches_destroyed_widgets(self):
        app = self.app()

        def exit_now():
            app.closing = True
            app.assistant_process = None

        app.save_jobs.poll.side_effect = exit_now
        ServiceActions._poll_process(app)
        app.refresh_summary.assert_not_called()
        app.after.assert_not_called()


class ScrollbarBridgeTests(unittest.TestCase):
    def test_recursive_scroll_updates_are_coalesced_and_shutdown_ignores_them(self):
        from ui.dashboard_components import ScrollbarBridge

        root = SimpleNamespace(destroying=False)
        callbacks = []
        owner = SimpleNamespace(
            winfo_toplevel=lambda: root,
            after=lambda delay, callback: callbacks.append(callback) or len(callbacks),
        )
        scrollbar = Mock()
        bridge = ScrollbarBridge(owner, scrollbar)
        bridge.set(0, 0.4)
        bridge.set(0, 0.6)
        self.assertEqual(len(callbacks), 1)
        scrollbar.set.side_effect = lambda *values: bridge.set(0.1, 0.8)
        callbacks.pop(0)()
        scrollbar.set.assert_called_once_with(0.0, 0.6)
        self.assertEqual(len(callbacks), 1)
        scrollbar.set.side_effect = None
        callbacks.pop(0)()
        scrollbar.set.assert_called_with(0.1, 0.8)
        self.assertEqual(callbacks, [])
        root.destroying = True
        bridge.set(0, 1)
        self.assertEqual(callbacks, [])
