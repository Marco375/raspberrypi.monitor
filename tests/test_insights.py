"""Internet weather, health score, stats and records (web/insights.py; S03-03, S03-04)."""

import datetime as dt
from zoneinfo import ZoneInfo

from collector import db as dbmod
from web import app as web, insights

TZ = ZoneInfo("Africa/Johannesburg")
# Thursday 26 Nov 2026, 00:00 Johannesburg time.
THU = int(dt.datetime(2026, 11, 26, tzinfo=TZ).timestamp())
NOW = THU + 3 * 86400


def ping(db, ts, ok=True, ms=5.0, conn="cable", city="Johannesburg", jitter=0.5):
    dbmod.insert(db, "pings", {"ts": ts, "city": city, "host": "h", "connection": conn,
                               "status": "ok" if ok else "failed", "median_ms": ms if ok else None,
                               "jitter_ms": jitter if ok else None, "loss_pct": 0.0 if ok else 100.0})


def test_rounds_count_a_drop_only_when_nothing_answered(database):
    ping(database, THU, ok=True, conn="cable", ms=4.0)
    ping(database, THU, ok=False, conn="wifi")           # Wi-Fi failed, cable answered: not a drop
    ping(database, THU + 60, ok=False, conn="cable")
    ping(database, THU + 60, ok=False, conn="wifi")      # both failed: a drop
    rs = insights.rounds(database, "Johannesburg", 0)
    assert [(r[0], r[1]) for r in rs] == [(THU, True), (THU + 60, False)]
    assert [r[1] for r in insights.rounds(database, "Johannesburg", 0, "wifi")] == [False, False]


def test_drop_runs_and_gaps():
    rs = [(0, True), (60, False), (120, False), (180, True), (240, False), (2000, False)]
    assert insights.drop_runs(rs, 180) == [(60, 120), (240, 240), (2000, 2000)]   # a long gap ends a run


def test_weather_grid_and_worst_slot(settings, database):
    # Thursday 20:00 and 21:00 are slow, everything else fast.
    for day in range(3):
        for h in (8, 20, 21):
            ts = THU + day * 86400 + h * 3600 + 120
            slow = day == 0 and h in (20, 21)
            dbmod.insert(database, "speedtests", {"ts": ts, "status": "ok", "connection": "cable",
                                                  "download_mbps": 40.0 if slow else 250.0, "upload_mbps": 100.0})
    w = insights.weather(database, settings, 0, "download")
    assert len(w["cells"]) == 7 and all(len(r) == 24 for r in w["cells"])
    assert w["cells"][3][20] == {"v": 40.0, "n": 1}                    # Thursday is weekday 3
    assert w["cells"][4][8] == {"v": 250.0, "n": 1} and w["cells"][3][9] is None
    assert w["summary"]["text"] == "Your internet is usually slowest Thu 20:00–22:00"


def test_weather_drops_and_ping(settings, database):
    for i in range(60):
        ping(database, THU + 10 * 3600 + i * 60, ok=i >= 6, ms=8.0)      # 10% dropped on Thu 10:00
        ping(database, THU + 14 * 3600 + i * 60, ok=True, ms=20.0)
    w = insights.weather(database, settings, 0, "drops")
    assert w["cells"][3][10]["v"] == 10.0 and w["cells"][3][14]["v"] == 0.0
    assert w["summary"]["text"].startswith("Drops happen most often Thu 10:00")
    p = insights.weather(database, settings, 0, "ping")
    assert p["cells"][3][14]["v"] == 20.0 and p["summary"]["text"] == "Ping to Johannesburg is usually highest Thu 14:00–15:00"


