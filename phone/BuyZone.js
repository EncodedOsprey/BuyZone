// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: deep-green; icon-glyph: bullseye;

/*
 * BuyZone for Scriptable (iPhone) — home-screen / lock-screen widget + on-phone app.
 *
 *  • Widget: the 10 picks sorted by how close they are to their buy zone, with live prices.
 *  • App: open the dashboard (docs/index.html with live prices), check now, start a scan,
 *    update this script, add/update the optional GitHub token.
 *  • Shortcuts automation: run this script with the parameter "check" for a silent
 *    check-and-notify (or open scriptable:///run/BuyZone?mode=check).
 *
 * No token needed: the repository is public, so files are read from raw.githubusercontent.com.
 * A GitHub token (kept in the Keychain) is only needed for "Run full scan" — when one is saved,
 * reads go through the GitHub API with it, so BuyZone also works if the repo is made private.
 *
 * Setup: docs/IPHONE_SETUP.md in the repository. Not financial advice.
 */

// ---------------------------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------------------------
const OWNER = "EncodedOsprey";
const REPO = "BuyZone";
const BRANCH = "main";
const WATCHLIST_PATH = "data/watchlist.json";
const DASHBOARD_PATH = "docs/index.html";
const SCRIPT_PATH = "phone/BuyZone.js";
const SCAN_WORKFLOW = "scan.yml";
const APPROACH_PCT = 1.5;          // "near" = up to 1.5% above the zone (same rule as the watcher)
const KEYCHAIN_KEY = "buyzone_github_token";

const REFRESH_MINUTES = 15;
const QUOTE_TIMEOUT_S = 8;
const GITHUB_TIMEOUT_S = 20;
const CACHE_FILE = "buyzone-watchlist-cache.json";
const STATE_FILE = "buyzone-notified.json";
const API = "https://api.github.com";
const REPO_URL = "https://github.com/" + OWNER + "/" + REPO;
const RAW_BASE = "https://raw.githubusercontent.com/" + OWNER + "/" + REPO + "/" + BRANCH + "/";
const SETTINGS_URL = REPO_URL + "/settings";
const TOKEN_LABEL = "🔑 Add/Update token (only for Run scan)";
const TOKEN_URL = "https://github.com/settings/personal-access-tokens/new";
const TOKENS_URL = "https://github.com/settings/personal-access-tokens";
const USER_AGENT = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 " +
  "(KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1";
const DISCLAIMER = "Not financial advice. Educational tool — markets are risky and past performance " +
  "does not guarantee future results.";

const STATUS = {
  in_zone: { emoji: "🟢", label: "In zone", color: "#3fb950" },
  near: { emoji: "👀", label: "Near", color: "#39c5cf" },
  breakout: { emoji: "🚀", label: "Breakout", color: "#b392f0" },
  below_zone: { emoji: "🟡", label: "Below zone", color: "#e3b341" },
  waiting: { emoji: "⏳", label: "Waiting", color: "#9ba6b2" },
  extended: { emoji: "🔥", label: "Extended", color: "#f0883e" },
  invalidated: { emoji: "🔴", label: "Invalidated", color: "#ff6b61" },
  no_setup: { emoji: "⚪", label: "No setup", color: "#6e7681" },
};
const REGIME = {
  risk_on: { label: "Risk-on", color: "#3fb950" },
  neutral: { label: "Neutral", color: "#e3b341" },
  risk_off: { label: "Risk-off", color: "#ff6b61" },
};
const C = {
  bg1: "#0d1117", bg2: "#18202b", text: "#e6edf3", muted: "#8b949e", faint: "#6e7681",
  green: "#3fb950", red: "#ff6b61", yellow: "#e3b341", white: "#ffffff",
};
const MINUS = "\u2212";

// ---------------------------------------------------------------------------------------------
// Pure helpers (no Scriptable APIs — unit-tested under Node)
// ---------------------------------------------------------------------------------------------
function num(x) {
  if (x === null || x === undefined || x === "" || typeof x === "boolean") return null;
  const v = typeof x === "number" ? x : Number(x);
  return Number.isFinite(v) ? v : null;
}
function isObj(x) { return x !== null && typeof x === "object" && !Array.isArray(x); }
function setupOf(stock) { return isObj(stock) && isObj(stock.setup) ? stock.setup : {}; }
function statusMeta(status) { return STATUS[status] || { emoji: "⚪", label: String(status || "?"), color: C.muted }; }
function regimeMeta(regime) { return REGIME[regime] || { label: "Market", color: C.faint }; }
/** Earnings blackout (set by the scan): no new buys — and no buy notifications — until after the report. */
function isBlackout(stock) { return !!setupOf(stock).earnings_blackout; }
/** "12/24" from stock.earnings_date ("2026-12-24…"), read as a calendar date (no time-zone shift). */
function earningsMD(stock) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(isObj(stock) && stock.earnings_date ? stock.earnings_date : ""));
  return m ? Number(m[2]) + "/" + Number(m[3]) : null;
}

function grouped(v, nd) {
  const parts = Math.abs(v).toFixed(nd).split(".");
  parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return parts.join(".");
}
function money(x, nd) {
  const v = num(x);
  if (v === null) return "—";
  const digits = nd === undefined ? (Math.abs(v) >= 1 ? 2 : 4) : nd;
  return (v < 0 ? MINUS : "") + "$" + grouped(v, digits);
}
function pct(x, nd, sign) {
  const v = num(x);
  if (v === null) return "—";
  const body = Math.abs(v).toFixed(nd === undefined ? 1 : nd);
  const zero = Number(body) === 0;
  if (v < 0 && !zero) return MINUS + body + "%";
  return (sign !== false && v > 0 && !zero ? "+" : "") + body + "%";
}
function pctChange(price, prev) {
  const p = num(price), b = num(prev);
  return p === null || b === null || b === 0 ? null : (p - b) / b * 100;
}
function shortName(name) {
  return String(name || "").replace(/,?\s+(Inc\.?|Incorporated|Corp\.?|Corporation|Ltd\.?|Limited|plc|PLC|N\.V\.|S\.A\.|Holdings?,? Inc\.?|Co\.?)$/i, "").trim();
}

