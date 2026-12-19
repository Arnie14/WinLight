# SPDX-License-Identifier: GPL-3.0-only
"""The settings window, laid out like Windows 11's Settings app: pages in a
navigation pane, each a title and cards of settings.

- Night Light: modelled on KDE System Settings > Display & Monitor > Night
  Light, plus pausing it for apps and fullscreen games (f.lux's "disable for").
- Brightness: the brightness schedule, brightness options, dimming when idle.
- Displays: each display and how it is controlled, the compatibility report,
  and display names and visibility.
- General: startup and focus, and about.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import fields, replace
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, QStandardPaths, Qt, QTime, QTimer, QTimeZone, QUrl, Signal
from PySide6.QtGui import QCursor, QDesktopServices, QGuiApplication, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from nightlight import APP_NAME, AUTHOR, REPO_URL, display_version
from nightlight.color.controller import NightLightController
from nightlight.config import (
    MAX_IDLE_MINUTES,
    MAX_SOLAR_TRANSITION_MINUTES,
    MAX_TRANSITION_MINUTES,
    AppConfig,
    GeneralConfig,
    Mode,
    NightLightConfig,
)
from nightlight.core import locations
from nightlight.core.brightness_schedule import describe as describe_schedule
from nightlight.core.brightness_schedule import location_of, scheduled_level
from nightlight.core.colortemp import limited_displays
from nightlight.core.schedule import OverrideKind, compute_state
from nightlight.hardware.gamma import GammaBusy
from nightlight.ui import icons
from nightlight.ui import theme as theme_module
from nightlight.ui.day_ribbon import BrightnessDay, DayRibbon
from nightlight.ui.night_light_text import night_light_status, schedule_description
from nightlight.ui.preview_notice import PreviewNotice
from nightlight.ui.prompt import Prompt
from nightlight.ui.schedule_editor import ScheduleEditor
from nightlight.ui.settings_parts import ActionBar, Card, NavButton, PageTitle, SectionLabel, SettingRow, StatusBadge, ToggleSwitch, time_field
from nightlight.ui.settings_widgets import AppList, DisplayList
from nightlight.ui.shortcut_editor import ShortcutEditor
from nightlight.ui.widgets import SecondaryLabel, Separator, TemperatureSlider, WindowsNightLightNotice, set_heading_font

log = logging.getLogger(__name__)

# Like KDE, "Always off" is a choice in the list even though it is stored as
# enabled=False rather than as a mode.
ALWAYS_OFF = "off"
SWITCHING_TIMES = {
    ALWAYS_OFF: "Always off",
    Mode.ALWAYS: "Always on",
    Mode.LOCATION: "Sunset to sunrise",
    Mode.TIMES: "Custom times",
}
# The location choice for typing in latitude and longitude.
CUSTOM_LOCATION = ""
CUSTOM_LOCATION_LABEL = "Custom location"
# Pages keep this much space on the right besides the scrollbar's width,
# taken up when a page needs no scrollbar: card edges stay put between pages
# and line up with the notices above them.
PAGE_RIGHT = 32
# Controls on the right of the cards share widths, so they end on one line.
WIDE_FIELD = 300
NARROW_FIELD = 120
# The logo beside the name: Winlight's own, at dusk, whatever night light
# does; only the tray icon follows it.
HEADER_ICON = 64
PREFERRED_SIZE = (960, 760)
# Kept free around the window on small screens; the title bar's height,
# which Qt's sizes leave out.
SCREEN_MARGIN = 16
FRAME_HEIGHT = 40
PAGES = ("Night Light", "Brightness", "Displays", "Shortcuts", "General")
THEME_CHOICES = {"system": "Match Windows", "light": "Light", "dark": "Dark"}
# Sleep-friendly night light, from what sleep researchers advise: dim, warm
# light for the 2-3 hours before bed (Harvard Health, "Blue light has a dark
# side"; Chang et al., PNAS 2015, on screens delaying melatonin). 2700 K is
# an incandescent bulb's color, f.lux's default at night.
SLEEP_KELVIN = 2700
SLEEP_LEAD_HOURS = 3  # night light starts warming this long before bedtime
SLEEP_TRANSITION_MINUTES = 60  # so it is fully warm 2 hours before bed, and day light is back by the wake-up time
SLEEP_ADVICE = (
    "Bright, blue-rich light in the evening can delay melatonin, the hormone that helps you fall asleep. Sleep "
    f"researchers recommend dim, warm light (around {SLEEP_KELVIN} K, like an incandescent bulb) for the two to three "
        "hours before bed. Windows may limit how warm a display can go; Winlight then uses the warmest setting each display "
    "accepts. This is general guidance, not medical advice"
)
# The 24-hour preview, at LightBulb's pace (DashboardViewModel.UpdateInstant):
# 5 minutes of the day every 50 ms: a day in 15 to 20 seconds (Windows' timers run late).
DAY_PREVIEW_TICK_MS = 50
DAY_PREVIEW_STEP = timedelta(minutes=5)
# Windows' limit on how far colors can change (win32.expand_gamma_range and
# restore_gamma_range), worded after LightBulb's "Limited gamma range" message.
# The row always shows the limit's state: locked or unlocked, and whether
# that's in effect yet (Windows applies a change at the next sign-in).
HOW_UNLOCKING_WORKS = ("Unlocking sets the GdiIcmGammaRange setting, as f.lux and LightBulb do, after Windows asks for "
                       "administrator approval")
LIMIT_STATES = {
    ("locked", True): "Locked: Windows holds night light back ({displays}). " + HOW_UNLOCKING_WORKS,
    ("locked", False): ("Locked (Windows' default): it isn't holding night light back at this temperature. If night "
                        "light stops short of a warmer one, unlock it. " + HOW_UNLOCKING_WORKS),
    ("unlocked", True): ("Unlocked, but not in effect yet: Windows applies it after you sign out and back in, or "
                         "restart"),
    ("unlocked", False): ("Unlocked: night light can go as warm as you set it. Locking again puts Windows' limit back "
                          "(after you sign out); f.lux and LightBulb use the same setting"),
    ("locked again", False): ("Locked again: Windows puts its limit back after you sign out and back in, or "
                              "restart. Until then night light can still go as warm as you set it"),
}
LIMIT_OUTCOMES = {
    "cancelled": "Nothing was changed: the administrator prompt was declined.",
    "failed": "It couldn't be changed; the log says why.",
}
# The page each general setting is on (the other sections have a page each):
# a page with unsaved changes gets a dot in the navigation pane.
GENERAL_PAGES = {
    "remember_brightness": 1, "link_brightness": 1, "software_dimming": 1, "follow_laptop_brightness": 1, "idle_dim": 1,
    "idle_minutes": 1, "idle_level": 1, "idle_exempt_apps": 1, "keep_brightness_on_power_change": 1,
    "keep_calibration": 2,
    "shortcut_overlay": 3,
    "start_with_windows": 4, "start_minimized": 4, "respect_fullscreen": 4, "check_for_updates": 4, "theme": 4, "accent": 4,
}
COMMAND_REFERENCE_URL = f"{REPO_URL}/blob/main/docs/command-line.md"
CLI_EXAMPLES = (
    ("winlight-cli --list", "the displays, with their numbers and brightness"),
    ("winlight-cli --set 40", "every display to 40%"),
    ("winlight-cli --set +10 --display 1", "display 1 brighter by 10%"),
    ("winlight-cli --night-light toggle", "night light on or off"),
)


WINDOWS_SCREEN_SETTINGS_URL = "ms-settings:powersleep"
FOLLOW_LAPTOP_TEXT = "External displays match the built-in display when its brightness changes"
FOLLOW_LAPTOP_NO_PANEL = "Needs a laptop's built-in display, and none is connected"


def windows_timeout_note(dim_s: int | None, off_s: int | None, idle_minutes: int) -> str:
    """What Windows' own screen timeout does beside "Dim displays when I'm
    away" (winsystem.screen_timeouts, for the power source in use); "" when
    Windows never dims or turns off the screen."""
    from nightlight.brightness.idle_dim import MIN_DIMMED_S, WINDOWS_LEAD_S, duration

    times = [(s, what) for s, what in ((dim_s, "dims the screen"), (off_s, "turns the screen off")) if s]
    if not times:
        return ""
    first, what = min(times)
    when = duration(first)
    if idle_minutes * 60 >= first - WINDOWS_LEAD_S - MIN_DIMMED_S:  # as IdleDimmer.check: not worth dimming
        return (f"Windows {what} after {when}, before {APP_NAME} would dim it at {idle_minutes} min, so {APP_NAME} "
                "doesn't dim it. Choose a shorter time above, or a longer screen timeout in Windows")
    return (f"Windows {what} after {when}. {APP_NAME} dims it first, and brings it back a few seconds before Windows "
            "does, so the screen wakes at its usual brightness. Windows' screen timeout can be changed or turned off in "
            "its settings")


def changed_settings(config: AppConfig, saved: AppConfig) -> str:
    """Which settings differ, by page and name, for the log: "Night Light
    (night_temperature), General (theme)". Never their values: a city, app
    names and display names are personal."""
    by_page: dict[int, list[str]] = {}
    for page, section in ((0, "night_light"), (1, "brightness_schedule")):
        old, new = getattr(saved, section), getattr(config, section)
        by_page[page] = [f.name for f in fields(new) if getattr(new, f.name) != getattr(old, f.name)]
    if config.displays != saved.displays:
        by_page[2] = ["display names or visibility"]
    if config.shortcuts != saved.shortcuts:
        by_page[3] = [f"{len(config.shortcuts)} shortcuts"]
    for f in fields(config.general):
        if getattr(config.general, f.name) != getattr(saved.general, f.name):
            by_page.setdefault(GENERAL_PAGES.get(f.name, 4), []).append(f.name)
    return ", ".join(f"{PAGES[page]} ({', '.join(names)})" for page, names in sorted(by_page.items()) if names)


def changed_pages(config: AppConfig, saved: AppConfig) -> set[int]:
    """The pages (by index) whose settings differ from the saved ones."""
    pages = set()
    if config.night_light != saved.night_light:
        pages.add(0)
    if config.brightness_schedule != saved.brightness_schedule:
        pages.add(1)
    if config.displays != saved.displays:
        pages.add(2)
    if config.shortcuts != saved.shortcuts:
        pages.add(3)
    pages |= {page for name, page in GENERAL_PAGES.items() if getattr(config.general, name) != getattr(saved.general, name)}
    return pages


GAMMA_BUSY = "A change to the display colors is stuck, probably in the display driver. Try again in a moment."
# When "never pause late at night" starts (config.NEVER_PAUSE_FROM).
NEVER_PAUSE_CHOICES = {
    "evening": "When night light starts warming",
    "night": "When night light is fully on",
    "time": "At a set time, such as bedtime",
}
NIGHT_DESCRIPTION = "Lower values are warmer. Drag to preview"


class SettingsWindow(QWidget):
    applied = Signal(object)  # AppConfig

    def __init__(
        self,
        controller: NightLightController,
        config: AppConfig,
        can_autostart: bool = True,
        monitors=None,
        scheduler=None,
        compatibility: Callable[[], list] | None = None,
        report: Callable[[], str] | None = None,
        running_apps: Callable[[], list[str]] = list,
        report_problem: Callable[[], None] | None = None,
        warmest: Callable[[], dict[str, int]] | None = None,
        display_name: Callable[[str], str] | None = None,
        reload_calibrations: Callable[[], dict[str, str]] | None = None,
        forget_calibrations: Callable[[], int] | None = None,
        unlock_warmer: Callable[[], str] | None = None,
        lock_warmer: Callable[[], str] | None = None,
        warmer_unlocked: Callable[[], bool] = lambda: False,
        shortcut_status: Callable[[str], str] | None = None,
        pause_shortcuts: Callable[[bool], None] | None = None,
        check_updates: Callable[[], None] | None = None,
        show_welcome: Callable[[], None] | None = None,
        screen_timeouts: Callable[[], tuple[int | None, int | None, int | None]] | None = None,
    ) -> None:
        super().__init__()
        self._controller = controller
        self._screen_timeouts = screen_timeouts  # winsystem.screen_timeouts: Windows' own dim and off times
        # GDI name -> the warmest Windows accepted there (gamma backend), and
        # a display's name from its GDI name, for the Windows limit note.
        self._warmest = warmest or dict
        self._display_name = display_name or (lambda gdi_name: gdi_name)
        self._monitors = monitors
        self._scheduler = scheduler
        self._compatibility = compatibility
        self._report = report
        self._running_apps = running_apps
        self._report_problem = report_problem
        self._check_updates = check_updates  # UpdateChecker.check_now
        self._show_welcome = show_welcome
        self._reload_calibrations = reload_calibrations
        self._unlock_warmer = unlock_warmer  # sets GdiIcmGammaRange: "done", "cancelled" or "failed"
        self._lock_warmer = lock_warmer  # removes it again, likewise
        # Shortcuts: Windows' answer for each (ShortcutService.status), and letting
        # go of them while one is recorded (ShortcutService.pause).
        self._shortcut_status = shortcut_status or (lambda _keys: "")
        self._pause_shortcuts = pause_shortcuts
        self._recording = False
        self._warmer_unlocked = warmer_unlocked
        self._restore_box: Prompt | None = None  # asking whether to restore the defaults
        self._close_box: Prompt | None = None  # asking about unsaved changes when closing
        self._unlock_outcome = ""  # how the last Unlock or Lock again went
        self._locked_again = False  # locked again since Windows last applied the limit (at sign-in)
        self._preview_notice: PreviewNotice | None = None  # made when a slider is first held
        # The 24-hour preview: the moment shown now, and when it ends.
        self._day_at: datetime | None = None
        self._day_end: datetime | None = None
        self._day_timer = QTimer(self, interval=DAY_PREVIEW_TICK_MS)
        self._day_timer.timeout.connect(self._day_preview_step)
        self._forget_calibrations = forget_calibrations
        self._display_prefs = config.displays
        self._saved = replace(config, night_light=controller.config)
        self._mode_while_off = self._saved.night_light.mode
        self._ribbon_config = self._saved.night_light  # what the day ribbon shows
        self._brightness_ribbon_config = (self._saved.brightness_schedule, location_of(self._saved.night_light))
        self.setWindowTitle(f"{APP_NAME} Settings")
        self.setWindowIcon(icons.app_icon())

        self._build_controls(can_autostart)
        self._stack = QStackedWidget()
        for page in (self._night_light_page(), self._brightness_page(), self._displays_page(), self._shortcuts_page(),
                     self._general_page()):
            self._stack.addWidget(_scrolling(page))
        # Each page opens at its top, rather than where it was last left.
        self._stack.currentChanged.connect(self._scroll_to_top)

        # Shown while a temporary override from the tray/flyout is in effect.
        self.banner = Card()
        banner_row = QWidget()
        banner_layout = QHBoxLayout(banner_row)
        banner_layout.setContentsMargins(16, 10, 12, 10)
        self.banner_text = QLabel()
        self.banner_text.setWordWrap(True)
        self.banner_button = QPushButton()
        self.banner_button.clicked.connect(self._resume_from_banner)
        banner_layout.addWidget(self.banner_text, 1)
        banner_layout.addWidget(self.banner_button)
        self.banner.add(banner_row)

        Button = QDialogButtonBox.StandardButton
        self.buttons = ActionBar()
        # Bound methods, not lambdas holding self: a lambda on a child's signal
        # makes a cycle that PySide deletes twice when it's collected.
        self.buttons.button(Button.RestoreDefaults).clicked.connect(self._restore_defaults)
        self.buttons.button(Button.Reset).clicked.connect(self._reset_to_saved)
        self.buttons.button(Button.Apply).clicked.connect(self._apply)

        content = QVBoxLayout()
        content.setContentsMargins(0, 20, 0, 0)
        content.setSpacing(0)
        # Shown while Windows' own Night Light is on too: the tints stack.
        self.windows_night_light = WindowsNightLightNotice()
        notice_holder = QWidget()
        notice_layout = QVBoxLayout(notice_holder)
        notice_layout.setContentsMargins(28, 0, PAGE_RIGHT + _scrollbar_width(), 12)
        notice_layout.addWidget(self.windows_night_light)
        self._notice_holder = notice_holder
        notice_holder.setVisible(False)
        content.addWidget(notice_holder)
        banner_holder = QWidget()
        banner_holder_layout = QVBoxLayout(banner_holder)
        banner_holder_layout.setContentsMargins(28, 0, PAGE_RIGHT + _scrollbar_width(), 12)
        banner_holder_layout.addWidget(self.banner)
        self._banner_holder = banner_holder
        content.addWidget(banner_holder)
        content.addWidget(self._stack, 1)
        content.addWidget(Separator())
        footer = QVBoxLayout()
        footer.setContentsMargins(28, 14, PAGE_RIGHT + _scrollbar_width(), 16)
        footer.addWidget(self.buttons)
        content.addLayout(footer)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._navigation())
        layout.addLayout(content, 1)
        self.resize(*PREFERRED_SIZE)
        self.setMinimumSize(720, 480)
        self._placed = False

        for signal in (
            self.mode.currentIndexChanged,
            self.day_temperature.valueChanged,
            self.night_temperature.valueChanged,
            self.latitude.valueChanged,
            self.longitude.valueChanged,
            self.night_start.timeChanged,
            self.day_start.timeChanged,
            self.transition.valueChanged,
            self.solar_transition.currentIndexChanged,
            self.theme.currentIndexChanged,
            self.accent.currentIndexChanged,
            self.pause_automatically.toggled,
            self.start_with_windows.toggled,
            self.start_minimized.toggled,
            self.remember_brightness.toggled,
            self.link_brightness.toggled,
            self.software_dimming.toggled,
            self.schedule.changed,
            self.respect_fullscreen.toggled,
            self.check_for_updates.toggled,
            self.follow_laptop.toggled,
            self.keep_on_power_change.toggled,
            self.shortcut_editor.changed,
            self.shortcut_overlay.toggled,
            self.idle_dim.toggled,
            self.idle_minutes.valueChanged,
            self.idle_level.valueChanged,
            self.exempt_fullscreen.toggled,
            self.pause_for_apps.toggled,
            self.exempt_apps.changed,
            self.never_pause.toggled,
            self.never_pause_from.currentIndexChanged,
            self.never_pause_time.timeChanged,
            self.idle_exempt_apps.changed,
            self.displays.changed,
            self.keep_calibration.toggled,
        ):
            signal.connect(self._on_changed)
        self.location.currentIndexChanged.connect(self._on_location_picked)
        self.shortcut_editor.recordingChanged.connect(self._set_recording)
        for slider in (self.day_temperature, self.night_temperature):
            self._connect_preview(slider)
        controller.changed.connect(self._update_status)
        controller.changed.connect(self._update_windows_limit)  # a limit is learnt when Windows refuses a ramp
        self.night_temperature.valueChanged.connect(self._update_windows_limit)
        if scheduler is not None:
            scheduler.changed.connect(self._update_schedule_status)
        if monitors is not None:
            # Bound: a lambda here would keep every settings window alive as long as the monitors.
            monitors.monitorsChanged.connect(self._displays_changed)
            monitors.monitorsChanged.connect(self._refresh_display_names)
            monitors.monitorsChanged.connect(self._update_follow_laptop)
            if hasattr(monitors, "displayChanged"):
                monitors.displayChanged.connect(self._displays_changed)
        for button in (self.copy_report, self.save_report):
            button.setEnabled(report is not None)
        self.refresh_displays.setEnabled(monitors is not None)

        self._load(self._saved)
        self._update_windows_limit()
        self._update_displays()
        self._update_follow_laptop()

    # Pages ------------------------------------------------------------------

    def page_titles(self) -> list[str]:
        return list(PAGES)

    def page_count(self) -> int:
        return self._stack.count()

    def show_page(self, index: int) -> None:
        self._nav[index].setChecked(True)
        self._stack.setCurrentIndex(index)

    def current_page(self) -> int:
        return self._stack.currentIndex()

    def _navigation(self) -> QWidget:
        """The pages, and at the foot (level with Reset and Apply) "Restore
        defaults", which concerns every page, and the version."""
        pane = QWidget()
        pane.setFixedWidth(252)
        outer = QVBoxLayout(pane)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        top = QWidget()
        layout = QVBoxLayout(top)
        layout.setContentsMargins(14, 26, 10, 16)
        layout.setSpacing(3)
        identity = QHBoxLayout()
        identity.setContentsMargins(8, 0, 4, 28)
        identity.setSpacing(12)
        self._header_icon = QLabel()
        self._header_icon.setFixedSize(HEADER_ICON, HEADER_ICON)
        self._logo = icons.app_icon()
        self._draw_header_icon()
        name = QVBoxLayout()
        name.setSpacing(2)
        title = QLabel(APP_NAME)
        set_heading_font(title, 1.6)
        name.addWidget(title)
        tagline = SecondaryLabel("Brightness and night light for every display", scale=0.95)
        tagline.setWordWrap(True)
        name.addWidget(tagline)
        identity.addWidget(self._header_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        identity.addLayout(name, 1)
        layout.addLayout(identity)
        group = QButtonGroup(self)
        group.idClicked.connect(self._stack.setCurrentIndex)  # each button's id is its page
        self._nav: list[NavButton] = []
        for index, (text, glyph) in enumerate(zip(PAGES, (icons.moon_glyph, icons.sun_glyph, icons.display_glyph, icons.keyboard_glyph, icons.gear_glyph))):
            button = NavButton(text, glyph)
            group.addButton(button, index)
            layout.addWidget(button)
            self._nav.append(button)
        self._nav[0].setChecked(True)
        layout.addStretch(1)
        outer.addWidget(top, 1)
        outer.addWidget(Separator())
        foot = QHBoxLayout()
        foot.setContentsMargins(22, 14, 16, 16)  # as the window's footer, so the two lines meet
        foot.setSpacing(8)
        restore = self.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults)
        restore.setToolTip("Every page back to its default settings (asks first; nothing is saved until Apply)")
        foot.addWidget(restore)
        foot.addStretch(1)
        version = SecondaryLabel(display_version(), scale=0.88)
        version.setToolTip(f"{APP_NAME} {display_version()}")
        foot.addWidget(version)
        outer.addLayout(foot)
        return pane

    def _build_controls(self, can_autostart: bool) -> None:
        # Night Light
        self.mode = QComboBox()
        for key, label in SWITCHING_TIMES.items():
            self.mode.addItem(label, key)
        self.location = _location_combo()
        self.location.setAccessibleName("Location")
        self.use_system_zone = QPushButton("Detect", toolTip="Use the city of your PC's time zone")
        self.use_system_zone.clicked.connect(self._pick_system_zone)
        self._location_row = QWidget()
        location_layout = QHBoxLayout(self._location_row)
        location_layout.setContentsMargins(0, 0, 0, 0)
        location_layout.setSpacing(8)
        location_layout.addWidget(self.location, 1)
        location_layout.addWidget(self.use_system_zone)
        self.latitude = QDoubleSpinBox(minimum=-90, maximum=90, decimals=4, suffix="°")
        self.longitude = QDoubleSpinBox(minimum=-180, maximum=180, decimals=4, suffix="°")
        self.night_start = time_field()
        self.day_start = time_field()
        self.transition = QSpinBox(minimum=1, maximum=MAX_TRANSITION_MINUTES, suffix=" min")
        # Sunrise and sunset: twilight's own length, none, or a chosen length.
        self.solar_transition = QComboBox()
        self.solar_transition.addItem("Twilight (about 30 min)", -1)
        self.solar_transition.addItem("None", 0)
        for minutes in range(5, MAX_SOLAR_TRANSITION_MINUTES + 1, 5):
            self.solar_transition.addItem(f"{minutes} min", minutes)
        self.solar_transition.setMaxVisibleItems(12)
        self.bedtime = time_field()
        self.bedtime.setTime(QTime(23, 0))
        self.wake_time = time_field()
        self.wake_time.setTime(QTime(7, 0))
        self.use_sleep_schedule = QPushButton("Use sleep schedule")
        self.use_sleep_schedule.setToolTip(f"Custom times from your bedtime and wake-up time, {SLEEP_KELVIN} K or warmer, "
                                           f"and a {SLEEP_TRANSITION_MINUTES}-minute transition. Click Apply to keep them")
        self.use_sleep_schedule.clicked.connect(self._use_sleep_schedule)
        self.use_sleep_warmth = QPushButton("Use warmth only")
        self.use_sleep_warmth.setToolTip(f"Sets night light to {SLEEP_KELVIN} K or warmer and keeps your schedule. "
                                         "Click Apply to keep it")
        self.use_sleep_warmth.clicked.connect(self._use_sleep_warmth)
        self.day_temperature = TemperatureSlider()
        self.night_temperature = TemperatureSlider()
        for field in (self.mode, self._location_row, self.solar_transition):
            field.setFixedWidth(WIDE_FIELD)
        for slider in (self.day_temperature, self.night_temperature):
            slider.setFixedWidth(WIDE_FIELD + 40)
        for field in (self.latitude, self.longitude, self.night_start, self.day_start, self.transition, self.bedtime, self.wake_time):
            field.setFixedWidth(NARROW_FIELD)
        self.schedule_info = SecondaryLabel(scale=0.92)
        self.schedule_info.setWordWrap(True)
        self.exempt_fullscreen = ToggleSwitch("Pause night light for fullscreen apps")
        self.pause_for_apps = ToggleSwitch("Pause night light for selected apps")
        self.pause_automatically = ToggleSwitch("Pause night light automatically for video, calls, games and color work")
        self.exempt_apps = AppList(self._running_apps)
        self.never_pause = ToggleSwitch("Never pause night light late at night")
        self.never_pause_from = QComboBox()
        for key, label in NEVER_PAUSE_CHOICES.items():
            self.never_pause_from.addItem(label, key)
        self.never_pause_from.setFixedWidth(WIDE_FIELD)
        self.never_pause_time = time_field()
        self.never_pause_time.setFixedWidth(NARROW_FIELD)
        self.never_pause_from.setAccessibleName("Never pause starting from")
        self.never_pause_time.setAccessibleName("Never pause starting at")
        self._never_pause_when = QWidget()
        when = QHBoxLayout(self._never_pause_when)
        when.setContentsMargins(0, 0, 0, 0)
        when.setSpacing(8)
        when.addWidget(SecondaryLabel("Starting"))
        when.addWidget(self.never_pause_from)
        when.addWidget(self.never_pause_time)
        when.addStretch(1)

        # Brightness
        self.schedule = ScheduleEditor()
        self.remember_brightness = ToggleSwitch("Remember each display's brightness")
        self.link_brightness = ToggleSwitch("Change all displays together")
        self.follow_laptop = ToggleSwitch("External displays follow the laptop's brightness keys")
        self.keep_on_power_change = ToggleSwitch("Keep the built-in display's brightness when plugging in or unplugging")
        self.software_dimming = ToggleSwitch("Dim displays without brightness control")
        self.idle_dim = ToggleSwitch("Dim displays when I'm away")
        self.idle_minutes = QSpinBox(minimum=1, maximum=MAX_IDLE_MINUTES, suffix=" min")
        self.idle_level = QSpinBox(minimum=0, maximum=100, singleStep=5, suffix="%")
        for field in (self.idle_minutes, self.idle_level):
            field.setFixedWidth(NARROW_FIELD)
        self.idle_exempt_apps = AppList(self._running_apps, "Never dim while this app is in front")

        # General
        self.start_with_windows = ToggleSwitch(f"Start {APP_NAME} when I sign in")
        self.start_minimized = ToggleSwitch("Start minimized in the system tray")
        self.respect_fullscreen = ToggleSwitch("Never open over fullscreen games, videos or presentations")
        self.check_for_updates = ToggleSwitch("Check for updates")
        self.check_now = QPushButton("Check now")
        self.check_now.clicked.connect(self._check_updates_now)
        self.update_status = SecondaryLabel("")
        self.update_status.setOpenExternalLinks(True)
        self.update_status.setWordWrap(True)
        self.theme = QComboBox()
        for key, label in THEME_CHOICES.items():
            self.theme.addItem(label, key)
        self.theme.setFixedWidth(NARROW_FIELD + 80)
        self.accent = QComboBox()
        for key, label in theme_module.ACCENT_NAMES.items():
            self.accent.addItem(label, key)
        self.accent.setFixedWidth(NARROW_FIELD + 80)
        if not can_autostart:
            self.start_with_windows.setEnabled(False)
            self.start_with_windows.setToolTip("Not available on this system")

        # Displays
        self.displays = DisplayList()

        # Shortcuts
        self.shortcut_editor = ShortcutEditor()
        self.shortcut_overlay = ToggleSwitch("Show the change on screen")
        self.keep_calibration = ToggleSwitch("Keep each display's color calibration")
        self.refresh_displays = QPushButton("Detect again")
        self.copy_report = QPushButton("Copy report")
        self.save_report = QPushButton("Save report…")
        self.refresh_displays.clicked.connect(self._detect_displays)
        self.copy_report.clicked.connect(self._copy_report)
        self.save_report.clicked.connect(self._save_report)

    def _night_light_page(self) -> QWidget:
        page, layout = _page("Night Light", "Warmer colors in the evening reduce the blue light from your displays.")
        # Today, from the settings on this page (applied or not).
        self.day_ribbon = DayRibbon(
            lambda moment: compute_state(self._ribbon_config, moment, zone=self._controller.zone).temperature, self._controller.now,
            zone=lambda: self._controller.zone)
        layout.addWidget(self.day_ribbon)
        # What night light is doing now, and its next changes, under the day.
        self.now_status = SecondaryLabel(scale=0.92)
        self.now_status.setContentsMargins(4, 6, 4, 0)
        layout.addWidget(self.now_status)
        self.schedule_info.setContentsMargins(4, 2, 4, 0)
        layout.addWidget(self.schedule_info)
        layout.addSpacing(16)
        self._night_card = Card()
        self._field_rows: dict[QWidget, QWidget] = {}
        for field, title, description in (
            (self.mode, "Schedule", "When night light is on"),
            (self._location_row, "Location", "Used to calculate sunset and sunrise"),
            (self.latitude, "Latitude", "Degrees north (negative for south)"),
            (self.longitude, "Longitude", "Degrees east (negative for west)"),
            (self.night_start, "Turn on at", "When the evening transition starts"),
            (self.day_start, "Turn off at", "When the morning transition starts"),
            (self.transition, "Transition", "How long the change between day and night takes"),
            (self.solar_transition, "Transition", ("Starts at sunset in the evening and ends at sunrise in the morning. "
                                                    "Twilight lasts longer in some places and seasons")),
        ):
            self._field_rows[field] = self._night_card.add(SettingRow(title, description, field))
        self.preview_day = QPushButton("Preview")
        self.preview_day.clicked.connect(self._toggle_day_preview)
        self._day_row = self._night_card.add(SettingRow("Preview 24 hours", "Plays the next day of these settings on screen in "
                                                        "about 20 seconds, before you apply them", self.preview_day))
        layout.addWidget(self._night_card)
        layout.addWidget(SectionLabel("Color temperature"))
        self._temperature_card = Card()
        self._field_rows[self.day_temperature] = self._temperature_card.add(SettingRow("Day", "6500 K is neutral, with no filter",
                                                                                         self.day_temperature))
        self._night_row = self._temperature_card.add(SettingRow("Night", NIGHT_DESCRIPTION, self.night_temperature))
        self.unlock_warmer = QPushButton("Unlock…")
        self.unlock_warmer.clicked.connect(self._unlock_or_lock)
        self._unlock_row = self._temperature_card.add(SettingRow("Windows' color limit", HOW_UNLOCKING_WORKS, self.unlock_warmer))
        layout.addWidget(self._temperature_card)
        layout.addWidget(SectionLabel("Sleep"))
        self._sleep_card = Card()
        self._sleep_card.add(SettingRow("Sleep-friendly night light", SLEEP_ADVICE))
        self._bedtime_row = self._sleep_card.add(SettingRow("Bedtime", f"Night light starts {SLEEP_LEAD_HOURS} hours before "
                                                            "and is fully warm 2 hours before", self.bedtime))
        self._wake_row = self._sleep_card.add(SettingRow("Wake-up time", "Day light is fully back by this time", self.wake_time))
        sleep_buttons = QWidget()
        sleep_layout = QHBoxLayout(sleep_buttons)
        sleep_layout.setContentsMargins(0, 0, 0, 0)
        sleep_layout.setSpacing(8)
        sleep_layout.addWidget(self.use_sleep_warmth)
        sleep_layout.addWidget(self.use_sleep_schedule)
        self._sleep_card.add(SettingRow("Apply the recommendation", "The full schedule uses custom times built from your bedtime "
                                        "and wake-up time. Warmth only keeps your current schedule", sleep_buttons))
        layout.addWidget(self._sleep_card)
        layout.addWidget(SectionLabel("Pause night light"))
        pause = Card()
        pause.add(SettingRow("Fullscreen apps", "Pauses whenever any app covers the whole display, whatever it is: a "
                             "game, a film, a browser or slides in fullscreen. Night light returns when the app leaves "
                             "fullscreen", self.exempt_fullscreen))
        pause.add(SettingRow("Video, calls and color work", "Pauses for what an app is doing, even in a window: while "
                             "Windows reports a video playing, a call or a presentation, or a game in exclusive fullscreen, "
                             "and while a photo, video or design app is in front (Photoshop, Lightroom, DaVinci Resolve). "
                             "Windows doesn't say which app it is, so now and then one may be missed, or the display in "
                             "front paused instead", self.pause_automatically))
        pause.add(SettingRow("Selected apps", "Pauses whenever an app you choose is in front, in a window or fullscreen",
                             self.pause_for_apps, below=self.exempt_apps))
        pause.add(SettingRow("Never pause late at night", "Keeps night light on even for the apps above, from the point you "
                             "choose until the morning, so a late film or game doesn't undo it",
                             self.never_pause, below=self._never_pause_when))
        layout.addWidget(pause)
        pause_hint = SecondaryLabel("Each option works on its own: turn on any of them. Night light pauses only on the display "
                                    "showing the app, and comes back when you switch away from it, minimize it or close it.",
                                    scale=0.9)
        pause_hint.setWordWrap(True)
        pause_hint.setContentsMargins(4, 8, 4, 0)
        layout.addWidget(pause_hint)
        return page

    def _brightness_page(self) -> QWidget:
        page, layout = _page("Brightness", "Schedule brightness by time of day, and choose how it is kept.")
        # The schedule's day, as Night Light shows its own: from the settings on this page, applied or not.
        self.brightness_ribbon = BrightnessDay(self._scheduled_level_at, self._controller.now, zone=lambda: self._controller.zone)
        self._brightness_day = QWidget()  # shown while the schedule is on
        day_layout = QVBoxLayout(self._brightness_day)
        day_layout.setContentsMargins(0, 0, 0, 14)
        day_layout.addWidget(self.brightness_ribbon)
        layout.addWidget(self._brightness_day)
        layout.addWidget(self.schedule)
        layout.addWidget(SectionLabel("Behavior"))
        options = Card()
        options.add(SettingRow("Remember each display's brightness", "Restores levels after startup, sleep or reconnecting "
                               "a display", self.remember_brightness))
        options.add(SettingRow("Change all displays together", "Moving one slider adjusts every display", self.link_brightness))
        self.follow_laptop_row = SettingRow("Follow the laptop's brightness keys", FOLLOW_LAPTOP_TEXT, self.follow_laptop)
        options.add(self.follow_laptop_row)
        options.add(SettingRow("Keep brightness when plugging in or unplugging",
                               "Windows sets its own level for battery and for mains power; this puts the built-in "
                               "display's back. Your power plans aren't changed", self.keep_on_power_change))
        options.add(SettingRow("Dim displays without brightness control",
                               "Dims TVs and monitors without DDC/CI by adjusting their colors. This doesn't reduce power use",
                               self.software_dimming))
        layout.addWidget(options)
        layout.addWidget(SectionLabel("When I'm away"))
        away = self._away_card = Card()
        away.add(SettingRow("Dim displays when I'm away", "Any keyboard or mouse input restores brightness. Skipped while an "
                            "app keeps the screen on (video, calls, presentations) or a game runs in exclusive fullscreen",
                            self.idle_dim))
        # Shown while it is on (_on_changed).
        self._idle_rows = (
            away.add(SettingRow("Dim after", "Time without keyboard or mouse input", self.idle_minutes)),
            away.add(SettingRow("Dim to", "Displays already below this level stay as they are", self.idle_level)),
            away.add(SettingRow("Never dim while these apps are in front", "For apps that don't keep the screen on themselves, "
                                "such as some media players and call apps", below=self.idle_exempt_apps)),
        )
        # Windows' own screen timeout, beside it (_update_windows_timeout).
        self.windows_timeout = QPushButton("Screen timeout…")
        self.windows_timeout.setToolTip("Opens Windows' Screen and sleep settings")
        self.windows_timeout.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(WINDOWS_SCREEN_SETTINGS_URL)))
        self._windows_timeout_row = away.add(SettingRow("Windows' screen timeout", "", self.windows_timeout))
        layout.addWidget(away)
        return page

    def _displays_page(self) -> QWidget:
        page, layout = _page("Displays", "Your displays, and how Winlight controls their brightness.")
        self._displays_card = Card()
        self._displays_layout = layout
        self._shown_entries: list | None = None
        layout.addWidget(self._displays_card)
        self.display_rows: list[SettingRow] = []
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 10, 0, 0)
        actions.addWidget(self.refresh_displays)
        actions.addStretch(1)
        actions.addWidget(self.copy_report)
        actions.addWidget(self.save_report)
        layout.addLayout(actions)
        self.displays_hint = SecondaryLabel("Hover over a display for details. The report lists everything Winlight knows about "
                                            "each display; attach it to bug reports.", scale=0.9)
        self.displays_hint.setWordWrap(True)
        self.displays_hint.setContentsMargins(2, 8, 2, 0)
        layout.addWidget(self.displays_hint)
        layout.addWidget(SectionLabel("Names and visibility"))
        names = Card()
        names.add(SettingRow("Rename or hide displays", "A custom name replaces the display's name in the panel. Hidden "
                             "displays aren't shown in the panel and are never changed", below=self.displays))
        layout.addWidget(names)
        layout.addWidget(SectionLabel("Color calibration"))
        calibration = Card()
        calibration.add(SettingRow("Keep each display's color calibration",
                                   "Restores a display's calibration when Windows resets it, for example after the screen "
                                   "turns off",
                                   self.keep_calibration))
        self.reload_calibration = QPushButton("Reload")
        self.reload_calibration.clicked.connect(self._reload)
        self.reload_calibration.setEnabled(self._reload_calibrations is not None)
        calibration.add(SettingRow("Reload calibrations", "Reads each display's calibration from its color profile in Windows "
                                   "again and puts it on screen, as Windows does when you sign in",
                                   self.reload_calibration))
        self.forget_calibration = QPushButton("Forget")
        self.forget_calibration.clicked.connect(self._forget)
        self.forget_calibration.setEnabled(self._forget_calibrations is not None)
        calibration.add(SettingRow("Forget remembered calibrations", "Stops putting back calibrations Winlight remembered, "
                                   "such as one you have since removed in Windows",
                                   self.forget_calibration))
        layout.addWidget(calibration)
        self.calibration_result = SecondaryLabel(scale=0.9)
        self.calibration_result.setWordWrap(True)
        self.calibration_result.setContentsMargins(2, 8, 2, 0)
        self.calibration_result.hide()
        layout.addWidget(self.calibration_result)
        return page

    def _shortcuts_page(self) -> QWidget:
        page, layout = _page("Shortcuts", "Keyboard shortcuts for brightness and night light, in any app.")
        layout.addWidget(self.shortcut_editor)
        # Under the shortcuts it is about, not under the on-screen note.
        self.keys_hint = SecondaryLabel("Fn, and many laptops' brightness keys, are handled by the keyboard or the laptop itself "
                                        "and never reach Windows, so they can't be used. Keyboard software can make them send "
                                        "F13 to F24, which can.", scale=0.9)
        self.keys_hint.setWordWrap(True)
        self.keys_hint.setContentsMargins(4, 8, 4, 0)
        layout.addWidget(self.keys_hint)
        layout.addWidget(SectionLabel("On screen"))
        card = Card()
        card.add(SettingRow("Show the change on screen", "The new brightness or night light's state, for a moment above "
                            "the taskbar. Never over a game in fullscreen", self.shortcut_overlay))
        layout.addWidget(card)
        layout.addWidget(SectionLabel("Command line"))
        layout.addWidget(self._command_line_card())
        return page

    def _command_line_card(self) -> Card:
        """How to use winlight-cli: whether it's ready to type, its full path to
        copy otherwise, a few examples, and the full reference. It only looks
        (at PATH); nothing is changed here."""
        card = Card()
        reference = QPushButton("Command reference")
        reference.setToolTip(COMMAND_REFERENCE_URL)
        reference.clicked.connect(self._open_command_reference)
        card.add(SettingRow("winlight-cli", f"Changes brightness and night light from scripts, AutoHotkey, Task Scheduler or "
                            f"a Stream Deck, while {APP_NAME} runs", reference))
        self.copy_cli_path = QPushButton("Copy path")
        self.copy_cli_path.clicked.connect(self._copy_cli_path)
        self._cli_row = card.add(SettingRow("Where it is", "", self.copy_cli_path))
        self.cli_status = self._cli_row.description
        self._update_cli_status()
        examples = QLabel("<table cellspacing='0' cellpadding='3'>" + "".join(
            f"<tr><td style='font-family: Cascadia Mono, Consolas, monospace'>{command}</td><td>&nbsp;&nbsp;{what}</td></tr>"
            for command, what in CLI_EXAMPLES) + "</table>")
        examples.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.add(SettingRow("Examples", "Select one to copy it", None, below=examples))
        return card

    def _update_cli_status(self) -> None:
        found, path = cli_location()
        if found:
            self._cli_row.set_description("Ready: type winlight-cli in a terminal (it's on your PATH)")
        elif path is not None:
            self._cli_row.set_description("Not on your PATH: type its full path instead (Copy path), or reinstall with "
                                    "“Add winlight-cli to PATH” ticked")
        else:
            self._cli_row.set_description("Running from source: the installed build comes with winlight-cli.exe")
        self.copy_cli_path.setVisible(path is not None)
        self._cli_path = path

    def _open_command_reference(self) -> None:
        QDesktopServices.openUrl(QUrl(COMMAND_REFERENCE_URL))

    def _copy_cli_path(self) -> None:
        if self._cli_path is not None:
            QGuiApplication.clipboard().setText(f'"{self._cli_path}"')

    def refresh_shortcut_status(self) -> None:
        """Windows registered (or refused) the shortcuts: show it on each row."""
        self.shortcut_editor.show_status(self._shortcut_status, self._saved.shortcuts)

    def _set_recording(self, recording: bool) -> None:
        self._recording = recording
        if self._pause_shortcuts is not None:
            self._pause_shortcuts(recording)

    def _general_page(self) -> QWidget:
        page, layout = _page("General", f"Startup, appearance, and information about {APP_NAME}.")
        startup = Card()
        startup.add(SettingRow(f"Start {APP_NAME} when I sign in", f"{APP_NAME} runs in the system tray", self.start_with_windows))
        startup.add(SettingRow("Start minimized", "Start in the system tray without opening this window", self.start_minimized))
        layout.addWidget(startup)
        layout.addWidget(SectionLabel("Appearance"))
        appearance = Card()
        appearance.add(SettingRow("Theme", "Light or dark, or the same as Windows", self.theme))
        appearance.add(SettingRow("Accent color", "Used for switches, sliders and buttons", self.accent))
        layout.addWidget(appearance)
        layout.addWidget(SectionLabel("Focus"))
        focus = Card()
        focus.add(SettingRow("Never open over fullscreen apps", f"{APP_NAME} won't open its own windows by itself (the panel, "
                             "Settings at sign-in, hints) while a game, video or presentation is fullscreen, so it can't "
                             "take focus or minimize a game. It doesn't change night light: pausing night light for "
                             "fullscreen apps is on the Night Light page", self.respect_fullscreen))
        layout.addWidget(focus)
        layout.addWidget(SectionLabel("Updates"))
        updates = Card()
        note = SecondaryLabel(f"This is the only time {APP_NAME} connects to the internet. Leave it off if you prefer that, "
                              f"for extra security. While {APP_NAME} is in beta, turning it on is recommended: new versions "
                              "bring fixes and features often.", scale=0.9)
        note.setWordWrap(True)
        updates.add(SettingRow("Check for updates", f"Once a day, asks GitHub whether a newer {APP_NAME} is out and tells "
                               "you. It downloads and installs nothing", self.check_for_updates, below=note))
        if self._check_updates is not None:
            updates.add(SettingRow("Check now", "Asks once, whether or not the daily check is on", self.check_now,
                                   below=self.update_status))
        layout.addWidget(updates)
        layout.addWidget(SectionLabel("About"))
        about = Card()
        about.add(SettingRow(f"{APP_NAME} {display_version()}", "Brightness and night light for every display. "
                             "Free software, licensed under the GPL-3.0", icon=icons.app_icon()))
        self.github = QPushButton("View on GitHub")
        self.github.setToolTip(REPO_URL)
        self.github.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(REPO_URL)))
        about.add(SettingRow(f"Created by {AUTHOR}", "Source code, releases and issue tracker", self.github))
        if self._report_problem is not None:
            report = QPushButton("Report a Problem…")
            report.setToolTip("Saves logs and settings to a zip file in Winlight's Reports folder, without personal details")
            report.clicked.connect(self._report_problem)
            about.add(SettingRow("Report a problem", "Saves the information a bug report needs to one zip file", report))
        notices = third_party_notices()
        if notices is not None:
            view = QPushButton("View notices")
            view.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(notices))))
            about.add(SettingRow("Third-party software", "Qt, Python and the other components Winlight includes, and their licenses",
                                 view))
        if self._show_welcome is not None:
            self.show_welcome = QPushButton("Show")
            self.show_welcome.clicked.connect(self._show_welcome)
            about.add(SettingRow("Welcome screen", "When night light comes on, what on this PC would clash with Winlight, "
                                 "and switching from another app", self.show_welcome))
        logs = QPushButton("Open folder")
        logs.clicked.connect(_open_log_folder)
        about.add(SettingRow("Log files", "The log and diagnostic files Winlight keeps", logs))
        # A request, not a condition: the GPL lets anyone copy and change the
        # code, and asks only what is said here (credit, the license, marked changes).
        self.note = about.add(SettingRow(f"Thank you for using {APP_NAME}", (
            f"{APP_NAME} is made with care for your safety and privacy: it looks after your displays, keeps what it "
            "knows on this PC, and puts your screen back the way it was when it quits. It is open source so that anyone "
            "can check how, and because problems like these are best solved in the open. If you build on its code, "
            "please honor that: keep the credit and the license, say what you changed, and don't present your copy as "
            f"{APP_NAME}. Ideas and problem reports are always welcome on GitHub.")))
        layout.addWidget(about)
        return page

    # Settings ------------------------------------------------------------------

    def current_config(self) -> AppConfig:
        choice = self.mode.currentData()
        enabled = choice != ALWAYS_OFF
        night_light = NightLightConfig(
            enabled=enabled,
            # Qt hands enum data back as a plain str; keep the last mode while off.
            mode=Mode(choice) if enabled else self._mode_while_off,
            day_temperature=self.day_temperature.value(),
            night_temperature=self.night_temperature.value(),
            transition_minutes=self.transition.value(),
            night_start=self.night_start.time().toString("HH:mm"),
            day_start=self.day_start.time().toString("HH:mm"),
            latitude=self.latitude.value(),
            longitude=self.longitude.value(),
            timezone=self.location.currentData() or CUSTOM_LOCATION,
            exempt_apps=self.exempt_apps.apps(),
            exempt_fullscreen=self.exempt_fullscreen.isChecked(),
            pause_for_apps=self.pause_for_apps.isChecked(),
            pause_automatically=self.pause_automatically.isChecked(),
            solar_transition_minutes=self.solar_transition.currentData(),
            never_pause_at_night=self.never_pause.isChecked(),
            never_pause_from=self.never_pause_from.currentData(),
            never_pause_time=self.never_pause_time.time().toString("HH:mm"),
        )
        general = GeneralConfig(
            start_with_windows=self.start_with_windows.isChecked(),
            start_minimized=self.start_minimized.isChecked(),
            remember_brightness=self.remember_brightness.isChecked(),
            link_brightness=self.link_brightness.isChecked(),
            software_dimming=self.software_dimming.isChecked(),
            respect_fullscreen=self.respect_fullscreen.isChecked(),
            check_for_updates=self.check_for_updates.isChecked(),
            follow_laptop_brightness=self.follow_laptop.isChecked(),
            keep_brightness_on_power_change=self.keep_on_power_change.isChecked(),
            idle_dim=self.idle_dim.isChecked(),
            idle_minutes=self.idle_minutes.value(),
            idle_level=self.idle_level.value(),
            keep_calibration=self.keep_calibration.isChecked(),
            idle_exempt_apps=self.idle_exempt_apps.apps(),
            theme=self.theme.currentData(),
            accent=self.accent.currentData(),
            shortcut_overlay=self.shortcut_overlay.isChecked(),
        )
        return AppConfig(night_light=night_light, general=general, brightness_schedule=self.schedule.config(),
                         displays=self.displays.prefs(), shortcuts=self.shortcut_editor.shortcuts())

    def _update_windows_timeout(self) -> None:
        """Read again each time: Windows' settings, or the power source, may
        have changed while Settings was closed."""
        note = ""
        if self._screen_timeouts is not None and self.idle_dim.isChecked():
            try:
                dim, off, _locked = self._screen_timeouts()
                note = windows_timeout_note(dim, off, self.idle_minutes.value())
            except Exception:  # never in the way of Settings
                log.debug("Could not read Windows' screen timeouts", exc_info=True)
        self._windows_timeout_row.set_description(note)
        self._away_card.set_row_visible(self._windows_timeout_row, bool(note))

    def _resume_from_banner(self) -> None:
        self._controller.clear_override("Settings")

    def take_start_with_windows(self, on: bool) -> None:
        """Changed outside this window (the welcome screen's switch): saved
        here too, so Apply doesn't put the old choice back."""
        self._saved = replace(self._saved, general=replace(self._saved.general, start_with_windows=on))
        self.start_with_windows.setChecked(on and self.start_with_windows.isEnabled())

    def set_windows_night_light(self, on: bool | None) -> None:
        """Show the notice while Windows' own Night Light is on too."""
        self.windows_night_light.setVisible(bool(on))
        self._notice_holder.setVisible(bool(on))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and getattr(self, "_shown_entries", None) is not None:
            # The theme changed: the display icons were drawn in the old text colour.
            self._shown_entries = None
            self._update_displays()

    def showEvent(self, event) -> None:
        if not self._placed:
            self._placed = True
            self._fit_to_screen()
        super().showEvent(event)
        self._draw_header_icon()  # on this screen, at its scaling
        self._update_windows_timeout()
        # Opening, Qt gives focus back to the entry used last; the current one takes it.
        self._nav[self.current_page()].setFocus(Qt.FocusReason.OtherFocusReason)

    def _fit_to_screen(self) -> None:
        """Open centered, and no larger than the screen's free area: with a
        normal size taller than the screen (960x760 at 150% on a 1080p
        laptop), restoring from maximized looked like nothing happened."""
        screen = QGuiApplication.screenAt(QCursor.pos()) or self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        width = max(self.minimumWidth(), min(PREFERRED_SIZE[0], area.width() - 2 * SCREEN_MARGIN))
        height = max(self.minimumHeight(), min(PREFERRED_SIZE[1], area.height() - FRAME_HEIGHT - 2 * SCREEN_MARGIN))
        self.resize(width, height)
        self.move(area.x() + max(0, (area.width() - width) // 2),
                  area.y() + max(0, (area.height() - height - FRAME_HEIGHT) // 2))

    def _is_users_close(self, event) -> bool:
        """The title bar's X or Alt+F4 (spontaneous), not the app quitting:
        Qt closes every window then, and a refusal would cancel the quit."""
        return event.spontaneous()

    def closeEvent(self, event) -> None:
        if self.current_config() != self._saved:
            if self._is_users_close(event):
                event.ignore()  # asked first; closed again once answered
                self._ask_before_closing()
                return
            self._load(self._saved)  # quitting: unsaved changes are dropped, nothing asked
        if self._recording:
            self._set_recording(False)  # closed while recording: the shortcuts work again
        self._stop_day_preview()
        self._preview(None)
        # Opened again, the window starts afresh: the first page, at its top,
        # without the last action's message.
        self.calibration_result.hide()
        self.show_page(0)
        self._scroll_to_top()
        if (focused := self.focusWidget()) is not None:
            focused.clearFocus()  # no outline left on the entry or field used last
        super().closeEvent(event)

    def _ask_before_closing(self) -> None:
        """Apply, Discard or Cancel (keep editing). Window-modal and opened,
        not exec()'d: no nested event loop."""
        if self._close_box is not None:
            return
        pages = [PAGES[i] for i in sorted(changed_pages(self.current_config(), self._saved))]
        named = pages[0] if len(pages) == 1 else ", ".join(pages[:-1]) + " and " + pages[-1]
        box = Prompt(self, f"{APP_NAME}: Unsaved changes", "Apply your changes before closing?",
                     f"There are unsaved changes on {named}.")
        self._close_apply = box.add_button("Apply", "accent", default=True)
        self._close_discard = box.add_button("Discard")
        box.cancel = box.add_button("Cancel")
        box.finished.connect(self._close_answered)
        self._close_box = box
        box.open()

    def _close_answered(self, _result: int) -> None:
        box, self._close_box = self._close_box, None
        if box is None:
            return
        clicked = box.clicked
        box.deleteLater()
        if clicked is self._close_apply:
            self._apply()
        elif clicked is self._close_discard:
            self._load(self._saved)
        else:
            return  # Cancel: keep editing
        self.close()  # nothing unsaved now: closes

    def _scroll_to_top(self, *_args) -> None:
        if isinstance(area := self._stack.currentWidget(), QScrollArea):
            area.verticalScrollBar().setValue(0)

    def _load(self, config: AppConfig) -> None:
        night_light, general = config.night_light, config.general
        self._mode_while_off = night_light.mode
        self.mode.setCurrentIndex(self.mode.findData(night_light.mode if night_light.enabled else ALWAYS_OFF))
        # A zone this version doesn't know (a hand-edited file) shows as a custom location.
        self.location.setCurrentIndex(max(0, self.location.findData(night_light.timezone)))
        self.latitude.setValue(night_light.latitude)
        self.longitude.setValue(night_light.longitude)
        self.day_temperature.setValue(night_light.day_temperature)
        self.night_temperature.setValue(night_light.night_temperature)
        self.night_start.setTime(QTime.fromString(night_light.night_start, "HH:mm"))
        self.day_start.setTime(QTime.fromString(night_light.day_start, "HH:mm"))
        self.transition.setValue(night_light.transition_minutes)
        if self.solar_transition.findData(night_light.solar_transition_minutes) < 0:  # a hand-edited length
            self.solar_transition.addItem(f"{night_light.solar_transition_minutes} min", night_light.solar_transition_minutes)
        self.solar_transition.setCurrentIndex(self.solar_transition.findData(night_light.solar_transition_minutes))
        self.theme.setCurrentIndex(max(0, self.theme.findData(general.theme)))
        self.accent.setCurrentIndex(max(0, self.accent.findData(general.accent)))
        self.shortcut_overlay.setChecked(general.shortcut_overlay)
        self.shortcut_editor.set_shortcuts(config.shortcuts)
        self.start_with_windows.setChecked(general.start_with_windows and self.start_with_windows.isEnabled())
        self.start_minimized.setChecked(general.start_minimized)
        self.remember_brightness.setChecked(general.remember_brightness)
        self.link_brightness.setChecked(general.link_brightness)
        self.software_dimming.setChecked(general.software_dimming)
        self.respect_fullscreen.setChecked(general.respect_fullscreen)
        self.check_for_updates.setChecked(general.check_for_updates)
        self.follow_laptop.setChecked(general.follow_laptop_brightness)
        self.keep_on_power_change.setChecked(general.keep_brightness_on_power_change)
        self.idle_dim.setChecked(general.idle_dim)
        self.idle_minutes.setValue(general.idle_minutes)
        self.idle_level.setValue(general.idle_level)
        self.keep_calibration.setChecked(general.keep_calibration)
        self.exempt_fullscreen.setChecked(night_light.exempt_fullscreen)
        self.pause_for_apps.setChecked(night_light.pause_for_apps)
        self.pause_automatically.setChecked(night_light.pause_automatically)
        self.exempt_apps.set_apps(night_light.exempt_apps)
        self.never_pause.setChecked(night_light.never_pause_at_night)
        self.never_pause_from.setCurrentIndex(max(0, self.never_pause_from.findData(night_light.never_pause_from)))
        self.never_pause_time.setTime(QTime.fromString(night_light.never_pause_time, "HH:mm"))
        self.idle_exempt_apps.set_apps(general.idle_exempt_apps)
        self.schedule.set_config(config.brightness_schedule)
        self._display_prefs = config.displays
        self._refresh_display_names(keep_edits=False)
        self._on_changed()

    def _refresh_display_names(self, *_args, keep_edits: bool = True) -> None:
        """Names and visibility list what is connected now, keeping unsaved edits."""
        prefs = self.displays.prefs() if keep_edits else self._display_prefs
        monitors = self._monitors.monitors if self._monitors is not None else []
        self.displays.set_displays(monitors, prefs)
        names = AppConfig(displays=prefs)
        self.shortcut_editor.set_displays([(m.key, names.display(m.key).name or m.name) for m in monitors if m.supported])

    def _apply(self) -> None:
        self._saved = self.current_config()
        self.applied.emit(self._saved)
        self._on_changed()

    def _on_changed(self) -> None:
        config = self.current_config()
        if config.night_light != self._ribbon_config:
            self._ribbon_config = config.night_light
            self.day_ribbon.refresh()
        Button = QDialogButtonBox.StandardButton
        self.buttons.button(Button.Apply).setEnabled(config != self._saved)
        self.buttons.button(Button.Reset).setEnabled(config != self._saved)
        self.buttons.button(Button.RestoreDefaults).setEnabled(config != self._defaults())
        unsaved = changed_pages(config, self._saved)
        for index, button in enumerate(self._nav):
            button.set_marked(index in unsaved)
        self.buttons.set_unsaved(bool(unsaved))

        # Like KDE: only show what matters for the chosen switching times.
        night_light = config.night_light
        mode = night_light.mode if night_light.enabled else None
        custom = night_light.timezone == CUSTOM_LOCATION
        visible = {
            self._location_row: mode is Mode.LOCATION,
            self.latitude: mode is Mode.LOCATION and custom,
            self.longitude: mode is Mode.LOCATION and custom,
            self.night_start: mode is Mode.TIMES,
            self.day_start: mode is Mode.TIMES,
            self.transition: mode is Mode.TIMES,
            self.solar_transition: mode is Mode.LOCATION,
        }
        for widget, show in visible.items():
            self._night_card.set_row_visible(self._field_rows[widget], show)
        # A switch's details show while it is on, as the brightness schedule's
        # do: greyed out, they took room (an empty app list most of all) and
        # said nothing.
        self.exempt_apps.setEnabled(self.pause_for_apps.isChecked())
        self.exempt_apps.setVisible(self.pause_for_apps.isChecked())
        self._never_pause_when.setEnabled(self.never_pause.isChecked())
        self._never_pause_when.setVisible(self.never_pause.isChecked())
        self.never_pause_time.setVisible(night_light.never_pause_from == "time")
        self._temperature_card.set_row_visible(self._field_rows[self.day_temperature], mode in (Mode.LOCATION, Mode.TIMES))
        self.night_temperature.setEnabled(night_light.enabled)
        self._night_card.set_row_visible(self._day_row, mode in (Mode.LOCATION, Mode.TIMES))  # a day that changes
        for field in (self.idle_minutes, self.idle_level, self.idle_exempt_apps):
            field.setEnabled(self.idle_dim.isChecked())
        for row in self._idle_rows:
            self._away_card.set_row_visible(row, self.idle_dim.isChecked())
        self._update_windows_timeout()
        self._update_status()
        self._update_schedule_status()
        self.refresh_shortcut_status()

    def _update_windows_limit(self, *_args) -> None:
        """Under Night: the displays where Windows holds night light warmer
        than asked, e.g. "Built-in display: 3300 K (Windows limit)". Only
        while a limit is in the way and known; it changes when Windows
        refuses a ramp again (after dimming changes, say)."""
        limited = limited_displays(self.night_temperature.value(), self._warmest())
        notes = [f"{self._display_name(name)}: {kelvin} K (Windows limit)" for name, kelvin in sorted(limited.items())]
        self._night_row.set_description(NIGHT_DESCRIPTION + (". " + "; ".join(notes) if notes else ""))
        # Windows' color limit: always shown (on Windows), with its state.
        self._temperature_card.set_row_visible(self._unlock_row, self._unlock_warmer is not None)
        unlocked = self._warmer_unlocked()
        if unlocked:
            self._locked_again = False
        state = "unlocked" if unlocked else "locked again" if self._locked_again else "locked"
        held_back = bool(limited) and state != "locked again"
        displays = ", ".join(self._display_name(name) for name in sorted(limited))
        text = LIMIT_STATES[(state, held_back)].format(displays=displays)
        self._unlock_row.set_description(" ".join(part for part in (LIMIT_OUTCOMES.get(self._unlock_outcome, ""), text) if part))
        self.unlock_warmer.setText("Lock again…" if unlocked else "Unlock…")
        self.unlock_warmer.setVisible(unlocked or not self._locked_again)
        self.unlock_warmer.setToolTip("Puts Windows' limit back (asks for administrator approval)" if unlocked
                                      else "Lets night light go warmer (asks for administrator approval)")

    def _unlock_or_lock(self) -> None:
        if self._warmer_unlocked():
            outcome = self._lock_warmer() if self._lock_warmer is not None else ""
            self._locked_again = outcome == "done"
        else:
            outcome = self._unlock_warmer() if self._unlock_warmer is not None else ""
        self._unlock_outcome = "" if outcome == "done" else outcome
        self._update_windows_limit()

    def _use_sleep_warmth(self) -> None:
        """Night light at SLEEP_KELVIN or warmer (a warmer choice stays), on if
        it was off; the schedule stays. Filled in, not applied until Apply."""
        if self.mode.currentData() == ALWAYS_OFF:
            self.mode.setCurrentIndex(self.mode.findData(self._mode_while_off))
        self.night_temperature.setValue(min(self.night_temperature.value(), SLEEP_KELVIN))

    def _use_sleep_schedule(self) -> None:
        """The whole recommendation as custom times: warming from
        SLEEP_LEAD_HOURS before bedtime, fully warm two hours before, and day
        light back by the wake-up time. Filled in, not applied until Apply."""
        self._use_sleep_warmth()
        self.mode.setCurrentIndex(self.mode.findData(Mode.TIMES))
        self.transition.setValue(SLEEP_TRANSITION_MINUTES)
        self.night_start.setTime(self.bedtime.time().addSecs(-SLEEP_LEAD_HOURS * 3600))
        self.day_start.setTime(self.wake_time.time().addSecs(-SLEEP_TRANSITION_MINUTES * 60))

    def _scheduled_level_at(self, moment: datetime) -> int:
        schedule, location = self._brightness_ribbon_config
        state = scheduled_level(schedule, moment, self._controller.zone, location)
        return 100 if state is None else state.level

    def _update_schedule_status(self) -> None:
        current = self.current_config()
        ribbon = (current.brightness_schedule, location_of(current.night_light))
        if ribbon != self._brightness_ribbon_config:
            self._brightness_ribbon_config = ribbon
            self.brightness_ribbon.refresh()
        self._brightness_day.setVisible(current.brightness_schedule.enabled)
        config = current.brightness_schedule
        if not config.enabled:
            self.schedule.set_status("")
            return
        if config != self._saved.brightness_schedule:
            self.schedule.set_status(f"{describe_schedule(config)}. Click Apply to use this schedule.")
            return
        state = self._scheduler.state if self._scheduler is not None else None
        if state is None:
            self.schedule.set_status(describe_schedule(config))
            return
        text = f"Now {state.level}%" + (f", changing to {state.since.level}%" if state.transitioning
                                        else f", since {state.since.at:%H:%M}")
        if state.next is not None:
            text += f". Next: {state.next.level}% at {state.next.at:%H:%M}"
        if state.approximate_sun:
            text += ". Sunrise and sunset are assumed to be 06:00 and 18:00 until you set a location on the Night Light page"
        self.schedule.set_status(text + ".")

    @property
    def schedule_status(self) -> QLabel:
        return self.schedule.status

    # Displays --------------------------------------------------------------

    def _update_displays(self) -> None:
        entries = self._compatibility() if self._compatibility is not None else []
        if entries == self._shown_entries:
            return  # every brightness reading lands here; rebuild only when something shown changed
        self._shown_entries = entries
        card = Card()
        self.display_rows = []
        for entry in entries:
            if entry.works:
                description = " · ".join(part for part in (entry.connector, entry.brightness) if part)
            else:
                description = " · ".join(part for part in (entry.connector, entry.status) if part)
            if entry.night_light != "Yes":
                description += f"\nNight light: {entry.night_light.split(':')[0].split(',')[0]}"
            if entry.calibration:
                description += f"\nCalibration: {entry.calibration}"
            for note in entry.notes:
                description += f"\n{note}"
            row = SettingRow(entry.name + (" (built-in)" if entry.built_in else ""), description,
                             StatusBadge("Works" if entry.works else "Not controllable", entry.works), icon=icons.display_glyph(
                                 self.palette().color(QPalette.ColorRole.WindowText)))
            row.setToolTip("\n".join(line for line in (
                f"{entry.manufacturer} {entry.model}".strip(),
                f"Serial {entry.serial}" if entry.serial else "",
                f"Brightness: {entry.brightness if entry.works else entry.status}",
                entry.why,
                entry.detail,
                f"Night light: {entry.night_light}",
                *entry.notes,
            ) if line))
            card.add(row)
            self.display_rows.append(row)
        if not entries:
            card.add(SettingRow("No displays found yet", "Detect again once Winlight has started up"))
        layout = self._displays_layout
        layout.replaceWidget(self._displays_card, card)
        self._displays_card.deleteLater()
        self._displays_card = card

    def _reload(self) -> None:
        try:
            results = self._reload_calibrations() if self._reload_calibrations is not None else {}
        except GammaBusy:
            self._show_calibration_result(GAMMA_BUSY)
            return
        lines = [f"{self._display_name(name)}: {outcome}." for name, outcome in sorted(results.items())]
        self._show_calibration_result("\n".join(lines) or "No display to reload.")

    def _forget(self) -> None:
        try:
            count = self._forget_calibrations() if self._forget_calibrations is not None else 0
        except GammaBusy:
            self._show_calibration_result(GAMMA_BUSY)
            return
        self._show_calibration_result(
            f"Forgot {count} remembered calibration{'s' if count != 1 else ''}. Reload brings back the ones Windows still has."
            if count else "No calibrations were remembered.")

    def _show_calibration_result(self, text: str) -> None:
        self.calibration_result.setText(text)
        self.calibration_result.show()
        self._shown_entries = None  # the calibration lines changed
        self._update_displays()

    def _detect_displays(self) -> None:
        if self._monitors is not None:
            self._monitors.refresh(force=True)

    def _copy_report(self) -> None:
        if self._report is not None:
            QGuiApplication.clipboard().setText(self._report())
            self.displays_hint.setText("The report was copied to the clipboard.")

    def _save_report(self) -> None:
        if self._report is None:
            return
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        path, _filter = QFileDialog.getSaveFileName(self, "Save compatibility report", str(Path(folder) / "winlight-compatibility.txt"),
                                                   "Text files (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(self._report(), encoding="utf-8")
            self.displays_hint.setText(f"Saved to {path}")
        except OSError as exc:
            self.displays_hint.setText(f"Could not save the report: {exc}")

    # Night light ------------------------------------------------------------

    def _on_location_picked(self) -> None:
        """Picking a place fills in its coordinates, which then stay as a
        starting point if "Custom location" is chosen afterwards."""
        if place := locations.find(self.location.currentData() or ""):
            for spin, value in ((self.latitude, place.latitude), (self.longitude, place.longitude)):
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
        self._on_changed()

    def _pick_system_zone(self) -> None:
        try:
            zone = QTimeZone.systemTimeZoneId().data().decode("ascii", "replace")
        except Exception:
            log.warning("Could not read the system time zone", exc_info=True)
            zone = ""
        place = locations.find(zone)
        if place is None:
            log.info("System time zone %r is not in the list of places", zone)
            self.schedule_info.setText(f"Your PC's time zone ({zone or 'unknown'}) isn't in the list. Choose the nearest city instead.")
            return
        self.location.setCurrentIndex(self.location.findData(place.zone))

    def _draw_header_icon(self) -> None:
        """At the scaling of the screen it opens on, so it stays sharp at 150% too."""
        self._header_icon.setPixmap(self._logo.pixmap(QSize(HEADER_ICON, HEADER_ICON), self.devicePixelRatioF()))

    def _update_status(self) -> None:
        self.now_status.setText(f"Now: {night_light_status(self._controller)}")
        override = self._controller.override
        self._banner_holder.setVisible(override is not None)
        if override is not None:
            self.banner_text.setText(f"Night Light: {night_light_status(self._controller)}")
            self.banner_button.setText("Resume" if override.kind is OverrideKind.SUSPEND else "Turn Off")

        if self.current_config().night_light != self._saved.night_light:
            self.schedule_info.setText("Click Apply to see the new times.")
        else:
            self.schedule_info.setText(schedule_description(self._controller))

    def _connect_preview(self, slider: TemperatureSlider) -> None:
        """While a temperature slider is held, show that temperature on screen,
        with a note in the middle of the screen saying so, as KDE does."""
        slider.held.connect(self._hold_preview)
        slider.released.connect(self._end_preview)

    def _check_updates_now(self) -> None:
        if self._check_updates is not None:
            self._check_updates()

    def show_update_status(self, text: str, url: str = "") -> None:
        """How the last check went; a newer version links to its release page."""
        if url:
            self.update_status.setText(f'<a href="{url}">{text}</a>: opens its page on GitHub, to download it from there')
        else:
            self.update_status.setText(text)

    def _hold_preview(self, kelvin: int) -> None:
        self._stop_day_preview()  # the 24-hour preview gives way to the slider held
        self._preview(kelvin)

    def _end_preview(self) -> None:
        self._preview(None)

    def _defaults(self) -> AppConfig:
        # Display names are the user's own, not settings with defaults: kept.
        return replace(AppConfig(), displays=self.displays.prefs())

    def _restore_defaults(self) -> None:
        """Asks first, saying which pages change. Nothing is saved until Apply
        (Reset undoes it). The box is window-modal and opened, not exec()'d:
        no nested event loop."""
        pages = [PAGES[i] for i in sorted(changed_pages(self._defaults(), self.current_config()))]
        if not pages:
            return
        named = pages[0] if len(pages) == 1 else ", ".join(pages[:-1]) + " and " + pages[-1]
        box = Prompt(self, f"{APP_NAME}: Restore defaults", f"Put the default settings back on {named}?",
                     "Nothing is saved until you click Apply, and Reset undoes it. Display names are kept.")
        self._restore_confirm = box.add_button("Restore defaults", "accent", default=True)
        box.cancel = box.add_button("Cancel")
        box.finished.connect(self._restore_answered)
        self._restore_box = box
        box.open()

    def _restore_answered(self, _result: int) -> None:
        box, self._restore_box = self._restore_box, None
        if box is not None and box.clicked is self._restore_confirm:
            self._load(self._defaults())
        if box is not None:
            box.deleteLater()

    def _reset_to_saved(self) -> None:
        self._load(self._saved)

    def _update_follow_laptop(self, *_args) -> None:
        """Following the laptop's keys needs its built-in display: greyed out,
        saying so, where displays were found and none is one (a desktop, or a
        laptop with its lid closed). The setting itself is kept."""
        monitors = self._monitors.monitors if self._monitors is not None else []
        possible = not monitors or any(m.internal for m in monitors)
        text = FOLLOW_LAPTOP_TEXT if possible else FOLLOW_LAPTOP_NO_PANEL
        self.follow_laptop.setEnabled(possible)
        self.follow_laptop_row.set_description(text)
        (self.follow_laptop.focusProxy() or self.follow_laptop).setAccessibleDescription(text)  # what a screen reader says

    def _displays_changed(self, *_args) -> None:
        self._update_displays()

    def _preview(self, kelvin: int | None, hint: str = "") -> None:
        self._controller.preview(kelvin)
        if kelvin is None:
            if self._preview_notice is not None:
                self._preview_notice.hide()
            return
        if self._preview_notice is None:
            self._preview_notice = PreviewNotice()
        self._preview_notice.show_kelvin(kelvin, near=self, hint=hint)

    def _toggle_day_preview(self) -> None:
        """LightBulb's 24-hour cycle preview: a day of the settings shown here,
        5 minutes of it every 50 ms, then back to now."""
        if self._day_at is not None:
            self._stop_day_preview()
            return
        self._day_at = self._controller.now()
        self._day_end = self._day_at + timedelta(days=1)
        self.preview_day.setText("Stop")
        self._day_timer.start()
        self._day_preview_step()

    def _day_preview_step(self) -> None:
        self._day_at += DAY_PREVIEW_STEP
        night_light = self.current_config().night_light
        if self._day_at >= self._day_end or not night_light.enabled:
            self._stop_day_preview()
            return
        # The schedule itself: a Suspend or Activate now isn't part of it.
        kelvin = compute_state(night_light, self._day_at, zone=self._controller.zone).temperature
        today = self._controller.now().date()
        day = "Today" if self._day_at.date() == today else "Tomorrow"
        self._preview(kelvin, hint=f"{day} {self._day_at:%H:%M} · Stop it in Settings")
        self.day_ribbon.set_marker(self._day_at)

    def _stop_day_preview(self) -> None:
        if self._day_at is None:  # the preview's own state, not its timer's: the note and needle must go too
            return
        self._day_timer.stop()
        self._day_at = self._day_end = None
        self.day_ribbon.set_marker(None)
        self.preview_day.setText("Preview")
        self._preview(None)


def cli_location() -> tuple[bool, Path | None]:
    """(whether `winlight-cli` is found on PATH, the installed winlight-cli.exe
    or None when running from source)."""
    import shutil
    import sys

    path = Path(sys.executable).with_name("winlight-cli.exe") if getattr(sys, "frozen", False) else None
    return shutil.which("winlight-cli") is not None, path if path is not None and path.exists() else None


def _page(title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(28, 0, PAGE_RIGHT, 28)
    layout.setSpacing(6)
    layout.addWidget(PageTitle(title, subtitle))
    return page, layout


def _scrolling(page: QWidget) -> QScrollArea:
    """A page that scrolls when the window is smaller than it, on the window's own background."""
    page.layout().addStretch(1)
    area = QScrollArea()
    area.setWidget(page)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    for widget in (area, area.viewport(), page):
        widget.setBackgroundRole(QPalette.ColorRole.Window)
        widget.setAutoFillBackground(False)
    area.viewport().setAutoFillBackground(False)

    def make_room(_low: int, high: int) -> None:
        # Without a scrollbar, the page takes its width as extra margin.
        margins = page.layout().contentsMargins()
        right = PAGE_RIGHT + (0 if high > 0 else _scrollbar_width())
        if margins.right() != right:
            page.layout().setContentsMargins(margins.left(), margins.top(), right, margins.bottom())

    area.verticalScrollBar().rangeChanged.connect(make_room)
    make_room(0, 0)
    return area


def _scrollbar_width() -> int:
    return QApplication.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)


def third_party_notices() -> Path | None:
    """THIRD_PARTY_NOTICES.txt next to the installed app; None when running from source."""
    import sys

    if not getattr(sys, "frozen", False):
        return None
    path = Path(sys.executable).with_name("THIRD_PARTY_NOTICES.txt")
    return path if path.is_file() else None


def _open_log_folder() -> None:
    from nightlight import config
    from nightlight.system.packaging_info import visible_path

    folder = config.log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(visible_path(folder))))  # in the Store package, where Windows put it


def _location_combo() -> QComboBox:
    """Every place in the time zone list, searchable by typing any part of
    its name, with "Custom location" first for typing in coordinates."""
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    # Otherwise the longest of 400+ names sets the window's width.
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(14)
    combo.setMaxVisibleItems(14)
    combo.addItem(CUSTOM_LOCATION_LABEL, CUSTOM_LOCATION)
    for place in locations.all_locations():
        combo.addItem(place.label, place.zone)
    combo.lineEdit().setPlaceholderText("Search for a city")

    completer = combo.completer()
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setCompletionMode(completer.CompletionMode.PopupCompletion)

    def settle() -> None:
        # Typed text that names a place selects it; anything else goes back
        # to the current choice rather than lingering in the box.
        index = combo.findText(combo.currentText().strip(), Qt.MatchFlag.MatchFixedString)
        if index >= 0:
            combo.setCurrentIndex(index)
        combo.setEditText(combo.itemText(combo.currentIndex()))

    combo.lineEdit().editingFinished.connect(settle)
    return combo
