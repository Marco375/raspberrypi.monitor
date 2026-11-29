import datetime as dt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from collector import config, restart, units

JHB = ZoneInfo("Africa/Johannesburg")
TIMER_ENV = {"TRIGGER_UNIT": "pi-monitor-restart.timer", "TRIGGER_TIMER_REALTIME_USEC": "1"}


def ts(y, mo, d, h, mi, s=0):
    return int(dt.datetime(y, mo, d, h, mi, s, tzinfo=JHB).timestamp())


# 30 Nov 2026 is a Monday.
DUE = ts(2026, 11, 30, 1, 0)


class Clock:
    def __init__(self, t):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def running_until(clock, end_ts, units=("pi-monitor-speedtest.service",)):
    return lambda: list(units) if clock.t < end_ts else []


# ---- the units follow the settings ----

def test_restart_units_follow_settings(settings):
    u = units.render(settings, app_dir="/home/pi/dev/pi-monitor/production")
    timer, service = u["pi-monitor-restart.timer"], u["pi-monitor-restart.service"]
    assert "OnCalendar=Mon *-*-* 01:00:00 Africa/Johannesburg" in timer
    assert "Persistent=false" in timer and "WantedBy=timers.target" in timer
    assert "/home/pi/dev/pi-monitor/production/.venv/bin/python -m collector restart" in service
    assert "TimeoutStartSec=30min" in service and "Type=oneshot" in service
    # the restart uses sudo, which NoNewPrivileges would block
    assert "NoNewPrivileges=yes" not in service

    settings["schedule"].update(restart_day="Sat", restart_time="03:30", restart_wait_minutes=45)
    u = units.render(settings)
    assert "OnCalendar=Sat *-*-* 03:30:00 Africa/Johannesburg" in u["pi-monitor-restart.timer"]
    assert "TimeoutStartSec=55min" in u["pi-monitor-restart.service"]


def test_all_timers_use_the_time_zone_and_skip_missed_runs(settings):
    u = units.render(settings)
    for name in ("pi-monitor-ping.timer", "pi-monitor-speedtest.timer", "pi-monitor-restart.timer"):
        assert "Africa/Johannesburg" in u[name] and "Persistent=false" in u[name]


@pytest.mark.parametrize("key,value", [("restart_day", "Monday"), ("restart_time", "1:00"),
                                       ("restart_time", "25:00"), ("timezone", "Mars/Olympus"),
                                       ("restart_wait_minutes", 0)])
def test_bad_restart_settings_are_refused(settings, key, value):
    settings["schedule"][key] = value
    with pytest.raises(config.SettingsError):
        config.validate(settings)


def test_last_due():
    assert restart.last_due(DUE, "Mon", "01:00", "Africa/Johannesburg") == DUE
    assert restart.last_due(DUE + 3600, "Mon", "01:00", "Africa/Johannesburg") == DUE
    # just before 01:00 on Monday, the last due time was the Monday before
    assert restart.last_due(DUE - 60, "Mon", "01:00", "Africa/Johannesburg") == DUE - 7 * 86400
    # on the Friday, it's last Monday
    assert restart.last_due(ts(2026, 11, 27, 20, 0), "Mon", "01:00", "Africa/Johannesburg") == ts(2026, 11, 23, 1, 0)


# ---- waiting for running tests ----

def test_restart_waits_for_running_speed_test(settings, database):
    clock = Clock(DUE)
    reboots = []
    rid = restart.run_restart(settings, database, environ=TIMER_ENV,
                              units_fn=running_until(clock, DUE + 7 * 60),
                              reboot_fn=lambda: reboots.append(clock.t), sleep=clock.sleep, now=clock.now,
                              log=lambda m: None)
    row = database.execute("SELECT * FROM restarts WHERE id=?", (rid,)).fetchone()
    assert reboots and reboots[0] >= DUE + 7 * 60          # restarted only once the test ended
    assert reboots[0] < DUE + 7 * 60 + restart.POLL_SECONDS + 1
    assert row["status"] == "restarted" and row["trigger"] == "timer" and row["gave_up"] == 0
    assert row["due_ts"] == DUE and row["started_ts"] == DUE
    assert row["waited_for"] == "pi-monitor-speedtest.service"
    assert 7 * 60 <= row["waited_seconds"] <= 7 * 60 + restart.POLL_SECONDS
    assert row["restart_ts"] == reboots[0]


