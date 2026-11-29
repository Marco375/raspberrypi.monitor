"""Busy check before each speed test: router traffic if available, else Johannesburg pings."""

import time
from dataclasses import dataclass

from . import config, db as dbmod
from .pinger import measure_target
from .upnp import Router, RouterError


@dataclass
class BusyResult:
    busy: bool
    method: str            # 'router' or 'ping'
    value: float | None    # Mbps in use, or median ms
    threshold: float | None
    detail: str
    ts: int | None = None


def router_check(router, bs, sleep=time.sleep):
    down, up, total = router.traffic_mbps(bs["router_sample_seconds"], sleep=sleep)
    limit = bs["router_limit_mbps"]
    busy = total > limit
    return BusyResult(busy, "router", round(total, 2), limit,
                      f"router traffic {total:.2f} Mbps (down {down:.2f}, up {up:.2f}) over "
                      f"{bs['router_sample_seconds']} s; busy above {limit:g} Mbps")


def ping_check(settings, database, conn, now=time.time, measure=measure_target):
    bs = settings["busy"]
    target = config.target_for_city(settings, bs["ping_city"])
    ps = {**settings["ping"], "count": bs["ping_count"]}
    r = measure(target, conn, ps)
    since = int(now()) - bs["ping_baseline_hours"] * 3600
    baseline, n = dbmod.ping_baseline(database, bs["ping_city"], conn.connection if conn else None, since)
    if r["status"] != "ok":
        return BusyResult(True, "ping", None, None,
                          f"{bs['ping_city']} ping failed: {r['error']}")
    med, loss = r["median_ms"], r["loss_pct"] or 0
    have_baseline = baseline is not None and n >= bs["ping_baseline_min_readings"]
    threshold = round(baseline + bs["ping_rise_ms"], 2) if have_baseline else None
    reasons = []
    if loss > 0:
        reasons.append(f"{loss:g}% packet loss")
    if threshold is not None and med >= threshold:
        reasons.append(f"median {med:.1f} ms is {med - baseline:.1f} ms above the usual {baseline:.1f} ms")
    base_txt = (f"usual {baseline:.1f} ms from {n} readings, busy at {threshold:.1f} ms"
                if have_baseline else f"no usual yet ({n} readings in the last "
                                      f"{bs['ping_baseline_hours']} h), so only packet loss counts")
    detail = (f"{bs['ping_city']} x{r['sent']}: median {med:.1f} ms, loss {loss:g}%; {base_txt}"
              + (f"; busy: {', '.join(reasons)}" if reasons else ""))
    return BusyResult(bool(reasons), "ping", med, threshold, detail)


def check(settings, database, conn, router=None, sleep=time.sleep, now=time.time, measure=measure_target):
    """One busy check, using the method from the settings."""
    bs = settings["busy"]
    if bs["method"] in ("auto", "router"):
        try:
            router = router or Router(bs.get("router_url") or None)
            return router_check(router, bs, sleep=sleep)
        except (RouterError, OSError, ValueError) as e:
            if bs["method"] == "router":
                return BusyResult(True, "router", None, None, f"couldn't read the router: {e}")
            res = ping_check(settings, database, conn, now=now, measure=measure)
            res.detail = f"router not readable ({e}); " + res.detail
            return res
    return ping_check(settings, database, conn, now=now, measure=measure)


def wait_until_quiet(check_fn, bs, sleep=time.sleep, log=print, now=time.time):
    """Checks, and while busy checks again every retry_every_minutes, up to
    give_up_after_minutes. Returns (last result, all results, skipped)."""
    attempts = bs["give_up_after_minutes"] // bs["retry_every_minutes"] + 1
    results = []
    for i in range(attempts):
        ts = int(now())
        r = check_fn()
        r.ts = ts
        results.append(r)
        log(f"busy check {i + 1}/{attempts}: {'BUSY' if r.busy else 'quiet'} - {r.detail}")
        if not r.busy:
            return r, results, False
        if i < attempts - 1:
            sleep(bs["retry_every_minutes"] * 60)
    return results[-1], results, True
