"""SQLite storage. Every reading is kept, including failed and skipped ones, for
archive.keep_full_days; after that only the hourly summaries are kept (archive.py)."""

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 5

CONN_COLS = """
    interface TEXT,
    connection TEXT,            -- 'wifi', 'cable', or NULL if no connection
    wifi_band TEXT,             -- '2.4 GHz', '5 GHz', '6 GHz'
    wifi_freq_mhz REAL,
    wifi_signal_dbm INTEGER,
    wifi_link_mbps REAL,        -- Wi-Fi transmit link rate
    cable_speed_mbps INTEGER,   -- cable link speed
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS pings (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,        -- Unix time (UTC seconds), start of the round
    city TEXT NOT NULL,
    host TEXT NOT NULL,
    address TEXT,
    method TEXT,                -- 'icmp' or 'tcp443'
    {CONN_COLS}
    sent INTEGER,
    received INTEGER,
    loss_pct REAL,
    median_ms REAL,
    min_ms REAL,
    max_ms REAL,
    jitter_ms REAL,             -- mean difference between consecutive replies
    status TEXT NOT NULL,       -- 'ok' or 'failed'
    error TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS pings_ts ON pings(ts);
CREATE INDEX IF NOT EXISTS pings_city_ts ON pings(city, connection, ts);

CREATE TABLE IF NOT EXISTS speedtests (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    {CONN_COLS}
    status TEXT NOT NULL,       -- 'ok', 'failed' or 'skipped'
    reason TEXT,
    server_id INTEGER,
    server_name TEXT,
    server_location TEXT,
    isp TEXT,
    download_mbps REAL,
    upload_mbps REAL,
    latency_ms REAL,
    jitter_ms REAL,
    packet_loss_pct REAL,
    download_bytes INTEGER,
    upload_bytes INTEGER,
    result_url TEXT,
    busy_method TEXT,           -- method of the last busy check before this test
    busy_value REAL,
    busy_detail TEXT,
    busy_checks INTEGER,        -- how many busy checks were made
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS speedtests_ts ON speedtests(ts);

CREATE TABLE IF NOT EXISTS busy_checks (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    speedtest_id INTEGER REFERENCES speedtests(id),
    interface TEXT,
    connection TEXT,
    method TEXT,                -- 'router' or 'ping'
    value REAL,                 -- Mbps in use (router) or median ms (ping)
    threshold REAL,
    busy INTEGER NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS restarts (
    id INTEGER PRIMARY KEY,
    due_ts INTEGER,             -- scheduled time (NULL for a restart run by hand)
    started_ts INTEGER NOT NULL,
    trigger TEXT,               -- 'timer' or 'manual'
    waited_seconds INTEGER,     -- time spent waiting for running pings / speed tests
    waited_for TEXT,            -- which of them were running
    gave_up INTEGER,            -- 1 if they were still running after the wait limit
    restart_ts INTEGER,         -- when the restart was started
    boot_ts INTEGER,            -- when the Pi was back up (filled in after the restart)
    status TEXT NOT NULL,       -- 'restarted' or 'skipped'
    note TEXT
);

CREATE TABLE IF NOT EXISTS system_readings (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    boot_ts INTEGER,            -- when the Pi last started up
    uptime_s REAL,
    temp_c REAL,                -- processor temperature
    throttled_raw INTEGER,      -- vcgencmd get_throttled bits
    input_volts REAL,           -- 5 V input (Pi 5 power chip)
    core_volts REAL,
    cpu_pct REAL,               -- processor use since the previous reading
    cpu_mhz INTEGER,
    cpu_max_mhz INTEGER,
    cpu_total INTEGER,          -- processor time counters, to work out cpu_pct
    cpu_idle INTEGER,
    load1 REAL,
    mem_total INTEGER,          -- bytes
    mem_available INTEGER,
    swap_total INTEGER,
    swap_used INTEGER,
    fan_rpm INTEGER,
    fan_pwm_pct INTEGER,
    disk_total INTEGER,         -- SD card (the / file system), bytes
    disk_used INTEGER,
    disk_free INTEGER
);
CREATE INDEX IF NOT EXISTS system_readings_ts ON system_readings(ts);

CREATE TABLE IF NOT EXISTS updates_waiting (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    count INTEGER,              -- NULL if it couldn't be counted
    lists_ts INTEGER,           -- when the package lists were last refreshed
    names TEXT
);

-- Events noted as they happen: start-ups, throttling / under-voltage first seen, failed jobs.
-- (Restarts, skipped and failed speed tests and installed updates come from their own records.)
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    type TEXT NOT NULL,         -- 'startup', 'throttling', 'job'
    ref TEXT,                   -- for failed jobs: unit@start time, so each is noted once
    title TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);

-- Hourly check that production runs the latest main on GitHub (collector/sync.py). Added in schema 5.
CREATE TABLE IF NOT EXISTS sync_checks (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    prod_commit TEXT,           -- commit checked out in production
    main_commit TEXT,           -- main on GitHub (NULL if GitHub couldn't be reached)
    dirty INTEGER,              -- 1 if files in production were changed by hand
    status TEXT NOT NULL,       -- 'ok', 'differs' or 'unknown'
    detail TEXT
);

-- Hourly summaries, kept for good (see archive.py).
CREATE TABLE IF NOT EXISTS system_hourly (
    hour_ts INTEGER PRIMARY KEY,    -- Unix time (UTC) of the start of the hour
    n INTEGER NOT NULL,             -- system readings in the hour
    temp_sum REAL, temp_n INTEGER, temp_max REAL, temp_min REAL,
    cpu_sum REAL, cpu_n INTEGER, cpu_max REAL,
    mem_sum REAL, mem_n INTEGER, mem_max REAL,      -- memory used, %
    swap_sum REAL, swap_n INTEGER,                  -- swap used, %
    disk_sum REAL, disk_n INTEGER, disk_max REAL,   -- SD card used, %
    throttled_any INTEGER                           -- OR of the get_throttled bits seen in the hour
);

CREATE TABLE IF NOT EXISTS ping_hourly (
    hour_ts INTEGER NOT NULL,
    city TEXT NOT NULL,
    connection TEXT NOT NULL,       -- 'wifi', 'cable', or '' when there was no connection
    n INTEGER NOT NULL,             -- ping rounds in the hour
    ok_n INTEGER NOT NULL,          -- rounds that got replies
    ms_sum REAL, ms_n INTEGER,      -- round medians, ms
    ms_min REAL, ms_max REAL,       -- lowest and highest single reply
    loss_sum REAL, loss_n INTEGER, loss_max REAL,
    jitter_sum REAL, jitter_n INTEGER,
    PRIMARY KEY (hour_ts, city, connection)
);
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=15000")
    db.executescript(SCHEMA)
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    db.commit()
    return db


def insert(db, table, row):
    cols = list(row)
    cur = db.execute(
        f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [row[c] for c in cols],
    )
    db.commit()
    return cur.lastrowid


def update(db, table, row_id, values):
    sets = ",".join(f"{k}=?" for k in values)
    db.execute(f"UPDATE {table} SET {sets} WHERE id=?", [*values.values(), row_id])
    db.commit()


def ping_baseline(db, city, connection, since_ts):
    """Median of the stored ping medians for a city and connection since since_ts."""
    rows = db.execute(
        "SELECT median_ms FROM pings WHERE city=? AND connection IS ? AND ts>=? "
        "AND status='ok' AND median_ms IS NOT NULL ORDER BY median_ms",
        (city, connection, since_ts),
    ).fetchall()
    vals = [r[0] for r in rows]
    if not vals:
        return None, 0
    n = len(vals)
    mid = n // 2
    med = vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2
    return med, n


# ---- queries for the web page ----

def latest_speedtests(db):
    last = db.execute("SELECT * FROM speedtests ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    last_ok = db.execute(
        "SELECT * FROM speedtests WHERE status='ok' ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    return (dict(last) if last else None), (dict(last_ok) if last_ok else None)


def latest_pings(db, since_ts):
    rows = db.execute(
        "SELECT * FROM pings WHERE id IN (SELECT MAX(id) FROM pings INDEXED BY pings_ts WHERE ts>=? "
        "GROUP BY city, connection)", (since_ts,)).fetchall()
    return [dict(r) for r in rows]


def speed_points(db, since_ts, connection=None):
    q = ("SELECT ts, connection, download_mbps, upload_mbps, latency_ms, server_id, server_name, "
         "server_location FROM speedtests "
         "WHERE status='ok' AND ts>=?")
    args = [since_ts]
    if connection:
        q += " AND connection=?"
        args.append(connection)
    return [dict(r) for r in db.execute(q + " ORDER BY ts", args)]


# Without the INDEXED BY hint SQLite picks pings_city_ts (to save a sort) and reads the whole
# table, which gets slow as months of pings build up; pings_ts reads only the asked-for time.
# ms_min / ms_max are the lowest and highest single reply in the bucket, so spikes stay visible.
def ping_buckets(db, since_ts, bucket_seconds, connection=None):
    q = ("SELECT city, connection, (ts/?)*? AS t, AVG(median_ms) AS ms, MIN(min_ms) AS ms_min, "
         "MAX(max_ms) AS ms_max, MAX(loss_pct) AS loss, COUNT(*) AS n "
         "FROM pings INDEXED BY pings_ts WHERE ts>=? AND connection IS NOT NULL")
    args = [bucket_seconds, bucket_seconds, since_ts]
    if connection:
        q += " AND connection=?"
        args.append(connection)
    q += " GROUP BY city, connection, t ORDER BY t"
    return [dict(r) for r in db.execute(q, args)]


def recent_speedtests(db, limit=50):
    return [dict(r) for r in db.execute(
        "SELECT id, ts, interface, connection, wifi_band, wifi_signal_dbm, wifi_link_mbps, "
        "cable_speed_mbps, status, reason, server_id, server_name, server_location, download_mbps, "
        "upload_mbps, latency_ms, jitter_ms, packet_loss_pct, result_url, busy_method, "
        "busy_value, busy_detail, busy_checks FROM speedtests ORDER BY ts DESC, id DESC LIMIT ?",
        (limit,))]


def recent_restarts(db, limit=20):
    return [dict(r) for r in db.execute("SELECT * FROM restarts ORDER BY id DESC LIMIT ?", (limit,))]


# ---- system readings ----

def latest_system(db):
    r = db.execute("SELECT * FROM system_readings ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def latest_updates(db):
    r = db.execute("SELECT * FROM updates_waiting ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def system_buckets(db, since_ts, bucket_seconds):
    q = ("SELECT (ts/?)*? AS t, AVG(temp_c) AS temp_c, MIN(temp_c) AS temp_min, MAX(temp_c) AS temp_max, "
         "AVG(cpu_pct) AS cpu_pct, MAX(cpu_pct) AS cpu_max, "
         "AVG(100.0*(mem_total-mem_available)/mem_total) AS mem_pct, "
         "MAX(100.0*(mem_total-mem_available)/mem_total) AS mem_max, "
         "AVG(100.0*swap_used/NULLIF(swap_total,0)) AS swap_pct, "
         "AVG(100.0*disk_used/(disk_used+disk_free)) AS disk_pct, "
         "MAX(100.0*disk_used/(disk_used+disk_free)) AS disk_max, COUNT(*) AS n "
         "FROM system_readings WHERE ts>=? GROUP BY t ORDER BY t")
    return [dict(r) for r in db.execute(q, (bucket_seconds, bucket_seconds, since_ts))]


def stored_events(db, since_ts=0):
    return [dict(r) for r in db.execute("SELECT * FROM events WHERE ts>=? ORDER BY ts DESC", (since_ts,))]
