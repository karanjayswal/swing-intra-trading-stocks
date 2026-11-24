#!/usr/bin/env python3
"""Build nsetrader/data/excursion_tables.json: the pooled reference tables behind method V
(docs/research/stock-analysis-method.md §1, DESIGN.md §10.2-10.3), plus the held-out walk-forward
calibration that the analysis tab quotes (docs/research/odds-calibration.md).

Method V in one line: express a move in units of the stock's ATR(14) at the start of the window
(k = X / ATR%), then read the share of past windows, pooled across many NSE stocks, whose high
reached +k ATRs (touch up), whose low reached -k ATRs (touch down) or whose close after H sessions
ended at or above +k ATRs (close up), for H = 1, 5, 10, 21 and 63 sessions.

What this script does, from scratch:

  1. Universe: today's NIFTY 500 list (symbols.universe("nifty500"), the bundled CSV; --universe
     changes it). Survivorship: these are the names in the index today, so stocks that fell out or
     were delisted are missing and upside rates are flattered, mostly at 63 sessions (the 3-month
     numbers are shown as "probably optimistic"). Refresh the tables yearly.
  2. Daily bars: up to --days (default 4600, about 12.5 years) per stock from Moneycontrol through
     nsetrader.data.get_many(..., providers=["moneycontrol"], use_cache=False), split/bonus adjusted,
     saved as fixtures under --series-dir (default .cache/excursion_series/, never committed). With
     --fetch only the symbols missing from --series-dir and every --extra-dir are downloaded. A full
     download is 500 requests: about 5-6 minutes at nsetrader's Moneycontrol rate limit (4 workers).
  3. Windows: every bar j from bar 200 on (warm indicators) of every stock with at least 300 bars,
     with an ATR(14) and a full H-session future: u_up = (max high[j+1..j+H] / close[j] - 1) / ATR%[j],
     u_down = (1 - min low[j+1..j+H] / close[j]) / ATR%[j], u_close = (close[j+H] / close[j] - 1) / ATR%[j],
     ATR%[j] = indicators.atr(h, l, c, 14)[j] / close[j].
  4. Tables: for each H and kind, a quantile grid of u at probability levels 0, 0.001, ..., 0.99,
     then every 0.0001 up to 0.9999, then 1 (linear interpolation between order statistics; the
     finer top 1% keeps small probabilities right). nsetrader.odds reads P(u >= k) from it by
     bisection, and the "upside at confidence" levels directly.
  5. Base rate ("a typical NIFTY 50 stock"): raw (unscaled) outcomes of today's NIFTY 50 members over
     the last 2 years of data, every overlapping window, as smaller quantile grids.
  6. Calibration (held out, walk-forward, no look-ahead): the tables are rebuilt at --calib-start and
     every 1 January after it from the windows whose LAST bar is in an earlier month, and used unchanged
     until the next rebuild (the yearly refresh the app does). Predictions are made at the close of
     every --step-th session from --calib-start for every stock with >= 200 bars, for every grid
     target (H x threshold, touch up / touch down / close up). Scores: Brier, log loss, Brier skill
     vs the constant base rate of the same training windows (climatology K), reliability tables
     with month-block bootstrap 90% intervals (calendar months resampled, which respects both the
     overlapping windows and the fact that all stocks move together), and the coverage of the
     80/50/20% "upside at confidence" levels. The reliability tables are stored for the UI bands.

Usage (from the project root; every request goes through nsetrader.net and cacert.pem):

  python3 scripts/build_excursion_tables.py --fetch                      # download + build
  python3 scripts/build_excursion_tables.py --extra-dir /tmp/sa/long     # reuse a scratch download
  python3 scripts/build_excursion_tables.py --report odds.md --json-report calib.json
  python3 scripts/build_excursion_tables.py --only-dir /tmp/sa/long --no-calibration --out /tmp/t.json

Run time on a laptop (Python 3.12), measured on 24-Nov-2026: downloading is about 5-6 minutes for 500
symbols (340 took 214 s with 4 workers); building the tables plus the walk-forward for 475 stocks took
58 s (12.0 million held-out predictions). Memory peaks around 0.5 GB.

The shipped file (built 24-Nov-2026): today's NIFTY 500, 500 of 500 downloaded, 475 used (25 recent
listings under 300 bars), bars 2014-04-22 .. 2026-11-23, windows 2015-02-16 .. 2026-11-20, walk-forward
2016-06-01 .. 2026-11-17. Command: --series-dir <scratch> --extra-dir /tmp/sa/long (the method study's
160 series of the same day plus 340 fetched for this build). Numbers: docs/research/odds-calibration.md.

Standard library only. Never commit the downloaded series; only the JSON tables ship.
"""

import argparse
import array
import bisect
import datetime as dt
import json
import math
import os
import random
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import DATA_DIR, PROJECT_ROOT, indicators  # noqa: E402

