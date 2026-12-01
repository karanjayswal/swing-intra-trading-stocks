#!/usr/bin/env python3
"""Time Machine for trader-timemachine (NSE India). Standard library only.

Replays a planned day trade before you risk a rupee: 10,000 simulated runs of
the rest of the session from your entry to the flat-by (15:15; 15:05 on
sessions before 2026-12-07), plus the same rule on every past session in the data.

    python3 timemachine.py run                          # trader/plan.json, 10,000 replays, seed 19
    python3 timemachine.py run --write                  # also save trader/timemachine.json
    python3 timemachine.py run --until 15:00            # end each replay earlier than the flat-by
    python3 timemachine.py run --seed 7 --replays 20000 --json
    python3 timemachine.py run --symbol M&M.NS --date 2026-11-19 --entry 3405 \\
        --stop 3378.10 --target 3458.80 --entry-time 09:35
    python3 timemachine.py chart                        # ASCII fan chart of the replays
    python3 timemachine.py chart --from trader/timemachine.json

Market: NSE cash market, IST (UTC+05:30, no DST). A session has 75 five-minute
slots, 09:15 ... 15:25 (bar starts). Every day trade is flat by the session's
flat-by, market.flat_by(date): 15:15, but 15:05 on sessions before 2026-12-07
(closing auction: stocks with derivatives stop continuous trading at 15:15 and
brokers square MIS off from 15:05). A replay never runs past it: a trade still
open then is sold at the close of the bar that ends at the flat-by (the
15:10-15:15 bar, or 15:00-15:05), the last price you can still act on then.
The calendar (NSE holidays, weekends) and the clock ($NSETRADER_NOW, --now)
come from nsetrader.market, symbols from
nsetrader.symbols (.NS, "M&M.NS" stays "M&M.NS"), the stop and target rules'
tick rounding from market.round_to_tick, and the bars from nsetrader.data
(Moneycontrol; $NSETRADER_FIXTURES for offline fixtures).

How the replays work (same algorithm and the same random draws as the US reel):
  1. Get about the last 60 sessions of 5-minute bars before the plan's date
     (--sessions N). Keep the sessions that have EVERY bar from 09:15 up to the
     --until bar (by default the bar that ends at the flat-by). A session
     with a gap there (a provider hole, a short day) is left out and listed.
     The plan's own day is never in the pool.
  2. The pool: for every bar slot 1..last of the day, each past session's bar
     as ratios to the previous bar's close: (open, high, low, close) / prev close.
  3. One replay starts at the entry price and walks the rest of the session.
     For each bar i it picks a slot j = i + randint(-window, window), kept in
     1..last, then one past bar from pool[j] (random.choice), and scales it to
     the current price. The stop is checked before the target in every bar, so
     a bar that touches both counts as the stop (the conservative call).
  4. Outcomes: "target" or "stop" (whichever was touched first), or "neither"
     when the trade is still open at --until (default: the plan's flat_by,
     never later than market.flat_by(date)). "green" = target first, or above the entry at
     --until. R = the target's R at the target, -1 at the stop, otherwise
     (price at --until - entry) / risk. A gap through the stop still counts
     -1R here; a real fill can be worse.
  5. The price at --until: median and the 5th to 95th percentile of all
     replays (pct(a, q) = sorted a at index int(q * n)). The fan chart uses a
     second run of 2,000 paths with the same seed. The histogram has 24 bins
     between the 1st and 99th percentile.
  6. History: the plan's own rule (an opening-range breakout with the same
     15-minute opening range 09:15-09:30, stop rule and target R) re-run on
     every one of those past full sessions. Entry = the first bar after the
     opening range to close above it, if that close comes before 14:30 (the
     end of the entry window); then stop first, then target, bar by bar, else
     the close at --until. Stops and targets round down to the NSE tick and
     the entry rounds up, exactly like trader-exit.

The verdict line looks at the replays that hit one side (target or stop) and
compares the target's share of them, target / (target + stop), with the share
that breaks even at the plan's target R: 1 / (1 + R), so 50 % at 1R and 33 % at
2R. The gap, in percentage points:
  less than 5 points    "Close to a coin flip" (1R) / "Close to break-even" (other R)
  5 to 15 points        "Leans toward the target" / "Leans toward the stop"
  15 points or more     "Strongly toward the target" / "Strongly toward the stop"
Below it: a note when more than 40 % of the replays hit neither (the price at
--until decides those), and the average R when its sign goes against the lean.
A plan counts as 1R when its R is within 0.03 of 1 (tick rounding of the target).

Long day trades only: it replays the long opening-range rule, so a short plan
(trader-pick's intraday shorts) is refused; a short's odds are already in the
picker's result. 5-minute bars only. The run refuses with a
plain message when there are fewer than 20 full sessions, the entry bar is not
in the data, or the plan's date is not an NSE session. Same plan, same data and
same --seed give the same numbers on any machine. A simulation built from the
stock's own recent bars is not a prediction: results, news and circuit limits
can do what the last 60 sessions never did.
"""

import argparse
import contextlib
import datetime
import json
import math
import os
import random
import re
import statistics
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, data, market, symbols  # noqa: E402

INTERVAL = 300                                   # 5-minute bars, in seconds
SLOTS = market.session_slots(5)                  # 09:15 ... 15:25
SESSION_BARS = len(SLOTS)                        # 75
OPEN_MIN = market.OPEN.hour * 60 + market.OPEN.minute          # 09:15
CLOSE_MIN = market.CLOSE.hour * 60 + market.CLOSE.minute       # 15:30
FLAT_MIN = market.FLAT_BY.hour * 60 + market.FLAT_BY.minute    # 15:15, the latest --until on any day
ENTRY_END_MIN = market.ENTRY_END.hour * 60 + market.ENTRY_END.minute   # 14:30
ENTRY_START_MIN = market.ENTRY_START.hour * 60 + market.ENTRY_START.minute  # 09:30
MIN_SESSIONS = 20
POOL_SESSIONS = 60
SAMPLE_PATHS = 160
BAND_PATHS = 2000
BAND_Q = (0.05, 0.25, 0.5, 0.75, 0.95)
HIST_BINS = 24
COIN_FLIP = 0.05     # verdict thresholds, see the docstring
STRONG = 0.15
MANY_NEITHER = 0.40
ONE_R_TOL = 0.03
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
EXCHANGE, CURRENCY, PRODUCT, TZ = "NSE", "INR", "MIS", "IST"


