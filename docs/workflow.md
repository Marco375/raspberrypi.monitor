# Workflow: branches, releases and environments (pi-monitor)

A copy of the rules in the project's `CLAUDE.md` (decisions S03-13 to S03-18.1).

These rules start applying once the repo setup is done (the pi-monitor folder is a git checkout of the GitHub repo with a dev branch, and the dev site is running). Until then, work as before.

## Environments
- Production: the live site at pi.marcoserfontein.co.za, run from pi-monitor/production on the Pi. It always runs exactly the latest commit on main.
- Dev: run from pi-monitor/dev on the Pi, on the dev branch, reachable only on my home network. Never add it to the subdomain, the router or anything public; it refuses requests from outside the home network. It uses its own copy of the production database (refreshed on every dev deploy), runs no speed tests or pings, has controls that act on the Pi switched off, and shows a clear DEV banner.

## Folders
- In the project folder, CLAUDE.md, decisions, info, the SSH details folder and reports stay outside the repo and are never committed. The pi-monitor folder is the git checkout of github.com/Marco375/raspberrypi.monitor.
- The repo is public. Never commit passwords, keys, tokens, SSH details, IP addresses, real config files, databases or logs. Real settings live in config on the Pi; the repo only holds example settings.
- On the Pi, pi-monitor holds production, dev, data, config, backups and logs. Databases live in data, outside the code, so deploys never touch them.

## Branches
- main is production. Never commit or push to main directly.
- dev is the dev site. All work reaches dev first.
- Each prompt gets its own branch from the latest dev: feature/<short-name>, fix/<short-name> or chore/<short-name> (lowercase, hyphens, a few words). Delete it after merging.
- PR descriptions name the session and section the work comes from, like the decision files.

## Every normal run
1. Branch from the latest dev.
2. Build and test.
3. Open a PR into dev, merge it yourself, deploy the dev site and check it works.
4. End the report with the dev site link and a list of everything in dev that isn't in main yet (waiting for my approval).
5. Leave the pi-monitor folder on the dev branch at the end of the run.

## Releases (only when the prompt says I approved it)
1. Back up the production database.
2. Open a PR from dev into main, merge it, and tag the merge release-YYYY-MM-DD (add -2, -3 for more releases on the same day).
3. Deploy to production straight away with the deploy script, in the same run.
4. Check production: the site works and runs exactly the latest main commit.
5. If the check fails, revert the release on main, deploy again so production and main match, and explain in the report.

A release takes everything in dev. Never release unless the prompt says I approved it. If something in dev isn't approved, the prompt will say to take it out of dev first.

## Main and production always match
- Never merge into main without deploying production in the same run.
- Deploy only with the deploy script. It deploys exactly the latest main and refuses if production has been changed by hand.
- Never edit production files on the Pi by hand, not even for a quick fix. Urgent fixes go through dev too (fix branch, dev, release).
- An hourly check on the Pi compares production with main on GitHub. If they differ, the site shows a warning banner and logs an event. If you find them out of sync, back up what's in production, deploy main with the deploy script to bring them back in line, and put it at the top of the report.

## How this is set up on the Pi
| | Production | Dev |
|---|---|---|
| Code | `~/dev/pi-monitor/production` (checkout of main) | `~/dev/pi-monitor/dev` (checkout of dev) |
| Settings | `~/dev/pi-monitor/config/settings.toml` | `~/dev/pi-monitor/config/settings-dev.toml` |
| Database | `~/dev/pi-monitor/data/pi-monitor.sqlite3` | `~/dev/pi-monitor/data/pi-monitor-dev.sqlite3` (copy of production's, refreshed on every dev deploy) |
| Units | `pi-monitor-*` (jobs, site, hourly sync check) | `pi-monitor-dev-web.service` (site only) |
| Deploy | `~/dev/pi-monitor/production/deploy/deploy.sh production` | `~/dev/pi-monitor/dev/deploy/deploy.sh dev` |
| Address | port 8080; the public subdomain goes through Caddy | its own port, home network only |

Database backups (before each production deploy) go to `~/dev/pi-monitor/backups`, and the deploy log to `~/dev/pi-monitor/logs/deploy.log`.
