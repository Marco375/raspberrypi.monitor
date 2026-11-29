"""System readings, warnings, the Events timeline and the tabs, with sample data only."""

from types import SimpleNamespace

import pytest

from collector import config, db as dbmod, health, system, units
from web import app as web

NOW = 1_800_000_000


def runner(outputs):
    """A fake subprocess.run: maps the command's first two words to its output (None = command fails)."""
    def run(cmd, **kw):
        out = outputs.get(" ".join(cmd[:2]))
        if out is None:
            raise FileNotFoundError(cmd[0])
        return SimpleNamespace(stdout=out, stderr="", returncode=0)
    return run


VC = runner({
    "vcgencmd measure_temp": "temp=47.7'C\n",
    "vcgencmd get_throttled": "throttled=0x50005\n",
    "vcgencmd pmic_read_adc": "     EXT5V_V volt(24)=5.03974000V\n",
    "vcgencmd measure_volts": "volt=0.7541V\n",
})
NOTHING = runner({})


# ---- reading each value ----

def test_temperature(tmp_path):
    f = tmp_path / "temp"
    f.write_text("49123\n")
    assert system.read_temp(f, run=NOTHING) == 49.1
    assert system.read_temp(tmp_path / "missing", run=VC) == 47.7          # falls back to vcgencmd
    assert system.read_temp(tmp_path / "missing", run=NOTHING) is None


def test_throttled_flags_decoded():
    assert system.read_throttled(VC) == 0x50005
    d = system.decode_throttled(0x50005)
    assert d["now"] == {"under_voltage": True, "freq_capped": False, "throttled": True, "soft_temp_limit": False}
    assert d["since_boot"] == {"under_voltage": True, "freq_capped": False, "throttled": True, "soft_temp_limit": False}
    d = system.decode_throttled(0x80008)
    assert d["now"]["soft_temp_limit"] and d["since_boot"]["soft_temp_limit"] and not d["since_boot"]["under_voltage"]
    d = system.decode_throttled(0x20000)                  # capped earlier, not now
    assert d["since_boot"]["freq_capped"] and not any(d["now"].values())
    assert not any(system.decode_throttled(0)["since_boot"].values())
    assert system.decode_throttled(None) is None
    assert system.read_throttled(NOTHING) is None


def test_voltages():
    assert system.read_input_volts(VC) == 5.04
    assert system.read_core_volts(VC) == 0.7541
    assert system.read_input_volts(runner({"vcgencmd pmic_read_adc": "error=2 error_msg=\"Invalid\"\n"})) is None
    assert system.read_input_volts(NOTHING) is None


def test_cpu(tmp_path):
    (tmp_path / "scaling_cur_freq").write_text("1600000\n")
    (tmp_path / "cpuinfo_max_freq").write_text("2400000\n")
    assert system.read_cpu_mhz(tmp_path) == (1600, 2400)
    assert system.read_cpu_mhz(tmp_path / "none") == (None, None)
    stat = tmp_path / "stat"
    stat.write_text("cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 2 3 4\nbtime 1799990000\n")
    assert system.read_cpu_times(stat) == (1000, 850)
    assert system.read_boot_time(stat) == 1799990000
    assert system.cpu_percent((1000, 850), (2000, 1600)) == 25.0
    assert system.cpu_percent(None, (2000, 1600)) is None
    assert system.cpu_percent((1000, 850), (1000, 850)) is None
    (tmp_path / "loadavg").write_text("0.52 0.40 0.31 1/300 1234\n")
    assert system.read_load(tmp_path / "loadavg") == 0.52


def test_memory(tmp_path):
    f = tmp_path / "meminfo"
    f.write_text("MemTotal:  8255680 kB\nMemFree: 7000000 kB\nMemAvailable: 7748880 kB\n"
                 "SwapTotal: 2097148 kB\nSwapFree: 2096124 kB\n")
    m = system.read_meminfo(f)
    assert m["mem_total"] == 8255680 * 1024 and m["mem_available"] == 7748880 * 1024
    assert m["swap_used"] == 1024 * 1024
    assert system.read_meminfo(tmp_path / "missing") is None
    assert health.mem_pct({**m}) == pytest.approx(6.1, abs=0.1)


