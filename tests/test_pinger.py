from types import SimpleNamespace

import pytest

from collector import pinger

PING_OK = """PING 203.0.113.78 (203.0.113.78) from 192.0.2.5 wlan0: 56(84) bytes of data.
64 bytes from 203.0.113.78: icmp_seq=1 ttl=56 time=5.41 ms
64 bytes from 203.0.113.78: icmp_seq=2 ttl=56 time=6.02 ms
64 bytes from 203.0.113.78: icmp_seq=3 ttl=56 time=5.10 ms
64 bytes from 203.0.113.78: icmp_seq=4 ttl=56 time=9.80 ms
64 bytes from 203.0.113.78: icmp_seq=5 ttl=56 time=5.33 ms

--- 203.0.113.78 ping statistics ---
5 packets transmitted, 5 received, 0% packet loss, time 2003ms
rtt min/avg/max/mdev = 5.100/6.332/9.800/1.770 ms
"""

PING_PARTIAL = """PING 203.0.113.101 (203.0.113.101) 56(84) bytes of data.
64 bytes from 203.0.113.101: icmp_seq=1 ttl=50 time=176 ms
64 bytes from 203.0.113.101: icmp_seq=3 ttl=50 time=178 ms
64 bytes from 203.0.113.101: icmp_seq=5 ttl=50 time=175 ms

--- 203.0.113.101 ping statistics ---
5 packets transmitted, 3 received, 40% packet loss, time 2010ms
rtt min/avg/max/mdev = 175.000/176.333/178.000/1.247 ms
"""

PING_NONE = """PING 203.0.113.129 (203.0.113.129) 56(84) bytes of data.

--- 203.0.113.129 ping statistics ---
5 packets transmitted, 0 received, 100% packet loss, time 4090ms
"""


def test_parse_ping_ok():
    sent, received, rtts = pinger.parse_ping_output(PING_OK)
    assert (sent, received) == (5, 5)
    assert rtts == [5.41, 6.02, 5.10, 9.80, 5.33]


def test_parse_ping_partial_and_none():
    assert pinger.parse_ping_output(PING_PARTIAL)[:2] == (5, 3)
    assert pinger.parse_ping_output(PING_NONE) == (5, 0, [])


def test_parse_ping_garbage():
    sent, received, rtts = pinger.parse_ping_output("ping: connect: Network is unreachable\n")
    assert sent is None and rtts == []


def test_summarise():
    s = pinger.summarise(5, [5.41, 6.02, 5.10, 9.80, 5.33])
    assert s["median_ms"] == 5.41
    assert s["min_ms"] == 5.10 and s["max_ms"] == 9.80
    assert s["loss_pct"] == 0.0
    # mean of |6.02-5.41|, |5.10-6.02|, |9.80-5.10|, |5.33-9.80|
    assert s["jitter_ms"] == pytest.approx((0.61 + 0.92 + 4.70 + 4.47) / 4, abs=0.006)
    s = pinger.summarise(5, [176, 178, 175])
    assert s["loss_pct"] == 40.0 and s["median_ms"] == 176
    s = pinger.summarise(5, [])
    assert s["loss_pct"] == 100.0 and s["median_ms"] is None and s["jitter_ms"] is None


def test_icmp_probe_builds_command_and_parses():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(stdout=PING_OK, stderr="", returncode=0)

    sent, rtts = pinger.icmp_probe("203.0.113.78", "wlan0", 5, 0.5, 2, run=run)
    assert sent == 5 and len(rtts) == 5
    cmd = calls[0]
    assert cmd[0] == "ping" and cmd[-1] == "203.0.113.78"
    assert cmd[cmd.index("-I") + 1] == "wlan0" and cmd[cmd.index("-c") + 1] == "5"


class FakeSock:
    def __init__(self, fail=False):
        self.fail = fail
        self.opts = []

    def settimeout(self, t):
        pass

    def setsockopt(self, *a):
        self.opts.append(a)

    def connect(self, addr):
        if self.fail:
            raise TimeoutError("timed out")

    def close(self):
        pass


