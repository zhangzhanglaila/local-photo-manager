from __future__ import annotations

from pathlib import Path

from iPhoto.infrastructure.services.library_asset_operation_service import (
    LibraryAssetOperationService,
)


class _FakeLifecycleService:
    """Marker stand-in: the move planner only forwards the collaborator."""


def test_move_plan_dedupes_sources_and_rejects_same_destination(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "Library"
    album_root = library_root / "AlbumA"
    destination_root = library_root / "AlbumB"
    album_root.mkdir(parents=True)
    destination_root.mkdir()
    asset = album_root / "photo.jpg"
    asset.write_bytes(b"data")
    lifecycle = _FakeLifecycleService()
    service = LibraryAssetOperationService(
        library_root,
        lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    plan = service.plan_move_request(
        [asset, asset],
        destination_root,
        current_album_root=album_root,
    )

    assert plan.accepted is True
    assert plan.sources == [asset.resolve()]
    assert plan.source_root == album_root.resolve()
    assert plan.destination_root == destination_root.resolve()
    assert plan.asset_lifecycle_service is lifecycle

    rejected = service.plan_move_request(
        [asset],
        album_root,
        current_album_root=album_root,
    )

    assert rejected.accepted is False
    assert rejected.finished_message == "Files are already located in this album."


def test_move_plan_reports_missing_sources_and_foreign_paths(tmp_path: Path) -> None:
    library_root = tmp_path / "Library"
    album_root = library_root / "AlbumA"
    destination_root = library_root / "AlbumB"
    album_root.mkdir(parents=True)
    destination_root.mkdir()
    missing = album_root / "missing.jpg"
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"data")
    service = LibraryAssetOperationService(
        library_root,
        lifecycle_service=_FakeLifecycleService(),  # type: ignore[arg-type]
    )

    plan = service.plan_move_request(
        [missing, outside],
        destination_root,
        current_album_root=album_root,
    )

    assert plan.accepted is False
    assert plan.finished_message == "No valid files were selected for moving."
    assert f"File not found: {missing.resolve()}" in plan.errors
    assert (
        f"Path '{outside.resolve()}' is not inside the active album." in plan.errors
    )


def test_move_plan_rejects_a_destination_that_is_not_a_directory(tmp_path: Path) -> None:
    library_root = tmp_path / "Library"
    album_root = library_root / "AlbumA"
    album_root.mkdir(parents=True)
    asset = album_root / "photo.jpg"
    asset.write_bytes(b"data")
    service = LibraryAssetOperationService(
        library_root,
        lifecycle_service=_FakeLifecycleService(),  # type: ignore[arg-type]
    )

    plan = service.plan_move_request(
        [asset],
        library_root / "missing-destination",
        current_album_root=album_root,
    )

    assert plan.accepted is False
    assert plan.errors and "not a directory" in plan.errors[0]
