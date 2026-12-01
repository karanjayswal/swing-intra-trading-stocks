#!/usr/bin/env python3
"""Pre-trade risk check for trader-risk (NSE India). Standard library plus nsetrader.

Reads the proposed orders (trader/orders.json) and checks every one against
your rules (trader/config.json), your account (trader/portfolio.json),
prices (trader/prices.json, or --quote) and what was placed today
(trader/state/broker.json). Each order gets PASS or BLOCK with the reasons.
Orders are checked in file order as if each PASS had filled, so buys that are
fine one by one but break a limit together are caught. It never places,
edits or approves anything.

    python3 check.py                                 # the trader/ files, writes trader/state/risk.json
    python3 check.py --now "2026-11-19 09:36"        # pin the clock (IST)
    python3 check.py --quote                         # fresh delayed quotes through nsetrader.data
    python3 check.py --orders trader/orders.json --json
    python3 check.py --no-write                      # check without recording the verdicts

Market: NSE cash market, IST (UTC+05:30, no DST), from nsetrader.market: session
09:15-15:30, opening range 09:15-09:30, intraday entries 09:30-14:30 (half-open: at
14:30 the window is shut), every day trade flat by market.flat_by(date) (15:15; 15:05
for sessions before 7-Dec-2026, the closing-auction rule). Weekends and NSE holidays
(nsetrader/data/nse_holidays.json) are closed. Symbols are .NS (nsetrader.symbols),
money is rupees.

Orders are in the Zerodha Kite shape trader-budget writes (docs/research/brokers-india.md
§3.4): the US keys (symbol, side, qty, type, limit_price, stop_loss_*, order_class, ...)
plus the Kite fields (exchange, tradingsymbol, transaction_type, quantity, product,
order_type, price, trigger_price, validity, variety, tag) and "legs" (entry, stop,
target, flatten for MIS; entry, gtt_oco for CNC). Both views must agree.

Entries and exits. An ENTRY opens or adds to a position. An EXIT only reduces what
you hold. Getting out must always be possible: an exit is checked for format, asset
and short sales only; every other rule turns into a warning for it.

What blocks an order (every order):

  format    no symbol or side, no whole-share quantity, a rupee notional (NSE takes
            shares), a LIMIT/SL without its price, an SL/SL-M without its trigger, an SL
            buy with trigger above the limit or an SL sell with trigger below it, a
            price off the NSE tick, MARKET/SL-M without market_protection, the Kite and
            the US fields disagreeing, variety co/iceberg/auction, autoslice, no
            product, a GTT on MIS, a bracket missing a leg or with legs that disagree,
            a protective sell placed before the entry fills (it would open a short)
  asset     not an NSE stock (.BO, an index, crypto, junk, a code that is not in NSE's
            EQ-series list: nsetrader/data/equity_list.csv; for an exit only a warning),
            options or futures (NFO/BFO, ...CE/PE/FUT) unless "allow_options": true, NRML
            (F&O) product
  short     selling more than you hold, unless it is an INTRADAY SHORT the pack allows
            (2026-12-01, docs/design/shorts-zones.md): product MIS, an SL BUY stop leg
            above the entry that waits for the sale to fill, the plan not a swing plan;
            then every entry rule below applies mirrored (the loss from the sell limit
            up to the stop's buy limit with both legs' charges within the max loss, the
            09:30-14:30 window before the flat-by, stopped out = a price at or ABOVE the
            stop, target = at or BELOW it, the sale value backed by cash: no leverage).
            A CNC (delivery) or swing short is always blocked, even with
            "allow_short": true (NSE cash shares can be shorted only intraday; an
            uncovered short goes to NSE's auction). A BUY that covers a short you hold
            (negative shares) is an exit.

What blocks an entry (on top):

  stale     an intraday (MIS) order for another session than today (the plan's "date",
            else the orders file's created_at)
  expired   now at or past the plan's valid_until (an IST time for an intraday idea); a
            swing (CNC) order that would reach NSE (today, or an AMO's session) after the
            plan's valid_until date (else its date) or after its hold_until
  provisional  a next-session plan ("provisional" / "next_session_plan"): its levels
            wait for the 09:15-09:30 opening range; re-run the pick after 09:30
  stopped out  a fresh price (prices.json or --quote, under 15 minutes old; with NSE
            shut, the last session's price) at or below the stop trigger: the setup
            failed and the SL sell could not sit under the market
  target    that price already at or above the target: the move has happened
  blocked   a symbol on your "blocked" list
  size      under min_order, over max_order (rupees)
  position  the stock would be over max_position_pct of the account
  cash      the buy would dip into your cash buffer, or need margin / MTF / MIS
            leverage (this pack uses none) unless "allow_margin": true
  duplicate the same symbol and side twice in this batch, or already placed today
  daily limit  max_orders_per_day orders placed today
  stop      no stop while "require_stop": true; a stop on the wrong side of the entry
  loss      qty x (entry - stop) plus the charges of both legs (nsetrader.costs) over
            max_loss_per_trade (rupees; else risk_pct % of the budget, default 1%).
            The entry is the order's limit price (its worst fill); for a MARKET order
            the HIGHER of the plan's entry and a fresh price (under 15 minutes old).
            The stop is the stop order's limit price (its worst fill) when it has one
  reward:risk  (target - expected entry) / (expected entry - stop trigger) under
            min_reward_risk; the expected entry is the plan's entry or a fresh higher
            price, never above the limit. The worst case (the limit to the target vs
            the limit to the stop's limit) is printed too, with a warning under the minimum
  daily loss  the max losses (with charges) of today's entries plus this one over
            max_daily_loss (default 3 x the per-trade limit)
  trades    max_trades_per_day entries already placed today
  window    MIS (intraday): outside no_entries_before / no_entries_after (09:30 /
            14:30 IST), at or after the flat-by, or the market closed. CNC (swing):
            not bound by the intraday window, but the market must be open (09:15 to
            15:30 on an NSE trading day; to 15:15 for a stock with derivatives until
            4-Dec-2026), or the order must be an AMO ("variety": "amo") placed in
            Kite's AMO hours (16:00 to 08:58 IST, not 01:00 to 05:30)
  flat-by   an intraday flat_by later than 15:15, or later than the session's
            market.flat_by (a config "15:15" on a 15:05 day moves up, with a note)

There is no pattern-day-trader rule on NSE: the US "pdt_guard" is ignored (with a
warning if it is set).

No budget in the config and no portfolio: the budget trader-budget sized the order
with (order["plan"]["budget"], the plan's capital) is used, with a note.

Exit code 0 when every order passes, 1 when any order is blocked or on an error.
The verdicts go to trader/state/risk.json with a fingerprint of each order (the US
and Kite fields, the legs, flat_by, style and the plan keys this check reads), so
trader-broker only shows an order as ready if THIS exact order passed today.
"""

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, costs, data, market, symbols  # noqa: E402

DEFAULTS = {
    "budget": None, "currency": "INR", "cash_buffer_pct": 10, "max_position_pct": 90,
    "max_order": None, "min_order": 500,
    "max_loss_per_trade": None, "risk_pct": None, "max_daily_loss": None,
    "max_trades_per_day": 3, "max_orders_per_day": 20, "min_reward_risk": 1.0, "require_stop": True,
    "no_entries_before": "09:30", "no_entries_after": "14:30", "flat_by": "15:15",
    "paper": True, "broker": "paper", "blocked": [], "allow_options": False, "allow_margin": False,
    "allow_short": False,
}
# the US pack's names for the money limits: still read, as rupees, when the India name is absent
LEGACY_KEYS = {"max_loss_per_trade_usd": "max_loss_per_trade", "max_daily_loss_usd": "max_daily_loss",
               "max_order_usd": "max_order", "min_order_usd": "min_order"}
DEFAULT_RISK_PCT = 1.0
DAILY_LOSS_MULTIPLE = 3

COMPAT_FIELDS = ("symbol", "side", "qty", "notional", "type", "time_in_force", "limit_price",
                 "stop_price", "trail_price", "trail_percent", "extended_hours", "client_order_id",
                 "order_class", "take_profit_limit_price", "stop_loss_stop_price",
                 "stop_loss_limit_price", "advanced_instructions")
KITE_FIELDS = ("tool", "legacy_tool", "mode", "variety", "exchange", "tradingsymbol", "transaction_type",
               "quantity", "product", "order_type", "price", "trigger_price", "validity", "validity_ttl",
               "disclosed_quantity", "iceberg_legs", "iceberg_quantity", "tag", "market_protection",
               "autoslice", "order_id", "trigger_id", "trigger_type", "last_price",
               "lower_trigger_value", "lower_quantity", "lower_limit_price",
               "upper_trigger_value", "upper_quantity", "upper_limit_price")
FINGERPRINT_FIELDS = COMPAT_FIELDS + KITE_FIELDS + ("legs", "flat_by", "style")
# the keys of order["plan"] this check reads (the rest of "plan" and "why" are notes)
PLAN_FINGERPRINT_KEYS = ("entry", "stop", "target", "flat_by", "product", "date", "valid_until", "hold_until",
                         "mode", "provisional", "next_session_plan", "budget", "direction")
PRICE_FIELDS = ("limit_price", "stop_price", "take_profit_limit_price", "stop_loss_stop_price",
                "stop_loss_limit_price", "price", "trigger_price", "lower_trigger_value", "lower_limit_price",
                "upper_trigger_value", "upper_limit_price")
