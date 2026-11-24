#!/usr/bin/env python3
"""Smart Money Concepts (SMC) reference prototype for nsetrader (spec: docs/research/smc-spec.md).

Python 3.9+ standard library only. It imports nsetrader (also stdlib) for fixtures, resampling and the
causal ATR, so the builder can lift `Engine`, `state()` and `combine_bias()` into nsetrader/smc.py as is.

The engine is a STREAMING state machine: `Engine.step(i)` reads bars 0..i only and every event carries
the index of the bar that CONFIRMS it (a pivot at bar j with length L is known at j + L; a break, a
sweep, a touch, a fill at the close of the bar that does it). Running the engine on `series.upto(i)`
gives exactly the same events and state up to i as running it on the whole series; `selftest` checks
that on real data.

Commands (run from anywhere; paths are resolved from this file):
  python3 docs/research/smc_prototype.py state RELIANCE.NS [--interval 1d|60m|15m] [--asof 2026-10-15]
  python3 docs/research/smc_prototype.py mtf RELIANCE.NS                  # daily + 60m + 15m, combined bias
  python3 docs/research/smc_prototype.py drawables RELIANCE.NS [--interval 15m] [--bars 130]   # chart JSON
  python3 docs/research/smc_prototype.py counts [--interval 1d] [--grid]   # events per stock per year
  python3 docs/research/smc_prototype.py evidence [--boot 2000] [--split] [--nifty]   # daily study
  python3 docs/research/smc_prototype.py evidence-intraday [--boot 1000]   # 15m / 60m study, 15 names
  python3 docs/research/smc_prototype.py evidence-levels [--interval 1d]   # magnet / hold tests vs any level
  python3 docs/research/smc_prototype.py timing                           # lags, sweep share, FVG touch speed
  python3 docs/research/smc_prototype.py examples [--symbols A.NS,B.NS]   # swing breaks and major sweeps
  python3 docs/research/smc_prototype.py selftest                         # no-look-ahead + sanity checks

Educational tool, not investment advice.
"""

import argparse
import bisect
import datetime as dt
import glob
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import data as ndata          # noqa: E402  (stdlib package of this project)
from nsetrader import indicators as ind      # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures", "market")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")

# ------------------------------------------------------------------ parameters (calibrated, spec §11)

# Calibrated on tests/fixtures/market (spec §11) from EVENT COUNTS and chart readability only, never
# from forward returns, so the evidence study (§10) is not fitted to its own outcome.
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
        "ob_max_atr": 2.0,      # an OB taller than 2 x ATR is cut to the OB candle's body
        "max_age": 250,         # zones and pools expire after 250 bars (about one year)
        "sweep_recent": 5,      # a sweep is "recent" for 5 bars
        "same_session": False,  # intraday only: FVG bars and the OB candle stay inside one session
    },
    "60m": {
        "internal_len": 2, "swing_len": 7, "atr_len": 14, "eq_tol_atr": 0.10, "eq_max_bars": 70,
        "fvg_min_atr": 0.10, "disp_atr": 1.5, "disp_window": 3, "ob_max_atr": 2.0, "max_age": 140, "sweep_recent": 4,
        "same_session": True,
    },
    "15m": {
        "internal_len": 3, "swing_len": 10, "atr_len": 14, "eq_tol_atr": 0.10, "eq_max_bars": 100,
        "fvg_min_atr": 0.10, "disp_atr": 1.5, "disp_window": 3, "ob_max_atr": 2.0, "max_age": 250, "sweep_recent": 4,
        "same_session": True,
    },
}

OTE = (0.62, 0.79)          # optimal trade entry: 62% to 79% retracement of the dealing-range leg
OTE_SWEET = 0.705
EQ_BAND = 0.05              # equilibrium: within 5% of the range midpoint (positions 0.45 .. 0.55)


# ------------------------------------------------------------------ the engine

def _fmt_time(t, interval):
    d = dt.datetime.fromtimestamp(int(t), IST)
    return d.date().isoformat() if interval == "1d" else d.strftime("%Y-%m-%d %H:%M")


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
    """Bar-by-bar SMC state machine. Feed it a nsetrader Series (or lists) and call run()."""

    def __init__(self, series, interval=None, params=None):
        self.s = series
        self.interval = interval or series.interval
        p = dict(PARAMS.get(self.interval, PARAMS["1d"]))
        p.update(params or {})
        self.p = p
        self.o, self.h, self.l, self.c, self.t = series.o, series.h, series.l, series.c, series.t
        self.n = len(self.c)
        self.atr = ind.atr(self.h, self.l, self.c, p["atr_len"])   # causal (nsetrader contract)
        self.sess = [dt.datetime.fromtimestamp(int(x), IST).date() for x in self.t]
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
        # one zone per candle: a swing and an internal break can point at the same OB candle; keep the first
        # zone and promote it to "swing"
        for idx, z in enumerate(self.obs):
            if z["dir"] == d and z["k"] == k_ob and z["m"] == m and z["end_i"] is None:
                if ev["scope"] == "swing":
                    z["scope"] = "swing"
                ev["ob"] = idx
                return
        ob = {"dir": d, "scope": ev["scope"], "top": top, "bottom": bottom, "k": k_ob, "m": m, "ci": i,
              "break_kind": ev["kind"], "displacement": disp, "fit": fit, "status": "fresh", "touch_i": None,
              "break_i": None, "breaker_end_i": None, "end_i": None, "height_atr": (top - bottom) / a}
        self.obs.append(ob)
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
        self._emit({"type": "fvg_new", "dir": d, "i": i, "fvg": len(self.fvgs) - 1})

    # -------------------------------------------------------------- zone lifecycle (bars after creation)
    def _update_zones(self, i):
        h, l, c = self.h[i], self.l[i], self.c[i]
        age_max = self.p["max_age"]
        for idx, z in enumerate(self.obs):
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
        for idx, f in enumerate(self.fvgs):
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

    # -------------------------------------------------------------- 5. liquidity
    def _new_pool(self, piv, i):
        """Every internal pivot is a pool: highs = buy-side liquidity (BSL), lows = sell-side (SSL)."""
        a = self._atr(i)
        side = "bsl" if piv["kind"] == "high" else "ssl"
        if a is not None:
            tol = self.p["eq_tol_atr"] * a
            # equal highs / lows: an active pool of the same side within tol and eq_max_bars, not traded
            # through in between (an active pool by definition has not been traded through)
            for q in reversed(self.pools):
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
                    self._emit({"type": "eq", "side": side, "i": i, "pool": self.pools.index(q),
                                "count": q["count"]})
                    return
        self.pools.append({"side": side, "level": piv["level"], "levels": [piv["level"]], "j": piv["j"],
                           "j_last": piv["j"], "ci": i, "count": 1, "kind": "internal", "swing": False,
                           "status": "active", "end_i": None, "eq_ci": None})

    def _mark_swing_pool(self, piv):
        for q in reversed(self.pools):
            if q["status"] == "active" and q["side"] == ("bsl" if piv["kind"] == "high" else "ssl") \
                    and q["j"] <= piv["j"] <= q["j_last"] and piv["level"] in q["levels"]:
                q["swing"] = True
                return

    def _update_pools(self, i):
        h, l, c = self.h[i], self.l[i], self.c[i]
        swept = {"bsl": [], "ssl": []}
        for idx, q in enumerate(self.pools):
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

    # -------------------------------------------------------------- 8. compact state
    def state(self, max_list=3):
        """The SMC state at the last processed bar (self.i). Distances are in ATR(14) units of that bar."""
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

        live_ob = [z for z in self.obs if z["end_i"] is None and z["displacement"] is not None]
        bull_ob = sorted([z for z in live_ob if z["dir"] > 0 and z["status"] in ("fresh", "mitigated")
                          and z["bottom"] <= c], key=lambda z: c - z["top"])
        bear_ob = sorted([z for z in live_ob if z["dir"] < 0 and z["status"] in ("fresh", "mitigated")
                          and z["top"] >= c], key=lambda z: z["bottom"] - c)
        # breakers: a broken bullish OB is resistance above price; a broken bearish OB is support below
        res_brk = [z for z in live_ob if z["dir"] > 0 and z["status"] == "breaker" and z["top"] >= c]
        sup_brk = [z for z in live_ob if z["dir"] < 0 and z["status"] == "breaker" and z["bottom"] <= c]
        live_fvg = [f for f in self.fvgs if f["end_i"] is None]
        bull_fvg = sorted([f for f in live_fvg if f["dir"] > 0 and f["status"] in ("open", "partial")
                           and f["bottom"] <= c], key=lambda f: c - f["top"])
        bear_fvg = sorted([f for f in live_fvg if f["dir"] < 0 and f["status"] in ("open", "partial")
                           and f["top"] >= c], key=lambda f: f["bottom"] - c)
        pools = [q for q in self.pools if q["status"] == "active"]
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
            pos = (c - r["low"]) / span if span > 0 else None
            zone = None
            if pos is not None:
                zone = ("equilibrium" if abs(pos - 0.5) <= EQ_BAND else ("premium" if pos > 0.5 else "discount"))
                if pos < 0 or pos > 1:
                    zone = "below range" if pos < 0 else "above range"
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
        st["features"] = features(st, self)
        return st

    @staticmethod
    def _piv_view(piv, T):
        if piv is None:
            return None
        return {"level": piv["level"], "time": T(piv["j"]), "confirmed_time": T(piv["ci"]),
                "label": piv["label"], "broken": piv["broken"]}


