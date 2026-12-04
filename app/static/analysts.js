/* "What analysts say" and the stock summary (docs/design/analysts.md), shared by the NSE and US analysis pages.
   Plain ES2020, no build step. Uses window.NSEApp (app.js). Everything from the API is inserted as text.
   Honesty: analyst views are what analysts published, gathered from free sites and headlines: not a full consensus,
   not a forecast, and they never change a probability. The summary is a summary of the page's readings.

     window.NSEAnalysts.finalCard(summaryBlock, {idPrefix, market, timeframe})   the final analysis (summary.conclusion)
     window.NSEAnalysts.summaryCard(summaryBlock, {money, idPrefix, market})
     window.NSEAnalysts.analystsCard(analystsBlock, {money, idPrefix, market}) */
(function () {
  "use strict";

  const A = window.NSEApp;
  if (!A) return;
  const { h, icon, nf, trimNum, ok, dayLabel, withTip, upFirst } = A;

  const NOTE = "What analysts published, gathered from free sites and headlines: not a full consensus and not a forecast. It never changes a probability.";
  const SUMMARY_NOTE = "A summary of the readings on this page, not advice or a forecast. It never changes a probability.";
  const STANCE_WORD = { favor: "In favour", neutral: "Neutral", against: "Against" };
  const TONE = { favor: "up", neutral: "flat", against: "down" };
  const ACTION_WORD = {
    upgrade: "Upgrade", upgrades: "Upgrade", downgrade: "Downgrade", downgrades: "Downgrade", initiate: "Started coverage", initiates: "Started coverage",
    maintain: "Maintained", maintains: "Maintained", reiterated: "Reiterated", reiterates: "Reiterated", "target raised": "Target raised",
    "target cut": "Target cut", raises: "Target raised", lowers: "Target cut",
  };
  const KIND_WORD = { rating: "rating", report: "research report", headline: "headline", quant: "quant rank" };

  function pctTxt1(x) { return ok(x) ? (x > 0 ? "+" : x < 0 ? "−" : "") + trimNum(Math.abs(x), 1) + "%" : "—"; }
  function link(url, text, cls) {
    if (!url || !/^https:\/\//i.test(url)) return h("span", { class: cls || null, text: text });
    return h("a", { class: cls || null, href: url, target: "_blank", rel: "noopener noreferrer", text: text });
  }
  function moneyOf(opts) {
    const o = opts || {};
    if (typeof o.money === "function") return o.money;
    return (x, dp) => (ok(x) ? nf(dp == null ? 2 : dp).format(x) : "—");
  }
  function headOf(id, title, extra, sub) {
    return h("div", { class: "az-card__head" },
      h("div", { class: "az-card__titles" }, h("h2", { class: "section-title", id: id, text: title }), sub ? h("p", { class: "az-card__sub", text: sub }) : null),
      extra || null);
  }
  function unavailable(text, what) {
    return h("div", { class: "az-unavailable", role: "note" }, icon("info"),
      h("p", null, h("b", { text: what + " unavailable. " }), text || "The sources did not answer; the rest of the analysis still stands."));
  }
  // who wrote the words: Gemini, or the rules when no key is set (the reason in the tooltip)
  function engineChip(engine, reason, model, what) {
    const ai = engine === "gemini";
    const chip = h("span", { class: "engine-chip engine-chip--" + (ai ? "ai" : "lex"), tabindex: "0",
      "aria-label": (ai ? "Summed up by Gemini" : "Summed up by rules") + (reason ? ". " + reason : "") },
    h("span", { class: "engine-chip__k", text: what || "Summary" }),
    h("span", { class: "engine-chip__v", text: ai ? "Summed up by Gemini" + (model ? " (" + model + ")" : "")
      : (!reason || /GEMINI_API_KEY|turned off/i.test(reason) ? "Summed up by rules — set GEMINI_API_KEY for Gemini" : "Summed up by rules — Gemini failed this time") }));
    if (reason && withTip) withTip(chip, ai ? "Gemini" : "Why not Gemini", reason);
    return chip;
  }

  // ------------------------------------------------------------------ summary
  // the rules summary opens with the description's first sentence, which the card already shows beside it
  function withoutAbout(text, about) {
    const t = String(text || "");
    const a = about && about.text ? String(about.text) : "";
    if (!a) return t;
    const first = (a.match(/^.*?[.!?](?=\s|$)/) || [a])[0].trim();
    return first.length > 20 && t.indexOf(first) === 0 && t.length > first.length + 20 ? t.slice(first.length).trim() : t;
  }
  // the final analysis (stocksummary: summary.conclusion), first on the page: Gemini's, or the rules' without a key
  const CONCLUSION_NOTE = "The final analysis weighs the readings on this page; it is not advice to buy, sell or hold, and not a forecast. It never changes a probability.";
  function finalCard(s, opts) {
    const o = opts || {};
    const b = s || {};
    if (!b.conclusion) return null;
    const id = (o.idPrefix || "az") + "-final-title";
    const ai = b.conclusion_engine === "gemini";
    const tfBadge = o.timeframe ? h("span", { class: "badge badge--accent", text: o.timeframe === "General" ? "General view" : "For " + o.timeframe }) : null;
    return h("section", { class: "card az-card an-final", "aria-labelledby": id },
      headOf(id, "Final analysis", h("span", { class: "an-summary__tags" }, tfBadge,
        engineChip(b.conclusion_engine, ai ? null : (b.reason || "Set GEMINI_API_KEY for Gemini's reading"), ai ? b.model : null, "Final analysis")),
      ai ? "Gemini's reading of everything on this page, in a few lines" : "The rules' reading of everything on this page (Gemini is not set up)"),
      h("p", { class: "an-final__text", text: b.conclusion }),
      h("p", { class: "az-small an-final__note" }, icon("shield"), h("span", { text: b.conclusion_note || CONCLUSION_NOTE })));
  }
  function summaryCard(s, opts) {
    const o = opts || {};
    const id = (o.idPrefix || "az") + "-summary-title";
    const b = s || {};
    const about = b.about || null;
    // the NSE page passes the time frame picked (DESIGN 10.12): the summary leads with what matters over it
    const tfBadge = o.timeframe ? h("span", { class: "badge badge--accent", text: o.timeframe === "General" ? "General view" : "For " + o.timeframe }) : null;
    const chip = b.text ? engineChip(b.engine, b.reason, b.model) : null;
    const kids = [headOf(id, "Summary", tfBadge || chip ? h("span", { class: "an-summary__tags" }, tfBadge, chip) : null,
      o.timeframe ? "What the company does and what this page says about it " + (o.timeframe === "General" ? "in the general view" : "for " + o.timeframe) + ", in a few lines" : "What the company does and what this page says about it, in a few lines")];
    if (!b.text && b.available === false) {
      kids.push(unavailable(b.reason, "The summary is"));
    } else {
      const body = h("div", { class: "an-summary" },
        about && about.text ? h("div", { class: "an-about" },
          h("span", { class: "eyebrow", text: "About the company" }),
          h("p", { class: "an-about__text", text: about.text }),
          about.source ? h("p", { class: "az-small" }, "Description from ", link(about.url, about.source), ".") : null) : null,
        h("div", { class: "an-summary__main" },
          b.text ? h("p", { class: "an-summary__text", text: withoutAbout(b.text, about) }) : h("p", { class: "muted", text: "No summary for this stock yet." }),
          (b.points || []).length ? h("ul", { class: "an-points", "aria-label": "Key points" }, b.points.map((p) => {
            const tone = p.tone === "positive" ? "up" : p.tone === "negative" ? "down" : "flat";
            return h("li", { class: "an-point an-point--" + tone },
              h("span", { class: "an-point__ic", "aria-hidden": "true" }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus")),
              h("span", { class: "sr-only", text: (p.tone || "neutral") + ": " }), h("span", { text: p.text }));
          })) : null));
      kids.push(body);
    }
    kids.push(h("p", { class: "az-small an-note" }, icon("shield"), h("span", { text: b.note || SUMMARY_NOTE })));
    return h("section", { class: "card az-card an-summary-card", "aria-labelledby": id }, kids);
  }

  // ------------------------------------------------------------------ analysts
  function stackBar(ind) {
    const n = ind.n || 0;
    if (!n) return null;
    const split = ok(ind.neutral) && ok(ind.against);
    const segs = split ? [["favor", ind.favor, "In favour"], ["neutral", ind.neutral, "Neutral"], ["against", ind.against, "Against"]]
      : [["favor", ind.favor, "In favour"], ["other", ok(ind.not_favor) ? ind.not_favor : n - (ind.favor || 0), "Hold or sell (not split)"]];
    const label = segs.map((x) => x[2] + " " + (x[1] || 0)).join(", ") + " of " + n;
    return h("div", { class: "an-stack" },
      h("div", { class: "an-stack__bar", role: "img", "aria-label": label },
        segs.filter((x) => x[1] > 0).map((x) => h("i", { class: "an-stack__seg an-stack__seg--" + x[0], style: { width: (100 * x[1] / n) + "%" }, title: x[2] + ": " + x[1] }))),
      h("ul", { class: "an-stack__legend" }, segs.map((x) => h("li", null,
        h("span", { class: "an-sw an-sw--" + x[0], "aria-hidden": "true" }),
        h("b", { text: String(x[1] || 0) }), " " + x[2].toLowerCase(),
        h("small", { text: " · " + Math.round(100 * (x[1] || 0) / n) + "%" })))));
  }
  function targetsBlock(tg, money) {
    if (!tg || !ok(tg.median)) return null;
    const lo = tg.low, hi = tg.high, last = tg.last_price;
    const min = Math.min(lo, ok(last) ? last : lo), max = Math.max(hi, ok(last) ? last : hi);
    const span = max - min || 1;
    const pos = (x) => Math.max(0, Math.min(100, 100 * (x - min) / span)) + "%";
    const track = h("div", { class: "an-range", role: "img", "aria-label": "Targets from " + money(lo) + " to " + money(hi) + ", median " + money(tg.median) + (ok(last) ? ", last price " + money(last) : "") },
      h("i", { class: "an-range__band", style: { left: pos(lo), width: Math.max(1, 100 * (hi - lo) / span) + "%" } }),
      h("i", { class: "an-range__med", style: { left: pos(tg.median) }, title: "Median target" }),
      ok(last) ? h("i", { class: "an-range__last", style: { left: pos(last) }, title: "Last price" }) : null);
    return h("div", { class: "an-targets" },
      h("div", { class: "an-targets__head" },
        h("span", { class: "eyebrow", text: "Price targets" }),
        h("span", null, "Median ", h("b", { text: money(tg.median) }), ok(tg.upside_pct) ? h("span", { class: tg.upside_pct < 0 ? "down" : "up", text: " " + pctTxt1(tg.upside_pct) }) : null,
          h("span", { class: "muted", text: " · " + tg.n + " recent target" + (tg.n === 1 ? "" : "s") }))),
      track,
      h("div", { class: "an-range__labels" },
        h("span", null, "Low ", h("b", { text: money(lo) }), ok(tg.low_pct) ? h("small", { text: " " + pctTxt1(tg.low_pct) }) : null),
        ok(last) ? h("span", { class: "an-range__lastlbl" }, h("i", { class: "an-range__key", "aria-hidden": "true" }), "Last ", h("b", { text: money(last) })) : null,
        h("span", null, "High ", h("b", { text: money(hi) }), ok(tg.high_pct) ? h("small", { text: " " + pctTxt1(tg.high_pct) }) : null)));
  }
  function consensusTable(rows, money) {
    const list = (rows || []).filter((c) => c && (ok(c.n) || ok(c.target_mean) || c.label));
    if (!list.length) return null;
    const cnt = (v) => ok(v) ? String(v) : "—";
    return h("div", { class: "an-cons" },
      h("h3", { class: "az-h3", text: "Counts the sites report" }),
      h("div", { class: "table-scroll" }, h("table", { class: "mini-table an-cons__table" },
        h("caption", { class: "sr-only", text: "Analyst counts by site" }),
        h("thead", null, h("tr", null, ["Site", "Analysts", "Strong buy", "Buy", "Hold", "Sell", "Strong sell", "Consensus", "Mean target"].map((c) => h("th", { scope: "col", text: c })))),
        h("tbody", null, list.map((c) => {
          const noSplit = !ok(c.buy) && !ok(c.hold) && ok(c.favor);
          return h("tr", null,
            h("th", { scope: "row", class: "an-cons__src" }, link(c.url, c.source), c.note ? h("small", { class: "an-cons__note", text: c.note }) : null),
            h("td", { text: cnt(c.n) }),
            h("td", { text: cnt(c.strong_buy) }),
            h("td", { text: noSplit ? c.favor + " buy" : cnt(c.buy) }),
            h("td", { text: noSplit ? (ok(c.not_favor) ? c.not_favor + " hold/sell" : "—") : cnt(c.hold) }),
            h("td", { text: noSplit ? "" : cnt(c.sell) }),
            h("td", { text: cnt(c.strong_sell) }),
            h("td", { text: c.label || "—" }),
            h("td", { text: ok(c.target_mean) ? money(c.target_mean, 0) : "—" }));
        })))));
  }
  function stanceChip(v) {
    const st = v.stance;
    const tone = TONE[st] || "flat";
    const word = v.rating || STANCE_WORD[st] || "Unrated";
    return h("span", { class: "sent sent--" + tone, title: STANCE_WORD[st] ? STANCE_WORD[st] + (v.kind === "quant" ? " (a quantitative rank, not an analyst's opinion)" : "") : "No rating stated" },
      icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), word);
  }
  function actionText(a) {
    if (!a) return "—";
    return String(a).split(/\s*,\s*/).map((x) => ACTION_WORD[x.toLowerCase()] || upFirst(x)).join(", ");
  }
  function viewsTable(views, total, tg, money, idp) {
    if (!views.length) return h("p", { class: "muted", text: "No named analyst or brokerage view in the last year on the free sites checked." });
    const last = tg && tg.last_price;
    const rows = views.map((v) => h("tr", { class: v.stale ? "is-dim" : null },
      h("th", { scope: "row", class: "an-v__firm" }, h("b", { text: v.firm }), v.analyst ? h("small", { text: v.analyst }) : null),
      h("td", { "data-label": "Call" }, stanceChip(v)),
      h("td", { "data-label": "Action", text: actionText(v.action) }),
      h("td", { "data-label": "Target" }, ok(v.target) ? [h("b", { text: money(v.target, v.target % 1 ? 2 : 0) }),
        ok(last) && last ? h("small", { class: v.target < last ? "down" : "up", text: " " + pctTxt1(100 * (v.target / last - 1)) }) : null] : h("span", { class: "muted", text: "—" })),
      h("td", { "data-label": "Date" }, v.date ? dayLabel(v.date, false) + " " + String(v.date).slice(0, 4) : "—", v.stale ? h("small", { class: "an-older", text: " older" }) : null),
      h("td", { class: "az-wrap", "data-label": "Source", title: v.title || null },
        link(v.url, v.source || "source"),
        v.kind ? h("small", { class: "muted", text: " · " + (KIND_WORD[v.kind] || v.kind) + (v.read_by === "gemini" ? ", read by Gemini" : "") }) : null,
        (v.sources || []).length > 1 ? h("small", { class: "muted", text: " · also " + v.sources.filter((x) => x !== v.source).slice(0, 3).join(", ") }) : null)));
    const N = 10;
    let more = null;
    if (rows.length > N + 2) {
      rows.slice(N).forEach((tr) => { tr.hidden = true; });
      more = h("button", { type: "button", class: "btn btn--ghost btn--sm az-more-rows", "aria-expanded": "false", "aria-controls": idp + "-views" }, "Show all " + rows.length + " views");
      more.addEventListener("click", () => { rows.forEach((tr) => { tr.hidden = false; }); more.setAttribute("aria-expanded", "true"); more.remove(); });
    }
    return h("div", { class: "an-views" },
      h("h3", { class: "az-h3", text: "Named analysts and brokerages · one row per firm, its latest call" + (total > views.length ? " (" + views.length + " of " + total + " shown)" : "") }),
      h("div", { class: "table-scroll" }, h("table", { class: "mini-table az-texty az-stack an-views__table", id: idp + "-views" },
        h("caption", { class: "sr-only", text: "Analyst views, newest first" }),
        h("thead", null, h("tr", null, ["Firm", "Call", "Action", "Target", "Date", "Source"].map((c) => h("th", { scope: "col", text: c })))),
        h("tbody", null, rows))),
      more);
  }
  function pointsCols(sm) {
    const f = sm.favor_points || [], a = sm.against_points || [];
    if (!f.length && !a.length) return null;
    const col = (title, list, tone) => h("div", { class: "an-why an-why--" + tone },
      h("h3", { class: "az-h3", text: title }),
      list.length ? h("ul", null, list.map((t) => h("li", { text: t }))) : h("p", { class: "muted", text: "None stated." }));
    return h("div", { class: "an-whys" }, col("Reasons given in favour", f, "up"), col("Reasons given for caution", a, "down"));
  }
  function sourcesList(srcs) {
    if (!(srcs || []).length) return null;
    return h("details", { class: "details an-sources" }, h("summary", { text: "Sources checked (" + srcs.filter((s) => s.ok).length + " of " + srcs.length + " answered)" }),
      h("ul", { class: "an-src" }, srcs.map((s) => h("li", { class: s.ok ? "is-ok" : "is-bad" },
        h("span", { class: "an-src__ic", "aria-hidden": "true" }, icon(s.ok ? "check" : "x")),
        h("span", null, link(s.url, s.name), h("span", { class: "sr-only", text: s.ok ? " answered" : " failed" }),
          s.ok ? h("small", { class: "muted", text: " · " + (ok(s.items) ? s.items + " item" + (s.items === 1 ? "" : "s") : "") + (ok(s.count) ? (ok(s.items) ? ", " : "") + s.count + " analysts counted" : "") })
            : h("small", { class: "an-src__err", text: " · " + (s.error || "no data") }))))));
  }

  function analystsCard(b, opts) {
    const o = opts || {};
    const money = moneyOf(o);
    const idp = (o.idPrefix || "az") + "-an";
    const id = idp + "-title";
    const blk = b || {};
    const title = "What analysts say";
    const sub = "Brokerage and research views gathered from free sites and headlines" + (o.market === "US" ? " (US dollars)" : "");
    if (!blk.available) {
      return h("section", { class: "card az-card an-card", "aria-labelledby": id }, headOf(id, title, null, sub),
        unavailable(blk.reason, "Analyst views are"),
        sourcesList(blk.sources),
        h("p", { class: "az-small an-note" }, icon("shield"), h("span", { text: blk.note || NOTE })));
    }
    const ind = blk.indicator || {};
    const tone = ind.tone || "flat";
    const sm = blk.summary || {};
    const basis = ind.basis === "consensus"
      ? "Counted by " + (ind.source || "a site") + (ok(ind.named_n) ? " · " + ind.named_n + " found by name below" : "")
      : "From the analysts and brokerages found by name";
    const badge = ind.enough ? h("span", { class: "badge badge--up", text: (ok(blk.min_analysts) ? blk.min_analysts : 10) + "+ analysts" })
      : h("span", { class: "badge badge--plan", text: "Fewer than " + (ok(blk.min_analysts) ? blk.min_analysts : 10) + " analysts" });
    const covering = blk.covering || [];
    return h("section", { class: "card az-card an-card", "aria-labelledby": id }, [
      headOf(id, title, badge, sub),
      h("div", { class: "an-top" },
        h("div", { class: "an-ind" },
          h("div", { class: "an-ind__label az-tone--" + tone }, icon(tone === "up" ? "up" : tone === "down" ? "down" : "minus"), ind.label || "No views"),
          h("p", { class: "an-ind__text", text: ind.text || "" }),
          h("p", { class: "az-small", text: basis + "." }),
          stackBar(ind)),
        targetsBlock(blk.targets, money)),
      sm.text ? h("div", { class: "an-sum" },
        h("div", { class: "an-sum__head" }, h("h3", { class: "az-h3", text: "In short" }), engineChip(sm.engine, sm.reason, sm.model, "Analysts")),
        h("p", { class: "az-lede", text: sm.text })) : null,
      pointsCols(sm),
      consensusTable(blk.consensus, money),
      viewsTable(blk.views || [], blk.views_total || (blk.views || []).length, blk.targets, money, idp),
      covering.length ? h("p", { class: "az-small an-covering" }, h("b", { text: "Covered by (" + covering.length + "): " }), covering.join(", "), ". Nasdaq lists these firms; their individual calls are not all public.") : null,
      sourcesList(blk.sources),
      (blk.notes || []).length ? h("ul", { class: "az-notes" }, blk.notes.map((t) => h("li", { text: t }))) : null,
      h("p", { class: "az-small an-note" }, icon("shield"), h("span", { text: blk.note || NOTE })),
    ]);
  }

  window.NSEAnalysts = { finalCard, summaryCard, analystsCard, engineChip, NOTE, SUMMARY_NOTE, CONCLUSION_NOTE };
})();
