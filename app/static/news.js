/* "News" tab (docs/design/news.md §4, §5, §10). Plain ES2020, no build step. Uses window.NSEApp (app.js).
   GET /api/news: world and India headlines from The Economic Times with their sentiment and a macro digest.
   POST /api/news-picks: a job like /api/pick; its result is {news: newspicks.suggest(), pick: picker.pick() on the
   news symbols, reason}. The ideas are shown with the picker's own cards. Honesty: the sentiment is a reading of
   headlines, not a forecast; it never changes a probability, and every view carries the note and the disclaimer.
   Everything from the API is inserted as text. */
(function () {
  "use strict";

  const A = window.NSEApp;
  const root = document.getElementById("news-tab");
  if (!A || !root) return;
  const { h, icon, inr, nf, trimNum, ok, dayLabel, istTime, getJSON, apiUrl, announce, baseSym, plural, upFirst,
    engineChip, headlineRow, signed2, newsWhen } = A;
  const Money = window.NSEMoney;
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  const NOTE = "News sentiment read from headlines, not a forecast; it never changes a probability.";
  const DISCLAIMER = "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Probabilities are simulations from past prices, not promises.";
  const STAGES = ["News", "Prices", "Setups", "Simulation", "Ranking"];
  const PERIODS = [["intraday", "Intraday"], ["2d", "2 days"], ["1w", "1 week"], ["2w", "2 weeks"], ["1m", "1 month"], ["3m", "3 months"]];
  const SHOW = 8;

  const N = { market: null, marketErr: null, loading: false, mreq: 0, ideas: null, job: null, poll: 0, started: 0, busy: false,
    built: false, demoRan: false };

  // ------------------------------------------------------------------ helpers
  function toneOf(label) { return label === "bullish" || label === "risk-on" || label === "positive" ? "up" : label === "bearish" || label === "risk-off" || label === "negative" ? "down" : "flat"; }
  function toneIcon(t) { return icon(t === "up" ? "up" : t === "down" ? "down" : "minus"); }
  function genLabel(iso) { return iso ? dayLabel(iso) + ", " + istTime(iso) : ""; }
  // the digest cites headlines by their prompt index ("I3: ...", "W2: ..."): not useful on the page
  function noRefs(t) { return String(t || "").replace(/\b[WI]\d+(?:\s*,\s*[WI]\d+)*:\s*/g, ""); }
  function put(el) { el.replaceChildren.apply(el, Array.from(arguments).slice(1).flat(Infinity).filter((k) => k != null && k !== false)); return el; }
  function footNote(note, disclaimer) {
    return h("div", { class: "nw-foot", role: "note" }, h("p", null, icon("info"), h("span", { text: upFirst(note || NOTE) })),
      h("p", null, h("b", { text: "Not investment advice. " }), disclaimer || DISCLAIMER));
  }

  // ------------------------------------------------------------------ shell
  function build() {
    if (N.built) return;
    N.built = true;
    window.setTimeout(() => syncSide(false), 0);
    root.replaceChildren(
      h("section", { class: "card nw-head", "aria-labelledby": "nw-title" },
        h("div", { class: "nw-head__text" },
          h("h1", { class: "nw-head__title", id: "nw-title", text: "News" }),
          h("p", { class: "nw-head__lede", text: "Today's world and India headlines from one source, The Economic Times, each read for its sentiment; the market mood they add up to; and stock ideas that follow from them, checked by the picker on their charts." })),
        h("div", { class: "nw-head__side", id: "nw-head-side" })),
      h("div", { class: "nw-main", id: "nw-main", tabindex: "-1" },
        h("div", { id: "nw-market", class: "nw-market" }, loadingCard("Reading The Economic Times…"))),
      ideasCard());
  }
  function loadingCard(text) {
    return h("section", { class: "card nw-loading", "aria-busy": "true" },
      h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), h("span", { text: text }));
  }

  // ------------------------------------------------------------------ market news (GET /api/news)
  async function loadMarket(force) {
    const req = ++N.mreq;
    N.loading = true;
    const box = $("#nw-market");
    if (box && (!N.market || force)) put(box, loadingCard(force ? "Refreshing the headlines…" : "Reading The Economic Times…"));
    try {
      const { res, data } = await getJSON(apiUrl("/api/news", { hours: 24 }));
      if (req !== N.mreq) return;
      if (!res.ok || !data) throw Object.assign(new Error((data && data.error) || "The server answered HTTP " + res.status + "."), { status: res.status });
      N.market = data;
      N.marketErr = null;
    } catch (err) {
      if (req !== N.mreq) return;
      N.marketErr = err;
    }
    N.loading = false;
    renderMarket();
  }
  function renderMarket() {
    const box = $("#nw-market");
    const side = $("#nw-head-side");
    if (!box) return;
    const m = N.market;
    if (N.marketErr && !m) {
      const e = N.marketErr;
      put(box, h("section", { class: "card state", role: "alert" },
        h("div", { class: "state__icon state__icon--error" }, icon("x")),
        h("h2", { class: "state__title", text: e.status === 503 ? "The news module is not available yet" : "The news could not be read" }),
        h("p", { class: "state__text", text: String(e.message || e) }),
        e.status === 503 ? h("p", { class: "state__text" }, "To see the screen with sample data, start the server with ", h("code", { text: "python3 app/server.py --mock" }), ".") : null,
        h("div", { class: "state__actions" }, h("button", { class: "btn", type: "button", onclick: () => loadMarket(true) }, icon("retry"), "Try again"))));
      if (side) put(side);
      return;
    }
    if (!m) return;
    const g = m.gemini || {};
    const refresh = h("button", { class: "btn btn--ghost btn--sm", type: "button", onclick: () => loadMarket(true), "aria-label": "Refresh the headlines" }, icon("retry"), h("span", { text: "Refresh" }));
    if (side) {
      put(side,
        engineChip(m.engine, m.engine_reason, m.engine === "lexicon" ? null : m.model),
        h("span", { class: "nw-head__meta" }, "Source ", h("b", { text: m.source || "The Economic Times" }), " · last " + (m.hours || 24) + " h",
          m.generated_at ? [" · read ", h("b", { text: genLabel(m.generated_at) })] : null),
        g.available && ok(g.calls_last_hour) && ok(g.max_calls_per_hour) ? h("span", { class: "nw-head__meta", title: g.paused_reason || null, text: "Gemini calls this hour " + g.calls_last_hour + " of " + g.max_calls_per_hour }) : null,
        m.mock ? h("span", { class: "badge badge--plan", title: "Fixed sample from app/mock" }, "Sample") : null,
        refresh);
    }
    const notes = (m.notes || []).filter(Boolean);
    put(box,
      macroCard(m),
      h("div", { class: "nw-cols" }, headlinesCard("world", "World", m.world || {}, m), headlinesCard("india", "India", m.india || {}, m)),
      notes.length ? h("div", { class: "banner banner--info banner--compact", role: "note" }, icon("info"), h("ul", null, notes.map((t) => h("li", { text: t })))) : null,
      footNote(m.note, m.disclaimer));
  }

  function macroCard(m) {
    const d = m.macro || {};
    const label = d.label || "neutral";
    const tone = toneOf(label);
    const score = ok(d.risk_score) ? Math.max(-1, Math.min(1, d.risk_score)) : null;
    const meter = score == null ? null : h("div", { class: "div-meter", role: "img", "aria-label": "Risk score " + signed2(score) + " on a scale from −1 (risk-off) to +1 (risk-on)" },
      h("div", { class: "div-meter__track" }, h("i", { class: "div-meter__mid" }),
        h("i", { class: "div-meter__fill div-meter__fill--" + tone, style: score >= 0 ? { left: "50%", width: (score * 50) + "%" } : { left: (50 + score * 50) + "%", width: (-score * 50) + "%" } }),
        h("i", { class: "div-meter__mark", style: { left: "calc(" + (50 + score * 50) + "% - 1px)" } })),
      h("div", { class: "div-meter__scale", "aria-hidden": "true" }, h("span", { text: "Risk-off −1" }), h("span", { text: "0" }), h("span", { text: "+1 Risk-on" })));
    const themes = (d.themes || []).filter((t) => t && t.theme);
    const tilts = Object.keys(d.sector_tilts || {}).map((k) => Object.assign({ index: k }, d.sector_tilts[k])).filter((t) => ok(t.tilt))
      .sort((a, b) => b.tilt - a.tilt);
    const lex = d.engine === "lexicon" || (!d.engine && m.engine === "lexicon");
    const mk = (blk, name) => blk && ok(blk.sentiment) ? h("span", { class: "nw-mood" }, name + " ", A.newsSent({ sentiment: blk.sentiment, label: blk.label === "bullish" || blk.label === "bearish" ? blk.label : "neutral" }, null),
      ok(blk.count) ? h("small", { class: "muted", text: " " + plural(blk.count, "headline") }) : null) : null;
    return h("section", { class: "card nw-macro", "aria-labelledby": "nw-macro-title" },
      h("div", { class: "az-card__head" },
        h("div", { class: "az-card__titles" }, h("h2", { class: "section-title", id: "nw-macro-title", text: "Market mood from today's headlines" }),
          h("p", { class: "az-card__sub", text: "A reading of " + ((m.world && m.world.count) || 0) + " world and " + ((m.india && m.india.count) || 0) + " India headlines, not a forecast of the market." })),
        h("span", { class: "risk-pill risk-pill--" + tone }, toneIcon(tone), upFirst(label), score != null ? h("b", { text: signed2(score) }) : null)),
      h("div", { class: "nw-macro__body" },
        h("div", { class: "nw-macro__left" }, meter,
          d.summary ? h("p", { class: "az-lede", text: d.summary }) : null,
          h("div", { class: "nw-moods" }, mk(m.world, "World"), mk(m.india, "India")),
          themes.length ? h("div", null, h("h3", { class: "az-h3", text: "Themes" }),
            h("ul", { class: "theme-list" }, themes.slice(0, 8).map((t) => {
              const tt = t.direction === "positive" ? "up" : t.direction === "negative" ? "down" : "flat";
              return h("li", { class: "theme theme--" + tt, title: (t.headlines || []).length ? "From headlines " + t.headlines.join(", ") : null },
                toneIcon(tt), h("span", { text: upFirst(t.theme) }), h("small", { text: t.direction || "mixed" }));
            }))) : null),
        h("div", { class: "nw-macro__right" }, h("h3", { class: "az-h3", text: "Sector tilts (NSE sectoral indices)" }),
          tilts.length ? h("ul", { class: "tilts", "aria-label": "Sector tilts from −1 to +1" }, tilts.map(tiltRow))
            : h("p", { class: "az-unavailable" }, icon("info"), h("span", { text: lex
              ? "No sector tilts: the word-list fallback reads only the tone of each headline and does not attribute news to sectors. With Gemini, tilts per NSE sectoral index appear here."
              : "No sector is tilted by today's headlines." })),
          tilts.length ? h("p", { class: "az-small", text: "A tilt is how today's headlines lean for that index, from −1 to +1. A reading, not a forecast; it never changes a probability." }) : null)));
  }
  function tiltRow(t) {
    const v = Math.max(-1, Math.min(1, t.tilt));
    const tone = v >= 0.1 ? "up" : v <= -0.1 ? "down" : "flat";
    return h("li", { class: "tilt" },
      h("span", { class: "tilt-chip tilt-chip--" + tone, title: noRefs(t.reason) || null }, toneIcon(tone), h("span", { text: t.index }), h("b", { text: signed2(v) })),
      h("span", { class: "tilt__bar", "aria-hidden": "true" }, h("i", { class: "tilt__mid" }),
        h("i", { class: "tilt__fill tilt__fill--" + tone, style: v >= 0 ? { left: "50%", width: (v * 50) + "%" } : { left: (50 + v * 50) + "%", width: (-v * 50) + "%" } })),
      t.reason ? h("span", { class: "tilt__why", text: upFirst(noRefs(t.reason)) }) : null);
  }

  function headlinesCard(key, name, blk, m) {
    const items = blk.items || [];
    const labels = {};
    (blk.feeds || []).forEach((f) => { if (f && f.name) labels[f.name] = f.label || f.name; });
    const failed = (blk.feeds || []).filter((f) => f && f.ok === false);
    const row = (x) => headlineRow(x, blk.engine || m.engine, [
      x.feed && labels[x.feed] ? h("span", { class: "tag", text: labels[x.feed] }) : null,
      (x.symbols || []).slice(0, 3).map((s) => h("span", { class: "tag tag--sym", text: baseSym(s) })),
      (x.sectors || []).slice(0, 2).map((s) => h("span", { class: "tag", text: s }))]);
    const list = h("ul", { class: "news-list" }, items.slice(0, SHOW).map(row));
    const more = items.length > SHOW ? h("button", { class: "btn btn--ghost btn--sm", type: "button" }, "Show all " + items.length + " headlines") : null;
    if (more) more.addEventListener("click", () => { items.slice(SHOW).forEach((x) => list.append(row(x))); more.remove(); });
    const id = "nw-" + key + "-title";
    return h("section", { class: "card nw-col", "aria-labelledby": id },
      h("div", { class: "az-card__head" },
        h("div", { class: "az-card__titles" }, h("h2", { class: "section-title", id: id, text: name + " headlines" }),
          h("p", { class: "az-card__sub", text: plural(items.length, "headline") + " in the last " + (m.hours || 24) + " h · The Economic Times" +
            ((blk.feeds || []).length ? " · " + plural(blk.feeds.length, "section feed") : "") })),
        ok(blk.sentiment) ? h("span", { class: "nw-col__mood", title: "Relevance-weighted mean sentiment of these headlines, −1 to +1" },
          A.newsSent({ sentiment: blk.sentiment, label: blk.label }, blk.engine || m.engine)) : null),
      blk.engine && blk.engine !== m.engine ? engineChip(blk.engine, blk.engine_reason, null) : null,
      items.length ? list : h("p", { class: "muted", text: "No headline in the last " + (m.hours || 24) + " hours." }), more,
      failed.length ? h("p", { class: "az-small", text: "Not read: " + failed.map((f) => (f.label || f.name) + (f.error ? " (" + f.error + ")" : "")).join(", ") + "." }) : null);
  }

  // ------------------------------------------------------------------ news-based ideas (POST /api/news-picks, a job)
  function field(id, label, input, hint) {
    return h("div", { class: "nw-field", id: "nw-field-" + id }, h("label", { class: "field__label", for: "nw-" + id, text: label }), input,
      h("p", { class: "field__error", id: "nw-" + id + "-error", role: "alert" }), hint ? h("p", { class: "field__hint", text: hint }) : null);
  }
  function ideasCard() {
    const cap = h("input", { id: "nw-capital", inputmode: "decimal", autocomplete: "off", spellcheck: "false", value: "1,00,000", "aria-describedby": "nw-capital-error" });
    const pct = h("input", { id: "nw-pct", inputmode: "decimal", autocomplete: "off", value: "3", "aria-describedby": "nw-pct-error" });
    const per = h("select", { id: "nw-period" }, PERIODS.map(([v, t]) => h("option", { value: v, selected: v === "1w" ? true : null, text: t })));
    const risk = h("input", { id: "nw-risk", inputmode: "decimal", autocomplete: "off", spellcheck: "false", placeholder: "1% of capital", "aria-describedby": "nw-risk-error" });
    const uni = h("select", { id: "nw-universe" }, [["nifty50", "NIFTY 50"], ["nifty100", "NIFTY 100"], ["nifty200", "NIFTY 200"], ["nifty500", "NIFTY 500"]]
      .map(([v, t]) => h("option", { value: v, selected: v === "nifty100" ? true : null, text: t })));
    const top = h("input", { id: "nw-top", inputmode: "numeric", autocomplete: "off", value: "10", "aria-describedby": "nw-top-error" });
    // Long (default) / Short / Both (docs/design/shorts-zones.md): shorts are intraday only (MIS), so Short needs the intraday period
    const side = h("select", { id: "nw-side", "aria-describedby": "nw-side-hint nw-side-error" },
      [["long", "Long"], ["short", "Short (intraday)"], ["both", "Both"]].map(([v, t]) => h("option", { value: v, selected: v === "long" ? true : null, text: t })));
    per.addEventListener("change", () => { setErr("side", ""); syncSide(true); });
    side.addEventListener("change", () => { setErr("side", ""); syncSide(false); });
    [cap, risk].forEach((el) => el.addEventListener("input", () => {
      const t = Money.typing(el.value, el.selectionStart);
      if (t.text !== el.value) { el.value = t.text; try { el.setSelectionRange(t.caret, t.caret); } catch (e) { /* not focused */ } }
    }));
    const go = h("button", { class: "btn-primary nw-go", type: "submit", id: "nw-go" }, h("span", { class: "btn-primary__label", text: "Find news-based ideas" }),
      h("svg", null));
    go.replaceChild(icon("arrow"), go.lastChild);
    const form = h("form", { class: "nw-form", id: "nw-form", novalidate: true },
      field("capital", "Capital", h("div", { class: "input input--prefix" }, h("span", { class: "input__affix", "aria-hidden": "true", text: "₹" }), cap)),
      field("pct", "Target move", h("div", { class: "input input--suffix" }, pct, h("span", { class: "input__affix", "aria-hidden": "true", text: "%" }))),
      field("period", "Time period", h("div", { class: "input input--select" }, per)),
      field("side", "Side", h("div", { class: "input input--select" }, side)),
      field("risk", "Max loss", h("div", { class: "input input--prefix" }, h("span", { class: "input__affix", "aria-hidden": "true", text: "₹" }), risk)),
      field("universe", "News about", h("div", { class: "input input--select" }, uni)),
      field("top", "Ideas", h("div", { class: "input" }, top)),
      h("div", { class: "nw-form__go" }, go));
    form.addEventListener("submit", (e) => { e.preventDefault(); runIdeas(); });
    return h("section", { class: "card nw-ideas", "aria-labelledby": "nw-ideas-title" },
      h("div", { class: "az-card__head" },
        h("div", { class: "az-card__titles" }, h("h2", { class: "section-title", id: "nw-ideas-title", text: "Stock ideas from the news" }),
          h("p", { class: "az-card__sub", text: "Stocks named in positive, relevant Economic Times headlines of the last 48 hours, or in a sector today's headlines tilt up. Each one is then run through the picker on its own chart, with the same rules, odds and sizing as Find a trade. A news idea is not a trade until the chart has a setup, and the news never changes the odds." }))),
      form, h("p", { class: "field__hint nw-side-hint", id: "nw-side-hint", text: SIDE_HINTS.long }),
      h("p", { class: "side-note", id: "nw-side-note", role: "note", hidden: true }),
      h("p", { class: "field__error", id: "nw-form-error", role: "alert" }),
      h("div", { id: "nw-ideas-view", class: "nw-ideas__view" }));
  }
  const SWING_SHORT = "Shorts are intraday only: NSE cash shares can be sold short only for the day (MIS) and bought back before the close. No swing shorts, no F&O, no leverage.";
  const SIDE_HINTS = {
    long: "Side Long: buy first, sell higher (the default).",
    short: "Side Short (intraday, MIS): sell first, buy back (cover) lower the same day; the % is the target fall.",
    both: "Side Both: long and intraday short ideas ranked together by the same rule; each card says its side.",
    bothSwing: "Side Both with a swing period runs long trades only: shorts are intraday only (MIS).",
  };
  function syncSide(fromPeriod) {
    const per = $("#nw-period"), sel = $("#nw-side");
    if (!per || !sel) return;
    const intraday = per.value === "intraday";
    const opt = $("option[value=short]", sel);
    let switched = false;
    if (!intraday && sel.value === "short") { sel.value = "long"; switched = true; }
    if (opt) { opt.disabled = !intraday; opt.title = intraday ? "" : SWING_SHORT; opt.textContent = intraday ? "Short (intraday)" : "Short (intraday only)"; }
    sel.title = intraday ? "" : SWING_SHORT;
    const hint = $("#nw-side-hint");
    const v = sel.value;
    if (hint) {
      hint.classList.toggle("is-warn", switched);
      hint.textContent = switched ? "Side switched to Long. " + SWING_SHORT
        : v === "short" ? SIDE_HINTS.short : v === "both" ? (intraday ? SIDE_HINTS.both : SIDE_HINTS.bothSwing)
        : SIDE_HINTS.long + (intraday ? "" : " Short needs the intraday period.");
    }
    if (switched && fromPeriod) announce("Side switched to Long: shorts are intraday only.");
    const note = $("#nw-side-note");
    if (note) {
      note.hidden = v !== "short";
      const fb = (A.status() && A.status().flat_by) || "15:15";
      if (v === "short") put(note, icon("alert"), h("span", null, h("b", { text: "A short: " }), "the % is the target fall; the plan is bought back by " + fb +
        " IST the same day. A short that is not covered goes to NSE's auction with a penalty."));
    }
  }
  function setErr(id, msg) {
    const e = $("#nw-" + id + "-error");
    if (e) e.textContent = msg || "";
    const inp = $("#nw-" + id);
    if (inp) { if (msg) inp.setAttribute("aria-invalid", "true"); else inp.removeAttribute("aria-invalid"); }
    const f = $("#nw-field-" + id);
    if (f) f.classList.toggle("is-invalid", !!msg);
  }
  function readForm() {
    ["capital", "pct", "risk", "top", "side"].forEach((k) => setErr(k, ""));
    $("#nw-form-error").textContent = "";
    const errs = [];
    const c = Money.parse($("#nw-capital").value);
    if (!c.ok || !(c.value > 0)) errs.push(["capital", c.error || "Enter your capital in rupees, more than ₹0."]);
    const pct = Number(String($("#nw-pct").value).replace(/[%\s,]/g, ""));
    if (!ok(pct) || pct <= 0 || pct > 50) errs.push(["pct", "Target move must be more than 0% and at most 50%."]);
    const rk = Money.parse($("#nw-risk").value);
    let riskAmount = null;
    if (!rk.empty) {
      if (!rk.ok || !(rk.value > 0)) errs.push(["risk", rk.error || "Enter the most you can lose in rupees, more than ₹0."]);
      else if (c.ok && rk.value > c.value) errs.push(["risk", "Max loss cannot be more than your capital."]);
      else riskAmount = rk.value;
    }
    const top = parseInt($("#nw-top").value, 10);
    if (!(top >= 1 && top <= 20)) errs.push(["top", "1 to 20 ideas."]);
    const side = $("#nw-side") ? $("#nw-side").value : "long";
    if (side === "short" && $("#nw-period").value !== "intraday") errs.push(["side", SWING_SHORT]);
    return { errs, body: { capital: c.value, pct: pct, period: $("#nw-period").value, risk_amount: riskAmount, risk_pct: null,
      universe: $("#nw-universe").value, top: top, side: side } };
  }
  function setBusy(b) {
    N.busy = b;
    const go = $("#nw-go");
    if (go) { go.setAttribute("aria-busy", String(b)); $(".btn-primary__label", go).textContent = b ? "Reading the news…" : "Find news-based ideas"; }
  }
  async function runIdeas() {
    if (N.busy) return;
    const v = readForm();
    if (v.errs.length) {
      v.errs.forEach(([k, msg]) => setErr(k, msg));
      const first = $("#nw-" + v.errs[0][0]);
      if (first) first.focus();
      announce("Please fix: " + v.errs.map((e) => e[1]).join(" "));
      return;
    }
    setBusy(true);
    N.ideas = null;
    renderProgress();
    try {
      const { res, data } = await getJSON(apiUrl("/api/news-picks"), { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(v.body) });
      if (!res.ok) {
        setBusy(false);
        const msg = (data && data.error) || "The server answered HTTP " + res.status + ".";
        const f = data && data.field ? ({ risk_amount: "risk", risk_pct: "risk", target_pct: "pct" }[data.field] || data.field) : null;
        if (res.status === 400 && f && $("#nw-" + f + "-error")) { setErr(f, msg); put($("#nw-ideas-view")); $("#nw-" + f).focus(); return; }
        ideasError(res.status === 503 ? "News ideas are not available yet" : "The news ideas could not start", msg, res.status);
        return;
      }
      if (data && (data.state === "done" || data.state === "error")) {
        setBusy(false);
        if (data.state === "done") showIdeas(data.result); else ideasError("The news ideas failed", data.error || "Unknown error", 500);
        return;
      }
      N.job = data.job_id;
      poll();
    } catch (err) {
      setBusy(false);
      ideasError("Cannot reach the server", "Is the server still running? (" + (err.message || err) + ")", 0);
    }
  }
  async function poll() {
    const id = N.job;
    try {
      const { res, data } = await getJSON("/api/job/" + encodeURIComponent(id));
      if (id !== N.job) return;
      if (!res.ok || !data) { setBusy(false); ideasError("The search was lost", (data && data.error) || "HTTP " + res.status, res.status); return; }
      progress(data.progress || {});
      if (data.state === "done") { setBusy(false); showIdeas(data.result); }
      else if (data.state === "error") { setBusy(false); ideasError("The news ideas failed", data.error || "Unknown error", 500); }
      else N.poll = window.setTimeout(poll, 350);
    } catch (err) {
      setBusy(false);
      ideasError("Cannot reach the local server", String(err.message || err), 0);
    }
  }
  function renderProgress() {
    N.started = Date.now();
    put($("#nw-ideas-view"), h("section", { class: "progress nw-progress", "aria-busy": "true", "aria-labelledby": "nw-prog-title" },
      h("div", { class: "progress__head" }, h("h3", { class: "progress__title", id: "nw-prog-title" }, h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), "Reading the news, then the charts"),
        h("span", { class: "progress__elapsed", id: "nw-elapsed", text: "0.0 s" })),
      h("ol", { class: "stages" }, STAGES.map((s, i) => h("li", { class: "stage", "data-s": i === 0 ? "active" : "todo", id: "nw-stage-" + i },
        h("span", { class: "stage__bar" }, h("i")), h("span", { class: "stage__name" }, h("span", { class: "stage__ico" }), s)))),
      h("p", { class: "progress__msg", id: "nw-prog-msg", text: "Starting…" })));
    announce("Reading the news.");
  }
  function stageIdx(name) {
    const n = String(name || "").toLowerCase();
    if (/news|headline|gemini/.test(n)) return 0;
    if (/univ|price|data|fetch|bar/.test(n)) return 1;
    if (/setup|scan|detect/.test(n)) return 2;
    if (/sim|prob|history/.test(n)) return 3;
    if (/rank|live|done|plan/.test(n)) return 4;
    return -1;
  }
  function progress(p) {
    const idx = stageIdx(p.stage);
    if (idx >= 0) STAGES.forEach((_, i) => {
      const li = $("#nw-stage-" + i);
      if (!li) return;
      const st = i < idx ? "done" : i === idx ? "active" : "todo";
      li.dataset.s = st;
      const unknown = i === idx && (!p.total || p.total <= 1);
      li.classList.toggle("is-indeterminate", unknown);
      $(".stage__bar i", li).style.width = i < idx ? "100%" : i === idx ? (unknown ? "100%" : Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%") : "0%";
      $(".stage__ico", li).replaceChildren(st === "done" ? icon("check") : "");
    });
    const msg = $("#nw-prog-msg");
    if (msg) msg.replaceChildren(h("b", { text: p.stage || "Working" }), (p.message ? " — " + p.message : "") + (p.total > 1 ? " · " + p.done + " of " + p.total : ""));
    const el = $("#nw-elapsed");
    if (el) el.textContent = ((Date.now() - N.started) / 1000).toFixed(1) + " s";
  }
  function ideasError(title, text, status) {
    put($("#nw-ideas-view"), h("section", { class: "state nw-state", role: "alert" },
      h("div", { class: "state__icon state__icon--error" }, icon("x")), h("h3", { class: "state__title", text: title }), h("p", { class: "state__text", text: text }),
      status === 503 ? h("p", { class: "state__text" }, "To see the screen with sample data, start the server with ", h("code", { text: "python3 app/server.py --mock" }), ".") : null,
      h("div", { class: "state__actions" }, h("button", { class: "btn", type: "button", onclick: () => runIdeas() }, icon("retry"), "Try again"))));
    announce(title + ". " + text);
  }

  // the picker's picks by symbol, in its order (best first)
  function pickMap(pr) {
    const m = {};
    if (!pr) return m;
    [pr.best].concat(pr.alternatives || []).filter(Boolean).forEach((p, i) => { if (!m[p.symbol]) m[p.symbol] = { p: p, i: i }; });
    return m;
  }
  function showIdeas(r) {
    N.ideas = r;
    const view = $("#nw-ideas-view");
    if (!view) return;
    if (!r || r.ok === false) { ideasError("No news ideas", (r && (r.error || r.reason)) || "Empty result.", 500); return; }
    const sug = r.news || {};
    const pr = r.pick || null;
    const cands = sug.candidates || [];
    const c = sug.counts || {};
    const pm = pickMap(pr);
    const uni = sug.universe === "custom" ? "your list" : A.universeLabel(sug.universe || "nifty100");
    const meta = h("div", { class: "meta nw-meta", role: "group", "aria-label": "About these ideas" },
      h("span", null, "Read ", h("b", { text: nf(0).format(c.scanned_headlines || 0) }), " ET headlines of " + (sug.hours || 48) + " h · ", h("b", { text: nf(0).format(c.naming_universe || 0) }), " named a stock of " + uni),
      h("span", null, h("b", { text: plural(cands.length, "idea") }), (c.shortlist != null ? " · shortlist " + c.shortlist : "")),
      engineChip(sug.engine, sug.engine_reason, sug.engine === "lexicon" ? null : (sug.macro && sug.macro.model) || null),
      pr ? h("span", null, "Charts checked ", h("b", { text: pr.generated_at ? genLabel(pr.generated_at) : "—" }),
        pr.data && pr.data.as_of ? [" · prices to ", h("b", { text: dayLabel(pr.data.as_of) + " " + istTime(pr.data.as_of) })] : null) : null,
      r.mock || (A.status() && A.status().mock) ? h("span", { class: "badge badge--plan", title: "Fixed sample from app/mock; your inputs do not change it" }, "Sample result") : null);
    const out = [meta];
    if (r.reason || !cands.length) {
      out.push(h("section", { class: "state nw-state" }, h("div", { class: "state__icon state__icon--warn" }, icon("alert")),
        h("h3", { class: "state__title", text: "The news points at no stock right now" }),
        h("p", { class: "state__text", text: r.reason || "No headline was positive and relevant enough, and no sector was tilted far enough." })));
    } else {
      if (pr && !pr.best) {
        out.push(h("div", { class: "banner banner--warn", role: "note" }, icon("alert"),
          h("div", null, h("strong", { text: "The picker recommends none of these as a trade. " }), pr.no_pick_reason || "No setup passed the picker's rule.",
            " The news ideas are listed below with what the charts said.")));
      }
      if (pr && pr.warnings && pr.warnings.length) {
        out.push(h("div", { class: "banner banner--info banner--compact", role: "note" }, icon("info"), h("details", { class: "notes nw-warn" },
          h("summary", null, h("span", { text: "Picker notes" }), h("span", { class: "notes__more", text: " · " + plural(pr.warnings.length, "note") })),
          h("ul", null, pr.warnings.map((w) => h("li", { text: w }))))));
      }
      const ordered = cands.slice().sort((a, b) => {
        const pa = pm[a.symbol], pb = pm[b.symbol];
        if (pa && pb) return pa.i - pb.i;
        return pa ? -1 : pb ? 1 : 0;
      });
      // ideas with a trade plan get the picker's full card; the others are compact cards side by side
      const withPlan = ordered.filter((cand) => pm[cand.symbol]);
      const rest = ordered.filter((cand) => !pm[cand.symbol]);
      if (withPlan.length) out.push(h("ol", { class: "ideas" }, withPlan.map((cand, k) => h("li", null, ideaCard(cand, k, pm[cand.symbol], pr, sug)))));
      if (rest.length) {
        out.push(h("h3", { class: "az-h3 nw-rest__title", text: withPlan.length ? "Also in the news, no trade plan on the chart" : "News ideas, no trade plan on the chart" }),
          h("ol", { class: "ideas-rest", start: String(withPlan.length + 1) }, rest.map((cand, k) => h("li", null, ideaCard(cand, withPlan.length + k, null, pr, sug)))));
      }
    }
    (sug.notes || []).filter(Boolean).forEach((t) => out.push(h("div", { class: "banner banner--info banner--compact", role: "note" }, icon("info"), h("span", { text: t }))));
    out.push(footNote(sug.note || r.note, (pr && pr.disclaimer) || r.disclaimer || sug.disclaimer));
    put(view, out);
    requestAnimationFrame(() => A.fitCards());
    announce(cands.length ? plural(cands.length, "news idea") + (pr && pr.best ? "; the picker's best is " + pr.best.symbol + "." : "; the picker recommends none as a trade.") : "No news ideas right now.");
  }

  function ideaCard(c, k, hit, pr, sug) {
    const sym = c.symbol;
    const heads = (c.headlines || []).slice(0, 3);
    const basis = (c.basis || []).map((b) => h("span", { class: "basis basis--" + (/sector/.test(b) ? "sector" : "news") }, icon(/sector/.test(b) ? "candles" : "info"), b));
    const nums = [ok(c.news_score) ? h("span", null, "news ", h("b", { text: signed2(c.news_score) })) : null,
      ok(c.sector_tilt) && c.sector_tilt !== 0 ? h("span", null, "tilt ", h("b", { text: signed2(c.sector_tilt) })) : null,
      ok(c.rank_score) ? h("span", { title: "How strongly the news points at it (ranking of the ideas only; not a probability)" }, "idea score ", h("b", { text: nf(2).format(c.rank_score) })) : null].filter(Boolean);
    const id = "nw-idea-" + k;
    const news = h("div", { class: "idea__news" },
      h("div", { class: "idea__id" }, h("span", { class: "idea__rank", text: String(k + 1) }),
        h("div", null, h("h3", { class: "idea__sym", id: id }, baseSym(sym), h("span", { class: "suffix", text: ".NS" })),
          h("p", { class: "idea__name", text: [c.name, c.industry].filter(Boolean).join(" · ") }))),
      h("div", { class: "idea__basis" }, basis, (c.sector_indices || []).map((x) => h("span", { class: "tag", text: x }))),
      nums.length ? h("p", { class: "idea__nums" }, nums.map((x, i) => [i ? " · " : "", x])) : null,
      h("p", { class: "idea__why" }, h("b", { text: "Why from the news: " }), noRefs(c.reason) || "—"),
      heads.length ? h("ul", { class: "news-list news-list--compact" }, heads.map((x) => headlineRow(x, x.engine || sug.engine))) : null,
      ok(c.headline_count) && c.headline_count > heads.length ? h("p", { class: "az-small", text: plural(c.headline_count, "headline") + " in all." }) : null);
    let pick;
    if (hit && pr) {
      const p = hit.p;
      const best = pr.best === p;
      pick = h("div", { class: "idea__pick" }, A.heroCard(p, pr, { idp: "nw-" + k + "-", eyebrow: best ? "Picker's best of these" : "Picker #" + p.rank + " of these", onRecheck: (pp, btn) => recheck(pp, btn) }));
    } else {
      // the picker's own word on this symbol when it left it out ("TMCV.NS left out: no data ...")
      const left = pr && (pr.warnings || []).find((w) => String(w).indexOf(sym + " left out:") === 0);
      const why = !pr ? "the picker did not run" : left ? (/no data/.test(left) ? "the picker had no price data for " + baseSym(sym) : "the picker left it out (" + String(left).slice(sym.length + 11).replace(/\.$/, "") + ")")
        : "the picker found no setup on " + baseSym(sym) + " that fits this target and period";
      news.append(h("p", { class: "idea__none" }, icon("info"), h("span", null, h("b", { text: "No trade plan: " }), why + ". News alone is not a trade.")));
      return h("article", { class: "idea idea--nopick", "aria-labelledby": id }, news);
    }
    return h("article", { class: "idea", "aria-labelledby": id }, news, pick);
  }

  async function recheck(p, btn) {
    const pr = N.ideas && N.ideas.pick;
    if (!pr) return;
    A.busyButtons(true);
    try {
      await A.recheckPicks([p], pr);
      A.busyButtons(false);
      const art = btn.closest(".idea__pick");
      const old = art && $(".hero", art);
      if (old) {
        const k = $$(".ideas > li", $("#nw-ideas-view")).indexOf(art.closest("li"));
        const best = pr.best === p;
        const card = A.heroCard(p, pr, { idp: "nw-" + k + "-", eyebrow: best ? "Picker's best of these" : "Picker #" + p.rank + " of these", onRecheck: (pp, b) => recheck(pp, b) });
        old.replaceWith(card);
        requestAnimationFrame(() => A.fitCards());
        const b = $(".live__btn", card);
        if (b) b.focus();
      }
      announce("Live check: " + baseSym(p.symbol) + " " + (A.liveOf(p) ? A.liveShort(A.liveOf(p)).toLowerCase() : "not checked") + ".");
    } catch (err) {
      A.busyButtons(false);
      A.liveError(btn, "Re-check failed: " + (err.message || err));
    }
  }

  // ------------------------------------------------------------------ entry (app.js route())
  function show(changed) {
    build();
    if (!N.market && !N.loading) loadMarket(false);
    if (A.demo === "news" && !N.demoRan) { N.demoRan = true; window.setTimeout(runIdeas, 50); }
    if (changed) { const t = $("#nw-title"); if (t) { t.setAttribute("tabindex", "-1"); try { t.focus({ preventScroll: true }); } catch (e) { /* old browser */ } } }
  }
  window.NSENews = { show: show, state: N };
})();
