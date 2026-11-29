"use strict";
// Raspberry Pi Monitor. Tabs: Overview, System, Network, Events, each at its own address.
// Data comes from /api/*; Chart.js is served from the Pi itself. Read-only.

const state = { range: "24h", conn: "all", sysRange: "24h", evType: "all", evDay: null, tab: "overview", wxMetric: "download",
                wxRange: "30d", pingView: "cards", mapSel: null };
// Times are shown in the Pi's time zone (from settings.toml), whatever device the page is opened on.
let TZ = "Africa/Johannesburg";
const charts = {};
// One colour per city on the combined delay chart, a set for each theme (S04-04).
const CITY_COLOURS = {
  light: ["#2563eb", "#16a34a", "#dc2626", "#9333ea", "#0891b2", "#ca8a04", "#db2777", "#4b5563", "#65a30d", "#ea580c"],
  dark: ["#6aa7ff", "#5fd39a", "#ff7b72", "#c4a1ff", "#4fd1e8", "#f5c451", "#ff8fc7", "#b8c2d3", "#a3e35c", "#ffa25c"],
};
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const theme = () => (document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark");
const reduceMotion = () => !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
const CONN_NAME = { wifi: "Wi-Fi", cable: "Cable" };
// "#rrggbb" -> "rgba(r, g, b, a)" (the theme tokens are all six-digit hex).
function hexA(hex, a) {
  const n = parseInt(String(hex).replace("#", "").slice(0, 6), 16);
  return Number.isNaN(n) ? `rgba(128, 128, 128, ${a})` : `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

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

// ===================== shared chart style (S04-03) =====================
// Every chart is drawn by drawChart() with one look in both themes: soft horizontal grid only,
// a gradient area under single-series lines, min–max bands kept, a vertical hover line with one
// tooltip listing every series at that time, and a short fade-in on the first draw only.
// Chart.js 3.9.1 (Debian's libjs-chart.js) does the drawing; the extras below are small plugins
// of our own (S04-05): hover mode, hover line, event markers, limit zones and lines.

function xAxis(range = state.range) {
  const span = { "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400 }[range] * 1000;
  const now = Date.now();
  return {
    type: "linear", min: now - span, max: now,
    ticks: { color: css("--muted"), maxTicksLimit: 8, maxRotation: 0, autoSkipPadding: 14,
             callback: (v) => new Date(v).toLocaleString([], range === "24h"
               ? { timeZone: TZ, hour: "2-digit", minute: "2-digit" } : range === "1y" ? { timeZone: TZ, month: "short", year: "2-digit" }
               : { timeZone: TZ, day: "numeric", month: "short" }) },
    grid: { display: false, drawBorder: false },
  };
}

// Hover mode "eachX": for every line, the point nearest the pointer's time (within the chart's
// tolerance), so one tooltip lists every series at that moment even when Wi-Fi and cable readings
// are a few seconds apart. Bands (noTip) are left out; their range shows in the line's tooltip.
if (window.Chart) {
  Chart.Interaction.modes.eachX = function (chart, e) {
    const scale = chart.scales.x;
    if (!scale || e.x == null) return [];
    const v = scale.getValueForPixel(e.x);
    const tolPx = Math.max(8, Math.abs(scale.getPixelForValue(v + (chart.$tolMs || 0)) - e.x));
    const items = [];
    chart.data.datasets.forEach((ds, i) => {
      if (ds.noTip || !chart.isDatasetVisible(i)) return;
      const pts = chart.getDatasetMeta(i).data;
      if (!pts.length) return;
      let lo = 0, hi = pts.length - 1;
      while (lo < hi) { const m = (lo + hi) >> 1; if (pts[m].x < e.x) lo = m + 1; else hi = m; }
      if (lo > 0 && Math.abs(pts[lo - 1].x - e.x) <= Math.abs(pts[lo].x - e.x)) lo -= 1;
      if (!pts[lo].skip && Math.abs(pts[lo].x - e.x) <= tolPx) items.push({ element: pts[lo], datasetIndex: i, index: lo });
    });
    return items;
  };
  Chart.defaults.font.family = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
}

// A gradient from the line colour (top) to nothing (bottom), for single-series lines.
const areaFill = (col) => (ctx) => {
  const a = ctx.chart.chartArea;
  if (!a) return hexA(col, 0.12);
  const g = ctx.chart.ctx.createLinearGradient(0, a.top, 0, a.bottom);
  g.addColorStop(0, hexA(col, theme() === "dark" ? 0.32 : 0.22));
  g.addColorStop(1, hexA(col, 0));
  return g;
};

// The chart's own extras, as an inline plugin made per chart:
//  lines:  [{x (ms), title, detail}]  start-ups and restarts, thin dashed vertical lines;
//  bottom: [{x, title, detail, kind}] failed / skipped speed tests, small triangles along the bottom;
//  zone:   {from, label}              shaded area above a limit (temperature);
//  levels: [{y, label}]               dashed horizontal lines (storage limit, package speed).
// Hovering (or tapping) a marker shows what it was in a small label at the top of the chart.
function chartExtras({ lines = [], bottom = [], zone = null, levels = [], tolMs = 0 } = {}) {
  let hover = null;
  const font = (w = "normal") => `${w} 11px ${Chart.defaults.font.family}`;
  const xs = (chart, x) => chart.scales.x.getPixelForValue(x);
  return {
    id: "pimonExtras",
    beforeInit(chart) { chart.$tolMs = tolMs; },
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea: a, scales: { y } } = chart;
      ctx.save();
      if (zone) {
        const py = y.getPixelForValue(zone.from);
        if (py > a.top) {
          const bottomY = Math.min(py, a.bottom);
          ctx.fillStyle = hexA(css("--poor"), theme() === "dark" ? 0.14 : 0.09);
          ctx.fillRect(a.left, a.top, a.right - a.left, bottomY - a.top);
          if (py <= a.bottom) {
            ctx.strokeStyle = hexA(css("--poor"), 0.85); ctx.setLineDash([5, 4]); ctx.lineWidth = 1.2;
            ctx.beginPath(); ctx.moveTo(a.left, py); ctx.lineTo(a.right, py); ctx.stroke();
          }
          ctx.setLineDash([]); ctx.fillStyle = css("--poor-text"); ctx.font = font("600");
          ctx.textAlign = "right"; ctx.textBaseline = "top";
          ctx.fillText(zone.label, a.right - 6, a.top + 4);
        }
      }
      for (const l of levels) {
        const py = y.getPixelForValue(l.y);
        if (py < a.top || py > a.bottom) continue;
        ctx.strokeStyle = css("--muted"); ctx.setLineDash([5, 4]); ctx.lineWidth = 1.2;
        ctx.beginPath(); ctx.moveTo(a.left, py); ctx.lineTo(a.right, py); ctx.stroke();
        ctx.setLineDash([]); ctx.fillStyle = css("--muted"); ctx.font = font("600");
        ctx.textAlign = "left"; ctx.textBaseline = "bottom";
        ctx.fillText(l.label, a.left + 6, py - 3);
      }
      ctx.restore();
    },
    afterDatasetsDraw(chart) {
      const { ctx, chartArea: a } = chart;
      ctx.save();
      for (const m of lines) {
        const px = xs(chart, m.x);
        if (px < a.left || px > a.right) continue;
        ctx.strokeStyle = hexA(css("--muted"), m === hover ? 1 : 0.65); ctx.lineWidth = m === hover ? 1.6 : 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(px, a.top); ctx.lineTo(px, a.bottom); ctx.stroke();
      }
      ctx.setLineDash([]);
      for (const m of bottom) {
        const px = xs(chart, m.x);
        if (px < a.left || px > a.right) continue;
        const s = m === hover ? 6.5 : 5;
        ctx.fillStyle = css(m.kind === "failed" ? "--warn" : "--skip");
        ctx.beginPath(); ctx.moveTo(px, a.bottom - 2 * s); ctx.lineTo(px - s, a.bottom); ctx.lineTo(px + s, a.bottom); ctx.closePath(); ctx.fill();
      }
      // The hover line, through the hovered moment.
      const act = chart.tooltip && chart.tooltip.getActiveElements ? chart.tooltip.getActiveElements() : [];
      if (act.length && !hover) {
        const px = act[0].element.x;
        ctx.strokeStyle = hexA(css("--text"), 0.35); ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(px, a.top); ctx.lineTo(px, a.bottom); ctx.stroke();
      }
      ctx.restore();
    },
    afterEvent(chart, args) {
      const e = args.event, a = chart.chartArea;
      let found = null;
      if (e.type !== "mouseout" && e.x != null && e.x >= a.left - 4 && e.x <= a.right + 4) {
        let best = 7;
        if (e.y >= a.bottom - 18 && e.y <= a.bottom + 4) {
          for (const m of bottom) { const d = Math.abs(xs(chart, m.x) - e.x); if (d < best) { best = d; found = m; } }
        }
        if (!found && e.y >= a.top && e.y <= a.bottom) {
          best = 5;
          for (const m of lines) { const d = Math.abs(xs(chart, m.x) - e.x); if (d < best) { best = d; found = m; } }
        }
      }
      if (found !== hover) { hover = found; args.changed = true; }
    },
    afterDraw(chart) {
      if (!hover) return;
      const { ctx, chartArea: a } = chart;
      const text = [hover.title, `${when(hover.x / 1000)}${hover.detail ? ` · ${hover.detail}` : ""}`];
      ctx.save();
      ctx.font = font("600");
      const w = Math.min(a.right - a.left, Math.max(...text.map((t) => ctx.measureText(t).width)) + 16);
      const px = Math.max(a.left, Math.min(a.right - w, xs(chart, hover.x) - w / 2));
      ctx.fillStyle = css("--card-2"); ctx.strokeStyle = css("--line"); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.rect(px, a.top + 2, w, 38); ctx.fill(); ctx.stroke();
      ctx.fillStyle = css("--text"); ctx.textAlign = "left"; ctx.textBaseline = "top";
      ctx.fillText(text[0], px + 8, a.top + 7, w - 16);
      ctx.font = font(); ctx.fillStyle = css("--muted");
      ctx.fillText(text[1], px + 8, a.top + 23, w - 16);
      ctx.restore();
    },
  };
}

// o: { log, range, yMax, suggestedMax, extras (see chartExtras), tolMs, decimals }
const drawnOnce = new Set();
function drawChart(id, datasets, yTitle, o = {}) {
  if (charts[id]) charts[id].destroy();
  const muted = css("--muted"), log = !!o.log, d = o.decimals ?? 1;
  const canvas = document.getElementById(id);
  // A short fade-in the first time this chart appears (none with reduced motion, see style.css).
  if (!drawnOnce.has(id)) {
    drawnOnce.add(id);
    if (!reduceMotion()) {
      canvas.classList.add("fade-in");
      canvas.addEventListener("animationend", () => canvas.classList.remove("fade-in"), { once: true });
    }
  }
  charts[id] = new Chart(canvas, {
    type: "line",
    data: { datasets },
    plugins: [chartExtras({ ...(o.extras || {}), tolMs: o.tolMs || 0 })],
    options: {
      animation: false, maintainAspectRatio: false, parsing: false, normalized: true,
      interaction: { mode: "eachX", intersect: false },
      elements: { line: { borderJoinStyle: "round", borderCapStyle: "round" } },
      layout: { padding: { top: 4 } },
      scales: {
        x: xAxis(o.range),
        y: { type: log ? "logarithmic" : "linear", beginAtZero: !log, max: o.yMax, suggestedMax: o.suggestedMax,
             title: { display: true, text: yTitle, color: muted },
             ticks: { color: muted, padding: 6, callback: (v) => (log ? (["1", "2", "5"].includes(String(v)[0]) ? v : "") : v) },
             grid: { color: css("--grid"), drawBorder: false, drawTicks: false } },
      },
      plugins: {
        legend: { labels: { color: css("--text"), boxWidth: 16, boxHeight: 3, padding: 14,
                            filter: (item, data) => !data.datasets[item.datasetIndex].noLegend } },
        tooltip: {
          backgroundColor: css("--card-2"), borderColor: css("--line"), borderWidth: 1, titleColor: css("--text"),
          bodyColor: css("--text"), footerColor: muted, padding: 10, boxPadding: 4, boxWidth: 10, boxHeight: 10,
          caretSize: 0, cornerRadius: 8, usePointStyle: false,
          callbacks: {
            title: (items) => items.length ? new Date(items[0].parsed.x).toLocaleString([], { timeZone: TZ, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "",
            label: (it) => `${it.dataset.label}: ${num(it.parsed.y, d)} ${yTitle}`,
            labelColor: (it) => ({ borderColor: it.dataset.borderColor, backgroundColor: it.dataset.borderColor }),
            afterLabel: (it) => it.raw && it.raw.server ? `  Server: ${it.raw.server}`
              : it.raw && it.raw.hi != null && it.raw.lo != null ? `  ${it.dataset.rangeText || "Lowest–highest"}: ${num(it.raw.lo, d)}–${num(it.raw.hi, d)} ${yTitle}`
              : it.raw && it.raw.hi != null ? `  Highest: ${num(it.raw.hi, d)} ${yTitle}` : "" } },
      },
    },
  });
}

// Markers from /api/markers, split for the charts (S04-03).
function markerSets(m) {
  const all = (m && m.markers) || [];
  return {
    lines: all.filter((e) => e.type === "startup" || e.type === "restart")
              .map((e) => ({ x: e.ts * 1000, title: e.title, detail: e.detail || "" })),
    bottom: all.filter((e) => e.type === "speedtest")
               .map((e) => ({ x: e.ts * 1000, title: e.title, detail: e.detail || "", kind: e.title.includes("failed") ? "failed" : "skipped" })),
  };
}
// The small key under a chart, naming only what it shows.
function chartKey(id, parts) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = parts.filter(Boolean).join("");
}
const KEY = {
  lines: (ms, range) => ms.lines.some((m) => m.x >= Date.now() - rangeMs(range)) ? `<span class="k"><i class="k-vline"></i>start-up or restart</span>` : "",
  skipped: (ms) => ms.bottom.some((m) => m.kind === "skipped") ? `<span class="k"><i class="k-tri"></i>skipped speed test</span>` : "",
  failed: (ms) => ms.bottom.some((m) => m.kind === "failed") ? `<span class="k"><i class="k-tri failed"></i>failed speed test</span>` : "",
  hover: `<span class="k">point at a marker to see what it was</span>`,
};
const rangeMs = (r) => ({ "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400 }[r] * 1000);

// Charts: each draw function returns, per chart, whether it had any readings (for the empty message).
function drawSpeed([d, m], range, conn) {
  const ms = markerSets(m);
  return [["c-dl", "download_mbps", "download", "key-dl"], ["c-ul", "upload_mbps", "upload", "key-ul"]].map(([id, key, pkgKey, keyId]) => {
    const sets = [];
    for (const c of ["wifi", "cable"]) {
      const pts = d.points.filter((p) => p.connection === c).map((p) => ({ x: p.ts * 1000, y: p[key], server: serverText(p) }));
      if (!pts.length && (conn !== "all" || c === "cable")) continue;
      const col = css(c === "wifi" ? "--wifi" : "--cable");
      sets.push({ label: CONN_NAME[c], data: pts, borderColor: col, backgroundColor: col, pointRadius: 2.5, pointHoverRadius: 5,
                  pointBackgroundColor: col, borderWidth: 2, tension: 0.25 });
    }
    const filled = sets.filter((s) => s.data.length);
    if (filled.length === 1) Object.assign(filled[0], { fill: "origin", backgroundColor: areaFill(filled[0].borderColor) });
    const pkg = d.package && d.package[pkgKey];
    const levels = pkg ? [{ y: pkg, label: `Package ${num(pkg, 0)} Mbps` }] : [];
    drawChart(id, sets, "Mbps", { range, tolMs: 2 * 3600 * 1000, suggestedMax: pkg ? pkg * 1.08 : undefined,
                                  extras: { lines: ms.lines, bottom: ms.bottom, levels } });
    chartKey(keyId, [KEY.lines(ms, range), KEY.skipped(ms), KEY.failed(ms),
                     pkg ? `<span class="k"><i class="k-hline"></i>package speed</span>` : "",
                     ms.lines.length || ms.bottom.length ? KEY.hover : ""]);
    return sets.some((x) => x.data.length);
  });
}
function loadSpeed() {
  const { range, conn } = state;
  return chartGroup("speed", [`/api/speed?range=${range}&connection=${conn}`, `/api/markers?range=${range}`], ["c-dl", "c-ul"],
                    (d) => drawSpeed(d, range, conn));
}

// The combined delay chart ("One chart" on the Network tab): one colour per city, cable dashed.
let lastPings = null;
function drawPings(d, range, conn) {
  lastPings = { data: d, range, conn };
  const sets = [];
  const colours = CITY_COLOURS[theme()];
  const conns = [...new Set(d.rows.map((r) => r.connection))].sort((a) => (a === "wifi" ? -1 : 1));
  d.cities.forEach((city, i) => {
    for (const c of conns) {
      const pts = d.rows.filter((r) => r.city === city && r.connection === c && r.ms != null)
                        .map((r) => ({ x: r.t * 1000, y: r.ms, lo: r.ms_min, hi: r.ms_max }));
      if (!pts.length) continue;
      const col = colours[i % colours.length];
      sets.push({ label: conns.length > 1 ? `${city} (${CONN_NAME[c]})` : city, data: pts, borderColor: col,
                  backgroundColor: col, borderDash: c === "cable" ? [6, 4] : [], pointRadius: 0, pointHoverRadius: 4, borderWidth: 1.6,
                  spanGaps: d.bucket_seconds * 2500, rangeText: "Fastest–slowest reply" });
    }
  });
  drawChart("c-ping", sets, "ms", { log: true, range, tolMs: d.bucket_seconds * 1500 });
  const has = sets.length > 0;
  renderCards();
  return [has, has];
}
function loadPings() {
  const { range, conn } = state;
  return chartGroup("pings", `/api/pings?range=${range}&connection=${conn}`, ["c-ping", "ping-cards"], (d) => drawPings(d, range, conn));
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
// Temperature shades the zone above [warnings] temp_c; storage has a line at [warnings] disk_pct.
function drawSystem([d, m], range) {
  const pts = (key, lo, hi) => d.rows.filter((r) => r[key] != null)
    .map((r) => ({ x: r.t * 1000, y: r[key], lo: lo ? r[lo] : undefined, hi: hi ? r[hi] : undefined }));
  const spanGaps = d.bucket_seconds * 2500;
  const line = (label, key, colour, { lo, hi, area = false } = {}) => ({ label, data: pts(key, lo, hi), borderColor: colour,
    backgroundColor: area ? areaFill(colour) : colour, fill: area ? "origin" : false,
    pointRadius: d.rows.length < 20 ? 2 : 0, pointHoverRadius: 4, borderWidth: 1.8, spanGaps });
  // `fill` is the index of the dataset the band is shaded down to.
  const band = (label, key, colour, fill, noLegend = false) => ({ label, data: pts(key), fill, noLegend, noTip: true, spanGaps,
    borderColor: "transparent", backgroundColor: hexA(colour, 0.25), pointRadius: 0, borderWidth: 0, pointHitRadius: 0 });
  const ms = markerSets(m);
  const lim = d.limits || {};
  const tempMax = Math.max(0, ...d.rows.map((r) => r.temp_max ?? r.temp_c ?? 0));
  const charts = [
    ["c-temp", [line("Average", "temp_c", css("--c-temp"), { lo: "temp_min", hi: "temp_max" }),
                band("Lowest", "temp_min", css("--c-band"), false, true),
                band("Lowest to highest", "temp_max", css("--c-band"), 1)], "°C",
     { suggestedMax: lim.temp_c ? Math.max(tempMax, lim.temp_c + 6) : undefined,
       extras: { lines: ms.lines, zone: lim.temp_c ? { from: lim.temp_c, label: `Hot above ${lim.temp_c} °C` } : null } }, "key-temp",
     lim.temp_c ? `<span class="k"><i class="k-zone"></i>warning zone</span>` : ""],
    ["c-cpu", [line("Processor", "cpu_pct", css("--c-cpu"), { hi: "cpu_max", area: true }),
               band("Highest", "cpu_max", css("--c-cpu"), 0)], "%", { yMax: 100, extras: { lines: ms.lines } }, "key-cpu", ""],
    ["c-mem", [line("Memory", "mem_pct", css("--c-mem"), { hi: "mem_max" }), band("Highest", "mem_max", css("--c-mem"), 0),
               line("Swap", "swap_pct", css("--c-swap"))], "%", { yMax: 100, extras: { lines: ms.lines } }, "key-mem", ""],
    ["c-disk", [line("SD card", "disk_pct", css("--c-disk"), { hi: "disk_max", area: true }),
                band("Highest", "disk_max", css("--c-disk"), 0)], "%",
     { yMax: 100, extras: { lines: ms.lines, levels: lim.disk_pct ? [{ y: lim.disk_pct, label: `Warning above ${lim.disk_pct}%` }] : [] } },
     "key-disk", lim.disk_pct ? `<span class="k"><i class="k-hline"></i>warning level</span>` : ""],
  ];
  return charts.map(([id, sets, unit, o, keyId, extraKey]) => {
    drawChart(id, sets, unit, { ...o, range, tolMs: d.bucket_seconds * 1500 });
    chartKey(keyId, [extraKey, KEY.lines(ms, range), ms.lines.length ? KEY.hover : ""]);
    return sets.some((x) => x.data.length);
  });
}
function loadSystemCharts() {
  const range = state.sysRange;
  return chartGroup("syschart", [`/api/system/series?range=${range}`, `/api/markers?range=${range}`],
                    ["c-temp", "c-cpu", "c-mem", "c-disk"], (d) => drawSystem(d, range));
}

// ===================== Events =====================

let typesLoaded = false;
const dayText = (date) => new Date(`${date}T12:00:00Z`).toLocaleDateString([], { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });
async function loadEvents(signal) {
  const day = state.evDay;
  const d = await getJSON(`/api/events?type=${state.evType}${day ? `&day=${day}` : ""}`, signal);
  if (!typesLoaded) {
    const sel = document.getElementById("ev-type");
    for (const [k, v] of Object.entries(d.types)) sel.insertAdjacentHTML("beforeend", `<option value="${esc(k)}">${esc(v)}</option>`);
    sel.value = state.evType;
    typesLoaded = true;
  }
  setHTML("ev-list", d.events.length ? d.events.map((e) => `<li class="ev ev-${esc(e.type)}">
      <time>${esc(when(e.ts))}</time><span class="pill">${esc(d.types[e.type] || e.type)}</span>
      <b>${esc(e.title)}</b>${e.detail ? `<div class="muted">${esc(e.detail)}</div>` : ""}</li>`).join("")
    : `<li class="muted">${day ? `No events of this type on ${esc(dayText(day))}.` : "No events of this type."}</li>`);
}
const eventsKey = () => `${state.evType}|${state.evDay || ""}`;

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
// straight away and quietly replaced when the new data arrives. `url` may be a list of addresses
// (a chart and its markers): they're fetched together and drawn together.
const chartCache = new Map();
const shownUrl = {};
// The map gets a new ping round every minute; the Pi caches long ranges ~3 min.
const freshMs = (url) => (url.includes("range=24h") || url.includes("/api/map") ? 55000 : 175000);
const chartBox = (id) => document.getElementById(id).parentElement;
// The last draw of each group, so a theme change can redraw it in the new colours at once.
const redraws = {};

function chartGroup(name, url, ids, draw) {
  const urls = Array.isArray(url) ? url : [url];
  const key = urls.join(" ");
  return runLatest(name, key, async (signal, isLatest) => {
    const boxes = ids.map(chartBox);
    const show = (data) => {
      draw(data).forEach((has, i) => setState(boxes[i], has ? null : "empty"));
      shownUrl[name] = key;
      redraws[name] = { boxes, fn: () => show(data) };
    };
    const hit = chartCache.get(key);
    if (hit && shownUrl[name] !== key) show(hit.data);
    if (hit && Date.now() - hit.at < freshMs(key)) return;
    // What's on screen is the right data (only being refreshed): no loader. Otherwise dim + spinner.
    const stopBusy = shownUrl[name] === key ? noop
      : later(() => { if (isLatest() && loaded.has(name)) boxes.forEach((b) => setState(b, "busy")); });
    try {
      const data = Array.isArray(url) ? await Promise.all(urls.map((u) => getJSON(u, signal))) : await getJSON(url, signal);
      chartCache.set(key, { data, at: Date.now() });
      if (isLatest()) show(data);
    } catch (e) {
      if (!e.superseded && isLatest() && shownUrl[name] !== key) {
        boxes.forEach((b) => setState(b, "error", e.message, () => chartGroup(name, url, ids, draw)));
      }
      throw e;
    } finally {
      stopBusy();
    }
  });
}

// Redraws everything on screen now (theme change); groups on other tabs redraw from the browser's
// copy the next time their tab opens.
function redrawAll() {
  for (const [name, r] of Object.entries(redraws)) {
    if (r.boxes.some((b) => b.offsetParent !== null)) r.fn();
    else delete shownUrl[name];
  }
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

// ===================== sparklines (S04-03) =====================
// Small SVG lines for the Overview tiles, the city cards and the map details. Not Chart.js: dozens
// of them on one page stay cheap. series: [{pts: [{x, y, lo, hi}], colour, dashed, band, area}].
let sparkN = 0;
function spark(series, { xMin, xMax, yMin, yMax, gap = Infinity, label = "", robust = false, log = false } = {}) {
  if (log) {   // log scale (city cards): 3 ms and 130 ms both stay readable, like the delay chart
    const f = (v) => (v == null ? v : Math.log10(Math.max(v, 0.1)));
    series = series.map((s) => ({ ...s, pts: s.pts.map((p) => ({ x: p.x, y: f(p.y), lo: f(p.lo), hi: f(p.hi) })) }));
  }
  const all = series.flatMap((s) => s.pts);
  if (!all.length) return "";
  const xs = all.map((p) => p.x);
  const x0 = xMin ?? Math.min(...xs), x1 = xMax ?? Math.max(...xs);
  const ys = all.flatMap((p) => [p.y, p.lo].filter((v) => v != null));
  // The band's top is capped at the 95th percentile of the highs, so one huge spike can't flatten the line.
  const his = all.map((p) => p.hi).filter((v) => v != null).sort((a, b) => a - b);
  const hiCap = his.length ? his[Math.floor(0.95 * (his.length - 1))] : -Infinity;
  let y0 = yMin ?? Math.min(...ys), y1 = yMax ?? Math.max(...ys, hiCap);
  if (robust) {   // city cards: the 2nd to 98th percentile of the lines, so rare spikes are clipped, not squashing the rest
    const v = all.map((p) => p.y).filter((x) => x != null).sort((a, b) => a - b);
    const q = (f) => v[Math.floor(f * (v.length - 1))];
    if (v.length) { const pad = Math.max(0.05, (q(0.98) - q(0.02)) * 0.12); y0 = q(0.02) - pad; y1 = q(0.98) + pad; }
  }
  if (y1 - y0 < 1e-9) { y0 -= 1; y1 += 1; }
  const W = 100, H = 30, pad = 1.5;
  const X = (x) => ((x - x0) / (x1 - x0 || 1)) * W;
  const Y = (y) => H - pad - ((Math.min(Math.max(y, y0), y1) - y0) / (y1 - y0)) * (H - 2 * pad);
  const runs = (pts) => {   // split where readings are missing for longer than `gap`
    const out = [];
    let cur = [];
    for (const p of pts) {
      if (p.y == null) { if (cur.length) out.push(cur); cur = []; continue; }
      if (cur.length && p.x - cur[cur.length - 1].x > gap) { out.push(cur); cur = []; }
      cur.push(p);
    }
    if (cur.length) out.push(cur);
    return out;
  };
  let defs = "", body = "";
  for (const s of series) {
    for (const r of runs(s.pts)) {
      if (s.band) {
        const top = r.filter((p) => p.hi != null), bot = [...r].reverse().filter((p) => p.lo != null || p.y != null);
        if (top.length > 1) {
          const d = top.map((p, i) => `${i ? "L" : "M"}${X(p.x).toFixed(2)} ${Y(p.hi).toFixed(2)}`).join("") +
            bot.map((p) => `L${X(p.x).toFixed(2)} ${Y(p.lo ?? p.y).toFixed(2)}`).join("") + "Z";
          body += `<path class="sp-band" d="${d}" fill="${s.colour}"/>`;
        }
      }
      const line = r.map((p, i) => `${i ? "L" : "M"}${X(p.x).toFixed(2)} ${Y(p.y).toFixed(2)}`).join("");
      if (s.area && r.length > 1) {
        const id = `spg${++sparkN}`;
        defs += `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${s.colour}" stop-opacity="${theme() === "dark" ? 0.38 : 0.26}"/>` +
                `<stop offset="1" stop-color="${s.colour}" stop-opacity="0"/></linearGradient>`;
        body += `<path d="${line}L${X(r[r.length - 1].x).toFixed(2)} ${H}L${X(r[0].x).toFixed(2)} ${H}Z" fill="url(#${id})"/>`;
      }
      body += r.length > 1 ? `<path class="sp-line${s.dashed ? " dashed" : ""}" d="${line}" stroke="${s.colour}"/>`
                           : `<circle cx="${X(r[0].x).toFixed(2)}" cy="${Y(r[0].y).toFixed(2)}" r="1.2" fill="${s.colour}"/>`;
    }
  }
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" ${label ? `role="img" aria-label="${esc(label)}"` : `aria-hidden="true"`}>` +
    `${defs ? `<defs>${defs}</defs>` : ""}${body}</svg>`;
}

