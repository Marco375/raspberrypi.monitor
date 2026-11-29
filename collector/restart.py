"""The weekly restart: wait for any running ping round or speed test, then restart the Pi.

Run by pi-monitor-restart.service, which pi-monitor-restart.timer starts at the day and time
in [schedule]. The timer has Persistent=false, so if the Pi is off at that time the
restart is not made up later. As a second guard, a run started by the timer more than
LATE_LIMIT_SECONDS after the scheduled time is logged and skipped.
"""

import datetime as dt
import os
import subprocess
import time
from zoneinfo import ZoneInfo

from . import config, db as dbmod

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# Units whose runs the restart waits for. A speed test's service stays "activating"
# for the whole run, busy-check retries included.
WATCHED = ("pi-monitor-ping.service", "pi-monitor-speedtest.service")
LATE_LIMIT_SECONDS = 10 * 60
# A short pause before the first look, so a ping round that the timers start at the
# same minute has had time to show up as running.
SETTLE_SECONDS = 10
POLL_SECONDS = 5
SKIPPED_LATE = "skipped – started too late (the Pi was probably off at the scheduled time)"


def parse_time(text):
    h, m = text.split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(text)
    return h, m


def on_calendar(day, time_text, tz):
    h, m = parse_time(time_text)
    return f"{day} *-*-* {h:02d}:{m:02d}:00 {tz}"


def last_due(now_ts, day, time_text, tz):
    """The most recent scheduled restart time at or before now_ts (Unix time)."""
    zone = ZoneInfo(tz)
    h, m = parse_time(time_text)
    now = dt.datetime.fromtimestamp(now_ts, zone)
    back = (now.weekday() - DAYS.index(day)) % 7
    d = (now - dt.timedelta(days=back)).date()
    due = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=zone)
    if due.timestamp() > now_ts:
        d = d - dt.timedelta(days=7)
        due = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=zone)
    return int(due.timestamp())


def running_units(run=subprocess.run):
    """The watched units that are running now."""
    p = run(["systemctl", "show", "-P", "ActiveState", *WATCHED], capture_output=True, text=True)
    states = p.stdout.split()
    return [u for u, s in zip(WATCHED, states) if s in ("activating", "deactivating", "reloading")]


def wait_for_idle(max_seconds, units_fn=running_units, sleep=time.sleep, now=time.time, log=print):
    """Waits until none of the watched units is running, for up to max_seconds.
    Returns (waited seconds, units seen running, gave_up)."""
    start = now()
    seen = []
    sleep(SETTLE_SECONDS)
    while True:
        busy = units_fn()
        for u in busy:
            if u not in seen:
                seen.append(u)
                log(f"waiting for {u} to finish")
        if not busy:
            return int(now() - start), seen, False
        if now() - start >= max_seconds:
            log(f"still running after {max_seconds // 60} minutes: {', '.join(busy)}; restarting anyway")
            return int(now() - start), seen, True
        sleep(POLL_SECONDS)


def reboot(run=subprocess.run):
    # The service runs as the app's user, who may run sudo without a password.
    run(["sudo", "-n", "/usr/bin/systemctl", "reboot"], check=True)


def run_restart(settings, database, environ=None, units_fn=running_units, reboot_fn=reboot,
                sleep=time.sleep, now=time.time, log=print):
    """One weekly restart. Returns the restarts row id."""
    environ = os.environ if environ is None else environ
    sch = settings["schedule"]
    started = int(now())
    due = last_due(started, sch["restart_day"], sch["restart_time"], sch["timezone"])
    by_timer = bool(environ.get("TRIGGER_TIMER_REALTIME_USEC"))
    row = {"due_ts": due if by_timer else None, "started_ts": started, "trigger": "timer" if by_timer else "manual"}

    if by_timer and started - due > LATE_LIMIT_SECONDS:
        row.update(status="skipped", note=SKIPPED_LATE, waited_seconds=0)
        rid = dbmod.insert(database, "restarts", row)
        log(f"restart {SKIPPED_LATE}: due {due}, started {started}")
        return rid

    waited, seen, gave_up = wait_for_idle(int(sch["restart_wait_minutes"]) * 60, units_fn=units_fn,
                                          sleep=sleep, now=now, log=log)
    row.update(waited_seconds=waited, waited_for=", ".join(seen) or None, gave_up=int(gave_up),
               restart_ts=int(now()), status="restarted")
    rid = dbmod.insert(database, "restarts", row)
    log(f"restarting now (waited {waited} s{' for ' + row['waited_for'] if seen else ''}"
        f"{', gave up waiting' if gave_up else ''})")
    reboot_fn()
    return rid


def boot_time(path="/proc/stat"):
    with open(path) as f:
        for line in f:
            if line.startswith("btime "):
                return int(line.split()[1])
    return None


def record_boot(database, btime):
    """After a restart, notes when the Pi was back up. Called when the web page starts."""
    if btime is None:
        return None
    r = database.execute("SELECT id FROM restarts WHERE status='restarted' AND boot_ts IS NULL "
                         "AND restart_ts<=? ORDER BY id DESC LIMIT 1", (btime,)).fetchone()
    if r:
        dbmod.update(database, "restarts", r["id"], {"boot_ts": btime})
        return r["id"]
    return None


def main(settings):
    database = dbmod.connect(config.db_path(settings))
    return run_restart(settings, database)
