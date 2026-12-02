"""How far could a US stock go? Touch odds from its own daily history (docs/design/analysts.md §5). US ONLY.

    touch_table(bars, *, n=3000, seed=None, block=5, lookback=500) -> dict      one simulation, every horizon
    odds(bars, *, query=None, base_bars=None, name=None, n=3000) -> dict        the analysis page's odds block
    history_rate(bars, pct, sessions) -> {"n", "hits", "rate"}                  how often it happened in its past

The NSE page's method V (pooled NIFTY 500 excursion tables, nsetrader.odds) does not apply to US stocks, so this
is the US engine's own block bootstrap (nsetrader.us.engine.simulate): paths built from blocks of 5 consecutive
past daily bars (as ratios to the prior close) of the stock's last 500 completed sessions, deterministic seed.
From one set of 3,000 paths of 63 sessions it reads, for each horizon (1 day, 1 week, 2 weeks, 1 month,
3 months) and each move: the chance that a daily high touches +X% (touch_up), that the period closes at or
above it (close_up) and that a daily low touches -X% (touch_down), plus the move with an 80 / 50 / 20% chance.

The base rate is the same simulation on SPY (the S&P 500 ETF) for the same question. history_rate counts how
often the stock's own past did it (every day of the last two years as a start). Neither is a calibration study:
this method has not been back-tested on US history the way method V was on NSE history, and the page says so.
Probabilities are shown as "about N%" with the horizon and the base rate, never "will".
"""

import math
import random

from nsetrader.us import engine

__all__ = ["touch_table", "odds", "history_rate", "HORIZONS", "THRESHOLDS", "METHOD", "CALIBRATION_NOTE"]

HORIZONS = (("1d", 1, "1 day"), ("1w", 5, "1 week"), ("2w", 10, "2 weeks"), ("1m", 21, "1 month"),
            ("3m", 63, "3 months"))
THRESHOLDS = (1, 2, 3, 5, 7.5, 10, 15, 20, 30)
CONFIDENCE = (80, 50, 20)
METHOD = "block bootstrap of the stock's own daily bars (US engine)"
CALIBRATION_NOTE = ("Not yet back-tested on US history: these are simulations from this stock's last two years, "
                    "not a calibrated forecast.")
DEFAULT_PCT = 5.0


def _seed(bars, salt):
    return engine.seed_for(bars.ticker, bars.last_date, salt)


def touch_table(bars, *, n=3000, seed=None, block=5, lookback=500, horizons=HORIZONS):
    """Max-high, min-low and close ratios (to the last close) at each horizon, over `n` bootstrap paths."""
    pool = engine._ratios(bars, lookback)
    if len(pool) < 60:
        raise ValueError("%s has only %d usable bars to simulate from" % (bars.ticker, len(pool)))
    b = max(1, min(int(block), len(pool)))
    starts = len(pool) - b + 1
    rng = random.Random(_seed(bars, "odds") if seed is None else seed)
    rand = rng.random
    marks = {s: k for k, s, _l in horizons}
    longest = max(s for _k, s, _l in horizons)
    out = {k: {"hi": [], "lo": [], "cl": []} for k, _s, _l in horizons}
    for _ in range(int(n)):
        p, hi, lo, k = 1.0, 0.0, float("inf"), 0
        while k < longest:
            j = int(rand() * starts)
            for m in range(b):
                if k >= longest:
                    break
                o, h, l, c = pool[j + m]  # noqa: E741
                k += 1
                hi = max(hi, p * h)
                lo = min(lo, p * l)
                p = p * c
                key = marks.get(k)
                if key:
                    out[key]["hi"].append(hi)
                    out[key]["lo"].append(lo)
                    out[key]["cl"].append(p)
    for v in out.values():
        for s in v.values():
            s.sort()
    return {"paths": int(n), "pool_bars": len(pool), "block": b, "table": out,
            "pool_from": bars.d[max(1, len(bars) - len(pool))].isoformat(), "pool_to": bars.last_date.isoformat()}


def _share_at_least(sorted_vals, x):
    """Share of values >= x (sorted ascending)."""
    lo, hi = 0, len(sorted_vals)
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_vals[mid] < x:
            lo = mid + 1
        else:
            hi = mid
    return (len(sorted_vals) - lo) / float(len(sorted_vals)) if sorted_vals else 0.0


def _share_at_most(sorted_vals, x):
    lo, hi = 0, len(sorted_vals)
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_vals[mid] <= x:
            lo = mid + 1
        else:
            hi = mid
    return lo / float(len(sorted_vals)) if sorted_vals else 0.0


