/* BuyZone dashboard: renders the embedded watchlist JSON and applies live quotes.
   Vanilla JS, no dependencies, no network access. Public API (used by the Scriptable app):
     window.BuyZone.applyQuotes({TICKER: {price, day_low, day_high, prev_close, ts, market_state} | number})
   Quotes set on window.BUYZONE_LIVE before this script runs are applied at start-up.
   window.BuyZone.orders() lists the paper limit orders for the next session (with share counts). */
(function () {
  "use strict";

  var SVGNS = "http://www.w3.org/2000/svg";
  var MINUS = "\u2212";
  var NEAR_PCT = 3;
  var STATUS = {
    in_zone: ["🟢", "In zone"], near: ["👀", "Near"], breakout: ["🚀", "Breakout"],
    waiting: ["⏳", "Waiting"], below_zone: ["🟡", "Below zone"], extended: ["🔥", "Extended"],
    invalidated: ["🔴", "Invalidated"], no_setup: ["⚪", "No setup"]
  };
  var FILTERS = [
    { id: "all", label: "All", hint: "All picks" },
    { id: "in_zone", label: "In zone", hint: "Price is inside the buy zone" },
    { id: "near", label: "Near", wide: " (<3%)", hint: "Less than 3% above the buy zone" },
    { id: "waiting", label: "Waiting", hint: "Above the zone — waiting for a dip" },
    { id: "other", label: "Other", hint: "Below zone, extended, breakout, invalid or no setup" }
  ];
  var REGIME = { risk_on: "Risk-on", neutral: "Neutral", risk_off: "Risk-off" };
  var LEVEL_NAMES = {
    EMA20: "20-day EMA", SMA50: "50-day average", SMA200: "200-day average",
    AVWAP_LOW: "Anchored VWAP (from low)", AVWAP_SWING: "Anchored VWAP (swing)", SWING_LOW: "Swing low",
    BREAKOUT_RETEST: "Breakout retest", POC: "Volume point of control", HVN: "High-volume node",
    SWING_HIGH: "Swing high", HIGH_52W: "52-week high"
  };
  var ALERT_ICON = { buy_zone: "🟢", filled: "✅", approaching: "👀", breakout: "🚀", invalidated: "🔴", target: "🎯", stop: "🛑", unusual: "⚠️" };

  /* ---------- tiny utils ---------- */
  function isObj(x) { return x !== null && typeof x === "object" && !Array.isArray(x); }
  function arr(x) { return Array.isArray(x) ? x : []; }
  function obj(x) { return isObj(x) ? x : {}; }
  function num(x) {
    if (x === null || x === undefined || x === "" || typeof x === "boolean") return null;
    var v = typeof x === "number" ? x : Number(x);
    return isFinite(v) ? v : null;
  }
  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }
  function grouped(v, nd) {
    var parts = Math.abs(v).toFixed(nd).split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return parts.join(".");
  }
  function money(x, nd) {
    var v = num(x);
    if (v === null) return "—";
    if (nd === undefined) nd = Math.abs(v) >= 1 ? 2 : 4;
    return (v < 0 ? MINUS : "") + "$" + grouped(v, nd);
  }
  function pct(x, nd, sign) {
    var v = num(x);
    if (v === null) return "—";
    if (nd === undefined) nd = 1;
    var body = Math.abs(v).toFixed(nd), zero = Number(body) === 0;
    if (v < 0 && !zero) return MINUS + body + "%";
    return (sign !== false && v > 0 && !zero ? "+" : "") + body + "%";
  }
  function signed(x, nd, suffix) {
    var v = num(x);
    if (v === null) return "—";
    if (nd === undefined) nd = 2;
    var body = Math.abs(v).toFixed(nd), zero = Number(body) === 0;
    return (zero ? "" : v < 0 ? MINUS : "+") + body + (suffix || "");
  }
  function fx(x, nd) { var v = num(x); return v === null ? "—" : (v < 0 ? MINUS : "") + grouped(v, nd); }
  function ratioPct(x) {
    var v = num(x);
    if (v === null) return "—";
    return Math.round(Math.abs(v) <= 1 ? v * 100 : v) + "%";
  }
  function compact(x, prefix) {
    var v = num(x);
    if (v === null) return "—";
    var units = [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]];
    for (var i = 0; i < units.length; i++) {
      if (Math.abs(v) >= units[i][0]) {
        var q = v / units[i][0];
        return (prefix || "") + (Math.abs(q) < 100 ? q.toFixed(1) : q.toFixed(0)) + units[i][1];
      }
    }
    return (prefix || "") + v.toFixed(0);
  }
  function tone(x) { var v = num(x); return v === null || Math.abs(v) < 1e-9 ? "flat" : v > 0 ? "up" : "down"; }
  function humanize(code) {
    var s = String(code || "").replace(/_/g, " ").trim();
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
  }
  function shortName(name) {
    var s = String(name || "").replace(/\s+/g, " ").trim();
    var re = /(,?\s+(inc\.?|incorporated|corp\.?|corporation|co\.?|company|ltd\.?|limited|plc|llc|l\.?p\.?|n\.?v\.?|s\.?a\.?|se|ag|class [a-c]|common stock|ordinary shares|ads|adr))+\s*$/i;
    var out = s.replace(re, "").replace(/[\s,]+$/, "");
    return out || s;
  }
  function setupOf(stock) { return obj(stock.setup); }
  /* Earnings blackout (set by the scan): no new buys and no buy alerts until after the report. */
  function isBlackout(stock) { return !!setupOf(stock).earnings_blackout; }
  function byRank(a, b) { return (num(a.rank) || 999) - (num(b.rank) || 999); }
  /* Shares for a limit order, exactly like tradebot/schema.py position_size: risk-based, capped by the
     max position size; the epsilon keeps float noise from flooring 100 / (3.48 - 3.28) to 499. */
  function positionShares(entry, stop, account) {
    var e = num(entry), s = num(stop), a = obj(account);
    var size = num(a.size), risk = num(a.risk_per_trade_pct), maxPct = num(a.max_position_pct);
    if (!e || !s || e <= s || e <= 0 || !size || risk === null || maxPct === null) return null;
    var riskDollars = size * risk / 100;
    var shares = Math.floor(riskDollars / (e - s) + 1e-9);
    var maxShares = Math.floor(size * maxPct / 100 / e + 1e-9);
    shares = Math.max(0, Math.min(shares, maxShares));
    return shares > 0 ? shares : null;
  }

  /* ---------- time ---------- */
  function parseTs(x) {
    if (x === null || x === undefined || x === "") return null;
    var d;
    if (typeof x === "number") d = new Date(x < 1e12 ? x * 1000 : x);
    else d = new Date(String(x));
    return isNaN(d.getTime()) ? null : d;
  }
  function inET(d, opts) {
    var o = { timeZone: "America/New_York" };
    for (var k in opts) o[k] = opts[k];
    try { return d.toLocaleString("en-US", o); } catch (e) { delete o.timeZone; return d.toLocaleString("en-US", o); }
  }
  function fmtET(d, withDay) {
    if (!d) return "—";
    var opts = { hour: "numeric", minute: "2-digit" };
    if (withDay) { opts.weekday = "short"; opts.month = "short"; opts.day = "numeric"; }
    return inET(d, opts) + " ET";
  }
  function etDate(d) {
    try {
      var parts = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(d);
      var o = {};
      parts.forEach(function (p) { o[p.type] = p.value; });
      return o.year + "-" + o.month + "-" + o.day;
    } catch (e) { return d.toISOString().slice(0, 10); }
  }
  function fmtDay(s) {
    if (!s) return "—";
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s));
    if (!m) return String(s);
    var d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], 12));
    try { return d.toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short", month: "short", day: "numeric" }); }
    catch (e) { return String(s).slice(0, 10); }
  }
  var WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  /* "2026-12-21" -> "Mon 12/21" (calendar date, no time-zone shift) */
  function mdDay(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s || ""));
    if (!m) return s ? String(s) : "";
    var d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], 12));
    return WEEKDAYS[d.getUTCDay()] + " " + (+m[2]) + "/" + (+m[3]);
  }
  function ago(d) {
    var s = (Date.now() - d.getTime()) / 1000;
    if (s < 90) return "just now";
    var m = Math.round(s / 60);
    if (m < 60) return m + "m ago";
    var h = Math.round(m / 60);
    if (h < 36) return h + "h ago";
    return Math.round(h / 24) + "d ago";
  }

  /* ---------- DOM helpers ---------- */
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function svgEl(tag, attrs) {
    var n = document.createElementNS(SVGNS, tag);
    for (var k in attrs) n.setAttribute(k, String(attrs[k]));
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function $(id) { return document.getElementById(id); }
  function kv(rows) {
    var dl = el("dl", "kv");
    rows.forEach(function (r) { dl.appendChild(el("dt", "", r[0])); dl.appendChild(el("dd", r[2] || "", r[1])); });
    return dl;
  }
  function bullets(items) {
    var ul = el("ul", "bul");
    items.forEach(function (t) { ul.appendChild(el("li", "", t)); });
    return ul;
  }
  function tiles(items) {
    var box = el("div", "tiles");
    items.forEach(function (t) {
      var tile = el("div", "tile");
      tile.appendChild(el("span", "l", t[0]));
      tile.appendChild(el("span", "v " + (t[2] || ""), t[1]));
      box.appendChild(tile);
    });
    return box;
  }
  function block(title, body, cls) {
    var d = el("div", cls || "");
    d.appendChild(el("h4", "", title));
    d.appendChild(body);
    return d;
  }
  function safeRepo(u) {
    return typeof u === "string" && /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(u) ? u : null;
  }
  function link(href, text) {
    var a = el("a", "btn", text);
    a.href = href;
    return a;
  }

  /* ---------- data ---------- */
  function readData() {
    var node = document.getElementById("buyzone-data");
    try {
      var d = JSON.parse(node ? node.textContent || "{}" : "{}");
      return isObj(d) ? d : {};
    } catch (e) { return {}; }
  }
  var DATA = readData();
  var WL = obj(DATA.watchlist);
  var LEDGER = isObj(DATA.ledger) ? DATA.ledger : null;
  var ALERTS = arr(DATA.alerts).filter(isObj);
  var APPROACH = num(DATA.approach_pct);
  if (APPROACH === null) APPROACH = 1.5;
  var REPO = safeRepo(DATA.repo_url);
  var STOCKS = arr(WL.stocks).filter(function (s) { return isObj(s) && s.ticker; }).sort(byRank);

  var state = { filter: "all", sort: "rank", live: {}, liveTs: null, liveState: null };
  var cards = [];
  var byTicker = {};

  /* ---------- live status (same rules as the watcher / Scriptable widget) ---------- */
  function liveStatus(stock, price) {
    var s = setupOf(stock);
    var base = String(s.status || "no_setup");
    var p = num(price);
    // like the watcher: no_setup / invalidated setups are inactive until the next scan
    if (p === null || p <= 0 || base === "no_setup" || base === "invalidated") return base;
    var zl = num(s.zone_low), zh = num(s.zone_high), stop = num(s.stop);
    var trig = isObj(s.breakout) ? num(s.breakout.trigger) : null;
    if (zl === null || zh === null) return trig !== null && p >= trig ? "breakout" : base;
    if (p >= zl && p <= zh) return "in_zone";
    if (stop !== null && p < stop) return "invalidated";
    if (p < zl) return "below_zone";
    if (p <= zh * (1 + APPROACH / 100)) return "near";
    if (trig !== null && p >= trig) return "breakout";
    return base === "extended" ? "extended" : "waiting";
  }
  function liveDistance(stock, price) {
    var zh = num(setupOf(stock).zone_high), p = num(price);
    return zh === null || p === null || p <= 0 ? null : (p - zh) / p * 100;
  }
  function view(stock) {
    var s = setupOf(stock), q = state.live[stock.ticker];
    if (q) {
      var prev = num(q.prev_close);
      if (prev === null) prev = num(stock.last_close);
      return { price: q.price, chg: prev ? (q.price - prev) / prev * 100 : null,
               status: liveStatus(stock, q.price), dist: liveDistance(stock, q.price), q: q };
    }
    return { price: num(stock.last_close), chg: num(stock.chg_1d_pct), status: String(s.status || "no_setup"),
             dist: num(s.distance_to_zone_pct), q: null };
  }
  function isNear(v) {
    return (v.status === "near" || v.status === "waiting" || v.status === "extended") &&
      v.dist !== null && v.dist > 0 && v.dist < NEAR_PCT;
  }
  function matches(filter, v) {
    if (filter === "in_zone") return v.status === "in_zone";
    if (filter === "near") return isNear(v);
    if (filter === "waiting") return v.status === "waiting" || v.status === "near";
    if (filter === "other") return ["in_zone", "waiting", "near"].indexOf(v.status) < 0;
    return true;
  }
  function closeKey(c) {
    var v = c.v, g;
    if (isBlackout(c.stock)) g = 2; // not buyable before earnings: after the actionable cards
    else if (v.status === "in_zone" || v.status === "breakout") g = 0;
    else if (v.dist === null) g = 3;
    else if (v.status === "invalidated" || v.status === "no_setup") g = 2;
    else g = 1;
    return [g, v.dist === null ? Infinity : v.dist, num(c.stock.rank) || 999];
  }
  function cmpKeys(a, b) {
    for (var i = 0; i < a.length; i++) { if (a[i] < b[i]) return -1; if (a[i] > b[i]) return 1; }
    return 0;
  }
  function distText(stock, v) {
    var s = setupOf(stock), entry = num(s.entry);
    if (isBlackout(stock) && (v.status === "in_zone" || v.status === "near" || v.status === "breakout")) {
      return (v.status === "in_zone" ? "In the zone" : v.status === "breakout" ? "Above the trigger"
        : (v.dist !== null ? Math.abs(v.dist).toFixed(1) + "% " : "Just ") + "above the zone") + " — no buys until after earnings";
    }
    switch (v.status) {
      case "in_zone": return "In the buy zone now" + (entry !== null ? " · limit " + money(entry) : "");
      case "near": return (v.dist !== null ? Math.abs(v.dist).toFixed(1) + "% " : "Just ") + "above the zone — get ready";
      case "breakout": return "Above the breakout trigger " + money(isObj(s.breakout) ? s.breakout.trigger : null);
      case "below_zone": return "Below the zone — wait for a reclaim of " + money(s.zone_low);
      case "invalidated": return v.q ? "Below the stop " + money(s.stop) + " — setup invalid" : "Closed below the stop — setup invalid";
      case "no_setup": return "No valid setup right now";
      case "extended": return (v.dist !== null && v.dist > 0 ? "Needs a " + v.dist.toFixed(1) + "% dip · " : "") + "extended, don't chase";
      default:
        if (v.dist === null) return "Distance to the zone unknown";
        if (v.dist <= 0) return "At the buy zone";
        return "Needs a " + v.dist.toFixed(1) + "% dip to reach the zone";
    }
  }

  /* ---------- header + market ---------- */
  function renderMarket() {
    var m = obj(WL.market), box = $("market");
    if (!box) return;
    clear(box);
    var regime = $("regime");
    if (regime) {
      regime.className = "regime r-" + String(m.regime || "unknown");
      regime.textContent = m.label || REGIME[m.regime] || "Market ?";
    }
    if (m.summary) box.appendChild(el("p", "sum-line", m.summary));
    var bits = [];
    if (WL.next_session) bits.push("Levels for " + fmtDay(WL.next_session));
    var bench = obj(m.benchmarks);
    Object.keys(bench).slice(0, 2).forEach(function (sym) {
      var b = obj(bench[sym]);
      if (num(b.ret_1m_pct) !== null) bits.push(sym + " " + pct(b.ret_1m_pct) + " 1M");
    });
    if (num(m.breadth_above_sma50_pct) !== null) bits.push(Math.round(num(m.breadth_above_sma50_pct)) + "% above 50-day");
    if (bits.length) box.appendChild(el("p", "", bits.join(" · ")));
    if (m.regime === "risk_off") box.appendChild(el("p", "banner risk", "🛑 Risk-off market: new buy alerts are paused or need extra confirmation."));
    var today = etDate(new Date());
    if (WL.next_session && today > String(WL.next_session).slice(0, 10)) {
      box.appendChild(el("p", "banner", "⚠️ This data is from " + fmtDay(WL.asof) + " — a newer scan should have run. Check the Actions tab."));
      var up = $("updated");
      if (up) up.classList.add("stale");
    }
  }
  function tickUpdated() {
    var up = $("updated"), d = parseTs(WL.generated_at);
    if (!up || !d) return;
    up.textContent = "Updated " + ago(d);
    up.title = fmtET(d, true);
  }
  function paintLive() {
    var live = $("live");
    if (!live) return;
    if (!state.liveTs) { live.hidden = true; return; }
    var open = !state.liveState || state.liveState === "REGULAR";
    live.hidden = false;
    live.className = "live" + (open ? "" : " closed");
    live.textContent = (open ? "Live " : state.liveState === "PRE" ? "Pre " : "Close ") + inET(state.liveTs, { hour: "numeric", minute: "2-digit" });
  }

  /* ---------- orders for the next session (paper limit buys from the ledger) ---------- */
  function ordersFor() {
    if (!LEDGER || !Array.isArray(LEDGER.pending)) return null;
    var day = String(WL.next_session || "").slice(0, 10), acct = obj(WL.account);
    return LEDGER.pending.filter(function (o) {
      return isObj(o) && o.ticker && (!o.session || !day || String(o.session).slice(0, 10) === day);
    }).map(function (o) {
      var entry = num(o.entry !== undefined ? o.entry : o.entry_price), stop = num(o.stop);
      var shares = positionShares(entry, stop, acct);
      return { ticker: String(o.ticker), kind: String(o.kind || "limit"), setup: o.setup ? String(o.setup) : null,
               entry: entry, stop: stop, target: num(o.target), session: o.session ? String(o.session).slice(0, 10) : day,
               shares: shares, cost: shares ? Math.round(shares * entry * 100) / 100 : null };
    }).sort(function (a, b) { return cmpKeys(orderKey(a), orderKey(b)); });
  }
  /* Closest to its zone at the last close first, then rank: the same order as the pushes and DASHBOARD.md. */
  function orderKey(o) {
    var s = obj(STOCKS.filter(function (x) { return x.ticker === o.ticker; })[0]);
    var d = num(setupOf(s).distance_to_zone_pct);
    return [d === null ? 1 : 0, d === null ? 0 : d, num(s.rank) || 999];
  }
  function riskOff() { return obj(WL.market).regime === "risk_off"; }
  function noOrdersHint() {
    var bk = 0, gated = 0;
    STOCKS.forEach(function (s) {
      if (isBlackout(s)) bk++;
      else if (setupOf(s).tradeable === false) gated++;
    });
    if (!STOCKS.length || bk + gated < STOCKS.length) return "";
    if (!gated) return "Every pick is in an earnings blackout ⛔ — no new buys until after their reports.";
    if (riskOff()) return "Buys are paused while the market is risk-off. The zones below are watch-only until it recovers.";
    var bits = [];
    if (bk) bits.push(bk + " in an earnings blackout ⛔");
    bits.push(gated + (gated === 1 ? " doesn't" : " don't") + " pass the quality gates");
    return "No pick qualifies: " + bits.join(", ") + ".";
  }
  function renderOrders() {
    var old = $("orders");
    if (old && old.parentNode) old.parentNode.removeChild(old);
    var list = ordersFor(), anchor = $("controls");
    if (!list || !anchor || !anchor.parentNode) return;
    var day = mdDay(WL.next_session) || "the next session";
    var sec = el("section", "panel orders");
    sec.id = "orders";
    sec.setAttribute("aria-labelledby", "orders-h");
    var h = el("h2", "", "📝 Orders for " + day);
    h.id = "orders-h";
    sec.appendChild(h);
    if (list.length) {
      var ul = el("ul", "rows olist");
      list.forEach(function (o) {
        var li = el("li"), a = el("a", "ord"), t = el("span", "t");
        a.href = "#" + encodeURIComponent(o.ticker);
        t.appendChild(el("b", "", o.ticker + " · buy " + (o.kind === "stop" ? "stop " : "limit ") + money(o.entry)));
        if (o.shares) t.appendChild(el("span", "sz", grouped(o.shares, 0) + " sh"));
        a.appendChild(t);
        a.appendChild(el("span", "m", "stop " + money(o.stop) + " · target " + money(o.target) +
          (o.shares ? " · ≈ " + money(o.cost, 0) : "")));
        a.addEventListener("click", function (ev) {
          if (ev && ev.preventDefault) ev.preventDefault();
          openTicker(o.ticker);
        });
        li.appendChild(a);
        ul.appendChild(li);
      });
      sec.appendChild(ul);
      sec.appendChild(el("p", "muted small", "Day orders: good for that session only; levels refresh after each close."));
    } else {
      sec.appendChild(el("p", "", "No limit orders for " + day + "."));
      var hint = noOrdersHint();
      if (hint) sec.appendChild(el("p", "muted small", hint));
    }
    anchor.parentNode.insertBefore(sec, anchor);
  }

  /* ---------- controls ---------- */
  var chipEls = {}, sortEls = {};
  function renderControls() {
    var box = $("controls");
    if (!box) return;
    clear(box);
    var chips = el("div", "chips");
    chips.setAttribute("role", "group");
    chips.setAttribute("aria-label", "Filter");
    FILTERS.forEach(function (f) {
      var b = el("button", "chip");
      b.type = "button";
      var lab = el("span", "lab", f.label);
      if (f.wide) lab.appendChild(el("span", "wide", f.wide));
      var n = el("span", "n", "0");
      b.appendChild(lab);
      b.appendChild(n);
      b.title = f.hint;
      b.addEventListener("click", function () { state.filter = f.id; paintChips(); applyFilter(); });
      chipEls[f.id] = { btn: b, n: n };
      chips.appendChild(b);
    });
    var row = el("div", "row2");
    var hint = el("span", "hint");
    hint.id = "hint";
    hint.setAttribute("aria-live", "polite");
    var seg = el("div", "seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "Sort");
    [["rank", "Rank"], ["closest", "Closest"]].forEach(function (o) {
      var b = el("button", "", o[1]);
      b.type = "button";
      b.addEventListener("click", function () {
        state.sort = o[0];
        try { localStorage.setItem("buyzone.sort", o[0]); } catch (e) { /* storage unavailable */ }
        paintChips();
        applyOrder();
      });
      sortEls[o[0]] = b;
      seg.appendChild(b);
    });
    row.appendChild(hint);
    row.appendChild(seg);
    box.appendChild(chips);
    box.appendChild(row);
  }
  function paintChips() {
    FILTERS.forEach(function (f) {
      var c = chipEls[f.id];
      if (!c) return;
      var n = cards.filter(function (k) { return matches(f.id, k.v); }).length;
      c.n.textContent = String(n);
      c.btn.setAttribute("aria-pressed", String(state.filter === f.id));
      c.btn.setAttribute("aria-label", f.label + (f.wide || "") + ": " + n);
    });
    Object.keys(sortEls).forEach(function (k) { sortEls[k].setAttribute("aria-pressed", String(state.sort === k)); });
  }
  function applyFilter() {
    var shown = 0;
    cards.forEach(function (c) {
      var ok = matches(state.filter, c.v);
      c.card.hidden = !ok;
      if (ok) shown++;
    });
    var empty = $("empty");
    if (empty) empty.hidden = shown > 0 || !cards.length;
    var hint = $("hint"), f = FILTERS.filter(function (x) { return x.id === state.filter; })[0];
    if (hint && f) hint.textContent = f.hint + " · " + shown + " of " + cards.length;
  }
  function applyOrder() {
    var grid = $("cards");
    if (!grid) return;
    var list = cards.slice();
    if (state.sort === "closest") list.sort(function (a, b) { return cmpKeys(closeKey(a), closeKey(b)); });
    else list.sort(function (a, b) { return byRank(a.stock, b.stock); });
    var same = list.every(function (c, i) { return grid.children[i] === c.card; });
    if (!same) list.forEach(function (c) { grid.appendChild(c.card); });
  }

  /* ---------- cards ---------- */
  function buildCard(stock) {
    var t = String(stock.ticker);
    var key = t.replace(/[^A-Za-z0-9_-]/g, "_");
    var card = el("article", "card");
    card.id = "card-" + key;
    card.setAttribute("data-ticker", t);
    var btn = el("button", "sum");
    btn.type = "button";
    btn.setAttribute("aria-expanded", "false");
    btn.setAttribute("aria-controls", "det-" + key);

    var r1 = el("span", "r1");
    var rank = el("span", "rank", num(stock.rank) !== null ? String(stock.rank) : "·");
    rank.setAttribute("aria-label", "Rank " + (stock.rank === undefined ? "?" : stock.rank));
    var id = el("span", "id");
    id.appendChild(el("span", "tk", t));
    id.appendChild(el("span", "nm", shortName(stock.name)));
    var spark = el("span", "spark");
    spark.setAttribute("aria-hidden", "true");
    var px = el("span", "px");
    var priceRow = el("span", "price-row");
    var dot = el("span", "ldot");
    dot.hidden = true;
    dot.title = "Live quote";
    var price = el("span", "price");
    priceRow.appendChild(dot);
    priceRow.appendChild(price);
    var chg = el("span", "chg");
    px.appendChild(priceRow);
    px.appendChild(chg);
    r1.appendChild(rank);
    r1.appendChild(id);
    r1.appendChild(spark);
    r1.appendChild(px);

    var r2 = el("span", "r2");
    var pill = el("span", "pill");
    var dist = el("span", "dist");
    var chev = el("span", "chev", "▾");
    chev.setAttribute("aria-hidden", "true");
    r2.appendChild(pill);
    r2.appendChild(dist);
    r2.appendChild(chev);
    var ladder = el("span", "ladder");

    btn.appendChild(r1);
    btn.appendChild(r2);
    if (isBlackout(stock)) {
      var bk = el("span", "bk-row");
      var bkChip = el("span", "chip-bk", "⛔ Earnings blackout" + (stock.earnings_date ? " · " + mdDay(stock.earnings_date) : ""));
      bkChip.title = "Earnings " + (stock.earnings_date ? fmtDay(stock.earnings_date) : "soon") + ": no new buys until after the report";
      bk.appendChild(bkChip);
      btn.appendChild(bk);
    }
    btn.appendChild(ladder);

    var det = el("div", "det");
    det.id = "det-" + key;
    det.hidden = true;
    det.setAttribute("role", "region");
    det.setAttribute("aria-label", t + " details");
    var liveLine = el("p", "live-line");
    liveLine.hidden = true;
    det.appendChild(liveLine);
    buildDetails(stock, det);

    card.appendChild(btn);
    card.appendChild(det);
    var c = { stock: stock, card: card, btn: btn, price: price, chg: chg, pill: pill, dist: dist, ladder: ladder,
              spark: spark, det: det, dot: dot, liveLine: liveLine, v: view(stock) };
    btn.addEventListener("click", function () { toggle(c); });
    return c;
  }
  function toggle(c, open) {
    var isOpen = open === undefined ? c.btn.getAttribute("aria-expanded") !== "true" : !!open;
    c.btn.setAttribute("aria-expanded", String(isOpen));
    c.det.hidden = !isOpen;
    c.card.classList.toggle("open", isOpen);
  }
  function paintCard(c) {
    var v = c.v, st = STATUS[v.status] || ["⚪", humanize(v.status)];
    c.card.className = "card s-" + v.status + (isBlackout(c.stock) ? " bk" : "") +
      (c.btn.getAttribute("aria-expanded") === "true" ? " open" : "");
    c.price.textContent = money(v.price);
    c.dot.hidden = !v.q;
    c.chg.className = "chg " + tone(v.chg);
    c.chg.textContent = v.chg === null ? "" : pct(v.chg, 2);
    c.pill.className = "pill s-" + v.status;
    c.pill.textContent = st[0] + " " + st[1];
    c.dist.textContent = distText(c.stock, v);
    paintLadder(c);
    paintSpark(c);
    if (v.q) {
      var q = v.q, bits = ["Live " + money(q.price)];
      var d = parseTs(q.ts);
      if (d) bits.push(fmtET(d, false));
      if (num(q.day_low) !== null && num(q.day_high) !== null) bits.push("day " + money(q.day_low) + "–" + money(q.day_high));
      if (num(q.prev_close) !== null) bits.push("prev close " + money(q.prev_close));
      c.liveLine.textContent = bits.join(" · ");
      c.liveLine.hidden = false;
    } else {
      c.liveLine.hidden = true;
    }
  }
  function paintLadder(c) {
    var box = clear(c.ladder), s = setupOf(c.stock), v = c.v;
    var zl = num(s.zone_low), zh = num(s.zone_high), stop = num(s.stop), entry = num(s.entry), t1 = num(s.target1), p = v.price;
    if (zl === null || zh === null || p === null) { box.hidden = true; return; }
    box.hidden = false;
    var vals = [zl, zh, p];
    [stop, entry, t1].forEach(function (x) { if (x !== null) vals.push(x); });
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    var span = hi - lo || Math.abs(hi) * 0.02 || 1;
    lo -= span * 0.05;
    hi += span * 0.05;
    function X(x) { return (x - lo) / (hi - lo) * 100; }
    var top = el("span", "lad-top");
    top.setAttribute("aria-hidden", "true");
    var lab = el("span", "lad-pl", money(p));
    lab.style.left = clamp(X(p), 9, 91).toFixed(2) + "%";
    top.appendChild(lab);
    var track = el("span", "lad-track");
    track.setAttribute("aria-hidden", "true");
    track.appendChild(el("span", "lad-line"));
    var zone = el("span", "lad-zone");
    zone.style.left = X(zl).toFixed(2) + "%";
    zone.style.width = Math.max(X(zh) - X(zl), 1.5).toFixed(2) + "%";
    track.appendChild(zone);
    [[stop, "t-stop"], [entry, "t-entry"], [t1, "t-t1"]].forEach(function (k) {
      if (k[0] === null) return;
      var tk = el("span", "lad-tick " + k[1]);
      tk.style.left = X(k[0]).toFixed(2) + "%";
      track.appendChild(tk);
    });
    var dot = el("span", "lad-dot s-" + v.status);
    dot.style.left = X(p).toFixed(2) + "%";
    track.appendChild(dot);
    var leg = el("span", "lad-leg");
    if (stop !== null) leg.appendChild(el("span", "lg-stop", "Stop " + money(stop)));
    leg.appendChild(el("span", "lg-zone", "Zone " + money(zl) + "–" + money(zh).replace("$", "")));
    if (t1 !== null) leg.appendChild(el("span", "lg-t1", "T1 " + money(t1)));
    box.appendChild(top);
    box.appendChild(track);
    box.appendChild(leg);
    box.className = "ladder" + (v.status === "no_setup" || v.status === "invalidated" ? " dim" : "");
  }
  function paintSpark(c) {
    var box = clear(c.spark), v = c.v, s = setupOf(c.stock);
    var vals = arr(c.stock.spark).map(num).filter(function (x) { return x !== null; });
    if (v.q && v.price !== null) vals = vals.concat([v.price]);
    if (vals.length < 2) { box.hidden = true; return; }
    box.hidden = false;
    var zl = num(s.zone_low), zh = num(s.zone_high);
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    var showZone = zl !== null && zh !== null && v.status !== "no_setup";
    if (showZone) { lo = Math.min(lo, zl); hi = Math.max(hi, zh); }
    var span = hi - lo || Math.abs(hi) * 0.02 || 1;
    lo -= span * 0.08;
    hi += span * 0.08;
    var H = 30;
    function Y(x) { return H - (x - lo) / (hi - lo) * H; }
    var svg = svgEl("svg", { viewBox: "0 0 100 30", preserveAspectRatio: "none", focusable: "false" });
    if (showZone) {
      svg.appendChild(svgEl("rect", { x: 0, y: Y(zh).toFixed(2), width: 100, height: Math.max(Y(zl) - Y(zh), 0.8).toFixed(2), "class": "sp-zone" }));
    }
    var d = "";
    for (var i = 0; i < vals.length; i++) d += (i ? "L" : "M") + (i * 100 / (vals.length - 1)).toFixed(2) + " " + Y(vals[i]).toFixed(2);
    var last = vals[vals.length - 1];
    svg.appendChild(svgEl("path", { d: d, "class": "sp-line " + (last >= vals[0] ? "up" : "down"), "vector-effect": "non-scaling-stroke" }));
    box.appendChild(svg);
    var dot = el("span", "sp-dot");
    dot.style.top = (Y(last) / H * 100).toFixed(2) + "%";
    box.appendChild(dot);
  }
  function relTo(base, x) {
    var b = num(base), v = num(x);
    return b && v !== null ? " (" + pct((v - b) / b * 100) + ")" : "";
  }
  function buildDetails(stock, det) {
    var s = setupOf(stock), entry = num(s.entry);
    var plan = [];
    if (num(s.zone_low) !== null && num(s.zone_high) !== null) plan.push(["Buy zone", money(s.zone_low) + " – " + money(s.zone_high)]);
    if (entry !== null) plan.push(["Limit entry", money(entry)]);
    if (num(s.stop) !== null) plan.push(["Stop", money(s.stop) + relTo(entry, s.stop), "down"]);
    if (num(s.target1) !== null) plan.push(["Target 1", money(s.target1) + relTo(entry, s.target1), "up"]);
    if (num(s.target2) !== null) plan.push(["Target 2", money(s.target2) + relTo(entry, s.target2), "up"]);
    if (num(s.reward_risk) !== null) plan.push(["Reward : risk", num(s.reward_risk).toFixed(1) + " : 1"]);
    if (num(s.signal_score) !== null) plan.push(["Signal score", Math.round(num(s.signal_score)) + "/100"]);
    if (s.earnings_blackout) plan.push(["Alerts", "⛔ Off — earnings blackout"]);
    else if (typeof s.tradeable === "boolean") plan.push(["Alerts", s.tradeable ? "✅ On" : riskOff() ? "🚫 Paused (risk-off market)" : "🚫 Off (quality gates)"]);
    var pos = obj(stock.position);
    if (num(pos.shares)) {
      plan.push(["Position size", grouped(num(pos.shares), 0) + " sh ≈ " + money(pos.cost, 0)]);
      if (num(pos.pct_of_account) !== null) plan.push(["Of account", pct(pos.pct_of_account, 1, false)]);
      if (num(pos.risk_dollars) !== null) plan.push(["Max loss if stopped", money(pos.risk_dollars)]);
    }
    if (plan.length) det.appendChild(block("Trade plan", kv(plan)));
    var bo = obj(s.breakout);
    if (num(bo.trigger) !== null) {
      det.appendChild(block("Breakout plan", kv([
        ["Buy-stop", money(bo.trigger) + (num(bo.volume_mult) ? " on ≥" + num(bo.volume_mult).toFixed(1) + "× vol" : "")],
        ["Stop", money(bo.stop)],
        ["Targets", money(bo.target1) + " / " + money(bo.target2)]
      ])));
    }
    var why = arr(stock.highlights).concat(arr(s.reasons)).map(String).filter(Boolean);
    if (why.length) det.appendChild(block("Why it's here", bullets(why)));
    var warns = arr(s.warnings).map(String);
    var low = warns.join(" ").toLowerCase();
    arr(stock.flags).forEach(function (f) {
      if (low.indexOf(String(f).split("_")[0].toLowerCase()) < 0) warns.push(humanize(f));
    });
    if (stock.earnings_date && warns.join(" ").toLowerCase().indexOf("earnings") < 0) warns.push("Earnings " + fmtDay(stock.earnings_date));
    if (warns.length) det.appendChild(block("⚠️ Watch out", bullets(warns), "warn"));

    var sb = obj(stock.score_breakdown);
    var names = [["momentum", "Momentum"], ["trend", "Trend"], ["risk_adjusted", "Risk-adjusted"], ["risk", "Risk"],
                 ["liquidity", "Liquidity"], ["fundamentals", "Fundamentals"]];
    var bars = el("div", "bars"), nb = 0;
    names.forEach(function (k) {
      var val = num(sb[k[0]]);
      if (val === null) return;
      val = clamp(val, 0, 100);
      var row = el("div", "bar-row"), bg = el("span", "bar-bg"), fill = el("span", "bar-fill " + (val >= 70 ? "hi" : val >= 40 ? "mid" : "lo"));
      fill.style.width = val.toFixed(0) + "%";
      bg.appendChild(fill);
      bg.setAttribute("role", "img");
      bg.setAttribute("aria-label", k[1] + " " + Math.round(val) + " of 100");
      row.appendChild(el("span", "bl", k[1]));
      row.appendChild(bg);
      row.appendChild(el("span", "bv", Math.round(val)));
      bars.appendChild(row);
      nb++;
    });
    if (nb) {
      var sc = block("Score " + Math.round(num(stock.score) || 0) + "/100", bars);
      var sub = [];
      if (num(stock.technical_score) !== null) sub.push("technical " + Math.round(num(stock.technical_score)));
      if (num(stock.fundamental_score) !== null) sub.push("fundamentals " + Math.round(num(stock.fundamental_score)));
      sc.appendChild(el("p", "note", (sub.length ? sub.join(" · ") + " · " : "") + "percentile vs. eligible stocks, higher is better"));
      det.appendChild(sc);
    }

    var m = obj(stock.metrics), ind = obj(s.indicators);
    var mt = [
      ["1Y", pct(m.ret_1y_pct, 0), tone(m.ret_1y_pct)], ["6M", pct(m.ret_6m_pct, 0), tone(m.ret_6m_pct)],
      ["3M", pct(m.ret_3m_pct, 0), tone(m.ret_3m_pct)], ["1M", pct(m.ret_1m_pct, 0), tone(m.ret_1m_pct)],
      ["Volatility", pct(m.vol_ann_pct, 0, false)], ["Max drawdown", pct(m.max_dd_pct, 0)],
      ["Sharpe", fx(m.sharpe, 1)], ["Beta", fx(m.beta, 2)], ["From 52w high", pct(m.pct_from_52w_high, 1)],
      ["$ traded/day", compact(m.dollar_vol_med, "$")], ["RSI 14", fx(ind.rsi14, 0)], ["ATR", pct(ind.atr_pct, 1, false)]
    ].filter(function (t) { return t[1] !== "—"; });
    if (mt.length) det.appendChild(block("Metrics", tiles(mt)));

    var levels = arr(s.confluence).filter(isObj).map(function (l) { return [l, "sup"]; })
      .concat(arr(s.resistance).filter(isObj).map(function (l) { return [l, "res"]; }))
      .filter(function (x) { return num(x[0].price) !== null; })
      .sort(function (a, b) { return num(b[0].price) - num(a[0].price); });
    if (levels.length) {
      var ul = el("ul", "levels");
      levels.forEach(function (x) {
        var l = x[0], li = el("li"), k = el("span", "k", LEVEL_NAMES[l.kind] || humanize(l.kind));
        if (l.note) k.appendChild(el("small", "", l.note));
        var p = el("span", "p", money(l.price));
        p.appendChild(el("span", "side " + x[1], x[1] === "sup" ? "support" : "resist."));
        li.appendChild(k);
        li.appendChild(p);
        ul.appendChild(li);
      });
      det.appendChild(block("Price levels", ul));
    }

    var bt = obj(stock.backtest);
    if (Object.keys(bt).length) {
      if (num(bt.trades) === 0) det.appendChild(block("Backtest (1 year)", el("p", "note", "No signals in the last year.")));
      else {
        var bts = [
          ["Trades", fx(bt.trades, 0)], ["Win rate", ratioPct(bt.win_rate)],
          ["Avg R", signed(bt.avg_r, 2, "R"), tone(bt.avg_r)], ["Expectancy", signed(bt.expectancy_r, 2, "R"), tone(bt.expectancy_r)],
          ["Profit factor", fx(bt.profit_factor, 2)], ["Avg hold", num(bt.avg_hold_days) !== null ? fx(bt.avg_hold_days, 0) + " days" : "—"],
          ["Strategy", pct(bt.strategy_return_pct, 1), tone(bt.strategy_return_pct)], ["Buy & hold", pct(bt.buy_hold_pct, 1), tone(bt.buy_hold_pct)],
          ["vs random", num(bt.random_entry_pctile) !== null ? "beat " + Math.round(num(bt.random_entry_pctile)) + "%" : "—"]
        ].filter(function (t) { return t[1] !== "—"; });
        var bb = block("Backtest (1 year)", tiles(bts));
        if (num(bt.random_entry_pctile) !== null) bb.appendChild(el("p", "note", "“vs random” = share of random entry dates this rule beat."));
        det.appendChild(bb);
      }
    }

    var f = obj(stock.fundamentals);
    var ft = [
      ["Revenue y/y", pct(f.revenue_growth_pct, 1), tone(f.revenue_growth_pct)], ["Profit margin", pct(f.profit_margin_pct, 1, false), tone(f.profit_margin_pct)],
      ["Debt/equity", fx(f.debt_to_equity, 0)], ["Shares y/y", pct(f.shares_change_1y_pct, 1)],
      ["Short float", pct(f.short_pct_float, 1, false)], ["Institutions", pct(f.inst_pct, 0, false)],
      ["Analyst target", money(f.analyst_target)]
    ].filter(function (t) { return t[1] !== "—"; });
    var meta = [stock.sector, stock.industry, stock.exchange].filter(Boolean).map(String);
    if (num(stock.market_cap)) meta.push("cap " + compact(stock.market_cap, "$"));
    if (ft.length || f.summary || meta.length) {
      var fb = el("div");
      fb.appendChild(el("h4", "", "Business"));
      if (ft.length) fb.appendChild(tiles(ft));
      if (f.summary) fb.appendChild(el("p", "note", f.summary));
      if (meta.length) fb.appendChild(el("p", "note", meta.join(" · ")));
      det.appendChild(fb);
    }

    if (REPO) {
      var btns = el("div", "btns");
      if (stock.chart) btns.appendChild(link(REPO + "/blob/HEAD/" + encodeURI(String(stock.chart)), "📈 Full chart"));
      btns.appendChild(link(REPO + "/issues?q=" + encodeURIComponent(String(stock.ticker)), "🔔 Alerts"));
      det.appendChild(btns);
    }
  }

  /* ---------- lower sections ---------- */
  function section(id, title) {
    var sec = $(id);
    if (!sec) return null;
    clear(sec);
    sec.appendChild(el("h2", "", title));
    var panel = el("div", "panel");
    sec.appendChild(panel);
    return panel;
  }
  function stat(label, value, sub, cls) {
    var d = el("div", "stat");
    d.appendChild(el("span", "l", label));
    d.appendChild(el("span", "v " + (cls || ""), value));
    if (sub) d.appendChild(el("span", "s", sub));
    return d;
  }
  function renderScorecard() {
    var p = section("scorecard", "🧾 Paper trading");
    if (!p) return;
    var L = LEDGER;
    if (!L || !Object.keys(L).length) {
      p.appendChild(el("p", "muted", "No paper trades yet — the bot paper-trades its limit orders and breakout alerts automatically."));
      return;
    }
    var open = arr(L.open).filter(isObj), closed = num(L.closed_count) || 0;
    var stats = el("div", "stats");
    stats.appendChild(stat("Win rate", closed ? ratioPct(L.win_rate) : "—",
      closed ? fx(L.wins, 0) + " W / " + fx(L.losses, 0) + " L" : "no closed trades"));
    stats.appendChild(stat("Avg R", closed ? signed(L.avg_r, 2, "R") : "—", "per closed trade", tone(L.avg_r)));
    stats.appendChild(stat("Total R", closed ? signed(L.total_r, 2, "R") : "—", closed + " closed", tone(L.total_r)));
    stats.appendChild(stat("Open", String(open.length), open.length === 1 ? "position" : "positions"));
    p.appendChild(stats);
    var extra = [];
    if (num(L.profit_factor) !== null) extra.push("profit factor " + fx(L.profit_factor, 2));
    if (num(L.expectancy_r) !== null) extra.push("expectancy " + signed(L.expectancy_r, 2, "R"));
    if (extra.length) p.appendChild(el("p", "muted small", extra.join(" · ")));
    var eq = arr(L.equity_r).map(num).filter(function (x) { return x !== null; });
    if (eq.length >= 2) {
      eq = [0].concat(eq);
      var lo = Math.min(0, Math.min.apply(null, eq)), hi = Math.max(0, Math.max.apply(null, eq));
      var span = hi - lo || 1, H = 40;
      var Y = function (x) { return (H - 3 - (x - lo) / span * (H - 6)).toFixed(2); };
      var svg = svgEl("svg", { "class": "eq", viewBox: "0 0 100 40", preserveAspectRatio: "none", role: "img",
                               "aria-label": "Cumulative R after each closed trade" });
      svg.appendChild(svgEl("line", { x1: 0, x2: 100, y1: Y(0), y2: Y(0), "class": "eq-zero", "vector-effect": "non-scaling-stroke" }));
      var d = "";
      eq.forEach(function (x, i) { d += (i ? "L" : "M") + (i * 100 / (eq.length - 1)).toFixed(2) + " " + Y(x); });
      svg.appendChild(svgEl("path", { d: d, "class": "eq-line", "vector-effect": "non-scaling-stroke" }));
      p.appendChild(svg);
      p.appendChild(el("p", "muted small", "Cumulative R, trade by trade"));
    }
    if (open.length) {
      p.appendChild(el("h3", "", "Open positions"));
      var ul = el("ul", "rows");
      open.forEach(function (o) {
        var li = el("li"), t = el("span", "t");
        t.appendChild(el("b", "", String(o.ticker || "?") + " · " + money(o.entry_price) + " → " + money(o.last)));
        t.appendChild(el("span", tone(o.unrealized_r), signed(o.unrealized_r, 2, "R")));
        li.appendChild(t);
        li.appendChild(el("span", "m", "stop " + money(o.stop) + " · target " + money(o.target) + " · since " + fmtDay(o.entry_date) +
          (num(o.bars_held) !== null ? " · day " + fx(o.bars_held, 0) : "")));
        ul.appendChild(li);
      });
      p.appendChild(ul);
    }
    var pend = arr(L.pending).filter(isObj);
    if (pend.length) {
      p.appendChild(el("h3", "", "Pending orders"));
      p.appendChild(bullets(pend.map(function (o) {
        return String(o.ticker || "?") + " @ " + money(o.entry_price !== undefined ? o.entry_price : o.entry !== undefined ? o.entry : o.price);
      })));
    }
    var rec = arr(L.recent).filter(isObj).slice(-5).reverse();
    if (rec.length) {
      p.appendChild(el("h3", "", "Recently closed"));
      var ul2 = el("ul", "rows");
      rec.forEach(function (r) {
        var res = num(r.r), li = el("li"), t = el("span", "t");
        t.appendChild(el("b", "", (res === null ? "➖ " : res > 0 ? "✅ " : res < 0 ? "❌ " : "➖ ") + String(r.ticker || "?")));
        t.appendChild(el("span", tone(res), signed(res, 2, "R")));
        li.appendChild(t);
        li.appendChild(el("span", "m", money(r.entry_price) + " → " + money(r.exit_price) + (r.reason ? " · " + humanize(r.reason) : "") +
          " · " + fmtDay(r.exit_date)));
        ul2.appendChild(li);
      });
      p.appendChild(ul2);
    }
    p.appendChild(el("p", "muted small", "R = the risk you took (entry − stop). +2R means you made twice what you risked."));
  }
  function renderAlerts() {
    var p = section("alerts", "🔔 Recent alerts");
    if (!p) return;
    var items = ALERTS.slice().sort(function (a, b) {
      var x = parseTs(a.ts), y = parseTs(b.ts);
      return (y ? y.getTime() : 0) - (x ? x.getTime() : 0);
    }).slice(0, 10);
    if (!items.length) {
      p.appendChild(el("p", "muted", "No alerts yet. You'll get a push when a pick reaches its buy zone."));
      return;
    }
    var ul = el("ul", "rows");
    items.forEach(function (a) {
      var li = el("li"), t = el("span", "t");
      var title = a.title || ((ALERT_ICON[a.type] || "ℹ️") + " " + String(a.ticker || "") + " " + humanize(a.type));
      t.appendChild(el("b", "", title));
      if (num(a.price) !== null) t.appendChild(el("span", "", money(a.price)));
      li.appendChild(t);
      var d = parseTs(a.ts);
      li.appendChild(el("span", "m", d ? fmtET(d, true) + " · " + ago(d) : ""));
      var msg = String(a.message || "").trim();
      if (msg && !/^\.+$/.test(msg)) li.appendChild(el("span", "msg", msg));
      ul.appendChild(li);
    });
    p.appendChild(ul);
  }
  function renderAlternates() {
    var alts = arr(WL.alternates).filter(isObj);
    var sec = $("alternates");
    if (!sec) return;
    if (!alts.length) { sec.hidden = true; return; }
    var p = section("alternates", "🔁 Alternates");
    p.appendChild(el("p", "muted small", "Next in line if a pick drops out (score after the price)."));
    var box = el("div", "alts");
    alts.slice(0, 12).forEach(function (a) {
      var chip = el("span", "alt");
      chip.appendChild(el("b", "", String(a.ticker || "?")));
      chip.appendChild(el("span", "", money(a.last_close)));
      if (num(a.score) !== null) chip.appendChild(el("span", "muted", Math.round(num(a.score))));
      chip.title = String(a.name || "") + (a.sector ? " · " + a.sector : "");
      box.appendChild(chip);
    });
    p.appendChild(box);
  }
  function renderMethod() {
    var p = section("method", "🔬 How picks are made");
    if (!p) return;
    var scan = obj(WL.scan);
    if (scan.method) p.appendChild(el("p", "", scan.method));
    var funnel = [];
    [["universe_total", "US stocks"], ["eligible", "passed filters"], ["shortlisted", "shortlisted"]].forEach(function (k) {
      if (num(scan[k[0]]) !== null) funnel.push(grouped(num(scan[k[0]]), 0) + " " + k[1]);
    });
    if (funnel.length) p.appendChild(el("p", "muted small", "Funnel: " + funnel.concat(["top " + STOCKS.length]).join(" → ")));
    var flt = obj(scan.filters), rules = [];
    if (num(flt.min_price) !== null && num(flt.max_price) !== null) rules.push("price " + money(flt.min_price) + "–" + money(flt.max_price));
    if (num(flt.min_market_cap)) rules.push("market cap ≥ " + compact(flt.min_market_cap, "$"));
    if (num(flt.min_dollar_volume)) rules.push("≥ " + compact(flt.min_dollar_volume, "$") + "/day traded");
    if (rules.length) p.appendChild(el("p", "muted small", "Filters: " + rules.join(" · ")));
    var ex = arr(scan.excluded_examples).filter(isObj).slice(0, 5);
    if (ex.length) p.appendChild(el("p", "muted small", "Excluded e.g.: " + ex.map(function (e) { return e.ticker + " (" + e.reason + ")"; }).join("; ")));
    var val = obj(WL.validation);
    if (Object.keys(val).length) {
      var known = [
        ["top10_avg_monthly_pct", "Top-10 avg / month", function (v) { return pct(v, 1); }],
        ["universe_avg_monthly_pct", "All eligible / month", function (v) { return pct(v, 1); }],
        ["excess_avg_monthly_pct", "Excess / month", function (v) { return pct(v, 1); }],
        ["hit_rate", "Months beating universe", ratioPct],
        ["mean_ic", "Rank IC", function (v) { return fx(v, 2); }],
        ["ic_tstat", "IC t-stat", function (v) { return fx(v, 1); }]
      ];
      var used = { months: 1, note: 1 }, vt = [];
      known.forEach(function (k) {
        used[k[0]] = 1;
        if (num(val[k[0]]) !== null) vt.push([k[1], k[2](val[k[0]]), /pct$/.test(k[0]) ? tone(val[k[0]]) : ""]);
      });
      Object.keys(val).forEach(function (k) {
        if (used[k] || isObj(val[k]) || Array.isArray(val[k]) || val[k] === null) return;
        vt.push([humanize(k), num(val[k]) !== null ? String(Math.round(num(val[k]) * 100) / 100) : String(val[k])]);
      });
      p.appendChild(el("h3", "", "Walk-forward check" + (num(val.months) ? " (" + Math.round(num(val.months)) + " months)" : "")));
      if (vt.length) p.appendChild(tiles(vt));
      if (val.note) p.appendChild(el("p", "muted small", val.note));
    }
  }
  function renderFooter() {
    var f = $("foot-links");
    if (!f || !REPO) return;
    clear(f);
    [["📱 iPhone setup", "/blob/HEAD/docs/IPHONE_SETUP.md"], ["🔔 Alert issues", "/issues"],
     ["▶️ Run a scan", "/actions/workflows/scan.yml"], ["⚙️ Settings", "/blob/HEAD/config.yaml"]].forEach(function (l) {
      f.appendChild(link(REPO + l[1], l[0]));
    });
  }

  /* ---------- refresh / live quotes ---------- */
  function refresh() {
    cards.forEach(function (c) { c.v = view(c.stock); paintCard(c); });
    paintChips();
    applyFilter();
    applyOrder();
    paintLive();
  }
  function applyQuotes(map) {
    if (!map || typeof map !== "object") return 0;
    var n = 0, latest = null, mstate = null;
    Object.keys(map).forEach(function (key) {
      var c = byTicker[String(key).toUpperCase()];
      if (!c) return;
      var q = map[key], rec;
      if (q !== null && typeof q === "object") {
        var p = num(q.price);
        if (p === null || p <= 0) return;
        rec = { price: p, prev_close: num(q.prev_close), day_low: num(q.day_low), day_high: num(q.day_high),
                ts: q.ts !== undefined ? q.ts : null, market_state: q.market_state || null };
      } else {
        var p2 = num(q);
        if (p2 === null || p2 <= 0) return;
        rec = { price: p2 };
      }
      state.live[c.stock.ticker] = rec;
      n++;
      var d = parseTs(rec.ts);
      if (d && (!latest || d > latest)) latest = d;
      if (rec.market_state) mstate = String(rec.market_state).toUpperCase();
    });
    if (n) {
      state.liveTs = latest || new Date();
      state.liveState = mstate;
      refresh();
    }
    return n;
  }
  function snapshot() {
    var grid = $("cards");
    var order = grid ? Array.prototype.map.call(grid.children, function (n) { return n.getAttribute("data-ticker"); }) : [];
    return cards.map(function (c) {
      return { ticker: c.stock.ticker, status: c.v.status, price: c.v.price, distance: c.v.dist,
               visible: !c.card.hidden, expanded: c.btn.getAttribute("aria-expanded") === "true",
               position: order.indexOf(c.stock.ticker) };
    });
  }
  function openTicker(ticker) {
    var c = byTicker[String(ticker || "").toUpperCase()];
    if (!c) return false;
    if (c.card.hidden) { state.filter = "all"; paintChips(); applyFilter(); }
    toggle(c, true);
    c.card.scrollIntoView({ block: "start" });
    return true;
  }
  function openFromHash() {
    var h = "";
    try { h = decodeURIComponent((location.hash || "").slice(1)); } catch (e) { return; }
    openTicker(h);
  }

  function init() {
    var theme = /[?&]theme=(dark|light)\b/.exec(location.search || "");
    if (theme) document.documentElement.setAttribute("data-theme", theme[1]);
    try { if (localStorage.getItem("buyzone.sort") === "closest") state.sort = "closest"; } catch (e) { /* no storage */ }
    renderMarket();
    renderOrders();
    renderControls();
    var grid = $("cards");
    STOCKS.forEach(function (s) {
      var c = buildCard(s);
      cards.push(c);
      byTicker[String(s.ticker).toUpperCase()] = c;
      if (grid) grid.appendChild(c.card);
    });
    if (!STOCKS.length && grid) grid.appendChild(el("p", "empty", "No stocks passed the filters on the last scan."));
    refresh();
    renderScorecard();
    renderAlerts();
    renderAlternates();
    renderMethod();
    renderFooter();
    tickUpdated();
    setInterval(tickUpdated, 30000);
    openFromHash();
    window.addEventListener("hashchange", openFromHash);
    document.documentElement.classList.add("js");
  }

  window.BuyZone = {
    version: 1,
    applyQuotes: applyQuotes,
    liveStatus: liveStatus,
    snapshot: snapshot,
    open: openTicker,
    orders: function () {
      return (ordersFor() || []).map(function (o) { var c = {}; for (var k in o) c[k] = o[k]; return c; });
    },
    positionShares: positionShares,
    setFilter: function (f) { state.filter = f; paintChips(); applyFilter(); },
    setSort: function (s) { state.sort = s === "closest" ? "closest" : "rank"; paintChips(); applyOrder(); }
  };
  init();
  if (window.BUYZONE_LIVE) applyQuotes(window.BUYZONE_LIVE);
})();
