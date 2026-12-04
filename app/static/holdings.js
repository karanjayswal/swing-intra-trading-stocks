/* "Holdings" tab (docs/design/holdings.md §7). Plain ES2020, no build step. Uses window.NSEApp (app.js).
   Routes: #holdings (your portfolios, then the public ones, and "New portfolio"), #holdings/new (the editor),
   #holdings/<id> (one portfolio with a view on every holding), #holdings/<id>/edit/<key> (the key is moved to
   localStorage and the address becomes #holdings/<id>, so the key does not linger in the address bar).
   US portfolios (docs/design/holdings.md §11): the same routes under #holdings/us/ (new, <id>, <id>/edit/<key>),
   dollars only, their own API (/api/us-holdings) and ticker search (/api/us-search); never added to rupees.
   Privacy and honesty (§1): portfolios are anonymous and public; the edit key lives only in this browser's
   localStorage and the X-Edit-Key header of a write. Each view describes the chart and the odds from history;
   nothing here is a recommendation, and every value from the API is inserted as text (never as HTML). */
(function () {
  "use strict";

  const A = window.NSEApp;
  const root = document.getElementById("holdings-tab");
  if (!A || !root) return;
  const { h, icon, inr, inrSigned, pctTxt, nf, ok, dayLabel, timeLabel, getJSON, apiUrl, announce, baseSym, plural } = A;
  const $ = (s, r) => (r || document).querySelector(s);

  const KEYS = "nse.holdings.keys.v1";                  // localStorage: { id: edit key } (per viewer, a convenience)
  const ID_RE = /^[a-z2-9]{10}$/;
  const KEY_RE = /^[A-Za-z0-9_-]{20,100}$/;
  const SYMBOL_RE = /^[A-Z0-9&-]{1,20}\.NS$/;
  const US_RE = /^[A-Z][A-Z0-9]{0,5}(\.[A-Z]{1,2})?$/;
  const Money = window.NSEMoney;
  const MAX_FILE = 2 * 1024 * 1024;
  const MAX_ROWS = 100;
  const DISCLAIMER = "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Probabilities are measured from past prices, not promises.";
  const PUBLIC_NOTE = "Portfolios are anonymous and public: anyone with the link can see them; only the holder of the edit key can change them.";
  const PRICE_HINT = "Use the average price your broker shows today: brokers adjust it after bonuses and splits.";
  const MEANINGS = [["symbol", "Stock symbol"], ["isin", "ISIN"], ["name", "Company name"], ["qty", "Quantity"],
    ["avg_price", "Average buy price"], ["buy_value", "Buy value (when there is no price)"], ["buy_date", "Buy date"]];
  const BROKERS = [["Zerodha Console", "Portfolio → Holdings → Download (XLSX)"], ["Kite web", "Holdings → Download (CSV)"],
    ["Groww", "Stocks → Holdings → Download"], ["Upstox, Angel One, Dhan", "Holdings or Portfolio → Download / Export"]];
  const STATE_TEXT = { open: "NSE open", pre_open: "NSE pre-open", closed: "NSE closed", holiday: "NSE holiday", weekend: "NSE closed (weekend)" };
  const US_STATE_TEXT = { open: "NYSE open", closed: "NYSE closed", holiday: "NYSE holiday" };
  const SORTS = [["weight_pct", "Weight"], ["pnl_pct", "P&L %"], ["pnl", "P&L"], ["day_change_pct", "Today"], ["symbol", "Name"]];
  // the two kinds of portfolio: India (NSE, rupees) and US (NYSE / Nasdaq, dollars); never mixed or added together
  const MARKETS = {
    nse: { code: "nse", api: "/api/holdings", hash: "#holdings/", keyPrefix: "", label: "India (NSE)", short: "India", cur: "₹",
      exch: "NSE", search: "/api/search", symRe: SYMBOL_RE, states: STATE_TEXT, symWord: "NSE symbol", example: "RELIANCE.NS",
      placeholder: "Reliance, TCS, M&M…", priceHint: PRICE_HINT, newTitle: "New portfolio" },
    us: { code: "us", api: "/api/us-holdings", hash: "#holdings/us/", keyPrefix: "us:", label: "US (NYSE / Nasdaq)", short: "US", cur: "$",
      exch: "NYSE", search: "/api/us-search", symRe: US_RE, states: US_STATE_TEXT, symWord: "US ticker", example: "AAPL",
      placeholder: "Apple, MSFT, BRK.B…", priceHint: "Use the average price your broker or platform shows, in US dollars.", newTitle: "New US portfolio" },
  };
  function M() { return MARKETS[S.mk] || MARKETS.nse; }
  function usd(x, d) { return ok(x) && Money ? Money.usd(x, d) : "—"; }
  function usdSigned(x, d) { return !ok(x) ? "—" : (x > 0 ? "+" : "") + usd(x, d); }
  const qtyFmt = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 });
  function qtyText(q) { return !ok(q) ? "—" : S.mk === "us" ? qtyFmt.format(q) : nf(0).format(q); }
  function money(x, d) { return S.mk === "us" ? usd(x, d) : inr(x, d); }
  function moneySigned(x, d) { return S.mk === "us" ? usdSigned(x, d) : inrSigned(x, d); }

  const S = {
    built: false, mode: null, id: null, req: 0, mk: "nse",   // mk: the open portfolio's kind ("nse" | "us")
    list: null, listErr: null, own: {}, lists: {},      // #holdings (lists: {nse, us} answers)
    doc: null, err: null, loadedAt: 0, timer: 0,        // #holdings/<id>
    editing: false, keyForm: false, created: null, notice: null,
    sort: { key: "weight_pct", dir: -1 }, memKeys: {},
    targets: null, targetsFor: null,                    // brokers' targets for the year view (a slower, separate call)
    openOut: new Set(),                                 // symbols whose "Levels and long term" fold is open (kept across refreshes)
  };
  let ED = null;                                        // the open editor: { rows, imp, version, el }

  // ------------------------------------------------------------------ the edit keys this browser holds
  function keysAll() {
    try {
      const v = JSON.parse(window.localStorage.getItem(KEYS) || "{}");
      return v && typeof v === "object" && !Array.isArray(v) ? v : {};
    } catch (e) { return {}; }
  }
  function kid(id, mk) { return (MARKETS[mk || S.mk] || MARKETS.nse).keyPrefix + id; }
  function keyFor(id, mk) {
    const k = keysAll()[kid(id, mk)] || S.memKeys[kid(id, mk)];
    return typeof k === "string" && KEY_RE.test(k) ? k : null;
  }
  function saveKey(id, key, mk) {
    S.memKeys[kid(id, mk)] = key;                       // this page keeps it even when storage is blocked
    try { const all = keysAll(); all[kid(id, mk)] = key; window.localStorage.setItem(KEYS, JSON.stringify(all)); return true; } catch (e) { return false; }
  }
  function dropKey(id, mk) {
    delete S.memKeys[kid(id, mk)];
    try { const all = keysAll(); delete all[kid(id, mk)]; window.localStorage.setItem(KEYS, JSON.stringify(all)); } catch (e) { /* blocked storage */ }
  }
  function ownIds(mk) {
    const pre = (MARKETS[mk || S.mk] || MARKETS.nse).keyPrefix;
    const ids = Object.keys(keysAll()).concat(Object.keys(S.memKeys))
      .filter((k) => pre ? k.indexOf(pre) === 0 : k.indexOf(":") < 0).map((k) => k.slice(pre.length))
      .filter((id) => ID_RE.test(id) && keyFor(id, mk));
    return Array.from(new Set(ids));
  }

  // ------------------------------------------------------------------ formatting
  function signedPct(x, d) { return ok(x) ? pctTxt(x, d == null ? 2 : d) : "—"; }
  function tone(x) { return !ok(x) || Math.abs(x) < 0.005 ? "" : x > 0 ? " is-up" : " is-down"; }
  function when(iso) { return iso ? dayLabel(iso) + ", " + timeLabel(iso) + " IST" : "—"; }
  function ago(ms) {
    if (!ok(ms) || ms < 0) return "";
    const m = Math.round(ms / 60000);
    if (m < 1) return "just now";
    if (m < 60) return m + " min old";
    const hrs = Math.round(m / 60);
    if (hrs < 48) return plural(hrs, "hour") + " old";
    return plural(Math.round(hrs / 24), "day") + " old";
  }
  function todayIST() {
    try { return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(A.nowMs())); } catch (e) { return new Date().toISOString().slice(0, 10); }
  }
  function cleanNum(text) { return String(text == null ? "" : text).replace(/₹|rs\.?|inr|\$|usd/gi, "").replace(/[,\s]/g, ""); }
  // US portfolios record fractional shares to 8 decimals, as US platforms report them (owner's choice, 2026-12-04);
  // Indian portfolios stay whole shares
  function parseQty(text) {
    const s = cleanNum(text);
    if (!s) return { empty: true };
    if (S.mk === "us") {
      if (!/^(\d+\.?\d*|\.\d+)$/.test(s)) return { error: "A number of shares, such as 10 or 0.14701415." };
      if ((s.split(".")[1] || "").length > 8) return { error: "Up to 8 decimals, as your platform shows them." };
      const f = Number(s);
      if (!(f > 0) || f > 10000000) return { error: "More than 0 and at most 10,000,000 shares." };
      return { value: f };
    }
    if (!/^\d+$/.test(s)) return { error: "Whole shares only, such as 40." };
    const n = Number(s);
    if (n < 1 || n > 10000000) return { error: "Between 1 and 1,00,00,000 shares." };
    return { value: n };
  }
  function parsePrice(text) {
    const s = cleanNum(text);
    if (!s) return { empty: true };
    const us = S.mk === "us";
    if (!/^(\d+\.?\d*|\.\d+)$/.test(s)) return { error: us ? "A price in US dollars, such as 189.50." : "A price in rupees, such as 1,234.50." };
    const n = Math.round(Number(s) * 100) / 100;
    if (n < 0.01 || n > 1000000) return { error: us ? "Between $0.01 and $1,000,000." : "Between ₹0.01 and ₹10,00,000." };
    return { value: n };
  }
  function normSym(text) {
    if (S.mk === "us") return normTicker(text);
    let s = String(text || "").trim().toUpperCase().replace(/^NSE:/, "").replace(/-(EQ|BE)$/, "");
    if (!s) return "";
    if (!/\.NS$/.test(s)) s = s.replace(/\.(BO|NSE)$/, "") + ".NS";
    return s;
  }
  function normTicker(text) {
    let s = String(text || "").trim().toUpperCase().replace("/", ".").replace(/^(NYSE|NASDAQ):/, "");
    if (/-[A-Z]$/.test(s)) s = s.replace(/-([A-Z])$/, ".$1");
    return s;
  }
  function focusEl(el) { if (el) { try { el.focus({ preventScroll: false }); } catch (e) { el.focus(); } } }
  function setHash(hash, replace) {
    if (location.hash === hash) return false;
    if (replace) { try { history.replaceState(null, "", hash); } catch (e) { /* file:// */ } return false; }
    location.hash = hash;                               // hashchange -> app.js route() -> show()
    return true;
  }

  // ------------------------------------------------------------------ API
  async function send(method, path, body, key) {
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (key) headers["X-Edit-Key"] = key;
    try {
      const { res, data } = await getJSON(apiUrl(path), { method: method, headers: headers, credentials: "same-origin",
        body: body === undefined ? undefined : JSON.stringify(body) });
      return { status: res.status, ok: res.ok, data: data || {} };
    } catch (err) {
      return { status: 0, ok: false, data: { error: "Cannot reach the server. Is it still running? (" + (err.message || err) + ")" } };
    }
  }
  function errText(r, fallback) { return (r.data && r.data.error) || fallback || ("The server answered HTTP " + r.status + "."); }

  // ------------------------------------------------------------------ shell pieces
  function headCard(kids, cls) { return h("section", { class: "card ho-head" + (cls ? " " + cls : ""), "aria-labelledby": "ho-title" }, kids); }
  function title(text) { return h("h1", { class: "ho-head__title", id: "ho-title", tabindex: "-1", text: text }); }
  function loadingCard(text) {
    return h("section", { class: "card ho-loading", "aria-busy": "true" },
      h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), h("p", { text: text }));
  }
  function stateCard(kind, heading, text, actions) {
    return h("section", { class: "card state", role: kind === "error" ? "alert" : null },
      h("div", { class: "state__icon state__icon--" + (kind === "error" ? "error" : "warn") }, icon(kind === "error" ? "x" : "info")),
      h("h2", { class: "state__title", text: heading }),
      text ? h("p", { class: "state__text", text: text }) : null,
      actions && actions.length ? h("div", { class: "state__actions" }, actions) : null);
  }
  function foot(note, disclaimer, notes) {
    return h("div", { class: "nw-foot ho-foot", role: "note" },
      note ? h("p", null, icon("info"), h("span", { text: note })) : null,
      notes && notes.length ? h("ul", { class: "hm-notes" }, notes.map((n) => h("li", { text: n }))) : null,
      h("p", null, h("b", { text: "Not investment advice. " }), disclaimer || DISCLAIMER));
  }
  function backLink() { return h("a", { class: "btn btn--ghost btn--sm ho-back", href: "#holdings" }, icon("arrow"), h("span", { text: "All portfolios" })); }
  function focusTitle() { const t = $("#ho-title"); if (t) { try { t.focus({ preventScroll: true }); } catch (e) { t.focus(); } } }

  // ------------------------------------------------------------------ #holdings: the lists
  async function loadList() {
    const req = ++S.req;
    S.mode = "list";
    renderList(true);
    const [r, ru] = await Promise.all([send("GET", MARKETS.nse.api), send("GET", MARKETS.us.api)]);
    if (req !== S.req) return;
    if (r.ok) { S.list = r.data; S.listErr = null; } else { S.listErr = errText(r); }
    S.lists = { nse: r.ok ? r.data : null, us: ru.ok ? ru.data : null };
    renderList(false);
    // your portfolios that are not on the public page (it shows the newest 50): ask for them one by one
    const jobs = [];
    ["nse", "us"].forEach((mk) => {
      const known = new Set(((S.lists[mk] && S.lists[mk].portfolios) || []).map((p) => p.id));
      ownIds(mk).filter((id) => !known.has(id) && !S.own[kid(id, mk)]).slice(0, 20).forEach((id) => jobs.push(async () => {
        const x = await send("GET", MARKETS[mk].api + "/" + id + "?view=0");
        if (x.ok && x.data.portfolio) { const p = x.data.portfolio; S.own[kid(id, mk)] = { id: id, mk: mk, alias: p.alias, count: p.count != null ? p.count : (p.holdings || []).length, updated_at: p.updated_at }; }
        else if (x.status === 404) S.own[kid(id, mk)] = { id: id, mk: mk, gone: true };
      }));
    });
    if (!jobs.length) return;
    await Promise.all(jobs.map((j) => j()));
    if (req === S.req && S.mode === "list") renderList(false);
  }
  function renderList(busy) {
    const L = S.list || {};
    const storage = L.storage || null;
    const ready = !storage || storage.ready !== false;
    const head = headCard([
      h("div", { class: "ho-head__text" },
        h("span", { class: "eyebrow", text: "Holdings" }),
        title("Your holdings, with a view on every stock"),
        h("p", { class: "ho-head__lede", text: "Keep the stocks you hold in one place: what you paid, where each one stands now, and a short description of its chart and odds from history. Choose a holding to open its full analysis." })),
      h("div", { class: "ho-head__side ho-new-group" },
        ready ? h("a", { class: "btn-primary ho-new", href: "#holdings/new" }, icon("wallet"), h("span", { text: "New portfolio" }))
          : h("button", { type: "button", class: "btn-primary ho-new", disabled: true, title: (storage && storage.reason) || "Saving is not possible right now" }, icon("wallet"), h("span", { text: "New portfolio" })),
        ready ? h("a", { class: "btn btn--accent ho-new ho-new--us", href: "#holdings/us/new", title: "A separate portfolio of US stocks (NYSE / Nasdaq), in dollars" }, icon("wallet"), h("span", { text: "New US portfolio" })) : null)]);
    const kids = [head];
    kids.push(h("p", { class: "ho-public-note", role: "note" }, icon("shield"), h("span", { text: L.note || PUBLIC_NOTE })));
    if (storage && storage.ready === false) {
      kids.push(h("div", { class: "banner banner--warn", role: "alert" }, icon("alert"),
        h("div", null, h("strong", { text: "Portfolios cannot be saved right now. " }), h("span", { text: storage.reason || "Holdings storage is not set up." }))));
    }
    if (busy && !S.list) kids.push(loadingCard("Loading portfolios…"));
    else if (S.listErr && !S.list) {
      kids.push(stateCard("error", "The portfolios could not be loaded", S.listErr, [h("button", { type: "button", class: "btn", onclick: () => loadList() }, icon("retry"), h("span", { text: "Try again" }))]));
    } else {
      const tag = (mk) => (p) => Object.assign({ mk: mk }, p);
      const rows = (L.portfolios || []).map(tag("nse")).concat(((S.lists.us && S.lists.us.portfolios) || []).map(tag("us")))
        .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
      const byId = {};
      rows.forEach((p) => { byId[kid(p.id, p.mk)] = p; });
      const mine = ["nse", "us"].flatMap((mk) => ownIds(mk).map((id) => byId[kid(id, mk)] || S.own[kid(id, mk)] || { id: id, mk: mk, pending: true }));
      kids.push(h("section", { class: "card ho-section", "aria-labelledby": "ho-own-title" },
        h("div", { class: "ho-section__head" },
          h("h2", { class: "hm-h2", id: "ho-own-title", text: "Your portfolios" }),
          h("p", { class: "hm-sub", text: "The portfolios this browser holds an edit key for. The key is kept only here; keep your edit link somewhere safe too." })),
        mine.length ? h("ul", { class: "ho-plist" }, mine.map((p) => listItem(p, true)))
          : h("p", { class: "muted ho-empty", text: ready ? "None yet. Create one with “New portfolio” (India) or “New US portfolio”, or open your edit link to add one you made elsewhere." : "None on this browser." })));
      const others = rows.filter((p) => !keyFor(p.id, p.mk));
      kids.push(h("section", { class: "card ho-section", "aria-labelledby": "ho-pub-title" },
        h("div", { class: "ho-section__head" },
          h("h2", { class: "hm-h2", id: "ho-pub-title", text: "Public portfolios" }),
          h("p", { class: "hm-sub", text: "Every saved portfolio, most recently changed first. The names are generated; nobody behind them is known." })),
        others.length ? h("ul", { class: "ho-plist" }, others.map((p) => listItem(p, false)))
          : h("p", { class: "muted ho-empty", text: rows.length ? "Only yours so far." : "No portfolios yet." })));
    }
    kids.push(foot(null, L.disclaimer));
    root.replaceChildren.apply(root, kids);
  }
  function listItem(p, mine) {
    if (p.gone) {
      return h("li", { class: "ho-pitem is-gone" },
        h("div", { class: "ho-pitem__main" }, h("b", { class: "ho-pitem__alias", text: p.id }), h("span", { class: "muted", text: "Not found: it may have been deleted." })),
        h("button", { type: "button", class: "btn btn--ghost btn--sm", onclick: () => { dropKey(p.id, p.mk); delete S.own[kid(p.id, p.mk)]; renderList(false); announce("Forgotten on this browser."); } }, h("span", { text: "Forget it" })));
    }
    const mk = MARKETS[p.mk] || MARKETS.nse;
    const meta = p.pending ? "Loading…" : [mk.short + " · " + mk.cur, ok(p.count) ? plural(p.count, "holding") : null, p.updated_at ? "updated " + when(p.updated_at) : null].filter(Boolean).join(" · ");
    return h("li", { class: "ho-pitem" },
      h("a", { class: "ho-pitem__link", href: mk.hash + p.id, "aria-label": (p.alias || p.id) + ", " + mk.label + " portfolio" },
        h("span", { class: "ho-pitem__avatar", "aria-hidden": "true", text: initials(p.alias || p.id) }),
        h("span", { class: "ho-pitem__main" },
          h("b", { class: "ho-pitem__alias", text: p.alias || p.id }),
          h("span", { class: "ho-pitem__meta", text: meta })),
        icon("arrow")));
  }
  function initials(alias) { return String(alias || "").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w.charAt(0).toUpperCase()).join(""); }

  // ------------------------------------------------------------------ #holdings/<id>: one portfolio
  async function loadPortfolio(id, quiet) {
    const req = ++S.req;
    clearTimer();
    if (!quiet) { S.doc = null; S.err = null; renderPortfolio(); }
    const body = $("#ho-body");
    if (quiet && body) body.setAttribute("aria-busy", "true");
    const r = await send("GET", M().api + "/" + id);
    if (req !== S.req || S.id !== id || S.mode !== "portfolio") return;
    if (body) body.removeAttribute("aria-busy");
    if (r.ok && r.data && r.data.portfolio) {
      const before = S.doc && S.doc.view && S.doc.view.summary;
      S.doc = r.data; S.err = null; S.loadedAt = A.nowMs();
      if (quiet && S.doc.view) { renderPortfolioParts(); announceRefresh(before); }
      else renderPortfolio();
      loadTargets(id, r.data.portfolio.version);
    } else {
      S.err = { status: r.status, text: errText(r), storage: r.data && r.data.storage };
      if (quiet && S.doc) {
        const st = $("#ho-refresh-state");
        if (st) st.textContent = "The last refresh failed: " + S.err.text;
      } else renderPortfolio();
    }
    schedule();
  }
  // brokers' published targets for the year view: once per portfolio version, then redraw the rows
  async function loadTargets(id, version) {
    const key = S.mk + ":" + id + "@" + version;
    if (S.targetsFor === key) return;
    S.targetsFor = key;
    S.targets = { loading: true };
    const r = await send("GET", M().api + "/" + id + "/targets");
    if (S.targetsFor !== key) return;
    S.targets = r.ok && r.data ? r.data : { error: errText(r) };
    if (S.mode === "portfolio" && S.id === id && S.doc && S.doc.view) renderPortfolioParts();
  }
  function announceRefresh(before) {
    const s = S.doc.view && S.doc.view.summary;
    if (!s) return;
    const changed = !before || before.value !== s.value;
    announce("Prices refreshed" + (changed ? ". Value " + money(s.value) + ", P&L " + moneySigned(s.pnl) + " (" + signedPct(s.pnl_pct) + ")." : ", no change."));
  }
  function schedule() {
    clearTimer();
    const v = S.doc && S.doc.view;
    const secs = v && ok(v.refresh_s) && v.refresh_s > 0 ? Math.max(15, v.refresh_s) : 0;
    if (!secs || S.mode !== "portfolio" || document.visibilityState !== "visible") { refreshState(); return; }
    const id = S.id;
    S.timer = window.setTimeout(() => {
      S.timer = 0;
      if (S.mode === "portfolio" && S.id === id && routeId() === id && document.visibilityState === "visible") loadPortfolio(id, true);
    }, secs * 1000);
    refreshState();
  }
  function clearTimer() { if (S.timer) { window.clearTimeout(S.timer); S.timer = 0; } }
  function routeId() { const m = /^#holdings\/(?:us\/)?([a-z2-9]{10})(?:\/|$)/.exec(location.hash); return m ? m[1] : null; }
  function refreshText() {
    const v = S.doc && S.doc.view;
    if (!v) return "";
    if (ok(v.refresh_s) && v.refresh_s > 0) {
      return document.visibilityState === "visible" ? "Auto-refresh every " + v.refresh_s + " s while this page is open" : "Auto-refresh paused while this page is hidden";
    }
    return "Auto-refresh off while " + M().exch + " is closed";
  }
  function refreshState() { const el = $("#ho-refresh-state"); if (el) el.textContent = refreshText(); }

  function renderPortfolio() {
    const kids = [];
    if (S.created && S.created.id === S.id) kids.push(createdPanel(S.created));
    if (!S.doc) {
      kids.push(h("div", { class: "ho-crumbs" }, backLink()));
      if (S.err) {
        const e = S.err;
        const acts = [h("a", { class: "btn", href: "#holdings" }, h("span", { text: "All portfolios" }))];
        if (e.status === 404 && keyFor(S.id)) acts.push(h("button", { type: "button", class: "btn btn--ghost", onclick: () => { dropKey(S.id); announce("Forgotten on this browser."); setHash("#holdings"); } }, h("span", { text: "Forget it on this browser" })));
        if (e.status !== 404) acts.unshift(h("button", { type: "button", class: "btn", onclick: () => loadPortfolio(S.id) }, icon("retry"), h("span", { text: "Try again" })));
        kids.push(h("h1", { class: "sr-only", id: "ho-title", tabindex: "-1", text: "Portfolio" }));
        kids.push(stateCard("error", e.status === 404 ? "No portfolio with this id" : e.status === 503 ? "Portfolios are not available right now" : "The portfolio could not be loaded",
          e.status === 503 && e.storage && e.storage.reason ? e.storage.reason : e.text, acts));
      } else {
        kids.push(h("h1", { class: "sr-only", id: "ho-title", tabindex: "-1", text: "Portfolio" }));
        kids.push(loadingCard("Loading the portfolio and its prices… The first view of a portfolio downloads each stock's daily chart (a few seconds a stock)."));
      }
      root.replaceChildren.apply(root, kids);
      return;
    }
    kids.push(h("div", { class: "ho-crumbs" }, backLink()));
    kids.push(h("div", { class: "ho-slot", id: "ho-headbox" }));
    if (S.notice) kids.push(h("div", { class: "banner banner--info ho-notice", role: "status" }, icon("info"), h("div", null, h("span", { text: S.notice }))));
    kids.push(h("div", { class: "ho-slot", id: "ho-keybox" }));
    kids.push(h("div", { class: "ho-slot", id: "ho-editbox" }));
    kids.push(h("div", { class: "ho-body", id: "ho-body", tabindex: "-1" }));
    root.replaceChildren.apply(root, kids);
    renderPortfolioParts();
    renderKeyBox();
    if (S.editing) openEditor(false);
  }
  function renderPortfolioParts() {
    const hb = $("#ho-headbox"), body = $("#ho-body");
    if (!hb || !body) return;
    const active = document.activeElement;
    const fk = active && active.dataset ? active.dataset.focus : null;
    hb.replaceChildren(portfolioHead());
    const v = S.doc.view;
    if (!v) body.replaceChildren(stateCard("warn", "No prices", "The view was not computed."));
    else {
      const extra = [];
      const yr = (v.rows || []).map((r) => r.year && r.year.note).find(Boolean);
      if (yr) extra.push(yr);
      const on = (v.rows || []).map((r) => r.outlook && r.outlook.note).find(Boolean);
      if (on) extra.push(on);
      if (S.targets && S.targets.long_note) extra.push(S.targets.long_note);
      if (S.targets && S.targets.note) extra.push(S.targets.note);
      (S.targets && S.targets.notes || []).forEach((n) => extra.push(n));
      body.replaceChildren(summaryCard(v), holdingsCard(v), foot(v.note, v.disclaimer, (v.notes || []).concat(extra)));
    }
    if (v && (v.warnings || []).length) body.insertBefore(h("div", { class: "banner banner--warn", role: "note" }, icon("alert"), h("ul", null, v.warnings.map((w) => h("li", { text: w })))), body.firstChild);
    if (fk) { const el = root.querySelector("[data-focus='" + CSS.escape(fk) + "']"); if (el) { try { el.focus({ preventScroll: true }); } catch (e) { el.focus(); } } }
  }
  function portfolioHead() {
    const p = S.doc.portfolio, v = S.doc.view || {};
    const key = keyFor(p.id);
    const m = v.market || {};
    const state = m.state || "unknown";
    const stateText = (M().states[state] || M().exch) + (state === "holiday" && m.holiday_name ? " · " + m.holiday_name : "");
    const asOfMs = Date.parse(v.as_of);
    const prices = !v.as_of ? "No prices yet"
      : v.live ? "Prices delayed · as of " + timeLabel(v.as_of) + " IST · " + ago(A.nowMs() - asOfMs)
      : "Prices: close of " + dayLabel(v.as_of) + (ago(A.nowMs() - asOfMs) ? " (" + ago(A.nowMs() - asOfMs) + ")" : "");
    const count = ok(p.count) ? p.count : (p.holdings || []).length;
    return headCard([
      h("div", { class: "ho-head__text" },
        h("div", { class: "ho-head__eyebrow" }, h("span", { class: "eyebrow", text: S.mk === "us" ? "US portfolio · dollars" : "Portfolio" }),
          key ? h("span", { class: "badge badge--accent", text: "You can edit" }) : h("span", { class: "badge", text: "View only" })),
        title(p.alias || p.id),
        h("p", { class: "ho-head__meta" },
          h("span", { text: plural(count, "holding") }), h("span", { class: "ho-dot", "aria-hidden": "true", text: "·" }),
          h("span", { text: "updated " + when(p.updated_at) })),
        h("p", { class: "ho-head__status" },
          h("span", { class: "pill ho-pill", "data-state": state }, h("span", { class: "pill__dot", "aria-hidden": "true" }), h("span", { text: stateText })),
          h("span", { class: "ho-head__prices", text: prices + (S.doc.cached ? " · cached" : "") }),
          h("span", { class: "ho-head__refresh", id: "ho-refresh-state", text: refreshText() }))),
      h("div", { class: "ho-head__side ho-actions" },
        h("button", { type: "button", class: "btn btn--ghost btn--sm", "data-focus": "refresh", onclick: () => loadPortfolio(p.id, true) }, icon("retry"), h("span", { text: "Refresh" })),
        h("button", { type: "button", class: "btn btn--ghost btn--sm", "data-focus": "share", onclick: (e) => copyText(location.origin + "/" + M().hash + p.id, e.currentTarget, "Link copied") }, icon("copy"), h("span", { text: "Copy view link" })),
        key ? h("button", { type: "button", class: "btn btn--accent btn--sm", "data-focus": "edit", "aria-expanded": String(S.editing), onclick: () => { if (S.editing) closeEditor(); else openEditor(true); } }, h("span", { text: S.editing ? "Close the editor" : "Edit holdings" })) : null,
        key ? h("button", { type: "button", class: "btn btn--ghost btn--sm ho-danger", "data-focus": "delete", onclick: () => deletePortfolio() }, icon("x"), h("span", { text: "Delete" })) : null,
        !key ? h("button", { type: "button", class: "btn btn--ghost btn--sm", "data-focus": "havekey", "aria-expanded": String(S.keyForm), onclick: () => { S.keyForm = !S.keyForm; renderKeyBox(); renderPortfolioParts(); if (S.keyForm) focusEl($("#ho-key-input")); } }, icon("shield"), h("span", { text: "I have the edit key" })) : null)]);
  }

  function summaryCard(v) {
    const s = v.summary || {};
    const tile = (label, value, sub, cls) => h("div", { class: "ho-tile" },
      h("span", { class: "ho-tile__label", text: label }),
      h("span", { class: "ho-tile__value num" + (cls || ""), text: value }),
      sub ? h("span", { class: "ho-tile__sub num" + (cls || ""), text: sub }) : null);
    const dayLabelText = v.live ? "Today's P&L" : "Last session's P&L";
    const partial = ok(s.priced) && ok(s.count) && s.priced < s.count;
    return h("section", { class: "card ho-summary", "aria-labelledby": "ho-sum-title" },
      h("h2", { class: "sr-only", id: "ho-sum-title", text: "Summary" }),
      h("div", { class: "ho-tiles" },
        tile("Invested", money(s.invested), partial ? s.priced + " of " + s.count + " priced" : plural(s.count || 0, "holding")),
        tile("Current value", money(s.value), ok(s.gainers) ? s.gainers + " in profit · " + (s.losers || 0) + " at a loss" : null),
        tile("P&L", moneySigned(s.pnl), signedPct(s.pnl_pct), tone(s.pnl)),
        tile(dayLabelText, moneySigned(s.day_pnl), signedPct(s.day_pnl_pct), tone(s.day_pnl))),
      sectorBar(s));
  }
  function sectorBar(s) {
    const secs = (s.sectors || []).filter((x) => ok(x.weight_pct) && x.weight_pct > 0);
    if (!secs.length) return null;
    const label = "Sector allocation: " + secs.map((x) => x.sector + " " + nf(1).format(x.weight_pct) + "%").join(", ");
    return h("div", { class: "ho-sectors" },
      h("div", { class: "ho-sectors__head" }, h("h3", { class: "ho-h3", text: "Sector allocation" }),
        s.largest && s.largest.symbol ? h("span", { class: "hm-sub", text: "Largest holding: " + baseSym(s.largest.symbol) + " (" + nf(1).format(s.largest.weight_pct) + "% of the value)" }) : null),
      h("div", { class: "ho-secbar", role: "img", "aria-label": label },
        secs.map((x, i) => h("span", { class: "ho-secbar__seg ho-c" + (i % 8), style: { "flex-grow": String(x.weight_pct) }, title: x.sector + ": " + nf(1).format(x.weight_pct) + "%" }))),
      h("ul", { class: "ho-seclegend" }, secs.map((x, i) => h("li", null,
        h("i", { class: "ho-sw ho-c" + (i % 8), "aria-hidden": "true" }),
        h("span", { class: "ho-seclegend__name", text: x.sector }),
        h("b", { class: "num", text: nf(1).format(x.weight_pct) + "%" }),
        x.count > 1 ? h("span", { class: "muted", text: "(" + x.count + ")" }) : null))));
  }

  function sortedRows(v) {
    const rows = (v.rows || []).slice();
    const k = S.sort.key, dir = S.sort.dir;
    rows.sort((a, b) => {
      if (k === "symbol") return dir * String(a.symbol).localeCompare(String(b.symbol));
      const x = a[k], y = b[k];
      if (!ok(x) && !ok(y)) return 0; if (!ok(x)) return 1; if (!ok(y)) return -1;
      return dir * (x - y);
    });
    return rows;
  }
  function holdingsCard(v) {
    const rows = sortedRows(v);
    const sortBox = h("div", { class: "ho-sort" },
      h("span", { class: "ho-sort__label", id: "ho-sort-l", text: "Sort by" }),
      h("div", { class: "toggle", role: "group", "aria-labelledby": "ho-sort-l" }, SORTS.map((s) => h("button", {
        type: "button", "aria-pressed": String(S.sort.key === s[0]), "data-focus": "sort-" + s[0],
        onclick: () => {
          S.sort = { key: s[0], dir: S.sort.key === s[0] ? -S.sort.dir : (s[0] === "symbol" ? 1 : -1) };
          renderPortfolioParts();
        } }, s[0] === "pnl" ? "P&L " + M().cur : s[1], S.sort.key === s[0] ? (S.sort.dir > 0 ? " ▲" : " ▼") : ""))));
    return h("section", { class: "card ho-holdings", "aria-labelledby": "ho-hold-title" },
      h("div", { class: "ho-holdings__head" },
        h("div", null, h("h2", { class: "hm-h2", id: "ho-hold-title", text: "Holdings" }),
          h("p", { class: "hm-sub", text: S.mk === "us"
            ? "P&L is in US dollars, before charges and taxes. 1 month: the chart and its odds, simulated from the stock's own last two years (not yet back-tested on US history). 1 year: what the last year looked like and the targets brokers published; no forecast, and no yearly chance (the odds reach 3 months). Levels and long term: the price levels the simulated paths touched within 1 week, 1 month and 3 months, and the stock's record over years (SEC fundamentals and returns against the S&P 500), with the reasons. Nothing here is a recommendation. Choose a holding for the full US analysis."
            : "P&L is before charges and taxes. 1 month: the chart and its odds measured from history. 1 year: what the last year looked like and the targets brokers published; no forecast, and no yearly chance (the odds reach 3 months). Levels and long term: the price levels similar past cases touched within 1 week, 1 month and 3 months, and the stock's record over years (fundamentals and returns against NIFTY 50), with the reasons. Nothing here is a recommendation. Choose a holding for the full analysis." })),
        sortBox),
      holdingsTable(rows),
      h("ul", { class: "ho-cards" }, rows.map(holdingCard)));
  }
  function viewChip(view) {
    const label = (view && view.label) || "Not available";
    const dir = /bullish/i.test(label) ? "up" : /bearish/i.test(label) ? "down" : "flat";
    return h("span", { class: "ho-view ho-view--" + dir + (/leaning/i.test(label) ? " is-lean" : "") + (label === "Not available" ? " is-na" : ""),
      title: "A description of the chart (trend, averages, RSI), not a recommendation" + (view && ok(view.score) ? ". Technical score " + view.score + " of 100" : "") },
      icon(dir === "up" ? "up" : dir === "down" ? "down" : "minus"), h("span", { text: label }));
  }
  function flags(view) {
    const f = (view && view.flags) || [];
    if (!f.length) return null;
    return h("ul", { class: "ho-flags" }, f.map((x) => h("li", { class: "ho-flag ho-flag--" + (x.tone === "warn" ? "warn" : x.tone === "good" ? "good" : "info") },
      x.tone === "warn" ? icon("alert") : null, h("span", { text: x.text }))));
  }
  // the reading used only the bars after an unadjusted corporate action (a demerger or split): say so
  function dataNote(view) {
    return view && view.data_note ? h("p", { class: "ho-odds muted", text: view.data_note }) : null;
  }
  function oddsLine(view) {
    const o = view && view.odds;
    if (o && o.text) return h("p", { class: "ho-odds", text: o.text });
    if (o && o.reason) return h("p", { class: "ho-odds muted", text: "Odds: " + o.reason });
    return null;
  }
  function yearChip(y) {
    const label = (y && y.available && y.label) || "Not enough history";
    const dir = /uptrend/i.test(label) ? "up" : /downtrend/i.test(label) ? "down" : "flat";
    return h("span", { class: "ho-view ho-view--" + dir + (label === "Not enough history" ? " is-na" : ""),
      title: "What the last year looked like (200-day average, return, falls), not a forecast" },
    icon(dir === "up" ? "up" : dir === "down" ? "down" : "minus"), h("span", { text: label }));
  }
  function targetLine(r) {
    const T = S.targets;
    if (!T || T.loading) return h("p", { class: "ho-odds muted", text: "Brokers' targets: loading…" });
    if (T.error) return null;
    const t = (T.targets || {})[r.symbol];
    if (!t) return null;
    return h("p", { class: "ho-odds" }, h("span", { text: t.text || "" }), t.counted ? h("span", { class: "muted", text: " " + t.counted }) : null);
  }
  // the view cell: 1 month (chart, flags, odds) and 1 year (what the year looked like, brokers' targets)
  function viewBlocks(r, v) {
    const y = r.year || {};
    return [
      h("div", { class: "ho-hz" }, h("span", { class: "ho-hz__k", text: "1 month" }), viewChip(v),
        v.brief ? h("p", { class: "ho-brief", text: v.brief }) : (v.reason ? h("p", { class: "ho-brief muted", text: v.reason }) : null),
        flags(v), oddsLine(v), dataNote(v)),
      h("div", { class: "ho-hz" }, h("span", { class: "ho-hz__k", text: "1 year" }), yearChip(y),
        y.brief ? h("p", { class: "ho-brief", text: y.brief }) : (y.reason ? h("p", { class: "ho-brief muted", text: y.reason }) : null),
        targetLine(r)),
      outlookBlock(r),
    ];
  }
  // levels by time frame (method V, from the view) and the long-term record (from the slower targets call), folded
  function sitesPart(key, sym) {
    const T = S.targets;
    if (!T || T.loading || T.error) return null;
    return (T[key] || {})[sym] || null;
  }
  function outlookBlock(r) {
    const o = r.outlook || {};
    const lt = sitesPart("long_term", r.symbol);
    const tg = sitesPart("targets", r.symbol);
    const loading = S.targets && S.targets.loading;
    const q = (o.levels || []).find((x) => x.horizon === "3m");
    const line = [];
    if (q) line.push("3 months: half touched +" + nf(1).format(q.up_50_pct) + "% (" + money(q.up_50_price, 0) + ")");
    line.push("Long term: " + (lt ? lt.label : loading ? "loading…" : "—"));
    const O = window.NSEOutlook;
    if (!O) return null;
    const near = O.nearPart(o, [o.back_to_cost && o.back_to_cost.text, tg && tg.reach && tg.reach.text], money);
    const far = lt
      ? O.longPart(lt)
      : [h("p", { class: "ho-odds muted", text: loading ? "Fundamentals and the long-term record: loading…" : (S.targets && S.targets.error) ? "The long-term record could not be loaded." : "No long-term record." })];
    const d = h("details", { class: "ho-hz ho-out", ontoggle: () => { if (d.open) S.openOut.add(r.symbol); else S.openOut.delete(r.symbol); } },
      h("summary", { class: "ho-out__sum", "data-focus": "out-" + r.symbol },
        h("span", { class: "ho-hz__k", text: "Levels and long term" }), h("span", { class: "ho-out__line", text: line.join(" · ") })),
      h("div", { class: "ho-out__part" }, h("span", { class: "ho-out__k", text: "Price levels by time frame (from past prices)" }), near),
      h("div", { class: "ho-out__part" }, h("span", { class: "ho-out__k", text: "Long term (years)" }), far));
    if (S.openOut.has(r.symbol)) d.open = true;
    return d;
  }
  function openRow(r, ev) {
    if (ev && ev.target && ev.target.closest && ev.target.closest("a, button, input, select, textarea, details")) return;
    const p = S.doc && S.doc.portfolio;
    window.NSEHoldingContext = { id: p ? p.id : S.id, alias: p ? p.alias : "", symbol: r.symbol, qty: r.qty, avg_price: r.avg_price };
    location.hash = r.analyze_url || "#analyze/" + encodeURIComponent(r.symbol);
  }
  function symLink(r, cls) {
    return h("a", { class: cls, href: r.analyze_url || "#analyze/" + encodeURIComponent(r.symbol), "data-focus": "row-" + r.symbol,
      onclick: (e) => { e.preventDefault(); openRow(r); }, title: "Open the full analysis of " + baseSym(r.symbol) }, baseSym(r.symbol));
  }
  function holdingsTable(rows) {
    const th = (text, cls) => h("th", { scope: "col", class: cls || null, text: text });
    return h("div", { class: "ho-tbl-wrap" },
      h("table", { class: "ho-tbl" },
        h("caption", { class: "sr-only", text: "Holdings with buying price, current status and a view on each stock" }),
        h("thead", null, h("tr", null, th("Stock"), th("Qty", "num"), th("Avg buy", "num"), th("Last · today", "num"), th("P&L", "num"), th("Weight", "num"), th("View"))),
        h("tbody", null, rows.map((r) => {
          const v = r.view || {};
          const pr = r.price || {};
          const stock = h("th", { scope: "row", class: "ho-tbl__stock" }, symLink(r, "ho-sym"), h("span", { class: "ho-tbl__name", text: r.name || "" }),
            r.buy_date ? h("span", { class: "ho-tbl__date", text: "Bought " + dayLabel(r.buy_date, false) + " " + String(r.buy_date).slice(0, 4) }) : null);
          if (r.error) {
            return h("tr", { class: "ho-tr is-error", onclick: (e) => openRow(r, e) }, stock,
              h("td", { class: "num", text: qtyText(r.qty) }), h("td", { class: "num", text: money(r.avg_price) }),
              h("td", { colspan: "4", class: "ho-tbl__err" }, icon("alert"), h("span", { text: r.error })));
          }
          return h("tr", { class: "ho-tr", onclick: (e) => openRow(r, e) }, stock,
            h("td", { class: "num", text: qtyText(r.qty) }),
            h("td", { class: "num", text: money(r.avg_price) }),
            h("td", { class: "num" }, h("span", { class: "ho-strong", text: money(pr.last) }), h("span", { class: "ho-small" + tone(r.day_change_pct), text: signedPct(r.day_change_pct) })),
            h("td", { class: "num" }, h("span", { class: "ho-strong" + tone(r.pnl), text: moneySigned(r.pnl) }), h("span", { class: "ho-small" + tone(r.pnl), text: signedPct(r.pnl_pct) })),
            h("td", { class: "num", text: ok(r.weight_pct) ? nf(1).format(r.weight_pct) + "%" : "—" }),
            h("td", { class: "ho-tbl__view" }, viewBlocks(r, v)));
        }))));
  }
  function holdingCard(r) {
    const v = r.view || {};
    const pr = r.price || {};
    const kv = (k, val, cls) => h("div", { class: "ho-kv" }, h("dt", { text: k }), h("dd", { class: "num" + (cls || ""), text: val }));
    return h("li", { class: "ho-card" + (r.error ? " is-error" : ""), onclick: (e) => openRow(r, e) },
      h("div", { class: "ho-card__head" },
        h("div", { class: "ho-card__id" }, symLink(r, "ho-sym ho-card__sym"), h("span", { class: "ho-tbl__name", text: r.name || "" })),
        r.error ? null : h("div", { class: "ho-card__px" }, h("span", { class: "ho-strong num", text: money(pr.last) }), h("span", { class: "ho-small num" + tone(r.day_change_pct), text: signedPct(r.day_change_pct) + " today" }))),
      r.error ? h("p", { class: "ho-tbl__err" }, icon("alert"), h("span", { text: r.error })) : null,
      h("dl", { class: "ho-kvs" },
        kv("Qty", qtyText(r.qty)),
        kv("Avg buy", money(r.avg_price)),
        r.error ? null : kv("P&L", moneySigned(r.pnl) + " (" + signedPct(r.pnl_pct) + ")", tone(r.pnl)),
        r.error ? null : kv("Weight", ok(r.weight_pct) ? nf(1).format(r.weight_pct) + "%" : "—")),
      r.error ? null : h("div", { class: "ho-card__view" }, viewBlocks(r, v)));
  }

  // ------------------------------------------------------------------ the edit key: "I have the edit key", the one-time link panel
  function renderKeyBox() {
    const box = $("#ho-keybox");
    if (!box) return;
    if (!S.keyForm || !S.doc || keyFor(S.id)) { box.replaceChildren(); return; }
    const err = h("p", { class: "field__error", id: "ho-key-error", role: "alert" });
    const input = h("input", { id: "ho-key-input", type: "password", autocomplete: "off", spellcheck: "false", autocapitalize: "off",
      placeholder: "The key from your edit link", "aria-describedby": "ho-key-hint ho-key-error" });
    const form = h("form", { class: "card ho-keyform", novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      let k = input.value.trim();
      const m = /#holdings\/(?:us\/)?([a-z2-9]{10})\/edit\/([A-Za-z0-9_-]{20,100})/.exec(k);  // a whole edit link pasted
      if (m) { if (m[1] !== S.id) { err.textContent = "That edit link is for another portfolio (" + m[1] + ")."; return; } k = m[2]; }
      if (!KEY_RE.test(k)) { err.textContent = "An edit key is 20 to 100 letters, digits, - and _."; focusEl(input); return; }
      err.textContent = "";
      const btn = form.querySelector("button[type=submit]"); btn.disabled = true;
      const r = await send("POST", M().api + "/" + S.id + "/verify", undefined, k);
      btn.disabled = false;
      if (r.ok && r.data.ok) {
        const stored = saveKey(S.id, k);
        S.keyForm = false;
        S.notice = stored ? "Edit key accepted and kept on this browser. You can edit this portfolio." : "Edit key accepted for this visit (this browser blocks storage, so it is not kept).";
        renderPortfolio();
        announce("Edit key accepted.");
        focusEl($("[data-focus='edit']"));
      } else {
        err.textContent = r.ok ? "This key does not match this portfolio." : errText(r);
        focusEl(input);
      }
    } },
      h("div", { class: "field" },
        h("label", { class: "field__label", for: "ho-key-input", text: "Edit key" }),
        h("div", { class: "ho-keyform__row" }, h("div", { class: "input" }, input),
          h("button", { type: "submit", class: "btn btn--accent" }, h("span", { text: "Check the key" })),
          h("button", { type: "button", class: "btn btn--ghost", onclick: () => { S.keyForm = false; renderKeyBox(); renderPortfolioParts(); focusEl($("[data-focus='havekey']")); } }, h("span", { text: "Cancel" }))),
        h("p", { class: "field__hint", id: "ho-key-hint", text: "Paste the key, or the whole edit link you saved when the portfolio was made. It is checked by the server and then kept only in this browser." }),
        err));
    box.replaceChildren(form);
  }
  function createdPanel(c) {
    const input = h("input", { class: "mono", type: "text", readonly: true, value: c.url, "aria-label": "Your edit link", onfocus: (e) => e.target.select() });
    return h("section", { class: "card ho-created", role: "region", "aria-labelledby": "ho-created-title" },
      h("div", { class: "ho-created__icon" }, icon("shield")),
      h("div", { class: "ho-created__body" },
        h("h2", { class: "hm-h2", id: "ho-created-title", tabindex: "-1", text: "Saved. Keep your edit link" }),
        h("p", { class: "ho-created__warn" }, h("b", { text: "This link is shown only once and cannot be recovered. " }),
          "Anyone with it can change or delete the portfolio. This browser remembers it, but save the link somewhere safe (a password manager or a note) to edit from another device."),
        h("div", { class: "ho-created__row" }, h("div", { class: "input ho-created__input" }, input),
          h("button", { type: "button", class: "btn btn--accent", onclick: (e) => copyText(c.url, e.currentTarget, "Copied") }, icon("copy"), h("span", { text: "Copy the edit link" }))),
        h("p", { class: "hm-sub", text: "To share the portfolio without the power to edit, use “Copy view link”." }),
        h("button", { type: "button", class: "linkbtn", onclick: () => { S.created = null; const el = $(".ho-created"); if (el) el.remove(); focusTitle(); } }, "I saved it, hide this")));
  }
  async function copyText(text, btn, done) {
    let copied = false;
    try { if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); copied = true; } } catch (e) { copied = false; }
    if (!copied) {
      const ta = h("textarea", { class: "sr-only", readonly: true });
      ta.value = text;
      document.body.append(ta);
      ta.select();
      try { copied = document.execCommand("copy"); } catch (e) { copied = false; }
      ta.remove();
    }
    const label = btn && btn.querySelector("span");
    if (label) {
      const was = label.textContent;
      label.textContent = copied ? done : "Select and copy it";
      window.setTimeout(() => { label.textContent = was; }, 1800);
    }
    announce(copied ? done : "Copying did not work; select the link and copy it.");
  }

  // ------------------------------------------------------------------ delete
  async function deletePortfolio() {
    const p = S.doc && S.doc.portfolio;
    const key = p && keyFor(p.id);
    if (!p || !key) return;
    if (!window.confirm("Delete the portfolio “" + p.alias + "”? Everyone with its link loses it. This cannot be undone.")) return;
    const r = await send("DELETE", M().api + "/" + p.id, undefined, key);
    if (r.ok) {
      dropKey(p.id);
      S.doc = null; S.created = null; S.editing = false; ED = null;
      if (S.list) S.list.portfolios = (S.list.portfolios || []).filter((x) => x.id !== p.id);
      announce("Portfolio " + p.alias + " deleted.");
      setHash("#holdings");
    } else {
      window.alert(r.status === 403 ? "The edit key kept on this browser is not accepted for this portfolio." : errText(r));
    }
  }

  // ------------------------------------------------------------------ the editor (new and edit)
  function blankRow() { return { symbol: "", name: "", qty: "", avg: "", date: "" }; }
  function rowFrom(x) {
    return { symbol: x.symbol || "", name: x.name || "", qty: ok(x.qty) ? String(x.qty) : (x.qty || ""), avg: ok(x.avg_price) ? String(x.avg_price) : (x.avg_price || ""), date: x.buy_date || "" };
  }
  function newEditor(holdings, version) {
    const rows = (holdings && holdings.length ? holdings.map(rowFrom) : [blankRow(), blankRow(), blankRow()]);
    return { rows: rows.map((r) => ({ data: r })), version: version || null, imp: null, el: null, saving: false };
  }
  function openEditor(fresh) {
    const box = $("#ho-editbox");
    if (!box || !S.doc) return;
    if (fresh || !ED || ED.forId !== S.id) { ED = newEditor(S.doc.portfolio.holdings, S.doc.portfolio.version); ED.forId = S.id; }
    S.editing = true;
    box.replaceChildren(editorCard(false));
    const hb = $("#ho-headbox"); if (hb) hb.replaceChildren(portfolioHead());
    if (fresh) { const t = $("#ho-ed-title"); if (t) { t.scrollIntoView({ block: "start", behavior: "smooth" }); focusEl(t); } }
  }
  function closeEditor() {
    S.editing = false; ED = null;
    const box = $("#ho-editbox"); if (box) box.replaceChildren();
    const hb = $("#ho-headbox"); if (hb) hb.replaceChildren(portfolioHead());
    focusEl($("[data-focus='edit']"));
  }
  function showNew() {
    clearTimer();
    S.mode = "new"; S.id = null; S.editing = false;
    if (!ED || ED.forId !== S.mk + ":new") { ED = newEditor(null, null); ED.forId = S.mk + ":new"; }
    const storage = S.list && S.list.storage;
    const blocked = storage && storage.ready === false;
    root.replaceChildren.apply(root, [
      h("div", { class: "ho-crumbs" }, backLink()),
      headCard([h("div", { class: "ho-head__text" },
        h("span", { class: "eyebrow", text: "Holdings" }),
        title(M().newTitle),
        h("p", { class: "ho-head__lede", text: S.mk === "us"
          ? "Type the US stocks you hold (NYSE / Nasdaq), with prices in US dollars. This is a separate portfolio from your Indian ones: its money is never added to rupees. Only the ticker, the quantity, the average buying price and an optional buying date are saved, under a generated name. Nothing that identifies you is stored."
          : "Type your holdings, or upload the holdings file your broker lets you download. Only the stock, the quantity, the average buying price and an optional buying date are saved, under a generated name. Nothing that identifies you is stored." }))]),
      h("p", { class: "ho-public-note", role: "note" }, icon("shield"), h("span", { text: PUBLIC_NOTE })),
      blocked ? h("div", { class: "banner banner--warn", role: "alert" }, icon("alert"), h("div", null, h("strong", { text: "Saving is not possible right now. " }), h("span", { text: storage.reason || "" }))) : null,
      editorCard(true),
      foot(null, S.list && S.list.disclaimer)].filter(Boolean));
    if (!S.list) send("GET", MARKETS.nse.api).then((r) => { if (r.ok) { S.list = r.data; if (S.mode === "new" && r.data.storage && r.data.storage.ready === false) showNew(); } });
  }

  function editorCard(isNew) {
    const card = h("section", { class: "card ho-editor", "aria-labelledby": "ho-ed-title" });
    ED.el = card;
    ED.isNew = isNew;
    const formErr = h("p", { class: "field__error ho-ed__error", id: "ho-ed-error", role: "alert" });
    const rowsBox = h("div", { class: "ho-rows", id: "ho-rows" });
    const storage = S.list && S.list.storage;
    const blocked = isNew && storage && storage.ready === false;
    card.append(
      h("div", { class: "ho-editor__head" },
        h("h2", { class: "hm-h2", id: "ho-ed-title", tabindex: "-1", text: isNew ? "Your holdings" : "Edit the holdings" }),
        h("p", { class: "hm-sub", text: "One row per stock; rows of the same stock are merged when saved (quantity added up, average price weighted). Up to " + MAX_ROWS + " stocks." })),
      h("div", { class: "ho-editor__cols" },
        h("div", { class: "ho-manual" },
          h("h3", { class: "ho-h3", text: "Type them in" }),
          h("p", { class: "ho-hint" }, icon("info"), h("span", { text: M().priceHint })),
          h("div", { class: "ho-rows__labels", "aria-hidden": "true" }, h("span", { text: "Stock" }), h("span", { text: "Qty" }), h("span", { text: "Avg buy price (" + M().cur + ")" }), h("span", { text: "Buy date (optional)" }), h("span")),
          rowsBox,
          h("button", { type: "button", class: "btn btn--ghost btn--sm ho-addrow", onclick: () => { addRow(blankRow(), true); } }, h("span", { text: "+ Add a row" }))),
        S.mk === "us" ? usImportNote() : importCard()),
      h("div", { class: "ho-editor__foot" },
        formErr,
        h("div", { class: "ho-editor__actions" },
          h("button", { type: "button", class: "btn-primary ho-save", id: "ho-save", disabled: blocked || null, onclick: () => save() },
            h("span", { class: "btn-primary__label", text: isNew ? "Save the portfolio" : "Save the changes" })),
          isNew ? h("a", { class: "btn btn--ghost", href: "#holdings" }, h("span", { text: "Cancel" }))
            : h("button", { type: "button", class: "btn btn--ghost", onclick: () => closeEditor() }, h("span", { text: "Cancel" }))),
        h("p", { class: "hm-sub", text: isNew ? "Saving makes the portfolio public under a generated name and gives you a secret edit link, shown once." : "Everyone with the link sees the change at once." })));
    ED.rowsBox = rowsBox;
    ED.rows.forEach((r) => { r.el = null; });
    ED.rows.forEach((r) => mountRow(r));
    if (ED.imp && (ED.imp.preview || ED.imp.error)) renderPreview();
    return card;
  }

  let rowSeq = 0;
  function addRow(data, focus) {
    if (ED.rows.length >= MAX_ROWS) { setFormError("Up to " + MAX_ROWS + " stocks in one portfolio."); return null; }
    const r = { data: data };
    ED.rows.push(r);
    mountRow(r);
    if (focus) focusEl(r.inputs.symbol);
    return r;
  }
  function mountRow(r) {
    const n = ++rowSeq;
    const first = !ED.rowsBox.childElementCount;
    const id = "ho-r" + n;
    const d = r.data;
    const listId = id + "-list";
    const sym = h("input", { id: id + "-sym", type: "text", role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": listId,
      "aria-label": "Stock (company name or " + M().symWord + ")", placeholder: first ? M().placeholder : "", autocomplete: "off", spellcheck: "false", autocapitalize: "characters", maxlength: "60", value: d.symbol });
    const us = S.mk === "us";
    const qty = h("input", { id: id + "-qty", type: "text", inputmode: us ? "decimal" : "numeric", "aria-label": us ? "Quantity (shares; fractions allowed)" : "Quantity (whole shares)",
      placeholder: first ? (us ? "e.g. 0.147" : "e.g. 40") : "", autocomplete: "off", value: d.qty });
    const avg = h("input", { id: id + "-avg", type: "text", inputmode: "decimal", "aria-label": "Average buy price in " + (S.mk === "us" ? "US dollars" : "rupees"), placeholder: first ? (S.mk === "us" ? "e.g. 189.50" : "e.g. 1,234.50") : "", autocomplete: "off", value: d.avg });
    const date = h("input", { id: id + "-date", type: "date", "aria-label": "Buy date (optional)", min: "1990-01-01", max: todayIST(), value: d.date });
    const name = h("span", { class: "ho-row__name", id: id + "-name", text: d.name || "" });
    const list = h("ul", { class: "az-list ho-ta", id: listId, role: "listbox", "aria-label": S.mk === "us" ? "Matching US stocks" : "Matching NSE stocks", hidden: true });
    const err = h("p", { class: "field__error ho-row__error", id: id + "-err", role: "alert" });
    sym.setAttribute("aria-describedby", id + "-name " + id + "-err");
    [qty, avg, date].forEach((x) => x.setAttribute("aria-describedby", id + "-err"));
    const cell = (label, input, cls) => h("div", { class: "ho-row__cell " + cls }, h("span", { class: "ho-row__label", "aria-hidden": "true", text: label }), h("div", { class: "input ho-input" }, input));
    const el = h("div", { class: "ho-row" },
      h("div", { class: "ho-row__cell ho-row__sym" }, h("span", { class: "ho-row__label", "aria-hidden": "true", text: "Stock" }),
        h("div", { class: "ho-combo" }, h("div", { class: "input ho-input" }, sym), list), name),
      cell("Qty", qty, "ho-row__qty"), cell("Avg buy price (" + M().cur + ")", avg, "ho-row__avg"), cell("Buy date", date, "ho-row__date"),
      h("button", { type: "button", class: "btn btn--ghost btn--sm ho-row__rm", "aria-label": "Remove this row", title: "Remove this row", onclick: () => removeRow(r) }, icon("x")),
      err);
    r.el = el; r.inputs = { symbol: sym, qty: qty, avg: avg, date: date }; r.nameEl = name; r.errEl = err;
    sym.addEventListener("input", () => { r.data.symbol = sym.value; r.data.name = ""; name.textContent = ""; clearRowError(r); typeahead(r, list); });
    sym.addEventListener("keydown", (e) => taKey(e, r, list));
    sym.addEventListener("blur", () => window.setTimeout(() => { closeList(r, list); const v = sym.value.trim(); if (v && !/\s/.test(v) && /^[A-Za-z0-9&.:-]+$/.test(v) && !r.data.name) { const s = normSym(v); sym.value = s; r.data.symbol = s; lookupName(r, s); } }, 160));
    qty.addEventListener("input", () => { r.data.qty = qty.value; clearRowError(r); });
    avg.addEventListener("input", () => { r.data.avg = avg.value; clearRowError(r); });
    date.addEventListener("input", () => { r.data.date = date.value; clearRowError(r); });
    ED.rowsBox.append(el);
  }
  function removeRow(r) {
    const i = ED.rows.indexOf(r);
    if (i < 0) return;
    ED.rows.splice(i, 1);
    r.el.remove();
    if (!ED.rows.length) addRow(blankRow(), false);
    const next = ED.rows[Math.min(i, ED.rows.length - 1)];
    focusEl(next && next.inputs.symbol);
    announce("Row removed.");
  }
  function clearRowError(r) { if (r.errEl.textContent) { r.errEl.textContent = ""; r.el.classList.remove("is-invalid"); } }
  function setFormError(t) { const e = $("#ho-ed-error"); if (e) e.textContent = t || ""; }

  // symbol typeahead from /api/search (the Analyze tab's endpoint)
  function closeList(r, list) { list.hidden = true; r.inputs.symbol.setAttribute("aria-expanded", "false"); r.inputs.symbol.removeAttribute("aria-activedescendant"); r.ta = null; }
  function typeahead(r, list) {
    window.clearTimeout(r.taT);
    const q = r.inputs.symbol.value.trim();
    if (q.length < 2) { closeList(r, list); return; }
    r.taT = window.setTimeout(async () => {
      const req = r.taReq = (r.taReq || 0) + 1;
      let res;
      const us = S.mk === "us";
      try { res = await getJSON(apiUrl(M().search, { q: q, limit: 8 })); } catch (e) { return; }
      if (req !== r.taReq || r.inputs.symbol.value.trim() !== q) return;
      const rows = ((res.data && res.data.results) || []).map((x) => us ? { symbol: x.ticker, name: x.name, industry: x.sector } : x);
      r.ta = { rows: rows, active: -1 };
      if (!rows.length) {
        list.replaceChildren(h("li", { class: "az-opt az-opt--empty", role: "option", "aria-disabled": "true", text: "No " + (us ? "US" : "NSE") + " stock matches “" + q + "”." }));
      } else {
        list.replaceChildren.apply(list, rows.map((x, i) => h("li", { class: "az-opt", id: list.id + "-" + i, role: "option", "aria-selected": "false",
          onmousedown: (e) => { e.preventDefault(); pick(r, list, x); } },
          h("span", { class: "az-opt__sym" }, h("b", { text: baseSym(x.symbol) }), us ? null : h("span", { class: "suffix", text: ".NS" })),
          h("span", { class: "az-opt__name", text: x.name || "" }), h("span", { class: "az-opt__meta", text: x.industry || "" }))));
      }
      list.hidden = false;
      r.inputs.symbol.setAttribute("aria-expanded", "true");
    }, 180);
  }
  function taKey(e, r, list) {
    const t = r.ta;
    if (e.key === "Escape") { if (!list.hidden) { e.preventDefault(); closeList(r, list); } return; }
    if (!t || list.hidden || !t.rows.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      t.active = (t.active + (e.key === "ArrowDown" ? 1 : -1) + t.rows.length) % t.rows.length;
      Array.from(list.children).forEach((li, i) => li.setAttribute("aria-selected", String(i === t.active)));
      r.inputs.symbol.setAttribute("aria-activedescendant", list.id + "-" + t.active);
      const li = list.children[t.active]; if (li && li.scrollIntoView) li.scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") {
      e.preventDefault();
      pick(r, list, t.rows[Math.max(0, t.active)]);
    }
  }
  function pick(r, list, x) {
    if (!x) return;
    r.inputs.symbol.value = x.symbol; r.data.symbol = x.symbol; r.data.name = x.name || ""; r.nameEl.textContent = x.name || "";
    closeList(r, list);
    clearRowError(r);
    focusEl(r.inputs.qty);
  }
  async function lookupName(r, s) {
    if (!M().symRe.test(s)) return;
    const us = S.mk === "us";
    try {
      const res = await getJSON(apiUrl(M().search, { q: us ? s : baseSym(s), limit: 3 }));
      const hit = ((res.data && res.data.results) || []).find((x) => (us ? x.ticker : x.symbol) === s);
      if (hit && r.data.symbol === s) { r.data.name = hit.name || ""; r.nameEl.textContent = hit.name || ""; }
      else if (!hit && r.data.symbol === s) r.nameEl.textContent = us ? "Not in the US list here: check the ticker." : "Not in the NSE list here: check the symbol.";
    } catch (e) { /* offline: the server checks on save */ }
  }

  // US portfolios are typed in for now: the importer reads Indian broker files and resolves NSE symbols (§11)
  function usImportNote() {
    return h("div", { class: "ho-import" },
      h("h3", { class: "ho-h3", text: "Uploading a broker file" }),
      h("p", { class: "ho-hint" }, icon("info"), h("span", { text: "Uploading a holdings file works for India (NSE) portfolios. For US stocks, type each ticker, the quantity and the average price in US dollars; the list suggests tickers as you type." })));
  }

  // ------------------------------------------------------------------ import: upload or paste a broker file (§4)
  function importCard() {
    const fileErr = h("p", { class: "field__error", id: "ho-file-error", role: "alert" });
    const fileIn = h("input", { id: "ho-file", type: "file", accept: ".xlsx,.csv,.tsv,.txt", class: "ho-file__input", "aria-describedby": "ho-file-hint ho-file-error",
      onchange: (e) => readFile(e.target.files && e.target.files[0], e.target) });
    const ta = h("textarea", { id: "ho-paste", rows: "4", spellcheck: "false", placeholder: "Symbol\tQty\tAvg price\nRELIANCE\t40\t1,287.50", "aria-describedby": "ho-paste-hint" });
    return h("div", { class: "ho-import" },
      h("h3", { class: "ho-h3", text: "Upload or paste your broker's holdings file" }),
      h("div", { class: "ho-import__pick" },
        h("label", { class: "btn btn--accent ho-file", for: "ho-file" }, icon("order"), h("span", { text: "Choose a file" })), fileIn,
        h("span", { class: "ho-file__name", id: "ho-file-name", text: ED.imp && ED.imp.filename ? ED.imp.filename : "XLSX, CSV, TSV or TXT, up to 2 MB" })),
      h("p", { class: "field__hint", id: "ho-file-hint", text: "The file is read for the stock, quantity, average price and buying date, then discarded; nothing else in it is kept." }),
      fileErr,
      h("div", { class: "field ho-paste" },
        h("label", { class: "field__label", for: "ho-paste", text: "Or paste rows copied from Excel or your broker's page" }),
        ta,
        h("p", { class: "field__hint", id: "ho-paste-hint", text: "Include the header row (Symbol, Qty, Avg price…)." }),
        h("button", { type: "button", class: "btn btn--sm", onclick: () => {
          const t = ta.value;
          if (!t.trim()) { focusEl(ta); return; }
          ED.imp = { text: t, filename: null, b64: null, mapping: {}, preview: null, picks: {} };
          postImport();
        } }, h("span", { text: "Read the pasted rows" }))),
      h("details", { class: "ho-where" },
        h("summary", null, h("span", { text: "Where to download your holdings" })),
        h("ul", null, BROKERS.map((b) => h("li", null, h("b", { text: b[0] + ": " }), b[1])))),
      h("div", { class: "ho-preview", id: "ho-preview", "aria-live": "polite" }));
  }
  function readFile(file, input) {
    const err = $("#ho-file-error");
    if (!file) return;
    err.textContent = "";
    if (file.size > MAX_FILE) { err.textContent = "The file is over 2 MB. Download only the equity holdings, or save it as .csv."; input.value = ""; return; }
    if (/\.(xls|pdf|ods)$/i.test(file.name)) { err.textContent = "This kind of file cannot be read: save it as .xlsx or .csv."; input.value = ""; return; }
    const fr = new FileReader();
    fr.onerror = () => { err.textContent = "The file could not be read by the browser."; };
    fr.onload = () => {
      const s = String(fr.result || "");
      const i = s.indexOf(",");
      ED.imp = { filename: file.name, b64: i >= 0 ? s.slice(i + 1) : "", text: null, mapping: {}, preview: null, picks: {} };
      const nm = $("#ho-file-name"); if (nm) nm.textContent = file.name;
      input.value = "";                                 // choosing the same file again reads it again
      postImport();
    };
    fr.readAsDataURL(file);
  }
  async function postImport() {
    const imp = ED.imp;
    if (!imp) return;
    const box = $("#ho-preview");
    if (box) box.replaceChildren(h("div", { class: "ho-preview__busy", "aria-busy": "true" }, h("span", { class: "loader loader--sm", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), h("span", { text: "Reading the file…" })));
    const body = imp.text != null ? { text: imp.text } : { filename: imp.filename, content_b64: imp.b64 };
    if (Object.keys(imp.mapping).length) body.mapping = imp.mapping;
    const seq = imp.seq = (imp.seq || 0) + 1;
    const r = await send("POST", "/api/holdings/import", body);
    if (ED == null || ED.imp !== imp || imp.seq !== seq) return;
    if (r.ok) { imp.preview = r.data; imp.picks = {}; imp.error = null; }
    else { imp.preview = null; imp.error = errText(r); }
    renderPreview();
  }
  const MEANING_WORD = { symbol: "Stock symbol", isin: "ISIN", name: "Company name", qty: "Quantity", avg_price: "Average buy price", buy_value: "Buy value", buy_date: "Buy date" };
  function renderPreview() {
    const box = ED && ED.el ? ED.el.querySelector("#ho-preview") : null;
    const imp = ED && ED.imp;
    if (!box || !imp) return;
    if (imp.error) { box.replaceChildren(h("div", { class: "banner banner--error", role: "alert" }, icon("x"), h("div", null, h("span", { text: imp.error })))); return; }
    const p = imp.preview;
    if (!p) { box.replaceChildren(); return; }
    const kids = [];
    if (p.privacy) kids.push(h("p", { class: "ho-privacy" }, icon("shield"), h("span", { text: p.privacy })));
    if (!p.ok) kids.push(h("div", { class: "banner banner--error", role: "alert" }, icon("x"), h("div", null, h("span", { text: p.error || "No holdings table was found in this file." }))));
    kids.push(columnsBox(p));
    if (p.ok) {
      const c = p.counts || {};
      kids.push(h("p", { class: "ho-counts" },
        h("b", { text: plural(c.rows || 0, "row") + " read" + (p.sheet ? " from the sheet “" + p.sheet + "”" : "") + ": " }),
        [c.ok + " ok", c.review ? c.review + " to review" : null, c.skipped ? c.skipped + " skipped" : null, c.skipped_blank ? c.skipped_blank + " blank or total rows left out" : null, c.merged ? c.merged + " merged" : null].filter(Boolean).join(", ") + "."));
      if ((p.warnings || []).length) kids.push(h("ul", { class: "ho-warns" }, p.warnings.map((w) => h("li", null, icon("alert"), h("span", { text: w })))));
      kids.push(previewTable(p));
      kids.push(useBox(p));
    }
    box.replaceChildren.apply(box, kids);
  }
  function columnsBox(p) {
    const headers = p.headers || [];
    const cols = p.columns || {};
    return h("fieldset", { class: "ho-cols" },
      h("legend", { class: "ho-h3", text: "Columns used" }),
      h("p", { class: "hm-sub", text: headers.length ? "Fix a column the reader picked wrongly; the file is read again." : "No header row was found in this file." }),
      headers.length ? h("div", { class: "ho-cols__grid" }, MEANINGS.map((m) => {
        const cur = cols[m[0]];
        const multi = Array.isArray(cur) && cur.length > 1;
        const curOne = Array.isArray(cur) ? (cur.length === 1 ? cur[0] : null) : cur;
        const id = "ho-col-" + m[0];
        const sel = h("select", { id: id, onchange: (e) => {
          const v = e.target.value;
          if (v === "__multi__") delete ED.imp.mapping[m[0]]; else ED.imp.mapping[m[0]] = v === "" ? null : v;
          postImport();
        } },
          h("option", { value: "", selected: !cur || (Array.isArray(cur) && !cur.length) ? true : null, text: "— none —" }),
          multi ? h("option", { value: "__multi__", selected: true, text: cur.join(" + ") + " (added up)" }) : null,
          headers.map((hd) => h("option", { value: hd, selected: curOne === hd ? true : null, text: hd })));
        return h("div", { class: "ho-col" }, h("label", { class: "field__label", for: id, text: m[1] }), h("div", { class: "input input--select ho-input" }, sel));
      })) : null);
  }
  function statusChip(st) {
    if (st === "ok") return h("span", { class: "badge ho-st ho-st--ok" }, icon("check"), "ok");
    if (st === "review") return h("span", { class: "badge badge--warn ho-st" }, icon("alert"), "review");
    return h("span", { class: "badge ho-st ho-st--skip" }, icon("minus"), "skipped");
  }
  function pickOf(i, row) {
    const imp = ED.imp;
    if (!imp.picks[i]) imp.picks[i] = { symbol: row.candidates && row.candidates.length ? "" : (row.symbol || ""), keep: false,
      qty: ok(row.qty) ? String(row.qty) : "", avg: ok(row.avg_price) ? String(row.avg_price) : "", date: row.buy_date || null };
    return imp.picks[i];
  }
  function reviewResolved(i, row) {
    const pk = pickOf(i, row);
    const symOk = row.candidates && row.candidates.length ? SYMBOL_RE.test(pk.symbol) : (SYMBOL_RE.test(pk.symbol) && pk.keep);
    return symOk && parseQty(pk.qty).value && parsePrice(pk.avg).value;
  }
  function previewTable(p) {
    const rows = p.rows || [];
    const shown = rows.slice(0, 300);
    return h("div", { class: "ho-ptbl-wrap" },
      h("table", { class: "ho-ptbl" },
        h("caption", { class: "sr-only", text: "Rows read from the file" }),
        h("thead", null, h("tr", null, ["Line", "Status", "Stock", "Qty", "Avg price"].map((t) => h("th", { scope: "col", text: t })))),
        h("tbody", null, shown.map((row, i) => {
          const src = row.source || {};
          const from = [src.symbol, src.isin, src.name].filter(Boolean).join(" · ");
          if (row.status === "review") {
            const pk = pickOf(i, row);
            const upd = () => { const u = $("#ho-use"); if (u) u.replaceWith(useBox(p)); };
            let stockCell;
            if (row.candidates && row.candidates.length) {
              stockCell = h("div", { class: "input input--select ho-input ho-input--sm" }, h("select", { "aria-label": "Pick the stock for line " + row.line + (from ? " (" + from + ")" : ""), onchange: (e) => { pk.symbol = e.target.value; upd(); } },
                h("option", { value: "", text: "Pick the stock…" }),
                row.candidates.map((c) => h("option", { value: c.symbol, selected: pk.symbol === c.symbol ? true : null, text: baseSym(c.symbol) + " · " + (c.name || "") }))));
            } else {
              stockCell = h("label", { class: "check ho-keep" }, h("input", { type: "checkbox", checked: pk.keep ? true : null, onchange: (e) => { pk.keep = e.target.checked; upd(); } }),
                h("span", { class: "check__box", "aria-hidden": "true" }), h("span", { class: "check__label", text: "Keep " + (row.symbol ? baseSym(row.symbol) : from) }));
            }
            const numIn = (key, label, ph) => h("div", { class: "input ho-input ho-input--sm" }, h("input", { type: "text", inputmode: key === "qty" ? "numeric" : "decimal", value: pk[key], placeholder: ph,
              "aria-label": label + " for line " + row.line, oninput: (e) => { pk[key] = e.target.value; upd(); } }));
            return h("tr", { class: "is-review" },
              h("td", { class: "num", "data-l": "Line", text: String(row.line) }), h("td", { "data-l": "Status" }, statusChip("review")),
              h("td", { "data-l": "Stock" }, stockCell, from ? h("span", { class: "ho-ptbl__src", text: "In the file: " + from }) : null,
                row.reason ? h("span", { class: "ho-ptbl__note", text: row.reason }) : null),
              h("td", { "data-l": "Qty" }, ok(row.qty) ? h("span", { class: "num", text: nf(0).format(row.qty) }) : numIn("qty", "Quantity", "e.g. 40")),
              h("td", { "data-l": "Avg price" }, ok(row.avg_price) ? h("span", { class: "num", text: money(row.avg_price) }) : numIn("avg", "Average buy price", "e.g. 1,234.50")));
          }
          return h("tr", { class: row.status === "ok" ? "is-ok" : "is-skipped" },
            h("td", { class: "num", "data-l": "Line", text: String(row.line) }), h("td", { "data-l": "Status" }, statusChip(row.status)),
            h("td", { "data-l": "Stock" }, row.symbol ? h("b", { text: baseSym(row.symbol) }) : h("span", { text: from || "—" }), row.name ? h("span", { class: "ho-ptbl__src", text: row.name }) : null,
              row.reason ? h("span", { class: "ho-ptbl__note", text: row.reason }) : null),
            h("td", { class: "num", "data-l": "Qty", text: ok(row.qty) ? nf(0).format(row.qty) : "—" }),
            h("td", { class: "num", "data-l": "Avg price", text: ok(row.avg_price) ? money(row.avg_price) : "—" }));
        }))),
      rows.length > shown.length ? h("p", { class: "hm-sub", text: "The first " + shown.length + " of " + rows.length + " rows are shown." }) : null);
  }
  function chosenFromPreview(p) {
    const out = (p.holdings || []).map((x) => ({ symbol: x.symbol, qty: x.qty, avg_price: x.avg_price, buy_date: x.buy_date || null, name: "" }));
    (p.rows || []).slice(0, 300).forEach((row, i) => {
      if (row.status !== "review" || !reviewResolved(i, row)) return;
      const pk = pickOf(i, row);
      const c = (row.candidates || []).find((x) => x.symbol === pk.symbol);
      out.push({ symbol: pk.symbol, qty: parseQty(pk.qty).value, avg_price: parsePrice(pk.avg).value, buy_date: pk.date || null, name: c ? c.name : (row.name || "") });
    });
    const names = {};
    (p.rows || []).forEach((row) => { if (row.symbol && row.name) names[row.symbol] = row.name; });
    out.forEach((x) => { if (!x.name) x.name = names[x.symbol] || ""; });
    return out;
  }
  function useBox(p) {
    const chosen = chosenFromPreview(p);
    const n = chosen.length;
    const filled = ED.rows.filter((r) => rowHasData(r.data)).length;
    const pending = (p.rows || []).filter((row, i) => row.status === "review" && i < 300 && !reviewResolved(i, row)).length;
    const fill = (replace) => {
      if (replace) { ED.rows.forEach((r) => r.el && r.el.remove()); ED.rows = []; }
      else { ED.rows.filter((r) => !rowHasData(r.data)).forEach((r) => { r.el.remove(); }); ED.rows = ED.rows.filter((r) => rowHasData(r.data)); }
      chosen.slice(0, MAX_ROWS - ED.rows.length).forEach((x) => addRow(rowFrom(x), false));
      if (!ED.rows.length) addRow(blankRow(), false);
      announce(plural(n, "holding") + " put in the table. Check them, then save.");
      const t = $(".ho-manual"); if (t) t.scrollIntoView({ block: "start", behavior: "smooth" });
      focusEl(ED.rows[0] && ED.rows[0].inputs.symbol);
    };
    return h("div", { class: "ho-use", id: "ho-use" },
      pending ? h("p", { class: "hm-sub", text: plural(pending, "row") + " to review still need a stock, a quantity or a price before they can be used." }) : null,
      !n ? h("p", { class: "muted", text: "No usable rows yet." })
        : filled ? h("div", { class: "ho-use__btns" },
          h("button", { type: "button", class: "btn btn--accent", onclick: () => fill(true) }, h("span", { text: "Use these " + n + " holdings (replace the table)" })),
          h("button", { type: "button", class: "btn", onclick: () => fill(false) }, h("span", { text: "Add them to the " + plural(filled, "row") + " already there" })))
        : h("button", { type: "button", class: "btn btn--accent", onclick: () => fill(true) }, h("span", { text: "Use these " + plural(n, "holding") })));
  }
  function rowHasData(d) { return !!(String(d.symbol || "").trim() || String(d.qty || "").trim() || String(d.avg || "").trim() || String(d.date || "").trim()); }

  // ------------------------------------------------------------------ save
  function collect() {
    const out = [], map = [];
    let firstBad = null;
    const today = todayIST();
    ED.rows.forEach((r) => {
      const d = r.data;
      clearRowError(r);
      if (!rowHasData(d)) return;
      const errs = [];
      let bad = null;
      const sym = normSym(d.symbol);
      if (!sym) { errs.push("Choose a stock."); bad = bad || r.inputs.symbol; }
      else if (!M().symRe.test(sym)) { errs.push("Pick a stock from the list (" + (S.mk === "us" ? "a US ticker such as AAPL" : "an NSE symbol such as RELIANCE.NS") + ")."); bad = bad || r.inputs.symbol; }
      const q = parseQty(d.qty);
      if (q.empty) { errs.push("Type the quantity."); bad = bad || r.inputs.qty; } else if (q.error) { errs.push(q.error); bad = bad || r.inputs.qty; }
      const pr = parsePrice(d.avg);
      if (pr.empty) { errs.push("Type the average buy price."); bad = bad || r.inputs.avg; } else if (pr.error) { errs.push(pr.error); bad = bad || r.inputs.avg; }
      const dt = String(d.date || "").trim();
      if (dt && (!/^\d{4}-\d{2}-\d{2}$/.test(dt) || dt < "1990-01-01" || dt > today)) { errs.push("A buying date from 1990 to today, or leave it empty."); bad = bad || r.inputs.date; }
      if (errs.length) { showRowError(r, errs.join(" ")); firstBad = firstBad || bad; return; }
      r.inputs.symbol.value = sym; d.symbol = sym;
      out.push({ symbol: sym, qty: q.value, avg_price: pr.value, buy_date: dt || null });
      map.push(r);
    });
    return { holdings: out, map: map, firstBad: firstBad };
  }
  function showRowError(r, text) { r.errEl.textContent = text; r.el.classList.add("is-invalid"); }
  async function save() {
    if (!ED || ED.saving) return;
    setFormError("");
    const c = collect();
    if (c.firstBad) { setFormError("Fix the rows marked below."); focusEl(c.firstBad); return; }
    if (!c.holdings.length) { setFormError("Add at least one holding."); focusEl(ED.rows[0] && ED.rows[0].inputs.symbol); return; }
    if (c.holdings.length > MAX_ROWS) { setFormError("Up to " + MAX_ROWS + " stocks in one portfolio."); return; }
    const btn = $("#ho-save");
    ED.saving = true;
    if (btn) { btn.setAttribute("aria-busy", "true"); btn.disabled = true; }
    let r;
    const isNew = ED.isNew;
    const id = S.id;
    if (isNew) r = await send("POST", M().api, { holdings: c.holdings });
    else r = await send("PUT", M().api + "/" + id, { holdings: c.holdings, version: ED.version }, keyFor(id));
    if (ED) ED.saving = false;
    if (btn) { btn.removeAttribute("aria-busy"); btn.disabled = false; }
    if (r.ok) {
      const p = r.data.portfolio;
      const merged = r.data.merged || 0;
      if (isNew) {
        saveKey(p.id, r.data.edit_key);
        S.created = { id: p.id, url: location.origin + "/" + r.data.edit_path };
        S.notice = merged ? plural(merged, "duplicate row") + " merged into one holding each." : null;
        ED = null;
        S.doc = null;
        announce("Portfolio saved as " + p.alias + ". Keep the edit link shown at the top.");
        setHash(M().hash + p.id);
      } else {
        S.editing = false; ED = null;
        S.notice = "Saved" + (merged ? ": " + plural(merged, "duplicate row") + " merged." : ".");
        announce("Changes saved.");
        S.doc = Object.assign({}, S.doc, { portfolio: p });
        loadPortfolio(id, false);
      }
      return;
    }
    if (r.status === 409) {
      setFormError("");
      const e = $("#ho-ed-error");
      if (e) e.replaceChildren(h("span", { text: "This portfolio was changed elsewhere (in another tab or on another device) since you opened it. Reload it to see the latest version; your edits here are not saved. " }),
        h("button", { type: "button", class: "linkbtn", onclick: () => { S.editing = false; ED = null; loadPortfolio(id, false); } }, "Reload the portfolio"));
      return;
    }
    if (r.status === 403 && !isNew) {
      setFormError("The edit key kept on this browser is not accepted for this portfolio. Open your edit link again, or use “I have the edit key”.");
      return;
    }
    const field = r.data && r.data.field;
    const m = field ? /^holdings\[(\d+)\]\.(\w+)$/.exec(field) : null;
    if (m && c.map[Number(m[1])]) {
      const row = c.map[Number(m[1])];
      showRowError(row, errText(r));
      setFormError("Fix the row marked below.");
      focusEl(row.inputs[{ symbol: "symbol", qty: "qty", avg_price: "avg", buy_date: "date" }[m[2]] || "symbol"]);
      return;
    }
    setFormError(errText(r, r.status === 429 ? "Too many new portfolios right now; try again later." : null));
  }

  // ------------------------------------------------------------------ routes
  function show(changed, arg) {
    S.built = true;
    let raw = String(arg || "");
    const mk = raw.indexOf("us:") === 0 ? "us" : "nse";
    if (mk === "us") raw = raw.slice(3);
    if (S.mk !== mk) { S.doc = null; S.editing = false; S.keyForm = false; ED = null; S.targets = null; S.targetsFor = null; S.id = null; }
    S.mk = mk;
    if (raw === "new") { S.req++; showNew(); focusTitle(); return; }
    const parts = raw.split("|");
    const id = ID_RE.test(parts[0]) ? parts[0] : null;
    if (!id) {
      clearTimer();
      S.id = null; S.editing = false; S.keyForm = false; S.notice = null; S.created = null;
      loadList();
      focusTitle();
      return;
    }
    const key = parts[1] && KEY_RE.test(parts[1]) ? parts[1] : null;
    if (key) {
      saveKey(id, key);
      setHash(M().hash + id, true);                     // the key leaves the address bar and the history entry
      S.notice = "Edit key kept on this browser. You can edit this portfolio.";
      verifyQuietly(id, key);
    }
    const same = S.mode === "portfolio" && S.id === id && S.doc;
    if (!same) {
      if (S.id !== id) { S.editing = false; S.keyForm = false; ED = null; if (!key && !(S.created && S.created.id === id)) S.notice = null; }
      S.mode = "portfolio"; S.id = id;
      if (S.created && S.created.id !== id) S.created = null;
      loadPortfolio(id, false).then(() => {
        const c = S.created && S.created.id === id ? $("#ho-created-title") : null;
        if (c) focusEl(c); else focusTitle();
      });
    } else {
      if (key) renderPortfolio();
      // back from the analysis of a holding: refresh when the prices are older than the refresh interval
      const v = S.doc.view;
      const every = v && ok(v.refresh_s) && v.refresh_s > 0 ? v.refresh_s : 900;
      if (A.nowMs() - S.loadedAt >= every * 1000) loadPortfolio(id, true); else schedule();
      if (changed) focusTitle();
    }
  }
  async function verifyQuietly(id, key) {
    const r = await send("POST", M().api + "/" + id + "/verify", undefined, key);
    if (r.ok && r.data.ok === false) {
      dropKey(id);
      S.notice = "The edit link's key does not match this portfolio, so editing stays off. Check that you copied the whole link.";
      if (S.mode === "portfolio" && S.id === id && S.doc) renderPortfolio();
    }
  }
  window.addEventListener("hashchange", () => { if (!/^#holdings\//.test(location.hash) || routeId() !== S.id) clearTimer(); });
  document.addEventListener("visibilitychange", () => {
    if (S.mode !== "portfolio" || routeId() !== S.id) return;
    if (document.visibilityState !== "visible") { clearTimer(); refreshState(); return; }
    const v = S.doc && S.doc.view;
    if (v && ok(v.refresh_s) && v.refresh_s > 0 && A.nowMs() - S.loadedAt >= v.refresh_s * 1000) loadPortfolio(S.id, true);
    else schedule();
  });

  window.NSEHoldings = { show: show, parseQty: parseQty, parsePrice: parsePrice, normSym: normSym };
})();