TYPE_TO_KITE = {"market": "MARKET", "limit": "LIMIT", "stop_limit": "SL", "stop": "SL-M"}
KITE_TO_TYPE = {v: k for k, v in TYPE_TO_KITE.items()}
TIF_TO_KITE = {"day": "DAY", "ioc": "IOC"}
PRODUCTS = ("MIS", "CNC")
BAD_VARIETY = {"co": "a cover order (its stop cannot be cancelled)", "bo": "a bracket order (Kite has none)",
               "iceberg": "an iceberg order", "auction": "an auction order"}
OPTION_RE = re.compile(r"^[A-Z0-9&\-]+?\d{2}([A-Z]{3}|[1-9OND]\d{2})\d+(\.\d+)?(CE|PE)$")
FUTURE_RE = re.compile(r"^[A-Z0-9&\-]+?\d{2}[A-Z]{3}FUT$")
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
CENT = 0.005
FRESH_MINUTES = 15
GTT_MIN_GAP_PCT = 0.25
AMO_OPEN, AMO_CLOSE = datetime.time(16, 0), datetime.time(8, 58)
AMO_GAP = (datetime.time(1, 0), datetime.time(5, 30))
REF_WORDS = {"plan": "the plan's entry", "price": "the latest price", "limit": "the limit price",
             "stop price": "the trigger", "stale price": "an old price"}


class RiskError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, from nsetrader.market)

def parse_now(text=None):
    """--now (IST) -> aware IST datetime; no text -> market.now_ist() ($NSETRADER_NOW or the clock).
    "2026-11-19 09:36", "2026-11-19T09:36", "09:36" (today), "...Z" or "+05:30" offsets."""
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
        raise RiskError("--now wants an IST time like \"2026-11-19 09:36\" (or ...Z for UTC)")


def parse_time(text):
    """An ISO time from a file -> aware IST datetime, or None. A time without an offset is IST."""
    if not text:
        return None
    t = str(text).strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        return None
    return market.as_ist(dt)


@contextlib.contextmanager
def pinned_clock(now):
    """$NSETRADER_NOW = now while the block runs, so nsetrader.data reads the same clock."""
    old = os.environ.get("NSETRADER_NOW")
    os.environ["NSETRADER_NOW"] = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("NSETRADER_NOW", None)
        else:
            os.environ["NSETRADER_NOW"] = old


def hhmm(value, key):
    """"09:30" -> time(9, 30); None or "" -> None (that bound is off)."""
    if value in (None, "", False):
        return None
    m = HHMM.match(str(value).strip())
    if not m:
        raise RiskError("%s must be an IST time like \"09:30\", got %r" % (key, value))
    return datetime.time(int(m.group(1)), int(m.group(2)))


def hm(t):
    return t.strftime("%H:%M")


def stamp(now):
    return now.strftime("%a %Y-%m-%d %H:%M") + " IST"


def amo_hours(t):
    """Kite takes AMOs 16:00 to 08:58 IST, nothing 01:00 to 05:30 (brokers-india.md §2)."""
    if AMO_GAP[0] <= t < AMO_GAP[1]:
        return False
    return t >= AMO_OPEN or t < AMO_CLOSE


def session_flat_by(d):
    return market.flat_by(d)


def flat_by_check(c, order_flat, d):
    """(effective flat-by time, reasons, notes) for an intraday entry on session d."""
    reasons, notes = [], []
    limit = session_flat_by(d)
    eff = limit
    for label, value in (("your config's flat_by", c.get("flat_by")), ("the order's flat_by", order_flat)):
        t = hhmm(value, "flat_by") if value else None
        if t is None:
            continue
        if t > market.FLAT_BY:
            reasons.append("flat-by: %s %s is later than 15:15 IST; every NSE day trade in this pack is flat by "
                           "15:15" % (label, hm(t)))
        elif t > limit:
            notes.append("%s %s moves up to %s IST today: until 4-Dec-2026 stocks with derivatives stop continuous "
                         "trading at 15:15 for the closing auction and brokers square MIS off from 15:05"
                         % (label, hm(t), hm(limit)))
        elif t < eff:
            eff = t
    return eff, reasons, notes


def window_check(now, c, product, variety, sym, order_flat=None):
    """(reasons, warnings) for an ENTRY at `now` (IST) with this product and variety."""
    d, t = now.date(), now.time().replace(second=0, microsecond=0)
    warns, reasons = [], []
    hw = market.holiday_warning(d.year)
    if hw:
        warns.append(hw + ": weekdays are treated as trading days")
    hol = market.holiday_name(d)
    trading = market.is_trading_day(d)
    is_amo = variety == "amo"
    if product == "CNC" and is_amo:
        if trading and market.OPEN <= t < market.CLOSE:
            return ["window: an AMO (after-market order) is for outside market hours; the market is open (%s), "
                    "so use \"variety\": \"regular\"" % stamp(now)], warns
        if not amo_hours(t):
            return ["window: Kite takes AMOs from 16:00 to 08:58 IST (not 01:00 to 05:30); it is %s"
                    % stamp(now)], warns
        nxt = market.next_trading_day(d) if (not trading or t >= market.CLOSE) else d
        warns.append("AMO: it goes to the exchange at 09:00 (LIMIT) or 09:15 (SL) IST on %s, the next NSE session"
                     % nxt.strftime("%a %Y-%m-%d"))
        return reasons, warns
    if not trading:
        why = "weekend" if d.weekday() >= 5 else "NSE holiday: %s" % hol
        if hol and market.is_muhurat(d):
            why += " (the Muhurat session is treated as closed)"
        hint = " A CNC (swing) order can be queued as an AMO from 16:00." if product == "CNC" else ""
        return ["window: NSE is closed today (%s, %s).%s" % (why, stamp(now), hint)], warns
    if t < market.OPEN or t >= market.CLOSE:
        hint = " A CNC (swing) order can be queued as an AMO (16:00 to 08:58)." if product == "CNC" else ""
        return ["window: the market is closed (%s; the NSE session is 09:15 to 15:30).%s" % (stamp(now), hint)], warns
    end = market.continuous_end(d, fo=_is_fo(sym))
    if t >= end:
        return ["window: continuous trading in %s ends at %s IST today (closing auction for stocks with "
                "derivatives until 4-Dec-2026); it is %s" % (sym, hm(end), hm(t))], warns
    if product == "CNC":
        return reasons, warns
    before = hhmm(c.get("no_entries_before"), "no_entries_before")
    after = hhmm(c.get("no_entries_after"), "no_entries_after")
    eff, fb_reasons, _fb_notes = flat_by_check(c, order_flat, d)
    reasons.extend(fb_reasons)
    if before is not None and t < before:
        what = " (the 09:15-09:30 opening range is still forming)" if t < market.ORB_END else ""
        reasons.append("window: no new intraday entries before %s IST (it is %s)%s" % (hm(before), hm(t), what))
    elif after is not None and t >= after:
        reasons.append("window: no new intraday entries from %s IST (it is %s)" % (hm(after), hm(t)))
    if t >= eff:
        reasons.append("window: it is %s, at or after today's flat-by %s IST: day trades are closing, not "
                       "opening" % (hm(t), hm(eff)))
    return reasons, warns


def _is_fo(sym):
    try:
        return symbols.is_fo(sym)
    except Exception:
        return True       # unknown: assume the stricter closing-auction cut-off


def day_of(text):
    """"2026-11-19" or an ISO datetime -> date (its own calendar date), else None."""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(text or "").strip())
    if not m:
        return None
    try:
        return datetime.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def until_time(text):
    """A valid_until with a time ("2026-11-13T09:45:00+05:30") -> aware IST datetime; a plain date -> None."""
    t = str(text or "").strip()
    if len(t) <= 10:
        return None
    return parse_time(t.replace(" ", "T"))


def dlabel(d):
    return d.strftime("%a %Y-%m-%d")


def amo_session(now):
    """The NSE session an AMO placed at `now` goes to: today before the open on a trading day, else the next one."""
    d = now.date()
    if market.is_trading_day(d) and now.time() < market.OPEN:
        return d
    return market.next_trading_day(d)


def stale_reasons(now, product, variety, plan, created=None):
    """Entry-only reasons for an order whose plan has run out (DESIGN.md §8): an intraday order for another
    session, an entry idea past its valid_until, a swing order that would reach NSE after the plan's
    valid_until / hold_until, a provisional next-session plan."""
    out = []
    plan = plan if isinstance(plan, dict) else {}
    today = now.date()
    pdate = day_of(plan.get("date"))
    redo = "Make a new plan (/trader-pick, or trader-entry and trader-exit) and size it again with trader-budget"
    if plan.get("provisional") or (plan.get("next_session_plan") and product == "MIS"):
        out.append("provisional: the plan is a next-session plan whose levels wait for the 09:15-09:30 opening "
                   "range%s. After 09:30 IST re-run /trader-pick (or trader-entry and trader-exit) for confirmed "
                   "levels, then trader-budget" % ((" of %s" % dlabel(pdate)) if pdate else ""))
    if product == "MIS":
        when = pdate
        how = "planned for"
        if when is None and created is not None:
            when, how = created.date(), "written on"
        if when is not None and when != today:
            out.append("stale: this intraday (MIS) order was %s %s and today is %s (IST); an intraday plan is good "
                       "for its own session only. %s" % (how, dlabel(when), dlabel(today), redo))
        vt = until_time(plan.get("valid_until"))
        if vt is not None and now >= vt and not (when is not None and when != today):
            out.append("expired: the plan's entry idea expired at %s IST on %s (valid_until) and it is %s. %s"
                       % (vt.strftime("%H:%M"), dlabel(vt.date()), now.strftime("%H:%M"), redo))
    elif product == "CNC":
        reach = amo_session(now) if variety == "amo" else today
        verb = "would reach NSE on" if variety == "amo" else "is for"
        valid = day_of(plan.get("valid_until")) or pdate
        hold = day_of(plan.get("hold_until"))
        if valid is not None and reach > valid:
            out.append("expired: the swing plan's entry was valid until %s and this order %s %s. %s"
                       % (dlabel(valid), verb, dlabel(reach), redo))
        elif hold is not None and reach > hold:
            out.append("expired: the swing plan's holding period ended on %s (hold_until) and this order %s %s. %s"
                       % (dlabel(hold), verb, dlabel(reach), redo))
    return out


