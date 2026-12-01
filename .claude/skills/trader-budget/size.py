#!/usr/bin/env python3
"""Position sizing for trader-budget (NSE India). Standard library plus nsetrader.

Default mode: sizes ONE trade from trader/plan.json (written by trader-exit) to
your budget and your risk (rupees, or % of the budget), with Indian charges
included (nsetrader.costs.size_position), then writes one order to
trader/orders.json in the Zerodha Kite shape (docs/research/brokers-india.md §3):
the entry plus its protective legs. It never places anything: trader-risk
checks the order and trader-broker asks you yes or no.

    python3 size.py                                  # trader/plan.json + trader/config.json
    python3 size.py --write                          # write trader/orders.json
    python3 size.py --risk 30000 --write             # "I can risk ₹30,000" (rupees; "30k", "₹30,000" work)
    python3 size.py --risk 1% --budget 500000        # risk as a % of the budget
    python3 size.py --limit                          # a LIMIT buy at the plan's entry (no buffer)
    python3 size.py --limit 3405.00 --write          # a LIMIT buy at 3,405.00
    python3 size.py --buy-above 2502 --product CNC   # swing: an SL buy that triggers above 2,502.00
    python3 size.py --product CNC --amo --write      # swing: queue the entry as an after-market order
    python3 size.py --quote                          # a fresh delayed quote through nsetrader.data
    python3 size.py --now "2026-11-19 09:36" --json  # pin the clock (IST)

How many shares. Whole shares only (NSE has no fractions). The stop comes from the
plan and is never moved; only the quantity changes:

    shares = the smallest of
      max loss       the largest qty whose loss at the stop's limit price PLUS the
                     charges of both legs is at most your risk budget
                     (--risk, else max_loss_per_trade, else risk_pct, else 1% of the budget)
      position cap   budget x max_position_pct / entry
      max order      max_order / entry
      cash           (budget minus the cash buffer) / entry
                     (and no more than the cash in trader/portfolio.json, if you have one)

The order, per the research (Kite has no bracket orders and API MARKET / SL-M orders
need market protection):
  entry    a marketable LIMIT at the reference price + entry_buffer_pct (0.1%), rounded UP
           to the NSE tick; --limit: a LIMIT at your price; --buy-above / a plan with
           "entry_type": "stop": an SL buy (trigger = the level, limit = + the buffer)
  MIS      stop: an SL sell (trigger = the plan's stop, limit = stop_limit_gap_pct (0.25%)
           lower, rounded DOWN), placed only AFTER the entry fills; target: the stop is
           MODIFIED into a LIMIT sell at the target when the price gets there (one exit
           order, never two); flatten: the stop is modified into a marketable LIMIT by the
           flat-by (market.flat_by: 15:15, 15:05 before 7-Dec-2026)
  CNC      a GTT OCO after the fill: stop leg (trigger, limit) and target leg
The size is worked out on the worst case: the entry's limit price and the stop's limit.

The reference price: a limit order's limit price; otherwise the plan's entry, or a
fresh price (trader/prices.json or --quote, under 15 minutes old; with NSE shut, the
last session's price) if higher, because a price that ran up since the plan means a
bigger loss at the same stop. Zero shares (one share already risks more than your
budget) is a plain refusal: no order is written. So is a reward:risk under
min_reward_risk (the price ran toward the target), a price at or below the stop (the
setup failed) or at or above the target (the move happened), and a plan that has run
out: an intraday plan for another day or past its valid_until time, a swing plan past
its valid_until (an AMO counts from the session it reaches NSE), and a provisional
next-session plan (its levels wait for the 09:15-09:30 opening range: re-run the pick
after 09:30). The order's "plan" block carries the plan's date, valid_until,
hold_until, mode, provisional flag and the budget it was sized with, for trader-risk.

Weights mode (kept from the US pack): split a budget across a list of NSE stocks by
weight, whole shares, CNC, marketable LIMIT buys (no stop: trader-risk blocks them
while require_stop is true).

    python3 size.py --weights RELIANCE.NS=40,TCS.NS=35,M\\&M.NS=25 --prices trader/prices.json
    python3 size.py --targets my-weights.json --budget 200000 --quote --write
"""

import argparse
import contextlib
import datetime
import json
import math
import os
import re
import sys
from decimal import Decimal

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, costs, data, market, symbols  # noqa: E402

# India defaults: the contract's config.example.json. Missing keys fall back to these.
DEFAULTS = {
    "budget": None,
    "currency": "INR",
    "cash_buffer_pct": 10,
    "max_position_pct": 90,
    "max_order": None,
    "min_order": 500,
    "max_loss_per_trade": None,
    "risk_pct": None,
    "max_daily_loss": None,
    "max_trades_per_day": 3,
    "max_orders_per_day": 20,
    "min_reward_risk": 1.0,
    "require_stop": True,
    "no_entries_before": "09:30",
    "no_entries_after": "14:30",
    "flat_by": "15:15",
    "entry_buffer_pct": 0.1,
    "stop_limit_gap_pct": 0.25,
    "stop_order_type": "SL",
    "product": "MIS",
    "fractional": False,
    "broker": "paper",
    "paper": True,
    "blocked": [],
    "allow_options": False,
    "allow_margin": False,
    "allow_short": False,
}
LEGACY_KEYS = {"max_loss_per_trade_usd": "max_loss_per_trade", "max_daily_loss_usd": "max_daily_loss",
               "max_order_usd": "max_order", "min_order_usd": "min_order"}
DEFAULT_RISK_PCT = 1.0
EPS = 1e-9
FRESH_MINUTES = 15
FLATTEN_LEAD_MIN = 10
SETUP_WORDS = {"orb": "opening-range breakout", "orb_breakout": "opening-range breakout", "level": "close above a level",
               "flag": "flag", "bounce": "oversold bounce", "breakout_20d": "20-day breakout",
               "breakout_52w": "52-week-high breakout", "pullback_ema20": "pullback to the 20-day EMA",
               "bull_flag": "bull flag", "squeeze_breakout": "volatility squeeze breakout",
               "oversold_bounce": "oversold bounce", "momentum_turn": "momentum turn", "vwap_reclaim": "VWAP reclaim",
               "pdh_breakout": "previous-day-high breakout", "gap_and_go": "gap and go",
               "next_strong_close": "next-session plan after a strong close",
               "next_nr7_inside": "next-session plan after an NR7 / inside day", "next_trend": "next-session trend plan"}


class SizeError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, from nsetrader.market)

def parse_now(text=None):
    """--now (IST) -> aware IST datetime; no text -> market.now_ist() ($NSETRADER_NOW or the clock)."""
    if not text:
        return market.now_ist().replace(microsecond=0)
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
        raise SizeError("--now wants an IST time like \"2026-11-19 09:36\" (or ...Z for UTC)")


def parse_time(text):
    """An ISO time from a file -> aware IST datetime, or None. A time without an offset is IST."""
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return market.as_ist(dt)


@contextlib.contextmanager
def pinned_clock(now):
    old = os.environ.get("NSETRADER_NOW")
    os.environ["NSETRADER_NOW"] = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("NSETRADER_NOW", None)
        else:
            os.environ["NSETRADER_NOW"] = old


def hhmm(value):
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(value or "").strip())
    if not m:
        return None
    return datetime.time(int(m.group(1)), int(m.group(2)))


# ---------------------------------------------------------------- inputs

def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise SizeError("no %s at %s" % (what, path))
    except json.JSONDecodeError as e:
        raise SizeError("%s is not valid JSON: %s" % (path, e))


def apply_legacy(cfg):
    """The US pack's money-limit names (…_usd) are read as rupees when the India name is absent."""
    cfg = dict(cfg or {})
    notes = []
    for old, new in LEGACY_KEYS.items():
        if old in cfg and new not in cfg:
            cfg[new] = cfg[old]
            notes.append("config: %s is the US pack's name; read as %s in rupees" % (old, new))
    if "capital" in cfg and not cfg.get("budget"):
        cfg["budget"] = cfg["capital"]
    return cfg, notes


def load_config(path):
    """DEFAULTS plus the config file. "_keys" lists what the file itself set ("_file" its path, or None when
    there is no file), so the messages can tell your rule from a default."""
    cfg = dict(DEFAULTS)
    cfg["_file"], cfg["_keys"] = None, []
    if path and os.path.exists(path):
        doc = read_json(path, "config")
        if not isinstance(doc, dict):
            raise SizeError("%s is not a JSON object" % path)
        fixed, _ = apply_legacy(doc)
        cfg.update(fixed)
        cfg["_file"], cfg["_keys"] = path, sorted(fixed)
    return cfg


def user_set(cfg, key):
    """Did the user's config (not a default) set this key? A plain dict (no "_keys") counts as the user's."""
    keys = (cfg or {}).get("_keys")
    if keys is None:
        return (cfg or {}).get(key) is not None
    return key in keys


def no_config_file(cfg):
    return "_keys" in (cfg or {}) and not (cfg or {}).get("_file")


def _f(x):
    if isinstance(x, bool):
        return None
    try:
        if isinstance(x, str):
            return float(x.replace(",", "").replace("₹", "").strip())
        return float(x)
    except (TypeError, ValueError):
        return None


_UNITS = {"k": 1e3, "thousand": 1e3, "l": 1e5, "lac": 1e5, "lakh": 1e5, "lakhs": 1e5, "lacs": 1e5,
          "cr": 1e7, "crore": 1e7, "crores": 1e7}


def parse_inr(text):
    """"30000", "30,000", "₹30,000", "Rs 30000", "Rs. 30,000", "30k", "1.5L", "2 lakh" -> rupees (float)."""
    if text is None:
        return None
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    s = str(text).strip().lower().replace(",", "").replace("₹", "").replace("inr", "")
    s = re.sub(r"^rs\.?\s*", "", s).strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([a-z]*)$", s)
    if not m:
        return None
    mult = 1.0
    if m.group(2):
        if m.group(2) not in _UNITS:
            return None
        mult = _UNITS[m.group(2)]
    return float(m.group(1)) * mult


def parse_risk(text):
    """--risk: "30000" / "₹30,000" / "30k" -> (30000.0, None); "1.5%" -> (None, 1.5)."""
    if text is None:
        return None, None
    s = str(text).strip()
    if s.endswith("%"):
        v = _f(s[:-1])
        if v is None or not 0 < v <= 100:
            raise SizeError("--risk %s: a percentage must be more than 0 and at most 100" % s)
        return None, v
    v = parse_inr(s)
    if v is None or v <= 0:
        raise SizeError("--risk wants rupees (30000, ₹30,000, 30k) or a percent of the budget (1%%), got %r" % text)
    return v, None


def norm(sym):
    try:
        return symbols.normalize(str(sym))
    except ValueError as e:
        raise SizeError(str(e))


