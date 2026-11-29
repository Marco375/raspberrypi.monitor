"""The world ping map and the Network city cards (S04-01, S04-02).

Where each city is, where Home is, and each city's status against its usual, worked out from the
pings already stored (nothing new is measured). app.py serves it as /api/map and caches it.

Status (S04-02), against the usual (the median of the last [warnings] ping_baseline_hours on the
same connection, as for the Overview ping warning):
- grey ("unknown"): the latest reading is older than STALE_INTERVALS ping intervals, or there are
  fewer than ping_baseline_min_readings readings to work out a usual;
- red ("poor"): ping_rise_ms or more above usual, 2 or more pings lost, or no reply;
- amber ("fair"): FAIR_RISE_MS or more above usual, or 1 ping lost;
- green ("good"): anything else.
On the dev site (no pings run there) "older than" is judged against the newest ping in its
database instead of the clock, so the review shows real colours.
"""

from collector import config, db as dbmod

from .insights import LOOKUP_FAILED

# City-level positions only (the site and the repo are public). name: (lat, lon, place shown).
CITIES = {
    "Johannesburg": (-26.20, 28.05, "Johannesburg"),
    "Cape Town": (-33.92, 18.42, "Cape Town"),
    "London": (51.51, -0.13, "London"),
    "Frankfurt": (50.11, 8.68, "Frankfurt"),
    "Amsterdam": (52.37, 4.90, "Amsterdam"),
    "Virginia": (39.04, -77.49, "Ashburn, Virginia"),
    "California": (37.34, -121.89, "San Jose, California"),
    "Toronto": (43.65, -79.38, "Toronto"),
}
# Home is shown at city level: Johannesburg, unless [map] home_lat / home_lon / home_label say otherwise.
HOME = (-26.20, 28.05, "Home")
FAIR_RISE_MS = 10
STALE_INTERVALS = 3
STATUS_TEXT = {"good": "Good", "fair": "Slower than usual", "poor": "Poor", "unknown": "Unknown"}


def home(settings):
    m = settings.get("map") or {}
    return {"lat": float(m.get("home_lat", HOME[0])), "lon": float(m.get("home_lon", HOME[1])),
            "label": str(m.get("home_label") or HOME[2])}


def city_place(target):
    """(lat, lon, place) for a ping target: its own lat / lon if set, else the built-in table, else None."""
    known = CITIES.get(target["city"])
    if target.get("lat") is not None and target.get("lon") is not None:
        return float(target["lat"]), float(target["lon"]), known[2] if known else target["city"]
    return known


def main_connection(db, settings, since):
    """The health score's main connection: cable if the reference city was pinged over cable since
    `since`, otherwise Wi-Fi."""
    city = settings["warnings"]["ping_city"]
    return "cable" if db.execute("SELECT 1 FROM pings WHERE city=? AND connection='cable' AND ts>=? LIMIT 1",
                                 (city, since)).fetchone() else "wifi"


def lost_pings(row):
    """Pings lost in a round: sent - received, or from the loss % if only that was stored."""
    if row.get("sent") is not None and row.get("received") is not None:
        return max(0, int(row["sent"]) - int(row["received"]))
    if row.get("loss_pct") is not None and row.get("sent"):
        return round(row["loss_pct"] / 100 * row["sent"])
    return 0


def measured_latest(db, row):
    """The latest round that was really measured. A round that failed only because the target's
    name couldn't be looked up, while other pings in the same round got replies, is "not measured"
    (the router's DNS, not the line; same rule as the drops in S03-03), so the round before it is
    used. Returns (row, ts of the skipped round or None)."""
    def lookup_only(r):
        return (r["status"] != "ok" and (r.get("error") or "").startswith(LOOKUP_FAILED)
                and db.execute("SELECT 1 FROM pings WHERE ts=? AND status='ok' LIMIT 1", (r["ts"],)).fetchone())
    if row is None or not lookup_only(row):
        return row, None
    for r in db.execute("SELECT * FROM pings WHERE city=? AND connection IS ? AND ts<? ORDER BY ts DESC LIMIT 10",
                        (row["city"], row["connection"], row["ts"])):
        r = dict(r)
        if not lookup_only(r):
            return r, row["ts"]
    return None, row["ts"]


