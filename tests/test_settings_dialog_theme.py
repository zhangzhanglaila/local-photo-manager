"""The settings window must follow a theme switch made from inside it.

Its sheet is built from hex tokens chosen by an "is this dark?" test on the
palette. That test read the dialog's *own* palette, which a styled window reports
as a colourless ``Window`` (the stylesheet sets ``background: transparent``), so it
always answered "dark": picking 浅色 left the window black.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from PySide6.QtGui import QAction, QPalette
from PySide6.QtWidgets import QApplication

from iPhoto.gui.ui.theme_manager import DARK_THEME, LIGHT_THEME, ThemeManager


@pytest.fixture()
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


class _Mixer:
    _mix = staticmethod(ThemeManager._mix)


class _Group:
    def __init__(self) -> None:
        self._actions = [QAction("Light"), QAction("Dark")]

    def actions(self):
        return self._actions


def _header() -> SimpleNamespace:
    groups = {
        name: _Group()
        for name in (
            "export_destination_group",
            "export_format_group",
            "language_group",
            "share_action_group",
            "theme_group",
            "wheel_action_group",
        )
    }
    actions = {
        name: QAction(name)
        for name in (
            "bind_library_action",
            "change_workspace_action",
            "download_map_extension_action",
            "export_all_edited_action",
            "export_selected_action",
            "find_duplicates_action",
            "open_album_action",
            "rebuild_links_action",
            "run_setup_action",
            "smart_album_event_action",
            "smart_album_location_action",
            "smart_album_theme_action",
            "smart_album_time_action",
            "toggle_face_names_action",
            "toggle_filmstrip_action",
            "toggle_hidden_people_action",
            "toggle_semantic_search_action",
        )
    }
    precision = {tier: QAction(tier) for tier in ("strict", "balanced", "loose")}
    return SimpleNamespace(**groups, **actions, search_precision_actions=precision)


def test_settings_sheet_follows_the_application_palette(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets import settings_dialog

    ThemeManager._apply_palette(_Mixer(), DARK_THEME)  # type: ignore[arg-type]
    dialog = settings_dialog.SettingsDialog(_header())
    dialog.resize(600, 400)
    dark_sheet = dialog._stylesheet()
    assert "#1C1C1E" in dark_sheet

    ThemeManager._apply_palette(_Mixer(), LIGHT_THEME)  # type: ignore[arg-type]
    qapp.processEvents()
    light_sheet = dialog._stylesheet()
    assert "#FFFFFF" in light_sheet or "#F9F9F9" in light_sheet

    # The palette-change handler must have rebuilt the live sheet as well.
    assert "#1C1C1E" not in dialog.styleSheet()

    dialog.close()


def test_theme_palette_helper_prefers_the_application_palette(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.settings_dialog import _theme_palette

    ThemeManager._apply_palette(_Mixer(), LIGHT_THEME)  # type: ignore[arg-type]
    assert _theme_palette().color(QPalette.ColorRole.Window).name() == "#f5f5f7"


def test_theme_palette_helper_prefers_the_application_palette(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.settings_dialog import _theme_palette

    ThemeManager._apply_palette(_Mixer(), LIGHT_THEME)  # type: ignore[arg-type]
    assert _theme_palette().color(QPalette.ColorRole.Window).name() == "#f5f5f7"
