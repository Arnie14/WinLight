# SPDX-License-Identifier: GPL-3.0-only
import pytest
from PySide6.QtCore import QObject
from PySide6.QtTest import QTest

from nightlight.brightness.idle_dim import IdleDimmer
from nightlight.hardware.brightness import MonitorInfo

D1, D2, D3, D4, D5 = (rf"\\.\DISPLAY{n}" for n in range(1, 6))
DELL = MonitorInfo(0, "DELL", True, key="DEL41A2", display=D1)  # DDC/CI
PANEL = MonitorInfo(1, "Built-in", True, key="BOE0812", internal=True, minimum=1, display=D2)  # WMI
TV = MonitorInfo(2, "TV", True, key="SAM7136", control="software", minimum=20, display=D3)
HDR_SDR = MonitorInfo(3, "HDR TV", True, key="LGE0001", control="sdr", display=D4, hdr=True)
HDR_DDC = MonitorInfo(4, "HDR monitor", True, key="GSM0001", display=D5, hdr=True)
OLD = MonitorInfo(5, "Old", False, key="ACI0001", display=r"\\.\DISPLAY6")


class FakeMonitors(QObject):
    """MonitorManager as IdleDimmer uses it (by display key)."""

    def __init__(self):
        super().__init__()
        self.monitors = [DELL, PANEL, TV, HDR_SDR, HDR_DDC, OLD]
        self.brightness = {"DEL41A2": 70, "BOE0812": 60, "SAM7136": 100, "LGE0001": 50, "GSM0001": 80}
        self.sent = []
        self.sources = []

    def value(self, key):
        return self.brightness.get(key)

    def restore_brightness(self, key, value, fade=False, source="restore"):
        self.sent.append((key, value))
        self.sources.append(source)
        self.brightness[key] = value


class FakeScheduler:
    def __init__(self, sent):
        self.held = []
        self._sent = sent  # to see the order of calls

    def set_held(self, held):
        self.held.append(held)
        self._sent.append(("schedule held", held))


class FakeMemory:
    def __init__(self):
        self.held = []
        self.targets = {}

    def set_held(self, held):
        self.held.append(held)

    def target(self, monitor):
        return self.targets.get(monitor.key)


class FakeGamma:
    def __init__(self):
        self.idle = []  # every set_idle_dim call

    def set_idle_dim(self, levels):
        self.idle.append(dict(levels))


@pytest.fixture
def dimmer():
    state = {"idle": 0.0, "display_on": False, "hidden": frozenset()}
    monitors, memory, gamma = FakeMonitors(), FakeMemory(), FakeGamma()
    dimmer = IdleDimmer(monitors, memory, lambda: state["idle"], lambda: state["display_on"], lambda: state["hidden"], gamma)
    dimmer.configure(True, 5, 30)
    yield dimmer, monitors, memory, gamma, state
    dimmer.configure(False, 5, 30)


def settle():
    QTest.qWait(700)  # the software fade's steps


def test_each_kind_of_display_is_dimmed_the_safe_way(dimmer):
    dimmer, monitors, memory, gamma, state = dimmer
    state["idle"] = 4 * 60
    dimmer.check()
    assert monitors.sent == [] and gamma.idle == []  # not yet
    state["idle"] = 5 * 60
    dimmer.check()
    settle()
    # Laptop panel through WMI (saves power), the HDR display through its SDR level:
    assert monitors.sent == [("BOE0812", 30), ("LGE0001", 30)]
    assert monitors.sources == ["idle", "idle"]  # not remembered as the user's choice; skipped if in standby
    # DDC/CI monitor, TV and the display without control: in software, no DDC/CI writes;
    # the HDR monitor controlled over DDC/CI is left alone (gamma does nothing in HDR).
    assert gamma.idle[-1] == {D1: 30, D3: 30, r"\\.\DISPLAY6": 30}
    assert len(gamma.idle) > 3  # faded, not jumped
    assert dimmer.dimmed and memory.held == [True]