def parse_weights(data):
    """Accept a weights file, a {symbol: weight} dict or a list of rows.

    Returns [{"ticker", "name", "weight"}] with weight as a float and ticker as a .NS symbol."""
    if isinstance(data, dict) and "weights" in data:
        data = data["weights"]
    rows = []
    if isinstance(data, dict):
        for t, w in data.items():
            rows.append({"ticker": t, "name": "", "weight": w})
    elif isinstance(data, list):
        for i, r in enumerate(data):
            if not isinstance(r, dict):
                raise SizeError("weights[%d] is not an object" % i)
            t = r.get("ticker") or r.get("symbol")
            w = r.get("weight", r.get("weight_pct", r.get("pct")))
            if not t or w is None:
                raise SizeError("weights[%d] needs a ticker and a weight" % i)
            rows.append({"ticker": t, "name": r.get("name", ""), "weight": w})
    else:
        raise SizeError("weights must be a list or an object")
    out = []
    for r in rows:
        try:
            w = float(r["weight"])
        except (TypeError, ValueError):
            raise SizeError("weight for %s is not a number: %r" % (r["ticker"], r["weight"]))
        out.append({"ticker": norm(r["ticker"]), "name": r["name"] or "", "weight": w})
    return out


def weights_from_arg(text):
    """RELIANCE.NS=40,TCS.NS=35 -> {symbol: weight}"""
    out = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise SizeError("--weights wants SYMBOL=WEIGHT pairs, got %r" % part)
        t, w = part.rsplit("=", 1)
        out[t.strip()] = w.strip()
    return out


def load_prices(path):
    if not path:
        return {}
    doc = read_json(path, "prices")
    prices = doc.get("prices", doc) if isinstance(doc, dict) else {}
    out = {}
    for t, p in prices.items():
        v = _f(p)
        if v is None:
            continue
        try:
            out[symbols.normalize(str(t))] = v
        except ValueError:
            continue
    return out


def price_time(doc, sym):
    """When this symbol's price is from: detail[sym].time (or time_ist), else detail[sym].fetched,
    else the file's as_of."""
    det = ((doc or {}).get("detail") or {}).get(sym) or {}
    for key in ("time", "time_ist", "fetched"):
        t = parse_time(det.get(key))
        if t:
            return t
    return parse_time((doc or {}).get("as_of"))


def fresh_price(doc, sym, now, minutes=FRESH_MINUTES):
    """(price, time, fresh) for sym from a prices.json doc, or (None, None, False)."""
    if not isinstance(doc, dict):
        return None, None, False
    prices = doc.get("prices") or {}
    p = None
    for k, v in prices.items():
        try:
            if symbols.normalize(str(k)) == sym:
                p = _f(v)
                break
        except ValueError:
            continue
    if p is None or p <= 0:
        return None, None, False
    t = price_time(doc, sym)
    if t is None:
        return p, None, False
    age = (now - t).total_seconds()
    return p, t, -60 <= age <= minutes * 60


def quote_doc(sym, now):
    """A prices.json-shaped doc with one fresh delayed quote through nsetrader.data.quote."""
    with pinned_clock(now):
        q = data.quote(sym)
    return {"as_of": q.get("time"), "source": q.get("provider"), "prices": {sym: q["price"]},
            "detail": {sym: {"time": q.get("time"), "source": q.get("provider")}}}


# ---------------------------------------------------------------- money helpers

def tick_up(x):
    return market.round_to_tick(x, "up")


def tick_down(x):
    return market.round_to_tick(x, "down")


def money(x):
    """₹1,000 for whole rupees, ₹894.70 otherwise (Indian grouping)."""
    x = float(x)
    if abs(x - round(x)) < 0.005:
        return market.format_inr(round(x), 0)
    return market.format_inr(x, 2)


def rupees(x):
    return market.format_inr(round(float(x), 2), 2)


def _price(x):
    """3408.5 -> "3408.50" (the US summary keys keep prices as strings)."""
    return "%.2f" % round(float(x) + EPS, 2)


def _num(x):
    x = round(float(x), 2)
    if abs(x - round(x)) < 0.005:
        return str(int(round(x)))
    return "%.2f" % x


def pct1(x):
    """96.94 -> "96.9", 3.0 -> "3"."""
    t = "%.1f" % float(x)
    return t[:-2] if t.endswith(".0") else t


def shares_for(inr, per_share):
    """Whole shares that fit in `inr` at `per_share`, in exact integer paise."""
    u, p = int(round(float(inr) * 100)), int(round(float(per_share) * 100))
    if p <= 0 or u <= 0:
        return 0
    return u // p


def _r2(x):
    return round(float(x) + 0.0, 2)


# ---------------------------------------------------------------- plan mode (the default)

def risk_budget(c, budget, risk_amount=None, risk_pct=None):
    """(rupees, source, words): --risk wins, then max_loss_per_trade, then risk_pct, then 1% of the budget."""
    if risk_amount is not None:
        return float(risk_amount), "amount", "your %s risk (--risk)" % money(risk_amount)
    if risk_pct is not None:
        v = round(budget * risk_pct / 100.0, 2)
        return v, "pct", "%s%% of your %s budget (--risk)" % (_num(risk_pct), money(budget))
    v = _f(c.get("max_loss_per_trade"))
    if v:
        return v, "amount", "your %s max loss per trade" % money(v)
    pct = _f(c.get("risk_pct")) or DEFAULT_RISK_PCT
    v = round(budget * pct / 100.0, 2)
    return v, "pct", "%s%% of your %s budget (risk_pct)" % (_num(pct), money(budget))


def config_cap(c, budget):
    """What trader-risk will hold this trade to (rupees, incl. charges)."""
    v = _f(c.get("max_loss_per_trade"))
    if v:
        return v
    pct = _f(c.get("risk_pct")) or DEFAULT_RISK_PCT
    return round(budget * pct / 100.0, 2)


def session_flat_by(c, plan, day, cfg_label="your config's flat_by"):
    """The flat-by for an intraday trade on `day`: the earliest of the plan's, the config's and
    market.flat_by(day) (15:15; 15:05 before 7-Dec-2026). A later value moves up, with a note."""
    limit = market.flat_by(day)
    eff, notes = limit, []
    for label, val in (("the plan's flat_by", plan.get("flat_by")), (cfg_label, c.get("flat_by"))):
        t = hhmm(val)
        if t is None:
            continue
        if t > market.FLAT_BY:
            raise SizeError("%s %s is later than 15:15 IST: every NSE day trade in this pack is flat by 15:15"
                            % (label, val))
        if t > limit:
            notes.append("%s %s moves up to %s IST: until 4-Dec-2026 stocks with derivatives stop continuous "
                         "trading at 15:15 for the closing auction and brokers square MIS off from 15:05"
                         % (label, val, limit.strftime("%H:%M")))
        elif t < eff:
            eff = t
    return eff, notes


def tick_ref_of(plan):
    """The close NSE fixed this month's tick from (trader-pick's plan["tick_ref_close"]), or None."""
    v = _f(plan.get("tick_ref_close")) if isinstance(plan, dict) else None
    return v if v and v > 0 else None


def size_trade(plan, cfg, budget=None, limit=None, price=None, cash=None, today=None, risk_amount=None,
               risk_pct=None, product=None, buy_above=None, amo=False, now=None):
    """size_trade_at_tick inside the stock's monthly tick reference (market.tick_reference): NSE sets a
    stock's tick for the month from the previous month-end close, so every order price is rounded with the
    larger of the price's tick and that close's tick (a plan without "tick_ref_close" uses the price alone)."""
    ref = tick_ref_of(plan)
    with market.tick_reference(ref):
        s = size_trade_at_tick(plan, cfg, budget, limit, price, cash, today, risk_amount, risk_pct, product,
                               buy_above, amo, now)
    s["tick_ref_close"] = ref
    return s


