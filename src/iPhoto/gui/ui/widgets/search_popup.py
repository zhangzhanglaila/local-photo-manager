"""Dropdown panel shown below the header search field.

Visually modelled on the search panels of cloud-drive apps: a floating white card
with a soft shadow, a scope switch, wrapping history chips and a strip of suggested
thumbnails. It does no work while closed, and it is a plain child widget of the main
window (not a focus-grabbing popup) so typing continues uninterrupted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from ....i18n import tr
from ..icon import load_icon
from ..palette import (
    SIDEBAR_ICON_TEXT_GAP,
    SIDEBAR_ICON_SIZE,
    SIDEBAR_INDENT_PER_LEVEL,
    SIDEBAR_LEFT_PADDING,
    css_colors,
)

_SIMILAR_THUMB_SIZE = 44
_MAX_HISTORY = 9
_MAX_SIMILAR = 8

#: Per-item indent level in the scope picker (not a Qt role of its own).
_SCOPE_DEPTH_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class _ScopeItemDelegate(QStyledItemDelegate):
    """Paint icon+label together so a child's icon follows its indent.

    A stock combo box reserves one fixed icon column, which left every child
    icon under its parent's icon no matter how deep the album was. This painter
    indents the icon and the label as one unit, exactly like the sidebar tree.
    """

    def paint(self, painter, option, index) -> None:  # noqa: N802
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        depth = int(index.data(_SCOPE_DEPTH_ROLE) or 0)
        text = opt.text
        icon = opt.icon

        # Let the style paint only the row background (selection/hover/focus).
        opt.text = ""
        opt.icon = QIcon()
        opt.features = QStyleOptionViewItem.ViewItemFeature(0)
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        painter.save()
        rect = QRect(opt.rect)
        rect.setLeft(
            rect.left()
            + SIDEBAR_LEFT_PADDING
            + depth * SIDEBAR_INDENT_PER_LEVEL
        )
        rect.setRight(rect.right() - 8)
        if not icon.isNull():
            icon_rect = QRect(
                rect.left(),
                rect.center().y() - SIDEBAR_ICON_SIZE // 2,
                SIDEBAR_ICON_SIZE,
                SIDEBAR_ICON_SIZE,
            )
            icon.paint(painter, icon_rect)
            rect.setLeft(icon_rect.right() + SIDEBAR_ICON_TEXT_GAP)

        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        if not enabled:
            colour = opt.palette.color(
                QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text
            )
        elif opt.state & QStyle.StateFlag.State_Selected:
            colour = opt.palette.color(QPalette.ColorRole.HighlightedText)
        else:
            colour = opt.palette.color(QPalette.ColorRole.Text)

        metrics = QFontMetrics(opt.font)
        label = metrics.elidedText(
            str(text), Qt.TextElideMode.ElideRight, max(0, rect.width())
        )
        painter.setPen(colour)
        painter.setFont(opt.font)
        painter.drawText(
            rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )
        painter.restore()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        hint = super().sizeHint(option, index)
        return QSize(hint.width(), max(hint.height(), 28))


class _FlowLayout(QLayout):
    """Left-to-right layout that wraps at the available width."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y() + margins.bottom()


