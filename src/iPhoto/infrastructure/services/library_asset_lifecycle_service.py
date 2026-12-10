"""Library-scoped asset lifecycle commands for asset move flows."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...application.ports import AssetRepositoryPort
from ...cache.index_store import get_global_repository
from ...errors import IPhotoError
from ...index_sync_service import prune_index_scope
from ...io.scanner_adapter import process_media_paths
from ...media_classifier import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from ...utils.logging import get_logger
from .library_scan_service import LibraryScanService
from ...utils.pathutils import paths_equal

LOGGER = get_logger()


@dataclass(frozen=True)
class AssetLifecycleResult:
    """Outcome of applying index/link side effects after file moves."""

    source_index_ok: bool = True
    destination_index_ok: bool = True
    errors: list[str] = field(default_factory=list)


class LibraryAssetLifecycleService:
    """Own the index updates that follow an asset move for one library session."""

    def __init__(
        self,
        library_root: Path | None,
        *,
        scan_service: LibraryScanService | None = None,
        repository_factory: Callable[[Path], AssetRepositoryPort] | None = None,
        media_processor: Callable[
            [Path, list[Path], list[Path]],
            Iterable[dict[str, Any]],
        ]
        | None = None,
    ) -> None:
        self.library_root = Path(library_root) if library_root is not None else None
        self._scan_service = scan_service
        self._repository_factory = repository_factory or get_global_repository
        self._media_processor = media_processor or process_media_paths

    def apply_move(
        self,
        *,
        moved: Iterable[tuple[Path, Path]],
        source_root: Path,
        destination_root: Path,
    ) -> AssetLifecycleResult:
        """Apply repository and Live Photo side effects for completed file moves."""

        moved_pairs = [(Path(source), Path(target)) for source, target in moved]
        if not moved_pairs:
            return AssetLifecycleResult()

        errors: list[str] = []
        source_index_ok = True
        destination_index_ok = True
        cached_source_rows: dict[str, dict[str, Any]] = {}

        try:
            cached_source_rows = self._remove_source_rows(
                moved_pairs,
                source_root=Path(source_root),
            )
        except (IPhotoError, sqlite3.Error, OSError) as exc:
            source_index_ok = False
            errors.append(str(exc))

        try:
            self._append_destination_rows(
                moved_pairs,
                destination_root=Path(destination_root),
                cached_source_rows=cached_source_rows,
            )
        except (IPhotoError, sqlite3.Error, OSError) as exc:
            destination_index_ok = False
            errors.append(str(exc))

        try:
            self._pair_after_move(Path(source_root))
        except IPhotoError as exc:
            errors.append(f"Failed to pair Live Photos: {exc}")

        return AssetLifecycleResult(
            source_index_ok=source_index_ok,
            destination_index_ok=destination_index_ok,
            errors=errors,
        )

    def repair_missing_asset(self, path: Path) -> Path | None:
        """Best-effort index/link repair after a missing asset load failure."""

        target = Path(path)
        rel = self._relative_for_index(target, base=target.parent)
        if rel is None:
            return None

        repository_root = self._repository_root_for_read(target.parent)
        repository = self._repository(repository_root)
        try:
            existing_row = repository.get_rows_by_rels([rel]).get(rel)
        except (IPhotoError, sqlite3.Error, OSError):
            LOGGER.warning(
                "Failed to inspect index state for missing asset %s",
                target,
                exc_info=True,
            )
            return None

        if not isinstance(existing_row, dict):
            return None

        try:
            repository.remove_rows([rel])
        except (IPhotoError, sqlite3.Error, OSError):
            LOGGER.warning(
                "Failed to remove missing asset row for %s",
                target,
                exc_info=True,
            )
            return None

        pair_root = self._pair_root_for_missing_asset(target)
        refresh_root = pair_root or target.parent
        if pair_root is not None:
            try:
                self._active_scan_service(self.library_root or pair_root).pair_album(
                    pair_root
                )
            except Exception:  # noqa: BLE001 - best-effort recovery after decoder failure
                LOGGER.warning(
                    "Failed to repair live pairing after removing missing asset %s",
                    target,
                    exc_info=True,
                )
        return refresh_root

    def reconcile_missing_scan_rows(
        self,
        root: Path,
        materialised_rows: Iterable[dict[str, Any]],
        *,
        exclude_globs: Iterable[str] | None = None,
    ) -> int:
        """Explicitly prune stale scan rows for a completed scan scope."""

        scan_root = Path(root)
        repository_root = self._repository_root_for_read(scan_root)
        repository = self._repository(repository_root)
        return prune_index_scope(
            scan_root,
            materialised_rows,
            library_root=self.library_root,
            repository=repository,
            exclude_globs=exclude_globs,
        )

    def _remove_source_rows(
        self,
        moved: list[tuple[Path, Path]],
        *,
        source_root: Path,
    ) -> dict[str, dict[str, Any]]:
        index_root = self._repository_root_for_source(source_root)
        repository = self._repository(index_root)
        rels: list[str] = []
        rel_to_original: dict[str, str] = {}

        for original, _ in moved:
            rel = self._source_relative_rel(original, source_root)
            if rel is None:
                continue
            rels.append(rel)
            rel_to_original[rel] = str(original)

        cached_source_rows: dict[str, dict[str, Any]] = {}
        if rels:
            for rel, row_data in repository.get_rows_by_rels(rels).items():
                original_str = rel_to_original.get(rel)
                if original_str:
                    cached_source_rows[original_str] = dict(row_data)
            repository.remove_rows(rels)
        return cached_source_rows

    def _append_destination_rows(
        self,
        moved: list[tuple[Path, Path]],
        *,
        destination_root: Path,
        cached_source_rows: dict[str, dict[str, Any]],
    ) -> None:
        index_root = self._repository_root_for_destination(destination_root)
        repository = self._repository(index_root)
        process_root = self._process_root(destination_root)

        reused_rows: list[dict[str, Any]] = []
        uncached_images: list[Path] = []
        uncached_videos: list[Path] = []

        for original, target in moved:
            cached = cached_source_rows.get(str(original))
            if cached:
                row = dict(cached)
                row["rel"] = self._target_rel(target, process_root)
                row["parent_album_path"] = self._parent_album_path(row["rel"])
                # ``abs`` is what the GUI resolves the asset from, so it has to
                # follow the file. Leaving the cached value pointed a moved asset
                # at its previous location.
                row["abs"] = str(target)
                reused_rows.append(row)
                continue

            suffix = target.suffix.lower()
            if suffix in IMAGE_EXTENSIONS:
                uncached_images.append(target)
            elif suffix in VIDEO_EXTENSIONS:
                uncached_videos.append(target)
            else:
                uncached_images.append(target)

        freshly_scanned: list[dict[str, Any]] = []
        if uncached_images or uncached_videos:
            freshly_scanned = [
                dict(row)
                for row in self._media_processor(
                    process_root,
                    uncached_images,
                    uncached_videos,
                )
            ]

        new_rows = reused_rows + freshly_scanned
        if new_rows:
            repository.append_rows(new_rows)

    def _pair_after_move(self, source_root: Path) -> None:
        pair_root = self.library_root or source_root
        self._active_scan_service(pair_root).pair_album(pair_root)

    def _pair_root_for_missing_asset(self, path: Path) -> Path | None:
        target = Path(path)
        if self.library_root is None:
            return target.parent
        try:
            target.resolve().relative_to(self.library_root.resolve())
        except (OSError, ValueError):
            return None
        if self._paths_equal(target.parent, self.library_root):
            return self.library_root
        return target.parent

    def _active_scan_service(self, root: Path) -> LibraryScanService:
        if self._scan_service is None:
            self._scan_service = LibraryScanService(root)
        return self._scan_service

    def _repository(self, root: Path) -> AssetRepositoryPort:
        return self._repository_factory(Path(root))

    def _repository_root_for_source(self, source_root: Path) -> Path:
        return self.library_root or Path(source_root)

    def _repository_root_for_destination(self, destination_root: Path) -> Path:
        return self.library_root or Path(destination_root)

    def _repository_root_for_read(self, root: Path) -> Path:
        return self.library_root or Path(root)

    def _process_root(self, destination_root: Path) -> Path:
        return self.library_root or Path(destination_root)

    def _relative_for_index(self, path: Path, *, base: Path) -> str | None:
        root = self.library_root or base
        relative = self._relative_to(path, root)
        return relative.as_posix() if relative is not None else None

    def _source_relative_rel(self, path: Path, source_root: Path) -> str | None:
        """Return the ``rel`` a source row is stored under."""

        return self._relative_for_index(path, base=source_root)

    def _target_rel(self, target: Path, process_root: Path) -> str:
        relative = self._relative_to(target, process_root)
        return relative.as_posix() if relative is not None else target.name

    @staticmethod
    def _parent_album_path(rel: str) -> str:
        parent = Path(rel).parent
        return parent.as_posix() if parent != Path(".") else ""

    @staticmethod
    def _relative_to(path: Path, root: Path) -> Path | None:
        try:
            return path.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            try:
                return path.relative_to(root)
            except ValueError:
                return None

    def _paths_equal(self, left, right) -> bool:
        """Delegate to the single shared comparison."""

        return paths_equal(left, right)


__all__ = ["AssetLifecycleResult", "LibraryAssetLifecycleService"]
