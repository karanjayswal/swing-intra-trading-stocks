#!/usr/bin/env python3
"""Rebuild the --mock answers of the "Analyze a stock" tab and of the first screen's SMC (no network).

    python3 app/mock/build_analysis.py

Writes into app/mock/ (DESIGN.md 10.3, 10.4 and 10.7):

  analysis_RELIANCE.json, analysis_M_and_M.json   the analysis result (GET /api/job/<id> -> result)
  analysis_ambiguous.json                         "tata motors": two NSE listings after the demerger
  chart_RELIANCE_{1d,60m,15m}.json, chart_M_and_M_{1d,60m,15m}.json
                                                  /api/chart answers: app/server.py's own chart_from_series()
                                                  on tests/fixtures/market (60m and 15m resampled from 5m)
  smc_<SYM>_<iv>.json                             the /api/chart?smc=1 addition {"drawables", "summary", ...}:
                                                  docs/research/smc_prototype.py run on exactly the bars of
                                                  that chart file, so the overlay sits on the candles
  smc_picks.json                                  the Pick "smc" block for every pick in pick_*.json (daily for
                                                  swing; 15m from the 5-minute chart plus daily for intraday)
  search_index.json                               the names /api/search ranks in mock mode
  odds_v_tables.json                              method V curves, so the mock answers a typed "+X% in H" exactly

Sources, all offline and real (captured 24 Nov 2026, NSE holiday; last session Mon 23 Nov):
  bars          tests/fixtures/market (Moneycontrol, 23 Nov filled from the NSE bhavcopy)
  odds          method V, the 12-year reference tables of docs/research/stock-analysis-method.md Appendix A
                (k = move / ATR%, linear interpolation between the tabulated k), base rates from its 1.6
  SMC           docs/research/smc_prototype.py (Engine, drawables, combine_bias), spec parameters
  fundamentals  RELIANCE: the Q2 FY27 integrated-filing XBRL (Q1 FY27 = half year minus Q2), the shareholding
                XBRL and master, allIndices sector P/E, corporate actions (dividend); FII / DII changes use the
                quarter-on-quarter moves of the stock page's trend block applied to NSE's levels (mock only;
                the real module reads the previous quarter's shareholding XBRL).
                M&M: trader-analyst's facts.py on tests/fixtures/skills/trader-analyst (5 quarters) and the
                worked scorecard of the method doc 2.4
  news          The Economic Times headlines and NSE filings: main() ends by running build_news_us.py --only analysis,
                which replaces the news block with nsetrader.newsscore.news() on tests/fixtures/news (ET captures)
                and the NSE announcement captures, and recomputes the verdict with that score
  calls         broker calls from the headline captures (tests/fixtures/stock/google-news), broker_calls_extracted.jsonl
  big money     NSE PIT, bulk / block CSVs of 23 Nov (no RELIANCE or M&M deal), fiidiiTradeReact
  outlook       build_outlook.py (run last): nsetrader.analyze.outlook_block on the samples' bars and blocks
  analysts      build_analysts.py (run before it): Trendlyne, StockAnalysis and Tickertape captures in tests/fixtures/analysts,
                plus the summary; it also writes us_analysis_AAPL.json

Educational tool, not investment advice.
"""

import datetime as dt
import gzip
import html
import importlib.util
import json
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
FIX = os.path.join(ROOT, "tests", "fixtures")
MARKET = os.path.join(FIX, "market")
STOCK = os.path.join(FIX, "stock")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(HERE))

import server  # noqa: E402  (app/server.py)
from nsetrader import data, indicators as ind, market, setups  # noqa: E402

IST = server.IST
GENERATED = "2026-11-24T10:00:00+05:30"
AS_OF = "2026-11-23T15:30:00+05:30"
CHART_BARS = {"1d": 260, "60m": 260, "15m": 300}
SMC_WINDOW = 130
DISCLAIMER = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. "
              "Probabilities are measured from past prices, not promises.")
EVIDENCE = ("SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance "
            "(see docs/research/smc-spec.md).")
HONESTY = "The probabilities come from price history only; the verdict adds the other pillars but never changes the odds."


