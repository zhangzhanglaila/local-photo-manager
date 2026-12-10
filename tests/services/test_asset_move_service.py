"""Unit tests for :mod:`iPhoto.gui.services.asset_move_service`."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip(
    "PySide6",
    reason="PySide6 is required for asset move service tests",
    exc_type=ImportError,
)
pytest.importorskip(
    "PySide6.QtWidgets",
    reason="Qt widgets are required for asset move service tests",
    exc_type=ImportError,
)

from PySide6.QtWidgets import QApplication

import iPhoto.infrastructure.services.library_asset_lifecycle_service as lifecycle_module
from iPhoto.utils.pathutils import resolve_asset_path
from iPhoto.infrastructure.services.library_asset_operation_service import LibraryAssetOperationService
from iPhoto.cache.index_store import IndexStore
from iPhoto.gui.services.asset_move_service import AssetMoveService
from iPhoto.gui.ui.tasks import move_worker as move_worker_module
from iPhoto.gui.ui.tasks.move_worker import MoveSignals, MoveWorker
from iPhoto.library.runtime_controller import LibraryRuntimeController


@pytest.fixture()
def qapp() -> QApplication:
    """Provide a QApplication instance shared across the module."""

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _create_service(
    *,
    task_manager,
    current_album,
    library_manager=None,
) -> AssetMoveService:
    """Convenience helper that instantiates the service under test."""

    return AssetMoveService(
        task_manager=task_manager,
        current_album_getter=current_album,
        library_manager_getter=(lambda: library_manager),
    )


class _LifecycleRecorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def apply_move(self, **kwargs):
        self.calls.append(kwargs)
        return lifecycle_module.AssetLifecycleResult()


def _build_operation_service(
    library_root: Path,
    *,
    lifecycle_service=None,
) -> LibraryAssetOperationService:
    return LibraryAssetOperationService(
        library_root,
        lifecycle_service=lifecycle_service,
    )


def test_move_assets_requires_active_album(
    mocker,
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    """No album should result in an error and a rollback of optimistic moves."""

    task_manager = mocker.MagicMock()

    service = _create_service(
        task_manager=task_manager,
        current_album=lambda: None,
    )

    errors: list[str] = []
    service.errorRaised.connect(errors.append)

    accepted = service.move_assets([tmp_path / "file.jpg"], tmp_path / "dest")

    assert accepted is False
    assert errors == ["No album is currently open."]
    task_manager.submit_task.assert_not_called()


def test_move_assets_submits_worker_and_emits_completion(
    mocker,
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    """Valid requests should produce a background worker and emit results."""

    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"data")

    task_manager = mocker.MagicMock()

    album = mocker.MagicMock()
    album.root = source_root
    lifecycle_service = _LifecycleRecorder()
    library_manager = mocker.MagicMock()
    library_manager.root.return_value = tmp_path
    library_manager.asset_operation_service = _build_operation_service(
        tmp_path,
        lifecycle_service=lifecycle_service,  # type: ignore[arg-type]
    )

    service = _create_service(
        task_manager=task_manager,
        current_album=lambda: album,
        library_manager=library_manager,
    )

    results: list[tuple[Path, Path, bool, str]] = []
    detailed_results: list[tuple] = []

    service.moveFinished.connect(
        lambda src, dest, success, message: results.append((src, dest, success, message))
    )
    # ``moveCompletedDetailed`` emits five individual arguments.  Connecting
    # the signal directly to :py:meth:`list.append` would therefore raise a
    # ``TypeError`` because the built-in expects a single object.  Wrap the
    # parameters into a tuple so the test can capture the payload safely.
    service.moveCompletedDetailed.connect(
        lambda src, dest, pairs, src_ok, dest_ok: detailed_results.append(
            (src, dest, pairs, src_ok, dest_ok)
        )
    )

    accepted = service.move_assets([asset], destination_root)

    # The task manager should receive a worker submission with a unique identifier.
    assert accepted is True
    assert task_manager.submit_task.call_count == 1
    kwargs = task_manager.submit_task.call_args.kwargs
    assert kwargs["task_id"].startswith(
        f"move:{source_root}->{destination_root}:"
    )
    worker = kwargs["worker"]
    assert isinstance(worker, MoveWorker)

    # Simulate the completion callback triggered by the background manager.
    moved_pairs = [(asset, destination_root / asset.name)]
    kwargs["on_finished"](source_root, destination_root, moved_pairs, True, True)

    assert results == [(source_root, destination_root, True, "Moved 1 item.")]
    assert len(detailed_results) == 1
    src, dest, raw_pairs, source_ok, destination_ok = detailed_results[0]
    normalized_pairs = [(Path(src_path), Path(dest_path)) for src_path, dest_path in raw_pairs]

    assert src == source_root
    assert dest == destination_root
    assert normalized_pairs == [(asset, destination_root / asset.name)]
    assert source_ok is True
    assert destination_ok is True


def test_move_assets_requires_session_when_library_is_unbound(
    mocker,
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    """Standalone album moves are rejected without a library session."""

    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"data")

    task_manager = mocker.MagicMock()
    album = mocker.MagicMock()
    album.root = source_root
    service = _create_service(
        task_manager=task_manager,
        current_album=lambda: album,
        library_manager=None,
    )
    errors: list[str] = []
    service.errorRaised.connect(errors.append)

    accepted = service.move_assets([asset], destination_root)

    assert accepted is False
    assert task_manager.submit_task.call_count == 0
    assert errors
    assert "bound LibrarySession" in errors[0]


def test_move_assets_rejects_album_outside_bound_library(
    mocker,
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    """A standalone album move should not write through the bound library service."""

    library_root = tmp_path / "Library"
    source_root = tmp_path / "StandaloneSource"
    destination_root = tmp_path / "StandaloneDestination"
    library_root.mkdir()
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"data")

    task_manager = mocker.MagicMock()
    album = mocker.MagicMock()
    album.root = source_root
    bound_lifecycle = _LifecycleRecorder()
    library_manager = mocker.MagicMock()
    library_manager.root.return_value = library_root
    library_manager.asset_operation_service = _build_operation_service(
        library_root,
        lifecycle_service=bound_lifecycle,  # type: ignore[arg-type]
    )

    service = _create_service(
        task_manager=task_manager,
        current_album=lambda: album,
        library_manager=library_manager,
    )

    accepted = service.move_assets([asset], destination_root)

    assert accepted is False
    assert task_manager.submit_task.call_count == 0
    assert bound_lifecycle.calls == []


def test_move_worker_moves_ipo_sidecar_with_media(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"image")
    edit_sidecar = source_root / "photo.ipo"
    edit_sidecar.write_text("<sidecar />")
    lifecycle = _LifecycleRecorder()

    worker = MoveWorker(
        [asset],
        source_root,
        destination_root,
        MoveSignals(),
        asset_lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    worker.run()

    moved_asset = destination_root / "photo.jpg"
    moved_sidecar = destination_root / "photo.ipo"
    assert moved_asset.exists()
    assert moved_sidecar.read_text() == "<sidecar />"
    assert not asset.exists()
    assert not edit_sidecar.exists()
    assert lifecycle.calls[0]["moved"] == [(asset.resolve(), moved_asset.resolve())]


def test_move_worker_avoids_existing_ipo_collision(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"image")
    edit_sidecar = source_root / "photo.ipo"
    edit_sidecar.write_text("source edits")
    existing_sidecar = destination_root / "photo.ipo"
    existing_sidecar.write_text("existing edits")

    worker = MoveWorker(
        [asset],
        source_root,
        destination_root,
        MoveSignals(),
        asset_lifecycle_service=_LifecycleRecorder(),  # type: ignore[arg-type]
    )

    worker.run()

    assert not (destination_root / "photo.jpg").exists()
    assert (destination_root / "photo (1).jpg").exists()
    assert (destination_root / "photo (1).ipo").read_text() == "source edits"
    assert existing_sidecar.read_text() == "existing edits"


def test_move_worker_keeps_live_photo_stem_when_sidecar_is_shared(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    still = source_root / "IMG_3686.HEIC"
    motion = source_root / "IMG_3686.MOV"
    still.write_bytes(b"still")
    motion.write_bytes(b"motion")
    edit_sidecar = source_root / "IMG_3686.ipo"
    edit_sidecar.write_text("shared edits")
    lifecycle = _LifecycleRecorder()

    worker = MoveWorker(
        [still, motion],
        source_root,
        destination_root,
        MoveSignals(),
        asset_lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    worker.run()

    moved_still = destination_root / "IMG_3686.HEIC"
    moved_motion = destination_root / "IMG_3686.MOV"
    assert moved_still.exists()
    assert moved_motion.exists()
    assert (destination_root / "IMG_3686.ipo").read_text() == "shared edits"
    assert not (destination_root / "IMG_3686 (1).MOV").exists()
    assert lifecycle.calls[0]["moved"] == [
        (still.resolve(), moved_still.resolve()),
        (motion.resolve(), moved_motion.resolve()),
    ]


def test_move_assets_passes_session_lifecycle_service(
    mocker,
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    """Move workers should receive the active session lifecycle command surface."""

    library_root = tmp_path / "Library"
    source_root = library_root / "Source"
    destination_root = library_root / "Destination"
    source_root.mkdir(parents=True)
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"data")
    lifecycle_service = _LifecycleRecorder()

    task_manager = mocker.MagicMock()
    album = mocker.MagicMock()
    album.root = source_root
    library_manager = mocker.MagicMock()
    library_manager.root.return_value = library_root
    library_manager.asset_operation_service = _build_operation_service(
        library_root,
        lifecycle_service=lifecycle_service,  # type: ignore[arg-type]
    )

    service = _create_service(
        task_manager=task_manager,
        current_album=lambda: album,
        library_manager=library_manager,
    )

    accepted = service.move_assets([asset], destination_root)

    assert accepted is True
    worker = task_manager.submit_task.call_args.kwargs["worker"]
    assert worker.asset_lifecycle_service is lifecycle_service


def test_move_from_library_root_updates_source_album_index(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moving from the library view must trim the concrete source album index."""

    library_root = tmp_path / "Library"
    album_a = library_root / "AlbumA"
    album_b = library_root / "AlbumB"
    library_root.mkdir()
    album_a.mkdir(parents=True)
    album_b.mkdir(parents=True)

    asset = album_a / "IMG_0100.JPG"
    asset.write_bytes(b"asset")

    def _fake_process_media_paths(root: Path, image_paths, video_paths):
        rows = []
        for candidate in list(image_paths) + list(video_paths):
            rel = candidate.resolve().relative_to(root).as_posix()
            rows.append({"rel": rel})
        return rows

    monkeypatch.setattr(lifecycle_module, "process_media_paths", _fake_process_media_paths)
    monkeypatch.setattr(lifecycle_module.LibraryScanService, "pair_album", lambda *_: [])

    # Pre-populate the global library-root DB (MoveWorker only uses this DB).
    IndexStore(library_root).write_rows(
        [{"rel": f"AlbumA/{asset.name}", "abs": str(asset.resolve())}]
    )

    signals = MoveSignals()
    worker = MoveWorker(
        [asset],
        library_root,
        album_b,
        signals,
        asset_lifecycle_service=lifecycle_module.LibraryAssetLifecycleService(
            library_root
        ),
    )

    worker.run()

    # The MoveWorker only uses the single global DB at library_root.
    library_rows = list(IndexStore(library_root).read_all())
    # Source row removed, destination row inserted.
    assert not any(r.get("rel") == f"AlbumA/{asset.name}" for r in library_rows)
    assert any(r.get("rel") == f"AlbumB/{asset.name}" for r in library_rows)


