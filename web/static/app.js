"use strict";
// Raspberry Pi Monitor. Tabs: Overview, System, Network, Events, each at its own address.
// Data comes from /api/*; Chart.js is served from the Pi itself. Read-only.

const state = { range: "24h", conn: "all", sysRange: "24h", evType: "all", tab: "overview", wxMetric: "download", wxRange: "30d" };
// Times are shown in the Pi's time zone (from settings.toml), whatever device the page is opened on.
let TZ = "Africa/Johannesburg";
const charts = {};
const CITY_COLOURS = ["#2563eb", "#16a34a", "#dc2626", "#9333ea", "#0891b2", "#ca8a04", "#db2777", "#4b5563",
                      "#65a30d", "#ea580c"];
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const CONN_NAME = { wifi: "Wi-Fi", cable: "Cable" };

// Every request gives up after FETCH_TIMEOUT_MS. `signal` lets a newer request cancel an older one:
// a cancelled request throws an error marked `superseded`, which is never shown as a failure.
const FETCH_TIMEOUT_MS = 20000;
async function getJSON(url, signal) {
  const ctl = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; ctl.abort(); }, FETCH_TIMEOUT_MS);
  const cancel = () => ctl.abort();
  if (signal) { if (signal.aborted) ctl.abort(); else signal.addEventListener("abort", cancel, { once: true }); }
  try {
    const r = await fetch(url, { cache: "no-store", signal: ctl.signal });
    if (!r.ok) throw new Error(`The Pi answered with an error (${r.status})`);
    return await r.json();
  } catch (e) {
    if (timedOut) throw new Error(`No answer from the Pi within ${FETCH_TIMEOUT_MS / 1000} seconds`);
    if (e.name === "AbortError") throw Object.assign(new Error("superseded"), { superseded: true });
    if (e instanceof TypeError) throw new Error("The Pi can't be reached");
    throw e;
  } finally {
    clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", cancel);
  }
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function when(ts) {
  return new Date(ts * 1000).toLocaleString([], { timeZone: TZ, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
function serverText(r) {
  if (!r.server_id && !r.server_name) return "";
  return r.server_name ? `${r.server_name}${r.server_id ? ` (${r.server_id})` : ""}` : `server ${r.server_id}`;
}
function dur(s) {
  if (s == null) return "–";
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}
function whenSec(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { timeZone: TZ, hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function ago(ts, now) {
  const s = Math.max(0, Math.round(now - ts));
  if (s < 2) return "just now";
  if (s < 60) return `${s} s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} days ago`;
}
function num(v, d = 1) { return v == null ? "–" : Number(v).toFixed(d); }
function connText(r) {
  if (!r.connection) return "none";
  if (r.connection === "wifi") {
    const bits = [r.wifi_band, r.wifi_signal_dbm != null ? `${r.wifi_signal_dbm} dBm` : null,
                  r.wifi_link_mbps ? `${r.wifi_link_mbps} Mbit/s` : null].filter(Boolean);
    return `<span class="pill wifi">Wi-Fi</span> ${esc(bits.join(", "))}`;
  }
  return `<span class="pill cable">Cable</span> ${r.cable_speed_mbps ? esc(r.cable_speed_mbps + " Mbit/s") : ""}`;
}

function xAxis(range = state.range) {
  const span = { "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400 }[range] * 1000;
  const now = Date.now();
  return {
    type: "linear", min: now - span, max: now,
    ticks: { color: css("--muted"), maxTicksLimit: 8,
             callback: (v) => new Date(v).toLocaleString([], range === "24h"
               ? { timeZone: TZ, hour: "2-digit", minute: "2-digit" } : range === "1y" ? { timeZone: TZ, month: "short", year: "2-digit" }
               : { timeZone: TZ, day: "numeric", month: "short" }) },
    grid: { color: css("--line") },
  };
}

function drawChart(id, datasets, yTitle, log = false, range = state.range, yMax = undefined) {
  if (charts[id]) charts[id].destroy();
  const muted = css("--muted");
  charts[id] = new Chart(document.getElementById(id), {
    type: "line",
    data: { datasets },
    options: {
      animation: false, maintainAspectRatio: false, parsing: false, normalized: true,
      interaction: { mode: "nearest", intersect: false },
      scales: {
        x: xAxis(range),
        y: { type: log ? "logarithmic" : "linear", beginAtZero: !log, max: yMax,
             title: { display: true, text: yTitle, color: muted },
             ticks: { color: muted, callback: (v) => (log ? (["1","2","5"].includes(String(v)[0]) ? v : "") : v) },
             grid: { color: css("--line") } },
      },
      plugins: {
        legend: { labels: { color: css("--text"), boxWidth: 14, filter: (item, data) => !data.datasets[item.datasetIndex].noLegend } },
        tooltip: { callbacks: {
          title: (items) => items.length ? new Date(items[0].parsed.x).toLocaleString([], { timeZone: TZ }) : "",
          label: (it) => `${it.dataset.label}: ${num(it.parsed.y)} ${yTitle}`,
          afterLabel: (it) => it.raw && it.raw.server ? `Server: ${it.raw.server}`
            : it.raw && it.raw.hi != null ? `Fastest–slowest reply: ${num(it.raw.lo)}–${num(it.raw.hi)} ${yTitle}` : "" } },
      },
    },
  });
}

// Charts: each draw function returns, per chart, whether it had any readings (for the empty message).
function drawSpeed(d, range, conn) {
  return [["c-dl", "download_mbps"], ["c-ul", "upload_mbps"]].map(([id, key]) => {
    const sets = [];
    for (const c of ["wifi", "cable"]) {
      const pts = d.points.filter((p) => p.connection === c).map((p) => ({ x: p.ts * 1000, y: p[key], server: serverText(p) }));
      if (!pts.length && (conn !== "all" || c === "cable")) continue;
      const col = css(c === "wifi" ? "--wifi" : "--cable");
      sets.push({ label: CONN_NAME[c], data: pts, borderColor: col, backgroundColor: col, pointRadius: 3, tension: 0.2 });
    }
    drawChart(id, sets, "Mbps", false, range);
    return sets.some((x) => x.data.length);
  });
}
function loadSpeed() {
  const { range, conn } = state;
  return chartGroup("speed", `/api/speed?range=${range}&connection=${conn}`, ["c-dl", "c-ul"], (d) => drawSpeed(d, range, conn));
}

function drawPings(d, range) {
  const sets = [];
  const conns = [...new Set(d.rows.map((r) => r.connection))].sort((a, b) => (a === "wifi" ? -1 : 1));
  d.cities.forEach((city, i) => {
    for (const c of conns) {
      const pts = d.rows.filter((r) => r.city === city && r.connection === c && r.ms != null)
                        .map((r) => ({ x: r.t * 1000, y: r.ms, lo: r.ms_min, hi: r.ms_max }));
      if (!pts.length) continue;
      const col = CITY_COLOURS[i % CITY_COLOURS.length];
      sets.push({ label: conns.length > 1 ? `${city} (${CONN_NAME[c]})` : city, data: pts, borderColor: col,
                  backgroundColor: col, borderDash: c === "cable" ? [6, 4] : [], pointRadius: 0, borderWidth: 1.6,
                  spanGaps: d.bucket_seconds * 2500 });
    }
  });
  drawChart("c-ping", sets, "ms", true, range);
  return [sets.length > 0];
}
function loadPings() {
  const { range, conn } = state;
  return chartGroup("pings", `/api/pings?range=${range}&connection=${conn}`, ["c-ping"], (d) => drawPings(d, range));
}

async function loadLatest(signal) {
  const d = await getJSON("/api/latest", signal);
  if (d.timezone) TZ = d.timezone;
  const ok = d.speedtest_ok, last = d.speedtest;
  if (ok) {
    document.getElementById("dl").textContent = num(ok.download_mbps);
    document.getElementById("ul").textContent = num(ok.upload_mbps);
    document.getElementById("lat").textContent = num(ok.latency_ms);
    document.getElementById("speed-meta").innerHTML =
      `${esc(when(ok.ts))} (${esc(ago(ok.ts, d.now))}) · ${connText(ok)} · server ${esc(serverText(ok))}${ok.server_location ? ", " + esc(ok.server_location) : ""}`;
  }
  const lastEl = document.getElementById("speed-last");
  lastEl.textContent = last && (!ok || last.id !== ok.id)
    ? `Most recent attempt, ${when(last.ts)}: ${last.status} – ${last.reason || ""}` : "";
  const rows = d.pings.map((p) => `<tr><td>${esc(p.city)}</td><td>${connText(p)}</td>
      <td>${p.status === "ok" ? num(p.median_ms) + " ms" : `<span class="st-failed">failed</span>`}</td>
      <td>${p.loss_pct == null ? "–" : num(p.loss_pct, 0) + "%"}</td><td>${esc(ago(p.ts, d.now))}</td></tr>`);
  document.getElementById("ping-rows").innerHTML = rows.join("") || `<tr><td colspan="5">No pings in the last day.</td></tr>`;
  document.getElementById("foot").textContent = `Updated ${new Date().toLocaleTimeString([], { timeZone: TZ })} (${TZ}) · speed test server now: ${d.server || ""} (${d.server_id})`;
}

async function loadTable(signal) {
  const d = await getJSON("/api/speedtests?limit=50", signal);
  document.getElementById("st-rows").innerHTML = d.rows.map((r) => `<tr>
    <td>${esc(when(r.ts))}</td><td>${connText(r)}</td>
    <td class="st-${esc(r.status)}">${esc(r.status)}</td>
    <td>${num(r.download_mbps)}</td><td>${num(r.upload_mbps)}</td><td>${num(r.latency_ms)}</td>
    <td>${esc(serverText(r))}</td>
    <td>${r.reason ? `<b>${esc(r.reason)}</b><br>` : ""}${esc(r.busy_method ? `${r.busy_method}: ${r.busy_detail || ""}` : "")}
        ${r.busy_checks > 1 ? `<br>(${r.busy_checks} checks)` : ""}</td></tr>`).join("")
    || `<tr><td colspan="8">No speed tests yet.</td></tr>`;
}

async function loadRestarts(signal) {
  const d = await getJSON("/api/restarts", signal);
  document.getElementById("rs-rows").innerHTML = d.rows.map((r) => `<tr>
    <td>${r.due_ts ? esc(when(r.due_ts)) : "run by hand"}</td><td>${esc(when(r.started_ts))}</td>
    <td>${esc(dur(r.waited_seconds))}${r.waited_for ? ` for ${esc(r.waited_for.replace(/(netmon|pi-monitor)-|\.service/g, ""))}` : ""}${r.gave_up ? " (gave up waiting)" : ""}</td>
    <td class="st-${r.status === "restarted" ? "ok" : "skipped"}">${r.restart_ts ? esc(when(r.restart_ts)) : esc(r.note || r.status)}</td>
    <td>${r.boot_ts ? esc(when(r.boot_ts)) : "–"}</td></tr>`).join("")
    || `<tr><td colspan="5">No restarts yet.</td></tr>`;
}

// ===================== shared helpers for the new tabs =====================

const NA = '<span class="na">not available</span>';
function val(v, unit = "", d = 1) { return v == null ? NA : `${esc(Number(v).toFixed(d))}${unit}`; }
function gb(bytes) { return bytes == null ? null : bytes / 1e9; }
function gib(bytes) { return bytes == null ? null : bytes / 2 ** 30; }
function upFor(s) {
  if (s == null) return null;
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`;
}
function throttleText(t, which) {
  if (!t) return NA;
  const names = { under_voltage: "under-voltage", throttled: "throttled", freq_capped: "speed capped", soft_temp_limit: "soft temperature limit" };
  const on = Object.keys(names).filter((k) => t[which][k]).map((k) => names[k]);
  return on.length ? `<span class="st-failed">${esc(on.join(", "))}</span>` : `<span class="st-ok">none</span>`;
}
function setHTML(id, html) { document.getElementById(id).innerHTML = html; }

// ===================== Overview =====================

async function loadOverview(signal) {
  const d = await getJSON("/api/overview", signal);
  if (d.timezone) TZ = d.timezone;
  const w = d.warnings;
  document.getElementById("ov-warn-card").classList.toggle("has-warn", w.length > 0);
  setHTML("ov-warnings", w.length ? w.map((x) => `<li class="warn-item">${esc(x.text)}</li>`).join("")
                                  : `<li class="ok-item">All fine: no warnings.</li>`);
  const s = d.system;
  if (s) {
    setHTML("ov-temp", val(s.temp_c, " °C"));
    setHTML("ov-temp-sub", `warning above ${esc(d.limits.temp_c)} °C`);
    setHTML("ov-cpu", val(s.cpu_pct, "%", 1));
    setHTML("ov-cpu-sub", s.cpu_mhz ? `${esc(s.cpu_mhz)} MHz of ${esc(s.cpu_max_mhz || "?")}` : "");
    setHTML("ov-mem", val(s.mem_pct, "%", 0));
    setHTML("ov-mem-sub", s.mem_total ? `${num(gib(s.mem_total - s.mem_available))} of ${num(gib(s.mem_total))} GB used` : "");
    setHTML("ov-disk", val(s.disk_pct, "%", 0));
    setHTML("ov-disk-sub", s.disk_free != null ? `${num(gb(s.disk_free))} GB free` : "");
  } else {
    for (const id of ["ov-temp", "ov-cpu", "ov-mem", "ov-disk"]) setHTML(id, NA);
  }
  const ok = d.speedtest_ok, last = d.speedtest;
  if (ok) {
    document.getElementById("ov-dl").textContent = num(ok.download_mbps);
    document.getElementById("ov-ul").textContent = num(ok.upload_mbps);
    document.getElementById("ov-lat").textContent = num(ok.latency_ms);
    setHTML("ov-speed-meta", `${esc(when(ok.ts))} (${esc(ago(ok.ts, d.now))}) · ${connText(ok)} · server ${esc(serverText(ok))}`);
  }
  document.getElementById("ov-speed-last").textContent = last && (!ok || last.id !== ok.id)
    ? `Most recent attempt, ${when(last.ts)}: ${last.status} – ${last.reason || ""}` : "";
  document.getElementById("ov-ping-title").textContent = `Latest ${d.ping_city} ping`;
  setHTML("ov-ping", d.pings.length ? `<div class="big">${d.pings.map((p) => `<div><span class="lbl">${connText(p)}</span>
      <span>${p.status === "ok" ? num(p.median_ms) : "failed"}</span><small>${p.status === "ok" ? "ms" : ""}</small></div>`).join("")}</div>
      <p class="meta">${esc(ago(d.pings[0].ts, d.now))} · loss ${num(d.pings[0].loss_pct, 0)}% · jitter ${num(d.pings[0].jitter_ms)} ms</p>`
    : `<p class="muted">No ping in the last hour.</p>`);
  setHTML("ov-up", s && s.uptime_s != null ? esc(upFor(s.uptime_s)) : NA);
  setHTML("ov-up-sub", s && s.boot_ts ? `since ${esc(when(s.boot_ts))}` : "");
  const hot = d.hottest_week;
  setHTML("ov-hot", hot ? `${esc(num(hot.temp_c))} °C` : NA);
  setHTML("ov-hot-sub", hot ? `${esc(when(hot.ts))} · warning above ${esc(d.limits.temp_c)} °C` : "");
  setHTML("ov-meta", `${s ? `System reading ${esc(ago(s.ts, d.now))}. Up for ${esc(upFor(s.uptime_s) || "?")}. ` : ""}` +
    `Next weekly restart: ${d.next_restart ? esc(when(d.next_restart)) : "not scheduled"}.`);
}

// ===================== System =====================

async function loadSystem(signal) {
  const d = await getJSON("/api/system", signal);
  if (d.timezone) TZ = d.timezone;
  const s = d.system || {};
  document.getElementById("sys-when").textContent = d.system ? `(reading from ${whenSec(s.ts)}, ${ago(s.ts, d.now)})` : "(no reading yet)";
  const u = d.updates;
  const facts = [
    ["Processor temperature", val(s.temp_c, " °C")],
    ["Throttling / under-voltage now", throttleText(s.throttle, "now")],
    ["… since start-up", throttleText(s.throttle, "since_boot")],
    ["Input voltage (5 V supply)", val(s.input_volts, " V", 2)],
    ["Processor core voltage", val(s.core_volts, " V", 3)],
    ["Processor use", s.cpu_pct == null ? NA : `${val(s.cpu_pct, "%", 1)}${s.load1 != null ? ` · load ${esc(num(s.load1, 2))}` : ""}`],
    ["Processor speed", s.cpu_mhz == null ? NA : `${esc(s.cpu_mhz)} MHz (max ${esc(s.cpu_max_mhz || "?")} MHz)`],
    ["Memory", s.mem_total == null ? NA : `${num(gib(s.mem_total - s.mem_available))} of ${num(gib(s.mem_total))} GB used (${val(s.mem_pct, "%", 0)})`],
    ["Swap", s.swap_total == null ? NA : `${num(gib(s.swap_used), 2)} of ${num(gib(s.swap_total))} GB used`],
    ["Fan", s.fan_rpm == null ? NA : s.fan_rpm > 0 ? `${esc(s.fan_rpm)} rpm (${esc(s.fan_pwm_pct)}% power)`
           : `not spinning (0 rpm at ${esc(s.fan_pwm_pct ?? "?")}% power)`],
    ["SD card", s.disk_total == null ? NA : `${num(gb(s.disk_used))} GB used, ${num(gb(s.disk_free))} GB free of ${num(gb(s.disk_total))} GB (${val(s.disk_pct, "%", 0)})`],
    ["Up for", s.uptime_s == null ? NA : esc(upFor(s.uptime_s))],
    ["Last start-up", s.boot_ts ? esc(when(s.boot_ts)) : NA],
    ["Next weekly restart", d.next_restart ? esc(when(d.next_restart)) : NA],
    ["Model", d.os.model ? esc(d.os.model) : NA],
    ["Operating system", d.os.os ? esc(d.os.os) : NA],
    ["Kernel", d.os.kernel ? esc(d.os.kernel) : NA],
    ["Updates waiting", !u || u.count == null ? NA : `${esc(u.count)} <span class="muted">(counted ${esc(when(u.ts))}${u.lists_ts ? `; package lists from ${esc(when(u.lists_ts))}` : ""})</span>`],
  ];
  setHTML("sys-facts", facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join(""));
  setHTML("sys-jobs", d.jobs.map((j) => `<tr><td>${esc(j.name)}</td>
    <td>${j.last_start ? `${esc(when(j.last_start))} <span class="muted">(${esc(ago(j.last_start, d.now))})</span>` : "–"}</td>
    <td class="st-${j.status === "ok" || j.status === "running" ? "ok" : j.status === "failed" ? "failed" : "skipped"}">${esc(j.status)}${j.status === "failed" && j.result ? ` (${esc(j.result)})` : ""}</td>
    <td>${j.next ? esc(when(j.next)) : j.timer ? "–" : "always on"}</td></tr>`).join(""));
}

// Each bucket is an average; the shaded band behind a line runs up to the highest reading in the
// bucket (and, for temperature, down to the lowest), so short spikes and drops stay visible.
function drawSystem(d, range) {
  const pts = (key) => d.rows.filter((r) => r[key] != null).map((r) => ({ x: r.t * 1000, y: r[key] }));
  const spanGaps = d.bucket_seconds * 2500;
  const line = (label, key, colour) => ({ label, data: pts(key), borderColor: colour, backgroundColor: colour,
    pointRadius: d.rows.length < 20 ? 2 : 0, borderWidth: 1.6, spanGaps });
  // `fill` is the index of the dataset the band is shaded down to.
  const band = (label, key, colour, fill, noLegend = false) => ({ label, data: pts(key), fill, noLegend, spanGaps,
    borderColor: "transparent", backgroundColor: colour + "40", pointRadius: 0, borderWidth: 0, pointHitRadius: 4 });
  const charts = [
    ["c-temp", [line("Average", "temp_c", "#dc2626"), band("Lowest", "temp_min", "#f59e0b", false, true),
                band("Lowest to highest", "temp_max", "#f59e0b", 1)], "°C", undefined],
    ["c-cpu", [line("Processor", "cpu_pct", css("--accent")), band("Highest", "cpu_max", css("--accent"), 0)], "%", 100],
    ["c-mem", [line("Memory", "mem_pct", "#16a34a"), band("Highest", "mem_max", "#16a34a", 0),
               line("Swap", "swap_pct", "#9333ea")], "%", 100],
    ["c-disk", [line("SD card", "disk_pct", "#0891b2"), band("Highest", "disk_max", "#0891b2", 0)], "%", 100],
  ];
  return charts.map(([id, sets, unit, max]) => {
    drawChart(id, sets, unit, false, range, max);
    return sets.some((x) => x.data.length);
  });
}
function loadSystemCharts() {
  const range = state.sysRange;
  return chartGroup("syschart", `/api/system/series?range=${range}`, ["c-temp", "c-cpu", "c-mem", "c-disk"], (d) => drawSystem(d, range));
}

// ===================== Events =====================

let typesLoaded = false;
async function loadEvents(signal) {
  const d = await getJSON(`/api/events?type=${state.evType}`, signal);
  if (!typesLoaded) {
    const sel = document.getElementById("ev-type");
    for (const [k, v] of Object.entries(d.types)) sel.insertAdjacentHTML("beforeend", `<option value="${esc(k)}">${esc(v)}</option>`);
    sel.value = state.evType;
    typesLoaded = true;
  }
  setHTML("ev-list", d.events.length ? d.events.map((e) => `<li class="ev ev-${esc(e.type)}">
      <time>${esc(when(e.ts))}</time><span class="pill">${esc(d.types[e.type] || e.type)}</span>
      <b>${esc(e.title)}</b>${e.detail ? `<div class="muted">${esc(e.detail)}</div>` : ""}</li>`).join("")
    : `<li class="muted">No events of this type.</li>`);
}

// ===================== loading states (shared) =====================
// One set of helpers and one style (style.css, "Loading states") for the whole site:
//  - skeletons: grey placeholder shapes while a tab loads for the first time;
//  - busy: the chart (or list) stays visible but dimmed, with a small spinner, until new data comes;
//  - error: a message with a Retry button; empty: a message when a range has no readings.
// Loaders only appear if loading takes longer than LOADER_DELAY_MS, so fast loads don't flicker.
const LOADER_DELAY_MS = 150;
const noop = () => {};
function later(fn, ms = LOADER_DELAY_MS) { const t = setTimeout(fn, ms); return () => clearTimeout(t); }

// Puts a button into its busy state (disabled, spinner) while fn runs, so it can't be double-clicked.
async function withBusy(btn, fn, busyText = "Retrying…") {
  if (!btn || btn.disabled) return;
  const label = btn.textContent;
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  btn.innerHTML = `<span class="spinner small" aria-hidden="true"></span>${esc(busyText)}`;
  try { await fn(); } catch (e) { /* the loader shows its own error */ } finally {
    if (btn.isConnected) { btn.disabled = false; btn.removeAttribute("aria-busy"); btn.textContent = label; }
  }
}

// The state of one box (a chart, a list): null (just the content), "busy", "empty" or "error".
function setState(box, kind, text = "", retry = null) {
  let layer = box.querySelector(":scope > .state");
  box.classList.toggle("busy", kind === "busy");
  box.classList.toggle("has-error", kind === "error");
  if (!kind) { if (layer) layer.remove(); return; }
  if (!layer) { layer = document.createElement("div"); layer.className = "state"; box.append(layer); }
  if (kind === "busy") {
    layer.innerHTML = `<div class="state-msg quiet" role="status"><span class="spinner" aria-hidden="true"></span>Loading…</div>`;
  } else if (kind === "empty") {
    layer.innerHTML = `<div class="state-msg quiet">${esc(text || "No readings in this range yet.")}</div>`;
  } else {
    layer.innerHTML = `<div class="state-msg error" role="alert"><span><b>Couldn't load this.</b> ${esc(text)}.</span>
      <button type="button" class="btn">Retry</button></div>`;
    layer.querySelector("button").addEventListener("click", (e) => withBusy(e.currentTarget, retry));
  }
}

// An error line at the top of a tab (for the readings that aren't charts), with a Retry button.
function setBanner(section, text, retry) {
  let el = section.querySelector(":scope > .state-banner");
  if (!text) { if (el) el.remove(); return; }
  if (!el) {
    el = document.createElement("div");
    el.className = "card state-banner state-msg error";
    el.setAttribute("role", "alert");
    el.innerHTML = `<span></span><button type="button" class="btn">Retry</button>`;
    el.querySelector("button").addEventListener("click", (e) => withBusy(e.currentTarget, el.retry));
    section.prepend(el);
  }
  el.querySelector("span").textContent = text;
  el.retry = retry;
}

// Skeletons. Parts of the page marked data-sk="<loader name>" stay hidden until that loader has
// finished once; if that takes longer than LOADER_DELAY_MS they show as grey placeholder shapes.
const loaded = new Set();
function markLoaded(name) {
  if (loaded.has(name)) return;
  loaded.add(name);
  for (const el of document.querySelectorAll(`[data-sk="${name}"]`)) el.classList.add("loaded");
}
function showSkeletons(section) {
  for (const el of section.querySelectorAll("[data-sk]:not(.loaded)")) el.classList.add("sk");
}

// Runs a loader so that only the newest call counts. A call for the same thing that is already on
// its way shares that request; a call for something else (another range, another filter) cancels
// the older request, so a slow old answer can never overwrite the new one.
const runs = {};
function runLatest(name, key, fn) {
  const r = runs[name] || (runs[name] = { seq: 0 });
  if (r.promise && r.key === key) return r.promise;
  if (r.ctl) r.ctl.abort();
  const seq = ++r.seq, ctl = new AbortController(), isLatest = () => seq === r.seq;
  Object.assign(r, { key, ctl });
  r.promise = (async () => {
    try { return await fn(ctl.signal, isLatest); } catch (e) {
      if (e.superseded) return undefined;   // replaced by a newer call: not a failure
      throw e;
    } finally {
      if (isLatest()) { r.promise = null; r.ctl = null; markLoaded(name); }
    }
  })();
  return r.promise;
}

// Chart data is kept in this browser per address (range and connection), so going back to a range
// shows it at once. A copy younger than its freshness time isn't fetched again; an older one is shown
// straight away and quietly replaced when the new data arrives.
const chartCache = new Map();
const shownUrl = {};
const freshMs = (url) => (url.includes("range=24h") ? 55000 : 175000); // the Pi caches long ranges ~3 min
const chartBox = (id) => document.getElementById(id).parentElement;

function chartGroup(name, url, ids, draw) {
  return runLatest(name, url, async (signal, isLatest) => {
    const boxes = ids.map(chartBox);
    const show = (data) => {
      draw(data).forEach((has, i) => setState(boxes[i], has ? null : "empty"));
      shownUrl[name] = url;
    };
    const hit = chartCache.get(url);
    if (hit && shownUrl[name] !== url) show(hit.data);
    if (hit && Date.now() - hit.at < freshMs(url)) return;
    // What's on screen is the right data (only being refreshed): no loader. Otherwise dim + spinner.
    const stopBusy = shownUrl[name] === url ? noop
      : later(() => { if (isLatest() && loaded.has(name)) boxes.forEach((b) => setState(b, "busy")); });
    try {
      const data = await getJSON(url, signal);
      chartCache.set(url, { data, at: Date.now() });
      if (isLatest()) show(data);
    } catch (e) {
      if (!e.superseded && isLatest() && shownUrl[name] !== url) {
        boxes.forEach((b) => setState(b, "error", e.message, () => chartGroup(name, url, ids, draw)));
      }
      throw e;
    } finally {
      stopBusy();
    }
  });
}

// ===================== Health score, stats, internet weather, records (S03-03, S03-04) =====================
// Worked out and cached on the Pi (web/insights.py); drawn here with the shared loading states.

const BAND_TEXT = { good: "Good", fair: "Fair", poor: "Poor" };
const bandOf = (v) => (v == null ? "" : v >= 80 ? "good" : v >= 50 ? "fair" : "poor");
const RANGE_TEXT = { "24h": "last 24 hours", "7d": "last 7 days", "30d": "last 30 days", "1y": "last year" };
const CONN_TEXT = { all: "both connections", wifi: "Wi-Fi", cable: "cable" };
function fmtDur(sec) {
  if (sec == null) return "–";
  const m = Math.round(sec / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h ${m % 60} min`;
  return `${Math.floor(h / 24)} days ${h % 24} h`;
}
const hh = (h) => `${String(h % 24).padStart(2, "0")}:00`;
function stat(label, value, sub = "", title = "") {
  return `<div class="stat"${title ? ` title="${esc(title)}"` : ""}><span class="lbl">${esc(label)}</span>` +
    `<span class="v">${value}</span><span class="s">${sub}</span></div>`;
}

// ---- health score ring (Overview) ----
const RING_C = 2 * Math.PI * 52;
function drawScore(d) {
  const box = document.getElementById("score-body");
  if (d.score == null) { box.innerHTML = ""; return [false]; }
  const ring = box.querySelector(".ring-fg");
  const parts = d.parts.map((p) => {
    const tip = p.used ? `${p.label}: ${p.value} ${p.unit}, scores ${p.score}/100, weight ${p.weight}` : `${p.label}: left out (${p.why_left_out})`;
    return `<li class="${p.used ? "" : "off"}" title="${esc(tip)}"><span>${esc(p.label)}</span>` +
      `<b>${p.value == null ? "–" : `${esc(num(p.value, p.key === "jitter" ? 2 : 1))} ${esc(p.unit)}`}</b>` +
      (p.used ? `<span class="part-score ${bandOf(p.score)}">${p.score}</span>` : `<span class="muted">off</span>`) + `</li>`;
  }).join("");
  const off = d.parts.filter((p) => !p.used).map((p) => `${p.label.toLowerCase()} (${p.why_left_out})`);
  const html = `<div class="score">
      <svg class="ring ${d.band}" viewBox="0 0 120 120" role="img" aria-label="Internet health ${d.score} out of 100, ${BAND_TEXT[d.band]}">
        <circle class="ring-bg" cx="60" cy="60" r="52"/>
        <circle class="ring-fg" cx="60" cy="60" r="52" stroke-dasharray="${RING_C.toFixed(1)}" stroke-dashoffset="${RING_C.toFixed(1)}"/>
        <text class="ring-num" x="60" y="66">${d.score}</text><text class="ring-band" x="60" y="86">${BAND_TEXT[d.band]}</text>
      </svg>
      <ul class="score-parts">${parts}</ul></div>
    <p class="meta">${esc(d.connection === "cable" ? "Cable" : "Wi-Fi")} · ${esc(d.rounds)} ping rounds, ${esc(d.tests)} speed tests.` +
    `${off.length ? ` Left out: ${esc(off.join(", "))}.` : ""}</p>`;
  const from = ring ? ring.getAttribute("stroke-dashoffset") : RING_C.toFixed(1);
  box.innerHTML = html;
  const fg = box.querySelector(".ring-fg");
  fg.setAttribute("stroke-dashoffset", from);
  // The ring fills in from where it was (from empty the first time); CSS turns this off for reduced motion.
  requestAnimationFrame(() => requestAnimationFrame(() =>
    fg.setAttribute("stroke-dashoffset", (RING_C * (1 - d.score / 100)).toFixed(1))));
  return [true];
}
function loadScore() { return chartGroup("score", "/api/health-score", ["score-body"], drawScore); }

// ---- stats strip (Network, follows the range and connection) ----
function drawStats(d, range, conn) {
  document.getElementById("stats-hint").textContent = `(${RANGE_TEXT[range]}, ${CONN_TEXT[conn]})`;
  const g = document.getElementById("stats-grid");
  if (!d.rounds && !d.tests) { g.innerHTML = ""; return [false]; }
  const longest = d.drops ? `longest drop ${fmtDur(d.longest_drop_s)} (${when(d.longest_drop_ts)})` : "no drops";
  const wc = d.wifi_vs_cable.cable_minus_wifi;
  const items = [
    stat("Uptime", d.uptime_pct == null ? NA : `${esc(num(d.uptime_pct, 2))}<small>%</small>`, esc(longest),
         `Share of ${d.rounds} ping rounds to ${d.city} that got a reply`),
    stat("Download (median)", d.download_median == null ? NA : `${esc(num(d.download_median))}<small> Mbps</small>`,
         d.upload_median == null ? "" : `upload ${esc(num(d.upload_median))} Mbps · ${esc(d.tests)} tests`),
    stat(`Ping to ${d.city}`, d.ping_median == null ? NA : `${esc(num(d.ping_median))}<small> ms median</small>`,
         d.ping_p95 == null ? "" : `95% of rounds under ${esc(num(d.ping_p95))} ms`),
    stat("Jitter (median)", d.jitter_median == null ? NA : `${esc(num(d.jitter_median, 2))}<small> ms</small>`, "variation between replies"),
    stat("Best hour", d.best_hour ? `${hh(d.best_hour.hour)}` : NA, d.best_hour ? `${esc(num(d.best_hour.ms))} ms average ping` : ""),
    stat("Worst hour", d.worst_hour ? `${hh(d.worst_hour.hour)}` : NA, d.worst_hour ? `${esc(num(d.worst_hour.ms))} ms average ping` : ""),
    stat("Cable vs Wi-Fi", wc && wc.download != null ? `${wc.download >= 0 ? "+" : "−"}${esc(num(Math.abs(wc.download)))}<small> Mbps</small>` : NA,
         wc && wc.ping != null ? `cable download; ping ${wc.ping <= 0 ? "−" : "+"}${esc(num(Math.abs(wc.ping)))} ms` : "needs speed tests on both"),
  ];
  if (d.package.download) {
    items.push(stat("Of package speed", d.package.download_pct == null ? NA : `${esc(num(d.package.download_pct, 0))}<small>%</small>`,
                    `median download vs ${esc(num(d.package.download, 0))} Mbps`));
  }
  g.innerHTML = items.join("");
  return [true];
}
function loadStats() {
  const { range, conn } = state;
  return chartGroup("stats", `/api/stats?range=${range}&connection=${conn}`, ["stats-grid"], (d) => drawStats(d, range, conn));
}

// ---- internet weather heatmap (Network) ----
// Viridis (colour-blind safe), from "better" (yellow) to "worse" (dark purple), whatever the metric.
const VIRIDIS = ["#fde725", "#b5de2b", "#6ece58", "#35b779", "#1f9e89", "#26828e", "#31688e", "#3e4989", "#482878", "#440154"];
function viridis(t) {
  const x = Math.max(0, Math.min(1, t)) * (VIRIDIS.length - 1), i = Math.floor(x), f = x - i;
  if (i >= VIRIDIS.length - 1) return VIRIDIS[VIRIDIS.length - 1];
  const a = VIRIDIS[i], b = VIRIDIS[i + 1], mix = (k) => Math.round(parseInt(a.slice(k, k + 2), 16) * (1 - f) + parseInt(b.slice(k, k + 2), 16) * f);
  return `rgb(${mix(1)}, ${mix(3)}, ${mix(5)})`;
}
const WX_WORD = { download: "speed tests", ping: "ping rounds", drops: "ping rounds" };
function wxText(d, day, h) {
  const c = d.cells[day][h];
  const slot = `${d.days[day]} ${hh(h)}–${hh(h + 1)}`;
  if (!c) return `${slot}: no readings.`;
  const v = d.metric === "drops" ? `${num(c.v, 1)}% of rounds dropped` : `${num(c.v, 1)} ${d.unit} average`;
  return `${slot}: ${v}, from ${c.n} ${WX_WORD[d.metric]}.`;
}
function drawWeather(d) {
  const box = document.getElementById("wx-grid");
  if (d.min == null) { box.innerHTML = ""; return [false]; }
  const span = d.max - d.min;
  const t = (v) => (span ? (v - d.min) / span : (d.metric === "drops" ? (v > 0 ? 1 : 0) : 0.5));
  const worse = (v) => (d.better === "higher" ? 1 - t(v) : t(v));
  let cells = `<span></span>` + Array.from({ length: 24 }, (_, h) => `<span class="wx-h">${h % 3 ? "" : String(h).padStart(2, "0")}</span>`).join("");
  d.cells.forEach((row, day) => {
    cells += `<span class="wx-day">${d.days[day]}</span>` + row.map((c, h) => c
      ? `<button type="button" class="wx-cell" data-d="${day}" data-h="${h}" style="background:${viridis(worse(c.v))}" title="${esc(wxText(d, day, h))}" aria-label="${esc(wxText(d, day, h))}"></button>`
      : `<span class="wx-cell none" title="${esc(wxText(d, day, h))}"></span>`).join("");
  });
  const lo = d.better === "higher" ? d.max : d.min, hi = d.better === "higher" ? d.min : d.max;
  const fmt = (v) => (d.metric === "drops" ? `${num(v, 1)}%` : `${num(v, 1)} ${d.unit}`);
  box.innerHTML = `<p class="wx-summary">${esc(d.summary.text)}</p>
    <div class="wx-table">${cells}</div>
    <div class="wx-legend"><span>better ${esc(fmt(lo))}</span>
      <span class="wx-scale" style="background:linear-gradient(90deg, ${VIRIDIS.join(", ")})"></span>
      <span>worse ${esc(fmt(hi))}</span><span class="wx-empty"></span><span>no readings</span></div>`;
  const detail = document.getElementById("wx-detail");
  const show = (el) => { if (el && el.dataset.d) detail.textContent = wxText(d, +el.dataset.d, +el.dataset.h); };
  box.querySelector(".wx-table").addEventListener("click", (e) => {
    const el = e.target.closest(".wx-cell[data-d]");
    if (!el) return;
    box.querySelectorAll(".wx-cell.sel").forEach((x) => x.classList.remove("sel"));
    el.classList.add("sel");
    show(el);
  });
  box.querySelector(".wx-table").addEventListener("mouseover", (e) => show(e.target.closest(".wx-cell[data-d]")));
  box.querySelector(".wx-table").addEventListener("focusin", (e) => show(e.target.closest(".wx-cell[data-d]")));
  detail.textContent = "Tap or point at a square to see its numbers.";
  return [true];
}
function loadWeather() {
  const { wxRange, wxMetric, conn } = state;
  return chartGroup("weather", `/api/weather?range=${wxRange}&metric=${wxMetric}&connection=${conn}`, ["wx-grid"], drawWeather);
}

// ---- records (Network) ----
function drawRecords(d) {
  const g = document.getElementById("rec-grid");
  if (!d.since_ts && !d.fastest_download) { g.innerHTML = ""; return [false]; }
  const f = d.fastest_download, l = d.lowest_ping, c = d.longest_clean, s = d.current_streak;
  g.innerHTML = [
    stat("Fastest download", f ? `${esc(num(f.mbps))}<small> Mbps</small>` : NA, f ? `${esc(when(f.ts))} · ${esc(CONN_NAME[f.connection] || "")}` : ""),
    stat(`Lowest ping to ${d.city}`, l ? `${esc(num(l.ms))}<small> ms</small>` : NA, l ? `${esc(when(l.ts))} · ${esc(CONN_NAME[l.connection] || "")}` : ""),
    stat("Longest run with no drops", c ? esc(fmtDur(c.seconds)) : NA, c ? `from ${esc(when(c.from_ts))}` : ""),
    stat("Current streak", s ? esc(fmtDur(s.seconds)) : NA, s ? `no drops since ${esc(when(s.from_ts))}` : ""),
  ].join("");
  return [true];
}
function loadRecords() { return chartGroup("records", "/api/records", ["rec-grid"], drawRecords); }

// ===================== tabs and refreshing =====================

// "now" loaders are light (latest readings) and run every LIVE_MS; "charts" loaders are the
// heavier charts and tables, run when the tab opens and then every CHART_MS.
const LIVE_MS = 10000, CHART_MS = 60000;
const plain = (name, fn, key = () => "") => () => runLatest(name, key(), fn);
const LOADERS = {
  overview: { now: [plain("overview", loadOverview)], charts: [loadScore] },
  system: { now: [plain("system", loadSystem)], charts: [loadSystemCharts] },
  network: { now: [plain("latest", loadLatest)],
             charts: [loadSpeed, loadPings, loadStats, loadWeather, loadRecords, plain("table", loadTable),
                      plain("restarts", loadRestarts)] },
  events: { now: [plain("events", loadEvents, () => state.evType)], charts: [] },
};
let lastCharts = 0;

function tabFromPath() {
  const t = location.pathname.replace(/^\/+|\/+$/g, "");
  return LOADERS[t] ? t : "overview";
}

const failed = (r) => r.status === "rejected";
async function refresh(withCharts = true) {
  const tab = state.tab, section = document.getElementById(`tab-${tab}`);
  const stopSk = later(() => { if (state.tab === tab) showSkeletons(section); });
  if (withCharts) lastCharts = Date.now();
  const [now, charts] = await Promise.all([
    Promise.allSettled(LOADERS[tab].now.map((f) => f())),
    Promise.allSettled(withCharts ? LOADERS[tab].charts.map((f) => f()) : []),
  ]);
  stopSk();
  if (state.tab !== tab) return; // moved to another tab meanwhile
  const res = [...now, ...charts], bad = res.filter(failed);
  showOffline(bad.length > 0 && bad.length === res.length);
  // Charts show their own errors; the other readings get a line at the top of the tab.
  const badNow = now.filter(failed);
  setBanner(section, badNow.length ? `Couldn't load the latest readings. ${badNow[0].reason.message}.` : null, () => refresh(true));
  if (!bad.length) saveLastOk();
  const foot = document.getElementById("foot");
  if (bad.length) foot.textContent = "Couldn't load some data: " + bad[0].reason.message;
  else if (tab !== "network") foot.textContent = `Updated ${new Date().toLocaleTimeString([], { timeZone: TZ })} (${TZ})`;
}

function showTab(tab) {
  state.tab = tab;
  for (const el of document.querySelectorAll(".tab")) el.hidden = el.id !== `tab-${tab}`;
  for (const a of document.querySelectorAll("#tabs a")) {
    const on = a.dataset.tab === tab;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  document.title = `${IS_DEV ? "DEV · " : ""}${tab[0].toUpperCase() + tab.slice(1)} · Raspberry Pi Monitor`;
  refresh();
}

document.getElementById("tabs").addEventListener("click", (e) => {
  const a = e.target.closest("a[data-tab]");
  if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
  e.preventDefault();
  if (a.dataset.tab !== state.tab) history.pushState(null, "", a.getAttribute("href"));
  showTab(a.dataset.tab);
});
window.addEventListener("popstate", () => showTab(tabFromPath()));

// Range and connection buttons: the button changes at once; only the charts are fetched again.
for (const [group, key] of [["range", "range"], ["conn", "conn"], ["sys-range", "sysRange"],
                            ["wx-metric", "wxMetric"], ["wx-range", "wxRange"]]) {
  document.getElementById(group).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || state[key] === b.dataset.v) return;
    state[key] = b.dataset.v;
    for (const x of document.querySelectorAll(`#${group} button`)) {
      x.classList.toggle("on", x === b);
      x.setAttribute("aria-pressed", String(x === b));
    }
    const loads = key === "sysRange" ? [loadSystemCharts()]
      : key === "wxMetric" || key === "wxRange" ? [loadWeather()]
      : key === "conn" ? [loadSpeed(), loadPings(), loadStats(), loadWeather()]
      : [loadSpeed(), loadPings(), loadStats()];
    loads.forEach((p) => p.catch(noop)); // failures show on the chart itself
  });
}
document.getElementById("ev-type").addEventListener("change", (e) => {
  const type = state.evType = e.target.value;
  const box = document.getElementById("ev-box");
  const load = () => runLatest("events", type, loadEvents).then(() => { if (state.evType === type) setState(box, null); });
  const stopBusy = later(() => { if (state.evType === type) setState(box, "busy"); });
  load().catch((err) => { if (state.evType === type) setState(box, "error", err.message, load); }).finally(stopBusy);
});
document.getElementById("offline-retry").addEventListener("click", (e) => withBusy(e.currentTarget, () => refresh(true), "Trying…"));

// ===== Environment, version and sync banners =====
// The footer says which site this is (production or dev) and which code it runs (release tag or
// commit). Dev shows a DEV banner; production shows a warning if the hourly check found it doesn't
// match main on GitHub.
let IS_DEV = false;
async function loadVersion() {
  try {
    const v = await getJSON("/api/version");
    IS_DEV = v.environment === "dev";
    document.getElementById("dev-banner").hidden = !IS_DEV;
    if (IS_DEV && !document.title.startsWith("DEV")) document.title = "DEV · " + document.title;
    const code = v.tag ? `${v.tag} (${v.short})` : v.short ? `commit ${v.short}` : "version unknown";
    document.getElementById("version").textContent = `${IS_DEV ? "Dev site" : "Production"} · ${code}`;
    const s = v.sync, box = document.getElementById("sync-banner");
    box.hidden = !(s && s.status === "differs");
    if (!box.hidden) box.textContent = `Warning: production doesn't match main on GitHub: ${s.detail}. Checked ${when(s.ts)}.`;
  } catch (e) { /* the footer just stays without a version */ }
}

// ===== "Pi unreachable" screen =====
// The time of the last successful update is kept in this browser, so it can be shown when the
// Pi can't be reached (also by the service worker's fallback page).
const LAST_OK_KEY = "pimon.lastOk";
function saveLastOk() {
  try { localStorage.setItem(LAST_OK_KEY, String(Date.now())); } catch (e) { /* storage off: skip */ }
}
function showOffline(on) {
  const box = document.getElementById("offline");
  if (on) {
    let t = null;
    try { t = Number(localStorage.getItem(LAST_OK_KEY)) || null; } catch (e) { /* storage off */ }
    document.getElementById("offline-last").textContent = t
      ? `Last successful update: ${new Date(t).toLocaleString([], { timeZone: TZ })} (${TZ})`
      : "No successful update saved on this device yet.";
  }
  box.hidden = !on;
}

// ===== Installable app =====
// The service worker (/sw.js) only works over HTTPS, so it's only registered there. Over plain
// http on the home network (raspberrypi.local:8080) the site works exactly as before without it.
if ("serviceWorker" in navigator && window.isSecureContext && location.protocol === "https:") {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch((e) => console.warn("service worker:", e));
}

showTab(tabFromPath());
loadVersion();
setInterval(() => { if (!document.hidden) loadVersion(); }, 10 * 60 * 1000);
// Nothing is fetched while the page is in a background tab; coming back refreshes at once.
// Each refresh lands 2 s after a system reading starts (:05, :15, ... → :07, :17, ...), so what's
// shown is at most a couple of seconds old. Both clocks are kept right over the internet.
const LIVE_OFFSET_MS = 7000;
function scheduleLive() {
  const wait = (LIVE_OFFSET_MS - (Date.now() % LIVE_MS) + LIVE_MS) % LIVE_MS || LIVE_MS;
  setTimeout(() => {
    if (!document.hidden) refresh(Date.now() - lastCharts >= CHART_MS - 1000);
    scheduleLive();
  }, wait);
}
scheduleLive();
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(Date.now() - lastCharts >= CHART_MS - 1000); });
