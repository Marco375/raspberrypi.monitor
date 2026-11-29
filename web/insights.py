"""Internet weather, health score, stats and records (S03-03, S03-04).

All worked out on the Pi from readings already stored (nothing new is measured), and cached by
app.py, so each answer is computed at most once every few minutes whoever is looking.

Words used throughout:
- reference city: [warnings] ping_city (Johannesburg).
- round: one ping round to the reference city at one moment. Every connection that was up is
  pinged in the same round (same ts), so with "both connections" a round is all of them together.
- drop: a round in which nothing answered (no reply on any of the chosen connections, or no
  connection at all). Rounds where some packets were lost but some came back are not drops, and
  neither are rounds where only the name lookup failed while other cities answered (see rounds()).
- drop rate: drops / rounds. Uptime: 100% minus the drop rate.
"""

import datetime as dt
import statistics
from zoneinfo import ZoneInfo

from collector import archive, config

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
METRICS = {
    # metric: (label, unit, which end is better, minimum readings for the "usually worst" line)
    "download": ("Download speed", "Mbps", "higher", 1),
    "ping": ("Ping", "ms", "lower", 20),
    "drops": ("Drop rate", "%", "lower", 30),
}


# ---------------- reading the stored data ----------------

def _conn_clause(conn, col="connection"):
    return (f" AND {col}=?", [conn]) if conn else ("", [])


LOOKUP_FAILED = "could not look up"


def rounds(db, city, since, conn=None, until=None):
    """[(ts, answered, median_ms, jitter_ms)] per round to `city`, oldest first. With conn=None every
    connection counts (a round is answered if any connection got a reply; its ping is the lowest
    median of the connections that answered).

    A round that failed only because the target's name couldn't be looked up is left out as "not
    measured" when other cities in the same round got replies: the internet was up, only the
    lookup (the router's DNS) failed. "Others" means any city on any connection, so a cable round
    whose lookups all failed while Wi-Fi answered is left out too. If everything failed, it's a
    real drop and counts."""
    clause, args = _conn_clause(conn)
    q = ("SELECT ts, status, median_ms, jitter_ms, error FROM pings WHERE city=? AND ts>=?"
         + (" AND ts<?" if until else "") + clause + " ORDER BY ts")
    params = [city, since] + ([until] if until else []) + args
    out, cur = [], None
    for ts, status, ms, jit, err in db.execute(q, params):
        ok = status == "ok"
        lookup = not ok and (err or "").startswith(LOOKUP_FAILED)
        if cur is None or cur[0] != ts:
            if cur is not None:
                out.append(cur)
            cur = [ts, ok, ms if ok else None, jit if ok else None, lookup]
        else:
            cur[4] = cur[4] and lookup
            if ok and (cur[2] is None or (ms is not None and ms < cur[2])):
                cur[1], cur[2], cur[3] = True, ms, jit
    if cur is not None:
        out.append(cur)
    suspect = [r[0] for r in out if not r[1] and r[4]]
    others_ok = set()
    for i in range(0, len(suspect), 500):
        chunk = suspect[i:i + 500]
        others_ok.update(t for (t,) in db.execute(
            f"SELECT DISTINCT ts FROM pings WHERE status='ok' AND ts IN ({','.join('?' * len(chunk))})", chunk))
    return [tuple(r[:4]) for r in out if not (not r[1] and r[4] and r[0] in others_ok)]


def speed_tests(db, since, conn=None):
    clause, args = _conn_clause(conn)
    return [dict(r) for r in db.execute(
        "SELECT ts, connection, download_mbps, upload_mbps FROM speedtests WHERE status='ok' AND ts>=?"
        + clause + " ORDER BY ts", [since] + args)]


class LocalHours:
    """Unix time -> (weekday 0=Mon, hour) in the Pi's time zone, worked out once per hour."""

    def __init__(self, tz):
        self.zone, self.cache = ZoneInfo(tz), {}

    def __call__(self, ts):
        h = int(ts) // 3600
        if h not in self.cache:
            t = dt.datetime.fromtimestamp(h * 3600, self.zone)
            self.cache[h] = (t.weekday(), t.hour)
        return self.cache[h]


# ---------------- small helpers ----------------

def median(vals):
    return statistics.median(vals) if vals else None


def percentile(vals, p):
    """Nearest-rank percentile (p 0-100)."""
    if not vals:
        return None
    s = sorted(vals)
    k = max(0, min(len(s) - 1, int(round(p / 100 * len(s) + 0.5)) - 1))
    return s[k]


