"""Timeline rail: year bookmarks and the floating date badge.

The rail must derive everything from the model's cached year/row mapping. If it
queried the database per label it would undo the gallery's windowed loading, so
these tests pin the data contract rather than pixel output.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from PySide6.QtCore import QAbstractListModel, QEvent, QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from iPhoto.domain.models.query import RELEVANCE_ORDER, AssetQuery
from iPhoto.gui.ui.models.roles import Roles
from iPhoto.gui.ui.widgets.timeline_scrubber import TimelineScrubber
from iPhoto.gui.viewmodels.gallery_collection_store import GalleryCollectionStore


@pytest.fixture()
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


class _FakeQuerySurface:
    library_root = None

    def count_query_assets(self, query) -> int:
        return 10

    def read_query_asset_rows(self, root, query):
        return []

    def count_query_buckets(self, query):
        return [(2025, 7, 4), (2025, 6, 2), (2024, 12, 3), (2019, 5, 1)]


def _store() -> GalleryCollectionStore:
    from iPhoto.domain.models.query import AssetQuery

    store = GalleryCollectionStore(_FakeQuerySurface())
    store._current_query = AssetQuery()
    store._total_count = 10
    return store


def test_year_start_rows_follow_cumulative_month_counts() -> None:
    store = _store()

    assert store.timeline_buckets() == [
        (2025, 7, 4),
        (2025, 6, 2),
        (2024, 12, 3),
        (2019, 5, 1),
    ]
    # 2025 covers 6 rows, so 2024 starts at 6 and 2019 at 9.
    assert store.year_start_rows() == [(2025, 0), (2024, 6), (2019, 9)]


def test_year_start_rows_are_clamped_to_the_row_count() -> None:
    store = _store()
    store._total_count = 1

    rows = [row for _year, row in store.year_start_rows()]

    assert rows == sorted(rows)
    assert all(0 <= row <= 0 for row in rows)


def test_buckets_are_cached_per_query() -> None:
    calls: list[int] = []

    class _Counting(_FakeQuerySurface):
        def count_query_buckets(self, query):
            calls.append(1)
            return super().count_query_buckets(query)

    from iPhoto.domain.models.query import AssetQuery

    store = GalleryCollectionStore(_Counting())
    store._current_query = AssetQuery()
    store._total_count = 10

    store.timeline_buckets()
    store.timeline_buckets()

    assert len(calls) == 1, "the rail must not re-query on every repaint"


def test_scrubber_hides_for_a_single_year(qapp: QApplication) -> None:
    scrubber = TimelineScrubber()
    scrubber.resize(58, 400)

    scrubber.set_years([(2025, 0)])
    assert scrubber.isVisible() is False

    scrubber.set_years([(2025, 0), (2024, 120)])
    qapp.processEvents()
    assert scrubber.isVisible() is True


def test_scrubber_press_emits_a_scrub_position(qapp: QApplication) -> None:
    scrubber = TimelineScrubber()
    scrubber.resize(58, 400)
    scrubber.set_years([(2025, 0), (2024, 120), (2019, 900)])
    scrubber.show()
    qapp.processEvents()

    emitted: list[tuple[int, int]] = []
    scrubber.scrubMoved.connect(lambda row, y: emitted.append((row, y)))

    press = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPoint(10, 200),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    scrubber.mousePressEvent(press)

    assert len(emitted) == 1
    row, y = emitted[0]
    assert y == 200
    assert 0 <= row < scrubber.total_rows()


def test_scrubber_paints_without_a_model(qapp: QApplication) -> None:
    scrubber = TimelineScrubber()
    scrubber.resize(58, 400)
    scrubber.set_years([(2025, 0), (2024, 120)])
    scrubber.show()
    qapp.processEvents()

    pixmap = scrubber.grab()
    assert not pixmap.isNull()

class _GridModel(QAbstractListModel):
    """Minimal model exposing the timeline contract the grid consumes."""

    def __init__(self, order_by: str | None = None) -> None:
        super().__init__()
        self.store = (
            SimpleNamespace(current_query=lambda: AssetQuery(order_by=order_by))
            if order_by is not None
            else None
        )

    def rowCount(self, parent=None) -> int:  # type: ignore[override]
        return 500

    def data(self, index, role: int = 0):
        if int(role) == int(Roles.DT):
            return datetime(2024, 5, 1)
        return None

    def year_start_rows(self):
        return [(2025, 0), (2024, 120), (2019, 400)]

    def year_spans(self):
        return [(2025, 0, 300), (2024, 120, 280), (2019, 400, 20)]


def test_grid_view_shows_the_year_rail(qapp: QApplication) -> None:
    from PySide6.QtCore import QAbstractListModel

    from iPhoto.gui.ui.models.roles import Roles
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(900, 600)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    assert scrubber.years() == [(2025, 0), (2024, 120), (2019, 400)]
    assert scrubber.isVisible() is True
    # The rail lives outside the viewport in its own reserved channel.\r\n    assert scrubber.geometry().left() >= view.viewport().width()
    view.close()

def test_relevance_search_results_hide_the_timeline(qapp: QApplication) -> None:
    """Search results are ranked by match, so a date rail would point nowhere."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(900, 600)
    view.setModel(_GridModel(RELEVANCE_ORDER))
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    assert scrubber.isVisible() is False
    assert view._timeline_reserved_width == 0

    # Scrolling must not bring the date pill back while the results are ranked.
    view._on_visible_rows_for_timeline(0, 8)
    assert view._date_badge.isVisible() is False

    # Returning to a date-ordered view restores the rail.
    view.model().store = SimpleNamespace(current_query=lambda: AssetQuery())
    view._refresh_timeline()
    qapp.processEvents()
    assert scrubber.isVisible() is True
    view.close()