def lwc_time(t, interval):
    """The chart's time format (app/server.py chart_from_series): daily "YYYY-MM-DD", intraday the bar
    start in epoch seconds + 19800 (Lightweight Charts shows UTC, so IST wall-clock times appear)."""
    if interval == "1d":
        return dt.datetime.fromtimestamp(int(t), IST).date().isoformat()
    return int(t) + 19800


def drawables(eng, bars=130, per_side=3):
    """What the chart overlay draws for the last `bars` bars (spec §9.2). JSON-ready."""
    i = eng.i
    c = eng.c[i]
    first = max(0, i - bars + 1)
    iv = eng.interval
    T = lambda k: lwc_time(eng.t[k], iv) if k is not None else None   # noqa: E731
    out = {"interval": iv, "as_of": _fmt_time(eng.t[i], iv), "zones": [], "lines": [], "liquidity": [], "markers": [],
           "pivots": [], "range": None}
    # zones: live order blocks and FVGs, nearest per_side above and below the close, plus live breakers
    cand = []
    for z in eng.obs:
        if z["end_i"] is not None or not z["displacement"]:
            continue
        if z["status"] in ("fresh", "mitigated"):
            kind, colour = "ob", ("up" if z["dir"] > 0 else "down")
        elif z["status"] == "breaker":
            kind, colour = "breaker", ("down" if z["dir"] > 0 else "up")   # polarity flipped
        else:
            continue
        cand.append((kind, colour, z))
    for f in eng.fvgs:
        if f["end_i"] is not None:
            continue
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
    for kind, colour, z in inside + above[:per_side] + below[:per_side]:
        top, bottom = z["top"], z["bottom"]
        if kind == "fvg" and z["fill"] > 0:   # draw only the unfilled part of a partly filled gap
            if z["dir"] > 0:
                top = z["top"] - z["fill"] * (z["top"] - z["bottom"])
            else:
                bottom = z["bottom"] + z["fill"] * (z["top"] - z["bottom"])
        out["zones"].append({"kind": kind, "dir": z["dir"], "scope": z.get("scope"), "colour": colour,
                             "top": round(top, 2), "bottom": round(bottom, 2),
                             "mid": round((z["top"] + z["bottom"]) / 2, 2), "from": T(max(z["k"], first)),
                             "created": T(z["ci"]), "to": None, "status": z["status"]})
    # structure lines: every BOS / CHoCH confirmed inside the window
    for ev in eng.events:
        if ev["type"] == "break" and ev["i"] >= first and not ev.get("dup_of_swing"):
            out["lines"].append({"kind": ev["kind"], "scope": ev["scope"], "dir": ev["dir"], "level": ev["level"],
                                 "from": T(max(ev["pivot_j"], first)), "to": T(ev["i"])})
        if ev["type"] == "sweep" and ev["i"] >= first:
            out["markers"].append({"time": T(ev["i"]), "side": ev["side"], "major": ev["major"],
                                   "level": ev["level"],
                                   "text": ("SSL swept" if ev["side"] == "ssl" else "BSL swept")})
    # liquidity: active pools nearest per_side each side, and pools swept inside the window
    act = [q for q in eng.pools if q["status"] == "active"]
    bsl = sorted([q for q in act if q["side"] == "bsl" and q["level"] >= c], key=lambda q: q["level"])[:per_side]
    ssl = sorted([q for q in act if q["side"] == "ssl" and q["level"] <= c], key=lambda q: -q["level"])[:per_side]
    gone = [q for q in eng.pools if q["status"] in ("swept", "taken") and q["end_i"] is not None
            and q["end_i"] >= first and (q["count"] >= 2 or q["swing"])]
    for q in bsl + ssl + gone:
        eq = q["count"] >= 2
        label = ("EQH" if q["side"] == "bsl" else "EQL") if eq else ("BSL" if q["side"] == "bsl" else "SSL")
        out["liquidity"].append({"side": q["side"], "level": q["level"], "label": label,
                                 "from": T(max(q["j"], first)), "to": T(q["end_i"]) if q["end_i"] is not None else None,
                                 "status": q["status"]})
    for st in (eng.swing,):
        for pv in st.pivots:
            if pv["j"] >= first and pv["label"]:
                out["pivots"].append({"time": T(pv["j"]), "price": pv["level"], "label": pv["label"],
                                      "kind": pv["kind"], "confirmed": T(pv["ci"])})
    if eng.range is not None:
        r = eng.range
        span = r["high"] - r["low"]
        if r["dir"] > 0:
            ote = [r["high"] - OTE[1] * span, r["high"] - OTE[0] * span]
            start = r["low_j"]
        else:
            ote = [r["low"] + OTE[0] * span, r["low"] + OTE[1] * span]
            start = r["high_j"]
        out["range"] = {"dir": r["dir"], "low": r["low"], "high": r["high"], "equilibrium": round((r["low"] + r["high"]) / 2, 2),
                        "ote": [round(x, 2) for x in ote], "from": T(max(start, first))}
    return out


