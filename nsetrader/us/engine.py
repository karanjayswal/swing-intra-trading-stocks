"""The technical swing engine for nsetrader.us: setups, the first-passage simulation, sizing, text.

Daily bars only (no intraday for US stocks). Long only, whole shares, no leverage, no shorting.

Setups, evaluated on the last COMPLETED bar i using bars <= i only:
  breakout_20d     the close is above the highest high of the 20 bars before i, on volume of at least
                   1.5x the 20-day average, with the close above the 200-day EMA. Within 1% past the
                   level: buy at the close ("market"); further: a buy-stop one cent above bar i's high
                   (dropped when the close is more than 1 ATR past the level). Not fired yet but within
                   1 ATR below the level in an uptrend: a buy-stop one cent above the level ("pending";
                   the breakout should come on volume).
  pullback_ema20   an uptrend (EMA20 > EMA50 > EMA200 and the close above EMA50), a low within 1% of
                   EMA20 in the last 3 bars, the close back at or above 99.5% of EMA20 and RSI(14) 40-65:
                   a buy-stop one cent above bar i's high (the turn back up).
Stop: structure - 0.25 x ATR(14) (breakout: the 10-day low; pullback: the 5-day low), the distance
clamped to [0.5 x ATR, min(3 x ATR, 10% of the entry)], rounded down to the cent. The target is the
user's % above the entry, rounded down to the cent. The entry rounds up.

Probability (simulate): `n` paths of `horizon` sessions built by a block bootstrap (blocks of 5
consecutive past daily bars as ratios to the prior close, from the stock's last 500 completed bars).
Per bar: a bar that OPENS beyond a level exits at the open (a gap) and counts as that level; a bar
whose low touches the stop is a stop even if its high touched the target (conservative); else a high
at the target is a target. Neither by the horizon: out at the last close. Deterministic seed from the
ticker and the last bar date. This is the same method as nsetrader.simulate.first_passage's daily
mode; it is reimplemented here because that module dates its horizon with the NSE calendar.

history(): the same detector walked over the stock's past (no look-ahead), one trade at a time,
target-before-stop within the horizon; a buy-stop fills only if the next 2 sessions trade through it.

    detect(bars, i=None) -> list[dict]          setups at bar i (default: the last bar)
    simulate(bars, entry, stop, target, horizon, n=2000, seed=None, block=5, lookback=500) -> dict
    p_fill(bars, trigger, sessions=2, n=2000) -> float   odds a buy-stop trades within 2 sessions
    history(bars, setup_id, target_pct, horizon, max_events=200) -> dict
    size(capital, entry, stop, risk_budget, target=None, fees=None) -> dict
    sell_fees(value, qty, fees=None) -> dict    SEC Section 31 + FINRA TAF on a sale
    about(p) -> "about 42%" | "under 3%" | "over 97%"
    parse_horizon("2w") -> (sessions, label);  parse_money("10k") -> 10000.0
"""

import hashlib
import json
import math
import os
import random
import re

from nsetrader import indicators as ind
from nsetrader.us import market

__all__ = ["detect", "simulate", "p_fill", "history", "size", "sell_fees", "about", "pct_text", "parse_horizon",
           "parse_money", "round_up", "round_down", "seed_for", "load_fees", "MIN_BARS", "SETUP_LABELS"]

MIN_BARS = 220
SETUP_LABELS = {
    "breakout_20d": "20-day breakout on volume",
    "pullback_ema20": "Pullback to the 20-day EMA in an uptrend",
}
FEES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "fees.json")
_EPS = 1e-9


# ------------------------------------------------------------------ small helpers

def round_up(x):
    return math.ceil(round(x * 100.0, 6)) / 100.0


def round_down(x):
    return math.floor(round(x * 100.0, 6)) / 100.0


def pct_text(p):
    if p is None:
        return "n/a"
    if p < 0.03:
        return "under 3%"
    if p > 0.97:
        return "over 97%"
    return "%d%%" % int(round(p * 100))


def about(p):
    t = pct_text(p)
    return t if t.startswith(("under", "over", "n/a")) else "about " + t


_H_RX = re.compile(r"^\s*(\d+)\s*(d|day|days|s|session|sessions|w|wk|week|weeks|m|mo|month|months)\s*$", re.I)


