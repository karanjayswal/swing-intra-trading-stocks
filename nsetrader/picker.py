"""The stock picker: capital, target %, period and risk in, the best NSE trade plan out (DESIGN.md §1, §5, §6.1).

    pick(capital, target_pct, period, risk_amount=None, risk_pct=None, universe="nifty200", symbols=None,
         top=5, now=None, progress=None, *, events=None, workers=None, min_rr=None, smc_filter=False,
         live_check=None, news=None) -> dict                                       (shape: DESIGN §6.1)
    format_text(result) -> str         the human trade plan the CLI prints
    plan_json(result, pick=None) -> dict / write_plan(result, path, pick=None)
                                       trader/plan.json in trader-exit's shape (+ trader-pick keys)
    parse_period / parse_money / parse_risk / parse_pct   input parsing shared by the CLI and the UI

Everything here glues the other modules together; no market logic is re-implemented:
  data.get_many / index_series   bars (Moneycontrol, then the NSE bhavcopy for daily bars; or $NSETRADER_FIXTURES)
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

Live check (docs/design/livecheck.md §6; nsetrader.livecheck)
  After ranking, the top `top + LIVE_EXTRA` eligible candidates and the first `top` ineligible ones are re-read
  against the session's own 5-minute bars and the live quote (livecheck.check_many with the in-memory series,
  LIVE_BUDGET_S; on Vercel min(LIVE_BUDGET_HOSTED_S, the time left - 10 s)). "invalidated" (its stop, target,
  buy-stop trigger or market buy limit has traded since the plan's start, or the entry idea expired) makes a
  candidate ineligible ("today's prices invalidated it: ..."), so the next eligible one becomes best (a second
  round checks eligible candidates the first round did not reach); "caution" (while the session is live or
  closed) and "no_live_data" add a pick warning. Probabilities, scores, levels, quantities and the order of
  the rest never change. Each Pick carries "live_check" (livecheck.summary) and the result a "live_check"
  block. pick(live_check=None): on, except when $NSETRADER_FIXTURES alone picks the data (like events) or
  $NSETRADER_LIVECHECK=0; True / False force it.

News per pick (docs/design/news.md; nsetrader.newsfeed + nsetrader.gemini)
  The final picks get a compact "news" block: the Economic Times headlines that name the company over the
  last NEWS_DAYS days (count, the latest 3), their sentiment read by Gemini (or the lexicon without a key, with
  the reason) and the engine. One shared fetch of ET's company feeds, one Gemini batch, NEWS_BUDGET_S in all,
  never raises. Clearly bearish news (mean <= NEWS_BEARISH_MEAN with at least 2 bearish headlines, more than
  the bullish ones) adds a pick warning. It never changes a probability, a score or the ranking.
  pick(news=None): on, except under fixtures alone or $NSETRADER_PICK_NEWS=0.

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
from nsetrader import strategies as _strategies

__all__ = ["pick", "format_text", "plan_json", "write_plan", "parse_period", "parse_money", "parse_risk",
           "parse_pct", "parse_side", "PickError", "STAGES", "SIM_TOP", "MIN_P_HIT", "MIN_RR", "STRETCH_P", "SIDES"]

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
LIVE_EXTRA = 3                      # live check: spare eligible candidates so an invalidated best can be replaced
LIVE_BUDGET_S = 25.0                # live check wall-clock budget (livecheck.DEFAULT_BUDGET_S)
LIVE_BUDGET_HOSTED_S = 20.0         # on Vercel: min(this, the time left - 10 s)
HOSTED_CEILING_S = 280.0            # Vercel's 300 s function ceiling, less a margin for the answer
NEWS_DAYS = 7                       # news per pick: ET headlines of the last 7 days
NEWS_LATEST = 3                     # headlines shown per pick
NEWS_SCORE_N = 8                    # newest headlines per pick read for sentiment (one Gemini batch for all)
NEWS_BUDGET_S = 20.0                # news per pick: wall-clock budget for all picks
NEWS_BEARISH_MEAN = -0.25           # "clearly bearish": mean sentiment at or below this ...
NEWS_BEARISH_MIN = 2                # ... with at least this many bearish headlines, more than the bullish ones
PERIODS = {"2d": 2, "1w": 5, "2w": 10, "1m": 21, "3m": 63}
PERIOD_WORDS = {"2d": "2 days", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months"}
CRORE = 1e7
NOTE = "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."
PROVIDER_NAMES = {"moneycontrol": "Moneycontrol", "yahoo": "Yahoo", "nse-bhavcopy": "the NSE bhavcopy",
                  "fixture": "offline fixtures", "nse": "NSE"}
CHARGES_MARK = "charges"            # skip reasons about charges contain this word
SIDES = ("long", "short", "both")   # pick(side=): long (default), intraday shorts only, or both ranked together
SWING_SHORT_REASON = ("Short selling is intraday only: NSE cash-market shares can be sold short only for the day "
                      "(MIS) and must be bought back before the close; a delivery (CNC) short that is not covered "
                      "goes to NSE's auction with a penalty, and this tool uses no F&O or leverage. Choose the "
                      "intraday period for a short, or side long for a swing trade.")

STRATEGY_SETS = ("top5", "classic", "both")
STRATEGY_SET_WORDS = {"top5": "the 5 most reliable researched strategies", "classic": "the classic setups",
                      "both": "the classic setups and the 5 most reliable researched strategies"}

_NOW_LOCK = threading.RLock()


class PickError(ValueError):
    """Bad input (capital, %, period, risk, symbols): the message says what to fix."""


# ------------------------------------------------------------------ input parsing

def parse_side(side, mode=None):
    """"long" (default) | "short" | "both" -> the side; with mode "swing", "short" raises PickError (intraday only)
    and "both" stays "both" (the picker runs long only and warns)."""
    v = str(side if side not in (None, "") else "long").strip().lower()
    v = {"buy": "long", "sell": "short", "longs": "long", "shorts": "short", "all": "both", "long+short": "both",
         "long,short": "both"}.get(v, v)
    if v not in SIDES:
        raise PickError("side must be long, short or both, not %r" % (side,))
    if v == "short" and mode == "swing":
        raise PickError(SWING_SHORT_REASON)
    return v


def parse_strategy_set(value):
    """"top5" (default: the five most reliable strategies of docs/research/swing-strategies.md) | "classic" (the
    classic swing setups of DESIGN §4.6) | "both" -> the set. Swing only; intraday ignores it."""
    v = str(value if value not in (None, "") else "top5").strip().lower().replace(" ", "").replace("-", "")
    v = {"top": "top5", "top5strategies": "top5", "strategies": "top5", "researched": "top5", "setups": "classic",
         "builtin": "classic", "all": "both", "classic+top5": "both"}.get(v, v)
    if v not in STRATEGY_SETS:
        raise PickError("strategies must be top5, classic or both, not %r" % (value,))
    return v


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


def _is_short(c):
    """A candidate (or a Setup) that is a short sale."""
    if isinstance(c, dict):
        return c.get("side") == "short"
    return getattr(c, "side", "long") == "short"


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


_OFF_WORDS = ("0", "off", "false", "no")


def _switch(value, env_name):
    """A pick() switch (live_check, news): an explicit True / False wins; None = on, except when
    $NSETRADER_FIXTURES alone picks the data (offline, like `events`) or $<env_name> is 0 / off."""
    if value is not None:
        return bool(value)
    if (os.environ.get(env_name) or "").strip().lower() in _OFF_WORDS:
        return False
    return not _fixture_only()


def live_check_enabled():
    """(enabled, reason) for the default live check (what pick(live_check=None) does now)."""
    if (os.environ.get("NSETRADER_LIVECHECK") or "").strip().lower() in _OFF_WORDS:
        return False, "turned off by NSETRADER_LIVECHECK=0"
    if _fixture_only():
        return False, "offline fixtures ($NSETRADER_FIXTURES): no live session to check"
    return True, None


def _time_left_budget(t0, default, hosted_cap):
    """A stage budget: `default` locally; on Vercel ($VERCEL) min(hosted_cap, time left - 10 s), never < 0."""
    if os.environ.get("VERCEL"):
        left = HOSTED_CEILING_S - (_time.time() - t0)
        return max(0.0, min(float(hosted_cap), left - 10.0))
    return float(default)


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

def _target_for(entry, pct, side="long"):
    if side == "short":
        return market.round_to_tick(entry * (1.0 - pct / 100.0), "up")      # a short's target rounds UP (closer)
    return market.round_to_tick(entry * (1.0 + pct / 100.0), "down")


def _clamp_stop_short(entry, stop):
    """The intraday [0.3%, 2%] limits for a short's stop ABOVE the entry; a clamped stop rounds UP."""
    lo, hi = 0.003 * entry, 0.02 * entry
    dist = stop - entry
    if dist < lo - 1e-9:
        return market.round_to_tick(entry + lo, "up"), "min"
    if dist > hi + market.tick_size(stop) + 1e-9:
        return market.round_to_tick(entry + hi, "up"), "max"
    return stop, None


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


def _size(capital, entry, stop, target, product, risk_amount, risk_pct, side="long"):
    return costs.size_position(capital, entry, stop, target, product, risk_amount=risk_amount, risk_pct=risk_pct,
                               side=side)


def _plan_setup_short(st, ctx, sym=None):
    """_plan_setup for an intraday short sale: the stop above the entry (0.3%-2%), the target pct% BELOW (rounded
    UP), sized on the sell LIMIT and the stop's BUY limit (costs.order_prices(side="short"))."""
    entry = float(st.entry)
    stop = float(st.stop)
    if not (0 < entry < stop):
        return None, "the setup's stop is not above its entry"
    if ctx["mode"] != "intraday":
        return None, "a short sale is intraday only"
    ser = symbols.series(sym) if sym else None
    if ser and ser not in symbols.SHORTABLE_SERIES:
        return None, ("it trades in NSE's %s series (trade-for-trade): such trades settle by delivery, so it cannot "
                      "be sold short intraday" % ser)
    stop, clamp = _clamp_stop_short(entry, stop)
    clamp_src = "picker" if clamp else None
    if clamp is None and (st.meta or {}).get("stop_clamp"):
        clamp, clamp_src = st.meta["stop_clamp"], "setup"
    pct = ctx["pct"]
    target = _target_for(entry, pct, "short")
    if target >= entry or target <= 0:
        return None, "a %s%% target rounds to the entry price at the NSE tick" % _pct_txt(pct)
    tick = market.tick_size(entry)
    if entry - target < 2 * tick - 1e-9:
        return None, ("a %s%% target is less than two ticks (%s each) below the entry %s"
                      % (_pct_txt(pct), _inr(tick), _inr(entry)))
    orders = costs.order_prices(entry, stop, st.entry_type, side="short")
    if target >= orders["sell_limit"]:
        return None, ("a %s%% target %s is not below the sell limit %s (the entry minus the 0.1%% the order allows), "
                      "so the entry buffer and the %s eat the move" % (_pct_txt(pct), _inr(target),
                                                                     _inr(orders["sell_limit"]), CHARGES_MARK))
    try:
        pos = _size(ctx["capital"], orders["sell_limit"], orders["stop_limit"], target, "MIS",
                    ctx["risk_amount"], ctx["risk_pct"], side="short")
    except ValueError as e:
        return None, str(e)
    if not pos["qty"]:
        return None, pos["skip_reason"]
    if pos["profit_at_target_net"] is None or pos["profit_at_target_net"] <= 0:
        return None, ("at the %s%% target %s the round-trip %s (%s) are larger than the gain, so hitting the "
                      "target would lose about %s" % (_pct_txt(pct), _inr(target), CHARGES_MARK,
                                                      _inr(pos["charges"]["at_target"]["total"]),
                                                      _inr0(-(pos["profit_at_target_net"] or 0))))
    pos["buy_limit"] = None
    pos["sell_limit"] = orders["sell_limit"]
    pos["stop_limit"] = orders["stop_limit"]
    pos["sized_on"] = ("the sell limit %s and the stop's buy limit %s (the worst prices the orders allow)"
                       % (_inr(orders["sell_limit"]), _inr(orders["stop_limit"])))
    return {"setup": st, "entry": entry, "stop": stop, "target": target, "stop_clamp": clamp,
            "stop_clamp_source": clamp_src, "position": pos, "orders": orders, "tick_size": tick, "side": "short"}, None


