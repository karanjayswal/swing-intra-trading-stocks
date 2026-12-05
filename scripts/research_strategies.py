#!/usr/bin/env python3
"""Backtest the 23 swing strategies of github.com/sofus-nl/swing-trading-strategies on NSE daily bars and name
the five most reliable (docs/design/strategies.md, docs/research/swing-strategies.md).

What it does, from scratch:

  1. Universe: today's NIFTY 50 (the headline numbers and the ranking) plus a wider list (default NIFTY 200, the
     picker's default universe) for per-stock records. Survivorship: these are today's members, so stocks that
     fell out or were delisted are missing; that flatters every long rule AND random entry, which is why the
     ranking asks each strategy to beat random entry with the same exits.
  2. Daily bars: up to --days (default 4600, about 12.5 years) per stock and for NIFTY 50 from Moneycontrol,
     split/bonus adjusted, saved as fixtures under --series-dir (default .cache/strategy_series/, never committed).
     --fetch downloads the missing ones.
  3. Calibration: the RS-rank grid (percentiles of the IBD-weighted 12-month return relative to NIFTY 50), the
     6-month-return grid and the information-discreteness tercile, pooled over the wide list (every 5th bar).
  4. Backtest: every strategy (nsetrader.strategies), every stock, from bar 252: enter at the next session's open,
     exit by the strategy's own published rules (stop, first target and the share sold there, second target or
     trailing stop, the rule's close-based exits, a time limit), one trade at a time per stock and strategy.
     Charges: 0.25% of the entry value per round trip (CNC). R = profit / initial risk, after charges.
  5. Random entry with the same exits (the baseline): every 5th bar of every NIFTY 50 stock, the strategy's median
     stop and target distances in ATR, its trailing and close rules.
  6. Reliability, per strategy on NIFTY 50: trades, win rate, average R, profit factor; a 95% interval for the
     average R by month-block bootstrap (calendar months resampled: all stocks move together); the two halves
     (before / from 2021-01-01); the share of stocks with a positive average; the edge over random entry.
     A strategy QUALIFIES when it has at least --min-trades trades, a positive average R in both halves and a
     higher average R than random entry with its exits. The top five are the qualifying strategies with the
     highest LOWER bound of the 95% interval (an average that is both large and steady); if fewer than five
     qualify, the rest are filled by the same order and flagged.
  7. Output: nsetrader/data/strategy_research.json (stats, top 5, per-stock records for every strategy, and for the
     top five every signal's best gain before its stop within 1..126 sessions, which the picker reads for the
     user's own % and time frame) and, with --report, a markdown report.

Usage (from the project root; every request goes through nsetrader.net and cacert.pem):

  python3 scripts/research_strategies.py --fetch
  python3 scripts/research_strategies.py --report docs/research/swing-strategies.md

Standard library only. Never commit the downloaded series; only the JSON ships.
"""

import argparse
import datetime
import json
import math
import os
import random
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import data, symbols  # noqa: E402
from nsetrader import strategies as S  # noqa: E402

SPLIT = datetime.date(2021, 1, 1)


def _load(series_dir, sym):
    p = os.path.join(series_dir, data.fixture_filename(sym, "1d"))
    if not os.path.exists(p):
        return None
    try:
        return data.read_fixture(p)
    except Exception:  # noqa: BLE001
        return None


def fetch(series_dir, syms, days, workers):
    os.makedirs(series_dir, exist_ok=True)
    todo = [s for s in syms if _load(series_dir, s) is None]
    print("fetching %d of %d series" % (len(todo), len(syms)), flush=True)
    res = data.get_many(todo, "1d", days, workers=workers, providers=["moneycontrol"], use_cache=False)
    for s, r in res.items():
        if isinstance(r, Exception):
            print("  failed %s: %s" % (s, r), flush=True)
            continue
        data.write_fixture(r, series_dir)
    if _load(series_dir, "NIFTY 50") is None:
        ix = data.index_series("NIFTY 50", "1d", days, use_cache=False)
        if ix is not None:
            data.write_fixture(ix, series_dir)