_LISTED = {}


def listed_on_nse(sym):
    """True / False: is sym in NSE's EQ-series list (symbols.universe("all"), the bundled EQUITY_L or a refreshed
    copy)? None when no list can be read."""
    if "codes" not in _LISTED:
        try:
            _LISTED["codes"] = frozenset(r["symbol"] for r in symbols.universe("all"))
        except Exception:
            _LISTED["codes"] = None
    codes = _LISTED["codes"]
    if codes is None:
        return None
    return sym in codes


# ---------------------------------------------------------------- files and helpers

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise RiskError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise RiskError("%s is not valid JSON: %s" % (path, e))


def fingerprint(order):
    """Same function in trader-broker/ticket.py: the exact order that was checked (the US fields, the
    Kite fields, the legs, flat_by, style and the plan keys trader-risk reads; "why" and the other
    plan notes are left out)."""
    core = {k: order[k] for k in FINGERPRINT_FIELDS if k in order and order[k] is not None}
    plan = order.get("plan")
    if isinstance(plan, dict):
        kept = {k: plan[k] for k in PLAN_FINGERPRINT_KEYS if plan.get(k) is not None}
        if kept:
            core["plan"] = kept
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _f(x):
    if isinstance(x, bool):
        return None
    try:
        return float(str(x).replace(",", "").replace("₹", "").strip()) if isinstance(x, str) else float(x)
    except (TypeError, ValueError):
        return None


def money(x):
    s = market.format_inr(round(float(x), 2))
    return s[:-3] if s.endswith(".00") else s


def rupees(x):
    """Always two decimals: ₹3,408.50."""
    return market.format_inr(round(float(x), 2))


def _pct(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x).rstrip("0").rstrip(".")


def _num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.4f" % x).rstrip("0")


def norm_symbol(raw):
    """(.NS symbol or None, problem or None)."""
    if raw in (None, ""):
        return None, None
    try:
        return symbols.normalize(str(raw)), None
    except ValueError as e:
        return None, str(e)


def tick_ref_of(order):
    """The close NSE fixed this month's tick from (the order's plan["tick_ref_close"], copied by trader-budget
    from trader-pick's plan), or None."""
    plan = order.get("plan") if isinstance(order, dict) else None
    v = _f(plan.get("tick_ref_close")) if isinstance(plan, dict) else None
    return v if v and v > 0 else None


def with_tick_refs(orders):
    """(index, order) pairs with market's monthly tick reference set to that order's for the loop body, so a
    price on the 0.05 grid in a month whose tick is 0.10 (CARBORUNIV at ₹977 after a ₹1,030 month-end close)
    is caught as off the NSE tick. Without a reference the tick comes from the price alone."""
    for i, o in enumerate(orders, 1):
        with market.tick_reference(tick_ref_of(o)):
            yield i, o


def on_tick(p):
    try:
        return abs(market.round_to_tick(p, "nearest") - p) < 1e-6
    except (ValueError, ArithmeticError):
        return False


def rules(cfg):
    """The config with the defaults, the US money-limit names read as rupees, and notes."""
    c = dict(DEFAULTS)
    notes = []
    cfg = dict(cfg or {})
    for old, new in LEGACY_KEYS.items():
        if old in cfg and new not in cfg:
            cfg[new] = cfg[old]
            notes.append("config: %s is the US pack's name; read as %s in rupees" % (old, new))
    if "capital" in cfg and not cfg.get("budget"):
        cfg["budget"] = cfg["capital"]
    c.update(cfg)
    if c.get("pdt_guard"):
        notes.append("config: pdt_guard is a US (FINRA) rule; NSE has no pattern-day-trader rule, so it is ignored")
    cur = str(c.get("currency") or "INR").upper()
    if cur != "INR":
        notes.append("config: currency %s, but NSE trades in rupees; every amount is taken as rupees" % cur)
    return c, notes


def per_trade_cap(c, total):
    """(rupees or None, how): max_loss_per_trade, else risk_pct (default 1%) of the budget or account."""
    v = _f(c.get("max_loss_per_trade"))
    if v is not None:
        return (v if v > 0 else None), "max loss per trade"
    pct = _f(c.get("risk_pct"))
    pct = DEFAULT_RISK_PCT if pct is None else pct
    base = _f(c.get("budget")) or total
    if pct and pct > 0 and base:
        return round(base * pct / 100.0, 2), "%s%% of %s" % (_pct(pct), money(base))
    return None, "none"


def daily_cap(c, trade_cap):
    v = _f(c.get("max_daily_loss"))
    if v is not None:
        return v if v > 0 else None
    return round(trade_cap * DAILY_LOSS_MULTIPLE, 2) if trade_cap else None


def plan_budget(orders):
    """The budget trader-budget sized the entries with (order["plan"]["budget"], else the plan's capital)."""
    best = None
    for o in orders or []:
        if not isinstance(o, dict) or not isinstance(o.get("plan"), dict):
            continue
        v = _f(o["plan"].get("budget")) or _f(o["plan"].get("capital"))
        if v and v > 0 and (best is None or v > best):
            best = v
    return best


def account(cfg, portfolio, prices):
    """Starting account: cash and position values (rupees). No portfolio = a fresh account funded with the
    budget."""
    warnings = []
    if portfolio is None:
        budget = _f(cfg.get("budget"))
        if not budget:
            raise RiskError("no trader/portfolio.json and no budget in the config: "
                            "nothing to check the orders against")
        return {"cash": budget, "shares": {}, "values": {}, "products": {}}, warnings
    cash = _f(portfolio.get("cash"))
    if cash is None:
        raise RiskError("portfolio.json needs a \"cash\" number")
    shares, values, products = {}, {}, {}
    for p in portfolio.get("positions", []):
        raw = p.get("ticker") or p.get("symbol")
        t, _err = norm_symbol(raw)
        if not t:
            t = str(raw or "").upper()
            if not t:
                continue
        n = _f(p.get("shares", p.get("qty")))
        if n is None:
            n = sum(_f(l.get("shares")) or 0 for l in p.get("lots", []))
        shares[t] = shares.get(t, 0) + n
        if p.get("product"):
            products[t] = str(p["product"]).upper()
        if prices.get(t):
            values[t] = shares[t] * prices[t]
        else:
            basis = sum(_f(l.get("cost")) or 0 for l in p.get("lots", []))
            values[t] = basis
            warnings.append("no price for %s: valued at its cost basis %s" % (t, money(basis)))
    return {"cash": cash, "shares": shares, "values": values, "products": products}, warnings


def rec_day(rec):
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


def rec_is_entry(rec):
    """trader-broker logs the kind trader-risk gave; older records: a buy is an entry."""
    k = rec.get("kind")
    if k:
        return k == "entry"
    return str(rec.get("side", "")).lower() == "buy"


def rec_symbol(rec):
    s, _ = norm_symbol(rec.get("symbol"))
    return s or str(rec.get("symbol", "")).upper()


def placed_today(state, today):
    """Orders recorded as placed today by trader-broker (live or paper)."""
    return [r for r in (state or {}).get("orders", []) if r.get("status") == "placed" and rec_day(r) == today]


# ---------------------------------------------------------------- reading one order

def _leg(o, role):
    for leg in o.get("legs") or []:
        if isinstance(leg, dict) and leg.get("role") == role:
            return leg
    return None


