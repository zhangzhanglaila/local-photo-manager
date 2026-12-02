"""The startup card: status wording, percentage clamping and theming."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="the GUI suite needs Qt")

from iPhoto.gui.ui.widgets import native_splash  # noqa: E402


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("正在加载界面…", "PREPARING WINDOW"),
        ("正在打开照片库…", "OPENING LIBRARY"),
        ("正在加载照片…", "LOADING PHOTOS"),
        ("正在检查配置…", "LOADING CONFIGURATION"),
        ("启动完成", "READY"),
        ("翻了个白眼", "PROCESSING"),
    ],
)
def test_status_line_is_localised_to_the_card_language(status: str, expected: str) -> None:
    assert native_splash._status_english(status) == expected


def test_progress_is_clamped_and_ignores_junk(qapp) -> None:
    splash = native_splash.NativeSplash()

    splash.set_progress(150)
    assert splash._target == 100.0

    splash.set_progress(-20)
    assert splash._target == 0.0

    splash.set_progress(42.5)
    assert splash._target == 42.5

    splash.set_progress("not a number")  # type: ignore[arg-type]
    assert splash._target == 42.5, "a bad value must not change the bar"


def test_dark_theme_preference_selects_the_dark_palette(monkeypatch) -> None:
    monkeypatch.setattr(native_splash, "_settings_theme", lambda: "dark")
    monkeypatch.setattr(native_splash, "_system_is_dark", lambda: False)
    assert native_splash._palette() is native_splash.DARK

    monkeypatch.setattr(native_splash, "_settings_theme", lambda: "light")
    assert native_splash._palette() is native_splash.LIGHT

    monkeypatch.setattr(native_splash, "_settings_theme", lambda: "system")
    monkeypatch.setattr(native_splash, "_system_is_dark", lambda: True)
    assert native_splash._palette() is native_splash.DARK


def test_status_text_is_kept_for_the_metadata_row(qapp) -> None:
    splash = native_splash.NativeSplash()
    splash.set_status("正在打开照片库…")
    assert splash._status == "正在打开照片库…"


def test_blend_mixes_two_colours() -> None:
    start = 0x000000
    end = 0xFFFFFF

    assert native_splash.NativeSplash._blend(start, end, 0.0) == start
    assert native_splash.NativeSplash._blend(start, end, 1.0) == end
    middle = native_splash.NativeSplash._blend(start, end, 0.5)
    assert middle == 0x7F7F7F


def test_ambient_glow_breathes_over_nine_seconds(qapp) -> None:
    """The halo follows the reference card's nine-second swell."""

    splash = native_splash.NativeSplash()
    splash._started_at = 100.0

    floor = native_splash.BREATH_FLOOR
    assert splash._breath_value(100.0) == pytest.approx(floor)
    assert splash._breath_value(100.0 + native_splash.BREATH_PERIOD_S / 2) == pytest.approx(1.0)
    assert splash._breath_value(100.0 + native_splash.BREATH_PERIOD_S) == pytest.approx(floor)

    # It has to stay a swell of the same glow, never negative or brighter than 1.
    samples = [splash._breath_value(100.0 + step * 0.37) for step in range(60)]
    assert min(samples) >= floor - 1e-6
    assert max(samples) <= 1.0 + 1e-6
    assert max(samples) - min(samples) > 0.5, "the breath has to be visible"


def test_drop_shadow_surrounds_the_card_without_touching_it(qapp) -> None:
    """The shadow is a separate layered bitmap, so its alpha has to be exact."""

    pytest.importorskip("numpy", reason="the shadow is blurred with numpy")

    splash = native_splash.NativeSplash()
    splash._scale = 1.0
    splash._colors = native_splash.LIGHT
    canvas_w, canvas_h, pixels = splash._shadow_bitmap(720, 420)

    margin = int(native_splash.SHADOW_MARGIN)
    assert (canvas_w, canvas_h) == (720 + margin * 2, 420 + margin * 2)
    assert len(pixels) == canvas_w * canvas_h * 4

    def alpha(x: int, y: int) -> int:
        return pixels[(y * canvas_w + x) * 4 + 3]

    middle_x = margin + 360
    # Nothing under the card itself: the card is opaque and covers that area.
    assert alpha(middle_x, margin + 210) == 0

    below = alpha(middle_x, margin + 420 + 4)
    above = alpha(middle_x, margin - 4)
    assert below > 0, "the shadow has to show under the card"
    # The reference's shadow is offset 12 px down, so it is stronger below.
    assert below > above
    # …and it fades out completely before the reserved margin ends.
    assert alpha(2, 2) == 0
    assert alpha(canvas_w - 2, canvas_h - 2) == 0


def test_waiting_shine_only_appears_after_a_stall(qapp) -> None:
    """Half a second without movement turns the line's highlight on."""

    splash = native_splash.NativeSplash()
    now = 500.0
    splash.set_progress(30)
    splash._last_progress_at = now
    splash._progress = 30.0

    assert splash._stalled(now + 0.1) is False
    assert splash._stalled(now + native_splash.STALL_AFTER_S + 0.05) is True

    # A new stage resets the clock, and a finished line never shines.
    before = splash._last_progress_at
    splash.set_progress(45)
    assert splash._last_progress_at >= before
    assert splash._stalled(splash._last_progress_at + 0.1) is False
    splash._progress = 100.0
    assert splash._stalled(splash._last_progress_at + 10.0) is False
