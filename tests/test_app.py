# SPDX-License-Identifier: GPL-3.0-only
import dataclasses
import json
import time
from datetime import UTC

import pytest
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from nightlight import app as app_module
from nightlight.brightness.wake_report import RESCAN_AFTER_WAKE_S
from nightlight.config import AppConfig, GeneralConfig
from nightlight.hardware import create_backends


class RecordingAutostart:
    def __init__(self):
        self.enabled = False

    def is_enabled(self):
        return self.enabled

    def set_enabled(self, enabled):
        self.enabled = enabled


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Start the app with the fake backends, a tray, and the given general settings."""
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    # Not this machine's real state: a fullscreen window here would hold back the settings at start.
    monkeypatch.setattr(app_module.winsystem, "user_busy", lambda: False)
    entry = RecordingAutostart()
    monkeypatch.setattr(app_module.autostart, "create", lambda: entry)
    started = []

    def run(general: GeneralConfig, backends=None, night_light=None):
        path = tmp_path / "settings.json"
        settings = {"general": dataclasses.asdict(general)}
        if night_light is not None:
            settings["night_light"] = night_light
        path.write_text(json.dumps(settings))
        brightness, gamma = backends or create_backends("fake")
        night_light = app_module.NightLightApp(QApplication.instance(), brightness, gamma, path)
        started.append(night_light)
        return night_light, entry

    yield run
    for night_light in started:
        if night_light._settings:
            night_light._settings.close()
        night_light.tray.hide()
        night_light._shutdown()


def test_start_minimized_shows_only_the_tray(start):
    night_light, _ = start(GeneralConfig(start_minimized=True))
    assert night_light._settings is None
    assert not night_light.flyout.isVisible()


class WindowsShown(QObject):
    """Every widget shown as a window of its own while installed."""

    def __init__(self):
        super().__init__()
        self.shown = []
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Show and obj.isWidgetType() and obj.isWindow():
            self.shown.append(type(obj).__name__)
        return False

    def stop(self):
        QApplication.instance().removeEventFilter(self)


def test_opening_settings_and_the_panel_shows_no_other_window(start):
    """A widget shown before it has a parent opens as a window of its own:
    each row's description did, so the first opening of the settings flashed
    dozens of small windows over the screen."""
    windows = WindowsShown()
    try:
        night_light, _ = start(GeneralConfig(start_minimized=True))
        night_light.show_settings()
        QApplication.processEvents()
        night_light._settings.close()
        night_light.flyout.show_near()
        QApplication.processEvents()
        night_light.flyout.hide()
    finally:
        windows.stop()
    assert sorted(set(windows.shown)) == ["Flyout", "SettingsWindow"], windows.shown


def calibrated_backends(displays):
    brightness, gamma = create_backends("fake")
    gamma.calibrated = lambda: list(displays)
    return brightness, gamma


def test_a_calibrated_display_is_hinted_at_once_ever(start, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda self, title, text, *args: shown.append(text))
    night_light, _ = start(GeneralConfig(), backends=calibrated_backends([r"\\.\DISPLAY1"]))
    night_light.monitors.monitorsChanged.emit(night_light.monitors.monitors)
    night_light.monitors.monitorsChanged.emit(night_light.monitors.monitors)
    assert len(shown) == 1 and "Keep each display's color calibration" in shown[0]
    assert json.loads((tmp_path / "hints.json").read_text()) == ["calibration"]
    again, _ = start(GeneralConfig(), backends=calibrated_backends([r"\\.\DISPLAY1"]))  # the next start
    again.monitors.monitorsChanged.emit(again.monitors.monitors)
    assert len(shown) == 1


@pytest.mark.parametrize(("general", "displays"), [(GeneralConfig(keep_calibration=True), [r"\\.\DISPLAY1"]), (GeneralConfig(), [])])
def test_no_calibration_hint_when_kept_already_or_none_is_calibrated(start, tmp_path, monkeypatch, general, displays):
    shown = []
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda self, *args: shown.append(args))
    night_light, _ = start(general, backends=calibrated_backends(displays))
    night_light.monitors.monitorsChanged.emit(night_light.monitors.monitors)
    assert shown == [] and not (tmp_path / "hints.json").exists()


def test_start_not_minimized_opens_settings(start):
    night_light, _ = start(GeneralConfig(start_minimized=False))
    assert night_light._settings is not None and night_light._settings.isVisible()


class CountingAutostart(RecordingAutostart):
    def __init__(self, enabled):
        self.enabled = enabled
        self.writes = 0

    def set_enabled(self, enabled):
        self.writes += 1
        self.enabled = enabled


@pytest.mark.parametrize("in_windows", [True, False])
def test_start_only_reads_the_sign_in_entry(start, monkeypatch, in_windows):
    """Writing it at every start set off Defender: Windows' state is taken
    into the settings instead (the installer or Task Manager may change it)."""
    entry = CountingAutostart(in_windows)
    monkeypatch.setattr(app_module.autostart, "create", lambda: entry)
    night_light, _ = start(GeneralConfig(start_with_windows=not in_windows))
    assert entry.writes == 0
    assert night_light._config.general.start_with_windows is in_windows


def test_sign_in_entry_changes_only_with_the_setting(start, monkeypatch):
    entry = CountingAutostart(True)
    monkeypatch.setattr(app_module.autostart, "create", lambda: entry)
    night_light, _ = start(GeneralConfig(start_with_windows=True))
    night_light._apply_settings(AppConfig(general=GeneralConfig(start_with_windows=True, link_brightness=True)))
    assert entry.writes == 0  # an unrelated change touches nothing
    night_light._apply_settings(AppConfig(general=GeneralConfig(start_with_windows=False)))
    assert not entry.enabled and entry.writes == 1
    night_light._apply_settings(AppConfig(general=GeneralConfig(start_with_windows=True)))
    assert entry.enabled and entry.writes == 2


def test_settings_show_the_sign_in_state_windows_has_now(start, monkeypatch):
    entry = CountingAutostart(True)
    monkeypatch.setattr(app_module.autostart, "create", lambda: entry)
    night_light, _ = start(GeneralConfig(start_with_windows=True))
    entry.enabled = False  # turned off in Task Manager while running
    night_light.show_settings()
    assert not night_light._settings.start_with_windows.isChecked()
    assert entry.writes == 0


def test_brightness_settings_reach_the_memory_and_flyout(start):
    night_light, _ = start(GeneralConfig(remember_brightness=True, link_brightness=False))
    assert night_light.brightness_memory.enabled and not night_light.flyout._linked
    night_light._apply_settings(AppConfig(general=GeneralConfig(remember_brightness=False, link_brightness=True)))
    assert not night_light.brightness_memory.enabled and night_light.flyout._linked


def test_brightness_file_sits_next_to_the_settings(start, tmp_path):
    night_light, _ = start(GeneralConfig())
    assert night_light.brightness_memory._path == tmp_path / "brightness.json"


def test_sleep_and_waking_reach_every_part(start, monkeypatch):
    night_light, _ = start(GeneralConfig())
    calls = []
    monitors = night_light.monitors

    def recorded(obj, name, entry):
        original = getattr(obj, name)

        def wrapper(*args, **kwargs):
            calls.append(entry(*args, **kwargs))
            return original(*args, **kwargs)

        monkeypatch.setattr(obj, name, wrapper)

    recorded(monitors, "suspend", lambda: "suspend")
    recorded(monitors, "resume", lambda delays=(): ("resume", tuple(delays)))
    recorded(night_light.wake_report, "woke", lambda: "wake report")
    recorded(night_light.brightness_memory, "restore_all_soon", lambda: "restore all")
    recorded(night_light.scheduler, "evaluate", lambda reason="": ("schedule", reason))
    watcher = night_light._watcher
    watcher.suspending.emit()
    assert monitors.paused  # nothing goes to the displays while asleep
    watcher.resumed.emit()
    assert not monitors.paused
    assert [round(due - time.monotonic()) for due, _ in monitors._scheduled] == list(RESCAN_AFTER_WAKE_S)
    watcher.displaysOff.emit()
    watcher.displaysOn.emit()
    watcher.clockChanged.emit()
    assert calls == [
        "suspend",
        "wake report", ("resume", ()), "restore all", ("schedule", "wake"),  # detection on the wake report's schedule
        "suspend",
        ("resume", app_module.RESCAN_AFTER_DISPLAYS_ON_S), "restore all",
        ("schedule", "clock"),
    ]


def test_with_the_displays_off_checks_and_app_watching_slow_down_but_never_stop(start):
    from nightlight.color import controller as controller_module
    from nightlight.color import exemptions
    from nightlight.config import NightLightConfig

    night_light, _ = start(GeneralConfig())
    night_light._apply_settings(AppConfig(NightLightConfig(exempt_fullscreen=True)))
    verify, polling = night_light.controller._verify_timer, night_light._exemptions._timer
    watcher, events = night_light._watcher, night_light.system_events
    for off, back_on in ((watcher.displaysOff, watcher.displaysOn), (watcher.suspending, watcher.resumed),
                         (watcher.displaysOff, events.unlocked)):  # unlocking: someone is at the screen, whatever was missed
        off.emit()
        assert verify.interval() == controller_module.VERIFY_OFF_MS and polling.interval() == exemptions.POLL_OFF_MS
        assert polling.isActive()
        back_on.emit()
        assert verify.interval() == controller_module.VERIFY_MS and polling.interval() == exemptions.POLL_MS


def test_displays_turning_back_on_without_having_slept_detects_again(start, monkeypatch):
    # E.g. Windows reports "on" while the app never saw "off": not paused, so just look again.
    night_light, _ = start(GeneralConfig())
    later = []
    monkeypatch.setattr(night_light.monitors, "refresh_later", lambda delays: later.append(tuple(delays)))
    night_light._watcher.displaysOn.emit()
    assert later == [app_module.RESCAN_AFTER_DISPLAYS_ON_S] and not night_light.monitors.paused


def test_a_second_sleep_soon_after_a_wake_still_resumes(start):
    # The wake report counts a wake within a minute of the last as the same
    # one; the displays must still be resumed after the second sleep.
    night_light, _ = start(GeneralConfig())
    watcher = night_light._watcher
    watcher.suspending.emit()
    watcher.resumed.emit()
    watcher.suspending.emit()
    watcher.resumed.emit()
    assert not night_light.monitors.paused


def test_signing_out_shuts_down_once(start, monkeypatch):
    night_light, _ = start(GeneralConfig())
    shutdowns = []
    original = night_light.controller.shutdown
    monkeypatch.setattr(night_light.controller, "shutdown", lambda: (shutdowns.append(1), original()))
    night_light.system_events.endingSession.emit()  # Windows is signing out
    night_light._shutdown()  # and then the app quits as usual
    assert shutdowns == [1]


def test_the_compatibility_report_describes_the_displays(start):
    night_light, _ = start(GeneralConfig())
    from PySide6.QtTest import QTest

    for _ in range(300):
        if night_light.monitors.monitors:
            break
        QTest.qWait(10)
    report = night_light.compatibility_report()
    assert "DELL U2720Q" in report and "Software dimming" in report and "Old projector" in report


class StuckBackend:
    """One display whose writes never return."""

    def __init__(self):
        import threading

        self.release = threading.Event()

    def list_monitors(self):
        from nightlight.hardware.brightness import MonitorInfo

        return [MonitorInfo(0, "Stuck", True, key="STUCK", channel="ddc")]

    def get_brightness(self, index):
        return 50

    def set_brightness(self, index, value):
        self.release.wait(10)


def test_quitting_during_a_stuck_write_is_bounded_and_restores_colors(start, monkeypatch):
    import time

    from PySide6.QtTest import QTest

    from nightlight.brightness import monitors as monitors_module
    from nightlight.hardware.gamma import FakeGammaBackend

    monkeypatch.setattr(monitors_module, "SHUTDOWN_WAIT_S", 0.3)
    backend, gamma = StuckBackend(), FakeGammaBackend()
    night_light, _ = start(GeneralConfig(), backends=(backend, gamma))
    for _ in range(300):
        state = night_light.monitors.state("STUCK")
        if state is not None and state.controllable:
            break
        QTest.qWait(10)
    gamma.apply(4000)
    gamma.set_dimming("x", 50)
    night_light.monitors.set_brightness("STUCK", 30)
    QTest.qWait(50)  # the write is now stuck in the display
    started = time.monotonic()
    night_light._shutdown()
    assert time.monotonic() - started < 2  # quitting doesn't wait for the stuck call
    assert gamma.kelvin == 6500 and not gamma.dimmed  # colors and dimming undone first
    assert night_light.monitors.hung  # main.py then exits without waiting for it
    backend.release.set()


def test_night_light_and_brightness_schedule_firing_together(monkeypatch):
    # Both schedules change at 20:00: each does its part, neither blocks the other.
    from datetime import datetime

    from PySide6.QtTest import QTest

    from nightlight.brightness.monitors import MonitorManager
    from nightlight.brightness.scheduler import BrightnessScheduler
    from nightlight.color import controller as controller_module
    from nightlight.color.controller import NightLightController
    from nightlight.config import BrightnessScheduleConfig, Mode, NightLightConfig, SchedulePoint
    from nightlight.hardware.brightness import FakeBrightnessBackend
    from nightlight.hardware.gamma import FakeGammaBackend

    monkeypatch.setattr(controller_module, "QUICK_ADJUST_MS", 100)
    now = datetime(2026, 6, 15, 20, 0, 1, tzinfo=UTC)
    gamma, backend = FakeGammaBackend(), FakeBrightnessBackend(latency=0)
    monitors = MonitorManager(backend)
    scheduler = BrightnessScheduler(monitors, BrightnessScheduleConfig(enabled=True, points=(SchedulePoint(100, "07:00"), SchedulePoint(50, "20:00")),
                                                                     transition_minutes=0),
                                    None, clock=lambda: now)
    night = NightLightController(gamma, NightLightConfig(enabled=True, mode=Mode.TIMES, night_start="20:00", day_start="07:00",
                                                         transition_minutes=0, night_temperature=4500), clock=lambda: now)
    try:
        monitors.refresh()
        for _ in range(300):
            if all(backend._brightness.get(i) == 50 for i in (0, 1, 2)) and gamma.kelvin == 4500:
                break
            QTest.qWait(10)
        assert gamma.kelvin == 4500
        assert {backend._brightness[i] for i in (0, 1, 2)} == {50}
    finally:
        scheduler.shutdown()
        night.shutdown()
        monitors.shutdown()


def test_turning_software_dimming_off_reaches_the_monitors(start, monkeypatch):
    night_light, _ = start(GeneralConfig(software_dimming=True))
    calls = []
    monkeypatch.setattr(night_light.monitors, "set_software_dimming", calls.append)
    night_light._apply_settings(AppConfig(general=GeneralConfig(software_dimming=False)))
    night_light._apply_settings(AppConfig(general=GeneralConfig(software_dimming=False)))  # unchanged: nothing
    assert calls == [False]


def test_windows_night_light_notice_follows_its_state(start, monkeypatch):
    from nightlight.hardware import winsystem

    state = {"on": False}
    monkeypatch.setattr(winsystem, "windows_night_light_on", lambda: state["on"])
    night_light, _ = start(GeneralConfig())
    night_light._check_windows_night_light()
    assert night_light.flyout.windows_night_light.isHidden()
    state["on"] = True
    night_light._check_windows_night_light()
    assert not night_light.flyout.windows_night_light.isHidden()


def test_display_preferences_reach_the_panel_and_brightness(start):
    from nightlight.config import DisplayPrefs

    night_light, _ = start(GeneralConfig())
    night_light._apply_settings(AppConfig(displays=(DisplayPrefs("SAM7136", "", True),)))
    assert night_light.flyout._display_prefs("SAM7136").hidden
    assert night_light.brightness_memory._hidden("SAM7136") and not night_light.brightness_memory._hidden("DEL41A2")
    assert night_light.scheduler._hidden("SAM7136")
    # Saved by beta 4 under the hardware id alone: still hidden under a key with a serial.
    assert night_light.brightness_memory._hidden("SAM7136:0x01ABCDEF")


def test_an_exempt_app_pauses_night_light_on_its_display(start, monkeypatch):
    from nightlight.config import NightLightConfig
    from nightlight.hardware.winsystem import ForegroundApp

    night_light, _ = start(GeneralConfig())
    night_light._exemptions._probe = lambda: ForegroundApp("game.exe", r"\\.\DISPLAY2", True)
    night_light._apply_settings(AppConfig(NightLightConfig(exempt_apps=("game.exe",))))
    assert night_light.controller.paused == {r"\\.\DISPLAY2": "game.exe"}
    night_light._apply_settings(AppConfig())
    assert night_light.controller.paused == {}


@pytest.mark.parametrize(("enabled", "paused"), [(True, {}), (False, {r"\\.\DISPLAY2": "game.exe"})])
def test_late_at_night_listed_apps_dont_pause_night_light(start, enabled, paused):
    """Only while night light is on: off, the pause is kept (it changes
    nothing), so turning night light on later still pauses for the app."""
    from datetime import datetime, timedelta

    from nightlight.config import Mode, NightLightConfig
    from nightlight.hardware.winsystem import ForegroundApp

    now = datetime.now()
    night_light, _ = start(GeneralConfig())
    night_light._exemptions._probe = lambda: ForegroundApp("game.exe", r"\\.\DISPLAY2", True)
    config = NightLightConfig(enabled=enabled, mode=Mode.ALWAYS, exempt_apps=("game.exe",), never_pause_at_night=True,
                              never_pause_from="time", never_pause_time=f"{now - timedelta(minutes=1):%H:%M}",
                              day_start=f"{now + timedelta(hours=2):%H:%M}")
    night_light._apply_settings(AppConfig(config))
    assert night_light.controller.paused == paused


def test_an_app_already_in_front_at_start_pauses_night_light(start, monkeypatch):
    # Found running the app: the first check happened before the controller
    # was listening, and later checks only report changes, so a fullscreen
    # game already in front at start stayed tinted.
    from nightlight.hardware.winsystem import ForegroundApp

    monkeypatch.setattr(app_module.winsystem, "foreground_app", lambda: ForegroundApp("game.exe", r"\\.\DISPLAY2", True))
    night_light, _ = start(GeneralConfig(), night_light={"enabled": True, "exempt_fullscreen": True})
    assert night_light.controller.paused == {r"\\.\DISPLAY2": "game.exe, fullscreen"}


def test_diagnostics_from_the_command_line(start, monkeypatch, tmp_path):
    from nightlight.support import diagnostics

    monkeypatch.setattr(diagnostics, "default_folder", lambda: tmp_path / "desk")
    night_light, _ = start(GeneralConfig())
    replies = []
    night_light.handle_request({"command": "diagnostics"}, replies.append)
    assert replies[0]["ok"] and len(list((tmp_path / "desk").glob("Winlight-diagnostics-*.zip"))) == 1
    night_light.handle_request({"command": "list"}, replies.append)
    assert replies[1]["ok"]


def test_tray_menu_has_report_a_problem(start):
    night_light, _ = start(GeneralConfig())
    assert "Report a Problem…" in [a.text() for a in night_light.tray._menu.actions()]


def test_no_windows_open_on_their_own_over_a_fullscreen_game(start, monkeypatch):
    from nightlight.hardware import winsystem

    busy = {"now": True}
    monkeypatch.setattr(winsystem, "user_busy", lambda: busy["now"])
    night_light, _ = start(GeneralConfig(start_minimized=False))
    assert night_light._settings is None  # not opened at start over the game
    night_light.show_panel()  # a second launch asking for the panel
    assert not night_light.flyout.isVisible()
    busy["now"] = False
    night_light.show_panel()
    assert night_light.flyout.isVisible()
    night_light.flyout.hide()


def test_another_launch_always_opens_the_panel(start):
    """A tester opened Winlight from Start five times: each launch toggled
    the panel, so one made while it was open closed it."""
    night_light, _ = start(GeneralConfig())
    night_light.show_panel()
    assert night_light.flyout.isVisible()
    night_light.show_panel()  # launched again: stays open
    assert night_light.flyout.isVisible()
    night_light.flyout.hide()
    night_light.show_panel()  # just after it closed (the click on Start closes it): opens again
    assert night_light.flyout.isVisible()
    night_light.flyout.hide()


def test_the_focus_guard_can_be_turned_off(start, monkeypatch):
    from nightlight.hardware import winsystem

    monkeypatch.setattr(winsystem, "user_busy", lambda: True)
    night_light, _ = start(GeneralConfig(start_minimized=False, respect_fullscreen=False))
    assert night_light._settings is not None and night_light._settings.isVisible()


def test_laptop_keys_option_reaches_the_follower(start):
    night_light, _ = start(GeneralConfig())
    assert not night_light.brightness_keys._enabled
    night_light._apply_settings(AppConfig(general=GeneralConfig(follow_laptop_brightness=True)))
    assert night_light.brightness_keys._enabled


def test_a_wake_is_handled_once(start, monkeypatch):
    night_light, _ = start(GeneralConfig())
    restores = []
    monkeypatch.setattr(night_light.brightness_memory, "restore_all_soon", lambda: restores.append(1))
    night_light._on_resumed()  # Windows' event
    night_light._on_resumed()  # the clock check, a moment later
    assert restores == [1]


def test_idle_dimming_settings_reach_the_dimmer(start):
    night_light, _ = start(GeneralConfig())
    assert not night_light.idle_dimmer._enabled
    night_light._apply_settings(AppConfig(general=GeneralConfig(idle_dim=True, idle_minutes=3, idle_level=10)))
    dimmer = night_light.idle_dimmer
    assert dimmer._enabled and (dimmer._after_s, dimmer._level) == (180, 10)


def test_a_time_zone_change_moves_both_schedules(start, monkeypatch):
    from zoneinfo import ZoneInfo

    night_light, _ = start(GeneralConfig())
    evaluated = []
    monkeypatch.setattr(night_light.scheduler, "evaluate", lambda reason="": evaluated.append(reason))
    tokyo = ZoneInfo("Asia/Tokyo")
    monkeypatch.setattr(app_module, "system_zone", lambda: tokyo)
    night_light._watcher.clockChanged.emit()  # Windows: WM_TIMECHANGE
    assert night_light.controller.zone is tokyo and night_light.scheduler.zone is tokyo
    assert evaluated == ["time zone"]
    night_light._check_zone()  # the periodic check: nothing new
    night_light._watcher.clockChanged.emit()  # a plain clock change
    assert evaluated == ["time zone", "clock"]


def test_a_failing_command_line_request_is_still_answered(start, monkeypatch):
    night_light, _ = start(GeneralConfig())

    def broken(request):
        raise RuntimeError("a bug")

    monkeypatch.setattr(night_light.commands, "handle", broken)
    replies = []
    night_light.handle_request({"command": "list"}, replies.append)
    assert replies == [{"ok": False, "output": "Winlight couldn't do that; see its log for why."}]


def test_keeping_calibrations_reaches_the_gamma_backend(start):
    from nightlight.hardware.brightness import FakeBrightnessBackend
    from nightlight.hardware.gamma import FakeGammaBackend

    class Gamma(FakeGammaBackend):
        def __init__(self):
            super().__init__()
            self.kept = []

        def set_keep_calibration(self, enabled):
            self.kept.append(enabled)

    gamma = Gamma()
    night_light, _ = start(GeneralConfig(keep_calibration=True), backends=(FakeBrightnessBackend(latency=0), gamma))
    assert gamma.kept == [True]  # at start, before night light sets any ramp
    night_light._apply_settings(AppConfig(general=GeneralConfig(keep_calibration=False)))
    assert gamma.kept == [True, False]


def test_the_command_line_can_show_the_panel_after_a_change(start, monkeypatch):
    night_light, _ = start(GeneralConfig())
    shown, replies = [], []
    monkeypatch.setattr(night_light, "show_panel", lambda: shown.append(True))
    night_light.handle_request({"command": "panel", "panel": True}, replies.append)
    assert replies[-1]["ok"] and shown == [True]
    night_light.handle_request({"command": "set", "value": "50", "display": "nope", "panel": True}, replies.append)
    assert not replies[-1]["ok"] and shown == [True]  # a failed command doesn't pop the panel up


@pytest.mark.parametrize(
    ("display_required", "exclusive", "front", "listed", "held"),
    [
        (False, False, ("msedge.exe", True), (), ""),  # a browser merely fullscreen: beta 5 never dimmed here
        (True, False, ("msedge.exe", True), (), "an app keeps the screen on (a video, a call or a presentation)"),
        (False, True, ("game.exe", True), (), "a game is in exclusive fullscreen"),
        (False, False, ("teams.exe", False), ("teams.exe",), "a listed app is in front"),  # never its name (privacy.py)
        (False, False, ("notepad.exe", False), ("teams.exe",), ""),
        (False, False, None, ("teams.exe",), ""),
    ],
)
def test_what_holds_idle_dimming(start, monkeypatch, display_required, exclusive, front, listed, held):
    from nightlight.hardware.winsystem import ForegroundApp

    night_light, _ = start(GeneralConfig(idle_dim=True, idle_exempt_apps=listed))
    monkeypatch.setattr(app_module.winsystem, "display_required", lambda: display_required)
    monkeypatch.setattr(app_module.winsystem, "exclusive_fullscreen", lambda: exclusive)
    app = ForegroundApp(front[0], r"\\.\DISPLAY1", front[1]) if front else None
    monkeypatch.setattr(app_module.winsystem, "foreground_app", lambda: app)
    monkeypatch.setattr(app_module.winsystem, "user_busy", lambda: True)  # no longer what decides
    assert night_light._idle_held() == held  # why, for the log; empty when not held


def test_the_theme_is_applied(start, monkeypatch):
    applied = []
    monkeypatch.setattr(app_module.theme, "apply", lambda theme, accent="windows": applied.append((theme, accent)))
    night_light, _ = start(GeneralConfig(theme="dark", accent="amber"))
    assert applied[-1] == ("dark", "amber")
    night_light._apply_settings(AppConfig(general=GeneralConfig(theme="light")))
    assert applied[-1] == ("light", "windows")


def test_report_a_problem_clears_its_summary_from_the_clipboard_later(start, monkeypatch, tmp_path):
    from PySide6.QtGui import QGuiApplication

    night_light, _ = start(GeneralConfig())
    monkeypatch.setattr(app_module.diagnostics, "write_bundle", lambda sources: (tmp_path / "Winlight-diagnostics-x.zip", "the summary"))
    timers = []
    monkeypatch.setattr(app_module.QTimer, "singleShot", lambda ms, *target: timers.append((ms, target[-1])))
    night_light.report_problem()
    box = night_light._report_box
    assert box.title.text() == "Diagnostics saved" and "deleted after 7 days" in box.message.text()
    box.close()
    clipboard = QGuiApplication.clipboard()
    assert clipboard.text() == "the summary"
    ms, clear = next(timer for timer in timers if timer[0] == 10 * 60_000)
    clear()
    assert clipboard.text() == ""
    clipboard.setText("something the user copied since")
    clear()
    assert clipboard.text() == "something the user copied since"  # not ours: left alone
    clipboard.clear()


def test_report_a_problems_box_is_opened_not_waited_for_and_shows_the_file(start, monkeypatch, tmp_path):
    """It was a message box run with exec(), an event loop inside the app's
    own (the design rules allow none); now opened like Settings' questions."""
    from PySide6.QtGui import QGuiApplication

    night_light, _ = start(GeneralConfig())
    saved = tmp_path / "Winlight-diagnostics-x.zip"
    monkeypatch.setattr(app_module.diagnostics, "write_bundle", lambda sources: (saved, "the summary"))
    revealed = []
    monkeypatch.setattr(app_module, "_reveal", revealed.append)
    night_light.report_problem()  # returns at once, the box open
    first = night_light._report_box
    assert first.isVisible()
    night_light.report_problem()  # a second report's box replaces the first
    assert not first.isVisible() and revealed == []
    night_light._report_box.show_file.click()
    assert revealed == [saved] and night_light._report_box is None
    QGuiApplication.clipboard().clear()