def size_trade_at_tick(plan, cfg, budget=None, limit=None, price=None, cash=None, today=None, risk_amount=None,
                       risk_pct=None, product=None, buy_above=None, amo=False, now=None):
    """Pure function (no network): one plan + your rules -> the sizing (a dict). qty may be 0.

    limit      the limit price for a plain LIMIT buy (None = a marketable LIMIT at the reference + buffer)
    price      a FRESH latest price; the entry is sized at the higher of it and the plan's entry
    cash       the cash in trader/portfolio.json, if there is one
    today      IST date (YYYY-MM-DD); an intraday plan for another day is refused
    risk_amount / risk_pct   --risk (rupees, or % of the budget)
    product    "MIS" (intraday) or "CNC" (delivery, swing); default the plan's, else the config's, else MIS
    buy_above  an SL buy that triggers at this level (True = at the plan's entry)
    amo        queue a CNC entry as an after-market order"""
    c = dict(DEFAULTS)
    fixed, legacy_notes = apply_legacy(cfg or {})
    c.update(fixed)
    notes = list(legacy_notes)
    if not isinstance(plan, dict):
        raise SizeError("the plan is not a JSON object")
    if not plan.get("symbol"):
        raise SizeError("the plan has no symbol (run trader-exit)")
    sym = norm(plan["symbol"])
    side = str(plan.get("side") or "buy").strip().lower()
    short = side in ("sell", "short") or str(plan.get("direction") or "").lower() == "short"
    if side not in ("buy", "sell", "short"):
        raise SizeError("the plan's side must be buy (a long) or sell (an intraday short), not %r" % side)
    if short and str(plan.get("direction") or "").lower() != "short":
        st_, en_ = _f(plan.get("stop")), _f(plan.get("entry"))
        if st_ is None or en_ is None or st_ <= en_:
            raise SizeError("this pack sizes long (buy) trades only, plus intraday shorts from a short plan "
                            "(\"direction\": \"short\", the stop above the entry); the plan says %r with its stop "
                            "below the entry" % side)
    prod = str(product or plan.get("product") or c.get("product") or "MIS").strip().upper()
    if short:
        if prod != "MIS" or amo or str(plan.get("mode") or "intraday").lower() != "intraday":
            raise SizeError("a short sale is intraday (MIS) only: NSE cash-market shares can be sold short only for "
                            "the day and must be bought back before the close; a delivery (CNC) or swing short is never "
                            "sized here (an uncovered short goes to NSE's auction)")
    if prod in ("NRML", "MTF"):
        raise SizeError("product %s is %s; this pack uses MIS (intraday) or CNC (delivery) with no leverage"
                        % (prod, "F&O" if prod == "NRML" else "margin trading funding"))
    if prod not in ("MIS", "CNC"):
        raise SizeError("product must be MIS (intraday) or CNC (delivery, swing), got %r" % prod)
    if amo and prod != "CNC":
        raise SizeError("an AMO is for a CNC (delivery) entry; an intraday MIS entry waits for 09:30")
    pdate = str(plan.get("date") or "")
    provisional = bool(plan.get("provisional")) or (prod == "MIS" and bool(plan.get("next_session_plan")))
    if provisional:
        if today and pdate and pdate > today:
            raise SizeError("this is a provisional plan for the next session (%s): its entry and stop wait for the "
                            "09:15-09:30 opening range. On that day after 09:30 IST re-run /trader-pick (or "
                            "trader-entry and trader-exit) for confirmed levels, then size that plan" % pdate)
        if now is not None and (not pdate or pdate == now.date().isoformat()) and now.time() < market.ENTRY_START:
            raise SizeError("this next-session plan's levels are provisional and the 09:15-09:30 opening range is not "
                            "complete yet (it is %s IST): after 09:30 re-run /trader-pick (or trader-entry and "
                            "trader-exit) for confirmed levels, then size that plan" % now.strftime("%H:%M"))
        raise SizeError("this next-session plan's levels are provisional (made before the 09:15-09:30 opening range "
                        "of %s was known): re-run /trader-pick (or trader-entry and trader-exit) for levels the "
                        "opening range confirmed, then size that plan" % (pdate or "its session"))
    if today and pdate and pdate != today:
        if prod == "MIS":
            raise SizeError("the plan is for %s and today is %s (IST): make a new plan with trader-exit"
                            % (pdate, today))
        valid = str(plan.get("valid_until") or pdate)
        if valid[:10] < today:
            raise SizeError("the swing plan was for %s (valid until %s) and today is %s (IST): make a new plan"
                            % (pdate, valid[:10], today))
    vu = str(plan.get("valid_until") or "")
    if prod == "MIS" and now is not None and len(vu) > 10:
        vt = parse_time(vu.replace(" ", "T"))
        if vt is not None and now >= vt:
            raise SizeError("the plan's entry idea expired at %s IST on %s (valid_until) and it is %s: make a new plan "
                            "(/trader-pick, or trader-entry and trader-exit)"
                            % (vt.strftime("%H:%M"), vt.date().isoformat(), now.strftime("%H:%M")))
    if prod == "CNC" and amo and (vu or pdate):
        base = now.date() if now is not None else (datetime.date.fromisoformat(today) if today else None)
        if base is not None:
            reach = base if (now is not None and market.is_trading_day(base) and now.time() < market.OPEN) \
                else market.next_trading_day(base)
            valid = (vu or pdate)[:10]
            if reach.isoformat() > valid:
                raise SizeError("an AMO placed now reaches NSE on %s, after the swing plan's valid_until %s: make a "
                                "new plan" % (reach.isoformat(), valid))
    entry_plan, stop_plan, target_plan = _f(plan.get("entry")), _f(plan.get("stop")), _f(plan.get("target"))
    for name, v in (("entry", entry_plan), ("stop", stop_plan), ("target", target_plan)):
        if v is None or v <= 0:
            raise SizeError("the plan needs a positive %s in rupees (run trader-exit); the order needs entry, "
                            "stop and target" % name)
    blocked = set()
    for b in c.get("blocked") or []:
        try:
            blocked.add(symbols.normalize(str(b)))
        except ValueError:
            blocked.add(str(b).upper())
    if sym in blocked:
        raise SizeError("%s is on your blocked list" % sym)

    if budget is None and not _f(c.get("budget")) and _f(plan.get("capital")):
        budget = _f(plan["capital"])
        notes.append(("budget: no trader/config.json, so the plan's capital %s (trader-pick) is used and the "
                      "pack's default rules apply (copy config.example.json to trader/config.json to set yours)"
                      if no_config_file(cfg) else
                      "budget: no budget in trader/config.json, so the plan's capital %s (trader-pick) is used")
                     % money(budget))
    budget = float(budget if budget is not None else (_f(c.get("budget")) or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget (rupees) or set \"budget\" in trader/config.json")
    plan_risk = _f(plan.get("risk_budget"))
    from_plan = False
    if risk_amount is None and risk_pct is None and plan_risk and plan_risk > 0:
        cfg_cap = _f(c.get("max_loss_per_trade"))
        if cfg_cap:
            if abs(cfg_cap - plan_risk) > 0.005:
                notes.append("the plan was sized with a %s risk; this uses your config's %s max loss per trade "
                             "(the limit trader-risk holds you to). Pass --risk %s to use the plan's"
                             % (money(plan_risk), money(cfg_cap), _num(plan_risk)))
        else:
            risk_amount = plan_risk
            from_plan = True
            notes.append("risk: the plan's %s risk budget (trader-pick); no max_loss_per_trade in the config"
                         % money(plan_risk))
    buf_pct = float(c.get("cash_buffer_pct") or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    risk_inr, risk_src, risk_words = risk_budget(c, budget, risk_amount, risk_pct)
    if from_plan:
        risk_words = "the plan's %s risk budget" % money(risk_inr)
    if risk_inr <= 0:
        raise SizeError("the risk budget must be more than zero")
    buffer = _f(c.get("entry_buffer_pct"))
    buffer = 0.1 if buffer is None else buffer
    gap = _f(c.get("stop_limit_gap_pct"))
    gap = 0.25 if gap is None else gap
    if not 0 <= buffer <= 2 or not 0 <= gap <= 5:
        raise SizeError("entry_buffer_pct must be 0 to 2 and stop_limit_gap_pct 0 to 5")
    slm = str(c.get("stop_order_type") or "SL").upper() == "SL-M"
    if short:
        return _size_short_tail(plan, c, cfg, notes, sym, prod, entry_plan, stop_plan, target_plan, budget, risk_inr,
                                risk_src, risk_words, risk_amount, risk_pct, buf_pct, buffer, gap, slm, limit, buy_above,
                                price, cash, today, now, pdate)

    # the entry: what one share can cost (worst) and what we expect to pay
    entry_type = str(plan.get("entry_type") or "").lower()
    if buy_above is None and entry_type == "stop" and limit is None:
        buy_above = True
    if buy_above is None and entry_type == "limit" and limit is None:
        limit = entry_plan
        notes.append("the plan's entry is a limit (buy on a dip): a LIMIT buy at %s" % rupees(tick_up(entry_plan)))
    trigger = None
    if price is not None and price <= tick_down(stop_plan) + EPS:
        raise SizeError("%s last %s is at or below the stop %s: the trade is already stopped out (the setup failed), "
                        "and a stop-loss sell cannot sit under the market. No order. Skip it or make a new plan"
                        % (sym, rupees(price), rupees(tick_down(stop_plan))))
    if price is not None and price >= tick_down(target_plan) - EPS:
        raise SizeError("%s last %s is at or above the target %s: the move has already happened. No order. Skip it "
                        "or make a new plan" % (sym, rupees(price), rupees(tick_down(target_plan))))
    if limit is not None:
        worst = tick_up(limit)
        expected, ref_from, kind = worst, "limit", "limit"
        if price is not None and tick_up(price) < worst:
            notes.append("%s last %s is below your limit %s: a buy LIMIT fills at the best offer, at or under the "
                         "limit" % (sym, rupees(price), rupees(worst)))
    elif buy_above is not None:
        lvl = entry_plan if buy_above is True else float(buy_above)
        trigger = tick_up(lvl)
        worst = tick_up(trigger * (1 + buffer / 100.0))
        if worst <= trigger:
            worst = tick_up(trigger + market.tick_size(trigger))
        expected, ref_from, kind = trigger, "trigger", "buy_above"
        if price is not None and price > worst:
            raise SizeError("%s last %s is already above the buy-above limit %s: the move has happened. Skip it or "
                            "make a new plan" % (sym, rupees(price), rupees(worst)))
    else:
        if price is not None and tick_up(price) > tick_up(entry_plan):
            expected, ref_from = tick_up(price), "price"
        else:
            expected, ref_from = tick_up(entry_plan), "plan"
        worst = tick_up(expected * (1 + buffer / 100.0))
        kind = "marketable"
    stop = tick_down(stop_plan)
    if slm:
        stop_limit = None
        stop_worst = stop
    else:
        stop_limit = tick_down(stop * (1 - gap / 100.0))
        if stop_limit >= stop:
            stop_limit = tick_down(stop - market.tick_size(stop))
        stop_worst = stop_limit
    target = tick_down(target_plan)
    if stop >= expected:
        raise SizeError("the stop %s is not below the entry %s; a long trade needs its stop underneath"
                        % (rupees(stop), rupees(expected)))
    if target <= expected:
        raise SizeError("the target %s is not above the entry %s: the move has already happened. "
                        "Skip it or make a new plan with trader-exit" % (rupees(target), rupees(expected)))
    risk_c = int(round((expected - stop) * 100))
    reward_c = int(round((target - expected) * 100))
    worst_risk = round(worst - stop_worst, 2)

    # money limits (rupees) and the risk limit (with charges, nsetrader.costs)
    cash_buffer = round(budget * buf_pct / 100.0, 2)
    available = budget - cash_buffer
    cash_note = "budget %s minus the %s cash buffer" % (money(budget), money(cash_buffer))
    if cash is not None and cash - cash_buffer < available - 0.005:
        available = cash - cash_buffer
        cash_note = "cash %s in trader/portfolio.json minus the %s buffer" % (money(cash), money(cash_buffer))
    available = max(round(available, 2), 0.0)
    money_limits = []
    cap_pct = _f(c.get("max_position_pct"))
    if cap_pct:
        cap = round(budget * cap_pct / 100.0, 2)
        money_limits.append({"name": "position cap", "inr": cap,
                             "how": "%s%% of %s = %s / %s" % (_num(cap_pct), money(budget), money(cap), rupees(worst))})
    max_order = _f(c.get("max_order"))
    if max_order:
        money_limits.append({"name": "max order", "inr": max_order,
                             "how": "%s / %s" % (money(max_order), rupees(worst))})
    money_limits.append({"name": "cash", "inr": available,
                         "how": "%s = %s / %s" % (cash_note, money(available), rupees(worst))})
    for l in money_limits:
        l["usd"] = l["inr"]
        l["per"] = worst
        l["shares"] = shares_for(l["inr"], worst)
    capital = min(l["inr"] for l in money_limits)
    sized = None
    if capital > 0:
        sized = costs.size_position(capital, worst, stop_worst, target if target > worst else None, prod,
                                    risk_amount=risk_inr)
        q_risk = int(sized["qty_by_risk"])
    else:
        q_risk = int(math.floor(risk_inr / worst_risk))
    limits = [{"name": "max loss", "inr": risk_inr, "usd": risk_inr, "per": worst_risk, "shares": q_risk,
               "how": "%s incl. charges / %s worst-case risk a share" % (money(risk_inr), rupees(worst_risk))}]
    limits += money_limits
    qty = max(0, min(l["shares"] for l in limits))
    bound = [l["name"] for l in limits if l["shares"] == qty]
    for l in limits:
        l["binds"] = l["name"] == bound[0]

    cost = round(qty * worst, 2)
    gross = round(qty * worst_risk, 2)
    chg_stop = chg_target = chg_buy = None
    if qty:
        chg_stop = costs.charges(qty * worst, qty * stop_worst, prod)
        chg_target = costs.charges(qty * worst, qty * target, prod)
        chg_buy = costs.charges(qty * worst, 0, prod)
    loss_net = round(gross + (chg_stop["total"] if chg_stop else 0), 2)
    profit = round(qty * (target - worst), 2) if qty else 0.0
    profit_net = round(profit - (chg_target["total"] if chg_target else 0), 2)
    refusal = None
    if qty == 0:
        if bound[0] == "max loss":
            one = round(worst_risk + costs.charges(worst, stop_worst, prod)["total"], 2)
            refusal = ("one share risks %s (entry limit %s minus the stop's limit %s, plus charges), more than %s. "
                       "No order. Skip this trade, or plan a closer stop with trader-exit."
                       % (rupees(one), rupees(worst), rupees(stop_worst), risk_words))
        else:
            how = [l["how"] for l in limits if l["name"] == bound[0]][0]
            refusal = ("one share of %s costs %s, more than your %s limit (%s). No order."
                       % (sym, rupees(worst), bound[0], how))
    elif _f(c.get("min_reward_risk")) and reward_c < _f(c["min_reward_risk"]) * risk_c - EPS:
        refusal = ("reward:risk %.2f (target %s, entry %s, stop %s) is under your minimum %s, so trader-risk "
                   "would block it. No order. Skip it, or make a new plan with trader-exit."
                   % (reward_c / float(risk_c), rupees(target), rupees(expected), rupees(stop),
                      _num(c["min_reward_risk"])))
    elif cost < float(_f(c.get("min_order")) or 0) - 0.005:
        refusal = ("%d share%s of %s is %s, under your %s minimum order. No order."
                   % (qty, "" if qty == 1 else "s", sym, money(cost), money(c["min_order"])))
    warnings = []
    if risk_inr > budget * costs.BUDGET_WARN_PCT / 100.0 + 0.005:
        warnings.append("your risk budget of %s is %s%% of your %s budget. That is allowed, but it is a lot to lose "
                        "on one trade; many traders risk 1-2%% per trade."
                        % (money(risk_inr), pct1(risk_inr / budget * 100.0), money(budget)))
    if qty and chg_buy and cost + chg_buy["total"] > available + 0.005:
        warnings.append("the shares cost %s and the buy-side charges take that to %s, above the %s you have for it: "
                        "keep about %s extra in the account or buy one share fewer."
                        % (money(cost), money(cost + chg_buy["total"]), money(available),
                           money(cost + chg_buy["total"] - available)))
    cap_risk = config_cap(c, budget)
    if risk_amount is not None or risk_pct is not None:
        if risk_inr > cap_risk + 0.005 and loss_net > cap_risk + 0.005 and not refusal:
            if no_config_file(cfg):
                who = ("with no trader/config.json, trader-risk holds every trade to the default %s (1%% of the "
                       "budget)" % money(cap_risk))
            elif _f(c.get("max_loss_per_trade")):
                who = "trader/config.json holds every trade to %s (max_loss_per_trade)" % money(cap_risk)
            else:
                who = ("trader/config.json has no max_loss_per_trade, so trader-risk holds every trade to %s (risk_pct, "
                       "default 1%% of the budget)" % money(cap_risk))
            warnings.append("you asked to risk %s, but %s: trader-risk will block a loss of %s. If you mean it, %s"
                            "\"max_loss_per_trade\": %s in trader/config.json first"
                            % (money(risk_inr), who, money(loss_net),
                               "copy config.example.json to trader/config.json and set " if no_config_file(cfg)
                               else "set ", _num(risk_inr)))
    day = datetime.date.fromisoformat(pdate) if re.match(r"^\d{4}-\d{2}-\d{2}$", pdate) else (
        datetime.date.fromisoformat(today) if today else market.now_ist().date())
    flat_by = None
    if prod == "MIS":
        fb, fb_notes = session_flat_by(c, plan, day, "your config's flat_by" if user_set(cfg, "flat_by")
                                       else "the default flat_by (none in trader/config.json)")
        flat_by = fb.strftime("%H:%M")
        notes.extend(fb_notes)
    if now is not None and prod == "MIS":
        t = now.time()
        after = hhmm(c.get("no_entries_after")) or market.ENTRY_END
        if now.date() == day and t >= after:
            warnings.append("it is %s IST: trader-risk blocks a new intraday (MIS) entry from %s"
                            % (now.strftime("%H:%M"), after.strftime("%H:%M")))
    return {
        "symbol": sym, "side": "buy", "setup": plan.get("setup", ""), "date": plan.get("date"),
        "entry_time": plan.get("entry_time", ""), "entry_plan": round(entry_plan, 2),
        "entry": worst, "entry_from": ref_from, "entry_expected": expected, "entry_kind": kind,
        "trigger": trigger, "stop": stop, "stop_limit": stop_limit, "stop_worst": stop_worst, "target": target,
        "risk_per_share": worst_risk, "risk_per_share_plan": round(risk_c / 100.0, 2),
        "reward_risk": round(reward_c / float(risk_c), 2),
        "stop_label": plan.get("stop_label", ""), "target_label": plan.get("target_label", ""),
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer, "cash_available": available,
        "risk_budget": round(risk_inr, 2), "risk_budget_source": risk_src, "risk_words": risk_words,
        "max_loss_per_trade_usd": round(risk_inr, 2), "max_loss_per_trade": round(risk_inr, 2),
        "limits": limits, "qty": qty, "bound_by": bound[0],
        "cost": cost, "max_loss": gross, "max_loss_net": loss_net,
        "charges_at_stop": chg_stop["total"] if chg_stop else 0.0,
        "charges_at_target": chg_target["total"] if chg_target else 0.0,
        "buy_charges": chg_buy["total"] if chg_buy else 0.0,
        "profit_at_target": profit, "profit_at_target_net": profit_net,
        "limit_note": limit_note(qty, bound[0], limits, cost, loss_net, risk_inr, budget) if qty else None,
        "flat_by": flat_by, "product": prod, "variety": "amo" if amo else "regular",
        "valid_until": plan.get("valid_until"), "hold_until": plan.get("hold_until"),
        "mode": plan.get("mode") or ("intraday" if prod == "MIS" else "swing"),
        "provisional": bool(plan.get("provisional")), "next_session_plan": bool(plan.get("next_session_plan")),
        "stop_order_type": "SL-M" if slm else "SL",
        "order_type": "limit" if kind in ("limit", "marketable") else "stop_limit",
        "currency": "INR", "exchange": "NSE", "refusal": refusal, "warnings": warnings, "notes": notes,
    }


def _size_short_tail(plan, c, cfg, notes, sym, prod, entry_plan, stop_plan, target_plan, budget, risk_inr, risk_src,
                     risk_words, risk_amount, risk_pct, buf_pct, buffer, gap, slm, limit, buy_above, price, cash, today,
                     now, pdate):
    """size_trade_at_tick for an intraday SHORT plan (docs/design/shorts-zones.md): a SELL entry first (a marketable
    LIMIT sell at the reference - the buffer, a LIMIT sell at your price, or an SL sell below the plan's level),
    then ONE SL BUY stop above (trigger = the stop rounded UP, limit = stop_limit_gap_pct higher, rounded UP). The
    loss from the sell limit up to the stop's buy limit, with both legs' charges (STT on the sale, stamp on the
    buy-back), stays within the risk budget; the sale value is backed by cash (no leverage)."""
    entry_type = str(plan.get("entry_type") or "").lower()
    if buy_above is None and entry_type == "stop" and limit is None:
        buy_above = True                      # the plan's sell-stop: an SL sell below its level
    if buy_above is None and entry_type == "limit" and limit is None:
        limit = entry_plan
    trigger = None
    stop0, tgt0 = tick_up(stop_plan), tick_up(target_plan)
    if price is not None and price >= stop0 - EPS:
        raise SizeError("%s last %s is at or above the stop %s: the short is already stopped out (the setup failed), "
                        "and a stop-loss buy cannot sit above the market. No order. Skip it or make a new plan"
                        % (sym, rupees(price), rupees(stop0)))
    if price is not None and price <= tgt0 + EPS:
        raise SizeError("%s last %s is at or below the short's target %s: the fall has already happened. No order. "
                        "Skip it or make a new plan" % (sym, rupees(price), rupees(tgt0)))
    if limit is not None:
        worst = tick_down(limit)
        expected, ref_from, kind = worst, "limit", "limit"
    elif buy_above is not None:
        lvl = entry_plan if buy_above is True else float(buy_above)
        trigger = tick_down(lvl)
        worst = tick_down(trigger * (1 - buffer / 100.0))
        if worst >= trigger:
            worst = tick_down(trigger - market.tick_size(max(trigger - 1e-6, 0.0)))
        expected, ref_from, kind = trigger, "trigger", "sell_below"
        if price is not None and price < worst:
            raise SizeError("%s last %s is already below the sell-below limit %s: the fall has happened. Skip it or "
                            "make a new plan" % (sym, rupees(price), rupees(worst)))
    else:
        if price is not None and tick_down(price) < tick_down(entry_plan):
            expected, ref_from = tick_down(price), "price"
        else:
            expected, ref_from = tick_down(entry_plan), "plan"
        worst = tick_down(expected * (1 - buffer / 100.0))
        if worst >= expected:
            worst = tick_down(expected - market.tick_size(max(expected - 1e-6, 0.0)))
        kind = "marketable"
    stop = stop0
    if slm:
        stop_limit = None
        stop_worst = stop
    else:
        stop_limit = tick_up(stop * (1 + gap / 100.0))
        if stop_limit <= stop:
            stop_limit = tick_up(stop + market.tick_size(stop))
        stop_worst = stop_limit
    target = tgt0
    if stop <= expected:
        raise SizeError("the stop %s is not above the entry %s; a short needs its stop above" % (rupees(stop),
                                                                                              rupees(expected)))
    if target >= expected:
        raise SizeError("the target %s is not below the entry %s: the fall has already happened. Skip it or make a "
                        "new plan" % (rupees(target), rupees(expected)))
    risk_c = int(round((stop - expected) * 100))
    reward_c = int(round((expected - target) * 100))
    worst_risk = round(stop_worst - worst, 2)
    cash_buffer = round(budget * buf_pct / 100.0, 2)
    available = budget - cash_buffer
    cash_note = "budget %s minus the %s cash buffer" % (money(budget), money(cash_buffer))
    if cash is not None and cash - cash_buffer < available - 0.005:
        available = cash - cash_buffer
        cash_note = "cash %s in trader/portfolio.json minus the %s buffer" % (money(cash), money(cash_buffer))
    available = max(round(available, 2), 0.0)
    money_limits = []
    cap_pct = _f(c.get("max_position_pct"))
    if cap_pct:
        cap = round(budget * cap_pct / 100.0, 2)
        money_limits.append({"name": "position cap", "inr": cap,
                             "how": "%s%% of %s = %s / %s" % (_num(cap_pct), money(budget), money(cap), rupees(worst))})
    max_order = _f(c.get("max_order"))
    if max_order:
        money_limits.append({"name": "max order", "inr": max_order, "how": "%s / %s" % (money(max_order), rupees(worst))})
    money_limits.append({"name": "cash", "inr": available,
                         "how": "%s = %s / %s (the sale is backed by cash: no leverage)" % (cash_note, money(available),
                                                                                         rupees(worst))})
    for l in money_limits:
        l["usd"] = l["inr"]
        l["per"] = worst
        l["shares"] = shares_for(l["inr"], worst)
    capital = min(l["inr"] for l in money_limits)
    if capital > 0:
        sized = costs.size_position(capital, worst, stop_worst, target if target < worst else None, "MIS",
                                    risk_amount=risk_inr, side="short")
        q_risk = int(sized["qty_by_risk"])
    else:
        q_risk = int(math.floor(risk_inr / worst_risk))
    limits = [{"name": "max loss", "inr": risk_inr, "usd": risk_inr, "per": worst_risk, "shares": q_risk,
               "how": "%s incl. charges / %s worst-case risk a share" % (money(risk_inr), rupees(worst_risk))}]
    limits += money_limits
    qty = max(0, min(l["shares"] for l in limits))
    bound = [l["name"] for l in limits if l["shares"] == qty]
    for l in limits:
        l["binds"] = l["name"] == bound[0]
    cost = round(qty * worst, 2)
    gross = round(qty * worst_risk, 2)
    chg_stop = chg_target = chg_sell = None
    if qty:
        chg_stop = costs.charges(qty * stop_worst, qty * worst, prod)          # buy = the cover, sell = the sale
        chg_target = costs.charges(qty * target, qty * worst, prod)
        chg_sell = costs.charges(0, qty * worst, prod)
    loss_net = round(gross + (chg_stop["total"] if chg_stop else 0), 2)
    profit = round(qty * (worst - target), 2) if qty else 0.0
    profit_net = round(profit - (chg_target["total"] if chg_target else 0), 2)
    refusal = None
    if qty == 0:
        if bound[0] == "max loss":
            one = round(worst_risk + costs.charges(stop_worst, worst, prod)["total"], 2)
            refusal = ("one share risks %s (the stop's buy limit %s minus the sell limit %s, plus charges), more than %s. "
                       "No order. Skip this trade, or plan a closer stop." % (rupees(one), rupees(stop_worst),
                                                                             rupees(worst), risk_words))
        else:
            how = [l["how"] for l in limits if l["name"] == bound[0]][0]
            refusal = ("one share of %s sold short is worth %s, more than your %s limit (%s). No order."
                       % (sym, rupees(worst), bound[0], how))
    elif _f(c.get("min_reward_risk")) and reward_c < _f(c["min_reward_risk"]) * risk_c - EPS:
        refusal = ("reward:risk %.2f (target %s, entry %s, stop %s) is under your minimum %s, so trader-risk "
                   "would block it. No order. Skip it, or make a new plan." % (
                       reward_c / float(risk_c), rupees(target), rupees(expected), rupees(stop),
                       _num(c["min_reward_risk"])))
    elif cost < float(_f(c.get("min_order")) or 0) - 0.005:
        refusal = ("%d share%s of %s is %s, under your %s minimum order. No order."
                   % (qty, "" if qty == 1 else "s", sym, money(cost), money(c["min_order"])))
    warnings = []
    if risk_inr > budget * costs.BUDGET_WARN_PCT / 100.0 + 0.005:
        warnings.append("your risk budget of %s is %s%% of your %s budget. That is allowed, but it is a lot to lose "
                        "on one trade; many traders risk 1-2%% per trade."
                        % (money(risk_inr), pct1(risk_inr / budget * 100.0), money(budget)))
    warnings.append("an intraday short: buy it back by the flat-by yourself; a short not covered before the close goes "
                    "to NSE's auction with a penalty, and an upper circuit can stop you from buying back at the stop")
    cap_risk = config_cap(c, budget)
    if (risk_amount is not None or risk_pct is not None) and risk_inr > cap_risk + 0.005 \
            and loss_net > cap_risk + 0.005 and not refusal:
        warnings.append("you asked to risk %s, but trader-risk holds every trade to %s: it will block a loss of %s"
                        % (money(risk_inr), money(cap_risk), money(loss_net)))
    day = datetime.date.fromisoformat(pdate) if re.match(r"^\d{4}-\d{2}-\d{2}$", pdate) else (
        datetime.date.fromisoformat(today) if today else market.now_ist().date())
    fb, fb_notes = session_flat_by(c, plan, day, "your config's flat_by" if user_set(cfg, "flat_by")
                                   else "the default flat_by (none in trader/config.json)")
    flat_by = fb.strftime("%H:%M")
    notes.extend(fb_notes)
    if now is not None:
        after = hhmm(c.get("no_entries_after")) or market.ENTRY_END
        if now.date() == day and now.time() >= after:
            warnings.append("it is %s IST: trader-risk blocks a new intraday (MIS) entry from %s"
                            % (now.strftime("%H:%M"), after.strftime("%H:%M")))
    return {
        "symbol": sym, "side": "sell", "direction": "short", "setup": plan.get("setup", ""), "date": plan.get("date"),
        "entry_time": plan.get("entry_time", ""), "entry_plan": round(entry_plan, 2),
        "entry": worst, "entry_from": ref_from, "entry_expected": expected, "entry_kind": kind,
        "trigger": trigger, "stop": stop, "stop_limit": stop_limit, "stop_worst": stop_worst, "target": target,
        "risk_per_share": worst_risk, "risk_per_share_plan": round(risk_c / 100.0, 2),
        "reward_risk": round(reward_c / float(risk_c), 2),
        "stop_label": plan.get("stop_label", ""), "target_label": plan.get("target_label", ""),
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer, "cash_available": available,
        "risk_budget": round(risk_inr, 2), "risk_budget_source": risk_src, "risk_words": risk_words,
        "max_loss_per_trade_usd": round(risk_inr, 2), "max_loss_per_trade": round(risk_inr, 2),
        "limits": limits, "qty": qty, "bound_by": bound[0],
        "cost": cost, "max_loss": gross, "max_loss_net": loss_net,
        "charges_at_stop": chg_stop["total"] if chg_stop else 0.0,
        "charges_at_target": chg_target["total"] if chg_target else 0.0,
        "buy_charges": 0.0, "sell_charges": chg_sell["total"] if chg_sell else 0.0,
        "profit_at_target": profit, "profit_at_target_net": profit_net,
        "limit_note": limit_note(qty, bound[0], limits, cost, loss_net, risk_inr, budget) if qty else None,
        "flat_by": flat_by, "product": "MIS", "variety": "regular",
        "valid_until": plan.get("valid_until"), "hold_until": plan.get("hold_until"), "mode": "intraday",
        "provisional": bool(plan.get("provisional")), "next_session_plan": bool(plan.get("next_session_plan")),
        "stop_order_type": "SL-M" if slm else "SL",
        "order_type": "limit" if kind in ("limit", "marketable") else "stop_limit",
        "currency": "INR", "exchange": "NSE", "refusal": refusal, "warnings": warnings, "notes": notes,
    }


def limit_note(qty, bound, limits, cost, loss_net, risk_inr, budget):
    """Which limit decided the size, and by how much, in plain words."""
    word = "share" if qty == 1 else "shares"
    by_name = {l["name"]: l for l in limits}
    used = loss_net / risk_inr * 100.0 if risk_inr else 0.0
    if bound == "max loss":
        return ("Your risk budget decided the size: %d %s lose about %s at the stop including charges, %s%% of your %s "
                "risk budget. They cost %s, %s%% of your %s budget." % (qty, word, money(round(loss_net)), pct1(used),
                                                                     money(risk_inr), money(cost),
                                                                     pct1(cost / budget * 100.0), money(budget)))
    lim = by_name[bound]
    words = {"position cap": "position cap", "max order": "max order", "cash": "cash after the buffer"}[bound]
    return ("Your %s of %s decided the size: %d %s cost %s. At the stop they lose about %s including charges, %s%% of "
            "your %s risk budget; the risk budget alone would allow %d shares."
            % (words, money(lim["inr"]), qty, word, money(cost), money(round(loss_net)), pct1(used),
               money(risk_inr), by_name["max loss"]["shares"]))


def tag_for(day, n, role):
    """tr + YYMMDD + 2-digit ticket number + role (e entry, s stop, t target, x flatten, g gtt)."""
    return "tr%s%02d%s" % (day.strftime("%y%m%d"), int(n) % 100, role)


def next_ticket_no(state_path, day):
    """1 + the ticket numbers already used today in trader/state/broker.json (by tag)."""
    try:
        with open(state_path, encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return 1
    pre = "tr" + day.strftime("%y%m%d")
    used = set()
    for r in (st or {}).get("orders", []):
        t = str(r.get("tag") or "")
        if t.startswith(pre) and len(t) >= len(pre) + 2 and t[len(pre):len(pre) + 2].isdigit():
            used.add(int(t[len(pre):len(pre) + 2]))
    return (max(used) + 1) if used else 1


def bracket_order(s, ticket_no=1, today=None):
    """bracket_order_at_tick inside the sizing's monthly tick reference (see size_trade)."""
    with market.tick_reference(s.get("tick_ref_close") if isinstance(s, dict) else None):
        return bracket_order_at_tick(s, ticket_no, today)


def bracket_order_at_tick(s, ticket_no=1, today=None):
    """The one proposed order: the US summary keys (strings), the Kite entry fields, the legs, why and plan.
    `why` and `plan` are notes for trader-risk and trader-broker; they are never sent to Kite."""
    if s["refusal"] or s["qty"] <= 0:
        return None
    if s.get("direction") == "short":
        return _short_order(s, ticket_no, today)
    qty = int(s["qty"])
    code = symbols.nse_code(s["symbol"])
    day = datetime.date.fromisoformat(today) if today else (
        datetime.date.fromisoformat(s["date"]) if s.get("date") else market.now_ist().date())
    prod = s["product"]
    sl_buy = s["entry_kind"] == "buy_above"
    o = {"symbol": s["symbol"], "side": "buy", "qty": str(qty), "type": "stop_limit" if sl_buy else "limit",
         "time_in_force": "day", "limit_price": _price(s["entry"])}
    if sl_buy:
        o["stop_price"] = _price(s["trigger"])
    o.update({"order_class": "bracket", "take_profit_limit_price": _price(s["target"]),
              "stop_loss_stop_price": _price(s["stop"])})
    if s["stop_limit"] is not None:
        o["stop_loss_limit_price"] = _price(s["stop_limit"])
    entry_args = {"mode": "place", "variety": s["variety"], "exchange": "NSE", "tradingsymbol": code,
                  "transaction_type": "BUY", "quantity": qty, "product": prod,
                  "order_type": "SL" if sl_buy else "LIMIT", "price": round(s["entry"], 2)}
    if sl_buy:
        entry_args["trigger_price"] = round(s["trigger"], 2)
    entry_args.update({"validity": "DAY", "tag": tag_for(day, ticket_no, "e")})
    o.update({k: v for k, v in entry_args.items() if k != "mode"})
    o["mode"] = "place"
    o["tool"] = "orders"
    o["legacy_tool"] = "place_order"
    when_entry = "now"
    if s["variety"] == "amo":
        when_entry = "now, as an AMO: Kite sends it to NSE at %s IST on the next session" % (
            "09:15" if sl_buy else "09:00")
    legs = [{"role": "entry", "when": when_entry, "tool": "orders", "legacy_tool": "place_order", "args": entry_args}]
    if prod == "MIS":
        stop_args = {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": code,
                     "transaction_type": "SELL", "quantity": qty, "product": "MIS"}
        if s["stop_order_type"] == "SL-M":
            stop_args.update({"order_type": "SL-M", "trigger_price": round(s["stop"], 2), "market_protection": -1})
        else:
            stop_args.update({"order_type": "SL", "trigger_price": round(s["stop"], 2),
                              "price": round(s["stop_limit"], 2)})
        stop_args.update({"validity": "DAY", "tag": tag_for(day, ticket_no, "s")})
        fb = datetime.datetime.combine(day, hhmm(s["flat_by"]))
        start = (fb - datetime.timedelta(minutes=FLATTEN_LEAD_MIN)).strftime("%H:%M")
        legs += [
            {"role": "stop", "when": "after_entry_fill", "qty_from": "entry.filled_quantity", "tool": "orders",
             "legacy_tool": "place_order", "args": stop_args},
            {"role": "target", "when": "ltp >= %s" % _price(s["target"]), "tool": "orders",
             "legacy_tool": "modify_order",
             "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}", "order_type": "LIMIT",
                      "price": round(s["target"], 2)}},
            {"role": "flatten", "when": "at %s IST (flat by %s IST)" % (start, s["flat_by"]), "tool": "orders",
             "legacy_tool": "modify_order",
             "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}", "order_type": "LIMIT",
                      "price": "{ltp_x_0.995_rounded_down}"}},
        ]
    else:
        tgt_limit = tick_down(s["target"] * (1 - 0.2 / 100.0))
        legs.append({"role": "gtt_oco", "when": "after_entry_fill", "qty_from": "entry.filled_quantity",
                     "tool": "gtt", "legacy_tool": "place_gtt_order",
                     "args": {"mode": "place", "exchange": "NSE", "tradingsymbol": code, "transaction_type": "SELL",
                              "product": "CNC", "trigger_type": "two-leg", "last_price": "{ltp}",
                              "lower_trigger_value": round(s["stop"], 2), "lower_quantity": qty,
                              "lower_limit_price": round(s["stop_worst"], 2),
                              "upper_trigger_value": round(s["target"], 2), "upper_quantity": qty,
                              "upper_limit_price": round(tgt_limit, 2)}})
    o["legs"] = legs
    o["broker"] = "kite"
    o["currency"] = "INR"
    o["style"] = "intraday" if prod == "MIS" else "swing"
    o["flat_by"] = s["flat_by"]
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or ("day trade" if prod == "MIS" else "swing trade"))
    bound_words = {"max loss": s["risk_words"], "position cap": "position cap", "max order": "max order",
                   "cash": "cash after the buffer"}[s["bound_by"]]
    o["why"] = ("%s on %s: %d shares %s, bound by %s (%d x %s = %s at the stop's limit + %s charges = %s)"
                % (setup, s["symbol"], qty, prod, bound_words, qty, rupees(s["risk_per_share"]), money(s["max_loss"]),
                   money(s["charges_at_stop"]), money(s["max_loss_net"])))
    o["plan"] = {"entry": s["entry_expected"], "entry_limit": s["entry"], "stop": s["stop"],
                 "stop_limit": s["stop_limit"], "target": s["target"], "risk_per_share": s["risk_per_share"],
                 "risk_per_share_plan": s["risk_per_share_plan"], "max_loss": s["max_loss"],
                 "max_loss_net": s["max_loss_net"], "charges_at_stop": s["charges_at_stop"],
                 "profit_at_target_net": s["profit_at_target_net"], "risk_budget": s["risk_budget"],
                 "risk_budget_source": s["risk_budget_source"], "setup": s["setup"], "entry_time": s["entry_time"],
                 "flat_by": s["flat_by"], "product": prod, "date": s["date"], "reward_risk": s["reward_risk"],
                 "valid_until": s.get("valid_until"), "hold_until": s.get("hold_until"), "mode": s.get("mode"),
                 "provisional": s.get("provisional", False), "next_session_plan": s.get("next_session_plan", False),
                 "budget": s["budget"]}
    if s.get("tick_ref_close"):
        o["plan"]["tick_ref_close"] = s["tick_ref_close"]      # trader-risk checks the ticks against it
    return o


