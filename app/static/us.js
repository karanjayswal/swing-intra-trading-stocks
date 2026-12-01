/* "US stocks" tab (docs/design/us.md §4, §9). Plain ES2020, no build step. Uses window.NSEApp (app.js) and
   window.NSEMoney (money.js: usd(), parseUsd()). US ONLY: NYSE / Nasdaq stocks in US dollars, New York time with
   IST beside it; nothing here uses rupees or the NSE calendar.
   POST /api/us-pick is a job (nsetrader.us.recommend); GET /api/us-status is the NYSE clock.
   Honesty: the chance is "about N%" with the horizon and the base rate, the engine's statement verbatim;
   fundamentals, 13F copycat, news and the verdict are shown beside it and never change it. Text only from the API. */
(function () {
  "use strict";

  const A = window.NSEApp;
  const root = document.getElementById("us-tab");
  const Money = window.NSEMoney;
  if (!A || !root || !Money) return;
  const { h, icon, nf, trimNum, ok, getJSON, apiUrl, announce, plural, upFirst, pctTxt, withTip } = A;
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const usd = (x, d) => Money.usd(x, d);
  const us0 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });

  const HORIZONS = [["2d", "2 days"], ["1w", "1 week"], ["2w", "2 weeks"], ["1m", "1 month"], ["3m", "3 months"]];
  const HZ_SESSIONS = { "2d": 2, "1w": 5, "2w": 10, "1m": 21, "3m": 63 };
  const STAGES = ["Universe", "Prices", "Setups", "Done"];
  const TICKER_RE = /^[A-Z]{1,5}([.-][A-Z]{1,2})?$/;
  const US_ONLY = "US stocks only: NYSE and Nasdaq shares in US dollars, on New York time (ET) with IST beside it. NSE rules, rupees and the NSE calendar do not apply here.";
  const NEVER = "Shown beside the chance; none of these change it.";

  const U = { built: false, unit: "pct", busy: false, job: null, started: 0, result: null, picks: [], focus: 0, status: null, demoRan: false };

  function put(el) { el.replaceChildren.apply(el, Array.from(arguments).slice(1).flat(Infinity).filter((k) => k != null && k !== false)); return el; }
  function pText(p) { return !ok(p) ? "—" : p < 0.03 ? "under 3%" : p > 0.97 ? "over 97%" : "about " + Math.round(p * 100) + "%"; }
  function pNum(p) { return ok(p) ? Math.round(p * 100) : null; }
  function shares(n) { return ok(n) ? us0.format(n) + " share" + (n === 1 ? "" : "s") : "—"; }
  function dayUS(d) {
    if (!d) return "";
    const t = new Date(String(d).slice(0, 10) + "T12:00:00Z");
    if (isNaN(t)) return String(d);
    return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" }).format(t).replace(",", "");
  }

  // ------------------------------------------------------------------ shell: form panel + results (same layout as Find a trade)
  function build() {
    if (U.built) return;
    U.built = true;
    const seg = h("div", { class: "segmented segmented--5", id: "us-horizon" }, HORIZONS.map(([v, t]) =>
      h("label", { class: "seg" }, h("input", { type: "radio", name: "us-horizon", value: v, checked: v === "2w" ? true : null }), h("span", { text: t }))));
    const form = h("form", { class: "card form us-form", id: "us-form", novalidate: true },
      h("div", { class: "form__head" },
        h("div", { class: "us-form__kicker" }, h("span", { class: "badge badge--us" }, icon("info"), "US only"), h("span", { class: "pill us-pill", id: "us-status", "data-state": "unknown" },
          h("span", { class: "pill__dot", "aria-hidden": "true" }), h("span", { id: "us-status-text", text: "Checking NYSE" }))),
        h("h1", { class: "form__title", id: "us-title", text: "Find one US stock" }),
        h("p", { class: "form__lede", text: "S&P 100 large caps or your own US tickers, in dollars. Swing trades only (no intraday), long only, no leverage." })),
      h("div", { class: "field", id: "us-field-capital" },
        h("label", { class: "field__label", for: "us-capital", text: "Capital" }),
        h("div", { class: "input input--prefix" }, h("span", { class: "input__affix", "aria-hidden": "true", text: "$" }),
          h("input", { id: "us-capital", inputmode: "decimal", autocomplete: "off", spellcheck: "false", value: "10,000", "aria-describedby": "us-capital-hint us-capital-error" })),
        h("div", { class: "presets", role: "group", "aria-label": "Capital presets" }, [5000, 10000, 25000, 50000].map((v) =>
          h("button", { type: "button", class: "preset", "data-uscap": String(v), text: "$" + (v / 1000) + "k" }))),
        h("p", { class: "field__hint", id: "us-capital-hint", text: "US dollars: 10,000, 10k or 1.5m." }),
        h("p", { class: "field__error", id: "us-capital-error", role: "alert" })),
      h("div", { class: "field", id: "us-field-pct" },
        h("div", { class: "field__row" }, h("label", { class: "field__label", for: "us-pct", text: "Target move" }),
          h("div", { class: "input input--suffix input--small" }, h("input", { id: "us-pct", inputmode: "decimal", autocomplete: "off", value: "5", "aria-describedby": "us-pct-error" }),
            h("span", { class: "input__affix", "aria-hidden": "true", text: "%" }))),
        h("div", { class: "presets", role: "group", "aria-label": "Target presets" }, [2, 3, 5, 8, 10].map((v) => h("button", { type: "button", class: "preset", "data-uspct": String(v), text: v + "%" }))),
        h("p", { class: "field__error", id: "us-pct-error", role: "alert" })),
      h("fieldset", { class: "field", id: "us-field-horizon" }, h("legend", { class: "field__label", text: "Time period" }), seg,
        h("p", { class: "field__hint", id: "us-horizon-hint", text: "Swing trade: 10 NYSE sessions, about 2 weeks." })),
      h("div", { class: "field", id: "us-field-risk" },
        h("div", { class: "field__row" }, h("label", { class: "field__label", for: "us-risk", text: "Max loss you can take" }),
          h("div", { class: "unit-toggle", role: "group", "aria-label": "Max loss in dollars or percent" },
            h("button", { type: "button", "data-usunit": "amount", "aria-pressed": "false", "aria-label": "Dollars", text: "$" }),
            h("button", { type: "button", "data-usunit": "pct", "aria-pressed": "true", "aria-label": "Percent of capital", text: "%" }))),
        h("div", { class: "input input--prefix input--risk" }, h("span", { class: "input__affix", id: "us-risk-prefix", "aria-hidden": "true", hidden: true, text: "$" }),
          h("input", { id: "us-risk", inputmode: "decimal", autocomplete: "off", spellcheck: "false", placeholder: "1", "aria-describedby": "us-risk-hint us-risk-error" }),
          h("span", { class: "input__affix input__affix--end", id: "us-risk-suffix", "aria-hidden": "true", text: "% of capital" })),
        h("p", { class: "field__hint", id: "us-risk-hint", text: "Empty means 1% of capital. The stop comes from the chart; the share count is sized so a stop-out costs at most this, SEC and FINRA sell fees included." }),
        h("p", { class: "field__error", id: "us-risk-error", role: "alert" })),
      h("details", { class: "advanced", id: "us-advanced" },
        h("summary", null, h("span", { text: "Advanced" }), h("span", { class: "advanced__summary", id: "us-adv-summary", text: "S&P 100" })),
        h("div", { class: "advanced__body" },
          h("div", { class: "field", id: "us-field-symbols" },
            h("label", { class: "field__label", for: "us-symbols", text: "Your US tickers (optional)" }),
            h("textarea", { id: "us-symbols", rows: "2", spellcheck: "false", autocapitalize: "characters", placeholder: "AAPL, MSFT, BRK.B", "aria-describedby": "us-symbols-hint us-symbols-error" }),
            h("p", { class: "field__hint", id: "us-symbols-hint", text: "Empty = the S&P 100. US tickers only, not .NS symbols." }),
            h("p", { class: "field__error", id: "us-symbols-error", role: "alert" })))),
      h("p", { class: "field__error form__error", id: "us-form-error", role: "alert" }),
      h("div", { class: "form__submit" },
        h("button", { class: "btn-primary", id: "us-submit", type: "submit" }, h("span", { class: "btn-primary__label", text: "Find a US stock" }), icon("arrow")),
        h("p", { class: "form__note", text: "US only · long only · no leverage · daily bars" })));
    root.replaceChildren(h("aside", { class: "panel", "aria-labelledby": "us-title" }, form),
      h("section", { class: "results", id: "us-results", "aria-label": "US results", tabindex: "-1" }, h("div", { id: "us-view", class: "us-view" })));
    wire();
    renderEmpty();
  }

  function wire() {
    const cap = $("#us-capital"), risk = $("#us-risk"), pct = $("#us-pct");
    const regroup = (el) => {
      const raw = el.value, plain = raw.replace(/,/g, "");
      const m = /^(\d*)(\.\d{0,2})?$/.exec(plain);
      if (!m || !m[1]) return;
      const txt = us0.format(Number(m[1])) + (m[2] || "");
      if (txt !== raw) el.value = txt;
    };
    cap.addEventListener("input", () => { regroup(cap); clearErr("capital"); syncHints(); });
    cap.addEventListener("change", () => { const r = Money.parseUsd(cap.value); if (r.ok) cap.value = Money.formatUsd(r.value); else if (!r.empty) setErr("capital", r.error); syncHints(); });
    risk.addEventListener("input", () => { if (U.unit === "amount") regroup(risk); clearErr("risk"); syncHints(); });
    pct.addEventListener("input", () => { clearErr("pct"); syncHints(); });
    $$("[data-uscap]").forEach((b) => b.addEventListener("click", () => { cap.value = us0.format(Number(b.dataset.uscap)); clearErr("capital"); syncHints(); }));
    $$("[data-uspct]").forEach((b) => b.addEventListener("click", () => { pct.value = b.dataset.uspct; clearErr("pct"); syncHints(); }));
    $$("[data-usunit]").forEach((b) => b.addEventListener("click", () => setUnit(b.dataset.usunit)));
    $$("input[name=us-horizon]").forEach((r) => r.addEventListener("change", syncHints));
    $("#us-symbols").addEventListener("input", () => { clearErr("symbols"); syncHints(); });
    $("#us-form").addEventListener("submit", (e) => { e.preventDefault(); run(); });
    syncHints();
  }
  function setUnit(unit) {
    if (unit === U.unit) return;
    const before = riskValue();
    U.unit = unit;
    $$("[data-usunit]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.usunit === unit)));
    $("#us-risk-prefix").hidden = unit !== "amount";
    $("#us-risk-suffix").hidden = unit !== "pct";
    const cap = capValue();
    if (!before.empty && ok(cap)) {
      if (unit === "amount" && ok(before.pct)) $("#us-risk").value = us0.format(Math.round(cap * before.pct / 100));
      else if (unit === "pct" && ok(before.amount)) $("#us-risk").value = trimNum(before.amount / cap * 100, 2).replace(/,/g, "");
    }
    clearErr("risk");
    syncHints();
  }
  function capValue() { const r = Money.parseUsd($("#us-capital").value); return r.ok ? r.value : NaN; }
  function riskValue() {
    const el = $("#us-risk");
    if (!el.value.trim()) return { empty: true };
    if (U.unit === "amount") { const r = Money.parseUsd(el.value); return r.ok ? { amount: r.value } : { bad: r.error }; }
    const v = Number(el.value.replace(/[%\s,]/g, ""));
    return ok(v) ? { pct: v } : { bad: "Type a percent like 1 or 0.5." };
  }
  function horizonValue() { const r = $("input[name=us-horizon]:checked"); return r ? r.value : "2w"; }
  function syncHints() {
    const cap = capValue();
    const r = riskValue();
    const hz = horizonValue();
    $$("[data-uscap]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.uscap) === cap)));
    $$("[data-uspct]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.uspct) === Number($("#us-pct").value))));
    $("#us-capital-hint").textContent = ok(cap) && cap > 0 ? usd(cap, cap % 1 ? 2 : 0) + " · US dollars (10,000, 10k or 1.5m)" : "US dollars: 10,000, 10k or 1.5m.";
    $("#us-horizon-hint").textContent = "Swing trade: " + plural(HZ_SESSIONS[hz], "NYSE session") + ", about " + (HORIZONS.find((x) => x[0] === hz) || [0, hz])[1] + ".";
    $("#us-risk").placeholder = U.unit === "amount" ? (ok(cap) ? us0.format(Math.round(cap / 100)) : "100") : "1";
    const hint = $("#us-risk-hint");
    if (r.empty) hint.textContent = "Empty means 1% of capital" + (ok(cap) && cap > 0 ? " (" + usd(cap / 100, 0) + ")" : "") + ". The stop comes from the chart; the share count is sized so a stop-out costs at most this, SEC and FINRA sell fees included.";
    else if (r.bad) hint.textContent = r.bad;
    else if (ok(r.amount) && ok(cap)) hint.textContent = "That is " + trimNum(r.amount / cap * 100, 2) + "% of your capital." + (r.amount / cap > 0.1 ? " Above 10%: allowed, but a lot to lose on one trade." : "");
    else if (ok(r.pct) && ok(cap)) hint.textContent = "That is " + usd(cap * r.pct / 100, 0) + " at most." + (r.pct > 10 ? " Above 10%: allowed, but a lot to lose on one trade." : "");
    const n = $("#us-symbols").value.split(/[\s,;]+/).filter(Boolean).length;
    $("#us-adv-summary").textContent = n ? plural(n, "ticker") : "S&P 100";
  }
  function setErr(name, msg) {
    const e = $("#us-" + name + "-error");
    if (!e) { $("#us-form-error").textContent = msg; return null; }
    e.textContent = msg;
    const f = $("#us-field-" + name);
    if (f) f.classList.add("is-invalid");
    const inp = $("#us-" + name);
    if (inp && inp.setAttribute) inp.setAttribute("aria-invalid", "true");
    if (name === "symbols") $("#us-advanced").open = true;
    return inp;
  }
  function clearErr(name) {
    const e = $("#us-" + name + "-error");
    if (e) e.textContent = "";
    const f = $("#us-field-" + name);
    if (f) f.classList.remove("is-invalid");
    const inp = $("#us-" + name);
    if (inp && inp.removeAttribute) inp.removeAttribute("aria-invalid");
  }
  function validate() {
    ["capital", "pct", "risk", "symbols"].forEach(clearErr);
    $("#us-form-error").textContent = "";
    const errs = [];
    const c = Money.parseUsd($("#us-capital").value);
    if (!c.ok || !(c.value > 0)) errs.push(["capital", c.error || "Enter your capital in dollars, more than $0."]);
    const pct = Number(String($("#us-pct").value).replace(/[%\s,]/g, ""));
    if (!ok(pct) || pct <= 0 || pct > 100) errs.push(["pct", "Target move must be more than 0% and at most 100%."]);
    const r = riskValue();
    let riskUsd = null, riskPct = null;
    if (r.bad) errs.push(["risk", r.bad]);
    else if (ok(r.amount)) { if (r.amount <= 0) errs.push(["risk", "More than $0."]); else if (c.ok && r.amount > c.value) errs.push(["risk", "Max loss cannot be more than your capital."]); else riskUsd = r.amount; }
    else if (ok(r.pct)) { if (r.pct <= 0 || r.pct > 100) errs.push(["risk", "More than 0% and at most 100% of capital."]); else riskPct = r.pct; }
    const raw = $("#us-symbols").value.split(/[\s,;]+/).map((s) => s.trim().toUpperCase().replace("/", ".")).filter(Boolean);
    const bad = raw.filter((s) => /\.NS$/.test(s) || !TICKER_RE.test(s));
    if (bad.length) errs.push(["symbols", "Not US tickers: " + bad.slice(0, 4).join(", ") + (bad.some((s) => /\.NS$/.test(s)) ? ". NSE symbols belong on the Find a trade tab." : ".")]);
    if (raw.length > 120) errs.push(["symbols", "At most 120 tickers at a time."]);
    return { errs, body: { capital_usd: c.value, target_pct: pct, horizon: horizonValue(), risk_usd: riskUsd, risk_pct: riskPct, symbols: raw.length ? raw : null, universe: "sp100" } };
  }

  // ------------------------------------------------------------------ NYSE clock (GET /api/us-status)
  async function loadStatus() {
    try {
      const { res, data } = await getJSON(apiUrl("/api/us-status"));
      if (!res.ok || !data) throw new Error((data && data.error) || "HTTP " + res.status);
      U.status = data;
      const pill = $("#us-status");
      pill.dataset.state = data.state === "open" ? "open" : data.state === "holiday" ? "holiday" : "closed";
      $("#us-status-text").textContent = data.state === "open" ? "NYSE open" : data.state === "holiday" ? "NYSE holiday" : "NYSE closed";
      pill.title = (data.text || "") + (data.warning ? " " + data.warning : "");
      const sub = $("#us-clock");
      if (sub) sub.textContent = data.text || "";
    } catch (err) {
      const pill = $("#us-status");
      if (pill) { pill.dataset.state = "error"; $("#us-status-text").textContent = "NYSE status unavailable"; pill.title = String(err.message || err); }
    }
  }

  // ------------------------------------------------------------------ job
  function setBusy(b) {
    U.busy = b;
    const btn = $("#us-submit");
    btn.setAttribute("aria-busy", String(b));
    $(".btn-primary__label", btn).textContent = b ? "Scanning…" : "Find a US stock";
  }
  async function run() {
    if (U.busy) return;
    const v = validate();
    if (v.errs.length) {
      let first = null;
      v.errs.forEach(([f, m]) => { const el = setErr(f, m); first = first || el; });
      if (first && first.focus) first.focus();
      announce("Please fix: " + v.errs.map((e) => e[1]).join(" "));
      return;
    }
    setBusy(true);
    U.result = null;
    renderProgress();
    try {
      const { res, data } = await getJSON(apiUrl("/api/us-pick"), { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(v.body) });
      if (!res.ok) {
        setBusy(false);
        const msg = (data && data.error) || "The server answered HTTP " + res.status + ".";
        const f = data && data.field ? ({ capital_usd: "capital", target_pct: "pct", risk_usd: "risk", risk_pct: "risk", horizon: "horizon" }[data.field] || data.field) : null;
        if (res.status === 400 && f && $("#us-" + f + "-error")) { const el = setErr(f, msg); renderEmpty(); if (el) el.focus(); return; }
        renderError(res.status === 503 ? "US stocks are not available yet" : "The US search could not start", msg, res.status);
        return;
      }
      if (data && (data.state === "done" || data.state === "error")) {
        setBusy(false);
        if (data.state === "done") showResult(data.result); else renderError("The US search failed", data.error || "Unknown error", 500);
        return;
      }
      U.job = data.job_id;
      poll();
    } catch (err) {
      setBusy(false);
      renderError("Cannot reach the server", "Is the server still running? (" + (err.message || err) + ")", 0);
    }
  }
  async function poll() {
    const id = U.job;
    try {
      const { res, data } = await getJSON("/api/job/" + encodeURIComponent(id));
      if (id !== U.job) return;
      if (!res.ok || !data) { setBusy(false); renderError("The search was lost", (data && data.error) || "HTTP " + res.status, res.status); return; }
      progress(data.progress || {});
      if (data.state === "done") { setBusy(false); showResult(data.result); }
      else if (data.state === "error") { setBusy(false); renderError("The US search failed", data.error || "Unknown error", 500); }
      else window.setTimeout(poll, 350);
    } catch (err) { setBusy(false); renderError("Cannot reach the local server", String(err.message || err), 0); }
  }
  function view() { return $("#us-view"); }
  function renderProgress() {
    U.started = Date.now();
    put(view(), h("section", { class: "card progress", "aria-busy": "true", "aria-labelledby": "us-prog-title" },
      h("div", { class: "progress__head" }, h("h2", { class: "progress__title", id: "us-prog-title" }, h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), "Scanning US stocks"),
        h("span", { class: "progress__elapsed", id: "us-elapsed", text: "0.0 s" })),
      h("ol", { class: "stages stages--4" }, STAGES.map((s, i) => h("li", { class: "stage", "data-s": i === 0 ? "active" : "todo", id: "us-stage-" + i },
        h("span", { class: "stage__bar" }, h("i")), h("span", { class: "stage__name" }, h("span", { class: "stage__ico" }), s)))),
      h("p", { class: "progress__msg", id: "us-prog-msg", text: "Starting…" }),
      h("p", { class: "progress__note", text: "The first scan downloads about two years of daily bars for each S&P 100 stock (Nasdaq, CNBC as the fallback), about 30-45 s; later scans take a second or two." })));
    announce("US search started.");
  }
  function progress(p) {
    const idx = Math.max(0, STAGES.indexOf(p.stage));
    STAGES.forEach((_, i) => {
      const li = $("#us-stage-" + i);
      if (!li) return;
      const st = i < idx ? "done" : i === idx ? "active" : "todo";
      li.dataset.s = st;
      const unknown = i === idx && (!p.total || p.total <= 1);
      li.classList.toggle("is-indeterminate", unknown);
      $(".stage__bar i", li).style.width = i < idx ? "100%" : i === idx ? (unknown ? "100%" : Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%") : "0%";
      $(".stage__ico", li).replaceChildren(st === "done" ? icon("check") : "");
    });
    const msg = $("#us-prog-msg");
    if (msg) msg.replaceChildren(h("b", { text: p.stage || "Working" }), (p.message ? " — " + p.message : "") + (p.total > 1 ? " · " + p.done + " of " + p.total : ""));
    const el = $("#us-elapsed");
    if (el) el.textContent = ((Date.now() - U.started) / 1000).toFixed(1) + " s";
  }
  function renderError(title, text, status) {
    put(view(), h("section", { class: "card state", role: "alert" },
      h("div", { class: "state__icon state__icon--error" }, icon("x")), h("h2", { class: "state__title", text: title }), h("p", { class: "state__text", text: text }),
      status === 503 ? h("p", { class: "state__text" }, "To see the screen with sample data, start the server with ", h("code", { text: "python3 app/server.py --mock" }), ".") : null,
      h("div", { class: "state__actions" }, h("button", { class: "btn", type: "button", onclick: () => run() }, icon("retry"), "Try again"))));
    announce(title + ". " + text);
  }
  function renderEmpty() {
    put(view(), h("div", { class: "banner banner--info us-only", role: "note" }, icon("info"), h("div", null, h("strong", { text: "US only. " }), US_ONLY.replace(/^US stocks only: /, ""))),
      h("section", { class: "card empty us-empty", "aria-labelledby": "us-empty-title" },
        h("div", null,
          h("div", { class: "empty__kicker" }, h("span", { class: "badge badge--us" }, "NYSE · Nasdaq · US dollars"), h("span", { class: "badge" }, "Long only · no leverage")),
          h("h2", { class: "empty__title", id: "us-empty-title" }, h("em", { text: "One US stock" }), ", with the entry, the stop, the target and the share count for your dollars."),
          h("p", { class: "empty__lede", text: "The scan reads about two years of daily bars of each S&P 100 stock for a 20-day breakout on volume or a pullback to the 20-day EMA in an uptrend, puts the stop under the chart structure, sizes whole shares to your dollar risk and simulates 2,000 paths from the stock's own history. Beside the odds, never changing them: SEC fundamentals, what notable 13F filers held more or less of, and recent headlines." }),
          h("p", { class: "us-clock", id: "us-clock", text: U.status && U.status.text ? U.status.text : "" }))));
  }

  // ------------------------------------------------------------------ result
  function showResult(r) {
    if (!r || r.ok === false) { renderError("The US engine returned no result", (r && (r.error || r.no_best_reason)) || "Empty result.", 500); return; }
    U.result = r;
    U.picks = [r.best].concat(r.alternatives || []).filter(Boolean);
    U.focus = 0;
    const blocks = [metaStrip(r), banners(r)];
    if (!r.best) blocks.push(noBestCard(r));
    blocks.push(h("div", { id: "us-focus", class: "focus-slot" }));
    if (U.picks.length > 1 || !r.best) blocks.push(altsCard(r));
    blocks.push(notesCard(r));
    put(view(), blocks);
    if (U.picks.length) focus(0, false);
    announce(r.best ? "Best US pick " + r.best.ticker + ", entry " + usd(r.best.entry.price) + ", stop " + usd(r.best.stop.price) + ", target " + usd(r.best.target.price) + ", " + shares(r.best.qty) + "."
      : "No US stock is recommended. " + (r.no_best_reason || ""));
    if (window.matchMedia("(max-width: 1100px)").matches) $("#us-results").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function metaStrip(r) {
    const q = r.query || {}, d = r.data || {};
    const prov = Object.keys(d.providers || {}).filter((k) => d.providers[k]).map((k) => ({ nasdaq: "Nasdaq", cnbc: "CNBC", fixture: "Sample data (real Nasdaq prices)" }[k] || k));
    const items = [
      h("span", null, h("b", { text: usd(q.capital_usd, 0) }), " · ", h("b", { text: trimNum(q.target_pct) + "%" }), " · ", h("b", { text: q.horizon_label || q.horizon || "" }),
        " · max loss ", h("b", { text: usd(q.risk_usd, q.risk_usd % 1 ? 2 : 0) }), q.risk_source === "pct" && ok(q.risk_pct_of_capital) ? " (" + trimNum(q.risk_pct_of_capital) + "%)" : "",
        " · ", h("b", { text: q.symbols && q.symbols.length ? plural(q.symbols.length, "ticker") : "S&P 100" })),
      h("span", null, "Scanned ", h("b", { text: String(d.requested || 0) }), " · loaded ", h("b", { text: String(d.loaded || 0) }), " · setups ", h("b", { text: String(r.candidates_found || 0) }), " · passing ", h("b", { text: String(r.candidates_passing || 0) })),
      d.as_of && d.as_of.text ? h("span", null, "Prices to ", h("b", { text: d.as_of.text })) : null,
      d.generated_at && d.generated_at.text ? h("span", null, "Generated ", h("b", { text: d.generated_at.text })) : null,
      prov.length ? h("span", null, h("b", { text: prov.join(" + ") }), " · delayed") : null,
      (A.status() && A.status().mock) || d.offline ? h("span", { class: "badge badge--plan", title: "Fixed sample; your inputs do not change it" }, "Sample result") : null,
      h("button", { class: "btn btn--ghost btn--sm meta__edit", type: "button", onclick: () => { const c = $("#us-capital"); if (c) { $(".panel", root).scrollIntoView({ behavior: "smooth", block: "start" }); window.setTimeout(() => c.focus({ preventScroll: true }), 250); } } }, icon("retry"), "Change inputs")];
    return h("div", { class: "meta", role: "group", "aria-label": "About this US result" }, items);
  }
  function banners(r) {
    const out = [h("div", { class: "banner banner--info banner--compact us-only", role: "note" }, icon("info"), h("span", { text: US_ONLY }))];
    const d = r.data || {};
    if (d.partial) out.push(h("div", { class: "banner banner--warn", role: "alert" }, icon("clock"), h("div", null, h("strong", { text: "Partial result. " }), "The scan ran out of time, so some stocks were not analysed; see the warnings.")));
    const ms = r.market_status || {};
    const w = (r.warnings || []).slice();
    if (ms.warning && w.indexOf(ms.warning) < 0) w.unshift(ms.warning);
    if (w.length) out.push(h("div", { class: "banner banner--warn banner--warnings", role: "note" }, icon("alert"), h("ul", null, w.map((x) => h("li", { text: x })))));
    const pw = r.plan_window || {};
    if (pw.first_open && pw.last_close) out.push(h("div", { class: "banner banner--compact us-window", role: "note" }, icon("calendar"),
      h("span", null, "Plan window: first open ", h("b", { text: pw.first_open.text }), ", last close ", h("b", { text: pw.last_close.text }), ".")));
    return out;
  }
  function noBestCard(r) {
    return h("section", { class: "card state", "aria-labelledby": "us-none-title" },
      h("div", { class: "state__icon state__icon--warn" }, icon("alert")), h("span", { class: "eyebrow", text: "No pick" }),
      h("h2", { class: "state__title", id: "us-none-title", text: "No US stock is recommended for +" + trimNum((r.query || {}).target_pct) + "% in " + ((r.query || {}).horizon_label || "this period") }),
      h("p", { class: "state__text", text: r.no_best_reason || "No candidate passed the rule." }),
      U.picks.length ? h("p", { class: "state__text state__text--small", text: "The closest candidates follow with their full plans for context, each marked not recommended." }) : null);
  }
  function focus(i, scroll) {
    U.focus = i;
    const slot = $("#us-focus");
    const p = U.picks[i];
    if (!slot || !p) return;
    const r = U.result;
    const head = [];
    if (i > 0 && r.best) head.push(h("div", { class: "focus-bar" + (p.recommended ? "" : " focus-bar--warn") }, h("span", null, "Showing alternative #" + p.rank + (p.recommended ? "." : ", not recommended.")),
      h("button", { class: "btn btn--ghost", type: "button", onclick: () => focus(0, true) }, "Back to the best pick")));
    put(slot, head, usCard(p, r));
    $$(".us-alt").forEach((b) => b.setAttribute("aria-current", String(Number(b.dataset.idx) === i)));
    requestAnimationFrame(() => A.fitCards());
    if (scroll) {
      slot.scrollIntoView({ behavior: "smooth", block: "start" });
      const hd = $("#us-sym-" + p.rank);
      if (hd) { try { hd.focus({ preventScroll: true }); } catch (e) { hd.focus(); } }
    }
  }

  function lvl(kind, label, value, delta, sub) {
    return h("div", { class: "level level--" + kind },
      h("div", { class: "level__label" }, h("span", { class: "eyebrow", text: label }), ok(delta) ? h("span", { class: "level__delta " + (delta < 0 ? "down" : "up"), text: pctTxt(delta) }) : null),
      h("div", { class: "level__value", text: value }), sub ? h("div", { class: "level__sub" }, sub) : null);
  }
  function usCard(p, r) {
    const rec = p.recommended !== false && !!r.best;
    const eyebrow = !r.best ? "Closest candidate" : r.best === p ? "Best US pick" : "Alternative #" + p.rank;
    const e = p.entry || {}, s = p.stop || {}, t = p.target || {}, pos = p.position || {}, pr = p.probability || {}, du = p.duration || {};
    const entryKind = e.type === "stop" ? "Buy above" : e.type === "limit" ? "Buy at or below" : "Buy at the open";
    const head = h("div", { class: "hero__head" },
      h("div", { class: "hero__id" },
        h("div", { class: "hero__eyebrow" }, h("span", { class: "eyebrow" + (rec && r.best === p ? " eyebrow--best" : ""), text: eyebrow }),
          rec ? null : h("span", { class: "badge badge--warn" }, icon("alert"), "Not recommended"), h("span", { class: "badge badge--us" }, "US · USD")),
        h("h2", { class: "hero__symbol", id: "us-sym-" + p.rank, tabindex: "-1" }, p.ticker),
        h("p", { class: "hero__name" }, p.name || "", p.sector ? h("span", { class: "dot", "aria-hidden": "true", text: "·" }) : null, p.sector || ""),
        h("div", { class: "hero__badges" }, p.setup ? h("span", { class: "badge", title: ok(p.setup.score) ? "Setup quality " + trimNum(p.setup.score, 1) + "/100" : null }, p.setup.label) : null,
          h("span", { class: "badge" }, "Swing · " + (pr.horizon || (r.query || {}).horizon_label || "")),
          e.valid_until ? h("span", { class: "badge" }, "Entry valid until " + dayUS(e.valid_until)) : null)),
      h("div", { class: "hero__last" }, h("div", { class: "hero__last-price num", text: usd(p.last && p.last.price) }), h("div", { class: "hero__last-sub", text: p.last && p.last.date ? "Close · " + dayUS(p.last.date) : "" })));
    const notRec = rec ? null : h("div", { class: "notrec", role: "note" }, icon("alert"),
      h("p", null, h("b", { text: "Not recommended: " }), A.cleanReason(p.not_recommended_reason || "it does not pass the rule") + ". Shown for context, not as a trade to take."));
    const levels = h("div", { class: "levels", role: "group", "aria-label": "Trade levels in US dollars" },
      lvl("entry", "Entry", usd(e.price), null, [h("b", { text: entryKind, title: e.how || null }), e.valid_until ? " · until " + dayUS(e.valid_until) : ""]),
      lvl("stop", "Stop loss", usd(s.price), ok(s.pct) ? -Math.abs(s.pct) : null, s.basis || null),
      lvl("target", "Target", usd(t.price), t.pct, ok(t.chart_resistance) ? ["52-week high ", h("b", { text: usd(t.chart_resistance) })] : null),
      lvl("time", "Shares", ok(p.qty) ? us0.format(p.qty) : "—", null, [ok(pos.value) ? usd(pos.value) + " used" : "", ok(pos.capital_used_pct) ? " · " + trimNum(pos.capital_used_pct, 1) + "% of capital" : ""]));
    const sum = [];
    if (p.qty > 0) sum.push(h("li", null, "Buy ", h("b", { text: shares(p.qty) })));
    if (ok(pos.max_loss)) sum.push(h("li", null, "Worst case ", h("b", { text: usd(pos.max_loss) }), ok(pos.risk_budget) ? " (" + trimNum(pos.max_loss / pos.risk_budget * 100, 1) + "% of " + usd(pos.risk_budget, 0) + ")" : ""));
    if (ok(pr.p)) sum.push(h("li", null, h("b", { text: pText(pr.p) }), " chance of the target first" + (pr.conditional_on_fill ? " if it fills (" + (pr.overall_text || pText(pr.overall)) + " counting the fill)" : "")));
    if (du.eta_date) sum.push(h("li", null, "Typically by " + dayUS(du.eta_date)));
    const analysis = h("div", { class: "analysis" }, oddsBlock(p, r), positionBlock(p, r));
    const why = h("section", { class: "block", "aria-label": "Why this stock" },
      h("div", { class: "why" },
        h("div", null, h("h3", { class: "section-title", style: { "margin-bottom": "10px" }, text: "Why this stock" }), h("ul", { class: "reasons" }, (p.reasons || []).map((x) => h("li", null, h("span", { text: x }))))),
        historyBlock(p)),
      (p.warnings || []).length ? h("ul", { class: "warnings", "aria-label": "Warnings" }, p.warnings.map((w) => h("li", null, icon("alert"), h("span", { text: w })))) : null);
    return h("article", { class: "card hero us-hero" + (rec ? (r.best === p ? "" : " hero--alt") : " hero--closest"), "aria-labelledby": "us-sym-" + p.rank },
      head, notRec, levels, sum.length ? h("ul", { class: "summary", "aria-label": "Summary" }, sum) : null, analysis, signalsBlock(p), why);
  }
  function oddsBlock(p, r) {
    const pr = p.probability || {};
    const tf = pNum(pr.p), sf = pNum(pr.p_stop);
    let ne = pNum(pr.p_neither);
    if (ne == null && tf != null && sf != null) ne = Math.max(0, 100 - tf - sf);
    const within = "within " + (pr.horizon || "the period");
    const segs = [{ key: "good", name: "Target first", v: tf, desc: "The target is hit before the stop " + within + "." },
      { key: "neutral", name: "Neither", v: ne, desc: "Neither level is hit by the last close of the period." },
      { key: "critical", name: "Stop first", v: sf, desc: "The stop is hit first (a bar touching both counts as the stop)." }];
    const total = segs.reduce((a, b) => a + (b.v || 0), 0) || 1;
    const bar = h("div", { class: "segbar", role: "img", "aria-label": segs.map((x) => x.name + " about " + (x.v == null ? "unknown" : x.v + "%")).join(", ") });
    const legend = h("ul", { class: "legend" });
    segs.forEach((x) => {
      if (x.v) {
        const seg = h("div", { class: "segbar__part segbar__part--" + x.key, style: { flex: String(x.v / total) } }, h("span", { text: x.v + "%", "aria-hidden": "true" }));
        withTip(seg, "About " + x.v + "% · " + x.name, x.desc);
        bar.append(seg);
      }
      legend.append(h("li", { "data-k": x.key }, h("span", { class: "swatch swatch--" + x.key }), x.name, h("b", { class: "legend__v", hidden: !!x.v, text: x.v == null ? "—" : x.v + "%" })));
    });
    return h("section", { class: "block", "aria-label": "Probability" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "Chance of target first" }), h("span", { class: "muted", style: { "font-size": "12px" }, text: "simulation · " + us0.format(pr.n || 2000) + " paths" })),
      h("div", { class: "odds" }, h("div", { class: "odds__figure" }, h("small", { class: "odds__about", text: "about " }), tf == null ? "—" : String(tf), h("small", { text: "%" })),
        h("p", { class: "odds__caption", text: "chance the target comes before the stop " + within + (pr.conditional_on_fill ? ", if the entry fills." : ".") })),
      bar, legend,
      ok(pr.p_fill) && pr.conditional_on_fill ? h("p", { class: "sizing-note" }, "The buy-stop fills within 2 sessions in ", h("b", { text: pr.p_fill_text || pText(pr.p_fill) }), " of paths, so ", h("b", { text: pr.overall_text || pText(pr.overall) }), " counting the fill.") : null,
      h("p", { class: "us-base" }, h("b", { text: "Base rate " + (pr.base_rate_text || (r.base_rate && r.base_rate.text) || "—") }), ": " + (pr.base_rate_basis || (r.base_rate && r.base_rate.basis) || "a typical stock in this scan") + "."),
      h("div", { class: "block__rule" }),
      pr.statement ? h("p", { class: "us-statement", text: pr.statement }) : null,
      pr.method ? h("details", { class: "details" }, h("summary", { text: "How this is estimated" }), h("p", { text: pr.method + ". A simulation from the stock's own history, not a promise." })) : null);
  }
  function fact(label, value, small, cls) { return h("div", { class: "fact" }, h("dt", { text: label }), h("dd", { class: cls || null }, value, small ? h("small", { text: small }) : null)); }
  function positionBlock(p, r) {
    const pos = p.position || {}, q = r.query || {}, fees = pos.fees || {};
    const fs = fees.at_stop || {}, ft = fees.at_target || {};
    const free = ok(q.capital_usd) && ok(pos.value) ? Math.max(0, q.capital_usd - pos.value) : null;
    const byRisk = pos.limited_by === "risk";
    return h("section", { class: "block", "aria-label": "Position" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "Position" }), h("span", { class: "muted", style: { "font-size": "12px" }, text: "Whole shares · no leverage" })),
      pos.skip_reason || !p.qty ? h("div", { class: "sizeby sizeby--skip" }, icon("x"), h("div", null, h("div", { class: "sizeby__t", text: "Skipped" }), h("div", { class: "sizeby__s", text: pos.skip_reason || "No whole share fits your limits." })))
        : h("div", { class: "sizeby" }, icon(byRisk ? "shield" : "wallet"), h("div", null,
          h("div", { class: "sizeby__t", text: byRisk ? "Size set by your " + usd(pos.risk_budget, 0) + " risk" : "Size set by your capital" }),
          h("div", { class: "sizeby__s", text: pos.limit_note || "" }))),
      h("dl", { class: "facts" },
        fact("Quantity", shares(pos.qty)),
        fact("Capital used", usd(pos.value, 0), ok(pos.capital_used_pct) ? trimNum(pos.capital_used_pct, 1) + "%" : ""),
        fact("Profit at target", ok(pos.profit_at_target) ? "+" + usd(pos.profit_at_target) : "—", "net of fees", "up"),
        fact("Loss at the stop", ok(pos.max_loss) ? usd(pos.max_loss) : "—", "fees included", "down"),
        fact("Sell fees", ok(fs.total) ? usd(fs.total) : "—", "SEC + FINRA at the stop" + (ok(ft.total) ? " · " + usd(ft.total) + " at target" : "")),
        fact("Capital free", ok(free) ? usd(free, 0) : "—", "not used")),
      ok(p.expected_usd) ? h("p", { class: "sizing-note", text: "Average simulated outcome " + (p.expected_usd < 0 ? "−" : "+") + usd(Math.abs(p.expected_usd)) + " (" + (p.expected_usd_note || "an average over paths, not a forecast") + ")." }) : null,
      p.duration && p.duration.text ? h("p", { class: "sizing-note", text: upFirst(p.duration.text) + "." }) : null);
  }
  function historyBlock(p) {
    const hs = p.history;
    if (!hs || !hs.n) return h("div", null, h("h3", { class: "section-title", style: { "margin-bottom": "10px" }, text: "This setup's past trades" }), h("p", { class: "muted", text: "No past trade of this setup on " + p.ticker + " to show." }));
    const ev = (hs.events || []).slice(-12);
    return h("div", null, h("h3", { class: "section-title", style: { "margin-bottom": "10px" }, text: "This setup's past trades" }),
      h("p", { class: "soft", style: { "font-size": "13px" }, text: upFirst(hs.text || "") + "." }),
      h("p", { class: "us-hist" }, h("span", { class: "up" }, h("b", { text: String(hs.target_first) }), " target first"), " · ", h("span", { class: "down" }, h("b", { text: String(hs.stop_first) }), " stop first"), " · ", h("b", { text: String(hs.neither || 0) }), " neither"),
      ev.length ? h("ul", { class: "us-events", "aria-label": "Past trades, oldest first" }, ev.map((x) => h("li", { class: "us-ev us-ev--" + (x.outcome === "target" ? "up" : x.outcome === "stop" ? "down" : "flat"), title: dayUS(x.date) + ": " + x.outcome },
        h("span", { class: "sr-only", text: dayUS(x.date) + " " + x.outcome })))) : null,
      h("p", { class: "az-small", text: upFirst(hs.note || "a record of the past, beside the simulation; it does not change it") + "." }));
  }
  function signalsBlock(p) {
    const sg = p.signals || {}, v = p.verdict || {};
    const tone = v.label === "Bullish" ? "up" : v.label === "Bearish" ? "down" : "flat";
    const tech = sg.technical || {};
    const fu = sg.fundamentals, cc = sg.copycat, nw = sg.news;
    const box = (title, kids) => h("div", { class: "us-sig" }, h("h4", { class: "us-sig__t", text: title }), kids);
    const techBox = box("Technical", [h("p", { class: "us-sig__line", text: tech.trend_text || "—" }),
      h("dl", { class: "us-kv" }, [["RSI 14", ok(tech.rsi) ? trimNum(tech.rsi, 1) : "—"], ["ATR", ok(tech.atr_pct) ? trimNum(tech.atr_pct, 1) + "%" : "—"], ["Rel. volume", ok(tech.rvol) ? trimNum(tech.rvol, 2) + "×" : "—"],
        ["52-week", ok(tech.low_52w) && ok(tech.high_52w) ? usd(tech.low_52w) + " – " + usd(tech.high_52w) : "—"]].map(([k, x]) => h("div", null, h("dt", { text: k }), h("dd", { text: x }))))]);
    const fuBox = box("Fundamentals (SEC)", !fu ? h("p", { class: "muted", text: "Not requested." }) : !fu.available ? h("p", { class: "muted us-sig__line", text: upFirst(fu.text || "not available") + "." }) : [
      h("p", { class: "us-sig__score" }, h("span", { class: "score-chip score-chip--" + (fu.score >= 60 ? "up" : fu.score < 40 ? "down" : "none") }, h("b", { text: ok(fu.score) ? String(Math.round(fu.score)) : "—" }), "/100",
        h("span", { class: "score-chip__label", text: "coverage " + Math.round((fu.coverage || 0) * 100) + "%" })), ok(fu.pe) ? h("span", { class: "muted", text: " · P/E " + trimNum(fu.pe, 1) }) : null),
      (fu.checks || []).length ? h("ul", { class: "us-checks" }, fu.checks.map((c) => h("li", null, h("span", { text: c.text || c.name }), ok(c.score) ? h("b", { class: c.score >= 0.6 ? "up" : c.score < 0.4 ? "down" : null, text: Math.round(c.score * 100) + "%" }) : null))) : null,
      fu.text ? h("p", { class: "az-small", text: upFirst(fu.text) + "." }) : null]);
    const ccBox = box("13F copycat", !cc ? h("p", { class: "muted", text: "Not requested." }) : !cc.available ? h("p", { class: "muted us-sig__line", text: upFirst(cc.text || "not available") + "." }) : [
      (cc.items || []).length ? h("ul", { class: "us-13f" }, cc.items.map((x) => h("li", null, h("span", { class: "tag tag--" + (/NEW|ADDED/.test(x.status) ? "up" : /TRIM|SOLD/.test(x.status) ? "down" : "flat"), text: x.status }),
        h("span", { text: (x.person || x.filer) + (ok(x.change_pct) ? " " + pctTxt(x.change_pct, 1) : "") + (ok(x.pct_of_13f) ? " · " + trimNum(x.pct_of_13f, 1) + "% of its 13F" : "") + (x.period ? " · " + x.period : "") })))) : null,
      h("p", { class: "us-sig__line", text: upFirst(cc.text || "") + "." }), cc.caveat ? h("p", { class: "az-small", text: cc.caveat }) : null]);
    const nwBox = box("News (Nasdaq)", !nw ? h("p", { class: "muted", text: "Not requested." }) : !nw.available ? h("p", { class: "muted us-sig__line", text: upFirst(nw.text || "not available") + "." }) : [
      (nw.items || []).length ? h("ul", { class: "news-list news-list--compact" }, nw.items.slice(0, 4).map((x) => h("li", { class: "news-item news-item--plain" },
        h("div", { class: "news-item__body" }, /^https?:\/\//.test(x.link || "") ? h("a", { class: "news-item__title", href: x.link, target: "_blank", rel: "noopener noreferrer", text: x.title }) : h("span", { class: "news-item__title", text: x.title }),
          h("p", { class: "news-item__meta" }, h("span", { text: [x.by, x.published_et].filter(Boolean).join(" · ") }), (x.tags || []).map((t) => h("span", { class: "tag", text: t }))))))) : null,
      h("p", { class: "us-sig__line", text: upFirst(nw.text || "") + "." })]);
    return h("section", { class: "block us-signals", "aria-label": "Signals beside the odds" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "Signals beside the odds" }), h("span", { class: "muted", style: { "font-size": "12px" }, text: NEVER })),
      v.label ? h("div", { class: "us-verdict" }, h("span", { class: "risk-pill risk-pill--" + tone }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), v.label,
        v.agreement ? h("small", { text: " · " + v.agreement + " agree" }) : null), h("p", { class: "us-verdict__text", text: v.text || "" })) : null,
      h("div", { class: "us-sigs" }, techBox, fuBox, ccBox, nwBox));
  }
  function altsCard(r) {
    const rows = U.picks.map((p, i) => {
      const pr = p.probability || {};
      const tf = pNum(pr.p), sf = pNum(pr.p_stop), ne = pNum(pr.p_neither) != null ? pNum(pr.p_neither) : Math.max(0, 100 - (tf || 0) - (sf || 0));
      const lv = (label, v, d, kind) => h("span", { class: "alt__lvl r" + (kind ? " is-" + kind : "") }, h("span", { class: "alt__label", text: label }), h("b", { text: usd(v) }), ok(d) ? h("span", { text: pctTxt(d) }) : null);
      const rec = p.recommended !== false && !!r.best;
      const btn = h("button", { class: "alt us-alt" + (rec ? "" : " alt--no"), type: "button", "data-idx": String(i), "aria-current": String(i === U.focus),
        "aria-label": "#" + p.rank + " " + p.ticker + (rec ? "" : ", not recommended") + ", " + (p.setup ? p.setup.label : "") + ", entry " + usd(p.entry.price) + ", stop " + usd(p.stop.price) + ", target " + usd(p.target.price) + ", " + pText(pr.p) + " target first" + (pr.conditional_on_fill ? " if filled" : "") },
        h("span", { class: "alt__rank", text: String(p.rank) }),
        h("span", { class: "alt__sym" }, h("b", { text: p.ticker }), h("span", { text: p.name || "" }), rec ? null : h("span", { class: "alt__flag", title: p.not_recommended_reason || "" }, "Not recommended")),
        h("span", { class: "alt__setup", title: p.setup ? p.setup.label : null, text: p.setup ? p.setup.label : "" }),
        h("span", { class: "alt__lvls" }, lv("Entry", p.entry.price), lv("Stop", p.stop.price, ok(p.stop.pct) ? -Math.abs(p.stop.pct) : null, "stop"), lv("Target", p.target.price, p.target.pct, "target")),
        h("span", { class: "alt__meta" },
          h("span", { class: "alt__p" }, h("span", { class: "alt__label", text: "Target first" }), h("b", null, tf == null ? "—" : "≈" + tf + "%", pr.conditional_on_fill ? h("small", { class: "muted", style: { "font-weight": "500" }, text: " if filled" }) : null),
            h("div", { class: "segbar segbar--thin", "aria-hidden": "true" }, tf ? h("div", { class: "segbar__part segbar__part--good", style: { flex: String(tf) } }) : null,
              ne ? h("div", { class: "segbar__part segbar__part--neutral", style: { flex: String(ne) } }) : null, sf ? h("div", { class: "segbar__part segbar__part--critical", style: { flex: String(sf) } }) : null)),
          h("span", { class: "alt__eta" }, h("span", { class: "alt__label", text: "ETA" }), p.duration && p.duration.eta_date ? dayUS(p.duration.eta_date) : "—"),
          h("span", { class: "r" }, h("span", { class: "alt__label", text: "R:R" }), ok(p.reward_risk) ? nf(2).format(p.reward_risk) : "—")),
        h("span", { class: "alt__go", "aria-hidden": "true" }, icon("arrow")));
      btn.addEventListener("click", () => { if (i !== U.focus) focus(i, true); });
      return h("li", null, btn);
    });
    return h("section", { class: "card alts", "aria-labelledby": "us-alts-title" },
      h("div", { class: "alts__head" }, h("h2", { class: "section-title", id: "us-alts-title", text: r.best ? "All candidates" : "Closest candidates, not recommended" }),
        h("span", { class: "muted alts__note", text: "A pick needs at least one share within your risk, reward:risk of at least 1, a positive average outcome after fees and at least a 10% chance counting the fill; those that pass are ranked by that chance. Choose one to see its plan." })),
      h("div", { class: "alts__cols", "aria-hidden": "true" }, h("span", { text: "#" }), h("span", { text: "Stock" }), h("span", { class: "c-setup", text: "Setup" }),
        h("span", { class: "r", text: "Entry" }), h("span", { class: "r", text: "Stop" }), h("span", { class: "r", text: "Target" }), h("span", { text: "Chance" }), h("span", { text: "ETA" }), h("span", { class: "r", text: "R:R" }), h("span")),
      h("ul", { class: "alts__list" }, rows));
  }
  function notesCard(r) {
    const n = r.notes || {};
    return h("section", { class: "card us-notes", "aria-labelledby": "us-notes-title" },
      h("h2", { class: "section-title", id: "us-notes-title", text: "Before you buy US shares" }),
      h("dl", { class: "us-notes__list" },
        n.lrs ? [h("dt", { text: "From India (LRS)" }), h("dd", { text: n.lrs })] : null,
        n.fees ? [h("dt", { text: "Fees" }), h("dd", { text: n.fees })] : null,
        n.probability ? [h("dt", { text: "The odds" }), h("dd", { text: n.probability })] : null,
        n.copycat ? [h("dt", { text: "13F filings" }), h("dd", { text: n.copycat })] : null),
      h("p", { class: "us-disclaimer" }, h("b", { text: "Not investment advice. " }), r.disclaimer || ("Educational tool, not investment advice. " + (r.disclaimer_us || ""))));
  }

  // ------------------------------------------------------------------ entry (app.js route())
  function show(changed) {
    build();
    if (!U.status) loadStatus();
    if (A.demo === "us" && !U.demoRan) { U.demoRan = true; window.setTimeout(run, 50); }
    else if (changed) { const t = $("#us-title"); if (t) { t.setAttribute("tabindex", "-1"); try { t.focus({ preventScroll: true }); } catch (e) { /* old browser */ } } }
  }
  window.setInterval(() => { if (U.built && !root.hidden) loadStatus(); }, 60000);
  window.NSEUS = { show: show, state: U };
})();
