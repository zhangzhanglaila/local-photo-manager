"""Instant splash screen drawn with Win32 (ctypes only).

The Qt splash could only appear after ``import PySide6`` finished, which on a cold
boot takes up to a minute, so the window stayed invisible while the app loaded.
This module draws a WeFlow-style startup card (hairline progress line, gold dot,
percentage, letter-fill wordmark) with plain GDI calls, and animates it from its
own message loop so it never freezes while the main thread imports Qt.

If anything fails, :func:`show_native_splash` returns ``None`` and the caller
falls back to the Qt splash.
"""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Optional

_logger = logging.getLogger(__name__)

_WS_POPUP = 0x80000000
_WS_VISIBLE = 0x10000000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOACTIVATE = 0x0010
_ULW_ALPHA = 0x00000002
_CS_HREDRAW = 0x0002
_CS_VREDRAW = 0x0001
_DT_LEFT = 0x0000
_DT_RIGHT = 0x0002
_DT_CENTER = 0x0001
_DT_SINGLELINE = 0x0020
_DT_VCENTER = 0x0004
_DT_NOPREFIX = 0x0800
_WM_PAINT = 0x000F
_WM_ERASEBKGND = 0x0014
_WM_SETCURSOR = 0x0020
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_TIMER = 0x0113
#: Posted by :meth:`NativeSplash.set_progress` from the main thread.
_WM_STATE = 0x0400 + 1
#: Private: build the drop shadow once the card has been painted at least once.
_WM_SHADOW = 0x0400 + 2
#: MAKEINTRESOURCE ids; the arrow and the hourglass are used to prove which one
#: Windows would show over the card.
_IDC_ARROW = 32512
_IDC_WAIT = 32514
_SW_SHOW = 5
_SW_SHOWNOACTIVATE = 4
#: ``HWND_TOP`` raises a window to the top of the *normal* band. The card uses it
#: instead of ``HWND_TOPMOST``: a topmost window outranks every other application
#: until it is destroyed, so clicking an app the card covers could not bring that
#: app forward.
_HWND_TOP = 0
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_TRANSPARENT = 1
_TIMER_ID = 1
_TIMER_MS = 33
#: GRADIENT_FILL_RECT_V is 1; 0 is the horizontal mode.
_GRADIENT_FILL_RECT_H = 0
_GRADIENT_FILL_RECT_V = 1

WIDTH = 720
HEIGHT = 420
CORNER_RADIUS = 18

#: Layout in CSS pixels, multiplied by the DPI scale at paint time. The numbers are
#: the reference card's own (720x420 shell, 54 px padding), which is why the card
#: came out of a 640x380 / 40 px layout that hugged its edges: every element sat
#: closer to the border than the reference's flex layout puts it.
PAD = 54
HEADER_SIZE = 11.0
#: Box top for the header row; the 10 px line is centred in a 16 px box, so its
#: centre lands at 60 - the reference's header row centre (54 + half a line).
HEADER_Y = 52
BRAND_SIZE = 80.0
#: Box top for the wordmark. ``DrawTextW`` centres the 72 px line in a 1.2x box,
#: which puts the glyph tops at ~144, where the reference's centred block starts.
BRAND_Y = 136
STATUS_SIZE = 11.0
STATUS_Y = 240
#: Track top = HEIGHT - TRACK_BOTTOM_GAP; the reference's footer ends at 54 px from
#: the bottom edge and is 30 px tall.
TRACK_BOTTOM_GAP = 84
META_GAP = 12
META_SIZE = 12.0
NUMBER_SIZE = 17.0
SYMBOL_SIZE = 11.0

#: Room reserved around the card for its drop shadow, in CSS pixels. The reference
#: stacks ``0 12px 28px`` and ``0 3px 10px`` under the card; a 28 px blur reaches
#: ~1.5 sigma, so 34 px of margin holds the whole tail (12 px lower is the offset).
SHADOW_MARGIN = 34.0

#: The reference card lets its ambient glow breathe for nine seconds, fading the
#: halo between 15 % and 30 % of its tint. The halo here is stronger than that
#: (14 % at the centre), so the breath is a gentle swell of the same glow rather
#: than a fade to nothing: the card keeps its warmth and still moves.
BREATH_PERIOD_S = 9.0
BREATH_FLOOR = 0.45

#: Track height in CSS pixels. The reference draws a 2 px hairline; this card
#: carries a 3 px line, because at 2 px the bar read as too faint under the
#: large wordmark.
TRACK_HEIGHT = 3.0
#: Width of the highlight that sweeps along the finished part of the line while
#: start-up is stuck, plus how long a stall has to last before it appears.
SHINE_WIDTH = 46.0
STALL_AFTER_S = 0.5

LIGHT = {
    "card_top": 0xFAFBFD,
    "card_bottom": 0xF4F2EC,
    "border": 0xEAE2D3,
    "desc": 0x8E8A84,
    "brand": 0xD6D3D1,
    "track": 0xE7E5E4,
    "gold": 0xA88C64,
    "gold_light": 0xC3AA87,
    "gold_dark": 0x7C6340,
    # (tint, alpha of the 28 px layer, alpha of the 10 px layer): the reference's
    # gold-tinted ``0 12px 28px`` + ``0 3px 10px``.
    "shadow": (0xA88C64, 0.12, 0.06),
}

DARK = {
    "card_top": 0x101113,
    "card_bottom": 0x0A0B0D,
    "border": 0x2E2922,
    "desc": 0xA19A8F,
    "brand": 0x423D38,
    "track": 0x2D2924,
    "gold": 0xCCA87A,
    "gold_light": 0xE5D2B8,
    "gold_dark": 0x997750,
    "shadow": (0x000000, 0.45, 0.25),
}

#: Chinese statuses reported by ``gui/main.py`` mapped to the English caps line
#: the card shows in its centre, mirroring the WeFlow startup card.
_STATUS_TEXT = (
    ("加载界面", "PREPARING WINDOW"),
    ("初始化", "INITIALIZING SYSTEM"),
    ("连接扫描", "CONNECTING SERVICES"),
    ("检查配置", "LOADING CONFIGURATION"),
    ("首次配置", "PREPARING ENVIRONMENT"),
    ("打开照片库", "OPENING LIBRARY"),
    ("读取相册", "READING ALBUMS"),
    ("加载照片", "LOADING PHOTOS"),
    ("启动完成", "READY"),
)


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class _WNDCLASS(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _TRIVERTEX(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
        ("Red", ctypes.c_ushort),
        ("Green", ctypes.c_ushort),
        ("Blue", ctypes.c_ushort),
        ("Alpha", ctypes.c_ushort),
    ]


class _GRADIENT_RECT(ctypes.Structure):
    _fields_ = [("UpperLeft", ctypes.c_ulong), ("LowerRight", ctypes.c_ulong)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


#: GDI family for the light wordmark. "Segoe UI" at weight 300 gives stems that
#: render ~1.6x darker than the Qt card's ``QFont("Segoe UI", 46, Light)``.
QT_LIGHT_FACE = "Segoe UI Light"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
try:
    msimg32 = ctypes.windll.msimg32
except OSError:  # pragma: no cover - always present on Windows
    msimg32 = None

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.SetViewportOrgEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.LoadCursorW.restype = wintypes.HANDLE
user32.SetCursor.argtypes = [wintypes.HANDLE]
user32.SetCursor.restype = wintypes.HANDLE
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
user32.SetTimer.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
user32.KillTimer.argtypes = [wintypes.HWND, wintypes.UINT]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(_SIZE),
    wintypes.HDC,
    ctypes.POINTER(wintypes.POINT),
    wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION),
    wintypes.DWORD,
]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.CreatePen.restype = wintypes.HPEN
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.CreateRectRgn.restype = wintypes.HRGN
gdi32.CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.CreateRoundRectRgn.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
]
gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.Ellipse.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.Ellipse.restype = wintypes.BOOL
gdi32.GetClipRgn.argtypes = [wintypes.HDC, wintypes.HRGN]
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = wintypes.HGDIOBJ
gdi32.IntersectClipRect.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
]
gdi32.RoundRect.restype = wintypes.BOOL
gdi32.SelectClipRgn.argtypes = [wintypes.HDC, wintypes.HRGN]
gdi32.SetBkMode.restype = ctypes.c_int
gdi32.SetTextColor.restype = wintypes.COLORREF
if msimg32 is not None:
    # Every handle argument is declared. ctypes marshals an untagged HDC as a
    # 32-bit int, so a handle above 2G - which depends on the process' handle
    # table, i.e. it happens on some launches and not others - raised
    # OverflowError inside the splash thread. The card then silently failed to
    # appear and the Qt fallback was shown instead, so two launches could look
    # different.
    msimg32.GradientFill.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_TRIVERTEX),
        wintypes.ULONG,
        ctypes.POINTER(_GRADIENT_RECT),
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    msimg32.GradientFill.restype = wintypes.BOOL
    # AlphaBlend paints the soft glow: Qt draws it as a radial gradient with an
    # alpha ramp, which GDI can only reproduce through a premultiplied DIB.
    msimg32.AlphaBlend.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        _BLENDFUNCTION,
    ]
    msimg32.AlphaBlend.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SaveDC.argtypes = [wintypes.HDC]
