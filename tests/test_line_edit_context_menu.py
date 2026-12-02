"""The search box's right-click menu must use the app's themed menu surface.

Qt builds the ``QLineEdit`` edit menu itself and pops it up without the
application's menu stylesheet; with the header's palette that menu painted as a
black rectangle (measured: mean lightness 9/255 instead of 237/255). The widgets
now route the event through :func:`show_standard_context_menu`.
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="widgets need Qt")

from PySide6.QtCore import QEvent, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QContextMenuEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from iPhoto.gui.ui.widgets import line_edit_menu  # noqa: E402


def _context_menu_event() -> QContextMenuEvent:
    return QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        QPoint(4, 4),
        QPoint(40, 40),
    )


def test_search_input_routes_right_click_through_themed_menu(qapp, monkeypatch) -> None:
    from iPhoto.gui.ui.widgets.main_header import SearchInput

    calls: list[tuple] = []
    monkeypatch.setattr(
        "iPhoto.gui.ui.widgets.main_header.show_standard_context_menu",
        lambda edit, pos=None: calls.append((edit, pos)),
    )

    field = SearchInput()
    QApplication.sendEvent(field, _context_menu_event())

    assert len(calls) == 1
    assert calls[0][0] is field
    assert calls[0][1] == QPoint(40, 40)


def test_right_click_no_longer_opens_the_suggestion_dropdown(qapp) -> None:
    from iPhoto.gui.ui.widgets.main_header import SearchInput

    field = SearchInput()
    opened: list[bool] = []
    field.popup_requested.connect(lambda: opened.append(True))

    for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
        event = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPoint(5, 5),
            button,
            button,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(field, event)

    assert opened == [True], "the dropdown belongs to the left button only"


def test_themed_menu_applies_the_shared_style(qapp, monkeypatch) -> None:
    """The helper must style the menu it shows, not just create it."""

    applied: list[tuple] = []
    monkeypatch.setattr(
        line_edit_menu,
        "_themed_menu_style",
        lambda menu, anchor: applied.append((menu, anchor)),
    )
    # exec() would block the test run; popup() has the same styling effect.
    monkeypatch.setattr(
        line_edit_menu.QLineEdit,
        "createStandardContextMenu",
        lambda self: _Menu(),
        raising=False,
    )

    class _Menu:
        def setAttribute(self, *_args):
            pass

        def exec(self, *_args):
            return None

    edit = QLineEdit()
    line_edit_menu.show_standard_context_menu(edit)

    assert len(applied) == 1
    assert applied[0][1] is edit


def test_themed_line_edit_handles_the_context_menu_event(qapp, monkeypatch) -> None:
    calls: list[QLineEdit] = []
    monkeypatch.setattr(
        line_edit_menu,
        "show_standard_context_menu",
        lambda edit, pos=None: calls.append(edit),
    )

    edit = line_edit_menu.ThemedLineEdit()
    QApplication.sendEvent(edit, _context_menu_event())

    assert calls == [edit]