def _plan_setup(st, ctx, s_daily):
    """A Setup -> (plan dict | None, skip reason | None).

    The size is worked out on the prices the orders really use (costs.order_prices, as trader-budget
    does): the buy LIMIT (entry + 0.1%, or the limit itself for a dip buy) and the stop's limit (0.25%
    under the stop). So the loss at the stop including both legs' charges stays within the budget at
    the worst price the plan allows, and the pick's quantity is the one trader-budget writes before its
    own config caps. A short setup goes to _plan_setup_short."""
    if _is_short(st):
        return _plan_setup_short(st, ctx, getattr(s_daily, "symbol", None))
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
            "stop_clamp_source": clamp_src, "position": pos, "orders": orders, "tick_size": tick, "side": "long"}, None


def _pre_score(plan, ctx, atr_pct, liq):
    st = plan["setup"]
    score = float(st.score)
    factors = {}
    short = _is_short(plan)
    if ctx["regime"]["trend"] == ("up" if short else "down"):
        score *= DOWN_REGIME_FACTOR            # a long in a falling market, or a short in a rising one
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
    if ta is not None and ((ta > plan["target"]) if short else (ta < plan["target"])):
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
        sd = c.get("side", "long")
        sim = simulate.first_passage(m5, entry, stop, target, None, n=N_PATHS, slot_aware=True, side=sd)
        hist = functools.partial(setups.history, index=index, daily=daily)
        an = simulate.analogs(m5, st.id, pct, None, history=hist, side=sd)
        pf = None
        if st.entry_type == "stop":
            # the buy-stop (sell-stop) is only good until the setup's own valid_until (15 minutes after the signal)
            until = market.as_ist(datetime.datetime.fromisoformat(st.valid_until)).strftime("%H:%M")
            pf = simulate.p_fill(m5, entry, slot_aware=True, until=until, side=sd)
        hist_series = m5
        dur_series, dur_analog, dur_start = m5, an, None
    else:
        m5, daily = c["m5"], c["daily"]
        sd = c.get("side", "long")
        start = datetime.datetime.combine(ctx["session_date"], market.ENTRY_START, market.IST)
        sim = simulate.first_passage(m5, entry, stop, target, None, n=N_PATHS, slot_aware=True, start=start, side=sd)
        i_plan = c["plan_bar"]
        hist = functools.partial(setups.history, index=index, end=i_plan)      # plans made before bar i_plan
        an = simulate.analogs(daily, st.id, pct, 1, history=hist, side=sd)
        pf = (simulate.p_fill(m5, entry, slot_aware=True, start=start, side=sd) if st.entry_type == "stop"
              else None)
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
        method += ("; the odds assume the %s has filled: it fills on about %d%% of simulated paths"
                   % ("sell-stop" if _is_short(c) else "buy-stop", round(pf * 100)))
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

def _entry_block_short(c, ctx):
    st = c["setup"]
    e = c["entry"]
    lim = c["orders"]["sell_limit"]
    fb = ctx["flat_by"]
    if ctx["live"]:
        vdt = market.as_ist(datetime.datetime.fromisoformat(st.valid_until))
        valid = _iso(vdt)
        if st.entry_type == "market":
            instr = ("Sell short now with a LIMIT sell at %s (MIS; price about %s, do not chase below the limit); the "
                     "idea expires at %s IST; buy back (cover) by %s" % (_inr(lim), _inr(e), _hm(vdt), fb))
        else:
            instr = ("Sell short below %s (SL sell, MIS: trigger %s, limit %s) before %s IST; buy back (cover) by %s"
                     % (_inr(e), _inr(e), _inr(lim), _hm(vdt), fb))
    else:
        vdt = datetime.datetime.combine(ctx["session_date"], market.ENTRY_END, market.IST)
        valid = _iso(vdt)
        instr = ("Sell short below the lower of the 09:15-09:30 opening-range low and %s (SL sell, MIS: limit 0.1%% "
                 "below the trigger, %s for %s), after 09:30 on %s; entries until 14:30; buy back (cover) by %s"
                 % (_inr(e), _inr(lim), _inr(e), _day(ctx["session_date"]), fb))
    return {"type": st.entry_type, "price": e, "zone": None, "valid_until": valid, "instruction": instr,
            "trigger": (st.meta or {}).get("trigger"), "qty": c["position"]["qty"], "limit": lim, "side": "short"}


def _entry_block(c, ctx):
    if _is_short(c):
        return _entry_block_short(c, ctx)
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
            "trigger": (st.meta or {}).get("trigger"), "qty": qty, "limit": lim, "side": "long"}


def _breakeven(entry, stop, target):
    if stop > entry:                    # a short: +1R is BELOW the entry; rounds DOWN (the farther tick)
        r = stop - entry
        if (entry - target) / r > 1.2:
            return market.round_to_tick(entry - r, "down"), "+1R"
        return market.round_to_tick(entry - (entry - target) / 2.0, "down"), "halfway to the target"
    r = entry - stop
    if (target - entry) / r > 1.2:
        return market.round_to_tick(entry + r, "up"), "+1R"
    return market.round_to_tick(entry + (target - entry) / 2.0, "up"), "halfway to the target"


def _exit_plan_short(c, ctx):
    """The exit plan of an intraday short: ONE SL BUY stop placed right after the short sale fills, modified into
    a LIMIT buy at the target or a marketable LIMIT buy at the flat-by; never two exit orders."""
    st = c["setup"]
    sym = c["symbol"]
    e, s, t = c["entry"], c["stop"], c["target"]
    pos = c["position"]
    qty = pos["qty"]
    be, be_word = _breakeven(e, s, t)
    budget = pos["risk_budget"]
    lim = c["orders"]["sell_limit"]
    slim = c["orders"]["stop_limit"]
    word = "share" if qty == 1 else "shares"
    sess = ctx["session_date"]
    fb = ctx["flat_by"]
    worst = ("Worst case at the stop: about %s including charges if you sell at the limit %s and the stop buys back at "
             "its limit %s (%s%% of your %s risk budget); a gap UP through the stop, or an upper circuit, can lose more"
             % (_inr0(pos["max_loss_net"]), _inr(lim), _inr(slim), _pct_txt(pos["budget_used_pct"]), _inr0(budget)))
    best = ("Best case at the target: about %s profit after charges (%s%% on your %s capital) when you buy back at %s"
            % (_inr0(pos["profit_at_target_net"]), _pct_txt(pos["return_on_capital_pct"]), _inr0(ctx["capital"]),
               _inr(t)))
    time_at = "%s %s" % (sess.isoformat(), fb)
    time_action = ("Buy back (cover) everything by %s IST: modify the stop order into a marketable LIMIT buy (or buy "
                   "at market) for whatever is still short, target or not. An intraday short is never carried "
                   "overnight: one you fail to cover goes to NSE's auction with a penalty" % fb)
    trail_txt = ("When price falls to %s (%s), modify the stop order down to the entry %s; after that trail it above "
                 "the high of the last completed 15-minute bar" % (_inr(be), be_word, _inr(e)))
    tgt_action = ("Buy back (cover) at the target %s: when price gets there, modify the stop order into a LIMIT buy "
                  "at %s for all the shares (one exit order, never two)" % (_inr(t), _inr(t)))
    stop_action = ("Stop: buy back if price trades %s (SL buy order, trigger %s, limit %s), placed right after the "
                   "short sale fills; it is the only exit order" % (_inr(s), _inr(s), _inr(slim)))
    place = ("Right after the short sale fills, place ONE stop-loss order: an SL BUY for all %s %s, trigger %s, limit %s. "
             "It is the only exit order: when price falls to the target %s, modify it into a LIMIT buy at %s. Never "
             "place a separate target buy (if both filled, the second would open a long), and cancel the stop if you "
             "cover any other way" % (_num(qty, 0), word, _inr(s), _inr(slim), _inr(t), _inr(t)))
    if ctx["live"]:
        vdt = market.as_ist(datetime.datetime.fromisoformat(st.valid_until))
        if st.entry_type == "market":
            sell = ("Sell short %s %s of %s (MIS, intraday) now with a LIMIT sell at %s (price about %s); do not chase "
                    "below %s, and skip it after %s IST" % (_num(qty, 0), word, sym, _inr(lim), _inr(e), _inr(lim),
                                                            _hm(vdt)))
        else:
            sell = ("Sell short %s %s of %s (MIS, intraday) only if price trades below %s before %s IST today: an SL "
                    "sell with trigger %s and limit %s; otherwise cancel it and skip the trade"
                    % (_num(qty, 0), word, sym, _inr(e), _hm(vdt), _inr(e), _inr(lim)))
        steps = [sell, place, worst, best, trail_txt, time_action]
    else:
        wait = "On %s wait for the 09:15-09:30 opening range; do not sell before 09:30 IST" % _day(sess)
        sell = ("Sell short %s %s of %s (MIS, intraday) only if price trades below %s (or below the opening-range low, "
                "whichever is lower) between 09:30 and 14:30 IST: an SL sell with its limit 0.1%% below the trigger "
                "(%s for %s); otherwise skip the trade" % (_num(qty, 0), word, sym, _inr(e), _inr(lim), _inr(e)))
        confirm = ("After 09:30 confirm the levels: the entry is the lower of %s and one tick below the 09:15-09:30 low; "
                   "the stop is one tick above the 09:15-09:30 midpoint, kept 0.3%% to 2%% above that entry; then "
                   "re-size so the loss at the stop's buy limit including charges stays within your %s budget (re-run "
                   "the pick after 09:30 for the confirmed numbers)" % (_inr(e), _inr0(budget)))
        steps = [wait, sell, confirm, place, worst, best, trail_txt, time_action]
    for ev in c.get("event_steps") or []:
        steps.insert(1, ev)
    return {"target": {"price": t, "action": tgt_action},
            "stop": {"price": s, "action": stop_action},
            "time_exit": {"at": time_at, "action": time_action},
            "trail": trail_txt,
            "breakeven_at": be,
            "steps": steps}


def _exit_plan(c, ctx):
    if _is_short(c):
        return _exit_plan_short(c, ctx)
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


SHORT_WARNINGS = (
    "Upper-circuit risk: a short loses when the price rises, and if the stock hits its upper price band there may be "
    "no sellers to buy back from, so the stop cannot fill until trading frees up; the loss can exceed the plan.",
    "Not every stock can be shorted intraday: NSE's ASM / GSM / ESM surveillance stocks and the trade-for-trade "
    "series (BE, BZ) cannot (this pack drops BE / BZ but has no live ASM / GSM list), and your broker keeps its own "
    "MIS list. Check NSE's lists (Reports, ASM / GSM / ESM) and your broker before you sell.",
)


def _short_warnings(c, ctx):
    fo = symbols.is_fo(c["symbol"])
    fb = ctx.get("flat_by") or "15:15"
    sess = ctx.get("session_date")
    cas = fo and sess is not None and market.continuous_end(sess, True) < market.CLOSE
    sq = ("15:12 for this stock, which has derivatives and so stops continuous trading at 15:15 while the closing "
          "auction rules run" if cas else "15:25 for this stock")
    out = ["Intraday short (MIS): buy it back by %s IST yourself. Brokers square off MIS positions automatically, "
           "Zerodha at %s, for about ₹50 + GST an order, but may fail in a circuit or an outage; a short that is not "
           "covered before the close becomes a short delivery, which NSE buys in through its auction on T+1 with a "
           "penalty (Zerodha puts it at up to 20%% of the value)." % (fb, sq)]
    out.extend(SHORT_WARNINGS)
    return out


