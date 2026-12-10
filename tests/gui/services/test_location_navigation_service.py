from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6", reason="PySide6 is required for GUI service tests")
pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets not available")

from PySide6.QtWidgets import QApplication

from iPhoto.gui.services.location_navigation_service import (
    LocationNavigationService,
)


@pytest.fixture()
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _LocationService:
    def __init__(self) -> None:
        self.assets = ["session-asset"]
        self.calls = 0

    def list_geotagged_assets(self) -> list[str]:
        self.calls += 1
        return list(self.assets)


class _Library:
    def __init__(self, root: Path) -> None:
        self._root = root
        self.location_service = _LocationService()
        self.legacy_location_calls = 0

    def root(self) -> Path:
        return self._root

    def get_geotagged_assets(self) -> list[str]:
        self.legacy_location_calls += 1
        return ["legacy-asset"]


def test_location_assets_load_prefers_session_service(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    del qapp
    library = _Library(tmp_path)
    service = LocationNavigationService(library_manager_getter=lambda: library)

    assets = service._load_location_assets(library)  # noqa: SLF001

    assert assets == ["session-asset"]
    assert library.location_service.calls == 1
    assert library.legacy_location_calls == 0


def test_request_location_assets_requires_a_bound_library(
    qapp: QApplication,
) -> None:
    del qapp
    service = LocationNavigationService(library_manager_getter=lambda: None)

    assert service.request_location_assets() is None
