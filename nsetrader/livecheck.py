"""Live check: re-read a pick against the session's own bars before it is shown (docs/design/livecheck.md).

    check(symbol, plan, *, now=None, bars=None, daily=None, quote=None) -> dict
    check_many(items, *, now=None, workers=6, progress=None, budget_s=DEFAULT_BUDGET_S) -> {symbol: dict}
    summary(result) -> dict                            (the compact block a Pick carries as "live_check")
    plan_from_pick(pick, result=None) -> plan dict      (a Pick as picker.pick() returns it, DESIGN §6.1)
    normalize_plan(plan, symbol=None) -> plan dict      (validates a hand-made plan, fills the defaults)
    session_to_judge(now=None) -> (session_state, session_date, holiday_name)
    format_text(result) -> str                         (the CLI's text)

The check is a SAME-DAY TECHNICAL READ, not a forecast. It never changes a probability, a score, a
quantity or a level of the plan; it says whether the session's prices still let the plan be taken as
written ("invalidated") and whether the session's action leans with it or against it. Every result
carries NOTE and nsetrader.DISCLAIMER. Provider-agnostic: it reads data.get_series / data.quote (or the
Series and quote the caller passes) and reports the Series' own `provider`.

Session to judge (session_to_judge)
  today is an NSE trading day and 09:15 <= now < 15:30  -> "live",     judged on today
  today is an NSE trading day and now >= 15:30          -> "closed",   judged on today
  today is an NSE trading day and now < 09:15           -> "pre_open", judged on the last completed session
  today is a holiday or a weekend (Muhurat days too)    -> "holiday",  judged on the last completed session
  Only bars that have ENDED by now count for the technicals ("as of now", DESIGN §4.4); during "live" the
  bar still forming is reported separately in "forming_bar". Bars that start after now are ignored. For a
  stock with derivatives, bars starting at or after market.continuous_end(d) (15:15 on 2026-08-03 ...
  2026-12-04, the closing auction) are dropped here too, whatever the provider did, so the last bar of
  such a session is 15:10-15:15.

Prices used
  last_price      live: the close of the last completed 5-minute bar (what the signals use).
                  closed / pre_open / holiday: the official close of the judged session (its daily bar, else
                  a quote of that session, else the last 5-minute close). A CAS stock's close is the auction
                  price.
  latest_price    the freshest traded price: the quote (when it is of the judged session and not older than
                  the last completed bar), else the forming bar's close, else last_price. The level rules
                  below use it, because a traded price is a fact even inside a forming bar.
  prev_close      the daily close of the session before the judged one (else the quote's prev_close).

Technicals (5-minute bars of the judged session unless noted; indicators from nsetrader.indicators)
  change_pct (last_price vs prev_close), open / high / low (completed bars; when the session is over its
  daily bar's high and low are merged in), gap_pct (open vs prev_close), session VWAP (ind.vwap) and
  last_price vs it, the opening range (the 09:15, 09:20, 09:25 bars; "forming" before 09:30) and where
  last_price is against it, EMA9 / EMA21 (ind.ema on the 5-minute closes of the last ~10 sessions) and their
  order, RSI(14) (ind.rsi, same closes), relative volume = cumulative volume of the judged session up to its
  last completed slot / the mean cumulative volume to the same slot over up to RVOL_SESSIONS earlier sessions
  (sessions whose bars stop before that slot are left out; at least RVOL_MIN_SESSIONS needed), the session
  range as a multiple of the daily ATR(14) of the sessions before it, last_price vs the daily EMA20 of the
  sessions before it.

Plan window (the level rules only look at prices from the plan's start, plan["since"])
  intraday live pick  since = the end of its signal bar (picker._live_setups only counts bars after the
                      signal bar; the opening range of an ORB pick sits below its stop by design)
  intraday next-session (provisional) plan
                      since = 09:30 of the session (its levels are confirmed after the opening range); a
                      buy-stop's trigger becomes the higher of the plan's entry and one tick above the
                      09:15-09:30 high, as the plan's own steps say, and its buy limit follows
                      (costs.order_prices)
  swing pick          since = 09:15 of the session after the last COMPLETED daily bar the plan was built on
                      (during a session: today, the same window picker._swing_skip checks on today's forming
                      daily bar; after the close or on a holiday: the next session)
  Every session from `since` to the judged one counts (5-minute bars when present, else the daily bar), plus
  the forming bar and the quote. Before `since` no level rule can fire ("not in play yet").

Verdict (mechanical and deterministic; the first that applies wins)
  "invalidated"  any of these, each with a plain-English reason in rupees:
                 * the entry idea has expired: now >= entry.valid_until (an ISO time for intraday, a date for
                   swing = until 15:30 that day)      [picker._live_setups drops valid_until <= now; _swing_skip
                   drops a valid_until before the start]
                 * the stop has traded: low since the start <= stop    [_live_setups "no low has touched its
                   stop since"; _swing_skip "its stop already traded today"]
                 * the target has traded: high since the start >= target (the move happened without the plan)
                 * a MARKET entry whose latest price is above its buy limit: the LIMIT buy would not fill, do
                   not chase                          [_live_setups / _swing_skip "above the plan's buy limit"]
                 * a BUY-STOP whose trigger has traded since the start: a missed fill, the move started
                   without the plan; "traded through its buy limit" when the latest price is also above the
                   SL buy's limit                     [_live_setups "a buy-stop has not already traded";
                   _swing_skip "its buy-stop already traded today"]
                 A LIMIT (buy-on-a-dip) entry is not invalidated by a price above its limit: a resting dip buy
                 waits below the price by design (no setup uses it today).
  "no_live_data" the judged session has no completed 5-minute bar (the first one ends at 09:20 IST, or the
                 provider has none), or during "live" the last completed bar ended more than STALE_MINUTES (15)
                 before now (capped at the stock's continuous_end, so a CAS stock is not stale between 15:15
                 and 15:30); the reason says which. check_many also gives it, with the reason, to a symbol whose
                 data could not be fetched within its time budget. Invalidation from prices that did arrive
                 still wins.
  "caution"      at least CAUTION_MIN (2) of the six bearish signals: last price below the session VWAP;
                 below today's open; EMA9 < EMA21 (5-minute); RSI(14) < RSI_LOW (40); day change <= -1 x the
                 daily ATR % (ATR(14) / previous close); a down day (change < 0) on relative volume >=
                 RVOL_HIGH (1.5). Two independent ones are needed so one noisy reading cannot flag a pick.
  "confirmed"    last price above the session VWAP AND EMA9 > EMA21, and not caution.
  "neutral"      anything else.
  score          the sum over the directional signals (+1 bullish, -1 bearish; vwap, open, ema, rsi (>= 60
                 bullish, < 40 bearish), day change vs ATR (bearish only), volume (up / down on rel. volume >=
                 1.5), opening range (above its high / below its low), daily EMA20), clamped to -3 ... +3.
                 Informational signals (gap, range vs ATR) have bullish None. The score never decides the
                 verdict; it summarises it.

Freshness: as_of = the IST end of the last completed bar of the judged session; provider = the 5-minute
Series' provider (providers has 5m / 1d / quote); delayed = the quote's flag (True without a quote);
stale_minutes = minutes from as_of to min(now, continuous end) while "live", or to the continuous end of
a session that is over (0 for a full session: a positive number there means the provider's bars stopped
early, e.g. M&M.NS on 23-Nov-2026 at 14:30).

The check judges a plan that has NOT been entered yet (the moment before a pick is shown). For an open
position use trader-alerts: a filled buy-stop reads "invalidated" here by design.

Intraday SHORT plans (plan["side"] == "short", added 2026-12-01; docs/design/shorts-zones.md). A short plan is
intraday only (a swing short is a PlanError) and needs target < entry < stop; its entry limit is "sell_limit"
(default costs.order_prices(..., side="short")). Every rule is mirrored:
  invalidated  the entry idea expired / the session is over (as for a long); the stop ABOVE has traded (high
               since the start >= stop); the target BELOW has traded (low since >= target); a MARKET short whose
               latest price is already below its sell limit (the LIMIT sell would not fill: do not chase); a
               SELL-STOP whose trigger has traded (low since <= trigger: a missed fill; "traded through its sell
               limit" when the latest price is also below it); a provisional plan whose opening range pushes the
               trigger (the lower of the plan's and one tick below the 09:15-09:30 low) to or below the target.
  caution      at least 2 of the six BULLISH signs a short should not have: last price above the session VWAP;
               above the session's open; EMA9 > EMA21; RSI(14) >= 60; day change >= +1 x the daily ATR %; an up
               day on relative volume >= 1.5.
  confirmed    last price below the session VWAP AND EMA9 < EMA21 (and not caution).
  score        unchanged (the direction of the session, + = up); "score_for_plan" is +score for a long and
               -score for a short, so + always leans with the plan.
zone_status (every plan, long and short): where the latest traded price sits against the plan's entry zone (the
entry to its limit): "in_zone" (In the buy zone / In the sell zone), "wait" (Not reached yet (wait)), "missed"
(Missed (ran past the limit) / Missed (fell past the limit)), "past_stop" (through the stop), "no_price". It is
informational: it never changes the verdict, a level or a probability (a buy-stop "in_zone" has traded its
trigger, which still reads "invalidated" by the rule above; the zone says an SL order placed now could fill).
"""

