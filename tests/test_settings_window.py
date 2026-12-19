# SPDX-License-Identifier: GPL-3.0-only
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtCore import QByteArray, Qt, QTime, QTimeZone
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel

from nightlight.color.controller import NightLightController
from nightlight.config import Anchor, AppConfig, BrightnessScheduleConfig, GeneralConfig, Mode, NightLightConfig, SchedulePoint
from nightlight.core import locations
from nightlight.core.brightness_schedule import PRESETS
from nightlight.ui.settings_window import CUSTOM_LOCATION, SettingsWindow

KYIV = NightLightConfig(enabled=True, mode=Mode.LOCATION, timezone="Europe/Kyiv", latitude=50.4333, longitude=30.5167)


class FakeGamma:
    def apply(self, kelvin):
        pass

    def reset(self):
        pass


def make_window(night_light=KYIV, general=GeneralConfig(), can_autostart=True):
    controller = NightLightController(FakeGamma(), night_light, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    return SettingsWindow(controller, AppConfig(night_light, general), can_autostart), controller


@pytest.fixture
def window():
    window, controller = make_window()
    yield window
    controller.shutdown()


def apply_button(window):
    return window.buttons.button(QDialogButtonBox.StandardButton.Apply)


def test_opens_with_the_saved_settings_unchanged(window):
    assert window.current_config() == AppConfig(KYIV, GeneralConfig())
    assert window.location.currentData() == "Europe/Kyiv"
    assert not apply_button(window).isEnabled()


def test_picking_a_place_sets_its_coordinates(window):
    window.location.setCurrentIndex(window.location.findData("Australia/Sydney"))
    night_light = window.current_config().night_light
    sydney = locations.find("Australia/Sydney")
    assert (night_light.timezone, night_light.latitude, night_light.longitude) == ("Australia/Sydney", sydney.latitude, sydney.longitude)
    assert apply_button(window).isEnabled()


def test_custom_location_keeps_typed_coordinates(window):
    window.location.setCurrentIndex(window.location.findData(CUSTOM_LOCATION))
    window.latitude.setValue(12.5)
    window.longitude.setValue(-45.25)
    night_light = window.current_config().night_light
    assert (night_light.timezone, night_light.latitude, night_light.longitude) == ("", 12.5, -45.25)


def test_coordinates_only_show_for_a_custom_location(window):
    window.show()
    assert window.location.isVisible() and not window.latitude.isVisible()
    window.location.setCurrentIndex(window.location.findData(CUSTOM_LOCATION))
    assert window.latitude.isVisible() and window.longitude.isVisible()
    window.mode.setCurrentIndex(window.mode.findData(Mode.TIMES))
    assert not window.location.isVisible() and not window.latitude.isVisible()


def test_unknown_saved_zone_shows_as_custom():
    window, controller = make_window(NightLightConfig(enabled=True, mode=Mode.LOCATION, timezone="Mars/Olympus", latitude=1, longitude=2))
    assert window.location.currentData() == CUSTOM_LOCATION
    assert (window.latitude.value(), window.longitude.value()) == (1, 2)
    controller.shutdown()


def test_typing_a_place_name_selects_it(window):
    edit = window.location.lineEdit()
    edit.setText("tokyo, japan")
    edit.editingFinished.emit()
    assert window.location.currentData() == "Asia/Tokyo"


def test_typing_nonsense_goes_back_to_the_current_place(window):
    edit = window.location.lineEdit()
    edit.setText("nowhere at all")
    edit.editingFinished.emit()
    assert window.location.currentText() == "Kyiv, Ukraine"
    assert window.location.currentData() == "Europe/Kyiv"


def test_detect_uses_the_system_time_zone(window, monkeypatch):
    monkeypatch.setattr(QTimeZone, "systemTimeZoneId", staticmethod(lambda: QByteArray(b"Asia/Calcutta")))  # Windows may report the old name
    window.use_system_zone.click()
    assert window.location.currentData() == "Asia/Kolkata"


def test_detect_with_an_unknown_zone_explains(window, monkeypatch):
    monkeypatch.setattr(QTimeZone, "systemTimeZoneId", staticmethod(lambda: QByteArray(b"UTC")))
    window.use_system_zone.click()
    assert window.location.currentData() == "Europe/Kyiv"
    assert "isn't in the list" in window.schedule_info.text()


def test_startup_options(window):
    window.start_with_windows.setChecked(True)
    window.start_minimized.setChecked(False)
    assert window.current_config().general == GeneralConfig(start_with_windows=True, start_minimized=False)
    applied = []
    window.applied.connect(applied.append)
    apply_button(window).click()
    assert applied == [window.current_config()]
    assert not apply_button(window).isEnabled()


def test_autostart_unavailable_is_disabled_and_off():
    window, controller = make_window(general=GeneralConfig(start_with_windows=True), can_autostart=False)
    assert not window.start_with_windows.isEnabled()
    assert not window.current_config().general.start_with_windows
    controller.shutdown()


def test_restore_defaults_asks_first_naming_the_pages_it_changes(window):
    restore = window.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults)
    restore.click()
    box = window._restore_box
    assert "Night Light" in box.title.text() and box.isVisible()
    box.cancel.click()  # changed their mind
    assert window.current_config() == AppConfig(KYIV, GeneralConfig()) and window._restore_box is None
    restore.click()
    window._restore_confirm.click()
    assert window.current_config() == AppConfig()
    assert not restore.isEnabled()  # nothing left to restore
    assert apply_button(window).isEnabled()  # not saved until Apply


