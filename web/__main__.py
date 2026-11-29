"""python -m web [--settings FILE]: serves the site (production or dev, from the settings)."""

import argparse
import sys

from collector import config

from .app import main as serve


def main(argv=None):
    p = argparse.ArgumentParser(prog="web")
    p.add_argument("--settings", help="settings file (default: $PIMON_SETTINGS, else config/settings.toml)")
    a = p.parse_args(argv)
    serve(config.load(a.settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
