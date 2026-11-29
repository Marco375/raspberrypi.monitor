import json
from contextlib import nullcontext
from types import SimpleNamespace

from collector import speedtest
from collector.busy import BusyResult

RESULT = {
    "type": "result", "timestamp": "2026-11-27T15:30:00Z",
    "ping": {"jitter": 0.8, "latency": 6.1, "low": 5.2, "high": 7.9},
    "download": {"bandwidth": 11_250_000, "bytes": 120_000_000, "elapsed": 10000},
    "upload": {"bandwidth": 6_250_000, "bytes": 60_000_000, "elapsed": 10000},
    "packetLoss": 0, "isp": "Example ISP",
    "interface": {"internalIp": "192.0.2.5", "name": "wlan0", "isVpn": False},
    "server": {"id": 12286, "host": "spdtest-teraco.afrihost.com", "port": 8080, "name": "Afrihost",
               "location": "Johannesburg", "country": "South Africa"},
    "result": {"id": "abc", "url": "https://www.speedtest.net/result/c/abc", "persisted": True},
}
ERROR_OUT = ('{"type":"log","timestamp":"2026-11-27T15:30:00Z","message":"Configuration - '
             'Couldn\'t resolve host name (HostNotFoundException)","level":"error"}\n')


def test_parse_result():
    r = speedtest.parse_result("\n" + json.dumps(RESULT) + "\n")
    assert r["download_mbps"] == 90.0          # 11.25 MB/s * 8
    assert r["upload_mbps"] == 50.0
    assert r["latency_ms"] == 6.1 and r["jitter_ms"] == 0.8 and r["packet_loss_pct"] == 0
    assert r["server_id"] == 12286 and r["server_location"] == "Johannesburg"
    assert r["result_url"].endswith("/abc")
    assert speedtest.parse_result(ERROR_OUT) is None


def test_parse_error():
    assert "Couldn't resolve host name" in speedtest.parse_error(ERROR_OUT, "", 2)
    assert speedtest.parse_error("", "", 7) == "speedtest exited with code 7"


def test_build_command():
    st = {"binary": "/usr/bin/speedtest", "server_id": 12286}
    cmd = speedtest.build_command(st, "eth0")
    assert "--accept-license" in cmd and "--accept-gdpr" in cmd
    assert "--server-id=12286" in cmd and "--interface=eth0" in cmd and "--format=json" in cmd


def test_run_cli_ok_and_failed():
    st = {"binary": "speedtest", "server_id": 1, "timeout_seconds": 10}
    ok = lambda cmd, **kw: SimpleNamespace(stdout=json.dumps(RESULT), stderr="", returncode=0)
    res, err = speedtest.run_cli(st, "wlan0", run=ok)
    assert err is None and res["download_mbps"] == 90.0
    bad = lambda cmd, **kw: SimpleNamespace(stdout=ERROR_OUT, stderr="", returncode=2)
    res, err = speedtest.run_cli(st, "wlan0", run=bad)
    assert res is None and "resolve" in err


QUIET = lambda c: BusyResult(False, "router", 0.4, 10, "router traffic 0.40 Mbps")
BUSY = lambda c: BusyResult(True, "router", 25.0, 10, "router traffic 25.00 Mbps")


def run_all(settings, database, clock, conns, check, cli, events=None):
    events = events if events is not None else []

    def cli_wrapped(st, iface):
        events.append(("start", iface))
        r = cli(st, iface)
        events.append(("end", iface))
        return r

    def lock():
        events.append(("lock",))
        return nullcontext(True)

    return speedtest.run_all(settings, database, detect_fn=lambda: conns, check_fn=check, cli=cli_wrapped,
                             sleep=clock.sleep, now=clock.now, lock=lock, log=lambda m: None)


def ok_cli(st, iface):
    return speedtest.parse_result(json.dumps(RESULT)), None


def test_one_connection_ok(settings, database, clock, wifi):
    ids = run_all(settings, database, clock, [wifi], QUIET, ok_cli)
    row = database.execute("SELECT * FROM speedtests WHERE id=?", ids).fetchone()
    assert row["status"] == "ok" and row["connection"] == "wifi" and row["download_mbps"] == 90.0
    assert row["wifi_band"] == "5 GHz" and row["busy_method"] == "router" and row["busy_checks"] == 1
    checks = database.execute("SELECT * FROM busy_checks WHERE speedtest_id=?", ids).fetchall()
    assert len(checks) == 1 and checks[0]["busy"] == 0


def test_both_connections_one_after_the_other(settings, database, clock, wifi, cable):
    events = []
    ids = run_all(settings, database, clock, [wifi, cable], QUIET, ok_cli, events)
    assert len(ids) == 2
    starts = [e for e in events if e[0] in ("start", "end")]
    # Each test ends before the next starts: never at the same time.
    assert starts == [("start", "wlan0"), ("end", "wlan0"), ("start", "eth0"), ("end", "eth0")]
    assert settings["speedtest"]["pause_between_seconds"] in clock.sleeps
    rows = database.execute("SELECT connection, cable_speed_mbps FROM speedtests ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["wifi", "cable"] and rows[1][1] == 1000


def test_skipped_when_busy(settings, database, clock, wifi):
    ids = run_all(settings, database, clock, [wifi], BUSY, ok_cli)
    row = database.execute("SELECT * FROM speedtests WHERE id=?", ids).fetchone()
    assert row["status"] == "skipped" and row["reason"] == "skipped – network busy"
    assert row["busy_checks"] == 5 and row["download_mbps"] is None
    assert database.execute("SELECT COUNT(*) FROM busy_checks WHERE busy=1").fetchone()[0] == 5


def test_failed_test_is_stored_with_reason(settings, database, clock, wifi):
    ids = run_all(settings, database, clock, [wifi], QUIET, lambda st, i: (None, "server unreachable"))
    row = database.execute("SELECT * FROM speedtests WHERE id=?", ids).fetchone()
    assert row["status"] == "failed" and row["reason"] == "server unreachable"


def test_no_connection(settings, database, clock):
    ids = run_all(settings, database, clock, [], QUIET, ok_cli)
    row = database.execute("SELECT * FROM speedtests WHERE id=?", ids).fetchone()
    assert row["status"] == "failed" and row["reason"] == "no network connection"
