/* The US half of "Analyze a stock" (docs/design/analysts.md 5). US ONLY: NYSE / Nasdaq stocks in US dollars, New York
   time with IST beside it. Plain ES2020, no build step. Uses window.NSEApp (app.js), window.NSEMoney (money.js: usd)
   and window.NSEAnalysts (analysts.js). Everything from the API is inserted as text.
   Honesty: the chances come from the stock's own daily history (a block bootstrap, not back-tested on US history yet)
   and read "about N%" with the horizon and the S&P 500 (SPY) base rate; analysts, fundamentals, 13F filers and news
   are shown beside them and never change them.

     window.NSEUSAnalyze.render(result, ctx)   ctx: {view, ask(params, onDone, onError), go(params)}
     window.NSEUSAnalyze.destroy()             removes the chart (called when the view changes) */
(function () {
  "use strict";

  const A = window.NSEApp;
  const Money = window.NSEMoney;
  if (!A || !Money) return;
  const { h, icon, trimNum, ok, tok, withTip, upFirst, announce } = A;
  // US digit grouping on this page (12,345,678), never the Indian lakh / crore grouping of NSEApp.nf
  const NF = {};
  const nf = (d) => NF[d] || (NF[d] = new Intl.NumberFormat("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const LWC = window.LightweightCharts;
  const SMC = window.NSESmc;
  const SMC_LAYER_LABEL = { zones: "Zones", structure: "Structure", liquidity: "Liquidity", range: "Range" };
  // US wording of the evidence note (nsetrader/us/smc.py EVIDENCE_NOTE_US): SMC was never tested on US history
  const SMC_NOTE_US = "SMC levels are descriptive. They have not been tested on US history; on NSE history they did not improve the odds of a rise beyond chance (see docs/research/smc-spec.md). They never change the chances above.";
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const usd = (x, d) => (ok(x) ? Money.usd(x, d) : "—");

  const HZ = { "1d": "1 day", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months" };
  const HZ_SPAN = { "1d": "the next session", "1w": "the week", "2w": "the two weeks", "1m": "the month", "3m": "the three months" };
  const PART_NAME = { technical: "Technical", fundamentals: "Fundamentals", copycat: "13F filers", news: "News" };
  const CAL_NOTE = "Not yet back-tested on US history: these are simulations from this stock's last two years, not a calibrated forecast.";
  const U = { r: null, ctx: null, chart: null, askReq: 0, layers: { zones: true, structure: true, liquidity: true, range: true } };

  function put(el) { el.replaceChildren.apply(el, Array.from(arguments).slice(1).flat(Infinity).filter((k) => k != null && k !== false)); return el; }
  function pWord(p) { if (!ok(p)) return "—"; if (p < 0.03) return "under 3%"; if (p > 0.97) return "over 97%"; return "about " + Math.round(p * 100) + "%"; }
  function pCell(p) { if (!ok(p)) return "—"; if (p < 0.03) return "<3%"; if (p > 0.97) return ">97%"; return Math.round(p * 100) + "%"; }
  function heatBin(p) { const v = (p || 0) * 100; return v < 5 ? 0 : v < 15 ? 1 : v < 30 ? 2 : v < 50 ? 3 : v < 70 ? 4 : 5; }
  function sgn(x, d, unit) { if (!ok(x)) return "—"; return (x > 0 ? "+" : x < 0 ? "−" : "") + nf(d == null ? 2 : d).format(Math.abs(x)) + (unit || ""); }
  function dirClass(x) { return !ok(x) || x === 0 ? "is-flat" : x > 0 ? "is-up" : "is-down"; }
  function scoreTone(s) { return !ok(s) ? "none" : s >= 55 ? "up" : s <= 45 ? "down" : "flat"; }
  function dayUS(d) {
    if (!d) return "—";
    const x = new Date(String(d).slice(0, 10) + "T12:00:00Z");
    if (isNaN(x)) return String(d);
    return x.toLocaleDateString("en-US", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
  }
  function dateYear(d) {
    if (!d) return "—";
    const x = new Date(String(d).slice(0, 10) + "T12:00:00Z");
    return isNaN(x) ? String(d) : x.toLocaleDateString("en-US", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  }
  function etTime(iso) {
    if (!iso) return "";
    const x = new Date(iso);
    if (isNaN(x)) return "";
    const et = x.toLocaleString("en-US", { timeZone: "America/New_York", weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
    const ist = x.toLocaleString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
    return et + " ET (" + ist + " IST)";
  }
  function link(url, text, cls) {
    if (!url || !/^https:\/\//i.test(url)) return h("span", { class: cls || null, text: text });
    return h("a", { class: cls || null, href: url, target: "_blank", rel: "noopener noreferrer", text: text });
  }
  function card(cls, id, kids) { return h("section", { class: "card az-card " + cls, "aria-labelledby": id }, kids); }
  function head(id, title, extra, sub) {
    return h("div", { class: "az-card__head" },
      h("div", { class: "az-card__titles" }, h("h2", { class: "section-title", id: id, text: title }), sub ? h("p", { class: "az-card__sub", text: sub }) : null),
      extra || null);
  }
  function scoreChip(score, label) {
    if (!ok(score)) return h("span", { class: "score-chip score-chip--none" }, "No score");
    return h("span", { class: "score-chip score-chip--" + scoreTone(score) }, h("b", { text: String(Math.round(score)) }), h("span", { text: "/100" }),
      label ? h("span", { class: "score-chip__label", text: label }) : null);
  }
  function unavailable(block, what) {
    return h("div", { class: "az-unavailable", role: "note" }, icon("info"),
      h("p", null, h("b", { text: what + " unavailable. " }), (block && (block.reason || block.text)) || "The source did not answer; the rest of the analysis still stands."));
  }

  // ------------------------------------------------------------------ header
  function headerCard(r) {
    const p = r.price || {};
    const pos = ok(p.position_52w) ? p.position_52w : null;
    const range = ok(pos) ? h("div", { class: "az-52w" },
      h("div", { class: "az-52w__labels" }, h("span", null, "52-week low ", h("b", { text: usd(p.low_52w) })), h("span", null, "high ", h("b", { text: usd(p.high_52w) }))),
      h("div", { class: "az-52w__track", role: "img", "aria-label": "Last price " + usd(p.last) + " is " + Math.round(pos * 100) + "% of the way from the 52-week low to the high" },
        h("i", { class: "az-52w__fill", style: { width: Math.max(0, Math.min(100, pos * 100)) + "%" } }),
        h("i", { class: "az-52w__mark", style: { left: Math.max(0, Math.min(100, pos * 100)) + "%" } })),
      h("p", { class: "az-52w__note", text: ok(p.from_52w_high_pct) ? (p.from_52w_high_pct >= 0 ? "At the 52-week high" : sgn(p.from_52w_high_pct, 1, "%") + " from the 52-week high") + " · " + Math.round(pos * 100) + "% of the way up the year's range" : "" })) : null;
    const st = r.market_status || {};
    const alts = (r.alternatives || []).filter((x) => x && x.ticker && x.ticker !== r.ticker);
    return h("section", { class: "card az-head usa-az-head", "aria-labelledby": "az-name" },
      h("div", { class: "az-head__id" },
        h("div", { class: "hero__eyebrow" }, h("span", { class: "eyebrow", text: "US stock analysis" }),
          h("span", { class: "badge badge--accent", text: "US only · NYSE / Nasdaq · US dollars" }),
          r.sector ? h("span", { class: "badge", text: r.sector }) : null,
          st.state && st.state !== "open" ? h("span", { class: "badge badge--plan" }, icon("calendar"), st.text || "NYSE closed") : null),
        h("h2", { class: "az-head__name", id: "az-name", tabindex: "-1" }, r.name || r.ticker),
        h("p", { class: "az-head__sym" }, h("b", { text: r.ticker }), r.industry ? h("span", { class: "muted", text: " · " + r.industry }) : null, r.cik ? h("span", { class: "muted", text: " · SEC CIK " + String(r.cik).replace(/^0+/, "") }) : null),
        alts.length ? h("p", { class: "az-head__also" }, h("span", { class: "muted", text: "Also matched: " }),
          alts.slice(0, 4).map((x, i) => [i ? ", " : "", h("button", { type: "button", class: "linkbtn", title: x.name || null, onclick: () => U.ctx && U.ctx.go({ ticker: x.ticker }), text: x.ticker })])) : null),
      p.available === false ? h("div", { class: "az-head__px" }, h("p", { class: "muted", text: p.reason || "No price." })) :
        h("div", { class: "az-head__px" },
          h("div", { class: "az-head__price" }, usd(p.last)),
          h("div", { class: "az-head__chg chg-arrow " + dirClass(p.change) }, sgn(p.change, 2) + " (" + sgn(p.change_pct, 2, "%") + ")"),
          h("div", { class: "az-head__asof", text: [p.as_of_text, p.provider ? upFirst(p.provider === "fixture" ? "offline sample" : p.provider) + ", delayed" : ""].filter(Boolean).join(" · ") })),
      range);
  }

  // ------------------------------------------------------------------ verdict
  function verdictCard(r) {
    const v = r.verdict || {};
    const label = v.label || "Neutral";
    const tone = label === "Bullish" ? "up" : label === "Bearish" ? "down" : "flat";
    const parts = v.parts || {};
    const chip = (x) => x === 1 ? h("span", { class: "sent sent--up" }, icon("up"), "Supports") : x === -1 ? h("span", { class: "sent sent--down" }, icon("down"), "Against")
      : x === 0 ? h("span", { class: "sent" }, icon("minus"), "Neutral") : h("span", { class: "sent usa-sent--none", text: "No data" });
    return card("az-verdict usa-verdict", "usa-verdict-title", [
      head("usa-verdict-title", "Verdict", h("span", { class: "badge", text: "4 signals" })),
      h("div", { class: "az-verdict__body" },
        h("div", { class: "az-verdict__left" },
          h("div", { class: "az-verdict__main" },
            h("div", { class: "az-verdict__label az-tone--" + tone }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), label),
            h("p", { class: "az-verdict__line" }, "Overall: ", h("b", { text: label }), " · agreement ", h("b", { text: v.agreement || "—" }), " signals with data")),
          h("p", { class: "az-honesty" }, icon("shield"), h("span", { text: v.honesty || "The chances come from this stock's own price history only; the verdict and the analysts are shown beside them and never change them." })),
          v.footnote ? h("p", { class: "az-small az-footnote", text: v.footnote }) : null),
        h("div", { class: "az-verdict__right" },
          h("ul", { class: "usa-parts", "aria-label": "The four signals" }, Object.keys(PART_NAME).map((k) => h("li", null,
            h("b", { text: PART_NAME[k] }), chip(parts[k])))),
          v.text ? h("p", { class: "az-small", text: v.text }) : null)),
    ]);
  }

  // ------------------------------------------------------------------ odds
  function cell(o, kind, hz, pct) { return (((o[kind] || {})[hz]) || []).find((x) => Math.abs(x.pct - pct) < 1e-9) || null; }
  function localAnswer(o, pct, hz) {
    const t = cell(o, "touch_up", hz, pct);
    if (!t) return null;
    const c = cell(o, "close_up", hz, pct);
    return { pct, horizon: hz, label: HZ[hz], p_touch: t.p, p_close: c ? c.p : null, price: t.price, local: true };
  }
  function oddsCard(r) {
    const o = r.odds || {};
    if (!o.available) return card("az-odds usa-odds", "usa-odds-title", [head("usa-odds-title", "How far could it go? (from its own history, not a forecast)"), unavailable(o, "The odds are")]);
    const q = o.query || {};
    const pctIn = h("input", { id: "usa-ask-pct", class: "az-ask__pct", inputmode: "decimal", autocomplete: "off", value: trimNum(ok(q.pct) ? q.pct : 5, 2), "aria-label": "Move in percent", "aria-describedby": "usa-ask-err" });
    const hzSel = h("select", { id: "usa-ask-hz", class: "az-ask__hz", "aria-label": "Within" },
      Object.keys(HZ).map((k) => h("option", { value: k, selected: k === (q.horizon || "1w") ? "selected" : null, text: HZ[k] })));
    const err = h("p", { class: "field__error", id: "usa-ask-err", role: "alert" });
    const form = h("form", { class: "az-ask", novalidate: true },
      h("span", { class: "az-ask__q" }, "Will it go up by "),
      h("span", { class: "input input--suffix input--small az-ask__box" }, pctIn, h("span", { class: "input__affix", "aria-hidden": "true", text: "%" })),
      h("span", { class: "az-ask__q" }, " in "),
      h("span", { class: "input input--select az-ask__sel" }, hzSel),
      h("span", { class: "az-ask__q" }, "?"),
      h("button", { class: "btn btn--accent az-ask__go", type: "submit" }, "Ask"));
    const answer = h("div", { class: "az-answer", id: "usa-answer", "aria-live": "polite" });
    form.addEventListener("submit", (e) => { e.preventDefault(); ask(); });
    hzSel.addEventListener("change", () => ask());
    const c = card("az-odds usa-odds", "usa-odds-title", [
      head("usa-odds-title", "How far could it go? (from its own history, not a forecast)", null,
        "From " + (r.name || r.ticker) + "'s own last two years of daily bars. Analysts, fundamentals, 13F filers and news do not change these numbers."),
      h("div", { class: "az-odds__grid" },
        h("div", { class: "az-odds__q" }, form, err, answer),
        h("div", { class: "az-odds__heat" }, heatmap(o, "touch_up", "Chance of touching each level within the period (any daily high counts)", true))),
      upsideBlock(o, r),
      moreBlock(o),
      h("div", { class: "az-method" },
        h("p", { class: "az-method__line" }, icon("info"), h("span", { text: "Method: " + (o.method || "block bootstrap of the stock's own daily bars") + (ok(o.atr_pct) ? ", ATR " + trimNum(o.atr_pct, 2) + "% a day" : "") + ". " + ((o.calibration && o.calibration.note) || CAL_NOTE) })),
        (o.notes || []).length ? h("ul", { class: "az-notes" }, o.notes.map((n) => h("li", { text: n }))) : null),
    ]);
    renderAnswer(answer, o, q);
    return c;
  }
  function renderAnswer(box, o, q) {
    if (!box) return;
    if (!q || !ok(q.p_touch)) { put(box, h("p", { class: "muted", text: "No answer for that question yet." })); return; }
    const hz = q.horizon || "1w";
    const lines = [];
    const base = q.base_rate && q.base_rate.horizon_ok !== false && !q.local ? q.base_rate : (o.query && o.query.horizon === hz && Math.abs((o.query.pct || 0) - q.pct) < 1e-9 ? o.query.base_rate : null);
    const hist = !q.local ? q.history : (o.query && o.query.horizon === hz && Math.abs((o.query.pct || 0) - q.pct) < 1e-9 ? o.query.history : null);
    if (hist && hist.text) lines.push(h("p", { class: "az-answer__line", text: hist.text }));
    const conf = (o.confidence_upside || {})[hz] || {};
    if (q.p_touch < 0.2 && ok(conf["50"])) {
      lines.push(h("p", { class: "az-answer__line az-answer__line--warn" }, icon("alert"), h("span", { text: "+" + trimNum(q.pct, 2) + "% in " + HZ[hz] + " is a stretch for this stock: " + pWord(q.p_touch) + " of the simulated paths got there. About +" + trimNum(conf["50"], 1) + "% is a 50/50 move." })));
    }
    if (hz === "3m") lines.push(h("p", { class: "az-answer__line az-answer__line--muted", text: q.note || "3-month numbers lean on the last two years, which may not repeat." }));
    lines.push(h("p", { class: "az-answer__line az-answer__line--muted", text: CAL_NOTE }));
    const closePart = ok(q.p_close) ? "; " + pWord(q.p_close) + " of closing " + (HZ_SPAN[hz] || HZ[hz]) + " at or above it" : "";
    put(box,
      h("div", { class: "az-answer__hero" },
        h("div", { class: "az-answer__p" }, h("small", { text: q.p_touch < 0.03 ? "under" : q.p_touch > 0.97 ? "over" : "about" }),
          q.p_touch < 0.03 ? "3%" : q.p_touch > 0.97 ? "97%" : Math.round(q.p_touch * 100) + "%"),
        h("p", { class: "az-answer__what" }, "chance of touching ", h("b", { text: "+" + trimNum(q.pct, 2) + "%" }), ok(q.price) ? " (" + usd(q.price) + ")" : "", " at some point within ", h("b", { text: HZ[hz] }), closePart + ".")),
      base && base.text ? h("p", { class: "az-answer__base" }, h("span", { class: "eyebrow", text: "Base rate" }), h("span", { text: base.text })) : null,
      lines);
  }
  function ask() {
    const r = U.r;
    if (!r || !r.odds) return;
    const err = $("#usa-ask-err");
    const raw = ($("#usa-ask-pct").value || "").replace(/[%\s,]/g, "");
    const pct = Number(raw);
    const hz = $("#usa-ask-hz").value;
    if (!raw || !isFinite(pct) || pct <= 0 || pct > 50) { err.textContent = "Type a move from 0.1% to 50%."; $("#usa-ask-pct").setAttribute("aria-invalid", "true"); return; }
    err.textContent = "";
    $("#usa-ask-pct").removeAttribute("aria-invalid");
    markHeat(pct, hz);
    syncUpside(r.odds, hz);
    const box = $("#usa-answer");
    const local = localAnswer(r.odds, pct, hz);
    if (local) { renderAnswer(box, r.odds, local); return; }
    if (!U.ctx || !U.ctx.ask) { put(box, h("p", { class: "muted", text: "Pick one of the moves in the grid." })); return; }
    const req = ++U.askReq;
    box.setAttribute("aria-busy", "true");
    box.prepend(h("p", { class: "az-answer__busy", role: "status" }, h("span", { class: "loader loader--sm", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")),
      "Simulating +" + trimNum(pct, 2) + "% in " + HZ[hz] + " from " + r.ticker + "'s history…"));
    U.ctx.ask({ ticker: r.ticker, target_pct: pct, horizon: hz }, (res) => {
      if (req !== U.askReq) return;
      box.removeAttribute("aria-busy");
      if (!res || res.ok === false || !res.odds || !res.odds.query) { put(box, h("p", { class: "muted", text: "Could not answer that question: " + ((res && res.message) || "no odds in the answer") + "." })); return; }
      const rq = res.odds.query;
      if (Math.abs((rq.pct || 0) - pct) > 1e-9 || rq.horizon !== hz) {
        // the sample (--mock) server answers one fixed question: never show it as the answer to another
        put(box, h("p", { class: "muted", text: "The server answered +" + trimNum(rq.pct, 2) + "% in " + (HZ[rq.horizon] || rq.horizon) + ", not the question asked (sample data answers only the moves in the grid). Pick a move from the grid." }));
        return;
      }
      U.r.odds.query = rq;
      renderAnswer(box, U.r.odds, res.odds.query);
    }, (msg) => {
      if (req !== U.askReq) return;
      box.removeAttribute("aria-busy");
      put(box, h("p", { class: "muted", text: "Could not answer that question: " + msg }));
    });
  }
  function heatmap(o, kind, caption, main) {
    const cols = (o.thresholds || []).slice();
    const hzs = (o.horizons || []).filter((x) => ((o[kind] || {})[x.key] || []).length);
    if (!cols.length || !hzs.length) return null;
    const q = o.query || {};
    const sign = kind === "touch_down" ? "−" : "+";
    const verb = kind === "touch_down" ? "dip to" : kind === "close_up" ? "close at or above" : "touch";
    const table = h("table", { class: "heat" + (main ? " heat--main" : ""), id: main ? "usa-heat" : null },
      h("caption", { text: caption }),
      h("thead", null, h("tr", null, h("th", { scope: "col", class: "heat__corner" }, h("span", { class: "hz-long", text: "Within" })),
        cols.map((c) => h("th", { scope: "col", text: sign + trimNum(c, 2) + "%" })))),
      h("tbody", null, hzs.map((hzo) => h("tr", null, h("th", { scope: "row" }, h("span", { class: "hz-long", text: hzo.label || HZ[hzo.key] }), h("span", { class: "hz-short", "aria-hidden": "true", text: hzo.key })),
        cols.map((c) => {
          const x = cell(o, kind, hzo.key, c);
          if (!x) return h("td", { class: "heat__na" }, h("span", { "aria-hidden": "true", text: "·" }), h("span", { class: "sr-only", text: "not computed" }));
          const td = h("td", { class: "heat__c heat-" + heatBin(x.p) + (main && q.horizon === hzo.key && Math.abs((q.pct || 0) - c) < 1e-9 ? " is-q" : ""), "data-hz": hzo.key, "data-pct": String(c) }, pCell(x.p));
          withTip(td, pCell(x.p) + " · " + sign + trimNum(c, 2) + "% within " + (hzo.label || HZ[hzo.key]),
            upFirst(pWord(x.p)) + " chance to " + verb + " " + sign + trimNum(c, 2) + "%" + (ok(x.price) ? " (" + usd(x.price) + ")" : "") + "." + (main ? " Click to ask this question." : ""));
          if (main) td.addEventListener("click", () => { $("#usa-ask-pct").value = trimNum(c, 2); $("#usa-ask-hz").value = hzo.key; ask(); });
          return td;
        })))));
    const legend = h("ul", { class: "heat-legend", "aria-label": "Colour key" },
      ["under 5%", "5-15%", "15-30%", "30-50%", "50-70%", "70% or more"].map((t, i) => h("li", null, h("span", { class: "heat-sw heat-" + i }), t)));
    return h("div", { class: "heat-wrap" }, h("div", { class: "table-scroll heat-scroll" }, table), main ? legend : null);
  }
  function markHeat(pct, hz) {
    $$("#usa-heat td.is-q").forEach((td) => td.classList.remove("is-q"));
    const td = $("#usa-heat td[data-hz='" + hz + "'][data-pct='" + String(pct) + "']");
    if (td) td.classList.add("is-q");
  }
  function upsideSentence(c) {
    return "4 in 5 simulated paths reached at least +" + trimNum(c["80"], 1) + "% · 1 in 2 reached +" + trimNum(c["50"], 1) + "% · 1 in 5 reached +" + trimNum(c["20"], 1) + "%.";
  }
  function syncUpside(o, hz) {
    const c = (o.confidence_upside || {})[hz];
    const line = $("#usa-upside-line");
    if (line && c) put(line, h("span", { class: "muted", text: HZ[hz] + ": " }), upsideSentence(c));
  }
  function upsideBlock(o, r) {
    const up = o.confidence_upside || {}, dn = o.confidence_downside || {};
    const hzs = (o.horizons || []).filter((x) => up[x.key]);
    if (!hzs.length) return null;
    const hz = (o.query && o.query.horizon) || "1w";
    const last = r.price && r.price.last;
    const td = (v) => h("td", null, h("b", { text: "+" + trimNum(v, 1) + "%" }), ok(last) ? h("small", { text: usd(last * (1 + v / 100), 0) }) : null);
    return h("div", { class: "az-upside" },
      h("h3", { class: "az-h3", text: "Upside at 80 / 50 / 20% confidence" }),
      up[hz] ? h("p", { class: "az-upside__line", id: "usa-upside-line" }, h("span", { class: "muted", text: HZ[hz] + ": " }), upsideSentence(up[hz])) : null,
      h("div", { class: "table-scroll" }, h("table", { class: "mini-table az-upside__table" },
        h("caption", { class: "sr-only", text: "The move reached by 4 in 5, 1 in 2 and 1 in 5 simulated paths, by horizon" }),
        h("thead", null, h("tr", null, ["Within", "4 in 5 reached", "1 in 2", "1 in 5", "1 in 2 dipped"].map((t) => h("th", { scope: "col", text: t })))),
        h("tbody", null, hzs.map((x) => h("tr", null, h("th", { scope: "row", text: x.label || HZ[x.key] }), td(up[x.key]["80"]), td(up[x.key]["50"]), td(up[x.key]["20"]),
          h("td", { text: dn[x.key] && ok(dn[x.key]["50"]) ? "−" + trimNum(dn[x.key]["50"], 1) + "%" : "—" })))))));
  }
  function moreBlock(o) {
    const body = h("div", { class: "az-more__body", id: "usa-more", hidden: true },
      heatmap(o, "close_up", "Chance of closing at or above each level at the end of the period", false),
      heatmap(o, "touch_down", "Chance of dipping to each level at some point within the period (any daily low counts)", false));
    const btn = h("button", { type: "button", class: "btn btn--ghost btn--sm az-more__btn", "aria-expanded": "false", "aria-controls": "usa-more" }, "Show the closing level and the downside");
    btn.addEventListener("click", () => {
      const open = body.hidden;
      body.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      btn.textContent = open ? "Hide the closing level and the downside" : "Show the closing level and the downside";
    });
    return h("div", { class: "az-more" }, btn, body);
  }

  // ------------------------------------------------------------------ chart
  function chartCard(r) {
    const c = r.chart || {};
    return h("section", { class: "card chart-card az-chart usa-chart", "aria-labelledby": "usa-chart-title" },
      h("div", { class: "chart-card__head" },
        h("div", { class: "chart-card__title" }, h("h2", { class: "section-title", id: "usa-chart-title", text: r.ticker + " daily chart with Smart Money Concepts" }),
          h("span", { class: "muted", style: { "font-size": "12.5px" }, text: "Daily candles · EMA 20 / 50 / 200 · SMC zones, structure and liquidity · US dollars" }))),
      h("div", { class: "chart-readout", id: "usa-readout", "aria-hidden": "true" }),
      h("ul", { class: "chart-legend", id: "usa-legend", "aria-label": "Chart legend" }),
      h("div", { class: "chart-box", id: "usa-chart-box", role: "img", "aria-label": "Daily price chart of " + r.ticker + " with EMA 20, 50 and 200" },
        c.available === false || !(c.bars || []).length ? h("div", { class: "chart-box__msg", text: "No chart: " + (c.reason || "no daily bars") + "." }) : h("div", { class: "chart-box__msg", text: "Loading chart…" })),
      h("p", { class: "smc-note", id: "usa-smc-note" }),
      h("div", { class: "chart-foot" }, h("span", { text: (c.provider === "fixture" ? "Offline sample" : c.provider ? upFirst(c.provider) : "Nasdaq") + " · delayed daily bars" }),
        h("span", null, "Charts by ", h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener noreferrer", text: "TradingView" }), " Lightweight Charts™")));
  }
  function destroy() {
    if (U.chart) { try { U.chart.remove(); } catch (e) { /* gone */ } }
    U.chart = null;
  }
  function drawChart() {
    const r = U.r;
    const box = $("#usa-chart-box");
    const bars = (r && r.chart && r.chart.bars) || [];
    if (!box || !bars.length) return;
    destroy();
    box.replaceChildren();
    if (!LWC) { box.replaceChildren(h("div", { class: "chart-box__msg", text: "The chart library did not load." })); return; }
    const narrow = box.clientWidth < 560;
    const chart = LWC.createChart(box, {
      autoSize: true,
      layout: { background: { type: "solid", color: tok("--surface") }, textColor: tok("--axis-text"), fontFamily: getComputedStyle(document.body).fontFamily, fontSize: 11, attributionLogo: true },
      grid: { vertLines: { visible: false }, horzLines: { color: tok("--grid"), style: 0 } },
      rightPriceScale: { borderColor: tok("--axis"), scaleMargins: { top: 0.08, bottom: 0.2 } },
      timeScale: { borderColor: tok("--axis"), timeVisible: false, rightOffset: 6, barSpacing: 6, minBarSpacing: 2 },
      crosshair: { mode: LWC.CrosshairMode.Normal,
        vertLine: { color: tok("--axis-text"), width: 1, style: 0, labelBackgroundColor: tok("--raised-hover") },
        horzLine: { color: tok("--axis-text"), width: 1, style: 0, labelBackgroundColor: tok("--raised-hover") } },
      localization: { locale: "en-US", priceFormatter: (x) => "$" + nf(2).format(x) },
    });
    U.chart = chart;
    const candles = chart.addCandlestickSeries({
      upColor: "rgba(0,0,0,0)", downColor: tok("--candle-down"), borderUpColor: tok("--candle-up"), borderDownColor: tok("--candle-down"),
      wickUpColor: tok("--candle-up"), wickDownColor: tok("--candle-down"), borderVisible: true, priceLineVisible: false, lastValueVisible: true,
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    });
    candles.setData(bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close })));
    const vol = chart.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 }, visible: false });
    const vUp = tok("--volume-up"), vDown = tok("--volume-down");
    vol.setData(bars.map((b) => ({ time: b.time, value: b.volume, color: b.close >= b.open ? vUp : vDown })));
    const lines = [{ key: "ema20", name: "EMA 20", c: "--series-1" }, { key: "ema50", name: "EMA 50", c: "--series-2" }, { key: "ema200", name: "EMA 200", c: "--series-3" }];
    lines.forEach((x) => {
      const pts = bars.filter((b) => ok(b[x.key])).map((b) => ({ time: b.time, value: b[x.key] }));
      x.series = chart.addLineSeries({ color: tok(x.c), lineWidth: 2, priceLineVisible: false, lastValueVisible: !narrow, crosshairMarkerVisible: false,
        priceFormat: { type: "price", precision: 2, minMove: 0.01 } });
      x.series.setData(pts);
      x.on = true;
    });
    // SMC overlay on the daily candles (nsetrader/us/smc.py drawables, the same primitive as the NSE chart)
    const sm = r.smc || {};
    const draw = sm.available && sm.drawables && sm.drawables["1d"];
    let overlay = null, colours = null;
    if (SMC && draw && draw.length) {
      colours = SMC.colours(tok);
      overlay = new SMC.Overlay(draw, colours, { times: bars.map((b) => b.time), labels: !narrow, layers: U.layers });
      candles.attachPrimitive(overlay);
      candles.setMarkers(SMC.markers(draw, colours, U.layers, !narrow));
    }
    const n = bars.length;
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - (narrow ? 70 : 130)), to: n + 4 });
    const legend = $("#usa-legend");
    const vals = {};
    const items = lines.map((x) => {
      const b = h("b", { text: "" });
      vals[x.key] = b;
      const btn = h("button", { type: "button", "aria-pressed": "true", title: "Show or hide " + x.name }, h("span", { class: "linekey", style: { "--c": tok(x.c) } }), x.name + " ", b);
      btn.addEventListener("click", () => { x.on = !x.on; x.series.applyOptions({ visible: x.on }); btn.setAttribute("aria-pressed", String(x.on)); });
      return h("li", null, btn);
    });
    if (overlay) {
      const cnt = SMC.counts(draw);
      items.push(h("li", { class: "sep", "aria-hidden": "true" }));
      items.push(h("li", { class: "lv smc-legend__label" }, h("span", { class: "eyebrow", text: "SMC" })));
      SMC.LAYERS.forEach((k) => {
        const btn = h("button", { type: "button", class: "smc-toggle smc-toggle--" + k, "aria-pressed": String(U.layers[k] !== false), title: "Show or hide SMC " + SMC_LAYER_LABEL[k].toLowerCase() },
          h("span", { class: "smc-glyph smc-glyph--" + k, "aria-hidden": "true" }), SMC_LAYER_LABEL[k], h("small", { text: String(cnt[k] || 0) }));
        btn.addEventListener("click", () => {
          U.layers[k] = U.layers[k] === false;
          btn.setAttribute("aria-pressed", String(U.layers[k]));
          overlay.setLayers(U.layers);
          candles.setMarkers(SMC.markers(draw, colours, U.layers, !narrow));
        });
        items.push(h("li", null, btn));
      });
    }
    if (legend) legend.replaceChildren.apply(legend, items);
    const note = $("#usa-smc-note");
    if (note) put(note, sm.available ? h("span", { class: "smc-note__text", text: smcText(sm) }) : h("span", { class: "smc-note__text", text: "SMC: " + (sm.reason || "not available") + "." }),
      h("span", { class: "smc-note__ev" }, icon("info"), h("span", { text: sm.evidence_note || SMC_NOTE_US })));
    const readout = $("#usa-readout");
    const byTime = new Map(bars.map((b, i) => [b.time, i]));
    const show = (i) => {
      const b = bars[i];
      if (!b || !readout) return;
      const prev = i > 0 ? bars[i - 1].close : null;
      const chg = ok(prev) && prev ? (b.close / prev - 1) * 100 : null;
      put(readout, h("span", null, h("b", { text: dayUS(b.time) })),
        h("span", null, "O ", h("b", { text: nf(2).format(b.open) })), h("span", null, "H ", h("b", { text: nf(2).format(b.high) })),
        h("span", null, "L ", h("b", { text: nf(2).format(b.low) })), h("span", null, "C ", h("b", { text: nf(2).format(b.close) })),
        ok(chg) ? h("span", { class: chg < 0 ? "down" : "up", text: sgn(chg, 2, "%") }) : null, h("span", null, "Vol ", h("b", { text: nf(0).format(b.volume || 0) })));
      lines.forEach((x) => { vals[x.key].textContent = ok(b[x.key]) ? nf(2).format(b[x.key]) : "—"; });
    };
    show(n - 1);
    chart.subscribeCrosshairMove((param) => { if (!param || param.time == null || !byTime.has(param.time)) { show(n - 1); return; } show(byTime.get(param.time)); });
  }

  // ------------------------------------------------------------------ technical, fundamentals, 13F, news
  // the summary without the evidence note (it is shown once, on its own line)
  function smcText(sm) {
    const s = String(sm.summary || "");
    const ev = sm.evidence_note || SMC_NOTE_US;
    const i = s.indexOf(ev);
    return (i >= 0 ? s.slice(0, i) : s).trim();
  }
  function zoneTxt(z) {
    if (!z) return null;
    const d = ok(z.dist_atr) ? (z.inside ? "price is inside it" : trimNum(Math.abs(z.dist_atr), 1) + " ATR " + (z.dist_atr < 0 ? "below" : "above")) : null;
    return usd(z.bottom) + " – " + usd(z.top) + (d ? " · " + d : "") + (z.status && z.status !== "fresh" ? " · " + z.status : "");
  }
  function poolTxt(q) {
    if (!q) return null;
    const kind = q.kind === "equal" ? (q.side === "bsl" ? "equal highs " : "equal lows ") : q.kind === "swing" ? (q.side === "bsl" ? "swing high " : "swing low ") : "";
    return kind + usd(q.level);
  }
  function smcBlock(r) {
    const sm = r.smc || {};
    if (!sm.available) return h("div", { class: "usa-smc" }, h("span", { class: "eyebrow", text: "Smart Money Concepts (1D)" }),
      h("p", { class: "muted", text: "Not available: " + (sm.reason || "no daily bars") + "." }), h("p", { class: "az-small", text: sm.evidence_note || SMC_NOTE_US }));
    const z = sm.zones || {}, liq = sm.liquidity || {}, pd = sm.premium_discount || {}, le = sm.last_event;
    const rows = [
      ["Structure", (sm.bias ? upFirst(sm.bias) : "—") + (sm.internal_trend ? " · internal " + sm.internal_trend : "")],
      ["Last break", le ? (le.scope === "internal" ? "Internal " : "") + le.type + " " + (le.dir === "up" ? "up" : "down") + " at " + usd(le.level) + " · " + dayUS(le.time) + (ok(le.bars_ago) ? " (" + le.bars_ago + " bars ago)" : "") : "none yet"],
      ["Range", pd.zone ? upFirst(pd.zone) + " of " + usd((pd.range || [])[0]) + " – " + usd((pd.range || [])[1]) + (ok(pd.eq) ? " · equilibrium " + usd(pd.eq) : "") : "—"],
      ["Bullish order block", zoneTxt((z.bullish_ob || [])[0]) || "none near"],
      ["Bearish order block", zoneTxt((z.bearish_ob || [])[0]) || "none near"],
      ["Fair value gap below", zoneTxt((z.bullish_fvg || [])[0]) || "none open"],
      ["Fair value gap above", zoneTxt((z.bearish_fvg || [])[0]) || "none open"],
      ["Liquidity below", poolTxt((liq.sell_side || [])[0]) || "—"],
      ["Liquidity above", poolTxt((liq.buy_side || [])[0]) || "—"],
    ];
    if (sm.recent_sweep) rows.push(["Recent sweep", (sm.recent_sweep.side === "bsl" ? "Buy-side " : "Sell-side ") + usd(sm.recent_sweep.level) + " · " + dayUS(sm.recent_sweep.time)]);
    return h("div", { class: "usa-smc" },
      h("span", { class: "eyebrow", text: "Smart Money Concepts (1D)" }),
      h("p", { class: "az-lede", text: smcText(sm) }),
      h("dl", { class: "usa-smc__rows" }, rows.map((x) => h("div", null, h("dt", { text: x[0] }), h("dd", { text: x[1] })))),
      h("p", { class: "smc-note__ev" }, icon("info"), h("span", { text: sm.evidence_note || SMC_NOTE_US })));
  }
  function techCard(r) {
    const t = r.technical || {};
    if (t.available === false) return card("usa-tech", "usa-tech-title", [head("usa-tech-title", "Technical"), unavailable(t, "The technical reading is")]);
    const ind = t.indicators || {};
    const tiles = [["RSI 14", ok(ind.rsi14) ? trimNum(ind.rsi14, 1) : "—"], ["ATR", ok(ind.atr_pct) ? trimNum(ind.atr_pct, 2) + "% a day" : "—"], ["Volume", ok(ind.rvol) ? trimNum(ind.rvol, 2) + "×" : "—"],
      ["EMA 20", usd(ind.ema20)], ["EMA 50", usd(ind.ema50)], ["EMA 200", usd(ind.ema200)], ["3-month return", ok(ind.return_3m_pct) ? sgn(ind.return_3m_pct, 1, "%") : "—"],
      ["vs S&P 500", ok(ind.vs_spy_3m_pp) ? sgn(ind.vs_spy_3m_pp, 1, " pp") : "—"]];
    return card("usa-tech", "usa-tech-title", [
      head("usa-tech-title", "Technical + SMC", scoreChip(t.score, t.label), "Trend 35, momentum 20, vs the S&P 500 20, volume 10, 52-week range 15 points; SMC is shown beside the score, not in it"),
      t.summary ? h("p", { class: "az-lede", text: t.summary }) : null,
      h("ul", { class: "checklist" }, (t.signals || []).map((x) => h("li", null,
        h("span", { class: "ci ci--" + (x.ok ? "ok" : "no"), title: x.ok ? "Supports a rise" : "Does not" }, icon(x.ok ? "check" : "minus")),
        h("span", null, h("span", { class: "name", text: x.name }), h("span", { class: "val" }, x.value, x.detail ? h("small", { class: "muted", text: " · " + x.detail }) : null),
          h("span", { class: "sr-only", text: x.ok ? " (supports a rise)" : " (does not)" }))))),
      h("dl", { class: "az-ind" }, tiles.map((x) => h("div", null, h("dt", { text: x[0] }), h("dd", { text: x[1] })))),
      (t.setups || []).length ? h("div", { class: "az-setups" }, h("span", { class: "eyebrow", text: "Chart setups at the last close" }),
        h("ul", null, t.setups.map((x) => h("li", null, h("b", { text: x.label }), " · " + (x.mode === "pending" ? "waiting: " : "") + "entry " + usd(x.entry) + ", stop " + usd(x.stop) + (ok(x.score) ? " · score " + trimNum(x.score, 0) : "")))),
        h("p", { class: "az-small", text: "These are the US stocks tab's setups; use that tab for a plan sized to your dollars and risk." })) : null,
      smcBlock(r),
    ]);
  }
  function fundCard(r) {
    const f = r.fundamentals || {};
    if (f.available === false || !ok(f.score)) return card("az-fund usa-fund", "usa-fund-title", [head("usa-fund-title", "Fundamentals (SEC filings)"), unavailable(f, "Fundamentals are")]);
    const m = f.metrics || {};
    const cov = ok(f.coverage) ? Math.round(f.coverage * 100) : null;
    return card("az-fund usa-fund", "usa-fund-title", [
      head("usa-fund-title", "Fundamentals (SEC filings)", scoreChip(f.score, f.score >= 60 ? "Strong" : f.score < 40 ? "Weak" : "Fair"),
        "From " + (m.form || "10-Q / 10-K") + " company facts" + (m.period_end ? ", quarter ending " + dateYear(m.period_end) : "") + (m.filed ? ", filed " + dateYear(m.filed) : "")),
      cov != null ? h("div", { class: "az-cov usa-cov" },
        h("div", { class: "az-cov__row" }, h("span", { text: "Coverage" }), h("b", { text: cov + "% of the checks had data" })),
        h("div", { class: "az-cov__track", role: "img", "aria-label": "Coverage " + cov + "%" }, h("i", { style: { width: cov + "%" } }))) : null,
      h("div", { class: "table-scroll" }, h("table", { class: "mini-table az-texty usa-checks" },
        h("caption", { class: "sr-only", text: "Fundamentals checks" }),
        h("thead", null, h("tr", null, ["Check", "Value", "Score", "Weight"].map((c) => h("th", { scope: "col", text: c })))),
        h("tbody", null, (f.checks || []).map((c) => h("tr", null, h("th", { scope: "row", text: c.name }), h("td", { class: "az-wrap", text: c.text || (ok(c.value) ? String(c.value) : "—") }),
          h("td", { text: ok(c.score) ? Math.round(c.score * 100) + "/100" : "—" }), h("td", { text: ok(c.weight) ? "×" + c.weight : "" })))))),
      h("dl", { class: "vtiles" },
        h("div", { class: "vtile" }, h("dt", { text: "P/E (TTM)" }), h("dd", null, h("b", { text: ok(f.pe) ? trimNum(f.pe, 1) : "—" }))),
        h("div", { class: "vtile" }, h("dt", { text: "EPS (TTM)" }), h("dd", null, h("b", { text: usd(m.eps_ttm) }))),
        h("div", { class: "vtile" }, h("dt", { text: "Net margin (TTM)" }), h("dd", null, h("b", { text: ok(m.net_margin_ttm) ? trimNum(m.net_margin_ttm, 1) + "%" : "—" }))),
        h("div", { class: "vtile" }, h("dt", { text: "Debt / equity" }), h("dd", null, h("b", { text: ok(m.debt_to_equity) ? trimNum(m.debt_to_equity, 2) : "—" })))),
      f.text ? h("p", { class: "az-small", text: upFirst(f.text) + "." }) : null,
      f.source ? h("p", { class: "az-small" }, "Source: ", link(f.source, "SEC EDGAR company facts"), ". It describes reported numbers; it is not a valuation and never changes a probability.") : null,
    ]);
  }
  function copyCard(r) {
    const c = r.copycat || {};
    const items = c.items || [];
    return card("usa-copy", "usa-copy-title", [
      head("usa-copy-title", "13F filers (what notable funds held)", null, "Berkshire Hathaway and other notable 13F filers, last quarter against the one before"),
      c.available === false ? unavailable(c, "13F data is") : h("p", { class: "az-lede", text: upFirst(c.text || "No filer data.") + "." }),
      items.length ? h("div", { class: "table-scroll" }, h("table", { class: "mini-table az-texty" },
        h("thead", null, h("tr", null, ["Filer", "Status", "Change", "Share of its 13F", "Quarter"].map((t) => h("th", { scope: "col", text: t })))),
        h("tbody", null, items.map((x) => h("tr", null, h("th", { scope: "row", class: "az-wrap", text: x.filer }),
          h("td", { text: upFirst(String(x.status || "").toLowerCase()) }), h("td", { text: ok(x.change_pct) ? sgn(x.change_pct, 1, "%") : "—" }),
          h("td", { text: ok(x.pct_of_13f) ? trimNum(x.pct_of_13f, 2) + "%" : "—" }), h("td", { text: x.period ? dateYear(x.period) : "—" })))))) : null,
      c.caveat ? h("p", { class: "az-small", text: c.caveat }) : null,
    ]);
  }
  function newsCard(r) {
    const n = r.news || {};
    const items = n.items || [];
    return card("az-news usa-news", "usa-news-title", [
      head("usa-news-title", "News", null, "Nasdaq headlines for " + r.ticker + (n.text ? " · " + n.text : "")),
      n.available === false ? unavailable(n, "Headlines are") : items.length ? h("ul", { class: "news-list" }, items.map((it) => h("li", { class: "news-item usa-news-item" },
        h("div", { class: "news-item__body" },
          link(it.link, it.title, "news-item__title"),
          h("p", { class: "news-item__meta" }, h("span", { text: [it.by, it.published ? etTime(it.published) : null].filter(Boolean).join(" · ") }),
            (it.tags || []).map((t) => h("span", { class: "tag", text: t }))))))) : h("p", { class: "muted", text: "No headlines in the last two weeks." }),
      (n.caution || []).length ? h("p", { class: "az-small az-conflict" }, icon("alert"), h("span", { text: "Check: " + n.caution[0] })) : null,
      h("p", { class: "az-small", text: "Headlines are leads, not facts: open the story before acting on it." }),
    ]);
  }
  function warnCard(r) {
    const w = r.warnings || [];
    const notes = (r.data && r.data.notes) || [];
    if (!w.length && !notes.length) return null;
    return h("div", { class: "az-warn" },
      w.length ? h("div", { class: "banner banner--warn banner--warnings", role: "note" }, icon("alert"), h("ul", null, w.map((x) => h("li", { text: x })))) : null,
      notes.length ? h("div", { class: "banner banner--info banner--compact", role: "note" }, icon("info"), h("ul", null, notes.map((x) => h("li", { text: x })))) : null);
  }
  function footCard(r) {
    const notes = r.notes || {};
    const g = r.generated_at || {};
    const tm = (r.data && r.data.timings_s) || {};
    return h("section", { class: "az-disclaimer", "aria-label": "Disclaimer" },
      h("p", null, h("b", { text: "Not investment advice. " }), r.disclaimer || "Educational tool, not investment advice."),
      notes.lrs ? h("p", { class: "az-small", text: notes.lrs }) : null,
      notes.probability ? h("p", { class: "az-small", text: notes.probability }) : null,
      h("p", { class: "az-small", text: "Generated " + (g.text || "") + (ok(tm.total) ? " in " + trimNum(tm.total, 1) + " s" : "") + ". Earnings, news or a market fall can do what history never did." }));
  }

  // ------------------------------------------------------------------ render
  function render(r, ctx) {
    U.r = r;
    U.ctx = ctx || {};
    const view = (ctx && ctx.view) || $("#az-view");
    if (!view) return;
    destroy();
    const AN = window.NSEAnalysts;
    const opts = { money: (x, d) => usd(x, d), idPrefix: "usa", market: "US" };
    view.replaceChildren(h("div", { class: "az-grid usa-az" },
      headerCard(r),
      AN && AN.finalCard ? AN.finalCard(r.summary, opts) : null,
      AN ? AN.summaryCard(r.summary, opts) : null,
      verdictCard(r),
      oddsCard(r),
      AN ? AN.analystsCard(r.analysts, opts) : h("p", { class: "muted", text: "The analysts card did not load (static/analysts.js)." }),
      chartCard(r), techCard(r), copyCard(r), fundCard(r), newsCard(r), warnCard(r), footCard(r)));
    drawChart();
    const q = (r.odds && r.odds.query) || {};
    const ind = (r.analysts && r.analysts.indicator) || {};
    announce("Analysis of " + r.ticker + ". " + (r.verdict ? "Overall " + r.verdict.label + ". " : "") +
      (ok(q.p_touch) ? upFirst(pWord(q.p_touch)) + " chance of touching +" + trimNum(q.pct) + "% within " + HZ[q.horizon] + ". " : "") +
      (ind.label ? "Analysts: " + ind.label + "." : ""));
  }

  document.addEventListener("nse:theme", () => { if (U.chart && $("#usa-chart-box")) drawChart(); });

  window.NSEUSAnalyze = { render, destroy, state: U };
})();
