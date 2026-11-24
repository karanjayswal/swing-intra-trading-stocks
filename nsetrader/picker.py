"""The stock picker: capital, target %, period and risk in, the best NSE trade plan out (DESIGN.md §1, §5, §6.1).

    pick(capital, target_pct, period, risk_amount=None, risk_pct=None, universe="nifty200", symbols=None,
         top=5, now=None, progress=None, *, events=None, workers=None) -> dict      (shape: DESIGN §6.1)
    format_text(result) -> str         the human trade plan the CLI prints
    plan_json(result, pick=None) -> dict / write_plan(result, path, pick=None)
                                       trader/plan.json in trader-exit's shape (+ trader-pick keys)
    parse_period / parse_money / parse_risk / parse_pct   input parsing shared by the CLI and the UI

Everything here glues the other modules together; no market logic is re-implemented:
  data.get_many / index_series   bars (Yahoo -> Moneycontrol -> NSE bhavcopy, or $NSETRADER_FIXTURES)
  setups.detect_*                the setups, evaluated at the last COMPLETED bar (no look-ahead)
  costs.size_position            whole shares within the capital AND the rupee risk budget, charges included
  simulate.first_passage / analogs / p_fill / duration_summary / realistic_target_pct
  market                         IST clock, NSE calendar, flat_by(session date), ticks, ₹ formatting

Mode
  period "intraday" -> intraday; anything else is swing with N sessions (2d=2, 1w=5, 2w=10, 1m=21, 3m=63,
  Nd=N, also Nw=5N and Nm=21N; 1 <= N <= 126).
  Intraday session: today if it is an NSE trading day and now is before 14:30, else the next trading day.
    * 09:30 <= now < 14:30 on a trading day: LIVE. Setups on the last completed 5-minute bars of today.
      The contract says "at the last completed bar"; a setup found on one of the 2 bars before it is kept
      too while its own valid_until is still ahead, it has not been invalidated (no low at/below its stop
      since) and a buy-stop has not already traded (a missed fill). One setup per stock (newest bar,
      then best score).
    * otherwise: a PLAN FOR THE NEXT SESSION (horizon.next_session_plan = True) from daily bars
      (setups.detect_next_session_at on the last daily bar dated before the session). Before 09:30 on a
      trading day that session is today. Levels are provisional until the 09:15-09:30 range is known.
  Swing horizon: starts today if today is a trading day and its 09:15 open has not come yet, else on
    the next trading day (during a session the setups still come from yesterday's completed bar, so an
    entry "at the open" today would be in the past; a warning says so, and when the daily series already
    has today's forming bar, setups whose stop, buy-stop or market buy limit today's prices went through
    are dropped); ends add_trading_days(start, N - 1).

Pipeline (swing; intraday differs as noted)
  1. Universe: symbols.universe(name) or the user's .NS list (normalized, order kept, duplicates dropped).
  2. Prices: 2 years of daily bars (data.get_many, WORKERS threads) and NIFTY 50 (data.index_series).
     Dropped, each counted in scanned["dropped"]: fewer than 120 daily bars, price < ₹50, 20-day median
     traded value (close x volume) < ₹10 crore (intraday: ₹25 crore), last bar more than 3 sessions
     before the last completed session. Intraday live: if more than 80 liquid names, a daily pre-rank
     (trend, ATR %, relative volume, today's gap when known) keeps 80; then 5-minute bars (100 calendar
     days, about 65 sessions). Next-session plans fetch 5-minute bars only for their top candidates.
  3. Regime: NIFTY 50 close vs EMA20/50/200: "up" (close > EMA20 > EMA50 and close > EMA200), "down"
     (close below EMA50 and EMA200), else "sideways". A down regime multiplies pre-scores by 0.85 and
     adds a warning; nothing is hidden. Unknown when the index cannot be loaded (noted).
  4. Setups: per stock the setups in score order; the first one whose plan sizes to >= 1 share is the
     candidate. Plan: entry from the setup; target = entry x (1 + pct/100) rounded DOWN to the tick; stop
     from the setup, clamped again to [0.5 x ATR, min(3 x ATR, 10%)] (swing) or [0.3%, 2%] (intraday),
     with one tick of slack for a stop the setup already rounded down. Every price is on the stock's NSE
     tick for the month (market.tick_reference(month_end_close)). Size on the prices the orders use:
     costs.order_prices -> buy LIMIT (entry + 0.1%) and the stop's limit (stop - 0.25%), then
     costs.size_position(capital, buy_limit, stop_limit, target, "CNC" | "MIS", risk_amount=, risk_pct=):
     qty 0, a target within two ticks of the entry or not above the buy limit, or a target whose profit
     after charges is not positive -> skipped with the reason (counted in scanned["skipped_by_size"] and
     listed in scanned["skip_reasons"]). A target % that cannot beat the round-trip charges even with all
     the capital in one trade is a PickError; under twice the charges it is warned about.
     pre_score = setup score x regime (0.85 when down) x reach (target % vs ATR % x sqrt(sessions):
     1.0 when the stock's typical range covers it, 0.85 when up to 1.5x it, 0.7 beyond) x room (0.9 when
     the chart's resistance target sits below the user's target).
  5. Simulation for the top SIM_TOP (30) by pre_score (ties by symbol): first_passage (3,000 paths;
     swing block bootstrap over the horizon, intraday same-slot to the session's flat-by), analogs over
     the stock's own history of the same setup (swing/live intraday: setups.history; next-session: the
     same plan on daily bars, one session), p_fill for stop entries.
     p_hit = (1 - w) x simulated + w x historical, w = min(n / 30, 0.5); same blend for stop-first,
     neither and ev_r. Duration: simulate.duration_summary (blended with the analog median; unlikely
     when p_hit < 0.2, then a 3x longer simulation).
  6. Eligibility and ranking (DESIGN §5): a candidate is ELIGIBLE for the best pick only if
     ev_r_net > 0 (average outcome AFTER charges), reward:risk >= min_rr (default MIN_RR = 1.0) and
     p_hit x p_fill >= MIN_P_HIT (0.10; p_fill = 1 for market entries). Eligible candidates
     rank by rank_score = p_hit x (0.75 + 0.25 x p_fill) (p_fill = 1 for market entries), then ev_r_net,
     then setup score, then liquidity, then symbol; the rest follow, closest first by ev_r_net. Same data ->
     same seeds -> same order. Every Pick says "eligible" and "ineligible_reason".
  7. Best = the top eligible candidate; with none eligible best = None, the alternatives are the
     closest candidates by ev_r_net and no_pick_reason says why and what would work (the realistic % for
     the period, a larger or smaller target, a longer period) with the closest one's numbers. Realism:
     if the leading p_hit < 0.25 the result warns "Your X% in <period> is a stretch: the best candidate
     has a P% chance. About Y% is realistic."
  8. Corporate events (results, board meetings, ex-dates) inside the holding period become warnings for
     the final picks (data.corporate_events; skipped offline with fixtures).

Smart Money Concepts (DESIGN §10.7; nsetrader.smc, spec docs/research/smc-spec.md)
  Every simulated candidate gets an "smc" block (smc.pick_block): the SMC structure of its daily bars at the
  plan bar (swing), or of the daily bars before the session plus the 15-minute bars built from its 5-minute
  bars (intraday): bias bullish / bearish / neutral, aligned, the last structure break, the nearest bullish
  order block / FVG and buy-side / sell-side liquidity, premium / discount, a summary ending with the evidence
  note. It is descriptive: it never changes a probability, a score or the ranking (SMC showed no edge on NSE
  history, 21,499 stock-days). The SMC setups (swing smc_choch_ob, smc_sweep_reversal, smc_fvg_fill; intraday the
  same rules on 15-minute bars, *_15m) are ordinary setups with the same simulation, analogs and gates.
  pick(..., smc_filter=True) (CLI --smc-filter) is a PREFERENCE: a candidate whose SMC bias is not bullish is
  not eligible for the best pick (its ineligible_reason says so) but is still listed; the result warns that the
  filter is not an edge.

Risk in rupees (DESIGN §1): the stop comes from the chart and is never moved to fit the budget; the
quantity changes. A budget above 10% of capital is allowed and warned about once in result["warnings"].

Exit plan (§6.1 exit_plan) per pick: target / stop / time exit (swing: the last session of the period,
sell at market by market.flat_by(that date); intraday: everything out by market.flat_by(session date),
15:05 from 2026-08-03 to 2026-12-04, 15:15 otherwise) / a breakeven-then-trail rule (+1R, or halfway to
the target when the target is closer than 1.2R) / numbered steps in plain English with rupee amounts
and IST dates. One exit order per position (docs/research/brokers-india.md): intraday one SL sell
(trigger = stop, limit 0.25% lower) placed after the fill and MODIFIED into the target LIMIT or a
flattening limit; swing one GTT OCO holding the stop leg and the target leg. Buys are LIMIT / SL
orders whose limit is the buy limit the size was worked out on.

Progress: progress(stage, done, total, message) with stage in "Universe", "Prices", "Setups",
"Simulation", "Ranking" (the UI's five stages). A failing callback never stops the pick.

Speed (DESIGN §5: NIFTY 200 swing about 90 s cold, 15 s warm): data dominates (about 1.5 s per
Moneycontrol request through the proxy; WORKERS = 10 threads); setups, simulation and analogs take a few
seconds. Measured numbers are in tests/test_picker.py's docstring.

Never investment advice: every result carries nsetrader.DISCLAIMER; probabilities are simulations from
the stock's own past prices, not promises.
"""

import datetime
import functools
import json
import math
import os
import re
import threading
import time as _time
from datetime import date, time, timedelta

from nsetrader import DISCLAIMER, costs, data, market, setups, simulate, symbols
from nsetrader import indicators as ind
from nsetrader import smc

__all__ = ["pick", "format_text", "plan_json", "write_plan", "parse_period", "parse_money", "parse_risk",
           "parse_pct", "PickError", "STAGES", "SIM_TOP", "MIN_P_HIT", "MIN_RR", "STRETCH_P"]

STAGES = ("Universe", "Prices", "Setups", "Simulation", "Ranking")