def test_restore_defaults_sits_at_the_foot_of_the_navigation_with_the_version(window):
    from nightlight import display_version

    restore = window.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults)
    pane = window._nav[0].parentWidget().parentWidget()
    assert restore.parentWidget() is pane
    assert any(label.text() == display_version() for label in pane.findChildren(QLabel))
    assert restore.parentWidget() is not window.buttons


def test_pages_with_unsaved_changes_get_a_dot_and_the_footer_says_so(window):
    assert not any(button.is_marked() for button in window._nav) and window.buttons.unsaved.isHidden()
    window.night_temperature.setValue(3000)
    window.check_for_updates.setChecked(True)
    assert [button.is_marked() for button in window._nav] == [True, False, False, False, True]
    assert not window.buttons.unsaved.isHidden()
    window.buttons.button(QDialogButtonBox.StandardButton.Reset).click()
    assert not any(button.is_marked() for button in window._nav) and window.buttons.unsaved.isHidden()


def test_every_general_setting_has_its_page():
    """A new general setting needs its page in GENERAL_PAGES, or its unsaved
    change would show no dot."""
    import dataclasses

    from nightlight.ui.settings_window import GENERAL_PAGES

    assert {f.name for f in dataclasses.fields(GeneralConfig)} == set(GENERAL_PAGES)


def test_what_night_light_does_now_is_said_under_the_day(window):
    assert window.now_status.text().startswith("Now: ")
    assert "K" in window.now_status.text()


def test_the_command_line_card_says_whether_winlight_cli_is_ready(window, monkeypatch):
    from nightlight.ui import settings_window as module

    monkeypatch.setattr(module, "cli_location", lambda: (False, None))  # running from source, not on PATH
    window._update_cli_status()
    assert window.cli_status.text().startswith("Running from source") and window.copy_cli_path.isHidden()
    monkeypatch.setattr(module, "cli_location", lambda: (False, module.Path(r"C:\Programs\Winlight\winlight-cli.exe")))
    window._update_cli_status()
    assert window.cli_status.text().startswith("Not on your PATH") and not window.copy_cli_path.isHidden()
    window.copy_cli_path.click()
    assert QApplication.clipboard().text() == r'"C:\Programs\Winlight\winlight-cli.exe"'
    monkeypatch.setattr(module, "cli_location", lambda: (True, module.Path(r"C:\Programs\Winlight\winlight-cli.exe")))
    window._update_cli_status()
    assert window.cli_status.text().startswith("Ready")


def test_brightness_options(window):
    assert window.remember_brightness.isChecked() and not window.link_brightness.isChecked()  # the defaults
    window.remember_brightness.setChecked(False)
    window.link_brightness.setChecked(True)
    general = window.current_config().general
    assert (general.remember_brightness, general.link_brightness) == (False, True)
    assert apply_button(window).isEnabled()


def test_settings_are_grouped_in_pages(window):
    assert window.page_titles() == ["Night Light", "Brightness", "Displays", "Shortcuts", "General"]
    assert window.current_page() == 0
    window._nav[2].click()  # the navigation pane
    assert window.current_page() == 2
    window.show_page(1)
    assert window.current_page() == 1 and window._nav[1].isChecked() and not window._nav[2].isChecked()


def test_on_off_settings_are_switches_that_work_like_check_boxes(window):
    from nightlight.ui.settings_parts import ToggleSwitch

    switch = window.remember_brightness
    assert isinstance(switch, ToggleSwitch) and switch.isChecked()
    switch.click()  # a click (or Space) flips it
    assert not window.current_config().general.remember_brightness and apply_button(window).isEnabled()
    assert switch.accessibleName() == "Remember each display's brightness"


def test_rows_hidden_for_other_switching_times_leave_no_stray_dividers(window):
    window.show()
    window.mode.setCurrentIndex(window.mode.findData(Mode.ALWAYS))
    card = window._night_card
    visible_rows = [row for row in card._card_rows if not row.isHidden()]
    assert len(visible_rows) == 1  # only "Switching times"
    dividers = [row.property("divider") for row in card._card_rows if row.property("divider") is not None]
    assert not any(divider.isVisibleTo(card) for divider in dividers)


def test_picking_a_schedule_preset_fills_in_its_times(window):
    editor = window.schedule
    editor.enabled.setChecked(True)
    editor.preset.setCurrentIndex(editor.preset.findData("office"))
    schedule = window.current_config().brightness_schedule
    assert schedule.enabled and schedule.preset == "office" and schedule.points == PRESETS["office"].points
    assert apply_button(window).isEnabled()


def test_editing_a_preset_makes_it_custom(window):
    editor = window.schedule
    editor.enabled.setChecked(True)
    editor.preset.setCurrentIndex(editor.preset.findData("day_night"))
    editor._rows[1].level.setValue(35)
    schedule = window.current_config().brightness_schedule
    assert schedule.preset == "custom" and schedule.points[1].level == 35


def test_schedule_times_can_be_added_removed_and_tied_to_the_sun(window):
    editor = window.schedule
    editor.enabled.setChecked(True)
    count = len(editor._rows)
    editor.add_button.click()
    assert len(editor._rows) == count + 1
    row = editor._rows[-1]
    row.anchor.setCurrentIndex(row.anchor.findData(Anchor.SUNSET))
    row.offset.setValue(-30)
    point = window.current_config().brightness_schedule.points[-1]
    assert point.anchor is Anchor.SUNSET and point.offset_minutes == -30
    while len(editor._rows) > 1:
        editor._remove(editor._rows[-1])
    editor._remove(editor._rows[0])
    assert len(editor._rows) == 1  # a schedule keeps at least one time


