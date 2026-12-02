"""The search dropdown's chips, scope switch and similar-photo shortcuts."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6", reason="PySide6 is required", exc_type=ImportError)

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from iPhoto.gui.ui.widgets.search_popup import _SCOPE_DEPTH_ROLE, SearchPopup


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def _chip(popup: SearchPopup, text: str) -> QPushButton:
    for button in popup.findChildren(QPushButton):
        if button.text() == text:
            return button
    raise AssertionError(f"chip {text!r} not found")


def test_history_chip_emits_the_query(qapp: QApplication) -> None:
    parent = QWidget()
    popup = SearchPopup(parent)
    popup.set_history(["dog", "cat"])

    seen: list[str] = []
    popup.query_selected.connect(seen.append)
    _chip(popup, "cat").click()

    assert seen == ["cat"]


def test_empty_history_shows_a_placeholder(qapp: QApplication) -> None:
    parent = QWidget()
    popup = SearchPopup(parent)
    popup.set_history([])

    labels = [label.text() for label in popup.findChildren(QLabel)]
    assert any("搜索记录" in text or "recent searches" in text.lower() for text in labels)


def test_clear_button_requests_history_clear(qapp: QApplication) -> None:
    parent = QWidget()
    popup = SearchPopup(parent)
    popup.set_history(["dog"])

    cleared: list[bool] = []
    popup.clear_history_requested.connect(lambda: cleared.append(True))
    popup._clear_history.click()

    assert cleared == [True]


def test_scope_picker_lists_every_album(qapp: QApplication) -> None:
    """The picker must offer albums, not only "all photos"."""

    parent = QWidget()
    popup = SearchPopup(parent)
    assert popup.current_scope() == "all"
    assert popup.current_scope_album_path() is None

    popup.set_album_options(
        [
            (None, "APPLE", 0),
            ("202406_a", "202406_a", 1),
            ("202406_a/iphone", "iphone", 2),
        ],
        current_path="202406_a",
        current_label="202406_a",
    )

    combo = popup._scope_combo
    labels = [combo.itemText(index) for index in range(combo.count())]
    assert any("全部照片" in text for text in labels)
    assert any("当前相册" in text for text in labels)
    assert "APPLE" in labels
    assert "iphone" in labels, "indentation comes from the delegate, not spaces"

    group_index = labels.index("APPLE")
    assert combo.model().item(group_index).isEnabled() is False
    assert combo.itemData(group_index, _SCOPE_DEPTH_ROLE) == 0

    album_index = combo.findData("202406_a/iphone")
    assert album_index >= 0
    assert combo.itemData(album_index, _SCOPE_DEPTH_ROLE) == 2
    combo.setCurrentIndex(album_index)

    assert popup.current_scope() == "album"
    assert popup.current_scope_album_path() == "202406_a/iphone"


def test_scope_picker_preserves_the_selected_album(qapp: QApplication) -> None:
    parent = QWidget()
    popup = SearchPopup(parent)
    popup.set_album_options([("Trip", "Trip", 0)], current_path=None)
    combo = popup._scope_combo
    combo.setCurrentIndex(combo.findData("Trip"))
    assert popup.current_scope_album_path() == "Trip"

    # Opening the popup again rebuilds the list; the choice must survive.
    popup.set_album_options(
        [("Trip", "Trip", 0), ("Work", "Work", 0)],
        current_path="Work",
        current_label="Work",
    )

    assert popup.current_scope() == "album"
    assert popup.current_scope_album_path() == "Trip"

    combo.setCurrentIndex(0)
    assert popup.current_scope() == "all"
    assert popup.current_scope_album_path() is None


def test_scope_picker_popup_is_part_of_the_card(qapp: QApplication) -> None:
    """The header must not treat the combo's popup as an outside click.

    The album list is a separate top-level window; without this the search card
    was hidden on mouse-down and the album selection never applied.
    """

    parent = QWidget()
    popup = SearchPopup(parent)
    popup.set_album_options([("Trip", "Trip", 0)], current_path=None)
    popup.show()
    popup._scope_combo.showPopup()
    qapp.processEvents()

    view = popup._scope_combo.view()
    assert popup.contains_widget(view.viewport()) is True
    assert popup.contains_widget(view.window()) is True

    popup._scope_combo.hidePopup()
    popup.hide()


def test_similar_thumbnail_emits_asset_id(qapp: QApplication) -> None:
    parent = QWidget()
    popup = SearchPopup(parent)
    pixmap = QPixmap(8, 8)
    pixmap.fill(Qt.GlobalColor.red)
    popup.set_similar_photos([("asset-1", pixmap), ("asset-2", pixmap)])

    buttons = [
        popup._similar_row.itemAt(index).widget()
        for index in range(popup._similar_row.count())
    ]
    buttons = [button for button in buttons if button is not None]

    seen: list[str] = []
    popup.similar_selected.connect(seen.append)
    buttons[0].click()

    assert seen == ["asset-1"]