def _pick_warnings(c, ctx):
    st = c["setup"]
    out = []
    sb = c.get("strategy_block")
    if sb and sb.get("verdict") == "unreliable":
        out.append("Strategy record: %s (with the strategy's own stop, %s)." % (sb["label"], sb.get("window") or ""))
    if sb and sb.get("filled"):
        out.append("%s is in the top five only to fill it: on NIFTY 50 it did not beat random entry with the same "
                   "exits (docs/research/swing-strategies.md)." % sb["name"])
    short = _is_short(c)
    rr = (c["target"] - c["entry"]) / (c["entry"] - c["stop"])
    if rr < 1.0:
        out.append("Reward:risk is %.2f, below 1.0: the stop is further away than the target." % rr)
    last = c["last_price"]
    if short and st.entry_type == "stop" and last is not None and c["entry"] < last:
        when = "14:30 IST" if not ctx["live"] else (
            _hm(market.as_ist(datetime.datetime.fromisoformat(st.valid_until))) + " IST")
        pf = c["probability"]["p_fill"]
        out.append("Entry %s is below the last price %s: the short sale only fills if price trades down through it by "
                   "%s%s." % (_inr(c["entry"]), _inr(last), when,
                              " (about %d%% of simulated paths do)" % round(pf * 100) if pf is not None else ""))
    elif not short and st.entry_type == "stop" and last is not None and c["entry"] > last:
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
    if c.get("stop_clamp") and short:
        if c["stop_clamp"] == "min":
            out.append("The chart level was closer than the smallest stop distance allowed (0.3% to 2%), so the stop "
                       "sits at that minimum, a little above the chart level.")
        else:
            out.append("The chart level was farther than the largest stop distance allowed (0.3% to 2%), so the stop "
                       "sits at that maximum, below the chart level: an ordinary bounce toward the chart level can stop "
                       "the short out.")
    elif c.get("stop_clamp"):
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
    if short:
        out.extend(_short_warnings(c, ctx))
    out.extend(c.get("event_warnings") or [])
    out.extend(c.get("data_warnings") or [])
    out.extend(c.get("live_warnings") or [])
    out.extend(c.get("news_warnings") or [])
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
    short = _is_short(c)
    if ta is not None:
        beyond = (ta <= c["target"]) if short else (ta >= c["target"])
        sig.append({"name": "Chart target vs yours",
                    "value": "%s (%s) is %s your target %s" % (_inr(ta), st.ta_basis or "chart level",
                                                                 "above" if ta >= c["target"] else "below",
                                                                 _inr(c["target"])),
                    "ok": beyond})
    sig.append({"name": "Market regime", "value": "NIFTY 50 %s" % ctx["regime"]["trend"],
                "ok": ctx["regime"]["trend"] == ("down" if short else "up")})
    sb = c.get("strategy_block")
    if sb:
        # docs/design/strategies.md: the stock's own record, in the existing checklist (a past count, not a probability)
        sig.append({"name": "Strategy record", "value": "%s%s" % (VERDICT_WORDS.get(sb.get("verdict"), ""),
                                                                 sb.get("summary") or sb.get("label") or "-"),
                    "ok": bool(sb.get("reliable"))})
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
    sb = c.get("strategy_block")
    if sb:
        rr = sb.get("research") or {}
        out.append("Strategy research: #%02d %s is %s of the 5 most reliable of 23 strategies tested on NIFTY 50 since "
                   "%s (%s trades with its own exits, %s won, average %s R after charges; random entry with the same "
                   "exits %s R). The stock's record is a count of past signals, not a probability." % (
                       sb["number"], sb["name"], ("no. %d" % sb["top5_rank"]) if sb.get("top5_rank") else "not one",
                       (rr.get("since") or "2015")[:4], _num(rr.get("trades") or 0, 0), _pct_word(rr.get("win_rate")),
                       _fmt_r(rr.get("avg_r") or 0), _fmt_r(rr.get("random_entry_avg_r") or 0)))
    return out


ZONES_NOTE = ("Zones are guidance for placing the orders: they never change the odds, the size or the ranking. The "
              "stop stays one price, so the size and the worst case stay exact.")


def _zones(c, ctx):
    """The Pick "zones" block (docs/design/shorts-zones.md): the buy zone (a short: the sell zone) from the entry to
    the "do not chase" limit the size was worked out on, and the target zone from your target to the chart's own
    target when that is further out, with a suggested partial exit. Informational only."""
    st = c["setup"]
    short = _is_short(c)
    e, s, t = c["entry"], c["stop"], c["target"]
    lim = c["orders"]["sell_limit" if short else "buy_limit"]
    qty = int(c["position"]["qty"] or 0)
    swing = ctx["mode"] == "swing"
    et = st.entry_type
    if short:
        lo, hi = min(lim, e), max(lim, e)
        label = "Sell zone"
        if et == "stop":
            text = ("Sell short between %s (the trigger: the SL sell fires when price trades there) and %s (its limit). "
                    "Below %s do not chase: the order will not fill and the trade is skipped" % (_inr(e), _inr(lim),
                                                                                               _inr(lim)))
        elif et == "limit":
            text = "Sell short at %s or higher (a LIMIT sell); below it the order waits" % _inr(e)
        else:
            text = ("Sell short from about %s (the planned price) down to %s (the LIMIT sell). Below %s do not chase: "
                    "skip the trade" % (_inr(e), _inr(lim), _inr(lim)))
    else:
        lo, hi = min(e, lim), max(e, lim)
        label = "Buy zone"
        if et == "stop":
            text = ("Buy between %s (the trigger: the SL buy fires when price trades there) and %s (its limit). Above "
                    "%s do not chase: the order will not fill and the trade is skipped" % (_inr(e), _inr(lim), _inr(lim)))
        elif et == "limit":
            text = "Buy at %s or lower (a LIMIT buy); above it the order waits" % _inr(e)
        else:
            text = ("Buy from about %s (the planned price) up to %s (the LIMIT buy). Above %s do not chase: skip the "
                    "trade" % (_inr(e), _inr(lim), _inr(lim)))
    entry_zone = {"low": lo, "high": hi, "label": label, "text": text, "entry_type": et}
    ta = st.ta_target
    beyond = ta is not None and ((ta < t) if short else (ta > t))
    pct = _pct_txt(ctx["pct"])
    sign = "-" if short else "+"
    if beyond:
        tlo, thi = (ta, t) if short else (t, ta)
        ttext = ("From your %s%s%% target %s to the chart's own target %s (%s)" % (sign, pct, _inr(t), _inr(ta),
                                                                                st.ta_basis or "chart level"))
        tlabel = "Target zone"
        kind = "zone"
    else:
        tlo = thi = t
        tlabel = "Target"
        kind = "single"
        if ta is None:
            why = "the chart shows no %s within reach" % ("support below" if short else "resistance above")
        else:
            why = ("the chart's own target %s (%s) is closer than yours" % (_inr(ta), st.ta_basis or "chart level"))
        ttext = "Your %s%s%% target %s, a single price: %s, so there is no target zone" % (sign, pct, _inr(t), why)
    partial = None
    if beyond and qty >= 2:
        q1 = qty // 2
        q2 = qty - q1
        w1 = "share" if q1 == 1 else "shares"
        if swing:
            ptxt = ("Optional partial exit: make the GTT OCO's target leg %s %s at %s; when it fills (the OCO ends), "
                    "place a new GTT OCO for the other %s with its stop at the entry %s and its target at the chart's "
                    "%s, trailing that stop under the previous session's low" % (_num(q1, 0), w1, _inr(t),
                                                                                 _num(q2, 0), _inr(e), _inr(ta)))
        elif short:
            ptxt = ("Optional partial exit: when price falls to %s, first modify the stop order down to the other %s "
                    "shares and to the entry %s, then buy back %s %s with a LIMIT at %s; trail the stop for the rest "
                    "toward the chart's %s above the high of the last completed 15-minute bar; everything is bought "
                    "back by %s IST" % (_inr(t), _num(q2, 0), _inr(e), _num(q1, 0), w1, _inr(t), _inr(ta),
                                        ctx["flat_by"]))
        else:
            ptxt = ("Optional partial exit: when price reaches %s, first modify the stop order down to the other %s "
                    "shares and up to the entry %s, then sell %s %s with a LIMIT at %s; trail the stop for the rest "
                    "toward the chart's %s under the low of the last completed 15-minute bar; everything is out by "
                    "%s IST" % (_inr(t), _num(q2, 0), _inr(e), _num(q1, 0), w1, _inr(t), _inr(ta), ctx["flat_by"]))
        partial = {"qty": q1, "price": t, "rest_qty": q2, "rest_toward": ta, "text": ptxt}
    elif beyond:
        partial = None
    target_zone = {"low": tlo, "high": thi, "label": tlabel, "text": ttext, "kind": kind, "your_target": t,
                   "chart_target": ta, "partial": partial,
                   "partial_note": None if partial else (
                       "One share cannot be split: exit it all at the target" if beyond else
                       "No partial exit: exit it all at your target")}
    return {"side": "short" if short else "long", "entry_zone": entry_zone, "target_zone": target_zone,
            "stop": {"price": s, "text": ("Stop: buy back if price trades %s" % _inr(s)) if short else
                     ("Stop: sell if price trades %s" % _inr(s))},
            "note": ZONES_NOTE}


def _texts(c):
    """Short side-aware texts for the UI (docs/design/shorts-zones.md §4)."""
    st = c["setup"]
    e, s, t = c["entry"], c["stop"], c["target"]
    if _is_short(c):
        entry = ("Sell short below %s" % _inr(e)) if st.entry_type == "stop" else ("Sell short at about %s" % _inr(e))
        return {"side_label": "Short (sell first, buy back later)", "action": "SELL", "entry": entry,
                "target": "Buy back (cover) at the target %s" % _inr(t), "stop": "Stop: buy back if price trades %s" % _inr(s),
                "direction": "profits if the price FALLS"}
    entry = ("Buy above %s" % _inr(e)) if st.entry_type == "stop" else (
        ("Buy on a dip to %s" % _inr(e)) if st.entry_type == "limit" else ("Buy at about %s" % _inr(e)))
    return {"side_label": "Long (buy first, sell later)", "action": "BUY", "entry": entry,
            "target": "Sell at the target %s" % _inr(t), "stop": "Stop: sell if price trades %s" % _inr(s),
            "direction": "profits if the price RISES"}