def judge(settings, latest, usual, n_usual, ref_now):
    """(status, reason) for one city on one connection. latest: the newest ping row or None."""
    w = settings["warnings"]
    every = 60 * int(settings["schedule"]["ping_every_minutes"])
    if latest is None or ref_now - latest["ts"] > STALE_INTERVALS * every:
        return "unknown", "stale"
    if usual is None or n_usual < int(w["ping_baseline_min_readings"]):
        return "unknown", "no_usual"
    no_reply = latest["status"] != "ok" or latest.get("median_ms") is None
    lost = lost_pings(latest)
    if no_reply:
        return "poor", "no_reply"
    diff = latest["median_ms"] - usual
    if lost >= 2:
        return "poor", "loss"
    if diff >= float(w["ping_rise_ms"]):
        return "poor", "rise"
    if lost == 1:
        return "fair", "loss"
    if diff >= FAIR_RISE_MS:
        return "fair", "rise"
    return "good", "ok"


def sparkline(db, city, conn, ref_now, hours=24):
    """`hours` hourly medians-of-the-round averages, oldest first (None for an hour with no reply)."""
    start = (int(ref_now) // 3600 - hours + 1) * 3600
    rows = db.execute(
        "SELECT (ts/3600)*3600 AS h, AVG(median_ms) FROM pings INDEXED BY pings_ts WHERE ts>=? AND city=? "
        "AND connection IS ? AND status='ok' GROUP BY h", (start, city, conn)).fetchall()
    by = {h: ms for h, ms in rows}
    return [None if by.get(start + i * 3600) is None else round(by[start + i * 3600], 1) for i in range(hours)]


def map_data(db, settings, now, connection=None):
    """Everything the map and the city cards need. connection: 'wifi', 'cable' or None (the main one)."""
    w = settings["warnings"]
    dev = config.environment(settings) == "dev"
    newest = db.execute("SELECT MAX(ts) FROM pings").fetchone()[0]
    # Dev runs no pings: judge "how old" against its newest ping, not the clock.
    ref_now = int(newest) if dev and newest else int(now)
    conn = connection or main_connection(db, settings, ref_now - 86400)
    since = ref_now - int(w["ping_baseline_hours"]) * 3600
    latest = {p["city"]: p for p in dbmod.latest_pings(db, ref_now - 86400) if p["connection"] == conn}
    every = 60 * int(settings["schedule"]["ping_every_minutes"])
    cities, missing = [], []
    for t in settings["ping"]["targets"]:
        place = city_place(t)
        if place is None:
            missing.append(t["city"])
            continue
        row, skipped = measured_latest(db, latest.get(t["city"]))
        usual, n = dbmod.ping_baseline(db, t["city"], conn, since)
        status, reason = judge(settings, row, usual, n, ref_now)
        ms = row.get("median_ms") if row and row["status"] == "ok" else None
        cities.append({
            "city": t["city"], "place": place[2], "where": t.get("where") or "", "lat": place[0], "lon": place[1],
            "connection": conn, "status": status, "status_text": STATUS_TEXT[status], "reason": reason,
            "latest": None if row is None else {
                "ts": row["ts"], "ms": None if ms is None else round(ms, 1), "ok": row["status"] == "ok",
                "loss_pct": row.get("loss_pct"), "lost": lost_pings(row), "sent": row.get("sent"),
                "jitter_ms": None if row.get("jitter_ms") is None else round(row["jitter_ms"], 2),
                "error": row.get("error")},
            "lookup_failed_ts": skipped,
            "usual": None if usual is None else round(usual, 1), "usual_readings": n,
            "diff": None if ms is None or usual is None else round(ms - usual, 1),
            "spark": sparkline(db, t["city"], conn, ref_now),
        })
    return {
        "as_of": ref_now, "now": int(now), "newest_ping": newest, "judged_against": "newest ping" if dev else "clock",
        "connection": conn, "chosen": connection or "main", "home": home(settings), "cities": cities, "missing": missing,
        "stale_after_s": STALE_INTERVALS * every,
        "rules": {"fair_rise_ms": FAIR_RISE_MS, "poor_rise_ms": float(w["ping_rise_ms"]),
                  "min_readings": int(w["ping_baseline_min_readings"]), "baseline_hours": int(w["ping_baseline_hours"])},
    }
