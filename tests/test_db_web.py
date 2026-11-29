from collector import archive, config, db as dbmod, units, upnp
from web import app as web

NOW = 1_800_000_000

DESCRIPTION = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
 <device><deviceType>urn:schemas-upnp-org:device:InternetGatewayDevice:1</deviceType>
  <deviceList><device><deviceType>urn:schemas-upnp-org:device:WANDevice:1</deviceType>
   <serviceList><service>
     <serviceType>urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1</serviceType>
     <controlURL>/upnp/control/WANCommonIFC1</controlURL>
   </service></serviceList>
  </device></deviceList>
 </device>
</root>"""


def fill(database, wifi, cable):
    for i in range(12):
        for c, ms in ((wifi, 8.0), (cable, 4.0)):
            for city, base in (("Johannesburg", 0), ("London", 170)):
                dbmod.insert(database, "pings", {**c.fields(), "ts": NOW - 3600 + i * 300, "city": city,
                                                 "host": "h", "status": "ok", "median_ms": ms + base,
                                                 "loss_pct": 0.0, "method": "icmp"})
    dbmod.insert(database, "speedtests", {**wifi.fields(), "ts": NOW - 7200, "status": "ok", "download_mbps": 80.0,
                                          "upload_mbps": 40.0, "latency_ms": 7.0, "server_name": "Afrihost"})
    dbmod.insert(database, "speedtests", {**cable.fields(), "ts": NOW - 7100, "status": "ok", "download_mbps": 95.0,
                                          "upload_mbps": 48.0, "latency_ms": 4.0, "server_name": "Afrihost"})
    dbmod.insert(database, "speedtests", {**wifi.fields(), "ts": NOW - 60, "status": "skipped",
                                          "reason": "skipped – network busy", "busy_method": "router",
                                          "busy_detail": "router traffic 25 Mbps", "busy_checks": 5})


def test_save_and_read(database, wifi, cable):
    fill(database, wifi, cable)
    last, last_ok = dbmod.latest_speedtests(database)
    assert last["status"] == "skipped" and last_ok["download_mbps"] == 95.0
    latest = dbmod.latest_pings(database, NOW - 86400)
    assert len(latest) == 4                       # 2 cities x 2 connections
    med, n = dbmod.ping_baseline(database, "Johannesburg", "wifi", NOW - 86400)
    assert med == 8.0 and n == 12
    assert [p["connection"] for p in dbmod.speed_points(database, NOW - 86400)] == ["wifi", "cable"]
    assert len(dbmod.speed_points(database, NOW - 86400, "cable")) == 1
    b = dbmod.ping_buckets(database, NOW - 86400, 3600, "wifi")
    assert {r["connection"] for r in b} == {"wifi"} and all(r["n"] >= 1 for r in b)
    assert dbmod.recent_speedtests(database)[0]["reason"] == "skipped – network busy"


def test_database_survives_reconnect(settings, database, wifi):
    dbmod.insert(database, "pings", {**wifi.fields(), "ts": NOW, "city": "Johannesburg", "host": "h", "status": "ok"})
    database.close()
    again = dbmod.connect(config.db_path(settings))     # schema creation must not wipe data
    assert again.execute("SELECT COUNT(*) FROM pings").fetchone()[0] == 1
    again.close()


def test_web_api(settings, database, wifi, cable, tmp_path):
    fill(database, wifi, cable)
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    client = web.create_app(settings, now=lambda: NOW).test_client()

    r = client.get("/")
    assert r.status_code == 200 and b"Raspberry Pi Monitor" in r.data
    assert client.get("/vendor/chart.js").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    d = client.get("/api/latest").get_json()
    assert d["speedtest"]["status"] == "skipped" and d["speedtest_ok"]["download_mbps"] == 95.0
    assert [p["city"] for p in d["pings"]][:2] == ["Johannesburg", "Johannesburg"]

    d = client.get("/api/speed?range=7d&connection=wifi").get_json()
    assert [p["download_mbps"] for p in d["points"]] == [80.0]
    d = client.get("/api/pings?range=24h&connection=all").get_json()
    assert d["bucket_seconds"] == 300 and {r["connection"] for r in d["rows"]} == {"wifi", "cable"}
    d = client.get("/api/speedtests").get_json()
    assert len(d["rows"]) == 3
    assert client.get("/api/speed?range=1y").status_code == 200
    assert client.get("/api/speed?range=2y").status_code == 400


def test_upnp_description_parsing():
    url = upnp.control_url(DESCRIPTION, "http://192.0.2.1:1900/desc.xml")
    assert url == "http://192.0.2.1:1900/upnp/control/WANCommonIFC1"
    assert upnp.soap_value("<r><NewTotalBytesReceived>2888256208</NewTotalBytesReceived></r>",
                           "NewTotalBytesReceived") == 2888256208


def test_units_follow_settings(settings):
    u = units.render(settings, app_dir="/home/pi/dev/pi-monitor/production")
    assert "OnCalendar=*-*-* *:00/1:00" in u["pi-monitor-ping.timer"]
    assert "pings every minute" in u["pi-monitor-ping.timer"]
    assert "OnCalendar=*-*-* 00/4:02:00" in u["pi-monitor-speedtest.timer"]
    assert "AmbientCapabilities=CAP_NET_RAW" in u["pi-monitor-speedtest.service"]
    assert "/home/pi/dev/pi-monitor/production/.venv/bin/python -m web" in u["pi-monitor-web.service"]
    settings["schedule"]["ping_every_minutes"] = 10
    assert "*:00/10:00" in units.render(settings)["pi-monitor-ping.timer"]


def test_web_shows_server_per_test_and_time_zone(settings, database, wifi, cable, tmp_path):
    fill(database, wifi, cable)
    dbmod.insert(database, "speedtests", {**wifi.fields(), "ts": NOW - 30, "status": "ok", "download_mbps": 150.0,
                                          "upload_mbps": 5.0, "server_id": 21439, "server_name": "rain",
                                          "server_location": "Johannesburg"})
    database.execute("UPDATE speedtests SET server_id=12286 WHERE server_name='Afrihost'")
    database.commit()
    client = web.create_app(settings, now=lambda: NOW).test_client()
    d = client.get("/api/latest").get_json()
    assert d["timezone"] == "Africa/Johannesburg" and d["server_id"] == settings["speedtest"]["server_id"]
    rows = client.get("/api/speedtests").get_json()["rows"]
    assert {(r["server_id"], r["server_name"]) for r in rows if r["status"] == "ok"} == {(21439, "rain"), (12286, "Afrihost")}
    pts = client.get("/api/speed?range=24h").get_json()["points"]
    assert [p["server_id"] for p in pts] == [12286, 12286, 21439]
    assert client.get("/api/restarts").get_json() == {"rows": []}


def test_icons_manifest_service_worker_and_noindex(settings, tmp_path):
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    client = web.create_app(settings, now=lambda: NOW).test_client()

    page = client.get("/system")
    for tag in (b'<meta name="robots" content="noindex, nofollow">', b'href="/favicon.ico?v=2" sizes="32x32"',
                b'href="/favicon.svg?v=2" type="image/svg+xml"', b'rel="apple-touch-icon" href="/apple-touch-icon.png?v=2"',
                b'rel="manifest" href="/manifest.webmanifest"', b'name="theme-color" content="#0f172a"'):
        assert tag in page.data

    # Every response says noindex, including errors, API and images.
    for url in ("/", "/api/latest", "/favicon.ico", "/static/style.css", "/nothing-here", "/sw.js"):
        assert client.get(url).headers.get("X-Robots-Tag") == "noindex, nofollow", url

    for name, kind in (("favicon.ico", "image/"), ("favicon.svg", "image/svg+xml"), ("apple-touch-icon.png", "image/png"),
                       ("icon-192.png", "image/png"), ("icon-512.png", "image/png"), ("icon-maskable-512.png", "image/png")):
        r = client.get(f"/{name}?v=2")
        assert r.status_code == 200 and r.content_type.startswith(kind), name

    r = client.get("/manifest.webmanifest")
    assert r.content_type.startswith("application/manifest+json")
    m = r.get_json(force=True)
    assert (m["id"], m["start_url"], m["scope"], m["display"]) == ("/", "/", "/", "standalone")
    assert {i["purpose"] for i in m["icons"]} == {"any", "maskable"}
    for icon in m["icons"]:
        assert client.get(icon["src"]).status_code == 200

    r = client.get("/sw.js")
    assert r.status_code == 200 and r.content_type.startswith("text/javascript")
    assert b"__SHELL_VERSION__" not in r.data and r.headers["Cache-Control"] == "no-cache"
    assert client.get("/robots.txt").status_code == 404  # nothing blocks crawlers (they must see the noindex)


def test_shell_version_changes_with_files(tmp_path):
    a, b = tmp_path / "a.js", tmp_path / "b.js"
    a.write_text("one")
    b.write_text("two")
    assert web.shell_version(a) != web.shell_version(b)


# ---- long ranges: min/max per bucket, point limit, cache, index use (no-freeze work) ----

def _web(settings, tmp_path, **kw):
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    return web.create_app(settings, now=lambda: NOW, **kw).test_client()


def test_buckets_keep_lowest_and_highest(settings, database, wifi):
    for i, (ms, lo, hi) in enumerate(((10.0, 9.0, 11.0), (50.0, 12.0, 400.0), (12.0, 2.0, 13.0))):
        dbmod.insert(database, "pings", {**wifi.fields(), "ts": NOW - 600 + i * 60, "city": "Johannesburg", "host": "h",
                                         "status": "ok", "median_ms": ms, "min_ms": lo, "max_ms": hi, "loss_pct": 0.0})
    rows = dbmod.ping_buckets(database, NOW - 3600, 3600)
    assert len(rows) == 1 and (rows[0]["ms_min"], rows[0]["ms_max"]) == (2.0, 400.0)
    rows = archive.ping_series(database, NOW - 7 * 86400, 3600)
    assert (rows[0]["ms_min"], rows[0]["ms_max"]) == (2.0, 400.0)
    for i, (t, cpu) in enumerate(((40.0, 5.0), (70.0, 95.0), (45.0, 10.0))):
        dbmod.insert(database, "system_readings", {"ts": NOW - 600 + i * 10, "temp_c": t, "cpu_pct": cpu,
                                                   "mem_total": 100, "mem_available": 60 - i * 10,
                                                   "disk_used": 10, "disk_free": 90})
    for rows in (dbmod.system_buckets(database, NOW - 3600, 3600), archive.system_series(database, NOW - 7 * 86400, 3600)):
        r = rows[0]
        assert (r["temp_min"], r["temp_max"], r["cpu_max"]) == (40.0, 70.0, 95.0)
        assert round(r["mem_max"]) == 60 and round(r["disk_max"]) == 10


def test_no_chart_line_gets_more_than_500_points():
    for span, bucket in web.RANGES.values():
        assert span // bucket <= 500


def test_ping_queries_use_the_time_index(database):
    plan = " ".join(r[3] for r in database.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM pings WHERE id IN (SELECT MAX(id) FROM pings INDEXED BY pings_ts "
        "WHERE ts>=? GROUP BY city, connection)", (NOW,)))
    assert "pings_ts" in plan
    plan = " ".join(r[3] for r in database.execute(
        "EXPLAIN QUERY PLAN SELECT city, connection, (ts/300)*300 AS t, AVG(median_ms) FROM pings INDEXED BY pings_ts "
        "WHERE ts>=? AND connection IS NOT NULL GROUP BY city, connection, t ORDER BY t", (NOW,)))
    assert "SEARCH pings USING INDEX pings_ts" in plan


def test_long_ranges_are_cached_for_a_few_minutes(settings, database, wifi, cable, tmp_path):
    fill(database, wifi, cable)
    clock = [1000.0]
    client = _web(settings, tmp_path, clock=lambda: clock[0])
    first = client.get("/api/pings?range=7d&connection=all")
    assert first.headers["X-Cache"] == "miss"
    dbmod.insert(database, "pings", {**wifi.fields(), "ts": NOW - 30, "city": "Johannesburg", "host": "h",
                                     "status": "ok", "median_ms": 999.0, "loss_pct": 0.0})
    again = client.get("/api/pings?range=7d&connection=all")
    assert again.headers["X-Cache"] == "hit" and again.get_json() == first.get_json()
    assert client.get("/api/pings?range=7d&connection=wifi").headers["X-Cache"] == "miss"  # own entry
    assert client.get("/api/pings?range=24h").headers["X-Cache"] == "miss"                 # never cached
    assert client.get("/api/pings?range=24h").headers["X-Cache"] == "miss"
    clock[0] += web.LONG_RANGE_CACHE_SECONDS + 1
    later = client.get("/api/pings?range=7d&connection=all")
    assert later.headers["X-Cache"] == "miss" and later.get_json() != first.get_json()
    for url in ("/api/system/series?range=30d", "/api/speed?range=30d"):
        assert client.get(url).headers["X-Cache"] == "miss" and client.get(url).headers["X-Cache"] == "hit"


def test_chart_rows_are_rounded():
    assert web.rounded([{"t": 1, "ms": 12.345678, "city": "X", "n": 3}]) == [{"t": 1, "ms": 12.35, "city": "X", "n": 3}]