def _pick_dict(c, rank, ctx):
    st = c["setup"]
    e, s, t = c["entry"], c["stop"], c["target"]
    info = symbols.info(c["symbol"]) or {}
    pos = dict(c["position"])
    pos["charges"] = {k: dict(v) for k, v in pos["charges"].items()}
    dur = c["duration"]
    rr = round((t - e) / (e - s), 2)
    short = _is_short(c)
    orders = {"entry_type": st.entry_type, "trigger": e if st.entry_type == "stop" else None,
              "buy_limit": None if short else c["orders"]["buy_limit"], "stop_trigger": s,
              "stop_limit": c["orders"]["stop_limit"], "target": t, "entry_buffer_pct": c["orders"]["entry_buffer_pct"],
              "stop_limit_gap_pct": c["orders"]["stop_limit_gap_pct"],
              "exit_order": "gtt_oco" if ctx["mode"] == "swing" else (
                  "one SL buy, modified to the target" if short else "one SL sell, modified to the target"),
              "side": "short" if short else "long", "entry_limit": c["orders"]["entry_limit"]}
    if short:
        orders["sell_limit"] = c["orders"]["sell_limit"]
        orders["entry_transaction"] = "SELL"
        orders["exit_transaction"] = "BUY"
    else:
        orders["entry_transaction"] = "BUY"
        orders["exit_transaction"] = "SELL"
    return {
        "rank": rank,
        "side": "short" if short else "long",
        "symbol": c["symbol"], "name": info.get("name"), "industry": info.get("industry"),
        "last_price": _r2(c["last_price"]), "last_time": c["last_time"],
        "setup": {"id": st.id, "label": st.label, "score": int(round(float(st.score))), "style": st.style,
                  "side": "short" if short else "long"},
        "entry": _entry_block(c, ctx),
        "stop": {"price": s, "pct": round((s / e - 1.0) * 100.0, 2), "basis": st.stop_basis},
        "target": {"price": t, "pct": round((t / e - 1.0) * 100.0, 2),
                   "basis": ("your %s%% target (a fall: buy back below the entry)" % _pct_txt(ctx["pct"])) if short
                   else "your %s%% target" % _pct_txt(ctx["pct"]),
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
        "orders": orders,
        "zones": _zones(c, ctx),
        "texts": _texts(c),
        "scores": {"rank_score": round(c["rank_score"], 4), "setup": int(round(float(st.score))),
                   "p_hit": round(c["p_hit"], 4), "ev_r": round(c["ev_r"], 3), "ev_r_net": round(c["ev_r_net"], 3),
                   "liquidity_cr": c.get("liquidity_cr"), "pre_score": c.get("pre_score")},
        "chart": {"interval": "1d" if ctx["mode"] == "swing" else "5m",
                  "levels": {"entry": e, "stop": s, "target": t, "ta_target": st.ta_target}},
        "smc": c.get("smc") or smc.pick_block(None),
        "strategy": c.get("strategy_block"),
        "live_check": c.get("live_summary"),
        "news": c.get("news_block"),
        "plan_meta": {"setup_meta": _jsonable(st.meta), "opening_range": c.get("opening_range"),
                      "signal_bar_end": c.get("signal_bar_end"), "stop_clamp": c.get("stop_clamp"),
                      "stop_clamp_source": c.get("stop_clamp_source"),
                      "provisional": bool((st.meta or {}).get("provisional")),
                      "tick_size": c.get("tick_size"), "tick_ref_close": c.get("tick_ref"),
                      "side": "short" if short else "long"},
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


# ------------------------------------------------------------------ live check (docs/design/livecheck.md §6)

def _plan_for_check(c, ctx, horizon):
    """The livecheck plan of a candidate: its Pick as the result will show it, read by livecheck.plan_from_pick."""
    from nsetrader import livecheck
    with market.tick_reference(c.get("tick_ref")):
        pk = _pick_dict(c, 0, ctx)
    return livecheck.plan_from_pick(pk, {"horizon": horizon, "mode": ctx["mode"]})


def _live_apply(c, res, invalid):
    """Apply one check to a candidate, mechanically (never touches a probability, a score or a level)."""
    from nsetrader import livecheck
    c["live_result"] = res
    c["live_summary"] = livecheck.summary(res)
    c["live_warnings"] = []
    v = res.get("verdict")
    reason = (res.get("reason") or "").strip().rstrip(".")
    if v == "invalidated":
        if c.get("eligible"):
            c["eligible"] = False
            c["ineligible_reason"] = "Not eligible for the best pick: today's prices invalidated it: %s." % reason
            invalid.append((c["symbol"], reason))
        else:
            base = (c.get("ineligible_reason") or "Not eligible for the best pick.").rstrip(". ")
            c["ineligible_reason"] = "%s; today's prices also invalidated it: %s." % (base, reason)
        c["live_invalidated"] = True
    elif v == "caution":
        if res.get("session_state") in ("live", "closed"):
            when = (res.get("as_of") or "")[11:16]
            c["live_warnings"].append("Live check (as of %s IST%s): caution: %s." % (
                when or "?", ", delayed" if res.get("delayed") else "", reason))
    elif v == "no_live_data" and res.get("session_state") in ("live", "closed"):
        # before the open and on holidays the judged session is the one the plan was built on: the badge says
        # so, a warning would only repeat that NSE is shut
        c["live_warnings"].append("Live check skipped: %s." % reason)


def _live_check(elig, inel, top, ctx, horizon, prog, t0):
    """Re-read the leading candidates against today's session (livecheck.check_many, in-memory series, one
    budget for the call). Returns (eligible, ineligible, result block, [(symbol, reason) newly invalidated])."""
    from nsetrader import livecheck
    t_start = _time.time()
    budget = _time_left_budget(t0, LIVE_BUDGET_S, LIVE_BUDGET_HOSTED_S)
    results, invalid = {}, []
    rounds = 0

    def run(pool):
        items = []
        for c in pool:
            try:
                plan = _plan_for_check(c, ctx, horizon)
            except Exception as e:  # noqa: BLE001 (a plan that cannot be read is reported, never fatal)
                c["live_summary"] = None
                c["live_warnings"] = ["Live check skipped: the plan could not be read (%s)." % str(e)[:160]]
                results[c["symbol"]] = None
                continue
            items.append({"symbol": c["symbol"], "plan": plan, "daily": c.get("daily"), "bars": c.get("m5")})
        if not items:
            return
        left = max(0.0, budget - (_time.time() - t_start))

        def cb(done, total, sym):
            prog("Ranking", 0, 1, "Live check %d of %d: %s" % (done, total, sym))
        prog("Ranking", 0, 1, "Live check: re-reading %d candidate%s against today's session"
             % (len(items), "" if len(items) == 1 else "s"))
        out = livecheck.check_many(items, workers=min(6, len(items)), budget_s=left, progress=cb)
        by_sym = {c["symbol"]: c for c in pool}
        for sym, res in out.items():
            c = by_sym.get(sym)
            if c is None or not isinstance(res, dict):
                continue
            results[sym] = res
            _live_apply(c, res, invalid)

    pool = elig[:top + LIVE_EXTRA] + inel[:top]
    if budget >= 1.0:
        rounds += 1
        run(pool)
    moved = [c for c in elig if not c["eligible"]]
    elig = [c for c in elig if c["eligible"]]
    inel = sorted(inel + moved, key=_closest_key)
    # a second round for eligible candidates the first round did not reach, when the leaders were invalidated
    todo = [c for c in elig[:top] if c["symbol"] not in results]
    if todo and moved and budget - (_time.time() - t_start) >= 2.0:
        rounds += 1
        run(todo)
        moved = [c for c in elig if not c["eligible"]]
        elig = [c for c in elig if c["eligible"]]
        inel = sorted(inel + moved, key=_closest_key)
    done = [r for r in results.values() if isinstance(r, dict)]
    counts = {v: sum(1 for r in done if r.get("verdict") == v) for v in livecheck.VERDICTS}
    states = [r.get("session_state") for r in done if r.get("session_state")]
    as_ofs = sorted(r["as_of"] for r in done if r.get("as_of"))
    provs = sorted({r["provider"] for r in done if r.get("provider")})
    state = states[0] if states else livecheck.session_to_judge()[0]
    sdate = next((r.get("session_date") for r in done if r.get("session_date")), None)
    block = {"enabled": True, "checked": len(done), "invalidated": counts["invalidated"], "caution": counts["caution"],
             "no_live_data": counts["no_live_data"], "confirmed": counts["confirmed"], "neutral": counts["neutral"],
             "seconds": round(_time.time() - t_start, 2), "budget_s": round(budget, 1), "rounds": rounds,
             "session_state": state, "session_date": sdate, "as_of": as_ofs[-1] if as_ofs else None,
             "providers": provs, "note": None}
    if budget < 1.0:
        block["reason"] = "out of time: the hosted time budget was used up before the live check"
        block["note"] = "Live check skipped: the hosted time budget was used up before it could run"
        return elig, inel, block, invalid
    what = ("today's 5-minute bars" if state in ("live", "closed") else
            "the last session's 5-minute bars (%s)" % (_day(sdate) if sdate else "?"))
    src = ", ".join(provs) if provs else "no provider"
    note = "Live check: %d pick%s re-read against %s (%s, delayed)%s" % (
        len(done), "" if len(done) == 1 else "s", what, src,
        (" as of %s IST" % as_ofs[-1][11:16]) if as_ofs else "")
    tail = ["%d %s" % (counts[v], v.replace("_", " ")) for v in ("invalidated", "caution", "no_live_data") if counts[v]]
    block["note"] = note + ("; " + ", ".join(tail) if tail else "; none invalidated")
    return elig, inel, block, invalid


def _live_no_pick_reason(invalid, n_qualified):
    sym, why = invalid[0]
    n = len(invalid)
    return ("No pick right now: today's prices invalidated the %s that qualified for the best pick (for example %s: "
            "%s). The closest candidates are listed with their reasons; run the search again for plans on newer bars."
            % ("candidate" if n == 1 else "%d candidates" % n, sym, why))


# ------------------------------------------------------------------ news per pick (docs/design/news.md)

def _start_news(final, ctx, t0):
    """Start reading the final picks' ET headlines in a daemon thread (joined by _finish_news within the budget)."""
    budget = _time_left_budget(t0, NEWS_BUDGET_S, NEWS_BUDGET_S)
    box = {"budget": budget, "t0": _time.time(), "done": False}
    if budget < 2.0:
        box["error"] = "out of time: the hosted time budget was used up before the news check"
        box["done"] = True
        return None, box
    syms = [c["symbol"] for c in final]
    th = threading.Thread(target=_news_work, args=(syms, budget, box), name="pick-news", daemon=True)
    th.start()
    return th, box


def _news_work(syms, budget, box):
    try:
        from concurrent.futures import ThreadPoolExecutor
        from nsetrader import gemini, newsfeed, newsscore
        t_start = _time.time()
        to = max(3.0, min(newsfeed.FETCH_TIMEOUT_S, budget * 0.4))
        try:
            mk = newsfeed.market_items(newsfeed.COMPANY_FEEDS, hours=NEWS_DAYS * 24, timeout=to)
        except Exception as e:  # noqa: BLE001
            mk = {"items": [], "feeds": [], "counts": {}, "notes": ["ET section feeds failed: %s" % e]}
        per = {}

        def one(sym):
            try:
                return sym, newsfeed.company_news(sym, days=NEWS_DAYS, market=mk, timeout=to)
            except Exception as e:  # noqa: BLE001
                return sym, {"available": False, "items": [], "error": str(e)[:200]}
        with ThreadPoolExecutor(max_workers=max(1, min(5, len(syms)))) as ex:
            for sym, cn in ex.map(one, syms):
                per[sym] = cn
        flat, owner = [], []
        for sym in syms:
            name = (per[sym].get("name") or newsscore.company_matcher(sym).name) if per[sym].get("available") else None
            for it in (per[sym].get("items") or [])[:NEWS_SCORE_N]:
                flat.append(dict(it, company=name))
                owner.append(sym)
        left = budget - (_time.time() - t_start)
        if not flat:
            sc = {"engine": "gemini" if gemini.available() else "lexicon",
                  "reason": None if gemini.available() else gemini.status()["reason"], "items": [], "model": None}
        elif gemini.available() and left >= 4.0:
            sc = gemini.score_headlines(flat, context="Headlines from The Economic Times",
                                        about="the company it names", timeout=min(gemini.TIMEOUT_S, left - 1.0))
        else:
            why = gemini.status()["reason"] if not gemini.available() else (
                "time budget used up before Gemini (%.0f s)" % budget)
            sc = gemini.lexicon_scores(flat, why)
        scores = {}
        for sym, it, g in zip(owner, flat, sc.get("items") or []):
            scores.setdefault(sym, []).append((it, g))
        box.update(per=per, scores=scores, engine=sc.get("engine"), engine_reason=sc.get("reason"),
                   model=sc.get("model"), seconds=round(_time.time() - t_start, 2))
    except Exception as e:  # noqa: BLE001 (news is context: it never stops a pick)
        box["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    finally:
        box["done"] = True


def _news_block(sym, cn, scored, engine, engine_reason, model):
    from nsetrader import gemini, newsfeed, newspicks
    if not cn or not cn.get("available"):
        why = (cn or {}).get("error") or "; ".join((cn or {}).get("notes") or []) or "no ET source answered"
        return {"available": False, "source": newsfeed.ET_SOURCE, "days": NEWS_DAYS, "count": 0, "latest": [],
                "reason": gemini.scrub(why)[:240]}
    rows = []
    for it, g in scored:
        rows.append({"title": it.get("title"), "url": it.get("link"),
                     "published": newsfeed.public_item(it).get("published"), "publisher": it.get("publisher"),
                     "sentiment": g.get("sentiment"), "label": g.get("label"), "relevance": g.get("relevance"),
                     "reason": gemini.scrub(g.get("reason") or "")[:200] or None, "engine": g.get("engine")})
    vals = [float(r["sentiment"]) for r in rows if r.get("sentiment") is not None]
    mean = round(sum(vals) / len(vals), 3) if vals else None
    label = None if mean is None else ("bullish" if mean >= 0.125 else "bearish" if mean <= -0.125 else "neutral")
    eng = newspicks._engine_of(*[r.get("engine") for r in rows]) if rows else (engine or "lexicon")
    return {"available": True, "source": newsfeed.ET_SOURCE, "days": NEWS_DAYS, "count": len(cn.get("items") or []),
            "latest": rows[:NEWS_LATEST], "scored": len(rows), "sentiment": mean, "label": label,
            "bullish": sum(1 for r in rows if r.get("label") == "bullish"),
            "bearish": sum(1 for r in rows if r.get("label") == "bearish"),
            "neutral": sum(1 for r in rows if r.get("label") == "neutral"),
            "engine": eng, "engine_reason": gemini.scrub(engine_reason) if engine_reason else None,
            "model": model if eng in ("gemini", "mixed") else None,
            "note": newspicks._note(eng, gemini.scrub(engine_reason) if engine_reason else None)}


def _finish_news(handle, final, ctx):
    """Join the news thread (within its budget), attach each pick's "news" block and its bearish warning, and
    return the result-level "news" block. Never raises; never changes a probability or the order."""
    from nsetrader import newsfeed
    th, box = handle
    if th is not None:
        th.join(max(0.0, box["budget"] - (_time.time() - box["t0"])))
    secs = round(_time.time() - box["t0"], 2)
    if not box.get("done") or box.get("error") or "per" not in box:
        why = box.get("error") or ("The Economic Times headlines did not arrive within %.0f s" % box["budget"])
        for c in final:
            c["news_block"] = {"available": False, "source": newsfeed.ET_SOURCE, "days": NEWS_DAYS, "count": 0,
                               "latest": [], "reason": why}
        return {"enabled": True, "checked": 0, "seconds": secs, "budget_s": round(box["budget"], 1),
                "reason": why, "note_line": "News per pick not read: %s" % why}
    bearish = 0
    for c in final:
        sym = c["symbol"]
        blk = _news_block(sym, box["per"].get(sym), box["scores"].get(sym) or [], box.get("engine"),
                          box.get("engine_reason"), box.get("model"))
        c["news_block"] = blk
        if (blk.get("available") and blk.get("sentiment") is not None and blk["sentiment"] <= NEWS_BEARISH_MEAN
                and blk["bearish"] >= NEWS_BEARISH_MIN and blk["bearish"] > blk["bullish"]):
            bearish += 1
            worst = min((r for r in blk["latest"] if r.get("label") == "bearish"),
                        key=lambda r: r.get("sentiment") or 0, default=None)
            eg = (' (e.g. "%s")' % worst["title"][:120]) if worst and worst.get("title") else ""
            c.setdefault("news_warnings", []).append(
                "News check: %d of %d recent Economic Times headlines on %s read bearish (mean %+.2f, %s)%s. News "
                "never changes the odds or the ranking; read them before you buy."
                % (blk["bearish"], blk["scored"], sym, blk["sentiment"],
                   "Gemini" if blk["engine"] in ("gemini", "mixed") else "lexicon", eg))
    eng = box.get("engine") or "lexicon"
    reason = box.get("engine_reason")
    n_av = sum(1 for c in final if (c.get("news_block") or {}).get("available"))
    line = "News: Economic Times headlines of the last %d days read for %d of %d picks (%s%s)" % (
        NEWS_DAYS, n_av, len(final), "Gemini" if eng in ("gemini", "mixed") else "lexicon",
        "; Gemini not used: %s" % reason if reason and eng == "lexicon" else "")
    return {"enabled": True, "checked": n_av, "bearish": bearish, "engine": eng, "engine_reason": reason,
            "seconds": secs, "budget_s": round(box["budget"], 1), "source": newsfeed.ET_SOURCE,
            "days": NEWS_DAYS, "note_line": line}


# ------------------------------------------------------------------ pick()

def pick(capital, target_pct, period, risk_amount=None, risk_pct=None, universe="nifty200", symbols=None,
         top=5, now=None, progress=None, *, events=None, workers=None, min_rr=None, smc_filter=False,
         live_check=None, news=None, side="long", strategy_set=None, order_flow=None):
    """The best NSE trade plan for the inputs; the shape is DESIGN.md §6.1. Raises PickError on bad input.
    order_flow (docs/design/orderflow.md §5): the "order_flow_ideas" block, up to 3 more trade plans built the same
    way from the stocks of the list that money flowed into over the time frame, each with a short take (None = on
    unless offline fixtures or $NSETRADER_PICK_ORDERFLOW=0). It never changes the best pick, the alternatives or a
    probability.
    strategy_set (swing only, docs/design/strategies.md): "top5" (default) runs the five most reliable strategies
    of the swing-strategies research as the setups, "classic" the classic swing setups, "both" all of them.
    min_rr (default MIN_RR = 1.0) is the lowest reward:risk the best pick may have. smc_filter=True: only a
    candidate whose SMC bias is bullish can be the best pick (a preference, not an edge; DESIGN §10.7).
    live_check: re-read the picks against today's session (module docstring; None = on unless offline fixtures
    or $NSETRADER_LIVECHECK=0). news: ET headlines with their sentiment per pick (None = on unless offline
    fixtures or $NSETRADER_PICK_NEWS=0). Neither ever changes a probability. side: "long" (default), "short"
    (intraday short sales only: a swing period raises PickError) or "both" (long and short candidates ranked
    together; with a swing period, long only plus a warning); docs/design/shorts-zones.md."""
    if now is not None:
        nv = now if isinstance(now, str) else _iso(now)
        with _NOW_LOCK:
            old = os.environ.get("NSETRADER_NOW")
            os.environ["NSETRADER_NOW"] = str(nv)
            try:
                return pick(capital, target_pct, period, risk_amount, risk_pct, universe, symbols, top, None,
                            progress, events=events, workers=workers, min_rr=min_rr, smc_filter=smc_filter,
                            live_check=live_check, news=news, side=side, strategy_set=strategy_set,
                            order_flow=order_flow)
            finally:
                if old is None:
                    os.environ.pop("NSETRADER_NOW", None)
                else:
                    os.environ["NSETRADER_NOW"] = old
    return _pick(capital, target_pct, period, risk_amount, risk_pct, universe, symbols, top, progress, events,
                 workers, min_rr, smc_filter=bool(smc_filter), live_check=live_check, news=news, side=side,
                 strategy_set=strategy_set, order_flow=order_flow)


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
          min_rr=None, smc_filter=False, live_check=None, news=None, side="long", strategy_set=None, order_flow=None):
    t0 = _time.time()
    capital, pct, risk_amount, risk_pct = _validate(capital, target_pct, risk_amount, risk_pct)
    min_rr = _validate_rr(min_rr)
    mode, n_sessions, period_label = parse_period(period)
    side = parse_side(side, mode)
    strategy_set = parse_strategy_set(strategy_set)
    warnings = []
    setup_ids, strat_used = None, None
    if mode == "swing":
        setup_ids, strat_used = _swing_setup_ids(strategy_set, warnings)
    eff_side = side
    if mode == "swing" and side == "both":
        eff_side = "long"
        warnings.append("Shorts are intraday only, so this swing search ran long trades only: NSE cash-market shares "
                        "cannot be sold short for delivery (CNC). Choose the intraday period to see short sales too.")
    sides = {"long": ("long",), "short": ("short",), "both": ("long", "short")}[eff_side]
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
    live_on = _switch(live_check, "NSETRADER_LIVECHECK")
    news_on = _switch(news, "NSETRADER_PICK_NEWS")
    flow_on = _switch(order_flow, "NSETRADER_PICK_ORDERFLOW")

    # ---- horizon
    ctx = {"mode": mode, "pct": pct, "capital": capital, "risk_amount": risk_amount, "risk_pct": risk_pct,
           "product": "CNC" if mode == "swing" else "MIS", "sessions": n_sessions, "events": events,
           "live": False, "minutes_left": 375, "min_rr": min_rr, "today": today, "in_session": False,
           "smc_filter": bool(smc_filter), "side": eff_side, "sides": sides, "setup_ids": setup_ids,
           "strategy_set": strat_used}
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
        if "short" in sides:
            warnings.append("Short sales are intraday (MIS) only: sold first and bought back (covered) by %s IST the same "
                            "day. A short profits when the price FALLS: its target is below the entry and its stop "
                            "above. No swing shorts, no F&O, no leverage." % fb)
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
        if eff_side == "short":
            warnings.append("NIFTY 50 is below its 50 and 200-day EMAs: a falling market backs short setups.")
        else:
            warnings.append(regime["note"])
    elif regime["trend"] == "sideways":
        warnings.append(regime["note"])
    elif regime["trend"] == "unknown":
        warnings.append(regime["note"])
    if regime["trend"] == "up" and "short" in sides:
        warnings.append("NIFTY 50 is above its 20, 50 and 200-day EMAs: short setups fail more often in a rising "
                        "market, so short setup scores were lowered by 15%.")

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
            pool = _prerank_intraday(pool, today, eff_side)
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
                found = _live_setups(ser, x["daily"], index, now, today, sides)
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
                    found = setups.detect_swing_at(s, x["i"], index, setup_ids=ctx["setup_ids"])
                    plan_bar = x["i"]
                else:
                    plan_bar = _plan_bar(s, ctx["session_date"])
                    if plan_bar < 0:
                        continue
                    found = []
                    if "long" in sides:
                        found += setups.detect_next_session_at(s, plan_bar, index)
                    if "short" in sides:
                        found += setups.detect_next_session_short_at(s, plan_bar, index)
                    if len(sides) > 1:
                        found.sort(key=lambda x: (-x.score, x.id))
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
    scanned["by_side"] = {sd: sum(1 for c in cands if c.get("side", "long") == sd) for sd in sides}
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
    # ---- the researched strategy's past record on this stock (descriptive; never changes a probability or the
    # ranking, docs/design/strategies.md)
    for c in done:
        c["strategy_block"] = _strategy_block(c, ctx)

    # ---- ranking
    prog("Ranking", 0, 1, "Ranking %d candidates" % len(done))
    for c in done:
        c["rank_score"] = _rank_score(c)
        c["eligible"], c["ineligible_reason"] = _eligibility(c, min_rr, smc_filter=smc_filter)
    elig = sorted([c for c in done if c["eligible"]], key=_eligible_key)
    inel = sorted([c for c in done if not c["eligible"]], key=_closest_key)
    qualified_before = len(elig)
    live_block, live_invalid = None, []
    if live_on and done:
        horizon_for_plan = dict(horizon)
        elig, inel, live_block, live_invalid = _live_check(elig, inel, top, ctx, horizon_for_plan, prog, t0)
    best_c = elig[0] if elig else None
    if best_c is not None:
        final = (elig + inel)[:top]
    else:
        final = inel[:max(1, top - 1)]
    news_thread = _start_news(final, ctx, t0) if (news_on and final) else None
    _attach_events(final, ctx)
    news_block = _finish_news(news_thread, final, ctx) if news_thread is not None else None
    picks = []
    for r, c in enumerate(final):
        with market.tick_reference(c.get("tick_ref")):
            picks.append(_pick_dict(c, r + 1, ctx))
    best = picks[0] if best_c is not None else None
    alternatives = picks[1:] if best_c is not None else picks

    no_pick_reason = None
    p_words = ("in %s" % period_label) if mode == "swing" else (
        "intraday" if ctx["live"] else "intraday on %s" % _day(ctx["session_date"]))
    target_words = {"short": "-%s%% (a fall)", "both": "a %s%% move (up for a long, down for a short)"}.get(
        eff_side, "+%s%%") % _pct_txt(pct)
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
            if live_invalid and qualified_before:
                no_pick_reason = _live_no_pick_reason(live_invalid, qualified_before)
    else:
        no_pick_reason = _no_candidate_reason(scanned, ctx, len(liquid), skip_reasons, budget, sim_errors, p_words)
    data_block = _data_block(used + m5_used, failed, index, len(syms))
    if ctx.get("prerank_note"):
        data_block["notes"].append(ctx["prerank_note"])
    data_block["notes"].extend(ctx.get("notes") or [])
    if not events:
        data_block["notes"].append("Corporate events (results, board meetings, ex-dates) were not checked"
                                   + (" (offline fixtures)" if _fixture_only() else ""))
    if live_block is None:
        why = ("offline fixtures" if _fixture_only() and live_check is None else
               "turned off" if not live_on else "no candidate to check")
        live_block = {"enabled": False, "reason": why, "checked": 0}
    elif live_block.get("note"):
        data_block["notes"].append(live_block["note"])
    if news_block is None:
        news_block = {"enabled": False, "reason": ("offline fixtures" if _fixture_only() and news is None else
                                                   "turned off" if not news_on else "no pick to read news for")}
    elif news_block.get("note_line"):
        data_block["notes"].append(news_block.pop("note_line"))
    inputs = {"capital": capital, "target_pct": pct, "period": str(period), "risk_amount": risk_amount,
              "risk_pct": risk_pct if risk_amount is None else risk_pct, "risk_budget": budget,
              "risk_budget_source": "amount" if risk_amount is not None else "pct",
              "risk_pct_used": risk_pct_used, "universe": uni_name, "symbols": syms if uni_name == "custom" else None,
              "top": top, "min_rr": min_rr, "smc_filter": bool(smc_filter), "live_check": bool(live_on),
              "news": bool(news_on), "side": side, "side_used": eff_side, "strategy_set": strategy_set,
              "strategy_set_used": strat_used, "order_flow": bool(flow_on)}
    if flow_on:
        prog("Ranking", 1, 2, "Order-flow ideas")
        flow_block = _order_flow_ideas(
            dict(capital=capital, target_pct=pct, period=period, risk_amount=risk_amount, risk_pct=risk_pct,
                 events=events, workers=workers, min_rr=min_rr, live_check=live_check, side=eff_side),
            mode, n_sessions, period_label, syms, {p["symbol"] for p in picks}, t0)
    else:
        flow_block = {"enabled": False, "reason": ("offline fixtures" if _fixture_only() and order_flow is None else
                                                    "turned off")}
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
        "strategies": _strategies_result(strat_used, picks, ctx),
        "order_flow_ideas": flow_block,
        "warnings": warnings,
        "live_check": live_block,
        "news": news_block,
        "disclaimer": DISCLAIMER,
        "timing": {"seconds": round(_time.time() - t0, 2)},
    }


def _no_eligible_reason(cands, ctx, min_rr, p_words, target_words):
    """One plain sentence: why no candidate is eligible, the closest one's numbers and what would work."""
    lead = cands[0]
    e, s = lead["entry"], lead["stop"]
    rr = _rr(lead)
    stop_pct = abs(e - s) / e * 100.0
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
        what = {"long": "a long setup", "short": "an intraday short setup",
                "both": "a long or an intraday short setup"}.get(ctx.get("side", "long"), "a long setup")
        return "None of the %d liquid stocks has %s %s right now." % (n_liquid, what, p_words)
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
        c["side"] = plan.get("side", "long")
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


def _live_setups(m5, daily, index, now, today, sides=("long",)):
    """Setups on today's last LIVE_BARS completed 5-minute bars that are still valid now (newest first). sides:
    ("long",), ("short",) or both; a short is dropped the mirrored way (its stop above traded, its sell-stop already
    traded, its market entry ran below the sell limit)."""
    last = _last_complete(m5)
    if last < 0 or m5.date(last) != today:
        return []
    nowe = now.timestamp()
    for j in range(last, max(-1, last - LIVE_BARS), -1):
        if m5.date(j) != today:
            break
        found = []
        if "long" in sides:
            found += setups.detect_intraday_at(m5, j, daily, index)
        if "short" in sides:
            found += setups.detect_intraday_short_at(m5, j, daily, index)
        if len(sides) > 1:
            found.sort(key=lambda x: (-x.score, x.id))
        keep = []
        for st in found:
            if _is_short(st):
                try:
                    vu = market.as_ist(datetime.datetime.fromisoformat(st.valid_until)).timestamp()
                except (TypeError, ValueError):
                    continue
                if vu <= nowe:
                    continue
                later = range(j + 1, last + 1)
                if any(m5.h[k] >= st.stop for k in later):
                    continue                     # its stop above already traded
                if st.entry_type == "stop" and any(m5.l[k] <= st.entry for k in later):
                    continue                     # the sell-stop already traded: a missed fill
                if st.entry_type == "market" and j != last and \
                        m5.c[last] < costs.order_prices(st.entry, st.stop, "market", side="short")["sell_limit"]:
                    continue                     # fell past the sell limit of the market entry
                keep.append(st)
                continue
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


def _prerank_intraday(pool, today, side="long"):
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
        if side in ("short", "both"):
            down = 0.0
            if e20 is not None and e50 is not None:
                down = (c[i] < e20) * 0.5 + (e20 < e50) * 0.5
            s_short = (0.4 * down + 0.25 * min((x["atr_pct"] or 0) / 3.0, 1.0) + 0.25 * min(rv / 2.0, 1.0)
                       + 0.1 * _clip(-gap / 0.02, 0.0, 1.0))
            score = s_short if side == "short" else max(score, s_short)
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
    short = p.get("side") == "short"
    risk = round(abs(e - s), 4)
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
        "created_by": "trader-pick", "symbol": p["symbol"], "side": "sell" if short else "buy", "date": day,
        "setup": "orb" if sid == "orb_breakout" else sid,
        "entry": float(e), "entry_time": entry_time, "entry_bar": entry_bar,
        "interval": "5m" if intraday else "1d", "opening_range": orr,
        "stop": float(s), "stop_rule": "price", "stop_label": "chart stop (%s)" % p["setup"]["label"],
        "target": float(t), "target_r": round(abs(t - e) / risk, 2) if risk > 0 else None,
        "target_label": p["target"]["basis"],
        "risk_per_share": round(risk, 2), "reward_risk": p["reward_risk"], "flat_by": flat_by,
        "stop_detail": "%s, rounded %s to the %s tick" % (p["stop"]["basis"], "up" if short else "down", _inr(tk)),
        "created_at": now.replace(microsecond=0).isoformat(), "note": NOTE,
        "exchange": "NSE", "currency": "INR", "product": pos["product"], "timezone": "IST",
        "tick_size": tk,
        # NSE's tick for the month comes from the previous month-end close (DESIGN §3, §4.2): trader-budget and
        # trader-risk round and check the order prices inside market.tick_reference(tick_ref_close)
        "tick_ref_close": meta.get("tick_ref_close"),
        "target_detail": ("%s x (1 - %s%%) = %s, rounded up to the %s tick" % (
            _inr(e), _pct_txt(pct), _inr(e * (1 - pct / 100.0)), _inr(tk))) if short else (
            "%s x (1 + %s%%) = %s, rounded down to the %s tick" % (
                _inr(e), _pct_txt(pct), _inr(e * (1 + pct / 100.0)), _inr(tk))),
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
        # 2026-12-01 (docs/design/shorts-zones.md): the trade's direction and its zones. A short plan is MIS only:
        # "side" "sell" (the entry order), "direction" "short", "stop" above the entry, "target" below it;
        # trader-budget sizes it (SELL first, then the SL BUY stop), trader-risk allows it only as an intraday
        # MIS short, trader-entry and trader-exit refuse it (they plan longs).
        "direction": "short" if short else "long",
        "entry_limit": (p.get("orders") or {}).get("entry_limit"),
        "stop_limit": (p.get("orders") or {}).get("stop_limit"),
        "zones": p.get("zones"),
    }
    if short and pos["product"] != "MIS":
        raise PickError("a short plan must be intraday (MIS)")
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
    short = p.get("side") == "short"
    head = "%s  %s%s" % (p["symbol"], "SHORT (sell first, buy back by the flat-by)  " if short else "",
                         p.get("name") or "")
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
    ]
    sb = p.get("strategy")
    if sb:
        rr = sb.get("research") or {}
        rows.append(("Strategy", "#%02d %s, %s of the 5 most reliable (NIFTY 50 since %s: %s trades, %s won, "
                                 "average %s R after charges with its own exits)" % (
                                     sb["number"], sb["name"], "no. %d" % sb["top5_rank"] if sb.get("top5_rank") else
                                     "not one", (rr.get("since") or "")[:4], _num(rr.get("trades") or 0, 0),
                                     _pct_word(rr.get("win_rate")), _fmt_r(rr.get("avg_r") or 0))))
        rows.append(("Record here", "%s%s" % (VERDICT_WORDS.get(sb.get("verdict"), ""),
                                              sb.get("summary") or sb.get("label") or "-")))
    rows += [
        ("Duration", "%s%s" % (p["duration"]["label"], (", " + p["duration"]["eta_label"])
                               if p["duration"].get("eta_label") else "")),
        ("Probability", _prob_line(p, hz, mode)),
        ("Average", "%s R before charges, %s R after (1 R = the loss at the stop)" % (
            _fmt_r(p["scores"]["ev_r"]), _fmt_r(p["scores"].get("ev_r_net", p["scores"]["ev_r"])))),
        ("Quantity", ("%s shares sold short = %s at the sell limit %s (%s%% of capital, no leverage), %s" % (
            _num(pos["qty"], 0), _inr(pos["value"]), _inr(pos.get("sell_limit") or p["entry"]["price"]),
            _pct_txt(pos["capital_used_pct"]), pos["product"])) if short else
         ("%s shares = %s at the buy limit %s (%s%% of capital), %s" % (
             _num(pos["qty"], 0), _inr(pos["value"]), _inr(pos.get("buy_limit") or p["entry"]["price"]),
             _pct_txt(pos["capital_used_pct"]), pos["product"]))),
        ("Worst case", "%s at the stop's limit %s including charges = %s%% of your %s risk budget" % (
            _inr0(pos["max_loss_net"]), _inr(pos.get("stop_limit") or p["stop"]["price"]),
            _pct_txt(pos["budget_used_pct"]), _inr0(pos["risk_budget"]))),
        ("Best case", "%s after charges at the target (%s%% on capital)" % (
            _inr0(pos["profit_at_target_net"]), _pct_txt(pos["return_on_capital_pct"]))),
        ("Realistic", "about %s%% %shas even odds in this period" % (_pct_txt(p["realistic_target_pct"]),
                                                                    "(a fall) " if short else "")),
    ]
    zn = p.get("zones") or {}
    if zn.get("entry_zone"):
        ez, tz = zn["entry_zone"], zn.get("target_zone") or {}
        rows.append(("Zones", "%s %s-%s; %s %s%s" % (
            ez["label"], _inr(ez["low"]), _inr(ez["high"]), (tz.get("label") or "Target").lower(),
            _inr(tz.get("low")) if tz.get("low") == tz.get("high") else "%s-%s" % (_inr(tz.get("low")), _inr(tz.get("high"))),
            ("; partial: %s at %s" % (_num(tz["partial"]["qty"], 0), _inr(tz["partial"]["price"])))
            if tz.get("partial") else "")))
    sb = p.get("smc") or {}
    if sb.get("summary"):
        rows.append(("SMC", ("not available" if sb.get("available") is False else "%s%s" % (
            sb.get("bias") or "neutral", ", aligned" if sb.get("aligned") else ""))
            + " (descriptive; it does not change the odds)"))
    lc = p.get("live_check")
    if lc:
        rows.append(("Live check", "%s (%+d)%s%s: %s" % (
            (lc.get("verdict_label") or lc.get("verdict") or "").upper(), int(lc.get("score") or 0),
            (" as of %s IST" % lc["as_of"][11:16]) if lc.get("as_of") else "",
            (", %s%s" % (lc["provider"], " delayed" if lc.get("delayed") else "")) if lc.get("provider") else "",
            lc.get("reason") or "")))
    nb = p.get("news")
    if nb:
        if nb.get("available"):
            txt = "%d Economic Times headline%s in %d days" % (nb.get("count") or 0, "" if nb.get("count") == 1 else "s",
                                                             nb.get("days") or NEWS_DAYS)
            if nb.get("sentiment") is not None:
                txt += ", read %s (%+.2f, %s)" % (nb.get("label"), nb["sentiment"],
                                                  "Gemini" if nb.get("engine") in ("gemini", "mixed") else "lexicon")
            rows.append(("News", txt + "; it never changes the odds"))
        else:
            rows.append(("News", "not read: %s" % (nb.get("reason") or "no source answered")))
    for k, v in rows:
        out.append("  %-12s %s" % (k, v))
    out.append("  %-12s %s" % ("Sizing", pos.get("limit_note") or ""))
    if full and nb and nb.get("latest"):
        out.append("  Headlines")
        for r in nb["latest"]:
            out.append("    - %s (%s%s)" % (r.get("title"), _when(r["published"]) if r.get("published") else "ET",
                                           ", %s %+.2f" % (r.get("label"), r["sentiment"])
                                           if r.get("sentiment") is not None else ""))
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


