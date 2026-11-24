#!/usr/bin/env python3
"""Entry Timer for trader-entry, NSE India: watches a setup bar by bar and says the moment to get in.
Standard library only (Python 3.9+). Long side only. It never places an order.

    python3 entry.py check TCS.NS                              # 15-minute opening range, 5-minute bars
    python3 entry.py check TCS.NS --now "2026-11-23 09:45" --offline tests/fixtures/skills/trader-entry
    python3 entry.py check M&M.NS --setup level --level 3540   # first close above a price
    python3 entry.py check RELIANCE.NS --interval 1m --min-volume-x 1.5 --write
    python3 entry.py watch BAJAJ-AUTO.NS --every 30 --until 14:30   # one line per closed bar
    python3 entry.py watchlist                                 # every hit in trader/watchlist.json

Setups (longs only):
  orb    opening-range breakout. The range is the high and low of the first --or-minutes (default 15:
         the 09:15, 09:20 and 09:25 five-minute bars, 09:15 to 09:30 IST). It triggers on the first
         COMPLETED bar after the range that CLOSES above the range high. A wick above is not a trigger.
  level  the first completed bar that closes above --level (for example the previous session's high
         from trader-scanner). The level is rounded UP to the NSE tick (nsetrader.market.round_to_tick).
  --min-volume-x X  the trigger bar also needs at least X times the average volume of the
         opening-range bars (the 09:15 bar carries the opening print after NSE's pre-open auction, so
         1.0 is already a high bar).

A trigger's time is the trigger bar's CLOSE time (the 09:40 bar closes at 9:45 AM IST) and its price is
that close, to the paisa. Only bars on the 09:15 grid count and a bar counts only once it has closed:
now >= its start + the interval. With live (delayed) data the newest bar also has to settle: it counts
once the provider has a later bar or a minute has passed since its close.

Statuses: triggered; waiting (not open yet, range still forming, or no close above the level yet);
expired (no trigger before no_entries_after, 14:30 IST: entries are allowed 09:30 <= close < 14:30, the
same half-open window as nsetrader.market); no-data (NSE is closed today, a weekend or an NSE holiday
from nsetrader.market, or the provider sent no bars). Every day trade is flat by market.flat_by(session
date): 15:05 IST for sessions before 7-Dec-2026 (stocks with derivatives go into the closing auction at
15:15 and brokers square MIS off from 15:05), 15:15 IST from then on. Bars that start at or after
market.continuous_end(day) (15:15 for those stocks until 4-Dec-2026) are auction placeholders, not bars.

trader/config.json (optional): "no_entries_before" (09:30), "no_entries_after" (14:30) and "flat_by"
(15:15), IST. flat_by is never later than market.flat_by(day), and no_entries_after never later than flat_by.

watch wakes just after each bar closes, re-polls every --every seconds (default 30) while the provider
has not posted the new bar, prints one line per closed bar and stops on a trigger (exit 0, writes
trader/entry.json), on expiry, at the close or at --until (exit 1). With --now, --offline or a pinned
$NSETRADER_NOW it runs on a simulated clock and replays the day without sleeping.

Data: nsetrader.data.get_series (Yahoo, then Moneycontrol; TLS through nsetrader.net; free, delayed,
unofficial). --offline PATH reads a saved nsetrader fixture (<SYMBOL>_<interval>.json[.gz], or a folder of
them) instead; bars that have not closed by the clock are left out, so a replay never peeks ahead.
Without --now, an offline file is read as of the close of its last bar.

Exit codes: check 0 = triggered, 1 = anything else or an error. watch 0 on a trigger, 1 otherwise.
watchlist 0 when at least one symbol triggered.
"""

import argparse
import contextlib
import datetime
import json
import os
import re
import sys
import time

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, data, market, net, symbols as nse  # noqa: E402

PAUSE = 0.0      # seconds between symbols in `watchlist` (the data layer already paces each host)
GRACE = 2        # seconds after a bar closes before watch asks for it
SETTLE = 60      # seconds a closed bar may wait for delayed data to catch up
LOOKBACK_DAYS = 4
INTERVALS = {"1m": 60, "5m": 300}
DEFAULTS = {"no_entries_before": "09:30", "no_entries_after": "14:30", "flat_by": "15:15"}
PROVIDER_LABEL = {"yahoo": "Yahoo", "moneycontrol": "Moneycontrol", "nse-bhavcopy": "NSE bhavcopy",
                  "fixture": "saved fixture"}


class EntryError(Exception):
    pass


# ---------------------------------------------------------------- time (IST)

def now_ist():
    return market.now_ist().replace(microsecond=0)


def parse_now(text):
    """--now -> aware IST datetime. "2026-11-23 10:15" (or ...T10:15, or just 10:15 for today) is IST;
    an offset or Z makes it absolute."""
    if not text:
        return now_ist()
    t = text.strip()
    if t.upper().endswith(" IST"):
        t = t[:-4].strip()
    if re.match(r"^\d{1,2}:\d{2}(:\d{2})?$", t):
        t = "%s %s" % (now_ist().date().isoformat(), t.zfill(5) if t.count(":") == 1 else t.zfill(8))
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        return market.parse_now(t).replace(microsecond=0)
    except ValueError:
        raise EntryError('--now wants an IST time like "2026-11-23 10:15" (or ...+05:30, or ...Z for UTC)')


def parse_hhmm(text, what):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(text))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise EntryError("%s wants an IST time like 14:30, not %r" % (what, text))
    return datetime.time(int(m.group(1)), int(m.group(2)))


