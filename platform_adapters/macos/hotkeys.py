"""Listen-only Quartz shortcuts. Never suppress input or retain typed text."""

from threading import Event, Thread
from weakref import ref

from pynput import keyboard
from pynput._util.darwin_vks import SYMBOLS


def _quartz():
    try:
        import Quartz
    except ImportError:
        raise OSError("Установите зависимости PyObjC для macOS.") from None
    check_access = getattr(Quartz, "CGPreflightListenEventAccess", None)
    if check_access is None:
        raise OSError("Мониторинг ввода требует macOS 10.15 или новее.")
    if not check_access():
        raise PermissionError("Разрешите «Мониторинг ввода» в настройках macOS.")
    return Quartz


def _keyboard_callback(quartz, bindings):
    # Use the modifier snapshot on each key-down. Missing key-up events after
    # focus changes cannot leave a modifier latched. Fn and Caps Lock are ignored.
    modifiers = {
        "ctrl": quartz.kCGEventFlagMaskControl,
        "alt": quartz.kCGEventFlagMaskAlternate,
        "shift": quartz.kCGEventFlagMaskShift,
        "cmd": quartz.kCGEventFlagMaskCommand,
    }
    mask = sum(modifiers.values())
    actions = {}
    translated_flags = set()
    for binding, action in bindings.items():
        flags = 0
        main = []
        for token in binding.lower().split("+"):
            name = token.strip("<>").removesuffix("_l").removesuffix("_r")
            if name in modifiers:
                flags |= modifiers[name]
            else:
                main.append(token)
        if len(main) != 1:
            raise OSError("Для горячей клавиши macOS выберите одну основную клавишу.")
        try:
            (key,) = keyboard.HotKey.parse(main[0])
        except ValueError:
            raise OSError("Клавиша недоступна на macOS.") from None
        if not isinstance(key, keyboard.KeyCode):
            raise OSError("Укажите основную клавишу и модификаторы.")
        if key.char and key.char not in SYMBOLS.values():
            translated_flags.add(flags)
        shortcut = (flags, key.char or key.vk)
        if shortcut in actions:
            raise OSError("Горячие клавиши macOS совпадают.")
        actions[shortcut] = action

    def pressed(event):
        field = quartz.CGEventGetIntegerValueField
        if field(event, quartz.kCGKeyboardEventAutorepeat):
            return
        flags = quartz.CGEventGetFlags(event) & mask
        code = field(event, quartz.kCGKeyboardEventKeycode)
        # Match the physical key even when Option changes the printed symbol,
        # e.g. Option+M generates µ on a US keyboard.
        action = actions.get((flags, code)) or actions.get((flags, SYMBOLS.get(code)))
        if action is None and flags in translated_flags:
            _, char = quartz.CGEventKeyboardGetUnicodeString(event, 8, None, None)
            if char:
                action = actions.get((flags, char.lower()))
        if action:
            action()

    return pressed


def _deliver(proxy, kind, event, context):
    # PyObjC retains the callback and user info. Keep Dashboard and the service
    # out of that ownership chain when a hotkey is rebound.
    listener = context()
    if listener is not None:
        listener.dispatch(kind, event)
    return event


class _EventTap(Thread):
    def __init__(self, quartz, event_types, callback):
        super().__init__(daemon=True, name="GhostAssist-Quartz")
        self._api = quartz
        self._events = event_types
        self._callback = callback
        self._ready = Event()
        self._stopping = Event()

    def start_verified(self, timeout=2.0):
        self.start()
        if (
            not self._ready.wait(timeout)
            or self._stopping.is_set()
            or not self.is_alive()
        ):
            self.stop()
            self.join(timeout=0.3)
            raise OSError("Не удалось подключить обработчик ввода macOS.")

    def stop(self):
        self._stopping.set()

    def dispatch(self, kind, event):
        if self._stopping.is_set():
            return
        if kind not in self._events:
            # Quartz reports a disabled tap with a special event. Fail closed,
            # so the application can report the loss instead of claiming ready.
            self.stop()
            return
        try:
            if not self._api.CGEventGetIntegerValueField(
                event, self._api.kCGEventSourceUnixProcessID
            ):
                self._callback(event)
        except Exception:  # noqa: BLE001 - never propagate through a native callback
            self.stop()

    def run(self):
        q = self._api
        tap = source = loop = None
        try:
            tap = q.CGEventTapCreate(
                q.kCGSessionEventTap,
                q.kCGHeadInsertEventTap,
                q.kCGEventTapOptionListenOnly,
                sum(q.CGEventMaskBit(item) for item in self._events),
                _deliver,
                ref(self),
            )
            if tap is None or self._stopping.is_set():
                return
            loop = q.CFRunLoopGetCurrent()
            source = q.CFMachPortCreateRunLoopSource(None, tap, 0)
            if source is None:
                return
            q.CFRunLoopAddSource(loop, source, q.kCFRunLoopDefaultMode)
            q.CGEventTapEnable(tap, True)
            if not q.CGEventTapIsEnabled(tap):
                return
            self._ready.set()
            while not self._stopping.is_set():
                result = q.CFRunLoopRunInMode(q.kCFRunLoopDefaultMode, 0.2, False)
                if result != q.kCFRunLoopRunTimedOut or not q.CGEventTapIsEnabled(tap):
                    break
        except Exception:  # noqa: BLE001 - dispatch only a safe failure to the UI
            return
        finally:
            self._stopping.set()
            self._ready.set()
            if source is not None:
                q.CFRunLoopRemoveSource(loop, source, q.kCFRunLoopDefaultMode)
            if tap is not None:
                q.CFMachPortInvalidate(tap)


class MacOSHotkeyBackend:
    def create_keyboard(self, bindings):
        q = _quartz()
        return _EventTap(q, (q.kCGEventKeyDown,), _keyboard_callback(q, bindings))

    def create_mouse(self, on_click):
        q = _quartz()

        def clicked(event):
            button = q.CGEventGetIntegerValueField(event, q.kCGMouseEventButtonNumber)
            if button in (3, 4):
                x, y = q.CGEventGetLocation(event)
                on_click(
                    x, y, button, q.CGEventGetType(event) == q.kCGEventOtherMouseDown
                )

        return _EventTap(q, (q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp), clicked)

    @staticmethod
    def button_action(button):
        return {3: "screen", 4: "audio"}.get(button)