# ------------------------------------------------------------------ order-flow ideas (docs/design/orderflow.md §5)

ORDER_FLOW_IDEAS_N = 3
ORDER_FLOW_CANDIDATES = 40
ORDER_FLOW_TOP_SECTORS = 5
ORDER_FLOW_BUDGET_S = 150.0          # no ideas when the main pick already took this long (Vercel's 300 s limit)
ORDER_FLOW_NOTE = ("Order-flow ideas are built from the stocks of your list that money flowed into over your time frame "
                   "(NSE delivery data), with the same setups, sizing, simulation and bar as every pick: the odds are "
                   "the simulation's. Choosing them by flow is not a proven edge; it never changes the best pick or a "
                   "probability.")
TAKE_SCHEMA = {"type": "OBJECT", "properties": {"items": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"symbol": {"type": "STRING"}, "take": {"type": "STRING"}},
    "required": ["symbol", "take"]}}}, "required": ["items"]}
TAKE_SYSTEM = ("You sum up NSE (India) trade plans for a reader in one or two short, plain sentences each: what the "
               "chart setup is, what the order flow showed, and the simulated chance already computed. Use ONLY the "
               "numbers given and quote at most two of them. Never say 'will', never promise, never advise buying or "
               "selling, add no price targets of your own, and write numbers plainly without quote marks. If the measured "
               "evidence says flow has no reliable link for this time frame, say the flow is context, not an edge.")


