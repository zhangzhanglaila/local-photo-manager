"""The application menus remain reachable from the sidebar's Settings entry.

The toolbar used to carry a "⋯" button that opened every menu. It now lives in
the sidebar footer as "设置", matching the reference sidebar, so the same
guarantee has to hold: every top-level menu must still be listed there, with
the original (not copied) menu objects behind it.
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from pathlib import Path
from types import MethodType, SimpleNamespace

from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton

from iPhoto.gui.coordinators.search_coordinator import SearchCoordinator
from iPhoto.gui.ui.widgets.main_header import MainHeaderWidget
from iPhoto.gui.ui.widgets.search_popup import _SCOPE_DEPTH_ROLE


@pytest.fixture()
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture()
def chrome(qapp: QApplication) -> tuple[QMainWindow, MainHeaderWidget]:
    """Return a window and its header, keeping the window alive for the test."""

    window = QMainWindow()
    header = MainHeaderWidget(window, window)
    window.setCentralWidget(header)
    window.show()
    qapp.processEvents()
    try:
        yield window, header
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_menu_bar_is_hidden(chrome: tuple[QMainWindow, MainHeaderWidget]) -> None:
    _window, header = chrome

    assert header.menu_bar.isVisible() is False


def test_header_has_no_overflow_button(
    chrome: tuple[QMainWindow, MainHeaderWidget],
) -> None:
    """The "⋯" button moved into the sidebar's Settings row."""

    _window, header = chrome

    assert not hasattr(header, "more_button")


def test_menus_are_still_built(chrome: tuple[QMainWindow, MainHeaderWidget]) -> None:
    """The hidden menu bar still owns the application menus.

    The Settings window is built from the actions, but the menus are kept so the
    shortcuts and action ownership stay intact.
    """

    _window, header = chrome

    menus = header.menu_bar.actions()
    assert menus, "the application menus must still exist"
    for menu_action in menus:
        assert menu_action.menu() is not None
        assert menu_action.menu().actions()


def test_search_field_keeps_the_magnifier_inside(
    chrome: tuple[QMainWindow, MainHeaderWidget],
) -> None:
    _window, header = chrome

    # The leading action is the in-field magnifier; the old emoji label must not
    # take layout space.
    assert header.search_input.actions()
    assert header.search_input._leading_action.isEnabled() is False
    assert header.search_icon.isVisible() is False


def _history_chip(header: MainHeaderWidget, text: str) -> QPushButton:
    popup = header._search_popup
    assert popup is not None
    for button in popup.findChildren(QPushButton):
        if button.text() == text:
            return button
    raise AssertionError(f"history chip {text!r} not found")


def test_search_enter_emits_query_with_scope(
    chrome: tuple[QMainWindow, MainHeaderWidget],
) -> None:
    _window, header = chrome
    submitted: list[tuple[str, str, str]] = []
    header.search_submitted_with_scope.connect(
        lambda query, scope, album_path: submitted.append(
            (query, scope, album_path)
        )
    )

    header.search_input.setText("dog")
    header.search_input._on_return_pressed()

    assert submitted == [("dog", "all", "")]


def test_history_chip_starts_a_search(
    chrome: tuple[QMainWindow, MainHeaderWidget], qapp: QApplication
) -> None:
    _window, header = chrome
    submitted: list[tuple[str, str, str]] = []
    header.search_submitted_with_scope.connect(
        lambda query, scope, album_path: submitted.append(
            (query, scope, album_path)
        )
    )
    header.set_search_history(["cat"])
    header.focus_search()
    qapp.processEvents()

    _history_chip(header, "cat").click()

    assert submitted == [("cat", "all", "")]
    assert header.search_input.text() == "cat"


def test_album_scope_is_used_when_selected(
    chrome: tuple[QMainWindow, MainHeaderWidget], qapp: QApplication
) -> None:
    _window, header = chrome
    submitted: list[tuple[str, str, str]] = []
    header.search_submitted_with_scope.connect(
        lambda query, scope, album_path: submitted.append(
            (query, scope, album_path)
        )
    )
    header.set_album_options(
        [("202406_a", "202406_a", 0)], current_path=None
    )
    header.focus_search()
    qapp.processEvents()

    popup = header._search_popup
    assert popup is not None
    combo = popup._scope_combo
    combo.setCurrentIndex(combo.findData("202406_a"))
    header.search_input.setText("dog")
    header.search_input._on_return_pressed()

    assert submitted == [("dog", "album", "202406_a")]

    # Choosing "all photos" again must clear the album path, not leave it set.
    header.focus_search()
    qapp.processEvents()
    popup._scope_combo.setCurrentIndex(0)
    header.search_input.setText("cat")
    header.search_input._on_return_pressed()

    assert submitted[-1] == ("cat", "all", "")


def test_prepare_search_popup_lists_library_albums(
    chrome: tuple[QMainWindow, MainHeaderWidget],
) -> None:
    """Opening search on All Photos must still offer every album."""

    _window, header = chrome
    library_root = Path("/library")
    root = SimpleNamespace(path=library_root, title="Library", level=1)
    trip = SimpleNamespace(path=library_root / "Trip", title="Trip", level=2)
    library = SimpleNamespace(
        root=lambda: library_root,
        list_albums=lambda: [root],
        list_children=lambda node: [trip] if node.path == library_root else [],
    )
    coordinator = SimpleNamespace(
        _window=SimpleNamespace(ui=SimpleNamespace(main_header=header)),
        _context=SimpleNamespace(
            settings=SimpleNamespace(get=lambda key, default=None: default),
            library=library,
        ),
    )
    for name in (
        "_album_scope_path",
        "album_scope_options",
        "current_album_rel_path",
        "current_album_label",
    ):
        setattr(
            coordinator, name, MethodType(getattr(SearchCoordinator, name), coordinator)
        )
    coordinator._populate_popup_similar = lambda: None

    SearchCoordinator.prepare_search_popup(coordinator)

    popup = header._search_popup
    assert popup is not None
    combo = popup._scope_combo
    trip_index = combo.findData("Trip")
    assert trip_index >= 0
    assert combo.itemData(trip_index, _SCOPE_DEPTH_ROLE) == 1
