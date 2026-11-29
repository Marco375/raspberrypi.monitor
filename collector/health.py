"""The Overview warnings and the Events timeline. Pure functions over stored data, so they
can be tested with sample data."""

import datetime as dt
import glob
import gzip
import re
from zoneinfo import ZoneInfo

from . import db as dbmod
from .system import FLAG_NAMES, decode_throttled

APT_HISTORY = "/var/log/apt/history.log"
EVENT_TYPES = {
    "startup": "Start-ups",
    "restart": "Restarts",
    "speedtest": "Speed tests",
    "throttling": "Throttling / under-voltage",
    "update": "Updates installed",
    "job": "Failed jobs",
    "sync": "Production vs GitHub",
}


def disk_pct(row):
    if not row or row.get("disk_used") is None or row.get("disk_free") is None:
        return None
    return round(100 * row["disk_used"] / (row["disk_used"] + row["disk_free"]), 1)


def mem_pct(row):
    if not row or not row.get("mem_total") or row.get("mem_available") is None:
        return None
    return round(100 * (row["mem_total"] - row["mem_available"]) / row["mem_total"], 1)


# ---- warnings ----

def warnings(settings, system_row, last_speedtest, city_pings, baseline, failed_jobs):
    """Returns a list of {key, text}. city_pings: latest ping rows for the warning city (one per
    connection). baseline: {connection: (median, count)}. failed_jobs: failed job events in the window."""
    w = settings["warnings"]
    out = []

    def add(key, text):
        out.append({"key": key, "text": text})

    if system_row:
        t = system_row.get("temp_c")
        if t is not None and t > w["temp_c"]:
            add("hot", f"The Pi is hot: {t:.1f} °C (warning above {w['temp_c']} °C).")
        flags = decode_throttled(system_row.get("throttled_raw"))
        if flags:
            sb = flags["since_boot"]
            if sb["under_voltage"]:
                add("under_voltage", "Under-voltage since start-up: the power supply hasn't always given enough "
                                     "power" + (" (happening now)." if flags["now"]["under_voltage"] else "."))
            slowed = [FLAG_NAMES[k] for k in ("throttled", "freq_capped", "soft_temp_limit") if sb[k]]
            if slowed:
                add("throttled", "The Pi has slowed itself down since start-up: " + ", ".join(slowed) + ".")
        d = disk_pct(system_row)
        if d is not None and d > w["disk_pct"]:
            add("disk", f"Storage is {d:.0f}% full (warning above {w['disk_pct']}%).")
    if failed_jobs:
        names = sorted({e["title"].removesuffix(" failed") for e in failed_jobs})
        add("job", f"{len(failed_jobs)} job run{'s' if len(failed_jobs) > 1 else ''} failed in the last "
                   f"{w['job_failed_hours']} hours: {', '.join(names)}.")
    if last_speedtest and last_speedtest["status"] in ("skipped", "failed"):
        add("speedtest", f"The last speed test was {last_speedtest['status']}: {last_speedtest.get('reason') or ''}")
    for p in city_pings:
        conn = {"wifi": "Wi-Fi", "cable": "cable"}.get(p.get("connection"), "no connection")
        if p["status"] != "ok" or p.get("median_ms") is None:
            add("ping", f"The latest {w['ping_city']} ping over {conn} failed: {p.get('error') or 'no replies'}.")
            continue
        base, n = baseline.get(p.get("connection"), (None, 0))
        if base is not None and n >= w["ping_baseline_min_readings"] and p["median_ms"] - base >= w["ping_rise_ms"]:
            add("ping", f"The {w['ping_city']} ping over {conn} is well above usual: {p['median_ms']:.1f} ms "
                        f"against a usual {base:.1f} ms.")
    return out


def gather_warnings(settings, database, now):
    w = settings["warnings"]
    sysrow = dbmod.latest_system(database)
    last, _ = dbmod.latest_speedtests(database)
    city = w["ping_city"]
    pings = [p for p in dbmod.latest_pings(database, now - 3600) if p["city"] == city]
    baseline = {p["connection"]: dbmod.ping_baseline(database, city, p["connection"],
                                                     now - w["ping_baseline_hours"] * 3600) for p in pings}
    failed = [e for e in dbmod.stored_events(database, now - w["job_failed_hours"] * 3600) if e["type"] == "job"]
    return warnings(settings, sysrow, last, pings, baseline, failed), sysrow, last, pings