def test_schedule_controls_are_disabled_while_it_is_off(window):
    assert not window.schedule.enabled.isChecked()
    assert not window.schedule.preset.isEnabled() and not window.schedule.add_button.isEnabled()
    window.show()
    assert not window.schedule.preset.isVisibleTo(window.schedule)  # the details fold away while it's off
    window.schedule.enabled.setChecked(True)
    assert window.schedule.preset.isEnabled() and window.schedule.preset.isVisibleTo(window.schedule)


def test_a_saved_schedule_loads_back():
    schedule = BrightnessScheduleConfig(enabled=True, preset="custom", points=(SchedulePoint(60, "09:15"), SchedulePoint(25, "21:45")),
                                        transition_minutes=15)
    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV, GeneralConfig(), schedule))
    assert window.current_config().brightness_schedule == schedule
    assert not apply_button(window).isEnabled()
    controller.shutdown()


def test_the_displays_tab_lists_each_display_and_its_control():
    from nightlight.hardware.brightness import FakeBrightnessBackend
    from nightlight.support import compat

    monitors = FakeBrightnessBackend(latency=0).list_monitors()
    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV), compatibility=lambda: compat.entries(monitors), report=lambda: "REPORT")
    rows = window.display_rows
    assert [row.title.text() for row in rows] == ["DELL U2720Q", "LG 27GP950 (HDR)", "Living room TV", "Old projector"]
    assert rows[0].description.text() == "DisplayPort · DDC/CI" and rows[0].control._text == "Works"
    assert "Night light: No" in rows[1].description.text()  # HDR
    assert rows[3].control._text == "Not controllable" and "DDC/CI didn't answer" in rows[3].description.text()
    assert "Turn DDC/CI on" in rows[3].toolTip()
    window._update_displays()
    assert window.display_rows is rows  # unchanged: not rebuilt on every reading
    window.copy_report.click()
    from PySide6.QtGui import QGuiApplication

    assert QGuiApplication.clipboard().text() == "REPORT"
    controller.shutdown()


def test_each_display_shows_its_calibration_and_can_reload_or_forget_them():
    from nightlight.hardware.brightness import FakeBrightnessBackend
    from nightlight.support import compat

    monitors = FakeBrightnessBackend(latency=0).list_monitors()
    gdi = monitors[0].details.source
    status = {gdi: "In use"}

    def reload():
        status[gdi] = "Loaded from its color profile"
        return {gdi: "loaded from display.icm"}

    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV), compatibility=lambda: compat.entries(monitors, calibrations=status),
                            display_name=lambda name: "DELL U2720Q", reload_calibrations=reload, forget_calibrations=lambda: 0)
    assert "Calibration: In use" in window.display_rows[0].description.text()
    assert "Calibration" not in window.display_rows[1].description.text()  # not known for it
    window.reload_calibration.click()
    assert window.calibration_result.text() == "DELL U2720Q: loaded from display.icm."
    assert "Calibration: Loaded from its color profile" in window.display_rows[0].description.text()  # the list follows
    window.forget_calibration.click()
    assert window.calibration_result.text() == "No calibrations were remembered."
    controller.shutdown()


def test_calibration_buttons_are_off_without_a_backend_for_them(window):
    assert not window.reload_calibration.isEnabled() and not window.forget_calibration.isEnabled()


def test_pages_open_at_their_top_and_closing_starts_afresh(window):
    from PySide6.QtWidgets import QApplication

    window.resize(760, 480)  # small enough for every page to scroll
    window.show()
    QApplication.processEvents()

    def scroll_bar():
        return window._stack.currentWidget().verticalScrollBar()

    window._nav[1].click()
    assert scroll_bar().maximum() > 0
    scroll_bar().setValue(scroll_bar().maximum())
    window._nav[0].click()
    window._nav[1].click()
    assert scroll_bar().value() == 0  # switching back: at the top again, not where it was left
    scroll_bar().setValue(scroll_bar().maximum())
    window.close()
    window.show()
    QApplication.processEvents()
    assert window.current_page() == 0 and window._nav[0].isChecked() and scroll_bar().value() == 0
    window._nav[1].click()
    assert scroll_bar().value() == 0
    window.close()


def test_never_pausing_late_at_night(window):
    assert not window.never_pause.isChecked() and not window._never_pause_when.isEnabled()
    window.never_pause.setChecked(True)
    assert window._never_pause_when.isEnabled() and window.never_pause_time.isHidden()  # "when fully on" by default
    window.never_pause_from.setCurrentIndex(window.never_pause_from.findData("time"))
    window.never_pause_time.setTime(QTime(23, 30))
    assert not window.never_pause_time.isHidden()
    config = window.current_config().night_light
    assert (config.never_pause_at_night, config.never_pause_from, config.never_pause_time) == (True, "time", "23:30")
    assert apply_button(window).isEnabled()


def test_holding_a_temperature_slider_previews_it_with_a_note_on_screen(window):
    window.show()
    slider = window.night_temperature
    slider.setValue(3500)
    slider.slider.sliderPressed.emit()
    notice = window._preview_notice
    assert window._controller.target_temperature == 3500
    assert notice.isVisible() and notice.value.text() == "3500 K"
    assert notice.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)  # never takes the foreground
    slider.setValue(3000)
    slider.slider.sliderMoved.emit(30)
    assert notice.value.text() == "3000 K" and window._controller.target_temperature == 3000
    slider.slider.sliderReleased.emit()
    assert not notice.isVisible() and window._controller.target_temperature != 3000  # back to the schedule
    slider.slider.sliderPressed.emit()
    window.close()  # closed while held: the note goes too
    assert not notice.isVisible()


