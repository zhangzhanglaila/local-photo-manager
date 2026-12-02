"""Background semantic-search worker and its row/embedding helpers.

The worker used to be a class nested inside ``MainCoordinator._handle_search_requested``.
Inside a nested class ``self`` is the worker, so the two ``self._active_search_spec()``
calls that meant "the coordinator's model" raised ``AttributeError``; the broad
``except`` turned that into a misleading "AI model failed to load" and search never
produced results. Everything the worker needs is now an explicit constructor
argument, and the model spec it ranks with is the spec it was created with.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from iPhoto.application.search.embedding_cache import EmbeddingCache
from iPhoto.config import SearchSettings
from iPhoto.i18n import tr

_LOGGER = logging.getLogger(__name__)

#: Cache of stored embeddings per library, keyed by the DB mtime. Reading ~10k rows
#: takes a few hundred milliseconds and used to happen on every single search.
_SEARCH_EMBEDDINGS_CACHE = EmbeddingCache()

#: Reverse-geocoded place labels per library; rebuilt when the index changes.
_LOCATION_INDEX_CACHE: dict[str, list[tuple[str, str]]] = {}


def load_search_embeddings(library_root: Path, model_name: str | None = None) -> list:
    """Return embeddings for *library_root*, reloading only when the DB changed.

    *model_name* keeps the cache key distinct per model: switching models must not
    serve the previous model's vectors, which live in a different space.
    """

    try:
        from iPhoto.utils.pathutils import resolve_work_dir

        work_dir = resolve_work_dir(library_root)
        db_path = work_dir / "embeddings.db" if work_dir is not None else None
        mtime = db_path.stat().st_mtime if db_path is not None and db_path.exists() else 0.0
    except Exception:
        mtime = 0.0

    from iPhoto.bootstrap.embedding_index import load_stored_embeddings

    return _SEARCH_EMBEDDINGS_CACHE.get(
        f"{library_root}|{model_name or '*'}",
        mtime,
        lambda: load_stored_embeddings(library_root, model_name=model_name),
    )


def clear_search_embedding_cache() -> None:
    """Drop the cached embeddings (called when the index is rebuilt)."""

    _SEARCH_EMBEDDINGS_CACHE.clear()


def session_rows(session, library_root: Path) -> list[dict]:
    """Read asset rows through the session, falling back to the index store."""

    from iPhoto.domain.models.query import AssetQuery

    queries = getattr(session, "asset_queries", None)
    if queries is not None:
        try:
            rows = queries.read_query_asset_rows(Path(library_root), AssetQuery())
            if rows:
                return [row for row in rows if isinstance(row, dict)]
        except Exception:
            pass
    return read_all_asset_rows(Path(library_root))


def build_location_index(
    library_root: Path, rows: list[dict] | None = None
) -> list[tuple[str, str]]:
    """Return ``(asset_id, place label)`` for every geotagged asset.

    The ``gps`` column stores JSON text, so it has to be parsed before use; the
    place names come from the bundled offline reverse geocoder.
    """

    key = str(library_root)
    cached = _LOCATION_INDEX_CACHE.get(key)
    if cached is not None:
        return cached

    import json

    from iPhoto.utils.geocoding import resolve_location_name

    if rows is None:
        rows = read_all_asset_rows(library_root)

    index: list[tuple[str, str]] = []
    for row in rows:
        gps = row.get("gps")
        if isinstance(gps, str):
            try:
                gps = json.loads(gps)
            except ValueError:
                continue
        if not isinstance(gps, dict):
            continue
        label = resolve_location_name(gps)
        if not label:
            continue
        asset_id = row.get("id")
        if not asset_id:
            continue
        index.append((str(asset_id), label.lower()))

    _LOCATION_INDEX_CACHE[key] = index
    return index


def read_all_asset_rows(library_root: Path) -> list[dict]:
    """Read every asset row through the bootstrap index reader."""

    from iPhoto.bootstrap.index_reader import read_all_asset_rows

    return read_all_asset_rows(library_root)


def match_location_hits(
    library_root: Path, query: str, rows: list[dict] | None = None
) -> list[tuple[str, str]]:
    """Return assets whose place name contains *query*."""

    from iPhoto.agent.services.place_aliases import aliases_for

    needles = [needle for needle in aliases_for(query) if len(needle) >= 2]
    if not needles:
        return []
    matches: list[tuple[str, str]] = []
    seen: set[str] = set()
    for asset_id, label in build_location_index(Path(library_root), rows):
        if asset_id in seen:
            continue
        if any(needle in label for needle in needles):
            seen.add(asset_id)
            matches.append((asset_id, label))
    return matches


class SearchStage:
    """Which phase of a search a :class:`SearchProgress` describes."""

    #: The embedding model is being loaded (slow on a cold start).
    MODEL = "model"
    #: The stored embeddings are being read from disk.
    INDEX = "index"
    #: Cosine ranking is running; nothing slow is left.
    SEARCH = "search"


@dataclass(frozen=True)
class SearchProgress:
    """One progress update from :class:`SearchThread`.

    The stage used to be guessed from the message prose (the panel searched it for
    the word 模型), which broke as soon as the copy changed or was translated.
    """

    stage: str
    message: str
    current: int = 0
    total: int = 0


class SearchThread(QThread):
    finished = Signal(object, str)  # results or None, error
    progress = Signal(object)  # SearchProgress

    def __init__(
        self,
        query_text,
        model_path,
        lib_root,
        model_spec,
        *,
        library_session=None,
        precision="balanced",
        scope_album_path=None,
        similar_to=None,
    ):
        super().__init__()
        #: The open library session, when there is one: it owns the embedding
        #: service the startup preload already warmed, so a search does not
        #: decode the model a second time.
        self._library_session = library_session
        self._model_spec = model_spec
        self._query = query_text
        self._model_dir = model_path
        self._library_root = lib_root
        self._precision = precision
        # Library-relative album path when the search is scoped to the
        # album currently open; ``None`` searches the whole library.
        self._scope_album_path = scope_album_path
        # When set, rank by visual similarity to this asset instead of by
        # a text query ("find similar photos").
        self._similar_to = similar_to

    def _album_asset_ids(self) -> set[str]:
        """Return the ids of the indexed assets inside the album scope.

        The scope must apply to every result tier, not just the vector ranking:
        an OCR or place-name hit outside the current album made "当前相册" show
        photos from the whole library. The id set is resolved once and reused by
        all tiers so the filter adds no per-tier database work.
        """

        album_path = str(self._scope_album_path or "").rstrip("/")
        if not album_path:
            return set()

        query_service = (
            getattr(self._library_session, "asset_queries", None)
            if self._library_session is not None
            else None
        )
        if query_service is not None:
            try:
                from iPhoto.domain.models.query import AssetQuery

                rows = query_service.read_query_asset_rows(
                    Path(self._library_root),
                    AssetQuery(
                        album_path=album_path,
                        include_subalbums=True,
                    ),
                )
                return {
                    str(row["id"])
                    for row in rows
                    if isinstance(row, dict) and row.get("id")
                }
            except Exception:
                _LOGGER.warning("Album scope query failed", exc_info=True)

        # The session surfaces may be absent in tests or during shutdown; fall
        # back to the index rows and match the album prefix directly.
        rows = session_rows(self._library_session, Path(self._library_root))
        prefix = album_path + "/"
        ids: set[str] = set()
        for row in rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            parent = row.get("parent_album_path")
            rel = row.get("rel")
            if parent == album_path or (
                isinstance(rel, str) and rel.startswith(prefix)
            ):
                ids.add(str(row["id"]))
        return ids

    def _rank_visual(self, service, all_embeddings) -> tuple[list[dict], str]:
        """Rank *all_embeddings* by the text query or by the source photo.

        Returns the visual rows and an error string. The caller emits the error
        and stops, which keeps these early-return paths out of ``run``.
        """

        import numpy as _np

        from iPhoto.agent.services.search_ranking import (
            needs_translation as _needs_translation,
            labels_for_query,
            other_labels,
            precision_params,
            select_results,
            translate_query,
            translation_is_partial,
        )

        matrix = _np.stack([item["embedding"] for item in all_embeddings])

        if self._similar_to:
            query_index = next(
                (
                    index
                    for index, item in enumerate(all_embeddings)
                    if item["asset_id"] == self._similar_to
                ),
                None,
            )
            if query_index is None:
                return [], tr("search.error.similar_source")
            query_embedding = all_embeddings[query_index]["embedding"]
            sim_scores = matrix @ query_embedding
            # The source photo itself is always the perfect match.
            sim_scores[query_index] = -1.0
            keep_indices = select_results(sim_scores, floor=0.65, margin=0.08)
        else:
            _family = self._model_spec.family
            # Only the English-only CLIP tower needs the built-in
            # glossary. SigLIP embeds Chinese natively, and the
            # glossary drops meaning there ("茉酸奶" → "yogurt"),
            # so the query is encoded exactly as typed.
            if _needs_translation(_family):
                translated_query = translate_query(self._query)
                partial_translation = translation_is_partial(self._query)
            else:
                translated_query = self._query
                partial_translation = False

            query_embedding = service.encode_text(translated_query)
            if query_embedding is None:
                return [], tr("search.error.encode")

            sim_scores = matrix @ query_embedding
            floor, margin, margin_tolerance, zscore = precision_params(
                self._precision,
                family=_family,
            )
            try:
                settings = SearchSettings.from_env()
                if settings.min_similarity_override is not None:
                    floor = settings.min_similarity_override
            except Exception:
                pass

            if partial_translation:
                # Untranslated or partly translated Chinese leaves
                # the model guessing, so keep only the head of the
                # distribution. These margins are relative to the
                # family's floor: the old absolute 0.265/0.28 were
                # CLIP-scale numbers and rejected every SigLIP hit
                # (its matches peak near 0.13), which turned real
                # queries into 0 photos.
                base_floor = floor
                floor = max(floor, base_floor * 1.10)
                margin = min(margin, margin * 0.6)
                if translated_query == self._query:
                    floor = max(floor, base_floor * 1.17)
                    margin = min(margin, margin * 0.33)

            margins = None
            group = labels_for_query(translated_query)
            if group is not None and margin_tolerance is not None:
                other_vectors = [
                    vector
                    for label in other_labels(group)
                    if (vector := service.encode_text_cached(label)) is not None
                ]
                if other_vectors:
                    other_scores = matrix @ _np.stack(other_vectors).T
                    margins = sim_scores - other_scores.max(axis=1)

            keep_indices = select_results(
                sim_scores,
                floor=floor,
                margin=margin,
                margins=margins,
                margin_tolerance=margin_tolerance,
                zscore=zscore,
            )

        return (
            [
                {
                    "asset_id": all_embeddings[index]["asset_id"],
                    "score": float(sim_scores[index]),
                    "source": "semantic",
                }
                for index in keep_indices
            ],
            "",
        )

    def run(self):
        try:
            # Resolve the album scope before loading the model: an empty album
            # must answer immediately instead of decoding 577 MB of weights.
            scope_ids = (
                self._album_asset_ids() if self._scope_album_path else None
            )
            if scope_ids is not None and not scope_ids:
                self.finished.emit(None, tr("search.error.no_photos"))
                return

            from iPhoto.agent.infrastructure.clip_embedding import CLIPEmbeddingService
            from iPhoto.bootstrap.embedding_index import load_stored_embeddings
            from iPhoto.agent.services import search_models
            import time

            # Reuse the session's embedding service when the weights are
            # installed: it is also the instance the startup preload warms,
            # so a search does not decode the 577 MB model a second time.
            # Guard on availability first: ``get_embedding_service`` opens a
            # download dialog, which must not happen on this worker thread.
            session_service = None
            if self._library_session is not None:
                try:
                    if search_models.is_installed(self._model_spec):
                        session_service = (
                            self._library_session.get_embedding_service()
                        )
                except Exception:
                    session_service = None
            probe = (
                getattr(session_service, "is_loaded", None)
                if session_service is not None
                else None
            )
            already_loaded = bool(probe()) if callable(probe) else False
            self.progress.emit(
                SearchProgress(
                    SearchStage.SEARCH if already_loaded else SearchStage.MODEL,
                    tr("search.progress.searching")
                    if already_loaded
                    else tr("search.progress.model_loading"),
                )
            )
            service = session_service
            if service is None:
                service = CLIPEmbeddingService(
                    model_dir=self._model_dir,
                    family=getattr(self._model_spec, "family", "clip"),
                )
            loader = getattr(service, "load", None)
            if callable(loader):
                loader()
            else:
                service._ensure_loaded()

            if self.isInterruptionRequested():
                return

            if not service.is_loaded():
                self.finished.emit(None, tr("search.error.model"))
                return

            self.progress.emit(
                SearchProgress(
                    SearchStage.INDEX, tr("search.progress.model_loaded"), 1, 3
                )
            )

            # 2. Load embeddings
            all_embeddings = load_search_embeddings(
                self._library_root,
                model_name=self._model_spec.dir_name,
            )

            if not all_embeddings and scope_ids is None:
                self.finished.emit(None, tr("search.error.no_index"))
                return

            if scope_ids is not None:
                all_embeddings = [
                    item
                    for item in all_embeddings
                    if str(item.get("asset_id")) in scope_ids
                ]

            self.progress.emit(
                SearchProgress(
                    SearchStage.SEARCH,
                    tr("search.progress.index_loaded", count=len(all_embeddings)),
                    2,
                    3,
                )
            )

            visual_results: list[dict] = []
            if all_embeddings:
                visual_results, ranking_error = self._rank_visual(
                    service, all_embeddings
                )
                if ranking_error:
                    self.finished.emit(None, ranking_error)
                    return

            # Result order is relevance, and the gallery now preserves it
            # (``AssetQuery(order_by="relevance")``). The order is built in
            # explicit tiers because the scores are not comparable: OCR
            # confidence is a recognition score, cosine similarity is a visual
            # one. A photo whose *text* contains the query is a literal answer,
            # so it comes before photos the model merely considers similar;
            # reverse-geocoded place matches come last.
            text_results: list[dict] = []
            # OCR text search (if available). Similar-photo searches are
            # purely visual, so they skip the text index.
            if self._similar_to is None:
                try:
                    from iPhoto.ai.db.ocr_database import get_ocr_repository

                    ocr_repo = get_ocr_repository(self._library_root)
                    # The repository already ranks: FTS5 ``rank`` when the query
                    # tokenises, otherwise highest OCR confidence first.
                    for hit in ocr_repo.search(self._query, limit=200):
                        text_results.append(
                            {
                                "asset_id": hit.asset_id,
                                "score": min(hit.confidence, 1.0),
                                "source": "ocr",
                            }
                        )
                except Exception:
                    logging.getLogger(__name__).debug(
                        "OCR text search failed", exc_info=True
                    )

            location_results: list[dict] = []
            # Location search: a plain text query also matches the
            # reverse-geocoded place name ("武汉", "Tokyo"), so "武汉"
            # finds geotagged photos even when the image model does not
            # associate the scene with the city.
            if self._similar_to is None:
                try:
                    location_hits = match_location_hits(
                        self._library_root,
                        self._query,
                        session_rows(self._library_session, self._library_root),
                    )
                    for asset_id, label in location_hits:
                        location_results.append(
                            {
                                "asset_id": asset_id,
                                "score": 0.0,
                                "source": "location",
                                "location": label,
                            }
                        )
                except Exception:
                    logging.getLogger(__name__).debug(
                        "Location search failed", exc_info=True
                    )

            # Text and place hits come from library-wide indexes. Apply the same
            # album id set to them, otherwise "当前相册" still lists photos that
            # merely matched by OCR text or place name elsewhere in the library.
            if scope_ids is not None:
                text_results = [
                    item
                    for item in text_results
                    if str(item["asset_id"]) in scope_ids
                ]
                location_results = [
                    item
                    for item in location_results
                    if str(item["asset_id"]) in scope_ids
                ]

            # One row per photo, first tier wins: a photo that both contains the
            # text and looks similar is reported as the text hit, which is the
            # stronger claim and explains why it ranked first.
            ordered: list[dict] = []
            seen_ids: set[str] = set()
            for item in (*text_results, *visual_results, *location_results):
                if item["asset_id"] in seen_ids:
                    continue
                seen_ids.add(item["asset_id"])
                ordered.append(item)

            # Keep the whole match set: the cutoff already decides what
            # belongs here, and the gallery loads result windows lazily.

            self.finished.emit(ordered, "")

        except Exception as e:
            logging.getLogger(__name__).error("Search failed: %s", e)
            self.finished.emit(None, str(e))


__all__ = [
    "SearchThread",
    "build_location_index",
    "clear_search_embedding_cache",
    "load_search_embeddings",
    "match_location_hits",
    "read_all_asset_rows",
    "session_rows",
]