DAILY_LOOKBACK_DAYS = 730
INTRADAY_LOOKBACK_DAYS = 100        # about 65 sessions of 5-minute bars (simulation pool 60)
MIN_DAILY_BARS = 120
MIN_PRICE = 50.0
SWING_MIN_LIQ_CR = 10.0
INTRADAY_MIN_LIQ_CR = 25.0
INTRADAY_MAX_NAMES = 80
STALE_SESSIONS = 3
SIM_TOP = 30
NEXT_FETCH_TOP = 40                 # next-session plans: 5-minute bars for this many candidates
N_PATHS = 3000
MIN_P_HIT = 0.10
MIN_RR = 1.0                        # default minimum reward:risk for the best pick (pick(min_rr=), --min-rr)
STRETCH_P = 0.25
UNLIKELY_P = simulate.UNLIKELY_P
HISTORY_N = 30.0
HISTORY_MAX_W = 0.5
LIVE_BARS = 3                       # intraday live: the last completed bar and the 2 before it
WORKERS = 10
MAX_SESSIONS = 126
DOWN_REGIME_FACTOR = 0.85
EVENTS_TIMEOUT_S = 15
PERIODS = {"2d": 2, "1w": 5, "2w": 10, "1m": 21, "3m": 63}
PERIOD_WORDS = {"2d": "2 days", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months"}
CRORE = 1e7
NOTE = "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."
PROVIDER_NAMES = {"moneycontrol": "Moneycontrol", "yahoo": "Yahoo", "nse-bhavcopy": "the NSE bhavcopy",
                  "fixture": "offline fixtures", "nse": "NSE"}
CHARGES_MARK = "charges"            # skip reasons about charges contain this word

_NOW_LOCK = threading.RLock()


class PickError(ValueError):
    """Bad input (capital, %, period, risk, symbols): the message says what to fix."""


# ------------------------------------------------------------------ input parsing

def parse_period(period):
    """'intraday' -> ("intraday", 1, "Intraday"); '1w' -> ("swing", 5, "1 week (5 sessions)"); 'Nd' -> N."""
    p = str(period or "").strip().lower().replace(" ", "")
    if p in ("intraday", "intra", "day", "today", "id", "mis"):
        return "intraday", 1, "Intraday"
    if p in PERIODS:
        n = PERIODS[p]
        return "swing", n, "%s (%d sessions)" % (PERIOD_WORDS[p], n)
    m = re.match(r"^(\d+)(d|s|w|m|sessions?|days?|weeks?|months?)?$", p)
    if not m:
        raise PickError("period must be intraday, 2d, 1w, 2w, 1m, 3m or a number of sessions like 7d, not %r"
                        % period)
    k = int(m.group(1))
    unit = (m.group(2) or "d")[0]
    n = k * {"d": 1, "s": 1, "w": 5, "m": 21}[unit]
    if not 1 <= n <= MAX_SESSIONS:
        raise PickError("a swing period must be 1 to %d sessions (got %d)" % (MAX_SESSIONS, n))
    if unit in ("d", "s"):
        label = "%d session%s" % (n, "" if n == 1 else "s")
    else:
        word = {"w": "week", "m": "month"}[unit]
        label = "%d %s%s (%d sessions)" % (k, word, "" if k == 1 else "s", n)
    return "swing", n, label


_MULT = (("crore", 1e7), ("cr", 1e7), ("lakhs", 1e5), ("lakh", 1e5), ("lac", 1e5), ("l", 1e5),
         ("k", 1e3), ("thousand", 1e3))


def parse_money(text):
    """'30000', '30k', '30K', 'Rs 30,000', 'Rs. 30,000', '₹30,000', 'INR 5,00,000', '5L', '1.5 lakh',
    '2cr' -> float rupees."""
    if isinstance(text, (int, float)):
        v = float(text)
    else:
        s = str(text or "").strip().lower()
        s = s.replace("₹", "").replace(",", "").replace("_", "").strip()
        s = re.sub(r"^(rs\.?|inr|rupees?)\s*", "", s).strip()
        s = re.sub(r"\s*(rupees?|rs\.?|inr)$", "", s).strip()
        mult = 1.0
        for word, m in _MULT:
            if s.endswith(word) and re.match(r"^[0-9.]+\s*%s$" % word, s):
                s = s[: -len(word)].strip()
                mult = m
                break
        try:
            v = float(s) * mult
        except ValueError:
            raise PickError("not an amount in rupees: %r (try 30000, 30k, Rs 30,000 or 5L)" % text)
    if not math.isfinite(v):
        raise PickError("not an amount in rupees: %r" % text)
    return v


def parse_pct(text):
    """'3', '3%', '1.5 %' -> float."""
    if isinstance(text, (int, float)):
        v = float(text)
    else:
        s = str(text or "").strip().replace("%", "").strip()
        try:
            v = float(s)
        except ValueError:
            raise PickError("not a percentage: %r" % text)
    if not math.isfinite(v):
        raise PickError("not a percentage: %r" % text)
    return v


def parse_risk(text):
    """'30000' / '30k' / 'Rs 30,000' / '₹30,000' -> (30000.0, None); '1%' -> (None, 1.0)."""
    if text is None or (isinstance(text, str) and not text.strip()):
        return None, None
    if isinstance(text, str) and "%" in text:
        return None, parse_pct(text)
    return parse_money(text), None


def _validate_rr(min_rr):
    try:
        v = float(MIN_RR if min_rr is None else min_rr)
    except (TypeError, ValueError):
        raise PickError("the minimum reward:risk must be a number like 1 or 1.5, not %r" % (min_rr,))
    if not (math.isfinite(v) and 0 <= v <= 10):
        raise PickError("the minimum reward:risk must be between 0 and 10 (got %s)" % v)
    return v


def _check_charges(capital, pct, product, warnings):
    """A target that cannot beat the round-trip charges even with all the capital in one trade is a sure
    loss whatever the stock: refuse it. A target under twice the charges is warned about."""
    try:
        be = costs.breakeven_pct(capital, product)
    except ValueError:
        return
    word = "intraday (MIS)" if product == "MIS" else "delivery (CNC)"
    if pct < be:
        raise PickError("a %s%% target does not cover the round-trip charges: %s charges on a %s trade take "
                        "about %s%% of the price, so the target must be at least %s%% (more on a smaller trade)"
                        % (_pct_txt(pct), word, _inr0(capital), _pct_txt(be), _pct_txt(be)))
    if pct < 2 * be:
        warnings.append("Your %s%% target is small next to the round-trip charges: %s charges take about %s%% of "
                        "the price on a %s trade (more on a smaller one), so they eat a large part of the gain."
                        % (_pct_txt(pct), word, _pct_txt(be), _inr0(capital)))


def _validate(capital, target_pct, risk_amount, risk_pct):
    try:
        capital = float(capital)
        target_pct = float(target_pct)
    except (TypeError, ValueError):
        raise PickError("capital and target % must be numbers")
    if not (math.isfinite(capital) and capital > 0):
        raise PickError("capital must be more than ₹0")
    if not (math.isfinite(target_pct) and 0 < target_pct <= 50):
        raise PickError("the target %% must be more than 0 and at most 50 (got %s)" % target_pct)
    if risk_amount is not None:
        risk_amount = float(risk_amount)
        if not (math.isfinite(risk_amount) and 0 < risk_amount <= capital):
            raise PickError("the risk amount must be more than ₹0 and at most your capital (%s)"
                            % market.format_inr(capital, 0))
    if risk_pct is not None:
        risk_pct = float(risk_pct)
        if not (math.isfinite(risk_pct) and 0 < risk_pct <= 100):
            raise PickError("the risk %% must be more than 0 and at most 100 (got %s)" % risk_pct)
    return capital, target_pct, risk_amount, risk_pct


# ------------------------------------------------------------------ small helpers

def _inr(x):
    return market.format_inr(x)


def _inr0(x):
    return market.format_inr(x, 0)


def _num(x, d=2):
    return market.format_indian(x, d)


def _pct_txt(x):
    s = "%.2f" % float(x)
    s = s.rstrip("0").rstrip(".")
    return s


def _rr_txt(x):
    """1.0 -> '1.0', 1.5 -> '1.5', 1.25 -> '1.25' (a reward:risk setting)."""
    s = "%.2f" % float(x)
    return s[:-1] if s.endswith("0") else s


def _fmt_r(x):
    """EV in R with a sign-aware precision: -0.004 -> '-0.004', 0.213 -> '0.21'."""
    x = float(x)
    return ("%.2f" % x) if abs(x) >= 0.01 or x == 0 else ("%.3f" % x)


def _day(d):
    d = market._as_date(d)
    return "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))


def _day_year(d):
    d = market._as_date(d)
    return "%s %d %s %d" % (d.strftime("%a"), d.day, d.strftime("%b"), d.year)


def _hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def _iso(dt):
    return market.as_ist(dt).replace(microsecond=0).isoformat()


def _r2(x):
    return None if x is None else round(float(x), 2)


def _r4(x):
    return None if x is None else round(float(x), 4)


def _last_complete(s):
    if s is None or not len(s):
        return -1
    return len(s) - 1 if s.last_bar_complete else len(s) - 2


def _median(vals):
    v = sorted(vals)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2.0


def _liquidity_cr(s, i, n=20):
    lo = max(0, i - n + 1)
    vals = [s.c[k] * (s.v[k] or 0) for k in range(lo, i + 1)]
    med = _median(vals)
    return 0.0 if med is None else med / CRORE


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _tick_up_above(price):
    """The first valid price strictly above `price`."""
    base = market.round_to_tick(price, "down")
    nxt = market.round_to_tick(base + market.tick_size(base), "up")
    if nxt <= price:
        nxt = market.round_to_tick(nxt + market.tick_size(nxt), "up")
    return nxt


class _Progress:
    def __init__(self, fn):
        self.fn = fn

    def __call__(self, stage, done=0, total=0, message=""):
        if self.fn is None:
            return
        try:
            self.fn(stage, int(done or 0), int(total or 0), message or "")
        except Exception:
            pass


def _fixture_only():
    return bool(os.environ.get("NSETRADER_FIXTURES")) and not (os.environ.get("NSETRADER_PROVIDERS") or "").strip()


# ------------------------------------------------------------------ regime

def _regime(index):
    out = {"index": "NIFTY 50", "trend": "unknown", "close": None, "above_ema20": None, "above_ema50": None,
           "above_ema200": None, "note": "NIFTY 50 data was not available, so the market regime is unknown.",
           "ema20": None, "ema50": None, "ema200": None, "as_of": None}
    if index is None or not len(index):
        return out
    i = _last_complete(index)
    if i < 0:
        return out
    c = index.c[: i + 1]
    e20, e50, e200 = ind.ema(c, 20)[i], ind.ema(c, 50)[i], ind.ema(c, 200)[i]
    close = c[i]
    if e20 is None or e50 is None:
        out.update(close=_r2(close), as_of=index.date(i).isoformat(),
                   note="NIFTY 50 has too little history for its EMAs; regime unknown.")
        return out
    a20, a50 = close > e20, close > e50
    a200 = None if e200 is None else close > e200
    if a20 and e20 > e50 and (a200 is None or a200):
        trend = "up"
        note = "NIFTY 50 is above its 20, 50 and 200-day EMAs with the 20 above the 50: the market backs long setups."
    elif not a50 and (a200 is None or not a200):
        trend = "down"
        note = ("NIFTY 50 is below its 50 and 200-day EMAs: long setups fail more often in a falling market, "
                "so setup scores were lowered by 15%.")
    else:
        trend = "sideways"
        note = "NIFTY 50 is mixed against its EMAs: expect more false breakouts than usual."
    out.update(trend=trend, close=_r2(close), above_ema20=a20, above_ema50=a50, above_ema200=a200, note=note,
               ema20=_r2(e20), ema50=_r2(e50), ema200=_r2(e200), as_of=index.date(i).isoformat())
    return out


# ------------------------------------------------------------------ data notes

def _data_block(used, failed, index, n_requested):
    providers = sorted({s.provider for s in used if s is not None})
    notes = []
    all_notes = [n for s in used if s is not None for n in (s.notes or [])]
    if index is not None:
        all_notes += list(index.notes or [])
    if "fixture" in providers:
        notes.append("Offline fixtures ($NSETRADER_FIXTURES): real Moneycontrol bars captured earlier, not live data")
    health = {}
    try:
        health = data.provider_health()
    except Exception:
        health = {}
    yahoo_429 = any(n.startswith("yahoo:") and ("429" in n or "rate limited" in n) for n in all_notes) or \
        health.get("yahoo") == "rate_limited"
    if yahoo_429 and "fixture" not in providers:
        others = [PROVIDER_NAMES.get(p, p) for p in providers if p != "yahoo"] or ["the fallback providers"]
        notes.append("Yahoo answered HTTP 429 (rate-limited from this network); used %s" % ", ".join(others))
    # notes about sessions after the series' last bar come from a fixture captured later: not relevant now
    bhav = []
    for s in list(used) + ([index] if index is not None else []):
        if s is None or not len(s):
            continue
        last_d = s.date(len(s) - 1).isoformat()
        for n in s.notes or []:
            m = re.search(r"\d{4}-\d{2}-\d{2}", n)
            if "added from NSE bhavcopy" in n and m and m.group(0) <= last_d:
                bhav.append(n)
    if bhav:
        days = sorted({m.group(0) for n in bhav for m in [re.search(r"\d{4}-\d{2}-\d{2}", n)] if m})
        notes.append("%d series had the latest session%s (%s) filled from the NSE bhavcopy because Moneycontrol "
                     "had not published %s yet" % (len(bhav), "s" if len(days) > 1 else "", ", ".join(days),
                                                   "them" if len(days) > 1 else "it"))
    if failed:
        names = [k for k, _e in failed]
        notes.append("%d of %d symbols had no data: %s%s" % (len(names), n_requested, ", ".join(names[:5]),
                                                              " ..." if len(names) > 5 else ""))
    if index is None:
        notes.append("NIFTY 50 could not be loaded: no market regime and no relative strength in the scores")
    as_of = None
    best_end = None
    for s in used:
        if s is None or not len(s):
            continue
        i = _last_complete(s)
        if i < 0:
            continue
        e = s.bar_end(i)
        if best_end is None or e > best_end:
            best_end = e
    if best_end is not None:
        as_of = market.to_ist(best_end).isoformat()
    return {"providers_used": providers, "delayed": True, "as_of": as_of, "notes": notes}


# ------------------------------------------------------------------ plans and sizing

def _target_for(entry, pct):
    return market.round_to_tick(entry * (1.0 + pct / 100.0), "down")


def _clamp_stop(entry, stop, atr, mode):
    """(stop, clamp) with the §5 distance limits: swing [0.5 ATR, min(3 ATR, 10%)], intraday [0.3%, 2%].
    The stop always rounds DOWN to the tick (DESIGN §3), so a stop already clamped (and rounded down) by
    the setup may sit up to one tick beyond the maximum; that is accepted, not re-clamped."""
    if mode == "swing":
        if not atr:
            return stop, None
        lo, hi = 0.5 * atr, min(3.0 * atr, 0.10 * entry)
    else:
        lo, hi = 0.003 * entry, 0.02 * entry
    dist = entry - stop
    if dist < lo - 1e-9:
        return market.round_to_tick(entry - lo, "down"), "min"
    if dist > hi + market.tick_size(stop) + 1e-9:
        return market.round_to_tick(entry - hi, "down"), "max"
    return stop, None


def _size(capital, entry, stop, target, product, risk_amount, risk_pct):
    return costs.size_position(capital, entry, stop, target, product, risk_amount=risk_amount, risk_pct=risk_pct)


def _plan_setup(st, ctx, s_daily):
    """A Setup -> (plan dict | None, skip reason | None).

    The size is worked out on the prices the orders really use (costs.order_prices, as trader-budget
    does): the buy LIMIT (entry + 0.1%, or the limit itself for a dip buy) and the stop's limit (0.25%
    under the stop). So the loss at the stop including both legs' charges stays within the budget at
    the worst price the plan allows, and the pick's quantity is the one trader-budget writes before its
    own config caps."""
    entry = float(st.entry)
    stop = float(st.stop)
    if not (entry > 0 and 0 < stop < entry):
        return None, "the setup's stop is not below its entry"
    atr = (st.meta or {}).get("atr")
    stop, clamp = _clamp_stop(entry, stop, atr, "swing" if ctx["mode"] == "swing" else "intraday")
    if not 0 < stop < entry:
        return None, "the stop is not below the entry"
    clamp_src = "picker" if clamp else None
    if clamp is None and (st.meta or {}).get("stop_clamp"):
        clamp, clamp_src = st.meta["stop_clamp"], "setup"
    pct = ctx["pct"]
    target = _target_for(entry, pct)
    if target <= entry:
        return None, "a %s%% target rounds to the entry price at the NSE tick" % _pct_txt(pct)
    tick = market.tick_size(entry)
    if target - entry < 2 * tick - 1e-9:
        return None, ("a %s%% target is less than two ticks (%s each) above the entry %s"
                      % (_pct_txt(pct), _inr(tick), _inr(entry)))
    orders = costs.order_prices(entry, stop, st.entry_type)
    if target <= orders["buy_limit"]:
        return None, ("a %s%% target %s is not above the buy limit %s (the entry plus the 0.1%% the order allows), "
                      "so the entry buffer and the %s eat the move" % (_pct_txt(pct), _inr(target),
                                                                     _inr(orders["buy_limit"]), CHARGES_MARK))
    try:
        pos = _size(ctx["capital"], orders["buy_limit"], orders["stop_limit"], target, ctx["product"],
                    ctx["risk_amount"], ctx["risk_pct"])
    except ValueError as e:
        return None, str(e)
    if not pos["qty"]:
        return None, pos["skip_reason"]
    if pos["profit_at_target_net"] is None or pos["profit_at_target_net"] <= 0:
        return None, ("at the %s%% target %s the round-trip %s (%s) are larger than the gain, so hitting the "
                      "target would lose about %s" % (_pct_txt(pct), _inr(target), CHARGES_MARK,
                                                      _inr(pos["charges"]["at_target"]["total"]),
                                                      _inr0(-(pos["profit_at_target_net"] or 0))))
    pos["buy_limit"] = orders["buy_limit"]
    pos["stop_limit"] = orders["stop_limit"]
    pos["sized_on"] = ("the buy limit %s and the stop's limit %s (the worst prices the orders allow)"
                       % (_inr(orders["buy_limit"]), _inr(orders["stop_limit"])))
    return {"setup": st, "entry": entry, "stop": stop, "target": target, "stop_clamp": clamp,
            "stop_clamp_source": clamp_src, "position": pos, "orders": orders, "tick_size": tick}, None


def _pre_score(plan, ctx, atr_pct, liq):
    st = plan["setup"]
    score = float(st.score)
    factors = {}
    if ctx["regime"]["trend"] == "down":
        score *= DOWN_REGIME_FACTOR
        factors["regime"] = DOWN_REGIME_FACTOR
    # can the stock's own range plausibly cover the target within the horizon?
    if ctx["mode"] == "swing":
        reach = (atr_pct or 0) * math.sqrt(ctx["sessions"])
    else:
        reach = (atr_pct or 0) * math.sqrt(max(ctx["minutes_left"], 5) / 375.0)
    if reach > 0:
        ratio = ctx["pct"] / reach
        f = 1.0 if ratio <= 1.0 else (0.85 if ratio <= 1.5 else 0.7)
    else:
        ratio, f = None, 0.7
    score *= f
    factors["reach"] = f
    ta = st.ta_target
    if ta is not None and ta < plan["target"]:
        score *= 0.9
        factors["room"] = 0.9
    plan["reach_pct"] = round(reach, 2) if reach else None
    plan["reach_ratio"] = round(ratio, 2) if ratio is not None else None
    plan["pre_score"] = round(score, 2)
    plan["pre_factors"] = factors
    plan["liquidity_cr"] = round(liq, 1)
    plan["atr_pct"] = _r2(atr_pct)
    return score


# ------------------------------------------------------------------ simulation

def _blend(sim_v, hist_v, w):
    if hist_v is None or not w:
        return sim_v
    return (1.0 - w) * sim_v + w * hist_v


def _simulate(c, ctx):
    """Fill c with sim, analog, probability, duration, realistic %, ev_r. Raises on unusable data."""
    st = c["setup"]
    entry, stop, target = c["entry"], c["stop"], c["target"]
    pct = ctx["pct"]
    mode = ctx["mode"]
    index = ctx["index"]
    if mode == "swing":
        s = c["daily"]
        sim = simulate.first_passage(s, entry, stop, target, ctx["sessions"], n=N_PATHS, start=ctx["start"])
        hist_series = s
        hist = functools.partial(setups.history, index=index)
        an = simulate.analogs(s, st.id, pct, ctx["sessions"], history=hist)
        pf = simulate.p_fill(s, entry) if st.entry_type == "stop" else None
        dur_series, dur_analog, dur_start = s, an, ctx["start"]
    elif ctx["live"]:
        m5, daily = c["m5"], c["daily"]
        sim = simulate.first_passage(m5, entry, stop, target, None, n=N_PATHS, slot_aware=True)
        hist = functools.partial(setups.history, index=index, daily=daily)
        an = simulate.analogs(m5, st.id, pct, None, history=hist)
        pf = None
        if st.entry_type == "stop":
            # the buy-stop is only good until the setup's own valid_until (15 minutes after the signal bar)
            until = market.as_ist(datetime.datetime.fromisoformat(st.valid_until)).strftime("%H:%M")
            pf = simulate.p_fill(m5, entry, slot_aware=True, until=until)
        hist_series = m5
        dur_series, dur_analog, dur_start = m5, an, None
    else:
        m5, daily = c["m5"], c["daily"]
        start = datetime.datetime.combine(ctx["session_date"], market.ENTRY_START, market.IST)
        sim = simulate.first_passage(m5, entry, stop, target, None, n=N_PATHS, slot_aware=True, start=start)
        i_plan = c["plan_bar"]
        hist = functools.partial(setups.history, index=index, end=i_plan)      # plans made before bar i_plan
        an = simulate.analogs(daily, st.id, pct, 1, history=hist)
        pf = simulate.p_fill(m5, entry, slot_aware=True, start=start) if st.entry_type == "stop" else None
        hist_series = daily
        dur_series, dur_analog, dur_start = m5, None, None
    n_h = int(an.get("n") or 0)
    w = min(n_h / HISTORY_N, HISTORY_MAX_W) if n_h else 0.0
    h_t = an["target_first"] / n_h if n_h else None
    h_s = an["stop_first"] / n_h if n_h else None
    h_n = an["neither"] / n_h if n_h else None
    p_t = _blend(sim["p_target"], h_t, w)
    p_s = _blend(sim["p_stop"], h_s, w)
    p_n = max(0.0, 1.0 - p_t - p_s)
    ev = _blend(sim["ev_r"], an.get("ev_r"), w if an.get("ev_r") is not None else 0.0)
    dur = simulate.duration_summary(sim, p_hit=p_t, analog=dur_analog, series=dur_series, start=dur_start)
    method = sim["method"]
    if n_h:
        unit = {"swing": "past setups", "live": "past signals on 5-minute bars",
                "next": "past next-session plans on daily bars"}["swing" if mode == "swing" else
                                                                   ("live" if ctx["live"] else "next")]
        method += ", blended with %d %s (history weight %d%%)" % (n_h, unit, round(w * 100))
    else:
        method += "; no past %s of this setup on %s to blend with" % (
            "signals" if mode != "swing" else "setups", c["symbol"])
    c["sim"] = sim
    c["analog"] = an
    c["history_series"] = hist_series
    c["p_hit"] = p_t
    if pf is not None:
        method += ("; the odds assume the buy-stop has filled: it fills on about %d%% of simulated paths"
                   % round(pf * 100))
    c["probability"] = {
        "target_first": round(p_t, 4), "stop_first": round(p_s, 4), "neither": round(p_n, 4),
        "p_fill": None if pf is None else round(pf, 4),
        "conditional_on_fill": pf is not None,
        "target_first_overall": round(p_t * (1.0 if pf is None else pf), 4),
        "method": method,
        "history": {"n": n_h, "target_first": an["target_first"], "stop_first": an["stop_first"],
                    "neither": an["neither"], "hit_rate": an["hit_rate"]},
        "simulated": {"target_first": sim["p_target"], "stop_first": sim["p_stop"], "neither": sim["p_neither"],
                      "n": sim["n"], "seed": sim["seed"], "start": sim["start"], "end": sim["end"]},
        "history_weight": round(w, 3),
    }
    c["duration"] = dur
    c["ev_r"] = ev
    c["realistic"] = simulate.realistic_target_pct(sim)
    pos = c["position"]
    risk_rs = pos["max_loss"] or 0.0
    avg_ch = ((pos["charges"]["at_target"]["total"] or 0.0) + (pos["charges"]["at_stop"]["total"] or 0.0)) / 2.0
    c["ev_r_net"] = ev - (avg_ch / risk_rs if risk_rs else 0.0)


def _rank_score(c):
    """The primary ranking number: p_hit x (0.75 + 0.25 x p_fill) (p_fill = 1 for market entries)."""
    pf = c["probability"].get("p_fill")
    fill = 1.0 if pf is None else (0.75 + 0.25 * pf)
    return c["p_hit"] * fill


def _rr(c):
    return (c["target"] - c["entry"]) / (c["entry"] - c["stop"])


def _eligibility(c, min_rr, smc_filter=False):
    """(eligible, reason): the best pick needs a positive average outcome AFTER charges (ev_r_net > 0),
    reward:risk of at least min_rr and at least MIN_P_HIT odds of the target first counting the fill
    (p_hit x p_fill for a buy-stop, whose simulated paths start filled). After charges, because a trade
    that only pays before brokerage, STT and stamp duty loses money on average for the user.
    smc_filter=True adds: its SMC bias (c["smc"]["bias"]) is bullish (a preference, not an edge)."""
    why = []
    if smc_filter:
        sb = c.get("smc") or {}
        bias = sb.get("bias") or "neutral"
        if bias != "bullish":
            tfs = sb.get("timeframes") or []
            where = ("SMC structure (daily and 15-minute)" if len(tfs) > 1 else
                     ("daily SMC structure" if tfs == ["1d"] else "SMC structure"))
            if sb.get("available") is False:
                why.append("the SMC filter is on and its SMC structure is not available")
            else:
                why.append("the SMC filter is on and its %s is %s, not bullish (a preference, not an edge)"
                           % (where, bias))
    rr = _rr(c)
    if rr < min_rr - 1e-9:
        why.append("reward:risk %.2f is below the %s minimum" % (rr, _rr_txt(min_rr)))
    if c["ev_r_net"] <= 0:
        why.append("the average simulated outcome after charges is %s R (%s R before charges), not positive"
                   % (_fmt_r(c["ev_r_net"]), _fmt_r(c["ev_r"])))
    pf = (c.get("probability") or {}).get("p_fill")
    p_all = c["p_hit"] * (1.0 if pf is None else pf)
    if p_all < MIN_P_HIT:
        if pf is None:
            why.append("the chance of the target first is under %d%% (%.1f%%)" % (round(MIN_P_HIT * 100),
                                                                                p_all * 100))
        else:
            why.append("the chance of the target first counting the fill is under %d%% (%.1f%%: %d%% if filled "
                       "x %d%% fill)" % (round(MIN_P_HIT * 100), p_all * 100, round(c["p_hit"] * 100),
                                          round(pf * 100)))
    if not why:
        return True, None
    txt = "; ".join(why)
    return False, "Not eligible for the best pick: " + txt + "."


SMC_FILTER_NOTE = ("SMC filter on: only a candidate whose SMC structure is bullish can be the best pick; the others "
                   "are still listed. This is a preference, not an edge: on NSE history SMC structure did not improve "
                   "the odds of a rise (docs/research/smc-spec.md).")


def _smc_block(c, ctx):
    """The Pick "smc" block (smc.pick_block): swing = the daily structure at the plan bar; intraday = the daily
    bars before the session plus the 15-minute bars built from the candidate's 5-minute bars (completed bars
    only). Fails soft: on any error the block says it is not available and the bias is neutral."""
    try:
        d = c["daily"]
        i = c["i"] if ctx["mode"] == "swing" else _plan_bar(d, ctx["session_date"])
        ds = None
        if i is not None and i >= 0:
            r = smc.analyze_series(d.upto(i), "1d")
            ds = r["state"] if r.get("available") else None
        ms = None
        m5 = c.get("m5")
        if ctx["mode"] == "intraday" and m5 is not None and len(m5):
            r = smc.analyze_series(data.resample(m5, "15m", market.now_ist()), "15m")
            ms = r["state"] if r.get("available") else None
        return smc.pick_block(ds, ms)
    except Exception as e:                      # descriptive context must never stop a pick
        blk = smc.pick_block(None)
        blk["reason"] = str(e)[:200]
        return blk


def _smc_no_pick_reason(cands, min_rr):
    """With the SMC filter on: when some candidates pass every other test and only their SMC bias keeps them
    out, one sentence that says so (None otherwise, and the usual reason stands)."""
    blocked = [c for c in cands if _eligibility(c, min_rr)[0]]
    if not blocked:
        return None
    lead = sorted(blocked, key=_eligible_key)[0]
    n = len(blocked)
    pf = (lead.get("probability") or {}).get("p_fill")
    chance = "a %d%% chance%s" % (round(lead["p_hit"] * 100), " if its entry fills" if pf is not None else "")
    return ("No stock clears the bar with the SMC filter on: %d candidate%s pass%s the odds, reward:risk and "
            "after-charges tests, but %s SMC structure is not bullish (the leading one, %s, has %s and a %s SMC "
            "bias); the filter is a preference, not an edge, so turning it off makes %s the best pick."
            % (n, "" if n == 1 else "s", "es" if n == 1 else "", "its" if n == 1 else "their", lead["symbol"], chance,
               (lead.get("smc") or {}).get("bias") or "neutral", lead["symbol"]))


def _eligible_key(c):
    """Eligible candidates: p_hit x fill factor, then ev_r_net, then setup score, then liquidity, then symbol."""
    return (-round(c["rank_score"], 9), -round(c["ev_r_net"], 9), -float(c["setup"].score),
            -float(c.get("liquidity_cr") or 0.0), c["symbol"])


def _closest_key(c):
    """Candidates that are not eligible: closest first, by ev_r_net, then the ranking number, then symbol."""
    return (-round(c["ev_r_net"], 9), -round(c["rank_score"], 9), c["symbol"])


# ------------------------------------------------------------------ the result

def _entry_block(c, ctx):
    st = c["setup"]
    e = c["entry"]
    lim = c["orders"]["buy_limit"]
    qty = c["position"]["qty"]
    mode = ctx["mode"]
    if mode == "swing":
        valid = str(st.valid_until)[:10]
        if st.entry_type == "market":
            instr = ("Buy at the open on %s with a LIMIT buy at %s (the planned price about %s, the last close "
                     "rounded up, plus 0.1%%); if it opens above %s, do not chase: skip it"
                     % (_day(ctx["start"]), _inr(lim), _inr(e), _inr(lim)))
        elif st.entry_type == "limit":
            instr = "Buy on a dip to %s (LIMIT buy, CNC), valid until %s" % (_inr(e), _day(valid))
        else:
            instr = ("Buy above %s (SL buy, CNC: trigger %s, limit %s), valid until %s"
                     % (_inr(e), _inr(e), _inr(lim), _day(valid)))
    elif ctx["live"]:
        vdt = market.as_ist(datetime.datetime.fromisoformat(st.valid_until))
        valid = _iso(vdt)
        if st.entry_type == "market":
            instr = ("Buy now with a LIMIT buy at %s (MIS; price about %s, do not chase above the limit); the "
                     "idea expires at %s IST; flat by %s" % (_inr(lim), _inr(e), _hm(vdt), ctx["flat_by"]))
        else:
            instr = ("Buy above %s (SL buy, MIS: trigger %s, limit %s) before %s IST; flat by %s"
                     % (_inr(e), _inr(e), _inr(lim), _hm(vdt), ctx["flat_by"]))
    else:
        vdt = datetime.datetime.combine(ctx["session_date"], market.ENTRY_END, market.IST)
        valid = _iso(vdt)
        instr = ("Buy above the higher of the 09:15-09:30 opening-range high and %s (SL buy, MIS: limit 0.1%% "
                 "above the trigger, %s for %s), after 09:30 on %s; entries until 14:30; flat by %s"
                 % (_inr(e), _inr(lim), _inr(e), _day(ctx["session_date"]), ctx["flat_by"]))
    return {"type": st.entry_type, "price": e, "zone": None, "valid_until": valid, "instruction": instr,
            "trigger": (st.meta or {}).get("trigger"), "qty": qty, "limit": lim}


def _breakeven(entry, stop, target):
    r = entry - stop
    if (target - entry) / r > 1.2:
        return market.round_to_tick(entry + r, "up"), "+1R"
    return market.round_to_tick(entry + (target - entry) / 2.0, "up"), "halfway to the target"


def _exit_plan(c, ctx):
    st = c["setup"]
    sym = c["symbol"]
    e, s, t = c["entry"], c["stop"], c["target"]
    pos = c["position"]
    qty = pos["qty"]
    mode = ctx["mode"]
    be, be_word = _breakeven(e, s, t)
    budget = pos["risk_budget"]
    lim = c["orders"]["buy_limit"]
    slim = c["orders"]["stop_limit"]
    worst = ("Worst case at the stop: about %s including charges if you buy at the limit %s and the stop fills at "
             "its limit %s (%s%% of your %s risk budget); a gap through the stop can lose more"
             % (_inr0(pos["max_loss_net"]), _inr(lim), _inr(slim), _pct_txt(pos["budget_used_pct"]),
                _inr0(budget)))
    best = ("Best case at the target: about %s profit after charges (%s%% on your %s capital)"
            % (_inr0(pos["profit_at_target_net"]), _pct_txt(pos["return_on_capital_pct"]), _inr0(ctx["capital"])))
    word = "share" if qty == 1 else "shares"
    if mode == "swing":
        end = ctx["end"]
        fb = market.flat_by(end)
        time_at = "%s %s" % (end.isoformat(), _hm(fb))
        time_action = ("If neither has hit by the close of %s, sell at market (by %s IST) and cancel the GTT"
                       % (_day(end), _hm(fb)))
        trail_txt = ("When price reaches %s (%s), modify the GTT's stop leg up to the entry %s; after that trail it "
                     "under the previous session's low" % (_inr(be), be_word, _inr(e)))
        valid = str(st.valid_until)[:10]
        if st.entry_type == "market":
            buy = ("Buy %s %s of %s (CNC, delivery) at the open on %s with a LIMIT buy at %s (the planned %s plus "
                   "0.1%%); if it opens above %s or below the stop %s, do not chase: skip the trade"
                   % (_num(qty, 0), word, sym, _day(ctx["start"]), _inr(lim), _inr(e), _inr(lim), _inr(s)))
        elif st.entry_type == "limit":
            buy = ("Buy %s %s of %s (CNC, delivery) with a LIMIT buy at %s, valid until %s; otherwise skip the trade"
                   % (_num(qty, 0), word, sym, _inr(e), _day(valid)))
        else:
            buy = ("Buy %s %s of %s (CNC, delivery) only if price trades above %s by %s: an SL buy with trigger %s "
                   "and limit %s, so a gap above %s does not fill; otherwise skip the trade"
                   % (_num(qty, 0), word, sym, _inr(e), _day(valid), _inr(e), _inr(lim), _inr(lim)))
        place = ("Right after the fill, place ONE GTT OCO sell order for the %s %s: stop leg trigger %s (limit %s) and "
                 "target leg %s. It holds both exits across sessions and cancels the other leg when one fills; "
                 "never add a second sell order for the same shares" % (_num(qty, 0), word, _inr(s), _inr(slim),
                                                                       _inr(t)))
        steps = [buy, place, worst, best, trail_txt, time_action]
        tgt_action = "Sell all at %s (the GTT OCO target leg)" % _inr(t)
        stop_action = ("Stop-loss sell at %s, limit %s (the GTT OCO stop leg), placed right after the buy fills"
                       % (_inr(s), _inr(slim)))
    else:
        sess = ctx["session_date"]
        fb = ctx["flat_by"]
        time_at = "%s %s" % (sess.isoformat(), fb)
        time_action = ("Exit everything by %s IST: modify the stop order into a marketable LIMIT sell (or sell at "
                       "market) for whatever is still open, target or not; an MIS trade is never carried overnight"
                       % fb)
        trail_txt = ("When price reaches %s (%s), modify the stop order up to the entry %s; after that trail it "
                     "under the low of the last completed 15-minute bar" % (_inr(be), be_word, _inr(e)))
        tgt_action = ("Sell all at %s: when price gets there, modify the stop order into a LIMIT sell at %s (one exit "
                      "order, never two)" % (_inr(t), _inr(t)))
        stop_action = ("Stop-loss sell at %s (SL order, limit %s), placed right after the buy fills; it is the only "
                       "exit order" % (_inr(s), _inr(slim)))
        place = ("Right after the fill, place ONE stop-loss order: an SL sell for all %s %s, trigger %s, limit %s. It "
                 "is the only exit order: when price reaches the target %s, modify it into a LIMIT sell at %s. Never "
                 "place a separate target sell (if one filled, the other could open a short MIS position), and "
                 "cancel the stop if you exit any other way" % (_num(qty, 0), word, _inr(s), _inr(slim), _inr(t),
                                                                _inr(t)))
        if ctx["live"]:
            vdt = market.as_ist(datetime.datetime.fromisoformat(st.valid_until))
            if st.entry_type == "market":
                buy = ("Buy %s %s of %s (MIS, intraday) now with a LIMIT buy at %s (price about %s); do not chase "
                       "above %s, and skip it after %s IST" % (_num(qty, 0), word, sym, _inr(lim), _inr(e), _inr(lim),
                                                               _hm(vdt)))
            else:
                buy = ("Buy %s %s of %s (MIS, intraday) only if price trades above %s before %s IST today: an SL buy "
                       "with trigger %s and limit %s; otherwise cancel it and skip the trade"
                       % (_num(qty, 0), word, sym, _inr(e), _hm(vdt), _inr(e), _inr(lim)))
            steps = [buy, place, worst, best, trail_txt, time_action]
        else:
            wait = ("On %s wait for the 09:15-09:30 opening range; do not buy before 09:30 IST" % _day(sess))
            buy = ("Buy %s %s of %s (MIS, intraday) only if price trades above %s (or above the opening-range high, "
                   "whichever is higher) between 09:30 and 14:30 IST: an SL buy with its limit 0.1%% above the "
                   "trigger (%s for %s); otherwise skip the trade" % (_num(qty, 0), word, sym, _inr(e), _inr(lim),
                                                                     _inr(e)))
            confirm = ("After 09:30 confirm the levels: the entry is the higher of %s and one tick above the 09:15-09:30 "
                       "high; the stop is one tick below the 09:15-09:30 midpoint, kept 0.3%% to 2%% below that "
                       "entry; then re-size so the loss at the stop's limit including charges stays within your %s "
                       "budget (re-run the pick after 09:30 for the confirmed numbers)" % (_inr(e), _inr0(budget)))
            steps = [wait, buy, confirm, place, worst, best, trail_txt, time_action]
    for ev in c.get("event_steps") or []:
        steps.insert(1, ev)
    return {"target": {"price": t, "action": tgt_action},
            "stop": {"price": s, "action": stop_action},
            "time_exit": {"at": time_at, "action": time_action},
            "trail": trail_txt,
            "breakeven_at": be,
            "steps": steps}


def _pick_warnings(c, ctx):
    st = c["setup"]
    out = []
    rr = (c["target"] - c["entry"]) / (c["entry"] - c["stop"])
    if rr < 1.0:
        out.append("Reward:risk is %.2f, below 1.0: the stop is further away than the target." % rr)
    last = c["last_price"]
    if st.entry_type == "stop" and last is not None and c["entry"] > last:
        when = _day(str(st.valid_until)[:10]) if ctx["mode"] == "swing" else (
            "14:30 IST" if not ctx["live"] else
            _hm(market.as_ist(datetime.datetime.fromisoformat(st.valid_until))) + " IST")
        pf = c["probability"]["p_fill"]
        out.append("Entry %s is above the last price %s: it only fills if price trades through it by %s%s."
                   % (_inr(c["entry"]), _inr(last), when,
                      " (about %d%% of simulated paths do)" % round(pf * 100) if pf is not None else ""))
    p = c["p_hit"]
    if p < UNLIKELY_P:
        out.append("Low odds: about %d%% chance of reaching the target before the stop in this period%s."
                   % (round(p * 100), " if the entry fills" if c["probability"].get("p_fill") is not None else ""))
    if c["ev_r"] < 0:
        out.append("The average simulated outcome is negative (%s R before charges): more paths lose than the "
                   "target makes up for." % _fmt_r(c["ev_r"]))
    if c.get("stop_clamp"):
        limits = "0.5 to 3 x ATR, at most 10%" if ctx["mode"] == "swing" else "0.3% to 2%"
        if c["stop_clamp"] == "min":
            out.append("The chart level was closer than the smallest stop distance allowed (%s), so the stop sits at "
                       "that minimum, a little below the chart level." % limits)
        else:
            out.append("The chart level was farther than the largest stop distance allowed (%s), so the stop sits at "
                       "that maximum, above the chart level: an ordinary dip toward the chart level can stop the "
                       "trade out." % limits)
    for w in c["position"].get("warnings") or []:
        if "risk budget of" in w:
            continue                       # said once for the whole result
        out.append(w)
    if not c.get("eligible", True) and c.get("ineligible_reason"):
        out.insert(0, c["ineligible_reason"])
    if not ctx["live"] and ctx["mode"] == "intraday":
        out.append("Levels are provisional until the 09:15-09:30 opening range is known on %s."
                   % _day(ctx["session_date"]))
    out.extend(c.get("event_warnings") or [])
    out.extend(c.get("data_warnings") or [])
    return out


def _signals(c, ctx):
    st = c["setup"]
    sig = list(st.signals or [])
    reach = c.get("reach_pct")
    if reach:
        span = ("over %d sessions" % ctx["sessions"]) if ctx["mode"] == "swing" else "in the time left today"
        sig.append({"name": "Range vs target",
                    "value": "ATR %s%% a day; about %s%% %s vs your %s%%" % (
                        _pct_txt(c["atr_pct"] or 0), _pct_txt(reach), span, _pct_txt(ctx["pct"])),
                    "ok": (c.get("reach_ratio") or 99) <= 1.0})
    ta = st.ta_target
    if ta is not None:
        sig.append({"name": "Chart target vs yours",
                    "value": "%s (%s) is %s your target %s" % (_inr(ta), st.ta_basis or "chart level",
                                                                 "above" if ta >= c["target"] else "below",
                                                                 _inr(c["target"])),
                    "ok": ta >= c["target"]})
    sig.append({"name": "Market regime", "value": "NIFTY 50 %s" % ctx["regime"]["trend"],
                "ok": ctx["regime"]["trend"] == "up"})
    return sig


def _reasons(c, ctx):
    out = list(c["setup"].reasons or [])
    an = c["analog"]
    pct = _pct_txt(ctx["pct"])
    if an.get("n"):
        span = "the last ~2 years" if ctx["mode"] == "swing" else (
            "the last ~2 years of daily bars" if not ctx["live"] else "the last ~3 months of 5-minute bars")
        out.append("This setup appeared %d times on this stock in %s; %d reached the same %s%% target first, %d hit "
                   "the stop first, %d neither." % (an["n"], span, an["target_first"], pct, an["stop_first"],
                                                     an["neither"]))
    sim = c["sim"]
    if ctx["mode"] == "swing":
        span = "within %d session%s" % (ctx["sessions"], "" if ctx["sessions"] == 1 else "s")
    else:
        span = "before the %s flat-by" % ctx["flat_by"]
    out.append("Simulation: %d%% of %s paths reach %s before %s %s; %d%% hit the stop first."
               % (round(sim["p_target"] * 100), "{:,}".format(sim["n"]), _inr(c["target"]), _inr(c["stop"]), span,
                  round(sim["p_stop"] * 100)))
    return out


def _pick_dict(c, rank, ctx):
    st = c["setup"]
    e, s, t = c["entry"], c["stop"], c["target"]
    info = symbols.info(c["symbol"]) or {}
    pos = dict(c["position"])
    pos["charges"] = {k: dict(v) for k, v in pos["charges"].items()}
    dur = c["duration"]
    rr = round((t - e) / (e - s), 2)
    return {
        "rank": rank,
        "symbol": c["symbol"], "name": info.get("name"), "industry": info.get("industry"),
        "last_price": _r2(c["last_price"]), "last_time": c["last_time"],
        "setup": {"id": st.id, "label": st.label, "score": int(round(float(st.score))), "style": st.style},
        "entry": _entry_block(c, ctx),
        "stop": {"price": s, "pct": round((s / e - 1.0) * 100.0, 2), "basis": st.stop_basis},
        "target": {"price": t, "pct": round((t / e - 1.0) * 100.0, 2),
                   "basis": "your %s%% target" % _pct_txt(ctx["pct"]),
                   "ta_target": st.ta_target, "ta_basis": st.ta_basis},
        "reward_risk": rr,
        "probability": c["probability"],
        "duration": dur,
        "position": pos,
        "exit_plan": _exit_plan(c, ctx),
        "signals": _signals(c, ctx),
        "reasons": _reasons(c, ctx),
        "warnings": _pick_warnings(c, ctx),
        "realistic_target_pct": c["realistic"],
        "eligible": bool(c.get("eligible")),
        "ineligible_reason": c.get("ineligible_reason"),
        "orders": {"entry_type": st.entry_type, "trigger": e if st.entry_type == "stop" else None,
                   "buy_limit": c["orders"]["buy_limit"], "stop_trigger": s, "stop_limit": c["orders"]["stop_limit"],
                   "target": t, "entry_buffer_pct": c["orders"]["entry_buffer_pct"],
                   "stop_limit_gap_pct": c["orders"]["stop_limit_gap_pct"],
                   "exit_order": "gtt_oco" if ctx["mode"] == "swing" else "one SL sell, modified to the target"},
        "scores": {"rank_score": round(c["rank_score"], 4), "setup": int(round(float(st.score))),
                   "p_hit": round(c["p_hit"], 4), "ev_r": round(c["ev_r"], 3), "ev_r_net": round(c["ev_r_net"], 3),
                   "liquidity_cr": c.get("liquidity_cr"), "pre_score": c.get("pre_score")},
        "chart": {"interval": "1d" if ctx["mode"] == "swing" else "5m",
                  "levels": {"entry": e, "stop": s, "target": t, "ta_target": st.ta_target}},
        "smc": c.get("smc") or smc.pick_block(None),
        "plan_meta": {"setup_meta": _jsonable(st.meta), "opening_range": c.get("opening_range"),
                      "signal_bar_end": c.get("signal_bar_end"), "stop_clamp": c.get("stop_clamp"),
                      "stop_clamp_source": c.get("stop_clamp_source"),
                      "provisional": bool((st.meta or {}).get("provisional")),
                      "tick_size": c.get("tick_size"), "tick_ref_close": c.get("tick_ref")},
    }


def _jsonable(obj):
    try:
        return json.loads(json.dumps(obj, default=str, allow_nan=False))
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ corporate events

def _attach_events(cands, ctx):
    if not cands or not ctx.get("events"):
        return
    if ctx["mode"] == "swing":
        lo, hi = ctx["start"], ctx["end"]
    else:
        lo = hi = ctx["session_date"]

    found = {}

    def one(c):
        try:
            found[c["symbol"]] = data.corporate_events(c["symbol"])
        except Exception:
            found[c["symbol"]] = []
    # daemon threads with one shared deadline: a slow NSE never holds the pick (or the CLI's exit) up
    threads = [threading.Thread(target=one, args=(c,), daemon=True) for c in cands]
    for th in threads:
        th.start()
    deadline = _time.time() + EVENTS_TIMEOUT_S
    for th in threads:
        th.join(max(0.0, deadline - _time.time()))
    late = [c["symbol"] for c in cands if c["symbol"] not in found]
    if late:
        ctx.setdefault("notes", []).append("NSE's corporate-events feeds did not answer within %d s for %s: check "
                                           "results dates yourself" % (EVENTS_TIMEOUT_S, ", ".join(late)))
    for c in cands:
        for ev in found.get(c["symbol"]) or []:
            try:
                d = date.fromisoformat(ev["date"][:10])
            except (KeyError, ValueError, TypeError):
                continue
            if not lo <= d <= hi:
                continue
            what = (ev.get("purpose") or ev.get("description") or "corporate event").strip()
            if ev.get("type") == "corporate_action":
                txt = ("Ex-date on %s (%s), inside your holding period: the price adjusts that morning"
                       % (_day(d), what))
                step = "Check the ex-date on %s before you buy: %s" % (_day(d), what)
            else:
                txt = ("Board meeting on %s (%s), inside your holding period: results can gap the price through "
                       "the stop" % (_day(d), what))
                step = "Check the board meeting on %s before you buy: %s" % (_day(d), what)
            c.setdefault("event_warnings", []).append(txt)
            c.setdefault("event_steps", []).append(step)


# ------------------------------------------------------------------ pick()

def pick(capital, target_pct, period, risk_amount=None, risk_pct=None, universe="nifty200", symbols=None,
         top=5, now=None, progress=None, *, events=None, workers=None, min_rr=None, smc_filter=False):
    """The best NSE trade plan for the inputs; the shape is DESIGN.md §6.1. Raises PickError on bad input.
    min_rr (default MIN_RR = 1.0) is the lowest reward:risk the best pick may have. smc_filter=True: only a
    candidate whose SMC bias is bullish can be the best pick (a preference, not an edge; DESIGN §10.7)."""
    if now is not None:
        nv = now if isinstance(now, str) else _iso(now)
        with _NOW_LOCK:
            old = os.environ.get("NSETRADER_NOW")
            os.environ["NSETRADER_NOW"] = str(nv)
            try:
                return pick(capital, target_pct, period, risk_amount, risk_pct, universe, symbols, top, None,
                            progress, events=events, workers=workers, min_rr=min_rr, smc_filter=smc_filter)
            finally:
                if old is None:
                    os.environ.pop("NSETRADER_NOW", None)
                else:
                    os.environ["NSETRADER_NOW"] = old
    return _pick(capital, target_pct, period, risk_amount, risk_pct, universe, symbols, top, progress, events,
                 workers, min_rr, smc_filter=bool(smc_filter))


def _universe(universe, syms):
    if syms:
        if isinstance(syms, str):
            syms = [x for x in re.split(r"[,\s]+", syms) if x]
        out, seen = [], set()
        for raw in syms:
            try:
                k = symbols.normalize(raw)
            except ValueError as e:
                raise PickError(str(e))
            if k not in seen:
                seen.add(k)
                out.append(k)
        if not out:
            raise PickError("the symbol list is empty")
        return "custom", out
    name = str(universe or "nifty200").strip().lower().replace(" ", "")
    if name not in symbols.UNIVERSES:
        raise PickError("universe must be one of %s" % ", ".join(symbols.UNIVERSES))
    return name, [r["symbol"] for r in symbols.universe(name)]


def _pick(capital, target_pct, period, risk_amount, risk_pct, universe, syms, top, progress, events, workers,
          min_rr=None, smc_filter=False):
    t0 = _time.time()
    capital, pct, risk_amount, risk_pct = _validate(capital, target_pct, risk_amount, risk_pct)
    min_rr = _validate_rr(min_rr)
    mode, n_sessions, period_label = parse_period(period)
    warnings = []
    _check_charges(capital, pct, "CNC" if mode == "swing" else "MIS", warnings)
    top = max(1, min(int(top or 5), 10))
    prog = _Progress(progress)
    now = market.now_ist()
    status = market.session_status(now)
    today = now.date()
    if risk_amount is not None:
        budget = round(risk_amount, 2)
        risk_pct_used = None
    else:
        risk_pct_used = 1.0 if risk_pct is None else risk_pct
        budget = round(capital * risk_pct_used / 100.0, 2)
    workers = int(workers or WORKERS)
    if events is None:
        events = not _fixture_only()

    # ---- horizon
    ctx = {"mode": mode, "pct": pct, "capital": capital, "risk_amount": risk_amount, "risk_pct": risk_pct,
           "product": "CNC" if mode == "swing" else "MIS", "sessions": n_sessions, "events": events,
           "live": False, "minutes_left": 375, "min_rr": min_rr, "today": today, "in_session": False,
           "smc_filter": bool(smc_filter)}
    if mode == "swing":
        # the setups are read on COMPLETED daily bars, so once today's session has opened the plan starts on
        # the next session (an entry "at the open" today would already be in the past)
        in_session = market.is_trading_day(today) and market.OPEN <= now.time() < market.CLOSE
        start = today if (market.is_trading_day(today) and now.time() < market.OPEN) else market.next_trading_day(today)
        end = market.add_trading_days(start, n_sessions - 1)
        ctx.update(start=start, end=end, in_session=in_session)
        horizon = {"sessions": n_sessions, "label": period_label, "start": start.isoformat(), "end": end.isoformat(),
                   "flat_by": None, "entry_window": None, "session_date": None, "next_session_plan": False,
                   "time_exit": "%s %s" % (end.isoformat(), _hm(market.flat_by(end)))}
        if status["state"] in ("holiday", "weekend"):
            why = ("for %s" % status["holiday_name"]) if status["state"] == "holiday" else "for the weekend"
            warnings.append("NSE is closed today %s. Entries start %s." % (why, _day(start)))
        if in_session:
            warnings.append("NSE is open now (%s IST), so this swing plan starts at the open on %s. Its setups are read "
                            "on the last completed daily bar (%s): today's move is not in them, so run it again "
                            "after the 15:30 close for setups on today's bar."
                            % (_hm(now), _day(start), _day(market.last_completed_session(now))))
    else:
        if market.is_trading_day(today) and now.time() < market.ENTRY_END:
            session = today
            live = now.time() >= market.ENTRY_START
        else:
            session = market.next_trading_day(today)
            live = False
        fb = _hm(market.flat_by(session))
        ctx.update(session_date=session, live=live, flat_by=fb, start=session, end=session)
        if live:
            left = (datetime.datetime.combine(session, market.flat_by(session), market.IST) - now).total_seconds() / 60
            ctx["minutes_left"] = max(5.0, left)
            label = "Intraday, today until %s" % fb
        else:
            ctx["minutes_left"] = (datetime.datetime.combine(session, market.flat_by(session)) -
                                   datetime.datetime.combine(session, market.ENTRY_START)).total_seconds() / 60
            label = "Plan for %s, flat by %s" % ("today, " + _day(session) if session == today else _day(session), fb)
        horizon = {"sessions": 1, "label": label, "start": session.isoformat(), "end": session.isoformat(),
                   "flat_by": fb, "entry_window": [_hm(market.ENTRY_START), _hm(market.ENTRY_END)],
                   "session_date": session.isoformat(), "next_session_plan": not live}
        if not live:
            if session == today:
                why = "the 09:15-09:30 opening range has not finished yet"
            elif status["state"] == "holiday":
                why = "NSE is closed today (%s)" % status["holiday_name"]
            elif status["state"] == "weekend":
                why = "NSE is closed for the weekend"
            elif market.is_trading_day(today) and now.time() >= market.CLOSE:
                why = "today's session is over"
            else:
                why = "the intraday entry window (09:30-14:30) has closed for today"
            warnings.append("%s%s. This is a plan for %s; levels are confirmed after the 09:15-09:30 opening range."
                            % (why[0].upper(), why[1:], _day_year(session)))
        if market.flat_by(session) < market.FLAT_BY:
            warnings.append("Intraday (MIS): exit everything by %s IST, target or not (%s while the closing-auction "
                            "rules run, until 4 Dec 2026)." % (fb, fb))
        else:
            warnings.append("Intraday (MIS): exit everything by %s IST, target or not." % fb)
    for w in status.get("warnings") or []:
        if w not in warnings:
            warnings.append(w)
    for y in sorted({ctx["start"].year, ctx["end"].year}):
        hw = market.holiday_warning(y)
        if hw and not any(hw in w for w in warnings):
            warnings.append("%s: sessions in %d are counted as every weekday, so dates may shift." % (hw, y))
    if budget > capital * costs.BUDGET_WARN_PCT / 100.0:
        warnings.append("Your risk budget of %s is %s%% of your %s capital. That is allowed, but it is a lot to "
                        "lose on one trade; many traders risk 1-2%% per trade."
                        % (_inr0(budget), _pct_txt(budget / capital * 100), _inr0(capital)))
    if smc_filter:
        warnings.append(SMC_FILTER_NOTE)

    # ---- universe
    prog("Universe", 0, 1, "Loading the %s list" % (universe or "custom"))
    uni_name, syms = _universe(universe, syms)
    prog("Universe", 1, 1, "%s: %d symbols" % (uni_name, len(syms)))

    # ---- daily prices
    def p_daily(done, total, sym):
        prog("Prices", done, total, "daily bars %s" % sym)
    got = data.get_many(syms, "1d", DAILY_LOOKBACK_DAYS, workers=workers, progress=p_daily)
    try:
        index = data.index_series("NIFTY 50", "1d", DAILY_LOOKBACK_DAYS)
    except Exception:
        index = None
    regime = _regime(index)
    ctx["regime"] = regime
    ctx["index"] = index
    if regime["trend"] == "down":
        warnings.append(regime["note"])
    elif regime["trend"] == "sideways":
        warnings.append(regime["note"])
    elif regime["trend"] == "unknown":
        warnings.append(regime["note"])

    lcs = market.last_completed_session(now)
    used, failed = [], []
    dropped = {"no_data": 0, "short_history": 0, "low_price": 0, "illiquid": 0, "stale": 0}
    drop_detail = []
    liquid = []
    min_liq = SWING_MIN_LIQ_CR if mode == "swing" else INTRADAY_MIN_LIQ_CR
    min_bars = MIN_DAILY_BARS if mode == "swing" else 60
    for sym in syms:
        s = got.get(sym)
        if not isinstance(s, data.Series) or not len(s):
            failed.append((sym, s))
            dropped["no_data"] += 1
            drop_detail.append((sym, "no data (%s)" % (str(s)[:160] if s is not None else "missing")))
            continue
        used.append(s)
        i = _last_complete(s)
        if i < 0:
            dropped["no_data"] += 1
            drop_detail.append((sym, "no completed daily bar"))
            continue
        if i + 1 < min_bars:
            dropped["short_history"] += 1
            drop_detail.append((sym, "only %d daily bars (needs %d)" % (i + 1, min_bars)))
            continue
        price = s.c[i]
        if price < MIN_PRICE:
            dropped["low_price"] += 1
            drop_detail.append((sym, "price %s is below ₹50" % _inr(price)))
            continue
        liq = _liquidity_cr(s, i)
        if liq < min_liq:
            dropped["illiquid"] += 1
            drop_detail.append((sym, "20-day median traded value ₹%s crore, below ₹%s crore"
                                % (_num(liq, 1), _num(min_liq, 0))))
            continue
        lag = market.trading_days_between(s.date(i), lcs)
        if lag > STALE_SESSIONS:
            dropped["stale"] += 1
            drop_detail.append((sym, "last daily bar %s is %d sessions old" % (s.date(i).isoformat(), lag)))
            continue
        atr = ind.atr(s.h[: i + 1], s.l[: i + 1], s.c[: i + 1], 14)[i]
        liquid.append({"symbol": sym, "daily": s, "i": i, "liquidity_cr": liq,
                       "atr_pct": (atr / price * 100.0) if atr else None})
    scanned = {"universe": len(syms), "with_data": len(used), "liquid": len(liquid), "with_setup": 0,
               "simulated": 0, "sized": 0, "skipped_by_size": 0, "skip_reasons": [], "dropped": dropped}
    if uni_name == "custom" and len(syms) <= 20:
        for sym, why in drop_detail:
            warnings.append("%s left out: %s." % (sym, why))

    # ---- intraday bars (live) / setups
    m5_used = []
    cands = []
    skip_reasons = []
    with_setup = 0
    if mode == "intraday" and ctx["live"]:
        pool = liquid
        if len(pool) > INTRADAY_MAX_NAMES:
            pool = _prerank_intraday(pool, today)
            dropped["pre_ranked_out"] = len(liquid) - len(pool)
            ctx["prerank_note"] = ("%d liquid names pre-ranked on daily data (trend, ATR %%, relative volume, gap); "
                                   "kept the top %d for 5-minute bars" % (len(liquid), len(pool)))
        names = [x["symbol"] for x in pool]

        def p_m5(done, total, sym):
            prog("Prices", done, total, "5-minute bars %s" % sym)
        m5 = data.get_many(names, "5m", INTRADAY_LOOKBACK_DAYS, workers=workers, progress=p_m5)
        no_m5 = 0
        for k, x in enumerate(pool):
            prog("Setups", k + 1, len(pool), x["symbol"])
            ser = m5.get(x["symbol"])
            if not isinstance(ser, data.Series) or not len(ser):
                no_m5 += 1
                continue
            m5_used.append(ser)
            ref = market.month_end_close(x["daily"], ctx["session_date"])
            with market.tick_reference(ref):
                found = _live_setups(ser, x["daily"], index, now, today)
                if not found:
                    continue
                with_setup += 1
                x = dict(x, m5=ser, tick_ref=ref)
                c, why = _first_sized(found, x, ctx)
            if c is None:
                skip_reasons.append({"symbol": x["symbol"], "reason": why})
                continue
            cands.append(c)
        if no_m5:
            dropped["no_intraday_bars"] = no_m5
    else:
        for k, x in enumerate(liquid):
            prog("Setups", k + 1, len(liquid), x["symbol"])
            s = x["daily"]
            ref = market.month_end_close(s, ctx["start"])
            with market.tick_reference(ref):
                if mode == "swing":
                    found = setups.detect_swing_at(s, x["i"], index)
                    plan_bar = x["i"]
                else:
                    plan_bar = _plan_bar(s, ctx["session_date"])
                    if plan_bar < 0:
                        continue
                    found = setups.detect_next_session_at(s, plan_bar, index)
                if not found:
                    continue
                with_setup += 1
                x = dict(x, plan_bar=plan_bar, tick_ref=ref)
                c, why = _first_sized(found, x, ctx)
            if c is None:
                skip_reasons.append({"symbol": x["symbol"], "reason": why})
                continue
            cands.append(c)
    scanned["with_setup"] = with_setup
    scanned["sized"] = len(cands)
    scanned["skipped_by_size"] = len(skip_reasons)
    scanned["skip_reasons"] = skip_reasons[:20]

    # ---- simulation
    cands.sort(key=lambda c: (-c["pre_score"], c["symbol"]))
    if mode == "intraday" and not ctx["live"] and cands:
        head = cands[:NEXT_FETCH_TOP]
        names = [c["symbol"] for c in head]

        def p_m5b(done, total, sym):
            prog("Prices", done, total, "5-minute bars %s" % sym)
        m5 = data.get_many(names, "5m", INTRADAY_LOOKBACK_DAYS, workers=workers, progress=p_m5b)
        keep, no_m5 = [], 0
        for c in head:
            ser = m5.get(c["symbol"])
            if isinstance(ser, data.Series) and len(ser):
                c["m5"] = ser
                m5_used.append(ser)
                keep.append(c)
            else:
                no_m5 += 1
        if no_m5:
            dropped["no_intraday_bars"] = no_m5
        cands = keep
    sim_list = cands[:SIM_TOP]
    done = []
    sim_errors = []
    for k, c in enumerate(sim_list):
        prog("Simulation", k + 1, len(sim_list), c["symbol"])
        try:
            _simulate(c, ctx)
        except (simulate.SimulationError, ValueError, ZeroDivisionError, KeyError, IndexError) as e:
            sim_errors.append("%s: %s" % (c["symbol"], e))
            continue
        done.append(c)
    scanned["simulated"] = len(done)
    if sim_errors:
        scanned["simulation_errors"] = sim_errors[:10]

    # ---- SMC context (descriptive; never changes a probability or the ranking, DESIGN §10.7)
    for c in done:
        c["smc"] = _smc_block(c, ctx)

    # ---- ranking
    prog("Ranking", 0, 1, "Ranking %d candidates" % len(done))
    for c in done:
        c["rank_score"] = _rank_score(c)
        c["eligible"], c["ineligible_reason"] = _eligibility(c, min_rr, smc_filter=smc_filter)
    elig = sorted([c for c in done if c["eligible"]], key=_eligible_key)
    inel = sorted([c for c in done if not c["eligible"]], key=_closest_key)
    best_c = elig[0] if elig else None
    if best_c is not None:
        final = (elig + inel)[:top]
    else:
        final = inel[:max(1, top - 1)]
    _attach_events(final, ctx)
    picks = []
    for r, c in enumerate(final):
        with market.tick_reference(c.get("tick_ref")):
            picks.append(_pick_dict(c, r + 1, ctx))
    best = picks[0] if best_c is not None else None
    alternatives = picks[1:] if best_c is not None else picks

    no_pick_reason = None
    p_words = ("in %s" % period_label) if mode == "swing" else (
        "intraday" if ctx["live"] else "intraday on %s" % _day(ctx["session_date"]))
    target_words = "+%s%%" % _pct_txt(pct)
    if done:
        lead = best_c or sorted(done, key=_eligible_key)[0]
        if lead["p_hit"] < STRETCH_P:
            warnings.insert(0, "Your %s%% %s is a stretch: the best candidate has a %d%% chance. About %s%% is "
                               "realistic." % (_pct_txt(pct), p_words, round(lead["p_hit"] * 100),
                                               _pct_txt(lead["realistic"])))
        if best is None:
            no_pick_reason = _no_eligible_reason(inel, ctx, min_rr, p_words, target_words)
            if smc_filter:
                no_pick_reason = _smc_no_pick_reason(inel, min_rr) or no_pick_reason
    else:
        no_pick_reason = _no_candidate_reason(scanned, ctx, len(liquid), skip_reasons, budget, sim_errors, p_words)
    data_block = _data_block(used + m5_used, failed, index, len(syms))
    if ctx.get("prerank_note"):
        data_block["notes"].append(ctx["prerank_note"])
    data_block["notes"].extend(ctx.get("notes") or [])
    if not events:
        data_block["notes"].append("Corporate events (results, board meetings, ex-dates) were not checked"
                                   + (" (offline fixtures)" if _fixture_only() else ""))
    inputs = {"capital": capital, "target_pct": pct, "period": str(period), "risk_amount": risk_amount,
              "risk_pct": risk_pct if risk_amount is None else risk_pct, "risk_budget": budget,
              "risk_budget_source": "amount" if risk_amount is not None else "pct",
              "risk_pct_used": risk_pct_used, "universe": uni_name, "symbols": syms if uni_name == "custom" else None,
              "top": top, "min_rr": min_rr, "smc_filter": bool(smc_filter)}
    prog("Ranking", 1, 1, "Done in %.1f s" % (_time.time() - t0))
    return {
        "ok": True,
        "generated_at": _iso(market.now_ist() if os.environ.get("NSETRADER_NOW") else datetime.datetime.now(market.IST)),
        "inputs": inputs,
        "mode": mode,
        "horizon": horizon,
        "market": status,
        "regime": regime,
        "data": data_block,
        "scanned": scanned,
        "best": best,
        "alternatives": alternatives,
        "no_pick_reason": no_pick_reason,
        "warnings": warnings,
        "disclaimer": DISCLAIMER,
        "timing": {"seconds": round(_time.time() - t0, 2)},
    }


def _no_eligible_reason(cands, ctx, min_rr, p_words, target_words):
    """One plain sentence: why no candidate is eligible, the closest one's numbers and what would work."""
    lead = cands[0]
    e, s = lead["entry"], lead["stop"]
    rr = _rr(lead)
    stop_pct = (e - s) / e * 100.0
    tips = []
    if rr < min_rr - 1e-9:
        need = math.ceil(stop_pct * min_rr * 10.0 - 1e-9) / 10.0
        tips.append("a target of about %s%% would give it reward:risk %s on its %s%% stop"
                    % (_pct_txt(need), _rr_txt(min_rr), _pct_txt(round(stop_pct, 2))))
    real = lead["realistic"]
    if ctx["pct"] > real:
        tips.append("about %s%% is realistic %s, so a smaller target or a longer period would fit better"
                    % (_pct_txt(real), p_words))
    elif not tips:
        tips.append("a longer period gives the move more time")
    pf = (lead.get("probability") or {}).get("p_fill")
    chance = "a %d%% chance" % round(lead["p_hit"] * 100)
    if pf is not None:
        chance += " if its entry fills (it fills on about %d%% of paths)" % round(pf * 100)
    return ("No stock clears the bar for %s %s: none of the %d candidates has a positive average outcome after "
            "charges, reward:risk of at least %s and at least a %d%% chance counting the fill; the closest, %s, "
            "has %s, reward:risk %.2f and %s R on average after charges; %s."
            % (target_words, p_words, len(cands), _rr_txt(min_rr), round(MIN_P_HIT * 100), lead["symbol"], chance,
               rr, _fmt_r(lead["ev_r_net"]), " and ".join(tips)))


def _no_candidate_reason(scanned, ctx, n_liquid, skip_reasons, budget, sim_errors, p_words):
    if not scanned["with_data"]:
        return ("No price data came back for any symbol: the market data providers did not answer (the data notes "
                "say what each one said); check the connection and try again in a few minutes.")
    if not n_liquid:
        return "No stock passed the basic filters (enough history, price at least ₹50, enough daily turnover)."
    if ctx["mode"] == "intraday" and ctx["live"] and not scanned["with_setup"]:
        return ("No intraday setup on the last completed 5-minute bars; setups appear bar by bar, so try again in "
                "5 to 10 minutes (entries until 14:30 IST).")
    if not scanned["with_setup"]:
        return "None of the %d liquid stocks has a long setup %s right now." % (n_liquid, p_words)
    if skip_reasons and not scanned["sized"]:
        if all(CHARGES_MARK in (x.get("reason") or "") for x in skip_reasons):
            return ("Every setup was skipped because a %s%% target is too small for the charges: for example %s, %s. "
                    "Use a larger target." % (_pct_txt(ctx["pct"]), skip_reasons[0]["symbol"],
                                              skip_reasons[0]["reason"]))
        return ("Every setup was skipped by your %s risk budget or capital: for example %s, %s. Raise the risk "
                "budget or pick a cheaper list." % (_inr0(budget), skip_reasons[0]["symbol"], skip_reasons[0]["reason"]))
    if sim_errors:
        return "The candidates could not be simulated: %s" % "; ".join(sim_errors[:3])
    if ctx["mode"] == "intraday" and not ctx["live"]:
        return "No candidate had the 5-minute bars needed to simulate the next session."
    return "No candidate survived the checks."


def _first_sized(found, x, ctx):
    """The first setup (score order) whose plan sizes to >= 1 share -> (candidate, None) or (None, reason)."""
    why = None
    for st in found:
        why = _swing_skip(st, x, ctx)
        if why:
            continue
        plan, why = _plan_setup(st, ctx, x["daily"])
        if plan is None:
            continue
        c = dict(x)
        c.update(plan)
        s = x.get("m5") if ctx["mode"] == "intraday" and ctx["live"] else x["daily"]
        last = len(s) - 1
        c["last_price"] = s.c[last]
        end = s.bar_end(last)
        nowe = market.now_ist().timestamp()
        c["last_time"] = market.to_ist(min(end, nowe) if not s.last_bar_complete else end).isoformat()
        if ctx["mode"] == "intraday" and ctx["live"]:
            c["signal_bar_end"] = market.to_ist(x["m5"].bar_end(st.bar_index)).strftime("%H:%M")
            c["opening_range"] = _opening_range(x["m5"], ctx["session_date"])
        elif ctx["mode"] == "intraday":
            d = x["daily"]
            pdate = d.date(x["plan_bar"])
            nxt = market.next_trading_day(pdate)
            if x["plan_bar"] == len(d) - 1 and not d.last_bar_complete:
                c["data_warnings"] = ["Today's daily bar is still forming (as of %s IST), so these levels will move "
                                      "by the 15:30 close: run the pick again after the close."
                                      % _hm(market.now_ist())]
            elif nxt != ctx["session_date"]:
                c["data_warnings"] = ["The latest daily bar is %s, so these levels come from that session, not "
                                      "the one right before %s; check them before the open."
                                      % (_day(pdate), _day(ctx["session_date"]))]
        _pre_score(c, ctx, x.get("atr_pct"), x["liquidity_cr"])
        return c, None
    return None, why or "no usable plan"


def _swing_skip(st, x, ctx):
    """Why a swing setup cannot be used now, or None: its entry idea expires before the plan starts, or
    (during a session, when the daily series has today's forming bar) today's prices already went
    through its stop, traded its buy-stop or ran past the buy limit of a market entry."""
    if ctx["mode"] != "swing":
        return None
    try:
        vu = date.fromisoformat(str(st.valid_until)[:10])
    except ValueError:
        vu = None
    if vu is not None and vu < ctx["start"]:
        return "its entry idea expired on %s, before the plan starts on %s" % (_day(vu), _day(ctx["start"]))
    if not ctx.get("in_session"):
        return None
    s = x["daily"]
    k = len(s) - 1
    if k < 0 or s.last_bar_complete or s.date(k) != ctx["today"]:
        return None
    lo, hi, last = s.l[k], s.h[k], s.c[k]
    if lo is not None and lo <= st.stop:
        return "its stop %s already traded today (low %s)" % (_inr(st.stop), _inr(lo))
    if st.entry_type == "stop" and hi is not None and hi >= st.entry:
        return ("its buy-stop %s already traded today (high %s): the move started without this plan"
                % (_inr(st.entry), _inr(hi)))
    if st.entry_type == "market" and last is not None:
        lim = costs.order_prices(st.entry, st.stop, "market")["buy_limit"]
        if last > lim:
            return "the price %s is already above the plan's buy limit %s" % (_inr(last), _inr(lim))
    return None


def _plan_bar(s, session_date):
    """Index of the last daily bar dated before the session (a forming bar counts while it is today's)."""
    for i in range(len(s) - 1, -1, -1):
        if s.date(i) < session_date:
            return i
    return -1


def _opening_range(m5, d):
    hs, ls = [], []
    for i in range(len(m5) - 1, -1, -1):
        t = m5.ist(i)
        if t.date() < d:
            break
        if t.date() == d and market.OPEN <= t.time() < market.ORB_END:
            hs.append(m5.h[i])
            ls.append(m5.l[i])
    if len(hs) < 3:
        return None
    return {"high": max(hs), "low": min(ls), "minutes": 15}


def _live_setups(m5, daily, index, now, today):
    """Setups on today's last LIVE_BARS completed 5-minute bars that are still valid now (newest first)."""
    last = _last_complete(m5)
    if last < 0 or m5.date(last) != today:
        return []
    nowe = now.timestamp()
    for j in range(last, max(-1, last - LIVE_BARS), -1):
        if m5.date(j) != today:
            break
        found = setups.detect_intraday_at(m5, j, daily, index)
        keep = []
        for st in found:
            try:
                vu = market.as_ist(datetime.datetime.fromisoformat(st.valid_until)).timestamp()
            except (TypeError, ValueError):
                continue
            if vu <= nowe:
                continue
            later = range(j + 1, last + 1)
            if any(m5.l[k] <= st.stop for k in later):
                continue                         # invalidated since the signal
            if st.entry_type == "stop" and any(m5.h[k] >= st.entry for k in later):
                continue                         # the buy-stop already traded: a missed fill, not a fresh entry
            if st.entry_type == "market" and j != last and \
                    m5.c[last] > costs.order_prices(st.entry, st.stop, "market")["buy_limit"]:
                continue                         # ran past the buy limit of the market entry: a LIMIT would not fill
            keep.append(st)
        if keep:
            return keep
    return []


def _prerank_intraday(pool, today):
    rows = []
    for x in pool:
        s, i = x["daily"], x["i"]
        c = s.c[: i + 1]
        e20, e50 = ind.ema(c, 20)[i], ind.ema(c, 50)[i]
        trend = 0.0
        if e20 is not None and e50 is not None:
            trend = (c[i] > e20) * 0.5 + (e20 > e50) * 0.5
        rv = ind.relative_volume([float(v or 0) for v in s.v[: i + 1]], 20)[i] or 0.0
        gap = 0.0
        if len(s) - 1 > i and s.date(len(s) - 1) == today and c[i]:
            gap = s.o[len(s) - 1] / c[i] - 1.0
        score = (0.4 * trend + 0.25 * min((x["atr_pct"] or 0) / 3.0, 1.0) + 0.25 * min(rv / 2.0, 1.0)
                 + 0.1 * _clip(gap / 0.02, 0.0, 1.0))
        rows.append((-score, x["symbol"], x))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows[:INTRADAY_MAX_NAMES]]


