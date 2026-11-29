"""The Raspberry Pi Monitor site (tabs: Overview, System, Network, Events) and the JSON API
behind it. Read-only: nothing here changes the Pi."""

import contextlib
import hashlib
import ipaddress
import json
import threading
import time
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

from collector import archive, config, db as dbmod, health, sync, system

from . import geo, insights

# range: (span, chart bucket). 24 hours is drawn from the detailed readings; the longer ranges
# from the hourly summaries (plus detail for the hour not summarised yet). The buckets keep every
# chart line at or under about 500 points (24h: 288, 7d: 168, 30d: 240, 1y: 365), however many
# readings there are; each bucket also carries its lowest and highest value.
RANGES = {"24h": (24 * 3600, 300), "7d": (7 * 86400, 3600), "30d": (30 * 86400, 3 * 3600),
          "1y": (365 * 86400, 86400)}
# Chart data for the longer ranges is kept in memory this long and shared by every visitor. Those
# charts only gain a point an hour (or every 3 hours, or a day), so a few minutes old is fine.
LONG_RANGE_CACHE_SECONDS = 180
# Records look at every stored ping round, so they're worked out at most every 15 minutes.
RECORDS_CACHE_SECONDS = 900
# The ping map gets a new round every minute, so its answer is kept for just under that.
MAP_CACHE_SECONDS = 55
# The Events tab's per-day strip covers this many days.
EVENT_STRIP_DAYS = 30


def rounded(rows, places=2):
    """Chart rows with their decimals cut to `places` (the page shows at most 1 or 2). Long float
    tails were a third of the size of the chart data, and smaller answers arrive sooner over Wi-Fi."""
    return [{k: round(v, places) if isinstance(v, float) else v for k, v in r.items()} for r in rows]


class TTLCache:
    """A tiny in-memory cache: key -> (time made, value). The keys are a handful of
    (chart, range, connection) combinations, so it never grows beyond a few dozen small entries."""

    def __init__(self, seconds, clock=time.monotonic):
        self.seconds, self.clock = seconds, clock
        self._items = {}
        self._lock = threading.Lock()

    def get(self, key, make):
        """Returns (value, True) from the cache, or makes it, stores it and returns (value, False)."""
        with self._lock:
            hit = self._items.get(key)
        if hit and self.clock() - hit[0] < self.seconds:
            return hit[1], True
        value = make()
        with self._lock:
            self._items[key] = (self.clock(), value)
        return value, False


STATIC = Path(__file__).resolve().parent / "static"


# Each tab has its own address, so it can be bookmarked. All are served by the same page.
TABS = ("overview", "system", "network", "events")

# Icons served from the site root, because some browsers ask for them there unasked.
# Sources and generated files live in static/icons/ (tools/make_icons.py makes the PNG/ICO).
ROOT_ICONS = ("favicon.ico", "favicon.svg", "apple-touch-icon.png", "icon-192.png", "icon-512.png",
              "icon-maskable-512.png")
ICON_DIR = STATIC / "icons"
THEME = "#0f172a"
MANIFEST = {
    "id": "/", "name": "Pi Monitor", "short_name": "Pi Monitor", "start_url": "/", "scope": "/",
    "display": "standalone", "background_color": "#0f172a", "theme_color": THEME,
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}
# Keeps the site out of search engines. Caddy adds it too, on the public address.
ROBOTS = "noindex, nofollow"
# The dev site only answers the home network. [web] local_only_networks in its settings narrows
# this; without it, dev accepts the private ranges below (never the internet).
PRIVATE_NETWORKS = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7", "fe80::/10"]


def shell_version(chartjs_path):
    """A short fingerprint of the app shell (page, CSS, JS, Chart.js, icons, manifest, service worker).
    It goes into the service worker's cache name, so any change to those files makes browsers pick up
    a new worker and drop the old cache, without anyone having to bump a number by hand."""
    h = hashlib.sha256(json.dumps(MANIFEST, sort_keys=True).encode())
    files = [STATIC / n for n in ("index.html", "style.css", "app.js", "theme.js", "world-110m.json", "sw.js")]
    files += [ICON_DIR / n for n in ROOT_ICONS] + [Path(chartjs_path)]
    for f in files:
        with contextlib.suppress(OSError):
            h.update(f.name.encode() + f.read_bytes())
    return h.hexdigest()[:12]