class TMError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, nsetrader.market)

def parse_now(text=None):
    """--now (IST) -> aware IST datetime; none -> market.now_ist() ($NSETRADER_NOW or the clock).
    "2026-11-19 09:40", "2026-11-19T09:40", or an ISO time with Z / an offset."""
    if not text:
        return market.now_ist()
    t = str(text).strip()
    if t.upper().endswith(" IST"):
        t = t[:-4].strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        if re.search(r"[+-]\d{2}:\d{2}$", t):
            return market.as_ist(datetime.datetime.fromisoformat(t.replace(" ", "T")))
        return market.parse_now(t)
    except ValueError:
        raise TMError("--now wants an IST time like \"2026-11-19 09:40\" (or ISO with Z for UTC)")


@contextlib.contextmanager
def pinned_clock(now):
    """Pin $NSETRADER_NOW for the data layer while one command runs (--now)."""
    old = os.environ.get("NSETRADER_NOW")
    os.environ["NSETRADER_NOW"] = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("NSETRADER_NOW", None)
        else:
            os.environ["NSETRADER_NOW"] = old


def parse_clock(text, what):
    """'09:35', '9:35 AM', '15:15' or '3:15' (a bare 1 to 8 o'clock means p.m.: the NSE
    session runs 09:15 to 15:30) -> minutes after midnight."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*(?:([AaPp])\.?\s*[Mm]\.?)?\s*(?:IST)?\s*$", str(text or ""))
    if not m:
        raise TMError("%s wants an IST time like 09:35 or 15:15, not %r" % (what, text))
    h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
    if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
        raise TMError("%s %r is not a clock time" % (what, text))
    if ap == "p" and h != 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 8:
        h += 12
    return h * 60 + mi


def session_flat_min(d):
    """The latest --until on session d, in minutes: market.flat_by(d) (15:05 before 2026-12-07, else 15:15)."""
    fn = getattr(market, "flat_by", None)
    t = fn(d) if fn else market.FLAT_BY
    return min(FLAT_MIN, t.hour * 60 + t.minute)


def flat_reason(d):
    lim = session_flat_min(d)
    if lim >= FLAT_MIN:
        return "every day trade is flat by 15:15 IST"
    return ("the flat-by on %s: before 7-Dec-2026 stocks with derivatives stop continuous trading at 15:15 for the "
            "closing auction and brokers square MIS off from 15:05" % (d.isoformat() if hasattr(d, "isoformat") else d))


def clock24(minutes):
    return "%02d:%02d" % divmod(minutes, 60)


def ist(minutes):
    return clock24(minutes) + " IST"


def closed_reason(d):
    if d.weekday() >= 5:
        return "a %s: NSE is closed on weekends" % WEEKDAYS[d.weekday()]
    name = market.holiday_name(d)
    if name:
        return "an NSE holiday (%s)" % name
    return None


# ---------------------------------------------------------------- data (nsetrader.data)

def read_offline(path, sym):
    """A saved nsetrader Series fixture (.json or .json.gz) or a folder holding
    <SYMBOL>_5m.json(.gz) (data.fixture_filename) -> Series."""
    if os.path.isdir(path):
        found = data.fixture_path(sym, "5m", [path])
        if not found:
            raise TMError("no %s in %s" % (data.fixture_filename(sym, "5m"), path))
        path = found
    if not os.path.exists(path):
        raise TMError("no offline bars file %s" % path)
    try:
        return data.read_fixture(path)
    except data.NoData as e:
        raise TMError(str(e))


def fetch_series(sym, plan_date, now, sessions=POOL_SESSIONS):
    """About `sessions` sessions of 5-minute bars up to now, through nsetrader.data."""
    try:
        start = market.add_trading_days(plan_date, -(sessions + 3))
    except (RuntimeError, ValueError):
        start = plan_date - datetime.timedelta(days=int(sessions * 1.6))
    lookback = max(5, (now.date() - start).days + 1)
    try:
        return data.get_series(sym, "5m", lookback)
    except data.DataError as e:
        raise TMError(str(e))
    except (ValueError, OSError) as e:
        raise TMError("could not load 5-minute bars for %s: %s" % (sym, e))


def parse_series(series, now):
    """Series -> (bars, dropped). 5-minute NSE session bars only, oldest first. Dropped: bars with a
    missing price, bars off the 5-minute grid, bars on a non-trading day (weekend, NSE holiday,
    Muhurat evening), bars outside 09:15-15:30 IST, and bars not complete yet (now < start + 5 min)."""
    dropped = {"no_price": 0, "off_grid": 0, "not_complete": 0, "outside_hours": 0, "not_trading_day": 0}
    bars = {}
    now_e = now.timestamp()
    for i in range(len(series)):
        ts = series.t[i]
        vals = (series.o[i], series.h[i], series.l[i], series.c[i])
        if ts is None or any(v is None or (isinstance(v, float) and (math.isnan(v) or v <= 0)) for v in vals):
            dropped["no_price"] += 1
            continue
        ts = int(ts)
        local = market.to_ist(ts)
        if ts % INTERVAL:
            dropped["off_grid"] += 1
            continue
        if not market.is_trading_day(local.date()):
            dropped["not_trading_day"] += 1
            continue
        mins = local.hour * 60 + local.minute - OPEN_MIN
        if mins < 0 or mins >= SESSION_BARS * 5:
            dropped["outside_hours"] += 1
            continue
        if ts + INTERVAL > now_e:
            dropped["not_complete"] += 1
            continue
        o, h, l, c = (float(v) for v in vals)
        bars[ts] = {"date": local.date().isoformat(), "slot": mins // 5, "start": local.strftime("%H:%M"),
                    "o": o, "h": h, "l": l, "c": c, "v": int(series.v[i] or 0) if i < len(series.v) else 0}
    return [bars[t] for t in sorted(bars)], dropped


def split_sessions(bars):
    """{date: {slot: bar}}."""
    days = {}
    for b in bars:
        days.setdefault(b["date"], {})[b["slot"]] = b
    return days


def full_sessions(days, before, last, keep=POOL_SESSIONS):
    """The last `keep` sessions strictly before the plan's date, oldest first, split into the full
    ones (every bar 0..last) and the short ones that were left out (provider gaps, short days)."""
    full, short = [], []
    dates = [d for d in sorted(days) if d < before][-keep:] if keep else [d for d in sorted(days) if d < before]
    for d in dates:
        s = days[d]
        if all(i in s for i in range(last + 1)):
            full.append((d, [s[i] for i in range(last + 1)]))
        else:
            short.append({"date": d, "bars": sum(1 for i in range(last + 1) if i in s)})
    return full, short


# ---------------------------------------------------------------- the simulation (own code, not nsetrader.simulate)

def build_pool(sessions, last):
    """pool[i] = every past session's bar i as (o, h, l, c) / bar i-1's close, in date order (i = 1..last)."""
    pool = [[] for _ in range(last + 1)]
    for _, D in sessions:
        for i in range(1, last + 1):
            pc = D[i - 1]["c"]
            pool[i].append((D[i]["o"] / pc, D[i]["h"] / pc, D[i]["l"] / pc, D[i]["c"] / pc))
    return pool


def pct(a, q):
    return a[min(len(a) - 1, int(q * len(a)))]


def simulate(pool, entry, stop, target, k, last, replays=10000, seed=19, window=2):
    """Monte Carlo replays of bars k+1..last for a long. Same draws and order as the reel's sim.py."""
    risk = entry - stop
    r_target = round((target - entry) / risk, 4)
    top = len(pool) - 1

    def slot(rng, i):
        return i if window == 0 else min(top, max(1, i + rng.randint(-window, window)))

    rng = random.Random(seed)
    choice = rng.choice
    outcomes, closes, paths = [], [], []
    for n in range(replays):
        p = entry
        outcome = None
        keep = n < SAMPLE_PATHS
        path = [entry]
        for i in range(k + 1, last + 1):
            o, h, l, c = choice(pool[slot(rng, i)])
            hi, lo, cl = p * h, p * l, p * c
            if outcome is None:
                if lo <= stop:
                    outcome = "stop"        # both inside one bar: count the loss (conservative)
                elif hi >= target:
                    outcome = "target"
            p = cl
            if keep:
                path.append(round(p, 2))
        outcomes.append(outcome or "close")
        closes.append(p)
        if keep:
            paths.append(path)
    cnt = {x: outcomes.count(x) for x in ("target", "stop", "close")}
    green = sum(1 for o, p in zip(outcomes, closes) if o == "target" or (o == "close" and p > entry))
    Rs = [r_target if o == "target" else -1.0 if o == "stop" else (p - entry) / risk
          for o, p in zip(outcomes, closes)]
    srt = sorted(closes)
    # percentile bands per bar for the fan chart: a second run of 2,000 paths, same seed
    rng = random.Random(seed)
    choice = rng.choice
    allp = []
    for n in range(BAND_PATHS):
        p = entry
        path = [entry]
        for i in range(k + 1, last + 1):
            o, h, l, c = choice(pool[slot(rng, i)])
            p = p * c
            path.append(p)
        allp.append(path)
    bands = []
    for j in range(last - k + 1):
        col = sorted(pp[j] for pp in allp)
        bands.append([round(pct(col, q), 2) for q in BAND_Q])
    lo_, hi_ = pct(srt, 0.01), pct(srt, 0.99)
    W = (hi_ - lo_) / HIST_BINS
    bins = [0] * HIST_BINS
    for c in srt:
        b = int((c - lo_) / W) if W > 0 else 0
        if 0 <= b < HIST_BINS:
            bins[b] += 1
    return {
        "replays": replays, "seed": seed, "window": window, "bars_left": last - k,
        "p_target": round(cnt["target"] / replays, 4), "p_stop": round(cnt["stop"] / replays, 4),
        "p_neither": round(cnt["close"] / replays, 4), "p_green": round(green / replays, 4),
        "median_close": round(pct(srt, 0.5), 2), "p5_close": round(pct(srt, 0.05), 2),
        "p95_close": round(pct(srt, 0.95), 2), "avg_R": round(statistics.mean(Rs), 3),
        "r_at_target": r_target, "band_paths": BAND_PATHS, "bands": bands, "sample_paths": paths,
        "hist": {"lo": round(lo_, 2), "hi": round(hi_, 2), "bins": bins},
    }


