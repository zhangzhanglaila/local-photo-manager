"""Long-press preview must not double-rotate 180° clips, and must not probe on the
GUI thread while it decides.

``QGraphicsVideoItem`` applies the container display matrix, while the Qt6 FFmpeg
backend on Windows/Linux already delivers upright frames for 180° clips. The
detail player compensates for that; the plain preview path did not, so some Live
Photos played upside down.

The routing decision used to call ``probe_video_rotation`` inline, which is an
``ffprobe`` subprocess on a cold cache: that blocked the GUI thread for ~85 ms in
the middle of the long press (measured). It now answers from a cache-only lookup
and the surface is switched once the background probe reports 180°.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="Qt widgets are required")

from iPhoto.gui.ui.widgets import preview_window as preview_module
from iPhoto.utils import ffmpeg as ffmpeg_utils


@pytest.fixture(autouse=True)
def _clear_verdicts() -> None:
    ffmpeg_utils._ROTATION_VERDICTS.clear()
    ffmpeg_utils._probe_video_rotation_info_cached.cache_clear()


@pytest.mark.parametrize(
    ("rotation_cw", "expected"),
    [
        (180, True),
        (0, False),
        (90, False),
        (270, False),
    ],
)
def test_routing_uses_the_cached_verdict(
    monkeypatch: pytest.MonkeyPatch, rotation_cw: int, expected: bool
) -> None:
    monkeypatch.setattr(
        preview_module,
        "cached_video_rotation",
        lambda _source: (rotation_cw, 1920, 1080),
    )

    assert (
        preview_module._preview_needs_rotation_safe_surface(Path("clip.mov"))
        is expected
    )


def test_a_cold_cache_is_reported_as_unknown_not_probed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``None`` means "ask again later": the caller opens the light surface."""

    probed: list[Path] = []
    monkeypatch.setattr(
        preview_module,
        "probe_video_rotation",
        lambda source: probed.append(source) or (180, 1920, 1080),
    )
    monkeypatch.setattr(preview_module, "cached_video_rotation", lambda _source: None)

    assert preview_module._preview_needs_rotation_safe_surface(Path("clip.mov")) is None
    assert probed == [], "the routing decision must never probe inline"


def test_warm_probe_records_only_on_success(
    monkeypatch: pytest.MonkeyPatch, qapp
) -> None:
    window = preview_module.PreviewWindow()
    try:
        calls: list[Path] = []

        def _fails(source: Path):
            calls.append(source)
            raise RuntimeError("ffprobe missing")

        def _wait_for_workers() -> None:
            # ``_probe_executor`` is shared by every window, so it must not be shut
            # down here; wait until this window has no probe in flight instead.
            for _ in range(400):
                if not window._rotation_probe_pending:
                    return
                time.sleep(0.01)

        monkeypatch.setattr(preview_module, "probe_video_rotation", _fails)
        window.warm_rotation_probe(Path("clip.mov"))
        _wait_for_workers()
        assert len(calls) == 1
        # A failed warm-up must not be remembered as warm, or the next long press
        # would find the cache cold and probe on the GUI thread again.
        assert window._rotation_probe_warmed == set()

        window.warm_rotation_probe(Path("clip.mov"))
        _wait_for_workers()
        assert len(calls) == 2
    finally:
        window.deleteLater()
        qapp.processEvents()
