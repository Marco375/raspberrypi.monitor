import pytest

from collector import archive, config, db as dbmod, units
from web import app as web

H = 3600
NOW = 1_800_000_000 - (1_800_000_000 % H) + 1800      # half way through an hour
HOUR0 = NOW - NOW % H - 3 * H                          # start of the hour three hours ago


def add_system(db, ts, temp=50.0, cpu=10.0, throttled=0):
    dbmod.insert(db, "system_readings", {"ts": ts, "temp_c": temp, "cpu_pct": cpu, "throttled_raw": throttled,
                                         "mem_total": 100, "mem_available": 60, "swap_total": 0, "swap_used": 0,
                                         "disk_used": 10, "disk_free": 90})


def add_ping(db, ts, city="Johannesburg", conn="wifi", ms=8.0, status="ok"):
    dbmod.insert(db, "pings", {"ts": ts, "city": city, "host": "h", "connection": conn, "interface": "wlan0",
                               "status": status, "median_ms": ms if status == "ok" else None,
                               "min_ms": ms - 1 if status == "ok" else None, "max_ms": ms + 1 if status == "ok" else None,
                               "loss_pct": 0.0 if status == "ok" else 100.0, "jitter_ms": 0.5 if status == "ok" else None})


def fill(db):
    # 3 finished hours and the current one: a reading every 10 minutes, a ping round every 10 minutes
    for i in range(0, 4 * 6 - 3):
        ts = HOUR0 + i * 600
        add_system(db, ts, temp=40.0 + i, cpu=float(i), throttled=0x50000 if i == 7 else 0)
        add_ping(db, ts, ms=10.0 + i)
        add_ping(db, ts, city="London", ms=170.0 + i, status="failed" if i == 2 else "ok")


def test_summarise_finished_hours_only(database):
    fill(database)
    s, p = archive.summarise(database, NOW)
    assert s == 3 and p == 6                                     # 3 hours; 2 cities x 3 hours
    rows = [dict(r) for r in database.execute("SELECT * FROM system_hourly ORDER BY hour_ts")]
    assert [r["hour_ts"] for r in rows] == [HOUR0, HOUR0 + H, HOUR0 + 2 * H]
    first = rows[0]
    assert first["n"] == 6 and first["temp_n"] == 6
    assert first["temp_sum"] / first["temp_n"] == pytest.approx(42.5)  # 40..45
    assert first["temp_max"] == 45.0 and first["temp_min"] == 40.0
    assert first["mem_sum"] / first["mem_n"] == pytest.approx(40.0)
    assert rows[1]["throttled_any"] == 0x50000 and rows[0]["throttled_any"] == 0
    lon = dict(database.execute("SELECT * FROM ping_hourly WHERE city='London' AND hour_ts=?", (HOUR0,)).fetchone())
    assert lon["n"] == 6 and lon["ok_n"] == 5 and lon["ms_n"] == 5 and lon["loss_max"] == 100.0


def test_summarise_again_is_safe_and_picks_up_late_rows(database):
    fill(database)
    archive.summarise(database, NOW)
    add_system(database, HOUR0 + 2 * H + 3000, temp=99.0)       # landed late in the last finished hour
    s, _ = archive.summarise(database, NOW)
    assert s >= 1
    assert database.execute("SELECT COUNT(*) FROM system_hourly").fetchone()[0] == 3
    r = database.execute("SELECT n, temp_max FROM system_hourly WHERE hour_ts=?", (HOUR0 + 2 * H,)).fetchone()
    assert r["n"] == 7 and r["temp_max"] == 99.0
    # an hour later the current hour is finished and gets summarised too
    s, _ = archive.summarise(database, NOW + H)
    assert database.execute("SELECT MAX(hour_ts) FROM system_hourly").fetchone()[0] == HOUR0 + 3 * H


def test_nothing_to_summarise(database):
    assert archive.summarise(database, NOW) == (0, 0)
    assert archive.prune(database, NOW, 183) == (0, 0)


