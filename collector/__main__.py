"""Command line: python -m collector <ping|speedtest|system|updates|archive|restart|sync-check|migrate|
detect|check-settings|render-units>. The site itself is python -m web."""

import argparse
import sys

from . import config


def main(argv=None):
    p = argparse.ArgumentParser(prog="collector")
    p.add_argument("--settings", help="settings file (default: $PIMON_SETTINGS, else config/settings.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ping", help="run one round of pings")
    sub.add_parser("speedtest", help="busy check, then a speed test over each connection")
    sub.add_parser("system", help="take one system reading")
    sub.add_parser("updates", help="count waiting updates (nothing is installed)")
    sub.add_parser("archive", help="summarise finished hours and delete detail older than archive.keep_full_days")
    sub.add_parser("restart", help="wait for running pings and speed tests, then restart the Pi")
    sub.add_parser("sync-check", help="compare production's commit with main on GitHub")
    sub.add_parser("migrate", help="create any new tables or indexes the code needs (keeps all data)")
    sub.add_parser("detect", help="show which connections are up")
    sub.add_parser("check-settings", help="check the settings file")
    ru = sub.add_parser("render-units", help="write the systemd units")
    ru.add_argument("--out", required=True)
    ru.add_argument("--app-dir", help="code folder the units run from (default: this checkout)")
    ru.add_argument("--settings-path", help="settings file the units use (sets PIMON_SETTINGS)")
    a = p.parse_args(argv)
    settings = config.load(a.settings)

    if config.environment(settings) == "dev" and a.cmd in ("ping", "speedtest", "system", "updates", "archive",
                                                           "restart", "sync-check"):
        print(f"refused: '{a.cmd}' doesn't run on the dev site (no pings, speed tests or actions on the Pi)")
        return 2
    if a.cmd == "ping":
        from . import pinger
        pinger.main(settings)
    elif a.cmd == "speedtest":
        from . import speedtest
        speedtest.main(settings)
    elif a.cmd == "system":
        from . import system
        system.main(settings)
    elif a.cmd == "updates":
        from . import system
        system.main_updates(settings)
    elif a.cmd == "archive":
        from . import archive
        archive.main(settings)
    elif a.cmd == "restart":
        from . import restart
        restart.main(settings)
    elif a.cmd == "sync-check":
        from . import sync
        sync.main(settings)
    elif a.cmd == "migrate":
        from . import db as dbmod
        d = dbmod.connect(config.db_path(settings))
        print(f"database {config.db_path(settings)} at schema version {d.execute('PRAGMA user_version').fetchone()[0]}")
        d.close()
    elif a.cmd == "detect":
        from .interfaces import detect
        conns = detect()
        print("\n".join(c.label() for c in conns) or "no connection")
    elif a.cmd == "check-settings":
        print(f"settings OK ({config.environment(settings)}): {len(settings['ping']['targets'])} cities, pings every "
              f"{settings['schedule']['ping_every_minutes']} min, system reading every "
              f"{settings['schedule'].get('system_every_seconds', 60)} s, speed test every "
              f"{settings['schedule']['speedtest_every_hours']} h, server {settings['speedtest']['server_id']}, "
              f"full detail kept {settings['archive']['keep_full_days']} days, "
              f"restart {settings['schedule']['restart_day']} {settings['schedule']['restart_time']} "
              f"{settings['schedule']['timezone']}, database {config.db_path(settings)}")
    elif a.cmd == "render-units":
        from . import units
        print("\n".join(units.write(settings, a.out, app_dir=a.app_dir, settings_path=a.settings_path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
