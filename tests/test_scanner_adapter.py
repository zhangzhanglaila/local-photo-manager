from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from iPhoto.io import scanner_adapter
from iPhoto.io.scanner_adapter import _cached_row_for_unchanged_file


def _stat(size: int, mtime_ns: int):
    return SimpleNamespace(st_size=size, st_mtime_ns=mtime_ns)


def test_cached_row_is_reused_when_size_and_mtime_match() -> None:
    cached = {"rel": "a.mov", "bytes": 10, "ts": 123, "mtime_ns": 500}

    assert _cached_row_for_unchanged_file(cached, _stat(10, 500)) is cached


def test_cached_row_is_rejected_when_mtime_changed() -> None:
    cached = {"rel": "a.mov", "bytes": 10, "ts": 123, "mtime_ns": 500}

    assert _cached_row_for_unchanged_file(cached, _stat(10, 501)) is None


def test_cached_row_is_rejected_when_size_changed() -> None:
    cached = {"rel": "a.mov", "bytes": 10, "mtime_ns": 500}

    assert _cached_row_for_unchanged_file(cached, _stat(11, 500)) is None


def test_legacy_cached_row_backfills_mtime_without_touching_ts() -> None:
    """Capture time must not decide whether a file changed.

    Videos whose QuickTime creation date differs from their copy mtime used to
    be re-probed on every launch. A legacy row (no mtime recorded) is accepted on
    a size match and stamped with the current mtime so the next scan is exact.
    """

    cached = {"rel": "a.mov", "bytes": 10, "ts": 123}

    result = _cached_row_for_unchanged_file(cached, _stat(10, 999))

    assert result is not None
    assert result is not cached
    assert result["mtime_ns"] == 999
    assert result["ts"] == 123
    assert "mtime_ns" not in cached


def test_process_media_paths_falls_back_to_minimal_row_when_metadata_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "Library"
    root.mkdir()
    asset = root / "broken.jpg"
    asset.write_bytes(b"jpeg-data")

    monkeypatch.setattr(
        scanner_adapter._metadata_provider,
        "get_metadata_batch",
        lambda paths: [],
    )
    monkeypatch.setattr(
        scanner_adapter._metadata_provider,
        "normalize_metadata",
        lambda _root, _path, _raw: (_ for _ in ()).throw(RuntimeError("exif failure")),
    )
    monkeypatch.setattr(
        scanner_adapter._thumbnail_generator,
        "generate_micro_thumbnail",
        lambda _path: None,
    )

    rows = list(scanner_adapter.process_media_paths(root, [asset], []))

    assert len(rows) == 1
    row = rows[0]
    assert row["rel"] == "broken.jpg"
    assert row["bytes"] == len(b"jpeg-data")
    assert row["mtime_ns"] == asset.stat().st_mtime_ns
    assert row["media_type"] == 0
    assert row["face_status"] == "pending"
    assert row["id"].startswith("as_")


def test_process_media_paths_keeps_row_when_thumbnail_generation_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "Library"
    root.mkdir()
    asset = root / "thumb_fail.jpg"
    asset.write_bytes(b"jpeg-data")

    monkeypatch.setattr(
        scanner_adapter._metadata_provider,
        "get_metadata_batch",
        lambda paths: [],
    )
    monkeypatch.setattr(
        scanner_adapter._metadata_provider,
        "normalize_metadata",
        lambda _root, _path, _raw: {
            "rel": "thumb_fail.jpg",
            "bytes": len(b"jpeg-data"),
            "dt": "2024-01-01T00:00:00Z",
            "ts": 1704067200000000,
            "id": "as_thumb_fail",
            "mime": "image/jpeg",
            "media_type": 0,
            "face_status": "pending",
        },
    )
    monkeypatch.setattr(
        scanner_adapter._thumbnail_generator,
        "generate_micro_thumbnail",
        lambda _path: (_ for _ in ()).throw(RuntimeError("thumb failure")),
    )

    rows = list(scanner_adapter.process_media_paths(root, [asset], []))

    assert len(rows) == 1
    row = rows[0]
    assert row["rel"] == "thumb_fail.jpg"
    assert row["id"] == "as_thumb_fail"
    assert row["face_status"] == "pending"
    assert "micro_thumbnail" not in row
