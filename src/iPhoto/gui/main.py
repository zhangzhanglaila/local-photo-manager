"""GUI entry point for the iPhoto desktop application."""

from __future__ import annotations

import ctypes
import faulthandler
import logging
import os
import sys
import threading
from pathlib import Path

faulthandler.enable()
# Periodically dump all thread tracebacks to stderr for debugging hangs.
# This is expensive and should only be enabled when investigating a hang.
if os.environ.get("IPHOTO_FAULT_DUMP_INTERVAL"):
    try:
        interval = int(os.environ["IPHOTO_FAULT_DUMP_INTERVAL"])
    except ValueError:
        interval = 300
    faulthandler.dump_traceback_later(timeout=interval, repeat=True, file=sys.stderr)

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QPalette, QSurfaceFormat
from PySide6.QtWidgets import QApplication

# Cap BLAS/OpenMP pools before NumPy, OpenCV or onnxruntime are imported: those
# runtimes read their thread limits once, at import time. Without this the face
# scan still burned ~22 of 24 cores even though onnxruntime itself was bounded.
from iPhoto.utils.thread_limits import apply_early_thread_limits

apply_early_thread_limits()

from iPhoto.bootstrap.qt_shader_cache import configure_shader_cache_environment
from iPhoto.gui.render_backend import should_configure_global_desktop_opengl
from iPhoto.i18n import tr
from iPhoto.utils.env import env_flag, is_truthy

_logger = logging.getLogger(__name__)
_MACOS_EXTERNAL_TOOL_PATHS = (
    Path("/opt/homebrew/bin"),
    Path("/opt/homebrew/sbin"),
    Path("/usr/local/bin"),
    Path("/usr/local/sbin"),
    Path("/opt/local/bin"),
    Path("/opt/local/sbin"),
)


def _bootstrap_macos_external_tool_path() -> None:
    """Expose common Homebrew/MacPorts tool paths to GUI-launched app bundles."""

    if sys.platform != "darwin":
        return

    # Use the target platform's PATH separator rather than the host process
    # separator so darwin-specific normalization also behaves correctly in
    # cross-platform tests that monkeypatch ``sys.platform``.
    path_separator = ":"

    existing_tool_paths: list[str] = []
    for candidate in _MACOS_EXTERNAL_TOOL_PATHS:
        try:
            if candidate.is_dir():
                existing_tool_paths.append(candidate.as_posix())
        except OSError:
            continue

    current_paths = [
        entry
        for entry in os.environ.get("PATH", "").split(path_separator)
        if entry
    ]
    merged_paths: list[str] = []
    seen: set[str] = set()
    for entry in [*existing_tool_paths, *current_paths]:
        if entry in seen:
            continue
        seen.add(entry)
        merged_paths.append(entry)
    if merged_paths:
        os.environ["PATH"] = path_separator.join(merged_paths)


def _configure_qt_shader_disk_cache() -> None:
    """Route shader/program caches into a managed ``.iPhoto`` work directory."""
    configure_shader_cache_environment()


def _opengl_explicitly_disabled() -> bool:
    """Return whether all OpenGL-backed UI surfaces should be disabled."""

    return env_flag("IPHOTO_DISABLE_OPENGL")


def _map_gl_surface_format(platform: str | None = None) -> QSurfaceFormat:
    """Return the conservative OpenGL surface format used by map widgets."""

    platform = sys.platform if platform is None else platform
    surface_format = QSurfaceFormat()
    surface_format.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    surface_format.setDepthBufferSize(24)
    surface_format.setStencilBufferSize(8)
    surface_format.setAlphaBufferSize(8 if platform == "darwin" else 0)
    surface_format.setSamples(0)
    return surface_format


def _is_packaged_runtime() -> bool:
    """Return ``True`` when the app is running from a compiled/frozen bundle."""

    return "__compiled__" in globals() or getattr(sys, "frozen", False)


def _allow_packaged_linux_wayland() -> bool:
    """Return whether packaged Linux builds may keep Qt's default platform selection."""

    raw_value = os.environ.get("IPHOTO_ALLOW_PACKAGED_LINUX_WAYLAND", "").strip().lower()
    return is_truthy(raw_value)