// ---- Overview tiles: 24-hour sparklines ----
function drawTileSparks(d) {
  const now = Date.now();
  for (const [key, id, colour] of [["temp_c", "ov-temp-spark", "--c-temp"], ["cpu_pct", "ov-cpu-spark", "--c-cpu"],
                                   ["mem_pct", "ov-mem-spark", "--c-mem"], ["disk_pct", "ov-disk-spark", "--c-disk"]]) {
    const pts = d.rows.filter((r) => r[key] != null).map((r) => ({ x: r.t * 1000, y: r[key] }));
    // Processor and memory start at 0; temperature and storage show their own range (so a slowly filling card shows).
    const top = Math.max(...pts.map((p) => p.y), 0);
    const fromZero = key === "cpu_pct" || key === "mem_pct";
    setHTML(id, spark([{ pts, colour: css(colour), area: true }],
                      { xMin: now - 86400000, xMax: now, yMin: fromZero ? 0 : undefined, yMax: fromZero ? Math.max(top * 1.15, 1) : undefined,
                        gap: d.bucket_seconds * 2500 }));
  }
  return [true, true, true, true];
}
function loadTileSparks() {
  return chartGroup("ovspark", "/api/system/series?range=24h", ["ov-temp-spark", "ov-cpu-spark", "ov-mem-spark", "ov-disk-spark"], drawTileSparks);
}