def test_scroll_path_does_not_clone_the_search_query(qapp: QApplication) -> None:
    """Search-result scrolling must not deep-copy thousands of ids per step."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    calls: list[int] = []

    class _Store:
        def current_query(self):
            calls.append(1)
            return AssetQuery(order_by=RELEVANCE_ORDER)

    model = _GridModel()
    model.store = _Store()
    view = GalleryGridView()
    view.resize(900, 600)
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    calls.clear()

    view._on_visible_rows_for_timeline(0, 8)
    view._on_visible_rows_for_timeline(100, 108)

    assert calls == [], "the scroll path asked the store for a query clone"
    view.close()


def test_rail_sizes_years_by_photo_count(qapp: QApplication) -> None:
    """A year holding thousands of photos must occupy more of the track."""

    scrubber = TimelineScrubber()
    scrubber.resize(52, 600)
    scrubber.set_spans(
        [
            (2025, 0, 5000),
            (2024, 5000, 400),
            (2023, 5400, 3),
        ]
    )
    scrubber.show()
    qapp.processEvents()

    ys = scrubber._layout_y
    big_span = ys[1] - ys[0]
    small_span = ys[2] - ys[1]

    assert big_span > 200, "the dominant year should own most of the rail"
    assert big_span > small_span * 5


def test_dense_years_keep_a_readable_gap(qapp: QApplication) -> None:
    """Tiny years are nudged apart instead of stacking on one pixel."""

    scrubber = TimelineScrubber()
    scrubber.resize(52, 400)
    scrubber.set_spans(
        [(2025, 0, 1000)] + [(year, 1000 + i, 2) for i, year in enumerate(range(2020, 2000, -1))]
    )
    scrubber.show()
    qapp.processEvents()

    ys = scrubber._layout_y
    gaps = [b - a for a, b in zip(ys, ys[1:])]

    assert min(gaps) >= 16.0
    assert ys == sorted(ys)
    assert ys[0] >= 0 and ys[-1] <= scrubber.height()


def test_rail_keeps_a_gap_from_the_photos(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    assert scrubber.isVisible()
    # Reserved channel means the rail starts at (or after) the viewport edge.
    assert scrubber.geometry().left() >= view.viewport().width()
    assert view.viewport().width() <= view.width() - scrubber.width() - view.TIMELINE_GAP + 2
    view.close()

def test_row_at_is_monotonic_and_clamped(qapp: QApplication) -> None:
    scrubber = TimelineScrubber()
    scrubber.resize(52, 600)
    scrubber.set_spans([(2025, 0, 5000), (2024, 5000, 400), (2019, 5400, 20)])
    scrubber.show()
    qapp.processEvents()

    rows = [scrubber.row_at(y) for y in range(0, 600, 10)]

    assert all(row is not None for row in rows)
    assert rows == sorted(rows)
    assert rows[0] >= 0
    assert rows[-1] <= scrubber.total_rows() - 1


def test_hover_emits_row_and_leave_clears_it(qapp: QApplication) -> None:
    scrubber = TimelineScrubber()
    scrubber.resize(52, 600)
    scrubber.set_spans([(2025, 0, 5000), (2024, 5000, 400), (2019, 5400, 20)])
    scrubber.show()
    qapp.processEvents()

    seen: list[tuple[int, int]] = []
    scrubber.hoverRowChanged.connect(lambda row, y: seen.append((row, y)))

    move = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        QPoint(20, 300),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    scrubber.mouseMoveEvent(move)

    assert seen and seen[-1][1] == 300
    assert seen[-1][0] >= 0

    scrubber.leaveEvent(QEvent(QEvent.Type.Leave))
    assert seen[-1][0] == -1

def test_hover_shows_the_date_bubble_beside_the_rail(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    view._on_timeline_hover(120, 300)
    qapp.processEvents()

    badge = view._date_badge
    assert badge.isVisible() is True
    assert "2024" in badge.text()

    rail_left = view._timeline_scrubber.geometry().left()
    # Like the reference, the pill overlaps the track column instead of stopping
    # short of it, but it must stay inside the window.
    assert badge.geometry().right() >= rail_left
    assert badge.geometry().right() <= view.width()

    view._on_timeline_hover(-1, -1)
    qapp.processEvents()
    assert badge.isVisible() is False
    view.close()


def test_scrub_moves_the_grid_and_throttles_scroll(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    view._on_timeline_scrub(200, 400)
    assert view._scrub_pending_row == 200
    # The timer coalesces bursts into one scroll instead of fighting the layout.
    assert view._scrub_timer.isActive()
    view.close()

def test_scrolling_shows_the_date_then_hides_it(qapp: QApplication) -> None:
    """Scrolling reveals the date briefly; it fades out once scrolling stops."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    view._on_visible_rows_for_timeline(0, 8)
    qapp.processEvents()

    assert view._date_badge.isVisible() is True
    assert "2024" in view._date_badge.text()
    assert view._date_badge_timer.isActive() is True
    # The position dot follows the photos.
    assert view._timeline_scrubber._dot_y() is not None

    view._hide_date_badge()
    assert view._date_badge.isVisible() is False
    view.close()