def parse_horizon(h):
    """"2w" -> (10, "2 weeks (10 sessions)"). d = 1 session, w = 5, m = 21. Intraday is not offered."""
    if isinstance(h, int):
        n, unit = h, "d"
    else:
        s = str(h or "").strip().lower()
        if s in ("intraday", "day", "1day-intraday"):
            raise ValueError("US picks are swing trades on daily bars; intraday is not offered. Use 2d, 1w, 2w, 1m...")
        m = _H_RX.match(s)
        if not m:
            raise ValueError("horizon like 2d, 1w, 2w, 1m or 3m is needed, not %r" % (h,))
        n, unit = int(m.group(1)), m.group(2)[0]
        unit = "d" if unit == "s" else unit
    if n < 1:
        raise ValueError("horizon must be at least 1 session")
    mult = {"d": 1, "w": 5, "m": 21}[unit]
    sessions = n * mult
    if sessions > 126:
        raise ValueError("horizon is at most 6 months (126 sessions)")
    word = {"d": "session", "w": "week", "m": "month"}[unit]
    label = "%d %s%s" % (n, word, "" if n == 1 else "s")
    if unit != "d":
        label += " (%d sessions)" % sessions
    return sessions, label


def parse_money(x):
    """10000, "10,000", "$10k", "2.5k", "1m" -> float dollars."""
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().lower().replace("$", "").replace(",", "").replace("usd", "").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(k|m|mn|million)?$", s)
    if not m:
        raise ValueError("a dollar amount like 10000, 10k or $2,500.50 is needed, not %r" % (x,))
    v = float(m.group(1))
    return v * {None: 1, "k": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6}[m.group(2)]


def seed_for(ticker, as_of, salt=""):
    h = hashlib.sha256(("%s|%s|%s" % (ticker, as_of, salt)).encode("utf-8")).hexdigest()
    return int(h[:12], 16)


# ------------------------------------------------------------------ indicators per Bars

class _Ind:
    def __init__(self, bars):
        c, h, l, v = bars.c, bars.h, bars.l, bars.v  # noqa: E741
        self.ema20 = ind.ema(c, 20)
        self.ema50 = ind.ema(c, 50)
        self.ema200 = ind.ema(c, 200)
        self.rsi = ind.rsi(c, 14)
        self.atr = ind.atr(h, l, c, 14)
        self.rvol = ind.relative_volume(v, 20)
        self.hi20_prior = ind.shift(ind.rolling_max(h, 20), 1)
        self.lo10 = ind.rolling_min(l, 10)
        self.lo5 = ind.rolling_min(l, 5)
        self.hi252 = ind.rolling_max(h, 252)


def _ind_for(bars):
    """Indicators computed once per Bars object (kept on it; treat a Bars as immutable)."""
    key = (len(bars), bars.last_date)
    got = getattr(bars, "_ind", None)
    if got is None or got[0] != key:
        got = (key, _Ind(bars))
        bars._ind = got
    return got[1]


def _trend(I, bars, i):
    c = bars.c[i]
    e20, e50, e200 = I.ema20[i], I.ema50[i], I.ema200[i]
    if None in (e20, e50, e200):
        return "unknown", "not enough bars for the 200-day EMA"
    if c > e20 > e50 > e200:
        return "strong_up", "close %s > EMA20 %s > EMA50 %s > EMA200 %s" % tuple(
            market.format_usd(x) for x in (c, e20, e50, e200))
    if e20 > e50 > e200 and c > e50:
        return "up", "EMA20 %s > EMA50 %s > EMA200 %s, close %s above EMA50" % tuple(
            market.format_usd(x) for x in (e20, e50, e200, c))
    if c > e200:
        return "mixed", "close %s above EMA200 %s, shorter EMAs not lined up" % (
            market.format_usd(c), market.format_usd(e200))
    return "down", "close %s below EMA200 %s" % (market.format_usd(c), market.format_usd(e200))


def _stop_from(structure, entry, atr):
    raw = structure - 0.25 * atr
    dist = entry - raw
    lo, hi = 0.5 * atr, min(3.0 * atr, 0.10 * entry)
    clamp = None
    if dist < lo:
        dist, clamp = lo, "min"
    elif dist > hi:
        dist, clamp = hi, "max"
    return round_down(entry - dist), clamp


