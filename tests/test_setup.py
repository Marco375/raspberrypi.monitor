"""Repo / environment setup (S03-13 to S03-17): dev vs production, sync check, version, units."""

import subprocess

from collector import __main__ as cli, config, db as dbmod, sync, units
from web import app as web

NOW = 1_800_000_000
PROD = "a" * 40
MAIN = "b" * 40


def fake_git(head=PROD, main=MAIN, dirty="", tags="", reachable=True):
    def run(cmd, cwd=None, capture_output=True, text=True, timeout=None):
        args = cmd[1:]
        out, code = "", 0
        if args[:2] == ["rev-parse", "HEAD"]:
            out = head
        elif args[0] == "tag":
            out = tags
        elif args[0] == "status":
            out = dirty
        elif args[0] == "ls-remote":
            out, code = (f"{main}\trefs/heads/main", 0) if reachable else ("", 128)
        return subprocess.CompletedProcess(cmd, code, out, "")
    return run


def test_version_reads_tag_commit_and_hand_changes():
    v = sync.version(run=fake_git(tags="release-2026-11-29\n"))
    assert v == {"commit": PROD, "short": "aaaaaaa", "tag": "release-2026-11-29", "dirty": False}
    assert sync.version(run=fake_git(dirty=" M web/app.py"))["dirty"] is True
    assert sync.version(run=fake_git(head=""))["commit"] is None


def test_sync_check_logs_one_event_while_out_of_sync(database):
    r = sync.check(database, NOW, run=fake_git(main=PROD))
    assert r["status"] == "ok"
    r = sync.check(database, NOW + 3600, run=fake_git())
    assert r["status"] == "differs" and "aaaaaaa" in r["detail"] and "bbbbbbb" in r["detail"]
    sync.check(database, NOW + 7200, run=fake_git())                       # still differs: no new event
    assert sync.check(database, NOW + 9000, run=fake_git(reachable=False))["status"] == "unknown"
    sync.check(database, NOW + 10800, run=fake_git(main=PROD, dirty=" M collector/db.py"))
    sync.check(database, NOW + 14400, run=fake_git(main=PROD))             # back in line
    ev = [e["title"] for e in dbmod.stored_events(database) if e["type"] == "sync"]
    assert ev == ["Production matches main again", "Production differs from main on GitHub"]
    assert sync.latest(database)["status"] == "ok"


def _app(settings, tmp_path, **kw):
    js = tmp_path / "chart.min.js"
    js.write_text("/* chart */")
    settings["web"]["chartjs_path"] = str(js)
    return web.create_app(settings, now=lambda: NOW,
                          version_fn=lambda: {"commit": PROD, "short": "aaaaaaa", "tag": None, "dirty": False}, **kw)


def test_dev_site_answers_only_the_home_network(settings, tmp_path):
    settings["web"]["environment"] = "dev"
    settings["web"]["local_only_networks"] = ["127.0.0.0/8", "192.0.2.0/24"]
    c = _app(settings, tmp_path).test_client()
    assert c.get("/api/version", environ_overrides={"REMOTE_ADDR": "192.0.2.20"}).status_code == 200
    assert c.get("/", environ_overrides={"REMOTE_ADDR": "203.0.113.9"}).status_code == 403
    assert c.get("/", environ_overrides={"REMOTE_ADDR": "198.51.100.20"}).status_code == 403
    d = c.get("/api/version", environ_overrides={"REMOTE_ADDR": "127.0.0.1"}).get_json()
    assert d["environment"] == "dev" and d["controls_enabled"] is False and d["sync"] is None


def test_dev_without_a_list_still_refuses_the_internet(settings, tmp_path):
    settings["web"]["environment"] = "dev"
    c = _app(settings, tmp_path).test_client()
    assert c.get("/", environ_overrides={"REMOTE_ADDR": "10.1.2.3"}).status_code == 200
    assert c.get("/", environ_overrides={"REMOTE_ADDR": "198.51.100.7"}).status_code == 403


def test_production_answers_everyone_and_reports_sync(settings, database, tmp_path):
    sync.check(database, NOW, run=fake_git())
    c = _app(settings, tmp_path).test_client()
    d = c.get("/api/version", environ_overrides={"REMOTE_ADDR": "198.51.100.7"}).get_json()
    assert d["environment"] == "production" and d["short"] == "aaaaaaa" and d["sync"]["status"] == "differs"


def test_units_for_production_and_dev(settings):
    u = units.render(settings, app_dir="/home/pi/dev/pi-monitor/production", user="pi",
                     settings_path="/home/pi/dev/pi-monitor/config/settings.toml")
    assert "pi-monitor-sync-check.timer" in u and "pi-monitor-dev-web.service" not in u
    assert "Environment=PIMON_SETTINGS=/home/pi/dev/pi-monitor/config/settings.toml" in u["pi-monitor-ping.service"]
    assert "-m collector sync-check" in u["pi-monitor-sync-check.service"]
    settings["web"]["environment"] = "dev"
    settings["web"]["port"] = 8081
    d = units.render(settings, app_dir="/home/pi/dev/pi-monitor/dev", user="pi")
    assert list(d) == ["pi-monitor-dev-web.service"]
    assert "-m web" in d["pi-monitor-dev-web.service"] and "port 8081" in d["pi-monitor-dev-web.service"]


def test_dev_refuses_jobs(settings, tmp_path):
    import tomllib
    settings["web"]["environment"] = "dev"
    p = tmp_path / "dev.toml"
    p.write_text(_toml(settings))
    assert tomllib.loads(p.read_text())["web"]["environment"] == "dev"
    assert cli.main(["--settings", str(p), "ping"]) == 2
    assert cli.main(["--settings", str(p), "speedtest"]) == 2
    assert cli.main(["--settings", str(p), "restart"]) == 2


def test_config_db_file_and_package_speed(settings):
    assert config.db_path(settings).name == "pi-monitor.sqlite3"
    settings["storage"]["db_file"] = "pi-monitor-dev.sqlite3"
    assert config.db_path(settings).name == "pi-monitor-dev.sqlite3"
    assert config.package_speed(settings) == (None, None)
    settings["network"] = {"package_download_mbps": 100, "package_upload_mbps": ""}
    config.validate(settings)
    assert config.package_speed(settings) == (100.0, None)


def _toml(d, prefix=""):
    """Tiny TOML writer for the settings shape (tables, arrays of tables, simple values)."""
    import json
    lines, tables = [], []
    for k, v in d.items():
        if isinstance(v, dict):
            tables.append((k, v))
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            tables.append((k, v))
        else:
            lines.append(f"{k} = {json.dumps(v)}")
    out = "\n".join(lines) + "\n"
    for k, v in tables:
        name = f"{prefix}{k}"
        if isinstance(v, list):
            for item in v:
                out += f"\n[[{name}]]\n" + _toml(item, name + ".")
        else:
            out += f"\n[{name}]\n" + _toml(v, name + ".")
    return out
