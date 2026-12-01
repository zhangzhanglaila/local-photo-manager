"""Own the AI-index lifecycle: model download, index builds, model switching.

These ten methods used to live in ``MainCoordinator``, where they read eight of
its attributes (context, window, gallery view model, status bar, logger, the
active search spec, the status presenter, the open session). Nothing here is on
the gallery hot path: it runs when a model has to be fetched, when the semantic
index is (re)built, or when the user switches models.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal, Slot

from iPhoto.i18n import tr
from iPhoto.gui.services import embedding_bootstrap
from iPhoto.gui.services.ai_index_status import (
    AiIndexStatus,
    AiIndexStatusPresenter,
)
from iPhoto.gui.services.embedding_bootstrap import (
    EmbeddingIndexWorker,
    EmbeddingInitWorker,
    IndexRunRelay,
    SearchModelDownloadWorker,
)
from iPhoto.gui.services.search_thread import clear_search_embedding_cache

_LOGGER = logging.getLogger(__name__)

#: AI scans that own a row in the background-task popup.
_AI_FEATURES = ("face", "ocr")

_AI_TASK_TITLES = {
    "face": "status.task.face",
    "ocr": "status.task.ocr",
}

_AI_WAIT_DETAILS = {
    "face": "status.tasks_waiting_for_face",
    "ocr": "status.tasks_waiting_for_ocr",
}


class AiIndexCoordinator(QObject):
    """Drive model downloads and index builds, and report them to the user."""

    #: Status-bar message, queued from any thread onto the GUI thread.
    statusMessage = Signal(str, int)  # noqa: N815
    #: A model download finished; the index build must start on the GUI thread
    #: so the relay it reports through is created there.
    modelDownloaded = Signal()  # noqa: N815

    def __init__(
        self,
        *,
        context,
        window,
        gallery_vm,
        status_bar,
        session_getter: Callable[[], object | None],
        library_root_getter: Callable[[], object | None],
    ) -> None:
        super().__init__()
        self._context = context
        self._window = window
        self._gallery_vm = gallery_vm
        self._status_bar = status_bar
        self._session_getter = session_getter
        self._library_root_getter = library_root_getter
        self._presenter: AiIndexStatusPresenter | None = None
        self._bootstrap_started = False
        #: Relay for the run in flight. Kept referenced for as long as the run is
        #: alive so its Python wrapper (and therefore its connections) survives.
        self._index_relay: IndexRunRelay | None = None
        self.statusMessage.connect(self._show_status_now)
        self.modelDownloaded.connect(self.start_generation_silent)
        self._bind_ai_scan_signals()

    # ---------------------------------------------------------------- helpers

    def _bind_ai_scan_signals(self) -> None:
        """Mirror the library's AI-scan lifecycle into the task registry.

        The scan layer emits sentences for the status bar; these signals carry
        counts, which is what lets the right-hand task entry show a real
        percentage and stop showing a finished scan as "in progress".
        """

        library = getattr(self._context, "library", None)
        if library is None:
            return
        started = getattr(library, "aiScanStarted", None)
        if started is not None:
            started.connect(self._on_ai_scan_started)
        progress = getattr(library, "aiScanProgress", None)
        if progress is not None:
            progress.connect(self._on_ai_scan_progress)
        finished = getattr(library, "aiScanFinished", None)
        if finished is not None:
            finished.connect(self._on_ai_scan_finished)
        cancelled = getattr(library, "aiScanCancelled", None)
        if cancelled is not None:
            cancelled.connect(self._on_ai_scan_cancelled)

    def _ai_title(self, feature: str) -> str:
        return tr(_AI_TASK_TITLES.get(feature, "status.task.face"))

    def _on_ai_scan_started(self, feature: str) -> None:
        tasks = self._context.background_tasks
        _LOGGER.info("AI task start: %s", feature)
        tasks.start(
            feature,
            self._ai_title(feature),
            detail=tr("status.tasks_waiting"),
            title_key=_AI_TASK_TITLES.get(feature),
            detail_key="status.tasks_waiting",
        )
        setter = getattr(tasks, "set_state", None)
        if callable(setter):
            # Both AI workers are queued at once, but the scan gate lets only
            # one run. The other shows "waiting" until its first progress tick.
            setter(feature, "waiting")

    def _on_ai_scan_progress(self, feature: str, done: int, total: int) -> None:
        tasks = self._context.background_tasks
        tasks.update(feature, done=done, total=total)
        setter = getattr(tasks, "set_state", None)
        if not callable(setter):
            return
        setter(feature, "running", detail="")
        get_task = getattr(tasks, "task", None)
        if not callable(get_task):
            return
        for other in _AI_FEATURES:
            if other == feature:
                continue
            other_task = get_task(other)
            if other_task is not None and other_task.running:
                setter(
                    other,
                    "waiting",
                    detail=tr(_AI_WAIT_DETAILS.get(feature, "status.tasks_waiting")),
                    detail_key=_AI_WAIT_DETAILS.get(feature, "status.tasks_waiting"),
                )

    def _on_ai_scan_finished(self, feature: str, failed: bool) -> None:
        _LOGGER.info("AI task finish: %s failed=%s", feature, failed)
        self._context.background_tasks.finish(feature, failed=bool(failed))

    def _on_ai_scan_cancelled(self, feature: str) -> None:
        _LOGGER.info("AI task cancelled: %s", feature)
        discard = getattr(self._context.background_tasks, "discard", None)
        if callable(discard):
            discard(feature)
        else:  # pragma: no cover - only very small test doubles
            self._context.background_tasks.finish(feature)

    def session(self):
        """The open library session, when there is one."""

        return self._session_getter()

    def search_spec(self):
        """The search model currently selected."""

        return self._context.model_selection.spec("search")

    @property
    def presenter(self) -> AiIndexStatusPresenter:
        """Progress presenter for the interactive (first-search) path."""

        if self._presenter is None:
            self._presenter = AiIndexStatusPresenter(
                self._window.ui.gallery_page, self._status_bar
            )
        return self._presenter

    def show_status(self, message: str, timeout_ms: int = 5000) -> None:
        """Show *message* in the status bar, from any thread."""

        self.statusMessage.emit(str(message), int(timeout_ms))

    @Slot(str, int)
    def _show_status_now(self, message: str, timeout_ms: int) -> None:
        self._status_bar.show_message(message, timeout_ms)

    # ------------------------------------------------------------- index state

    def _begin_index_run(self, *, interactive: bool) -> IndexRunRelay:
        """Create the relay one index run reports through.

        The worker runnables are deleted as soon as their ``run()`` returns, so
        they cannot own the connections that feed the status bar. The relay lives
        in the coordinator's thread and survives the worker; its slots therefore
        run on the GUI thread even though the signals are emitted from a pool
        thread.
        """

        relay = IndexRunRelay(self)
        relay.progress.connect(self._on_index_progress)
        relay.finished.connect(self._on_index_finished)
        relay.up_to_date.connect(self._on_index_up_to_date)
        relay.failed.connect(self._on_index_failure)
        if interactive:
            relay.report.connect(self._on_index_report)
        self._index_relay = relay
        return relay

    def _on_index_progress(self, done: int, total: int, detail: str) -> None:
        tasks = self._context.background_tasks
        task = tasks.task("index")
        if task is None or not task.running:
            # A finished row lingers in the popup for a few seconds; a new run
            # must replace it instead of updating a row nobody considers active.
            tasks.start(
                "index",
                tr("status.task.index"),
                title_key="status.task.index",
            )
        tasks.update("index", done=int(done), total=int(total))
        self._context.search_index_status.set_indexing(
            True, int(done), int(total)
        )

    def _on_index_finished(
        self, processed: int, failed: int, total_images: int
    ) -> None:
        self._context.background_tasks.finish("index", failed=bool(failed))
        self._context.search_index_status.set_indexing(
            False, int(total_images), int(total_images)
        )
        self.show_status(tr("ai.index.indexed", count=int(processed)), 5000)

    def _on_index_up_to_date(self, image_count: int, stored: int) -> None:
        self._context.search_index_status.set_indexing(
            False, int(image_count), int(image_count)
        )
        self.show_status(tr("ai.index.ready", count=int(stored)), 5000)

    def _on_index_failure(self, message: str) -> None:
        _LOGGER.warning("Embedding index run failed: %s", message)
        self._context.background_tasks.finish(
            "index", failed=True, detail=str(message)[:200]
        )
        self._context.search_index_status.set_indexing(False)
        self.show_status(
            tr("ai.index.error_status", message=str(message)[:200]), 8000
        )

    def _on_index_report(self, report) -> None:
        """Interactive path: render the panel and mirror the state to settings."""

        self.presenter.apply(report)
        status = self._context.search_index_status
        if report.kind in (AiIndexStatus.STARTING, AiIndexStatus.PROGRESS):
            status.set_indexing(True, report.current, report.total)
        elif report.kind == AiIndexStatus.DONE:
            status.set_indexing(
                False, report.current or report.total, report.current or report.total
            )
        elif report.kind == AiIndexStatus.ERROR:
            status.set_indexing(False)

    # --------------------------------------------------------------- commands

    def ensure_index(self) -> None:
        """Start silent index generation once, if it has not run yet."""

        if self._bootstrap_started:
            return
        self._bootstrap_started = True
        try:
            self.start_generation_silent()
        except Exception:
            _LOGGER.debug("Embedding bootstrap failed", exc_info=True)

    def start_generation_silent(self, *, force_rebuild: bool = False) -> None:
        """Build the index in the background, reporting only in the status bar."""

        library_session = self.session()
        if library_session is None:
            return

        relay = self._begin_index_run(interactive=False)
        worker = EmbeddingIndexWorker(
            library_session,
            model_spec=self.search_spec(),
            relay=relay,
            force_rebuild=force_rebuild,
        )
        embedding_bootstrap.QThreadPool.globalInstance().start(worker)

    def start_generation(self) -> None:
        """Build the index with the full progress panel (first search)."""

        library_session = self.session()
        if library_session is None:
            return

        presenter = self.presenter
        presenter.show_intro()

        relay = self._begin_index_run(interactive=True)
        worker = EmbeddingInitWorker(
            library_session,
            model_spec=self.search_spec(),
            relay=relay,
        )
        embedding_bootstrap.QThreadPool.globalInstance().start(worker)

    def rebuild_search_index(self) -> None:
        """Re-embed the whole library with the active model."""

        from iPhoto.agent.services import search_models

        session = self.session()
        reset = getattr(session, "reset_embedding_service", None)
        if callable(reset):
            reset()
        clear_search_embedding_cache()
        spec = self.search_spec()
        if not search_models.is_installed(spec):
            self._status_bar.show_message(
                tr("search.model.missing", mb=spec.download_mb), 8000
            )
            return
        self._status_bar.show_message(tr("search.model.rebuild_started"), 5000)
        self.start_generation_silent(force_rebuild=True)

    def rebuild_ai_feature(self, feature: str) -> None:
        """Re-run the face or text scan for the photos that still need it.

        Both workers pull the remaining ``pending`` rows as their queue drains, so
        a library rescan is enough to backfill them; nothing is thrown away.
        """

        root = self._library_root_getter()
        if root is None:
            self._status_bar.show_message(tr("settings.ai_state.no_library"), 6000)
            return
        title = self._ai_title(feature)
        # Do not start the task here: the file scan still has to run, and the
        # worker may be disabled or finish without doing anything. The task is
        # created by ``aiScanStarted`` when the worker actually starts, and
        # removed by ``aiScanFinished`` — the old eager ``start`` here is what
        # left a permanently "running" OCR row behind a face scan.
        self._status_bar.show_message(
            tr("settings.ai_state.scanning", title=title), 8000
        )
        try:
            self._gallery_vm.rescan_current()
        except Exception:  # pragma: no cover - surfaced in the status bar
            _LOGGER.warning(
                "could not start the %s rebuild", feature, exc_info=True
            )

    def on_semantic_search_toggled(self, enabled: bool) -> None:
        """Persist the semantic-search switch and, when enabling, build the index."""

        self._context.settings.set("agent.semantic_search_enabled", enabled)

        if enabled:
            self.start_generation()
            self._status_bar.show_message(
                tr("agent.enabled", default="Semantic search enabled")
            )
        else:
            self._status_bar.show_message(
                tr("agent.disabled", default="Semantic search disabled")
            )

    def on_search_model_setting_changed(self, key: str, value: object) -> None:
        """React to a model change made by the wizard or the settings window."""

        from iPhoto.agent.services import ai_features, search_models

        if key == search_models.REBUILD_KEY:
            self.rebuild_search_index()
            return
        if key in (ai_features.FACE_REBUILD_KEY, ai_features.OCR_REBUILD_KEY):
            self.rebuild_ai_feature(
                "face" if key == ai_features.FACE_REBUILD_KEY else "ocr"
            )
            return
        if key != search_models.SETTINGS_KEY:
            return
        spec = self._context.model_selection.apply(
            "search", str(value) if value else None
        )
        _LOGGER.info("search model switched to %s", spec.key)

        self._context.search_index_status.set_model(spec.key)
        session = self.session()
        reset = getattr(session, "reset_embedding_service", None)
        if callable(reset):
            reset()
        clear_search_embedding_cache()
        if not search_models.is_installed(spec):
            self._status_bar.show_message(
                tr("search.model.missing", mb=spec.download_mb), 8000
            )
            self.download_model_then_index(spec)
            return
        # Vectors from the previous model stay on disk (so switching back is
        # instant) but search ignores them; fill in the new model's rows.
        self.start_generation_silent()

    def download_model_then_index(self, spec) -> None:
        """Fetch missing weights in the background, then index with them."""

        worker = SearchModelDownloadWorker(
            spec,
            tasks=self._context.background_tasks,
            status_callback=self.show_status,
            on_downloaded=self.modelDownloaded.emit,
        )
        embedding_bootstrap.QThreadPool.globalInstance().start(worker)


__all__ = ["AiIndexCoordinator"]