def test_report_a_problem_says_when_it_could_not_save(start, monkeypatch):
    def full(_sources):
        raise OSError("There is not enough space on the disk")

    night_light, _ = start(GeneralConfig())
    monkeypatch.setattr(app_module.diagnostics, "write_bundle", full)
    night_light.report_problem()
    box = night_light._report_box
    assert box.title.text() == "The diagnostics weren't saved" and "not enough space" in box.message.text()
    box.close()
    assert night_light._report_box is None


def test_the_tray_menus_open_always_opens_the_panel(start):
    """Clicking the icon toggles the panel, and keeps it closed just after it
    closed (the click that closed it); the menu's Open item only opens it."""
    from PySide6.QtCore import QRect

    night_light, _ = start(GeneralConfig(start_minimized=True))
    night_light.flyout.show_near(None)
    night_light.flyout.hide()  # just now: a toggle would keep it closed
    night_light.tray.panelRequested.emit(QRect())
    assert night_light.flyout.isVisible()
    night_light.tray.panelRequested.emit(QRect())  # open already: stays open
    assert night_light.flyout.isVisible()
    night_light.flyout.hide()


def test_the_power_plans_brightness_isnt_followed_while_it_is_put_back(start, monkeypatch):
    night_light, _ = start(GeneralConfig(keep_brightness_on_power_change=True, follow_laptop_brightness=True))
    followed = []
    monkeypatch.setattr(night_light.brightness_keys, "on_windows_event", followed.append)
    night_light.power_source._levels.append((0.0, 70))  # the panel's level, a while ago
    from nightlight.hardware.brightness import MonitorInfo

    panel = MonitorInfo(0, "Built-in display", True, key="BOE0812", internal=True)
    monkeypatch.setattr(night_light.power_source, "_panel", lambda: panel)
    night_light.system_events.powerSourceChanged.emit(1)
    night_light.system_events.panelBrightness.emit(40)  # Windows' battery level
    assert followed == [] and night_light.brightness_keys._held()