gdi32.SaveDC.restype = ctypes.c_int
gdi32.RestoreDC.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    wintypes.LPCWSTR,
]
gdi32.CreateFontW.restype = wintypes.HFONT
gdi32.RoundRect.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int,
]
gdi32.GetTextExtentPoint32W.argtypes = [
    wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(_SIZE),
]
gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
# Untyped handlers marshal the 64-bit HDC into a 32-bit int and raise
# ``OverflowError: int too long to convert`` on the first call, which is what made
# the gradient percent silently abort the whole paint.
gdi32.PatBlt.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
]
gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.UINT,
]
user32.DrawTextW.argtypes = [
    wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT,
]
user32.DrawTextW.restype = ctypes.c_int
user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
user32.BeginPaint.restype = wintypes.HDC
user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
user32.EndPaint.restype = wintypes.BOOL
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, ctypes.c_void_p, wintypes.HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.GetDpiForSystem.restype = wintypes.UINT
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASS)]
user32.SystemParametersInfoW.argtypes = [
    wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
]
kernel32 = ctypes.windll.kernel32
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


def _settings_theme() -> str:
    """Read the saved theme preference without importing Qt or ``iPhoto``."""

    base = os.environ.get("APPDATA")
    if not base:
        return "system"
    path = Path(base) / "iPhoto" / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "system"
    theme = (data.get("ui") or {}).get("theme", "system")
    return theme if theme in {"system", "light", "dark"} else "system"


def _system_is_dark() -> bool:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except Exception:  # noqa: BLE001 - registry layout varies
        return False


def _palette() -> dict:
    mode = _settings_theme()
    dark = mode == "dark" or (mode == "system" and _system_is_dark())
    return DARK if dark else LIGHT


def _status_english(status: str) -> str:
    for needle, label in _STATUS_TEXT:
        if needle in status:
            return label
    return "PROCESSING"


