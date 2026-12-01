from __future__ import annotations

from pathlib import Path

import pytest

from iPhoto.cache.index_store import get_global_repository, reset_global_repository
from iPhoto.config import RECENTLY_DELETED_DIR_NAME
from iPhoto.index_sync_service import ensure_links, prune_index_scope


@pytest.fixture(autouse=True)
def _reset_global_repo() -> None:
    reset_global_repository()
    yield
    reset_global_repository()


def test_prune_index_scope_removes_only_rows_within_scan_prefix(tmp_path: Path) -> None:
    library_root = tmp_path / "library"
    album_a = library_root / "album-a"
    album_b = library_root / "album-b"
    album_a.mkdir(parents=True)
    album_b.mkdir(parents=True)

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "album-a/keep.jpg", "id": "keep"},
            {"rel": "album-a/stale.jpg", "id": "stale"},
            {"rel": "album-a/motion.mov", "id": "motion", "live_role": 1},
            {"rel": "album-b/other.jpg", "id": "other"},
        ]
    )

    removed = prune_index_scope(
        album_a,
        [{"rel": "album-a/keep.jpg", "id": "keep"}],
        library_root=library_root,
        repository=store,
    )

    assert removed == 2
    remaining = {row["rel"] for row in store.read_all(filter_hidden=False)}
    assert remaining == {"album-a/keep.jpg", "album-b/other.jpg"}


def test_prune_index_scope_keeps_excluded_trash_rows_during_library_rescan(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "library"
    library_root.mkdir(parents=True)
    trash_asset = library_root / RECENTLY_DELETED_DIR_NAME / "photo.jpg"
    trash_asset.parent.mkdir(parents=True)
    trash_asset.write_bytes(b"trash")

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": "AlbumA/stale.jpg", "id": "stale"},
            {"rel": f"{RECENTLY_DELETED_DIR_NAME}/photo.jpg", "id": "trash"},
        ]
    )

    removed = prune_index_scope(
        library_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
        library_root=library_root,
        repository=store,
        exclude_globs=[f"**/{RECENTLY_DELETED_DIR_NAME}/**"],
    )

    assert removed == 1
    remaining = {row["rel"] for row in store.read_all(filter_hidden=False)}
    assert remaining == {"AlbumA/keep.jpg", f"{RECENTLY_DELETED_DIR_NAME}/photo.jpg"}


def test_prune_index_scope_keeps_missing_trash_rows_during_library_rescan(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "library"
    library_root.mkdir(parents=True)

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": "AlbumA/stale.jpg", "id": "stale"},
            {"rel": f"{RECENTLY_DELETED_DIR_NAME}/photo.jpg", "id": "trash"},
        ]
    )

    removed = prune_index_scope(
        library_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
        library_root=library_root,
        repository=store,
        exclude_globs=[f"**/{RECENTLY_DELETED_DIR_NAME}/**"],
    )

    assert removed == 1
    remaining = {row["rel"] for row in store.read_all(filter_hidden=False)}
    assert remaining == {"AlbumA/keep.jpg", f"{RECENTLY_DELETED_DIR_NAME}/photo.jpg"}


def test_prune_index_scope_removes_rows_under_non_trash_excludes_during_library_rescan(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "library"
    library_root.mkdir(parents=True)
    secret_asset = library_root / "secret" / "photo.jpg"
    secret_asset.parent.mkdir(parents=True)
    secret_asset.write_bytes(b"secret")

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": "secret/photo.jpg", "id": "secret"},
        ]
    )

    removed = prune_index_scope(
        library_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
        library_root=library_root,
        repository=store,
        exclude_globs=["secret/**"],
    )

    assert removed == 1
    remaining = {row["rel"] for row in store.read_all(filter_hidden=False)}
    assert remaining == {"AlbumA/keep.jpg"}