def test_reopened_only_the_first_page_entry_is_highlighted(window):
    """Clicking an entry gave it focus, and Qt gave that focus back on
    reopening: it kept an outline while another page was shown."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QEnterEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window.show()
    QTest.mouseClick(window._nav[3], Qt.MouseButton.LeftButton)
    QApplication.sendEvent(window._nav[2], QEnterEvent(window._nav[2].rect().center(), window._nav[2].rect().center(),
                                                       window._nav[2].rect().center()))
    assert window._nav[2]._hovered and not window._nav[3]._keyboard_focus  # a click's focus draws no outline
    window.close()
    window.show()
    QApplication.processEvents()
    assert [b.isChecked() for b in window._nav] == [True, False, False, False, False]
    assert not any(b._hovered for b in window._nav)  # hidden under the cursor: no hover left over
    assert not any(b.hasFocus() for b in window._nav[1:])
    QApplication.sendEvent(window._nav[1], QEvent(QEvent.Type.Leave))
    window.close()


def test_software_dimming_option(window):
    assert window.software_dimming.isChecked()  # on by default
    window.software_dimming.setChecked(False)
    assert window.current_config().general.software_dimming is False
    assert apply_button(window).isEnabled()


def test_exemptions(window):
    window.exempt_fullscreen.setChecked(True)
    window.exempt_apps.add("Photoshop.EXE")
    window.exempt_apps.add("photoshop.exe")  # once only
    night_light = window.current_config().night_light
    assert night_light.exempt_fullscreen and night_light.exempt_apps == ("photoshop.exe",)
    assert apply_button(window).isEnabled()


def test_the_brightness_page_shows_the_day_of_its_schedule_applied_or_not(window):
    window.show()
    ribbon, page = window.brightness_ribbon, window.schedule.parentWidget()
    assert not ribbon.isVisibleTo(page)  # no schedule, no day to show
    points = (SchedulePoint(100, "07:00"), SchedulePoint(30, "20:00"))
    window.schedule.set_config(BrightnessScheduleConfig(True, "custom", points))
    window.schedule.changed.emit()
    assert ribbon.isVisibleTo(page)
    start = datetime(2026, 6, 15, 0, tzinfo=UTC)
    levels = ribbon.kelvins(start, start + timedelta(days=1))  # one value per sample, not applied yet
    assert levels[len(levels) * 3 // 24] == 30 and levels[len(levels) * 12 // 24] == 100
    window.schedule._rows[1].level.setValue(50)
    levels = ribbon.kelvins(start, start + timedelta(days=1))
    assert levels[len(levels) * 3 // 24] == 50  # edits show at once


def test_brightness_schedule_steps(window):
    # Beta 4's step list, now the schedule editor's points: the same assertions.
    points = (SchedulePoint(80, "07:00"), SchedulePoint(40, anchor=Anchor.SUNSET, offset_minutes=-30))
    window.schedule.set_config(BrightnessScheduleConfig(True, "custom", points))
    schedule = window.current_config().brightness_schedule
    assert schedule.enabled and schedule.points == points
    window.schedule._remove(window.schedule._rows[1])
    assert window.current_config().brightness_schedule.points == (SchedulePoint(80, "07:00"),)


def test_display_names_and_hiding():
    from PySide6.QtCore import QObject, Signal

    from nightlight.config import DisplayPrefs
    from nightlight.hardware.brightness import MonitorInfo

    class Monitors(QObject):
        monitorsChanged = Signal(list)
        monitors = [MonitorInfo(0, "DELL U2720Q", True, key="DEL41A2"), MonitorInfo(1, "TV", True, key="SAM7136")]

    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    monitors = Monitors()
    saved = (DisplayPrefs("DEL41A2", "Left"),)
    window = SettingsWindow(controller, AppConfig(KYIV, displays=saved), monitors=monitors)
    assert window.current_config().displays == saved
    name, show, hdr_manual = window.displays._rows["SAM7136"]
    show.setChecked(False)
    assert window.current_config().displays == (DisplayPrefs("DEL41A2", "Left"), DisplayPrefs("SAM7136", "", True))
    window.displays._rows["DEL41A2"][2].setChecked(True)  # no automatic DDC/CI writes in HDR
    assert window.current_config().displays[0] == DisplayPrefs("DEL41A2", "Left", hdr_manual=True)
    window.displays._rows["DEL41A2"][2].setChecked(False)
    monitors.monitorsChanged.emit(monitors.monitors)  # re-detection keeps unsaved edits
    assert window.current_config().displays[-1].hidden
    window.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).click()
    assert window.current_config().displays  # names are kept by Restore Defaults
    controller.shutdown()


def test_windows_night_light_notice(window):
    assert window.windows_night_light.isHidden()
    window.set_windows_night_light(True)
    assert not window.windows_night_light.isHidden()
    window.show()
    assert window.windows_night_light.isVisible()  # its holder too
    window.set_windows_night_light(None)  # unknown: no notice
    assert not window.windows_night_light.isVisible()


def test_idle_dimming_options(window):
    assert not window.idle_dim.isChecked() and not window.idle_minutes.isEnabled()  # off by default
    window.idle_dim.setChecked(True)
    window.idle_minutes.setValue(10)
    window.idle_level.setValue(15)
    general = window.current_config().general
    assert (general.idle_dim, general.idle_minutes, general.idle_level) == (True, 10, 15)
    assert window.idle_minutes.isEnabled()


def test_focus_and_laptop_key_options(window):
    assert window.respect_fullscreen.isChecked() and not window.follow_laptop.isChecked()  # the defaults
    window.respect_fullscreen.setChecked(False)
    window.follow_laptop.setChecked(True)
    general = window.current_config().general
    assert (general.respect_fullscreen, general.follow_laptop_brightness) == (False, True)
    assert apply_button(window).isEnabled()


def test_every_setting_has_its_place_on_a_page(window):
    # Each control from beta 4 sits on the page its settings belong to.
    pages = [window._stack.widget(i).widget() for i in range(window.page_count())]
    where = {
        0: (window.exempt_fullscreen, window.exempt_apps),
        1: (window.schedule, window.follow_laptop, window.idle_dim, window.idle_minutes, window.idle_level),
        2: (window.displays,),
        3: (window.shortcut_editor, window.shortcut_overlay),
        4: (window.respect_fullscreen, window.start_with_windows),
    }
    for page, controls in where.items():
        for control in controls:
            assert pages[page].isAncestorOf(control), (page, control)


def test_report_a_problem_from_the_about_card():
    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    reports = []
    window = SettingsWindow(controller, AppConfig(KYIV), report_problem=lambda: reports.append(True))
    from PySide6.QtWidgets import QPushButton

    [button] = [b for b in window.findChildren(QPushButton) if b.text() == "Report a Problem…"]
    button.click()
    assert reports == [True]
    without = SettingsWindow(controller, AppConfig(KYIV))
    assert not [b for b in without.findChildren(QPushButton) if b.text() == "Report a Problem…"]
    controller.shutdown()


def test_the_header_shows_the_logo_at_dusk_whatever_night_light_does():
    """Only the tray icon follows night light: everywhere else Winlight has
    one logo, its dusk one (the header switched to the day one too, which
    blurred the app's identity)."""
    from PySide6.QtCore import QSize

    from nightlight.core.schedule import OverrideKind
    from nightlight.ui import icons
    from nightlight.ui.settings_window import HEADER_ICON

    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV))
    dusk = icons.app_icon().pixmap(QSize(HEADER_ICON, HEADER_ICON), window.devicePixelRatioF()).toImage()
    assert HEADER_ICON == 64 and window._header_icon.size() == QSize(64, 64)
    for override in (OverrideKind.ACTIVATE, OverrideKind.SUSPEND):
        controller.set_override(override, None)
        assert window._header_icon.pixmap().toImage() == dusk
    controller.shutdown()


