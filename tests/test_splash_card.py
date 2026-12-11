"""The startup card: status wording, percentage clamping and theming."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

import pytest

pytest.importorskip("PySide6.QtWidgets", reason="the GUI suite needs Qt")

from iPhoto.gui.ui.widgets import native_splash  # noqa: E402

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080


def _win32() -> tuple:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    return user32


def _wait_until_destroyed(user32, hwnd, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not user32.IsWindow(hwnd):
            return True
        time.sleep(0.02)
    return not user32.IsWindow(hwnd)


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


@pytest.mark.skipif(sys.platform != "win32", reason="the native card is Win32 only")
def test_the_card_is_not_a_topmost_window(qapp) -> None:
    """Clicking an application the card covers has to bring that application forward.

    A ``WS_EX_TOPMOST`` card outranks every other application until it is
    destroyed, which is what made the start-up card impossible to push below
    another window.
    """

    del qapp
    splash = native_splash.show_native_splash()
    if splash is None or not splash.is_visible:
        pytest.skip("the native card could not be created in this session")

    user32 = _win32()
    hwnd = splash._hwnd
    try:
        ex_style = int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
        assert not ex_style & _WS_EX_TOPMOST, "the card must not outrank other applications"
        # It still has to stay out of the taskbar and Alt-Tab.
        assert ex_style & _WS_EX_TOOLWINDOW
    finally:
        splash.close()

    assert _wait_until_destroyed(user32, hwnd), "close() has to destroy the card"


def test_close_before_the_card_exists_skips_it(qapp) -> None:
    """A caller that gives up waiting must not leave an orphaned card behind.

    ``start()`` waits three seconds for the window; the launcher falls back to the
    Qt splash when that expires. If the card had already been queued on the splash
    thread it used to appear afterwards, with nobody left to close it.
    """

    del qapp
    splash = native_splash.NativeSplash()

    def _unexpected() -> None:
        raise SystemExit("the card must not be created after close()")

    splash._create_window = _unexpected  # type: ignore[method-assign]
    splash.close()
    splash._run()

    assert splash.is_visible is False


def test_qt_fallback_card_is_not_always_on_top(qapp) -> None:
    """The Qt fallback has to follow the same Z-order rule as the native card."""

    from PySide6.QtCore import Qt

    from iPhoto.gui.ui.widgets.splash_screen import SplashScreen

    del qapp
    splash = SplashScreen()
    try:
        assert not (splash.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    finally:
        splash.close()

