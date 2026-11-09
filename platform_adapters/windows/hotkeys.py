"""Windows keyboard listener with an explicit hook installation handshake.

Pynput marks its listener ready before installing the Win32 hook and does not
check the returned hook handle. Keep this small Windows-specific adapter in
step with pynput's message-loop implementation when upgrading the dependency.
"""

from ctypes import wintypes
from threading import Event

from pynput import keyboard, mouse
from pynput._util.win32 import MessageLoop, SystemHook

# Pynput 1.8.2 leaves these at ctypes' default c_int; HHOOK and LRESULT
# must retain their full pointer width on 64-bit Windows.
SystemHook._SetWindowsHookEx.restype = wintypes.HHOOK
SystemHook._UnhookWindowsHookEx.restype = wintypes.BOOL
SystemHook._CallNextHookEx.restype = wintypes.LPARAM


class WindowsHotkeyBackend:
    def create_keyboard(self, bindings):
        return VerifiedGlobalHotKeys(bindings)

    def create_mouse(self, on_click):
        return VerifiedMouseListener(on_click=on_click)

    @staticmethod
    def button_action(button):
        if button == mouse.Button.x1:
            return "screen"
        if button == mouse.Button.x2:
            return "audio"
        return None


class VerifiedHook:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hook_ready = Event()
        self.hook_installed = False

    def _run(self):
        try:
            self._message_loop = MessageLoop()
            with self._receive():
                self._mark_ready()
                self._message_loop.start()
                if not self.running:
                    return
                with SystemHook(self._EVENTS, self._handler) as hook:
                    if not hook._hook:
                        return
                    self.hook_installed = True
                    self.hook_ready.set()
                    for msg in self._message_loop:
                        if not self.running:
                            break
                        if msg.message == self._WM_PROCESS:
                            self._process(msg.wParam, msg.lParam)
                        elif msg.message in self._WM_NOTIFICATIONS:
                            self._on_notification(msg.message, msg.wParam, msg.lParam)
        except Exception:  # noqa: BLE001 - failure is reported without sensitive details
            self.hook_installed = False
        finally:
            self.hook_ready.set()

    def start_verified(self, timeout=2.0):
        self.start()
        if (
            not self.hook_ready.wait(timeout)
            or not self.hook_installed
            or not self.is_alive()
        ):
            self.stop()
            self.join(timeout=0.2)
            raise OSError("Не удалось установить глобальный hook.")


class VerifiedGlobalHotKeys(VerifiedHook, keyboard.GlobalHotKeys):
    def __init__(self, bindings):
        super().__init__(bindings)
        self.bound_keys = {
            key for binding in bindings for key in keyboard.HotKey.parse(binding)
        }

    def canonical(self, key):
        translated = super().canonical(key)
        # The Windows virtual key for alphabetic shortcuts is layout independent.
        # Keep explicit bindings to translated characters working as well.
        vk = getattr(key, "vk", None)
        if vk is not None and 65 <= vk <= 90 and translated not in self.bound_keys:
            physical = keyboard.KeyCode.from_char(chr(vk).lower())
            if physical in self.bound_keys:
                return physical
        return translated


class VerifiedMouseListener(VerifiedHook, mouse.Listener):
    pass
