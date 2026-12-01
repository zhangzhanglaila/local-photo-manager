"""GUI package for the iPhoto application.

Importing a submodule (``iPhoto.gui.single_instance``, ``iPhoto.gui.main``, …)
must not drag in the whole UI. This package used to import ``AppFacade`` eagerly,
which pulled the facade, every widget and ``scipy`` through
``reverse_geocoder`` before the splash window could even be created. ``AppFacade``
is now resolved on first access through PEP 562.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .facade import AppFacade

__all__ = ["AppFacade"]


def __getattr__(name: str) -> Any:
    if name == "AppFacade":
        from .facade import AppFacade

        return AppFacade
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
