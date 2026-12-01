"""Reusable Qt widgets for the iPhoto GUI.

The exports are resolved on first access instead of eager imports. ``from
iPhoto.gui.ui.widgets import ChromeStatusBar`` therefore loads only that widget,
not the gallery, the map, the video player and the whole editing stack — which
used to happen before the startup splash could be drawn.
"""

from __future__ import annotations

import importlib
from typing import Any

#: Public name -> module that defines it (relative to this package).
_EXPORTS: dict[str, str] = {
    "AlbumSidebar": ".album_sidebar",
    "AssetGridDelegate": ".asset_delegate",
    "AssetGrid": ".asset_grid",
    "ChromeStatusBar": ".chrome_status_bar",
    "CustomTitleBar": ".custom_title_bar",
    "DetailPageWidget": ".detail_page",
    "EditSidebar": ".edit_sidebar",
    "FaceNameOverlayWidget": ".face_name_overlay",
    "FilmstripView": ".filmstrip_view",
    "GalleryGridView": ".gallery_grid_view",
    "GalleryPageWidget": ".gallery_page",
    "ImageViewer": ".image_viewer",
    "InfoPanel": ".info_panel",
    "InformationPopup": ".information_popup",
    "LiveBadge": ".live_badge",
    "MainHeaderWidget": ".main_header",
    "NotificationToast": ".notification_toast",
    "PeopleDashboardWidget": ".people_dashboard",
    "PhotoMapView": ".photo_map_view",
    "PlayerBar": ".player_bar",
    "PreviewWindow": ".preview_window",
    "VideoArea": ".video_area",
    "VideoTrimBar": ".video_trim_bar",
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