@pytest.mark.parametrize("step", ["_watcher.stop", "brightness_keys.set_enabled", "_exemptions.stop", "idle_dimmer.release",
                                  "scheduler.shutdown", "brightness_memory.shutdown", "shortcuts.stop", "updates.set_enabled"])
def test_a_failing_step_of_quitting_never_stops_the_colors_coming_back(start, monkeypatch, step):
    """Quitting is a list of steps. One that raised skipped the rest, the
    night light's among them: the screen stayed tinted after quitting
    (until the journal fixed it at the next start)."""
    from nightlight.hardware.gamma import FakeGammaBackend

    brightness, _gamma = create_backends("fake")
    gamma = FakeGammaBackend()
    night_light, _ = start(GeneralConfig(start_minimized=True), backends=(brightness, gamma))
    gamma.apply(3500)
    owner_name, method = step.rsplit(".", 1)
    owner = getattr(night_light, owner_name)

    def broken(*_args, **_kwargs):
        raise RuntimeError(f"{step} failed")

    monkeypatch.setattr(owner, method, broken)
    night_light._shutdown()
    assert gamma.kelvin == 6500  # colors back
    assert night_light.monitors._thread is None or not night_light.monitors._thread.is_alive()
    assert not night_light.system_events.listening


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Explorer is Windows'")
def test_showing_a_file_runs_windows_own_explorer_by_its_full_path(monkeypatch, tmp_path):
    """By bare name, Windows looks for explorer.exe in the app's folder and the
    current folder first, where anyone could have left one; as reg.exe is
    run, by its full path (win32.run_elevated's caller)."""
    import os
    from pathlib import Path

    started = []
    monkeypatch.setattr(app_module.subprocess, "Popen", lambda args, **kwargs: started.append(args))
    app_module._reveal(tmp_path / "report.zip")
    [args] = started
    assert Path(args[0]) == Path(os.environ["SYSTEMROOT"]) / "explorer.exe"
    assert args[1:] == ["/select,", str(tmp_path / "report.zip")]


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Explorer is Windows'")
def test_show_file_in_the_store_package_points_explorer_where_windows_put_the_report(monkeypatch, tmp_path):
    from nightlight.system import packaging_info

    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(packaging_info, "_family", "Winlight_8wekyb3d8bbwe")
    redirected = local / "Packages" / "Winlight_8wekyb3d8bbwe" / "LocalCache" / "Local" / "WinLight" / "Reports" / "report.zip"
    redirected.parent.mkdir(parents=True)
    redirected.write_bytes(b"zip")
    started = []
    monkeypatch.setattr(app_module.subprocess, "Popen", lambda args, **kwargs: started.append(args))
    app_module._reveal(local / "WinLight" / "Reports" / "report.zip")  # where the app itself wrote it
    assert started[0][2] == str(redirected)