import concurrent.futures
import datetime
import math
import os
import threading
import time as _time
from datetime import date, time, timedelta

from nsetrader import DISCLAIMER, costs, data, market, symbols
from nsetrader import indicators as ind

__all__ = ["check", "check_many", "summary", "plan_from_pick", "normalize_plan", "session_to_judge", "format_text",
           "zone_status", "ZONE_LABELS",
           "PlanError", "NOTE", "VERDICTS", "SESSION_STATES", "STALE_MINUTES", "CAUTION_MIN", "RVOL_HIGH",
           "RSI_LOW", "RSI_HIGH", "DEFAULT_BUDGET_S"]

NOTE = ("Live check: a same-day technical read of the session's own bars, not a forecast. It never changes "
        "the plan's probability, levels or size.")

VERDICTS = ("invalidated", "no_live_data", "caution", "confirmed", "neutral")
SESSION_STATES = ("live", "closed", "pre_open", "holiday")
VERDICT_LABELS = {
    "invalidated": "Invalidated",
    "no_live_data": "No live data",
    "caution": "Caution",
    "confirmed": "Confirmed",
    "neutral": "Neutral",
}
BADGE_TONES = {"invalidated": "bad", "no_live_data": "muted", "caution": "warn", "confirmed": "good",
               "neutral": "neutral"}

STALE_MINUTES = 15
CAUTION_MIN = 2
RVOL_HIGH = 1.5
RSI_LOW = 40.0
RSI_HIGH = 60.0
RVOL_SESSIONS = 10
RVOL_MIN_SESSIONS = 3
SCORE_MIN, SCORE_MAX = -3, 3
INTRADAY_LOOKBACK_DAYS = 16          # calendar days, about 10 sessions of 5-minute bars
DAILY_LOOKBACK_DAYS = 400            # enough for ATR(14) and EMA20 (and served from the pick's 730-day cache)
DEFAULT_BUDGET_S = 25.0              # check_many's wall-clock budget
CAUTION_SIGNALS = ("vwap", "open", "ema", "rsi", "day_change_atr", "volume")

_NOW_LOCK = threading.Lock()


class PlanError(ValueError):
    """The plan cannot be checked (missing or inconsistent levels)."""


# ------------------------------------------------------------------ small helpers

def _inr(x):
    return "n/a" if x is None else market.format_inr(x)


def _pct(x, signed=True):
    if x is None:
        return "n/a"
    return ("%+.2f%%" if signed else "%.2f%%") % x


def _hm(dt):
    return dt.strftime("%H:%M")


def _day(d):
    d = market._as_date(d)
    return "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))


def _iso(dt):
    return None if dt is None else market.as_ist(dt).replace(microsecond=0).isoformat()


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _as_now(now):
    if now is None:
        return market.now_ist()
    if isinstance(now, str):
        return market.parse_now(now)
    if isinstance(now, datetime.datetime):
        return market.as_ist(now)
    raise TypeError("now must be a datetime or 'YYYY-MM-DD HH:MM' (IST), not %r" % (now,))


def _parse_dt(text, default_time=None):
    """ISO datetime -> IST datetime; a bare date -> that date at default_time (None when no time given)."""
    if text is None or text == "":
        return None
    if isinstance(text, datetime.datetime):
        return market.as_ist(text)
    if isinstance(text, date):
        return datetime.datetime.combine(text, default_time or market.OPEN, market.IST)
    s = str(text).strip()
    if len(s) == 10:
        d = date.fromisoformat(s)
        return datetime.datetime.combine(d, default_time or market.OPEN, market.IST)
    try:
        return market.as_ist(datetime.datetime.fromisoformat(s))
    except ValueError:
        return market.parse_now(s)


def session_to_judge(now=None):
    """(session_state, session_date, holiday_name); see the module docstring."""
    now = _as_now(now)
    d = now.date()
    if not market.is_trading_day(d):
        name = market.holiday_name(d) or ("weekend" if d.weekday() >= 5 else None)
        return "holiday", market.prev_trading_day(d), name
    if now.time() < market.OPEN:
        return "pre_open", market.prev_trading_day(d), None
    if now.time() < market.CLOSE:
        return "live", d, None
    return "closed", d, None


# ------------------------------------------------------------------ plans

_ENTRY_ALIASES = {"market": "market", "stop": "stop", "buy-stop": "stop", "buy_stop": "stop", "buystop": "stop",
                  "sl": "stop", "sl buy": "stop", "limit": "limit", "dip": "limit"}


def _swing_since(last_time):
    """09:15 of the session after the last COMPLETED daily bar behind a swing plan."""
    lt = _parse_dt(last_time)
    if lt is None:
        return None
    d = lt.date()
    if lt.time() >= market.CLOSE or not market.is_trading_day(d):
        d = market.next_trading_day(d)
    return datetime.datetime.combine(d, market.OPEN, market.IST)


def plan_from_pick(pick, result=None):
    """The plan a Pick (DESIGN §6.1, as picker.pick() returns it) asks the check to verify. `result` (the
    pick() result) is optional: it adds horizon.start / end / session_date."""
    if not isinstance(pick, dict):
        raise PlanError("a pick must be a dict as picker.pick() returns it")
    entry = pick.get("entry") or {}
    orders = pick.get("orders") or {}
    pos = pick.get("position") or {}
    meta = pick.get("plan_meta") or {}
    setup = pick.get("setup") or {}
    hz = (result or {}).get("horizon") or {}
    intraday = (pos.get("product") == "MIS" or setup.get("style") == "intraday"
                or (pick.get("chart") or {}).get("interval") == "5m" or (result or {}).get("mode") == "intraday")
    mode = "intraday" if intraday else "swing"
    et = orders.get("entry_type") or entry.get("type") or "market"
    side = str(pick.get("side") or orders.get("side") or setup.get("side") or meta.get("side") or "long").lower()
    plan = {
        "symbol": pick.get("symbol"),
        "mode": mode,
        "side": side,
        "entry_type": et,
        "entry": entry.get("price"),
        "trigger": orders.get("trigger") if et == "stop" else None,
        "buy_limit": None if side == "short" else (orders.get("buy_limit") or entry.get("limit") or pos.get("buy_limit")),
        "sell_limit": (orders.get("sell_limit") or entry.get("limit") or pos.get("sell_limit")) if side == "short" else None,
        "stop": (pick.get("stop") or {}).get("price"),
        "stop_limit": orders.get("stop_limit") or pos.get("stop_limit"),
        "target": (pick.get("target") or {}).get("price"),
        "valid_until": entry.get("valid_until"),
        "provisional": bool(meta.get("provisional")),
        "tick_ref_close": meta.get("tick_ref_close"),
        "basis_price": pick.get("last_price"),
        "basis_time": pick.get("last_time"),
        "setup": setup.get("label") or setup.get("id"),
    }
    if mode == "intraday":
        sd = hz.get("session_date") or str(entry.get("valid_until") or "")[:10] or None
        plan["session_date"] = sd
        if sd:
            plan["flat_by"] = _hm(datetime.datetime.combine(date.fromisoformat(sd), market.flat_by(sd)))
            if plan["provisional"]:
                plan["since"] = _iso(datetime.datetime.combine(date.fromisoformat(sd), market.ORB_END, market.IST))
            elif meta.get("signal_bar_end"):
                hh, mm = str(meta["signal_bar_end"]).split(":")[:2]
                plan["since"] = _iso(datetime.datetime.combine(date.fromisoformat(sd), time(int(hh), int(mm)),
                                                               market.IST))
            elif pick.get("last_time"):
                plan["since"] = _iso(_parse_dt(pick["last_time"]))
    else:
        plan["start"] = hz.get("start")
        plan["end"] = hz.get("end")
        since = _swing_since(pick.get("last_time"))
        if since is None and hz.get("start"):
            since = _parse_dt(hz["start"])
        plan["since"] = _iso(since)
    return normalize_plan(plan)