def test_the_about_card_ends_with_a_note_that_asks_what_the_license_asks():
    """A request, not a restriction: Winlight is GPL-3.0, which lets anyone
    copy and change it; the note mustn't say otherwise ("don't copy")."""
    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV))
    note = window.note.description.text()
    assert window.note.title.text() == "Thank you for using Winlight"
    assert "safety and privacy" in note and "keep the credit and the license" in note
    assert "don't copy" not in note.lower() and "reverse" not in note.lower()
    assert window.note.parentWidget().isAncestorOf(window.github)  # in the About card, after its rows
    controller.shutdown()


def test_display_names_saved_under_an_older_key_show_on_their_display():
    from PySide6.QtCore import QObject, Signal

    from nightlight.config import DisplayPrefs
    from nightlight.hardware.brightness import MonitorInfo

    class Monitors(QObject):
        monitorsChanged = Signal(list)
        monitors = [MonitorInfo(0, "DELL U2720Q", True, key="DEL41A2:7XKJ9F3")]

    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV, displays=(DisplayPrefs("DEL41A2", "Left", True),)), monitors=Monitors())
    assert list(window.displays._rows) == ["DEL41A2:7XKJ9F3"]  # one row, not a "not connected" one for the old key
    name, show, _hdr_manual = window.displays._rows["DEL41A2:7XKJ9F3"]
    assert name.text() == "Left" and not show.isChecked()
    assert window.current_config().displays == (DisplayPrefs("DEL41A2:7XKJ9F3", "Left", True),)  # saved under the new key on Apply
    controller.shutdown()


def test_out_of_range_idle_settings_are_shown_in_range():
    window, controller = make_window(general=GeneralConfig(idle_dim=True, idle_minutes=500, idle_level=-5))
    assert (window.idle_minutes.value(), window.idle_level.value()) == (240, 0)
    controller.shutdown()


def test_keeping_color_calibrations_is_an_option_on_the_displays_page(window):
    assert not window.keep_calibration.isChecked()  # off by default
    pages = [window._stack.widget(i).widget() for i in range(window.page_count())]
    assert pages[2].isAncestorOf(window.keep_calibration)
    window.keep_calibration.setChecked(True)
    assert window.current_config().general.keep_calibration and apply_button(window).isEnabled()


def test_sunrise_and_sunset_have_a_transition_choice(window):
    combo = window.solar_transition
    assert window._night_card.isAncestorOf(combo) and not combo.isHidden()  # Kyiv: sunrise and sunset
    assert combo.currentData() == -1 and "twilight" in combo.currentText().lower()
    steps = [combo.itemData(i) for i in range(combo.count())]
    assert steps[:2] == [-1, 0] and steps[2:] == list(range(5, 125, 5))
    combo.setCurrentIndex(combo.findData(45))
    assert window.current_config().night_light.solar_transition_minutes == 45
    assert apply_button(window).isEnabled()
    window.mode.setCurrentIndex(window.mode.findData(Mode.TIMES))
    assert window._field_rows[combo].isHidden() and not window._field_rows[window.transition].isHidden()


def test_an_odd_saved_solar_length_is_kept():
    window, controller = make_window(night_light=replace(KYIV, solar_transition_minutes=7))
    assert window.solar_transition.currentData() == 7
    assert window.current_config().night_light.solar_transition_minutes == 7
    controller.shutdown()