def test_fan(tmp_path):
    for i, name in enumerate(("cpu_thermal", "pwmfan")):
        d = tmp_path / f"hwmon{i}"
        d.mkdir()
        (d / "name").write_text(name + "\n")
    (tmp_path / "hwmon1" / "fan1_input").write_text("2810\n")
    (tmp_path / "hwmon1" / "pwm1").write_text("75\n")
    assert system.read_fan(tmp_path) == (2810, 29)
    (tmp_path / "hwmon1" / "name").write_text("other\n")
    assert system.read_fan(tmp_path) == (None, None)        # no fan control: not available


def test_disk_uptime_os(tmp_path):
    d = system.read_disk(str(tmp_path))
    assert d["disk_total"] > 0 and d["disk_used"] + d["disk_free"] <= d["disk_total"]
    assert system.read_disk(str(tmp_path / "missing")) is None
    assert health.disk_pct({"disk_used": 81, "disk_free": 19}) == 81.0
    (tmp_path / "uptime").write_text("446.33 1755.47\n")
    assert system.read_uptime(tmp_path / "uptime") == 446.33
    assert system.read_uptime(tmp_path / "missing") is None
    (tmp_path / "os-release").write_text('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\n')
    (tmp_path / "model").write_text("Raspberry Pi 5 Model B Rev 1.0\x00")
    o = system.read_os(tmp_path / "os-release", tmp_path / "model")
    assert o["os"] == "Debian GNU/Linux 13 (trixie)" and o["model"] == "Raspberry Pi 5 Model B Rev 1.0"
    assert system.read_os(tmp_path / "x", tmp_path / "y")["os"] is None


def test_count_updates_only_simulates():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(stdout="NOTE: simulation\nInst curl [8.14] (8.15 Debian)\nConf curl\n"
                                      "Inst zlib1g [1.3] (1.3.1 Debian)\n", returncode=0)

    assert system.count_updates(run) == (2, ["curl", "zlib1g"])
    assert calls[0][:2] == ["apt-get", "-s"]                 # -s: simulate, nothing installed
    assert "update" not in calls[0] and "install" not in calls[0]
    assert system.count_updates(NOTHING) == (None, None)


def test_take_reading_shows_not_available(tmp_path):
    none = lambda *a, **k: None
    readers = {k: none for k in ("temp", "throttled", "input_volts", "core_volts", "load", "mem", "disk",
                                 "uptime", "boot")}
    readers.update(cpu_mhz=lambda: (None, None), cpu_times=lambda: (None, None), fan=lambda: (None, None))
    row = system.take_reading(now=lambda: NOW, readers=readers)
    assert row["ts"] == NOW and row["temp_c"] is None and row["fan_rpm"] is None and row["cpu_pct"] is None


def test_systemd_times():
    assert system.parse_systemd_time("@1795804800", "Africa/Johannesburg") == 1795804800
    assert system.parse_systemd_time("Mon 2026-11-30 01:00:00 SAST", "Africa/Johannesburg") == 1795993200
    assert system.parse_systemd_time("", "Africa/Johannesburg") is None
    assert system.parse_systemd_time("n/a", "Africa/Johannesburg") is None


def sample_jobs():
    def show(unit, props):
        if unit == "pi-monitor-ping.service":
            return {"ActiveState": "inactive", "Result": "success", "InactiveExitTimestamp": "@1000",
                    "ExecMainExitTimestamp": "@1003", "ExecMainStatus": "0"}
        if unit == "pi-monitor-speedtest.service":
            return {"ActiveState": "failed", "Result": "exit-code", "InactiveExitTimestamp": f"@{NOW - 2000}",
                    "ExecMainExitTimestamp": f"@{NOW - 1900}", "ExecMainStatus": "1"}
        if unit == "pi-monitor-system.service":
            return {"ActiveState": "activating", "Result": "success", "InactiveExitTimestamp": "@3000"}
        if unit == "pi-monitor-web.service":
            return {"ActiveState": "active", "Result": "success", "InactiveExitTimestamp": "@500"}
        if unit.endswith(".timer"):
            return {"NextElapseUSecRealtime": "@9000", "UnitFileState": "enabled"}
        return {"ActiveState": "inactive", "Result": "success", "InactiveExitTimestamp": ""}

    return system.job_status("Africa/Johannesburg", show=show)