# ------------------------------------------------------------------ trader/plan.json

def plan_json(result, pick=None):
    """trader/plan.json for `pick` (default the best) in trader-exit's shape, plus trader-pick keys."""
    p = pick or (result or {}).get("best")
    if not p:
        raise PickError("there is no pick to write a plan for: %s" % ((result or {}).get("no_pick_reason") or "no result"))
    mode = result["mode"]
    hz = result["horizon"]
    intraday = mode == "intraday"
    e, s, t = p["entry"]["price"], p["stop"]["price"], p["target"]["price"]
    risk = round(e - s, 4)
    meta = p.get("plan_meta") or {}
    tk = meta.get("tick_size") or market.tick_size(e, meta.get("tick_ref_close"))
    sid = p["setup"]["id"]
    entry_time = entry_bar = None
    if intraday and not hz.get("next_session_plan") and meta.get("signal_bar_end"):
        entry_time = meta["signal_bar_end"]
        hh, mm = (int(x) for x in entry_time.split(":"))
        entry_bar = (hh * 60 + mm - (market.OPEN.hour * 60 + market.OPEN.minute)) // 5 - 1
    orr = meta.get("opening_range") if intraday else None
    if intraday:
        day = hz["session_date"]
        flat_by = hz["flat_by"]
    else:
        day = hz["start"]
        flat_by = _hm(market.flat_by(hz["end"]))
    pct = result["inputs"]["target_pct"]
    pos = p["position"]
    now = market.now_ist()
    plan = {
        "created_by": "trader-pick", "symbol": p["symbol"], "side": "buy", "date": day,
        "setup": "orb" if sid == "orb_breakout" else sid,
        "entry": float(e), "entry_time": entry_time, "entry_bar": entry_bar,
        "interval": "5m" if intraday else "1d", "opening_range": orr,
        "stop": float(s), "stop_rule": "price", "stop_label": "chart stop (%s)" % p["setup"]["label"],
        "target": float(t), "target_r": round((t - e) / risk, 2) if risk > 0 else None,
        "target_label": p["target"]["basis"],
        "risk_per_share": round(risk, 2), "reward_risk": p["reward_risk"], "flat_by": flat_by,
        "stop_detail": "%s, rounded down to the %s tick" % (p["stop"]["basis"], _inr(tk)),
        "created_at": now.replace(microsecond=0).isoformat(), "note": NOTE,
        "exchange": "NSE", "currency": "INR", "product": pos["product"], "timezone": "IST",
        "tick_size": tk,
        # NSE's tick for the month comes from the previous month-end close (DESIGN §3, §4.2): trader-budget and
        # trader-risk round and check the order prices inside market.tick_reference(tick_ref_close)
        "tick_ref_close": meta.get("tick_ref_close"),
        "target_detail": "%s x (1 + %s%%) = %s, rounded down to the %s tick" % (
            _inr(e), _pct_txt(pct), _inr(e * (1 + pct / 100.0)), _inr(tk)),
        "disclaimer": DISCLAIMER,
        # trader-pick additions
        "mode": mode, "next_session_plan": bool(hz.get("next_session_plan")),
        "provisional": bool(meta.get("provisional")),
        "setup_id": sid, "setup_label": p["setup"]["label"],
        "entry_type": p["entry"]["type"], "entry_instruction": p["entry"]["instruction"],
        "valid_until": p["entry"]["valid_until"],
        "hold_until": hz["end"], "time_exit": p["exit_plan"]["time_exit"],
        "trail": p["exit_plan"]["trail"], "exit_steps": p["exit_plan"]["steps"],
        "qty": pos["qty"], "risk_budget": pos["risk_budget"], "risk_budget_source": pos["risk_budget_source"],
        "max_loss": pos["max_loss"], "max_loss_net": pos["max_loss_net"],
        "profit_at_target_net": pos["profit_at_target_net"], "capital": result["inputs"]["capital"],
        "probability": {k: p["probability"].get(k) for k in ("target_first", "stop_first", "neither", "p_fill")},
        "duration": {k: p["duration"].get(k) for k in ("label", "eta", "eta_label", "unit", "median")},
        "source": ",".join(result["data"]["providers_used"]),
    }
    return plan