def test_input_brings_everything_back(dimmer):
    dimmer, monitors, memory, gamma, state = dimmer
    state["idle"] = 600
    dimmer.check()
    settle()
    monitors.sent.clear()
    state["idle"] = 0.2  # a key was pressed
    dimmer.check()
    settle()
    assert monitors.sent == [("BOE0812", 60), ("LGE0001", 50)]
    assert gamma.idle[-1] == {}  # the software layer is gone
    assert not dimmer.dimmed and memory.held == [True, False]


def test_never_brightens(dimmer):
    dimmer, monitors, _, _, state = dimmer
    monitors.brightness["BOE0812"] = 10  # the laptop panel is already darker than 30%
    state["idle"] = 600
    dimmer.check()
    assert ("BOE0812", 30) not in monitors.sent


def test_coming_back_follows_the_schedule_that_moved_on_meanwhile(dimmer):
    dimmer, monitors, memory, _, state = dimmer
    state["idle"] = 600
    dimmer.check()
    memory.targets = {"BOE0812": 40}  # a schedule step passed while away
    state["idle"] = 0
    dimmer.check()
    assert ("BOE0812", 40) in monitors.sent


def test_not_while_something_keeps_the_display_on(dimmer):
    dimmer, monitors, _, gamma, state = dimmer
    state["idle"], state["display_on"] = 3600, True  # a video, a fullscreen game, a presentation
    dimmer.check()
    assert monitors.sent == [] and gamma.idle == [] and not dimmer.dimmed


def test_held_off_says_why_once_each_time_away(dimmer, caplog):
    """A tester's log showed no dimming and no reason for it."""
    import logging

    dimmer, _, _, _, state = dimmer
    state["idle"], state["display_on"] = 6 * 60, "an app keeps the screen on (a video, a call or a presentation)"
    with caplog.at_level(logging.INFO, logger="nightlight.brightness.idle_dim"):
        dimmer.check()
        dimmer.check()
        state["idle"] = 1  # back
        dimmer.check()
        state["idle"] = 7 * 60
        dimmer.check()
    held = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Not dimming")]
    assert held == [
        "Not dimming after 6 min without input: an app keeps the screen on (a video, a call or a presentation)",
        "Not dimming after 7 min without input: an app keeps the screen on (a video, a call or a presentation)",
    ]
    assert not dimmer.dimmed


def test_hidden_displays_are_left_alone(dimmer):
    dimmer, monitors, _, gamma, state = dimmer
    state["idle"], state["hidden"] = 600, frozenset({"DEL41A2", "BOE0812"})
    dimmer.check()
    settle()
    assert monitors.sent == [("LGE0001", 30)]
    assert D1 not in gamma.idle[-1]


def test_quitting_while_dimmed_undoes_it_at_once(dimmer):
    dimmer, monitors, _, gamma, state = dimmer
    state["idle"] = 600
    dimmer.check()
    monitors.sent.clear()
    dimmer.release()
    assert monitors.sent == [("BOE0812", 60), ("LGE0001", 50)] and gamma.idle[-1] == {}
    assert not dimmer._fade_timer.isActive()


def test_off_by_default_does_nothing():
    dimmer = IdleDimmer(FakeMonitors(), FakeMemory(), lambda: 3600, lambda: False)
    assert not dimmer._timer.isActive()


def test_without_a_gamma_backend_only_the_safe_hardware_paths_dim():
    monitors = FakeMonitors()
    dimmer = IdleDimmer(monitors, FakeMemory(), lambda: 3600, lambda: False)
    dimmer.configure(True, 5, 30)
    dimmer.check()
    assert monitors.sent == [("BOE0812", 30), ("LGE0001", 30)]  # never DDC/CI, even without software dimming
    dimmer.configure(False, 5, 30)