def test_job_status():
    jobs = {j["name"]: j for j in sample_jobs()}
    assert jobs["Pings"]["status"] == "ok" and jobs["Pings"]["last_start"] == 1000 and jobs["Pings"]["next"] == 9000
    assert jobs["Speed test"]["status"] == "failed" and jobs["Speed test"]["exit_status"] == 1
    assert jobs["System reading"]["status"] == "running"
    assert jobs["Weekly restart"]["status"] == "not run yet"
    assert jobs["Web page"]["status"] == "running" and jobs["Web page"]["next"] is None


# ---- storing readings and noting events ----

def reading(ts, boot=NOW - 600, throttled=0, total=1000, idle=900):
    return {"ts": ts, "boot_ts": boot, "temp_c": 50.0, "throttled_raw": throttled, "cpu_total": total,
            "cpu_idle": idle, "cpu_pct": None, "mem_total": 100, "mem_available": 60, "disk_used": 10, "disk_free": 90}


def test_store_reading_events(settings, database):
    log = []
    system.store_reading(settings, database, reading(NOW), log=log.append)
    system.store_reading(settings, database, reading(NOW + 60, total=2000, idle=1700), log=log.append)
    rows = database.execute("SELECT cpu_pct FROM system_readings ORDER BY ts").fetchall()
    assert rows[1][0] == 20.0                               # worked out from the previous reading
    ev = dbmod.stored_events(database)
    assert [e["type"] for e in ev] == ["startup"]           # one start-up, noted once

    system.store_reading(settings, database, reading(NOW + 120, throttled=0x50000), log=log.append)
    system.store_reading(settings, database, reading(NOW + 180, throttled=0x50000), log=log.append)
    throttle = [e for e in dbmod.stored_events(database) if e["type"] == "throttling"]
    assert sorted(e["title"] for e in throttle) == ["Throttled (slowed down) seen", "Under-voltage seen"]
    assert len(log) == 2                                    # first seen only, not every minute

    # after a new start-up the flags clear; seen again counts as new
    system.store_reading(settings, database, reading(NOW + 4000, boot=NOW + 3900, throttled=0x10000))
    ev = dbmod.stored_events(database)
    assert len([e for e in ev if e["type"] == "startup"]) == 2
    assert len([e for e in ev if e["type"] == "throttling"]) == 3


def test_failed_jobs_noted_once(database):
    jobs = sample_jobs()
    assert system.note_failed_jobs(database, jobs) == 1
    assert system.note_failed_jobs(database, jobs) == 0
    e = dbmod.stored_events(database)[0]
    assert e["type"] == "job" and e["title"] == "Speed test failed" and e["ts"] == NOW - 1900 and "exit code 1" in e["detail"]


# ---- Overview warnings, each on and off ----

def base_args(settings):
    sysrow = {"temp_c": 50.0, "throttled_raw": 0, "disk_used": 10, "disk_free": 90}
    ping = {"connection": "wifi", "status": "ok", "median_ms": 7.0}
    return dict(system_row=sysrow, last_speedtest={"status": "ok"}, city_pings=[ping],
                baseline={"wifi": (6.5, 100)}, failed_jobs=[])


def keys(settings, **change):
    args = base_args(settings)
    args.update(change)
    return [w["key"] for w in health.warnings(settings, **args)]


def test_no_warnings_when_all_fine(settings):
    assert keys(settings) == []


def test_warning_hot(settings):
    a = base_args(settings)
    assert keys(settings, system_row={**a["system_row"], "temp_c": 75.1}) == ["hot"]
    assert keys(settings, system_row={**a["system_row"], "temp_c": 75.0}) == []


def test_warning_throttling_and_under_voltage(settings):
    a = base_args(settings)
    assert keys(settings, system_row={**a["system_row"], "throttled_raw": 0x10000}) == ["under_voltage"]
    assert keys(settings, system_row={**a["system_row"], "throttled_raw": 0x40000}) == ["throttled"]
    assert keys(settings, system_row={**a["system_row"], "throttled_raw": 0x80000}) == ["throttled"]
    assert keys(settings, system_row={**a["system_row"], "throttled_raw": 0x0}) == []


def test_warning_storage(settings):
    a = base_args(settings)
    assert keys(settings, system_row={**a["system_row"], "disk_used": 81, "disk_free": 19}) == ["disk"]
    assert keys(settings, system_row={**a["system_row"], "disk_used": 80, "disk_free": 20}) == []


def test_warning_failed_job(settings):
    assert keys(settings, failed_jobs=[{"title": "Pings failed"}]) == ["job"]
    assert keys(settings, failed_jobs=[]) == []