# ---------------------------------------------------------------- stop rules and the history replay

def tick_down(x):
    """A long's stop or target: round DOWN to the NSE tick (market.round_to_tick)."""
    return market.round_to_tick(max(0.0, x), "down")


def tick_up(x):
    """A long's entry: round UP to the NSE tick."""
    return market.round_to_tick(x, "up")


def opening_range(D, n):
    """(high, low) of the first n bars of a session given as {slot: bar} or a list."""
    rows = [D[i] for i in range(n)]
    return max(b["h"] for b in rows), min(b["l"] for b in rows)


def rule_stop(rule, oh, ol, entry):
    r = rule["stop_rule"]
    if r == "or_mid":
        return tick_down((oh + ol) / 2)
    if r == "or_low":
        return tick_down(ol)
    return tick_down(entry * (1 - rule["stop_pct"] / 100.0))


def last_entry_bar(last):
    """The last bar an entry may trigger on: its close must come before 14:30 (the entry
    window is 09:30 <= t < 14:30) and leave at least one bar to walk before --until."""
    cap = (ENTRY_END_MIN - OPEN_MIN) // 5 - 2          # bar 61 = 14:20, closes 14:25
    return min(cap, last - 1)


def history_replay(sessions, rule, last):
    """The plan's rule on every past full session: entry = the first bar after the opening range
    to close above it (closing before 14:30), then stop first, then target, bar by bar, else the
    close at --until."""
    n = rule["or_minutes"] // 5
    kmax = last_entry_bar(last)
    trades = []
    for d, D in sessions:
        oh, ol = opening_range(D, n)
        kk = next((i for i in range(n, kmax + 1) if D[i]["c"] > oh), None)
        if kk is None:
            continue
        e = tick_up(D[kk]["c"])
        s = rule_stop(rule, oh, ol, e)
        risk = e - s
        if risk <= 0:
            continue
        t = tick_down(e + rule["target_r"] * risk)
        if t <= e:
            continue
        oc = None
        for b in D[kk + 1:last + 1]:
            if b["l"] <= s:
                oc = "stop"
                break
            if b["h"] >= t:
                oc = "target"
                break
        cl = D[last]["c"]
        R = (t - e) / risk if oc == "target" else -1.0 if oc == "stop" else (cl - e) / risk
        trades.append({"date": d, "time": clock24(OPEN_MIN + 5 * (kk + 1)), "entry": round(e, 2), "stop": round(s, 2),
                       "target": round(t, 2), "outcome": oc or "close", "R": round(R, 2)})
    return {
        "sessions": len(sessions), "triggered": len(trades),
        "target": sum(1 for x in trades if x["outcome"] == "target"),
        "stop": sum(1 for x in trades if x["outcome"] == "stop"),
        "close": sum(1 for x in trades if x["outcome"] == "close"),
        "green": sum(1 for x in trades if x["R"] > 0),
        "avg_R": round(statistics.mean(x["R"] for x in trades), 3) if trades else None,
        "rule": rule, "trades": trades,
    }