def features(st, eng=None):
    """Numeric features for a probability model (spec §8.2). None = not available."""
    def first(lst, key, default=None):
        return lst[0][key] if lst else default
    lb = st["last_swing_break"]
    li = st["last_internal_break"]
    rng = st["dealing_range"] or {}
    sw = st["recent_sweep"]
    cap = 10.0

    def capd(x):
        return None if x is None else max(-cap, min(cap, x))
    f = {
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
        "smc_dist_bull_ob_atr": capd(-first(st["bull_ob"], "dist_atr")) if st["bull_ob"] else None,
        "smc_in_bull_ob": 1 if (st["bull_ob"] and st["bull_ob"][0]["inside"]) else 0,
        "smc_dist_bear_ob_atr": capd(first(st["bear_ob"], "dist_atr")) if st["bear_ob"] else None,
        "smc_dist_bull_fvg_atr": capd(-first(st["bull_fvg"], "dist_atr")) if st["bull_fvg"] else None,
        "smc_dist_bear_fvg_atr": capd(first(st["bear_fvg"], "dist_atr")) if st["bear_fvg"] else None,
        "smc_dist_bsl_atr": capd(first(st["bsl"], "dist_atr")) if st["bsl"] else None,
        "smc_dist_ssl_atr": capd(-first(st["ssl"], "dist_atr")) if st["ssl"] else None,
        "smc_bsl_is_equal": 1 if (st["bsl"] and st["bsl"][0]["kind"] == "equal") else 0,
        "smc_ssl_swept_recent": 1 if (sw and sw["side"] == "ssl") else 0,
        "smc_bsl_swept_recent": 1 if (sw and sw["side"] == "bsl") else 0,
        "smc_inducement_taken": 1 if (st["inducement"] and st["inducement"]["taken"]) else 0,
    }
    return f


def combine_bias(states, weights=None):
    """Multi-timeframe bias from {interval: state}. Daily sets the bias; 60m and 15m refine (spec §7)."""
    weights = weights or {"1d": 0.5, "60m": 0.3, "15m": 0.2}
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
    vals = [v for v in parts.values()]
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


# ------------------------------------------------------------------ data helpers

def load(symbol, interval="1d"):
    """Fixture Series for symbol/interval; 15m/60m are resampled from the 5-minute file."""
    stem = symbol.replace(" ", "_")
    p = os.path.join(FIXTURES, "%s_%s.json.gz" % (stem, interval))
    if os.path.exists(p):
        return ndata.read_fixture(p)
    if interval in ("15m", "60m"):
        p5 = os.path.join(FIXTURES, "%s_5m.json.gz" % stem)
        if os.path.exists(p5):
            return ndata.resample(ndata.read_fixture(p5), interval)
    raise SystemExit("no fixture for %s %s" % (symbol, interval))


def daily_symbols():
    out = []
    for p in sorted(glob.glob(os.path.join(FIXTURES, "*_1d.json.gz"))):
        b = os.path.basename(p)[:-len("_1d.json.gz")]
        if b != "NIFTY_50":
            out.append(b)
    return out


def intraday_symbols():
    out = []
    for p in sorted(glob.glob(os.path.join(FIXTURES, "*_5m.json.gz"))):
        b = os.path.basename(p)[:-len("_5m.json.gz")]
        if b != "NIFTY_50":
            out.append(b)
    return out


# ------------------------------------------------------------------ statistics

def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (mid - half, mid + half)


def block_bootstrap_diff(ev_by_block, base_by_block, reps=2000, seed=7):
    """95% CI of (event rate - base rate), resampling calendar blocks (weeks) with replacement.

    ev_by_block / base_by_block: {block: [successes, trials]}. Resampling whole weeks keeps the
    cross-sectional correlation of stocks on the same days (a market-wide fall sweeps many lows at once)."""
    blocks = sorted(set(base_by_block) | set(ev_by_block))
    rng = random.Random(seed)
    diffs = []
    for _ in range(reps):
        ek = en = bk = bn = 0
        for _b in range(len(blocks)):
            b = blocks[rng.randrange(len(blocks))]
            e = ev_by_block.get(b)
            if e:
                ek += e[0]
                en += e[1]
            x = base_by_block.get(b)
            if x:
                bk += x[0]
                bn += x[1]
        if en and bn:
            diffs.append(ek / en - bk / bn)
    diffs.sort()
    if not diffs:
        return (None, None)
    return (diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs)) - 1])


# ------------------------------------------------------------------ commands

def cmd_state(args):
    s = load(args.symbol, args.interval)
    eng = Engine(s, args.interval)
    upto = None
    if args.asof:
        target = args.asof
        idx = [k for k in range(len(s)) if _fmt_time(s.t[k], args.interval) <= target]
        upto = idx[-1] if idx else 0
    eng.run(upto)
    print(json.dumps(eng.state(), indent=1, default=float))


def cmd_drawables(args):
    s = load(args.symbol, args.interval)
    eng = Engine(s, args.interval).run()
    print(json.dumps(drawables(eng, bars=args.bars), indent=1, default=float))