def _short_order(s, ticket_no=1, today=None):
    """The one proposed order for an intraday short, Kite shape: the SELL entry now (a LIMIT sell, or an SL sell
    below the level), then ONE SL BUY stop right after the sale fills, the target and the flat-by as modifies of
    that stop (a LIMIT buy; a marketable LIMIT buy). Never two exit orders."""
    qty = int(s["qty"])
    code = symbols.nse_code(s["symbol"])
    day = datetime.date.fromisoformat(today) if today else (
        datetime.date.fromisoformat(s["date"]) if s.get("date") else market.now_ist().date())
    sl_sell = s["entry_kind"] == "sell_below"
    o = {"symbol": s["symbol"], "side": "sell", "position_side": "short", "qty": str(qty),
         "type": "stop_limit" if sl_sell else "limit", "time_in_force": "day", "limit_price": _price(s["entry"])}
    if sl_sell:
        o["stop_price"] = _price(s["trigger"])
    o.update({"order_class": "bracket", "take_profit_limit_price": _price(s["target"]),
              "stop_loss_stop_price": _price(s["stop"])})
    if s["stop_limit"] is not None:
        o["stop_loss_limit_price"] = _price(s["stop_limit"])
    entry_args = {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": code,
                  "transaction_type": "SELL", "quantity": qty, "product": "MIS",
                  "order_type": "SL" if sl_sell else "LIMIT", "price": round(s["entry"], 2)}
    if sl_sell:
        entry_args["trigger_price"] = round(s["trigger"], 2)
    entry_args.update({"validity": "DAY", "tag": tag_for(day, ticket_no, "e")})
    o.update({k: v for k, v in entry_args.items() if k != "mode"})
    o["mode"] = "place"
    o["tool"] = "orders"
    o["legacy_tool"] = "place_order"
    stop_args = {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": code,
                 "transaction_type": "BUY", "quantity": qty, "product": "MIS"}
    if s["stop_order_type"] == "SL-M":
        stop_args.update({"order_type": "SL-M", "trigger_price": round(s["stop"], 2), "market_protection": -1})
    else:
        stop_args.update({"order_type": "SL", "trigger_price": round(s["stop"], 2), "price": round(s["stop_limit"], 2)})
    stop_args.update({"validity": "DAY", "tag": tag_for(day, ticket_no, "s")})
    fb = datetime.datetime.combine(day, hhmm(s["flat_by"]))
    start = (fb - datetime.timedelta(minutes=FLATTEN_LEAD_MIN)).strftime("%H:%M")
    o["legs"] = [
        {"role": "entry", "when": "now", "tool": "orders", "legacy_tool": "place_order", "args": entry_args},
        {"role": "stop", "when": "after_entry_fill", "qty_from": "entry.filled_quantity", "tool": "orders",
         "legacy_tool": "place_order", "args": stop_args},
        {"role": "target", "when": "ltp <= %s" % _price(s["target"]), "tool": "orders", "legacy_tool": "modify_order",
         "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}", "order_type": "LIMIT",
                  "price": round(s["target"], 2)}},
        {"role": "flatten", "when": "at %s IST (flat by %s IST)" % (start, s["flat_by"]), "tool": "orders",
         "legacy_tool": "modify_order",
         "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}", "order_type": "LIMIT",
                  "price": "{ltp_x_1.005_rounded_up}"}},
    ]
    o["broker"] = "kite"
    o["currency"] = "INR"
    o["style"] = "intraday"
    o["flat_by"] = s["flat_by"]
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "intraday short")
    bound_words = {"max loss": s["risk_words"], "position cap": "position cap", "max order": "max order",
                   "cash": "cash after the buffer"}[s["bound_by"]]
    o["why"] = ("%s on %s: %d shares sold short (MIS), bound by %s (%d x %s = %s at the stop's buy limit + %s charges = "
                "%s)" % (setup, s["symbol"], qty, bound_words, qty, rupees(s["risk_per_share"]), money(s["max_loss"]),
                         money(s["charges_at_stop"]), money(s["max_loss_net"])))
    o["plan"] = {"entry": s["entry_expected"], "entry_limit": s["entry"], "stop": s["stop"],
                 "stop_limit": s["stop_limit"], "target": s["target"], "risk_per_share": s["risk_per_share"],
                 "risk_per_share_plan": s["risk_per_share_plan"], "max_loss": s["max_loss"],
                 "max_loss_net": s["max_loss_net"], "charges_at_stop": s["charges_at_stop"],
                 "profit_at_target_net": s["profit_at_target_net"], "risk_budget": s["risk_budget"],
                 "risk_budget_source": s["risk_budget_source"], "setup": s["setup"], "entry_time": s["entry_time"],
                 "flat_by": s["flat_by"], "product": "MIS", "date": s["date"], "reward_risk": s["reward_risk"],
                 "valid_until": s.get("valid_until"), "hold_until": s.get("hold_until"), "mode": "intraday",
                 "provisional": s.get("provisional", False), "next_session_plan": s.get("next_session_plan", False),
                 "budget": s["budget"], "direction": "short", "side": "short"}
    if s.get("tick_ref_close"):
        o["plan"]["tick_ref_close"] = s["tick_ref_close"]
    return o


