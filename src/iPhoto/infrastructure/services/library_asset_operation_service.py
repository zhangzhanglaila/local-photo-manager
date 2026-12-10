"""Library-scoped planning for asset move operations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .library_asset_lifecycle_service import LibraryAssetLifecycleService
from ...utils.pathutils import paths_equal


@dataclass(frozen=True)
class AssetMovePlan:
    """Validated file-move request ready for a Qt worker to execute."""

    source_root: Path | None
    destination_root: Path | None
    sources: list[Path] = field(default_factory=list)
    asset_lifecycle_service: LibraryAssetLifecycleService | None = field(
        default=None,
        compare=False,
    )
    errors: list[str] = field(default_factory=list)
    finished_message: str | None = None
    accepted: bool = True


class LibraryAssetOperationService:
    """Prepare file operation requests for one active library session."""

    def __init__(
        self,
        library_root: Path | None,
        *,
        lifecycle_service: LibraryAssetLifecycleService | None = None,
    ) -> None:
        self.library_root = (
            self._normalize_path(Path(library_root)) if library_root else None
        )
        self._lifecycle_service = lifecycle_service or LibraryAssetLifecycleService(
            self.library_root,
        )

    @property
    def lifecycle_service(self) -> LibraryAssetLifecycleService:
        return self._lifecycle_service

    def plan_move_request(
        self,
        sources: Iterable[Path],
        destination: Path,
        *,
        current_album_root: Path | None,
    ) -> AssetMovePlan:
        """Validate and normalize a move request."""

        source_root = (
            self._normalize_path(Path(current_album_root))
            if current_album_root is not None
            else self.library_root
        )
        if source_root is None:
            return self._rejected_move(
                errors=["No album is currently open."],
            )

        try:
            destination_root = Path(destination).expanduser().resolve()
        except OSError as exc:
            return self._rejected_move(
                source_root=source_root,
                errors=[f"Invalid destination: {exc}"],
            )

        if not destination_root.exists() or not destination_root.is_dir():
            return self._rejected_move(
                source_root=source_root,
                destination_root=destination_root,
                errors=[f"Move destination is not a directory: {destination_root}"],
            )

        if self._paths_equal(destination_root, source_root):
            return self._rejected_move(
                source_root=source_root,
                destination_root=destination_root,
                finished_message="Files are already located in this album.",
            )

        normalized, errors = self._normalize_sources(
            sources,
            source_root=source_root,
        )
        if not normalized:
            return self._rejected_move(
                source_root=source_root,
                destination_root=destination_root,
                errors=errors,
                finished_message="No valid files were selected for moving.",
            )

        return AssetMovePlan(
            source_root=source_root,
            destination_root=destination_root,
            sources=normalized,
            asset_lifecycle_service=self.lifecycle_service,
            errors=errors,
            accepted=True,
        )

    def _normalize_sources(
        self,
        sources: Iterable[Path],
        *,
        source_root: Path,
    ) -> tuple[list[Path], list[str]]:
        normalized: list[Path] = []
        errors: list[str] = []
        seen: set[Path] = set()
        for raw_path in sources:
            candidate = Path(raw_path)
            try:
                resolved = candidate.resolve()
            except OSError as exc:
                errors.append(f"Could not resolve '{candidate}': {exc}")
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            if not resolved.exists():
                errors.append(f"File not found: {resolved}")
                continue
            if resolved.is_dir():
                errors.append(f"Skipping directory move attempt: {resolved.name}")
                continue
            try:
                resolved.relative_to(source_root)
            except ValueError:
                errors.append(f"Path '{resolved}' is not inside the active album.")
                continue
            normalized.append(resolved)
        return normalized, errors

    def _rejected_move(
        self,
        *,
        source_root: Path | None = None,
        destination_root: Path | None = None,
        errors: list[str] | None = None,
        finished_message: str | None = None,
    ) -> AssetMovePlan:
        return AssetMovePlan(
            source_root=source_root,
            destination_root=destination_root,
            asset_lifecycle_service=self.lifecycle_service,
            errors=list(errors or []),
            finished_message=finished_message,
            accepted=False,
        )

    @staticmethod
    def _normalize_path(path: Path) -> Path:
        try:
            return path.resolve()
        except OSError:
            return path

    @classmethod
    def _paths_equal(cls, left, right) -> bool:
        """Delegate to the single shared comparison."""

        return paths_equal(left, right)


__all__ = [
    "AssetMovePlan",
    "LibraryAssetOperationService",
]
