# ruff: noqa: E402 - protect native imports with the process boundary first.
if __name__ == "__main__":
    from platform_adapters.windows.process_guard import guarded_entry

    def _bootstrap(shutdown_notify):
        from main import main

        return main(shutdown_notify)

    raise SystemExit(guarded_entry(_bootstrap))

import json
import os
import signal
import sys
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic

from config.settings import load_settings, service_signature, validate_hotkeys
from core.controller import ApplicationController, ViewKind
from platform_adapters.windows.composition import build_dependencies, configure_dpi
from platform_adapters.windows.single_instance import SingleInstance
from ui.snipping_tool import SnippingOverlay
from ui.stealth_hud import StealthHUD
from ui.transcript_review import TranscriptReview


class GhostAssistApp:
    def __init__(self, settings, dependencies=None, shutdown_notify=None):
        self.shutdown_notify = shutdown_notify or (lambda: None)
        dependencies = dependencies or build_dependencies(settings)
        self.settings = settings
        self.controller = ApplicationController(settings, dependencies)
        self.llm = dependencies.llm
        self.screen_capture = dependencies.screen
        self.audio_capture = dependencies.audio
        self.hotkeys = dependencies.hotkeys
        self.hud = StealthHUD()
        self.commands = Queue(maxsize=32)
        self.cancel_requested = Event()
        self.close_requested = Event()
        self.hotkeys_suspended = Event()
        self.listeners = []
        self.listener_failed = False
        self.managed = False
        self.overlay = None
        self.review = None
        self.closing = False
        self.shutdown_deadline = None
        self.shutdown_reported = False
        self.hud.root.protocol("WM_DELETE_WINDOW", self.close)

    @property
    def sessions(self):
        return self.controller.sessions

    @property
    def future(self):
        return self.controller.orchestrator.future

    def enqueue(self, action):
        if action == self.close:
            self.close_requested.set()
        elif action == self.cancel:
            self.cancel_requested.set()
        else:
            try:
                self.commands.put_nowait(action)
            except Full:
                pass

    def capture(self):
        self.controller.capture()

    def snip(self):
        self.controller.snip()

    def audio(self):
        self.controller.audio()

    def switch_mode(self):
        self.controller.switch_mode()

    def _dismiss(self):
        if self.overlay:
            self.overlay.close()
            self.overlay = None
        if self.review:
            self.review.destroy()
            self.review = None

    def cancel(self):
        self.controller.cancel()
        self._dismiss()

    def cancel_review(self):
        self.controller.cancel_current()
        self._dismiss()

    def _select(self, task_id):
        def selected(bbox):
            self.overlay = None
            self.controller.selected(task_id, bbox)

        try:
            self.overlay = SnippingOverlay(self.hud.root, selected)
            return True
        except Exception:  # noqa: BLE001 - UI boundary
            self.controller.cancel_current()
            self.hud.update_text("Не удалось открыть окно выделения.", "ОШИБКА")
            return False

    def _review(self, task_id, text):
        def submit(question):
            if self.controller.confirm(task_id, question):
                if self.review:
                    self.review.destroy()
                    self.review = None

        self.review = TranscriptReview(self.hud.root, text, submit, self.cancel_review)
        if self.settings.auto_send_transcript:

            def auto_submit():
                if (
                    self.review
                    and self.controller.active
                    and self.controller.active.request.task_id == task_id
                ):
                    self.review.submit()
                    if self.review:
                        self.hud.root.after(25, auto_submit)

            self.review.after(0, auto_submit)

    def poll(self):
        if not self.closing and any(
            not listener.is_alive() for listener in self.listeners
        ):
            self.listener_failed = True
            self.close()
        if self.close_requested.is_set():
            self.close()
        if self.cancel_requested.is_set():
            self.cancel_requested.clear()
            self.cancel()
            while not self.commands.empty():
                try:
                    self.commands.get_nowait()
                except Empty:
                    break
        if not self.closing:
            for _ in range(32):
                try:
                    self.commands.get_nowait()()
                except Empty:
                    break
        for event in self.controller.poll(self.cancel_requested):
            # An input hook can request cancellation while controller.poll runs.
            if self.cancel_requested.is_set() or self.close_requested.is_set():
                self.cancel()
                break
            if event.kind is ViewKind.DISPLAY:
                if event.status == "LIVE · ЗАХВАТ АКТИВЕН" and not self.hud.is_visible:
                    self.hud.toggle_visibility()
                self.hud.update_text(event.text, event.status)
                if self.managed and event.status and event.status.startswith("ОШИБКА"):
                    print("GHOST_ERROR task", flush=True)
            elif event.kind is ViewKind.SELECT and not self.closing:
                if not self._select(event.task_id):
                    break
            elif event.kind is ViewKind.REVIEW and not self.closing:
                try:
                    self._review(event.task_id, event.text)
                except Exception:  # noqa: BLE001 - isolate a failing UI adapter
                    self.controller.cancel_current()
                    self._dismiss()
                    self.hud.update_text(
                        "Не удалось открыть проверку текста.", "ОШИБКА"
                    )
                    break
            elif event.kind is ViewKind.DISMISS:
                self._dismiss()
        if self.managed:
            state = (
                self.controller.context.mode,
                bool(self.hud.is_visible),
                bool(self.hud.is_docked_top),
                bool(
                    self.controller.monitoring
                    or (
                        self.controller.active
                        and self.controller.active.kind == "audio"
                        and not self.controller.active.stop.is_set()
                    )
                ),
            )
            if state != getattr(self, "_last_state", None):
                self._last_state = state
                print("GHOST_STATE " + json.dumps(state), flush=True)
            live_status = self.controller.live_status
            if live_status != getattr(self, "_last_live_status", None):
                self._last_live_status = live_status
                print("GHOST_LIVE " + " ".join(live_status), flush=True)
            counts = tuple(
                len(self.sessions.snapshot(mode)[1]) for mode in ("TEST", "INTERVIEW")
            )
            if counts != getattr(self, "_last_counts", None):
                self._last_counts = counts
                print(f"GHOST_SESSION {counts[0]} {counts[1]}", flush=True)
        if self.closing:
            if self.controller.stopped:
                self.hud.root.destroy()
                return
            if monotonic() >= self.shutdown_deadline and not self.shutdown_reported:
                self.shutdown_reported = True
                print(
                    "Истёк срок штатного завершения службы; закрываю UI.",
                    file=sys.stderr,
                )
                self.hud.root.destroy()
                return
        self.hud.root.after(25, self.poll)

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.shutdown_notify()
        self.shutdown_deadline = monotonic() + 3
        self.controller.close()
        self._dismiss()
        for listener in self.listeners:
            listener.stop()

    def watch_parent(self, fd):
        try:
            while True:
                command = os.read(fd, 1)
                if not command:
                    break
                if command == b"C":
                    self.enqueue(self.cancel)
                elif command == b"S":
                    self.hotkeys_suspended.set()
                elif command == b"R":
                    self.hotkeys_suspended.clear()
                elif command == b"H":
                    self.enqueue(self.hud.toggle_visibility)
                elif command == b"D":
                    self.enqueue(self.hud.toggle_dock_position)
                elif command == b"M":
                    self.enqueue(self.switch_mode)
                elif command == b"B":
                    self.enqueue(self.controller.start_live)
                elif command == b"P":
                    self.enqueue(self.controller.pause_live)
                elif command == b"E":
                    self.enqueue(self.controller.stop_live)
                elif command == b"A":
                    self.enqueue(self.controller.answer_latest)
        except OSError:
            pass
        self.enqueue(self.close)

    def run(self, managed):
        settings = self.settings
        self.managed = managed
        previous_signal = signal.signal(
            signal.SIGINT, lambda *_: self.enqueue(self.close)
        )
        bindings = {
            settings.hotkey_screen: self.capture,
            settings.hotkey_snip: self.snip,
            settings.hotkey_audio: self.controller.push_to_talk,
            settings.hotkey_live: self.controller.toggle_live,
            settings.hotkey_live_pause: self.controller.pause_live,
            settings.hotkey_live_answer: self.controller.answer_latest,
            settings.hotkey_live_mode: self.controller.switch_live_mode,
            settings.hotkey_mode: self.switch_mode,
            settings.hotkey_hud: self.hud.toggle_visibility,
            settings.hotkey_dock: self.hud.toggle_dock_position,
            settings.hotkey_cancel: self.cancel,
            settings.hotkey_page_up: lambda: self.hud.scroll(-1),
            settings.hotkey_page_down: lambda: self.hud.scroll(1),
        }

        def click(x, y, button, pressed):
            action = self.hotkeys.button_action(button)
            if pressed and action:
                self.enqueue(self.capture if action == "screen" else self.audio)

        def dispatch_hotkey(action):
            if not self.hotkeys_suspended.is_set():
                self.enqueue(action)

        try:
            self.listeners = [
                self.hotkeys.create_keyboard(
                    {
                        key: lambda action=action: dispatch_hotkey(action)
                        for key, action in bindings.items()
                    }
                ),
                self.hotkeys.create_mouse(on_click=click),
            ]
            self.listeners[0].start_verified()
            self.listeners[1].start()
            if managed:
                print(
                    "GHOST_READY "
                    + json.dumps(
                        {
                            "signature": service_signature(settings),
                            "generation": settings.resolve_binding("generation"),
                            "transcription": settings.resolve_binding("transcription"),
                            "vad": settings.vad_enabled,
                        }
                    ),
                    flush=True,
                )
                Thread(
                    target=self.watch_parent, args=(sys.stdin.fileno(),), daemon=True
                ).start()
            self.hud.root.after(25, self.poll)
            self.hud.run()
            if self.listener_failed:
                raise RuntimeError("Global input listener stopped unexpectedly")
        finally:
            self.close()
            signal.signal(signal.SIGINT, previous_signal)


def main(shutdown_notify=None):
    try:
        instance = SingleInstance("service")
        if not instance.primary:
            instance.close()
            print("Служба GhostAssist уже запущена.", file=sys.stderr)
            return 3
        try:
            return (
                run_service()
                if shutdown_notify is None
                else run_service(shutdown_notify)
            )
        finally:
            instance.close()
    except KeyboardInterrupt:
        return 0
    except Exception:  # noqa: BLE001 - isolate the application boundary
        print(
            "Не удалось запустить службу. Проверьте настройки и зависимости.",
            file=sys.stderr,
        )
        return 1


def run_service(shutdown_notify=None):
    settings = load_settings()
    validate_hotkeys(settings)
    if not settings.has_api_key:
        print(
            "Укажите в .env ключи выбранных провайдеров: "
            + ", ".join(settings.missing_credentials),
            file=sys.stderr,
        )
        return 2
    # Tk and MSS must see the same physical desktop coordinates.
    configure_dpi()
    app = (
        GhostAssistApp(settings)
        if shutdown_notify is None
        else GhostAssistApp(settings, shutdown_notify=shutdown_notify)
    )
    app.run("--managed" in sys.argv)
    return 0
