"use strict";
// Tests for the Pages dashboard script (tradebot/report/assets/dashboard.js) in a tiny fake DOM:
// the "📝 Orders for <day>" card, share math (parity with tradebot/schema.py position_size) and the
// earnings-blackout chip. No browser, no network. Run: node --test tests/phone/
const { test, describe } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..", "..");
const SRC = fs.readFileSync(path.join(ROOT, "tradebot", "report", "assets", "dashboard.js"), "utf8");
const fixture = (name) => JSON.parse(fs.readFileSync(path.join(ROOT, "tests", "fixtures", name), "utf8"));
const WATCHLIST = fixture("watchlist_sample.json");
const LEDGER = fixture("ledger_summary_sample.json");
const ALERTS = fixture("alerts_sample.json");
const ACCOUNT = WATCHLIST.account; // {size: 10000, risk_per_trade_pct: 1, max_position_pct: 20}

// tradebot.schema.position_size(entry, stop, 10000, 1.0, 20.0)["shares"] for every fixture setup.
const PY_SHARES = { SOFI: 434, RIGL: 370, NU: 324, PLUG: 181, GRAB: 714, KOS: 185, AMCR: 161, RXRX: 625, HL: 218, AAL: 500 };
const PENDING = [
  { ticker: "SOFI", setup: "pullback", kind: "limit", entry: 3.74, stop: 3.51, target: 4.2, session: "2026-12-21" },
  { ticker: "AAL", setup: "pullback", kind: "limit", entry: 3.48, stop: 3.28, target: 3.88, session: "2026-12-21" },
  { ticker: "HL", setup: "pullback", kind: "limit", entry: 9.16, stop: 8.78, target: 9.92, session: "2026-12-21" },
  { ticker: "KOS", setup: "pullback", kind: "limit", entry: 6.28, stop: 5.74, target: 7.36, session: "2026-12-18" }
];

// ---------------------------------------------------------------------------------------------
// Fake DOM: just enough of the DOM API that dashboard.js uses.
// ---------------------------------------------------------------------------------------------
class FakeText {
  constructor(text) { this.nodeType = 3; this.data = String(text); this.parentNode = null; }
  get textContent() { return this.data; }
}