def quit_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "nightlight.app"]


def test_quitting_says_why_and_that_it_finished(start, monkeypatch, caplog):
    """Testers' logs ended without a word: a clean quit looked like a crash
    or a power cut until Windows' own event log was checked."""
    import logging

    night_light, _ = start(GeneralConfig())
    monkeypatch.setattr(night_light, "_qapp", type("App", (), {"quit": staticmethod(night_light._shutdown)}))
    with caplog.at_level(logging.INFO, logger="nightlight.app"):
        night_light.tray.quitRequested.emit()
    lines = quit_lines(caplog)
    assert "Quitting: Quit in the tray menu" in lines
    assert [line for line in lines if line.startswith("Quit cleanly in ")]


def test_windows_ending_the_session_is_logged_as_why_it_quit(start, caplog):
    import logging

    night_light, _ = start(GeneralConfig())
    with caplog.at_level(logging.INFO, logger="nightlight.app"):
        night_light.system_events.endingSession.emit()
    assert "Quitting: Windows is ending the session (signing out, restarting or shutting down)" in quit_lines(caplog)


def test_a_quit_step_that_fails_is_named_at_the_end(start, monkeypatch, caplog):
    import logging

    def broken():
        raise RuntimeError("broken")

    night_light, _ = start(GeneralConfig())
    monkeypatch.setattr(night_light.scheduler, "shutdown", broken)
    with caplog.at_level(logging.INFO, logger="nightlight.app"):
        night_light._shutdown()
    [last] = [line for line in quit_lines(caplog) if line.startswith("Quit ")]
    assert "but stopping the brightness schedule failed" in last


def test_report_a_problems_open_github_issues_opens_the_problem_form(start, monkeypatch, tmp_path):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication

    night_light, _ = start(GeneralConfig())
    monkeypatch.setattr(app_module.diagnostics, "write_bundle", lambda sources: (tmp_path / "Winlight-diagnostics-x.zip", "the summary"))
    opened = []
    monkeypatch.setattr(app_module.QDesktopServices, "openUrl", lambda url: opened.append(url.toString(QUrl.ComponentFormattingOption.FullyEncoded)))
    night_light.report_problem()
    night_light._report_box.open_issues.click()
    assert opened == [app_module.diagnostics.issue_url()]
    QGuiApplication.clipboard().clear()


def test_idle_dimming_hears_when_the_pc_is_locked_and_unlocked(start):
    """The lock screen turns the screen off sooner (a minute by default)."""
    night_light, _ = start(GeneralConfig())
    night_light.system_events.locked.emit()
    assert night_light.idle_dimmer._locked_at is not None
    night_light.system_events.unlocked.emit()
    assert night_light.idle_dimmer._locked_at is None
