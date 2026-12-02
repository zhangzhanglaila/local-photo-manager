"""Right-edge timeline rail for the photo gallery.

The rail mirrors the timeline scrubber used by photo managers: a hairline track
with one tick and label per span, a draggable position dot that tracks the
visible date, and vertical space allocated in proportion to how many photos each
span holds.

The span unit is chosen by the caller — years for a whole library, months or
days when the view is narrower — so the rail is never hidden merely because an
album fits inside one year. It owns no data of its own: the caller hands it
``(key, first_row, count, label)`` tuples that come from one cached aggregate
query, so painting and hit-testing stay O(number of spans).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPaintEvent, QPalette, QPen
from PySide6.QtWidgets import QWidget

# Rail geometry. ``LABEL_RESERVE`` is the room labels need; the track sits at the
# right edge of that area so labels never straddle the photos.
RAIL_WIDTH = 52
TRACK_RIGHT_INSET = 7
LABEL_RIGHT_INSET = 16
TICK_LENGTH = 6
TOP_INSET = 26
BOTTOM_INSET = 12
DOT_RADIUS = 7.0
KNOB_CENTER_Y = 12.0
MIN_LABEL_GAP = 17.0

# Colours: deliberately quiet so the rail reads as chrome, not content. They are
# derived per paint from the palette: the fixed greys below are the *light* theme's
# values, and on a dark window they vanished (dark grey text and ticks on a dark
# rail).
TRACK_COLOR = QColor(60, 60, 67, 55)
TICK_COLOR = QColor(60, 60, 67, 70)
LABEL_COLOR = QColor(60, 60, 67, 150)
LABEL_ACTIVE_COLOR = QColor("#007AFF")


def rail_colors(palette: QPalette | None = None) -> tuple[QColor, QColor, QColor, QColor, QColor]:
    """Return ``(track, tick, label, label_hover, active)`` for the current theme."""

    if palette is None:
        app = QGuiApplication.instance()
        palette = app.palette() if app is not None else None
    dark = palette is not None and palette.color(QPalette.ColorRole.Window).lightness() < 128
    base = QColor(235, 235, 245) if dark else QColor(60, 60, 67)
    active = (
        QColor(palette.color(QPalette.ColorRole.Highlight)) if palette is not None else QColor(LABEL_ACTIVE_COLOR)
    )

    def faded(alpha: int) -> QColor:
        colour = QColor(base)
        colour.setAlpha(alpha)
        return colour

    return faded(55), faded(70), faded(170), faded(240), active


class TimelineScrubber(QWidget):
    """Vertical year rail that jumps the grid to a year."""

    #: ``(row, y)`` while the pointer moves over the rail without pressing.
    hoverRowChanged = Signal(int, int)
    #: ``(row, y)`` while the rail is being dragged (continuous scrubbing).
    scrubMoved = Signal(int, int)
    scrubFinished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._spans: list[tuple[int, int, int]] = []
        #: Label per span. Spans are keyed by a sortable integer, so the same
        #: rail can label years, months or days without knowing their meaning.
        self._labels: list[str] = []
        #: ``"year"``, ``"month"`` or ``"day"``; drives how a date maps to a key.
        self._granularity = "year"
        self._active_key: int | None = None
        self._hover_key: int | None = None
        self._scrubbing = False
        self._current_y: float | None = None
        self.setFixedWidth(RAIL_WIDTH)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hide()

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    def set_spans(self, spans: list[tuple[int, int, int]]) -> None:
        """Set ``(year, first_row, count)`` triples ordered newest first."""

        self.set_labelled_spans(
            [(year, row, count, str(year)) for year, row, count in spans],
            granularity="year",
        )

    def set_labelled_spans(
        self,
        spans: list[tuple[int, int, int, str]],
        *,
        granularity: str = "year",
    ) -> None:
        """Set ``(key, first_row, count, label)`` spans ordered newest first.

        The key is any sortable integer; labels are supplied by the caller so the
        rail can serve a year, a month or a day ladder without knowing the
        calendar.
        """

        merged: dict[int, tuple[int, int, str]] = {}
        for raw_key, row, count, label in spans:
            key = int(raw_key)
            previous = merged.get(key)
            first_row = int(row) if previous is None else min(previous[0], int(row))
            merged[key] = (
                first_row,
                max(0, int(count)) + (previous[1] if previous else 0),
                label if previous is None else previous[2],
            )
        # Newest first and exactly one entry per key, so the rail can never print
        # the same label twice.
        ordered = sorted(merged, reverse=True)
        self._spans = [(key, merged[key][0], merged[key][1]) for key in ordered]
        self._labels = [merged[key][2] for key in ordered]
        self._granularity = granularity
        if self._active_key is not None and self._active_key not in merged:
            self._active_key = None
        self._relayout()
        # A single label is not worth a rail; the grid already shows dates.
        self.setVisible(len(self._spans) >= 2)
        self.update()

    def set_years(self, years: list[tuple[int, int]]) -> None:
        """Compatibility helper for callers that only know year starts."""

        self.set_spans([(year, row, 1) for year, row in years])

    def spans(self) -> list[tuple[int, int, int]]:
        return list(self._spans)

    def years(self) -> list[tuple[int, int]]:
        return [(key, row) for key, row, _count in self._spans]

    def granularity(self) -> str:
        """Return the label unit the rail was last built with."""

        return self._granularity

    def labels(self) -> list[str]:
        return list(self._labels)

    def set_active_year(self, year: int | None) -> None:
        self.set_active_key(year)

    def set_active_key(self, key: int | None) -> None:
        if self._active_key == key:
            return
        self._active_key = key
        self.update()

    def active_key(self) -> int | None:
        return self._active_key

    def set_active_for_date(
        self,
        year: int | None,
        month: int | None = None,
        day: int | None = None,
    ) -> None:
        """Highlight the span containing a date, at the rail's current unit."""

        if year is None:
            self.set_active_key(None)
            return
        if self._granularity == "day" and month and day:
            self.set_active_key(int(year) * 10000 + int(month) * 100 + int(day))
            return
        if self._granularity == "month" and month:
            self.set_active_key(int(year) * 100 + int(month))
            return
        self.set_active_key(int(year))

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _relayout(self) -> None:
        """Place each year proportionally to its photo count.

        Pure proportional placement would stack sparse years on top of each other
        (a three-photo year next to a three-thousand-photo year), so a minimum gap
        is enforced afterwards while keeping chronological order.
        """

        self._layout_y = []
        if not self._spans:
            return

        total = sum(count for _year, _row, count in self._spans) or 1
        top = float(TOP_INSET)
        usable = max(1.0, float(self.height()) - TOP_INSET - BOTTOM_INSET)

        positions: list[float] = []
        consumed = 0
        for _year, _row, count in self._spans:
            center = (consumed + count / 2.0) / total
            positions.append(top + center * usable)
            consumed += count

        # Push down to satisfy the minimum gap, then pull back inside the track.
        for index in range(1, len(positions)):
            positions[index] = max(positions[index], positions[index - 1] + MIN_LABEL_GAP)
        overflow = positions[-1] - (top + usable)
        if overflow > 0:
            positions = [value - overflow for value in positions]
        for index in range(len(positions) - 2, -1, -1):
            positions[index] = min(positions[index], positions[index + 1] - MIN_LABEL_GAP)
        positions[0] = max(top, positions[0])

        self._layout_y = positions

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def year_at(self, y: int) -> tuple[int, int] | None:
        """Return the ``(key, first_row)`` nearest to a widget-local *y*.

        The key is a year in year mode and an encoded month/day otherwise; it is
        only used for identity (hover highlight), never displayed directly.
        """

        if not self._layout_y:
            return None
        index = min(
            range(len(self._layout_y)),
            key=lambda i: abs(self._layout_y[i] - float(y)),
        )
        key, row, _count = self._spans[index]
        return key, row

    def _track_bounds(self) -> tuple[float, float]:
        track_top = float(KNOB_CENTER_Y) + 4.0
        track_bottom = float(self.height() - BOTTOM_INSET) + 4.0
        return track_top, max(track_top, track_bottom)

    def _anchors(self) -> list[tuple[int, float]]:
        """Return ``(row, y)`` anchor pairs spanning the whole track.

        Year labels sit at the centre of each year's band, so anchoring purely on
        them left a dead zone at both ends: dragging to the very top parked the dot
        on the first label instead of the track edge. The first and last anchors are
        therefore the track ends, which also makes :meth:`row_at` and
        :meth:`y_for_row` exact inverses.
        """

        if not self._layout_y or not self._spans:
            return []

        track_top, track_bottom = self._track_bounds()
        total = self.total_rows()
        anchors: list[tuple[int, float]] = [(0, track_top)]
        for index in range(1, len(self._spans)):
            anchors.append((self._spans[index][1], self._layout_y[index]))
        anchors.append((max(0, total - 1), track_bottom))
        return anchors

    def row_at(self, y: int) -> int | None:
        """Map a track position to a row index.

        Used for both dragging (continuous scrubbing) and hovering (date preview).
        """

        anchors = self._anchors()
        if not anchors:
            return None

        if y <= anchors[0][1]:
            return anchors[0][0]
        if y >= anchors[-1][1]:
            return anchors[-1][0]

        for index in range(len(anchors) - 1):
            start_row, start_y = anchors[index]
            end_row, end_y = anchors[index + 1]
            if start_y <= y <= end_y:
                span = end_y - start_y
                ratio = 0.0 if span <= 0 else (y - start_y) / span
                return int(round(start_row + (end_row - start_row) * ratio))
        return anchors[-1][0]

    def total_rows(self) -> int:
        if not self._spans:
            return 0
        _year, last_row, last_count = self._spans[-1]
        return max(0, last_row + max(0, last_count))

    def y_for_row(self, row: int) -> float | None:
        """Inverse of :meth:`row_at`, used to park the position dot."""

        anchors = self._anchors()
        if not anchors:
            return None

        if row <= anchors[0][0]:
            return anchors[0][1]
        if row >= anchors[-1][0]:
            return anchors[-1][1]

        for index in range(len(anchors) - 1):
            start_row, start_y = anchors[index]
            end_row, end_y = anchors[index + 1]
            if start_row <= row <= end_row:
                span = end_row - start_row
                ratio = 0.0 if span <= 0 else (row - start_row) / span
                return start_y + (end_y - start_y) * ratio
        return anchors[-1][1]

    def set_current_row(self, row: int | None) -> None:
        """Park the position dot at the row currently shown at the top."""

        y = None if row is None else self.y_for_row(row)
        if y == self._current_y:
            return
        self._current_y = y
        self.update()

    def is_scrubbing(self) -> bool:
        """True while the rail is being dragged."""

        return self._scrubbing

    def dot_y(self) -> float | None:
        """Return the clamped y of the position dot (widget-local), if known."""

        y = self._dot_y()
        if y is None:
            return None
        track_top = float(KNOB_CENTER_Y) + 4.0
        bottom = float(self.height() - BOTTOM_INSET) + 4.0
        return max(track_top, min(bottom, y))

    def _dot_y(self) -> float | None:
        """Return where the position dot goes.

        The dot marks the photo currently at the top of the grid — never the
        pointer. Dragging looks like the dot follows the cursor only because the
        grid itself is moving.
        """

        return self._current_y

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def paintEvent(self, event: QPaintEvent) -> None:
        if not self._spans or not self._layout_y:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        track_colour, tick_colour, label_colour, label_hover_colour, active_colour = rail_colors()

        track_x = float(self.width() - TRACK_RIGHT_INSET)
        track_top = float(KNOB_CENTER_Y) + 4.0
        bottom = float(self.height() - BOTTOM_INSET) + 4.0

        # Hairline track.
        painter.setPen(QPen(track_colour, 1.0))
        painter.drawLine(
            QRectF(track_x, track_top, 0, 0).topLeft(),
            QRectF(track_x, bottom, 0, 0).topLeft(),
        )

        # No grip: the position dot itself is the draggable handle.
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setWeight(QFont.Weight.Medium)
        painter.setFont(font)

        # Day ladders can outrun a short rail. Ticks stay for every span, but a
        # label is skipped when the previous one would overlap it; the active and
        # hovered labels are always drawn so the current position stays legible.
        last_label_y: float | None = None
        for index, (key, _row, _count) in enumerate(self._spans):
            y = self._layout_y[index]
            active = key == self._active_key
            hovered = key == self._hover_key

            painter.setPen(QPen(active_colour if active else tick_colour, 1.0))
            painter.drawLine(
                QRectF(track_x - TICK_LENGTH, y, 0, 0).topLeft(),
                QRectF(track_x, y, 0, 0).topLeft(),
            )

            if (
                last_label_y is not None
                and not active
                and not hovered
                and y - last_label_y < MIN_LABEL_GAP
            ):
                continue

            color = active_colour if active else label_colour
            if hovered and not active:
                color = label_hover_colour
            painter.setPen(color)
            label_rect = QRectF(0.0, y - 8.0, float(self.width() - LABEL_RIGHT_INSET), 16.0)
            label = self._labels[index] if index < len(self._labels) else str(key)
            painter.drawText(
                label_rect,
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
            last_label_y = y

        # Position dot: the draggable handle that also marks where the photos
        # currently are. A soft ring keeps it readable over photos.
        dot_y = self._dot_y()
        if dot_y is not None:
            dot_y = max(track_top, min(bottom, dot_y))
            radius = DOT_RADIUS
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 26))
            painter.drawEllipse(
                QRectF(track_x - radius - 1.5, dot_y - radius, (radius + 1.5) * 2, (radius + 1.5) * 2)
            )
            painter.setPen(QPen(QColor(0, 0, 0, 40), 1.2))
            painter.setBrush(QColor(255, 255, 255))
            painter.drawEllipse(
                QRectF(track_x - radius, dot_y - radius, radius * 2, radius * 2)
            )

        painter.end()

    # ------------------------------------------------------------------
    # Interaction
    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            y = int(event.position().y())
            self._scrubbing = True
            row = self.row_at(y)
            if row is not None:
                self.scrubMoved.emit(row, y)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        y = int(event.position().y())
        hit = self.year_at(y)
        hover = hit[0] if hit is not None else None
        if hover != self._hover_key:
            self._hover_key = hover
            self.update()

        row = self.row_at(y)
        if row is not None:
            if self._scrubbing:
                self.scrubMoved.emit(row, y)
            else:
                self.hoverRowChanged.emit(row, y)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._scrubbing:
            self._scrubbing = False
            self.scrubFinished.emit()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_key is not None:
            self._hover_key = None
            self.update()
        if not self._scrubbing:
            self.hoverRowChanged.emit(-1, -1)
        super().leaveEvent(event)


__all__ = ["TimelineScrubber"]