def order_view(o, held_products=None):
    """Both views of an order (the US keys and the Kite keys) -> (facts, problems, warnings)."""
    probs, warns = [], []
    plan = o.get("plan") if isinstance(o.get("plan"), dict) else {}
    tool = str(o.get("tool") or "").lower()
    gtt = tool == "gtt" or o.get("trigger_type") is not None or str(o.get("order_class") or "").lower() == "oco"
    # symbol
    raw = o.get("symbol")
    ts = o.get("tradingsymbol")
    sym, err = norm_symbol(raw) if raw not in (None, "") else norm_symbol(ts)
    if err:
        probs.append(("asset", err))
    if raw not in (None, "") and sym and not str(raw).strip().upper().endswith(".NS"):
        warns.append("the symbol %r has no .NS; read as %s" % (raw, sym))
    if ts not in (None, "") and sym:
        if str(ts).strip().upper() != symbols.nse_code(sym):
            probs.append(("format", "tradingsymbol %r is not the NSE code of %s (%s)"
                          % (ts, sym, symbols.nse_code(sym))))
    exch = str(o.get("exchange") or "NSE").upper()
    # side
    side = str(o.get("side") or "").strip().lower()
    tt = str(o.get("transaction_type") or "").strip().upper()
    if not side and tt:
        side = tt.lower()
    if tt and side and tt.lower() != side:
        probs.append(("format", "side %r and transaction_type %r disagree" % (o.get("side"), tt)))
    # quantity
    q_c, q_k = o.get("qty"), o.get("quantity")
    if gtt and q_k is None:
        q_k = o.get("lower_quantity", o.get("upper_quantity"))
    qty = None
    for label, q in (("qty", q_c), ("quantity", q_k)):
        if q is None:
            continue
        v = _f(q)
        if v is None or v <= 0:
            probs.append(("format", "%s must be a positive whole number of shares, got %r" % (label, q)))
        elif abs(v - round(v)) > 1e-9:
            probs.append(("format", "%s %r: NSE orders are whole shares" % (label, q)))
        elif qty is not None and int(round(v)) != qty:
            probs.append(("format", "qty %r and quantity %r disagree" % (q_c, q_k)))
        else:
            qty = int(round(v))
    if q_k is not None and isinstance(q_k, str):
        warns.append("send quantity as a number (%s), the way Kite's orders tool types it" % q_k)
    if o.get("notional") is not None:
        probs.append(("format", "a rupee amount (notional) is not an NSE order: give a whole-share qty"))
    if qty is None and o.get("notional") is None and not any(p[0] == "format" and "qty" in p[1] for p in probs):
        probs.append(("format", "no quantity: give qty (whole shares)"))
    # order type
    typ = str(o.get("type") or "").strip().lower()
    ktype = str(o.get("order_type") or "").strip().upper()
    if gtt:
        typ = typ or "limit"
        ktype = "GTT"
    else:
        if typ and typ not in TYPE_TO_KITE:
            probs.append(("format", "unknown order type %r" % typ))
        if ktype and ktype not in KITE_TO_TYPE:
            probs.append(("format", "unknown Kite order_type %r (MARKET, LIMIT, SL or SL-M)" % ktype))
        if typ in TYPE_TO_KITE and ktype in KITE_TO_TYPE and TYPE_TO_KITE[typ] != ktype:
            probs.append(("format", "type %r and order_type %r disagree" % (typ, ktype)))
        if not typ and ktype in KITE_TO_TYPE:
            typ = KITE_TO_TYPE[ktype]
        typ = typ or "market"
        ktype = ktype or TYPE_TO_KITE.get(typ, "")
    # prices
    def both(c_key, k_key, what):
        a, b = _f(o.get(c_key)), _f(o.get(k_key))
        if a is not None and b is not None and abs(a - b) > CENT:
            probs.append(("format", "%s %s and %s %s disagree" % (c_key, o.get(c_key), k_key, o.get(k_key))))
        return a if a is not None else b
    limit = trigger = None
    if not gtt:
        limit = both("limit_price", "price", "limit")
        trigger = both("stop_price", "trigger_price", "trigger")
    for k in PRICE_FIELDS:
        if o.get(k) is None or (k == "last_price"):
            continue
        v = _f(o.get(k))
        if v is None or v <= 0:
            if isinstance(o.get(k), str) and o[k].startswith("{"):
                continue
            probs.append(("format", "%s must be a positive price in rupees, got %r" % (k, o.get(k))))
        elif not on_tick(v):
            probs.append(("format", "%s %s is not on the NSE tick (₹%s at that price)"
                          % (k, o.get(k), _num(market.tick_size(v)))))
    if not gtt:
        if ktype in ("LIMIT", "SL") and limit is None:
            probs.append(("format", "a %s order needs a limit price (price / limit_price)" % ktype))
        if ktype in ("SL", "SL-M") and trigger is None:
            probs.append(("format", "a %s order needs a trigger (trigger_price / stop_price)" % ktype))
        if ktype == "SL" and limit and trigger:
            if side == "buy" and trigger > limit + CENT:
                probs.append(("format", "an SL buy needs its trigger %s at or below its limit %s"
                              % (_num(trigger), _num(limit))))
            if side == "sell" and trigger < limit - CENT:
                probs.append(("format", "an SL sell needs its trigger %s at or above its limit %s"
                              % (_num(trigger), _num(limit))))
        if ktype in ("MARKET", "SL-M"):
            mp = o.get("market_protection")
            if mp is None or _f(mp) in (None, 0):
                probs.append(("format", "a %s order through the Kite API needs market_protection (-1 = auto); "
                              "use a marketable LIMIT instead (trader-budget does)" % ktype))
            else:
                warns.append("%s order: it fills at whatever the market gives inside the protection band" % ktype)
    # validity
    tif = str(o.get("time_in_force") or "").strip().lower()
    val = str(o.get("validity") or "").strip().upper()
    if gtt:
        if tif and tif not in ("gtc", "day"):
            probs.append(("format", "a GTT is good till triggered (time_in_force gtc), got %r" % tif))
    else:
        if tif == "gtc":
            probs.append(("format", "Kite has no good-till-cancelled order; use a GTT (CNC) for a resting stop "
                          "and target"))
        elif tif and tif not in TIF_TO_KITE:
            probs.append(("format", "unknown time_in_force %r (day or ioc on NSE)" % tif))
        if val and val not in ("DAY", "IOC", "TTL"):
            probs.append(("format", "unknown validity %r (DAY, IOC or TTL)" % val))
        if tif in TIF_TO_KITE and val in ("DAY", "IOC") and TIF_TO_KITE[tif] != val:
            probs.append(("format", "time_in_force %r and validity %r disagree" % (tif, val)))
    if o.get("extended_hours"):
        probs.append(("format", "NSE has no extended hours; queue a CNC order as an AMO (\"variety\": \"amo\")"))
    # variety, product, exchange
    variety = str(o.get("variety") or "regular").strip().lower()
    if variety in BAD_VARIETY:
        probs.append(("format", "variety %r is %s; this pack uses regular orders (and AMOs for CNC)"
                      % (variety, BAD_VARIETY[variety])))
    elif variety not in ("regular", "amo"):
        probs.append(("format", "unknown variety %r (regular or amo)" % variety))
    if o.get("autoslice"):
        probs.append(("format", "autoslice splits an order into many; not used here"))
    product = str(o.get("product") or plan.get("product") or "").strip().upper()
    if not product and side == "sell" and sym and held_products and held_products.get(sym):
        product = held_products[sym]
        warns.append("no product on the order: taken as %s, the product of the %s you hold" % (product, sym))
    if not product:
        probs.append(("format", "no product: say MIS (intraday) or CNC (delivery)"))
    elif product == "NRML":
        probs.append(("asset", "product NRML is for F&O; this pack trades the NSE cash market (MIS or CNC)"))
    elif product == "MTF":
        probs.append(("margin", "product MTF is margin trading funding (borrowed money)"))
    elif product not in PRODUCTS:
        probs.append(("format", "unknown product %r (MIS or CNC)" % product))
    if variety == "amo" and product == "MIS":
        probs.append(("format", "an AMO is for CNC (delivery) orders here; an intraday MIS entry waits for 09:30"))
    if gtt and product == "MIS":
        probs.append(("format", "Kite has no GTT for MIS (intraday): protect it with an SL sell after the fill"))
    return {"sym": sym, "raw": raw if raw not in (None, "") else ts, "exchange": exch, "side": side, "qty": qty,
            "type": typ, "ktype": ktype, "limit": limit, "trigger": trigger, "tif": tif, "variety": variety,
            "product": product, "gtt": gtt, "tool": tool, "mode": str(o.get("mode") or "").lower(),
            "plan": plan}, probs, warns


def asset_problems(v, o, c):
    """(reasons, warnings) about what the symbol is."""
    reasons, warns = [], []
    raw = str(v["raw"] or "").strip().upper().replace(" ", "")
    exch = v["exchange"]
    code = raw[:-3] if raw.endswith(".NS") else raw
    deriv = exch in ("NFO", "BFO") or OPTION_RE.match(code) or FUTURE_RE.match(code)
    if deriv:
        if not c.get("allow_options"):
            reasons.append("asset: %s is an option or future (F&O); F&O is off (\"allow_options\": false). This "
                           "pack trades NSE cash-market stocks" % (v["raw"] or "?"))
        else:
            warns.append("F&O order: options can lose 100% of what you pay, futures more")
        return reasons, warns
    if exch != "NSE":
        if exch in ("MCX", "CDS"):
            reasons.append("asset: exchange %s is commodities or currency; this pack trades NSE stocks only" % exch)
        else:
            reasons.append("asset: exchange %s; this pack trades NSE (exchange \"NSE\") only" % exch)
    if raw and ("/" in raw or raw.endswith("INR") and raw[:-3] in ("BTC", "ETH", "USDT", "SOL", "DOGE", "XRP")):
        reasons.append("asset: %s looks like crypto; this pack trades NSE stocks only" % v["raw"])
    return reasons, warns


# ---------------------------------------------------------------- intraday shorts