// ===================== world ping map (S04-01, S04-02) =====================
// Natural Earth 1:110m land and borders (public domain), already projected by web/tools/make_map.py
// and stored on the Pi (static/world-110m.json). Cities, Home and the arcs are projected here with
// the same formula, so they line up. Nothing is loaded from outside the Pi.
const MAP_SCALE = 1000;   // keep in step with SCALE in web/tools/make_map.py
const DEG = Math.PI / 180;
function proj(lon, lat) {
  const l = lon * DEG, p = lat * DEG, p2 = p * p, p4 = p2 * p2;
  return [l * (0.8707 - 0.131979 * p2 + p4 * (-0.013791 + p4 * (0.003971 * p2 - 0.001529 * p4))) * MAP_SCALE,
          -p * (1.007226 + p2 * (0.015085 + p4 * (-0.044475 + 0.028874 * p2 - 0.005916 * p4))) * MAP_SCALE];
}
// Points along the great circle from a to b ({lat, lon}), as [lon, lat].
function greatCircle(a, b, n = 64) {
  const v = (lat, lon) => [Math.cos(lat * DEG) * Math.cos(lon * DEG), Math.cos(lat * DEG) * Math.sin(lon * DEG), Math.sin(lat * DEG)];
  const p = v(a.lat, a.lon), q = v(b.lat, b.lon);
  const w = Math.acos(Math.max(-1, Math.min(1, p[0] * q[0] + p[1] * q[1] + p[2] * q[2])));
  if (w < 1e-6) return [[a.lon, a.lat], [b.lon, b.lat]];
  const out = [];
  for (let i = 0; i <= n; i++) {
    const t = i / n, s1 = Math.sin((1 - t) * w) / Math.sin(w), s2 = Math.sin(t * w) / Math.sin(w);
    const x = s1 * p[0] + s2 * q[0], y = s1 * p[1] + s2 * q[1], z = s1 * p[2] + s2 * q[2];
    out.push([Math.atan2(y, x) / DEG, Math.asin(Math.max(-1, Math.min(1, z))) / DEG]);
  }
  return out;
}
// An SVG path through projected points, broken where a line would wrap round the date line.
function arcPath(pts) {
  let d = "", prev = null;
  for (const [lon, lat] of pts) {
    const [x, y] = proj(lon, lat);
    d += `${prev === null || Math.abs(lon - prev) > 180 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
    prev = lon;
  }
  return d;
}

let worldP = null;
function loadWorld() {
  if (!worldP) {
    worldP = fetch("/static/world-110m.json").then((r) => { if (!r.ok) throw new Error(`The Pi answered with an error (${r.status})`); return r.json(); })
      .catch((e) => { worldP = null; throw e instanceof TypeError ? new Error("The Pi can't be reached") : e; });
  }
  return worldP;
}

// Built-in label side for the current cities, so the European and North American clusters don't
// overlap; any other city tries all sides.
const LABEL_SIDE = { London: "w", Amsterdam: "n", Frankfurt: "e", Toronto: "nw", Virginia: "sw", California: "w",
                     Johannesburg: "e", "Cape Town": "e" };
// Cities this close to Home are drawn in the zoomed inset, where they don't sit on top of each other.
const NEAR_KM = 2000;
const SIDES = ["e", "w", "ne", "nw", "se", "sw", "n", "s"];
const STATUS_CLASS = { good: "good", fair: "fair", poor: "poor", unknown: "unknown" };
const msText = (c) => (c.latest && c.latest.ms != null ? `${num(c.latest.ms, c.latest.ms < 10 ? 1 : 0)} ms` : c.latest ? "no reply" : "no data");
const dropping = (c) => c.status === "poor" && (c.reason === "loss" || c.reason === "no_reply");

// Places labels without overlaps where it can: each label tries its preferred side, then the others.
// boxes are in map units; `obstacles` are marker boxes, `bounds` the area labels must stay inside.
function placeLabels(labels, obstacles, bounds) {
  const placed = [];
  const overlap = (a, b) => Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  // Close to the point first; where everything nearby is taken, further out with a thin leader line.
  for (const l of labels) {
    let best = null;
    for (const far of [1, 2.6, 4.4]) {
      for (const side of [l.pref, ...SIDES.filter((s) => s !== l.pref)].filter(Boolean)) {
        const { w, h, x, y } = l, g = l.g * far;
        const bx = side.includes("e") ? x + g : side.includes("w") ? x - g - w : x - w / 2;
        const by = side.includes("n") ? y - g - h : side.includes("s") ? y + g : y - h / 2;
        const box = [bx, by, bx + w, by + h];
        let cost = 0;
        for (const o of [...placed.map((p) => p.box), ...obstacles.filter((o) => o.id !== l.id).map((o) => o.box)]) cost += overlap(box, o);
        const out = Math.max(0, bounds[0] - box[0]) + Math.max(0, box[2] - bounds[2]) + Math.max(0, bounds[1] - box[1]) + Math.max(0, box[3] - bounds[3]);
        cost += out * h * 4;
        if (!best || cost < best.cost - 1e-6) best = { cost, box, side, far };
        if (cost === 0) break;
      }
      if (best.cost === 0) break;
    }
    placed.push({ ...l, ...best });
  }
  return placed;
}

// Draws one map into `el`. d: /api/map. mini: the Overview's small map (no details, no focus).
function renderMap(el, d, world, mini) {
  const W = Math.max(280, el.clientWidth || 800);
  const narrow = W < 560;
  const home = d.home, hp = proj(home.lon, home.lat);
  const items = d.cities.map((c) => {
    const p = proj(c.lon, c.lat);
    const km = 6371 * Math.acos(Math.max(-1, Math.min(1, Math.sin(home.lat * DEG) * Math.sin(c.lat * DEG) +
      Math.cos(home.lat * DEG) * Math.cos(c.lat * DEG) * Math.cos((c.lon - home.lon) * DEG))));
    return { c, p, km, arc: greatCircle(home, c), dist: Math.hypot(p[0] - hp[0], p[1] - hp[1]) };
  });
  // Frame: Home, every city and every arc, plus padding; kept between a squarish and a wide shape.
  const xs = [hp[0]], ys = [hp[1]];
  for (const it of items) for (const [lo, la] of it.arc) { const q = proj(lo, la); xs.push(q[0]); ys.push(q[1]); }
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = Math.max(x1 - x0, y1 - y0, 400) * 0.07 + 40;
  x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
  const minR = mini ? (narrow ? 1.6 : 2.6) : narrow ? 1.2 : 1.65, maxR = mini ? 3 : 2.6;
  let w = x1 - x0, h = y1 - y0;
  if (w / h < minR) { const nw = h * minR; x0 -= (nw - w) / 2; x1 += (nw - w) / 2; w = nw; }
  if (w / h > maxR) { const nh = w / maxR; y0 -= (nh - h) / 2; y1 += (nh - h) / 2; h = nh; }
  const k = w / W;                                    // map units per screen pixel
  const fs = mini ? 10.5 : narrow ? 10.5 : 12;          // label size in pixels
  const id = el.id;
  const motion = !reduceMotion();

  // Cities within NEAR_KM of Home (Johannesburg, Cape Town) go into a zoomed inset instead.
  const near = items.filter((it) => it.km < NEAR_KM);
  const far = items.filter((it) => !near.includes(it));

  // The parts drawn for a set of cities in a given frame (the main map or the inset), kk = units per pixel there.
  const layer = (set, kk, bounds, withHome) => {
    let arcs = "", dots = "", marks = "";
    const labels = [], obstacles = [];
    if (withHome) obstacles.push({ id: "home", box: [hp[0] - 8 * kk, hp[1] - 8 * kk, hp[0] + 8 * kk, hp[1] + 8 * kk] });
    for (const it of set) {
      const { c, p } = it, st = STATUS_CLASS[c.status] || "unknown";
      if (it.dist > 2 * kk) {
        const path = arcPath(it.arc), drop = dropping(c);
        arcs += `<path class="arc ${st}" d="${path}" style="stroke:var(--${st})" stroke-width="${(1.8 * kk).toFixed(2)}"` +
          `${drop ? ` stroke-dasharray="${(5 * kk).toFixed(1)} ${(4 * kk).toFixed(1)}"` : ""}/>`;
        // A dot goes out and back along the line: slower for a longer ping (slowed down to be seen).
        if (motion && !drop && st !== "unknown" && c.latest && c.latest.ms != null) {
          const dur = (1.2 + c.latest.ms * 0.02).toFixed(2);
          dots += `<circle r="${(2.6 * kk).toFixed(2)}" style="fill:var(--${st});stroke:var(--sea)" stroke-width="${(1 * kk).toFixed(2)}">` +
            `<animateMotion dur="${dur}s" repeatCount="indefinite" path="${path}" keyPoints="0;1;0" keyTimes="0;0.5;1" calcMode="linear"/></circle>`;
        }
      }
      const sel = !mini && state.mapSel === c.city;
      const aria = `${c.city}: ${msText(c)}, ${c.status_text}${c.diff != null ? `, ${c.diff >= 0 ? "+" : ""}${num(c.diff)} ms against usual` : ""}. Show details.`;
      marks += `<g class="city${sel ? " sel" : ""}" data-city="${esc(c.city)}"${mini ? "" : ` tabindex="0" role="button" aria-label="${esc(aria)}"`}>` +
        `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${(14 * kk).toFixed(1)}" fill="transparent"/>` +
        `<circle class="sel-ring" cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${(8 * kk).toFixed(1)}"/>` +
        `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${(4.5 * kk).toFixed(1)}" style="fill:var(--${st});stroke:var(--sea)" stroke-width="${(1.5 * kk).toFixed(2)}"/></g>`;
      obstacles.push({ id: c.city, box: [p[0] - 6 * kk, p[1] - 6 * kk, p[0] + 6 * kk, p[1] + 6 * kk] });
      const lines = mini ? [msText(c)] : [c.city, msText(c)];
      const tw = Math.max(...lines.map((t, i) => t.length * fs * (i === lines.length - 1 ? 0.6 : 0.56))) * kk;
      labels.push({ id: c.city, x: p[0], y: p[1], w: tw, h: lines.length * fs * 1.18 * kk, g: 7 * kk, pref: LABEL_SIDE[c.city] || "e", lines, st });
    }
    if (withHome) labels.push({ id: "home", x: hp[0], y: hp[1], w: home.label.length * fs * 0.6 * kk, h: fs * 1.18 * kk, g: 10 * kk,
                                pref: "w", lines: [home.label], home: true });
    let text = "";
    for (const l of placeLabels(labels, obstacles, bounds)) {
      const [bx, by, bx2] = l.box;
      const anchor = l.side.includes("e") ? "start" : l.side.includes("w") ? "end" : "middle";
      const tx = anchor === "start" ? bx : anchor === "end" ? bx2 : (bx + bx2) / 2;
      if (l.far > 1) {   // leader line from the dot to the nearest point of the label
        const by2 = l.box[3], lx = Math.max(bx, Math.min(bx2, l.x)), ly = Math.max(by, Math.min(by2, l.y));
        text += `<line x1="${l.x.toFixed(1)}" y1="${l.y.toFixed(1)}" x2="${lx.toFixed(1)}" y2="${ly.toFixed(1)}" ` +
          `style="stroke:var(--muted)" stroke-width="${(1 * kk).toFixed(2)}" aria-hidden="true"/>`;
      }
      text += `<text x="${tx.toFixed(1)}" y="${by.toFixed(1)}" text-anchor="${anchor}" font-size="${(fs * kk).toFixed(2)}" ` +
        `stroke-width="${(3 * kk).toFixed(2)}" aria-hidden="true">` +
        l.lines.map((t, i) => `<tspan x="${tx.toFixed(1)}" dy="${(fs * (i ? 1.18 : 0.95) * kk).toFixed(2)}"${!l.home && i === l.lines.length - 1 ? ' class="ms"' : ""}${l.home ? ' font-weight="700"' : ""}>${esc(t)}</tspan>`).join("") +
        `</text>`;
    }
    const homeMark = withHome ? `<circle class="home-ring" cx="${hp[0].toFixed(1)}" cy="${hp[1].toFixed(1)}" r="${(8.5 * kk).toFixed(1)}" style="fill:none;stroke:var(--home)" stroke-width="${(2.2 * kk).toFixed(2)}"/>` +
      `<circle class="home" cx="${hp[0].toFixed(1)}" cy="${hp[1].toFixed(1)}" r="${(2.6 * kk).toFixed(1)}"/>` : "";
    return arcs + dots + homeMark + marks + text;
  };

  let inset = "", nearMain = "";
  if (near.length) {
    // The inset frame: Home and the nearby cities, padded, in a corner the main map doesn't need.
    const px = [hp[0], ...near.map((it) => it.p[0])], py = [hp[1], ...near.map((it) => it.p[1])];
    let ix0 = Math.min(...px), ix1 = Math.max(...px), iy0 = Math.min(...py), iy1 = Math.max(...py);
    const ip = Math.max(ix1 - ix0, iy1 - iy0, 60) * 0.55 + 20;
    ix0 -= ip; ix1 += ip; iy0 -= ip * 0.8; iy1 += ip * 0.8;
    const iwPx = Math.max(mini ? 110 : 140, Math.min(mini ? 170 : 240, W * (narrow ? 0.4 : 0.26)));
    let iw = ix1 - ix0, ih = iy1 - iy0;
    const ar = Math.max(1.1, Math.min(1.6, iw / ih));
    if (iw / ih < ar) { const n = ih * ar; ix0 -= (n - iw) / 2; ix1 += (n - iw) / 2; iw = n; } else { const n = iw / ar; iy0 -= (n - ih) / 2; iy1 += (n - ih) / 2; ih = n; }
    const bw = iwPx * k, bh = bw / ar, m = 10 * k;
    const pts = [...far.flatMap((it) => it.arc.filter((_, i) => i % 4 === 0).map(([lo, la]) => proj(lo, la))), ...far.map((it) => it.p), hp];
    const corners = [[x0 + m, y1 - m - bh], [x1 - m - bw, y1 - m - bh], [x0 + m, y0 + m], [x1 - m - bw, y0 + m]];
    let best = corners[0], bestN = Infinity;
    for (const [cx, cy] of corners) {
      const n = pts.filter(([qx, qy]) => qx >= cx - 30 * k && qx <= cx + bw + 30 * k && qy >= cy - 30 * k && qy <= cy + bh + 30 * k).length;
      if (n < bestN) { bestN = n; best = [cx, cy]; }
    }
    const [bx, by] = best, kk = iw / iwPx;
    inset = `<g class="inset"><rect class="inset-box" x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="${(6 * k).toFixed(1)}"/>` +
      `<svg x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" viewBox="${ix0.toFixed(1)} ${iy0.toFixed(1)} ${iw.toFixed(1)} ${ih.toFixed(1)}">` +
      `<use href="#${id}-land"/><use href="#${id}-borders"/>` +
      layer(near, kk, [ix0, iy0, ix0 + iw, iy0 + ih], true) + `</svg>` +
      `<text x="${(bx + 6 * k).toFixed(1)}" y="${(by + 13 * k).toFixed(1)}" font-size="${(10 * k).toFixed(2)}" stroke-width="${(3 * k).toFixed(2)}" style="fill:var(--muted)" aria-hidden="true">Zoomed in near ${esc(home.label)}</text></g>`;
    // On the main map: a dashed box where the inset is, and the Home marker.
    nearMain = `<rect class="inset-area" x="${ix0.toFixed(1)}" y="${iy0.toFixed(1)}" width="${iw.toFixed(1)}" height="${ih.toFixed(1)}"/>` +
      `<circle class="home" cx="${hp[0].toFixed(1)}" cy="${hp[1].toFixed(1)}" r="${(3.5 * k).toFixed(1)}"/>`;
  }
  const counts = {};
  for (const c of d.cities) counts[c.status] = (counts[c.status] || 0) + 1;
  const summary = `Ping map, ${CONN_NAME[d.connection] || d.connection}: ` +
    ["good", "fair", "poor", "unknown"].filter((s) => counts[s]).map((s) => `${counts[s]} ${STATUS_WORD[s].toLowerCase()}`).join(", ");
  el.innerHTML = `<svg class="world" viewBox="${x0.toFixed(1)} ${y0.toFixed(1)} ${w.toFixed(1)} ${h.toFixed(1)}" role="${mini ? "img" : "group"}" aria-label="${esc(summary)}">` +
    `<defs><path id="${id}-land" class="land" d="${world.land}"/><path id="${id}-borders" class="borders" d="${world.borders}"/></defs>` +
    `<use href="#${id}-land"/><use href="#${id}-borders"/>` +
    layer(far, k, [x0, y0, x1, y1], !near.length) + nearMain + inset + `</svg>`;
  el.dataset.w = String(W);
}
const STATUS_WORD = { good: "Good", fair: "Slower than usual", poor: "Poor", unknown: "Unknown" };