def test_tcp_probe_binds_to_interface():
    socks = []

    def make():
        socks.append(FakeSock())
        return socks[-1]

    sent, rtts, err = pinger.tcp_probe("198.51.100.4", 443, "eth0", 3, 0.1, 2, sleep=lambda s: None, make_socket=make)
    assert sent == 3 and len(rtts) == 3 and err is None
    assert socks[0].opts[0][2] == b"eth0\0"


def test_tcp_probe_counts_failures_as_loss():
    seq = iter([FakeSock(), FakeSock(fail=True), FakeSock()])
    sent, rtts, err = pinger.tcp_probe("198.51.100.4", 443, None, 3, 0.1, 2, sleep=lambda s: None,
                                       make_socket=lambda: next(seq))
    assert sent == 3 and len(rtts) == 2 and "timed out" in err


PS = {"count": 5, "gap_seconds": 0.5, "timeout_seconds": 2, "tcp_port": 443}


def test_measure_target_icmp(wifi):
    t = {"city": "Johannesburg", "host": "jnb", "method": "icmp"}
    r = pinger.measure_target(t, wifi, PS, icmp=lambda *a: (5, [5.0, 6.0, 7.0, 5.0, 5.0]),
                              resolver=lambda h: "198.51.100.1")
    assert r["status"] == "ok" and r["method"] == "icmp" and r["median_ms"] == 5.0


def test_measure_target_auto_falls_back_to_tcp(wifi):
    t = {"city": "Cape Town", "host": "cpt", "method": "auto"}
    r = pinger.measure_target(t, wifi, PS, icmp=lambda *a: (5, []),
                              tcp=lambda *a: (5, [30.0] * 5, None), resolver=lambda h: "198.51.100.1")
    assert r["status"] == "ok" and r["method"] == "tcp443" and r["median_ms"] == 30.0


def test_measure_target_records_failures(wifi):
    t = {"city": "London", "host": "lon", "method": "icmp"}
    r = pinger.measure_target(t, wifi, PS, icmp=lambda *a: (5, []), resolver=lambda h: "198.51.100.1")
    assert r["status"] == "failed" and r["loss_pct"] == 100.0 and "no replies" in r["error"]

    def bad(h):
        raise OSError("Name or service not known")

    r = pinger.measure_target(t, wifi, PS, resolver=bad)
    assert r["status"] == "failed" and "could not look up" in r["error"]


def test_run_round_each_connection(settings, database, wifi, cable):
    def measure(t, c, ps):
        return {"city": t["city"], "host": t["host"], "address": "198.51.100.1", "method": "icmp",
                "status": "ok", "error": None, **pinger.summarise(5, [10.0] * 5)}

    rows = pinger.run_round(settings, database, [wifi, cable], now=lambda: 1000, measure=measure)
    n = len(settings["ping"]["targets"])
    assert len(rows) == 2 * n
    stored = database.execute("SELECT connection, COUNT(*) FROM pings GROUP BY connection").fetchall()
    assert dict(stored) == {"wifi": n, "cable": n}
    w = database.execute("SELECT * FROM pings WHERE connection='wifi' LIMIT 1").fetchone()
    assert w["wifi_band"] == "5 GHz" and w["wifi_signal_dbm"] == -69 and w["wifi_link_mbps"] == 260.0
    c = database.execute("SELECT * FROM pings WHERE connection='cable' LIMIT 1").fetchone()
    assert c["cable_speed_mbps"] == 1000 and c["wifi_band"] is None


def test_run_round_no_connection(settings, database):
    rows = pinger.run_round(settings, database, [], now=lambda: 1000)
    assert all(r["status"] == "failed" and r["error"] == "no network connection" for r in rows)
    assert database.execute("SELECT COUNT(*) FROM pings WHERE status='failed'").fetchone()[0] == len(rows)
