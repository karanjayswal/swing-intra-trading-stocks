#!/usr/bin/env python3
"""Rebuild the --mock data in app/mock/ from real Moneycontrol bars.

Capture command (needs network; run from the project root):

    python3 app/mock/build_mock.py --raw /tmp/nsetrader-mock-raw

It downloads daily and 5-minute bars for the NIFTY 50 names in ./nifty50.txt (plus the NIFTY 50
index) from Moneycontrol's public chart API, keeps the raw answers in --raw so a rebuild can run
offline (--offline), and writes:

    chart_<SYMBOL>_1d.json, chart_<SYMBOL>_5m.json   the /api/chart answers (DESIGN.md section 6.2)
    pick_swing.json, pick_intraday.json,             /api/job results (DESIGN.md section 6.1)
    pick_next_session.json, pick_no_result.json
    status_open.json, status_closed.json, status_holiday.json, holidays.json

The picks come from a small stand-in for the engine (setups, bootstrap first-passage simulation,
historical analogs, Indian charges), run on exactly the bars that go into the chart files, so every
level in a mock pick matches its chart. It is NOT nsetrader.picker and exists only so the UI has
realistic, self-consistent data to show. Standard library only.

It follows the engine's rule for a recommendation: a candidate is "eligible" only with a positive
expected value (ev_r > 0), reward:risk >= 1 and at least a 10% chance of the target first counting the
fill (p_hit x p_fill; every sample entry is a buy-stop whose odds are "if the entry fills"). Positions
are sized like the picker's, on the buy limit and the stop's limit (costs.order_prices), and the exit
plans use its one-exit-order wording (intraday ONE SL sell modified into the target; swing ONE GTT OCO).
The best pick is the highest-ranked eligible candidate (rank_score = p_hit x (0.75 + 0.25 x p_fill));
the alternatives are the next candidates in rank order,
each with "eligible" and "ineligible_reason". With no eligible candidate, best is null and the
alternatives are the closest candidates (all "eligible": false). --intra-pct / --swing-pct / --next-pct
set the targets of the samples (the page's ?demo= presets use the same numbers).

The mock world:
  * intraday:     Mon 23 Nov 2026, 10:12 IST, NSE open (last complete 5-minute bar 10:05)
  * next session: Mon 23 Nov 2026, 16:40 IST, closed; plan for Wed 25 Nov (24 Nov is a holiday)
  * swing:        Tue 24 Nov 2026, 10:16 IST, NSE holiday (Prakash Gurpurb); data to the 23 Nov close
"""

import argparse
import bisect
import csv
import datetime as dt
import json
import math
import os
import random
import ssl
import sys
import time
import urllib.parse
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
# the engine's own calendar, tick rounding, F&O list and charges keep the mock consistent with it
from nsetrader import costs as C  # noqa: E402
from nsetrader import market as M  # noqa: E402
from nsetrader import symbols as SY  # noqa: E402
IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MC = "https://priceapi.moneycontrol.com/techCharts/indianMarket/{kind}/history?symbol={sym}" \
     "&resolution={res}&from={fr}&to={to}&countback={cb}&currencyCode=INR"
INDEX_CODE = "in;NSX"  # Moneycontrol's code for NIFTY 50

D_LAST = dt.date(2026, 11, 23)                    # last session with data
D_PREV = dt.date(2026, 11, 20)
INTRA_NOW = dt.datetime(2026, 11, 23, 10, 12, 40, tzinfo=IST)
INTRA_LAST_BAR = dt.time(10, 5)                   # last complete 5-minute bar at INTRA_NOW
NEXT_NOW = dt.datetime(2026, 11, 23, 16, 40, 0, tzinfo=IST)
SWING_NOW = dt.datetime(2026, 11, 24, 10, 16, 3, tzinfo=IST)
NONE_NOW = dt.datetime(2026, 11, 24, 10, 20, 11, tzinfo=IST)
CAPITAL = 100000
RISK_AMOUNT = 1000.0          # "the most I can lose on this trade", in rupees (DESIGN.md section 1)
INTRA_PCT = 0.8               # each target gives the sample an eligible best pick (the ?demo= presets match)
SWING_PCT = 4.0
NEXT_PCT = 1.0
MIN_P_HIT = 0.10              # the engine's floor for a pick (picker.MIN_P_HIT)
DISCLAIMER = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed "
              "and unofficial. Probabilities are simulations from past prices, not promises.")


# ----------------------------------------------------------------------------- calendar

def load_holidays():
    path = os.path.join(ROOT, "nsetrader", "data", "nse_holidays.json")
    out = {}
    if os.path.exists(path):
        with open(path) as f:
            data = json.load(f)
        for _year, rows in data.get("years", {}).items():
            for r in rows:
                out[dt.date.fromisoformat(r["date"])] = r["name"]
        if out:
            return out
    with open(os.path.join(ROOT, "docs", "nse_holiday_master_2026-11-24.json")) as f:
        data = json.load(f)
    for r in data["CM"]:
        out[dt.datetime.strptime(r["tradingDate"], "%d-%b-%Y").date()] = r["description"]
    return out


HOLIDAYS = load_holidays()


def is_trading_day(d):
    return d.weekday() < 5 and d not in HOLIDAYS


def next_trading_day(d, n=1):
    while n > 0:
        d += dt.timedelta(days=1)
        if is_trading_day(d):
            n -= 1
    return d


def add_trading_days(d, n):
    """d counts as day 0 when it is a trading day."""
    if not is_trading_day(d):
        d = next_trading_day(d)
    return next_trading_day(d, n) if n > 0 else d


def fmt_day(d):
    return d.strftime("%a ") + str(d.day) + d.strftime(" %b")


def status_at(now):
    return M.session_status(now)


def flat_by_str(day):
    return M.flat_by(day).strftime("%H:%M")


# ----------------------------------------------------------------------------- data

def fetch(raw, name, kind, code, res, days, cb, offline):
    path = os.path.join(raw, "%s_%s.json" % (name.replace("&", "_and_"), res))
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    if offline:
        raise SystemExit("missing raw file %s (run without --offline)" % path)
    now = int(time.time())
    url = MC.format(kind=kind, sym=urllib.parse.quote(code, safe=""), res=res,
                    fr=now - days * 86400, to=now + 86400, cb=cb)
    ctx = ssl.create_default_context(cafile=os.path.join(ROOT, "cacert.pem"))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json",
                                               "Referer": "https://www.moneycontrol.com/"})
    with urllib.request.urlopen(req, context=ctx, timeout=25) as r:
        data = json.loads(r.read())
    if data.get("s") != "ok":
        raise RuntimeError("%s %s: %s" % (name, res, data))
    os.makedirs(raw, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f)
    time.sleep(0.4)
    return data


class Bars:
    """Parallel OHLCV lists. t = bar start, epoch seconds UTC."""

    def __init__(self, t, o, h, l, c, v):
        self.t, self.o, self.h, self.l, self.c, self.v = t, o, h, l, c, v

    def __len__(self):
        return len(self.t)

    def ist(self, i):
        return dt.datetime.fromtimestamp(self.t[i], IST)

    def date(self, i):
        return self.ist(i).date()

    def cut(self, n):
        return Bars(self.t[:n], self.o[:n], self.h[:n], self.l[:n], self.c[:n], self.v[:n])


def intraday_bars(d, sym):
    """5-minute bars inside 09:15-15:25 (bar start) on trading days; the 15:30 closing-auction print is
    dropped (Moneycontrol stamps bar starts), and so are a stock-with-derivatives' 15:15-15:25 auction
    placeholders while the first closing-auction rules applied (DESIGN.md section 4.4). Negative volume
    corrections clamp to 0."""
    keep = Bars([], [], [], [], [], [])
    fo = SY.is_fo(sym)
    for i, t in enumerate(d["t"]):
        x = dt.datetime.fromtimestamp(t, IST)
        if not is_trading_day(x.date()) or not (dt.time(9, 15) <= x.time() < M.continuous_end(x.date(), fo)):
            continue
        keep.t.append(t); keep.o.append(d["o"][i]); keep.h.append(d["h"][i]); keep.l.append(d["l"][i])
        keep.c.append(d["c"][i]); keep.v.append(max(0, int(d["v"][i] or 0)))
    return keep


def closing_print(d, day):
    for i, t in enumerate(d["t"]):
        x = dt.datetime.fromtimestamp(t, IST)
        if x.date() == day and x.time() == dt.time(15, 30):
            return d["c"][i]
    return None


def daily_bars(d1, d5, sym, until=None):
    """Daily bars stamped 09:15 IST of the session. Sessions that the daily feed has not published yet
    are built from the 5-minute bars (close = the 15:30 closing print). until=(date, time) builds a
    partial bar for that session up to and including the bar starting at that time."""
    out = Bars([], [], [], [], [], [])
    for i, t in enumerate(d1["t"]):
        day = dt.datetime.fromtimestamp(t, IST).date()
        if not is_trading_day(day) or (until and day >= until[0]):
            continue
        out.t.append(int(dt.datetime.combine(day, dt.time(9, 15), IST).timestamp()))
        out.o.append(d1["o"][i]); out.h.append(d1["h"][i]); out.l.append(d1["l"][i])
        out.c.append(d1["c"][i]); out.v.append(int(d1["v"][i] or 0))
    ib = intraday_bars(d5, sym)
    sessions = {}
    for i in range(len(ib)):
        sessions.setdefault(ib.date(i), []).append(i)
    last = out.date(len(out) - 1)
    for day in sorted(sessions):
        if day <= last:
            continue
        idx = sessions[day]
        if until and day == until[0]:
            idx = [i for i in idx if ib.ist(i).time() <= until[1]]
        elif (dt.datetime.combine(day, ib.ist(idx[-1]).time()) + dt.timedelta(minutes=5)).time() \
                != M.continuous_end(day, SY.is_fo(sym)):
            continue  # incomplete session in the feed
        if not idx:
            continue
        close = ib.c[idx[-1]]
        if not until or day != until[0]:
            close = closing_print(d5, day) or close
        vol = sum(int(d5["v"][j]) for j, t in enumerate(d5["t"])
                  if dt.datetime.fromtimestamp(t, IST).date() == day
                  and (not until or day != until[0] or dt.datetime.fromtimestamp(t, IST).time() <= until[1]))
        out.t.append(int(dt.datetime.combine(day, dt.time(9, 15), IST).timestamp()))
        out.o.append(ib.o[idx[0]]); out.h.append(max(ib.h[i] for i in idx))
        out.l.append(min(ib.l[i] for i in idx)); out.c.append(close); out.v.append(max(0, vol))
    return out


# ----------------------------------------------------------------------------- indicators

def ema(vals, n):
    out = [None] * len(vals)
    if len(vals) < n:
        return out
    s = sum(vals[:n]) / n
    out[n - 1] = s
    a = 2.0 / (n + 1)
    for i in range(n, len(vals)):
        s = vals[i] * a + s * (1 - a)
        out[i] = s
    return out