function mapLegend(d) {
  const motion = !reduceMotion();
  return ["good", "fair", "poor", "unknown"].map((s) => `<span><i class="dot ${s}"></i>${STATUS_WORD[s]}</span>`).join("") +
    `<span>dashed red line: dropping pings</span>` +
    (motion ? `<span>the dot goes out and back: slower for a longer ping</span>` : "") +
    `<span>colours compare each city with its usual (last ${d.rules.baseline_hours} hours)</span>`;
}

function mapDetail(c, d) {
  if (!c) return `<p class="muted">Tap or click a city to see its details.</p>`;
  const l = c.latest, st = STATUS_CLASS[c.status] || "unknown";
  const why = c.reason === "stale" ? (l ? `Last seen ${ago(l.ts, d.now)}.` : "No reading in the last day.")
    : c.reason === "no_usual" ? `Not enough readings yet for a usual (${c.usual_readings} of ${d.rules.min_readings}).`
    : c.reason === "no_reply" ? "No reply in the latest round."
    : c.lookup_failed_ts ? `The round at ${whenSec(c.lookup_failed_ts)} wasn't measured (only the name lookup failed while other cities answered), so the round before it is shown.` : "";
  const facts = [
    ["Connection", `${CONN_NAME[c.connection] || c.connection}${d.chosen === "main" ? " (main connection)" : ""}`],
    ["Latest median", l ? `${l.ms != null ? `${num(l.ms)} ms` : "no reply"}` : "–"],
    ["When", l ? `${when(l.ts)} (${ago(l.ts, d.now)})` : "–"],
    ["Usual", c.usual != null ? `${num(c.usual)} ms` : "not yet"],
    ["Difference", c.diff != null ? `${c.diff >= 0 ? "+" : "−"}${num(Math.abs(c.diff))} ms` : "–"],
    ["Loss", l && l.sent ? `${l.lost} of ${l.sent} (${num(l.loss_pct, 0)}%)` : l && l.loss_pct != null ? `${num(l.loss_pct, 0)}%` : "–"],
    ["Jitter", l && l.jitter_ms != null ? `${num(l.jitter_ms, 2)} ms` : "–"],
  ];
  const end = d.as_of * 1000, sp = c.spark.map((v, i) => ({ x: end - (23 - i) * 3600000, y: v }));
  const line = spark([{ pts: sp, colour: css(`--${st}`), area: true }],
                     { label: `${c.city}: hourly average ping over the last 24 hours`, gap: 3600000 * 1.5 });
  return `<div class="md-grid"><div>
      <h3 class="md-title">${esc(c.city)} <span class="st-word ${st}"><i class="dot ${st}"></i>${esc(c.status_text)}</span></h3>
      <p class="md-where">${esc(c.place)}${c.where ? ` · ${esc(c.where)}` : ""}${why ? `<br>${esc(why)}` : ""}</p>
      <dl class="md-facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl></div>
    <div><div class="md-spark">${line || `<p class="muted">No replies in the last 24 hours.</p>`}</div>
      <div class="md-spark-axis"><span>24 h ago</span><span>hourly average ping</span><span>${d.judged_against === "newest ping" ? "newest" : "now"}</span></div></div></div>`;
}