def _score(I, bars, i, trend, setup_id, entry, stop):
    parts = {}
    parts["trend"] = {"strong_up": 30, "up": 24, "mixed": 10}.get(trend, 0)
    rv = I.rvol[i] or 0.0
    parts["volume"] = round(min(20.0, max(0.0, (rv - 0.8) / 1.2 * 20.0)), 1)
    r = I.rsi[i]
    if r is None:
        parts["rsi"] = 0
    elif setup_id == "pullback_ema20":
        parts["rsi"] = 20 if 42 <= r <= 58 else 12 if 38 <= r <= 65 else 0
    else:
        parts["rsi"] = 20 if 55 <= r <= 70 else 12 if 50 <= r <= 75 else 4
    hi = I.hi252[i]
    risk = max(entry - stop, 0.01)
    room = (hi - entry) / risk if hi and hi > entry else 3.0
    parts["room"] = round(min(15.0, max(0.0, room / 3.0 * 15.0)), 1)
    atrp = (I.atr[i] or 0) / bars.c[i] * 100
    parts["volatility"] = 15 if 1.0 <= atrp <= 3.5 else 8 if atrp <= 5 else 3
    return round(sum(parts.values()), 1), parts


def detect(bars, i=None):
    """Setups at bar i (default the last bar). Each is a dict; see the module docstring."""
    n = len(bars)
    if i is None:
        i = n - 1
    if i < MIN_BARS - 1 or i >= n:
        return []
    I = _ind_for(bars)
    atr = I.atr[i]
    if not atr or atr <= 0:
        return []
    c, h = bars.c[i], bars.h[i]
    trend, trend_text = _trend(I, bars, i)
    out = []

    # 20-day breakout on volume
    lvl = I.hi20_prior[i]
    rv = I.rvol[i] or 0.0
    if lvl and I.ema200[i] and c > I.ema200[i]:
        mode = None
        if c > lvl and rv >= 1.5:
            if c <= lvl * 1.01:
                mode, entry, etype = "market", round_up(c), "market"
            elif c - lvl <= atr:
                mode, entry, etype = "extended", round_up(h + 0.01), "stop"
        elif c <= lvl and c >= lvl - atr and trend in ("strong_up", "up"):
            mode, entry, etype = "pending", round_up(lvl + 0.01), "stop"
        if mode:
            stop, clamp = _stop_from(I.lo10[i], entry, atr)
            if stop < entry:
                how = {"market": "Buy at about the last close %s (the breakout closed within 1%% of the level)"
                                 % market.format_usd(c),
                       "extended": "Buy-stop at %s, one cent above the breakout day's high" % market.format_usd(entry),
                       "pending": "Buy-stop at %s, one cent above the 20-day high %s; take it only on volume of "
                                  "at least 1.5x the 20-day average" % (market.format_usd(entry), market.format_usd(lvl))}[mode]
                reasons = ["%s the 20-day high %s" % ("Closed above" if mode != "pending" else "Within one ATR of",
                                                     market.format_usd(lvl)),
                           "Volume %.1fx its 20-day average" % rv,
                           "Trend: %s" % trend_text]
                out.append({"id": "breakout_20d", "mode": mode, "entry": entry, "entry_type": etype, "how": how,
                            "stop": stop, "stop_basis": "below the 10-day low %s (minus 0.25 ATR)" % market.format_usd(I.lo10[i]),
                            "stop_clamp": clamp, "trigger": lvl, "reasons": reasons, "trend": trend})

    # pullback to EMA20 in an uptrend
    e20 = I.ema20[i]
    r = I.rsi[i]
    if trend in ("strong_up", "up") and e20 and r is not None:
        lows = bars.l[max(0, i - 2):i + 1]
        if min(lows) <= e20 * 1.01 and c >= e20 * 0.995 and 40 <= r <= 65:
            entry = round_up(h + 0.01)
            stop, clamp = _stop_from(I.lo5[i], entry, atr)
            if stop < entry:
                out.append({"id": "pullback_ema20", "mode": "pending", "entry": entry, "entry_type": "stop",
                            "how": "Buy-stop at %s, one cent above the last bar's high (the turn back up from EMA20)"
                                   % market.format_usd(entry),
                            "stop": stop, "stop_basis": "below the 5-day low %s (minus 0.25 ATR)" % market.format_usd(I.lo5[i]),
                            "stop_clamp": clamp, "trigger": h,
                            "reasons": ["Dipped to the 20-day EMA %s and held it" % market.format_usd(e20),
                                        "RSI(14) %.0f, cooled off but not weak" % r,
                                        "Trend: %s" % trend_text],
                            "trend": trend})
    for s in out:
        s["label"] = SETUP_LABELS[s["id"]]
        s["score"], s["score_parts"] = _score(I, bars, i, trend, s["id"], s["entry"], s["stop"])
        s["atr"] = round(atr, 4)
        s["atr_pct"] = round(atr / c * 100, 2)
        s["rsi"] = round(r, 1) if r is not None else None
        s["rvol"] = round(rv, 2)
        s["date"] = bars.d[i].isoformat()
        s["valid_until"] = market.add_trading_days(market.next_trading_day(bars.d[i]), 1).isoformat()
        s["chart_resistance"] = round(I.hi252[i], 2) if I.hi252[i] and I.hi252[i] > s["entry"] else None
    return out