def test_the_brightness_schedule_is_held_while_dimmed_and_goes_after_the_restores():
    state = {"idle": 600}
    monitors, memory = FakeMonitors(), FakeMemory()
    scheduler = FakeScheduler(monitors.sent)
    dimmer = IdleDimmer(monitors, memory, lambda: state["idle"], lambda: False, frozenset, FakeGamma(), scheduler=scheduler)
    dimmer.configure(True, 5, 30)
    dimmer.check()
    assert scheduler.held == [True]
    monitors.sent.clear()
    state["idle"] = 0
    dimmer.check()
    # Restores first, then the schedule may replace them (a point that began while away).
    assert monitors.sent == [("BOE0812", 60), ("LGE0001", 50), ("schedule held", False)]
    assert monitors.sources[-2:] == ["restore", "restore"]
    dimmer.configure(False, 5, 30)


def test_turning_it_off_while_dimmed_brings_the_displays_back(dimmer):
    dimmer, monitors, memory, gamma, state = dimmer
    state["idle"] = 600
    dimmer.check()
    settle()
    monitors.sent.clear()
    dimmer.configure(False, 5, 30)
    settle()
    assert monitors.sent == [("BOE0812", 60), ("LGE0001", 50)] and gamma.idle[-1] == {} and memory.held[-1] is False


def test_releasing_stops_watching_for_good(dimmer):
    """Quitting woke the displays and wake() started the idle check again;
    while signing out the event loop runs on, so it could dim them anew."""
    dimmer, monitors, memory, gamma, state = dimmer
    state["idle"] = 5 * 60
    dimmer.check()
    settle()
    dimmer.release()
    assert not dimmer.dimmed and not dimmer._timer.isActive()
    sent = list(monitors.sent)
    state["idle"] = 60 * 60
    dimmer.check()
    assert monitors.sent == sent  # nothing dims after quitting


# --- Windows' own screen timeout ---------------------------------------------------------------


def with_windows(dim, off):
    """A dimmer (5 min, to 30%) beside Windows' power plan: it dims the screen
    after `dim` seconds and turns it off after `off` (None: never)."""
    from nightlight.brightness import idle_dim

    state = {"idle": 0.0}
    monitors, memory, gamma = FakeMonitors(), FakeMemory(), FakeGamma()
    dimmer = IdleDimmer(monitors, memory, lambda: state["idle"], lambda: False, frozenset, gamma,
                        windows_timeouts=lambda: (dim, off, None))
    dimmer.configure(True, 5, 30)
    return dimmer, monitors, state, idle_dim.WINDOWS_LEAD_S


def test_dimming_is_undone_before_windows_turns_the_screen_off():
    """A tester saw it: Windows turned the screen off with Winlight's dimming
    on, brought it back at the dimmed level, and the laptop panel stayed dim
    for seconds after waking (nothing reaches a display until it is detected
    again). Undone just before, the screen goes dark, and comes back, at its
    usual level; and it isn't dimmed again until there is input."""
    dimmer, monitors, state, lead = with_windows(None, 900)
    state["idle"] = 300
    dimmer.check()
    assert dimmer.dimmed and monitors.brightness["BOE0812"] == 30
    state["idle"] = 900 - lead - 1
    dimmer.check()
    assert dimmer.dimmed  # not yet
    state["idle"] = 900 - lead
    dimmer.check()
    assert not dimmer.dimmed and monitors.brightness["BOE0812"] == 60  # back before Windows turns it off
    state["idle"] = 905
    dimmer.check()
    assert not dimmer.dimmed  # still away: not dimmed again over Windows' timeout
    state["idle"] = 2  # back
    dimmer.check()
    state["idle"] = 300
    dimmer.check()
    assert dimmer.dimmed  # and the next time away, dimmed as usual
    dimmer.configure(False, 5, 30)


def test_windows_dimming_first_counts_too():
    """A laptop's power plan dims the screen 15 s before turning it off (885
    and 900 s on the test laptop): the earlier of the two is what counts."""
    dimmer, monitors, state, lead = with_windows(885, 900)
    state["idle"] = 300
    dimmer.check()
    state["idle"] = 885 - lead
    dimmer.check()
    assert not dimmer.dimmed
    dimmer.configure(False, 5, 30)


