"""Runtime/bootstrap entry points for the GUI application.

``RuntimeContext`` is resolved lazily so importing a small helper such as
``iPhoto.bootstrap.qt_shader_cache`` does not construct the facade/service graph
before the splash window exists.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .runtime_context import RuntimeContext

__all__ = ["RuntimeContext"]


def __getattr__(name: str) -> Any:
    if name == "RuntimeContext":
        from .runtime_context import RuntimeContext

        return RuntimeContext
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