def _load_proto():
    spec = importlib.util.spec_from_file_location("smc_prototype", os.path.join(ROOT, "docs", "research", "smc_prototype.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SMC = _load_proto()


def inr(x, dec=2):
    return market.format_inr(round(x, dec), dec)


def day(d):
    if isinstance(d, str):
        d = dt.date.fromisoformat(d[:10])
    return "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))


def r2(x):
    return None if x is None else round(float(x), 2)


def write(name, doc):
    with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1, allow_nan=False)
        f.write("\n")
    print("wrote", name)


# ------------------------------------------------------------------ method V (Appendix A)

K = [0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]
V = {  # H: kind: (shares at K in %, (k at 80%, 50%, 20%))
    1: {"up": ([71.0, 42.1, 24.0, 13.7, 4.9, 2.0, 1.0, 0.5, 0.2, 0.1, 0.0, 0.0, 0.0], (0.17, 0.42, 0.83)),
        "down": ([62.1, 36.7, 20.1, 10.8, 3.3, 1.3, 0.6, 0.3, 0.1, 0.0, 0.0, 0.0, 0.0], (0.08, 0.36, 0.75)),
        "close": ([31.8, 19.1, 11.1, 6.3, 2.2, 0.9, 0.4, 0.2, 0.1, 0.0, 0.0, 0.0, 0.0], (-0.44, 0.00, 0.48))},
    5: {"up": ([87.4, 73.0, 60.1, 48.9, 31.4, 19.6, 12.2, 7.7, 3.3, 1.5, 0.8, 0.2, 0.1], (0.38, 0.97, 1.98)),
        "down": ([81.8, 67.5, 54.4, 42.9, 25.8, 15.1, 8.7, 5.0, 1.8, 0.7, 0.4, 0.1, 0.0], (0.28, 0.84, 1.74)),
        "close": ([44.0, 36.7, 30.2, 24.3, 15.4, 9.5, 5.9, 3.7, 1.5, 0.7, 0.3, 0.1, 0.0], (-1.01, 0.06, 1.22))},
    10: {"up": ([91.5, 81.8, 72.5, 64.0, 48.7, 36.0, 26.2, 18.9, 9.9, 5.3, 2.9, 1.0, 0.4], (0.55, 1.45, 2.92)),
         "down": ([87.0, 76.6, 66.5, 57.2, 41.0, 28.6, 19.5, 13.0, 5.8, 2.7, 1.3, 0.4, 0.2], (0.42, 1.21, 2.47)),
         "close": ([47.8, 42.6, 37.5, 32.9, 24.7, 18.0, 13.0, 9.3, 4.7, 2.5, 1.3, 0.4, 0.2], (-1.40, 0.15, 1.84))},
    21: {"up": ([94.5, 88.3, 82.2, 76.4, 65.3, 54.8, 45.4, 37.2, 24.3, 15.6, 10.1, 4.3, 2.0], (0.84, 2.25, 4.44)),
         "down": ([90.9, 83.6, 76.2, 69.2, 56.1, 44.5, 34.6, 26.5, 15.0, 8.4, 4.7, 1.8, 0.8], (0.62, 1.75, 3.50)),
         "close": ([51.6, 48.0, 44.5, 41.1, 34.7, 28.8, 23.7, 19.2, 12.3, 7.8, 5.0, 2.1, 1.0], (-1.95, 0.36, 2.90))},
    63: {"up": ([97.3, 94.3, 91.2, 88.3, 82.4, 76.4, 70.5, 64.8, 53.7, 43.8, 35.4, 22.8, 14.7], (1.70, 4.36, 8.59)),
         "down": ([94.1, 89.4, 84.6, 80.0, 71.0, 62.7, 54.7, 47.4, 35.0, 25.2, 18.0, 9.2, 4.8], (1.00, 2.82, 5.69)),
         "close": ([56.5, 54.6, 52.7, 50.7, 47.0, 43.3, 39.7, 36.2, 29.7, 24.1, 19.5, 12.5, 8.0], (-3.01, 1.09, 5.89))},
}
HORIZONS = [("1d", 1, "1 day"), ("1w", 5, "1 week"), ("2w", 10, "2 weeks"), ("1m", 21, "1 month"), ("3m", 63, "3 months")]
GRID = {1: [1, 2, 3, 5], 5: [2, 3, 5, 8, 10], 10: [3, 5, 8, 10, 15], 21: [5, 8, 10, 15, 20], 63: [10, 15, 20, 30]}
CLOSE_GRID = {1: [0, 1], 5: [0, 2, 5], 10: [0, 3, 5], 21: [0, 5, 10], 63: [0, 10, 20]}
CASES = {1: 384000, 5: 383000, 10: 382000, 21: 380000, 63: 375000}


def curve(H, kind):
    vals, (q80, q50, q20) = V[H][kind]
    pts = list(zip(K, vals)) + [(q80, 80.0), (q50, 50.0), (q20, 20.0)]
    if kind != "close":
        pts.append((0.0, 100.0))
    pts.sort()
    out, lo = [], 101.0
    for k, s in pts:                      # keep it monotone (a share can only fall as k grows)
        lo = min(lo, s)
        out.append((k, lo))
    return out


def share(H, kind, k):
    pts = curve(H, kind)
    if k <= pts[0][0]:
        return pts[0][1] / 100.0
    for (k0, s0), (k1, s1) in zip(pts, pts[1:]):
        if k0 <= k <= k1:
            return (s0 + (s1 - s0) * (k - k0) / (k1 - k0 or 1)) / 100.0
    (k0, s0), (k1, s1) = pts[-2], pts[-1]   # past the table: log-linear from its last two points
    if s1 <= 0 or s0 <= 0:
        return 0.0
    return s1 * (s1 / s0) ** ((k - k1) / (k1 - k0)) / 100.0


def band(p):
    """Walk-forward reliability of V (method doc 1.7 item 8): within about 2 points below 50%, 3-9 points
    lower at 50-80%."""
    if p < 0.5:
        lo, hi = p - 0.02, p + 0.02
    elif p < 0.8:
        lo, hi = p - 0.09, p - 0.03
    else:
        lo, hi = p - 0.05, p
    return [round(max(0.0, lo), 3), round(min(1.0, hi), 3)]


def pct_word(p):
    v = round(p * 100)
    if p < 0.03:
        return "under 3%"
    if p > 0.97:
        return "over 97%"
    return "about %d%%" % v


def odds_block(name, atr_pct, c0, q_pct=5.0, q_h="1w"):
    hz = {k: (n, lab) for k, n, lab in HORIZONS}
    touch, close, down, conf = {}, {}, {}, {}
    for key, H, _lab in HORIZONS:
        grid = sorted(set(GRID[H] + ([q_pct] if key == q_h else [])))
        touch[key] = [{"pct": x, "p": round(share(H, "up", x / atr_pct), 3), "band": band(share(H, "up", x / atr_pct))}
                      for x in grid]
        down[key] = [{"pct": x, "p": round(share(H, "down", x / atr_pct), 3)} for x in GRID[H]]
        close[key] = [{"pct": x, "p": round(share(H, "close", x / atr_pct), 3)} for x in CLOSE_GRID[H]]
        q80, q50, q20 = V[H]["up"][1]
        conf[key] = {"80": round(atr_pct * q80, 1), "50": round(atr_pct * q50, 1), "20": round(atr_pct * q20, 1),
                     "dip_50": round(atr_pct * V[H]["down"][1][1], 1)}
    H, lab = hz[q_h]
    pt = share(H, "up", q_pct / atr_pct)
    pc = share(H, "close", q_pct / atr_pct)
    level = c0 * (1 + q_pct / 100.0)
    when = {"1d": "the next session", "1w": "the week", "2w": "the two weeks", "1m": "the month", "3m": "the three months"}[q_h]
    text = "%s chance of touching +%s%% (%s) within %s; %s of closing %s at or above it." % (
        pct_word(pt).capitalize(), _num(q_pct), inr(level), lab, pct_word(pc), when)
    return {
        "available": True, "method": "volatility-scaled pooled history (method V)", "atr_pct": round(atr_pct, 2),
        "close": c0, "as_of": AS_OF[:10],
        "horizons": [{"key": k, "sessions": n, "label": lab2, "cases": CASES[n]} for k, n, lab2 in HORIZONS],
        "touch_up": touch, "close_up": close, "touch_down": down, "confidence_upside": conf,
        "direction": {k: round(share(n, "close", 0.0), 3) for k, n, _ in HORIZONS},
        "query": {"pct": q_pct, "horizon": q_h, "p_touch": round(pt, 3), "p_close": round(pc, 3), "price": round(level, 2),
                  "band": band(pt), "cases": CASES[H], "text": text},
        "base_rate": {"label": "a typical NIFTY 50 stock", "touch_5pct_1w": 0.162, "upside_80_1w": 0.7,
                      "text": "A typical NIFTY 50 stock: about 16% for +5% within a week (2024-2026)."},
        "calibration": {"brier_skill_pct": {"touch_3pct_1w": 6.2, "touch_5pct_1w": 7.9}, "years": "2016-2026",
                        "stocks": 152,
                        "note": "When this method said 80%, it happened 79.9% of the time (1 week, 12 years)."},
        "notes": ["3-month numbers are probably optimistic: built from stocks that are still listed today.",
                  "No results date or board meeting is on NSE's calendar inside these horizons; a known result day "
                  "would make a move more likely than these numbers say.",
                  "Same tables for every NSE stock, scaled by %s's own volatility (ATR %s%% a day)." % (name, _num(round(atr_pct, 2)))],
    }


def _num(x):
    return ("%.2f" % x).rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


# ------------------------------------------------------------------ bars, charts and SMC

def fixture(sym, iv):
    return data.read_fixture(os.path.join(MARKET, data.fixture_filename(sym, iv)))


def series_for(sym, iv):
    if iv == "1d":
        return fixture(sym, "1d")
    return data.resample(fixture(sym, "5m"), iv)


def chart_doc(series, sym, iv):
    return server.chart_from_series(series, sym, iv, CHART_BARS[iv])


class Bars:
    """A Series-like view of a chart file's bars (engine input), so the SMC overlay uses exactly those bars."""

    def __init__(self, doc, iv):
        self.interval = iv
        t = []
        for b in doc["bars"]:
            if isinstance(b["time"], str):
                d = dt.date.fromisoformat(b["time"])
                t.append(int(dt.datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp()))
            else:
                t.append(int(b["time"]) - 19800)
        self.t = t
        self.o = [b["open"] for b in doc["bars"]]
        self.h = [b["high"] for b in doc["bars"]]
        self.l = [b["low"] for b in doc["bars"]]
        self.c = [b["close"] for b in doc["bars"]]
        self.v = [b["volume"] for b in doc["bars"]]

    def __len__(self):
        return len(self.t)


def run_engine(series, iv):
    return SMC.Engine(series, iv).run()


def tf_word(iv):
    return {"1d": "Daily", "60m": "60-minute", "15m": "15-minute"}[iv]


def dir_word(d):
    return "bullish" if d > 0 else "bearish" if d < 0 else "neutral"


def when_label(t, iv):
    if iv == "1d":
        return day(t)
    return "%s %s" % (day(t[:10]), t[11:16])


def tf_summary(st, iv):
    """The plain-language line of smc-spec 8.2 for one timeframe."""
    out = []
    lb = st["last_swing_break"]
    word = tf_word(iv)
    if st["bias"] and lb:
        out.append("%s structure %s since %s (%s %s %s)." % (
            word, dir_word(st["bias"]), when_label(lb["time"], iv), lb["kind"], "above" if lb["dir"] > 0 else "below",
            inr(lb["level"])))
    else:
        out.append("%s structure: no clear swing trend yet." % word)
    rng = st["dealing_range"]
    if rng and rng.get("zone"):
        z = rng["zone"]
        if z in ("premium", "discount"):
            out.append("%s is in the %s half of the %s - %s range." % (inr(st["close"]), z, inr(rng["low"]), inr(rng["high"])))
        elif z == "equilibrium":
            out.append("%s sits at the middle (equilibrium) of the %s - %s range." % (inr(st["close"]), inr(rng["low"]), inr(rng["high"])))
        else:
            out.append("%s is %s the %s - %s range." % (inr(st["close"]), z, inr(rng["low"]), inr(rng["high"])))
    if st["bull_ob"]:
        z = st["bull_ob"][0]
        out.append("Nearest bullish order block %s - %s (%s ATR below)." % (inr(z["bottom"]), inr(z["top"]), _num(abs(z["dist_atr"]))))
    elif st["bear_ob"]:
        z = st["bear_ob"][0]
        out.append("Nearest bearish order block %s - %s (%s ATR above)." % (inr(z["bottom"]), inr(z["top"]), _num(abs(z["dist_atr"]))))
    liq = []
    if st["ssl"]:
        q = st["ssl"][0]
        liq.append("Liquidity below: %s%s." % ("equal lows " if q["kind"] == "equal" else "", inr(q["level"])))
    if st["bsl"]:
        q = st["bsl"][0]
        liq.append("Above: %s%s." % ("equal highs " if q["kind"] == "equal" else "", inr(q["level"])))
    out += liq
    sw = st["recent_sweep"]
    if sw:
        out.append("%s %s swept %s." % ("Sell-side" if sw["side"] == "ssl" else "Buy-side", inr(sw["level"]), when_label(sw["time"], iv)))
    return " ".join(out)


def zone_list(lst):
    return [{"top": z["top"], "bottom": z["bottom"], "status": z["status"], "scope": z.get("scope"),
             "from_time": z["from_time"], "created_time": z["created_time"], "dist_atr": z["dist_atr"]} for z in lst]


def tf_block(st, iv):
    lb = st["last_swing_break"] or st["last_internal_break"]
    li = st["last_internal_break"]
    rng = st["dealing_range"] or {}
    return {
        "as_of": st["as_of"], "close": st["close"], "atr": st["atr"],
        "bias": dir_word(st["bias"]), "internal": dir_word(st["internal_trend"]),
        "structure": "%s swing structure, internal %s" % (dir_word(st["bias"]), dir_word(st["internal_trend"])),
        "last_event": ({"type": lb["kind"], "dir": "up" if lb["dir"] > 0 else "down", "time": lb["time"], "level": lb["level"],
                        "scope": lb["scope"], "bars_ago": lb["bars_ago"]} if lb else None),
        "last_internal_event": ({"type": li["kind"], "dir": "up" if li["dir"] > 0 else "down", "time": li["time"],
                                 "level": li["level"], "scope": "internal", "bars_ago": li["bars_ago"]} if li else None),
        "zones": {"bullish_ob": zone_list(st["bull_ob"]), "bearish_ob": zone_list(st["bear_ob"]),
                  "bullish_fvg": zone_list(st["bull_fvg"]), "bearish_fvg": zone_list(st["bear_fvg"])},
        "liquidity": {"buy_side": [{"level": q["level"], "kind": q["kind"], "dist_atr": q["dist_atr"]} for q in st["bsl"]],
                      "sell_side": [{"level": q["level"], "kind": q["kind"], "dist_atr": q["dist_atr"]} for q in st["ssl"]]},
        "premium_discount": ({"zone": rng.get("zone"), "eq": round(rng["equilibrium"], 2), "range": [rng["low"], rng["high"]],
                              "position": rng.get("position"), "ote": rng.get("ote")} if rng else None),
        "recent_sweep": st["recent_sweep"],
        "summary": tf_summary(st, iv),
    }


def smc_chart_extra(engine, iv, st=None):
    st = st or engine.state()
    return {"interval": iv, "drawables": SMC.drawables(engine, bars=SMC_WINDOW), "summary": tf_summary(st, iv),
            "bias": dir_word(st["bias"]), "evidence_note": EVIDENCE}


# ------------------------------------------------------------------ technical pillar

def technical(series, nifty, states):
    h, l, c, v = series.h, series.l, series.c, series.v
    n = len(c)
    e20, e50, e200 = (ind.ema(c, k) for k in (20, 50, 200))
    rsi = ind.rsi(c, 14)
    adx = ind.adx(h, l, c, 14)
    adx = adx[0] if isinstance(adx, tuple) else adx
    atr = ind.atr(h, l, c, 14)
    macd = ind.macd(c)
    hist = macd[2][-1] if isinstance(macd, tuple) else None
    last = c[-1]
    parts, signals = [], []
    t = (10 if last > e20[-1] else 0) + (10 if e20[-1] > e50[-1] else 0) + (10 if e50[-1] > e200[-1] else 0)
    trend = "up" if t >= 20 else "down" if t <= 10 and last < e200[-1] else "sideways"
    signals.append({"name": "Trend", "ok": t >= 20, "value": "Close %s %s EMA20 %s, EMA20 %s EMA50 %s, EMA50 %s EMA200 %s" % (
        inr(last), ">" if last > e20[-1] else "<", inr(e20[-1]), ">" if e20[-1] > e50[-1] else "<", inr(e50[-1]),
        ">" if e50[-1] > e200[-1] else "<", inr(e200[-1]))})
    parts.append(t)
    r = rsi[-1]
    m = 14 if 50 <= r <= 70 else 10 if 70 < r <= 75 else 8 if r > 75 else 8 if 45 <= r < 50 else 4 if r >= 30 else 8
    m += 6 if hist is not None and hist > 0 else 0
    signals.append({"name": "Momentum", "ok": 50 <= r <= 70 and (hist or 0) > 0,
                    "value": "RSI(14) %.1f%s; MACD histogram %s" % (r, " (stretched)" if r > 75 else " (oversold)" if r < 30 else "",
                                                                  "positive" if (hist or 0) > 0 else "negative")})
    parts.append(m)
    ret = (c[-1] / c[-64] - 1) * 100
    nret = (nifty.c[-1] / nifty.c[-64] - 1) * 100
    d = ret - nret
    rs = 15 if d > 5 else 10 if d > 0 else 5 if d > -5 else 0
    signals.append({"name": "Relative strength", "ok": d > 0,
                    "value": "63 sessions %+.1f%% vs NIFTY 50 %+.1f%% (%+.1f points)" % (ret, nret, d)})
    parts.append(rs)
    st = states["1d"]
    sm = (10 if st["bias"] > 0 else 5 if st["bias"] == 0 else 0) + (5 if st["internal_trend"] > 0 else 2 if st["internal_trend"] == 0 else 0)
    lb = st["last_swing_break"]
    if lb and lb["dir"] > 0 and lb["bars_ago"] <= 20:
        sm += 4
    z = (st["dealing_range"] or {}).get("zone")
    sm += {"discount": 4, "equilibrium": 2, "premium": 1}.get(z, 0) if st["bias"] > 0 else 0
    if st["recent_sweep"] and st["recent_sweep"]["side"] == "ssl":
        sm += 2
    sm = min(25, sm)
    signals.append({"name": "SMC structure", "ok": st["bias"] > 0,
                    "value": "Daily %s%s; %s of the dealing range" % (
                        dir_word(st["bias"]), (", %s %s %s" % (lb["kind"], "up" if lb["dir"] > 0 else "down", day(lb["time"]))) if lb else "",
                        z or "no position")})
    parts.append(sm)
    up = sum(v[i] for i in range(n - 20, n) if c[i] >= c[i - 1])
    dn = sum(v[i] for i in range(n - 20, n) if c[i] < c[i - 1]) or 1
    ratio = up / dn
    vol = 10 if ratio >= 1.2 else 5 if ratio >= 0.8 else 0
    signals.append({"name": "Volume", "ok": ratio >= 1.2, "value": "20-day up / down volume %.2f" % ratio})
    parts.append(vol)
    score = int(round(sum(parts)))
    label = "Bullish" if score >= 60 else "Bearish" if score <= 40 else "Leaning bullish" if score >= 55 else "Leaning bearish" if score <= 45 else "Neutral"
    piv_lo = [p for _ci, _j, p in ind.swing_points(l[-250:], 5, 5, "low") if p < last]
    piv_hi = [p for _ci, _j, p in ind.swing_points(h[-250:], 5, 5, "high") if p > last]
    support = [{"price": p, "basis": "swing low"} for p in sorted(set(piv_lo), reverse=True)[:2]]
    resistance = [{"price": p, "basis": "swing high"} for p in sorted(set(piv_hi))[:2]]
    hi52 = max(h[-250:])
    if all(abs(x["price"] - hi52) > 0.01 for x in resistance):
        resistance.append({"price": hi52, "basis": "52-week high"})
    found = setups.detect_swing_at(series, -1, index=nifty)
    sets = [{"id": s.id, "label": s.label, "entry": s.entry, "stop": s.stop, "ta_target": s.ta_target,
             "entry_type": s.entry_type, "score": round(s.score), "valid_until": s.valid_until} for s in found[:2]]
    return {
        "available": True, "score": score, "label": label, "trend": trend, "signals": signals,
        "parts": {"trend": parts[0], "momentum": parts[1], "relative_strength": parts[2], "smc": parts[3], "volume": parts[4]},
        "indicators": {"rsi14": round(r, 1), "adx14": round(adx[-1], 1) if adx[-1] is not None else None,
                       "ema20": round(e20[-1], 2), "ema50": round(e50[-1], 2), "ema200": round(e200[-1], 2),
                       "atr14": round(atr[-1], 2), "macd_hist": round(hist, 2) if hist is not None else None},
        "levels": {"support": support, "resistance": resistance},
        "setups": sets,
    }


# ------------------------------------------------------------------ verdict

WEIGHTS = {"1d": (0.55, 0.20, 0.15, 0.10), "1w": (0.55, 0.20, 0.15, 0.10), "2w": (0.50, 0.20, 0.15, 0.15),
           "1m": (0.40, 0.15, 0.20, 0.25), "3m": (0.25, 0.10, 0.25, 0.40)}


def verdict(scores, horizon, conflict=None):
    names = ("technical", "news", "big_money", "fundamentals")
    w = dict(zip(names, WEIGHTS[horizon]))
    have = {k: s for k, s in scores.items() if s is not None}
    tot = sum(w[k] for k in have)
    overall = sum(w[k] * have[k] for k in have) / tot
    side = 1 if overall > 50 else -1 if overall < 50 else 0
    same = 0.0
    for k, s in have.items():
        d = 1 if s >= 55 else -1 if s <= 45 else 0
        same += w[k] * (1.0 if d == side and d != 0 else 0.5 if d == 0 else 0.0)
    agreement = int(round(abs(overall - 50) * 2 * (same / tot) * (tot / sum(w.values()))))
    label = "Bullish" if overall >= 60 else "Bearish" if overall <= 40 else "Neutral"
    lean = " (leaning bullish)" if 55 <= overall < 60 else " (leaning bearish)" if 40 < overall <= 45 else ""
    level = "Low" if agreement < 35 else "Medium" if agreement <= 65 else "High"
    pillars = {k: {"score": scores.get(k), "weight": w[k], "weight_used": round(w[k] / tot, 3) if k in have else 0.0}
               for k in names}
    text = "Overall: %s%s · agreement %s (%d/100). Weighted for %s: technical %d%%, news %d%%, big money %d%%, fundamentals %d%%." % (
        label, lean, level, agreement, {"1d": "1 day", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months"}[horizon],
        w["technical"] * 100, w["news"] * 100, w["big_money"] * 100, w["fundamentals"] * 100)
    if conflict:
        text += " " + conflict
    return {"label": label, "lean": lean.strip(" ()") or None, "overall": round(overall, 1), "agreement": agreement,
            "agreement_label": level, "horizon": horizon, "pillars": pillars, "text": text, "honesty": HONESTY,
            "footnote": "These four readings describe the stock. They do not change the chances in “How far could it go?”: "
                        "we found no evidence that they add to them.",
            "agreement_help": "Agreement measures how strongly and consistently the four readings point the same way. "
                              "It is not a probability and has not been shown to predict returns."}


# ------------------------------------------------------------------ news fixtures

def rss_items(path):
    x = open(path, encoding="utf-8").read()
    out = {}
    for it in re.findall(r"<item>(.*?)</item>", x, re.S):
        title = html.unescape(re.search(r"<title>(.*?)</title>", it, re.S).group(1))
        link = re.search(r"<link>(.*?)</link>", it, re.S).group(1).strip()
        pub = re.search(r"<pubDate>(.*?)</pubDate>", it, re.S).group(1)
        src = re.search(r"<source[^>]*>(.*?)</source>", it, re.S)
        when = dt.datetime.strptime(pub, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=dt.timezone.utc).astimezone(IST)
        out[title] = {"link": link, "published": when.isoformat(timespec="seconds"),
                      "source": html.unescape(src.group(1)) if src else ""}
    return out


def news_item(feeds, title_start, sentiment, tags, story, *, why=None, unconfirmed=False, weight=None):
    for title, it in feeds.items():
        if title.startswith(title_start):
            src = it["source"]
            clean = title[: -len(" - " + src)] if src and title.endswith(" - " + src) else re.sub(r"\s+-\s+[^-]+$", "", title)
            label = "positive" if sentiment >= 1 else "negative" if sentiment <= -1 else "neutral"
            d = {"title": clean, "source": it["source"], "url": it["link"], "published": it["published"],
                 "sentiment": sentiment, "label": label, "tags": tags, "story": story}
            if why:
                d["why"] = why
            if unconfirmed:
                d["unconfirmed"] = True
            if weight is not None:
                d["source_weight"] = weight
            return d
    raise SystemExit("headline not in the fixtures: %r" % title_start)


def stories(items):
    by = {}
    for it in items:
        by.setdefault(it["story"], []).append(it)
    for members in by.values():
        if len(members) > 1:
            for m in members:
                m["outlets"] = len(members)
    return len(by)


# ------------------------------------------------------------------ RELIANCE

def build_reliance():
    sym = "RELIANCE.NS"
    daily = series_for(sym, "1d")
    nifty = fixture("NIFTY 50", "1d")
    charts, engines, states, draw = {}, {}, {}, {}
    for iv in ("1d", "60m", "15m"):
        s = series_for(sym, iv)
        doc = chart_doc(s, sym, iv)
        charts[iv] = doc
        eng = run_engine(Bars(doc, iv), iv)
        engines[iv] = eng
        states[iv] = eng.state()
        extra = smc_chart_extra(eng, iv, states[iv])
        draw[iv] = extra["drawables"]
        write(server.mock_chart_name(sym, iv), doc)
        write(smc_file(sym, iv), dict(extra, symbol=sym))
    c0, prev = daily.c[-1], daily.c[-2]
    atr_pct = ind.atr(daily.h, daily.l, daily.c, 14)[-1] / c0 * 100
    hi52, lo52 = max(daily.h[-250:]), min(daily.l[-250:])
    tech = technical(daily, nifty, states)
    smc = smc_result(states, draw)
    tech["summary"] = tech_summary("Reliance Industries", tech, smc)

    shares_cr = 13532538722 / 1e7
    q2 = {"period": "Q2 FY27", "end": "2026-09-30", "revenue_cr": 332861, "ebitda_cr": 38613 + 8481 + 15315 - 5793,
          "pbt_cr": 38613, "net_profit_cr": 25548, "eps": round(25548 / shares_cr, 2), "rev_yoy_pct": 28.6,
          "profit_yoy_pct": None, "filed": "2026-10-30", "derived": False,
          "url": "https://nsearchives.nseindia.in/corporate/xbrl/INTEGRATED_FILING_INDAS_1750537_30102026093254_WEB.xml"}
    q1 = {"period": "Q1 FY27", "end": "2026-06-30", "revenue_cr": 644711 - 332861,
          "ebitda_cr": (69243 - 38613) + (16818 - 8481) + (30415 - 15315) - (12343 - 5793), "pbt_cr": 69243 - 38613,
          "net_profit_cr": 46494 - 25548, "eps": round((46494 - 25548) / shares_cr, 2), "rev_yoy_pct": None,
          "profit_yoy_pct": None, "filed": "2026-10-30", "derived": True,
          "note": "half year to 30 Sep minus Q2 (from the same filing)"}
    for q in (q2, q1):
        q["ebitda_margin_pct"] = round(q["ebitda_cr"] / q["revenue_cr"] * 100, 1)
        q["net_margin_pct"] = round(q["net_profit_cr"] / q["revenue_cr"] * 100, 1)
    eps_ttm = 60.68
    fund = {
        "available": True, "score": 68, "coverage": {"points": 65, "of": 100}, "label": "Fair", "basis": "consolidated",
        "quarters": [q2, q1],
        "ttm": {"revenue_cr": None, "net_profit_cr": 82110, "eps": eps_ttm, "eps_filed_sum": 60.68},
        "valuation": {"pe": round(c0 / eps_ttm, 1), "pb": round(c0 / 697.9, 2), "eps_ttm": eps_ttm, "bvps": 697.9,
                      "roe_pct": 8.7, "de": 0.41, "net_debt_equity": 0.22, "interest_cover": 5.6,
                      "mcap_cr": int(round(c0 * shares_cr)), "div_yield_pct": round(6 / c0 * 100, 2),
                      "dividend_12m": 6.0, "sector_index": "NIFTY OIL & GAS", "sector_pe": 9.84, "sector_pb": 1.39,
                      "nifty_pe": 20.65, "as_of": "2026-09-30"},
        "shareholding": {"available": True, "as_of": "2026-09-30", "promoter": 50.44, "fii": 16.67, "dii": 21.72, "mf": 10.31,
                         "insurance": 9.47, "retail": 7.24, "public": 49.56, "holders": 5072457, "pledged_pct": 0.0,
                         "history": [{"date": "2026-09-30", "promoter": 50.44, "fii": 16.67, "dii": 21.72},
                                     {"date": "2026-06-30", "promoter": 50.48, "fii": 17.17, "dii": 21.18},
                                     {"date": "2026-03-31", "promoter": 50.0},
                                     {"date": "2025-12-31", "promoter": 50.01},
                                     {"date": "2025-09-30", "promoter": 50.01}],
                         "qoq": {"promoter": -0.04, "fii": -0.5, "dii": 0.54, "mf": None},
                         "note": "Promoter % moved from 50.48% to 50.44% because depository receipts were converted into shares; the promoters' share count did not change (company note)."},
        "items": [
            {"pillar": "Growth", "item": "Revenue YoY", "points": 8, "of": 8, "text": "Revenue +28.6% on the same quarter a year earlier (Q2 FY27)."},
            {"pillar": "Growth", "item": "Net profit YoY", "points": None, "of": 8, "text": "Year-earlier quarter's profit not read: not scored."},
            {"pillar": "Profitability", "item": "ROE", "points": 2, "of": 10, "text": "ROE 8.7% (TTM net profit ₹82,110 crore ÷ owners' equity ₹9,44,404 crore)."},
            {"pillar": "Earnings quality", "item": "Cash flow vs profit", "points": 8, "of": 8, "text": "Half-year operating cash flow ₹93,055 crore = 2.00 × net profit."},
            {"pillar": "Earnings quality", "item": "One-offs", "points": 4, "of": 4, "text": "No exceptional items; other income 15% of profit before tax."},
            {"pillar": "Earnings quality", "item": "Profit vs PBT", "points": 3, "of": 3, "text": "Net profit below profit before tax (no tax-credit boost)."},
            {"pillar": "Balance sheet", "item": "Net debt / equity", "points": 8, "of": 10, "text": "Net debt ₹2,03,229 crore = 0.22 × equity."},
            {"pillar": "Balance sheet", "item": "Interest cover", "points": 3, "of": 5, "text": "Interest cover 5.6 × ((PBT + finance costs) ÷ finance costs)."},
            {"pillar": "Valuation", "item": "P/E vs sector", "points": 2, "of": 10, "text": "P/E %.1f (%s / TTM EPS ₹60.68) vs NIFTY OIL & GAS P/E 9.84 (%.2f ×)." % (c0 / eps_ttm, inr(c0), c0 / eps_ttm / 9.84)},
            {"pillar": "Ownership", "item": "Promoter change", "points": 2, "of": 3, "text": "Promoters 50.44% (50.48% in June): within ±0.25 points."},
            {"pillar": "Ownership", "item": "Pledge", "points": 4, "of": 4, "text": "No promoter shares pledged."},
        ],
        "reasons": ["Revenue +28.6% on the same quarter a year earlier (Q2 FY27, consolidated).",
                    "Half-year operating cash flow ₹93,055 crore = 2.00 × net profit.",
                    "Net debt ₹2,03,229 crore = 0.22 × equity; interest cover 5.6 ×.",
                    "ROE 8.7%: low for the size of the balance sheet.",
                    "P/E %.1f vs NIFTY OIL & GAS P/E 9.84: the sector index is mostly refiners and PSU oil companies; "
                    "the NIFTY 50 trades at 20.65." % (c0 / eps_ttm)],
        "warnings": ["Coverage 65 of 100 points: only Q2 FY27 and the half year were read in this sample, so profit growth, "
                     "TTM revenue and the margin trend are not scored."],
        "links": [{"label": "Q2 FY27 results (XBRL)", "url": q2["url"]},
                  {"label": "Shareholding 30 Sep 2026 (XBRL)", "url": "https://nsearchives.nseindia.in/corporate/xbrl/SHP_1742991_21102026042504_WEB.xml"}],
        "sources": ["NSE integrated filing (XBRL)", "NSE shareholding pattern", "NSE allIndices", "NSE corporate actions"],
    }

    feeds = {}
    feeds.update(rss_items(os.path.join(FIX, "skills", "trader-news", "google-RELIANCE.xml")))
    feeds.update(rss_items(os.path.join(STOCK, "google-news", "gn_RELIANCE_target.xml")))
    items = [
        news_item(feeds, "Reliance Industries stock faces Macquarie downgrade", -2.0, ["analyst", "rating"], 1,
                  why="“downgrade” and “target cut” (analyst, -2)", weight=0.5),
        news_item(feeds, "Reliance (NSEI:RELIANCE) Stock Seems Overvalued", -1.5, ["analyst"], 2,
                  why="“overvalued” (-1.5); aggregator, half weight", weight=0.5),
        news_item(feeds, "Weekly Recap: Biogas investment", 0.0, ["deal"], 3, why="no stated price reaction", weight=0.5),
        news_item(feeds, "Reliance Industries promoters buy 4.26 lakh shares", 3.1, ["people", "ownership"], 4,
                  why="“promoters buy” (+2), “stock up 14%” (+1.5, second clause)"),
        news_item(feeds, "Reliance Industries Promoters Buy 4.26 Lakh Shares", 3.1, ["people", "ownership"], 4,
                  why="same story, second outlet"),
        news_item(feeds, "RIL Target Price Rs 1,696", 1.5, ["analyst"], 5, why="“47% upside” (analyst, +1.5)", weight=0.5),
        news_item(feeds, "Reliance Industries share rebound is not over yet", 1.5, ["analyst"], 6,
                  why="target ₹1,675 named by JPMorgan (+1.5)"),
        news_item(feeds, "Reliance Share Price Target: JPMorgan", 1.5, ["analyst"], 6, why="same story", weight=0.5),
        news_item(feeds, "Reliance Industries shares: After 13% surge", 1.5, ["analyst"], 6, why="same story"),
        news_item(feeds, "Reliance Industries on course for longest winning streak", 1.5, ["price"], 7,
                  why="“winning streak” (+1.5); narrates the price move, so weight 0.3"),
        news_item(feeds, "AstraZeneca Pharma India Signs Healthcare LoI", 1.0, ["deal"], 8, why="“LoI” (+1, partner deal)"),
        news_item(feeds, "Reliance Industries NSE:RELIANCE JM Financial Conference", 0.0, ["analyst meet"], 9,
                  why="procedural (investor meeting)", weight=0.5),
        news_item(feeds, "RIL shares jump 6%, add Rs 86,400 crore in m-cap", 2.0, ["analyst", "price"], 10,
                  why="“jump 6%” (+1.5), “58% upside” (+2)"),
        news_item(feeds, "RIL shares surge 8%: Why Jefferies sees 47% upside", 1.5, ["analyst", "price"], 10,
                  why="“surge 8%”, “47% upside”; “Nomura cuts target” in the second clause"),
        news_item(feeds, "RIL share price: Can Mukesh Ambani's Reliance Industries deliver 46% returns?", 0.75, ["analyst"], 11,
                  why="“retains BUY” (+1.5), halved: a question headline"),
    ]
    n_st = stories(items)
    items.sort(key=lambda x: x["published"], reverse=True)
    news = {"available": True, "score": 56, "label": "Mildly positive", "stories": n_st, "items_count": len(items), "days": 30,
            "items": items, "upcoming": [],
            "upcoming_note": "No board meeting or results date filed with NSE yet.",
            "summary": "%d stories in the last 30 days, mildly positive: the promoters bought 4.26 lakh shares on the open "
                       "market (Fri 20 Nov) and JPMorgan and Religare published targets above ₹1,670; against that, Macquarie "
                       "downgraded the stock (Mon 23 Nov) and one valuation piece calls it overvalued." % n_st,
            "sources": ["The Economic Times", "NSE announcements (official filings)"],
            "note": "Headlines are leads, not facts: open the story before acting on it. Price-narration headlines count less."}

    calls = [
        {"broker": "Macquarie", "rating": "Downgrade", "stance": "downgrade", "target": None, "upside_pct": None, "quoted_upside_pct": None,
         "date": "2026-11-23", "action": "downgrade, target cut", "title": "Reliance Industries stock faces Macquarie downgrade and target cut",
         "source": "ad-hoc-news.de", "url": feeds_link(feeds, "Reliance Industries stock faces Macquarie")},
        {"broker": "Religare", "rating": None, "stance": "buy", "target": 1696.0, "upside_pct": round((1696 / c0 - 1) * 100, 1),
         "quoted_upside_pct": 47.0, "date": "2026-11-20", "title": "RIL Target Price Rs 1,696: Why Religare Sees 47% Upside",
         "source": "Univest", "url": feeds_link(feeds, "RIL Target Price Rs 1,696")},
        {"broker": "JPMorgan", "rating": "Overweight", "stance": "buy", "target": 1675.0, "upside_pct": round((1675 / c0 - 1) * 100, 1),
         "quoted_upside_pct": 23.0, "date": "2026-11-19",
         "title": "Reliance Industries share rebound is not over yet, says JPMorgan. Target price set at Rs 1,675",
         "source": "The Economic Times", "url": feeds_link(feeds, "Reliance Industries share rebound is not over yet")},
        {"broker": "Goldman Sachs", "rating": "Buy", "stance": "buy", "target": None, "upside_pct": None, "quoted_upside_pct": 58.0,
         "date": "2026-11-02", "title": "RIL shares jump 6%, add Rs 86,400 crore in m-cap; Goldman Sachs sets highest target, sees 58% upside",
         "source": "Business Today", "url": feeds_link(feeds, "RIL shares jump 6%")},
        {"broker": "Jefferies", "rating": "Buy", "stance": "buy", "target": None, "upside_pct": None, "quoted_upside_pct": 47.0,
         "date": "2026-11-02", "title": "RIL shares surge 8%: Why Jefferies sees 47% upside but Nomura cuts target by 7%",
         "source": "The Financial Express", "url": feeds_link(feeds, "RIL shares surge 8%")},
        {"broker": "Nuvama", "rating": "Buy", "stance": "buy", "target": None, "upside_pct": None, "quoted_upside_pct": 46.0,
         "date": "2026-11-01", "title": "RIL share price: Can Mukesh Ambani's Reliance Industries deliver 46% returns? Nuvama retains BUY rating, revises target price",
         "source": "ET Now", "url": feeds_link(feeds, "RIL share price: Can Mukesh")},
    ]
    tg = sorted(x["target"] for x in calls if x["target"])
    med = (tg[len(tg) // 2] if len(tg) % 2 else (tg[len(tg) // 2 - 1] + tg[len(tg) // 2]) / 2)
    pit = json.load(open(os.path.join(STOCK, "nse-pit", "pit_RELIANCE_nodate.json")))["data"]
    insider = []
    for row in pit[:4]:
        d = dt.datetime.strptime(row["acqfromDt"], "%d-%b-%Y").date()
        insider.append({"date": d.isoformat(), "person": row["acqName"].title(), "category": row["personCategory"],
                        "type": row["tdpTransactionType"], "mode": row["acqMode"], "shares": int(row["secAcq"]),
                        "value": float(row["secVal"]), "counts": False,
                        "why": "off-market / relative: not counted" if row["acqMode"] != "Market Purchase" else ""})
    big = {
        "available": True, "score": 60, "label": "Supportive", "coverage": {"sources": 3, "of": 4},
        "broker_calls": calls,
        "consensus": {"n": len(calls), "buy": 5, "hold": 0, "sell": 0, "other": 1, "median_target": med,
                      "upside_pct": round((med / c0 - 1) * 100, 1), "targets": len(tg), "window_days": 30,
                      "note": "From headlines in the last 30 days, not a full analyst consensus."},
        "holdings_change": {"quarter": "Sep 2026", "fii_qoq": -0.5, "dii_qoq": 0.54, "mf_qoq": None, "promoter_qoq": -0.04,
                            "pledged_pct": 0.0,
                            "text": "Domestic institutions raised their stake by 0.54 points to 21.72% in the September quarter; "
                                    "foreign investors cut by 0.50 points to 16.67%."},
        "deals": [], "deals_coverage": "latest session (Mon 23 Nov) plus the app's own log since 23 Nov 2026",
        "deals_note": "No bulk or block deal in RELIANCE recorded since 23 Nov 2026.",
        "insider": insider,
        "insider_note": "As filed on NSE (SEBI PIT); the feed looks incomplete for 2025-26, so few rows are not evidence of no trades. "
                        "Only market purchases and sales by promoters, directors and key staff count.",
        "insider_news": "Headlines say the promoters bought 4.26 lakh shares on the open market (Fri 20 Nov); NSE's insider feed "
                        "does not show that filing yet.",
        "sast": [], "sast_note": "No SAST (Regulation 29) disclosures in NSE's latest 20.",
        "fii_dii_market": {"date": "2026-11-23", "fii_net_cr": 5672.99, "dii_net_cr": -2760.12},
        "reasons": ["5 of 6 brokerage calls in the headlines are positive; Macquarie downgraded on Mon 23 Nov.",
                    "Median of the 2 rupee targets ₹%s (%+.1f%% from %s)." % (market.format_indian(med, 2), (med / c0 - 1) * 100, inr(c0)),
                    "Domestic institutions +0.54 points, foreign investors -0.50 points in the September quarter.",
                    "No promoter pledge; no bulk or block deal recorded."],
    }

    pillar = {"technical": tech["score"], "news": news["score"], "big_money": big["score"], "fundamentals": fund["score"]}
    ver = verdict(pillar, "1w")
    od = odds_block("Reliance Industries", atr_pct, c0)
    doc = {
        "ok": True, "kind": "analysis", "generated_at": GENERATED, "query": "reliance", "symbol": sym,
        "name": "Reliance Industries Ltd.", "industry": "Oil Gas & Consumable Fuels", "isin": "INE002A01018",
        "alternatives": [{"symbol": "RELINFRA.NS", "name": "Reliance Infrastructure Limited"},
                         {"symbol": "RPOWER.NS", "name": "Reliance Power Limited"}],
        "price": price_block(daily, c0, prev, hi52, lo52),
        "market": market_status(),
        "odds": od, "technical": tech, "smc": smc, "fundamentals": fund, "news": news, "big_money": big, "verdict": ver,
        "warnings": ["Macquarie downgraded the stock on Mon 23 Nov, the last session before this analysis.",
                     "NSE is closed today (Prakash Gurpurb). Prices are the Mon 23 Nov close; the next session is Wed 25 Nov."],
        "data": data_block(fund_s=21.4),
        "disclaimer": DISCLAIMER,
    }
    write("analysis_RELIANCE.json", doc)
    return doc


def feeds_link(feeds, start):
    for t, it in feeds.items():
        if t.startswith(start):
            return it["link"]
    raise SystemExit("no link for %r" % start)


def price_block(daily, c0, prev, hi52, lo52):
    return {"last": c0, "prev_close": prev, "change": round(c0 - prev, 2), "change_pct": round((c0 / prev - 1) * 100, 2),
            "as_of": AS_OF, "high_52w": hi52, "low_52w": lo52, "from_52w_high_pct": round((c0 / hi52 - 1) * 100, 1),
            "position_52w": round((c0 - lo52) / (hi52 - lo52), 3), "provider": "moneycontrol", "delayed": True,
            "spark": [r2(x) for x in daily.c[-60:]]}


def market_status():
    with open(os.path.join(HERE, "status_holiday.json"), encoding="utf-8") as f:
        st = json.load(f)
    return {k: st.get(k) for k in ("now", "date", "state", "holiday_name", "next_open", "next_session_date", "flat_by")}


def data_block(fund_s):
    return {"providers": ["moneycontrol", "nse"], "delayed": True, "as_of": AS_OF,
            "notes": ["Sample analysis from real data captured on 24 Nov 2026 (NSE holiday); last session Mon 23 Nov.",
                      "Daily, 60-minute and 15-minute bars from Moneycontrol (60m and 15m built from 5-minute bars).",
                      "Results, shareholding, insider and deal data from NSE; headlines from The Economic Times, filings from NSE."],
            "timings_s": {"search": 0.01, "prices": 1.8, "technical": 0.05, "smc": 0.6, "odds": 0.01,
                          "fundamentals": fund_s, "news": 2.4, "big_money": 3.1, "verdict": 0.01}}


def smc_file(sym, iv):
    return server.mock_chart_name(sym, iv).replace("chart_", "smc_", 1)


def smc_result(states, draw):
    comb = SMC.combine_bias(states)
    first = states["1d"]
    parts = [tf_summary(first, "1d")]
    for iv in ("60m", "15m"):
        st = states[iv]
        lb = st["last_swing_break"]
        parts.append("%s: %s%s." % (tf_word(iv), dir_word(st["bias"]),
                                    (" (%s %s %s)" % (lb["kind"], "up" if lb["dir"] > 0 else "down", when_label(lb["time"], iv))) if lb else ""))
    return {"available": True,
            "bias": {"combined": dir_word(1 if comb["score"] > 0.2 else -1 if comb["score"] < -0.2 else 0),
                     "1d": dir_word(states["1d"]["bias"]), "60m": dir_word(states["60m"]["bias"]),
                     "15m": dir_word(states["15m"]["bias"]), "score": comb["score"], "label": comb["label"],
                     "aligned": comb["aligned"]},
            "timeframes": {iv: tf_block(states[iv], iv) for iv in ("1d", "60m", "15m")},
            "drawables": draw, "summary": " ".join(parts), "evidence_note": EVIDENCE}


def tech_summary(name, tech, smc):
    ind_ = tech["indicators"]
    return "%s: %s. RSI %.1f, ADX %s. SMC: %s (%s). Support %s, resistance %s." % (
        name, {"up": "uptrend", "down": "downtrend", "sideways": "no clear trend"}[tech["trend"]], ind_["rsi14"],
        ind_["adx14"], smc["bias"]["label"], ", ".join("%s %s" % (k, smc["bias"][k]) for k in ("1d", "60m", "15m")),
        inr(tech["levels"]["support"][0]["price"]) if tech["levels"]["support"] else "—",
        inr(tech["levels"]["resistance"][0]["price"]) if tech["levels"]["resistance"] else "—")


# ------------------------------------------------------------------ M&M

def mm_quarters():
    out = subprocess.run([sys.executable, os.path.join(ROOT, ".claude", "skills", "trader-analyst", "facts.py"), "M&M.NS",
                          "--offline", os.path.join(FIX, "skills", "trader-analyst"), "--quarters", "5", "--json",
                          "--no-filings", "--now", "2026-11-24 10:00"], capture_output=True, text=True, check=True, cwd=ROOT)
    res = json.loads(out.stdout)[0]["result"]
    rows = []
    for r in res["rows"]:
        rows.append({"period": r["fiscal"], "end": r["end"], "revenue_cr": round(r["revenue"] / 1e7),
                     "ebitda_cr": round(r["operating_income"] / 1e7), "pbt_cr": round(r["pbt"] / 1e7),
                     "net_profit_cr": round(r["net_income"] / 1e7), "eps": r["eps_diluted"], "rev_yoy_pct": r["revenue_yoy"],
                     "profit_yoy_pct": r["net_income_yoy"], "ebitda_margin_pct": r["operating_margin"],
                     "net_margin_pct": r["net_margin"], "filed": r["filed"], "derived": r["derived"], "url": r["url"]})
    return rows, res.get("ttm") or {}


def build_mm():
    sym = "M&M.NS"
    daily = series_for(sym, "1d")
    nifty = fixture("NIFTY 50", "1d")
    states, draw = {}, {}
    for iv in ("1d", "60m", "15m"):
        s = series_for(sym, iv)
        doc = chart_doc(s, sym, iv)
        eng = run_engine(Bars(doc, iv), iv)
        states[iv] = eng.state()
        extra = smc_chart_extra(eng, iv, states[iv])
        draw[iv] = extra["drawables"]
        write(server.mock_chart_name(sym, iv), doc)
        write(smc_file(sym, iv), dict(extra, symbol=sym))
    c0, prev = daily.c[-1], daily.c[-2]
    atr_pct = ind.atr(daily.h, daily.l, daily.c, 14)[-1] / c0 * 100
    hi52, lo52 = max(daily.h[-250:]), min(daily.l[-250:])
    tech = technical(daily, nifty, states)
    smc = smc_result(states, draw)
    tech["summary"] = tech_summary("Mahindra & Mahindra", tech, smc)
    rows, ttm = mm_quarters()
    eps_ttm, shares_cr = 155.88, 124.35
    q = rows[0]
    fund = {
        "available": True, "score": 69, "coverage": {"points": 90, "of": 100}, "label": "Fair", "basis": "consolidated",
        "quarters": rows,
        "ttm": {"revenue_cr": round(sum(r["revenue_cr"] for r in rows[:4])), "net_profit_cr": 19385, "eps": eps_ttm,
                "eps_filed_sum": 172.66},
        "valuation": {"pe": round(c0 / eps_ttm, 1), "pb": None, "eps_ttm": eps_ttm, "bvps": None, "roe_pct": 19.8,
                      "de": None, "net_debt_equity": 1.44, "interest_cover": 3.6, "mcap_cr": int(round(c0 * shares_cr)),
                      "div_yield_pct": None, "sector_index": "NIFTY AUTO", "sector_pe": 31.1, "sector_pb": 4.45,
                      "nifty_pe": 20.65, "as_of": q["end"]},
        "shareholding": {"available": False, "reason": "The shareholding pattern was not read for this sample."},
        "items": [
            {"pillar": "Growth", "item": "Revenue YoY", "points": 8, "of": 8, "text": "Revenue %+.1f%% on the same quarter a year earlier (%s)." % (q["rev_yoy_pct"], q["period"])},
            {"pillar": "Growth", "item": "Net profit YoY", "points": 6, "of": 8, "text": "Net profit %+.1f%% (owners of the parent)." % q["profit_yoy_pct"]},
            {"pillar": "Growth", "item": "TTM revenue", "points": 7, "of": 7, "text": "TTM revenue +26.8% on the previous TTM."},
            {"pillar": "Growth", "item": "Consistency", "points": 7, "of": 7, "text": "Profit grew year on year in each of the last 4 quarters."},
            {"pillar": "Profitability", "item": "EBITDA margin trend", "points": 4, "of": 6, "text": "EBITDA margin %.1f%%, within 1 point of its recent median." % q["ebitda_margin_pct"]},
            {"pillar": "Profitability", "item": "Net margin", "points": 2, "of": 4, "text": "Net margin %.1f%%, within 1 point of a year earlier." % q["net_margin_pct"]},
            {"pillar": "Profitability", "item": "ROE", "points": 8, "of": 10, "text": "ROE 19.8%."},
            {"pillar": "Earnings quality", "item": "Cash flow vs profit", "points": 0, "of": 8, "text": "Half-year operating cash flow -0.07 × net profit (consolidated: the lending arm)."},
            {"pillar": "Earnings quality", "item": "One-offs", "points": 4, "of": 4, "text": "No exceptional items in Q2 FY27."},
            {"pillar": "Earnings quality", "item": "Profit vs PBT", "points": 3, "of": 3, "text": "Net profit below profit before tax."},
            {"pillar": "Balance sheet", "item": "Net debt / equity", "points": 2, "of": 10, "text": "Net debt / equity 1.44 (consolidated, includes Mahindra Finance)."},
            {"pillar": "Balance sheet", "item": "Interest cover", "points": 1, "of": 5, "text": "Interest cover 3.6 × (consolidated)."},
            {"pillar": "Valuation", "item": "P/E vs sector", "points": 10, "of": 10, "text": "P/E %.1f (%s / TTM EPS ₹155.88) vs NIFTY AUTO P/E 31.1 (%.2f ×)." % (c0 / eps_ttm, inr(c0), c0 / eps_ttm / 31.1)},
            {"pillar": "Ownership", "item": "Shareholding", "points": None, "of": 10, "text": "Shareholding pattern not read: not scored."},
        ],
        "reasons": ["Revenue %+.1f%% and net profit %+.1f%% on the same quarter a year earlier (%s, consolidated)." % (q["rev_yoy_pct"], q["profit_yoy_pct"], q["period"]),
                    "Profit grew year on year in each of the last 4 quarters; TTM revenue +26.8%.",
                    "P/E %.1f vs NIFTY AUTO P/E 31.1 (%.2f ×)." % (c0 / eps_ttm, c0 / eps_ttm / 31.1),
                    "ROE 19.8%."],
        "warnings": ["Consolidated figures include Mahindra Finance: net debt / equity 1.44 and operating cash flow -0.07 × profit "
                     "describe the lending arm, not the auto business. The standalone filing would score leverage and cash flow higher.",
                     "Filed diluted EPS adds up to ₹172.66 over four quarters, but profit to owners ÷ shares is ₹155.88 (a 10% gap: "
                     "M&M most likely excludes the shares held by its own trusts). The P/E uses ₹155.88."],
        "links": [{"label": "%s results (iXBRL)" % r["period"], "url": r["url"]} for r in rows[:2]],
        "sources": ["NSE integrated filings (XBRL)", "NSE allIndices"],
    }
    feeds = {}
    feeds.update(rss_items(os.path.join(STOCK, "google-news", "gn_MM_target.xml")))
    feeds.update(rss_items(os.path.join(FIX, "skills", "trader-news", "google-M&M.xml")))
    items = [
        news_item(feeds, "9 stocks to buy for the long term: Motilal Oswal", 1.5, ["analyst"], 1,
                  why="multi-stock list: quarter weight", weight=0.25),
        news_item(feeds, "Mahindra & Mahindra Ltd Surges 3.26%", 1.5, ["price"], 2,
                  why="“surges 3.26%” (+1.5); price narration, aggregator", weight=0.5),
        news_item(feeds, "Buy Mahindra and Mahindra; target of Rs 3800", 1.5, ["analyst"], 3, why="“Buy” with a target (+1.5)"),
        news_item(feeds, "M&M jumps 5% even as firm cuts tractor outlook", 0.5, ["results", "price"], 4,
                  why="“jumps 5%” (+1.5) against “cuts outlook” (-2), halved: a question", unconfirmed=False),
        news_item(feeds, "Buy Mahindra & Mahindra Ltd for the Target Rs. 4,000", 1.5, ["analyst"], 5, why="“Buy” with a target", weight=0.5),
        news_item(feeds, "Buy Mahindra & Mahindra Ltd for Target Rs 4,130", 1.5, ["analyst"], 6, why="“Buy” with a target", weight=0.5),
        news_item(feeds, "M&M shares surge 5% after Q2 results", 2.0, ["results", "analyst"], 7,
                  why="“surge 5% after Q2 results” (+2)", weight=0.5),
        news_item(feeds, "Diwali Picks 2026 : Mahindra & Mahindra Ltd for the Target Rs.4,377", 1.5, ["analyst"], 8,
                  why="festival list pick: quarter weight", weight=0.25),
        news_item(feeds, "Mahindra & Mahindra (NSE:M&M) Issues Duplicate Share Certificate Notice", 0.0, ["procedural"], 9,
                  why="procedural filing (loss of share certificate): weight 0", weight=0.5),
    ]
    n_st = stories(items)
    items.sort(key=lambda x: x["published"], reverse=True)
    news = {"available": True, "score": 52, "label": "Neutral", "stories": n_st, "items_count": len(items), "days": 30,
            "items": items, "upcoming": [], "upcoming_note": "No board meeting or results date filed with NSE yet.",
            "summary": "%d stories in the last 30 days, mostly older brokerage lists after the Q2 results (5-7 Nov); with "
                       "the 72-hour half-life for a 1-week view they add little now. The NSE filings since then are procedural "
                       "(investor meetings, newspaper notices)." % n_st,
            "sources": ["The Economic Times", "NSE announcements (official filings)"],
            "note": "Headlines are leads, not facts: open the story before acting on it. Price-narration headlines count less."}
    def call(broker, stance, target, date, title_start, rating=None, quoted=None, weight=None):
        title = next(t for t in feeds if t.startswith(title_start))
        it = feeds[title]
        d = {"broker": broker, "rating": rating, "stance": stance, "target": target,
             "upside_pct": round((target / c0 - 1) * 100, 1) if target else None, "quoted_upside_pct": quoted,
             "date": date, "title": title[: -len(" - " + it["source"])] if title.endswith(" - " + it["source"]) else title,
             "source": it["source"], "url": it["link"]}
        if weight is not None:
            d["source_weight"] = weight
        return d
    calls = [
        call("Motilal Oswal", "buy", None, "2026-11-16", "9 stocks to buy for the long term", rating="Buy", quoted=45.0, weight=0.25),
        call("ICICI Securities", "buy", 3800.0, "2026-11-07", "Buy Mahindra and Mahindra; target of Rs 3800", rating="Buy"),
        call("Choice", "buy", 4000.0, "2026-11-06", "Buy Mahindra & Mahindra Ltd for the Target Rs. 4,000", rating="Buy"),
        call("Elara", "buy", 4130.0, "2026-11-06", "Buy Mahindra & Mahindra Ltd for Target Rs 4,130", rating="Buy"),
        call("Bajaj Broking", "buy", None, "2026-11-03", "9 Stocks to Buy for Diwali 2026", rating="Buy", weight=0.25),
        call("Axis Securities", "buy", 4377.0, "2026-11-02", "Diwali Picks 2026", rating=None, weight=0.25),
    ]
    tg = sorted(x["target"] for x in calls if x["target"])
    med = (tg[len(tg) // 2 - 1] + tg[len(tg) // 2]) / 2
    big = {
        "available": True, "score": 58, "label": "Mildly supportive", "coverage": {"sources": 2, "of": 4},
        "broker_calls": calls,
        "consensus": {"n": len(calls), "buy": 6, "hold": 0, "sell": 0, "other": 0, "median_target": med,
                      "upside_pct": round((med / c0 - 1) * 100, 1), "targets": len(tg), "window_days": 30,
                      "note": "From headlines in the last 30 days, not a full analyst consensus."},
        "holdings_change": {"available": False, "reason": "Shareholding pattern not read for this sample."},
        "deals": [], "deals_coverage": "latest session (Mon 23 Nov) plus the app's own log since 23 Nov 2026",
        "deals_note": "No bulk or block deal in M&M recorded since 23 Nov 2026.",
        "insider": [],
        "insider_note": "NSE's insider feed returned nothing for 1 Jan - 24 Nov 2026; it looks incomplete for 2025-26, so this is "
                        "not evidence of no trades.",
        "sast": [], "sast_note": "No SAST (Regulation 29) disclosures in NSE's latest 20.",
        "fii_dii_market": {"date": "2026-11-23", "fii_net_cr": 5672.99, "dii_net_cr": -2760.12},
        "reasons": ["6 brokerage calls in the headlines, all buys; 3 of them are list picks (quarter weight).",
                    "Median of the 4 rupee targets ₹%s (%+.1f%% from %s)." % (market.format_indian(med, 2), (med / c0 - 1) * 100, inr(c0)),
                    "No bulk or block deal recorded; insider feed empty (incomplete)."],
    }
    pillar = {"technical": tech["score"], "news": news["score"], "big_money": big["score"], "fundamentals": fund["score"]}
    ver = verdict(pillar, "1w")
    od = odds_block("Mahindra & Mahindra", atr_pct, c0)
    doc = {
        "ok": True, "kind": "analysis", "generated_at": GENERATED, "query": "m&m", "symbol": sym,
        "name": "Mahindra & Mahindra Ltd.", "industry": "Automobile and Auto Components", "isin": "INE101A01026",
        "alternatives": [{"symbol": "M&MFIN.NS", "name": "Mahindra & Mahindra Financial Services Limited"}],
        "price": price_block(daily, c0, prev, hi52, lo52), "market": market_status(),
        "odds": od, "technical": tech, "smc": smc, "fundamentals": fund, "news": news, "big_money": big, "verdict": ver,
        "warnings": ["The 23 Nov 5-minute data stops at 14:25 (provider gap), so the 60-minute and 15-minute views end there.",
                     "NSE is closed today (Prakash Gurpurb). Prices are the Mon 23 Nov close; the next session is Wed 25 Nov."],
        "data": data_block(fund_s=19.8), "disclaimer": DISCLAIMER,
    }
    write(server.mock_chart_name(sym, "x").replace("chart_", "analysis_").replace("_x.json", ".json"), doc)
    return doc


# ------------------------------------------------------------------ ambiguous name, search index

def build_ambiguous():
    doc = {"ok": False, "kind": "analysis", "reason": "ambiguous", "generated_at": GENERATED, "query": "tata motors",
           "message": "“tata motors” matches two NSE listings: Tata Motors demerged. TMPV (Tata Motors Passenger Vehicles) "
                      "keeps the old listing and ISIN; TMCV (Tata Motors Ltd, the commercial-vehicle business) listed on 12 Nov 2025. "
                      "Choose one.",
           "alternatives": [
               {"symbol": "TMPV.NS", "name": "Tata Motors Passenger Vehicles Limited", "industry": "Automobile and Auto Components",
                "match": "alias", "score": 0.95, "note": "old TATAMOTORS listing, ISIN INE155A01022"},
               {"symbol": "TMCV.NS", "name": "Tata Motors Limited", "industry": "Automobile and Auto Components",
                "match": "alias", "score": 0.95, "note": "commercial vehicles, listed 12 Nov 2025"}],
           "disclaimer": DISCLAIMER}
    write("analysis_ambiguous.json", doc)


ALIASES = {"ril": ["RELIANCE"], "reliance industries": ["RELIANCE"], "zomato": ["ETERNAL"], "hul": ["HINDUNILVR"],
           "sbi": ["SBIN"], "lic": ["LICI"], "airtel": ["BHARTIARTL"], "l&t": ["LT"], "infy": ["INFY"],
           "tata motors": ["TMPV", "TMCV"], "mahindra": ["M&M"], "m and m": ["M&M"], "hdfc": ["HDFCBANK"],
           "maruti": ["MARUTI"], "bajaj auto": ["BAJAJ-AUTO"], "icici": ["ICICIBANK"]}
EXTRA = ["TMPV", "TMCV", "DIXON", "SULA", "LICI", "RELINFRA", "RPOWER", "M&MFIN", "HDFCAMC", "HCL-INSYS", "MAHLIFE"]


def build_search_index():
    rows = {}
    with open(os.path.join(ROOT, "nsetrader", "data", "nifty100.csv"), encoding="utf-8") as f:
        next(f)
        for line in f:
            p = line.rstrip("\n").split(",")
            if len(p) >= 3:
                rows[p[2]] = {"symbol": p[2] + ".NS", "name": p[0], "industry": p[1]}
    with open(os.path.join(ROOT, "nsetrader", "data", "nifty500.csv"), encoding="utf-8") as f:
        next(f)
        ind500 = {}
        for line in f:
            p = line.rstrip("\n").split(",")
            if len(p) >= 3:
                ind500[p[2]] = (p[0], p[1])
    with open(os.path.join(ROOT, "nsetrader", "data", "equity_list.csv"), encoding="utf-8") as f:
        next(f)
        for line in f:
            p = line.rstrip("\n").split(",")
            if p[0] in EXTRA and p[0] not in rows:
                name, industry = ind500.get(p[0], (p[1], None))
                rows[p[0]] = {"symbol": p[0] + ".NS", "name": name, "industry": industry}
    for code in ("TMPV", "TMCV"):
        rows[code]["industry"] = "Automobile and Auto Components"
    write("search_index.json", {"_note": "Mock /api/search names: NIFTY 100 (nsetrader/data/nifty100.csv) plus a few listings "
                                         "from equity_list.csv; the real search covers every NSE EQ name (nsetrader.search).",
                                "aliases": ALIASES, "rows": sorted(rows.values(), key=lambda r: r["symbol"])})


# ------------------------------------------------------------------ first screen: the Pick smc block and chart overlays

def pick_smc(sym, mode):
    with open(os.path.join(HERE, server.mock_chart_name(sym, "1d")), encoding="utf-8") as f:
        daily_doc = json.load(f)
    eng_d = run_engine(Bars(daily_doc, "1d"), "1d")
    st_d = eng_d.state()
    write(smc_file(sym, "1d"), dict(smc_chart_extra(eng_d, "1d", st_d), symbol=sym))
    states = {"1d": st_d}
    with open(os.path.join(HERE, server.mock_chart_name(sym, "5m")), encoding="utf-8") as f:
        intra_doc = json.load(f)
    s5 = data.Series(sym, "5m", "moneycontrol", [b["time"] - 19800 for b in intra_doc["bars"]],
                     [b["open"] for b in intra_doc["bars"]], [b["high"] for b in intra_doc["bars"]],
                     [b["low"] for b in intra_doc["bars"]], [b["close"] for b in intra_doc["bars"]],
                     [b["volume"] for b in intra_doc["bars"]], adjusted=True)
    s15 = data.resample(s5, "15m")
    eng_15 = run_engine(s15, "15m")
    st_15 = eng_15.state()
    extra = smc_chart_extra(eng_15, "15m", st_15)
    extra["note"] = "15-minute structure drawn on the 5-minute chart (SMC is read on 15-minute bars)."
    write(smc_file(sym, "5m"), dict(extra, symbol=sym, interval="5m", smc_interval="15m"))
    if mode == "intraday":
        states["15m"] = st_15
        # the rule of nsetrader.smc.pick_block: the sign of 0.5 x daily + 0.2 x 15m (the daily sign leads)
        comb = SMC.combine_bias(states, {"1d": 0.5, "15m": 0.2})
        bias = dir_word(1 if comb["score"] > 1e-9 else -1 if comb["score"] < -1e-9 else 0)
        aligned = comb["aligned"]
        main, iv = st_15, "15m"
    else:
        bias = dir_word(st_d["bias"])
        aligned = st_d["bias"] != 0 and st_d["internal_trend"] == st_d["bias"]
        main, iv = st_d, "1d"
    lb = main["last_swing_break"] or main["last_internal_break"]
    rng = main["dealing_range"] or {}
    zone = rng.get("zone")
    zone = {"below range": "discount", "above range": "premium"}.get(zone, zone)

    def near(lst, below):
        if not lst:
            return None
        z = lst[0]
        return {"top": z["top"], "bottom": z["bottom"], "dist_atr": z["dist_atr"], "status": z["status"]}

    def pool(lst):
        if not lst:
            return None
        q = lst[0]
        return {"level": q["level"], "kind": q["kind"], "dist_atr": q["dist_atr"]}
    summ = tf_summary(main, iv)
    if mode == "intraday":
        summ = tf_summary(st_d, "1d").split(". ")[0] + ". " + summ
    return {"available": True, "bias": bias, "aligned": bool(aligned), "timeframe": iv,
            "timeframes": ["1d", "15m"] if mode == "intraday" else ["1d"],
            "last_event": ({"type": lb["kind"], "dir": "up" if lb["dir"] > 0 else "down", "time": lb["time"],
                            "level": lb["level"], "scope": lb["scope"]} if lb else None),
            "nearest": {"bullish_ob": near(main["bull_ob"], True), "bullish_fvg": near(main["bull_fvg"], True),
                        "buy_side_liquidity": pool(main["bsl"]), "sell_side_liquidity": pool(main["ssl"])},
            "zone": zone, "summary": summ, "evidence_note": EVIDENCE}


def build_pick_smc():
    out = {}
    for name in ("pick_swing.json", "pick_intraday.json", "pick_next_session.json", "pick_no_result.json"):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            r = json.load(f)
        for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
            key = "%s|%s" % (p["symbol"], r["mode"])
            if key not in out:
                out[key] = pick_smc(p["symbol"], r["mode"])
    write("smc_picks.json", {"_note": "The Pick smc block (DESIGN 10.7) per symbol|mode, added to the mock picks at serve time.",
                             "picks": out})


def build_v_tables():
    write("odds_v_tables.json", {"_note": "Method V reference curves (docs/research/stock-analysis-method.md Appendix A): "
                                          "[k, share] per horizon in sessions and kind; k = move / ATR%. Used by the mock "
                                          "server to answer a typed question; the real tables are nsetrader/data/excursion_tables.json.",
                                 "curves": {str(H): {kind: [[k, round(s / 100.0, 4)] for k, s in curve(H, kind)]
                                                     for kind in ("up", "down", "close")} for H in V}})


def main():
    build_v_tables()
    build_search_index()
    build_ambiguous()
    build_reliance()
    build_mm()
    build_pick_smc()
    # the news block: The Economic Times headlines and NSE filings through the real nsetrader.newsscore (offline)
    subprocess.run([sys.executable, os.path.join(HERE, "build_news_us.py"), "--only", "analysis"], check=True)
    # what analysts say and the summary (docs/design/analysts.md), then the US analysis sample
    subprocess.run([sys.executable, os.path.join(HERE, "build_analysts.py")], check=True)
    # levels by time frame and the long-term record (DESIGN §10.11), from the samples' own blocks
    subprocess.run([sys.executable, os.path.join(HERE, "build_outlook.py")], check=True)


if __name__ == "__main__":
    main()