/** Live status from a price — the same rules as the watcher and the dashboard. */
function liveStatus(stock, price, approachPct) {
  const s = setupOf(stock);
  const base = String(s.status || "no_setup");
  const p = num(price);
  // no_setup / invalidated setups stay inactive until the next scan (the watcher ignores them)
  if (p === null || p <= 0 || base === "no_setup" || base === "invalidated") return base;
  const zl = num(s.zone_low), zh = num(s.zone_high), stop = num(s.stop);
  const trig = isObj(s.breakout) ? num(s.breakout.trigger) : null;
  const ap = num(approachPct) === null ? APPROACH_PCT : num(approachPct);
  if (zl === null || zh === null) return trig !== null && p >= trig ? "breakout" : base;
  if (p >= zl && p <= zh) return "in_zone";
  if (stop !== null && p < stop) return "invalidated";
  if (p < zl) return "below_zone";
  if (p <= zh * (1 + ap / 100)) return "near";
  if (trig !== null && p >= trig) return "breakout";
  return base === "extended" ? "extended" : "waiting";
}
/** % drop needed to reach the top of the zone (<= 0: in or below the zone). */
function liveDistance(stock, price) {
  const zh = num(setupOf(stock).zone_high), p = num(price);
  return zh === null || p === null || p <= 0 ? null : (p - zh) / p * 100;
}

/** Yahoo v8 chart JSON -> {price, prev_close, day_high, day_low, volume, time(ms), session_*} | null. */
function parseYahooChart(json) {
  const chart = isObj(json) && isObj(json.chart) ? json.chart : null;
  const res = chart && Array.isArray(chart.result) ? chart.result[0] : null;
  if (!isObj(res) || !isObj(res.meta)) return null;
  const m = res.meta;
  const ind = isObj(res.indicators) && Array.isArray(res.indicators.quote) && isObj(res.indicators.quote[0])
    ? res.indicators.quote[0] : {};
  const series = (k) => (Array.isArray(ind[k]) ? ind[k] : []).map(num).filter((v) => v !== null && v > 0);
  let price = num(m.regularMarketPrice);
  if (price === null) {
    const closes = series("close");
    price = closes.length ? closes[closes.length - 1] : null;
  }
  if (price === null || price <= 0) return null;
  let high = num(m.regularMarketDayHigh), low = num(m.regularMarketDayLow);
  const highs = series("high"), lows = series("low");
  if (high === null && highs.length) high = Math.max.apply(null, highs);
  if (low === null && lows.length) low = Math.min.apply(null, lows);
  let prev = num(m.chartPreviousClose);
  if (prev === null) prev = num(m.previousClose);
  const t = num(m.regularMarketTime);
  const reg = isObj(m.currentTradingPeriod) && isObj(m.currentTradingPeriod.regular) ? m.currentTradingPeriod.regular : {};
  return {
    price: price, prev_close: prev, day_high: high, day_low: low, volume: num(m.regularMarketVolume),
    time: t === null ? null : t * 1000,
    session_start: num(reg.start) === null ? null : num(reg.start) * 1000,
    session_end: num(reg.end) === null ? null : num(reg.end) * 1000,
  };
}

/** US/Eastern UTC offset in hours (fallback when Intl time zones are unavailable). */
function usEasternOffsetHours(date) {
  const d = date instanceof Date ? date : new Date(date);
  const y = d.getUTCFullYear();
  const nthSunday = (month, n) => {
    const first = new Date(Date.UTC(y, month, 1)).getUTCDay();
    return Date.UTC(y, month, 1 + ((7 - first) % 7) + (n - 1) * 7);
  };
  const start = nthSunday(2, 2) + 7 * 3600e3;   // 2:00 EST, second Sunday of March
  const end = nthSunday(10, 1) + 6 * 3600e3;    // 2:00 EDT, first Sunday of November
  return d.getTime() >= start && d.getTime() < end ? -4 : -5;
}
/** Trading-day key "YYYY-MM-DD" in New York. */
function etDateKey(date) {
  const d = date instanceof Date ? date : new Date(date);
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
    }).formatToParts(d);
    const get = (type) => (parts.find((p) => p.type === type) || {}).value;
    if (get("year") && get("month") && get("day")) return get("year") + "-" + get("month") + "-" + get("day");
  } catch (e) { /* fall through */ }
  return new Date(d.getTime() + usEasternOffsetHours(d) * 3600e3).toISOString().slice(0, 10);
}
function fmtET(value, opts) {
  const d = value instanceof Date ? value : new Date(value);
  if (isNaN(d.getTime())) return "—";
  try {
    return d.toLocaleString("en-US", Object.assign({ timeZone: "America/New_York" }, opts ||
      { weekday: "short", hour: "numeric", minute: "2-digit" }));
  } catch (e) {
    return new Date(d.getTime() + usEasternOffsetHours(d) * 3600e3).toISOString().slice(0, 16).replace("T", " ");
  }
}
function ago(thenMs, nowMs) {
  const s = Math.max(0, Math.round((nowMs - thenMs) / 1000));
  if (s < 90) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return m + "m ago";
  const h = Math.round(m / 60);
  if (h < 36) return h + "h ago";
  return Math.round(h / 24) + "d ago";
}

/** One row per pick: live price/status when a quote is available, else the scan's last close. */
function buildRows(watchlist, quotes, approachPct) {
  const stocks = isObj(watchlist) && Array.isArray(watchlist.stocks) ? watchlist.stocks.filter(isObj) : [];
  const qs = isObj(quotes) ? quotes : {};
  return sortRows(stocks.map((stock) => {
    const s = setupOf(stock);
    const ticker = String(stock.ticker || "?");
    const q = isObj(qs[ticker]) && num(qs[ticker].price) !== null && num(qs[ticker].price) > 0 ? qs[ticker] : null;
    const row = { ticker: ticker, name: String(stock.name || ""), rank: num(stock.rank), stock: stock, quote: q, live: !!q,
      blackout: isBlackout(stock), earnings: earningsMD(stock) };
    if (q) {
      const prev = num(q.prev_close) !== null ? num(q.prev_close) : num(stock.last_close);
      row.price = num(q.price);
      row.chg = pctChange(q.price, prev);
      row.status = liveStatus(stock, q.price, approachPct);
      row.dist = liveDistance(stock, q.price);
    } else {
      row.price = num(stock.last_close);
      row.chg = num(stock.chg_1d_pct);
      row.status = String(s.status || "no_setup");
      row.dist = num(s.distance_to_zone_pct);
    }
    return row;
  }));
}
function closeKey(row) {
  let g;
  if (row.blackout) g = 2; // can't be bought before earnings: after the actionable rows
  else if (row.status === "in_zone" || row.status === "breakout") g = 0;
  else if (row.dist === null) g = 3;
  else if (row.status === "invalidated" || row.status === "no_setup") g = 2;
  else g = 1;
  return [g, row.dist === null ? Infinity : row.dist, row.rank === null ? 999 : row.rank];
}
function sortRows(rows) {
  return rows.slice().sort((a, b) => {
    const ka = closeKey(a), kb = closeKey(b);
    for (let i = 0; i < ka.length; i++) {
      if (ka[i] < kb[i]) return -1;
      if (ka[i] > kb[i]) return 1;
    }
    return 0;
  });
}
/** Widget-sized status ("IN ZONE", "2.1% ↓", "🔥 ext", "🚀 BO"; "earn 12/24" in an earnings blackout). */
function shortStatus(row) {
  if (row.blackout) return row.earnings ? "earn " + row.earnings : "earnings";
  switch (row.status) {
    case "in_zone": return "IN ZONE";
    case "breakout": return "🚀 BO";
    case "extended": return "🔥 ext";
    case "below_zone": return "BELOW";
    case "invalidated": return "INVALID";
    case "no_setup": return "—";
    default: return row.dist !== null && row.dist > 0 ? row.dist.toFixed(1) + "% ↓" : "WAIT";
  }
}
/** Longer status for alerts and lists: spells out the earnings blackout. */
function statusText(row) {
  return row.blackout ? "earnings " + (row.earnings || "soon") + " — no buys" : shortStatus(row);
}
function rowEmoji(row) { return row.blackout ? "⛔" : statusMeta(row.status).emoji; }
function rowColor(row) { return row.blackout ? C.muted : statusMeta(row.status).color; }
function summaryLines(rows, max) {
  return rows.slice(0, max).map((r) => rowEmoji(r) + " " + r.ticker + " " + money(r.price) +
    " · " + statusText(r) + (r.live ? "" : " (last close)"));
}