def hm(t):
    """10:10, 09:45: the contract's wall-clock form."""
    return "%02d:%02d" % (t.hour, t.minute)


def short(t):
    """9:45, 10:10: for sentences."""
    return "%d:%02d" % (t.hour, t.minute)


def ampm(t):
    h = t.hour % 12 or 12
    return "%d:%02d %s" % (h, t.minute, "AM" if t.hour < 12 else "PM")


def iso(dt):
    return market.as_ist(dt).replace(microsecond=0).isoformat()


def at_ist(day, t):
    return datetime.datetime.combine(day, t, market.IST)


def closed_reason(d):
    """Why NSE has no session on d, or None when d is a trading day."""
    if market.is_trading_day(d):
        return None
    if d.weekday() >= 5:
        return "weekend"
    name = market.holiday_name(d) or "holiday"
    if market.is_muhurat(d):
        return "NSE holiday: %s; only the evening Muhurat session runs, treated as closed" % name
    return "NSE holiday: " + name


def next_open(d):
    return "%s 09:15" % market.next_trading_day(d).isoformat()


def inr(x):
    return market.format_inr(x)


def r2(x):
    return None if x is None else round(float(x), 2) + 0.0   # + 0.0 turns -0.0 into 0.0


# ---------------------------------------------------------------- data

def norm_symbol(sym):
    try:
        return nse.normalize(sym)
    except ValueError as e:
        raise EntryError(str(e))


@contextlib.contextmanager
def pinned(now):
    """Run the data layer as of `now` (through $NSETRADER_NOW), then put the old value back."""
    old = os.environ.get("NSETRADER_NOW")
    if now is not None:
        os.environ["NSETRADER_NOW"] = market.as_ist(now).strftime("%Y-%m-%d %H:%M:%S")
    try:
        yield
    finally:
        if now is not None:
            if old is None:
                os.environ.pop("NSETRADER_NOW", None)
            else:
                os.environ["NSETRADER_NOW"] = old


def cut(series, now):
    """Only the bars that have closed by `now` (an honest replay: no peeking at a bar in progress)."""
    end = int(market.as_ist(now).timestamp())
    last = -1
    for i in range(len(series)):
        if series.bar_end(i) <= end:
            last = i
        else:
            break
    return series.slice(0, last + 1)


def _same(a, b):
    try:
        return nse.normalize(a) == nse.normalize(b)
    except ValueError:
        return str(a).upper() == str(b).upper()


def load_offline(path, sym, interval):
    """A saved nsetrader fixture for sym: one file, or <dir>/<SYMBOL>_<interval>.json[.gz]."""
    if os.path.isdir(path):
        p = data.fixture_path(sym, interval, [path])
        fine = None
        if p is None:
            for finer in ("1m",) if interval == "5m" else ():
                fine = data.fixture_path(sym, finer, [path])
                if fine:
                    break
        if p is None and fine is None:
            raise EntryError("no offline file for %s in %s (want %s)" % (sym, path, data.fixture_filename(sym, interval)))
        try:
            s = data.read_fixture(p or fine)
        except data.NoData as e:
            raise EntryError(str(e))
        if not _same(s.symbol, sym):
            raise EntryError("the chart file holds %s, not %s" % (s.symbol, sym))
        if p is None:
            s = data.resample(s, interval)
    elif os.path.isfile(path):
        try:
            s = data.read_fixture(path)
        except data.NoData as e:
            raise EntryError(str(e))
        if not _same(s.symbol, sym):
            raise EntryError("the chart file holds %s, not %s" % (s.symbol, sym))
        if s.interval != interval:
            raise EntryError("%s has %s bars, not %s: use --interval %s" % (s.symbol, s.interval, interval, s.interval))
    else:
        raise EntryError("no offline file %s" % path)
    s.symbol = sym
    if s.provider != "fixture":
        s.notes.append("fixture (provider at capture: %s)" % s.provider)
        s.capture_provider = s.provider
        s.provider = "fixture"
    return s


def prev_close_offline(path, sym, day, intraday):
    """The close of the session before `day`: the daily fixture when there is one, else the last
    intraday close of the session before."""
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    p = data.fixture_path(sym, "1d", [folder])
    if p:
        try:
            d = data.read_fixture(p)
            for i in range(len(d) - 1, -1, -1):
                if d.date(i) < day:
                    return r2(d.c[i])
        except data.NoData:
            pass
    for i in range(len(intraday) - 1, -1, -1):
        if intraday.date(i) < day:
            return r2(intraday.c[i])
    return None


def prev_close_live(sym, day, providers=None):
    try:
        d = data.get_series(sym, "1d", 15, providers=providers)
    except Exception:
        return None
    for i in range(len(d) - 1, -1, -1):
        if d.date(i) < day:
            return r2(d.c[i])
    return None


def chart_from_series(s, prev_close=None, settle=False):
    """A Series -> the plain chart dict evaluate() reads."""
    bars = [{"t": int(s.t[i]), "o": float(s.o[i]), "h": float(s.h[i]), "l": float(s.l[i]), "c": float(s.c[i]),
             "v": int(s.v[i] or 0)} for i in range(len(s))]
    captured = getattr(s, "capture_provider", None)
    if captured is None:
        for n in s.notes:
            m = re.search(r"provider at capture: ([\w-]+)", n)
            if m:
                captured = m.group(1)
    return {"symbol": s.symbol, "interval": s.interval, "provider": s.provider, "bars": bars,
            "prev_close": prev_close, "data_time": None, "settle": bool(settle), "notes": list(s.notes),
            "captured_from": captured if s.provider == "fixture" else None}


