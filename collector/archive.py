"""Archive: hourly summaries of the system readings and pings, and clean-up of old detail.

Every hour (pi-monitor-archive.timer) each finished hour is summarised into system_hourly and
ping_hourly, which are kept for good (a few MB a year). Detailed readings older than
archive.keep_full_days are then deleted, but only once their hour has been summarised.

The two tables are created with the others in db.py. Summaries store sums and counts rather than averages, so they can be added up again exactly
into days or weeks for the charts.
"""

import time

from . import config, db as dbmod

HOUR = 3600


# One row per hour from the detailed readings. Used to fill the summaries, and by the charts
# for the hours that aren't summarised yet (the current one).
SYSTEM_HOURS = """
SELECT (ts/3600)*3600 AS hour_ts, COUNT(*) AS n,
       SUM(temp_c) AS temp_sum, COUNT(temp_c) AS temp_n, MAX(temp_c) AS temp_max, MIN(temp_c) AS temp_min,
       SUM(cpu_pct) AS cpu_sum, COUNT(cpu_pct) AS cpu_n, MAX(cpu_pct) AS cpu_max,
       SUM(100.0*(mem_total-mem_available)/mem_total) AS mem_sum,
       COUNT(100.0*(mem_total-mem_available)/mem_total) AS mem_n,
       MAX(100.0*(mem_total-mem_available)/mem_total) AS mem_max,
       SUM(100.0*swap_used/NULLIF(swap_total,0)) AS swap_sum, COUNT(100.0*swap_used/NULLIF(swap_total,0)) AS swap_n,
       SUM(100.0*disk_used/(disk_used+disk_free)) AS disk_sum, COUNT(100.0*disk_used/(disk_used+disk_free)) AS disk_n,
       MAX(100.0*disk_used/(disk_used+disk_free)) AS disk_max,
       (SELECT 0) AS throttled_any
FROM system_readings WHERE ts>=? AND ts<? GROUP BY hour_ts
"""

PING_HOURS = """
SELECT (ts/3600)*3600 AS hour_ts, city, COALESCE(connection, '') AS connection, COUNT(*) AS n,
       SUM(status='ok') AS ok_n,
       SUM(median_ms) AS ms_sum, COUNT(median_ms) AS ms_n, MIN(min_ms) AS ms_min, MAX(max_ms) AS ms_max,
       SUM(loss_pct) AS loss_sum, COUNT(loss_pct) AS loss_n, MAX(loss_pct) AS loss_max,
       SUM(jitter_ms) AS jitter_sum, COUNT(jitter_ms) AS jitter_n
FROM pings WHERE ts>=? AND ts<? GROUP BY hour_ts, city, COALESCE(connection, '')
"""


