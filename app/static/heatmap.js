/* "Heat map" tab (docs/design/heatmap.md §9). Plain ES2020, no build step. Uses window.NSEApp (app.js).
   India (NSE, GET /api/heatmap) | US (NYSE / Nasdaq, GET /api/us-heatmap; US only: dollars, ET). One tile per stock,
   sized by market cap (or equal), coloured by its move, the move against the index, or the move against the
   stock's own typical move; grouped by sector. Beside it: breadth, what moved the map, lists, the sector table
   with rotation, and how to read it. Honesty: colours show the past, never a forecast; nothing here changes a
   probability (the odds are on the Analyze tab). Everything from the API is inserted as text. */
(function () {
  "use strict";

  const A = window.NSEApp;
  const root = document.getElementById("heatmap-tab");
  if (!A || !root) return;
  const { h, icon, inr, nf, ok, dayLabel, getJSON, apiUrl, announce, baseSym, plural, showTip, hideTip } = A;
  const Money = window.NSEMoney;
  const $ = (s, r) => (r || document).querySelector(s);

  const DISCLAIMER = { in: "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Probabilities are simulations from past prices, not promises.",
    us: "Educational tool, not investment advice. Not a SEC- or FINRA-registered adviser. Data is delayed and unofficial. Probabilities are simulations from past prices, not promises." };
  const MARKETS = {
    in: { label: "India", sub: "(NSE)", api: "/api/heatmap", universes: [["nifty50", "NIFTY 50"], ["nifty100", "NIFTY 100"], ["nifty200", "NIFTY 200"], ["nifty500", "NIFTY 500"]],
      bench: "NIFTY 50", first: "The first map of the day downloads NSE's daily files (about 20 seconds); later maps come from the cache." },
    us: { label: "US", sub: "(NYSE / Nasdaq)", api: "/api/us-heatmap", universes: [["sp100", "S&P 100"], ["us500", "US top 500"]],
      bench: "SPY", first: "The first S&P 100 map of the day downloads about 115 daily charts (up to a minute and a half); later maps come from the cache." },
  };
  const PERIODS = [["1d", "1D"], ["1w", "1W"], ["1m", "1M"], ["3m", "3M"], ["6m", "6M"], ["ytd", "YTD"], ["1y", "1Y"]];
  const COLOURS = [["move", "Move"], ["bench", "vs index"], ["sigma", "vs usual move"]];
  const SIZES = [["cap", "Market cap"], ["equal", "Equal"]];
  const PALETTES = [["rg", "Red / green"], ["cb", "Blue / orange"]];
  const BINS = ["n3", "n2", "n1", "z", "p1", "p2", "p3"];
  const QUAD = { leading: ["Leading", "Ahead of the benchmark over 1 month and over 1 week"],
    weakening: ["Weakening", "Ahead over 1 month, behind over the last week"],
    lagging: ["Lagging", "Behind the benchmark over 1 month and over 1 week"],
    improving: ["Improving", "Behind over 1 month, ahead over the last week"] };
  const STORE = "nse.heatmap.v1";

  const S = { built: false, mkt: "in", sel: { in: { universe: "nifty50", period: "1d" }, us: { universe: "sp100", period: "1d" } },
    color: "move", size: "cap", palette: "rg", view: "map", zoom: null, drill: null, doc: null, err: null, req: 0, loading: false,
    picked: null, sort: { key: "change_pct", dir: -1 }, ro: null, lastW: 0 };

  // ------------------------------------------------------------------ prefs (per viewer, optional)
  function loadPrefs() {
    try {
      const p = JSON.parse(window.localStorage.getItem(STORE) || "null");
      if (!p) return;
      if (p.sel && p.sel.in && MARKETS.in.universes.some((u) => u[0] === p.sel.in.universe)) S.sel.in = p.sel.in;
      if (p.sel && p.sel.us && MARKETS.us.universes.some((u) => u[0] === p.sel.us.universe)) S.sel.us = p.sel.us;
      if (COLOURS.some((c) => c[0] === p.color)) S.color = p.color;
      if (SIZES.some((c) => c[0] === p.size)) S.size = p.size;
      if (PALETTES.some((c) => c[0] === p.palette)) S.palette = p.palette;
    } catch (e) { /* private window or blocked storage: defaults */ }
  }
  function savePrefs() {
    try { window.localStorage.setItem(STORE, JSON.stringify({ sel: S.sel, color: S.color, size: S.size, palette: S.palette })); } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------------ formatting
  const isUS = () => S.mkt === "us";
  function signed(x, dec, unit) {
    if (!ok(x)) return "—";
    const d = dec == null ? 1 : dec;
    const v = Math.abs(x) < Math.pow(10, -d) / 2 ? 0 : x;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + nf(d).format(Math.abs(v)) + (unit == null ? "%" : unit);
  }
  function price(x) {
    if (!ok(x)) return "—";
    return isUS() ? (Money && Money.usd ? Money.usd(x) : "$" + x.toFixed(2)) : inr(x);
  }
  function capText(x) {
    if (!ok(x)) return "—";
    return isUS() ? "$" + nfUS(x >= 100 ? 0 : 1).format(x) + "B" : "₹" + nf(0).format(x) + " cr";
  }
  const nfUSc = {};
  function nfUS(dec) { const k = String(dec); if (!nfUSc[k]) nfUSc[k] = new Intl.NumberFormat("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec }); return nfUSc[k]; }
  function symText(s) { return isUS() ? s : baseSym(s); }
  function periodWord(doc) { return (doc && doc.period_label) || ""; }
  function benchName(doc) { return (doc && doc.breadth && doc.breadth.bench_name) || (doc && doc.bench && doc.bench.name) || MARKETS[S.mkt].bench; }

  // the value a tile is coloured by, its unit and the colour scale
  function metric(r, doc) {
    if (S.color === "bench") return r.vs_bench_pp;
    if (S.color === "sigma") return r.move_sigmas;
    return r.change_pct;
  }
  function scaleOf(doc) { return S.color === "sigma" ? 3 : (doc.scale_pct || 3); }
  function metricText(v) { return S.color === "sigma" ? signed(v, 1, "σ") : S.color === "bench" ? signed(v, 1, " pt") : signed(v, 1); }
  function binOf(v, s) {
    if (!ok(v)) return null;
    const a = Math.abs(v);
    const k = a < s / 10 ? 0 : a < s / 2 ? 1 : a < s ? 2 : 3;
    return BINS[3 + (v < 0 ? -k : k)];
  }
  function legendLabels(s, unit) {
    const f = (x) => nf(x < 1 && x > 0 ? 1 : x % 1 ? 1 : 0).format(x) + unit;
    return ["≤ −" + f(s), "−" + f(s / 2) + " to −" + f(s), "−" + f(s / 10) + " to −" + f(s / 2), "within ±" + f(s / 10),
      "+" + f(s / 10) + " to +" + f(s / 2), "+" + f(s / 2) + " to +" + f(s), "≥ +" + f(s)];
  }

  // ------------------------------------------------------------------ squarified treemap (Bruls, Huizing, van Wijk 2000)
  function worst(row, side) {
    let s = 0, mx = 0, mn = Infinity;
    for (const r of row) { s += r.a; if (r.a > mx) mx = r.a; if (r.a < mn) mn = r.a; }
    const s2 = s * s, w2 = side * side;
    return Math.max((w2 * mx) / s2, s2 / (w2 * mn));
  }
  function squarify(items, x, y, w, hh) {
    const total = items.reduce((a, b) => a + b.v, 0);
    const out = [];
    if (!total || w <= 0 || hh <= 0) return out;
    const nodes = items.map((it) => ({ it: it, a: (it.v / total) * w * hh }));
    let i = 0;
    while (i < nodes.length) {
      const side = Math.min(w, hh);
      const row = [nodes[i++]];
      while (i < nodes.length && worst(row.concat([nodes[i]]), side) <= worst(row, side)) row.push(nodes[i++]);
      const s = row.reduce((a, b) => a + b.a, 0);
      if (w >= hh) {
        const cw = s / hh;
        let yy = y;
        for (const r of row) { const rh = r.a / cw; out.push({ it: r.it, x: x, y: yy, w: cw, h: rh }); yy += rh; }
        x += cw; w -= cw;
      } else {
        const rh = s / w;
        let xx = x;
        for (const r of row) { const rw = r.a / rh; out.push({ it: r.it, x: xx, y: y, w: rw, h: rh }); xx += rw; }
        y += rh; hh -= rh;
      }
    }
    return out;
  }

  // ------------------------------------------------------------------ shell
  function build() {
    if (S.built) return;
    S.built = true;
    loadPrefs();
    root.replaceChildren(
      h("section", { class: "card hm-head", "aria-labelledby": "hm-title" },
        h("div", { class: "hm-head__text" },
          h("h1", { class: "hm-head__title", id: "hm-title", tabindex: "-1", text: "Heat map" }),
          h("p", { class: "hm-head__lede", text: "Every stock of an index as one tile: the bigger the company, the bigger the tile; the colour is how far it moved. Start with breadth and the sector table, then look for strong stocks in strong sectors and open them in Analyze for the odds." })),
        h("div", { class: "toggle hm-market", id: "hm-market", role: "group", "aria-label": "Market" },
          ["in", "us"].map((k) => h("button", { type: "button", "data-mkt": k, "aria-pressed": String(S.mkt === k), onclick: () => setMarket(k, true) },
            MARKETS[k].label + " ", h("span", { class: "hm-market__x", text: MARKETS[k].sub }))))),
      h("section", { class: "card hm-controls", "aria-label": "Heat map settings" },
        control("Index", "hm-universe"), control("Period", "hm-period"), control("Colour by", "hm-color"), control("Tile size", "hm-size"),
        control("Colours", "hm-palette"),
        h("div", { class: "hm-controls__end" },
          h("span", { class: "hm-asof", id: "hm-asof" }),
          h("button", { type: "button", class: "btn btn--ghost btn--sm", id: "hm-refresh", onclick: () => load(true) }, icon("retry"), h("span", { text: "Refresh" })))),
      h("div", { class: "hm-body", id: "hm-body", tabindex: "-1" }, loadingCard()));
    renderControls();
    if (window.ResizeObserver) {
      S.ro = new ResizeObserver(() => {
        const box = $("#hm-map");
        if (box && Math.abs(box.clientWidth - S.lastW) > 4) drawMap();
      });
    }
  }
  function control(label, id) {
    return h("div", { class: "hm-ctl" }, h("span", { class: "hm-ctl__label", id: id + "-l", text: label }),
      h("div", { class: "toggle", id: id, role: "group", "aria-labelledby": id + "-l" }));
  }
  function toggleButtons(id, items, current, onPick, disabled) {
    const box = $("#" + id);
    if (!box) return;
    box.replaceChildren.apply(box, items.map((it) => {
      const off = disabled && disabled(it[0]);
      return h("button", { type: "button", "aria-pressed": String(it[0] === current), disabled: off || null,
        title: off ? off : null, onclick: () => { if (it[0] !== current) onPick(it[0]); } }, it[1]);
    }));
  }
  function periodsFor(universe) {
    if (S.drill) return PERIODS.map((p) => p[0]);
    const d = S.doc;
    const u = d && d.market === S.mkt && (d.universes || []).find((x) => x.key === universe);
    if (u) return u.periods;
    return S.mkt === "us" && universe === "us500" ? ["1d"] : PERIODS.map((p) => p[0]);
  }
  function renderControls() {
    const sel = S.sel[S.mkt];
    $$("#hm-market button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mkt === S.mkt)));
    toggleButtons("hm-universe", MARKETS[S.mkt].universes, S.drill ? null : sel.universe, (u) => {
      sel.universe = u;
      S.drill = null; syncHash();
      if (periodsFor(u).indexOf(sel.period) < 0) sel.period = "1d";
      S.zoom = null; S.picked = null; savePrefs(); renderControls(); load(false);
    });
    const allowed = periodsFor(sel.universe);
    toggleButtons("hm-period", PERIODS, sel.period, (p) => { sel.period = p; S.picked = null; savePrefs(); renderControls(); load(false); },
      (p) => allowed.indexOf(p) < 0 ? "This list has the 1-day map only (one request for 500 stocks); pick the S&P 100 for longer periods." : null);
    toggleButtons("hm-color", COLOURS, S.color, (c) => { S.color = c; savePrefs(); renderControls(); redraw(); },
      (c) => c === "sigma" && S.doc && !S.doc.rows.some((r) => ok(r.move_sigmas)) ? "No typical-move numbers for this list (no daily bars)." : null);
    const sizes = S.doc && S.doc.size_key === "index_weight_pct" ? [["cap", "Index weight"], ["equal", "Equal"]] : SIZES;
    toggleButtons("hm-size", sizes, S.size, (z) => { S.size = z; savePrefs(); renderControls(); drawMap(); });
    toggleButtons("hm-palette", PALETTES, S.palette, (p) => { S.palette = p; savePrefs(); renderControls(); root.dataset.palette = p; });
    root.dataset.palette = S.palette;
  }
  function $$(s, r) { return Array.from((r || document).querySelectorAll(s)); }
  function loadingCard(text) {
    return h("section", { class: "card hm-loading", "aria-busy": "true" },
      h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")),
      h("div", null, h("p", { text: text || "Building the map…" }), h("p", { class: "muted", text: MARKETS[S.mkt].first })));
  }

  // ------------------------------------------------------------------ data
  async function load(force) {
    const req = ++S.req;
    const sel = S.sel[S.mkt];
    S.loading = true;
    const body = $("#hm-body");
    const drillKey = S.drill ? S.drill.name : null;
    const docKey = S.doc && S.doc.drill ? S.doc.drill.index : null;
    if (body && (!S.doc || force || S.doc.market !== S.mkt || docKey !== drillKey || (!drillKey && S.doc.universe !== sel.universe) || S.doc.period !== sel.period)) {
      body.setAttribute("aria-busy", "true");
      if (!S.doc || S.doc.market !== S.mkt) body.replaceChildren(loadingCard());
      else body.classList.add("is-stale");
    }
    try {
      const q = S.drill ? { sector: S.drill.name, period: sel.period } : { universe: sel.universe, period: sel.period };
      const { res, data } = await getJSON(apiUrl(MARKETS[S.mkt].api, q));
      if (req !== S.req) return;
      if (!res.ok || !data) throw Object.assign(new Error((data && data.error) || "The server answered HTTP " + res.status + "."), { status: res.status, data: data });
      S.doc = data; S.err = null;
      if (S.picked && !data.rows.some((r) => r.symbol === S.picked)) S.picked = null;
      if (S.zoom && !data.groups.some((g) => g.name === S.zoom)) S.zoom = null;
    } catch (err) {
      if (req !== S.req) return;
      S.err = err;
    }
    S.loading = false;
    if (body) { body.removeAttribute("aria-busy"); body.classList.remove("is-stale"); }
    render();
  }

  // ------------------------------------------------------------------ render
  function render() {
    const body = $("#hm-body");
    if (!body) return;
    renderControls();
    const d = S.doc;
    if (S.err && (!d || d.market !== S.mkt)) {
      const e = S.err;
      body.replaceChildren(h("section", { class: "card state", role: "alert" },
        h("div", { class: "state__icon state__icon--error" }, icon("x")),
        h("h2", { class: "state__title", text: e.status === 503 ? "The heat map module is not available yet" : e.status === 404 ? "No sample for this choice" : "The heat map could not be built" }),
        h("p", { class: "state__text", text: String(e.message || e) }),
        e.data && e.data.samples ? h("p", { class: "state__text", text: "Samples in this mock: " + e.data.samples.join(", ") + "." }) : null,
        h("div", null, h("button", { type: "button", class: "btn", onclick: () => load(true) }, icon("retry"), h("span", { text: "Try again" })))));
      $("#hm-asof").textContent = "";
      return;
    }
    if (!d) return;
    $("#hm-asof").replaceChildren(asOf(d));
    body.replaceChildren(
      d.drill ? drillBanner(d) : null,
      breadthCard(d),
      h("div", { class: "hm-grid" },
        h("section", { class: "card hm-mapcard", "aria-labelledby": "hm-map-title" },
          h("div", { class: "hm-mapcard__head" },
            h("div", null,
              h("h2", { class: "hm-h2", id: "hm-map-title", text: (S.zoom ? S.zoom + " · " : "") + d.universe_label + " · " + periodWord(d) }),
              h("p", { class: "hm-sub", text: subText(d) })),
            h("div", { class: "hm-mapcard__tools" },
              S.zoom ? h("button", { type: "button", class: "btn btn--sm hm-back", onclick: () => { S.zoom = null; redraw(); } }, icon("arrow"), h("span", { text: "All sectors" })) : null,
              h("div", { class: "toggle", role: "group", "aria-label": "Show as" },
                [["map", "Map"], ["table", "Table"]].map((v) => h("button", { type: "button", "aria-pressed": String(S.view === v[0]), onclick: () => { S.view = v[0]; redraw(); } }, v[1]))))),
          S.view === "map" ? h("div", { class: "hm-map", id: "hm-map", role: "group", "aria-label": "Heat map tiles: arrow keys move between stocks, Enter opens one" }) : tableView(d),
          legend(d)),
        h("aside", { class: "hm-side" }, pickedCard(d), listsCard(d))),
      sectorsCard(d),
      guideCard(d),
      footNote(d));
    if (S.view === "map") drawMap();
  }
  // ------------------------------------------------------------------ sector drill-down (heatmap.md §10)
  function backLabel() {
    const u = MARKETS[S.mkt].universes.find((x) => x[0] === S.sel[S.mkt].universe);
    return "Back to " + (u ? u[1] : "the index");
  }
  function drillBanner(d) {
    const x = d.drill;
    const part = x.shown < x.total
      ? "The " + x.shown + " largest of its " + x.total + " stocks by weight, " + nf(0).format(x.shown_weight_pct) + "% of the " + (d.market === "us" ? "fund" : "index") + "."
      : "All " + x.total + " stocks.";
    return h("section", { class: "card hm-drill", "aria-labelledby": "hm-drill-title" },
      h("div", { class: "hm-drill__text" },
        h("span", { class: "eyebrow", text: d.market === "us" ? "Sector fund" : "Sector index" }),
        h("h2", { class: "hm-drill__title", id: "hm-drill-title", tabindex: "-1", text: d.universe_label }),
        h("p", { class: "hm-sub", text: part + " Sized by " + x.weight_basis + "." }),
        h("p", { class: "hm-sub" }, x.approximate ? h("span", { class: "badge badge--warn", text: "Approximate list" }) : null, " Source: " + x.source + ".")),
      h("button", { type: "button", class: "btn hm-back", onclick: () => closeDrill() }, icon("arrow"), h("span", { text: backLabel() })));
  }
  function openDrill(name, label) {
    S.drill = { name: name, label: label };
    S.zoom = null; S.picked = null;
    syncHash();
    renderControls();
    load(false).then(() => {
      const t = $("#hm-drill-title");
      const card = $(".hm-drill");
      if (card) card.scrollIntoView({ block: "start" });
      if (t) { try { t.focus({ preventScroll: true }); } catch (e) { t.focus(); } }
    });
    announce("Opening the " + label + " heat map");
  }
  function closeDrill() {
    S.drill = null; S.zoom = null; S.picked = null;
    syncHash();
    renderControls();
    load(false);
  }
  function syncHash() {
    const want = (S.mkt === "us" ? "#heatmap/us" : "#heatmap") + (S.drill ? "/sector/" + encodeURIComponent(S.drill.name) : "");
    if (location.hash !== want) history.replaceState(null, "", want);
  }

  function redraw() { const y = window.scrollY; render(); window.scrollTo(0, y); }
  function asOf(d) {
    const when = d.live ? "Delayed · live session " + dayLabel(d.as_of) : "Close " + dayLabel(d.as_of);
    return h("span", null, h("b", { text: when }), " · " + (d.providers || []).join(", ") + (d.cached ? " · cached" : "") + (d.mock ? " · sample" : ""));
  }
  function subText(d) {
    const from = d.period === "1d" ? "against the close of " + dayLabel(d.from) : "from the close of " + dayLabel(d.from) + " to " + (d.live ? "now" : dayLabel(d.as_of));
    const size = S.size === "equal" ? "Equal tiles" : "Tile size: " + d.size_basis;
    if (d.drill) return "Moves " + from + ". " + size + ". Compared with " + d.bench.name + " itself.";
    return "Moves " + from + ". " + size + ".";
  }

  // ------------------------------------------------------------------ breadth
  function breadthCard(d) {
    const b = d.breadth || {};
    const total = b.of || 0;
    const seg = (n, cls, label) => n ? h("span", { class: "hm-bar__seg " + cls, style: { "flex-grow": String(n) }, title: label }) : null;
    const stat = (label, value, hint, tone) => h("div", { class: "hm-stat" },
      h("span", { class: "hm-stat__label", text: label }),
      h("span", { class: "hm-stat__value num" + (tone ? " is-" + tone : ""), text: value }),
      hint ? h("span", { class: "hm-stat__hint", text: hint }) : null);
    const toneOf = (x) => !ok(x) ? null : x > 0 ? "up" : x < 0 ? "down" : null;
    return h("section", { class: "card hm-breadth", "aria-labelledby": "hm-breadth-title" },
      h("h2", { class: "hm-h2", id: "hm-breadth-title", text: "Breadth · " + d.universe_label + " · " + periodWord(d) }),
      h("div", { class: "hm-breadth__row" },
        h("div", { class: "hm-adv" },
          h("div", { class: "hm-adv__nums" },
            h("span", { class: "is-up num" }, icon("up"), nf(0).format(b.advances || 0) + " up"),
            h("span", { class: "muted num", text: nf(0).format(b.unchanged || 0) + " flat" }),
            h("span", { class: "is-down num" }, icon("down"), nf(0).format(b.declines || 0) + " down")),
          h("div", { class: "hm-bar", role: "img", "aria-label": (b.advances || 0) + " of " + total + " rose, " + (b.declines || 0) + " fell" },
            seg(b.advances, "is-up", "Up"), seg(b.unchanged, "is-flat", "Unchanged"), seg(b.declines, "is-down", "Down"))),
        stat("Size-weighted", signed(b.cap_weighted_pct, 2), "the map's move", toneOf(b.cap_weighted_pct)),
        stat("Typical stock", signed(b.median_pct, 2), "median move", toneOf(b.median_pct)),
        stat(benchName(d), signed(b.bench_pct, 2), b.bench_name === "this map, size-weighted" ? "no index number live"
          : d.drill ? (d.market === "us" ? "the fund itself" : "the sector index itself")
          : d.market === "in" ? "index (free-float weights)" : "S&P 500 ETF", toneOf(b.bench_pct)),
        ok(b.above_sma20_pct) ? stat("Above 20-day avg", nf(0).format(b.above_sma20_pct) + "%", nf(0).format(b.above_sma20) + " of " + nf(0).format(b.above_sma20_of), b.above_sma20_pct >= 60 ? "up" : b.above_sma20_pct <= 40 ? "down" : null) : null),
      h("ul", { class: "hm-insights" }, (d.insights || []).map((i) => h("li", { class: "hm-insight is-" + i.tone },
        icon(i.tone === "warn" ? "alert" : i.tone === "up" ? "up" : i.tone === "down" ? "down" : "info"), h("span", { text: i.text })))));
  }

  // ------------------------------------------------------------------ the map
  function visibleRows(d) {
    return d.rows.filter((r) => !S.zoom || r.sector === S.zoom);
  }
  function drawMap() {
    const box = $("#hm-map");
    const d = S.doc;
    if (!box || !d) return;
    if (S.ro) { S.ro.disconnect(); S.ro.observe(box); }
    const W = box.clientWidth;
    S.lastW = W;
    const H = Math.round(W < 560 ? Math.max(520, W * 1.35) : Math.min(820, Math.max(440, W * 0.62)));
    box.style.height = H + "px";
    const rows = visibleRows(d);
    const key = d.size_key || "mcap";
    const weight = (r) => S.size === "equal" ? 1 : Math.max(ok(r[key]) ? r[key] : ok(r.mcap) ? r.mcap : 0, 1e-6);
    const groups = {};
    rows.forEach((r) => { (groups[r.sector || "Other"] = groups[r.sector || "Other"] || []).push(r); });
    const gl = Object.keys(groups).map((k) => ({ name: k, rows: groups[k], v: groups[k].reduce((a, r) => a + weight(r), 0) })).sort((a, b) => b.v - a.v);
    const s = scaleOf(d);
    const frag = document.createDocumentFragment();
    const tiles = [];
    const gapG = 3;
    squarify(gl, 0, 0, W, H).forEach((g) => {
      const gx = g.x + gapG / 2, gy = g.y + gapG / 2, gw = g.w - gapG, gh = g.h - gapG;
      if (gw < 2 || gh < 2) return;
      const meta = (d.groups || []).find((x) => x.name === g.it.name) || {};
      const head = gh > 46 && gw > 70 ? 18 : 0;
      const gEl = h("div", { class: "hm-g", style: { left: gx + "px", top: gy + "px", width: gw + "px", height: gh + "px" } });
      if (head) {
        gEl.appendChild(h("button", { type: "button", class: "hm-g__head", tabindex: "-1",
          title: S.zoom ? meta.name : "Show only " + meta.name,
          onclick: () => { S.zoom = S.zoom ? null : g.it.name; S.picked = null; redraw(); } },
          h("span", { class: "hm-g__name", text: g.it.name }),
          h("span", { class: "hm-g__chg num", text: signed(meta.change_pct, 1) + " · " + (meta.advances || 0) + "/" + (meta.count || 0) + " up" })));
      }
      const items = g.it.rows.map((r) => ({ v: weight(r), r: r })).sort((a, b) => b.v - a.v);
      squarify(items, 0, head, gw, gh - head).forEach((t) => {
        const r = t.it.r;
        const v = metric(r, d);
        const bin = binOf(v, s);
        const tw = Math.max(0, t.w - 1), th = Math.max(0, t.h - 1);
        const label = symText(r.symbol);
        const fs = Math.max(9, Math.min(22, Math.sqrt(tw * th) / 4.2, (tw - 6) / (label.length * 0.66 + 0.4)));
        const showSym = tw >= 30 && th >= 16;
        const showVal = tw >= 38 && th >= fs * 2.5;
        const el = h("button", { type: "button", class: "hm-t" + (bin ? " hm-" + bin : " hm-na") + (S.picked === r.symbol ? " is-picked" : ""),
          tabindex: "-1", "data-sym": r.symbol, "aria-label": tileLabel(r, d),
          style: { left: t.x + "px", top: t.y + "px", width: tw + "px", height: th + "px", "font-size": fs.toFixed(1) + "px" },
          onclick: () => pick(r.symbol, true), onpointerenter: (ev) => tileTip(ev.currentTarget, r, d), onpointerleave: hideTip,
          onfocus: (ev) => tileTip(ev.currentTarget, r, d), onblur: hideTip },
          showSym ? h("span", { class: "hm-t__sym", text: label }) : null,
          showVal ? h("span", { class: "hm-t__val num", text: ok(v) ? metricText(v) : "n/a" }) : null);
        gEl.appendChild(el);
        tiles.push(el);
      });
      frag.appendChild(gEl);
    });
    box.replaceChildren(frag);
    const start = tiles.find((t) => t.dataset.sym === S.picked) || tiles[0];
    if (start) start.tabIndex = 0;
    box.onkeydown = (ev) => {
      const i = tiles.indexOf(document.activeElement);
      if (i < 0) return;
      let j = null;
      if (ev.key === "ArrowRight" || ev.key === "ArrowDown") j = Math.min(tiles.length - 1, i + 1);
      else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") j = Math.max(0, i - 1);
      else if (ev.key === "Home") j = 0;
      else if (ev.key === "End") j = tiles.length - 1;
      if (j == null) return;
      ev.preventDefault();
      tiles[i].tabIndex = -1; tiles[j].tabIndex = 0; tiles[j].focus();
    };
  }
  function tileLabel(r, d) {
    const v = r.change_pct;
    const mv = ok(v) ? (v > 0 ? "up " : v < 0 ? "down " : "flat ") + nf(2).format(Math.abs(v)) + "% over " + periodWord(d) : "no move for " + periodWord(d);
    return symText(r.symbol) + ", " + r.name + ", " + r.sector + ", " + mv;
  }
  function tileTip(el, r, d) {
    const parts = [price(r.last) + " · " + signed(r.change_pct, 2) + " over " + periodWord(d)];
    if (ok(r.vs_bench_pp)) parts.push(signed(r.vs_bench_pp, 1, " pt") + " vs " + benchName(d) + ", " + signed(r.vs_group_pp, 1, " pt") + " vs its sector");
    if (ok(r.move_sigmas)) parts.push(nf(1).format(Math.abs(r.move_sigmas)) + "× its usual move for the period");
    if (ok(r.from_high_pct)) parts.push(r.from_high_pct > -0.05 ? "at its 52-week high" : nf(1).format(-r.from_high_pct) + "% below its 52-week high");
    if (ok(r.rvol)) parts.push("volume " + nf(1).format(r.rvol) + "× the 20-day average");
    if (ok(r.weight_pct)) parts.push(nf(1).format(r.weight_pct) + "% of the map's market cap");
    if (r.note) parts.push(r.note);
    showTip(el, symText(r.symbol) + " · " + r.name, " " + parts.join(" · "));
  }
  function legend(d) {
    const s = scaleOf(d);
    const unit = S.color === "sigma" ? "σ" : S.color === "bench" ? " pt" : "%";
    const labels = legendLabels(s, unit);
    const what = S.color === "sigma" ? "Move ÷ the stock's usual move for the period (σ: its 20-day daily swing × √sessions)"
      : S.color === "bench" ? "Move minus " + benchName(d) + "'s move, in percentage points" : "Move over " + periodWord(d);
    return h("div", { class: "hm-legend" },
      h("span", { class: "hm-legend__what", text: what + ". Colour stops at ±" + nf(s % 1 ? 1 : 0).format(s) + unit.trim() + "; the exact number is on the tile and in the table." }),
      h("ul", { class: "hm-legend__keys", "aria-label": "Colour key" }, BINS.map((b, i) => h("li", null, h("span", { class: "hm-sw hm-" + b }), labels[i]))),
      h("span", { class: "hm-legend__na" }, h("span", { class: "hm-sw hm-na" }), "no data"));
  }

  // ------------------------------------------------------------------ table view (the accessible twin of the map)
  const COLS = [["symbol", "Stock"], ["sector", "Sector"], ["last", "Last"], ["change_pct", "Move"], ["vs_bench_pp", "vs index"],
    ["vs_group_pp", "vs sector"], ["move_sigmas", "vs usual"], ["from_high_pct", "From 52-wk high"], ["rvol", "Rel. volume"], ["weight_pct", "Weight"]];
  function tableView(d) {
    const rows = visibleRows(d).slice();
    const k = S.sort.key, dir = S.sort.dir;
    rows.sort((a, b) => {
      const x = a[k], y = b[k];
      if (typeof x === "string" || typeof y === "string") return dir * String(x || "").localeCompare(String(y || ""));
      if (!ok(x) && !ok(y)) return 0; if (!ok(x)) return 1; if (!ok(y)) return -1;
      return dir * (x - y);
    });
    const cell = (r, c) => {
      const v = r[c];
      if (c === "symbol") return h("th", { scope: "row" }, h("button", { type: "button", class: "hm-link", onclick: () => pick(r.symbol, false), text: symText(r.symbol) }), h("span", { class: "hm-tbl__name", text: r.name }));
      if (c === "sector") return h("td", { text: v || "" });
      if (c === "last") return h("td", { class: "num", text: price(v) });
      if (c === "change_pct" || c === "vs_bench_pp" || c === "vs_group_pp") return h("td", { class: "num " + (ok(v) ? (v > 0 ? "is-up" : v < 0 ? "is-down" : "") : ""), text: c === "change_pct" ? signed(v, 2) : signed(v, 1, " pt") });
      if (c === "move_sigmas") return h("td", { class: "num", text: ok(v) ? signed(v, 1, "σ") : "—" });
      if (c === "from_high_pct") return h("td", { class: "num", text: ok(v) ? signed(v, 1) : "—" });
      if (c === "rvol") return h("td", { class: "num", text: ok(v) ? nf(1).format(v) + "×" : "—" });
      const w = ok(r.index_weight_pct) ? r.index_weight_pct : v;
      return h("td", { class: "num", text: ok(w) ? nf(2).format(w) + "%" : "—" });
    };
    return h("div", { class: "table-scroll hm-tbl-wrap" },
      h("table", { class: "hm-tbl" },
        h("caption", { class: "sr-only", text: d.universe_label + ", moves over " + periodWord(d) }),
        h("thead", null, h("tr", null, COLS.map((c) => h("th", { scope: "col", "aria-sort": k === c[0] ? (dir > 0 ? "ascending" : "descending") : null },
          h("button", { type: "button", class: "hm-sort", onclick: () => { S.sort = { key: c[0], dir: k === c[0] ? -dir : (c[0] === "symbol" || c[0] === "sector" ? 1 : -1) }; redraw(); } }, c[1], k === c[0] ? (dir > 0 ? " ▲" : " ▼") : ""))))),
        h("tbody", null, rows.map((r) => h("tr", { class: S.picked === r.symbol ? "is-picked" : null }, COLS.map((c) => cell(r, c[0])))))));
  }

  // ------------------------------------------------------------------ the picked stock
  function pick(sym, fromMap) {
    S.picked = S.picked === sym && fromMap ? null : sym;
    const side = $("#hm-picked");
    if (side) side.replaceWith(pickedCard(S.doc));
    $$(".hm-t.is-picked").forEach((t) => t.classList.remove("is-picked"));
    const t = $(".hm-t[data-sym='" + CSS.escape(sym) + "']");
    if (t && S.picked) t.classList.add("is-picked");
    if (S.picked) {
      const r = S.doc.rows.find((x) => x.symbol === sym);
      if (r) announce(tileLabel(r, S.doc));
      if (!fromMap) { const card = $("#hm-picked"); if (card && window.innerWidth < 1100) card.scrollIntoView({ block: "nearest" }); }
    }
  }
  function pickedCard(d) {
    const r = S.picked && d.rows.find((x) => x.symbol === S.picked);
    if (!r) {
      return h("section", { class: "card hm-picked hm-picked--empty", id: "hm-picked", "aria-live": "polite" },
        h("p", { class: "muted", text: "Choose a tile (or a name in the lists) to see its numbers here and open it in Analyze." }));
    }
    const line = (label, value, tone) => h("div", { class: "hm-kv" }, h("span", { class: "hm-kv__k", text: label }), h("span", { class: "hm-kv__v num" + (tone ? " is-" + tone : ""), text: value }));
    const tone = (x) => ok(x) ? (x > 0 ? "up" : x < 0 ? "down" : null) : null;
    const href = isUS() ? "#analyze/us/" + encodeURIComponent(r.symbol) : "#analyze/" + encodeURIComponent(r.symbol);
    return h("section", { class: "card hm-picked", id: "hm-picked", "aria-live": "polite", "aria-labelledby": "hm-picked-title" },
      h("div", { class: "hm-picked__head" },
        h("div", null, h("h2", { class: "hm-h2", id: "hm-picked-title", text: symText(r.symbol) }), h("p", { class: "hm-sub", text: r.name + " · " + r.sector })),
        h("button", { type: "button", class: "btn btn--ghost btn--sm", "aria-label": "Close", onclick: () => pick(r.symbol, true) }, icon("x"))),
      h("div", { class: "hm-kvs" },
        line("Last", price(r.last)),
        line("Move, " + periodWord(d), signed(r.change_pct, 2), tone(r.change_pct)),
        line("vs " + benchName(d), signed(r.vs_bench_pp, 1, " pt"), tone(r.vs_bench_pp)),
        line("vs its sector", signed(r.vs_group_pp, 1, " pt"), tone(r.vs_group_pp)),
        line("Usual daily move", ok(r.sigma_pct) ? "±" + nf(1).format(r.sigma_pct) + "%" : "—"),
        line("This move vs usual", ok(r.move_sigmas) ? nf(1).format(Math.abs(r.move_sigmas)) + "×" : "—"),
        line("From 52-week high", ok(r.from_high_pct) ? signed(r.from_high_pct, 1) : "—"),
        line("20-day average", ok(r.sma20) ? price(r.sma20) + (r.above_sma20 ? " (above)" : " (below)") : "—"),
        line("Volume vs 20-day avg", ok(r.rvol) ? nf(1).format(r.rvol) + "×" : "—"),
        ok(r.deliv_pct) ? line("Delivery", nf(1).format(r.deliv_pct) + "% of volume") : null,
        line("Market cap", capText(r.mcap)),
        ok(r.index_weight_pct) ? line("Weight in " + d.bench.name, nf(2).format(r.index_weight_pct) + "%") : line("Weight in this map", ok(r.weight_pct) ? nf(2).format(r.weight_pct) + "%" : "—")),
      r.note ? h("p", { class: "hm-note", text: r.note }) : null,
      h("a", { class: "btn btn--accent hm-picked__go", href: href }, icon("search"), h("span", { text: "Analyze " + symText(r.symbol) + ": odds, chart, news" })),
      h("p", { class: "hm-sub", text: "The heat map shows the past. The odds of the move you want, with the base rate, are on the Analyze page." }));
  }

  // ------------------------------------------------------------------ lists
  function listsCard(d) {
    const L = d.lists || {};
    const item = (x, valueText, tone) => h("li", null,
      h("button", { type: "button", class: "hm-li", onclick: () => pick(x.symbol, false) },
        h("span", { class: "hm-li__sym", text: symText(x.symbol) }),
        h("span", { class: "hm-li__val num" + (tone ? " is-" + tone : ""), text: valueText })));
    const block = (title, hint, arr, fmt, tone) => arr && arr.length ? h("div", { class: "hm-list" },
      h("h3", { class: "hm-list__title", text: title }), hint ? h("p", { class: "hm-list__hint", text: hint }) : null,
      h("ul", null, arr.map((x) => item(x, fmt(x), typeof tone === "function" ? tone(x) : tone)))) : null;
    const tone = (x) => x.change_pct > 0 ? "up" : x.change_pct < 0 ? "down" : null;
    const blocks = [
      block("Leaders", "Biggest moves up over " + periodWord(d), L.leaders, (x) => signed(x.change_pct, 1), "up"),
      block("Laggards", "Biggest moves down", L.laggards, (x) => signed(x.change_pct, 1), "down"),
      block("Strong in strong sectors", L.strong_groups && L.strong_groups.length ? "Beat their sector in " + L.strong_groups.join(" and ") : null, L.strong_in_strong, (x) => signed(x.value, 1, " pt"), "up"),
      block("Near a 52-week high", (L.near_high_count || 0) + " within 3% of it", L.near_high, (x) => x.value > -0.05 ? "at high" : signed(x.value, 1), null),
      block("Unusual moves", "At least 2× the stock's usual move", L.unusual_moves, (x) => signed(x.change_pct, 1) + " · " + nf(1).format(Math.abs(x.value)) + "×", tone),
      block("Unusual volume", "At least 2× the 20-day average", L.unusual_volume, (x) => nf(1).format(x.value) + "×", null),
    ].filter(Boolean);
    const contrib = d.contributors || {};
    const cBlock = (contrib.up && contrib.up.length) || (contrib.down && contrib.down.length) ? h("div", { class: "hm-list" },
      h("h3", { class: "hm-list__title", text: "What moved the map" }),
      h("p", { class: "hm-list__hint", text: "Points each stock added to the size-weighted move" }),
      h("ul", null, (contrib.up || []).slice(0, 3).concat((contrib.down || []).slice(0, 3)).map((x) => item(x, signed(x.value, 2, " pt"), x.value > 0 ? "up" : "down")))) : null;
    return h("section", { class: "card hm-lists", "aria-label": "Lists" }, cBlock, blocks);
  }

  // ------------------------------------------------------------------ sectors and rotation
  function sectorsCard(d) {
    const rows = (d.sectors || []).slice();
    if (!rows.length) return h("section", { class: "card hm-sectors" }, h("h2", { class: "hm-h2", text: "Sectors" }), h("p", { class: "muted", text: "No sector numbers right now." }));
    const p = d.period;
    rows.sort((a, b) => ((b.returns || {})[p] ?? -1e9) - ((a.returns || {})[p] ?? -1e9));
    const cols = PERIODS.filter((x) => rows.some((r) => ok((r.returns || {})[x[0]])));
    const scale = { "1d": 3, "1w": 6, "1m": 10, "3m": 15, "6m": 20, ytd: 25, "1y": 30 };
    const bench = d.sector_bench || benchName(d);
    return h("section", { class: "card hm-sectors", "aria-labelledby": "hm-sec-title" },
      h("h2", { class: "hm-h2", id: "hm-sec-title", text: d.market === "in" ? "NSE sector indices" : "US sectors (SPDR sector ETFs)" }),
      h("p", { class: "hm-sub", text: "Choose a sector to see the heat map of its stocks (the 20 largest by weight when it has more). Sorted by " + periodWord(d) + ". Rotation compares each sector with " + bench + " over 1 month and over the last week: Leading (ahead on both), Weakening (ahead over the month, behind this week), Lagging (behind on both), Improving (behind over the month, ahead this week). A simplified view of relative rotation, not a forecast." }),
      h("div", { class: "table-scroll" }, h("table", { class: "hm-sec" },
        h("thead", null, h("tr", null, h("th", { scope: "col", text: "Sector" }), cols.map((c) => h("th", { scope: "col", class: "num" + (c[0] === p ? " is-cur" : ""), text: c[1] })), h("th", { scope: "col", text: "Rotation" }))),
        h("tbody", null, rows.map((r) => h("tr", null,
          h("th", { scope: "row" },
            r.drill ? h("button", { type: "button", class: "hm-link hm-sec__go" + (S.drill && S.drill.name === r.name ? " is-cur" : ""),
              "aria-current": S.drill && S.drill.name === r.name ? "true" : null,
              title: "Open the heat map of the stocks in " + r.label + (r.drill_approx ? " (approximate list)" : ""),
              onclick: () => openDrill(r.name, r.label) }, r.label, icon("arrow")) : h("span", { text: r.label, title: "No free list of its stocks" }),
            h("span", { class: "hm-sec__kind", text: r.kind === "sector" ? "" : r.kind === "size" ? "size" : "theme" })),
          cols.map((c) => { const v = (r.returns || {})[c[0]]; const bin = binOf(v, scale[c[0]]); return h("td", { class: "num hm-sec__c" + (bin ? " hm-" + bin : " hm-na") + (c[0] === p ? " is-cur" : ""), text: signed(v, 1) }); }),
          h("td", null, r.quadrant ? h("span", { class: "hm-quad hm-quad--" + r.quadrant, title: QUAD[r.quadrant][1] + " (1M " + signed(r.rs_long_pp, 1, " pt") + ", 1W " + signed(r.rs_short_pp, 1, " pt") + " vs " + bench + ")", text: QUAD[r.quadrant][0] }) : h("span", { class: "muted", text: "—" }))))))));
  }

  // ------------------------------------------------------------------ how to use it (docs/design/heatmap.md §2, research of 2026-12-02)
  function guideCard(d) {
    const li = (title, text) => h("li", null, h("b", { text: title + " " }), text);
    const src = (label, url) => h("li", null, h("a", { href: url, rel: "noopener noreferrer", target: "_blank", text: label }));
    return h("details", { class: "card hm-guide" },
      h("summary", null, h("span", { text: "How to read the heat map and use it in a decision" })),
      h("div", { class: "hm-guide__body" },
        h("ol", { class: "hm-guide__steps" },
          li("1. Breadth first.", "How many stocks rose against how many fell, and does the typical stock agree with the size-weighted map? Big tiles dominate the colour: a handful of giants can lift the map and the index while most stocks fall. A narrow move is worth a closer look, not a signal by itself."),
          li("2. Then the sectors, over two windows.", "Sectors ahead of the index over 1 month and still ahead this week are Leading; ahead over the month but behind this week are Weakening. Research on decades of US data found that industries that did well over the past months tended to keep doing better for some months (industry momentum), and that this explains much of single-stock momentum."),
          li("3. Strong stocks in strong sectors.", "Within a Leading sector, look for stocks that beat their sector, sit near their 52-week high, and moved on above-average volume. These are candidates to study, not trades."),
          li("4. Read short windows with care.", "One day's colour is mostly noise. Over a week or a month, single-stock winners have on average slightly lagged losers the month after (short-term reversal), while 3- to 12-month winners have tended to keep winning (momentum). Momentum has also crashed hard, as in 2009, and trading costs eat into it. These are averages, not rules for one stock."),
          li("5. Size the surprise.", "Colour by 'vs usual move' to see which moves are large for that particular stock: 2× its usual swing is unusual and worth checking against the news."),
          li("6. Then check the odds.", "Open a stock in Analyze for the chance of the move you want within your horizon, with the base rate, and use Find a trade for the entry, stop and position size. The heat map never changes a probability.")),
        h("p", { class: "hm-guide__caveat", text: "Limits: maps over 3 months or more are built from today's index list, so stocks that dropped out are missing (survivorship bias). Market caps here are full market caps; NSE's indices weight by free float, so the map and the index can differ. Data is delayed." }),
        h("h3", { class: "hm-list__title", text: "Sources" }),
        h("ul", { class: "hm-guide__src" },
          src("Jegadeesh & Titman (1993), Returns to buying winners and selling losers, Journal of Finance", "https://doi.org/10.1111/j.1540-6261.1993.tb04702.x"),
          src("Moskowitz & Grinblatt (1999), Do industries explain momentum?, Journal of Finance", "https://doi.org/10.1111/0022-1082.00146"),
          src("Jegadeesh (1990), Evidence of predictable behavior of security returns, Journal of Finance", "https://doi.org/10.1111/j.1540-6261.1990.tb05110.x"),
          src("Kenneth French data library: short-term reversal factor", "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/det_st_rev_factor.html"),
          src("Advance–decline line (breadth)", "https://en.wikipedia.org/wiki/Advance%E2%80%93decline_line"),
          src("Bruls, Huizing & van Wijk (2000), Squarified treemaps", "https://doi.org/10.1007/978-3-7091-6783-0_4"))));
  }
  function footNote(d) {
    return h("div", { class: "nw-foot hm-foot", role: "note" },
      h("p", null, icon("info"), h("span", { text: d.note })),
      (d.notes || []).length ? h("ul", { class: "hm-notes" }, d.notes.map((n) => h("li", { text: n }))) : null,
      h("p", null, h("b", { text: "Not investment advice. " }), d.disclaimer || DISCLAIMER[S.mkt]));
  }

  // ------------------------------------------------------------------ market switch and routes (#heatmap, #heatmap/us)
  function setMarket(mkt, push) {
    if (mkt !== "in" && mkt !== "us") mkt = "in";
    const changed = mkt !== S.mkt;
    S.mkt = mkt;
    if (changed) { S.zoom = null; S.picked = null; S.drill = null; }
    if (push) syncHash();
    renderControls();
    if (changed || !S.doc) load(false);
  }
  function show(changed, arg) {
    build();
    const parts = String(arg || "in").split("|");
    const mkt = /^us$/i.test(parts[0]) ? "us" : "in";
    const sector = parts[1] ? parts[1].toUpperCase() : null;
    const want = sector ? sector : null;
    const have = S.drill ? S.drill.name : null;
    if (mkt !== S.mkt || !S.doc || want !== have) {
      S.mkt = mkt;
      S.drill = sector ? { name: sector, label: sector } : null;
      renderControls();
      load(false);
    }
    if (changed) {
      const t = $("#hm-title");
      if (t) { try { t.focus({ preventScroll: true }); } catch (e) { t.focus(); } }
    }
  }
  window.NSEHeatmap = { show: show, squarify: squarify, binOf: binOf };
})();
