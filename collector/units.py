"""Writes the systemd units (timers for pings, speed tests, system readings, the daily
updates count, the hourly archive, the weekly restart and the hourly sync check, and a service for
the web page) from the [schedule] section of the settings.

Production gets all of them, run from ~/dev/pi-monitor/production. Dev gets only its web page
(pi-monitor-dev-web.service): no pings, speed tests, readings or restarts."""

import getpass
from pathlib import Path

from . import config, restart


def on_calendar_ping(every_minutes, tz):
    return f"*-*-* *:00/{every_minutes}:00 {tz}"


def on_calendar_speedtest(every_hours, minute, tz):
    return f"*-*-* 00/{every_hours}:{minute:02d}:00 {tz}"


def on_calendar_system(every_seconds, second, tz):
    if every_seconds == 60:
        return f"*-*-* *:*:{second:02d} {tz}"
    return f"*-*-* *:*:{second:02d}/{every_seconds} {tz}"


def every_text(seconds):
    return "every minute" if seconds == 60 else f"every {seconds} seconds"


def render(settings, app_dir=None, user=None, settings_path=None):
    app_dir = Path(app_dir or config.APP_DIR).as_posix()
    user = user or getpass.getuser()
    py = f"{app_dir}/.venv/bin/python"
    sch = settings["schedule"]
    tz = sch["timezone"]
    env = f"Environment=PIMON_SETTINGS={Path(settings_path).as_posix()}\n" if settings_path else ""
    common = f"""User={user}
Group={user}
WorkingDirectory={app_dir}
Environment=PYTHONUNBUFFERED=1
{env}"""
    if config.environment(settings) == "dev":
        return {"pi-monitor-dev-web.service": f"""[Unit]
Description=Pi monitor DEV site on port {settings['web']['port']} (home network only)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
{common}NoNewPrivileges=yes
ExecStart={py} -m web
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""}
    # CAP_NET_RAW lets the app choose the connection (Wi-Fi or cable) for each
    # measurement (SO_BINDTODEVICE), without running as root.
    caps = "AmbientCapabilities=CAP_NET_RAW\nCapabilityBoundingSet=CAP_NET_RAW\nNoNewPrivileges=yes\n"
    return {
        "pi-monitor-ping.service": f"""[Unit]
Description=Pi monitor: one round of pings
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
{common}{caps}ExecStart={py} -m collector ping
TimeoutStartSec=10min
""",
        "pi-monitor-ping.timer": f"""[Unit]
Description=Pi monitor: pings every {"minute" if sch['ping_every_minutes'] == 1 else f"{sch['ping_every_minutes']} minutes"}

[Timer]
OnCalendar={on_calendar_ping(sch['ping_every_minutes'], tz)}
AccuracySec=1s
# Missed runs (Pi off at the time) are not made up after start-up.
Persistent=false

[Install]
WantedBy=timers.target
""",
        "pi-monitor-speedtest.service": f"""[Unit]
Description=Pi monitor: busy check and speed test
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
{common}{caps}ExecStart={py} -m collector speedtest
# Allows for an hour of busy-check retries on each connection.
TimeoutStartSec=3h
""",
        "pi-monitor-speedtest.timer": f"""[Unit]
Description=Pi monitor: speed test every {sch['speedtest_every_hours']} hours

[Timer]
OnCalendar={on_calendar_speedtest(sch['speedtest_every_hours'], sch['speedtest_minute'], tz)}
AccuracySec=1s
# Missed runs (Pi off at the time) are not made up after start-up.
Persistent=false

[Install]
WantedBy=timers.target
""",
        "pi-monitor-restart.service": f"""[Unit]
Description=Pi monitor: weekly restart (waits for running pings and speed tests)

[Service]
Type=oneshot
{common}# No NoNewPrivileges here: the restart itself is done with sudo.
ExecStart={py} -m collector restart
# Waits up to restart_wait_minutes, plus a little time for the restart itself.
TimeoutStartSec={int(sch['restart_wait_minutes']) + 10}min
""",
        "pi-monitor-restart.timer": f"""[Unit]
Description=Pi monitor: restart the Pi every {sch['restart_day']} at {sch['restart_time']} ({tz})

[Timer]
OnCalendar={restart.on_calendar(sch['restart_day'], sch['restart_time'], tz)}
AccuracySec=1s
# If the Pi is off at that time, it doesn't restart late when it comes back on.
Persistent=false

[Install]
WantedBy=timers.target
""",
        "pi-monitor-system.service": f"""[Unit]
Description=Pi monitor: system reading (temperature, processor, memory, storage)

[Service]
Type=oneshot
{common}NoNewPrivileges=yes
ExecStart={py} -m collector system
TimeoutStartSec=2min
""",
        "pi-monitor-system.timer": f"""[Unit]
Description=Pi monitor: system reading {every_text(int(sch.get('system_every_seconds', 60)))}

[Timer]
OnCalendar={on_calendar_system(int(sch.get('system_every_seconds', 60)), int(sch['system_second']), tz)}
AccuracySec=1s
Persistent=false

[Install]
WantedBy=timers.target
""",
        "pi-monitor-updates.service": f"""[Unit]
Description=Pi monitor: count waiting updates (nothing is installed or refreshed)

[Service]
Type=oneshot
{common}NoNewPrivileges=yes
ExecStart={py} -m collector updates
TimeoutStartSec=5min
""",
        "pi-monitor-updates.timer": f"""[Unit]
Description=Pi monitor: count waiting updates once a day

[Timer]
OnCalendar=*-*-* {sch['updates_time']}:00 {tz}
AccuracySec=1min
# If the Pi was off at that time, count once after start-up instead.
Persistent=true

[Install]
WantedBy=timers.target
""",
        "pi-monitor-archive.service": f"""[Unit]
Description=Pi monitor: hourly summaries, and deleting detail older than {settings['archive']['keep_full_days']} days

[Service]
Type=oneshot
{common}NoNewPrivileges=yes
ExecStart={py} -m collector archive
TimeoutStartSec=10min
""",
        "pi-monitor-archive.timer": f"""[Unit]
Description=Pi monitor: archive every hour

[Timer]
OnCalendar=*-*-* *:{settings['archive']['run_at']} {tz}
AccuracySec=1s
# If the Pi was off at that time, run once after start-up instead.
Persistent=true

[Install]
WantedBy=timers.target
""",
        "pi-monitor-web.service": f"""[Unit]
Description=Pi monitor: web page on port {settings['web']['port']}
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
{common}NoNewPrivileges=yes
ExecStart={py} -m web
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
""",
        "pi-monitor-sync-check.service": f"""[Unit]
Description=Pi monitor: compare production with main on GitHub
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
{common}NoNewPrivileges=yes
ExecStart={py} -m collector sync-check
TimeoutStartSec=2min
""",
        "pi-monitor-sync-check.timer": f"""[Unit]
Description=Pi monitor: hourly check that production runs the latest main

[Timer]
OnCalendar=*-*-* *:17:00 {tz}
AccuracySec=1min
# If the Pi was off at that time, check once after start-up instead.
Persistent=true
OnBootSec=3min

[Install]
WantedBy=timers.target
""",
    }


def write(settings, out_dir, **kw):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in render(settings, **kw).items():
        (out / name).write_text(text)
    return sorted(render(settings, **kw))