def cmd_timing(args):
    """The measurements quoted in spec §3.1, §4, §5 and §11 that are not event counts."""
    def q(xs):
        xs = sorted(xs)
        n = len(xs)
        return "n=%d median %s (IQR %s-%s)" % (n, xs[n // 2], xs[n // 4], xs[3 * n // 4]) if n else "n=0"
    for iv in ("1d", "60m", "15m"):
        syms = daily_symbols() if iv == "1d" else intraday_symbols()
        lag = {"swing": [], "internal": []}
        ob_lag, touch, fits, pools = [], [], {}, {}
        buckets = [(0, .1), (.1, .2), (.2, .3), (.3, .5), (.5, 1), (1, 99)]
        life = {b: [0, 0, 0, 0] for b in buckets}
        for sym in syms:
            s = load(sym, iv)
            e = Engine(s, iv).run()
            for ev in e.events:
                if ev["type"] == "break" and not ev.get("dup_of_swing"):
                    lag[ev["scope"]].append(ev["i"] - ev["pivot_j"])
            for z in e.obs:
                if z["displacement"]:
                    ob_lag.append(z["ci"] - z["k"])
                    fits[z["fit"]] = fits.get(z["fit"], 0) + 1
                    if z["touch_i"] is not None:
                        touch.append(z["touch_i"] - z["ci"])
            for p in e.pools:
                if p["status"] in ("swept", "taken"):
                    pools[p["status"]] = pools.get(p["status"], 0) + 1
            e0 = Engine(s, iv, {"fvg_min_atr": 0.0}).run()     # every gap, no minimum
            for f in e0.fvgs:
                for b in buckets:
                    if b[0] <= f["size_atr"] < b[1]:
                        a = life[b]
                        a[0] += 1
                        if f["touch_i"] is not None:
                            d = f["touch_i"] - f["ci"]
                            a[1] += d <= 1
                            a[2] += d <= 5
                        else:
                            a[3] += 1
        nf = sum(fits.values())
        print("%s  bars pivot -> break: swing %s; internal %s" % (iv, q(lag["swing"]), q(lag["internal"])))
        print("     bars OB candle -> confirming break: %s; OB creation -> first touch: %s" % (q(ob_lag), q(touch)))
        print("     OB fit: " + ", ".join("%s %.1f%%" % (k, 100.0 * v / nf) for k, v in sorted(fits.items())))
        tot = pools.get("swept", 0) + pools.get("taken", 0)
        print("     first trade through a pool level closed back inside (sweep): %.0f%% of %d" % (
            100.0 * pools.get("swept", 0) / max(1, tot), tot))
        for b in buckets:
            n, t1, t5, nv = life[b]
            print("     FVG %.1f-%.1f ATR: n=%5d touched next bar %3.0f%%, within 5 bars %3.0f%%, never %2.0f%%" % (
                b[0], min(b[1], 9.9), n, 100.0 * t1 / max(1, n), 100.0 * t5 / max(1, n), 100.0 * nv / max(1, n)))


def cmd_mtf(args):
    states = {}
    for iv in ("1d", "60m", "15m"):
        try:
            s = load(args.symbol, iv)
        except SystemExit:
            continue
        states[iv] = Engine(s, iv).run().state()
    out = {"bias": combine_bias(states),
           "states": {iv: {k: v for k, v in st.items() if k in ("as_of", "bias", "internal_trend",
                                                               "last_swing_break", "dealing_range")}
                      for iv, st in states.items()}}
    print(json.dumps(out, indent=1, default=float))


def run_counts(interval, params=None, symbols=None):
    """Event counts per stock per year for one parameter set."""
    syms = symbols or (daily_symbols() if interval == "1d" else intraday_symbols())
    tot = {}
    years = 0.0
    ob_heights, fvg_sizes = [], []
    sessions = 0
    for sym in syms:
        s = load(sym, interval)
        eng = Engine(s, interval, params).run()
        span_days = (s.t[-1] - s.t[0]) / 86400.0
        years += span_days / 365.25
        sessions += len(set(eng.sess))
        for ev in eng.events:
            if ev["type"] == "break":
                if ev.get("dup_of_swing") or ev["first"]:
                    continue
                key = "%s %s %s" % (ev["scope"], ev["kind"], "bull" if ev["dir"] > 0 else "bear")
            elif ev["type"] == "sweep":
                key = "sweep %s%s" % (ev["side"], " major" if ev["major"] else "")
            elif ev["type"] in ("fvg_new",):
                key = "fvg %s" % ("bull" if ev["dir"] > 0 else "bear")
            elif ev["type"] == "ob_new":
                key = "ob %s %s" % (ev["scope"], "bull" if ev["dir"] > 0 else "bear")
            elif ev["type"] == "eq":
                key = "eq %s" % ev["side"]
            else:
                key = ev["type"] + (" bull" if ev.get("dir", 0) > 0 else " bear")
            tot[key] = tot.get(key, 0) + 1
        n_breaks = sum(1 for z in eng.obs)
        live = _live_counts(eng)
        for k, v in live.items():
            tot["_live " + k] = tot.get("_live " + k, 0) + v
        tot["_breaks_total"] = tot.get("_breaks_total", 0) + n_breaks
        tot["_ob_with_disp"] = tot.get("_ob_with_disp", 0) + sum(1 for z in eng.obs if z["displacement"])
        ob_heights += [z["height_atr"] for z in eng.obs if z["displacement"]]
        fvg_sizes += [f["size_atr"] for f in eng.fvgs]
    return {"symbols": len(syms), "stock_years": years, "sessions": sessions, "counts": tot,
            "ob_height_atr": _quantiles(ob_heights), "fvg_size_atr": _quantiles(fvg_sizes)}


def _live_counts(eng):
    """Sum over bars of the zones a chart would show at that bar (re-run bar by bar)."""
    e = Engine(eng.s, eng.interval, eng.p)
    out = {"bull_fvg": 0, "bear_fvg": 0, "bull_ob": 0, "bear_ob": 0, "bsl": 0, "ssl": 0, "bars": 0}
    for i in range(eng.n):
        e.step(i)
        if i < 60:
            continue
        out["bars"] += 1
        for f in e.fvgs:
            if f["end_i"] is None and f["status"] in ("open", "partial"):
                out["bull_fvg" if f["dir"] > 0 else "bear_fvg"] += 1
        for z in e.obs:
            if z["end_i"] is None and z["displacement"] and z["status"] in ("fresh", "mitigated"):
                out["bull_ob" if z["dir"] > 0 else "bear_ob"] += 1
        for q in e.pools:
            if q["status"] == "active":
                out[q["side"]] += 1
    return out


def _quantiles(xs):
    if not xs:
        return None
    xs = sorted(xs)
    q = lambda p: round(xs[min(len(xs) - 1, int(p * len(xs)))], 2)   # noqa: E731
    return {"n": len(xs), "p10": q(0.1), "p50": q(0.5), "p90": q(0.9)}


def cmd_counts(args):
    iv = args.interval
    if not args.grid:
        r = run_counts(iv)
        per = r["sessions"] if iv != "1d" else r["stock_years"]
        unit = "per stock-session" if iv != "1d" else "per stock-year"
        print("%s: %d symbols, %.1f stock-years, %d stock-sessions" % (iv, r["symbols"], r["stock_years"],
                                                                     r["sessions"]))
        cc = r["counts"]
        for k in sorted(cc):
            if k.startswith("_live"):
                continue
            print("  %-34s %6d  %7.2f %s" % (k, cc[k], cc[k] / per, unit))
        nb = max(1, cc.get("_live bars", 1))
        print("  live on a chart, average per bar: " + ", ".join(
            "%s %.1f" % (k, cc["_live " + k] / nb) for k in ("bull_ob", "bear_ob", "bull_fvg", "bear_fvg", "bsl", "ssl")))
        print("  OB height (x ATR):", r["ob_height_atr"], " FVG size (x ATR):", r["fvg_size_atr"])
        return
    # calibration grid (spec §11): pivot lengths, FVG minimum, equal tolerance, displacement
    base = dict(PARAMS[iv])
    unit_of = lambda r: (r["sessions"] if iv != "1d" else r["stock_years"])   # noqa: E731
    print("pivot lengths (internal, swing) -> breaks per %s" % ("stock-session" if iv != "1d" else "stock-year"))
    lens = [(2, 5), (3, 7), (3, 10), (5, 10), (3, 15), (5, 20)] if iv == "1d" else \
        [(2, 5), (2, 7), (3, 7), (3, 10), (5, 12), (3, 15)]
    for il, sl in lens:
        r = run_counts(iv, dict(base, internal_len=il, swing_len=sl))
        cc, u = r["counts"], unit_of(r)
        g = lambda k: cc.get(k, 0) / u   # noqa: E731
        print("  int=%d swing=%-2d  swing BOS %.2f CHoCH %.2f | internal BOS %.2f CHoCH %.2f | sweeps ssl %.2f bsl %.2f"
              % (il, sl, g("swing BOS bull") + g("swing BOS bear"), g("swing CHoCH bull") + g("swing CHoCH bear"),
                 g("internal BOS bull") + g("internal BOS bear"), g("internal CHoCH bull") + g("internal CHoCH bear"),
                 g("sweep ssl") + g("sweep ssl major"), g("sweep bsl") + g("sweep bsl major")))
    print("FVG minimum size (x ATR) -> FVGs per unit (bull + bear)")
    for m in (0.0, 0.05, 0.1, 0.15, 0.2, 0.3):
        r = run_counts(iv, dict(base, fvg_min_atr=m))
        cc, u = r["counts"], unit_of(r)
        print("  fvg_min=%.2f  %.2f" % (m, (cc.get("fvg bull", 0) + cc.get("fvg bear", 0)) / u))
    print("equal-level tolerance (x ATR) -> equal highs + lows per unit")
    for tol in (0.05, 0.1, 0.2, 0.3):
        r = run_counts(iv, dict(base, eq_tol_atr=tol))
        cc, u = r["counts"], unit_of(r)
        print("  eq_tol=%.2f  %.2f" % (tol, (cc.get("eq bsl", 0) + cc.get("eq ssl", 0)) / u))
    print("displacement (x ATR, window bars) -> share of structure breaks that leave an order block")
    for win in (1, 2, 3, 5):
        line = "  window=%d " % win
        for k in (1.0, 1.25, 1.5, 2.0):
            r = run_counts(iv, dict(base, disp_atr=k, disp_window=win))
            cc = r["counts"]
            line += "  disp=%.2f: %3.0f%%" % (k, 100.0 * cc["_ob_with_disp"] / max(1, cc["_breaks_total"]))
        print(line + "  (of %d breaks)" % cc["_breaks_total"])


# ------------------------------------------------------------------ evidence study (spec §10)

def _week(t):
    d = dt.datetime.fromtimestamp(int(t), IST).date()
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def collect_daily(horizon=5, warmup=60, params=None, symbols=None):
    """Per stock: events at bar i and forward outcomes from the close of bar i over `horizon` sessions."""
    syms = symbols or daily_symbols()
    nifty = load("NIFTY_50", "1d")
    nifty_c = {_fmt_time(t, "1d"): c for t, c in zip(nifty.t, nifty.c)}
    rows = []          # one row per stock-bar with outcomes
    for sym in syms:
        s = load(sym, "1d")
        eng = Engine(s, "1d", params)
        n = len(s)
        dates = [_fmt_time(x, "1d") for x in s.t]
        states_flags = []
        ev_at = {}
        for i in range(n):
            before = len(eng.events)
            eng.step(i)
            new = eng.events[before:]
            ev_at[i] = new
            # state flags at the close of bar i (cheap ones; no full state() for speed)
            r = eng.range
            pos = None
            if r is not None and r["high"] > r["low"]:
                pos = (s.c[i] - r["low"]) / (r["high"] - r["low"])
            states_flags.append((eng.swing.trend, eng.internal.trend, pos, r["dir"] if r else 0))
        for i in range(warmup, n - horizon):
            c0 = s.c[i]
            ret = s.c[i + horizon] / c0 - 1
            mfe = max(s.h[i + 1:i + horizon + 1]) / c0 - 1
            mae = min(s.l[i + 1:i + horizon + 1]) / c0 - 1
            n0, n1 = nifty_c.get(dates[i]), nifty_c.get(dates[i + horizon])
            exc = (ret - (n1 / n0 - 1)) if (n0 and n1) else None
            tags = set()
            for ev in ev_at[i]:
                tp = ev["type"]
                if tp == "break" and not ev.get("dup_of_swing") and not ev["first"]:
                    tags.add("%s %s %s" % (ev["scope"], ev["kind"], "bull" if ev["dir"] > 0 else "bear"))
                elif tp == "sweep":
                    tags.add("sweep %s" % ev["side"])
                    if ev["major"]:
                        tags.add("sweep %s major" % ev["side"])
                elif tp == "ob_touch":
                    z = eng.obs[ev["ob"]]
                    lab = "ob touch %s %s" % ("bull" if ev["dir"] > 0 else "bear", z["scope"])
                    tags.add(lab)
                    if ev["held"]:
                        tags.add(lab + " held")
                    trend, _it, pos, rdir = states_flags[i]
                    if ev["dir"] > 0 and pos is not None and pos < 0.5 and rdir > 0:
                        tags.add("ob touch bull in discount (bull range)")
                elif tp == "fvg_touch":
                    tags.add("fvg touch %s" % ("bull" if ev["dir"] > 0 else "bear"))
                elif tp == "fvg_invert":
                    tags.add("fvg invert %s" % ("bull" if ev["dir"] > 0 else "bear"))
            trend, itrend, pos, rdir = states_flags[i]
            if rdir > 0 and pos is not None:
                tags.add("state bull range, discount" if pos < 0.5 else "state bull range, premium")
                if 1 - OTE[1] <= pos <= 1 - OTE[0]:
                    tags.add("state bull range, in OTE")
            if rdir < 0 and pos is not None:
                tags.add("state bear range, premium" if pos > 0.5 else "state bear range, discount")
            if trend > 0 and itrend > 0:
                tags.add("state swing+internal bullish")
            if trend < 0 and itrend < 0:
                tags.add("state swing+internal bearish")
            # the reversal model: sell-side sweep, then a bullish internal CHoCH within 5 bars
            if any(e["type"] == "break" and e["scope"] == "internal" and e["kind"] == "CHoCH" and e["dir"] > 0
                   and not e.get("dup_of_swing") for e in ev_at[i]):
                if any(e["type"] == "sweep" and e["side"] == "ssl" for k in range(max(0, i - 5), i + 1)
                       for e in ev_at[k]):
                    tags.add("model: ssl sweep then internal CHoCH bull (<=5 bars)")
            ap = (eng.atr[i] / c0) if eng.atr[i] else None
            rows.append({"sym": sym, "i": i, "date": dates[i], "week": _week(s.t[i]), "ret": ret, "mfe": mfe,
                         "mae": mae, "exc": exc, "atrp": ap, "tags": tags,
                         "year": "y1" if dates[i] < "2025-11-24" else "y2"})
    return rows


def summarize_strat(rows, tag, metric, stratum, reps=2000, seed=11):
    """Event rate against a STRATIFIED base: each event is compared with the base rate of its own stratum
    (daily: the same stock; intraday: the same time-of-day slot), so stock mix and the intraday volatility
    curve cannot pose as an SMC effect. CI: block bootstrap over calendar weeks of mean(y - base)."""
    sk, sn = {}, {}
    for r in rows:
        k = stratum(r)
        sn[k] = sn.get(k, 0) + 1
        sk[k] = sk.get(k, 0) + (1 if metric(r) else 0)
    ev = [r for r in rows if tag in r["tags"]]
    n = len(ev)
    if not n:
        return {"n": 0, "rate": None, "base": None, "diff_ci": (None, None)}
    y = [(1 if metric(r) else 0) for r in ev]
    b = [sk[stratum(r)] / sn[stratum(r)] for r in ev]
    by_week = {}
    for r, yi, bi in zip(ev, y, b):
        x = by_week.setdefault(r["week"], [0.0, 0])
        x[0] += yi - bi
        x[1] += 1
    weeks = sorted(by_week)
    rng = random.Random(seed)
    diffs = []
    if n >= 10:
        for _ in range(reps):
            tot = cnt = 0
            for _w in range(len(weeks)):
                w = by_week[weeks[rng.randrange(len(weeks))]]
                tot += w[0]
                cnt += w[1]
            if cnt:
                diffs.append(tot / cnt)
        diffs.sort()
    ci = (diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs)) - 1]) if diffs else (None, None)
    return {"n": n, "rate": sum(y) / n, "base": sum(b) / n, "diff_ci": ci}


