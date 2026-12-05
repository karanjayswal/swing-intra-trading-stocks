/* "Order flow" tab (docs/design/orderflow.md). Plain ES2020, no build step. Uses window.NSEApp (app.js).
   GET /api/orderflow/board: market depth, the sector flow lines and the bull / bear board of the liquid F&O stocks for
   the live (or latest) session. GET /api/orderflow: sectors ranked by buying for today, 3 days and 3 months and the
   most-bought stocks inside the top sectors. Honesty: order flow here is a proxy from NSE's daily files and 1-minute
   bars; it describes where money went, the readings sit beside the measured evidence, nothing here is a forecast or a
   probability and nothing changes the odds (those are on the Analyze tab). Everything from the API is inserted as text. */
(function () {
  "use strict";

  const A = window.NSEApp;
  const root = document.getElementById("orderflow-tab");
  if (!A || !root) return;
  const { h, icon, inr, nf, ok, dayLabel, getJSON, apiUrl, announce, baseSym } = A;
  const $ = (s, r) => (r || document).querySelector(s);
  const DISCLAIMER = "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Probabilities are simulations from past prices, not promises.";
  const SVGNS = "http://www.w3.org/2000/svg";
  // short sector names for the chart's line ends (the chips below keep NSE's full names)
  const SHORT = { "Information Technology": "IT", "Fast Moving Consumer Goods": "FMCG", "Financial Services": "Financials",
    "Oil Gas & Consumable Fuels": "Oil & Gas", "Automobile and Auto Components": "Auto", "Construction Materials": "Cement & materials",
    "Consumer Durables": "Durables", "Consumer Services": "Consumer svcs", "Capital Goods": "Capital goods", "Metals & Mining": "Metals",
    "Media Entertainment & Publication": "Media", "Telecommunication": "Telecom", "Healthcare": "Healthcare" };
  const REFRESH_MS = 5 * 60 * 1000;
  const S = { built: false, board: null, boardErr: null, view: null, viewErr: null, frame: "3m", timer: null, loading: false };

  // ------------------------------------------------------------------ formatting
  function signed(x, d, unit) {
    if (!ok(x)) return "—";
    const v = Math.abs(x) < Math.pow(10, -(d == null ? 1 : d)) / 2 ? 0 : x;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + nf(d == null ? 1 : d).format(Math.abs(v)) + (unit == null ? "%" : unit);
  }
  const pc = (x, d) => ok(x) ? signed(x * 100, d) : "—";          // a share (0.123) as a signed percent
  const dir = (x) => !ok(x) || x === 0 ? "is-flat" : x > 0 ? "is-up" : "is-down";
  function svg(tag, attrs) { const el = document.createElementNS(SVGNS, tag); Object.keys(attrs || {}).forEach((k) => el.setAttribute(k, attrs[k])); return el; }
  function leanChip(rd) {
    if (!rd) return h("span", { class: "muted", text: "—" });
    const tone = rd.direction === "positive" ? "up" : rd.direction === "negative" ? "down" : "flat";
    return h("span", { class: "sent sent--" + tone, title: (rd.engine === "gemini" ? "Gemini's reading" : "Rules reading") + ": " + (rd.reason || "") },
      icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), rd.text || "Unclear");
  }
  function loader(text, sub) {
    return h("section", { class: "card hm-loading", "aria-busy": "true" },
      h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")),
      h("div", null, h("p", { text: text }), sub ? h("p", { class: "muted", text: sub }) : null));
  }
  function errorCard(title, err, retry) {
    return h("section", { class: "card state", role: "alert" },
      h("div", { class: "state__icon state__icon--error" }, icon("x")),
      h("h2", { class: "state__title", text: title }),
      h("p", { class: "state__text", text: String((err && err.message) || err) }),
      h("div", null, h("button", { type: "button", class: "btn", onclick: retry }, icon("retry"), h("span", { text: "Try again" }))));
  }

  // ------------------------------------------------------------------ data
  async function fetchDoc(path) {
    const { res, data } = await getJSON(apiUrl(path, {}));
    if (!res.ok || !data) throw Object.assign(new Error((data && data.error) || "The server answered HTTP " + res.status + "."), { status: res.status });
    return data;
  }
  async function load() {
    if (S.loading) return;
    S.loading = true;
    render();
    const [b, v] = await Promise.allSettled([fetchDoc("/api/orderflow/board"), fetchDoc("/api/orderflow")]);
    if (b.status === "fulfilled") { S.board = b.value; S.boardErr = null; } else S.boardErr = b.reason;
    if (v.status === "fulfilled") { S.view = v.value; S.viewErr = null; } else S.viewErr = v.reason;
    S.loading = false;
    render();
    schedule();
    if (S.board) announce("Order flow loaded: " + S.board.depth.up + " F&O stocks up, " + S.board.depth.down + " down.");
  }
  function schedule() {
    clearTimeout(S.timer);
    if (S.board && S.board.live && !root.hidden) S.timer = setTimeout(load, REFRESH_MS);
  }

  // ------------------------------------------------------------------ the shell
  function build() {
    root.replaceChildren(
        h("section", { class: "card hm-head", "aria-labelledby": "of-title" },
          h("div", { class: "hm-head__text" },
            h("h1", { class: "hm-head__title", id: "of-title", tabindex: "-1", text: "Order flow" }),
            h("p", { class: "hm-head__lede", text: "Where money is going in NSE stocks: how far the F&O stocks moved, which sectors are being bought or sold through the day, the stocks where the readings agree, and which sectors and stocks were bought over 3 days and 3 months. Built from NSE's daily files and 1-minute bars: a picture of the flow, not a forecast." })),
          h("div", { class: "of-head__side" },
            h("p", { class: "hm-sub", id: "of-asof" }),
            h("button", { type: "button", class: "btn btn--ghost btn--sm", onclick: () => load() }, icon("retry"), h("span", { text: "Refresh" })))),
        h("div", { class: "hm-body", id: "of-body" }));
    S.built = true;
  }

  function render() {
    const body = $("#of-body");
    if (!body) return;
    const b = S.board, v = S.view;
    const asof = $("#of-asof");
    if (asof) asof.textContent = b ? (b.live ? "Live session · " + dayLabel(b.session) + (b.as_of ? ", to " + b.as_of + " IST" : "") : "Session " + dayLabel(b.session) + " · closed") + " · " + b.price_basis + (b.cached ? " · cached" : "") + (b.mock ? " · sample" : "") : "";
    const first = "The first view of the day reads 64 of NSE's daily files and the 1-minute bars of about 220 F&O stocks (a minute or two); later views come from the cache.";
    const top = b ? h("div", { class: "of-grid" }, depthCard(b), sectorLinesCard(b)) :
      S.boardErr ? errorCard("The live order flow could not be read", S.boardErr, load) : loader("Reading the session's order flow…", first);
    const board = b ? boardCard(b) : null;
    const where = v ? whereCard(v) : S.viewErr ? errorCard("The 3-day and 3-month order flow could not be read", S.viewErr, load) : (b ? loader("Reading 3 days and 3 months of delivery data…") : null);
    body.replaceChildren(top, board, where, foot(b || v));
  }

  // ------------------------------------------------------------------ 1. market depth
  function depthCard(b) {
    const d = b.depth || {};
    const max = Math.max(1, ...(d.buckets || []).map((x) => Math.max(x.up, x.down)));
    const upShare = d.n ? d.up / d.n : 0;
    const rows = (d.buckets || []).slice().reverse().map((x) => h("div", { class: "of-depth__row" },
      h("div", { class: "of-depth__side of-depth__side--down" },
        h("span", { class: "of-depth__n", text: x.down ? String(x.down) : "" }),
        x.down ? h("span", { class: "of-depth__bar of-depth__bar--down", style: { width: (x.down / max * 100).toFixed(1) + "%" } }) : null),
      h("span", { class: "of-depth__lab", text: x.label }),
      h("div", { class: "of-depth__side of-depth__side--up" },
        x.up ? h("span", { class: "of-depth__bar of-depth__bar--up", style: { width: (x.up / max * 100).toFixed(1) + "%" } }) : null,
        h("span", { class: "of-depth__n", text: x.up ? String(x.up) : "" }))));
    return h("section", { class: "card of-card", "aria-labelledby": "of-depth-title" },
      h("h2", { class: "hm-h2", id: "of-depth-title", text: "Market depth" }),
      h("p", { class: "hm-sub", text: "The " + d.n + " liquid F&O stocks by how far they moved from the previous close, falls on the left, rises on the right." }),
      h("div", { class: "of-split", role: "img", "aria-label": d.up + " up, " + d.down + " down" + (d.flat ? ", " + d.flat + " unchanged" : "") },
        h("span", { class: "of-split__down", style: { flex: String(d.down || 0) } }), h("span", { class: "of-split__up", style: { flex: String(d.up || 0) } })),
      h("div", { class: "of-split__legend" },
        h("span", { class: "is-down" }, h("b", { text: String(d.down) }), " down (" + Math.round((1 - upShare) * 100) + "%)"),
        d.flat ? h("span", { class: "muted", text: d.flat + " unchanged" }) : null,
        h("span", { class: "is-up" }, h("b", { text: String(d.up) }), " up (" + Math.round(upShare * 100) + "%)")),
      h("div", { class: "of-depth", role: "table", "aria-label": "Stocks by size of move" }, rows));
  }

  // ------------------------------------------------------------------ 2. sector flow lines
  function sectorLinesCard(b) {
    const sl = b.sector_lines || {};
    const lines = sl.lines || [];
    const times = sl.times || [];
    if (!lines.length) return h("section", { class: "card of-card" }, h("h2", { class: "hm-h2", text: "Sector flow" }), h("p", { class: "muted", text: "No 1-minute bars for this session yet." }));
    const W = 640, H = 280, L = 40, R = 150, T = 12, B = 26;
    const all = lines.flatMap((l) => l.values.filter(ok));
    let lo = Math.min(0, ...all), hi = Math.max(0, ...all);
    const pad = (hi - lo) * 0.08 || 0.5; lo -= pad; hi += pad;
    const x = (k) => L + (k / Math.max(1, times.length - 1)) * (W - L - R);
    const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const g = svg("svg", { viewBox: "0 0 " + W + " " + H, class: "of-lines", role: "img", "aria-label": "Sector moves through the session: " + lines.map((l) => l.sector + " " + signed(l.last, 2)).join(", ") });
    const step = (hi - lo) > 4 ? 1 : 0.5;
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) {
      g.append(svg("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: Math.abs(v) < 1e-9 ? "of-lines__zero" : "of-lines__grid" }));
      const t = svg("text", { x: L - 6, y: y(v) + 3, class: "of-lines__tick", "text-anchor": "end" }); t.textContent = signed(v, step < 1 ? 1 : 0); g.append(t);
    }
    [0, 15, 30, 45, 60, 74].forEach((k) => { if (times[k]) { const t = svg("text", { x: x(k), y: H - 8, class: "of-lines__tick", "text-anchor": "middle" }); t.textContent = times[k]; g.append(t); } });
    const labelled = new Set(lines.slice(0, 3).concat(lines.slice(-3)).map((l) => l.sector));
    const ends = [];
    lines.slice().reverse().forEach((l) => {
      const pts = l.values.map((v, k) => ok(v) ? x(k).toFixed(1) + "," + y(v).toFixed(1) : null).filter(Boolean);
      if (pts.length < 2) return;
      const strong = labelled.has(l.sector);
      const pl = svg("polyline", { points: pts.join(" "), class: "of-lines__line " + (l.last >= 0 ? "is-up" : "is-down") + (strong ? " is-strong" : "") });
      const tt = svg("title", {}); tt.textContent = l.sector + ": " + signed(l.last, 2) + " (" + l.n + " stocks)"; pl.append(tt);
      g.append(pl);
      if (strong) ends.push({ y: y(l.last), l: l });
    });
    ends.sort((a, b2) => a.y - b2.y);
    let prev = -1e9;
    ends.forEach((e) => { const yy = Math.max(e.y, prev + 12); prev = yy; const t = svg("text", { x: W - R + 6, y: yy + 3, class: "of-lines__end " + (e.l.last >= 0 ? "is-up" : "is-down") }); t.textContent = (SHORT[e.l.sector] || e.l.sector) + " " + signed(e.l.last, 1); g.append(t); });
    return h("section", { class: "card of-card", "aria-labelledby": "of-lines-title" },
      h("h2", { class: "hm-h2", id: "of-lines-title", text: "Sector flow · through the session" }),
      h("p", { class: "hm-sub", text: "Each NSE sector's " + sl.basis + ", every 5 minutes. The three strongest and weakest are labelled." }),
      g,
      h("div", { class: "of-chips" }, lines.map((l) => h("span", { class: "of-chip " + dir(l.last), title: l.n + " F&O stocks", text: l.sector + " " + signed(l.last, 2) }))));
  }

  // ------------------------------------------------------------------ 3. the bull / bear board
  function dots(n, of) {
    return h("span", { class: "of-dots", title: n + " of " + of + " readings agree", "aria-label": n + " of " + of + " readings agree" },
      Array.from({ length: of }, (_, k) => h("i", { class: k < n ? "is-on" : "" })));
  }
  function boardItem(c) {
    const up = c.side === "bull";
    const z = c.smc || {};
    const zone = z.available && z.zone ? inr(z.zone.bottom) + "–" + inr(z.zone.top) : "—";
    const fact = (k, v, cls) => h("div", { class: "of-fact" }, h("span", { class: "of-fact__k", text: k }), h("span", { class: "of-fact__v " + (cls || ""), text: v }));
    return h("article", { class: "of-item of-item--" + c.side },
      h("div", { class: "of-item__head" },
        h("span", { class: "of-item__badge", text: up ? "BULL" : "BEAR" }),
        h("div", { class: "of-item__id" },
          h("a", { class: "of-item__sym", href: "#analyze/" + encodeURIComponent(c.symbol), title: "Open the analysis of " + c.symbol, text: baseSym(c.symbol) }),
          h("span", { class: "of-item__name", text: c.sector })),
        h("div", { class: "of-item__px" }, h("b", { text: ok(c.price) ? inr(c.price) : "—" }), h("span", { class: dir(c.move_pct), text: signed(c.move_pct, 2) })),
        dots(c.agree, c.of)),
      h("div", { class: "of-item__facts" },
        fact("F&O OI (last session)", c.oi_last || "not F&O"),
        fact("1-min delta", pc(c.delta_pct), dir(c.delta_pct)),
        fact("Delivery 3d vs market", pc(c.delivery_3d_vs_market), dir(c.delivery_3d_vs_market)),
        fact("VWAP", c.above_vwap === true ? "above " + inr(c.vwap) : c.above_vwap === false ? "below " + inr(c.vwap) : "—")),
      h("div", { class: "of-item__levels" },
        fact((up ? "Bullish" : "Bearish") + " order block (15m)", zone),
        fact("S1 (liquidity below)", z.s1 ? inr(z.s1) : "—"),
        fact("R1 (liquidity above)", z.r1 ? inr(z.r1) : "—")),
      h("div", { class: "of-item__read" },
        h("span", { class: "of-fact__k", text: "Reading" }),
        h("span", null, h("small", { class: "muted", text: "Today " }), leanChip((c.readings || {}).today)),
        h("span", null, h("small", { class: "muted", text: "3 days " }), leanChip((c.readings || {})["3d"]))),
      c.gap_note ? h("p", { class: "of-item__gap", text: c.gap_note }) : null);
  }
  function boardCard(b) {
    const bd = b.board || {};
    const ev = b.evidence || {};
    const col = (side, title, list, qualified) => h("div", { class: "of-board__col of-board__col--" + side },
      h("h3", { class: "of-board__title" }, icon(side === "bull" ? "up" : "down"), h("span", { text: title }), h("small", { class: "muted", text: qualified + " qualified · top " + list.length })),
      list.length ? list.map(boardItem) : h("p", { class: "muted", text: "No stock has 3 of 4 readings agreeing on this side." }));
    return h("section", { class: "card of-card of-board", "aria-labelledby": "of-board-title" },
      h("h2", { class: "hm-h2", id: "of-board-title", text: "Bull / Bear board · F&O stocks where the readings agree" }),
      h("p", { class: "hm-sub", text: bd.scored + " F&O stocks read: " + bd.bull_qualified + " lean bullish and " + bd.bear_qualified + " bearish with at least 3 of 4 readings agreeing; " + bd.choppy + " are mixed (choppy). The strongest of each side are shown." }),
      h("div", { class: "of-board__cols" }, col("bull", "Bullish", bd.bull || [], bd.bull_qualified), col("bear", "Bearish", bd.bear || [], bd.bear_qualified)),
      h("p", { class: "hm-sub of-ev" }, icon("info"), h("span", { text: bd.note })),
      ev.today ? h("p", { class: "hm-sub of-ev" }, icon("info"), h("span", { text: "Measured for the next session: " + ev.today.text + (ev["3d"] ? " For 3 sessions: " + ev["3d"].text : "") + " Order blocks are descriptive: on NSE history they did not improve the odds beyond chance." })) : null);
  }

  // ------------------------------------------------------------------ 4. where money went (3 days, 3 months)
  function whereCard(f) {
    const fr = (f.frames || []).find((x) => x.key === S.frame) || f.frames[0];
    const frameToggle = h("div", { class: "toggle", role: "group", "aria-label": "Time frame" },
      (f.frames || []).map((x) => h("button", { type: "button", "aria-pressed": String(x.key === fr.key), onclick: () => { S.frame = x.key; render(); } }, x.label)));
    const binOf = window.NSEHeatmap && window.NSEHeatmap.binOf;
    const scale = fr.key === "3m" ? 10 : 40;
    const secTable = h("div", { class: "table-scroll" }, h("table", { class: "hm-sec" },
      h("thead", null, h("tr", null, ["Sector", "Stocks", "Delivery buying", "vs market", "Breadth", "Median move"].map((c, i) => h("th", { scope: "col", class: i ? "num" : null, text: c })))),
      h("tbody", null, (fr.sectors || []).map((r) => {
        const bin = binOf && ok(r.rel_dnet) ? binOf(r.rel_dnet * 100, scale) : null;
        return h("tr", null, h("th", { scope: "row", text: r.sector }), h("td", { class: "num", text: String(r.n) }), h("td", { class: "num", text: pc(r.dnet_pct) }),
          h("td", { class: "num hm-sec__c" + (bin ? " hm-" + bin : " hm-na"), text: pc(r.rel_dnet) }), h("td", { class: "num", text: ok(r.breadth) ? Math.round(r.breadth * 100) + "%" : "—" }),
          h("td", { class: "num", text: pc(r.median_ret) }));
      }))));
    const stockRow = (sym) => {
      const s = (f.stocks || {})[sym] || {};
      const w = (s.windows || {})[fr.key] || {};
      const rd = (s.readings || {})[fr.key];
      const it = s.intraday;
      return h("tr", null,
        h("th", { scope: "row" }, h("a", { class: "hm-link", href: "#analyze/" + encodeURIComponent(sym), title: "Open the analysis of " + sym, text: baseSym(sym) })),
        h("td", { class: "num", text: pc(w.dnet_pct) }), h("td", { class: "num", text: pc(w.rel_dnet) }), h("td", { class: "num", text: pc(w.ret) }),
        h("td", { class: "num", text: fr.key === "today" ? (it ? pc(it.net_pct) : "—") : (ok(s.deliv_pct_3m) ? nf(1).format(s.deliv_pct_3m) + "%" : "—") }),
        h("td", { text: s.oi_last || "—" }),
        h("td", { class: "of-read" }, leanChip(rd), rd && rd.reason ? h("small", { class: "muted", text: rd.reason }) : null));
    };
    const groups = (fr.top || []).map((g) => h("div", { class: "of-group" },
      h("h3", { class: "hm-list__title", text: g.sector.sector + " · " + pc(g.sector.rel_dnet) + " vs market, " + Math.round((g.sector.breadth || 0) * 100) + "% of its stocks bought" }),
      h("div", { class: "table-scroll" }, h("table", { class: "hm-sec of-stocks" },
        h("thead", null, h("tr", null, ["Stock", "Delivery buying", "vs market", "Price move", fr.key === "today" ? "1-minute delta" : "Delivery share", "F&O OI (latest)", "Reading · " + fr.label].map((c, i) => h("th", { scope: "col", class: i && i < 5 ? "num" : null, text: c })))),
        h("tbody", null, g.stocks.map(stockRow))))));
    const mk = fr.market || {};
    return h("div", null,
      h("section", { class: "card of-card", "aria-labelledby": "of-where-title" },
        h("h2", { class: "hm-h2", id: "of-where-title", text: "Where money went · sectors by delivery buying" }),
        h("p", { class: "hm-sub", text: "Liquid NIFTY 500 stocks (median traded value at least ₹" + f.min_tv_cr + " crore a day), by NSE industry, sessions " + dayLabel(f.window[0]) + " to " + dayLabel(f.window[1]) + ". Delivery buying = the share of the delivered value that came on up moves; vs market removes the market-wide tilt (market: " + pc(mk.dnet_pct) + " over " + fr.label.toLowerCase() + ")." }),
        frameToggle, secTable,
        fr.evidence ? h("p", { class: "hm-sub of-ev" }, icon("info"), h("span", { text: "Measured: " + fr.evidence.text })) : null),
      h("section", { class: "card of-card", "aria-labelledby": "of-top-title" },
        h("h2", { class: "hm-h2", id: "of-top-title", text: "Most-bought stocks in the top sectors · " + fr.label }),
        h("p", { class: "hm-sub", text: "Most sold sectors: " + (fr.sold || []).map((x) => x.sector + " " + pc(x.rel_dnet)).join(", ") + "." }),
        groups,
        (f.deals && (f.deals.biggest || []).length) ? h("p", { class: "hm-sub", text: "Bulk / block deals " + f.deals.date + ", biggest net: " + f.deals.biggest.slice(0, 6).map((x) => baseSym(x.symbol) + " " + signed(x.net_cr, 0, " cr")).join(", ") + "." }) : null,
        (f.fiidii || []).length ? h("p", { class: "hm-sub", text: "FII / DII cash (whole market): " + f.fiidii.map((x) => x.category + " " + signed(x.net_cr, 0, " cr")).join(", ") + " on " + f.fiidii[0].date + "." }) : null));
  }

  function foot(d) {
    return h("div", { class: "nw-foot hm-foot", role: "note" },
      d ? h("p", null, icon("info"), h("span", { text: (d.lean_note || "") + " " + (d.note || "") })) : null,
      h("p", null, h("b", { text: "Not investment advice. " }), DISCLAIMER));
  }

  // ------------------------------------------------------------------ the tab
  function show(changed) {
    if (!S.built) build();
    document.title = "Order flow · NSE Stock Finder";
    if (!S.board && !S.loading) load();
    else if (changed) { render(); schedule(); }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && S.board && S.board.live && !root.hidden) load(); });
  window.NSEOrderflow = { show: show };
})();
