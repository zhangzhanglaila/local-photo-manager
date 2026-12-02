"""Themed replacement for the edit menu ``QLineEdit`` raises on right-click.

Qt builds that menu itself and pops it up without the application's menu styling.
On this style a menu with no stylesheet and a dark inherited palette paints as an
unpainted (black) rectangle — the search box showed exactly that on right-click —
so the edit menu has to go through the same :func:`apply_menu_style` call as every
menu the application builds itself.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QLineEdit


def _themed_menu_style(menu, anchor) -> None:
    """Apply the shared popup styling.

    Imported here on purpose: ``iPhoto.gui.menus`` eagerly builds the sidebar
    context menu, which pulls the library runtime into every widget that imports
    this helper.
    """

    from ...menus.style import apply_menu_style

    apply_menu_style(menu, anchor)


def show_standard_context_menu(
    edit: QLineEdit, global_pos: Optional[QPoint] = None
) -> None:
    """Show *edit*'s undo/cut/copy menu with the application's menu styling."""

    menu = edit.createStandardContextMenu()
    if menu is None:  # pragma: no cover - Qt always builds one
        return
    _themed_menu_style(menu, edit)
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    menu.exec(
        global_pos if global_pos is not None else edit.mapToGlobal(edit.rect().center())
    )


class ThemedLineEdit(QLineEdit):
    """A ``QLineEdit`` whose right-click menu follows the application theme.

    Qt raises the standard edit menu from C++, so subclasses have to take the
    context-menu event over; plain ``QLineEdit`` instances are affected by the
    same bug, which is why this class exists instead of a per-widget hook.
    """

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        show_standard_context_menu(self, event.globalPos())
        event.accept()


__all__ = ["ThemedLineEdit", "show_standard_context_menu"]