def short_problems(o, v, plan, stop_leg, stop_trig, ref):
    """Why a SELL that opens a short cannot pass, or [] (docs/design/shorts-zones.md): it must be an intraday
    MIS order with ONE SL BUY stop leg above the entry, placed after the sale fills, and not a swing plan. A CNC
    (delivery) short is always blocked: NSE cash shares can be sold short only intraday."""
    out = []
    product = v["product"]
    if product == "CNC":
        return ["short: a delivery (CNC) short sale is never allowed: NSE cash-market shares can be sold short only "
                "intraday (MIS) and must be bought back the same day; a delivery short that is not covered goes to "
                "NSE's auction with a penalty. If you hold %s, record the fill first (ticket.py fill)" % v["sym"]]
    if product != "MIS":
        return ["short: a short sale must be intraday (product MIS)"]
    mode = str(plan.get("mode") or "").lower()
    hold, day = str(plan.get("hold_until") or ""), str(plan.get("date") or "")
    if mode == "swing" or (hold and day and hold[:10] > day[:10]) or v["variety"] == "amo":
        out.append("short: this is a swing (or AMO) plan; shorts are intraday only (MIS, covered the same day)")
    if not stop_leg:
        out.append("short: an intraday short needs its stop: an SL BUY leg above the entry, placed right after the "
                   "sale fills (trader-budget writes it from a short plan)")
        return out
    a = stop_leg.get("args") or {}
    if str(a.get("transaction_type") or "").upper() != "BUY":
        out.append("short: the stop leg of a short must be an SL BUY")
    if str(a.get("order_type") or "").upper() not in ("SL", "SL-M"):
        out.append("short: the stop leg of a short must be an SL (stop-loss) BUY order")
    if str(stop_leg.get("when") or "") != "after_entry_fill":
        out.append("short: the SL BUY stop must wait for the sale to fill (\"when\": \"after_entry_fill\")")
    if stop_trig is None or (ref is not None and stop_trig <= ref + CENT):
        out.append("short: the stop %s must be above the entry %s for a short" % (
            rupees(stop_trig) if stop_trig is not None else "(none)", rupees(ref) if ref else "?"))
    return out


# ---------------------------------------------------------------- the check