def summarize(rows, tag, metric, base_rows=None, reps=2000):
    ev = [r for r in rows if tag in r["tags"]]
    base_rows = base_rows if base_rows is not None else rows
    ok = lambda r: metric(r)   # noqa: E731
    k = sum(1 for r in ev if ok(r))
    n = len(ev)
    bk = sum(1 for r in base_rows if ok(r))
    bn = len(base_rows)
    evb, bb = {}, {}
    for r in ev:
        x = evb.setdefault(r["week"], [0, 0])
        x[0] += 1 if ok(r) else 0
        x[1] += 1
    for r in base_rows:
        x = bb.setdefault(r["week"], [0, 0])
        x[0] += 1 if ok(r) else 0
        x[1] += 1
    lo, hi = block_bootstrap_diff(evb, bb, reps=reps) if n >= 10 else (None, None)
    return {"n": n, "rate": (k / n) if n else None, "base": bk / bn if bn else None,
            "diff_ci": (lo, hi), "wilson": wilson(k, n)}


METRICS = {
    "up5": lambda r: r["ret"] > 0,                                      # close 5 sessions later is higher
    "hit2": lambda r: r["mfe"] >= 0.02,                                 # a high >= +2% within 5 sessions
    "hit3": lambda r: r["mfe"] >= 0.03,
    "hit5": lambda r: r["mfe"] >= 0.05,
    "up1atr": lambda r: r["atrp"] is not None and r["mfe"] >= r["atrp"],     # run-up >= 1 x ATR(14)
    "dn1atr": lambda r: r["atrp"] is not None and r["mae"] <= -r["atrp"],    # draw-down >= 1 x ATR(14)
    "beat_nifty": lambda r: r["exc"] is not None and r["exc"] > 0,      # 5-session return above NIFTY 50's
}


