"""System readings: temperature, throttling, power, processor, memory, fan, storage, uptime.

Each reader returns None when the Pi can't report that value, so the page can show
"not available" instead of an error. Everything comes from tools already on the Pi
(vcgencmd) and the kernel's /proc and /sys files. The paths and the command runner
can be swapped in tests.
"""

import datetime as dt
import glob
import os
import platform
import re
import shutil
import subprocess
import time

from . import config, db as dbmod

THERMAL = "/sys/class/thermal/thermal_zone0/temp"
CPUFREQ = "/sys/devices/system/cpu/cpu0/cpufreq"
HWMON = "/sys/class/hwmon"

# vcgencmd get_throttled bits. Low bits: happening now. High bits: has happened since start-up.
FLAGS = {
    "under_voltage": (0, 16),
    "freq_capped": (1, 17),     # the processor speed has been capped
    "throttled": (2, 18),       # the processor has been slowed down
    "soft_temp_limit": (3, 19),  # the soft temperature limit is active
}
FLAG_NAMES = {
    "under_voltage": "under-voltage",
    "freq_capped": "processor speed capped",
    "throttled": "throttled (slowed down)",
    "soft_temp_limit": "soft temperature limit",
}


def _run(cmd, run=subprocess.run, timeout=10):
    try:
        p = run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _num(text, cast=float):
    try:
        return cast(text.strip())
    except (AttributeError, ValueError):
        return None


# ---- single readers ----

def read_temp(path=THERMAL, run=subprocess.run):
    v = _num(_read(path), int)
    if v is not None:
        return round(v / 1000, 1)
    out = _run(["vcgencmd", "measure_temp"], run)
    m = re.search(r"temp=([\d.]+)", out or "")
    return float(m.group(1)) if m else None


def read_throttled(run=subprocess.run):
    out = _run(["vcgencmd", "get_throttled"], run)
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", out or "")
    return int(m.group(1), 16) if m else None


def decode_throttled(value):
    """{'now': {flag: bool}, 'since_boot': {flag: bool}} or None if unknown."""
    if value is None:
        return None
    return {
        "now": {k: bool(value >> now & 1) for k, (now, _) in FLAGS.items()},
        "since_boot": {k: bool(value >> since & 1) for k, (_, since) in FLAGS.items()},
    }


def read_input_volts(run=subprocess.run):
    """The 5 V input as measured by the Pi 5's power chip. None on Pis that don't report it."""
    out = _run(["vcgencmd", "pmic_read_adc", "EXT5V_V"], run)
    m = re.search(r"EXT5V_V volt\(\d+\)=([\d.]+)V", out or "")
    return round(float(m.group(1)), 3) if m else None


def read_core_volts(run=subprocess.run):
    out = _run(["vcgencmd", "measure_volts", "core"], run)
    m = re.search(r"volt=([\d.]+)V", out or "")
    return round(float(m.group(1)), 4) if m else None


def read_cpu_mhz(base=CPUFREQ):
    cur = _num(_read(f"{base}/scaling_cur_freq"), int)
    mx = _num(_read(f"{base}/cpuinfo_max_freq"), int)
    return (round(cur / 1000) if cur else None), (round(mx / 1000) if mx else None)


def read_cpu_times(path="/proc/stat"):
    """(total, idle) processor time counters since start-up, from the first 'cpu' line."""
    for line in (_read(path) or "").splitlines():
        if line.startswith("cpu "):
            v = [int(x) for x in line.split()[1:]]
            idle = v[3] + (v[4] if len(v) > 4 else 0)        # idle + iowait
            total = sum(v[:8])                                # leave out guest time (already in user)
            return total, idle
    return None, None


def cpu_percent(prev, cur):
    """Processor use between two (total, idle) readings."""
    if not prev or not cur or None in prev or None in cur:
        return None
    dt_total, dt_idle = cur[0] - prev[0], cur[1] - prev[1]
    if dt_total <= 0:
        return None
    return round(100 * (dt_total - dt_idle) / dt_total, 1)


def read_load(path="/proc/loadavg"):
    text = _read(path)
    return _num(text.split()[0]) if text else None


def read_meminfo(path="/proc/meminfo"):
    vals = {}
    for line in (_read(path) or "").splitlines():
        k, _, rest = line.partition(":")
        n = _num(rest.replace("kB", ""), int)
        if n is not None:
            vals[k] = n * 1024
    if "MemTotal" not in vals:
        return None
    return {
        "mem_total": vals["MemTotal"],
        "mem_available": vals.get("MemAvailable"),
        "swap_total": vals.get("SwapTotal"),
        "swap_used": (vals["SwapTotal"] - vals.get("SwapFree", 0)) if "SwapTotal" in vals else None,
    }