def test_health_score_formula(settings, database):
    for i in range(100):
        ping(database, NOW - 3600 + i * 30, ok=i != 0, ms=15.0, jitter=2.0)    # 1% dropped
    dbmod.insert(database, "speedtests", {"ts": NOW - 600, "status": "ok", "connection": "cable", "download_mbps": 90.0})
    h = insights.health_score(database, settings, NOW)
    parts = {p["key"]: p for p in h["parts"]}
    assert not parts["download"]["used"] and parts["download"]["why_left_out"] == "package speed not set"
    assert (parts["ping"]["score"], parts["jitter"]["score"], parts["drops"]["score"]) == (100, 100, 50)
    # (25*100 + 15*100 + 30*50) / (25+15+30) = 78.6 -> 79, "fair"
    assert h["score"] == 79 and h["band"] == "fair" and h["connection"] == "cable"
    settings["network"] = {"package_download_mbps": 100, "package_upload_mbps": 50}
    h = insights.health_score(database, settings, NOW)
    # download 90% of package -> 100; (30*100 + 25*100 + 15*100 + 30*50) / 100 = 85
    assert h["score"] == 85 and h["band"] == "good"


def test_part_scores_are_straight_lines():
    assert insights.part_score(57.5, 15.0, 100.0) == 50
    assert insights.part_score(5.0, 15.0, 100.0) == 100 and insights.part_score(150.0, 15.0, 100.0) == 0
    assert insights.part_score(None, 1, 2) is None


def test_stats_and_records(settings, database):
    for i in range(30):
        ping(database, NOW - 1800 + i * 60, ok=not (10 <= i < 13), ms=4.0 + i % 3, conn="cable")
        ping(database, NOW - 1800 + i * 60, ok=not (10 <= i < 13), ms=9.0, conn="wifi")
    for conn, dl in (("cable", 250.0), ("wifi", 150.0)):
        dbmod.insert(database, "speedtests", {"ts": NOW - 900, "status": "ok", "connection": conn,
                                              "download_mbps": dl, "upload_mbps": dl / 2})
    s = insights.stats(database, settings, NOW - 86400)
    assert s["rounds"] == 30 and s["drops"] == 3 and s["uptime_pct"] == 90.0
    assert s["longest_drop_s"] == 180
    assert s["ping_median"] == 5.0 and s["download_median"] == 200.0
    assert s["wifi_vs_cable"]["cable_minus_wifi"]["download"] == 100.0
    assert s["package"]["download_pct"] is None
    r = insights.records(database, settings, NOW)
    assert r["fastest_download"]["mbps"] == 250.0 and r["lowest_ping"]["ms"] == 4.0
    assert r["current_streak"]["from_ts"] == NOW - 1800 + 12 * 60
    assert r["longest_clean"]["seconds"] == 1800 - 12 * 60


def test_endpoints_are_cached_and_checked(settings, database, tmp_path):
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    ping(database, NOW - 60)
    c = web.create_app(settings, now=lambda: NOW, version_fn=lambda: {"commit": None, "short": None, "tag": None,
                                                                      "dirty": None}).test_client()
    for url in ("/api/weather?range=30d&metric=ping", "/api/stats?range=7d&connection=cable", "/api/records",
                "/api/health-score"):
        a, b = c.get(url), c.get(url)
        assert a.status_code == 200 and a.headers["X-Cache"] == "miss" and b.headers["X-Cache"] == "hit", url
    assert c.get("/api/weather?metric=speed").status_code == 400
    assert c.get("/api/overview").get_json()["hottest_week"] is None


def test_failed_name_lookup_is_not_a_drop_when_others_answered(database):
    def lookup_fail(ts):
        dbmod.insert(database, "pings", {"ts": ts, "city": "Johannesburg", "host": "h", "connection": "cable",
                                         "status": "failed", "error": "could not look up h: [Errno -3] Temporary failure"})
    lookup_fail(THU)
    ping(database, THU, ok=True, city="London", ms=170.0)          # internet was up: not measured
    lookup_fail(THU + 60)
    ping(database, THU + 60, ok=False, city="London")              # everything failed: a real drop
    ping(database, THU + 120, ok=True)
    assert [(r[0], r[1]) for r in insights.rounds(database, "Johannesburg", 0)] == [(THU + 60, False), (THU + 120, True)]
