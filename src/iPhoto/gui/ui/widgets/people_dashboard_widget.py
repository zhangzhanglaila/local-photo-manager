"""Main People dashboard widget."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from ....i18n import tr
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from iPhoto.gui.services.pinned_items_service import PinnedItemsService
from iPhoto.people.records import PeopleGroupSummary, PersonSummary
from iPhoto.people.service import PeopleService

from . import dialogs
from .people_dashboard_board import GroupBoard, PeopleBoard
from .people_dashboard_cards import GroupCard, PeopleCard
from .people_dashboard_dialogs import GroupPeopleDialog, MergeConfirmDialog
from .people_dashboard_shared import (
    _widget_uses_dark_theme,
    configure_people_cover_cache,
)
from ...menus.core import MenuActionSpec, MenuContext, populate_menu
from ...menus.style import apply_menu_style
from ....utils.env import is_truthy


class _PeopleDashboardLoaderSignals(QObject):
    loaded = Signal(int, int, bool, object, object, int, object)


class _PeopleDashboardLoaderWorker(QRunnable):
    def __init__(
        self,
        *,
        generation: int,
        index_version: int,
        people_service: PeopleService,
        status_message: str | None,
        show_hidden_people: bool,
        signals: _PeopleDashboardLoaderSignals,
    ) -> None:
        super().__init__()
        self._generation = generation
        self._index_version = index_version
        self._people_service = people_service
        self._status_message = status_message
        self._show_hidden_people = bool(show_hidden_people)
        self._signals = signals

    def run(self) -> None:
        try:
            if self._people_service.library_root() is None:
                self._signals.loaded.emit(
                    self._generation,
                    self._index_version,
                    False,
                    [],
                    [],
                    0,
                    self._status_message,
                )
                return
            summaries, groups, pending = self._people_service.load_dashboard(
                include_hidden=self._show_hidden_people
            )
            self._signals.loaded.emit(
                self._generation,
                self._index_version,
                True,
                summaries,
                groups,
                pending,
                self._status_message,
            )
        except Exception:
            logging.getLogger(__name__).exception(
                "PeopleDashboardLoaderWorker failed"
            )
            self._signals.loaded.emit(
                self._generation,
                self._index_version,
                False,
                [],
                [],
                0,
                self._status_message,
            )


class PeopleDashboardWidget(QWidget):
    clusterActivated = Signal(str)  # noqa: N815
    groupActivated = Signal(str)  # noqa: N815

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = PeopleService()
        self._pinned_service: PinnedItemsService | None = None
        self._status_message: str | None = None
        self._summaries: list[PersonSummary] = []
        self._groups: list[PeopleGroupSummary] = []
        self._cards: dict[str, PeopleCard] = {}
        self._group_cards: dict[str, GroupCard] = {}
        self._load_generation = 0
        self._loading = False
        self._index_version = 0
        self._loaded_index_version = -1
        self._pending_index_refresh = False
        self._pending_card_population = False
        self._current_library_root: Path | None = None
        self._show_hidden_people = False
        self._pending_faces = 0
        self._load_signals = _PeopleDashboardLoaderSignals()
        self._load_signals.loaded.connect(self._on_load_completed)
        self._load_pool = QThreadPool.globalInstance()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(2000)
        self._refresh_timer.timeout.connect(self._flush_pending_refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)

        self._title = QLabel(tr("people.title"))
        self._title.setStyleSheet("color: #111111; font-size: 18px; font-weight: 700;")

        self._refresh_button = QToolButton()
        self._refresh_button.setText(tr("people.refresh"))
        self._refresh_button.setAutoRaise(True)
        self._refresh_button.setStyleSheet("""
            QToolButton {
                border: none;
                color: #356CB4;
                font-size: 15px;
                font-weight: 600;
                padding: 6px 10px;
            }
            """)
        self._refresh_button.clicked.connect(self.reload)

        header.addWidget(self._title)
        header.addStretch(1)
        header.addWidget(self._refresh_button)
        root.addLayout(header)

        self._message = QLabel()
        self._message.setWordWrap(True)
        self._message.setStyleSheet("color: #63739A; font-size: 13px;")
        root.addWidget(self._message)

        self._empty = QLabel()
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.setStyleSheet("""
            QLabel {
                padding: 32px;
                border: 1px dashed rgba(16, 24, 40, 0.14);
                border-radius: 24px;
                color: #667085;
                background: rgba(255, 255, 255, 0.72);
            }
            """)
        root.addWidget(self._empty)

        self._scroll = QScrollArea()
        self._scroll.setObjectName("PeopleScrollArea")
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("#PeopleScrollArea { background: transparent; border: none; }")
        self._scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_activity)
        self._scroll.hide()
        root.addWidget(self._scroll, 1)

        self._content = QWidget()
        self._content.setStyleSheet("background: transparent;")
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(22)

        self._groups_section = QWidget()
        self._groups_section.setStyleSheet("background: transparent;")
        groups_layout = QVBoxLayout(self._groups_section)
        groups_layout.setContentsMargins(0, 0, 0, 0)
        groups_layout.setSpacing(10)

        self._groups_title = QLabel(tr("people.groups"))
        self._groups_title.setStyleSheet("color: #111111; font-size: 18px; font-weight: 800;")
        groups_layout.addWidget(self._groups_title)

        self._groups_host = QWidget()
        self._groups_host.setStyleSheet("background: transparent;")
        self._groups_layout = QVBoxLayout(self._groups_host)
        self._groups_layout.setContentsMargins(0, 0, 0, 0)
        self._groups_layout.setSpacing(0)
        self._groups_board = GroupBoard()
        self._groups_board.orderChanged.connect(self._persist_group_order)
        self._groups_layout.addWidget(self._groups_board)
        groups_layout.addWidget(self._groups_host)
        self._content_layout.addWidget(self._groups_section)

        self._people_title = QLabel(tr("people.people_and_pets"))
        self._people_title.setStyleSheet("color: #111111; font-size: 18px; font-weight: 800;")
        self._content_layout.addWidget(self._people_title)

        self._board = PeopleBoard()
        self._board.mergeRequested.connect(self._merge_cluster_pair)
        self._board.orderChanged.connect(self._persist_cluster_order)
        # Dragging a card near the top/bottom edge scrolls the page, otherwise
        # a merge target outside the viewport can never be reached.
        self._board.set_scroll_area(self._scroll)
        self._content_layout.addWidget(self._board)
        self._content_layout.addStretch(1)
        self._scroll.setWidget(self._content)
        self._show_hidden_people = self._load_show_hidden_people_setting()
        self._apply_theme_styles()

    def set_people_service(self, service: PeopleService | None) -> None:
        self._service = service or PeopleService()
        self._current_library_root = self._service.library_root()
        configure_people_cover_cache(self._current_library_root)
        self.reload()

    def set_library_root(self, library_root: Path | None) -> None:
        """Track the library root used for cover caching.

        The people service itself is injected through :meth:set_people_service
        by the coordinator; a widget must not construct services on its own.
        """

        if self._current_library_root == library_root:
            return
        self._current_library_root = library_root
        configure_people_cover_cache(library_root)
        self.reload()

    def set_pinned_service(self, service: PinnedItemsService | None) -> None:
        self._pinned_service = service

    def set_show_hidden_people(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._show_hidden_people == enabled:
            return
        self._show_hidden_people = enabled
        self.reload(preserve_content=bool(self._summaries or self._groups))

    def build_cluster_query(self, person_id: str):
        return self._service.build_cluster_query(person_id)

    def build_group_query(self, group_id: str):
        return self._service.build_group_query(group_id)

    def prepare_for_hide(self) -> None:
        self._board.strip_shadows()
        self._groups_board.strip_shadows()

    def set_status_message(self, message: str | None) -> None:
        self._status_message = message or None
        self._update_status_labels()

    def retranslate(self) -> None:
        """Re-apply the current language to this page's static and state text."""

        self._title.setText(tr("people.title"))
        self._refresh_button.setText(tr("people.refresh"))
        self._groups_title.setText(tr("people.groups"))
        self._people_title.setText(tr("people.people_and_pets"))
        # Card captions are painted, not Qt labels, so they need a repaint to
        # pick up the new language (e.g. the "<count> photos" fallback).
        self._board.update()
        self._groups_board.update()

        if self._summaries:
            self._message.setText(tr("people.hint"))
            return
        if self._loading:
            self._message.setText(tr("people.loading"))
            self._empty.setText(tr("people.loading"))
            return
        if self._service.library_root() is None:
            self._message.setText(tr("people.bind_library"))
            self._empty.setText(tr("people.empty_unbound"))
            return
        if self._status_message:
            self._message.setText(self._status_message)
            self._empty.setText(self._status_message)
            return
        body = tr("people.scanning") if self._pending_faces > 0 else tr("people.empty")
        self._message.setText(body)
        self._empty.setText(body)

    def schedule_index_refresh(self) -> None:
        self._index_version += 1
        if not self.isVisible():
            self._pending_index_refresh = True
            return
        self._pending_index_refresh = True
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def reload(self, *, preserve_content: bool = False) -> None:
        self._load_generation += 1
        generation = self._load_generation
        index_version = self._index_version
        self._loading = True
        library_root = self._service.library_root()
        if library_root is None:
            self._loading = False
            self._loaded_index_version = index_version
            self._message.setText(tr("people.bind_library"))
            self._empty.setText(tr("people.empty_unbound"))
            self._empty.show()
            self._scroll.hide()
            return

        if not preserve_content or (not self._summaries and not self._groups):
            self._message.setText(tr("people.loading"))
            self._empty.setText(tr("people.loading"))
            self._empty.show()
            self._scroll.hide()

        worker = _PeopleDashboardLoaderWorker(
            generation=generation,
            index_version=index_version,
            people_service=self._service,
            status_message=self._status_message,
            show_hidden_people=self._show_hidden_people,
            signals=self._load_signals,
        )
        self._load_pool.start(worker)

    def _on_load_completed(
        self,
        generation: int,
        index_version: int,
        is_bound: bool,
        summaries: list[PersonSummary],
        groups: list[PeopleGroupSummary],
        pending: int,
        status_message: str | None,
    ) -> None:
        if generation != self._load_generation:
            return
        self._loading = False
        if not is_bound:
            self._loaded_index_version = index_version
            self._message.setText(tr("people.bind_library"))
            self._empty.setText(tr("people.empty_unbound"))
            self._empty.show()
            self._scroll.hide()
            return

        self._pending_faces = int(pending)
        next_summaries = list(summaries)
        next_groups = list(groups)
        cards_changed = next_summaries != self._summaries or next_groups != self._groups
        self._summaries = next_summaries
        self._groups = next_groups
        self._loaded_index_version = index_version
        self._pending_index_refresh = False
        status_text = status_message if status_message else self._status_message

        if self._summaries:
            self._message.setText(tr("people.hint"))
            self._empty.hide()
            self._scroll.show()
            if cards_changed:
                if self.isVisible():
                    self._populate_groups()
                    self._populate_cards()
                else:
                    self._pending_card_population = True
            return

        if status_text:
            body = status_text
        elif pending > 0:
            body = tr("people.scanning")
        else:
            body = tr("people.empty")
        self._message.setText(body)
        self._empty.setText(body)
        self._empty.show()
        self._scroll.hide()
        self._clear_group_cards()
        self._clear_cards()

        if self._loaded_index_version < self._index_version:
            self._schedule_visible_refresh()

    def _populate_groups(self) -> None:
        self._clear_group_cards()
        if not self._groups:
            self._groups_section.hide()
            return

        self._groups_section.show()
        cards: list[GroupCard] = []
        for index, summary in enumerate(self._groups):
            card = GroupCard(
                board=self._groups_board,
                summary=summary,
                seed_index=index,
            )
            card.activated.connect(self.groupActivated.emit)
            card.menuRequested.connect(self._show_group_menu)
            self._group_cards[summary.group_id] = card
            cards.append(card)
        self._groups_board.set_cards(cards)
        for card in cards:
            card.load_cover_artwork()
        self._groups_host.updateGeometry()

    def _populate_cards(self) -> None:
        cards: list[PeopleCard] = []
        for index, summary in enumerate(self._summaries):
            card = PeopleCard(
                board=self._board,
                summary=summary,
                seed_index=index,
            )
            card.activated.connect(self.clusterActivated.emit)
            card.menuRequested.connect(self._show_card_menu)
            self._cards[summary.person_id] = card
            cards.append(card)
        self._board.set_cards(cards)
        for card in cards:
            card.load_cover_artwork()

    def _on_scroll_activity(self) -> None:
        if self._pending_index_refresh and self.isVisible():
            self._schedule_visible_refresh()

    def _clear_cards(self) -> None:
        self._board.clear_cards()
        self._cards.clear()

    def _clear_group_cards(self) -> None:
        self._groups_board.clear_cards()
        self._group_cards.clear()

    def _summary_for_person(self, person_id: str) -> PersonSummary | None:
        return next((item for item in self._summaries if item.person_id == person_id), None)

    def _show_card_menu(self, person_id: str, global_pos) -> None:
        summary = self._summary_for_person(person_id)
        if summary is None:
            return

        menu = self._build_card_menu(summary)
        menu.exec(global_pos)

    def _show_group_menu(self, group_id: str, global_pos) -> None:
        summary = self._group_summary_for_group(group_id)
        if summary is None:
            return

        menu = self._build_group_menu(summary)
        menu.exec(global_pos)

    def _build_card_menu(self, summary: PersonSummary) -> QMenu:
        menu = QMenu(self)
        apply_menu_style(menu, self)
        merge_enabled = any(
            target.person_id != summary.person_id and target.is_hidden == summary.is_hidden
            for target in self._summaries
        )
        context = MenuContext(
            surface="people_dashboard",
            selection_kind="empty",
            entity_kind="person",
            entity_id=summary.person_id,
        )
        populate_menu(
            menu,
            context=context,
            action_specs=[
                MenuActionSpec(
                    action_id="rename_person",
                    label=tr("people.rename") if summary.name else tr("people.name_this_person"),
                    on_trigger=lambda _ctx: self._rename_person(summary),
                ),
                MenuActionSpec(
                    action_id="new_group",
                    label=tr("people.new_group"),
                    on_trigger=lambda _ctx: self._open_group_dialog(summary.person_id),
                ),
                MenuActionSpec(
                    action_id="toggle_hidden",
                    label=tr("people.unhide") if summary.is_hidden else tr("people.hide"),
                    on_trigger=lambda _ctx: self._toggle_person_hidden(summary),
                ),
                MenuActionSpec(
                    action_id="toggle_pin",
                    label=tr("people.unpin") if self._is_person_pinned(summary.person_id) else tr("people.pin"),
                    on_trigger=lambda _ctx: self._toggle_person_pin(summary),
                    is_enabled=lambda _ctx: self._pin_actions_available(),
                ),
                MenuActionSpec(
                    action_id="merge",
                    label=tr("people.merge_into"),
                    on_trigger=lambda _ctx: self._merge_person(summary),
                    is_enabled=lambda _ctx: merge_enabled,
                    separator_before=True,
                ),
            ],
            anchor=self,
        )
        return menu

    def _build_group_menu(self, summary: PeopleGroupSummary) -> QMenu:
        menu = QMenu(self)
        apply_menu_style(menu, self)
        context = MenuContext(
            surface="people_dashboard",
            selection_kind="empty",
            entity_kind="group",
            entity_id=summary.group_id,
        )
        populate_menu(
            menu,
            context=context,
            action_specs=[
                MenuActionSpec(
                    action_id="toggle_group_pin",
                    label=tr("people.unpin") if self._is_group_pinned(summary.group_id) else tr("people.pin"),
                    on_trigger=lambda _ctx: self._toggle_group_pin(summary),
                    is_enabled=lambda _ctx: self._pin_actions_available(),
                ),
                MenuActionSpec(
                    action_id="disband_group",
                    label=tr("people.disband_group"),
                    on_trigger=lambda _ctx: self._disband_group(summary),
                    separator_before=True,
                ),
            ],
            anchor=self,
        )
        return menu

    def _rename_person(self, summary: PersonSummary) -> None:
        from .input_dialog import prompt_text

        title = tr("people.rename_person") if summary.name else tr("people.name_this_person")
        text, accepted = prompt_text(
            self, title=title, label=tr("people.name_label"), text=summary.name or ""
        )
        if not accepted:
            return
        self._service.rename_cluster(summary.person_id, text.strip() or None)
        self.reload(preserve_content=bool(self._summaries))

    def _toggle_person_pin(self, summary: PersonSummary) -> None:
        if self._pinned_service is None:
            return
        library_root = self._service.library_root()
        if library_root is None:
            return
        if self._is_person_pinned(summary.person_id):
            self._pinned_service.unpin(
                kind="person",
                item_id=summary.person_id,
                library_root=library_root,
            )
            return

        block_reason = self._service.pin_block_reason(summary.person_id)
        if block_reason:
            dialogs.show_warning(self, tr("people.pin_hidden_blocked"))
            return

        label = str(summary.name or "").strip()
        renamed = False
        if not label:
            label = self._prompt_required_person_name(summary)
            if not label:
                return
            self._service.rename_cluster(summary.person_id, label)
            renamed = True

        self._pinned_service.pin_person(
            summary.person_id,
            label,
            library_root=library_root,
        )
        if renamed:
            self.reload(preserve_content=bool(self._summaries))

    def _toggle_person_hidden(self, summary: PersonSummary) -> None:
        next_hidden = not summary.is_hidden
        if next_hidden and not self._confirm_hide_person(summary):
            return
        changed = self._service.set_cluster_hidden(summary.person_id, next_hidden)
        if changed:
            self.reload(preserve_content=bool(self._summaries or self._groups))

    def _toggle_group_pin(self, summary: PeopleGroupSummary) -> None:
        if self._pinned_service is None:
            return
        library_root = self._service.library_root()
        if library_root is None:
            return
        if self._is_group_pinned(summary.group_id):
            self._pinned_service.unpin(
                kind="group",
                item_id=summary.group_id,
                library_root=library_root,
            )
            return

        label = str(summary.name or "").strip()
        if not label:
            label = self._pinned_service.next_group_label(
                library_root,
                template=tr("people.group_default_label"),
            )
        self._pinned_service.pin_group(
            summary.group_id,
            label,
            library_root=library_root,
        )

    def _disband_group(self, summary: PeopleGroupSummary) -> None:
        if self._is_group_pinned(summary.group_id):
            dialogs.show_warning(
                self,
                tr("people.unpin_group_first"),
            )
            return
        if not self._confirm_disband_group(summary):
            return
        if self._service.delete_group(summary.group_id):
            self.reload(preserve_content=bool(self._summaries or self._groups))

    def _merge_person(self, summary: PersonSummary) -> None:
        has_other_people = any(target.person_id != summary.person_id for target in self._summaries)
        choices = [
            target
            for target in self._summaries
            if target.person_id != summary.person_id and target.is_hidden == summary.is_hidden
        ]
        if not choices:
            if has_other_people:
                dialogs.show_information(
                    self,
                    tr("people.cannot_merge_hidden"),
                    title=tr("people.cannot_merge"),
                )
            return

        dialog = GroupPeopleDialog(
            choices,
            title_text=tr("people.merge_person"),
            prompt_text=tr("people.merge_to"),
            confirm_text=tr("people.select"),
            min_selection=1,
            max_selection=1,
            dark_mode=self._uses_dark_theme(),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected_ids = dialog.selected_person_ids()
        if not selected_ids:
            return
        self._confirm_merge(summary.person_id, selected_ids[0])

    def _open_group_dialog(self, initial_person_id: str) -> None:
        if len(self._summaries) < 2:
            return
        dialog = GroupPeopleDialog(
            self._summaries,
            initial_selected_ids=[initial_person_id],
            dark_mode=self._uses_dark_theme(),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        group = self._service.create_group(dialog.selected_person_ids())
        if group is not None:
            self.reload(preserve_content=bool(self._summaries))

    def _merge_cluster_pair(self, source_person_id: str, target_person_id: str) -> None:
        self._confirm_merge(source_person_id, target_person_id)

    def _confirm_merge(self, source_person_id: str, target_person_id: str) -> bool:
        if source_person_id == target_person_id:
            return False

        source = self._summary_for_person(source_person_id)
        target = self._summary_for_person(target_person_id)
        if source is None or target is None:
            return False
        if source.is_hidden != target.is_hidden:
            dialogs.show_information(
                self,
                tr("people.cannot_merge_hidden"),
                title=tr("people.cannot_merge"),
            )
            return False

        if not MergeConfirmDialog.confirm(2, self):
            return False

        merged = self._service.merge_clusters(source_person_id, target_person_id)
        if merged:
            self.reload(preserve_content=bool(self._summaries))
        return merged

    def _confirm_hide_person(self, summary: PersonSummary) -> bool:
        name = (summary.name or "").strip() or tr("people.unnamed")
        return MergeConfirmDialog.confirm_action(
            item_count=1,
            parent=self,
            title_text=tr("people.hide_person_title"),
            body_text=tr("people.hide_person_body", name=name),
            confirm_text=tr("people.hide_person_confirm"),
        )

    def _confirm_disband_group(self, summary: PeopleGroupSummary) -> bool:
        label = summary.name.strip() or tr("people.unnamed_group")
        return MergeConfirmDialog.confirm_action(
            item_count=max(2, len(summary.member_person_ids)),
            parent=self,
            title_text=tr("people.dissolve_group_title"),
            body_text=tr("people.dissolve_group_body", label=label),
            confirm_text=tr("people.dissolve_group_confirm"),
        )

    def _persist_cluster_order(self, ordered_person_ids: list[str]) -> None:
        current_ids = {summary.person_id for summary in self._summaries}
        filtered = [person_id for person_id in ordered_person_ids if person_id in current_ids]
        if len(filtered) != len(self._summaries):
            filtered.extend(
                summary.person_id
                for summary in self._summaries
                if summary.person_id not in set(filtered)
            )
        if filtered:
            self._service.set_cluster_order(filtered)

    def _persist_group_order(self, ordered_group_ids: list[str]) -> None:
        current_ids = {summary.group_id for summary in self._groups}
        filtered = [group_id for group_id in ordered_group_ids if group_id in current_ids]
        if len(filtered) != len(self._groups):
            filtered.extend(
                summary.group_id
                for summary in self._groups
                if summary.group_id not in set(filtered)
            )
        if filtered:
            self._service.set_group_order(filtered)

    def _group_summary_for_group(self, group_id: str) -> PeopleGroupSummary | None:
        return next((item for item in self._groups if item.group_id == group_id), None)

    def _is_person_pinned(self, person_id: str) -> bool:
        if self._pinned_service is None:
            return False
        return self._pinned_service.is_pinned(
            kind="person",
            item_id=person_id,
            library_root=self._service.library_root(),
        )

    def _is_group_pinned(self, group_id: str) -> bool:
        if self._pinned_service is None:
            return False
        return self._pinned_service.is_pinned(
            kind="group",
            item_id=group_id,
            library_root=self._service.library_root(),
        )

    def _pin_actions_available(self) -> bool:
        return self._pinned_service is not None and self._service.library_root() is not None

    def _prompt_required_person_name(self, summary: PersonSummary) -> str | None:
        from .input_dialog import prompt_text

        title = tr("people.name_this_person")
        text, accepted = prompt_text(
            self, title=title, label=tr("people.name_label"), text=summary.name or ""
        )
        if not accepted:
            return None
        normalized = text.strip()
        if normalized:
            return normalized
        dialogs.show_warning(self, tr("people.pin_requires_name"))
        return None

    def _update_status_labels(self) -> None:
        if self._summaries:
            if not self._loading:
                self._message.setText(tr("people.hint"))
            return
        if self._status_message:
            self._message.setText(self._status_message)
            self._empty.setText(self._status_message)
            return

    def _schedule_visible_refresh(self) -> None:
        if self._refresh_timer.isActive():
            return
        self._refresh_timer.start()

    def _flush_pending_refresh(self) -> None:
        if not self._pending_index_refresh:
            return
        if not self.isVisible():
            return
        if self._loading:
            self._schedule_visible_refresh()
            return
        self.reload(preserve_content=bool(self._summaries or self._groups))

    def _apply_theme_styles(self) -> None:
        dark_mode = self._uses_dark_theme()
        title_color = "#F5F5F7" if dark_mode else "#111111"
        section_color = "#F5F5F7" if dark_mode else "#111111"
        message_color = "#B7C2DD" if dark_mode else "#63739A"
        refresh_color = "#65A3FF" if dark_mode else "#356CB4"
        empty_text = "#C8D0E4" if dark_mode else "#667085"
        empty_border = "rgba(245, 245, 247, 0.16)" if dark_mode else "rgba(16, 24, 40, 0.14)"
        empty_bg = "rgba(255, 255, 255, 0.06)" if dark_mode else "rgba(255, 255, 255, 0.72)"

        self._title.setStyleSheet(f"color: {title_color}; font-size: 18px; font-weight: 700;")
        for label in (self._groups_title, self._people_title):
            label.setStyleSheet(f"color: {section_color}; font-size: 18px; font-weight: 800;")
        self._message.setStyleSheet(f"color: {message_color}; font-size: 13px;")
        self._refresh_button.setStyleSheet(f"""
            QToolButton {{
                border: none;
                color: {refresh_color};
                font-size: 15px;
                font-weight: 600;
                padding: 6px 10px;
            }}
            """)
        self._empty.setStyleSheet(f"""
            QLabel {{
                padding: 32px;
                border: 1px dashed {empty_border};
                border-radius: 24px;
                color: {empty_text};
                background: {empty_bg};
            }}
            """)

    def _uses_dark_theme(self) -> bool:
        window = self.window()
        coordinator = getattr(window, "coordinator", None)
        context = getattr(coordinator, "_context", None)
        theme_manager = getattr(context, "theme", None)
        if theme_manager is not None and hasattr(theme_manager, "get_effective_theme_mode"):
            return theme_manager.get_effective_theme_mode() == "dark"

        settings = getattr(context, "settings", None)
        if settings is not None and hasattr(settings, "get"):
            theme_setting = settings.get("ui.theme", "system")
            if theme_setting == "dark":
                return True
            if theme_setting == "light":
                return False

        app = QGuiApplication.instance()
        if app is not None and app.styleHints().colorScheme() == Qt.ColorScheme.Dark:
            return True
        return _widget_uses_dark_theme(self)

    def _load_show_hidden_people_setting(self) -> bool:
        window = self.window()
        coordinator = getattr(window, "coordinator", None)
        context = getattr(coordinator, "_context", None)
        settings = getattr(context, "settings", None)
        if settings is None or not hasattr(settings, "get"):
            return False
        return is_truthy(settings.get("ui.show_hidden_people", False))

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if hasattr(self, "_people_title"):
            self._apply_theme_styles()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._pending_card_population:
            self._pending_card_population = False
            self._populate_groups()
            self._populate_cards()
            # Defer a second position update so that boards recalculate after
            # the widget has been fully laid out by Qt's event loop.  Without
            # this, cards positioned during initial population may use a stale
            # width from before the view-switch resize.
            QTimer.singleShot(0, self._board.update_positions)
            QTimer.singleShot(0, self._groups_board.update_positions)
        if self._pending_index_refresh or self._loaded_index_version < self._index_version:
            self._schedule_visible_refresh()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._refresh_timer.stop()