def read_fan(hwmon=HWMON):
    """(rpm, pwm %) from the Pi 5's fan connector, or (None, None) if there's no fan control."""
    for d in sorted(glob.glob(f"{hwmon}/hwmon*")):
        if (_read(f"{d}/name") or "").strip() == "pwmfan":
            rpm = _num(_read(f"{d}/fan1_input"), int)
            pwm = _num(_read(f"{d}/pwm1"), int)
            return rpm, (round(pwm * 100 / 255) if pwm is not None else None)
    return None, None


def read_disk(path="/"):
    try:
        u = shutil.disk_usage(path)
    except OSError:
        return None
    return {"disk_total": u.total, "disk_used": u.used, "disk_free": u.free}


def read_uptime(path="/proc/uptime"):
    text = _read(path)
    return _num(text.split()[0]) if text else None


def read_boot_time(path="/proc/stat"):
    for line in (_read(path) or "").splitlines():
        if line.startswith("btime "):
            return int(line.split()[1])
    return None


def read_os(os_release="/etc/os-release", model="/proc/device-tree/model"):
    name = None
    for line in (_read(os_release) or "").splitlines():
        if line.startswith("PRETTY_NAME="):
            name = line.split("=", 1)[1].strip().strip('"')
    m = _read(model)
    return {"os": name, "kernel": platform.release() or None, "model": m.strip("\x00\n ") if m else None}


def count_updates(run=subprocess.run):
    """Updates waiting, from the package lists the Pi already has. Only simulates
    (apt-get -s): nothing is installed or refreshed. Returns (count, names) or (None, None)."""
    out = _run(["apt-get", "-s", "-o", "Debug::NoLocking=1", "dist-upgrade"], run, timeout=120)
    if out is None:
        return None, None
    names = [l.split()[1] for l in out.splitlines() if l.startswith("Inst ")]
    return len(names), names


def lists_updated(path="/var/lib/apt/lists"):
    """When the package lists were last refreshed (by the Pi's own apt-daily timer)."""
    times = [os.path.getmtime(p) for p in glob.glob(f"{path}/*_InRelease") + glob.glob(f"{path}/*_Release")]
    return int(max(times)) if times else None


# ---- a full reading ----

def take_reading(now=time.time, run=subprocess.run, prev_cpu=None, readers=None):
    """One row for the system_readings table. `readers` lets tests replace any reader."""
    r = dict(temp=lambda: read_temp(run=run), throttled=lambda: read_throttled(run),
             input_volts=lambda: read_input_volts(run), core_volts=lambda: read_core_volts(run),
             cpu_mhz=read_cpu_mhz, cpu_times=read_cpu_times, load=read_load, mem=read_meminfo, fan=read_fan,
             disk=read_disk, uptime=read_uptime, boot=read_boot_time)
    r.update(readers or {})
    call = lambda k: r[k]()
    cur_mhz, max_mhz = call("cpu_mhz")
    times = call("cpu_times")
    rpm, pwm = call("fan")
    row = {
        "ts": int(now()), "boot_ts": call("boot"), "uptime_s": call("uptime"),
        "temp_c": call("temp"), "throttled_raw": call("throttled"),
        "input_volts": call("input_volts"), "core_volts": call("core_volts"),
        "cpu_mhz": cur_mhz, "cpu_max_mhz": max_mhz, "cpu_total": times[0], "cpu_idle": times[1],
        "cpu_pct": cpu_percent(prev_cpu, times), "load1": call("load"),
        "fan_rpm": rpm, "fan_pwm_pct": pwm,
        **(call("mem") or {}), **(call("disk") or {}),
    }
    return row


# ---- the monitor's own jobs ----

JOBS = [
    # (name shown, service, timer or None)
    ("Pings", "pi-monitor-ping.service", "pi-monitor-ping.timer"),
    ("Speed test", "pi-monitor-speedtest.service", "pi-monitor-speedtest.timer"),
    ("System reading", "pi-monitor-system.service", "pi-monitor-system.timer"),
    ("Updates count", "pi-monitor-updates.service", "pi-monitor-updates.timer"),
    ("Archive (hourly summaries)", "pi-monitor-archive.service", "pi-monitor-archive.timer"),
    ("Weekly restart", "pi-monitor-restart.service", "pi-monitor-restart.timer"),
    ("Web page", "pi-monitor-web.service", None),
]
SERVICE_PROPS = ["ActiveState", "Result", "InactiveExitTimestamp", "ExecMainExitTimestamp", "ExecMainStatus",
                 "UnitFileState"]
TIMER_PROPS = ["NextElapseUSecRealtime", "LastTriggerUSec", "UnitFileState"]


def parse_systemd_time(text, tz):
    """'@1795804800', 'Mon 2026-11-30 01:00:00 SAST' or '' -> Unix time or None."""
    text = (text or "").strip()
    if not text or text in ("n/a", "0"):
        return None
    if text.startswith("@"):
        return _num(text[1:], int)
    m = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", text)
    if not m:
        return None
    from zoneinfo import ZoneInfo
    return int(dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(tz)).timestamp())