def technical_summary(bars, i=None):
    """The technical signal for a stock: trend, RSI, ATR%, volume, 52-week range."""
    i = len(bars) - 1 if i is None else i
    I = _ind_for(bars)
    trend, text = _trend(I, bars, i)
    lo252 = min(bars.l[max(0, i - 251):i + 1])
    return {"trend": trend, "trend_text": text, "rsi": round(I.rsi[i], 1) if I.rsi[i] is not None else None,
            "atr_pct": round(I.atr[i] / bars.c[i] * 100, 2) if I.atr[i] else None,
            "rvol": round(I.rvol[i], 2) if I.rvol[i] is not None else None,
            "ema20": _r(I.ema20[i]), "ema50": _r(I.ema50[i]), "ema200": _r(I.ema200[i]),
            "high_52w": _r(I.hi252[i]), "low_52w": _r(lo252)}


def _r(x):
    return round(x, 2) if x is not None else None


# ------------------------------------------------------------------ simulation

def _ratios(bars, lookback):
    last = len(bars) - 1
    first = max(1, last - int(lookback) + 1)
    out = []
    for k in range(first, last + 1):
        pc = bars.c[k - 1]
        o, h, l, c = bars.o[k], bars.h[k], bars.l[k], bars.c[k]  # noqa: E741
        if pc > 0 and o > 0 and h > 0 and l > 0 and c > 0:
            out.append((o / pc, max(h, o, c) / pc, min(l, o, c) / pc, c / pc))
    return out


def _q(vals, q):
    if not vals:
        return None
    k = min(len(vals) - 1, max(0, int(round(q * (len(vals) - 1)))))
    return vals[k]


def simulate(bars, entry, stop, target, horizon, *, n=2000, seed=None, block=5, lookback=500):
    """Odds of target first / stop first / neither within `horizon` sessions (see the module docstring)."""
    if not (stop < entry < target):
        raise ValueError("need stop < entry < target (got %s, %s, %s)" % (stop, entry, target))
    pool = _ratios(bars, lookback)
    if len(pool) < 60:
        raise ValueError("%s has only %d usable bars to simulate from" % (bars.ticker, len(pool)))
    b = max(1, min(int(block), len(pool)))
    starts = len(pool) - b + 1
    if seed is None:
        seed = seed_for(bars.ticker, bars.last_date)
    rng = random.Random(seed)
    rand = rng.random
    stop_hi = stop * (1 + _EPS)
    tgt_lo = target * (1 - _EPS)
    hist = [0] * (horizon + 1)
    exits = []
    n_t = n_s = 0
    for _ in range(int(n)):
        p = entry
        k = 0
        done = None
        x = p
        while k < horizon and done is None:
            j = int(rand() * starts)
            for m in range(b):
                if k >= horizon:
                    break
                o, h, l, c = pool[j + m]  # noqa: E741
                k += 1
                po, ph, pl, pc = p * o, p * h, p * l, p * c
                if po <= stop_hi:
                    done, x = "s", po
                elif po >= tgt_lo:
                    done, x = "t", po
                elif pl <= stop_hi:
                    done, x = "s", stop
                elif ph >= tgt_lo:
                    done, x = "t", target
                if done:
                    break
                p = pc
        if done == "t":
            n_t += 1
            hist[k] += 1
        elif done == "s":
            n_s += 1
        else:
            x = p
        exits.append(x)
    risk = entry - stop
    ev_r = sum((x - entry) / risk for x in exits) / len(exits)
    hits = []
    for k in range(1, horizon + 1):
        hits.extend([k] * hist[k])
    return {"p_target": round(n_t / n, 4), "p_stop": round(n_s / n, 4), "p_neither": round((n - n_t - n_s) / n, 4),
            "ev_r": round(ev_r, 4), "r_at_target": round((target - entry) / risk, 3),
            "bars_to_target": ({"p25": _q(hits, 0.25), "median": _q(hits, 0.5), "p75": _q(hits, 0.75)}
                               if hits else None),
            "n": int(n), "seed": seed, "horizon": horizon, "block": b, "pool_bars": len(pool),
            "pool_from": bars.d[max(1, len(bars) - len(pool))].isoformat(), "pool_to": bars.last_date.isoformat(),
            "method": "%s simulated paths of %d sessions built from blocks of %d consecutive daily bars of %s's "
                      "last %d sessions" % ("{:,}".format(int(n)), horizon, b, bars.ticker, len(pool))}