function isFresh(quote, now) {
  return isObj(quote) && num(quote.time) !== null && etDateKey(quote.time) === etDateKey(now);
}
/** Projected full-day volume / 50-day average (null when unknown). */
function volumePace(stock, quote, now) {
  const ind = isObj(setupOf(stock).indicators) ? setupOf(stock).indicators : {};
  const avg = num(ind.avg_vol50), vol = isObj(quote) ? num(quote.volume) : null;
  const start = isObj(quote) ? num(quote.session_start) : null, end = isObj(quote) ? num(quote.session_end) : null;
  if (!avg || vol === null || start === null || end === null || end <= start) return null;
  const nowMs = now instanceof Date ? now.getTime() : Number(now);
  const frac = Math.min(1, Math.max(0, (nowMs - start) / (end - start)));
  return vol / Math.max(frac, 0.15) / avg;
}
/**
 * Which rows deserve a notification now: fresh (today's) live quote, in the zone on a tradeable
 * setup, or a breakout (volume pace confirmed when known). Never during an earnings blackout.
 * Deduped per New York trading day.
 */
function pickAlerts(rows, state, now) {
  const day = etDateKey(now);
  const sent = Object.assign({}, isObj(state) && state.day === day && isObj(state.sent) ? state.sent : {});
  const alerts = [];
  for (const r of rows) {
    if (!r.live || !isFresh(r.quote, now)) continue;
    const s = setupOf(r.stock);
    if (s.earnings_blackout) continue; // checked explicitly, whatever "tradeable" says
    let pace = null, ok = false;
    if (r.status === "in_zone") {
      ok = s.tradeable === true;
    } else if (r.status === "breakout") {
      pace = volumePace(r.stock, r.quote, now);
      const need = (isObj(s.breakout) && num(s.breakout.volume_mult)) || 1.5;
      ok = s.regime !== "downtrend" && (pace === null || pace >= need);
    }
    const key = r.ticker + ":" + r.status;
    if (!ok || sent[key]) continue;
    sent[key] = new Date(now).toISOString();
    alerts.push({ row: r, key: key, pace: pace });
  }
  return { alerts: alerts, state: { day: day, sent: sent } };
}
function alertText(item) {
  const r = item.row, s = setupOf(r.stock);
  if (r.status === "breakout") {
    const b = isObj(s.breakout) ? s.breakout : {};
    const need = num(b.volume_mult) || 1.5;
    return {
      title: "🚀 " + r.ticker + " breakout · " + money(r.price),
      body: "Above the buy-stop " + money(b.trigger) +
        (item.pace !== null && item.pace !== undefined ? " on " + item.pace.toFixed(1) + "× volume pace"
          : " — confirm volume ≥" + need + "× average") +
        "\nStop " + money(b.stop) + " · targets " + money(b.target1) + " / " + money(b.target2),
    };
  }
  const pos = isObj(r.stock.position) ? r.stock.position : {};
  const lines = [
    "Zone " + money(s.zone_low) + "–" + money(s.zone_high) + " · limit buy " + money(s.entry),
    "Stop " + money(s.stop) + " · targets " + money(s.target1) + " / " + money(s.target2),
  ];
  if (num(pos.shares)) {
    lines.push("Size ≈ " + Math.round(num(pos.shares)) + " sh (" + money(pos.cost, 0) + ")" +
      (num(pos.risk_dollars) !== null ? " · risk " + money(pos.risk_dollars, 0) : ""));
  }
  return { title: "🟢 " + r.ticker + " in the buy zone · " + money(r.price), body: lines.join("\n") };
}