def normalize_plan(plan, symbol=None):
    """Validate a plan dict and fill its defaults (a copy). Raises PlanError."""
    if not isinstance(plan, dict):
        raise PlanError("a plan must be a dict")
    p = dict(plan)
    sym = symbol or p.get("symbol")
    if not sym:
        raise PlanError("the plan has no symbol")
    try:
        p["symbol"] = symbols.normalize(sym)
    except ValueError as e:
        raise PlanError(str(e))
    mode = str(p.get("mode") or "").lower()
    if mode not in ("intraday", "swing"):
        raise PlanError("plan mode must be 'intraday' or 'swing', not %r" % p.get("mode"))
    p["mode"] = mode
    side = str(p.get("side") or "long").strip().lower()
    side = {"buy": "long", "sell": "short"}.get(side, side)
    if side not in ("long", "short"):
        raise PlanError("plan side must be long or short, not %r" % p.get("side"))
    if side == "short" and mode != "intraday":
        raise PlanError("a short plan is intraday only (NSE cash shares can be sold short only for the day)")
    p["side"] = side
    et = _ENTRY_ALIASES.get(str(p.get("entry_type") or "market").strip().lower())
    if et is None and side == "short":
        et = {"sell-stop": "stop", "sell_stop": "stop", "sellstop": "stop", "sl sell": "stop"}.get(
            str(p.get("entry_type") or "").strip().lower())
    if et is None:
        raise PlanError("entry_type must be market, stop (buy-stop) or limit, not %r" % p.get("entry_type"))
    p["entry_type"] = et
    for k in ("entry", "stop", "target"):
        v = _num(p.get(k))
        if v is None or v <= 0:
            raise PlanError("the plan needs a positive %s price" % k)
        p[k] = v
    if side == "short":
        if not p["target"] < p["entry"] < p["stop"]:
            raise PlanError("a short plan needs target < entry < stop (got %s, %s, %s)"
                            % (_inr(p["target"]), _inr(p["entry"]), _inr(p["stop"])))
    elif not p["stop"] < p["entry"] < p["target"]:
        raise PlanError("the plan needs stop < entry < target (got %s, %s, %s)"
                        % (_inr(p["stop"]), _inr(p["entry"]), _inr(p["target"])))
    if et == "stop":
        p["trigger"] = _num(p.get("trigger")) or p["entry"]
    else:
        p["trigger"] = None
    if side == "short":
        sl = _num(p.get("sell_limit"))
        if sl is None:
            with market.tick_reference(p.get("tick_ref_close")):
                sl = costs.order_prices(p["trigger"] or p["entry"], p["stop"], et, side="short")["sell_limit"]
        p["sell_limit"] = sl
        p["buy_limit"] = None
        p["entry_limit"] = sl
    else:
        bl = _num(p.get("buy_limit"))
        if bl is None:
            with market.tick_reference(p.get("tick_ref_close")):
                bl = costs.order_prices(p["trigger"] or p["entry"], p["stop"], et)["buy_limit"]
        p["buy_limit"] = bl
        p["sell_limit"] = None
        p["entry_limit"] = bl
    p["provisional"] = bool(p.get("provisional"))
    for k in ("session_date", "start", "end"):
        if p.get(k):
            p[k] = market._as_date(p[k]).isoformat()
    if mode == "intraday" and p.get("session_date") and not p.get("flat_by"):
        p["flat_by"] = _hm(datetime.datetime.combine(date.fromisoformat(p["session_date"]),
                                                     market.flat_by(p["session_date"])))
    if not p.get("since"):
        anchor = p.get("session_date") if mode == "intraday" else p.get("start")
        if anchor:
            t0 = market.ORB_END if (mode == "intraday" and p["provisional"]) else market.OPEN
            p["since"] = _iso(datetime.datetime.combine(date.fromisoformat(anchor), t0, market.IST))
        else:
            p["since"] = None
    else:
        p["since"] = _iso(_parse_dt(p["since"]))
    if p.get("valid_until") is not None and not isinstance(p["valid_until"], str):
        p["valid_until"] = str(p["valid_until"])
    return p


# ------------------------------------------------------------------ bars

def _subset(s, idx, complete=True):
    return data.Series(s.symbol, s.interval, s.provider, [s.t[i] for i in idx], [s.o[i] for i in idx],
                       [s.h[i] for i in idx], [s.l[i] for i in idx], [s.c[i] for i in idx],
                       [s.v[i] for i in idx], s.adjusted, s.fetched_at, complete, list(s.notes))


def _clean_intraday(s, sym, now, notes):
    """5-minute bars inside the session on trading days, none starting after now, CAS placeholders dropped."""
    if s.interval != "5m":
        if s.interval in ("1m",):
            s = data.resample(s, "5m")
        else:
            raise PlanError("bars must be 5-minute (or 1-minute) bars, not %s" % s.interval)
    fo = symbols.is_fo(sym)
    now_e = now.timestamp()
    keep, cas, future = [], 0, 0
    for i in range(len(s)):
        dt = s.ist(i)
        d, t = dt.date(), dt.time()
        if s.t[i] > now_e:
            future += 1
            continue
        if not market.is_trading_day(d) or not (market.OPEN <= t < market.CLOSE):
            continue
        if t >= market.continuous_end(d, fo):
            cas += 1
            continue
        keep.append(i)
    if cas:
        notes.append("dropped %d bar(s) at or after 15:15 IST: closing-auction placeholders of a stock with "
                     "derivatives (sessions 2026-08-03 to 2026-12-04)" % cas)
    if future:
        notes.append("ignored %d bar(s) that start after now" % future)
    return _subset(s, keep)


def _forming_dict(s, i):
    return {"start": _iso(s.ist(i)), "end": _iso(market.to_ist(s.bar_end(i))), "open": s.o[i], "high": s.h[i],
            "low": s.l[i], "close": s.c[i], "volume": int(s.v[i] or 0)}


def _cum_rvol(m5, idx_done, sdate, slot):
    """Relative volume of the judged session to `slot` (a time) vs earlier sessions; (rvol, n, skipped)."""
    by_day = {}
    for i in idx_done:
        dt = m5.ist(i)
        by_day.setdefault(dt.date(), []).append((dt.time(), float(m5.v[i] or 0)))
    today = by_day.get(sdate)
    if not today:
        return None, 0, []
    cur = math.fsum(v for t, v in today if t <= slot)
    cums, skipped = [], []
    for d in sorted((d for d in by_day if d < sdate), reverse=True):
        rows = by_day[d]
        if max(t for t, _ in rows) < slot:
            skipped.append(d.isoformat())
            continue
        cums.append(math.fsum(v for t, v in rows if t <= slot))
        if len(cums) >= RVOL_SESSIONS:
            break
    if len(cums) < RVOL_MIN_SESSIONS:
        return None, len(cums), skipped
    m = math.fsum(cums) / len(cums)
    return (cur / m if m > 0 else None), len(cums), skipped


def _last(vals):
    for v in reversed(vals or []):
        if v is not None:
            return v
    return None


# ------------------------------------------------------------------ fetching

class _pinned_now:
    """Pin $NSETRADER_NOW for the data layer while fetching for an explicit `now` (as picker.pick does)."""

    def __init__(self, now):
        self.now = now
        self.old = None
        self.active = False

    def __enter__(self):
        if self.now is None:
            return self
        _NOW_LOCK.acquire()
        self.active = True
        self.old = os.environ.get("NSETRADER_NOW")
        os.environ["NSETRADER_NOW"] = market.as_ist(self.now).strftime("%Y-%m-%d %H:%M:%S")
        return self

    def __exit__(self, *exc):
        if self.active:
            if self.old is None:
                os.environ.pop("NSETRADER_NOW", None)
            else:
                os.environ["NSETRADER_NOW"] = self.old
            _NOW_LOCK.release()
        return False


def _fetch(sym, bars, daily, quote, want_quote, errors):
    if bars is None:
        try:
            bars = data.get_series(sym, "5m", INTRADAY_LOOKBACK_DAYS)
        except Exception as e:  # noqa: BLE001 (any provider failure becomes a reason, never a crash)
            errors.append("5-minute bars: %s" % e)
    if daily is None:
        try:
            daily = data.get_series(sym, "1d", DAILY_LOOKBACK_DAYS)
        except Exception as e:  # noqa: BLE001
            errors.append("daily bars: %s" % e)
    if quote is None and want_quote:
        try:
            quote = data.quote(sym)
        except Exception as e:  # noqa: BLE001
            errors.append("quote: %s" % e)
    return bars, daily, (quote or None)


