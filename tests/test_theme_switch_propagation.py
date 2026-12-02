"""A themed widget must re-colour itself even when it is *not* a top-level window.

``QApplication.setPalette`` only reaches windows and widgets that carry no palette
of their own, and any style sheet sets ``WA_SetPalette``. Every widget here builds
its sheet from the application palette, so a *parented* one (the gallery grid sits
inside a stacked widget) never received ``QEvent.PaletteChange``: after switching
to dark it kept the light strip beside the photos, and switching back kept the
dark one. These tests pin the broadcast in :meth:`ThemeManager._apply_palette`.
"""

from __future__ import annotations

import datetime

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from PySide6.QtCore import QAbstractListModel, QEvent  # noqa: E402
from PySide6.QtGui import QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

from iPhoto.gui.ui.models.roles import Roles  # noqa: E402
from iPhoto.gui.ui.theme_manager import DARK_THEME, LIGHT_THEME, ThemeManager  # noqa: E402
from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView  # noqa: E402


@pytest.fixture()
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


class _Mixer:
    _mix = staticmethod(ThemeManager._mix)


def _apply(colours) -> None:
    ThemeManager._apply_palette(_Mixer(), colours)  # type: ignore[arg-type]
    QApplication.processEvents()


class _Spans(QAbstractListModel):
    """Only the timeline contract; the grid never asks for pixels here."""

    def rowCount(self, parent=None) -> int:  # type: ignore[override]
        return 300

    def data(self, index, role: int = 0):
        if int(role) == int(Roles.DT):
            return datetime.datetime(2024, 5, 1)
        return None

    def year_start_rows(self):
        return [(2025, 0), (2024, 120)]

    def year_spans(self):
        return [(2025, 0, 200), (2024, 120, 20)]


class _Host(QWidget):
    def __init__(self, child: QWidget) -> None:
        super().__init__()
        self.resize(900, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(child)
        self.show()


class _Counter(QWidget):
    """A stylesheet-bearing child that counts the palette events it receives."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setStyleSheet("background-color: #123456;")
        self.palette_changes = 0

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() == QEvent.Type.PaletteChange:
            self.palette_changes += 1
        super().changeEvent(event)


def test_parented_styled_widget_is_woken_up(qapp: QApplication) -> None:
    child = _Counter(None)
    host = _Host(child)
    try:
        child.palette_changes = 0
        _apply(DARK_THEME)
        assert child.palette_changes > 0, "a styled child below a window got no PaletteChange"
        assert child.palette().color(child.backgroundRole()).isValid()
    finally:
        host.close()
        host.deleteLater()
        QApplication.processEvents()


def test_gallery_strip_follows_the_theme_when_parented(qapp: QApplication) -> None:
    view = GalleryGridView()
    view.setModel(_Spans())
    host = _Host(view)
    try:
        _apply(LIGHT_THEME)
        light_base = qapp.palette().color(QPalette.ColorRole.Base).name()
        light_rule = view.styleSheet()
        assert f"background-color: {light_base}" in light_rule

        _apply(DARK_THEME)
        dark_base = qapp.palette().color(QPalette.ColorRole.Base).name()
        assert light_base != dark_base
        assert f"background-color: {dark_base}" in view.styleSheet()
        viewport_base = view.viewport().palette().color(QPalette.ColorRole.Base).name()
        assert viewport_base == dark_base

        # …and back again, which is the direction the screenshot showed broken.
        _apply(LIGHT_THEME)
        assert f"background-color: {light_base}" in view.styleSheet()
        assert view.viewport().palette().color(QPalette.ColorRole.Base).name() == light_base
    finally:
        host.close()
        host.deleteLater()
        QApplication.processEvents()


def test_switching_theme_repeatedly_does_not_recurse(qapp: QApplication) -> None:
    view = GalleryGridView()
    view.setModel(_Spans())
    host = _Host(view)
    try:
        for colours in (DARK_THEME, LIGHT_THEME, DARK_THEME, LIGHT_THEME):
            _apply(colours)
        base = qapp.palette().color(QPalette.ColorRole.Base).name()
        assert f"background-color: {base}" in view.styleSheet()
    finally:
        host.close()
        host.deleteLater()
        QApplication.processEvents()