def drop_runs(rs, gap):
    """Stretches of consecutive drops: [(first drop ts, last drop ts)]. A gap with no rounds longer
    than `gap` seconds (Pi off) ends a stretch."""
    runs, start, last = [], None, None
    for ts, ok, *_ in rs:
        if start is not None and (ok or ts - last > gap):
            runs.append((start, last))
            start = None
        if not ok:
            if start is None:
                start = ts
            last = ts
    if start is not None:
        runs.append((start, last))
    return runs


def r1(v, places=1):
    return None if v is None else round(v, places)


# ---------------- internet weather (heatmap) ----------------

def weather(db, settings, since, metric, conn=None, now=None):
    """7 x 24 grid (weekday x hour of day, the Pi's time zone) of the average for that time slot."""
    label, unit, better, min_n = METRICS[metric]
    city = settings["warnings"]["ping_city"]
    local = LocalHours(settings["schedule"]["timezone"])
    acc = [[[0.0, 0] for _ in range(24)] for _ in range(7)]       # [sum, count]
    if metric == "download":
        for t in speed_tests(db, since, conn):
            if t["download_mbps"] is not None:
                d, h = local(t["ts"])
                acc[d][h][0] += t["download_mbps"]
                acc[d][h][1] += 1
    elif metric == "ping":
        # Per round, the best connection that answered (like the drops), so a lossy Wi-Fi link
        # doesn't drown out the cable when both are shown.
        for ts, ok, ms, _ in rounds(db, city, since, conn):
            if ok and ms is not None:
                d, h = local(ts)
                acc[d][h][0] += ms
                acc[d][h][1] += 1
    else:
        for ts, ok, *_ in rounds(db, city, since, conn):
            d, h = local(ts)
            acc[d][h][0] += 0 if ok else 100.0
            acc[d][h][1] += 1
    cells = [[{"v": r1(s / n, 2), "n": n} if n else None for s, n in row] for row in acc]
    vals = [c["v"] for row in cells for c in row if c]
    return {"metric": metric, "label": label, "unit": unit, "better": better, "city": city, "days": DAYS,
            "cells": cells, "min": min(vals) if vals else None, "max": max(vals) if vals else None,
            "summary": worst_window(cells, metric, city, min_n)}


def worst_window(cells, metric, city, min_n):
    """The 2-hour slot (same day) with the worst average, e.g. 'usually slowest Thu 20:00–22:00'."""
    better = METRICS[metric][2]
    best = None
    for d in range(7):
        for h in range(24):
            part = [(hh, cells[d][hh]) for hh in (h, h + 1) if hh < 24 and cells[d][hh]]
            n = sum(c["n"] for _, c in part)
            if not part or n < min_n:
                continue
            v = sum(c["v"] * c["n"] for _, c in part) / n
            # Worse average wins; on a tie, the slot with more readings (so 20:00–22:00 beats 20:00–21:00).
            worse = best is None or (v < best[0] if better == "higher" else v > best[0]) or (v == best[0] and n > best[4])
            if worse:
                best = (v, d, part[0][0], part[-1][0] + 1, n)
    if best is None:
        return {"text": "Not enough readings yet to tell when it's usually worst.", "day": None}
    v, d, a, b, _ = best
    if metric == "drops" and v == 0:
        return {"text": "No drops in this period.", "day": None}
    when = f"{DAYS[d]} {a:02d}:00–{b % 24:02d}:00" if b < 24 else f"{DAYS[d]} {a:02d}:00–24:00"
    text = {"download": f"Your internet is usually slowest {when}",
            "ping": f"Ping to {city} is usually highest {when}",
            "drops": f"Drops happen most often {when}"}[metric]
    return {"text": text, "day": DAYS[d], "from_hour": a, "to_hour": b, "value": r1(v, 2)}


# ---------------- stats strip ----------------