# ------------------------------------------------------------------ the check

def check(symbol, plan, *, now=None, bars=None, daily=None, quote=None):
    """Re-check one plan against the session (module docstring). `bars` = 5-minute Series (about 10
    sessions), `daily` = daily Series (about 400 days), `quote` = data.quote() dict; any left as None is
    fetched (quote=False skips the quote). Data failures give verdict "no_live_data" with the reason; a
    plan that cannot be checked raises PlanError."""
    pinned = now is not None
    now = _as_now(now)
    p = normalize_plan(plan, symbol)
    state, _sd, _hol = session_to_judge(now)
    want_quote = quote is None and state in ("live", "closed")
    if bars is None or daily is None or want_quote:
        with _pinned_now(now if pinned else None):
            return _check(p, now, bars, daily, quote, want_quote)
    return _check(p, now, bars, daily, quote or None, False)


def _check(p, now, bars, daily, quote, want_quote):
    sym = p["symbol"]
    errors, notes, warnings = [], [], []
    bars, daily, quote = _fetch(sym, bars, daily, quote if quote is not False else None,
                                want_quote and quote is not False, errors)
    state, sdate, hol = session_to_judge(now)
    now_e = now.timestamp()
    fo = symbols.is_fo(sym)
    cont_end = datetime.datetime.combine(sdate, market.continuous_end(sdate, fo), market.IST)

    m5 = _clean_intraday(bars, sym, now, notes) if bars is not None else None
    idx_done = [i for i in range(len(m5)) if m5.bar_end(i) <= now_e] if m5 is not None else []
    day_done = [i for i in idx_done if m5.date(i) == sdate]
    forming = None
    if m5 is not None and state == "live" and len(m5):
        k = len(m5) - 1
        if m5.date(k) == sdate and m5.bar_end(k) > now_e:
            forming = _forming_dict(m5, k)

    # ---- daily context
    dprev = []
    dsess = None
    if daily is not None:
        for i in range(len(daily)):
            d = daily.date(i)
            if d < sdate:
                dprev.append(i)
            elif d == sdate:
                dsess = i
    prev_close = daily.c[dprev[-1]] if dprev else None
    if dprev and daily.date(dprev[-1]) != market.prev_trading_day(sdate):
        notes.append("the daily bars before %s end on %s, so the previous close is from %s"
                     % (_day(sdate), _day(daily.date(dprev[-1])), _day(daily.date(dprev[-1]))))
    q_ok = None
    if quote and quote.get("price") is not None and quote.get("time"):
        qt = _parse_dt(quote["time"])
        if qt.date() == sdate and qt <= now + timedelta(minutes=1):
            q_ok = (float(quote["price"]), qt)
            if prev_close is None and quote.get("prev_close"):
                prev_close = float(quote["prev_close"])
    atr_v = ema20 = None
    if len(dprev) >= 15:
        hh = [daily.h[i] for i in dprev]
        ll = [daily.l[i] for i in dprev]
        cc = [daily.c[i] for i in dprev]
        atr_v = _last(ind.atr(hh, ll, cc, 14))
        if len(cc) >= 20:
            ema20 = _last(ind.ema(cc, 20))
    sess_over = now >= market.session_close(sdate)
    dsess_done = dsess is not None and daily.bar_end(dsess) <= now_e

    # ---- the judged session's technicals
    tech = {"bars": len(day_done), "first_bar": None, "last_bar": None}
    as_of = None
    last_price = None
    last_src = None
    if day_done:
        i0, i1 = day_done[0], day_done[-1]
        as_of = market.to_ist(m5.bar_end(i1))
        tech["first_bar"] = _hm(m5.ist(i0))
        tech["last_bar"] = _hm(m5.ist(i1))
        if m5.ist(i0).time() != market.OPEN:
            notes.append("the first 5-minute bar of %s starts at %s IST, not 09:15" % (_day(sdate), _hm(m5.ist(i0))))
        o = m5.o[i0]
        hi = max(m5.h[i] for i in day_done)
        lo = min(m5.l[i] for i in day_done)
        last_price, last_src = m5.c[i1], "last completed 5-minute bar"
        if state != "live":
            if dsess_done:
                last_price, last_src = daily.c[dsess], "official close (daily bar)"
                hi, lo = max(hi, daily.h[dsess]), min(lo, daily.l[dsess])
            elif q_ok and q_ok[1] >= as_of:
                last_price, last_src = q_ok[0], "quote"
        vw = _last(ind.vwap([m5.h[i] for i in day_done], [m5.l[i] for i in day_done],
                            [m5.c[i] for i in day_done], [m5.v[i] for i in day_done],
                            [m5.t[i] for i in day_done]))
        closes = [m5.c[i] for i in idx_done if m5.t[i] <= m5.t[i1]]
        e9 = _last(ind.ema(closes, 9))
        e21 = _last(ind.ema(closes, 21))
        rs = _last(ind.rsi(closes, 14))
        orb = [i for i in day_done if market.OPEN <= m5.ist(i).time() < market.ORB_END]
        if len(orb) >= 3:
            orh, orl = max(m5.h[i] for i in orb), min(m5.l[i] for i in orb)
            pos = "above" if last_price > orh else ("below" if last_price < orl else "inside")
            or_block = {"high": orh, "low": orl, "state": "complete", "position": pos}
        else:
            or_block = {"high": None, "low": None, "position": None,
                        "state": "forming" if (state == "live" and now.time() < market.ORB_END) else "incomplete"}
        rv, rv_n, rv_skip = _cum_rvol(m5, idx_done, sdate, m5.ist(i1).time())
        if rv_skip:
            notes.append("relative volume leaves out %d earlier session(s) whose bars stop before %s IST"
                         % (len(rv_skip), _hm(m5.ist(i1))))
        tech.update({
            "open": o, "high": hi, "low": lo,
            "gap_pct": _r((o / prev_close - 1) * 100) if prev_close else None,
            "vwap": _r(vw), "vs_vwap_pct": _r((last_price / vw - 1) * 100) if vw else None,
            "opening_range": or_block,
            "ema9": _r(e9), "ema21": _r(e21),
            "ema_order": None if e9 is None or e21 is None else ("9>21" if e9 > e21 else ("9<21" if e9 < e21 else "9=21")),
            "rsi14": _r(rs, 1),
            "rel_volume": _r(rv), "rel_volume_sessions": rv_n, "rel_volume_slot": _hm(m5.ist(i1)),
        })
    elif state != "live" and dsess_done:
        # no 5-minute bars for a session that is over: the daily bar still gives the official prices
        last_price, last_src = daily.c[dsess], "official close (daily bar)"
        tech.update({"open": daily.o[dsess], "high": daily.h[dsess], "low": daily.l[dsess],
                     "gap_pct": _r((daily.o[dsess] / prev_close - 1) * 100) if prev_close else None})
    tech["last_price"] = _r(last_price)
    tech["last_price_source"] = last_src
    tech["prev_close"] = _r(prev_close)
    tech["change_pct"] = _r((last_price / prev_close - 1) * 100) if last_price and prev_close else None
    tech["atr14_daily"] = _r(atr_v)
    tech["atr_pct"] = _r(atr_v / prev_close * 100) if atr_v and prev_close else None
    if atr_v and tech.get("high") is not None:
        tech["range_atr"] = _r((tech["high"] - tech["low"]) / atr_v)
    else:
        tech["range_atr"] = None
    tech["ema20_daily"] = _r(ema20)
    tech["vs_ema20_pct"] = _r((last_price / ema20 - 1) * 100) if last_price and ema20 else None

    # ---- latest traded price
    latest, latest_t, latest_src = last_price, as_of, last_src
    if state == "live":
        if forming:
            latest, latest_t, latest_src = forming["close"], now, "forming 5-minute bar"
        if q_ok and (as_of is None or q_ok[1] >= as_of):
            latest, latest_t, latest_src = q_ok[0], q_ok[1], "quote"
    elif last_src and last_src.startswith("official"):
        latest_t = market.session_close(sdate)
    tech["latest_price"] = _r(latest)
    tech["latest_price_time"] = _iso(latest_t)
    tech["latest_price_source"] = latest_src

    # ---- freshness
    stale = None
    if as_of is not None:
        ref = min(now, cont_end) if state == "live" else cont_end
        stale = max(0, int((ref - as_of).total_seconds() // 60))
        if state != "live" and stale > 0:
            notes.append("the 5-minute bars of %s stop at %s IST, %d minutes before continuous trading ended at %s "
                         "(provider gap); the close comes from the daily bar or the quote"
                         % (_day(sdate), _hm(as_of), stale, _hm(cont_end)))
    if state == "live" and now >= cont_end and cont_end.time() < market.CLOSE:
        notes.append("continuous trading in %s ended at %s IST (closing auction); the close is set by the auction "
                     "at 15:30" % (sym, _hm(cont_end)))

    # ---- plan window and the level rules
    levels = _levels(p, m5, daily, quote=q_ok, forming=forming, state=state, sdate=sdate, now=now,
                     or_block=tech.get("opening_range"), latest=(latest, latest_t))
    inval = _invalidations(p, levels, now)

    # ---- signals and verdict
    signals = _signals(tech) if day_done else []
    short = p.get("side") == "short"
    if short:
        against = [s for s in signals if s["name"] in CAUTION_SIGNALS and s["bullish"] is True]
        chg_, atrp_ = tech.get("change_pct"), tech.get("atr_pct")
        if day_done and chg_ is not None and atrp_ and chg_ >= atrp_:
            against.append(_signal("day_change_atr", _r(chg_ / atrp_), True,
                                   "day change %s, a full daily ATR (%s) up" % (_pct(chg_), _pct(atrp_, False))))
    else:
        against = [s for s in signals if s["name"] in CAUTION_SIGNALS and s["bullish"] is False]
    score = sum(1 if s["bullish"] else -1 for s in signals if s["bullish"] is not None)
    score = max(SCORE_MIN, min(SCORE_MAX, score))
    nodata = _no_data_reason(state, sdate, now, day_done, stale, as_of, errors, m5, sym)
    if inval:
        verdict = "invalidated"
        reasons = [t for _c, t in inval]
    elif nodata:
        verdict = "no_live_data"
        reasons = [nodata]
    elif len(against) >= CAUTION_MIN:
        verdict = "caution"
        if short:
            reasons = ["%d of the bullish signs a short should not have: %s"
                       % (len(against), "; ".join(s["text"] for s in against))]
        else:
            reasons = ["%d of the bearish signs a pick should not have: %s"
                       % (len(against), "; ".join(s["text"] for s in against))]
    elif short and tech.get("vs_vwap_pct") is not None and tech["vs_vwap_pct"] < 0 and tech.get("ema_order") == "9<21":
        verdict = "confirmed"
        reasons = ["Price %s is below the session VWAP %s and the 5-minute EMA9 %s is below the EMA21 %s: the session "
                   "leans with the short" % (_inr(last_price), _inr(tech["vwap"]), _inr(tech["ema9"]),
                                             _inr(tech["ema21"]))]
    elif not short and tech.get("vs_vwap_pct") is not None and tech["vs_vwap_pct"] > 0 \
            and tech.get("ema_order") == "9>21":
        verdict = "confirmed"
        reasons = ["Price %s is above the session VWAP %s and the 5-minute EMA9 %s is above the EMA21 %s"
                   % (_inr(last_price), _inr(tech["vwap"]), _inr(tech["ema9"]), _inr(tech["ema21"]))]
    elif short:
        verdict = "neutral"
        reasons = ["Mixed: the session neither confirms the short (below VWAP with EMA9 under EMA21) nor shows "
                   "%d bullish signs (score %+d)" % (CAUTION_MIN, score)]
    else:
        verdict = "neutral"
        reasons = ["Mixed: the session neither confirms the plan (above VWAP with EMA9 over EMA21) nor shows "
                   "%d bearish signs (score %+d)" % (CAUTION_MIN, score)]
    if levels.get("trigger_note"):
        notes.append("Next-session plan: " + levels["trigger_note"])
    if verdict != "invalidated" and levels.get("in_play") is False and levels.get("since"):
        notes.append("the plan's levels are not in play until %s IST, so no level has been tested yet"
                     % _iso(_parse_dt(levels["since"]))[:16].replace("T", " "))
    if state in ("pre_open", "holiday") and verdict not in ("invalidated",):
        why = ("it is before the 09:15 open" if state == "pre_open"
               else "NSE is closed today (%s)" % (hol or "not a trading day"))
        reasons.insert(0, "Judged on the last session, %s, because %s; re-check after 09:30 IST on the next session"
                       % (_day(sdate), why))
    if p["provisional"] and verdict not in ("invalidated",):
        warnings.append("This is a next-session plan: its levels are provisional until the 09:15-09:30 opening range "
                        "is known; re-run the pick after 09:30 IST for the confirmed numbers")
    if verdict == "caution":
        warnings.append("Today's action leans against the plan: consider waiting for it to improve or skipping it")
    zs = zone_status(p, levels)
    if errors:
        notes.extend(errors)

    q_provider = (quote or {}).get("provider")
    result = {
        "symbol": sym,
        "verdict": verdict,
        "verdict_label": VERDICT_LABELS[verdict],
        "reason": reasons[0] if reasons else "",
        "reasons": reasons,
        "score": score,
        "side": p.get("side", "long"),
        "score_for_plan": -score if short else score,
        "zone_status": zs,
        "signals": signals,
        "session_state": state,
        "session_date": sdate.isoformat(),
        "holiday_name": hol,
        "now": _iso(now),
        "as_of": _iso(as_of),
        "provider": (bars.provider if bars is not None else (daily.provider if daily is not None else None)),
        "providers": {"5m": bars.provider if bars is not None else None,
                      "1d": daily.provider if daily is not None else None,
                      "quote": q_provider},
        "delayed": bool((quote or {}).get("delayed", True)),
        "stale_minutes": stale,
        "continuous_end": _hm(cont_end),
        "plan": p,
        "levels": levels,
        "technicals": tech,
        "forming_bar": forming,
        "quote": quote or None,
        "badge": {"label": "Live: " + VERDICT_LABELS[verdict].lower(),
                  "tone": BADGE_TONES[verdict], "title": reasons[0] if reasons else ""},
        "warnings": warnings,
        "notes": notes,
        "data_notes": list(bars.notes) if bars is not None else [],
        "note": NOTE,
        "disclaimer": DISCLAIMER,
    }
    return result


def _no_data_reason(state, sdate, now, day_done, stale, as_of, errors, m5, sym):
    if not day_done:
        if state == "live" and now.time() < (datetime.datetime.combine(sdate, market.OPEN) +
                                             timedelta(minutes=5)).time():
            return ("No 5-minute bar of today has completed yet: the first one (09:15-09:20 IST) ends at 09:20; "
                    "check again after it")
        if errors and m5 is None:
            return "No 5-minute bars for %s could be loaded (%s)" % (sym, "; ".join(errors))
        if state == "live":
            return ("No 5-minute bar of today (%s) has arrived from the data provider yet (it is %s IST)"
                    % (_day(sdate), _hm(now)))
        return "No 5-minute bars for %s on %s from the data provider" % (sym, _day(sdate))
    if state == "live" and stale is not None and stale > STALE_MINUTES:
        return ("The latest completed 5-minute bar ended at %s IST, %d minutes ago (more than %d): the data is "
                "delayed or stopped, so today's action cannot be judged" % (_hm(as_of), stale, STALE_MINUTES))
    return None


def _levels(p, m5, daily, *, quote, forming, state, sdate, now, or_block, latest):
    """High and low since the plan's start (every price that traded), and the effective entry levels."""
    since = _parse_dt(p.get("since")) if p.get("since") else datetime.datetime.combine(sdate, market.OPEN, market.IST)
    out = {"since": _iso(since), "in_play": None, "high_since": None, "low_since": None, "sources": [],
           "trigger": p["trigger"], "buy_limit": p.get("buy_limit"), "sell_limit": p.get("sell_limit"),
           "entry_limit": p.get("entry_limit"), "stop": p["stop"], "target": p["target"],
           "latest_price": _r(latest[0]), "latest_in_window": False, "side": p.get("side", "long")}
    short = p.get("side") == "short"
    if short and p["provisional"] and p["entry_type"] == "stop" and or_block and or_block.get("state") == "complete" \
            and since.date() == sdate:
        with market.tick_reference(p.get("tick_ref_close")):
            orl = or_block["low"]
            below = market.round_to_tick(max(orl - market.tick_size(orl), 0.0), "down")
            eff = min(p["trigger"], below)
            if eff < p["trigger"] - 1e-9:
                out["trigger"] = eff
                out["sell_limit"] = out["entry_limit"] = costs.order_prices(eff, p["stop"], "stop",
                                                                            side="short")["sell_limit"]
                out["trigger_note"] = ("the trigger is one tick below the 09:15-09:30 low %s, below the planned %s"
                                       % (_inr(orl), _inr(p["trigger"])))
    elif p["provisional"] and p["entry_type"] == "stop" and or_block and or_block.get("state") == "complete" \
            and since.date() == sdate:
        with market.tick_reference(p.get("tick_ref_close")):
            orh = or_block["high"]
            eff = max(p["trigger"], market.round_to_tick(orh + market.tick_size(orh), "up"))
            if eff > p["trigger"] + 1e-9:
                out["trigger"] = eff
                out["buy_limit"] = out["entry_limit"] = costs.order_prices(eff, p["stop"], "stop")["buy_limit"]
                out["trigger_note"] = ("the trigger is one tick above the 09:15-09:30 high %s, above the planned %s"
                                       % (_inr(orh), _inr(p["trigger"])))
    if since > now:
        out["in_play"] = False
        return out
    out["in_play"] = True
    hs, ls = [], []
    since_e = since.timestamp()
    d = since.date()
    m5_days = set(m5.sessions()) if m5 is not None and len(m5) else set()
    while d <= sdate:
        if market.is_trading_day(d):
            got = False
            if d in m5_days:
                for i in range(len(m5)):
                    if m5.date(i) == d and m5.t[i] >= since_e and m5.t[i] <= now.timestamp():
                        hs.append(m5.h[i])
                        ls.append(m5.l[i])
                        got = True
                if got:
                    out["sources"].append("%s 5-minute bars" % d.isoformat())
            if daily is not None and since <= datetime.datetime.combine(d, market.OPEN, market.IST):
                last_d = len(daily) - 1
                for i in range(len(daily)):
                    # a finished daily bar, or the one still forming (never a captured bar from the future)
                    if daily.date(i) == d and daily.t[i] <= now.timestamp() and (
                            daily.bar_end(i) <= now.timestamp() or (i == last_d and not daily.last_bar_complete)):
                        hs.append(daily.h[i])
                        ls.append(daily.l[i])
                        got = True
                        out["sources"].append("%s daily bar" % d.isoformat())
            if not got:
                out["sources"].append("%s: no bars" % d.isoformat())
        d += timedelta(days=1)
    if quote and quote[1] >= since:
        hs.append(quote[0])
        ls.append(quote[0])
        out["sources"].append("quote")
    if latest[0] is not None and latest[1] is not None and latest[1] >= since:
        out["latest_in_window"] = True
        hs.append(latest[0])
        ls.append(latest[0])
    out["high_since"] = _r(max(hs)) if hs else None
    out["low_since"] = _r(min(ls)) if ls else None
    return out


def _invalidations_short(p, lv, since_txt, out):
    """The mirrored level rules of a short plan (stop above, target below, sell limit below the entry)."""
    if lv.get("trigger") is not None and lv["trigger"] <= p["target"]:
        out.append(("no_room", "The opening range moves the trigger down to %s, at or below the target %s: the plan has "
                    "no room left (%s)" % (_inr(lv["trigger"]), _inr(p["target"]), lv.get("trigger_note", ""))))
    lo, hi = lv.get("low_since"), lv.get("high_since")
    if hi is not None and hi >= p["stop"]:
        out.append(("stop", "The stop %s above the entry has already traded (high %s%s): the short failed before the "
                    "entry" % (_inr(p["stop"]), _inr(hi), since_txt)))
    if lo is not None and lo <= p["target"]:
        out.append(("target", "The target %s below the entry has already traded (low %s%s): the fall happened without "
                    "this plan" % (_inr(p["target"]), _inr(lo), since_txt)))
    latest = lv.get("latest_price")
    lim = lv.get("sell_limit")
    if p["entry_type"] == "market" and lv.get("latest_in_window") and latest is not None and lim and latest < lim:
        out.append(("chase", "The price %s is already below the plan's sell limit %s: the LIMIT sell would not fill; "
                    "do not chase it" % (_inr(latest), _inr(lim))))
    if p["entry_type"] == "stop" and lo is not None and lo <= lv["trigger"]:
        if latest is not None and lv.get("latest_in_window") and lim and latest < lim:
            out.append(("sell_stop", "The sell-stop %s has already traded through its sell limit %s (low %s, now %s): "
                        "the SL sell would not fill; the fall started without this plan"
                        % (_inr(lv["trigger"]), _inr(lim), _inr(lo), _inr(latest))))
        else:
            out.append(("sell_stop", "The sell-stop %s has already traded (low %s%s): a missed fill, the fall started "
                        "without this plan" % (_inr(lv["trigger"]), _inr(lo), since_txt)))
    return out


ZONE_LABELS = {
    ("long", "in_zone"): "In the buy zone", ("short", "in_zone"): "In the sell zone",
    ("long", "wait"): "Not reached yet (wait)", ("short", "wait"): "Not reached yet (wait)",
    ("long", "missed"): "Missed (ran past the limit)", ("short", "missed"): "Missed (fell past the limit)",
    ("long", "past_stop"): "Through the stop", ("short", "past_stop"): "Through the stop",
    ("long", "no_price"): "No price yet", ("short", "no_price"): "No price yet",
}
ZONE_TONES = {"in_zone": "good", "wait": "neutral", "missed": "bad", "past_stop": "bad", "no_price": "muted"}


def zone_status(plan, levels):
    """Where the latest traded price sits against the plan's entry zone (module docstring). Never changes the
    verdict."""
    p, lv = plan, levels or {}
    side = p.get("side", "long")
    short = side == "short"
    px = lv.get("latest_price")
    et = p["entry_type"]
    trig = lv.get("trigger") if lv.get("trigger") is not None else p["entry"]
    lim = lv.get("entry_limit") or (lv.get("sell_limit") if short else lv.get("buy_limit"))
    if et == "stop":
        lo, hi = (lim, trig) if short else (trig, lim)
    elif et == "limit":
        lo = hi = p["entry"]
    else:
        lo, hi = (lim, p["entry"]) if short else (p["entry"], lim)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    if px is None:
        status = "no_price"
        text = "No traded price of the session yet"
    elif (px >= p["stop"]) if short else (px <= p["stop"]):
        status = "past_stop"
        text = "%s is %s the stop %s: the idea has failed" % (_inr(px), "at or above" if short else "at or below",
                                                             _inr(p["stop"]))
    elif short:
        if et == "stop" and px > trig:
            status, text = "wait", ("%s is above the trigger %s: the SL sell waits until price trades down there"
                                    % (_inr(px), _inr(trig)))
        elif et == "limit" and px < p["entry"]:
            status, text = "wait", ("%s is below the LIMIT sell %s: it waits for a rally to it" % (_inr(px),
                                                                                                    _inr(p["entry"])))
        elif lim is not None and px < lim:
            status, text = "missed", ("%s is below the sell limit %s: do not chase it down" % (_inr(px), _inr(lim)))
        else:
            status, text = "in_zone", ("%s is inside the sell zone %s-%s: a SELL order placed now can fill"
                                       % (_inr(px), _inr(lo), _inr(hi)))
    else:
        if et == "stop" and px < trig:
            status, text = "wait", ("%s is below the trigger %s: the SL buy waits until price trades up there"
                                    % (_inr(px), _inr(trig)))
        elif et == "limit" and px > p["entry"]:
            status, text = "wait", ("%s is above the LIMIT buy %s: it waits for a dip to it" % (_inr(px),
                                                                                                 _inr(p["entry"])))
        elif lim is not None and px > lim:
            status, text = "missed", ("%s is above the buy limit %s: do not chase it" % (_inr(px), _inr(lim)))
        else:
            status, text = "in_zone", ("%s is inside the buy zone %s-%s: a BUY order placed now can fill"
                                       % (_inr(px), _inr(lo), _inr(hi)))
    return {"status": status, "label": ZONE_LABELS[(side, status)], "tone": ZONE_TONES[status], "text": text,
            "price": _r(px), "low": _r(lo), "high": _r(hi), "side": side, "entry_type": et,
            "in_play": lv.get("in_play")}


def _invalidations(p, lv, now):
    out = []
    vu = p.get("valid_until")
    if vu:
        try:
            vdt = _parse_dt(vu, default_time=market.CLOSE)
        except ValueError:
            vdt = None
        if vdt is not None and now >= vdt:
            when = ("%s IST" % _hm(vdt)) if len(str(vu)) > 10 and vdt.date() == now.date() else (
                "%s %s IST" % (_day(vdt), _hm(vdt)))
            out.append(("expired", "The entry idea expired at %s (it is %s IST): do not enter it now"
                        % (when, _hm(now) if vdt.date() == now.date() else "%s %s" % (_day(now), _hm(now)))))
    if p["mode"] == "intraday" and p.get("session_date") and not out:
        sd = date.fromisoformat(p["session_date"])
        if now.date() > sd:
            out.append(("expired", "This was a day trade for %s, which is over" % _day(sd)))
    if p.get("side") == "short":
        since = _parse_dt(lv["since"]) if lv.get("since") else None
        since_txt = ""
        if since is not None:
            since_txt = (" since %s IST" % _hm(since)) if since.date() == now.date() else (
                " since %s %s IST" % (_day(since), _hm(since)))
        return _invalidations_short(p, lv, since_txt, out)
    if lv.get("trigger") is not None and lv["trigger"] >= p["target"]:
        out.append(("no_room", "The opening range moves the trigger up to %s, at or above the target %s: the plan has "
                    "no room left (%s)" % (_inr(lv["trigger"]), _inr(p["target"]), lv.get("trigger_note", ""))))
    lo, hi = lv.get("low_since"), lv.get("high_since")
    since = _parse_dt(lv["since"]) if lv.get("since") else None
    since_txt = ""
    if since is not None:
        since_txt = (" since %s IST" % _hm(since)) if since.date() == now.date() else (
            " since %s %s IST" % (_day(since), _hm(since)))
    if lo is not None and lo <= p["stop"]:
        out.append(("stop", "The stop %s has already traded (low %s%s): the setup failed before the entry"
                    % (_inr(p["stop"]), _inr(lo), since_txt)))
    if hi is not None and hi >= p["target"]:
        out.append(("target", "The target %s has already traded (high %s%s): the move happened without this plan"
                    % (_inr(p["target"]), _inr(hi), since_txt)))
    latest = lv.get("latest_price")
    if p["entry_type"] == "market" and lv.get("latest_in_window") and latest is not None and latest > lv["buy_limit"]:
        out.append(("chase", "The price %s is already above the plan's buy limit %s: the LIMIT buy would not fill; "
                    "do not chase it" % (_inr(latest), _inr(lv["buy_limit"]))))
    if p["entry_type"] == "stop" and hi is not None and hi >= lv["trigger"]:
        if latest is not None and lv.get("latest_in_window") and latest > lv["buy_limit"]:
            out.append(("buy_stop", "The buy-stop %s has already traded through its buy limit %s (high %s, now %s): "
                        "the SL buy would not fill; the move started without this plan"
                        % (_inr(lv["trigger"]), _inr(lv["buy_limit"]), _inr(hi), _inr(latest))))
        else:
            out.append(("buy_stop", "The buy-stop %s has already traded (high %s%s): a missed fill, the move started "
                        "without this plan" % (_inr(lv["trigger"]), _inr(hi), since_txt)))
    return out


def _signal(name, value, bullish, text):
    return {"name": name, "value": value, "bullish": bullish, "text": text}


def _signals(t):
    out = []
    px = t.get("last_price")
    vw = t.get("vwap")
    if px is not None and vw:
        b = True if px > vw else (False if px < vw else None)
        out.append(_signal("vwap", t["vs_vwap_pct"], b, "%s the session VWAP %s (%s)"
                           % ("above" if b else ("below" if b is False else "at"), _inr(vw), _pct(t["vs_vwap_pct"]))))
    if px is not None and t.get("open") is not None:
        o = t["open"]
        b = True if px > o else (False if px < o else None)
        out.append(_signal("open", _r((px / o - 1) * 100), b, "%s the session's open %s"
                           % ("above" if b else ("below" if b is False else "at"), _inr(o))))
    if t.get("ema_order"):
        b = {"9>21": True, "9<21": False}.get(t["ema_order"])
        out.append(_signal("ema", t["ema_order"], b, "5-minute EMA9 %s %s EMA21 %s"
                           % (_inr(t["ema9"]), {"9>21": "above", "9<21": "below"}.get(t["ema_order"], "equal to"),
                              _inr(t["ema21"]))))
    if t.get("rsi14") is not None:
        r = t["rsi14"]
        b = False if r < RSI_LOW else (True if r >= RSI_HIGH else None)
        out.append(_signal("rsi", r, b, "5-minute RSI(14) %.1f%s" % (r, " (weak, under 40)" if b is False else (
            " (strong, 60 or more)" if b else ""))))
    chg, atrp = t.get("change_pct"), t.get("atr_pct")
    if chg is not None and atrp:
        mult = chg / atrp
        b = False if chg <= -atrp else None
        out.append(_signal("day_change_atr", _r(mult), b, "day change %s vs the previous close %s, %.1f x the daily "
                           "ATR of %s%s" % (_pct(chg), _inr(t.get("prev_close")), mult, _pct(atrp, False),
                                            " (a full ATR down)" if b is False else "")))
    rv = t.get("rel_volume")
    if rv is not None and chg is not None:
        b = None
        if rv >= RVOL_HIGH and chg < 0:
            b = False
        elif rv >= RVOL_HIGH and chg > 0:
            b = True
        out.append(_signal("volume", rv, b, "relative volume %.2fx to %s IST (%d sessions)%s"
                           % (rv, t.get("rel_volume_slot"), t.get("rel_volume_sessions") or 0,
                              " on a down move" if b is False else (" on an up move" if b else ""))))
    orb = t.get("opening_range") or {}
    if orb.get("state") == "complete":
        pos = orb["position"]
        b = {"above": True, "below": False}.get(pos)
        out.append(_signal("opening_range", pos, b, "%s the 09:15-09:30 range %s-%s"
                           % ({"above": "above", "below": "below"}.get(pos, "inside"), _inr(orb["low"]),
                              _inr(orb["high"]))))
    if px is not None and t.get("ema20_daily"):
        e = t["ema20_daily"]
        b = True if px > e else (False if px < e else None)
        out.append(_signal("daily_ema20", t["vs_ema20_pct"], b, "%s the daily EMA20 %s (%s)"
                           % ("above" if b else ("below" if b is False else "at"), _inr(e), _pct(t["vs_ema20_pct"]))))
    if t.get("gap_pct") is not None:
        out.append(_signal("gap", t["gap_pct"], None, "opened %s vs the previous close (gap %s)"
                           % (_inr(t.get("open")), _pct(t["gap_pct"]))))
    if t.get("range_atr") is not None:
        out.append(_signal("range_atr", t["range_atr"], None, "the session's range %s-%s is %.2f x the daily ATR %s"
                           % (_inr(t.get("low")), _inr(t.get("high")), t["range_atr"], _inr(t.get("atr14_daily")))))
    return out


# ------------------------------------------------------------------ many

def _is_pick(x):
    return isinstance(x, dict) and ("exit_plan" in x or "orders" in x)


def _items(items):
    """-> [(symbol, plan | Exception, series kwargs)] in input order."""
    out = []
    if isinstance(items, dict):
        seq = list(items.items())
    else:
        seq = list(items or [])
    for it in seq:
        try:
            if isinstance(it, dict) and "plan" in it:
                # {"symbol", "plan" (a plan or a pick), "bars", "daily", "quote"}: series the caller already has
                pl = it["plan"]
                pl = plan_from_pick(pl, it.get("result")) if _is_pick(pl) else normalize_plan(pl, it.get("symbol"))
                kw = {k: it.get(k) for k in ("bars", "daily", "quote")}
                out.append((pl["symbol"], pl, kw))
                continue
            if isinstance(it, tuple) and len(it) == 2:
                sym, plan = it
                if _is_pick(plan):
                    plan = plan_from_pick(plan)
                out.append((symbols.normalize(sym), normalize_plan(plan, sym), {}))
            elif _is_pick(it):
                pl = plan_from_pick(it)
                out.append((pl["symbol"], pl, {}))
            elif isinstance(it, dict):
                pl = normalize_plan(it)
                out.append((pl["symbol"], pl, {}))
            else:
                raise PlanError("an item must be a pick, a plan with a symbol, or (symbol, plan)")
        except Exception as e:  # noqa: BLE001
            key = None
            if isinstance(it, tuple) and it:
                key = it[0]
            elif isinstance(it, dict):
                key = it.get("symbol")
            try:
                key = symbols.normalize(key) if key else "item %d" % (len(out) + 1)
            except ValueError:
                key = str(key)
            out.append((key, e, {}))
    return out


def _failed(sym, plan, now, reason):
    state, sdate, hol = session_to_judge(now)
    return {
        "symbol": sym, "verdict": "no_live_data", "verdict_label": VERDICT_LABELS["no_live_data"],
        "reason": reason, "reasons": [reason], "score": 0, "signals": [], "session_state": state,
        "side": (plan or {}).get("side", "long") if isinstance(plan, dict) else "long", "score_for_plan": 0,
        "zone_status": None,
        "session_date": sdate.isoformat(), "holiday_name": hol, "now": _iso(now), "as_of": None,
        "provider": None, "providers": {"5m": None, "1d": None, "quote": None}, "delayed": True,
        "stale_minutes": None, "continuous_end": None, "plan": plan if isinstance(plan, dict) else None,
        "levels": None, "technicals": None, "forming_bar": None, "quote": None,
        "badge": {"label": "Live: no live data", "tone": BADGE_TONES["no_live_data"], "title": reason},
        "warnings": [], "notes": [], "data_notes": [], "note": NOTE, "disclaimer": DISCLAIMER,
    }


def check_many(items, *, now=None, workers=6, progress=None, budget_s=DEFAULT_BUDGET_S):
    """{symbol: check result} in input order; never raises. items: picks (as pick() returns them), plans with
    a "symbol", (symbol, plan) pairs, {symbol: plan}, or {"symbol", "plan" (plan or pick), "bars", "daily",
    "quote"} dicts carrying series the caller already holds (only what is missing is fetched; quote=False
    skips the quote). A symbol that fails, or whose data has not arrived within budget_s seconds (None = no
    limit), gets verdict "no_live_data" with the reason. progress(done, total, symbol) is called from the
    calling thread."""
    t0 = _time.monotonic()
    try:
        nowdt = _as_now(now)
    except Exception:  # noqa: BLE001
        nowdt = market.now_ist()
    try:
        pairs = _items(items)
    except Exception as e:  # noqa: BLE001
        return {"error": _failed("error", None, nowdt, "the items could not be read: %s" % e)}
    results = {}
    todo = []
    for sym, plan, kw in pairs:
        if isinstance(plan, Exception):
            results[sym] = _failed(sym, None, nowdt, "The plan could not be checked: %s" % plan)
        else:
            todo.append((sym, plan, kw))
    total = len(pairs)
    done_n = [total - len(todo)]

    def tick(sym):
        if progress:
            try:
                progress(done_n[0], total, sym)
            except Exception:  # noqa: BLE001 (a failing callback never stops the check)
                pass

    if todo:
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(int(workers or 1), len(todo))),
                                                   thread_name_prefix="livecheck")
        try:
            with _pinned_now(nowdt if now is not None else None):
                futs = {}
                live_q = session_to_judge(nowdt)[0] in ("live", "closed")
                for sym, plan, kw in todo:
                    q = kw.get("quote")
                    futs[ex.submit(_check, plan, nowdt, kw.get("bars"), kw.get("daily"), q,
                                   live_q and q is None)] = (sym, plan)
                remaining = None if budget_s is None else max(0.0, float(budget_s) - (_time.monotonic() - t0))
                try:
                    for f in concurrent.futures.as_completed(futs, timeout=remaining):
                        sym, plan = futs[f]
                        try:
                            results[sym] = f.result()
                        except Exception as e:  # noqa: BLE001
                            results[sym] = _failed(sym, plan, nowdt, "The live check failed: %s" % e)
                        done_n[0] += 1
                        tick(sym)
                except concurrent.futures.TimeoutError:
                    pass
                for f, (sym, plan) in futs.items():
                    if sym not in results:
                        f.cancel()
                        results[sym] = _failed(sym, plan, nowdt, "The live data for %s did not arrive within %s s, "
                                               "so today's action was not checked" % (sym, _fmt_s(budget_s)))
                        done_n[0] += 1
                        tick(sym)
        finally:
            ex.shutdown(wait=False)
    return {sym: results[sym] for sym, _p, _k in pairs if sym in results}