class SearchPopup(QFrame):
    """Card with scope, recent searches and similar-photo shortcuts."""

    query_selected = Signal(str)
    similar_selected = Signal(str)
    clear_history_requested = Signal()
    scope_changed = Signal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("searchPopup")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._applying_style = False
        self._style_palette_key = None
        self._apply_style()

    def _apply_style(self) -> None:
        # The application palette: a child widget's own palette is resolved
        # towards its background role and does not carry the theme's roles.
        app = QApplication.instance()
        colours = css_colors(app.palette() if app is not None else self.palette())
        self._style_palette_key = (
            app.palette().cacheKey() if app is not None else self.palette().cacheKey()
        )
        self._applying_style = True
        try:
            self._set_style(colours)
        finally:
            self._applying_style = False

    def _set_style(self, colours: dict[str, str]) -> None:
        self.setStyleSheet(
            "QFrame#searchPopup {"
            f"  background: {colours['base']};"
            f"  border: 1px solid {colours['mid']};"
            "  border-radius: 12px;"
            "}"
            "QFrame#searchPopup QLabel { border: none; background: transparent; }"
            "QLabel#popupSection {"
            f"  color: {colours['muted']};"
            "  font-size: 12px;"
            "}"
            "QComboBox#scopeCombo {"
            "  border: 1px solid transparent;"
            f"  background: {colours['raised']};"
            "  border-radius: 8px;"
            "  padding: 5px 10px;"
            f"  color: {colours['text']};"
            "  font-size: 13px;"
            "}"
            "QComboBox#scopeCombo:hover {"
            f"  background: {colours['hover']};"
            "}"
            "QComboBox#scopeCombo::drop-down {"
            "  border: none;"
            "  width: 20px;"
            "}"
            "QComboBox#scopeCombo QAbstractItemView {"
            f"  background: {colours['base']};"
            f"  color: {colours['text']};"
            f"  border: 1px solid {colours['mid']};"
            f"  selection-background-color: {colours['raised']};"
            f"  selection-color: {colours['text']};"
            "  outline: none;"
            "}"
            "QPushButton#historyChip {"
            f"  background: {colours['midlight']};"
            "  border: none;"
            "  border-radius: 6px;"
            "  padding: 6px 10px;"
            f"  color: {colours['text']};"
            "  font-size: 13px;"
            "}"
            "QPushButton#historyChip:hover {"
            f"  background: {colours['mid']};"
            "}"
            "QPushButton#popupLink {"
            "  border: none;"
            "  background: transparent;"
            f"  color: {colours['muted']};"
            "  font-size: 12px;"
            "  padding: 0;"
            "}"
            "QPushButton#popupLink:hover {"
            f"  color: {colours['accent']};"
            "}"
            "QPushButton#similarThumb {"
            "  border: none;"
            "  background: transparent;"
            "  padding: 0;"
            "}"
        )

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 60))
        self.setGraphicsEffect(shadow)

        self._scope = "all"
        self._album_options: list[tuple[str | None, str, int]] = []
        self._current_album_path: str | None = None
        self._current_album_label: str | None = None
        self._similar: dict[str, QPixmap] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)

        # --- Scope -----------------------------------------------------
        scope_row = QHBoxLayout()
        scope_row.setSpacing(8)
        self._scope_label = QLabel(tr("search.popup.scope"))
        self._scope_label.setObjectName("popupSection")
        scope_row.addWidget(self._scope_label)

        # A single album picker instead of an "all / current" toggle: the user
        # must be able to search a particular album while browsing All Photos.
        self._scope_combo = QComboBox()
        self._scope_combo.setObjectName("scopeCombo")
        self._scope_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scope_combo.setMinimumWidth(180)
        self._scope_combo.setMinimumContentsLength(14)
        self._scope_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._scope_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._scope_combo.setIconSize(
            QSize(SIDEBAR_ICON_SIZE, SIDEBAR_ICON_SIZE)
        )
        self._scope_combo.currentIndexChanged.connect(self._on_scope_index_changed)
        self._scope_combo.view().setItemDelegate(
            _ScopeItemDelegate(self._scope_combo.view())
        )
        scope_row.addWidget(self._scope_combo, 1)
        self._scope_row = scope_row
        outer.addLayout(scope_row)
        self._populate_scope_combo()

        # --- History ---------------------------------------------------
        history_row = QHBoxLayout()
        history_row.setSpacing(8)
        self._history_label = QLabel(tr("search.popup.history"))
        self._history_label.setObjectName("popupSection")
        history_row.addWidget(self._history_label)
        history_row.addStretch(1)
        self._clear_history = QPushButton(tr("search.popup.clear"))
        self._clear_history.setObjectName("popupLink")
        self._clear_history.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._clear_history.setIcon(load_icon("trash.svg", size=(13, 13)))
        self._clear_history.setIconSize(QSize(13, 13))
        self._clear_history.clicked.connect(self.clear_history_requested.emit)
        history_row.addWidget(self._clear_history)
        outer.addLayout(history_row)

        self._history_container = QWidget()
        self._history_layout = _FlowLayout(self._history_container, spacing=8)
        self._history_row = history_row
        outer.addWidget(self._history_container)

        # --- Similar photos -------------------------------------------
        self._similar_header = QLabel(tr("search.popup.similar"))
        self._similar_header.setObjectName("popupSection")
        outer.addWidget(self._similar_header)

        self._similar_container = QWidget()
        self._similar_row = QHBoxLayout(self._similar_container)
        self._similar_row.setContentsMargins(0, 0, 0, 0)
        self._similar_row.setSpacing(6)
        outer.addWidget(self._similar_container)

        self.set_history([])
        self._refresh_similar()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() == QEvent.Type.PaletteChange:
            app = QApplication.instance()
            key = app.palette().cacheKey() if app is not None else self.palette().cacheKey()
            # Guarded: applying a sheet delivers PaletteChange again, which recursed
            # until the interpreter aborted.
            if not self._applying_style and key != self._style_palette_key:
                self._apply_style()
        super().changeEvent(event)

    def current_scope(self) -> str:
        return self._scope

    def current_scope_album_path(self) -> str | None:
        """Path of the album selected in the picker, or ``None`` for all photos."""

        data = self._scope_combo.currentData()
        return str(data) if data else None

    def contains_widget(self, widget: QWidget | None) -> bool:
        """True for the card, its children and the scope picker's popup list.

        The album list is a top-level popup owned by the combo, so
        ``isAncestorOf`` does not cover it; the header's outside-click filter
        would otherwise hide the search card before the selection was applied.
        """

        if widget is None:
            return False
        if widget is self or self.isAncestorOf(widget):
            return True
        view = self._scope_combo.view()
        combo_popup = view.window() if view is not None else None
        return combo_popup is not None and widget.window() is combo_popup

    def refresh_size(self) -> None:
        """Set the card height from the content, independent of widget geometry.

        The layout's own heightForWidth is unreliable before the widget is shown
        (nested windows report zero-sized children), which used to clip the
        thumbnail row. Summing the block heights is deterministic.
        """

        width = self.width()
        if width <= 0:
            return
        # Chip sizeHints are 0x0 until the stylesheet is polished; the flow
        # layout then reports a zero height and clips the chips.
        self.ensurePolished()
        layout = self.layout()
        if layout is None:
            return
        margins = layout.contentsMargins()
        spacing = layout.spacing()
        content_width = max(0, width - margins.left() - margins.right())

        blocks = [
            self._scope_row.sizeHint().height(),
            self._history_row.sizeHint().height(),
            self._history_layout.heightForWidth(content_width),
        ]
        if not self._similar_header.isHidden():
            blocks.append(self._similar_header.sizeHint().height())
            blocks.append(_SIMILAR_THUMB_SIZE)

        height = (
            margins.top()
            + margins.bottom()
            + sum(blocks)
            + spacing * max(0, len(blocks) - 1)
        )
        # Once shown, the layout knows the real chip heights (and the flow layout
        # wraps them); take the larger of the two estimates so nothing is clipped.
        layout_height = layout.totalHeightForWidth(width)
        if layout_height > height:
            height = layout_height
        self.setFixedHeight(max(0, height))

    def retranslate(self) -> None:
        """Refresh labels after a language switch."""

        self._scope_label.setText(tr("search.popup.scope"))
        self._populate_scope_combo(self.current_scope_album_path())
        self._history_label.setText(tr("search.popup.history"))
        self._clear_history.setText(tr("search.popup.clear"))
        self._similar_header.setText(tr("search.popup.similar"))

    def set_history(self, queries: Sequence[str]) -> None:
        while self._history_layout.count():
            item = self._history_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

        if not queries:
            empty = QLabel(tr("search.popup.history_empty"))
            empty.setObjectName("popupSection")
            self._history_layout.addWidget(empty)
            self.refresh_size()
            return

        for query in queries[:_MAX_HISTORY]:
            label = query if len(query) <= 18 else query[:17] + "…"
            chip = QPushButton(label)
            chip.setObjectName("historyChip")
            chip.setToolTip(query)
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chip.clicked.connect(
                lambda _checked=False, q=query: self.query_selected.emit(q)
            )
            self._history_layout.addWidget(chip)
        self.refresh_size()

    def set_album_options(
        self,
        albums: Sequence[tuple[str | None, str, int]],
        current_path: str | None = None,
        current_label: str | None = None,
    ) -> None:
        """Fill the scope picker with every album the library exposes.

        *albums* holds ``(path, title, depth)`` tuples. The current album gets a
        shortcut entry at the top; the selected scope survives a rebuild so
        opening the popup again does not silently reset an album search.
        """

        selected = self.current_scope_album_path()
        self._album_options = list(albums)
        self._current_album_path = str(current_path) if current_path else None
        if current_label:
            self._current_album_label = str(current_label)
        elif self._current_album_path:
            self._current_album_label = Path(self._current_album_path).name or None
        else:
            self._current_album_label = None
        self._populate_scope_combo(selected)

    def set_similar_photos(self, items: Iterable[tuple[str, QPixmap]]) -> None:
        self._similar.clear()
        for asset_id, pixmap in items:
            self._similar[str(asset_id)] = pixmap
        self._refresh_similar()

    def add_similar_photo(self, asset_id: str, pixmap: QPixmap) -> None:
        if pixmap.isNull():
            return
        self._similar[str(asset_id)] = pixmap
        self._refresh_similar()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _populate_scope_combo(self, selected: str | None = None) -> None:
        """Rebuild the picker without firing a scope change for a data refresh."""

        combo = self._scope_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            icon_size = (SIDEBAR_ICON_SIZE, SIDEBAR_ICON_SIZE)
            all_icon = load_icon("photo.on.rectangle.svg", size=icon_size)
            combo.addItem(all_icon, tr("search.popup.scope_all"), None)
            combo.setItemData(0, 0, _SCOPE_DEPTH_ROLE)

            folder_icon = load_icon("folder.svg", size=icon_size)
            if self._current_album_path:
                name = self._current_album_label or Path(
                    self._current_album_path
                ).name
                combo.addItem(
                    folder_icon,
                    tr("search.popup.scope_album_named", album=name),
                    self._current_album_path,
                )
                current_index = combo.count() - 1
                combo.setItemData(current_index, 0, _SCOPE_DEPTH_ROLE)
                combo.setItemData(
                    current_index,
                    self._current_album_path,
                    Qt.ItemDataRole.ToolTipRole,
                )

            for path, title, depth in self._album_options:
                if self._current_album_path and path == self._current_album_path:
                    continue
                combo.addItem(folder_icon, str(title), path)
                index = combo.count() - 1
                combo.setItemData(index, max(0, int(depth)), _SCOPE_DEPTH_ROLE)
                combo.setItemData(
                    index,
                    path if path is not None else str(title),
                    Qt.ItemDataRole.ToolTipRole,
                )
                if path is None:
                    # A library root is represented by the tree's children below
                    # it; the row itself is a group header, not a search scope.
                    model = combo.model()
                    item = model.item(index) if hasattr(model, "item") else None
                    if item is not None:
                        item.setEnabled(False)
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)

            index = combo.findData(selected) if selected else 0
            combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            combo.blockSignals(False)
        self._scope = "album" if combo.currentData() else "all"

    def _on_scope_index_changed(self, _index: int) -> None:
        self._scope = "album" if self._scope_combo.currentData() else "all"
        # Also fires for album-to-album picks: the header uses it to take focus
        # back from the combo's popup so typing continues in the search field.
        self.scope_changed.emit(self._scope)

    def _refresh_similar(self) -> None:
        while self._similar_row.count():
            item = self._similar_row.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

        visible = list(self._similar.items())[:_MAX_SIMILAR]
        self._similar_header.setVisible(bool(visible))
        self._similar_container.setVisible(bool(visible))
        for asset_id, pixmap in visible:
            button = QPushButton()
            button.setObjectName("similarThumb")
            button.setFixedSize(_SIMILAR_THUMB_SIZE, _SIMILAR_THUMB_SIZE)
            button.setIcon(QIcon(_rounded_thumbnail(pixmap)))
            button.setIconSize(QSize(_SIMILAR_THUMB_SIZE, _SIMILAR_THUMB_SIZE))
            button.setToolTip(tr("search.popup.similar_tooltip"))
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(
                lambda _checked=False, aid=asset_id: self.similar_selected.emit(aid)
            )
            self._similar_row.addWidget(button)
        self._similar_row.addStretch(1)
        self.refresh_size()


def _rounded_thumbnail(pixmap: QPixmap, radius: int = 6) -> QPixmap:
    """Return a square, centre-cropped and rounded copy of *pixmap*."""

    size = QSize(_SIMILAR_THUMB_SIZE, _SIMILAR_THUMB_SIZE)
    scaled = pixmap.scaled(
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    rounded = QPixmap(size)
    rounded.fill(Qt.GlobalColor.transparent)
    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size.width(), size.height(), radius, radius)
    painter.setClipPath(path)
    offset_x = (size.width() - scaled.width()) // 2
    offset_y = (size.height() - scaled.height()) // 2
    painter.drawPixmap(offset_x, offset_y, scaled)
    painter.end()
    return rounded
