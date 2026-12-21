"use strict";
// Tests for phone/BuyZone.js and phone/Install-BuyZone.js (Scriptable scripts) under a mocked,
// strict Scriptable runtime. No network. Run: node --test tests/phone/
const { test, describe, before, after } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..", "..");
const SCRIPT_SRC = fs.readFileSync(path.join(ROOT, "phone", "BuyZone.js"), "utf8");
const INSTALLER_SRC = fs.readFileSync(path.join(ROOT, "phone", "Install-BuyZone.js"), "utf8");
const FIXTURE = JSON.parse(fs.readFileSync(path.join(ROOT, "tests", "fixtures", "watchlist_sample.json"), "utf8"));
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

const KEY = "buyzone_github_token";
const TOKEN = "github_pat_TEST_123";
const API = "https://api.github.com/repos/EncodedOsprey/BuyZone";
const RAW = "https://raw.githubusercontent.com/EncodedOsprey/BuyZone/main/";
const ICLOUD_DOCS = "/var/mobile/Library/Mobile Documents/iCloud~dk~simonbs~Scriptable/Documents";
const LOCAL_DOCS = "/var/mobile/Containers/Data/Application/0A1B2C/Documents";
const SCRIPT_FILE = "/private" + ICLOUD_DOCS + "/BuyZone.js"; // Scriptable reports iCloud paths with /private
const TICKERS = new Set(FIXTURE.stocks.map((s) => s.ticker));
const DASHBOARD_HTML = "<!doctype html><html><body><div id=\"cards\"></div>" +
  "<script>window.BuyZone={applyQuotes:function(m){return Object.keys(m).length}}</script></body></html>";

// Live prices used by the integration tests: SOFI dips into its zone, PLUG breaks out on heavy
// volume, GRAB falls through its stop; everything else trades at the last close.
const LIVE = Object.assign(Object.fromEntries(FIXTURE.stocks.map((s) => [s.ticker, s.last_close])),
  { SOFI: 3.7, PLUG: 8.95, GRAB: 2.3 });
const LIVE_ORDER = ["SOFI", "AAL", "RIGL", "PLUG", "HL", "NU", "KOS", "GRAB", "AMCR", "RXRX"];
const STATIC_ORDER = ["AAL", "RIGL", "GRAB", "HL", "NU", "SOFI", "PLUG", "KOS", "AMCR", "RXRX"];
const TOKEN_LABEL = "🔑 Add/Update token (only for Run scan)";
const SHEET = ["📊 Open dashboard", "🔔 Check now", "🔄 Run full scan now", "⬆️ Update this script",
  TOKEN_LABEL, "Cancel"];

function etKey(d) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit",
    day: "2-digit" }).format(d);
}
function freshWatchlist() {
  const wl = structuredClone(FIXTURE);
  wl.generated_at = new Date(Date.now() - 3600e3).toISOString();
  wl.next_session = etKey(new Date());
  return wl;
}
function yahooChart(ticker, price, opts = {}) {
  const now = Math.floor((opts.now ?? Date.now()) / 1000);
  const r2 = (x) => Math.round(x * 100) / 100;
  return {
    chart: {
      result: [{
        meta: {
          currency: "USD", symbol: ticker, regularMarketPrice: price, chartPreviousClose: opts.prev ?? r2(price * 0.98),
          regularMarketDayHigh: r2(price * 1.02), regularMarketDayLow: r2(price * 0.97),
          regularMarketVolume: opts.volume ?? 1e6, regularMarketTime: now,
          currentTradingPeriod: { regular: { start: now - 3 * 3600, end: now + 3.5 * 3600 } },
        },
        timestamp: [now - 600, now - 300],
        indicators: { quote: [{ close: [price, price], high: [price, price], low: [price, price], volume: [5, 5] }] },
      }],
      error: null,
    },
  };
}

// ---------------------------------------------------------------------------------------------
// Mock Scriptable runtime (strict: unknown property writes throw, unknown reads are recorded)
// ---------------------------------------------------------------------------------------------
const GLOBALS = ["Request", "Keychain", "FileManager", "ListWidget", "WidgetStack", "WidgetText", "WidgetImage",
  "WidgetSpacer", "Font", "Color", "LinearGradient", "Size", "Point", "Notification", "Alert", "WebView", "Safari",
  "Script", "DateFormatter", "Device", "config", "args"];