def test_dragging_moves_the_position_dot(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    before = scrubber._dot_y()
    view._on_timeline_scrub(400, 500)
    qapp.processEvents()
    after = scrubber._dot_y()

    assert after is not None
    assert after != before, "the dot must track the photos while scrubbing"
    assert view._date_badge.isVisible() is True, "dragging also shows the date"
    view.close()

def test_scrolling_anchors_the_pill_to_the_dot(qapp: QApplication) -> None:
    """While scrolling the pill sits next to the ball, not at the top of the grid."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    view._on_visible_rows_for_timeline(260, 280)
    qapp.processEvents()

    anchor = view._dot_anchor_y()
    assert anchor is not None
    badge = view._date_badge
    assert badge.isVisible() is True
    assert abs(badge.geometry().center().y() - anchor) <= 2

def test_drag_does_not_query_the_database(qapp: QApplication) -> None:
    """The drag path must never block on a row fetch.

    Loading a row synchronously per mouse move was what made the ball feel stuck
    while the grid reloaded its window.
    """

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    calls: list[int] = []

    class _Store:
        def peek_asset(self, row):
            return None

        def asset_at(self, row):  # pragma: no cover - must not be called
            calls.append(row)
            return None

        def month_for_row(self, row):
            return (2025, 8)

    view = GalleryGridView()
    view.resize(1000, 640)
    model = _GridModel()
    model.store = _Store()  # type: ignore[attr-defined]
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    view._on_timeline_scrub(300, 400)

    assert calls == [], "dragging must not fetch rows synchronously"
    assert view._date_badge.text()

class _GranularModel(_GridModel):
    """Model whose visible range is narrower than a library."""

    def __init__(self, years, months, days, row_count: int = 500):
        super().__init__()
        self._years = years
        self._months = months
        self._days = days
        self._row_count = row_count

    def rowCount(self, parent=None) -> int:  # type: ignore[override]
        return self._row_count

    def year_spans(self):
        return list(self._years)

    def month_spans(self):
        return list(self._months)

    def day_spans(self):
        return list(self._days)


def test_single_year_album_gets_a_month_rail(qapp: QApplication) -> None:
    """An album that fits in one year must still be scrubbable."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    model = _GranularModel(
        years=[(2025, 0, 100)],
        months=[(2025, 3, 0, 10), (2025, 2, 10, 20), (2025, 1, 30, 70)],
        days=[],
    )
    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    assert scrubber.granularity() == "month"
    assert scrubber.isVisible() is True
    assert len(scrubber.labels()) == 3
    view.close()