# ---------------------------------------------------------------- the plan

def _num(v, what):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise TMError("the plan needs a number for %s, got %r" % (what, v))
    if not x > 0 or math.isinf(x):
        raise TMError("the plan's %s must be a positive price, got %r" % (what, v))
    return x


def load_plan(a, now):
    """The plan from --plan (trader/plan.json) or from the flags, checked and normalized."""
    if a.symbol:
        missing = [f for f in ("entry", "stop", "target", "entry_time") if getattr(a, f) is None]
        if missing:
            raise TMError("with --symbol also give %s" % ", ".join("--" + m.replace("_", "-") for m in missing))
        raw = {"symbol": a.symbol, "side": a.side, "date": a.date or now.date().isoformat(),
               "entry": a.entry, "stop": a.stop, "target": a.target, "entry_time": a.entry_time,
               "setup": a.setup, "opening_range": {"minutes": a.or_minutes}, "stop_rule": a.stop_rule,
               "interval": "5m"}
        src = "flags"
    else:
        if not os.path.exists(a.plan):
            raise TMError("no plan at %s: run /trader-exit first, or pass --symbol --date --entry --stop "
                          "--target --entry-time" % a.plan)
        try:
            with open(a.plan, encoding="utf-8") as fh:
                raw = json.load(fh)
        except ValueError as e:
            raise TMError("%s is not valid JSON: %s" % (a.plan, e))
        if not isinstance(raw, dict):
            raise TMError("%s is not a plan" % a.plan)
        src = a.plan
    return normalize_plan(raw, src)