def systemctl_show(unit, props, run=subprocess.run):
    out = _run(["systemctl", "show", "--timestamp=unix", unit, *[f"--property={p}" for p in props]], run)
    vals = {}
    for line in (out or "").splitlines():
        k, _, v = line.partition("=")
        vals[k] = v
    return vals


def job_status(tz, run=subprocess.run, show=None):
    show = show or (lambda u, p: systemctl_show(u, p, run))
    rows = []
    for name, service, timer in JOBS:
        s = show(service, SERVICE_PROPS)
        t = show(timer, TIMER_PROPS) if timer else {}
        started = parse_systemd_time(s.get("InactiveExitTimestamp"), tz)
        state = s.get("ActiveState") or None
        result = s.get("Result") or None
        if state in ("activating", "active", "reloading"):
            status = "running"
        elif state == "failed" or (result and result != "success"):
            status = "failed"
        elif started:
            status = "ok"
        else:
            status = "not run yet"
        rows.append({
            "name": name, "service": service, "timer": timer, "status": status, "result": result,
            "state": state, "last_start": started, "last_end": parse_systemd_time(s.get("ExecMainExitTimestamp"), tz),
            "exit_status": _num(s.get("ExecMainStatus"), int),
            "next": parse_systemd_time(t.get("NextElapseUSecRealtime"), tz) if timer else None,
            "enabled": (t.get("UnitFileState") if timer else s.get("UnitFileState")) or None,
        })
    return rows


# ---- storing ----

def store_reading(settings, database, row, log=print):
    """Saves a reading and notes start-ups, newly seen throttling or under-voltage, and failed jobs as events."""
    prev = database.execute("SELECT * FROM system_readings ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    if prev is not None and prev["cpu_total"] is not None and row.get("cpu_pct") is None \
            and prev["boot_ts"] == row.get("boot_ts"):
        row["cpu_pct"] = cpu_percent((prev["cpu_total"], prev["cpu_idle"]), (row["cpu_total"], row["cpu_idle"]))
    dbmod.insert(database, "system_readings", row)

    boot = row.get("boot_ts")
    if boot and not database.execute("SELECT 1 FROM events WHERE type='startup' AND ts=?", (boot,)).fetchone():
        dbmod.insert(database, "events", {"ts": boot, "type": "startup", "title": "Started up",
                                          "detail": None})
    flags = decode_throttled(row.get("throttled_raw"))
    if flags:
        same_boot = prev is not None and prev["boot_ts"] == boot
        before = decode_throttled(prev["throttled_raw"]) if same_boot and prev["throttled_raw"] is not None else None
        for k, seen in flags["since_boot"].items():
            if seen and not (before and before["since_boot"][k]):
                dbmod.insert(database, "events", {
                    "ts": row["ts"], "type": "throttling", "title": f"{FLAG_NAMES[k].capitalize()} seen",
                    "detail": "first seen since the last start-up; "
                              f"{'still happening' if flags['now'][k] else 'not happening at the moment'}; "
                              f"get_throttled=0x{row['throttled_raw']:x}"})
                log(f"{FLAG_NAMES[k]} seen since start-up (0x{row['throttled_raw']:x})")


def note_failed_jobs(database, jobs):
    """Adds an event for each job run that failed and isn't noted yet. Returns the number added."""
    added = 0
    for j in jobs:
        if j["status"] != "failed" or not j["last_start"]:
            continue
        key = f"{j['service']}@{j['last_start']}"
        if database.execute("SELECT 1 FROM events WHERE type='job' AND ref=?", (key,)).fetchone():
            continue
        dbmod.insert(database, "events", {
            "ts": j["last_end"] or j["last_start"], "type": "job", "ref": key, "title": f"{j['name']} failed",
            "detail": f"{j['service']}: result {j['result'] or j['state']}"
                      f"{'' if j['exit_status'] in (None, 0) else f', exit code {j['exit_status']}'}"})
        added += 1
    return added


def main(settings):
    database = dbmod.connect(config.db_path(settings))
    row = take_reading()
    store_reading(settings, database, row)
    note_failed_jobs(database, job_status(settings["schedule"]["timezone"]))
    print(f"temp {row['temp_c']} °C, cpu {row['cpu_pct']}%, throttled {row['throttled_raw']}, "
          f"disk used {row.get('disk_used')}")


def main_updates(settings):
    database = dbmod.connect(config.db_path(settings))
    n, names = count_updates()
    dbmod.insert(database, "updates_waiting", {"ts": int(time.time()), "count": n, "lists_ts": lists_updated(),
                                               "names": " ".join(names) if names else None})
    print(f"updates waiting: {n if n is not None else 'not available'}")
