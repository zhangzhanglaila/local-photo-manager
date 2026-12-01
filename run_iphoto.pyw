"""Windowed launcher for the desktop shortcut.

``pythonw.exe`` starts without stdout/stderr, and parts of the application (and Qt's
own diagnostics) write to those streams; the process then exits before a window appears,
which looks like "the shortcut does nothing".

This launcher guarantees both streams exist by pointing them at a log file next to the
application log, then hands over to the normal entry point.

The native splash is created *before* ``PySide6`` is imported: Qt's DLLs are the
first multi-second cost on a cold boot, and the whole point of the ctypes splash
is to give feedback while that import happens. Creating it after
``QApplication`` (as this launcher used to) defeated that and left the screen
empty until Qt was ready.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(base) / "iPhoto"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ensure_streams() -> None:
    log_dir = _log_dir()
    if sys.stdout is None:
        sys.stdout = open(log_dir / "launcher.out", "w", buffering=1, encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(log_dir / "launcher.err", "w", buffering=1, encoding="utf-8")


def main() -> int:
    _ensure_streams()

    # Claim the taskbar identity before any window exists (the native splash
    # below is a window too): without it Windows groups the process under
    # Python and keeps the interpreter's icon on the taskbar button.
    try:
        from iPhoto.utils.win32_appid import set_app_user_model_id

        set_app_user_model_id()
    except Exception:  # noqa: BLE001 - cosmetic only
        pass

    # Feedback window first: pure ctypes, no Qt yet. On a cold boot the
    # PySide6 import below can take several seconds; without this the user
    # stares at an empty desktop and assumes the shortcut did nothing.
    native = None
    try:
        from iPhoto.gui.ui.widgets.native_splash import show_native_splash

        native = show_native_splash()
    except Exception:  # noqa: BLE001 - cosmetic only
        native = None

    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)

    # Second launch: ask the running copy to come forward and quit before any
    # Qt window is drawn, so double-clicking the shortcut no longer stacks
    # windows.
    from iPhoto.gui.single_instance import acquire_single_instance

    guard = acquire_single_instance()
    if guard is None:
        if native is not None:
            native.close()
        return 0

    # ``show_native_splash`` swallows failures on its own thread, so a returned
    # object does not guarantee a window. Without this check a failed Win32
    # window would silently cost the user the Qt fallback below.
    splash = native if native is not None and native.is_visible else None
    if native is not None and splash is None:
        native.close()
    if splash is None:
        try:
            from iPhoto.gui.ui.widgets.splash_screen import SplashScreen

            splash = SplashScreen()
            splash.show()
            splash.raise_()
            splash.activateWindow()
            app.processEvents()
        except Exception:  # noqa: BLE001 - never block startup on cosmetics
            splash = None

    from iPhoto.gui.main import main as gui_main

    return gui_main(app=app, splash=splash)


if __name__ == "__main__":
    raise SystemExit(main())
