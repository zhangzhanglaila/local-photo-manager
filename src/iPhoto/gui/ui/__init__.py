"""Qt widget package for the iPhoto GUI.

``MainWindow`` is resolved lazily: importing a small helper such as
``iPhoto.gui.ui.typography`` used to execute ``main_window`` (and with it every
widget, the library runtime and ``scipy``) just because it lived under this
package. That work now happens only when ``MainWindow`` is actually used.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .main_window import MainWindow

__all__ = ["MainWindow"]


def __getattr__(name: str) -> Any:
    if name == "MainWindow":
        from .main_window import MainWindow

        return MainWindow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