def test_prune_index_scope_keeps_extra_root_rows_during_library_rescan(
    tmp_path: Path,
) -> None:
    """Rows of extra roots are stored with absolute rels and must survive.

    A library-root rescan can only rediscover library-relative rows. Pruning
    "everything in the index" deleted the extra roots' rows, so their next scan
    re-inserted them as ``face_status = pending`` and the People scan re-detected
    faces for the same photos on every start.
    """

    library_root = tmp_path / "library"
    library_root.mkdir(parents=True)
    extra_root = tmp_path / "extra"
    extra_root.mkdir()

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": "AlbumA/stale.jpg", "id": "stale"},
            {"rel": "D:/activities/trip/extra.jpg", "id": "extra", "face_status": "done"},
        ]
    )

    removed = prune_index_scope(
        library_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
        library_root=library_root,
        repository=store,
    )

    assert removed == 1
    remaining = {row["rel"]: row for row in store.read_all(filter_hidden=False)}
    assert set(remaining) == {"AlbumA/keep.jpg", "D:/activities/trip/extra.jpg"}
    assert remaining["D:/activities/trip/extra.jpg"]["face_status"] == "done"


def test_library_rescan_keeps_extra_root_face_status_through_its_own_scan(
    tmp_path: Path,
) -> None:
    """The full start-up cycle must not re-open the extra root's face work."""

    library_root = tmp_path / "library"
    library_root.mkdir(parents=True)
    extra_rel = "D:/activities/trip/photo.jpg"

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": extra_rel, "id": "extra", "face_status": "done", "media_type": 0},
        ]
    )

    prune_index_scope(
        library_root,
        [{"rel": "AlbumA/keep.jpg", "id": "keep"}],
        library_root=library_root,
        repository=store,
    )

    # What the extra-root scan feeds back in: the scanner always reports a
    # pending candidate, the merge is what must preserve the finished state.
    store.merge_scan_rows(
        [{"rel": extra_rel, "id": "extra", "media_type": 0, "mime": "image/jpeg"}]
    )

    row = {row["rel"]: row for row in store.read_all(filter_hidden=False)}[extra_rel]
    assert row["face_status"] == "done"


def test_prune_index_scope_of_extra_root_keeps_other_roots_and_library(
    tmp_path: Path,
) -> None:
    library_root = tmp_path / "library"
    library_root.mkdir(parents=True)
    extra_a = tmp_path / "extra-a"
    extra_b = tmp_path / "extra-b"
    extra_a.mkdir()
    extra_b.mkdir()

    rel_a_keep = f"{extra_a.resolve().as_posix()}/keep.jpg"
    rel_a_stale = f"{extra_a.resolve().as_posix()}/stale.jpg"
    rel_b = f"{extra_b.resolve().as_posix()}/other.jpg"

    store = get_global_repository(library_root)
    store.write_rows(
        [
            {"rel": "AlbumA/keep.jpg", "id": "keep"},
            {"rel": rel_a_keep, "id": "a-keep"},
            {"rel": rel_a_stale, "id": "a-stale"},
            {"rel": rel_b, "id": "b-other"},
        ]
    )

    removed = prune_index_scope(
        extra_a,
        [{"rel": rel_a_keep, "id": "a-keep"}],
        library_root=library_root,
        repository=store,
    )

    assert removed == 1
    remaining = {row["rel"] for row in store.read_all(filter_hidden=False)}
    assert remaining == {"AlbumA/keep.jpg", rel_a_keep, rel_b}


def test_ensure_links_keeps_db_live_roles_when_derived_snapshot_write_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    album_root = tmp_path / "album"
    album_root.mkdir()

    store = get_global_repository(album_root)
    store.write_rows(
        [
            {"rel": "photo.heic", "id": "photo"},
            {"rel": "motion.mov", "id": "motion"},
            {"rel": "other.jpg", "id": "other"},
        ]
    )

    rows = [
        {
            "rel": "photo.heic",
            "mime": "image/heic",
            "content_id": "CID-1",
            "dt": "2024-01-01T00:00:00Z",
        },
        {
            "rel": "motion.mov",
            "mime": "video/quicktime",
            "content_id": "CID-1",
            "dt": "2024-01-01T00:00:00Z",
            "dur": 1.5,
        },
    ]

    monkeypatch.setattr(
        "iPhoto.index_sync_service.write_links",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("disk full")),
    )

    ensure_links(album_root, rows, repository=store)

    data = {row["rel"]: row for row in store.read_all(filter_hidden=False)}
    assert data["photo.heic"]["live_partner_rel"] == "motion.mov"
    assert data["motion.mov"]["live_partner_rel"] == "photo.heic"
    assert data["motion.mov"]["live_role"] == 1
    assert data["other.jpg"]["live_partner_rel"] is None