def test_warning_speed_test(settings):
    assert keys(settings, last_speedtest={"status": "skipped", "reason": "skipped – network busy"}) == ["speedtest"]
    assert keys(settings, last_speedtest={"status": "failed", "reason": "timeout"}) == ["speedtest"]
    assert keys(settings, last_speedtest={"status": "ok"}) == []
    assert keys(settings, last_speedtest=None) == []


def test_warning_johannesburg_ping(settings):
    high = {"connection": "wifi", "status": "ok", "median_ms": 26.5}
    assert keys(settings, city_pings=[high]) == ["ping"]                       # 20 ms above usual
    assert keys(settings, city_pings=[{**high, "median_ms": 26.4}]) == []
    assert keys(settings, city_pings=[{"connection": "wifi", "status": "failed", "error": "no replies"}]) == ["ping"]
    assert keys(settings, city_pings=[high], baseline={"wifi": (6.5, 5)}) == []  # too few readings for a "usual"


def test_warning_limits_come_from_settings(settings):
    settings["warnings"]["temp_c"] = 60
    a = base_args(settings)
    assert keys(settings, system_row={**a["system_row"], "temp_c": 61}) == ["hot"]


# ---- the Events timeline ----

APT = """Start-Date: 2026-11-27  15:23:02
Commandline: apt upgrade
Install: qt6-wayland:arm64 (6.8.2-4, automatic), brightnessctl:arm64 (0.5.1-3.1+b1, automatic)
Upgrade: zstd:arm64 (1.5.7+dfsg-1, 1.5.7+dfsg-1+deb13u1), apt:arm64 (3.0.3, 3.0.4), curl:arm64 (8.14.1-2+deb13u5, 8.14.1-2+deb13u7)
End-Date: 2026-11-27  15:27:28

Start-Date: 2026-11-27  17:08:00
Commandline: apt-get full-upgrade
Remove: libcamera0.7:arm64 (0.7.2+rpt20260817-1)
End-Date: 2026-11-27  17:08:11

Start-Date: 2026-11-27  17:30:00
Commandline: apt-get update
End-Date: 2026-11-27  17:30:05
"""


def test_parse_apt_history():
    ev = health.parse_apt_history(APT, "Africa/Johannesburg")
    assert [e["title"] for e in ev] == ["Updates: 2 installed, 3 upgraded", "Updates: 1 removed"]
    assert ev[0]["ts"] == 1795785782 and ev[0]["detail"] == "apt upgrade"


def test_build_events(database):
    dbmod.insert(database, "events", {"ts": NOW - 50, "type": "startup", "title": "Started up"})
    dbmod.insert(database, "events", {"ts": NOW - 40, "type": "throttling", "title": "Under-voltage seen"})
    dbmod.insert(database, "events", {"ts": NOW - 30, "type": "job", "ref": "x", "title": "Pings failed"})
    dbmod.insert(database, "restarts", {"started_ts": NOW - 2000, "trigger": "timer", "due_ts": NOW - 2000,
                                        "waited_seconds": 987, "waited_for": "pi-monitor-speedtest.service",
                                        "gave_up": 0, "restart_ts": NOW - 1013, "boot_ts": NOW - 1000,
                                        "status": "restarted"})
    dbmod.insert(database, "restarts", {"started_ts": NOW - 100000, "trigger": "timer", "status": "skipped",
                                        "note": "skipped – started too late"})
    dbmod.insert(database, "speedtests", {"ts": NOW - 500, "status": "skipped", "reason": "skipped – network busy",
                                          "connection": "wifi", "server_id": 12286, "server_name": "Afrihost"})
    dbmod.insert(database, "speedtests", {"ts": NOW - 400, "status": "ok", "download_mbps": 100.0})
    ev = health.build_events(database, APT, "Africa/Johannesburg")
    assert [e["ts"] for e in ev] == sorted((e["ts"] for e in ev), reverse=True)          # newest first
    titles = [e["title"] for e in ev]
    assert "Weekly restart" in titles and "Weekly restart skipped" in titles
    restart = next(e for e in ev if e["title"] == "Weekly restart")
    assert restart["detail"] == "waited 16 min 27 s for speed test"
    assert any(e["type"] == "startup" and e["ts"] == NOW - 1000 and e["detail"] == "after the weekly restart"
               for e in ev)                                                              # back up after the restart
    assert health.job_names("netmon-speedtest.service, netmon-ping.service") == "speed test, pings"
    assert [e["title"] for e in ev if e["type"] == "speedtest"] == ["Speed test skipped"]  # ok tests aren't events
    assert len([e for e in ev if e["type"] == "update"]) == 2
    assert {e["type"] for e in ev} == set(health.EVENT_TYPES) - {"sync"}  # sync events: test_setup.py

    only = health.build_events(database, APT, "Africa/Johannesburg", types={"restart"})
    assert {e["type"] for e in only} == {"restart"} and len(only) == 2