def _pct(x):
    return "  -  " if x is None else "%5.1f" % (100 * x)


def print_study(rows, tags, reps, title, metrics=("up5", "hit3", "hit5", "up1atr", "dn1atr", "beat_nifty"),
                stock_years=None, stratum=None, stratum_name=None):
    """One table: per event tag, its rate and the 95% CI of (rate - base) for each metric.
    stratum=None: pooled base, CI from a week-block bootstrap of both rates. stratum=fn: matched base."""
    print(title + ("   [base matched by %s]" % stratum_name if stratum else "   [pooled base]"))
    base = {m: sum(1 for r in rows if METRICS[m](r)) / len(rows) for m in metrics}
    print("  pooled base rate over %d stock-bars: %s" % (len(rows), "  ".join(
        "%s %s%%" % (m, _pct(base[m]).strip()) for m in metrics)))
    hdr = "  %-52s %5s%s" % ("event (known at the close of the bar)", "n", " %6s" % "n/yr" if stock_years else "")
    for m in metrics:
        hdr += " | %-25s" % (m + " %, base, [diff CI]")
    print(hdr)
    cells = sig = 0
    for tag in tags:
        line = None
        for m in metrics:
            if stratum:
                sm = summarize_strat(rows, tag, METRICS[m], stratum, reps=reps)
            else:
                sm = summarize(rows, tag, METRICS[m], reps=reps)
            if line is None:
                per = (" %6.2f" % (sm["n"] / stock_years)) if stock_years else ""
                line = "  %-52s %5d%s" % (tag[:52], sm["n"], per)
            lo, hi = sm["diff_ci"]
            ci = "[%+5.1f,%+5.1f]" % (100 * lo, 100 * hi) if lo is not None else "[  n<10    ]"
            star = "*" if (lo is not None and (lo > 0 or hi < 0)) else " "
            if lo is not None:
                cells += 1
                sig += star == "*"
            line += " | %s %s %s%s" % (_pct(sm["rate"]), _pct(sm["base"]), ci, star)
        print(line)
    print("  multiple testing: %d of %d cells exclude 0 at 95%% (about %.0f expected by chance alone; cells are"
          " correlated, so treat this as a rough guide)" % (sig, cells, 0.05 * cells))


DAILY_TAGS = [
    "swing CHoCH bull", "swing BOS bull", "swing CHoCH bear", "swing BOS bear",
    "internal CHoCH bull", "internal BOS bull", "internal CHoCH bear", "internal BOS bear",
    "sweep ssl", "sweep ssl major", "sweep bsl", "sweep bsl major",
    "model: ssl sweep then internal CHoCH bull (<=5 bars)",
    "ob touch bull swing", "ob touch bull swing held", "ob touch bull internal", "ob touch bull internal held",
    "ob touch bull in discount (bull range)", "ob touch bear swing", "ob touch bear internal",
    "fvg touch bull", "fvg touch bear", "fvg invert bull", "fvg invert bear",
    "state bull range, discount", "state bull range, premium", "state bull range, in OTE",
    "state bear range, premium", "state bear range, discount",
    "state swing+internal bullish", "state swing+internal bearish",
]