def test_pausing_for_fullscreen_and_for_chosen_apps_are_separate_switches(window):
    assert window.exempt_fullscreen is not window.pause_for_apps
    assert window.pause_for_apps.isChecked() and window.exempt_apps.isEnabled()
    window.exempt_apps.add("photoshop.exe")
    window.pause_for_apps.setChecked(False)
    assert not window.exempt_apps.isEnabled()
    night_light = window.current_config().night_light
    assert not night_light.pause_for_apps and night_light.exempt_apps == ("photoshop.exe",)  # kept while off
    window.exempt_fullscreen.setChecked(True)
    assert window.current_config().night_light.exempt_fullscreen


def test_idle_dimming_can_skip_chosen_apps(window):
    window.idle_dim.setChecked(False)
    assert not window.idle_exempt_apps.isEnabled()
    window.idle_dim.setChecked(True)
    assert window.idle_exempt_apps.isEnabled()
    window.idle_exempt_apps.add("Teams.exe")
    assert window.current_config().general.idle_exempt_apps == ("teams.exe",)


def test_theme_choice(window):
    assert window.theme.currentData() == "system"
    window.theme.setCurrentIndex(window.theme.findData("dark"))
    assert window.current_config().general.theme == "dark"


def test_accent_choice(window):
    assert window.accent.currentData() == "windows"
    assert window.accent.count() == 7
    window.accent.setCurrentIndex(window.accent.findData("teal"))
    assert window.current_config().general.accent == "teal"
    assert apply_button(window).isEnabled()


def test_automatic_pausing_is_a_third_separate_switch(window):
    assert not window.pause_automatically.isChecked()
    window.pause_automatically.setChecked(True)
    night_light = window.current_config().night_light
    assert night_light.pause_automatically and not night_light.exempt_fullscreen and night_light.pause_for_apps


def test_a_schedule_saved_from_an_older_preset_shows_as_custom():
    """The presets changed in 0.2.0: a schedule saved from the old "Office
    hours" keeps its own points and is labelled Custom, not as the new preset."""
    old = BrightnessScheduleConfig(True, "office", (SchedulePoint(85, "08:00"), SchedulePoint(60, "18:00")), 0)
    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV, brightness_schedule=old))
    schedule = window.current_config().brightness_schedule
    assert window.schedule.preset.currentData() == "custom"
    assert schedule.points == old.points and schedule.transition_minutes == 0
    controller.shutdown()


def test_sleep_warmth_only_keeps_the_schedule_and_fills_in_without_applying():
    window, controller = make_window(night_light=replace(KYIV, night_temperature=4500))
    window.use_sleep_warmth.click()
    night_light = window.current_config().night_light
    assert night_light.night_temperature == 2700
    assert night_light.mode is Mode.LOCATION and night_light.solar_transition_minutes == KYIV.solar_transition_minutes
    assert apply_button(window).isEnabled() and controller.config.night_temperature == 4500  # not applied yet
    controller.shutdown()


def test_sleep_warmth_keeps_a_warmer_choice_and_turns_night_light_on():
    window, controller = make_window(night_light=replace(KYIV, enabled=False, night_temperature=2200))
    window.use_sleep_warmth.click()
    night_light = window.current_config().night_light
    assert night_light.enabled and night_light.night_temperature == 2200
    controller.shutdown()


def test_the_sleep_schedule_is_built_from_bedtime_and_wake_up_time():
    window, controller = make_window(night_light=replace(KYIV, night_temperature=4500))
    assert not window._bedtime_row.isHidden() and not window._wake_row.isHidden()  # whatever the schedule
    window.bedtime.setTime(QTime(22, 30))
    window.wake_time.setTime(QTime(6, 45))
    window.use_sleep_schedule.click()
    night_light = window.current_config().night_light
    assert night_light.enabled and night_light.mode is Mode.TIMES
    assert night_light.night_start == "19:30"  # warming from 3 hours before bed, fully warm 2 hours before
    assert night_light.transition_minutes == 60
    assert night_light.day_start == "05:45"  # day light back by the wake-up time
    assert night_light.night_temperature == 2700
    assert controller.config.mode is Mode.LOCATION  # not applied yet
    controller.shutdown()


def test_the_window_fits_a_small_screen(window, monkeypatch):
    from PySide6.QtCore import QRect

    class SmallScreen:
        def availableGeometry(self):
            return QRect(0, 0, 1280, 672)  # 1080p at 150%, taskbar shown

    monkeypatch.setattr("nightlight.ui.settings_window.QGuiApplication.screenAt", lambda _pos: SmallScreen())
    window._fit_to_screen()
    assert window.width() == 960 and window.height() + 40 <= 672 - 16
    assert window.y() >= 0 and window.x() == (1280 - 960) // 2


def test_the_windows_limit_shows_only_while_it_is_in_the_way():
    """2700 K asked for, but Windows refused anything warmer than 3300 K on
    the built-in display: the Night row says so, and stops saying so once the
    request is within the limit."""
    limits = {r"\.\DISPLAY1": 3300}
    controller = NightLightController(FakeGamma(), replace(KYIV, night_temperature=2700), lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(replace(KYIV, night_temperature=2700)), warmest=lambda: dict(limits),
                            display_name=lambda name: "Built-in display")
    assert window._night_row.description.text().endswith("Built-in display: 3300 K (Windows limit)")
    window.night_temperature.setValue(4000)
    assert "Windows limit" not in window._night_row.description.text()
    limits.clear()  # forgotten after dimming changed: nothing to show until Windows refuses again
    window.night_temperature.setValue(2700)
    assert "Windows limit" not in window._night_row.description.text()
    controller.shutdown()


