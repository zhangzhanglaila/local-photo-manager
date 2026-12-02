"""The search worker must produce results, not fail on its own state.

``SearchThread`` is a nested class inside ``_handle_search_requested``. Its ``self``
is the thread, but it called ``self._active_search_spec()`` — a coordinator method
— so every search with a bound session ended in ``AttributeError`` and the panel
kept loading. This test drives the real method with fakes and runs the worker body
synchronously.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6.QtCore", reason="the search worker is a QThread")

from iPhoto.gui.coordinators.search_coordinator import SearchCoordinator  # noqa: E402


class _Sidebar:
    def __init__(self) -> None:
        self.search_states: list[tuple] = []

    def set_search_state(self, query, **kwargs) -> None:
        self.search_states.append((query, kwargs))


class _GalleryPage:
    def __init__(self) -> None:
        self.loading: list[str] = []

    def show_search_loading(self, query) -> None:
        self.loading.append(query)

    def show_model_loading(self) -> None:
        self.loading.append("<model>")

    def show_grid(self) -> None:
        pass

    def hide_loading(self) -> None:
        pass

    def show_search_results_header(self, query, count, scope=None) -> None:
        pass

    def show_search_empty(self, query) -> None:
        pass


class _EmbeddingService:
    def is_loaded(self) -> bool:
        return True

    def load(self) -> None:
        pass

    def encode_text(self, text: str):
        return np.array([1.0, 0.0, 0.0], dtype=np.float32)

    def encode_text_cached(self, text: str):
        return np.array([0.0, 1.0, 0.0], dtype=np.float32)


class _Session:
    def __init__(self) -> None:
        self.asset_queries = None

    def get_embedding_service(self):
        return _EmbeddingService()

class _Settings:
    """Minimal settings store: the search path records history and reads precision."""

    def __init__(self) -> None:
        self._values: dict[str, object] = {}

    def get(self, key: str, default=None):
        return self._values.get(key, default)

    def set(self, key: str, value) -> None:
        self._values[key] = value

class _StatusBar:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def show_message(self, message, timeout_ms=None) -> None:
        self.messages.append(message)


class _Coordinator(SearchCoordinator):
    """MainCoordinator with the search surface stubbed out."""

    def __init__(self) -> None:  # noqa: D107 - deliberately skips QObject.__init__
        self._logger = logging.getLogger("test.search")
        self._search_state = None
        self._search_serial = 0
        self._search_threads: list = []
        self._search_thread = None
        self._window = SimpleNamespace(
            ui=SimpleNamespace(sidebar=_Sidebar(), gallery_page=_GalleryPage())
        )
        self._view_router = SimpleNamespace(show_gallery=lambda: None)
        self._context = SimpleNamespace(
            library=SimpleNamespace(root=lambda: Path("D:/library")),
            settings=_Settings(),
        )
        self._status_bar = _StatusBar()
        self.spec_lookups = 0
        self.session = _Session()

    # Stubs for the surface the method touches.
    def show_search_loading(self, query, sub_message=None, show_continue=False) -> None:
        pass

    def _active_search_spec(self):
        self.spec_lookups += 1
        return SimpleNamespace(dir_name="siglip2-base", family="siglip")

    def _active_session(self):
        return self.session

    def search_precision(self) -> str:
        return "balanced"

    def retire_search_thread(self, thread) -> None:
        pass

    def is_search_page_visible(self) -> bool:
        return False


def _install_fakes(monkeypatch) -> None:
    from iPhoto.agent.services import search_models
    from iPhoto.bootstrap import embedding_index
    from iPhoto.gui.services import search_thread as search_thread_module

    # The tests drive ``run()`` synchronously; starting the QThread as well made
    # two workers race and occasionally aborted Qt teardown.
    monkeypatch.setattr(search_thread_module.SearchThread, "start", lambda self: None)
    monkeypatch.setattr(search_models, "is_installed", lambda spec, **kw: True)
    monkeypatch.setattr(search_models, "model_dir", lambda spec: Path("D:/models"))
    monkeypatch.setattr(
        embedding_index,
        "load_stored_embeddings",
        lambda root, model_name=None: [
            {"asset_id": "asset-a", "embedding": np.array([1.0, 0.0, 0.0], dtype=np.float32)},
            {"asset_id": "asset-b", "embedding": np.array([0.0, 1.0, 0.0], dtype=np.float32)},
            {"asset_id": "asset-c", "embedding": np.array([0.5, 0.5, 0.0], dtype=np.float32)},
        ],
    )
    from iPhoto.agent.services import search_ranking

    monkeypatch.setattr(
        search_ranking,
        "select_results",
        lambda scores, **kwargs: list(range(min(2, len(scores)))),
    )
    from iPhoto.config import SearchSettings

    monkeypatch.setattr(SearchSettings, "from_env", classmethod(lambda cls: SimpleNamespace(min_similarity_override=None)))


def test_search_worker_returns_results(monkeypatch) -> None:
    _install_fakes(monkeypatch)
    coordinator = _Coordinator()

    SearchCoordinator.handle_search_requested(coordinator, "dog")

    assert coordinator._search_threads, "the worker was created"
    thread = coordinator._search_threads[-1]
    captured: list[tuple] = []
    thread.finished.connect(lambda results, error: captured.append((results, error)))

    thread.run()

    assert captured, "the worker reported back"
    results, error = captured[-1]
    assert error == ""
    assert results, "at least one match is returned"
    assert {item["asset_id"] for item in results} <= {"asset-a", "asset-b", "asset-c"}
    assert coordinator.spec_lookups >= 1


def test_search_worker_includes_ocr_text_hits(monkeypatch) -> None:
    """A text-only match must reach the same result list as visual matches."""

    from iPhoto.ai.db import ocr_database
    from iPhoto.ai.ocr.models import OCRSearchResult

    _install_fakes(monkeypatch)

    class _OcrRepo:
        def search(self, query, limit=100):
            assert query == "dog"
            return [
                OCRSearchResult(
                    asset_id="asset-ocr",
                    asset_rel="ocr.jpg",
                    text="dog license",
                    confidence=0.95,
                    rank=0.0,
                )
            ]

    monkeypatch.setattr(
        ocr_database, "get_ocr_repository", lambda root: _OcrRepo()
    )
    coordinator = _Coordinator()
    SearchCoordinator.handle_search_requested(coordinator, "dog")
    thread = coordinator._search_threads[-1]
    captured: list[tuple] = []
    thread.finished.connect(lambda results, error: captured.append((results, error)))

    thread.run()

    results, error = captured[-1]
    assert error == ""
    assert any(
        result["asset_id"] == "asset-ocr" and result.get("source") == "ocr"
        for result in results
    )


def test_text_hits_rank_before_visual_matches_and_absorb_duplicates(monkeypatch) -> None:
    """Literal text matches come first, and a photo is listed once.

    The scores are not comparable (OCR confidence vs. cosine similarity), so the
    order is a source tier list rather than a numeric sort: text, then visual,
    then place. A photo that matches both is reported as the text hit.
    """

    from iPhoto.ai.db import ocr_database
    from iPhoto.ai.ocr.models import OCRSearchResult

    _install_fakes(monkeypatch)

    class _OcrRepo:
        def search(self, query, limit=100):
            return [
                OCRSearchResult(
                    asset_id="asset-a",
                    asset_rel="a.jpg",
                    text="dog license",
                    confidence=0.92,
                    rank=0.0,
                ),
                OCRSearchResult(
                    asset_id="asset-ocr",
                    asset_rel="ocr.jpg",
                    text="dog",
                    confidence=0.98,
                    rank=0.0,
                ),
            ]

    monkeypatch.setattr(ocr_database, "get_ocr_repository", lambda root: _OcrRepo())
    coordinator = _Coordinator()
    SearchCoordinator.handle_search_requested(coordinator, "dog")
    thread = coordinator._search_threads[-1]
    captured: list[tuple] = []
    thread.finished.connect(lambda results, error: captured.append((results, error)))

    thread.run()

    results, error = captured[-1]
    assert error == ""
    ids = [result["asset_id"] for result in results]
    assert ids[:2] == ["asset-a", "asset-ocr"]
    assert ids.count("asset-a") == 1
    assert results[0]["source"] == "ocr"
    assert {result["asset_id"]: result["source"] for result in results} == {
        "asset-a": "ocr",
        "asset-ocr": "ocr",
        "asset-b": "semantic",
    }


class _QueryService:
    """Return the album's visible asset ids and record the scope query."""

    def __init__(self, asset_ids: set[str]) -> None:
        self.asset_ids = asset_ids
        self.queries: list = []

    def read_query_asset_rows(self, root, query):
        self.queries.append(query)
        return [{"id": asset_id} for asset_id in sorted(self.asset_ids)]


