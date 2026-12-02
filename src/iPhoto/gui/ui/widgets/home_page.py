"""Minimal home page: a large wordmark and one line of copy on an empty canvas."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

#: Light theme keeps the warm paper tint; the dark theme uses a slightly lifted
#: window colour so the card does not read as a hole in the dark window.
PAPER = "#fbfaf8"
ACCENT_LIGHT = "#7b5e3b"
ACCENT_DARK = "#d7b98c"
MUTED_LIGHT = "#9a948a"
MUTED_DARK = "#9c9a96"


class HomePage(QWidget):
    """Landing view shown before any library section is opened."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("homePage")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 48, 48, 48)
        layout.setSpacing(10)
        layout.addStretch(1)

        self._wordmark = QLabel("iphoto", self)
        self._wordmark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._wordmark)

        self._tagline = QLabel("每一张照片，都是一段值得回看的时光", self)
        self._tagline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._tagline)

        layout.addStretch(1)
        self._style_key: int | None = None
        self._apply_theme()

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    @staticmethod
    def _palette() -> QPalette:
        app = QGuiApplication.instance()
        return app.palette() if app is not None else QPalette()

    def _apply_theme(self) -> None:
        """Paint the landing page in the current theme.

        The page used to be a fixed cream sheet with a brown wordmark, which stayed
        cream in dark mode: the landing view is the first thing drawn at startup, so
        a dark window opened on a bright page. It reads the palette instead and
        rebuilds on every theme change.
        """

        palette = self._palette()
        # ``setStyleSheet`` below re-delivers PaletteChange; without this key the
        # handler recursed until the interpreter gave up.
        key = palette.cacheKey()
        if key == self._style_key:
            return
        self._style_key = key

        dark = palette.color(QPalette.ColorRole.Window).lightness() < 128
        background = (
            self._lift(palette.color(QPalette.ColorRole.Window)) if dark else PAPER
        )
        accent = ACCENT_DARK if dark else ACCENT_LIGHT
        muted = MUTED_DARK if dark else MUTED_LIGHT

        self.setStyleSheet(f"QWidget#homePage {{ background: {background}; }}")
        self._wordmark.setStyleSheet(
            f"font-size: 64px; font-weight: 300; letter-spacing: 6px; color: {accent};"
        )
        self._tagline.setStyleSheet(
            f"font-size: 15px; color: {muted}; letter-spacing: 2px;"
        )

    @staticmethod
    def _lift(colour) -> str:
        """Raise the dark window colour a touch so the page separates from the chrome."""

        base = QColor(colour)
        ratio = 0.04
        return QColor(
            round(base.red() * (1 - ratio) + 255 * ratio),
            round(base.green() * (1 - ratio) + 255 * ratio),
            round(base.blue() * (1 - ratio) + 255 * ratio),
        ).name()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() == QEvent.Type.PaletteChange:
            self._apply_theme()
        super().changeEvent(event)


__all__ = ["HomePage"]