def normalize_plan(raw, src="flags"):
    """A plan dict (trader/plan.json shape) -> the checked plan the time machine runs."""
    try:
        sym = symbols.normalize(str(raw.get("symbol") or ""))
    except ValueError as e:
        raise TMError("the plan needs an NSE ticker symbol like M&M.NS, got %r (%s)" % (raw.get("symbol"), e))
    side = str(raw.get("side") or "buy").lower()
    if side in ("long",):
        side = "buy"
    if side == "sell" or side == "short":
        raise TMError("this is a short plan (side %s): the Time Machine replays long day trades only (the long "
                      "opening-range rule, a buy and its exit by the flat-by). A short's odds of target before stop "
                      "are already in the picker's result (trader-pick simulated it from the stock's own history: "
                      "its probability and duration)" % side)
    if side != "buy":
        raise TMError("side must be buy, got %r" % raw.get("side"))
    swing = (str(raw.get("product") or "").upper() == "CNC" or str(raw.get("mode") or "").lower() == "swing"
             or str(raw.get("interval") or "").lower() == "1d"
             or bool(raw.get("hold_until") and raw.get("date") and str(raw["hold_until"])[:10] != str(raw["date"])[:10]))
    if swing:
        hold = str(raw.get("hold_until") or "")[:10]
        raise TMError("this is a swing plan (%s %s, %s bars%s): the time machine replays day trades only (an MIS "
                      "entry and its exit by the flat-by on 5-minute bars). trader-pick already simulated this swing "
                      "on daily bars: its odds of target before stop and its duration are in the pick's "
                      "\"probability\" and \"duration\" (python3 -m nsetrader pick ... --json, or the app). "
                      "Nothing to replay here; next: /trader-budget --product CNC, then /trader-risk"
                      % (raw.get("symbol") or "?", str(raw.get("product") or "CNC").upper(),
                         {"1d": "daily"}.get(str(raw.get("interval") or "1d"), raw.get("interval")),
                         (", held until %s" % hold) if hold else ""))
    interval = str(raw.get("interval") or "5m")
    if interval != "5m":
        raise TMError("5-minute bars only (the plan says %s): the replay pool is the 75 five-minute slots of "
                      "the NSE session, 09:15 to 15:25" % interval)
    try:
        date = datetime.date.fromisoformat(str(raw.get("date") or ""))
    except ValueError:
        raise TMError("the plan needs a date like 2026-11-19, got %r" % raw.get("date"))
    why = closed_reason(date)
    if why:
        raise TMError("%s %s is %s: there is no session to replay" % (WEEKDAYS[date.weekday()], date.isoformat(), why))
    entry, stop, target = (_num(raw.get(k), k) for k in ("entry", "stop", "target"))
    if not stop < entry < target:
        raise TMError("a buy needs stop < entry < target (got stop %s, entry %s, target %s)" % (stop, entry, target))
    k = None
    if raw.get("entry_time"):
        close_min = parse_clock(raw["entry_time"], "entry_time")
        if (close_min - OPEN_MIN) % 5:
            raise TMError("entry_time %s is not on the 5-minute grid (use the bar's close, e.g. 09:35)"
                          % raw["entry_time"])
        k = (close_min - OPEN_MIN) // 5 - 1
    if raw.get("entry_bar") is not None:
        try:
            kb = int(raw["entry_bar"])
        except (TypeError, ValueError):
            raise TMError("entry_bar must be a bar number, got %r" % raw["entry_bar"])
        if k is not None and kb != k:
            raise TMError("the plan disagrees with itself: entry_bar %d but entry_time %s is bar %d"
                          % (kb, raw["entry_time"], k))
        k = kb
    if k is None:
        raise TMError("the plan needs entry_time (the entry bar's close, e.g. 09:35) or entry_bar")
    flat_min = session_flat_min(date)
    flat_slot = (flat_min - OPEN_MIN) // 5 - 1        # 71: the 15:10 bar, closing at 15:15 (69 on a 15:05 day)
    if not 0 <= k <= flat_slot - 1:
        raise TMError("the entry must close between 09:20 and %s IST to leave bars to replay before the %s "
                      "flat-by (got %s)" % (clock24(flat_min - 5), clock24(flat_min), ist(OPEN_MIN + 5 * (k + 1))))
    orng = raw.get("opening_range") or {}
    or_min = orng.get("minutes", 15) if isinstance(orng, dict) else 15
    try:
        or_min = int(or_min)
    except (TypeError, ValueError):
        raise TMError("opening_range.minutes must be a number")
    if or_min < 5 or or_min % 5 or or_min >= (FLAT_MIN - OPEN_MIN):
        raise TMError("opening_range.minutes must be a multiple of 5 (got %s)" % or_min)
    risk = entry - stop
    r_real = (target - entry) / risk
    try:
        declared = float(raw.get("target_r"))
    except (TypeError, ValueError):
        declared = None
    target_r = round(declared, 2) if declared and abs(declared - r_real) < 0.05 else round(r_real, 2)
    return {
        "symbol": sym, "side": "buy", "date": date.isoformat(), "setup": str(raw.get("setup") or "orb"),
        "entry": entry, "entry_time": clock24(OPEN_MIN + 5 * (k + 1)), "entry_bar": k,
        "stop": stop, "target": target, "risk_per_share": round(risk, 2), "target_r": target_r,
        "opening_range": dict(orng, minutes=or_min) if isinstance(orng, dict) else {"minutes": or_min},
        "stop_rule": str(raw.get("stop_rule") or "auto"), "interval": "5m",
        "flat_by": raw.get("flat_by"), "from": src,
        "exchange": EXCHANGE, "currency": CURRENCY, "product": PRODUCT,
    }


def resolve_rule(plan, entry_day):
    """The rule the history replay uses: orb, the plan's opening range, its stop rule
    (or_mid, or_low, or 'pct' = the plan's stop distance as a percent of the entry), and
    the plan's target R. 'auto' works the stop rule out from the plan day's own opening
    range. None when the setup is not orb."""
    if plan["setup"].lower() != "orb":
        return None
    n = plan["opening_range"]["minutes"] // 5
    rule = {"setup": "orb", "or_minutes": plan["opening_range"]["minutes"], "stop_rule": plan["stop_rule"],
            "target_r": plan["target_r"],
            "stop_pct": round(100.0 * plan["risk_per_share"] / plan["entry"], 4)}
    if rule["stop_rule"] == "auto":
        rule["stop_rule"] = "pct"
        if all(i in entry_day for i in range(n)):
            oh, ol = opening_range(entry_day, n)
            if abs(tick_down((oh + ol) / 2) - plan["stop"]) < 0.005:
                rule["stop_rule"] = "or_mid"
            elif abs(tick_down(ol) - plan["stop"]) < 0.005:
                rule["stop_rule"] = "or_low"
    elif rule["stop_rule"] not in ("or_mid", "or_low"):
        rule["stop_rule"] = "pct"
    if rule["stop_rule"] != "pct":
        del rule["stop_pct"]
    return rule


# ---------------------------------------------------------------- the run

def _until_label(mc):
    return (mc.get("until") or clock24(FLAT_MIN)) + " IST"


def lean(mc):
    """(gap, share, break_even): the target's share of the replays that hit one side,
    minus the share that breaks even at the target's R. None when nothing hit a side."""
    pt, ps = mc["p_target"], mc["p_stop"]
    if pt + ps <= 0:
        return None
    r = mc.get("r_at_target") or 1.0
    share, even = pt / (pt + ps), 1.0 / (1.0 + r)
    return share - even, share, even