def test_move_worker_cleans_up_partially_copied_target_on_move_failure(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()

    source = source_root / "locked.mp4"
    source.write_bytes(b"video")

    def _copy_then_fail(src: str, dest: str) -> str:
        Path(dest).write_bytes(Path(src).read_bytes())
        raise PermissionError(32, "The process cannot access the file because it is being used by another process", src)

    monkeypatch.setattr(move_worker_module.shutil, "move", _copy_then_fail)

    worker = MoveWorker(
        [source],
        source_root,
        destination_root,
        MoveSignals(),
    )

    with pytest.raises(PermissionError):
        worker._move_into_destination(source)

    assert source.exists()
    assert not (destination_root / source.name).exists()


def test_move_worker_does_not_move_media_when_sidecar_move_fails(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"image")
    edit_sidecar = source_root / "photo.ipo"
    edit_sidecar.write_text("edits")
    lifecycle = _LifecycleRecorder()

    def _fail_sidecar_move(src: str, _dest: str) -> str:
        source_path = Path(src)
        if source_path.suffix.lower() == ".ipo":
            raise PermissionError(32, "locked", src)
        raise AssertionError("media should not move after sidecar failure")

    monkeypatch.setattr(move_worker_module.shutil, "move", _fail_sidecar_move)
    signals = MoveSignals()
    errors: list[str] = []
    finished: list[tuple[Path, Path, list, bool, bool]] = []
    signals.error.connect(errors.append)
    signals.finished.connect(
        lambda src, dest, moved, source_ok, destination_ok: finished.append(
            (src, dest, moved, source_ok, destination_ok)
        )
    )
    worker = MoveWorker(
        [asset],
        source_root,
        destination_root,
        signals,
        asset_lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    worker.run()

    assert asset.exists()
    assert edit_sidecar.exists()
    assert not (destination_root / "photo.jpg").exists()
    assert not (destination_root / "photo.ipo").exists()
    assert lifecycle.calls == []
    assert finished == [(source_root, destination_root, [], True, True)]
    assert len(errors) == 1
    assert "Could not move" in errors[0]


def test_move_worker_rolls_back_sidecar_when_media_move_fails(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "Source"
    destination_root = tmp_path / "Destination"
    source_root.mkdir()
    destination_root.mkdir()
    asset = source_root / "photo.jpg"
    asset.write_bytes(b"image")
    edit_sidecar = source_root / "photo.ipo"
    edit_sidecar.write_text("edits")
    lifecycle = _LifecycleRecorder()
    original_move = move_worker_module.shutil.move

    def _move_sidecar_then_fail_media(src: str, dest: str) -> str:
        source_path = Path(src)
        if source_path.suffix.lower() == ".ipo":
            return original_move(src, dest)
        raise PermissionError(32, "locked", src)

    monkeypatch.setattr(move_worker_module.shutil, "move", _move_sidecar_then_fail_media)
    signals = MoveSignals()
    errors: list[str] = []
    signals.error.connect(errors.append)
    worker = MoveWorker(
        [asset],
        source_root,
        destination_root,
        signals,
        asset_lifecycle_service=lifecycle,  # type: ignore[arg-type]
    )

    worker.run()

    assert asset.exists()
    assert edit_sidecar.read_text() == "edits"
    assert not (destination_root / "photo.jpg").exists()
    assert not (destination_root / "photo.ipo").exists()
    assert lifecycle.calls == []
    assert len(errors) == 1
    assert "Could not move" in errors[0]


