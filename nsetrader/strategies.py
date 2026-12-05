"""The 23 swing strategies of github.com/sofus-nl/swing-trading-strategies, on NSE daily bars
(docs/design/strategies.md).

Each strategy is written here from its published entry rules and exit framework, as causal rules on daily
bars: a rule at bar i reads only bars <= i, so a backtest that walks i forward never sees the future.
Two uses:

  * research (scripts/research_strategies.py): every strategy is backtested with its OWN exits on about
    12 years of daily bars of today's NIFTY 50 (and a wider list for per-stock records), against random
    entry with the same exits; the result ships as nsetrader/data/strategy_research.json and names the
    five most reliable strategies (`top5()`).
  * the swing picker: setups.py turns the top five into swing setups (ids "strat_<slug>"), so they go
    through the same entry, stop, sizing, simulation and ranking as every other setup. Each pick then
    carries the strategy's past record on that stock (`record_for`).

Honesty. A record is a count of what happened after past signals, with the strategy's own stop, on
today's index members (survivorship: stocks that fell out of the index are missing, which flatters every
long rule and random entry alike). It is never a probability and never changes one; the picker's odds stay
the simulation of DESIGN §5.

Where a daily-bar version has to approximate a published rule, the rule's `approx` says how. Two are not
testable here: #05 VWAP reclaim (intraday; free sources keep only about 60 sessions of 5-minute bars) is
listed with testable False, and #23's proprietary EasySwing "grade A" filter is left out (the rest of #23 is
tested). Relative strength "RS rank" (IBD style) is the percentile of the stock's 12-month weighted return
relative to NIFTY 50 (0.4 x 3m + 0.2 x 6m + 0.2 x 9m + 0.2 x 12m) within the pooled history of the research
universe (`calibration.rs_grid`), not a same-day cross-section, so one stock can be ranked on its own.

Public API
  STRATEGIES                       OrderedDict slug -> Strategy (number, name, source, rules, exits ...)
  Ctx(series, index=None)          the indicator arrays of one daily series (index = NIFTY 50 Series)
  signal(slug, ctx, i)             Signal | None at bar i
  backtest(slug, ctx, start=0, end=None, cost_pct=COST_PCT) -> [Trade]
  simulate_trade(slug, ctx, i, sig, ...) -> Trade | None   (enter at bar i+1's open)
  baseline(slug, ctx, params, step=5, ...) -> [Trade]      (random entry, same exits)
  excursions(ctx, i, stop) -> list   max % gain before the stop within each of HORIZONS sessions
  load_research(path=None) -> dict | None,  top5() -> [slug], record_for(slug, symbol, target_pct, sessions)
"""

import bisect
import datetime
import json
import math
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field

from nsetrader import indicators as ind

__all__ = ["STRATEGIES", "Strategy", "Signal", "Trade", "Ctx", "signal", "backtest", "simulate_trade",
           "baseline", "excursions", "HORIZONS", "COST_PCT", "load_research", "top5", "record_for",
           "set_calibration", "calibration", "RESEARCH_PATH", "REPO_URL", "RECORD_NOTE", "RELIABLE_MIN_N"]

REPO_URL = "https://github.com/sofus-nl/swing-trading-strategies/tree/main/strategies"
RAW_URL = "https://github.com/sofus-nl/swing-trading-strategies/blob/main/strategies/%s.md"
RESEARCH_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "strategy_research.json")

COST_PCT = 0.25          # round-trip CNC charges as % of the entry value (STT 0.1% a side, stamp, NSE, SEBI, GST, DP)
MIN_STOP_ATR = 0.5       # a rule's stop closer than this is widened to it (the picker's own floor, DESIGN §5)
HORIZONS = (1, 2, 3, 5, 10, 15, 21, 42, 63, 126)   # sessions, for the per-stock record of a target %
RELIABLE_MIN_N = 8       # fewer past signals on a stock than this: "too few to judge"
RECORD_NOTE = ("Past record of the strategy's own signals on this stock's daily bars since 2015, with the strategy's "
               "stop: what happened, not a probability. Today's index members only (survivorship flatters it).")

_DEFAULT_CAL = {
    # percentiles 0..100 of the IBD-weighted 12-month return relative to NIFTY 50 (pooled NIFTY 200, 2015-2026);
    # replaced by the research file's own grid when it is present
    "rs_grid": None,
    "r126_grid": None,
    "id_tercile": -0.06,
}
_CAL = dict(_DEFAULT_CAL)
_CAL_LOCK = threading.Lock()


def set_calibration(cal):
    """Install the calibration grids (the research script sets them before its backtest pass)."""
    with _CAL_LOCK:
        _CAL.clear()
        _CAL.update(_DEFAULT_CAL)
        _CAL.update({k: v for k, v in (cal or {}).items() if v is not None})


def calibration():
    return dict(_CAL)


def _pct_rank(grid, x):
    """Percentile 0..100 of x in a 101-point quantile grid (linear between points)."""
    if grid is None or x is None:
        return None
    if x <= grid[0]:
        return 0.0
    if x >= grid[-1]:
        return 100.0
    k = bisect.bisect_right(grid, x)
    lo, hi = grid[k - 1], grid[k]
    frac = (x - lo) / (hi - lo) if hi > lo else 0.0
    return (k - 1) + frac


# ------------------------------------------------------------------ data classes

@dataclass
class Strategy:
    slug: str
    number: int
    name: str
    family: str
    hold: str                       # the published typical hold time
    rules: list                     # the published entry rules, short
    exits: str                      # the exit framework as tested here
    approx: list = field(default_factory=list)   # where the daily-bar version differs from the text
    testable: bool = True
    # exit spec (used by the backtester)
    stop_atr: "float | None" = 1.5
    t1_atr: "float | None" = None
    t1_frac: float = 0.5
    t2_atr: "float | None" = None
    trail: "str | None" = None      # "swing" | "atr1.5" | "atr2" | "pct5" | "ema10" | "ema21" | "sma150" | None
    trail_from_start: bool = False
    trail_after_bars: "int | None" = None     # the trail also starts after this many sessions in the trade
    max_hold: int = 20

    @property
    def source(self):
        return RAW_URL % self.file

    @property
    def file(self):
        return "%02d-%s" % (self.number, self.slug.replace("_", "-"))


@dataclass
class Signal:
    checks: list                    # [(name, text)] the rules that held, in rupees and dates
    struct_stop: "float | None" = None    # a structural stop level (the tighter of it and stop_atr is used)
    stop_desc: "str | None" = None
    t1: "float | None" = None       # absolute first target when the rule gives one (measured move, prior high)
    t1_desc: "str | None" = None
    t2: "float | None" = None
    extra: dict = field(default_factory=dict)


@dataclass
class Trade:
    slug: str
    i: int                          # signal bar
    entry_i: int
    exit_i: int
    entry: float
    stop: float
    r: float                        # net R after charges
    r_gross: float
    stop_atr: float                 # stop distance in ATR at the signal
    t1_atr: "float | None"
    t2_atr: "float | None"
    exit_reason: str
    date: str = ""


# ------------------------------------------------------------------ indicator context

_EPOCH_ORD = datetime.date(1970, 1, 1).toordinal()


