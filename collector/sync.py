"""Hourly sync check: does production run exactly the latest commit on main on GitHub?

Runs on the Pi from pi-monitor-sync-check.timer in the production folder. It compares the commit
checked out there (and whether any file was changed by hand) with main on GitHub, and stores the
result in sync_checks. If they differ, the site shows a warning banner, and an event is logged the
first time it's seen (Events, type "sync"). If GitHub can't be reached, the result is "unknown":
no banner and no event, just a note in the table.

Also gives the site its version line (environment, release tag or commit) from the code folder.
"""

import subprocess
import time

from . import config, db as dbmod

REPO_URL = "https://github.com/Marco375/raspberrypi.monitor"


def git(args, cwd=None, run=subprocess.run, timeout=30):
    """Runs git and returns its output, or None if it failed or took too long."""
    try:
        r = run(["git", *args], cwd=cwd or config.APP_DIR, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def version(cwd=None, run=subprocess.run):
    """{'commit': full hash, 'short': 7 characters, 'tag': release tag on this commit or None,
    'dirty': True if files were changed by hand}. Empty values outside a git checkout."""
    commit = git(["rev-parse", "HEAD"], cwd, run)
    if not commit:
        return {"commit": None, "short": None, "tag": None, "dirty": None}
    tags = git(["tag", "--points-at", "HEAD", "--list", "release-*"], cwd, run) or ""
    tag = sorted(tags.split())[-1] if tags.strip() else None
    status = git(["status", "--porcelain", "--untracked-files=no"], cwd, run)
    return {"commit": commit, "short": commit[:7], "tag": tag, "dirty": bool(status) if status is not None else None}


def remote_main(run=subprocess.run, url=REPO_URL):
    """The commit main points at on GitHub, or None if GitHub can't be reached."""
    out = git(["ls-remote", url, "refs/heads/main"], run=run, timeout=60)
    return out.split()[0] if out else None


def check(database, now=None, run=subprocess.run, cwd=None, url=REPO_URL):
    """Compares production with main on GitHub, stores the result and returns it."""
    now = int(now or time.time())
    v = version(cwd, run)
    main = remote_main(run, url)
    if not v["commit"] or main is None:
        status = "unknown"
        detail = "couldn't read the production commit" if not v["commit"] else "couldn't reach GitHub"
    elif v["commit"] != main or v["dirty"]:
        status = "differs"
        bits = []
        if v["commit"] != main:
            bits.append(f"production runs {v['short']}, main on GitHub is {main[:7]}")
        if v["dirty"]:
            bits.append("files in production were changed by hand")
        detail = "; ".join(bits)
    else:
        status = "ok"
        detail = f"production runs {v['short']}, the latest main"
    prev = latest(database, known=True)
    dbmod.insert(database, "sync_checks", {"ts": now, "prod_commit": v["commit"], "main_commit": main,
                                           "dirty": None if v["dirty"] is None else int(v["dirty"]),
                                           "status": status, "detail": detail})
    if status == "differs" and (prev is None or prev["status"] != "differs"):
        dbmod.insert(database, "events", {"ts": now, "type": "sync", "title": "Production differs from main on GitHub",
                                          "detail": detail})
    elif status == "ok" and prev is not None and prev["status"] == "differs":
        dbmod.insert(database, "events", {"ts": now, "type": "sync", "title": "Production matches main again",
                                          "detail": detail})
    return {"status": status, "detail": detail, "prod_commit": v["commit"], "main_commit": main}


def latest(database, known=False):
    """The latest check (known=True: the latest that reached GitHub, 'ok' or 'differs')."""
    where = "WHERE status<>'unknown' " if known else ""
    r = database.execute(f"SELECT * FROM sync_checks {where}ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def main(settings):
    database = dbmod.connect(config.db_path(settings))
    r = check(database)
    print(f"sync check: {r['status']} ({r['detail']})")
    database.close()