def test_prune_keeps_recent_and_unsummarised_detail(database):
    fill(database)
    # nothing is deleted before it's summarised, however old
    assert archive.prune(database, NOW + 400 * 86400, 183) == (0, 0)
    archive.summarise(database, NOW)
    # within keep_full_days: nothing deleted
    assert archive.prune(database, NOW, 183) == (0, 0)
    # long after: only the summarised hours go; the unsummarised current hour stays
    s, p = archive.prune(database, NOW + 400 * 86400, 183)
    assert s == 18 and p == 36
    left = database.execute("SELECT MIN(ts) FROM system_readings").fetchone()[0]
    assert left >= HOUR0 + 3 * H
    assert database.execute("SELECT COUNT(*) FROM system_hourly").fetchone()[0] == 3   # summaries stay


def test_prune_by_age(database):
    fill(database)
    archive.summarise(database, NOW)
    # keep 7 days, "now" is exactly 7 days after the second hour started: the oldest hour goes
    s, _ = archive.prune(database, HOUR0 + 7 * 86400 + H, 7)
    assert s == 6
    assert database.execute("SELECT MIN(ts) FROM system_readings").fetchone()[0] == HOUR0 + H


@pytest.mark.parametrize("summarised", [False, True])
def test_chart_series_match_the_detail(database, summarised):
    fill(database)
    if summarised:
        archive.summarise(database, NOW)
    since = HOUR0
    a = archive.system_series(database, since, H)
    b = dbmod.system_buckets(database, since, H)
    assert [r["t"] for r in a] == [r["t"] for r in b]
    for x, y in zip(a, b):
        for k in ("temp_c", "temp_max", "cpu_pct", "mem_pct", "disk_pct", "n"):
            assert x[k] == pytest.approx(y[k])
    pa = archive.ping_series(database, since, H)
    pb = dbmod.ping_buckets(database, since, H)
    key = lambda r: (r["t"], r["city"], r["connection"])
    assert sorted(map(key, pa)) == sorted(map(key, pb))
    pbm = {key(r): r for r in pb}
    for r in pa:
        assert r["ms"] == pytest.approx(pbm[key(r)]["ms"])
        assert r["loss"] == pbm[key(r)]["loss"] and r["n"] == pbm[key(r)]["n"]
    assert archive.ping_series(database, since, H, "cable") == []


def test_day_buckets_add_up(database):
    fill(database)
    archive.summarise(database, NOW)
    rows = archive.system_series(database, 0, 86400 * 365)
    assert len(rows) == 1 and rows[0]["n"] == 21
    assert rows[0]["temp_c"] == pytest.approx(sum(40.0 + i for i in range(21)) / 21)


def test_main_reports(settings, database, capsys):
    fill(database)
    archive.main(settings, now=lambda: NOW)
    assert "summarised 3 system hours" in capsys.readouterr().out


def test_units_and_settings(settings):
    u = units.render(settings)
    assert "OnCalendar=*-*-* *:03:30 Africa/Johannesburg" in u["pi-monitor-archive.timer"]
    assert "-m collector archive" in u["pi-monitor-archive.service"]
    assert "183 days" in u["pi-monitor-archive.service"]
    for bad in (3, 7.5, "183"):
        settings["archive"]["keep_full_days"] = bad
        with pytest.raises(config.SettingsError):
            config.validate(settings)
    settings["archive"]["keep_full_days"] = 183
    settings["archive"]["run_at"] = "3:30"
    with pytest.raises(config.SettingsError):
        config.validate(settings)


@pytest.mark.parametrize("path", ["/api/system/series?range=1y", "/api/pings?range=1y", "/api/speed?range=1y",
                                  "/api/system/series?range=30d", "/api/pings?range=7d&connection=wifi"])
def test_web_long_ranges(settings, database, tmp_path, path):
    fill(database)
    archive.summarise(database, NOW)
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    client = web.create_app(settings, now=lambda: NOW, jobs_fn=lambda: [], apt_fn=lambda: [],
                            os_fn=lambda: {}).test_client()
    r = client.get(path)
    assert r.status_code == 200
    body = r.get_json()
    if "series" in path:
        assert sum(x["n"] for x in body["rows"]) == 21
    assert client.get("/api/pings?range=2y").status_code == 400