SUMMARY_KEYS = ("verdict", "verdict_label", "reason", "reasons", "score", "signals", "session_state", "session_date",
                "as_of", "provider", "delayed", "stale_minutes", "badge", "note", "side", "score_for_plan",
                "zone_status")


def summary(res):
    """The compact block a Pick carries as "live_check" (docs/design/livecheck.md), plus the key levels."""
    if not res:
        return None
    out = {k: res.get(k) for k in SUMMARY_KEYS}
    t = res.get("technicals") or {}
    out["last_price"] = t.get("last_price")
    out["latest_price"] = t.get("latest_price")
    out["change_pct"] = t.get("change_pct")
    out["vwap"] = t.get("vwap")
    lv = res.get("levels") or {}
    out["levels"] = {k: lv.get(k) for k in ("since", "in_play", "high_since", "low_since", "trigger", "buy_limit",
                                            "sell_limit", "entry_limit")} if lv else None
    return out


def _fmt_s(x):
    return "%g" % float(x) if x is not None else "?"


# ------------------------------------------------------------------ text

def format_text(res):
    """The live check as plain text (CLI)."""
    if not res:
        return ""
    t = res.get("technicals") or {}
    head = "LIVE CHECK %s: %s (score %+d)" % (res.get("symbol"), res.get("verdict_label", res.get("verdict")).upper(),
                                             int(res.get("score") or 0))
    state = {"live": "live", "closed": "closed", "pre_open": "before the open, judged on the last session",
             "holiday": "NSE closed today, judged on the last session"}.get(res.get("session_state"), "")
    when = []
    if res.get("session_date"):
        when.append(_day(res["session_date"]))
    if state:
        when.append(state)
    if res.get("as_of"):
        when.append("bars to %s IST" % res["as_of"][11:16])
    src = res.get("provider")
    if src:
        when.append("%s%s" % (src, ", delayed" if res.get("delayed") else ""))
    if res.get("stale_minutes") is not None and res.get("session_state") == "live":
        when.append("%d min old" % res["stale_minutes"])
    lines = [head, "  " + ", ".join(when)]
    for r in res.get("reasons") or []:
        lines.append("  - " + r)
    if t.get("last_price") is not None:
        lines.append("  Price %s (%s vs the previous close %s); open %s, high %s, low %s"
                     % (_inr(t["last_price"]), _pct(t.get("change_pct")), _inr(t.get("prev_close")),
                        _inr(t.get("open")), _inr(t.get("high")), _inr(t.get("low"))))
    if t.get("latest_price") is not None and t.get("latest_price") != t.get("last_price"):
        lines.append("  Latest traded %s (%s, %s)" % (_inr(t["latest_price"]), t.get("latest_price_source"),
                                                     (t.get("latest_price_time") or "")[11:16]))
    lv = res.get("levels") or {}
    pl = res.get("plan") or {}
    if pl:
        short = pl.get("side") == "short"
        lines.append("  Plan%s: %s entry %s (%s limit %s), stop %s, target %s; levels %s"
                     % (" (SHORT)" if short else "", pl.get("entry_type"), _inr(lv.get("trigger") or pl.get("entry")),
                        "sell" if short else "buy",
                        _inr((lv.get("sell_limit") or pl.get("sell_limit")) if short else
                             (lv.get("buy_limit") or pl.get("buy_limit"))), _inr(pl.get("stop")), _inr(pl.get("target")),
                        ("not in play until %s" % (lv.get("since") or "")[:16].replace("T", " ")
                         if lv.get("in_play") is False else
                         ("high %s / low %s since %s" % (_inr(lv.get("high_since")), _inr(lv.get("low_since")),
                                                        (lv.get("since") or "")[:16].replace("T", " "))))))
    sig = res.get("signals") or []
    if sig:
        lines.append("  Signals:")
        for s in sig:
            mark = "+" if s["bullish"] else ("-" if s["bullish"] is False else " ")
            lines.append("    %s %s" % (mark, s["text"]))
    if res.get("forming_bar"):
        fb = res["forming_bar"]
        lines.append("  Forming bar %s-%s: %s (not counted in the signals)"
                     % (fb["start"][11:16], fb["end"][11:16], _inr(fb["close"])))
    zs = res.get("zone_status")
    if zs:
        lines.append("  Zone: %s: %s" % (zs.get("label"), zs.get("text")))
    for w in res.get("warnings") or []:
        lines.append("  Warning: " + w)
    for n in res.get("notes") or []:
        lines.append("  Note: " + n)
    lines.append("  " + res.get("note", NOTE))
    lines.append("  " + res.get("disclaimer", DISCLAIMER))
    return "\n".join(lines)
