"""Drag/reorder boards for People cluster and group cards."""

from __future__ import annotations

from PySide6.QtCore import QAbstractAnimation, QPoint, QParallelAnimationGroup, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QScrollArea, QWidget

from .people_dashboard_cards import GroupCard, PeopleCard
from .people_dashboard_shared import (
    CANVAS_MARGIN,
    CARD_HEIGHT,
    CARD_WIDTH,
    GROUP_CARD_HEIGHT,
    GROUP_CARD_WIDTH,
    PROXIMITY_THRESHOLD,
    SPACING,
    HintFrame,
    _button_distance,
    _create_pos_anim,
)

#: Distance from the viewport edge that starts auto-scrolling while dragging.
DRAG_SCROLL_MARGIN = 80
#: Fastest auto-scroll step in pixels per tick; slower near the edge.
DRAG_SCROLL_MAX_STEP = 30
DRAG_SCROLL_INTERVAL_MS = 16


def drag_scroll_step(
    cursor_y: int,
    viewport_height: int,
    *,
    margin: int = DRAG_SCROLL_MARGIN,
    max_step: int = DRAG_SCROLL_MAX_STEP,
) -> int:
    """Pixels to scroll for a drag cursor at *cursor_y* inside the viewport.

    Negative means "towards earlier rows" (scroll up), positive "towards later
    rows", ``0`` means the cursor is not in an edge zone. Without this, dragging
    a card to a row that is not currently visible was impossible: the page never
    moved, so a merge target above or below the viewport could not be reached.
    """

    if viewport_height <= 0:
        return 0
    if cursor_y < 0 or cursor_y > viewport_height:
        return 0
    margin = max(1, min(int(margin), viewport_height // 2))
    if cursor_y < margin:
        depth = margin - cursor_y
        return -min(max_step, max(6, depth))
    if cursor_y > viewport_height - margin:
        depth = cursor_y - (viewport_height - margin)
        return min(max_step, max(6, depth))
    return 0


class PeopleBoard(QWidget):
    mergeRequested = Signal(str, str)
    orderChanged = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PeopleBoard")
        self.top_cards: list[PeopleCard] = []
        self.proximity_pair: tuple[PeopleCard, PeopleCard] | None = None
        self._active_anim: QParallelAnimationGroup | None = None
        self._drag_start_order: tuple[str, ...] | None = None
        self._scroll_area: QScrollArea | None = None
        self._drag_card: PeopleCard | None = None
        # Continuous scrolling while the cursor rests near a viewport edge: the
        # drag can only follow mouse-move events, so a timer has to do the work.
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(DRAG_SCROLL_INTERVAL_MS)
        self._scroll_timer.timeout.connect(self._tick_auto_scroll)

        self.merge_frame = HintFrame(
            self,
            """
            QFrame {
                border: 3px dashed #2272F2;
                background: rgba(34, 114, 242, 0.10);
                border-radius: 30px;
            }
            """,
        )

        self.setStyleSheet("#PeopleBoard { background: transparent; }")
        self.setMinimumHeight(260)

    def set_cards(self, cards: list[PeopleCard]) -> None:
        self.clear_cards()
        self.top_cards = list(cards)
        for card in self.top_cards:
            card.setParent(self)
            card.show()
        self.update_positions()

    def strip_shadows(self) -> None:
        for card in self.top_cards:
            card.setGraphicsEffect(None)

    def clear_cards(self) -> None:
        if (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        ):
            self._active_anim.stop()
        for card in self.top_cards:
            card.setGraphicsEffect(None)
            card.hide()
            card.deleteLater()
        self._stop_auto_scroll()
        self._drag_card = None
        self.top_cards = []
        self.merge_frame.hide()
        self.proximity_pair = None
        self.setMinimumHeight(260)

    def visible_cards(self) -> list[PeopleCard]:
        return list(self.top_cards)

    def calculate_positions(self, cards: list[PeopleCard] | None = None) -> list[QPoint]:
        visible = list(cards) if cards is not None else self.visible_cards()
        width = max(self.width(), 360)
        per_row = max(1, (width - CANVAS_MARGIN * 2 + SPACING) // (CARD_WIDTH + SPACING))

        positions: list[QPoint] = []
        x = CANVAS_MARGIN
        y = CANVAS_MARGIN
        for index, _card in enumerate(visible):
            if index > 0 and index % per_row == 0:
                x = CANVAS_MARGIN
                y += CARD_HEIGHT + SPACING
            positions.append(QPoint(int(x), int(y)))
            x += CARD_WIDTH + SPACING
        return positions

    def update_positions(self) -> None:
        positions = self.calculate_positions()
        for card, position in zip(self.visible_cards(), positions):
            if not card.is_dragging:
                card.move(position)
            card.show()

        max_bottom = CANVAS_MARGIN
        if positions:
            max_bottom = max(point.y() for point in positions) + CARD_HEIGHT + CANVAS_MARGIN
        self.setMinimumHeight(max_bottom)

    def set_scroll_area(self, area: QScrollArea | None) -> None:
        """Give the board the viewport it should scroll while a card is dragged."""

        self._scroll_area = area

    def update_auto_scroll(self, card: PeopleCard) -> None:
        """Start, keep or stop edge scrolling for the current drag position."""

        self._drag_card = card
        if self._scroll_step() == 0:
            self._stop_auto_scroll()
        elif not self._scroll_timer.isActive():
            self._scroll_timer.start()

    def _stop_auto_scroll(self) -> None:
        self._scroll_timer.stop()

    def _scroll_step(self) -> int:
        area = self._scroll_area
        card = self._drag_card
        if area is None or card is None or not card.is_dragging:
            return 0
        viewport = area.viewport()
        cursor = viewport.mapFromGlobal(QCursor.pos())
        return drag_scroll_step(cursor.y(), viewport.height())

    def _tick_auto_scroll(self) -> None:
        step = self._scroll_step()
        area = self._scroll_area
        card = self._drag_card
        if step == 0 or area is None or card is None:
            self._stop_auto_scroll()
            return
        bar = area.verticalScrollBar()
        before = bar.value()
        bar.setValue(before + step)
        applied = bar.value() - before
        if applied == 0:
            # Reached the top/bottom of the list; nothing more to reveal.
            self._stop_auto_scroll()
            return
        # The board (and every card on it) moved with the scroll. Shift the
        # dragged card by the same amount so it stays under the cursor instead
        # of sliding away with the content.
        card.move(card.x(), card.y() + applied)
        self.check_card_proximity(card)

    def begin_drag(self, card: PeopleCard) -> None:
        self._drag_card = card
        self._drag_start_order = tuple(item.person_id for item in self.visible_cards())
        if (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        ):
            self._active_anim.stop()

    def finish_drag(self, card: PeopleCard) -> None:
        self._stop_auto_scroll()
        self._drag_card = None
        self.check_card_proximity(card)
        should_persist_order = self.proximity_pair is None
        if self.proximity_pair is not None:
            source, target = self.proximity_pair
            self.mergeRequested.emit(source.person_id, target.person_id)

        self.hide_merge_frame()
        self.proximity_pair = None
        self.animate_to_layout()
        if should_persist_order:
            current_order = tuple(item.person_id for item in self.visible_cards())
            if current_order != (self._drag_start_order or current_order):
                self.orderChanged.emit(list(current_order))
        self._drag_start_order = None

    def animate_to_layout(self) -> None:
        if (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        ):
            self._active_anim.stop()

        targets = self.calculate_positions(self.visible_cards())
        group = QParallelAnimationGroup(self)
        for card, target in zip(self.visible_cards(), targets):
            if card.pos() != target:
                group.addAnimation(_create_pos_anim(card, target))

        def finalize() -> None:
            self._active_anim = None
            self.update_positions()

        if group.animationCount() == 0:
            finalize()
            return

        group.finished.connect(finalize)
        self._active_anim = group
        group.start()

    def update_card_order(self, dragged: PeopleCard) -> None:
        visible = self.visible_cards()
        targets = self.calculate_positions(visible)
        if not targets:
            return

        center = dragged.pos() + QPoint(CARD_WIDTH // 2, CARD_HEIGHT // 2)
        closest_index = min(
            range(len(targets)),
            key=lambda index: (
                targets[index] + QPoint(CARD_WIDTH // 2, CARD_HEIGHT // 2) - center
            ).manhattanLength(),
        )

        if dragged in self.top_cards:
            self.top_cards.remove(dragged)
        self.top_cards.insert(closest_index, dragged)

        instant_targets = self.calculate_positions(self.visible_cards())
        for card, target in zip(self.visible_cards(), instant_targets):
            if card is dragged or card._dragging:
                continue
            card.move(target)

    def check_card_proximity(self, dragged: PeopleCard) -> None:
        candidates = [card for card in self.visible_cards() if card is not dragged]
        if not candidates:
            self.hide_merge_frame()
            self.proximity_pair = None
            return

        closest = min(candidates, key=lambda candidate: _button_distance(dragged, candidate))
        distance = _button_distance(dragged, closest)
        if distance < PROXIMITY_THRESHOLD:
            self.show_merge_frame(dragged, closest)
            self.proximity_pair = (dragged, closest)
        else:
            self.hide_merge_frame()
            self.proximity_pair = None

    def show_merge_frame(self, first: PeopleCard, second: PeopleCard) -> None:
        left = min(first.x(), second.x()) - 10
        top = min(first.y(), second.y()) - 10
        right = max(first.x() + CARD_WIDTH, second.x() + CARD_WIDTH) + 10
        bottom = max(first.y() + CARD_HEIGHT, second.y() + CARD_HEIGHT) + 10
        self.merge_frame.setGeometry(left, top, right - left, bottom - top)
        self.merge_frame.show()
        self.merge_frame.raise_()

    def hide_merge_frame(self) -> None:
        self.merge_frame.hide()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.update_positions()


class GroupBoard(QWidget):
    orderChanged = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("GroupBoard")
        self.top_cards: list[GroupCard] = []
        self._active_anim: QParallelAnimationGroup | None = None
        self._drag_start_order: tuple[str, ...] | None = None

        self.setStyleSheet("#GroupBoard { background: transparent; }")
        self.setMinimumHeight(220)

    def set_cards(self, cards: list[GroupCard]) -> None:
        self.clear_cards()
        self.top_cards = list(cards)
        for card in self.top_cards:
            card.setParent(self)
            card.show()
        self.update_positions()

    def strip_shadows(self) -> None:
        for card in self.top_cards:
            card.setGraphicsEffect(None)

    def clear_cards(self) -> None:
        if (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        ):
            self._active_anim.stop()
        for card in self.top_cards:
            card.setGraphicsEffect(None)
            card.hide()
            card.deleteLater()
        self.top_cards = []
        self.setMinimumHeight(220)

    def visible_cards(self) -> list[GroupCard]:
        return list(self.top_cards)

    def calculate_positions(self, cards: list[GroupCard] | None = None) -> list[QPoint]:
        visible = list(cards) if cards is not None else self.visible_cards()
        width = max(self.width(), 360)
        per_row = max(1, (width - CANVAS_MARGIN * 2 + SPACING) // (GROUP_CARD_WIDTH + SPACING))
        card_height = visible[0].height() if visible else GROUP_CARD_HEIGHT

        positions: list[QPoint] = []
        x = CANVAS_MARGIN
        y = CANVAS_MARGIN
        for index, _card in enumerate(visible):
            if index > 0 and index % per_row == 0:
                x = CANVAS_MARGIN
                y += card_height + SPACING
            positions.append(QPoint(int(x), int(y)))
            x += GROUP_CARD_WIDTH + SPACING
        return positions

    def update_positions(self) -> None:
        positions = self.calculate_positions()
        for card, position in zip(self.visible_cards(), positions):
            if not card.is_dragging:
                card.move(position)
            card.show()

        max_bottom = CANVAS_MARGIN
        if positions:
            last_height = self.visible_cards()[0].height() if self.visible_cards() else GROUP_CARD_HEIGHT
            max_bottom = max(point.y() for point in positions) + last_height + CANVAS_MARGIN
        self.setMinimumHeight(max_bottom)

    def begin_drag(self, card: GroupCard) -> None:
        del card
        self._drag_start_order = tuple(item.group_id for item in self.visible_cards())
        if (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        ):
            self._active_anim.stop()

    def finish_drag(self, card: GroupCard) -> None:
        del card
        self.animate_to_layout()
        current_order = tuple(item.group_id for item in self.visible_cards())
        if current_order != (self._drag_start_order or current_order):
            self.orderChanged.emit(list(current_order))
        self._drag_start_order = None

    def animate_to_layout(self) -> None:
        if (
            self._active_anim is not None
            and self._active_anim.state() == QAbstractAnimation.State.Running
        ):
            self._active_anim.stop()

        targets = self.calculate_positions(self.visible_cards())
        group = QParallelAnimationGroup(self)
        for card, target in zip(self.visible_cards(), targets):
            if card.pos() != target:
                group.addAnimation(_create_pos_anim(card, target))

        def finalize() -> None:
            self._active_anim = None
            self.update_positions()

        if group.animationCount() == 0:
            finalize()
            return

        group.finished.connect(finalize)
        self._active_anim = group
        group.start()

    def update_card_order(self, dragged: GroupCard) -> None:
        visible = self.visible_cards()
        targets = self.calculate_positions(visible)
        if not targets:
            return

        center = dragged.pos() + QPoint(GROUP_CARD_WIDTH // 2, dragged.height() // 2)
        closest_index = min(
            range(len(targets)),
            key=lambda index: (
                targets[index] + QPoint(GROUP_CARD_WIDTH // 2, dragged.height() // 2) - center
            ).manhattanLength(),
        )

        if dragged in self.top_cards:
            self.top_cards.remove(dragged)
        self.top_cards.insert(closest_index, dragged)

        instant_targets = self.calculate_positions(self.visible_cards())
        for card, target in zip(self.visible_cards(), instant_targets):
            if card is dragged or card.is_dragging:
                continue
            card.move(target)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.update_positions()