def flow_horizon(mode, sessions):
    """The order-flow window that fits the time frame: 'today' (up to 2 sessions or intraday), '3d' (up to 10),
    '3m' (longer)."""
    if mode != "swing" or sessions <= 2:
        return "today"
    return "3d" if sessions <= 10 else "3m"


def flow_candidates(snap, horizon, universe_syms, exclude=(), n=ORDER_FLOW_CANDIDATES):
    """Stocks of the list that were net bought on delivery over the window (vs the market) with the price agreeing,
    those in the top sectors of that window first, then by buying; at most n."""
    stocks = snap.get("stocks") or {}
    secs = (snap.get("sectors") or {}).get(horizon) or []
    top = {x["sector"] for x in secs[:ORDER_FLOW_TOP_SECTORS] if (x.get("rel_dnet") or 0) > 0}
    rows = []
    for sym in universe_syms:
        st = stocks.get(sym)
        if not st or sym in exclude:
            continue
        w = (st.get("windows") or {}).get(horizon) or {}
        if (w.get("rel_dnet") or 0) <= 0 or (w.get("ret") or 0) < 0:
            continue
        rows.append((st["sector"] in top, w["rel_dnet"], sym))
    rows.sort(key=lambda r: (not r[0], -r[1], r[2]))
    return [r[2] for r in rows[:n]]