function contentsURL(path) {
  return API + "/repos/" + OWNER + "/" + REPO + "/contents/" +
    String(path).split("/").map(encodeURIComponent).join("/") + "?ref=" + encodeURIComponent(BRANCH);
}
/** Public download URL — no token needed while the repository is public. */
function rawURL(path) {
  return RAW_BASE + String(path).split("/").map(encodeURIComponent).join("/");
}
function yahooURL(ticker) {
  return "https://query1.finance.yahoo.com/v8/finance/chart/" +
    encodeURIComponent(String(ticker).replace(/\./g, "-")) + "?range=1d&interval=5m";
}
function githubMessage(body) {
  try { const j = JSON.parse(body); return isObj(j) && j.message ? String(j.message) : ""; } catch (e) { return ""; }
}
function describeGitHubStatus(status, what, body, tokenless) {
  const thing = what ? "“" + what + "”" : "the file";
  if (tokenless && status === 404) {
    return "Couldn't read " + thing + " without a token (HTTP 404) — the repo is probably still private. " +
      "Make it public at " + SETTINGS_URL + " (Danger Zone → Change visibility), or add a token with “" +
      TOKEN_LABEL + "” (Contents: Read-only). If it's already public, the first scan hasn't run yet.";
  }
  if (tokenless && (status === 403 || status === 429)) {
    return "GitHub is limiting downloads right now (HTTP " + status + ") — try again in a few minutes.";
  }
  if (status === 401) return "GitHub rejected the token (expired or revoked). Choose “" + TOKEN_LABEL + "”.";
  if (status === 403) {
    return /rate limit/i.test(String(body || "")) ? "GitHub's API rate limit was hit — try again in a few minutes."
      : "The token isn't allowed to read " + thing + ". It needs Repository permissions → Contents: Read-only for " +
        OWNER + "/" + REPO + ".";
  }
  if (status === 404) {
    return thing + " wasn't found in " + OWNER + "/" + REPO + " (" + BRANCH + "). Either the first scan hasn't run " +
      "yet, or the token doesn't include this repository.";
  }
  if (status >= 500) return "GitHub is having trouble (HTTP " + status + "). Try again in a minute.";
  return "GitHub returned HTTP " + status + " for " + thing + ".";
}
function explainDispatch(status, body) {
  const msg = githubMessage(body);
  if (status === 401) return "GitHub rejected the token (expired or revoked). Choose “" + TOKEN_LABEL + "”.";
  if (status === 403) {
    return "This token can't start workflows. On GitHub: Settings → Developer settings → Fine-grained tokens → " +
      "your BuyZone token → Repository permissions → Actions: Read and write → Update. Then try again.\n" + TOKENS_URL;
  }
  if (status === 404) {
    return "Workflow “" + SCAN_WORKFLOW + "” wasn't found in " + OWNER + "/" + REPO + ", or the token doesn't " +
      "include that repository. (Starting scans also needs Actions: Read and write.)";
  }
  if (status === 422) {
    return "GitHub refused to start the scan: the workflow needs a “workflow_dispatch” trigger and the branch “" +
      BRANCH + "” must exist." + (msg ? "\n\nGitHub says: " + msg : "");
  }
  return "GitHub returned HTTP " + status + "." + (msg ? "\n\nGitHub says: " + msg : "");
}
function errorMessage(e) {
  return e && e.message ? String(e.message) : String(e);
}
/** GitHub refused access (e.g. the repo went private) rather than being unreachable. */
function isAccessError(e) {
  return !!e && (e.status === 401 || e.status === 403 || e.status === 404);
}
function staleReason(e) {
  return isAccessError(e) ? "Can't read repo (" + e.status + ")" : "Offline";
}
function quoteMap(quotes) {
  const out = {};
  for (const t of Object.keys(quotes || {})) {
    const q = quotes[t];
    const time = num(q.time);
    out[t] = {
      price: q.price, prev_close: q.prev_close, day_low: q.day_low, day_high: q.day_high, volume: q.volume,
      ts: time === null ? null : new Date(time).toISOString(),
    };
  }
  return out;
}
function escapeHTML(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" })[c]);
}
/** Plain fallback page when docs/index.html can't be loaded. */
function fallbackHTML(rows, note) {
  const body = rows.map((r) => {
    const s = setupOf(r.stock);
    return "<tr><td><b>" + escapeHTML(r.ticker) + "</b><small>" + escapeHTML(shortName(r.name)) + "</small></td>" +
      "<td>" + escapeHTML(money(r.price)) + (r.live ? "" : "*") + "</td>" +
      "<td style=\"color:" + rowColor(r) + "\">" + escapeHTML(rowEmoji(r) + " " + statusText(r)) + "</td>" +
      "<td>" + escapeHTML(money(s.zone_low) + "–" + money(s.zone_high)) + "<small>stop " + escapeHTML(money(s.stop)) +
      "</small></td></tr>";
  }).join("");
  return "<!doctype html><html><head><meta charset=\"utf-8\">" +
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1, viewport-fit=cover\">" +
    "<style>body{margin:0;padding:16px max(14px,env(safe-area-inset-right)) 32px max(14px,env(safe-area-inset-left));" +
    "font:16px/1.4 -apple-system,system-ui,sans-serif;background:#0d1117;color:#e6edf3}" +
    "h1{font-size:22px;margin:4px 0 6px}p{color:#8b949e;font-size:14px}table{width:100%;border-collapse:collapse}" +
    "th,td{text-align:left;padding:10px 4px;border-bottom:1px solid #2a3542;font-size:15px;vertical-align:top}" +
    "th{font-size:12px;color:#8b949e;text-transform:uppercase}small{display:block;color:#8b949e;font-size:12px}" +
    "</style></head><body><h1>🎯 BuyZone</h1><p>" + escapeHTML(note || "") + "</p><table><thead><tr><th>Stock</th>" +
    "<th>Price</th><th>Status</th><th>Zone</th></tr></thead><tbody>" + body + "</tbody></table>" +
    "<p>* last close (no live price)</p><p>" + escapeHTML(DISCLAIMER) + "</p></body></html>";
}

// ---------------------------------------------------------------------------------------------
// Scriptable I/O: Keychain, files, GitHub, Yahoo, notifications
// ---------------------------------------------------------------------------------------------
class GitHubError extends Error {
  constructor(status, body, what, tokenless) {
    super(describeGitHubStatus(status, what, body, tokenless));
    this.name = "GitHubError";
    this.status = status;
  }
}

function runURL(params) {
  const url = "scriptable:///run/" + encodeURIComponent(Script.name());
  const q = Object.keys(params || {}).map((k) => encodeURIComponent(k) + "=" + encodeURIComponent(params[k]));
  return q.length ? url + "?" + q.join("&") : url;
}
function getToken() {
  try {
    return Keychain.contains(KEYCHAIN_KEY) ? String(Keychain.get(KEYCHAIN_KEY) || "").trim() || null : null;
  } catch (e) {
    return null;
  }
}
function ghHeaders(token, accept) {
  return {
    Authorization: "Bearer " + token,
    Accept: accept || "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
  };
}
function statusOf(req) {
  return req && req.response ? num(req.response.statusCode) || 0 : 0;
}
async function fetchRawFile(path) {
  const req = new Request(rawURL(path));
  req.timeoutInterval = GITHUB_TIMEOUT_S;
  const text = await req.loadString();
  const status = statusOf(req);
  if (status !== 200) throw new GitHubError(status, text, path, true);
  return text;
}
/**
 * A file from the repo. Without a token: the public raw URL. With a token: the GitHub API (works
 * for a private repo too); if GitHub refuses the token, the public URL is tried before giving up.
 */
async function fetchRepoFile(path, token) {
  if (!token) return fetchRawFile(path);
  const req = new Request(contentsURL(path));
  req.headers = ghHeaders(token, "application/vnd.github.raw+json");
  req.timeoutInterval = GITHUB_TIMEOUT_S;
  const text = await req.loadString();
  const status = statusOf(req);
  if (status === 200) return text;
  const err = new GitHubError(status, text, path);
  if (status === 401 || status === 403 || status === 404) {
    try {
      return await fetchRawFile(path);
    } catch (e) { /* report the token problem */ }
  }
  throw err;
}