def _album_scoped_coordinator(
    monkeypatch, asset_ids: set[str]
) -> tuple[_Coordinator, _QueryService]:
    from iPhoto.gui.services import search_thread as search_thread_module

    coordinator = _Coordinator()
    coordinator._gallery_vm = SimpleNamespace(
        current_section=SimpleNamespace(value="album"),
        active_root=SimpleNamespace(value=Path("D:/library/Trip")),
    )
    query_service = _QueryService(asset_ids)
    coordinator.session.asset_queries = query_service
    monkeypatch.setattr(
        search_thread_module,
        "match_location_hits",
        lambda root, query, rows=None: [
            ("asset-place", "trip"),
            ("asset-outside", "paris"),
        ],
    )
    return coordinator, query_service


def _run_last_search(coordinator: _Coordinator) -> tuple[list, str]:
    thread = coordinator._search_threads[-1]
    captured: list[tuple] = []
    thread.finished.connect(lambda results, error: captured.append((results, error)))
    thread.run()
    return captured[-1]


def test_album_scope_filters_visual_ocr_and_location_hits(monkeypatch) -> None:
    """Every result tier must respect "当前相册", not only the vector ranking."""

    from iPhoto.ai.db import ocr_database
    from iPhoto.ai.ocr.models import OCRSearchResult

    _install_fakes(monkeypatch)
    coordinator, query_service = _album_scoped_coordinator(
        monkeypatch, {"asset-a", "asset-c", "asset-place"}
    )

    class _OcrRepo:
        def search(self, query, limit=100):
            return [
                OCRSearchResult(
                    asset_id="asset-a",
                    asset_rel="Trip/a.jpg",
                    text="dog",
                    confidence=0.9,
                    rank=0.0,
                ),
                OCRSearchResult(
                    asset_id="asset-ocr",
                    asset_rel="Elsewhere/ocr.jpg",
                    text="dog",
                    confidence=0.8,
                    rank=0.0,
                ),
            ]

    monkeypatch.setattr(ocr_database, "get_ocr_repository", lambda root: _OcrRepo())

    SearchCoordinator.handle_search_requested(coordinator, "dog", "album")
    results, error = _run_last_search(coordinator)

    assert error == ""
    assert [result["asset_id"] for result in results] == [
        "asset-a",
        "asset-c",
        "asset-place",
    ]
    assert "asset-ocr" not in {result["asset_id"] for result in results}
    assert "asset-outside" not in {result["asset_id"] for result in results}
    assert query_service.queries[0].album_path == "Trip"
    assert query_service.queries[0].include_subalbums is True


