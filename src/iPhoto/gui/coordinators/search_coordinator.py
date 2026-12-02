"""Semantic-search flow: sidebar entry, loading panel, results and history.

The search state machine used to live inside ``MainCoordinator``: 400 lines of
thread lifecycle, panel switching, history persistence and popup thumbnails in
the same object that also wires menus and the gallery. It only needs the window,
the gallery view model/store, the view router, the status bar and the thumbnail
service, so it now owns that state itself and ``MainCoordinator`` merely creates
it and connects its signals.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, QSize
from PySide6.QtGui import QAction

from iPhoto.application.dtos import ScanStatus
from iPhoto.gui.services.search_thread import (
    SearchProgress,
    SearchStage,
    SearchThread,
)
from iPhoto.i18n import tr

#: Search workers that were still running when the app shut down. Keeping them
#: referenced prevents a live QThread from being destroyed during teardown.
_ORPHANED_SEARCH_THREADS: list = []


class SearchCoordinator(QObject):
    """Owns semantic-search requests and the UI state that mirrors them."""

    def __init__(
        self,
        window,
        context,
        *,
        gallery_vm,
        gallery_store,
        view_router,
        status_bar,
        thumbnail_service,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._window = window
        self._context = context
        self._gallery_vm = gallery_vm
        self._gallery_store = gallery_store
        self._view_router = view_router
        self._status_bar = status_bar
        self._thumbnail_service = thumbnail_service
        self._logger = logging.getLogger(__name__)

        # Active semantic search: query, results, completion state and a serial so
        # a superseded search cannot overwrite the newer one.
        self._search_state: dict | None = None
        self._search_serial = 0
        # Running search threads. The previous one must stay referenced until it
        # finishes: replacing the only reference destroyed a live QThread.
        self._search_threads: list = []
        self._search_thread = None
        self._popup_similar_paths: dict[Path, str] = {}

    # -- lifecycle -----------------------------------------------------------
    def shutdown(self) -> None:
        """Stop search workers before their Qt parents are torn down."""

        for thread in list(self._search_threads):
            if thread.isRunning():
                thread.requestInterruption()
                thread.wait(3000)
            if thread.isRunning():
                _ORPHANED_SEARCH_THREADS.append(thread)
        self._search_threads.clear()

    # -- helpers -------------------------------------------------------------
    def _active_session(self):
        return getattr(self._context, "library_session", None)

    def _active_search_spec(self):
        """Search model currently selected, as recorded by bootstrap."""

        return self._context.model_selection.spec("search")

    # -- history and popup ---------------------------------------------------
    def record_search_history(self, query: str) -> None:
        """Remember the query so the search dropdown can offer it again."""

        text = (query or "").strip()
        if not text:
            return
        try:
            history = list(self._context.settings.get("agent.search_history", []) or [])
        except Exception:
            history = []
        history = [text] + [item for item in history if item != text]
        self._context.settings.set("agent.search_history", history[:10])

    def clear_search_history(self) -> None:
        self._context.settings.set("agent.search_history", [])
        self._window.ui.main_header.set_search_history([])

    def _view_section(self) -> str | None:
        """Name of the gallery section currently displayed, when known."""

        gallery_vm = getattr(self, "_gallery_vm", None)
        section = getattr(gallery_vm, "current_section", None)
        return getattr(section, "value", None)

    def current_album_rel_path(self) -> str | None:
        """Library-relative path of the album being viewed, if any.

        A results page sets ``active_root`` to the library root, so deriving the
        scope from that alone made the second album-scoped search fall back to
        the whole library. While the results of an album-scoped search are on
        screen, that album remains the scope.
        """

        state = getattr(self, "_search_state", None)
        if (
            isinstance(state, dict)
            and state.get("scope") == "album"
            and self._view_section() == "search_results"
        ):
            saved = state.get("scope_album_path")
            if saved:
                return str(saved)

        root = self._context.library.root()
        gallery_vm = getattr(self, "_gallery_vm", None)
        active = getattr(gallery_vm, "active_root", None)
        active_path = getattr(active, "value", active)
        if root is None or active_path is None:
            return None
        try:
            resolved = Path(active_path).resolve()
            root_resolved = Path(root).resolve()
        except OSError:
            return None
        try:
            relative = resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            # A second library root keeps absolute paths in the index.
            return self._registered_album_path(resolved)
        return None if relative in ("", ".") else relative

    def _registered_album_path(self, resolved: Path) -> str | None:
        """Return the absolute album path when *resolved* is a registered root.

        Trash and workspace directories sit outside the library root too, but
        they are not albums and must not appear as a search scope.
        """

        roots = getattr(self._context.library, "roots", None)
        if not callable(roots):
            return None
        try:
            candidates = list(roots())
        except (OSError, RuntimeError, TypeError):
            return None
        for candidate in candidates:
            try:
                candidate_root = Path(candidate).resolve()
            except OSError:
                continue
            if resolved == candidate_root or candidate_root in resolved.parents:
                return resolved.as_posix()
        return None

    def _album_scope_path(self, path: object) -> str | None:
        """Return the index path for a sidebar album node."""

        if path is None:
            return None
        root = self._context.library.root()
        if root is None:
            return None
        try:
            resolved = Path(path).resolve()
            root_resolved = Path(root).resolve()
        except OSError:
            return None
        if resolved == root_resolved:
            # The main library root is "all photos", not a scope entry.
            return None
        try:
            return resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            return resolved.as_posix()

    def album_scope_options(self) -> list[tuple[str | None, str, int]]:
        """Return ``(path, title, depth)`` for every album in the library tree.

        ``path`` is ``None`` for a library root that only groups its children in
        the sidebar; it is rendered as a non-selectable group row.
        """

        library = self._context.library
        list_albums = getattr(library, "list_albums", None)
        list_children = getattr(library, "list_children", None)
        if not callable(list_albums) or not callable(list_children):
            return []

        options: list[tuple[str | None, str, int]] = []
        seen: set[str] = set()

        def walk(node, depth: int) -> None:
            path = self._album_scope_path(getattr(node, "path", None))
            if path is None:
                # The root of the primary library is the group row that owns the
                # date albums, exactly as it does in the sidebar tree. It is not
                # itself a scope: "全部照片" already covers the whole library.
                title = str(getattr(node, "title", "") or "")
                options.append((None, title, depth))
                for child in list_children(node):
                    walk(child, depth + 1)
                return
            if path in seen:
                return
            seen.add(path)
            title = str(getattr(node, "title", "") or Path(path).name)
            options.append((path, title, depth))
            for child in list_children(node):
                walk(child, depth + 1)

        for node in list_albums():
            walk(node, 0)
        return options

    def current_album_label(self) -> str | None:
        relative = self.current_album_rel_path()
        return Path(relative).name if relative else None

    def result_scope_label(self) -> str | None:
        """Album name shown next to the result count, if the search was scoped."""

        state = self._search_state
        if isinstance(state, dict) and state.get("scope") == "album":
            return state.get("scope_album_label")
        return None

    def prepare_search_popup(self) -> None:
        """Fill the dropdown with history, scope and visual shortcuts."""

        header = self._window.ui.main_header
        try:
            history = list(self._context.settings.get("agent.search_history", []) or [])
        except Exception:
            history = []
        header.set_search_history(history[:10])
        header.set_album_options(
            self.album_scope_options(),
            self.current_album_rel_path(),
            self.current_album_label(),
        )
        self._populate_popup_similar()

    def _populate_popup_similar(self) -> None:
        """Offer a few thumbnails from the current view for "find similar"."""

        header = self._window.ui.main_header
        size = QSize(72, 72)
        self._popup_similar_paths = {}
        items: list[tuple[str, object]] = []

        store = self._gallery_store
        try:
            count = min(8, store.count())
        except Exception:
            count = 0

        for row in range(count):
            try:
                asset = store.asset_at(row)
            except Exception:
                asset = None
            if asset is None or asset.abs_path is None:
                continue
            asset_id = str(getattr(asset, "id", "") or "")
            if not asset_id:
                continue
            path = Path(asset.abs_path)
            self._popup_similar_paths[path] = asset_id
            pixmap = self._thumbnail_service.get_thumbnail(path, size)
            if pixmap is not None:
                items.append((asset_id, pixmap))

        header.set_similar_photos(items)

    def on_popup_thumbnail_ready(self, path: Path) -> None:
        """Fill a suggested thumbnail as soon as the cache produces it."""

        target = Path(path)
        asset_id = self._popup_similar_paths.get(target)
        if not asset_id:
            return
        header = self._window.ui.main_header
        popup = getattr(header, "_search_popup", None)
        if popup is None or not popup.isVisible():
            return
        pixmap = self._thumbnail_service.get_thumbnail(target, QSize(72, 72))
        if pixmap is not None:
            header.add_similar_photo(asset_id, pixmap)

    def handle_similar_search(self, asset_id: str) -> None:
        """Search for photos that look like *asset_id*."""

        self.handle_search_requested(
            tr("search.similar_query"), "all", similar_to=asset_id
        )

    # -- scan status ---------------------------------------------------------
    def on_ocr_scan_status(self, status: object) -> None:
        """Surface the OCR backfill in the status bar.

        Skipped while the user is looking at search results so the result count
        is not replaced by background-scan chatter. The scan layer sends a
        :class:`ScanStatus` key instead of a finished sentence, so "this is the
        last message" comes from the payload rather than from searching the text
        for a word like ``完成`` (which broke as soon as the UI was translated).
        """

        if not isinstance(status, ScanStatus) or not status.key:
            return
        if self.is_search_page_visible():
            return
        message = tr(status.key, **dict(status.params))
        if status.completed:
            self._status_bar.show_message(message, 5000)
        else:
            self._status_bar.show_message(message)

    # -- search request ------------------------------------------------------
    def handle_search_requested(
        self,
        query: str,
        scope: str = "all",
        album_path: str | None = None,
        *,
        similar_to: str | None = None,
    ) -> None:
        """Handle semantic search request from the search input.

        *album_path* is the picker's explicit album choice. When it is empty the
        old "current album" behaviour resolves the album from the open view.
        """

        # Resolve the album once, before the duplicate check and before the
        # worker starts: the current view can change while the search runs.
        requested = Path(str(album_path)).as_posix() if album_path else None
        if scope == "album":
            scope_album_path = requested or self.current_album_rel_path()
        else:
            scope_album_path = None
        if scope == "album" and not scope_album_path:
            scope = "all"
        scope_album_label = (
            Path(scope_album_path).name if scope_album_path else None
        )
        self._logger.info(
            "Search requested: %s (scope=%s, album=%s)",
            query,
            scope,
            scope_album_path,
        )

        state = self._search_state
        if (
            state is not None
            and not state.get("done")
            and state.get("query") == query
            and state.get("similar_to") == similar_to
            and state.get("scope") == scope
            and state.get("scope_album_path") == scope_album_path
        ):
            # Same query is already searching (e.g. Enter pressed twice): show the
            # panel again instead of spawning a second worker that loads the model
            # in parallel.
            self._view_router.show_gallery()
            self.show_search_loading(query)
            return

        if similar_to is None:
            self.record_search_history(query)

        self._search_serial += 1
        serial = self._search_serial
        self._search_state = {
            "query": query,
            "results": [],
            "done": False,
            "error": "",
            "serial": serial,
            "scope": scope,
            "scope_album_path": scope_album_path,
            "scope_album_label": scope_album_label,
            "similar_to": similar_to,
        }
        # A dedicated sidebar entry keeps the search reachable while it loads, so
        # the user can browse other views instead of waiting on the loading panel.
        self._window.ui.sidebar.set_search_state(query, loading=True)

        # Switch to gallery view
        self._view_router.show_gallery()

        # Show loading
        self.show_search_loading(query)

        # Run search in background thread
        from PySide6.QtCore import QTimer

        # Get paths before starting thread
        from iPhoto.agent.services import search_models

        library_root = Path(self._context.library.root())
        model_dir = search_models.model_dir(self._active_search_spec())
        # Reuse the session's embedding service: it is warmed before the face scan
        # starts, so rebuilding a service here would reload the weights on every
        # single search.
        library_session = self._active_session()

        def on_finished(results, error):
            QTimer.singleShot(
                0, lambda: self.finish_search(serial, results, error, query)
            )

        def on_progress(progress):
            QTimer.singleShot(
                0,
                lambda: self.update_search_progress(serial, progress),
            )

        thread = SearchThread(
            query,
            model_dir,
            library_root,
            self._active_search_spec(),
            library_session=library_session,
            precision=self.search_precision(),
            scope_album_path=scope_album_path,
            similar_to=similar_to,
        )
        thread.finished.connect(on_finished)
        thread.progress.connect(on_progress)
        thread.finished.connect(lambda *_: self.retire_search_thread(thread))
        self._search_thread = thread
        self._search_threads.append(thread)
        thread.start()

    def retire_search_thread(self, thread) -> None:
        """Release a finished search worker without destroying a running one."""

        thread.wait(1000)
        try:
            self._search_threads.remove(thread)
        except ValueError:
            pass
        if self._search_thread is thread:
            self._search_thread = None
        thread.deleteLater()

    # -- results rendering ---------------------------------------------------
    def display_search_results_raw(self, results: list, query: str) -> None:
        """Display search results."""
        ui = self._window.ui
        # Search results live in the grid; make sure it is the view the page
        # returns to, even when the search was started from the Home view.
        ui.gallery_page.show_grid()
        ui.gallery_page.hide_loading()
        scope_label = self.result_scope_label()
        if not results:
            # Order matters: paint the "no matches" state first so a failure in
            # the model update cannot leave the previous search's photos visible.
            ui.gallery_page.show_search_results_header(query, 0, scope_label)
            ui.gallery_page.show_search_empty(query)
            try:
                self._gallery_vm.show_search_results([])
            except Exception:
                self._logger.debug("could not clear search results", exc_info=True)
            self._status_bar.show_message(tr("search.empty.title", query=query))
            return

        # Show search results header with back button
        total_count = len(results)
        ui.gallery_page.show_search_results_header(query, total_count, scope_label)
        asset_ids = [r["asset_id"] for r in results]
        # The worker already ordered the list by relevance; keep it.
        self._gallery_vm.show_search_results(asset_ids, preserve_order=True)

        # Scroll to top
        ui.grid_view.scrollToTop()
        self._status_bar.show_message(
            tr("search.results.found", count=total_count, query=query)
        )

    def finish_search(self, serial: int, results, error: str, query: str) -> None:
        """Complete a search and decide whether to show or announce the results."""

        state = self._search_state
        if (
            state is None
            or state.get("serial") != serial
            or state.get("query") != query
        ):
            return  # superseded by a newer search

        state["done"] = True
        state["error"] = error or ""
        state["results"] = list(results or [])

        sidebar = self._window.ui.sidebar
        if error:
            sidebar.set_search_state(query, failed=True)
        else:
            sidebar.set_search_state(query, count=len(state["results"]))

        if self.is_search_page_visible():
            if error:
                self.display_search_error(error)
            else:
                self.display_search_results_raw(state["results"], query)
            return

        # The user navigated away while the search was running: keep the result
        # available in the sidebar and announce it instead of switching views.
        toast = getattr(self._window.ui, "notification_toast", None)
        if error:
            self._status_bar.show_message(f"搜索失败：{error}", 8000)
        elif state["results"]:
            self._status_bar.show_message(
                f"搜索完成：找到 {len(state['results'])} 张，"
                f"点击左侧「搜索：{query}」查看",
                10000,
            )
            if toast is not None:
                toast.show_toast(f"搜索完成 · {len(state['results'])} 张")
        else:
            self._status_bar.show_message(tr("search.results.none", query=query), 8000)
            if toast is not None:
                toast.show_toast("搜索完成 · 0 张")

    def handle_search_entry_selected(self) -> None:
        """Open the active search (loading panel or its results) from the sidebar."""

        state = self._search_state
        if state is None:
            return
        # The search panel and its results belong to the grid view; leaving Home
        # as the page's base view would hide them once loading finishes.
        page = getattr(self._window.ui, "gallery_page", None)
        if page is not None and hasattr(page, "show_grid"):
            page.show_grid()
        self._view_router.show_gallery()
        if not state.get("done"):
            self.show_search_loading(state["query"])
            return
        error = state.get("error") or ""
        if error:
            self.display_search_error(error)
            return
        self.display_search_results_raw(state.get("results") or [], state["query"])

    def is_search_page_visible(self) -> bool:
        """Return whether the gallery is currently showing the search panel."""

        page = getattr(self._window.ui, "gallery_page", None)
        stack = getattr(page, "_stack", None)
        loading = getattr(page, "_loading_widget", None)
        return (
            stack is not None
            and loading is not None
            and stack.currentWidget() is loading
        )

    def show_search_loading(
        self, query: str, sub_message: str = None, show_continue: bool = False
    ) -> None:
        """Show loading state in the grid view area."""
        self._window.ui.gallery_page.show_search_loading(query)

    def update_search_progress(self, serial: int, progress: SearchProgress) -> None:
        """Update search progress in the UI.

        The worker reports which stage it is in; the panel used to guess it from the
        message text, which broke as soon as the copy was translated.
        """

        state = self._search_state
        if state is None or state.get("serial") != serial:
            return
        if not self.is_search_page_visible():
            # The user navigated away; do not pull them back into the search panel.
            return
        page = self._window.ui.gallery_page
        if progress.stage in (SearchStage.MODEL, SearchStage.INDEX):
            page.show_model_loading()
        else:
            page.show_search_loading(progress.message)

    def display_search_results(self, results: list, query: str = "") -> None:
        """Display search results in the grid view."""
        ui = self._window.ui
        ui.gallery_page.hide_loading()
        if not results:
            self._status_bar.show_message(
                tr("search.results.none_short", query=query)
            )
            return

        asset_ids = [r.asset_id for r in results]
        self._gallery_vm.show_search_results(asset_ids, preserve_order=True)
        self._status_bar.show_message(
            tr("search.results.found", count=len(results), query=query)
        )

    def display_search_error(self, error: str) -> None:
        """Display search error in the grid view."""
        ui = self._window.ui
        ui.gallery_page.show_error(tr("search.error.title"), error)
        self._status_bar.show_message(
            tr("search.error.status", message=error), 10000
        )

    def on_search_back(self) -> None:
        """Handle back button click during search."""
        state = self._search_state
        scope_album_path = (
            state.get("scope_album_path")
            if isinstance(state, dict) and state.get("scope") == "album"
            else None
        )
        # Hide search results header
        ui = self._window.ui
        self._search_state = None
        ui.sidebar.clear_search()
        ui.gallery_page.hide_search_results_header()
        # An album-scoped search belongs to that album; returning to "all photos"
        # would drop the context the scope was chosen in.
        root = self._context.library.root()
        if scope_album_path and root is not None:
            self._gallery_vm.open_album(Path(root) / str(scope_album_path))
            self._status_bar.show_message("")
            return
        # Return to normal gallery view
        self._gallery_vm.open_all_photos()
        self._status_bar.show_message("")

    # -- precision -----------------------------------------------------------
    def search_precision(self) -> str:
        """Return the configured search precision tier."""

        value = self._context.settings.get("agent.search_precision", "balanced")
        return value if value in {"strict", "balanced", "loose"} else "balanced"

    def handle_search_precision_changed(self, action: QAction) -> None:
        """Persist the precision tier picked from the settings menu."""

        tier = action.data()
        if tier in {"strict", "balanced", "loose"}:
            self._context.settings.set("agent.search_precision", tier)


__all__ = ["SearchCoordinator"]