def _prefer_local_source_tree() -> None:
    """Ensure direct script runs import the workspace package first.

    When ``main.py`` is launched directly from an IDE, Python may resolve the
    editable ``iPhoto`` install from another checkout before this repo's
    ``src`` tree. Prepending the local ``src`` path keeps the GUI aligned with
    the code being edited.
    """

    src_root = Path(__file__).resolve().parents[2]
    src_root_str = str(src_root)
    if sys.path and sys.path[0] == src_root_str:
        return
    try:
        sys.path.remove(src_root_str)
    except ValueError:
        pass
    sys.path.insert(0, src_root_str)


def _prepare_qt_runtime_for_maps() -> None:
    """Apply Linux Qt platform flags required by the native OsmAnd widget.

    ``PhotoMapView`` prefers the native OsmAnd widget when its runtime is
    available. That widget expects Qt to use the XCB/GLX desktop OpenGL path on
    Linux; without these flags the application can start successfully and only
    fail later when the map view is opened with GLEW reporting missing GLX
    support.
    """

    if sys.platform != "linux":
        return

    if _opengl_explicitly_disabled():
        return

    if _is_packaged_runtime():
        if _allow_packaged_linux_wayland():
            return
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    else:
        try:
            from maps.map_sources import has_usable_osmand_native_widget, prefer_osmand_native_widget
        except Exception:
            return

        maps_package_root = Path(__file__).resolve().parents[2] / "maps"
        if not prefer_osmand_native_widget() or not has_usable_osmand_native_widget(maps_package_root):
            return

    if not os.environ.get("QT_QPA_PLATFORM"):
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    if os.environ.get("QT_QPA_PLATFORM") == "xcb":
        os.environ.setdefault("QT_OPENGL", "desktop")
        os.environ.setdefault("QT_XCB_GL_INTEGRATION", "xcb_glx")


def _configure_qt_opengl_defaults() -> None:
    """Apply OpenGL context defaults required by the map widgets."""

    _configure_qt_shader_disk_cache()

    if _opengl_explicitly_disabled():
        return

    try:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    except (AttributeError, RuntimeError):
        # The attribute does not exist in every Qt build, or the application already
        # exists; sharing contexts is an optimisation, not a requirement.
        _logger.debug("AA_ShareOpenGLContexts unavailable", exc_info=True)

    if should_configure_global_desktop_opengl():
        try:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseDesktopOpenGL, True)
        except (AttributeError, RuntimeError):
            # Same as above: unsupported attribute or already-created application.
            _logger.debug("AA_UseDesktopOpenGL unavailable", exc_info=True)

    try:
        QSurfaceFormat.setDefaultFormat(_map_gl_surface_format())
    except Exception:
        return


def _install_global_exception_hook() -> None:
    """Log unhandled exceptions that would otherwise crash silently.

    PySide6 calls ``sys.excepthook`` when a Python exception propagates out of
    a C++-invoked slot.  Some PySide6 versions then call ``sys.exit(1)``.
    We override the hook so that exceptions are *logged only* and never trigger
    a process exit — the application continues running.
    """

    import traceback

    _hook_logger = logging.getLogger("iPhoto.crash")

    def _excepthook(exc_type, exc_value, exc_tb):
        _hook_logger.critical(
            "Unhandled exception (app continues):\n%s",
            "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
        )
        # Write to crash log file as well (survives process death).
        # 尝试使用自定义工作目录，回退到用户目录
        from ..utils.pathutils import get_custom_workspace_base
        custom_base = get_custom_workspace_base()
        if custom_base is not None:
            # Keep logs out of the workspace root: it is the user's chosen folder.
            crash_path = custom_base / "logs" / "crash.log"
        else:
            crash_path = Path.home() / ".iPhoto" / "crash.log"
        try:
            crash_path.parent.mkdir(parents=True, exist_ok=True)
            with open(crash_path, "a", encoding="utf-8") as f:
                f.write("=== Unhandled exception ===\n")
                traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
                f.write("\n")
        except OSError:
            pass
        # Do NOT call sys.__excepthook__ — some PySide6 versions call
        # sys.exit(1) after excepthook returns.

    sys.excepthook = _excepthook
    # Also replace the internal reference so PySide6's PyErr_Print path
    # uses our hook instead of the default one.
    sys.__excepthook__ = _excepthook

    # Qt swallows exceptions in slots/signals — install a handler via
    # QThreadPool's exception handling or threading.
    import threading
    _orig_thread_excepthook = threading.excepthook

    def _thread_excepthook(args):
        _hook_logger.critical(
            "Unhandled exception in thread %s:\n%s",
            args.thread,
            "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_tb)),
        )
        # Do NOT call original thread excepthook (which may exit).

    threading.excepthook = _thread_excepthook