const SAVED = Object.fromEntries(GLOBALS.map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
const IGNORED_READS = new Set(["then", "toJSON", "constructor", "inspect", "nodeType", "asymmetricMatch", "$$typeof",
  "valueOf", "toString"]);
const isStr = (v) => typeof v === "string";

function strict(rt, target, name, validators = {}) {
  return new Proxy(target, {
    get(t, k, recv) {
      if (typeof k === "string" && !(k in t) && !IGNORED_READS.has(k)) rt.violations.push("read " + name + "." + k);
      return Reflect.get(t, k, recv);
    },
    set(t, k, v) {
      if (typeof k !== "string" || !(k in t)) throw new TypeError(name + "." + String(k) + " is not a Scriptable API");
      if (validators[k] && !validators[k](v)) throw new TypeError(name + "." + k + ": invalid value " + String(v));
      t[k] = v;
      return true;
    },
  });
}

function installRuntime(opts = {}) {
  const rt = {
    violations: [], unexpected: [], requests: [], notifications: [], alerts: [], webviews: [], safari: [],
    widgets: [], writes: [], dispatches: [], completed: 0, shortcutOutput: undefined, inflight: 0, maxInflight: 0,
    keychain: new Map(), files: new Map(Object.entries(opts.files || {})),
    watchlist: opts.watchlist || freshWatchlist(), watchlistStatus: 200,
    dashboardStatus: 200, dashboardHTML: DASHBOARD_HTML, scriptText: SCRIPT_SRC, scriptStatus: 200,
    dispatchStatus: 204, repoStatus: 200, tokenStatus: 200, repoPrivate: false,
    prices: Object.assign({}, LIVE), volumes: { PLUG: 60e6 }, yahooFail: null, icloudDisabled: false,
    responder: opts.responder || ((a) => (a.mode === "sheet" ? "Cancel" : a.actions[0])),
    evalResult: 10, scriptName: "BuyZone",
  };
  if (opts.token !== null) rt.keychain.set(KEY, opts.token || TOKEN);
  let seq = 0;

  // the repo's files, as served by both the contents API and raw.githubusercontent.com
  function serveFile(file, notFound) {
    if (file === "data/watchlist.json") {
      return rt.watchlistStatus === 200 ? { status: 200, body: JSON.stringify(rt.watchlist) }
        : { status: rt.watchlistStatus, body: JSON.stringify({ message: "Server Error" }) };
    }
    if (file === "docs/index.html") {
      return rt.dashboardStatus === 200 ? { status: 200, body: rt.dashboardHTML } : notFound;
    }
    if (file === "phone/BuyZone.js") {
      if (rt.scriptStatus === 200) return { status: 200, body: rt.scriptText };
      return rt.scriptStatus === 404 ? notFound : { status: rt.scriptStatus, body: "Service Unavailable" };
    }
    return notFound;
  }

  function handle(req) {
    const { url, method, headers } = req;
    if (url.startsWith("https://api.github.com/")) {
      if (headers.Authorization !== "Bearer " + rt.keychain.get(KEY)) rt.violations.push("auth header on " + url);
      if (headers["X-GitHub-Api-Version"] !== "2022-11-28") rt.violations.push("API version on " + url);
    }
    const contents = /^https:\/\/api\.github\.com\/repos\/EncodedOsprey\/BuyZone\/contents\/([^?]+)\?ref=main$/.exec(url);
    if (contents && method === "GET") {
      if (headers.Accept !== "application/vnd.github.raw+json") rt.violations.push("raw Accept on " + url);
      if (rt.tokenStatus !== 200) {
        return { status: rt.tokenStatus, body: JSON.stringify({ message: "Bad credentials" }) };
      }
      return serveFile(decodeURIComponent(contents[1]), { status: 404, body: JSON.stringify({ message: "Not Found" }) });
    }
    const raw = /^https:\/\/raw\.githubusercontent\.com\/EncodedOsprey\/BuyZone\/main\/(.+)$/.exec(url);
    if (raw && method === "GET") {
      // public downloads must never carry the token
      if (Object.keys(headers).some((h) => h.toLowerCase() === "authorization")) rt.violations.push("token sent to " + url);
      const notFound = { status: 404, body: "404: Not Found" };
      if (rt.repoPrivate) return notFound;
      return serveFile(decodeURIComponent(raw[1]), notFound);
    }
    if (url === API + "/actions/workflows/scan.yml/dispatches" && method === "POST") {
      rt.dispatches.push({ body: JSON.parse(req.body), headers });
      return { status: rt.dispatchStatus,
        body: rt.dispatchStatus === 204 ? "" : JSON.stringify({ message: "Resource not accessible by personal access token" }) };
    }
    if (url === API && method === "GET") {
      return { status: rt.repoStatus, body: JSON.stringify({ full_name: "EncodedOsprey/BuyZone", private: true }) };
    }
    const yahoo = /^https:\/\/query1\.finance\.yahoo\.com\/v8\/finance\/chart\/([^?]+)\?range=1d&interval=5m$/.exec(url);
    if (yahoo && method === "GET") {
      if (!/^Mozilla\/5\.0 /.test(headers["User-Agent"] || "")) rt.violations.push("browser UA on " + url);
      if (!(req.timeoutInterval > 0 && req.timeoutInterval <= 10)) rt.violations.push("timeout on " + url);
      const t = decodeURIComponent(yahoo[1]);
      if (rt.yahooFail === "throw") throw new Error("The request timed out.");
      if (rt.yahooFail === "html") return { status: 429, body: "<html><body>Too Many Requests</body></html>" };
      if (!(t in rt.prices)) {
        return { status: 404, body: JSON.stringify({ chart: { result: null, error: { code: "Not Found" } } }) };
      }
      return { status: 200, body: JSON.stringify(yahooChart(t, rt.prices[t], { volume: rt.volumes[t] })) };
    }
    rt.unexpected.push(method + " " + url);
    throw new Error("Unexpected request " + method + " " + url);
  }

  class Request {
    constructor(url) {
      if (!isStr(url)) throw new TypeError("new Request(url) needs a string");
      this.url = url; this.method = "GET"; this.headers = {}; this.body = null; this.timeoutInterval = 60;
      this.onRedirect = null; this.allowInsecureRequest = false; this.response = null;
      return strict(rt, this, "Request", {
        url: isStr, method: isStr, body: isStr, headers: (v) => v && typeof v === "object" && Object.values(v).every(isStr),
        timeoutInterval: (v) => typeof v === "number" && v > 0,
      });
    }
    async _send() {
      const req = { url: this.url, method: this.method, headers: Object.assign({}, this.headers), body: this.body,
        timeoutInterval: this.timeoutInterval };
      rt.requests.push(req);
      rt.inflight++;
      rt.maxInflight = Math.max(rt.maxInflight, rt.inflight);
      try {
        await new Promise((r) => setTimeout(r, 2));
        const res = handle(req);
        this.response = { statusCode: res.status, url: this.url, headers: {}, cookies: [], mimeType: "text/plain" };
        return res.body;
      } finally {
        rt.inflight--;
      }
    }
    async loadString() { return String(await this._send()); }
    async loadJSON() { return JSON.parse(await this._send()); }
    async load() { throw new Error("Request.load is not mocked"); }
    async loadImage() { throw new Error("Request.loadImage is not mocked"); }
  }

  const Keychain = strict(rt, {
    contains: (k) => rt.keychain.has(k),
    get: (k) => {
      if (!rt.keychain.has(k)) throw new Error("No item in the keychain for " + k);
      return rt.keychain.get(k);
    },
    set: (k, v) => {
      if (!isStr(k) || !isStr(v)) throw new TypeError("Keychain.set(key, string)");
      rt.keychain.set(k, v);
    },
    remove: (k) => { rt.keychain.delete(k); },
  }, "Keychain");

  class FM {
    constructor(kind, docs) {
      this._kind = kind; this._docs = docs;
      return strict(rt, this, "FileManager." + kind + "()");
    }
    documentsDirectory() { return this._docs; }
    libraryDirectory() { return this._docs.replace(/Documents$/, "Library"); }
    cacheDirectory() { return this._docs.replace(/Documents$/, "Caches"); }
    temporaryDirectory() { return this._docs.replace(/Documents$/, "tmp"); }
    joinPath(a, b) {
      if (!isStr(a) || !isStr(b)) throw new TypeError("joinPath(string, string)");
      return a.replace(/\/+$/, "") + "/" + b.replace(/^\/+/, "");
    }
    fileExists(p) { return rt.files.has(p); }
    isDirectory(p) { return [...rt.files.keys()].some((k) => k.startsWith(p + "/")); }
    readString(p) {
      if (!rt.files.has(p)) throw new Error("The file " + p + " doesn't exist.");
      return rt.files.get(p);
    }
    writeString(p, s) {
      if (!isStr(p) || !isStr(s)) throw new TypeError("writeString(path, string)");
      rt.files.set(p, s);
      rt.writes.push({ fm: this._kind, path: p, text: s });
    }
    remove(p) { rt.files.delete(p); }
    modificationDate(p) { return rt.files.has(p) ? new Date() : null; }
    creationDate(p) { return rt.files.has(p) ? new Date() : null; }
    fileName(p, ext) { const n = p.split("/").pop(); return ext ? n : n.replace(/\.[^.]*$/, ""); }
    isFileStoredIniCloud() { return this._kind === "icloud"; }
    isFileDownloaded() { return true; }
    async downloadFileFromiCloud() {}
    listContents(dir) { return [...rt.files.keys()].filter((k) => k.startsWith(dir + "/")).map((k) => k.slice(dir.length + 1)); }
    createDirectory() {}
  }
  const FileManager = strict(rt, {
    local: () => new FM("local", LOCAL_DOCS),
    iCloud: () => {
      if (rt.icloudDisabled) throw new Error("iCloud is not enabled on this device.");
      return new FM("icloud", ICLOUD_DOCS);
    },
  }, "FileManager");

  class Color {
    constructor(hex, alpha) {
      if (!isStr(hex) || !/^#?([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(hex)) throw new TypeError("Color: bad hex " + hex);
      if (alpha !== undefined && !(alpha >= 0 && alpha <= 1)) throw new TypeError("Color: bad alpha " + alpha);
      this.hex = hex.replace("#", "").toUpperCase();
      this.alpha = alpha === undefined ? 1 : alpha;
    }
    static white() { return new Color("#ffffff"); }
    static black() { return new Color("#000000"); }
    static clear() { return new Color("#000000", 0); }
    static dynamic(light) { return light; }
  }
  class Font {
    constructor(name, size) { this.name = name; this.size = size; }
  }
  for (const m of ["systemFont", "ultraLightSystemFont", "thinSystemFont", "lightSystemFont", "regularSystemFont",
    "mediumSystemFont", "semiboldSystemFont", "boldSystemFont", "heavySystemFont", "blackSystemFont", "italicSystemFont",
    "regularMonospacedSystemFont", "mediumMonospacedSystemFont", "semiboldMonospacedSystemFont",
    "boldMonospacedSystemFont", "regularRoundedSystemFont", "mediumRoundedSystemFont", "semiboldRoundedSystemFont",
    "boldRoundedSystemFont"]) {
    Font[m] = (size) => {
      if (typeof size !== "number" || !(size > 0)) throw new TypeError("Font." + m + "(size) needs a number");
      return new Font(m, size);
    };
  }
  for (const m of ["largeTitle", "title1", "title2", "title3", "headline", "subheadline", "body", "callout", "footnote",
    "caption1", "caption2"]) Font[m] = () => new Font(m, 0);
  class Point { constructor(x, y) { this.x = x; this.y = y; } }
  class Size {
    constructor(w, h) {
      if (typeof w !== "number" || typeof h !== "number") throw new TypeError("new Size(width, height)");
      this.width = w; this.height = h;
    }
  }
  class LinearGradient {
    constructor() {
      this.colors = []; this.locations = []; this.startPoint = null; this.endPoint = null;
      return strict(rt, this, "LinearGradient", {
        colors: (v) => Array.isArray(v) && v.every((c) => c instanceof Color),
        locations: (v) => Array.isArray(v) && v.every((x) => typeof x === "number" && x >= 0 && x <= 1),
        startPoint: (v) => v instanceof Point, endPoint: (v) => v instanceof Point,
      });
    }
  }
  const isColor = (v) => v instanceof Color;
  class WidgetText {
    constructor(text) {
      this._kind = "text"; this._align = null; this.text = text; this.textColor = null; this.font = null;
      this.textOpacity = 1; this.lineLimit = 0; this.minimumScaleFactor = 1; this.shadowColor = null;
      this.shadowRadius = 0; this.shadowOffset = null; this.url = null;
      return strict(rt, this, "WidgetText", {
        text: isStr, font: (v) => v instanceof Font, textColor: isColor, url: isStr,
        lineLimit: (v) => Number.isInteger(v) && v >= 0,
        minimumScaleFactor: (v) => typeof v === "number" && v > 0 && v <= 1,
      });
    }
    leftAlignText() { this._align = "left"; }
    centerAlignText() { this._align = "center"; }
    rightAlignText() { this._align = "right"; }
  }
  class WidgetSpacer {
    constructor(length) {
      this._kind = "spacer"; this.length = length === undefined ? null : length;
      return strict(rt, this, "WidgetSpacer");
    }
  }
  class WidgetImage {
    constructor() { this._kind = "image"; return strict(rt, this, "WidgetImage"); }
  }
  const container = {
    addText(text) {
      if (!isStr(text)) throw new TypeError("addText expects a string, got " + typeof text);
      const t = new WidgetText(text);
      this._items.push(t);
      return t;
    },
    addStack() {
      const s = new WidgetStack();
      this._items.push(s);
      return s;
    },
    addSpacer(length) {
      if (length !== undefined && length !== null && !(typeof length === "number" && length >= 0)) {
        throw new TypeError("addSpacer(length) needs a number");
      }
      const s = new WidgetSpacer(length);
      this._items.push(s);
      return s;
    },
    addImage() {
      const i = new WidgetImage();
      this._items.push(i);
      return i;
    },
    setPadding(top, leading, bottom, trailing) {
      if (![top, leading, bottom, trailing].every((v) => typeof v === "number")) throw new TypeError("setPadding(4 numbers)");
      this._padding = [top, leading, bottom, trailing];
    },
    useDefaultPadding() { this._padding = null; },
  };
  class WidgetStack {
    constructor() {
      this._kind = "stack"; this._items = []; this._padding = null; this._layout = "horizontal"; this._align = null;
      this.backgroundColor = null; this.backgroundImage = null; this.backgroundGradient = null; this.spacing = 0;
      this.size = null; this.cornerRadius = 0; this.borderWidth = 0; this.borderColor = null; this.url = null;
      return strict(rt, this, "WidgetStack", {
        size: (v) => v instanceof Size, spacing: (v) => typeof v === "number", url: isStr, backgroundColor: isColor,
        backgroundGradient: (v) => v instanceof LinearGradient,
      });
    }
    layoutHorizontally() { this._layout = "horizontal"; }
    layoutVertically() { this._layout = "vertical"; }
    topAlignContent() { this._align = "top"; }
    centerAlignContent() { this._align = "center"; }
    bottomAlignContent() { this._align = "bottom"; }
  }
  Object.assign(WidgetStack.prototype, container);
  class ListWidget {
    constructor() {
      this._kind = "widget"; this._items = []; this._padding = null;
      this.backgroundColor = null; this.backgroundImage = null; this.backgroundGradient = null;
      this.addAccessoryWidgetBackground = false; this.spacing = 0; this.url = null; this.refreshAfterDate = null;
      return strict(rt, this, "ListWidget", {
        backgroundColor: isColor, backgroundGradient: (v) => v instanceof LinearGradient, url: isStr,
        refreshAfterDate: (v) => v instanceof Date && !isNaN(v.getTime()), spacing: (v) => typeof v === "number",
        addAccessoryWidgetBackground: (v) => typeof v === "boolean",
      });
    }
    async presentSmall() {}
    async presentMedium() {}
    async presentLarge() {}
    async presentAccessoryRectangular() {}
  }
  Object.assign(ListWidget.prototype, container);

  class Notification {
    constructor() {
      this.identifier = "uuid-" + (++seq); this.title = ""; this.subtitle = ""; this.body = "";
      this.preferredContentHeight = null; this.badge = null; this.threadIdentifier = ""; this.userInfo = {};
      this.sound = null; this.openURL = null; this.deliveryDate = null; this.nextTriggerDate = null;
      this.scriptName = null; this.actions = [];
      return strict(rt, this, "Notification", {
        identifier: isStr, title: isStr, subtitle: isStr, body: isStr, threadIdentifier: isStr, openURL: isStr,
      });
    }
    async schedule() {
      rt.notifications.push({ identifier: this.identifier, title: this.title, body: this.body, openURL: this.openURL,
        threadIdentifier: this.threadIdentifier });
    }
    async remove() {}
    setTriggerDate() {}
    addAction() {}
    static async allPending() { return []; }
    static async allDelivered() { return []; }
    static async removePending() {}
    static async removeDelivered() {}
  }

  class Alert {
    constructor() {
      this.title = ""; this.message = ""; this._actions = []; this._fields = []; this._values = null;
      return strict(rt, this, "Alert", { title: isStr, message: isStr });
    }
    addAction(t) { this._add(t, "default"); }
    addDestructiveAction(t) { this._add(t, "destructive"); }
    addCancelAction(t) { this._add(t, "cancel"); }
    _add(t, kind) {
      if (!isStr(t)) throw new TypeError("Alert actions need a title");
      this._actions.push({ title: t, kind: kind });
    }
    addTextField(placeholder, text) { this._fields.push({ placeholder: placeholder || "", text: text || "", secure: false }); }
    addSecureTextField(placeholder, text) { this._fields.push({ placeholder: placeholder || "", text: text || "", secure: true }); }
    textFieldValue(i) {
      if (!this._values || i >= this._fields.length) throw new Error("textFieldValue(" + i + ") is not available");
      return this._values[i];
    }
    async present() { return this._show("alert"); }
    async presentAlert() { return this._show("alert"); }
    async presentSheet() { return this._show("sheet"); }
    async _show(mode) {
      const info = { mode: mode, title: this.title, message: this.message, actions: this._actions.map((a) => a.title),
        fields: this._fields.map((f) => Object.assign({}, f)) };
      rt.alerts.push(info);
      let answer = rt.responder(info);
      this._values = this._fields.map((f) => f.text);
      if (answer && typeof answer === "object") {
        if (answer.values) this._values = answer.values.slice();
        answer = answer.label;
      }
      const action = this._actions.find((a) => a.title === answer);
      if (!action) throw new Error("Test responder picked " + answer + "; alert offers " + info.actions.join(" | "));
      return action.kind === "cancel" ? -1 : this._actions.filter((a) => a.kind !== "cancel").indexOf(action);
    }
  }

  class WebView {
    constructor() {
      this.shouldAllowRequest = null; this._html = null; this._url = null; this._js = []; this._presented = [];
      rt.webviews.push(this);
      return strict(rt, this, "WebView", { shouldAllowRequest: (v) => typeof v === "function" });
    }
    async loadHTML(html) {
      if (!isStr(html)) throw new TypeError("loadHTML(string)");
      this._html = html;
    }
    async loadURL(url) { this._url = url; }
    async evaluateJavaScript(js) {
      if (!isStr(js)) throw new TypeError("evaluateJavaScript(string)");
      if (this._html === null && this._url === null) throw new Error("evaluateJavaScript before load");
      this._js.push(js);
      return rt.evalResult;
    }
    async getHTML() { return this._html; }
    async waitForLoad() {}
    async present(fullscreen) { this._presented.push(fullscreen === true); }
  }

  class DateFormatter {
    constructor() {
      this.dateFormat = ""; this.locale = "en_US"; this._date = "medium"; this._time = "medium";
      return strict(rt, this, "DateFormatter", { dateFormat: isStr, locale: isStr });
    }
    useNoDateStyle() { this._date = "none"; }
    useShortDateStyle() { this._date = "short"; }
    useMediumDateStyle() { this._date = "medium"; }
    useNoTimeStyle() { this._time = "none"; }
    useShortTimeStyle() { this._time = "short"; }
    useMediumTimeStyle() { this._time = "medium"; }
    string(date) {
      if (!(date instanceof Date)) throw new TypeError("DateFormatter.string(Date)");
      return this._date === "none" && this._time === "short"
        ? date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }) : date.toISOString();
    }
    date(s) { return new Date(s); }
  }

  const Script = strict(rt, {
    name: () => rt.scriptName,
    complete: () => { rt.completed++; },
    setWidget: (w) => {
      if (!(w instanceof ListWidget)) throw new TypeError("Script.setWidget(ListWidget)");
      rt.widgets.push(w);
    },
    setShortcutOutput: (v) => { rt.shortcutOutput = v; },
  }, "Script");
  const Safari = strict(rt, {
    open: (url) => { rt.safari.push(url); },
    openInApp: async (url) => { rt.safari.push(url); },
  }, "Safari");
  const Device = strict(rt, {
    name: () => "iPhone", model: () => "iPhone", systemName: () => "iOS", systemVersion: () => "26.0",
    isPhone: () => true, isPad: () => false, screenSize: () => new Size(373, 678), screenScale: () => 3,
    isUsingDarkAppearance: () => true, locale: () => "en_US", language: () => "en",
  }, "Device");

  const family = opts.family || null;
  const accessory = !!family && family.startsWith("accessory");
  const config = strict(rt, {
    runsInApp: !family, runsInActionExtension: false, runsWithSiri: false, runsInWidget: !!family && !accessory,
    runsInAccessoryWidget: accessory, runsInNotification: false, runsFromHomeScreen: false, widgetFamily: family,
  }, "config");
  const args = strict(rt, {
    plainTexts: [], urls: [], fileURLs: [], images: [], queryParameters: opts.query || {}, notification: null,
    shortcutParameter: opts.shortcut === undefined ? null : opts.shortcut, widgetParameter: null,
  }, "args");

  Object.assign(globalThis, {
    Request, Keychain, FileManager, ListWidget, WidgetStack, WidgetText, WidgetImage, WidgetSpacer, Font, Color,
    LinearGradient, Size, Point, Notification, Alert, WebView, Safari, Script, DateFormatter, Device, config, args,
  });
  return rt;
}