# ---- units and the tabs ----

def test_system_units_follow_settings(settings):
    u = units.render(settings, app_dir="/home/pi/dev/pi-monitor/production")
    assert "OnCalendar=*-*-* *:*:05/10 Africa/Johannesburg" in u["pi-monitor-system.timer"]
    assert "system reading every 10 seconds" in u["pi-monitor-system.timer"]
    assert "-m collector system" in u["pi-monitor-system.service"]
    assert "OnCalendar=*-*-* 03:30:00 Africa/Johannesburg" in u["pi-monitor-updates.timer"]
    assert "-m collector updates" in u["pi-monitor-updates.service"]
    assert all(name.startswith("pi-monitor-") for name in u)


def test_system_every_minute_still_works(settings):
    settings["schedule"]["system_every_seconds"] = 60
    settings["schedule"]["system_second"] = 30
    timer = units.render(settings)["pi-monitor-system.timer"]
    assert "OnCalendar=*-*-* *:*:30 Africa/Johannesburg" in timer and "every minute" in timer


@pytest.mark.parametrize("every, second", [(7, 0), (10, 10), (10, -1), (60, 60)])
def test_system_schedule_is_checked(settings, every, second):
    settings["schedule"]["system_every_seconds"] = every
    settings["schedule"]["system_second"] = second
    with pytest.raises(config.SettingsError):
        config.validate(settings)


def make_client(settings, database, tmp_path):
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    for i in range(3):
        system.store_reading(settings, database, reading(NOW - 120 + i * 60, total=1000 + i * 100, idle=900 + i * 80))
    dbmod.insert(database, "updates_waiting", {"ts": NOW - 3600, "count": 3, "lists_ts": NOW - 7200, "names": "a b c"})
    return web.create_app(settings, now=lambda: NOW, jobs_fn=sample_jobs, apt_fn=lambda: APT,
                          os_fn=lambda: {"os": "Debian 13", "kernel": "6.18", "model": "Pi 5"}).test_client()


@pytest.mark.parametrize("path", ["/", "/overview", "/system", "/network", "/events"])
def test_each_tab_loads(settings, database, tmp_path, path):
    client = make_client(settings, database, tmp_path)
    r = client.get(path)
    assert r.status_code == 200 and b"<title>Raspberry Pi Monitor</title>" in r.data
    for tab in (b'data-tab="overview"', b'id="tab-system"', b'id="tab-network"', b'id="tab-events"'):
        assert tab in r.data
    assert client.get("/nothing-here").status_code == 404


def test_tab_data(settings, database, tmp_path):
    client = make_client(settings, database, tmp_path)
    d = client.get("/api/overview").get_json()
    assert d["system"]["temp_c"] == 50.0 and d["system"]["disk_pct"] == 10.0 and d["system"]["mem_pct"] == 40.0
    assert d["next_restart"] == 9000 and d["ping_city"] == "Johannesburg"
    assert [w["key"] for w in d["warnings"]] == ["job"]        # the failed speed test job in the sample
    d = client.get("/api/system").get_json()
    assert d["updates"]["count"] == 3 and d["os"]["model"] == "Pi 5" and len(d["jobs"]) == len(system.JOBS)
    assert d["system"]["throttle"]["since_boot"]["under_voltage"] is False
    d = client.get("/api/system/series?range=24h").get_json()
    assert d["rows"] and d["rows"][0]["temp_c"] == 50.0
    d = client.get("/api/events").get_json()
    assert any(e["type"] == "update" for e in d["events"]) and any(e["type"] == "job" for e in d["events"])
    assert client.get("/api/events?type=update").get_json()["events"][0]["type"] == "update"
    assert client.get("/api/events?type=nope").status_code == 400
    assert client.get("/api/latest").status_code == 200        # the Network tab's data is unchanged
