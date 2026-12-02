"""Smart Money Concepts (SMC): a causal, bar-by-bar engine (DESIGN.md §10.2; spec docs/research/smc-spec.md).

Port of docs/research/smc_prototype.py (the reference that produced every number in the spec). The rules are
the spec's, unchanged; this module adds the public API, speed (only live objects are revisited each bar),
the unadjusted-series guard, plain-language text and the chart drawables.

    analyze_series(series, timeframe=None) -> dict          state + events + zones for one timeframe
    multi_timeframe(symbol, *, daily=None, now=None) -> dict the §10.3 "smc" block: 1d, 60m (built from 15m
                                                             by nsetrader.data.resample) and 15m
    state_features(state) -> dict                            the 22 numeric features (descriptive only)
    drawables(result, *, max_items=40) -> list               boxes / lines / liquidity / markers for the chart
    combine_bias(states) -> dict                             0.5 x 1d + 0.3 x 60m + 0.2 x 15m
    pick_block(daily_state, intraday_state=None) -> dict     the Pick "smc" block of DESIGN §10.7
    Timeline(series, interval)                               per-bar SMC facts for nsetrader.setups
    Engine(series, interval)                                 the state machine itself (Engine.step(i))

What the engine does (spec §2-§7; every element is known only at the close of the bar that confirms it):
  * pivots: a pivot high at bar j with length L is h[j] > max(h[j-L .. j-1]) and h[j] >= max(h[j+1 .. j+L]),
    known at j + L (identical to indicators.swing_points); two lengths, internal and swing (PARAMS);
    labels HH / LH / HL / LL against the previous pivot of the same level.
  * structure: close-based. A close above the latest unbroken pivot high is a bullish break: CHoCH when that
    level's trend was bearish, else BOS (the first break of a series is a BOS flagged "first"). An internal
    break on the same pivot bar as a swing break on the same bar is folded into the swing one.
  * order blocks: for every reported break, the origin bar m (the leg's extreme between the pivot and the
    break) and the OB candle k (the latest opposite-close candle in [m-3, m+1], same session intraday);
    zone from the leg's extreme to the far side of the OB candle, body when taller than 2 x ATR, capped at
    2 x ATR. Displacement is required (a candle of range >= 1.5 x ATR closing in the break direction, or a
    qualifying FVG, within 3 bars after k). Lifecycle fresh -> mitigated (first touch) -> breaker (a close
    through the far side; it then acts the other way) -> breaker_failed; expired after max_age bars.
  * fair value gaps: bullish when l[i] > h[i-2], the middle candle closes above h[i-2] and the gap is at least
    0.10 x ATR (same session intraday). open -> partial -> filled, or inverse (a close through the far side,
    an IFVG of the other side) -> inverse_failed; expired after max_age bars.
  * liquidity: every internal pivot high is a buy-side pool (BSL), every low a sell-side pool (SSL);
    equal highs / lows within 0.10 x ATR (and eq_max_bars) join one pool; a wick beyond with a close back
    inside SWEEPS it, a close beyond TAKES it. Inducement: the first internal pivot against a swing break.
  * dealing range from the latest swing break (strong low = the leg's origin, trailing high), position,
    premium / discount / equilibrium (0.45 - 0.55), OTE 62-79% retracement (bullish ranges).
  Same-bar order: zone touches/breaks, pool sweeps, new pivots, swing then internal breaks, OBs, FVGs,
  dealing range, inducement. Objects created on bar i are tested from bar i+1.

No look-ahead: Engine.step(i) reads bars 0..i only; running on series.upto(i) gives the same events and
state as the full run stopped at i (tests/test_smc.py checks it on daily, 60m and 15m data).

Unadjusted series (spec §13): Moneycontrol and Yahoo bars are split/bonus adjusted; the NSE bhavcopy is not.
For a series with adjusted False, a gap that looks like a corporate action (an open below 0.78x or above
1.6x the previous close) restarts the engine after it (a note says so); with fewer than MIN_BARS bars left
the timeframe is refused ("available": false with the reason).

Honesty (DESIGN §10.1): everything here is descriptive. On NSE history (21,499 stock-days, spec §10) no SMC
element improved the odds of a rise beyond chance, so nothing here may change a probability. Every text
this module writes carries EVIDENCE_NOTE.
"""

import contextlib
import contextvars
import datetime
import os
import threading
from collections import namedtuple

from nsetrader import indicators as ind
from nsetrader import market

__all__ = ["Engine", "Timeline", "PARAMS", "EVIDENCE_NOTE", "analyze_series", "multi_timeframe", "money_format",
           "state_features", "features", "drawables", "combine_bias", "pick_block", "lwc_time", "describe",
           "unadjusted_start", "FEATURE_KEYS", "MIN_BARS"]

EVIDENCE_NOTE = ("SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond "
                 "chance (see docs/research/smc-spec.md).")

# Calibrated on tests/fixtures/market (spec §11) from EVENT COUNTS and chart readability only, never from
# forward returns, so the evidence study (§10) is not fitted to its own outcome.
PARAMS = {
    "1d": {
        "internal_len": 3,      # internal pivots: 3 bars each side (known 3 sessions after the pivot)
        "swing_len": 10,        # swing pivots: 10 bars each side (two trading weeks)
        "atr_len": 14,
        "eq_tol_atr": 0.10,     # equal highs/lows: within 0.10 x ATR(14)
        "eq_max_bars": 60,      # ... and at most 60 bars apart
        "fvg_min_atr": 0.10,    # FVG gap at least 0.10 x ATR(14)
        "disp_atr": 1.5,        # displacement: a candle of range >= 1.5 x ATR in the break direction, or an FVG,
        "disp_window": 3,       # ... within the 3 bars after the OB candle
        "ob_max_atr": 2.0,      # an OB taller than 2 x ATR is cut to the OB candle's body (then capped)
        "max_age": 250,         # zones and pools expire after 250 bars (about one year)
        "sweep_recent": 5,      # a sweep is "recent" for 5 bars
        "same_session": False,  # intraday only: FVG bars and the OB candle stay inside one session
    },
    "60m": {
        "internal_len": 2, "swing_len": 7, "atr_len": 14, "eq_tol_atr": 0.10, "eq_max_bars": 70,
        "fvg_min_atr": 0.10, "disp_atr": 1.5, "disp_window": 3, "ob_max_atr": 2.0, "max_age": 140,
        "sweep_recent": 4, "same_session": True,
    },
    "15m": {
        "internal_len": 3, "swing_len": 10, "atr_len": 14, "eq_tol_atr": 0.10, "eq_max_bars": 100,
        "fvg_min_atr": 0.10, "disp_atr": 1.5, "disp_window": 3, "ob_max_atr": 2.0, "max_age": 250,
        "sweep_recent": 4, "same_session": True,
    },
}
# Not calibrated: other intraday intervals borrow the 15m set (said in the result's notes).
_PARAM_FALLBACK = {"5m": "15m", "1m": "15m"}

OTE = (0.62, 0.79)          # optimal trade entry: 62% to 79% retracement of the dealing-range leg
OTE_SWEET = 0.705
EQ_BAND = 0.05              # equilibrium: within 5% of the range midpoint (positions 0.45 .. 0.55)
MIN_BARS = 30               # fewer bars than this (after an unadjusted restart) -> not available
SPLIT_GAP_LOW = 0.78        # unadjusted series: open / previous close below this looks like a split or bonus
SPLIT_GAP_HIGH = 1.6        # ... above this like a consolidation
DRAW_BARS = {"1d": 130, "60m": 150, "15m": 150}   # the UI's default view (spec §9.2, §11)
KEEP_BARS = 400             # analyze_series keeps chart objects of the last KEEP_BARS bars
MTF_LOOKBACK = {"1d": 730, "15m": 120}             # calendar days (spec §8.1; 60m is built from the 15m bars)
MTF_15M_DAYS = 60           # the 15m state reads the last 60 calendar days (about 40 sessions)
MTF_WEIGHTS = {"1d": 0.5, "60m": 0.3, "15m": 0.2}

FEATURE_KEYS = ("smc_bias", "smc_internal_trend", "smc_swing_break_dir", "smc_swing_break_is_choch",
                "smc_bars_since_swing_break", "smc_internal_break_dir", "smc_internal_break_is_choch",
                "smc_bars_since_internal_break", "smc_range_position", "smc_in_discount", "smc_in_ote",
                "smc_dist_bull_ob_atr", "smc_in_bull_ob", "smc_dist_bear_ob_atr", "smc_dist_bull_fvg_atr",
                "smc_dist_bear_fvg_atr", "smc_dist_bsl_atr", "smc_dist_ssl_atr", "smc_bsl_is_equal",
                "smc_ssl_swept_recent", "smc_bsl_swept_recent", "smc_inducement_taken")

_IST_OFF = 19800
_NOW_LOCK = threading.RLock()


# ------------------------------------------------------------------ small helpers

def _params_for(interval, params=None):
    key = interval if interval in PARAMS else _PARAM_FALLBACK.get(interval, "1d")
    p = dict(PARAMS[key])
    p.update(params or {})
    return p


def _fmt_time(t, interval):
    d = market.to_ist(int(t))
    return d.date().isoformat() if interval == "1d" else d.strftime("%Y-%m-%d %H:%M")


def lwc_time(t, interval):
    """The chart's time format (app/server.py chart_from_series): daily "YYYY-MM-DD", intraday the bar
    start in epoch seconds + 19800 (Lightweight Charts shows UTC, so IST wall-clock times appear)."""
    if interval == "1d":
        return market.to_ist(int(t)).date().isoformat()
    return int(t) + _IST_OFF


def _r2(x):
    return None if x is None else round(float(x), 2)


_MONEY = contextvars.ContextVar("smc_money", default=None)