def write_plan(result, path=None, pick=None):
    """Write plan_json(result) to `path` (default trader/plan.json under the current folder); returns the path."""
    path = path or os.path.join("trader", "plan.json")
    doc = plan_json(result, pick)
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)
    return path


# ------------------------------------------------------------------ human text

def _prob_line(p, hz, mode):
    pr = p["probability"]
    if mode == "swing":
        within = "within %d session%s" % (hz["sessions"], "" if hz["sessions"] == 1 else "s")
    else:
        within = "before the %s flat-by" % hz["flat_by"]
    if pr.get("p_fill") is not None:
        s = "%d%% target first if the entry fills, %d%% stop first, %d%% neither %s; the entry fills on about %d%% " \
            "of paths, so about %d%% overall" % (
                round(pr["target_first"] * 100), round(pr["stop_first"] * 100), round(pr["neither"] * 100), within,
                round(pr["p_fill"] * 100), round(pr["target_first"] * pr["p_fill"] * 100))
    else:
        s = "%d%% target first, %d%% stop first, %d%% neither %s" % (
            round(pr["target_first"] * 100), round(pr["stop_first"] * 100), round(pr["neither"] * 100), within)
    return s


def _pick_lines(p, res, full):
    hz = res["horizon"]
    mode = res["mode"]
    out = []
    pos = p["position"]
    head = "%s  %s" % (p["symbol"], p.get("name") or "")
    if p.get("industry"):
        head += " (%s)" % p["industry"]
    out.append(head)
    rows = [
        ("Setup", "%s (score %d)" % (p["setup"]["label"], p["setup"]["score"])),
        ("Last price", "%s (%s)" % (_inr(p["last_price"]), _when(p["last_time"]))),
        ("Entry", "%s  %s" % (_inr(p["entry"]["price"]), p["entry"]["instruction"])),
        ("Stop loss", "%s  (%+.2f%%)  %s" % (_inr(p["stop"]["price"]), p["stop"]["pct"], p["stop"]["basis"])),
        ("Target", "%s  (%+.2f%%)  %s%s" % (_inr(p["target"]["price"]), p["target"]["pct"], p["target"]["basis"],
                                            ("; chart target %s (%s)" % (_inr(p["target"]["ta_target"]),
                                                                         p["target"]["ta_basis"]))
                                            if p["target"].get("ta_target") else "")),
        ("Reward:risk", "%.2f" % p["reward_risk"]),
        ("Duration", "%s%s" % (p["duration"]["label"], (", " + p["duration"]["eta_label"])
                               if p["duration"].get("eta_label") else "")),
        ("Probability", _prob_line(p, hz, mode)),
        ("Average", "%s R before charges, %s R after (1 R = the loss at the stop)" % (
            _fmt_r(p["scores"]["ev_r"]), _fmt_r(p["scores"].get("ev_r_net", p["scores"]["ev_r"])))),
        ("Quantity", "%s shares = %s at the buy limit %s (%s%% of capital), %s" % (
            _num(pos["qty"], 0), _inr(pos["value"]), _inr(pos.get("buy_limit") or p["entry"]["price"]),
            _pct_txt(pos["capital_used_pct"]), pos["product"])),
        ("Worst case", "%s at the stop's limit %s including charges = %s%% of your %s risk budget" % (
            _inr0(pos["max_loss_net"]), _inr(pos.get("stop_limit") or p["stop"]["price"]),
            _pct_txt(pos["budget_used_pct"]), _inr0(pos["risk_budget"]))),
        ("Best case", "%s after charges at the target (%s%% on capital)" % (
            _inr0(pos["profit_at_target_net"]), _pct_txt(pos["return_on_capital_pct"]))),
        ("Realistic", "about %s%% has even odds in this period" % _pct_txt(p["realistic_target_pct"])),
    ]
    sb = p.get("smc") or {}
    if sb.get("summary"):
        rows.append(("SMC", ("not available" if sb.get("available") is False else "%s%s" % (
            sb.get("bias") or "neutral", ", aligned" if sb.get("aligned") else ""))
            + " (descriptive; it does not change the odds)"))
    for k, v in rows:
        out.append("  %-12s %s" % (k, v))
    out.append("  %-12s %s" % ("Sizing", pos.get("limit_note") or ""))
    if full:
        out.append("  Method       %s" % p["probability"]["method"])
        if sb.get("summary"):
            out.append("  SMC context  %s" % sb["summary"])
        out.append("  Why")
        for r in p["reasons"]:
            out.append("    - %s" % r)
        out.append("  Exit plan")
        for k, step in enumerate(p["exit_plan"]["steps"], 1):
            out.append("    %d. %s" % (k, step))
    if p["warnings"]:
        out.append("  Warnings")
        for w in p["warnings"]:
            out.append("    ! %s" % w)
    return out


