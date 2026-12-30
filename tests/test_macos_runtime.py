"""Offline Quartz tests plus process tests for a real POSIX host."""

import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pynput import keyboard

from platform_adapters.macos import process_guard, single_instance
from platform_adapters.macos.hotkeys import MacOSHotkeyBackend

ROOT = Path(__file__).resolve().parents[1]


def quartz_api():
    return SimpleNamespace(
        CGPreflightListenEventAccess=Mock(return_value=True),
        kCGEventKeyDown=10,
        kCGEventOtherMouseDown=25,
        kCGEventOtherMouseUp=26,
        kCGEventFlagMaskControl=1,
        kCGEventFlagMaskAlternate=2,
        kCGEventFlagMaskShift=4,
        kCGEventFlagMaskCommand=8,
        kCGKeyboardEventKeycode="key",
        kCGKeyboardEventAutorepeat="repeat",
        kCGMouseEventButtonNumber="button",
        kCGEventSourceUnixProcessID="injected",
        kCGSessionEventTap=1,
        kCGHeadInsertEventTap=0,
        kCGEventTapOptionListenOnly=1,
        kCFRunLoopDefaultMode="default",
        kCFRunLoopRunTimedOut=3,
        CGEventGetIntegerValueField=lambda event, name: event.get(name, 0),
        CGEventGetFlags=lambda event: event["flags"],
        CGEventGetType=lambda event: event["kind"],
        CGEventGetLocation=lambda event: (15, 20),
        CGEventMaskBit=lambda kind: 1 << kind,
        CGEventTapCreate=Mock(),
        CGEventTapEnable=Mock(),
        CGEventTapIsEnabled=Mock(return_value=True),
        CFMachPortCreateRunLoopSource=Mock(),
        CFRunLoopGetCurrent=Mock(),
        CFRunLoopAddSource=Mock(),
        CFRunLoopRunInMode=lambda *_: time.sleep(0.005) or 3,
        CFRunLoopRemoveSource=Mock(),
        CFMachPortInvalidate=Mock(),
        CGEventKeyboardGetUnicodeString=Mock(return_value=(1, "Я")),
    )


class MacInputTests(unittest.TestCase):
    def setUp(self):
        self.api = quartz_api()
        self.hotkeys = MacOSHotkeyBackend()
        modules = patch.dict(sys.modules, Quartz=self.api)
        modules.start()
        self.addCleanup(modules.stop)

    def start(self, listener):
        listener.start_verified()
        self.addCleanup(listener.join, 1)
        self.addCleanup(listener.stop)
        args = self.api.CGEventTapCreate.call_args.args
        self.assertEqual(args[2], self.api.kCGEventTapOptionListenOnly)
        return lambda kind, event: args[4](None, kind, event, args[5])

    def test_denial_creates_no_listener_and_never_prompts(self):
        self.api.CGPreflightListenEventAccess.return_value = False
        with self.assertRaises(PermissionError):
            self.hotkeys.create_keyboard({"<alt>+m": Mock()})
        with self.assertRaises(PermissionError):
            self.hotkeys.create_mouse(Mock())
        self.api.CGEventTapCreate.assert_not_called()

    def test_null_or_disabled_tap_never_announces_ready(self):
        for tap in (None, object()):
            self.api.CGEventTapCreate.return_value = tap
            self.api.CGEventTapIsEnabled.return_value = False
            listener = self.hotkeys.create_keyboard({"<ctrl>+<shift>+<f11>": Mock()})
            with self.assertRaises(OSError):
                listener.start_verified()
            self.assertFalse(listener.is_alive())
        self.api.CFMachPortInvalidate.assert_called_once()

    def test_handler_failure_stops_and_invalidates_tap(self):
        broken = Mock(side_effect=RuntimeError("private"))
        listener = self.hotkeys.create_keyboard({"<alt>+m": broken})
        send = self.start(listener)
        event = {"key": 46, "flags": 2}
        self.assertIs(send(10, event), event)
        listener.join(1)
        self.assertFalse(listener.is_alive())
        self.api.CFMachPortInvalidate.assert_called_once()
        self.assertIs(send(10, event), event)
        broken.assert_called_once_with()

    def test_unavailable_or_ambiguous_shortcuts_do_not_start_taps(self):
        for shortcuts in (
            {"<ctrl>+<unsupported>": Mock()},
            {"<alt>+a+b": Mock()},
            {"<alt_l>+m": Mock(), "<alt_r>+m": Mock()},
        ):
            with self.assertRaises(OSError):
                self.hotkeys.create_keyboard(shortcuts)
        self.api.CGEventTapCreate.assert_not_called()

    def test_option_physical_key_function_key_and_no_ghost_activation(self):
        mode, audio = Mock(), Mock()
        listener = self.hotkeys.create_keyboard(
            {"<alt>+m": mode, "<ctrl>+<shift>+<f11>": audio}
        )
        send = self.start(listener)
        for event in (
            {"key": 46, "flags": 0},
            {"key": 46, "flags": 3},
            {"key": 46, "flags": 2, "repeat": 1},
            {"key": 46, "flags": 2, "injected": 1},
        ):
            self.assertIs(send(10, event), event)
        mode.assert_not_called()
        send(10, {"key": 46, "flags": 2})
        send(10, {"key": keyboard.Key.f11.value.vk, "flags": 5})
        mode.assert_called_once_with()
        audio.assert_called_once_with()
        self.api.CGEventKeyboardGetUnicodeString.assert_not_called()
        send(0xFFFFFFFE, None)
        listener.join(1)
        self.assertFalse(listener.is_alive())
        self.api.CFRunLoopRemoveSource.assert_called_once()
        self.api.CFMachPortInvalidate.assert_called_once()
        send(10, {"key": 46, "flags": 2})
        mode.assert_called_once()

    def test_non_latin_binding_requires_matching_modifiers(self):
        action = Mock()
        send = self.start(self.hotkeys.create_keyboard({"<alt_r>+я": action}))
        send(10, {"key": 6, "flags": 0})
        self.api.CGEventKeyboardGetUnicodeString.assert_not_called()
        send(10, {"key": 6, "flags": 2})
        action.assert_called_once_with()

    def test_only_mouse_side_buttons_dispatch(self):
        click = Mock()
        send = self.start(self.hotkeys.create_mouse(click))
        for button in (0, 1, 2, 4):
            send(25, {"kind": 25, "button": button})
        click.assert_called_once_with(15, 20, 4, True)
        self.assertEqual(self.hotkeys.button_action(4), "audio")
        self.assertEqual(self.hotkeys.button_action(3), "screen")
        self.assertIsNone(self.hotkeys.button_action(2))