def _grid(values, points=101):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    out = []
    for q in range(points):
        pos = q / (points - 1) * (len(v) - 1)
        lo = int(math.floor(pos))
        hi = min(lo + 1, len(v) - 1)
        out.append(round(v[lo] + (v[hi] - v[lo]) * (pos - lo), 6))
    return out


def _stats(trades):
    if not trades:
        return {"n": 0}
    rs = [t.r for t in trades]
    wins = sum(1 for r in rs if r > 0)
    gp = sum(r for r in rs if r > 0)
    gl = -sum(r for r in rs if r < 0)
    holds = [t.exit_i - t.entry_i + 1 for t in trades]
    return {"n": len(rs), "wins": wins, "win_rate": round(wins / len(rs), 4), "avg_r": round(statistics.fmean(rs), 4),
            "median_r": round(statistics.median(rs), 4),
            "profit_factor": round(gp / gl, 3) if gl > 0 else None, "median_hold": statistics.median(holds),
            "avg_r_gross": round(statistics.fmean(t.r_gross for t in trades), 4)}


def _boot(trades, reps=2000, seed=7):
    """95% interval of the average R, calendar months resampled."""
    if len(trades) < 5:
        return None, None
    by = {}
    for t in trades:
        by.setdefault(t.date[:7], []).append(t.r)
    months = list(by.values())
    rng = random.Random(seed)
    m = len(months)
    means = []
    for _ in range(reps):
        tot = cnt = 0
        for _k in range(m):
            g = months[rng.randrange(m)]
            tot += sum(g)
            cnt += len(g)
        if cnt:
            means.append(tot / cnt)
    means.sort()
    return round(means[int(0.025 * len(means))], 4), round(means[int(0.975 * len(means)) - 1], 4)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--series-dir", default=os.path.join(ROOT, ".cache", "strategy_series"))
    ap.add_argument("--universe", default="nifty200", help="the wide list for per-stock records")
    ap.add_argument("--days", type=int, default=4600)
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--min-trades", type=int, default=100)
    ap.add_argument("--out", default=S.RESEARCH_PATH)
    ap.add_argument("--report", default=None)
    ap.add_argument("--only", default=None, help="comma-separated strategy slugs (debugging)")
    a = ap.parse_args(argv)
    t0 = time.time()

    n50 = [r["symbol"] for r in symbols.universe("nifty50")]
    wide = [r["symbol"] for r in symbols.universe(a.universe)]
    allsyms = wide + [s for s in n50 if s not in wide]
    if a.fetch:
        fetch(a.series_dir, allsyms, a.days, a.workers)
    index = _load(a.series_dir, "NIFTY 50")
    if index is None:
        sys.exit("no NIFTY 50 series in %s (run with --fetch)" % a.series_dir)
    series = {}
    for s in allsyms:
        x = _load(a.series_dir, s)
        if x is not None and len(x) >= 300:
            series[s] = x
    print("series: %d of %d (>= 300 bars); NIFTY 50 bars %s .. %s" % (
        len(series), len(allsyms), index.date(0), index.date(len(index) - 1)), flush=True)

    # 3. calibration -------------------------------------------------------------
    S.set_calibration({})
    rel, r126, ids = [], [], []
    for s, x in series.items():
        c = S.Ctx(x, index)
        for k in range(252, c.n, 5):
            rel.append(c.rel[k])
            r126.append(c.r126[k])
            if (c.r126[k] is not None and c.ix_r126[k] is not None and c.r126[k] > 0 and c.r126[k] > c.ix_r126[k]
                    and c.id126[k] is not None):
                ids.append(c.id126[k])
    ids.sort()
    cal = {"rs_grid": _grid(rel), "r126_grid": _grid(r126),
           "id_tercile": round(ids[len(ids) // 3], 4) if ids else -0.06}
    S.set_calibration(cal)
    print("calibration: %d RS values, ID tercile %.3f (%.0fs)" % (len([x for x in rel if x is not None]),
                                                                  cal["id_tercile"], time.time() - t0), flush=True)

    # 4. backtest ------------------------------------------------------------------
    slugs = [k for k, st in S.STRATEGIES.items() if st.testable]
    if a.only:
        slugs = [x for x in a.only.split(",") if x in slugs]
    trades = {k: {} for k in slugs}
    excs = {k: {} for k in slugs}
    first_date, last_date = None, None
    for idx, (s, x) in enumerate(series.items()):
        c = S.Ctx(x, index)
        first_date = min(first_date or c.dates[252], c.dates[min(252, c.n - 1)])
        last_date = max(last_date or c.dates[-1], c.dates[-1])
        for k in slugs:
            tr = S.backtest(k, c)
            trades[k][s] = tr
            rows = []
            for t in tr:
                e = S.excursions(c, t.i, t.stop, t.entry)
                if e is None:
                    continue
                rows.append([t.date, round((t.entry - t.stop) / t.entry * 100, 2)] + e)
            excs[k][s] = rows
        if (idx + 1) % 25 == 0:
            print("  backtested %d / %d stocks (%.0fs)" % (idx + 1, len(series), time.time() - t0), flush=True)

    # 5-6. stats, baseline, ranking -------------------------------------------------
    n50_have = [s for s in n50 if s in series]
    results = {}
    for k in slugs:
        t50 = [t for s in n50_have for t in trades[k].get(s, [])]
        tw = [t for s, tl in trades[k].items() for t in tl]
        st50 = _stats(t50)
        lo, hi = _boot(t50)
        h1 = _stats([t for t in t50 if t.date < SPLIT.isoformat()])
        h2 = _stats([t for t in t50 if t.date >= SPLIT.isoformat()])
        per = {}
        for s, tl in trades[k].items():
            if tl:
                per[s] = [len(tl), sum(1 for t in tl if t.r > 0), round(statistics.fmean(t.r for t in tl), 3),
                          tl[-1].date]
        pos_share = None
        judged = [v for s, v in per.items() if s in n50_have and v[0] >= 5]
        if judged:
            pos_share = round(sum(1 for v in judged if v[2] > 0) / len(judged), 3)
        params = {}
        if t50:
            params["stop_atr"] = statistics.median(t.stop_atr for t in t50)
            t1s = [t.t1_atr for t in t50 if t.t1_atr is not None]
            t2s = [t.t2_atr for t in t50 if t.t2_atr is not None]
            params["t1_atr"] = statistics.median(t1s) if len(t1s) >= len(t50) / 2 else None
            params["t2_atr"] = statistics.median(t2s) if len(t2s) >= len(t50) / 2 else None
        results[k] = {"st50": st50, "ci": [lo, hi], "h1": h1, "h2": h2, "wide": _stats(tw), "per": per,
                      "pos_share": pos_share, "params": params}
    print("stats done (%.0fs); baseline ..." % (time.time() - t0), flush=True)
    base = {k: [] for k in slugs}
    for s in n50_have:
        c = S.Ctx(series[s], index)
        for k in slugs:
            if results[k]["params"].get("stop_atr"):
                base[k].extend(S.baseline(k, c, results[k]["params"]))
    for k in slugs:
        b = _stats(base[k])
        results[k]["base"] = b
        st = results[k]["st50"]
        results[k]["edge"] = round(st["avg_r"] - b["avg_r"], 4) if st.get("n") and b.get("n") else None
        q = (st.get("n", 0) >= a.min_trades and (results[k]["h1"].get("avg_r") or -1) > 0
             and (results[k]["h2"].get("avg_r") or -1) > 0 and (results[k]["edge"] or -1) > 0)
        results[k]["qualifies"] = bool(q)

    def key(k):
        lo = results[k]["ci"][0]
        return (-(lo if lo is not None else -9), k)

    order = sorted(slugs, key=key)
    qual = [k for k in order if results[k]["qualifies"]]
    top = qual[:5]
    filled = []
    if len(top) < 5:
        for k in order:
            if k not in top and results[k]["st50"].get("n", 0) >= 30:
                top.append(k)
                filled.append(k)
            if len(top) == 5:
                break

    # 7. output --------------------------------------------------------------------
    out = {"meta": {"built": datetime.date.today().isoformat(), "source": S.REPO_URL,
                    "from": first_date.isoformat() if first_date else None,
                    "to": last_date.isoformat() if last_date else None,
                    "universe": a.universe, "stocks": len(series), "nifty50": n50_have, "symbols": sorted(series),
                    "cost_pct": S.COST_PCT, "split": SPLIT.isoformat(), "min_trades": a.min_trades,
                    "horizons": list(S.HORIZONS),
                    "method": "each strategy's own exits, entry at the next open, one trade at a time, 0.25% charges; "
                              "ranked by the lower bound of the 95% month-block bootstrap interval of the average R "
                              "on NIFTY 50, among strategies with enough trades, positive in both halves and better "
                              "than random entry with the same exits",
                    "survivorship": "today's index members only: stocks that fell out are missing, flattering every "
                                    "long rule and random entry alike"},
           "calibration": cal, "top5": top, "top5_filled": filled, "order": order, "strategies": {}}
    for st in S.STRATEGIES.values():
        k = st.slug
        doc = {"number": st.number, "name": st.name, "family": st.family, "hold": st.hold, "rules": st.rules,
               "exits": st.exits, "approx": st.approx, "testable": st.testable, "source": st.source}
        if k in results:
            r = results[k]
            doc.update({"pooled": {"nifty50": r["st50"], "wide": r["wide"]}, "ci95_avg_r": r["ci"],
                        "halves": {"before": r["h1"], "after": r["h2"]}, "baseline": r["base"], "edge": r["edge"],
                        "positive_stock_share": r["pos_share"], "qualifies": r["qualifies"],
                        "rank": order.index(k) + 1, "baseline_params": {
                            kk: (round(v, 3) if v is not None else None) for kk, v in r["params"].items()},
                        "per_stock": r["per"]})
            if k in top:
                doc["excursions"] = {s: rows for s, rows in excs[k].items() if rows}
        out["strategies"][k] = doc
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    print("wrote %s (%.0f KB) in %.0fs" % (a.out, os.path.getsize(a.out) / 1024, time.time() - t0), flush=True)
    print("\n%-28s %5s %6s %7s %15s %7s %7s %7s %6s %s" % ("strategy", "n", "win%", "avgR", "95% CI", "base",
                                                          "edge", "PF", "stocks+", "qualifies"))
    for k in order:
        r = results[k]
        s50 = r["st50"]
        if not s50.get("n"):
            print("%-28s %5d" % (k, 0))
            continue
        print("%-28s %5d %5.1f%% %+7.3f [%+.3f,%+.3f] %+7.3f %+7.3f %7s %6s %s%s" % (
            k, s50["n"], s50["win_rate"] * 100, s50["avg_r"], r["ci"][0] or 0, r["ci"][1] or 0,
            r["base"].get("avg_r", 0) or 0, r["edge"] or 0, s50.get("profit_factor"), r["pos_share"],
            "yes" if r["qualifies"] else "no", "  <- top 5" if k in top else ""))
    if a.report:
        write_report(a.report, out, results, order, top, filled)
        print("report: %s" % a.report)


def _pct(x):
    return "-" if x is None else "%.0f%%" % (x * 100)


def _r(x):
    return "-" if x is None else "%+.2f" % x


def write_report(path, out, results, order, top, filled):
    m = out["meta"]
    L = ["# Swing strategies on NSE: which ones held up (research)", "",
         "Built %s by `scripts/research_strategies.py` from the 23 strategies of %s." % (m["built"], m["source"]),
         "", "**What was tested.** Each strategy's published entry rules on daily bars (`nsetrader/strategies.py`; "
         "approximations listed below), entered at the next session's open and managed by the strategy's own "
         "exits: its stop, its first target and the share sold there, its second target or trailing stop, its "
         "own close-based exits and a time limit. One trade at a time per stock. Charges 0.25% of the entry per "
         "round trip (CNC). R = profit / initial risk, after charges.", "",
         "**Data.** Moneycontrol daily bars %s to %s (signals from the 253rd bar of each stock), today's NIFTY 50 "
         "(%d stocks) for the ranking and today's %s (%d stocks with 300+ bars) for the per-stock records."
         % (m["from"], m["to"], len(m["nifty50"]), m["universe"].upper(), m["stocks"]), "",
         "**Reliability.** A strategy qualifies with at least %d NIFTY 50 trades, a positive average R both before "
         "and from %s, and a higher average R than random entry with the same exits (every 5th session, the "
         "strategy's median stop and targets). Qualifiers rank by the lower bound of the 95%% interval of the "
         "average R (calendar months resampled), which rewards an average that is both large and steady."
         % (m["min_trades"], m["split"]), "",
         "**Honesty.** These are past results on today's index members: stocks that left the index are missing, "
         "which flatters every long rule and random entry alike (hence the comparison with random entry). A past "
         "record is not a probability; the picker's odds remain its simulation. Not investment advice.", "",
         "## Top five", ""]
    for n, k in enumerate(top, 1):
        d = out["strategies"][k]
        s50 = d["pooled"]["nifty50"]
        L.append("%d. **#%02d %s**: %d trades, %s won, average %s R (95%% interval %s to %s), random entry with "
                 "the same exits %s R, profit factor %s, positive on %s of stocks with 5+ trades.%s" % (
                     n, d["number"], d["name"], s50["n"], _pct(s50["win_rate"]), _r(s50["avg_r"]),
                     _r(d["ci95_avg_r"][0]), _r(d["ci95_avg_r"][1]), _r(d["baseline"].get("avg_r")),
                     s50.get("profit_factor"), _pct(d["positive_stock_share"]),
                     " (filled: did not pass every check)" if k in filled else ""))
    L += ["", "## Every strategy (NIFTY 50, ranked)", "",
          "| Rank | Strategy | Trades | Won | Avg R | 95%% interval | Before %s | From %s | Random entry | Edge | PF | "
          "Stocks positive | Qualifies |" % (m["split"][:4], m["split"][:4]),
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k in order:
        d = out["strategies"][k]
        s50 = d["pooled"]["nifty50"]
        if not s50.get("n"):
            L.append("| %d | #%02d %s | 0 | | | | | | | | | | no |" % (d["rank"], d["number"], d["name"]))
            continue
        L.append("| %d | #%02d %s | %d | %s | %s | %s to %s | %s | %s | %s | %s | %s | %s | %s |" % (
            d["rank"], d["number"], d["name"], s50["n"], _pct(s50["win_rate"]), _r(s50["avg_r"]),
            _r(d["ci95_avg_r"][0]), _r(d["ci95_avg_r"][1]), _r(d["halves"]["before"].get("avg_r")),
            _r(d["halves"]["after"].get("avg_r")), _r(d["baseline"].get("avg_r")), _r(d["edge"]),
            s50.get("profit_factor") or "-", _pct(d["positive_stock_share"]), "yes" if d["qualifies"] else "no"))
    L += ["", "Not tested: " + "; ".join("#%02d %s (%s)" % (st.number, st.name, "; ".join(st.approx))
                                         for st in S.STRATEGIES.values() if not st.testable) + ".", "",
          "## How each rule was read on daily bars", ""]
    for st in S.STRATEGIES.values():
        if st.testable:
            L.append("- **#%02d %s.** Exits: %s.%s" % (st.number, st.name, st.exits,
                                                       (" Approximations: " + "; ".join(st.approx) + ".") if st.approx
                                                       else ""))
    L += ["", "## Wider list (%s), same rules" % m["universe"].upper(), "",
          "| Strategy | Trades | Won | Avg R | PF |", "|---|---|---|---|---|"]
    for k in order:
        d = out["strategies"][k]
        w = d["pooled"]["wide"]
        if w.get("n"):
            L.append("| #%02d %s | %d | %s | %s | %s |" % (d["number"], d["name"], w["n"], _pct(w["win_rate"]),
                                                         _r(w["avg_r"]), w.get("profit_factor") or "-"))
    L += ["", "Reproduce: `python3 scripts/research_strategies.py --fetch --report docs/research/swing-strategies.md`.",
          ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))


if __name__ == "__main__":
    main()
