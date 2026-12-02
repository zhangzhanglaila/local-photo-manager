"""The landing page must not stay cream in dark mode.

It is the first surface drawn at startup, and it was a fixed ``#fbfaf8`` sheet with
a brown wordmark: a dark window opened on a bright page. The page now derives both
its background and its wordmark from the palette and rebuilds on a theme change.
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from PySide6.QtWidgets import QApplication  # noqa: E402

from iPhoto.gui.ui.theme_manager import DARK_THEME, LIGHT_THEME, ThemeManager  # noqa: E402
from iPhoto.gui.ui.widgets.home_page import PAPER, HomePage  # noqa: E402


@pytest.fixture()
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


class _Mixer:
    _mix = staticmethod(ThemeManager._mix)


def _apply(colours) -> None:
    ThemeManager._apply_palette(_Mixer(), colours)  # type: ignore[arg-type]
    QApplication.processEvents()


def _background(page: HomePage) -> str:
    sheet = page.styleSheet()
    assert "QWidget#homePage" in sheet
    return sheet.split("background:")[1].split(";")[0].strip()


def test_home_page_follows_the_theme(qapp: QApplication) -> None:
    page = HomePage()
    page.resize(600, 400)
    page.show()
    try:
        _apply(LIGHT_THEME)
        assert _background(page) == PAPER

        _apply(DARK_THEME)
        dark_background = _background(page)
        assert dark_background != PAPER
        # A lifted window colour, not a bright sheet: dark enough to belong to a
        # dark window, light enough to read as a page of its own.
        assert dark_background.lower().startswith("#2")
        assert page.grab().toImage().pixelColor(4, 4).name() == dark_background

        _apply(LIGHT_THEME)
        assert _background(page) == PAPER
    finally:
        page.close()
        page.deleteLater()
        QApplication.processEvents()