# ---- package history ----

def _count(value):
    return len(re.findall(r"(?:^|, )[^ ,()]+ \(", value.strip()))


def parse_apt_history(text, tz):
    """Install / upgrade / remove runs from /var/log/apt/history.log."""
    zone = ZoneInfo(tz)
    out = []
    for block in re.split(r"\n\s*\n", text or ""):
        fields = {}
        for line in block.strip().splitlines():
            k, _, v = line.partition(": ")
            fields[k.strip()] = v
        if "Start-Date" not in fields:
            continue
        try:
            start = dt.datetime.strptime(" ".join(fields["Start-Date"].split()), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        counts = {k: _count(fields[k]) for k in ("Install", "Upgrade", "Remove", "Purge") if k in fields}
        if not counts:
            continue
        words = {"Upgrade": "upgraded", "Install": "installed", "Remove": "removed", "Purge": "purged"}
        summary = ", ".join(f"{n} {words[k]}" for k, n in counts.items())
        out.append({"ts": int(start.replace(tzinfo=zone).timestamp()), "type": "update",
                    "title": f"Updates: {summary}", "detail": fields.get("Commandline")})
    return out


def read_apt_history(path=APT_HISTORY):
    texts = []
    for p in sorted(glob.glob(path + "*")):
        try:
            if p.endswith(".gz"):
                with gzip.open(p, "rt", errors="replace") as f:
                    texts.append(f.read())
            else:
                with open(p, errors="replace") as f:
                    texts.append(f.read())
        except OSError:
            pass
    return "\n\n".join(texts)


# ---- the timeline ----

def _mins(s):
    if s is None:
        return "0 s"
    return f"{s} s" if s < 60 else f"{s // 60} min {s % 60} s"


def job_names(units):
    """'pi-monitor-speedtest.service, pi-monitor-ping.service' -> 'speed test, pings'. Also reads the
    old unit names (netmon-...) stored before the rename."""
    names = {"speedtest": "speed test", "ping": "pings", "system": "system reading", "updates": "updates count"}
    out = []
    for u in units.split(","):
        u = re.sub(r"^(netmon|pi-monitor)-|\.service$", "", u.strip())
        out.append(names.get(u, u))
    return ", ".join(out)


def build_events(database, apt_text, tz, types=None, limit=200):
    """All events, newest first. types: a set of EVENT_TYPES keys to keep (None = all)."""
    ev = [{k: e[k] for k in ("ts", "type", "title", "detail")} for e in dbmod.stored_events(database)]

    for r in dbmod.recent_restarts(database, limit=1000):
        kind = "Weekly restart" if r["trigger"] == "timer" else "Restart (run by hand)"
        if r["status"] == "skipped":
            ev.append({"ts": r["started_ts"], "type": "restart", "title": f"{kind} skipped", "detail": r["note"]})
            continue
        waited = f"waited {_mins(r['waited_seconds'])}"
        if r["waited_for"]:
            waited += " for " + job_names(r["waited_for"])
        if r["gave_up"]:
            waited += ", then gave up waiting"
        ev.append({"ts": r["restart_ts"] or r["started_ts"], "type": "restart", "title": kind, "detail": waited})
        if r["boot_ts"]:
            same = [e for e in ev if e["type"] == "startup" and e["ts"] == r["boot_ts"]]
            if same:
                same[0]["detail"] = same[0]["detail"] or f"after the {kind.lower()}"
            else:
                ev.append({"ts": r["boot_ts"], "type": "startup", "title": "Started up",
                           "detail": f"after the {kind.lower()}"})

    for r in database.execute("SELECT ts, status, reason, connection, server_id, server_name FROM speedtests "
                              "WHERE status IN ('skipped','failed')"):
        conn = {"wifi": "Wi-Fi", "cable": "cable"}.get(r["connection"], "no connection")
        ev.append({"ts": r["ts"], "type": "speedtest", "title": f"Speed test {r['status']}",
                   "detail": f"{r['reason'] or ''} ({conn}, server {r['server_name'] or r['server_id']})"})

    ev += parse_apt_history(apt_text, tz)
    if types:
        ev = [e for e in ev if e["type"] in types]
    ev.sort(key=lambda e: e["ts"], reverse=True)
    return ev[:limit]