def source_label(provider, captured=None):
    if provider == "fixture":
        return "saved fixture of %s bars" % PROVIDER_LABEL.get(captured, captured) if captured else "saved fixture"
    return PROVIDER_LABEL.get(provider, provider or "no data")


def empty_chart(sym, interval, provider=None):
    return {"symbol": sym, "interval": interval, "provider": provider, "bars": [], "prev_close": None,
            "data_time": None, "settle": False, "notes": []}


def get_chart(sym, interval, now, offline=None, providers=None, pin=False):
    """Bars for one NSE symbol as of `now`: a saved fixture (cut at the clock) or the data layer."""
    if offline:
        s = cut(load_offline(offline, sym, interval), now)
        day = market.as_ist(now).date()
        return chart_from_series(s, prev_close_offline(offline, sym, day, s), settle=False)
    day = market.as_ist(now).date()
    with pinned(now if pin else None):
        try:
            s = data.get_series(sym, interval, LOOKBACK_DAYS, providers=providers, use_cache=False)
        except data.DataError as e:
            raise EntryError(str(e))
        except ValueError as e:
            raise EntryError(str(e))
        prev = prev_close_live(sym, day, providers)
    clock_pinned = pin or bool(os.environ.get("NSETRADER_NOW"))
    if clock_pinned:
        # a replay of a past moment: the provider already has the bar that was "in progress" then, with
        # its final prices, so keep only the bars that had closed (no peeking)
        s = cut(s, now)
    return chart_from_series(s, prev, settle=(s.provider != "fixture" and not clock_pinned))


# ---------------------------------------------------------------- the rule

def read_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except ValueError as e:
            raise EntryError("%s is not valid JSON: %s" % (path, e))
        if isinstance(doc, dict):
            for k in DEFAULTS:
                if doc.get(k):
                    cfg[k] = doc[k]
    return resolve_config(cfg)


def resolve_config(cfg):
    """Fill defaults, check the times, and keep the window inside the day-trade rules: flat_by is never
    later than 15:15 and no_entries_after never later than flat_by."""
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (cfg or {}).items() if v})
    notes = list(out.get("notes") or [])
    for k in DEFAULTS:
        parse_hhmm(out[k], k)
    flat = parse_hhmm(out["flat_by"], "flat_by")
    if flat > market.FLAT_BY:
        notes.append("flat_by %s is later than %s; every day trade is flat by %s" % (out["flat_by"], hm(market.FLAT_BY),
                                                                                     hm(market.FLAT_BY)))
        flat = market.FLAT_BY
        out["flat_by"] = hm(flat)
    after = parse_hhmm(out["no_entries_after"], "no_entries_after")
    if after > flat:
        notes.append("no_entries_after %s is after the %s flat-by; using %s" % (out["no_entries_after"], hm(flat), hm(flat)))
        out["no_entries_after"] = hm(flat)
    out["notes"] = notes
    return out


def day_window(day, cfg):
    """(flat_by, no_entries_after, notes) for session `day`: the config's flat-by, never later than
    market.flat_by(day) (15:05 for sessions before 7-Dec-2026, when stocks with derivatives go into the
    closing auction at 15:15 and brokers square MIS off from 15:05; 15:15 from then on), and the entry
    cutoff never later than that flat-by."""
    notes = []
    flat = parse_hhmm(cfg["flat_by"], "flat_by")
    rule = market.flat_by(day)
    if flat > rule:
        flat = rule
    after = parse_hhmm(cfg["no_entries_after"], "no_entries_after")
    if after > flat:
        notes.append("no new entries from %s IST, the flat-by for %s (not %s)" % (hm(flat), day.isoformat(),
                                                                               cfg["no_entries_after"]))
        after = flat
    return flat, after, notes


