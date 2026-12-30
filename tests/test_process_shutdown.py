"""Real process assertions: a hidden window is not proof of termination."""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from queue import Queue
from threading import Thread

from ui.dashboard_service import parse_status

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "tools" / "offline_shutdown_probe.py"


@unittest.skipUnless(os.name == "nt", "Windows Job Object integration")
class ProcessShutdownTests(unittest.TestCase):
    def test_managed_interview_commands_and_parent_eof(self):
        process = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(PROBE),
                "service",
                "--managed",
                "--scenario",
                "idle",
                "--auto-exit",
                "25",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=ROOT,
        )
        events = Queue()

        def drain():
            for raw in process.stdout:
                status = parse_status(raw)
                if status:
                    events.put(status)

        reader = Thread(target=drain, daemon=True)
        reader.start()

        def expect(kind, value=None, command=None):
            if command:
                process.stdin.write(command)
                process.stdin.flush()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                name, data = events.get(timeout=max(0.01, deadline - time.monotonic()))
                if name == kind and (
                    value is None
                    or value == data
                    or (kind in ("conversation", "state") and value in data)
                ):
                    return
            self.fail(f"Missing service event {kind}")

        try:
            expect("ready")
            expect("state", "INTERVIEW", b"M")
            expect("task", "recording", b"T")
            expect("task", "streaming", b"T")
            expect("task", "idle", b"C")
            expect("conversation", "listening", b"B")
            expect("conversation", "paused", b"P")
            expect("conversation", "idle", b"E")
            process.stdin.close()
            self.assertEqual(process.wait(timeout=9), 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            reader.join(2)
            process.stdin.close()
            process.stdout.close()
        self.assertFalse(reader.is_alive())

    def probe(self, scenario, mode="controller", auto=False):
        command = [sys.executable, str(PROBE), mode, "--scenario", scenario]
        if auto:
            command += ["--auto-exit", "1"]
        started = time.monotonic()
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT
        )
        try:
            output, error = process.communicate(timeout=14)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(3)
        self.assertLess(time.monotonic() - started, 14)
        self.assertIn(b"GHOST_QA_OWNER", output)
        if scenario == "live":
            self.assertIn(b"GHOST_QA_LIVE_ACTIVE", output)
        self.assertEqual(
            process.returncode,
            124 if scenario == "hang" and mode != "dashboard" else 0,
            error.decode(errors="replace"),
        )
        return process.returncode

    def test_controller_cancellation_record_vad_generation_and_review_exit(self):
        for scenario in ("generation", "record", "vad", "review"):
            with self.subTest(scenario=scenario):
                self.probe(scenario)

    def test_noncooperative_executor_has_bounded_process_exit(self):
        self.probe("hang")

    def test_service_real_ui_exit_during_generation(self):
        self.probe("generation", "service", True)

    def test_service_real_ui_exit_during_live_capture_and_answer(self):
        self.probe("live", "service", True)

    def test_dashboard_and_managed_hung_service_release_process_tree(self):
        self.probe("hang", "dashboard", True)
