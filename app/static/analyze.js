/* "Analyze a stock" tab (DESIGN.md 10.5). Plain ES2020, no build step. Uses the helpers app.js exposes as
   window.NSEApp and the SMC primitive in smc-overlay.js (window.NSESmc). Everything from the API is inserted
   with textContent. Honesty rules (DESIGN 10.1): probabilities are method V only and read "about N%" with the
   horizon and the base rate; SMC, news, fundamentals, broker calls and what analysts say never change them.
   Two markets (docs/design/analysts.md): India (NSE, this file's own cards) and US (#analyze/us/AAPL: POST
   /api/us-analyze, GET /api/us-search, rendered by us-analyze.js). The summary and "What analysts say" cards come
   from analysts.js (window.NSEAnalysts), read when a result is drawn. */
(function () {
  "use strict";

  const A = window.NSEApp;
  const root = document.getElementById("az-tab");
  if (!A || !root) return;
  const { h, icon, inr, nf, pctTxt, trimNum, ok, dayLabel, timeLabel, tok, getJSON, apiUrl, announce, withTip,
    providerName, baseSym, plural, chartGaps } = A;
  const SMC = window.NSESmc;
  const LWC = window.LightweightCharts;
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  const SYMBOL_RE = /^[A-Z0-9&-]{1,20}\.NS$/;
  const US_TICKER_RE = /^[A-Z][A-Z0-9]{0,5}(\.[A-Z])?$/;
  const STAGES_NSE = ["Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "News", "Big money", "Analysts", "Verdict", "Summary"];
  const STAGES_US = ["Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "Analysts", "13F", "News", "Verdict", "Summary"];
  let STAGES = STAGES_NSE;
  // the time frames (DESIGN 10.12): the odds cover 1 day to 3 months; 6 months and longer look ahead with
  // scenarios (never a chance); General reads the near term and the long term together
  const HZ = { general: "General", "1d": "1 day", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months", "6m": "6 months", "1y": "1 year", "3y": "3 years", "5y": "5 years" };
  const ODDS_HZ = ["1d", "1w", "2w", "1m", "3m"];
  const HZ_RE = /^(general|1d|1w|2w|1m|3m|6m|1y|3y|5y)$/i;
  const HZ_TAIL = /^(.*)[/](general|1d|1w|2w|1m|3m|6m|1y|3y|5y)$/i;
  const HZ_KEY = "nsetrader.az.timeframe";
  const DEFAULT_ORDER = ["verdict", "odds", "analysts", "outlook", "chart", "technical", "order_flow", "fundamentals", "news", "big_money"];
  const HZ_SPAN = { "1d": "the next session", "1w": "the week", "2w": "the two weeks", "1m": "the month", "3m": "the three months" };
  const PILLARS = [["technical", "Technical"], ["news", "News"], ["big_money", "Big money"], ["fundamentals", "Fundamentals"]];
  const IV_LABEL = { "1d": "1D", "60m": "60m", "15m": "15m" };
  const IV_WORD = { "1d": "Daily", "60m": "60-minute", "15m": "15-minute" };
  const LAYER_LABEL = { zones: "Zones", structure: "Structure", liquidity: "Liquidity", range: "Range" };
  const RECENT_KEY = "nsetrader.recent";
  const EVIDENCE = (SMC && SMC.EVIDENCE) || "SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance (see docs/research/smc-spec.md).";
  const FOOTNOTE = "These four readings describe the stock. They do not change the chances in “How far could it go?”: we found no evidence that they add to them.";
  const AGREE_HELP = "Agreement measures how strongly and consistently the four readings point the same way. It is not a probability and has not been shown to predict returns.";

  const Z = {
    result: null, job: null, poll: 0, started: 0, stageIdx: -1, req: 0, params: null,
    chart: null, chartData: null, chartReq: 0, interval: "1d", overlay: null,
    layers: { zones: true, structure: true, liquidity: true, range: true }, off: {},
    list: [], active: -1, searchReq: 0, searchT: 0, askReq: 0, market: "nse", hz: loadHz(),
  };
  function loadHz() { try { const v = window.localStorage.getItem(HZ_KEY); return v && HZ_RE.test(v) ? v.toLowerCase() : "1w"; } catch (e) { return "1w"; } }
  function saveHz(k) { try { window.localStorage.setItem(HZ_KEY, k); } catch (e) { /* storage blocked: this visit only */ } }
  const E = { form: $("#az-form"), tf: $("#az-tf"), q: $("#az-q"), list: $("#az-list"), clear: $("#az-clear"), recent: $("#az-recent"), view: $("#az-view"), hint: $("#az-hint"),
    market: $("#az-market"), lede: $("#az-lede") };
  const HINT = "↑ ↓ to choose, Enter to analyze, Esc to close the list.";
  const MARKET_TEXT = {
    nse: { ph: "Reliance, HDFC Bank, M&M, TCS.NS…", label: "Company name or NSE symbol", list: "Matching NSE stocks" },
    us: { ph: "Apple, Microsoft, NVDA, BRK.B…", label: "US company name or ticker", list: "Matching US stocks" },
  };
  function isUS() { return Z.market === "us"; }
  function usSym(t) { return String(t || "").trim().toUpperCase().replace("/", ".").replace(/-([A-Z])$/, ".$1"); }
  // India (NSE) | US (NYSE / Nasdaq): the search, the routes, the API and the cards follow the market
  function setMarket(m, quiet) {
    const next = m === "us" ? "us" : "nse";
    const changed = next !== Z.market;
    Z.market = next;
    STAGES = next === "us" ? STAGES_US : STAGES_NSE;
    if (E.market) $$("button[data-market]", E.market).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.market === next)));
    const t = MARKET_TEXT[next];
    E.q.setAttribute("placeholder", t.ph);
    E.list.setAttribute("aria-label", t.list);
    const lab = $("label[for='az-q']");
    if (lab) lab.textContent = t.label;
    syncPicker();
    if (changed) { Z.list = []; setExpanded(false); }
    if (changed && !quiet) {
      E.q.value = "";
      E.clear.hidden = true;
      Z.result = null;
      stopPoll();
      renderEmpty();
      const target = next === "us" ? "#analyze/us" : "#analyze";
      if (location.hash !== target) { try { history.replaceState(null, "", target); } catch (e) { /* file:// */ } }
    }
    renderRecent();
  }
  if (E.market) $$("button[data-market]", E.market).forEach((b) => b.addEventListener("click", () => { setMarket(b.dataset.market); E.q.focus(); }));

  // ------------------------------------------------------------------ the time frame (1 day ... 5 years)
  // the page's time frame: the verdict's weights, the time-frame card, the summary and the order of the cards follow
  // it; the odds answer for it up to 3 months. US pages cover 1 day to 3 months (their odds' horizons).
  function hzFor(market) { return market === "us" && ODDS_HZ.indexOf(Z.hz) < 0 ? "3m" : Z.hz; }
  function hzSuffix(k) { return k && k !== "1w" ? "/" + k : ""; }
  function resultHz(r) { return (r && ((r.timeframe && r.timeframe.key) || (r.verdict && r.verdict.horizon))) || "1w"; }
  function syncPicker() {
    if (!E.tf) return;
    const us = isUS(), cur = hzFor(Z.market);
    $$("input[name='az-hz']", E.tf).forEach((x) => {
      const long = ODDS_HZ.indexOf(x.value) < 0;
      x.checked = x.value === cur;
      x.disabled = us && long;
      x.closest(".seg").title = us && long ? "US pages cover 1 day to 3 months, the horizons of their odds" : x.value === "general" ? "Near term and long term together" : "";
    });
  }
  function setHz(k) { if (k && HZ_RE.test(k)) { Z.hz = k.toLowerCase(); syncPicker(); } }
  if (E.tf) {
    syncPicker();
    E.tf.addEventListener("change", (e) => {
      const v = e.target && e.target.name === "az-hz" ? e.target.value : null;
      if (!v || !HZ_RE.test(v)) return;
      Z.hz = v;
      saveHz(v);
      // a page on screen is read again for the new time frame
      const r = Z.result;
      if (r && r.kind === "us-analysis" && isUS()) go({ ticker: r.ticker, market: "us" });
      else if (r && r.symbol && !isUS() && resultHz(r) !== v) go({ symbol: r.symbol });
    });
  }

  // ------------------------------------------------------------------ small formatters
  function pWord(p) { if (!ok(p)) return "—"; if (p < 0.03) return "under 3%"; if (p > 0.97) return "over 97%"; return "about " + Math.round(p * 100) + "%"; }
  function pCell(p) { if (!ok(p)) return "—"; if (p < 0.03) return "<3%"; if (p > 0.97) return ">97%"; return Math.round(p * 100) + "%"; }
  function pRange(b) { return ok(b && b[0]) && ok(b[1]) ? Math.round(b[0] * 100) + "-" + Math.round(b[1] * 100) + "%" : null; }
  function heatBin(p) { const v = (p || 0) * 100; return v < 5 ? 0 : v < 15 ? 1 : v < 30 ? 2 : v < 50 ? 3 : v < 70 ? 4 : 5; }
  function cr(x) { return ok(x) ? "₹" + nf(0).format(Math.round(x)) + " cr" : "—"; }
  function num(x, d) { return ok(x) ? nf(d == null ? 2 : d).format(x) : "—"; }
  function signed(x, d, unit) { if (!ok(x)) return "—"; return (x > 0 ? "+" : x < 0 ? "−" : "") + nf(d == null ? 2 : d).format(Math.abs(x)) + (unit || ""); }
  function hzLabel(k) { return HZ[k] || k; }
  function pctNum(x) { return trimNum(x, 2) + "%"; }
  function upFirst(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  // the engine's summaries may already end with the evidence note; it is shown once, on its own line
  function noEvidence(t) { const s = String(t || ""); const i = s.indexOf(EVIDENCE); return (i >= 0 ? s.slice(0, i) : s.replace(/SMC levels are descriptive\..*$/, "")).trim(); }
  function dirClass(x) { return !ok(x) || x === 0 ? "is-flat" : x > 0 ? "is-up" : "is-down"; }
  function scoreTone(s) { return !ok(s) ? "none" : s >= 55 ? "up" : s <= 45 ? "down" : "flat"; }
  function biasTone(b) { return b === "bullish" ? "up" : b === "bearish" ? "down" : "flat"; }
  function encSym(s) { return encodeURIComponent(s); }
  function when(t, iv) {
    if (!t) return "";
    const s = String(t);
    if (s.length > 10) return dayLabel(s.slice(0, 10)) + " " + s.slice(11, 16) + (iv === "1d" ? "" : " IST");
    return dayLabel(s);
  }
  function dayYear(d) {
    if (!d) return "—";
    const s = String(d), yr = s.slice(0, 4);
    const now = String((Z.result && Z.result.generated_at) || new Date().toISOString()).slice(0, 4);
    // an earlier year: "22 Dec 2022" (the weekday adds little there and the year matters)
    return /^\d{4}$/.test(yr) && yr !== now ? dayLabel(s.slice(0, 10), false) + " " + yr : dayLabel(s.slice(0, 10));
  }
  function card(cls, labelId, kids) { return h("section", { class: "card az-card " + cls, "aria-labelledby": labelId }, kids); }
  function cardHead(id, title, extra, sub) {
    return h("div", { class: "az-card__head" },
      h("div", { class: "az-card__titles" }, h("h2", { class: "section-title", id: id, text: title }), sub ? h("p", { class: "az-card__sub", text: sub }) : null),
      extra || null);
  }
  function scoreChip(score, label, title) {
    if (!ok(score)) return h("span", { class: "score-chip score-chip--none", title: title || null }, "No score");
    return h("span", { class: "score-chip score-chip--" + scoreTone(score), title: title || null },
      h("b", { text: String(Math.round(score)) }), h("span", { text: "/100" }), label ? h("span", { class: "score-chip__label", text: label }) : null);
  }
  function unavailable(block, what) {
    return h("div", { class: "az-unavailable", role: "note" }, icon("info"),
      h("p", null, h("b", { text: what + " unavailable. " }), (block && (block.reason || block.message)) || "The source did not answer; the rest of the analysis still stands."));
  }
  function link(url, text, cls) {
    if (!url || !/^https:\/\//i.test(url)) return h("span", { class: cls || null, text: text });
    return h("a", { class: cls || null, href: url, target: "_blank", rel: "noopener noreferrer", text: text });
  }
  function tableScroll(t) { return h("div", { class: "table-scroll" }, t); }
  // a long list of filings shows its first `n` rows and a button for the rest
  function clipRows(rows, n, noun) {
    if (rows.length <= n + 2) return { rows, more: null };
    rows.slice(n).forEach((tr) => { tr.hidden = true; });
    const more = h("button", { type: "button", class: "btn btn--ghost btn--sm az-more-rows", "aria-expanded": "false" }, "Show all " + rows.length + " " + noun);
    more.addEventListener("click", () => { rows.forEach((tr) => { tr.hidden = false; }); more.remove(); });
    return { rows, more };
  }
  // replaceChildren that skips null / false (replaceChildren(null) would print "null")
  function put(el) { el.replaceChildren.apply(el, Array.from(arguments).slice(1).flat(Infinity).filter((k) => k != null && k !== false)); return el; }

  // ------------------------------------------------------------------ recent searches (localStorage, try/catch)
  function recentList() {
    try {
      const v = JSON.parse(window.localStorage.getItem(RECENT_KEY) || "[]");
      return Array.isArray(v) ? v.filter((x) => x && (x.market === "us" ? US_TICKER_RE.test(x.symbol) : SYMBOL_RE.test(x.symbol))).slice(0, 8) : [];
    } catch (e) { return []; }
  }
  function saveRecent(sym, name, market) {
    const mk = market === "us" ? "us" : "nse";
    const entry = mk === "us" ? { symbol: sym, name: name || "", market: "us" } : { symbol: sym, name: name || "" };
    const next = [entry].concat(recentList().filter((x) => !(x.symbol === sym && (x.market === "us") === (mk === "us")))).slice(0, 8);
    try { window.localStorage.setItem(RECENT_KEY, JSON.stringify(next)); } catch (e) { /* storage blocked: this visit only */ }
    renderRecent();
  }
  function clearRecent() {
    try { window.localStorage.removeItem(RECENT_KEY); } catch (e) { /* nothing */ }
    renderRecent();
  }
  function recentChips(items, small) {
    return h("ul", { class: "az-chips" + (small ? " az-chips--small" : "") }, items.map((x) => h("li", null,
      h("button", { type: "button", class: "az-chip", onclick: () => (x.market === "us" ? go({ ticker: x.symbol, market: "us" }) : go({ symbol: x.symbol })), title: x.name || null },
        x.market === "us" ? h("i", { class: "az-chip__mk", text: "US" }) : null,
        h("b", { text: x.market === "us" ? x.symbol : baseSym(x.symbol) }), x.name ? h("span", { text: x.name.replace(/ (Limited|Ltd\.?|Inc\.?|Corporation|Corp\.?)$/i, "") }) : null))));
  }
  function renderRecent() {
    // the chips of the market shown first, then the other market's
    const all = recentList();
    const items = all.filter((x) => (x.market === "us") === isUS()).concat(all.filter((x) => (x.market === "us") !== isUS())).slice(0, 6);
    if (!E.recent) return;
    E.recent.hidden = !items.length;
    put(E.recent, h("span", { class: "eyebrow", text: "Recent" }), recentChips(items, true),
      items.length ? h("button", { type: "button", class: "linkbtn az-recent__clear", onclick: clearRecent, text: "Clear" }) : null);
  }

  // ------------------------------------------------------------------ typeahead (ARIA 1.2 combobox + listbox)
  const MATCH_WORD = { symbol: "NSE symbol", alias: "also known as", name: "name", prefix: "name starts with", symbol_prefix: "symbol starts with",
    ticker: "ticker", "name starts with": "name starts with", "ticker starts with": "ticker starts with" };
  function setExpanded(open) {
    E.q.setAttribute("aria-expanded", String(open));
    E.list.hidden = !open;
    if (!open) { Z.active = -1; E.q.removeAttribute("aria-activedescendant"); }
  }
  function renderList(q, rows) {
    Z.list = rows;
    Z.active = -1;
    E.q.removeAttribute("aria-activedescendant");
    if (!rows.length) {
      E.list.replaceChildren(h("li", { class: "az-opt az-opt--empty", role: "option", "aria-disabled": "true", id: "az-opt-none" },
        (isUS() ? "No US stock matches “" : "No NSE stock matches “") + q + "”. Press Enter to search anyway."));
      setExpanded(true);
      return;
    }
    E.list.replaceChildren.apply(E.list, rows.map((r, i) => {
      const li = h("li", { class: "az-opt", role: "option", id: "az-opt-" + i, "aria-selected": "false" },
        r.ticker ? h("span", { class: "az-opt__sym" }, h("b", { text: r.ticker }), h("span", { class: "suffix", text: " US" }))
          : h("span", { class: "az-opt__sym" }, h("b", { text: baseSym(r.symbol) }), h("span", { class: "suffix", text: ".NS" })),
        h("span", { class: "az-opt__name", text: r.name || "" }),
        h("span", { class: "az-opt__meta", text: [r.industry || r.sector, MATCH_WORD[r.match] || r.match].filter(Boolean).join(" · ") }));
      li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(i); });
      li.addEventListener("mousemove", () => { if (Z.active !== i) highlight(i); });
      return li;
    }));
    setExpanded(true);
  }
  function highlight(i) {
    Z.active = i;
    $$(".az-opt", E.list).forEach((li, k) => li.setAttribute("aria-selected", String(k === i)));
    const li = $("#az-opt-" + i);
    if (li) {
      E.q.setAttribute("aria-activedescendant", li.id);
      // keep the option visible inside the list without scrolling the page
      const L = E.list;
      if (li.offsetTop < L.scrollTop) L.scrollTop = li.offsetTop;
      else if (li.offsetTop + li.offsetHeight > L.scrollTop + L.clientHeight) L.scrollTop = li.offsetTop + li.offsetHeight - L.clientHeight;
    }
    else E.q.removeAttribute("aria-activedescendant");
  }
  function choose(i) {
    const r = Z.list[i];
    if (!r) return;
    E.q.value = (r.ticker || baseSym(r.symbol)) + " · " + (r.name || "");
    setExpanded(false);
    if (r.ticker) go({ ticker: r.ticker, market: "us" }); else go({ symbol: r.symbol });
  }
  async function suggest() {
    const q = E.q.value.trim();
    E.clear.hidden = !E.q.value;
    if (q.length < (isUS() ? 1 : 2)) { setExpanded(false); return; }
    const req = ++Z.searchReq;
    try {
      const { res, data } = await getJSON((isUS() ? "/api/us-search?q=" : "/api/search?q=") + encodeURIComponent(q) + "&limit=8");
      if (req !== Z.searchReq || document.activeElement !== E.q) return;
      if (!res.ok || !data) { setExpanded(false); return; }
      renderList(q, data.results || []);
    } catch (e) { if (req === Z.searchReq) setExpanded(false); }
  }
  E.q.addEventListener("input", () => { window.clearTimeout(Z.searchT); Z.searchT = window.setTimeout(suggest, 140); });
  E.q.addEventListener("focus", () => { if (E.q.value.trim().length >= 2 && Z.list.length) setExpanded(true); });
  E.q.addEventListener("blur", () => window.setTimeout(() => setExpanded(false), 120));
  E.q.addEventListener("keydown", (e) => {
    const open = !E.list.hidden && Z.list.length > 0;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (!open) { suggest(); return; }
      highlight(Z.active < Z.list.length - 1 ? Z.active + 1 : 0);
    } else if (e.key === "ArrowUp") {
      if (!open) return;
      e.preventDefault();
      highlight(Z.active > 0 ? Z.active - 1 : Z.list.length - 1);
    } else if (e.key === "Enter") {
      if (open && Z.active >= 0) { e.preventDefault(); choose(Z.active); }
    } else if (e.key === "Escape") {
      if (!E.list.hidden) { e.preventDefault(); setExpanded(false); }
      else if (E.q.value) { E.q.value = ""; E.clear.hidden = true; }
    } else if (e.key === "Tab") {
      setExpanded(false);
    }
  });
  E.clear.addEventListener("click", () => { E.q.value = ""; E.clear.hidden = true; setExpanded(false); E.q.focus(); });
  E.form.addEventListener("submit", (e) => {
    e.preventDefault();
    const raw = E.q.value.trim();
    if (!raw) { E.q.focus(); hint(isUS() ? "Type a US company name or ticker, like Apple or AAPL." : "Type a company name or an NSE symbol, like Reliance or TCS."); return; }
    setExpanded(false);
    if (isUS()) {
      const picked = raw.match(/^([A-Z][A-Z0-9.]{0,7}) · /);
      if (picked) { go({ ticker: picked[1], market: "us" }); return; }
      const t = usSym(raw.replace(/\s+/g, ""));
      // an exact ticker typed in capitals (AAPL, BRK.B) is analyzed as a ticker; anything else is a name search
      if (US_TICKER_RE.test(t) && raw === raw.toUpperCase() && !/\s/.test(raw)) { go({ ticker: t, market: "us" }); return; }
      go({ query: raw, market: "us" });
      return;
    }
    const sym = raw.toUpperCase().replace(/\s+/g, "");
    if (SYMBOL_RE.test(sym)) { go({ symbol: sym }); return; }
    const picked = raw.match(/^([A-Z0-9&-]{1,20}) · /);
    if (picked) { go({ symbol: picked[1] + ".NS" }); return; }
    if (raw.length < 2) { hint("Type at least 2 characters."); return; }
    go({ query: raw });
  });
  function hint(text) {
    if (!E.hint) return;
    E.hint.textContent = text;
    E.hint.classList.add("is-warn");
    window.setTimeout(() => { E.hint.textContent = HINT; E.hint.classList.remove("is-warn"); }, 3500);
  }

  // ------------------------------------------------------------------ routing (#analyze, #analyze/RELIANCE.NS)
  function marketOf(p) { return p.market || (p.ticker ? "us" : p.symbol ? "nse" : Z.market); }
  function go(p) {
    if (marketOf(p) === "us") {
      setMarket("us", true);
      if (p.ticker && US_TICKER_RE.test(p.ticker)) {
        const target = "#analyze/us/" + encSym(p.ticker);
        if (location.hash !== target) { location.hash = target; return; }    // hashchange -> show()
      }
      run(Object.assign({}, p, { market: "us" }));
      return;
    }
    setMarket("nse", true);
    if (p.symbol && SYMBOL_RE.test(p.symbol)) {
      const target = "#analyze/" + encSym(p.symbol) + hzSuffix(p.horizon || Z.hz);
      if (location.hash !== target) { location.hash = target; return; }    // hashchange -> show()
    }
    run(p);
  }
  function show(arg) {
    let sym = arg ? String(arg).trim() : "";
    const us = /^us(?:\/(.*))?$/i.exec(sym);
    if (us) {
      setMarket("us", true);
      const t = (us[1] || "").trim();
      if (!t) { if (!Z.job && (!Z.result || Z.result.kind !== "us-analysis")) renderEmpty(); return; }
      const up = usSym(t);
      if (US_TICKER_RE.test(up)) {
        if ((Z.result && Z.result.ticker === up) || (Z.job && Z.params && Z.params.ticker === up)) return;
        run({ ticker: up, market: "us" });
      } else if (!(Z.params && Z.params.query === t && (Z.job || Z.result))) run({ query: t, market: "us" });
      return;
    }
    const wasUS = !!(Z.result && Z.result.kind === "us-analysis") || (Z.job && Z.params && Z.params.market === "us");
    // #analyze/RELIANCE.NS/1y: the time frame rides along in the link (a bare link keeps the one picked)
    const tfm = HZ_TAIL.exec(sym);
    if (tfm) { sym = tfm[1]; setHz(tfm[2]); }
    setMarket("nse", true);
    if (wasUS) { stopPoll(); Z.result = null; }
    if (!sym) {
      if (wasUS || (!Z.result && !Z.job && !E.view.childNodes.length)) renderEmpty();
      return;
    }
    const up = sym.toUpperCase();
    if (SYMBOL_RE.test(up)) {
      if ((Z.result && Z.result.symbol === up && resultHz(Z.result) === Z.hz) || (Z.job && Z.params && Z.params.symbol === up && Z.params.horizon === Z.hz)) { if (Z.result && Z.result.symbol === up) syncHolding(); return; }
      run({ symbol: up });
    } else if (sym.length >= 2) {
      if (Z.params && Z.params.query === sym && (Z.job || Z.result)) return;
      run({ query: sym });
    }
  }

  // ------------------------------------------------------------------ jobs
  async function run(p, opts) {
    const o = opts || {};
    stopPoll();
    const us = marketOf(p) === "us";
    const body = { horizon: p.horizon || hzFor(us ? "us" : "nse") };
    if (us) { if (p.ticker) body.ticker = p.ticker; else body.query = p.query; } else if (p.symbol) body.symbol = p.symbol; else body.query = p.query;
    if (ok(p.target_pct)) body.target_pct = p.target_pct;
    Z.params = { market: us ? "us" : "nse", symbol: p.symbol || null, ticker: p.ticker || null, query: p.query || p.symbol || p.ticker, target_pct: p.target_pct, horizon: body.horizon };
    const req = ++Z.req;
    if (!o.quiet) {
      if (p.query && !p.symbol && !p.ticker) E.q.value = p.query;
      destroyChart();
      renderLoading(p.symbol || p.ticker || p.query);
    }
    try {
      const { res, data } = await getJSON(apiUrl(us ? "/api/us-analyze" : "/api/analyze"), { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) });
      if (req !== Z.req) return;
      if (!res.ok) {
        const msg = (data && data.error) || "The server answered HTTP " + res.status + ".";
        if (o.quiet && o.onError) { o.onError(msg); return; }
        renderError(res.status === 503 ? "The analysis is not available yet" : res.status === 400 ? "Check the name" : "The analysis could not start", msg, res.status, p);
        return;
      }
      if (data && (data.state === "done" || data.state === "error")) { finish(data, p, o); return; }   // hosted: inline
      Z.job = data.job_id;
      poll(req, p, o);
    } catch (err) {
      if (req !== Z.req) return;
      const msg = "Is the server still running? Locally: python3 app/server.py (" + (err.message || err) + ")";
      if (o.quiet && o.onError) { o.onError(msg); return; }
      renderError("Cannot reach the server", msg, 0, p);
    }
  }
  function stopPoll() { if (Z.poll) { window.clearTimeout(Z.poll); Z.poll = 0; } Z.job = null; }
  async function poll(req, p, o) {
    const id = Z.job;
    try {
      const { res, data } = await getJSON("/api/job/" + encodeURIComponent(id));
      if (req !== Z.req || id !== Z.job) return;
      if (!res.ok || !data) {
        Z.job = null;
        const msg = (data && data.error) || "HTTP " + res.status;
        if (o.quiet && o.onError) { o.onError(msg); return; }
        renderError("The analysis was lost", msg, res.status, p);
        return;
      }
      if (!o.quiet) updateProgress(data.progress || {});
      if (data.state === "done" || data.state === "error") { Z.job = null; finish(data, p, o); return; }
      Z.poll = window.setTimeout(() => poll(req, p, o), 300);
    } catch (err) {
      if (req !== Z.req) return;
      Z.job = null;
      if (o.quiet && o.onError) { o.onError(String(err.message || err)); return; }
      renderError("Cannot reach the local server", String(err.message || err), 0, p);
    }
  }
  function finish(job, p, o) {
    if (job.state === "error") {
      if (o.quiet && o.onError) { o.onError(job.error || "Unknown error"); return; }
      renderError("The analysis failed", job.error || "Unknown error", 500, p);
      return;
    }
    const r = job.result;
    if (o.quiet && o.onDone) { o.onDone(r); return; }
    if (!r) { renderError("The analysis returned nothing", "Empty result.", 500, p); return; }
    if (r.ok === false) {
      if (r.reason === "ambiguous") renderChoice(r);
      else if (r.reason === "not_found") renderNotFound(r);
      else renderError("No analysis for “" + (r.query || p.query || "") + "”", r.message || r.error || "The analysis did not finish.", 500, p);
      return;
    }
    if (r.kind === "us-analysis") showUSResult(r); else showResult(r);
  }

  // ------------------------------------------------------------------ states: empty, loading, error, choice, not found
  function setView() {
    destroyChart();
    if (window.NSEUSAnalyze) window.NSEUSAnalyze.destroy();
    E.view.replaceChildren.apply(E.view, Array.from(arguments).flat(Infinity).filter(Boolean));
  }
  function renderEmpty() {
    if (isUS()) { renderEmptyUS(); return; }
    const tries = [{ symbol: "RELIANCE.NS", name: "Reliance Industries" }, { symbol: "M&M.NS", name: "Mahindra & Mahindra" }];
    const sections = [
      ["Summary", "What the company does and what the page says about it, in a few lines"],
      ["Verdict", "Bullish, neutral or bearish, with how strongly the four readings agree"],
      ["How far could it go?", "The chance of touching +X% within a day to 3 months, from the history of stocks moving like this one"],
      ["Chart with SMC", "Order blocks, fair value gaps, structure breaks and liquidity on 1D, 60m and 15m"],
      ["Fundamentals", "Quarterly results from NSE filings, valuation against the sector, shareholding and pledges"],
      ["What analysts say", "How many brokerages are in favour and how many against, their targets and a short read of their reports"],
      ["News and big money", "Headlines with their tone, brokerage targets, institutional holdings, deals and insider filings"],
    ];
    setView(h("section", { class: "card az-empty", "aria-labelledby": "az-empty-title" },
      h("div", null,
        h("span", { class: "eyebrow", text: "One stock, every angle" }),
        h("h2", { class: "az-empty__title", id: "az-empty-title" }, "Type a name to see ", h("em", { text: "how far it could go" }), ", and what the chart, the results and the news say."),
        h("p", { class: "az-empty__lede", text: "The odds come from the stock's own volatility and twelve years of NSE history. Everything else is shown beside them and never changes them." }),
        h("div", { class: "az-empty__try" }, h("span", { class: "muted", text: "Try" }), recentChips(tries, false),
          h("button", { type: "button", class: "az-chip", onclick: () => { E.q.value = "tata motors"; go({ query: "tata motors" }); } }, h("b", { text: "tata motors" }), h("span", { text: "two listings" })))),
      h("ol", { class: "az-empty__list" }, sections.map((s) => h("li", null, h("b", { text: s[0] }), h("span", { text: s[1] })))),
      null));
  }
  function renderEmptyUS() {
    const sections = [
      ["Summary", "What the company does and what the page says about it, in a few lines"],
      ["How far could it go?", "The chance of touching +X% within a day to 3 months, from the stock's own two years of daily bars, with the S&P 500 as the base rate"],
      ["What analysts say", "In favour and against, from Nasdaq, Finviz, StockAnalysis (S&P Global), Zacks and headlines, with price targets"],
      ["Chart, technical and SEC fundamentals", "Daily candles with EMAs, trend and momentum, and the results filed with the SEC"],
      ["13F filers and news", "What Berkshire Hathaway and other notable funds held, and the latest Nasdaq headlines"],
    ];
    const chip = (t, name) => h("button", { type: "button", class: "az-chip", onclick: () => go({ ticker: t, market: "us" }) }, h("i", { class: "az-chip__mk", text: "US" }), h("b", { text: t }), h("span", { text: name }));
    setView(h("section", { class: "card az-empty", "aria-labelledby": "az-empty-title" },
      h("div", null,
        h("span", { class: "eyebrow", text: "US stocks · NYSE / Nasdaq · US dollars" }),
        h("h2", { class: "az-empty__title", id: "az-empty-title" }, "Type a US company or ticker to see ", h("em", { text: "what analysts say" }), " and how far it could go."),
        h("p", { class: "az-empty__lede", text: "The odds come from the stock's own daily history, not a forecast. Analysts, fundamentals, 13F filers and news are shown beside them and never change them." }),
        h("div", { class: "az-empty__try" }, h("span", { class: "muted", text: "Try" }),
          h("ul", { class: "az-chips" }, h("li", null, chip("AAPL", "Apple")), h("li", null, chip("NVDA", "NVIDIA")), h("li", null, chip("BRK.B", "Berkshire Hathaway"))))),
      h("ol", { class: "az-empty__list" }, sections.map((x) => h("li", null, h("b", { text: x[0] }), h("span", { text: x[1] }))))));
  }
  function renderLoading(what) {
    Z.started = Date.now();
    Z.stageIdx = -1;
    const stages = h("ol", { class: "az-stages" }, STAGES.map((s, i) => h("li", { class: "az-stage", id: "az-stage-" + i, "data-s": i === 0 ? "active" : "todo" },
      h("span", { class: "az-stage__dot", "aria-hidden": "true" }), h("span", { class: "az-stage__name", text: s }))));
    setView(h("section", { class: "card az-loading", "aria-labelledby": "az-loading-title", "aria-busy": "true" },
      h("div", { class: "progress__head" },
        h("h2", { class: "progress__title", id: "az-loading-title" }, h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")),
          "Analyzing " + (SYMBOL_RE.test(String(what).toUpperCase()) ? baseSym(String(what).toUpperCase()) : isUS() && US_TICKER_RE.test(String(what)) ? String(what) : "“" + what + "”")),
        h("span", { class: "progress__elapsed", id: "az-elapsed", text: "0.0 s" })),
      stages,
      h("p", { class: "progress__msg", id: "az-msg", text: "Starting…" }),
      h("p", { class: "progress__note", text: isUS() ? "A first look takes about 10-40 s: two years of daily bars, the SEC filings, five analyst sites and the 13F filings; later looks reuse them." : "The first look at a stock takes about 20-40 s because NSE's results filings (XBRL) are slow to download; later looks reuse them and take a few seconds." }),
      h("div", { class: "ghost-rows", "aria-hidden": "true" }, h("i"), h("i"), h("i"))));
    announce("Analysis started.");
  }
  function stageIndex(name) {
    const n = String(name || "").toLowerCase();
    const i = STAGES.findIndex((s) => s.toLowerCase() === n);
    if (i >= 0) return i;
    if (/search|match|name/.test(n)) return 0;
    if (/price|bar/.test(n)) return 1;
    if (/smc|structure/.test(n)) return STAGES.indexOf("SMC");
    if (/tech/.test(n)) return STAGES.indexOf("Technical");
    if (/odds|prob/.test(n)) return STAGES.indexOf("Odds");
    if (/fund|result|xbrl|share|sec /.test(n)) return STAGES.indexOf("Fundamentals");
    if (/news|headline/.test(n)) return STAGES.indexOf("News");
    const at = (x) => STAGES.indexOf(x);
    if (/analyst/.test(n)) return at("Analysts");
    if (/summary/.test(n)) return at("Summary");
    if (/13f|filer/.test(n)) return at("13F");
    if (/big|broker|deal|insider/.test(n)) return at("Big money");
    if (/verdict|done/.test(n)) return at("Verdict");
    return -1;
  }
  function updateProgress(p) {
    const idx = stageIndex(p.stage);
    if (!$(".az-loading")) return;
    if (idx >= 0) {
      STAGES.forEach((_, i) => {
        const li = $("#az-stage-" + i);
        if (li) li.dataset.s = i < idx ? "done" : i === idx ? "active" : "todo";
      });
      if (idx !== Z.stageIdx) { Z.stageIdx = idx; announce("Step " + (idx + 1) + " of " + STAGES.length + ": " + STAGES[idx] + "."); }
    }
    const count = p.total > 1 ? " · " + nf(0).format(p.done) + " of " + nf(0).format(p.total) : "";
    $("#az-msg").replaceChildren(h("b", { text: p.stage || "Working" }), (p.message ? " — " + p.message : "") + count);
    $("#az-elapsed").textContent = ((Date.now() - Z.started) / 1000).toFixed(1) + " s";
  }
  function renderError(title, text, status, p) {
    const retry = h("button", { class: "btn", type: "button", onclick: () => run(p || Z.params || {}) }, icon("retry"), "Try again");
    const extra = status === 503 ? h("p", { class: "state__text" }, "To explore the tab with sample data, start the server with ", h("code", { text: "python3 app/server.py --mock" }), isUS() ? " and analyze Apple (AAPL)." : " and analyze Reliance or M&M.") : null;
    setView(h("section", { class: "card state state--error", role: "alert" },
      h("div", { class: "state__icon state__icon--error" }, icon("x")),
      h("h2", { class: "state__title", text: title }),
      h("p", { class: "state__text", text: text }), extra,
      h("div", { class: "state__actions" }, retry, h("button", { class: "btn btn--ghost", type: "button", onclick: () => { E.q.focus(); E.q.select(); } }, "Search for another stock"))));
    announce(title + ". " + text);
  }
  function choiceList(rows) {
    return h("ul", { class: "az-choices" }, (rows || []).map((r) => h("li", null,
      h("button", { type: "button", class: "az-choice", onclick: () => (r.ticker ? go({ ticker: r.ticker, market: "us" }) : go({ symbol: r.symbol })) },
        r.ticker ? h("span", { class: "az-choice__sym" }, h("b", { text: r.ticker }), h("span", { class: "suffix", text: " US" }))
          : h("span", { class: "az-choice__sym" }, h("b", { text: baseSym(r.symbol) }), h("span", { class: "suffix", text: ".NS" })),
        h("span", { class: "az-choice__name" }, h("span", { text: r.name || "" }), r.note || r.industry || r.sector ? h("small", { text: [r.industry || r.sector, r.note].filter(Boolean).join(" · ") }) : null),
        h("span", { class: "alt__go", "aria-hidden": "true" }, icon("arrow"))))));
  }
  function renderChoice(r) {
    setView(h("section", { class: "card state", "aria-labelledby": "az-choice-title" },
      h("div", { class: "state__icon state__icon--warn" }, icon("info")),
      h("span", { class: "eyebrow", text: "More than one match" }),
      h("h2", { class: "state__title", id: "az-choice-title", text: "Which “" + (r.query || "") + "”?" }),
      h("p", { class: "state__text", text: r.message || (r.kind === "us-analysis" ? "This name matches more than one US stock. Choose one." : "This name matches more than one NSE stock. Choose one.") }),
      choiceList(r.alternatives)));
    const first = $(".az-choice");
    if (first) first.focus();
    announce("More than one match. " + (r.message || ""));
  }
  function renderNotFound(r) {
    const alts = r.alternatives || [];
    setView(h("section", { class: "card state", "aria-labelledby": "az-nf-title" },
      h("div", { class: "state__icon state__icon--warn" }, icon("alert")),
      h("span", { class: "eyebrow", text: "Not found" }),
      h("h2", { class: "state__title", id: "az-nf-title", text: (r.kind === "us-analysis" ? "No US stock matches “" : "No NSE stock matches “") + (r.query || "") + "”" }),
      h("p", { class: "state__text", text: r.message || (r.kind === "us-analysis" ? "Try the ticker (for example AAPL) or the full company name." : "Try the NSE symbol (for example SBIN) or the full company name.") }),
      alts.length ? h("div", null, h("span", { class: "eyebrow", text: "Closest names" }), choiceList(alts)) : null,
      h("p", { class: "state__text state__text--small", text: r.kind === "us-analysis" ? "US stocks listed on NYSE or Nasdaq are covered: the S&P 100 first, then every ticker registered with the SEC." : "Only NSE equities are covered (EQ, BE and BZ series). Renamed companies keep working under their new name, for example Zomato is now Eternal (ETERNAL)." }),
      h("div", { class: "state__actions" }, h("button", { class: "btn", type: "button", onclick: () => { E.q.focus(); E.q.select(); } }, icon("search"), "Search again"))));
    announce("Not found. " + (r.message || ""));
  }

  // ------------------------------------------------------------------ the result
  function showResult(r) {
    Z.result = r;
    saveRecent(r.symbol, r.name);
    const rhz = resultHz(r);
    if (rhz !== Z.hz && HZ_RE.test(rhz)) setHz(rhz);
    const target = "#analyze/" + encSym(r.symbol) + hzSuffix(rhz);
    if (location.hash !== target) { try { history.replaceState(null, "", target); } catch (e) { /* file:// */ } }
    document.title = baseSym(r.symbol) + " · " + hzLabel(rhz) + " · Analyze · NSE Stock Finder";
    const d = r.data || {};
    A.setSource(d.providers || [], d.delayed !== false, (d.notes || []).join(" "));
    if (!E.q.value || /^\s*$/.test(E.q.value) || E.q.value.indexOf(" · ") < 0) E.q.value = baseSym(r.symbol) + " · " + (r.name || "");
    const AN = window.NSEAnalysts;
    const anOpts = { money: (x, d) => inr(x, d), idPrefix: "az", market: "NSE" };
    const sumOpts = Object.assign({}, anOpts, { timeframe: (r.summary && r.summary.timeframe && r.summary.timeframe.label) || (r.timeframe && r.timeframe.label) || null });
    setView(h("div", { class: "az-grid" },
      headerCard(r), AN && r.summary && AN.finalCard ? AN.finalCard(r.summary, sumOpts) : null,
      AN && r.summary ? AN.summaryCard(r.summary, sumOpts) : null, timeframeCard(r),
      orderedCards(r, AN, anOpts),
      warningsCard(r), footCard(r)));
    syncHolding();
    loadChart(Z.interval || "1d");
    const head = $("#az-name");
    if (head) { try { head.focus({ preventScroll: true }); } catch (e) { head.focus(); } }
    const q = (r.odds && r.odds.query) || {};
    announce("Analysis of " + r.symbol + " for " + hzLabel(rhz) + ". " + (r.verdict ? "Overall " + r.verdict.label + ". " : "") +
      (ok(q.p_touch) ? upFirst(pWord(q.p_touch)) + " chance of touching +" + trimNum(q.pct) + "% within " + hzLabel(q.horizon) + "." : ""));
  }

  // the cards in the order the time frame reads them (engine: timeframe.order); fundamentals and news sit side by
  // side only when they are next to each other
  function orderedCards(r, AN, anOpts) {
    const make = {
      verdict: () => verdictCard(r), odds: () => oddsCard(r),
      analysts: () => (AN && r.analysts ? AN.analystsCard(r.analysts, anOpts) : null), outlook: () => outlookCard(r),
      chart: () => chartCard(r), technical: () => techCard(r), fundamentals: () => fundCard(r), news: () => newsCard(r),
      big_money: () => moneyCard(r), order_flow: () => flowCard(r),
    };
    const order = ((r.timeframe && r.timeframe.order) || DEFAULT_ORDER).filter((k) => make[k]);
    DEFAULT_ORDER.forEach((k) => { if (order.indexOf(k) < 0) order.push(k); });
    const seen = {};
    const keys = order.filter((k) => (seen[k] ? false : (seen[k] = true)));
    const iF = keys.indexOf("fundamentals"), iN = keys.indexOf("news");
    const paired = Math.abs(iF - iN) === 1;
    return keys.map((k) => {
      const el = make[k]();
      if (el && !paired && (k === "fundamentals" || k === "news")) el.classList.add("is-wide");
      return el;
    });
  }

  // "Your time frame" (DESIGN 10.12): what the page says for the time frame picked. Up to 3 months the chance comes
  // from the odds; 6 months and longer look ahead with scenarios (stated assumptions, never a chance); General shows
  // the near term and the long term side by side
  function scenarioTable(sc) {
    if (!sc || !sc.available) return h("p", { class: "muted", text: "No scenarios: " + ((sc && sc.reason) || "not available") + "." });
    const pct1 = (x) => (ok(x) ? (x > 0 ? "+" : x < 0 ? "−" : "") + nf(1).format(Math.abs(x)) + "%" : "—");
    const rows = (sc.cases || []).concat(sc.sector_case ? [sc.sector_case] : []);
    const yearly = sc.years >= 2;
    return h("div", { class: "table-scroll" }, h("table", { class: "az-scen" },
      h("caption", { class: "sr-only", text: "Price in " + sc.label + " under each scenario (assumptions, not forecasts)" }),
      h("thead", null, h("tr", null, h("th", { scope: "col", text: "Scenario" }), h("th", { scope: "col", class: "num", text: "Profit growth a year" }),
        h("th", { scope: "col", class: "num", text: "P/E" }), h("th", { scope: "col", class: "num", text: "Price in " + sc.label }),
        h("th", { scope: "col", class: "num", text: "Change" }), yearly ? h("th", { scope: "col", class: "num", text: "A year" }) : null)),
      h("tbody", null, rows.map((c) => h("tr", { class: "az-scen__" + c.key },
        h("th", { scope: "row", text: c.key === "sector" ? "At " + (c.index || "the sector") + "'s P/E" : c.label }),
        h("td", { class: "num", text: pct1(c.growth_pct) }), h("td", { class: "num", text: nf(1).format(c.pe) }),
        h("td", { class: "num" }, h("b", { text: inr(c.price) })),
        h("td", { class: "num " + dirClass(c.return_pct), text: pct1(c.return_pct) }),
        yearly ? h("td", { class: "num " + dirClass(c.yearly_pct), text: pct1(c.yearly_pct) }) : null)))));
  }
  function timeframeCard(r) {
    const tf = r.timeframe;
    if (!tf) return null;
    const label = tf.label || hzLabel(tf.key);
    const general = tf.kind === "general", long = tf.kind === "long";
    const title = general ? "Your time frame: General (near and long term)" : "Your time frame: " + label;
    if (tf.available === false) return card("az-tfc", "az-tfc-title", [cardHead("az-tfc-title", title), unavailable(tf, "The time-frame reading is")]);
    const O = window.NSEOutlook;
    const list = (pts) => (O ? O.reasonList(pts) : h("ul", null, pts.map((x) => h("li", { text: x.text }))));
    const pts = (tf.points || []).filter((x) => x && x.text);
    const sc = tf.scenarios;
    // the table shows the three cases: the list keeps what moves them
    const drivers = (g) => pts.filter((x) => (g ? x.group === g : true) && !/^case_/.test(x.key || ""));
    const scenNote = sc && sc.note ? h("p", { class: "az-small", text: sc.note }) : null;
    const longPart = (head) => h("div", { class: "az-tfc__long" },
      head ? h("h3", { class: "az-h3", text: head }) : null,
      sc && sc.available && !general ? h("p", { class: "az-lede", text: sc.text }) : null,
      scenarioTable(sc), list(drivers(general ? "long" : null)), scenNote);
    let body;
    if (general) {
      body = h("div", { class: "az-two" },
        h("div", null, h("h3", { class: "az-h3", text: "Near term (the next month, from history)" }), list(pts.filter((x) => x.group === "near"))),
        longPart("Long term (the next " + ((sc && sc.label) || "3 years") + ", scenarios)"));
    } else if (long) {
      body = longPart(null);
    } else {
      body = list(pts);
    }
    return card("az-tfc", "az-tfc-title", [
      cardHead("az-tfc-title", title,
        h("span", { class: "badge " + (long ? "badge--warn" : "badge--accent"), text: long ? "Scenarios, not chances" : general ? "Chances + scenarios" : "Chances from history" }),
        long ? "Looking ahead: the odds reach 3 months at most, so this time frame works the company's own profit growth and P/E through to a price, as stated assumptions."
          : general ? "No single time frame: the next month from history and the next 3 years as scenarios, with the verdict weighing all four readings evenly."
            : "What the odds, the chart and the news say for " + label + "."),
      tf.text && !long ? h("p", { class: "az-lede az-tfc__lede", text: tf.text }) : null,
      long && tf.leans_on ? h("p", { class: "az-small", text: "The verdict for " + label + " leans on " + tf.leans_on + "." }) : null,
      body,
      h("p", { class: "az-small", text: tf.note || "" })]);
  }

  // "Your holding" strip (docs/design/holdings.md §7): holdings.js sets window.NSEHoldingContext = {id, alias, symbol,
  // qty, avg_price} before opening #analyze/<SYMBOL>; it is shown for that symbol only and dropped for any other
  function syncHolding() {
    const old = $("#az-holding");
    if (old) old.remove();
    const r = Z.result, c = window.NSEHoldingContext;
    if (!r || !r.symbol || r.kind === "us-analysis" || !c) return;
    if (c.symbol !== r.symbol) { window.NSEHoldingContext = null; return; }
    const grid = $(".az-grid", E.view);
    const last = r.price && r.price.last;
    if (!grid || !ok(c.qty) || !ok(c.avg_price)) return;
    const pnl = ok(last) ? (last - c.avg_price) * c.qty : null;
    const pct = ok(last) && c.avg_price > 0 ? (last / c.avg_price - 1) * 100 : null;
    const cls = dirClass(pnl);
    grid.prepend(h("section", { class: "card az-holding", id: "az-holding", "aria-label": "Your holding in " + baseSym(r.symbol) },
      h("div", { class: "az-holding__id" }, h("span", { class: "eyebrow", text: "Your holding" }), h("b", { class: "az-holding__alias", text: c.alias || "Portfolio" })),
      h("dl", { class: "az-holding__kv" },
        h("div", null, h("dt", { text: "Quantity" }), h("dd", { class: "num", text: plural(c.qty, "share") })),
        h("div", null, h("dt", { text: "Avg buy" }), h("dd", { class: "num", text: inr(c.avg_price) })),
        h("div", null, h("dt", { text: ok(last) ? "P&L at " + inr(last) : "P&L" }),
          h("dd", { class: "num " + cls, text: ok(pnl) ? A.inrSigned(pnl) + " (" + pctTxt(pct) + ")" : "—" }))),
      h("a", { class: "btn btn--ghost btn--sm az-holding__back", href: "#holdings/" + encodeURIComponent(c.id) }, icon("arrow"), h("span", { text: "Back to " + (c.alias || "the portfolio") }))));
  }

  // the US page (us-analyze.js); the odds question re-runs the analysis quietly for a move outside the grid
  function showUSResult(r) {
    Z.result = r;
    saveRecent(r.ticker, r.name, "us");
    const target = "#analyze/us/" + encSym(r.ticker);
    if (location.hash !== target) { try { history.replaceState(null, "", target); } catch (e) { /* file:// */ } }
    document.title = r.ticker + " · Analyze (US) · NSE Stock Finder";
    if (!E.q.value || E.q.value.indexOf(" · ") < 0) E.q.value = r.ticker + " · " + (r.name || "");
    const d = r.data || {};
    A.setSource(d.providers || [], true, (d.notes || []).join(" "));
    setView();
    if (!window.NSEUSAnalyze) { E.view.replaceChildren(h("p", { class: "muted", text: "The US analysis screen did not load (static/us-analyze.js)." })); return; }
    window.NSEUSAnalyze.render(r, {
      view: E.view,
      go: (p) => go(Object.assign({ market: "us" }, p)),
      ask: (p, onDone, onError) => run(Object.assign({ market: "us" }, p), { quiet: true, onDone, onError }),
    });
    const head = $("#az-name");
    if (head) { try { head.focus({ preventScroll: true }); } catch (e) { head.focus(); } }
  }

  // header: name, symbol, sector, price, change, 52-week position
  function headerCard(r) {
    const p = r.price || {};
    const cls = dirClass(p.change);
    const pos = ok(p.position_52w) ? p.position_52w : ok(p.last) && ok(p.low_52w) && ok(p.high_52w) && p.high_52w > p.low_52w ? (p.last - p.low_52w) / (p.high_52w - p.low_52w) : null;
    const range = ok(pos) ? h("div", { class: "az-52w" },
      h("div", { class: "az-52w__labels" }, h("span", null, "52-week low ", h("b", { text: inr(p.low_52w) })), h("span", null, "high ", h("b", { text: inr(p.high_52w) }))),
      h("div", { class: "az-52w__track", role: "img", "aria-label": "Last price " + inr(p.last) + " is " + Math.round(pos * 100) + "% of the way from the 52-week low to the high" },
        h("i", { class: "az-52w__fill", style: { width: Math.max(0, Math.min(100, pos * 100)) + "%" } }),
        h("i", { class: "az-52w__mark", style: { left: Math.max(0, Math.min(100, pos * 100)) + "%" } })),
      h("p", { class: "az-52w__note", text: ok(p.from_52w_high_pct) ? (p.from_52w_high_pct >= 0 ? "At the 52-week high" : pctTxt(p.from_52w_high_pct, 1) + " from the 52-week high") + " · " + Math.round(pos * 100) + "% of the way up the year's range" : "" })) : null;
    const st = r.market || {};
    const asOf = p.as_of ? (String(p.as_of).slice(11, 16) === "15:30" || st.state !== "open" ? "Close " + dayLabel(p.as_of) : "Delayed · " + timeLabel(p.as_of) + " IST") : "";
    const alts = (r.alternatives || []).filter((x) => x && x.symbol && x.symbol !== r.symbol);
    return h("section", { class: "card az-head", "aria-labelledby": "az-name" },
      h("div", { class: "az-head__id" },
        h("div", { class: "hero__eyebrow" }, h("span", { class: "eyebrow", text: "Stock analysis" }),
          r.industry ? h("span", { class: "badge", text: r.industry }) : null,
          st.state === "holiday" ? h("span", { class: "badge badge--plan" }, icon("calendar"), "NSE closed today" + (st.next_session_date ? " · next session " + dayLabel(st.next_session_date) : "")) : null),
        h("h2", { class: "az-head__name", id: "az-name", tabindex: "-1" }, r.name || r.symbol),
        h("p", { class: "az-head__sym" }, h("b", { text: baseSym(r.symbol) }), h("span", { class: "suffix", text: ".NS" }), r.isin ? h("span", { class: "muted", text: " · ISIN " + r.isin }) : null),
        alts.length ? h("p", { class: "az-head__also" }, h("span", { class: "muted", text: "Also matched: " }),
          alts.slice(0, 4).map((x, i) => [i ? ", " : "", h("button", { type: "button", class: "linkbtn", onclick: () => go({ symbol: x.symbol }), title: x.name || null, text: baseSym(x.symbol) })])) : null),
      h("div", { class: "az-head__px" },
        h("div", { class: "az-head__price" }, inr(p.last)),
        h("div", { class: "az-head__chg chg-arrow " + cls }, signed(p.change, 2) + " (" + pctTxt(p.change_pct) + ")"),
        h("div", { class: "az-head__asof", text: [asOf, p.provider ? providerName(p.provider) + ", delayed" : ""].filter(Boolean).join(" · ") })),
      range);
  }

  // verdict: label, agreement, four pillar bars with weights, the honesty line
  function verdictCard(r) {
    const v = r.verdict || {};
    const pil = v.pillars || {};
    const agree = ok(v.agreement) ? v.agreement : null;
    const level = v.agreement_label || (agree == null ? "" : agree < 35 ? "Low" : agree <= 65 ? "Medium" : "High");
    const label = v.label || "Neutral";
    const tone = label === "Bullish" ? "up" : label === "Bearish" ? "down" : "flat";
    const info = h("button", { type: "button", class: "az-info", "aria-label": "What agreement means" }, icon("info"));
    withTip(info, "Agreement", v.agreement_help || AGREE_HELP);
    const rows = PILLARS.map(([key, name]) => {
      const pv = pil[key] || {};
      const block = r[key] || {};
      const s = ok(pv.score) ? pv.score : null;
      const w = ok(pv.weight) ? pv.weight : null;
      const lab = block.label || "";
      const lo = s == null ? 50 : Math.min(50, s), hi = s == null ? 50 : Math.max(50, s);
      return h("li", { class: "pillar" + (s == null ? " pillar--none" : "") },
        h("span", { class: "pillar__name" }, h("b", { text: name }), w != null ? h("span", { class: "muted", text: Math.round(w * 100) + "%" }) : null),
        h("span", { class: "pillar__bar", role: "img", "aria-label": name + (s == null ? ": no data" : ": " + Math.round(s) + " of 100, " + (lab || (s >= 55 ? "positive" : s <= 45 ? "negative" : "neutral")) + ", weight " + Math.round((w || 0) * 100) + "%") },
          h("i", { class: "pillar__mid", "aria-hidden": "true" }),
          s == null ? null : h("i", { class: "pillar__fill pillar__fill--" + scoreTone(s), style: { left: lo + "%", width: Math.max(0.8, hi - lo) + "%" } })),
        h("span", { class: "pillar__val" }, s == null ? h("span", { class: "muted", text: "no data" }) : [h("b", { text: String(Math.round(s)) }), lab ? h("small", { text: lab }) : null]));
    });
    const missing = PILLARS.filter(([k]) => !pil[k] || !ok(pil[k].score)).map((x) => x[1]);
    const weights = PILLARS.filter(([k]) => pil[k] && ok(pil[k].weight)).map(([k, n]) => n.toLowerCase() + " " + Math.round(pil[k].weight * 100) + "%").join(", ");
    const textExtra = v.text && !/^overall\b/i.test(v.text) ? v.text : null;
    const whyNot = PILLARS.filter(([k]) => pil[k] && !ok(pil[k].score) && pil[k].why_not).map(([k, n]) => n + ": " + pil[k].why_not);
    return card("az-verdict", "az-verdict-title", [
      cardHead("az-verdict-title", "Verdict", h("span", { class: "badge", text: v.horizon === "general" ? "General view" : "for " + hzLabel(v.horizon || "1w") })),
      h("div", { class: "az-verdict__body" },
        h("div", { class: "az-verdict__left" },
          h("div", { class: "az-verdict__main" },
            h("div", { class: "az-verdict__label az-tone--" + tone }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), label),
            h("p", { class: "az-verdict__line" }, "Overall: ", h("b", { text: label }), v.lean ? " (" + v.lean + ")" : "", " · agreement ",
              h("b", { text: level }), agree != null ? " (" + agree + "/100)" : "", " ", info)),
          h("p", { class: "az-honesty" }, icon("shield"), h("span", { text: v.honesty || "The probabilities come from price history only; the verdict adds the other pillars but never changes the odds." })),
          h("p", { class: "az-small az-footnote", text: v.footnote || FOOTNOTE })),
        h("div", { class: "az-verdict__right" },
          h("ul", { class: "pillars", "aria-label": "The four readings, 0 to 100 (50 is neutral)" }, rows),
          h("div", { class: "pillars__scale", "aria-hidden": "true" }, h("span", null, "0", h("i", { text: " · negative" })), h("span", { text: "50" }), h("span", null, h("i", { text: "positive · " }), "100")),
          weights ? h("p", { class: "az-small", text: "Weights for " + (v.horizon === "general" ? "the general view" : hzLabel(v.horizon || "1w")) + ": " + weights + "." + (missing.length ? " " + missing.join(" and ") + " had no data, so " + (missing.length > 1 ? "their weights are" : "its weight is") + " spread over the rest." : "") }) : null,
          whyNot.length ? h("p", { class: "az-small", text: "No data because " + whyNot.join("; ") + "." }) : null,
          v.conflict ? h("p", { class: "az-small az-conflict" }, icon("alert"), h("span", { text: v.conflict })) : null,
          textExtra ? h("p", { class: "az-small", text: textExtra }) : null)),
    ]);
  }

  // ------------------------------------------------------------------ odds: question, heatmap, upside line, close / downside
  function gridCell(odds, kind, hz, pct) {
    const rows = (odds[kind] || {})[hz] || [];
    return rows.find((x) => Math.abs(x.pct - pct) < 1e-9) || null;
  }
  function answerFromGrid(odds, pct, hz) {
    const t = gridCell(odds, "touch_up", hz, pct);
    if (!t) return null;
    const c = gridCell(odds, "close_up", hz, pct);
    const close = ok(odds.close) ? odds.close : (Z.result && Z.result.price && Z.result.price.last);
    const hzInfo = (odds.horizons || []).find((x) => x.key === hz) || {};
    return { pct, horizon: hz, p_touch: t.p, p_close: c ? c.p : null, band: t.band || null, price: ok(close) ? Math.round(close * (1 + pct / 100) * 100) / 100 : null, cases: hzInfo.cases || null };
  }
  // levels by time frame (method V) and the long-term record (DESIGN §10.11): beside the verdict, never a vote
  function outlookCard(r) {
    const o = r.outlook, O = window.NSEOutlook;
    if (!o || !O) return null;
    const title = "Levels and long term (from the past, not a forecast)";
    if (o.available === false && !o.long_term) return card("az-outlook", "az-outlook-title", [cardHead("az-outlook-title", title), unavailable(o, "Levels and the long-term record are")]);
    const lev = o.levels || {};
    const left = h("div", null,
      h("div", { class: "az-sub__head" }, h("h3", { class: "az-h3", text: "Price levels by time frame" })),
      O.nearPart(lev, [lev.text, o.target_reach && o.target_reach.text]));
    const right = h("div", null,
      h("div", { class: "az-sub__head" }, h("h3", { class: "az-h3", text: "Long term (years)" })),
      O.longPart(o.long_term), (o.long_term && o.long_term.note) ? h("p", { class: "az-small", text: o.long_term.note }) : null);
    return card("az-outlook", "az-outlook-title", [
      cardHead("az-outlook-title", title, null, "What level half (and one in five) of similar past cases touched within 1 week, 1 month and 3 months, and the stock's record over years with its reasons."),
      h("div", { class: "az-two" }, left, right),
      h("p", { class: "az-small", text: [lev.note, o.note].filter(Boolean).join(" ") })]);
  }
  function oddsCard(r) {
    const o = r.odds || {};
    if (!o.available) {
      return card("az-odds", "az-odds-title", [cardHead("az-odds-title", "How far could it go? (from history, not a forecast)"), unavailable(o, "The odds are")]);
    }
    const q = o.query || {};
    const pctIn = h("input", { id: "az-ask-pct", class: "az-ask__pct", inputmode: "decimal", autocomplete: "off", value: trimNum(ok(q.pct) ? q.pct : 5, 2), "aria-label": "Move in percent", "aria-describedby": "az-ask-err" });
    const hzSel = h("select", { id: "az-ask-hz", class: "az-ask__hz", "aria-label": "Within" },
      ODDS_HZ.map((k) => h("option", { value: k, selected: k === (q.horizon || "1w") ? "selected" : null, text: HZ[k] })));
    const err = h("p", { class: "field__error", id: "az-ask-err", role: "alert" });
    const form = h("form", { class: "az-ask", id: "az-ask", novalidate: true },
      h("span", { class: "az-ask__q" }, "Will it go up by "),
      h("span", { class: "input input--suffix input--small az-ask__box" }, pctIn, h("span", { class: "input__affix", "aria-hidden": "true", text: "%" })),
      h("span", { class: "az-ask__q" }, " in "),
      h("span", { class: "input input--select az-ask__sel" }, hzSel),
      h("span", { class: "az-ask__q" }, "?"),
      h("button", { class: "btn btn--accent az-ask__go", type: "submit" }, "Ask"));
    form.addEventListener("submit", (e) => { e.preventDefault(); ask(); });
    hzSel.addEventListener("change", () => ask());
    const answer = h("div", { class: "az-answer", id: "az-answer", "aria-live": "polite" });
    const kids = [
      cardHead("az-odds-title", "How far could it go? (from history, not a forecast)", null,
        "From " + (r.name || r.symbol) + "'s volatility now, read against " + (o.calibration && o.calibration.stocks ? o.calibration.stocks + " NSE stocks" : "pooled NSE history") + ". SMC, news and fundamentals do not change these numbers."),
      o.horizon_note ? h("p", { class: "az-odds__stop" }, icon("info"), h("span", { text: o.horizon_note })) : null,
      h("div", { class: "az-odds__grid" },
        h("div", { class: "az-odds__q" }, form, err, answer),
        h("div", { class: "az-odds__heat" }, heatmapBlock(o, "touch_up", "Chance of touching each level within the period (any daily high counts)", true))),
      upsideBlock(o, r),
      closeDownBlock(o),
      methodLine(o),
    ];
    const c = card("az-odds", "az-odds-title", kids);
    renderAnswer(answer, o, q.pct != null ? q : answerFromGrid(o, 5, "1w"), r);
    return c;
  }
  function renderAnswer(box, o, q, r) {
    if (!box) return;
    if (!q || !ok(q.p_touch)) { box.replaceChildren(h("p", { class: "muted", text: "No answer for that question yet." })); return; }
    const name = (r && r.name) || "this stock";
    const hz = q.horizon || "1w";
    const base = o.base_rate || {};
    const atr = ok(o.atr_pct) ? o.atr_pct : null;
    const hzInfo = (o.horizons || []).find((x) => x.key === hz) || {};
    const cases = ok(q.cases) ? q.cases : hzInfo.cases;
    const conf = (o.confidence_upside || {})[hz] || {};
    const lines = [];
    // method doc 5.4, exact wording
    if (atr != null && cases) {
      lines.push(h("p", { class: "az-answer__line", text: q.headline || ("Stocks moving like " + name.replace(/ Ltd\.?$/, "") + " does now (about " + trimNum(atr, 1) + "% a day) traded at least +" + trimNum(q.pct, 2) + "% higher within " + hzLabel(hz) + " in " + pWord(q.p_touch).replace(/^about /, "") + " of " + nf(0).format(cases) + " past cases.") }));
    }
    const rng = pRange(q.band);
    if (rng) lines.push(h("p", { class: "az-answer__line az-answer__line--muted", text: "Forecasts like this came true " + rng + " of the time (" + ((o.calibration && o.calibration.years) || "2016-2026") + ", " + ((o.calibration && o.calibration.stocks) || 152) + " NSE stocks)." }));
    if (q.p_touch < 0.2 && ok(conf["50"])) {
      lines.push(h("p", { class: "az-answer__line az-answer__line--warn" }, icon("alert"), h("span", { text: "+" + trimNum(q.pct, 2) + "% in " + hzLabel(hz) + " is a stretch for this stock: it happened in " + pWord(q.p_touch) + " of similar cases. About +" + trimNum(conf["50"], 1) + "% is a 50/50 move." })));
    }
    if (q.pct >= 5 && (hz === "1w" || hz === "1d")) {
      lines.push(h("p", { class: "az-answer__line az-answer__line--muted", text: "An 80% chance of +5% in one week has appeared in only about 1 in 1,000 past stock-weeks, all in crash-level volatility. Be wary of anyone promising it." }));
    }
    if (q.note || hz === "3m") lines.push(h("p", { class: "az-answer__line az-answer__line--muted", text: q.note || "3-month numbers are probably optimistic: built from stocks that are still listed today." }));
    // the base rate of the question asked (the engine's query.base_rate), else the block's +5% in a week
    const baseText = (q.base_rate && q.base_rate.text) || base.text || (ok(base.touch_5pct_1w) ? (base.label ? upFirst(base.label) : "A typical NIFTY 50 stock") + ": " + pWord(base.touch_5pct_1w) + " for +5% within a week." : null);
    const closePart = ok(q.p_close) ? "; " + pWord(q.p_close) + " of closing " + (HZ_SPAN[hz] || hzLabel(hz)) + " at or above it" : "";
    put(box,
      h("div", { class: "az-answer__hero" },
        h("div", { class: "az-answer__p" }, h("small", { text: q.p_touch < 0.03 ? "under" : q.p_touch > 0.97 ? "over" : "about" }),
          q.p_touch < 0.03 ? "3%" : q.p_touch > 0.97 ? "97%" : Math.round(q.p_touch * 100) + "%"),
        h("p", { class: "az-answer__what" }, "chance of touching ", h("b", { text: "+" + trimNum(q.pct, 2) + "%" }), ok(q.price) ? " (" + inr(q.price) + ")" : "", " at some point within ", h("b", { text: hzLabel(hz) }), closePart + ".")),
      baseText ? h("p", { class: "az-answer__base" }, h("span", { class: "eyebrow", text: "Base rate" }), h("span", { text: baseText })) : null,
      ...lines);
  }
  function ask() {
    const r = Z.result;
    if (!r || !r.odds) return;
    const err = $("#az-ask-err");
    const raw = ($("#az-ask-pct").value || "").replace(/[%\s,]/g, "");
    const pct = Number(raw);
    const hz = $("#az-ask-hz").value;
    if (!raw || !isFinite(pct) || pct <= 0 || pct > 50) { err.textContent = "Type a move from 0.1% to 50%."; $("#az-ask-pct").setAttribute("aria-invalid", "true"); return; }
    err.textContent = "";
    $("#az-ask-pct").removeAttribute("aria-invalid");
    const box = $("#az-answer");
    const local = answerFromGrid(r.odds, pct, hz);
    markHeat(pct, hz);
    if (local) {
      // the same method V numbers the server already sent for this cell
      r.odds.query = Object.assign({}, local, { text: null });
      renderAnswer(box, r.odds, local, r);
      syncHorizon(r.odds, hz);
      return;
    }
    box.classList.add("is-busy");
    box.setAttribute("aria-busy", "true");
    const req = ++Z.askReq;
    const status = h("p", { class: "az-answer__busy", role: "status" }, h("span", { class: "loader loader--sm", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), "Working out +" + trimNum(pct, 2) + "% in " + hzLabel(hz) + " from the history tables…");
    box.prepend(status);
    run({ symbol: r.symbol, target_pct: pct, horizon: hz }, {
      quiet: true,
      onDone: (res) => {
        if (req !== Z.askReq) return;
        box.classList.remove("is-busy");
        box.removeAttribute("aria-busy");
        if (!res || res.ok === false || !res.odds || !res.odds.query) { status.textContent = "Could not answer that question: " + ((res && res.message) || "no odds in the answer") + "."; return; }
        // only the odds: the verdict, the summary and the time-frame card follow the time frame picked at the top
        const note = Z.result.odds && Z.result.odds.horizon_note;
        Z.result.odds = res.odds;
        if (note && !res.odds.horizon_note) Z.result.odds.horizon_note = note;
        renderAnswer(box, res.odds, res.odds.query, Z.result);
        syncHorizon(res.odds, res.odds.query.horizon || hz);
      },
      onError: (msg) => {
        if (req !== Z.askReq) return;
        box.classList.remove("is-busy");
        box.removeAttribute("aria-busy");
        status.textContent = "Could not answer that question: " + msg;
      },
    });
  }
  function heatColumns(o, kind) {
    const set = new Set();
    (o.horizons || []).forEach((hzo) => (((o[kind] || {})[hzo.key]) || []).forEach((c) => set.add(c.pct)));
    return Array.from(set).sort((a, b) => a - b);
  }
  function heatmapBlock(o, kind, caption, main) {
    const cols = heatColumns(o, kind);
    const hzs = (o.horizons || []).filter((x) => ((o[kind] || {})[x.key] || []).length);
    if (!cols.length || !hzs.length) return null;
    const q = o.query || {};
    const sign = kind === "touch_down" ? "−" : "+";
    const verb = kind === "touch_down" ? "dip to" : kind === "close_up" ? "close at or above" : "touch";
    const table = h("table", { class: "heat" + (main ? " heat--main" : ""), id: main ? "az-heat" : null },
      h("caption", { text: caption }),
      h("thead", null, h("tr", null, h("th", { scope: "col", class: "heat__corner" }, h("span", { class: "hz-long", text: "Within" })),
        cols.map((c) => h("th", { scope: "col", text: (c === 0 && kind === "close_up" ? "" : sign) + trimNum(c, 2) + "%" })))),
      h("tbody", null, hzs.map((hzo) => h("tr", null, h("th", { scope: "row" }, h("span", { class: "hz-long", text: hzo.label || hzLabel(hzo.key) }), h("span", { class: "hz-short", "aria-hidden": "true", text: hzo.key })),
        cols.map((c) => {
          const cell = ((o[kind] || {})[hzo.key] || []).find((x) => Math.abs(x.pct - c) < 1e-9);
          if (!cell) return h("td", { class: "heat__na" }, h("span", { "aria-hidden": "true", text: "·" }), h("span", { class: "sr-only", text: "not computed" }));
          const td = h("td", { class: "heat__c heat-" + heatBin(cell.p) + (main && q.horizon === hzo.key && Math.abs((q.pct || 0) - c) < 1e-9 ? " is-q" : ""),
            "data-hz": hzo.key, "data-pct": String(c) }, pCell(cell.p));
          const rng = pRange(cell.band);
          const level = ok(o.close) ? " (" + inr(o.close * (kind === "touch_down" ? 1 - c / 100 : 1 + c / 100)) + ")" : "";
          withTip(td, pCell(cell.p) + " · " + sign + trimNum(c, 2) + "% within " + (hzo.label || hzLabel(hzo.key)),
            upFirst(pWord(cell.p)) + " chance to " + verb + " " + sign + trimNum(c, 2) + "%" + level + "." + (rng ? " Forecasts like this came true " + rng + " of the time." : "") + (main ? " Click to ask this question." : ""));
          if (main) td.addEventListener("click", () => { $("#az-ask-pct").value = trimNum(c, 2); $("#az-ask-hz").value = hzo.key; ask(); });
          return td;
        })))));
    const legend = h("ul", { class: "heat-legend", "aria-label": "Colour key" },
      ["under 5%", "5-15%", "15-30%", "30-50%", "50-70%", "70% or more"].map((t, i) => h("li", null, h("span", { class: "heat-sw heat-" + i }), t)));
    return h("div", { class: "heat-wrap" }, h("div", { class: "table-scroll heat-scroll" }, table), main ? legend : null);
  }
  function markHeat(pct, hz) {
    $$("#az-heat td.is-q").forEach((td) => td.classList.remove("is-q"));
    const td = $("#az-heat td[data-hz='" + hz + "'][data-pct='" + String(pct) + "']");
    if (td) td.classList.add("is-q");
  }
  function upsideBlock(o, r) {
    const conf = o.confidence_upside || {};
    const hzs = (o.horizons || []).filter((x) => conf[x.key]);
    if (!hzs.length) return null;
    const q = o.query || {};
    const sel = conf[q.horizon || "1w"] || conf[hzs[0].key];
    const selHz = conf[q.horizon || "1w"] ? (q.horizon || "1w") : hzs[0].key;
    const sentence = sel ? upsideSentence(sel) : "";
    const last = r.price && r.price.last;
    const cell = (v) => h("td", null, h("b", { text: "+" + trimNum(v, 1) + "%" }), ok(last) ? h("small", { text: inr(last * (1 + v / 100), 0) }) : null);
    return h("div", { class: "az-upside" },
      h("h3", { class: "az-h3", text: "Upside at 80 / 50 / 20% confidence" }),
      h("p", { class: "az-upside__line", id: "az-upside-line" }, h("span", { class: "muted", text: hzLabel(selHz) + ": " }), sentence),
      tableScroll(h("table", { class: "mini-table az-upside__table" },
        h("caption", { class: "sr-only", text: "The move reached by 4 in 5, 1 in 2 and 1 in 5 similar cases, by horizon" }),
        h("thead", null, h("tr", null, h("th", { scope: "col", text: "Within" }), h("th", { scope: "col", text: "4 in 5 reached" }), h("th", { scope: "col", text: "1 in 2" }), h("th", { scope: "col", text: "1 in 5" }), h("th", { scope: "col", text: "1 in 2 dipped" }))),
        h("tbody", null, hzs.map((x) => { const c = conf[x.key]; return h("tr", null, h("th", { scope: "row", text: x.label || hzLabel(x.key) }), cell(c["80"]), cell(c["50"]), cell(c["20"]), h("td", { text: ok(c.dip_50) ? "−" + trimNum(c.dip_50, 1) + "%" : "—" })); })))));
  }
  // method doc 5.4, exact wording
  function upsideSentence(c) {
    return "4 in 5 similar cases reached at least +" + trimNum(c["80"], 1) + "% · 1 in 2 reached +" + trimNum(c["50"], 1) + "% · 1 in 5 reached +" + trimNum(c["20"], 1) + "%" +
      (ok(c.dip_50) ? " · and 1 in 2 dipped at least −" + trimNum(c.dip_50, 1) + "% along the way." : ".");
  }
  function directionText(o, hz) {
    const dir = o.direction || {};
    const p = ok(dir[hz]) ? dir[hz] : (gridCell(o, "close_up", hz, 0) || {}).p;
    return ok(p) ? "Ending " + (HZ_SPAN[hz] || hzLabel(hz)) + " higher: " + pWord(p) + ", close to a coin flip. None of the methods we tested could call the direction better than that." : null;
  }
  // the upside line and the direction line follow the horizon of the question
  function syncHorizon(o, hz) {
    const c = (o.confidence_upside || {})[hz];
    const line = $("#az-upside-line");
    if (line && c) put(line, h("span", { class: "muted", text: hzLabel(hz) + ": " }), upsideSentence(c));
    const d = $("#az-dir");
    const t = directionText(o, hz);
    if (d && t) d.textContent = t;
  }
  function closeDownBlock(o) {
    const q = o.query || {};
    const dirText = directionText(o, q.horizon || "1w");
    const body = h("div", { class: "az-more__body", id: "az-more", hidden: true },
      dirText ? h("p", { class: "az-answer__line", id: "az-dir", text: dirText }) : null,
      heatmapBlock(o, "close_up", "Chance of closing at or above each level at the end of the period", false),
      heatmapBlock(o, "touch_down", "Chance of dipping to each level at some point within the period (any daily low counts)", false));
    const btn = h("button", { type: "button", class: "btn btn--ghost btn--sm az-more__btn", "aria-expanded": "false", "aria-controls": "az-more" }, "Show the closing level and the downside");
    btn.addEventListener("click", () => {
      const open = body.hidden;
      body.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      btn.textContent = open ? "Hide the closing level and the downside" : "Show the closing level and the downside";
    });
    return h("div", { class: "az-more" }, btn, body);
  }
  function methodLine(o) {
    const cal = o.calibration || {};
    const bss = cal.brier_skill_pct || {};
    const parts = ["Method: " + (o.method || "volatility-scaled pooled history (method V)") + (ok(o.atr_pct) ? ", ATR " + trimNum(o.atr_pct, 2) + "% a day" : "") + "."];
    if (cal.note) parts.push(cal.note);
    if (ok(bss.touch_5pct_1w)) parts.push("Brier skill +" + trimNum(bss.touch_5pct_1w, 1) + "% over the base rate for +5% in a week.");
    return h("div", { class: "az-method" },
      h("p", { class: "az-method__line" }, icon("info"), h("span", { text: parts.join(" ") })),
      (o.notes || []).length ? h("ul", { class: "az-notes" }, o.notes.map((n) => h("li", { text: n }))) : null);
  }

  // ------------------------------------------------------------------ chart with SMC overlays (1D / 60m / 15m)
  function chartCard(r) {
    const toggle = h("div", { class: "toggle", role: "group", "aria-label": "Chart interval" },
      ["1d", "60m", "15m"].map((v) => {
        const b = h("button", { type: "button", "aria-pressed": String(v === Z.interval), "data-iv": v, text: IV_LABEL[v] });
        b.addEventListener("click", () => { if (Z.chartData && Z.chartData.interval === v && Z.interval === v) return; Z.interval = v; $$(".az-chart .toggle button").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.iv === v))); loadChart(v); });
        return b;
      }));
    return h("section", { class: "card chart-card az-chart", "aria-labelledby": "az-chart-title" },
      h("div", { class: "chart-card__head" },
        h("div", { class: "chart-card__title" }, h("h2", { class: "section-title", id: "az-chart-title", text: baseSym(r.symbol) + " chart with Smart Money Concepts" }),
          h("span", { class: "muted", id: "az-chart-sub", style: { "font-size": "12.5px" } })),
        toggle),
      h("div", { class: "chart-readout", id: "az-readout", "aria-hidden": "true" }),
      h("ul", { class: "chart-legend", id: "az-legend", "aria-label": "Chart legend and overlay toggles" }),
      h("p", { class: "risk-warn chart-gap", id: "az-chart-gap", role: "note", hidden: true }),
      h("div", { class: "chart-box", id: "az-chart-box", role: "img", "aria-label": "Price chart of " + r.symbol + " with SMC zones, structure and liquidity" }, h("div", { class: "chart-box__msg", text: "Loading chart…" })),
      h("div", { class: "smc-key", id: "az-smc-key", "aria-hidden": "true" }),
      h("p", { class: "smc-note", id: "az-smc-note" }),
      h("div", { class: "chart-foot" }, h("span", { id: "az-chart-source" }),
        h("span", null, "Charts by ", h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener noreferrer", text: "TradingView" }), " Lightweight Charts™")),
      h("details", { class: "details" }, h("summary", { text: "Show the data as a table" }), h("div", { class: "chart-table", id: "az-chart-table" })));
  }
  function destroyChart() {
    if (Z.chart) { try { Z.chart.remove(); } catch (e) { /* gone */ } }
    Z.chart = null;
    Z.overlay = null;
  }
  async function loadChart(iv) {
    const r = Z.result;
    const box = $("#az-chart-box");
    if (!r || !box) return;
    const req = ++Z.chartReq;
    if (Z.chart) box.style.opacity = "0.55";
    const bars = iv === "1d" ? 260 : iv === "60m" ? 260 : 300;
    try {
      const { res, data } = await getJSON("/api/chart?symbol=" + encSym(r.symbol) + "&interval=" + iv + "&bars=" + bars + "&smc=1");
      if (req !== Z.chartReq) return;
      box.style.opacity = "";
      if (!res.ok || !data) throw new Error((data && data.error) || "HTTP " + res.status);
      if (!data.bars || !data.bars.length) throw new Error("no bars");
      Z.chartData = data;
      drawChart(data);
      chartGaps($("#az-chart-gap"), data.gaps);
    } catch (err) {
      if (req !== Z.chartReq) return;
      box.style.opacity = "";
      Z.chartData = null;
      chartGaps($("#az-chart-gap"), null);
      destroyChart();
      const other = iv === "1d" ? "60m" : "1d";
      box.replaceChildren(h("div", { class: "chart-box__msg" }, h("p", { text: "No " + IV_WORD[iv].toLowerCase() + " chart for " + r.symbol + " right now: the data providers did not return those bars." }),
        h("div", { class: "state__actions" }, h("button", { class: "btn", type: "button", onclick: () => loadChart(iv) }, icon("retry"), "Retry"),
          h("button", { class: "btn btn--ghost", type: "button", onclick: () => { Z.interval = other; $$(".az-chart .toggle button").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.iv === other))); loadChart(other); } }, other === "1d" ? "Back to 1D" : "Try 60m"))));
      $("#az-chart-source").textContent = "Chart data unavailable";
      $("#az-chart-source").title = String(err.message || err);
      $("#az-legend").replaceChildren();
      $("#az-smc-key").replaceChildren();
      smcNote(iv, null);
      $("#az-chart-table").replaceChildren(h("p", { class: "muted", style: { padding: "10px 12px" }, text: "No bars to show." }));
    }
  }
  function smcFor(data) {
    const s = data && data.smc;
    if (s && s.available !== false && s.drawables) return s;
    const r = Z.result;
    const dr = r && r.smc && r.smc.drawables && r.smc.drawables[data.interval];
    const tf = r && r.smc && r.smc.timeframes && r.smc.timeframes[data.interval];
    if (dr) return { drawables: dr, summary: tf && tf.summary, evidence_note: r.smc.evidence_note };
    return s || null;
  }
  function smcNote(iv, s) {
    const note = $("#az-smc-note");
    if (!note) return;
    const r = Z.result;
    const tf = r && r.smc && r.smc.timeframes && r.smc.timeframes[iv];
    const text = noEvidence((s && s.summary) || (tf && tf.summary) || (s && s.reason) || "");
    put(note, text ? h("span", { class: "smc-note__text", text: text }) : null,
      h("span", { class: "smc-note__ev" }, icon("info"), h("span", { text: (s && s.evidence_note) || (r && r.smc && r.smc.evidence_note) || EVIDENCE })));
  }
  function drawChart(data) {
    const box = $("#az-chart-box");
    if (!box) return;
    destroyChart();
    box.replaceChildren();
    if (!LWC) { box.replaceChildren(h("div", { class: "chart-box__msg", text: "The chart library did not load." })); return; }
    const iv = data.interval;
    const intraday = iv !== "1d";
    const narrow = box.clientWidth < 560;
    const chart = LWC.createChart(box, {
      autoSize: true,
      layout: { background: { type: "solid", color: tok("--surface") }, textColor: tok("--axis-text"), fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11, attributionLogo: true },
      grid: { vertLines: { visible: false }, horzLines: { color: tok("--grid"), style: 0 } },
      rightPriceScale: { borderColor: tok("--axis"), scaleMargins: { top: 0.08, bottom: 0.2 } },
      timeScale: { borderColor: tok("--axis"), timeVisible: intraday, secondsVisible: false, rightOffset: 6, barSpacing: 6, minBarSpacing: 2 },
      crosshair: { mode: LWC.CrosshairMode.Normal,
        vertLine: { color: tok("--axis-text"), width: 1, style: 0, labelBackgroundColor: tok("--raised-hover") },
        horzLine: { color: tok("--axis-text"), width: 1, style: 0, labelBackgroundColor: tok("--raised-hover") } },
      localization: { locale: "en-IN", priceFormatter: (x) => nf(2).format(x) },
    });
    Z.chart = chart;
    const nameLinks = () => $$("a", box).forEach((a) => { if (!a.getAttribute("aria-label")) a.setAttribute("aria-label", "TradingView Lightweight Charts (opens in a new tab)"); });
    nameLinks();
    window.setTimeout(nameLinks, 300);
    const candles = chart.addCandlestickSeries({
      upColor: "rgba(0,0,0,0)", downColor: tok("--candle-down"), borderUpColor: tok("--candle-up"), borderDownColor: tok("--candle-down"),
      wickUpColor: tok("--candle-up"), wickDownColor: tok("--candle-down"), borderVisible: true, priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    });
    const bars = data.bars;
    candles.setData(bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close })));
    const lastBar = bars[bars.length - 1];
    const upLast = lastBar.close >= (bars.length > 1 ? bars[bars.length - 2].close : lastBar.open);
    candles.createPriceLine({ price: lastBar.close, color: tok(upLast ? "--up" : "--down"), lineVisible: false, lineWidth: 1, axisLabelVisible: true, title: "",
      axisLabelColor: tok(upLast ? "--up-fill" : "--down-fill"), axisLabelTextColor: tok(upLast ? "--up-on" : "--down-on") });
    const vol = chart.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 }, visible: false });
    const vUp = tok("--volume-up"), vDown = tok("--volume-down");
    vol.setData(bars.map((b) => ({ time: b.time, value: b.volume, color: b.close >= b.open ? vUp : vDown })));
    // at most three coloured lines (dataviz cap): EMA 200 starts hidden on 60m / 15m, VWAP is off unless asked for
    const ov = data.overlays || {};
    const lines = [{ key: "ema20", name: "EMA 20", c: "--series-1" }, { key: "ema50", name: "EMA 50", c: "--series-2" }, { key: "ema200", name: "EMA 200", c: "--series-3" },
      { key: "vwap", name: "VWAP", c: "--series-4" }].filter((x) => (ov[x.key] || []).length && (x.key !== "vwap" || intraday));
    const offKey = (x) => iv + ":" + x.key;
    lines.forEach((x) => {
      if (Z.off[offKey(x)] == null) Z.off[offKey(x)] = x.key === "vwap" || (intraday && x.key === "ema200");
      x.series = chart.addLineSeries({ color: tok(x.c), lineWidth: 2, priceLineVisible: false, lastValueVisible: !narrow, title: "",
        crosshairMarkerVisible: false, visible: !Z.off[offKey(x)], priceFormat: { type: "price", precision: 2, minMove: 0.01 } });
      x.series.setData(ov[x.key]);
      x.map = new Map(ov[x.key].map((pt) => [pt.time, pt.value]));
    });
    // SMC overlay (series primitive) and sweep markers
    const smc = smcFor(data);
    const times = bars.map((b) => b.time);
    let colours = null;
    if (SMC && smc && smc.drawables) {
      colours = SMC.colours(tok);
      Z.overlay = new SMC.Overlay(smc.drawables, colours, { times, labels: !narrow, layers: Z.layers });
      candles.attachPrimitive(Z.overlay);
      candles.setMarkers(SMC.markers(smc.drawables, colours, Z.layers, !narrow));
    }
    const n = bars.length;
    const show = narrow ? 70 : 130;
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - show), to: n + 4 });

    // legend: EMA buttons with values, then the SMC layer toggles with counts
    const legend = $("#az-legend");
    const valEls = {};
    const items = lines.map((x) => {
      const b = h("b", { text: "" });
      valEls[x.key] = b;
      const btn = h("button", { type: "button", "aria-pressed": String(!Z.off[offKey(x)]), title: "Show or hide " + x.name }, h("span", { class: "linekey", style: { "--c": tok(x.c) } }), x.name + " ", b);
      btn.addEventListener("click", () => { const off = !Z.off[offKey(x)]; Z.off[offKey(x)] = off; x.series.applyOptions({ visible: !off }); btn.setAttribute("aria-pressed", String(!off)); });
      return h("li", null, btn);
    });
    if (Z.overlay) {
      const cnt = SMC.counts(smc.drawables);
      items.push(h("li", { class: "sep", "aria-hidden": "true" }));
      items.push(h("li", { class: "lv smc-legend__label" }, h("span", { class: "eyebrow", text: "SMC" })));
      SMC.LAYERS.forEach((k) => {
        const btn = h("button", { type: "button", class: "smc-toggle smc-toggle--" + k, "aria-pressed": String(Z.layers[k] !== false), title: "Show or hide SMC " + LAYER_LABEL[k].toLowerCase() },
          h("span", { class: "smc-glyph smc-glyph--" + k, "aria-hidden": "true" }), LAYER_LABEL[k], h("small", { text: String(cnt[k] || 0) }));
        btn.addEventListener("click", () => {
          Z.layers[k] = Z.layers[k] === false;
          btn.setAttribute("aria-pressed", String(Z.layers[k]));
          Z.overlay.setLayers(Z.layers);
          candles.setMarkers(SMC.markers(smc.drawables, colours, Z.layers, !narrow));
        });
        items.push(h("li", null, btn));
      });
    }
    legend.replaceChildren.apply(legend, items);
    put($("#az-smc-key"), Z.overlay ? [
      h("span", null, h("i", { class: "smc-k smc-k--zone-up" }), "Bullish order block"), h("span", null, h("i", { class: "smc-k smc-k--zone-down" }), "Bearish order block"),
      h("span", null, h("i", { class: "smc-k smc-k--fvg" }), "Fair value gap (lighter)"), h("span", null, h("i", { class: "smc-k smc-k--line" }), "BOS / CHoCH (solid swing, dashed internal)"),
      h("span", null, h("i", { class: "smc-k smc-k--pool" }), "Liquidity pool"), h("span", null, h("i", { class: "smc-k smc-k--sweep", text: "▲" }), "Sweep")] : [h("span", { text: smc && smc.reason ? smc.reason : "No SMC drawing for this chart." })]);
    smcNote(iv, smc);
    $("#az-chart-sub").textContent = iv === "1d" ? "Daily candles · one bar per session" : (iv === "60m" ? "60-minute" : "15-minute") + " candles · times in IST";
    $("#az-chart-source").textContent = providerName(data.provider || "") + " · delayed · green hollow candle = up, red filled = down";
    $("#az-chart-source").title = "";

    const readout = $("#az-readout");
    const byTime = new Map(bars.map((b, i) => [b.time, i]));
    const showBar = (i) => {
      const b = bars[i];
      if (!b) return;
      const prev = i > 0 ? bars[i - 1].close : null;
      const chg = ok(prev) && prev ? (b.close / prev - 1) * 100 : null;
      put(readout, h("span", null, h("b", { text: A.barLabel(b.time, intraday) })),
        h("span", null, "O ", h("b", { text: nf(2).format(b.open) })), h("span", null, "H ", h("b", { text: nf(2).format(b.high) })),
        h("span", null, "L ", h("b", { text: nf(2).format(b.low) })), h("span", null, "C ", h("b", { text: nf(2).format(b.close) })),
        ok(chg) ? h("span", { class: chg < 0 ? "down" : "up", text: pctTxt(chg) }) : null, h("span", null, "Vol ", h("b", { text: nf(0).format(b.volume) })));
      lines.forEach((x) => { const v = x.map.get(b.time); valEls[x.key].textContent = ok(v) ? nf(2).format(v) : "—"; });
    };
    showBar(n - 1);
    chart.subscribeCrosshairMove((param) => { if (!param || param.time == null || !byTime.has(param.time)) { showBar(n - 1); return; } showBar(byTime.get(param.time)); });

    // table twin: the last 20 bars and every SMC object with its price and date
    const tbl = $("#az-chart-table");
    const cols = ["Time", "Open", "High", "Low", "Close", "Volume"].concat(lines.map((x) => x.name));
    const body = bars.slice(-20).reverse().map((b) => h("tr", null, h("td", { text: A.barLabel(b.time, intraday) }), h("td", { text: nf(2).format(b.open) }), h("td", { text: nf(2).format(b.high) }),
      h("td", { text: nf(2).format(b.low) }), h("td", { text: nf(2).format(b.close) }), h("td", { text: nf(0).format(b.volume) }),
      lines.map((x) => { const v = x.map.get(b.time); return h("td", { text: ok(v) ? nf(2).format(v) : "—" }); })));
    const smcRows = smc && smc.drawables && SMC ? SMC.rows(smc.drawables) : [];
    put(tbl,
      h("table", { class: "mini-table" }, h("caption", { text: "Last 20 bars" }), h("thead", null, h("tr", null, cols.map((c) => h("th", { scope: "col", text: c })))), h("tbody", null, body)),
      smcRows.length ? h("table", { class: "mini-table" }, h("caption", { text: "SMC objects drawn on the chart" }),
        h("thead", null, h("tr", null, ["Kind", "Object", "Price", "From", "Status"].map((c) => h("th", { scope: "col", text: c })))),
        h("tbody", null, smcRows.map((x) => h("tr", null, h("td", { text: x.group }), h("td", { text: x.what }),
          h("td", { text: ok(x.hi) && x.hi !== x.lo ? inr(x.lo) + " - " + inr(x.hi) : inr(x.lo) }), h("td", { text: x.from == null ? "" : A.barLabel(x.from, intraday) }), h("td", { text: x.status || "" }))))) : null);
  }

  // ------------------------------------------------------------------ technical + SMC
  function techCard(r) {
    const t = r.technical || {};
    const s = r.smc || {};
    const left = t.available === false ? unavailable(t, "The technical reading is") : h("div", { class: "az-tech" },
      h("div", { class: "az-sub__head" }, h("h3", { class: "az-h3", text: "Technical" }), scoreChip(t.score, t.label)),
      t.summary ? h("p", { class: "az-lede", text: t.summary }) : null,
      h("ul", { class: "checklist" }, (t.signals || []).map((x) => h("li", null,
        h("span", { class: "ci ci--" + (x.ok ? "ok" : "no"), title: x.ok ? "Supports a rise" : "Does not" }, icon(x.ok ? "check" : "minus")),
        h("span", null, h("span", { class: "name", text: x.name }), h("span", { class: "val", text: x.value }), h("span", { class: "sr-only", text: x.ok ? " (supports a rise)" : " (does not)" }))))),
      indicatorsRow(t.indicators || {}),
      levelsBlock(t.levels || {}),
      (t.setups || []).length ? h("div", { class: "az-setups" }, h("span", { class: "eyebrow", text: "Chart setups at the last close" }),
        h("ul", null, t.setups.map((x) => h("li", null, h("b", { text: x.label }), " · entry " + inr(x.entry) + ", stop " + inr(x.stop) + (ok(x.ta_target) ? ", chart target " + inr(x.ta_target) : "")))),
        h("p", { class: "az-small", text: "These are the Find-a-trade engine's setups; use that tab for a plan sized to your capital and risk." })) : null);
    const right = s.available === false ? unavailable(s, "SMC is") : smcBlock(s);
    return card("az-tech-card", "az-tech-title", [cardHead("az-tech-title", "Technical and Smart Money Concepts"), h("div", { class: "az-two" }, left, right)]);
  }
  function indicatorsRow(ind) {
    const tiles = [["RSI 14", num(ind.rsi14, 1)], ["ADX 14", num(ind.adx14, 1)], ["EMA 20", inr(ind.ema20)], ["EMA 50", inr(ind.ema50)], ["EMA 200", inr(ind.ema200)], ["ATR 14", inr(ind.atr14)]];
    return h("dl", { class: "az-ind" }, tiles.map((x) => h("div", null, h("dt", { text: x[0] }), h("dd", { text: x[1] }))));
  }
  function levelsBlock(lv) {
    const row = (name, list, cls) => h("div", { class: "az-levels__row" }, h("span", { class: "az-levels__k " + cls, text: name }),
      h("span", null, (list || []).length ? list.map((x, i) => [i ? " · " : "", h("b", { text: inr(x.price) }), x.basis ? h("small", { text: " " + x.basis }) : null]) : h("span", { class: "muted", text: "none nearby" })));
    return h("div", { class: "az-levels" }, row("Resistance", lv.resistance, "is-down"), row("Support", lv.support, "is-up"));
  }
  function smcBlock(s) {
    const b = s.bias || {};
    const tfs = s.timeframes || {};
    const ivs = ["1d", "60m", "15m"].filter((k) => tfs[k]);
    const chip = (k, word) => h("span", { class: "bias-chip bias-chip--" + biasTone(word) }, icon(word === "bullish" ? "up" : word === "bearish" ? "down" : "minus"),
      h("span", null, h("small", { text: k === "combined" ? "Combined" : IV_LABEL[k] || k }), h("b", { text: word || "—" })));
    const zoneTxt = (z) => z ? inr(z.bottom) + " - " + inr(z.top) + (z.inside ? " (price is inside)" : ok(z.dist_atr) ? " (" + trimNum(Math.abs(z.dist_atr), 1) + " ATR " + (z.dist_atr < 0 ? "below" : "above") + ")" : "") : "—";
    const poolTxt = (q) => q ? inr(q.level) + (q.kind === "equal" ? " (equal " + "levels)" : "") + (ok(q.dist_atr) ? " · " + trimNum(Math.abs(q.dist_atr), 1) + " ATR" : "") : "—";
    const rows = [
      ["Structure", (tf) => upFirst(tf.bias || "—") + ((tf.internal || tf.internal_trend) && (tf.internal || tf.internal_trend) !== tf.bias ? ", internal " + (tf.internal || tf.internal_trend) : "")],
      ["Last break", (tf, k) => tf.last_event ? tf.last_event.type + " " + (tf.last_event.dir === "up" ? "▲" : "▼") + (tf.last_event.scope === "internal" ? " (internal)" : "") + " " + inr(tf.last_event.level) + ", " + when(tf.last_event.time, k) : "—"],
      ["Zone", (tf) => tf.premium_discount && tf.premium_discount.zone ? upFirst(tf.premium_discount.zone) + " of " + inr(tf.premium_discount.range[0]) + " - " + inr(tf.premium_discount.range[1]) : "—"],
      ["Bullish OB", (tf) => zoneTxt(((tf.zones || {}).bullish_ob || [])[0])],
      ["Bearish OB", (tf) => zoneTxt(((tf.zones || {}).bearish_ob || [])[0])],
      ["Bullish FVG", (tf) => zoneTxt(((tf.zones || {}).bullish_fvg || [])[0])],
      ["Bearish FVG", (tf) => zoneTxt(((tf.zones || {}).bearish_fvg || [])[0])],
      ["Liquidity above", (tf) => poolTxt(((tf.liquidity || {}).buy_side || [])[0])],
      ["Liquidity below", (tf) => poolTxt(((tf.liquidity || {}).sell_side || [])[0])],
      ["Recent sweep", (tf, k) => tf.recent_sweep ? (tf.recent_sweep.side === "ssl" ? "Sell-side " : "Buy-side ") + inr(tf.recent_sweep.level) + ", " + when(tf.recent_sweep.time, k) : "none"],
    ];
    return h("div", { class: "az-smc" },
      h("div", { class: "az-sub__head" }, h("h3", { class: "az-h3", text: "Smart Money Concepts" }), h("span", { class: "badge", text: b.aligned ? "All timeframes agree" : "Descriptive only" })),
      h("div", { class: "bias-row", role: "group", "aria-label": "SMC bias by timeframe" }, chip("combined", b.combined), ivs.map((k) => chip(k, b[k]))),
      b.label ? h("p", { class: "az-small", text: "Combined reading: " + b.label + (ok(b.score) ? " (score " + signed(b.score, 2) + ", daily 50%, 60m 30%, 15m 20%)" : "") + "." }) : null,
      tableScroll(h("table", { class: "mini-table az-smc__table" }, h("caption", { class: "sr-only", text: "SMC state by timeframe" }),
        h("thead", null, h("tr", null, h("th", { scope: "col", text: "" }), ivs.map((k) => h("th", { scope: "col", text: IV_WORD[k] })))),
        h("tbody", null, rows.map(([name, f]) => h("tr", null, h("th", { scope: "row", text: name }), ivs.map((k) => h("td", { text: f(tfs[k], k) }))))))),
      s.summary ? h("p", { class: "az-lede", text: noEvidence(s.summary) }) : null,
      h("p", { class: "az-evidence" }, icon("info"), h("span", { text: s.evidence_note || EVIDENCE })));
  }

  // ------------------------------------------------------------------ fundamentals
  function fundCard(r) {
    const f = r.fundamentals || {};
    if (f.available === false) return card("az-fund", "az-fund-title", [cardHead("az-fund-title", "Fundamentals"), unavailable(f, "Fundamentals are")]);
    const cov = f.coverage || {};
    const covPct = ok(cov.points) && ok(cov.of) && cov.of ? cov.points / cov.of * 100 : null;
    const head = h("div", { class: "az-fund__score" },
      scoreChip(f.score, f.label),
      covPct != null ? h("div", { class: "az-cov" },
        h("div", { class: "az-cov__row" }, h("span", { text: "Coverage" }), h("b", { text: cov.points + " of " + cov.of + " points" })),
        h("div", { class: "az-cov__track", role: "img", "aria-label": "Scored on " + cov.points + " of " + cov.of + " rubric points; the rest had no filed data" }, h("i", { style: { width: covPct + "%" } })),
        h("p", { class: "az-small", text: "The score counts only items the filings answer; " + (cov.of - cov.points) + " points had no data." })) : null);
    const rubric = f.items || f.rubric || [];
    return card("az-fund", "az-fund-title", [
      cardHead("az-fund-title", "Fundamentals", null, f.basis ? upFirst(f.basis) + (f.results_source === "stockanalysis"
        ? " figures from StockAnalysis (S&P Global data; NSE refuses automated requests), in ₹ crore" : " figures from NSE filings, in ₹ crore") : null),
      head,
      quartersTable(f),
      valuationTiles(f.valuation || {}, r),
      shareholdingBlock(f.shareholding),
      (f.reasons || []).length ? h("ul", { class: "reasons" }, f.reasons.map((t) => h("li", null, h("span", { text: t })))) : null,
      (f.warnings || []).length ? h("ul", { class: "warnings", "aria-label": "Fundamentals warnings" }, f.warnings.map((w) => h("li", null, icon("alert"), h("span", { text: w })))) : null,
      rubric.length ? h("details", { class: "details" }, h("summary", { text: "How the score is built" }),
        tableScroll(h("table", { class: "mini-table az-items" }, h("thead", null, h("tr", null, ["Area", "Item", "Points", "Why"].map((c) => h("th", { scope: "col", text: c })))),
          h("tbody", null, rubric.map((x) => h("tr", null, h("td", { text: x.pillar }), h("td", { text: x.label || x.item }), h("td", { text: (ok(x.points) ? x.points : "—") + " / " + (ok(x.of) ? x.of : x.max) }), h("td", { class: "az-wrap", text: x.text || x.reason }))))))) : null,
      (f.links || []).length ? h("p", { class: "az-links" }, f.links.map((l, i) => [i ? " · " : "", link(l.url, l.label)])) : null,
    ]);
  }
  function quartersTable(f) {
    const qs = f.quarters || [];
    if (!qs.length) return h("p", { class: "muted", text: "No quarterly results could be read." });
    const yoy = (x) => ok(x) ? h("span", { class: x < 0 ? "down" : "up", text: pctTxt(x, 1) }) : h("span", { class: "muted", text: "—" });
    const t = f.ttm || {};
    return h("div", { class: "az-q" },
      h("h3", { class: "az-h3", text: "Quarterly results" }),
      tableScroll(h("table", { class: "mini-table az-q__table" },
        h("caption", { class: "sr-only", text: "Quarterly results in rupees crore" }),
        // the column holds whatever the source reported: NSE's EBITDA, or StockAnalysis's operating income (no EBITDA there)
        h("thead", null, h("tr", null, ["Quarter", "Revenue", "Rev. YoY", /^operating income/i.test((qs[0] || {}).operating_basis || "") ? "Op. income" : "EBITDA", "Margin", "Net profit", "Profit YoY", "EPS"].map((c, k) => h("th", { scope: "col", class: k === 3 || k === 4 ? "q-opt" : null, text: c })))),
        h("tbody", null, qs.map((q) => h("tr", null,
          h("th", { scope: "row" }, q.period, q.derived ? h("small", { class: "muted", title: q.note || "derived", text: " derived" }) : null),
          h("td", { text: cr(q.revenue_cr) }), h("td", null, yoy(q.rev_yoy_pct)), h("td", { class: "q-opt", text: cr(q.ebitda_cr) }),
          h("td", { class: "q-opt", text: ok(q.ebitda_margin_pct) ? trimNum(q.ebitda_margin_pct, 1) + "%" : "—" }), h("td", { text: cr(q.net_profit_cr) }), h("td", null, yoy(q.profit_yoy_pct)),
          h("td", { text: ok(q.eps) ? inr(q.eps) : "—" })))))),
      h("p", { class: "az-small", text: "TTM: " + [ok(t.revenue_cr) ? "revenue " + cr(t.revenue_cr) : null, ok(t.net_profit_cr) ? "net profit " + cr(t.net_profit_cr) : null, ok(t.eps) ? "EPS " + inr(t.eps) : null].filter(Boolean).join(", ") +
        (ok(t.eps_filed_sum) && ok(t.eps) && Math.abs(t.eps_filed_sum - t.eps) / t.eps > 0.05 ? " (filed EPS adds up to " + inr(t.eps_filed_sum) + ")" : "") + "." + (qs.some((q) => q.derived) ? " A derived quarter is the half year minus the quarter, from the same filing." : "") }));
  }
  function valuationTiles(v, r) {
    const tile = (k, val, sub, extra) => h("div", { class: "vtile" }, h("dt", { text: k }), h("dd", null, h("b", { text: val }), sub ? h("small", { text: sub }) : null, extra || null));
    let peBar = null;
    if (ok(v.pe) && ok(v.sector_pe)) {
      const max = Math.max(v.pe, v.sector_pe, ok(v.nifty_pe) ? v.nifty_pe : 0) * 1.1;
      const bar = (label, x, cls) => h("div", { class: "pe-bar" }, h("span", { class: "pe-bar__k", text: label }),
        h("span", { class: "pe-bar__t" }, h("i", { class: cls, style: { width: (x / max * 100) + "%" } })), h("b", { text: trimNum(x, 1) }));
      peBar = h("div", { class: "pe-bars", role: "img", "aria-label": "P/E " + trimNum(v.pe, 1) + ", " + v.sector_index + " " + trimNum(v.sector_pe, 1) + (ok(v.nifty_pe) ? ", NIFTY 50 " + trimNum(v.nifty_pe, 1) : "") },
        bar(baseSym(r.symbol), v.pe, "is-me"), bar(v.sector_index || "Sector", v.sector_pe, ""), ok(v.nifty_pe) ? bar("NIFTY 50", v.nifty_pe, "") : null);
    }
    const ratio = ok(v.pe) && ok(v.sector_pe) && v.sector_pe ? v.pe / v.sector_pe : null;
    return h("div", { class: "az-val" },
      h("h3", { class: "az-h3", text: "Valuation" }),
      h("dl", { class: "vtiles" },
        tile("P/E (TTM)", ok(v.pe) ? trimNum(v.pe, 1) : "—", ratio ? trimNum(ratio, 2) + "× " + (v.sector_index || "sector") + " P/E" : null, peBar),
        tile("P/B", ok(v.pb) ? trimNum(v.pb, 2) : "—", ok(v.sector_pb) ? "sector " + trimNum(v.sector_pb, 2) : null),
        tile("EPS (TTM)", ok(v.eps_ttm) ? inr(v.eps_ttm) : "—", "profit to owners ÷ shares"),
        tile("Book value / share", ok(v.bvps) ? inr(v.bvps) : "—"),
        tile("ROE", ok(v.roe_pct) ? trimNum(v.roe_pct, 1) + "%" : "—"),
        tile("Debt / equity", ok(v.de) ? trimNum(v.de, 2) : ok(v.net_debt_equity) ? trimNum(v.net_debt_equity, 2) + " net" : "—", ok(v.interest_cover) ? "interest cover " + trimNum(v.interest_cover, 1) + "×" : null),
        tile("Market cap", ok(v.mcap_cr) ? cr(v.mcap_cr) : "—"),
        tile("Dividend yield", ok(v.div_yield_pct) ? trimNum(v.div_yield_pct, 2) + "%" : "—", ok(v.dividend_12m) ? inr(v.dividend_12m) + " a share in 12 months" : null)),
      v.as_of ? h("p", { class: "az-small", text: "Balance sheet as of " + dayLabel(v.as_of, false) + " " + String(v.as_of).slice(0, 4) + "; prices of the last close." }) : null);
  }
  function shareholdingBlock(sh) {
    if (!sh) return null;
    if (sh.available === false) return h("div", { class: "az-sh" }, h("h3", { class: "az-h3", text: "Shareholding" }), unavailable(sh, "Shareholding is"));
    const q = sh.qoq || {};
    const rows = [["Promoters", sh.promoter, q.promoter], ["Foreign investors (FII / FPI)", sh.fii, q.fii], ["Domestic institutions (DII)", sh.dii, q.dii],
      ["of which mutual funds", sh.mf, q.mf, true], ["of which insurers", sh.insurance, q.insurance, true], ["Retail (up to ₹2 lakh)", sh.retail, q.retail]].filter((x) => ok(x[1]));
    const arrow = (d) => !ok(d) ? h("span", { class: "qoq muted", text: "QoQ —" }) : d === 0 ? h("span", { class: "qoq is-flat", text: "→ 0.00 pts" }) :
      h("span", { class: "qoq chg-arrow " + (d > 0 ? "is-up" : "is-down"), text: signed(d, 2) + " pts" });
    return h("div", { class: "az-sh" },
      h("h3", { class: "az-h3", text: "Shareholding" + (sh.as_of ? " · " + dayLabel(sh.as_of, false) + " " + String(sh.as_of).slice(0, 4) : "") }),
      h("ul", { class: "shbars" }, rows.map((x) => h("li", { class: x[3] ? "is-sub" : null },
        h("span", { class: "shbars__k", text: x[0] }),
        h("span", { class: "shbars__t", role: "img", "aria-label": x[0] + " " + trimNum(x[1], 2) + "%" + (ok(x[2]) ? ", " + signed(x[2], 2) + " points on the quarter" : "") }, h("i", { style: { width: Math.min(100, x[1]) + "%" } })),
        h("b", { class: "shbars__v", text: trimNum(x[1], 2) + "%" }), arrow(x[2])))),
      h("p", { class: "az-small" }, "Pledged: ", h("b", { text: ok(sh.pledged_pct) ? trimNum(sh.pledged_pct, 2) + "% of promoter shares" : "not reported" }),
        ok(sh.holders) ? " · " + nf(0).format(sh.holders) + " shareholders" : "", ". QoQ = change on the previous quarter, in percentage points."),
      sh.note ? h("p", { class: "az-small", text: sh.note }) : null);
  }

  // ------------------------------------------------------------------ news
  // Headlines come from one source, The Economic Times; NSE announcements are the company's own filings ("NSE filing").
  // The tone chip is the validated word list (-4..+4) that feeds the 0-100 news score; a Gemini reading, when there is
  // one, is shown beside it and never blended into the score (docs/design/news.md 6).
  function sentChip(it) {
    const lab = it.label || (it.sentiment >= 1 ? "positive" : it.sentiment <= -1 ? "negative" : "neutral");
    const tone = lab === "positive" ? "up" : lab === "negative" ? "down" : "flat";
    return h("span", { class: "sent sent--" + tone, title: ok(it.sentiment) ? "Word-list tone " + signed(it.sentiment, 1) + " (−4 to +4)" + (it.why ? ": " + it.why : "") : null },
      icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), upFirst(lab) + (it.unconfirmed ? " · unconfirmed" : ""));
  }
  function geminiChip(g) {
    if (!g || !ok(g.sentiment)) return null;
    const lab = g.label || (g.sentiment >= 0.25 ? "bullish" : g.sentiment <= -0.25 ? "bearish" : "neutral");
    const tone = lab === "bullish" ? "up" : lab === "bearish" ? "down" : "flat";
    return h("span", { class: "sent sent--ai sent--" + tone, title: ["Gemini's reading, −1 to +1; shown beside the score, never blended into it", g.reason || null,
      ok(g.relevance) ? "relevance " + nf(2).format(g.relevance) : null, g.horizon && g.horizon !== "unclear" ? "horizon " + g.horizon : null].filter(Boolean).join(" · ") },
      h("span", { class: "sent__by", text: "Gemini" }), upFirst(lab) + " " + signed(g.sentiment, 2));
  }
  function isFiling(it) { return it.official === true || it.kind === "filing" || it.source === "NSE filing"; }
  function newsCard(r) {
    const n = r.news || {};
    if (n.available === false) return card("az-news", "az-news-title", [cardHead("az-news-title", "News"), unavailable(n, "News is")]);
    const items = n.items || [];
    const first = items.slice(0, 7);
    const row = (it) => {
      const filing = isFiling(it);
      const src = filing ? "NSE filing" : (it.source || "The Economic Times");
      const pub = !filing && it.publisher && it.publisher !== src ? it.publisher : null;
      return h("li", { class: "news-item" + (filing ? " news-item--filing" : "") },
        sentChip(it),
        h("div", { class: "news-item__body" },
          link(it.url, it.title, "news-item__title"),
          h("p", { class: "news-item__meta" }, filing ? h("span", { class: "tag tag--filing", text: "NSE filing" }) : null,
            h("span", { text: [filing ? null : src, pub, it.published ? dayLabel(it.published) + " " + timeLabel(it.published) + " IST" : null].filter(Boolean).join(" · ") }),
            geminiChip(it.gemini),
            (it.tags || []).map((t) => h("span", { class: "tag", text: t })),
            it.outlets > 1 ? h("span", { class: "tag tag--story", text: it.outlets + " articles, one story" }) : null),
          it.gemini && it.gemini.reason ? h("p", { class: "news-item__why", text: "Gemini: " + it.gemini.reason }) : null));
    };
    const list = h("ul", { class: "news-list" }, first.map(row));
    const more = items.length > first.length ? h("button", { type: "button", class: "btn btn--ghost btn--sm", "aria-expanded": "false" }, "Show all " + items.length + " items") : null;
    if (more) more.addEventListener("click", () => { items.slice(first.length).forEach((it) => list.append(row(it))); more.remove(); });
    const up = n.upcoming || [];
    const cov = n.coverage || {};
    const nh = ok(cov.headlines) ? cov.headlines : items.filter((x) => !isFiling(x)).length;
    const nf_ = ok(cov.filings) ? cov.filings : items.filter(isFiling).length;
    const counts = plural(nh, (n.source || "Economic Times") === "The Economic Times" || !n.source ? "Economic Times headline" : "headline") + " and " + plural(nf_, "NSE filing") +
      (ok(n.stories) ? " · " + n.stories + (n.stories === 1 ? " story" : " stories") : "") + " in the last " + (n.days || 30) + " days";
    const g = n.gemini || {};
    const engine = n.engine || g.engine || null;
    const engineLine = engine ? h("div", { class: "az-news__engine" }, A.engineChip ? A.engineChip(engine, n.engine_reason || g.reason, g.model) : null,
      h("span", { class: "az-small", text: (g.note && engine !== "lexicon" ? upFirst(g.note).replace(/\.?$/, ". ") : "") + "The 0-100 news score stays on the validated word list" + (engine === "lexicon" ? "." : "; Gemini's readings are shown beside the headlines and never change it.") })) : null;
    return card("az-news", "az-news-title", [
      cardHead("az-news-title", "News", scoreChip(n.score, n.label), counts),
      engineLine,
      n.summary ? h("p", { class: "az-lede", text: n.summary }) : null,
      items.length ? list : h("p", { class: "muted", text: "No Economic Times headline or NSE filing about this company in the last " + (n.days || 30) + " days." }),
      more,
      h("div", { class: "az-upcoming" }, h("h3", { class: "az-h3", text: "Upcoming" }),
        up.length ? h("ul", { class: "cal-list" }, up.map((e) => h("li", null, h("b", { text: dayLabel(e.date) }), h("span", { text: e.event })))) : h("p", { class: "muted", text: n.upcoming_note || "No board meeting or results date filed with NSE yet." })),
      h("p", { class: "az-small", text: (n.note || "Headlines are leads, not facts: open the story before acting on it.") + ((n.sources || []).length ? " Sources: " + n.sources.map((x) => (x && typeof x === "object" ? x.name : x)).filter(Boolean).join(", ") + "." : "") }),
    ]);
  }

  // ------------------------------------------------------------------ big money
  function moneyCard(r) {
    const b = r.big_money || {};
    if (b.available === false) return card("az-money", "az-money-title", [cardHead("az-money-title", "Big money"), unavailable(b, "Big-money data is")]);
    const cs = b.consensus || {};
    const last = r.price && r.price.last;
    const calls = b.broker_calls || [];
    const stance = (x) => {
      const s = String(x.stance || "").toLowerCase(), a = String(x.action || "").toLowerCase();
      const tone = s === "buy" || (!s && /upgrade|raise/.test(a)) ? "up" : s === "sell" || /downgrade|cut/.test(a) ? "down" : "flat";
      return h("span", { class: "sent sent--" + tone }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), x.rating || upFirst(s) || upFirst(a) || "Unrated");
    };
    const callsTable = calls.length ? tableScroll(h("table", { class: "mini-table az-calls az-texty az-stack" },
      h("caption", { class: "sr-only", text: "Brokerage calls found in headlines" }),
      h("thead", null, h("tr", null, ["Broker", "Call", "Target", "Upside", "Date", "Headline"].map((c) => h("th", { scope: "col", text: c })))),
      h("tbody", null, calls.map((x) => h("tr", null, h("th", { scope: "row", text: x.broker }), h("td", { "data-label": "Call" }, stance(x)),
        h("td", { "data-label": "Target", text: ok(x.target) ? inr(x.target, 0) : "—" }),
        h("td", { "data-label": "Upside" }, ok(x.upside_pct) ? h("span", { class: x.upside_pct < 0 ? "down" : "up", text: pctTxt(x.upside_pct, 1) }) : ok(x.quoted_upside_pct) ? h("span", { class: "muted", text: trimNum(x.quoted_upside_pct, 1) + "% quoted" }) : "—"),
        h("td", { "data-label": "Date", text: x.date ? dayLabel(x.date) : "" }),
        h("td", { class: "az-wrap", "data-label": "Headline", title: x.title || null }, link(x.url, x.source || "source", null), x.source_weight && x.source_weight < 1 ? h("small", { class: "muted", text: " · list pick" }) : null)))))) : h("p", { class: "muted", text: "No broker calls found in the news in the last " + (cs.window_days || 30) + " days." });
    const hc = b.holdings_change || {};
    const hcTile = (k, v) => h("div", { class: "hc" }, h("dt", { text: k }), h("dd", null, ok(v) ? h("span", { class: "chg-arrow " + dirClass(v), text: signed(v, 2) + " pts" }) : h("span", { class: "muted", text: "—" })));
    const deals = b.deals || [];
    const insider = b.insider || [];
    const sast = b.sast || [];
    const fd = b.fii_dii_market;
    const insRows = clipRows(insider.map((x) => h("tr", { class: x.counts === false || x.counted === false ? "is-dim" : null }, h("td", { "data-label": "Date", text: dayYear(x.date) }), h("td", { class: "az-wrap az-stack__lead", "data-label": "Person", text: x.person || x.name }),
      h("td", { "data-label": "Category", text: x.category }), h("td", { "data-label": "Type", text: x.type }), h("td", { "data-label": "Mode", text: x.mode }),
      h("td", { "data-label": "Shares", text: nf(0).format(x.shares || 0) }), h("td", { "data-label": "Value", text: inr(ok(x.value) ? x.value : x.value_inr, 0) }))), 6, "insider filings");
    const sastRows = clipRows(sast.map((x) => h("tr", null, h("td", { "data-label": "Date", text: dayYear(x.date) }), h("td", { class: "az-wrap az-stack__lead", "data-label": "Acquirer or seller", text: x.acquirer || x.name }), h("td", { "data-label": "Type", text: x.type }), h("td", { "data-label": "Shares", text: nf(0).format(x.shares || x.shares_acquired || x.shares_sold || 0) }), h("td", { "data-label": "Holding after", text: ok(x.after_pct) ? trimNum(x.after_pct, 2) + "%" : ok(x.holding_after_pct) ? trimNum(x.holding_after_pct, 2) + "%" : "—" }))), 6, "takeover filings");
    return card("az-money", "az-money-title", [
      cardHead("az-money-title", "Big money", scoreChip(b.score, b.label), "What brokerages, institutions, promoters and large traders have done"),
      h("div", { class: "az-cons" },
        h("div", { class: "az-cons__counts" },
          h("span", null, h("b", { class: "is-up", text: String(cs.buy || 0) }), " buy"), h("span", null, h("b", { text: String(cs.hold || 0) }), " hold"),
          h("span", null, h("b", { class: "is-down", text: String(cs.sell || 0) }), " sell"), cs.other || cs.unrated ? h("span", null, h("b", { text: String(cs.other || cs.unrated) }), cs.other ? " other" : " unrated") : null),
        ok(cs.median_target) ? h("div", { class: "az-cons__target" }, h("span", { class: "muted", text: "Median of " + (cs.targets || cs.targets_n || "the") + " rupee targets " }), h("b", { text: inr(cs.median_target, cs.median_target % 1 ? 2 : 0) }),
          ok(cs.upside_pct) ? h("span", { class: cs.upside_pct < 0 ? "down" : "up", text: " " + pctTxt(cs.upside_pct, 1) }) : null, ok(last) ? h("span", { class: "muted", text: " from " + inr(last) }) : null) : null,
        h("p", { class: "az-cons__note" }, icon("info"), h("span", { text: (cs.note || "From headlines in the last 30 days, not a full analyst consensus.") + " Headlines catch only the calls that make the news; a broker's target is an opinion, and it never changes the odds above." }))),
      callsTable,
      h("div", { class: "az-hold" }, h("h3", { class: "az-h3", text: "Holdings change" + (hc.quarter ? " · " + hc.quarter + " quarter" : "") }),
        hc.available === false ? h("p", { class: "muted", text: hc.reason || "Not available." }) : [
          h("dl", { class: "hcs" }, hcTile("Foreign (FII)", hc.fii_qoq), hcTile("Domestic (DII)", hc.dii_qoq), hcTile("Mutual funds", hc.mf_qoq), hcTile("Promoters", hc.promoter_qoq)),
          h("p", { class: "az-small", text: (hc.text ? hc.text + " " : "") + "Promoter pledge: " + (ok(hc.pledged_pct) ? trimNum(hc.pledged_pct, 2) + "%." : "not reported.") })]),
      h("div", { class: "az-deals" }, h("h3", { class: "az-h3", text: "Bulk and block deals" }),
        deals.length ? tableScroll(h("table", { class: "mini-table" }, h("thead", null, h("tr", null, ["Date", "Kind", "Client", "Side", "Shares", "Price"].map((c) => h("th", { scope: "col", text: c })))),
          h("tbody", null, deals.map((d) => h("tr", null, h("td", { text: dayYear(d.date) }), h("td", { text: d.kind }), h("td", { class: "az-wrap", text: d.client }),
            h("td", { class: d.side === "buy" ? "up" : "down", text: d.side }), h("td", { text: nf(0).format(d.qty || 0) }), h("td", { text: inr(d.price) })))))) : h("p", { class: "muted", text: b.deals_note || "No bulk or block deal recorded." }),
        b.deals_coverage ? h("p", { class: "az-small", text: "Coverage: " + b.deals_coverage + "." }) : null),
      h("div", { class: "az-insider" }, h("h3", { class: "az-h3", text: "Insider (SEBI PIT) and takeover (SAST) filings" }),
        insider.length ? tableScroll(h("table", { class: "mini-table az-texty az-stack" }, h("thead", null, h("tr", null, ["Date", "Person", "Category", "Type", "Mode", "Shares", "Value"].map((c) => h("th", { scope: "col", text: c })))),
          h("tbody", null, insRows.rows))) : null,
        insRows.more,
        b.insider_news ? h("p", { class: "az-small", text: b.insider_news }) : null,
        h("p", { class: "az-small", text: b.insider_note || "As filed on NSE; may be incomplete." }),
        sast.length ? tableScroll(h("table", { class: "mini-table az-texty az-stack" }, h("caption", { class: "sr-only", text: "Takeover (SAST) disclosures" }), h("thead", null, h("tr", null, ["Date", "Acquirer or seller", "Type", "Shares", "Holding after"].map((c) => h("th", { scope: "col", text: c })))),
          h("tbody", null, sastRows.rows))) : h("p", { class: "az-small", text: b.sast_note || "No SAST disclosures." }),
        sastRows.more),
      fd ? h("p", { class: "az-fiidii" }, h("span", { class: "eyebrow", text: "Whole market" }),
        h("span", null, "On " + dayLabel(fd.date) + ", FII / FPI net ", h("b", { class: dirClass(fd.fii_net_cr), text: signed(fd.fii_net_cr, 2) + " cr" }), ", DII net ",
          h("b", { class: dirClass(fd.dii_net_cr), text: signed(fd.dii_net_cr, 2) + " cr" }), " in the cash market (all stocks, not just this one).")) : null,
      (b.reasons || []).length ? h("ul", { class: "reasons" }, b.reasons.map((t) => h("li", null, h("span", { text: t })))) : null,
    ]);
  }

  // ------------------------------------------------------------------ order flow (docs/design/orderflow.md)
  const SVGNS = "http://www.w3.org/2000/svg";
  function svgNode(tag, attrs) { const el = document.createElementNS(SVGNS, tag); Object.keys(attrs || {}).forEach((k) => el.setAttribute(k, attrs[k])); return el; }
  function cvdSpark(cvd) {
    const v = (cvd && cvd.values_cr) || [];
    if (v.length < 3) return null;
    const W = 320, H = 64, lo = Math.min(0, ...v), hi = Math.max(0, ...v), span = hi - lo || 1;
    const x = (i) => (i / (v.length - 1)) * W, y = (val) => H - 4 - ((val - lo) / span) * (H - 8);
    const svg = svgNode("svg", { viewBox: "0 0 " + W + " " + H, class: "az-cvd", role: "img", "aria-label": "Cumulative 1-minute delta through the session, ending at " + signed(v[v.length - 1], 2) + " crore" });
    svg.append(svgNode("line", { x1: 0, x2: W, y1: y(0), y2: y(0), class: "az-cvd__zero" }));
    svg.append(svgNode("polyline", { points: v.map((val, i) => x(i).toFixed(1) + "," + y(val).toFixed(1)).join(" "), class: "az-cvd__line " + (v[v.length - 1] >= 0 ? "is-up" : "is-down") }));
    return svg;
  }
  function leanChip(rd) {
    if (!rd) return h("span", { class: "muted", text: "—" });
    const tone = rd.direction === "positive" ? "up" : rd.direction === "negative" ? "down" : "flat";
    return h("span", { class: "sent sent--" + tone, title: (rd.engine === "gemini" ? "Gemini's reading" : "Rules reading") + ": " + (rd.reason || "") },
      icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), rd.text || "Unclear");
  }
  function flowCard(r) {
    const b = r.order_flow || {};
    if (b.available === false) return card("az-flow", "az-flow-title", [cardHead("az-flow-title", "Order flow"), unavailable(b, "Order flow is")]);
    const pct1 = (x) => ok(x) ? signed(x * 100, 1, "%") : "—";
    const ws = b.windows || [];
    const tbl = tableScroll(h("table", { class: "mini-table az-texty az-stack az-flow__table" },
      h("caption", { class: "sr-only", text: "Order flow by time frame" }),
      h("thead", null, h("tr", null, ["Time frame", "Delivery buying", "vs market", "Price", "Rank of 100", "Sector rank", "Reading"].map((c) => h("th", { scope: "col", text: c })))),
      h("tbody", null, ws.map((w) => h("tr", null,
        h("th", { scope: "row", text: w.label + (w.sessions > 1 ? " (" + w.sessions + " sessions)" : "") }),
        h("td", { "data-label": "Delivery buying" }, h("span", { class: "chg-arrow " + dirClass(w.delivery_net_pct), text: pct1(w.delivery_net_pct) })),
        h("td", { "data-label": "vs market" }, h("span", { class: dirClass(w.vs_market), text: pct1(w.vs_market) })),
        h("td", { "data-label": "Price", text: pct1(w.ret) }),
        h("td", { "data-label": "Rank of 100", text: ok(w.rank_pct) ? String(Math.round(w.rank_pct)) : "—" }),
        h("td", { "data-label": "Sector rank", title: w.sector + (ok(w.sector_vs_market) ? ": " + pct1(w.sector_vs_market) + " vs market" : ""), text: ok(w.sector_rank) ? w.sector_rank + " of " + w.sectors : "—" }),
        h("td", { class: "az-wrap", "data-label": "Reading" }, leanChip(w.reading),
          w.reading && w.reading.reason ? h("small", { class: "az-flow__why", text: w.reading.reason }) : null,
          w.reading && w.reading.evidence ? h("small", { class: "muted az-flow__ev", text: w.reading.evidence.text }) : null))))));
    const it = b.intraday || {};
    const intra = it.available ? h("div", { class: "az-flow__intra" },
      h("h3", { class: "az-h3", text: "The session's 1-minute delta · " + dayLabel(it.session) + (it.live ? " (live, to " + it.as_of + " IST)" : "") }),
      h("p", { class: "az-small" }, "Net ", h("b", { class: dirClass(it.net_pct), text: pct1(it.net_pct) }), " of the traded value counted as buying; the last hour ",
        h("b", { class: dirClass(it.last_hour_pct), text: pct1(it.last_hour_pct) }), ". Close " + (it.above_vwap === true ? "above" : it.above_vwap === false ? "below" : "near") + " the session VWAP" + (ok(it.vwap) ? " (" + inr(it.vwap) + ")" : "") + "."),
      cvdSpark(it.cvd),
      it.gap_note ? h("p", { class: "az-small muted", text: it.gap_note }) : null) :
      h("p", { class: "az-small muted", text: "1-minute delta: " + (it.reason || "not available") + "." });
    const fo = b.fo;
    const dp = b.delivery_pct || {};
    const facts = [
      h("li", null, h("span", { text: "Delivery share of the traded volume: " + (ok(dp["3m"]) ? trimNum(dp["3m"], 1) + "% over 3 months" : "—") + (ok(dp["10d"]) ? ", " + trimNum(dp["10d"], 1) + "% over the last 10 sessions" : "") + (ok(dp.today) ? ", " + trimNum(dp.today, 1) + "% in the latest session." : ".") })),
      fo ? h("li", null, h("span", { text: "F&O open interest over 3 months: " + fo.counts_3m.long_buildup + " days long build-up, " + fo.counts_3m.short_covering + " short covering, " + fo.counts_3m.short_buildup + " short build-up, " + fo.counts_3m.long_unwinding + " long unwinding; the latest session: " + (fo.last_label || "—") + (ok(fo.change_pct) ? " (OI " + pct1(fo.change_pct) + ")" : "") + "." })) : null,
      b.deals ? h("li", null, h("span", { text: "Bulk / block deals on " + b.deals.date + ": net " + signed(b.deals.net_cr, 2) + " crore." })) : null,
    ];
    return card("az-flow", "az-flow-title", [
      cardHead("az-flow-title", "Order flow", null, "Where money went: NSE delivery, F&O open interest and the session's 1-minute delta"),
      b.summary ? h("p", { class: "az-flow__sum", text: b.summary }) : null,
      tbl,
      h("p", { class: "az-small muted", text: "For one session the whole day's delivered value is counted by how strong that day's move was for this stock, so the Today figure swings widely; the 1-minute delta below splits the session minute by minute. Rank of 100 compares the stock with the liquid NIFTY 500 stocks." }),
      intra, h("ul", { class: "reasons" }, facts),
      h("p", { class: "az-cons__note" }, icon("info"), h("span", { text: (b.lean_note || "") + " " + (b.note || "") })),
    ]);
  }

  function warningsCard(r) {
    const w = r.warnings || [];
    const notes = (r.data && r.data.notes) || [];
    if (!w.length && !notes.length) return null;
    return h("div", { class: "az-warn" },
      w.length ? h("div", { class: "banner banner--warn banner--warnings", role: "note" }, icon("alert"), h("ul", null, w.map((x) => h("li", { text: x })))) : null,
      notes.length ? h("div", { class: "banner banner--info banner--compact", role: "note" }, icon("info"), h("ul", null, notes.map((x) => h("li", { text: x })))) : null);
  }
  function footCard(r) {
    const d = r.data || {};
    const tm = d.timings_s || {};
    const total = Object.keys(tm).reduce((a, k) => a + (ok(tm[k]) ? tm[k] : 0), 0);
    return h("section", { class: "az-disclaimer", "aria-label": "Disclaimer" },
      h("p", null, h("b", { text: "Not investment advice. " }), r.disclaimer || "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Results, news or a market fall can do what history never did."),
      h("p", { class: "az-small", text: "Generated " + dayLabel(r.generated_at) + ", " + timeLabel(r.generated_at) + " IST" + (total ? " in " + trimNum(total, 1) + " s" : "") +
        ((d.providers || []).length ? " · sources: " + d.providers.map(providerName).join(", ") : "") + ". Results, news or a market fall can do what history never did." }));
  }

  // theme switch: the chart is redrawn with the new tokens (the overlay is re-created with it)
  document.addEventListener("nse:theme", () => { if (Z.chartData && !root.hidden) drawChart(Z.chartData); });
  let resizeT = 0;
  window.addEventListener("resize", () => {
    window.clearTimeout(resizeT);
    resizeT = window.setTimeout(() => {
      // labels on or off at the 560 px breakpoint (spec 9.3: phones draw zones and lines, no text)
      const box = $("#az-chart-box");
      if (Z.chartData && box && Z.overlay && ((box.clientWidth < 560) === Z.overlay._labels)) drawChart(Z.chartData);
    }, 160);
  });

  window.NSEAnalyze = { show, run: go, state: Z };
})();
