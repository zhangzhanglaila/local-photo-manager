"""Background tasks and workers.

Every worker is resolved on first access. The eager imports here pulled
``edit_sidebar_preview_worker`` -> ``core.color_resolver`` -> ``numba`` (and, via
numba, ``scipy``) into the startup path through ``asset_import_service``, even
though those workers only run after the user interacts with the edit tools.
"""

from __future__ import annotations

import importlib
from typing import Any

#: Public name -> module that defines it (relative to this package).
_EXPORTS: dict[str, str] = {
    "AssetLoaderWorker": ".asset_loader_worker",
    "EditSidebarPreviewWorker": ".edit_sidebar_preview_worker",
    "ImageLoadWorker": ".image_load_worker",
    "InfoPanelMetadataWorker": ".info_panel_metadata_worker",
    "ImportSignals": ".import_worker",
    "ImportWorker": ".import_worker",
    "MoveSignals": ".move_worker",
    "MoveWorker": ".move_worker",
    "PreviewRenderSignals": ".preview_render_worker",
    "PreviewRenderWorker": ".preview_render_worker",
    "ThumbnailGeneratorWorker": ".thumbnail_generator_worker",
    "ThumbnailLoader": ".thumbnail_loader",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value