def _date_of(t):
    """The IST date of a bar stamped in epoch seconds (UTC)."""
    return datetime.date.fromordinal(_EPOCH_ORD + (int(t) + 19800) // 86400)


def _shift1(a):
    return [None] + a[:-1]


def _ret(c, n):
    out = [None] * len(c)
    for k in range(n, len(c)):
        if c[k - n]:
            out[k] = c[k] / c[k - n] - 1.0
    return out


def _ibd(r63, r126, r189, r252, k):
    a, b, c_, d = r63[k], r126[k], r189[k], r252[k]
    if None in (a, b, c_, d):
        return None
    return 0.4 * a + 0.2 * b + 0.2 * c_ + 0.2 * d


class Ctx:
    """Every array a rule needs, computed once for one daily Series; all causal."""

    def __init__(self, s, index=None):
        self.s = s
        self.symbol = getattr(s, "symbol", "")
        n = self.n = len(s)
        o, h, l, c = self.o, self.h, self.l, self.c = list(s.o), list(s.h), list(s.l), list(s.c)
        v = self.v = [float(x or 0) for x in s.v]
        self.dates = [_date_of(t) for t in s.t]
        self.sma50, self.sma150, self.sma200 = ind.sma(c, 50), ind.sma(c, 150), ind.sma(c, 200)
        self.ema9, self.ema10, self.ema20, self.ema21 = ind.ema(c, 9), ind.ema(c, 10), ind.ema(c, 20), ind.ema(c, 21)
        self.atr = ind.atr(h, l, c, 14)
        self.rsi14, self.rsi2 = ind.rsi(c, 14), ind.rsi(c, 2)
        self.adx, self.pdi, self.mdi = ind.adx(h, l, c, 14)
        self.vavg20p = _shift1(ind.sma(v, 20))     # mean of the 20 bars BEFORE i
        self.vavg50p = _shift1(ind.sma(v, 50))
        self.hh20p = _shift1(ind.rolling_max(h, 20))   # highest high of bars i-20..i-1
        self.hi52 = ind.rolling_max(h, 252)
        self.lo52 = ind.rolling_min(l, 252)
        self.clv = ind.close_location(h, l, c)
        self.roc21 = _ret(c, 21)
        self.r63, self.r126, self.r189, self.r252 = _ret(c, 63), _ret(c, 126), _ret(c, 189), _ret(c, 252)
        # 21-day rolling VWAP, up/down volume
        self.vwap21 = [None] * n
        self.updown21 = [None] * n
        tpv = [(h[k] + l[k] + c[k]) / 3.0 * v[k] for k in range(n)]
        s_tpv = s_v = up = dn = 0.0
        for k in range(n):
            s_tpv += tpv[k]
            s_v += v[k]
            if k >= 1:
                if c[k] > c[k - 1]:
                    up += v[k]
                elif c[k] < c[k - 1]:
                    dn += v[k]
            if k >= 21:
                s_tpv -= tpv[k - 21]
                s_v -= v[k - 21]
            if k >= 22:
                if c[k - 21] > c[k - 22]:
                    up -= v[k - 21]
                elif c[k - 21] < c[k - 22]:
                    dn -= v[k - 21]
            if k >= 20 and s_v > 0:
                self.vwap21[k] = s_tpv / s_v
            if k >= 22:
                self.updown21[k] = (up / dn) if dn > 0 else (99.0 if up > 0 else None)
        # information discreteness over 126 sessions and the largest gap
        self.id126 = [None] * n
        self.maxgap126 = [None] * n
        pos = neg = 0
        gaps = []
        for k in range(1, n):
            ch = c[k] - c[k - 1]
            pos += ch > 0
            neg += ch < 0
            if k > 126:
                ch0 = c[k - 126] - c[k - 127]
                pos -= ch0 > 0
                neg -= ch0 < 0
            gaps.append(abs(o[k] / c[k - 1] - 1.0) if c[k - 1] else 0.0)
            if k >= 126 and self.r126[k] is not None:
                sign = 1.0 if self.r126[k] > 0 else (-1.0 if self.r126[k] < 0 else 0.0)
                self.id126[k] = sign * (neg / 126.0 - pos / 126.0)
        gm = ind.rolling_max(gaps, 126)
        for k in range(1, n):
            self.maxgap126[k] = gm[k - 1]
        # swing points, 3 bars each side (confirmed 3 bars later)
        self.pl = ind.swing_points(l, 3, 3, "low")
        self.ph = ind.swing_points(h, 3, 3, "high")
        self.pl_c = [p[0] for p in self.pl]
        self.ph_c = [p[0] for p in self.ph]
        self.ph5 = ind.swing_points(h, 5, 5, "high")
        self.ph5_c = [p[0] for p in self.ph5]
        # index alignment and relative strength
        self.index_name = None
        self.ix = [None] * n
        self.ix_sma200 = [None] * n
        self.ix_sma150 = [None] * n
        self.ix_sma150_20 = [None] * n
        self.ix_r63 = [None] * n
        self.ix_r126 = [None] * n
        self.ix_r252 = [None] * n
        self.rel = [None] * n
        self.rs = [None] * n
        self.r126_pct = [None] * n
        if index is not None and len(index):
            self.index_name = index.symbol
            ic = list(index.c)
            idates = [_date_of(t) for t in index.t]
            is200, is150 = ind.sma(ic, 200), ind.sma(ic, 150)
            ir63, ir126, ir189, ir252 = _ret(ic, 63), _ret(ic, 126), _ret(ic, 189), _ret(ic, 252)
            for k in range(n):
                p = bisect.bisect_right(idates, self.dates[k]) - 1
                if p < 0 or (self.dates[k] - idates[p]).days > 7:
                    continue
                self.ix[k] = ic[p]
                self.ix_sma200[k] = is200[p]
                self.ix_sma150[k] = is150[p]
                self.ix_sma150_20[k] = is150[p - 20] if p >= 20 else None
                self.ix_r63[k], self.ix_r126[k], self.ix_r252[k] = ir63[p], ir126[p], ir252[p]
                si = _ibd(self.r63, self.r126, self.r189, self.r252, k)
                xi = _ibd(ir63, ir126, ir189, ir252, p)
                if si is not None and xi is not None:
                    self.rel[k] = (1.0 + si) / (1.0 + xi) - 1.0
        self.recalibrate()

    def recalibrate(self):
        grid, g126 = _CAL.get("rs_grid"), _CAL.get("r126_grid")
        self.rs = [_pct_rank(grid, x) for x in self.rel]
        self.r126_pct = [_pct_rank(g126, x) for x in self.r126]

    # helpers -----------------------------------------------------------
    def ready(self, i, need=252):
        return i >= need and self.atr[i] is not None and self.atr[i] > 0 and self.c[i] > 0

    def lows_confirmed(self, i, since):
        """Swing lows (3/3) confirmed by bar i with pivot >= since: [(pivot, price)]."""
        k = bisect.bisect_right(self.pl_c, i)
        return [(j, p) for _ci, j, p in self.pl[:k] if j >= since]

    def highs_confirmed(self, i, since):
        k = bisect.bisect_right(self.ph_c, i)
        return [(j, p) for _ci, j, p in self.ph[:k] if j >= since]

    def last_swing_low(self, i, below):
        k = bisect.bisect_right(self.pl_c, i)
        for idx in range(k - 1, max(-1, k - 40), -1):
            _ci, j, p = self.pl[idx]
            if p < below:
                return p, j
        return None, None

    def resistance_above(self, i, price):
        """Nearest confirmed swing high (5/5, within 252 bars) or the 52-week high above `price`."""
        best = None
        k = bisect.bisect_right(self.ph5_c, i)
        for idx in range(k - 1, -1, -1):
            _ci, j, p = self.ph5[idx]
            if j < i - 252:
                break
            if p > price and (best is None or p < best):
                best = p
        if self.hi52[i - 1] is not None and self.hi52[i - 1] > price and (best is None or self.hi52[i - 1] < best):
            best = self.hi52[i - 1]
        return best


# ------------------------------------------------------------------ text helpers

def _inr(x):
    if x is None:
        return "-"
    neg = x < 0
    s = "%.2f" % abs(x)
    whole, dec = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + "₹" + whole + "." + dec


def _day(d, ref=None):
    """'Fri 20 Nov' like the UI; the year is added when it differs from `ref` (the bar being read)."""
    out = "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))
    if ref is not None and ref.year != d.year:
        out += " %d" % d.year
    return out


def _rising(a, i, k):
    return a[i] is not None and a[i - k] is not None and a[i] > a[i - k]


def _rs_ok(ctx, i, need):
    rs = ctx.rs[i]
    return rs is not None and rs > need


def _rs_text(ctx, i, need, ge=False):
    return ("RS rank", "%d (needs %s %d): %+.1f%% vs %s on the 12-month weighted return"
            % (round(ctx.rs[i]), ">=" if ge else ">", need, ctx.rel[i] * 100, ctx.index_name or "NIFTY 50"))


def _vol_ratio(ctx, i, n=50):
    va = ctx.vavg50p[i] if n == 50 else ctx.vavg20p[i]
    return ctx.v[i] / va if va else None


def _pullback_or_fresh_high(ctx, i):
    """Entry trigger shared by #12, #15, #20: a pullback to the EMA21 (low at or below it, close back above) or
    the first new 20-day high after 5+ bars without one. -> (kind, text) | (None, None)."""
    e21 = ctx.ema21[i]
    if e21 is not None and ctx.l[i] <= e21 < ctx.c[i]:
        return "pullback", "pullback to the EMA21 %s: low %s, close %s back above" % (_inr(e21), _inr(ctx.l[i]),
                                                                                  _inr(ctx.c[i]))
    hh = ctx.hh20p[i]
    if hh is not None and ctx.c[i] > hh:
        quiet = all(ctx.hh20p[k] is not None and ctx.c[k] <= ctx.hh20p[k] for k in range(i - 5, i))
        if quiet:
            return "fresh_high", "first new 20-day high (close %s > %s) after 5+ sessions without one" % (
                _inr(ctx.c[i]), _inr(hh))
    return None, None


# ------------------------------------------------------------------ the strategies (entry rules)

def _s01_vcp(ctx, i):
    c = ctx.c[i]
    s50, s150, s200 = ctx.sma50[i], ctx.sma150[i], ctx.sma200[i]
    if None in (s50, s150, s200) or not (c > s50 > s150 > s200):
        return None
    if not _rs_ok(ctx, i, 70) or ctx.ix[i] is None or ctx.ix_sma200[i] is None or ctx.ix[i] <= ctx.ix_sma200[i]:
        return None
    if ctx.hi52[i] is None or c < 0.75 * ctx.hi52[i]:
        return None
    base0 = i - 65
    highs = ctx.highs_confirmed(i - 1, base0)
    if len(highs) < 3:
        return None
    # contractions: each swing high to the lowest low before the next swing high (or bar i-1)
    depths = []
    for idx, (j, p) in enumerate(highs):
        end = highs[idx + 1][0] if idx + 1 < len(highs) else i
        lo = min(ctx.l[j:end]) if end > j else p
        depths.append((j, p, 1.0 - lo / p, lo))
    last3 = depths[-3:]
    if not (last3[0][2] > last3[1][2] > last3[2][2] and last3[2][2] <= 0.10 and last3[0][2] >= 0.04):
        return None
    pivot_j, pivot = last3[2][0], last3[2][1]
    if not (c > pivot and ctx.c[i - 1] <= pivot):
        return None
    rv = _vol_ratio(ctx, i)
    if rv is None or rv < 1.4:
        return None
    fin_vol = sum(ctx.v[pivot_j:i]) / max(1, i - pivot_j)
    if ctx.vavg50p[i] is None or fin_vol >= ctx.vavg50p[i]:
        return None
    pre_lo = min(ctx.l[max(0, base0 - 125):base0 + 1]) if base0 > 0 else None
    if not pre_lo or max(ctx.h[base0:i]) / pre_lo < 1.25:
        return None
    seq = " -> ".join("%.0f%%" % (d[2] * 100) for d in last3)
    return Signal(
        checks=[("Trend", "close %s > SMA50 %s > SMA150 %s > SMA200 %s" % (_inr(c), _inr(s50), _inr(s150), _inr(s200))),
                ("Contractions", "3 tightening pullbacks in the base: %s" % seq),
                ("Breakout", "close %s above the pivot %s (high of %s)" % (_inr(c), _inr(pivot), _day(ctx.dates[pivot_j], ctx.dates[i]))),
                ("Volume", "%.1fx the 50-day average on the breakout (needs 1.4x); quieter in the last contraction" % rv),
                _rs_text(ctx, i, 70),
                ("Market", "%s above its 200-day average" % (ctx.index_name or "NIFTY 50"))],
        struct_stop=last3[2][3], stop_desc="the last contraction's low")


def _s02_cup_handle(ctx, i):
    c = ctx.c[i]
    if ctx.sma50[i] is None or ctx.sma200[i] is None or ctx.sma50[i] <= ctx.sma200[i]:
        return None
    if not _rs_ok(ctx, i, 80) or ctx.ix[i] is None or ctx.ix_sma200[i] is None or ctx.ix[i] <= ctx.ix_sma200[i]:
        return None
    rv = _vol_ratio(ctx, i)
    if rv is None or rv < 1.4:
        return None
    for hl in range(5, 16):
        hs = i - hl
        hh_j = max(range(hs, i), key=lambda k: ctx.h[k])
        if hh_j > hs + 1:
            continue                  # the handle starts at the right rim
        rim = ctx.h[hh_j]
        if not (c > rim and ctx.c[i - 1] <= rim):
            continue
        hlow = min(ctx.l[hs:i])
        if (rim - hlow) / rim > 0.12:
            continue
        a, b = max(0, hs - 130), hs - 15
        if b <= a + 5:
            continue
        lj = max(range(a, b), key=lambda k: ctx.h[k])
        left = ctx.h[lj]
        if hs - lj < 15:
            continue
        cj = min(range(lj, hs), key=lambda k: ctx.l[k])
        cup_low = ctx.l[cj]
        depth = 1.0 - cup_low / left
        if not (0.12 <= depth <= 0.35):
            continue
        if not (0.92 * left <= rim <= 1.05 * left):
            continue
        dur = hs - lj
        if not (lj + 0.2 * dur <= cj <= hs - 0.2 * dur):
            continue                  # a U, not a V: the low is in the middle 60% of the cup
        if hlow < cup_low + 0.5 * (left - cup_low):
            continue                  # handle in the upper half
        if ctx.vavg50p[i] is None or sum(ctx.v[hs:i]) / hl >= ctx.vavg50p[i]:
            continue
        pre = ctx.l[max(0, lj - 126):lj + 1]
        if not pre or left / min(pre) < 1.30:
            continue
        return Signal(
            checks=[("Cup", "%.0f%% deep from the %s high of %s to %s on %s, %d sessions" % (
                        depth * 100, _inr(left), _day(ctx.dates[lj], ctx.dates[i]), _inr(cup_low), _day(ctx.dates[cj], ctx.dates[i]), dur)),
                    ("Handle", "%d sessions, %.1f%% deep, in the upper half, on lighter volume" % (hl, (rim - hlow) / rim * 100)),
                    ("Breakout", "close %s above the handle high %s" % (_inr(c), _inr(rim))),
                    ("Volume", "%.1fx the 50-day average (needs 1.4x)" % rv),
                    _rs_text(ctx, i, 80, ge=True),
                    ("Trend", "SMA50 above SMA200; %s above its 200-day average" % (ctx.index_name or "NIFTY 50"))],
            struct_stop=hlow, stop_desc="the handle low")
    return None


def _s03_ema_cross(ctx, i):
    e9, e21, e9p, e21p = ctx.ema9[i], ctx.ema21[i], ctx.ema9[i - 1], ctx.ema21[i - 1]
    if None in (e9, e21, e9p, e21p) or not (e9 > e21 and e9p <= e21p):
        return None
    c = ctx.c[i]
    s50 = ctx.sma50[i]
    if s50 is None or c <= s50 or ctx.sma50[i - 5] is None or s50 < ctx.sma50[i - 5]:
        return None
    if ctx.vavg20p[i] is None or ctx.v[i] <= ctx.vavg20p[i]:
        return None
    if ctx.adx[i] is None or ctx.adx[i] <= 20 or ctx.rsi14[i] is None or not (50 <= ctx.rsi14[i] <= 70):
        return None
    res = ctx.resistance_above(i, c)
    if res is not None and (res - c) / c < 0.02:
        return None
    return Signal(
        checks=[("Crossover", "EMA9 %s crossed above EMA21 %s today" % (_inr(e9), _inr(e21))),
                ("Trend", "close %s above a flat-or-rising SMA50 %s" % (_inr(c), _inr(s50))),
                ("Volume", "%.1fx the 20-day average" % (ctx.v[i] / ctx.vavg20p[i])),
                ("ADX / RSI", "ADX %.1f (needs > 20), RSI %.1f (needs 50-70)" % (ctx.adx[i], ctx.rsi14[i])),
                ("Room", "no resistance within 2%%%s" % ((" (next %s)" % _inr(res)) if res else ""))],
        struct_stop=e21, stop_desc="the EMA21")


def _s04_rsi_pullback(ctx, i):
    c = ctx.c[i]
    if ctx.sma200[i] is None or c <= ctx.sma200[i]:
        return None
    r = ctx.rsi14
    if None in r[i - 10:i + 1]:
        return None
    if max(r[i - 10:i]) <= 70:
        return None
    lo = min(r[i - 3:i + 1])
    if not (40 <= lo <= 50):
        return None
    e21 = ctx.ema21[i]
    if e21 is None or not _rising(ctx.ema21, i, 5) or c <= e21:
        return None
    va = ctx.vavg20p[i - 3]
    if va is None or sum(ctx.v[i - 3:i]) / 3.0 >= va:
        return None
    if ctx.clv[i] < 0.4:
        return None
    if ctx.adx[i] is None or ctx.adx[i] <= 20:
        return None
    sl, sj = ctx.last_swing_low(i, c)
    if sl is None:
        sl = min(ctx.l[i - 4:i + 1])
    return Signal(
        checks=[("Trend", "close %s above the SMA200 %s and the rising EMA21 %s" % (_inr(c), _inr(ctx.sma200[i]), _inr(e21))),
                ("RSI pullback", "RSI(14) was above 70 in the last 10 sessions and dipped to %.1f (40-50 zone)" % lo),
                ("Quiet pullback", "pullback volume below the 20-day average"),
                ("Bounce", "closed at %d%% of the day's range (upper 60%%)" % round(ctx.clv[i] * 100)),
                ("ADX", "%.1f (needs > 20)" % ctx.adx[i])],
        struct_stop=sl, stop_desc="the recent swing low")


def _s06_gap(ctx, i):
    g = i - 3
    if g < 60:
        return None
    pc = ctx.c[g - 1]
    gap = ctx.o[g] / pc - 1.0 if pc else 0.0
    if not (0.05 <= gap <= 0.20):
        return None
    if ctx.vavg50p[g] is None or ctx.v[g] < 2.0 * ctx.vavg50p[g]:
        return None
    res = max(ctx.h[g - 20:g])
    if any(ctx.c[k] <= res for k in range(g, i + 1)):
        return None
    if any(ctx.l[k] <= pc for k in range(g + 1, i + 1)):
        return None
    c = ctx.c[i]
    if not _rs_ok(ctx, i, 60) or ctx.sma50[i] is None or c <= ctx.sma50[i] or ctx.adx[i] is None or ctx.adx[i] <= 20:
        return None
    rng = ctx.h[g] - ctx.l[g]
    return Signal(
        checks=[("Gap", "gapped up %.1f%% on %s on %.1fx the 50-day volume" % (gap * 100, _day(ctx.dates[g], ctx.dates[i]),
                                                                          ctx.v[g] / ctx.vavg50p[g])),
                ("Hold test", "3 sessions holding above the prior 20-day high %s, gap not filled" % _inr(res)),
                _rs_text(ctx, i, 60),
                ("Trend", "close %s above the SMA50, ADX %.1f" % (_inr(c), ctx.adx[i]))],
        struct_stop=ctx.l[g], stop_desc="the gap day's low",
        t1=ctx.c[g] + 1.5 * rng, t1_desc="1.5x the gap day's range above its close", t2=ctx.c[g] + 3.0 * rng)


def _s07_stage2(ctx, i):
    c = ctx.c[i]
    s150 = ctx.sma150[i]
    if s150 is None or ctx.sma150[i - 20] is None or s150 <= 1.005 * ctx.sma150[i - 20]:
        return None
    hi = max(ctx.h[i - 63:i])
    lo = min(ctx.l[i - 63:i])
    if (hi - lo) / hi > 0.30:
        return None
    if not (c > hi and ctx.c[i - 1] <= hi):
        return None
    rv = _vol_ratio(ctx, i)
    if rv is None or rv < 2.0:
        return None
    if ctx.rel[i] is None or ctx.rel[i - 20] is None or ctx.rel[i] <= ctx.rel[i - 20] or not _rs_ok(ctx, i, 75):
        return None
    if c > 1.15 * s150:
        return None
    if (ctx.ix[i] is not None and ctx.ix_sma150[i] is not None and ctx.ix_sma150_20[i] is not None
            and ctx.ix[i] < ctx.ix_sma150[i] and ctx.ix_sma150[i] < ctx.ix_sma150_20[i]):
        return None
    return Signal(
        checks=[("Stage 2", "the 30-week average (SMA150 %s) is rising; close %s is %.1f%% above it (max 15%%)"
                 % (_inr(s150), _inr(c), (c / s150 - 1) * 100)),
                ("Breakout", "close above the 3-month base high %s (base %.0f%% tall)" % (_inr(hi), (hi - lo) / hi * 100)),
                ("Volume", "%.1fx the 50-day average (needs 2x)" % rv),
                ("Relative strength", "improving over 20 sessions; RS rank %d (needs > 75)" % round(ctx.rs[i])),
                ("Market", "%s not in a Stage 4 decline" % (ctx.index_name or "NIFTY 50"))],
        struct_stop=max(s150, lo), stop_desc="the SMA150 or the base support, the closer",
        t1=None, extra={"t1_pct": 20.0})


def _s08_bull_flag(ctx, i):
    c = ctx.c[i]
    rv = _vol_ratio(ctx, i, 20)
    if rv is None or rv < 1.5 or ctx.rsi14[i] is None or not (50 <= ctx.rsi14[i] <= 70):
        return None
    for f in range(5, 16):
        p = i - f - 1
        if p < 30:
            break
        top = ctx.h[p]
        if max(ctx.h[p + 1:i]) > top:
            continue
        a = p - 15
        q = min(range(a, p - 4), key=lambda k: ctx.l[k])
        pole = top - ctx.l[q]
        if top / ctx.l[q] - 1.0 < 0.10:
            continue
        flag_lo = min(ctx.l[p + 1:i])
        if flag_lo < top - 0.5 * pole:
            continue
        half = (f + 1) // 2
        if max(ctx.h[i - half:i]) > max(ctx.h[p + 1:p + 1 + half]):
            continue                  # flag sloping down or sideways
        if sum(ctx.v[p + 1:i]) / f >= sum(ctx.v[q:p + 1]) / max(1, p + 1 - q):
            continue
        if any(ctx.ema21[k] is None or ctx.c[k] <= ctx.ema21[k] for k in range(p + 1, i + 1)):
            continue
        fh = max(ctx.h[p + 1:i])
        if not (c > fh and ctx.c[i - 1] <= fh):
            continue
        return Signal(
            checks=[("Flagpole", "+%.1f%% from %s (%s) to %s (%s)" % ((top / ctx.l[q] - 1) * 100, _inr(ctx.l[q]),
                                                                    _day(ctx.dates[q], ctx.dates[i]), _inr(top), _day(ctx.dates[p], ctx.dates[i]))),
                    ("Flag", "%d sessions, retraced %.0f%% of the pole on lighter volume, above the EMA21" % (
                        f, (top - flag_lo) / pole * 100)),
                    ("Breakout", "close %s above the flag high %s on %.1fx the 20-day volume" % (_inr(c), _inr(fh), rv)),
                    ("RSI", "%.1f (needs 50-70)" % ctx.rsi14[i])],
            struct_stop=flag_lo, stop_desc="the flag low",
            t1=fh + pole, t1_desc="the measured move (the pole added to the breakout)", t2=fh + 1.5 * pole)
    return None


def _s09_avwap(ctx, i):
    if i < 140:
        return None
    a0, a1 = i - 126, i - 10
    j = max(range(a0, a1), key=lambda k: ctx.v[k])
    if ctx.vavg50p[j] is None or ctx.v[j] < 2.5 * ctx.vavg50p[j]:
        return None
    s_tpv = s_v = 0.0
    av = {}
    for k in range(j, i + 1):
        s_tpv += (ctx.h[k] + ctx.l[k] + ctx.c[k]) / 3.0 * ctx.v[k]
        s_v += ctx.v[k]
        if k >= i - 15:
            av[k] = s_tpv / s_v if s_v else None
    a = av[i]
    atr = ctx.atr[i]
    if a is None or av.get(i - 5) is None or a < av[i - 5]:
        return None
    if any(av[k] is None or ctx.c[k] < av[k] for k in range(i - 2, i + 1)):
        return None
    if min(ctx.l[i - 2:i + 1]) > a + 0.5 * atr:
        return None
    if max(ctx.c[i - 15:i - 2]) < a + 1.0 * atr:
        return None
    c = ctx.c[i]
    if not (ctx.v[i] > ctx.v[i - 1] and c > ctx.o[i]):
        return None
    if ctx.rsi14[i] is None or ctx.rsi14[i] <= 40 or ctx.sma50[i] is None or c <= ctx.sma50[i]:
        return None
    prior_hi = max(ctx.h[i - 60:i])
    return Signal(
        checks=[("Anchor", "volume spike of %s (%.1fx its 50-day average)" % (_day(ctx.dates[j], ctx.dates[i]), ctx.v[j] / ctx.vavg50p[j])),
                ("Pullback", "back to the anchored VWAP %s, 3 closes holding at or above it" % _inr(a)),
                ("Bounce", "up close %s on higher volume; RSI %.1f (needs > 40)" % (_inr(c), ctx.rsi14[i])),
                ("Trend", "above the SMA50 %s; the anchored VWAP is flat or rising" % _inr(ctx.sma50[i]))],
        struct_stop=a - 1.0 * atr, stop_desc="1 x ATR below the anchored VWAP",
        t2=prior_hi if prior_hi > c else None, extra={"avwap": a})


def _s10_rsi_div(ctx, i):
    lows = ctx.lows_confirmed(i, i - 60)
    if len(lows) < 3:
        return None
    (j1, p1), (j2, p2), (j3, p3) = lows[-3:]
    if not (p1 > p2 > p3) or j3 < i - 10:
        return None
    r = ctx.rsi14
    if None in (r[j1], r[j2], r[j3]) or not (r[j1] < r[j2] < r[j3]):
        return None
    if r[i] is None or r[i] <= 30:
        return None
    c, o = ctx.c[i], ctx.o[i]
    body = abs(c - o)
    engulf = c > o and ctx.c[i - 1] < ctx.o[i - 1] and o <= ctx.c[i - 1] and c >= ctx.o[i - 1]
    hammer = (min(o, c) - ctx.l[i]) >= 2.0 * max(body, 1e-9) and ctx.clv[i] >= 0.6
    if not (engulf or hammer):
        return None
    v1 = sum(ctx.v[max(0, j1 - 2):j1 + 3])
    v3 = sum(ctx.v[max(0, j3 - 2):j3 + 3])
    if v3 >= v1:
        return None
    res = ctx.resistance_above(i, c)
    return Signal(
        checks=[("Price", "three lower lows: %s, %s, %s" % (_inr(p1), _inr(p2), _inr(p3))),
                ("RSI", "three higher RSI lows: %.1f, %.1f, %.1f" % (r[j1], r[j2], r[j3])),
                ("Confirmation", "bullish engulfing" if engulf else "hammer"),
                ("Volume", "lighter into the third low"),
                ("RSI now", "%.1f (needs > 30)" % r[i])],
        struct_stop=p3, stop_desc="the lowest low of the pattern",
        t1=res, t1_desc="the first resistance above")


def _s11_qullamaggie(ctx, i):
    c = ctx.c[i]
    if not _rs_ok(ctx, i, 90):
        return None
    rv = _vol_ratio(ctx, i)
    if rv is None or rv < 1.5:
        return None
    for p in range(i - 6, i - 17, -1):
        cons = range(p + 1, i)
        top = ctx.h[p]
        if max(ctx.h[p + 1:i]) > top:
            continue
        ch = max(ctx.h[p + 1:i])
        if not (c > ch and ctx.c[i - 1] <= ch):
            continue
        a = max(0, p - 63)
        if p - 15 <= a:
            continue
        q = min(range(a, p - 14), key=lambda k: ctx.l[k])
        leg = top / ctx.l[q] - 1.0
        if leg < 0.30:
            continue
        cl = min(ctx.l[p + 1:i])
        if (ch - cl) / c > 0.10:
            continue
        k0 = list(cons)
        first = sum((ctx.h[k] - ctx.l[k]) / ctx.c[k] for k in k0[:3]) / 3.0
        last = sum((ctx.h[k] - ctx.l[k]) / ctx.c[k] for k in k0[-3:]) / 3.0
        if last >= first:
            continue
        if not _rising(ctx.ema20, i, 5) or any(ctx.ema20[k] is None or ctx.c[k] < ctx.ema20[k] for k in cons):
            continue
        return Signal(
            checks=[("Prior leg", "+%.0f%% from %s (%s) to %s (%s)" % (leg * 100, _inr(ctx.l[q]), _day(ctx.dates[q], ctx.dates[i]),
                                                                     _inr(top), _day(ctx.dates[p], ctx.dates[i]))),
                    ("Consolidation", "%d sessions in a %.1f%% range, daily range shrinking, above the rising EMA20"
                     % (len(k0), (ch - cl) / c * 100)),
                    ("Breakout", "close %s above %s on %.1fx the 50-day volume (needs 1.5x)" % (_inr(c), _inr(ch), rv)),
                    _rs_text(ctx, i, 90)],
            struct_stop=cl, stop_desc="the consolidation low")
    return None


def _s12_multi_period(ctx, i):
    c = ctx.c[i]
    for r, x in ((ctx.r63, ctx.ix_r63), (ctx.r126, ctx.ix_r126), (ctx.r252, ctx.ix_r252)):
        if r[i] is None or x[i] is None or r[i] <= 0 or r[i] <= x[i]:
            return None
    if ctx.sma50[i] is None or ctx.sma200[i] is None or c <= ctx.sma50[i] or c <= ctx.sma200[i]:
        return None
    if not (_rising(ctx.sma50, i, 20) and _rising(ctx.sma200, i, 20)) or not _rs_ok(ctx, i, 80):
        return None
    kind, text = _pullback_or_fresh_high(ctx, i)
    if kind is None:
        return None
    return Signal(
        checks=[("Strength", "3m %+.1f%%, 6m %+.1f%%, 12m %+.1f%%, each above %s" % (
                    ctx.r63[i] * 100, ctx.r126[i] * 100, ctx.r252[i] * 100, ctx.index_name or "NIFTY 50")),
                ("Trend", "above the rising SMA50 %s and SMA200 %s" % (_inr(ctx.sma50[i]), _inr(ctx.sma200[i]))),
                _rs_text(ctx, i, 80),
                ("Entry", text)],
        extra={"entry_kind": kind})


def _s13_ma_stack(ctx, i):
    a = (ctx.ema10[i], ctx.ema21[i], ctx.sma50[i], ctx.sma200[i])
    if None in a or not (a[0] > a[1] > a[2] > a[3]):
        return None
    if not all(_rising(x, i, 5) for x in (ctx.ema10, ctx.ema21, ctx.sma50, ctx.sma200)):
        return None
    c = ctx.c[i]
    if abs(c / a[0] - 1.0) > 0.05:
        return None
    if ctx.vavg20p[i] is None or ctx.v[i] <= ctx.vavg20p[i] or not _rs_ok(ctx, i, 70):
        return None
    return Signal(
        checks=[("MA stack", "EMA10 %s > EMA21 %s > SMA50 %s > SMA200 %s, all rising" % tuple(_inr(x) for x in a)),
                ("Not extended", "close %s within 5%% of the EMA10" % _inr(c)),
                ("Volume", "%.1fx the 20-day average" % (ctx.v[i] / ctx.vavg20p[i])),
                _rs_text(ctx, i, 70)],
        struct_stop=a[1], stop_desc="the EMA21")


def _s14_adx(ctx, i):
    a, pd, md = ctx.adx[i], ctx.pdi[i], ctx.mdi[i]
    if None in (a, pd, md, ctx.adx[i - 3], ctx.pdi[i - 1], ctx.mdi[i - 1]):
        return None
    if not (a > 25 and a > ctx.adx[i - 3]):
        return None
    if not (pd > md and pd - md > ctx.pdi[i - 1] - ctx.mdi[i - 1]):
        return None
    c = ctx.c[i]
    if ctx.sma50[i] is None or c <= ctx.sma50[i] or ctx.clv[i] < 0.5:
        return None
    if ctx.vavg20p[i] is None or ctx.v[i] <= ctx.vavg20p[i]:
        return None
    sl, _sj = ctx.last_swing_low(i, c)
    return Signal(
        checks=[("ADX", "%.1f and rising over 3 sessions (needs > 25)" % a),
                ("Direction", "+DI %.1f above -DI %.1f, the gap widening" % (pd, md)),
                ("Trend", "close %s above the SMA50, in the upper half of the day's range" % _inr(c)),
                ("Volume", "%.1fx the 20-day average" % (ctx.v[i] / ctx.vavg20p[i]))],
        struct_stop=sl, stop_desc="the recent swing low")


def _s15_residual(ctx, i):
    c = ctx.c[i]
    if ctx.r126_pct[i] is None or ctx.r126_pct[i] < 75:
        return None
    if ctx.ix_r126[i] is None or ctx.r126[i] - ctx.ix_r126[i] <= 0.10:
        return None
    if ctx.sma50[i] is None or ctx.sma200[i] is None or c <= ctx.sma50[i] or c <= ctx.sma200[i]:
        return None
    kind, text = _pullback_or_fresh_high(ctx, i)
    if kind is None:
        return None
    return Signal(
        checks=[("6-month return", "%+.1f%%, top quartile (percentile %d)" % (ctx.r126[i] * 100, round(ctx.r126_pct[i]))),
                ("Residual", "%+.1f points above %s's 6 months" % ((ctx.r126[i] - ctx.ix_r126[i]) * 100,
                                                                   ctx.index_name or "NIFTY 50")),
                ("Trend", "above the SMA50 and SMA200"),
                ("Entry", text)],
        extra={"entry_kind": kind})


def _template(ctx, k):
    """The 8 Trend Template conditions at bar k -> number that hold (None when not computable)."""
    c = ctx.c[k]
    s50, s150, s200 = ctx.sma50[k], ctx.sma150[k], ctx.sma200[k]
    if None in (s50, s150, s200, ctx.sma200[k - 21], ctx.lo52[k], ctx.hi52[k]) or ctx.rs[k] is None:
        return None
    conds = [c > s150 and c > s200, s150 > s200, s200 > ctx.sma200[k - 21], s50 > s150 and s50 > s200, c > s50,
             c >= 1.3 * ctx.lo52[k], c >= 0.75 * ctx.hi52[k], ctx.rs[k] >= 70]
    return sum(conds)


def _s16_template(ctx, i):
    if _template(ctx, i) != 8:
        return None
    prior = [_template(ctx, k) for k in range(i - 20, i)]
    if any(x is None for x in prior) or any(x == 8 for x in prior) or not any(x <= 6 for x in prior):
        return None
    c = ctx.c[i]
    return Signal(
        checks=[("Trend Template", "all 8 conditions hold today for the first time in 20 sessions"),
                ("Averages", "close %s > SMA50 %s > SMA150 %s > SMA200 %s (rising for a month)" % (
                    _inr(c), _inr(ctx.sma50[i]), _inr(ctx.sma150[i]), _inr(ctx.sma200[i]))),
                ("52-week", "%.0f%% above the 52-week low, %.0f%% below the high" % (
                    (c / ctx.lo52[i] - 1) * 100, (1 - c / ctx.hi52[i]) * 100)),
                _rs_text(ctx, i, 70, ge=True)],
        struct_stop=ctx.sma50[i], stop_desc="the SMA50")


def _s17_vw_trend(ctx, i):
    c = ctx.c[i]
    w = ctx.vwap21[i]
    if w is None or ctx.vwap21[i - 5] is None or c <= w or w <= ctx.vwap21[i - 5]:
        return None
    if ctx.updown21[i] is None or ctx.updown21[i] <= 1.5:
        return None
    if ctx.sma50[i] is None or c <= ctx.sma50[i] or not _rs_ok(ctx, i, 70):
        return None
    atr = ctx.atr[i]
    if ctx.l[i] <= w + 0.5 * atr:
        text = "pullback toward the rising 21-day VWAP %s (low %s)" % (_inr(w), _inr(ctx.l[i]))
    elif ctx.hh20p[i] is not None and c > ctx.hh20p[i] and ctx.c[i - 1] <= ctx.hh20p[i - 1]:
        text = "continuation breakout above the 20-day high %s" % _inr(ctx.hh20p[i])
    else:
        return None
    return Signal(
        checks=[("21-day VWAP", "close %s above the rising 21-day VWAP %s" % (_inr(c), _inr(w))),
                ("Up volume", "%.1fx the down volume over 21 sessions (needs 1.5x)" % ctx.updown21[i]),
                ("Trend", "above the SMA50"), _rs_text(ctx, i, 70), ("Entry", text)],
        struct_stop=w, stop_desc="the 21-day VWAP")


def _s18_roc(ctx, i):
    c = ctx.c[i]
    hh = ctx.hh20p[i]
    if hh is None or c <= hh:
        return None
    r, r5 = ctx.roc21[i], ctx.roc21[i - 5]
    if r is None or r5 is None or r <= 0 or r <= r5:
        return None
    rv = _vol_ratio(ctx, i)
    if rv is None or rv < 1.4 or ctx.sma50[i] is None or c <= ctx.sma50[i] or not _rs_ok(ctx, i, 70):
        return None
    return Signal(
        checks=[("Breakout", "close %s above the 20-day high %s" % (_inr(c), _inr(hh))),
                ("ROC(21)", "%+.1f%%, up from %+.1f%% five sessions ago (accelerating)" % (r * 100, r5 * 100)),
                ("Volume", "%.1fx the 50-day average (needs 1.4x)" % rv),
                ("Trend", "above the SMA50"), _rs_text(ctx, i, 70)],
        struct_stop=hh, stop_desc="the prior 20-day high (now support)")


def _s19_hhv(ctx, i):
    c = ctx.c[i]
    hh = ctx.hh20p[i]
    if hh is None or c <= hh:
        return None
    rv = _vol_ratio(ctx, i)
    if rv is None or rv < 1.3 or ctx.sma50[i] is None or c <= ctx.sma50[i] or not _rising(ctx.sma50, i, 5):
        return None
    if not _rs_ok(ctx, i, 60):
        return None
    return Signal(
        checks=[("Breakout", "close %s above the prior 20-day high %s" % (_inr(c), _inr(hh))),
                ("Volume", "%.1fx the 50-day average (needs 1.3x)" % rv),
                ("Trend", "above a rising SMA50 %s" % _inr(ctx.sma50[i])), _rs_text(ctx, i, 60)],
        struct_stop=ctx.l[i], stop_desc="the breakout bar's low")


def _s20_frog(ctx, i):
    c = ctx.c[i]
    if ctx.r126[i] is None or ctx.ix_r126[i] is None or ctx.r126[i] <= 0 or ctx.r126[i] <= ctx.ix_r126[i]:
        return None
    if ctx.id126[i] is None or ctx.id126[i] > _CAL.get("id_tercile", -0.06):
        return None
    if ctx.maxgap126[i] is None or ctx.maxgap126[i] > 0.06:
        return None
    if ctx.sma50[i] is None or ctx.sma200[i] is None or c <= ctx.sma50[i] or c <= ctx.sma200[i]:
        return None
    kind, text = _pullback_or_fresh_high(ctx, i)
    if kind is None:
        return None
    return Signal(
        checks=[("6-month return", "%+.1f%%, above %s's %+.1f%%" % (ctx.r126[i] * 100, ctx.index_name or "NIFTY 50",
                                                                  ctx.ix_r126[i] * 100)),
                ("Smooth gains", "information discreteness %.2f (the smoothest third of momentum stocks)" % ctx.id126[i]),
                ("No big gaps", "largest daily gap %.1f%% in 6 months (max 6%%)" % (ctx.maxgap126[i] * 100)),
                ("Trend", "above the SMA50 and SMA200"), ("Entry", text)],
        extra={"entry_kind": kind})


def _s21_proximity(ctx, i):
    p = max(range(i - 10, i), key=lambda k: ctx.h[k])
    if i - p < 3:
        return None
    top = ctx.h[p]
    if ctx.hi52[p] is None or top < 0.95 * ctx.hi52[p]:
        return None
    pb_lo = min(ctx.l[p:i + 1])
    depth = (top - pb_lo) / top
    if not (0.03 <= depth <= 0.10):
        return None
    if ctx.vavg20p[p] is None or i - p < 2 or sum(ctx.v[p + 1:i]) / (i - p - 1) >= ctx.vavg20p[p]:
        return None
    if ctx.sma50[i] is None or pb_lo <= ctx.sma50[i]:
        return None
    if not (_rising(ctx.ema21, i, 5) or _rising(ctx.sma50, i, 5)):
        return None
    c = ctx.c[i]
    if ctx.clv[i] < 0.5 or ctx.vavg20p[i] is None or ctx.v[i] <= ctx.vavg20p[i]:
        return None
    return Signal(
        checks=[("Near the high", "%s on %s was within 5%% of the 52-week high" % (_inr(top), _day(ctx.dates[p], ctx.dates[i]))),
                ("Pullback", "%.1f%% over %d sessions on lighter volume, holding above the SMA50" % (depth * 100, i - p)),
                ("Bounce", "closed at %d%% of the range on %.1fx the 20-day volume" % (round(ctx.clv[i] * 100),
                                                                                   ctx.v[i] / ctx.vavg20p[i]))],
        struct_stop=pb_lo, stop_desc="the pullback low",
        t1=top, t1_desc="the prior high", t2=None, extra={"pb_depth": top - pb_lo})


def _s22_rsi2(ctx, i):
    c = ctx.c[i]
    if ctx.sma200[i] is None or c <= ctx.sma200[i]:
        return None
    if ctx.rsi2[i] is None or ctx.rsi2[i] >= 10:
        return None
    if any(ctx.o[k] / ctx.c[k - 1] - 1.0 <= -0.03 for k in (i - 1, i)):
        return None
    if ctx.lo52[i] is None or c < 1.05 * ctx.lo52[i]:
        return None
    return Signal(
        checks=[("Trend", "close %s above the SMA200 %s" % (_inr(c), _inr(ctx.sma200[i]))),
                ("RSI(2)", "%.1f (needs below 10)" % ctx.rsi2[i]),
                ("No news gap", "no gap down of 3% or more in the last 2 sessions"),
                ("Not distressed", "%.0f%% above the 52-week low" % ((c / ctx.lo52[i] - 1) * 100))])


def _s23_trend_pullback(ctx, i):
    c = ctx.c[i]
    e20, s50 = ctx.ema20[i], ctx.sma50[i]
    if e20 is None or s50 is None or c <= s50 or e20 <= s50:
        return None
    if not (_rising(ctx.ema20, i, 5) and _rising(ctx.sma50, i, 5)):
        return None
    if ctx.rs[i] is None or ctx.rs[i] < 96:
        return None
    atr = ctx.atr[i]
    if min(ctx.l[i - 2:i + 1]) > e20 + 1.0 * atr:
        return None
    if ctx.clv[i] < 0.5 or ctx.vavg20p[i] is None or ctx.v[i] <= ctx.vavg20p[i]:
        return None
    return Signal(
        checks=[("Trend", "above the SMA50 %s; the EMA20 %s above it, both rising" % (_inr(s50), _inr(e20))),
                _rs_text(ctx, i, 96, ge=True),
                ("Pullback", "came within 1 ATR of the EMA20"),
                ("Bounce", "closed at %d%% of the range on %.1fx the 20-day volume" % (round(ctx.clv[i] * 100),
                                                                                   ctx.v[i] / ctx.vavg20p[i]))],
        struct_stop=e20, stop_desc="the EMA20")


def _close_exit(slug):
    """A rule's exit on a close (checked at the close of each bar in the trade): fn(ctx, k, t) -> reason | None."""
    def ema_cross(ctx, k, t):
        return "EMA9 back below EMA21" if ctx.ema9[k] is not None and ctx.ema9[k] < ctx.ema21[k] else None

    def rsi70(ctx, k, t):
        return "RSI(14) above 70" if ctx.rsi14[k] is not None and ctx.rsi14[k] > 70 and not t["t1_done"] else None

    def sma150(ctx, k, t):
        return "close below the SMA150" if ctx.sma150[k] is not None and ctx.c[k] < ctx.sma150[k] else None

    def ema10(ctx, k, t):
        return ("close below the EMA10" if t["t1_done"] and ctx.ema10[k] is not None and ctx.c[k] < ctx.ema10[k]
                else None)

    def r63neg(ctx, k, t):
        return "3-month return turned negative" if ctx.r63[k] is not None and ctx.r63[k] < 0 else None

    def stack(ctx, k, t):
        if ctx.sma50[k] is not None and ctx.c[k] < ctx.sma50[k]:
            return "close below the SMA50"
        if t["t1_done"] and ctx.ema10[k] is not None and ctx.ema10[k] < ctx.ema21[k]:
            return "EMA10 below EMA21"
        return None

    def adx(ctx, k, t):
        if not t["t1_done"] and ctx.mdi[k] is not None and ctx.mdi[k] > ctx.pdi[k]:
            return "-DI crossed above +DI"
        if t["t1_done"] and ctx.adx[k] is not None and ctx.adx[k] < 20:
            return "ADX below 20"
        return None

    def template(ctx, k, t):
        x = _template(ctx, k)
        return "Trend Template broke" if x is not None and x < 8 else None

    def vwap2(ctx, k, t):
        w0, w1 = ctx.vwap21[k], ctx.vwap21[k - 1]
        if w0 is not None and w1 is not None and ctx.c[k] < w0 and ctx.c[k - 1] < w1 and k - 1 >= t["entry_i"]:
            return "two closes below the 21-day VWAP"
        return None

    def rocneg(ctx, k, t):
        return "ROC(21) turned negative" if ctx.roc21[k] is not None and ctx.roc21[k] < 0 else None

    def low10(ctx, k, t):
        return "close below the 10-day low" if k >= 11 and ctx.c[k] < min(ctx.l[k - 10:k]) else None

    def frog(ctx, k, t):
        if k > t["entry_i"] and abs(ctx.o[k] / ctx.c[k - 1] - 1.0) > 0.05:
            return "a gap of more than 5%"
        if t["t1_done"] and ctx.ema21[k] is not None and ctx.c[k] < ctx.ema21[k]:
            return "close below the EMA21"
        return None

    def rsi2(ctx, k, t):
        if ctx.rsi2[k] is not None and ctx.rsi2[k] > 70:
            return "RSI(2) above 70"
        if ctx.sma200[k] is not None and ctx.c[k] < ctx.sma200[k]:
            return "close below the SMA200"
        return None

    def sma50x2(ctx, k, t):
        if (k - 1 >= t["entry_i"] and ctx.sma50[k] is not None and ctx.sma50[k - 1] is not None
                and ctx.c[k] < ctx.sma50[k] and ctx.c[k - 1] < ctx.sma50[k - 1]):
            return "two closes below the SMA50"
        return None

    return {"ema_crossover": ema_cross, "rsi_pullback": rsi70, "stage_2_breakout": sma150,
            "qullamaggie_breakout": ema10, "multi_period_strength": r63neg, "ma_stack_confluence": stack,
            "adx_trend_momentum": adx, "trend_template_fresh_pass": template, "volume_weighted_trend": vwap2,
            "roc_breakout": rocneg, "hhv_breakout": low10, "frog_in_the_pan": frog, "rsi_reversion": rsi2,
            "trend_pullback": sma50x2}.get(slug)


def _S(slug, number, name, family, hold, rules, exits, fn, approx=(), testable=True, **spec):
    st = Strategy(slug=slug, number=number, name=name, family=family, hold=hold, rules=list(rules), exits=exits,
                  approx=list(approx), testable=testable, **spec)
    st.fn = fn
    st.close_exit = _close_exit(slug)
    return st


STRATEGIES = OrderedDict((s.slug, s) for s in [
    _S("vcp", 1, "VCP (Volatility Contraction Pattern)", "Momentum", "8-15 days",
       ["Price above SMA50 > SMA150 > SMA200", "3 tightening pullbacks in the base, quieter volume in the last",
        "Breakout above the pivot on 1.4x the 50-day volume", "RS rank above 70, within 25% of the 52-week high",
        "Prior uptrend of 25%+; NIFTY 50 above its 200-day average"],
       "stop 1.5 x ATR; half at +2 x ATR, the rest at +4 x ATR; after the first target trail under the swing low; "
       "20 sessions at most", _s01_vcp,
       approx=["contractions read from 3-bar swing highs in the last 65 sessions"],
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.5, t2_atr=4.0, trail="swing", max_hold=20),
    _S("cup_and_handle", 2, "Cup and Handle", "Momentum", "12-20 days",
       ["Prior uptrend of 30%+", "U-shaped cup 12-35% deep over 3+ weeks", "Handle of 5+ sessions in the upper half, "
        "under 12% deep, on lighter volume", "Breakout above the handle on 1.4x the 50-day volume",
        "RS rank 80+, SMA50 above SMA200, NIFTY 50 in an uptrend"],
       "stop 1.5 x ATR; 40% at +2.5 x ATR, the rest at +5 x ATR; trail under the swing low; 25 sessions at most",
       _s02_cup_handle, approx=["the U shape is checked as a cup low in the middle 60% of the cup"],
       stop_atr=1.5, t1_atr=2.5, t1_frac=0.4, t2_atr=5.0, trail="swing", max_hold=25),
    _S("ema_crossover", 3, "EMA Crossover (9/21)", "Trend", "5-15 days",
       ["EMA9 crosses above EMA21", "Close above a flat or rising SMA50", "Volume above the 20-day average",
        "ADX above 20, RSI 50-70", "No resistance within 2%"],
       "stop the tighter of the EMA21 and 1.5 x ATR; half at +1.5 x ATR, the rest at +3 x ATR; then trail 1.5 x ATR "
       "or exit when EMA9 falls back below EMA21; 15 sessions at most", _s03_ema_cross,
       stop_atr=1.5, t1_atr=1.5, t1_frac=0.5, t2_atr=3.0, trail="atr1.5", max_hold=15),
    _S("rsi_pullback", 4, "RSI Pullback", "Mean reversion in a trend", "3-5 days",
       ["Price above the SMA200", "RSI(14) above 70 within 10 sessions, then back to 40-50",
        "Close above a rising EMA21", "Pullback on lighter volume, bounce closing in the upper 60%", "ADX above 20"],
       "stop the tighter of the swing low and 2 x ATR; all out at +1.5 x ATR or when RSI(14) closes above 70; "
       "after 5 sessions trail 5% under the highest close; 15 sessions at most", _s04_rsi_pullback,
       approx=["the 'no earnings within 3 days' rule is not checked (no historical results calendar)"],
       stop_atr=2.0, t1_atr=1.5, t1_frac=1.0, trail="pct5", trail_after_bars=5, max_hold=15),
    _S("vwap_reclaim", 5, "VWAP Reclaim", "Intraday mean reversion", "1-3 days",
       ["Intraday sell-off below VWAP, then a reclaim on 1.5x volume", "Holds above VWAP for 5 minutes"],
       "not tested", None, testable=False,
       approx=["needs years of 5-minute bars; free sources keep about 60 sessions, so it cannot be backtested here "
               "(the picker's intraday 'VWAP pullback and reclaim' setup is the live version)"]),
    _S("power_earnings_gap", 6, "Power Earnings Gap", "Momentum", "5-15 days",
       ["Gap up 5-20% on 2x the 50-day volume", "Holds above the prior resistance for 3 sessions, gap not filled",
        "RS rank above 60, above the SMA50, ADX above 20"],
       "stop under the gap day's low; half at 1.5x the gap day's range above its close, the rest at 3x; trail under "
       "the swing low; 20 sessions at most", _s06_gap,
       approx=["any gap of 5%+ on heavy volume, not only results days (no historical results calendar); the sector "
               "rule is not checked; 'gap range' is read as the gap day's high-low range"],
       stop_atr=None, t1_frac=0.5, trail="swing", max_hold=20),
    _S("stage_2_breakout", 7, "Stage 2 Breakout (Weinstein)", "Trend", "15-40 days",
       ["Rising 30-week average (SMA150)", "Breakout above a 3-month base on 2x the 50-day volume",
        "Relative strength improving, RS rank top quartile", "Not more than 15% above the SMA150",
        "NIFTY 50 not in a Stage 4 decline"],
       "stop the closer of the SMA150 and the base low; half at +20%; the rest trails the SMA150 (close below it "
       "exits); 60 sessions at most", _s07_stage2,
       approx=["the 'top 25% of its sector' rule uses the RS rank instead"],
       stop_atr=None, t1_frac=0.5, max_hold=60),
    _S("bull_flag", 8, "Bull Flag", "Momentum", "3-8 days",
       ["Flagpole of 10%+ in 1-3 weeks", "Flag of 5-15 sessions, under 50% retrace, on lighter volume",
        "Above the EMA21", "Breakout above the flag on 1.5x volume, RSI 50-70"],
       "stop the tighter of the flag low and 1.5 x ATR; half at the measured move, the rest at 1.5x it; trail under "
       "the swing low; 10 sessions at most", _s08_bull_flag,
       approx=["the flag's upper trendline is read as the flag's highest high"],
       stop_atr=1.5, t1_frac=0.5, trail="swing", max_hold=10),
    _S("anchored_vwap", 9, "Anchored VWAP Bounce", "Mean reversion in a trend", "3-10 days",
       ["Anchor at a major volume spike", "Pullback to the anchored VWAP, 2-3 closes holding it",
        "Bounce on rising volume, RSI above 40", "Above the SMA50, anchored VWAP flat or rising"],
       "stop 1 x ATR below the anchored VWAP; half at +1.5 x ATR, the rest at the prior swing high; trail 1.5 x ATR; "
       "15 sessions at most", _s09_avwap,
       approx=["the anchor is the highest-volume session of the last 6 months (at least 2.5x its 50-day average); "
               "earnings and IPO anchors are not used"],
       stop_atr=None, t1_atr=1.5, t1_frac=0.5, trail="atr1.5", max_hold=15),
    _S("triple_rsi_divergence", 10, "Triple RSI Divergence", "Reversal", "5-12 days",
       ["Three lower price lows with three higher RSI lows", "Lighter volume into the pattern",
        "Bullish engulfing or hammer, RSI above 30"],
       "stop under the pattern's lowest low; half at the first resistance, the rest at +2 x ATR; trail 5% under the "
       "highest close; 15 sessions at most", _s10_rsi_div,
       approx=["long side only; the 'near a support level' rule is not checked"],
       stop_atr=None, t1_frac=0.5, t2_atr=2.0, trail="pct5", max_hold=15),
    _S("qullamaggie_breakout", 11, "Qullamaggie Breakout", "Momentum", "up to 25 days",
       ["Prior leg of 30%+ over 1-3 months", "Tight 5-15 session consolidation, daily range shrinking",
        "Above the rising EMA20", "RS rank above 90", "Breakout on 1.5x the 50-day volume"],
       "stop the tighter of the consolidation low and 1.5 x ATR; half at +2 x ATR; the rest exits on a close below "
       "the EMA10; 25 sessions at most", _s11_qullamaggie,
       approx=["'tight' is read as a consolidation range under 10% of the price"],
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.5, max_hold=25),
    _S("multi_period_strength", 12, "Multi-Period Strength", "Momentum", "about 2-6 weeks",
       ["3, 6 and 12-month returns positive and above NIFTY 50", "Above the rising SMA50 and SMA200",
        "RS rank above 80", "Entry on a pullback to the EMA21 or a fresh 20-day high"],
       "stop 2 x ATR; half at +2.5 x ATR; trail under the swing low; exit if the 3-month return turns negative; "
       "30 sessions at most", _s12_multi_period,
       stop_atr=2.0, t1_atr=2.5, t1_frac=0.5, trail="swing", max_hold=30),
    _S("ma_stack_confluence", 13, "MA Stack Confluence", "Trend", "about 2-6 weeks",
       ["EMA10 > EMA21 > SMA50 > SMA200, all rising", "Close within 5% of the EMA10",
        "Volume above the 20-day average", "RS rank above 70"],
       "stop the tighter of 1.5 x ATR and the EMA21; half at +2.5 x ATR; the rest until EMA10 falls below EMA21; "
       "a close below the SMA50 exits; 30 sessions at most", _s13_ma_stack,
       stop_atr=1.5, t1_atr=2.5, t1_frac=0.5, max_hold=30),
    _S("adx_trend_momentum", 14, "ADX Trend Momentum", "Trend", "about 1-4 weeks",
       ["ADX above 25 and rising", "+DI above -DI, the gap widening", "Above the SMA50, close in the upper half",
        "Volume above the 20-day average"],
       "stop the tighter of 1.5 x ATR and the swing low; half at +2 x ATR; trail 1.5 x ATR or exit when ADX falls "
       "below 20; -DI over +DI before the target exits; 20 sessions at most", _s14_adx,
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.5, trail="atr1.5", max_hold=20),
    _S("residual_momentum", 15, "Residual Momentum", "Momentum", "about 2-6 weeks",
       ["6-month return in the top quartile", "More than 10 points above NIFTY 50's 6 months",
        "Above the SMA50 and SMA200", "Entry on a pullback to the EMA21 or a fresh 20-day high"],
       "stop 2 x ATR; half at +2.5 x ATR; trail under the swing low; 30 sessions at most", _s15_residual,
       approx=["no sector index: the residual is taken against NIFTY 50 only; 'top quartile' is the pooled history "
               "of the research universe"],
       stop_atr=2.0, t1_atr=2.5, t1_frac=0.5, trail="swing", max_hold=30),
    _S("trend_template_fresh_pass", 16, "Trend Template Fresh Pass", "Momentum", "about 2-8 weeks",
       ["All 8 Minervini Trend Template conditions hold today", "For the first time in 20 sessions"],
       "stop the tighter of 1.5 x ATR and the SMA50; a third at +2 x ATR; trail under the swing low; exit when the "
       "template breaks; 40 sessions at most", _s16_template,
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.33, trail="swing", max_hold=40),
    _S("volume_weighted_trend", 17, "Volume-Weighted Trend", "Trend", "about 1-4 weeks",
       ["Above a rising 21-day VWAP", "Up volume 1.5x the down volume over 21 sessions", "Above the SMA50",
        "RS rank above 70", "Entry on a pullback toward the VWAP or a continuation breakout"],
       "stop the tighter of 1.5 x ATR and the 21-day VWAP; half at +2 x ATR; trail 1.5 x ATR; two closes below the "
       "VWAP exit; 20 sessions at most", _s17_vw_trend,
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.5, trail="atr1.5", max_hold=20),
    _S("roc_breakout", 18, "ROC Breakout", "Momentum", "about 1-4 weeks",
       ["Close above the 20-day high", "ROC(21) positive and accelerating", "1.4x the 50-day volume",
        "Above the SMA50, RS rank above 70"],
       "stop the tighter of the prior 20-day high and 1.5 x ATR; half at +2 x ATR; trail under the swing low; exit "
       "when ROC(21) turns negative; 20 sessions at most", _s18_roc,
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.5, trail="swing", max_hold=20),
    _S("hhv_breakout", 19, "HHV Breakout (Turtle 20-day)", "Trend", "about 2-8 weeks",
       ["Close above the prior 20-day high", "1.3x the 50-day volume", "Above a rising SMA50", "RS rank above 60"],
       "stop the tighter of the breakout bar's low and 2 x ATR; no target: trail 2 x ATR under the highest close, "
       "or a close below the 10-day low; 40 sessions at most", _s19_hhv,
       stop_atr=2.0, t1_atr=None, t1_frac=0.0, trail="atr2", trail_from_start=True, max_hold=40),
    _S("frog_in_the_pan", 20, "Frog in the Pan", "Momentum", "about 2-6 weeks",
       ["6-month return positive and above NIFTY 50", "Smooth gains (low information discreteness)",
        "No daily gap above 6% in 6 months", "Above the SMA50 and SMA200",
        "Entry on a pullback to the EMA21 or a fresh 20-day high"],
       "stop 2 x ATR; half at +2.5 x ATR; then a close below the EMA21 exits; a gap of more than 5% exits; "
       "30 sessions at most", _s20_frog,
       approx=["'lowest tercile within the momentum cohort' uses a fixed threshold from the pooled history"],
       stop_atr=2.0, t1_atr=2.5, t1_frac=0.5, max_hold=30),
    _S("proximity_pullback", 21, "Proximity Pullback", "Pullback in a trend", "about 1-3 weeks",
       ["Within 5% of the 52-week high before the pullback", "Pullback of 3-10% over 3-10 sessions on lighter volume",
        "Holds above the SMA50 with a rising EMA21 or SMA50", "Bounce closing in the upper half on higher volume"],
       "stop the tighter of the pullback low and 1.5 x ATR; half at the prior high, the rest at twice the pullback "
       "depth above the entry; trail 1.5 x ATR; 15 sessions at most", _s21_proximity,
       stop_atr=1.5, t1_frac=0.5, trail="atr1.5", max_hold=15),
    _S("rsi_reversion", 22, "RSI(2) Reversion", "Mean reversion in a trend", "up to 5 days",
       ["Close above the SMA200", "RSI(2) below 10", "No news gap down in the last 2 sessions",
        "At least 5% above the 52-week low"],
       "stop 2 x ATR; exit on the close when RSI(2) rises above 70 or after 5 sessions; a close below the SMA200 "
       "exits", _s22_rsi2,
       approx=["'gapped down on news' is read as a gap down of 3% or more"],
       stop_atr=2.0, t1_atr=None, t1_frac=0.0, max_hold=5),
    _S("trend_pullback", 23, "Trend Pullback (RS 96+)", "Pullback in a trend", "about 1-4 weeks",
       ["Above the SMA50; EMA20 above it, both rising", "RS rank 96+ (top 4%)", "Pullback within 1 ATR of the EMA20",
        "Bounce closing in the upper half on higher volume"],
       "stop the tighter of 1.5 x ATR and the EMA20; half at +2 x ATR; trail under the swing low; two closes below "
       "the SMA50 exit; 20 sessions at most", _s23_trend_pullback,
       approx=["EasySwing's proprietary grade-A confluence filter is not public and is left out"],
       stop_atr=1.5, t1_atr=2.0, t1_frac=0.5, trail="swing", max_hold=20),
])


def signal(slug, ctx, i):
    st = STRATEGIES[slug]
    if not st.testable or not ctx.ready(i):
        return None
    return st.fn(ctx, i)


# ------------------------------------------------------------------ exits and the backtester

def plan_levels(slug, ctx, i, sig, entry):
    """(stop, t1, t2, stop_desc) for an entry at `entry` after a signal on bar i, by the strategy's exit rules."""
    st = STRATEGIES[slug]
    atr = ctx.atr[i]
    cands = []
    if st.stop_atr is not None:
        cands.append((entry - st.stop_atr * atr, "%g x ATR below the entry" % st.stop_atr))
    if sig.struct_stop is not None and sig.struct_stop < entry:
        cands.append((sig.struct_stop, sig.stop_desc or "the structure"))
    if not cands:
        cands.append((entry - 2.0 * atr, "2 x ATR below the entry"))
    stop, desc = max(cands, key=lambda x: x[0])      # the tighter one
    if entry - stop < MIN_STOP_ATR * atr:
        stop, desc = entry - MIN_STOP_ATR * atr, "%g x ATR below the entry (the rule's stop was closer)" % MIN_STOP_ATR
    t1 = sig.t1
    if slug == "stage_2_breakout":
        t1 = entry * 1.20
    elif slug == "triple_rsi_divergence" and (t1 is None or t1 < entry + 0.5 * atr):
        t1 = entry + 1.0 * atr
    elif slug == "proximity_pullback":
        if t1 is None or t1 <= entry:
            t1 = entry + 1.0 * atr
    elif t1 is None and st.t1_atr is not None:
        t1 = entry + st.t1_atr * atr
    if t1 is not None and t1 <= entry:
        t1 = None
    t2 = sig.t2
    if slug == "proximity_pullback":
        t2 = entry + 2.0 * sig.extra.get("pb_depth", atr)
    elif t2 is None and st.t2_atr is not None:
        t2 = entry + st.t2_atr * atr
    if t2 is not None and (t2 <= entry or (t1 is not None and t2 <= t1)):
        t2 = None
    return stop, t1, t2, desc


def _trail_level(st, ctx, k, t):
    mode = st.trail
    if mode == "swing":
        p, _j = ctx.last_swing_low(k, ctx.c[k])
        return p
    if mode in ("atr1.5", "atr2"):
        m = 1.5 if mode == "atr1.5" else 2.0
        return t["hi_close"] - m * ctx.atr[k] if ctx.atr[k] else None
    if mode == "pct5":
        return t["hi_close"] * 0.95
    return None


def simulate_trade(slug, ctx, i, sig, *, cost_pct=COST_PCT, levels=None):
    """Enter at bar i+1's open and manage by the strategy's exits -> Trade | None (no bar i+1).

    Conservative fills: a bar that opens through the stop exits at the open; a bar touching both the stop and a
    target counts as the stop; close-based exits (a rule's own, the time limit) fill at that bar's close."""
    st = STRATEGIES[slug]
    e_i = i + 1
    if e_i >= ctx.n:
        return None
    entry = ctx.o[e_i]
    atr = ctx.atr[i]
    if not entry or not atr:
        return None
    if levels is None:
        stop0, t1, t2, _d = plan_levels(slug, ctx, i, sig, entry)
    else:
        stop0, t1, t2 = levels(entry, atr)
    risk = entry - stop0
    if risk <= 0:
        return None
    t1_frac = st.t1_frac if t1 is not None else 0.0
    t = {"t1_done": t1 is None, "entry_i": e_i, "hi_close": entry}
    stop = stop0
    left = 1.0
    pnl = 0.0
    reason = None
    k = e_i
    last = min(ctx.n - 1, e_i + st.max_hold - 1)
    trail_on = st.trail_from_start
    close_exit = st.close_exit
    while k <= last:
        o, h, l, c = ctx.o[k], ctx.h[k], ctx.l[k], ctx.c[k]
        if k > e_i and o <= stop:
            pnl += left * (o - entry)
            left, reason = 0.0, "stop (gap)"
            break
        if l <= stop:
            pnl += left * (stop - entry)
            left, reason = 0.0, ("trailing stop" if stop > stop0 else "stop")
            break
        if not t["t1_done"]:
            if h >= t1:
                fill = max(t1, o) if k > e_i else t1
                frac = t1_frac if t1_frac < 1.0 else left
                pnl += frac * (fill - entry)
                left -= frac
                t["t1_done"] = True
                trail_on = trail_on or st.trail is not None
                if left <= 1e-9:
                    reason = "target"
                    break
        if t["t1_done"] and t2 is not None and h >= t2:
            pnl += left * (max(t2, o) - entry)
            left, reason = 0.0, "target 2"
            break
        t["hi_close"] = max(t["hi_close"], c)
        if close_exit is not None:
            why = close_exit(ctx, k, t)
            if why:
                pnl += left * (c - entry)
                left, reason = 0.0, why
                break
        if k == last:
            pnl += left * (c - entry)
            left, reason = 0.0, "time limit"
            break
        if not trail_on and st.trail_after_bars and k - e_i + 1 >= st.trail_after_bars:
            trail_on = True
        if trail_on and st.trail is not None:
            lv = _trail_level(st, ctx, k, t)
            if lv is not None and lv > stop and lv < c:
                stop = lv
        k += 1
    if left > 1e-9:          # ran out of data: mark at the last close
        pnl += left * (ctx.c[k - 1 if k > ctx.n - 1 else k] - entry)
        reason = "open (end of data)"
        k = min(k, ctx.n - 1)
    r_gross = pnl / risk
    r = r_gross - (cost_pct / 100.0) * entry / risk
    return Trade(slug=slug, i=i, entry_i=e_i, exit_i=k, entry=entry, stop=stop0, r=r, r_gross=r_gross,
                 stop_atr=risk / atr, t1_atr=((t1 - entry) / atr) if t1 is not None else None,
                 t2_atr=((t2 - entry) / atr) if t2 is not None else None, exit_reason=reason,
                 date=ctx.dates[i].isoformat())


def backtest(slug, ctx, start=0, end=None, cost_pct=COST_PCT):
    """Every signal of `slug` on ctx from bar `start`, one trade at a time (no new entry while one is open)."""
    end = ctx.n - 1 if end is None else min(end, ctx.n - 1)
    out = []
    i = max(start, 252)
    while i < end:
        sig = signal(slug, ctx, i)
        if sig is not None:
            tr = simulate_trade(slug, ctx, i, sig, cost_pct=cost_pct)
            if tr is not None:
                out.append(tr)
                i = max(i + 1, tr.exit_i)
                continue
        i += 1
    return out


def baseline(slug, ctx, params, step=5, start=252, cost_pct=COST_PCT):
    """Random entry with the same exits: every `step`-th bar, with the strategy's median stop / target distances
    in ATR (`params` = {"stop_atr", "t1_atr", "t2_atr"}) and its trailing and close rules."""
    sa, ta1, ta2 = params.get("stop_atr"), params.get("t1_atr"), params.get("t2_atr")
    if not sa:
        return []

    def lv(entry, atr):
        return (entry - sa * atr, (entry + ta1 * atr) if ta1 else None, (entry + ta2 * atr) if ta2 else None)

    out = []
    empty = Signal(checks=[])
    for i in range(start, ctx.n - 1, step):
        if not ctx.ready(i):
            continue
        tr = simulate_trade(slug, ctx, i, empty, cost_pct=cost_pct, levels=lv)
        if tr is not None:
            out.append(tr)
    return out


def excursions(ctx, i, stop, entry=None):
    """Max % gain from the entry (bar i+1's open) reached BEFORE the stop was touched, within each of HORIZONS
    sessions; a bar touching the stop ends the count (its high is not used). -> [pct per horizon] | None."""
    e_i = i + 1
    if e_i >= ctx.n:
        return None
    entry = ctx.o[e_i] if entry is None else entry
    out = []
    best = 0.0
    k = e_i
    hz = list(HORIZONS)
    stopped = False
    for n_s in range(1, hz[-1] + 1):
        if k < ctx.n and not stopped:
            if (k > e_i and ctx.o[k] <= stop) or ctx.l[k] <= stop:
                stopped = True
            else:
                best = max(best, ctx.h[k] / entry - 1.0)
        if n_s in HORIZONS:
            out.append(round(best * 100, 2) if (k < ctx.n or stopped) else None)
        k += 1
    return out


# ------------------------------------------------------------------ the research file

_RESEARCH = {"loaded": False, "data": None, "path": None}
_RES_LOCK = threading.Lock()


def load_research(path=None):
    """The shipped research (nsetrader/data/strategy_research.json), cached; None when missing. Installs its
    calibration grids."""
    path = path or os.environ.get("NSETRADER_STRATEGY_RESEARCH") or RESEARCH_PATH
    with _RES_LOCK:
        if _RESEARCH["loaded"] and _RESEARCH["path"] == path:
            return _RESEARCH["data"]
        data = None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        _RESEARCH.update(loaded=True, data=data, path=path)
    if data and data.get("calibration"):
        set_calibration(data["calibration"])
    return data


def top5():
    """The five most reliable strategies of the research, best first ([] without the research file)."""
    d = load_research()
    return [s for s in (d or {}).get("top5", []) if s in STRATEGIES]


def _horizon_index(sessions):
    """The largest HORIZONS entry <= sessions (conservative), as (index, sessions used)."""
    k = bisect.bisect_right(HORIZONS, int(sessions)) - 1
    k = max(0, k)
    return k, HORIZONS[k]


def record_for(slug, symbol, target_pct=None, sessions=None):
    """This strategy's past record on `symbol` (and pooled over the research's NIFTY 50) -> dict.

    With the strategy's own exits: trades, wins, average net R. With target_pct and sessions: how many past
    signals reached +target_pct before the strategy's stop within the sessions (the largest research horizon
    not above them). Never a probability: counts of what happened."""
    d = load_research() or {}
    st = (d.get("strategies") or {}).get(slug) or {}
    out = {"strategy": slug, "symbol": symbol, "available": bool(st), "note": RECORD_NOTE}
    if not st:
        out["reason"] = "the research file is missing" if not d else "this strategy was not researched"
        return out
    researched = (d.get("meta") or {}).get("symbols")
    out["in_research"] = researched is None or symbol in researched
    if not out["in_research"]:
        uni = re.sub(r"(\D)(\d)", r"\1 \2", ((d.get("meta") or {}).get("universe") or "").upper(), count=1)
        out["label"] = "no record: %s was not in the researched list (%s, 300+ sessions of history)" % (symbol, uni)
    own = (st.get("per_stock") or {}).get(symbol)
    if own:
        n, wins, avg_r = own[0], own[1], own[2]
        out["own_exits"] = {"n": n, "wins": wins, "win_rate": round(wins / n, 4) if n else None,
                            "avg_r": avg_r, "since": d.get("meta", {}).get("from")}
    else:
        out["own_exits"] = None
    pooled = st.get("pooled", {}).get("nifty50")
    out["nifty50"] = pooled
    if target_pct is not None and sessions:
        hk, used = _horizon_index(sessions)
        ex = (st.get("excursions") or {}).get(symbol) or []
        hits = n = 0
        for row in ex:
            val = row[2 + hk] if len(row) > 2 + hk else None
            if val is None:
                continue
            n += 1
            hits += val >= target_pct
        pool_hits = pool_n = 0
        for sym, rows in (st.get("excursions") or {}).items():
            if sym not in d.get("meta", {}).get("nifty50", []):
                continue
            for row in rows:
                val = row[2 + hk] if len(row) > 2 + hk else None
                if val is None:
                    continue
                pool_n += 1
                pool_hits += val >= target_pct
        out["target"] = {"target_pct": target_pct, "sessions": int(sessions), "sessions_used": used,
                         "n": n, "hits": hits, "hit_rate": round(hits / n, 4) if n else None,
                         "nifty50_n": pool_n, "nifty50_hits": pool_hits,
                         "nifty50_hit_rate": round(pool_hits / pool_n, 4) if pool_n else None}
        if not out["in_research"]:
            verdict, label = "no_record", out["label"]
        elif n < RELIABLE_MIN_N:
            verdict, label = "too_few", "too few past signals on this stock to judge (%d)" % n
        elif hits / n >= 0.5:
            verdict, label = "reliable", "reliable on this stock: +%g%% came before the stop in %d of %d past signals" % (
                target_pct, hits, n)
        else:
            verdict, label = "unreliable", "not reliable on this stock: +%g%% came before the stop in only %d of %d" % (
                target_pct, hits, n)
        out["target"]["verdict"] = verdict
        out["target"]["label"] = label
        out["reliable"] = verdict == "reliable"
    return out