def _take_rules(p, fb):
    pr = p.get("probability") or {}
    return ("%s: %s. Order flow over %s: %s of delivered value net bought (%s vs the market)%s. The simulation gives the "
            "target about %d%% before the stop%s." % (
                p["symbol"], p["setup"]["label"], fb["label"].lower(), _pct_word2(fb.get("delivery_net")),
                _pct_word2(fb.get("vs_market")), ("; F&O " + fb["oi_last"]) if fb.get("oi_last") else "",
                round((pr.get("target_first") or 0) * 100), " if the entry fills" if pr.get("conditional_on_fill") else ""))


def _pct_word2(x):
    return "-" if x is None else "%+.1f%%" % (x * 100)


def _takes(ideas, horizon):
    """{symbol: (text, engine)} for the ideas: one Gemini call, the rules text when Gemini is not available."""
    out = {p["symbol"]: (_take_rules(p, p["order_flow"]), "rules") for p in ideas}
    try:
        from nsetrader import gemini, orderflow
        if not gemini.available() or not ideas:
            return out, "rules", ("no GEMINI_API_KEY (or Gemini is off)" if ideas else None)
        ev = (orderflow._evidence_line(horizon) or {}).get("text")
        items = []
        for p in ideas:
            pr, fb = p.get("probability") or {}, p["order_flow"]
            items.append({"symbol": p["symbol"], "setup": p["setup"]["label"], "entry": p["entry"]["price"],
                          "stop": p["stop"]["price"], "target": p["target"]["price"], "target_pct": p["target"]["pct"],
                          "reward_risk": p["reward_risk"], "simulated_target_first": "%d%%" % round((pr.get("target_first") or 0) * 100),
                          "if_entry_fills": bool(pr.get("conditional_on_fill")), "flow_window": fb["label"],
                          "delivery_net": _pct_word2(fb.get("delivery_net")), "vs_market": _pct_word2(fb.get("vs_market")),
                          "fo_oi": fb.get("oi_last"), "flow_reading": (fb.get("reading") or {}).get("text")})
        prompt = ("Trade plans already computed, and what 12 years of NSE data showed about order flow for this time "
                  "frame: %s\n%s\nOne take per symbol." % (ev, json.dumps(items, separators=(",", ":"))))
        obj = gemini.generate_json(prompt, TAKE_SCHEMA, timeout=15.0, system=TAKE_SYSTEM)
        for it in (obj or {}).get("items") or []:
            sym = it.get("symbol") or ""
            sym = sym if sym.endswith(".NS") else sym + ".NS"
            txt = " ".join(str(it.get("take") or "").split()).replace(" will ", " may ")
            txt = re.sub(r"[\"“”']([+\-−]?[\d.,]+%?)[\"“”']", r"\1", txt)[:320]       # 58% not "58%"
            if sym in out and txt:
                out[sym] = (txt, "gemini")
        return out, "gemini", None
    except Exception as exc:  # noqa: BLE001 - the rules text stays
        return out, "rules", "Gemini did not answer (%s)" % str(exc)[:100]


def _pct(x):
    return None if x is None else round(x * 100, 2)


def _order_flow_ideas(args, mode, sessions, period_label, universe_syms, exclude, t0):
    """The result's "order_flow_ideas" block. Never raises; never touches the main picks."""
    if args.get("side") == "short":
        return {"enabled": False, "reason": "order-flow ideas are long trades; this search is for short sales"}
    if _time.time() - t0 > ORDER_FLOW_BUDGET_S:
        return {"enabled": False, "reason": "the main search took %d s, so the ideas were skipped" % (_time.time() - t0)}
    try:
        from nsetrader import orderflow
        snap = orderflow.snapshot()
    except Exception as exc:  # noqa: BLE001
        return {"enabled": False, "reason": "order flow unavailable: %s" % str(exc)[:160]}
    horizon = flow_horizon(mode, sessions)
    label = dict((h, lab) for h, lab, _n in orderflow.HORIZONS)[horizon]
    base = {"enabled": True, "horizon": horizon, "horizon_label": label, "session": snap.get("session"),
            "evidence": orderflow._evidence_line(horizon), "note": ORDER_FLOW_NOTE, "picks": []}
    cands = flow_candidates(snap, horizon, universe_syms, exclude)
    base["candidates"] = cands
    if not cands:
        base["reason"] = ("no stock of your list (outside the picks above) was net bought on delivery over %s with its "
                          "price up" % label.lower())
        return base
    try:
        sub = _pick(args["capital"], args["target_pct"], args["period"], args["risk_amount"], args["risk_pct"], "custom",
                    cands, ORDER_FLOW_IDEAS_N + 2, None, args["events"], args["workers"], args["min_rr"],
                    live_check=args["live_check"], news=False, side="long", strategy_set="both", order_flow=False)
    except PickError as exc:
        base["reason"] = str(exc)
        return base
    except Exception as exc:  # noqa: BLE001 - the main result stands
        base["reason"] = "the ideas could not be built (%s)" % str(exc)[:160]
        return base
    pool = ([sub["best"]] if sub.get("best") else []) + (sub.get("alternatives") or [])
    ideas = [p for p in pool if p.get("eligible")][:ORDER_FLOW_IDEAS_N]
    base["scanned"] = {"candidates": len(cands), "with_setup": (sub.get("scanned") or {}).get("with_setup"),
                       "eligible": sum(1 for p in pool if p.get("eligible"))}
    if not ideas:
        base["reason"] = ("%d stocks money flowed into were checked; %s had a setup today and none cleared the bar "
                          "(positive average after charges, reward:risk and at least a 10%% chance)" % (
                              len(cands), base["scanned"]["with_setup"] or 0))
        return base
    rows = []
    for p in ideas:
        st = snap["stocks"][p["symbol"]]
        w = st["windows"][horizon]
        sec = next((x for x in snap["sectors"][horizon] if x["sector"] == st["sector"]), {})
        p["order_flow"] = {"horizon": horizon, "label": label, "delivery_net": w.get("dnet_pct"),
                           "vs_market": w.get("rel_dnet"), "rank_pct": w.get("rank_pct"), "price_move": w.get("ret"),
                           "sector": st["sector"], "sector_rank": sec.get("rank"),
                           "sectors": len(snap["sectors"][horizon]), "oi_last": orderflow.OI_WORDS.get(st.get("oi_last")),
                           "deliv_pct_3m": st.get("deliv_pct_3m")}
        rows.append(dict(st, **{"sector_rank_%s" % h: next((x["rank"] for x in snap["sectors"][h]
                                                             if x["sector"] == st["sector"]), None)
                                for h, _l, _n in orderflow.HORIZONS}))
    readings, r_engine, _why = orderflow._readings(rows)
    for p in ideas:
        p["order_flow"]["reading"] = (readings.get(p["symbol"]) or {}).get(horizon)
    takes, engine, why = _takes(ideas, horizon)
    for k, p in enumerate(ideas):
        p["rank"] = k + 1
        p["take"] = {"text": takes[p["symbol"]][0], "engine": takes[p["symbol"]][1],
                     "note": "A summary of the numbers above by %s, not advice and not a forecast." % (
                         "Gemini" if takes[p["symbol"]][1] == "gemini" else "rules (no Gemini)")}
    base.update(picks=ideas, engine=engine, engine_reason=why, reading_engine=r_engine)
    return base