class NativeSplash:
    """Handle for the Win32 splash window; call :meth:`close` once Qt is ready."""

    def __init__(self) -> None:
        self._hwnd: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        #: Set by :meth:`close`; the splash thread honours it even when the window
        #: has not been created yet, so a caller that gives up before the card
        #: appears cannot leave an orphaned top-level window behind.
        self._close_requested = False
        self._wndproc = _WNDPROC(self._on_message)
        self._class_name = "iPhotoNativeSplash"
        #: Layered window under the card that carries its drop shadow.
        self._shadow_hwnd: Optional[int] = None
        self._shadow_class = "iPhotoNativeSplashShadow"
        self._shadow_proc = _WNDPROC(self._on_shadow_message)
        self._scale = 1.0
        self._w = WIDTH
        self._h = HEIGHT
        self._colors = _palette()
        self._memdc = None
        self._backbuffer = None
        self._framedc = None
        self._framebuffer = None
        #: Static gradient + border layer. The glow is blended on top of a copy of
        #: it, so the halo can breathe without re-painting the card.
        self._gradientdc = None
        self._gradientbuffer = None
        #: Radial glow texture (per-pixel alpha) and the DC that holds it.
        self._glow_bitmap = None
        self._glow_memdc = None
        self._glow_rect: tuple[int, int, int, int] | None = None
        self._glow_tex: tuple[int, int] = (0, 0)
        #: Glow intensity of the composed background, and of the last frame drawn.
        self._breath = 1.0
        self._breath_applied = -1.0
        self._started_at = 0.0
        #: When the progress last moved, so a stall can show the travelling shine.
        self._last_progress_at = 0.0
        self._shine_phase = 0.0
        self._class_brush = None
        self._cursor = None
        self._font_cache = {}
        self._tick = 0
        #: Wordmark box of the last painted frame (x, y, width, size) and the
        #: progress it drew, used to invalidate only the strip the gold fill is
        #: about to advance over.
        self._brand_box: tuple[int, int, int, int] | None = None
        self._painted_progress = 0.0
        #: Percent drawn by the card, and the value it steps towards. The
        #: slightly damped step keeps the number moving between coarse start-up
        #: milestones without creeping continuously.
        self._progress = 0.0
        self._target = 0.0
        self._status = "正在启动…"

    # ------------------------------------------------------------------ public API
    def start(self) -> "NativeSplash":
        self._thread = threading.Thread(target=self._run, name="iPhoto-splash", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        return self

    @property
    def is_visible(self) -> bool:
        """Whether the Win32 window was actually created.

        ``show_native_splash`` cannot report a failed ``_create_window`` through
        an exception (the failure happens on the splash thread), so callers need
        a way to fall back to the Qt splash instead of waiting for a window that
        does not exist.
        """

        return bool(self._hwnd)

    def close(self) -> None:
        """Ask the splash thread to destroy the card.

        The request is remembered because ``start()`` only waits three seconds for
        the window: a caller that gives up in that window still has to be able to
        close the card, otherwise the card appeared a moment later and stayed on
        top of every application for the rest of the process' life.
        """

        self._close_requested = True
        hwnd = self._hwnd
        if hwnd:
            try:
                user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            except OSError:
                pass

    def set_status(self, text: str) -> None:
        """Update the status line (thread-safe)."""

        if text:
            self._status = text
            self._kick()

    def set_progress(self, percent: int, text: str | None = None) -> None:
        """Move the hairline towards *percent* and optionally update the text."""

        try:
            self._target = max(0.0, min(100.0, float(percent)))
        except (TypeError, ValueError):
            return
        if self._target < self._progress:
            self._progress = self._target
        # A jump *is* movement: restart the stall clock so the waiting shine does
        # not appear on the very frame a new stage lands.
        self._last_progress_at = time.monotonic()
        if text:
            self._status = text
        self._kick()

    def _kick(self) -> None:
        """Ask the splash thread to repaint; callers live on other threads."""

        hwnd = self._hwnd
        if hwnd:
            try:
                user32.PostMessageW(hwnd, _WM_STATE, 0, 0)
            except OSError:
                pass

    # ------------------------------------------------------------------- internals
    def _run(self) -> None:
        if self._close_requested:
            # The launcher already fell back to the Qt splash while this thread
            # was still starting up. Creating the card now would produce a window
            # nobody owns, which is how a start-up card ended up floating above
            # every other application.
            _logger.info(
                "native splash: close requested before the card existed; not showing it"
            )
            self._ready.set()
            return
        try:
            self._create_window()
        except Exception:  # noqa: BLE001 - cosmetic only
            self._hwnd = None
            self._ready.set()
            return
        self._ready.set()
        if self._close_requested:
            user32.PostMessageW(self._hwnd, _WM_CLOSE, 0, 0)
        _logger.info("native splash: card created")
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        _logger.info("native splash: card closed")

    def _enable_dpi_awareness(self) -> bool:
        """Make the process DPI aware; report whether it actually is.

        A DPI-unaware process has its windows stretched by Windows, so the card
        must not *also* scale its own coordinates then: the two together produce
        a blurry, oversized card. The result is therefore returned and used to
        decide whether ``_scale`` applies.
        """

        try:
            context = ctypes.c_void_p(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            if user32.SetProcessDpiAwarenessContext(context):
                return True
            # Already aware (ERROR_ACCESS_DENIED) still means "do scale".
            if ctypes.get_last_error() == 5:
                return True
        except (AttributeError, OSError):
            pass
        try:
            if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
                return True
        except (AttributeError, OSError):
            pass
        try:
            return bool(user32.SetProcessDPIAware())
        except (AttributeError, OSError):
            return False

    @staticmethod
    def _process_is_dpi_aware() -> bool:
        """Return True when Windows is not stretching this process' windows."""

        try:
            awareness = ctypes.c_int()
            ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(awareness))
            return awareness.value != 0
        except (AttributeError, OSError):
            return False

    def _work_area(self) -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    def _create_window(self) -> None:
        self._enable_dpi_awareness()
        if self._process_is_dpi_aware():
            try:
                self._scale = max(1.0, user32.GetDpiForSystem() / 96.0)
            except (AttributeError, OSError):
                self._scale = 1.0
        else:
            # Windows stretches the window for us; scaling the coordinates too
            # would render everything at 1.5x on top of that stretch.
            self._scale = 1.0
        instance = ctypes.windll.kernel32.GetModuleHandleW(None)
        wc = _WNDCLASS()
        wc.style = _CS_HREDRAW | _CS_VREDRAW
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = instance
        # Only matters for the frame the window exists before its first paint; all
        # later painting is driven by WM_PAINT and skips the erase entirely (see
        # ``_on_message``), otherwise the brush would flash over the card each
        # time the progress bar moved.
        self._class_brush = gdi32.CreateSolidBrush(self._rgb(self._colors["card_top"]))
        wc.hbrBackground = self._class_brush
        # A window without a cursor of its own keeps whatever the process' last
        # cursor was, which while the application is still starting up is the
        # hourglass the shell set - that is the busy cursor the user saw when the
        # mouse crossed the card. Owning an arrow cursor, and re-asserting it in
        # WM_SETCURSOR, keeps the card looking idle while it loads.
        self._cursor = user32.LoadCursorW(None, ctypes.c_void_p(_IDC_ARROW))
        wc.hCursor = self._cursor
        wc.lpszClassName = self._class_name
        user32.RegisterClassW(ctypes.byref(wc))

        area_x, area_y, area_w, area_h = self._work_area()
        width = int(WIDTH * self._scale)
        height = int(HEIGHT * self._scale)
        self._w, self._h = width, height
        if os.environ.get("IPHOTO_SPLASH_DEBUG"):
            try:
                Path(os.environ.get("TEMP", "."), "iphoto_splash_debug.txt").write_text(
                    f"aware={self._process_is_dpi_aware()} scale={self._scale} "
                    f"size={width}x{height} work={area_w}x{area_h}\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
        self._hwnd = user32.CreateWindowExW(
            _WS_EX_TOOLWINDOW,
            self._class_name,
            "iPhoto",
            _WS_POPUP | _WS_VISIBLE,
            area_x + (area_w - width) // 2,
            area_y + (area_h - height) // 2,
            width,
            height,
            None,
            None,
            instance,
            None,
        )
        if not self._hwnd:
            raise OSError("CreateWindowExW failed")

        # Rounded card corners without a layered window: clip the window itself.
        radius = int(CORNER_RADIUS * self._scale) * 2
        region = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        user32.SetWindowRgn(self._hwnd, region, True)

        user32.ShowWindow(self._hwnd, _SW_SHOW)
        # Top of the normal band, not topmost: the card must yield when the user
        # clicks an application underneath it, exactly like any other window.
        user32.SetWindowPos(self._hwnd, _HWND_TOP, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE)
        # Replace whatever cursor the process inherited from the shell (the
        # hourglass while the application starts) the moment the card is up.
        user32.SetCursor(self._cursor)
        self._build_background()
        user32.SetTimer(self._hwnd, _TIMER_ID, _TIMER_MS, None)

        # The shadow is built on a queued message, not here: blurring it needs
        # numpy, whose import costs ~100 ms, and doing that before the message loop
        # starts would delay the first paint of the card - the one thing this
        # splash exists to avoid.
        self._card_rect = (
            area_x + (area_w - width) // 2,
            area_y + (area_h - height) // 2,
            width,
            height,
        )
        user32.PostMessageW(self._hwnd, _WM_SHADOW, 0, 0)

    def _on_shadow_message(self, hwnd, msg, wparam, lparam):
        """The shadow window draws nothing: its pixels were pushed once."""

        return user32.DefWindowProcW(
            wintypes.HWND(hwnd),
            wintypes.UINT(msg),
            wintypes.WPARAM(wparam),
            wintypes.LPARAM(lparam),
        )

    # ------------------------------------------------------------ background
    def _create_shadow_window(self, x: int, y: int, width: int, height: int) -> None:
        """Put the reference's soft drop shadow behind the card.

        GDI cannot paint outside a window's region, and a plain popup window has no
        per-pixel alpha, so the shadow is a second, *layered* window sitting under
        the card: its pixels carry their own alpha and the desktop shows through the
        soft edges. The bitmap is blurred once and then never touched again, so the
        card's own paint path stays exactly as it was (no per-frame cost, and no
        chance of reintroducing the double image the animated version had).
        """

        if msimg32 is None:  # pragma: no cover - defensive
            return
        payload = self._shadow_bitmap(width, height)
        if payload is None:
            return
        shadow_w, shadow_h, pixels = payload
        margin = int(SHADOW_MARGIN * self._scale)

        instance = ctypes.windll.kernel32.GetModuleHandleW(None)
        wc = _WNDCLASS()
        wc.lpfnWndProc = ctypes.cast(self._shadow_proc, ctypes.c_void_p)
        wc.hInstance = instance
        wc.lpszClassName = self._shadow_class
        user32.RegisterClassW(ctypes.byref(wc))
        hwnd = user32.CreateWindowExW(
            _WS_EX_LAYERED
            | _WS_EX_TOOLWINDOW
            | _WS_EX_TRANSPARENT
            | _WS_EX_NOACTIVATE,
            self._shadow_class,
            "iPhoto",
            _WS_POPUP,
            x - margin,
            y - margin,
            shadow_w,
            shadow_h,
            None,
            None,
            instance,
            None,
        )
        if not hwnd:
            return

        screen = user32.GetDC(None)
        memdc = gdi32.CreateCompatibleDC(screen)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = shadow_w
        bmi.bmiHeader.biHeight = -shadow_h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if bitmap and bits:
            ctypes.memmove(bits, pixels, len(pixels))
            gdi32.SelectObject(memdc, bitmap)
            destination = wintypes.POINT(x - margin, y - margin)
            size = _SIZE(shadow_w, shadow_h)
            source = wintypes.POINT(0, 0)
            blend = _BLENDFUNCTION(0, 0, 255, 1)
            user32.UpdateLayeredWindow(
                hwnd,
                screen,
                ctypes.byref(destination),
                ctypes.byref(size),
                memdc,
                ctypes.byref(source),
                0,
                ctypes.byref(blend),
                _ULW_ALPHA,
            )
            gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memdc)
        user32.ReleaseDC(None, screen)

        # A layered window stays hidden until it is shown explicitly; without this
        # the shadow bitmap was pushed to a window nobody could see.
        user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
        # Directly below the card in z-order, without stealing focus.
        user32.SetWindowPos(
            hwnd,
            self._hwnd,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
        )
        self._shadow_hwnd = hwnd

    def _shadow_bitmap(self, width: int, height: int) -> tuple[int, int, bytes] | None:
        """Blur the card's rounded rect twice and return premultiplied BGRA pixels."""

        try:
            import numpy as np
        except ImportError:  # pragma: no cover - numpy ships with the app
            return None

        scale = self._scale
        margin = int(SHADOW_MARGIN * scale)
        canvas_w, canvas_h = width + margin * 2, height + margin * 2
        radius = int(CORNER_RADIUS * scale)

        mask = np.zeros((canvas_h, canvas_w), dtype=np.float32)
        mask[margin : margin + height, margin : margin + width] = 1.0
        # Carve the four corners so the shadow follows the card's rounded shape.
        if radius > 0:
            for cy in range(radius):
                for cx in range(radius):
                    if (cx - radius) ** 2 + (cy - radius) ** 2 > radius * radius:
                        for base_y, base_x in (
                            (margin, margin),
                            (margin, margin + width - radius),
                            (margin + height - radius, margin),
                            (margin + height - radius, margin + width - radius),
                        ):
                            mask[base_y + cy, base_x + cx] = 0.0

        def shift(source, dy: int):
            out = np.zeros_like(source)
            if dy >= 0:
                out[dy:, :] = source[: source.shape[0] - dy, :]
            else:
                out[:dy, :] = source[-dy:, :]
            return out

        def blur(source, box_radius: int):
            if box_radius <= 0:
                return source
            kernel = 2 * box_radius + 1
            padded = np.pad(source, ((0, 0), (box_radius, box_radius)))
            cumulative = np.cumsum(padded, axis=1, dtype=np.float32)
            cumulative = np.concatenate(
                [np.zeros((cumulative.shape[0], 1), dtype=np.float32), cumulative], axis=1
            )
            horizontal = (cumulative[:, kernel:] - cumulative[:, :-kernel]) / kernel
            padded = np.pad(horizontal, ((box_radius, box_radius), (0, 0)))
            cumulative = np.cumsum(padded, axis=0, dtype=np.float32)
            cumulative = np.concatenate(
                [np.zeros((1, cumulative.shape[1]), dtype=np.float32), cumulative], axis=0
            )
            return (cumulative[kernel:, :] - cumulative[:-kernel, :]) / kernel

        tint, far_alpha, near_alpha = self._colors["shadow"]
        # CSS blur radius ~ 2 sigma; three box blurs approximate a gaussian, so a
        # box of radius r carries sigma^2 = ((2r+1)^2 - 1) / 12 per pass.
        def sigma_radius(css_blur: float) -> int:
            sigma = css_blur / 2.0
            variance = (sigma * sigma) / 3.0
            return max(1, int(round((math.sqrt(variance * 12.0 + 1.0) - 1.0) / 2.0)))

        far = shift(mask, int(12 * scale))
        far = blur(blur(blur(far, sigma_radius(28 * scale)), sigma_radius(28 * scale)), sigma_radius(28 * scale))
        near = shift(mask, int(3 * scale))
        near = blur(blur(blur(near, sigma_radius(10 * scale)), sigma_radius(10 * scale)), sigma_radius(10 * scale))

        # Both layers are shadows of the same shape: layering them means the second
        # only adds where the first is not already opaque.
        alpha = np.clip(far * far_alpha + near * near_alpha * (1.0 - far * far_alpha), 0.0, 0.94)
        # The card itself covers this area, so its alpha does not matter; keeping it
        # clear avoids a dark ring when the card's rounded region is applied.
        alpha[margin : margin + height, margin : margin + width] *= 0.0

        red = (tint >> 16) & 0xFF
        green = (tint >> 8) & 0xFF
        blue = tint & 0xFF
        bgra = np.empty((canvas_h, canvas_w, 4), dtype=np.uint8)
        bgra[..., 0] = (blue * alpha).astype(np.uint8)
        bgra[..., 1] = (green * alpha).astype(np.uint8)
        bgra[..., 2] = (red * alpha).astype(np.uint8)
        bgra[..., 3] = (alpha * 255.0).astype(np.uint8)
        return canvas_w, canvas_h, bgra.tobytes()

    def _build_background(self) -> None:
        """Pre-render the gradient, the soft glow and the border once.

        A breathing radial glow drawn with per-frame Ellipse calls would cost
        milliseconds every frame for a 960x570 card. Rendering it into a memory
        DC once and blitting it per paint keeps the animation free: the only
        per-frame work is a BitBlt of the card plus a few text runs.
        """

        screen = user32.GetDC(self._hwnd)
        if not screen:
            return
        try:
            self._memdc = gdi32.CreateCompatibleDC(screen)
            self._backbuffer = gdi32.CreateCompatibleBitmap(screen, self._w, self._h)
            if not self._memdc or not self._backbuffer:
                return
            gdi32.SelectObject(self._memdc, self._backbuffer)
            # Second buffer: each frame is composed here (background + text) and
            # handed to the screen with one BitBlt. Painting straight onto the
            # window meant the blit of the clean background was already visible
            # while the text had not been drawn yet, so every progress update
            # blinked the labels.
            self._framedc = gdi32.CreateCompatibleDC(screen)
            self._framebuffer = gdi32.CreateCompatibleBitmap(screen, self._w, self._h)
            if self._framedc and self._framebuffer:
                gdi32.SelectObject(self._framedc, self._framebuffer)
            else:
                self._framedc = None
                self._framebuffer = None
            colours = self._colors
            s = self._scale
            if not self._started_at:
                self._started_at = time.monotonic()
                self._last_progress_at = self._started_at

            # Gradient + border live in their own layer: every breath step copies
            # this and blends the glow on top, so the card never has to be built
            # from scratch twice a second.
            self._gradientdc = gdi32.CreateCompatibleDC(screen)
            self._gradientbuffer = gdi32.CreateCompatibleBitmap(screen, self._w, self._h)
            if self._gradientdc and self._gradientbuffer:
                gdi32.SelectObject(self._gradientdc, self._gradientbuffer)
                self._vertical_gradient(
                    self._gradientdc,
                    colours["card_top"],
                    colours["card_bottom"],
                    (0, 0, self._w, self._h),
                )

                pen = gdi32.CreatePen(0, max(1, int(s)), self._rgb(colours["border"]))
                previous_pen = gdi32.SelectObject(self._gradientdc, pen)
                previous_brush = gdi32.SelectObject(self._gradientdc, gdi32.GetStockObject(5))
                gdi32.RoundRect(
                    self._gradientdc,
                    1,
                    1,
                    self._w - 1,
                    self._h - 1,
                    int(CORNER_RADIUS * s) * 2,
                    int(CORNER_RADIUS * s) * 2,
                )
                gdi32.SelectObject(self._gradientdc, previous_brush)
                gdi32.SelectObject(self._gradientdc, previous_pen)
                gdi32.DeleteObject(pen)
            else:
                self._gradientdc = None
                self._gradientbuffer = None
                # No separate layer: paint the card straight into the back buffer so
                # a failed allocation costs the breathing halo, not the whole card.
                self._vertical_gradient(
                    self._memdc,
                    colours["card_top"],
                    colours["card_bottom"],
                    (0, 0, self._w, self._h),
                )
                pen = gdi32.CreatePen(0, max(1, int(s)), self._rgb(colours["border"]))
                previous_pen = gdi32.SelectObject(self._memdc, pen)
                previous_brush = gdi32.SelectObject(self._memdc, gdi32.GetStockObject(5))
                gdi32.RoundRect(
                    self._memdc,
                    1,
                    1,
                    self._w - 1,
                    self._h - 1,
                    int(CORNER_RADIUS * s) * 2,
                    int(CORNER_RADIUS * s) * 2,
                )
                gdi32.SelectObject(self._memdc, previous_brush)
                gdi32.SelectObject(self._memdc, previous_pen)
                gdi32.DeleteObject(pen)
                self._ensure_glow(self._memdc, colours)
                self._blend_glow(self._memdc, self._breath)

            # Soft ambient glow behind the wordmark, the same radial alpha ramp
            # the Qt card paints, baked once and faded per frame.
            self._ensure_glow(self._memdc, colours)
            self._compose_background(self._breath)
            # The back buffer must stay selected in ``_memdc``: ``_paint`` blits
            # from this DC on every frame. Restoring the previous bitmap left the
            # DC holding a 1x1 placeholder, so the per-frame BitBlt copied nothing
            # and the window showed only its flat background brush - the card lost
            # the gradient and the glow, which is why it looked like a different
            # design from the Qt fallback.
        finally:
            user32.ReleaseDC(self._hwnd, screen)

    def _compose_background(self, breath: float) -> None:
        """Rebuild the static card layer with the glow at *breath* intensity."""

        if not (self._memdc and self._gradientdc):
            return
        gdi32.BitBlt(self._memdc, 0, 0, self._w, self._h, self._gradientdc, 0, 0, 0x00CC0020)
        self._blend_glow(self._memdc, breath)
        self._breath_applied = breath

    def _ensure_glow(self, hdc, colours) -> None:
        """Bake the radial glow texture (per-pixel alpha) once."""
        if self._glow_bitmap:
            return
        if msimg32 is None:  # pragma: no cover - defensive
            return
        radius_x = max(1, int(self._w * 0.46))
        radius_y = max(1, int(radius_x * 0.62))
        centre_x = self._w // 2
        centre_y = int(self._h * 0.40)

        # A quarter-size texture is enough for a ramp this soft and keeps the
        # one-off cost of the Python loop at a few milliseconds. Its aspect ratio
        # matches the destination, so the stretch is uniform.
        scale = 4
        tex_w = max(2, radius_x * 2 // scale)
        tex_h = max(2, radius_y * 2 // scale)
        step = radius_x * 2 / tex_w

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = tex_w
        bmi.bmiHeader.biHeight = -tex_h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits:
            return
        tint = colours["gold_light"]
        red = (tint >> 16) & 0xFF
        green = (tint >> 8) & 0xFF
        blue = tint & 0xFF
        buffer = (ctypes.c_ubyte * (tex_w * tex_h * 4)).from_address(bits.value)
        for row in range(tex_h):
            dy = ((row + 0.5) * step - radius_y)
            if abs(dy) >= radius_y:
                continue
            for column in range(tex_w):
                dx = (column + 0.5) * step - radius_x
                if (dx / radius_x) ** 2 + (dy / radius_y) ** 2 > 1.0:
                    continue
                alpha = 0.14 * max(0.0, 1.0 - (dx * dx + dy * dy) ** 0.5 / radius_x)
                index = (row * tex_w + column) * 4
                buffer[index] = int(blue * alpha)  # premultiplied BGRA
                buffer[index + 1] = int(green * alpha)
                buffer[index + 2] = int(red * alpha)
                buffer[index + 3] = int(alpha * 255)
        memdc = gdi32.CreateCompatibleDC(hdc)
        if not memdc:
            gdi32.DeleteObject(bitmap)
            return
        gdi32.SelectObject(memdc, bitmap)
        self._glow_bitmap = bitmap
        self._glow_memdc = memdc
        self._glow_rect = (centre_x - radius_x, centre_y - radius_y, radius_x * 2, radius_y * 2)
        self._glow_tex = (tex_w, tex_h)

    def _blend_glow(self, hdc, breath: float) -> None:
        """Alpha-blend the glow texture at *breath* (0..1) of its baked strength."""

        if not self._glow_bitmap or not self._glow_rect or msimg32 is None:
            return
        constant = max(0, min(255, int(round(breath * 255))))
        blend = _BLENDFUNCTION(0, 0, constant, 1)  # AC_SRC_OVER, per-pixel alpha
        x, y, width, height = self._glow_rect
        tex_w, tex_h = self._glow_tex
        msimg32.AlphaBlend(
            hdc, x, y, width, height, self._glow_memdc, 0, 0, tex_w, tex_h, blend
        )

    @staticmethod
    def _blend(first: int, second: int, ratio: float) -> int:
        """Mix two 0xRRGGBB colours; ``ratio`` 0 keeps *first*."""

        ratio = max(0.0, min(1.0, ratio))
        red = int(((first >> 16) & 0xFF) * (1 - ratio) + ((second >> 16) & 0xFF) * ratio)
        green = int(((first >> 8) & 0xFF) * (1 - ratio) + ((second >> 8) & 0xFF) * ratio)
        blue = int((first & 0xFF) * (1 - ratio) + (second & 0xFF) * ratio)
        return (red << 16) | (green << 8) | blue

    def _release_background(self) -> None:
        for font in self._font_cache.values():
            try:
                gdi32.DeleteObject(font)
            except OSError:
                pass
        self._font_cache.clear()
        # The DC must go before its bitmap: the bitmap stays selected in it for
        # the DC's whole life (``_paint`` blits from it), and deleting a selected
        # object fails and leaks.
        if getattr(self, "_memdc", None):
            gdi32.DeleteDC(self._memdc)
            self._memdc = None
        if getattr(self, "_backbuffer", None):
            gdi32.DeleteObject(self._backbuffer)
            self._backbuffer = None
        if getattr(self, "_framedc", None):
            gdi32.DeleteDC(self._framedc)
            self._framedc = None
        if getattr(self, "_framebuffer", None):
            gdi32.DeleteObject(self._framebuffer)
            self._framebuffer = None
        # The gradient layer and the glow texture have to go after the DCs that
        # hold them, for the same reason as the back buffer above.
        if getattr(self, "_gradientdc", None):
            gdi32.DeleteDC(self._gradientdc)
            self._gradientdc = None
        if getattr(self, "_gradientbuffer", None):
            gdi32.DeleteObject(self._gradientbuffer)
            self._gradientbuffer = None
        if getattr(self, "_glow_memdc", None):
            gdi32.DeleteDC(self._glow_memdc)
            self._glow_memdc = None
        if getattr(self, "_glow_bitmap", None):
            gdi32.DeleteObject(self._glow_bitmap)
            self._glow_bitmap = None
        if getattr(self, "_class_brush", None):
            gdi32.DeleteObject(self._class_brush)
            self._class_brush = None

    def _draw_shine(self, hdc, left: int, filled_width: int, y: int, height: int, colours) -> None:
        """Sweep a soft gold glint along the finished part of the hairline.

        The band is a three-stop horizontal gradient (gold, light, gold) that runs
        past both ends of the clip, so only its middle is visible and the highlight
        has no hard edges of its own.
        """

        width = max(12, int(SHINE_WIDTH * self._scale))
        centre = left + int(self._shine_phase * filled_width)
        start = centre - width // 2
        end = centre + width // 2
        if end <= left or start >= left + filled_width:
            return
        saved_state = gdi32.SaveDC(hdc)
        try:
            gdi32.IntersectClipRect(hdc, left, y - 2, left + filled_width, y + height + 2)
            # Two single-rect ramps instead of one mesh: ``GradientFill`` with
            # several rects rendered a flat band, while this pair produces a clean
            # gold -> light -> gold ramp (measured 168,140,100 at both ends and
            # 195,170,135 in the middle).
            for start, end, colour_from, colour_to in (
                (start, centre, colours["gold"], colours["gold_light"]),
                (centre, end, colours["gold_light"], colours["gold"]),
            ):
                verts = (_TRIVERTEX * 2)()
                for slot, (x_edge, colour) in enumerate(((start, colour_from), (end, colour_to))):
                    verts[slot].x = x_edge
                    verts[slot].y = y if slot == 0 else y + height
                    verts[slot].Red = ((colour >> 16) & 0xFF) * 257
                    verts[slot].Green = ((colour >> 8) & 0xFF) * 257
                    verts[slot].Blue = (colour & 0xFF) * 257
                    verts[slot].Alpha = 0
                gradient = (_GRADIENT_RECT * 1)()
                gradient[0].UpperLeft = 0
                gradient[0].LowerRight = 1
                msimg32.GradientFill(hdc, verts, 2, gradient, 1, _GRADIENT_FILL_RECT_H)
        finally:
            gdi32.RestoreDC(hdc, saved_state)

    def _breath_value(self, now: float) -> float:
        """Glow intensity for the current breath: 1.0 at the top of the swell.

        Matches the reference card's nine-second ambient cycle, which fades its
        halo between 15 % and 30 % of the tint. This halo is baked stronger, so the
        breath is a swell of the same glow rather than a fade to nothing.
        """

        phase = ((now - self._started_at) % BREATH_PERIOD_S) / BREATH_PERIOD_S
        wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * phase)
        return BREATH_FLOOR + (1.0 - BREATH_FLOOR) * wave

    def _stalled(self, now: float) -> bool:
        """True while start-up has not moved the line for over half a second."""

        return (
            self._progress < 100.0
            and now - self._last_progress_at > STALL_AFTER_S
        )

    def _footer_rect(self) -> wintypes.RECT:
        """Region the progress line, its dot and the percentage live in.

        Only these pixels change while start-up advances, so only they are
        invalidated. Repainting the whole 960x570 card for a 2 px bar step made the
        update read as a blink.
        """

        s = self._scale
        pad = int(PAD * s)
        track_y = self._h - int(TRACK_BOTTOM_GAP * s)
        top = track_y - int(12 * s)
        bottom = min(self._h, track_y + int(46 * s))
        return wintypes.RECT(pad - int(8 * s), top, self._w - pad + int(8 * s), bottom)

    def _invalidate_footer(self, hwnd) -> None:
        rect = self._footer_rect()
        user32.InvalidateRect(hwnd, ctypes.byref(rect), False)

    def _invalidate_progress(self, hwnd) -> None:
        """Invalidate just the pixels a progress step changes.

        That is the footer (line, dot, percentage) plus the strip of the wordmark
        the gold fill is about to advance over. Invalidating the whole card for it
        made the update flicker; invalidating only the footer left the gold fill of
        the wordmark frozen, which is what made it look removed.
        """

        self._invalidate_footer(hwnd)
        box = self._brand_box
        if not box:
            return
        brand_x, brand_y, brand_width, brand_size = box
        old = brand_width * max(0.0, min(100.0, self._painted_progress)) / 100.0
        new = brand_width * max(0.0, min(100.0, self._progress)) / 100.0
        left = brand_x + int(min(old, new)) - 2
        right = brand_x + int(max(old, new)) + 2
        if right <= left:
            return
        s = self._scale
        strip = wintypes.RECT(
            left,
            brand_y - int(12 * s),
            right,
            brand_y + int(brand_size * 1.35),
        )
        user32.InvalidateRect(hwnd, ctypes.byref(strip), False)

    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == _WM_SETCURSOR:
            # Windows asks before drawing the cursor over the card; answering with
            # our own arrow keeps the hourglass the shell set during start-up from
            # showing up whenever the mouse crosses the card.
            user32.SetCursor(self._cursor)
            return 1
        if msg == _WM_ERASEBKGND:
            # Every frame starts by blitting the pre-rendered card, which covers
            # the whole client area, so erasing first is pure flicker: Windows
            # filled the window with the flat class brush (no gradient, no glow)
            # and the real card only arrived on the following WM_PAINT, which
            # showed up as a flash each time the progress bar moved.
            return 1
        if msg == _WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == _WM_SHADOW:
            rect = getattr(self, "_card_rect", None)
            if rect and not self._shadow_hwnd:
                try:
                    self._create_shadow_window(*rect)
                except Exception:  # noqa: BLE001 - the card must survive it
                    self._shadow_hwnd = None
            return 0
        if msg == _WM_STATE:
            # A stage change can touch any text, so redraw everything; this happens
            # a handful of times per start-up, unlike the per-frame progress step.
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == _WM_TIMER:
            # Step towards the last milestone between the coarse start-up stages,
            # at half the timer rate: the reference card advances the bar in
            # visible steps rather than a continuous creep, and halving the paint
            # rate keeps the cost down while the main thread is still importing.
            self._tick += 1
            now = time.monotonic()
            breath = self._breath_value(now)
            if abs(breath - self._breath_applied) >= 0.02:
                # Recompose the glow layer and redraw the card: the ambient halo
                # breathing is what keeps the card from looking like a static
                # bitmap while a slow stage runs.
                self._compose_background(breath)
                user32.InvalidateRect(hwnd, None, False)
            should_paint = self._tick % 2 == 0
            if self._progress < self._target and should_paint:
                before = self._progress
                self._progress = min(
                    self._target,
                    self._progress + max(0.4, (self._target - self._progress) * 0.24),
                )
                if self._progress > before:
                    self._last_progress_at = now
            if should_paint:
                if self._stalled(now):
                    # Nothing is moving, so the finished part of the line carries a
                    # travelling highlight instead - the reference's "waiting" state.
                    self._shine_phase = (
                        (now - self._last_progress_at - STALL_AFTER_S) / 2.0
                    ) % 1.0
                    self._invalidate_footer(hwnd)
                else:
                    self._invalidate_progress(hwnd)
            return 0
        if msg == _WM_CLOSE:
            user32.KillTimer(hwnd, _TIMER_ID)
            user32.DestroyWindow(hwnd)
            return 0
        if msg == _WM_DESTROY:
            if self._shadow_hwnd:
                try:
                    user32.DestroyWindow(self._shadow_hwnd)
                except OSError:
                    pass
                self._shadow_hwnd = None
            self._release_background()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(
            wintypes.HWND(hwnd),
            wintypes.UINT(msg),
            wintypes.WPARAM(wparam),
            wintypes.LPARAM(lparam),
        )

    # ---------------------------------------------------------------- drawing
    @staticmethod
    def _rgb(colour: int) -> int:
        """COLORREF (0x00BBGGRR) from a 0xRRGGBB constant."""

        red = (colour >> 16) & 0xFF
        green = (colour >> 8) & 0xFF
        blue = colour & 0xFF
        return red | (green << 8) | (blue << 16)

    def _fill_rect(self, hdc, colour: int, rect: tuple[int, int, int, int]) -> None:
        brush = gdi32.CreateSolidBrush(self._rgb(colour))
        old = gdi32.SelectObject(hdc, brush)
        # A solid fill must not inherit the DC's pen: the stock pen is a 1 px
        # black line, and ``RoundRect``/``Ellipse`` outline with it, which drew a
        # black box around the hairline track and the gold dot.
        old_pen = gdi32.SelectObject(hdc, gdi32.GetStockObject(8))  # NULL_PEN
        gdi32.RoundRect(hdc, rect[0], rect[1], rect[2], rect[3], 0, 0)
        gdi32.SelectObject(hdc, old_pen)
        gdi32.SelectObject(hdc, old)
        gdi32.DeleteObject(brush)

    def _vertical_gradient(self, hdc, top: int, bottom: int, rect: tuple[int, int, int, int]) -> None:
        """Fill *rect* with a top→bottom gradient using GDI's GradientFill."""

        if msimg32 is None:  # pragma: no cover - defensive
            self._fill_rect(hdc, top, rect)
            return
        verts = (_TRIVERTEX * 2)()
        verts[0].x = rect[0]
        verts[0].y = rect[1]
        verts[0].Red = ((top >> 16) & 0xFF) * 257
        verts[0].Green = ((top >> 8) & 0xFF) * 257
        verts[0].Blue = (top & 0xFF) * 257
        verts[0].Alpha = 0
        verts[1].x = rect[2]
        verts[1].y = rect[3]
        verts[1].Red = ((bottom >> 16) & 0xFF) * 257
        verts[1].Green = ((bottom >> 8) & 0xFF) * 257
        verts[1].Blue = (bottom & 0xFF) * 257
        verts[1].Alpha = 0
        gradient = (_GRADIENT_RECT * 1)()
        gradient[0].UpperLeft = 0
        gradient[0].LowerRight = 1
        msimg32.GradientFill(hdc, verts, 2, gradient, 1, _GRADIENT_FILL_RECT_V)

    def _font(self, hdc, size: int, colour: int, *, weight: int = 400):
        """Select a cached font and set the text colour.

        Creating a font per drawn line cost ~2.5 ms per frame (the 64 px
        wordmark font dominates); the card keeps a handful of sizes, so they are
        created once and reused for the lifetime of the window.
        """

        key = (int(size), int(weight))
        font = self._font_cache.get(key)
        if font is None:
            # ANTIALIASED_QUALITY (4) rather than the default ClearType: the Qt
            # card renders greyscale antialiasing, and subpixel rendering here made
            # every label look bolder than the reference. QT_LIGHT_FACE is a
            # different family, not a weight of "Segoe UI": asking GDI for weight
            # 300 gave synthetic semibold-looking stems that were 1.6x darker than
            # the Qt wordmark.
            face = QT_LIGHT_FACE if weight <= 300 else "Segoe UI"
            font = gdi32.CreateFontW(
                -int(size), 0, 0, 0, 400 if weight <= 300 else weight, 0, 0, 0, 0, 0, 0, 4, 0, face
            )
            self._font_cache[key] = font
        old = gdi32.SelectObject(hdc, font)
        gdi32.SetTextColor(hdc, self._rgb(colour))
        return font, old

    def _measure(self, hdc, text: str) -> int:
        size = _SIZE()
        gdi32.GetTextExtentPoint32W(hdc, text, len(text), ctypes.byref(size))
        return size.cx

    def _draw_text(
        self,
        hdc,
        text: str,
        x: int,
        y: int,
        size: int,
        colour: int,
        *,
        weight: int = 400,
        align: str = "left",
        right: int | None = None,
        spaced: bool = False,
    ) -> None:
        """Draw one line; *spaced* widens the tracking like the reference card."""

        if spaced:
            text = " ".join(text)
        font, old = self._font(hdc, size, colour, weight=weight)
        try:
            if align == "right" and right is not None:
                rect = wintypes.RECT(x, y, right, y + int(size * 1.6))
                flags = _DT_RIGHT | _DT_SINGLELINE | _DT_VCENTER | _DT_NOPREFIX
            elif align == "center":
                rect = wintypes.RECT(x, y, right if right is not None else self._w, y + int(size * 1.6))
                flags = _DT_CENTER | _DT_SINGLELINE | _DT_VCENTER | _DT_NOPREFIX
            else:
                rect = wintypes.RECT(x, y, self._w - int(24 * self._scale), y + int(size * 1.6))
                flags = _DT_LEFT | _DT_SINGLELINE | _DT_VCENTER | _DT_NOPREFIX
            user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), flags)
        finally:
            gdi32.SelectObject(hdc, old)

    def _draw_gradient_text(
        self,
        hdc,
        text: str,
        x: int,
        y: int,
        size: int,
        top: int,
        middle: int,
        bottom: int,
        *,
        weight: int = 300,
    ) -> None:
        """Draw *text* filled with a vertical three-stop gradient.

        The reference card clips a ``linear-gradient`` to the percentage digits, so
        they run from champagne at the top to bronze at the bottom while the label
        beside them stays flat grey. GDI cannot fill glyphs with a gradient, so the
        string is rendered once into a small 32-bit section as a white mask; each
        mask pixel's brightness becomes the alpha of an already pre-multiplied
        gradient colour, and the whole block is alpha-blended in one call. The
        digits are ~20 px wide, so the Python loop is a few hundred pixels.
        """

        if msimg32 is None:  # pragma: no cover - defensive
            self._draw_text(hdc, text, x, y, size, middle, weight=weight)
            return
        _, old = self._font(hdc, size, 0xFFFFFF, weight=weight)
        width = self._measure(hdc, text) + 2
        gdi32.SelectObject(hdc, old)
        height = max(1, int(size * 1.6)) + 2
        if width < 2 or height < 2:
            return

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits:
            self._draw_text(hdc, text, x, y, size, middle, weight=weight)
            return
        memdc = gdi32.CreateCompatibleDC(hdc)
        try:
            previous = gdi32.SelectObject(memdc, bitmap)
            # White glyphs on black: the mask's brightness is the glyph coverage.
            gdi32.PatBlt(memdc, 0, 0, width, height, 0x00000042)  # BLACKNESS
            gdi32.SetBkMode(memdc, _TRANSPARENT)
            mask_font, mask_old = self._font(memdc, size, 0xFFFFFF, weight=weight)
            rect = wintypes.RECT(0, 0, width, height)
            user32.DrawTextW(
                memdc,
                text,
                -1,
                ctypes.byref(rect),
                _DT_LEFT | _DT_SINGLELINE | _DT_VCENTER | _DT_NOPREFIX,
            )
            gdi32.SelectObject(memdc, mask_old)

            buffer = (ctypes.c_ubyte * (width * height * 4)).from_address(bits.value)
            # Gradient per row, so a row's colour only has to be computed once.
            for row in range(height):
                ratio = row / max(1, height - 1)
                if ratio < 0.5:
                    colour = self._blend(top, middle, ratio * 2.0)
                else:
                    colour = self._blend(middle, bottom, (ratio - 0.5) * 2.0)
                red = (colour >> 16) & 0xFF
                green = (colour >> 8) & 0xFF
                blue = colour & 0xFF
                offset = row * width * 4
                for column in range(width):
                    index = offset + column * 4
                    alpha = buffer[index]
                    if not alpha:
                        continue
                    buffer[index] = (blue * alpha) // 255
                    buffer[index + 1] = (green * alpha) // 255
                    buffer[index + 2] = (red * alpha) // 255
                    buffer[index + 3] = alpha

            blend = _BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, per-pixel alpha
            msimg32.AlphaBlend(
                hdc, x, y, width, height, memdc, 0, 0, width, height, blend
            )
            gdi32.SelectObject(memdc, previous)
        finally:
            gdi32.DeleteDC(memdc)
            gdi32.DeleteObject(bitmap)

    def _draw_brand(self, hdc, letters: str, x: int, y: int, size: int, colour: int) -> int:
        """Draw the wordmark as one run; returns its advance width.

        Letter-by-letter drawing was there to add tracking, which the reference
        card does not use. It also made the wordmark heavier than the Qt one (the
        letter boxes overlapped once the tracking went negative, so ClearType
        blended the same edges twice) - one ``DrawTextW`` call matches the Qt
        card, which also draws the string in a single pass.
        """

        font, old = self._font(hdc, size, colour, weight=300)
        try:
            width = self._measure(hdc, letters)
            rect = wintypes.RECT(x, y, x + width + int(size * 0.2), y + int(size * 1.2))
            user32.DrawTextW(
                hdc,
                letters,
                -1,
                ctypes.byref(rect),
                _DT_LEFT | _DT_SINGLELINE | _DT_VCENTER | _DT_NOPREFIX,
            )
            return width
        finally:
            gdi32.SelectObject(hdc, old)

    def _paint(self, hwnd) -> None:
        ps = _PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            # Compose the whole frame in the offscreen buffer and put it on screen
            # with a single BitBlt at the end: drawing onto the window left the
            # blitted background - without any text - visible for the few
            # milliseconds the text runs took, so the card blinked on every
            # progress update.
            canvas = self._framedc if self._framedc else hdc
            gdi32.SetBkMode(canvas, _TRANSPARENT)
            colours = self._colors
            s = self._scale

            # The gradient, the ambient glow and the border are static: blit the
            # pre-rendered card instead of painting them again every frame.
            if self._memdc and self._backbuffer:
                gdi32.BitBlt(canvas, 0, 0, self._w, self._h, self._memdc, 0, 0, 0x00CC0020)
            else:
                self._vertical_gradient(
                    canvas, colours["card_top"], colours["card_bottom"], (0, 0, self._w, self._h)
                )

            # No entrance animation: the card is static apart from the progress
            # line and its number. Sliding/fading the content in meant the first
            # frames drew the text somewhere else than the final position, which
            # read as a double image ("重影"), and it made two launches look
            # different depending on how quickly the first paint arrived.
            pad = int(PAD * s)

            # --- header: product tag on the left, build channel on the right
            header_size = max(9, int(HEADER_SIZE * s))
            header_y = int(HEADER_Y * s)
            self._draw_text(
                canvas, "IPHOTO", pad, header_y, header_size, colours["desc"], spaced=True
            )
            self._draw_text(
                canvas,
                "LOCAL LIBRARY",
                pad,
                # Both labels share one baseline: the reference puts them in a single
                # flex row, and the old 5 px offset only existed to chase the Qt
                # card's separate rects.
                header_y,
                header_size,
                colours["desc"],
                align="right",
                right=self._w - pad,
                spaced=True,
            )

            # --- centre: wordmark that fills with gold as start-up advances
            brand = "iPhoto"
            brand_size = max(24, int(BRAND_SIZE * s))
            words = self._draw_brand  # local alias for readability
            # Measure first: the fill clip needs the wordmark's span. ``_font``
            # hands back a *cached* font, so it must not be deleted here: doing
            # that left a dangling handle in the cache and the wordmark then drew
            # nothing at all.
            _, old_font = self._font(canvas, brand_size, colours["brand"], weight=300)
            brand_width = self._measure(canvas, brand)
            gdi32.SelectObject(canvas, old_font)

            brand_x = (self._w - brand_width) // 2
            brand_y = int(BRAND_Y * s)
            # Remembered so a progress step can invalidate exactly the strip the
            # gold fill is about to advance over (see ``_invalidate_progress``).
            self._brand_box = (brand_x, brand_y, brand_width, brand_size)
            words(canvas, brand, brand_x, brand_y, brand_size, colours["brand"])

            filled = int(brand_width * min(100.0, max(0.0, self._progress)) / 100.0)
            if filled > 0:
                # SaveDC/RestoreDC instead of building a clip region by hand: the
                # region version selected the saved region into the DC and then
                # deleted it, which left the DC clipped to nothing and silently
                # dropped everything drawn after the wordmark (the whole footer).
                saved_state = gdi32.SaveDC(canvas)
                gdi32.IntersectClipRect(
                    canvas,
                    brand_x,
                    brand_y - int(10 * s),
                    brand_x + filled,
                    brand_y + int(brand_size * 1.3),
                )
                words(canvas, brand, brand_x, brand_y, brand_size, colours["gold"])
                gdi32.RestoreDC(canvas, saved_state)

            status = self._status or "正在启动…"
            english = _status_english(status)
            self._draw_text(
                canvas,
                english,
                pad,
                int(STATUS_Y * s),
                max(9, int(STATUS_SIZE * s)),
                colours["desc"],
                align="center",
                right=self._w - pad,
                spaced=True,
            )

            # --- footer: hairline track, gold fill, travelling dot, percent
            track_y = self._h - int(TRACK_BOTTOM_GAP * s)
            # Exactly two CSS pixels, like the reference: the card reads as a
            # hairline rather than a bar, which is a large part of its restraint.
            track_h = max(2, int(round(TRACK_HEIGHT * s)))
            self._fill_rect(canvas, colours["track"], (pad, track_y, self._w - pad, track_y + track_h))

            span = self._w - 2 * pad
            percent = min(100.0, max(0.0, self._progress))
            #: The value this frame actually drew, so the next invalidation knows
            #: how far the gold fill has to be repainted.
            self._painted_progress = percent
            filled_width = int(span * percent / 100.0)
            if filled_width > 0:
                self._fill_rect(
                    canvas,
                    colours["gold"],
                    (pad, track_y, pad + max(filled_width, 2), track_y + track_h),
                )
                # While a stage is stalled the finished part carries a highlight
                # that travels along it (the reference's "waiting" state). It is a
                # three-stop horizontal gradient clipped to the fill, so it reads as
                # a soft glint rather than a block sliding on the line.
                if self._stalled(time.monotonic()) and filled_width > int(8 * s):
                    self._draw_shine(canvas, pad, filled_width, track_y, track_h, colours)
                dot = max(6, int(7 * s))
                dot_x = pad + filled_width
                # Centred on the *line*, not on its top edge: with a thicker track the
                # old +1 px offset left the dot visibly high.
                dot_y = track_y + track_h // 2
                brush = gdi32.CreateSolidBrush(self._rgb(colours["gold"]))
                old = gdi32.SelectObject(canvas, brush)
                old_pen = gdi32.SelectObject(canvas, gdi32.GetStockObject(8))  # NULL_PEN
                gdi32.Ellipse(
                    canvas,
                    dot_x - dot // 2,
                    dot_y - dot // 2,
                    dot_x + dot // 2,
                    dot_y + dot // 2,
                )
                gdi32.SelectObject(canvas, old_pen)
                gdi32.SelectObject(canvas, old)
                gdi32.DeleteObject(brush)

            meta_y = track_y + int(META_GAP * s)
            self._draw_text(
                canvas, status.rstrip("…"), pad, meta_y, int(META_SIZE * s), colours["desc"]
            )

            percent_text = str(int(round(percent)))
            symbol = "%"
            number_size = int(NUMBER_SIZE * s)
            symbol_size = int(SYMBOL_SIZE * s)
            font, old = self._font(canvas, number_size, colours["gold"], weight=300)
            number_width = self._measure(canvas, percent_text)
            gdi32.SelectObject(canvas, old)
            font, old = self._font(canvas, symbol_size, colours["desc"])
            symbol_width = self._measure(canvas, symbol)
            gdi32.SelectObject(canvas, old)

            number_x = self._w - pad - symbol_width - number_width
            # The digits carry the gold ramp (champagne at the top, bronze at the
            # bottom) while the percent sign stays flat grey, exactly as in the
            # reference card; a flat gold number was the most visible difference
            # left in the footer.
            #
            # The reference sets the number 15 px and the sign 10 px on a shared
            # baseline; centring the number's 1.6x box on the metadata row and
            # nudging it up by the size difference puts both baselines together.
            self._draw_gradient_text(
                canvas,
                percent_text,
                number_x,
                meta_y - int(4 * s),
                number_size,
                colours["gold_light"],
                colours["gold"],
                colours["gold_dark"],
            )
            self._draw_text(
                canvas,
                symbol,
                self._w - pad - symbol_width,
                meta_y,
                symbol_size,
                colours["desc"],
            )
            # One BitBlt hands the composed frame to the screen, so the window
            # never shows a half-drawn card. Only the invalidated rectangle is
            # copied: a full-surface copy for a 2 px bar step is what made the
            # card appear to blink.
            if canvas is not hdc:
                dirty = ps.rcPaint
                width = max(0, dirty.right - dirty.left)
                height = max(0, dirty.bottom - dirty.top)
                if width and height:
                    gdi32.BitBlt(
                        hdc,
                        dirty.left,
                        dirty.top,
                        width,
                        height,
                        canvas,
                        dirty.left,
                        dirty.top,
                        0x00CC0020,
                    )
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))


def show_native_splash() -> Optional[NativeSplash]:
    """Return a running native splash, or ``None`` when it is unavailable."""

    try:
        return NativeSplash().start()
    except Exception:  # noqa: BLE001 - fall back to the Qt splash
        return None