def _resolve_app_icon():
    """Return the application icon file, preferring a location Explorer can read."""

    from pathlib import Path

    # Windows' taskbar and Alt-Tab read the .ico; a PNG is scaled from a single
    # bitmap and looks soft. Prefer the ICO there, and the PNG elsewhere.
    icon_suffixes = (".ico", ".png") if sys.platform == "win32" else (".png", ".ico")

    candidates = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for suffix in icon_suffixes:
            candidates.append(Path(local) / "iPhoto" / f"app{suffix}")
    module_path = Path(__file__).resolve()
    # source checkout: <repo>/src/iPhoto/gui/main.py -> parents[3] = <repo>
    for depth in (3, 4):
        try:
            for suffix in icon_suffixes:
                candidates.append(
                    module_path.parents[depth] / "packaging" / f"app{suffix}"
                )
        except IndexError:
            continue
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def main(argv: list[str] | None = None, app=None, splash=None) -> int:
    """Launch the Qt application and return the exit code."""

    _install_global_exception_hook()
    _prefer_local_source_tree()
    _bootstrap_macos_external_tool_path()
    maps_package_root = Path(__file__).resolve().parents[2] / "maps"
    try:
        from maps.map_sources import apply_pending_osmand_extension_install

        apply_pending_osmand_extension_install(maps_package_root)
    except Exception:
        _logger.warning("Failed to apply pending map extension install", exc_info=True)

    # Ensure the ``iPhoto`` root logger is configured before any component
    # creates a child logger.  ``get_logger()`` lazily attaches a StreamHandler
    # to the ``iPhoto`` logger so all ``iPhoto.*`` loggers propagate output to
    # stderr at INFO level by default.
    from iPhoto.utils.logging import diag, get_logger as _init_logging
    _init_logging()

    arguments = list(sys.argv if argv is None else argv)
    _prepare_qt_runtime_for_maps()
    _configure_qt_opengl_defaults()
    # Suppress noisy Qt RHI/OpenGL debug output (e.g. the full GL extension
    # list printed by NVIDIA drivers) that clutters the terminal on startup.
    # Use explicit assignment (not setdefault) so it always takes effect.
    os.environ["QT_LOGGING_RULES"] = (
        "qt.rhi*=false;qt.gui*=false;"
        "qt.qpa.opengl*=false;qt.opengl*=false"
    )
    if app is None:
        # Must run before the first window exists: Windows captures the identity
        # when the taskbar button is created. (The .pyw launcher already did it
        # for its own path, before the native splash.)
        from iPhoto.utils.win32_appid import set_app_user_model_id

        set_app_user_model_id()
        app = QApplication(arguments)

    # Second launch focuses the running window instead of starting a second
    # process; the .pyw launcher does the same even earlier.
    try:
        from iPhoto.gui.single_instance import acquire_single_instance

        guard = acquire_single_instance()
        if guard is None:
            _logger.info("another instance is running; exiting")
            return 0
    except Exception:  # pragma: no cover - a guard must never block startup
        _logger.debug("single-instance guard unavailable", exc_info=True)
        guard = None

    # One family for the whole application. Without it, a label styled with
    # ``font-weight: 600`` falls back to a font that has no CJK glyphs and Qt
    # substitutes a serif face, so parts of the UI looked like another app.
    try:
        from iPhoto.gui.ui.typography import apply_app_font

        apply_app_font(app)
    except Exception:  # pragma: no cover - font setup must never block startup
        _logger.debug("could not apply the application font", exc_info=True)

    # The taskbar / Alt-Tab icon comes from the *window* icon, and a process started as
    # ``pythonw.exe`` otherwise shows Python's icon. Set it explicitly from the packaged
    # icon (or the copy in the user profile, which Explorer can always read).
    icon_path = _resolve_app_icon()
    if icon_path is not None:
        try:
            from PySide6.QtGui import QIcon

            app.setWindowIcon(QIcon(str(icon_path)))
            _logger.info("application icon: %s", icon_path)
        except Exception:
            _logger.debug("could not set the application icon", exc_info=True)


    # Allow Ctrl+C to terminate the app on Windows, even when the UI thread
    # is completely frozen in native code.  Python's signal handler cannot run
    # when the main thread is blocked inside Qt, so we register a Windows
    # Console Control Handler (runs in a dedicated OS thread) that directly
    # terminates the process via TerminateProcess.
    if sys.platform == "win32":
        _ctrl_c_event = threading.Event()

        @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
        def _console_ctrl_handler(ctrl_type: int) -> int:
            if ctrl_type in (0, 1):  # CTRL_C_EVENT, CTRL_BREAK_EVENT
                _logger.info("Console Ctrl+C detected, force exiting")
                _ctrl_c_event.set()
                return 1
            return 0

        try:
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_ctrl_handler, 1)
        except (AttributeError, OSError):
            # Only available with a console attached; a windowed launch has none.
            _logger.debug("SetConsoleCtrlHandler unavailable", exc_info=True)

        def _watchdog() -> None:
            _ctrl_c_event.wait()
            os._exit(130)

        _watchdog_thread = threading.Thread(target=_watchdog, daemon=True)
        _watchdog_thread.start()

    # ``QToolTip`` instances inherit ``WA_TranslucentBackground`` from the frameless
    # main window, which means they expect the application to provide an opaque fill
    # colour.  Some Qt styles ignore stylesheet rules for tooltips, so we proactively
    # update the palette that drives those popups to guarantee readable text.
    tooltip_palette = QPalette(app.palette())

    def _resolved_colour(source: QColor, fallback: QColor) -> QColor:
        """Return a copy of *source* with a fully opaque alpha channel.

        Qt reports transparent colours for certain palette roles when
        ``WA_TranslucentBackground`` is active.  Failing to normalise the alpha value
        causes the compositor to blend the tooltip against the desktop wallpaper,
        producing the solid black rectangle described in the regression report.
        Falling back to a well-tested default keeps the tooltip legible even on
        themes that omit one of the roles we query.
        """

        if not source.isValid():
            return QColor(fallback)

        resolved = QColor(source)
        resolved.setAlpha(255)
        return resolved

    base_colour = _resolved_colour(
        tooltip_palette.color(QPalette.ColorRole.Window), QColor("#eef3f6")
    )
    text_colour = _resolved_colour(
        tooltip_palette.color(QPalette.ColorRole.WindowText), QColor(Qt.GlobalColor.black)
    )

    # Ensure the text remains readable by checking the lightness contrast.  When the
    # palette provides nearly identical shades we fall back to a simple dark-on-light
    # scheme that mirrors Qt's built-in defaults.
    if abs(base_colour.lightness() - text_colour.lightness()) < 40:
        base_colour = QColor("#eef3f6")
        text_colour = QColor(Qt.GlobalColor.black)

    tooltip_palette.setColor(QPalette.ColorRole.ToolTipBase, base_colour)
    tooltip_palette.setColor(QPalette.ColorRole.ToolTipText, text_colour)
    app.setPalette(tooltip_palette, "QToolTip")

    from iPhoto.bootstrap.runtime_context import RuntimeContext
    from iPhoto.gui.coordinators.main_coordinator import MainCoordinator
    from iPhoto.gui.ui.main_window import MainWindow

    # Defer heavy library binding + initial scan until the event loop is running.
    context = RuntimeContext.create(defer_startup=True)
    # --- Phase 4: Coordinator Wiring ---
    window = MainWindow(context)

    # The taskbar button follows the *window* icon (WM_SETICON). Setting it only on the
    # QApplication left pythonw.exe's icon in place, so set it on the window itself and
    # prefer a PNG, which Qt loads more reliably than an .ico.
    window_icon = _resolve_app_icon()
    if window_icon is not None:
        try:
            from PySide6.QtGui import QIcon

            icon = QIcon(str(window_icon))
            if not icon.isNull():
                window.setWindowIcon(icon)
                _logger.info("window icon: %s", window_icon)
        except Exception:
            _logger.debug("could not set the window icon", exc_info=True)

    # Startup overlay — shown immediately so the user sees progress feedback.
    from iPhoto.bootstrap.startup_sequence import StartupSequence
    from iPhoto.gui.ui.widgets.startup_overlay import StartupOverlay
    overlay = StartupOverlay(window.ui.window_shell)

    def _bring_to_front() -> None:
        """Raise the window and give it the foreground (Windows often keeps it behind)."""

        window.raise_()
        window.activateWindow()
        if sys.platform == "win32":
            try:
                import ctypes

                hwnd = int(window.winId())
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
                # SetForegroundWindow is ignored unless this process already owns the
                # foreground; SwitchToThisWindow still activates the window.
                ctypes.windll.user32.SwitchToThisWindow(hwnd, True)
            except Exception:  # noqa: BLE001 - best effort only
                _logger.debug("could not force the window to the foreground", exc_info=True)

    def _win32_topmost(enabled: bool) -> None:
        """Change Z-order via SetWindowPos.

        `window.setWindowFlag(...)` makes Qt destroy and recreate the native window,
        which showed up as the window flashing away and back during startup.
        """

        if sys.platform != "win32":
            return
        try:
            import ctypes

            HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
            SWP_NOMOVE, SWP_NOSIZE = 0x0002, 0x0001
            ctypes.windll.user32.SetWindowPos(
                int(window.winId()),
                HWND_TOPMOST if enabled else HWND_NOTOPMOST,
                0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE,
            )
        except Exception:  # noqa: BLE001 - cosmetic only
            _logger.debug("could not change the window Z-order", exc_info=True)

    def _unpin_topmost() -> None:
        _win32_topmost(False)
        _bring_to_front()

    if splash is None:
        overlay.show_overlay()
    if guard is not None:
        guard.show_requested.connect(window.restore_from_tray)
        guard.bind_window()

    revealed = {"done": False}

    def _reveal_window() -> None:
        """Show the main window and retire the splash.

        With the native splash on screen there is no reason to put a half-built
        window in front of the user: the sidebar has no albums yet and the UI
        thread is busy binding the library and kicking off the start-up scan,
        which Windows reports as an unresponsive window (the hourglass cursor).
        The window is therefore shown only once the start-up stages have built
        the sidebar, and the splash covers that work instead.
        """

        if revealed["done"]:
            return
        revealed["done"] = True
        window.show()
        _win32_topmost(True)
        _bring_to_front()
        QTimer.singleShot(1800, _unpin_topmost)
        _logger.info("startup: main window revealed")
        if splash is not None:
            try:
                splash.close()
            except (RuntimeError, AttributeError):
                _logger.debug("could not close the splash", exc_info=True)

    # Without a native splash the in-window overlay carries the progress and
    # needs a visible window; with one, the splash carries it and the window
    # waits for the stages below.
    if splash is None:
        _reveal_window()

    # Safety net: a failing stage must not leave the user staring at a splash
    # forever with no window behind it.
    QTimer.singleShot(30000, _reveal_window)

    # Break the heavy startup into multiple event-loop steps so the overlay
    # can repaint between each step (prevents "未响应" appearance).
    coordinator_ref: list = []
    _scan_finished = False  # 跟踪扫描是否完成

    def _pump_ui() -> None:
        """Repaint the startup feedback between stages, when there is any.

        ``processEvents()`` also runs whatever the scan worker has queued, and
        that handler merges rows, writes SQLite and rebuilds the album tree on
        the UI thread. During start-up those nested calls added ~20 s to the
        step that opens the library. With the native splash there is nothing to
        repaint anyway, so events stay queued until the window is up.
        """

        if overlay.isVisible():
            app.processEvents()

    def _report(percent: int, text: str | None = None) -> None:
        """Advance the splash/overlay progress to a real start-up milestone."""

        if text and overlay.isVisible():
            overlay.set_message(text)
        if splash is None:
            return
        try:
            splash.set_progress(percent, text)
        except Exception:  # noqa: BLE001 - feedback must never block start-up
            _logger.debug("could not update splash progress", exc_info=True)

    _report(6, "正在加载界面…")

    # ⭐ 关键修改：先连接信号，再启动扫描，避免信号丢失
    def _connect_scan_signals() -> None:
        """在启动任何扫描之前连接信号。"""
        nonlocal _scan_finished

        def _on_scan_progress(root: Path, current: int, total: int) -> None:
            nonlocal _scan_finished
            if not _scan_finished:
                overlay.show_scan_progress(current, total)
                _pump_ui()

        def _on_scan_finished(root: Path, success: bool) -> None:
            nonlocal _scan_finished
            if _scan_finished:
                return  # signal may fire from multiple sources
            _scan_finished = True
            _logger.info("startup: scan finished, success=%s", success)
            # 扫描完成后继续下一步
            QTimer.singleShot(0, _advance)

        # 连接信号
        context.facade.scanProgress.connect(_on_scan_progress)
        context.library.scanProgress.connect(_on_scan_progress)
        context.facade.scanFinished.connect(_on_scan_finished)
        context.library.scanFinished.connect(_on_scan_finished)

    def _check_existing_db() -> bool:
        """检查是否已有数据库。"""
        from iPhoto.utils.pathutils import resolve_work_dir, get_custom_workspace_dir

        lib_root = context.library.root()
        if not lib_root:
            return False

        # 先尝试自定义工作目录
        custom_dir = get_custom_workspace_dir(lib_root)
        if custom_dir is not None:
            custom_db = custom_dir / "global_index.db"
            if custom_db.exists():
                _logger.info("startup: found DB in custom workspace: %s", custom_db)
                return True

        # 回退到传统工作目录检测
        work_dir = resolve_work_dir(lib_root)
        if work_dir is not None:
            db_path = work_dir / "global_index.db"
            if db_path.exists():
                _logger.info("startup: found DB in traditional workspace: %s", db_path)
                return True

        return False

    def _step1_create_coordinator() -> None:
        try:
            _report(14, "正在初始化组件…")
            _logger.info("startup step 1: creating MainCoordinator")
            coordinator = MainCoordinator(window, context)
            window.set_coordinator(coordinator)
            coordinator_ref.append(coordinator)
            QTimer.singleShot(0, _advance)
        except Exception:
            _logger.exception("startup step 1: unhandled error")
            raise

    def _step2_connect_signals_first() -> None:
        """⚠️ 重要：在 resume_startup_tasks 之前连接扫描信号。"""
        try:
            _report(26, "正在连接扫描服务…")
            _logger.info("startup step 2: connecting scan signals BEFORE opening library")

            # 先连接 overlay 的扫描信号
            _connect_scan_signals()

            # ⭐ 同时连接状态栏的扫描信号
            if coordinator_ref:
                coordinator = coordinator_ref[0]

                def _on_status_bar_scan_progress(root: Path, current: int, total: int) -> None:
                    nonlocal _scan_finished
                    if not _scan_finished:
                        # 确保状态栏显示扫描进度
                        coordinator._status_bar.handle_scan_progress(root, current, total)

                def _on_status_bar_scan_finished(root: Path, success: bool) -> None:
                    coordinator._status_bar.handle_scan_finished(root, success)

                # 连接 facade 的扫描信号到状态栏
                context.facade.scanProgress.connect(_on_status_bar_scan_progress)
                context.facade.scanFinished.connect(_on_status_bar_scan_finished)
                context.library.scanProgress.connect(_on_status_bar_scan_progress)
                context.library.scanFinished.connect(_on_status_bar_scan_finished)

            QTimer.singleShot(0, _advance)
        except Exception:
            _logger.exception("startup step 2: unhandled error")
            raise

    def _step3_check_first_launch() -> None:
        """检查是否首次启动。"""
        try:
            _report(34, "正在检查配置…")
            _logger.info("startup step 3: checking first launch")
            if context.needs_workspace_config():
                _report(38, "正在准备首次配置…")
                _logger.info("startup step 3: workspace configuration needed")
                context.show_welcome_wizard()
            QTimer.singleShot(0, _advance)
        except Exception:
            _logger.exception("startup step 3: unhandled error")
            raise

    def _step4_open_library() -> None:
        """打开库并决定是否等待扫描。"""
        try:
            nonlocal _scan_finished

            _report(45, "正在打开照片库…")
            _logger.info("startup step 4: opening library")

            # 打开库（同步完成路径绑定，随后启动后台扫描）
            context.resume_startup_tasks()

            # 只有在库绑定之后 root() 才有值。此前先检测会让这里永远返回
            # False，启动于是固定等满 5 秒超时才进首屏。
            has_existing_db = _check_existing_db()

            if has_existing_db:
                # 数据库已存在，不需要等待扫描
                _scan_finished = True
                _logger.info("startup: existing DB found, will not wait for scan")
                QTimer.singleShot(0, _advance)
            else:
                # 需要等待扫描完成，设置超时
                _logger.info("startup: no DB found, waiting for scan")
                QTimer.singleShot(5000, _check_scan_timeout)
        except Exception:
            _logger.exception("startup step 4: unhandled error")
            raise

    def _check_scan_timeout() -> None:
        """检查扫描是否超时（5秒后）。"""
        nonlocal _scan_finished
        if not _scan_finished:
            _logger.warning("startup: scan timeout, continuing anyway")
            _scan_finished = True
            QTimer.singleShot(0, _advance)

    def _warm_up_thumbnail_cache() -> None:
        """在后台预热缩略图缓存以改善首次浏览体验。"""
        try:
            coordinator = coordinator_ref[0]
            gallery_store = getattr(coordinator, "_gallery_store", None)
            if gallery_store is None:
                return

            # ⭐ 修复：使用 count() 而不是 rowCount()
            preload_count = min(30, gallery_store.count())
            if preload_count <= 0:
                return

            _logger.info("thumbnail cache warm-up: triggering preload for %d assets", preload_count)

            # 触发缩略图服务的预加载
            # 通过访问每项的缩略图来触发缓存生成
            from PySide6.QtCore import QTimer, QSize

            def _preload_batch(offset: int = 0) -> None:
                batch_size = 5
                end = min(offset + batch_size, preload_count)
                for row in range(offset, end):
                    asset = gallery_store.asset_at(row)
                    if asset is not None and asset.abs_path is not None:
                        try:
                            # 通过 thumbnail_service 触发缓存预热
                            coordinator._thumbnail_service.get_thumbnail(
                                path=asset.abs_path,
                                size=QSize(256, 256),
                            )
                        except Exception:
                            pass  # 忽略预加载错误

                # 继续下一批
                if end < preload_count:
                    QTimer.singleShot(50, lambda: _preload_batch(end))

            # 启动批量预加载
            _preload_batch()
            _logger.info("thumbnail cache warm-up initiated")

        except Exception:
            _logger.exception("thumbnail cache warm-up failed")

    def _step5_select_photos() -> None:
        """选择照片并完成启动。"""
        try:
            # ⭐ 防重入：_step5 可能从 _on_scan_finished / _step4 / _check_scan_timeout
            # 三条路径触发，必须保证只执行一次，否则会再次访问已删除的 overlay。

            # 确保扫描已完成后再继续
            if not _scan_finished:
                _logger.info("startup step 5: scan still in progress, waiting...")
                QTimer.singleShot(100, _step5_select_photos)
                return

            # ⭐ 检查 overlay 是否仍然有效
            if overlay is None or not hasattr(overlay, "_label"):
                _logger.warning("startup step 5: overlay already deleted, skipping")
                coordinator = coordinator_ref[0]
                coordinator.finish_startup()
                _reveal_window()
                return

            _report(88, "正在加载照片…")
            coordinator = coordinator_ref[0]

            # 检查是否有有效的相册路径参数
            valid_path_arg = None
            if len(arguments) > 1:
                arg = arguments[1]
                if arg not in ("--help", "-h", "--version") and not arg.startswith("-"):
                    potential_path = Path(arg)
                    if potential_path.exists():
                        valid_path_arg = potential_path

            # ⭐ 检查是否已绑定图库
            library_root = context.library.root()
            if library_root is None:
                # 没有绑定图库：仍然停在首页，侧边栏保持与已绑定状态一致的骨架
                # （静态分类 + 相册分组），避免启动首帧看起来像另一个未完成的窗口。
                _logger.info("startup step 5: no library bound, landing on Home")
                grid_view = getattr(window.ui.gallery_page, "grid_view", None)
                if grid_view and hasattr(grid_view, "set_empty_mode"):
                    grid_view.set_empty_mode("no_library")
                try:
                    window.ui.sidebar.select_home(emit_signal=False)
                except Exception:
                    _logger.debug("sidebar select_home failed (non-critical)", exc_info=True)
                coordinator._navigation.open_home()
                coordinator.finish_startup()
                _reveal_window()
                overlay.dismiss()
                _logger.info("startup complete (no library)")
                return

            if valid_path_arg:
                _logger.info("startup step 5: opening album from CLI argument %s", valid_path_arg)
                coordinator.open_album_from_path(valid_path_arg)
            else:
                _logger.info("startup step 5: loading All Photos and landing on Home")
                diag("[DIAG] _step5: library_root=%s", library_root)
                diag("[DIAG] _step5: store.count before open_all_photos=%s", coordinator._gallery_store.count() if hasattr(coordinator, "_gallery_store") else "no_store")
                diag("[DIAG] _step5: asset_query_service=%s", coordinator._asset_query_service() if hasattr(coordinator, "_asset_query_service") else "no_method")
                # ⭐ 关键修复：直接调用 navigation_coordinator.open_all_photos()
                # 而不是通过 sidebar 信号链（sidebar signal chain 可能在 sidebar model 还没 refresh 时失效）
                # All Photos 仍然载入到 gallery store，这样网格、搜索和缩略图预热
                # 在用户第一次点进图库时就已经有数据；界面本身停在 Home。
                coordinator._navigation.open_all_photos()
                # ⭐ 关键修复：强制刷新 sidebar model，确保静态节点存在
                # 否则 select_home 会因为 index 无效而失败
                try:
                    sidebar_model = window.ui.sidebar._model
                    if sidebar_model is not None:
                        diag("[DIAG] _step5: forcing sidebar model refresh before select_home")
                        sidebar_model.refresh()
                except Exception:
                    _logger.debug("sidebar model refresh failed", exc_info=True)
                # 默认选中 Home，内容区切到首页
                try:
                    window.ui.sidebar.select_home(emit_signal=False)
                except Exception:
                    _logger.debug("sidebar select_home failed (non-critical)", exc_info=True)
                coordinator._navigation.open_home()
                diag("[DIAG] _step5: store.count after open_all_photos=%s", coordinator._gallery_store.count() if hasattr(coordinator, "_gallery_store") else "no_store")

            coordinator.finish_startup()

            # ⭐ 关键修复：清除所有加载/扫描图层
            # grid view 在 setModel 时设置了 _query_loading=True，
            # 而 _on_loading_timeout 需要 2s 才触发，期间用户会看到"加载中"。
            # 显式调用 dismiss_loading_state 立即清除这些图层。
            gallery_page = getattr(window.ui, "gallery_page", None)
            if gallery_page:
                grid_view = getattr(gallery_page, "grid_view", None)
                if grid_view and hasattr(grid_view, "dismiss_loading_state"):
                    grid_view.dismiss_loading_state()
                # 同时让 stack 离开 _loading_widget；hide_loading 会回到当前
                # 基础视图（Home 或网格），不会把首页顶掉。
                if hasattr(gallery_page, "hide_loading"):
                    gallery_page.hide_loading()

            # ⭐ 启动缓存预热：在后台预加载可见区域的缩略图
            # 这可以显著改善首次浏览时的流畅度
            QTimer.singleShot(500, _warm_up_thumbnail_cache)

            _reveal_window()
            overlay.dismiss()
            _logger.info("startup complete")
        except Exception:
            _logger.exception("startup step 5: unhandled error")
            raise

    sequence = StartupSequence(
        [
            _step1_create_coordinator,
            _step2_connect_signals_first,
            _step3_check_first_launch,
            _step4_open_library,
            _step5_select_photos,
        ],
        on_error=_reveal_window,
    )

    def _advance() -> None:
        """Run the next startup stage; ordering and run-once live in the sequence."""

        if sequence.run_next():
            return
        QTimer.singleShot(0, _advance)

    QTimer.singleShot(0, _advance)

    exit_code = app.exec()
    # Background workers (scan, thumbnails) are Python threads and can outlive the event
    # loop, which kept the process alive after the window closed. Give them a moment,
    # then end the process explicitly.
    from PySide6.QtCore import QThreadPool

    QThreadPool.globalInstance().waitForDone(1500)
    os._exit(exit_code)


if __name__ == "__main__":  # pragma: no cover - manual launch
    raise SystemExit(main())