HS = (1, 5, 10, 21, 63)
KINDS = ("up", "down", "close")
WARMUP = 200            # windows start after 200 bars of history (warm indicators)
MIN_BARS = 300          # a stock needs this many daily bars to enter the pool
# probability levels of the shipped quantile grids: 0, 0.001, ..., 0.990, then 0.9901 ... 0.9999 (the
# upper tail, where small probabilities live), then 1 (the maximum)
LEVELS = [i / 1000.0 for i in range(991)] + [round(0.99 + i / 10000.0, 4) for i in range(1, 100)] + [1.0]
BASE_LEVELS = [i / 200.0 for i in range(201)]   # grid of the base-rate tables
BASE_YEARS = 2          # "typical NIFTY 50 stock": the last 2 years of windows
CONF = (80, 50, 20)
# Grid targets (method doc §1.1): touch thresholds (up and down) and close thresholds, in percent
GRID = {
    1: {"touch": (1, 2, 3, 5), "close": (0, 1)},
    5: {"touch": (2, 3, 5, 8, 10), "close": (0, 2, 5)},
    10: {"touch": (3, 5, 8, 10, 15), "close": (0, 3, 5)},
    21: {"touch": (5, 8, 10, 15, 20), "close": (0, 5, 10)},
    63: {"touch": (10, 15, 20, 30), "close": (0, 10, 20)},
}
# reliability buckets (predicted probability), as in the method doc's tables
BINS = (0.0, 0.05, 0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.0000001)
EPS = 1e-3
BOOT = 400
DEFAULT_SERIES_DIR = os.path.join(PROJECT_ROOT, ".cache", "excursion_series")
DEFAULT_OUT = os.path.join(DATA_DIR, "excursion_tables.json")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ------------------------------------------------------------------ series

def _fixture_name(symbol):
    from nsetrader import data
    return data.fixture_filename(symbol, "1d")


def find_series(symbol, dirs):
    name = _fixture_name(symbol)
    for d in dirs:
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return None


def fetch_missing(symbols_, series_dir, dirs, days, workers=4):
    """Download the daily series missing from every dir into series_dir; -> {symbol: error}."""
    from nsetrader import data
    todo = [s for s in symbols_ if find_series(s, dirs) is None]
    log("fetch: %d of %d symbols missing" % (len(todo), len(symbols_)))
    if not todo:
        return {}
    t0 = time.time()

    def prog(done, total, sym):
        if done % 25 == 0 or done == total:
            log("  %d/%d %s %.0fs" % (done, total, sym, time.time() - t0))

    res = data.get_many(todo, "1d", days, workers=workers, progress=prog, providers=["moneycontrol"],
                        use_cache=False)
    bad = {}
    for sym, v in res.items():
        if isinstance(v, Exception):
            bad[sym] = str(v)[:200]
        else:
            data.write_fixture(v, series_dir)
    log("fetch: done in %.0fs, %d failed" % (time.time() - t0, len(bad)))
    return bad


def load_series(path):
    from nsetrader import data
    return data.read_fixture(path)


# ------------------------------------------------------------------ per-stock windows

def atr_fraction(s):
    """ATR(14) / close per bar (None while warming up or on a bad close)."""
    atr = indicators.atr(s.h, s.l, s.c, 14)
    out = []
    for a, c in zip(atr, s.c):
        out.append(a / c if (a is not None and c and c > 0 and a > 0) else None)
    return out


def forward(s, H):
    """(up, down, close) raw outcomes per start bar j (None when the future is not complete)."""
    n = len(s)
    h, l, c = s.h, s.l, s.c  # noqa: E741
    up = [None] * n
    dn = [None] * n
    cl = [None] * n
    for j in range(n - H):
        cj = c[j]
        if not cj or cj <= 0:
            continue
        up[j] = max(h[j + 1:j + H + 1]) / cj - 1.0
        dn[j] = 1.0 - min(l[j + 1:j + H + 1]) / cj
        cl[j] = c[j + H] / cj - 1.0
    return up, dn, cl


def stock_windows(s):
    """{H: (starts, ends, u_up, u_down, u_close, raw_up, raw_down, raw_close)} for one daily Series."""
    n = len(s)
    dates = [s.date(i) for i in range(n)]
    a = atr_fraction(s)
    out = {}
    for H in HS:
        up, dn, cl = forward(s, H)
        rows = []
        for j in range(WARMUP, n - H):
            aj = a[j]
            if aj is None or up[j] is None:
                continue
            rows.append((dates[j], dates[j + H], up[j] / aj, dn[j] / aj, cl[j] / aj, up[j], dn[j], cl[j]))
        out[H] = rows
    return out, dates, a


# ------------------------------------------------------------------ quantile grids

def quantile_grid(sorted_v, levels):
    """Values at the probability levels (a sorted list from 0 to 1), linear between order statistics."""
    n = len(sorted_v)
    if n == 0:
        return []
    out = []
    for p in levels:
        pos = (n - 1) * p
        lo = int(math.floor(pos))
        hi = min(n - 1, lo + 1)
        f = pos - lo
        out.append(sorted_v[lo] + (sorted_v[hi] - sorted_v[lo]) * f)
    return out