class ShutdownTests(unittest.TestCase):
    def test_arm_only_once_for_normal_and_interrupted_exit(self):
        for interrupted in (True, False):

            def entry(arm, interrupt=interrupted):
                arm()
                if interrupt:
                    raise KeyboardInterrupt
                return 0

            with patch.object(process_guard, "signal") as api:
                self.assertEqual(
                    process_guard.guarded_entry(entry), 130 if interrupted else 0
                )
                api.setitimer.assert_called_once_with(api.ITIMER_REAL, 6.0)

    @unittest.skipUnless(os.name == "posix", "POSIX kernel timer required")
    def test_kernel_timer_bounds_executor_join_in_child_only(self):
        code = """
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from platform_adapters.macos import process_guard
process_guard.GRACE_SECONDS = 0.3
def entry(arm):
    pool = ThreadPoolExecutor(1)
    pool.submit(Event().wait)
    pool.shutdown(wait=False)
    return 0
raise SystemExit(process_guard.guarded_entry(entry))
"""
        process = subprocess.run([sys.executable, "-c", code], cwd=ROOT, timeout=5)
        self.assertEqual(process.returncode, -signal.SIGALRM)


@unittest.skipUnless(os.name == "posix", "Requires POSIX file locks")
class InstanceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = Path(directory.name) / "runtime"
        location = patch.object(
            single_instance, "_runtime_dir", return_value=self.runtime
        )
        location.start()
        self.addCleanup(location.stop)

    def test_duplicate_signal_release_and_no_stale_signals(self):
        instance = single_instance.SingleInstance
        first = instance("dashboard")
        self.addCleanup(first.close)
        self.assertTrue(first.primary)
        self.assertTrue(instance.exists("dashboard"))
        self.assertFalse(instance.exists("service"))
        second = instance("dashboard")
        self.addCleanup(second.close)
        self.assertFalse(second.primary)
        second.activate()
        second.close()
        self.assertTrue(first.activated())
        self.assertFalse(first.activated())
        first.close()
        self.assertFalse(instance.exists("dashboard"))
        replacement = instance("dashboard")
        self.addCleanup(replacement.close)
        self.assertTrue(replacement.primary)
        self.assertFalse(replacement.activated())

    def test_reject_insecure_directory_and_symbolic_links(self):
        instance = single_instance.SingleInstance
        self.runtime.mkdir()
        self.runtime.chmod(0o755)
        with self.assertRaises(PermissionError):
            instance("service")
        self.runtime.chmod(0o700)
        target = self.runtime / "unrelated"
        target.write_bytes(b"untouched")
        (self.runtime / "service.lock").symlink_to(target)
        with self.assertRaises(OSError):
            instance("service")
        self.assertEqual(target.read_bytes(), b"untouched")
        with self.assertRaises(ValueError):
            instance("../other")
