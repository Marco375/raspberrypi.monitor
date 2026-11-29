# Pi monitor

## What it is
The first app: a **Raspberry Pi monitoring site**. It keeps an eye on the Pi's health (temperature, throttling and power, processor, memory, fan, storage, uptime, updates) and the internet (speed tests and ping times to eight cities, Johannesburg most of all). It stores every reading on the Pi and shows them on a site with tabs on the home network.

**Site: http://raspberrypi.local:8080** on the home network, and the public address through Caddy. A dev copy runs on its own port on the home network only (see [docs/workflow.md](docs/workflow.md)).

## Status
- **Built** and running on the Pi since 27 Nov 2026 (prompt S01-31).
- The weekly restart and settings changes were added the same day (prompt S01-41).
- Renamed from **network-monitor** to **pi-monitor** and turned into a monitoring site with tabs and system readings (prompt S01-55). Older decisions and reports use the old name. The package was `netmon` and the units were `netmon-*`.
- Decisions: S01-10, S01-23, S01-24, S01-26, S01-27, S01-28, S01-38, S01-39 (busy check 30 seconds, Cape Town and Virginia targets, pings wait for speed test, skip missed speed tests), S01-51 (tabs), S01-52 (system readings), S01-53 (rename; site controls planned separately).

## Where it runs
- Code: this repo, github.com/Marco375/raspberrypi.monitor (public). Work goes through branches into `dev`, then `main` on release; see [docs/workflow.md](docs/workflow.md). Never change code only on the Pi.
- On the Pi everything lives in `~/dev/pi-monitor`:
  - `production/`: checkout of `main`, the live site and all the jobs, with its own Python environment in `production/.venv` (Flask and waitress, plus pytest for the tests).
  - `dev/`: checkout of `dev`, the dev site only (no pings, speed tests or jobs), with its own `.venv`.
  - `data/`: the databases, `pi-monitor.sqlite3` (production) and `pi-monitor-dev.sqlite3` (dev's copy, refreshed on every dev deploy). Deploys never touch production's.
  - `config/`: the real settings, `settings.toml` and `settings-dev.toml` (not in the repo; [`config/settings.example.toml`](config/settings.example.toml) shows every setting).
  - `backups/` (database copies taken before each production deploy) and `logs/` (`deploy.log`).
- System readings and pings are kept in full detail for about 6 months, then only as hourly summaries (see **Archive** below). Everything else is kept.
- Deploy with [`deploy/deploy.sh`](deploy/deploy.sh), on the Pi: `deploy.sh production` deploys exactly the latest `main` (and refuses if production was changed by hand), `deploy.sh dev` the latest `dev`. Each run installs the Python packages, applies database changes, rewrites the systemd units from the settings, restarts them and checks the site reports the deployed commit.

## The site
Four tabs, each at its own address so it can be bookmarked. All times are in Johannesburg time, whatever device opens the site. The site is **read-only**: nothing on it changes the Pi. The latest readings on the open tab refresh every 10 seconds; charts and tables refresh every minute. Nothing is fetched while the page is in a background browser tab.

**Charts and loading** (since 29 Nov 2026, see decisions S03-01 and S03-02). Every chart line has at most about 500 points: 24 hours in 5-minute buckets, 7 days hourly, 30 days 3-hourly, 1 year daily. Each bucket is an average plus its lowest and highest value (shaded behind the System charts; fastest and slowest reply in the ping tooltip). The Pi keeps the 7-day, 30-day and 1-year chart data in memory for 3 minutes. The browser keeps each range it has loaded, so going back to a range is instant, and a newer range choice cancels an older request still on its way. Loading looks the same everywhere: grey placeholders the first time a tab loads, the current chart dimmed with a small spinner while a new range loads, a message with a Retry button if something fails, and a message when a range has no readings. Nothing shows for loads under 150 ms, and with reduced motion turned on the placeholders and spinner stay still.

| Tab | Address | What it shows |
|---|---|---|
| Overview | `/` (also `/overview`) | A quick health check: the internet health score, Pi vitals, temperature, processor, memory and storage right now (each with a 24-hour sparkline), a mini ping map on the main connection (tap it to open the full map), the last speed test, the latest Johannesburg ping, and the warnings below. |
| System | `/system` | Right now: processor temperature, throttling and under-voltage (now and since start-up), input and core voltage, processor use, speed and load, memory and swap, fan, SD card space, uptime, last start-up, next weekly restart, model, OS, kernel and updates waiting. The monitor's own jobs, with when each last ran, the result and when it runs next. Charts of temperature (with the zone above the warning limit shaded), processor, memory and storage (with a line at the warning limit) for 24 hours, 7 days, 30 days or 1 year, with start-ups and restarts as dashed lines. Anything the Pi can't report shows "not available". |
| Network | `/network` | The world ping map at the top, the "At a glance" stats, latest speed test, latest ping per city, a card per city (or the combined delay chart), download and upload charts, internet weather, records, the speed test table and the weekly restarts. |
| Events | `/events` | An events-per-day strip for the last 30 days (tap a day to show only that day), then one timeline, newest first, with a filter by type: start-ups; restarts (weekly and by hand, with how long each waited); skipped and failed speed tests with the reason; throttling or under-voltage when first seen; updates installed (from the Pi's package history); and failed jobs. |

**Look and theme** (since 29 Nov 2026, decisions S04-03 and S04-04). Dark by default, with a light/dark switch in the header; each device remembers its choice (in the browser's storage), and the theme is applied before the page draws. Every chart shares one style: a soft horizontal grid, a gradient under single lines, min–max bands, a hover line with one tooltip for every series at that moment, and a short fade-in the first time it appears (none with reduced motion). Start-ups and restarts show as dashed lines on the System and speed charts, and failed or skipped speed tests as small triangles along the bottom of the speed charts; pointing at a marker says what it was. A package-speed line appears on the speed charts once `[network]` package speeds are set. Both themes pass WCAG AA contrast and use colour-blind-safe colours, always with words or numbers too. No outside libraries or services were added: Chart.js is still the Pi's own copy (S04-05).

**Ping map** (decisions S04-01 and S04-02). A world map (Natural Earth projection, from Natural Earth's public-domain 1:110m data stored on the Pi in `web/static/world-110m.json`; nothing is loaded from outside the Pi) with great-circle lines from Home (Johannesburg, city level) to each city, the latest median ms next to each city, and a small dot that goes out and back along each line, slower for a longer ping. Johannesburg and Cape Town sit in a zoomed inset. Tap or click a city (or tab to it and press Enter) for its details: where it is, connection, latest median and when, usual, difference, loss, jitter and a 24-hour sparkline. It follows the Network connection switch; with "Both" it uses the main connection (the one the health score uses). Each city is coloured against its **usual** (the median of the last 24 hours on the same connection, as for the ping warning):

| Colour | When |
|---|---|
| Green, "Good" | less than 10 ms above usual, nothing lost |
| Amber, "Slower than usual" | 10 ms or more above usual, or 1 ping lost |
| Red, "Poor" | `ping_rise_ms` (20) or more above usual, 2 or more lost, or no reply (dashed red line, no dot) |
| Grey, "Unknown" | the latest reading is older than 3 ping intervals, or fewer than `ping_baseline_min_readings` readings for a usual |

A round where only the target's name lookup failed while other cities answered counts as "not measured" (as for the drops), so the round before it is used. On the dev site, which runs no pings, "older than" is judged against the newest ping in its copy of the data, so the colours are real. The city cards on the Network tab use the same colours. The map data comes from `/api/map` (cached for 55 seconds). With reduced motion turned on, nothing on the map moves.

**Overview warnings** (limits in `settings.toml` `[warnings]`):
- **Hot:** the processor is above 75 °C.
- **Slowed down or under-voltage:** the Pi has throttled itself, capped its speed or hit the soft temperature limit since start-up, or had under-voltage since start-up.
- **Storage:** the SD card is more than 80% full.
- **Failed job:** a job (pings, speed test, system reading, updates count, weekly restart) failed in the last 24 hours.
- **Speed test:** the last speed test was skipped or failed.
- **Johannesburg ping:** the latest ping is 20 ms or more above its usual (the median of the last 24 hours on the same connection, once there are at least 12 readings), or it failed.

**Later additions.** Each tab is a separate section with its own link in the tab bar, so a new tab (Gaming, S01-51) or controls (planned in S01-56) can be added without reworking the others.

## What it does
**System reading, every 10 seconds** (at :05, :15, :25 and so on past each minute, so never at the same moment as a ping round). It uses only tools that come with Raspberry Pi OS:
- `vcgencmd`: throttling and under-voltage flags (`get_throttled`), the 5 V input (`pmic_read_adc EXT5V_V`, Pi 5 only) and core voltage.
- `/sys` and `/proc`: temperature, processor speed, processor use (worked out from the counters at the previous reading), load, memory and swap, fan speed and power, and uptime and start-up time.
- The SD card's space.

Each reading also notes events: a new start-up, and throttling or under-voltage the first time it's seen after a start-up. It also checks the monitor's jobs and notes any run that failed. Table `system_readings` holds the readings and table `events` holds the events.

**Archive, every hour** at :03:30 (`[archive]` in the settings). Each finished hour of system readings and pings is summarised into tables `system_hourly` and `ping_hourly`: count, average, highest and lowest (temperature, processor, memory, swap, SD card; ping delay, loss and jitter per city and connection), and any throttling seen in the hour. The summaries store sums and counts, so they add up exactly into days for the charts, and they are kept for good (a few MB a year). Detailed readings older than `keep_full_days` (183, about 6 months) are then deleted, but only once their hour is summarised. The 24-hour charts use the detailed readings; the 7-day, 30-day and 1-year charts use the summaries, plus the detailed readings for the hour not summarised yet. Speed tests, busy checks, restarts, events and update counts are only a few rows a day and are kept in full. With 6 months of detail the database levels off at roughly 650 MB; SQLite reuses the space of deleted rows, so the file doesn't keep growing.

**Updates waiting, once a day** at 03:30. It counts them with `apt-get -s dist-upgrade` (a simulation) from the package lists the Pi already has, which its own `apt-daily` timer refreshes. Nothing is installed or refreshed. The result goes in table `updates_waiting`. If the Pi was off at 03:30, it counts once after start-up.

**Pings, every minute** (on the minute). About 5 pings to each city, over each connection that's up. Each round stores the median, lowest, highest, jitter (average difference between consecutive replies) and packet loss, plus which method was used.

| City | Target | Where |
|---|---|---|
| Johannesburg | jnb-za-ping.vultr.com | Vultr, Johannesburg |
| Cape Town | dynamodb.af-south-1.amazonaws.com | Amazon Web Services, Cape Town region |
| London | lon-gb-ping.vultr.com | Vultr, London |
| Frankfurt | fra-de-ping.vultr.com | Vultr, Frankfurt |
| Amsterdam | ams-nl-ping.vultr.com | Vultr, Amsterdam |
| Virginia | dynamodb.us-east-1.amazonaws.com | Amazon Web Services, N. Virginia region |
| California | sjo-ca-us-ping.vultr.com | Vultr, Silicon Valley |
| Toronto | tor-ca-ping.vultr.com | Vultr, Toronto |

All eight answer normal ping (checked 27 Nov 2026). Vultr's ping servers are used wherever Vultr has a data centre. Vultr has none in Cape Town or Virginia, so those two use AWS regional addresses. A target can be switched to "tcp443" (time a TCP connection to port 443) or "auto" (ping first, TCP if there's no reply) in the settings.

**Speed test, every 4 hours** (00:02, 04:02, 08:02, 12:02, 16:02, 20:02) with Ookla's official Speedtest CLI (package `speedtest` from Ookla's repository), fixed to server **12286, Afrihost, Johannesburg**. Licence and privacy terms are accepted on each run (personal use). The tests report the provider as Afrihost Fibre. Each test stores the server it used (ID, name and place), and the page shows it in the latest result, in the table and in the chart tooltips, so changing the server keeps the earlier results apart. Switching to rain's server (21439, Johannesburg) was asked for in S01-41. It was checked and works, but the switch is on hold for a decision (see the S01-41 report). If the Pi is off when a test is due, that test is skipped, not run late (S01-39).

**Busy check before every speed test.**
1. The router (TP-Link EX511) reports its total traffic over UPnP. This is read only; nothing on the router is changed. The app reads it twice, 30 s apart (S01-39). **Busy** when more than 10 Mbps is in use (download and upload together).
2. If the router can't be read, it pings Johannesburg 10 times instead. **Busy** when the median is 20 ms or more above the usual (the median of the last 24 hours on the same connection), or if any ping is lost. If there are fewer than 12 readings in the last 24 hours, there's no "usual" yet and only packet loss counts.
3. If busy, it checks again every 15 minutes. If it's still busy after an hour (5 checks), the test is skipped and recorded as "skipped – network busy".
4. Each check is stored (table `busy_checks`) with the method and what it measured. The speed test row holds the last one.

**Wi-Fi and cable.** Every reading records the connection: for Wi-Fi the band, signal (dBm) and link rate; for cable the link speed. When both are connected, the pings run over each, and the speed tests run over each one after the other with a 30 s pause, never at the same time. The app ties each measurement to one connection (Linux `SO_BINDTODEVICE`, ping `-I`, speedtest `--interface`). The timers' services get just the one permission this needs (`CAP_NET_RAW`) and don't run as root.

**Pings during a speed test.** If a ping round is due while a speed test is running, it waits up to 3 minutes for the test to finish. If the test is still running after that, the round runs anyway and is noted.

**Weekly restart, every Monday at 01:00 Johannesburg time** (S01-38). The Pi's clock is set to Africa/Johannesburg, and all timers name that time zone.
1. `pi-monitor-restart.timer` starts `pi-monitor-restart.service` at the day and time in `settings.toml`.
2. It waits 10 s, so a ping round started the same minute shows up. Then it waits for any running ping round or speed test (busy-check retries included) to finish, checking every 5 s, for up to 20 minutes. After 20 minutes it restarts anyway.
3. It restarts the Pi with `sudo systemctl reboot`, using the password-free sudo from S01-20.
4. If the Pi is off at that time, it doesn't restart late: the timer has `Persistent=false`. As a second guard, a run started by the timer more than 10 minutes after the scheduled time is logged as skipped.
5. Each restart is logged in the database (table `restarts`): when it was due, when it started, how long it waited and for what, whether it gave up waiting, when it restarted, and when the Pi was back up. The boot time is filled in when the web page starts. The log is shown on the web page under "Weekly restarts". The system log (`journalctl`) is cleared at each restart on this Pi, so the database is the lasting record.

**Network tab** (started as the original web page):
- At the top: the latest speed test, and the latest ping for each city.
- The ping map, then charts of download and upload speed and a card per city (median ping for the chosen range on a log scale, with its min–max band; "One chart" shows the combined delay chart instead), for 24 hours, 7 days, 30 days or 1 year, and for both connections, Wi-Fi only or cable only. Cable lines are dashed.
- A table of the last 50 speed tests, including skipped and failed ones, with the server, the reason and the busy check.
- A table of the weekly restarts.
- Chart.js comes from the Debian package `libjs-chart.js`, stored on the Pi, so the page works without internet.

## Settings
Everything you might want to change is in the settings file: the cities and their targets, the schedules, the speed test server, the busy-check limits, the warning limits and the internet package speed. The real files are on the Pi in `~/dev/pi-monitor/config/`; [`config/settings.example.toml`](config/settings.example.toml) in the repo shows every setting with notes. After changing the real file, deploy again so the timers are rewritten.

- **Change a city or target:** edit or add a `[[ping.targets]]` block (city, host, method).
- **Change the schedules:** `[schedule]`. `ping_every_minutes` must divide 60, and `speedtest_every_hours` must divide 24. The weekly restart is `restart_day` (Mon to Sun), `restart_time` (24-hour HH:MM) and `restart_wait_minutes`. `timezone` is the Pi's time zone. `system_every_seconds` (5, 10, 15, 20, 30 or 60) is how often the system reading is taken and `system_second` how many seconds past the minute it starts, and `updates_time` is when updates are counted. `[archive]` `keep_full_days` is how long detailed readings are kept (at least 7) and `run_at` when in each hour the archive runs. Deploying rewrites the Pi's timers to match.
- **Change the speed test server:** `[speedtest] server_id`. Run `speedtest -L` on the Pi to list nearby servers.
- **Change the busy limits:** `[busy]`. `router_sample_seconds` (now 30) is how long the router is read.
- **Move Home or a city on the map:** `[map]` `home_lat`, `home_lon` and `home_label` (optional; Johannesburg, "Home" if left out), and optional `lat` / `lon` in a `[[ping.targets]]` block. The eight current cities are in the map's own table; a new city with no `lat` / `lon` is left off the map with a note.
- **Change the warning limits:** `[warnings]`: `temp_c`, `disk_pct`, `job_failed_hours`, and for the ping warning `ping_city`, `ping_rise_ms`, `ping_baseline_hours` and `ping_baseline_min_readings`.

## Running on the Pi
| Unit | What it does |
|---|---|
| `pi-monitor-ping.timer` → `pi-monitor-ping.service` | one ping round every minute |
| `pi-monitor-speedtest.timer` → `pi-monitor-speedtest.service` | busy check and speed test every 4 hours |
| `pi-monitor-restart.timer` → `pi-monitor-restart.service` | the weekly restart, Monday 01:00 |
| `pi-monitor-system.timer` → `pi-monitor-system.service` | a system reading every 10 seconds |
| `pi-monitor-updates.timer` → `pi-monitor-updates.service` | counts waiting updates once a day |
| `pi-monitor-archive.timer` → `pi-monitor-archive.service` | hourly summaries, and deletes detail older than `keep_full_days` |
| `pi-monitor-sync-check.timer` → `pi-monitor-sync-check.service` | every hour at :17, checks production runs exactly the latest `main` on GitHub |
| `pi-monitor-web.service` | the production site, always on, restarts if it stops |
| `pi-monitor-dev-web.service` | the dev site (home network only), always on |

All of them start by themselves after a reboot. Logs since the last start-up: `journalctl -u pi-monitor-ping` (or any unit name above).

## Code
- `collector/`: everything that takes and stores readings. `pinger.py`: ping rounds. `speedtest.py`: speed tests. `busy.py` and `upnp.py`: the busy check. `interfaces.py`: Wi-Fi/cable detection. `restart.py`: the weekly restart. `system.py`: system readings, updates count and job status. `health.py`: the Overview warnings and the Events timeline. `archive.py`: hourly summaries and clean-up. `sync.py`: the hourly production-vs-main check and the version line. `db.py`: the database. `config.py`: loading the settings. `units.py`: the systemd units. Run as `python -m collector <job>`.
- `web/`: the site. `app.py` (Flask, run as `python -m web`) and `static/` (one page; `app.js` shows the tab for the address). `static/sw.js` is the service worker that makes the site installable (served at `/sw.js`; app.py fills in a version made from the shell files, so it updates by itself). `static/icons/`: the chip icon, SVG sources plus generated PNG/ICO, served from the site root. `tools/make_icons.py` regenerates the PNG/ICO on the PC (setup steps at the top of the script). `tools/make_map.py` remakes `static/world-110m.json` from Natural Earth (public domain) on the PC. `static/theme.js` applies the saved light/dark theme before the page draws. `web/geo.py`: the ping map's city table and colours (`/api/map`).
- `config/settings.example.toml`: every setting, with notes. `deploy/deploy.sh`: the deploy script (runs on the Pi). `docs/workflow.md`: branches, releases and environments.
- `tests/`: automated tests using sample data, not the real internet. On the Pi: `.venv/bin/python -m pytest`.