def test_month_sized_album_gets_a_day_rail(qapp: QApplication) -> None:
    """A one-month folder has two months at most, so days are the useful unit."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    days = [(2025, 6, day, 0, 1) for day in range(30, 18, -1)]
    model = _GranularModel(
        years=[(2025, 0, 100)],
        months=[(2025, 6, 0, 90), (2025, 5, 90, 10)],
        days=days,
    )
    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    assert scrubber.granularity() == "day"
    assert scrubber.isVisible() is True
    assert len(scrubber.labels()) == len(days)
    view.close()


def test_wide_view_never_asks_for_day_buckets(qapp: QApplication) -> None:
    """The finer day aggregate is lazy: a multi-year library must not pay for it."""

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    class _CountingModel(_GridModel):
        def __init__(self):
            super().__init__()
            self.day_calls = 0

        def month_spans(self):
            return [(2025, month, 0, 1) for month in range(12, 0, -1)]

        def day_spans(self):
            self.day_calls += 1
            return []

    model = _CountingModel()
    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    assert view._timeline_scrubber.granularity() == "year"
    assert model.day_calls == 0
    view.close()


def test_single_day_album_keeps_the_rail_hidden(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    model = _GranularModel(
        years=[(2025, 0, 1)],
        months=[(2025, 6, 0, 1)],
        days=[(2025, 6, 12, 0, 1)],
        row_count=1,
    )
    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    assert view._timeline_scrubber.isVisible() is False
    view.close()


def test_active_date_maps_to_the_day_span(qapp: QApplication) -> None:
    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    class _DatedModel(_GranularModel):
        def data(self, index, role: int = 0):
            if int(role) == int(Roles.DT):
                return datetime(2025, 6, 12)
            return None

    days = [(2025, 6, day, 0, 1) for day in range(30, 18, -1)]
    model = _DatedModel(
        years=[(2025, 0, 100)],
        months=[(2025, 6, 0, 90), (2025, 5, 90, 10)],
        days=days,
    )
    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(model)
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    view._on_visible_rows_for_timeline(0, 8)

    assert view._timeline_scrubber.active_key() == 20250612
    view.close()


def test_drag_keeps_the_pill_level_with_the_dot(qapp: QApplication) -> None:
    """The pill must sit level with the ball, including while the pointer moves.

    The signals carry rail-local coordinates; treating them as view coordinates put
    the pill one rail-offset too high whenever the pointer was on the rail.
    """

    from iPhoto.gui.ui.widgets.gallery_grid_view import GalleryGridView

    view = GalleryGridView()
    view.resize(1000, 640)
    view.setModel(_GridModel())
    view.show()
    qapp.processEvents()
    view._refresh_timeline()
    qapp.processEvents()

    scrubber = view._timeline_scrubber
    top, bottom = scrubber._track_bounds()

    for probe in (int(top) + 2, int(top) + 120, int((top + bottom) // 2), int(bottom) - 10):
        row = scrubber.row_at(probe)
        assert row is not None
        view._on_timeline_scrub(row, probe)
        qapp.processEvents()
        pill_center = view._date_badge.geometry().center().y()
        dot_center = scrubber.geometry().top() + scrubber.dot_y()
        assert abs(pill_center - dot_center) <= 3, f"misaligned at y={probe}"

    view.close()