def verdict(mc):
    """One line from the numbers, see the docstring for the thresholds."""
    pt, ps = mc["p_target"], mc["p_stop"]
    lv = lean(mc)
    if lv is None:
        return "No replay reached the target or the stop by %s: the price at %s decides every one." % (
            _until_label(mc), _until_label(mc))
    d, share, even = lv
    r = mc.get("r_at_target") or 1.0
    one_r = abs(r - 1.0) < ONE_R_TOL
    if abs(d) < COIN_FLIP:
        head = "Close to a coin flip" if one_r else "Close to break-even"
    elif abs(d) < STRONG:
        head = "Leans toward the target" if d > 0 else "Leans toward the stop"
    else:
        head = "Strongly toward the target" if d > 0 else "Strongly toward the stop"
    odds = "target first %.1f %% vs stop first %.1f %%" % (100 * pt, 100 * ps)
    if one_r:
        return "%s: %s." % (head, odds)
    return ("%s: at %gR the target has to come first in %.0f %% of the replays that hit one side; "
            "it did in %.0f %% (%s)." % (head, round(r, 2), 100 * even, 100 * share, odds))


def verdict_notes(mc):
    """The lines printed right below the verdict, so nothing reads as one-sided."""
    notes = []
    pn = mc.get("p_neither", 0)
    if pn > MANY_NEITHER and lean(mc) is not None:
        notes.append("%.1f %% of the replays hit neither by %s; the price at %s decides those."
                     % (100 * pn, _until_label(mc), _until_label(mc)))
    lv = lean(mc)
    avg = mc.get("avg_R")
    if lv and abs(lv[0]) >= COIN_FLIP and avg is not None and avg != 0 and (avg > 0) != (lv[0] > 0):
        notes.append("Average R is %+.3f all the same: the replays that hit neither pull it the other way." % avg)
    return notes


