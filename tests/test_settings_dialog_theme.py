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
    def __init__(self, texts=("Light", "Dark")) -> None:
        self._actions = [QAction(text) for text in texts]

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
            "wheel_action_group",
        )
    }
    groups["theme_group"] = _Group(("Follow system", "Light mode", "Dark mode"))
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


def test_a_theme_pick_acknowledges_itself_and_defers_the_switch(
    qapp: QApplication,
) -> None:
    """Picking 外观 must show that something happened, then do the switch.

    The switch is synchronous on the GUI thread, so on a busy window the click used
    to look ignored: the combo kept the old colours and nothing moved until the
    palette change finally ran. The badge is painted first and the switch runs on
    the next event-loop turn.
    """

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox

    from iPhoto.gui.ui.widgets import settings_dialog

    ThemeManager._apply_palette(_Mixer(), LIGHT_THEME)  # type: ignore[arg-type]

    header = _header()
    theme_actions = header.theme_group.actions()
    for action, value in zip(theme_actions, ("system", "light", "dark")):
        action.triggered.connect(lambda _checked=False, v=value: _APPLIED.append(v))

    dialog = settings_dialog.SettingsDialog(header)
    dialog.resize(600, 400)
    dialog.show()
    qapp.processEvents()

    combo = next(
        c
        for c in dialog.findChildren(QComboBox)
        if c.count() == len(theme_actions) and c.itemText(0) == theme_actions[0].text()
    )
    badge = dialog._theme_switch_badge
    assert badge is not None and not badge.isVisible()

    _APPLIED.clear()
    combo.setCurrentIndex(2)
    combo.activated[int].emit(2)

    # The click is acknowledged at once, and nothing has switched yet.
    assert badge.isVisible()
    assert _APPLIED == []

    QTest.qWait(120)
    assert _APPLIED == ["dark"]
    # Fast switch: the badge is gone again, so it never turns into noise.
    assert not badge.isVisible()

    dialog.close()


_APPLIED: list[str] = []
