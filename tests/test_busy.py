import pytest

from collector import busy, db as dbmod, pinger, upnp


class FakeRouter:
    def __init__(self, mbps):
        self.mbps = mbps

    def traffic_mbps(self, seconds, sleep=None):
        return self.mbps * 0.8, self.mbps * 0.2, self.mbps


class BrokenRouter:
    def traffic_mbps(self, seconds, sleep=None):
        raise upnp.RouterError("no router answered the UPnP search")


def ping_result(median, loss=0.0):
    rtts = [median] * 10 if not loss else [median] * int(10 * (1 - loss / 100))
    return lambda t, c, ps: {"city": t["city"], "host": t["host"], "address": "198.51.100.1", "method": "icmp",
                             "status": "ok" if rtts else "failed", "error": None if rtts else "no replies",
                             **pinger.summarise(ps["count"], rtts)}


def add_history(database, conn, median, n=20, ts=1_800_000_000 - 3600):
    for i in range(n):
        dbmod.insert(database, "pings", {**conn.fields(), "ts": ts - i * 300, "city": "Johannesburg",
                                         "host": "x", "status": "ok", "median_ms": median})


# ---- router method ----

def test_router_not_busy(settings, database, wifi):
    r = busy.check(settings, database, wifi, router=FakeRouter(2.5))
    assert not r.busy and r.method == "router" and r.value == 2.5 and r.threshold == 10


def test_router_busy(settings, database, wifi):
    r = busy.check(settings, database, wifi, router=FakeRouter(14.0))
    assert r.busy and r.method == "router" and "14.00 Mbps" in r.detail


def test_router_traffic_from_counters():
    seq = iter([(1000, 500), (1000 + 12_500_000, 500 + 1_250_000)])   # 10 s apart
    r = upnp.Router.__new__(upnp.Router)
    r.totals = lambda: next(seq)
    t = iter([0.0, 10.0])
    down, up, total = r.traffic_mbps(10, sleep=lambda s: None, clock=lambda: next(t))
    assert down == pytest.approx(10.0) and up == pytest.approx(1.0) and total == pytest.approx(11.0)


def test_counter_wraps():
    assert upnp.counter_delta(2**32 - 100, 50) == 150
    assert upnp.counter_delta(100, 300) == 200


# ---- ping method (router unreadable) ----

def test_ping_fallback_not_busy(settings, database, wifi, clock):
    add_history(database, wifi, 6.0)
    r = busy.check(settings, database, wifi, router=BrokenRouter(), now=clock.now, measure=ping_result(10.0))
    assert not r.busy and r.method == "ping" and r.threshold == 26.0
    assert "router not readable" in r.detail


def test_ping_busy_when_much_slower(settings, database, wifi, clock):
    add_history(database, wifi, 6.0)
    r = busy.check(settings, database, wifi, router=BrokenRouter(), now=clock.now, measure=ping_result(26.0))
    assert r.busy and "above the usual" in r.detail


def test_ping_busy_on_packet_loss(settings, database, wifi, clock):
    add_history(database, wifi, 6.0)
    r = busy.check(settings, database, wifi, router=BrokenRouter(), now=clock.now, measure=ping_result(6.0, 10))
    assert r.busy and "packet loss" in r.detail


def test_ping_baseline_is_per_connection(settings, database, wifi, cable, clock):
    add_history(database, cable, 3.0)            # only cable history
    settings["busy"]["method"] = "ping"
    r = busy.check(settings, database, wifi, now=clock.now, measure=ping_result(40.0))
    assert not r.busy and "no usual yet" in r.detail      # no Wi-Fi baseline: only loss counts


def test_ping_baseline_ignores_old_readings(settings, database, wifi, clock):
    add_history(database, wifi, 6.0, ts=clock.now() - 2 * 86400)
    settings["busy"]["method"] = "ping"
    r = busy.check(settings, database, wifi, now=clock.now, measure=ping_result(40.0))
    assert not r.busy and "no usual yet" in r.detail


def test_router_only_method_counts_unreadable_as_busy(settings, database, wifi):
    settings["busy"]["method"] = "router"
    r = busy.check(settings, database, wifi, router=BrokenRouter())
    assert r.busy and r.method == "router"


# ---- retry and skip ----

def results(*flags):
    seq = iter(flags)
    return lambda: busy.BusyResult(next(seq), "router", 1.0, 10, "x")


def test_quiet_first_time(settings, clock):
    last, all_, skipped = busy.wait_until_quiet(results(False), settings["busy"], sleep=clock.sleep,
                                                log=lambda m: None, now=clock.now)
    assert not skipped and len(all_) == 1 and clock.sleeps == []


def test_busy_then_quiet_retries_every_15_minutes(settings, clock):
    last, all_, skipped = busy.wait_until_quiet(results(True, True, False), settings["busy"],
                                                sleep=clock.sleep, log=lambda m: None, now=clock.now)
    assert not skipped and len(all_) == 3 and clock.sleeps == [900, 900]
    assert [r.ts for r in all_] == [1_800_000_000, 1_800_000_900, 1_800_001_800]


def test_busy_for_an_hour_skips(settings, clock):
    last, all_, skipped = busy.wait_until_quiet(results(*[True] * 5), settings["busy"],
                                                sleep=clock.sleep, log=lambda m: None, now=clock.now)
    assert skipped and len(all_) == 5 and clock.sleeps == [900] * 4     # checks at 0, 15, 30, 45, 60 min