@contextlib.contextmanager
def money_format(fn):
    """Word prices with fn(x) instead of rupees inside this block (this thread only). The US analysis page uses
    it for dollars (nsetrader/us/smc.py); NSE callers never set it, so their text is unchanged."""
    tok = _MONEY.set(fn)
    try:
        yield
    finally:
        _MONEY.reset(tok)


def _inr(x):
    fn = _MONEY.get()
    return fn(x) if fn is not None else market.format_inr(x)


def _day_txt(iso):
    """'Wed 11 Nov' (daily) or 'Mon 23 Mar 10:30' (intraday) from the state's ISO time."""
    if not iso:
        return ""
    try:
        if len(iso) > 10:
            d = datetime.datetime.strptime(iso[:16], "%Y-%m-%d %H:%M")
            return "%s %d %s %s" % (d.strftime("%a"), d.day, d.strftime("%b"), d.strftime("%H:%M"))
        d = datetime.date.fromisoformat(iso[:10])
        return "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))
    except ValueError:
        return iso


def _word(b):
    return "bullish" if b > 0 else ("bearish" if b < 0 else "neutral")


# ------------------------------------------------------------------ unadjusted series

def unadjusted_start(series):
    """(start_index, note) for the engine. Adjusted series start at 0. An unadjusted one (the NSE bhavcopy)
    restarts after the last gap that looks like a split / bonus / consolidation (spec §13)."""
    if getattr(series, "adjusted", True):
        return 0, None
    o, c = series.o, series.c
    start, where = 0, None
    for i in range(1, len(c)):
        pc = c[i - 1]
        if not pc or pc <= 0:
            continue
        r = o[i] / pc
        if r < SPLIT_GAP_LOW or r > SPLIT_GAP_HIGH:
            start, where = i, (i, r)
    if where is None:
        return 0, ("the bars are not split/bonus adjusted (provider %s); no corporate-action-sized gap was found, "
                   "so the SMC engine ran on all of them" % getattr(series, "provider", "?"))
    i, r = where
    return start, ("the bars are not split/bonus adjusted (provider %s): the %+.0f%% gap on %s looks like a "
                   "corporate action, so the SMC engine starts after it (a split would draw a fake gap and a fake "
                   "break of structure)" % (getattr(series, "provider", "?"), (r - 1) * 100,
                                            _fmt_time(series.t[i], getattr(series, "interval", "1d"))))


def _complete(series):
    """The series without a forming last bar (spec §1: completed bars only)."""
    if len(series) and not getattr(series, "last_bar_complete", True):
        return series.upto(len(series) - 2) if len(series) > 1 else series.slice(0, 0)
    return series


# ------------------------------------------------------------------ the engine

class Structure:
    """Pivots, HH/HL/LH/LL labels, trend and close-based BOS / CHoCH for one pivot length."""

    def __init__(self, scope, length):
        self.scope = scope          # "internal" | "swing"
        self.L = int(length)
        self.trend = 0              # +1 bullish, -1 bearish, 0 not yet defined
        self.high = None            # last confirmed pivot high: dict(level, j, ci, label, broken)
        self.low = None
        self.prev_high_level = None
        self.prev_low_level = None
        self.pivots = []            # every confirmed pivot (for drawing and liquidity)


