"""Opening a video must not run ffprobe on the GUI thread.

The startup log showed ``Slow rotation probe (13805.8 ms)`` from ``video_area``:
a click that opened a video waited on a cold probe while the startup scan held
the shared ffprobe cache, so the whole window stopped responding. These tests
pin the GUI-thread contract: read the cache, never probe, and apply the verdict
when the background probe reports it.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")
pytest.importorskip("PySide6.QtMultimedia", reason="Qt multimedia is required")

from PySide6.QtWidgets import QApplication

from iPhoto.gui.ui.widgets import video_area as video_area_module


@pytest.fixture()
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _video_area() -> "video_area_module.VideoArea":
    try:
        return video_area_module.VideoArea()
    except RuntimeError as exc:  # pragma: no cover - no multimedia runtime
        pytest.skip(str(exc))


def _quiet_loading(monkeypatch, area, *, set_rotation_calls: list) -> None:
    """Keep load_video focused on rotation: silence the player and surfaces."""

    monkeypatch.setattr(area._player, "setSource", lambda *args: None)
    monkeypatch.setattr(area._player, "setPosition", lambda *args: None)
    monkeypatch.setattr(area._player, "duration", lambda: 0)
    monkeypatch.setattr(area._renderer, "clear_frame", lambda: None)
    monkeypatch.setattr(
        area._renderer,
        "set_container_rotation",
        lambda *args: set_rotation_calls.append(args),
    )
    monkeypatch.setattr(area._renderer, "set_linux_180_hint", lambda *args: None)
    monkeypatch.setattr(
        video_area_module, "get_linux_180_prerotate_hint", lambda path: False
    )


def test_cold_rotation_probe_is_not_run_on_the_gui_thread(
    qapp: QApplication, monkeypatch
) -> None:
    """A cache miss must return immediately and be probed in the background."""

    area = _video_area()
    rotations: list[tuple] = []
    _quiet_loading(monkeypatch, area, set_rotation_calls=rotations)

    monkeypatch.setattr(video_area_module, "cached_video_rotation", lambda path: None)
    probed: list[Path] = []

    def slow_probe(path):
        probed.append(path)
        time.sleep(0.4)
        return (90, 1920, 1080, False)

    # ``probe_video_rotation`` is the old synchronous name; keep it patched too
    # so the test stays red if the blocking call is ever put back.
    monkeypatch.setattr(video_area_module, "probe_video_rotation", slow_probe, raising=False)
    monkeypatch.setattr(video_area_module, "probe_video_rotation_info", slow_probe)

    class _Future:
        def add_done_callback(self, callback) -> None:
            self.callback = callback

    submitted: list = []
    monkeypatch.setattr(
        video_area_module._ROTATION_PROBE_EXECUTOR,
        "submit",
        lambda work: submitted.append(work) or _Future(),
    )

    started = time.perf_counter()
    area.load_video(Path("/fake/video.mp4"))
    elapsed = time.perf_counter() - started

    assert elapsed < 0.2, "load_video blocked the GUI thread on a cold probe"
    assert probed == [], "the probe ran on the calling thread"
    assert len(submitted) == 1, "the cold verdict was not offloaded"


def test_cached_rotation_is_applied_immediately(
    qapp: QApplication, monkeypatch
) -> None:
    area = _video_area()
    rotations: list[tuple] = []
    _quiet_loading(monkeypatch, area, set_rotation_calls=rotations)
    monkeypatch.setattr(
        video_area_module,
        "cached_video_rotation",
        lambda path: (90, 1920, 1080),
    )
    monkeypatch.setattr(
        video_area_module._ROTATION_PROBE_EXECUTOR,
        "submit",
        lambda work: pytest.fail("a cached verdict must not probe again"),
    )

    area.load_video(Path("/fake/portrait.mov"))

    assert rotations[-1] == (90, 1920, 1080)


def test_background_verdict_updates_the_renderer(qapp: QApplication, monkeypatch) -> None:
    area = _video_area()
    rotations: list[tuple] = []
    _quiet_loading(monkeypatch, area, set_rotation_calls=rotations)
    source = Path("/fake/video.mp4")
    area._current_source = source

    area._on_rotation_probed(str(source), ((270, 1280, 720, False), 12.0))

    assert rotations[-1] == (270, 1280, 720)
    assert area._container_rotation_cw == 270
    assert area._container_raw_w == 1280

    # A verdict for a clip that is no longer open must not rotate this one.
    area._on_rotation_probed("/fake/other.mp4", ((90, 1920, 1080, False), 12.0))
    assert rotations[-1] == (270, 1280, 720)