function dataPath(name) {
  const fm = FileManager.local();
  return fm.joinPath(fm.documentsDirectory(), name);
}
function readJSONFile(name) {
  try {
    const fm = FileManager.local(), path = dataPath(name);
    return fm.fileExists(path) ? JSON.parse(fm.readString(path)) : null;
  } catch (e) {
    return null;
  }
}
function writeJSONFile(name, value) {
  try {
    FileManager.local().writeString(dataPath(name), JSON.stringify(value));
    return true;
  } catch (e) {
    return false;
  }
}

/** Latest watchlist from GitHub; on failure the last good copy (flagged cached). */
async function loadWatchlist(token) {
  try {
    const wl = JSON.parse(await fetchRepoFile(WATCHLIST_PATH, token));
    if (!isObj(wl) || !Array.isArray(wl.stocks)) throw new Error(WATCHLIST_PATH + " has no stocks list.");
    const now = new Date();
    writeJSONFile(CACHE_FILE, { saved_at: now.toISOString(), watchlist: wl });
    return { wl: wl, cached: false, error: null, savedAt: now };
  } catch (e) {
    const c = readJSONFile(CACHE_FILE);
    if (isObj(c) && isObj(c.watchlist) && Array.isArray(c.watchlist.stocks)) {
      return { wl: c.watchlist, cached: true, error: e, savedAt: c.saved_at ? new Date(c.saved_at) : null };
    }
    throw e;
  }
}

async function fetchQuote(ticker) {
  const req = new Request(yahooURL(ticker));
  req.headers = { "User-Agent": USER_AGENT, Accept: "application/json" };
  req.timeoutInterval = QUOTE_TIMEOUT_S;
  const json = await req.loadJSON();
  const status = statusOf(req);
  return status && status !== 200 ? null : parseYahooChart(json);
}
/** {TICKER: quote} for every ticker that answered in time (failures are simply missing). */
async function fetchQuotes(tickers) {
  const list = Array.from(new Set((tickers || []).filter(Boolean).map(String)));
  const pairs = await Promise.all(list.map((t) => fetchQuote(t).then((q) => [t, q], () => [t, null])));
  const out = {};
  for (const pair of pairs) if (pair[1]) out[pair[0]] = pair[1];
  return out;
}

async function gather(token) {
  const res = await loadWatchlist(token);
  const tickers = res.wl.stocks.filter(isObj).map((s) => s.ticker).filter(Boolean);
  const quotes = await fetchQuotes(tickers);
  return {
    wl: res.wl, cached: res.cached, error: res.error, savedAt: res.savedAt, quotes: quotes,
    liveCount: Object.keys(quotes).length, now: new Date(), rows: buildRows(res.wl, quotes, APPROACH_PCT),
  };
}

/** Local notifications for stocks that newly reached the zone / broke out today. */
async function checkAndNotify(ctx) {
  const picked = pickAlerts(ctx.rows, readJSONFile(STATE_FILE), ctx.now);
  const sent = [];
  for (const item of picked.alerts) {
    const text = alertText(item);
    const n = new Notification();
    n.title = text.title;
    n.body = text.body;
    n.openURL = runURL({ open: item.row.ticker });
    n.threadIdentifier = "buyzone";
    n.identifier = "buyzone-" + picked.state.day + "-" + item.key;
    try {
      await n.schedule();
      sent.push(item.key);
    } catch (e) {
      delete picked.state.sent[item.key];
    }
  }
  writeJSONFile(STATE_FILE, picked.state);
  return sent;
}