def round_grid(q, nd=4):
    return [round(x, nd) for x in q]


def surv(q, k, levels=LEVELS):
    """P(u >= k) from a quantile grid q at `levels`. Same rule as nsetrader.odds.survival."""
    if k <= q[0]:
        return 1.0
    if k > q[-1]:
        return 0.0
    i = bisect.bisect_left(q, k)          # q[i-1] < k <= q[i]
    lo, hi = q[i - 1], q[i]
    frac = (k - lo) / (hi - lo) if hi > lo else 1.0
    return 1.0 - (levels[i - 1] + (levels[i] - levels[i - 1]) * frac)


def quant(q, p, levels=LEVELS):
    """Value at probability level p (0..1) of a quantile grid at `levels`."""
    if p <= 0:
        return q[0]
    if p >= 1:
        return q[-1]
    i = bisect.bisect_right(levels, p)    # levels[i-1] <= p < levels[i]
    a, b = levels[i - 1], levels[i]
    return q[i - 1] + (q[i] - q[i - 1]) * ((p - a) / (b - a))


# ------------------------------------------------------------------ calibration helpers

def clip(p):
    return min(1 - EPS, max(EPS, p))


def bucket(p):
    return min(len(BINS) - 2, max(0, bisect.bisect_right(BINS, p) - 1))


def bin_label(i):
    a, b = BINS[i], min(1.0, BINS[i + 1])
    return "%d-%d%%" % (round(a * 100), round(b * 100))


def month_key(d):
    return d.year * 100 + d.month


class Agg(object):
    """Per-month sums for one target: Brier / log loss of V and K, and per-bucket reliability."""
    __slots__ = ("m",)

    def __init__(self):
        self.m = {}

    def add(self, mk, y, pv, pk):
        r = self.m.get(mk)
        if r is None:
            r = self.m[mk] = [0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, [[0, 0.0, 0] for _ in range(len(BINS) - 1)]]
        r[0] += 1
        r[1] += y
        r[2] += pv
        r[3] += (pv - y) ** 2
        r[4] += (pk - y) ** 2
        r[5] += -math.log(clip(pv)) if y else -math.log(1 - clip(pv))
        r[6] += -math.log(clip(pk)) if y else -math.log(1 - clip(pk))
        b = r[7][bucket(pv)]
        b[0] += 1
        b[1] += pv
        b[2] += y


def _pct(sorted_v, p):
    return sorted_v[min(len(sorted_v) - 1, max(0, int(round(p * (len(sorted_v) - 1)))))]


def summarize(agg, rng_seed=1, B=BOOT):
    months = sorted(agg.m)
    if not months:
        return None
    rows = [agg.m[mo] for mo in months]
    n = sum(r[0] for r in rows)
    sy = sum(r[1] for r in rows)
    sp = sum(r[2] for r in rows)
    bv = sum(r[3] for r in rows) / n
    bk = sum(r[4] for r in rows) / n
    llv = sum(r[5] for r in rows) / n
    llk = sum(r[6] for r in rows) / n
    rng = random.Random(rng_seed)
    nb = len(BINS) - 1
    bss_bs = []
    rel_bs = [[] for _ in range(nb)]       # observed - predicted, per bucket
    obs_bs = [[] for _ in range(nb)]
    for _ in range(B):
        pick = [rows[rng.randrange(len(rows))] for _ in rows]
        tn = sum(r[0] for r in pick)
        tv = sum(r[3] for r in pick)
        tk = sum(r[4] for r in pick)
        bss_bs.append(1 - tv / tk if tk > 0 else 0.0)
        for b in range(nb):
            cn = sum(r[7][b][0] for r in pick)
            if cn:
                cp = sum(r[7][b][1] for r in pick) / cn
                co = sum(r[7][b][2] for r in pick) / cn
                rel_bs[b].append(co - cp)
                obs_bs[b].append(co)
    bss_bs.sort()
    rel = []
    ece = 0.0
    for b in range(nb):
        cn = sum(r[7][b][0] for r in rows)
        if not cn:
            continue
        cp = sum(r[7][b][1] for r in rows) / cn
        co = sum(r[7][b][2] for r in rows) / cn
        nmon = sum(1 for r in rows if r[7][b][0])
        d = sorted(rel_bs[b])
        o = sorted(obs_bs[b])
        ece += cn / float(n) * abs(cp - co)
        rel.append({"bin": bin_label(b), "lo_p": BINS[b], "hi_p": min(1.0, BINS[b + 1]), "n": cn,
                    "months": nmon, "pred": cp, "obs": co,
                    "obs_ci": [_pct(o, 0.05), _pct(o, 0.95)] if o else [co, co],
                    "delta_ci": [_pct(d, 0.05), _pct(d, 0.95)] if d else [co - cp, co - cp]})
    return {"n": n, "months": len(months), "first_month": months[0], "last_month": months[-1],
            "base_rate": sy / n, "mean_p": sp / n, "brier_v": bv, "brier_k": bk,
            "bss": 1 - bv / bk if bk > 0 else 0.0, "bss_ci": [_pct(bss_bs, 0.05), _pct(bss_bs, 0.95)],
            "logloss_v": llv, "logloss_k": llk, "ece": ece, "rel": rel}


