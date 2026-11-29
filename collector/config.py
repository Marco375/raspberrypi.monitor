"""Loads and checks the settings file.

The real settings live outside the code (on the Pi: ~/dev/pi-monitor/config/settings.toml for
production, settings-dev.toml for dev), named by the PIMON_SETTINGS environment variable that the
systemd units set. The repo only holds config/settings.example.toml."""

import os
import re
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parent.parent
METHODS = ("icmp", "tcp443", "auto")


class SettingsError(ValueError):
    pass


def load(path=None):
    path = Path(path or os.environ.get("PIMON_SETTINGS") or APP_DIR / "config" / "settings.toml")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    validate(data)
    return data


def _need(cond, msg):
    if not cond:
        raise SettingsError(msg)


def validate(s):
    for section in ("schedule", "ping", "speedtest", "busy", "warnings", "archive", "web", "storage"):
        _need(isinstance(s.get(section), dict), f"settings: missing [{section}] section")
    sch = s["schedule"]
    _need(sch["ping_every_minutes"] in (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30),
          "schedule.ping_every_minutes must divide 60 evenly")
    _need(sch["speedtest_every_hours"] in (1, 2, 3, 4, 6, 8, 12, 24),
          "schedule.speedtest_every_hours must divide 24 evenly")
    _need(0 <= sch["speedtest_minute"] <= 59, "schedule.speedtest_minute must be 0-59")
    try:
        ZoneInfo(sch["timezone"])
    except Exception:
        raise SettingsError("schedule.timezone must be a time zone name such as Africa/Johannesburg")
    _need(sch["restart_day"] in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
          "schedule.restart_day must be Mon, Tue, Wed, Thu, Fri, Sat or Sun")
    _need(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(sch["restart_time"])),
          "schedule.restart_time must be HH:MM (24-hour)")
    _need(1 <= int(sch["restart_wait_minutes"]) <= 120, "schedule.restart_wait_minutes must be 1-120")
    every = sch.get("system_every_seconds", 60)
    _need(every in (5, 10, 15, 20, 30, 60), "schedule.system_every_seconds must be 5, 10, 15, 20, 30 or 60")
    _need(0 <= int(sch["system_second"]) < every,
          f"schedule.system_second must be 0-{every - 1} (less than system_every_seconds)")
    _need(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(sch["updates_time"])),
          "schedule.updates_time must be HH:MM (24-hour)")
    targets = s["ping"].get("targets") or []
    _need(targets, "settings: no [[ping.targets]]")
    cities = set()
    for t in targets:
        _need(t.get("city") and t.get("host"), "each ping target needs a city and a host")
        _need(t.get("method", "icmp") in METHODS, f"{t['city']}: method must be one of {METHODS}")
        _need(t["city"] not in cities, f"city listed twice: {t['city']}")
        cities.add(t["city"])
        # Optional map position (S04-01): both or neither, in degrees.
        has = [t.get(k) is not None for k in ("lat", "lon")]
        _need(all(has) or not any(has), f"{t['city']}: give both lat and lon, or neither")
        if all(has):
            _need(_is_num(t["lat"]) and -90 <= t["lat"] <= 90, f"{t['city']}: lat must be -90 to 90")
            _need(_is_num(t["lon"]) and -180 <= t["lon"] <= 180, f"{t['city']}: lon must be -180 to 180")
    _need(s["busy"]["method"] in ("auto", "router", "ping"), "busy.method must be auto, router or ping")
    _need(s["busy"]["ping_city"] in cities, "busy.ping_city must be one of the ping targets' cities")
    _need(int(s["speedtest"]["server_id"]) > 0, "speedtest.server_id must be a number")
    w = s["warnings"]
    _need(w["ping_city"] in cities, "warnings.ping_city must be one of the ping targets' cities")
    _need(0 < float(w["disk_pct"]) <= 100, "warnings.disk_pct must be 1-100")
    a = s["archive"]
    _need(isinstance(a.get("keep_full_days"), int) and a["keep_full_days"] >= 7,
          "archive.keep_full_days must be a whole number of days, at least 7")
    _need(re.fullmatch(r"[0-5]\d:[0-5]\d", str(a.get("run_at", ""))), "archive.run_at must be MM:SS")
    _need(environment(s) in ("production", "dev"), "web.environment must be production or dev")
    m = s.get("map", {})
    _need(isinstance(m, dict), "settings: [map] must be a section")
    has = [m.get(k) is not None for k in ("home_lat", "home_lon")]
    _need(all(has) or not any(has), "map: give both home_lat and home_lon, or neither")
    if all(has):
        _need(_is_num(m["home_lat"]) and -90 <= m["home_lat"] <= 90, "map.home_lat must be -90 to 90")
        _need(_is_num(m["home_lon"]) and -180 <= m["home_lon"] <= 180, "map.home_lon must be -180 to 180")
    _need(m.get("home_label") is None or isinstance(m["home_label"], str), "map.home_label must be text")
    for k in ("package_download_mbps", "package_upload_mbps"):
        v = s.get("network", {}).get(k)
        _need(v in (None, "") or (isinstance(v, (int, float)) and v > 0), f"network.{k} must be a number above 0, or empty")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def environment(s):
    """'production' or 'dev' ([web] environment; production if not set)."""
    return s.get("web", {}).get("environment", "production")


def package_speed(s):
    """(download, upload) Mbps of the internet package from [network], None where not set."""
    n = s.get("network", {})
    return tuple((float(n[k]) if n.get(k) not in (None, "") else None)
                 for k in ("package_download_mbps", "package_upload_mbps"))


def data_dir(s):
    d = Path(s["storage"]["data_dir"])
    return d if d.is_absolute() else APP_DIR / d


def db_path(s):
    """The database: [storage] db_file in the data folder (production pi-monitor.sqlite3,
    dev pi-monitor-dev.sqlite3)."""
    return data_dir(s) / s["storage"].get("db_file", "pi-monitor.sqlite3")


def target_for_city(s, city):
    for t in s["ping"]["targets"]:
        if t["city"] == city:
            return t
    raise SettingsError(f"no ping target for {city}")