def stats(db, settings, since, conn=None, now=None):
    city = settings["warnings"]["ping_city"]
    gap = 3 * 60 * int(settings["schedule"]["ping_every_minutes"])
    rs = rounds(db, city, since, conn)
    n = len(rs)
    drops = sum(1 for r in rs if not r[1])
    runs = drop_runs(rs, gap)
    every = 60 * int(settings["schedule"]["ping_every_minutes"])
    longest = max(((b - a + every, a) for a, b in runs), default=None)
    pings = [r[2] for r in rs if r[1] and r[2] is not None]
    jitters = [r[3] for r in rs if r[1] and r[3] is not None]
    tests = speed_tests(db, since, conn)
    dl = [t["download_mbps"] for t in tests if t["download_mbps"] is not None]
    ul = [t["upload_mbps"] for t in tests if t["upload_mbps"] is not None]

    # Best / worst hour of day by average ping to the reference city.
    local = LocalHours(settings["schedule"]["timezone"])
    by_hour = [[0.0, 0] for _ in range(24)]
    for ts, ok, ms, _ in rs:
        if ok and ms is not None:
            h = local(ts)[1]
            by_hour[h][0] += ms
            by_hour[h][1] += 1
    hours = [(s / c, h) for h, (s, c) in enumerate(by_hour) if c >= 10]
    best_h = min(hours) if hours else None
    worst_h = max(hours) if hours else None

    # Wi-Fi vs cable, over the same period (always both, whatever connection is chosen).
    per = {}
    for c in ("wifi", "cable"):
        t = [x["download_mbps"] for x in speed_tests(db, since, c) if x["download_mbps"] is not None]
        p = [r[2] for r in rounds(db, city, since, c) if r[1] and r[2] is not None]
        per[c] = {"download": r1(statistics.fmean(t)) if t else None, "ping": r1(statistics.fmean(p)) if p else None,
                  "tests": len(t), "rounds": len(p)}
    diff = None
    if per["wifi"]["download"] is not None and per["cable"]["download"] is not None:
        diff = {"download": r1(per["cable"]["download"] - per["wifi"]["download"]),
                "ping": r1(per["cable"]["ping"] - per["wifi"]["ping"])
                if per["cable"]["ping"] is not None and per["wifi"]["ping"] is not None else None}

    pkg_dl, pkg_ul = config.package_speed(settings)
    med_dl, med_ul = median(dl), median(ul)
    return {
        "city": city, "rounds": n, "drops": drops,
        "uptime_pct": r1(100 * (n - drops) / n, 2) if n else None,
        "longest_drop_s": longest[0] if longest else 0, "longest_drop_ts": longest[1] if longest else None,
        "download_median": r1(med_dl), "upload_median": r1(med_ul), "tests": len(dl),
        "ping_median": r1(median(pings)), "ping_p95": r1(percentile(pings, 95)),
        "jitter_median": r1(median(jitters), 2),
        "best_hour": {"hour": best_h[1], "ms": r1(best_h[0])} if best_h else None,
        "worst_hour": {"hour": worst_h[1], "ms": r1(worst_h[0])} if worst_h else None,
        "wifi_vs_cable": {"per": per, "cable_minus_wifi": diff},
        "package": {"download": pkg_dl, "upload": pkg_ul,
                    "download_pct": r1(100 * med_dl / pkg_dl) if pkg_dl and med_dl is not None else None,
                    "upload_pct": r1(100 * med_ul / pkg_ul) if pkg_ul and med_ul is not None else None},
    }


# ---------------- records ----------------

def records(db, settings, now):
    city = settings["warnings"]["ping_city"]
    gap = 3 * 60 * int(settings["schedule"]["ping_every_minutes"])
    fast = db.execute("SELECT ts, connection, download_mbps FROM speedtests WHERE status='ok' "
                      "AND download_mbps IS NOT NULL ORDER BY download_mbps DESC, ts LIMIT 1").fetchone()
    low = db.execute("SELECT ts, connection, median_ms FROM pings WHERE city=? AND status='ok' "
                     "AND median_ms IS NOT NULL ORDER BY median_ms, ts LIMIT 1", (city,)).fetchone()
    # Older than the detail kept (archive.keep_full_days), only hourly averages remain.
    low_h = db.execute("SELECT hour_ts, connection, ms_sum/ms_n FROM ping_hourly WHERE city=? AND ms_n>0 "
                       "ORDER BY ms_sum/ms_n LIMIT 1", (city,)).fetchone()
    lowest = None
    if low:
        lowest = {"ms": r1(low[2]), "ts": low[0], "connection": low[1]}
    if low_h and (lowest is None or low_h[2] < lowest["ms"]):
        lowest = {"ms": r1(low_h[2]), "ts": low_h[0], "connection": low_h[1] or None}

    rs = rounds(db, city, 0)
    first = rs[0][0] if rs else None
    runs = drop_runs(rs, gap)
    # A run with no drops goes from the end of one drop to the start of the next. Gaps with no
    # readings (Pi off or restarting) don't break it.
    edges = [first] + [x for a, b in runs for x in (a, b)] + [int(now)]
    clean = [(edges[i + 1] - edges[i], edges[i]) for i in range(0, len(edges) - 1, 2)] if first else []
    longest = max(clean, default=None)
    since_last = runs[-1][1] if runs else first
    return {
        "city": city,
        "fastest_download": {"mbps": r1(fast[2]), "ts": fast[0], "connection": fast[1]} if fast else None,
        "lowest_ping": lowest,
        "longest_clean": {"seconds": longest[0], "from_ts": longest[1]} if longest else None,
        "current_streak": {"seconds": int(now) - since_last, "from_ts": since_last} if since_last else None,
        "since_ts": first,
    }


# ---------------- health score ----------------