let lastMap = null;
function drawNetMap([world, d]) {
  lastMap = { data: d, conn: state.conn };
  const el = document.getElementById("map-net");
  renderMap(el, d, world, false);
  const conn = CONN_NAME[d.connection] || d.connection;
  document.getElementById("map-hint").textContent = `(${conn}${d.chosen === "main" ? ", the main connection" : ""} · latest median per city)`;
  setHTML("map-legend", mapLegend(d));
  const sel = d.cities.find((c) => c.city === state.mapSel);
  if (!sel) state.mapSel = null;
  setHTML("map-detail", mapDetail(sel, d));
  const notes = [];
  if (d.judged_against === "newest ping") notes.push(`Dev site: no pings run here, so "how old" is judged against the newest ping in its copy of the data (${when(d.as_of)}).`);
  else if (d.newest_ping) notes.push(`Latest ping round ${ago(d.newest_ping, d.now)}.`);
  if (d.chosen === "main") notes.push(`With "Both" chosen, the map uses the main connection (the one the health score uses).`);
  if (d.missing.length) notes.push(`Not on the map (no position known): ${d.missing.join(", ")}. Add lat and lon to its [[ping.targets]] block in the settings.`);
  document.getElementById("map-note").textContent = notes.join(" ");
  renderCards();
  if (location.hash === "#ping-map" && !drawNetMap.scrolled) {
    drawNetMap.scrolled = true;
    requestAnimationFrame(() => document.getElementById("ping-map").scrollIntoView({ block: "start" }));
  }
  return [d.cities.length > 0];
}
function loadNetMap() {
  const conn = state.conn;
  return loadWorld().then((world) => chartGroup("map", `/api/map?connection=${conn}`, ["map-net"], (d) => drawNetMap([world, d])),
    (e) => { setState(chartBox("map-net"), "error", e.message, loadNetMap); markLoaded("map"); throw e; });
}
function drawOvMap([world, d]) {
  renderMap(document.getElementById("map-ov"), d, world, true);
  const counts = {};
  for (const c of d.cities) counts[c.status] = (counts[c.status] || 0) + 1;
  document.getElementById("ov-map-hint").textContent = `(${CONN_NAME[d.connection] || d.connection}, the main connection · ` +
    ["good", "fair", "poor", "unknown"].filter((s) => counts[s]).map((s) => `${counts[s]} ${STATUS_WORD[s].toLowerCase()}`).join(", ") +
    ` · tap to open on the Network tab)`;
  return [d.cities.length > 0];
}
function loadOvMap() {
  return loadWorld().then((world) => chartGroup("ovmap", "/api/map", ["map-ov"], (d) => drawOvMap([world, d])),
    (e) => { setState(chartBox("map-ov"), "error", e.message, loadOvMap); markLoaded("ovmap"); throw e; });
}