def p_fill(bars, trigger, sessions=2, *, n=2000, seed=None, block=5, lookback=500):
    """Odds that a buy-stop at `trigger` trades (a high at or above it) within the next `sessions`
    sessions, from the same block bootstrap starting at the last close."""
    c0 = bars.c[-1]
    if trigger <= c0:
        return 1.0
    pool = _ratios(bars, lookback)
    if len(pool) < 60:
        return None
    b = max(1, min(int(block), len(pool)))
    starts = len(pool) - b + 1
    rng = random.Random(seed if seed is not None else seed_for(bars.ticker, bars.last_date, "fill"))
    hit = 0
    lvl = trigger * (1 - _EPS)
    for _ in range(int(n)):
        p, k, ok = c0, 0, False
        while k < sessions and not ok:
            j = int(rng.random() * starts)
            for m in range(b):
                if k >= sessions:
                    break
                o, h, l, c = pool[j + m]  # noqa: E741
                k += 1
                if p * h >= lvl:
                    ok = True
                    break
                p *= c
        hit += ok
    return round(hit / n, 4)


def history(bars, setup_id, target_pct, horizon, max_events=200):
    """Walk-forward record of this setup on this stock: target before stop within the horizon.

    A "market" entry fills at bar i's close and is judged on bars i+1 .. i+horizon; a buy-stop fills on
    the first of bars i+1, i+2 whose high reaches it and is judged from that bar (stop first when one bar
    touches both) for `horizon` bars. One trade at a time; a window that runs past the data is "open"."""
    events = []
    last = len(bars) - 1
    i = MIN_BARS - 1
    while i < last and len(events) < max_events:
        got = [s for s in detect(bars, i) if s["id"] == setup_id]
        if not got:
            i += 1
            continue
        s = got[0]
        entry, stop = s["entry"], s["stop"]
        target = round_down(entry * (1 + target_pct / 100.0))
        if s["entry_type"] == "market":
            first = i + 1
        else:
            first = next((k for k in range(i + 1, min(i + 2, last) + 1) if bars.h[k] >= entry), None)
            if first is None:
                i += 1
                continue
        window_end = first + horizon - 1
        outcome, exit_i = None, None
        for k in range(first, min(window_end, last) + 1):
            if bars.l[k] <= stop:
                outcome, exit_i = "stop", k
                break
            if bars.h[k] >= target:
                outcome, exit_i = "target", k
                break
        if outcome is None:
            if window_end <= last:
                outcome, exit_i = "neither", window_end
            else:
                outcome = "open"
        events.append({"date": bars.d[i].isoformat(), "outcome": outcome})
        i = (exit_i if exit_i is not None else last) + 1
    closed = [e for e in events if e["outcome"] != "open"]
    t = sum(1 for e in closed if e["outcome"] == "target")
    return {"n": len(closed), "target_first": t, "stop_first": sum(1 for e in closed if e["outcome"] == "stop"),
            "neither": sum(1 for e in closed if e["outcome"] == "neither"),
            "open": len(events) - len(closed),
            "hit_rate": round(t / len(closed), 4) if closed else None,
            "from": bars.d[MIN_BARS - 1].isoformat() if len(bars) >= MIN_BARS else None,
            "to": bars.last_date.isoformat() if len(bars) else None,
            "events": events[-12:]}


