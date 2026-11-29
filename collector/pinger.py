"""Ping rounds: about 5 pings per city per connection, every few minutes."""

import re
import socket
import statistics
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, db as dbmod
from .interfaces import NO_CONNECTION, detect
from .locks import network_lock

SO_BINDTODEVICE = getattr(socket, "SO_BINDTODEVICE", 25)


def parse_ping_output(text):
    """Reads iputils `ping` output. Returns (sent, received, [rtt ms...])."""
    rtts = [float(x) for x in re.findall(r"time[=<]([\d.]+)\s*ms", text)]
    m = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", text)
    if m:
        return int(m.group(1)), int(m.group(2)), rtts
    return None, len(rtts), rtts


def summarise(sent, rtts):
    """Median, lowest, highest, jitter and loss for one target."""
    out = {"sent": sent, "received": len(rtts),
           "loss_pct": round(100.0 * (sent - len(rtts)) / sent, 1) if sent else None,
           "median_ms": None, "min_ms": None, "max_ms": None, "jitter_ms": None}
    if rtts:
        out["median_ms"] = round(statistics.median(rtts), 2)
        out["min_ms"] = round(min(rtts), 2)
        out["max_ms"] = round(max(rtts), 2)
        if len(rtts) > 1:
            diffs = [abs(b - a) for a, b in zip(rtts, rtts[1:])]
            out["jitter_ms"] = round(sum(diffs) / len(diffs), 2)
    return out


def icmp_probe(address, interface, count, gap, timeout, run=subprocess.run):
    cmd = ["ping", "-n", "-c", str(count), "-i", str(gap), "-W", str(timeout),
           "-w", str(int(count * gap + timeout + 2))]
    if interface:
        cmd += ["-I", interface]
    cmd.append(address)
    p = run(cmd, capture_output=True, text=True, timeout=count * gap + timeout + 10)
    sent, received, rtts = parse_ping_output(p.stdout)
    if sent is None:
        err = (p.stderr or p.stdout or "ping failed").strip().splitlines()[-1:]
        raise RuntimeError(err[0] if err else "ping failed")
    return sent, rtts


def tcp_probe(address, port, interface, count, gap, timeout, sleep=time.sleep, make_socket=None):
    """Times TCP connections (the handshake only, nothing is sent)."""
    make_socket = make_socket or (lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    rtts = []
    last_error = None
    for i in range(count):
        if i:
            sleep(gap)
        s = make_socket()
        try:
            s.settimeout(timeout)
            if interface:
                s.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, interface.encode() + b"\0")
            t0 = time.perf_counter()
            s.connect((address, port))
            rtts.append((time.perf_counter() - t0) * 1000.0)
        except PermissionError:
            raise RuntimeError("not allowed to choose the connection (needs CAP_NET_RAW)")
        except OSError as e:
            last_error = str(e) or type(e).__name__
        finally:
            s.close()
    return count, rtts, last_error


def resolve(host):
    infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    return infos[0][4][0]


def measure_target(target, conn, ps, icmp=icmp_probe, tcp=tcp_probe, resolver=resolve):
    """One target over one connection. Always returns a row (failed rows too)."""
    iface = conn.interface if conn else None
    row = {"city": target["city"], "host": target["host"], "address": None, "method": None,
           "status": "failed", "error": None, "sent": None, "received": None, "loss_pct": None,
           "median_ms": None, "min_ms": None, "max_ms": None, "jitter_ms": None}
    try:
        row["address"] = resolver(target["host"])
    except OSError as e:
        row["error"] = f"could not look up {target['host']}: {e}"
        return row
    method = target.get("method", "icmp")
    count, gap, timeout = ps["count"], ps["gap_seconds"], ps["timeout_seconds"]
    try:
        if method in ("icmp", "auto"):
            sent, rtts = icmp(row["address"], iface, count, gap, timeout)
            row["method"] = "icmp"
            err = None
            if not rtts and method == "auto":
                sent, rtts, err = tcp(row["address"], ps["tcp_port"], iface, count, gap, timeout)
                row["method"] = "tcp443"
        else:
            sent, rtts, err = tcp(row["address"], ps["tcp_port"], iface, count, gap, timeout)
            row["method"] = "tcp443"
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        row["error"] = str(e)
        return row
    row.update(summarise(sent, rtts))
    if rtts:
        row["status"] = "ok"
    else:
        row["error"] = err or "no replies (100% loss)"
    return row


def run_round(settings, database, connections=None, now=time.time, measure=measure_target):
    """One round to every city over every connection. Returns the stored rows."""
    ps = settings["ping"]
    targets = ps["targets"]
    conns = detect() if connections is None else connections
    ts = int(now())
    rows = []
    if not conns:
        for t in targets:
            rows.append({**NO_CONNECTION, "ts": ts, "city": t["city"], "host": t["host"],
                         "status": "failed", "error": "no network connection"})
    else:
        for c in conns:
            with ThreadPoolExecutor(max_workers=len(targets)) as ex:
                results = list(ex.map(lambda t: measure(t, c, ps), targets))
            for r in results:
                rows.append({**c.fields(), "ts": ts, **r})
    for r in rows:
        dbmod.insert(database, "pings", r)
    return rows


def main(settings):
    lock = str(config.data_dir(settings) / "network.lock")
    database = dbmod.connect(config.db_path(settings))
    with network_lock(lock, settings["ping"]["wait_for_speedtest_minutes"] * 60) as got:
        rows = run_round(settings, database)
    if not got:
        for r in rows:
            database.execute("UPDATE pings SET note=? WHERE ts=? AND city=? AND interface IS ?",
                             ("ran while a speed test was still running", r["ts"], r["city"], r["interface"]))
        database.commit()
    for r in rows:
        where = r.get("connection") or "-"
        if r["status"] == "ok":
            print(f"{r['city']:<13} {where:<5} {r['method']:<6} median {r['median_ms']:.1f} ms "
                  f"(min {r['min_ms']:.1f}, max {r['max_ms']:.1f}, jitter {r['jitter_ms'] or 0:.1f}, "
                  f"loss {r['loss_pct']:.0f}%)")
        else:
            print(f"{r['city']:<13} {where:<5} FAILED: {r['error']}")
    return rows
