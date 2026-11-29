"""The ping map and city cards (/api/map, web/geo.py; S04-01, S04-02), plus the other endpoints added
with the chart makeover (S04-03): chart markers, events per day and the events day filter."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from collector import config, db as dbmod
from web import app as web, geo

TZ = ZoneInfo("Africa/Johannesburg")
NOW = int(dt.datetime(2026, 11, 29, 12, 0, tzinfo=TZ).timestamp())


def ping(db, ts, city="Johannesburg", conn="cable", ms=10.0, ok=True, sent=5, received=5, jitter=0.4):
    dbmod.insert(db, "pings", {"ts": ts, "city": city, "host": "h", "connection": conn, "sent": sent,
                               "received": received if ok else 0, "status": "ok" if ok else "failed",
                               "median_ms": ms if ok else None, "jitter_ms": jitter if ok else None,
                               "loss_pct": 100.0 * (sent - (received if ok else 0)) / sent,
                               "error": None if ok else "no replies"})


def usual(db, city="Johannesburg", conn="cable", ms=10.0, n=20, end=NOW - 120):
    """n rounds at `ms`, one a minute, ending at `end` (so the usual is `ms`)."""
    for i in range(n):
        ping(db, end - (n - 1 - i) * 60, city=city, conn=conn, ms=ms)


def client(settings, tmp_path, now=NOW, clock=None):
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    kw = {"clock": clock} if clock else {}
    return web.create_app(settings, now=lambda: now, apt_fn=lambda: "",
                          version_fn=lambda: {"commit": None, "short": None, "tag": None, "dirty": None},
                          **kw).test_client()


def city(data, name):
    return next(c for c in data["cities"] if c["city"] == name)


# ---- statuses against usual (S04-02) ----

@pytest.mark.parametrize("ms, received, ok, status, reason", [
    (15.0, 5, True, "good", "ok"),          # 5 ms above usual, nothing lost
    (20.0, 5, True, "fair", "rise"),        # 10 ms above usual
    (11.0, 4, True, "fair", "loss"),        # 1 ping lost
    (30.0, 5, True, "poor", "rise"),        # ping_rise_ms (20) above usual
    (11.0, 3, True, "poor", "loss"),        # 2 lost
    (None, 0, False, "poor", "no_reply"),   # nothing came back
])
def test_status_against_usual(settings, database, ms, received, ok, status, reason):
    usual(database)
    ping(database, NOW - 30, ms=ms, received=received, ok=ok)
    c = city(geo.map_data(database, settings, NOW), "Johannesburg")
    assert (c["status"], c["reason"]) == (status, reason)
    assert c["usual"] == 10.0 and c["usual_readings"] == (21 if ok else 20) and c["connection"] == "cable"
    assert c["status_text"] == geo.STATUS_TEXT[status]
    if ms is not None:
        assert c["latest"]["ms"] == ms and c["diff"] == round(ms - 10.0, 1)
    assert c["latest"]["lost"] == 5 - received


def test_failed_name_lookup_is_not_measured(settings, database):
    usual(database)
    ping(database, NOW - 90, ms=11.0)
    ping(database, NOW - 30, city="London", ms=170.0)                # London answered in the same round
    dbmod.insert(database, "pings", {"ts": NOW - 30, "city": "Johannesburg", "host": "h", "connection": "cable",
                                     "status": "failed", "error": "could not look up h: [Errno -3] Temporary failure"})
    c = city(geo.map_data(database, settings, NOW), "Johannesburg")
    assert (c["status"], c["latest"]["ts"], c["latest"]["ms"], c["lookup_failed_ts"]) == ("good", NOW - 90, 11.0, NOW - 30)
    # When nothing at all answered in that round, it's a real failure.
    database.execute("DELETE FROM pings WHERE city='London'")
    database.commit()
    c = city(geo.map_data(database, settings, NOW), "Johannesburg")
    assert (c["status"], c["reason"], c["lookup_failed_ts"]) == ("poor", "no_reply", None)


def test_grey_when_old_or_no_usual(settings, database):
    usual(database, end=NOW - 4 * 60)                       # newest round 4 min ago (> 3 intervals)
    usual(database, city="London", ms=170.0, n=5)           # only 5 readings: no usual yet
    d = geo.map_data(database, settings, NOW)
    assert (city(d, "Johannesburg")["status"], city(d, "Johannesburg")["reason"]) == ("unknown", "stale")
    assert (city(d, "London")["status"], city(d, "London")["reason"]) == ("unknown", "no_usual")
    assert city(d, "Toronto")["status"] == "unknown" and city(d, "Toronto")["latest"] is None
    assert d["stale_after_s"] == 180 and d["judged_against"] == "clock"
    # Exactly 3 intervals old still counts as fresh.
    assert geo.judge(settings, {"ts": NOW - 180, "status": "ok", "median_ms": 10.0}, 10.0, 20, NOW)[0] == "good"
    assert geo.judge(settings, {"ts": NOW - 181, "status": "ok", "median_ms": 10.0}, 10.0, 20, NOW)[0] == "unknown"


def test_dev_judges_age_against_its_newest_ping(settings, database):
    usual(database, end=NOW - 3 * 3600)                     # the dev copy was made 3 hours ago
    settings["web"]["environment"] = "dev"
    d = geo.map_data(database, settings, NOW)
    assert d["as_of"] == NOW - 3 * 3600 and d["judged_against"] == "newest ping"
    assert city(d, "Johannesburg")["status"] == "good"
    settings["web"]["environment"] = "production"
    assert city(geo.map_data(database, settings, NOW), "Johannesburg")["status"] == "unknown"


def test_main_connection_and_chosen_connection(settings, database):
    usual(database, conn="wifi", ms=30.0)
    d = geo.map_data(database, settings, NOW)
    assert d["connection"] == "wifi" and d["chosen"] == "main"        # no cable in the last day
    usual(database, conn="cable", ms=4.0)
    assert geo.map_data(database, settings, NOW)["connection"] == "cable"
    d = geo.map_data(database, settings, NOW, "wifi")
    assert d["connection"] == "wifi" and city(d, "Johannesburg")["usual"] == 30.0


def test_sparkline_is_24_hourly_points(settings, database):
    for h in range(3):
        ping(database, NOW + 600 - h * 3600, ms=10.0 + h)       # 12:10, 11:10 and 10:10
    s = city(geo.map_data(database, settings, NOW + 1200), "Johannesburg")["spark"]
    assert len(s) == 24 and s[-1] == 10.0 and s[-2] == 11.0 and s[-3] == 12.0 and s[0] is None


def test_coordinates_table_overrides_and_missing(settings, database):
    targets = settings["ping"]["targets"]
    targets.append({"city": "Singapore", "host": "sgp.example", "method": "icmp"})
    targets.append({"city": "Tokyo", "host": "tyo.example", "method": "icmp", "lat": 35.68, "lon": 139.69})
    next(t for t in targets if t["city"] == "London").update(lat=51.0, lon=0.0)
    config.validate(settings)
    d = geo.map_data(database, settings, NOW)
    assert d["missing"] == ["Singapore"]
    assert [c["city"] for c in d["cities"]] == ["Johannesburg", "Cape Town", "London", "Frankfurt", "Amsterdam",
                                                "Virginia", "California", "Toronto", "Tokyo"]
    assert (city(d, "Tokyo")["lat"], city(d, "Tokyo")["lon"]) == (35.68, 139.69)
    assert (city(d, "London")["lat"], city(d, "London")["lon"]) == (51.0, 0.0)
    assert city(d, "Virginia")["place"] == "Ashburn, Virginia" and city(d, "California")["place"] == "San Jose, California"
    assert city(d, "Cape Town")["where"].startswith("Amazon Web Services")


def test_optional_map_settings_and_their_checks(settings, database):
    assert not settings.get("map")                          # the example's [map] is all comments
    del settings["map"]                                     # and older settings files have no [map] at all
    config.validate(settings)
    assert geo.home(settings) == {"lat": -26.20, "lon": 28.05, "label": "Home"}
    settings["map"] = {"home_lat": -33.9, "home_lon": 18.4, "home_label": "Home (Cape Town)"}
    config.validate(settings)
    assert geo.map_data(database, settings, NOW)["home"] == {"lat": -33.9, "lon": 18.4, "label": "Home (Cape Town)"}
    for bad in ({"home_lat": -26.2}, {"home_lat": 95, "home_lon": 0}, {"home_lat": 0, "home_lon": 200},
                {"home_label": 3}):
        settings["map"] = bad
        with pytest.raises(config.SettingsError):
            config.validate(settings)
    settings["map"] = {}
    settings["ping"]["targets"][0]["lat"] = 10
    with pytest.raises(config.SettingsError, match="both lat and lon"):
        config.validate(settings)


def test_lost_pings_from_counts_or_percent():
    assert geo.lost_pings({"sent": 5, "received": 3}) == 2
    assert geo.lost_pings({"sent": 5, "received": None, "loss_pct": 20.0}) == 1
    assert geo.lost_pings({}) == 0


def test_api_map_is_cached_and_checked(settings, database, tmp_path):
    usual(database)
    ping(database, NOW - 30, ms=10.0)
    clock = [1000.0]
    c = client(settings, tmp_path, clock=lambda: clock[0])
    a = c.get("/api/map")
    d = a.get_json()
    assert a.status_code == 200 and a.headers["X-Cache"] == "miss"
    assert set(d) >= {"as_of", "home", "cities", "missing", "connection"} and len(d["cities"]) == 8
    assert {"lat", "lon", "latest", "usual", "status", "spark"} <= set(d["cities"][0])
    ping(database, NOW - 20, ms=50.0)
    assert c.get("/api/map").headers["X-Cache"] == "hit"
    assert c.get("/api/map?connection=wifi").headers["X-Cache"] == "miss"
    assert c.get("/api/map?connection=all").get_json()["chosen"] == "main"
    assert c.get("/api/map?connection=dsl").status_code == 400
    clock[0] += web.MAP_CACHE_SECONDS + 1
    assert c.get("/api/map").headers["X-Cache"] == "miss"


# ---- chart markers, speed package line, events per day and the day filter (S04-03) ----

def test_markers_package_and_events(settings, database, tmp_path):
    dbmod.insert(database, "events", {"ts": NOW - 3600, "type": "startup", "title": "Started up"})
    dbmod.insert(database, "events", {"ts": NOW - 10 * 86400, "type": "startup", "title": "Started up"})
    dbmod.insert(database, "speedtests", {"ts": NOW - 7200, "status": "failed", "reason": "timed out", "connection": "cable"})
    dbmod.insert(database, "speedtests", {"ts": NOW - 600, "status": "ok", "connection": "cable", "download_mbps": 90.0})
    dbmod.insert(database, "restarts", {"started_ts": NOW - 5000, "restart_ts": NOW - 4000, "trigger": "timer",
                                        "status": "restarted", "waited_seconds": 10})
    c = client(settings, tmp_path)
    m = c.get("/api/markers?range=24h").get_json()["markers"]
    assert [(x["type"], x["ts"]) for x in m] == [("speedtest", NOW - 7200), ("restart", NOW - 4000), ("startup", NOW - 3600)]
    assert len(c.get("/api/markers?range=30d").get_json()["markers"]) == 4
    assert c.get("/api/markers?range=5y").status_code == 400

    sp = c.get("/api/speed?range=24h").get_json()
    assert sp["package"] == {"download": None, "upload": None}
    settings["network"] = {"package_download_mbps": 100, "package_upload_mbps": 50}
    assert client(settings, tmp_path).get("/api/speed?range=24h").get_json()["package"] == {"download": 100.0, "upload": 50.0}

    daily = c.get("/api/events/daily").get_json()
    assert len(daily["days"]) == 30 and daily["days"][-1]["date"] == "2026-11-29"
    today = daily["days"][-1]
    assert today["counts"] == {"startup": 1, "restart": 1, "speedtest": 1} and today["total"] == 3
    assert daily["days"][-11]["counts"] == {"startup": 1} and daily["max"] == 3 and "startup" in daily["types"]

    ev = c.get("/api/events?day=2026-11-19").get_json()
    assert ev["day"] == "2026-11-19" and [e["type"] for e in ev["events"]] == ["startup"]
    assert len(c.get("/api/events?day=2026-11-29&type=startup").get_json()["events"]) == 1
    assert len(c.get("/api/events").get_json()["events"]) == 4
    assert c.get("/api/events?day=29-11-2026").status_code == 400


def test_shell_version_includes_the_new_files():
    assert (web.STATIC / "theme.js").exists() and (web.STATIC / "world-110m.json").exists()
    assert (web.STATIC / "world-110m.json").stat().st_size < 150 * 1024
