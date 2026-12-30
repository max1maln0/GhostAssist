"""Select adapters once for the service and for Dashboard device checks."""

import sys

if sys.platform == "darwin":
    from platform_adapters.macos.audio import MacOSAudioCapture as SystemAudio
    from platform_adapters.macos.hotkeys import MacOSHotkeyBackend as SystemHotkeys
    from platform_adapters.screen import MacOSScreenCapture as SystemScreen
else:
    from platform_adapters.screen import DesktopCapture as SystemScreen
    from platform_adapters.windows.audio import WindowsAudioCapture as SystemAudio
    from platform_adapters.windows.hotkeys import WindowsHotkeyBackend as SystemHotkeys

__all__ = ["SystemAudio", "SystemHotkeys", "SystemScreen"]
