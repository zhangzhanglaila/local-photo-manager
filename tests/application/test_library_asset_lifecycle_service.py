from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from iPhoto.infrastructure.services.library_asset_lifecycle_service import (
    LibraryAssetLifecycleService,
)
from iPhoto.cache.index_store import get_global_repository, reset_global_repository
from iPhoto.config import RECENTLY_DELETED_DIR_NAME


class _PairRecorder:
    def __init__(self) -> None:
        self.pair_roots: list[Path] = []

    def pair_album(self, root: Path) -> list[object]:
        self.pair_roots.append(Path(root))
        return []


def _rows(root: Path) -> dict[str, dict[str, Any]]:
    return {
        str(row["rel"]): row
        for row in get_global_repository(root).read_all(filter_hidden=False)
    }


@pytest.fixture(autouse=True)
def clean_global_repository():
    reset_global_repository()
    yield
    reset_global_repository()


def test_apply_move_reuses_cached_metadata_and_pairs_once(tmp_path: Path) -> None:
    library_root = tmp_path / "Library"
    album_a = library_root / "AlbumA"
    album_b = library_root / "AlbumB"
    album_a.mkdir(parents=True)
    album_b.mkdir()
    source = album_a / "photo.jpg"
    target = album_b / "photo.jpg"
    source.write_bytes(b"source")
    target.write_bytes(b"target")

    get_global_repository(library_root).write_rows(
        [
            {
                "rel": "AlbumA/photo.jpg",
                "id": "asset-1",
                "dt": "2024-01-01",
                "metadata": {"camera": "cached"},
            }
        ]
    )
    pair_recorder = _PairRecorder()
    service = LibraryAssetLifecycleService(
        library_root,
        scan_service=pair_recorder,  # type: ignore[arg-type]
    )

    result = service.apply_move(
        moved=[(source, target)],
        source_root=album_a,
        destination_root=album_b,
    )

    rows = _rows(library_root)
    assert result.source_index_ok is True
    assert result.destination_index_ok is True
    assert "AlbumA/photo.jpg" not in rows
    assert rows["AlbumB/photo.jpg"]["id"] == "asset-1"
    assert rows["AlbumB/photo.jpg"]["parent_album_path"] == "AlbumB"
    assert pair_recorder.pair_roots == [library_root]


def test_reconcile_missing_scan_rows_prunes_scope_after_scan_finalize(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "Library"
    album_root = library_root / "AlbumA"
    album_root.mkdir(parents=True)
    get_global_repository(library_root).write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep", "is_favorite": True},
            {"rel": "AlbumA/stale.jpg", "id": "stale"},
            {"rel": "AlbumB/other.jpg", "id": "other"},
        ]
    )
    service = LibraryAssetLifecycleService(library_root)

    removed = service.reconcile_missing_scan_rows(
        album_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
    )

    rows = _rows(library_root)
    assert removed == 1
    assert set(rows) == {"AlbumA/keep.jpg", "AlbumB/other.jpg"}
    assert bool(rows["AlbumA/keep.jpg"]["is_favorite"]) is True


def test_reconcile_missing_scan_rows_keeps_excluded_trash_rows(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "Library"
    library_root.mkdir(parents=True)
    trash_rel = f"{RECENTLY_DELETED_DIR_NAME}/photo.jpg"
    get_global_repository(library_root).write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": "AlbumA/stale.jpg", "id": "stale"},
            {"rel": trash_rel, "id": "trash", "original_rel_path": "AlbumA/photo.jpg"},
        ]
    )
    service = LibraryAssetLifecycleService(library_root)

    removed = service.reconcile_missing_scan_rows(
        library_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
        exclude_globs=[f"**/{RECENTLY_DELETED_DIR_NAME}/**"],
    )

    rows = _rows(library_root)
    assert removed == 1
    assert set(rows) == {"AlbumA/keep.jpg", trash_rel}
    assert rows[trash_rel]["original_rel_path"] == "AlbumA/photo.jpg"