def create_app(settings, db_path=None, now=time.time, jobs_fn=None, apt_fn=None, os_fn=None, clock=time.monotonic,
               version_fn=None):
    app = Flask(__name__, static_folder=None)
    env = config.environment(settings)
    # Which code this is (release tag or commit), read once at start-up; a deploy restarts the site.
    code_version = (version_fn or sync.version)()
    nets = settings["web"].get("local_only_networks") or (PRIVATE_NETWORKS if env == "dev" else [])
    local_only = [ipaddress.ip_network(n) for n in nets]
    cache = TTLCache(LONG_RANGE_CACHE_SECONDS, clock)
    records_cache = TTLCache(RECORDS_CACHE_SECONDS, clock)
    map_cache = TTLCache(MAP_CACHE_SECONDS, clock)
    tz = settings["schedule"]["timezone"]
    jobs_fn = jobs_fn or (lambda: system.job_status(tz))
    apt_fn = apt_fn or health.read_apt_history
    os_fn = os_fn or system.read_os
    db_path = db_path or config.db_path(settings)
    cities = [t["city"] for t in settings["ping"]["targets"]]
    version = shell_version(settings["web"]["chartjs_path"])

    @app.before_request
    def home_network_only():
        """Dev (or any site with local_only_networks) refuses requests from outside those networks."""
        if not local_only:
            return None
        try:
            addr = ipaddress.ip_address((request.remote_addr or "").split("%")[0])
        except ValueError:
            abort(403)
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        if not any(addr in n for n in local_only):
            abort(403, "this site is only open to the home network")
        return None

    @app.after_request
    def no_index(resp):
        resp.headers["X-Robots-Tag"] = ROBOTS
        return resp

    @contextlib.contextmanager
    def db():
        d = dbmod.connect(db_path)
        try:
            yield d
        finally:
            d.close()

    def arg_range():
        r = request.args.get("range", "24h")
        if r not in RANGES:
            abort(400, "range must be 24h, 7d, 30d or 1y")
        return (*RANGES[r], r == "24h")

    def chart_json(name, make):
        """Chart data as JSON. 24 hours is always made fresh; longer ranges come from the cache.
        X-Cache says which (handy when checking timings)."""
        key = (name, request.args.get("range", "24h"), request.args.get("connection") or "all")
        if key[1] == "24h":
            body, hit = make(), False
        else:
            body, hit = cache.get(key, make)
        resp = jsonify(body)
        resp.headers["X-Cache"] = "hit" if hit else "miss"
        return resp

    def arg_conn():
        c = request.args.get("connection") or None
        if c not in (None, "all", "wifi", "cable"):
            abort(400, "connection must be all, wifi or cable")
        return None if c in (None, "all") else c

    @app.get("/")
    @app.get("/<any(overview, system, network, events):tab>")
    def index(tab=None):
        return send_from_directory(STATIC, "index.html")

    def next_restart(jobs):
        return next((j["next"] for j in jobs if j["service"] == "pi-monitor-restart.service"), None)

    def system_now(d, jobs):
        row = dbmod.latest_system(d)
        if row:
            row = {**row, "throttle": system.decode_throttled(row.get("throttled_raw")),
                   "disk_pct": health.disk_pct(row), "mem_pct": health.mem_pct(row)}
        return row

    @app.get("/static/<path:name>")
    def static_file(name):
        return send_from_directory(STATIC, name)

    @app.get("/<any(%s):name>" % ", ".join(f'"{n}"' for n in ROOT_ICONS))
    def root_icon(name):
        return send_from_directory(ICON_DIR, name, max_age=86400)

    @app.get("/manifest.webmanifest")
    def manifest():
        return Response(json.dumps(MANIFEST, indent=1), mimetype="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        body = (STATIC / "sw.js").read_text(encoding="utf-8").replace("__SHELL_VERSION__", version)
        resp = Response(body, mimetype="text/javascript")
        # Always check for a new worker, so updates never get stuck behind an old copy.
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.get("/vendor/chart.js")
    def chartjs():
        return send_file(settings["web"]["chartjs_path"], mimetype="text/javascript", max_age=86400)

    @app.get("/api/latest")
    def latest():
        with db() as d:
            last, last_ok = dbmod.latest_speedtests(d)
            pings = dbmod.latest_pings(d, int(now()) - 86400)
        order = {c: i for i, c in enumerate(cities)}
        pings.sort(key=lambda p: (order.get(p["city"], 99), p["connection"] or ""))
        return jsonify(now=int(now()), speedtest=last, speedtest_ok=last_ok, pings=pings, cities=cities,
                       server=settings["speedtest"].get("server_note"),
                       server_id=settings["speedtest"]["server_id"], timezone=settings["schedule"]["timezone"])

    @app.get("/api/speed")
    def speed():
        span, _, _ = arg_range()
        conn = arg_conn()

        def make():
            with db() as d:
                points = dbmod.speed_points(d, int(now()) - span, conn)
            pkg_dl, pkg_ul = config.package_speed(settings)
            return {"points": points, "package": {"download": pkg_dl, "upload": pkg_ul}}
        return chart_json("speed", make)

    @app.get("/api/pings")
    def pings():
        span, bucket, detail = arg_range()
        conn = arg_conn()

        def make():
            with db() as d:
                rows = (dbmod.ping_buckets if detail else archive.ping_series)(d, int(now()) - span, bucket, conn)
            return {"bucket_seconds": bucket, "cities": cities, "rows": rounded(rows)}
        return chart_json("pings", make)

    def cached_json(key, make, store=None):
        body, hit = (store or cache).get(key, make)
        resp = jsonify(body)
        resp.headers["X-Cache"] = "hit" if hit else "miss"
        return resp

    # ---- internet weather, stats, records and health score (web/insights.py) ----

    @app.get("/api/weather")
    def weather():
        span, _, _ = arg_range()
        conn = arg_conn()
        metric = request.args.get("metric", "download")
        if metric not in insights.METRICS:
            abort(400, "metric must be download, ping or drops")

        def make():
            with db() as d:
                return insights.weather(d, settings, int(now()) - span, metric, conn)
        return cached_json(("weather", request.args.get("range", "24h"), conn, metric), make)

    @app.get("/api/stats")
    def stats():
        span, _, _ = arg_range()
        conn = arg_conn()

        def make():
            with db() as d:
                return insights.stats(d, settings, int(now()) - span, conn)
        return cached_json(("stats", request.args.get("range", "24h"), conn), make)

    @app.get("/api/records")
    def records():
        def make():
            with db() as d:
                return insights.records(d, settings, now())
        return cached_json(("records",), make, records_cache)

    @app.get("/api/health-score")
    def health_score():
        def make():
            with db() as d:
                return insights.health_score(d, settings, now())
        return cached_json(("health-score",), make)

    # ---- ping map and city cards (web/geo.py; S04-01, S04-02) ----

    @app.get("/api/map")
    def ping_map():
        conn = arg_conn()

        def make():
            with db() as d:
                return geo.map_data(d, settings, now(), conn)
        return cached_json(("map", conn), make, map_cache)

    # ---- chart markers: start-ups, restarts, failed and skipped speed tests (S04-03) ----

    @app.get("/api/markers")
    def markers():
        span, _, _ = arg_range()

        def make():
            since = int(now()) - span
            with db() as d:
                ev = health.build_events(d, "", tz, types={"startup", "restart", "speedtest"}, limit=None)
            keep = [{k: e[k] for k in ("ts", "type", "title", "detail")} for e in ev if e["ts"] >= since]
            keep.sort(key=lambda e: e["ts"])
            return {"markers": keep}
        return chart_json("markers", make)

    @app.get("/api/speedtests")
    def speedtests():
        limit = min(max(int(request.args.get("limit", 50)), 1), 500)
        with db() as d:
            return jsonify(rows=dbmod.recent_speedtests(d, limit))

    @app.get("/api/restarts")
    def restarts():
        with db() as d:
            return jsonify(rows=dbmod.recent_restarts(d))

    @app.get("/api/overview")
    def overview():
        t = int(now())
        jobs = jobs_fn()
        with db() as d:
            # Also catches a failed system-reading job, which can't note its own failure.
            system.note_failed_jobs(d, jobs)
            warns, _, last, pings = health.gather_warnings(settings, d, t)
            sysrow = system_now(d, jobs)
            _, last_ok = dbmod.latest_speedtests(d)
            hottest = insights.hottest_week(d, t)
        return jsonify(now=t, timezone=tz, system=sysrow, warnings=warns, speedtest=last, speedtest_ok=last_ok,
                       hottest_week=hottest,
                       pings=pings, ping_city=settings["warnings"]["ping_city"], next_restart=next_restart(jobs),
                       limits=settings["warnings"])

    @app.get("/api/system")
    def system_info():
        t = int(now())
        jobs = jobs_fn()
        with db() as d:
            sysrow = system_now(d, jobs)
            upd = dbmod.latest_updates(d)
        return jsonify(now=t, timezone=tz, system=sysrow, os=os_fn(), updates=upd, jobs=jobs,
                       next_restart=next_restart(jobs), limits=settings["warnings"])

    @app.get("/api/system/series")
    def system_series():
        span, bucket, detail = arg_range()

        def make():
            with db() as d:
                rows = (dbmod.system_buckets if detail else archive.system_series)(d, int(now()) - span, bucket)
            w = settings["warnings"]
            return {"bucket_seconds": bucket, "rows": rounded(rows),
                    "limits": {"temp_c": w["temp_c"], "disk_pct": w["disk_pct"]}}
        return chart_json("system", make)

    @app.get("/api/version")
    def api_version():
        """Environment, code version and (production) the latest sync check, for the footer and banners."""
        last = None
        if env == "production":
            with db() as d:
                last = sync.latest(d)
        return jsonify(environment=env, commit=code_version["commit"], short=code_version["short"],
                       tag=code_version["tag"], sync=last, controls_enabled=env == "production")

    @app.get("/api/events")
    def events():
        kind = request.args.get("type") or "all"
        if kind != "all" and kind not in health.EVENT_TYPES:
            abort(400, "unknown event type")
        day = request.args.get("day") or None
        if day is not None and not insights.is_date(day):
            abort(400, "day must be YYYY-MM-DD")
        with db() as d:
            ev = health.build_events(d, apt_fn(), tz, types=None if kind == "all" else {kind},
                                     limit=None if day else 200)
        if day:
            ev = [e for e in ev if insights.local_date(e["ts"], tz) == day][:200]
        return jsonify(types=health.EVENT_TYPES, events=ev, day=day)

    @app.get("/api/events/daily")
    def events_daily():
        """Events per day for the last EVENT_STRIP_DAYS days (the Pi's time zone), per type."""
        def make():
            with db() as d:
                ev = health.build_events(d, apt_fn(), tz, limit=None)
            return {**insights.events_per_day(ev, tz, now(), EVENT_STRIP_DAYS), "types": health.EVENT_TYPES}
        return cached_json(("events-daily",), make)

    return app


def main(settings):
    from waitress import serve
    from collector import restart
    w = settings["web"]
    try:
        database = dbmod.connect(config.db_path(settings))
        if config.environment(settings) == "production" and restart.record_boot(database, restart.boot_time()):
            print("noted the boot time of the last weekly restart")
        database.close()
    except OSError as e:
        print(f"couldn't note the boot time: {e}")
    print(f"web page on http://{w['host']}:{w['port']}/")
    serve(create_app(settings), host=w["host"], port=int(w["port"]), threads=4)
