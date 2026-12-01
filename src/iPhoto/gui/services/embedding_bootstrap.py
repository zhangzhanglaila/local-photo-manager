"""Background workers that download the search model and build its index.

These three workers used to be classes nested inside ``MainCoordinator`` methods.
A nested class gets its own ``self``, so every read of the coordinator's state had
to go through a captured ``coordinator`` alias — the arrangement that produced the
``AttributeError`` that broke search. They now take exactly what they need as
constructor arguments, which also lets the tests build them directly.

Progress never travels through plain Python callbacks that belong to a runnable.
``QThreadPool`` deletes a ``QRunnable`` as soon as ``run()`` returns, and PySide6
drops the connections owned by it; a worker that starts a second worker and wires
it to local closures (or to ``QTimer.singleShot`` from its own thread) therefore
loses every update. The index was built while the status bar stayed on "building
search index" and the settings page on 0/N. Workers now emit through the
long-lived :class:`IndexRunRelay`, whose connections survive and whose slots run
on the GUI thread.
"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from iPhoto.i18n import tr

from .ai_index_status import AiIndexStatus, AiIndexStatusReport

_LOGGER = logging.getLogger(__name__)


class IndexRunRelay(QObject):
    """Carry one index run's updates from pool threads to the GUI thread.

    The relay is created and owned by the coordinator (which lives in the GUI
    thread), so emitting one of its signals from a worker is queued delivery to
    the connected slots. Its lifetime is the coordinator's, not a runnable's,
    which is what makes the connections survive the worker being deleted.
    """

    #: ``current``, ``total``, detail text for the silent (status-bar) path.
    progress = Signal(int, int, str)
    #: ``processed``, ``failed``, total images in the library.
    finished = Signal(int, int, int)
    #: ``image count``, stored vector count — nothing needed indexing.
    up_to_date = Signal(int, int)
    #: An unexpected failure. The message is already user-facing.
    failed = Signal(str)
    #: :class:`AiIndexStatusReport` for the interactive (first-search) panel.
    report = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        # Read on the GUI thread when the worker finishes; assigned before the
        # runnable is started, so there is no race in practice.
        self._total_images = 0

    def set_total_images(self, total: int) -> None:
        """Remember how many images the library has, for the finish report."""

        self._total_images = int(total)

    # -- silent path ---------------------------------------------------
    @Slot(int, int, str)
    def _relay_progress(self, current: int, total: int, message: str) -> None:
        self.progress.emit(int(current), int(total), str(message))

    @Slot(int, int)
    def _relay_finished(self, processed: int, failed: int) -> None:
        self.finished.emit(int(processed), int(failed), int(self._total_images))

    # -- interactive path ----------------------------------------------
    @Slot(int, int, str)
    def _report_progress(self, current: int, total: int, message: str) -> None:
        self.report.emit(
            AiIndexStatusReport(
                AiIndexStatus.PROGRESS, int(current), int(total), str(message)
            )
        )

    @Slot(int, int)
    def _report_finished(self, processed: int, failed: int) -> None:
        self.report.emit(
            AiIndexStatusReport(AiIndexStatus.DONE, int(processed), int(failed))
        )


class SearchModelDownloadWorker(QRunnable):
    """Download the selected search model, then hand over to index building."""

    def __init__(
        self,
        spec,
        *,
        tasks,
        status_callback,
        on_downloaded,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._spec = spec
        self._tasks = tasks
        self._status_callback = status_callback
        self._on_downloaded = on_downloaded

    @Slot()
    def run(self) -> None:
        from iPhoto.agent.infrastructure.search_model_download import (
            download_search_model,
        )

        self._tasks.start(
            "download",
            tr("status.task.download"),
            title_key="status.task.download",
        )
        try:
            download_search_model(
                self._spec,
                progress=lambda _fraction, message: self._status_callback(message, 5000),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the user
            self._tasks.finish("download", failed=True)
            self._status_callback(
                f"{tr('search.model.download_failed')}: {exc}", 15000
            )
            return
        self._tasks.finish("download")
        self._status_callback(
            tr("search.model.download_done", name=self._spec.dir_name), 5000
        )
        self._on_downloaded()


class EmbeddingIndexWorker(QRunnable):
    """Build the semantic index silently, reporting through *relay*."""

    def __init__(
        self,
        session,
        *,
        model_spec,
        relay: IndexRunRelay,
        force_rebuild: bool = False,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._session = session
        self._model_spec = model_spec
        self._relay = relay
        self._force_rebuild = bool(force_rebuild)

    @Slot()
    def run(self) -> None:
        try:
            embedding_service = self._session.get_embedding_service()
            if embedding_service is None:
                return

            embedding_repo = self._session.get_embedding_repository()
            if embedding_repo is None:
                return

            all_assets = self._session.asset_runtime.assets.read_all()
            image_assets = [asset for asset in all_assets if asset.get("media_type") == 0]
            asset_ids = [asset["id"] for asset in image_assets]
            self._relay.set_total_images(len(asset_ids))

            pending = embedding_repo.get_asset_ids_without_embeddings(
                asset_ids,
                model_name=self._model_spec.dir_name,
            )

            if not pending:
                self._relay.up_to_date.emit(len(asset_ids), int(embedding_repo.count()))
                return

            from iPhoto.gui.ui.tasks.embedding_worker import EmbeddingWorker

            worker = EmbeddingWorker(
                embedding_service=embedding_service,
                embedding_repository=embedding_repo,
                asset_repository=self._session.asset_runtime.assets,
                library_root=self._session.library_root,
                force_rebuild=self._force_rebuild,
                model_name=self._model_spec.dir_name,
            )
            # Connect to the relay, never to closures owned by this runnable:
            # the pool deletes it as soon as ``run`` returns.
            worker.signals.progress.connect(self._relay._relay_progress)
            worker.signals.finished.connect(self._relay._relay_finished)
            worker.signals.error.connect(self._relay.failed)

            QThreadPool.globalInstance().start(worker)

        except Exception as exc:  # noqa: BLE001 - the silent path reports through the UI
            _LOGGER.debug("Silent embedding generation failed: %s", exc)
            self._relay.failed.emit(str(exc))


class EmbeddingInitWorker(QRunnable):
    """Build the semantic index with visible progress (first search)."""

    def __init__(
        self,
        session,
        *,
        model_spec,
        relay: IndexRunRelay,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._session = session
        self._model_spec = model_spec
        self._relay = relay

    def _report(self, report: AiIndexStatusReport) -> None:
        # Emitting the relay signal is thread-safe; the presenter runs in the
        # GUI thread through the relay's queued connection.
        self._relay.report.emit(report)

    @Slot()
    def run(self) -> None:
        try:
            # Step 1: Load the embedding model
            self._report(
                AiIndexStatusReport(
                    AiIndexStatus.LOADING_MODEL, message=tr("ai.index.loading_model")
                )
            )

            from iPhoto.agent.services import search_models

            model_dir = search_models.model_dir(self._model_spec)
            if not search_models.is_installed(self._model_spec):
                self._report(
                    AiIndexStatusReport(
                        AiIndexStatus.ERROR, message=tr("ai.index.model_missing")
                    )
                )
                return
            _LOGGER.debug("Embedding index will load the model from %s", model_dir)

            self._report(
                AiIndexStatusReport(
                    AiIndexStatus.MODEL_LOADING, message=tr("ai.index.model_loading")
                )
            )

            # Load model with timeout tracking
            start_time = time.time()
            embedding_service = self._session.get_embedding_service()
            load_time = int(time.time() - start_time)

            if embedding_service is None or not embedding_service.is_loaded():
                self._report(
                    AiIndexStatusReport(
                        AiIndexStatus.ERROR,
                        message=tr("ai.index.model_load_failed", seconds=load_time),
                    )
                )
                return

            self._report(
                AiIndexStatusReport(
                    AiIndexStatus.MODEL_LOADED,
                    message=tr("ai.index.model_loaded", seconds=load_time),
                )
            )

            # Step 2: Get embedding repository
            embedding_repo = self._session.get_embedding_repository()
            if embedding_repo is None:
                self._report(
                    AiIndexStatusReport(
                        AiIndexStatus.ERROR, message=tr("ai.index.db_failed")
                    )
                )
                return

            # Step 3: Count images to process
            self._report(
                AiIndexStatusReport(
                    AiIndexStatus.COUNTING, message=tr("ai.index.counting")
                )
            )
            all_assets = self._session.asset_runtime.assets.read_all()
            image_assets = [asset for asset in all_assets if asset.get("media_type") == 0]
            asset_ids = [asset["id"] for asset in image_assets]
            self._relay.set_total_images(len(asset_ids))
            pending_ids = embedding_repo.get_asset_ids_without_embeddings(
                asset_ids,
                model_name=self._model_spec.dir_name,
            )

            if not pending_ids:
                self._report(AiIndexStatusReport(AiIndexStatus.DONE))
                return

            self._report(
                AiIndexStatusReport(
                    AiIndexStatus.STARTING,
                    len(pending_ids),
                    len(pending_ids),
                    tr("ai.index.pending", count=len(pending_ids)),
                )
            )

            # Step 4: Start embedding generation
            from iPhoto.gui.ui.tasks.embedding_worker import EmbeddingWorker

            worker = EmbeddingWorker(
                embedding_service=embedding_service,
                embedding_repository=embedding_repo,
                asset_repository=self._session.asset_runtime.assets,
                library_root=self._session.library_root,
                model_name=self._model_spec.dir_name,
            )

            worker.signals.progress.connect(self._relay._report_progress)
            worker.signals.finished.connect(self._relay._report_finished)
            worker.signals.error.connect(self._relay.failed)

            QThreadPool.globalInstance().start(worker)

        except Exception as exc:  # noqa: BLE001 - reported through the callback
            import traceback

            _LOGGER.error(
                "Embedding init failed: %s\n%s", exc, traceback.format_exc()
            )
            self._report(
                AiIndexStatusReport(
                    AiIndexStatus.ERROR, message=f"{str(exc)[:100]}"
                )
            )


__all__ = [
    "EmbeddingIndexWorker",
    "EmbeddingInitWorker",
    "IndexRunRelay",
    "SearchModelDownloadWorker",
]
