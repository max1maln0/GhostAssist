"""System tray callbacks enqueue commands for the Tk thread."""

import subprocess
import sys
from threading import Event, Thread
from time import perf_counter


class Tray:
    def __init__(self, enqueue):
        self.ready = Event()
        self.started_at = self.ready_at = None
        self.hidden_explained = False
        self.running = False
        self.externally_running = False
        self.visible = True
        self.closing = False
        self.enqueue = enqueue
        self.icon = None

    def _create_icon(self):
        import pystray
        from PIL import Image, ImageDraw

        image = Image.new("RGBA", (64, 64), (8, 14, 26, 255))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((12, 8, 52, 54), 16, fill=(16, 185, 129, 255))
        draw.ellipse((22, 23, 28, 29), fill=(8, 14, 26, 255))
        draw.ellipse((36, 23, 42, 29), fill=(8, 14, 26, 255))
        item = pystray.MenuItem

        def command(name):
            return lambda icon, menu_item: self.enqueue(name)

        self.icon = pystray.Icon(
            "GhostAssist",
            image,
            "GhostAssist",
            menu=pystray.Menu(
                item(
                    "Открыть Dashboard",
                    command("show"),
                    default=True,
                    enabled=lambda _: not self.visible and not self.closing,
                ),
                item(
                    "Скрыть Dashboard",
                    command("hide"),
                    enabled=lambda _: self.visible and not self.closing,
                ),
                item(
                    "Запустить службу",
                    command("start"),
                    enabled=lambda _: (
                        not self.running
                        and not self.externally_running
                        and not self.closing
                    ),
                ),
                item(
                    "Остановить службу",
                    command("stop"),
                    enabled=lambda _: self.running and not self.closing,
                ),
                item(
                    "Отменить текущую задачу",
                    command("cancel"),
                    enabled=lambda _: self.running and not self.closing,
                ),
                item(
                    "Завершить GhostAssist",
                    command("exit"),
                    enabled=lambda _: not self.closing,
                ),
            ),
        )

    def start(self):
        self.started_at = perf_counter()
        self._create_icon()

        def setup(icon):
            self.ready_at = perf_counter()
            icon.visible = True
            self.ready.set()

        if sys.platform == "darwin":
            # Tk already drives NSApplication. Only the main thread may touch AppKit.
            self.icon.run_detached(setup=lambda icon: None)
            setup(self.icon)
        else:
            self.icon.run_detached(setup=setup)

    def notify_hidden(self):
        if not self.hidden_explained:
            self.hidden_explained = True
            try:
                self.icon.notify(
                    "GhostAssist работает в трее. Для полного выхода выберите «Завершить GhostAssist».",
                    "Окно скрыто, приложение работает",
                )
            except (OSError, NotImplementedError, subprocess.SubprocessError):
                pass

    def stop(self):
        self.closing = True
        if self.icon is None:
            return
        if self.ready.is_set():
            self.icon.stop()
        else:

            def stop_after_start():
                if self.ready.wait(5):
                    self.icon.stop()

            Thread(target=stop_after_start, daemon=True).start()
