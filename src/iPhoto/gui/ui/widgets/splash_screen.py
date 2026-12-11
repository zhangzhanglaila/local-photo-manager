"""Branded splash shown while the application imports and opens its library.

Mirrors the WeFlow startup card the native splash draws (hairline progress line,
gold dot, percentage, letter-fill wordmark), so the fallback looks like the same
product. Used when the Win32 splash could not be created.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget

_PALETTE_LIGHT = {
    "top": "#FAFBFD",
    "bottom": "#F4F2EC",
    "border": "#E3E0D6",
    "desc": "#8E8A84",
    "brand": "#D6D3D1",
    "track": "#E7E5E4",
    "gold": "#A88C64",
    "gold_light": "#C3AA87",
    "gold_dark": "#7C6340",
}

_PALETTE_DARK = {
    "top": "#101113",
    "bottom": "#0A0B0D",
    "border": "#2E2922",
    "desc": "#A19A8F",
    "brand": "#423D38",
    "track": "#2D2924",
    "gold": "#CCA87A",
    "gold_light": "#E5D2B8",
    "gold_dark": "#997750",
}

_STATUS_TEXT = (
    ("加载界面", "PREPARING WINDOW"),
    ("初始化", "INITIALIZING SYSTEM"),
    ("连接扫描", "CONNECTING SERVICES"),
    ("检查配置", "LOADING CONFIGURATION"),
    ("首次配置", "PREPARING ENVIRONMENT"),
    ("打开照片库", "OPENING LIBRARY"),
    ("读取相册", "READING ALBUMS"),
    ("加载照片", "LOADING PHOTOS"),
    ("启动完成", "READY"),
)


def _status_english(status: str) -> str:
    for needle, label in _STATUS_TEXT:
        if needle in status:
            return label
    return "PROCESSING"


def _palette() -> dict:
    dark = QApplication.instance() is not None and (
        QApplication.instance().styleHints().colorScheme() == Qt.ColorScheme.Dark
    )
    return _PALETTE_DARK if dark else _PALETTE_LIGHT


class SplashScreen(QWidget):
    """Frameless startup card; see the native splash for the full design.

    Deliberately *not* ``WindowStaysOnTopHint``: a topmost card outranks every
    other application for as long as it is up, so clicking a window the card
    covers could not bring that window forward.
    """

    WIDTH = 720
    HEIGHT = 420

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self.WIDTH, self.HEIGHT)

        self._colors = _palette()
        self._progress = 0.0
        self._status = "正在启动…"

        self._font_header = QFont("Segoe UI", 8)
        self._font_header.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.4)
        self._font_status = QFont("Segoe UI", 8)
        self._font_status.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.8)
        self._font_brand = QFont("Segoe UI", 60)
        self._font_brand.setWeight(QFont.Weight.Light)
        self._font_meta = QFont("Segoe UI", 9)
        self._font_percent = QFont("Segoe UI", 13)
        self._font_percent.setWeight(QFont.Weight.Light)
        self._font_symbol = QFont("Segoe UI", 8)

        self._center()

    def _center(self) -> None:
        screen = self.screen()
        if screen is None:
            return
        geometry = self.frameGeometry()
        geometry.moveCenter(screen.availableGeometry().center())
        self.move(geometry.topLeft())

    # ------------------------------------------------------------------ API
    def set_progress(self, percent: int, text: str | None = None) -> None:
        try:
            value = max(0, min(100, int(percent)))
        except (TypeError, ValueError):
            return
        self._progress = float(value)
        if text:
            self._status = text
        self.update()
        QApplication.processEvents()

    def set_status(self, text: str) -> None:
        if text:
            self._status = text
            self.update()
            QApplication.processEvents()

    # -------------------------------------------------------------- painting
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        colours = self._colors
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)

        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        gradient.setColorAt(0.0, QColor(colours["top"]))
        gradient.setColorAt(1.0, QColor(colours["bottom"]))
        painter.setBrush(gradient)
        painter.setPen(QColor(colours["border"]))
        painter.drawRoundedRect(rect, 18, 18)

        # Soft ambient glow behind the wordmark, like the native card (which
        # renders it once into a back buffer).
        glow = QRadialGradient(
            QPointF(self.width() / 2.0, self.height() * 0.40),
            self.width() * 0.46,
        )
        tint = QColor(colours["gold_light"])
        tint.setAlphaF(0.14)
        glow.setColorAt(0.0, tint)
        clear = QColor(colours["top"])
        clear.setAlphaF(0.0)
        glow.setColorAt(1.0, clear)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(
            QPointF(self.width() / 2.0, self.height() * 0.40),
            self.width() * 0.46,
            self.width() * 0.46 * 0.62,
        )

        pad = 54
        width = self.width()

        # header
        painter.setFont(self._font_header)
        painter.setPen(QColor(colours["desc"]))
        painter.drawText(pad, 64, "IPHOTO")
        painter.drawText(
            QRectF(width - pad - 220, 54, 220, 18),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            "LOCAL LIBRARY",
        )

        # wordmark, filled left→right with the gold colour. Drawn with
        # ``drawText`` twice (clipped) rather than through a QPainterPath: the
        # path route renders missing-font glyphs as solid boxes.
        brand = "iPhoto"
        brand_metrics = QFontMetrics(self._font_brand)
        brand_width = brand_metrics.horizontalAdvance(brand)
        brand_x = (width - brand_width) / 2.0
        brand_baseline = self.height() * 0.46
        brand_rect = QRectF(
            brand_x,
            brand_baseline - brand_metrics.ascent(),
            brand_width,
            brand_metrics.height(),
        )
        painter.setFont(self._font_brand)
        painter.setPen(QColor(colours["brand"]))
        painter.drawText(brand_rect, int(Qt.AlignmentFlag.AlignCenter), brand)

        filled = brand_width * self._progress / 100.0
        if filled > 0:
            painter.save()
            painter.setClipRect(
                QRectF(brand_rect.left(), brand_rect.top(), filled, brand_rect.height())
            )
            painter.setPen(QColor(colours["gold"]))
            painter.drawText(brand_rect, int(Qt.AlignmentFlag.AlignCenter), brand)
            painter.restore()

        # centred status line
        painter.setFont(self._font_status)
        painter.setPen(QColor(colours["desc"]))
        painter.drawText(
            QRectF(pad, 240, width - 2 * pad, 20),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            _status_english(self._status),
        )

        # hairline track with the travelling dot
        track_y = self.height() - 84
        track = QRectF(pad, track_y, width - 2 * pad, 3)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colours["track"]))
        painter.drawRect(track)
        filled_width = track.width() * self._progress / 100.0
        if filled_width > 0:
            painter.setBrush(QColor(colours["gold"]))
            painter.drawRect(QRectF(track.left(), track.top(), filled_width, 3))
            painter.drawEllipse(QPointF(track.left() + filled_width, track.center().y()), 3.5, 3.5)

        # metadata row: localised status on the left, percentage on the right
        painter.setFont(self._font_meta)
        painter.setPen(QColor(colours["desc"]))
        painter.drawText(
            QRectF(pad, track_y + 12, width - 2 * pad - 90, 20),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._status.rstrip("…"),
        )
        percent_text = str(int(round(self._progress)))
        painter.setFont(self._font_symbol)
        symbol_width = painter.fontMetrics().horizontalAdvance("%")
        painter.setFont(self._font_percent)
        number_width = painter.fontMetrics().horizontalAdvance(percent_text)
        right = width - pad
        painter.setPen(QColor(colours["gold"]))
        painter.drawText(
            QRectF(right - symbol_width - number_width, track_y + 6, number_width, 22),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            percent_text,
        )
        painter.setFont(self._font_symbol)
        painter.setPen(QColor(colours["desc"]))
        painter.drawText(
            QRectF(right - symbol_width, track_y + 13, symbol_width, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            "%",
        )
        painter.end()