def wilder(vals, n):
    out = [None] * len(vals)
    if len(vals) <= n:
        return out
    s = sum(vals[1:n + 1]) / n
    out[n] = s
    for i in range(n + 1, len(vals)):
        s = (s * (n - 1) + vals[i]) / n
        out[i] = s
    return out


def indicators(b):
    c = b.c
    tr = [b.h[0] - b.l[0]] + [max(b.h[i] - b.l[i], abs(b.h[i] - c[i - 1]), abs(b.l[i] - c[i - 1]))
                              for i in range(1, len(b))]
    up = [0.0] + [max(c[i] - c[i - 1], 0) for i in range(1, len(b))]
    dn = [0.0] + [max(c[i - 1] - c[i], 0) for i in range(1, len(b))]
    ag, al = wilder(up, 14), wilder(dn, 14)
    rsi = [None if g is None else (100.0 if not l_ else 100 - 100 / (1 + g / l_)) for g, l_ in zip(ag, al)]
    e12, e26 = ema(c, 12), ema(c, 26)
    macd = [None if a is None or z is None else a - z for a, z in zip(e12, e26)]
    first = next(i for i, x in enumerate(macd) if x is not None)
    sig = [None] * first + ema(macd[first:], 9)
    hist = [None if m is None or s is None else m - s for m, s in zip(macd, sig)]
    pdm = [0.0] + [max(b.h[i] - b.h[i - 1], 0) if b.h[i] - b.h[i - 1] > b.l[i - 1] - b.l[i] else 0.0
                   for i in range(1, len(b))]
    ndm = [0.0] + [max(b.l[i - 1] - b.l[i], 0) if b.l[i - 1] - b.l[i] > b.h[i] - b.h[i - 1] else 0.0
                   for i in range(1, len(b))]
    atr = wilder(tr, 14)
    sp, sn = wilder(pdm, 14), wilder(ndm, 14)
    dx = []
    for a, p, n in zip(atr, sp, sn):
        if a is None or not a:
            dx.append(None)
            continue
        pdi, ndi = 100 * p / a, 100 * n / a
        dx.append(100 * abs(pdi - ndi) / (pdi + ndi) if pdi + ndi else 0.0)
    f = next(i for i, x in enumerate(dx) if x is not None)
    adx = [None] * f + wilder([0.0] + dx[f + 1:], 14)
    adx = adx[:len(b)] + [None] * (len(b) - len(adx))
    return {"e20": ema(c, 20), "e50": ema(c, 50), "e200": ema(c, 200), "atr": atr, "rsi": rsi,
            "hist": hist, "adx": adx}


def vwap(b):
    out, pv, vv, day = [], 0.0, 0.0, None
    for i in range(len(b)):
        d = b.date(i)
        if d != day:
            pv = vv = 0.0
            day = d
        tp = (b.h[i] + b.l[i] + b.c[i]) / 3
        pv += tp * b.v[i]
        vv += b.v[i]
        out.append(pv / vv if vv else tp)
    return out


# ----------------------------------------------------------------------------- ticks and money

def tick(price):
    return M.tick_size(price)


def rtick(price, mode):
    return M.round_to_tick(price, mode)


def inr(x, dec=2):
    neg = x < 0
    x = abs(x)
    s = ("%." + str(dec) + "f") % x
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + "₹" + whole + ("." + frac if frac else "")


POSITION_KEYS = ("qty", "value", "capital_used_pct", "limited_by", "product", "risk_budget", "risk_budget_source",
                 "budget_used_pct", "max_loss", "max_loss_net", "profit_at_target", "profit_at_target_net",
                 "return_on_capital_pct", "charges", "skip_reason", "limit_note", "cash_needed")


def size_position(entry, stop, target, product, entry_type="stop"):
    """costs.size_position on the prices the orders really use (costs.order_prices: the buy limit and the
    stop's limit), as nsetrader.picker sizes (DESIGN.md section 5, step 4)."""
    op = C.order_prices(entry, stop, entry_type)
    p = C.size_position(CAPITAL, op["buy_limit"], op["stop_limit"], target, product, risk_amount=RISK_AMOUNT)
    out = {k: p.get(k) for k in POSITION_KEYS}
    out.update(buy_limit=op["buy_limit"], stop_limit=op["stop_limit"],
               sized_on="the buy limit %s and the stop's limit %s (the worst prices the orders allow)"
               % (inr(op["buy_limit"]), inr(op["stop_limit"])))
    return out


def orders_block(entry, stop, target, pos, swing):
    """The Pick's "orders" (DESIGN.md section 6.1): the order prices the plan was sized on."""
    return {"entry_type": "stop", "trigger": entry, "buy_limit": pos["buy_limit"], "stop_trigger": stop,
            "stop_limit": pos["stop_limit"], "target": target, "entry_buffer_pct": 0.1, "stop_limit_gap_pct": 0.25,
            "exit_order": "gtt_oco" if swing else "one SL sell, modified to the target"}


# ----------------------------------------------------------------------------- simulation

def seed_for(sym, day):
    return zlib.crc32(("%s|%s" % (sym, day)).encode())


def daily_paths(b, upto, entry, stop, target, horizon, n=3000, seed=0, block=5, lookback=500):
    lo = max(1, upto - lookback)
    rat = [(b.o[i] / b.c[i - 1], b.h[i] / b.c[i - 1], b.l[i] / b.c[i - 1], b.c[i] / b.c[i - 1])
           for i in range(lo, upto + 1)]
    rng = random.Random(seed)
    hit_t = hit_s = 0
    bars_t, closes = [], []
    for _ in range(n):
        px = entry
        k = 0
        res = None
        while k < horizon and res is None:
            j = rng.randrange(0, len(rat) - block)
            for m in range(block):
                if k >= horizon:
                    break
                ro, rh, rl, rc = rat[j + m]
                hi, lo_, cl = px * rh, px * rl, px * rc
                k += 1
                if lo_ <= stop:
                    res = "s"
                    break
                if hi >= target:
                    res = "t"
                    bars_t.append(k)
                    break
                px = cl
        if res == "t":
            hit_t += 1
        elif res == "s":
            hit_s += 1
        else:
            closes.append(px / entry - 1)
    return hit_t / n, hit_s / n, bars_t, closes


def fill_prob(b, upto, last_close, entry, sessions=2, n=2000, seed=1):
    if entry <= last_close:
        return 1.0
    rat = [b.h[i] / b.c[i - 1] for i in range(max(1, upto - 500), upto + 1)]
    rc = [b.c[i] / b.c[i - 1] for i in range(max(1, upto - 500), upto + 1)]
    rng = random.Random(seed)
    ok = 0
    for _ in range(n):
        px = last_close
        for _s in range(sessions):
            j = rng.randrange(len(rat))
            if px * rat[j] >= entry:
                ok += 1
                break
            px *= rc[j]
    return ok / n


def slot_of(t):
    return (t.hour * 60 + t.minute - 555) // 5


def slot_table(b, before_day, sessions=60):
    """Per-slot ratios (o,h,l,c vs prior bar close) from past sessions (slot = 5-minute bar since 09:15).
    Sessions with gaps in the feed still count when at least 70 of the 75 bars are there."""
    days = {}
    for i in range(1, len(b)):
        d = b.date(i)
        if d >= before_day:
            continue
        days.setdefault(d, []).append(i)
    full = [d for d in sorted(days) if len(days[d]) >= 70][-sessions:]
    table = [[] for _ in range(75)]
    for d in full:
        for i in days[d]:
            pc = b.c[i - 1]
            table[slot_of(b.ist(i).time())].append((b.o[i] / pc, b.h[i] / pc, b.l[i] / pc, b.c[i] / pc))
    return table, len(full)


def end_slot_for(day):
    """Last 5-minute slot that starts before the flat-by time (15:05 -> the 15:00 bar, slot 69)."""
    fb = M.flat_by(day)
    return slot_of(fb) - 1 if fb.minute % 5 == 0 else slot_of(fb)


def slot_paths(table, start_slot, entry, stop, target, end_slot=71, n=3000, seed=0):
    """Same-time-of-day sampling from start_slot to end_slot inclusive; anything still open exits at
    the close of end_slot (the flat-by time)."""
    rng = random.Random(seed)
    hit_t = hit_s = 0
    bars_t, closes = [], []
    for _ in range(n):
        px, res = entry, None
        for k in range(start_slot, end_slot + 1):
            if not table[k]:
                continue
            ro, rh, rl, rc = table[k][rng.randrange(len(table[k]))]
            if px * rl <= stop:
                res = "s"
                break
            if px * rh >= target:
                res = "t"
                bars_t.append(k - start_slot + 1)
                break
            px *= rc
        if res == "t":
            hit_t += 1
        elif res == "s":
            hit_s += 1
        else:
            closes.append(px / entry - 1)
    return hit_t / n, hit_s / n, bars_t, closes


def slot_fill(table, start_slot, last_close, entry, bars=6, n=2000, seed=3):
    """How often price trades through a buy-stop entry within the next few bars."""
    if entry <= last_close:
        return 1.0
    rng = random.Random(seed)
    ok = 0
    for _ in range(n):
        px = last_close
        for k in range(start_slot, min(start_slot + bars, 63)):
            if not table[k]:
                continue
            ro, rh, rl, rc = table[k][rng.randrange(len(table[k]))]
            if px * rh >= entry:
                ok += 1
                break
            px *= rc
    return ok / n