# Each part scores 0-100 on a straight line between "bad" (0) and "good" (100), then the parts are
# combined as a weighted average. Parts with no data (or no package speed set) are left out and the
# remaining weights count proportionally.
SCORE_PARTS = {
    #           weight, good, bad
    "download": (30, 90.0, 50.0),   # median download as % of the package speed
    "ping":     (25, 15.0, 100.0),  # median ping to the reference city, ms
    "jitter":   (15, 2.0, 20.0),    # median jitter, ms
    "drops":    (30, 0.0, 2.0),     # drop rate, %
}


def part_score(value, good, bad):
    if value is None:
        return None
    frac = (value - bad) / (good - bad)
    return round(100 * max(0.0, min(1.0, frac)))


def health_score(db, settings, now):
    """0-100 for the last 24 hours, on the main connection (cable if it was used in that time,
    otherwise Wi-Fi). See SCORE_PARTS and the report S03 Part 5 for the formula."""
    since = int(now) - 86400
    city = settings["warnings"]["ping_city"]
    conn = "cable" if db.execute("SELECT 1 FROM pings WHERE city=? AND connection='cable' AND ts>=? LIMIT 1",
                                 (city, since)).fetchone() else "wifi"
    rs = rounds(db, city, since, conn)
    pings = [r[2] for r in rs if r[1] and r[2] is not None]
    jit = [r[3] for r in rs if r[1] and r[3] is not None]
    dl = [t["download_mbps"] for t in speed_tests(db, since, conn) if t["download_mbps"] is not None]
    pkg_dl, _ = config.package_speed(settings)
    values = {
        "download": (100 * median(dl) / pkg_dl) if pkg_dl and dl else None,
        "ping": median(pings),
        "jitter": median(jit),
        "drops": (100 * sum(1 for r in rs if not r[1]) / len(rs)) if rs else None,
    }
    labels = {"download": "Download vs package", "ping": f"Ping to {city}", "jitter": "Jitter", "drops": "Drops"}
    units = {"download": "% of package", "ping": "ms", "jitter": "ms", "drops": "% of rounds"}
    parts, total, weights = [], 0.0, 0
    for k, (w, good, bad) in SCORE_PARTS.items():
        s = part_score(values[k], good, bad)
        why = None
        if k == "download" and not pkg_dl:
            why = "package speed not set"
        elif s is None:
            why = "no readings"
        parts.append({"key": k, "label": labels[k], "value": r1(values[k], 2), "unit": units[k], "score": s,
                      "weight": w, "used": s is not None, "why_left_out": why})
        if s is not None:
            total += w * s
            weights += w
    score = round(total / weights) if weights else None
    band = None if score is None else "good" if score >= 80 else "fair" if score >= 50 else "poor"
    return {"score": score, "band": band, "connection": conn, "parts": parts, "hours": 24,
            "rounds": len(rs), "tests": len(dl)}


# ---------------- Pi vitals ----------------

def hottest_week(db, now):
    """Highest processor temperature in the last 7 days: (°C, Unix time of the hour or reading)."""
    since = int(now) - 7 * 86400
    a = db.execute("SELECT temp_max, hour_ts FROM system_hourly WHERE hour_ts>=? AND temp_max IS NOT NULL "
                   "ORDER BY temp_max DESC LIMIT 1", (since,)).fetchone()
    last = archive.last_summarised_hour(db)
    live_from = since if last is None else max(since, last + 3600)
    b = db.execute("SELECT temp_c, ts FROM system_readings WHERE ts>=? AND temp_c IS NOT NULL "
                   "ORDER BY temp_c DESC LIMIT 1", (live_from,)).fetchone()
    best = max((x for x in (a, b) if x), key=lambda x: x[0], default=None)
    return {"temp_c": r1(best[0]), "ts": best[1]} if best else None


# ---------------- events per day (Events tab strip, S04-03) ----------------

def is_date(s):
    try:
        dt.date.fromisoformat(s)
        return len(s) == 10
    except (TypeError, ValueError):
        return False


def local_date(ts, tz):
    """'YYYY-MM-DD' of a Unix time in the Pi's time zone."""
    return dt.datetime.fromtimestamp(int(ts), ZoneInfo(tz)).date().isoformat()


def events_per_day(events, tz, now, days=30):
    """[{date, counts: {type: n}, total}] for the last `days` days, oldest first, today included."""
    today = dt.datetime.fromtimestamp(int(now), ZoneInfo(tz)).date()
    dates = [(today - dt.timedelta(days=days - 1 - i)).isoformat() for i in range(days)]
    per = {d: {} for d in dates}
    for e in events:
        d = local_date(e["ts"], tz)
        if d in per:
            per[d][e["type"]] = per[d].get(e["type"], 0) + 1
    return {"days": [{"date": d, "counts": per[d], "total": sum(per[d].values())} for d in dates],
            "max": max((sum(c.values()) for c in per.values()), default=0)}