def evaluate(chart, now, setup="orb", or_minutes=15, interval="5m", level=None, min_volume_x=None, cfg=None):
    """Pure function: the setup's status at `now` (aware IST) from one session's bars."""
    cfg = resolve_config(cfg)
    if interval not in INTERVALS:
        raise EntryError("--interval is 5m or 1m")
    step = INTERVALS[interval]
    if or_minutes <= 0 or (or_minutes * 60) % step or or_minutes > 120:
        raise EntryError("--or-minutes must be a whole number of %s bars, at most 120" % interval)
    if setup not in ("orb", "level"):
        raise EntryError("--setup is orb or level")
    if setup == "level" and level is None:
        raise EntryError("--setup level needs --level PRICE (for example the previous session's high)")
    n_or = or_minutes * 60 // step
    local = market.as_ist(now).replace(microsecond=0)
    day = local.date()
    res = {"symbol": chart["symbol"], "setup": setup, "side": "buy", "date": day.isoformat(),
           "interval": interval, "or_minutes": or_minutes, "now": local.strftime("%Y-%m-%d %H:%M:%S"),
           "timezone": "IST", "status": "waiting", "phase": "", "reason": "", "opening_range": None, "level": None,
           "trigger": None, "last": None, "forming": None, "min_volume_x": min_volume_x,
           "prev_close": chart.get("prev_close"), "provider": chart.get("provider"),
           "captured_from": chart.get("captured_from"),
           "calendar_known": day.year in market.known_years(), "warnings": list(cfg.get("notes") or []),
           "data_time": None, "_bars": []}
    if not res["calendar_known"]:
        res["warnings"].append(market.holiday_warning(day.year))
    why = closed_reason(day)
    if why:
        res.update(status="no-data", phase="closed", reason="NSE is closed today (%s)" % why, next_open=next_open(day))
        return res
    open_dt = market.session_open(day)
    close_dt = market.session_close(day)
    open_ts = int(open_dt.timestamp())
    before = at_ist(day, parse_hhmm(cfg["no_entries_before"], "no_entries_before"))
    flat_t, cutoff_t, day_notes = day_window(day, cfg)
    res["warnings"].extend(day_notes)
    cutoff = at_ist(day, cutoff_t)
    flat = at_ist(day, flat_t)
    fo = nse.is_fo(chart["symbol"])
    cont_end = at_ist(day, market.continuous_end(day, fo=fo))   # 15:15 for a closing-auction stock before 7-Dec-2026
    or_end = open_dt + datetime.timedelta(minutes=or_minutes)
    res.update(opens=hm(open_dt), closes=hm(close_dt), continuous_until=hm(cont_end), no_entries_before=hm(before),
               no_entries_after=hm(cutoff), flat_by=hm(flat))

    by_slot = {}
    for b in chart["bars"]:
        if (b["t"] - open_ts) % step:
            continue                       # off the 09:15 grid: not a bar of this interval
        et = market.to_ist(b["t"])
        if et.date() != day or not (open_dt <= et < cont_end):
            continue                       # outside the continuous session (or a closing-auction placeholder)
        sl = (b["t"] - open_ts) // step
        by_slot[sl] = dict(b, et=et, end=et + datetime.timedelta(seconds=step), slot=sl)
    bars, pending = [], None
    now_ts = int(local.timestamp())
    top = max(by_slot) if by_slot else -1
    settle = bool(chart.get("settle"))
    src = PROVIDER_LABEL.get(chart.get("provider"), chart.get("provider") or "the provider")
    for sl in sorted(by_slot):
        b = by_slot[sl]
        end_ts = b["t"] + step
        if end_ts <= now_ts:
            # Closed by the clock. On live, delayed data it counts once the provider has caught up:
            # a later bar exists, or a minute has passed since the close.
            if not settle or sl < top or now_ts >= end_ts + SETTLE:
                bars.append(b)
            else:
                pending = b
                res["forming"] = {"bar_start": hm(b["et"]), "closes": ampm(b["end"]), "price": r2(b["c"])}
                res["lag_note"] = ("the %s bar closed by the clock at %s; it counts once %s posts a later bar or a "
                                   "minute has passed (delayed data)" % (short(b["et"]), short(b["end"]), src))
        elif b["et"] <= local:
            res["forming"] = {"bar_start": hm(b["et"]), "closes": ampm(b["end"]), "price": r2(b["c"])}
    res["_bars"] = bars
    res["bars_closed"] = len(bars)
    if bars:
        res["data_time"] = bars[-1]["end"].strftime("%Y-%m-%d %H:%M:%S")

    if local < open_dt:
        res.update(phase="pre-open", reason="NSE opens at 9:15 IST%s" % (
            " and the %d-minute range is set at %s" % (or_minutes, short(or_end)) if setup == "orb" else ""))
        return res

    or_bars = [b for b in bars if b["slot"] < n_or]
    avg_vol = (sum(b["v"] for b in or_bars) / float(len(or_bars))) if or_bars else None
    if or_bars:
        res["opening_range"] = {"high": r2(max(b["h"] for b in or_bars)), "low": r2(min(b["l"] for b in or_bars)),
                                "minutes": or_minutes, "bars": len(or_bars), "of": n_or,
                                "complete": local >= or_end, "avg_volume": int(round(avg_vol))}
    if setup == "orb":
        if local < or_end:
            res.update(phase="forming", reason="%d of %d range bars closed; the range is set at %s IST" % (
                len(or_bars), n_or, short(or_end)))
            return res
        if not or_bars:
            res.update(status="no-data", phase="open", reason="%s sent no bars for the opening range" % src)
            return res
        lvl = max(b["h"] for b in or_bars)
    else:
        lvl = float(level)
    res["level"] = r2(lvl)

    first_slot = n_or if setup == "orb" else 0
    trig, thin = None, []
    for b in bars:
        if b["slot"] < first_slot or b["end"] < before or b["end"] >= cutoff:
            continue                       # entries 09:30 <= close < 14:30 (half-open, like nsetrader.market)
        if b["c"] > lvl:
            vx = (b["v"] / avg_vol) if avg_vol else None
            if min_volume_x and (vx is None or vx < min_volume_x):
                thin.append(b)
                continue
            trig = b
            break
    last = bars[-1] if bars else None
    if last:
        res["last"] = {"bar_start": hm(last["et"]), "close": r2(last["c"]),
                       "vs_level_pct": r2(100.0 * (last["c"] / lvl - 1))}

    if trig:
        vx = (trig["v"] / avg_vol) if avg_vol else None
        res.update(status="triggered", phase="open" if local < close_dt else "after-close",
                   reason="the %s bar closed above %s" % (short(trig["et"]), "the range high" if setup == "orb" else "the level"))
        res["trigger"] = {"time": ampm(trig["end"]), "close_time": hm(trig["end"]), "bar_start": hm(trig["et"]),
                          "bar_index": trig["slot"], "price": r2(trig["c"]), "close": trig["c"],
                          "volume": trig["v"], "volume_x": r2(vx), "pct_over": r2(100.0 * (trig["c"] / lvl - 1))}
        res["minutes_since"] = int((local - trig["end"]).total_seconds() // 60)
        if local >= flat:
            res["late_note"] = ("it is past the %s flat-by: an intraday (MIS) trade from this signal would already be "
                                "closed" % short(flat))
        return res
    if not bars:
        res.update(status="no-data", phase="open", reason="%s sent no bars for %s yet" % (src, day.isoformat()))
        return res
    what = "close above the range high %s" % inr(lvl) if setup == "orb" else "close above %s" % inr(lvl)
    if local >= cutoff and not (pending and pending["end"] < cutoff):
        res.update(status="expired", phase="after-close" if local >= close_dt else "after-cutoff",
                   reason="no %s before %s IST, the last time for a new entry (entries %s to %s, flat by %s)" % (
                       what, short(cutoff), hm(before), hm(cutoff), hm(flat)))
        return res
    res["phase"] = "open"
    if last["c"] > lvl and last in thin:
        res["reason"] = "the %s bar closed above at %s but on %.2fx the range's volume, under your %.2fx" % (
            short(last["et"]), inr(last["c"]), last["v"] / avg_vol if avg_vol else 0, min_volume_x)
    elif last["c"] > lvl and last["end"] < before:
        res["reason"] = "the %s bar closed above at %s, but no entries before %s IST (config)" % (
            short(last["et"]), inr(last["c"]), short(before))
    else:
        gap = lvl - last["c"]
        res["reason"] = "last close %s (%s bar), %s %s %s (%+.2f%%)" % (
            inr(last["c"]), short(last["et"]), inr(abs(gap)), "under" if gap >= 0 else "over",
            "the range high %s" % inr(lvl) if setup == "orb" else "the level %s" % inr(lvl),
            100.0 * (last["c"] / lvl - 1))
    return res


def public(res):
    """The result without the internal bar list, ready for JSON."""
    return {k: v for k, v in res.items() if not k.startswith("_")}


def entry_doc(res, now):
    """trader/entry.json: the pack's contract shape (plus NSE keys and a plain-words reason)."""
    t = res.get("trigger") or {}
    orr = res.get("opening_range")
    return {"created_by": "trader-entry", "symbol": res["symbol"], "setup": res["setup"], "side": "buy",
            "date": res["date"], "status": res["status"], "time": t.get("time"), "bar_start": t.get("bar_start"),
            "bar_index": t.get("bar_index"), "price": t.get("price"), "level": res.get("level"),
            "interval": res["interval"],
            "opening_range": {"high": orr["high"], "low": orr["low"], "minutes": orr["minutes"]} if orr else None,
            "source": res.get("provider") or "unknown", "checked_at": iso(now), "reason": res.get("reason"),
            "close_time": t.get("close_time"), "volume_x": t.get("volume_x"),
            "currency": "INR", "exchange": "NSE", "product": "MIS", "timezone": "IST",
            "entry_window": [res.get("no_entries_before") or DEFAULTS["no_entries_before"],
                             res.get("no_entries_after") or DEFAULTS["no_entries_after"]],
            "flat_by": res.get("flat_by") or DEFAULTS["flat_by"], "disclaimer": DISCLAIMER}


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    net.write_atomic(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- words

LABEL = {"triggered": "TRIGGERED", "waiting": "WAITING", "expired": "EXPIRED", "no-data": "NO DATA"}
PHASE_LABEL = {"pre-open": "NOT OPEN YET", "forming": "RANGE FORMING", "closed": "MARKET CLOSED"}
SHORT = {"pre-open": "not open", "forming": "forming", "closed": "closed"}


def setup_name(res):
    if res["setup"] == "orb":
        return "opening-range breakout (%d-minute range)" % res["or_minutes"]
    return "close above %s" % inr(res["level"]) if res["level"] is not None else "close above a level"


def describe(res):
    """Plain lines for a person."""
    when = datetime.datetime.strptime(res["now"], "%Y-%m-%d %H:%M:%S")
    bars = "5-minute" if res["interval"] == "5m" else "1-minute"
    head = "%s  %s %s IST  %s on %s bars" % (
        res["symbol"], when.strftime("%a %Y-%m-%d"), when.strftime("%H:%M"), setup_name(res), bars)
    if res.get("provider"):
        head += " (%s, delayed, can lag)" % source_label(res["provider"], res.get("captured_from"))
    if res.get("data_time") and res["data_time"][:10] == res["date"]:
        head += ", bars to %s" % res["data_time"][11:16]
    out = [head]
    orr = res.get("opening_range")
    if orr:
        start = datetime.datetime.strptime(res["opens"], "%H:%M")
        end = start + datetime.timedelta(minutes=orr["minutes"])
        out.append("Opening range %s-%s: high %s, low %s (%d of %d bars%s)." % (
            short(start), short(end), inr(orr["high"]), inr(orr["low"]), orr["bars"], orr["of"],
            "" if orr["complete"] else ", still forming"))
    label = PHASE_LABEL.get(res["phase"]) or LABEL.get(res["status"], res["status"].upper())
    t = res.get("trigger")
    if t:
        out.append("TRIGGERED %s IST at %s: the %s bar (bar %d) closed above %s %s (%+.2f%%%s)." % (
            t["time"], inr(t["price"]), short(datetime.datetime.strptime(t["bar_start"], "%H:%M")), t["bar_index"],
            "the range high" if res["setup"] == "orb" else "the level", inr(res["level"]), t["pct_over"],
            (", %.2fx the range's volume" % t["volume_x"]) if res.get("min_volume_x") and t.get("volume_x") else ""))
        step = INTERVALS[res["interval"]] // 60
        late = res.get("minutes_since", 0) > step
        if late and res.get("last"):
            out.append("That was %d minutes ago; the last close is %s (%s bar). A late entry is a different "
                       "trade: the price, the stop distance and the odds have moved." % (
                           res["minutes_since"], inr(res["last"]["close"]), res["last"]["bar_start"]))
        if res.get("late_note"):
            out.append(res["late_note"][0].upper() + res["late_note"][1:] + ".")
        if late:
            out.append("Nothing was placed.")
        else:
            out.append("This is the moment to get in, if you take the trade. Nothing was placed.")
        flat = res.get("flat_by") or DEFAULTS["flat_by"]
        out.append("Next: set the stop and target BEFORE you buy: /trader-exit "
                   "(exit.py plan --from trader/entry.json). Intraday (MIS): flat by %s IST%s." % (
                       flat, " (closing-auction rules until 4-Dec-2026)" if res["date"] < market.CAS_REVISED.isoformat()
                       and flat == hm(market.FLAT_BY_CAS) else ""))
    else:
        out.append("%s  %s." % (label, res["reason"]))
        f = res.get("forming")
        if res.get("lag_note") and res["status"] == "waiting":
            out.append(res["lag_note"][0].upper() + res["lag_note"][1:] + ".")
        elif f and res["status"] == "waiting" and res["phase"] in ("open", "forming"):
            out.append("The %s bar is still forming (%s so far, closes %s); it does not count until it closes." % (
                f["bar_start"].lstrip("0"), inr(f["price"]), f["closes"]))
        if res["status"] == "expired":
            out.append("No entry on this setup today. Nothing was placed.")
        if res.get("next_open"):
            out.append("Next session: %s IST." % res["next_open"])
    for w in res.get("warnings") or []:
        out.append("Note: %s." % w)
    return out


def bar_line(b, res):
    """One watch line for a bar that just closed."""
    start = short(b["et"])
    orr = res.get("opening_range") or {}
    lvl = res.get("level")
    t = res.get("trigger")
    n_or = orr.get("of") or 0
    if res["setup"] == "orb" and b["slot"] < n_or:
        seen = [x for x in res["_bars"] if x["slot"] <= b["slot"]]
        note = "range so far %s to %s" % (inr(min(x["l"] for x in seen)), inr(max(x["h"] for x in seen)))
        if b["slot"] == n_or - 1:
            note = "opening range set: high %s, low %s" % (inr(orr["high"]), inr(orr["low"]))
    elif t and t["bar_index"] == b["slot"]:
        note = "TRIGGERED: closed above %s (%+.2f%%). Get in now if you take it: %s IST, %s" % (
            inr(lvl), t["pct_over"], t["time"], inr(t["price"]))
    elif lvl is None:
        note = ""
    elif b["c"] > lvl:
        note = "above %s" % inr(lvl)
        if res["setup"] == "level" or b["slot"] >= n_or:
            avg = orr.get("avg_volume")
            if res.get("min_volume_x") and avg:
                note += ", but volume %.2fx is under %.2fx" % (b["v"] / float(avg), res["min_volume_x"])
            elif b["end"] < at_ist(b["et"].date(), parse_hhmm(res["no_entries_before"], "x")):
                note += ", but no entries before %s" % res["no_entries_before"]
            elif b["end"] >= at_ist(b["et"].date(), parse_hhmm(res["no_entries_after"], "x")):
                note += ", but no new entries from %s" % res["no_entries_after"]
    else:
        note = "%s under %s" % (inr(lvl - b["c"]), inr(lvl))
    return "%5s bar  closed %s  %s" % (start, inr(b["c"]), note)


# ---------------------------------------------------------------- watch

class SimClock(object):
    """A clock that moves only when it sleeps: replays a day without waiting."""

    def __init__(self, start):
        self.t = market.as_ist(start)

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += datetime.timedelta(seconds=max(1, int(round(seconds))))


def watch_loop(provider, clock, sleep, emit, opts, every=30, until=None, max_errors=5, on_trigger=None):
    """Poll bar by bar until a trigger (0), expiry, the close or --until (1).
    provider(now) -> chart, clock() -> aware IST, sleep(seconds), emit(line).
    It sleeps in steps of at most `every` seconds and re-reads the clock each time,
    so a computer that dozed off catches up as soon as it wakes."""
    step = INTERVALS[opts.get("interval", "5m")]
    printed, errors, said_preopen, first = -1, 0, False, True
    next_fetch = None
    while True:
        now = market.as_ist(clock())
        if next_fetch is not None and now < next_fetch:
            sleep(max(1, min(every, (next_fetch - now).total_seconds())))
            continue
        day = now.date()
        why = closed_reason(day)
        if why:
            emit("%s: NSE is closed today (%s). Nothing to watch. Next session: %s IST." % (
                day.isoformat(), why, next_open(day)))
            return 1, None
        open_dt = market.session_open(day)
        close_dt = market.session_close(day)
        if now < open_dt + datetime.timedelta(seconds=step):
            if not said_preopen:
                emit("%s IST  %s: watching from the first bar's close at %s." % (
                    now.strftime("%H:%M"), "not open yet" if now < open_dt else "open, no bar closed yet",
                    short(open_dt + datetime.timedelta(seconds=step))))
                said_preopen = True
            next_fetch = open_dt + datetime.timedelta(seconds=step + GRACE)
            continue
        try:
            chart = provider(now)
            errors = 0
        except EntryError as e:
            errors += 1
            emit("%s IST  could not read bars: %s" % (now.strftime("%H:%M:%S"), e))
            if errors >= max_errors:
                emit("Stopping after %d failed reads in a row." % errors)
                return 1, None
            next_fetch = now + datetime.timedelta(seconds=every)
            continue
        res = evaluate(chart, now, **opts)
        bars = res["_bars"]
        lines = describe(res)
        fresh = first
        if first:
            emit(lines[0])
            if len(lines) > 1 and lines[1].startswith("Opening range"):
                emit(lines[1])
            if bars and not res.get("trigger"):
                emit(bar_line(bars[-1], res))
            printed = bars[-1]["slot"] if bars else -1
            first = False
        else:
            for b in bars:
                if b["slot"] > printed:
                    emit(bar_line(b, res))
                    printed = b["slot"]
        if res["status"] == "triggered":
            for line in lines[1:]:
                if line.startswith("Opening range") or (line.startswith("TRIGGERED") and not fresh):
                    continue
                emit(line)
            if on_trigger:
                on_trigger(res, now)
            return 0, res
        if res["status"] == "expired" or now >= close_dt:
            emit("EXPIRED  %s." % (res["reason"] or "the market closed without a trigger"))
            return 1, res
        if until and now >= until:
            emit("Stopped at --until %s without a trigger. %s." % (short(until), res["reason"]))
            return 1, res
        # sleep until just after the next bar closes; poll every `every` seconds if the data is behind
        cur_slot = int((now - open_dt).total_seconds()) // step
        expected_last = cur_slot - 1
        behind = (not bars) or bars[-1]["slot"] < expected_last
        if behind:
            wait = every
        else:
            nxt = open_dt + datetime.timedelta(seconds=(cur_slot + 1) * step + GRACE)
            wait = (nxt - now).total_seconds()
        cutoff = at_ist(day, parse_hhmm(res.get("no_entries_after") or DEFAULTS["no_entries_after"], "cutoff"))
        for stop_at in (until, cutoff, close_dt):
            if stop_at and stop_at > now:
                wait = min(wait, (stop_at - now).total_seconds())
        next_fetch = now + datetime.timedelta(seconds=max(1, wait))


# ---------------------------------------------------------------- commands

def _opts(a, cfg):
    if a.side in ("sell", "short"):
        raise EntryError("longs only: no short entries (no shorting on this pack). Watch for a buy (--side buy) instead.")
    if a.setup == "orb" and a.level is not None:
        raise EntryError("--level is for --setup level (an orb's level is its range high)")
    if a.min_volume_x is not None and a.min_volume_x <= 0:
        raise EntryError("--min-volume-x must be above 0")
    if a.level is not None and a.level <= 0:
        raise EntryError("--level must be a price above 0")
    level = market.round_to_tick(a.level, "up") if a.level is not None else None
    return {"setup": a.setup, "or_minutes": a.or_minutes, "interval": a.interval, "level": level,
            "min_volume_x": a.min_volume_x, "cfg": cfg}


def _load(a, sym, now):
    """(chart, now). An offline file without --now is read as of the close of its last bar."""
    if a.offline and now is None:
        s = load_offline(a.offline, sym, a.interval)
        if not len(s):
            raise EntryError("the offline file for %s has no bars" % sym)
        now = market.to_ist(s.bar_end(len(s) - 1))
        day = now.date()
        return chart_from_series(s, prev_close_offline(a.offline, sym, day, s)), now
    pin = now is not None
    now = now or now_ist()
    if closed_reason(now.date()):
        return empty_chart(sym, a.interval), now          # no session: nothing to fetch
    return get_chart(sym, a.interval, now, a.offline, a.providers, pin=pin), now


def cmd_check(a):
    cfg = read_config(a.config)
    opts = _opts(a, cfg)
    sym = norm_symbol(a.symbol)
    chart, now = _load(a, sym, parse_now(a.now) if a.now else None)
    res = evaluate(chart, now, **opts)
    if a.level is not None and opts["level"] != r2(a.level):
        res["warnings"].append("level %s rounded up to the NSE tick: %s" % (a.level, inr(opts["level"])))
    if a.write:
        write_json(a.write, entry_doc(res, now))
    if a.json:
        print(json.dumps(public(res), indent=2, ensure_ascii=False))
    else:
        for line in describe(res):
            print(line)
        if a.write:
            print("Wrote %s (status %s)." % (a.write, res["status"]))
        print(DISCLAIMER)
    return 0 if res["status"] == "triggered" else 1


def cmd_watch(a):
    cfg = read_config(a.config)
    opts = _opts(a, cfg)
    sym = norm_symbol(a.symbol)
    if a.every <= 0:
        raise EntryError("--every must be above 0 seconds")
    start = parse_now(a.now) if a.now else None
    env_pinned = bool(os.environ.get("NSETRADER_NOW"))
    simulated = bool(a.offline or start is not None or env_pinned)
    if simulated:
        if start is None:
            start = _load(a, sym, None)[1] if a.offline else now_ist()
        clock = SimClock(start)
        now_fn, sleep_fn = clock.now, clock.sleep
    else:
        now_fn, sleep_fn = now_ist, time.sleep

    def provider(now):
        return get_chart(sym, a.interval, now, a.offline, a.providers, pin=simulated)

    until = None
    if a.until:
        until = at_ist(now_fn().date(), parse_hhmm(a.until, "--until"))

    def on_trigger(res, now):
        write_json(a.out, entry_doc(res, now))
        print("Wrote %s." % a.out, flush=True)

    def emit(line):
        print(line, flush=True)

    code, _ = watch_loop(provider, now_fn, sleep_fn, emit, opts, every=a.every, until=until, on_trigger=on_trigger)
    print(DISCLAIMER, flush=True)
    return code


def cmd_watchlist(a):
    cfg = read_config(a.config)
    opts = _opts(a, cfg)
    if not os.path.exists(a.watchlist):
        raise EntryError("no watchlist at %s: run /trader-scanner first (it writes the hits there)" % a.watchlist)
    try:
        with open(a.watchlist, encoding="utf-8") as fh:
            doc = json.load(fh)
    except ValueError as e:
        raise EntryError("%s is not valid JSON: %s" % (a.watchlist, e))
    hits = [h for h in (doc.get("hits") or []) if isinstance(h, dict) and h.get("symbol")]
    if not hits:
        raise EntryError("no hits in %s: the scanner found nothing to watch" % a.watchlist)
    if a.offline and not os.path.isdir(a.offline):
        raise EntryError("watchlist --offline wants a folder of <SYMBOL>_<interval>.json[.gz] fixtures")
    now = parse_now(a.now) if a.now else None
    rows = []
    for i, h in enumerate(hits):
        raw = str(h["symbol"])
        o = dict(opts)
        if a.setup == "level" and o["level"] is None and h.get("level") is not None:
            o["level"] = market.round_to_tick(float(h["level"]), "up")
        try:
            sym = norm_symbol(raw)
            if a.setup == "level" and o["level"] is None:
                raise EntryError("needs a level: --level PRICE or a \"level\" in the watchlist")
            if i and PAUSE and not a.offline:
                time.sleep(PAUSE)
            chart, when = _load(a, sym, now)
            rows.append((sym, evaluate(chart, when, **o), None))
        except EntryError as e:
            rows.append((raw, None, str(e)))
    if a.json:
        print(json.dumps([{"symbol": s, "result": public(r) if r else None, "error": e} for s, r, e in rows], indent=2,
                         ensure_ascii=False))
    else:
        w = max([len(s) for s, _, _ in rows] + [6])
        fmt = "%-*s  %-9s  %-8s  %-11s  %-11s  %-11s  %s"
        print(fmt % (w, "SYMBOL", "STATUS", "TIME", "PRICE", "LEVEL", "LAST", "VS LEVEL"))
        for s, r, e in rows:
            if e:
                print("%-*s  error: %s" % (w, s, e))
                continue
            t = r.get("trigger") or {}
            last = r.get("last") or {}
            status = SHORT.get(r["phase"], r["status"]) if r["status"] != "triggered" else "triggered"
            print(fmt % (w, s, status[:9], t.get("time") or "-", inr(t["price"]) if t else "-",
                         inr(r["level"]) if r.get("level") is not None else "-",
                         inr(last["close"]) if last else "-",
                         ("%+.2f%%" % last["vs_level_pct"]) if last.get("vs_level_pct") is not None else "-"))
        n = sum(1 for _, r, _ in rows if r and r["status"] == "triggered")
        print("%d of %d triggered (times IST). Pick one, then: entry.py check <SYMBOL> --write, and /trader-exit."
              % (n, len(rows)))
        print("Delayed, unofficial bars (nsetrader.data); they can lag. Nothing was placed.")
        print(DISCLAIMER)
    return 0 if any(r and r["status"] == "triggered" for _, r, _ in rows) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Entry Timer (trader-entry, NSE India): watches a setup bar by bar. "
                                             "Times are IST.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--setup", choices=["orb", "level"], default="orb")
        p.add_argument("--or-minutes", type=int, default=15, help="opening range length (default 15: 09:15-09:30)")
        p.add_argument("--interval", choices=["5m", "1m"], default="5m")
        p.add_argument("--level", type=float, help="the price to close above (--setup level), rupees")
        p.add_argument("--min-volume-x", type=float, help="trigger bar volume vs the range bars' average")
        p.add_argument("--side", default="buy", choices=["buy", "long", "sell", "short"], help="buy only")
        p.add_argument("--now", help='pretend it is this IST time, e.g. "2026-11-23 10:15"')
        p.add_argument("--offline", metavar="PATH", help="a saved nsetrader fixture (.json/.json.gz) or a folder")
        p.add_argument("--providers", help="data providers in order, e.g. moneycontrol or yahoo,moneycontrol")
        p.add_argument("--config", default="trader/config.json")

    p = sub.add_parser("check", help="the setup's status right now")
    p.add_argument("symbol")
    common(p)
    p.add_argument("--write", nargs="?", const="trader/entry.json", metavar="PATH",
                   help="save the result (default trader/entry.json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("watch", help="poll bar by bar until it triggers or expires")
    p.add_argument("symbol")
    common(p)
    p.add_argument("--every", type=float, default=30, help="seconds between polls while the data is behind")
    p.add_argument("--until", help="stop at this IST time (HH:MM)")
    p.add_argument("--out", default="trader/entry.json", help="where a trigger is written")
    p = sub.add_parser("watchlist", help="check every hit in trader/watchlist.json")
    common(p)
    p.add_argument("--watchlist", default="trader/watchlist.json")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"check": cmd_check, "watch": cmd_watch, "watchlist": cmd_watchlist}[a.cmd](a)
    except EntryError as e:
        print("entry.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("entry.py: stopped.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