after(() => {
  for (const k of GLOBALS) {
    if (SAVED[k]) Object.defineProperty(globalThis, k, SAVED[k]);
    else delete globalThis[k];
  }
});

async function loadScript(filename = SCRIPT_FILE) {
  const mod = { exports: {}, filename: filename };
  await new AsyncFunction("module", SCRIPT_SRC)(mod);
  return mod.exports;
}
async function runMain(filename) {
  return (await loadScript(filename)).main();
}
function walk(node, kind) {
  const out = [];
  (function visit(n) {
    for (const it of n._items) {
      if (it._kind === kind) out.push(it);
      if (it._kind === "stack") visit(it);
    }
  })(node);
  return out;
}
const texts = (node) => walk(node, "text").map((t) => t.text);
const stacks = (node) => walk(node, "stack");
function assertClean(rt) {
  assert.deepEqual(rt.violations, [], "Scriptable API misuse");
  assert.deepEqual(rt.unexpected, [], "unexpected network requests");
}
const ticker = (n) => n.title.split(" ")[1];

// ---------------------------------------------------------------------------------------------
// Pure functions
// ---------------------------------------------------------------------------------------------
describe("pure helpers", () => {
  let M;
  const stock = (t) => FIXTURE.stocks.find((s) => s.ticker === t);
  before(async () => { M = await loadScript(); });

  test("exports the config the spec asks for", () => {
    assert.equal(M.OWNER, "EncodedOsprey");
    assert.equal(M.REPO, "BuyZone");
    assert.equal(M.BRANCH, "main");
    assert.equal(M.WATCHLIST_PATH, "data/watchlist.json");
    assert.equal(M.DASHBOARD_PATH, "docs/index.html");
    assert.equal(M.SCRIPT_PATH, "phone/BuyZone.js");
    assert.equal(M.SCAN_WORKFLOW, "scan.yml");
    assert.equal(M.APPROACH_PCT, 1.5);
    assert.equal(M.KEYCHAIN_KEY, KEY);
  });

  test("liveStatus follows the watcher rules", () => {
    const cases = [
      ["SOFI", 3.7, "in_zone"], ["SOFI", 3.67, "in_zone"], ["SOFI", 3.78, "in_zone"], ["SOFI", 3.6, "below_zone"],
      ["SOFI", 3.51, "below_zone"], ["SOFI", 3.4, "invalidated"], ["SOFI", 3.8, "near"], ["SOFI", 3.83, "near"],
      ["SOFI", 3.9, "waiting"], ["SOFI", 4.12, "breakout"], ["PLUG", 8.0, "extended"], ["PLUG", 7.9, "near"],
      ["PLUG", 8.8, "breakout"], ["GRAB", 2.3, "invalidated"], ["RXRX", 2.8, "invalidated"], ["RXRX", 2.99, "invalidated"],
      ["AMCR", 7.9, "no_setup"], ["SOFI", null, "waiting"], ["SOFI", "bad", "waiting"], ["SOFI", 0, "waiting"],
    ];
    for (const [t, p, want] of cases) assert.equal(M.liveStatus(stock(t), p, 1.5), want, t + " @ " + p);
    assert.equal(M.liveStatus(stock("SOFI"), 3.83), "near", "default approach 1.5%");
    assert.equal(M.liveStatus(stock("SOFI"), 3.83, 0.5), "waiting");
    const noZone = { setup: { status: "waiting", zone_low: null, zone_high: null, breakout: { trigger: 5 } } };
    assert.equal(M.liveStatus(noZone, 5.1), "breakout");
    assert.equal(M.liveStatus(noZone, 4.9), "waiting");
    assert.equal(M.liveStatus({ ticker: "X", setup: null }, 3), "no_setup");
    assert.ok(Math.abs(M.liveDistance(stock("SOFI"), 3.7) - (3.7 - 3.78) / 3.7 * 100) < 1e-9);
    assert.equal(M.liveDistance(stock("SOFI"), null), null);
  });

  test("parseYahooChart reads meta and falls back to the series", () => {
    const q = M.parseYahooChart(yahooChart("SOFI", 3.7, { now: 1766418000000, prev: 3.9, volume: 12345 }));
    assert.equal(q.price, 3.7);
    assert.equal(q.prev_close, 3.9);
    assert.equal(q.day_high, 3.77);
    assert.equal(q.day_low, 3.59);
    assert.equal(q.volume, 12345);
    assert.equal(q.time, 1766418000000);
    assert.equal(q.session_end - q.session_start, 6.5 * 3600e3);

    const j = yahooChart("NU", 6.2);
    const m = j.chart.result[0].meta;
    delete m.regularMarketPrice; delete m.chartPreviousClose; delete m.regularMarketDayHigh; delete m.regularMarketDayLow;
    m.previousClose = 6.1;
    j.chart.result[0].indicators.quote[0] = { close: [6.0, null, 6.3, null], high: [6.4, null, 6.35], low: [5.9, 0, 6.1] };
    const f = M.parseYahooChart(j);
    assert.deepEqual([f.price, f.prev_close, f.day_high, f.day_low], [6.3, 6.1, 6.4, 5.9]);

    assert.equal(M.parseYahooChart({ chart: { result: null, error: { code: "Not Found" } } }), null);
    assert.equal(M.parseYahooChart({ chart: { result: [{ meta: { regularMarketPrice: 0 } }] } }), null);
    assert.equal(M.parseYahooChart(null), null);
    assert.equal(M.parseYahooChart("<html>"), null);
  });

  test("rows sort by closeness to the buy zone, with short widget labels", () => {
    const rows = M.buildRows(FIXTURE, {}, 1.5);
    assert.deepEqual(rows.map((r) => r.ticker), STATIC_ORDER);
    assert.ok(rows.every((r) => !r.live));
    const labels = Object.fromEntries(rows.map((r) => [r.ticker, M.shortStatus(r)]));
    assert.deepEqual(labels, { AAL: "IN ZONE", RIGL: "IN ZONE", GRAB: "BELOW", HL: "2.4% ↓", NU: "4.2% ↓",
      SOFI: "4.5% ↓", PLUG: "🔥 ext", KOS: "7.7% ↓", AMCR: "—", RXRX: "INVALID" });

    const quotes = Object.fromEntries(Object.entries(LIVE).map(([t, p]) => [t, { price: p, prev_close: p * 1.02 }]));
    quotes.AAL = { price: "n/a" };
    quotes.ZZZZ = { price: 1 };
    const live = M.buildRows(FIXTURE, quotes, 1.5);
    assert.deepEqual(live.map((r) => r.ticker), LIVE_ORDER);
    const by = Object.fromEntries(live.map((r) => [r.ticker, r]));
    assert.equal(by.SOFI.status, "in_zone");
    assert.equal(by.PLUG.status, "breakout");
    assert.equal(M.shortStatus(by.PLUG), "🚀 BO");
    assert.equal(by.GRAB.status, "invalidated");
    assert.equal(by.AAL.live, false, "unusable quote falls back to the last close");
    assert.equal(by.AAL.price, 3.49);
    assert.ok(Math.abs(by.SOFI.chg - (1 / 1.02 - 1) * 100) < 1e-9);
    assert.equal(M.shortStatus({ status: "near", dist: 0.84 }), "0.8% ↓");
    assert.equal(M.shortStatus({ status: "waiting", dist: null }), "WAIT");
    assert.deepEqual(M.summaryLines(live, 2), ["🟢 SOFI $3.70 · IN ZONE", "🟢 AAL $3.49 · IN ZONE (last close)"]);
  });

  test("pickAlerts notifies fresh in-zone (tradeable) and confirmed breakouts once per day", () => {
    const now = new Date("2026-12-21T16:00:00Z"); // Monday 11:00 ET
    const session = { session_start: Date.parse("2026-12-21T14:30:00Z"), session_end: Date.parse("2026-12-21T21:00:00Z") };
    const quote = (price, extra) => Object.assign({ price: price, prev_close: price, time: now.getTime() - 60e3,
      volume: 1e6 }, session, extra);
    const quotes = { SOFI: quote(3.7), PLUG: quote(8.95, { volume: 10e6 }), RIGL: quote(4.2), NU: quote(6.4) };
    const wl = structuredClone(FIXTURE);
    wl.stocks.find((s) => s.ticker === "RIGL").setup.tradeable = false;

    const first = M.pickAlerts(M.buildRows(wl, quotes, 1.5), null, now);
    assert.deepEqual(first.alerts.map((a) => a.key), ["SOFI:in_zone", "PLUG:breakout"]);
    assert.equal(first.state.day, "2026-12-21");
    assert.ok(first.alerts[1].pace > 1.5);

    const again = M.pickAlerts(M.buildRows(wl, quotes, 1.5), first.state, new Date(now.getTime() + 3600e3));
    assert.deepEqual(again.alerts, [], "deduped for the rest of the day");

    const tomorrow = new Date(now.getTime() + 86400e3);
    const q2 = Object.fromEntries(Object.entries(quotes).map(([t, q]) => [t, Object.assign({}, q, {
      time: tomorrow.getTime() - 60e3, session_start: q.session_start + 86400e3, session_end: q.session_end + 86400e3 })]));
    const next = M.pickAlerts(M.buildRows(wl, q2, 1.5), first.state, tomorrow);
    assert.deepEqual(next.alerts.map((a) => a.key), ["SOFI:in_zone", "PLUG:breakout"]);
    assert.equal(next.state.day, "2026-12-22");

    const stale = M.pickAlerts(M.buildRows(wl, quotes, 1.5), null, tomorrow);
    assert.deepEqual(stale.alerts, [], "yesterday's quote never alerts");

    const thin = M.pickAlerts(M.buildRows(wl, { PLUG: quote(8.95, { volume: 3e6 }) }, 1.5), null, now);
    assert.deepEqual(thin.alerts, [], "breakout needs volume pace >= volume_mult");

    const down = structuredClone(wl);
    down.stocks.find((s) => s.ticker === "PLUG").setup.regime = "downtrend";
    assert.deepEqual(M.pickAlerts(M.buildRows(down, { PLUG: quote(8.95, { volume: 10e6 }) }, 1.5), null, now).alerts, []);

    const sofi = M.alertText(first.alerts[0]);
    assert.equal(sofi.title, "🟢 SOFI in the buy zone · $3.70");
    assert.match(sofi.body, /Zone \$3\.67–\$3\.78 · limit buy \$3\.74/);
    assert.match(sofi.body, /Stop \$3\.51 · targets \$4\.20/);
    assert.match(sofi.body, /Size ≈ 434 sh \(\$1,623\) · risk \$100/);
    const plug = M.alertText(first.alerts[1]);
    assert.equal(plug.title, "🚀 PLUG breakout · $8.95");
    assert.match(plug.body, /Above the buy-stop \$8\.79 on \d+\.\d× volume pace/);
  });

  test("earnings blackout: ⛔ marker, 'no buys' text, sorted after actionable rows, never notifies", () => {
    const now = new Date("2026-12-21T16:00:00Z"); // Monday 11:00 ET
    const session = { session_start: Date.parse("2026-12-21T14:30:00Z"), session_end: Date.parse("2026-12-21T21:00:00Z") };
    const quote = (price, extra) => Object.assign({ price: price, prev_close: price, time: now.getTime() - 60e3,
      volume: 1e6 }, session, extra);
    const wl = structuredClone(FIXTURE);
    const nu = wl.stocks.find((s) => s.ticker === "NU");
    nu.setup.earnings_blackout = true; // tradeable stays true: the blackout flag alone must block alerts
    const sofi = wl.stocks.find((s) => s.ticker === "SOFI");
    sofi.setup.earnings_blackout = true;
    sofi.earnings_date = "2027-01-05T00:00:00Z";
    const rows = M.buildRows(wl, { NU: quote(6.15), SOFI: quote(4.2, { volume: 2e9 }), AAL: quote(3.49) }, 1.5);
    const by = Object.fromEntries(rows.map((r) => [r.ticker, r]));
    assert.equal(by.NU.status, "in_zone");
    assert.equal(by.SOFI.status, "breakout");
    assert.equal(by.NU.blackout, true);
    assert.equal(by.AAL.blackout, false);
    assert.equal(M.rowEmoji(by.NU), "⛔");
    assert.equal(M.rowEmoji(by.AAL), "🟢");
    assert.equal(M.shortStatus(by.NU), "earn 12/24");
    assert.equal(M.statusText(by.NU), "earnings 12/24 — no buys");
    assert.equal(M.statusText(by.SOFI), "earnings 1/5 — no buys");
    assert.equal(M.statusText(by.AAL), "IN ZONE");
    assert.equal(M.shortStatus(Object.assign({}, by.NU, { earnings: null })), "earnings");
    assert.equal(M.statusText(Object.assign({}, by.NU, { earnings: null })), "earnings soon — no buys");
    assert.ok(M.summaryLines(rows, 10).includes("⛔ NU $6.15 · earnings 12/24 — no buys"));
    const pos = (t) => rows.findIndex((r) => r.ticker === t);
    for (const t of ["AAL", "RIGL", "GRAB", "HL", "PLUG", "KOS"]) assert.ok(pos(t) < pos("NU") && pos(t) < pos("SOFI"), t);

    assert.deepEqual(M.pickAlerts(rows, null, now).alerts.map((a) => a.key), ["AAL:in_zone"]);
    nu.setup.earnings_blackout = false;
    sofi.setup.earnings_blackout = false;
    const control = M.pickAlerts(M.buildRows(wl, { NU: quote(6.15), SOFI: quote(4.2, { volume: 2e9 }) }, 1.5), null, now);
    assert.deepEqual(control.alerts.map((a) => a.key).sort(), ["NU:in_zone", "SOFI:breakout"], "control: same quotes alert");

    assert.equal(M.isBlackout({ setup: null }), false);
    assert.equal(M.isBlackout(null), false);
    assert.equal(M.earningsMD({ earnings_date: null }), null);
    assert.equal(M.earningsMD({ earnings_date: "soon" }), null);
  });

  test("US/Eastern day keys across DST and midnight", () => {
    assert.equal(M.usEasternOffsetHours(new Date("2026-03-08T06:59:00Z")), -5);
    assert.equal(M.usEasternOffsetHours(new Date("2026-03-08T07:00:00Z")), -4);
    assert.equal(M.usEasternOffsetHours(new Date("2026-11-01T05:59:00Z")), -4);
    assert.equal(M.usEasternOffsetHours(new Date("2026-11-01T06:00:00Z")), -5);
    assert.equal(M.etDateKey(new Date("2026-12-22T04:59:00Z")), "2026-12-21");
    assert.equal(M.etDateKey(new Date("2026-12-22T05:00:00Z")), "2026-12-22");
    assert.equal(M.etDateKey(new Date("2026-07-01T03:59:00Z")), "2026-06-30");
    // the no-Intl fallback agrees with Intl for every hour of the year
    for (let t = Date.UTC(2026, 0, 1); t < Date.UTC(2027, 0, 1); t += 3600e3) {
      const d = new Date(t);
      const fallback = new Date(t + M.usEasternOffsetHours(d) * 3600e3).toISOString().slice(0, 10);
      assert.equal(fallback, etKey(d), d.toISOString());
    }
  });

  test("formatting helpers", () => {
    assert.equal(M.money(7.85), "$7.85");
    assert.equal(M.money(0.4567), "$0.4567");
    assert.equal(M.money(1623.16, 0), "$1,623");
    assert.equal(M.money(-3), "−$3.00");
    assert.equal(M.money(null), "—");
    assert.equal(M.money("x"), "—");
    assert.equal(M.pct(2.345), "+2.3%");
    assert.equal(M.pct(-1.26), "−1.3%");
    assert.equal(M.pct(-0.04), "0.0%");
    assert.equal(M.pct(5, 1, false), "5.0%");
    assert.equal(M.pct(undefined), "—");
    assert.equal(M.pctChange(3.7, 3.7 / 1.1).toFixed(6), "10.000000");
    assert.equal(M.pctChange(3.7, 0), null);
    assert.equal(M.shortName("SoFi Technologies, Inc."), "SoFi Technologies");
    assert.equal(M.ago(0, 30e3), "just now");
    assert.equal(M.ago(0, 5 * 60e3), "5m ago");
    assert.equal(M.ago(0, 3 * 3600e3), "3h ago");
  });

  test("URLs, GitHub error explanations, fallback page", () => {
    assert.equal(M.contentsURL("data/watchlist.json"),
      "https://api.github.com/repos/EncodedOsprey/BuyZone/contents/data/watchlist.json?ref=main");
    assert.equal(M.rawURL("data/watchlist.json"), RAW + "data/watchlist.json");
    assert.equal(M.rawURL("docs/my page.html"), RAW + "docs/my%20page.html");
    assert.equal(M.yahooURL("BRK.B"), "https://query1.finance.yahoo.com/v8/finance/chart/BRK-B?range=1d&interval=5m");
    assert.equal(M.TOKEN_LABEL, TOKEN_LABEL);
    assert.ok(M.describeGitHubStatus(401, "x").includes(TOKEN_LABEL));
    assert.match(M.describeGitHubStatus(403, "x", "{\"message\":\"API rate limit exceeded\"}"), /rate limit/);
    assert.match(M.describeGitHubStatus(404, "data/watchlist.json"), /first scan hasn't run/);
    const priv = M.describeGitHubStatus(404, "data/watchlist.json", "404: Not Found", true);
    assert.match(priv, /without a token \(HTTP 404\)/);
    assert.match(priv, /still private/);
    assert.ok(priv.includes("https://github.com/EncodedOsprey/BuyZone/settings (Danger Zone → Change visibility)"), priv);
    assert.ok(priv.includes(TOKEN_LABEL));
    assert.match(M.describeGitHubStatus(429, "x", "", true), /limiting downloads/);
    assert.match(M.explainDispatch(403, ""), /Actions: Read and write/);
    assert.match(M.explainDispatch(404, ""), /scan\.yml/);
    assert.match(M.explainDispatch(422, "{\"message\":\"Workflow does not have 'workflow_dispatch' trigger\"}"),
      /workflow_dispatch[\s\S]*GitHub says/);
    assert.equal(M.inDir(SCRIPT_FILE, ICLOUD_DOCS), true);
    assert.equal(M.inDir(LOCAL_DOCS + "/BuyZone.js", ICLOUD_DOCS), false);
    assert.equal(M.inDir(ICLOUD_DOCS + "-other/BuyZone.js", ICLOUD_DOCS), false);

    const evil = structuredClone(FIXTURE);
    evil.stocks[0].name = "</td><script>alert(1)</script>";
    evil.stocks[0].ticker = "<b>X";
    const html = M.fallbackHTML(M.buildRows(evil, {}, 1.5), "note <i>");
    assert.ok(!html.includes("<script>"));
    assert.ok(html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
    assert.ok(html.includes("&lt;b&gt;X"));
    assert.ok(html.includes("note &lt;i&gt;"));
    assert.match(html, /Not financial advice/);

    const qm = M.quoteMap({ SOFI: { price: 3.7, prev_close: 3.8, day_low: 3.6, day_high: 3.9, volume: 5, time: 1766418000000 } });
    assert.deepEqual(qm.SOFI, { price: 3.7, prev_close: 3.8, day_low: 3.6, day_high: 3.9, volume: 5,
      ts: "2025-12-22T15:40:00.000Z" });
  });

  test("check mode is recognised however Shortcuts passes the text", () => {
    for (const a of [{ shortcutParameter: " Check " }, { shortcutParameter: ["check"] },
      { shortcutParameter: { mode: "check" } }, { plainTexts: ["check"] }]) {
      assert.equal(M.isCheckRequest(a, {}), true, JSON.stringify(a));
    }
    assert.equal(M.isCheckRequest({}, { mode: "CHECK" }), true);
    for (const a of [{}, { shortcutParameter: "checkout" }, { shortcutParameter: 1 }, { plainTexts: [] }]) {
      assert.equal(M.isCheckRequest(a, {}), false, JSON.stringify(a));
    }
  });

  test("scripts are plain Scriptable JavaScript (no modules, no Node APIs)", () => {
    for (const src of [SCRIPT_SRC, INSTALLER_SRC]) {
      assert.doesNotMatch(src, /^\s*(import|export)\s/m);
      assert.doesNotMatch(src, /\brequire\(/);
      assert.match(src, /^\/\/ Variables used by Scriptable\./);
    }
    assert.ok(INSTALLER_SRC.trimEnd().split("\n").length <= 40, "installer stays short");
  });
});

// ---------------------------------------------------------------------------------------------
// Widget mode
// ---------------------------------------------------------------------------------------------
describe("widget", () => {
  for (const [family, n] of [["small", 3], ["medium", 5], ["large", 10]]) {
    test(family + " widget: top " + n + " by closeness, live prices, notifications deduped", async () => {
      const rt = installRuntime({ family: family });
      const t0 = Date.now();
      const res = await runMain();
      assert.equal(res.mode, "widget");
      assert.equal(res.error, undefined);
      assert.equal(rt.widgets.length, 1);
      assert.ok(rt.completed >= 1);
      const w = rt.widgets[0];
      assert.equal(w.url, "scriptable:///run/BuyZone");
      assert.ok(Math.abs(w.refreshAfterDate.getTime() - (t0 + 15 * 60e3)) < 60e3);
      assert.ok(w.backgroundGradient, "dark gradient background");
      const all = texts(w);
      assert.equal(all[0], "BuyZone");
      assert.equal(all[1], "●");
      assert.deepEqual(all.filter((s) => TICKERS.has(s)), LIVE_ORDER.slice(0, n));
      for (const t of walk(w, "text")) assert.ok(t.minimumScaleFactor <= 1 && t.lineLimit === 1, "one line: " + t.text);
      assert.ok(all.includes("IN ZONE"));
      if (n >= 4) assert.ok(all.includes("🚀 BO"));
      if (family === "small") assert.ok(stacks(w).every((s) => s.url === null), "small widgets can't use stack links");
      else {
        const links = stacks(w).map((s) => s.url).filter(Boolean);
        assert.deepEqual(links, LIVE_ORDER.slice(0, n).map((t) => "scriptable:///run/BuyZone?open=" + t));
      }
      if (family === "large") {
        assert.ok(all.includes("Risk-on · 3 in zone · 1 breakout"));
        assert.match(all[all.length - 1], /^Scan .+ ET · 10\/10 live$/);
      }

      const gh = rt.requests.filter((r) => r.url.startsWith("https://api.github.com/"));
      assert.deepEqual(gh.map((r) => r.url), [API + "/contents/data/watchlist.json?ref=main"]);
      const yahoo = rt.requests.filter((r) => r.url.includes("finance.yahoo.com"));
      assert.equal(yahoo.length, 10);
      assert.ok(yahoo.every((r) => r.timeoutInterval === 8));
      assert.ok(rt.maxInflight >= 10, "quotes are fetched in parallel");

      assert.deepEqual(rt.notifications.map(ticker).sort(), ["AAL", "PLUG", "RIGL", "SOFI"]);
      assert.ok(rt.notifications.every((x) => x.threadIdentifier === "buyzone"));
      assert.ok(rt.notifications.every((x) => x.openURL.startsWith("scriptable:///run/BuyZone")));
      assert.deepEqual(res.sent.sort(), ["AAL:in_zone", "PLUG:breakout", "RIGL:in_zone", "SOFI:in_zone"]);

      const again = await runMain();
      assert.deepEqual(again.sent, []);
      assert.equal(rt.notifications.length, 4, "no repeats on the next refresh");
      assert.equal(rt.widgets.length, 2);
      assertClean(rt);
    });
  }

  test("lock-screen accessoryRectangular (+ inline/circular)", async () => {
    const rt = installRuntime({ family: "accessoryRectangular" });
    await runMain();
    const w = rt.widgets[0];
    assert.equal(w.addAccessoryWidgetBackground, true);
    assert.equal(w.url, "scriptable:///run/BuyZone");
    assert.deepEqual(texts(w), ["🎯 BuyZone · 3 in zone", "🟢 SOFI $3.70 IN ZONE", "🟢 AAL $3.49 IN ZONE"]);
    assertClean(rt);
    for (const [family, want] of [["accessoryInline", ["🎯 SOFI IN ZONE"]], ["accessoryCircular", ["3", "in zone"]]]) {
      const r2 = installRuntime({ family: family });
      await runMain();
      assert.deepEqual(texts(r2.widgets[0]), want);
      assertClean(r2);
    }
  });

  test("no token (public repo): reads raw.githubusercontent.com, never the API, works fully", async () => {
    const rt = installRuntime({ family: "medium", token: null });
    const res = await runMain();
    assert.equal(res.error, undefined);
    assert.equal(res.cached, false);
    assert.deepEqual(texts(rt.widgets[0]).filter((s) => TICKERS.has(s)), LIVE_ORDER.slice(0, 5));
    const gh = rt.requests.filter((r) => !r.url.includes("finance.yahoo.com"));
    assert.deepEqual(gh.map((r) => r.url), [RAW + "data/watchlist.json"]);
    assert.deepEqual(gh[0].headers, {}, "no token, no API headers on the public download");
    assert.ok(gh[0].timeoutInterval > 0);
    assert.deepEqual(res.sent.sort(), ["AAL:in_zone", "PLUG:breakout", "RIGL:in_zone", "SOFI:in_zone"]);
    assert.ok(rt.completed >= 1);
    assertClean(rt);
  });

  test("saved token is rejected (401): falls back to the public URL", async () => {
    const rt = installRuntime({ family: "small" });
    rt.tokenStatus = 401;
    const res = await runMain();
    assert.equal(res.error, undefined);
    assert.equal(res.cached, false);
    assert.deepEqual(rt.requests.filter((r) => !r.url.includes("finance.yahoo.com")).map((r) => r.url),
      [API + "/contents/data/watchlist.json?ref=main", RAW + "data/watchlist.json"]);
    assertClean(rt);
  });

  test("repo still private, no token: explains how to make it public (or uses the saved list)", async () => {
    const rt = installRuntime({ family: "large", token: null });
    rt.repoPrivate = true;
    const res = await runMain();
    assert.match(res.error, /still private/);
    assert.ok(res.error.includes("https://github.com/EncodedOsprey/BuyZone/settings"));
    assert.deepEqual(texts(rt.widgets[0]).slice(0, 1), ["BuyZone ⚠︎"]);
    assert.ok(texts(rt.widgets[0])[1].includes("Change visibility"));
    assert.equal(rt.notifications.length, 0);
    assertClean(rt);

    const cached = installRuntime({ family: "large", token: null });
    await runMain();
    cached.repoPrivate = true;
    const again = await runMain();
    assert.equal(again.cached, true);
    const all = texts(cached.widgets[1]);
    assert.equal(all[all.length - 1], "⚠︎ Can't read repo (404) — saved list from just now");
    assertClean(cached);
  });

  test("earnings blackout: ⛔ rows, 'earn M/D' label, no local buy notification", async () => {
    const wl = freshWatchlist();
    const nu = wl.stocks.find((s) => s.ticker === "NU");
    nu.setup.earnings_blackout = true; // tradeable left true on purpose: the blackout alone must block alerts
    const rt = installRuntime({ family: "large", watchlist: wl });
    rt.prices.NU = 6.15; // inside NU's zone
    const res = await runMain();
    assert.ok(res.rows.includes("NU:in_zone"));
    const all = texts(rt.widgets[0]);
    assert.ok(all.includes("⛔"));
    assert.ok(all.includes("earn 12/24"));
    assert.ok(all.includes("Risk-on · 3 in zone · 1 breakout · 1 ⛔ earnings"), all.join(" | "));
    assert.deepEqual(rt.notifications.map(ticker).sort(), ["AAL", "PLUG", "RIGL", "SOFI"]);
    assert.ok(!res.sent.some((k) => k.startsWith("NU:")));
    assertClean(rt);
  });

  test("GitHub down: cached watchlist with a stale marker; no cache: error widget", async () => {
    const rt = installRuntime({ family: "large" });
    await runMain();
    rt.watchlistStatus = 500;
    const res = await runMain();
    assert.equal(res.cached, true);
    const all = texts(rt.widgets[1]);
    assert.ok(all[2].startsWith("⚠︎ "), "stale marker next to the time");
    assert.match(all[all.length - 1], /^⚠︎ Offline — saved list from just now$/);
    assert.deepEqual(all.filter((s) => TICKERS.has(s)), LIVE_ORDER);
    assertClean(rt);

    const fresh = installRuntime({ family: "medium" });
    fresh.watchlistStatus = 500;
    const bad = await runMain();
    assert.match(bad.error, /HTTP 500/);
    assert.deepEqual(texts(fresh.widgets[0]).slice(0, 1), ["BuyZone ⚠︎"]);
    assert.equal(fresh.notifications.length, 0);
    assertClean(fresh);
  });

  test("Yahoo unavailable: last close, no notifications", async () => {
    for (const mode of ["throw", "html"]) {
      const rt = installRuntime({ family: "large" });
      rt.yahooFail = mode;
      const res = await runMain();
      assert.equal(res.live, 0);
      const all = texts(rt.widgets[0]);
      assert.deepEqual(all.filter((s) => TICKERS.has(s)), STATIC_ORDER);
      assert.equal(all[all.length - 1], "⚠︎ No live prices — showing last close");
      assert.equal(rt.notifications.length, 0);
      assertClean(rt);
    }
  });

  test("runs as Scriptable would (top-level await main, nothing exported)", async () => {
    const rt = installRuntime({ family: "small" });
    rt.scriptName = "Buy Zone";
    const mod = { exports: {}, filename: SCRIPT_FILE };
    await new AsyncFunction("module", "process", SCRIPT_SRC)(mod, undefined);
    assert.deepEqual(mod.exports, {});
    assert.equal(rt.widgets.length, 1);
    assert.equal(rt.widgets[0].url, "scriptable:///run/Buy%20Zone");
    assertClean(rt);
  });
});

// ---------------------------------------------------------------------------------------------
// App mode
// ---------------------------------------------------------------------------------------------
function sheetResponder(choice, more = {}) {
  return (a) => {
    if (a.mode === "sheet") return choice;
    if (more[a.title]) return more[a.title];
    return a.actions[0];
  };
}

describe("app", () => {
  test("first run without a token goes straight to the menu (no token prompt)", async () => {
    const rt = installRuntime({ token: null, responder: sheetResponder("🔔 Check now") });
    const res = await runMain();
    assert.equal(rt.alerts[0].mode, "sheet");
    assert.deepEqual(rt.alerts[0].actions, SHEET);
    assert.equal(res.action, "check");
    assert.equal(res.check.sent.length, 4);
    assert.ok(rt.alerts.every((a) => !a.fields.length), "no token field anywhere");
    assert.ok(rt.requests.every((r) => !r.url.startsWith("https://api.github.com/")), "public reads only");
    assert.equal(rt.keychain.has(KEY), false);
    assert.ok(rt.completed >= 1);
    assertClean(rt);
  });

  test("🔄 Run scan without a token: explains why, saves the pasted token and starts the scan", async () => {
    const title = "🔄 Run scan needs a GitHub token";
    const rt = installRuntime({ token: null, responder: sheetResponder("🔄 Run full scan now", {
      [title]: { label: "Save & start scan", values: ["  github_pat_NEW  "] } }) });
    const res = await runMain();
    const prompt = rt.alerts[1];
    assert.equal(prompt.title, title);
    assert.deepEqual(prompt.actions, ["Save & start scan", "Create a token on GitHub", "Start it on GitHub instead", "Cancel"]);
    assert.equal(prompt.fields.length, 1);
    assert.equal(prompt.fields[0].secure, true);
    assert.match(prompt.message, /works without a token/);
    assert.match(prompt.message, /Only select repositories → BuyZone/);
    assert.match(prompt.message, /Actions: Read and write/);
    assert.match(prompt.message, /Contents: Read-only/);
    assert.equal(rt.keychain.get(KEY), "github_pat_NEW");
    assert.equal(res.newToken, true);
    assert.equal(res.scan.ok, true);
    assert.equal(rt.dispatches.length, 1);
    assert.equal(rt.dispatches[0].headers.Authorization, "Bearer github_pat_NEW");
    assert.equal(rt.alerts[rt.alerts.length - 1].title, "🔄 Scan started");
    assertClean(rt);
  });

  test("🔄 Run scan without a token: create a token / start on GitHub / cancel", async () => {
    const title = "🔄 Run scan needs a GitHub token";
    for (const [choice, safari] of [["Create a token on GitHub", ["https://github.com/settings/personal-access-tokens/new"]],
      ["Start it on GitHub instead", ["https://github.com/EncodedOsprey/BuyZone/actions/workflows/scan.yml"]], ["Cancel", []]]) {
      const rt = installRuntime({ token: null, responder: sheetResponder("🔄 Run full scan now", { [title]: choice }) });
      const res = await runMain();
      assert.equal(res.scan.ok, false, choice);
      assert.match(res.scan.message, /no GitHub token/);
      assert.equal(rt.dispatches.length, 0);
      assert.equal(rt.requests.length, 0, "nothing sent to GitHub");
      assert.deepEqual(rt.safari, safari);
      assert.equal(rt.keychain.has(KEY), false);
      assertClean(rt);
    }
  });

  test("📊 Open dashboard: loads docs/index.html and injects live quotes", async () => {
    const rt = installRuntime({ responder: sheetResponder("📊 Open dashboard") });
    const res = await runMain();
    assert.equal(res.action, "dashboard");
    assert.deepEqual(res.dashboard, { html: true, live: 10, cached: false });
    assert.equal(rt.webviews.length, 1);
    const wv = rt.webviews[0];
    assert.equal(wv._html, DASHBOARD_HTML);
    const prefix = "window.BuyZone && window.BuyZone.applyQuotes(";
    assert.ok(wv._js[0].startsWith(prefix) && wv._js[0].endsWith(")"));
    const quotes = JSON.parse(wv._js[0].slice(prefix.length, -1));
    assert.deepEqual(Object.keys(quotes).sort(), [...TICKERS].sort());
    assert.equal(quotes.SOFI.price, 3.7);
    assert.ok(Number.isFinite(Date.parse(quotes.SOFI.ts)));
    assert.deepEqual(wv._presented, [true]);
    assert.equal(wv.shouldAllowRequest({ url: "https://github.com/EncodedOsprey/BuyZone/issues" }), false);
    assert.deepEqual(rt.safari, ["https://github.com/EncodedOsprey/BuyZone/issues"]);
    assert.equal(wv.shouldAllowRequest({ url: "about:blank" }), true);
    assertClean(rt);
  });

  test("dashboard page missing: simple table fallback", async () => {
    const rt = installRuntime({ responder: sheetResponder("📊 Open dashboard") });
    rt.dashboardStatus = 404;
    const res = await runMain();
    assert.equal(res.dashboard.html, false);
    const wv = rt.webviews[0];
    assert.match(wv._html, /<table>/);
    for (const t of TICKERS) assert.ok(wv._html.includes("<b>" + t + "</b>"));
    assert.match(wv._html, /wasn(’|')t found|wasn&#39;t found/);
    assert.deepEqual(wv._js, []);
    assert.deepEqual(wv._presented, [true]);
    assertClean(rt);
  });

  test("scriptable:///run/BuyZone?open=PLUG jumps straight to that stock", async () => {
    const rt = installRuntime({ query: { open: "PLUG" } });
    const res = await runMain();
    assert.equal(res.action, "dashboard");
    assert.equal(rt.alerts.length, 0, "no action sheet");
    assert.equal(rt.webviews[0]._js[1], "window.BuyZone && window.BuyZone.open && window.BuyZone.open(\"PLUG\")");
    assertClean(rt);
  });

  test("🔔 Check now: notifications + summary, deduped on the second check", async () => {
    const rt = installRuntime({ responder: sheetResponder("🔔 Check now") });
    const res = await runMain();
    assert.deepEqual(res.check.sent.sort(), ["AAL:in_zone", "PLUG:breakout", "RIGL:in_zone", "SOFI:in_zone"]);
    assert.equal(rt.notifications.length, 4);
    const summary = rt.alerts[rt.alerts.length - 1];
    assert.equal(summary.title, "🔔 BuyZone check");
    assert.match(summary.message, /^🟢 SOFI \$3\.70 · IN ZONE/);
    assert.match(summary.message, /🔔 4 new alerts sent\.$/);
    const sofi = rt.notifications.find((x) => ticker(x) === "SOFI");
    assert.equal(sofi.openURL, "scriptable:///run/BuyZone?open=SOFI");
    assert.match(sofi.body, /limit buy \$3\.74/);

    await runMain();
    assert.equal(rt.notifications.length, 4);
    assert.match(rt.alerts[rt.alerts.length - 1].message, /No new alerts\.$/);
    assertClean(rt);
  });

  test("🔄 Run full scan now: workflow_dispatch; 403 explains the permission", async () => {
    const rt = installRuntime({ responder: sheetResponder("🔄 Run full scan now") });
    const ok = await runMain();
    assert.equal(ok.scan.ok, true);
    assert.equal(rt.dispatches.length, 1);
    assert.deepEqual(rt.dispatches[0].body, { ref: "main" });
    const post = rt.requests.find((r) => r.method === "POST");
    assert.equal(post.url, API + "/actions/workflows/scan.yml/dispatches");
    assert.equal(post.headers.Accept, "application/vnd.github+json");
    assert.equal(rt.alerts[rt.alerts.length - 1].title, "🔄 Scan started");

    rt.dispatchStatus = 403;
    rt.responder = sheetResponder("🔄 Run full scan now", { "Couldn't start the scan": "Open GitHub Actions" });
    const denied = await runMain();
    assert.equal(denied.scan.ok, false);
    const last = rt.alerts[rt.alerts.length - 1];
    assert.equal(last.title, "Couldn't start the scan");
    assert.match(last.message, /Actions: Read and write/);
    assert.deepEqual(rt.safari, ["https://github.com/EncodedOsprey/BuyZone/actions/workflows/scan.yml"]);
    assertClean(rt);
  });

  test("⬆️ Update this script: overwrites itself in iCloud, then reports up to date", async () => {
    const rt = installRuntime({ responder: sheetResponder("⬆️ Update this script"),
      files: { [SCRIPT_FILE]: "// old BuyZone" } });
    const res = await runMain();
    assert.equal(res.update.updated, true);
    assert.deepEqual(rt.writes.filter((x) => x.path === SCRIPT_FILE).map((x) => [x.fm, x.text === SCRIPT_SRC]),
      [["icloud", true]]);
    assert.match(rt.alerts[rt.alerts.length - 1].message, /run BuyZone again/);

    const again = await runMain();
    assert.equal(again.update.updated, false);
    assert.match(rt.alerts[rt.alerts.length - 1].message, /Already up to date/);
    assert.equal(rt.writes.filter((x) => x.path === SCRIPT_FILE).length, 1);
    assertClean(rt);
  });

  test("⬆️ Update this script: local storage, iCloud off, bad download", async () => {
    const localFile = LOCAL_DOCS + "/BuyZone.js";
    const rt = installRuntime({ responder: sheetResponder("⬆️ Update this script"), files: { [localFile]: "// old" } });
    await runMain(localFile);
    assert.deepEqual(rt.writes.filter((x) => x.path === localFile).map((x) => x.fm), ["local"]);
    assertClean(rt);

    const off = installRuntime({ responder: sheetResponder("⬆️ Update this script"), files: { [localFile]: "// old" } });
    off.icloudDisabled = true;
    await runMain(localFile);
    assert.deepEqual(off.writes.filter((x) => x.path === localFile).map((x) => x.fm), ["local"]);
    assertClean(off);

    const bad = installRuntime({ responder: sheetResponder("⬆️ Update this script"), files: { [SCRIPT_FILE]: "// old" } });
    bad.scriptText = "<html>Not the script</html>";
    const res = await runMain();
    assert.match(res.error, /doesn't look like BuyZone/);
    assert.equal(bad.files.get(SCRIPT_FILE), "// old");
    assert.equal(bad.alerts[bad.alerts.length - 1].title, "BuyZone ⚠︎");
    assertClean(bad);
  });

  test(TOKEN_LABEL + ": saves and verifies the new token", async () => {
    const rt = installRuntime({ responder: sheetResponder(TOKEN_LABEL, {
      "🔑 GitHub token (only for Run scan)": { label: "Save", values: ["github_pat_NEW2"] } }) });
    const res = await runMain();
    assert.equal(res.tokenUpdated, true);
    assert.deepEqual(rt.alerts[1].actions, ["Save", "Create a token on GitHub", "Remove saved token", "Cancel"]);
    assert.match(rt.alerts[1].message, /only needed for “Run full scan”/);
    assert.equal(rt.keychain.get(KEY), "github_pat_NEW2");
    const verify = rt.requests[rt.requests.length - 1];
    assert.equal(verify.url, API);
    assert.equal(verify.headers.Authorization, "Bearer github_pat_NEW2");
    assert.match(rt.alerts[rt.alerts.length - 1].message, /^Saved ✓/);
    assertClean(rt);
  });

  test(TOKEN_LABEL + ": add one when there is none, or remove the saved one", async () => {
    const add = installRuntime({ token: null, responder: sheetResponder(TOKEN_LABEL, {
      "🔑 GitHub token (only for Run scan)": { label: "Save", values: ["github_pat_FIRST"] } }) });
    await runMain();
    assert.deepEqual(add.alerts[1].actions, ["Save", "Create a token on GitHub", "Cancel"], "nothing to remove yet");
    assert.equal(add.keychain.get(KEY), "github_pat_FIRST");
    assertClean(add);

    const rm = installRuntime({ responder: sheetResponder(TOKEN_LABEL, {
      "🔑 GitHub token (only for Run scan)": "Remove saved token" }) });
    const res = await runMain();
    assert.equal(res.tokenRemoved, true);
    assert.equal(rm.keychain.has(KEY), false);
    assert.match(rm.alerts[rm.alerts.length - 1].message, /keeps working without a token/);
    assert.equal(rm.requests.length, 0);
    assertClean(rm);
  });

  test("no token: dashboard and script update download from the public repo", async () => {
    const rt = installRuntime({ token: null, responder: sheetResponder("📊 Open dashboard"),
      files: { [SCRIPT_FILE]: "// old BuyZone" } });
    const res = await runMain();
    assert.deepEqual(res.dashboard, { html: true, live: 10, cached: false });
    assert.equal(rt.webviews[0]._html, DASHBOARD_HTML);
    rt.responder = sheetResponder("⬆️ Update this script");
    const up = await runMain();
    assert.equal(up.update.updated, true);
    assert.equal(rt.files.get(SCRIPT_FILE), SCRIPT_SRC);
    const gh = rt.requests.filter((r) => !r.url.includes("finance.yahoo.com")).map((r) => r.url).sort();
    assert.deepEqual(gh, [RAW + "data/watchlist.json", RAW + "docs/index.html", RAW + "phone/BuyZone.js"]);
    assertClean(rt);
  });

  test("no token, repo still private: the check explains how to make it public", async () => {
    const rt = installRuntime({ token: null, responder: sheetResponder("🔔 Check now") });
    rt.repoPrivate = true;
    const res = await runMain();
    assert.match(res.error, /still private/);
    const last = rt.alerts[rt.alerts.length - 1];
    assert.equal(last.title, "BuyZone ⚠︎");
    assert.ok(last.message.includes("https://github.com/EncodedOsprey/BuyZone/settings (Danger Zone → Change visibility)"));
    assertClean(rt);
  });
});

// ---------------------------------------------------------------------------------------------
// Shortcuts automation (silent)
// ---------------------------------------------------------------------------------------------
describe("silent check", () => {
  for (const [label, opts] of [["shortcutParameter", { shortcut: "check" }], ["?mode=check", { query: { mode: "check" } }]]) {
    test(label + ": notifies without any UI", async () => {
      const rt = installRuntime(opts);
      const res = await runMain();
      assert.equal(res.mode, "check");
      assert.equal(rt.alerts.length, 0);
      assert.equal(rt.webviews.length, 0);
      assert.equal(rt.notifications.length, 4);
      assert.match(rt.shortcutOutput, /🟢 SOFI \$3\.70 · IN ZONE/);
      assert.ok(rt.completed >= 1);
      assertClean(rt);
    });
  }

  test("works without a token (public repo)", async () => {
    const rt = installRuntime({ shortcut: "check", token: null });
    const res = await runMain();
    assert.equal(res.error, undefined);
    assert.equal(rt.notifications.length, 4);
    assert.match(rt.shortcutOutput, /🟢 SOFI \$3\.70 · IN ZONE/);
    assert.ok(rt.requests.some((r) => r.url === RAW + "data/watchlist.json"));
    assert.equal(rt.alerts.length, 0);
    assertClean(rt);
  });
});

// ---------------------------------------------------------------------------------------------
// Installer
// ---------------------------------------------------------------------------------------------
describe("Install-BuyZone.js", () => {
  async function runInstaller(filename) {
    await new AsyncFunction("module", INSTALLER_SRC)({ exports: {}, filename: filename });
  }

  test("no token needed: downloads the public BuyZone.js next to itself (iCloud)", async () => {
    const rt = installRuntime({ token: null, responder: () => "OK" });
    await runInstaller("/private" + ICLOUD_DOCS + "/Install BuyZone.js");
    assert.deepEqual(rt.requests.map((r) => r.url), [RAW + "phone/BuyZone.js"]);
    assert.deepEqual(rt.requests[0].headers, {}, "no Authorization on the public download");
    assert.deepEqual(rt.writes.map((x) => [x.fm, x.path, x.text === SCRIPT_SRC]),
      [["icloud", "/private" + ICLOUD_DOCS + "/BuyZone.js", true]]);
    assert.equal(rt.alerts.length, 1, "no token prompt");
    assert.equal(rt.alerts[0].title, "Installed ✓");
    assert.equal(rt.alerts[0].message, "Installed — now run BuyZone and add the widget.");
    assert.equal(rt.keychain.size, 0);
    assert.equal(rt.completed, 1);
    assertClean(rt);
  });

  test("local storage; a private repo and network failures are explained", async () => {
    const local = installRuntime({ responder: () => "OK" });
    await runInstaller(LOCAL_DOCS + "/Install BuyZone.js");
    assert.deepEqual(local.writes.map((x) => [x.fm, x.path]), [["local", LOCAL_DOCS + "/BuyZone.js"]]);
    assert.equal(local.keychain.get(KEY), TOKEN, "an existing token is left alone");
    assertClean(local);

    const priv = installRuntime({ token: null, responder: () => "OK" });
    priv.repoPrivate = true;
    await runInstaller(LOCAL_DOCS + "/Install BuyZone.js");
    assert.equal(priv.writes.length, 0);
    assert.equal(priv.alerts[0].title, "Install failed");
    assert.match(priv.alerts[0].message, /looks private \(HTTP 404\)/);
    assert.ok(priv.alerts[0].message.includes("https://github.com/EncodedOsprey/BuyZone/settings (Danger Zone → Change visibility)"));
    assertClean(priv);

    const junk = installRuntime({ token: null, responder: () => "OK" });
    junk.scriptText = "<html>captive portal</html>";
    await runInstaller(LOCAL_DOCS + "/Install BuyZone.js");
    assert.equal(junk.writes.length, 0);
    assert.equal(junk.alerts[0].title, "Install failed");
    assertClean(junk);

    const down = installRuntime({ token: null, responder: () => "OK" });
    down.scriptStatus = 503;
    await runInstaller(LOCAL_DOCS + "/Install BuyZone.js");
    assert.equal(down.writes.length, 0);
    assert.match(down.alerts[0].message, /Check your connection/);
    assert.equal(down.completed, 1);
    assertClean(down);
  });
});