def check(orders, cfg, portfolio=None, prices=None, state=None, today=None, now=None, price_times=None,
          created_at=None):
    """Pure function (no network). Returns {"results": [...], "pass": n, "block": n, "warnings": [...]}.

    now          aware datetime (default market.now_ist()); its IST date is "today"
    price_times  {SYM.NS: aware time of that price}; None = every price counts as fresh
    created_at   the orders file's created_at (ISO): the session of an intraday order without plan.date"""
    c, cfg_notes = rules(cfg)
    if portfolio is None and not _f(c.get("budget")):
        fb = plan_budget(orders)
        if fb:
            c["budget"] = fb
            cfg_notes.append("budget: no budget in trader/config.json, so the %s budget trader-budget sized the "
                             "order with (the plan's capital) is used; copy config.example.json to "
                             "trader/config.json to set your own limits" % money(fb))
    created = parse_time(created_at) if created_at else None
    clean = {}
    for k, val in (prices or {}).items():
        s, _ = norm_symbol(k)
        if s and _f(val):
            clean[s] = float(_f(val))
    prices = clean
    if price_times is not None:
        price_times = {norm_symbol(k)[0] or str(k).upper(): v for k, v in price_times.items()}
    now = market.as_ist(now) if now is not None else parse_now(None)
    today = today or now.date().isoformat()
    acct, top_warn = account(c, portfolio, prices)
    top_warn = cfg_notes + top_warn
    blocked = set()
    for b in c.get("blocked") or []:
        s, _ = norm_symbol(b)
        blocked.add(s or str(b).upper())
    done_today = placed_today(state, today)
    count_today = len(done_today)
    entries_today = [r for r in done_today if rec_is_entry(r)]
    loss_today = 0.0
    for r in entries_today:
        ml = _f(r.get("max_loss_net", r.get("max_loss")))
        if ml is None:
            top_warn.append("an entry placed today (%s %s) has no max loss in the log; not counted in "
                            "the daily loss" % (r.get("side"), r.get("symbol")))
        else:
            loss_today += ml
    placed_keys = {(rec_symbol(r), str(r.get("side", "")).lower()) for r in done_today}
    total0 = acct["cash"] + sum(acct["values"].values())
    trade_cap, trade_cap_how = per_trade_cap(c, total0)
    day_cap = daily_cap(c, trade_cap)
    seen = set()
    results = []
    batch_entries, batch_loss = 0, 0.0
    if not c.get("paper", True):
        top_warn.append("LIVE account (\"paper\": false): these orders use real money")

    def fresh(sym):
        if sym not in prices:
            return None
        if price_times is None:
            return prices[sym]
        t = price_times.get(sym)
        if t is None:
            return None
        age = (now - t).total_seconds()
        return prices[sym] if -60 <= age <= FRESH_MINUTES * 60 else None

    open_now = market.session_status(now)["state"] == "open"
    last_session = market.last_completed_session(now)

    def latest(sym):
        """The price to test the stop and target against: a fresh one; with NSE shut, the last session's."""
        p = fresh(sym)
        if p is not None or sym not in prices or open_now or price_times is None:
            return p
        t = price_times.get(sym)
        if t is not None and t <= now + datetime.timedelta(minutes=1) and t.date() >= last_session:
            return prices[sym]
        return None

    for i, o in with_tick_refs(orders):
        reasons, warns, info = [], [], []
        later = []                       # entry-only reasons, turned into warnings for an exit
        if not isinstance(o, dict):
            results.append({"index": i, "symbol": "", "side": "", "kind": "entry", "amount": "?", "verdict": "BLOCK",
                            "reasons": ["format: order %d is not a JSON object" % i], "warnings": [], "info": [],
                            "fingerprint": "", "value": None, "value_usd": None})
            continue
        v, probs, vwarns = order_view(o, acct["products"])
        warns.extend(vwarns)
        sym, side, q, typ, product = v["sym"], v["side"], v["qty"], v["type"], v["product"]
        plan = v["plan"]
        oc = str(o.get("order_class") or "").strip().lower()
        stop_leg, target_leg = _leg(o, "stop"), _leg(o, "target")
        gtt_leg = _leg(o, "gtt_oco")
        bracket = oc == "bracket" or (not oc and (o.get("take_profit_limit_price") is not None
                                                  or o.get("stop_loss_stop_price") is not None))
        value = None
        for kind_, text in probs:
            (later if kind_ == "margin" and c.get("allow_margin") else reasons).append("%s: %s" % (kind_, text))
        if not sym and not any(r.startswith("asset:") for r in reasons):
            reasons.append("format: no symbol")
        if side not in ("buy", "sell"):
            reasons.append("format: side must be buy or sell, got %r" % o.get("side", o.get("transaction_type")))
        a_r, a_w = asset_problems(v, o, c)
        reasons.extend(a_r)
        warns.extend(a_w)
        unlisted = None
        if sym and not a_r and not any(r.startswith("asset:") for r in reasons) and listed_on_nse(sym) is False:
            unlisted = ("asset: %s is not in NSE's EQ-series equity list (nsetrader/data/equity_list.csv, from NSE's "
                        "EQUITY_L): this pack trades NSE-listed stocks only. If it listed recently, refresh the list: "
                        "python3 -m nsetrader universe --name all --refresh" % symbols.nse_code(sym))

        # bracket legs: the US summary keys and the Kite legs must say the same thing
        stop_trig = _f(o.get("stop_loss_stop_price"))
        stop_lim = _f(o.get("stop_loss_limit_price"))
        target = _f(o.get("take_profit_limit_price"))
        if v["gtt"]:
            stop_trig = stop_trig or _f(o.get("lower_trigger_value"))
            stop_lim = stop_lim or _f(o.get("lower_limit_price"))
            target = target or _f(o.get("upper_trigger_value"))
        if stop_leg:
            a = stop_leg.get("args") or {}
            lt, ll = _f(a.get("trigger_price")), _f(a.get("price"))
            if stop_trig is not None and lt is not None and abs(lt - stop_trig) > CENT:
                reasons.append("format: the stop leg's trigger %s differs from stop_loss_stop_price %s"
                               % (_num(lt), _num(stop_trig)))
            if stop_lim is not None and ll is not None and abs(ll - stop_lim) > CENT:
                reasons.append("format: the stop leg's limit %s differs from stop_loss_limit_price %s"
                               % (_num(ll), _num(stop_lim)))
            stop_trig = stop_trig if stop_trig is not None else lt
            stop_lim = stop_lim if stop_lim is not None else ll
            want_tt = "BUY" if side == "sell" else "SELL"
            if str(a.get("transaction_type", want_tt)).upper() != want_tt:
                reasons.append("format: the stop leg of a %s must be a %s" % (side or "buy", want_tt))
            if str(stop_leg.get("when") or "") == "now" and side == "buy":
                reasons.append("format: the stop leg must wait for the entry fill (\"when\": \"after_entry_fill\"); a "
                               "sell stop placed first would open a short if it triggered")
            if str(stop_leg.get("when") or "") == "now" and side == "sell":
                reasons.append("format: the stop leg must wait for the short sale to fill (\"when\": "
                               "\"after_entry_fill\"); a buy stop placed first would open a long if it triggered")
            lq = _f(a.get("quantity"))
            if lq is not None and q is not None and int(round(lq)) != q:
                reasons.append("format: the stop leg is for %s shares, the entry for %d" % (_num(lq), q))
            lp = str(a.get("product") or product).upper()
            if product and lp != product:
                reasons.append("format: the stop leg's product %s differs from the entry's %s" % (lp, product))
            if a.get("tradingsymbol") and sym and str(a["tradingsymbol"]).upper() != symbols.nse_code(sym):
                reasons.append("format: the stop leg is for %s, not %s" % (a["tradingsymbol"], sym))
        if target_leg:
            a = target_leg.get("args") or {}
            tp = _f(a.get("price"))
            if target is not None and tp is not None and abs(tp - target) > CENT:
                reasons.append("format: the target leg's price %s differs from take_profit_limit_price %s"
                               % (_num(tp), _num(target)))
            target = target if target is not None else tp
        if gtt_leg:
            a = gtt_leg.get("args") or {}
            if str(a.get("product") or "").upper() == "MIS":
                reasons.append("format: Kite has no GTT for MIS (intraday)")
            for k, mine in (("lower_trigger_value", stop_trig), ("upper_trigger_value", target)):
                lv = _f(a.get(k))
                if lv is not None and mine is not None and abs(lv - mine) > CENT:
                    reasons.append("format: the GTT leg's %s %s differs from the order's %s"
                                   % (k, _num(lv), _num(mine)))
            stop_trig = stop_trig if stop_trig is not None else _f(a.get("lower_trigger_value"))
            stop_lim = stop_lim if stop_lim is not None else _f(a.get("lower_limit_price"))
            target = target if target is not None else _f(a.get("upper_trigger_value"))
            for k in ("lower_quantity", "upper_quantity"):
                lq = _f(a.get(k))
                if lq is not None and q is not None and int(round(lq)) != q:
                    reasons.append("format: the GTT leg's %s %s differs from the entry's %d shares" % (k, _num(lq), q))
        for leg in o.get("legs") or []:
            if not isinstance(leg, dict):
                reasons.append("format: a leg is not a JSON object")
                continue
            la = leg.get("args") if isinstance(leg.get("args"), dict) else {}
            if str(la.get("order_type") or "").upper() in ("MARKET", "SL-M") and _f(la.get("market_protection")) in (None, 0):
                reasons.append("format: the %s leg is %s without market_protection (-1 = auto); Kite's API rejects it"
                               % (leg.get("role"), la.get("order_type")))
            for k in ("price", "trigger_price", "lower_trigger_value", "lower_limit_price", "upper_trigger_value",
                      "upper_limit_price"):
                lv = la.get(k)
                if lv is None or (isinstance(lv, str) and lv.startswith("{")):
                    continue
                fv = _f(lv)
                if fv is None or fv <= 0:
                    reasons.append("format: the %s leg's %s must be a positive price, got %r" % (leg.get("role"), k, lv))
                elif not on_tick(fv):
                    reasons.append("format: the %s leg's %s %s is not on the NSE tick (₹%s at that price)"
                                   % (leg.get("role"), k, _num(fv), _num(market.tick_size(fv))))
        if bracket and not v["gtt"]:
            if o.get("take_profit_limit_price") is None and target_leg is None:
                reasons.append("format: a bracket needs a target (take_profit_limit_price or a target leg)")
            if o.get("stop_loss_stop_price") is None and stop_leg is None and gtt_leg is None:
                reasons.append("format: a bracket needs a stop (stop_loss_stop_price or a stop leg)")
            if v["tif"] not in ("", "day") and product == "MIS":
                reasons.append("format: an intraday bracket is a DAY order, got %r" % v["tif"])
        if stop_lim is not None and stop_trig is not None and stop_lim > stop_trig + CENT and side == "buy":
            reasons.append("format: the stop's limit %s is above its trigger %s; a sell SL needs trigger >= limit"
                           % (_num(stop_lim), _num(stop_trig)))
        if stop_lim is not None and stop_trig is not None and stop_lim < stop_trig - CENT and side == "sell" \
                and stop_leg is not None:
            reasons.append("format: the stop's limit %s is below its trigger %s; a buy SL needs limit >= trigger"
                           % (_num(stop_lim), _num(stop_trig)))
        if o.get("stop_loss_limit_price") is not None and o.get("stop_loss_stop_price") is None and not stop_leg:
            reasons.append("format: stop_loss_limit_price needs a stop_loss_stop_price")

        # the reference price: what one share costs to get in (worst case) and what we expect
        plan_entry = _f(plan.get("entry"))
        live = fresh(sym) if sym else None
        ref, ref_from = None, None
        if v["gtt"]:
            ref, ref_from = _f(o.get("last_price")) if _f(o.get("last_price")) else live, "price"
        elif v["ktype"] in ("LIMIT", "SL") and v["limit"]:
            ref, ref_from = v["limit"], "limit"
        elif v["ktype"] == "SL-M" and v["trigger"]:
            ref, ref_from = v["trigger"], "stop price"
        worst_of = min if side == "sell" else max          # a sale's worst price is the lower one
        if ref is None:
            cands = [(p, w) for p, w in ((plan_entry, "plan"), (live, "price")) if p]
            if cands:
                ref, ref_from = worst_of(cands, key=lambda x: x[0])
                if live and ref_from == "price" and plan_entry and side != "sell" and live > plan_entry + CENT:
                    info.append("%s last %s is above the plan's entry %s: the risk is measured from %s"
                                % (sym, rupees(live), rupees(plan_entry), rupees(ref)))
            elif sym in prices:
                ref, ref_from = prices[sym], "stale price"
        expected = ref
        exp_from = ref_from
        if ref_from in ("limit", "stop price"):
            cands = [(p, w) for p, w in ((plan_entry, "plan"), (live, "price")) if p]
            if cands:
                expected, exp_from = worst_of(cands, key=lambda x: x[0])
                if (expected < ref) if side == "sell" else (expected > ref):
                    expected, exp_from = ref, ref_from
        if plan_entry and live is None and sym in prices and price_times is not None and v["ktype"] == "MARKET":
            warns.append("the %s price in trader/prices.json is older than %d minutes: not used"
                         % (sym, FRESH_MINUTES))
        if q and ref:
            value = q * ref

        # entry or exit
        held = acct["shares"].get(sym, 0.0)
        held_value = acct["values"].get(sym, 0.0)
        exiting = False
        if side == "sell" and held > 1e-9 and q is not None:
            exiting = q <= held + 1e-9
        if side == "buy" and held < -1e-9 and q is not None:
            exiting = q <= -held + 1e-9                      # buying back (covering) an intraday short
        kind = "exit" if exiting else "entry"
        if unlisted:
            (reasons if kind == "entry" else warns).append(unlisted if kind == "entry" else
                                                           "exit, not blocked: " + unlisted)
        if kind == "entry" and value is None and q:
            later.append("price: no price for %s to size a %d-share order; add it to trader/prices.json "
                         "(trader-alerts: alerts.py quote %s --write) or run check.py --quote" % (sym, q, sym))
        if kind == "exit" and v["gtt"] and ref:
            for k, lvl in (("stop", stop_trig), ("target", target)):
                if lvl and abs(lvl - ref) / ref * 100 < GTT_MIN_GAP_PCT - 1e-9:
                    reasons.append("format: the GTT %s trigger %s is %.2f%% from the last price %s; Kite disables a "
                                   "GTT within %.2f%%" % (k, rupees(lvl), abs(lvl - ref) / ref * 100, rupees(ref),
                                                          GTT_MIN_GAP_PCT))

        # blocked list and size
        if sym in blocked:
            later.append("blocked: %s is on your blocked list" % sym)
        if value is not None:
            mn, mx = _f(c.get("min_order")), _f(c.get("max_order"))
            if mn and value < mn - CENT:
                later.append("size: %s is under your %s minimum order" % (money(value), money(mn)))
            if mx and value > mx + CENT:
                later.append("size: %s is over your %s max order" % (money(value), money(mx)))

        # account effects, simulated in order
        cash = acct["cash"]
        total = cash + sum(acct["values"].values())
        buffer_inr = total * float(c.get("cash_buffer_pct") or 0) / 100.0
        if value is not None and side == "buy" and kind == "entry":
            after_cash = cash - value
            if after_cash < -CENT and not c.get("allow_margin"):
                later.append("cash: needs %s but only %s cash; that would be margin or MIS leverage (borrowed money, "
                             "up to 5x at Indian brokers); this pack uses none" % (money(value), money(cash)))
            elif after_cash < buffer_inr - CENT:
                later.append("cash: leaves %s cash, under your %s%% buffer of %s"
                             % (money(max(after_cash, 0)), _pct(c["cash_buffer_pct"]), money(buffer_inr)))
            pos_after = held_value + value
            limit = total * float(c.get("max_position_pct") or 100) / 100.0
            if total > 0 and pos_after > limit + CENT:
                later.append("position: %s would be %s, %.1f%% of the %s account, over your %s%% cap"
                             % (sym, money(pos_after), 100.0 * pos_after / total, money(total),
                                _pct(c["max_position_pct"])))
        short_entry = False
        if side == "sell" and sym and kind == "entry":
            over = (q > held + 1e-9) if q is not None else held <= 0
            planned = (str(plan.get("direction") or "").lower() == "short"
                       or str(plan.get("side") or "").lower() in ("short", "sell")
                       or str(o.get("position_side") or "").lower() == "short"
                       or (stop_leg is not None and str((stop_leg.get("args") or {}).get("transaction_type") or "")
                           .upper() == "BUY"))
            if over and not planned:
                if v["product"] == "CNC" or not c.get("allow_short"):
                    reasons.append("short: selling more %s than you hold (%s shares); that is not a planned intraday "
                                   "short (an MIS sale with its SL BUY stop leg, from a short plan through "
                                   "trader-budget), and a delivery (CNC) short is never allowed. If you bought it, "
                                   "record the fill first (ticket.py fill)" % (sym, _num(held)))
            elif over:
                short_entry = True
                why_not = short_problems(o, v, plan, stop_leg, stop_trig, ref)
                if why_not:
                    reasons.extend(why_not)
                elif value is not None:
                    after_cash = cash - value
                    if after_cash < -CENT and not c.get("allow_margin"):
                        later.append("cash: a short sale worth %s needs that much cash behind it (this pack uses no "
                                     "leverage), and there is only %s" % (money(value), money(cash)))
                    elif after_cash < buffer_inr - CENT:
                        later.append("cash: a short sale worth %s leaves %s of cash unpledged, under your %s%% buffer "
                                     "of %s" % (money(value), money(max(after_cash, 0)), _pct(c["cash_buffer_pct"]),
                                                money(buffer_inr)))

        # day-trade checks: stop, loss, reward:risk, daily loss, trades, window
        max_loss = max_loss_net = chg = risk_ps = rr = rr_worst = None
        stop = stop_trig if stop_trig is not None else _f(plan.get("stop"))
        stop_worst = stop_lim if stop_lim is not None else stop
        if target is None:
            target = _f(plan.get("target"))
        if kind == "entry" and side in ("buy", "sell"):
            long = side == "buy"
            later.extend(stale_reasons(now, product, v["variety"], plan, created))
            last_px = latest(sym) if sym else None
            if last_px is not None and not long and stop and short_entry:
                if last_px >= stop - CENT:
                    later.append("stopped out: %s last %s is at or above the stop %s: the short has failed, and the "
                                 "stop-loss buy cannot sit above the market (Kite rejects an SL buy whose trigger is "
                                 "below the last price, or it fires at once). Skip it or make a new plan"
                                 % (sym, rupees(last_px), rupees(stop)))
                elif target and last_px <= target + CENT:
                    later.append("target: %s last %s is already at or below the short's target %s: the fall has "
                                 "happened. Skip it or make a new plan" % (sym, rupees(last_px), rupees(target)))
            if last_px is not None and long and stop:
                if last_px <= stop + CENT:
                    later.append("stopped out: %s last %s is at or below the stop %s: the setup has failed, and the "
                                 "stop-loss sell cannot sit under the market (Kite rejects an SL sell whose trigger is "
                                 "above the last price, or it fires at once), so the max loss would mean nothing. Skip "
                                 "it or make a new plan" % (sym, rupees(last_px), rupees(stop)))
                elif target and last_px >= target - CENT:
                    later.append("target: %s last %s is already at or above the target %s: the move has happened. "
                                 "Skip it or make a new plan" % (sym, rupees(last_px), rupees(target)))
            pstop = _f(plan.get("stop"))
            if stop_trig is not None and pstop and abs(stop_trig - pstop) > CENT:
                warns.append("the stop leg %s differs from the plan's stop %s: the leg is the one the broker uses"
                             % (rupees(stop_trig), rupees(pstop)))
            if stop is not None and stop_trig is None:
                warns.append("the stop %s is in the plan only, not in the order's legs: set a stop alert "
                             "(trader-alerts: alerts.py add --from-plan) and a stop-loss order after the fill"
                             % rupees(stop))
            if not stop:
                if c.get("require_stop", True):
                    later.append("stop: no stop. Every entry needs one (\"require_stop\": true): a stop leg from "
                                 "trader-exit and trader-budget")
                else:
                    warns.append("no stop: the max loss is not capped, so it is not counted in the daily loss")
            elif ref:
                if (long and stop >= ref - CENT) or (not long and stop <= ref + CENT):
                    later.append("stop: the stop %s must be %s the entry %s for a %s"
                                 % (rupees(stop), "below" if long else "above", rupees(ref), side))
                else:
                    risk_c = int(round(abs(ref - stop_worst) * 100))
                    risk_ps = risk_c / 100.0
                    shares = q or 0
                    max_loss = round(shares * risk_ps, 2)
                    chg = 0.0
                    if shares and product in PRODUCTS:
                        try:
                            if long:
                                chg = costs.charges(shares * ref, shares * stop_worst, product)["total"]
                            else:       # a short: the sale is the sell leg, the cover at the stop the buy leg
                                chg = costs.charges(shares * stop_worst, shares * ref, product)["total"]
                        except (ValueError, KeyError):
                            chg = 0.0
                    max_loss_net = round(max_loss + chg, 2)
                    if trade_cap and max_loss_net > trade_cap + CENT:
                        later.append("loss: %s shares x %s risk a share = %s at the stop, plus %s charges = %s, over "
                                     "your %s %s" % (_num(shares), rupees(risk_ps), money(max_loss), money(chg),
                                                     money(max_loss_net), money(trade_cap),
                                                     "max loss per trade" if trade_cap_how == "max loss per trade"
                                                     else "per-trade risk (%s)" % trade_cap_how))
                    min_rr = _f(c.get("min_reward_risk"))
                    exp = expected or ref
                    if target:
                        if (long and target <= exp + CENT) or (not long and target >= exp - CENT):
                            later.append("target: the target %s must be %s the entry %s"
                                         % (rupees(target), "above" if long else "below", rupees(exp)))
                        elif abs(exp - stop) > CENT:
                            rr = round(int(round(abs(target - exp) * 100)) / float(int(round(abs(exp - stop) * 100))), 2)
                            if min_rr and rr < min_rr - 1e-9:
                                later.append("reward:risk: %.2f (target %s, entry %s, stop %s) is under your minimum %s"
                                             % (rr, rupees(target), rupees(exp), rupees(stop), _num(min_rr)))
                            if not long and (abs(ref - exp) > CENT or abs(stop_worst - stop) > CENT) \
                                    and stop_worst - ref > CENT and ref - target > CENT:
                                rr_worst = round(int(round((ref - target) * 100)) /
                                                 float(int(round((stop_worst - ref) * 100))), 2)
                                if min_rr and rr_worst < min_rr - 1e-9 and not (rr < min_rr - 1e-9):
                                    warns.append("worst case reward:risk %.2f is under your minimum %s: sold at its "
                                                 "limit %s and stopped at the stop's buy limit %s"
                                                 % (rr_worst, _num(min_rr), rupees(ref), rupees(stop_worst)))
                            if long and (abs(ref - exp) > CENT or abs(stop_worst - stop) > CENT) \
                                    and ref - stop_worst > CENT:
                                rr_worst = round(int(round((target - ref) * 100)) /
                                                 float(int(round((ref - stop_worst) * 100))), 2)
                                if min_rr and rr_worst < min_rr - 1e-9 and not (rr < min_rr - 1e-9):
                                    warns.append("worst case reward:risk %.2f is under your minimum %s: filled at its "
                                                 "limit %s and stopped at the stop's limit %s, the trade makes %s a "
                                                 "share at the target %s and loses %s at the stop (the %.2f above is "
                                                 "from the expected fill %s to the trigger %s)"
                                                 % (rr_worst, _num(min_rr), rupees(ref), rupees(stop_worst),
                                                    rupees(target - ref), rupees(target), rupees(ref - stop_worst),
                                                    rr, rupees(exp), rupees(stop)))
                    elif min_rr:
                        later.append("reward:risk: no target to measure it against (min_reward_risk %s)" % _num(min_rr))
            if day_cap and max_loss_net is not None:
                used = loss_today + batch_loss
                if used + max_loss_net > day_cap + CENT:
                    later.append("daily loss: %s already at risk today plus %s for this one = %s, over your %s "
                                 "daily loss limit" % (money(used), money(max_loss_net), money(used + max_loss_net),
                                                       money(day_cap)))
            cap_t = int(c.get("max_trades_per_day") or 0)
            if cap_t and len(entries_today) + batch_entries >= cap_t:
                later.append("trades: %d entries placed today plus %d passed earlier in this batch, your limit "
                             "is %d a day" % (len(entries_today), batch_entries, cap_t))
            if product in PRODUCTS and sym:
                w_r, w_w = window_check(now, c, product, v["variety"], sym, o.get("flat_by") or plan.get("flat_by"))
                later.extend(w_r)
                warns.extend(w_w)
            if stop and ref and risk_ps:
                ent = "entry %s (%s)" % (rupees(ref), REF_WORDS.get(ref_from, ref_from))
                if expected and abs(expected - ref) > CENT:
                    ent += ", expected %s (%s)" % (rupees(expected), REF_WORDS.get(exp_from, exp_from))
                stp = "stop %s" % rupees(stop)
                if stop_worst != stop:
                    stp += " (limit %s)" % rupees(stop_worst)
                info.append("%s, %s, target %s: risk %s a share%s"
                            % (ent, stp, rupees(target) if target else "none", rupees(risk_ps),
                               " to the stop's limit" if stop_worst != stop else ""))
                info.append("max loss %s + %s charges = %s%s, reward:risk %s%s%s"
                            % (money(max_loss), money(chg or 0), money(max_loss_net),
                               (" (limit %s)" % money(trade_cap)) if trade_cap else "",
                               ("%.2f" % rr) if rr is not None else "n/a",
                               (" (min %s)" % _num(c["min_reward_risk"])) if _f(c.get("min_reward_risk")) else "",
                               (", worst case %.2f (the limit to the target vs to the stop's limit)" % rr_worst)
                               if rr_worst is not None else ""))
            if day_cap or cap_t:
                info.append("today before this: %d of %s trades, %s of %s daily loss"
                            % (len(entries_today) + batch_entries, cap_t or "unlimited",
                               money(loss_today + batch_loss), money(day_cap) if day_cap else "no limit on"))
            if product == "MIS" and kind == "entry":
                eff, _r, fb_notes = flat_by_check(c, o.get("flat_by") or plan.get("flat_by"), now.date())
                info.append("MIS (intraday): %s by %s IST today, win or lose%s"
                            % ("a short sale bought back (covered)" if short_entry else "flat",
                               hm(eff), " (not 15:15: the closing-auction rule until 4-Dec-2026)" if fb_notes else ""))
            elif product == "CNC" and kind == "entry":
                info.append("CNC (delivery, swing): not bound by the 09:30-14:30 intraday window; the stop and "
                            "target go on a GTT after the fill")

        # duplicates and the daily order limit
        key = (sym, side)
        if key in seen:
            later.append("duplicate: a second %s %s in this batch" % (side, sym))
        if key in placed_keys:
            later.append("duplicate: a %s %s was already placed today" % (side, sym))
        passed_so_far = sum(1 for r in results if r["verdict"] == "PASS")
        cap_n = int(c.get("max_orders_per_day") or 0)
        if cap_n and count_today + passed_so_far >= cap_n:
            later.append("daily limit: %d placed today plus %d passed earlier in this batch, "
                         "your limit is %d a day" % (count_today, passed_so_far, cap_n))
        seen.add(key)

        if kind == "entry":
            reasons.extend(later)
        else:
            warns.extend("exit, not blocked: " + x for x in later)

        verdict = "BLOCK" if reasons else "PASS"
        if verdict == "PASS":
            if kind == "entry" and side in ("buy", "sell"):
                batch_entries += 1
                batch_loss += max_loss_net or 0.0
            if value is not None and q is not None:
                if side == "buy":
                    acct["cash"] -= value
                    acct["values"][sym] = acct["values"].get(sym, 0.0) + value
                    acct["shares"][sym] = held + q
                elif side == "sell" and short_entry:
                    acct["cash"] -= value                     # the cash that backs the short (no leverage)
                    acct["shares"][sym] = held - q
                elif side == "sell":
                    acct["cash"] += value
                    acct["values"][sym] = max(acct["values"].get(sym, 0.0) - value, 0.0)
                    acct["shares"][sym] = held - q
        results.append({
            "index": i, "symbol": sym or str(v["raw"] or ""), "side": side, "kind": kind,
            "amount": ("%d shares" % q) if q is not None else "?",
            "exchange": v["exchange"], "tradingsymbol": symbols.nse_code(sym) if sym else None,
            "product": product or None, "variety": v["variety"], "order_type": v["ktype"] or None,
            "value": round(value, 2) if value is not None else None,
            "value_usd": round(value, 2) if value is not None else None,
            "entry_ref": round(ref, 2) if ref else None, "entry_ref_from": ref_from,
            "entry_expected": round(expected, 2) if expected else None,
            "stop": stop, "stop_limit": stop_worst if stop_worst != stop else None, "target": target,
            "risk_per_share": risk_ps, "max_loss": max_loss, "charges_at_stop": chg, "max_loss_net": max_loss_net,
            "reward_risk": rr, "reward_risk_worst": rr_worst, "fingerprint": fingerprint(o), "verdict": verdict,
            "short": bool(short_entry),
            "reasons": reasons, "warnings": warns, "info": info,
        })

    now_s = now.strftime("%Y-%m-%d %H:%M")
    return {
        "date": today,
        "now_ist": now_s,
        "now_new_york": now_s,
        "timezone": "IST (UTC+05:30)",
        "currency": "INR",
        "exchange": "NSE",
        "market": {k: market.session_status(now).get(k) for k in ("state", "holiday_name", "flat_by",
                                                                  "entry_window", "next_open")},
        "paper": bool(c.get("paper", True)),
        "results": results,
        "pass": sum(1 for r in results if r["verdict"] == "PASS"),
        "block": sum(1 for r in results if r["verdict"] == "BLOCK"),
        "warnings": top_warn,
        "cash_after": round(acct["cash"], 2),
        "limits": {"max_loss_per_trade": trade_cap, "max_daily_loss": day_cap,
                   "max_trades_per_day": int(c.get("max_trades_per_day") or 0)},
        "today": {"orders_placed": count_today, "entries_placed": len(entries_today),
                  "loss_at_risk": round(loss_today, 2), "day_trades_5d": None},
        "disclaimer": DISCLAIMER,
    }