// Choosing a city (click, tap, Enter or Space) shows its details under the map.
function pickCity(g) {
  if (!g || !lastMap) return;
  state.mapSel = state.mapSel === g.dataset.city ? null : g.dataset.city;
  for (const x of document.querySelectorAll("#map-net .city")) x.classList.toggle("sel", x.dataset.city === state.mapSel);
  setHTML("map-detail", mapDetail(lastMap.data.cities.find((c) => c.city === state.mapSel), lastMap.data));
}
document.getElementById("map-net").addEventListener("click", (e) => pickCity(e.target.closest(".city")));
document.getElementById("map-net").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const g = e.target.closest(".city");
  if (g) { e.preventDefault(); pickCity(g); }
});
// The Overview's mini map opens the map on the Network tab.
document.getElementById("ov-map-link").addEventListener("click", (e) => {
  if (e.ctrlKey || e.metaKey || e.shiftKey) return;
  e.preventDefault();
  history.pushState(null, "", "/network#ping-map");
  drawNetMap.scrolled = false;
  showTab("network");
  requestAnimationFrame(() => document.getElementById("ping-map").scrollIntoView({ block: "start" }));
});
// Maps are drawn for their width (label sizes): redraw when that changes, or when reduced motion is switched.
if (window.ResizeObserver) {
  let t = null;
  const ro = new ResizeObserver((entries) => {
    clearTimeout(t);
    t = setTimeout(() => {
      for (const en of entries) {
        const el = en.target, w = Math.round(el.clientWidth);
        if (!w || String(Math.max(280, w)) === el.dataset.w) continue;
        const r = redraws[el.id === "map-net" ? "map" : "ovmap"];
        if (r) r.fn();
      }
    }, 150);
  });
  for (const id of ["map-net", "map-ov"]) ro.observe(document.getElementById(id));
}
if (window.matchMedia) {
  const mq = matchMedia("(prefers-reduced-motion: reduce)");
  (mq.addEventListener ? mq.addEventListener.bind(mq, "change") : mq.addListener.bind(mq))(() => redrawAll());
}

