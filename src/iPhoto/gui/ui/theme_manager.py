"""Global theme management and color definitions."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal, Qt
from PySide6.QtGui import QColor, QPalette, QGuiApplication

from ...settings import SettingsManager

_LOGGER = logging.getLogger(__name__)


@dataclass
class ThemeColors:
    """Semantic color definitions for a theme."""

    window_background: QColor
    text_primary: QColor
    text_secondary: QColor
    text_disabled: QColor
    accent_color: QColor
    border_color: QColor
    sidebar_background: QColor
    sidebar_text: QColor
    sidebar_section_text: QColor
    sidebar_hover: QColor
    sidebar_selected: QColor
    scrollbar_handle: QColor
    scrollbar_track: QColor

    @property
    def is_dark(self) -> bool:
        return self.window_background.lightness() < 128


LIGHT_THEME = ThemeColors(
    # Apple's neutral surfaces: systemGray6 for the window, hairlines for borders.
    window_background=QColor("#F5F5F7"),
    text_primary=QColor("#1D1D1F"),
    text_secondary=QColor(60, 60, 67, 153),
    text_disabled=QColor(60, 60, 67, 90),
    accent_color=QColor("#007AFF"),
    border_color=QColor(0, 0, 0, 20),
    # Near-white navigation surface: the sidebar reads as a separate sheet from
    # the window without a hard colour step, and the hairline border does the
    # separation work.
    sidebar_background=QColor("#F9F9F9"),
    sidebar_text=QColor("#0D0D0D"),
    sidebar_section_text=QColor(110, 110, 128),
    sidebar_hover=QColor(0, 0, 0, 12),
    sidebar_selected=QColor(0, 0, 0, 26),
    scrollbar_handle=QColor(0, 0, 0, 66),
    scrollbar_track=QColor(0, 0, 0, 0),
)

# Dark theme colours follow Apple's dark system greys.
DARK_THEME = ThemeColors(
    window_background=QColor("#1C1C1E"),
    text_primary=QColor("#F5F5F7"),
    text_secondary=QColor(235, 235, 245, 153),
    text_disabled=QColor(235, 235, 245, 76),
    accent_color=QColor("#0A84FF"),
    border_color=QColor(255, 255, 255, 26),
    sidebar_background=QColor("#1F1F22"),
    sidebar_text=QColor("#F5F5F7"),
    sidebar_section_text=QColor(235, 235, 245, 153),
    sidebar_hover=QColor(255, 255, 255, 15),
    sidebar_selected=QColor(255, 255, 255, 30),
    scrollbar_handle=QColor(255, 255, 255, 76),
    scrollbar_track=QColor(255, 255, 255, 0),
)


class ThemeManager(QObject):
    """Manages application-wide theme state and updates."""

    themeChanged = Signal(bool)  # Emits is_dark
    """Emitted when the effective theme changes."""

    def __init__(self, settings: SettingsManager) -> None:
        super().__init__()
        self._settings = settings
        self._current_colors = LIGHT_THEME
        self._force_dark_mode = False  # Used for Edit Mode override

        # Listen for settings changes
        self._settings.settingsChanged.connect(self._on_settings_changed)

    def _on_settings_changed(self, key: str, value: object) -> None:
        if key == "ui.theme":
            self.apply_theme()

    def get_effective_theme_mode(self) -> str:
        """Return 'light' or 'dark' based on settings and system state."""
        setting = self._settings.get("ui.theme", "system")
        if setting == "dark":
            return "dark"
        if setting == "light":
            return "light"

        # System detection
        app = QGuiApplication.instance()
        if app and app.styleHints().colorScheme() == Qt.ColorScheme.Dark:
            return "dark"
        return "light"

    def apply_theme(self) -> None:
        """Apply the current theme configuration to the application."""
        mode = self.get_effective_theme_mode()
        is_dark = mode == "dark" or self._force_dark_mode

        if is_dark:
            self._current_colors = DARK_THEME
        else:
            self._current_colors = LIGHT_THEME

        self._apply_palette(self._current_colors)
        self.themeChanged.emit(is_dark)

    def set_force_dark(self, enabled: bool) -> None:
        """Force dark mode (e.g., for Edit View)."""
        if self._force_dark_mode == enabled:
            return
        self._force_dark_mode = enabled
        self.apply_theme()

    def current_mode(self) -> str:
        """Return the mode actually applied, including a forced dark override.

        Widgets ask this (through their host window) instead of a module-level
        global, so the edit view's forced dark surface reaches every dialog.
        """

        return "dark" if self._current_colors.is_dark else "light"

    def current_colors(self) -> ThemeColors:
        return self._current_colors

    def base_colors(self) -> ThemeColors:
        """Return the colors for the effective theme mode, ignoring forced overrides."""
        mode = self.get_effective_theme_mode()
        return DARK_THEME if mode == "dark" else LIGHT_THEME

    def _apply_palette(self, colors: ThemeColors) -> None:
        app = QGuiApplication.instance()
        if not app:
            return

        # Start from the *system* palette and override every role the themes use.
        # Leaving roles untouched kept the light defaults in dark mode, which is
        # why widgets styled with palette(midlight)/palette(mid) - the search
        # popup chips, its section labels, the sidebar hover - showed near-white
        # patches on a dark window.
        palette = QPalette()
        dark = colors.is_dark
        surface = colors.window_background
        # Input fields sit a step away from the window so they read as fields even
        # when they are not focused.
        base = self._mix(surface, QColor("#000000") if dark else QColor("#FFFFFF"), 0.25)
        raised = self._mix(surface, QColor("#FFFFFF") if dark else QColor("#000000"), 0.06)
        mid = self._mix(surface, QColor("#FFFFFF") if dark else QColor("#000000"), 0.16)
        midlight = self._mix(surface, QColor("#FFFFFF") if dark else QColor("#000000"), 0.09)
        dark_step = self._mix(surface, QColor("#000000") if dark else QColor("#FFFFFF"), 0.22)
        light_step = self._mix(surface, QColor("#FFFFFF") if dark else QColor("#000000"), 0.22)
        shadow = QColor("#000000")

        for group in (
            QPalette.ColorGroup.Active,
            QPalette.ColorGroup.Inactive,
            QPalette.ColorGroup.Disabled,
        ):
            palette.setColor(group, QPalette.ColorRole.Window, surface)
            palette.setColor(group, QPalette.ColorRole.WindowText, colors.text_primary)
            palette.setColor(group, QPalette.ColorRole.Base, base)
            palette.setColor(group, QPalette.ColorRole.AlternateBase, raised)
            palette.setColor(group, QPalette.ColorRole.ToolTipBase, raised)
            palette.setColor(group, QPalette.ColorRole.ToolTipText, colors.text_primary)
            palette.setColor(group, QPalette.ColorRole.Text, colors.text_primary)
            palette.setColor(group, QPalette.ColorRole.PlaceholderText, colors.text_secondary)
            palette.setColor(group, QPalette.ColorRole.Button, surface)
            palette.setColor(group, QPalette.ColorRole.ButtonText, colors.text_primary)
            palette.setColor(group, QPalette.ColorRole.BrightText, Qt.GlobalColor.white)
            palette.setColor(group, QPalette.ColorRole.Link, colors.accent_color)
            palette.setColor(group, QPalette.ColorRole.Highlight, colors.accent_color)
            palette.setColor(group, QPalette.ColorRole.HighlightedText, Qt.GlobalColor.white)
            palette.setColor(group, QPalette.ColorRole.Mid, mid)
            palette.setColor(group, QPalette.ColorRole.Midlight, midlight)
            palette.setColor(group, QPalette.ColorRole.Dark, dark_step)
            palette.setColor(group, QPalette.ColorRole.Light, light_step)
            palette.setColor(group, QPalette.ColorRole.Shadow, shadow)

        # Disabled colors
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, colors.text_disabled)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, colors.text_disabled)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, colors.text_disabled)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.PlaceholderText, colors.text_disabled)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight, colors.text_disabled)
        palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.HighlightedText, colors.window_background)

        app.setPalette(palette)
        ThemeManager._wake_styled_widgets(app)

    @staticmethod
    def _wake_styled_widgets(app: QGuiApplication) -> None:
        """Deliver ``PaletteChange`` to the widgets Qt deliberately skipped.

        ``QApplication.setPalette`` only reaches top-level windows and widgets
        that carry no palette of their own. A style sheet sets ``WA_SetPalette``,
        so every styled widget *below* a window was silently left out - which is
        why the gallery strip kept the dark background in a light window, the
        search field kept the dark fill and the sidebar footer labels kept the
        old tint after a theme switch. Those handlers all read the palette when
        they run, so sending them the event Qt withheld is enough to re-theme
        them exactly once per switch.
        """

        event = QEvent(QEvent.Type.PaletteChange)
        for widget in app.allWidgets():
            if widget.isWindow():
                continue
            if not widget.testAttribute(Qt.WidgetAttribute.WA_SetPalette):
                continue
            QCoreApplication.sendEvent(widget, event)
            # A handler rebuilds the style sheet, but rebuilding it is not the same
            # as repainting: the widget keeps the *old* pixels in its backing store
            # until something else marks it dirty, which on screen looked like "the
            # text never changed" until a later repaint (hover, a timer) landed.
            widget.update()

    @staticmethod
    def _mix(first: QColor, second: QColor, ratio: float) -> QColor:
        """Blend two colours; ``ratio`` 0 keeps *first*, 1 returns *second*."""

        ratio = max(0.0, min(1.0, ratio))
        return QColor(
            round(first.red() * (1 - ratio) + second.red() * ratio),
            round(first.green() * (1 - ratio) + second.green() * ratio),
            round(first.blue() * (1 - ratio) + second.blue() * ratio),
        )


__all__ = ["ThemeManager", "ThemeColors", "LIGHT_THEME", "DARK_THEME"]
