"""The dark palette must fill every role a widget can ask for.

Qt keeps the *light* defaults for palette roles nobody sets, so a dark window used
to show near-white search chips and invisible placeholder text: the popup asked for
``palette(midlight)`` and ``palette(placeholder-text)``, and only a handful of roles
had been overridden.
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from iPhoto.gui.ui.palette import css_colors
from iPhoto.gui.ui.theme_manager import DARK_THEME, LIGHT_THEME, ThemeManager


@pytest.fixture()
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


class _Mixer:
    _mix = staticmethod(ThemeManager._mix)


def _apply(colours) -> QPalette:
    ThemeManager._apply_palette(_Mixer(), colours)  # type: ignore[arg-type]
    return QApplication.instance().palette()


def _luminance(colour: QColor) -> float:
    return 0.2126 * colour.redF() + 0.7152 * colour.greenF() + 0.0722 * colour.blueF()


@pytest.mark.parametrize("colours", [DARK_THEME, LIGHT_THEME], ids=["dark", "light"])
def test_every_palette_role_belongs_to_the_theme(qapp: QApplication, colours) -> None:
    palette = _apply(colours)
    dark = colours.is_dark

    for role in (
        QPalette.ColorRole.Mid,
        QPalette.ColorRole.Midlight,
        QPalette.ColorRole.Dark,
        QPalette.ColorRole.Light,
        QPalette.ColorRole.Shadow,
        QPalette.ColorRole.Base,
        QPalette.ColorRole.PlaceholderText,
    ):
        colour = palette.color(role)
        assert colour.isValid(), role

    # Raised surfaces (chips, hovers) must stay near the window colour: the old
    # palette left Midlight at the light system default, which is what made the
    # history chips glow on the dark card.
    window = palette.color(QPalette.ColorRole.Window)
    assert _luminance(palette.color(QPalette.ColorRole.Midlight)) - _luminance(window) < 0.15 * (1 if dark else -1) + 0.15
    assert abs(_luminance(palette.color(QPalette.ColorRole.Midlight)) - _luminance(window)) < 0.2

    # Placeholder text has to be readable on the card; invisible grey-on-grey was
    # the "最近搜索 / 清除 / 智能推荐" problem.
    placeholder = palette.color(QPalette.ColorRole.PlaceholderText)
    assert abs(_luminance(placeholder) - _luminance(window)) > 0.25

    if dark:
        assert _luminance(window) < 0.2
        assert _luminance(placeholder) > 0.5


def test_css_colors_returns_hex_for_every_role(qapp: QApplication) -> None:
    _apply(DARK_THEME)
    colours = css_colors(QApplication.instance().palette())
    assert set(colours) >= {
        "surface",
        "base",
        "raised",
        "mid",
        "midlight",
        "text",
        "muted",
        "accent",
        "on_accent",
        "hover",
    }
    for value in colours.values():
        assert value.startswith("#") and len(value) == 7