def pct_q(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    f = int(k)
    return xs[f] + (xs[min(f + 1, len(xs) - 1)] - xs[f]) * (k - f)


def realistic_pct(fn, lo=0.2, hi=25.0):
    """The target % with about 50% odds, by bisection on fn(pct) -> p_target."""
    if fn(lo) < 0.5:
        return lo
    for _ in range(14):
        mid = (lo + hi) / 2
        if fn(mid) >= 0.5:
            lo = mid
        else:
            hi = mid
    return round(lo, 1)


# ----------------------------------------------------------------------------- swing setups

SWING_LABELS = {
    "breakout_20d": "20-day breakout on volume",
    "high_52w": "52-week-high breakout",
    "pullback_ema20": "Pullback to the 20-day EMA in an uptrend",
    "bull_flag": "Bull flag after a strong run",
    "squeeze": "Volatility squeeze (inside day / NR7) in an uptrend",
    "oversold_bounce": "Oversold bounce in a long-term uptrend",
    "momentum_turn": "MACD momentum turn with ADX above 20",
}


def detect_swing(b, ind, i):
    """Setups at bar i using bars <= i only. -> list of (id, entry, stop, stop_basis, ta, ta_basis, base)."""
    if i < 252 or ind["e200"][i] is None or ind["adx"][i] is None:
        return []
    c, h, l, v = b.c, b.h, b.l, b.v
    e20, e50, e200, atr = ind["e20"][i], ind["e50"][i], ind["e200"][i], ind["atr"][i]
    avgv = sum(v[i - 20:i]) / 20
    hi20 = max(h[i - 20:i])
    hi52 = max(h[i - 251:i])
    out = []
    up = c[i] > e50 > e200
    trig = rtick(h[i] + tick(h[i]), "up")

    def ta_above(entry):
        for lb, name in ((60, "60-day high"), (251, "52-week high")):
            x = max(h[i - lb:i + 1])
            if x > entry * 1.004:
                return x, name
        return None, None

    if c[i] > hi20 and v[i] >= 1.5 * avgv and up:
        rng = hi20 - min(l[i - 20:i])
        if c[i] > hi52:
            out.append(("high_52w", trig, rtick(min(l[i - 4:i + 1]) - tick(c[i]), "down"),
                        "below the 5-day low", rtick(trig + rng, "down"), "measured move of the 20-day range", 66))
        else:
            ta, tb = ta_above(trig)
            out.append(("breakout_20d", trig, rtick(min(l[i - 4:i + 1]) - tick(c[i]), "down"),
                        "below the 5-day low", ta, tb, 62))
    if e20 > e50 > e200 and c[i] > e20 and min(l[i - 2:i + 1]) <= e20 * 1.012 and 40 <= ind["rsi"][i] <= 66:
        ta, tb = ta_above(trig)
        out.append(("pullback_ema20", trig, rtick(min(l[i - 9:i + 1]) - tick(c[i]), "down"),
                    "below the 10-day swing low", ta, tb, 60))
    pole = c[i - 5] / c[i - 15] - 1
    flag_hi, flag_lo = max(h[i - 4:i + 1]), min(l[i - 4:i + 1])
    if pole > 0.06 and (flag_hi - flag_lo) < 0.5 * (c[i - 5] - c[i - 15]) and c[i] > e20:
        entry = rtick(flag_hi + tick(flag_hi), "up")
        out.append(("bull_flag", entry, rtick(flag_lo - tick(flag_lo), "down"), "below the flag low",
                    rtick(entry + (c[i - 5] - c[i - 15]), "down"), "flagpole measured move", 61))
    rng7 = [h[k] - l[k] for k in range(i - 6, i + 1)]
    inside = h[i] <= h[i - 1] and l[i] >= l[i - 1]
    if (inside or rng7[-1] == min(rng7)) and up and c[i] > e20:
        ta, tb = ta_above(trig)
        out.append(("squeeze", trig, rtick(l[i] - tick(l[i]), "down"), "below the inside-day low", ta, tb, 57))
    if c[i] > e200 and ind["rsi"][i - 1] is not None and ind["rsi"][i - 1] < 35 and c[i] > h[i - 1]:
        ta, tb = ta_above(trig)
        out.append(("oversold_bounce", trig, rtick(min(l[i - 4:i + 1]) - tick(c[i]), "down"),
                    "below the 5-day low", ta, tb, 52))
    hp = ind["hist"]
    if hp[i] > 0 and (hp[i - 1] <= 0 or hp[i - 2] <= 0) and ind["adx"][i] > 20 and c[i] > e50:
        ta, tb = ta_above(trig)
        out.append(("momentum_turn", trig, rtick(trig - 2 * atr, "down"), "2 x ATR below entry", ta, tb, 55))
    return out


def clamp_stop(entry, stop, atr, intraday=False):
    if intraday:
        lo_, hi_ = entry * (1 - 0.02), entry * (1 - 0.003)
    else:
        lo_, hi_ = entry - min(3 * atr, 0.10 * entry), entry - 0.5 * atr
    note = None
    if stop < lo_:
        stop, note = lo_, "widest allowed"
    elif stop > hi_:
        stop, note = hi_, "tightest allowed"
    return rtick(stop, "down"), note


def swing_analogs(b, ind, setup_id, pct, horizon, end, max_events=200):
    n = tf = sf = nf = 0
    durs = []
    dates = []
    i = 260
    while i < end - 1 and n < max_events:
        st = [s for s in detect_swing(b, ind, i) if s[0] == setup_id]
        if not st:
            i += 1
            continue
        _, entry, stop, _, _, _, _ = st[0]
        stop, _ = clamp_stop(entry, stop, ind["atr"][i])
        target = entry * (1 + pct / 100)
        fill = None
        for k in range(i + 1, min(i + 3, end + 1)):
            if b.h[k] >= entry:
                fill = k
                break
        if fill is None:
            i += 1
            continue
        res = None
        for k in range(fill, min(fill + horizon, end + 1)):
            if b.l[k] <= stop:
                res = "s"
                break
            if b.h[k] >= target:
                res = "t"
                durs.append(k - fill + 1)
                break
        if fill + horizon > end + 1 and res is None:
            break
        n += 1
        dates.append(b.date(i).isoformat())
        tf += res == "t"
        sf += res == "s"
        nf += res is None
        i += max(horizon, 3)
    return {"n": n, "target_first": tf, "stop_first": sf, "neither": nf,
            "hit_rate": round(tf / n, 2) if n else None, "bars_to_target_median": pct_q(durs, 0.5),
            "dates": dates[-12:]}


# ----------------------------------------------------------------------------- assembling picks

def load_names():
    names = {}
    path = os.path.join(HERE, "..", "..", "nsetrader", "data", "nifty100.csv")
    for p in (path, "/tmp/nsetrader-mock-raw/nifty100.csv"):
        if os.path.exists(p):
            with open(p, newline="") as f:
                for r in csv.DictReader(f):
                    names[r["Symbol"].strip() + ".NS"] = (r["Company Name"].strip(), r["Industry"].strip())
            break
    return names


def blend(sim_p, hist):
    w = min(hist["n"] / 30.0, 0.5) if hist["n"] else 0.0
    return round((1 - w) * sim_p + w * (hist["hit_rate"] or 0.0), 2), w


def ist_iso(day, t):
    return dt.datetime.combine(day, t, IST).isoformat()


def signal_rows(b, ind, i, nifty, entry, target, ta, pct, horizon, intraday=False):
    c = b.c[i]
    e20, e50, e200 = ind["e20"][i], ind["e50"][i], ind["e200"][i]
    rows = []
    order = c > e20 > e50 > e200
    rows.append({"name": "Trend", "value": ("Close > EMA20 > EMA50 > EMA200" if order else
                 "Close %s EMA50, EMA50 %s EMA200" % (">" if c > e50 else "<", ">" if e50 > e200 else "<")),
                 "ok": bool(order or (c > e50 > e200))})
    r = ind["rsi"][i]
    rows.append({"name": "Momentum", "value": "RSI(14) %.0f" % r, "ok": 45 <= r <= 72})
    a = ind["adx"][i]
    rows.append({"name": "Trend strength", "value": "ADX(14) %.0f" % a, "ok": a >= 20})
    k = bisect.bisect_right(nifty["t"], b.t[i]) - 1
    if k >= 63:
        rs = (c / b.c[i - 63] - 1) - (nifty["c"][k] / nifty["c"][k - 63] - 1)
        rows.append({"name": "Relative strength", "value": "%+.1f%% vs NIFTY 50 over 3 months" % (rs * 100),
                     "ok": rs > 0})
    avgv = sum(b.v[i - 20:i]) / 20
    rows.append({"name": "Volume", "value": "%.1f× the 20-day average" % (b.v[i] / avgv),
                 "ok": b.v[i] >= 0.9 * avgv})
    atrp = ind["atr"][i] / c * 100
    reach = atrp * math.sqrt(horizon)
    rows.append({"name": "Range", "value": "ATR %.1f%% a day; about %.1f%% over %d sessions" % (atrp, reach, horizon),
                 "ok": reach >= pct})
    if ta:
        rows.append({"name": "Room to resistance", "value": "Chart target %s is %s your target" %
                     (inr(ta), "above" if ta >= target else "below"), "ok": ta >= target})
    return rows


def finish_pick(rank, p):
    p["rank"] = rank
    return p


def fill_of(c):
    """The buy-stop's fill odds as the sample shows them (every sample entry is a buy-stop)."""
    return round(c["p_fill"], 2) if c.get("p_fill") is not None else None


def rank_score(c):
    """nsetrader.picker's rank_score: p_hit x (0.75 + 0.25 x p_fill)."""
    pf = fill_of(c)
    return round(c["p_hit"] * (0.75 + 0.25 * (1.0 if pf is None else pf)), 4)


def eligibility(c):
    """(eligible, reason), worded as nsetrader.picker._eligibility words it: the best pick needs a positive
    average outcome (ev_r > 0), reward:risk of at least 1.0 and at least MIN_P_HIT odds of the target first
    counting the fill (p_hit x p_fill: a buy-stop's simulated paths start filled)."""
    why = []
    if c["rr"] < 1.0 - 1e-9:
        why.append("reward:risk %.2f is below the 1.0 minimum" % c["rr"])
    if c["ev_r"] <= 0:
        why.append("the average simulated outcome is %.2f R, not positive" % c["ev_r"])
    pf = fill_of(c)
    p_all = c["p_hit"] * (1.0 if pf is None else pf)
    if p_all < MIN_P_HIT:
        if pf is None:
            why.append("the chance of the target first is under %d%% (%.1f%%)" % (round(MIN_P_HIT * 100), p_all * 100))
        else:
            why.append("the chance of the target first counting the fill is under %d%% (%.1f%%: %d%% if filled x %d%% "
                       "fill)" % (round(MIN_P_HIT * 100), p_all * 100, round(c["p_hit"] * 100), round(pf * 100)))
    if not why:
        return True, None
    return False, "Not eligible for the best pick: " + "; ".join(why) + "."


def choose(cands, top=5):
    """-> (candidates to show, has_best), ordered as nsetrader.picker orders them: the eligible candidates
    by rank_score (p_hit x (0.75 + 0.25 x p_fill)), then ev_r; then the others closest first (by ev_r);
    without an eligible one, the closest top - 1."""
    good = sorted([c for c in cands if eligibility(c)[0]], key=lambda c: (-rank_score(c), -c["ev_r"]))
    bad = sorted([c for c in cands if not eligibility(c)[0]], key=lambda c: -c["ev_r"])
    if good:
        return (good + bad)[:top], True
    return bad[:max(1, top - 1)], False


def mark(pick, c):
    pick["eligible"], pick["ineligible_reason"] = eligibility(c)
    return pick


def build_swing(data, nifty, names, pct, period, horizon, now, exclude=(), top=5):
    start = next_trading_day(now.date()) if not is_trading_day(now.date()) or now.time() >= dt.time(15, 30) \
        else now.date()
    end = add_trading_days(start, horizon - 1)
    cands, counts = [], {"universe": len(data), "with_data": 0, "liquid": 0, "with_setup": 0, "simulated": 0}
    for sym, (b, ind) in sorted(data.items()):
        i = len(b) - 1
        if b.date(i) != D_LAST or len(b) < 120:
            continue
        counts["with_data"] += 1
        tv = sorted(b.c[k] * b.v[k] for k in range(i - 19, i + 1))[10] / 1e7
        if b.c[i] < 50 or tv < 10:
            continue
        counts["liquid"] += 1
        setups = detect_swing(b, ind, i)
        if not setups or sym in exclude:
            continue
        counts["with_setup"] += 1
        atr = ind["atr"][i]
        best = None
        for sid, entry, stop, basis, ta, tb, base in setups:
            stop, note = clamp_stop(entry, stop, atr)
            if note:
                basis = "%s (%s: %s)" % (basis, note, "3 x ATR" if note.startswith("wide") else "0.5 x ATR")
            target = rtick(entry * (1 + pct / 100), "down")
            score = base
            score += 10 if b.c[i] > ind["e20"][i] > ind["e50"][i] > ind["e200"][i] else 0
            score += 5 if ind["adx"][i] > 25 else 0
            score += 6 if ta and ta >= target else 0
            score += 8 if atr / b.c[i] * 100 * math.sqrt(horizon) >= pct else 0
            score += min(6, max(0, (b.v[i] / (sum(b.v[i - 20:i]) / 20) - 1) * 10))
            if best is None or score > best["score"]:
                best = {"sid": sid, "entry": entry, "stop": stop, "basis": basis, "ta": ta, "tb": tb,
                        "score": round(min(score, 100)), "target": target}
        cands.append((sym, b, ind, best, tv))
    cands.sort(key=lambda x: -x[3]["score"])
    picks = []
    for sym, b, ind, s, tv in cands[:30]:
        counts["simulated"] += 1
        i = len(b) - 1
        seed = seed_for(sym, D_LAST)
        pt, ps, bt, closes = daily_paths(b, i, s["entry"], s["stop"], s["target"], horizon, seed=seed)
        hist = swing_analogs(b, ind, s["sid"], pct, horizon, i)
        p_hit, w = blend(pt, hist)
        p_stop = round((1 - w) * ps + w * (hist["stop_first"] / hist["n"] if hist["n"] else ps), 2)
        p_neither = round(max(0.0, 1 - p_hit - p_stop), 2)
        rr = round((s["target"] - s["entry"]) / (s["entry"] - s["stop"]), 2)
        mean_close_r = (sum(closes) / len(closes) * s["entry"] / (s["entry"] - s["stop"])) if closes else 0
        ev_r = round(p_hit * rr - p_stop + p_neither * mean_close_r, 2)
        picks.append(dict(sym=sym, b=b, ind=ind, s=s, tv=tv, pt=pt, ps=ps, bt=bt, hist=hist, p_hit=p_hit,
                          p_stop=p_stop, p_neither=p_neither, rr=rr, ev_r=ev_r, seed=seed,
                          p_fill=fill_prob(b, i, b.c[i], s["entry"], seed=seed + 7)))
    picks.sort(key=lambda p: (-p["p_hit"], -p["ev_r"], -p["s"]["score"], -p["tv"]))
    chosen, has_best = choose(picks, top)
    out = [mark(swing_pick(rank, p, nifty, names, pct, period, horizon, start, end), p)
           for rank, p in enumerate(chosen, 1)]
    return out, counts, start, end, has_best


def swing_pick(rank, p, nifty, names, pct, period, horizon, start, end):
    b, ind, s, sym = p["b"], p["ind"], p["s"], p["sym"]
    i = len(b) - 1
    last = b.c[i]
    entry, stop, target = s["entry"], s["stop"], s["target"]
    p_fill = fill_of(p)
    bt = p["bt"]
    med = pct_q(bt, 0.5)
    if med is not None and p["hist"]["bars_to_target_median"]:
        med = (med + p["hist"]["bars_to_target_median"]) / 2
    if p["p_hit"] < 0.2 or med is None:
        long_t, long_s, long_bt, _ = daily_paths(b, i, entry, stop, target, horizon * 3, n=1500, seed=p["seed"])
        med = pct_q(long_bt, 0.5) or horizon * 3
        q1, q3 = pct_q(long_bt, 0.25) or med, pct_q(long_bt, 0.75) or med
        likely = False
    else:
        q1, q3 = pct_q(bt, 0.25), pct_q(bt, 0.75)
        likely = True
    m, a, z = max(1, round(med)), max(1, math.floor(q1)), max(1, math.ceil(q3))
    a, z = min(a, m), max(z, m)
    eta = add_trading_days(start, m - 1)
    valid = add_trading_days(start, 1)
    rp = realistic_pct(lambda x: daily_paths(b, i, entry, stop, entry * (1 + x / 100), horizon, n=600,
                                             seed=p["seed"])[0])
    name, industry = names.get(sym, (sym[:-3], ""))
    reasons = reasons_swing(s, b, ind, i, p)
    warnings = []
    if p["rr"] < 1.0:
        warnings.append("Reward:risk is %.2f, below 1.0: the stop is further away than the target." % p["rr"])
    if entry > last:
        warnings.append("Entry %s is above the last close %s: it only fills if price trades through it by %s."
                        % (inr(entry), inr(last), fmt_day(valid)))
    if not likely:
        warnings.append("Unlikely within %s: the typical time to reach the target is about %d sessions."
                        % (period_label(period, horizon), m))
    if pct > rp + 0.05:
        warnings.append("Your %g%% is above what this stock usually does in %d sessions (about %.1f%%)."
                        % (pct, horizon, rp))
    pos = size_position(entry, stop, target, "CNC")
    return {
        "rank": rank, "symbol": sym, "name": name, "industry": industry,
        "last_price": last, "last_time": ist_iso(b.date(i), dt.time(15, 30)),
        "setup": {"id": s["sid"], "label": SWING_LABELS[s["sid"]], "score": s["score"]},
        "entry": {"type": "stop", "price": entry, "zone": None, "valid_until": valid.isoformat(),
                  "instruction": "Buy above %s (SL buy, CNC: trigger %s, limit %s), valid until %s"
                                 % (inr(entry), inr(entry), inr(pos["buy_limit"]), fmt_day(valid)),
                  "trigger": entry, "qty": pos["qty"], "limit": pos["buy_limit"]},
        "stop": {"price": stop, "pct": round((stop / entry - 1) * 100, 2), "basis": s["basis"]},
        "target": {"price": target, "pct": round((target / entry - 1) * 100, 2),
                   "basis": "your %g%% target" % pct, "ta_target": s["ta"], "ta_basis": s["tb"]},
        "reward_risk": p["rr"],
        "probability": {"target_first": p["p_hit"], "stop_first": p["p_stop"], "neither": p["p_neither"],
                        "p_fill": p_fill, "conditional_on_fill": True,
                        "target_first_overall": round(p["p_hit"] * p_fill, 4),
                        "method": "3,000 simulated paths from 2 years of daily bars, blended with %d past setups; "
                                  "the odds assume the buy-stop has filled: it fills on about %d%% of simulated paths"
                                  % (p["hist"]["n"], round(p_fill * 100)),
                        "history": {k: p["hist"][k] for k in ("n", "target_first", "stop_first", "neither",
                                                              "hit_rate")}},
        "duration": {"median": m, "p25": a, "p75": z, "unit": "sessions",
                     "label": "about %d session%s (%d to %d)" % (m, "" if m == 1 else "s", a, z) if a != z
                     else "about %d session%s" % (m, "" if m == 1 else "s"),
                     "eta": eta.isoformat(), "eta_label": "by " + fmt_day(eta), "likely_within_period": likely},
        "position": pos,
        "orders": orders_block(entry, stop, target, pos, swing=True),
        "exit_plan": exit_plan(sym, entry, stop, target, pos, intraday=False, valid=valid, end=end),
        "signals": signal_rows(b, ind, i, nifty, entry, target, s["ta"], pct, horizon),
        "reasons": reasons,
        "warnings": warnings,
        "realistic_target_pct": rp,
        "scores": {"rank_score": rank_score(p),
                   "setup": s["score"], "p_hit": p["p_hit"], "ev_r": p["ev_r"], "liquidity_cr": round(p["tv"], 1)},
        "chart": {"interval": "1d", "levels": {"entry": entry, "stop": stop, "target": target,
                                               "ta_target": s["ta"]}},
    }


def breakeven(entry, stop, target):
    """The breakeven trigger, as nsetrader.picker._breakeven: +1R, or halfway to the target when the
    target is closer than 1.2R (so the rule can trigger before the target)."""
    r = entry - stop
    if (target - entry) / r > 1.2:
        return rtick(entry + r, "up"), "+1R"
    return rtick(entry + (target - entry) / 2.0, "up"), "halfway to the target"


def exit_plan(sym, entry, stop, target, pos, intraday, fb=None, day=None, next_session=False, valid=None, end=None):
    """DESIGN.md section 6.1 exit_plan, worded exactly as nsetrader.picker._exit_plan words it for a buy-stop
    entry: target, stop, time exit, the breakeven/trailing rule and numbered plain-language steps. One exit
    order per position (docs/research/brokers-india.md): intraday ONE SL sell, modified into the target or
    the flat-by sell; swing ONE GTT OCO. No SL-M."""
    be, be_word = breakeven(entry, stop, target)
    qty = pos["qty"]
    lim, slim = pos["buy_limit"], pos["stop_limit"]
    word = "share" if qty == 1 else "shares"
    n = C._int_in(qty)
    worst = ("Worst case at the stop: about %s including charges if you buy at the limit %s and the stop fills at "
             "its limit %s (%s%% of your %s risk budget); a gap through the stop can lose more"
             % (inr(pos["max_loss_net"], 0), inr(lim), inr(slim), pct_txt(pos["budget_used_pct"]),
                inr(pos["risk_budget"], 0)))
    best = ("Best case at the target: about %s profit after charges (%s%% on your %s capital)"
            % (inr(pos["profit_at_target_net"], 0), pct_txt(pos["return_on_capital_pct"]), inr(CAPITAL, 0)))
    if intraday:
        time_at = "%s %s" % (day.isoformat(), fb)
        time_action = ("Exit everything by %s IST: modify the stop order into a marketable LIMIT sell (or sell at "
                       "market) for whatever is still open, target or not; an MIS trade is never carried overnight"
                       % fb)
        trail = ("When price reaches %s (%s), modify the stop order up to the entry %s; after that trail it "
                 "under the low of the last completed 15-minute bar" % (inr(be), be_word, inr(entry)))
        target_action = ("Sell all at %s: when price gets there, modify the stop order into a LIMIT sell at %s (one "
                         "exit order, never two)" % (inr(target), inr(target)))
        stop_action = ("Stop-loss sell at %s (SL order, limit %s), placed right after the buy fills; it is the only "
                       "exit order" % (inr(stop), inr(slim)))
        place = ("Right after the fill, place ONE stop-loss order: an SL sell for all %s %s, trigger %s, limit %s. It "
                 "is the only exit order: when price reaches the target %s, modify it into a LIMIT sell at %s. Never "
                 "place a separate target sell (if one filled, the other could open a short MIS position), and "
                 "cancel the stop if you exit any other way" % (n, word, inr(stop), inr(slim), inr(target),
                                                                inr(target)))
        if next_session:
            wait = "On %s wait for the 09:15-09:30 opening range; do not buy before 09:30 IST" % fmt_day(day)
            buy = ("Buy %s %s of %s (MIS, intraday) only if price trades above %s (or above the opening-range high, "
                   "whichever is higher) between 09:30 and 14:30 IST: an SL buy with its limit 0.1%% above the "
                   "trigger (%s for %s); otherwise skip the trade" % (n, word, sym, inr(entry), inr(lim), inr(entry)))
            confirm = ("After 09:30 confirm the levels: the entry is the higher of %s and one tick above the 09:15-09:30 "
                       "high; the stop is one tick below the 09:15-09:30 midpoint, kept 0.3%% to 2%% below that "
                       "entry; then re-size so the loss at the stop's limit including charges stays within your %s "
                       "budget (re-run the pick after 09:30 for the confirmed numbers)"
                       % (inr(entry), inr(pos["risk_budget"], 0)))
            steps = [wait, buy, confirm, place, worst, best, trail, time_action]
        else:
            until = str(valid)[11:16] if valid and len(str(valid)) > 10 else "14:30"
            buy = ("Buy %s %s of %s (MIS, intraday) only if price trades above %s before %s IST today: an SL buy "
                   "with trigger %s and limit %s; otherwise cancel it and skip the trade"
                   % (n, word, sym, inr(entry), until, inr(entry), inr(lim)))
            steps = [buy, place, worst, best, trail, time_action]
    else:
        efb = flat_by_str(end)
        time_at = "%s %s" % (end.isoformat(), efb)
        time_action = ("If neither has hit by the close of %s, sell at market (by %s IST) and cancel the GTT"
                       % (fmt_day(end), efb))
        trail = ("When price reaches %s (%s), modify the GTT's stop leg up to the entry %s; after that trail it "
                 "under the previous session's low" % (inr(be), be_word, inr(entry)))
        buy = ("Buy %s %s of %s (CNC, delivery) only if price trades above %s by %s: an SL buy with trigger %s "
               "and limit %s, so a gap above %s does not fill; otherwise skip the trade"
               % (n, word, sym, inr(entry), fmt_day(valid), inr(entry), inr(lim), inr(lim)))
        place = ("Right after the fill, place ONE GTT OCO sell order for the %s %s: stop leg trigger %s (limit %s) and "
                 "target leg %s. It holds both exits across sessions and cancels the other leg when one fills; "
                 "never add a second sell order for the same shares" % (n, word, inr(stop), inr(slim), inr(target)))
        steps = [buy, place, worst, best, trail, time_action]
        target_action = "Sell all at %s (the GTT OCO target leg)" % inr(target)
        stop_action = ("Stop-loss sell at %s, limit %s (the GTT OCO stop leg), placed right after the buy fills"
                       % (inr(stop), inr(slim)))
    return {"target": {"price": target, "action": target_action}, "stop": {"price": stop, "action": stop_action},
            "time_exit": {"at": time_at, "action": time_action}, "trail": trail, "breakeven_at": be, "steps": steps}


def trim(x):
    s = "%.1f" % x
    return s[:-2] if s.endswith(".0") else s


def pct_txt(x):
    """As nsetrader.picker._pct_txt: up to 2 decimals, trailing zeros dropped."""
    return ("%.2f" % float(x)).rstrip("0").rstrip(".")


def reasons_swing(s, b, ind, i, p):
    c = b.c[i]
    r = []
    sid = s["sid"]
    if sid == "pullback_ema20":
        r.append("In an uptrend (EMA20 above EMA50 above EMA200) and pulled back to the 20-day EMA "
                 "(%s) without breaking it." % inr(ind["e20"][i]))
    elif sid in ("breakout_20d", "high_52w"):
        r.append("Closed above its %s high on %.1f× normal volume." %
                 ("52-week" if sid == "high_52w" else "20-day", b.v[i] / (sum(b.v[i - 20:i]) / 20)))
    elif sid == "bull_flag":
        r.append("Ran %.1f%% in two weeks, then paused in a tight flag above the 20-day EMA."
                 % ((b.c[i - 5] / b.c[i - 15] - 1) * 100))
    elif sid == "squeeze":
        r.append("Range contracted to the narrowest in 7 sessions while the trend stays up: a squeeze often "
                 "precedes a move.")
    elif sid == "momentum_turn":
        r.append("MACD histogram turned positive with ADX %.0f, so the trend has strength." % ind["adx"][i])
    elif sid == "oversold_bounce":
        r.append("Bounced from oversold (RSI below 35) while staying above the 200-day EMA.")
    r.append("The entry needs a trade above %s, today's high, so it waits for buyers to show up." %
             inr(b.h[i]))
    h = p["hist"]
    if h["n"]:
        r.append("This setup appeared %d times on this stock in the last ~2 years; %d reached the same %% "
                 "target first." % (h["n"], h["target_first"]))
    if s["ta"]:
        r.append("The chart's own target, %s (%s), %s." % (
            inr(s["ta"]), s["tb"], "leaves room above your target" if s["ta"] >= s["target"] else
            "sits below your target, so the last stretch meets resistance"))
    return r


def period_label(period, horizon):
    return {"2d": "2 days", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months"}.get(
        period, "%d sessions" % horizon)


def horizon_label(period, horizon):
    return "%s (%d session%s)" % (period_label(period, horizon), horizon, "" if horizon == 1 else "s") \
        if period in ("2d", "1w", "2w", "1m", "3m") else "%d sessions" % horizon


def regime_block(nifty_b, i):
    ind = {"e20": ema(nifty_b.c, 20), "e50": ema(nifty_b.c, 50), "e200": ema(nifty_b.c, 200)}
    c = nifty_b.c[i]
    a20, a50, a200 = c > ind["e20"][i], c > ind["e50"][i], c > ind["e200"][i]
    trend = "up" if a50 and a200 and ind["e50"][i] > ind["e200"][i] else "down" if not a50 and not a200 \
        else "sideways"
    note = {"up": "NIFTY 50 is above its 50- and 200-day EMAs: long setups have the wind behind them.",
            "sideways": "NIFTY 50 is mixed against its EMAs: expect more false breakouts than usual.",
            "down": "NIFTY 50 is below its 50- and 200-day EMAs: long setups work less often; scores are lowered."
            }[trend]
    if trend == "up" and not a20:
        note = "NIFTY 50 is above its 50- and 200-day EMAs but slipped under the 20-day EMA: the trend is up, " \
               "the short term is soft."
    return {"index": "NIFTY 50", "trend": trend, "close": round(c, 2), "above_ema20": a20, "above_ema50": a50,
            "above_ema200": a200, "note": note}


# ----------------------------------------------------------------------------- intraday

INTRA_LABELS = {
    "orb_breakout": "Opening-range breakout (09:15-09:30 high) on volume",
    "pdh_breakout": "Previous-day-high breakout above VWAP",
    "vwap_reclaim": "VWAP pullback and reclaim in an uptrend",
    "gap_and_go": "Gap-and-go holding above the opening range",
}


def session_idx(b, day):
    return [i for i in range(len(b)) if b.date(i) == day]


def detect_intraday(b, idx, k, prev, vw):
    """Setups at session bar k (index into idx) using bars <= k. prev = previous daily bar dict."""
    if k < 4:
        return []
    o3 = idx[:3]
    orh, orl = max(b.h[i] for i in o3), min(b.l[i] for i in o3)
    orv = sum(b.v[i] for i in o3) / 3
    i = idx[k]
    c = b.c[i]
    out = []
    trig = rtick(b.h[i] + tick(b.h[i]), "up")
    mid = (orh + orl) / 2
    closes_above = [j for j in idx[3:k + 1] if b.c[j] > orh and b.v[j] >= 1.2 * orv]
    if closes_above and closes_above[0] >= idx[max(3, k - 5)] and c > orh and c > vw[i]:
        out.append(("orb_breakout", trig, mid, "opening-range midpoint", 64))
    if c > prev["h"] and c > vw[i] and any(b.c[j] <= prev["h"] for j in idx[max(0, k - 3):k]):
        out.append(("pdh_breakout", trig, rtick(prev["h"] - 0.6 * (b.h[i] - b.l[i]) - tick(c), "down"),
                    "below the previous day's high", 60))
    gap = b.o[idx[0]] / prev["c"] - 1
    if gap >= 0.01 and c > orh and min(b.l[j] for j in idx[3:k + 1]) > orl and c > vw[i]:
        out.append(("gap_and_go", trig, rtick(vw[i] - tick(c), "down"), "below VWAP", 58))
    below = [j for j in idx[max(0, k - 4):k] if b.l[j] < vw[j]]
    if below and prev.get("up") and c > vw[i] and b.c[idx[k - 1]] <= vw[idx[k - 1]] * 1.002:
        out.append(("vwap_reclaim", trig, rtick(min(b.l[j] for j in idx[max(0, k - 4):k + 1]) - tick(c), "down"),
                    "below the pullback low", 56))
    return out


def build_intraday(sym_data, names, pct, now, last_bar, top=5, exclude=()):
    day = now.date()
    counts = {"universe": len(sym_data), "with_data": 0, "liquid": 0, "with_setup": 0, "simulated": 0}
    cands = []
    for sym, (b5, d1) in sorted(sym_data.items()):
        idx = [i for i in session_idx(b5, day) if b5.ist(i).time() <= last_bar]
        if len(idx) < 6:
            continue
        counts["with_data"] += 1
        j = len(d1) - 1
        while d1.date(j) >= day:
            j -= 1
        tv = sorted(d1.c[k] * d1.v[k] for k in range(j - 19, j + 1))[10] / 1e7
        if tv < 25:
            continue
        counts["liquid"] += 1
        e50 = ema(d1.c[:j + 1], 50)[j]
        prev = {"h": d1.h[j], "l": d1.l[j], "c": d1.c[j], "up": bool(e50 and d1.c[j] > e50)}
        vw = vwap(b5)
        st = detect_intraday(b5, idx, len(idx) - 1, prev, vw)
        if not st or sym in exclude:
            continue
        counts["with_setup"] += 1
        cands.append((sym, b5, d1, j, idx, st, prev, vw, tv))
    picks = []
    for sym, b5, d1, j, idx, st, prev, vw, tv in cands[:30]:
        counts["simulated"] += 1
        table, nsess = slot_table(b5, day)
        start_slot = slot_of(b5.ist(idx[-1]).time()) + 1
        hi5 = max(b5.h[x] for x in range(len(b5)) if b5.date(x) < day and b5.date(x) >= sorted(
            {b5.date(y) for y in range(len(b5)) if b5.date(y) < day})[-5])
        best = None
        for sid, entry, stop, basis, base in st:
            stop, note = clamp_stop(entry, stop, None, intraday=True)
            if note:
                basis = "%s (%s: %s)" % (basis, note, "2% of entry" if note.startswith("wide") else "0.3% of entry")
            target = rtick(entry * (1 + pct / 100), "down")
            seed = seed_for(sym, day) + start_slot
            pt, ps, bt, closes = slot_paths(table, start_slot, entry, stop, target, end_slot=end_slot_for(day),
                                            seed=seed)
            hist = intraday_analogs(b5, d1, sid, pct, day)
            p_hit, w = blend(pt, hist)
            p_stop = round((1 - w) * ps + w * (hist["stop_first"] / hist["n"] if hist["n"] else ps), 2)
            rr = round((target - entry) / (entry - stop), 2)
            mcr = (sum(closes) / len(closes) * entry / (entry - stop)) if closes else 0
            p_ne = round(max(0, 1 - p_hit - p_stop), 2)
            ev = round(p_hit * rr - p_stop + p_ne * mcr, 2)
            cand = dict(sym=sym, b=b5, d1=d1, j=j, idx=idx, sid=sid, entry=entry, stop=stop, basis=basis,
                        target=target, base=base, pt=pt, ps=ps, bt=bt, hist=hist, p_hit=p_hit, p_stop=p_stop,
                        p_neither=p_ne, rr=rr, ev_r=ev, seed=seed, tv=tv, table=table, nsess=nsess,
                        start_slot=start_slot, prev=prev, vw=vw,
                        p_fill=slot_fill(table, start_slot, b5.c[idx[-1]], entry, seed=seed + 11),
                        ta=hi5 if hi5 > target else None, ta_basis="5-session high" if hi5 > target else None)
            if best is None or (cand["p_hit"], cand["ev_r"]) > (best["p_hit"], best["ev_r"]):
                best = cand
        picks.append(best)
    picks.sort(key=lambda p: (-p["p_hit"], -p["ev_r"], -p["base"], -p["tv"]))
    return choose(picks, top), counts


def intraday_analogs(b5, d1, sid, pct, before_day, max_events=200):
    days = {}
    for i in range(len(b5)):
        d = b5.date(i)
        if d < before_day:
            days.setdefault(d, []).append(i)
    vw = vwap(b5)
    dmap = {d1.date(k): k for k in range(len(d1))}
    e50d = ema(d1.c, 50)
    n = tf = sf = nf = 0
    durs = []
    for d in sorted(days):
        idx = [x for x in days[d] if b5.ist(x).time() < M.flat_by(d)]
        if len(idx) < 64:
            continue
        k_prev = None
        for dd in sorted(dmap):
            if dd < d:
                k_prev = dmap[dd]
        if k_prev is None:
            continue
        prev = {"h": d1.h[k_prev], "l": d1.l[k_prev], "c": d1.c[k_prev], "up": bool(
            e50d[k_prev] and d1.c[k_prev] > e50d[k_prev])}
        for k in range(4, len(idx)):
            if b5.ist(idx[k]).time() > dt.time(14, 25):  # entries by 14:30
                break
            st = [s for s in detect_intraday(b5, idx, k, prev, vw) if s[0] == sid]
            if not st:
                continue
            _, entry, stop, _, _ = st[0]
            stop, _ = clamp_stop(entry, stop, None, intraday=True)
            target = entry * (1 + pct / 100)
            fill = None
            for m in range(k + 1, min(k + 7, len(idx))):
                if b5.h[idx[m]] >= entry:
                    fill = m
                    break
            if fill is None:
                continue
            res = None
            for m in range(fill, len(idx)):
                if b5.l[idx[m]] <= stop:
                    res = "s"
                    break
                if b5.h[idx[m]] >= target:
                    res = "t"
                    durs.append(m - fill + 1)
                    break
            n += 1
            tf += res == "t"
            sf += res == "s"
            nf += res is None
            break  # one event per session
        if n >= max_events:
            break
    return {"n": n, "target_first": tf, "stop_first": sf, "neither": nf,
            "hit_rate": round(tf / n, 2) if n else None, "bars_to_target_median": pct_q(durs, 0.5)}


def hhmm(minutes_after, base, cap):
    t = (dt.datetime.combine(dt.date(2026, 1, 1), base) + dt.timedelta(minutes=minutes_after)).time()
    return min(t, cap).strftime("%H:%M")


def dur_label(m):
    h, mm = divmod(int(m), 60)
    return ("%dh %02dm" % (h, mm)) if h else ("%d min" % mm)


def intraday_pick(rank, p, nifty, names, pct, next_session=False, session_day=None):
    b, sym = p["b"], p["sym"]
    i = p["idx"][-1]
    entry, stop, target = p["entry"], p["stop"], p["target"]
    bt = [x * 5 for x in p["bt"]]
    start_t = dt.time(9, 30) if next_session else \
        (dt.datetime.combine(D_LAST, b.ist(i).time()) + dt.timedelta(minutes=5)).time()
    med = pct_q(bt, 0.5)
    if med is not None and p["hist"]["bars_to_target_median"]:
        med = (med + p["hist"]["bars_to_target_median"] * 5) / 2
    likely = p["p_hit"] >= 0.2 and med is not None
    if med is None:
        med = 300
    q1, q3 = pct_q(bt, 0.25) or med, pct_q(bt, 0.75) or med
    m, a, z = int(5 * round(med / 5)), int(5 * math.floor(q1 / 5)), int(5 * math.ceil(q3 / 5))
    m, a, z = max(m, 5), max(a, 5), max(z, 5)
    a, z = min(a, m), max(z, m)
    eta = hhmm(m, start_t, M.flat_by(session_day or D_LAST))
    sday = session_day or D_LAST
    rp = realistic_pct(lambda x: slot_paths(p["table"], p["start_slot"], entry, stop, entry * (1 + x / 100),
                                            end_slot=end_slot_for(sday), n=600, seed=p["seed"])[0], lo=0.1, hi=8.0)
    name, industry = names.get(sym, (sym[:-3], ""))
    d1 = p["d1"]
    j = p["j"]
    ind = indicators(d1.cut(j + 1))
    pos = size_position(entry, stop, target, "MIS")
    fb = flat_by_str(session_day or D_LAST)
    if next_session:
        p_fill = round(p.get("p_fill", 0.5), 2)
        instr = ("Buy above the higher of the 09:15-09:30 opening-range high and %s (SL buy, MIS: limit 0.1%% "
                 "above the trigger, %s for %s), after 09:30 on %s; entries until 14:30; flat by %s"
                 % (inr(entry), inr(pos["buy_limit"]), inr(entry), fmt_day(session_day), fb))
        valid = ist_iso(session_day, dt.time(14, 30))
    else:
        p_fill = round(p["p_fill"], 2)
        instr = ("Buy above %s (SL buy, MIS: trigger %s, limit %s) before 14:30 IST; flat by %s"
                 % (inr(entry), inr(entry), inr(pos["buy_limit"]), fb))
        valid = ist_iso(D_LAST, dt.time(14, 30))
    vw_now = p["vw"][i]
    signals = [
        {"name": "Trend (daily)", "value": "Close > EMA20 > EMA50" if d1.c[j] > ind["e20"][j] > ind["e50"][j]
         else "Close %s EMA50" % (">" if d1.c[j] > ind["e50"][j] else "<"),
         "ok": bool(d1.c[j] > ind["e50"][j])},
    ]
    if not next_session:
        o3 = p["idx"][:3]
        orh = max(b.h[x] for x in o3)
        signals += [
            {"name": "VWAP", "value": "Price %s above VWAP (%s)" % (inr(b.c[i]), inr(vw_now)), "ok": b.c[i] > vw_now},
            {"name": "Opening range", "value": "Above the 09:30 high %s" % inr(orh) if b.c[i] > orh
             else "Below the 09:30 high %s" % inr(orh), "ok": b.c[i] > orh},
            {"name": "Previous day", "value": "%s the previous high %s" % ("Above" if b.c[i] > p["prev"]["h"]
                                                                          else "Below", inr(p["prev"]["h"])),
             "ok": b.c[i] > p["prev"]["h"]},
            {"name": "Gap", "value": "%+.2f%% at the open" % ((b.o[p["idx"][0]] / p["prev"]["c"] - 1) * 100),
             "ok": b.o[p["idx"][0]] >= p["prev"]["c"]},
        ]
        vol_today = sum(b.v[x] for x in p["idx"])
        same = []
        for d in sorted({b.date(x) for x in range(len(b)) if b.date(x) < D_LAST})[-20:]:
            xs = [x for x in session_idx(b, d)][:len(p["idx"])]
            same.append(sum(b.v[x] for x in xs))
        rv = vol_today / (sum(same) / len(same)) if same else 1
        signals.append({"name": "Relative volume", "value": "%.1f× the usual volume by this time" % rv,
                        "ok": rv >= 1.2})
    else:
        pos_ = (d1.h[j] - d1.c[j]) / (d1.h[j] - d1.l[j]) if d1.h[j] > d1.l[j] else 0
        signals += [
            {"name": "Close", "value": "Closed %d%% below the day's high, %+.2f%% on the day" %
             (round(pos_ * 100), (d1.c[j] / d1.c[j - 1] - 1) * 100), "ok": pos_ <= 0.45},
            {"name": "Entry distance", "value": "Entry %s is %.1f%% above the close; it fills on about %d%% of "
             "days" % (inr(entry), (entry / d1.c[j] - 1) * 100, round(p["p_fill"] * 100)),
             "ok": p["p_fill"] >= 0.3},
            {"name": "Volume", "value": "%.1f× the 20-day average" % (d1.v[j] / (sum(d1.v[j - 20:j]) / 20)),
             "ok": d1.v[j] >= sum(d1.v[j - 20:j]) / 20},
        ]
    atrp = ind["atr"][j] / d1.c[j] * 100
    signals.append({"name": "Range", "value": "ATR %.1f%% a day vs your %g%%" % (atrp, pct), "ok": atrp >= pct})
    reasons = []
    lab = NEXT_LABELS[p["sid"]] if next_session else INTRA_LABELS[p["sid"]]
    if next_session:
        reasons.append({
            "next_strong_close": "Closed up and near the day's high: strength into the close often carries "
                                 "into the next open.",
            "next_inside_day": "Traded inside the previous day's range while the trend stays up: a break of "
                               "the range tends to run.",
            "next_trend_range": "Clean uptrend (close above EMA20, EMA50 and EMA200) and a daily range big "
                                "enough to cover the target in one session."}[p["sid"]])
        reasons.append("The plan waits for the first 15 minutes: no buy unless price clears both the opening-range "
                       "high and %s." % inr(entry))
    else:
        if p["sid"] == "orb_breakout":
            reasons.append("Broke the 09:15-09:30 high on volume and is holding above VWAP.")
        elif p["sid"] == "pdh_breakout":
            reasons.append("Cleared the previous day's high %s and is trading above VWAP." % inr(p["prev"]["h"]))
        elif p["sid"] == "gap_and_go":
            reasons.append("Gapped up and never lost the opening-range low: buyers held the gap.")
        else:
            reasons.append("Dipped under VWAP and reclaimed it: the intraday uptrend resumed.")
        reasons.append("Entry above %s, the last 5-minute high, so the move has to continue before you buy." %
                       inr(entry))
    h = p["hist"]
    if h["n"]:
        reasons.append("In the last %d sessions this setup fired %d times on this stock; %d hit a %g%% target "
                       "before the stop and before %s." % (p["nsess"], h["n"], h["target_first"], pct, fb))
    warnings = ["Intraday (MIS): exit everything by %s IST, target or not%s." % (
        fb, " (15:05 while the closing-auction rules run, until 4 Dec 2026)" if fb == "15:05" else "")]
    if p["rr"] < 1.0:
        warnings.append("Reward:risk is %.2f, below 1.0." % p["rr"])
    if not likely:
        warnings.append("Unlikely before %s: the target usually needs more than one session." % fb)
    if next_session:
        warnings.append("This is a plan for %s: the levels are confirmed only after the 09:30 opening range."
                        % fmt_day(session_day))
    return {
        "rank": rank, "symbol": sym, "name": name, "industry": industry,
        "last_price": d1.c[j] if next_session else b.c[i], "last_time": ist_iso(b.date(i), (dt.datetime.combine(D_LAST, b.ist(i).time())
                                                               + dt.timedelta(minutes=5)).time())
        if not next_session else ist_iso(d1.date(j), dt.time(15, 30)),
        "setup": {"id": p["sid"], "label": lab,
                  "score": min(100, p["base"] + (10 if signals[0]["ok"] else 0) + (8 if atrp >= pct else 0))},
        "entry": {"type": "stop", "price": entry, "zone": None, "valid_until": valid, "instruction": instr,
                  "trigger": entry, "qty": pos["qty"], "limit": pos["buy_limit"]},
        "stop": {"price": stop, "pct": round((stop / entry - 1) * 100, 2), "basis": p["basis"]},
        "target": {"price": target, "pct": round((target / entry - 1) * 100, 2), "basis": "your %g%% target" % pct,
                   "ta_target": p.get("ta"), "ta_basis": p.get("ta_basis")},
        "reward_risk": p["rr"],
        "probability": {"target_first": p["p_hit"], "stop_first": p["p_stop"], "neither": p["p_neither"],
                        "p_fill": p_fill, "conditional_on_fill": True,
                        "target_first_overall": round(p["p_hit"] * p_fill, 4),
                        "method": "3,000 simulated sessions from the same 5-minute slots of the last %d sessions, "
                                  "blended with %d past setups; the odds assume the buy-stop has filled: it fills on "
                                  "about %d%% of simulated paths" % (p["nsess"], h["n"], round(p_fill * 100)),
                        "history": {k: h[k] for k in ("n", "target_first", "stop_first", "neither", "hit_rate")}},
        "duration": {"median": m, "p25": a, "p75": z, "unit": "minutes",
                     "label": "about %s (%s to %s)" % (dur_label(m), dur_label(a), dur_label(z)),
                     "eta": eta, "eta_label": "by about %s IST" % eta, "likely_within_period": likely},
        "position": pos,
        "orders": orders_block(entry, stop, target, pos, swing=False),
        "exit_plan": exit_plan(sym, entry, stop, target, pos, intraday=True, fb=fb,
                               day=session_day or D_LAST, next_session=next_session, valid=valid),
        "signals": signals,
        "reasons": reasons,
        "warnings": warnings,
        "realistic_target_pct": rp,
        "scores": {"rank_score": rank_score(p),
                   "setup": p["base"], "p_hit": p["p_hit"], "ev_r": p["ev_r"], "liquidity_cr": round(p["tv"], 1)},
        "chart": {"interval": "5m", "levels": {"entry": entry, "stop": stop, "target": target,
                                               "ta_target": p.get("ta")}},
    }


NEXT_LABELS = {
    "next_strong_close": "Strong close near the high: buy the next session's breakout",
    "next_inside_day": "Inside day in an uptrend: buy the break of the range",
    "next_trend_range": "Clean uptrend with enough daily range for the target",
}


def build_next_session(data5, names, pct, session_day, exclude=(), top=5):
    """Plan for the next session from daily data. Entry for every plan: above the higher of the
    09:15-09:30 opening-range high and the previous day's high (the latter is the floor shown)."""
    counts = {"universe": len(data5), "with_data": 0, "liquid": 0, "with_setup": 0, "simulated": 0}
    picks = []
    for sym, (b5, d1) in sorted(data5.items()):
        j = len(d1) - 1
        if d1.date(j) != D_LAST:
            continue
        counts["with_data"] += 1
        tv = sorted(d1.c[k] * d1.v[k] for k in range(j - 19, j + 1))[10] / 1e7
        if tv < 25:
            continue
        counts["liquid"] += 1
        ind = indicators(d1)
        c, h, l = d1.c, d1.h, d1.l
        rng_ = h[j] - l[j]
        atrp = ind["atr"][j] / c[j] * 100
        sid = None
        if rng_ > 0 and (h[j] - c[j]) <= 0.45 * rng_ and c[j] > c[j - 1] and c[j] > ind["e200"][j]:
            sid = "next_strong_close"
        elif h[j] <= h[j - 1] and l[j] >= l[j - 1] and c[j] > ind["e50"][j] > ind["e200"][j]:
            sid = "next_inside_day"
        elif c[j] > ind["e20"][j] > ind["e50"][j] > ind["e200"][j] and atrp >= pct:
            sid = "next_trend_range"
        if not sid or sym in exclude:
            continue
        counts["with_setup"] += 1
        counts["simulated"] += 1
        entry = rtick(h[j] + tick(h[j]), "up")
        stop, _ = clamp_stop(entry, entry - 0.5 * ind["atr"][j], None, intraday=True)
        target = rtick(entry * (1 + pct / 100), "down")
        table, nsess = slot_table(b5, session_day)
        seed = seed_for(sym, session_day)
        pt, ps, bt, closes = slot_paths(table, 3, entry, stop, target, end_slot=end_slot_for(session_day), seed=seed)
        win = range(max(1, j - 250), j + 1)
        p_fill = sum(1 for k in win if h[k] / c[k - 1] >= entry / c[j]) / len(win)
        hist = {"n": 0, "target_first": 0, "stop_first": 0, "neither": 0, "hit_rate": None,
                "bars_to_target_median": None}
        rr = round((target - entry) / (entry - stop), 2)
        p_ne = round(max(0, 1 - pt - ps), 2)
        mcr = (sum(closes) / len(closes) * entry / (entry - stop)) if closes else 0
        idx = session_idx(b5, D_LAST)
        hi = max(h[j - 59:j + 1])
        picks.append(dict(sym=sym, b=b5, d1=d1, j=j, idx=idx, sid=sid, entry=entry, stop=stop,
                          basis="half a daily ATR below entry; moves to the opening-range midpoint after 09:30",
                          target=target, base={"next_strong_close": 60, "next_inside_day": 57,
                                               "next_trend_range": 54}[sid],
                          pt=pt, ps=ps, bt=bt, hist=hist, p_hit=round(pt, 2), p_stop=round(ps, 2),
                          p_neither=p_ne, rr=rr, ev_r=round(pt * rr - ps + p_ne * mcr, 2), seed=seed, tv=tv,
                          table=table, nsess=nsess, start_slot=3, prev={"h": h[j], "c": c[j]}, vw=vwap(b5),
                          p_fill=p_fill, ta=hi if hi > target else None,
                          ta_basis="60-day high" if hi > target else None))
    picks.sort(key=lambda p: (-p["p_hit"], -p["ev_r"], -p["tv"]))
    return choose(picks, top), counts


# ----------------------------------------------------------------------------- charts

def chart_doc(sym, interval, b, provider="moneycontrol", keep=None):
    ind_e = {n: ema(b.c, n) for n in (20, 50, 200)}
    vw = vwap(b) if interval != "1d" else None
    n = len(b)
    start = 0 if keep is None else max(0, n - keep)
    bars, ov = [], {"ema20": [], "ema50": [], "ema200": [], "vwap": []}
    for i in range(start, n):
        tm = b.date(i).isoformat() if interval == "1d" else b.t[i] + 19800
        bars.append({"time": tm, "open": b.o[i], "high": b.h[i], "low": b.l[i], "close": b.c[i], "volume": b.v[i]})
        for k in (20, 50, 200):
            x = ind_e[k][i]
            if x is not None:
                ov["ema%d" % k].append({"time": tm, "value": round(x, 2)})
        if vw is not None:
            ov["vwap"].append({"time": tm, "value": round(vw[i], 2)})
    return {"symbol": sym, "interval": interval, "provider": provider, "bars": bars, "overlays": ov}


def write(name, obj):
    path = os.path.join(HERE, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1 if name.startswith("pick") or name.startswith("status")
                  or name.startswith("holidays") else None, separators=None if name.startswith(("pick", "status",
                  "holidays")) else (",", ":"))
        f.write("\n")
    return path


# ----------------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--raw", default="/tmp/nsetrader-mock-raw", help="folder for raw API answers")
    ap.add_argument("--offline", action="store_true", help="use only the raw folder")
    ap.add_argument("--intra-pct", type=float, default=INTRA_PCT, help="intraday sample target %% (%(default)s)")
    ap.add_argument("--swing-pct", type=float, default=SWING_PCT, help="swing sample target %% (%(default)s)")
    ap.add_argument("--next-pct", type=float, default=NEXT_PCT, help="next-session sample target %% (%(default)s)")
    args = ap.parse_args(argv)
    intra_pct, swing_pct, next_pct = args.intra_pct, args.swing_pct, args.next_pct

    syms = []
    with open(os.path.join(ROOT, "nifty50.txt")) as f:
        for line in f:
            s = line.strip()
            if s.endswith(".NS"):
                syms.append(s)
    names = load_names()
    for fn in os.listdir(HERE):
        if fn.startswith("chart_") and fn.endswith(".json"):
            os.remove(os.path.join(HERE, fn))
    raw = {}
    for s in syms:
        code = s[:-3]
        raw[s] = (fetch(args.raw, code, "stock", code, "1D", 900, 600, args.offline),
                  fetch(args.raw, code, "stock", code, "5", 100, 4800, args.offline))
    n1 = fetch(args.raw, "NIFTY50", "index", INDEX_CODE, "1D", 900, 600, args.offline)
    n5 = fetch(args.raw, "NIFTY50", "index", INDEX_CODE, "5", 10, 600, args.offline)
    nifty_b = daily_bars(n1, n5, "NIFTY 50")
    nifty = {"t": nifty_b.t, "c": nifty_b.c}

    status = {"open": status_at(INTRA_NOW), "closed": status_at(NEXT_NOW), "holiday": status_at(SWING_NOW)}
    providers = {"yahoo": "rate_limited", "moneycontrol": "ok", "nse-bhavcopy": "ok", "nse": "ok"}
    incomplete = sorted(s for s, (d1, d5) in raw.items() if daily_bars(d1, d5, s).date(-1 + len(daily_bars(d1, d5, s)))
                        != D_LAST)

    def data_block(as_of, daily=True):
        notes = []                     # Yahoo is no longer a default provider (DESIGN 4.4): no "Yahoo 429" note
        if daily:
            notes.append("Moneycontrol has not published the 23 Nov daily bar yet; it was built from 5-minute bars")
            if incomplete:
                notes.append("%d of %d symbols skipped: their 23 Nov session is incomplete in the feed (%s, ...)"
                             % (len(incomplete), len(raw), ", ".join(incomplete[:3])))
        return {"providers_used": ["moneycontrol"], "delayed": True, "as_of": as_of, "notes": notes}

    # --- intraday, Mon 23 Nov 10:12 ------------------------------------------------------------------
    intra_data = {}
    for s, (d1, d5) in raw.items():
        b5 = intraday_bars(d5, s)
        cut = [i for i in range(len(b5)) if b5.date(i) < D_LAST or b5.ist(i).time() <= INTRA_LAST_BAR]
        b5 = b5.cut(cut[-1] + 1)
        intra_data[s] = (b5, daily_bars(d1, d5, s, until=(D_LAST, INTRA_LAST_BAR)))
    (ip, ibest), icounts = build_intraday(intra_data, names, intra_pct, INTRA_NOW, INTRA_LAST_BAR)
    intra_syms = [p["sym"] for p in ip]
    intra_picks = [mark(intraday_pick(r, p, nifty, names, intra_pct), p) for r, p in enumerate(ip, 1)]
    ni = bisect.bisect_right(nifty_b.t, int(dt.datetime.combine(D_PREV, dt.time(9, 15), IST).timestamp())) - 1
    intra = result_doc(INTRA_NOW, {"capital": CAPITAL, "target_pct": intra_pct, "period": "intraday", "risk_amount": RISK_AMOUNT, "risk_pct": None, "risk_budget": RISK_AMOUNT,
                                   "universe": "nifty50", "symbols": None},
                       "intraday", {"sessions": 1, "label": "Intraday, today until %s" % flat_by_str(D_LAST),
                                    "start": D_LAST.isoformat(), "end": D_LAST.isoformat(), "flat_by": flat_by_str(D_LAST), "entry_window": ["09:30", "14:30"],
                                    "session_date": D_LAST.isoformat(), "next_session_plan": False},
                       status["open"], regime_block(nifty_b, ni), data_block(INTRA_NOW.replace(
                           hour=10, minute=10, second=0).isoformat(), daily=False), icounts, intra_picks, intra_pct,
                       "before %s today" % flat_by_str(D_LAST), has_best=ibest)
    for p in ip:
        b5, d1 = intra_data[p["sym"]]
        write("chart_%s_5m.json" % fname(p["sym"]), chart_doc(p["sym"], "5m", b5, keep=75 * 4 + 11))
        write("chart_%s_1d.json" % fname(p["sym"]), chart_doc(p["sym"], "1d", d1, keep=260))
    write("pick_intraday.json", intra)

    # --- swing, Tue 24 Nov 10:16 (holiday), data to 23 Nov close ------------------------------------
    sw_data = {}
    for s, (d1, d5) in raw.items():
        b = daily_bars(d1, d5, s)
        sw_data[s] = (b, indicators(b))
    picks, counts, start, end, sbest = build_swing(sw_data, nifty, names, swing_pct, "1w", 5, SWING_NOW,
                                                   exclude=intra_syms)
    nl = len(nifty_b) - 1
    swing = result_doc(SWING_NOW, {"capital": CAPITAL, "target_pct": swing_pct, "period": "1w", "risk_amount": RISK_AMOUNT, "risk_pct": None, "risk_budget": RISK_AMOUNT,
                                   "universe": "nifty50", "symbols": None},
                       "swing", {"sessions": 5, "label": horizon_label("1w", 5), "start": start.isoformat(),
                                 "end": end.isoformat(), "flat_by": None, "entry_window": None,
                                 "session_date": None, "next_session_plan": False},
                       status["holiday"], regime_block(nifty_b, nl), data_block(ist_iso(D_LAST, dt.time(15, 30))),
                       counts, picks, swing_pct, "in 1 week", has_best=sbest)
    swing["warnings"].insert(0, "NSE is closed today (%s). Entries start %s." %
                             (HOLIDAYS[SWING_NOW.date()], fmt_day(start)))
    write("pick_swing.json", swing)
    full5 = {s: intraday_bars(d5, s) for s, (d1, d5) in raw.items()}
    chart_syms = set()
    for p in picks:
        chart_syms.add(p["symbol"])

    # --- next session plan, Mon 23 Nov 16:40, for Wed 25 Nov -----------------------------------------
    nday = next_trading_day(D_LAST)
    ns_data = {s: (full5[s], sw_data[s][0]) for s in raw}
    (nps, nbest), ncounts = build_next_session(ns_data, names, next_pct, nday, exclude=intra_syms)
    np_picks = [mark(intraday_pick(r, p, nifty, names, next_pct, next_session=True, session_day=nday), p)
                for r, p in enumerate(nps, 1)]
    nxt = result_doc(NEXT_NOW, {"capital": CAPITAL, "target_pct": next_pct, "period": "intraday", "risk_amount": RISK_AMOUNT, "risk_pct": None, "risk_budget": RISK_AMOUNT,
                                "universe": "nifty50", "symbols": None},
                     "intraday", {"sessions": 1, "label": "Plan for %s, flat by %s" % (fmt_day(nday), flat_by_str(nday)),
                                  "start": nday.isoformat(), "end": nday.isoformat(), "flat_by": flat_by_str(nday),
                                  "entry_window": ["09:30", "14:30"], "session_date": nday.isoformat(),
                                  "next_session_plan": True},
                     status["closed"], regime_block(nifty_b, nl), data_block(ist_iso(D_LAST, dt.time(15, 30))),
                     ncounts, np_picks, next_pct, "on %s" % fmt_day(nday), has_best=nbest)
    nxt["warnings"].insert(0, "NSE is closed now. This is a plan for %s (%s is a holiday: %s); levels are "
                              "confirmed after the 09:15-09:30 opening range." %
                           (fmt_day(nday), fmt_day(dt.date(2026, 11, 24)), HOLIDAYS[dt.date(2026, 11, 24)]))
    write("pick_next_session.json", nxt)
    for p in np_picks:
        chart_syms.add(p["symbol"])

    # --- no result: 10% in 2 days ----------------------------------------------------------------------
    npk, ncnt, nstart, nend, nbest_none = build_swing(sw_data, nifty, names, 10.0, "2d", 2, NONE_NOW,
                                                      exclude=intra_syms, top=4)
    assert not nbest_none, "the no-result sample must have no eligible candidate"
    none = result_doc(NONE_NOW, {"capital": CAPITAL, "target_pct": 10.0, "period": "2d", "risk_amount": RISK_AMOUNT, "risk_pct": None, "risk_budget": RISK_AMOUNT,
                                 "universe": "nifty50", "symbols": None},
                      "swing", {"sessions": 2, "label": horizon_label("2d", 2), "start": nstart.isoformat(),
                                "end": nend.isoformat(), "flat_by": None, "entry_window": None, "session_date": None,
                                "next_session_plan": False},
                      status["holiday"], regime_block(nifty_b, nl), data_block(ist_iso(D_LAST, dt.time(15, 30))),
                      ncnt, npk, 10.0, "in 2 days", has_best=False)
    write("pick_no_result.json", none)
    for p in npk:
        chart_syms.add(p["symbol"])

    for s in sorted(chart_syms - set(intra_syms)):
        write("chart_%s_1d.json" % fname(s), chart_doc(s, "1d", sw_data[s][0], keep=260))
        write("chart_%s_5m.json" % fname(s), chart_doc(s, "5m", full5[s], keep=75 * 5))

    for k, v in status.items():
        v = dict(v)
        v["providers"] = providers
        write("status_%s.json" % k, v)
    years = {}
    for d, nm in sorted(HOLIDAYS.items()):
        years.setdefault(str(d.year), []).append({"date": d.isoformat(), "name": nm})
    write("holidays.json", {"source": "https://www.nseindia.com/api/holiday-master?type=trading (CM)",
                            "fetched": "2026-11-24", "years": years})
    for label, doc in (("intraday", intra), ("swing", swing), ("next", nxt), ("none", none)):
        rows = ([doc["best"]] if doc["best"] else []) + doc["alternatives"]
        print("%-9s best=%s" % (label, doc["best"]["symbol"] if doc["best"] else None),
              [(p["symbol"], p["probability"]["target_first"], p["reward_risk"], p["scores"]["ev_r"],
                "ok" if p["eligible"] else "no") for p in rows])
    return 0


def fname(sym):
    return sym[:-3].replace("&", "_and_")


def result_doc(now, inputs, mode, horizon, market, regime, data, scanned, picks, pct, period_words, has_best=True):
    warnings = []
    lead = picks[0] if picks else None
    best = lead if has_best else None
    if lead and lead["probability"]["target_first"] < 0.25:
        warnings.append("Your %g%% %s is a stretch: the best candidate has a %d%% chance. About %.1f%% is "
                        "realistic." % (pct, period_words, round(lead["probability"]["target_first"] * 100),
                                        lead["realistic_target_pct"]))
    if regime["trend"] != "up":
        warnings.append(regime["note"])
    reason = None
    if best is None:
        reason = ("No stock clears the bar for +%g%% %s: none of the %d candidates has a positive average outcome, "
                  "reward:risk of at least 1.0 and at least a 10%% chance; the closest, %s, has a %d%% chance, "
                  "reward:risk %.2f and %.2f R on average; about %.1f%% is realistic %s, so a smaller target or a "
                  "longer period would fit better."
                  % (pct, period_words, scanned.get("simulated") or len(picks), lead["symbol"], round(lead["probability"]["target_first"] * 100),
                     lead["reward_risk"], lead["scores"]["ev_r"], lead["realistic_target_pct"], period_words)) if lead \
            else "No setups found."
    return {"ok": True, "generated_at": now.isoformat(), "inputs": inputs, "mode": mode, "horizon": horizon,
            "market": market, "regime": regime, "data": data, "scanned": scanned, "best": best,
            "alternatives": picks[1:] if best else picks, "no_pick_reason": reason, "warnings": warnings,
            "disclaimer": DISCLAIMER}


if __name__ == "__main__":
    sys.exit(main())