def plan_report(s, order, notes=()):
    lines = []
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "setup")
    style = "MIS intraday" if s["product"] == "MIS" else "CNC delivery (swing)"
    short = s.get("direction") == "short"
    lines.append("%s %s, %s, %s, entry %s%s" % (s["symbol"], "SHORT SALE (sell first, buy back by the flat-by)"
                                               if short else "buy", setup, style, rupees(s["entry_plan"]),
                                               (" at " + s["entry_time"] + " IST") if s["entry_time"] else ""))
    lines.append("Stop %s%s. Target %s%s." % (rupees(s["stop"]), (": " + s["stop_label"]) if s["stop_label"] else "",
                                             rupees(s["target"]),
                                             (": " + s["target_label"]) if s["target_label"] else ""))
    for n in list(s.get("notes") or []) + list(notes):
        lines.append(n)
    src = {"plan": "the plan's entry", "price": ("the latest price, below the plan's entry" if short else
                                                 "the latest price, above the plan's entry"),
           "limit": "your limit price", "trigger": "the sell-below trigger" if short else "the buy-above trigger"}[
        s["entry_from"]]
    if short and s["entry_kind"] == "marketable":
        how = "a marketable LIMIT sell at %s (%s - the entry buffer)" % (rupees(s["entry"]), rupees(s["entry_expected"]))
    elif short and s["entry_kind"] == "limit":
        how = "a LIMIT sell at %s" % rupees(s["entry"])
    elif short:
        how = "an SL sell: trigger %s, limit %s" % (rupees(s["trigger"]), rupees(s["entry"]))
    elif s["entry_kind"] == "marketable":
        how = "a marketable LIMIT buy at %s (%s + the entry buffer)" % (rupees(s["entry"]), rupees(s["entry_expected"]))
    elif s["entry_kind"] == "limit":
        how = "a LIMIT buy at %s" % rupees(s["entry"])
    else:
        how = "an SL buy: trigger %s, limit %s" % (rupees(s["trigger"]), rupees(s["entry"]))
    stop_how = ("SL-M (market) at %s" % rupees(s["stop"]) if s["stop_limit"] is None else
                "SL%s trigger %s, limit %s" % (" BUY" if short else "", rupees(s["stop"]), rupees(s["stop_limit"])))
    lines.append("Entry: %s; expected fill %s (%s). Stop: %s." % (how, rupees(s["entry_expected"]), src, stop_how))
    if short:
        lines.append("Worst-case risk %s a share (the stop's %s %s minus the sell limit %s). Reward:risk %.2f (from %s)."
                     % (rupees(s["risk_per_share"]), "buy limit" if s["stop_limit"] is not None else "trigger",
                        rupees(s["stop_worst"]), rupees(s["entry"]), s["reward_risk"], rupees(s["entry_expected"])))
    else:
        lines.append("Worst-case risk %s a share (entry limit %s minus the stop's %s %s). Reward:risk %.2f (from %s)."
                     % (rupees(s["risk_per_share"]), rupees(s["entry"]), "limit" if s["stop_limit"] is not None else
                        "trigger", rupees(s["stop_worst"]), s["reward_risk"], rupees(s["entry_expected"])))
    lines.append("Risk budget: %s." % s["risk_words"])
    lines.append("")
    lines.append("Limits (whole shares; the smallest one wins):")
    for l in s["limits"]:
        lines.append("  %-13s %-66s %5d shares%s" % (l["name"], l["how"], l["shares"],
                                                     "  <- binds" if l["binds"] else ""))
    lines.append("")
    if order is None:
        lines.append("No order: " + s["refusal"])
        lines.append(DISCLAIMER)
        return "\n".join(lines)
    lines.append("Size: %d shares of %s = %s at %s. Max loss at the stop: %d x %s = %s + %s charges = %s."
                 % (s["qty"], s["symbol"], money(s["cost"]), rupees(s["entry"]), s["qty"],
                    rupees(s["risk_per_share"]), money(s["max_loss"]), money(s["charges_at_stop"]),
                    money(s["max_loss_net"])))
    lines.append("At the target %s: about %s after charges." % (rupees(s["target"]), money(s["profit_at_target_net"])))
    if s.get("limit_note"):
        lines.append(s["limit_note"])
    for w in s.get("warnings") or []:
        lines.append("Warning: " + w)
    lines.append("A stop is an order, not a promise: in a fast market or a gap it can fill %s %s."
                 % ("above" if short else "below", rupees(s["stop_worst"])))
    lines.append("")
    lines.append("Proposed order (Zerodha Kite tool calls; nothing has been placed):")
    for leg in order["legs"]:
        a = leg["args"]
        if leg["role"] == "entry":
            desc = "%s %d %s (NSE:%s) %s %s%s, %s%s" % (
                "SELL (short sale)" if short else "BUY",
                a["quantity"], order["symbol"], a["tradingsymbol"], a["product"], a["order_type"],
                (" trigger %s" % rupees(a["trigger_price"])) if a.get("trigger_price") else "",
                "limit %s" % rupees(a["price"]), ", AMO" if a.get("variety") == "amo" else "")
        elif leg["role"] == "stop":
            desc = "%s %d %s %s trigger %s%s" % ("BUY" if short else "SELL", a["quantity"], a["product"], a["order_type"],
                                                rupees(a["trigger_price"]),
                                                (" limit %s" % rupees(a["price"])) if a.get("price") else "")
        elif leg["role"] == "target":
            desc = "modify the stop into a LIMIT %s at %s" % ("buy (cover)" if short else "sell", rupees(a["price"]))
        elif leg["role"] == "flatten":
            desc = ("modify the stop into a marketable LIMIT buy (last price x 1.005)" if short else
                    "modify the stop into a marketable LIMIT sell (last price x 0.995)")
        else:
            desc = "GTT OCO SELL %d CNC: stop trigger %s limit %s / target trigger %s limit %s" % (
                a["lower_quantity"], rupees(a["lower_trigger_value"]), rupees(a["lower_limit_price"]),
                rupees(a["upper_trigger_value"]), rupees(a["upper_limit_price"]))
        lines.append("  %d. %-8s %s (Kite tool `%s`, %s)" % (order["legs"].index(leg) + 1, leg["role"], desc, leg["tool"],
                                                             leg["when"].replace("_", " ")))
    if s["flat_by"] and short:
        lines.append("Flat by %s IST: the short is bought back then whatever happens (trader-broker flatten). A short "
                     "not covered before the close goes to NSE's auction with a penalty; Zerodha's own auto square-off "
                     "is not a plan." % s["flat_by"])
    elif s["flat_by"]:
        lines.append("Flat by %s IST: anything still open then gets sold (trader-alerts rings, trader-broker "
                     "flatten). Zerodha's own auto square-off is not a plan." % s["flat_by"])
    else:
        lines.append("CNC: the shares reach your demat at T+1; without DDPI/POA authorise the GTT sell through CDSL "
                     "TPIN each trading day, or a triggered leg is rejected.")
    lines.append("")
    lines.append("Next: trader-risk checks it, then trader-broker asks you yes or no.")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


