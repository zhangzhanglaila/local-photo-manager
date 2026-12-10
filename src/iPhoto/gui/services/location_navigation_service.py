"""GUI transport adapter for the Location navigation flow."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ...library.runtime_controller import LibraryRuntimeController


class _LocationAssetsSignals(QObject):
    finished = Signal(int, Path, object)
    error = Signal(int, Path, str)


class _LocationAssetsWorker(QRunnable):
    def __init__(
        self,
        *,
        serial: int,
        root: Path,
        load_assets: Callable[[], list],
        signals: _LocationAssetsSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._serial = int(serial)
        self._root = Path(root)
        self._load_assets = load_assets
        self._signals = signals

    def run(self) -> None:  # pragma: no cover - background Qt task
        try:
            assets = list(self._load_assets())
        except Exception as exc:  # noqa: BLE001 - best-effort UI transport
            self._signals.error.emit(self._serial, self._root, str(exc))
            return
        self._signals.finished.emit(self._serial, self._root, assets)


class LocationNavigationService(QObject):
    """Own background transport and request state for the Location flow."""

    locationAssetsLoaded = Signal(int, Path, object)
    errorRaised = Signal(str)

    def __init__(
        self,
        *,
        library_manager_getter: Callable[[], "LibraryRuntimeController | None"],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._library_manager_getter = library_manager_getter
        self._thread_pool = QThreadPool.globalInstance()
        self._location_request_serial = 0
        self._location_signals: dict[int, _LocationAssetsSignals] = {}

    def request_location_assets(self) -> tuple[int, Path] | None:
        """Load geotagged assets in the background and return the request token."""

        library = self._library_manager()
        if library is None:
            _logger.warning("request_location_assets: library is None")
            return None
        root = library.root()
        if root is None:
            _logger.warning("request_location_assets: library root is None")
            return None

        self._location_request_serial += 1
        serial = self._location_request_serial
        signals = _LocationAssetsSignals()
        signals.finished.connect(self._handle_location_assets_finished)
        signals.error.connect(self._handle_location_assets_error)
        self._location_signals[serial] = signals
        self._thread_pool.start(
            _LocationAssetsWorker(
                serial=serial,
                root=root,
                load_assets=lambda: list(self._load_location_assets(library)),
                signals=signals,
            )
        )
        return serial, root

    def _handle_location_assets_finished(
        self,
        serial: int,
        root: Path,
        assets: list,
    ) -> None:
        _logger.debug("_handle_location_assets_finished: serial=%d assets=%d", serial, len(assets))
        signals = self._location_signals.pop(int(serial), None)
        if signals is not None:
            signals.deleteLater()
        if int(serial) != self._location_request_serial:
            _logger.warning(
                "_handle_location_assets_finished: serial mismatch (got %d, expected %d)",
                serial,
                self._location_request_serial,
            )
            return
        self.locationAssetsLoaded.emit(int(serial), Path(root), list(assets))

    def _handle_location_assets_error(
        self,
        serial: int,
        _root: Path,
        message: str,
    ) -> None:
        _logger.error("_handle_location_assets_error: serial=%d message=%s", serial, message)
        signals = self._location_signals.pop(int(serial), None)
        if signals is not None:
            signals.deleteLater()
        if int(serial) != self._location_request_serial:
            return
        self.errorRaised.emit(message)

    def _load_location_assets(self, library: "LibraryRuntimeController") -> list:
        location_service = getattr(library, "location_service", None)
        list_geotagged_assets = getattr(
            location_service,
            "list_geotagged_assets",
            None,
        )
        if callable(list_geotagged_assets):
            assets = list(list_geotagged_assets())
            _logger.debug("_load_location_assets: loaded %d geotagged assets", len(assets))
            return assets
        _logger.warning("_load_location_assets: location_service not available")
        raise RuntimeError(
            "Active library session is unavailable; location queries require "
            "a bound LibrarySession."
        )

    def _library_manager(self) -> "LibraryRuntimeController | None":
        return self._library_manager_getter()


__all__ = ["LocationNavigationService"]