class FakeElement {
  constructor(tag, ns) {
    this.nodeType = 1;
    this.tagName = String(tag).toUpperCase();
    this.namespaceURI = ns || "http://www.w3.org/1999/xhtml";
    this.childNodes = [];
    this.parentNode = null;
    this.attrs = new Map();
    this.listeners = new Map();
    this.className = "";
    this.id = "";
    this.hidden = false;
    this.style = {};
    this.scrolls = 0;
  }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get classList() {
    const list = () => this.className.split(/\s+/).filter(Boolean);
    const set = (l) => { this.className = l.join(" "); };
    return {
      contains: (c) => list().includes(c),
      add: (...cs) => set([...new Set([...list(), ...cs])]),
      remove: (...cs) => set(list().filter((c) => !cs.includes(c))),
      toggle: (c, force) => {
        const want = force === undefined ? !list().includes(c) : !!force;
        set(want ? [...new Set([...list(), c])] : list().filter((x) => x !== c));
        return want;
      }
    };
  }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(v) {
    this.childNodes.forEach((n) => { n.parentNode = null; });
    this.childNodes = [];
    const s = String(v);
    if (s) this.appendChild(new FakeText(s));
  }
  appendChild(n) {
    if (n.parentNode) n.parentNode.removeChild(n);
    n.parentNode = this;
    this.childNodes.push(n);
    return n;
  }
  insertBefore(n, ref) {
    if (ref === null || ref === undefined) return this.appendChild(n);
    if (n.parentNode) n.parentNode.removeChild(n);
    const i = this.childNodes.indexOf(ref);
    if (i < 0) throw new Error("NotFoundError: reference node is not a child");
    this.childNodes.splice(i, 0, n);
    n.parentNode = this;
    return n;
  }
  removeChild(n) {
    const i = this.childNodes.indexOf(n);
    if (i < 0) throw new Error("NotFoundError: not a child");
    this.childNodes.splice(i, 1);
    n.parentNode = null;
    return n;
  }
  setAttribute(k, v) {
    this.attrs.set(k, String(v));
    if (k === "class") this.className = String(v);
    if (k === "id") this.id = String(v);
  }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  click() {
    const ev = { type: "click", target: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    (this.listeners.get("click") || []).forEach((fn) => fn.call(this, ev));
    return ev;
  }
  scrollIntoView() { this.scrolls++; }
}

function walk(node, fn) {
  if (!node || node.nodeType !== 1) return null;
  if (fn(node)) return node;
  for (const c of node.childNodes) { const hit = walk(c, fn); if (hit) return hit; }
  return null;
}
function all(node, fn, out = []) {
  if (!node || node.nodeType !== 1) return out;
  if (fn(node)) out.push(node);
  node.childNodes.forEach((c) => all(c, fn, out));
  return out;
}
const byClass = (cls) => (n) => n.className.split(/\s+/).includes(cls);

// Mirrors the page skeleton in tradebot/report/html.py (the IDs dashboard.js looks for).
function skeleton(dataText) {
  const h = (tag, id, cls, kids) => {
    const n = new FakeElement(tag);
    if (id) n.id = id;
    if (cls) n.className = cls;
    (kids || []).forEach((k) => n.appendChild(k));
    return n;
  };
  const live = h("span", "live", "live");
  live.hidden = true;
  const empty = h("p", "empty", "empty");
  empty.hidden = true;
  const data = h("script", "buyzone-data");
  data.setAttribute("type", "application/json");
  data.textContent = dataText;
  const html = h("html", null, null, [h("body", null, null, [
    h("header", null, "top", [h("div", null, "wrap bar", [h("span", "regime", "regime"), live, h("time", "updated", "updated")])]),
    h("main", "app", "wrap", [
      h("div", "market", "market"), h("div", "controls", "controls"), h("section", "cards", "cards"), empty,
      h("div", null, "panels", ["scorecard", "alerts", "alternates", "method"].map((id) => h("section", id))),
      h("footer", null, null, [h("div", "foot-links", "btns")])
    ]),
    data
  ])]);
  return html;
}

function boot({ watchlist = WATCHLIST, ledger = LEDGER, alerts = ALERTS, live } = {}) {
  const payload = { watchlist, ledger, alerts, repo_url: "https://github.com/EncodedOsprey/BuyZone", approach_pct: 1.5 };
  const root = skeleton(JSON.stringify(payload).replace(/</g, "\\u003c"));
  const document = {
    documentElement: root,
    createElement: (tag) => new FakeElement(tag),
    createElementNS: (ns, tag) => new FakeElement(tag, ns),
    getElementById: (id) => walk(root, (n) => n.id === id)
  };
  const window = { addEventListener() {}, BUYZONE_LIVE: live };
  const store = new Map();
  const localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
  new Function("window", "document", "location", "localStorage", "setInterval", SRC)(
    window, document, { search: "", hash: "" }, localStorage, () => 0);
  return { BZ: window.BuyZone, doc: document, $: (id) => document.getElementById(id) };
}

const clone = (x) => JSON.parse(JSON.stringify(x));
function withPending(pending) { return Object.assign(clone(LEDGER), { pending: clone(pending) }); }
function withBlackout(tickers, wl = WATCHLIST) {
  const w = clone(wl);
  w.stocks.forEach((s) => {
    if (!tickers.includes(s.ticker)) return;
    s.setup.earnings_blackout = true;
    s.setup.tradeable = false;
  });
  return w;
}
function orderRows(ctx) {
  return all(ctx.$("orders"), byClass("ord")).map((a) => ({
    head: walk(a, (n) => n.tagName === "B").textContent,
    size: (walk(a, byClass("sz")) || { textContent: null }).textContent,
    levels: walk(a, byClass("m")).textContent,
    href: a.href
  }));
}

// ---------------------------------------------------------------------------------------------
describe("orders card", () => {
  test("lists the next session's limit orders above the filters, with shares and cost", () => {
    const ctx = boot({ ledger: withPending(PENDING) });
    const sec = ctx.$("orders");
    assert.ok(sec, "orders card rendered");
    assert.equal(sec.tagName, "SECTION");
    assert.ok(byClass("orders")(sec) && byClass("panel")(sec));
    assert.equal(sec.getAttribute("aria-labelledby"), "orders-h");
    const kids = ctx.$("app").children;
    assert.equal(kids[kids.indexOf(sec) + 1], ctx.$("controls"), "placed right before the filter chips");
    assert.equal(ctx.$("orders-h").textContent, "📝 Orders for Mon 12/21");
    assert.deepEqual(orderRows(ctx), [
      { head: "AAL · buy limit $3.48", size: "500 sh", levels: "stop $3.28 · target $3.88 · ≈ $1,740", href: "#AAL" },
      { head: "HL · buy limit $9.16", size: "218 sh", levels: "stop $8.78 · target $9.92 · ≈ $1,997", href: "#HL" },
      { head: "SOFI · buy limit $3.74", size: "434 sh", levels: "stop $3.51 · target $4.20 · ≈ $1,623", href: "#SOFI" }
    ], "closest to its zone first, like the pushes; the KOS order from an older session is left out");
    assert.match(sec.textContent, /Day orders: good for that session only; levels refresh after each close\./);
    assert.deepEqual(ctx.BZ.orders().map((o) => [o.ticker, o.shares, o.cost, o.session]),
      [["AAL", 500, 1740, "2026-12-21"], ["HL", 218, 1996.88, "2026-12-21"], ["SOFI", 434, 1623.16, "2026-12-21"]]);
  });

  test("tapping an order opens that stock's card, even when a filter hides it", () => {
    const ctx = boot({ ledger: withPending(PENDING) });
    ctx.BZ.setFilter("waiting");
    const aal = () => ctx.BZ.snapshot().find((s) => s.ticker === "AAL");
    assert.equal(aal().visible, false, "AAL is in its zone, so the Waiting filter hides it");
    const link = all(ctx.$("orders"), byClass("ord")).find((a) => a.href === "#AAL");
    const ev = link.click();
    assert.equal(ev.defaultPrevented, true);
    assert.equal(aal().visible, true);
    assert.equal(aal().expanded, true);
    assert.equal(ctx.$("card-AAL").scrolls, 1);
    assert.equal(ctx.$("det-AAL").hidden, false);
  });

  test("odd values: entry_price fallback, stop orders, no size when the math gives 0 shares", () => {
    const ctx = boot({ ledger: withPending([
      { ticker: "RIGL", kind: "limit", entry_price: 4.19, stop: 3.92, target: 4.73, session: "2026-12-21" },
      { ticker: "PLUG", kind: "stop", entry: 8.8, stop: 7.21, target: 9.5 },
      { ticker: "GRAB", kind: "limit", entry: 2.51, stop: 2.6, target: 2.79, session: "2026-12-21" }
    ]) });
    assert.deepEqual(orderRows(ctx), [
      { head: "GRAB · buy limit $2.51", size: null, levels: "stop $2.60 · target $2.79", href: "#GRAB" },
      { head: "RIGL · buy limit $4.19", size: "370 sh", levels: "stop $3.92 · target $4.73 · ≈ $1,550", href: "#RIGL" },
      { head: "PLUG · buy stop $8.80", size: "62 sh", levels: "stop $7.21 · target $9.50 · ≈ $546", href: "#PLUG" }
    ]);
  });

  test("empty states: no orders, every pick blocked, all in blackout; no ledger → no card", () => {
    let ctx = boot({ ledger: withPending([]) });
    assert.equal(ctx.$("orders-h").textContent, "📝 Orders for Mon 12/21");
    assert.equal(all(ctx.$("orders"), (n) => n.tagName === "P").map((p) => p.textContent).join("|"),
      "No limit orders for Mon 12/21.", "some picks are tradeable → no hint");

    ctx = boot({ ledger: withPending([PENDING[3]]) });
    assert.match(ctx.$("orders").textContent, /No limit orders for Mon 12\/21\./, "stale orders don't count");

    const gated = withBlackout(["NU"]);
    gated.stocks.forEach((s) => { s.setup.tradeable = false; });
    ctx = boot({ watchlist: gated, ledger: withPending([]) });
    assert.match(ctx.$("orders").textContent,
      /No pick qualifies: 1 in an earnings blackout ⛔, 9 don't pass the quality gates\./);

    const paused = structuredClone(gated);
    paused.market = { ...paused.market, regime: "risk_off" };
    ctx = boot({ watchlist: paused, ledger: withPending([]) });
    assert.match(ctx.$("orders").textContent, /Buys are paused while the market is risk-off\./);

    ctx = boot({ watchlist: withBlackout(WATCHLIST.stocks.map((s) => s.ticker)), ledger: withPending([]) });
    assert.match(ctx.$("orders").textContent, /Every pick is in an earnings blackout ⛔ — no new buys until after their reports\./);

    assert.equal(boot({ ledger: null }).$("orders"), null);
    const noPending = clone(LEDGER);
    delete noPending.pending;
    assert.equal(boot({ ledger: noPending }).$("orders"), null, "old ledger summaries without `pending`");
    assert.ok(boot({ ledger: null }).$("cards").children.length === 10, "the rest of the page still renders");
  });
});

describe("share math (same as tradebot/schema.py position_size)", () => {
  const { BZ } = boot();

  test("AAL 3.48/3.28 → 500 shares (float noise: 100 / 0.2 = 499.99…) and SOFI 3.74/3.51 → 434", () => {
    assert.equal(BZ.positionShares(3.48, 3.28, ACCOUNT), 500);
    assert.equal(BZ.positionShares(3.74, 3.51, ACCOUNT), 434);
  });

  test("matches Python for every fixture setup", () => {
    for (const s of WATCHLIST.stocks) {
      assert.equal(BZ.positionShares(s.setup.entry, s.setup.stop, ACCOUNT), PY_SHARES[s.ticker], s.ticker);
    }
  });

  test("capped by max position size; null when the order is unusable", () => {
    assert.equal(BZ.positionShares(3.48, 3.28, { size: 10000, risk_per_trade_pct: 1, max_position_pct: 5 }), 143);
    assert.equal(BZ.positionShares("3.48", "3.28", ACCOUNT), 500, "numeric strings are fine");
    assert.equal(BZ.positionShares(3.28, 3.48, ACCOUNT), null, "entry below stop");
    assert.equal(BZ.positionShares(3.48, 3.48, ACCOUNT), null, "entry == stop");
    assert.equal(BZ.positionShares(null, 3.28, ACCOUNT), null);
    assert.equal(BZ.positionShares(3.48, 0, ACCOUNT), null, "no stop");
    assert.equal(BZ.positionShares(3.48, 3.28, null), null, "no account");
    assert.equal(BZ.positionShares(3.48, 3.28, { size: 10000 }), null, "incomplete account");
    assert.equal(BZ.positionShares(50, 10, { size: 100, risk_per_trade_pct: 1, max_position_pct: 20 }), null, "0 shares");
  });
});

describe("earnings blackout", () => {
  test("⛔ chip on the card, 'no buys' text when in zone, alerts off, sorted after buyable cards", () => {
    const ctx = boot({ watchlist: withBlackout(["NU"]) });
    const card = ctx.$("card-NU");
    assert.ok(byClass("bk")(card));
    const chip = walk(card, byClass("chip-bk"));
    assert.equal(chip.textContent, "⛔ Earnings blackout · Thu 12/24");
    assert.equal(chip.title, "Earnings Thu, Dec 24: no new buys until after the report");
    assert.equal(walk(ctx.$("card-SOFI"), byClass("chip-bk")), null);
    assert.ok(!byClass("bk")(ctx.$("card-SOFI")));
    const dts = all(card, (n) => n.tagName === "DT");
    const alertsRow = dts.find((n) => n.textContent === "Alerts");
    const dd = alertsRow.parentNode.children[alertsRow.parentNode.children.indexOf(alertsRow) + 1];
    assert.equal(dd.textContent, "⛔ Off — earnings blackout");

    assert.equal(ctx.BZ.applyQuotes({ NU: 6.15 }), 1);
    const nu = ctx.BZ.snapshot().find((s) => s.ticker === "NU");
    assert.equal(nu.status, "in_zone");
    assert.ok(byClass("bk")(card) && byClass("s-in_zone")(card), card.className);
    assert.equal(walk(card, byClass("chip-bk")).textContent, "⛔ Earnings blackout · Thu 12/24", "survives a repaint");
    assert.equal(walk(card, byClass("dist")).textContent, "In the zone — no buys until after earnings");

    ctx.BZ.setSort("closest");
    const order = ctx.BZ.snapshot().sort((a, b) => a.position - b.position).map((s) => s.ticker);
    const buyable = ["SOFI", "RIGL", "PLUG", "GRAB", "KOS", "HL", "AAL"];
    for (const t of buyable) assert.ok(order.indexOf(t) < order.indexOf("NU"), t + " before NU: " + order.join(" "));
  });

  test("live quotes set before load (window.BUYZONE_LIVE) keep the blackout", () => {
    const ctx = boot({ watchlist: withBlackout(["NU"]), live: { NU: { price: 6.25, prev_close: 6.47 } } });
    const nu = ctx.BZ.snapshot().find((s) => s.ticker === "NU");
    assert.equal(nu.price, 6.25);
    assert.equal(nu.status, "near");
    assert.equal(walk(ctx.$("card-NU"), byClass("dist")).textContent, "0.8% above the zone — no buys until after earnings");
  });

  test("old data without the flag: no chip anywhere", () => {
    const ctx = boot();
    assert.equal(all(ctx.$("cards"), byClass("chip-bk")).length, 0);
    assert.equal(all(ctx.$("cards"), byClass("bk")).length, 0);
  });
});