# ---------------------------------------------------------------- weights mode (kept from the US pack)

def normalise(rows, blocked=(), top=None):
    """Drop blocked and non-positive weights, keep the top N, renormalise to 100."""
    bl = set()
    for b in blocked or []:
        try:
            bl.add(symbols.normalize(str(b)))
        except ValueError:
            bl.add(str(b).upper())
    dropped, keep, seen = [], [], set()
    for r in rows:
        if r["ticker"] in seen:
            raise SizeError("%s is listed twice in the weights" % r["ticker"])
        seen.add(r["ticker"])
        if r["ticker"] in bl:
            dropped.append({"ticker": r["ticker"], "reason": "on your blocked list"})
        elif r["weight"] <= 0:
            dropped.append({"ticker": r["ticker"], "reason": "weight is zero or negative"})
        else:
            keep.append(dict(r))
    keep.sort(key=lambda r: -r["weight"])
    if top:
        for r in keep[top:]:
            dropped.append({"ticker": r["ticker"], "reason": "outside the top %d" % top})
        keep = keep[:top]
    total = sum(r["weight"] for r in keep)
    for r in keep:
        r["source_weight"] = r["weight"]
        r["weight"] = 100.0 * r["weight"] / total if total else 0.0
    return keep, dropped


def allocate(rows, investable, cap):
    """Exact (unrounded) rupees per symbol with the cap enforced (excess shared out by weight)."""
    alloc, capped = {}, set()
    active = [r for r in rows]
    money_left = investable
    while active:
        wsum = sum(r["weight"] for r in active)
        trial = {r["ticker"]: money_left * r["weight"] / wsum for r in active}
        over = [r for r in active if trial[r["ticker"]] > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for r in over:
            alloc[r["ticker"]] = cap
            capped.add(r["ticker"])
            money_left -= cap
        active = [r for r in active if r["ticker"] not in capped]
        if money_left <= EPS:
            for r in active:
                alloc[r["ticker"]] = 0.0
            break
    return alloc, capped


def whole_shares(budget_by, prices, order, cap, cash):
    """Whole shares: floor each slice, then buy one more share at a time for the stock furthest below
    its slice while cash lasts and the cap holds."""
    shares = {}
    for t in order:
        shares[t] = int(math.floor(budget_by[t] / prices[t] + EPS)) if budget_by[t] > 0 else 0
    spent = sum(shares[t] * prices[t] for t in order)
    left = cash - spent
    while True:
        best, gapv = None, None
        for t in order:
            p = prices[t]
            if p > left + EPS or (shares[t] + 1) * p > cap + EPS:
                continue
            g = budget_by[t] - shares[t] * p
            if best is None or g > gapv + EPS:
                best, gapv = t, g
        if best is None:
            break
        shares[best] += 1
        left -= prices[best]
    return shares


def size(rows, cfg, budget=None, prices=None, whole=None, cents=False, top=None):
    """Weights mode. Pure function: weights + rules -> the full sizing result (a dict). NSE shares are
    whole, so every slice is whole shares at a price (prices are required)."""
    cfg, _ = apply_legacy(cfg or {})
    budget = float(budget if budget is not None else (_f(cfg.get("budget")) or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget (rupees) or set \"budget\" in trader/config.json")
    buf_pct = float(cfg.get("cash_buffer_pct", 10))
    cap_pct = float(cfg.get("max_position_pct", 25))
    min_order = float(_f(cfg.get("min_order", 500)) or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    if not 0 < cap_pct <= 100:
        raise SizeError("max_position_pct must be above 0 and at most 100")
    prices = prices or {}
    keep, dropped = normalise(rows, cfg.get("blocked"), top)
    if not keep:
        raise SizeError("nothing to size: no weights left after the blocked list")
    missing = [r["ticker"] for r in keep if not prices.get(r["ticker"])]
    if missing:
        raise SizeError("NSE shares are whole, so every stock needs a price: %s (add them to trader/prices.json "
                        "with trader-alerts: alerts.py quote %s --write, or pass --quote)"
                        % (", ".join(missing), " ".join(missing)))
    cash_buffer = round(budget * buf_pct / 100.0, 2)
    investable = round(budget - cash_buffer, 2)
    cap = round(budget * cap_pct / 100.0, 2)
    while True:
        live = [dict(r) for r in keep]
        tot = sum(r["source_weight"] for r in live)
        for r in live:
            r["weight"] = 100.0 * r["source_weight"] / tot
        exact, capped = allocate(live, investable, cap)
        order = [r["ticker"] for r in sorted(live, key=lambda r: -exact[r["ticker"]])]
        shares = whole_shares(exact, prices, order, cap, investable)
        amounts = {t: round(shares[t] * prices[t], 2) for t in order}
        small = [r for r in live if amounts[r["ticker"]] < min_order - EPS]
        if not small:
            break
        worst = min(small, key=lambda r: (r["source_weight"], r["ticker"]))
        if shares[worst["ticker"]] == 0:
            reason = ("one share costs %s, more than its slice; it cannot be bought in whole shares"
                      % money(prices[worst["ticker"]]))
        else:
            reason = "its slice (%s) is under your %s minimum order" % (money(amounts[worst["ticker"]]), money(min_order))
        dropped.append({"ticker": worst["ticker"], "reason": reason})
        keep = [r for r in keep if r["ticker"] != worst["ticker"]]
        if not keep:
            raise SizeError("every slice is under your minimum order; raise the budget or hold fewer stocks")
    positions = []
    for r in sorted(live, key=lambda r: -r["weight"]):
        t = r["ticker"]
        positions.append({"ticker": t, "name": r["name"], "weight": round(r["weight"], 2),
                          "source_weight": r["source_weight"], "rupees": amounts[t], "dollars": amounts[t],
                          "capped": t in capped, "price": prices[t], "shares": shares[t]})
    invested = round(sum(p["rupees"] for p in positions), 2)
    return {
        "budget": budget, "currency": "INR", "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer,
        "investable": investable, "max_position_pct": cap_pct, "cap": cap,
        "min_order": min_order, "min_order_usd": min_order, "whole_shares": True,
        "positions": positions, "invested": invested,
        "idle": round(investable - invested, 2), "dropped": dropped,
    }


def orders_from(result, source="", cfg=None):
    """Weights mode: proposed CNC buys, one per position, marketable LIMIT, Kite fields. No stop."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    buffer = _f(c.get("entry_buffer_pct"))
    buffer = 0.1 if buffer is None else buffer
    out = []
    for p in result["positions"]:
        if p["shares"] <= 0:
            continue
        why = "%.2f%% of the split" % p["weight"]
        if source:
            why = "%s, weights from %s" % (why, source)
        if p["capped"]:
            why += "; capped at %s%% of the %s budget" % (_num(result["max_position_pct"]), money(result["budget"]))
        lim = tick_up(p["price"] * (1 + buffer / 100.0))
        o = {"symbol": p["ticker"], "side": "buy", "qty": str(int(p["shares"])), "type": "limit",
             "time_in_force": "day", "limit_price": _price(lim),
             "variety": "regular", "exchange": "NSE", "tradingsymbol": symbols.nse_code(p["ticker"]),
             "transaction_type": "BUY", "quantity": int(p["shares"]), "product": "CNC", "order_type": "LIMIT",
             "price": round(lim, 2), "validity": "DAY", "mode": "place", "tool": "orders",
             "legacy_tool": "place_order", "broker": "kite", "currency": "INR", "style": "investment",
             "why": why}
        out.append(o)
    return out


def report(result, orders, source=""):
    """Weights mode table."""
    r = result
    lines = []
    if source:
        lines.append("Weights from: %s" % source)
    lines.append("Budget %s, cash buffer %s%% = %s, investing %s, cap %s%% = %s per stock"
                 % (money(r["budget"]), _num(r["cash_buffer_pct"]), money(r["cash_buffer"]),
                    money(r["investable"]), _num(r["max_position_pct"]), money(r["cap"])))
    lines.append("")
    lines.append("%-14s %-22s %8s %13s %11s %7s  note" % ("symbol", "name", "weight", "rupees", "price", "shares"))
    for p in r["positions"]:
        row = "%-14s %-22s %7.2f%% %13s %11s %7d" % (p["ticker"], (p["name"] or "")[:22], p["weight"],
                                                     money(p["rupees"]), rupees(p["price"]), p["shares"])
        if p["capped"]:
            row += "  capped at %s%%" % _num(r["max_position_pct"])
        lines.append(row)
    lines.append("%-14s %-22s %8s %13s" % ("", "invested", "", money(r["invested"])))
    lines.append("%-14s %-22s %8s %13s" % ("", "cash buffer", "", money(r["cash_buffer"])))
    lines.append("%-14s %-22s %8s %13s" % ("", "left idle", "", money(r["idle"])))
    if r["idle"] >= 1:
        lines.append("")
        lines.append("Left idle %s: whole shares do not divide evenly%s." % (
            money(r["idle"]), " and some stocks are at their cap" if any(p["capped"] for p in r["positions"]) else ""))
    for d in r["dropped"]:
        lines.append("Dropped %s: %s" % (d["ticker"], d["reason"]))
    lines.append("")
    lines.append("Proposed orders (Kite `orders` place arguments, CNC delivery; nothing has been placed):")
    for o in orders:
        lines.append("  BUY %s %s (NSE:%s) CNC LIMIT %s, DAY" % (o["quantity"], o["symbol"], o["tradingsymbol"],
                                                              rupees(o["price"])))
    lines.append("")
    lines.append("These buys have no stop. trader-risk blocks them while \"require_stop\" is true and applies "
                 "your limits to every buy.")
    lines.append("Next: trader-risk checks every order, then trader-broker asks you yes or no for each one.")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


# ---------------------------------------------------------------- orders file

def write_orders(path, orders, cfg, source="", now=None):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    now = now or market.now_ist()
    doc = {
        "created_by": "trader-budget",
        "created_at": now.replace(microsecond=0).isoformat(),
        "status": "proposed",
        "paper": bool(cfg.get("paper", True)),
        "broker": str(cfg.get("broker") or "paper"),
        "currency": "INR",
        "exchange": "NSE",
        "timezone": "IST",
        "note": ("Proposals only. Nothing is placed until trader-risk passes each order "
                 "and you say yes to it in the chat."),
        "source": source,
        "orders": orders,
        "disclaimer": DISCLAIMER,
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- main

def run_plan(a, cfg):
    now = parse_now(a.now)
    today = now.date().isoformat()
    plan = read_json(a.plan, "plan (run trader-exit first, or use --weights for a split)")
    limit = buy_above = None
    if a.limit is not None:
        plan_entry = _f((plan or {}).get("entry")) if isinstance(plan, dict) else None
        limit = plan_entry if a.limit == "plan" else parse_inr(a.limit)
        if limit is None or limit <= 0:
            raise SizeError("--limit wants a price in rupees, like --limit 3405.00")
    if a.buy_above is not None:
        if a.limit is not None:
            raise SizeError("use --limit or --buy-above, not both")
        if a.buy_above == "plan":
            buy_above = True
        else:
            buy_above = parse_inr(a.buy_above)
            if buy_above is None or buy_above <= 0:
                raise SizeError("--buy-above wants a price in rupees, like --buy-above 2502")
    risk_amount, risk_pct = parse_risk(a.risk)
    budget = None
    if a.budget is not None:
        budget = parse_inr(a.budget)
        if budget is None or budget <= 0:
            raise SizeError("--budget wants rupees, like --budget 100000 or --budget 1L")
    raw_sym = str((plan or {}).get("symbol") or "") if isinstance(plan, dict) else ""
    sym = norm(raw_sym) if raw_sym else ""
    notes, price = [], None
    ppath = a.prices or ("trader/prices.json" if os.path.exists("trader/prices.json") else None)
    pdoc = None
    if a.quote and sym:
        try:
            pdoc = quote_doc(sym, now)
            ppath = "the delayed quote (%s)" % pdoc.get("source")
        except Exception as e:
            notes.append("no fresh quote for %s: %s" % (sym, str(e).splitlines()[0][:160]))
    elif ppath and sym:
        pdoc = read_json(ppath, "prices")
    if pdoc is not None and sym:
        p, t, fresh = fresh_price(pdoc, sym, now)
        if p is not None and not fresh and t is not None and t <= now + datetime.timedelta(minutes=1) \
                and market.session_status(now)["state"] != "open" and t.date() >= market.last_completed_session(now):
            fresh = True
            notes.append("NSE is shut: %s %s from %s IST is the last session's price, so it counts."
                         % (sym, rupees(p), t.strftime("%Y-%m-%d %H:%M")))
        if p is not None and fresh:
            price = p
            if tick_up(p) > tick_up(_f(plan.get("entry")) or 0) and buy_above is None and limit is None:
                notes.append("%s last %s (as of %s IST) is above the plan's entry %s, so the risk is bigger: sized "
                             "from %s." % (sym, rupees(p), t.strftime("%H:%M"), rupees(plan.get("entry")),
                                           rupees(tick_up(p))))
        elif p is not None:
            notes.append("%s in %s is %s: not used (older than %d minutes). Sized from the plan's entry."
                         % (sym, ppath, ("from " + t.strftime("%Y-%m-%d %H:%M") + " IST") if t else "undated",
                            FRESH_MINUTES))
    cash = None
    if a.portfolio and os.path.exists(a.portfolio):
        pf = read_json(a.portfolio, "portfolio")
        cash = _f(pf.get("cash")) if isinstance(pf, dict) else None
    s = size_trade(plan, cfg, budget, limit, price, cash, today, risk_amount, risk_pct, a.product, buy_above,
                   a.amo, now)
    tno = next_ticket_no(a.state, now.date()) if a.state else 1
    order = bracket_order(s, tno, today)
    if order and a.write:
        src = "trader/plan.json (%s %s %s)" % (s["symbol"], s["setup"] or "plan", s["date"] or today)
        write_orders(a.write, [order], cfg, src, now)
    if a.json:
        print(json.dumps({"sizing": s, "orders": [order] if order else [], "notes": notes}, indent=2,
                         ensure_ascii=False))
    else:
        print(plan_report(s, order, notes))
        if order and a.write:
            n = len(order["legs"]) - 1
            print("Wrote 1 proposed order (entry + %d protective leg%s) to %s" % (n, "" if n == 1 else "s", a.write))
    return 0 if order else 1


def run_weights(a, cfg):
    source = ""
    if a.weights:
        rows = parse_weights(weights_from_arg(a.weights))
    else:
        doc = read_json(a.targets, "weights file")
        rows = parse_weights(doc)
        if isinstance(doc, dict):
            source = doc.get("source", "")
    prices = load_prices(a.prices)
    if not prices and os.path.exists("trader/prices.json") and not a.prices:
        prices = load_prices("trader/prices.json")
    if a.quote:
        now = parse_now(a.now)
        for r in rows:
            if r["ticker"] not in prices:
                try:
                    prices[r["ticker"]] = float(quote_doc(r["ticker"], now)["prices"][r["ticker"]])
                except Exception:
                    pass
    result = size(rows, cfg, budget=parse_inr(a.budget) if a.budget is not None else None, prices=prices,
                  top=a.top)
    orders = orders_from(result, source, cfg)
    if a.write:
        write_orders(a.write, orders, cfg, source, parse_now(a.now))
    if a.json:
        print(json.dumps({"result": result, "orders": orders}, indent=2, ensure_ascii=False))
    else:
        print(report(result, orders, source))
        if a.write:
            print("Wrote %d proposed orders to %s" % (len(orders), a.write))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Size a trade to your budget and your rupee risk (trader-budget, NSE).")
    ap.add_argument("--plan", default="trader/plan.json", help="the trade plan (default trader/plan.json)")
    ap.add_argument("--config", default="trader/config.json", help="rules (default trader/config.json)")
    ap.add_argument("--budget", help="override the budget in the config (rupees: 100000, 1L, ₹1,00,000)")
    ap.add_argument("--capital", dest="budget", help=argparse.SUPPRESS)
    ap.add_argument("--risk", help="the most to lose on this trade: rupees (30000, ₹30,000, 30k) or %% of the budget (1%%)")
    ap.add_argument("--limit", nargs="?", const="plan", metavar="PRICE",
                    help="a plain LIMIT buy at the plan's entry or at PRICE (default: a marketable LIMIT)")
    ap.add_argument("--buy-above", nargs="?", const="plan", metavar="PRICE",
                    help="an SL buy (stop-limit) that triggers at the plan's entry or at PRICE")
    ap.add_argument("--product", type=str.upper, choices=["MIS", "CNC"],
                    help="MIS (intraday, default) or CNC (delivery, swing)")
    ap.add_argument("--amo", action="store_true", help="queue a CNC entry as an after-market order (16:00-08:58 IST)")
    ap.add_argument("--prices", help="prices JSON (default trader/prices.json if it exists)")
    ap.add_argument("--quote", action="store_true", help="a fresh delayed quote through nsetrader.data")
    ap.add_argument("--portfolio", default="trader/portfolio.json",
                    help="your account; its cash caps the size if it exists")
    ap.add_argument("--state", default="trader/state/broker.json", help="today's tickets, for the order tag number")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-11-19 09:36\"")
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                    help="write the proposed order (default trader/orders.json)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the report")
    g = ap.add_argument_group("weights mode (split a budget across a list)")
    g.add_argument("--weights", help="inline weights: RELIANCE.NS=40,TCS.NS=35")
    g.add_argument("--targets", help="a weights file: {\"weights\": [{\"ticker\", \"weight\"}]}")
    g.add_argument("--top", type=int, help="keep only the N biggest weights")
    g.add_argument("--whole-shares", action="store_true", help="whole shares (always on for NSE)")
    g.add_argument("--cents", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
        if a.weights or a.targets:
            return run_weights(a, cfg)
        if a.top or a.whole_shares or a.cents:
            raise SizeError("--top, --whole-shares and --cents work with --weights or --targets")
        return run_plan(a, cfg)
    except SizeError as e:
        print("size.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