def test_restart_waits_for_ping_then_speed_test(settings, database):
    clock = Clock(DUE)
    seq = lambda: (["pi-monitor-ping.service"] if clock.t < DUE + 40 else
                   ["pi-monitor-speedtest.service"] if clock.t < DUE + 300 else [])
    restart.run_restart(settings, database, environ=TIMER_ENV, units_fn=seq, reboot_fn=lambda: None,
                        sleep=clock.sleep, now=clock.now, log=lambda m: None)
    row = database.execute("SELECT * FROM restarts").fetchone()
    assert row["waited_for"] == "pi-monitor-ping.service, pi-monitor-speedtest.service"


def test_restart_gives_up_waiting_after_20_minutes(settings, database):
    assert settings["schedule"]["restart_wait_minutes"] == 20
    clock = Clock(DUE)
    reboots = []
    restart.run_restart(settings, database, environ=TIMER_ENV,
                        units_fn=running_until(clock, DUE + 3 * 3600),     # never finishes in time
                        reboot_fn=lambda: reboots.append(clock.t), sleep=clock.sleep, now=clock.now,
                        log=lambda m: None)
    row = database.execute("SELECT * FROM restarts").fetchone()
    assert len(reboots) == 1
    assert 20 * 60 <= reboots[0] - DUE < 20 * 60 + restart.POLL_SECONDS + 1
    assert row["gave_up"] == 1 and row["status"] == "restarted"


def test_restart_straight_away_when_nothing_runs(settings, database):
    clock = Clock(DUE)
    reboots = []
    restart.run_restart(settings, database, environ=TIMER_ENV, units_fn=lambda: [],
                        reboot_fn=lambda: reboots.append(clock.t), sleep=clock.sleep, now=clock.now,
                        log=lambda m: None)
    assert reboots == [DUE + restart.SETTLE_SECONDS]
    row = database.execute("SELECT * FROM restarts").fetchone()
    assert row["waited_for"] is None and row["waited_seconds"] == restart.SETTLE_SECONDS


# ---- no late restart ----

def test_no_late_restart_after_the_pi_was_off(settings, database):
    # The Pi was off at 01:00 and came back at 09:30; if the timer somehow ran then, don't restart.
    clock = Clock(DUE + 8 * 3600 + 1800)
    reboots = []
    restart.run_restart(settings, database, environ=TIMER_ENV, units_fn=lambda: [],
                        reboot_fn=lambda: reboots.append(clock.t), sleep=clock.sleep, now=clock.now,
                        log=lambda m: None)
    row = database.execute("SELECT * FROM restarts").fetchone()
    assert reboots == []
    assert row["status"] == "skipped" and row["note"] == restart.SKIPPED_LATE and row["due_ts"] == DUE


def test_run_by_hand_restarts_at_any_time(settings, database):
    clock = Clock(ts(2026, 11, 27, 20, 30))
    reboots = []
    restart.run_restart(settings, database, environ={}, units_fn=lambda: [],
                        reboot_fn=lambda: reboots.append(clock.t), sleep=clock.sleep, now=clock.now,
                        log=lambda m: None)
    row = database.execute("SELECT * FROM restarts").fetchone()
    assert len(reboots) == 1 and row["trigger"] == "manual" and row["due_ts"] is None


# ---- other pieces ----

def test_running_units_reads_systemd():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(stdout="inactive\nactivating\n", returncode=0)

    assert restart.running_units(run=run) == ["pi-monitor-speedtest.service"]
    assert calls[0][:4] == ["systemctl", "show", "-P", "ActiveState"]


def test_boot_time_is_noted_after_a_restart(settings, database, tmp_path):
    stat = tmp_path / "stat"
    stat.write_text("cpu  1 2 3\nbtime 1800000100\nprocesses 5\n")
    assert restart.boot_time(stat) == 1800000100
    restart.run_restart(settings, database, environ={}, units_fn=lambda: [], reboot_fn=lambda: None,
                        sleep=lambda s: None, now=lambda: 1800000000, log=lambda m: None)
    assert restart.record_boot(database, 1800000100) is not None
    assert database.execute("SELECT boot_ts FROM restarts").fetchone()[0] == 1800000100
    assert restart.record_boot(database, 1800000100) is None        # only once
