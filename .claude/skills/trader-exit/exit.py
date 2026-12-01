#!/usr/bin/env python3
"""Exit Planner for trader-exit (NSE India): sets the stop and the target BEFORE
you enter, so you know when to get out. Standard library only. Long side only.
It never places an order.

    python3 exit.py plan                                    # from trader/entry.json: or-mid stop, 2R target
    python3 exit.py plan --stop or-mid --target 1R --write  # the M&M.NS example: stop 3,378.10, target 3,431.90
    python3 exit.py plan --symbol M&M.NS --entry 3405 --or-high 3401.40 --or-low 3354.80 --time 09:35
    python3 exit.py plan --stop atr:1.5                     # ATR needs the session's bars (nsetrader.data)
    python3 exit.py plan --stop atr:1.5 --offline DIR_OR_FILE  # ... or a saved Series fixture
    python3 exit.py plan --symbol SBIN.NS --entry 1149.80 --setup level --stop pct:1
    python3 exit.py show                                    # the current trader/plan.json

Market: NSE cash market, IST (UTC+05:30, no DST). Session 09:15 to 15:30, opening
range 09:15 to 09:30, entries 09:30 to 14:30, every day trade flat by 15:15 (MIS);
until the closing-auction change of 7-Dec-2026 the flat-by is 15:05 (market.flat_by(date):
stocks with derivatives stop continuous trading at 15:15 and brokers square MIS off from 15:05).
The calendar, the clock and the tick sizes come from nsetrader.market (the NSE
holiday list, $NSETRADER_NOW, nsetrader/data/tick_sizes.json); symbols are .NS
(nsetrader.symbols: "m&m" -> "M&M.NS", ".BO" is refused). Rupees, Indian grouping.

Stops (a long's stop rounds DOWN to the NSE tick, away from the entry):
  or-mid     the opening-range midpoint (the default for an orb entry)
  or-low     the opening-range low
  price:X    your price
  pct:X      X percent under the entry
  atr:K      K times the 14-bar ATR under the entry, on the session's bars up
             to the entry bar (nsetrader.data, or --offline). With fewer than
             14 bars by then it averages all of them and says so.
  A level setup has no opening-range default: give a stop.

Targets (round DOWN to the tick, so a sell limit there can fill):
  2R (default), 1R, 1.5R ...   entry + R x risk, where risk = entry - stop
  price:X                      your price
The entry rounds UP to the tick (a buy-above trigger); a traded price is
already on the tick and stays as it is.

Refused, with the reason: a stop at or above the entry, a target at or below
it, a risk under 0.05% of the price (too tight to survive the spread), an
entry.json that has not triggered (unless you give --entry), a short (this
pack plans longs only), a date that is not an NSE session (weekend or NSE
holiday), a flat-by later than 15:15 (or than the session's market.flat_by), an entry at or
after the flat-by time.

flat_by (default market.flat_by(date): 15:15, or 15:05 for sessions before 2026-12-07; or
"flat_by" in trader/config.json, which may only be earlier): out by then, win or lose, no overnight
hold. A config flat_by between the session's limit and 15:15 (the India default "15:15" on a
15:05 day) moves up to the limit with a note, like an early close; --flat-by later than the limit,
or any flat-by later than 15:15, is refused. An entry outside
no_entries_before / no_entries_after (09:30 / 14:30) is a warning here;
trader-risk blocks it. "min_reward_risk" (default 1.0) only warns here.

A stop is a plan, not a guarantee: a gap or a fast market can fill past it.
Exit codes: plan 0 = a plan, 1 = refused or an error. show 0 = a plan exists.
"""

import argparse
import contextlib
import datetime
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, data, market, symbols  # noqa: E402

INTERVALS = {"1m": 60, "5m": 300}
DEFAULTS = {"flat_by": "15:15", "min_reward_risk": 1.0, "no_entries_before": "09:30", "no_entries_after": "14:30"}
ATR_BARS = 14
MIN_RISK_PCT = Decimal("0.05")     # risk under 0.05% of the price is inside the spread's noise
CENT = Decimal("0.01")
NOTE = "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."
EXCHANGE, CURRENCY, PRODUCT, TZ = "NSE", "INR", "MIS", "IST"
FLAT_BY = market.FLAT_BY          # 15:15, the latest flat-by for any day trade


def session_flat_by(day):
    """The latest flat-by on session `day` (market.flat_by: 15:05 before 2026-12-07, else 15:15)."""
    fn = getattr(market, "flat_by", None)
    return fn(day) if fn else FLAT_BY


def flat_by_reason(day):
    lim = session_flat_by(day)
    if lim >= FLAT_BY:
        return "every NSE day trade in this pack is flat by 15:15 IST"
    return ("on sessions before 7-Dec-2026 stocks with derivatives stop continuous trading at 15:15 for the closing "
            "auction and brokers square MIS off from 15:05, so day trades are flat by %s IST" % hm(lim))
WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


class PlanError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, from nsetrader.market)

def parse_now(text=None):
    """--now (IST) -> aware IST datetime; no text -> market.now_ist() ($NSETRADER_NOW or the clock).
    "2026-11-19 09:36", "2026-11-19T09:36", "09:36" (today), "...Z" or "+05:30" offsets."""
    if not text:
        return market.now_ist()
    t = str(text).strip()
    if t.upper().endswith(" IST"):
        t = t[:-4].strip()
    if re.match(r"^\d{1,2}:\d{2}$", t):
        t = "%s %s" % (market.now_ist().date().isoformat(), t.zfill(5))
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        if re.search(r"[+-]\d{2}:\d{2}$", t):
            return market.as_ist(datetime.datetime.fromisoformat(t.replace(" ", "T")))
        return market.parse_now(t)
    except ValueError:
        raise PlanError('--now wants an IST time like "2026-11-19 09:36" (or ...Z for UTC)')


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
    """09:35, 9:35 AM, 15:15, 3:15 PM -> time. A bare 1 to 8 o'clock means p.m. (the NSE
    session runs 09:15 to 15:30, so "3:10" is 15:10)."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*(?:([AaPp])\.?\s*[Mm]\.?)?\s*(?:IST)?\s*$", str(text))
    if not m:
        raise PlanError("%s wants an IST time like 09:35 or 15:15, not %r" % (what, text))
    h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
    if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
        raise PlanError("%s wants an IST time like 09:35 or 15:15, not %r" % (what, text))
    if ap == "p" and h != 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 8:
        h += 12
    return datetime.time(h, mi)


def hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def day_label(d):
    return d.strftime("%a %Y-%m-%d")


def closed_reason(d):
    """Why d is not an NSE session, or None when it is one."""
    if d.weekday() >= 5:
        return "a %s: NSE is closed on weekends" % d.strftime("%A")
    name = market.holiday_name(d)
    if name:
        return "an NSE holiday (%s)" % name
    return None


# ---------------------------------------------------------------- money math (Decimal, NSE tick)

def D(x, what="a number"):
    try:
        if isinstance(x, Decimal):
            return x
        if isinstance(x, float):
            return Decimal(repr(x))
        return Decimal(str(x).strip().lstrip("₹").replace("Rs", "").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise PlanError("%s is not a number: %r" % (what, x))


def tick(x, mode):
    """Round to the NSE tick with market.round_to_tick: 'up' (entry), 'down' (stop, target), 'nearest'."""
    return Decimal(repr(market.round_to_tick(D(x), mode))).quantize(CENT)


def tick_of(x):
    return Decimal(repr(market.tick_size(D(x))))


def money(x):
    """₹3,405.00 (Indian grouping, two decimals)."""
    return market.format_inr(D(x), 2)


def money_exact(x):
    """₹3,378.125: every decimal that matters, at least two."""
    q = D(x).normalize()
    dp = max(2, -q.as_tuple().exponent if q.as_tuple().exponent < 0 else 0)
    return market.format_inr(q, min(dp, 6))


def num(x):
    """1, 1.5, 2.25: a Decimal without trailing zeros."""
    return format(D(x).normalize(), "f")


def ratio(x):
    """reward:risk for people: 1.0, 1.5, 1.37."""
    s = "%.2f" % float(x)
    return s[:-1] if s.endswith("0") else s


def tick_words(t):
    return "the %s tick" % money_exact(t).replace(".00", "") if t >= 1 else "the %s tick" % money_exact(t)


def parse_stop(text):
    t = str(text).strip().lower()
    if t in ("or-mid", "or_mid", "mid", "or-midpoint"):
        return "or_mid", None
    if t in ("or-low", "or_low", "low"):
        return "or_low", None
    m = re.match(r"^(price|pct|atr):\s*(?:₹|rs\.?)?\s*([0-9][0-9,]*\.?[0-9]*)$", t)
    if not m:
        raise PlanError("--stop is or-mid, or-low, price:X, pct:X or atr:K (got %r)" % text)
    kind, val = m.group(1), D(m.group(2), "--stop")
    if val <= 0:
        raise PlanError("--stop %s needs a number above 0" % kind)
    if kind == "pct" and val >= 100:
        raise PlanError("--stop pct:X needs X under 100")
    return kind, val


def parse_target(text):
    t = str(text).strip()
    m = re.match(r"^([0-9]*\.?[0-9]+)\s*[Rr]$", t)
    if m:
        r = D(m.group(1), "--target")
        if r <= 0:
            raise PlanError("--target needs an R multiple above 0, like 1R or 2R")
        return "r", r
    m = re.match(r"^price:\s*(?:₹|rs\.?)?\s*([0-9][0-9,]*\.?[0-9]*)$", t.lower())
    if m:
        return "price", D(m.group(1), "--target")
    raise PlanError("--target is 2R, 1R, 1.5R ... or price:X (got %r)" % text)


def r_label(r):
    n = int(r) if r == r.to_integral_value() else None
    return "%sR (%s times the risk)" % (num(r), WORDS.get(n, num(r)))


def compute(entry, stop_rule, stop_param, target_rule, target_param, or_high=None, or_low=None,
            atr=None, atr_bars=None):
    """The stop, the target and the risk, on the NSE tick (Decimal rupees). Raises PlanError with the reason."""
    raw_e = D(entry, "the entry")
    if raw_e <= 0:
        raise PlanError("the entry price must be above ₹0")
    e = tick(raw_e, "up")
    entry_note = ""
    if abs(e - raw_e) >= Decimal("0.005"):      # float noise from a data feed is not worth a note
        entry_note = "entry %s is not on %s: rounded up to %s" % (money_exact(raw_e), tick_words(tick_of(raw_e)),
                                                                   money(e))
    detail = ""
    if stop_rule in ("or_mid", "or_low"):
        if or_high is None or or_low is None:
            raise PlanError("an %s stop needs the opening range (--or-high and --or-low)" % stop_rule.replace("_", "-"))
        oh, ol = tick(or_high, "nearest"), tick(or_low, "nearest")
        if oh <= ol:
            raise PlanError("the opening-range high %s must be above its low %s" % (money(oh), money(ol)))
        if stop_rule == "or_mid":
            raw = (oh + ol) / 2
            label = "opening-range midpoint"
            detail = "(%s + %s) / 2 = %s" % (money(oh), money(ol), money_exact(raw))
        else:
            raw, label = ol, "opening-range low"
    elif stop_rule == "price":
        raw, label = stop_param, "your price"
    elif stop_rule == "pct":
        raw = e * (1 - stop_param / 100)
        label = "%s%% under the entry" % num(stop_param)
        detail = "%s x (1 - %s%%) = %s" % (money(e), num(stop_param), money_exact(raw))
    elif stop_rule == "atr":
        if atr is None:
            raise PlanError("an atr stop needs the session's bars")
        a = D(round(atr, 6))
        raw = e - stop_param * a
        label = "%s x ATR(%d) under the entry" % (num(stop_param), atr_bars)
        detail = "ATR %s over the %d bars to the entry%s" % (
            money_exact(a.quantize(Decimal("0.0001"))), atr_bars, " (fewer than 14 so far)" if atr_bars < ATR_BARS else "")
    else:
        raise PlanError("unknown stop rule %r" % stop_rule)
    if raw <= 0:
        raise PlanError("the stop works out to %s: pick a stop above ₹0" % money_exact(raw))
    stop = tick(raw, "down")
    if stop != D(raw):
        words = "rounded down to %s" % tick_words(tick_of(raw))
        detail = (detail + ", " + words) if detail else "%s %s" % (money_exact(raw), words)
    if stop >= e:
        raise PlanError("the stop %s (%s) is at or above the entry %s: a long's stop goes under the entry"
                        % (money(stop), label, money(e)))
    if stop <= 0:
        raise PlanError("the stop works out to %s: pick a stop above ₹0" % money(stop))
    risk = e - stop
    floor_risk = e * MIN_RISK_PCT / 100
    if risk < floor_risk:
        raise PlanError("the stop is %s under the entry, less than 0.05%% of the price (%s on %s): too tight to "
                        "survive the spread, normal wiggle would stop you out. Widen it."
                        % (money(risk), money(floor_risk.quantize(CENT, rounding=ROUND_HALF_UP)), money(e)))
    if target_rule == "r":
        raw_t = e + target_param * risk
        t_label = r_label(target_param)
        t_detail = "%s + %s x %s = %s" % (money(e), num(target_param), money(risk), money_exact(raw_t))
    else:
        raw_t = target_param
        t_label = None
        t_detail = ""
    target = tick(raw_t, "down")
    if target != D(raw_t):
        words = "rounded down to %s" % tick_words(tick_of(raw_t))
        t_detail = (t_detail + ", " + words) if t_detail else "%s %s" % (money_exact(raw_t), words)
    if target <= e:
        raise PlanError("the target %s is at or below the entry %s: a long's target goes above it"
                        % (money(target), money(e)))
    rr = ((target - e) / risk).quantize(CENT, rounding=ROUND_HALF_UP)
    if t_label is None:
        t_label = "your price (%sR)" % ratio(rr)
    return {"entry": e, "stop": stop, "stop_label": label, "stop_detail": detail, "target": target,
            "target_r": target_param if target_rule == "r" else rr, "target_label": t_label,
            "target_detail": t_detail, "risk": risk, "reward_risk": rr, "tick": tick_of(e),
            "entry_note": entry_note}


# ---------------------------------------------------------------- bars for ATR (nsetrader.data)

def load_series(sym, interval, day, offline=None, now=None):
    """The symbol's bars as an nsetrader.data.Series: a saved fixture (--offline FILE or a folder
    of <SYMBOL>_<interval>.json[.gz]) or data.get_series (Moneycontrol; or the
    fixture provider when $NSETRADER_FIXTURES is set)."""
    if offline:
        path = offline
        if os.path.isdir(offline):
            path = data.fixture_path(sym, interval, [offline])
            if not path:
                raise PlanError("no %s in %s" % (data.fixture_filename(sym, interval), offline))
        if not os.path.exists(path):
            raise PlanError("no offline file %s" % path)
        try:
            s = data.read_fixture(path)
        except data.NoData as e:
            raise PlanError(str(e))
        try:
            same = symbols.normalize(s.symbol) == sym
        except ValueError:
            same = False
        if not same:
            raise PlanError("the bars file holds %s, not %s" % (s.symbol, sym))
        if s.interval != interval:
            raise PlanError("the bars file holds %s bars, not %s" % (s.interval, interval))
        return s
    now = now or market.now_ist()
    back = max(3, (now.date() - day).days + 3)
    try:
        return data.get_series(sym, interval, back)
    except data.DataError as e:
        raise PlanError(str(e))
    except (ValueError, OSError) as e:
        raise PlanError("could not load %s bars for %s: %s" % (interval, sym, e))


def session_bars(series, day, interval, upto_slot=None, now=None):
    """Closed, on-grid bars of one NSE session (09:15 to 15:30 IST), oldest first. A bar still
    forming at `now` is dropped."""
    step = INTERVALS[interval]
    if not market.is_trading_day(day):
        return []
    open_dt = market.session_open(day)
    close_dt = market.session_close(day)
    out = {}
    for i in range(len(series)):
        st = series.ist(i)
        if st.date() != day or not (open_dt <= st < close_dt):
            continue
        off = int((st - open_dt).total_seconds())
        if off % step:
            continue
        if now is not None and st + datetime.timedelta(seconds=step) > now:
            continue
        slot = off // step
        if upto_slot is not None and slot > upto_slot:
            continue
        out[slot] = {"t": series.t[i], "h": series.h[i], "l": series.l[i], "c": series.c[i]}
    return [out[k] for k in sorted(out)]


def atr_of(bars, n=ATR_BARS):
    """Average true range of the last n bars (all of them if fewer). The first
    bar of the session uses its own high - low (no overnight gap)."""
    trs, prev = [], None
    for b in bars:
        tr = b["h"] - b["l"]
        if prev is not None:
            tr = max(tr, abs(b["h"] - prev), abs(b["l"] - prev))
        trs.append(tr)
        prev = b["c"]
    use = trs[-n:]
    return sum(use) / len(use), len(use)


# ---------------------------------------------------------------- plan

def read_json(path, what):
    if not path or not os.path.exists(path):
        raise PlanError("no %s at %s" % (what, path))
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise PlanError("%s is not valid JSON: %s" % (path, e))


def read_config(path):
    cfg = dict(DEFAULTS)
    cfg["_from_config"] = set()
    if path and os.path.exists(path):
        doc = read_json(path, "config")
        if not isinstance(doc, dict):
            raise PlanError("%s is not a JSON object" % path)
        for k in DEFAULTS:
            if doc.get(k) is not None:
                cfg[k] = doc[k]
                cfg["_from_config"].add(k)
    return cfg


def resolve_flat_by(day, explicit, cfg, entry_time):
    """(HH:MM, note). Day trades are flat by market.flat_by(day) at the latest (15:15, or 15:05 before
    2026-12-07); a config or flag may set it earlier."""
    if explicit:
        what = "--flat-by"
    elif "flat_by" in cfg.get("_from_config", ()):
        what = "flat_by in the config"
    else:
        what = "flat_by"
    t = parse_clock(explicit or cfg.get("flat_by") or DEFAULTS["flat_by"], what)
    if t > FLAT_BY:
        raise PlanError("%s %s is after 15:15: every NSE day trade in this pack is flat by 15:15 IST (MIS "
                        "positions are squared off near the close). Use 15:15 or earlier." % (what, hm(t)))
    if t <= market.OPEN:
        raise PlanError("%s %s is at or before the 09:15 open: there is no session left to hold a trade" % (what, hm(t)))
    lim = session_flat_by(day)
    note = ""
    if what == "flat_by" and t > lim:              # no flag, no config: the session's own limit
        note = "not 15:15: %s" % flat_by_reason(day)
        t = lim
    elif t > lim:
        if explicit:
            raise PlanError("--flat-by %s is after the %s flat-by on %s: %s." % (hm(t), hm(lim), day.isoformat(),
                                                                               flat_by_reason(day)))
        note = "moved up from %s (%s): %s" % (hm(t), what, flat_by_reason(day))
        t = lim
    elif t < lim:
        note = "earlier than the %s default (%s)" % (hm(lim), what)
    if entry_time and entry_time >= t:
        raise PlanError("the entry at %s is at or after your flat-by %s: there is no time left to hold it"
                        % (hm(entry_time), hm(t)))
    return hm(t), note


def norm_symbol(raw, where):
    try:
        return symbols.normalize(raw)
    except ValueError as e:
        raise PlanError("%s: %s" % (where, e))


def gather(a):
    """The entry facts, from trader/entry.json or the flags."""
    if a.symbol and a.from_path:
        raise PlanError("use --from or --symbol, not both")
    if a.side in ("sell", "short"):
        raise PlanError("this pack plans longs only (no short selling on NSE here): no stops above a short entry. "
                        "Plan a buy instead.")
    if a.symbol:
        if a.entry is None:
            raise PlanError("--symbol needs --entry PRICE")
        if (a.or_high is None) != (a.or_low is None):
            raise PlanError("give both --or-high and --or-low, or neither")
        info = {"symbol": norm_symbol(a.symbol, "--symbol"), "entry": a.entry,
                "setup": a.setup or ("orb" if a.or_high is not None else "level"),
                "date": a.date, "entry_time": a.time, "entry_bar": a.entry_bar, "interval": a.interval or "5m",
                "or_high": a.or_high, "or_low": a.or_low, "or_minutes": a.or_minutes, "source": "flags"}
    else:
        path = a.from_path or os.path.join("trader", "entry.json")
        doc = read_json(path, "entry (run /trader-entry first, or give --symbol and --entry)")
        if not isinstance(doc, dict):
            raise PlanError("%s is not an entry" % path)
        if str(doc.get("side") or "buy").lower() not in ("buy", "long"):
            raise PlanError("%s is a %s: this pack plans longs only" % (path, doc.get("side")))
        if doc.get("status") != "triggered" and a.entry is None:
            raise PlanError("%s says %s is %s, not triggered: plan once it triggers, or give --entry PRICE to plan ahead"
                            % (path, doc.get("symbol"), doc.get("status") or "unknown"))
        orr = doc.get("opening_range") or {}
        if not doc.get("symbol"):
            raise PlanError("%s has no symbol or price" % path)
        info = {"symbol": norm_symbol(doc.get("symbol"), path),
                "entry": a.entry if a.entry is not None else doc.get("price"),
                "setup": a.setup or doc.get("setup") or "orb", "date": a.date or doc.get("date"),
                "entry_time": a.time or ((doc.get("close_time") or doc.get("time")) if a.entry is None else None),
                "entry_bar": a.entry_bar if a.entry_bar is not None else (doc.get("bar_index") if a.entry is None else None),
                "interval": a.interval or doc.get("interval") or "5m",
                "or_high": a.or_high if a.or_high is not None else orr.get("high"),
                "or_low": a.or_low if a.or_low is not None else orr.get("low"),
                "or_minutes": orr.get("minutes") or a.or_minutes, "source": path}
        if info["entry"] is None:
            raise PlanError("%s has no symbol or price" % path)
    if info["interval"] not in INTERVALS:
        raise PlanError("interval is 5m or 1m")
    return info


def plan_day(info, now):
    """(date, warnings). With no date: today while today's session can still take a day trade
    (before 15:15), else the next NSE session. A date that is not an NSE session is refused."""
    warnings = []
    today = now.date()
    if info["date"]:
        try:
            day = datetime.date.fromisoformat(str(info["date"])[:10])
        except ValueError:
            raise PlanError("date wants YYYY-MM-DD, not %r" % info["date"])
    else:
        if market.is_trading_day(today) and now.time() < session_flat_by(today):
            day = today
        else:
            day = market.next_trading_day(today)
            why = closed_reason(today)
            warnings.append("No date given and %s: this plan is for the next NSE session, %s."
                            % ("today (%s) is %s" % (day_label(today), why) if why else
                               "today's session is past its %s flat-by" % hm(session_flat_by(today)),
                               day_label(day)))
    why = closed_reason(day)
    if why:
        raise PlanError("%s is %s: there is no session to plan. The next NSE session is %s."
                        % (day_label(day), why, day_label(market.next_trading_day(day))))
    hw = market.holiday_warning(day.year)
    if hw:
        warnings.append(hw + " (weekdays are treated as sessions).")
    return day, warnings


def build_plan(a, now):
    info = gather(a)
    cfg = read_config(a.config)
    stop_text = a.stop
    if not stop_text:
        if info["setup"] != "orb":
            raise PlanError("a %s setup has no opening-range stop to default to: give --stop price:X, pct:X or atr:K"
                            % info["setup"])
        stop_text = "or-mid"
    stop_rule, stop_param = parse_stop(stop_text)
    target_rule, target_param = parse_target(a.target or "2R")
    day, warnings = plan_day(info, now)
    entry_time = parse_clock(info["entry_time"], "the entry time") if info["entry_time"] else None
    atr = atr_n = atr_source = None
    if stop_rule == "atr":
        s = load_series(info["symbol"], info["interval"], day, a.offline, now)
        atr_source = "offline" if a.offline else s.provider
        bars = session_bars(s, day, info["interval"], info["entry_bar"], now)
        if len(bars) < 3:
            raise PlanError("an atr stop needs at least 3 closed %s bars of %s on %s by the entry; found %d"
                            % (info["interval"], info["symbol"], day, len(bars)))
        atr, atr_n = atr_of(bars)
    c = compute(info["entry"], stop_rule, stop_param, target_rule, target_param, info["or_high"], info["or_low"],
                atr, atr_n)
    flat_by, flat_note = resolve_flat_by(day, a.flat_by, cfg, entry_time)
    orr = None
    if info["or_high"] is not None and info["or_low"] is not None:
        orr = {"high": float(tick(info["or_high"], "nearest")), "low": float(tick(info["or_low"], "nearest")),
               "minutes": int(info["or_minutes"] or 15)}
    plan = {"created_by": "trader-exit", "symbol": info["symbol"], "side": "buy", "date": day.isoformat(),
            "setup": info["setup"], "entry": float(c["entry"]),
            "entry_time": hm(entry_time) if entry_time else None,
            "entry_bar": info["entry_bar"], "interval": info["interval"], "opening_range": orr,
            "stop": float(c["stop"]), "stop_rule": stop_rule, "stop_label": c["stop_label"],
            "target": float(c["target"]), "target_r": float(c["target_r"]), "target_label": c["target_label"],
            "risk_per_share": float(c["risk"]), "reward_risk": float(c["reward_risk"]), "flat_by": flat_by,
            "stop_detail": c["stop_detail"], "created_at": now.replace(microsecond=0).isoformat(), "note": NOTE,
            # NSE additions (docs/skills/trader-exit.md)
            "exchange": EXCHANGE, "currency": CURRENCY, "product": PRODUCT, "timezone": TZ,
            "tick_size": float(c["tick"]), "target_detail": c["target_detail"], "disclaimer": DISCLAIMER}
    if atr is not None:
        plan["atr"] = round(atr, 4)
        plan["atr_bars"] = atr_n
        plan["atr_source"] = atr_source            # "moneycontrol", "yahoo", "fixture" or "offline"
    if c["entry_note"]:
        warnings.append(c["entry_note"][0].upper() + c["entry_note"][1:] + ".")
    if flat_note:
        warnings.append("Flat-by %s: %s." % (flat_by, flat_note))
    if entry_time:
        lo = parse_clock(cfg.get("no_entries_before") or DEFAULTS["no_entries_before"], "no_entries_before")
        hi = parse_clock(cfg.get("no_entries_after") or DEFAULTS["no_entries_after"], "no_entries_after")
        if not lo <= entry_time < hi:
            warnings.append("The entry at %s IST is outside the %s-%s entry window: trader-risk blocks a new entry then."
                            % (hm(entry_time), hm(lo), hm(hi)))
        elif info["setup"] == "orb" and entry_time <= market.ORB_END:
            warnings.append("The entry at %s IST is inside the 09:15-09:30 opening range: an opening-range breakout "
                            "triggers on a bar that closes after 09:30." % hm(entry_time))
    mrr = cfg.get("min_reward_risk")
    try:
        if mrr is not None and c["reward_risk"] < D(mrr):
            warnings.append("Reward:risk %s is under your min_reward_risk %s in the config: trader-risk checks that."
                            % (ratio(c["reward_risk"]), num(D(mrr))))
    except PlanError:
        pass
    today = now.date()
    if day != today and not any(w.startswith("No date given") for w in warnings):
        warnings.append("This plan is for %s, not today (%s)." % (day.isoformat(), today.isoformat()))
    return plan, warnings


BAR_WORDS = {"5m": "5-minute", "1m": "1-minute", "15m": "15-minute", "60m": "hourly", "1d": "daily"}


def is_swing(plan):
    """A trader-pick swing plan (CNC delivery, daily bars, held over several sessions), not a day trade."""
    if str(plan.get("product") or "").upper() == "CNC" or str(plan.get("mode") or "").lower() == "swing":
        return True
    if str(plan.get("interval") or "").lower() == "1d":
        return True
    d, h = str(plan.get("date") or "")[:10], str(plan.get("hold_until") or "")[:10]
    return bool(d and h and h != d)


def _day(text):
    try:
        return datetime.date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return None


def describe(plan):
    day = datetime.date.fromisoformat(plan["date"])
    setup = {"orb": "opening-range breakout", "level": "close above a level"}.get(plan["setup"], plan["setup"])
    if is_swing(plan):
        return describe_swing(plan, day, plan.get("setup_label") or str(setup or "swing").replace("_", " "))
    e = D(plan["entry"])
    risk = D(plan["risk_per_share"])
    pct = (risk / e * 100).quantize(CENT, rounding=ROUND_HALF_UP)
    when = ""
    if plan.get("entry_time"):
        when = " at %s IST" % plan["entry_time"]
        if plan.get("entry_bar") is not None:
            when += " (bar %d)" % plan["entry_bar"]
    out = ["Exit plan: %s long on %s (%s intraday), %s, %s on %s bars" % (
        plan["symbol"], plan.get("exchange") or EXCHANGE, plan.get("product") or PRODUCT, day_label(day), setup,
        BAR_WORDS.get(str(plan.get("interval")), "%s" % plan.get("interval")))]
    out.append("  Entry         %s%s" % (money(plan["entry"]), when))
    out.append("  Stop          %s  %s%s" % (money(plan["stop"]), plan["stop_label"],
                                             (": " + plan["stop_detail"]) if plan.get("stop_detail") else ""))
    out.append("  Target        %s  %s%s" % (money(plan["target"]), plan["target_label"],
                                             (": " + plan["target_detail"]) if plan.get("target_detail") else ""))
    out.append("  Risk a share  %s (%s%% of the entry)" % (money(plan["risk_per_share"]), pct))
    out.append("  Reward:risk   %s" % ratio(plan["reward_risk"]))
    out.append("  Flat by       %s IST, win or lose: no overnight hold" % plan["flat_by"])
    out.append("Set before the entry. If price hits the stop, you are out; never move it further away.")
    out.append(NOTE)
    out.append(DISCLAIMER)
    return out


def describe_swing(plan, day, setup):
    """A swing (CNC) plan from trader-pick: held over sessions, the time exit on hold_until, no same-day flat-by."""
    e = D(plan["entry"])
    risk = D(plan["risk_per_share"])
    pct = (risk / e * 100).quantize(CENT, rounding=ROUND_HALF_UP)
    hold = _day(plan.get("hold_until"))
    valid = _day(plan.get("valid_until"))
    span = ("%s to %s" % (day_label(day), day_label(hold))) if hold and hold != day else day_label(day)
    out = ["Exit plan: %s long on %s (%s swing, delivery), %s, %s on %s bars" % (
        plan["symbol"], plan.get("exchange") or EXCHANGE, plan.get("product") or "CNC", span, setup,
        BAR_WORDS.get(str(plan.get("interval")), str(plan.get("interval") or "daily")))]
    how = {"stop": "buy above", "limit": "buy at or under", "market": "buy at about"}.get(
        str(plan.get("entry_type") or "").lower(), "entry")
    out.append("  Entry         %s %s%s" % (how, money(plan["entry"]),
                                          (", valid until %s" % day_label(valid)) if valid else ""))
    out.append("  Stop          %s  %s%s" % (money(plan["stop"]), plan["stop_label"],
                                             (": " + plan["stop_detail"]) if plan.get("stop_detail") else ""))
    out.append("  Target        %s  %s%s" % (money(plan["target"]), plan["target_label"],
                                             (": " + plan["target_detail"]) if plan.get("target_detail") else ""))
    out.append("  Risk a share  %s (%s%% of the entry)" % (money(plan["risk_per_share"]), pct))
    out.append("  Reward:risk   %s" % ratio(plan["reward_risk"]))
    te = plan.get("time_exit") if isinstance(plan.get("time_exit"), dict) else {}
    at = str(te.get("at") or "")
    when = at[11:16] if len(at) >= 16 else plan.get("flat_by")
    if hold:
        out.append("  Time exit     %s, by %s IST: if neither the stop nor the target has hit, sell (a CNC holding "
                   "is carried overnight; the broker never squares it off)" % (day_label(hold), when))
    else:
        out.append("  Time exit     the plan has no hold_until: decide the last session before you enter")
    if plan.get("trail"):
        out.append("  Trail         %s" % plan["trail"])
    out.append("Set before the entry. After the fill the stop and target go on one GTT OCO (trader-broker protect). "
               "If price hits the stop, you are out; never move it further away.")
    out.append(NOTE)
    out.append(DISCLAIMER)
    return out


def _write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def cmd_plan(a):
    now = parse_now(a.now)
    with pinned_clock(now):
        plan, warnings = build_plan(a, now)
    if a.write:
        _write_json(a.write, plan)
    if a.json:
        print(json.dumps(dict(plan, warnings=warnings), indent=2))
        return 0
    for line in describe(plan):
        print(line)
    for w in warnings:
        print("Note: " + w)
    if a.write:
        print("Wrote %s." % a.write)
    print("Next: /trader-timemachine replays it, then /trader-budget sizes it to your max loss in rupees. "
          "Nothing was placed.")
    return 0


def cmd_show(a):
    if not os.path.exists(a.plan):
        print("No plan at %s yet. Make one: exit.py plan --write" % a.plan)
        return 1
    plan = read_json(a.plan, "plan")
    if not isinstance(plan, dict):
        raise PlanError("%s is not a plan: make a new plan with exit.py plan --write" % a.plan)
    if str(plan.get("direction") or "").lower() == "short" or str(plan.get("side") or "buy").lower() in ("sell", "short"):
        raise PlanError("%s is an intraday SHORT plan (%s, from trader-pick): trader-exit plans and shows longs only. "
                        "Its stop (above the entry), target (below it) and exit steps are in the plan itself; size it "
                        "with /trader-budget and check it with /trader-risk" % (a.plan, plan.get("symbol") or "?"))
    for k in ("symbol", "date", "entry", "stop", "target", "risk_per_share", "reward_risk", "flat_by"):
        if plan.get(k) is None:
            raise PlanError("%s is missing %r: make a new plan with exit.py plan --write" % (a.plan, k))
    if a.json:
        print(json.dumps(plan, indent=2))
        return 0
    for line in describe(dict({"setup": "orb", "interval": "5m", "stop_label": "", "target_label": ""}, **plan)):
        print(line)
    today = parse_now(a.now).date().isoformat()
    if is_swing(plan):
        hold = str(plan.get("hold_until") or plan["date"])[:10]
        if today < plan["date"]:
            print("Note: this swing starts on %s (today is %s, IST)." % (plan["date"], today))
        elif today > hold:
            print("Note: this swing plan ended on %s (hold_until); today is %s (IST). Make a new plan."
                  % (hold, today))
        print("trader-timemachine replays day trades only; trader-pick already simulated this swing on daily bars.")
    elif plan["date"] != today:
        print("Note: this plan is for %s, not today (%s, IST)." % (plan["date"], today))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Exit Planner (trader-exit, NSE): the stop and target before the entry.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan", help="set the stop and target")
    p.add_argument("--from", dest="from_path", metavar="PATH", help="entry.json to plan from (default trader/entry.json)")
    p.add_argument("--symbol", help="NSE symbol, e.g. M&M.NS (a bare code gets .NS)")
    p.add_argument("--entry", type=float, help="entry price in rupees (or a plan-ahead price with --from)")
    p.add_argument("--or-high", type=float)
    p.add_argument("--or-low", type=float)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--setup", choices=["orb", "level"])
    p.add_argument("--date", help="session date YYYY-MM-DD (default: the entry's, or today's NSE session)")
    p.add_argument("--time", help="entry time IST, the entry bar's close, e.g. 09:35")
    p.add_argument("--entry-bar", type=int)
    p.add_argument("--interval", choices=["5m", "1m"])
    p.add_argument("--side", default="buy", choices=["buy", "long", "sell", "short"], help="buy only (long only)")
    p.add_argument("--stop", help="or-mid (orb default), or-low, price:X, pct:X, atr:K")
    p.add_argument("--target", help="2R (default), 1R, 1.5R, price:X")
    p.add_argument("--flat-by", help="HH:MM IST (default: config flat_by, else market.flat_by: 15:15, 15:05 "
                                     "before 2026-12-07; never later)")
    p.add_argument("--config", default=os.path.join("trader", "config.json"))
    p.add_argument("--offline", metavar="PATH", help="a saved Series fixture (or a folder of them) for an atr stop")
    p.add_argument("--now", help='pretend it is this IST time, e.g. "2026-11-19 09:36"')
    p.add_argument("--write", nargs="?", const=os.path.join("trader", "plan.json"), metavar="PATH",
                   help="save the plan (default trader/plan.json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show", help="print the current plan")
    p.add_argument("--plan", default=os.path.join("trader", "plan.json"))
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"plan": cmd_plan, "show": cmd_show}[a.cmd](a)
    except PlanError as e:
        print("exit.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