def report(res):
    lines = []
    for n in res.get("notes") or []:
        lines.append("Note: " + n)
    for w in res["warnings"]:
        lines.append("WARNING: " + w)
    if res["warnings"] or res.get("notes"):
        lines.append("")
    for r in res["results"]:
        what = r["kind"]
        if r.get("product"):
            what += " (%s)" % {"MIS": "MIS intraday", "CNC": "CNC delivery"}.get(r["product"], r["product"])
        lines.append("%-5s #%d %s %s %s, %s" % (r["verdict"], r["index"], r["side"], r["symbol"], r["amount"], what))
        for x in r.get("info", []):
            lines.append("          " + x)
        for x in r["reasons"]:
            lines.append("        - " + x)
        for x in r["warnings"]:
            lines.append("        ~ " + x)
    lines.append("")
    when = datetime.datetime.strptime(res["now_ist"], "%Y-%m-%d %H:%M").strftime("%a %Y-%m-%d %H:%M")
    lines.append("%d passed, %d blocked at %s IST. Cash after the passed orders: %s (%s account)."
                 % (res["pass"], res["block"], when, money(res["cash_after"]),
                    "paper" if res["paper"] else "LIVE"))
    if res["block"]:
        lines.append("Blocked orders do not go to the broker. Fix the order or your rules, then check again.")
    else:
        lines.append("Every order passed. trader-broker still asks you yes or no for each one.")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def load_prices(pdoc):
    """prices.json -> ({SYM.NS: price}, {SYM.NS: aware price time or None}).

    The price time is the quote's own time (detail.time / time_ist), else when it was fetched
    (detail.fetched), else the file's as_of."""
    if not isinstance(pdoc, dict):
        return {}, {}
    prices = pdoc.get("prices", pdoc)
    if not isinstance(prices, dict):
        return {}, {}
    out, times = {}, {}
    as_of = parse_time(pdoc.get("as_of"))
    detail = pdoc.get("detail") or {}
    for s, p in prices.items():
        if _f(p) is None:
            continue
        sym, _ = norm_symbol(s)
        if not sym:
            continue
        out[sym] = float(_f(p))
        d = detail.get(s) or detail.get(sym) or {}
        times[sym] = (parse_time(d.get("time")) or parse_time(d.get("time_ist")) or parse_time(d.get("fetched"))
                      or as_of)
    return out, times


