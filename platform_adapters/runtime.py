"""Select the process boundary before importing GUI or native integrations."""

import sys

if sys.platform == "darwin":
    from platform_adapters.macos.process_guard import guarded_entry
    from platform_adapters.macos.single_instance import SingleInstance
elif sys.platform == "win32":
    from platform_adapters.windows.process_guard import guarded_entry
    from platform_adapters.windows.single_instance import SingleInstance
else:
    raise RuntimeError("GhostAssist поддерживает Windows и macOS.")

__all__ = ["SingleInstance", "guarded_entry"]
