/* Rupee text for the Capital and Max loss fields. Plain ES2020, no DOM: app.js uses it and
   tests/test_server.py runs it under JavaScriptCore (jsc).
   parse() takes the forms nsetrader.picker.parse_money takes: "30000", "30,000", "2,500.50", "₹30,000",
   "Rs 30,000", "30k", "30K", "5L", "2.5 lakh", "1.5 lakhs", "5 lac", "1cr", "1.5 crore", "30 thousand".
   Anything else is an error (shown to the user), never silently stripped to its digits.
   US tab only: usd(x) -> "$1,234.56" (US digit grouping) and parseUsd() for "$10,000", "10k", "1.5m". */
(function (root) {
  "use strict";

  const WORDS = [["crore", 1e7], ["cr", 1e7], ["lakhs", 1e5], ["lakh", 1e5], ["lac", 1e5], ["l", 1e5],
    ["thousand", 1e3], ["k", 1e3]];
  const NUM = /^(\d+\.?\d*|\.\d+)$/;

  function clean(text) {
    let s = String(text == null ? "" : text).trim().toLowerCase();
    s = s.replace(/₹/g, "").replace(/[,_]/g, "").trim();
    s = s.replace(/^(rs\.?|inr|rupees?)\s*/, "").replace(/\s*(rupees?|rs\.?|inr)$/, "").trim();
    return s;
  }

  // -> {empty: true} | {ok: true, value, unit: word|null} | {ok: false, error}
  function parse(text) {
    const raw = String(text == null ? "" : text);
    if (!raw.trim()) return { empty: true, ok: false };
    let s = clean(raw);
    let mult = 1, unit = null;
    for (const [word, m] of WORDS) {
      if (s.length > word.length && s.endsWith(word)) {
        const head = s.slice(0, -word.length).trim();
        if (NUM.test(head)) { s = head; mult = m; unit = word; break; }
      }
    }
    if (!NUM.test(s)) {
      return { ok: false, error: "“" + raw.trim().slice(0, 24) + "” is not an amount in rupees: type digits like 30000 or 2500.50, or 30k, 5L, 2.5 lakh, 1cr." };
    }
    const v = Math.round(Number(s) * mult * 100) / 100;
    if (!isFinite(v)) return { ok: false, error: "That amount is too large." };
    return { ok: true, value: v, unit: unit };
  }

  const nf0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  const nf2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // the canonical text for a value: "30,000" or "2,500.50" (paise only when there are any)
  function format(v) {
    if (typeof v !== "number" || !isFinite(v)) return "";
    return Math.abs(v - Math.round(v)) < 0.005 ? nf0.format(Math.round(v)) : nf2.format(v);
  }

  // While typing: regroup plain digits ("250000" -> "2,50,000"), keep a decimal point and up to two
  // decimals as typed ("2,500." / "2,500.5"), and leave anything else (a "k" or "lakh" being typed,
  // a stray letter) exactly as it is. -> {text, caret}
  function typing(text, caret) {
    const raw = String(text == null ? "" : text);
    const pos = caret == null ? raw.length : caret;
    const plain = raw.replace(/,/g, "");
    const m = /^(\d*)(\.\d{0,2})?$/.exec(plain);
    if (!m || (!m[1] && !m[2])) return { text: raw, caret: pos };
    const intPart = m[1].replace(/^0+(?=\d)/, "");
    const out = (intPart ? nf0.format(Number(intPart)) : (m[2] ? "0" : "")) + (m[2] || "");
    // keep the caret after the same number of digits / decimal points
    let want = 0;
    for (let i = 0; i < Math.min(pos, raw.length); i++) if (/[\d.]/.test(raw[i])) want++;
    if (!intPart && m[2]) want++;                       // ".5" became "0.5"
    const zeros = m[1].length - m[1].replace(/^0+(?=\d)/, "").length;
    want = Math.max(0, want - zeros);
    let p = 0, seen = 0;
    while (p < out.length && seen < want) { if (/[\d.]/.test(out[p])) seen++; p++; }
    return { text: out, caret: p };
  }

  // ------------------------------------------------------------ US dollars (the "US stocks" tab only)
  const USD_WORDS = [["million", 1e6], ["mn", 1e6], ["m", 1e6], ["thousand", 1e3], ["k", 1e3]];
  // -> {empty: true} | {ok: true, value, unit} | {ok: false, error}: what nsetrader.us.engine.parse_money takes
  function parseUsd(text) {
    const raw = String(text == null ? "" : text);
    if (!raw.trim()) return { empty: true, ok: false };
    let s = raw.trim().toLowerCase().replace(/^us\s*/, "").replace(/\$/g, "").replace(/[,_]/g, "").trim();
    s = s.replace(/^(usd)\s*/, "").replace(/\s*(usd|dollars?)$/, "").trim();
    let mult = 1, unit = null;
    for (const [word, m] of USD_WORDS) {
      if (s.length > word.length && s.endsWith(word)) {
        const head = s.slice(0, -word.length).trim();
        if (NUM.test(head)) { s = head; mult = m; unit = word; break; }
      }
    }
    if (!NUM.test(s)) {
      return { ok: false, error: "“" + raw.trim().slice(0, 24) + "” is not an amount in dollars: type digits like 10000 or 2500.50, or 10k, 1.5m." };
    }
    const v = Math.round(Number(s) * mult * 100) / 100;
    if (!isFinite(v)) return { ok: false, error: "That amount is too large." };
    return { ok: true, value: v, unit: unit };
  }
  const us0 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
  const us2 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  // 1234.5 -> "$1,234.50"; dec 0 -> "$1,235"; never the rupee sign or Indian grouping
  function usd(x, dec) {
    if (typeof x !== "number" || !isFinite(x)) return "—";
    const f = dec === 0 ? us0 : us2;
    return (x < 0 ? "−" : "") + "$" + f.format(Math.abs(x));
  }
  // the canonical field text: "10,000" or "2,500.50"
  function formatUsd(v) {
    if (typeof v !== "number" || !isFinite(v)) return "";
    return Math.abs(v - Math.round(v)) < 0.005 ? us0.format(Math.round(v)) : us2.format(v);
  }

  root.NSEMoney = { parse: parse, format: format, typing: typing, parseUsd: parseUsd, usd: usd, formatUsd: formatUsd };
})(typeof window !== "undefined" ? window : globalThis);