class Engine:
    """Bar-by-bar SMC state machine on a nsetrader Series (anything with t, o, h, l, c and interval).

    run(upto=None) steps to bar `upto` (inclusive; default the last). step(i) must be called for
    i = 0, 1, 2, ... in order. Indices in events and objects are bar indices of this series."""

    def __init__(self, series, interval=None, params=None):
        self.s = series
        self.interval = interval or getattr(series, "interval", "1d")
        self.p = _params_for(self.interval, params)
        p = self.p
        self.o, self.h, self.l, self.c, self.t = series.o, series.h, series.l, series.c, series.t
        self.n = len(self.c)
        self.atr = ind.atr(self.h, self.l, self.c, p["atr_len"])   # causal (nsetrader contract)
        self.sess = [(int(x) + _IST_OFF) // 86400 for x in self.t]
        self.internal = Structure("internal", p["internal_len"])
        self.swing = Structure("swing", p["swing_len"])
        self.events = []            # every event, in confirmation order
        self.obs = []               # order blocks (all, with status)
        self.fvgs = []              # fair value gaps (all, with status)
        self.pools = []             # liquidity pools (all, with status)
        self.range = None           # dealing range from the swing structure
        self.idm = None             # inducement (first internal pullback after a swing break)
        self.last_sweep = None
        self.i = -1
        # live objects (end_i None), ascending index, so each bar only revisits what can still change
        self._open_obs = []         # every OB with end_i None (with or without displacement)
        self._live_fvgs = []
        self._live_pools = []       # status "active"

    # -------------------------------------------------------------- helpers
    def _atr(self, i):
        a = self.atr[i]
        return a if (a is not None and a > 0) else None

    def _emit(self, ev):
        self.events.append(ev)
        return ev

    def run(self, upto=None):
        end = self.n if upto is None else min(self.n, upto + 1)
        for i in range(self.i + 1, end):
            self.step(i)
        return self

    # -------------------------------------------------------------- one bar
    def step(self, i):
        if i != self.i + 1:
            raise ValueError("Engine.step(%d) after bar %d: bars must be stepped in order" % (i, self.i))
        self.i = i
        self._update_zones(i)           # touches / fills / breaks of zones created on earlier bars
        self._update_pools(i)           # sweeps and runs of liquidity created on earlier bars
        for st in (self.swing, self.internal):
            self._pivots(st, i)
        swing_breaks = self._breaks(self.swing, i)
        internal_breaks = self._breaks(self.internal, i, swing_breaks)
        for ev in swing_breaks + internal_breaks:
            self._order_block(ev, i)
        self._fvg(i)
        self._range_update(i, swing_breaks)
        self._inducement(i, swing_breaks)

    # -------------------------------------------------------------- 1. pivots and labels
    def _pivots(self, st, i):
        L = st.L
        j = i - L
        if j - L < 0:
            return
        h, l = self.h, self.l
        # identical to nsetrader.indicators.swing_points(left=L, right=L): strict on the left, >= on the right
        if h[j] > max(h[j - L:j]) and h[j] >= max(h[j + 1:i + 1]):
            label = None
            if st.prev_high_level is not None:
                label = "HH" if h[j] > st.prev_high_level else "LH"
            piv = {"kind": "high", "level": h[j], "j": j, "ci": i, "label": label, "broken": False,
                   "scope": st.scope}
            st.prev_high_level = h[j]
            st.high = piv
            st.pivots.append(piv)
            if st.scope == "internal":
                self._new_pool(piv, i)
            else:
                self._mark_swing_pool(piv)
        if l[j] < min(l[j - L:j]) and l[j] <= min(l[j + 1:i + 1]):
            label = None
            if st.prev_low_level is not None:
                label = "HL" if l[j] > st.prev_low_level else "LL"
            piv = {"kind": "low", "level": l[j], "j": j, "ci": i, "label": label, "broken": False,
                   "scope": st.scope}
            st.prev_low_level = l[j]
            st.low = piv
            st.pivots.append(piv)
            if st.scope == "internal":
                self._new_pool(piv, i)
            else:
                self._mark_swing_pool(piv)

    # -------------------------------------------------------------- 2. BOS / CHoCH (close-based)
    def _breaks(self, st, i, swing_breaks=()):
        out = []
        c = self.c[i]
        for piv, d in ((st.high, +1), (st.low, -1)):
            if piv is None or piv["broken"]:
                continue
            if (d > 0 and c > piv["level"]) or (d < 0 and c < piv["level"]):
                piv["broken"] = True
                kind = "CHoCH" if st.trend == -d else "BOS"
                first = st.trend == 0
                st.trend = d
                dup = any(e["dir"] == d and e["pivot_j"] == piv["j"] for e in swing_breaks)
                ev = {"type": "break", "kind": kind, "dir": d, "scope": st.scope, "i": i,
                      "level": piv["level"], "pivot_j": piv["j"], "pivot_ci": piv["ci"],
                      "first": first, "dup_of_swing": dup}
                out.append(self._emit(ev))
        return out

    # -------------------------------------------------------------- 3. order blocks
    def _order_block(self, ev, i):
        """Bullish OB for a bullish break: the last down-close candle at the origin of the impulse."""
        if ev.get("dup_of_swing"):
            return
        a = self._atr(i)
        if a is None:
            return
        d, j = ev["dir"], ev["pivot_j"]
        lo, hi = j + 1, i - 1
        if hi < lo:
            return
        h, l, o, c = self.h, self.l, self.o, self.c
        # origin bar m: the extreme of the leg between the broken pivot and the break (latest on ties)
        m = lo
        for k in range(lo, hi + 1):
            if (d > 0 and l[k] <= l[m]) or (d < 0 and h[k] >= h[m]):
                m = k
        # OB candle: the latest opposite-close candle in [m-3, m+1] (inside the leg), else m itself
        k_ob = None
        for k in range(min(hi, m + 1), max(lo, m - 3) - 1, -1):
            if self.p["same_session"] and self.sess[k] != self.sess[m]:
                continue
            if (d > 0 and c[k] < o[k]) or (d < 0 and c[k] > o[k]):
                k_ob = k
                break
        if k_ob is None:
            k_ob = m
        # zone: from the leg extreme to the far side of the OB candle; too tall (> ob_max_atr x ATR) -> the
        # OB candle's body; still too tall -> capped at ob_max_atr x ATR from the leg extreme
        cap = self.p["ob_max_atr"] * a
        fit = "range"
        if d > 0:
            bottom, top = l[m], h[k_ob]
            if top - bottom > cap:
                body = max(o[k_ob], c[k_ob])
                top, fit = (body, "body") if body > bottom else (top, fit)
            if top - bottom > cap:
                top, fit = bottom + cap, "capped"
        else:
            top, bottom = h[m], l[k_ob]
            if top - bottom > cap:
                body = min(o[k_ob], c[k_ob])
                bottom, fit = (body, "body") if body < top else (bottom, fit)
            if top - bottom > cap:
                bottom, fit = top - cap, "capped"
        # displacement right after the OB candle (bars k_ob+1 .. k_ob+disp_window, not past the break):
        # a candle closing in the break direction with range >= disp_atr x ATR, or a qualifying FVG
        # (gap >= fvg_min_atr x ATR) whose middle candle is in that window
        disp = None
        w_end = min(i, k_ob + self.p["disp_window"])
        for b in range(k_ob + 1, w_end + 1):
            ab = self._atr(b - 1) or a
            if (c[b] - o[b]) * d > 0 and h[b] - l[b] >= self.p["disp_atr"] * ab:
                disp = "range"
                break
        if disp is None:
            for mid in range(k_ob + 1, w_end + 1):
                b = mid + 1
                if b > i or b - 2 < 0:
                    continue
                ab = self._atr(b) or a
                gap = (l[b] - h[b - 2]) if d > 0 else (l[b - 2] - h[b])
                if gap >= self.p["fvg_min_atr"] * ab and gap > 0:
                    disp = "fvg"
                    break
        brk = {"i": i, "kind": ev["kind"], "scope": ev["scope"], "level": ev["level"], "pivot_j": j}
        # one zone per candle: a swing and an internal break can point at the same OB candle; keep the first
        # zone and promote it to "swing"
        for idx in self._open_obs:
            z = self.obs[idx]
            if z["dir"] == d and z["k"] == k_ob and z["m"] == m and z["end_i"] is None:
                if ev["scope"] == "swing":
                    z["scope"] = "swing"
                z["breaks"].append(brk)
                ev["ob"] = idx
                return
        ob = {"dir": d, "scope": ev["scope"], "top": top, "bottom": bottom, "k": k_ob, "m": m, "ci": i,
              "break_kind": ev["kind"], "displacement": disp, "fit": fit, "status": "fresh", "touch_i": None,
              "break_i": None, "breaker_end_i": None, "end_i": None, "height_atr": (top - bottom) / a,
              "breaks": [brk]}
        self.obs.append(ob)
        self._open_obs.append(len(self.obs) - 1)
        ev["ob"] = len(self.obs) - 1
        if disp is not None:
            self._emit({"type": "ob_new", "dir": d, "scope": ev["scope"], "i": i, "ob": len(self.obs) - 1})

    # -------------------------------------------------------------- 4. fair value gaps
    def _fvg(self, i):
        if i < 2:
            return
        a = self._atr(i)
        if a is None:
            return
        if self.p["same_session"] and not (self.sess[i] == self.sess[i - 1] == self.sess[i - 2]):
            return
        h, l, c = self.h, self.l, self.c
        mn = self.p["fvg_min_atr"] * a
        if l[i] > h[i - 2] and c[i - 1] > h[i - 2] and l[i] - h[i - 2] >= mn:
            self._new_fvg(+1, h[i - 2], l[i], i)
        if h[i] < l[i - 2] and c[i - 1] < l[i - 2] and l[i - 2] - h[i] >= mn:
            self._new_fvg(-1, h[i], l[i - 2], i)

    def _new_fvg(self, d, bottom, top, i):
        f = {"dir": d, "top": top, "bottom": bottom, "k": i - 1, "ci": i, "status": "open", "fill": 0.0,
             "touch_i": None, "fill_i": None, "invert_i": None, "inverse_end_i": None, "end_i": None,
             "size_atr": (top - bottom) / self._atr(i)}
        self.fvgs.append(f)
        self._live_fvgs.append(len(self.fvgs) - 1)
        self._emit({"type": "fvg_new", "dir": d, "i": i, "fvg": len(self.fvgs) - 1})

    # -------------------------------------------------------------- zone lifecycle (bars after creation)
    def _update_zones(self, i):
        h, l, c = self.h[i], self.l[i], self.c[i]
        age_max = self.p["max_age"]
        for idx in self._open_obs:
            z = self.obs[idx]
            if z["end_i"] is not None or z["ci"] >= i or z["displacement"] is None:
                continue
            if i - z["ci"] > age_max:
                z["end_i"] = i
                z["status"] = "expired" if z["status"] != "breaker" else z["status"]
                continue
            d = z["dir"]
            if z["status"] in ("fresh", "mitigated"):
                touched = (l <= z["top"]) if d > 0 else (h >= z["bottom"])
                if z["status"] == "fresh" and touched:
                    z["status"] = "mitigated"
                    z["touch_i"] = i
                    held = (c >= z["bottom"]) if d > 0 else (c <= z["top"])
                    self._emit({"type": "ob_touch", "dir": d, "scope": z["scope"], "i": i, "ob": idx,
                                "held": held})
                if (d > 0 and c < z["bottom"]) or (d < 0 and c > z["top"]):
                    z["status"] = "breaker"          # invalidated: the zone flips polarity
                    z["break_i"] = i
                    self._emit({"type": "ob_break", "dir": d, "scope": z["scope"], "i": i, "ob": idx})
            elif z["status"] == "breaker":
                # a broken bullish OB is a bearish breaker (resistance) until a close back above its top
                if (d > 0 and c > z["top"]) or (d < 0 and c < z["bottom"]):
                    z["status"] = "breaker_failed"
                    z["breaker_end_i"] = i
                    z["end_i"] = i
        self._open_obs = [k for k in self._open_obs if self.obs[k]["end_i"] is None]
        for idx in self._live_fvgs:
            f = self.fvgs[idx]
            if f["end_i"] is not None or f["ci"] >= i:
                continue
            if i - f["ci"] > age_max:
                f["end_i"] = i
                f["status"] = "expired" if f["status"] in ("open", "partial") else f["status"]
                continue
            d = f["dir"]
            size = f["top"] - f["bottom"]
            if f["status"] in ("open", "partial"):
                pen = (f["top"] - l) if d > 0 else (h - f["bottom"])
                if pen >= 0:
                    if f["touch_i"] is None:
                        f["touch_i"] = i
                        self._emit({"type": "fvg_touch", "dir": d, "i": i, "fvg": idx})
                    f["fill"] = max(f["fill"], min(1.0, pen / size))
                    f["status"] = "partial"
                    if f["fill"] >= 1.0:
                        f["status"] = "filled"
                        f["fill_i"] = i
                if (d > 0 and c < f["bottom"]) or (d < 0 and c > f["top"]):
                    f["status"] = "inverse"          # closed through: an inverse FVG of the other side
                    f["invert_i"] = i
                    f["fill"] = 1.0
                    if f["fill_i"] is None:
                        f["fill_i"] = i
                    self._emit({"type": "fvg_invert", "dir": d, "i": i, "fvg": idx})
            elif f["status"] == "filled":
                if (d > 0 and c < f["bottom"]) or (d < 0 and c > f["top"]):
                    f["status"] = "inverse"
                    f["invert_i"] = i
                    self._emit({"type": "fvg_invert", "dir": d, "i": i, "fvg": idx})
                elif i - f["fill_i"] > 0:
                    f["end_i"] = i                   # filled and not inverted: done
            elif f["status"] == "inverse":
                if (d > 0 and c > f["top"]) or (d < 0 and c < f["bottom"]):
                    f["status"] = "inverse_failed"
                    f["inverse_end_i"] = i
                    f["end_i"] = i
        self._live_fvgs = [k for k in self._live_fvgs if self.fvgs[k]["end_i"] is None]

    # -------------------------------------------------------------- 5. liquidity
    def _new_pool(self, piv, i):
        """Every internal pivot is a pool: highs = buy-side liquidity (BSL), lows = sell-side (SSL)."""
        a = self._atr(i)
        side = "bsl" if piv["kind"] == "high" else "ssl"
        if a is not None:
            tol = self.p["eq_tol_atr"] * a
            # equal highs / lows: an active pool of the same side within tol and eq_max_bars, not traded
            # through in between (an active pool by definition has not been traded through)
            for k in reversed(self._live_pools):
                q = self.pools[k]
                if q["side"] != side or q["status"] != "active":
                    continue
                if piv["j"] - q["j_last"] > self.p["eq_max_bars"]:
                    continue
                if abs(q["level"] - piv["level"]) <= tol:
                    q["count"] += 1
                    q["levels"].append(piv["level"])
                    q["level"] = max(q["level"], piv["level"]) if side == "bsl" else min(q["level"], piv["level"])
                    q["j_last"] = piv["j"]
                    q["kind"] = "equal"
                    q["eq_ci"] = i
                    self._emit({"type": "eq", "side": side, "i": i, "pool": q["idx"], "count": q["count"]})
                    return
        q = {"side": side, "level": piv["level"], "levels": [piv["level"]], "j": piv["j"], "j_last": piv["j"],
             "ci": i, "count": 1, "kind": "internal", "swing": False, "status": "active", "end_i": None,
             "eq_ci": None, "idx": len(self.pools)}
        self.pools.append(q)
        self._live_pools.append(q["idx"])

    def _mark_swing_pool(self, piv):
        side = "bsl" if piv["kind"] == "high" else "ssl"
        for k in reversed(self._live_pools):
            q = self.pools[k]
            if q["status"] == "active" and q["side"] == side and q["j"] <= piv["j"] <= q["j_last"] \
                    and piv["level"] in q["levels"]:
                q["swing"] = True
                return

    def _update_pools(self, i):
        h, l, c = self.h[i], self.l[i], self.c[i]
        swept = {"bsl": [], "ssl": []}
        for idx in self._live_pools:
            q = self.pools[idx]
            if q["status"] != "active" or q["ci"] >= i:
                continue
            if i - q["ci"] > self.p["max_age"]:
                q["status"] = "expired"
                q["end_i"] = i
                continue
            if q["side"] == "bsl" and h > q["level"]:
                q["status"] = "swept" if c <= q["level"] else "taken"
                q["end_i"] = i
                if q["status"] == "swept":
                    swept["bsl"].append(idx)
            elif q["side"] == "ssl" and l < q["level"]:
                q["status"] = "swept" if c >= q["level"] else "taken"
                q["end_i"] = i
                if q["status"] == "swept":
                    swept["ssl"].append(idx)
        self._live_pools = [k for k in self._live_pools if self.pools[k]["status"] == "active"]
        a = self._atr(i)
        for side, idxs in swept.items():
            if not idxs:
                continue
            qs = [self.pools[k] for k in idxs]
            major = any(q["swing"] or q["kind"] == "equal" for q in qs)
            # the most significant pool swept: equal > swing > internal, then the farthest level
            best = max(idxs, key=lambda k: (self.pools[k]["kind"] == "equal", self.pools[k]["swing"],
                                            (self.pools[k]["level"] if side == "bsl" else -self.pools[k]["level"])))
            q = self.pools[best]
            depth = ((h - q["level"]) if side == "bsl" else (q["level"] - l))
            ev = {"type": "sweep", "side": side, "dir": -1 if side == "bsl" else +1, "i": i, "pool": best,
                  "pools": idxs, "major": major, "level": q["level"],
                  "kind": "equal" if q["kind"] == "equal" else ("swing" if q["swing"] else "internal"),
                  "depth_atr": (depth / a) if a else None}
            self._emit(ev)
            self.last_sweep = ev

    # -------------------------------------------------------------- 6. dealing range (swing structure)
    def _range_update(self, i, swing_breaks):
        for ev in swing_breaks:
            if ev.get("ob") is None:
                # no OB (warm-up): origin = extreme between the pivot and the break
                lo, hi = ev["pivot_j"] + 1, i - 1
                if hi < lo:
                    lo = hi = i
                if ev["dir"] > 0:
                    m = min(range(lo, hi + 1), key=lambda k: (self.l[k], -k))
                else:
                    m = max(range(lo, hi + 1), key=lambda k: (self.h[k], k))
            else:
                m = self.obs[ev["ob"]]["m"]
            if ev["dir"] > 0:
                self.range = {"dir": +1, "low": self.l[m], "low_j": m, "high": max(self.h[m:i + 1]),
                              "high_j": max(range(m, i + 1), key=lambda k: (self.h[k], k)), "from_i": i,
                              "kind": ev["kind"]}
            else:
                self.range = {"dir": -1, "high": self.h[m], "high_j": m, "low": min(self.l[m:i + 1]),
                              "low_j": min(range(m, i + 1), key=lambda k: (self.l[k], -k)), "from_i": i,
                              "kind": ev["kind"]}
        r = self.range
        if r is None or r["from_i"] == i:
            return
        # trailing extreme: the weak side extends with new highs (bullish) / new lows (bearish)
        if r["dir"] > 0 and self.h[i] > r["high"]:
            r["high"], r["high_j"] = self.h[i], i
        if r["dir"] < 0 and self.l[i] < r["low"]:
            r["low"], r["low_j"] = self.l[i], i

    # -------------------------------------------------------------- inducement
    def _inducement(self, i, swing_breaks):
        if swing_breaks:
            ev = swing_breaks[-1]
            self.idm = {"dir": ev["dir"], "after_i": i, "level": None, "j": None, "ci": None, "taken_i": None}
            return
        z = self.idm
        if z is None:
            return
        if z["level"] is None:
            piv = self.internal.low if z["dir"] > 0 else self.internal.high
            if piv is not None and piv["ci"] > z["after_i"] and piv["ci"] <= i:
                z["level"], z["j"], z["ci"] = piv["level"], piv["j"], piv["ci"]
        elif z["taken_i"] is None and z["ci"] < i:
            if (z["dir"] > 0 and self.l[i] < z["level"]) or (z["dir"] < 0 and self.h[i] > z["level"]):
                z["taken_i"] = i
                self._emit({"type": "idm_taken", "dir": z["dir"], "i": i, "level": z["level"]})

    # -------------------------------------------------------------- range position (shared)
    def range_position(self, c=None):
        """(position, zone) of a price (default the last close) in the dealing range; (None, None) without one."""
        r = self.range
        if r is None or self.i < 0:
            return None, None
        c = self.c[self.i] if c is None else c
        span = r["high"] - r["low"]
        if span <= 0:
            return None, None
        pos = (c - r["low"]) / span
        zone = "equilibrium" if abs(pos - 0.5) <= EQ_BAND else ("premium" if pos > 0.5 else "discount")
        if pos < 0 or pos > 1:
            zone = "below range" if pos < 0 else "above range"
        return pos, zone

    # -------------------------------------------------------------- 8. compact state
    def state(self, max_list=3):
        """The SMC state at the last processed bar (self.i), spec §8.2. Distances are in ATR(14) units of
        that bar (signed: level minus close). JSON-ready."""
        i = self.i
        if i < 0:
            return None
        c = self.c[i]
        a = self._atr(i)
        iv = self.interval
        T = lambda k: _fmt_time(self.t[k], iv) if k is not None else None   # noqa: E731

        def brk(scope):
            for ev in reversed(self.events):
                if ev["type"] == "break" and ev["scope"] == scope and not ev.get("dup_of_swing"):
                    return {"kind": ev["kind"], "dir": ev["dir"], "level": ev["level"], "time": T(ev["i"]),
                            "pivot_time": T(ev["pivot_j"]), "bars_ago": i - ev["i"], "scope": scope}
            return None

        def dist(level):
            return round((level - c) / a, 2) if a else None

        def zone_view(z, kind):
            out = {"kind": kind, "dir": z["dir"], "top": z["top"], "bottom": z["bottom"],
                   "from_time": T(z["k"]), "created_time": T(z["ci"]), "status": z["status"]}
            if "scope" in z:
                out["scope"] = z["scope"]
            if kind == "fvg":
                out["fill"] = round(z["fill"], 2)
            out["dist_atr"] = dist(z["top"] if z["dir"] > 0 else z["bottom"])
            out["inside"] = z["bottom"] <= c <= z["top"]
            return out

        live_ob = [self.obs[k] for k in self._open_obs if self.obs[k]["displacement"] is not None]
        bull_ob = sorted([z for z in live_ob if z["dir"] > 0 and z["status"] in ("fresh", "mitigated")
                          and z["bottom"] <= c], key=lambda z: c - z["top"])
        bear_ob = sorted([z for z in live_ob if z["dir"] < 0 and z["status"] in ("fresh", "mitigated")
                          and z["top"] >= c], key=lambda z: z["bottom"] - c)
        # breakers: a broken bullish OB is resistance above price; a broken bearish OB is support below
        res_brk = [z for z in live_ob if z["dir"] > 0 and z["status"] == "breaker" and z["top"] >= c]
        sup_brk = [z for z in live_ob if z["dir"] < 0 and z["status"] == "breaker" and z["bottom"] <= c]
        live_fvg = [self.fvgs[k] for k in self._live_fvgs]
        bull_fvg = sorted([f for f in live_fvg if f["dir"] > 0 and f["status"] in ("open", "partial")
                           and f["bottom"] <= c], key=lambda f: c - f["top"])
        bear_fvg = sorted([f for f in live_fvg if f["dir"] < 0 and f["status"] in ("open", "partial")
                           and f["top"] >= c], key=lambda f: f["bottom"] - c)
        pools = [self.pools[k] for k in self._live_pools]
        bsl = sorted([q for q in pools if q["side"] == "bsl" and q["level"] >= c], key=lambda q: q["level"])
        ssl = sorted([q for q in pools if q["side"] == "ssl" and q["level"] <= c], key=lambda q: -q["level"])

        def pool_view(q):
            kind = "equal" if q["count"] >= 2 else ("swing" if q["swing"] else "internal")
            return {"side": q["side"], "level": q["level"], "kind": kind, "count": q["count"],
                    "from_time": T(q["j"]), "last_time": T(q["j_last"]), "dist_atr": dist(q["level"])}

        rng = None
        if self.range is not None:
            r = self.range
            span = r["high"] - r["low"]
            pos, zone = self.range_position(c)
            if r["dir"] > 0:
                ote = (r["high"] - OTE[1] * span, r["high"] - OTE[0] * span)
            else:
                ote = (r["low"] + OTE[0] * span, r["low"] + OTE[1] * span)
            rng = {"dir": r["dir"], "low": r["low"], "high": r["high"], "low_time": T(r["low_j"]),
                   "high_time": T(r["high_j"]), "equilibrium": (r["low"] + r["high"]) / 2,
                   "position": round(pos, 3) if pos is not None else None, "zone": zone,
                   "ote": [round(ote[0], 2), round(ote[1], 2)],
                   "in_ote": pos is not None and ote[0] <= c <= ote[1]}
        sw = self.last_sweep
        sweep = None
        if sw is not None and i - sw["i"] <= self.p["sweep_recent"]:
            sweep = {"side": sw["side"], "level": sw["level"], "time": T(sw["i"]), "bars_ago": i - sw["i"],
                     "major": sw["major"], "depth_atr": round(sw["depth_atr"], 2) if sw["depth_atr"] else None}
        idm = None
        if self.idm is not None and self.idm["level"] is not None:
            idm = {"dir": self.idm["dir"], "level": self.idm["level"], "time": T(self.idm["j"]),
                   "taken": self.idm["taken_i"] is not None,
                   "taken_time": T(self.idm["taken_i"]) if self.idm["taken_i"] is not None else None}
        st = {
            "interval": iv, "as_of": T(i), "close": c, "atr": round(a, 2) if a else None,
            "bias": self.swing.trend, "internal_trend": self.internal.trend,
            "last_swing_break": brk("swing"), "last_internal_break": brk("internal"),
            "swing_high": self._piv_view(self.swing.high, T), "swing_low": self._piv_view(self.swing.low, T),
            "dealing_range": rng,
            "bull_ob": [zone_view(z, "ob") for z in bull_ob[:max_list]],
            "bear_ob": [zone_view(z, "ob") for z in bear_ob[:max_list]],
            "breaker_above": [zone_view(z, "breaker") for z in sorted(res_brk, key=lambda z: z["bottom"])[:1]],
            "breaker_below": [zone_view(z, "breaker") for z in sorted(sup_brk, key=lambda z: -z["top"])[:1]],
            "bull_fvg": [zone_view(f, "fvg") for f in bull_fvg[:max_list]],
            "bear_fvg": [zone_view(f, "fvg") for f in bear_fvg[:max_list]],
            "bsl": [pool_view(q) for q in bsl[:max_list]],
            "ssl": [pool_view(q) for q in ssl[:max_list]],
            "recent_sweep": sweep, "inducement": idm,
        }
        st["features"] = features(st)
        return st

    @staticmethod
    def _piv_view(piv, T):
        if piv is None:
            return None
        return {"level": piv["level"], "time": T(piv["j"]), "confirmed_time": T(piv["ci"]),
                "label": piv["label"], "broken": piv["broken"]}


# ------------------------------------------------------------------ features and bias

def features(st, eng=None):
    """The 22 numeric features of a state (spec §8.3). None = not available. Descriptive only: none of them
    may enter a probability unless it passes the walk-forward test of spec §10.5 (none does today)."""
    def first(lst, key, default=None):
        return lst[0][key] if lst else default
    lb = st["last_swing_break"]
    li = st["last_internal_break"]
    rng = st["dealing_range"] or {}
    sw = st["recent_sweep"]
    cap = 10.0

    def capd(x):
        return None if x is None else max(-cap, min(cap, x))
    return {
        "smc_bias": st["bias"],
        "smc_internal_trend": st["internal_trend"],
        "smc_swing_break_dir": lb["dir"] if lb else 0,
        "smc_swing_break_is_choch": 1 if (lb and lb["kind"] == "CHoCH") else 0,
        "smc_bars_since_swing_break": lb["bars_ago"] if lb else None,
        "smc_internal_break_dir": li["dir"] if li else 0,
        "smc_internal_break_is_choch": 1 if (li and li["kind"] == "CHoCH") else 0,
        "smc_bars_since_internal_break": li["bars_ago"] if li else None,
        "smc_range_position": rng.get("position"),
        "smc_in_discount": 1 if rng.get("zone") in ("discount", "below range") else 0,
        "smc_in_ote": 1 if rng.get("in_ote") else 0,
        "smc_dist_bull_ob_atr": capd(-first(st["bull_ob"], "dist_atr")) if st["bull_ob"] and
        first(st["bull_ob"], "dist_atr") is not None else None,
        "smc_in_bull_ob": 1 if (st["bull_ob"] and st["bull_ob"][0]["inside"]) else 0,
        "smc_dist_bear_ob_atr": capd(first(st["bear_ob"], "dist_atr")) if st["bear_ob"] else None,
        "smc_dist_bull_fvg_atr": capd(-first(st["bull_fvg"], "dist_atr")) if st["bull_fvg"] and
        first(st["bull_fvg"], "dist_atr") is not None else None,
        "smc_dist_bear_fvg_atr": capd(first(st["bear_fvg"], "dist_atr")) if st["bear_fvg"] else None,
        "smc_dist_bsl_atr": capd(first(st["bsl"], "dist_atr")) if st["bsl"] else None,
        "smc_dist_ssl_atr": capd(-first(st["ssl"], "dist_atr")) if st["ssl"] and
        first(st["ssl"], "dist_atr") is not None else None,
        "smc_bsl_is_equal": 1 if (st["bsl"] and st["bsl"][0]["kind"] == "equal") else 0,
        "smc_ssl_swept_recent": 1 if (sw and sw["side"] == "ssl") else 0,
        "smc_bsl_swept_recent": 1 if (sw and sw["side"] == "bsl") else 0,
        "smc_inducement_taken": 1 if (st["inducement"] and st["inducement"]["taken"]) else 0,
    }


def state_features(state):
    """The 22 features (FEATURE_KEYS) of one timeframe's state (spec §8.3); {} for a missing state."""
    if not state:
        return {}
    return features(state)


def combine_bias(states, weights=None):
    """Multi-timeframe bias from {interval: state}: score = 0.5 x 1d + 0.3 x 60m + 0.2 x 15m (each -1/0/+1,
    re-weighted over the timeframes present). The daily sign leads (spec §8.1)."""
    weights = weights or MTF_WEIGHTS
    score, wsum, parts = 0.0, 0.0, {}
    for iv, w in weights.items():
        s = states.get(iv)
        if not s:
            continue
        b = s["bias"]
        parts[iv] = b
        score += w * b
        wsum += w
    score = score / wsum if wsum else 0.0
    vals = list(parts.values())
    aligned = bool(vals) and all(v == vals[0] and v != 0 for v in vals) and len(vals) == len(weights)
    if aligned:
        label = "bullish, all timeframes agree" if vals[0] > 0 else "bearish, all timeframes agree"
    elif parts.get("1d", 0) > 0:
        label = "bullish daily, lower timeframes pulling back" if score < 0.5 else "bullish"
    elif parts.get("1d", 0) < 0:
        label = "bearish daily, lower timeframes bouncing" if score > -0.5 else "bearish"
    else:
        label = "no clear daily structure"
    return {"score": round(score, 2), "label": label, "aligned": aligned, "parts": parts}


def _sign(x, eps=1e-9):
    return 1 if x > eps else (-1 if x < -eps else 0)


# ------------------------------------------------------------------ plain language

def _tf_name(iv):
    return {"1d": "Daily", "60m": "60-minute", "15m": "15-minute"}.get(iv, iv)


def _pool_txt(q):
    if q is None:
        return None
    what = {"equal": "equal %s" % ("highs" if q["side"] == "bsl" else "lows"),
            "swing": "swing %s" % ("high" if q["side"] == "bsl" else "low")}.get(q["kind"])
    return ("%s %s" % (what, _inr(q["level"]))) if what else _inr(q["level"])


def describe(state, *, evidence=True):
    """The plain-language line of spec §8.2 for one timeframe's state (rupees, UI dates), ending with
    EVIDENCE_NOTE unless evidence=False."""
    if not state:
        return EVIDENCE_NOTE if evidence else ""
    iv = state.get("interval", "1d")
    parts = []
    lb = state.get("last_swing_break")
    b = state.get("bias", 0)
    if lb and b:
        parts.append("%s structure %s since %s (%s %s %s)." % (
            _tf_name(iv), _word(b), _day_txt(lb["time"]), lb["kind"], "above" if lb["dir"] > 0 else "below",
            _inr(lb["level"])))
    else:
        parts.append("%s structure has no swing break yet (neutral)." % _tf_name(iv))
    r = state.get("dealing_range")
    c = state.get("close")
    if r and r.get("zone"):
        z = r["zone"]
        where = ("the %s half of" % z) if z in ("premium", "discount") else (
            "the equilibrium of" if z == "equilibrium" else ("below" if z == "below range" else "above"))
        parts.append("%s is in %s the %s - %s range." % (_inr(c), where, _inr(r["low"]), _inr(r["high"])))
    ob = (state.get("bull_ob") or [None])[0]
    if ob:
        d = ob.get("dist_atr")
        how = "price is inside it" if ob.get("inside") else ("%.1f ATR below" % abs(d) if d is not None else "below")
        parts.append("Nearest bullish order block %s - %s (%s)." % (_inr(ob["bottom"]), _inr(ob["top"]), how))
    below = _pool_txt((state.get("ssl") or [None])[0])
    above = _pool_txt((state.get("bsl") or [None])[0])
    if below or above:
        bits = []
        if below:
            bits.append("Liquidity below: %s." % below)
        if above:
            bits.append("Above: %s." % above)
        parts.append(" ".join(bits))
    sw = state.get("recent_sweep")
    if sw:
        parts.append("%s %s swept %s." % ("Buy-side" if sw["side"] == "bsl" else "Sell-side", _inr(sw["level"]),
                                          _day_txt(sw["time"])))
    if evidence:
        parts.append(EVIDENCE_NOTE)
    return " ".join(parts)


def _structure_txt(state):
    if not state:
        return "not available"
    b, it = state.get("bias", 0), state.get("internal_trend", 0)
    lb = state.get("last_swing_break")
    txt = _word(b)
    if lb:
        txt += " (swing %s %s %s %s)" % (lb["kind"], "up" if lb["dir"] > 0 else "down", _day_txt(lb["time"]),
                                         _inr(lb["level"]))
    txt += "; internal %s" % _word(it)
    return txt


def _event_view(brk, iv=None):
    if not brk:
        return None
    return {"type": brk["kind"], "dir": "up" if brk["dir"] > 0 else "down", "scope": brk.get("scope"),
            "time": brk["time"], "level": brk["level"], "bars_ago": brk.get("bars_ago"),
            "timeframe": iv}


def _last_event(state):
    """The most recent structure break of either scope (swing wins a tie)."""
    if not state:
        return None
    cands = [x for x in (state.get("last_swing_break"), state.get("last_internal_break")) if x]
    if not cands:
        return None
    best = min(cands, key=lambda x: (x["bars_ago"], 0 if x.get("scope") == "swing" else 1))
    return _event_view(best, state.get("interval"))


# ------------------------------------------------------------------ chart objects

def _draw_dict(eng, first, iv):
    """Every chart object that touches bars first..eng.i (spec §9.2 selection), with bar indices kept as
    `_from_i` / `_to_i` / `_i` for later clipping. Times in the chart's format (lwc_time)."""
    i = eng.i
    c = eng.c[i]
    per_side = 3
    T = lambda k: lwc_time(eng.t[k], iv) if k is not None else None   # noqa: E731
    out = {"zones": [], "lines": [], "liquidity": [], "markers": [], "pivots": [], "range": None}
    cand = []
    for k in eng._open_obs:
        z = eng.obs[k]
        if not z["displacement"]:
            continue
        if z["status"] in ("fresh", "mitigated"):
            kind, colour = "ob", ("up" if z["dir"] > 0 else "down")
        elif z["status"] == "breaker":
            kind, colour = "breaker", ("down" if z["dir"] > 0 else "up")   # polarity flipped
        else:
            continue
        cand.append((kind, colour, z))
    for k in eng._live_fvgs:
        f = eng.fvgs[k]
        if f["status"] in ("open", "partial"):
            kind, colour = "fvg", ("up" if f["dir"] > 0 else "down")
        elif f["status"] == "inverse":
            kind, colour = "ifvg", ("down" if f["dir"] > 0 else "up")
        else:
            continue
        cand.append((kind, colour, f))
    above = sorted([x for x in cand if x[2]["bottom"] > c], key=lambda x: x[2]["bottom"])
    below = sorted([x for x in cand if x[2]["top"] < c], key=lambda x: -x[2]["top"])
    inside = [x for x in cand if x[2]["bottom"] <= c <= x[2]["top"]]
    names = {"ob": "OB", "breaker": "Breaker", "fvg": "FVG", "ifvg": "IFVG"}
    for rank, (kind, colour, z) in enumerate(inside + above[:per_side] + below[:per_side]):
        top, bottom = z["top"], z["bottom"]
        if kind == "fvg" and z["fill"] > 0:   # draw only the unfilled part of a partly filled gap
            if z["dir"] > 0:
                top = z["top"] - z["fill"] * (z["top"] - z["bottom"])
            else:
                bottom = z["bottom"] + z["fill"] * (z["top"] - z["bottom"])
        out["zones"].append({"type": "zone", "kind": kind, "dir": z["dir"], "scope": z.get("scope"),
                             "colour": colour, "label": names[kind], "top": round(top, 2), "bottom": round(bottom, 2),
                             "mid": round((z["top"] + z["bottom"]) / 2, 2), "from": T(max(z["k"], first)),
                             "created": T(z["ci"]), "to": None, "status": z["status"],
                             "_from_i": z["k"], "_to_i": None, "_rank": rank})
    for ev in eng.events:
        if ev["i"] < first:
            continue
        if ev["type"] == "break" and not ev.get("dup_of_swing"):
            out["lines"].append({"type": "line", "kind": ev["kind"], "scope": ev["scope"], "dir": ev["dir"],
                                 "colour": "up" if ev["dir"] > 0 else "down", "label": ev["kind"],
                                 "level": ev["level"], "from": T(max(ev["pivot_j"], first)), "to": T(ev["i"]),
                                 "_from_i": ev["pivot_j"], "_to_i": ev["i"]})
        if ev["type"] == "sweep":
            ssl = ev["side"] == "ssl"
            out["markers"].append({"type": "marker", "time": T(ev["i"]), "side": ev["side"], "major": ev["major"],
                                   "level": ev["level"], "text": ("SSL swept" if ssl else "BSL swept"),
                                   "position": "belowBar" if ssl else "aboveBar",
                                   "shape": "arrowUp" if ssl else "arrowDown", "_i": ev["i"]})
    act = [eng.pools[k] for k in eng._live_pools]
    bsl = sorted([q for q in act if q["side"] == "bsl" and q["level"] >= c], key=lambda q: q["level"])[:per_side]
    ssl = sorted([q for q in act if q["side"] == "ssl" and q["level"] <= c], key=lambda q: -q["level"])[:per_side]
    gone = [q for q in eng.pools if q["status"] in ("swept", "taken") and q["end_i"] is not None
            and q["end_i"] >= first and (q["count"] >= 2 or q["swing"])]
    for q in bsl + ssl + gone:
        eq = q["count"] >= 2
        label = ("EQH" if q["side"] == "bsl" else "EQL") if eq else ("BSL" if q["side"] == "bsl" else "SSL")
        out["liquidity"].append({"type": "liquidity", "side": q["side"], "level": q["level"], "label": label,
                                 "kind": "equal" if eq else ("swing" if q["swing"] else "internal"),
                                 "from": T(max(q["j"], first)),
                                 "to": T(q["end_i"]) if q["end_i"] is not None else None, "status": q["status"],
                                 "_from_i": q["j"], "_to_i": q["end_i"]})
    for pv in eng.swing.pivots:
        if pv["j"] >= first and pv["label"]:
            out["pivots"].append({"type": "pivot", "time": T(pv["j"]), "price": pv["level"], "label": pv["label"],
                                  "kind": pv["kind"], "confirmed": T(pv["ci"]), "_i": pv["j"]})
    if eng.range is not None:
        r = eng.range
        span = r["high"] - r["low"]
        if r["dir"] > 0:
            ote = [round(r["high"] - OTE[1] * span, 2), round(r["high"] - OTE[0] * span, 2)]
            start = r["low_j"]
        else:
            ote = None                          # long-only tool: OTE is shown for a bullish range only
            start = r["high_j"]
        out["range"] = {"type": "range", "dir": r["dir"], "low": r["low"], "high": r["high"],
                        "equilibrium": round((r["low"] + r["high"]) / 2, 2), "ote": ote,
                        "from": T(max(start, first)), "_from_i": start}
    return out


def _clean(item):
    return {k: v for k, v in item.items() if not k.startswith("_")}


def drawables(result, *, max_items=40, bars=None, first_time=None):
    """The chart overlay for one timeframe (spec §9, Appendix A) as a flat list, at most `max_items` items:

      {"type": "range", "dir", "low", "high", "equilibrium", "ote" ([lo, hi] for a bullish range, else None), "from"}
      {"type": "zone", "kind": "ob"|"breaker"|"fvg"|"ifvg", "dir", "scope", "colour": "up"|"down", "label",
       "top", "bottom", "mid", "from", "created", "to": None, "status"}          boxes (to None = right edge)
      {"type": "line", "kind": "BOS"|"CHoCH", "scope", "dir", "colour", "label", "level", "from", "to"}
      {"type": "liquidity", "side": "bsl"|"ssl", "level", "label": "BSL"|"SSL"|"EQH"|"EQL", "kind", "from",
       "to" (None while active), "status"}                                         dashed lines, neutral colour
      {"type": "pivot", "time", "price", "label": "HH"|"HL"|"LH"|"LL", "kind", "confirmed"}
      {"type": "marker", "time", "side", "major", "level", "text", "position", "shape"}   sorted by time

    Times are the chart's (lwc_time: daily "YYYY-MM-DD", intraday epoch + 19800). Everything is clipped to
    the bars the chart loads: the last `bars` bars of the analysed series (default 130 daily, 150 intraday)
    or, with `first_time` (a chart time), the bars from that time on; a `from` before the first bar is moved
    to it and objects that ended before it are left out. Selection (spec §9.2): zones containing the close
    plus the nearest 3 above and 3 below, BOS/CHoCH lines and sweep markers in the window, the nearest 3
    active pools per side plus equal / swing pools swept or taken in the window. Priority when capping:
    range, zones, lines (newest first), liquidity, markers (newest first), pivots."""
    if not result or not result.get("available"):
        return []
    times = result.get("times") or []
    draw = result.get("draw") or {}
    if not times:
        return []
    n = len(times)
    off = int(result.get("times_offset") or 0)     # bar index of times[0] in the analysed series
    if first_time is not None:
        k = 0
        while k < n and times[k] < first_time:
            k += 1
        if k >= n:
            return []
        first = off + k
    else:
        nb = int(bars or DRAW_BARS.get(result.get("interval"), 130))
        first = off + max(0, n - nb)
    t_first = times[first - off]
    max_items = max(0, int(max_items))

    def clip(x):
        y = dict(x)
        if "_from_i" in y and y["_from_i"] is not None and y["_from_i"] < first:
            y["from"] = t_first
        return _clean(y)

    groups = []
    rng = draw.get("range")
    if rng:
        groups.append([clip(rng)])
    zones = sorted(draw.get("zones") or [], key=lambda z: z.get("_rank", 0))
    groups.append([clip(z) for z in zones])
    lines = [x for x in (draw.get("lines") or []) if x["_to_i"] >= first]
    lines.sort(key=lambda x: -x["_to_i"])
    groups.append([clip(x) for x in lines])
    liq = [x for x in (draw.get("liquidity") or []) if x["_to_i"] is None or x["_to_i"] >= first]
    groups.append([clip(x) for x in liq])
    marks = [x for x in (draw.get("markers") or []) if x["_i"] >= first]
    marks.sort(key=lambda x: -x["_i"])
    groups.append([clip(x) for x in marks])
    piv = [x for x in (draw.get("pivots") or []) if x["_i"] >= first]
    piv.sort(key=lambda x: -x["_i"])
    groups.append([clip(x) for x in piv])
    out = []
    for g in groups:
        for x in g:
            if len(out) >= max_items:
                break
            out.append(x)
    # markers sorted by time, as series.setMarkers requires; everything else keeps its priority order
    mk = sorted([x for x in out if x["type"] == "marker"], key=lambda x: x["time"])
    rest = [x for x in out if x["type"] != "marker"]
    return rest + mk


# ------------------------------------------------------------------ one timeframe

def _event_json(ev, eng, iv, off):
    T = lambda k: _fmt_time(eng.t[k], iv) if k is not None else None   # noqa: E731
    out = {"type": ev["type"], "time": T(ev["i"]), "i": ev["i"] + off}
    for k in ("kind", "dir", "scope", "level", "side", "major", "held", "count", "first"):
        if k in ev:
            out[k] = ev[k]
    if "pivot_j" in ev:
        out["pivot_time"] = T(ev["pivot_j"])
    if ev.get("depth_atr") is not None:
        out["depth_atr"] = round(ev["depth_atr"], 2)
    if ev["type"] in ("ob_new", "ob_touch", "ob_break") or (ev["type"] == "break" and ev.get("ob") is not None):
        z = eng.obs[ev["ob"]]
        out["zone"] = {"top": z["top"], "bottom": z["bottom"], "from_time": T(z["k"]),
                       "displacement": z["displacement"]}
    if ev["type"] in ("fvg_new", "fvg_touch", "fvg_invert"):
        f = eng.fvgs[ev["fvg"]]
        out["zone"] = {"top": f["top"], "bottom": f["bottom"], "from_time": T(f["k"])}
    return out


def analyze_series(series, timeframe=None, *, params=None, keep_bars=KEEP_BARS, events=60):
    """SMC for one timeframe of one Series (spec §8.2). JSON-ready:

      {"available": bool, "reason": str|None, "symbol", "interval", "as_of", "bars" (bars the engine read),
       "start_index" (first bar used; > 0 after an unadjusted restart), "params", "notes": [...],
       "state": the spec §8.2 state with "features", "structure": "bullish (...); internal ...",
       "last_event": {"type": "CHoCH"|"BOS", "dir": "up"|"down", "scope", "time", "level", "bars_ago"},
       "events": the last `events` events (breaks, sweeps, OB/FVG touches ...), "summary": describe(state),
       "evidence_note", "times" / "times_offset" / "draw" (what drawables() reads)}

    `timeframe` defaults to the series' own interval. A coarser timeframe than the series (e.g. "15m" for
    5-minute bars, "60m" for 15-minute bars) is built with nsetrader.data.resample (buckets from 09:15); a finer
    one is refused. The forming last bar (last_bar_complete False) is dropped. A timeframe with fewer than
    MIN_BARS bars is "available": false with the reason."""
    iv = timeframe or getattr(series, "interval", "1d")
    sym = getattr(series, "symbol", None)
    notes = []
    if iv not in PARAMS:
        notes.append("SMC parameters are calibrated for 1d, 60m and 15m; %s bars use the %s set" % (
            iv, _PARAM_FALLBACK.get(iv, "1d")))
    base = {"available": False, "reason": None, "symbol": sym, "interval": iv, "as_of": None, "bars": 0,
            "start_index": 0, "params": _params_for(iv, params), "notes": notes, "state": None,
            "structure": "not available", "last_event": None, "events": [], "summary": None,
            "evidence_note": EVIDENCE_NOTE, "times": [], "times_offset": 0, "draw": None}
    if series is None:
        base["reason"] = "no %s bars" % iv
        return base
    src = getattr(series, "interval", iv)
    if src != iv:
        from nsetrader import data as _data
        if src not in _data.INTERVALS or iv not in _data.INTERVALS or _data.INTERVALS[iv] < _data.INTERVALS[src] \
                or src == "1d":
            base["reason"] = "%s bars cannot be turned into %s bars" % (src, iv)
            return base
        series = _data.resample(_complete(series), iv, market.now_ist())
        notes.append("%s bars built from %s bars (buckets from 09:15)" % (iv, src))
    s = _complete(series)
    if len(s) < len(series):
        notes.append("the forming %s bar was left out (completed bars only)" % iv)
    start, note = unadjusted_start(s)
    if note:
        notes.append(note)
    if start:
        s = s.slice(start, None)
    base["start_index"] = start
    if len(s) < MIN_BARS:
        base["reason"] = "only %d completed %s bars (needs %d)" % (len(s), iv, MIN_BARS)
        return base
    eng = Engine(s, iv, params).run()
    st = eng.state()
    first = max(0, eng.i - int(keep_bars) + 1)
    evs = [_event_json(e, eng, iv, start) for e in eng.events[-int(events):]] if events else []
    base.update(available=True, as_of=st["as_of"], bars=len(s), state=st, structure=_structure_txt(st),
                last_event=_last_event(st), events=evs, summary=describe(st),
                times=[lwc_time(eng.t[k], iv) for k in range(first, eng.i + 1)], times_offset=first)
    d = _draw_dict(eng, first, iv)
    base["draw"] = d
    return base


def _tf_block(res):
    """One timeframe of the §10.3 smc block."""
    if not res or not res.get("available"):
        return {"available": False, "reason": (res or {}).get("reason") or "no data", "notes": (res or {}).get("notes", [])}
    st = res["state"]
    r = st.get("dealing_range") or {}
    return {"available": True, "as_of": st["as_of"], "close": st["close"], "atr": st["atr"],
            "bias": _word(st["bias"]), "internal_trend": _word(st["internal_trend"]),
            "structure": res["structure"], "last_event": res["last_event"],
            "zones": {"bullish_ob": st["bull_ob"], "bearish_ob": st["bear_ob"], "bullish_fvg": st["bull_fvg"],
                      "bearish_fvg": st["bear_fvg"], "breaker_above": st["breaker_above"],
                      "breaker_below": st["breaker_below"]},
            "liquidity": {"buy_side": st["bsl"], "sell_side": st["ssl"]},
            "premium_discount": {"zone": r.get("zone"), "eq": _r2(r.get("equilibrium")),
                                 "range": [r.get("low"), r.get("high")] if r else None,
                                 "position": r.get("position"), "ote": r.get("ote"), "in_ote": r.get("in_ote"),
                                 "dir": r.get("dir")},
            "recent_sweep": st["recent_sweep"], "inducement": st["inducement"],
            "summary": describe(st, evidence=False), "bars": res["bars"], "notes": res["notes"]}


# ------------------------------------------------------------------ multi-timeframe (fetches data)

class _PinNow:
    def __init__(self, now):
        self.now = now
        self.old = None

    def __enter__(self):
        if self.now is None:
            return self
        _NOW_LOCK.acquire()
        self.old = os.environ.get("NSETRADER_NOW")
        nv = self.now if isinstance(self.now, str) else market.as_ist(self.now).strftime("%Y-%m-%d %H:%M:%S")
        os.environ["NSETRADER_NOW"] = str(nv)
        return self

    def __exit__(self, *exc):
        if self.now is None:
            return False
        if self.old is None:
            os.environ.pop("NSETRADER_NOW", None)
        else:
            os.environ["NSETRADER_NOW"] = self.old
        _NOW_LOCK.release()
        return False


def _tail_days(s, days):
    """The bars of the last `days` calendar days of a series (counted back from its last bar)."""
    if not len(s):
        return s
    cut = s.date(len(s) - 1) - datetime.timedelta(days=int(days))
    k = 0
    while k < len(s) and s.date(k) <= cut:
        k += 1
    return s.slice(k, None)


def multi_timeframe(symbol, *, daily=None, now=None, intraday=None, max_items=40):
    """The §10.3 "smc" block for a .NS symbol: daily (2 years), 60m (built from the 15m bars by
    nsetrader.data.resample, buckets from 09:15) and 15m (the last 60 calendar days) through nsetrader.data.

    `daily` / `intraday` (a 15m or finer Series) skip the download of that timeframe. `now` (datetime or
    "YYYY-MM-DD HH:MM") pins $NSETRADER_NOW for the call. No look-ahead across timeframes (spec §8.1): every
    timeframe uses completed bars only, so at an intraday `now` the daily state is the previous session's.
    Fails soft: a timeframe without data is {"available": false, "reason"}; "available" is true when the
    daily one is. -> {"available", "symbol", "bias": {"combined", "1d", "60m", "15m", "score", "label",
    "aligned"}, "timeframes": {iv: block}, "states": {iv: spec §8.2 state}, "features": {22 daily + "h1_"
    / "m15_" prefixed + "smc_mtf_score"}, "drawables": {iv: [...]}, "summary", "evidence_note", "notes"}"""
    from nsetrader import data as _data
    notes = []
    with _PinNow(now):
        try:
            from nsetrader import symbols as _symbols
            sym = _symbols.normalize(symbol)
        except Exception:
            sym = str(symbol)
        series = {}
        if daily is None:
            try:
                daily = _data.get_series(sym, "1d", MTF_LOOKBACK["1d"])
            except Exception as e:
                notes.append("daily bars: %s" % str(e)[:200])
                daily = None
        series["1d"] = daily
        fine = intraday
        if fine is None:
            try:
                fine = _data.get_series(sym, "15m", MTF_LOOKBACK["15m"])
            except Exception as e:
                notes.append("15-minute bars: %s" % str(e)[:200])
                fine = None
        if fine is not None and len(fine):
            try:
                m15 = fine if fine.interval == "15m" else _data.resample(fine, "15m")
                n60 = None
                try:
                    n60 = market.now_ist()
                except Exception:
                    n60 = None
                h1 = _data.resample(_complete(m15), "60m", n60)
                series["60m"] = h1
                series["15m"] = _tail_days(m15, MTF_15M_DAYS)
            except ValueError as e:
                notes.append("intraday bars: %s" % e)
        results = {}
        for iv in ("1d", "60m", "15m"):
            s = series.get(iv)
            if s is None or not len(s):
                results[iv] = {"available": False, "reason": "no %s bars" % iv, "notes": []}
                continue
            results[iv] = analyze_series(s, iv)
    states = {iv: r["state"] for iv, r in results.items() if r.get("available")}
    cb = combine_bias(states)
    bias = {"combined": _word(_sign(cb["score"])) if states else "neutral", "score": cb["score"], "label": cb["label"],
            "aligned": cb["aligned"]}
    for iv in ("1d", "60m", "15m"):
        bias[iv] = _word(states[iv]["bias"]) if iv in states else None
    feats = dict(state_features(states.get("1d")))
    for iv, pre in (("60m", "h1_"), ("15m", "m15_")):
        for k, v in state_features(states.get(iv)).items():
            feats[pre + k] = v
    feats["smc_mtf_score"] = cb["score"]
    lines = []
    for iv in ("1d", "60m", "15m"):
        if iv in states:
            lines.append(describe(states[iv], evidence=False))
    if states:
        lines.append("Combined: %s." % cb["label"])
    lines.append(EVIDENCE_NOTE)
    for iv, r in results.items():
        for nt in r.get("notes") or []:
            notes.append("%s: %s" % (iv, nt))
    return {"available": bool(results["1d"].get("available")), "symbol": sym,
            "reason": None if results["1d"].get("available") else results["1d"].get("reason"),
            "bias": bias,
            "timeframes": {iv: _tf_block(r) for iv, r in results.items()},
            "states": states, "features": feats,
            "drawables": {iv: drawables(r, max_items=max_items) for iv, r in results.items()},
            "summary": " ".join(lines), "evidence_note": EVIDENCE_NOTE, "notes": notes}


# ------------------------------------------------------------------ the Pick "smc" block (DESIGN §10.7)

def _zone_near(z):
    if not z:
        return None
    out = {"top": z["top"], "bottom": z["bottom"], "dist_atr": z.get("dist_atr"), "status": z.get("status"),
           "from_time": z.get("from_time"), "inside": z.get("inside")}
    if z.get("scope"):
        out["scope"] = z["scope"]
    return out


def _pool_near(q):
    if not q:
        return None
    return {"level": q["level"], "kind": q["kind"], "count": q["count"], "dist_atr": q.get("dist_atr"),
            "from_time": q.get("from_time")}


def pick_block(daily_state, intraday_state=None, *, intraday_interval="15m"):
    """The Pick "smc" block (DESIGN §10.7) from the daily state (swing) or the daily + 15m states (intraday):

      {"bias": "bullish|bearish|neutral", "aligned": bool, "last_event": {...} | None,
       "nearest": {"bullish_ob", "bullish_fvg", "buy_side_liquidity", "sell_side_liquidity"} (None when absent),
       "zone": "discount|premium|equilibrium" | None, "summary": "...", "timeframes": [...], "parts": {...},
       "available": bool, "evidence_note"}

    bias: swing = the daily swing structure; intraday = the sign of 0.5 x daily + 0.2 x 15m (the daily sign
    leads, spec §8.1). aligned: every structure read agrees and is not neutral (swing: daily swing and daily
    internal; intraday: daily and 15m swing). nearest / zone / last_event come from the 15m state for an
    intraday pick (daily for swing); a price outside the dealing range counts as discount (below) / premium
    (above). The summary ends with EVIDENCE_NOTE: SMC never changes a probability."""
    if not daily_state and not intraday_state:
        return {"available": False, "bias": "neutral", "aligned": False, "last_event": None,
                "nearest": {"bullish_ob": None, "bullish_fvg": None, "buy_side_liquidity": None,
                            "sell_side_liquidity": None},
                "zone": None, "summary": "SMC structure is not available for this stock. " + EVIDENCE_NOTE,
                "timeframes": [], "parts": {}, "evidence_note": EVIDENCE_NOTE}
    parts = {}
    if daily_state:
        parts["1d"] = daily_state["bias"]
    if intraday_state:
        parts[intraday_interval] = intraday_state["bias"]
    if intraday_state:
        w = {"1d": 0.5, intraday_interval: 0.2}
        score = sum(w[k] * v for k, v in parts.items()) / sum(w[k] for k in parts)
        bias = _sign(score)
        vals = list(parts.values())
        aligned = len(vals) == 2 and vals[0] == vals[1] != 0
        ref = intraday_state
    else:
        bias = daily_state["bias"]
        aligned = bool(daily_state["bias"]) and daily_state["bias"] == daily_state["internal_trend"]
        parts["1d_internal"] = daily_state["internal_trend"]
        ref = daily_state
    r = ref.get("dealing_range") or {}
    zone = r.get("zone")
    zone = {"below range": "discount", "above range": "premium"}.get(zone, zone)
    nearest = {"bullish_ob": _zone_near((ref.get("bull_ob") or [None])[0]),
               "bullish_fvg": _zone_near((ref.get("bull_fvg") or [None])[0]),
               "buy_side_liquidity": _pool_near((ref.get("bsl") or [None])[0]),
               "sell_side_liquidity": _pool_near((ref.get("ssl") or [None])[0])}
    texts = []
    if daily_state:
        texts.append(describe(daily_state, evidence=False))
    if intraday_state:
        texts.append(describe(intraday_state, evidence=False))
    if intraday_state and daily_state:
        texts.append("Combined (daily leads): %s%s." % (_word(bias), ", daily and 15-minute agree" if aligned else ""))
    texts.append(EVIDENCE_NOTE)
    out = {"available": True, "bias": _word(bias), "aligned": bool(aligned), "last_event": _last_event(ref),
           "nearest": nearest, "zone": zone, "range_position": r.get("position"),
           "summary": " ".join(t for t in texts if t), "timeframes": [k for k in parts if not k.endswith("_internal")],
           "parts": parts, "as_of": {k: s["as_of"] for k, s in (("1d", daily_state),
                                                                (intraday_interval, intraday_state)) if s},
           "evidence_note": EVIDENCE_NOTE}
    return out


# ------------------------------------------------------------------ per-bar facts for nsetrader.setups

FvgSnap = namedtuple("FvgSnap", "idx top bottom ci k status touch_i")


class Timeline:
    """The engine run once over a series, with the facts nsetrader.setups needs captured at the close of
    every bar (so a detector at bar i reads exactly what a fresh engine on series.upto(i) would know):

      bias[i], itrend[i]          swing / internal trend at the close of bar i
      range_at[i]                 (dir, low, high, position, zone) of the dealing range, or None
      events_at[i]                events confirmed at bar i (copies; OB events carry the zone as it was then:
                                  "zone": {top, bottom, scope, breaks, displacement, k, m, ci})
      bsl_at[i] / ssl_at[i]       active pools: tuples (level, kind, count, pivot index), nearest first
      bull_fvg_at[i]              live bullish FVGs: FvgSnap(idx, top, bottom, ci, k, status, touch_i)
      start                       first bar the engine read (> 0 after an unadjusted restart); bars before
                                  it have bias 0 and no facts
    Indices are bar indices of the series given. A snapshot equal to the previous bar's is the same object
    (pools and gaps change on few bars): about 1.5 MB for 1,600 fifteen-minute bars, 0.6 MB for 495 daily bars."""

    def __init__(self, series, interval=None, params=None):
        iv = interval or getattr(series, "interval", "1d")
        n = len(series)
        self.interval = iv
        self.n = n
        self.bias = [0] * n
        self.itrend = [0] * n
        self.range_at = [None] * n
        self.events_at = [()] * n
        self.bsl_at = [()] * n
        self.ssl_at = [()] * n
        self.bull_fvg_at = [()] * n
        start, note = unadjusted_start(series) if n else (0, None)
        self.start = start
        self.note = note
        sub = series.slice(start, None) if start else series
        eng = Engine(sub, iv, params)
        prev_bsl = prev_ssl = prev_fv = ()
        for k in range(len(sub)):
            before = len(eng.events)
            eng.step(k)
            i = k + start
            self.bias[i] = eng.swing.trend
            self.itrend[i] = eng.internal.trend
            r = eng.range
            if r is not None:
                pos, zone = eng.range_position()
                self.range_at[i] = (r["dir"], r["low"], r["high"], pos, zone)
            new = eng.events[before:]
            if new:
                self.events_at[i] = tuple(self._snap(ev, eng, start) for ev in new)
            bsl, ssl = [], []
            for q_i in eng._live_pools:
                q = eng.pools[q_i]
                kind = "equal" if q["count"] >= 2 else ("swing" if q["swing"] else "internal")
                (bsl if q["side"] == "bsl" else ssl).append((q["level"], kind, q["count"], q["j"] + start))
            bsl.sort(key=lambda x: x[0])
            ssl.sort(key=lambda x: -x[0])
            bsl, ssl = tuple(bsl), tuple(ssl)
            prev_bsl = self.bsl_at[i] = prev_bsl if bsl == prev_bsl else bsl
            prev_ssl = self.ssl_at[i] = prev_ssl if ssl == prev_ssl else ssl
            fv = tuple(FvgSnap(f_i, f["top"], f["bottom"], f["ci"] + start, f["k"] + start, f["status"],
                               None if f["touch_i"] is None else f["touch_i"] + start)
                       for f_i, f in ((x, eng.fvgs[x]) for x in eng._live_fvgs) if f["dir"] > 0)
            prev_fv = self.bull_fvg_at[i] = prev_fv if fv == prev_fv else fv

    @staticmethod
    def _snap(ev, eng, off):
        out = dict(ev)
        out["i"] = ev["i"] + off
        if "pivot_j" in out:
            out["pivot_j"] = ev["pivot_j"] + off
        if "ob" in ev and ev["ob"] is not None:
            z = eng.obs[ev["ob"]]
            out["zone"] = {"top": z["top"], "bottom": z["bottom"], "scope": z["scope"], "dir": z["dir"],
                           "displacement": z["displacement"], "k": z["k"] + off, "m": z["m"] + off,
                           "ci": z["ci"] + off, "break_kind": z["break_kind"],
                           "breaks": [dict(b, i=b["i"] + off, pivot_j=b["pivot_j"] + off) for b in z["breaks"]]}
        if "fvg" in ev:
            f = eng.fvgs[ev["fvg"]]
            out["zone"] = {"top": f["top"], "bottom": f["bottom"], "k": f["k"] + off, "ci": f["ci"] + off}
        if ev["type"] == "sweep":
            out["pools"] = list(ev["pools"])
        return out