// ===================== city cards (Network, S04-03) =====================
// One card per city: status (same rules as the map), latest ms, usual, loss, and a sparkline for the
// chosen range with its min–max band (Wi-Fi solid, cable dashed). Drawn from the delay data (range)
// and the map data (status), whichever arrives last.
function renderCards() {
  const el = document.getElementById("ping-cards");
  if (!lastPings) return;
  const { data: d, range, conn } = lastPings;
  const m = lastMap && lastMap.conn === conn ? lastMap.data : null;
  const end = Date.now(), start = end - rangeMs(range), gap = d.bucket_seconds * 2500;
  const conns = [...new Set(d.rows.map((r) => r.connection))].sort((a) => (a === "wifi" ? -1 : 1));
  el.innerHTML = d.cities.map((city) => {
    const c = m && m.cities.find((x) => x.city === city);
    const st = c ? STATUS_CLASS[c.status] || "unknown" : "unknown";
    const colour = css(`--${st}`);
    // The connection the status is for gets the min–max band and is drawn last (on top); the other is fainter.
    const main = c ? c.connection : conns[conns.length - 1];
    const series = [...conns].sort((a) => (a === main ? 1 : -1)).map((cn) => ({
      pts: d.rows.filter((r) => r.city === city && r.connection === cn).map((r) => ({ x: r.t * 1000, y: r.ms, lo: r.ms_min, hi: r.ms_max })),
      colour: cn === main ? colour : hexA(css("--muted"), 0.32), dashed: cn === "cable", band: cn === main,
    })).filter((s) => s.pts.length);
    const l = c && c.latest;
    const big = l && l.ms != null ? `${num(l.ms, l.ms < 10 ? 1 : 0)}<small> ms</small>` : l ? `<small>no reply</small>` : `<small>no data</small>`;
    const sub = c ? [`usual ${c.usual != null ? `${num(c.usual, c.usual < 10 ? 1 : 0)} ms` : "not yet"}`,
                     `loss ${l && l.loss_pct != null ? `${num(l.loss_pct, 0)}%` : "–"}`,
                     CONN_NAME[c.connection] || ""].join(" · ") : "loading…";
    const label = `${city}, ${RANGE_TEXT[range]}: median ping per ${d.bucket_seconds >= 86400 ? "day" : d.bucket_seconds >= 3600 ? "few hours" : "5 minutes"}`;
    return `<div class="pcard ${st}">
        <div class="pc-head"><span class="pc-city" title="${esc(c ? c.place : city)}">${esc(city)}</span>
          <span class="st-word ${st}"><i class="dot ${st}"></i>${esc(c ? c.status_text : "…")}</span></div>
        <div class="pc-ms">${big}</div><div class="pc-sub">${esc(sub)}</div>
        <div class="pc-spark">${spark(series, { xMin: start, xMax: end, gap, label, robust: true, log: true })}</div></div>`;
  }).join("");
}