@pytest.mark.parametrize(("dim", "off"), [(None, 300), (None, 240), (None, 300 + 7), (290, None)])
def test_where_windows_gets_there_first_winlight_doesnt_dim(dim, off):
    """Dimming at 5 min a screen Windows dims or turns off at 5 min (or a few
    seconds later) would only be undone at once."""
    dimmer, monitors, state, _lead = with_windows(dim, off)
    for state["idle"] in (300, 310, 400):
        dimmer.check()
    assert not dimmer.dimmed and monitors.sent == []
    dimmer.configure(False, 5, 30)


def test_with_no_windows_timeout_dimming_lasts_until_input():
    dimmer, monitors, state, _lead = with_windows(None, None)
    for state["idle"] in (300, 3600, 36000):
        dimmer.check()
    assert dimmer.dimmed
    state["idle"] = 1
    dimmer.check()
    assert not dimmer.dimmed
    dimmer.configure(False, 5, 30)


def test_windows_timeouts_that_cant_be_read_change_nothing():
    from nightlight.brightness.idle_dim import IdleDimmer

    def broken():
        raise OSError("powrprof")

    state = {"idle": 300.0}
    monitors, memory, gamma = FakeMonitors(), FakeMemory(), FakeGamma()
    dimmer = IdleDimmer(monitors, memory, lambda: state["idle"], lambda: False, frozenset, gamma, windows_timeouts=broken)
    dimmer.configure(True, 5, 30)
    dimmer.check()
    assert dimmer.dimmed
    dimmer.configure(False, 5, 30)


# --- The lock screen's own timeout ---------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def locked_dimmer(lock_off=60, off=None):
    """A dimmer (5 min, to 30%); Windows turns the screen off `lock_off` s
    after locking (Windows' default: 60), and after `off` unlocked."""
    state, clock = {"idle": 0.0}, Clock()
    monitors, memory, gamma = FakeMonitors(), FakeMemory(), FakeGamma()
    dimmer = IdleDimmer(monitors, memory, lambda: state["idle"], lambda: False, frozenset, gamma,
                        windows_timeouts=lambda: (None, off, lock_off), clock=clock)
    dimmer.configure(True, 5, 30)
    return dimmer, state, clock


def wait(state, clock, seconds):
    state["idle"] += seconds
    clock.now += seconds


def test_on_the_lock_screen_dimming_is_undone_before_windows_turns_the_screen_off():
    """Locked, Windows turns the screen off a minute later (by default), not at
    the power plan's time: the dimming is undone before that too."""
    dimmer, state, clock = locked_dimmer()
    state["idle"] = 300
    dimmer.check()
    assert dimmer.dimmed
    dimmer.on_locked()
    wait(state, clock, 50)
    dimmer.check()
    assert dimmer.dimmed  # 10 s left
    wait(state, clock, 3)
    dimmer.check()
    assert not dimmer.dimmed  # 7 s left: back before the lock screen turns the screen off
    dimmer.on_locked()  # Windows reports the lock again: still counted from the first
    wait(state, clock, 60)
    dimmer.check()
    assert not dimmer.dimmed  # and not dimmed again until input
    dimmer.configure(False, 5, 30)


def test_locked_just_before_the_dimming_time_it_isnt_dimmed():
    """Locked 4 min 30 s into idle: the lock screen turns the screen off 30 s
    after the dimming would begin, too soon to be worth it."""
    dimmer, state, clock = locked_dimmer()
    state["idle"] = 270
    dimmer.on_locked()
    wait(state, clock, 30)
    dimmer.check()
    assert not dimmer.dimmed
    dimmer.configure(False, 5, 30)


def test_unlocked_the_lock_screens_timeout_no_longer_counts():
    dimmer, state, clock = locked_dimmer()
    dimmer.on_locked()
    wait(state, clock, 10)
    dimmer.on_unlocked()
    state["idle"] = 300
    dimmer.check()
    wait(state, clock, 3600)
    dimmer.check()
    assert dimmer.dimmed  # no screen timeout in the plan, not locked: dimmed until input
    dimmer.configure(False, 5, 30)