def test_windows_color_limit_is_always_shown_with_its_state_and_can_be_locked_again():
    """The row stays in Settings whatever the state, says whether the limit
    is locked or unlocked and whether that's in effect yet, and its button
    unlocks, or locks again (both through the administrator prompt)."""
    state = {"unlocked": False, "warmest": {}}
    unlocks = iter(["cancelled", "done"])
    locks = iter(["done", "cancelled"])

    def unlock():
        outcome = next(unlocks)
        if outcome == "done":
            state["unlocked"] = True
        return outcome

    def lock():
        outcome = next(locks)
        if outcome == "done":
            state["unlocked"] = False
        return outcome

    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(KYIV), warmest=lambda: state["warmest"], display_name=lambda name: "Laptop",
                            unlock_warmer=unlock, lock_warmer=lock, warmer_unlocked=lambda: state["unlocked"])
    row, button = window._unlock_row, window.unlock_warmer

    def text():
        return row.description.text()

    window._update_windows_limit()
    assert not row.isHidden() and button.text() == "Unlock…"  # shown even with no limit in the way
    assert text().startswith("Locked (Windows' default)")
    window.night_temperature.setValue(2700)
    state["warmest"] = {r"\.\DISPLAY1": 3300}
    window._update_windows_limit()
    assert text().startswith("Locked: Windows holds night light back (Laptop)")
    button.click()  # the prompt is declined
    assert text().startswith("Nothing was changed") and button.text() == "Unlock…"
    button.click()  # approved, but Windows still refuses until signing in again
    assert text().startswith("Unlocked, but not in effect yet") and button.text() == "Lock again…"
    state["warmest"] = {}  # after signing in again: no limit
    window._update_windows_limit()
    assert text().startswith("Unlocked: night light can go as warm as you set it") and not row.isHidden()
    button.click()  # lock again, approved
    assert text().startswith("Locked again: Windows puts its limit back after you sign out") and button.isHidden()
    state["warmest"] = {r"\.\DISPLAY1": 3300}  # signed in again: Windows limits again
    window._locked_again = False
    window._update_windows_limit()
    assert text().startswith("Locked: Windows holds night light back") and button.text() == "Unlock…"
    state["unlocked"] = True  # unlocked elsewhere (f.lux, LightBulb): shown as it is
    window._update_windows_limit()
    assert button.text() == "Lock again…"
    button.click()  # locking again declined
    assert text().startswith("Nothing was changed") and button.text() == "Lock again…"
    controller.shutdown()


def test_without_unlocking_there_is_no_row(window):
    """Not on Windows (nothing to unlock there): no row."""
    window._warmest = lambda: {r"\.\DISPLAY1": 3300}
    window.night_temperature.setValue(2700)
    window._update_windows_limit()
    assert window._unlock_row.isHidden()


class TimesGamma(FakeGamma):
    """Records each temperature shown."""

    def __init__(self):
        self.shown = []

    def apply(self, kelvin):
        self.shown.append(kelvin)