// ===================== events per day (Events tab, S04-03) =====================
const EV_ORDER = ["startup", "restart", "speedtest", "throttling", "update", "job", "sync"];
function drawStrip(d) {
  const box = document.getElementById("ev-strip");
  const max = Math.max(1, d.max);
  const desc = (day) => {
    const parts = EV_ORDER.filter((t) => day.counts[t]).map((t) => `${day.counts[t]} ${(d.types[t] || t).toLowerCase()}`);
    return `${dayText(day.date)}: ${parts.length ? parts.join(", ") : "no events"}`;
  };
  const bars = d.days.map((day) => `<button type="button" class="ev-day${state.evDay === day.date ? " sel" : ""}" data-day="${day.date}"
      aria-pressed="${state.evDay === day.date}" aria-label="${esc(desc(day))}" title="${esc(desc(day))}">` +
    EV_ORDER.filter((t) => day.counts[t]).map((t) => `<span class="ev-seg" style="height:${(day.counts[t] / max * 92).toFixed(1)}%;background:var(--ev-${t})"></span>`).join("") +
    `</button>`).join("");
  const n = d.days.length;
  const axis = d.days.map((day, i) => ((n - 1 - i) % 7 === 0
    ? `<span style="grid-column:${i + 1}${i === n - 1 ? ";justify-self:end" : ""}">${esc(new Date(`${day.date}T12:00:00Z`).toLocaleDateString([], { timeZone: "UTC", day: "numeric", month: "short" }))}</span>` : "")).join("");
  const totals = {};
  for (const day of d.days) for (const [t, c] of Object.entries(day.counts)) totals[t] = (totals[t] || 0) + c;
  const legend = EV_ORDER.filter((t) => totals[t]).map((t) => `<span><i style="background:var(--ev-${t})"></i>${esc(d.types[t] || t)} (${totals[t]})</span>`).join("");
  box.innerHTML = `<div class="ev-strip-bars">${bars}</div><div class="ev-strip-axis">${axis}</div>` +
    `<div class="ev-strip-legend">${legend || "<span>No events in the last 30 days.</span>"}<span>busiest day: ${d.max} event${d.max === 1 ? "" : "s"}</span></div>`;
  return [true];
}
function loadStrip() { return chartGroup("evstrip", "/api/events/daily", ["ev-strip"], drawStrip); }

function reloadEvents() {
  const box = document.getElementById("ev-box"), key = eventsKey();
  const load = () => runLatest("events", key, loadEvents).then(() => { if (eventsKey() === key) setState(box, null); });
  const stopBusy = later(() => { if (eventsKey() === key) setState(box, "busy"); });
  load().catch((err) => { if (eventsKey() === key) setState(box, "error", err.message, load); }).finally(stopBusy);
}
function setEvDay(day) {
  state.evDay = day;
  for (const b of document.querySelectorAll("#ev-strip .ev-day")) {
    b.classList.toggle("sel", b.dataset.day === day);
    b.setAttribute("aria-pressed", String(b.dataset.day === day));
  }
  const chip = document.getElementById("ev-day-chip");
  chip.hidden = !day;
  chip.innerHTML = day ? `Showing ${esc(dayText(day))} <button type="button" aria-label="Show every day again">Clear</button>` : "";
  reloadEvents();
}
document.getElementById("ev-strip").addEventListener("click", (e) => {
  const b = e.target.closest(".ev-day");
  if (b) setEvDay(state.evDay === b.dataset.day ? null : b.dataset.day);
});
document.getElementById("ev-day-chip").addEventListener("click", (e) => { if (e.target.closest("button")) setEvDay(null); });

// ===================== light / dark theme (S04-04) =====================
// theme.js applied the saved choice before the page drew; this is the switch in the header.
const THEME_COLOUR = { dark: "#0f172a", light: "#f4f6fa" };
function showTheme(t) {
  document.documentElement.setAttribute("data-theme", t);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLOUR[t]);
  const btn = document.getElementById("theme-toggle"), next = t === "dark" ? "light" : "dark";
  btn.setAttribute("aria-pressed", String(t === "light"));
  btn.title = `Switch to ${next} theme`;
  document.getElementById("theme-label").textContent = `Switch to ${next} theme`;
}
showTheme(theme());
document.getElementById("theme-toggle").addEventListener("click", () => {
  const t = theme() === "dark" ? "light" : "dark";
  try { localStorage.setItem("pimon.theme", t); } catch (e) { /* storage off: this visit only */ }
  showTheme(t);
  redrawAll();
});

// ===================== tabs and refreshing =====================

// "now" loaders are light (latest readings) and run every LIVE_MS; "charts" loaders are the
// heavier charts and tables, run when the tab opens and then every CHART_MS.
const LIVE_MS = 10000, CHART_MS = 60000;
const plain = (name, fn, key = () => "") => () => runLatest(name, key(), fn);
const LOADERS = {
  overview: { now: [plain("overview", loadOverview)], charts: [loadScore, loadTileSparks, loadOvMap] },
  system: { now: [plain("system", loadSystem)], charts: [loadSystemCharts] },
  network: { now: [plain("latest", loadLatest)],
             charts: [loadNetMap, loadPings, loadSpeed, loadStats, loadWeather, loadRecords, plain("table", loadTable),
                      plain("restarts", loadRestarts)] },
  events: { now: [plain("events", loadEvents, eventsKey)], charts: [loadStrip] },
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
                            ["wx-metric", "wxMetric"], ["wx-range", "wxRange"], ["ping-view", "pingView"]]) {
  document.getElementById(group).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || state[key] === b.dataset.v) return;
    state[key] = b.dataset.v;
    for (const x of document.querySelectorAll(`#${group} button`)) {
      x.classList.toggle("on", x === b);
      x.setAttribute("aria-pressed", String(x === b));
    }
    if (key === "pingView") { showPingView(); return; }
    const loads = key === "sysRange" ? [loadSystemCharts()]
      : key === "wxMetric" || key === "wxRange" ? [loadWeather()]
      : key === "conn" ? [loadNetMap(), loadSpeed(), loadPings(), loadStats(), loadWeather()]
      : [loadSpeed(), loadPings(), loadStats()];
    loads.forEach((p) => p.catch(noop)); // failures show on the chart itself
  });
}
document.getElementById("ev-type").addEventListener("change", (e) => {
  state.evType = e.target.value;
  reloadEvents();
});
// "Cards / One chart" on the Network tab (S04-03). The chart is redrawn when it's shown, so it gets its size.
function showPingView() {
  const cards = state.pingView === "cards";
  document.getElementById("ping-cards-box").hidden = !cards;
  document.getElementById("ping-chart-box").hidden = cards;
  document.getElementById("ping-hint").textContent = cards ? "(median ping, log scale; Wi-Fi solid, cable dashed; the status colour marks the connection it is for)"
    : "(median ping; log scale; cable shown dashed)";
  if (!cards && redraws.pings) redraws.pings.fn();
}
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