def bss_by_year(agg):
    out = {}
    for mo, r in agg.m.items():
        y = mo // 100
        a = out.setdefault(y, [0, 0.0, 0.0, 0.0])
        a[0] += r[0]
        a[1] += r[3]
        a[2] += r[4]
        a[3] += r[1]
    return {str(y): {"n": a[0], "bss": (1 - a[1] / a[2]) if a[2] else 0.0, "base_rate": a[3] / a[0]}
            for y, a in sorted(out.items())}


# ------------------------------------------------------------------ build

def target_key(kind, H, x):
    return "%s|%d|%s" % (kind, H, ("%g" % x))


def all_targets():
    out = []
    for H in HS:
        for x in GRID[H]["touch"]:
            out.append(("up", H, x))
            out.append(("down", H, x))
        for x in GRID[H]["close"]:
            out.append(("close", H, x))
    return out


def build(paths, *, nifty50=(), calib_start=None, step=5, calibration=True, universe_label=""):
    """paths: {symbol: fixture path}. Returns (doc, report) where doc is the shipped JSON."""
    t0 = time.time()
    kidx = {"up": 0, "down": 1, "close": 2}
    # u values by (H, kind) and end month: {H: {kind: {month: array('d')}}}
    U = {H: {k: {} for k in KINDS} for H in HS}
    # raw outcome counts by (target, end month) for the climatology K: {key: {month: [n, hits]}}
    targets = all_targets()
    by_hk = {}
    for kind, H, x in targets:
        by_hk.setdefault((H, kind), []).append(x)
    Kc = {target_key(k, H, x): {} for k, H, x in targets}
    base_raw = {H: {k: [] for k in KINDS} for H in HS}
    used, excluded = [], {}
    first_start = last_start = None
    last_date = None
    cal = set()
    n50 = set(nifty50)
    stock_meta = {}
    atr_last = []          # (last date, ATR% there, in NIFTY 50) per stock
    for sym in sorted(paths):
        try:
            s = load_series(paths[sym])
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the build
            excluded[sym] = "unreadable: %s" % e
            continue
        if s.interval != "1d":
            excluded[sym] = "not daily bars"
            continue
        if len(s) < MIN_BARS:
            excluded[sym] = "only %d daily bars (need %d)" % (len(s), MIN_BARS)
            continue
        W, dates, _a = stock_windows(s)
        used.append(sym)
        cal.update(dates)
        stock_meta[sym] = {"bars": len(s), "first": dates[0].isoformat(), "last": dates[-1].isoformat()}
        if last_date is None or dates[-1] > last_date:
            last_date = dates[-1]
        for H in HS:
            rows = W[H]
            if not rows:
                continue
            if first_start is None or rows[0][0] < first_start:
                first_start = rows[0][0]
            if last_start is None or rows[-1][0] > last_start:
                last_start = rows[-1][0]
            per_m = {}
            for r in rows:
                per_m.setdefault(month_key(r[1]), []).append(r)
            for mk, rs in per_m.items():
                for kind in KINDS:
                    ki = kidx[kind]
                    arr = U[H][kind].get(mk)
                    if arr is None:
                        arr = U[H][kind][mk] = array.array("d")
                    arr.extend(r[2 + ki] for r in rs)
                    raw = sorted(r[5 + ki] for r in rs)
                    nr = len(raw)
                    for x in by_hk[(H, kind)]:
                        X = x / 100.0
                        hits = nr - bisect.bisect_left(raw, X - 1e-12)
                        c = Kc[target_key(kind, H, x)].setdefault(mk, [0, 0])
                        c[0] += nr
                        c[1] += hits
        if _a and _a[-1] is not None:
            atr_last.append((dates[-1], _a[-1], sym in n50))
        if sym in n50:
            cutoff = dates[-1] - dt.timedelta(days=int(365.25 * BASE_YEARS))
            for H in HS:
                up, dn, cl = forward(s, H)
                for j in range(len(s) - H):
                    if dates[j] > cutoff and up[j] is not None:
                        base_raw[H]["up"].append(up[j])
                        base_raw[H]["down"].append(dn[j])
                        base_raw[H]["close"].append(cl[j])
        if len(used) % 50 == 0:
            log("windows: %d stocks, %.0fs" % (len(used), time.time() - t0))
    log("windows: %d stocks used, %d excluded, %.0fs" % (len(used), len(excluded), time.time() - t0))
    if not used:
        raise SystemExit("no usable series")
    recent = [x for x in atr_last if x[0] >= last_date - dt.timedelta(days=10)]
    atr_now = [x[1] for x in recent]
    atr_now50 = [x[1] for x in recent if x[2]]
    months_all = sorted({mk for H in HS for mk in U[H]["up"]})

    # refit schedule: calib_start, then every 1 January after it
    refits = []
    if calibration:
        cs = calib_start or dt.date(2016, 6, 1)
        refits.append(cs)
        y = cs.year + 1
        while dt.date(y, 1, 1) <= last_date:
            refits.append(dt.date(y, 1, 1))
            y += 1
    refit_mk = [month_key(r) for r in refits]   # windows ending in months < this month join

    # tables (final, all windows) and walk-forward grids, one (H, kind) at a time
    tables = {}
    wf_grids = {i: {H: {} for H in HS} for i in range(len(refits))}
    for H in HS:
        tables[str(H)] = {}
        for kind in KINDS:
            byM = U[H][kind]
            cum = []
            pending = []
            ri = 0
            for mk in months_all + [10 ** 9]:
                while ri < len(refits) and mk >= refit_mk[ri]:
                    if pending:      # one merge per refit: cum is one sorted run, timsort merges it
                        cum.extend(pending)
                        cum.sort()
                        pending = []
                    wf_grids[ri][H][kind] = (round_grid(quantile_grid(cum, LEVELS)), len(cum)) if cum else ([], 0)
                    ri += 1
                if mk == 10 ** 9:
                    break
                a = byM.get(mk)
                if a:
                    pending.extend(a)
            cum.extend(pending)
            cum.sort()
            del pending
            # every month joined: the shipped table
            tables[str(H)][kind] = {"n": len(cum), "q": round_grid(quantile_grid(cum, LEVELS))}
            del cum
            byM.clear()
        log("tables: H=%d done %.0fs" % (H, time.time() - t0))

    # climatology K per refit
    K_at = {}
    for i, rmk in enumerate(refit_mk):
        for key, per in Kc.items():
            nn = sum(v[0] for mk, v in per.items() if mk < rmk)
            hh = sum(v[1] for mk, v in per.items() if mk < rmk)
            K_at[(i, key)] = (hh / nn) if nn else None

    base_tables = {}
    for H in HS:
        base_tables[str(H)] = {}
        for kind in KINDS:
            v = sorted(base_raw[H][kind])
            base_tables[str(H)][kind] = {"n": len(v), "q": round_grid(quantile_grid(v, BASE_LEVELS), 5)}

    doc = {
        "version": 1,
        "method": "volatility-scaled pooled history (method V)",
        "unit": "u = move as a fraction of the start close / ATR(14) as a fraction of the start close",
        "kinds": {"up": "max high over the next H sessions vs the start close",
                  "down": "min low over the next H sessions vs the start close, as a positive drop",
                  "close": "close of session H vs the start close"},
        "levels": LEVELS,
        "built": dt.date.today().isoformat(),
        "source": {
            "universe": universe_label,
            "stocks": len(used),
            "excluded": excluded,
            "provider": "Moneycontrol daily bars via nsetrader.data (split/bonus adjusted, not dividend adjusted)",
            "first_bar": min(m["first"] for m in stock_meta.values()),
            "last_bar": last_date.isoformat(),
            "first_window": first_start.isoformat() if first_start else None,
            "last_window": last_start.isoformat() if last_start else None,
            "warmup_bars": WARMUP, "min_bars": MIN_BARS,
            "median_atr_pct_last_bar": _median_pct(atr_now),
            "survivorship": ("Built from stocks in the index today: names that fell out or were delisted are "
                             "missing, so upside rates are flattered, mostly at 3 months."),
            "refresh": "yearly (python3 scripts/build_excursion_tables.py --fetch)",
        },
        "horizons": {str(H): H for H in HS},
        "tables": tables,
        "base_rate": {
            "label": "a typical NIFTY 50 stock",
            "universe": "nifty50 (today's list)",
            "stocks": len([s for s in used if s in n50]),
            "period": "%s..%s" % ((last_date - dt.timedelta(days=int(365.25 * BASE_YEARS))).isoformat(),
                                  last_date.isoformat()),
            "median_atr_pct": _median_pct(atr_now50),
            "levels": BASE_LEVELS,
            "tables": base_tables,
        },
    }
    report = {"stocks": used, "stock_meta": stock_meta, "build_s": round(time.time() - t0, 1)}
    if not calibration:
        doc["calibration"] = None
        return doc, report

    # ---------------------------------------------------------------- walk-forward
    cal = sorted(cal)
    cs = refits[0]
    test_dates = [d for d in cal if d >= cs][::step]
    test_set = set(test_dates)
    aggs = {target_key(k, H, x): Agg() for k, H, x in targets}
    cover = {H: {c: {} for c in CONF} for H in HS}         # {H: {c: {month: [n, hits, sum level]}}}
    atr_seen = []
    refit_of = {}
    for d in test_dates:
        i = bisect.bisect_right(refits, d) - 1
        refit_of[d] = i
    t1 = time.time()
    npred = 0
    for si, sym in enumerate(used):
        s = load_series(paths[sym])
        n = len(s)
        dates = [s.date(i) for i in range(n)]
        a = atr_fraction(s)
        fw = {H: forward(s, H) for H in HS}
        for t in range(WARMUP, n):
            d = dates[t]
            if d not in test_set:
                continue
            at = a[t]
            if at is None:
                continue
            ri = refit_of[d]
            mk = month_key(d)
            G = wf_grids[ri]
            any_pred = False
            for H in HS:
                up, dn, cl = fw[H]
                if up[t] is None:
                    continue
                outs = {"up": up[t], "down": dn[t], "close": cl[t]}
                for kind in KINDS:
                    q, nq = G[H].get(kind, ([], 0))
                    if nq < 1000:
                        continue
                    o = outs[kind]
                    xs = GRID[H]["touch"] if kind != "close" else GRID[H]["close"]
                    for x in xs:
                        key = target_key(kind, H, x)
                        pk = K_at[(ri, key)]
                        if pk is None:
                            continue
                        X = x / 100.0
                        pv = surv(q, X / at)
                        y = 1 if o >= X - 1e-12 else 0
                        aggs[key].add(mk, y, pv, pk)
                        npred += 1
                        any_pred = True
                qu, nq = G[H].get("up", ([], 0))
                if nq >= 1000:
                    for c in CONF:
                        lvl = at * quant(qu, 1 - c / 100.0)
                        r = cover[H][c].setdefault(mk, [0, 0, 0.0])
                        r[0] += 1
                        r[1] += 1 if up[t] >= lvl - 1e-12 else 0
                        r[2] += lvl
            if any_pred:
                atr_seen.append(at)
        if (si + 1) % 50 == 0:
            log("walk-forward: %d/%d stocks, %d predictions, %.0fs" % (si + 1, len(used), npred, time.time() - t1))
    log("walk-forward: %d predictions in %.0fs" % (npred, time.time() - t1))

    summ = {}
    for key, agg in aggs.items():
        sm = summarize(agg)
        if sm:
            summ[key] = sm
    # pooled over the thresholds of one (kind, H): the band for a threshold off the grid
    pooled = {}
    for key, agg in aggs.items():
        kind, H, _x = key.split("|")
        pa = pooled.setdefault("%s|%s" % (kind, H), Agg())
        for mk, r in agg.m.items():
            p = pa.m.get(mk)
            if p is None:
                p = pa.m[mk] = [0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, [[0, 0.0, 0] for _ in range(len(BINS) - 1)]]
            for i in range(7):
                p[i] += r[i]
            for b in range(len(BINS) - 1):
                for i in range(3):
                    p[7][b][i] += r[7][b][i]
    pooled_summ = {}
    for key, agg in pooled.items():
        sm = summarize(agg, B=200)
        if sm:
            pooled_summ[key] = sm
    cov = {}
    for H in HS:
        cov[str(H)] = {}
        for c in CONF:
            per = cover[H][c]
            months = sorted(per)
            if not months:
                continue
            rows = [per[m] for m in months]
            nn = sum(r[0] for r in rows)
            hh = sum(r[1] for r in rows)
            lv = sum(r[2] for r in rows)
            rng = random.Random(3)
            bs = []
            for _ in range(BOOT):
                pick = [rows[rng.randrange(len(rows))] for _ in rows]
                bs.append(sum(r[1] for r in pick) / float(sum(r[0] for r in pick)))
            bs.sort()
            cov[str(H)][str(c)] = {"n": nn, "hit": hh / float(nn), "ci": [_pct(bs, 0.05), _pct(bs, 0.95)],
                                   "mean_level_pct": 100.0 * lv / nn}
    years = bss_by_year(aggs[target_key("up", 5, 5)])
    first_test = min(test_dates)
    last_test = max(d for d in test_dates)
    report.update({"summary": summ, "pooled": pooled_summ, "coverage": cov, "bss_by_year_up_5_5": years,
                   "refits": [r.isoformat() for r in refits],
                   "refit_pool": {refits[i].isoformat(): {str(H): wf_grids[i][H]["up"][1] for H in HS}
                                  for i in range(len(refits))},
                   "test_dates": [first_test.isoformat(),
                                                                            last_test.isoformat()],
                   "step": step, "predictions": npred, "stock_dates": len(atr_seen),
                   "median_atr_pct": 100 * sorted(atr_seen)[len(atr_seen) // 2] if atr_seen else None,
                   "walk_forward_s": round(time.time() - t1, 1)})

    def comp_rel(sm):
        return [[round(r["lo_p"], 2), round(r["hi_p"], 2), r["n"], round(r["pred"], 4), round(r["obs"], 4),
                 round(r["delta_ci"][0], 4), round(r["delta_ci"][1], 4)] for r in sm["rel"]]

    def short(key):
        kind, H, x = key.split("|")
        name = {"up": "touch", "down": "dip", "close": "close"}[kind]
        return "%s_%spct_%s" % (name, x, {"1": "1d", "5": "1w", "10": "2w", "21": "1m", "63": "3m"}[H])

    # months span: outcomes are known up to the last test date with a full future
    span = "%d-%d" % (first_test.year, last_test.year)
    doc["calibration"] = {
        "protocol": ("held-out walk-forward: tables rebuilt on %s and every 1 January after it from windows "
                     "that had ended, predictions at every %d%s session from %s to %s; month-block "
                     "bootstrap 90%% intervals" % (refits[0].isoformat(), step, _ordinal_suffix(step),
                                                   first_test.isoformat(), last_test.isoformat())),
        "years": span,
        "stocks": len(used),
        "predictions": npred,
        "bins": [round(b, 2) for b in BINS[:-1]] + [1.0],
        "rel_columns": ["lo_p", "hi_p", "n", "mean_pred", "observed", "delta_lo", "delta_hi"],
        "targets": {key: {"n": sm["n"], "base_rate": round(sm["base_rate"], 4),
                          "brier_v": round(sm["brier_v"], 5), "brier_k": round(sm["brier_k"], 5),
                          "bss_pct": round(100 * sm["bss"], 1) + 0.0,
                          "bss_ci_pct": [round(100 * sm["bss_ci"][0], 1) + 0.0, round(100 * sm["bss_ci"][1], 1) + 0.0],
                          "ece": round(sm["ece"], 4), "rel": comp_rel(sm)} for key, sm in sorted(summ.items())},
        "pooled": {key: {"n": sm["n"], "rel": comp_rel(sm)} for key, sm in sorted(pooled_summ.items())},
        "coverage": {H: {c: {"hit": round(v["hit"], 4), "ci": [round(v["ci"][0], 4), round(v["ci"][1], 4)],
                             "n": v["n"], "mean_level_pct": round(v["mean_level_pct"], 2)}
                         for c, v in cs_.items()} for H, cs_ in cov.items()},
        "brier_skill_pct": {short(k): round(100 * summ[k]["bss"], 1) + 0.0 for k in
                            (target_key("up", 5, 3), target_key("up", 5, 5), target_key("up", 1, 2),
                             target_key("down", 5, 5), target_key("up", 10, 5), target_key("up", 21, 10),
                             target_key("up", 63, 15), target_key("close", 5, 0), target_key("close", 21, 0))
                            if k in summ},
    }
    c80 = cov.get("5", {}).get("80")
    if c80:
        doc["calibration"]["note"] = ("When this method said 80%%, it happened %.1f%% of the time "
                                      "(1 week, %s, %d NSE stocks)." % (100 * c80["hit"], span, len(used)))
    return doc, report


def _median_pct(v):
    v = sorted(x for x in v if x is not None)
    return round(100.0 * v[len(v) // 2], 2) if v else None


def _ordinal_suffix(n):
    return {1: "st", 2: "nd", 3: "rd"}.get(n if n < 20 else n % 10, "th")


# ------------------------------------------------------------------ report (markdown snippets)

def markdown(doc, report):
    """The tables of docs/research/odds-calibration.md, from one build."""
    L = []
    cb = doc.get("calibration") or {}
    src = doc["source"]
    L.append("Universe: %s, %d stocks with >= %d bars; bars %s .. %s; windows %s .. %s." % (
        src["universe"], src["stocks"], src["min_bars"], src["first_bar"], src["last_bar"],
        src["first_window"], src["last_window"]))
    L.append("")
    L.append("Appendix-A style table (share of windows, %):")
    L.append("")
    ks = [0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]
    L.append("| H | kind | n | " + " | ".join("%g" % k for k in ks) + " | k at 80% | 50% | 20% |")
    L.append("| --- | --- | --- | " + " | ".join("---" for _ in ks) + " | --- | --- | --- |")
    for H in HS:
        for kind in KINDS:
            t = doc["tables"][str(H)][kind]
            q = t["q"]
            L.append("| %d | %s | %d | " % (H, kind, t["n"]) + " | ".join("%.1f" % (100 * surv(q, k)) for k in ks) +
                     " | %.2f | %.2f | %.2f |" % (quant(q, 0.2), quant(q, 0.5), quant(q, 0.8)))
    if not cb:
        return "\n".join(L)
    S = report["summary"]
    L.append("")
    L.append("Brier skill vs the constant base rate (walk-forward):")
    L.append("")
    L.append("| target | n | base rate | Brier K | Brier V | BSS | 90% CI | ECE |")
    L.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for key in sorted(S, key=lambda k: (int(k.split("|")[1]), k.split("|")[0], float(k.split("|")[2]))):
        sm = S[key]
        L.append("| %s | %d | %.1f%% | %.4f | %.4f | %+.1f%% | [%+.1f, %+.1f] | %.3f |" % (
            key, sm["n"], 100 * sm["base_rate"], sm["brier_k"], sm["brier_v"], 100 * sm["bss"],
            100 * sm["bss_ci"][0], 100 * sm["bss_ci"][1], sm["ece"]))
    for key in ("up|5|3", "up|5|5", "up|1|2", "up|21|10", "down|5|5"):
        sm = S.get(key)
        if not sm:
            continue
        L.append("")
        L.append("Reliability %s:" % key)
        L.append("")
        L.append("| bucket | n | mean predicted | observed | observed - predicted, 90% CI |")
        L.append("| --- | --- | --- | --- | --- |")
        for r in sm["rel"]:
            L.append("| %s | %d | %.1f%% | %.1f%% | [%+.1f, %+.1f] |" % (
                r["bin"], r["n"], 100 * r["pred"], 100 * r["obs"], 100 * r["delta_ci"][0], 100 * r["delta_ci"][1]))
    L.append("")
    L.append("Upside at confidence (share of cases whose high reached the quoted level):")
    L.append("")
    L.append("| H | c = 80% | 50% | 20% |")
    L.append("| --- | --- | --- | --- |")
    for H in HS:
        cv = report["coverage"].get(str(H), {})
        cells = []
        for c in CONF:
            v = cv.get(str(c))
            cells.append("%.1f%% [%.1f-%.1f] (+%.2f%%)" % (100 * v["hit"], 100 * v["ci"][0], 100 * v["ci"][1],
                                                          v["mean_level_pct"]) if v else "-")
        L.append("| %d | %s |" % (H, " | ".join(cells)))
    L.append("")
    L.append("BSS by year, touch +5% in 5: " + ", ".join(
        "%s %+.1f%% (base %.1f%%)" % (y, 100 * v["bss"], 100 * v["base_rate"])
        for y, v in report["bss_by_year_up_5_5"].items()))
    return "\n".join(L)


# ------------------------------------------------------------------ main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--universe", default="nifty500", help="symbols.universe() name (default nifty500)")
    ap.add_argument("--series-dir", default=DEFAULT_SERIES_DIR, help="where downloaded series are kept")
    ap.add_argument("--extra-dir", action="append", default=[], help="more fixture dirs to read series from")
    ap.add_argument("--only-dir", default=None, help="use every daily series in this dir (no universe list)")
    ap.add_argument("--fetch", action="store_true", help="download the series missing from every dir")
    ap.add_argument("--days", type=int, default=4600, help="calendar days of history to download")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--no-calibration", action="store_true")
    ap.add_argument("--calib-start", default="2016-06-01")
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--report", default=None, help="write the markdown tables here")
    ap.add_argument("--json-report", default=None, help="write the full calibration report (JSON) here")
    args = ap.parse_args(argv)
    t0 = time.time()
    from nsetrader import symbols
    n50 = [r["symbol"] for r in symbols.universe("nifty50")]
    if args.only_dir:
        paths = {}
        for f in sorted(os.listdir(args.only_dir)):
            if f.endswith("_1d.json.gz") or f.endswith("_1d.json"):
                s = load_series(os.path.join(args.only_dir, f))
                if s.symbol.endswith(".NS"):
                    paths[s.symbol] = os.path.join(args.only_dir, f)
        label = "every .NS daily series in %s" % os.path.basename(os.path.normpath(args.only_dir))
        fetch_bad = {}
    else:
        syms = [r["symbol"] for r in symbols.universe(args.universe)]
        dirs = [args.series_dir] + list(args.extra_dir)
        fetch_bad = {}
        if args.fetch:
            os.makedirs(args.series_dir, exist_ok=True)
            fetch_bad = fetch_missing(syms, args.series_dir, dirs, args.days, args.workers)
        paths = {}
        missing = []
        for s in syms:
            p = find_series(s, dirs)
            if p:
                paths[s] = p
            else:
                missing.append(s)
        if missing:
            log("no series for %d symbols (run with --fetch): %s" % (len(missing), ", ".join(missing[:20])))
        label = "%s (list bundled %s), %d of %d names had a series" % (
            args.universe, _list_date(), len(paths), len(syms))
    doc, report = build(paths, nifty50=n50, calib_start=dt.date.fromisoformat(args.calib_start),
                        step=args.step, calibration=not args.no_calibration, universe_label=label)
    if not args.only_dir:
        for s in missing:
            doc["source"]["excluded"][s] = fetch_bad.get(s, "no series downloaded")
    doc["source"]["build_s"] = round(time.time() - t0, 1)
    body = json.dumps(doc, separators=(",", ":"), sort_keys=False)
    with open(args.out + ".tmp", "w", encoding="utf-8") as fh:
        fh.write(body)
    os.replace(args.out + ".tmp", args.out)
    log("wrote %s (%.0f KB) in %.0fs" % (args.out, len(body) / 1024.0, time.time() - t0))
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(markdown(doc, report) + "\n")
    if args.json_report:
        with open(args.json_report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1, default=str)
    return 0


def _list_date():
    p = os.path.join(DATA_DIR, "nifty500.csv")
    try:
        return dt.date.fromtimestamp(os.path.getmtime(p)).isoformat()
    except OSError:
        return "?"


if __name__ == "__main__":
    sys.exit(main())