def day_preview_window(monkeypatch, config=None):
    from nightlight.ui import settings_window as module

    monkeypatch.setattr(module, "DAY_PREVIEW_TICK_MS", 1)
    monkeypatch.setattr(module, "DAY_PREVIEW_STEP", timedelta(minutes=30))
    gamma = TimesGamma()
    times = config or NightLightConfig(enabled=True, mode=Mode.TIMES, night_start="20:00", day_start="06:00",
                                       night_temperature=3000, transition_minutes=30)
    controller = NightLightController(gamma, times, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    window = SettingsWindow(controller, AppConfig(times))
    window._day_timer.setInterval(1)
    return window, controller, gamma


def test_the_24_hour_preview_plays_the_day_then_returns_to_now(monkeypatch):
    from PySide6.QtTest import QTest

    window, controller, _gamma = day_preview_window(monkeypatch)
    asked = []
    preview = controller.preview
    monkeypatch.setattr(controller, "preview", lambda kelvin: asked.append(kelvin) or preview(kelvin))
    window.show()
    window.preview_day.click()
    assert window.preview_day.text() == "Stop" and window._preview_notice.isVisible()
    QTest.qWait(60)  # 6 minutes... in tests: 48 half-hour steps
    for _ in range(100):
        if not window._day_timer.isActive():
            break
        QTest.qWait(10)
    assert not window._day_timer.isActive() and window.preview_day.text() == "Preview"
    assert not window._preview_notice.isVisible() and controller.target_temperature == 6500  # noon: day again
    assert min(k for k in asked if k is not None) == 3000 and asked[-1] is None  # the night shown, then back
    controller.shutdown()


def test_the_24_hour_preview_shows_unapplied_settings_and_stops_with_a_slider(monkeypatch):
    window, controller, _gamma = day_preview_window(monkeypatch)
    window.show()
    window.night_temperature.setValue(2500)  # not applied yet
    window._toggle_day_preview()
    window._day_timer.stop()  # step by hand
    window._day_at = datetime(2026, 6, 15, 23, 30, tzinfo=UTC)
    window._day_timer.start()
    window._day_preview_step()
    assert controller.target_temperature == 2500
    assert window._preview_notice.hint.text().startswith("Today 00:00") is False  # 23:30 + 30 min: tomorrow
    assert window._preview_notice.hint.text().startswith("Tomorrow 00:00")
    window.night_temperature.slider.sliderPressed.emit()  # holding a slider takes over
    assert not window._day_timer.isActive()
    window.night_temperature.slider.sliderReleased.emit()
    window.close()
    controller.shutdown()


def test_no_24_hour_preview_for_a_day_that_doesnt_change(monkeypatch):
    window, controller, _gamma = day_preview_window(monkeypatch, NightLightConfig(enabled=True, mode=Mode.ALWAYS))
    assert window._day_row.isHidden()
    controller.shutdown()


def test_closing_with_unsaved_changes_asks_to_apply_or_discard(window, monkeypatch):
    """Closing with unsaved changes asked nothing and kept them for the next
    opening. Now the window asks: Apply, Discard, or Cancel (keep editing)."""
    monkeypatch.setattr(window, "_is_users_close", lambda event: True)  # the title bar's X, Alt+F4
    window.show()
    window.night_temperature.setValue(3000)
    window.close()
    box = window._close_box
    assert window.isVisible() and box is not None and "Night Light" in box.message.text()
    box.cancel.click()  # keep editing
    assert window.isVisible() and window.night_temperature.value() == 3000
    window.close()
    window._close_discard.click()
    assert not window.isVisible() and window.current_config() == window._saved  # opened again: as saved
    window.show()
    window.night_temperature.setValue(3100)
    applied = []
    window.applied.connect(applied.append)
    window.close()
    window._close_apply.click()
    assert not window.isVisible() and applied and applied[-1].night_light.night_temperature == 3100


def test_closing_without_changes_asks_nothing(window, monkeypatch):
    monkeypatch.setattr(window, "_is_users_close", lambda event: True)
    window.show()
    window.close()
    assert not window.isVisible() and window._close_box is None


def test_quitting_the_app_is_never_held_up_by_unsaved_changes(window):
    """Qt asks every window to close when the app quits, and a window that
    refuses cancels the quit (tray Quit, the installer's --quit, signing out).
    That close isn't the user's: unsaved changes are dropped, nothing asked."""
    window.show()
    window.night_temperature.setValue(3000)
    window.close()  # as quitting closes it: not spontaneous
    assert not window.isVisible() and window._close_box is None
    assert window.current_config() == window._saved


def test_the_note_on_windows_screen_timeout_says_who_dims_first():
    from nightlight.ui.settings_window import windows_timeout_note

    assert windows_timeout_note(None, None, 5) == ""  # Windows never dims or turns it off: nothing to say
    note = windows_timeout_note(885, 900, 5)  # the test laptop on mains
    assert note.startswith("Windows dims the screen after 14 min 45 s. Winlight dims it first")
    assert "wakes at its usual brightness" in note and "changed or turned off" in note
    first = windows_timeout_note(None, 300, 5)  # Windows at 5 min, Winlight at 5: Windows first
    assert first.startswith("Windows turns the screen off after 5 min, before Winlight would dim it at 5 min")
    assert "Choose a shorter time above, or a longer screen timeout in Windows" in first


def test_windows_screen_timeout_row_shows_while_dimming_is_on_and_reads_windows_afresh():
    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    windows = {"now": (None, 900, 60)}
    window = SettingsWindow(controller, AppConfig(KYIV), screen_timeouts=lambda: windows["now"])
    row = window._windows_timeout_row
    assert row.isHidden()  # idle dimming is off by default
    window.idle_dim.setChecked(True)
    assert not row.isHidden() and "after 15 min" in row.description.text()
    window.idle_minutes.setValue(15)  # at Windows' own time: Windows first
    assert "so Winlight doesn't dim it" in row.description.text()
    windows["now"] = (None, None, 60)  # Windows' timeout turned off meanwhile
    window.show()
    assert row.isHidden()
    without = SettingsWindow(controller, AppConfig(KYIV))  # no reading (not Windows): no row
    without.idle_dim.setChecked(True)
    assert without._windows_timeout_row.isHidden()
    window.close()
    controller.shutdown()


def test_following_the_laptop_keys_is_greyed_out_without_a_laptop_screen():
    """A tester on a desktop turned it on, and nothing could happen."""
    from PySide6.QtCore import QObject, Signal

    from nightlight.hardware.brightness import MonitorInfo

    class Monitors(QObject):
        monitorsChanged = Signal(list)
        monitors = [MonitorInfo(0, "LS27D40xG", True, key="SAM770D:1"), MonitorInfo(1, "LS27D40xG", True, key="SAM770D:2")]

    controller = NightLightController(FakeGamma(), KYIV, lambda: datetime(2026, 6, 15, 12, tzinfo=UTC))
    monitors = Monitors()
    window = SettingsWindow(controller, AppConfig(KYIV, GeneralConfig(follow_laptop_brightness=True)), monitors=monitors)
    assert not window.follow_laptop.isEnabled()
    assert "built-in display" in window.follow_laptop_row.description.text()
    toggle = window.follow_laptop.focusProxy() or window.follow_laptop
    assert toggle.accessibleDescription() == window.follow_laptop_row.description.text()  # a screen reader says why
    assert window.current_config().general.follow_laptop_brightness  # the setting itself is kept
    # A laptop's screen appears (the lid opened): it can be turned on.
    monitors.monitors = [*Monitors.monitors, MonitorInfo(2, "Built-in display", True, key="BOE0812", internal=True)]
    monitors.monitorsChanged.emit(monitors.monitors)
    assert window.follow_laptop.isEnabled()
    assert window.follow_laptop_row.description.text() == "External displays match the built-in display when its brightness changes"
    # Before the first detection nothing is known: left as it is.
    monitors.monitors = []
    monitors.monitorsChanged.emit([])
    assert window.follow_laptop.isEnabled()
    controller.shutdown()
