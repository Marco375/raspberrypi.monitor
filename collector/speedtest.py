"""Speed tests with Ookla's Speedtest CLI, after a busy check, over each connection in turn."""

import json
import subprocess
import time

from . import busy as busymod, config, db as dbmod
from .interfaces import NO_CONNECTION, detect
from .locks import network_lock

SKIPPED_BUSY = "skipped – network busy"


def build_command(st, interface=None):
    cmd = [st["binary"], "--accept-license", "--accept-gdpr", "--format=json",
           "--progress=no", f"--server-id={int(st['server_id'])}"]
    if interface:
        cmd.append(f"--interface={interface}")
    return cmd


def _json_lines(text):
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                pass


def parse_result(stdout):
    """Turns the CLI's JSON result into a row. Returns None if there's no result."""
    for d in _json_lines(stdout):
        if d.get("type") != "result":
            continue
        dl, ul, pg = d.get("download", {}), d.get("upload", {}), d.get("ping", {})
        srv = d.get("server", {})
        mbps = lambda b: round(b * 8 / 1e6, 2) if b is not None else None
        return {
            "download_mbps": mbps(dl.get("bandwidth")),
            "upload_mbps": mbps(ul.get("bandwidth")),
            "latency_ms": pg.get("latency"),
            "jitter_ms": pg.get("jitter"),
            "packet_loss_pct": d.get("packetLoss"),
            "download_bytes": dl.get("bytes"),
            "upload_bytes": ul.get("bytes"),
            "server_id": srv.get("id"),
            "server_name": srv.get("name"),
            "server_location": srv.get("location"),
            "isp": d.get("isp"),
            "result_url": (d.get("result") or {}).get("url"),
            "raw_json": json.dumps(d),
        }
    return None


def parse_error(stdout, stderr, returncode):
    msgs = [d.get("message") for d in _json_lines(stdout) if d.get("level") == "error" or d.get("type") == "error"]
    msgs += [d.get("message") or d.get("error") for d in _json_lines(stderr)]
    msgs = [m for m in msgs if m]
    if msgs:
        return "; ".join(msgs)
    text = (stderr or stdout or "").strip()
    return text.splitlines()[-1] if text else f"speedtest exited with code {returncode}"


def run_cli(st, interface, run=subprocess.run):
    """Runs one test. Returns (row values, error)."""
    try:
        p = run(build_command(st, interface), capture_output=True, text=True, timeout=st["timeout_seconds"])
    except subprocess.TimeoutExpired:
        return None, f"speed test took longer than {st['timeout_seconds']} s"
    except OSError as e:
        return None, f"couldn't run speedtest: {e}"
    res = parse_result(p.stdout)
    if p.returncode == 0 and res:
        return res, None
    return None, parse_error(p.stdout, p.stderr, p.returncode)


def _busy_fields(last, checks):
    return {"busy_method": last.method if last else None, "busy_value": last.value if last else None,
            "busy_detail": last.detail if last else None, "busy_checks": len(checks)}


def run_all(settings, database, detect_fn=detect, check_fn=None, cli=run_cli, sleep=time.sleep,
            now=time.time, lock=None, log=print):
    """Busy check then speed test, over each connection one after the other."""
    st, bs = settings["speedtest"], settings["busy"]
    check_fn = check_fn or (lambda c: busymod.check(settings, database, c, sleep=sleep, now=now))
    lock = lock or (lambda: network_lock(str(config.data_dir(settings) / "network.lock"), 120, sleep=sleep))
    conns = detect_fn()
    ids = []
    if not conns:
        ids.append(dbmod.insert(database, "speedtests", {
            **NO_CONNECTION, "ts": int(now()), "status": "failed", "reason": "no network connection",
            "server_id": st["server_id"], "busy_checks": 0}))
        log("speed test: no network connection")
        return ids

    for i, conn in enumerate(conns):
        if i:
            log(f"pausing {st['pause_between_seconds']} s before the next connection")
            sleep(st["pause_between_seconds"])
        last, checks, skipped = busymod.wait_until_quiet(lambda: check_fn(conn), bs, sleep=sleep, now=now)
        row = {"server_id": st["server_id"], **_busy_fields(last, checks)}
        if skipped:
            row.update(conn.fields(), ts=int(now()), status="skipped", reason=SKIPPED_BUSY)
            log(f"speed test over {conn.label()}: {SKIPPED_BUSY}")
        else:
            # Read the link details again just before the test (Wi-Fi can change while waiting).
            current = {c.interface: c for c in detect_fn()}.get(conn.interface)
            if current is None:
                row.update(conn.fields(), ts=int(now()), status="failed",
                           reason=f"{conn.interface} disconnected before the test")
            else:
                with lock():
                    ts = int(now())
                    res, err = cli(st, current.interface)
                row.update(current.fields(), ts=ts)
                if res:
                    row.update(res, status="ok")
                    log(f"speed test over {current.label()}: down {res['download_mbps']} Mbps, "
                        f"up {res['upload_mbps']} Mbps, ping {res['latency_ms']} ms")
                else:
                    row.update(status="failed", reason=err)
                    log(f"speed test over {current.label()}: FAILED - {err}")
        sid = dbmod.insert(database, "speedtests", row)
        ids.append(sid)
        for c in checks:
            dbmod.insert(database, "busy_checks", {
                "ts": c.ts, "speedtest_id": sid, "interface": conn.interface, "connection": conn.connection,
                "method": c.method, "value": c.value, "threshold": c.threshold, "busy": int(c.busy),
                "detail": c.detail})
    return ids


def main(settings):
    database = dbmod.connect(config.db_path(settings))
    return run_all(settings, database)
