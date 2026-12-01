"""Index progress must outlive the runnable that started the embedding worker.

``QThreadPool`` deletes a ``QRunnable`` when ``run()`` returns, and PySide6 drops
the connections owned by it. The silent indexer starts ``EmbeddingWorker`` and
returns immediately, so wiring the worker to local closures (or to
``QTimer.singleShot``) lost every update: the index was built — the log said
"160 processed, 0 failed" — while the status bar stayed on "building the search
index" and 设置 stayed on "0% (0/160)". Updates now travel through
``IndexRunRelay``, which lives long enough to deliver them.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6.QtCore", reason="the relay is a Qt object")

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal  # noqa: E402

from iPhoto.gui.services.embedding_bootstrap import (  # noqa: E402
    EmbeddingIndexWorker,
    IndexRunRelay,
)


class _Signals(QObject):
    progress = Signal(int, int, str)
    finished = Signal(int, int)
    error = Signal(str)


class _InnerWorker(QRunnable):
    """Emits like the real worker, from the pool thread, then returns."""

    def __init__(self, **_kwargs) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = _Signals()

    def run(self) -> None:
        self.signals.progress.emit(16, 160, "half")
        self.signals.finished.emit(160, 0)


class _Assets:
    def read_all(self):
        return [{"id": "asset-a", "media_type": 0}]


class _Repository:
    def get_asset_ids_without_embeddings(self, asset_ids, model_name=None):
        return list(asset_ids)

    def count(self) -> int:
        return 1


class _Session:
    library_root = Path("D:/library")
    asset_runtime = SimpleNamespace(assets=_Assets())

    def get_embedding_service(self):
        return object()

    def get_embedding_repository(self):
        return _Repository()


def _spin_until(qapp, predicate, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


def test_progress_is_delivered_after_the_index_runnable_is_deleted(
    qapp, monkeypatch
) -> None:
    from iPhoto.gui.ui.tasks import embedding_worker

    monkeypatch.setattr(embedding_worker, "EmbeddingWorker", _InnerWorker)

    relay = IndexRunRelay()
    progress: list[tuple[int, int, str]] = []
    finished: list[tuple[int, int, int]] = []
    relay.progress.connect(lambda c, t, m: progress.append((c, t, m)))
    relay.finished.connect(lambda p, f, total: finished.append((p, f, total)))

    worker = EmbeddingIndexWorker(
        _Session(),
        model_spec=SimpleNamespace(dir_name="siglip2-base"),
        relay=relay,
    )
    QThreadPool.globalInstance().start(worker)
    # The outer runnable has returned (and been deleted) by now; only the relay
    # can still carry the inner worker's updates.
    _spin_until(qapp, lambda: bool(finished))

    assert progress == [(16, 160, "half")]
    assert finished == [(160, 0, 1)]


def test_progress_emitted_offscreen_lands_on_the_gui_thread(qapp) -> None:
    import threading

    from PySide6.QtCore import QRunnable, Slot

    relay = IndexRunRelay()
    seen: list[tuple[int, int]] = []
    main_thread = threading.get_ident()

    class _Receiver(QObject):
        @Slot(int, int)
        def on_finished(self, processed: int, failed: int) -> None:
            seen.append((processed, threading.get_ident() == main_thread))

    receiver = _Receiver()
    relay.finished.connect(receiver.on_finished)

    class _Emitter(QRunnable):
        def run(self) -> None:
            relay.finished.emit(3, 0, 3)

    QThreadPool.globalInstance().start(_Emitter())
    _spin_until(qapp, lambda: bool(seen))

    assert seen == [(3, True)]