def resolve_until(plan, until):
    """(minutes, warnings). Default: the plan's flat_by, never later than market.flat_by(date)
    (15:15, or 15:05 before 2026-12-07)."""
    warn = []
    day = datetime.date.fromisoformat(plan["date"])
    lim = session_flat_min(day)
    if until is None:
        fb = plan.get("flat_by")
        until_min = lim
        if fb:
            try:
                m = parse_clock(fb, "the plan's flat_by")
            except TMError:
                m = None
                warn.append("the plan's flat_by %r is not a time; the replays end at %s" % (fb, ist(lim)))
            if m is not None and m > lim:
                warn.append("the plan's flat_by %s is after %s (%s), so the replays end at %s"
                            % (clock24(m), clock24(lim), flat_reason(day), ist(lim)))
            elif m is not None and (m - OPEN_MIN) % 5 == 0:
                until_min = m
            elif m is not None:
                until_min = OPEN_MIN + ((m - OPEN_MIN) // 5) * 5
                warn.append("the plan's flat_by %s is not on the 5-minute grid; the replays end at %s"
                            % (clock24(m), ist(until_min)))
    else:
        until_min = parse_clock(until, "--until")
        if (until_min - OPEN_MIN) % 5 or until_min > lim or until_min <= OPEN_MIN:
            raise TMError("--until must be on the 5-minute grid, after the 09:15 open and no later than %s IST "
                          "(%s), not %s" % (clock24(lim), flat_reason(day), clock24(until_min)))
    return until_min, warn


def time_machine(series, plan, now, replays=10000, seed=19, window=2, until=None, source=None,
                 sessions=POOL_SESSIONS):
    """An nsetrader Series of 5-minute bars + a normalized plan -> the timemachine.json document."""
    if not 1 <= replays <= 1000000:
        raise TMError("--replays must be between 1 and 1,000,000")
    if not 0 <= window <= 10:
        raise TMError("--window must be between 0 and 10 bars")
    if not MIN_SESSIONS <= sessions <= 250:
        raise TMError("--sessions must be between %d and 250" % MIN_SESSIONS)
    sym = plan["symbol"]
    if not isinstance(series, data.Series):
        raise TMError("no bars for %s" % sym)
    try:
        same = symbols.normalize(series.symbol) == sym
    except ValueError:
        same = False
    if not same:
        raise TMError("the data is for %s but the plan is for %s" % (series.symbol, sym))
    if series.interval != "5m":
        raise TMError("the data has %s bars; the time machine needs 5-minute bars" % series.interval)
    bars, dropped = parse_series(series, now)
    if not bars:
        raise TMError("no complete 5-minute bars for %s in the data" % sym)
    k = plan["entry_bar"]
    until_min, warn = resolve_until(plan, until)
    last = (until_min - OPEN_MIN) // 5 - 1
    if last <= k:
        raise TMError("--until %s leaves nothing to replay after the %s entry" % (ist(until_min),
                                                                             ist(OPEN_MIN + 5 * (k + 1))))
    days = split_sessions(bars)
    entry_day = days.get(plan["date"], {})
    if k not in entry_day:
        reason = ("no bars for that day" if not entry_day else
                  "the data stops at the %s bar" % entry_day[max(entry_day)]["start"])
        raise TMError("the entry is not in the data: no complete %s bar (closing %s) on %s for %s (%s)"
                      % (clock24(OPEN_MIN + 5 * k), ist(OPEN_MIN + 5 * (k + 1)), plan["date"], sym, reason))
    eb = entry_day[k]
    tk = market.tick_size(plan["entry"])
    if not eb["l"] - tk <= plan["entry"] <= eb["h"] + tk:
        warn.append("the plan's entry %s is outside that bar's range %s to %s"
                    % (market.format_inr(plan["entry"]), market.format_inr(eb["l"]), market.format_inr(eb["h"])))
    close_min = OPEN_MIN + 5 * (k + 1)
    if not ENTRY_START_MIN <= close_min < ENTRY_END_MIN:
        warn.append("the entry at %s is outside the 09:30-14:30 entry window; trader-risk blocks a new entry then"
                    % ist(close_min))
    hw = market.holiday_warning(int(plan["date"][:4]))
    if hw:
        warn.append(hw)
    pool_sessions, short = full_sessions(days, plan["date"], last, sessions)
    if len(pool_sessions) < MIN_SESSIONS:
        raise TMError("only %d full session(s) of %s before %s in the data; the time machine needs at least %d"
                      % (len(pool_sessions), sym, plan["date"], MIN_SESSIONS))
    pool = build_pool(pool_sessions, last)
    mc = simulate(pool, plan["entry"], plan["stop"], plan["target"], k, last, replays, seed, window)
    mc = dict(mc, until=clock24(until_min), pool_sessions=len(pool_sessions), pool_from=pool_sessions[0][0],
              pool_to=pool_sessions[-1][0],
              band_times=[clock24(OPEN_MIN + 5 * (j + 1)) for j in range(k, last + 1)])
    rule = resolve_rule(plan, entry_day)
    plan_out = {kk: v for kk, v in plan.items() if v is not None}
    if rule:
        plan_out["stop_rule"] = rule["stop_rule"]
        history = history_replay(pool_sessions, rule, last)
    else:
        history = {"sessions": len(pool_sessions), "triggered": 0, "rule": None, "trades": [],
                   "note": "skipped: the history replay knows the opening-range breakout (orb) only, "
                           "this plan's setup is %r" % plan["setup"]}
    last_bar = bars[-1]
    return {
        "created_by": "trader-timemachine",
        "created_at": now.replace(microsecond=0).isoformat(),
        "source": source or series.provider,
        "data": {"symbol": sym, "interval": "5m", "range": "last %d sessions" % sessions,
                 "last_bar": "%s %s IST" % (last_bar["date"], last_bar["start"]),
                 "dropped": dropped, "short_sessions_left_out": short,
                 "provider": series.provider, "adjusted": bool(series.adjusted),
                 "notes": [n for n in series.notes if n][:6]},
        "plan": plan_out,
        "mc": mc,
        "history": history,
        "verdict": verdict(mc),
        "verdict_notes": verdict_notes(mc),
        "warnings": warn,
        "exchange": EXCHANGE, "currency": CURRENCY, "timezone": TZ,
        "note": ("A simulation built from %s's own last %d full sessions. It is not a prediction: results, "
                 "news and circuit limits can do things those sessions never did. Same seed, same numbers."
                 % (sym, len(pool_sessions))),
        "disclaimer": DISCLAIMER,
    }


# ---------------------------------------------------------------- output

def pc(x):
    return "%.1f %%" % (100.0 * x)


def inr(x):
    return market.format_inr(x)


def report(doc):
    p, m, h = doc["plan"], doc["mc"], doc["history"]
    until = _until_label(m)
    wd = WEEKDAYS[datetime.date.fromisoformat(p["date"]).weekday()]
    r = p["target_r"]
    lines = [
        "%s buy (NSE, MIS intraday), %s %s: entry %s at %s IST (bar %d), stop %s, target %s (%sR, risk %s a share)."
        % (p["symbol"], wd, p["date"], inr(p["entry"]), p["entry_time"], p["entry_bar"], inr(p["stop"]),
           inr(p["target"]), ("%g" % r), inr(p["risk_per_share"])),
        "%s replays of the rest of the session, %s to %s (%d five-minute bars), seed %d."
        % ("{:,}".format(m["replays"]), p["entry_time"], until, m["bars_left"], m["seed"]),
        "Each bar is drawn whole from %s's own 5-min bars at the same time of day (+-%d bars) over its last "
        "%d full sessions (%s to %s)." % (p["symbol"], m["window"], m["pool_sessions"], m["pool_from"], m["pool_to"]),
        "",
        "  target first   %s" % pc(m["p_target"]),
        "  stop first     %s" % pc(m["p_stop"]),
        "  neither        %-8s still open at %s, sold at that price" % (pc(m["p_neither"]), until),
        "  green          %-8s target first, or above the entry at %s" % (pc(m["p_green"]), until),
        "",
        "  Price at %s: median %s, 90 %% of replays between %s and %s."
        % (until, inr(m["median_close"]), inr(m["p5_close"]), inr(m["p95_close"])),
        "  Average R: %+.3f (R = the %s risk: %sR at the target, -1R at the stop)."
        % (m["avg_R"], inr(p["risk_per_share"]), ("+%g" % m["r_at_target"])),
        "",
    ]
    if h.get("rule"):
        ru = h["rule"]
        stop_words = {"or_mid": "stop at the opening-range midpoint", "or_low": "stop at the opening-range low"}.get(
            ru["stop_rule"], "stop %.2f %% under the entry" % ru.get("stop_pct", 0))
        if h["triggered"]:
            lines.append("History: the same rule (%d-min opening range from 09:15, entry before 14:30, %s, "
                         "%gR target, out by %s) on each of those %d real sessions fired %d times: %d target, %d stop, "
                         "%d neither. Average R %+.3f."
                         % (ru["or_minutes"], stop_words, ru["target_r"], until, h["sessions"], h["triggered"],
                            h["target"], h["stop"], h["close"], h["avg_R"]))
        else:
            lines.append("History: the same rule never fired in those %d sessions." % h["sessions"])
    else:
        lines.append("History: " + h.get("note", "skipped."))
    lines += ["", doc["verdict"]] + list(doc.get("verdict_notes") or []) + [""]
    for w in doc.get("warnings") or []:
        lines.append("Note: " + w[0].upper() + w[1:] + ".")
    if doc["data"]["short_sessions_left_out"]:
        lines.append("Left out %d short session(s) (gaps in the bars before %s): %s."
                     % (len(doc["data"]["short_sessions_left_out"]), until,
                        ", ".join(x["date"] for x in doc["data"]["short_sessions_left_out"])))
    lines.append(doc["note"] + " Repeat this run with --seed %d." % m["seed"])
    lines.append(doc.get("disclaimer") or DISCLAIMER)
    return lines


def render_chart(doc, height=17):
    """ASCII fan chart of the bands: one column per 5-min bar."""
    p, m = doc["plan"], doc["mc"]
    bands, times = m["bands"], m["band_times"]
    lo = min([b[0] for b in bands] + [p["stop"], p["target"]])
    hi = max([b[4] for b in bands] + [p["stop"], p["target"]])
    pad = (hi - lo) * 0.04 or 0.01
    lo, hi = lo - pad, hi + pad
    step = (hi - lo) / (height - 1)

    def row(price):
        return max(0, min(height - 1, int(round((hi - price) / step))))
    grid = [[" "] * len(bands) for _ in range(height)]
    for j, b in enumerate(bands):
        r5, r25, r50, r75, r95 = [row(x) for x in b]
        for r in range(r95, r5 + 1):
            grid[r][j] = "."
        for r in range(r75, r25 + 1):
            grid[r][j] = ":"
        grid[r50][j] = "*"
    marks = {row(p["target"]): "target", row(p["stop"]): "stop"}
    if row(p["entry"]) not in marks:
        marks[row(p["entry"])] = "entry"
    for r in (row(p["target"]), row(p["stop"])):
        grid[r] = ["-" if ch == " " else ch for ch in grid[r]]
    out = ["%s %s, %s replay paths from the %s IST entry (seed %d), rupees" % (
        p["symbol"], p["date"], "{:,}".format(m.get("band_paths", BAND_PATHS)), p["entry_time"], m["seed"])]
    for r in range(height):
        label = marks.get(r)
        price = {"target": p["target"], "stop": p["stop"], "entry": p["entry"]}.get(label, hi - r * step)
        left = ("%9.2f |" % price) if (label or r in (0, height - 1)) else "          |"
        out.append(left + "".join(grid[r]) + ("  " + label if label else ""))
    axis = [" "] * len(bands)
    for j in sorted({0, len(bands) // 2, len(bands) - 1}):
        lab = times[j]
        s = max(0, min(j, len(bands) - len(lab)))
        axis[s:s + len(lab)] = list(lab)
    out.append("          +" + "-" * len(bands))
    out.append("           " + "".join(axis) + "  IST")
    out.append("* median   : middle half of the paths   . 90 % of the paths   - stop and target")
    return out


# ---------------------------------------------------------------- commands

def _write(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def compute(a):
    now = parse_now(a.now)
    with pinned_clock(now):
        plan = load_plan(a, now)
        if a.offline:
            series, source = read_offline(a.offline, plan["symbol"]), "offline"
        else:
            series = fetch_series(plan["symbol"], datetime.date.fromisoformat(plan["date"]), now, a.sessions)
            source = series.provider
        return time_machine(series, plan, now, a.replays, a.seed, a.window, a.until, source, a.sessions)


def cmd_run(a):
    doc = compute(a)
    if a.write:
        _write(a.write, doc)
    if a.json:
        slim = dict(doc, mc={k: v for k, v in doc["mc"].items() if k != "sample_paths"})
        print(json.dumps(slim, indent=2))
    else:
        print("\n".join(report(doc)))
        if a.write:
            print("Wrote %s." % a.write)
        print("Next: /trader-budget sizes it to your capital and your max loss per trade in rupees.")
    return 0


def cmd_chart(a):
    if a.from_file:
        if not os.path.exists(a.from_file):
            raise TMError("no %s: run timemachine.py run --write first" % a.from_file)
        try:
            with open(a.from_file, encoding="utf-8") as fh:
                doc = json.load(fh)
            doc["mc"]["bands"]
        except (ValueError, KeyError, TypeError):
            raise TMError("%s is not a time machine result" % a.from_file)
    else:
        doc = compute(a)
    print("\n".join(render_chart(doc)))
    print("\n".join([doc.get("verdict", "")] + list(doc.get("verdict_notes") or [])))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Time Machine: replay a planned NSE day trade (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--plan", default=os.path.join("trader", "plan.json"), help="the plan from trader-exit")
        p.add_argument("--symbol", help="or give the plan as flags: NSE symbol, e.g. M&M.NS")
        p.add_argument("--side", default="buy", choices=["buy", "sell"], help="buy only (long only)")
        p.add_argument("--date", help="the plan's NSE session, YYYY-MM-DD (default today, IST)")
        p.add_argument("--entry", type=float)
        p.add_argument("--stop", type=float)
        p.add_argument("--target", type=float)
        p.add_argument("--entry-time", help='the entry bar\'s close in IST, e.g. "09:35"')
        p.add_argument("--setup", default="orb")
        p.add_argument("--or-minutes", type=int, default=15)
        p.add_argument("--stop-rule", default="auto", choices=["auto", "or_mid", "or_low", "pct"])
        p.add_argument("--replays", type=int, default=10000)
        p.add_argument("--seed", type=int, default=19)
        p.add_argument("--window", type=int, default=2, help="draw from the same time of day +- this many bars")
        p.add_argument("--sessions", type=int, default=POOL_SESSIONS,
                       help="how many past sessions to look at (default 60)")
        p.add_argument("--until", help="end each replay at this IST time (default the plan's flat_by; never later "
                                       "than market.flat_by: 15:15, or 15:05 before 2026-12-07)")
        p.add_argument("--offline", metavar="FILE", help="a saved nsetrader Series fixture (.json/.json.gz) or a folder")
        p.add_argument("--now", help='pretend it is this IST time ("2026-11-19 09:40", or ISO with Z)')

    p = sub.add_parser("run", help="replay the plan: 10,000 simulated sessions plus the history")
    common(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", nargs="?", const=os.path.join("trader", "timemachine.json"), metavar="PATH",
                   help="save the result (default trader/timemachine.json)")
    p = sub.add_parser("chart", help="ASCII fan chart of the replays")
    common(p)
    p.add_argument("--from", dest="from_file", nargs="?", const=os.path.join("trader", "timemachine.json"),
                   metavar="PATH", help="draw a saved result instead of running again")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"run": cmd_run, "chart": cmd_chart}[a.cmd](a)
    except TMError as e:
        print("timemachine.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