// ---------------------------------------------------------------------------------------------
// Widgets
// ---------------------------------------------------------------------------------------------
function fmtTime(date) {
  try {
    const df = new DateFormatter();
    df.useNoDateStyle();
    df.useShortTimeStyle();
    return df.string(date);
  } catch (e) {
    return String(date.getHours()).padStart(2, "0") + ":" + String(date.getMinutes()).padStart(2, "0");
  }
}
function makeView(ctx) {
  const rows = ctx.rows;
  const market = isObj(ctx.wl.market) ? ctx.wl.market : {};
  const active = rows.filter((r) => !r.blackout);
  const nIn = active.filter((r) => r.status === "in_zone").length;
  const nNear = active.filter((r) => r.status === "near").length;
  const nBo = active.filter((r) => r.status === "breakout").length;
  const nBk = rows.length - active.length;
  const nowMs = ctx.now.getTime();
  const nextSession = String(ctx.wl.next_session || "");
  const oldScan = nextSession && nextSession < etDateKey(ctx.now);
  let footer;
  if (ctx.cached) footer = "⚠︎ " + staleReason(ctx.error) + " — saved list from " + (ctx.savedAt ? ago(ctx.savedAt.getTime(), nowMs) : "earlier");
  else if (!ctx.liveCount) footer = "⚠︎ No live prices — showing last close";
  else if (oldScan) footer = "⚠︎ Scan is old (" + String(ctx.wl.asof || "?") + ") — run a scan";
  else footer = "Scan " + fmtET(ctx.wl.generated_at) + " ET · " + ctx.liveCount + "/" + rows.length + " live";
  const bits = [regimeMeta(market.regime).label, nIn + " in zone"];
  if (nNear) bits.push(nNear + " near");
  if (nBo) bits.push(nBo + " breakout");
  if (nBk) bits.push(nBk + " ⛔ earnings");
  return {
    rows: rows, nIn: nIn, regime: market.regime, warn: !!(ctx.cached || !ctx.liveCount || oldScan),
    timeText: (ctx.cached ? "⚠︎ " : "") + fmtTime(ctx.now), subtitle: bits.join(" · "), footer: footer,
  };
}
function wFont(size, weight) {
  if (weight === "bold") return Font.boldSystemFont(size);
  if (weight === "semibold") return Font.semiboldSystemFont(size);
  if (weight === "medium") return Font.mediumSystemFont(size);
  return Font.systemFont(size);
}
function addText(parent, str, size, weight, hex, minScale) {
  const t = parent.addText(String(str));
  t.font = wFont(size, weight);
  t.textColor = new Color(hex || C.text);
  t.lineLimit = 1;
  t.minimumScaleFactor = minScale || 0.6;
  return t;
}
function baseWidget(padding) {
  const w = new ListWidget();
  const g = new LinearGradient();
  g.colors = [new Color(C.bg1), new Color(C.bg2)];
  g.locations = [0, 1];
  g.startPoint = new Point(0, 0);
  g.endPoint = new Point(1, 1);
  w.backgroundGradient = g;
  w.setPadding(padding, padding, padding, padding);
  w.url = runURL();
  w.refreshAfterDate = new Date(Date.now() + REFRESH_MINUTES * 60e3);
  return w;
}
function accessoryWidget() {
  const w = new ListWidget();
  w.addAccessoryWidgetBackground = true;
  w.url = runURL();
  w.refreshAfterDate = new Date(Date.now() + REFRESH_MINUTES * 60e3);
  return w;
}
function addHeader(w, view, size) {
  const h = w.addStack();
  h.layoutHorizontally();
  h.centerAlignContent();
  h.spacing = 4;
  addText(h, "BuyZone", size, "bold", C.text, 0.8);
  addText(h, "●", size - 4, "bold", regimeMeta(view.regime).color, 1);
  h.addSpacer();
  addText(h, view.timeText, size - 3, "medium", view.warn ? C.yellow : C.muted, 0.7);
}
/** One compact line: emoji · ticker · price · change … short status (tap → dashboard at the stock). */
function addRow(w, r, size, withChange) {
  const line = w.addStack();
  line.layoutHorizontally();
  line.centerAlignContent();
  line.spacing = 6;
  line.url = runURL({ open: r.ticker });
  addText(line, rowEmoji(r), size - 2, null, C.text, 1);
  const tk = line.addStack();
  tk.size = new Size(Math.round(size * 4), 0);
  addText(tk, r.ticker, size, "bold", C.text, 0.6);
  tk.addSpacer();
  addText(line, money(r.price), size, "semibold", r.live ? C.text : C.muted, 0.7);
  if (withChange && r.chg !== null) addText(line, pct(r.chg, 1), size - 3, "medium", r.chg >= 0 ? C.green : C.red, 0.7);
  line.addSpacer();
  addText(line, shortStatus(r), size - 1, "semibold", rowColor(r), 0.6);
}
function buildSmall(view) {
  const w = baseWidget(12);
  addHeader(w, view, 14);
  w.addSpacer(6);
  view.rows.slice(0, 3).forEach((r, i) => {
    if (i) w.addSpacer(4);
    const a = w.addStack();
    a.layoutHorizontally();
    a.centerAlignContent();
    a.spacing = 4;
    addText(a, rowEmoji(r), 11, null, C.text, 1);
    addText(a, r.ticker, 14, "bold", C.text, 0.7);
    a.addSpacer();
    addText(a, money(r.price), 13, "semibold", r.live ? C.text : C.muted, 0.7);
    const b = w.addStack();
    b.layoutHorizontally();
    addText(b, shortStatus(r), 11, "semibold", rowColor(r), 0.7);
    b.addSpacer();
    if (r.chg !== null) addText(b, pct(r.chg, 1), 11, "medium", r.chg >= 0 ? C.green : C.red, 0.7);
  });
  if (!view.rows.length) addText(w, "No picks yet", 12, null, C.muted);
  w.addSpacer();
  return w;
}
function buildMedium(view) {
  const w = baseWidget(12);
  addHeader(w, view, 14);
  w.addSpacer(6);
  view.rows.slice(0, 5).forEach((r, i) => {
    if (i) w.addSpacer(3);
    addRow(w, r, 13, true);
  });
  if (!view.rows.length) addText(w, "No picks yet — run a scan", 12, null, C.muted);
  w.addSpacer();
  return w;
}
function buildLarge(view) {
  const w = baseWidget(14);
  addHeader(w, view, 15);
  w.addSpacer(2);
  addText(w, view.subtitle, 11, "medium", C.muted, 0.7);
  w.addSpacer(8);
  view.rows.slice(0, 10).forEach((r, i) => {
    if (i) w.addSpacer(5);
    addRow(w, r, 14, true);
  });
  if (!view.rows.length) addText(w, "No picks yet — run a scan", 12, null, C.muted);
  w.addSpacer();
  addText(w, view.footer, 10, null, view.warn ? C.yellow : C.faint, 0.7);
  return w;
}
function buildRectangular(view) {
  const w = accessoryWidget();
  addText(w, "🎯 BuyZone · " + view.nIn + " in zone", 13, "bold", C.white, 0.7);
  view.rows.slice(0, 2).forEach((r) => {
    addText(w, rowEmoji(r) + " " + r.ticker + " " + money(r.price) + " " + shortStatus(r), 12, "medium", C.white, 0.6);
  });
  return w;
}
function buildWidget(family, view) {
  if (family === "small") return buildSmall(view);
  if (family === "large" || family === "extraLarge") return buildLarge(view);
  if (family === "accessoryRectangular") return buildRectangular(view);
  if (family === "accessoryInline") {
    const w = accessoryWidget();
    const top = view.rows[0];
    addText(w, top ? "🎯 " + top.ticker + " " + shortStatus(top) : "🎯 BuyZone", 12, null, C.white, 0.7);
    return w;
  }
  if (family === "accessoryCircular") {
    const w = accessoryWidget();
    addText(w, String(view.nIn), 22, "bold", C.white, 0.6).centerAlignText();
    addText(w, "in zone", 9, null, C.white, 0.6).centerAlignText();
    return w;
  }
  return buildMedium(view);
}
function buildMessageWidget(family, title, body) {
  const accessory = String(family || "").indexOf("accessory") === 0;
  const w = accessory ? accessoryWidget() : baseWidget(14);
  addText(w, title, accessory ? 13 : 15, "bold", accessory ? C.white : C.text, 0.7);
  w.addSpacer(4);
  const t = addText(w, body, accessory ? 11 : 13, null, accessory ? C.white : C.muted, 0.6);
  t.lineLimit = accessory ? 2 : 5;
  if (!accessory) w.addSpacer();
  return w;
}

async function runWidget(family) {
  const fam = family || "medium";
  const result = { mode: "widget", family: fam, sent: [] };
  let widget;
  try {
    const ctx = await gather(getToken());
    widget = buildWidget(fam, makeView(ctx));
    result.rows = ctx.rows.map((r) => r.ticker + ":" + r.status);
    result.cached = ctx.cached;
    result.live = ctx.liveCount;
    try {
      result.sent = await checkAndNotify(ctx);
    } catch (e) {
      result.notifyError = errorMessage(e);
    }
  } catch (e) {
    result.error = errorMessage(e);
    widget = buildMessageWidget(fam, "BuyZone ⚠︎", result.error);
  }
  Script.setWidget(widget);
  Script.complete();
  result.widget = widget;
  return result;
}

// ---------------------------------------------------------------------------------------------
// App (tap the widget or run the script)
// ---------------------------------------------------------------------------------------------
async function showAlert(title, message, buttons) {
  const a = new Alert();
  a.title = title;
  a.message = message;
  (buttons && buttons.length ? buttons : ["OK"]).forEach((b) => a.addAction(b));
  return a.present();
}
/**
 * Ask for a fine-grained token. kind: "scan" (Run scan was tapped without one), "add" or "update".
 * Returns { choice: "save" | "create" | "github" | "remove" | "cancel", token }.
 */