def test_album_scope_survives_a_missing_visual_index(monkeypatch) -> None:
    """OCR must still answer when the album's own embeddings are unavailable."""

    from iPhoto.ai.db import ocr_database
    from iPhoto.ai.ocr.models import OCRSearchResult
    from iPhoto.bootstrap import embedding_index

    _install_fakes(monkeypatch)
    monkeypatch.setattr(
        embedding_index,
        "load_stored_embeddings",
        lambda root, model_name=None: [
            {
                "asset_id": "asset-outside",
                "embedding": np.array([1.0, 0.0, 0.0], dtype=np.float32),
            }
        ],
    )
    coordinator, _query_service = _album_scoped_coordinator(monkeypatch, {"asset-a"})

    class _OcrRepo:
        def search(self, query, limit=100):
            return [
                OCRSearchResult(
                    asset_id="asset-a",
                    asset_rel="Trip/a.jpg",
                    text="dog",
                    confidence=0.9,
                    rank=0.0,
                )
            ]

    monkeypatch.setattr(ocr_database, "get_ocr_repository", lambda root: _OcrRepo())

    SearchCoordinator.handle_search_requested(coordinator, "dog", "album")
    results, error = _run_last_search(coordinator)

    assert error == ""
    assert [result["asset_id"] for result in results] == ["asset-a"]
    assert results[0]["source"] == "ocr"


def test_explicit_album_path_is_used_without_an_open_album(monkeypatch) -> None:
    """The picker can search an album while the user is browsing All Photos."""

    _install_fakes(monkeypatch)
    coordinator = _Coordinator()

    SearchCoordinator.handle_search_requested(
        coordinator, "dog", "album", "D:/library/Trip"
    )

    assert coordinator._search_state["scope"] == "album"
    assert coordinator._search_state["scope_album_path"] == "D:/library/Trip"
    assert coordinator._search_state["scope_album_label"] == "Trip"
    assert coordinator._search_threads[-1]._scope_album_path == "D:/library/Trip"


def test_same_query_in_another_scope_starts_a_new_search(monkeypatch) -> None:
    """Changing the scope must not be swallowed by the duplicate guard."""

    _install_fakes(monkeypatch)
    coordinator = _Coordinator()

    SearchCoordinator.handle_search_requested(coordinator, "dog", "all")
    coordinator._gallery_vm = SimpleNamespace(
        current_section=SimpleNamespace(value="album"),
        active_root=SimpleNamespace(value=Path("D:/library/Trip")),
    )
    SearchCoordinator.handle_search_requested(coordinator, "dog", "album")
    SearchCoordinator.handle_search_requested(coordinator, "dog", "album")

    assert len(coordinator._search_threads) == 2
    assert coordinator._search_state["scope"] == "album"
    assert coordinator._search_state["scope_album_path"] == "Trip"


def test_album_scope_stays_on_the_search_results_page(monkeypatch) -> None:
    """The results page uses the library root, but keeps the scoped album."""

    _install_fakes(monkeypatch)
    coordinator = _Coordinator()
    coordinator._search_state = {
        "scope": "album",
        "scope_album_path": "Trip",
        "scope_album_label": "Trip",
    }
    coordinator._gallery_vm = SimpleNamespace(
        current_section=SimpleNamespace(value="search_results"),
        active_root=SimpleNamespace(value=Path("D:/library")),
    )

    assert coordinator.current_album_rel_path() == "Trip"
    assert coordinator.current_album_label() == "Trip"
    assert coordinator.result_scope_label() == "Trip"

    coordinator._gallery_vm.current_section.value = "all_photos"
    assert coordinator.current_album_rel_path() is None