def fetch_quotes(orders, now):
    """Fresh delayed quotes through nsetrader.data.quote (provider fallback) for every order's symbol.
    -> ({sym: price}, {sym: aware time}, [notes])."""
    prices, times, notes = {}, {}, []
    syms = []
    for o in orders:
        if not isinstance(o, dict):
            continue
        s, _ = norm_symbol(o.get("symbol") or o.get("tradingsymbol"))
        if s and s not in syms:
            syms.append(s)
    with pinned_clock(now):
        for s in syms:
            try:
                q = data.quote(s)
            except Exception as e:        # one bad symbol never stops the check
                notes.append("no quote for %s: %s" % (s, str(e).splitlines()[0][:160]))
                continue
            prices[s] = float(q["price"])
            times[s] = parse_time(q.get("time"))
            notes.append("quote %s %s at %s IST (%s, delayed)" % (s, rupees(q["price"]),
                                                                  times[s].strftime("%Y-%m-%d %H:%M") if times[s] else "?",
                                                                  q.get("provider")))
    return prices, times, notes


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check proposed orders against your limits (trader-risk, NSE).")
    ap.add_argument("--orders", default="trader/orders.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json",
                    help="your account; if missing, a fresh account funded with the budget")
    ap.add_argument("--prices", default="trader/prices.json")
    ap.add_argument("--quote", action="store_true",
                    help="fetch fresh delayed quotes through nsetrader.data (Moneycontrol, then NSE)")
    ap.add_argument("--state", default="trader/state/broker.json", help="what trader-broker placed today")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-11-19 09:36\"")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today in IST)")
    ap.add_argument("--out", default="trader/state/risk.json", help="where the verdicts are recorded")
    ap.add_argument("--no-write", action="store_true", help="do not record the verdicts")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        now = parse_now(a.now)
        if a.today and not re.match(r"^\d{4}-\d{2}-\d{2}$", a.today):
            raise RiskError("--today wants a date like 2026-11-19")
        doc = read_json(a.orders, "orders file (run trader-budget first)")
        orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
        if not isinstance(orders, list) or not orders:
            raise RiskError("no orders in %s" % a.orders)
        cfg = read_json(a.config, "config", required=False) or {}
        portfolio = read_json(a.portfolio, "portfolio", required=False)
        pdoc = read_json(a.prices, "prices", required=False) or {}
        prices, times = load_prices(pdoc)
        qnotes = []
        if a.quote:
            qp, qt, qnotes = fetch_quotes(orders, now)
            prices.update(qp)
            times.update(qt)
        state = read_json(a.state, "broker state", required=False)
        res = check(orders, cfg, portfolio, prices, state, a.today, now, times,
                    created_at=doc.get("created_at") if isinstance(doc, dict) else None)
        res["notes"] = qnotes
        if pdoc.get("as_of"):
            res["prices_as_of"] = pdoc["as_of"]
        if not a.no_write:
            d = os.path.dirname(a.out)
            if d:
                os.makedirs(d, exist_ok=True)
            rec = dict(res)
            rec["checked_at"] = now.isoformat()
            rec["orders_file"] = a.orders
            tmp = a.out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, a.out)
    except RiskError as e:
        print("check.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else report(res))
    return 1 if res["block"] else 0


if __name__ == "__main__":
    sys.exit(main())