def _quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    k = min(len(sorted_vals) - 1, max(0, int(round(q * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def history_rate(bars, pct, sessions):
    """How often, starting at any close of the last two years, a daily high within `sessions` reached +pct%."""
    c, h = bars.c, bars.h
    n = hits = 0
    for i in range(max(0, len(c) - 504), len(c) - sessions):
        if c[i] <= 0:
            continue
        n += 1
        lvl = c[i] * (1 + pct / 100.0)
        if max(h[i + 1:i + 1 + sessions]) >= lvl:
            hits += 1
    return {"n": n, "hits": hits, "rate": round(hits / float(n), 4) if n else None}


def _about(p):
    return engine.about(p)


def _cells(tab, last, kind):
    rows = {}
    for key, _s, _l in HORIZONS:
        vals = tab["table"][key]
        cells = []
        for x in THRESHOLDS:
            if kind == "touch_up":
                p = _share_at_least(vals["hi"], 1 + x / 100.0)
                price = last * (1 + x / 100.0)
            elif kind == "close_up":
                p = _share_at_least(vals["cl"], 1 + x / 100.0)
                price = last * (1 + x / 100.0)
            else:
                p = _share_at_most(vals["lo"], 1 - x / 100.0)
                price = last * (1 - x / 100.0)
            cells.append({"pct": x, "p": round(p, 4), "price": round(price, 2)})
        rows[key] = cells
    return rows


def odds(bars, *, query=None, base_bars=None, name=None, n=3000):
    """The odds block of a US analysis. query: {"pct": 5, "horizon": "1w"}."""
    q = dict(query or {})
    pct = float(q.get("pct") or DEFAULT_PCT)
    hz = q.get("horizon") or "1w"
    hmap = {k: (s, l) for k, s, l in HORIZONS}
    if hz not in hmap:
        raise ValueError("horizon must be one of %s" % ", ".join(hmap))
    last = bars.c[-1]
    tab = touch_table(bars, n=n)
    vals = tab["table"][hz]
    sessions, label = hmap[hz]
    p_touch = _share_at_least(vals["hi"], 1 + pct / 100.0)
    p_close = _share_at_least(vals["cl"], 1 + pct / 100.0)
    p_dip = _share_at_most(vals["lo"], 1 - pct / 100.0)
    conf_up, conf_down = {}, {}
    for key, _s, _l in HORIZONS:
        v = tab["table"][key]
        conf_up[key] = {str(c): round(100.0 * (_quantile(v["hi"], 1 - c / 100.0) - 1), 2) for c in CONFIDENCE}
        conf_down[key] = {str(c): round(100.0 * (1 - _quantile(v["lo"], c / 100.0)), 2) for c in CONFIDENCE}
    atr = engine._ind_for(bars).atr[-1]
    base = None
    if base_bars is not None and len(base_bars) >= 80:
        try:
            bt = touch_table(base_bars, n=n)["table"][hz]
            bp = _share_at_least(bt["hi"], 1 + pct / 100.0)
            base = {"label": "the S&P 500 itself (SPY)", "ticker": base_bars.ticker, "p_touch": round(bp, 4),
                    "text": "The S&P 500 itself (SPY): %s for +%s%% within %s." % (_about(bp), _num(pct), label)}
        except ValueError:
            base = None
    hist = history_rate(bars, pct, sessions)
    who = name or bars.ticker
    text = "%s chance of touching +%s%% (%s) within %s; %s of closing %s at or above it." % (
        _about(p_touch).capitalize(), _num(pct), "$%s" % format(round(last * (1 + pct / 100.0), 2), ",.2f"), label,
        _about(p_close), "the period")
    warnings = []
    if p_touch < 0.2:
        warnings.append("+%s%% within %s is a stretch for %s: %s of the simulated paths got there; about +%s%% is "
                        "a 50/50 move." % (_num(pct), label, who, _about(p_touch), _num(conf_up[hz]["50"])))
    out = {
        "available": True, "method": METHOD, "ticker": bars.ticker, "as_of": bars.last_date.isoformat(),
        "close": round(last, 2), "bars": len(bars), "paths": tab["paths"], "pool_bars": tab["pool_bars"],
        "pool_from": tab["pool_from"], "pool_to": tab["pool_to"],
        "atr_pct": round(100.0 * atr / last, 2) if atr else None,
        "horizons": [{"key": k, "sessions": s, "label": l} for k, s, l in HORIZONS],
        "thresholds": list(THRESHOLDS),
        "touch_up": _cells(tab, last, "touch_up"), "close_up": _cells(tab, last, "close_up"),
        "touch_down": _cells(tab, last, "touch_down"),
        "confidence_upside": conf_up, "confidence_downside": conf_down,
        "query": {"pct": pct, "horizon": hz, "sessions": sessions, "label": label, "p_touch": round(p_touch, 4),
                  "p_close": round(p_close, 4), "p_dip": round(p_dip, 4),
                  "price": round(last * (1 + pct / 100.0), 2), "text": text, "base_rate": base,
                  "history": dict(hist, text=("In its own last two years, a +%s%% high within %s came %s of the "
                                              "time (%d starts)." % (_num(pct), label, _about(hist["rate"]), hist["n"]))
                                  if hist["rate"] is not None else None),
                  "default": not query or query.get("pct") is None},
        "base_rate": base,
        "calibration": {"note": CALIBRATION_NOTE},
        "notes": ["%s paths of up to 63 sessions from blocks of 5 consecutive daily bars of %s (%s to %s)."
                  % ("{:,}".format(tab["paths"]), bars.ticker, tab["pool_from"], tab["pool_to"]),
                  "Analysts, fundamentals, 13F and news never change these numbers."],
        "warnings": warnings,
    }
    if hz == "3m":
        out["query"]["note"] = "3-month numbers lean on the last two years, which may not repeat."
    return out


def _num(x):
    x = float(x)
    return ("%d" % x) if x == math.floor(x) else ("%.2f" % x).rstrip("0").rstrip(".")