def cmd_evidence(args):
    rows = collect_daily(horizon=5)
    syms = daily_symbols()
    # stock-years of the EVALUATION window (event bars after warm-up, before the horizon end)
    span = {}
    for r in rows:
        a = span.setdefault(r["sym"], [r["date"], r["date"]])
        a[0], a[1] = min(a[0], r["date"]), max(a[1], r["date"])
    sy = sum((dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days / 365.25 for a, b in span.values())
    first_day, last_day = min(r["date"] for r in rows), max(r["date"] for r in rows)
    print_study(rows, DAILY_TAGS, args.boot,
                "DAILY, %d NIFTY 50 stocks, event bars %s .. %s, horizon 5 sessions from the event close"
                % (len(syms), first_day, last_day), stock_years=sy,
                stratum=(lambda r: r["sym"]), stratum_name="stock")
    if args.split:
        for yr, lab in (("y1", "first year (event bars before 2025-11-24)"), ("y2", "second year (from 2025-11-24)")):
            sub = [r for r in rows if r["year"] == yr]
            print()
            print_study(sub, DAILY_TAGS[:13] + ["ob touch bull swing", "ob touch bull in discount (bull range)",
                                                "fvg touch bull", "state bull range, discount",
                                                "state swing+internal bullish", "state swing+internal bearish"],
                        args.boot, "DAILY, " + lab, metrics=("up5", "up1atr", "dn1atr", "beat_nifty"),
                        stratum=(lambda r: r["sym"]), stratum_name="stock")
    if args.nifty:
        s = load("NIFTY_50", "1d")
        eng = Engine(s, "1d").run()
        c = {}
        for ev in eng.events:
            if ev["type"] == "break" and not ev.get("dup_of_swing") and not ev["first"]:
                k = "%s %s %s" % (ev["scope"], ev["kind"], "bull" if ev["dir"] > 0 else "bear")
                c[k] = c.get(k, 0) + 1
            elif ev["type"] == "sweep":
                k = "sweep %s" % ev["side"]
                c[k] = c.get(k, 0) + 1
        print("\nNIFTY 50 index, %d sessions: %s" % (len(s), json.dumps(c, sort_keys=True)))


def _boot_mean(pairs, reps=2000, seed=5):
    """pairs: [(week, y - base)]; 95% CI of the mean by a week-block bootstrap."""
    by = {}
    for w, x in pairs:
        a = by.setdefault(w, [0.0, 0])
        a[0] += x
        a[1] += 1
    weeks = sorted(by)
    if len(pairs) < 10:
        return (None, None)
    rng = random.Random(seed)
    out = []
    for _ in range(reps):
        t = c = 0
        for _w in range(len(weeks)):
            a = by[weeks[rng.randrange(len(weeks))]]
            t += a[0]
            c += a[1]
        out.append(t / c)
    out.sort()
    return (out[int(0.025 * reps)], out[int(0.975 * reps) - 1])


def cmd_evidence_levels(args):
    """Do SMC levels behave differently from ANY level at the same distance? (spec §10.4)

    Magnet test: from every bar with an active pool above (BSL) at distance d (0.25 .. 3 ATR), is the pool
    reached within H bars more often than this stock reaches +d ATR from any bar? (Mirror for SSL.)
    Hold test: at the first touch of a fresh bullish OB / FVG (close still above its bottom), does price
    avoid a close below the bottom over H bars more often than this stock avoids a close d ATR lower?"""
    iv = args.interval
    H = {"1d": 5, "60m": 7}.get(iv, 8)      # 60m: 7 bars (about one session) crossing sessions
    syms = daily_symbols() if iv == "1d" else intraday_symbols()
    res = {}

    def add(key, week, y, b):
        res.setdefault(key, []).append((week, y, b))
    for sym in syms:
        s = load(sym, iv)
        eng = Engine(s, iv)
        n = len(s)
        atr = eng.atr
        up_x, dn_x, cl_x = [], [], []         # per-bar outcomes in ATR units (for the matched base)
        for i in range(n - H):
            if not atr[i]:
                up_x.append(None); dn_x.append(None); cl_x.append(None)   # noqa: E702
                continue
            same = iv != "15m" or eng.sess[i + H] == eng.sess[i]
            if not same:
                up_x.append(None); dn_x.append(None); cl_x.append(None)   # noqa: E702
                continue
            up_x.append((max(s.h[i + 1:i + H + 1]) - s.c[i]) / atr[i])
            dn_x.append((s.c[i] - min(s.l[i + 1:i + H + 1])) / atr[i])
            cl_x.append((s.c[i] - min(s.c[i + 1:i + H + 1])) / atr[i])
        su = sorted(x for x in up_x[60:] if x is not None)
        sd = sorted(x for x in dn_x[60:] if x is not None)
        sc = sorted(x for x in cl_x[60:] if x is not None)
        p_ge = lambda arr, d: 1 - bisect.bisect_left(arr, d) / len(arr)   # noqa: E731  P(x >= d)
        p_le = lambda arr, d: bisect.bisect_right(arr, d) / len(arr)      # noqa: E731  P(x <= d)
        for i in range(n):
            before = len(eng.events)
            eng.step(i)
            if i < 60 or i >= n - H or up_x[i] is None:
                continue
            a, c0 = atr[i], s.c[i]
            wk = _week(s.t[i])
            act = [q for q in eng.pools if q["status"] == "active"]
            above = [q for q in act if q["side"] == "bsl" and q["level"] > c0]
            below = [q for q in act if q["side"] == "ssl" and q["level"] < c0]
            if above:
                q = min(above, key=lambda q: q["level"])
                d = (q["level"] - c0) / a
                if 0.25 <= d <= 3:
                    y, b = (1 if up_x[i] >= d else 0), p_ge(su, d)
                    add("magnet: nearest BSL above, any pool", wk, y, b)
                    add("magnet: nearest BSL above, " + ("equal highs" if q["kind"] == "equal" else "single pivot"),
                        wk, y, b)
            if below:
                q = max(below, key=lambda q: q["level"])
                d = (c0 - q["level"]) / a
                if 0.25 <= d <= 3:
                    y, b = (1 if dn_x[i] >= d else 0), p_ge(sd, d)
                    add("magnet: nearest SSL below, any pool", wk, y, b)
                    add("magnet: nearest SSL below, " + ("equal lows" if q["kind"] == "equal" else "single pivot"),
                        wk, y, b)
            for ev in eng.events[before:]:
                if ev["type"] == "ob_touch" and ev["dir"] > 0 and ev["held"]:
                    z = eng.obs[ev["ob"]]
                    d = (c0 - z["bottom"]) / a
                    if d >= 0:
                        add("hold: bull OB (%s) first touch" % z["scope"], wk, 1 if cl_x[i] <= d else 0, p_le(sc, d))
                if ev["type"] == "fvg_touch" and ev["dir"] > 0:
                    f = eng.fvgs[ev["fvg"]]
                    d = (c0 - f["bottom"]) / a
                    if d >= 0:
                        add("hold: bull FVG first touch", wk, 1 if cl_x[i] <= d else 0, p_le(sc, d))
    print("LEVEL TESTS, %s, %d names, horizon %d bars; base = the same stock reaching / holding the same "
          "distance in ATR from any bar" % (iv, len(syms), H))
    print("  %-44s %6s %8s %8s %18s" % ("test", "n", "rate %", "base %", "diff 95% CI"))
    for key in sorted(res):
        rows = res[key]
        y = sum(r[1] for r in rows) / len(rows)
        b = sum(r[2] for r in rows) / len(rows)
        lo, hi = _boot_mean([(r[0], r[1] - r[2]) for r in rows], reps=args.boot)
        print("  %-44s %6d %8.1f %8.1f   [%+5.1f, %+5.1f]%s" % (key, len(rows), 100 * y, 100 * b, 100 * lo, 100 * hi,
                                                              "*" if (lo > 0 or hi < 0) else ""))


def collect_intraday(interval, horizon, warmup=50, params=None, same_session=True):
    rows = []
    for sym in intraday_symbols():
        s = load(sym, interval)
        d = load(sym, "1d")
        dday = [_fmt_time(x, "1d") for x in d.t]
        deng = Engine(d, "1d")
        dbias_by_date = {}
        for k in range(len(d)):
            deng.step(k)
            dbias_by_date[dday[k]] = deng.swing.trend      # known after that session's close
        eng = Engine(s, interval, params)
        n = len(s)
        sess = eng.sess
        ev_at = {}
        for i in range(n):
            before = len(eng.events)
            eng.step(i)
            ev_at[i] = eng.events[before:]
        for i in range(warmup, n - horizon):
            if same_session and sess[i + horizon] != sess[i]:
                continue
            c0 = s.c[i]
            ret = s.c[i + horizon] / c0 - 1
            mfe = max(s.h[i + 1:i + horizon + 1]) / c0 - 1
            mae = min(s.l[i + 1:i + horizon + 1]) / c0 - 1
            # daily bias from the PREVIOUS session's close (no look-ahead into today's daily bar)
            prev = [x for x in dday if x < sess[i].isoformat()]
            db = dbias_by_date.get(prev[-1]) if prev else 0
            tags = set()
            for ev in ev_at[i]:
                tp = ev["type"]
                if tp == "break" and not ev.get("dup_of_swing") and not ev["first"]:
                    tg = "%s %s %s" % (ev["scope"], ev["kind"], "bull" if ev["dir"] > 0 else "bear")
                    tags.add(tg)
                    if ev["dir"] > 0:
                        tags.add(tg + (" | daily bull" if db > 0 else " | daily not bull"))
                elif tp == "sweep":
                    tags.add("sweep %s" % ev["side"])
                    if ev["major"]:
                        tags.add("sweep %s major" % ev["side"])
                    if ev["side"] == "ssl":
                        tags.add("sweep ssl" + (" | daily bull" if db > 0 else " | daily not bull"))
                elif tp == "ob_touch":
                    tags.add("ob touch %s %s" % ("bull" if ev["dir"] > 0 else "bear", eng.obs[ev["ob"]]["scope"]))
                elif tp == "fvg_touch":
                    tags.add("fvg touch %s" % ("bull" if ev["dir"] > 0 else "bear"))
            rows.append({"sym": sym, "i": i, "date": sess[i].isoformat(), "week": _week(s.t[i]), "ret": ret,
                         "mfe": mfe, "mae": mae, "exc": None, "tags": tags, "year": "y2",
                         "slot": dt.datetime.fromtimestamp(int(s.t[i]), IST).strftime("%H:%M"),
                         "atrp": (eng.atr[i] / c0) if eng.atr[i] else None})
    return rows


INTRA_TAGS = ["swing CHoCH bull", "swing BOS bull", "swing CHoCH bear", "swing BOS bear",
              "internal CHoCH bull", "internal BOS bull", "internal CHoCH bear", "internal BOS bear",
              "swing CHoCH bull | daily bull", "swing CHoCH bull | daily not bull",
              "internal CHoCH bull | daily bull", "internal CHoCH bull | daily not bull",
              "sweep ssl", "sweep ssl major", "sweep bsl", "sweep bsl major",
              "sweep ssl | daily bull", "sweep ssl | daily not bull",
              "ob touch bull swing", "ob touch bull internal", "ob touch bear swing", "fvg touch bull",
              "fvg touch bear"]


def cmd_evidence_intraday(args):
    for iv, hz, thr in (("15m", 8, (0.005, 0.01)), ("60m", 7, (0.01, 0.02))):
        rows = collect_intraday(iv, hz, same_session=(iv == "15m"))
        METRICS["hitA"] = (lambda t: (lambda r: r["mfe"] >= t))(thr[0])
        METRICS["hitB"] = (lambda t: (lambda r: r["mfe"] >= t))(thr[1])
        mets = ("up5", "hitA", "hitB", "up1atr", "dn1atr")
        slot = (lambda r: (r["sym"], r["slot"]))
        print_study(rows, INTRA_TAGS, args.boot,
                    "INTRADAY %s, 15 names, horizon %d bars%s; hitA = +%.1f%%, hitB = +%.1f%% run-up"
                    % (iv, hz, " inside the session" if iv == "15m" else " (crosses sessions)",
                       100 * thr[0], 100 * thr[1]), metrics=mets,
                    stratum=slot, stratum_name="stock and time-of-day slot")
        print()


# ------------------------------------------------------------------ worked examples

def cmd_examples(args):
    picks = args.symbols.split(",") if args.symbols else ["RELIANCE.NS", "HDFCBANK.NS", "TCS.NS"]
    for sym in picks:
        s = load(sym, "1d")
        eng = Engine(s, "1d").run()
        T = lambda k: _fmt_time(s.t[k], "1d")   # noqa: E731
        print("==", sym, "last bar", T(len(s) - 1), "close", s.c[-1])
        for ev in eng.events:
            if ev["type"] == "break" and ev["scope"] == "swing" and not ev["first"]:
                ob = eng.obs[ev["ob"]] if ev.get("ob") is not None else None
                obs = ""
                if ob is not None and ob["displacement"]:
                    obs = " | OB %s..%s candle %s (%s), status %s%s" % (
                        ob["bottom"], ob["top"], T(ob["k"]), ob["displacement"], ob["status"],
                        (" touched " + T(ob["touch_i"])) if ob["touch_i"] is not None else "")
                print("  %s swing %-5s %s level %.2f (pivot %s) close %.2f%s" % (
                    T(ev["i"]), ev["kind"], "bull" if ev["dir"] > 0 else "bear", ev["level"], T(ev["pivot_j"]),
                    s.c[ev["i"]], obs))
            if ev["type"] == "sweep" and ev["major"]:
                print("  %s sweep %s of %.2f (%s) high %.2f low %.2f close %.2f" % (
                    T(ev["i"]), ev["side"], ev["level"], eng.pools[ev["pool"]]["kind"], s.h[ev["i"]], s.l[ev["i"]],
                    s.c[ev["i"]]))


# ------------------------------------------------------------------ self test

def cmd_selftest(args):
    fails = 0
    for sym, iv in (("RELIANCE.NS", "1d"), ("M&M.NS", "1d"), ("TCS.NS", "15m"), ("SBIN.NS", "60m")):
        s = load(sym, iv)
        full = Engine(s, iv).run()
        n = len(s)
        for cut in (n // 3, n // 2, n - 7):
            part = Engine(s.upto(cut), iv).run()
            a = [e for e in full.events if e["i"] <= cut]
            b = part.events
            ka = [(e["type"], e["i"], e.get("dir"), e.get("scope"), e.get("level")) for e in a]
            kb = [(e["type"], e["i"], e.get("dir"), e.get("scope"), e.get("level")) for e in b]
            same = ka == kb
            # the state at `cut` from a fresh engine equals the state of the full engine stopped at `cut`
            stop = Engine(s, iv).run(cut)
            same_state = json.dumps(stop.state(), default=float) == json.dumps(part.state(), default=float)
            print("%-12s %-4s cut %5d: events %s, state %s" % (sym, iv, cut, "same" if same else "DIFFER",
                                                              "same" if same_state else "DIFFER"))
            fails += (not same) + (not same_state)
        # pivots equal nsetrader.indicators.swing_points
        L = full.p["swing_len"]
        ref = {(ci, j) for ci, j, _p in ind.swing_points(s.h, L, L, "high")}
        mine = {(p["ci"], p["j"]) for p in full.swing.pivots if p["kind"] == "high"}
        print("  swing pivot highs match indicators.swing_points: %s (%d)" % (ref == mine, len(mine)))
        fails += ref != mine
    print("FAIL" if fails else "OK")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("state")
    a.add_argument("symbol")
    a.add_argument("--interval", default="1d")
    a.add_argument("--asof")
    a = sub.add_parser("drawables")
    a.add_argument("symbol")
    a.add_argument("--interval", default="1d")
    a.add_argument("--bars", type=int, default=130)
    sub.add_parser("timing")
    a = sub.add_parser("mtf")
    a.add_argument("symbol")
    a = sub.add_parser("counts")
    a.add_argument("--interval", default="1d")
    a.add_argument("--grid", action="store_true")
    a = sub.add_parser("evidence")
    a.add_argument("--boot", type=int, default=2000)
    a.add_argument("--split", action="store_true")
    a.add_argument("--nifty", action="store_true")
    a = sub.add_parser("evidence-intraday")
    a.add_argument("--boot", type=int, default=1000)
    a = sub.add_parser("evidence-levels")
    a.add_argument("--interval", default="1d")
    a.add_argument("--boot", type=int, default=1000)
    a = sub.add_parser("examples")
    a.add_argument("--symbols")
    sub.add_parser("selftest")
    args = ap.parse_args(argv)
    fn = {"state": cmd_state, "drawables": cmd_drawables, "timing": cmd_timing, "mtf": cmd_mtf, "counts": cmd_counts, "evidence": cmd_evidence,
          "evidence-intraday": cmd_evidence_intraday, "evidence-levels": cmd_evidence_levels, "examples": cmd_examples, "selftest": cmd_selftest}
    return fn[args.cmd](args) or 0


if __name__ == "__main__":
    sys.exit(main())
