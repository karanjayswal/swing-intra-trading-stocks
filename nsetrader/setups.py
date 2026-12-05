"""Setup detectors for swing (daily) and intraday (5-minute) trades (DESIGN.md §4.6, §5).

Every detector answers one question: "at the close of bar i, is there a long setup, and if so where
exactly do I buy, where is the stop, and what does the chart say about the target?" They read only
bars <= i (and, for intraday, daily bars of EARLIER sessions), so

    detect_swing_at(daily, i)    == detect_swing_at(daily.upto(i), i)
    detect_intraday_at(m5, i, d) == detect_intraday_at(m5.upto(i), i, d truncated before the session)

tests/test_setups.py checks that equality on real NSE data for every detector. Swing pivots (swing
highs/lows) need bars on their right; a pivot is used only once it is CONFIRMED at or before bar i.

Public API
  Setup                                   the result (contract fields + `meta`, see below)
  detect_swing_at(daily, i, index=None)   all swing setups at daily bar i, best score first
  detect_intraday_at(intraday, i, daily, index=None)
                                          all intraday setups at 5-minute bar i
  detect_next_session(daily, index=None)  pre-market plans for the next session (intraday style)
  SWING_DETECTORS / INTRADAY_DETECTORS / NEXT_SESSION_DETECTORS
                                          {setup_id: fn}; swing and next-session fn(daily, i, index=None),
                                          intraday fn(intraday, i, daily, index=None) -> Setup | None
  history(series, setup_id=None, index=None, *, daily=None, start=None, end=None)
                                          [(i, Setup), ...] for every bar, indicators computed once
  `index` is the NIFTY 50 daily Series (data.index_series()); without it relative strength is left
  out of the score (the other parts are re-weighted), nothing else changes.

Indicators are computed once per Series object and cached (LRU of 64, keyed on the object and a
fingerprint of its length and last bar), so calling a detector in a loop over i costs O(1) per call
after the first. Treat a Series as immutable once it has been passed in.

Common rules, swing (daily bars)
  Entry. Each setup has a TRIGGER level. If the trigger fired on bar i (the close crossed it) and the
    close is still within 1% of it, entry_type "market": buy at the next session near the close
    (entry = close rounded UP to the tick). If the close already ran more than 1% past the trigger,
    the bar is extended: buy-stop one tick above that bar's high instead, and if the close is more
    than 1 x ATR past the trigger the setup is dropped (too extended to chase). If the trigger has not
    fired yet (a reversal bar, a flag, a squeeze), entry_type "stop": buy-stop one tick above the
    trigger, i.e. the first valid price strictly above it. The idea is valid for 2 sessions after bar
    i (valid_until = ISO date).
  Stop. The structure low named by the setup (swing low, flag low, pullback low, reversal-bar low,
    squeeze-box low) minus 0.25 x ATR(14), then the distance below entry is clamped to
    [0.5 x ATR, min(3 x ATR, 10% of entry)]; stop_basis says which applied. A clamped stop is no
    longer at the structure and the cleanliness score drops.
  Chart target (ta_target). The nearest "meaningful" resistance at least 0.5 x ATR above entry:
    confirmed swing highs (5 bars each side) of the last 52 weeks, the 20-day high, the 52-week high,
    plus the setup's measured move (flag pole, breakout box) or, for the oversold bounce, the 20-day
    EMA. None when nothing qualifies (no overhead resistance in 52 weeks and no measured move).
    "Room to resistance" in the score uses real resistance only (swing highs, 20-day / 52-week high,
    previous day's / today's high), never a projection such as a measured move.
  Rounding via market.round_to_tick: entry UP, stop DOWN, target DOWN.

Common rules, intraday (5-minute bars, IST)
  Signals only from bars that START at or after 09:30 and END before 14:30 (bar end = start + 5 min;
  market.py's entry window is half-open, so a bar ending at 14:30 is too late). Entry: market at the
  close when it is within 0.5% of the trigger, otherwise buy-stop one tick above the signal bar's high,
  dropped when the close is more than 0.5 x daily ATR past the trigger. valid_until is an IST datetime
  inside the entry window: the end of the next bar for a market entry, otherwise 15 minutes after the
  signal bar, never later than 14:30. Stop one tick below the structure, with the distance kept within
  0.3% to 2% of entry (DESIGN §5). Daily context (previous day's high/close, daily ATR, EMAs, ADX,
  resistance) comes from the last daily bar BEFORE the session; without at least 14 such daily bars
  there are no intraday setups. The intraday chart target is the nearest resistance at least
  max(0.3%, 0.15 x daily ATR) above entry and at most 2 x daily ATR away (a level beyond one day's
  plausible range is no target for a day trade); otherwise None.

Score (0-100) = points / available points x 100 from:
  Trend 25 (close and EMA20/50/200 alignment, EMA50 rising; long-term only for the oversold bounce;
  intraday adds EMA9 > EMA21 and close > VWAP), ADX 15 (20-45 with +DI > -DI is best), relative
  strength vs NIFTY 50 over 63 sessions 15, volume 15 (expansion on triggers, contraction in pauses),
  room to the nearest resistance in R 15 (2R or more is full marks), cleanliness 15 (not extended from
  EMA20/VWAP, strong close location, stop at the structure). Next-session plans add a daily-range
  part (ATR %). `signals` lists each part and each rule check as {"name", "value", "ok"}; `reasons`
  are plain sentences with the prices and dates to check on the chart.

Smart Money Concepts setups (DESIGN §10.7). Swing, on daily bars: smc_choch_ob (a bullish CHoCH, then the first
pullback into its order block in the discount half of a bullish dealing range; buy-stop above the retest bar; stop
below the block minus 0.25 x ATR), smc_sweep_reversal (a sell-side liquidity sweep closing back inside, then the
first bullish displacement bar; stop below the sweep low) and smc_fvg_fill (bullish swing structure, a bullish FVG
traded into and closed back above; stop below the gap). Intraday, the same three rules on 15-minute bars built from
the 5-minute series (smc_choch_ob_15m, smc_sweep_reversal_15m, smc_fvg_fill_15m): a 15-minute bar is read only on
the 5-minute bar that completes it (the bucket's last slot, inside 09:30-14:30), with the intraday entry, 0.3%-2%
stop and target rules. Their facts come from nsetrader.smc.Timeline (the causal engine of
docs/research/smc-spec.md; daily or 15m parameters) captured bar by bar, so they obey the same no-look-ahead rule;
ta_target also considers the nearest buy-side liquidity (an untouched pivot high). Each one's reasons end with
smc.EVIDENCE_NOTE: on NSE history SMC did not improve the odds, and they get no bonus anywhere.
Measured on the fixtures through simulate.analogs (in-sample, 2024-11 .. 2026-11), against the same stock entered
at every close with the same stop % and target (difference in points, 95% week-block interval):
  swing, 50 NIFTY 50 stocks, +3% within 5 sessions: smc_choch_ob 51 signals / 22 trades, 45% target first, +11
  [-12, +34]; smc_sweep_reversal 180 / 127, 47%, +13 [-2, +26]; smc_fvg_fill 726 / 608, 29%, -3 [-8, +3] (the 7
  classic setups pooled 30%).
  intraday, 15 names x 246 sessions, +0.8% before the flat-by: smc_choch_ob_15m 90 / 45, 16%, -3 [-11, +5];
  smc_sweep_reversal_15m 252 / 190, 24%, +4 [-1, +12]; smc_fvg_fill_15m 1173 / 1168, 18%, +1 [-2, +4]; average
  R before charges negative for all three.
None of the six intervals excludes zero.

`Setup.meta` (an addition to the §4.6 contract) carries the numbers behind the decision: "date"
(bar date), "time" (intraday bar end), "trigger", "trigger_fired", "entry_mode" ("market" |
"extended" | "pending"), "atr", "atr_pct", "structure", "stop_clamp" (None | "min" | "max"),
"risk_pct", "nearest_resistance", "room_r", "rs_3m", "rvol", "measured_move", "instruction",
"score_parts" {name: [points, max]}, and for next-session plans "provisional": True and
"session_date"; the SMC setups add "smc" (the pattern's levels and dates, e.g. "ob_top", "swept_level",
"fvg_top", "bsl_target").

Intraday SHORT setups (added 2026-12-01, docs/design/shorts-zones.md): detect_intraday_short_at(intraday, i,
daily, index=None) and detect_next_session_short_at(daily, i, index=None), registries SHORT_INTRADAY_DETECTORS
(orb_breakdown, vwap_rejection, pdl_breakdown, gap_down_and_go) and SHORT_NEXT_SESSION_DETECTORS
(next_weak_close, next_nr7_support, next_downtrend); history() runs them when their ids are named. They mirror
the long rules (each rule in its docstring) and return Setups with side "short" (Setup.side, default "long"):
stop above the entry, chart target = the nearest support below, entry / sell-stop rounded DOWN, stop UP,
target UP. meta adds "side", "order_below" (the price a sell-stop sits one tick below), "previous_low",
"nearest_support". The long detectors, registries and their results are unchanged.
"""

import bisect
import datetime
import math
import threading
from collections import OrderedDict
from dataclasses import asdict, dataclass, field

from nsetrader import indicators as ind
from nsetrader import market
from nsetrader import smc as _smc
from nsetrader import strategies as _strategies

__all__ =["Setup", "detect_swing_at", "detect_intraday_at", "detect_next_session",
           "detect_next_session_at", "history", "SWING_DETECTORS", "INTRADAY_DETECTORS",
           "NEXT_SESSION_DETECTORS", "SETUP_LABELS", "clear_cache", "detect_intraday_short_at",
           "detect_next_session_short_at", "SHORT_INTRADAY_DETECTORS", "SHORT_NEXT_SESSION_DETECTORS",
           "SHORT_SETUP_IDS", "SHORT_SETUP_LABELS", "is_short_setup", "STRATEGY_DETECTORS",
           "STRATEGY_SETUP_IDS", "strategy_setup_id", "is_strategy_setup"]

# ------------------------------------------------------------------ constants (documented above)

ATR_N = 14
SWING_STOP_BUFFER_ATR = 0.25
SWING_STOP_MIN_ATR = 0.5
SWING_STOP_MAX_ATR = 3.0
SWING_STOP_MAX_PCT = 10.0
SWING_MARKET_WITHIN_PCT = 1.0
SWING_MAX_CHASE_ATR = 1.0
SWING_VALID_SESSIONS = 2
TARGET_MIN_ATR = 0.5

INTRA_STOP_MIN_PCT = 0.3
INTRA_STOP_MAX_PCT = 2.0
INTRA_MARKET_WITHIN_PCT = 0.5
INTRA_MAX_CHASE_ATR = 0.5
INTRA_VALID_MINUTES = 15
INTRA_TARGET_MIN_PCT = 0.3
INTRA_TARGET_MAX_ATR = 2.0

# Pre-market estimate of the 09:15-09:30 range from daily data, calibrated on 600 real sessions
# (10 NIFTY stocks x 60 sessions to 2026-11-23): median ORB high - previous close = 0.17 x ATR14
# (mean 0.23), median ORB range = 0.42 x ATR14.
EXPECTED_ORB_HIGH_ATR = 0.2
EXPECTED_ORB_RANGE_ATR = 0.42
NEXT_MIN_ATR_PCT = 1.0

RS_SESSIONS = 63

_EPOCH_ORD = datetime.date(1970, 1, 1).toordinal()
_IST_OFF = 19800
_OPEN_S = 9 * 3600 + 15 * 60
_ORB_END_S = 9 * 3600 + 30 * 60
_ENTRY_END_S = 14 * 3600 + 30 * 60

SETUP_LABELS = {
    "breakout_20d": "20-day breakout on volume",
    "breakout_52w": "52-week-high breakout",
    "pullback_ema20": "Pullback to the 20-day EMA in an uptrend",
    "bull_flag": "Bull flag",
    "squeeze_breakout": "Volatility squeeze breakout",
    "oversold_bounce": "Oversold bounce in a long-term uptrend",
    "momentum_turn": "Momentum turn (MACD / Supertrend) with ADX above 20",
    "orb_breakout": "Opening-range breakout (09:15-09:30 high)",
    "vwap_reclaim": "VWAP pullback and reclaim in an uptrend",
    "pdh_breakout": "Previous-day-high breakout",
    "gap_and_go": "Gap and go (gap up holding the opening range)",
    "smc_choch_ob": "SMC: bullish CHoCH, then a retest of its order block in discount",
    "smc_sweep_reversal": "SMC: sell-side liquidity sweep with bullish displacement",
    "smc_fvg_fill": "SMC: bullish fair value gap filled in an uptrend, close back above it",
    "smc_choch_ob_15m": "SMC 15-minute: bullish CHoCH, then a retest of its order block in discount",
    "smc_sweep_reversal_15m": "SMC 15-minute: sell-side liquidity sweep with bullish displacement",
    "smc_fvg_fill_15m": "SMC 15-minute: bullish fair value gap filled in an uptrend, close back above it",
    "next_strong_close": "Next session: strong close near the high on volume",
    "next_nr7_inside": "Next session: NR7 / inside day under resistance",
    "next_trend": "Next session: clean uptrend with enough range",
}


@dataclass
class Setup:
    id: str
    label: str
    style: str
    entry_type: str
    entry: float
    stop: float
    stop_basis: str
    ta_target: "float | None"
    ta_basis: "str | None"
    score: float
    signals: list
    reasons: list
    valid_until: str
    bar_index: int
    meta: dict = field(default_factory=dict)
    side: str = "long"          # (addition 2026-12-01) "short" for the intraday short setups

    def to_dict(self):
        return asdict(self)


# ------------------------------------------------------------------ small helpers

def _inr(x):
    return market.format_inr(x)


def _day(d, ref=None):
    """'Fri 20 Nov' like the UI; with `ref` (the bar being read), the year is added when it differs."""
    out = "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))
    if ref is not None and ref.year != d.year:
        out += " %d" % d.year
    return out


def _wday(d):
    return _day(d)


def _pts(x, lo, hi, maxp):
    """Linear points: x <= lo -> 0, x >= hi -> maxp."""
    if x is None:
        return 0.0
    if hi == lo:
        return maxp if x >= hi else 0.0
    f = (x - lo) / (hi - lo)
    return maxp * min(1.0, max(0.0, f))


def _tick_above(price):
    """The first valid price strictly above `price` (exactly one tick above a tick-aligned level)."""
    base = market.round_to_tick(price, "down")
    nxt = market.round_to_tick(base + market.tick_size(base), "up")
    if nxt <= price:
        nxt = market.round_to_tick(nxt + market.tick_size(nxt), "up")
    return nxt


def _tick_below(price):
    """The last valid price strictly below `price` (the tick of the band just below it is used, so
    below Rs 250.00 it is 249.99)."""
    prv = market.round_to_tick(price, "down")
    if prv >= price:
        prv = market.round_to_tick(prv - market.tick_size(max(prv - 1e-6, 0.0)), "down")
    return max(prv, 0.0)


def _flat_by(d):
    """The flat-by time for session date d as "HH:MM" (market.flat_by: 15:05 before 2026-12-07 because of
    the closing auction, 15:15 after; FLAT_BY when an older market.py has no flat_by)."""
    fn = getattr(market, "flat_by", None)
    return (fn(d) if fn else market.FLAT_BY).strftime("%H:%M")


def _r4(x):
    return None if x is None else round(float(x), 4)