async function promptForToken(kind) {
  const forScan = kind === "scan";
  const a = new Alert();
  a.title = forScan ? "🔄 Run scan needs a GitHub token" : "🔑 GitHub token (only for Run scan)";
  a.message = (forScan
    ? "Everything else works without a token (the repo is public), but starting a scan asks GitHub to run " +
      "the workflow for you — that needs a token.\n\n"
    : "BuyZone reads the public repo without a token. A token is only needed for “Run full scan” " +
      "(or if the repo is made private).\n\n") +
    "Create a fine-grained token:\n" +
    "• Repository access: Only select repositories → " + REPO + "\n" +
    "• Repository permissions → Actions: Read and write\n" +
    "• Contents: Read-only\n\n" +
    "Paste it below — it stays in this iPhone's Keychain.";
  a.addSecureTextField("github_pat_…", "");
  const actions = [[forScan ? "Save & start scan" : "Save", "save"], ["Create a token on GitHub", "create"]];
  if (forScan) actions.push(["Start it on GitHub instead", "github"]);
  if (kind === "update") actions.push(["Remove saved token", "remove"]);
  actions.forEach((x) => a.addAction(x[0]));
  a.addCancelAction("Cancel");
  const idx = await a.present();
  const choice = idx >= 0 && idx < actions.length ? actions[idx][1] : "cancel";
  if (choice === "create") Safari.open(TOKEN_URL);
  if (choice === "github") Safari.open(REPO_URL + "/actions/workflows/" + SCAN_WORKFLOW);
  if (choice === "remove") Keychain.remove(KEYCHAIN_KEY);
  const token = choice === "save" ? String(a.textFieldValue(0) || "").trim() : "";
  if (token) Keychain.set(KEYCHAIN_KEY, token);
  return { choice: choice, token: token || null };
}
async function verifyToken(token) {
  const req = new Request(API + "/repos/" + OWNER + "/" + REPO);
  req.headers = ghHeaders(token);
  req.timeoutInterval = GITHUB_TIMEOUT_S;
  try {
    await req.loadString();
  } catch (e) {
    return "Saved. Couldn't reach GitHub to check it (" + errorMessage(e) + ").";
  }
  const status = statusOf(req);
  if (status === 200) return "Saved ✓ GitHub accepted the token — “Run full scan” will use it.";
  return "Saved, but GitHub says: " + describeGitHubStatus(status, OWNER + "/" + REPO);
}

async function openDashboard(token, focus) {
  let htmlError = null, dataError = null;
  const both = await Promise.all([
    fetchRepoFile(DASHBOARD_PATH, token).catch((e) => { htmlError = e; return null; }),
    gather(token).catch((e) => { dataError = e; return null; }),
  ]);
  const html = both[0], ctx = both[1];
  if (!html && !ctx) throw htmlError || dataError;
  const quotes = ctx ? quoteMap(ctx.quotes) : {};
  const wv = new WebView();
  if (html) {
    await wv.loadHTML(html);
    await wv.evaluateJavaScript("window.BuyZone && window.BuyZone.applyQuotes(" + JSON.stringify(quotes) + ")");
    if (focus) {
      await wv.evaluateJavaScript("window.BuyZone && window.BuyZone.open && window.BuyZone.open(" +
        JSON.stringify(String(focus)) + ")");
    }
  } else {
    await wv.loadHTML(fallbackHTML(ctx.rows, "Dashboard page unavailable (" + errorMessage(htmlError) + ") — basic view."));
  }
  // links (GitHub charts, issues, settings) open in Safari / the GitHub app instead of inside the viewer
  wv.shouldAllowRequest = (req) => {
    const url = String((req && req.url) || "");
    if (/^https?:\/\//i.test(url)) {
      Safari.open(url);
      return false;
    }
    return true;
  };
  await wv.present(true);
  return { html: !!html, live: Object.keys(quotes).length, cached: !!(ctx && ctx.cached) };
}

function checkSummary(ctx, sent) {
  const lines = [];
  if (ctx.cached) {
    lines.push(isAccessError(ctx.error) ? "⚠︎ Using the saved watchlist. " + errorMessage(ctx.error)
      : "⚠︎ GitHub unreachable — using the saved watchlist.");
  }
  if (!ctx.liveCount) lines.push("⚠︎ Live prices unavailable — showing last close.");
  return lines.concat(summaryLines(ctx.rows, 10), ["", sent.length
    ? "🔔 " + sent.length + " new alert" + (sent.length > 1 ? "s" : "") + " sent."
    : "No new alerts."]).join("\n");
}
async function runCheck(token, silent) {
  const ctx = await gather(token);
  const sent = await checkAndNotify(ctx);
  const text = checkSummary(ctx, sent);
  if (!silent) await showAlert("🔔 BuyZone check", text);
  return { sent: sent, text: text, rows: ctx.rows.map((r) => r.ticker + ":" + r.status) };
}

async function dispatchScan(token) {
  const req = new Request(API + "/repos/" + OWNER + "/" + REPO + "/actions/workflows/" +
    encodeURIComponent(SCAN_WORKFLOW) + "/dispatches");
  req.method = "POST";
  req.headers = Object.assign(ghHeaders(token), { "Content-Type": "application/json" });
  req.body = JSON.stringify({ ref: BRANCH });
  req.timeoutInterval = GITHUB_TIMEOUT_S;
  let body = "";
  try {
    body = await req.loadString();
  } catch (e) {
    return { ok: false, status: 0, message: "Couldn't reach GitHub: " + errorMessage(e) };
  }
  const status = statusOf(req);
  if (status === 204 || status === 200) {
    return { ok: true, status: status, message: "Scan started ✓\nIt usually takes 5–15 minutes; the widget and " +
      "dashboard update when it finishes." };
  }
  return { ok: false, status: status, message: explainDispatch(status, body) };
}