def _when(iso):
    try:
        d = market.as_ist(datetime.datetime.fromisoformat(iso))
    except (TypeError, ValueError):
        return str(iso)
    return "%s %s IST" % (_day(d.date()), _hm(d))


def format_text(res):
    """The result as a plain trade plan: the best pick first, then the alternatives."""
    inp = res["inputs"]
    hz = res["horizon"]
    st = res["market"]
    lines = []
    if res["mode"] == "swing":
        lines.append("NSE stock pick: swing, %s, %s to %s (CNC, delivery)" % (
            hz["label"], _day_year(hz["start"]), _day_year(hz["end"])))
    elif hz.get("next_session_plan"):
        lines.append("NSE stock pick: intraday plan for %s (MIS): entries %s-%s IST, flat by %s IST" % (
            _day_year(hz["session_date"]), hz["entry_window"][0], hz["entry_window"][1], hz["flat_by"]))
    else:
        lines.append("NSE stock pick: intraday (MIS), today %s: entries until %s IST, flat by %s IST" % (
            _day_year(hz["session_date"]), hz["entry_window"][1], hz["flat_by"]))
    risk = "%s (%s%% of capital)" % (_inr0(inp["risk_budget"]), _pct_txt(inp["risk_budget"] / inp["capital"] * 100))
    lines.append("Capital %s · target +%s%% · max loss %s · min reward:risk %s · universe %s (%d stocks)%s" % (
        _inr0(inp["capital"]), _pct_txt(inp["target_pct"]), risk, _rr_txt(inp.get("min_rr", MIN_RR)),
        inp["universe"], res["scanned"]["universe"], " · SMC filter on" if inp.get("smc_filter") else ""))
    state = {"pre_open": "pre-open", "open": "open", "closed": "closed", "holiday": "holiday",
             "weekend": "weekend"}.get(st["state"], st["state"])
    if st.get("holiday_name"):
        state += ": " + st["holiday_name"]
    lines.append("NSE now: %s (%s); next open %s" % (state, _when(st["now"]), _when(st["next_open"])))
    rg = res["regime"]
    if rg.get("close") is not None:
        lines.append("NIFTY 50: %s, close %s (%s)" % (rg["trend"], _num(rg["close"]), rg["note"]))
    else:
        lines.append("NIFTY 50: %s" % rg["note"])
    d = res["data"]
    lines.append("Data: %s, delayed, as of %s" % (", ".join(PROVIDER_NAMES.get(x, x) for x in d["providers_used"])
                                                  or "none",
                                                  _when(d["as_of"]) if d.get("as_of") else "unknown"))
    for n in d.get("notes") or []:
        lines.append("  note: %s" % n)
    sc = res["scanned"]
    lines.append("Scanned: %d in the list, %d with data, %d liquid, %d with a setup, %d sized, %d simulated" % (
        sc["universe"], sc["with_data"], sc["liquid"], sc["with_setup"], sc.get("sized", 0), sc["simulated"]))
    lines.append("")
    if res.get("best"):
        lines.append("BEST PICK" + ("  (plan for %s, levels provisional until 09:30)" % _day(hz["session_date"])
                                    if hz.get("next_session_plan") else ""))
        lines.extend(_pick_lines(res["best"], res, True))
    else:
        lines.append("NO PICK: %s" % (res.get("no_pick_reason") or "nothing qualified"))
    alts = res.get("alternatives") or []
    if alts:
        lines.append("")
        lines.append("ALTERNATIVES" if res.get("best") else
                     "CLOSEST CANDIDATES (none is eligible; ranked by average outcome)")
        for p in alts:
            pr = p["probability"]
            du = p["duration"]
            when = du.get("eta_label") if du.get("likely_within_period") and du.get("eta_label") else (
                "unlikely in this period" if not du.get("likely_within_period") else (du.get("label") or "no ETA"))
            lines.append("  #%d %s  %s  ·  %d%% target first%s  ·  %s  ·  R:R %.2f  ·  avg %s R after charges" % (
                p["rank"], p["symbol"], p["setup"]["label"], round(pr["target_first"] * 100),
                " if filled" if pr.get("p_fill") is not None else "", when, p["reward_risk"],
                _fmt_r(p["scores"].get("ev_r_net", p["scores"]["ev_r"]))))
            lines.append("     entry %s (%s)  stop %s  target %s  qty %s  worst case %s incl. charges" % (
                _inr(p["entry"]["price"]), p["entry"]["type"], _inr(p["stop"]["price"]), _inr(p["target"]["price"]),
                _num(p["position"]["qty"], 0), _inr0(p["position"]["max_loss_net"])))
            if not p.get("eligible", True) and p.get("ineligible_reason"):
                lines.append("     %s" % p["ineligible_reason"])
    if res.get("warnings"):
        lines.append("")
        lines.append("Warnings")
        for w in res["warnings"]:
            lines.append("  ! %s" % w)
    lines.append("")
    lines.append(res["disclaimer"])
    return "\n".join(lines)