# ------------------------------------------------------------------ researched strategies (docs/design/strategies.md)

def _swing_setup_ids(strategy_set, warnings):
    """(setup_ids for setups.detect_swing_at, the set used). Without the research file "top5" falls back to the
    classic setups with a warning."""
    top = _strategies.top5()
    ids = [setups.strategy_setup_id(k) for k in top]
    if strategy_set == "classic":
        return None, "classic"
    if not ids:
        warnings.append("The strategy research file (nsetrader/data/strategy_research.json) is missing, so this "
                        "search used the classic setups.")
        return None, "classic"
    if strategy_set == "top5":
        return ids, "top5"
    return list(setups.SWING_DETECTORS) + ids, "both"


VERDICT_WORDS = {"reliable": "RELIABLE: ", "unreliable": "NOT RELIABLE: ", "too_few": "TOO FEW TO JUDGE: ",
                 "no_record": "NO RECORD: "}


def _pct_word(x):
    return "-" if x is None else "%d%%" % round(x * 100)


def _strategy_block(c, ctx):
    st = c["setup"]
    meta = (st.meta or {}).get("strategy") if st.meta else None
    if not meta or ctx["mode"] != "swing":
        return None
    slug = meta["slug"]
    research = _strategies.load_research() or {}
    sdoc = (research.get("strategies") or {}).get(slug) or {}
    pooled = (sdoc.get("pooled") or {}).get("nifty50") or {}
    top = research.get("top5") or []
    rec = _strategies.record_for(slug, c["symbol"], ctx["pct"], ctx["sessions"])
    tg = rec.get("target") or {}
    own = rec.get("own_exits") or {}
    since = (research.get("meta") or {}).get("from")
    window = ("within %d sessions" % tg["sessions_used"]) if tg.get("sessions_used") else ""
    if tg.get("sessions_used") and tg["sessions_used"] != ctx["sessions"]:
        window += " (the research's longest horizon not above your %d)" % ctx["sessions"]
    pct = _pct_txt(ctx["pct"])
    verdict = tg.get("verdict") or ("no_record" if not rec.get("available") else "too_few")
    if not rec.get("available") or not rec.get("in_research", True):
        label = rec.get("label") or "no past record on this stock"
    else:
        label = tg.get("label") or "no past record on this stock"
    summary = None
    if rec.get("available") and not rec.get("in_research", True):
        summary = ("%s. Across the NIFTY 50, +%s%% came before its stop %s in %s of %s signals." % (
            label[0].upper() + label[1:], pct, window, _pct_word(tg.get("nifty50_hit_rate")),
            _num(tg.get("nifty50_n") or 0, 0))) if tg else label
    elif tg.get("n"):
        summary = ("On %s since %s this strategy fired %d times: +%s%% came before its stop %s %d times (%s). "
                   "Across the NIFTY 50: %s of %s signals." % (
                       c["symbol"], _day_year(since) if since else "2015", tg["n"], pct, window, tg["hits"],
                       _pct_word(tg.get("hit_rate")), _pct_word(tg.get("nifty50_hit_rate")),
                       _num(tg.get("nifty50_n") or 0, 0)))
    elif tg:
        summary = ("No past signal of this strategy on %s in the research. Across the NIFTY 50, +%s%% came before "
                   "its stop %s in %s of %s signals." % (c["symbol"], pct, window, _pct_word(tg.get("nifty50_hit_rate")),
                                                        _num(tg.get("nifty50_n") or 0, 0)))
    return {
        "slug": slug, "number": meta["number"], "name": meta["name"], "source": meta["source"],
        "top5_rank": (top.index(slug) + 1) if slug in top else None,
        "research_rank": sdoc.get("rank"), "filled": slug in (research.get("top5_filled") or []),
        "rules": sdoc.get("rules") or [], "exits": meta["exits"], "approx": meta.get("approx") or [],
        "stop_rule": meta.get("stop_rule"), "stop_rule_price": meta.get("stop_rule_price"),
        "research": {"trades": pooled.get("n"), "win_rate": pooled.get("win_rate"), "avg_r": pooled.get("avg_r"),
                     "profit_factor": pooled.get("profit_factor"), "ci95_avg_r": sdoc.get("ci95_avg_r"),
                     "random_entry_avg_r": (sdoc.get("baseline") or {}).get("avg_r"), "edge": sdoc.get("edge"),
                     "qualifies": sdoc.get("qualifies"), "since": since,
                     "to": (research.get("meta") or {}).get("to")},
        "own_exits": own or None,
        "target_record": tg or None,
        "verdict": verdict, "reliable": verdict == "reliable", "label": label, "window": window,
        "summary": summary, "note": _strategies.RECORD_NOTE,
    }


def _strategies_result(strat_used, picks, ctx):
    """The result's "strategies" block: which set ran, the top five with their research numbers, which picks have
    a reliable record on their stock for this target and time frame."""
    if ctx["mode"] != "swing":
        return {"enabled": False, "reason": "intraday: the researched strategies are swing (daily-bar) rules"}
    research = _strategies.load_research() or {}
    top = []
    for k in research.get("top5") or []:
        d = (research.get("strategies") or {}).get(k) or {}
        p = (d.get("pooled") or {}).get("nifty50") or {}
        top.append({"slug": k, "number": d.get("number"), "name": d.get("name"), "source": d.get("source"),
                    "trades": p.get("n"), "win_rate": p.get("win_rate"), "avg_r": p.get("avg_r"),
                    "ci95_avg_r": d.get("ci95_avg_r"), "random_entry_avg_r": (d.get("baseline") or {}).get("avg_r"),
                    "qualifies": d.get("qualifies"), "filled": k in (research.get("top5_filled") or [])})
    reliable = [p["symbol"] for p in picks if (p.get("strategy") or {}).get("reliable")]
    return {"enabled": strat_used in ("top5", "both"), "set": strat_used, "set_label": STRATEGY_SET_WORDS.get(strat_used),
            "top5": top, "reliable_picks": reliable,
            "research": {"built": (research.get("meta") or {}).get("built"), "from": (research.get("meta") or {}).get("from"),
                         "to": (research.get("meta") or {}).get("to"), "report": "docs/research/swing-strategies.md",
                         "source": _strategies.REPO_URL},
            "note": ("Each strategy was backtested with its own exits on today's NIFTY 50 since 2015 and ranked by how "
                     "steady its average result was; a pick's record counts past signals on that stock, it is not a "
                     "probability and never changes the odds or the ranking.")}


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
    sd = inp.get("side_used") or inp.get("side") or "long"
    side_txt = {"long": "", "short": " · side: SHORT (intraday short sales)",
                "both": " · side: long and short"}.get(sd, "")
    tgt = {"short": "-%s%% (a fall)", "both": "±%s%%"}.get(sd, "+%s%%") % _pct_txt(inp["target_pct"])
    lines.append("Capital %s · target %s · max loss %s · min reward:risk %s · universe %s (%d stocks)%s%s" % (
        _inr0(inp["capital"]), tgt, risk, _rr_txt(inp.get("min_rr", MIN_RR)),
        inp["universe"], res["scanned"]["universe"], " · SMC filter on" if inp.get("smc_filter") else "", side_txt))
    sres = res.get("strategies") or {}
    if res["mode"] == "swing" and sres.get("set_label"):
        lines.append("Setups: %s%s" % (sres["set_label"], (" (%s)" % ", ".join(
            "#%02d %s" % (t["number"], t["name"]) for t in sres.get("top5") or [])) if sres.get("enabled") else ""))
        if sres.get("reliable_picks"):
            lines.append("Reliable on their stock for this target and period (past signals, not a probability): %s"
                         % ", ".join(sres["reliable_picks"]))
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
            lines.append("  #%d %s%s  %s  ·  %d%% target first%s  ·  %s  ·  R:R %.2f  ·  avg %s R after charges" % (
                p["rank"], p["symbol"], " SHORT" if p.get("side") == "short" else "", p["setup"]["label"],
                round(pr["target_first"] * 100),
                " if filled" if pr.get("p_fill") is not None else "", when, p["reward_risk"],
                _fmt_r(p["scores"].get("ev_r_net", p["scores"]["ev_r"]))))
            lines.append("     entry %s (%s)  stop %s  target %s  qty %s  worst case %s incl. charges" % (
                _inr(p["entry"]["price"]), p["entry"]["type"], _inr(p["stop"]["price"]), _inr(p["target"]["price"]),
                _num(p["position"]["qty"], 0), _inr0(p["position"]["max_loss_net"])))
            if not p.get("eligible", True) and p.get("ineligible_reason"):
                lines.append("     %s" % p["ineligible_reason"])
            sb = p.get("strategy")
            if sb:
                lines.append("     Strategy record: %s%s" % (VERDICT_WORDS.get(sb.get("verdict"), ""),
                                                           sb.get("summary") or sb.get("label") or "-"))
            lc = p.get("live_check")
            if lc:
                lines.append("     Live check: %s%s: %s" % ((lc.get("verdict_label") or lc.get("verdict") or "").upper(),
                                                         (" as of %s IST" % lc["as_of"][11:16]) if lc.get("as_of")
                                                         else "", (lc.get("reason") or "")[:200]))
    fi = res.get("order_flow_ideas") or {}
    if fi.get("enabled"):
        lines.append("")
        lines.append("ORDER-FLOW IDEAS · stocks money flowed into over %s" % (fi.get("horizon_label") or "").lower())
        if not fi.get("picks"):
            lines.append("  none: %s" % (fi.get("reason") or "nothing qualified"))
        for p in fi.get("picks") or []:
            pr, fb = p["probability"], p["order_flow"]
            lines.append("  %d. %s  %s  ·  %d%% target first%s  ·  R:R %.2f" % (
                p["rank"], p["symbol"], p["setup"]["label"], round(pr["target_first"] * 100),
                " if filled" if pr.get("p_fill") is not None else "", p["reward_risk"]))
            lines.append("     entry %s (%s)  stop %s  target %s  qty %s  worst case %s incl. charges" % (
                _inr(p["entry"]["price"]), p["entry"]["type"], _inr(p["stop"]["price"]), _inr(p["target"]["price"]),
                _num(p["position"]["qty"], 0), _inr0(p["position"]["max_loss_net"])))
            lines.append("     flow: delivery %s (%s vs market) over %s%s; reading %s" % (
                _pct_word2(fb.get("delivery_net")), _pct_word2(fb.get("vs_market")), fb["label"].lower(),
                (", F&O " + fb["oi_last"]) if fb.get("oi_last") else "", (fb.get("reading") or {}).get("text") or "-"))
            lines.append("     take (%s): %s" % (p["take"]["engine"], p["take"]["text"]))
        if fi.get("evidence"):
            lines.append("  measured: %s" % fi["evidence"]["text"])
    if res.get("warnings"):
        lines.append("")
        lines.append("Warnings")
        for w in res["warnings"]:
            lines.append("  ! %s" % w)
    lines.append("")
    lines.append(res["disclaimer"])
    return "\n".join(lines)