function scriptPath() {
  if (typeof module !== "undefined" && module && typeof module.filename === "string" && module.filename) {
    return module.filename;
  }
  const fm = FileManager.local();
  return fm.joinPath(fm.documentsDirectory(), Script.name() + ".js");
}
function inDir(path, dir) {
  const norm = (p) => String(p || "").replace(/^\/private(?=\/)/, "").replace(/\/+$/, "");
  const d = norm(dir);
  return !!d && (norm(path) + "/").indexOf(d + "/") === 0;
}
/** The FileManager owning `path`: iCloud when the script lives in iCloud Drive, else local. */
function fileManagerFor(path) {
  try {
    const icloud = FileManager.iCloud();
    if (inDir(path, icloud.documentsDirectory())) return icloud;
  } catch (e) { /* iCloud Drive is off */ }
  return FileManager.local();
}
async function updateScript(token) {
  const code = await fetchRepoFile(SCRIPT_PATH, token);
  if (code.indexOf("KEYCHAIN_KEY") < 0 || code.indexOf("async function main") < 0) {
    throw new Error("The downloaded " + SCRIPT_PATH + " doesn't look like BuyZone — nothing was changed.");
  }
  const target = scriptPath();
  const fm = fileManagerFor(target);
  let current = null;
  try {
    current = fm.fileExists(target) ? fm.readString(target) : null;
  } catch (e) {
    current = null;
  }
  if (current === code) return { updated: false, path: target, message: "Already up to date ✓" };
  fm.writeString(target, code);
  return { updated: true, path: target, message: "Updated ✓ Close this and run BuyZone again to use the new version." };
}

function sheetMessage() {
  const c = readJSONFile(CACHE_FILE);
  const wl = isObj(c) && isObj(c.watchlist) ? c.watchlist : null;
  if (!wl || !Array.isArray(wl.stocks)) return "Your top-10 sub-$10 watchlist with live buy zones.";
  const inZone = wl.stocks.filter((s) => setupOf(s).status === "in_zone" && !isBlackout(s)).map((s) => s.ticker);
  const market = isObj(wl.market) ? wl.market : {};
  return "Last scan " + fmtET(wl.generated_at) + " ET · " + regimeMeta(market.regime).label + "\n" +
    (inZone.length ? "🟢 In zone at the close: " + inZone.join(", ") : "Nothing in the zone at the close.");
}

async function runApp(params) {
  const result = { mode: "app" };
  let token = getToken();
  if (params.open) {
    result.action = "dashboard";
    try {
      result.dashboard = await openDashboard(token, String(params.open));
    } catch (e) {
      result.error = errorMessage(e);
      await showAlert("BuyZone ⚠︎", result.error);
    }
    return result;
  }
  const actions = [
    ["📊 Open dashboard", "dashboard"],
    ["🔔 Check now", "check"],
    ["🔄 Run full scan now", "scan"],
    ["⬆️ Update this script", "update"],
    [TOKEN_LABEL, "token"],
  ];
  const sheet = new Alert();
  sheet.title = "🎯 BuyZone";
  sheet.message = sheetMessage();
  actions.forEach((a) => sheet.addAction(a[0]));
  sheet.addCancelAction("Cancel");
  const idx = await sheet.presentSheet();
  result.action = idx >= 0 && idx < actions.length ? actions[idx][1] : "cancel";
  try {
    if (result.action === "dashboard") {
      result.dashboard = await openDashboard(token);
    } else if (result.action === "check") {
      result.check = await runCheck(token, false);
    } else if (result.action === "scan") {
      if (!token) {
        const p = await promptForToken("scan");
        token = p.token;
        result.tokenPrompt = p.choice;
        if (p.token) result.newToken = true;
      }
      if (token) {
        const r = await dispatchScan(token);
        result.scan = r;
        const pick = await showAlert(r.ok ? "🔄 Scan started" : "Couldn't start the scan", r.message,
          ["OK", "Open GitHub Actions"]);
        if (pick === 1) Safari.open(REPO_URL + "/actions/workflows/" + SCAN_WORKFLOW);
      } else {
        result.scan = { ok: false, status: 0, message: "Scan not started — no GitHub token." };
      }
    } else if (result.action === "update") {
      const r = await updateScript(token);
      result.update = r;
      await showAlert("⬆️ BuyZone", r.message);
    } else if (result.action === "token") {
      const p = await promptForToken(token ? "update" : "add");
      result.tokenPrompt = p.choice;
      result.tokenUpdated = !!p.token;
      result.tokenRemoved = p.choice === "remove";
      if (p.token) await showAlert("🔑 GitHub token", await verifyToken(p.token));
      else if (result.tokenRemoved) {
        await showAlert("🔑 GitHub token", "Removed. BuyZone keeps working without a token; only “Run full scan” needs one.");
      }
    }
  } catch (e) {
    result.error = errorMessage(e);
    await showAlert("BuyZone ⚠︎", result.error);
  }
  return result;
}

/** Shortcuts automation / ?mode=check: silent check-and-notify, never shows UI. */
async function runSilentCheck() {
  const result = { mode: "check" };
  try {
    Object.assign(result, await runCheck(getToken(), true));
  } catch (e) {
    result.error = errorMessage(e);
    result.text = "BuyZone check failed: " + result.error;
  }
  Script.setShortcutOutput(result.text);
  Script.complete();
  return result;
}

// Shortcuts may hand "check" over as text, a list, a dictionary or via the "Texts" field.
function isCheckRequest(a, params) {
  const sp = a.shortcutParameter;
  const words = [params.mode].concat(Array.isArray(sp) ? sp : isObj(sp) ? [sp.mode] : [sp],
    Array.isArray(a.plainTexts) ? a.plainTexts : []);
  return words.some((w) => typeof w === "string" && w.trim().toLowerCase() === "check");
}

async function main() {
  const a = typeof args !== "undefined" && args ? args : {};
  const cfg = typeof config !== "undefined" && config ? config : {};
  const params = isObj(a.queryParameters) ? a.queryParameters : {};
  if (cfg.runsInWidget || cfg.runsInAccessoryWidget) return runWidget(cfg.widgetFamily);
  if (isCheckRequest(a, params)) return runSilentCheck();
  try {
    return await runApp(params);
  } finally {
    Script.complete();
  }
}

// Scriptable also defines `module.exports`, so only export under Node (unit tests); run otherwise.
const IS_NODE = typeof process !== "undefined" && !!(process.versions && process.versions.node);
if (IS_NODE && typeof module !== "undefined" && module.exports) {
  module.exports = {
    OWNER, REPO, BRANCH, WATCHLIST_PATH, DASHBOARD_PATH, SCRIPT_PATH, SCAN_WORKFLOW, APPROACH_PCT, KEYCHAIN_KEY,
    CACHE_FILE, STATE_FILE, STATUS, RAW_BASE, TOKEN_LABEL,
    num, money, pct, pctChange, shortName, liveStatus, liveDistance, parseYahooChart, usEasternOffsetHours,
    etDateKey, ago, buildRows, closeKey, sortRows, shortStatus, statusText, rowEmoji, isBlackout, earningsMD,
    summaryLines, isFresh, volumePace, pickAlerts, alertText, contentsURL, rawURL, yahooURL, describeGitHubStatus,
    explainDispatch, quoteMap, escapeHTML, fallbackHTML, inDir, isCheckRequest, main,
  };
} else {
  await main();
}
