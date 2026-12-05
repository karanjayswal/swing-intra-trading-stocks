/* NSE stock finder UI. Plain ES2020, no build step. Talks to app/server.py (DESIGN.md section 6.2).
   Everything that comes from the API is inserted with textContent (never innerHTML). */
(function () {
  "use strict";

  const TZ = "Asia/Kolkata";
  const qs = new URLSearchParams(location.search);
  const DEMO = qs.get("demo");                  // swing | intraday | next | none: fill the form and run
  // mock market state, forwarded to the API; each demo implies the moment its sample was taken
  const PAGE_STATE = qs.get("state") || ({ swing: "holiday", intraday: "open", next: "closed", none: "holiday", short: "open", both: "open" }[DEMO] || null);
  const STAGES = ["Universe", "Prices", "Setups", "Simulation", "Ranking"];
  const PERIOD_WORDS = { "2d": "2 days", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months" };
  const PERIOD_SESSIONS = { "2d": 2, "1w": 5, "2w": 10, "1m": 21, "3m": 63 };
  const SYMBOL_RE = /^[A-Z0-9&-]{1,20}\.NS$/;
  const LWC = window.LightweightCharts;

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const S = {
    status: null, offset: 0, result: null, picks: [], focus: 0, interval: null,
    job: null, poll: null, started: 0, stageIdx: -1, busy: false,
    chart: null, chartData: null, chartReq: 0, chartPick: null, riskUnit: "amount",
    ticker: null, seriesOff: {}, smcOn: false,
  };

  // ------------------------------------------------------------------ formatting
  const nfCache = {};
  function nf(dec) {
    const k = String(dec);
    if (!nfCache[k]) nfCache[k] = new Intl.NumberFormat("en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });
    return nfCache[k];
  }
  const ok = (x) => typeof x === "number" && isFinite(x);
  function inr(x, dec) {
    if (!ok(x)) return "—";
    const d = dec == null ? 2 : dec;
    return (x < 0 ? "−" : "") + "₹" + nf(d).format(Math.abs(x));
  }
  function inrSigned(x, dec) {
    if (!ok(x)) return "—";
    return (x > 0 ? "+" : x < 0 ? "−" : "") + "₹" + nf(dec == null ? 2 : dec).format(Math.abs(x));
  }
  function pctTxt(x, dec, signed) {
    if (!ok(x)) return "—";
    const d = dec == null ? 2 : dec;
    const s = nf(d).format(Math.abs(x)) + "%";
    if (signed === false) return (x < 0 ? "−" : "") + s;
    return (x > 0 ? "+" : x < 0 ? "−" : "") + s;
  }
  function trimNum(x, maxDec) {
    return new Intl.NumberFormat("en-IN", { maximumFractionDigits: maxDec == null ? 2 : maxDec }).format(x);
  }
  function prob(x) { return ok(x) ? Math.round(x * 100) : null; }
  // a buy-stop's odds are "if the entry fills" (the engine's paths start filled, probability.conditional_on_fill);
  // the chance counting the fill is probability.target_first_overall (target_first x p_fill)
  function fillCond(p) {
    const pr = (p && p.probability) || {};
    if (pr.conditional_on_fill === true || pr.conditional_on_fill === false) return pr.conditional_on_fill;
    return ok(pr.p_fill) && !!p.entry && p.entry.type === "stop";
  }
  function overallPct(p) {
    const pr = (p && p.probability) || {};
    if (ok(pr.target_first_overall)) return prob(pr.target_first_overall);
    return ok(pr.target_first) && ok(pr.p_fill) ? prob(pr.target_first * pr.p_fill) : prob(pr.target_first);
  }
  function chanceText(p) {
    const tf = prob(((p && p.probability) || {}).target_first);
    if (tf == null) return "";
    return tf + "%" + (fillCond(p) ? " if the entry fills, about " + overallPct(p) + "% counting the fill" : "");
  }
  function inWords(n) {
    if (!ok(n) || n <= 0) return "";
    if (n >= 1e7) return trimNum(n / 1e7) + " crore rupees";
    if (n >= 1e5) return trimNum(n / 1e5) + " lakh rupees";
    if (n >= 1e3) return trimNum(n / 1e3) + " thousand rupees";
    return trimNum(n, 0) + " rupees";
  }
  const dtfCache = {};
  function dtf(opts) {
    const k = JSON.stringify(opts);
    if (!dtfCache[k]) dtfCache[k] = new Intl.DateTimeFormat("en-GB", Object.assign({ timeZone: TZ }, opts));
    return dtfCache[k];
  }
  function parts(date, opts) {
    const o = {};
    dtf(opts).formatToParts(date).forEach((p) => { o[p.type] = p.value; });
    return o;
  }
  function dayLabel(input, withWeekday) {
    if (!input) return "—";
    const d = typeof input === "string" && input.length === 10 ? new Date(input + "T12:00:00+05:30") : new Date(input);
    if (isNaN(d)) return String(input);
    const p = parts(d, { weekday: "short", day: "numeric", month: "short" });
    return (withWeekday === false ? "" : p.weekday + " ") + p.day + " " + p.month;
  }
  function timeLabel(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return "";
    const p = parts(d, { hour: "2-digit", minute: "2-digit", hour12: false });
    return p.hour + ":" + p.minute;
  }
  function minutesLabel(m) {
    if (!ok(m)) return "—";
    const h = Math.floor(m / 60);
    const mm = Math.round(m % 60);
    if (!h) return mm + " min";
    return h + "h " + String(mm).padStart(2, "0") + "m";
  }
  function plural(n, word) { return (typeof n === "number" && Number.isInteger(n) ? nf(0).format(n) : n) + " " + word + (n === 1 ? "" : "s"); }   // 2,995 shares (en-IN)
  function baseSym(sym) { return String(sym || "").replace(/\.NS$/, ""); }

  // ------------------------------------------------------------------ DOM helpers
  function h(tag, attrs) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const k of Object.keys(attrs)) {
        const v = attrs[k];
        if (v == null || v === false) continue;
        if (k === "class") el.className = v;
        else if (k === "text") el.textContent = v;
        else if (k === "style") for (const sk of Object.keys(v)) el.style.setProperty(sk, v[sk]);
        else if (k.slice(0, 2) === "on" && typeof v === "function") el.addEventListener(k.slice(2), v);
        else el.setAttribute(k, v === true ? "" : String(v));
      }
    }
    for (let i = 2; i < arguments.length; i++) append(el, arguments[i]);
    return el;
  }
  function append(el, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) { kid.forEach((k) => append(el, k)); return; }
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  const ICONS = {
    check: '<path d="M5 12.5l4.2 4.2L19 7.5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>',
    minus: '<path d="M7 12h10" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>',
    alert: '<path d="M12 3.5l9.5 16.5h-19z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M12 10v4.5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><circle cx="12" cy="17.3" r="1.1" fill="currentColor"/>',
    info: '<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M12 11v5.5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><circle cx="12" cy="7.8" r="1.1" fill="currentColor"/>',
    x: '<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M9 9l6 6M15 9l-6 6" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
    calendar: '<rect x="3.5" y="5" width="17" height="15" rx="3" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M3.5 10h17M8 3v4M16 3v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    clock: '<circle cx="12" cy="12" r="8.5" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M12 7.5V12l3 2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    arrow: '<path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5" fill="none" stroke="currentColor" stroke-width="1.8"/>',
    order: '<path d="M4 17l5-5 3.5 3.5L20 8" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="M15 8h5v5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    shield: '<path d="M12 3l7.5 3v5.5c0 4.6-3.2 8.2-7.5 9.5-4.3-1.3-7.5-4.9-7.5-9.5V6z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M8.8 12.2l2.2 2.2 4.4-4.6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    wallet: '<rect x="3.5" y="6" width="17" height="13" rx="3" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M3.5 9.5h17M15.5 14h2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M6 6l9-2.5 1 2.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
    candles: '<path d="M7 4v16M17 3v15" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><rect x="5" y="8" width="4" height="7" rx="1" fill="currentColor"/><rect x="15" y="6" width="4" height="8" rx="1" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M12 6v12" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><rect x="10" y="10" width="4" height="5" rx="1" fill="currentColor"/>',
    retry: '<path d="M4.5 12a7.5 7.5 0 0 1 13-5.1M19.5 12a7.5 7.5 0 0 1-13 5.1" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M17.8 3.5v3.8H14M6.2 20.5v-3.8H10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="2"/><path d="M15.5 15.5l5 5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    up: '<path d="M12 5l7 11H5z" fill="currentColor"/>',
    down: '<path d="M12 19L5 8h14z" fill="currentColor"/>',
    structure: '<path d="M3 17l5-6 4 3 5-7 4 4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><path d="M12 7h9" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2 2"/>',
  };
  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.innerHTML = ICONS[name] || "";
    return svg;
  }
  function announce(msg) {
    const live = $("#live");
    live.textContent = "";
    window.setTimeout(() => { live.textContent = msg; }, 30);
  }
  function tok(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  function apiUrl(path, extra) {
    const u = new URL(path, location.origin);
    if (PAGE_STATE) u.searchParams.set("state", PAGE_STATE);
    if (extra) for (const k of Object.keys(extra)) u.searchParams.set(k, extra[k]);
    return u.pathname + u.search;
  }
  async function getJSON(url, opts) {
    const res = await fetch(url, Object.assign({ cache: "no-store", headers: { Accept: "application/json" } }, opts || {}));
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    return { res, data };
  }

  // ------------------------------------------------------------------ tooltip
  const tip = $("#tooltip");
  function showTip(target, title, text) {
    tip.replaceChildren(h("b", { text: title }), document.createTextNode(text || ""));
    tip.hidden = false;
    const r = target.getBoundingClientRect();
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let x = r.left + r.width / 2 - tw / 2;
    x = Math.max(8, Math.min(x, window.innerWidth - tw - 8));
    let y = r.top - th - 8;
    if (y < 8) y = r.bottom + 8;
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  function hideTip() { tip.hidden = true; }
  function withTip(el, title, text) {
    el.addEventListener("pointerenter", () => showTip(el, title, text));
    el.addEventListener("pointerleave", hideTip);
    el.addEventListener("focus", () => showTip(el, title, text));
    el.addEventListener("blur", hideTip);
    return el;
  }
  window.addEventListener("scroll", hideTip, { passive: true });

  // ------------------------------------------------------------------ theme
  // default = the OS preference (prefers-color-scheme); a click on Light / Dark is remembered
  function currentTheme() { return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark"; }
  function savedTheme() {
    try { const v = window.localStorage.getItem("nsetrader.theme"); return v === "light" || v === "dark" ? v : null; } catch (e) { return null; }
  }
  function setThemeButtons() {
    const t = currentTheme();
    $$("[data-theme-set]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeSet === t)));
  }
  function applyTheme(t, save) {
    if (t !== "light" && t !== "dark") return;
    const changed = t !== currentTheme();
    document.documentElement.setAttribute("data-theme", t);
    if (save) { try { window.localStorage.setItem("nsetrader.theme", t); } catch (e) { /* storage blocked: this visit only */ } }
    setThemeButtons();
    if (!changed) return;
    if (S.chartData && S.chartPick) drawChart(S.chartPick, S.chartData);
    if (S.ticker) renderTicker(S.ticker);
    try { document.dispatchEvent(new CustomEvent("nse:theme", { detail: { theme: t } })); } catch (e) { /* old browser */ }
  }
  $$("[data-theme-set]").forEach((b) => b.addEventListener("click", () => applyTheme(b.dataset.themeSet, true)));
  try {
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const follow = () => { if (!savedTheme() && !qs.get("theme")) applyTheme(mq.matches ? "light" : "dark", false); };
    if (mq.addEventListener) mq.addEventListener("change", follow); else if (mq.addListener) mq.addListener(follow);
  } catch (e) { /* no matchMedia */ }
  setThemeButtons();

  // ------------------------------------------------------------------ clock and market status
  function nowMs() { return Date.now() + S.offset; }
  function tickClock() {
    const d = new Date(nowMs());
    const p = parts(d, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, weekday: "short", day: "numeric", month: "short" });
    $("#clock-time").textContent = p.hour + ":" + p.minute + ":" + p.second;
    $("#clock-date").textContent = p.weekday + " " + p.day + " " + p.month;
    const st = S.status;
    if (st && st.state === "open" && st.date) {
      const flat = Date.parse(st.date + "T" + (st.flat_by || "15:15") + ":00+05:30");
      const left = flat - nowMs();
      const chip = $("#flat-chip");
      chip.hidden = false;
      $(".chip__label", chip).textContent = "Flat by " + (st.flat_by || "15:15");
      if (left > 0) {
        const mins = Math.floor(left / 60000);
        const secs = Math.floor((left % 60000) / 1000);
        $("#flat-countdown").textContent = mins >= 60 ? Math.floor(mins / 60) + "h " + String(mins % 60).padStart(2, "0") + "m"
          : mins >= 10 ? mins + "m" : mins + "m " + String(secs).padStart(2, "0") + "s";
      } else {
        $("#flat-countdown").textContent = "now";
      }
    }
    updateStale();
  }
  const PROVIDER_NAMES = { yahoo: "Yahoo", moneycontrol: "Moneycontrol", "nse-bhavcopy": "NSE bhavcopy", nse: "NSE", fixture: "Sample data (real NSE prices)", indmoney: "INDmoney" };
  function providerName(p) { return PROVIDER_NAMES[p] || p; }
  function setSource(names, delayed, title) {
    const chip = $("#source-chip");
    if (!names || !names.length) { chip.hidden = true; return; }
    chip.hidden = false;
    $("#source-text").textContent = names.map(providerName).join(" + ") + (delayed ? " · delayed" : "");
    chip.title = title || "";
  }
  function statusText(st) {
    switch (st.state) {
      case "open": return "NSE open";
      case "pre_open": return "Pre-open";
      case "closed": return "NSE closed";
      case "holiday": return "Holiday" + (st.holiday_name ? ": " + st.holiday_name : "");
      case "weekend": return "Weekend";
      default: return "NSE " + (st.state || "status unknown");
    }
  }
  function renderStatus(st) {
    S.status = st;
    const pill = $("#status-pill");
    pill.dataset.state = st.state || "unknown";
    const label = statusText(st);
    $("#status-text").textContent = label;
    pill.title = label + (st.warnings && st.warnings.length ? " — " + st.warnings.join(" ") : "");
    if (st.state !== "open") $("#flat-chip").hidden = true;
    const next = $("#next-chip");
    if (st.state !== "open" && st.next_open) {
      next.hidden = false;
      $("#next-open").textContent = dayLabel(st.next_session_date || st.next_open) + ", " + timeLabel(st.next_open) + " IST";
    } else {
      next.hidden = true;
    }
    $("#mock-chip").hidden = !st.mock;
    if (st.flat_by) {
      $$(".js-flat").forEach((x) => {
        x.textContent = st.flat_by;
        x.title = st.flat_by !== "15:15" ? "15:05 while NSE's closing-auction rules stop F&O stocks at 15:15 (sessions before 7 Dec 2026); 15:15 after that" : "";
      });
    }
    const prov = st.providers || {};
    const okNames = Object.keys(prov).filter((k) => prov[k] === "ok");
    if (!S.result) {
      const title = Object.keys(prov).map((k) => providerName(k) + ": " + String(prov[k]).replace("_", " ")).join(" · ");
      setSource(okNames.slice(0, 1), true, title);
    }
    tickClock();
    updatePeriodHint();
    updateSide(false);
  }
  async function loadStatus() {
    try {
      const { res, data } = await getJSON(apiUrl("/api/status"));
      if (!res.ok || !data) throw new Error((data && data.error) || "HTTP " + res.status);
      if (data.now) {
        const t = Date.parse(data.now);
        if (!isNaN(t)) S.offset = t - Date.now();
      }
      renderStatus(data);
    } catch (err) {
      const pill = $("#status-pill");
      pill.dataset.state = "error";
      $("#status-text").textContent = "Status unavailable";
      pill.title = String(err.message || err);
      S.status = S.status || null;
    }
    return S.status;
  }

  // ------------------------------------------------------------------ ticker tape (NIFTY 50, breadth, constituents)
  function dirClass(x) { return !ok(x) || x === 0 ? "is-flat" : x > 0 ? "is-up" : "is-down"; }
  function svgEl(tag, attrs) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const k of Object.keys(attrs || {})) el.setAttribute(k, String(attrs[k]));
    return el;
  }
  function drawSpark(svg, values, w, hgt, cls) {
    if (!svg) return;
    svg.replaceChildren();
    const v = (values || []).filter(ok);
    if (v.length < 2) return;
    const lo = Math.min.apply(null, v), hi = Math.max.apply(null, v), span = hi - lo || 1;
    const pts = v.map((x, i) => [(i / (v.length - 1)) * w, hgt - 1.5 - ((x - lo) / span) * (hgt - 3)]);
    const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
    const color = cls === "is-down" ? "var(--down)" : cls === "is-up" ? "var(--up)" : "var(--ink-3)";
    svg.append(svgEl("path", { d: d + " L" + w + " " + hgt + " L0 " + hgt + " Z", class: "area", fill: color }));
    svg.append(svgEl("path", { d: d, stroke: color }));
  }
  function renderTicker(t) {
    S.ticker = t;
    const ix = (t.indices || [])[0];
    const sum = [];
    if (ix && ok(ix.last)) {
      const cls = dirClass(ix.change_pct);
      $("#idx").hidden = false;
      $("#idx-name").textContent = ix.name || "NIFTY 50";
      $("#idx-last").textContent = nf(2).format(ix.last);
      const chg = $("#idx-chg");
      chg.className = "idx__chg num " + cls;
      chg.textContent = (ok(ix.change) ? (ix.change > 0 ? "+" : ix.change < 0 ? "−" : "") + nf(2).format(Math.abs(ix.change)) + " " : "") + "(" + pctTxt(ix.change_pct) + ")";
      $("#idx").title = (ix.name || "NIFTY 50") + " close " + dayLabel(ix.as_of) + ", previous " + nf(2).format(ix.prev_close);
      drawSpark($("#idx-spark"), ix.spark, 76, 20, cls);
      sum.push((ix.name || "NIFTY 50") + " " + nf(2).format(ix.last) + ", " + (ix.change_pct < 0 ? "down " : "up ") + nf(2).format(Math.abs(ix.change_pct || 0)) + "%.");
    }
    const br = t.breadth;
    const bEl = $("#breadth");
    if (br && (br.advances + br.declines + br.unchanged) > 0) {
      const tot = br.advances + br.declines + br.unchanged;
      bEl.hidden = false;
      bEl.title = "Breadth" + (t.intraday ? " now" : " on the last session") + ": " + br.advances + " up, " + br.declines + " down, " + br.unchanged + " unchanged, of " + (br.of || tot) + " NIFTY 50 stocks with data";
      bEl.replaceChildren(
        h("span", { class: "breadth__bar", "aria-hidden": "true" },
          br.advances ? h("i", { class: "a", style: { flex: String(br.advances / tot) } }) : null,
          br.unchanged ? h("i", { class: "u", style: { flex: String(br.unchanged / tot) } }) : null,
          br.declines ? h("i", { class: "d", style: { flex: String(br.declines / tot) } }) : null),
        h("span", null, h("b", { class: "is-up", text: String(br.advances) }), " up · ", h("b", { class: "is-down", text: String(br.declines) }), " down"));
      sum.push(br.advances + " NIFTY 50 stocks up, " + br.declines + " down.");
    }
    const movers = t.movers || [];
    const track = $("#tape-track");
    $("#tape-scroll").classList.toggle("is-empty", !movers.length);
    if (movers.length) {
      const group = () => h("div", { class: "tape__group" }, movers.map((m) => h("span", { class: "tick" },
        h("span", { class: "tick__sym", text: baseSym(m.symbol) }),
        h("span", { class: "tick__px", text: nf(2).format(m.last) }),
        h("span", { class: "tick__chg " + dirClass(m.change_pct), text: pctTxt(m.change_pct) }))));
      track.replaceChildren(group(), group());
      track.style.setProperty("--tape-dur", Math.max(40, movers.length * 2.6).toFixed(0) + "s");
    } else {
      // /api/ticker answers "notes": [...] (DESIGN 6.2), e.g. "NIFTY 50 unavailable from every source"
      const why = (t.notes || []).filter(Boolean).join(" · ");
      const lead = ix && ok(ix.last) ? "Constituent prices unavailable" : "Index data unavailable";
      track.replaceChildren(h("span", { class: "tape__empty", title: why, text: why ? lead + ": " + why : lead }));
    }
    const when = ix && ix.as_of ? ix.as_of : t.as_of;
    $("#tape-asof").textContent = t.intraday ? "Delayed · " + timeLabel(t.as_of_time || t.generated_at) + " IST" : when ? "Close " + dayLabel(when, false) : "";
    $("#tape-summary").textContent = sum.join(" ");
    if ($("#mini-chart")) drawMiniChart();
  }
  async function loadTicker() {
    try {
      const { res, data } = await getJSON(apiUrl("/api/ticker"));
      if (!res.ok || !data) throw new Error((data && data.error) || "HTTP " + res.status);
      renderTicker(data);
    } catch (err) {
      $("#tape-asof").textContent = "";
      $("#tape-scroll").classList.add("is-empty");
      $("#tape-track").replaceChildren(h("span", { class: "tape__empty", title: String(err.message || err), text: "Index data unavailable" }));
    }
  }

  // ------------------------------------------------------------------ NIFTY 50 mini candlestick chart (empty state)
  function drawMiniChart() {
    const box = $("#mini-chart");
    const ix = S.ticker && (S.ticker.indices || [])[0];
    if (!box) return;
    const c = ix && ix.candles ? ix.candles.filter((x) => ok(x.o) && ok(x.h) && ok(x.l) && ok(x.c)).slice(-30) : [];
    if (c.length < 5) { box.hidden = true; return; }
    box.hidden = false;
    const W = Math.max(240, Math.round($("#mini-chart-svg").clientWidth || 420)), H = 150, padR = 48, padT = 8, padB = 8;
    const lo = Math.min.apply(null, c.map((x) => x.l)), hi = Math.max.apply(null, c.map((x) => x.h));
    const span = hi - lo || 1;
    const y = (v) => padT + (1 - (v - lo) / span) * (H - padT - padB);
    const step = (W - padR) / c.length;
    const bw = Math.max(3, Math.min(9, step * 0.6));
    const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img",
      "aria-label": (ix.name || "NIFTY 50") + " daily candles, last " + c.length + " sessions, from " + nf(2).format(c[0].c) + " to " + nf(2).format(c[c.length - 1].c) });
    [hi, (hi + lo) / 2, lo].forEach((v) => {
      svg.append(svgEl("line", { x1: 0, x2: W - padR + 4, y1: y(v), y2: y(v), class: "gl" }));
      const tx = svgEl("text", { x: W, y: y(v) + 3.5, "text-anchor": "end", class: "gt" });
      tx.textContent = nf(0).format(v);
      svg.append(tx);
    });
    const hl = svgEl("line", { x1: 0, x2: 0, y1: 0, y2: H, class: "hl", visibility: "hidden" });
    svg.append(hl);
    c.forEach((k, i) => {
      const cx = step * i + step / 2;
      const up = k.c >= k.o;
      const cls = up ? "cu" : "cd";
      svg.append(svgEl("line", { x1: cx, x2: cx, y1: y(k.h), y2: y(k.l), class: cls, "stroke-width": 1 }));
      const top = y(Math.max(k.o, k.c)), bot = y(Math.min(k.o, k.c));
      svg.append(svgEl("rect", { x: cx - bw / 2, y: top, width: bw, height: Math.max(1, bot - top), rx: 1, class: cls, "stroke-width": 1 }));
      const hit = svgEl("rect", { x: step * i, y: 0, width: step, height: H, class: "hit" });
      const prev = i > 0 ? c[i - 1].c : null;
      hit.addEventListener("pointerenter", () => {
        hl.setAttribute("x1", cx); hl.setAttribute("x2", cx); hl.setAttribute("visibility", "visible");
        showTip(hit, dayLabel(k.d), "O " + nf(2).format(k.o) + " · H " + nf(2).format(k.h) + " · L " + nf(2).format(k.l) + " · C " + nf(2).format(k.c) + (ok(prev) ? " (" + pctTxt((k.c / prev - 1) * 100) + ")" : ""));
      });
      hit.addEventListener("pointerleave", () => { hl.setAttribute("visibility", "hidden"); hideTip(); });
      svg.append(hit);
    });
    const first = c[0], last = c[c.length - 1];
    const chg = (last.c / first.c - 1) * 100;
    $("#mini-chart-val").className = "mini-chart__val chg-arrow " + dirClass(chg);
    $("#mini-chart-val").textContent = nf(2).format(last.c) + " · " + pctTxt(chg) + " in " + c.length + " sessions";
    $("#mini-chart-svg").replaceChildren(svg);
    $("#mini-chart-foot").textContent = "Daily candles " + dayLabel(first.d, false) + " to " + dayLabel(last.d, false) + " · hollow = up, filled = down · " + providerName(ix.provider || "") + ", delayed";
  }

  // ------------------------------------------------------------------ form
  const F = {
    form: $("#pick-form"), capital: $("#capital"), pct: $("#pct"), slider: $("#pct-slider"), risk: $("#risk"),
    universe: $("#universe"), symbols: $("#symbols"), sessions: $("#sessions"), submit: $("#submit"),
    smc: $("#smc-filter"),
  };
  // rupee text: "2,500.50", "30k", "5L", "2.5 lakh", "1cr" (money.js, the forms picker.parse_money takes)
  const Money = window.NSEMoney;
  function capitalValue() { const r = Money.parse(F.capital.value); return r.ok ? r.value : NaN; }
  function numValue(el) { const t = el.value.replace(/[,%\s]/g, ""); return t === "" ? NaN : Number(t); }
  function periodValue() {
    const r = $("input[name=period]:checked");
    const v = r ? r.value : "1w";
    if (v === "custom") {
      const n = parseInt(F.sessions.value, 10);
      return isFinite(n) ? n + "d" : "custom";
    }
    return v;
  }
  function setCapital(n) {
    F.capital.value = ok(n) ? nf(0).format(n) : "";
    syncCapital();
  }
  function syncCapital() {
    const r = Money.parse(F.capital.value);
    const n = r.ok ? r.value : NaN;
    $("#capital-hint").textContent = r.empty ? "Enter an amount in rupees" : !r.ok ? "Type an amount like 1,00,000, 5L or 2.5 lakh"
      : n > 0 ? inWords(n) + (r.unit ? " (" + inr(n, n % 1 ? 2 : 0) + ")" : "") : "Enter an amount in rupees";
    $$("[data-capital]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.capital) === n)));
    updateRiskHint();
  }
  // regroup plain digits as they are typed; a decimal point, "k", "L", "lakh" or "cr" stays as typed
  function groupDigits(el) {
    const caret = el.selectionStart == null ? el.value.length : el.selectionStart;
    const t = Money.typing(el.value, caret);
    if (t.text === el.value) return;
    el.value = t.text;
    try { el.setSelectionRange(t.caret, t.caret); } catch (e) { /* not focused */ }
  }
  // on leaving the field: show what was understood ("30k" -> "30,000"), or say why it is not an amount
  function settleMoney(el, field) {
    const r = Money.parse(el.value);
    if (r.empty) return;
    if (!r.ok) { setFieldError(field, r.error); return; }
    const txt = Money.format(r.value);
    if (txt && txt !== el.value) el.value = txt;
  }
  F.capital.addEventListener("input", () => {
    groupDigits(F.capital);
    clearFieldError("capital");
    syncCapital();
  });
  F.capital.addEventListener("change", () => { settleMoney(F.capital, "capital"); syncCapital(); });
  $$("[data-capital]").forEach((b) => b.addEventListener("click", () => { setCapital(Number(b.dataset.capital)); clearFieldError("capital"); }));

  function setPct(v, from) {
    if (from !== "input") F.pct.value = ok(v) ? trimNum(v, 2).replace(/,/g, "") : "";
    if (ok(v) && from !== "slider") F.slider.value = String(Math.min(20, Math.max(0.5, v)));
    const sv = Number(F.slider.value);
    F.slider.style.setProperty("--fill", ((sv - 0.5) / 19.5 * 100).toFixed(1) + "%");
    F.slider.setAttribute("aria-valuetext", (ok(v) ? trimNum(v, 2) : sv) + " percent");
    $$("[data-pct]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.pct) === v)));
    clearFieldError("pct");
  }
  F.slider.addEventListener("input", () => setPct(Math.round(Number(F.slider.value) * 10) / 10, "slider"));
  F.pct.addEventListener("input", () => setPct(numValue(F.pct), "input"));
  $$("[data-pct]").forEach((b) => b.addEventListener("click", () => setPct(Number(b.dataset.pct))));

  function riskInput() {
    // -> {amount, pct, empty}: the max loss in rupees and as % of capital
    const cap = capitalValue();
    if (S.riskUnit === "amount") {
      const m = Money.parse(F.risk.value);
      const a = m.ok ? m.value : NaN;
      return { empty: !!m.empty, bad: !m.empty && !m.ok ? m.error : null, unit: m.unit || null, amount: a,
        pct: ok(a) && ok(cap) && cap > 0 ? a / cap * 100 : NaN };
    }
    const p = numValue(F.risk);
    return { empty: F.risk.value.trim() === "", pct: p, amount: ok(p) && ok(cap) ? cap * p / 100 : NaN };
  }
  function setRiskUnit(unit, convert) {
    const before = riskInput();
    S.riskUnit = unit;
    $$("[data-unit]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.unit === unit)));
    $("#risk-prefix").hidden = unit !== "amount";
    $("#risk-suffix").hidden = unit !== "pct";
    F.risk.setAttribute("inputmode", "decimal");
    if (convert && !before.empty) {
      if (unit === "amount" && ok(before.amount)) F.risk.value = nf(0).format(Math.round(before.amount));
      else if (unit === "pct" && ok(before.pct)) F.risk.value = trimNum(before.pct, 2).replace(/,/g, "");
    }
    clearFieldError("risk");
    updateRiskHint();
  }
  $$("[data-unit]").forEach((b) => b.addEventListener("click", () => { if (b.dataset.unit !== S.riskUnit) setRiskUnit(b.dataset.unit, true); }));
  $$("[data-riskpct]").forEach((b) => b.addEventListener("click", () => {
    const p = Number(b.dataset.riskpct), cap = capitalValue();
    if (S.riskUnit === "amount") F.risk.value = ok(cap) ? nf(0).format(Math.round(cap * p / 100)) : "";
    else F.risk.value = String(p);
    clearFieldError("risk");
    updateRiskHint();
  }));
  function updateRiskHint() {
    const cap = capitalValue();
    const r = riskInput();
    const hint = $("#risk-hint");
    const warn = $("#risk-warn");
    hint.classList.remove("is-warn");
    warn.hidden = true;
    F.risk.placeholder = S.riskUnit === "amount" ? (ok(cap) ? nf(0).format(Math.round(cap / 100)) : "1,000") : "1";
    if (r.empty) {
      hint.textContent = "Empty means 1% of capital" + (ok(cap) && cap > 0 ? " (" + inr(cap / 100, 0) + ")" : "") + ". The stop comes from the chart; the quantity is sized so a stop-out costs at most this, charges included.";
    } else if (r.bad) {
      hint.textContent = "Type the rupees you can lose, like 30000, 2500.50, 30k or 2.5 lakh.";
    } else if (ok(r.amount) && ok(r.pct)) {
      const share = trimNum(r.pct, 2) + "% of your capital.";
      const tail = S.riskUnit !== "amount" ? "That is " + inr(r.amount, 0) + " at most."
        : r.unit ? inr(r.amount, r.amount % 1 ? 2 : 0) + ", that is " + share : "That is " + share;
      hint.textContent = tail + " The stop comes from the chart; a stop-out costs at most this, charges included.";
      if (r.pct > 10 && r.pct <= 100) {
        // DESIGN section 1: a budget above 10% of capital is allowed but warned about
        warn.hidden = false;
        warn.replaceChildren(icon("alert"), h("span", null, h("b", { text: "High risk: " + trimNum(r.pct, 1) + "% of capital. " }),
          "Allowed, but " + inr(r.amount, 0) + " is a lot to lose on one trade; many traders risk 1-2%."));
      }
    } else {
      hint.textContent = "The most you can lose on this trade if the stop is hit.";
    }
    $$("[data-riskpct]").forEach((b) => b.setAttribute("aria-pressed", String(!r.empty && ok(r.pct) && Math.abs(r.pct - Number(b.dataset.riskpct)) < 0.005)));
  }
  function universeLabel(v) {
    return { nifty50: "NIFTY 50", nifty100: "NIFTY 100", nifty200: "NIFTY 200", nifty500: "NIFTY 500", all: "All NSE EQ", custom: "Custom list" }[v] || v;
  }
  function updateAdvancedSummary() {
    let u = universeLabel(F.universe.value);
    if (F.universe.value === "custom") {
      const n = F.symbols.value.split(/[\s,;]+/).filter(Boolean).length;
      u = n ? "Custom · " + plural(n, "symbol") : "Custom list";
    }
    $("#advanced-summary").textContent = u + (F.smc && F.smc.checked ? " · bullish SMC only" : "");
  }
  F.risk.addEventListener("input", () => {
    if (S.riskUnit === "amount") groupDigits(F.risk);
    clearFieldError("risk");
    updateRiskHint();
  });
  F.risk.addEventListener("change", () => { if (S.riskUnit === "amount") { settleMoney(F.risk, "risk"); updateRiskHint(); } });
  F.universe.addEventListener("change", () => {
    $("#field-symbols").hidden = F.universe.value !== "custom";
    clearFieldError("universe");
    updateAdvancedSummary();
  });
  F.symbols.addEventListener("input", () => { clearFieldError("symbols"); updateAdvancedSummary(); });
  if (F.smc) F.smc.addEventListener("change", updateAdvancedSummary);

  function updatePeriodHint() {
    const v = ($("input[name=period]:checked") || {}).value;
    $("#custom-period").hidden = v !== "custom";
    const hint = $("#period-hint");
    const st = S.status;
    if (v === "intraday") {
      const fb = (st && st.flat_by) || "15:15";
      let txt = "Intraday (MIS): entries 09:30 to 14:30, everything flat by " + fb + ".";
      if (st && (st.state !== "open" || !st.in_entry_window)) {
        if (st.state === "pre_open" || (st.state === "open" && !st.in_entry_window && Date.parse(st.now) < Date.parse(st.date + "T09:30:00+05:30"))) {
          txt += " You get today's plan; levels confirm after 09:30.";
        } else if (st.next_session_date) {
          txt += " NSE is closed now, so you get a plan for " + dayLabel(st.next_session_date) + ".";
        }
      }
      hint.textContent = txt;
    } else if (v === "custom") {
      const n = parseInt(F.sessions.value, 10);
      hint.textContent = "Swing trade, delivery (CNC): " + (isFinite(n) && n > 0 ? plural(n, "trading session") : "pick 1 to 126 sessions") + ".";
    } else if (v) {
      hint.textContent = "Swing trade, delivery (CNC): " + PERIOD_SESSIONS[v] + " trading sessions, about " + PERIOD_WORDS[v] + ".";
    }
  }
  $$("input[name=period]").forEach((r) => r.addEventListener("change", () => {
    clearFieldError("period");
    updatePeriodHint();
    updateSide(true);
    if (r.value === "custom" && r.checked) F.sessions.focus();
  }));
  F.sessions.addEventListener("input", () => { clearFieldError("period"); updatePeriodHint(); });

  // ------------------------------------------------------------------ side: Long (default) / Short / Both (docs/design/shorts-zones.md)
  // NSE cash shares can be sold short only for the day (MIS): Short needs the intraday period; Both with a swing
  // period runs long trades only (the engine warns). Never swing shorts, never leverage.
  const SWING_SHORT_TIP = "Shorts are intraday only: NSE cash shares can be sold short only for the day (MIS) and bought back before the close. No swing shorts, no F&O, no leverage.";
  function sideValue() { const r = $("input[name=side]:checked"); return r ? r.value : "long"; }
  function flatByText() { return (S.status && S.status.flat_by) || "15:15"; }
  function flatSpan() { return h("span", { class: "js-flat", text: flatByText() }); }
  function updateSide(fromPeriod) {
    const intraday = periodValue() === "intraday";
    const shortIn = $("input[name=side][value=short]");
    let switched = false;
    if (shortIn) {
      if (!intraday && shortIn.checked) {
        const lg = $("input[name=side][value=long]");
        if (lg) lg.checked = true;
        switched = true;
      }
      shortIn.disabled = !intraday;
      const seg = $("#seg-short");
      if (seg) {
        seg.title = intraday ? "Sell first, buy back (cover) lower, the same day (MIS)" : SWING_SHORT_TIP;
        seg.classList.toggle("is-disabled", !intraday);
      }
    }
    const side = sideValue();
    const fb = flatByText();
    const hint = $("#side-hint");
    hint.classList.toggle("is-warn", switched);
    if (switched) hint.textContent = "Switched to Long. " + SWING_SHORT_TIP;
    else if (side === "short") hint.textContent = "Short (MIS, intraday only): sell first, buy back (cover) lower by " + fb + " IST the same day.";
    else if (side === "both") hint.textContent = intraday ? "Both: long and intraday short setups, ranked together by the same rule; each card says its side."
      : "Both with a swing period runs long trades only: shorts are intraday only (MIS). No swing shorts, no leverage.";
    else hint.textContent = "Long: buy first, sell higher. The default." + (intraday ? "" : " Short needs the intraday period: shorts are intraday only (MIS).");
    if (switched && fromPeriod) announce("Side switched to Long: shorts are intraday only.");
    const note = $("#side-note");
    note.hidden = side !== "short";
    if (side === "short") {
      note.replaceChildren(icon("alert"), h("span", null, h("b", { text: "A short: " }), "the % is the target ", h("b", { text: "fall" }),
        ". The plan is bought back (squared off) by ", flatSpan(), " IST the same day. A short sale that is not covered goes to NSE's auction with a penalty, and your broker squares off MIS on its own."));
    }
    // the % label follows the side
    const word = side === "short" ? "Target fall" : side === "both" ? "Target move" : "Target rise";
    $("#pct-label").textContent = word;
    F.slider.setAttribute("aria-label", word + " in percent");
    $("#pct-hint").textContent = side === "short" ? "The price fall you want: a short gains when the price falls." : side === "both" ? "The move you want: up for a long, down for a short." : "The price rise you want from the stock.";
    // the form's footer line says what this search will plan
    const fnote = $("#form-note");
    if (fnote) {
      if (side === "short") fnote.replaceChildren("Intraday short (MIS) · bought back by ", flatSpan(), " IST · no leverage");
      else if (side === "both" && intraday) fnote.replaceChildren("Long and intraday shorts (MIS) · flat by ", flatSpan(), " IST · no leverage");
      else if (side === "both") fnote.replaceChildren("Long only for a swing (no swing shorts) · delivery (CNC) · no leverage");
      else fnote.replaceChildren("Long (buy first) · no leverage · intraday flat by ", flatSpan(), " IST");
    }
    const kick = $("#empty-side");
    if (kick) kick.textContent = sideKicker();
  }
  function sideKicker() {
    const side = sideValue();
    return side === "short" ? "Intraday short (MIS) · no leverage" : side === "both" ? "Long + intraday shorts · no leverage" : "Long by default · no leverage";
  }
  $$("input[name=side]").forEach((r) => r.addEventListener("change", () => { clearFieldError("side"); updateSide(false); }));

  function clearFieldError(name) {
    const err = $("#" + name + "-error");
    if (err) err.textContent = "";
    const field = $("#field-" + name);
    if (field) field.classList.remove("is-invalid");
    const input = { capital: F.capital, pct: F.pct, risk: F.risk, symbols: F.symbols, universe: F.universe, period: F.sessions, side: $("input[name=side]:checked") }[name];
    if (input) input.removeAttribute("aria-invalid");
  }
  function clearErrors() {
    ["capital", "pct", "period", "risk", "universe", "symbols", "side"].forEach(clearFieldError);
    $("#form-error").textContent = "";
  }
  function setFieldError(name, msg) {
    const err = $("#" + name + "-error");
    if (!err) { $("#form-error").textContent = msg; return null; }
    err.textContent = msg;
    const field = $("#field-" + name);
    if (field) field.classList.add("is-invalid");
    const input = { capital: F.capital, pct: F.pct, risk: F.risk, symbols: F.symbols, universe: F.universe, period: F.sessions, side: $("input[name=side]:checked") }[name];
    if (input) input.setAttribute("aria-invalid", "true");
    if (name === "symbols" || name === "universe") $("#advanced").open = true;
    if (name === "symbols") $("#field-symbols").hidden = false;
    return input || err;
  }
  function validate() {
    const errors = [];
    const capital = capitalValue();
    const capText = Money.parse(F.capital.value);
    if (!capText.empty && !capText.ok) errors.push(["capital", capText.error]);
    else if (!ok(capital) || capital <= 0) errors.push(["capital", "Enter your capital in rupees, more than ₹0."]);
    else if (capital > 1e11) errors.push(["capital", "Capital above ₹10,000 crore is not supported."]);
    const pct = numValue(F.pct);
    if (!ok(pct) || pct <= 0 || pct > 50) errors.push(["pct", "Target move must be more than 0% and at most 50%."]);
    const period = periodValue();
    if (period === "custom") errors.push(["period", "Enter the number of sessions (1 to 126)."]);
    else if (/^\d+d$/.test(period) && !PERIOD_SESSIONS[period]) {
      const n = parseInt(period, 10);
      if (n < 1 || n > 126) errors.push(["period", "Custom periods are 1 to 126 trading sessions."]);
    }
    const rk = riskInput();
    let riskAmount = null, riskPct = null;
    if (!rk.empty) {
      if (S.riskUnit === "amount") {
        if (rk.bad) errors.push(["risk", rk.bad]);
        else if (!ok(rk.amount) || rk.amount <= 0) errors.push(["risk", "Enter the most you can lose in rupees, more than ₹0."]);
        else if (ok(capital) && rk.amount > capital) errors.push(["risk", "Max loss cannot be more than your capital (" + inr(capital, 0) + ")."]);
        else riskAmount = rk.amount;
      } else if (!ok(rk.pct) || rk.pct <= 0 || rk.pct > 100) {
        errors.push(["risk", "Max loss must be more than 0% and at most 100% of capital."]);
      } else {
        riskPct = rk.pct;
      }
    }
    const universe = F.universe.value;
    let symbols = null;
    if (universe === "custom") {
      const items = F.symbols.value.split(/[\s,;]+/).map((s) => s.trim().toUpperCase()).filter(Boolean);
      const bad = [];
      symbols = [];
      items.forEach((s) => {
        const sym = /\.NS$/.test(s) ? s : (s.indexOf(".") >= 0 ? null : s + ".NS");
        if (!sym || !SYMBOL_RE.test(sym)) bad.push(s);
        else if (symbols.indexOf(sym) < 0) symbols.push(sym);
      });
      if (!items.length) errors.push(["symbols", "Add at least one NSE symbol, like RELIANCE.NS."]);
      else if (bad.length) errors.push(["symbols", "Not NSE symbols: " + bad.slice(0, 4).join(", ") + ". Use the .NS form, like M&M.NS."]);
      else if (symbols.length > 200) errors.push(["symbols", "At most 200 symbols at a time."]);
    }
    // DESIGN 10.7: a preference, not an edge (the engine's ranking weights do not change)
    const smcFilter = !!(F.smc && F.smc.checked);
    // shorts are intraday only (the server answers 400 field "side" too)
    const side = sideValue();
    if (side === "short" && period !== "intraday") errors.push(["side", SWING_SHORT_TIP + " Choose Intraday, or Long for a swing trade."]);
    return { errors, body: { capital, pct, period, risk_amount: riskAmount, risk_pct: riskPct, universe, symbols, smc_filter: smcFilter, side } };
  }

  F.form.addEventListener("submit", (e) => { e.preventDefault(); runSearch(); });

  function setBusy(b) {
    S.busy = b;
    F.submit.setAttribute("aria-busy", String(b));
    $(".btn-primary__label", F.submit).textContent = b ? "Scanning…" : "Find the best stock";
  }

  async function runSearch() {
    if (S.busy) return;
    clearErrors();
    const v = validate();
    if (v.errors.length) {
      let first = null;
      v.errors.forEach(([f, m]) => { const el = setFieldError(f, m); first = first || el; });
      if (first && first.focus) first.focus();
      announce("Please fix: " + v.errors.map((e) => e[1]).join(" "));
      return;
    }
    setBusy(true);
    S.result = null;
    renderProgress();
    try {
      const { res, data } = await getJSON(apiUrl("/api/pick"), {
        method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(v.body),
      });
      if (!res.ok) {
        setBusy(false);
        const msg = (data && data.error) || "The server answered HTTP " + res.status + ".";
        const fieldName = data && data.field ? ({ risk_amount: "risk", risk_pct: "risk" }[data.field] || data.field) : null;
        if (res.status === 400 && fieldName && $("#" + fieldName + "-error")) {
          const el = setFieldError(fieldName, msg);
          renderEmpty();
          if (el && el.focus) el.focus();
          return;
        }
        renderError(res.status === 503 ? "The engine is not available yet" : "The search could not start", msg, res.status);
        return;
      }
      if (data && (data.state === "done" || data.state === "error")) {
        // hosted copy (Vercel): the search ran inside this request and the answer already holds the result
        setBusy(false);
        if (data.state === "done") showResult(data.result);
        else renderError("The search failed", data.error || "Unknown error", 500);
        return;
      }
      S.job = data.job_id;
      pollJob();
    } catch (err) {
      setBusy(false);
      renderError("Cannot reach the server", "Is the server still running? Locally: python3 app/server.py (" + (err.message || err) + ")", 0);
    }
  }

  async function pollJob() {
    const id = S.job;
    try {
      const { res, data } = await getJSON("/api/job/" + encodeURIComponent(id));
      if (id !== S.job) return;
      if (!res.ok || !data) {
        setBusy(false);
        renderError("The search was lost", (data && data.error) || "HTTP " + res.status, res.status);
        return;
      }
      updateProgress(data.progress || {});
      if (data.state === "done") {
        setBusy(false);
        showResult(data.result);
      } else if (data.state === "error") {
        setBusy(false);
        renderError("The search failed", data.error || "Unknown error", 500);
      } else {
        S.poll = window.setTimeout(pollJob, 350);
      }
    } catch (err) {
      setBusy(false);
      renderError("Cannot reach the local server", String(err.message || err), 0);
    }
  }

  // ------------------------------------------------------------------ views
  const view = $("#view");
  function setView() {
    destroyChart();
    view.replaceChildren.apply(view, Array.from(arguments).flat(Infinity).filter(Boolean));
  }
  function destroyChart() {
    if (S.chart) { try { S.chart.remove(); } catch (e) { /* already gone */ } }
    S.chart = null;
  }

  function stageIndex(name) {
    const n = String(name || "").toLowerCase();
    if (/univ|list|symbol|queue/.test(n)) return 0;
    if (/price|data|fetch|bar|download|quote/.test(n)) return 1;
    if (/setup|scan|detect|signal|filter/.test(n)) return 2;
    if (/sim|monte|analog|prob|history/.test(n)) return 3;
    if (/rank|sort|final|done|plan/.test(n)) return 4;
    return -1;
  }

  function renderProgress() {
    S.started = Date.now();
    S.stageIdx = -1;
    const stages = h("ol", { class: "stages" }, STAGES.map((s, i) => h("li", { class: "stage", "data-s": i === 0 ? "active" : "todo", id: "stage-" + i },
      h("span", { class: "stage__bar" }, h("i")),
      h("span", { class: "stage__name" }, h("span", { class: "stage__ico" }), s))));
    const card = h("section", { class: "card progress", "aria-labelledby": "progress-title", "aria-busy": "true" },
      h("div", { class: "progress__head" },
        h("h2", { class: "progress__title", id: "progress-title" }, h("span", { class: "loader", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")), "Scanning the market"),
        h("span", { class: "progress__elapsed", id: "progress-elapsed", text: "0.0 s" })),
      stages,
      h("p", { class: "progress__msg", id: "progress-msg", text: "Starting…" }),
      h("p", { class: "progress__note", id: "progress-note", text: scanNote() }),
      h("div", { class: "ghost-rows", "aria-hidden": "true" }, h("i"), h("i"), h("i")));
    setView(card);
    announce("Search started.");
  }
  function scanNote() {
    const u = F.universe.value === "custom" ? "your list" : universeLabel(F.universe.value);
    const intraday = periodValue() === "intraday";
    return "The first scan of the day downloads " + (intraday ? "daily and 5-minute bars" : "2 years of daily bars") + " for every stock in " + u +
      ": about a minute for NIFTY 200 (longer for NIFTY 500). Later scans reuse them and take a few seconds.";
  }
  function updateProgress(p) {
    const idx = stageIndex(p.stage);
    const card = $(".progress");
    if (!card) return;
    if (idx >= 0) {
      STAGES.forEach((_, i) => {
        const li = $("#stage-" + i);
        if (!li) return;
        const state = i < idx ? "done" : i === idx ? "active" : "todo";
        if (li.dataset.s !== state) {
          li.dataset.s = state;
          const ico = $(".stage__ico", li);
          ico.replaceChildren(state === "done" ? icon("check") : "");
        }
        const bar = $(".stage__bar i", li);
        // a one-step stage ("Ranking · 0 of 1" while NSE events are checked) has no real fraction: stripe it
        const unknown = i === idx && (!p.total || p.total <= 1);
        li.classList.toggle("is-indeterminate", unknown);
        if (i === idx) bar.style.width = unknown ? "100%" : Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%";
        else bar.style.width = i < idx ? "100%" : "0%";
      });
      if (idx !== S.stageIdx) {
        S.stageIdx = idx;
        announce("Step " + (idx + 1) + " of 5: " + STAGES[idx] + ".");
      }
    }
    const msg = $("#progress-msg");
    const count = p.total > 1 ? " · " + nf(0).format(p.done) + " of " + nf(0).format(p.total) : "";
    msg.replaceChildren(h("b", { text: p.stage || "Working" }), (p.message ? " — " + p.message : "") + count);
    $("#progress-elapsed").textContent = ((Date.now() - S.started) / 1000).toFixed(1) + " s";
  }

  function renderError(title, text, status) {
    const actions = h("div", { class: "state__actions" },
      h("button", { class: "btn", type: "button", onclick: () => runSearch() }, icon("retry"), "Try again"));
    const extra = status === 503 ? h("p", { class: "state__text" }, "To explore the interface with sample data, start the server with ",
      h("code", { text: "python3 app/server.py --mock" }), ".") : null;
    setView(h("section", { class: "card state", role: "alert" },
      h("div", { class: "state__icon state__icon--error" }, icon("x")),
      h("h2", { class: "state__title", text: title }),
      h("p", { class: "state__text", text: text }), extra, actions));
    announce(title + ". " + text);
  }

  async function renderEmpty() {
    const st = S.status;
    const banner = st && st.state === "holiday" ? h("div", { class: "banner banner--warn" }, icon("calendar"),
      h("div", null, h("strong", { text: "NSE is closed today" + (st.holiday_name ? " for " + st.holiday_name : "") + ". " }),
        "Swing plans start " + dayLabel(st.next_session_date) + "; intraday gives a plan for that session.")) :
      st && st.state === "weekend" ? h("div", { class: "banner banner--info" }, icon("calendar"),
        h("div", null, h("strong", { text: "Weekend. " }), "The next session is " + dayLabel(st.next_session_date) + "; intraday gives a plan for it.")) : null;
    const cal = h("div", { class: "cal", id: "cal" }, h("span", { class: "eyebrow", text: "Upcoming NSE holidays" }), h("ul", null, h("li", null, h("span", { class: "muted", text: "Loading…" }))));
    const card = h("section", { class: "card empty", "aria-labelledby": "empty-title" },
      h("div", null,
        h("div", { class: "empty__kicker" }, h("span", { class: "badge badge--accent" }, icon("candles"), "NSE · intraday and swing"),
          h("span", { class: "badge", id: "empty-side", text: sideKicker() })),
        h("h2", { class: "empty__title", id: "empty-title" }, h("em", { text: "One stock" }), ", with the entry, the stop, the target and how long it usually takes."),
        h("p", { class: "empty__lede", text: "Set your capital, the move you want and the time you can hold. The finder scans a NIFTY universe, reads every chart, simulates thousands of paths from each stock's own history and ranks the setups by the chance the target comes before the stop. It recommends a trade only when its expected value is positive and its reward is at least its risk; otherwise it says so and shows the closest candidates." }),
        h("ol", { class: "steps" },
          h("li", null, h("span", null, h("b", { text: "Scan. " }), "Liquid NSE stocks with fresh data, the market regime from NIFTY 50.")),
          h("li", null, h("span", null, h("b", { text: "Read the chart. " }), "Breakouts, pullbacks, flags and squeezes on daily bars; opening-range and VWAP setups intraday.")),
          h("li", null, h("span", null, h("b", { text: "Simulate. " }), "3,000 paths plus every past time the setup fired, then size the trade to your risk, net of Indian charges.")))),
      h("div", { class: "sample", "aria-label": "What a result shows" },
        h("div", { class: "mini-chart", id: "mini-chart", hidden: true },
          h("div", { class: "mini-chart__head" }, h("span", { class: "mini-chart__title" }, "NIFTY 50", h("span", { text: "daily" })),
            h("span", { class: "mini-chart__val", id: "mini-chart-val" })),
          h("div", { id: "mini-chart-svg" }),
          h("span", { class: "mini-chart__foot", id: "mini-chart-foot" })),
        h("span", { class: "eyebrow", text: "Every result shows" }),
        h("div", { class: "sample__levels" },
          h("div", { style: { "--key": "var(--entry-line)" } }, h("div", { class: "k", text: "Entry" }), h("div", { class: "v", text: "Buy above" })),
          h("div", { style: { "--key": "var(--critical)" } }, h("div", { class: "k", text: "Stop" }), h("div", { class: "v", text: "Exit if hit" })),
          h("div", { style: { "--key": "var(--good)" } }, h("div", { class: "k", text: "Target" }), h("div", { class: "v", text: "Your %" }))),
        h("p", { class: "soft", style: { "font-size": "13px", "line-height": "1.5" }, text: "Plus the typical time to the target with a calendar date, the odds of target first, stop first or neither, your position size and rupee outcome after charges, and whether your % is realistic." }),
        cal));
    setView(banner, card);
    if (S.ticker) drawMiniChart();
    loadHolidays();
  }

  let holidaysReq = 0;
  async function loadHolidays() {
    const req = ++holidaysReq;            // only the latest render writes the list
    const now = new Date(nowMs());
    const ist = parts(now, { year: "numeric", month: "2-digit", day: "2-digit" });
    const year = Number(ist.year);
    const today = (S.status && S.status.date) || ist.year + "-" + ist.month + "-" + ist.day;
    const rows = [];
    let known = true;
    for (const y of [year, year + 1]) {
      try {
        const { res, data } = await getJSON("/api/holidays?year=" + y);
        if (!res.ok || !data) continue;
        if (!data.known) known = false;
        (data.holidays || []).forEach((x) => { if (x.date >= today && !/sat|sun/i.test(x.weekday || "")) rows.push(x); });
      } catch (e) { /* ignore */ }
      if (rows.length >= 4) break;
    }
    const ul = $("#cal ul");
    if (!ul || req !== holidaysReq) return;
    const items = rows.slice(0, 4).map((x) => h("li", null, h("span", { text: (x.date === today ? "Today · " : "") + dayLabel(x.date) }), h("span", { text: x.name })));
    if (!items.length) items.push(h("li", null, h("span", { class: "muted", text: known ? "No more holidays listed." : "NSE has not published next year's list yet." })));
    ul.replaceChildren.apply(ul, items);
  }

  // ------------------------------------------------------------------ side and zones of a pick (docs/design/shorts-zones.md)
  // A short is sold first and bought back (covered) lower: its target is BELOW the entry and its stop ABOVE. Green stays
  // the trade's gain and red its loss, always next to words. Zones are guidance for placing the orders: they never
  // change the odds, the size or the ranking.
  function sideOf(p) {
    const s = p && (p.side || (p.orders || {}).side || (p.setup || {}).side || (p.plan_meta || {}).side);
    return s === "short" ? "short" : "long";
  }
  function isShort(p) { return sideOf(p) === "short"; }
  function anyShort(picks) { return (picks || []).some(isShort); }
  function mixedSides(picks) { return anyShort(picks) && (picks || []).some((p) => !isShort(p)); }
  function rangeTxt(lo, hi) { return !ok(lo) ? "—" : !ok(hi) || lo === hi ? inr(lo) : inr(lo) + "–" + inr(hi); }
  function zonesOf(p) { const z = p && p.zones; return z && typeof z === "object" ? z : null; }
  function zoneStatusOf(p) { const lc = liveOf(p); const z = lc && lc.zone_status; return z && z.status ? z : null; }
  const ZONE_TONES = { in_zone: "good", wait: "neutral", missed: "bad", past_stop: "bad", no_price: "muted" };
  function zoneChip(zs, cls) {
    if (!zs) return null;
    const tone = ["good", "neutral", "bad", "muted"].indexOf(zs.tone) >= 0 ? zs.tone : (ZONE_TONES[zs.status] || "muted");
    return h("span", { class: "zone-chip live-badge live-badge--" + tone + (cls ? " " + cls : ""), title: (zs.text || "") + " Where the price is against the entry zone; it never changes the odds." },
      h("span", { class: "zone-chip__k", text: "Zone" }), zs.label || String(zs.status).replace("_", " "));
  }
  function sideChip(p, r) {
    const tx = p.texts || {};
    if (isShort(p)) {
      return h("span", { class: "side-chip side-chip--short", title: (tx.side_label || "Short (sell first, buy back later)") + ": " + (tx.direction || "profits if the price FALLS") + ". Intraday (MIS) only; bought back by the session's flat-by. No leverage." },
        icon("down"), "SHORT · intraday (MIS)");
    }
    const asked = (r && r.inputs && r.inputs.side) || "long";
    if (asked === "long" && !anyShort(S.picks)) return null;
    return h("span", { class: "side-chip side-chip--long", title: (tx.side_label || "Long (buy first, sell later)") + ": " + (tx.direction || "profits if the price RISES") + "." }, icon("up"), "LONG · buy first");
  }
  // the short-sale rules the engine attaches to every short (square-off and auction, upper circuit, ASM / GSM / BE)
  const SHORT_RULE_RE = /square[ds]? off|auction|upper.circuit|ASM|GSM/i;
  function shortRules(p) {
    if (!isShort(p)) return [];
    return (p.warnings || []).filter((w) => SHORT_RULE_RE.test(String(w)));
  }
  function shortRulesBlock(p) {
    const rules = shortRules(p);
    if (!rules.length) return null;
    return h("section", { class: "short-rules", role: "note", "aria-label": "Short-sale rules" },
      h("div", { class: "short-rules__head" }, icon("alert"), h("span", { class: "eyebrow", text: "Short-sale rules · read before you sell" })),
      h("ul", null, rules.map((w) => h("li", { text: w }))));
  }

  // ------------------------------------------------------------------ result
  // the one rule for a recommendation (the engine's ranking, DESIGN 5): a positive expected value after charges and a
  // reward at least as large as the risk. The engine marks each pick ("eligible", "ineligible_reason");
  // for an older result without those keys the same rule is applied here.
  function minRR(r) { const v = r && r.inputs && r.inputs.min_rr; return ok(v) && v > 0 ? v : 1; }
  // "Not eligible for the best pick: reward:risk 0.59 is below the 1.0 minimum." -> "reward:risk 0.59 is below the 1.0 minimum"
  function cleanReason(t) { return String(t || "").trim().replace(/^not (eligible|recommended)[^:]*:\s*/i, "").replace(/[.\s]+$/, ""); }
  function eligibility(p, r) {
    if (!p) return { eligible: false, reason: null };
    if (p.eligible === true) return { eligible: true, reason: null };
    if (p.eligible === false) return { eligible: false, reason: cleanReason(p.ineligible_reason) || derivedReason(p, r) };
    if (r && r.best === p) return { eligible: true, reason: null };
    const sc = p.scores || {};
    const ev = evNet(sc);
    const bad = (ok(ev) && ev <= 0) || (ok(p.reward_risk) && p.reward_risk < minRR(r)) || !(r && r.best);
    return bad ? { eligible: false, reason: derivedReason(p, r) } : { eligible: true, reason: null };
  }
  // average outcome in R after charges (the engine's ev_r_net); older results only carry ev_r
  function evNet(sc) { return ok(sc.ev_r_net) ? sc.ev_r_net : sc.ev_r; }
  function derivedReason(p, r) {
    const sc = p.scores || {}, out = [];
    const ev = evNet(sc);
    const need = minRR(r);
    if (ok(p.reward_risk) && p.reward_risk < need) out.push("reward:risk " + nf(2).format(p.reward_risk) + " is below the " + trimNum(need, 2) + " minimum");
    if (ok(ev) && ev <= 0) out.push("the average simulated outcome" + (ok(sc.ev_r_net) ? " after charges" : "") + " is " + (ev < 0 ? "−" : "") + nf(2).format(Math.abs(ev)) + " R, not positive");
    const ph = ok(sc.p_hit) ? sc.p_hit : p.probability && p.probability.target_first;
    if (ok(ph) && ph < 0.10) out.push("the chance of the target first is under 10% (" + nf(1).format(ph * 100) + "%)");
    return out.join("; ") || "it does not meet the bar for a recommendation";
  }
  function upFirst(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  function istTime(iso) { const t = timeLabel(iso); return t ? t + " IST" : ""; }
  function istDayTime(iso) { return dayLabel(iso) + ", " + istTime(iso); }
  // the moment the entry idea expires (ms): an intraday ISO datetime as given, a swing date at its 15:30 close
  function validMs(p) {
    const v = p && p.entry && p.entry.valid_until;
    if (!v) return NaN;
    return String(v).length > 10 ? Date.parse(v) : Date.parse(v + "T15:30:00+05:30");
  }
  function istDate(ms) { const q = parts(new Date(ms), { year: "numeric", month: "2-digit", day: "2-digit" }); return q.year + "-" + q.month + "-" + q.day; }
  function validLabel(p, r) {
    const v = p.entry && p.entry.valid_until;
    if (!v) return "";
    if (String(v).length <= 10) return "until " + dayLabel(v);
    const hz = r.horizon || {};
    const sameDay = !hz.next_session_plan && istDate(Date.parse(v)) === istDate(nowMs());
    return "until " + (sameDay ? istTime(v) : istDayTime(v));
  }
  // "by about 10:25 IST" for a plan two days ahead needs its day
  function etaLabel(du, r) {
    const hz = r.horizon || {};
    const t = du && du.eta_label ? du.eta_label : "";
    if (t && du.unit === "minutes" && hz.next_session_plan && hz.session_date && !/\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b/.test(t)) {
      return t + " on " + dayLabel(hz.session_date);
    }
    return t;
  }

  function showResult(r) {
    if (!r || r.ok === false) {
      renderError("The engine returned no result", (r && (r.error || r.no_pick_reason)) || "Empty result.", 500);
      return;
    }
    S.result = r;
    S.picks = [r.best].concat(r.alternatives || []).filter(Boolean);
    S.focus = 0;
    S.interval = null;
    const d = r.data || {};
    const sc = r.scanned || {};
    setSource(d.providers_used || [], d.delayed !== false, (d.notes || []).join(" "));
    if (r.disclaimer) $("#disclaimer").textContent = r.disclaimer;

    if (!r.best && sc.universe > 0 && sc.with_data === 0) {
      // nothing came back from any provider: a data problem, not a verdict on the inputs
      S.focus = -1;
      setView(metaStrip(r), outageCard(r));
      announce("Market data unavailable. " + (d.notes || []).slice(0, 2).join(" "));
    } else if (!r.best) {
      S.focus = -1;
      const blocks = [metaStrip(r), resultBanners(r), liveBanner(r), noResultCard(r)];
      if (S.picks.length) blocks.push(altsCard(r, true));
      blocks.push(ideasCard(r));
      blocks.push(h("div", { id: "focus-slot", class: "focus-slot" }));
      setView(blocks);
      if (S.picks.length) focusPick(0, false);      // the closest candidate's full plan, marked not recommended
      announce("No stock is recommended. " + (r.no_pick_reason || ""));
    } else {
      const blocks = [metaStrip(r), resultBanners(r), liveBanner(r), h("div", { id: "focus-slot", class: "focus-slot" })];
      if (S.picks.length > 1) blocks.push(altsCard(r, false));
      blocks.push(ideasCard(r));
      setView(blocks);
      focusPick(0, false);
      const b = r.best;
      const pos = b.position || {};
      announce("Best pick " + b.symbol + (isShort(b) ? ", an intraday short sale" : "") + ". Entry " + inr(b.entry.price) + ", stop " + inr(b.stop.price) + ", target " + inr(b.target.price) +
        (pos.qty ? ", " + plural(pos.qty, "share") : "") + ", " + (b.duration && b.duration.label ? b.duration.label : "") + ".");
    }
    if (window.matchMedia("(max-width: 1100px)").matches) {
      $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (DEMO && qs.get("recheck") === "1" && !S.demoRechecked && S.picks.length) {
      S.demoRechecked = true;
      window.setTimeout(() => recheckFind(S.picks.slice(), $(".js-recheck-all")), 300);
    }
  }

  function metaStrip(r) {
    const sc = r.scanned || {};
    const inp = r.inputs || {};
    const items = [];
    const periodTxt = inp.period === "intraday" ? "intraday" : (PERIOD_WORDS[inp.period] || (r.horizon && r.horizon.label) || inp.period);
    items.push(h("span", null, h("b", { text: inr(inp.capital, 0) }), " · ", h("b", { text: trimNum(inp.target_pct) + "%" }), " · ", h("b", { text: periodTxt }),
      " · max loss ", h("b", { text: ok(inp.risk_amount) ? inr(inp.risk_amount, inp.risk_amount % 1 ? 2 : 0) : ok(inp.risk_pct) ? trimNum(inp.risk_pct) + "%" : ok(inp.risk_budget) ? inr(inp.risk_budget, 0) : "1%" }), " · ", h("b", { text: inp.symbols && inp.symbols.length ? plural(inp.symbols.length, "symbol") : universeLabel(inp.universe) }),
      " · side ", h("b", { text: sideWords(inp) })));
    const bySide = sc.by_side && typeof sc.by_side === "object" ? Object.keys(sc.by_side).filter((k) => ok(sc.by_side[k])) : [];
    items.push(h("span", null, "Scanned ", h("b", { text: nf(0).format(sc.universe || 0) }), " · with data ", h("b", { text: nf(0).format(sc.with_data || 0) }),
      " · setups ", h("b", { text: nf(0).format(sc.with_setup || 0) }), " · simulated ", h("b", { text: nf(0).format(sc.simulated || 0) }),
      bySide.length > 1 || (bySide.length === 1 && bySide[0] === "short") ? [" · sized ", bySide.map((k, i) => [i ? ", " : "", h("b", { text: nf(0).format(sc.by_side[k]) }), " " + k])] : null));
    items.push(h("span", null, "Generated ", h("b", { text: dayLabel(r.generated_at) + ", " + istTime(r.generated_at) })));
    if (r.data && r.data.as_of) {
      items.push(h("span", null, "Prices to ", h("b", { text: dayLabel(r.data.as_of) + " " + istTime(r.data.as_of) })));
    }
    if (r.regime) {
      items.push(h("span", { title: r.regime.note || "" }, (r.regime.index || "NIFTY 50") + " ", h("b", { text: r.regime.trend || "—" }), ok(r.regime.close) ? " at " + nf(2).format(r.regime.close) : ""));
    }
    const ls = liveSummary(r);
    if (ls) items.push(ls);
    if (S.picks.length) {
      const all = h("button", { class: "btn btn--ghost btn--sm js-recheck-all", type: "button", title: LIVE_NOTE }, icon("retry"), h("span", { text: S.picks.length > 1 ? "Re-check all" : "Re-check" }));
      all.addEventListener("click", () => recheckFind(S.picks.slice(), all));
      items.push(all);
    }
    if (S.status && S.status.mock) {
      items.push(h("span", { class: "badge badge--plan", title: "Fixed sample from app/mock; your inputs do not change it" }, "Sample result"));
    }
    // the form is out of view while reading a result (above it on phones, scrolled in its panel on desktop)
    items.push(h("button", { class: "btn btn--ghost btn--sm meta__edit", type: "button", onclick: () => editInputs() }, icon("retry"), "Change inputs"));
    items.push(h("p", { class: "live__err", role: "status", hidden: true }));
    return h("div", { class: "meta", role: "group", "aria-label": "About this result" }, items);
  }
  function sideWords(inp) {
    const asked = (inp && inp.side) || "long", used = (inp && inp.side_used) || asked;
    if (asked === "both" && used === "long") return "both → long only (shorts are intraday only)";
    return asked === "short" ? "short (intraday, MIS)" : asked === "both" ? "long + short" : "long";
  }
  function editInputs() {
    const panel = $(".panel");
    if (panel) { panel.scrollTop = 0; panel.scrollIntoView({ behavior: "smooth", block: "start" }); }
    window.setTimeout(() => { try { F.capital.focus({ preventScroll: true }); } catch (e) { F.capital.focus(); } }, 250);
  }

  function resultBanners(r) {
    const out = [];
    const notes = (r.data && r.data.notes) || [];
    if (r.warnings && r.warnings.length) {
      out.push(h("div", { class: "banner banner--warn banner--warnings", role: "note" }, icon("alert"), h("ul", null, r.warnings.map((w) => h("li", { text: w })))));
    }
    if (notes.length) {
      const more = notes.slice(1);
      out.push(h("div", { class: "banner banner--info banner--compact banner--notes", role: "note" }, icon("info"),
        more.length ? h("details", { class: "notes" }, h("summary", null, h("span", { text: notes[0] }), h("span", { class: "notes__more", text: " · " + more.length + " more data note" + (more.length > 1 ? "s" : "") })),
          h("ul", null, more.map((w) => h("li", { text: w })))) : h("span", { text: notes[0] })));
    }
    return out.length ? out : null;
  }

  function outageCard(r) {
    const d = r.data || {}, sc = r.scanned || {};
    const prov = (S.status && S.status.providers) || {};
    const provTxt = Object.keys(prov).filter((k) => k !== "error").map((k) => providerName(k) + ": " + String(prov[k]).replace("_", " ")).join(" · ");
    const notes = (d.notes || []).filter(Boolean);
    return h("section", { class: "card state state--error", role: "alert", "aria-labelledby": "outage-title" },
      h("div", { class: "state__icon state__icon--error" }, icon("x")),
      h("span", { class: "eyebrow", text: "Data problem" }),
      h("h2", { class: "state__title", id: "outage-title", text: "Market data unavailable" }),
      h("p", { class: "state__text", text: "None of the " + nf(0).format(sc.universe || 0) + " stocks returned price bars, so nothing could be scanned. This says nothing about your inputs: the data providers did not answer. Try again in a minute." }),
      notes.length ? h("div", { class: "state__notes" }, h("span", { class: "eyebrow", text: "What the providers said" }),
        h("ul", null, notes.slice(0, 8).map((n) => h("li", { text: n })))) : null,
      provTxt ? h("p", { class: "state__text state__text--small", text: "Provider status: " + provTxt + "." }) : null,
      h("div", { class: "state__actions" }, h("button", { class: "btn", type: "button", onclick: () => runSearch() }, icon("retry"), "Retry")));
  }

  const LONGER = { "2d": "1w", "1w": "2w", "2w": "1m", "1m": "3m" };
  let rerunTimer = 0;
  function cancelRerun() { if (rerunTimer) { window.clearInterval(rerunTimer); rerunTimer = 0; } }
  function choosePeriod(v) {
    const radio = $("input[name=period][value='" + v + "']");
    if (radio) { radio.checked = true; updatePeriodHint(); }
  }
  function noResultCard(r) {
    const inp = r.inputs || {}, hz = r.horizon || {}, sc = r.scanned || {};
    const alts = r.alternatives || [];
    const lead = alts[0];
    const intraday = r.mode === "intraday";
    const live = intraday && !hz.next_session_plan;
    const when = intraday ? (hz.next_session_plan ? "on " + dayLabel(hz.session_date) : "today")
      : "in " + (PERIOD_WORDS[inp.period] || hz.label || inp.period);
    // the engine's realistic % is the lead candidate's (its warning and no_pick_reason use the same number)
    const realistic = ok(r.realistic_target_pct) ? r.realistic_target_pct : lead && ok(lead.realistic_target_pct) ? lead.realistic_target_pct : null;
    const noSetup = !alts.length && sc.with_setup === 0;
    const title = noSetup ? (live ? "No intraday setup right now" : intraday ? "No intraday setup for " + dayLabel(hz.session_date) : "No setup " + when)
      : !alts.length ? "No stock to show"
      : (inp.side_used || inp.side) === "short" ? "No short sale is recommended for a −" + trimNum(inp.target_pct) + "% fall " + when
      : (inp.side_used || inp.side) === "both" ? "No stock is recommended for a " + trimNum(inp.target_pct) + "% move " + when
      : "No stock is recommended for +" + trimNum(inp.target_pct) + "% " + when;
    const actions = h("div", { class: "state__actions" });
    if (noSetup && live) {
      // setups appear bar by bar: re-run now, or in 5 minutes with a visible countdown
      const later = h("button", { class: "btn btn--accent", type: "button" }, icon("clock"), h("span", { text: "Search again in 5 min" }));
      later.addEventListener("click", () => {
        if (rerunTimer) { cancelRerun(); later.lastChild.textContent = "Search again in 5 min"; return; }
        let left = 300;
        later.lastChild.textContent = "Searching in 5:00 · cancel";
        rerunTimer = window.setInterval(() => {
          left -= 1;
          if (!document.body.contains(later)) { cancelRerun(); return; }
          if (left <= 0) { cancelRerun(); runSearch(); return; }
          later.lastChild.textContent = "Searching in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") + " · cancel";
        }, 1000);
      });
      actions.append(h("button", { class: "btn", type: "button", onclick: () => runSearch() }, icon("retry"), "Search again"), later);
    } else if (noSetup) {
      actions.append(h("button", { class: "btn", type: "button", onclick: () => runSearch() }, icon("retry"), "Search again"));
    }
    if (inp.smc_filter && F.smc) {
      // DESIGN 10.7: the filter is a preference; the plain ranking is one click away
      actions.append(h("button", { class: "btn", type: "button", onclick: () => { F.smc.checked = false; updateAdvancedSummary(); runSearch(); } },
        icon("retry"), "Search without the SMC filter"));
    }
    const stopPct = lead && lead.stop && ok(lead.stop.pct) ? Math.abs(lead.stop.pct) : null;
    const rrAtReal = ok(realistic) && stopPct ? realistic / stopPct : null;
    if (ok(realistic) && realistic > 0 && ok(inp.target_pct) && realistic < inp.target_pct && (!ok(rrAtReal) || rrAtReal >= minRR(r))) {
      actions.append(h("button", { class: "btn", type: "button", onclick: () => { setPct(Math.round(realistic * 10) / 10); runSearch(); } },
        icon("retry"), "Try " + trimNum(realistic, 1) + "% instead"));
    }
    if (!intraday && LONGER[inp.period]) {
      const nxt = LONGER[inp.period];
      actions.append(h("button", { class: "btn btn--ghost", type: "button", onclick: () => { choosePeriod(nxt); runSearch(); } }, "Try " + PERIOD_WORDS[nxt] + " instead"));
    } else if (intraday) {
      actions.append(h("button", { class: "btn btn--ghost", type: "button", onclick: () => { choosePeriod("2d"); runSearch(); } }, "Try a 2-day swing instead"));
    }
    const leadName = lead ? baseSym(lead.symbol) : null;
    const suggestion = typeof r.suggestion === "string" && r.suggestion ? r.suggestion
      : noSetup && live ? "Setups form bar by bar during the session; entries are open until 14:30 IST."
      : alts.length ? "The closest " + (alts.length === 1 ? "candidate is" : plural(alts.length, "candidate") + " are") + " below with " + (alts.length === 1 ? "its" : "their") + " full plan" + (alts.length === 1 ? "" : "s") + " for context, each marked not recommended. A pick needs a positive expected value, reward:risk of at least " + trimNum(minRR(r), 2) + " and at least a 10% chance of the target first, counting the odds the entry fills." : null;
    return h("section", { class: "card state", "aria-labelledby": "none-title" },
      h("div", { class: "state__icon state__icon--warn" }, icon("alert")),
      h("span", { class: "eyebrow", text: "No pick" }),
      h("h2", { class: "state__title", id: "none-title", text: title }),
      h("p", { class: "state__text", text: r.no_pick_reason || "No candidate met the target with reasonable odds." }),
      ok(realistic) && alts.length ? h("div", { class: "state__real" }, h("b", { text: "≈" + trimNum(realistic, 1) + "%" }),
        h("span", null, "is realistic " + when + " for the closest candidate" + (leadName ? ", " + leadName : "") + " (about even odds).")) : null,
      suggestion ? h("p", { class: "state__text state__text--small", text: suggestion }) : null,
      actions);
  }

  function focusPick(i, scroll) {
    S.focus = i;
    const p = S.picks[i];
    const slot = $("#focus-slot");
    if (!slot || !p) return;
    destroyChart();
    const r = S.result;
    const el = eligibility(p, r);
    const head = [];
    if (!r.best) {
      head.push(h("div", { class: "focus-bar focus-bar--warn" }, h("span", null, h("b", { text: "Closest candidate #" + p.rank + " of " + S.picks.length + "." }), " Shown for context, not as a trade to take."),
        h("button", { class: "btn btn--ghost", type: "button", onclick: () => { slot.replaceChildren(); S.focus = -1; markAlts(); } }, "Hide")));
    } else if (i > 0) {
      head.push(h("div", { class: "focus-bar" + (el.eligible ? "" : " focus-bar--warn") }, h("span", null, "Showing alternative #" + p.rank + " of " + S.picks.length + (el.eligible ? "." : ", not recommended.")),
        h("button", { class: "btn btn--ghost", type: "button", onclick: () => focusPick(0, true) }, "Back to the best pick")));
    }
    slot.replaceChildren.apply(slot, head.concat([heroCard(p, r), chartCard(p, r)]));
    markAlts();
    requestAnimationFrame(() => { fitSegLabels(); fitLadders(); });
    updateStale();
    const iv = S.interval || (p.chart && p.chart.interval) || (r.mode === "intraday" ? "5m" : "1d");
    loadChart(p, iv);
    if (scroll) {
      slot.scrollIntoView({ behavior: "smooth", block: "start" });
      const hd = $("#hero-sym-" + p.rank);
      if (hd) { try { hd.focus({ preventScroll: true }); } catch (e) { hd.focus(); } }
    }
  }
  function markAlts() {
    $$(".alt").forEach((b) => b.setAttribute("aria-current", String(Number(b.dataset.idx) === S.focus)));
  }

  // opts (the News tab reuses this card): idp = prefix for the heading id, onRecheck(p, btn) = the Re-check handler,
  // eyebrow = the card's label
  function heroCard(p, r, opts) {
    const o = opts || {};
    const idp = o.idp || "";
    const intraday = r.mode === "intraday";
    const hz = r.horizon || {};
    const isPlan = !!hz.next_session_plan;
    const el = eligibility(p, r);
    const inv = isInvalid(p);
    const eyebrow = o.eyebrow || (!r.best ? "Closest candidate" : p.rank === 1 && r.best === p ? "Best pick" : "Alternative #" + p.rank);
    const heroKind = (inv ? " hero--invalid" : "") + (!el.eligible ? " hero--closest" : r.best === p ? "" : " hero--alt");
    const fb = hz.flat_by || "15:15";
    const short = isShort(p);
    const tx = p.texts || {};
    const zn = zonesOf(p);
    const badges = h("div", { class: "hero__badges" },
      sideChip(p, r),
      p.setup ? h("span", { class: "badge", title: "Setup quality " + p.setup.score + "/100" }, p.setup.label) : null,
      h("span", { class: "badge" }, (p.position && p.position.product) === "MIS" || intraday ? "MIS · intraday" : "CNC · delivery"),
      h("span", { class: "badge" }, intraday ? (isPlan ? "Flat by " + fb + " IST on " + dayLabel(hz.session_date) : "Today · flat by " + fb + " IST") : (hz.label || "")));
    const lastSub = intraday && !isPlan ? "Last · " + istTime(p.last_time) : "Close · " + dayLabel(p.last_time);
    const head = h("div", { class: "hero__head" },
      h("div", { class: "hero__id" },
        h("div", { class: "hero__eyebrow" }, h("span", { class: "eyebrow" + (el.eligible && r.best === p ? " eyebrow--best" : ""), text: eyebrow }),
          inv ? h("span", { class: "badge badge--bad" }, icon("x"), "Invalidated today") : el.eligible ? null : h("span", { class: "badge badge--warn" }, icon("alert"), "Not recommended"),
          isPlan ? h("span", { class: "badge badge--plan" }, icon("calendar"), "Plan for " + dayLabel(hz.session_date) + " · confirms after 09:30 IST") : null),
        h("h2", { class: "hero__symbol", id: idp + "hero-sym-" + p.rank, tabindex: "-1" }, baseSym(p.symbol), h("span", { class: "suffix", text: ".NS" })),
        h("p", { class: "hero__name" }, p.name || "", p.industry ? h("span", { class: "dot", "aria-hidden": "true", text: "·" }) : null, p.industry || ""),
        badges, smcChips(p, r)),
      h("div", { class: "hero__last" }, h("div", { class: "hero__last-price num", text: inr(p.last_price) }), h("div", { class: "hero__last-sub", text: lastSub })));
    // a live-check invalidation is its own ribbon (the engine's ineligible_reason then repeats it)
    const lcv = liveOf(p);
    const invalid = inv ? h("div", { class: "invalid", role: "note" }, icon("x"),
      h("p", null, h("b", { text: "Invalidated by today's prices: " }), cleanReason(lcv.reason) + ". The plan cannot be taken as written now. Its chance below is the original plan's: the live check never changes it."),
      (lcv.reasons || []).length > 1 ? h("ul", null, lcv.reasons.slice(1).map((t) => h("li", { text: t }))) : null) : null;
    const notRec = el.eligible || (inv && /invalidat/i.test(el.reason || "")) ? null : h("div", { class: "notrec", role: "note" }, icon("alert"),
      h("p", null, h("b", { text: "Not recommended: " }), el.reason + ". The plan is shown so you can see how close it came, not as a trade to take."));

    const e = p.entry || {}, s = p.stop || {}, t = p.target || {}, du = p.duration || {};
    const entryKind = short ? (e.type === "limit" ? "Sell short at or above" : e.type === "market" ? "Sell short now" : "Sell short below")
      : e.type === "limit" ? "Buy at or below" : e.type === "market" ? "Buy now" : "Buy above";
    const valid = validLabel(p, r);
    const ez = zn && zn.entry_zone, tz = zn && zn.target_zone;
    const ezLine = ez && ok(ez.low) ? h("div", { class: "level__zone", title: ez.text || null },
      h("span", { class: "zkey zkey--entry", "aria-hidden": "true" }), h("span", null, (ez.label || (short ? "Sell zone" : "Buy zone")) + " ", h("b", { text: rangeTxt(ez.low, ez.high) }))) : null;
    const tzLine = tz && tz.kind === "zone" && ok(tz.low) ? h("div", { class: "level__zone", title: tz.text || null },
      h("span", { class: "zkey zkey--target", "aria-hidden": "true" }), h("span", null, (tz.label || "Target zone") + " ", h("b", { text: rangeTxt(tz.low, tz.high) }))) : null;
    const taSub = ok(t.ta_target) ? ["Chart ", h("b", { text: inr(t.ta_target) }), t.ta_basis ? " · " + t.ta_basis : ""] : null;
    const durValue = du.unit === "minutes" ? "~" + minutesLabel(du.median) : ok(du.median) ? "~" + plural(du.median, "session") : "—";
    const durRange = du.unit === "minutes" ? minutesLabel(du.p25) + " to " + minutesLabel(du.p75) : ok(du.p25) ? du.p25 + " to " + plural(du.p75, "session") : "";
    const levels = h("div", { class: "levels", role: "group", "aria-label": "Trade levels" },
      level("entry", short ? "Entry · sell short" : "Entry", inr(e.price), null, [h("b", { class: "js-entry-kind", text: entryKind }), valid ? " · " + valid : ""], false, false,
        { extra: ezLine, title: tx.entry || null }),
      short
        ? level("stop", "Stop · buy back", inr(s.price), s.pct, [h("b", { text: tx.stop || "Stop: buy back if price trades " + inr(s.price) }), s.basis ? " · " + s.basis : ""], false, String(s.basis || "").length > 50,
          { deltaText: pctTxt(s.pct) + " rise", deltaTone: "down", deltaTitle: "A rise to the stop is the short's loss" })
        : level("stop", "Stop loss", inr(s.price), s.pct, s.basis, false, String(s.basis || "").length > 70, { deltaTone: "down" }),
      short
        ? level("target", "Target · buy back", inr(t.price), t.pct, [h("b", { text: tx.target || "Buy back (cover) at the target " + inr(t.price) }), " · the price falls to it: the short's gain", taSub ? [" · "].concat(taSub) : ""], false, false,
          { deltaText: pctTxt(t.pct) + " fall", deltaTone: "up", deltaTitle: "The short's gain: it profits when the price falls to the target", extra: tzLine })
        : level("target", "Target", inr(t.price), t.pct, taSub || t.basis, false, false, { deltaTone: "up", extra: tzLine }),
      level("time", "Duration", durValue, null, [durRange ? durRange + " · " : "", h("b", { text: etaLabel(du, r) }),
        du.likely_within_period === false ? " · unlikely within the period" : ""], true));
    const stale = h("div", { class: "stale", role: "status", hidden: true });

    const planText = [e.instruction || entryKind + " " + inr(e.price)];
    const planSmall = short
      ? "Then ONE exit order: an SL buy at " + inr(s.price) + ", modified into the target buy at " + inr(t.price) + " (never a second buy order); buy back whatever is open by " + fb + " IST."
      : intraday
      ? "Then ONE exit order: an SL sell at " + inr(s.price) + ", modified into the target sell at " + inr(t.price) + " (never a second sell order); exit whatever is open by " + fb + " IST."
      : "Then ONE GTT OCO sell: stop " + inr(s.price) + ", target " + inr(t.price) + "; delivery (CNC), no leverage.";
    const copyBtn = h("button", { class: "btn btn--ghost", type: "button", "aria-label": "Copy the trade plan" }, icon("copy"), "Copy plan");
    copyBtn.addEventListener("click", () => copyPlan(p, r, copyBtn));
    const plan = h("div", { class: "plan" }, h("div", { class: "plan__icon" }, icon("order")),
      h("p", { class: "plan__text" }, planText, h("small", { text: planSmall })), copyBtn);

    const pb = positionBlock(p, r);
    const posBlock = h("section", { class: "block", "aria-label": "Position" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: short ? "Position · short sale" : "Position" }), h("span", { class: "muted", style: { "font-size": "12px" }, text: short ? "Whole shares · cash-backed · no leverage" : "Whole shares · no leverage" })),
      pb.sizeBy, pb.facts, pb.budget, h("p", { class: "sizing-note", text: pb.note }));
    const analysis = h("div", { class: "analysis" }, oddsBlock(p, r), posBlock);
    // the answer first: levels, then the one-line summary, the odds and the size; the plan after them
    const kids = [head, invalid, notRec, stale, liveBlock(p, r, o), levels, summaryLine(p, r), shortRulesBlock(p), analysis, p.exit_plan ? exitPlanBlock(p, r) : plan,
      ladderBlock(p), realismBlock(p, r), pickNewsBlock(p), whyBlock(p)];
    const card = h("article", { class: "card hero" + heroKind + (inv ? " is-invalid" : "") + (short ? " hero--short" : ""), "aria-labelledby": idp + "hero-sym-" + p.rank, "data-sym": p.symbol, "data-side": sideOf(p) }, kids);
    const vm = validMs(p);
    if (isFinite(vm)) card.dataset.validMs = String(vm);
    if (intraday && !isPlan && hz.session_date) card.dataset.flatMs = String(Date.parse(hz.session_date + "T" + fb + ":00+05:30"));
    if (intraday && !isPlan && r.generated_at) card.dataset.genMs = String(Date.parse(r.generated_at));
    return card;
  }

  // DESIGN 10.7: the pick's SMC reading as chips (bias, last event, zone). Descriptive only: SMC showed no edge
  const SMC_NOTE = "SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance (see docs/research/smc-spec.md).";
  function smcTone(b) { return b === "bullish" ? "up" : b === "bearish" ? "down" : "flat"; }
  // the engine's summaries may already end with the evidence note; it is shown once, on its own line
  function smcText(t) { const s = String(t || ""); const i = s.indexOf(SMC_NOTE); return (i >= 0 ? s.slice(0, i) : s).trim(); }
  function smcWhen(t, r) {
    const s = String(t || "");
    if (s.length <= 10) return dayLabel(s);
    const sessionDay = r && r.horizon && (r.horizon.session_date || r.horizon.start);
    return (r && r.mode === "intraday" && !(r.horizon || {}).next_session_plan && sessionDay === s.slice(0, 10) ? "" : dayLabel(s.slice(0, 10)) + " ") + s.slice(11, 16) + " IST";
  }
  function smcChips(p, r) {
    const s = p && p.smc;
    if (!s || !s.bias || s.available === false) return null;
    const tone = smcTone(s.bias);
    const tfs = Array.isArray(s.timeframes) ? s.timeframes : [s.timeframe];
    const tf = tfs.indexOf("15m") >= 0 ? "15-minute and daily" : tfs.indexOf("60m") >= 0 ? "60-minute" : "daily";
    const ev = s.last_event;
    const chips = [h("span", { class: "smc-chip smc-chip--" + tone }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), "SMC " + s.bias + (s.aligned ? " · aligned" : ""))];
    // an internal break against the swing bias ("SMC bearish" + "CHoCH ▲") says which structure it broke
    if (ev && ev.type) chips.push(h("span", { class: "smc-chip" }, (ev.scope === "internal" ? "Internal " : "") + ev.type + " " + (ev.dir === "up" ? "▲" : "▼") + " " + smcWhen(ev.time, r)));
    if (s.zone) chips.push(h("span", { class: "smc-chip" }, upFirst(s.zone) + " zone"));
    return h("div", { class: "smc-chips", role: "group", "aria-label": "Smart Money Concepts, " + tf + " bars, descriptive only",
      title: (s.summary ? smcText(s.summary) + " " : "") + (s.evidence_note || SMC_NOTE) }, chips);
  }

  // ------------------------------------------------------------------ live check (docs/design/livecheck.md)
  // A same-day technical read of the session's own bars and quote. It never changes a probability, a level or a size;
  // "invalidated" only means the plan cannot be taken as written now.
  const LIVE_NOTE = "Live check: a same-day technical read of the session's own bars, not a forecast. It never changes the plan's probability, levels or size.";
  const LIVE_TONES = { invalidated: "bad", caution: "warn", confirmed: "good", neutral: "neutral", no_live_data: "muted" };
  const LIVE_LABELS = { invalidated: "Invalidated", caution: "Caution", confirmed: "Confirmed", neutral: "Neutral", no_live_data: "No live data" };
  function liveOf(p) { const lc = p && p.live_check; return lc && typeof lc === "object" && lc.verdict ? lc : null; }
  function isInvalid(p) { const lc = liveOf(p); return !!lc && lc.verdict === "invalidated"; }
  function liveTone(lc) {
    const t = lc && lc.badge && lc.badge.tone;
    return ["good", "warn", "bad", "neutral", "muted"].indexOf(t) >= 0 ? t : (LIVE_TONES[lc && lc.verdict] || "muted");
  }
  function liveLabel(lc) { return (lc.badge && lc.badge.label) || "Live: " + String(LIVE_LABELS[lc.verdict] || lc.verdict).toLowerCase(); }
  function liveShort(lc) { return LIVE_LABELS[lc.verdict] || upFirst(String(lc.verdict || "")); }
  // "as of 10:10 IST · Moneycontrol · delayed" (with the day when it is not today)
  function liveWhen(lc) {
    const bits = [];
    if (lc.as_of) {
      const today = istDate(nowMs()) === istDate(Date.parse(lc.as_of));
      bits.push("as of " + (today ? "" : dayLabel(lc.as_of) + ", ") + istTime(lc.as_of));
    }
    if (lc.provider) bits.push(providerName(lc.provider));
    if (lc.delayed !== false) bits.push("delayed");
    return bits.join(" · ");
  }
  // + always leans with the plan: a short's score_for_plan is the session score with its sign flipped
  function liveScore(lc) {
    const v = ok(lc.score_for_plan) ? lc.score_for_plan : lc.score;
    return ok(v) ? (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v) : null;
  }
  function liveBadge(lc, cls) {
    return h("span", { class: "live-badge live-badge--" + liveTone(lc) + (cls ? " " + cls : ""), title: (lc.badge && lc.badge.title) || lc.reason || null },
      h("span", { class: "live-badge__dot", "aria-hidden": "true" }), liveLabel(lc));
  }
  function liveSignals(lc) {
    const sig = Array.isArray(lc.signals) ? lc.signals.filter((x) => x && (x.text || x.name)) : [];
    if (!sig.length) return null;
    // "for" / "against" the plan: a bullish sign is for a long and against a short
    const short = lc.side === "short";
    const forPlan = (x) => (short ? x.bullish === false : x.bullish === true);
    const against = (x) => (short ? x.bullish === true : x.bullish === false);
    const up = sig.filter(forPlan).length, down = sig.filter(against).length;
    return h("details", { class: "live__signals" },
      h("summary", null, h("span", { text: "Today's signals" }),
        h("span", { class: "live__count", text: up + " for · " + down + " against" + (sig.length - up - down ? " · " + (sig.length - up - down) + " info" : "") })),
      h("ul", { class: "live__list" }, sig.map((x) => {
        const k = forPlan(x) ? "up" : against(x) ? "down" : "info";
        return h("li", null, h("span", { class: "sig sig--" + k, "aria-hidden": "true", text: k === "up" ? "+" : k === "down" ? "−" : "·" }),
          h("span", { class: "sr-only", text: k === "up" ? "For the plan: " : k === "down" ? "Against the plan: " : "Information: " }),
          h("span", { text: upFirst(String(x.text || x.name)) }));
      })));
  }
  function liveBlock(p, r, opts) {
    const o = opts || {};
    const lc = liveOf(p);
    const btn = h("button", { class: "btn btn--ghost btn--sm live__btn", type: "button", "aria-label": "Re-check " + baseSym(p.symbol) + " against today's session now" },
      icon("retry"), h("span", { text: "Re-check now" }));
    btn.addEventListener("click", () => (o.onRecheck || recheckFind)(p, btn));
    const err = h("p", { class: "live__err", role: "status", hidden: true });
    if (!lc) {
      const rl = (r && r.live_check) || {};
      const why = rl.enabled === false && rl.reason ? "Live check off for this result (" + rl.reason + ")." : "Not checked against today's session yet.";
      return h("section", { class: "live live--muted", "aria-label": "Live check" },
        h("div", { class: "live__head" }, h("span", { class: "live__none", text: why }), btn), err);
    }
    const sc = liveScore(lc);
    const more = lc.verdict !== "invalidated" && Array.isArray(lc.reasons) ? lc.reasons.filter((t) => t && t !== lc.reason).slice(0, 3) : [];
    return h("section", { class: "live live--" + liveTone(lc), "aria-label": "Live check" },
      h("div", { class: "live__head" }, liveBadge(lc), zoneChip(zoneStatusOf(p)),
        sc != null ? h("span", { class: "live__score", title: "The same-day signals summed, + leaning with the plan" + (lc.side === "short" ? " (for a short, a falling session counts +)" : "") + ". A summary, not the verdict's rule and not a probability." }, "score ", h("b", { text: sc })) : null,
        h("span", { class: "live__when", text: liveWhen(lc) }), btn),
      lc.reason && lc.verdict !== "invalidated" ? h("p", { class: "live__reason", text: lc.reason }) : null,
      more.length ? h("ul", { class: "live__more" }, more.map((t) => h("li", { text: t }))) : null,
      liveSignals(lc), err,
      h("p", { class: "live__note", text: lc.note || LIVE_NOTE }));
  }
  // the keys livecheck.plan_from_pick reads, so a re-check body stays small
  function planInput(p) {
    const o = {};
    ["rank", "side", "symbol", "name", "entry", "stop", "target", "orders", "plan_meta", "setup", "chart", "last_price", "last_time"].forEach((k) => { if (p[k] != null) o[k] = p[k]; });
    if (p.position) o.position = { product: p.position.product, qty: p.position.qty, buy_limit: p.position.buy_limit, sell_limit: p.position.sell_limit, stop_limit: p.position.stop_limit, side: p.position.side };
    return o;
  }
  // POST /api/livecheck {picks, mode, horizon} -> {checks: {SYMBOL: livecheck.summary()}}; updates each pick's live_check
  async function recheckPicks(picks, r) {
    const { res, data } = await getJSON(apiUrl("/api/livecheck"), {
      method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ picks: picks.slice(0, 10).map(planInput), mode: r.mode || null, horizon: r.horizon || null }),
    });
    if (!res.ok || !data) throw new Error((data && data.error) || "The server answered HTTP " + res.status + ".");
    const checks = data.checks || {};
    let n = 0;
    picks.forEach((p) => {
      const c = checks[p.symbol] || (data.symbol === p.symbol ? data.live_check : null);
      // a check read for the other side (a long's signs on a short) would point the wrong way: keep the old one
      if (c && c.verdict && (!c.side || c.side === sideOf(p))) { p.live_check = c; n++; }
    });
    return { n: n, data: data };
  }
  function busyButtons(on) {
    $$(".live__btn, .js-recheck-all").forEach((b) => {
      b.disabled = on;
      b.setAttribute("aria-busy", String(on));
      const lbl = b.lastChild;
      if (lbl && lbl.nodeType === 1) {
        if (!lbl.dataset.orig) lbl.dataset.orig = lbl.textContent;
        lbl.textContent = on ? "Checking…" : lbl.dataset.orig;
      }
    });
  }
  function liveError(btn, msg) {
    const box = btn && btn.closest(".live, .meta");
    const err = box && $(".live__err", box);
    if (err) { err.hidden = false; err.textContent = msg; } else announce(msg);
  }
  async function recheckFind(target, btn) {
    const r = S.result;
    if (!r || S.rechecking) return;
    const picks = Array.isArray(target) ? target : [target];
    S.rechecking = true;
    busyButtons(true);
    try {
      const out = await recheckPicks(picks, r);
      S.rechecking = false;
      busyButtons(false);
      refreshLive(btn && btn.classList.contains("js-recheck-all"));
      const bad = picks.filter(isInvalid).map((p) => baseSym(p.symbol));
      announce(out.n ? "Live check done for " + plural(out.n, "pick") + (bad.length ? ": " + bad.join(", ") + " invalidated." : ".") : "The live check returned nothing for these picks.");
    } catch (err) {
      S.rechecking = false;
      busyButtons(false);
      liveError(btn, "Re-check failed: " + (err.message || err));
    }
  }
  // re-draw what a live check changes (the focus card, the rows, the meta strip, the banner) without reloading the chart
  function refreshLive(fromMeta) {
    const r = S.result;
    if (!r) return;
    const slot = $("#focus-slot");
    const old = slot && $(".hero", slot);
    const p = S.picks[S.focus];
    if (old && p) {
      const card = heroCard(p, r);
      old.replaceWith(card);
      requestAnimationFrame(() => { fitSegLabels(); fitLadders(); });
      updateStale();
      if (!fromMeta) { const b = $(".live__btn", card); if (b) b.focus(); }
    }
    const alts = $("#view > .alts");
    if (alts) alts.replaceWith(altsCard(r, !r.best));
    markAlts();
    const meta = $("#view > .meta");
    if (meta) {
      const m = metaStrip(r);
      meta.replaceWith(m);
      if (fromMeta) { const b = $(".js-recheck-all", m); if (b) b.focus(); }
    }
    const lb = $("#live-banner");
    if (lb) lb.replaceWith(liveBanner(r));
  }
  // the best pick invalidated by a re-check: say so above the cards (the engine would pick the next one on a new search)
  function liveBanner(r) {
    const b = r && r.best;
    if (!b || !isInvalid(b)) return h("div", { id: "live-banner", hidden: true });
    return h("div", { id: "live-banner", class: "banner banner--error", role: "alert" }, icon("x"),
      h("div", null, h("strong", { text: "Today's prices invalidated the best pick, " + baseSym(b.symbol) + ". " }),
        cleanReason(liveOf(b).reason) + ". Search again for a fresh plan: the picker then ranks the next candidate first. The odds shown are the original plan's and do not change.",
        h("div", { class: "state__actions", style: { "margin-top": "8px" } }, h("button", { class: "btn btn--sm", type: "button", onclick: () => runSearch() }, icon("retry"), "Search again"))));
  }
  // "Live check 5 re-read as of 10:10 IST · 1 invalidated · 2 caution" (counts from the picks, so a re-check shows)
  function liveSummary(r) {
    const rl = r.live_check;
    const checked = S.picks.map(liveOf).filter(Boolean);
    if (!checked.length) {
      if (!rl) return null;
      return h("span", { title: rl.reason || null }, "Live check ", h("b", { text: rl.enabled === false ? "off" : "not run" }), rl.reason ? " · " + rl.reason : "");
    }
    const n = (v) => checked.filter((x) => x.verdict === v).length;
    const asOf = checked.map((x) => x.as_of).filter(Boolean).sort().pop();
    const bits = [h("span", null, "Live check ", h("b", { text: checked.length + " re-read" }), asOf ? " as of " + istTime(asOf) : "")];
    [["invalidated", "invalidated"], ["caution", "caution"], ["no_live_data", "no live data"]].forEach(([v, w]) => {
      if (n(v)) bits.push(h("span", { class: "meta__live meta__live--" + LIVE_TONES[v] }, " · ", h("b", { text: String(n(v)) }), " " + w));
    });
    return h("span", { class: "meta__lc", title: LIVE_NOTE }, bits);
  }

  // ------------------------------------------------------------------ news per pick (Economic Times; docs/design/news.md)
  // Headlines and their sentiment are shown beside the plan and never change its chance.
  function engineLabel(engine, reason, model) {
    if (engine === "gemini") return "Gemini" + (model ? " · " + model : "");
    if (engine === "mixed") return "Gemini, partly word-list fallback" + (reason ? ": " + reason : "");
    if (engine === "lexicon" || engine === "word-list") return "word-list fallback" + (reason ? ": " + reason : "");
    return engine ? String(engine) : "";
  }
  function engineChip(engine, reason, model) {
    const txt = engineLabel(engine, reason, model);
    if (!txt) return null;
    return h("span", { class: "engine-chip engine-chip--" + (engine === "gemini" ? "ai" : engine === "mixed" ? "mixed" : "lex"), title: "Who read the headline sentiment" + (reason ? ". " + reason : "") },
      h("span", { class: "engine-chip__k", text: "Sentiment" }), h("span", { class: "engine-chip__v", text: txt }));
  }
  // a -1..+1 headline reading: "Bullish +0.60" (label from the number, as the engine does)
  function sentLabel(x) {
    if (x && (x.label === "bullish" || x.label === "bearish" || x.label === "neutral")) return x.label;
    const v = x && x.sentiment;
    return !ok(v) ? "neutral" : v >= 0.25 ? "bullish" : v <= -0.25 ? "bearish" : "neutral";
  }
  function signed2(v) { return ok(v) ? (v > 0 ? "+" : v < 0 ? "−" : "±") + nf(2).format(Math.abs(v)) : ""; }
  function newsSent(x, engine) {
    const lab = sentLabel(x);
    const tone = lab === "bullish" ? "up" : lab === "bearish" ? "down" : "flat";
    const eng = x.engine || engine;
    const by = eng === "gemini" ? "Gemini" : eng === "lexicon" ? "word list" : eng || "";
    return h("span", { class: "sent sent--" + tone, title: [by ? "Read by " + by : null, x.reason || null, ok(x.relevance) ? "relevance " + nf(2).format(x.relevance) : null].filter(Boolean).join(" · ") || null },
      icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), upFirst(lab) + (ok(x.sentiment) ? " " + signed2(x.sentiment) : ""));
  }
  function newsWhen(iso) { if (!iso) return ""; const d = Date.parse(iso); if (isNaN(d)) return String(iso); return dayLabel(iso) + ", " + istTime(iso); }
  function headlineRow(x, engine, extraMeta) {
    const url = x.url || x.link;
    const safe = /^https?:\/\//i.test(url || "");
    const title = safe ? h("a", { class: "news-item__title", href: url, target: "_blank", rel: "noopener noreferrer", text: x.title || "(untitled)" })
      : h("span", { class: "news-item__title", text: x.title || "(untitled)" });
    const src = x.official || x.source === "NSE filing" || x.kind === "filing" ? h("span", { class: "tag tag--filing", text: "NSE filing" }) : null;
    const pub = x.publisher && x.publisher !== x.source ? x.publisher : null;
    return h("li", { class: "news-item" }, newsSent(x, engine),
      h("div", { class: "news-item__body" }, title,
        h("p", { class: "news-item__meta" }, src, h("span", { text: [src ? null : (x.source || "The Economic Times"), pub, newsWhen(x.published)].filter(Boolean).join(" · ") }), extraMeta || null),
        x.reason && (x.engine || engine) === "gemini" ? h("p", { class: "news-item__why", text: x.reason }) : null));
  }
  function pickNewsBlock(p) {
    const n = p && p.news;
    if (!n || typeof n !== "object") return null;
    const items = n.latest || n.items || n.headlines || [];
    const count = ok(n.count) ? n.count : ok(n.headline_count) ? n.headline_count : ok(n.total) ? n.total : items.length;
    const days = n.days || 7;
    const engine = n.engine || (items[0] && items[0].engine) || null;
    const head = h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "In the news · " + (n.source || "The Economic Times") }),
      engineChip(engine, n.engine_reason || n.reason, n.model));
    if (n.available === false || n.error) {
      return h("section", { class: "block pnews", "aria-label": "News" }, head,
        h("p", { class: "muted pnews__line", text: "News not available: " + (n.error || n.reason || "the source did not answer") + "." }));
    }
    const lab = n.label || (ok(n.sentiment) ? sentLabel({ sentiment: n.sentiment }) : null);
    const tally = [ok(n.bullish) ? n.bullish + " bullish" : null, ok(n.bearish) ? n.bearish + " bearish" : null, ok(n.neutral) ? n.neutral + " neutral" : null].filter(Boolean).join(", ");
    const line = count ? h("p", { class: "pnews__line" }, h("b", { text: plural(count, "headline") }), " naming " + baseSym(p.symbol) + " in the last " + plural(days, "day"),
      lab ? [" · mostly ", h("b", { class: lab === "bullish" ? "up" : lab === "bearish" ? "down" : null, text: lab }), ok(n.sentiment) ? " (" + signed2(n.sentiment) + ")" : ""] : null,
      tally ? " · " + tally : null)
      : h("p", { class: "muted pnews__line", text: "No Economic Times headline named " + baseSym(p.symbol) + " in the last " + plural(days, "day") + "." });
    return h("section", { class: "block pnews", "aria-label": "News" }, head, line,
      items.length ? h("ul", { class: "news-list news-list--compact" }, items.slice(0, 3).map((x) => headlineRow(x, engine))) : null,
      h("p", { class: "pnews__note", text: (n.note ? upFirst(n.note).replace(/\.?$/, ". ") : "") + "Headlines are leads, not facts; they are shown beside the plan and never change its chance." }));
  }

  // "Buy 180 shares · worst case ₹29,918 (99.7% of ₹30,000) · 58% target first · by Thu 26 Nov"
  function summaryLine(p, r) {
    const pos = p.position || {}, pr = p.probability || {}, du = p.duration || {};
    const items = [];
    if (pos.qty > 0 && isShort(p)) items.push(h("li", null, "Sell short ", h("b", { text: plural(pos.qty, "share") }), " (" + (pos.product || "MIS") + "), buy back by " + ((r.horizon || {}).flat_by || "15:15") + " IST"));
    else if (pos.qty > 0) items.push(h("li", null, "Buy ", h("b", { text: plural(pos.qty, "share") }), pos.product ? " (" + pos.product + ")" : ""));
    if (ok(pos.max_loss_net)) items.push(h("li", null, "Worst case ", h("b", { text: inr(pos.max_loss_net, 0) }),
      ok(pos.budget_used_pct) && ok(pos.risk_budget) ? " (" + trimNum(pos.budget_used_pct, 1) + "% of " + inr(pos.risk_budget, 0) + ")" : ""));
    if (prob(pr.target_first) != null) items.push(h("li", null, h("b", { text: prob(pr.target_first) + "%" }), " chance of target first",
      fillCond(p) ? " if it fills (" + overallPct(p) + "% counting the fill)" : ""));
    const eta = etaLabel(du, r);
    if (eta) items.push(h("li", null, upFirst(eta)));
    return items.length ? h("ul", { class: "summary", "aria-label": "Summary" }, items) : null;
  }

  // a card whose entry window has passed must not keep saying "Buy now" (called every second by tickClock)
  function updateStale() {
    const card = $("#focus-slot .hero");
    if (!card) return;
    const box = $(".stale", card);
    const now = nowMs();
    const vm = Number(card.dataset.validMs), fm = Number(card.dataset.flatMs), gm = Number(card.dataset.genMs);
    let state = "", text = "";
    if (isFinite(fm) && fm > 0 && now >= fm) {
      state = "closed";
      text = "The session's flat-by (" + istTime(new Date(fm).toISOString()) + ") has passed: this intraday plan is over. Run the search again for a new plan.";
    } else if (isFinite(vm) && vm > 0 && now > vm) {
      state = "closed";
      const iso = new Date(vm).toISOString();
      const dayOnly = !(S.result && S.result.mode === "intraday");
      text = "Entry window closed " + (dayOnly ? "after " + dayLabel(iso) : "at " + (istDate(vm) === istDate(now) ? istTime(iso) : istDayTime(iso))) + ": do not enter this trade now. Run the search again for a fresh plan.";
    } else if (isFinite(gm) && gm > 0 && now - gm > 5 * 60000) {
      state = "old";
      const mins = Math.floor((now - gm) / 60000);
      text = "These prices are from " + istTime(new Date(gm).toISOString()) + " (" + mins + " min ago). Search again before you buy.";
    }
    card.classList.toggle("is-stale", state === "closed");
    if (box.dataset.state !== state || box.textContent !== text) {
      box.dataset.state = state;
      box.hidden = !state;
      box.replaceChildren(state ? icon(state === "closed" ? "clock" : "info") : "", state ? h("span", { text: text }) : "");
      if (state === "closed" && !box.dataset.told) { box.dataset.told = "1"; announce(text); }
    }
    const kind = $(".js-entry-kind", card);
    if (kind) {
      if (!kind.dataset.orig) kind.dataset.orig = kind.textContent;
      kind.textContent = state === "closed" ? "Window closed" : kind.dataset.orig;
    }
  }

  function exitPlanBlock(p, r) {
    const xp = p.exit_plan || {};
    const pos = p.position || {};
    const copyBtn = h("button", { class: "btn btn--ghost", type: "button", "aria-label": "Copy the exit plan" }, icon("copy"), "Copy plan");
    copyBtn.addEventListener("click", () => copyPlan(p, r, copyBtn));
    const steps = h("ol", { class: "plan-steps" }, (xp.steps || []).map((t) => h("li", null, h("span", { text: t }))));
    const row = (label, key, text, value) => text ? h("div", { class: "exits__row", style: { "--key": key } }, h("i", { "aria-hidden": "true" }),
      h("div", null, h("span", { class: "exits__k" }, h("span", { text: label }), value ? h("b", { text: value }) : null), h("span", { class: "exits__v", text: text }))) : null;
    const te = xp.time_exit || {};
    const teAt = te.at ? String(te.at) : "";
    const plan = !!(r.horizon && r.horizon.next_session_plan);
    const teLabel = teAt.length >= 16 ? (r.mode === "intraday" && !plan ? teAt.slice(11, 16) + " IST" : dayLabel(teAt.slice(0, 10)) + ", " + teAt.slice(11, 16) + " IST") : "";
    const exits = h("div", { class: "exits", role: "list" },
      row("Target exit", "var(--up)", xp.target && xp.target.action, xp.target && ok(xp.target.price) ? inr(xp.target.price) : ""),
      row("Stop exit", "var(--down)", xp.stop && xp.stop.action, xp.stop && ok(xp.stop.price) ? inr(xp.stop.price) : ""),
      row("Time exit", "var(--ink-3)", te.action, teLabel),
      row("Breakeven / trail", "var(--entry-line)", xp.trail, ok(xp.breakeven_at) ? "at " + inr(xp.breakeven_at) : ""));
    $$(".exits__row", exits).forEach((x) => x.setAttribute("role", "listitem"));
    const orders = ordersBlock(p, r);
    const zones = zonesBlock(p, r);
    const worst = ok(pos.max_loss_net) ? h("p", { class: "worst" }, icon("alert"),
      h("span", null, "Worst case ", h("b", { text: inr(pos.max_loss_net, 0) }), " including charges",
        ok(pos.budget_used_pct) && ok(pos.risk_budget) ? [" = ", h("b", { text: trimNum(pos.budget_used_pct, 1) + "%" }), " of your " + inr(pos.risk_budget, 0) + " risk budget."] : ".")) : null;
    return h("section", { class: "block exitplan", "aria-label": "Exit plan" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "Exit plan" }), copyBtn),
      h("div", { class: "exitplan__grid" }, h("div", { class: "exitplan__main" }, orders, steps), h("div", { class: "exitplan__side" }, exits, worst)),
      zones);
  }
  // the orders in the sequence they are placed: a short SELLs first, then ONE SL BUY, then that order is modified into the
  // target buy or the flat-by buy (never two exit orders); a long the mirror; a swing a BUY then one GTT OCO
  function ordersBlock(p, r) {
    const o = p.orders || {}, pos = p.position || {}, e = p.entry || {};
    if (!ok(o.stop_trigger) && !(p.stop && ok(p.stop.price))) return null;
    const short = isShort(p);
    const intraday = r.mode === "intraday";
    const fb = (r.horizon || {}).flat_by || "15:15";
    const qty = pos.qty > 0 ? plural(pos.qty, "share") : "the shares";
    const lim = short ? (o.sell_limit || o.entry_limit) : (o.buy_limit || o.entry_limit);
    const st = ok(o.stop_trigger) ? o.stop_trigger : p.stop.price;
    const tgt = ok(o.target) ? o.target : p.target.price;
    const open = short ? "SELL" : "BUY", close = short ? "BUY" : "SELL";
    const entryTxt = e.type === "stop" ? "SL " + open.toLowerCase() + ", trigger " + inr(o.trigger || e.price) + ", limit " + inr(lim)
      : e.type === "limit" ? "LIMIT " + open.toLowerCase() + " at " + inr(e.price)
      : "LIMIT " + open.toLowerCase() + " at " + inr(lim) + " (marketable)";
    const rows = [
      [open, (short ? "Sell short " : "Buy ") + qty + " · " + entryTxt + " · " + (pos.product || (intraday ? "MIS" : "CNC"))],
    ];
    if (intraday) {
      rows.push([close, "Stop-loss right after the fill: SL " + close.toLowerCase() + ", trigger " + inr(st) + (ok(o.stop_limit) ? ", limit " + inr(o.stop_limit) : "") + " (the only exit order)"]);
      rows.push([close, "Target or time: modify that SL " + close.toLowerCase() + " into a LIMIT " + close.toLowerCase() + " at " + inr(tgt) + ", or into a marketable LIMIT " + close.toLowerCase() + " at " + fb + " IST" + (short ? " to buy back (cover)" : " to flatten")]);
    } else {
      rows.push([close, "One GTT OCO " + close.toLowerCase() + " after the fill: stop " + inr(st) + (ok(o.stop_limit) ? " (limit " + inr(o.stop_limit) + ")" : "") + ", target " + inr(tgt) + "; delivery (CNC)"]);
    }
    return h("div", { class: "orders" }, h("span", { class: "eyebrow", text: "Orders, in sequence" }),
      h("ol", { class: "orders__list" }, rows.map(([tx, txt]) => h("li", null, h("span", { class: "tx tx--" + tx.toLowerCase(), text: tx }), h("span", { text: txt })))));
  }
  // entry zone (with the live check's zone status), target zone (your target vs the chart's, the optional partial exit), the stop
  function zonesBlock(p, r) {
    const z = zonesOf(p);
    if (!z) return null;
    const short = isShort(p);
    const ez = z.entry_zone || {}, tz = z.target_zone || {}, st = z.stop || {};
    const zs = zoneStatusOf(p);
    const row = (key, label, value, extra, text, more) => h("div", { class: "zones__row", role: "listitem" },
      h("span", { class: "zkey zkey--" + key, "aria-hidden": "true" }),
      h("div", null, h("div", { class: "zones__k" }, h("span", { text: label }), value ? h("b", { text: value }) : null, extra || null),
        text ? h("p", { class: "zones__v", text: text }) : null, more || null));
    const targetMore = [];
    if (ok(tz.your_target)) {
      targetMore.push(h("p", { class: "zones__v" }, "Your target ", h("b", { text: inr(tz.your_target) }),
        ok(tz.chart_target) ? [" · chart target ", h("b", { text: inr(tz.chart_target) })] : " · no chart target"));
    }
    if (tz.partial && tz.partial.text) targetMore.push(h("p", { class: "zones__partial" }, h("b", { text: "Optional partial exit: " }), upFirst(String(tz.partial.text).replace(/^Optional partial exit:\s*/i, "")) + "."));
    else if (tz.partial_note) targetMore.push(h("p", { class: "zones__v zones__small", text: tz.partial_note + "." }));
    const list = h("div", { class: "zones__list", role: "list" },
      ok(ez.low) ? row("entry", ez.label || (short ? "Sell zone" : "Buy zone"), rangeTxt(ez.low, ez.high), zoneChip(zs, "zone-chip--row"), ez.text ? ez.text + "." : null) : null,
      ok(tz.low) ? row("target", tz.label || "Target", rangeTxt(tz.low, tz.high), null, tz.text ? tz.text + "." : null, targetMore) : null,
      ok(st.price) ? row("stop", "Stop · one price", inr(st.price), null, (st.text || "") + (st.text ? ". " : "") + "The size and the worst case are worked out on it.") : null);
    return h("section", { class: "zones", "aria-label": "Zones" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "Zones · for placing the orders" }),
        zs ? h("span", { class: "muted zones__asof", text: "zone status " + liveWhen(liveOf(p)) }) : null),
      list, h("p", { class: "zones__note" }, icon("info"), h("span", { text: z.note || "Zones are guidance for placing the orders: they never change the odds, the size or the ranking." })));
  }

  // opt: deltaText (the % in words, e.g. "−0.80% fall"), deltaTone ("up" = the trade's gain, "down" = its loss: a
  // short's target falls but is still its gain), deltaTitle, extra (a zone line under the sub), title (tile tooltip)
  function level(kind, label, value, delta, sub, words, clamp, opt) {
    const op = opt || {};
    let subEl = sub ? h("div", { class: "level__sub" }, sub) : null;
    if (subEl && clamp) {
      // a long stop basis (next-session plans explain the provisional stop) stays two lines until asked
      subEl.classList.add("is-clamped");
      const more = h("button", { class: "linkbtn", type: "button", "aria-expanded": "false", text: "Show more" });
      more.addEventListener("click", () => {
        const open = subEl.classList.toggle("is-clamped") === false;
        more.setAttribute("aria-expanded", String(open));
        more.textContent = open ? "Show less" : "Show more";
      });
      subEl = [subEl, more];
    }
    const tone = op.deltaTone || (delta < 0 ? "down" : "up");
    return h("div", { class: "level level--" + kind, title: op.title || null },
      h("div", { class: "level__label" }, h("span", { class: "eyebrow", text: label }),
        ok(delta) ? h("span", { class: "level__delta " + tone, title: op.deltaTitle || null, text: op.deltaText || pctTxt(delta) }) : null),
      h("div", { class: "level__value" + (words ? " level__value--words" : ""), text: value }),
      subEl, op.extra || null);
  }

  function copyPlan(p, r, btn) {
    const steps = p.exit_plan && p.exit_plan.steps;
    const el = eligibility(p, r);
    const head = el.eligible ? [] : ["NOT RECOMMENDED: " + el.reason + ". Shown for context only."];
    if (isShort(p)) head.push("SHORT SALE (intraday, MIS): sell first, buy back (cover) by " + ((r.horizon && r.horizon.flat_by) || "15:15") + " IST the same day; the target is below the entry, the stop above. No leverage.");
    const zc = zonesOf(p);
    const zoneLines = zc ? [zc.entry_zone && ok(zc.entry_zone.low) ? (zc.entry_zone.label || "Entry zone") + " " + rangeTxt(zc.entry_zone.low, zc.entry_zone.high) : null,
      zc.target_zone && ok(zc.target_zone.low) ? (zc.target_zone.label || "Target") + " " + rangeTxt(zc.target_zone.low, zc.target_zone.high) : null,
      zc.target_zone && zc.target_zone.partial && zc.target_zone.partial.text ? zc.target_zone.partial.text : null].filter(Boolean) : [];
    const lines = steps && steps.length ? [
      p.symbol + " (" + (p.name || "") + ") — " + (p.setup ? p.setup.label : ""),
      "Entry " + inr(p.entry.price) + " · Stop " + inr(p.stop.price) + " · Target " + inr(p.target.price),
    ].concat(zoneLines, steps.map((x, i) => (i + 1) + ". " + x), [
      "Chance of target first " + chanceText(p) + " (simulation, not a promise). Not investment advice.",
    ]) : [
      p.symbol + " (" + (p.name || "") + ") — " + (p.setup ? p.setup.label : ""),
      (p.entry && p.entry.instruction) || "Entry " + inr(p.entry.price),
      "Stop loss " + inr(p.stop.price) + " (" + pctTxt(p.stop.pct) + ")",
      "Target " + inr(p.target.price) + " (" + pctTxt(p.target.pct) + ")",
      "Duration " + (p.duration ? p.duration.label + ", " + p.duration.eta_label : ""),
      "Qty " + (p.position ? p.position.qty + " (" + p.position.product + ")" : ""),
      "Chance of target first " + chanceText(p) + " (simulation, not a promise)",
      r.mode === "intraday" ? "Flat by " + ((r.horizon && r.horizon.flat_by) || "15:15") + " IST" : "",
      "Not investment advice.",
    ].filter(Boolean);
    const text = head.concat(lines).join("\n");
    const done = () => { const lbl = btn.lastChild; lbl.textContent = "Copied"; window.setTimeout(() => { lbl.textContent = "Copy plan"; }, 1600); announce("Plan copied."); };
    try {
      navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
    } catch (e) { fallbackCopy(text, done); }
  }
  function fallbackCopy(text, done) {
    const ta = h("textarea", { style: { position: "fixed", left: "-9999px" } });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    try { document.execCommand("copy"); done(); } catch (e) { /* nothing */ }
    ta.remove();
  }

  function oddsBlock(p, r) {
    const pr = p.probability || {};
    const tf = prob(pr.target_first), sf = prob(pr.stop_first);
    let ne = prob(pr.neither);
    if (ne == null && tf != null && sf != null) ne = Math.max(0, 100 - tf - sf);
    const intraday = r.mode === "intraday";
    const hz = r.horizon || {};
    const within = intraday ? "before " + (hz.flat_by || "15:15") + (hz.next_session_plan ? " on " + dayLabel(hz.session_date) : " today") : "within " + (hz.label || "the period");
    const parts = [
      { key: "good", name: "Target first", v: tf, desc: (isShort(p) ? "The price falls to the target before it rises to the stop " : "Target is hit before the stop ") + within + "." },
      { key: "neutral", name: "Neither", v: ne, desc: intraday ? "Still open at " + (hz.flat_by || "15:15") + ": exits at that price." : "Neither level is hit by the end of the period." },
      { key: "critical", name: "Stop first", v: sf, desc: "The stop-loss is hit first." },
    ];
    const total = parts.reduce((a, b) => a + (b.v || 0), 0) || 1;
    const bar = h("div", { class: "segbar", role: "img", "aria-label": parts.map((x) => x.name + " " + (x.v == null ? "unknown" : x.v + "%")).join(", ") });
    const legend = h("ul", { class: "legend" });
    parts.forEach((x) => {
      if (!x.v) { legend.append(h("li", null, h("span", { class: "swatch swatch--" + x.key }), x.name + " ", h("b", { text: (x.v == null ? "—" : x.v + "%") }))); return; }
      const seg = h("div", { class: "segbar__part segbar__part--" + x.key, style: { flex: String(x.v / total) }, "data-v": x.v + "%" }, h("span", { text: x.v + "%", "aria-hidden": "true" }));
      withTip(seg, x.v + "% · " + x.name, x.desc);
      bar.append(seg);
      legend.append(h("li", { "data-k": x.key }, h("span", { class: "swatch swatch--" + x.key }), x.name, h("b", { class: "legend__v", hidden: true, text: x.v + "%" })));
    });
    const fill = ok(pr.p_fill) && p.entry && p.entry.type !== "market" ? h("p", { class: "sizing-note" },
      "The entry fills on about ", h("b", { text: prob(pr.p_fill) + "%" }), " of simulated paths (price has to trade " + (isShort(p) ? (p.entry.type === "limit" ? "up to " : "below ") : (p.entry.type === "limit" ? "down to " : "above ")) + inr(p.entry.price) + ")" +
      (fillCond(p) ? ", so about " : "."), fillCond(p) ? h("b", { text: overallPct(p) + "%" }) : null, fillCond(p) ? " counting the fill." : null) : null;
    const hist = pr.history || {};
    const orow = (key, name, v, n) => h("tr", null, h("td", null, h("span", { class: "swatch swatch--" + key }), name),
      h("td", null, h("b", { text: v == null ? "—" : v + "%" })), h("td", { text: hist.n ? n + " of " + hist.n : "—" }));
    const table = h("div", { class: "table-scroll" }, h("table", { class: "mini-table odds-table" },
      h("caption", { text: "Outcome " + within }),
      h("thead", null, h("tr", null, h("th", { scope: "col", text: "Outcome" }), h("th", { scope: "col", text: "Estimate" }), h("th", { scope: "col", text: "Past setups" }))),
      h("tbody", null, orow("good", "Target first", tf, hist.target_first), orow("neutral", "Neither", ne, hist.neither),
        orow("critical", "Stop first", sf, hist.stop_first))));
    const details = h("details", { class: "details" }, h("summary", { text: "How this is estimated" }),
      h("p", { text: (pr.method || "Simulated from the stock's own price history.") + ". A bar that touches both levels counts as the stop. These are simulations from past prices, not promises." }));
    return h("section", { class: "block", "aria-label": "Probability" },
      h("div", { class: "block__head" }, h("span", { class: "eyebrow", text: "Chance of target first" }),
        h("span", { class: "muted", style: { "font-size": "12px" }, text: hist.n ? "simulation + " + plural(hist.n, "past setup") : "simulation" })),
      h("div", { class: "odds" }, h("div", { class: "odds__figure" }, tf == null ? "—" : String(tf), h("small", { text: "%" })),
        h("p", { class: "odds__caption", text: (isShort(p) ? "chance the price falls to the target before it rises to the stop " : "chance the target comes before the stop ") + within + (fillCond(p) ? ", if the entry fills." : ".") })),
      bar, legend, fill, h("div", { class: "block__rule" }), table, details);
  }

  function fitSegLabels() {
    $$(".segbar").forEach((bar) => {
      const block = bar.parentElement;
      $$(".segbar__part", bar).forEach((seg) => {
        const span = seg.firstChild;
        if (!span) return;
        const fits = seg.clientWidth >= span.scrollWidth + 14;
        span.hidden = !fits;
        const key = (seg.className.match(/--(good|neutral|critical)/) || [])[1];
        const lv = block && $(".legend li[data-k=" + key + "] .legend__v", block);
        if (lv) lv.hidden = fits;
      });
    });
  }
  // when the entry sits close to the stop or the target, its label drops to a second row
  function fitLadders() {
    $$(".ladder__labels").forEach((row) => {
      const entry = $(".ladder__entry", row);
      if (!entry) return;
      entry.classList.toggle("is-low", false);
      row.classList.toggle("is-2row", false);
      const r = entry.getBoundingClientRect();
      const hit = $$("span", row).some((o) => {
        if (o === entry) return false;
        const q = o.getBoundingClientRect();
        return q.left < r.right + 8 && r.left < q.right + 8;
      });
      entry.classList.toggle("is-low", hit);
      row.classList.toggle("is-2row", hit);
    });
  }
  let resizeT = 0;
  window.addEventListener("resize", () => { window.clearTimeout(resizeT); resizeT = window.setTimeout(() => { fitSegLabels(); fitLadders(); if ($("#mini-chart") && S.ticker) drawMiniChart(); }, 120); });

  function positionBlock(p, r) {
    const pos = p.position || {};
    const inp = r.inputs || {};
    const ch = pos.charges || {};
    const chT = ch.at_target && ch.at_target.total, chS = ch.at_stop && ch.at_stop.total;
    const free = ok(inp.capital) && ok(pos.value) ? inp.capital - pos.value : null;
    const facts = h("dl", { class: "facts" },
      fact("Quantity", plural(pos.qty || 0, "share"), pos.product),
      fact(isShort(p) ? "Sale value, cash-backed" : "Capital used", inr(pos.value, 0), ok(pos.capital_used_pct) ? trimNum(pos.capital_used_pct, 1) + "%" : ""),
      fact("Profit at target", inrSigned(pos.profit_at_target_net, 0), "net", "up"),
      fact("Return on capital", pctTxt(pos.return_on_capital_pct), "at target"),
      fact("Charges", ok(chT) ? inr(chT, chT >= 100 ? 0 : 2) : "—", "at target" + (ok(chS) ? " · " + inr(chS, chS >= 100 ? 0 : 2) + " at stop" : "")),
      fact("Capital free", ok(free) ? inr(Math.max(0, free), 0) : "—", "not used"));
    const budget = ok(pos.risk_budget) ? inr(pos.risk_budget, 0) : ok(inp.risk_budget) ? inr(inp.risk_budget, 0) : "your";
    const note = pos.limit_note || (pos.limited_by === "risk"
      ? "Your " + budget + " max loss decided the size: a stop-out costs about " + inr(pos.max_loss_net, 0) + " after charges" + (ok(free) && free > 0 ? ", so " + inr(free, 0) + " of your capital stays free." : ".")
      : "Your capital decided the size: " + plural(pos.qty || 0, "share") + " is what " + inr(inp.capital, 0) + (isShort(p) ? " backs as a short sale (no leverage)" : " buys") + ". A stop-out costs about " + inr(pos.max_loss_net, 0) + " after charges, inside your " + budget + " budget.");
    return { facts, note, sizeBy: sizeByBlock(pos, inp, isShort(p)), budget: budgetMeter(pos) };
  }
  // price ladder: stop -> entry -> target on one scale, with the last price marked
  function ladderBlock(p) {
    const e = p.entry && p.entry.price, s = p.stop && p.stop.price, t = p.target && p.target.price, last = p.last_price;
    const short = isShort(p);
    if (!ok(e) || !ok(s) || !ok(t) || !(short ? t < e && e < s : s < e && e < t)) return null;
    // a short's ladder runs target (left, lower) -> entry -> stop (right, higher): the price scale always rises to the right
    const lo = Math.min(s, t, ok(last) ? last : e), hi = Math.max(s, t, ok(last) ? last : e);
    const pad = (hi - lo) * 0.04;
    const a = lo - pad, b = hi + pad;
    const x = (v) => ((v - a) / (b - a)) * 100;
    const rr = p.reward_risk;
    const risk = Math.abs(e - s), reward = Math.abs(t - e);
    const band = (u, v) => ({ left: x(Math.min(u, v)) + "%", width: Math.abs(x(v) - x(u)) + "%" });
    const track = h("div", { class: "ladder__track", role: "img",
      "aria-label": (short ? "Short: target " + inr(t) + " below the entry " + inr(e) + ", stop " + inr(s) + " above it" : "Stop " + inr(s) + ", entry " + inr(e) + ", target " + inr(t)) + (ok(last) ? ", last price " + inr(last) : "") },
      h("div", { class: "ladder__zone ladder__zone--risk", style: band(s, e) }),
      h("div", { class: "ladder__zone ladder__zone--reward", style: band(e, t) }),
      h("div", { class: "ladder__tick", style: { left: x(s) + "%", background: "var(--down)" } }),
      h("div", { class: "ladder__tick ladder__tick--entry", style: { left: x(e) + "%" } }),
      h("div", { class: "ladder__tick", style: { left: x(t) + "%", background: "var(--up)" } }),
      ok(last) ? h("div", { class: "ladder__last", style: { left: x(last) + "%" }, title: "Last " + inr(last) }) : null);
    const lab = (v, k, txt, cls) => h("span", { class: cls || null, style: { left: x(v) + "%" } }, h("b", { text: inr(v) }), txt);
    const edge = (v) => (x(v) < 12 ? "is-start" : x(v) > 88 ? "is-end" : null);
    const labels = h("div", { class: "ladder__labels", "aria-hidden": "true" },
      lab(s, "stop", (short ? "Stop (buy back) " : "Stop ") + pctTxt(p.stop.pct), edge(s)),
      lab(e, "entry", short ? "Entry (sell)" : "Entry", "ladder__entry"),
      lab(t, "target", (short ? "Target (buy back) " : "Target ") + pctTxt(p.target.pct), edge(t)));
    const lastTxt = ok(last) ? "Last " + inr(last) + (last < e ? ", " + pctTxt((e / last - 1) * 100, 2, false) + " below the entry" : last > e ? ", " + pctTxt((last / e - 1) * 100, 2, false) + " above the entry" : ", at the entry") + "." : "";
    return h("section", { class: "ladder", "aria-label": "Price ladder" },
      h("div", { class: "ladder__head" }, h("span", { class: "eyebrow", text: "Risk and reward per share" }),
        h("span", { class: "ladder__rr" }, "Reward : risk", h("b", { text: ok(rr) ? nf(2).format(rr) : "—" }),
          ok(rr) && rr < 1 ? h("span", { class: "badge badge--plan", style: { "margin-left": "8px" }, text: "below 1" }) : null)),
      track, labels,
      h("p", { class: "ladder__note" }, "Risk " + inr(risk) + " a share" + (short ? " (if the price rises)" : "") + ", reward " + inr(reward) + " a share" + (short ? " (if it falls)" : "") + ". ", lastTxt ? h("span", null, "▼ " + lastTxt) : null));
  }

  // "Size set by ..." in plain words (DESIGN section 1: which limit decided the quantity)
  function sizeByBlock(pos, inp, short) {
    const budget = ok(pos.risk_budget) ? pos.risk_budget : inp.risk_budget;
    if (pos.qty === 0 || pos.skip_reason) {
      return h("div", { class: "sizeby sizeby--skip" }, icon("x"),
        h("div", null, h("div", { class: "sizeby__t", text: "Skipped" }), h("div", { class: "sizeby__s", text: pos.skip_reason || "No whole share fits your limits." })));
    }
    const byCap = pos.limited_by === "capital";
    const title = byCap ? "Size set by your capital" : "Size set by your " + (ok(budget) ? inr(budget, 0) : "") + " risk";
    const sub = byCap
      ? plural(pos.qty || 0, "share") + " is what " + inr(inp.capital, 0) + (short ? " backs" : " buys") + (ok(pos.budget_used_pct) ? "; a stop-out uses " + trimNum(pos.budget_used_pct, 1) + "% of your risk budget." : ".")
      : "A stop-out costs about " + inr(pos.max_loss_net, 0) + " after charges" + (ok(pos.capital_used_pct) ? "; " + trimNum(pos.capital_used_pct, 1) + "% of your capital is used." : ".");
    return h("div", { class: "sizeby" }, icon(byCap ? "wallet" : "shield"),
      h("div", null, h("div", { class: "sizeby__t", text: title }), h("div", { class: "sizeby__s", text: sub })));
  }
  function budgetMeter(pos) {
    if (!ok(pos.budget_used_pct) || !ok(pos.risk_budget)) return null;
    const pct = Math.max(0, Math.min(100, pos.budget_used_pct));
    return h("div", { class: "budget" },
      h("div", { class: "budget__row" }, h("span", null, "Loss at the stop ", h("b", { text: inr(pos.max_loss_net, 0) })),
        h("span", null, h("b", { text: trimNum(pos.budget_used_pct, 1) + "%" }), " of " + inr(pos.risk_budget, 0) + " budget")),
      h("div", { class: "budget__track", role: "img", "aria-label": "Uses " + trimNum(pos.budget_used_pct, 1) + "% of the risk budget" },
        h("div", { class: "budget__fill", style: { width: pct + "%" } })));
  }
  function fact(label, value, small, cls) {
    return h("div", { class: "fact" }, h("dt", { text: label }), h("dd", { class: cls || null }, value, small ? h("small", { text: small }) : null));
  }

  function realismBlock(p, r) {
    const inp = r.inputs || {};
    const want = inp.target_pct;
    const real = p.realistic_target_pct;
    if (!ok(want) || !ok(real)) return null;
    const ratio = real > 0 ? want / real : Infinity;
    const sev = ratio <= 1.0 ? "good" : ratio <= 1.5 ? "warning" : "critical";
    const word = { good: "Within reach", warning: "A stretch", critical: "Unlikely" }[sev];
    const ico = { good: "check", warning: "alert", critical: "x" }[sev];
    const max = Math.max(want, real) * 1.35;
    const pos = (x) => Math.max(0, Math.min(100, (x / max) * 100));
    const color = { good: "var(--up-fill)", warning: "var(--warning-mark)", critical: "var(--down-fill)" }[sev];   // marks >= 3:1
    const track = h("div", { class: "meter__track", style: { "--track": "color-mix(in srgb, " + color + " 10%, var(--raised-hover))" } },
      h("div", { class: "meter__fill", style: { width: pos(want) + "%", "--fill-c": color } }),
      h("div", { class: "meter__mark", style: { left: "calc(" + pos(real) + "% - 1px)" }, title: "Realistic: about " + trimNum(real, 1) + "%" }));
    const scale = h("div", { class: "meter__scale", "aria-hidden": "true" },
      h("span", { class: "is-start", style: { left: "0%" }, text: "0%" }),
      Math.abs(pos(real) - pos(want)) > 14 ? h("span", { style: { left: pos(real) + "%" }, text: "≈" + trimNum(real, 1) + "% realistic" }) : null,
      h("span", { class: pos(want) > 88 ? "is-end" : null, style: { left: pos(want) + "%" }, text: trimNum(want) + "% yours" }));
    const hz = r.horizon || {};
    const span = r.mode === "intraday" ? "before " + (hz.flat_by || "15:15") : "in " + (hz.label || "the period");
    const text = "About " + trimNum(real, 1) + "% is the " + (isShort(p) ? "fall " : "move ") + baseSym(p.symbol) + " reaches with roughly even odds " + span + ". " +
      (sev === "good" ? "Your " + trimNum(want) + "% is inside that." : "Your " + trimNum(want) + "% asks for " + trimNum(ratio, 1) + "× that.");
    return h("section", { class: "block meter", "aria-label": "Is the target realistic" },
      h("div", { class: "meter__head" }, h("span", { class: "eyebrow", text: "Is " + trimNum(want) + "% realistic?" }),
        h("span", { class: "meter__status meter__status--" + sev }, icon(ico), word)),
      track, scale, h("p", { class: "meter__text", text: text }));
  }

  function whyBlock(p) {
    const signals = p.signals || [];
    const list = h("ul", { class: "checklist" }, signals.map((s) => h("li", null,
      h("span", { class: "ci ci--" + (s.ok ? "ok" : "no"), title: s.ok ? "Supports the trade" : "Does not support it" }, icon(s.ok ? "check" : "minus")),
      h("span", null, h("span", { class: "name", text: s.name }), h("span", { class: "val", text: s.value }), h("span", { class: "sr-only", text: s.ok ? " (supports the trade)" : " (against)" })))));
    const reasons = h("ul", { class: "reasons" }, (p.reasons || []).map((t) => h("li", null, h("span", { text: t }))));
    // the engine also lists ineligible_reason among the warnings; the card's ribbon already says it
    const rules = shortRules(p);
    const pw = (p.warnings || []).filter((w) => !(p.ineligible_reason && w === p.ineligible_reason) && rules.indexOf(w) < 0);
    const warns = pw.length ? h("ul", { class: "warnings", "aria-label": "Warnings" }, pw.map((w) => h("li", null, icon("alert"), h("span", { text: w })))) : null;
    const smc = p.smc && p.smc.summary ? h("div", { class: "why-smc" },
      h("span", { class: "eyebrow", text: "SMC structure · descriptive, not part of the ranking" }),
      h("p", { class: "why-smc__text", text: smcText(p.smc.summary) }),
      h("p", { class: "smc-note__ev" }, icon("info"), h("span", { text: p.smc.evidence_note || SMC_NOTE }))) : null;
    return h("section", { class: "block", "aria-label": "Why this stock" },
      h("div", { class: "why" },
        h("div", null, h("h3", { class: "section-title", style: { "margin-bottom": "8px" }, text: "Why this stock" }), list),
        h("div", null, h("h3", { class: "section-title", style: { "margin-bottom": "10px" }, text: "In plain words" }), reasons)),
      smc, warns);
  }

  // ------------------------------------------------------------------ alternatives
  // ------------------------------------------------------------------ order-flow ideas (docs/design/orderflow.md §5)
  function ideasCard(r) {
    const fi = r.order_flow_ideas;
    if (!fi || !fi.enabled) return null;
    const pc = (x) => ok(x) ? (x >= 0 ? "+" : "−") + nf(1).format(Math.abs(x * 100)) + "%" : "—";
    const chip = (rd) => {
      if (!rd) return null;
      const tone = rd.direction === "positive" ? "up" : rd.direction === "negative" ? "down" : "flat";
      return h("span", { class: "sent sent--" + tone, title: (rd.engine === "gemini" ? "Gemini's reading" : "Rules reading") + ": " + (rd.reason || "") },
        icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), rd.text || "Unclear");
    };
    const row = (p) => {
      const pr = p.probability || {};
      const fb = p.order_flow || {};
      const pos = p.position || {};
      const tf = Math.round((pr.target_first || 0) * 100);
      return h("li", { class: "fidea" },
        h("div", { class: "fidea__head" },
          h("span", { class: "fidea__rank", text: String(p.rank) }),
          h("a", { class: "fidea__sym", href: "#analyze/" + encodeURIComponent(p.symbol), title: "Open the analysis of " + p.symbol, text: baseSym(p.symbol) }),
          h("span", { class: "fidea__name", text: p.name || "" }),
          h("span", { class: "badge", text: p.setup ? p.setup.label : "" }),
          h("span", { class: "fidea__p" }, h("b", { text: tf + "%" }), " target first" + (pr.conditional_on_fill ? " if filled" : "") + " · R:R " + nf(2).format(p.reward_risk || 0))),
        h("div", { class: "fidea__lvls" },
          h("span", null, h("small", { text: "Entry " }), h("b", { text: inr(p.entry.price) }), " " + (p.entry.type === "stop" ? "(buy above)" : "(near the close)")),
          h("span", null, h("small", { text: "Stop " }), h("b", { class: "down", text: inr(p.stop.price) }), " " + pctTxt(p.stop.pct)),
          h("span", null, h("small", { text: "Target " }), h("b", { class: "up", text: inr(p.target.price) }), " " + pctTxt(p.target.pct)),
          h("span", null, h("small", { text: "Qty " }), h("b", { text: nf(0).format(pos.qty || 0) })),
          h("span", null, h("small", { text: "Worst case " }), h("b", { text: inr(pos.max_loss_net, 0) }), " incl. charges")),
        h("div", { class: "fidea__flow" },
          h("span", { text: "Order flow over " + (fb.label || "").toLowerCase() + ": delivery " + pc(fb.delivery_net) + " (" + pc(fb.vs_market) + " vs market)" + (fb.oi_last ? " · F&O " + fb.oi_last : "") + " " }),
          chip(fb.reading)),
        p.take ? h("p", { class: "fidea__take" }, h("b", { text: (p.take.engine === "gemini" ? "Gemini's take: " : "Summary: ") }), h("span", { text: p.take.text }), h("small", { class: "muted", text: " " + p.take.note })) : null);
    };
    return h("section", { class: "card block fideas", "aria-labelledby": "fideas-title" },
      h("div", { class: "fideas__head" },
        h("h3", { class: "section-title", id: "fideas-title", text: "Order-flow ideas · stocks money flowed into over " + (fi.horizon_label || "").toLowerCase() }),
        h("p", { class: "muted fideas__sub", text: "Full trade plans built the same way as the picks above, from the stocks of your list that were net bought on NSE delivery over the time frame that fits your period. The odds are the simulation's; the order flow and the take never change them." })),
      (fi.picks || []).length ? h("ol", { class: "fideas__list" }, fi.picks.map(row)) : h("p", { class: "muted", text: "No idea this time: " + (fi.reason || "nothing qualified") + "." }),
      fi.evidence ? h("p", { class: "fideas__ev" }, icon("info"), h("span", { text: "Measured: " + fi.evidence.text + " " + (fi.note || "") })) : null);
  }

  function altsCard(r, closest) {
    const picks = S.picks;
    const intraday = r.mode === "intraday";
    const tagSides = anyShort(picks);       // a short-only list or a mixed one: every row says its side
    const rows = picks.map((p, i) => {
      const pr = p.probability || {};
      const tf = prob(pr.target_first), sf = prob(pr.stop_first);
      const ne = prob(pr.neither) != null ? prob(pr.neither) : Math.max(0, 100 - (tf || 0) - (sf || 0));
      const thin = h("div", { class: "segbar segbar--thin", "aria-hidden": "true" },
        tf ? h("div", { class: "segbar__part segbar__part--good", style: { flex: String(tf) } }) : null,
        ne ? h("div", { class: "segbar__part segbar__part--neutral", style: { flex: String(ne) } }) : null,
        sf ? h("div", { class: "segbar__part segbar__part--critical", style: { flex: String(sf) } }) : null);
      const du = p.duration || {};
      const lv = (label, v, d, kind) => h("span", { class: "alt__lvl r" + (kind ? " is-" + kind : "") }, h("span", { class: "alt__label", text: label }), h("b", { text: inr(v) }), ok(d) ? h("span", { text: pctTxt(d) }) : null);
      const el = eligibility(p, r);
      const lc = liveOf(p);
      const inv = isInvalid(p);
      const btn = h("button", { class: "alt" + (el.eligible ? "" : " alt--no") + (inv ? " alt--invalid" : ""), type: "button", "data-idx": String(i), "aria-current": String(i === S.focus),
        "aria-label": "#" + p.rank + " " + (tagSides ? (isShort(p) ? "short sale " : "long ") : "") + p.symbol + (inv ? ", invalidated by today's prices: " + cleanReason(lc.reason) : el.eligible ? "" : ", not recommended: " + el.reason) +
          (lc && !inv ? ", live check " + liveShort(lc).toLowerCase() : "") + ", " + (p.setup ? p.setup.label : "") + ", entry " + inr(p.entry.price) + ", stop " + inr(p.stop.price) + ", target " + inr(p.target.price) + ", " + tf + "% target first" + (fillCond(p) ? " if filled" : "") + ", " + etaLabel(du, r) },
        h("span", { class: "alt__rank", text: String(p.rank) }),
        h("span", { class: "alt__sym" }, h("b", null, tagSides ? h("i", { class: "side-tag side-tag--" + sideOf(p), text: isShort(p) ? "Short" : "Long" }) : null, baseSym(p.symbol)), h("span", { text: p.name || "" }),
          inv ? null : el.eligible ? null : h("span", { class: "alt__flag", title: "Not recommended: " + el.reason }, "Not recommended"),
          lc ? h("span", { class: "alt__live live-badge live-badge--" + liveTone(lc), title: (lc.reason || "") + " (" + liveWhen(lc) + ")" }, h("span", { class: "live-badge__dot", "aria-hidden": "true" }), liveShort(lc)) : null,
          inv ? h("span", { class: "alt__why", text: cleanReason(lc.reason) }) : null,
          p.smc && p.smc.bias && p.smc.available !== false ? h("span", { class: "alt__smc alt__smc--" + smcTone(p.smc.bias), title: smcText(p.smc.summary) + " " + SMC_NOTE }, "SMC " + p.smc.bias) : null),
        h("span", { class: "alt__setup", title: p.setup ? p.setup.label : null, text: p.setup ? p.setup.label : "" }),
        h("span", { class: "alt__lvls" }, lv("Entry", p.entry.price), lv("Stop", p.stop.price, p.stop.pct, "stop"), lv("Target", p.target.price, p.target.pct, "target")),
        h("span", { class: "alt__meta" },
          h("span", { class: "alt__p" }, h("span", { class: "alt__label", text: "Target first" }), h("b", null, tf == null ? "—" : tf + "%",
            fillCond(p) && tf != null ? h("small", { class: "muted", style: { "font-weight": "500" }, text: " if filled" }) : null), thin),
          h("span", { class: "alt__eta" }, h("span", { class: "alt__label", text: "ETA" }), du.unit === "minutes" ? (du.eta ? "~" + du.eta : "—") : (du.eta ? dayLabel(du.eta) : "—")),
          h("span", { class: "r" }, h("span", { class: "alt__label", text: "R:R" }), ok(p.reward_risk) ? nf(2).format(p.reward_risk) : "—")),
        h("span", { class: "alt__go", "aria-hidden": "true" }, icon("arrow")));

      btn.addEventListener("click", () => { if (i === S.focus) return; S.interval = null; focusPick(i, true); });
      return h("li", null, btn);
    });
    return h("section", { class: "card alts", "aria-labelledby": "alts-title" },
      h("div", { class: "alts__head" },
        h("h2", { class: "section-title", id: "alts-title", text: closest ? "Closest candidates, not recommended" : "All candidates" }),
        h("span", { class: "muted alts__note", text: (closest
          ? "None of these is a recommendation: each is marked with what it lacks. "
          : "") + (S.picks.some(isInvalid) ? "A row marked Invalidated traded through a level today (live check); its odds are the original plan's and do not change. " : "") + (tagSides ? (mixedSides(picks) ? "Long and short candidates are ranked together by the same rule; each row says its side. A short's target is below its entry (a fall) and its stop above. " : "Every row is an intraday short sale: its target is below the entry (a fall) and its stop above. ") : "") + "A pick needs a positive expected value after charges, reward:risk of at least " + trimNum(minRR(r), 2) + " and at least a 10% chance of the target first counting the odds the entry fills; candidates that pass are ranked by that chance (weighted by the fill odds), then expected value and setup quality. For a buy-above (or sell-below) entry the chance shown assumes the entry fills. Choose one to see its full plan and chart." + (r.inputs && r.inputs.smc_filter ? " With the SMC filter on, only a bullish SMC structure can be the best pick: a preference, not an edge." : "") })),
      h("div", { class: "alts__cols", "aria-hidden": "true" },
        h("span", { text: "#" }), h("span", { text: "Stock" }), h("span", { class: "c-setup", text: "Setup" }),
        h("span", { class: "r", text: "Entry" }), h("span", { class: "r", text: "Stop" }), h("span", { class: "r", text: "Target" }),
        h("span", { text: "Chance" }), h("span", { text: intraday ? "ETA (IST)" : "ETA" }), h("span", { class: "r", text: "R:R" }), h("span")),
      h("ul", { class: "alts__list" }, rows),
      h("ul", { class: "legend", style: { padding: "4px 12px 0" } },
        h("li", null, h("span", { class: "swatch swatch--good" }), "Target first"),
        h("li", null, h("span", { class: "swatch swatch--neutral" }), "Neither"),
        h("li", null, h("span", { class: "swatch swatch--critical" }), "Stop first")));
  }

  // ------------------------------------------------------------------ chart
  function chartCard(p, r) {
    const iv = S.interval || (p.chart && p.chart.interval) || (r.mode === "intraday" ? "5m" : "1d");
    const toggle = h("div", { class: "toggle", role: "group", "aria-label": "Chart interval" },
      ["1d", "5m"].map((v) => {
        const b = h("button", { type: "button", "aria-pressed": String(v === iv), "data-iv": v, text: v === "1d" ? "1D" : "5m" });
        b.addEventListener("click", () => setInterval_(p, v));
        return b;
      }));
    return h("section", { class: "card chart-card", "aria-labelledby": "chart-title" },
      h("div", { class: "chart-card__head" },
        h("div", { class: "chart-card__title" }, h("h2", { class: "section-title", id: "chart-title", text: baseSym(p.symbol) + " chart" }),
          h("span", { class: "muted", id: "chart-sub", style: { "font-size": "12.5px" }, text: "" })),
        toggle),
      h("div", { class: "chart-readout", id: "chart-readout", "aria-hidden": "true" }),
      h("ul", { class: "chart-legend", id: "chart-legend", "aria-label": "Chart legend" }),
      h("p", { class: "risk-warn chart-gap", id: "chart-gap", role: "note", hidden: true }),
      h("div", { class: "chart-box", id: "chart-box", role: "img", "aria-label": "Price chart of " + p.symbol + " with entry, stop and target lines" },
        h("div", { class: "chart-box__msg", text: "Loading chart…" })),
      h("p", { class: "smc-note", id: "chart-smc-note", hidden: true }),
      h("div", { class: "chart-foot" },
        h("span", { id: "chart-source", text: "" }),
        h("span", null, "Charts by ", h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener noreferrer", text: "TradingView" }), " Lightweight Charts™")),
      h("details", { class: "details", id: "chart-table-wrap" }, h("summary", { text: "Show the data as a table" }), h("div", { class: "chart-table", id: "chart-table" })));
  }

  // a click on 1D / 5m loads that interval; clicking the pressed one again retries after a failure
  function setInterval_(p, v) {
    if (S.chartData && S.chartData.interval === v && S.chartPick === p) return;
    S.interval = v;
    $$(".toggle button").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.iv === v)));
    loadChart(p, v);
  }
  function chartMsg(text, actions) {
    const box = $("#chart-box");
    if (!box) return;
    destroyChart();
    box.replaceChildren(h("div", { class: "chart-box__msg" }, h("p", { text: text }), actions ? h("div", { class: "state__actions" }, actions) : null));
  }
  function chartSub(iv) {
    const sub = $("#chart-sub");
    if (sub) sub.textContent = iv === "1d" ? "Daily candles · one bar per session" : "5-minute candles · times in IST";
  }
  // the entry / stop / target keys stay in the legend even without candles
  function levelLegend(p) {
    const legend = $("#chart-legend");
    if (!legend) return;
    const lv = (p.chart && p.chart.levels) || { entry: p.entry.price, stop: p.stop.price, target: p.target.price };
    const sh = isShort(p);
    const rows = [[sh ? "Entry (sell)" : "Entry", lv.entry, tok("--entry-line")], [sh ? "Stop (buy back)" : "Stop", lv.stop, tok("--down")], [sh ? "Target (buy back)" : "Target", lv.target, tok("--up")]];
    legend.replaceChildren.apply(legend, rows.filter((x) => ok(x[1])).map((x) => h("li", { class: "lv" },
      h("span", { class: "linekey linekey--dash", style: { "--c": x[2] } }), x[0] + " ", h("b", { text: inr(x[1]) }))));
  }

  // /api/chart "gaps" (added 2026-12-04): the provider's intraday bars stop short (a session that ended early,
  // or a feed that is behind), so the chart does not look as if the day ended there. Text only, from the API.
  function chartGaps(el, gaps) {
    if (!el) return;
    const list = Array.isArray(gaps) ? gaps.filter((g) => g && g.text) : [];
    el.hidden = !list.length;
    el.replaceChildren.apply(el, list.length ? [icon("alert"), h("span", null, h("b", { text: "Bars missing. " }),
      list.map((g) => g.text).join(" "))] : []);
  }

  async function loadChart(p, iv) {
    const req = ++S.chartReq;
    S.chartPick = p;
    const box = $("#chart-box");
    if (!box) return;
    if (!S.chart) chartMsg("Loading chart…");
    else box.style.opacity = "0.55";
    try {
      const { res, data } = await getJSON("/api/chart?symbol=" + encodeURIComponent(p.symbol) + "&interval=" + iv + "&bars=" + (iv === "1d" ? 260 : 375) + (S.smcOn ? "&smc=1" : ""));
      if (req !== S.chartReq) return;
      box.style.opacity = "";
      if (!res.ok || !data) throw new Error((data && data.error) || "HTTP " + res.status);
      if (!data.bars || !data.bars.length) throw new Error("no bars");
      S.chartData = data;
      drawChart(p, data);
      chartGaps($("#chart-gap"), data.gaps);
    } catch (err) {
      if (req !== S.chartReq) return;
      box.style.opacity = "";
      S.chartData = null;
      chartGaps($("#chart-gap"), null);
      const what = iv === "1d" ? "daily" : "5-minute";
      const other = iv === "1d" ? "5m" : "1d";
      chartMsg("No " + what + " chart for " + p.symbol + " right now: the data providers did not return those bars.", [
        h("button", { class: "btn", type: "button", onclick: () => loadChart(p, iv) }, icon("retry"), "Retry"),
        h("button", { class: "btn btn--ghost", type: "button", onclick: () => setInterval_(p, other) }, other === "1d" ? "Back to 1D" : "Try 5m"),
      ]);
      const detail = String(err.message || err);
      const src = $("#chart-source");
      if (src) { src.textContent = "Chart data unavailable"; src.title = detail; }
      chartSub(iv);
      levelLegend(p);
      if ($("#chart-readout")) $("#chart-readout").replaceChildren();
      if ($("#chart-table")) $("#chart-table").replaceChildren(h("p", { class: "muted", style: { padding: "10px 12px" }, text: "No " + what + " bars to show." }));
    }
  }

  function barLabel(t, intraday) {
    if (intraday) {
      const d = new Date(t * 1000);
      const wd = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][d.getUTCDay()];
      const mo = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getUTCMonth()];
      return wd + " " + d.getUTCDate() + " " + mo + " " + String(d.getUTCHours()).padStart(2, "0") + ":" + String(d.getUTCMinutes()).padStart(2, "0");
    }
    return dayLabel(t);
  }

  // a horizontal band across the price pane (Lightweight Charts series primitive), drawn under the candles
  class ZoneBands {
    constructor(bands) { this._bands = bands; this._series = null; this._items = []; const self = this; this._view = { zOrder: () => "bottom", renderer: () => self._renderer() }; }
    attached(p) { this._series = p.series; }
    detached() { this._series = null; }
    updateAllViews() {
      const s = this._series;
      this._items = !s ? [] : this._bands.map((b) => ({ y1: s.priceToCoordinate(b.hi), y2: s.priceToCoordinate(b.lo), color: b.color })).filter((b) => b.y1 != null && b.y2 != null);
    }
    paneViews() { return [this._view]; }
    _renderer() {
      const items = this._items;
      return {
        draw(target) {
          target.useBitmapCoordinateSpace((scope) => {
            const ctx = scope.context, vr = scope.verticalPixelRatio;
            items.forEach((b) => {
              const top = Math.round(Math.min(b.y1, b.y2) * vr), hgt = Math.max(Math.round(2 * vr), Math.round(Math.abs(b.y2 - b.y1) * vr));
              ctx.globalAlpha = 0.16;
              ctx.fillStyle = b.color;
              ctx.fillRect(0, top, scope.bitmapSize.width, hgt);
              ctx.globalAlpha = 0.45;
              ctx.fillRect(0, top, scope.bitmapSize.width, Math.max(1, Math.round(vr)));
              ctx.fillRect(0, top + hgt - Math.max(1, Math.round(vr)), scope.bitmapSize.width, Math.max(1, Math.round(vr)));
            });
            ctx.globalAlpha = 1;
          });
        },
      };
    }
  }

  function drawChart(p, data) {
    const box = $("#chart-box");
    if (!box) return;
    destroyChart();
    box.replaceChildren();
    if (!LWC) { chartMsg("The chart library did not load."); return; }
    const intraday = data.interval !== "1d";
    const lv = (p.chart && p.chart.levels) || { entry: p.entry.price, stop: p.stop.price, target: p.target.price, ta_target: p.target.ta_target };
    const font = getComputedStyle(document.body).fontFamily;
    const narrow = box.clientWidth < 560;   // phones: values live in the legend, not on the price axis
    const chart = LWC.createChart(box, {
      autoSize: true,
      layout: { background: { type: "solid", color: tok("--surface") }, textColor: tok("--axis-text"), fontFamily: font, fontSize: 11, attributionLogo: true },
      grid: { vertLines: { visible: false }, horzLines: { color: tok("--grid"), style: 0 } },
      rightPriceScale: { borderColor: tok("--axis"), scaleMargins: { top: 0.08, bottom: 0.22 } },
      timeScale: { borderColor: tok("--axis"), timeVisible: intraday, secondsVisible: false, rightOffset: 6, barSpacing: intraday ? 5 : 7, minBarSpacing: 2 },
      crosshair: {
        mode: LWC.CrosshairMode.Normal,
        vertLine: { color: tok("--axis-text"), width: 1, style: 0, labelBackgroundColor: tok("--raised-hover") },
        horzLine: { color: tok("--axis-text"), width: 1, style: 0, labelBackgroundColor: tok("--raised-hover") },
      },
      localization: { locale: "en-IN", priceFormatter: (x) => nf(2).format(x) },
      handleScale: { axisPressedMouseMove: { time: true, price: true } },
    });
    S.chart = chart;
    // the TradingView attribution link has no name of its own
    const nameLinks = () => $$("a", box).forEach((a) => { if (!a.getAttribute("aria-label")) a.setAttribute("aria-label", "TradingView Lightweight Charts (opens in a new tab)"); });
    nameLinks();
    window.setTimeout(nameLinks, 300);
    const levelVals = [lv.entry, lv.stop, lv.target].filter(ok);
    const short = isShort(p);
    const reach = intraday ? 0.012 : 0.06;
    const taIn = ok(lv.ta_target) && ok(lv.target) && (short ? lv.ta_target >= lv.target * (1 - reach) : lv.ta_target <= lv.target * (1 + reach));
    if (taIn) levelVals.push(lv.ta_target);
    const candles = chart.addCandlestickSeries({
      upColor: "rgba(0,0,0,0)", downColor: tok("--candle-down"), borderUpColor: tok("--candle-up"), borderDownColor: tok("--candle-down"),
      wickUpColor: tok("--candle-up"), wickDownColor: tok("--candle-down"), borderVisible: true,
      priceLineVisible: false, lastValueVisible: false,      // hollow up candles have no fill: label drawn below
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
      autoscaleInfoProvider: (orig) => {
        const res = orig();
        if (res && res.priceRange && levelVals.length) {
          res.priceRange.minValue = Math.min(res.priceRange.minValue, Math.min.apply(null, levelVals));
          res.priceRange.maxValue = Math.max(res.priceRange.maxValue, Math.max.apply(null, levelVals));
        }
        return res;
      },
    });
    const bars = data.bars;
    candles.setData(bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close })));
    const lastBar = bars[bars.length - 1];
    if (lastBar) {
      const upLast = lastBar.close >= (bars.length > 1 ? bars[bars.length - 2].close : lastBar.open);
      candles.createPriceLine({ price: lastBar.close, color: tok(upLast ? "--up" : "--down"), lineVisible: false, lineWidth: 1,
        axisLabelVisible: true, title: "", axisLabelColor: tok(upLast ? "--up-fill" : "--down-fill"), axisLabelTextColor: tok(upLast ? "--up-on" : "--down-on") });
    }
    const vol = chart.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false, color: tok("--volume") });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 }, visible: false });
    const vUp = tok("--volume-up"), vDown = tok("--volume-down");
    vol.setData(bars.map((b) => ({ time: b.time, value: b.volume, color: b.close >= b.open ? vUp : vDown })));

    const ov = data.overlays || {};
    const lines = [
      { key: "ema20", name: "EMA 20", c: "--series-1" },
      { key: "ema50", name: "EMA 50", c: "--series-2" },
      { key: "ema200", name: "EMA 200", c: "--series-3" },
      { key: "vwap", name: "VWAP", c: "--series-4" },
    ].filter((x) => (ov[x.key] || []).length && (x.key !== "vwap" || intraday));
    // at most three hue lines on screen at once (dataviz all-pairs cap): EMA 200 starts hidden on 5-minute charts
    const offKey = (x) => data.interval + ":" + x.key;
    lines.forEach((x) => {
      if (S.seriesOff[offKey(x)] == null) S.seriesOff[offKey(x)] = intraday && x.key === "ema200";
      x.series = chart.addLineSeries({ color: tok(x.c), lineWidth: 2, priceLineVisible: false, lastValueVisible: !narrow, title: narrow ? "" : x.name.replace(" ", ""),
        crosshairMarkerVisible: false, visible: !S.seriesOff[offKey(x)], priceFormat: { type: "price", precision: 2, minMove: 0.01 } });
      x.series.setData(ov[x.key]);
      x.map = new Map(ov[x.key].map((pt) => [pt.time, pt.value]));
    });

    // zone bands (docs/design/shorts-zones.md §7): the entry zone in the entry blue, the target zone in the target green,
    // both at low alpha; informational, they never change the odds
    const zz = zonesOf(p);
    const bands = [];
    if (zz && zz.entry_zone && ok(zz.entry_zone.low) && ok(zz.entry_zone.high)) bands.push({ lo: zz.entry_zone.low, hi: zz.entry_zone.high, color: tok("--entry-line"), name: zz.entry_zone.label || (short ? "Sell zone" : "Buy zone") });
    if (zz && zz.target_zone && zz.target_zone.kind === "zone" && ok(zz.target_zone.low) && ok(zz.target_zone.high)) bands.push({ lo: zz.target_zone.low, hi: zz.target_zone.high, color: tok("--up"), name: zz.target_zone.label || "Target zone" });
    if (bands.length) candles.attachPrimitive(new ZoneBands(bands));
    const priceLines = [
      { v: lv.entry, title: short ? "Entry (sell)" : "Entry", color: tok("--entry-line"), label: tok("--entry-line"), text: tok("--entry-label-ink"), style: 2 },
      { v: lv.stop, title: short ? "Stop (buy back)" : "Stop", color: tok("--down"), label: tok("--down-fill"), text: tok("--down-on"), style: 2 },
      { v: lv.target, title: short ? "Target (buy back)" : "Target", color: tok("--up"), label: tok("--up-fill"), text: tok("--up-on"), style: 2 },
      { v: lv.ta_target, title: "Chart target", color: tok("--ink-3"), label: tok("--ink-3"), text: tok("--page"), style: 1, hide: !taIn },
    ];
    priceLines.forEach((x) => {
      if (!ok(x.v) || x.hide) return;
      candles.createPriceLine({ price: x.v, color: x.color, lineWidth: 1, lineStyle: x.style, axisLabelVisible: true, title: x.title,
        axisLabelColor: x.label, axisLabelTextColor: x.text });
    });
    // DESIGN 10.7: SMC overlays on the result chart (off by default; /api/chart?smc=1). Up / down / muted ink, never the entry blue
    const SMCX = window.NSESmc;
    const smcData = S.smcOn && SMCX && data.smc && data.smc.available !== false && data.smc.drawables ? data.smc : null;
    if (smcData) {
      const col = SMCX.colours(tok);
      candles.attachPrimitive(new SMCX.Overlay(smcData.drawables, col, { times: bars.map((b) => b.time), labels: !narrow, endInset: 96 }));
      candles.setMarkers(SMCX.markers(smcData.drawables, col, null, !narrow));
    }
    const smcNote = $("#chart-smc-note");
    if (smcNote) {
      smcNote.hidden = !S.smcOn;
      smcNote.replaceChildren(S.smcOn ? h("span", { class: "smc-note__text", text: smcData ? smcText(smcData.summary) + (smcData.note ? " " + smcData.note : "")
        : (data.smc && data.smc.reason) || "No SMC drawing for this chart." }) : "",
      S.smcOn ? h("span", { class: "smc-note__ev" }, icon("info"), h("span", { text: (smcData && smcData.evidence_note) || SMC_NOTE })) : "");
    }

    const n = bars.length;
    const show = narrow ? (intraday ? 80 : 70) : (intraday ? 150 : 130);
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - show), to: n + 5 });

    // legend: series keys with values (updated by the crosshair) and level keys
    const legend = $("#chart-legend");
    const valEls = {};
    const items = lines.map((x) => {
      const b = h("b", { text: "" });
      valEls[x.key] = b;
      const btn = h("button", { type: "button", "aria-pressed": String(!S.seriesOff[offKey(x)]), title: "Show or hide " + x.name },
        h("span", { class: "linekey", style: { "--c": tok(x.c) } }), x.name + " ", b);
      btn.addEventListener("click", () => {
        const off = !S.seriesOff[offKey(x)];
        S.seriesOff[offKey(x)] = off;
        x.series.applyOptions({ visible: !off });
        btn.setAttribute("aria-pressed", String(!off));
      });
      return h("li", null, btn);
    });
    items.push(h("li", { class: "sep", "aria-hidden": "true" }));
    priceLines.forEach((x) => {
      if (!ok(x.v)) return;
      items.push(h("li", { class: "lv", title: x.hide ? "Above the visible price range" : null },
        h("span", { class: "linekey " + (x.style === 1 ? "linekey--dot" : "linekey--dash"), style: { "--c": x.color } }),
        x.title + " ", h("b", { text: inr(x.v) }), x.hide ? h("span", { class: "muted", text: " (off chart)" }) : null));
    });
    bands.forEach((b) => items.push(h("li", { class: "lv", title: "A band from " + inr(b.lo) + " to " + inr(b.hi) + ": guidance for placing the orders, not a change to the odds" },
      h("span", { class: "linekey linekey--band", style: { "--c": b.color } }), b.name + " ", h("b", { text: rangeTxt(b.lo, b.hi) }))));
    if (SMCX) {
      const sbtn = h("button", { type: "button", class: "smc-toggle", "aria-pressed": String(S.smcOn), title: "Show or hide Smart Money Concepts zones, structure and liquidity (descriptive only)" },
        h("span", { class: "smc-glyph smc-glyph--zones", "aria-hidden": "true" }), "SMC");
      sbtn.addEventListener("click", () => {
        S.smcOn = !S.smcOn;
        if (S.smcOn && S.chartData && !S.chartData.smc) loadChart(p, S.chartData.interval);
        else if (S.chartData) drawChart(p, S.chartData);
      });
      items.push(h("li", { class: "sep", "aria-hidden": "true" }), h("li", null, sbtn));
    }
    legend.replaceChildren.apply(legend, items);
    chartSub(data.interval);
    $("#chart-source").textContent = providerName(data.provider || "") + " · delayed · green hollow candle = up, red filled = down";
    $("#chart-source").title = "";

    const readout = $("#chart-readout");
    const byTime = new Map(bars.map((b, i) => [b.time, i]));
    function showBar(i) {
      const b = bars[i];
      if (!b) return;
      const prev = i > 0 ? bars[i - 1].close : null;
      const chg = ok(prev) && prev ? (b.close / prev - 1) * 100 : null;
      readout.replaceChildren.apply(readout, [
        h("span", null, h("b", { text: barLabel(b.time, intraday) })),
        h("span", null, "O ", h("b", { text: nf(2).format(b.open) })), h("span", null, "H ", h("b", { text: nf(2).format(b.high) })),
        h("span", null, "L ", h("b", { text: nf(2).format(b.low) })), h("span", null, "C ", h("b", { text: nf(2).format(b.close) })),
        ok(chg) ? h("span", { class: chg < 0 ? "down" : "up", text: pctTxt(chg) }) : null,
        h("span", null, "Vol ", h("b", { text: nf(0).format(b.volume) }))].filter(Boolean));
      lines.forEach((x) => { const v = x.map.get(b.time); valEls[x.key].textContent = ok(v) ? nf(2).format(v) : "—"; });
    }
    showBar(n - 1);
    chart.subscribeCrosshairMove((param) => {
      if (!param || param.time == null || !byTime.has(param.time)) { showBar(n - 1); return; }
      showBar(byTime.get(param.time));
    });

    // table twin (last 20 bars)
    const tbl = $("#chart-table");
    if (tbl) {
      const cols = ["Time", "Open", "High", "Low", "Close", "Volume"].concat(lines.map((x) => x.name));
      const body = bars.slice(-20).reverse().map((b) => h("tr", null,
        h("td", { text: barLabel(b.time, intraday) }), h("td", { text: nf(2).format(b.open) }), h("td", { text: nf(2).format(b.high) }),
        h("td", { text: nf(2).format(b.low) }), h("td", { text: nf(2).format(b.close) }), h("td", { text: nf(0).format(b.volume) }),
        lines.map((x) => { const v = x.map.get(b.time); return h("td", { text: ok(v) ? nf(2).format(v) : "—" }); })));
      const smcRows = smcData ? SMCX.rows(smcData.drawables) : [];
      tbl.replaceChildren.apply(tbl, [h("table", { class: "mini-table" }, h("thead", null, h("tr", null, cols.map((c) => h("th", { text: c })))), h("tbody", null, body)),
        smcRows.length ? h("table", { class: "mini-table" }, h("caption", { text: "SMC objects on the chart" }),
          h("thead", null, h("tr", null, ["Kind", "Object", "Price", "From", "Status"].map((c) => h("th", { text: c })))),
          h("tbody", null, smcRows.map((x) => h("tr", null, h("td", { text: x.group }), h("td", { text: x.what }),
            h("td", { text: ok(x.hi) && x.hi !== x.lo ? inr(x.lo) + " - " + inr(x.hi) : inr(x.lo) }), h("td", { text: x.from == null ? "" : barLabel(x.from, intraday) }), h("td", { text: x.status || "" }))))) : null].filter(Boolean));
    }
  }

  // ------------------------------------------------------------------ demo and boot
  function applyDemo(kind) {
    const presets = {
      // the inputs of the samples in app/mock (build_mock.py INTRA_PCT, SWING_PCT, NEXT_PCT)
      swing: { capital: 100000, pct: 4, period: "1w", universe: "nifty50" },
      intraday: { capital: 100000, pct: 0.8, period: "intraday", universe: "nifty50" },
      next: { capital: 100000, pct: 1, period: "intraday", universe: "nifty50" },
      none: { capital: 100000, pct: 10, period: "2d", universe: "custom", symbols: "NONE.NS" },
      // phase 3 (build_shorts.py): intraday short sales, and a mixed Long + Short list
      short: { capital: 100000, pct: 1, period: "intraday", universe: "nifty50", side: "short" },
      both: { capital: 100000, pct: 0.6, period: "intraday", universe: "nifty50", side: "both" },
    };
    const d = presets[kind];
    if (!d) return false;
    setCapital(d.capital);
    setPct(d.pct);
    setRiskUnit("amount", false);
    F.risk.value = nf(0).format(d.capital / 100);
    updateRiskHint();
    const radio = $("input[name=period][value='" + d.period + "']");
    if (radio) radio.checked = true;
    F.universe.value = d.universe;
    $("#field-symbols").hidden = d.universe !== "custom";
    if (d.symbols) F.symbols.value = d.symbols;
    const sr = $("input[name=side][value='" + (d.side || "long") + "']");
    if (sr) sr.checked = true;
    updateAdvancedSummary();
    updatePeriodHint();
    updateSide(false);
    return true;
  }

  // ------------------------------------------------------------------ tabs and routes (#find, #analyze, #analyze/RELIANCE.NS)
  function routeOf() {
    const raw = location.hash.replace(/^#/, "");
    const m = /^analyze(?:\/(.*))?$/i.exec(raw);
    if (m) {
      let arg = m[1] || "";
      try { arg = decodeURIComponent(arg); } catch (e) { /* keep as typed */ }
      return { tab: "analyze", arg: arg };
    }
    if (/^news$/i.test(raw)) return { tab: "news", arg: "" };
    if (/^us$/i.test(raw)) return { tab: "us", arg: "" };
    if (/^orderflow$/i.test(raw)) return { tab: "orderflow", arg: "" };
    const hm = /^heatmap(?:\/(us|in))?(?:\/sector\/(.+))?$/i.exec(raw);
    if (hm) {
      let sec = hm[2] || "";
      try { sec = decodeURIComponent(sec); } catch (e) { /* keep as typed */ }
      return { tab: "heatmap", arg: (hm[1] || "in").toLowerCase() + (sec ? "|" + sec : "") };
    }
    // #holdings, #holdings/new, #holdings/<id>, #holdings/<id>/edit/<key> (docs/design/holdings.md §7); the same under
    // #holdings/us/ for a US portfolio (§11), passed on as "us:<arg>"
    const ho = /^holdings(?:\/(us))?(?:\/(?:(new)|([a-z2-9]{10})(?:\/edit\/([A-Za-z0-9_-]{20,100}))?))?\/?$/.exec(raw);
    if (ho) {
      const a = ho[2] ? "new" : ho[3] ? ho[3] + (ho[4] ? "|" + ho[4] : "") : "";
      return { tab: "holdings", arg: ho[1] && a ? "us:" + a : a };
    }
    if (/^holdings(\/|$)/i.test(raw)) return { tab: "holdings", arg: "" };
    return { tab: "find", arg: "" };
  }
  const TAB_INFO = {
    find: { el: "#main", skip: "#results", skipText: "Skip to results", title: "NSE Stock Finder" },
    analyze: { el: "#az-tab", skip: "#az-q", skipText: "Skip to the stock search", title: "Analyze a stock · NSE Stock Finder" },
    news: { el: "#news-tab", skip: "#nw-main", skipText: "Skip to the news", title: "News · NSE Stock Finder" },
    us: { el: "#us-tab", skip: "#us-results", skipText: "Skip to the US results", title: "US stocks · NSE Stock Finder" },
    heatmap: { el: "#heatmap-tab", skip: "#hm-body", skipText: "Skip to the heat map", title: "Heat map · NSE Stock Finder" },
    orderflow: { el: "#orderflow-tab", skip: "#of-body", skipText: "Skip to the order flow", title: "Order flow · NSE Stock Finder" },
    holdings: { el: "#holdings-tab", skip: "#holdings-tab", skipText: "Skip to the holdings", title: "Holdings · NSE Stock Finder" },
  };
  function showTab(tab) {
    Object.keys(TAB_INFO).forEach((k) => { const el = $(TAB_INFO[k].el); if (el) el.hidden = k !== tab; });
    $$(".tab").forEach((a) => { if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
    const info = TAB_INFO[tab] || TAB_INFO.find;
    const skip = $(".skip");
    if (skip) { skip.setAttribute("href", info.skip); skip.textContent = info.skipText; }
    if (tab !== "analyze" || !/Analyze/.test(document.title)) document.title = info.title;
  }
  let lastTab = null;
  function route() {
    const r = routeOf();
    const changed = r.tab !== lastTab;
    lastTab = r.tab;
    showTab(r.tab);
    if (r.tab === "analyze") {
      if (window.NSEAnalyze) window.NSEAnalyze.show(r.arg);
      else { const v = $("#az-view"); if (v) v.replaceChildren(h("p", { class: "muted", text: "The analysis screen did not load (static/analyze.js)." })); }
      if (changed && !r.arg) { const q = $("#az-q"); if (q) { try { q.focus({ preventScroll: true }); } catch (e) { q.focus(); } } }
    } else if (r.tab === "news" || r.tab === "us") {
      const mod = r.tab === "news" ? window.NSENews : window.NSEUS;
      if (mod) mod.show(changed);
      else { const v = $(TAB_INFO[r.tab].el); if (v) v.replaceChildren(h("p", { class: "muted", style: { padding: "24px" }, text: "This screen did not load (static/" + r.tab + ".js)." })); }
    } else if (r.tab === "heatmap") {
      if (window.NSEHeatmap) window.NSEHeatmap.show(changed, r.arg);
      else { const v = $(TAB_INFO.heatmap.el); if (v) v.replaceChildren(h("p", { class: "muted", style: { padding: "24px" }, text: "This screen did not load (static/heatmap.js)." })); }
    } else if (r.tab === "orderflow") {
      if (window.NSEOrderflow) window.NSEOrderflow.show(changed);
      else { const v = $(TAB_INFO.orderflow.el); if (v) v.replaceChildren(h("p", { class: "muted", style: { padding: "24px" }, text: "This screen did not load (static/orderflow.js)." })); }
    } else if (r.tab === "holdings") {
      if (window.NSEHoldings) window.NSEHoldings.show(changed, r.arg);
      else { const v = $(TAB_INFO.holdings.el); if (v) v.replaceChildren(h("p", { class: "muted", style: { padding: "24px" }, text: "This screen did not load (static/holdings.js)." })); }
    }
  }
  window.addEventListener("hashchange", route);

  window.NSEApp = {
    h, icon, inr, inrSigned, pctTxt, nf, trimNum, ok, prob, dayLabel, timeLabel, istTime, tok, getJSON, apiUrl, announce,
    showTip, hideTip, withTip, providerName, baseSym, plural, upFirst, setSource, barLabel, route, chartGaps,
    nowMs: () => nowMs(), status: () => S.status,
    // the News and US tabs: the pick card, the live check and the news pieces of this screen
    heroCard, eligibility, cleanReason, liveOf, isInvalid, sideOf, isShort, liveBadge, liveTone, liveShort, liveWhen, recheckPicks, busyButtons, liveError,
    engineLabel, engineChip, newsSent, headlineRow, sentLabel, signed2, newsWhen, istDayTime, fitCards: () => { fitSegLabels(); fitLadders(); },
    universeLabel, PERIOD_WORDS, LIVE_NOTE, demo: DEMO, qs,
  };

  async function boot() {
    syncCapital();
    setPct(numValue(F.pct));
    updateRiskHint();
    updatePeriodHint();
    updateSide(false);
    renderEmpty();
    loadTicker();
    // analyze.js loads after this file: route once every script has run
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", route); else window.setTimeout(route, 0);
    await loadStatus();
    if (!S.result && !S.busy) renderEmpty();
    window.setInterval(tickClock, 1000);
    window.setInterval(loadStatus, 30000);
    window.setInterval(loadTicker, 120000);
    if (DEMO && routeOf().tab === "find" && applyDemo(DEMO)) runSearch();
    else if ((DEMO === "news" || DEMO === "us" || DEMO === "heatmap" || DEMO === "holdings") && routeOf().tab === "find") location.hash = "#" + DEMO;
  }
  boot();
})();
