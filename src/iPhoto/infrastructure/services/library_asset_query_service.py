"""Library-scoped asset query surface for session-backed GUI reads."""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

from ...application.ports import AssetRepositoryPort
from ...cache.index_store import get_global_repository
from ...config import RECENTLY_DELETED_DIR_NAME
from ...domain.models.core import MediaType
from ...domain.models.query import AssetQuery, RELEVANCE_ORDER, SortOrder
from ...utils.logging import get_logger

_LOGGER = get_logger()
from ...path_normalizer import compute_album_path


class _ScopedLocationCacheWriter:
    """Map album-relative cache writes back to library-relative index rows."""

    def __init__(self, service: "LibraryAssetQueryService", root: Path) -> None:
        self._service = service
        self._root = Path(root)

    def update_location(self, rel: str, location: str) -> None:
        self._service.update_location_for_root(self._root, rel, location)


class LibraryAssetQueryService:
    """Own read-only asset index queries for one active library session.

    This migration adapter keeps the current index-store repository as the
    source of truth while preventing GUI modules from importing the concrete
    singleton directly.
    """

    def __init__(
        self,
        library_root: Path,
        *,
        repository_factory: Callable[[Path], AssetRepositoryPort] | None = None,
    ) -> None:
        self.library_root = Path(library_root)
        self._repository_factory = repository_factory or get_global_repository
        # Search results are queried by an explicit id list. Fetching every id on
        # each scroll window is what forced the UI to cap result counts; cache the
        # ordered rows once so the whole match set can be browsed cheaply.
        self._asset_id_rows_cache: tuple[tuple, list[dict[str, Any]]] | None = None

    def count_assets(
        self,
        root: Path,
        *,
        filter_hidden: bool = True,
        filter_params: dict[str, Any] | None = None,
    ) -> int:
        """Return the number of indexed assets under *root*."""

        return self._repository().count(
            filter_hidden=filter_hidden,
            filter_params=filter_params,
            album_path=self.album_path_for(root),
            include_subalbums=True,
        )

    def read_geometry_rows(
        self,
        root: Path,
        *,
        filter_params: dict[str, Any] | None = None,
        sort_by_date: bool = True,
        limit: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield lightweight grid rows scoped to *root*."""

        album_path = self.album_path_for(root)
        repository = self._repository()
        # `read_geometry_only` is part of AssetRepositoryPort; the old fallback
        # ladder silently loaded the whole library instead when the probe failed.
        rows = repository.read_geometry_only(
            filter_params=filter_params,
            sort_by_date=sort_by_date,
            album_path=album_path,
            include_subalbums=True,
        )
        yield from self._scoped_rows(rows, album_path, limit=limit)

    def read_asset_rows(
        self,
        root: Path,
        *,
        filter_hidden: bool = True,
    ) -> Iterator[dict[str, Any]]:
        """Yield full index rows scoped to *root*."""

        album_path = self.album_path_for(root)
        repository = self._repository()
        if album_path:
            rows = repository.read_album_assets(
                album_path,
                include_subalbums=True,
                filter_hidden=filter_hidden,
            )
        else:
            rows = repository.read_all(filter_hidden=filter_hidden)
        yield from self._scoped_rows(rows, album_path)

    def read_library_relative_asset_rows(
        self,
        root: Path,
        *,
        filter_hidden: bool = True,
        sort_by_date: bool = True,
    ) -> Iterator[dict[str, Any]]:
        """Yield full index rows for *root* with library-relative paths."""

        album_path = self.album_path_for(root)
        repository = self._repository()
        if album_path:
            rows = repository.read_album_assets(
                album_path,
                include_subalbums=True,
                sort_by_date=sort_by_date,
                filter_hidden=filter_hidden,
            )
        else:
            rows = repository.read_all(
                sort_by_date=sort_by_date,
                filter_hidden=filter_hidden,
            )
        for row in rows:
            if isinstance(row, dict):
                yield dict(row)

    def count_query_buckets(self, query: AssetQuery) -> list[tuple[int, int, int]]:
        """Return ``(year, month, count)`` buckets for an application query.

        The gallery timeline uses this to map a year to a row offset. It is a
        single ``GROUP BY`` over the index, never a full row walk, so opening the
        scrubber costs one small query instead of loading the library.
        """

        bucket_query = self._count_query(query)
        if self._requires_in_memory_query(bucket_query):
            return self._buckets_from_rows(bucket_query)

        filter_params = self._filter_params_for_query(bucket_query)
        repository = self._repository()
        try:
            return list(
                repository.count_by_year_month(
                    filter_hidden=True,
                    filter_params=filter_params,
                    album_path=bucket_query.album_path,
                    include_subalbums=bucket_query.include_subalbums,
                )
            )
        except Exception:
            _LOGGER.warning("Timeline bucket query failed; falling back to rows", exc_info=True)
            return self._buckets_from_rows(bucket_query)

    def count_query_day_buckets(self, query: AssetQuery) -> list[tuple[int, int, int, int]]:
        """Return ``(year, month, day, count)`` buckets for an application query.

        The rail falls back to day labels when the view is narrower than a few
        months (a trip album, a folder holding one month). It is the same single
        ``GROUP BY`` as the month buckets, so it costs one small aggregate per
        view change rather than a row walk.
        """

        bucket_query = self._count_query(query)
        if self._requires_in_memory_query(bucket_query):
            return self._day_buckets_from_rows(bucket_query)

        filter_params = self._filter_params_for_query(bucket_query)
        repository = self._repository()
        try:
            return list(
                repository.count_by_day(
                    filter_hidden=True,
                    filter_params=filter_params,
                    album_path=bucket_query.album_path,
                    include_subalbums=bucket_query.include_subalbums,
                )
            )
        except Exception:
            _LOGGER.warning("Timeline day bucket query failed; falling back to rows", exc_info=True)
            return self._day_buckets_from_rows(bucket_query)

    def _buckets_from_rows(self, query: AssetQuery) -> list[tuple[int, int, int]]:
        """Derive buckets by scanning rows (used for in-memory filter modes)."""

        counts: dict[tuple[int, int], int] = {}
        for row in self._filtered_query_rows(query):
            if not isinstance(row, dict):
                continue
            raw = row.get("dt") or ""
            if not isinstance(raw, str) or len(raw) < 7:
                continue
            try:
                year = int(raw[0:4])
                month = int(raw[5:7])
            except ValueError:
                continue
            counts[(year, month)] = counts.get((year, month), 0) + 1
        return [
            (year, month, count)
            for (year, month), count in sorted(counts.items(), reverse=True)
        ]

    def _day_buckets_from_rows(self, query: AssetQuery) -> list[tuple[int, int, int, int]]:
        """Derive day buckets by scanning rows (used for in-memory filter modes)."""

        counts: dict[tuple[int, int, int], int] = {}
        for row in self._filtered_query_rows(query):
            if not isinstance(row, dict):
                continue
            raw = row.get("dt") or ""
            if not isinstance(raw, str) or len(raw) < 10:
                continue
            try:
                year = int(raw[0:4])
                month = int(raw[5:7])
                day = int(raw[8:10])
            except ValueError:
                continue
            counts[(year, month, day)] = counts.get((year, month, day), 0) + 1
        return [
            (year, month, day, count)
            for (year, month, day), count in sorted(counts.items(), reverse=True)
        ]

    def count_query_assets(self, query: AssetQuery) -> int:
        """Return the number of indexed assets matching an application query."""

        if self._is_plain_asset_id_query(query):
            # The count and the rows come from the same materialised list, so the
            # scrollbar and the grid cannot disagree about the result size.
            return len(self._ordered_asset_id_rows(query))

        count_query = self._count_query(query)
        if self._requires_in_memory_query(count_query):
            return sum(1 for _row in self._filtered_query_rows(count_query))

        filter_params = self._filter_params_for_query(count_query)
        return self._repository().count(
            filter_hidden=True,
            filter_params=filter_params,
            album_path=count_query.album_path,
            include_subalbums=count_query.include_subalbums,
        )

    def read_query_asset_rows(
        self,
        root: Path,
        query: AssetQuery,
    ) -> Iterator[dict[str, Any]]:
        """Yield view-relative rows matching *query* for gallery collection reads."""

        read_query = copy.deepcopy(query)
        album_path = self.album_path_for(root)
        if self._requires_in_memory_query(read_query):
            rows = self._filtered_query_rows(read_query)
        else:
            filter_params = self._filter_params_for_query(read_query)
            rows = self._read_simple_query_rows(read_query, filter_params)

        yield from self._scoped_rows(rows, album_path)

    def read_geotagged_rows(self) -> Iterator[dict[str, Any]]:
        """Yield library-relative rows that contain GPS metadata."""

        # `read_geotagged` is part of AssetRepositoryPort; the old fallback walked
        # the entire library to filter GPS rows in Python.
        rows = self._repository().read_geotagged()
        for row in rows:
            if isinstance(row, dict):
                yield dict(row)

    def favorite_status_for_path(self, path: Path) -> bool | None:
        """Return favorite state for *path*, or None when no indexed row exists."""

        rel = self._library_relative_path(path)
        row = self._repository().get_rows_by_rels([rel]).get(rel)
        if row is None:
            return None
        return bool(row.get("is_favorite"))

    def location_cache_writer(self, root: Path) -> _ScopedLocationCacheWriter:
        """Return an object compatible with legacy asset-entry location writes."""

        return _ScopedLocationCacheWriter(self, Path(root))

    def update_location_for_root(self, root: Path, rel: str, location: str) -> None:
        """Persist a best-effort cached location for a scoped asset row."""

        library_rel = self._library_relative_rel(Path(root), rel)
        self.update_location(library_rel, location)

    def update_location(self, rel: str, location: str) -> None:
        """Persist a best-effort cached location for a library-relative row."""

        # Declared on AssetRepositoryPort; the old probe silently dropped the
        # user's location edits whenever the attribute lookup failed.
        self._repository().update_location(rel, location)

    def album_path_for(self, root: Path) -> str | None:
        """Return the album path used for index filtering.

        A path outside the library root is a root of its own (the app supports
        several). The scanner indexes those assets under their absolute path, so
        filtering has to use that same absolute path — returning ``None`` counted
        the whole library for such a root.
        """

        candidate = Path(root)
        rel = compute_album_path(candidate, self.library_root)
        if rel is not None:
            return rel
        try:
            resolved = candidate.resolve()
            library_root = Path(self.library_root).resolve() if self.library_root else None
        except OSError:
            resolved = candidate
            library_root = Path(self.library_root) if self.library_root else None
        if library_root is not None and resolved == library_root:
            return None
        return resolved.as_posix()

    def _repository(self) -> AssetRepositoryPort:
        return self._repository_factory(self.library_root)

    @staticmethod
    def _is_plain_asset_id_query(query: AssetQuery) -> bool:
        """True when *query* is only an explicit id list (semantic search results)."""

        return bool(query.asset_ids) and not (
            query.album_id
            or query.album_path
            or query.album_paths
            or query.media_types
            or query.is_favorite is not None
            or query.is_deleted is not None
            or query.has_gps is not None
            or query.date_from is not None
            or query.date_to is not None
        )

    def _ordered_asset_id_rows(self, query: AssetQuery) -> list[dict[str, Any]]:
        """Fetch, filter and sort the rows behind an explicit id list once.

        The gallery asks for a new window on every scroll. Re-querying the whole id
        list each time is what made large search result sets expensive; the ordered
        list is cached and windows are sliced from it.
        """

        ids = tuple(str(asset_id) for asset_id in query.asset_ids if asset_id)
        cache_key = (
            ids,
            query.order_by,
            query.order,
            query.is_deleted,
            query.is_favorite,
            tuple(query.media_types),
        )
        cached = self._asset_id_rows_cache
        if cached is not None and cached[0] == cache_key:
            return cached[1]

        # Filter against a copy without the id list: `_row_matches_query` rebuilds a
        # set of every id per row otherwise, which is quadratic for large searches.
        base_query = copy.copy(query)
        base_query.asset_ids = []
        rows = [
            dict(row)
            for row in self._repository().get_rows_by_ids(ids).values()
            if self._row_matches_query(row, base_query)
        ]
        if query.order_by == RELEVANCE_ORDER:
            # Rebuild the caller's order: ``get_rows_by_ids`` returns a dict keyed
            # by id, so its iteration order is the SQL result order (date), which
            # would silently replace the search worker's relevance ranking.
            by_id = {str(row.get("id")): row for row in rows}
            rows = [by_id[asset_id] for asset_id in ids if asset_id in by_id]
        else:
            rows.sort(
                key=lambda row: self._sort_key_for_query(row, query),
                reverse=self._sort_descending(query),
            )
        self._asset_id_rows_cache = (cache_key, rows)
        return rows

    def _filtered_query_rows(self, query: AssetQuery) -> Iterator[dict[str, Any]]:
        if self._is_plain_asset_id_query(query):
            return iter(
                self._slice_materialized_rows(
                    self._ordered_asset_id_rows(query), query
                )
            )

        repository = self._repository()
        if query.asset_ids:
            rows = repository.get_rows_by_ids(query.asset_ids).values()
        elif query.album_path:
            rows = repository.read_album_assets(
                query.album_path,
                include_subalbums=query.include_subalbums,
                sort_by_date=False,
                filter_hidden=False,
            )
        else:
            rows = repository.read_all(sort_by_date=False, filter_hidden=False)

        filtered = [dict(row) for row in self._filter_rows(rows, query)]
        if query.order_by == RELEVANCE_ORDER:
            position = {
                asset_id: index
                for index, asset_id in enumerate(
                    str(asset_id) for asset_id in query.asset_ids
                )
            }
            filtered.sort(key=lambda row: position.get(str(row.get("id")), len(position)))
        else:
            filtered.sort(
                key=lambda row: self._sort_key_for_query(row, query),
                reverse=self._sort_descending(query),
            )
        return iter(self._slice_materialized_rows(filtered, query))

    def _filter_rows(
        self,
        rows: Iterable[dict[str, Any]],
        query: AssetQuery,
    ) -> Iterator[dict[str, Any]]:
        for row in rows:
            if isinstance(row, dict) and self._row_matches_query(row, query):
                yield dict(row)

    def _read_simple_query_rows(
        self,
        query: AssetQuery,
        filter_params: dict[str, Any] | None,
    ) -> Iterator[dict[str, Any]]:
        repository = self._repository()
        page_offset = max(0, int(query.offset or 0))
        page_limit = None if query.limit is None else max(0, int(query.limit))
        if page_limit is not None and self._sort_by_date(query):
            rows = repository.get_assets_page(
                limit=page_limit,
                album_path=query.album_path,
                include_subalbums=query.include_subalbums,
                filter_hidden=True,
                filter_params=filter_params,
                offset=page_offset,
            )
            return iter(rows)

        if query.album_path:
            rows = repository.read_album_assets(
                query.album_path,
                include_subalbums=query.include_subalbums,
                sort_by_date=self._sort_by_date(query),
                filter_hidden=True,
                filter_params=filter_params,
            )
            return self._slice_rows(rows, query)

        rows = repository.read_all(
            sort_by_date=self._sort_by_date(query),
            filter_hidden=True,
        )
        return self._slice_rows(self._filter_rows(rows, query), query)

    def _row_matches_query(self, row: dict[str, Any], query: AssetQuery) -> bool:
        live_role = self._int_value(row.get("live_role"), default=0)
        if live_role != 0:
            return False

        if query.asset_ids:
            asset_id = row.get("id")
            if not isinstance(asset_id, str) or asset_id not in set(query.asset_ids):
                return False

        if query.album_id:
            row_album_id = row.get("album_id")
            if row_album_id is None or str(row_album_id) != query.album_id:
                return False

        parent_album_path = row.get("parent_album_path")
        parent = str(parent_album_path) if parent_album_path not in (None, "") else None
        if query.album_path:
            if query.include_subalbums:
                if parent != query.album_path and not (
                    isinstance(parent, str)
                    and parent.startswith(query.album_path.rstrip("/") + "/")
                ):
                    return False
            elif parent != query.album_path:
                return False

        if query.album_path != RECENTLY_DELETED_DIR_NAME and self._is_trash_row(row):
            return False

        if query.album_paths:
            if not self._row_matches_album_paths(row, query.album_paths):
                return False

        if query.media_types and not self._row_matches_media_types(row, query.media_types):
            return False

        if query.is_favorite is not None:
            if bool(row.get("is_favorite")) != bool(query.is_favorite):
                return False

        if query.has_gps is not None:
            has_gps = row.get("gps") is not None
            if bool(query.has_gps) != has_gps:
                return False

        row_dt = self._comparable_datetime(self._row_datetime(row))
        if query.date_from is not None:
            date_from = self._comparable_datetime(query.date_from)
            if row_dt is None or date_from is None or row_dt < date_from:
                return False
        if query.date_to is not None:
            date_to = self._comparable_datetime(query.date_to)
            if row_dt is None or date_to is None or row_dt > date_to:
                return False

        return True

    def _filter_params_for_query(self, query: AssetQuery) -> dict[str, Any] | None:
        params: dict[str, Any] = {}
        media_values = {media_type.value for media_type in query.media_types}
        if media_values == {MediaType.VIDEO.value}:
            params["media_type"] = 1
        elif media_values and media_values <= {MediaType.IMAGE.value, MediaType.PHOTO.value}:
            params["media_type"] = 0
        elif media_values == {MediaType.LIVE_PHOTO.value}:
            params["filter_mode"] = "live"

        if query.is_favorite is True:
            params["filter_mode"] = "favorites"

        if query.album_path != RECENTLY_DELETED_DIR_NAME:
            params.setdefault("exclude_path_prefix", RECENTLY_DELETED_DIR_NAME)

        return params or None

    def _requires_in_memory_query(self, query: AssetQuery) -> bool:
        if query.asset_ids or query.album_id or query.has_gps is not None:
            return True
        if query.album_paths:
            return True
        if query.date_from is not None or query.date_to is not None:
            return True
        if query.is_favorite is False:
            return True
        if query.order != SortOrder.DESC or not self._sort_by_date(query):
            return True
        media_values = {media_type.value for media_type in query.media_types}
        if not media_values:
            return False
        simple_sets = (
            {MediaType.VIDEO.value},
            {MediaType.IMAGE.value},
            {MediaType.PHOTO.value},
            {MediaType.IMAGE.value, MediaType.PHOTO.value},
            {MediaType.LIVE_PHOTO.value},
        )
        if media_values not in simple_sets:
            return True
        return query.is_favorite is True and media_values == {MediaType.LIVE_PHOTO.value}

    @staticmethod
    def _slice_rows(
        rows: Iterable[dict[str, Any]],
        query: AssetQuery,
    ) -> Iterator[dict[str, Any]]:
        start = max(0, int(query.offset or 0))
        stop = None if query.limit is None else start + max(0, int(query.limit))
        return islice(rows, start, stop)

    @staticmethod
    def _slice_materialized_rows(
        rows: list[dict[str, Any]],
        query: AssetQuery,
    ) -> list[dict[str, Any]]:
        start = max(0, int(query.offset or 0))
        if query.limit is None:
            return rows[start:]
        return rows[start : start + max(0, int(query.limit))]

    @staticmethod
    def _count_query(query: AssetQuery) -> AssetQuery:
        count_query = copy.deepcopy(query)
        count_query.offset = 0
        count_query.limit = None
        return count_query

    @staticmethod
    def _sort_by_date(query: AssetQuery) -> bool:
        return query.order_by in {"created_at", "ts", "dt"}

    @staticmethod
    def _sort_descending(query: AssetQuery) -> bool:
        return query.order == SortOrder.DESC

    def _sort_key_for_query(
        self,
        row: dict[str, Any],
        query: AssetQuery,
    ) -> tuple[Any, str]:
        order_col = {
            "created_at": "dt",
            "ts": "dt",
            "size_bytes": "bytes",
            "path": "rel",
        }.get(query.order_by, query.order_by)
        if order_col not in {"dt", "bytes", "id", "rel", "media_type", "is_favorite"}:
            order_col = "dt"
        value = row.get(order_col)
        if value is None:
            value = "" if order_col in {"dt", "id", "rel"} else -1
        return value, str(row.get("id") or "")

    @staticmethod
    def _row_matches_media_types(
        row: dict[str, Any],
        media_types: Iterable[MediaType],
    ) -> bool:
        values = {media_type.value for media_type in media_types}
        includes_live = MediaType.LIVE_PHOTO.value in values
        includes_image = bool(values & {MediaType.IMAGE.value, MediaType.PHOTO.value})
        includes_video = MediaType.VIDEO.value in values
        row_media = LibraryAssetQueryService._int_value(row.get("media_type"), default=-1)
        if includes_live and not includes_image and row.get("live_partner_rel") is not None:
            return True
        if includes_image and row_media == 0:
            return True
        if includes_video and row_media == 1:
            return True
        return False

    @staticmethod
    def _is_trash_row(row: dict[str, Any]) -> bool:
        parent = row.get("parent_album_path")
        if not isinstance(parent, str):
            return False
        trash = RECENTLY_DELETED_DIR_NAME.rstrip("/")
        return parent == trash or parent.startswith(trash + "/")

    def _row_matches_album_paths(
        self, row: dict[str, Any], album_paths: list[str]
    ) -> bool:
        """Return True if *row* falls under any path in *album_paths*.

        Uses ``parent_album_path`` (already stored in DB) to avoid expensive
        per-row ``Path.resolve()`` filesystem calls.
        """
        parent = row.get("parent_album_path")
        if isinstance(parent, str) and parent:
            parent_lower = parent.replace("\\", "/").lower()
            for p in album_paths:
                prefix = p.replace("\\", "/").rstrip("/").lower()
                if parent_lower == prefix or parent_lower.startswith(prefix + "/"):
                    return True
            return False

        # Fallback for rows without parent_album_path (should be rare).
        rel = row.get("rel")
        if not isinstance(rel, str) or not rel:
            return False
        rel_path = Path(rel)
        if rel_path.is_absolute():
            abs_path = rel_path.as_posix()
        else:
            abs_path = (self.library_root / rel_path).as_posix()
        abs_path_lower = abs_path.lower()
        for p in album_paths:
            prefix = p.replace("\\", "/").rstrip("/").lower()
            if abs_path_lower == prefix or abs_path_lower.startswith(prefix + "/"):
                return True
        return False

    @staticmethod
    def _int_value(value: Any, *, default: int) -> int:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                return default
        return default

    @staticmethod
    def _row_datetime(row: dict[str, Any]) -> datetime | None:
        dt_raw = row.get("dt")
        if isinstance(dt_raw, datetime):
            return dt_raw
        if isinstance(dt_raw, str) and dt_raw:
            try:
                return datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
            except ValueError:
                return None
        return None

    @staticmethod
    def _comparable_datetime(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def _library_relative_rel(self, root: Path, rel: str) -> str:
        album_path = self.album_path_for(root)
        if not album_path:
            return Path(rel).as_posix()
        rel_path = Path(rel).as_posix()
        prefix = album_path.rstrip("/")
        if rel_path == prefix or rel_path.startswith(prefix + "/"):
            return rel_path
        return f"{prefix}/{rel_path}"

    def _library_relative_path(self, path: Path) -> str:
        candidate = Path(path)
        if not candidate.is_absolute():
            return candidate.as_posix()
        try:
            return candidate.resolve().relative_to(self.library_root.resolve()).as_posix()
        except (OSError, ValueError):
            try:
                return candidate.relative_to(self.library_root).as_posix()
            except ValueError:
                return candidate.name

    def _scoped_rows(
        self,
        rows: Iterable[dict[str, Any]],
        album_path: str | None,
        *,
        limit: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        yielded = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            scoped = self._adjust_rel_for_album(dict(row), album_path)
            yield scoped
            yielded += 1
            if limit is not None and yielded >= limit:
                return

    @staticmethod
    def _adjust_rel_for_album(
        row: dict[str, Any],
        album_path: str | None,
    ) -> dict[str, Any]:
        if not album_path:
            return row
        rel = row.get("rel")
        if not isinstance(rel, str) or not rel:
            return row
        prefix = album_path.rstrip("/") + "/"
        if rel.startswith(prefix):
            adjusted = dict(row)
            adjusted["rel"] = rel[len(prefix):]
            return adjusted
        return row


__all__ = ["LibraryAssetQueryService"]