def _date_of(t):
    return datetime.date.fromordinal(_EPOCH_ORD + (int(t) + _IST_OFF) // 86400)


def _argmax(arr, a, b):
    """Index of the max of arr[a:b] (last one on ties)."""
    best = a
    for k in range(a, b):
        if arr[k] >= arr[best]:
            best = k
    return best


def _argmin(arr, a, b):
    best = a
    for k in range(a, b):
        if arr[k] <= arr[best]:
            best = k
    return best


# ------------------------------------------------------------------ cache

_CACHE_MAX = 64
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _fp(s):
    if s is None:
        return None
    n = len(s.t)
    if not n:
        return (s.interval, 0)
    return (s.interval, n, s.t[0], s.t[-1], s.o[-1], s.h[-1], s.l[-1], s.c[-1], s.v[-1])


def _cached(kind, objs, build):
    key = (kind,) + tuple(id(o) for o in objs)
    fp = tuple(_fp(o) for o in objs)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[1] == fp and all(a is b for a, b in zip(hit[0], objs)):
            _CACHE.move_to_end(key)
            return hit[2]
    ctx = build()
    with _CACHE_LOCK:
        _CACHE[key] = (tuple(objs), fp, ctx)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return ctx


def clear_cache():
    """Drop every cached indicator context."""
    with _CACHE_LOCK:
        _CACHE.clear()


# ------------------------------------------------------------------ daily context

class _Daily:
    """Indicators for one daily Series, computed once. Every array is causal."""

    def __init__(self, s, index=None):
        self.s = s
        self.index = index
        n = self.n = len(s)
        self.o, self.h, self.l, self.c = s.o, s.h, s.l, s.c
        self.v = [float(x or 0) for x in s.v]
        self.dates = [_date_of(t) for t in s.t]
        h, l, c, v = self.h, self.l, self.c, self.v
        self.ema20 = ind.ema(c, 20)
        self.ema50 = ind.ema(c, 50)
        self.ema200 = ind.ema(c, 200)
        self.atr = ind.atr(h, l, c, ATR_N)
        self.rsi14 = ind.rsi(c, 14)
        self.rsi2 = ind.rsi(c, 2)
        self.macd, self.macd_sig, _hist = ind.macd(c)
        _mid, _up, _lo, self.bw = ind.bollinger(c, 20, 2.0)
        self.bw_min120 = ind.rolling_min(self.bw, 120)
        self.adx, self.pdi, self.mdi = ind.adx(h, l, c, 14)
        self.st, self.st_dir, self.st_up, self.st_lo = ind.supertrend(h, l, c, 10, 3.0, bands=True)
        self.vavg20 = ind.sma(v, 20)
        self.hh20 = ind.rolling_max(h, 20)
        self.ll20 = ind.rolling_min(l, 20)
        self.nr7 = ind.narrow_range(h, l, 7)
        self.inside = ind.inside_bar(h, l)
        self.clv = ind.close_location(h, l, c)
        hh252 = ind.rolling_max(h, 252)
        self.hi52 = [None] * n
        run = -math.inf
        for k in range(n):
            if k < 251:
                run = max(run, h[k])
                self.hi52[k] = run if k >= 199 else None
            else:
                self.hi52[k] = hh252[k]
        self.ph = ind.swing_points(h, 5, 5, "high")
        self.ph_confirm = [p[0] for p in self.ph]
        self.pl = ind.swing_points(l, 3, 3, "low")
        self.pl_confirm = [p[0] for p in self.pl]
        # relative strength vs the index, aligned by date (index date <= stock date)
        self.index_name = None
        self.rs = [None] * n
        self.stock_ret = [None] * n
        self.index_ret = [None] * n
        if index is not None and len(index):
            self.index_name = index.symbol
            idates = [_date_of(t) for t in index.t]
            ix = [None] * n
            for k in range(n):
                p = bisect.bisect_right(idates, self.dates[k]) - 1
                if p >= 0 and (self.dates[k] - idates[p]).days <= 7:
                    ix[k] = index.c[p]
            for k in range(RS_SESSIONS, n):
                a, b = ix[k - RS_SESSIONS], ix[k]
                if a and b and c[k - RS_SESSIONS]:
                    sr = c[k] / c[k - RS_SESSIONS] - 1.0
                    xr = b / a - 1.0
                    self.stock_ret[k], self.index_ret[k] = sr, xr
                    self.rs[k] = (1.0 + sr) / (1.0 + xr) - 1.0

    def vol_avg_prior(self, i):
        """Mean volume of the 20 bars before i."""
        return self.vavg20[i - 1] if i >= 1 else None

    def smc(self):
        """The SMC timeline of this series (nsetrader.smc.Timeline, daily parameters), built on first use and
        shared through the cache by every index variant of the same Series."""
        tl = getattr(self, "_smc_tl", None)
        if tl is None:
            s = self.s
            tl = self._smc_tl = _cached("smc", (s,), lambda: _smc.Timeline(s, "1d"))
        return tl

    def recent_swing_low(self, i, below, lookback=30, fallback_bars=10):
        """(price, bar) of the most recent swing low (3 bars each side) CONFIRMED by bar i, pivot
        within `lookback` bars and below `below`; else the lowest low of the last `fallback_bars`."""
        k = bisect.bisect_right(self.pl_confirm, i)
        for idx in range(k - 1, -1, -1):
            _ci, j, p = self.pl[idx]
            if j < i - lookback:
                break
            if p < below:
                return p, j, "the swing low"
        j = _argmin(self.l, max(0, i - fallback_bars + 1), i + 1)
        return self.l[j], j, "the %d-day low" % fallback_bars

    def resistances(self, i, above, extra=(), include_current=False):
        """Resistance levels above `above`, ascending: [(price, basis, is_resistance)]. Causal at bar i.

        Confirmed swing highs (5 bars each side) whose pivot is within 252 bars, the 20-day high and the
        52-week high. Those two exclude bar i itself unless include_current (bar i is the session that
        just happened when planning the NEXT session); a breakout bar's own high is not resistance.
        `extra` adds (price, basis[, is_resistance]) items; without the flag they are projections
        (measured moves, the mean) that can be targets but do not count as overhead resistance."""
        cands = []
        k = bisect.bisect_right(self.ph_confirm, i)
        for idx in range(k - 1, -1, -1):
            _ci, j, p = self.ph[idx]
            if j < i - 252:
                break
            if p > above:
                cands.append((p, "swing high of %s on %s" % (_inr(p), _day(self.dates[j], self.dates[i])), True))
        r = i if include_current else i - 1
        if r >= 0 and self.hh20[r] is not None and self.hh20[r] > above:
            cands.append((self.hh20[r], "20-day high %s" % _inr(self.hh20[r]), True))
        if r >= 0 and self.hi52[r] is not None and self.hi52[r] > above:
            cands.append((self.hi52[r], "52-week high %s" % _inr(self.hi52[r]), True))
        for x in extra:
            p, basis = x[0], x[1]
            real = x[2] if len(x) > 2 else False
            if p is not None and p > above:
                cands.append((p, basis, real))
        cands.sort(key=lambda x: (x[0], not x[2]))
        out = []
        for p, basis, real in cands:
            if out and abs(p - out[-1][0]) <= 0.001 * p:
                q = out[-1]
                if basis not in q[1]:
                    out[-1] = (q[0], q[1] + "; " + basis, q[2] or real)
                continue
            out.append((p, basis, real))
        return out


def _daily_ctx(daily, index=None):
    return _cached("daily", (daily, index), lambda: _Daily(daily, index))


# ------------------------------------------------------------------ swing building blocks

def _norm_i(i, n):
    i = int(i)
    if i < 0:
        i += n
    if i < 0 or i >= n:
        raise IndexError("bar index %d out of range for %d bars" % (i, n))
    return i


def _entry_fired(ctx, i, level, within_pct, max_chase, tick_trigger_desc):
    """Entry when the trigger fired on bar i: market within `within_pct`, else buy-stop above the
    bar's high, None when the close is more than `max_chase` past the level."""
    c = ctx.c[i]
    if c <= level * (1.0 + within_pct / 100.0):
        return {"type": "market", "entry": market.round_to_tick(c, "up"), "trigger": level, "level": level,
                "fired": True, "mode": "market", "desc": tick_trigger_desc}
    if c - level > max_chase:
        return None
    return {"type": "stop", "entry": _tick_above(ctx.h[i]), "trigger": ctx.h[i], "fired": True,
            "mode": "extended", "desc": "the breakout bar's high", "level": level}


def _entry_pending(trigger, desc):
    """`trigger` is both the setup's level and the price the buy-stop sits one tick above."""
    return {"type": "stop", "entry": _tick_above(trigger), "trigger": trigger, "level": trigger, "fired": False,
            "mode": "pending", "desc": desc}


def _swing_stop(entry, struct, atr, struct_desc):
    """(stop, basis, clamp): structure - 0.25 ATR, distance clamped to [0.5 ATR, min(3 ATR, 10%)]."""
    raw = struct - SWING_STOP_BUFFER_ATR * atr
    dist = entry - raw
    lo_d = SWING_STOP_MIN_ATR * atr
    pct_d = entry * SWING_STOP_MAX_PCT / 100.0
    hi_d = min(SWING_STOP_MAX_ATR * atr, pct_d)
    lo_d = min(lo_d, hi_d)
    where = "%s at %s" % (struct_desc, _inr(struct))
    if dist < lo_d:
        stop = market.round_to_tick(entry - lo_d, "down")
        return stop, "0.5 x ATR below entry (%s is closer than that)" % where, "min"
    if dist > hi_d:
        stop = market.round_to_tick(entry - hi_d, "down")
        cap = "10%" if pct_d < SWING_STOP_MAX_ATR * atr else "3 x ATR"
        return stop, "%s below entry, the maximum (%s is farther)" % (cap, where), "max"
    stop = market.round_to_tick(raw, "down")
    return stop, "below %s minus 0.25 x ATR" % where, None


def _clamp_stop(entry, raw, atr, desc):
    """(stop, basis, clamp) for a stop a rule already placed (a strategy's own stop): the same distance clamp as
    _swing_stop, [0.5 ATR, min(3 ATR, 10%)], without the structure buffer."""
    dist = entry - raw
    lo_d = SWING_STOP_MIN_ATR * atr
    pct_d = entry * SWING_STOP_MAX_PCT / 100.0
    hi_d = min(SWING_STOP_MAX_ATR * atr, pct_d)
    lo_d = min(lo_d, hi_d)
    if dist < lo_d:
        return (market.round_to_tick(entry - lo_d, "down"),
                "0.5 x ATR below entry (the strategy's stop, %s at %s, is closer than that)" % (desc, _inr(raw)), "min")
    if dist > hi_d:
        cap = "10%" if pct_d < SWING_STOP_MAX_ATR * atr else "3 x ATR"
        return (market.round_to_tick(entry - hi_d, "down"),
                "%s below entry, the maximum (the strategy's stop, %s at %s, is farther)" % (cap, desc, _inr(raw)), "max")
    return market.round_to_tick(raw, "down"), "the strategy's stop: %s (%s)" % (desc, _inr(raw)), None


def _pick_target(cands, entry, min_gap, max_gap=None):
    """Nearest candidate at least `min_gap` (and at most `max_gap`) above entry -> (price rounded
    down, basis)."""
    for p, basis, _real in cands:
        if max_gap is not None and p > entry + max_gap:
            break
        if p >= entry + min_gap:
            t = market.round_to_tick(p, "down")
            if t > entry:
                return t, basis
    return None, None


def _part(name, pts, maxp, value, ok):
    return {"name": name, "pts": round(pts, 2), "max": maxp, "value": value, "ok": bool(ok)}


def _trend_part(ctx, i, mode):
    c, e20, e50, e200 = ctx.c[i], ctx.ema20[i], ctx.ema50[i], ctx.ema200[i]
    if mode == "long":
        if e200 is None or e50 is None:
            return None
        rising = i >= 20 and ctx.ema200[i - 20] is not None and e200 > ctx.ema200[i - 20]
        pts = (10 if c > e200 else 0) + (8 if e50 > e200 else 0) + (7 if rising else 0)
        val = "Close %s %s EMA200 %s; EMA50 %s EMA200; EMA200 %s over 20 sessions" % (
            _inr(c), ">" if c > e200 else "<", _inr(e200), "above" if e50 > e200 else "below",
            "rising" if rising else "not rising")
        return _part("Trend", pts, 25, val, c > e200 and e50 > e200)
    if e20 is None or e50 is None:
        return None
    rising50 = i >= 10 and ctx.ema50[i - 10] is not None and e50 > ctx.ema50[i - 10]
    pts = (5 if c > e20 else 0) + (5 if e20 > e50 else 0) + (5 if rising50 else 0)
    val = "Close %s %s EMA20 %s %s EMA50 %s" % (_inr(c), ">" if c > e20 else "<", _inr(e20),
                                                 ">" if e20 > e50 else "<", _inr(e50))
    ok = c > e20 > e50
    if e200 is not None:
        pts += (5 if e50 > e200 else 0) + (5 if c > e200 else 0)
        val += " %s EMA200 %s" % (">" if e50 > e200 else "<", _inr(e200))
        ok = ok and e50 > e200
    else:
        val += " (EMA200 needs 200 sessions)"
        ok = False
    return _part("Trend", pts, 25, val, ok)


def _adx_part(ctx, j):
    a, pd, md = ctx.adx[j], ctx.pdi[j], ctx.mdi[j]
    if a is None:
        return None
    pts = _pts(a, 15, 25, 15) if a <= 45 else 10.0
    if pd <= md:
        pts *= 0.5
    val = "ADX %.1f (+DI %.1f %s -DI %.1f)" % (a, pd, ">" if pd > md else "<=", md)
    return _part("ADX", pts, 15, val, a >= 20 and pd > md)


def _rs_part(ctx, j):
    rs = ctx.rs[j]
    if rs is None:
        return None
    val = "%+.1f%% vs %s over 3 months (stock %+.1f%%, index %+.1f%%)" % (
        rs * 100, ctx.index_name or "the index", ctx.stock_ret[j] * 100, ctx.index_ret[j] * 100)
    return _part("Relative strength", _pts(rs, -0.10, 0.10, 15), 15, val, rs > 0)


def _volume_part(mode, ratio, text, ok_at):
    if ratio is None:
        return None
    if mode == "expansion":
        return _part("Volume", _pts(ratio, 1.0, 2.0, 15), 15, text, ratio >= ok_at)
    return _part("Volume", _pts(-ratio, -1.2, -0.7, 15), 15, text, ratio < ok_at)


def _room_part(nearest, entry, stop):
    risk = entry - stop
    if nearest is None:
        return _part("Room to resistance", 15, 15, "no resistance overhead in the last 52 weeks", True), None
    p, basis = nearest
    room = (p - entry) / risk if risk > 0 else 0.0
    val = "next resistance %s (%s), %.1fR above entry" % (_inr(p), basis, room)
    return _part("Room to resistance", _pts(room, 0.5, 2.0, 15), 15, val, room >= 1.5), room


def _clean_part(ext_atr, clv, clamp, ext_label):
    pts = 0.0
    bits = []
    if ext_atr is not None:
        pts += 5.0 if ext_atr <= 2.0 else _pts(-ext_atr, -4.0, -2.0, 5.0)
        bits.append("entry %.1f ATR above %s" % (ext_atr, ext_label))
    else:
        pts += 2.5
    pts += _pts(clv, 0.3, 0.7, 5.0)
    bits.append("closed at %d%% of the bar's range" % round((clv or 0) * 100))
    pts += {None: 5.0, "min": 3.0, "max": 1.0}[clamp]
    bits.append({None: "stop at the structure", "min": "stop widened to the minimum distance",
                 "max": "stop capped tighter than the structure"}[clamp])
    return _part("Cleanliness", pts, 15, ", ".join(bits), pts >= 10)


def _finish_score(parts):
    parts = [p for p in parts if p is not None]
    tot = sum(p["max"] for p in parts)
    sc = 100.0 * sum(p["pts"] for p in parts) / tot if tot else 0.0
    return round(sc, 1), parts


def _sig(name, value, ok):
    return {"name": name, "value": value, "ok": bool(ok)}


def _swing_plan_reasons(e, entry, stop, stop_basis, ta, ta_basis, valid, nearest, room):
    out = []
    if e["mode"] == "market":
        out.append("Entry: buy at market near %s while price stays within 1%% of %s %s (until %s)"
                   % (_inr(entry), e["desc"], _inr(e["trigger"]), _wday(valid)))
    elif e["mode"] == "extended":
        out.append("The close is more than 1%% above %s %s, so wait for follow-through: buy-stop at %s, "
                   "one tick above the breakout bar's high %s, valid until %s"
                   % (e.get("level_desc", "the trigger"), _inr(e["level"]), _inr(entry),
                      _inr(e["trigger"]), _wday(valid)))
    else:
        out.append("Entry: buy-stop at %s, one tick above %s %s, valid until %s"
                   % (_inr(entry), e["desc"], _inr(e["trigger"]), _wday(valid)))
    out.append("Stop %s (%.1f%% below entry): %s" % (_inr(stop), (entry - stop) / entry * 100, stop_basis))
    if ta is not None:
        out.append("Chart target %s (%+.1f%%): %s" % (_inr(ta), (ta / entry - 1) * 100, ta_basis))
    elif nearest is None:
        out.append("No chart resistance overhead within 52 weeks; manage the exit with your target")
    else:
        out.append("Resistance at %s (%s) sits close above the entry; there is no chart target beyond it, so "
                   "manage the exit with your target" % (_inr(nearest[0]), nearest[1]))
    if room is not None and room < 1.0 and nearest is not None:
        out.append("Caution: resistance at %s is only %.1fR above the entry" % (_inr(nearest[0]), room))
    return out


def _context_reasons(ctx, i, parts):
    out = []
    by = {p["name"]: p for p in parts}
    t = by.get("Trend")
    if t and t["ok"]:
        if " EMA20 " not in t["value"]:
            out.append("Long-term uptrend: the price is above its 200-day EMA, and the 50-day EMA is above the "
                       "200-day")
        else:
            out.append("Uptrend: the price is above its 20-day EMA, and the 20-day EMA is above the 50-day "
                       "(and the 50-day above the 200-day)")
    a = by.get("ADX")
    if a and a["ok"]:
        out.append("Trend strength: %s" % a["value"])
    r = by.get("Relative strength")
    if r is not None:
        out.append(("Outperformed" if ctx.rs[i] > 0 else "Underperformed") + " the index: " + r["value"])
    return out


def _build_swing(ctx, i, sid, e, struct, struct_desc, *, trend_mode="full", vol_mode="expansion",
                 vol_ratio=None, vol_text=None, vol_ok_at=1.5, extra_targets=(), rule_signals=(),
                 head_reasons=(), measured=None, trend_note=None, stop_override=None):
    atr = ctx.atr[i]
    entry = e["entry"]
    if stop_override is not None:
        stop, stop_basis, clamp = _clamp_stop(entry, stop_override[0], atr, stop_override[1])
    else:
        stop, stop_basis, clamp = _swing_stop(entry, struct, atr, struct_desc)
    if not (0 < stop < entry):
        return None
    cands = ctx.resistances(i, entry, extra_targets)
    ta, ta_basis = _pick_target(cands, entry, TARGET_MIN_ATR * atr)
    nearest = next(((p, b) for p, b, real in cands if real), None)
    valid = market.add_trading_days(ctx.dates[i], SWING_VALID_SESSIONS)
    room_part, room = _room_part(nearest, entry, stop)
    ext = (entry - ctx.ema20[i]) / atr if ctx.ema20[i] is not None else None
    parts = [_trend_part(ctx, i, trend_mode), _adx_part(ctx, i), _rs_part(ctx, i),
             _volume_part(vol_mode, vol_ratio, vol_text, vol_ok_at), room_part,
             _clean_part(ext, ctx.clv[i], clamp, "EMA20")]
    if trend_note and parts[0] is not None:
        parts[0]["value"] += "; " + trend_note
    score, parts = _finish_score(parts)
    signals = list(rule_signals) + [_sig(p["name"], p["value"], p["ok"]) for p in parts]
    reasons = list(head_reasons) + _context_reasons(ctx, i, parts) + _swing_plan_reasons(
        e, entry, stop, stop_basis, ta, ta_basis, valid, nearest, room)
    if e["mode"] == "market":
        instr = "Buy at market near %s (within 1%% of %s), valid until %s" % (
            _inr(entry), _inr(e["trigger"]), _wday(valid))
    else:
        instr = "Buy above %s (stop-limit), valid until %s" % (_inr(entry), _wday(valid))
    meta = {"date": ctx.dates[i].isoformat(), "trigger": _r4(e["level"]),
            "order_above": _r4(e["trigger"]) if e["type"] == "stop" else None, "trigger_fired": e["fired"],
            "entry_mode": e["mode"], "atr": _r4(atr), "atr_pct": round(atr / ctx.c[i] * 100, 3),
            "structure": _r4(struct), "stop_clamp": clamp, "risk_pct": round((entry - stop) / entry * 100, 3),
            "nearest_resistance": _r4(nearest[0]) if nearest else None,
            "room_r": round(room, 2) if room is not None else None,
            "rs_3m": round(ctx.rs[i], 4) if ctx.rs[i] is not None else None,
            "rvol": round(ctx.v[i] / ctx.vol_avg_prior(i), 3) if ctx.vol_avg_prior(i) else None,
            "measured_move": _r4(measured), "instruction": instr,
            "score_parts": {p["name"]: [p["pts"], p["max"]] for p in parts}}
    return Setup(id=sid, label=SETUP_LABELS[sid], style="swing", entry_type=e["type"], entry=entry, stop=stop,
                 stop_basis=stop_basis, ta_target=ta, ta_basis=ta_basis, score=score, signals=signals,
                 reasons=reasons, valid_until=valid.isoformat(), bar_index=i, meta=meta)


def _ready(ctx, i, need=30):
    return i >= need and ctx.atr[i] is not None and ctx.atr[i] > 0 and ctx.c[i] > 0


def _rvol(ctx, i):
    va = ctx.vol_avg_prior(i)
    return ctx.v[i] / va if va else None


# ------------------------------------------------------------------ swing detectors

def _breakout_20d(ctx, i):
    """20-day breakout on volume.

    Rule: bar i CLOSES above the prior 20-day high (the highest high of bars i-20..i-1), it is the
    first such close (bar i-1 did not close above its own prior 20-day high), volume is at least 1.5x
    the 20-day average (bars i-20..i-1), and the close is in the top quarter of the day's range
    ((close - low) / (high - low) >= 0.75).
    Trigger: the prior 20-day high (fired on bar i). Stop: below the most recent confirmed swing low
    (3 bars each side, last 30 sessions) or the 10-day low, minus 0.25 x ATR. Measured move: the
    breakout level plus the height of the 20-day box (level - 20-day low)."""
    if not _ready(ctx, i, 22):
        return None
    level = ctx.hh20[i - 1]
    c = ctx.c[i]
    if level is None or c <= level:
        return None
    prev_level = ctx.hh20[i - 2]
    if prev_level is not None and ctx.c[i - 1] > prev_level:
        return None
    rv = _rvol(ctx, i)
    if rv is None or rv < 1.5:
        return None
    clv = ctx.clv[i]
    if clv < 0.75:
        return None
    atr = ctx.atr[i]
    e = _entry_fired(ctx, i, level, SWING_MARKET_WITHIN_PCT, SWING_MAX_CHASE_ATR * atr, "the 20-day high")
    if e is None:
        return None
    e["level_desc"] = "the 20-day high"
    jl = _argmax(ctx.h, i - 20, i)
    box_low = ctx.ll20[i - 1]
    measured = level + (level - box_low) if box_low is not None else None
    sp, sj, sdesc = ctx.recent_swing_low(i, level)
    sdesc = "%s of %s" % (sdesc, _day(ctx.dates[sj]))
    rules = [_sig("Breakout", "close %s > prior 20-day high %s (%s)" % (_inr(c), _inr(level),
                                                                        _day(ctx.dates[jl], ctx.dates[i])), True),
             _sig("Breakout volume", "%.1fx the 20-day average (needs 1.5x)" % rv, True),
             _sig("Close location", "closed at %d%% of the day's range (needs 75%% or more)" % round(clv * 100), True)]
    head = ["Closed at %s on %s, above the prior 20-day high of %s set on %s"
            % (_inr(c), _day(ctx.dates[i]), _inr(level), _day(ctx.dates[jl], ctx.dates[i])),
            "Volume was %.1fx its 20-day average and the close was in the top quarter of the day's range" % rv]
    return _build_swing(ctx, i, "breakout_20d", e, sp, sdesc, vol_ratio=rv,
                        vol_text="%.1fx the 20-day average on the breakout" % rv,
                        extra_targets=[(measured, "measured move: the %s 20-day box added to the breakout"
                                        % _inr(level - box_low))] if measured else [],
                        rule_signals=rules, head_reasons=head, measured=measured)


def _breakout_52w(ctx, i):
    """52-week-high breakout.

    Rule: bar i closes above the prior 52-week high (highest high of up to 252 bars before i; at least
    200 sessions of history), it is the first such close, volume >= 1.5x the 20-day average and the
    close is in the upper 40% of the day's range. There is no overhead supply by definition, so the
    chart target is the measured move of the base (level + level - 20-day low) unless a higher swing
    high exists. Stop as for the 20-day breakout."""
    if not _ready(ctx, i, 201):
        return None
    level = ctx.hi52[i - 1]
    c = ctx.c[i]
    if level is None or c <= level:
        return None
    prev = ctx.hi52[i - 2]
    if prev is not None and ctx.c[i - 1] > prev:
        return None
    rv = _rvol(ctx, i)
    if rv is None or rv < 1.5:
        return None
    clv = ctx.clv[i]
    if clv < 0.6:
        return None
    atr = ctx.atr[i]
    e = _entry_fired(ctx, i, level, SWING_MARKET_WITHIN_PCT, SWING_MAX_CHASE_ATR * atr, "the 52-week high")
    if e is None:
        return None
    e["level_desc"] = "the 52-week high"
    jl = _argmax(ctx.h, max(0, i - 252), i)
    box_low = ctx.ll20[i - 1]
    measured = level + (level - box_low) if box_low is not None else None
    sp, sj, sdesc = ctx.recent_swing_low(i, level)
    sdesc = "%s of %s" % (sdesc, _day(ctx.dates[sj]))
    rules = [_sig("Breakout", "close %s > prior 52-week high %s (%s)" % (_inr(c), _inr(level),
                                                                         _day(ctx.dates[jl], ctx.dates[i])), True),
             _sig("Breakout volume", "%.1fx the 20-day average (needs 1.5x)" % rv, True),
             _sig("Close location", "%d%% of the day's range (needs 60%%)" % round(clv * 100), True)]
    head = ["Closed at %s on %s, a new 52-week closing breakout above %s (high of %s)"
            % (_inr(c), _day(ctx.dates[i]), _inr(level), _day(ctx.dates[jl], ctx.dates[i])),
            "Volume was %.1fx its 20-day average; no overhead resistance within a year" % rv]
    return _build_swing(ctx, i, "breakout_52w", e, sp, sdesc, vol_ratio=rv,
                        vol_text="%.1fx the 20-day average on the breakout" % rv,
                        extra_targets=[(measured, "measured move: the %s base added to the breakout"
                                        % _inr(level - box_low))] if measured else [],
                        rule_signals=rules, head_reasons=head, measured=measured)


def _pullback_ema20(ctx, i):
    """Pullback to the 20-day EMA in an uptrend.

    Rule: uptrend Close > EMA50 > EMA200 with a rising EMA20 (above its value 5 sessions ago); price had
    run at least 1 ATR above the EMA20 within the 10 sessions before the pullback (highest high of bars
    i-10..i-3); in the last 3 bars a low tagged the EMA20 zone (low <= EMA20 + 0.3 ATR) without breaking
    more than 1 ATR below it; bar i closes back above the EMA20 as a bullish reversal bar (close > open,
    close in the upper half of its range, and a higher close than bar i-1 or a lower wick of at least
    half the range).
    Trigger: the reversal bar's high (buy-stop one tick above it). Stop: the pullback low (lowest low of
    bars i-2..i) minus 0.25 x ATR. Volume: lighter on the pullback is better (scored, not required)."""
    if not _ready(ctx, i, 205):
        return None
    c, o, h, l = ctx.c[i], ctx.o[i], ctx.h[i], ctx.l[i]
    e20, e50, e200 = ctx.ema20[i], ctx.ema50[i], ctx.ema200[i]
    if e200 is None or ctx.ema20[i - 5] is None:
        return None
    if not (c > e50 > e200 and e20 > ctx.ema20[i - 5]):
        return None
    if not (c > e20 and c > o and ctx.clv[i] >= 0.5):
        return None
    rng = h - l
    lower_wick = min(o, c) - l
    if not (c > ctx.c[i - 1] or (rng > 0 and lower_wick >= 0.5 * rng)):
        return None
    atr = ctx.atr[i]
    tag = None
    for k in range(i - 2, i + 1):
        if ctx.ema20[k] is not None and ctx.l[k] <= ctx.ema20[k] + 0.3 * ctx.atr[k]:
            tag = k
    if tag is None:
        return None
    pb_lo_j = _argmin(ctx.l, i - 2, i + 1)
    pb_low = ctx.l[pb_lo_j]
    if pb_low < e20 - 1.0 * atr:
        return None
    run_j = _argmax(ctx.h, i - 10, i - 2)
    if ctx.h[run_j] < e20 + 1.0 * atr:
        return None
    e = _entry_pending(h, "the reversal bar's high")
    va = ctx.vol_avg_prior(i - 2)
    pb_vol = (ctx.v[i - 2] + ctx.v[i - 1] + ctx.v[i]) / 3.0
    ratio = pb_vol / va if va else None
    rules = [_sig("Pullback", "low %s on %s tagged the EMA20 zone (EMA20 %s)" % (
                 _inr(ctx.l[tag]), _day(ctx.dates[tag]), _inr(ctx.ema20[tag])), True),
             _sig("Reversal bar", "bullish close %s at %d%% of the range" % (_inr(c), round(ctx.clv[i] * 100)), True)]
    head = ["Uptrend pullback: the high of %s on %s ran %.1f ATR above the EMA20, then the low of %s on %s "
            "came back to the EMA20 zone" % (_inr(ctx.h[run_j]), _day(ctx.dates[run_j]),
                                             (ctx.h[run_j] - e20) / atr, _inr(ctx.l[tag]), _day(ctx.dates[tag])),
            "Bar of %s is a bullish reversal closing at %s, back above the EMA20 (%s)" % (
                _day(ctx.dates[i]), _inr(c), _inr(e20))]
    return _build_swing(ctx, i, "pullback_ema20", e, pb_low,
                        "the pullback low of %s" % _day(ctx.dates[pb_lo_j]), vol_mode="contraction",
                        vol_ratio=ratio, vol_ok_at=1.0,
                        vol_text=("pullback volume %.1fx the prior 20-day average (lighter is better)" % ratio)
                        if ratio is not None else None,
                        extra_targets=[(ctx.h[run_j], "the swing high before the pullback (%s)" % _day(ctx.dates[run_j]), True)],
                        rule_signals=rules, head_reasons=head,
                        trend_note="EMA20 rising (setup rule: close > EMA50 > EMA200)")


def _bull_flag(ctx, i):
    """Bull flag.

    Pole: from the lowest low (bar q) to the pole top (bar p, the highest high in [q, p]) the stock rose
    at least 8% within at most 10 sessions. Flag: the 3 to 10 sessions after p, all with highs at or
    below the pole top, a range (flag high - flag low) of at most half the pole, a retracement of at
    most half the pole, and lighter volume than the pole (flag average <= 0.8x the pole average).
    Context: close above the EMA50.
    Two states. Fired: bar i closes above the high of the flag bars before it (flag = p+1..i-1, 3-10
    bars); then market within 1% / buy above bar i's high if extended. Pending: bar i is still inside
    the flag (flag = p+1..i, 3-10 bars); buy-stop one tick above the flag high.
    Stop: the flag low minus 0.25 x ATR. Measured move: the pole height added to the flag breakout
    level."""
    if not _ready(ctx, i, 25):
        return None
    if ctx.ema50[i] is None or ctx.c[i] <= ctx.ema50[i]:
        return None
    for fired in (True, False):
        last = i - 1 if fired else i        # last flag bar
        if last - 10 < 10:
            continue
        p = _argmax(ctx.h, last - 10, last - 2)  # pole top: 3..10 bars before the flag's last bar
        flen = last - p
        if flen < 3 or flen > 10:
            continue
        top = ctx.h[p]
        flag_hi_j = _argmax(ctx.h, p + 1, last + 1)
        flag_hi = ctx.h[flag_hi_j]
        if flag_hi > top:
            continue
        q = _argmin(ctx.l, p - 10, p)
        pole_lo = ctx.l[q]
        if max(ctx.h[q:p + 1]) > top:
            continue
        pole = top - pole_lo
        if pole_lo <= 0 or top / pole_lo - 1.0 < 0.08:
            continue
        flag_lo_j = _argmin(ctx.l, p + 1, last + 1)
        flag_lo = ctx.l[flag_lo_j]
        if flag_hi - flag_lo > 0.5 * pole or top - flag_lo > 0.5 * pole:
            continue
        pole_vol = sum(ctx.v[q + 1:p + 1]) / max(1, p - q)
        flag_vol = sum(ctx.v[p + 1:last + 1]) / flen
        if pole_vol <= 0 or flag_vol > 0.8 * pole_vol:
            continue
        atr = ctx.atr[i]
        if fired:
            if ctx.c[i] <= flag_hi:
                continue
            e = _entry_fired(ctx, i, flag_hi, SWING_MARKET_WITHIN_PCT, SWING_MAX_CHASE_ATR * atr, "the flag high")
            if e is None:
                return None
            e["level_desc"] = "the flag high"
        else:
            # still inside the flag: bar i did not close above the flag bars before it
            if ctx.c[i] > max(ctx.h[p + 1:i]):
                continue
            e = _entry_pending(flag_hi, "the flag high")
        level = flag_hi
        measured = level + pole
        vr = flag_vol / pole_vol
        rules = [_sig("Pole", "+%.1f%% in %d sessions (%s %s to %s %s)" % (
                    (top / pole_lo - 1) * 100, p - q, _inr(pole_lo), _day(ctx.dates[q]), _inr(top), _day(ctx.dates[p])), True),
                 _sig("Flag", "%d sessions, %s to %s, %.0f%% of the pole" % (
                    flen, _inr(flag_lo), _inr(flag_hi), (flag_hi - flag_lo) / pole * 100), True),
                 _sig("Flag volume", "%.2fx the pole's average (needs 0.8x or less)" % vr, True)]
        head = ["Pole: %+.1f%% from %s (%s) to %s (%s) in %d sessions" % (
                    (top / pole_lo - 1) * 100, _inr(pole_lo), _day(ctx.dates[q]), _inr(top), _day(ctx.dates[p]), p - q),
                "Flag: %d tight sessions between %s and %s on lighter volume (%.2fx the pole)" % (
                    flen, _inr(flag_lo), _inr(flag_hi), vr)]
        if fired:
            head.append("Bar of %s closed at %s, breaking out of the flag above %s" % (
                _day(ctx.dates[i]), _inr(ctx.c[i]), _inr(flag_hi)))
        st = _build_swing(ctx, i, "bull_flag", e, flag_lo, "the flag low of %s" % _day(ctx.dates[flag_lo_j]),
                          vol_mode="contraction", vol_ratio=vr,
                          vol_ok_at=1.0, vol_text="flag volume %.2fx the pole's average" % vr,
                          extra_targets=[(measured, "measured move: the %s pole added to the flag breakout" % _inr(pole))],
                          rule_signals=rules, head_reasons=head, measured=measured)
        if st is not None:
            st.meta["pole_pct"] = round((top / pole_lo - 1) * 100, 2)
            st.meta["flag_sessions"] = flen
        return st
    return None


def _squeeze_kind(ctx, k):
    """Why bar k is a squeeze bar: list of names (bandwidth 120-day low, NR7, inside bar)."""
    kinds = []
    if ctx.bw_min120[k] is not None and ctx.bw[k] is not None and ctx.bw[k] <= ctx.bw_min120[k]:
        kinds.append("Bollinger bandwidth at a 120-day low (%.2f%%)" % ctx.bw[k])
    if ctx.nr7[k]:
        kinds.append("NR7 (narrowest range of 7 sessions)")
    if ctx.inside[k]:
        kinds.append("inside bar")
    return kinds


def _squeeze_box(ctx, k, kinds):
    """(high, low, high_bar, low_bar) of the compression at bar k: the bar itself for NR7/inside, the
    last 5 bars for a bandwidth squeeze."""
    if any(x.startswith("NR7") or x == "inside bar" for x in kinds):
        return ctx.h[k], ctx.l[k], k, k
    a = max(0, k - 4)
    hj = _argmax(ctx.h, a, k + 1)
    lj = _argmin(ctx.l, a, k + 1)
    return ctx.h[hj], ctx.l[lj], hj, lj


def _squeeze_breakout(ctx, i):
    """Volatility squeeze breakout.

    Squeeze bar: Bollinger(20, 2) bandwidth at its lowest of 120 sessions, or an NR7 bar, or an inside
    bar. Box: that bar's own high/low for NR7/inside, the last 5 bars for a bandwidth squeeze.
    Context (long only): close above the EMA50 and EMA50 above the EMA200 (when known).
    Fired: bar i-1 was a squeeze bar (any of the three) and bar i closes above its box high on volume
    >= 1.2x the 20-day average with the close in the upper 40% of its range -> market within 1% (or
    buy above bar i's high if extended). Pending: bar i itself is a strong squeeze bar, i.e. the
    bandwidth is at its 120-day low or the bar is both NR7 and inside (Crabel's ID/NR7; a plain NR7 or
    inside bar alone happens on about a quarter of uptrend days, too often to be a setup by itself)
    -> buy-stop one tick above the box high. Stop: the box low minus 0.25 x ATR (clamped to at least
    0.5 ATR, so a very narrow NR7 bar still gets room). Measured move for a bandwidth squeeze: the
    20-day range added to the box high."""
    if not _ready(ctx, i, 30):
        return None
    e50, e200 = ctx.ema50[i], ctx.ema200[i]
    if e50 is None or ctx.c[i] <= e50 or (e200 is not None and e50 <= e200):
        return None
    atr = ctx.atr[i]
    for fired in (True, False):
        k = i - 1 if fired else i
        kinds = _squeeze_kind(ctx, k)
        if not kinds:
            continue
        if not fired and not (kinds[0].startswith("Bollinger") or (ctx.nr7[k] and ctx.inside[k])):
            continue
        bh, bl, hj, lj = _squeeze_box(ctx, k, kinds)
        if fired:
            if ctx.c[i] <= bh:
                continue
            rv0 = _rvol(ctx, i)
            if rv0 is None or rv0 < 1.2 or ctx.clv[i] < 0.6:
                continue
            e = _entry_fired(ctx, i, bh, SWING_MARKET_WITHIN_PCT, SWING_MAX_CHASE_ATR * atr, "the squeeze high")
            if e is None:
                return None
            e["level_desc"] = "the squeeze high"
        else:
            if ctx.c[i] > bh:
                continue
            e = _entry_pending(bh, "the squeeze high")
        measured = None
        extra = []
        if kinds[0].startswith("Bollinger") and ctx.hh20[k] is not None:
            measured = bh + (ctx.hh20[k] - ctx.ll20[k])
            extra.append((measured, "measured move: the 20-day range added to the squeeze high"))
        rv = _rvol(ctx, i)
        rules = [_sig("Squeeze", "%s on %s" % (" + ".join(kinds), _day(ctx.dates[k])), True),
                 _sig("Box", "%s to %s" % (_inr(bl), _inr(bh)), True)]
        if fired:
            rules.append(_sig("Range break", "close %s > box high %s" % (_inr(ctx.c[i]), _inr(bh)), True))
        head = ["Volatility contraction on %s: %s; box %s to %s" % (_day(ctx.dates[k]), ", ".join(kinds), _inr(bl), _inr(bh))]
        if fired:
            head.append("Bar of %s closed at %s, breaking above the box" % (_day(ctx.dates[i]), _inr(ctx.c[i])))
        else:
            head.append("Waiting for the range break: a move above %s releases the squeeze" % _inr(bh))
        st = _build_swing(ctx, i, "squeeze_breakout", e, bl, "the squeeze low of %s" % _day(ctx.dates[lj]),
                          vol_mode="expansion" if fired else "contraction",
                          vol_ratio=rv, vol_ok_at=1.2 if fired else 1.0,
                          vol_text=("%.1fx the 20-day average on the break" % rv if fired else
                                    "%.1fx the 20-day average while coiling (lighter is better)" % rv) if rv else None,
                          extra_targets=extra, rule_signals=rules, head_reasons=head, measured=measured)
        if st is not None:
            st.meta["squeeze"] = kinds
        return st
    return None


def _oversold_bounce(ctx, i):
    """Oversold bounce in a long-term uptrend.

    Rule: close above the EMA200 (long-term uptrend); within the 3 bars before i, RSI(2) < 10 or
    RSI(14) < 35 (short-term washout); bar i is a reversal bar: close > open, close > the previous
    close, close in the upper half of its range.
    Trigger: the reversal bar's high (buy-stop one tick above). Stop: the low of the selloff (lowest
    low of bars i-3..i) minus 0.25 x ATR. The 20-day EMA (the mean) is a target candidate besides swing
    highs."""
    if not _ready(ctx, i, 205):
        return None
    c, o = ctx.c[i], ctx.o[i]
    e200 = ctx.ema200[i]
    if e200 is None or c <= e200:
        return None
    if not (c > o and c > ctx.c[i - 1] and ctx.clv[i] >= 0.5):
        return None
    hit = None
    for k in range(i - 3, i):
        r2, r14 = ctx.rsi2[k], ctx.rsi14[k]
        if (r2 is not None and r2 < 10) or (r14 is not None and r14 < 35):
            hit = k
    if hit is None:
        return None
    lo_j = _argmin(ctx.l, i - 3, i + 1)
    e = _entry_pending(ctx.h[i], "the reversal bar's high")
    rv = _rvol(ctx, i)
    r2, r14 = ctx.rsi2[hit], ctx.rsi14[hit]
    rules = [_sig("Oversold", "RSI(2) %.1f, RSI(14) %.1f on %s (needs RSI(2) < 10 or RSI(14) < 35)" % (
                 r2 if r2 is not None else float("nan"), r14 if r14 is not None else float("nan"),
                 _day(ctx.dates[hit])), True),
             _sig("Reversal bar", "close %s > open and > previous close" % _inr(c), True)]
    head = ["Oversold inside a long-term uptrend: RSI(2) %.1f / RSI(14) %.1f on %s while above the EMA200 (%s)"
            % (r2 if r2 is not None else float("nan"), r14 if r14 is not None else float("nan"),
               _day(ctx.dates[hit]), _inr(e200)),
            "Bar of %s reversed up to close at %s" % (_day(ctx.dates[i]), _inr(c))]
    extra = []
    if ctx.ema20[i] is not None:
        extra.append((ctx.ema20[i], "the 20-day EMA %s (mean reversion)" % _inr(ctx.ema20[i])))
    return _build_swing(ctx, i, "oversold_bounce", e, ctx.l[lo_j], "the selloff low of %s" % _day(ctx.dates[lo_j]),
                        trend_mode="long", vol_ratio=rv, vol_ok_at=1.0,
                        vol_text="%.1fx the 20-day average on the reversal bar" % rv if rv else None,
                        extra_targets=extra, rule_signals=rules, head_reasons=head)


def _momentum_turn(ctx, i):
    """Momentum turn: MACD bull cross or Supertrend flip, with ADX above 20.

    Rule: on bar i the MACD(12,26,9) line crosses above its signal line (line > signal now, <= on bar
    i-1) or the Supertrend(10,3) flips from down to up; and ADX(14) > 20 with +DI > -DI (the trend has
    strength and it points up).
    Entry: a Supertrend flip has a price level, the upper band it closed through (the Supertrend line
    of bar i-1): market within 1% of it, buy above bar i's high if extended. A MACD cross alone has no
    level: buy-stop one tick above the signal bar's high. Stop: the most recent confirmed swing low
    (3 bars each side, last 30 sessions) or the 10-day low, minus 0.25 x ATR."""
    if not _ready(ctx, i, 40):
        return None
    m, s, mp, sp_ = ctx.macd[i], ctx.macd_sig[i], ctx.macd[i - 1], ctx.macd_sig[i - 1]
    cross = None not in (m, s, mp, sp_) and m > s and mp <= sp_
    flip = ctx.st_dir[i] == 1 and ctx.st_dir[i - 1] == -1
    if not (cross or flip):
        return None
    a, pd, md = ctx.adx[i], ctx.pdi[i], ctx.mdi[i]
    if a is None or a <= 20 or pd <= md:
        return None
    atr = ctx.atr[i]
    if flip:
        level = ctx.st_up[i]
        e = _entry_fired(ctx, i, level, SWING_MARKET_WITHIN_PCT, SWING_MAX_CHASE_ATR * atr, "the Supertrend band")
        if e is None:
            return None
        e["level_desc"] = "the Supertrend band"
    else:
        e = _entry_pending(ctx.h[i], "the signal bar's high")
    sp, sj, sdesc = ctx.recent_swing_low(i, e["entry"])
    rv = _rvol(ctx, i)
    what = []
    if cross:
        what.append("MACD crossed above its signal (%.2f > %.2f, %s zero)" % (m, s, "above" if m > 0 else "below"))
    if flip:
        what.append("Supertrend flipped up through the %s band" % _inr(ctx.st_up[i]))
    rules = [_sig("Momentum", "; ".join(what), True),
             _sig("ADX filter", "ADX %.1f > 20 with +DI %.1f > -DI %.1f" % (a, pd, md), True)]
    head = ["On %s: %s" % (_day(ctx.dates[i]), " and ".join(what)),
            "Directional strength confirms: ADX %.1f with +DI above -DI" % a]
    return _build_swing(ctx, i, "momentum_turn", e, sp, "%s of %s" % (sdesc, _day(ctx.dates[sj])),
                        vol_ratio=rv, vol_ok_at=1.0,
                        vol_text="%.1fx the 20-day average on the signal bar" % rv if rv else None,
                        rule_signals=rules, head_reasons=head)


# ------------------------------------------------------------------ Smart Money Concepts (swing and 15-minute)
# The SMC facts come from nsetrader.smc.Timeline (the causal engine of docs/research/smc-spec.md), captured at
# the close of every bar, so these detectors read bars <= i only like every other one. The pattern rules
# (_smc_pat_*) are shared: the swing setups run them on daily bars (daily parameters: internal pivots 3, swing
# 10), the intraday ones on 15-minute bars built from the 5-minute series (15m parameters 3 / 10), evaluated on
# the 5-minute bar that completes a 15-minute bar. They are ordinary setups for the picker: the same simulation,
# analogs and eligibility gates, no bonus of any kind. On NSE history no SMC element improved the odds beyond
# chance (smc-spec §10); every SMC setup says so in its reasons.

SMC_RECENT = 3              # a sweep / an FVG touch this many bars back (bar i included) can still trigger


def _smc_pat_choch_ob(B, tl, i):
    """Facts of a CHoCH -> order-block retest at bar i of bars B (o/h/l/c/atr lists) and its Timeline, or None."""
    if i < tl.start + 1:
        return None
    rng = tl.range_at[i]
    if rng is None or rng[0] <= 0 or rng[3] is None or not (0.0 <= rng[3] < 0.5):
        return None
    hits = []
    for ev in tl.events_at[i]:
        if ev["type"] != "ob_touch" or ev["dir"] <= 0 or not ev.get("held"):
            continue
        z = ev["zone"]
        chochs = [b for b in z["breaks"] if b["kind"] == "CHoCH" and b["i"] < i]
        if not chochs:
            continue
        b = chochs[-1]
        trend = tl.bias[i] if b["scope"] == "swing" else tl.itrend[i]
        if trend <= 0:
            continue
        hits.append((z, b))
    if not hits:
        return None
    z, b = max(hits, key=lambda x: (x[0]["top"], x[0]["ci"]))
    struct = min(z["bottom"], B.l[i])
    return {"z": z, "b": b, "rng": rng, "struct": struct, "struct_is_bottom": struct == z["bottom"]}


def _smc_displacement(B, b, after):
    """'range' | 'fvg' | None: bar b is a bullish displacement bar (a candle closing up with a range of at least
    1.5 x the previous bar's ATR, or the third bar of a bullish FVG of at least 0.10 x ATR whose middle candle is
    at or after bar `after`)."""
    a_prev = B.atr[b - 1] if b >= 1 else None
    if a_prev and B.c[b] > B.o[b] and B.h[b] - B.l[b] >= 1.5 * a_prev:
        return "range"
    a = B.atr[b]
    if b >= 2 and b - 1 >= after and a and B.l[b] > B.h[b - 2] and B.c[b - 1] > B.h[b - 2] \
            and B.l[b] - B.h[b - 2] >= 0.10 * a:
        return "fvg"
    return None


def _smc_pat_sweep(B, tl, i):
    """Facts of a sell-side sweep -> first bullish displacement at bar i, or None."""
    if i < tl.start + 1:
        return None
    k, sw = None, None
    for kk in range(i, max(tl.start, i - SMC_RECENT + 1) - 1, -1):
        s_ = [ev for ev in tl.events_at[kk] if ev["type"] == "sweep" and ev["side"] == "ssl"]
        if s_:
            k, sw = kk, s_[0]
            break
    if sw is None:
        return None
    level = sw["level"]
    if any(B.c[b] < level for b in range(k, i + 1)):
        return None
    disp = _smc_displacement(B, i, k)
    if disp is None:
        return None
    if any(_smc_displacement(B, b, k) for b in range(k, i)):
        return None                              # one sweep, one signal: the first displacement bar only
    return {"k": k, "sw": sw, "level": level, "disp": disp, "lo_j": _argmin(B.l, k, i + 1)}


def _smc_pat_fvg_fill(B, tl, i):
    """Facts of an FVG filled and closed back above at bar i in bullish swing structure, or None."""
    if i < tl.start + 1 or tl.bias[i] <= 0:
        return None
    c = B.c[i]
    best = None
    for k in range(i, max(tl.start, i - SMC_RECENT + 1) - 1, -1):
        for f in tl.bull_fvg_at[k]:
            if f.touch_i != k or f.status not in ("partial", "filled"):
                continue
            top, bottom = f.top, f.bottom
            if c <= top:
                continue
            if any(B.c[b] > top for b in range(k, i)):
                continue                         # not the first close back above since the touch
            if any(B.c[b] < bottom for b in range(k, i + 1)):
                continue                         # closed through: an inverse gap, not a fill
            if best is None or top > best[0].top:
                best = (f, k)
    if best is None:
        return None
    f, k = best
    lo_j = _argmin(B.l, k, i + 1)
    top, bottom = f.top, f.bottom
    lb = None
    for kk in range(i, tl.start - 1, -1):
        bs = [ev for ev in tl.events_at[kk] if ev["type"] == "break" and ev["scope"] == "swing"]
        if bs:
            lb = (kk, bs[-1])
            break
    return {"f": f, "k": k, "lo_j": lo_j, "struct": min(bottom, B.l[lo_j]),
            "fill": min(1.0, (top - B.l[lo_j]) / (top - bottom)) if top > bottom else 1.0, "last_break": lb}


def _smc_finish(st, meta):
    if st is not None:
        st.meta["smc"] = meta
        st.reasons.append(_smc.EVIDENCE_NOTE)
    return st


def _smc_range_txt(rng):
    d, lo, hi, pos, zone = rng
    return "%s dealing range %s - %s, close at %d%% (%s)" % ("bullish" if d > 0 else "bearish", _inr(lo), _inr(hi),
                                                              round((pos or 0) * 100), zone)


def _smc_pool_word(kind, side="ssl"):
    if side == "ssl":
        return {"equal": "equal lows", "swing": "a swing low"}.get(kind, "a pivot low")
    return {"equal": "equal highs", "swing": "the swing high"}.get(kind, "the pivot high")


def _smc_bsl_candidate(tl, i, entry, min_gap, when):
    """The nearest active buy-side pool (a pivot high not yet traded through) at least `min_gap` above the entry
    as a target candidate (price, basis, is_resistance=True), or None. `when(j)` names the pivot's bar."""
    for level, kind, count, j in tl.bsl_at[i]:
        if level >= entry + min_gap:
            what = ("equal highs, %d pivots, the last" % count) if kind == "equal" else _smc_pool_word(kind, "bsl")
            return level, "buy-side liquidity %s (%s of %s)" % (_inr(level), what, when(j)), True
    return None


# ---- swing (daily bars)

def _smc_choch_ob(ctx, i):
    """SMC: bullish CHoCH, then the first pullback into its order block, in discount.

    Rule (engine nsetrader.smc, daily parameters; docs/research/smc-spec.md §3-§7): a bullish change of
    character (a CLOSE above the last lower pivot high while that structure was bearish; swing or internal
    structure) left a bullish order block (the last down candle at the origin of the impulse, zone from the
    leg's low to that candle's high, with displacement after it); bar i is the FIRST bar to trade back into the
    block (low <= its top) and closes at or above its bottom (the block held); the structure that made the
    CHoCH is still bullish; and at the close of bar i the swing dealing range is bullish with the close in its
    discount half (position 0 to 0.5).
    Trigger: the retest bar's high (buy-stop one tick above it). Stop: the order block's bottom (or the retest
    bar's low when its wick went lower) minus 0.25 x ATR, clamped like every swing stop. Chart target: the
    nearest buy-side liquidity (an untouched pivot high) when it is closer than other resistance.
    Descriptive only: on NSE history this pattern did not improve the odds (smc-spec §10.3)."""
    if not _ready(ctx, i, 30):
        return None
    tl = ctx.smc()
    p = _smc_pat_choch_ob(ctx, tl, i)
    if p is None:
        return None
    z, b, rng = p["z"], p["b"], p["rng"]
    D = lambda k: _day(ctx.dates[k], ctx.dates[i])   # noqa: E731
    e = _entry_pending(ctx.h[i], "the retest bar's high")
    sdesc = "the order block's bottom" if p["struct_is_bottom"] else "the retest bar's low below the order block"
    tgt = _smc_bsl_candidate(tl, i, e["entry"], TARGET_MIN_ATR * ctx.atr[i], D)
    rv = _rvol(ctx, i)
    rules = [_sig("SMC structure", "%s CHoCH up on %s: close above the pivot high %s of %s" % (
                 b["scope"], D(b["i"]), _inr(b["level"]), D(b["pivot_j"])), True),
             _sig("Order block", "%s - %s (candle of %s, %s displacement)" % (
                 _inr(z["bottom"]), _inr(z["top"]), D(z["k"]), z["displacement"]), True),
             _sig("Retest", "first touch on %s, low %s, close %s held above the bottom" % (
                 _day(ctx.dates[i]), _inr(ctx.l[i]), _inr(ctx.c[i])), True),
             _sig("Dealing range", _smc_range_txt(rng), True)]
    head = ["Bullish change of character on %s: the close broke above the %s pivot high %s (%s structure)"
            % (D(b["i"]), D(b["pivot_j"]), _inr(b["level"]), b["scope"]),
            "Bar of %s pulled back into the bullish order block %s - %s for the first time and held, in the discount "
            "half of the dealing range" % (_day(ctx.dates[i]), _inr(z["bottom"]), _inr(z["top"]))]
    st = _build_swing(ctx, i, "smc_choch_ob", e, p["struct"], sdesc, vol_mode="contraction", vol_ratio=rv,
                      vol_ok_at=1.0, vol_text=("%.1fx the 20-day average on the retest (lighter is better)" % rv)
                      if rv else None, extra_targets=[tgt] if tgt else [], rule_signals=rules, head_reasons=head)
    return _smc_finish(st, {"pattern": "choch_ob", "timeframe": "1d", "choch_date": ctx.dates[b["i"]].isoformat(),
                            "choch_level": _r4(b["level"]), "choch_scope": b["scope"], "ob_top": _r4(z["top"]),
                            "ob_bottom": _r4(z["bottom"]), "ob_candle": ctx.dates[z["k"]].isoformat(),
                            "displacement": z["displacement"], "range_position": _r4(rng[3]),
                            "bsl_target": _r4(tgt[0]) if tgt else None})


def _smc_sweep_reversal(ctx, i):
    """SMC: sell-side liquidity sweep with a close back inside, then bullish displacement.

    Rule (engine nsetrader.smc, daily parameters): on a bar k within the last 3 bars (k = i-2 .. i) the low
    traded below a sell-side liquidity pool (an untouched internal pivot low, or equal lows) and the bar CLOSED
    back at or above it (a sweep, not a break); no close since then is below the swept level; and bar i is the
    FIRST bullish displacement bar since the sweep: a candle closing up with a range of at least 1.5 x ATR, or
    the third bar of a bullish fair value gap of at least 0.10 x ATR that formed after the sweep. The sweep bar
    itself can be the displacement bar.
    Trigger: the displacement bar's high (buy-stop one tick above it). Stop: the sweep low (the lowest low since
    the sweep) minus 0.25 x ATR, clamped like every swing stop. Chart target: the nearest buy-side liquidity
    when it is closer than other resistance. Descriptive only: on NSE daily bars sell-side sweeps did not lift
    the odds, and on 15m they were followed by slightly MORE downside (smc-spec §10.3)."""
    if not _ready(ctx, i, 30):
        return None
    tl = ctx.smc()
    p = _smc_pat_sweep(ctx, tl, i)
    if p is None:
        return None
    k, sw, level, disp, lo_j = p["k"], p["sw"], p["level"], p["disp"], p["lo_j"]
    D = lambda j: _day(ctx.dates[j], ctx.dates[i])   # noqa: E731
    e = _entry_pending(ctx.h[i], "the displacement bar's high")
    tgt = _smc_bsl_candidate(tl, i, e["entry"], TARGET_MIN_ATR * ctx.atr[i], D)
    rv = _rvol(ctx, i)
    what = _smc_pool_word(sw.get("kind"))
    rules = [_sig("Sweep", "low %s on %s traded below %s %s and closed back at %s" % (
                 _inr(ctx.l[k]), D(k), what, _inr(level), _inr(ctx.c[k])), True),
             _sig("Displacement", ("bullish candle of %.1f ATR on %s" % ((ctx.h[i] - ctx.l[i]) / ctx.atr[i - 1],
                                                                         _day(ctx.dates[i])))
                  if disp == "range" else "bullish fair value gap %s - %s completed on %s" % (
                      _inr(ctx.h[i - 2]), _inr(ctx.l[i]), _day(ctx.dates[i])), True)]
    if sw.get("major"):
        rules.append(_sig("Pool", "a major pool (equal lows or a swing low)", True))
    head = ["Sell-side liquidity sweep on %s: the low %s ran the stops under %s %s and the close came back above it"
            % (D(k), _inr(ctx.l[k]), what, _inr(level)),
            "Bar of %s is the bullish displacement after the sweep (close %s)" % (_day(ctx.dates[i]), _inr(ctx.c[i]))]
    st = _build_swing(ctx, i, "smc_sweep_reversal", e, ctx.l[lo_j], "the sweep low of %s" % D(lo_j),
                      vol_mode="expansion", vol_ratio=rv, vol_ok_at=1.2,
                      vol_text=("%.1fx the 20-day average on the displacement bar" % rv) if rv else None,
                      extra_targets=[tgt] if tgt else [], rule_signals=rules, head_reasons=head)
    return _smc_finish(st, {"pattern": "sweep_reversal", "timeframe": "1d", "sweep_date": ctx.dates[k].isoformat(),
                            "swept_level": _r4(level), "pool": sw.get("kind"), "major": bool(sw.get("major")),
                            "sweep_low": _r4(ctx.l[lo_j]), "displacement": disp,
                            "bsl_target": _r4(tgt[0]) if tgt else None})


def _smc_fvg_fill(ctx, i):
    """SMC: in an uptrend, a bullish fair value gap is filled and price closes back above it.

    Rule (engine nsetrader.smc, daily parameters): the swing structure is bullish at the close of bar i (the
    last close-based swing break was up); a live bullish fair value gap (bar 3's low above bar 1's high, the
    middle candle closing above it, at least 0.10 x ATR) was traded into for the first time on a bar k within
    the last 3 bars (k = i-2 .. i: low <= the gap's top) without any close below the gap's bottom since; and
    bar i is the first close back ABOVE the gap's top since k (the touch bar itself counts).
    Trigger: the gap's top (fired on bar i): market within 1% of it, else a buy-stop one tick above bar i's
    high, dropped beyond 1 x ATR. Stop: below the gap: the lower of its bottom and the lowest low of the fill,
    minus 0.25 x ATR, clamped like every swing stop. Chart target: the nearest buy-side liquidity when it is
    closer than other resistance. Descriptive only: about 95% of daily gaps get visited, so "gaps get filled"
    predicts nothing; first touches of bullish FVGs held no better than any level (smc-spec §5, §10.4)."""
    if not _ready(ctx, i, 30):
        return None
    tl = ctx.smc()
    p = _smc_pat_fvg_fill(ctx, tl, i)
    if p is None:
        return None
    f, k, lo_j, fill, lb = p["f"], p["k"], p["lo_j"], p["fill"], p["last_break"]
    top, bottom = f.top, f.bottom
    c = ctx.c[i]
    D = lambda j: _day(ctx.dates[j], ctx.dates[i])   # noqa: E731
    atr = ctx.atr[i]
    e = _entry_fired(ctx, i, top, SWING_MARKET_WITHIN_PCT, SWING_MAX_CHASE_ATR * atr, "the top of the bullish FVG")
    if e is None:
        return None
    e["level_desc"] = "the top of the bullish FVG"
    struct = p["struct"]
    sdesc = "the gap's bottom" if struct == bottom else "the fill's low of %s" % D(lo_j)
    tgt = _smc_bsl_candidate(tl, i, e["entry"], TARGET_MIN_ATR * atr, D)
    rv = _rvol(ctx, i)
    sval = "bullish swing structure"
    if lb is not None:
        sval += " since the %s up on %s above %s" % (lb[1]["kind"], D(lb[0]), _inr(lb[1]["level"]))
    span = "on %s" % D(k) if lo_j == k else "from %s (low %s on %s)" % (D(k), _inr(ctx.l[lo_j]), D(lo_j))
    rules = [_sig("SMC structure", sval, True),
             _sig("Fair value gap", "%s - %s (from %s)" % (_inr(bottom), _inr(top), D(f.k)), True),
             _sig("Fill", "traded into the gap %s, %d%% filled; close %s back above its top" % (
                 span, round(fill * 100), _inr(c)), True)]
    head = ["Bullish swing structure; the bullish fair value gap %s - %s left on %s was traded into %s (%d%% filled)"
            % (_inr(bottom), _inr(top), D(f.k), span, round(fill * 100)),
            "Bar of %s closed at %s, back above the gap's top" % (_day(ctx.dates[i]), _inr(c))]
    st = _build_swing(ctx, i, "smc_fvg_fill", e, struct, sdesc, vol_mode="contraction", vol_ratio=rv, vol_ok_at=1.0,
                      vol_text=("%.1fx the 20-day average on the close back above (lighter is better)" % rv)
                      if rv else None,
                      extra_targets=[tgt] if tgt else [], rule_signals=rules, head_reasons=head)
    return _smc_finish(st, {"pattern": "fvg_fill", "timeframe": "1d", "fvg_top": _r4(top), "fvg_bottom": _r4(bottom),
                            "fvg_from": ctx.dates[f.k].isoformat(), "touch_date": ctx.dates[k].isoformat(),
                            "fill": round(fill, 3), "bsl_target": _r4(tgt[0]) if tgt else None})


# ------------------------------------------------------------------ next session (pre-market)

NEXT_STOP_RULE = ("the entry becomes the higher of the plan's entry and one tick above the 09:15-09:30 high, and the "
                  "stop one tick below the 09:15-09:30 midpoint, kept 0.3%-2% below that entry")


def _next_common(ctx, i, sid, rules, head, trend_note=None, vol_text=None):
    atr = ctx.atr[i]
    c = ctx.c[i]
    pdh = ctx.h[i]
    exp_orb = c + EXPECTED_ORB_HIGH_ATR * atr
    if pdh >= exp_orb:
        trigger, tdesc = pdh, "the previous day's high"
    else:
        trigger, tdesc = exp_orb, "the expected opening-range high (close + 0.2 x ATR)"
    entry = _tick_above(trigger)
    d = EXPECTED_ORB_RANGE_ATR / 2.0 * atr
    d = min(max(d, entry * INTRA_STOP_MIN_PCT / 100.0), entry * INTRA_STOP_MAX_PCT / 100.0)
    stop = market.round_to_tick(entry - d, "down")
    if not (0 < stop < entry):
        return None
    sess = market.next_trading_day(ctx.dates[i])
    valid = datetime.datetime.combine(sess, market.ENTRY_END, market.IST)
    cands = ctx.resistances(i, entry, include_current=True)
    ta, ta_basis = _pick_target(cands, entry, max(entry * INTRA_TARGET_MIN_PCT / 100.0, 0.15 * atr),
                                INTRA_TARGET_MAX_ATR * atr)
    nearest = next(((p, b) for p, b, real in cands if real), None)
    room_part, room = _room_part(nearest, entry, stop)
    atr_pct = atr / c * 100
    ext = (entry - ctx.ema20[i]) / atr if ctx.ema20[i] is not None else None
    rv = _rvol(ctx, i)
    parts = [_trend_part(ctx, i, "full"), _adx_part(ctx, i), _rs_part(ctx, i),
             _volume_part("expansion", rv, vol_text or ("%.1fx the 20-day average on the last session" % rv if rv else None),
                          1.2),
             room_part, _clean_part(ext, ctx.clv[i], None, "EMA20"),
             _part("Daily range", _pts(atr_pct, 1.0, 2.5, 10), 10, "ATR %.2f%% of price" % atr_pct, atr_pct >= 1.5)]
    if trend_note and parts[0] is not None:
        parts[0]["value"] += "; " + trend_note
    score, parts = _finish_score(parts)
    stop_basis = ("provisional: the expected opening-range midpoint, about 0.21 x ATR below entry (confirm after "
                  "09:30: %s)" % NEXT_STOP_RULE)
    instr = ("Buy above %s (%s + 1 tick) or above the 09:15-09:30 high if that is higher; place the order "
             "after 09:30, entries until 14:30 on %s" % (_inr(entry), tdesc, _wday(sess)))
    reasons = list(head) + _context_reasons(ctx, i, parts) + [
        "Plan for %s: %s" % (_wday(sess), instr),
        "Provisional stop %s (%.2f%% below entry); confirm after 09:30 when the opening range is known: %s"
        % (_inr(stop), (entry - stop) / entry * 100, NEXT_STOP_RULE),
        ("Chart target %s (%+.1f%%): %s" % (_inr(ta), (ta / entry - 1) * 100, ta_basis)) if ta is not None else
        "No chart resistance within reach of one day's range (2 x ATR)",
        "Day trade: flat by %s IST whatever happens" % _flat_by(sess)]
    signals = list(rules) + [_sig(p["name"], p["value"], p["ok"]) for p in parts] + [
        _sig("Levels", "provisional (confirm after 09:30)", False)]
    meta = {"date": ctx.dates[i].isoformat(), "session_date": sess.isoformat(), "provisional": True,
            "trigger": _r4(trigger), "trigger_fired": False, "entry_mode": "pending",
            "previous_high": _r4(pdh), "expected_orb_high": _r4(exp_orb), "atr": _r4(atr),
            "atr_pct": round(atr_pct, 3), "structure": None, "stop_clamp": None,
            "risk_pct": round((entry - stop) / entry * 100, 3),
            "nearest_resistance": _r4(nearest[0]) if nearest else None,
            "room_r": round(room, 2) if room is not None else None,
            "rs_3m": round(ctx.rs[i], 4) if ctx.rs[i] is not None else None,
            "rvol": round(rv, 3) if rv else None, "measured_move": None, "instruction": instr,
            "score_parts": {p["name"]: [p["pts"], p["max"]] for p in parts}}
    return Setup(id=sid, label=SETUP_LABELS[sid], style="intraday", entry_type="stop", entry=entry, stop=stop,
                 stop_basis=stop_basis, ta_target=ta, ta_basis=ta_basis, score=score, signals=signals,
                 reasons=reasons, valid_until=valid.isoformat(), bar_index=i, meta=meta)


def _next_ready(ctx, i):
    if not _ready(ctx, i, 30):
        return False
    return ctx.atr[i] / ctx.c[i] * 100 >= NEXT_MIN_ATR_PCT


def _next_strong_close(ctx, i):
    """Pre-market plan: strong close near the high on volume.

    Rule (last completed session i): close above the previous close, close in the top 20% of the day's
    range, volume >= 1.5x the 20-day average, daily ATR at least 1% of price. Plan: buy above
    max(the previous day's high, the expected opening-range high) + 1 tick; the levels are provisional
    until the 09:15-09:30 range is known."""
    if not _next_ready(ctx, i):
        return None
    clv, rv = ctx.clv[i], _rvol(ctx, i)
    if not (ctx.c[i] > ctx.c[i - 1] and clv >= 0.8 and rv is not None and rv >= 1.5):
        return None
    chg = (ctx.c[i] / ctx.c[i - 1] - 1) * 100
    rules = [_sig("Strong close", "%+.1f%%, closed at %d%% of the day's range (needs 80%%)" % (chg, round(clv * 100)), True)]
    head = ["%s closed %+.1f%% at %s, near the day's high of %s, on %.1fx average volume" % (
        _day(ctx.dates[i]), chg, _inr(ctx.c[i]), _inr(ctx.h[i]), rv)]
    return _next_common(ctx, i, "next_strong_close", rules, head,
                        vol_text="%.1fx the 20-day average on the last session (the setup needs 1.5x)" % rv)


def _next_nr7_inside(ctx, i):
    """Pre-market plan: NR7 or inside day coiled under resistance.

    Rule: bar i is NR7 or an inside bar, in an uptrend (close > EMA20 > EMA50), and the nearest real
    resistance (a confirmed swing high, the 20-day or the 52-week high, including bar i) is within
    1 x ATR above the close, so a push through the previous day's high can turn into a breakout.
    Daily ATR at least 1% of price. Plan as for every next-session idea."""
    if not _next_ready(ctx, i):
        return None
    if not (ctx.nr7[i] or ctx.inside[i]):
        return None
    e20, e50 = ctx.ema20[i], ctx.ema50[i]
    if e20 is None or e50 is None or not (ctx.c[i] > e20 > e50):
        return None
    atr = ctx.atr[i]
    res = ctx.resistances(i, ctx.c[i], include_current=True)
    res = [x for x in res if x[2]]
    if not res or res[0][0] - ctx.c[i] > 1.0 * atr:
        return None
    kinds = [k for k, ok in (("NR7", ctx.nr7[i]), ("inside day", ctx.inside[i])) if ok]
    rules = [_sig("Compression", " + ".join(kinds) + " on " + _day(ctx.dates[i]), True),
             _sig("Under resistance", "%s is %.1f ATR above the close" % (res[0][1], (res[0][0] - ctx.c[i]) / atr), True)]
    head = ["%s was a %s (range %s) just under resistance: %s" % (
        _day(ctx.dates[i]), " and ".join(kinds), _inr(ctx.h[i] - ctx.l[i]), res[0][1])]
    return _next_common(ctx, i, "next_nr7_inside", rules, head)


def _next_trend(ctx, i):
    """Pre-market plan: clean uptrend with enough range.

    Rule: Close > EMA20 > EMA50 > EMA200 with a rising EMA20, ADX > 20 with +DI > -DI, the close within
    2 ATR of the EMA20 (not stretched) and in the upper half of the day's range, and daily ATR at least
    1.5% of price so an intraday move has room. Plan as for every next-session idea: buy above
    max(previous day's high, expected opening-range high) + 1 tick, provisional stop about half the
    expected opening range below (0.3%-2%), all confirmed after 09:30."""
    if not _next_ready(ctx, i):
        return None
    c, e20, e50, e200 = ctx.c[i], ctx.ema20[i], ctx.ema50[i], ctx.ema200[i]
    if None in (e20, e50, e200, ctx.ema20[i - 5]):
        return None
    atr = ctx.atr[i]
    if not (c > e20 > e50 > e200 and e20 > ctx.ema20[i - 5]):
        return None
    a, pd, md = ctx.adx[i], ctx.pdi[i], ctx.mdi[i]
    if a is None or a <= 20 or pd <= md:
        return None
    if c - e20 > 2 * atr or ctx.clv[i] < 0.5 or atr / c * 100 < 1.5:
        return None
    rules = [_sig("Range", "ATR %.2f%% of price (needs 1.5%%)" % (atr / c * 100), True)]
    head = ["Clean uptrend into %s: close %s above the rising EMA20, ADX %.1f" % (_day(ctx.dates[i]), _inr(c), a)]
    return _next_common(ctx, i, "next_trend", rules, head,
                        trend_note="EMA20 rising over 5 sessions (setup rule: close > EMA20 > EMA50 > EMA200)")


# ------------------------------------------------------------------ intraday context

class _Intra:
    """Indicators and running session state for one intraday Series (all causal)."""

    def __init__(self, s, daily, index=None):
        self.s = s
        n = self.n = len(s)
        self.o, self.h, self.l, self.c = s.o, s.h, s.l, s.c
        self.v = [float(x or 0) for x in s.v]
        self.iv = s.interval_seconds
        self.t = s.t
        self.tod = [(int(t) + _IST_OFF) % 86400 for t in s.t]
        self.key = [(int(t) + _IST_OFF) // 86400 for t in s.t]
        h, l, c, v = self.h, self.l, self.c, self.v
        self.vwap = ind.vwap(h, l, c, v, s.t)
        self.ema9 = ind.ema(c, 9)
        self.ema21 = ind.ema(c, 21)
        self.srvol = ind.slot_relative_volume(s.t, v, 10, 5)
        self.d = _daily_ctx(daily, index) if daily is not None and len(daily) else None
        self.sess_start = [0] * n
        self.hod_prev = [None] * n
        self.maxc_prev = [None] * n
        self.lod = [None] * n
        self.low_after_orb = [None] * n
        self.orb = [None] * n
        self.first_orb = [False] * n
        self.first_hod = [False] * n
        self.open0 = [None] * n
        self.dj = [None] * n
        self.prev_ok = [False] * n
        orb_need = max(1, (_ORB_END_S - _OPEN_S) // self.iv - 1) if self.iv < 900 else 1
        cur = None
        for i in range(n):
            if self.key[i] != cur:
                cur = self.key[i]
                start = i
                hod, lod, maxc = -math.inf, math.inf, None
                oh, ol, ovs, on = -math.inf, math.inf, 0.0, 0
                has_open = self.tod[i] == _OPEN_S
                o0 = self.o[i] if has_open else None
                low_after = math.inf
                orb_seen = hod_seen = False
                sd = datetime.date.fromordinal(_EPOCH_ORD + cur)
                j, pok = None, False
                if self.d is not None:
                    j = bisect.bisect_left(self.d.dates, sd) - 1
                    if j >= 0:
                        pok = self.d.dates[j] == market.prev_trading_day(sd)
                    else:
                        j = None
            self.sess_start[i] = start
            self.open0[i] = o0
            self.dj[i] = j
            self.prev_ok[i] = pok
            self.hod_prev[i] = hod if i > start else None
            self.maxc_prev[i] = maxc
            if self.tod[i] < _ORB_END_S:
                oh, ol = max(oh, h[i]), min(ol, l[i])
                ovs += v[i]
                on += 1
            else:
                if on >= orb_need and has_open:
                    self.orb[i] = (oh, ol, ovs / on, on)
                low_after = min(low_after, l[i])
                self.low_after_orb[i] = low_after
                if self.orb[i] is not None:
                    above = c[i] > oh
                    self.first_orb[i] = above and not orb_seen
                    orb_seen = orb_seen or above
                newh = self.hod_prev[i] is not None and c[i] > self.hod_prev[i]
                self.first_hod[i] = newh and not hod_seen
                hod_seen = hod_seen or newh
            hod = max(hod, h[i])
            lod = min(lod, l[i])
            self.lod[i] = lod
            maxc = c[i] if maxc is None else max(maxc, c[i])

    def bar_end(self, i):
        return self.tod[i] + self.iv

    def smc15(self):
        """15-minute bars, ATR and SMC Timeline of this series (_Smc15), built on first use and cached."""
        sm = getattr(self, "_smc15", None)
        if sm is None:
            s = self.s
            sm = self._smc15 = _cached("smc15", (s,), lambda: _Smc15(s))
        return sm

    def in_window(self, i):
        return self.tod[i] >= _ORB_END_S and self.tod[i] + self.iv < _ENTRY_END_S

    def when(self, i):
        return market.to_ist(self.t[i] + self.iv)

    def hhmm(self, i):
        return market.to_ist(self.t[i]).strftime("%H:%M")


def _intra_ctx(intraday, daily, index=None):
    return _cached("intra", (intraday, daily, index), lambda: _Intra(intraday, daily, index))


def _intra_stop(entry, candidates):
    """(stop, basis, clamp): one tick below the first structure level that is 0.3%-2% below entry;
    if none fits, the 0.3% minimum or 2% maximum distance."""
    lo_pct, hi_pct = INTRA_STOP_MIN_PCT, INTRA_STOP_MAX_PCT
    tried = []
    for lvl, desc in candidates:
        st = _tick_below(lvl)
        pct = (entry - st) / entry * 100.0
        tried.append((lvl, desc, pct))
        if lo_pct <= pct <= hi_pct:
            return st, "one tick below %s %s" % (desc, _inr(lvl)), None
    far = [x for x in tried if x[2] > hi_pct]
    if far:
        lvl, desc, _p = far[0]
        return (market.round_to_tick(entry * (1 - hi_pct / 100.0), "down"),
                "2%% below entry, the maximum (%s %s is farther)" % (desc, _inr(lvl)), "max")
    lvl, desc, _p = tried[-1]
    return (market.round_to_tick(entry * (1 - lo_pct / 100.0), "down"),
            "0.3%% below entry, the minimum (%s %s is closer)" % (desc, _inr(lvl)), "min")


def _build_intra(ctx, i, sid, e, stop_cands, *, vol_ratio, vol_text, vol_ok_at, extra_targets=(),
                 rules=(), head=()):
    d = ctx.d
    j = ctx.dj[i]
    atr_d = d.atr[j]
    entry = e["entry"]
    stop, stop_basis, clamp = _intra_stop(entry, stop_cands)
    if not (0 < stop < entry):
        return None
    hod = ctx.hod_prev[i]   # earlier bars only: the signal bar's own high is not resistance
    extra = list(extra_targets)
    if hod is not None and hod > entry:
        extra.append((hod, "today's high %s" % _inr(hod), True))
    if d.h[j] > entry:
        extra.append((d.h[j], "the previous day's high %s" % _inr(d.h[j]), True))
    cands = d.resistances(j, entry, extra, include_current=True)
    ta, ta_basis = _pick_target(cands, entry, max(entry * INTRA_TARGET_MIN_PCT / 100.0, 0.15 * atr_d),
                                INTRA_TARGET_MAX_ATR * atr_d)
    nearest = next(((p, b) for p, b, real in cands if real), None)
    end = ctx.when(i)
    if e["mode"] == "market":
        valid = end + datetime.timedelta(seconds=ctx.iv)
    else:
        valid = end + datetime.timedelta(minutes=INTRA_VALID_MINUTES)
    cap = datetime.datetime.combine(end.date(), market.ENTRY_END, market.IST)
    valid = min(valid, cap)
    # score
    c, vw = ctx.c[i], ctx.vwap[i]
    tp = 0.0
    bits = []
    dc, e20, e50, e200 = d.c[j], d.ema20[j], d.ema50[j], d.ema200[j]
    if e20 is not None and e50 is not None:
        tp += (5 if dc > e20 else 0) + (5 if e20 > e50 else 0)
        bits.append("daily close %s EMA20 %s EMA50" % (">" if dc > e20 else "<", ">" if e20 > e50 else "<"))
        if e200 is not None:
            tp += 5 if e50 > e200 else 0
            bits[-1] += " %s EMA200" % (">" if e50 > e200 else "<")
    e9, e21 = ctx.ema9[i], ctx.ema21[i]
    if e9 is not None and e21 is not None:
        tp += 5 if e9 > e21 else 0
        bits.append("5-min EMA9 %s EMA21" % (">" if e9 > e21 else "<"))
    tp += 5 if c > vw else 0
    bits.append("price %s VWAP %s" % (">" if c > vw else "<", _inr(vw)))
    trend_ok = (e20 is not None and e50 is not None and dc > e20 > e50 and c > vw
                and (e9 is None or e21 is None or e9 > e21))
    room_part, room = _room_part(nearest, entry, stop)
    ext = (entry - vw) / atr_d if atr_d else None
    cp = 0.0
    cp += 5.0 if (ext is not None and ext <= 0.3) else _pts(-(ext or 0), -0.8, -0.3, 5.0)
    clv = (c - ctx.l[i]) / (ctx.h[i] - ctx.l[i]) if ctx.h[i] > ctx.l[i] else 0.5
    cp += _pts(clv, 0.3, 0.7, 5.0)
    cp += {None: 5.0, "min": 3.0, "max": 1.0}[clamp]
    clean = _part("Cleanliness", cp, 15, "entry %.2f daily ATR above VWAP, closed at %d%% of the bar, %s" % (
        ext or 0, round(clv * 100), {None: "stop at the structure", "min": "stop widened to 0.3%",
                                     "max": "stop capped at 2%"}[clamp]), cp >= 10)
    parts = [_part("Trend", tp, 25, ", ".join(bits), trend_ok), _adx_part(d, j), _rs_part(d, j),
             _volume_part("expansion", vol_ratio, vol_text, vol_ok_at), room_part, clean]
    score, parts = _finish_score(parts)
    signals = list(rules) + [_sig(p["name"], p["value"], p["ok"]) for p in parts]
    when = ctx.hhmm(i)
    if e["mode"] == "market":
        plan = "Entry: buy at market near %s now (bar closed %s IST), valid until %s IST" % (
            _inr(entry), end.strftime("%H:%M"), valid.strftime("%H:%M"))
    elif e["mode"] == "extended":
        plan = ("The close is more than 0.5%% past %s, so buy-stop at %s (one tick above the signal bar's "
                "high %s), valid until %s IST" % (_inr(e["level"]), _inr(entry), _inr(e["trigger"]),
                                                  valid.strftime("%H:%M")))
    else:
        plan = "Entry: buy-stop at %s, valid until %s IST" % (_inr(entry), valid.strftime("%H:%M"))
    reasons = list(head) + [plan, "Stop %s (%.2f%% below entry): %s" % (_inr(stop), (entry - stop) / entry * 100, stop_basis)]
    if ta is not None:
        reasons.append("Chart target %s (%+.2f%%): %s" % (_inr(ta), (ta / entry - 1) * 100, ta_basis))
    if room is not None and room < 1.0 and nearest is not None:
        reasons.append("Caution: resistance at %s is only %.1fR above the entry" % (_inr(nearest[0]), room))
    reasons.append("Day trade: no new entry after 14:30, flat by %s IST" % _flat_by(end.date()))
    instr = ("Buy at market near %s" % _inr(entry) if e["mode"] == "market" else
             "Buy above %s (stop-limit)" % _inr(entry)) + ", valid until %s IST" % valid.strftime("%H:%M")
    meta = {"date": end.date().isoformat(), "time": end.isoformat(), "bar_start": when,
            "trigger": _r4(e["level"]), "order_above": _r4(e["trigger"]) if e["type"] == "stop" else None,
            "trigger_fired": e["fired"], "entry_mode": e["mode"],
            "atr": _r4(atr_d), "atr_pct": round(atr_d / d.c[j] * 100, 3), "vwap": _r4(vw),
            "previous_high": _r4(d.h[j]), "previous_close": _r4(d.c[j]),
            "orb_high": _r4(ctx.orb[i][0]) if ctx.orb[i] else None,
            "orb_low": _r4(ctx.orb[i][1]) if ctx.orb[i] else None,
            "structure": _r4(stop_cands[0][0]), "stop_clamp": clamp,
            "risk_pct": round((entry - stop) / entry * 100, 3),
            "nearest_resistance": _r4(nearest[0]) if nearest else None,
            "room_r": round(room, 2) if room is not None else None,
            "rs_3m": round(d.rs[j], 4) if d.rs[j] is not None else None,
            "rvol": round(vol_ratio, 3) if vol_ratio else None, "measured_move": None, "instruction": instr,
            "score_parts": {p["name"]: [p["pts"], p["max"]] for p in parts}}
    return Setup(id=sid, label=SETUP_LABELS[sid], style="intraday", entry_type=e["type"], entry=entry, stop=stop,
                 stop_basis=stop_basis, ta_target=ta, ta_basis=ta_basis, score=score, signals=signals,
                 reasons=reasons, valid_until=valid.isoformat(), bar_index=i, meta=meta)


def _intra_ready(ctx, i):
    if ctx.d is None or not ctx.in_window(i):
        return False
    j = ctx.dj[i]
    return j is not None and ctx.d.atr[j] is not None and ctx.d.atr[j] > 0


def _intra_entry(ctx, i, level, atr_d, desc):
    return _entry_fired(ctx, i, level, INTRA_MARKET_WITHIN_PCT, INTRA_MAX_CHASE_ATR * atr_d, desc)


# ------------------------------------------------------------------ intraday detectors

def _orb_breakout(ctx, i):
    """Opening-range breakout.

    Opening range: the bars that start 09:15-09:29 (three 5-minute bars; the 09:15 bar must be there
    and at most one bar may be missing). Rule: bar i (start >= 09:30, end < 14:30) is the FIRST bar of
    the session to close above the opening-range high, on volume >= 1.2x the opening-range bars'
    average. Entry: market within 0.5% of the range high, else buy above the signal bar's high.
    Stop: one tick below the range midpoint if that is 0.3%-2% below entry, else below the range low
    if that fits, else the 0.3% / 2% limit. Measured move: the range height added to the range high."""
    if not _intra_ready(ctx, i):
        return None
    orb = ctx.orb[i]
    if orb is None or not ctx.first_orb[i]:
        return None
    oh, ol, ovavg, on = orb
    if ovavg <= 0 or ctx.v[i] < 1.2 * ovavg:
        return None
    atr_d = ctx.d.atr[ctx.dj[i]]
    e = _intra_entry(ctx, i, oh, atr_d, "the opening-range high")
    if e is None:
        return None
    mid = (oh + ol) / 2.0
    vr = ctx.v[i] / ovavg
    measured = oh + (oh - ol)
    rules = [_sig("Opening range", "09:15-09:30 high %s, low %s" % (_inr(oh), _inr(ol)), True),
             _sig("Breakout", "first close above the range: %s at %s" % (_inr(ctx.c[i]), ctx.hhmm(i)), True),
             _sig("Breakout volume", "%.1fx the opening-range average (needs 1.2x)" % vr, True)]
    head = ["Opening range 09:15-09:30: %s to %s (%.2f%% wide)" % (_inr(ol), _inr(oh), (oh - ol) / oh * 100),
            "The %s bar closed at %s, the first close above the range high, on %.1fx the range's average volume"
            % (ctx.hhmm(i), _inr(ctx.c[i]), vr)]
    st = _build_intra(ctx, i, "orb_breakout", e, [(mid, "the opening-range midpoint"), (ol, "the opening-range low")],
                      vol_ratio=vr, vol_text="%.1fx the opening-range average volume" % vr, vol_ok_at=1.2,
                      extra_targets=[(measured, "measured move: the opening range added to its high")],
                      rules=rules, head=head)
    if st is not None:
        st.meta["measured_move"] = _r4(measured)
    return st


def _vwap_reclaim(ctx, i):
    """VWAP pullback and reclaim in an uptrend.

    Rule: bar i (09:30 <= start, end < 14:30, at least 6 bars into the session so VWAP means
    something) has EMA9 > EMA21 on 5-minute closes; earlier in the session price led: some bar closed
    at least 0.2% above VWAP and the session high before the pullback was at least 0.25 x daily ATR
    above VWAP (a real leg up, not chop around VWAP); within the last 6 bars a low touched VWAP
    (low <= VWAP) without dropping more than 0.5 x daily ATR below it; bar i closes back above VWAP as
    a green bar in the upper half of its range, either after a close at/below VWAP on bar i-1 or by a
    fresh dip to VWAP on bar i itself (bar i-1's low was above VWAP), so one pullback gives one signal.
    Trigger: VWAP (fired on bar i): market within 0.5%, else buy above the bar's high.
    Stop: one tick below the pullback low (the lowest low of those bars), within 0.3%-2%."""
    if not _intra_ready(ctx, i):
        return None
    ss = ctx.sess_start[i]
    if i - ss < 6:
        return None
    c, vw = ctx.c[i], ctx.vwap[i]
    e9, e21 = ctx.ema9[i], ctx.ema21[i]
    if e9 is None or e21 is None or e9 <= e21:
        return None
    if not (c > vw and c > ctx.o[i]) or ctx.h[i] <= ctx.l[i] or (c - ctx.l[i]) / (ctx.h[i] - ctx.l[i]) < 0.5:
        return None
    if not (ctx.c[i - 1] <= ctx.vwap[i - 1] or (ctx.l[i] <= vw and ctx.l[i - 1] > ctx.vwap[i - 1])):
        return None
    a = max(ss, i - 5)
    touch = [k for k in range(a, i + 1) if ctx.l[k] <= ctx.vwap[k]]
    if not touch:
        return None
    first_touch = touch[0]
    led = any(ctx.c[k] > ctx.vwap[k] * 1.002 for k in range(ss, first_touch))
    if not led:
        return None
    atr_d = ctx.d.atr[ctx.dj[i]]
    if first_touch <= ss:
        return None
    lead_j = _argmax(ctx.h, ss, first_touch)
    if ctx.h[lead_j] - ctx.vwap[lead_j] < 0.25 * atr_d:
        return None
    pj = _argmin(ctx.l, a, i + 1)
    pb_low = ctx.l[pj]
    if vw - pb_low > 0.5 * atr_d:
        return None
    e = _intra_entry(ctx, i, vw, atr_d, "VWAP")
    if e is None:
        return None
    rv = ctx.srvol[i]
    rules = [_sig("Intraday trend", "EMA9 %s > EMA21 %s" % (_inr(e9), _inr(e21)), True),
             _sig("Pullback", "low %s at %s touched VWAP" % (_inr(pb_low), ctx.hhmm(pj)), True),
             _sig("Reclaim", "close %s back above VWAP %s at %s" % (_inr(c), _inr(vw), ctx.hhmm(i)), True)]
    head = ["Price led above VWAP earlier, pulled back to it (low %s at %s) and the %s bar closed at %s, back "
            "above VWAP %s" % (_inr(pb_low), ctx.hhmm(pj), ctx.hhmm(i), _inr(c), _inr(vw)),
            "5-minute EMA9 is above EMA21, so the intraday trend is up"]
    return _build_intra(ctx, i, "vwap_reclaim", e, [(pb_low, "the pullback low")],
                        vol_ratio=rv, vol_text=("%.1fx the usual volume for this time of day" % rv) if rv else None,
                        vol_ok_at=1.0, rules=rules, head=head)


def _pdh_breakout(ctx, i):
    """Previous-day-high breakout.

    Rule: the session opened below the previous session's high (PDH, from the daily series, which must
    be the immediately preceding trading day); bar i (09:30 <= start, end < 14:30) is the first bar
    of the session to close above the PDH, with relative volume >= 1.5 (this bar's volume vs the same
    5-minute slot over the previous 10 sessions; with fewer than 5 such sessions, vs the session's
    average bar so far). Entry: market within 0.5% of the PDH, else buy above the bar's high.
    Stop: one tick below the low of the last 3 bars (the base under the PDH), within 0.3%-2%.
    Measured move: the previous day's range added to its high."""
    if not _intra_ready(ctx, i) or not ctx.prev_ok[i]:
        return None
    d, j = ctx.d, ctx.dj[i]
    pdh, pdl = d.h[j], d.l[j]
    o0 = ctx.open0[i]
    if o0 is None or o0 >= pdh:
        return None
    if ctx.c[i] <= pdh or (ctx.maxc_prev[i] is not None and ctx.maxc_prev[i] > pdh):
        return None
    ss = ctx.sess_start[i]
    rv = ctx.srvol[i]
    rv_desc = "this time of day over the last 10 sessions"
    if rv is None:
        prior = ctx.v[ss:i]
        m = sum(prior) / len(prior) if prior else 0
        rv = ctx.v[i] / m if m > 0 else None
        rv_desc = "the session's average bar so far"
    if rv is None or rv < 1.5:
        return None
    atr_d = d.atr[j]
    e = _intra_entry(ctx, i, pdh, atr_d, "the previous day's high")
    if e is None:
        return None
    a = max(ss, i - 2)
    bj = _argmin(ctx.l, a, i + 1)
    measured = pdh + (pdh - pdl)
    rules = [_sig("Previous day", "high %s, low %s (%s)" % (_inr(pdh), _inr(pdl), _day(d.dates[j])), True),
             _sig("Breakout", "first close above the PDH: %s at %s" % (_inr(ctx.c[i]), ctx.hhmm(i)), True),
             _sig("Relative volume", "%.1fx %s (needs 1.5x)" % (rv, rv_desc), True)]
    head = ["Opened at %s, below the previous day's high of %s; the %s bar closed above it at %s"
            % (_inr(o0), _inr(pdh), ctx.hhmm(i), _inr(ctx.c[i])),
            "Volume on the break was %.1fx %s" % (rv, rv_desc)]
    st = _build_intra(ctx, i, "pdh_breakout", e, [(ctx.l[bj], "the low of the last 3 bars")],
                      vol_ratio=rv, vol_text="%.1fx %s" % (rv, rv_desc), vol_ok_at=1.5,
                      extra_targets=[(measured, "measured move: the previous day's range added to its high")],
                      rules=rules, head=head)
    if st is not None:
        st.meta["measured_move"] = _r4(measured)
    return st


def _gap_and_go(ctx, i):
    """Gap and go.

    Rule: the session opened 1% to 4% above the previous close (the preceding trading day); since
    09:30 every low has held above the opening-range low and the gap has not been filled (the session
    low is above the previous close); bar i (09:30 <= start, end < 14:30) closes above VWAP and is the
    first bar since 09:30 to close above the high of the day so far. Entry: market within 0.5% of that
    high, else buy above the bar's high. Stop: one tick below the opening-range low (the thesis is
    "the gap holds the opening range"), within 0.3%-2%."""
    if not _intra_ready(ctx, i) or not ctx.prev_ok[i]:
        return None
    orb = ctx.orb[i]
    if orb is None or not ctx.first_hod[i]:
        return None
    d, j = ctx.d, ctx.dj[i]
    pc = d.c[j]
    o0 = ctx.open0[i]
    if o0 is None or pc <= 0:
        return None
    gap = (o0 / pc - 1.0) * 100.0
    if gap < 1.0 or gap > 4.0:
        return None
    oh, ol = orb[0], orb[1]
    if ctx.low_after_orb[i] is None or ctx.low_after_orb[i] <= ol or ctx.lod[i] <= pc:
        return None
    if ctx.c[i] <= ctx.vwap[i]:
        return None
    level = ctx.hod_prev[i]
    atr_d = d.atr[j]
    e = _intra_entry(ctx, i, level, atr_d, "the high of the day")
    if e is None:
        return None
    rv = ctx.srvol[i]
    measured = level + (oh - ol)
    rules = [_sig("Gap", "opened %+.2f%% at %s vs the previous close %s" % (gap, _inr(o0), _inr(pc)), True),
             _sig("Holding", "lows since 09:30 above the opening-range low %s; gap not filled" % _inr(ol), True),
             _sig("Go", "first close above the day's high %s at %s" % (_inr(level), ctx.hhmm(i)), True)]
    head = ["Gapped up %.2f%% (open %s vs close %s on %s) and held above the opening-range low %s"
            % (gap, _inr(o0), _inr(pc), _day(d.dates[j]), _inr(ol)),
            "The %s bar closed at %s, a new high of the day above %s" % (ctx.hhmm(i), _inr(ctx.c[i]), _inr(level))]
    st = _build_intra(ctx, i, "gap_and_go", e, [(ol, "the opening-range low")],
                      vol_ratio=rv, vol_text=("%.1fx the usual volume for this time of day" % rv) if rv else None,
                      vol_ok_at=1.0, extra_targets=[(measured, "measured move: the opening range added to the day's high")],
                      rules=rules, head=head)
    if st is not None:
        st.meta["gap_pct"] = round(gap, 3)
        st.meta["measured_move"] = _r4(measured)
    return st


# ------------------------------------------------------------------ intraday detectors: SMC on 15-minute bars

class _Smc15:
    """15-minute bars built from an intraday series (nsetrader.data.resample, buckets from 09:15), their ATR and
    SMC Timeline (15m parameters), and for every bar i of the source series done[i], the index of the last
    15-minute bar that has ENDED by the end of bar i (-1 before the first). A 15-minute bar is used only from the
    source bar whose end reaches the bucket's end, so series.upto(i) gives the same facts (every member of such a
    bucket starts at or before bar i)."""

    def __init__(self, s):
        from nsetrader import data as _data
        m = _data.resample(s, "15m") if len(s) else s
        self.m = m
        self.o, self.h, self.l, self.c, self.t = m.o, m.h, m.l, m.c, m.t
        self.atr = ind.atr(m.h, m.l, m.c, ATR_N)
        self.tl = _smc.Timeline(m, "15m")
        n = len(s)
        self.done = [-1] * n
        p = 0
        step = s.interval_seconds
        for i in range(n):
            end = s.t[i] + step
            while p < len(m.t) and m.t[p] + 900 <= end:
                p += 1
            self.done[i] = p - 1

    def when(self, k, ref=None):
        """'10:30' for a 15-minute bar of the session `ref` (an IST date), else 'Fri 20 Nov 14:45'."""
        d = market.to_ist(self.t[k])
        if ref is not None and d.date() == ref:
            return d.strftime("%H:%M")
        return "%s %s" % (_day(d.date(), ref), d.strftime("%H:%M"))


def _smc15_at(ctx, i):
    """(15-minute context, k) when 5-minute bar i (inside the entry window, with daily context) is the last bar of
    15-minute bar k, the one whose close completes it (so its close is k's close); (None, None) otherwise."""
    if not _intra_ready(ctx, i):
        return None, None
    sm = ctx.smc15()
    k = sm.done[i]
    if k < 30 or (i > 0 and sm.done[i - 1] == k) or not sm.atr[k]:
        return None, None
    if not sm.t[k] <= ctx.t[i] < sm.t[k] + 900:
        return None, None                        # bar i must be the bucket's own last 5-minute bar
    return sm, k


def _smc_intra_build(ctx, i, sm, k, sid, e, struct, sdesc, rules, head, meta, vol_ok_at=1.0):
    d, j = ctx.d, ctx.dj[i]
    atr_d = d.atr[j]
    ref = market.to_ist(ctx.t[i]).date()
    min_gap = max(e["entry"] * INTRA_TARGET_MIN_PCT / 100.0, 0.15 * atr_d)
    tgt = _smc_bsl_candidate(sm.tl, k, e["entry"], min_gap, lambda jj: sm.when(jj, ref))
    rv = ctx.srvol[i]
    st = _build_intra(ctx, i, sid, e, [(struct, sdesc)], vol_ratio=rv,
                      vol_text=("%.1fx the usual volume for this time of day" % rv) if rv else None,
                      vol_ok_at=vol_ok_at, extra_targets=[tgt] if tgt else [], rules=rules, head=head)
    meta = dict(meta, timeframe="15m", bar_15m=market.to_ist(sm.t[k]).strftime("%Y-%m-%d %H:%M"),
                atr_15m=_r4(sm.atr[k]), bsl_target=_r4(tgt[0]) if tgt else None)
    return _smc_finish(st, meta)


def _smc_choch_ob_15m(ctx, i):
    """SMC on 15-minute bars: bullish CHoCH, then the first pullback into its order block, in discount.

    The 15-minute bars are built from the 5-minute series (buckets from 09:15) and a 15-minute bar is read only
    from the 5-minute bar that completes it, inside the entry window (signal bars 09:30-14:30). Rule: the same as
    smc_choch_ob, on 15-minute bars with the 15m engine parameters (internal pivots 3, swing pivots 10, OB and FVG
    candles inside one session): a bullish CHoCH left a bullish order block with displacement; the 15-minute bar
    is the first to trade into it and closes at or above its bottom; the CHoCH's structure is still bullish; the
    15-minute dealing range is bullish with the close in its discount half.
    Trigger: the 15-minute retest bar's high (buy-stop one tick above it). Stop: one tick below the order
    block's bottom (or the retest low) minus 0.25 x the 15-minute ATR, kept 0.3%-2% below the entry like every
    intraday stop. Chart target: the nearest 15-minute buy-side liquidity when closer than other resistance
    (within 2 x daily ATR). Descriptive only: on 15m bars bullish OB first touches held no better than any level
    (smc-spec §10.4)."""
    sm, k = _smc15_at(ctx, i)
    if sm is None:
        return None
    p = _smc_pat_choch_ob(sm, sm.tl, k)
    if p is None:
        return None
    z, b, rng = p["z"], p["b"], p["rng"]
    ref = market.to_ist(ctx.t[i]).date()
    W = lambda jj: sm.when(jj, ref)   # noqa: E731
    e = _entry_pending(sm.h[k], "the 15-minute retest bar's high")
    struct = p["struct"] - 0.25 * sm.atr[k]
    sdesc = ("the order block's bottom less 0.25 x the 15-minute ATR" if p["struct_is_bottom"] else
             "the retest low less 0.25 x the 15-minute ATR")
    rules = [_sig("SMC structure", "15-minute %s CHoCH up at %s: close above the pivot high %s of %s" % (
                 b["scope"], W(b["i"]), _inr(b["level"]), W(b["pivot_j"])), True),
             _sig("Order block", "%s - %s (15-minute candle of %s, %s displacement)" % (
                 _inr(z["bottom"]), _inr(z["top"]), W(z["k"]), z["displacement"]), True),
             _sig("Retest", "first touch by the %s bar, low %s, close %s held above the bottom" % (
                 W(k), _inr(sm.l[k]), _inr(sm.c[k])), True),
             _sig("Dealing range", "15-minute " + _smc_range_txt(rng), True)]
    head = ["15-minute bullish change of character at %s: the close broke above the pivot high %s of %s (%s structure)"
            % (W(b["i"]), _inr(b["level"]), W(b["pivot_j"]), b["scope"]),
            "The %s 15-minute bar pulled back into the bullish order block %s - %s for the first time and held, in "
            "the discount half of the 15-minute dealing range" % (W(k), _inr(z["bottom"]), _inr(z["top"]))]
    meta = {"pattern": "choch_ob", "choch_time": market.to_ist(sm.t[b["i"]]).strftime("%Y-%m-%d %H:%M"),
            "choch_level": _r4(b["level"]), "choch_scope": b["scope"], "ob_top": _r4(z["top"]),
            "ob_bottom": _r4(z["bottom"]), "displacement": z["displacement"], "range_position": _r4(rng[3])}
    return _smc_intra_build(ctx, i, sm, k, "smc_choch_ob_15m", e, struct, sdesc, rules, head, meta)


def _smc_sweep_reversal_15m(ctx, i):
    """SMC on 15-minute bars: sell-side liquidity sweep with a close back inside, then bullish displacement.

    15-minute bars as for smc_choch_ob_15m (read from the 5-minute bar that completes them, signal bars
    09:30-14:30). Rule: the same as smc_sweep_reversal on 15-minute bars: within the last 3 fifteen-minute bars a
    low ran below a sell-side pool (an untouched 15m pivot low or equal lows) and closed back at or above it, no
    close since is below the swept level, and this 15-minute bar is the first bullish displacement bar since the
    sweep (range >= 1.5 x the 15m ATR closing up, or a bullish 15m FVG formed after the sweep).
    Trigger: the displacement bar's high (buy-stop one tick above it). Stop: one tick below the sweep low, kept
    0.3%-2% below the entry. Chart target: the nearest 15-minute buy-side liquidity when closer than other
    resistance. Descriptive only, and worse: on NSE 15-minute bars sell-side sweeps were followed by slightly
    MORE downside, the opposite of the stop-hunt story (smc-spec §10.3); the simulation decides, not the label."""
    sm, k = _smc15_at(ctx, i)
    if sm is None:
        return None
    p = _smc_pat_sweep(sm, sm.tl, k)
    if p is None:
        return None
    kk, sw, level, disp, lo_j = p["k"], p["sw"], p["level"], p["disp"], p["lo_j"]
    ref = market.to_ist(ctx.t[i]).date()
    W = lambda jj: sm.when(jj, ref)   # noqa: E731
    e = _entry_pending(sm.h[k], "the 15-minute displacement bar's high")
    what = _smc_pool_word(sw.get("kind"))
    rules = [_sig("Sweep", "15-minute low %s at %s traded below %s %s and closed back at %s" % (
                 _inr(sm.l[kk]), W(kk), what, _inr(level), _inr(sm.c[kk])), True),
             _sig("Displacement", ("bullish 15-minute candle of %.1f ATR at %s" % (
                 (sm.h[k] - sm.l[k]) / sm.atr[k - 1], W(k))) if disp == "range" else
                  "bullish 15-minute fair value gap %s - %s completed at %s" % (_inr(sm.h[k - 2]), _inr(sm.l[k]), W(k)),
                  True)]
    if sw.get("major"):
        rules.append(_sig("Pool", "a major pool (equal lows or a swing low)", True))
    head = ["15-minute sell-side liquidity sweep at %s: the low %s ran the stops under %s %s and closed back above it"
            % (W(kk), _inr(sm.l[kk]), what, _inr(level)),
            "The %s 15-minute bar is the bullish displacement after the sweep (close %s)" % (W(k), _inr(sm.c[k]))]
    meta = {"pattern": "sweep_reversal", "sweep_time": market.to_ist(sm.t[kk]).strftime("%Y-%m-%d %H:%M"),
            "swept_level": _r4(level), "pool": sw.get("kind"), "major": bool(sw.get("major")),
            "sweep_low": _r4(sm.l[lo_j]), "displacement": disp}
    return _smc_intra_build(ctx, i, sm, k, "smc_sweep_reversal_15m", e, sm.l[lo_j], "the 15-minute sweep low",
                            rules, head, meta, vol_ok_at=1.2)


def _smc_fvg_fill_15m(ctx, i):
    """SMC on 15-minute bars: in a 15-minute uptrend, a bullish FVG is filled and price closes back above it.

    15-minute bars as for smc_choch_ob_15m. Rule: the same as smc_fvg_fill on 15-minute bars: the 15m swing
    structure is bullish; a live bullish 15m fair value gap (three bars of one session, at least 0.10 x the 15m
    ATR) was first traded into within the last 3 fifteen-minute bars without a close below its bottom; this
    15-minute bar is the first close back above its top.
    Trigger: the gap's top (fired): market within 0.5% of it, else a buy-stop one tick above the 5-minute
    signal bar's high, dropped beyond 0.5 x daily ATR past. Stop: one tick below the gap (the lower of its bottom
    and the fill's low), kept 0.3%-2% below the entry. Chart target: the nearest 15-minute buy-side liquidity
    when closer than other resistance. Descriptive only: first touches of bullish 15m FVGs held no better than
    any level (smc-spec §10.4)."""
    sm, k = _smc15_at(ctx, i)
    if sm is None:
        return None
    p = _smc_pat_fvg_fill(sm, sm.tl, k)
    if p is None:
        return None
    f, kk, lo_j, fill = p["f"], p["k"], p["lo_j"], p["fill"]
    top, bottom = f.top, f.bottom
    ref = market.to_ist(ctx.t[i]).date()
    W = lambda jj: sm.when(jj, ref)   # noqa: E731
    atr_d = ctx.d.atr[ctx.dj[i]]
    e = _intra_entry(ctx, i, top, atr_d, "the top of the bullish 15-minute FVG")
    if e is None:
        return None
    struct = p["struct"]
    sdesc = "the 15-minute gap's bottom" if struct == bottom else "the 15-minute fill's low"
    rules = [_sig("SMC structure", "bullish 15-minute swing structure", True),
             _sig("Fair value gap", "%s - %s (15-minute, from %s)" % (_inr(bottom), _inr(top), W(f.k)), True),
             _sig("Fill", "traded into the gap from %s, %d%% filled; the %s bar closed %s back above its top" % (
                 W(kk), round(fill * 100), W(k), _inr(sm.c[k])), True)]
    head = ["Bullish 15-minute structure; the bullish 15-minute fair value gap %s - %s from %s was traded into from %s "
            "(%d%% filled)" % (_inr(bottom), _inr(top), W(f.k), W(kk), round(fill * 100)),
            "The %s 15-minute bar closed at %s, back above the gap's top" % (W(k), _inr(sm.c[k]))]
    meta = {"pattern": "fvg_fill", "fvg_top": _r4(top), "fvg_bottom": _r4(bottom),
            "fvg_from": market.to_ist(sm.t[f.k]).strftime("%Y-%m-%d %H:%M"),
            "touch_time": market.to_ist(sm.t[kk]).strftime("%Y-%m-%d %H:%M"), "fill": round(fill, 3)}
    return _smc_intra_build(ctx, i, sm, k, "smc_fvg_fill_15m", e, struct, sdesc, rules, head, meta)


# ------------------------------------------------------------------ intraday SHORT setups (added 2026-12-01)
#
# Mirrors of the intraday long setups for an intraday (MIS) short sale: NSE cash shares can be sold short only
# intraday and must be bought back the same day (docs/design/shorts-zones.md). Every one carries side "short":
# entry = where to SELL, stop ABOVE it (one tick above the structure, 0.3%-2% above the entry), the chart
# target is the nearest SUPPORT below (at most 2 x daily ATR away), rounding the conservative way for a
# short (entry and sell-stop DOWN, stop UP, target UP: closer to the entry). The long setups above are not
# touched; these live in their own registries (SHORT_INTRADAY_DETECTORS, SHORT_NEXT_SESSION_DETECTORS) and
# contexts, and read only bars <= i (same no-look-ahead rule).

SHORT_SETUP_LABELS = {
    "orb_breakdown": "Short: opening-range breakdown (09:15-09:30 low)",
    "vwap_rejection": "Short: VWAP rejection in a downtrend",
    "pdl_breakdown": "Short: previous-day-low break",
    "gap_down_and_go": "Short: gap down holding below the opening range",
    "next_weak_close": "Next session short: weak close near the low on volume",
    "next_nr7_support": "Next session short: NR7 / inside day on support",
    "next_downtrend": "Next session short: clean downtrend with enough range",
}
SETUP_LABELS.update(SHORT_SETUP_LABELS)

NEXT_SHORT_STOP_RULE = ("the entry becomes the lower of the plan's entry and one tick below the 09:15-09:30 low, and "
                        "the stop one tick above the 09:15-09:30 midpoint, kept 0.3%-2% above that entry")


def _daily_supports(d, i, below, extra=(), include_current=False):
    """Support levels below `below`, nearest (highest) first: [(price, basis, is_support)]. The mirror of
    _Daily.resistances: confirmed swing lows (5 bars each side) whose pivot is within 252 bars, the 20-day low and
    the 52-week low (bar i itself only when include_current), plus `extra` (projections unless flagged)."""
    pl5 = getattr(d, "_pl5", None)
    if pl5 is None:
        pl5 = d._pl5 = ind.swing_points(d.l, 5, 5, "low")
        d._pl5_confirm = [p[0] for p in pl5]
        lo52 = [None] * d.n
        ll252 = ind.rolling_min(d.l, 252)
        run = math.inf
        for k in range(d.n):
            if k < 251:
                run = min(run, d.l[k])
                lo52[k] = run if k >= 199 else None
            else:
                lo52[k] = ll252[k]
        d._lo52 = lo52
    cands = []
    k = bisect.bisect_right(d._pl5_confirm, i)
    for idx in range(k - 1, -1, -1):
        _ci, j, p = d._pl5[idx]
        if j < i - 252:
            break
        if p < below:
            cands.append((p, "swing low of %s on %s" % (_inr(p), _day(d.dates[j], d.dates[i])), True))
    r = i if include_current else i - 1
    if r >= 0 and d.ll20[r] is not None and d.ll20[r] < below:
        cands.append((d.ll20[r], "20-day low %s" % _inr(d.ll20[r]), True))
    if r >= 0 and d._lo52[r] is not None and d._lo52[r] < below:
        cands.append((d._lo52[r], "52-week low %s" % _inr(d._lo52[r]), True))
    for x in extra:
        p, basis = x[0], x[1]
        real = x[2] if len(x) > 2 else False
        if p is not None and 0 < p < below:
            cands.append((p, basis, real))
    cands.sort(key=lambda x: (-x[0], not x[2]))
    out = []
    for p, basis, real in cands:
        if out and abs(p - out[-1][0]) <= 0.001 * p:
            q = out[-1]
            if basis not in q[1]:
                out[-1] = (q[0], q[1] + "; " + basis, q[2] or real)
            continue
        out.append((p, basis, real))
    return out


def _pick_target_short(cands, entry, min_gap, max_gap=None):
    """Nearest support at least `min_gap` (and at most `max_gap`) below the entry -> (price rounded UP, basis)."""
    for p, basis, _real in cands:
        if max_gap is not None and p < entry - max_gap:
            break
        if p <= entry - min_gap:
            t = market.round_to_tick(p, "up")
            if 0 < t < entry:
                return t, basis
    return None, None


def _trend_part_short(ctx, i):
    c, e20, e50, e200 = ctx.c[i], ctx.ema20[i], ctx.ema50[i], ctx.ema200[i]
    if e20 is None or e50 is None:
        return None
    falling50 = i >= 10 and ctx.ema50[i - 10] is not None and e50 < ctx.ema50[i - 10]
    pts = (5 if c < e20 else 0) + (5 if e20 < e50 else 0) + (5 if falling50 else 0)
    val = "Close %s %s EMA20 %s %s EMA50 %s" % (_inr(c), "<" if c < e20 else ">", _inr(e20),
                                                 "<" if e20 < e50 else ">", _inr(e50))
    ok = c < e20 < e50
    if e200 is not None:
        pts += (5 if e50 < e200 else 0) + (5 if c < e200 else 0)
        val += " %s EMA200 %s" % ("<" if e50 < e200 else ">", _inr(e200))
        ok = ok and e50 < e200
    else:
        val += " (EMA200 needs 200 sessions)"
        ok = False
    return _part("Trend", pts, 25, val, ok)


def _adx_part_short(ctx, j):
    a, pd, md = ctx.adx[j], ctx.pdi[j], ctx.mdi[j]
    if a is None:
        return None
    pts = _pts(a, 15, 25, 15) if a <= 45 else 10.0
    if md <= pd:
        pts *= 0.5
    val = "ADX %.1f (-DI %.1f %s +DI %.1f)" % (a, md, ">" if md > pd else "<=", pd)
    return _part("ADX", pts, 15, val, a >= 20 and md > pd)


def _rs_part_short(ctx, j):
    rs = ctx.rs[j]
    if rs is None:
        return None
    val = "%+.1f%% vs %s over 3 months (stock %+.1f%%, index %+.1f%%)" % (
        rs * 100, ctx.index_name or "the index", ctx.stock_ret[j] * 100, ctx.index_ret[j] * 100)
    return _part("Relative weakness", _pts(-rs, -0.10, 0.10, 15), 15, val, rs < 0)


def _room_part_short(nearest, entry, stop):
    risk = stop - entry
    if nearest is None:
        return _part("Room to support", 15, 15, "no support below in the last 52 weeks", True), None
    p, basis = nearest
    room = (entry - p) / risk if risk > 0 else 0.0
    val = "next support %s (%s), %.1fR below entry" % (_inr(p), basis, room)
    return _part("Room to support", _pts(room, 0.5, 2.0, 15), 15, val, room >= 1.5), room


def _clean_part_short(ext_atr, clv_low, clamp, ext_label):
    """Cleanliness for a short: not stretched below EMA20 / VWAP, a close near the bar's LOW, stop at the
    structure. clv_low = (high - close) / range (1 = closed at the low)."""
    pts = 0.0
    bits = []
    if ext_atr is not None:
        pts += 5.0 if ext_atr <= 2.0 else _pts(-ext_atr, -4.0, -2.0, 5.0)
        bits.append("entry %.1f ATR below %s" % (ext_atr, ext_label))
    else:
        pts += 2.5
    pts += _pts(clv_low, 0.3, 0.7, 5.0)
    bits.append("closed at %d%% of the bar's range from its high" % round((clv_low or 0) * 100))
    pts += {None: 5.0, "min": 3.0, "max": 1.0}[clamp]
    bits.append({None: "stop at the structure", "min": "stop widened to the minimum distance",
                 "max": "stop capped tighter than the structure"}[clamp])
    return _part("Cleanliness", pts, 15, ", ".join(bits), pts >= 10)


def _context_reasons_short(ctx, i, parts):
    out = []
    by = {p["name"]: p for p in parts}
    t = by.get("Trend")
    if t and t["ok"]:
        out.append("Downtrend: the price is below its 20-day EMA, and the 20-day EMA is below the 50-day (and the "
                   "50-day below the 200-day)")
    a = by.get("ADX")
    if a and a["ok"]:
        out.append("Trend strength (down): %s" % a["value"])
    r = by.get("Relative weakness")
    if r is not None:
        out.append(("Underperformed" if ctx.rs[i] < 0 else "Outperformed") + " the index: " + r["value"])
    return out


class _IntraShort:
    """Running session state a short needs on top of _Intra (all causal): the session low before bar i, the
    lowest close before i, the session high (bar i included), the high since 09:30, and the first close below
    the opening-range low / below the low of the day."""

    def __init__(self, base):
        self.b = base
        n = base.n
        h, l, c = base.h, base.l, base.c
        self.lod_prev = [None] * n
        self.minc_prev = [None] * n
        self.hod = [None] * n
        self.high_after_orb = [None] * n
        self.first_orb_down = [False] * n
        self.first_lod = [False] * n
        cur = None
        for i in range(n):
            if base.key[i] != cur:
                cur = base.key[i]
                start = i
                hod, lod, minc = -math.inf, math.inf, None
                high_after = -math.inf
                orb_seen = lod_seen = False
            self.lod_prev[i] = lod if i > start else None
            self.minc_prev[i] = minc
            if base.tod[i] >= _ORB_END_S:
                high_after = max(high_after, h[i])
                self.high_after_orb[i] = high_after
                if base.orb[i] is not None:
                    below = c[i] < base.orb[i][1]
                    self.first_orb_down[i] = below and not orb_seen
                    orb_seen = orb_seen or below
                newl = self.lod_prev[i] is not None and c[i] < self.lod_prev[i]
                self.first_lod[i] = newl and not lod_seen
                lod_seen = lod_seen or newl
            hod = max(hod, h[i])
            lod = min(lod, l[i])
            self.hod[i] = hod
            minc = c[i] if minc is None else min(minc, c[i])


def _short_ctx(intraday, daily, index=None):
    base = _intra_ctx(intraday, daily, index)
    sx = getattr(base, "_short", None)
    if sx is None:
        sx = base._short = _IntraShort(base)
    return base, sx


def _intra_stop_short(entry, candidates):
    """(stop, basis, clamp): one tick ABOVE the first structure level that is 0.3%-2% above the entry; if none
    fits, the 0.3% minimum or 2% maximum distance (rounded UP)."""
    lo_pct, hi_pct = INTRA_STOP_MIN_PCT, INTRA_STOP_MAX_PCT
    tried = []
    for lvl, desc in candidates:
        st = _tick_above(lvl)
        pct = (st - entry) / entry * 100.0
        tried.append((lvl, desc, pct))
        if lo_pct <= pct <= hi_pct:
            return st, "one tick above %s %s" % (desc, _inr(lvl)), None
    far = [x for x in tried if x[2] > hi_pct]
    if far:
        lvl, desc, _p = far[0]
        return (market.round_to_tick(entry * (1 + hi_pct / 100.0), "up"),
                "2%% above entry, the maximum (%s %s is farther)" % (desc, _inr(lvl)), "max")
    lvl, desc, _p = tried[-1]
    return (market.round_to_tick(entry * (1 + lo_pct / 100.0), "up"),
            "0.3%% above entry, the minimum (%s %s is closer)" % (desc, _inr(lvl)), "min")


def _entry_fired_short(ctx, i, level, within_pct, max_chase, desc):
    """A short's entry when the trigger fired on bar i (a close below `level`): market at the close rounded DOWN
    while it is within `within_pct` below the level, else a sell-stop one tick below the bar's low, None when the
    close is more than `max_chase` below the level."""
    c = ctx.c[i]
    if c >= level * (1.0 - within_pct / 100.0):
        return {"type": "market", "entry": market.round_to_tick(c, "down"), "trigger": level, "level": level,
                "fired": True, "mode": "market", "desc": desc}
    if level - c > max_chase:
        return None
    return {"type": "stop", "entry": _tick_below(ctx.l[i]), "trigger": ctx.l[i], "fired": True,
            "mode": "extended", "desc": "the signal bar's low", "level": level}


def _intra_entry_short(ctx, i, level, atr_d, desc):
    return _entry_fired_short(ctx, i, level, INTRA_MARKET_WITHIN_PCT, INTRA_MAX_CHASE_ATR * atr_d, desc)


def _build_intra_short(ctx, sx, i, sid, e, stop_cands, *, vol_ratio, vol_text, vol_ok_at, extra_targets=(),
                       rules=(), head=()):
    d = ctx.d
    j = ctx.dj[i]
    atr_d = d.atr[j]
    entry = e["entry"]
    stop, stop_basis, clamp = _intra_stop_short(entry, stop_cands)
    if not (0 < entry < stop):
        return None
    lod = sx.lod_prev[i]
    extra = list(extra_targets)
    if lod is not None and lod < entry:
        extra.append((lod, "today's low %s" % _inr(lod), True))
    if d.l[j] < entry:
        extra.append((d.l[j], "the previous day's low %s" % _inr(d.l[j]), True))
    cands = _daily_supports(d, j, entry, extra, include_current=True)
    ta, ta_basis = _pick_target_short(cands, entry, max(entry * INTRA_TARGET_MIN_PCT / 100.0, 0.15 * atr_d),
                                      INTRA_TARGET_MAX_ATR * atr_d)
    nearest = next(((p, b) for p, b, real in cands if real), None)
    end = ctx.when(i)
    if e["mode"] == "market":
        valid = end + datetime.timedelta(seconds=ctx.iv)
    else:
        valid = end + datetime.timedelta(minutes=INTRA_VALID_MINUTES)
    cap = datetime.datetime.combine(end.date(), market.ENTRY_END, market.IST)
    valid = min(valid, cap)
    c, vw = ctx.c[i], ctx.vwap[i]
    tp = 0.0
    bits = []
    dc, e20, e50, e200 = d.c[j], d.ema20[j], d.ema50[j], d.ema200[j]
    if e20 is not None and e50 is not None:
        tp += (5 if dc < e20 else 0) + (5 if e20 < e50 else 0)
        bits.append("daily close %s EMA20 %s EMA50" % ("<" if dc < e20 else ">", "<" if e20 < e50 else ">"))
        if e200 is not None:
            tp += 5 if e50 < e200 else 0
            bits[-1] += " %s EMA200" % ("<" if e50 < e200 else ">")
    e9, e21 = ctx.ema9[i], ctx.ema21[i]
    if e9 is not None and e21 is not None:
        tp += 5 if e9 < e21 else 0
        bits.append("5-min EMA9 %s EMA21" % ("<" if e9 < e21 else ">"))
    tp += 5 if c < vw else 0
    bits.append("price %s VWAP %s" % ("<" if c < vw else ">", _inr(vw)))
    trend_ok = (e20 is not None and e50 is not None and dc < e20 < e50 and c < vw
                and (e9 is None or e21 is None or e9 < e21))
    room_part, room = _room_part_short(nearest, entry, stop)
    ext = (vw - entry) / atr_d if atr_d else None
    cp = 0.0
    cp += 5.0 if (ext is not None and ext <= 0.3) else _pts(-(ext or 0), -0.8, -0.3, 5.0)
    clv_low = (ctx.h[i] - c) / (ctx.h[i] - ctx.l[i]) if ctx.h[i] > ctx.l[i] else 0.5
    cp += _pts(clv_low, 0.3, 0.7, 5.0)
    cp += {None: 5.0, "min": 3.0, "max": 1.0}[clamp]
    clean = _part("Cleanliness", cp, 15, "entry %.2f daily ATR below VWAP, closed at %d%% of the bar from its high, "
                  "%s" % (ext or 0, round(clv_low * 100), {None: "stop at the structure", "min": "stop widened to 0.3%",
                                                            "max": "stop capped at 2%"}[clamp]), cp >= 10)
    parts = [_part("Trend", tp, 25, ", ".join(bits), trend_ok), _adx_part_short(d, j), _rs_part_short(d, j),
             _volume_part("expansion", vol_ratio, vol_text, vol_ok_at), room_part, clean]
    score, parts = _finish_score(parts)
    signals = list(rules) + [_sig(p["name"], p["value"], p["ok"]) for p in parts]
    if e["mode"] == "market":
        plan = "Entry: sell short at market near %s now (bar closed %s IST), valid until %s IST" % (
            _inr(entry), end.strftime("%H:%M"), valid.strftime("%H:%M"))
    elif e["mode"] == "extended":
        plan = ("The close is more than 0.5%% below %s, so sell short below %s (a sell-stop one tick below the signal "
                "bar's low %s), valid until %s IST" % (_inr(e["level"]), _inr(entry), _inr(e["trigger"]),
                                                       valid.strftime("%H:%M")))
    else:
        plan = "Entry: sell short below %s (sell-stop), valid until %s IST" % (_inr(entry), valid.strftime("%H:%M"))
    reasons = list(head) + [plan, "Stop %s (%.2f%% above entry): %s" % (_inr(stop), (stop - entry) / entry * 100,
                                                                        stop_basis)]
    if ta is not None:
        reasons.append("Chart target %s (%+.2f%%): %s" % (_inr(ta), (ta / entry - 1) * 100, ta_basis))
    if room is not None and room < 1.0 and nearest is not None:
        reasons.append("Caution: support at %s is only %.1fR below the entry" % (_inr(nearest[0]), room))
    reasons.append("Intraday short (MIS): no new entry after 14:30, bought back (flat) by %s IST" % _flat_by(end.date()))
    instr = ("Sell short at market near %s" % _inr(entry) if e["mode"] == "market" else
             "Sell short below %s (sell-stop)" % _inr(entry)) + ", valid until %s IST" % valid.strftime("%H:%M")
    meta = {"date": end.date().isoformat(), "time": end.isoformat(), "bar_start": ctx.hhmm(i),
            "trigger": _r4(e["level"]), "order_below": _r4(e["trigger"]) if e["type"] == "stop" else None,
            "order_above": None, "trigger_fired": e["fired"], "entry_mode": e["mode"],
            "atr": _r4(atr_d), "atr_pct": round(atr_d / d.c[j] * 100, 3), "vwap": _r4(vw),
            "previous_high": _r4(d.h[j]), "previous_low": _r4(d.l[j]), "previous_close": _r4(d.c[j]),
            "orb_high": _r4(ctx.orb[i][0]) if ctx.orb[i] else None,
            "orb_low": _r4(ctx.orb[i][1]) if ctx.orb[i] else None,
            "structure": _r4(stop_cands[0][0]), "stop_clamp": clamp,
            "risk_pct": round((stop - entry) / entry * 100, 3),
            "nearest_support": _r4(nearest[0]) if nearest else None, "nearest_resistance": None,
            "room_r": round(room, 2) if room is not None else None,
            "rs_3m": round(d.rs[j], 4) if d.rs[j] is not None else None,
            "rvol": round(vol_ratio, 3) if vol_ratio else None, "measured_move": None, "instruction": instr,
            "score_parts": {p["name"]: [p["pts"], p["max"]] for p in parts}, "side": "short"}
    return Setup(id=sid, label=SETUP_LABELS[sid], style="intraday", entry_type=e["type"], entry=entry, stop=stop,
                 stop_basis=stop_basis, ta_target=ta, ta_basis=ta_basis, score=score, signals=signals,
                 reasons=reasons, valid_until=valid.isoformat(), bar_index=i, meta=meta, side="short")


def _orb_breakdown(ctx, sx, i):
    """Opening-range breakdown (short).

    Opening range as for the long ORB (the 09:15, 09:20, 09:25 bars; the 09:15 bar must be there). Rule: bar i
    (start >= 09:30, end < 14:30) is the FIRST bar of the session to close below the opening-range low, on volume
    >= 1.2x the opening-range bars' average. Entry: sell short at market within 0.5% below the range low, else a
    sell-stop one tick below the signal bar's low (dropped beyond 0.5 x daily ATR below the low). Stop: one tick
    above the range midpoint if that is 0.3%-2% above the entry, else above the range high if that fits, else the
    0.3% / 2% limit. Measured move: the range height taken from the range low."""
    if not _intra_ready(ctx, i):
        return None
    orb = ctx.orb[i]
    if orb is None or not sx.first_orb_down[i]:
        return None
    oh, ol, ovavg, _on = orb
    if ovavg <= 0 or ctx.v[i] < 1.2 * ovavg:
        return None
    atr_d = ctx.d.atr[ctx.dj[i]]
    e = _intra_entry_short(ctx, i, ol, atr_d, "the opening-range low")
    if e is None:
        return None
    mid = (oh + ol) / 2.0
    vr = ctx.v[i] / ovavg
    measured = ol - (oh - ol)
    rules = [_sig("Opening range", "09:15-09:30 high %s, low %s" % (_inr(oh), _inr(ol)), True),
             _sig("Breakdown", "first close below the range: %s at %s" % (_inr(ctx.c[i]), ctx.hhmm(i)), True),
             _sig("Breakdown volume", "%.1fx the opening-range average (needs 1.2x)" % vr, True)]
    head = ["Opening range 09:15-09:30: %s to %s (%.2f%% wide)" % (_inr(ol), _inr(oh), (oh - ol) / oh * 100),
            "The %s bar closed at %s, the first close below the range low, on %.1fx the range's average volume"
            % (ctx.hhmm(i), _inr(ctx.c[i]), vr)]
    st = _build_intra_short(ctx, sx, i, "orb_breakdown", e,
                            [(mid, "the opening-range midpoint"), (oh, "the opening-range high")],
                            vol_ratio=vr, vol_text="%.1fx the opening-range average volume" % vr, vol_ok_at=1.2,
                            extra_targets=[(measured, "measured move: the opening range taken from its low")],
                            rules=rules, head=head)
    if st is not None:
        st.meta["measured_move"] = _r4(measured)
    return st


def _vwap_rejection(ctx, sx, i):
    """VWAP rejection in a downtrend (short).

    Rule: bar i (09:30 <= start, end < 14:30, at least 6 bars into the session) has EMA9 < EMA21 on 5-minute
    closes; earlier in the session price led DOWN: some bar closed at least 0.2% below VWAP and the session low
    before the bounce was at least 0.25 x daily ATR below VWAP; within the last 6 bars a high touched VWAP (high >=
    VWAP) without rising more than 0.5 x daily ATR above it; bar i closes back below VWAP as a red bar in the lower
    half of its range, either after a close at/above VWAP on bar i-1 or by a fresh poke to VWAP on bar i itself
    (bar i-1's high was below VWAP), so one bounce gives one signal. Trigger: VWAP (fired on bar i): market within
    0.5% below it, else a sell-stop below the bar's low. Stop: one tick above the bounce high, within 0.3%-2%."""
    if not _intra_ready(ctx, i):
        return None
    ss = ctx.sess_start[i]
    if i - ss < 6:
        return None
    c, vw = ctx.c[i], ctx.vwap[i]
    e9, e21 = ctx.ema9[i], ctx.ema21[i]
    if e9 is None or e21 is None or e9 >= e21:
        return None
    if not (c < vw and c < ctx.o[i]) or ctx.h[i] <= ctx.l[i] or (ctx.h[i] - c) / (ctx.h[i] - ctx.l[i]) < 0.5:
        return None
    if not (ctx.c[i - 1] >= ctx.vwap[i - 1] or (ctx.h[i] >= vw and ctx.h[i - 1] < ctx.vwap[i - 1])):
        return None
    a = max(ss, i - 5)
    touch = [k for k in range(a, i + 1) if ctx.h[k] >= ctx.vwap[k]]
    if not touch:
        return None
    first_touch = touch[0]
    if first_touch <= ss:
        return None
    led = any(ctx.c[k] < ctx.vwap[k] * 0.998 for k in range(ss, first_touch))
    if not led:
        return None
    atr_d = ctx.d.atr[ctx.dj[i]]
    lead_j = _argmin(ctx.l, ss, first_touch)
    if ctx.vwap[lead_j] - ctx.l[lead_j] < 0.25 * atr_d:
        return None
    pj = _argmax(ctx.h, a, i + 1)
    bounce_high = ctx.h[pj]
    if bounce_high - vw > 0.5 * atr_d:
        return None
    e = _intra_entry_short(ctx, i, vw, atr_d, "VWAP")
    if e is None:
        return None
    rv = ctx.srvol[i]
    rules = [_sig("Intraday trend", "EMA9 %s < EMA21 %s" % (_inr(e9), _inr(e21)), True),
             _sig("Bounce", "high %s at %s touched VWAP" % (_inr(bounce_high), ctx.hhmm(pj)), True),
             _sig("Rejection", "close %s back below VWAP %s at %s" % (_inr(c), _inr(vw), ctx.hhmm(i)), True)]
    head = ["Price led below VWAP earlier, bounced to it (high %s at %s) and the %s bar closed at %s, back below VWAP "
            "%s" % (_inr(bounce_high), ctx.hhmm(pj), ctx.hhmm(i), _inr(c), _inr(vw)),
            "5-minute EMA9 is below EMA21, so the intraday trend is down"]
    return _build_intra_short(ctx, sx, i, "vwap_rejection", e, [(bounce_high, "the bounce high")],
                              vol_ratio=rv, vol_text=("%.1fx the usual volume for this time of day" % rv) if rv else None,
                              vol_ok_at=1.0, rules=rules, head=head)


def _pdl_breakdown(ctx, sx, i):
    """Previous-day-low break (short).

    Rule: the session opened above the previous session's low (PDL, from the daily series, which must be the
    immediately preceding trading day); bar i (09:30 <= start, end < 14:30) is the first bar of the session to
    close below the PDL, with relative volume >= 1.5 (this bar's volume vs the same 5-minute slot over the
    previous 10 sessions; with fewer than 5 such sessions, vs the session's average bar so far). Entry: market
    within 0.5% below the PDL, else a sell-stop below the bar's low. Stop: one tick above the high of the last 3
    bars (the shelf over the PDL), within 0.3%-2%. Measured move: the previous day's range taken from its low."""
    if not _intra_ready(ctx, i) or not ctx.prev_ok[i]:
        return None
    d, j = ctx.d, ctx.dj[i]
    pdh, pdl = d.h[j], d.l[j]
    o0 = ctx.open0[i]
    if o0 is None or o0 <= pdl:
        return None
    if ctx.c[i] >= pdl or (sx.minc_prev[i] is not None and sx.minc_prev[i] < pdl):
        return None
    ss = ctx.sess_start[i]
    rv = ctx.srvol[i]
    rv_desc = "this time of day over the last 10 sessions"
    if rv is None:
        prior = ctx.v[ss:i]
        m = sum(prior) / len(prior) if prior else 0
        rv = ctx.v[i] / m if m > 0 else None
        rv_desc = "the session's average bar so far"
    if rv is None or rv < 1.5:
        return None
    atr_d = d.atr[j]
    e = _intra_entry_short(ctx, i, pdl, atr_d, "the previous day's low")
    if e is None:
        return None
    a = max(ss, i - 2)
    bj = _argmax(ctx.h, a, i + 1)
    measured = pdl - (pdh - pdl)
    rules = [_sig("Previous day", "high %s, low %s (%s)" % (_inr(pdh), _inr(pdl), _day(d.dates[j])), True),
             _sig("Breakdown", "first close below the PDL: %s at %s" % (_inr(ctx.c[i]), ctx.hhmm(i)), True),
             _sig("Relative volume", "%.1fx %s (needs 1.5x)" % (rv, rv_desc), True)]
    head = ["Opened at %s, above the previous day's low of %s; the %s bar closed below it at %s"
            % (_inr(o0), _inr(pdl), ctx.hhmm(i), _inr(ctx.c[i])),
            "Volume on the break was %.1fx %s" % (rv, rv_desc)]
    st = _build_intra_short(ctx, sx, i, "pdl_breakdown", e, [(ctx.h[bj], "the high of the last 3 bars")],
                            vol_ratio=rv, vol_text="%.1fx %s" % (rv, rv_desc), vol_ok_at=1.5,
                            extra_targets=[(measured, "measured move: the previous day's range taken from its low")],
                            rules=rules, head=head)
    if st is not None:
        st.meta["measured_move"] = _r4(measured)
    return st


def _gap_down_and_go(ctx, sx, i):
    """Gap down and go (short).

    Rule: the session opened 1% to 4% below the previous close (the preceding trading day); since 09:30 every
    high has held below the opening-range high and the gap has not been filled (the session high is below the
    previous close); bar i (09:30 <= start, end < 14:30) closes below VWAP and is the first bar since 09:30 to
    close below the low of the day so far. Entry: market within 0.5% below that low, else a sell-stop below the
    bar's low. Stop: one tick above the opening-range high (the thesis is "the gap holds below the opening range"),
    within 0.3%-2%."""
    if not _intra_ready(ctx, i) or not ctx.prev_ok[i]:
        return None
    orb = ctx.orb[i]
    if orb is None or not sx.first_lod[i]:
        return None
    d, j = ctx.d, ctx.dj[i]
    pc = d.c[j]
    o0 = ctx.open0[i]
    if o0 is None or pc <= 0:
        return None
    gap = (o0 / pc - 1.0) * 100.0
    if gap > -1.0 or gap < -4.0:
        return None
    oh, ol = orb[0], orb[1]
    if sx.high_after_orb[i] is None or sx.high_after_orb[i] >= oh or sx.hod[i] >= pc:
        return None
    if ctx.c[i] >= ctx.vwap[i]:
        return None
    level = sx.lod_prev[i]
    atr_d = d.atr[j]
    e = _intra_entry_short(ctx, i, level, atr_d, "the low of the day")
    if e is None:
        return None
    rv = ctx.srvol[i]
    measured = level - (oh - ol)
    rules = [_sig("Gap", "opened %+.2f%% at %s vs the previous close %s" % (gap, _inr(o0), _inr(pc)), True),
             _sig("Holding", "highs since 09:30 below the opening-range high %s; gap not filled" % _inr(oh), True),
             _sig("Go", "first close below the day's low %s at %s" % (_inr(level), ctx.hhmm(i)), True)]
    head = ["Gapped down %.2f%% (open %s vs close %s on %s) and held below the opening-range high %s"
            % (-gap, _inr(o0), _inr(pc), _day(d.dates[j]), _inr(oh)),
            "The %s bar closed at %s, a new low of the day below %s" % (ctx.hhmm(i), _inr(ctx.c[i]), _inr(level))]
    st = _build_intra_short(ctx, sx, i, "gap_down_and_go", e, [(oh, "the opening-range high")],
                            vol_ratio=rv, vol_text=("%.1fx the usual volume for this time of day" % rv) if rv else None,
                            vol_ok_at=1.0,
                            extra_targets=[(measured, "measured move: the opening range taken from the day's low")],
                            rules=rules, head=head)
    if st is not None:
        st.meta["gap_pct"] = round(gap, 3)
        st.meta["measured_move"] = _r4(measured)
    return st


# ------------------------------------------------------------------ next-session SHORT plans (daily bars)

def _next_common_short(ctx, i, sid, rules, head, trend_note=None, vol_text=None):
    atr = ctx.atr[i]
    c = ctx.c[i]
    pdl = ctx.l[i]
    exp_orb = c - EXPECTED_ORB_HIGH_ATR * atr
    if pdl <= exp_orb:
        trigger, tdesc = pdl, "the previous day's low"
    else:
        trigger, tdesc = exp_orb, "the expected opening-range low (close - 0.2 x ATR)"
    entry = _tick_below(trigger)
    if entry <= 0:
        return None
    dd = EXPECTED_ORB_RANGE_ATR / 2.0 * atr
    dd = min(max(dd, entry * INTRA_STOP_MIN_PCT / 100.0), entry * INTRA_STOP_MAX_PCT / 100.0)
    stop = market.round_to_tick(entry + dd, "up")
    if not (0 < entry < stop):
        return None
    sess = market.next_trading_day(ctx.dates[i])
    valid = datetime.datetime.combine(sess, market.ENTRY_END, market.IST)
    cands = _daily_supports(ctx, i, entry, include_current=True)
    ta, ta_basis = _pick_target_short(cands, entry, max(entry * INTRA_TARGET_MIN_PCT / 100.0, 0.15 * atr),
                                      INTRA_TARGET_MAX_ATR * atr)
    nearest = next(((p, b) for p, b, real in cands if real), None)
    room_part, room = _room_part_short(nearest, entry, stop)
    atr_pct = atr / c * 100
    ext = (ctx.ema20[i] - entry) / atr if ctx.ema20[i] is not None else None
    rv = _rvol(ctx, i)
    parts = [_trend_part_short(ctx, i), _adx_part_short(ctx, i), _rs_part_short(ctx, i),
             _volume_part("expansion", rv, vol_text or ("%.1fx the 20-day average on the last session" % rv if rv else None),
                          1.2),
             room_part, _clean_part_short(ext, 1.0 - (ctx.clv[i] if ctx.clv[i] is not None else 0.5), None, "EMA20"),
             _part("Daily range", _pts(atr_pct, 1.0, 2.5, 10), 10, "ATR %.2f%% of price" % atr_pct, atr_pct >= 1.5)]
    if trend_note and parts[0] is not None:
        parts[0]["value"] += "; " + trend_note
    score, parts = _finish_score(parts)
    stop_basis = ("provisional: the expected opening-range midpoint, about 0.21 x ATR above entry (confirm after "
                  "09:30: %s)" % NEXT_SHORT_STOP_RULE)
    instr = ("Sell short below %s (%s - 1 tick) or below the 09:15-09:30 low if that is lower; place the order "
             "after 09:30, entries until 14:30 on %s; bought back by the flat-by" % (_inr(entry), tdesc, _wday(sess)))
    reasons = list(head) + _context_reasons_short(ctx, i, parts) + [
        "Plan for %s: %s" % (_wday(sess), instr),
        "Provisional stop %s (%.2f%% above entry); confirm after 09:30 when the opening range is known: %s"
        % (_inr(stop), (stop - entry) / entry * 100, NEXT_SHORT_STOP_RULE),
        ("Chart target %s (%+.1f%%): %s" % (_inr(ta), (ta / entry - 1) * 100, ta_basis)) if ta is not None else
        "No chart support within reach of one day's range (2 x ATR)",
        "Intraday short (MIS): bought back (flat) by %s IST whatever happens" % _flat_by(sess)]
    signals = list(rules) + [_sig(p["name"], p["value"], p["ok"]) for p in parts] + [
        _sig("Levels", "provisional (confirm after 09:30)", False)]
    meta = {"date": ctx.dates[i].isoformat(), "session_date": sess.isoformat(), "provisional": True,
            "trigger": _r4(trigger), "trigger_fired": False, "entry_mode": "pending",
            "previous_low": _r4(pdl), "expected_orb_low": _r4(exp_orb), "atr": _r4(atr),
            "atr_pct": round(atr_pct, 3), "structure": None, "stop_clamp": None,
            "risk_pct": round((stop - entry) / entry * 100, 3),
            "nearest_support": _r4(nearest[0]) if nearest else None, "nearest_resistance": None,
            "room_r": round(room, 2) if room is not None else None,
            "rs_3m": round(ctx.rs[i], 4) if ctx.rs[i] is not None else None,
            "rvol": round(rv, 3) if rv else None, "measured_move": None, "instruction": instr,
            "score_parts": {p["name"]: [p["pts"], p["max"]] for p in parts}, "side": "short"}
    return Setup(id=sid, label=SETUP_LABELS[sid], style="intraday", entry_type="stop", entry=entry, stop=stop,
                 stop_basis=stop_basis, ta_target=ta, ta_basis=ta_basis, score=score, signals=signals,
                 reasons=reasons, valid_until=valid.isoformat(), bar_index=i, meta=meta, side="short")


def _next_weak_close(ctx, i):
    """Pre-market short plan: weak close near the low on volume.

    Rule (last completed session i): close below the previous close, close in the bottom 20% of the day's range,
    volume >= 1.5x the 20-day average, daily ATR at least 1% of price. Plan: sell short below min(the previous
    day's low, the expected opening-range low = close - 0.2 x ATR) - 1 tick; the levels are provisional until the
    09:15-09:30 range is known."""
    if not _next_ready(ctx, i):
        return None
    clv, rv = ctx.clv[i], _rvol(ctx, i)
    if not (ctx.c[i] < ctx.c[i - 1] and clv is not None and clv <= 0.2 and rv is not None and rv >= 1.5):
        return None
    chg = (ctx.c[i] / ctx.c[i - 1] - 1) * 100
    rules = [_sig("Weak close", "%+.1f%%, closed at %d%% of the day's range (needs 20%% or less)"
                  % (chg, round(clv * 100)), True)]
    head = ["%s closed %+.1f%% at %s, near the day's low of %s, on %.1fx average volume" % (
        _day(ctx.dates[i]), chg, _inr(ctx.c[i]), _inr(ctx.l[i]), rv)]
    return _next_common_short(ctx, i, "next_weak_close", rules, head,
                              vol_text="%.1fx the 20-day average on the last session (the setup needs 1.5x)" % rv)


def _next_nr7_support(ctx, i):
    """Pre-market short plan: NR7 or inside day coiled on support.

    Rule: bar i is NR7 or an inside bar, in a downtrend (close < EMA20 < EMA50), and the nearest real support (a
    confirmed swing low, the 20-day or the 52-week low, including bar i) is within 1 x ATR below the close, so a
    push through the previous day's low can turn into a breakdown. Daily ATR at least 1% of price."""
    if not _next_ready(ctx, i):
        return None
    if not (ctx.nr7[i] or ctx.inside[i]):
        return None
    e20, e50 = ctx.ema20[i], ctx.ema50[i]
    if e20 is None or e50 is None or not (ctx.c[i] < e20 < e50):
        return None
    atr = ctx.atr[i]
    sup = [x for x in _daily_supports(ctx, i, ctx.c[i], include_current=True) if x[2]]
    if not sup or ctx.c[i] - sup[0][0] > 1.0 * atr:
        return None
    kinds = [k for k, ok in (("NR7", ctx.nr7[i]), ("inside day", ctx.inside[i])) if ok]
    rules = [_sig("Compression", " + ".join(kinds) + " on " + _day(ctx.dates[i]), True),
             _sig("On support", "%s is %.1f ATR below the close" % (sup[0][1], (ctx.c[i] - sup[0][0]) / atr), True)]
    head = ["%s was a %s (range %s) just above support: %s" % (
        _day(ctx.dates[i]), " and ".join(kinds), _inr(ctx.h[i] - ctx.l[i]), sup[0][1])]
    return _next_common_short(ctx, i, "next_nr7_support", rules, head)


def _next_downtrend(ctx, i):
    """Pre-market short plan: clean downtrend with enough range.

    Rule: Close < EMA20 < EMA50 < EMA200 with a falling EMA20, ADX > 20 with -DI > +DI, the close within 2 ATR of
    the EMA20 (not stretched) and in the lower half of the day's range, and daily ATR at least 1.5% of price. Plan
    as for every next-session short: sell below min(previous day's low, expected opening-range low) - 1 tick,
    provisional stop about half the expected opening range above (0.3%-2%), all confirmed after 09:30."""
    if not _next_ready(ctx, i):
        return None
    c, e20, e50, e200 = ctx.c[i], ctx.ema20[i], ctx.ema50[i], ctx.ema200[i]
    if None in (e20, e50, e200, ctx.ema20[i - 5]):
        return None
    atr = ctx.atr[i]
    if not (c < e20 < e50 < e200 and e20 < ctx.ema20[i - 5]):
        return None
    a, pd, md = ctx.adx[i], ctx.pdi[i], ctx.mdi[i]
    if a is None or a <= 20 or md <= pd:
        return None
    if e20 - c > 2 * atr or ctx.clv[i] > 0.5 or atr / c * 100 < 1.5:
        return None
    rules = [_sig("Range", "ATR %.2f%% of price (needs 1.5%%)" % (atr / c * 100), True)]
    head = ["Clean downtrend into %s: close %s below the falling EMA20, ADX %.1f" % (_day(ctx.dates[i]), _inr(c), a)]
    return _next_common_short(ctx, i, "next_downtrend", rules, head,
                              trend_note="EMA20 falling over 5 sessions (setup rule: close < EMA20 < EMA50 < EMA200)")


_SHORT_INTRA_IMPL = OrderedDict([
    ("orb_breakdown", _orb_breakdown), ("vwap_rejection", _vwap_rejection), ("pdl_breakdown", _pdl_breakdown),
    ("gap_down_and_go", _gap_down_and_go)])
_SHORT_NEXT_IMPL = OrderedDict([
    ("next_weak_close", _next_weak_close), ("next_nr7_support", _next_nr7_support),
    ("next_downtrend", _next_downtrend)])
SHORT_SETUP_IDS = tuple(_SHORT_INTRA_IMPL) + tuple(_SHORT_NEXT_IMPL)


def _short_intra_public(sid, impl):
    def detector(intraday, i, daily, index=None):
        base, sx = _short_ctx(intraday, daily, index)
        return impl(base, sx, _norm_i(i, base.n))
    detector.__name__ = sid
    detector.__qualname__ = sid
    detector.__doc__ = impl.__doc__
    return detector


def _short_intra_as_ctx(impl):
    """An intraday short detector as fn(ctx, i) on the _Intra context (for history())."""
    def fn(ctx, i):
        sx = getattr(ctx, "_short", None)
        if sx is None:
            sx = ctx._short = _IntraShort(ctx)
        return impl(ctx, sx, i)
    return fn


def detect_intraday_short_at(intraday, i, daily, index=None):
    """Every intraday SHORT setup at intraday bar i, best score first (side "short")."""
    if intraday is None or not len(intraday):
        return []
    base, sx = _short_ctx(intraday, daily, index)
    i = _norm_i(i, base.n)
    return _rank([s for s in (f(base, sx, i) for f in _SHORT_INTRA_IMPL.values()) if s is not None])


def detect_next_session_short_at(daily, i, index=None):
    """Pre-market SHORT plans for the session after daily bar i (side "short", provisional)."""
    if daily is None or not len(daily):
        return []
    ctx = _daily_ctx(daily, index)
    i = _norm_i(i, ctx.n)
    return _rank([s for s in (f(ctx, i) for f in _SHORT_NEXT_IMPL.values()) if s is not None])


def is_short_setup(setup_or_id):
    sid = setup_or_id if isinstance(setup_or_id, str) else getattr(setup_or_id, "id", None)
    return sid in SHORT_SETUP_IDS or getattr(setup_or_id, "side", "long") == "short"


# ------------------------------------------------------------------ researched swing strategies

STRATEGY_PREFIX = "strat_"
_SCORE_PART_NAMES = {"Trend", "ADX", "Relative strength", "Volume", "Room to resistance", "Cleanliness"}


def strategy_setup_id(slug):
    return STRATEGY_PREFIX + slug


def is_strategy_setup(setup_or_id):
    sid = setup_or_id if isinstance(setup_or_id, str) else getattr(setup_or_id, "id", "")
    return bool(sid) and sid.startswith(STRATEGY_PREFIX)


def _strategy_ctx(ctx):
    """nsetrader.strategies.Ctx of this daily series (with the research's RS calibration), built once."""
    sc = getattr(ctx, "_strat_ctx", None)
    if sc is None:
        _strategies.load_research()
        sc = ctx._strat_ctx = _cached("strat", (ctx.s, ctx.index), lambda: _strategies.Ctx(ctx.s, ctx.index))
    return sc


def _make_strategy_impl(slug):
    st = _strategies.STRATEGIES[slug]
    sid = strategy_setup_id(slug)

    def impl(ctx, i):
        if not _ready(ctx, i, 253):
            return None
        sc = _strategy_ctx(ctx)
        sig = _strategies.signal(slug, sc, i)
        if sig is None:
            return None
        atr = ctx.atr[i]
        c = ctx.c[i]
        e = {"type": "market", "entry": market.round_to_tick(c, "up"), "trigger": c, "level": c, "fired": True,
             "mode": "market", "desc": "the signal close"}
        stop_raw, t1, t2, sdesc = _strategies.plan_levels(slug, sc, i, sig, e["entry"])
        extra = []
        if t1 is not None:
            extra.append((t1, "strategy target 1 (%s)" % (sig.t1_desc or ("%g x ATR" % st.t1_atr if st.t1_atr else
                                                                          "the rule's first target"))))
        if t2 is not None:
            extra.append((t2, "strategy target 2"))
        rules = [_sig(name + " (rule)" if name in _SCORE_PART_NAMES else name, text, True) for name, text in sig.checks]
        head = ["Strategy #%02d %s fired on %s (rules from the swing-strategies research, %s)"
                % (st.number, st.name, _day(ctx.dates[i]), _strategies.REPO_URL),
                "The strategy's own exits: %s" % st.exits]
        rv = _rvol(ctx, i)
        s = _build_swing(ctx, i, sid, e, stop_raw, sdesc, vol_ratio=rv, vol_ok_at=1.0,
                         vol_text=("%.1fx the 20-day average" % rv) if rv is not None else None,
                         extra_targets=extra, rule_signals=rules, head_reasons=head,
                         stop_override=(stop_raw, sdesc))
        if s is None:
            return None
        s.meta["strategy"] = {"slug": slug, "number": st.number, "name": st.name, "source": st.source,
                              "exits": st.exits, "hold": st.hold, "approx": list(st.approx),
                              "t1": _r4(t1), "t2": _r4(t2), "stop_rule": sdesc, "stop_rule_price": _r4(stop_raw)}
        return s

    impl.__name__ = sid
    impl.__doc__ = "Strategy #%02d %s (%s). Entry rules: %s. Exits: %s." % (
        st.number, st.name, st.source, "; ".join(st.rules), st.exits)
    return impl


_STRATEGY_IMPL = OrderedDict((strategy_setup_id(k), _make_strategy_impl(k))
                             for k, st in _strategies.STRATEGIES.items() if st.testable)
for _k, _st in _strategies.STRATEGIES.items():
    if _st.testable:
        SETUP_LABELS[strategy_setup_id(_k)] = "Strategy #%02d: %s" % (_st.number, _st.name)
STRATEGY_SETUP_IDS = tuple(_STRATEGY_IMPL)


# ------------------------------------------------------------------ registries and public API

_SWING_IMPL = OrderedDict([
    ("breakout_20d", _breakout_20d), ("breakout_52w", _breakout_52w), ("pullback_ema20", _pullback_ema20),
    ("bull_flag", _bull_flag), ("squeeze_breakout", _squeeze_breakout), ("oversold_bounce", _oversold_bounce),
    ("momentum_turn", _momentum_turn), ("smc_choch_ob", _smc_choch_ob), ("smc_sweep_reversal", _smc_sweep_reversal),
    ("smc_fvg_fill", _smc_fvg_fill)])
_INTRA_IMPL = OrderedDict([
    ("orb_breakout", _orb_breakout), ("vwap_reclaim", _vwap_reclaim), ("pdh_breakout", _pdh_breakout),
    ("gap_and_go", _gap_and_go), ("smc_choch_ob_15m", _smc_choch_ob_15m),
    ("smc_sweep_reversal_15m", _smc_sweep_reversal_15m), ("smc_fvg_fill_15m", _smc_fvg_fill_15m)])
_NEXT_IMPL = OrderedDict([
    ("next_strong_close", _next_strong_close), ("next_nr7_inside", _next_nr7_inside), ("next_trend", _next_trend)])


def _daily_public(sid, impl):
    def detector(daily, i, index=None):
        ctx = _daily_ctx(daily, index)
        return impl(ctx, _norm_i(i, ctx.n))
    detector.__name__ = sid
    detector.__qualname__ = sid
    detector.__doc__ = impl.__doc__
    return detector


def _intra_public(sid, impl):
    def detector(intraday, i, daily, index=None):
        ctx = _intra_ctx(intraday, daily, index)
        return impl(ctx, _norm_i(i, ctx.n))
    detector.__name__ = sid
    detector.__qualname__ = sid
    detector.__doc__ = impl.__doc__
    return detector


SWING_DETECTORS = OrderedDict((k, _daily_public(k, f)) for k, f in _SWING_IMPL.items())
INTRADAY_DETECTORS = OrderedDict((k, _intra_public(k, f)) for k, f in _INTRA_IMPL.items())
NEXT_SESSION_DETECTORS = OrderedDict((k, _daily_public(k, f)) for k, f in _NEXT_IMPL.items())
SHORT_INTRADAY_DETECTORS = OrderedDict((k, _short_intra_public(k, f)) for k, f in _SHORT_INTRA_IMPL.items())
SHORT_NEXT_SESSION_DETECTORS = OrderedDict((k, _daily_public(k, f)) for k, f in _SHORT_NEXT_IMPL.items())
STRATEGY_DETECTORS = OrderedDict((k, _daily_public(k, f)) for k, f in _STRATEGY_IMPL.items())


def _rank(found):
    return sorted(found, key=lambda s: (-s.score, s.id))


def detect_swing_at(daily, i, index=None, setup_ids=None):
    """Every swing setup at daily bar i (negative i counts from the end), best score first. setup_ids (addition
    2026-12-05) names the detectors to run, classic and researched strategies ("strat_<slug>") alike; None = the
    classic swing set (SWING_DETECTORS), unchanged."""
    if daily is None or not len(daily):
        return []
    ctx = _daily_ctx(daily, index)
    i = _norm_i(i, ctx.n)
    if setup_ids is None:
        fns = list(_SWING_IMPL.values())
    else:
        table = OrderedDict(list(_SWING_IMPL.items()) + list(_STRATEGY_IMPL.items()))
        fns = [table[x] for x in _resolve_ids(list(setup_ids), table)]
    return _rank([s for s in (f(ctx, i) for f in fns) if s is not None])


def detect_intraday_at(intraday, i, daily, index=None):
    """Every intraday setup at intraday bar i, best score first. `daily` gives the previous sessions'
    context; only its bars dated before bar i's session are read."""
    if intraday is None or not len(intraday):
        return []
    ctx = _intra_ctx(intraday, daily, index)
    i = _norm_i(i, ctx.n)
    return _rank([s for s in (f(ctx, i) for f in _INTRA_IMPL.values()) if s is not None])


def detect_next_session_at(daily, i, index=None):
    """Pre-market plans for the session after daily bar i."""
    if daily is None or not len(daily):
        return []
    ctx = _daily_ctx(daily, index)
    i = _norm_i(i, ctx.n)
    return _rank([s for s in (f(ctx, i) for f in _NEXT_IMPL.values()) if s is not None])


def detect_next_session(daily, index=None):
    """Pre-market intraday plans for the next session, from the last COMPLETED daily bar (the last bar
    when daily.last_bar_complete, else the one before). Levels are provisional until 09:30."""
    if daily is None or not len(daily):
        return []
    i = len(daily) - 1 if getattr(daily, "last_bar_complete", True) else len(daily) - 2
    if i < 0:
        return []
    return detect_next_session_at(daily, i, index)


def _resolve_ids(setup_id, table):
    if setup_id is None:
        return list(table)
    ids = [setup_id] if isinstance(setup_id, str) else list(setup_id)
    for x in ids:
        if x not in table:
            raise KeyError("unknown setup %r; known: %s" % (x, ", ".join(table)))
    return ids


def history(series, setup_id=None, index=None, *, daily=None, start=None, end=None):
    """[(i, Setup), ...] for bars start..end-1 (default: all), indicators computed once.

    Daily series: swing and next-session detectors (setup_id None = every swing one, SMC included). Intraday
    series: the intraday detectors; `daily` gives the previous days' context (when None it is built
    from the intraday bars themselves; only earlier sessions are ever read, so that is causal).
    `setup_id` may be one id or a list. Results equal detect_*_at(series, i) for every i."""
    if series is None or not len(series):
        return []
    n = len(series)
    lo = 0 if start is None else max(0, _norm_i(start, n) if start < 0 else int(start))
    hi = n if end is None else min(n, int(end) if end >= 0 else n + int(end))
    out = []
    if series.interval == "1d":
        table = OrderedDict(list(_SWING_IMPL.items()) + list(_NEXT_IMPL.items()) + list(_SHORT_NEXT_IMPL.items()) +
                            list(_STRATEGY_IMPL.items()))
        ids = _resolve_ids(setup_id, _SWING_IMPL) if setup_id is None else _resolve_ids(setup_id, table)
        ctx = _daily_ctx(series, index)
        fns = [table[x] for x in ids]
    else:
        if daily is None:
            from nsetrader import data as _data
            daily = _data.resample(series, "1d")
        table = OrderedDict(list(_INTRA_IMPL.items()) +
                            [(k, _short_intra_as_ctx(f)) for k, f in _SHORT_INTRA_IMPL.items()])
        ids = _resolve_ids(setup_id, _INTRA_IMPL) if setup_id is None else _resolve_ids(setup_id, table)
        ctx = _intra_ctx(series, daily, index)
        fns = [table[x] for x in ids]
    for i in range(lo, hi):
        for f in fns:
            s = f(ctx, i)
            if s is not None:
                out.append((i, s))
    return out