def _throttled_by_hour(db, since, until):
    out = {}
    for ts, raw in db.execute("SELECT ts, throttled_raw FROM system_readings WHERE ts>=? AND ts<? "
                              "AND throttled_raw IS NOT NULL", (since, until)):
        h = (ts // HOUR) * HOUR
        out[h] = out.get(h, 0) | int(raw)
    return out


def last_summarised_hour(db):
    r = db.execute("SELECT MAX(hour_ts) FROM system_hourly").fetchone()[0]
    p = db.execute("SELECT MAX(hour_ts) FROM ping_hourly").fetchone()[0]
    vals = [v for v in (r, p) if v is not None]
    return max(vals) if vals else None


def summarise(db, now, redo_hours=2):
    """Summarises every finished hour that isn't summarised yet, plus the last `redo_hours`
    again (a round that ran late may have landed in them). Returns (system hours, ping rows)."""
    until = (int(now) // HOUR) * HOUR           # start of the current hour: only finished hours
    last = last_summarised_hour(db)
    if last is None:
        first = db.execute("SELECT MIN(ts) FROM (SELECT MIN(ts) AS ts FROM system_readings "
                           "UNION ALL SELECT MIN(ts) FROM pings)").fetchone()[0]
        if first is None:
            return 0, 0
        since = (first // HOUR) * HOUR
    else:
        since = max(0, last - (redo_hours - 1) * HOUR)
    if since >= until:
        return 0, 0
    sys_rows = [dict(r) for r in db.execute(SYSTEM_HOURS, (since, until))]
    thr = _throttled_by_hour(db, since, until)
    for r in sys_rows:
        r["throttled_any"] = thr.get(r["hour_ts"])
    ping_rows = [dict(r) for r in db.execute(PING_HOURS, (since, until))]
    with db:
        for table, rows in (("system_hourly", sys_rows), ("ping_hourly", ping_rows)):
            if not rows:
                continue
            cols = list(rows[0])
            db.executemany(f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                           [[r[c] for c in cols] for r in rows])
    return len(sys_rows), len(ping_rows)


def prune(db, now, keep_days):
    """Deletes detailed system readings and pings older than keep_days, but only hours that
    are already summarised. Returns (system readings deleted, pings deleted)."""
    last = last_summarised_hour(db)
    if last is None:
        return 0, 0
    cutoff = min(int(now) - int(keep_days) * 86400, last + HOUR)
    with db:
        s = db.execute("DELETE FROM system_readings WHERE ts<?", (cutoff,)).rowcount
        p = db.execute("DELETE FROM pings WHERE ts<?", (cutoff,)).rowcount
    return s, p


# ---- chart queries: summaries for finished hours, detail for the rest ----
# Each bucket has the average plus the lowest / highest seen in it (temp_min/max, cpu_max, mem_max,
# disk_max; for pings ms_min/ms_max, the lowest and highest single reply), so short drops and
# spikes still show on the 7-day, 30-day and 1-year charts.

def system_series(db, since_ts, bucket_seconds):
    last = last_summarised_hour(db)
    live_from = since_ts if last is None else max(since_ts, last + HOUR)
    q = f"""
    WITH h AS (
        SELECT hour_ts, n, temp_sum, temp_n, temp_max, temp_min, cpu_sum, cpu_n, cpu_max, mem_sum, mem_n, mem_max,
               swap_sum, swap_n, disk_sum, disk_n, disk_max FROM system_hourly WHERE hour_ts>=? AND hour_ts<?
        UNION ALL
        SELECT hour_ts, n, temp_sum, temp_n, temp_max, temp_min, cpu_sum, cpu_n, cpu_max, mem_sum, mem_n, mem_max,
               swap_sum, swap_n, disk_sum, disk_n, disk_max FROM ({SYSTEM_HOURS})
    )
    SELECT (hour_ts/?)*? AS t, SUM(temp_sum)/SUM(temp_n) AS temp_c, MIN(temp_min) AS temp_min,
           MAX(temp_max) AS temp_max, SUM(cpu_sum)/SUM(cpu_n) AS cpu_pct, MAX(cpu_max) AS cpu_max,
           SUM(mem_sum)/SUM(mem_n) AS mem_pct, MAX(mem_max) AS mem_max,
           SUM(swap_sum)/SUM(swap_n) AS swap_pct, SUM(disk_sum)/SUM(disk_n) AS disk_pct,
           MAX(disk_max) AS disk_max, SUM(n) AS n
    FROM h GROUP BY t ORDER BY t"""
    args = (since_ts, live_from, live_from, 2 ** 62, bucket_seconds, bucket_seconds)
    return [dict(r) for r in db.execute(q, args)]


def ping_series(db, since_ts, bucket_seconds, connection=None):
    last = last_summarised_hour(db)
    live_from = since_ts if last is None else max(since_ts, last + HOUR)
    q = f"""
    WITH h AS (
        SELECT hour_ts, city, connection, n, ms_sum, ms_n, ms_min, ms_max, loss_max FROM ping_hourly
        WHERE hour_ts>=? AND hour_ts<?
        UNION ALL
        SELECT hour_ts, city, connection, n, ms_sum, ms_n, ms_min, ms_max, loss_max FROM ({PING_HOURS})
    )
    SELECT city, connection, (hour_ts/?)*? AS t, SUM(ms_sum)/SUM(ms_n) AS ms, MIN(ms_min) AS ms_min,
           MAX(ms_max) AS ms_max, MAX(loss_max) AS loss, SUM(n) AS n FROM h WHERE connection<>''{" AND connection=?" if connection else ""}
    GROUP BY city, connection, t ORDER BY t"""
    args = [since_ts, live_from, live_from, 2 ** 62, bucket_seconds, bucket_seconds]
    if connection:
        args.append(connection)
    return [dict(r) for r in db.execute(q, args)]


def main(settings, now=time.time):
    database = dbmod.connect(config.db_path(settings))
    t = now()
    s_hours, p_rows = summarise(database, t)
    s_del, p_del = prune(database, t, settings["archive"]["keep_full_days"])
    print(f"summarised {s_hours} system hours and {p_rows} ping hours; deleted {s_del} system readings "
          f"and {p_del} pings older than {settings['archive']['keep_full_days']} days")
    return s_hours, p_rows, s_del, p_del