# ------------------------------------------------------------------ fees and sizing

_FEES = None


def load_fees():
    global _FEES
    if _FEES is None:
        try:
            with open(FEES_FILE, encoding="utf-8") as fh:
                _FEES = json.load(fh)
        except (OSError, ValueError):
            _FEES = {"commission_per_trade": 0.0, "sec_section31": {"rate_per_million": 20.60},
                     "finra_taf": {"per_share": 0.000166, "max_per_trade": 8.30}}
    return _FEES


def sell_fees(value, qty, fees=None):
    """SEC Section 31 fee (on the sale value) + FINRA TAF (per share, capped), each rounded up to the cent."""
    f = fees or load_fees()
    sec = round_up(value * f["sec_section31"]["rate_per_million"] / 1e6) if value > 0 else 0.0
    taf = round_up(min(qty * f["finra_taf"]["per_share"], f["finra_taf"]["max_per_trade"])) if qty > 0 else 0.0
    comm = float(f.get("commission_per_trade") or 0.0)
    return {"sec": sec, "taf": taf, "commission": comm * 2 if qty > 0 else 0.0,
            "total": round(sec + taf + (comm * 2 if qty > 0 else 0.0), 2)}


def size(capital, entry, stop, risk_budget, target=None, fees=None):
    """Whole shares: the most with qty x entry <= capital and qty x (entry - stop) + fees at the stop
    <= risk_budget. The stop never moves; only the quantity changes."""
    per = entry - stop
    out = {"qty": 0, "value": 0.0, "risk_budget": round(risk_budget, 2), "risk_per_share": round(per, 2),
           "qty_by_risk": int(risk_budget // per) if per > 0 else 0, "qty_by_capital": int(capital // entry),
           "limited_by": None, "max_loss": 0.0, "profit_at_target": None, "fees": None, "skip_reason": None,
           "capital_used_pct": 0.0, "budget_used_pct": 0.0, "limit_note": None}
    q = min(out["qty_by_risk"], out["qty_by_capital"])
    while q > 0:
        fs = sell_fees(q * stop, q, fees)
        if q * per + fs["total"] <= risk_budget + 1e-9:
            break
        q -= 1
    if q <= 0:
        if out["qty_by_capital"] < 1:
            out["skip_reason"] = "one share costs %s, more than your %s capital" % (
                market.format_usd(entry), market.format_usd(capital))
        else:
            out["skip_reason"] = "one share risks %s to the stop, more than your %s risk budget" % (
                market.format_usd(per), market.format_usd(risk_budget))
        return out
    fs_stop = sell_fees(q * stop, q, fees)
    loss = q * per + fs_stop["total"]
    out.update(qty=q, value=round(q * entry, 2), max_loss=round(loss, 2),
               capital_used_pct=round(q * entry / capital * 100, 1),
               budget_used_pct=round(loss / risk_budget * 100, 1) if risk_budget else None)
    out["limited_by"] = "risk" if out["qty_by_risk"] <= out["qty_by_capital"] else "capital"
    out["fees"] = {"at_stop": fs_stop}
    if target:
        fs_t = sell_fees(q * target, q, fees)
        out["fees"]["at_target"] = fs_t
        out["profit_at_target"] = round(q * (target - entry) - fs_t["total"], 2)
    if out["limited_by"] == "risk":
        out["limit_note"] = ("%d shares: the most whose loss at the stop (%s, with fees) fits your %s risk budget; "
                             "uses %s of your capital" % (q, market.format_usd(loss), market.format_usd(risk_budget),
                                                         market.format_usd(q * entry)))
    else:
        out["limit_note"] = ("%d shares: all your capital allows (%s); the loss at the stop is %s, under your %s "
                             "risk budget" % (q, market.format_usd(q * entry), market.format_usd(loss),
                                              market.format_usd(risk_budget)))
    return out
