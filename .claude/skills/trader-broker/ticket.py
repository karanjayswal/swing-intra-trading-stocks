#!/usr/bin/env python3
"""Order tickets, the decision log and the paper journal for trader-broker (NSE India).
Standard library plus nsetrader.

This tool never talks to a broker and never places anything. It does its work
around the one moment that matters, your yes:

  show      renders each proposed order as a plain-English ticket plus the exact
            JSON Claude would send to Zerodha's Kite MCP tool (`orders`, or `gtt`
            for a GTT; legacy servers: place_order / place_gtt_order). A bracket shows
            its stop-loss leg, target and flat-by, and the max loss at the stop
            including Indian charges. An order is READY only if trader-risk passed
            THIS exact order today (matched by fingerprint) and nobody has decided on
            it yet.
  approve   records your explicit yes for ONE order, with your reply word for word.
            It refuses "yes to all", "sure", "ok", "haan", a yes that names a
            different stock or amount, and any order that is not READY.
  decline   records a no.
  result    LIVE: records what happened after Claude's Allow once / Deny card (and
            Kite's own approval): placed (with Kite's order_id), approval_required
            (Kite sent a browser link: do NOT call the tool again), denied, failed.
  paper     PAPER (the default): fills an approved order in the local journal
            (trader/state/paper.json) from a delayed quote, then arms its stop,
            target and flat-by; `paper` with no --index checks the open paper trades
            against the latest 5-minute bars and closes them by the same rules.
  fill      records a fill in trader/portfolio.json (cash and shares).
  protect   LIVE, after the entry filled: the stop-loss leg (MIS: SL sell) or the
            GTT OCO (CNC) as the next ticket.
  target    LIVE: modify the stop into a LIMIT sell at the target.
  flatten   a sell ticket that closes a symbol's position by the flat-by (15:15 IST;
            15:05 before 7-Dec-2026): a marketable LIMIT (last price x 0.995, tick
            rounded down), or a modify of the open stop order. It still goes through
            trader-risk and your yes.
  log       prints today's decisions.

    python3 ticket.py show                    # every order, READY or not
    python3 ticket.py show --index 1 --json   # one ticket as JSON
    python3 ticket.py approve --index 1 --reply "yes"
    python3 ticket.py paper --index 1         # PAPER: fill it in the journal (delayed quote, or --price)
    python3 ticket.py paper                   # PAPER: check the open paper trades (stop, target, flat-by)
    python3 ticket.py result --index 1 --status placed --broker-id 251119000123456 --filled-qty 23 --filled-price 3405
    python3 ticket.py protect --symbol 'M&M.NS' # LIVE: the SL sell after the fill
    python3 ticket.py fill --symbol 'M&M.NS' --side sell --qty 23 --price 3458.80
    python3 ticket.py flatten --symbol 'M&M.NS' --qty 23 --price 3501.40
    python3 ticket.py log

Everything is written to trader/state/broker.json (append only). Dates are IST
dates; --now "2026-11-19 09:36" pins the clock (IST).

Intraday shorts (2026-12-01, docs/design/shorts-zones.md). An order whose plan says "direction": "short"
(trader-budget writes it from a short plan) is a SHORT SALE entry: a SELL first (MIS only), then ONE SL BUY
stop right after the sale fills, modified into a LIMIT buy at the target or a marketable LIMIT buy at the
flat-by. The ticket says "short sale"; a yes may say "short" / "sell" (not "buy"); it is an entry (the
expiry rules apply); paper trading sells first and buys back (a stop or target touch on the same bar
counts as the stop; a gap through the SL buy's limit is taken at the bar's high). protect / target /
flatten see a short (negative shares in trader/portfolio.json, or a short entry placed today) and write
the BUY side. Swing (CNC) shorts never reach here: trader-risk blocks them.
"""

import argparse
import contextlib
import datetime
import hashlib
import json
import math
import os
import re
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, costs, data, market, symbols  # noqa: E402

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
# the keys of order["plan"] trader-risk reads (the rest of "plan" and "why" are notes)
PLAN_FINGERPRINT_KEYS = ("entry", "stop", "target", "flat_by", "product", "date", "valid_until", "hold_until",
                         "mode", "provisional", "next_session_plan", "budget", "direction")
ARG_ORDER = ("mode", "variety", "exchange", "tradingsymbol", "transaction_type", "quantity", "product",
             "order_type", "price", "trigger_price", "validity", "validity_ttl", "disclosed_quantity", "tag",
             "market_protection", "order_id", "trigger_id", "trigger_type", "last_price",
             "lower_trigger_value", "lower_quantity", "lower_limit_price",
             "upper_trigger_value", "upper_quantity", "upper_limit_price")
INT_ARGS = ("quantity", "disclosed_quantity", "validity_ttl", "lower_quantity", "upper_quantity", "trigger_id")
NUM_ARGS = ("price", "trigger_price", "last_price", "lower_trigger_value", "lower_limit_price",
            "upper_trigger_value", "upper_limit_price", "market_protection")
NOT_LEGACY = ("mode", "market_protection", "autoslice", "approval_method", "approval_id")
MODIFY_ARGS = ("mode", "variety", "order_id", "order_type", "quantity", "price", "trigger_price", "validity",
               "disclosed_quantity")           # Kite's modify takes only these (brokers-india.md §1.4)
TYPE_TO_KITE = {"market": "MARKET", "limit": "LIMIT", "stop_limit": "SL", "stop": "SL-M"}
KITE_WORDS = {"MARKET": "market", "LIMIT": "limit", "SL": "stop-limit (SL)", "SL-M": "stop-market (SL-M)"}
VALIDITY_WORDS = {"DAY": "good for today", "IOC": "immediate or cancel", "TTL": "for a few minutes (TTL)"}
YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both", "batch", "each", "sab", "sabhi"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later",
               "hold", "unless", "if", "nahi", "mat", "ruko"}
# words that contradict an order's side, product or type: a yes that says them is for another order
BUY_WORDS = {"buy", "long", "purchase", "kharido", "kharid", "khareedo"}
SELL_WORDS = {"sell", "short", "shorting", "becho"}
SHORT_WORDS = {"short", "shorting", "shortsell"}
NOT_MIS = {"cnc", "delivery", "swing", "overnight", "carry", "btst", "amo"}
NOT_CNC = {"mis", "intraday"}
NEVER_WORDS = {"nrml", "mtf", "margin", "leverage", "futures", "future", "fno", "options", "option"}
# plain reply words that are also NSE codes (IDEA, TAKE, AYE, TIL), read as words when written in lower case
REPLY_WORDS = {"idea", "take", "aye", "til"}
UNIT_RE = re.compile(r"\d(?:[\d,]*\d)?(?:\.\d+)?\s*(?:k|l|lac|lacs|lakh|lakhs|cr|crore|crores|%)(?![A-Za-z])", re.I)
INDEX_RE = re.compile(r"(?:#|\b(?:order|ticket)\s*(?:no\.?|number|#)?\s*)(\d+)\b", re.I)
NUM_RE = re.compile(r"\d(?:[\d,]*\d)?(?:\.\d+)?")      # read after the symbol-like words are taken out
SYM_RE = re.compile(r"[A-Za-z0-9&\-]*[A-Za-z][A-Za-z0-9&\-]*(?:\.(?:NS|BO|ns|bo|Ns|Bo))?")
FLATTEN_DISCOUNT = 0.995
PAPER_NOTE = ("Local paper journal: no broker is called. Fills are simulated from delayed NSE prices "
              "(nsetrader.data) and are not what a real order would get.")


class TicketError(Exception):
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
        raise TicketError("--now wants an IST time like \"2026-11-19 09:36\" (or ...Z for UTC)")


def ist_iso(now):
    """aware datetime -> "2026-11-19T09:36:00+05:30"."""
    return market.as_ist(now).replace(microsecond=0).isoformat()


def parse_time(text):
    if not text:
        return None
    try:
        return market.as_ist(datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00")))
    except ValueError:
        return None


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
    return datetime.time(int(m.group(1)), int(m.group(2))) if m else None


def amo_hours(t):
    """Kite takes AMOs 16:00 to 08:58 IST, nothing 01:00 to 05:30 (brokers-india.md §2)."""
    if datetime.time(1, 0) <= t < datetime.time(5, 30):
        return False
    return t >= datetime.time(16, 0) or t < datetime.time(8, 58)


def amo_session(now):
    """The NSE session an AMO placed at `now` goes to: today before the open on a trading day, else the next one."""
    d = now.date()
    if market.is_trading_day(d) and now.time() < market.OPEN:
        return d
    return market.next_trading_day(d)


def day_of(text):
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(text or "").strip())
    if not m:
        return None
    try:
        return datetime.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def flat_by_for(day, *values):
    """The earliest of the given HH:MM values and market.flat_by(day) (15:15; 15:05 before 7-Dec-2026)."""
    eff = market.flat_by(day)
    for v in values:
        t = hhmm(v)
        if t is not None and t < eff:
            eff = t
    return eff


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TicketError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise TicketError("%s is not valid JSON: %s" % (path, e))


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def rec_day(rec):
    """The trading day a decision belongs to: its "date", else the day of "at"."""
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


def norm(sym):
    try:
        return symbols.normalize(str(sym))
    except ValueError as e:
        raise TicketError(str(e))


def norm_or_raw(sym):
    try:
        return symbols.normalize(str(sym))
    except ValueError:
        return str(sym or "").upper()


# ---------------------------------------------------------------- the order

def fingerprint(order):
    """Same function as trader-risk/check.py: identifies the exact order (the US and Kite fields, the legs,
    flat_by, style and the plan keys trader-risk reads)."""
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
        if isinstance(x, str):
            return float(x.replace(",", "").replace("₹", "").strip())
        return float(x)
    except (TypeError, ValueError):
        return None


def _str_num(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        f = float(v)
        return str(int(f)) if f == int(f) else ("%.2f" % f if abs(f * 100 - round(f * 100)) < 1e-6 else repr(f))
    return str(v)


def money(v):
    s = market.format_inr(round(float(v), 2))
    return s[:-3] if s.endswith(".00") else s


def rupees(v):
    return market.format_inr(round(float(v), 2))


def _p(v):
    return "%.2f" % float(v)


def _typed(k, v):
    if isinstance(v, str) and v.startswith("{"):
        return v                                   # a placeholder filled in at the time, e.g. {stop.order_id}
    if k in INT_ARGS and _f(v) is not None:
        return int(round(_f(v)))
    if k in NUM_ARGS and _f(v) is not None:
        x = _f(v)
        return int(x) if k == "market_protection" else round(x, 2)
    return v


def tool_call(order):
    """(tool, legacy_tool, args): the exact Kite MCP call for this order's action now.

    The args come from the order's Kite fields (trader-budget writes them; for a bracket they are the
    entry leg), else they are built from the US summary keys. Quantities are JSON integers and prices
    numbers, as Kite's tools type them. "why", "plan" and "legs" are ours and are never sent."""
    gtt = str(order.get("tool") or "").lower() == "gtt" or order.get("trigger_type") is not None
    tool = str(order.get("tool") or ("gtt" if gtt else "orders"))
    args = {}
    if any(order.get(k) is not None for k in ("tradingsymbol", "transaction_type", "order_type", "trigger_type",
                                               "order_id")):
        for k in ARG_ORDER:
            if order.get(k) is not None:
                args[k] = _typed(k, order[k])
        args.setdefault("mode", "place")
        if args["mode"] == "modify":
            args = {k: v for k, v in args.items() if k in MODIFY_ARGS}
    else:
        sym = norm(order.get("symbol"))
        typ = str(order.get("type") or "market").lower()
        kt = TYPE_TO_KITE.get(typ, "MARKET")
        args = {"mode": "place", "variety": str(order.get("variety") or "regular"), "exchange": "NSE",
                "tradingsymbol": symbols.nse_code(sym), "transaction_type": str(order.get("side", "")).upper(),
                "quantity": int(round(_f(order.get("qty")) or 0)), "product": str(order.get("product") or "").upper(),
                "order_type": kt}
        if kt in ("LIMIT", "SL") and _f(order.get("limit_price")) is not None:
            args["price"] = round(_f(order["limit_price"]), 2)
        if kt in ("SL", "SL-M") and _f(order.get("stop_price")) is not None:
            args["trigger_price"] = round(_f(order["stop_price"]), 2)
        args["validity"] = "IOC" if str(order.get("time_in_force", "day")).lower() == "ioc" else "DAY"
        if kt in ("MARKET", "SL-M"):
            args["market_protection"] = -1
        if not args["product"]:
            del args["product"]
    if args.get("mode") == "modify":
        legacy = "modify_order" if tool == "orders" else "modify_gtt_order"
    elif args.get("mode") == "cancel":
        legacy = "cancel_order"
    elif args.get("mode") == "delete":
        legacy = "delete_gtt_order"
    else:
        legacy = "place_gtt_order" if tool == "gtt" else "place_order"
    legacy = str(order.get("legacy_tool") or legacy)
    return tool, legacy, args


def tool_input(order):
    return tool_call(order)[2]


def legacy_input(order):
    """The legacy tool's arguments: the same minus mode and the fields only the grouped tool takes."""
    _t, _l, args = tool_call(order)
    out = {k: v for k, v in args.items() if k not in NOT_LEGACY}
    if _t == "orders" and "variety" not in out:
        out["variety"] = "regular"
    return out


def mcp_name(tool):
    return "mcp__kite__%s" % tool


def leg(order, role):
    for x in order.get("legs") or []:
        if isinstance(x, dict) and x.get("role") == role:
            return x
    return None


def is_short(order):
    """A short-sale ENTRY (its plan says direction short): SELL first, an SL BUY stop after the fill."""
    if not isinstance(order, dict):
        return False
    plan = order.get("plan") if isinstance(order.get("plan"), dict) else {}
    side = str(order.get("side") or order.get("transaction_type") or "").lower()
    return side == "sell" and (str(plan.get("direction") or "").lower() == "short"
                               or str(order.get("position_side") or "").lower() == "short")


def product_of(order):
    return str(order.get("product") or (order.get("plan") or {}).get("product") or "").upper() or None


def is_bracket(order):
    oc = str(order.get("order_class") or "").lower()
    legs = order.get("take_profit_limit_price") is not None or order.get("stop_loss_stop_price") is not None
    return oc == "bracket" or (not oc and legs)


def qty_of(order):
    for k in ("qty", "quantity", "lower_quantity"):
        v = _f(order.get(k))
        if v is not None:
            return int(round(v))
    return None


def max_loss(order):
    """(gross, net with charges, stop) lost if the stop fills at its limit (or trigger), or (None, None, stop)."""
    plan = order.get("plan") or {}
    stop = (_f(order.get("stop_loss_stop_price")) or _f(order.get("lower_trigger_value"))
            or _f(plan.get("stop")))
    stop_worst = (_f(order.get("stop_loss_limit_price")) or _f(order.get("lower_limit_price")) or stop)
    q = qty_of(order)
    if not stop or not q:
        return None, None, stop
    entry = None
    _t, _l, args = tool_call(order)
    if args.get("order_type") in ("LIMIT", "SL") and _f(args.get("price")):
        entry = _f(args["price"])
    elif _f(order.get("limit_price")):
        entry = _f(order["limit_price"])
    elif _f(plan.get("max_loss")) is not None:
        g = round(_f(plan["max_loss"]), 2)
        n = _f(plan.get("max_loss_net"))
        return g, (round(n, 2) if n is not None else None), stop
    else:
        entry = _f(plan.get("entry"))
    short = is_short(order)
    if not entry or (str(order.get("side", "buy")).lower() != "buy" and not short):
        return None, None, stop
    gross = round(q * int(round(abs(entry - stop_worst) * 100)) / 100.0, 2)
    prod = product_of(order)
    net = None
    if prod in ("MIS", "CNC"):
        if short:       # the sale is the sell leg, the buy-back at the stop's limit the buy leg
            net = round(gross + costs.charges(q * stop_worst, q * entry, prod)["total"], 2)
        else:
            net = round(gross + costs.charges(q * entry, q * stop_worst, prod)["total"], 2)
    return gross, net, stop


def plain_parts(order):
    """The ticket in plain words, one part per line."""
    tool, _legacy, args = tool_call(order)
    sym = norm_or_raw(order.get("symbol") or (args.get("tradingsymbol") and args["tradingsymbol"] + ".NS"))
    prod = product_of(order) or args.get("product") or "?"
    pw = {"MIS": "MIS intraday", "CNC": "CNC delivery"}.get(prod, prod)
    if tool == "gtt":
        return ["GTT OCO SELL %s %s (NSE:%s), %s: stop trigger %s (limit %s), target trigger %s (limit %s)"
                % (args.get("lower_quantity"), sym, args.get("tradingsymbol"), pw,
                   rupees(args["lower_trigger_value"]), rupees(args["lower_limit_price"]),
                   rupees(args["upper_trigger_value"]), rupees(args["upper_limit_price"])),
                "good till triggered (one year); when one leg fires Kite cancels the other"]
    if args.get("mode") == "modify":
        what = "MODIFY order %s into a %s at %s" % (args.get("order_id"), KITE_WORDS.get(args.get("order_type"), "?"),
                                                   rupees(args["price"]) if _f(args.get("price")) else args.get("price"))
        mside = "BUY (cover the short)" if str(order.get("side") or "").lower() == "buy" else "SELL"
        return ["%s: %s %s %s (NSE:%s), %s" % (what, mside, _str_num(qty_of(order)), sym,
                                               symbols.nse_code(sym) if sym.endswith(".NS") else "?", pw)]
    side = str(args.get("transaction_type") or order.get("side") or "").upper()
    q = qty_of(order)
    kt = args.get("order_type", "?")
    if kt == "LIMIT":
        how = "limit %s" % rupees(args["price"])
    elif kt == "SL":
        how = "stop-limit: trigger %s, limit %s" % (rupees(args["trigger_price"]), rupees(args["price"]))
    elif kt == "SL-M":
        how = "stop-market: trigger %s" % rupees(args["trigger_price"])
    else:
        how = "market"
    tif = VALIDITY_WORDS.get(args.get("validity", "DAY"), args.get("validity"))
    amo = ", AMO (after-market order)" if args.get("variety") == "amo" else ""
    short = is_short(order)
    parts = ["%s%s %s %s (NSE:%s), %s, %s, %s%s" % ("SHORT SALE: " if short else "", side, _str_num(q), sym,
                                                    args.get("tradingsymbol", "?"), pw, how, tif, amo)]
    if short:
        parts.append("a short sale: you sell shares you do not hold and must buy them back the same day (MIS); it "
                     "profits if the price falls")
    if is_bracket(order):
        st = leg(order, "stop")
        gl = leg(order, "gtt_oco")
        if st:
            a = st["args"]
            sw = "buy" if str(a.get("transaction_type") or "").upper() == "BUY" else "sell"
            if a.get("order_type") == "SL-M":
                parts.append("stop-loss after the fill: SL-M %s, trigger %s" % (sw, rupees(a["trigger_price"])))
            else:
                parts.append("stop-loss after the fill: SL %s, trigger %s, limit %s"
                             % (sw, rupees(a["trigger_price"]), rupees(a["price"])))
        elif order.get("stop_loss_stop_price") is not None and not gl:
            leg_txt = "stop-loss %s" % rupees(order["stop_loss_stop_price"])
            if order.get("stop_loss_limit_price") is not None:
                leg_txt += " (limit %s)" % rupees(order["stop_loss_limit_price"])
            parts.append(leg_txt)
        if gl:
            a = gl["args"]
            parts.append("after the fill: GTT OCO sell, stop trigger %s (limit %s), target trigger %s (limit %s)"
                         % (rupees(a["lower_trigger_value"]), rupees(a["lower_limit_price"]),
                            rupees(a["upper_trigger_value"]), rupees(a["upper_limit_price"])))
        elif order.get("take_profit_limit_price") is not None:
            parts.append("target %s: the stop is modified into a limit %s there"
                         % (rupees(order["take_profit_limit_price"]), "buy (cover)" if short else "sell"))
        fb = order.get("flat_by") or (order.get("plan") or {}).get("flat_by")
        if prod == "MIS" and fb:
            day = day_of((order.get("plan") or {}).get("date")) or market.now_ist().date()
            parts.append("flat by %s IST: whatever is still open is %s before then"
                         % (flat_by_for(day, fb).strftime("%H:%M"), "bought back" if short else "sold"))
        gross, net, stop = max_loss(order)
        if gross is not None:
            sw = (_f(order.get("stop_loss_limit_price")) or stop)
            parts.append("max loss about %s%s if the stop fills at %s (it can fill worse in a fast market or a gap)"
                         % (money(net if net is not None else gross),
                            (" including %s charges" % money(net - gross)) if net is not None else "", rupees(sw)))
    return parts


def plain(order):
    return " / ".join(plain_parts(order))


def amount_numbers(order):
    """Every rupee amount and quantity a yes may repeat: qty, prices, the max loss (and it rounded), the value."""
    nums = []
    _t, _l, args = tool_call(order)
    for k in ("qty", "quantity", "limit_price", "stop_price", "stop_loss_stop_price", "take_profit_limit_price",
              "stop_loss_limit_price", "price", "trigger_price", "lower_trigger_value", "upper_trigger_value",
              "lower_limit_price", "upper_limit_price"):
        for src in (order, args):
            v = _f(src.get(k))
            if v is not None:
                nums.append(v)
    gross, net, _s = max_loss(order)
    for v in (gross, net):
        if v is not None:
            nums.append(v)
            nums.append(float(round(v)))
    q = qty_of(order)
    px = _f(args.get("price")) or _f(order.get("limit_price"))
    if q and px:
        nums.append(round(q * px, 2))
        nums.append(float(round(q * px)))
    return nums


_LISTED = {}


def nse_codes():
    """The NSE codes in NSE's EQ-series list (symbols.universe("all")), or an empty set if it cannot be read."""
    if "codes" not in _LISTED:
        try:
            _LISTED["codes"] = frozenset(symbols.nse_code(r["symbol"]) for r in symbols.universe("all"))
        except Exception:
            _LISTED["codes"] = frozenset()
    return _LISTED["codes"]


def _symbol_tokens(raw, extra=()):
    """The stocks a reply names: a token with .NS or .BO, or a code in NSE's list or in `extra` (the batch)."""
    out = set()
    codes = nse_codes() | set(extra)
    for tok in SYM_RE.findall(raw):
        tok = tok.strip("-")
        if len(tok) < 2 or tok.lower() in YES_WORDS:
            continue
        up = tok.upper()
        if up.endswith(".BO"):
            out.add(up)
            continue
        if up.endswith(".NS"):
            code = up[:-3]
        elif up in codes and not (tok.lower() in REPLY_WORDS and tok == tok.lower()):
            code = up
        else:
            continue
        try:
            out.add(symbols.normalize(code))
        except ValueError:
            out.add(up)
    return out


def _contradiction(words, order):
    """A side, product or type word in the reply that does not fit this order, or None."""
    _t, _l, args = tool_call(order)
    side = str(args.get("transaction_type") or order.get("side") or "").lower()
    prod = product_of(order) or str(args.get("product") or "").upper()
    kt = str(args.get("order_type") or "").upper()
    ws = set(words)
    bad = []
    short = is_short(order)
    if ws & SHORT_WORDS and not short:
        bad.append("short selling, but this order is not a planned intraday short")
    if side == "buy" and ws & (SELL_WORDS - SHORT_WORDS):
        bad.append("sell, but this order is a BUY")
    if side == "sell" and ws & BUY_WORDS:
        bad.append("buy, but this order is a SELL%s" % (" (a short sale)" if short else ""))
    if ws & NEVER_WORDS:
        bad.append("%s (this pack uses no F&O, margin or leverage)" % "/".join(sorted(ws & NEVER_WORDS)))
    if prod == "MIS" and ws & NOT_MIS:
        bad.append("%s, but this order is MIS (intraday)" % "/".join(sorted(ws & NOT_MIS)))
    if prod == "CNC" and ws & NOT_CNC:
        bad.append("%s, but this order is CNC (delivery)" % "/".join(sorted(ws & NOT_CNC)))
    if "market" in ws and kt in ("LIMIT", "SL"):
        bad.append("market, but this order is a %s" % KITE_WORDS.get(kt, kt))
    return "; ".join(bad) or None


def parse_yes(reply, order, batch_symbols=(), index=None):
    """Is this reply an explicit yes for THIS one order? Returns (ok, why).

    It must start with "yes", cover one order, carry no doubt, and everything it names must be this order's:
    no other stock (any NSE code, a .NS or .BO symbol), no other side, product or order type, and every number
    in it one of this order's amounts (or its ticket number: "order 1", "#1")."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, haan, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    sym = norm_or_raw(order.get("symbol") or (order.get("tradingsymbol") or "") + ".NS")
    batch_codes = set()
    for b in batch_symbols or ():
        n = norm_or_raw(b)
        batch_codes.add(n[:-3] if n.endswith(".NS") else n)
    named = _symbol_tokens(raw, batch_codes) - {sym}
    if named:
        return False, "the reply names %s, but this order is for %s" % (", ".join(sorted(named)), sym)
    bad = _contradiction(words, order)
    if bad:
        return False, "the reply says %s" % bad
    if UNIT_RE.search(raw):
        return False, "say amounts as the ticket shows them (shares and rupees), not in k / lakh / %"
    rest = raw
    for m in INDEX_RE.finditer(raw):
        n = int(m.group(1))
        if index is not None and n != index:
            return False, "the reply names order %d, but this is order %d" % (n, index)
        rest = rest.replace(m.group(0), " ")
    sym_free = SYM_RE.sub(" ", rest)
    nums = [float(n.replace(",", "")) for n in NUM_RE.findall(sym_free)]
    if nums:
        want = amount_numbers(order)
        wrong = [n for n in nums if not any(abs(n - w) < 0.005 for w in want)]
        if wrong:
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(_str_num(n) for n in wrong), plain(order))
    return True, "explicit yes for %s" % plain(order)


# ---------------------------------------------------------------- state

def load_state(path):
    return read_json(path, "broker state", required=False) or {"orders": []}


def latest(state, fp, today):
    """The latest decision recorded today for this fingerprint, or None."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("fingerprint") == fp and rec_day(rec) == today:
            found = rec
    return found


def latest_for_amo(state, fp, now):
    """The latest decision for an AMO that goes to NSE in the session of `now`: today's, or one made after the
    previous session (an AMO approved on the evening before, or on a holiday, belongs to the next session)."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("fingerprint") != fp:
            continue
        at = parse_time(rec.get("at"))
        if rec_day(rec) == now.date().isoformat() or (at is not None and at <= now
                                                      and amo_session(at) == amo_session(now)):
            found = rec
    return found


def risk_verdict(risk, fp, today):
    if not risk:
        return None, "trader-risk has not checked these orders (run check.py)"
    if risk.get("date") != today:
        return None, "the risk check is from %s, not today; run check.py again" % risk.get("date")
    for r in risk.get("results", []):
        if r.get("fingerprint") == fp:
            return r, None
    return None, "this exact order was not in the last risk check (it changed or is new); run check.py again"


def is_amo(order):
    return str(order.get("variety") or "").lower() == "amo"


def entry_expired(order, now, cfg=None):
    """Why an entry that passed trader-risk earlier can no longer go in now, or None: an intraday order for
    another session, past the plan's valid_until or the intraday entry window, a swing order (or an AMO) that
    would reach NSE after the plan's valid_until / hold_until."""
    if str(order.get("side") or order.get("transaction_type") or "").lower() != "buy" and not is_short(order):
        return None
    if str(order.get("mode") or "").lower() == "modify":
        return None
    plan = order.get("plan") if isinstance(order.get("plan"), dict) else {}
    prod = product_of(order)
    today = now.date()
    pdate = day_of(plan.get("date"))
    if prod == "MIS":
        if pdate and pdate != today:
            return "the intraday plan was for %s, not today %s: make a new plan and size it again" % (pdate, today)
        vu = str(plan.get("valid_until") or "")
        vt = parse_time(vu.replace(" ", "T")) if len(vu) > 10 else None
        if vt is not None and now >= vt:
            return "the plan's entry idea expired at %s IST (valid_until): make a new plan" % vt.strftime("%H:%M")
        na = (cfg or {}).get("no_entries_after", "14:30")
        after = hhmm(na) if na else None
        if after is not None and now.time() >= after:
            return "no new intraday entries from %s IST (it is %s): the earlier PASS no longer holds" % (
                after.strftime("%H:%M"), now.strftime("%H:%M"))
    elif prod == "CNC":
        reach = amo_session(now) if is_amo(order) else today
        valid = day_of(plan.get("valid_until")) or pdate
        hold = day_of(plan.get("hold_until"))
        if valid and reach > valid:
            return "the swing plan's entry was valid until %s and this order would reach NSE on %s: make a new plan" \
                % (valid, reach)
        if hold and reach > hold:
            return "the swing plan's holding period ended on %s (hold_until): make a new plan" % hold
    return None


def status_of(order, risk, state, today, now=None, cfg=None):
    """(ready, label, risk_result)"""
    fp = fingerprint(order)
    rv, why = risk_verdict(risk, fp, today)
    if rv is None:
        return False, "NOT READY: " + why, None
    if rv.get("verdict") != "PASS":
        return False, "BLOCKED by trader-risk: " + "; ".join(rv.get("reasons", [])), rv
    rec = latest(state, fp, today)
    if rec:
        st = rec.get("status")
        if st == "approved":
            return False, "APPROVED by you at %s, waiting for the order (paper: ticket.py paper; live: the Kite call)" \
                % rec.get("at"), rv
        if st == "approval_required":
            return False, "WAITING for your approval in Kite (link sent at %s); do not call the tool again" \
                % rec.get("at"), rv
        return False, "DONE: %s at %s" % (st, rec.get("at")), rv
    if now is not None and kind_of(order, rv) == "entry":
        late = entry_expired(order, now, cfg)
        if late:
            return False, "NOT READY: " + late, rv
    return True, "READY: trader-risk PASS, waiting for your yes", rv


def kind_of(order, rv):
    """entry or exit, as trader-risk saw it (older checks: a buy is an entry)."""
    if rv and rv.get("kind"):
        return rv["kind"]
    if is_short(order):
        return "entry"
    return "entry" if str(order.get("side", order.get("transaction_type", ""))).lower() == "buy" else "exit"


def broker_name(cfg):
    paper = cfg.get("paper", True)
    b = str(cfg.get("broker") or "paper").lower()
    if paper or b == "paper":
        return "paper"
    return b


# ---------------------------------------------------------------- rendering

def render(order, idx, total, cfg, risk, state, today, now=None):
    ready, label, rv = status_of(order, risk, state, today, now, cfg)
    paper = broker_name(cfg) == "paper"
    acct = "PAPER (local journal, no broker call)" if paper else "LIVE ACCOUNT, REAL MONEY"
    lines = ["ORDER %d of %d, %s, Zerodha Kite (NSE)" % (idx, total, acct)]
    for part in plain_parts(order):
        lines.append("  " + part)
    if order.get("why"):
        lines.append("  why: " + order["why"])
    lines.append("  " + label)
    for w in (rv or {}).get("warnings", []):
        lines.append("  note: " + w)
    tool, legacy, args = tool_call(order)
    if paper:
        lines.append("  PAPER: no Kite tool is called. After your yes: ticket.py paper --index %d fills it in" % idx)
        lines.append("  trader/state/paper.json from a delayed quote. Live, Claude would call `%s` with:" % tool)
    else:
        lines.append("  Claude will call the Kite MCP tool `%s` (%s) with exactly:" % (tool, mcp_name(tool)))
    for l in json.dumps(args, indent=2, ensure_ascii=False).splitlines():
        lines.append("    " + l)
    lines.append("  (a server with the older tool names: `%s` with the same arguments minus \"mode\")" % legacy)
    if is_bracket(order) and leg(order, "stop"):
        lines.append("  Kite has no bracket orders: the stop goes in right after the entry fills (ticket.py protect),")
        lines.append("  the target and the flat-by MODIFY that stop, so there is only ever one exit order.")
    if is_bracket(order) and leg(order, "gtt_oco"):
        lines.append("  After the fill the stop and target go on one GTT OCO (ticket.py protect). Without DDPI/POA,")
        lines.append("  authorise the sell in CDSL TPIN each trading day, or a triggered leg is rejected.")
    if ready:
        lines.append("  Reply \"yes\" to place this one order, or \"no\" to skip it.")
        if not paper:
            lines.append("  Claude's own card then asks again: Allow once places it, Deny stops it. Kite may also ask")
            lines.append("  you to approve it in a form or a browser link; that approval cannot be given in chat.")
    return "\n".join(lines), ready


def ticket_json(order, idx, cfg, risk, state, today, now=None):
    ready, label, rv = status_of(order, risk, state, today, now, cfg)
    gross, net, stop = max_loss(order)
    tool, legacy, args = tool_call(order)
    return {"index": idx, "ready": ready, "status": label, "plain": plain(order),
            "fingerprint": fingerprint(order), "paper": broker_name(cfg) == "paper",
            "broker": broker_name(cfg), "connector": "kite", "tool": tool, "mcp_tool": mcp_name(tool),
            "legacy_tool": legacy, "tool_input": args, "legacy_input": legacy_input(order),
            "why": order.get("why", ""), "bracket": is_bracket(order), "legs": order.get("legs") or [],
            "max_loss": gross, "max_loss_net": net, "stop": stop, "product": product_of(order),
            "symbol": norm_or_raw(order.get("symbol") or (args.get("tradingsymbol") or "") + ".NS")}


# ---------------------------------------------------------------- fills -> portfolio

def order_budget(order):
    """The budget trader-budget sized the order with (order["plan"]["budget"], else the plan's capital), the
    same fallback trader-risk uses when there is no config budget and no portfolio."""
    plan = (order or {}).get("plan") if isinstance(order, dict) else None
    if not isinstance(plan, dict):
        return None
    v = _f(plan.get("budget")) or _f(plan.get("capital"))
    return v if v and v > 0 else None


def start_budget(portfolio_path, cfg, fallback=None):
    """(rupees, source) a new portfolio.json would start with, or (None, None) when one exists already.
    Raises TicketError when there is neither a config budget nor a plan budget to start it from."""
    if os.path.exists(portfolio_path):
        return None, None
    v = _f(cfg.get("budget") or cfg.get("capital"))
    if v:
        return float(v), "config"
    if _f(fallback):
        return float(_f(fallback)), "plan"
    raise TicketError("no %s yet and no budget in the config to start it from (add \"budget\" to trader/config.json, "
                      "or size the order with trader-budget, which records the plan's budget)" % portfolio_path)


def _new_account_note(portfolio_path, cfg, budget):
    """The line to print when this fill starts portfolio.json from the order's plan budget."""
    try:
        start, src = start_budget(portfolio_path, cfg, budget)
    except TicketError:
        return []
    if src != "plan":
        return []
    return ["Paper account started with %s, the budget trader-budget sized this order with (no budget in "
            "trader/config.json; copy config.example.json there to set your own)." % money(start)]


def apply_fill(portfolio_path, cfg, symbol, side, qty, price, date, product=None, charges=None, budget=None,
               short=False):
    """Record a filled order in trader/portfolio.json: cash and shares (rupees), with a cost-basis lot
    per buy (oldest lots are relieved first on a sell). A missing portfolio starts with the config's
    budget, else `budget` (the order's plan budget, as trader-risk counts it). short=True: an intraday short
    sale (a sell into negative shares, "short": true on the position) or its buy-back."""
    pf = read_json(portfolio_path, "portfolio", required=False)
    if pf is None:
        start, _src = start_budget(portfolio_path, cfg, budget)
        pf = {"cash": float(start), "currency": "INR", "positions": []}
    pf.setdefault("currency", "INR")
    symbol = norm(symbol)
    qty, price = float(qty), float(price)
    if qty <= 0 or price <= 0:
        raise TicketError("a fill needs a positive qty and price")
    if abs(qty - round(qty)) > 1e-9:
        raise TicketError("NSE shares are whole: a fill of %s shares is not possible" % _str_num(qty))
    cost = round(qty * price, 2)
    pos = None
    for p in pf.setdefault("positions", []):
        if norm_or_raw(p.get("ticker") or p.get("symbol")) == symbol:
            pos = p
    if short or (pos is not None and float(pos.get("shares", 0)) < -1e-9):
        if side == "sell":
            if pos is None:
                pos = {"ticker": symbol, "shares": 0.0, "lots": [], "exchange": "NSE", "short": True}
                pf["positions"].append(pos)
            pos["short"] = True
            if product:
                pos["product"] = product
            pos.setdefault("lots", []).append({"id": "%s-s%d" % (symbol, len(pos["lots"]) + 1), "date": date,
                                               "shares": -qty, "cost": -cost})
            pos["shares"] = round(float(pos.get("shares", 0)) - qty, 6)
            pf["cash"] = round(float(pf.get("cash", 0)) + cost, 2)
        else:
            if pos is None or float(pos.get("shares", 0)) - 1e-9 > -qty:
                raise TicketError("cannot record buying back %s %s: the portfolio is short %s"
                                  % (_str_num(qty), symbol, -float(pos.get("shares", 0)) if pos else 0))
            pos["shares"] = round(float(pos["shares"]) + qty, 6)
            pos["lots"] = [] if abs(pos["shares"]) <= 1e-9 else pos.get("lots", [])
            if abs(pos["shares"]) <= 1e-9:
                pf["positions"].remove(pos)
            pf["cash"] = round(float(pf.get("cash", 0)) - cost, 2)
    elif side == "buy":
        if pos is None:
            pos = {"ticker": symbol, "shares": 0.0, "lots": [], "exchange": "NSE"}
            pf["positions"].append(pos)
        if product:
            pos["product"] = product
        lots = pos.setdefault("lots", [])
        lots.append({"id": "%s-%d" % (symbol, len(lots) + 1), "date": date, "shares": qty, "cost": cost})
        pos["shares"] = round(float(pos.get("shares", 0)) + qty, 6)
        pf["cash"] = round(float(pf.get("cash", 0)) - cost, 2)
    else:
        if pos is None or float(pos.get("shares", 0)) + 1e-9 < qty:
            raise TicketError("cannot record selling %s %s: the portfolio holds %s"
                              % (_str_num(qty), symbol, pos.get("shares", 0) if pos else 0))
        left = qty
        for lot in sorted(pos.get("lots", []), key=lambda l: l.get("date", "")):
            if left <= 1e-9:
                break
            take = min(left, float(lot["shares"]))
            per = float(lot["cost"]) / float(lot["shares"]) if float(lot["shares"]) else 0
            lot["cost"] = round(float(lot["cost"]) - per * take, 2)
            lot["shares"] = round(float(lot["shares"]) - take, 6)
            left -= take
        pos["lots"] = [l for l in pos.get("lots", []) if float(l["shares"]) > 1e-9]
        pos["shares"] = round(float(pos["shares"]) - qty, 6)
        if pos["shares"] <= 1e-9:
            pf["positions"].remove(pos)
        pf["cash"] = round(float(pf.get("cash", 0)) + cost, 2)
    if charges:
        pf["cash"] = round(float(pf["cash"]) - float(charges), 2)
        pf["charges_paid"] = round(float(pf.get("charges_paid", 0)) + float(charges), 2)
    write_json(portfolio_path, pf)
    return pf


def log_fill(state_path, now, today, symbol, side, qty, price, extra=None):
    """A fill in the log, so trader-risk sees what happened today."""
    state = load_state(state_path)
    symbol = norm(symbol)
    rec = {"at": ist_iso(now), "date": today, "status": "filled", "symbol": symbol, "side": side,
           "qty": _str_num(float(qty)), "price": float(price), "currency": "INR",
           "plain": "%s %s %s at %s" % (side.upper(), _str_num(float(qty)), symbol, _p(price))}
    rec.update(extra or {})
    state.setdefault("orders", []).append(rec)
    write_json(state_path, state)


# ---------------------------------------------------------------- prices

def latest_price(sym, now, price=None, prices_path=None, minutes=15):
    """(price, when, source): --price, else a fresh trader/prices.json entry, else nsetrader.data.quote."""
    if price is not None:
        p = _f(price)
        if p is None or p <= 0:
            raise TicketError("--price wants a price in rupees, like --price 3501.40")
        return p, now, "--price"
    if prices_path and os.path.exists(prices_path):
        doc = read_json(prices_path, "prices", required=False) or {}
        for k, v in (doc.get("prices") or {}).items():
            if norm_or_raw(k) == sym and _f(v):
                det = (doc.get("detail") or {}).get(k) or {}
                t = parse_time(det.get("time")) or parse_time(det.get("fetched")) or parse_time(doc.get("as_of"))
                if t and -60 <= (now - t).total_seconds() <= minutes * 60:
                    return _f(v), t, prices_path
    try:
        with pinned_clock(now):
            q = data.quote(sym)
    except Exception as e:
        raise TicketError("no price for %s (%s); pass --price with the last price from your broker"
                          % (sym, str(e).splitlines()[0][:120]))
    return float(q["price"]), parse_time(q.get("time")) or now, "%s (delayed)" % q.get("provider")


# ---------------------------------------------------------------- commands

def _clock(a):
    now = parse_now(getattr(a, "now", None))
    today = getattr(a, "today", None) or now.date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", today):
        raise TicketError("--today wants a date like 2026-11-19")
    return now, today


def _load(a):
    doc = read_json(a.orders, "orders file (run trader-budget, or ticket.py flatten, first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders:
        raise TicketError("no orders in %s" % a.orders)
    cfg = read_json(a.config, "config", required=False) or {}
    risk = read_json(a.risk, "risk check", required=False)
    state = load_state(a.state)
    now, today = _clock(a)
    return orders, cfg, risk, state, today, now


def _pick(orders, index):
    if index is None:
        raise TicketError("say which order: --index N")
    if not 1 <= index <= len(orders):
        raise TicketError("there is no order %d (there are %d)" % (index, len(orders)))
    return orders[index - 1]


def cmd_show(a):
    orders, cfg, risk, state, today, now = _load(a)
    picks = [(a.index, _pick(orders, a.index))] if a.index else list(enumerate(orders, 1))
    if a.json:
        out = [ticket_json(o, i, cfg, risk, state, today, now) for i, o in picks]
        print(json.dumps(out[0] if a.index else out, indent=2, ensure_ascii=False))
        return 0 if any(t["ready"] for t in out) else 1
    blocks, any_ready = [], False
    for i, o in picks:
        text, ready = render(o, i, len(orders), cfg, risk, state, today, now)
        blocks.append(text)
        any_ready = any_ready or ready
    print("\n\n".join(blocks))
    print("\nOne order at a time: a yes covers one ticket, never the batch. " + DISCLAIMER)
    return 0 if any_ready else 1


def _base_rec(order, idx, now, today, cfg):
    tool, legacy, args = tool_call(order)
    gross, net, stop = max_loss(order)
    return {"at": ist_iso(now), "date": today, "index": idx, "fingerprint": fingerprint(order),
            "symbol": norm_or_raw(order.get("symbol") or (args.get("tradingsymbol") or "") + ".NS"),
            "side": str(order.get("side") or args.get("transaction_type") or "").lower(),
            "qty": order.get("qty", args.get("quantity")), "plain": plain(order), "paper": broker_name(cfg) == "paper",
            "broker": broker_name(cfg), "product": product_of(order) or args.get("product"),
            "tag": args.get("tag"), "tool": tool, "legacy_tool": legacy, "exchange": "NSE",
            "tradingsymbol": args.get("tradingsymbol"), "max_loss": gross, "max_loss_net": net, "stop": stop}


def cmd_approve(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    ready, label, rv = status_of(order, risk, state, today, now, cfg)
    if not ready:
        raise TicketError("order %d is not ready: %s" % (a.index, label))
    ok, why = parse_yes(a.reply, order, [o.get("symbol", "") for o in orders if isinstance(o, dict)], a.index)
    if not ok:
        print("Not recorded: %s. Ask the user again with the ticket for order %d." % (why, a.index))
        return 1
    rec = _base_rec(order, a.index, now, today, cfg)
    rec.update({"kind": kind_of(order, rv), "status": "approved", "reply": a.reply})
    if order.get("legs"):
        rec["legs"] = order["legs"]
        rec["flat_by"] = order.get("flat_by")
        rec["target"] = _f(order.get("take_profit_limit_price"))
        rec["stop_limit"] = _f(order.get("stop_loss_limit_price"))
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded your yes for order %d: %s." % (a.index, plain(order)))
    tool, legacy, args = tool_call(order)
    if broker_name(cfg) == "paper":
        print("PAPER account: do NOT call any Kite tool. Fill it in the local journal:")
        print("  ticket.py paper --index %d        (a delayed quote; or --price P)" % a.index)
    else:
        print("Now call the Kite MCP tool `%s` (%s) with exactly:" % (tool, mcp_name(tool)))
        print(json.dumps(args, indent=2, ensure_ascii=False))
        print("(older servers: `%s` with %s)" % (legacy, json.dumps(legacy_input(order), ensure_ascii=False)))
        print("Claude's card shows Allow once / Deny. If Kite answers approval_required, show the user the link, "
              "do NOT call the tool again, and record it: ticket.py result --index %d --status approval_required "
              "--approval-id ID. Then: ticket.py result --index %d --status placed|denied|failed" % (a.index, a.index))
    return 0


def cmd_decline(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    rec = _base_rec(order, a.index, now, today, cfg)
    rec.update({"status": "declined", "reply": a.reply or "no"})
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded: you said no to order %d (%s). Nothing was sent." % (a.index, plain(order)))
    return 0


def _carry(rec, new):
    for k in ("qty", "kind", "max_loss", "max_loss_net", "stop", "product", "tag", "tool", "legacy_tool", "exchange",
              "tradingsymbol", "legs", "flat_by", "target", "stop_limit", "paper", "broker"):
        if rec.get(k) is not None:
            new[k] = rec[k]
    return new


def cmd_result(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    fp = fingerprint(order)
    rec = latest(state, fp, today)
    if not rec or rec.get("status") not in ("approved", "approval_required"):
        raise TicketError("order %d has no yes recorded today; a result can only follow an approval" % a.index)
    if broker_name(cfg) == "paper" and a.status == "placed":
        raise TicketError("this is a PAPER account: nothing was sent to Kite. Use ticket.py paper --index %d" % a.index)
    new = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fp, "symbol": rec["symbol"],
           "side": rec["side"], "plain": rec["plain"], "status": a.status}
    _carry(rec, new)
    if a.broker_id:
        new["broker_order_id"] = a.broker_id
    if a.approval_id:
        new["approval_id"] = a.approval_id
    if a.note:
        new["note"] = a.note
    state["orders"].append(new)
    write_json(a.state, state)
    print("Recorded order %d as %s." % (a.index, a.status))
    if a.status == "approval_required":
        print("Kite holds it until you approve it in the browser (the link expires in 5 minutes). Do NOT call the "
              "tool again: after you review it, ask Claude to check `orders` with mode approval_status and "
              "approval_id %s, then record the result here." % (a.approval_id or "<id>"))
        return 0
    if a.status == "placed" and a.filled_qty and a.filled_price:
        for m in _new_account_note(a.portfolio, cfg, order_budget(order)):
            print(m)
        apply_fill(a.portfolio, cfg, rec["symbol"], rec["side"], a.filled_qty, a.filled_price, today,
                   rec.get("product"), budget=order_budget(order))
        log_fill(a.state, now, today, rec["symbol"], rec["side"], a.filled_qty, a.filled_price,
                 {"kind": rec.get("kind"), "product": rec.get("product"), "tag": rec.get("tag"),
                  "broker_order_id": a.broker_id})
        print("Added the fill to %s." % a.portfolio)
        if rec.get("kind") == "entry" and rec.get("legs"):
            print("Next, at once: the protective stop. ticket.py protect --symbol '%s' writes it as the next ticket "
                  "(trader-risk, then your yes)." % rec["symbol"])
    elif a.status == "placed":
        print("When it fills (orders mode=history shows COMPLETE), record it: ticket.py fill --symbol '%s' --side %s "
              "--qty Q --price P" % (rec["symbol"], rec["side"]))
    elif a.status == "failed":
        print("A failed order is not retried without a new risk check and a new yes. After a timeout, check "
              "`orders` mode=list / history first: it may have gone through.")
    return 0


def cmd_fill(a):
    cfg = read_json(a.config, "config", required=False) or {}
    now = parse_now(a.now)
    date = a.date or now.date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise TicketError("--date wants a date like 2026-11-19")
    sym = norm(a.symbol)
    pf = apply_fill(a.portfolio, cfg, sym, a.side, a.qty, a.price, date, a.product)
    log_fill(a.state, now, date, sym, a.side, a.qty, a.price, {"product": a.product} if a.product else None)
    print("Recorded %s %s %s at %s on %s in %s. Cash now %s." % (a.side, a.qty, sym, rupees(a.price), date,
                                                                a.portfolio, money(pf["cash"])))
    if a.side == "sell":
        print("If a stop-loss order or a GTT is still open for %s, cancel or delete it now: a leftover SL sell "
              "would open a short if it triggered." % sym)
    return 0


def _held(portfolio_path, sym):
    pf = read_json(portfolio_path, "portfolio", required=False) or {}
    qty, prod = 0.0, None
    for p in pf.get("positions", []):
        if norm_or_raw(p.get("ticker") or p.get("symbol")) == sym:
            qty += _f(p.get("shares", p.get("qty"))) or 0
            prod = p.get("product") or prod
    return qty, prod


def _write_ticket(path, order, cfg, now, source, note):
    old = read_json(path, "orders", required=False)
    replaced = len(old.get("orders", [])) if isinstance(old, dict) else 0
    doc = {"created_by": "trader-broker", "created_at": ist_iso(now), "status": "proposed",
           "paper": broker_name(cfg) == "paper", "broker": broker_name(cfg), "currency": "INR", "exchange": "NSE",
           "timezone": "IST", "note": note, "source": source, "orders": [order], "disclaimer": DISCLAIMER}
    write_json(path, doc)
    return replaced


def _last_entry(state, sym, today):
    """The last entry placed (live or paper) today for sym, with its legs."""
    found = None
    for r in state.get("orders", []):
        if norm_or_raw(r.get("symbol")) == sym and r.get("status") == "placed" and r.get("kind", "entry") == "entry" \
                and r.get("legs") and rec_day(r) == today:
            found = r
    return found


def _filled_qty(state, sym, today, tag=None, side="buy"):
    q = 0.0
    for r in state.get("orders", []):
        if r.get("status") == "filled" and norm_or_raw(r.get("symbol")) == sym and rec_day(r) == today \
                and r.get("side") == side and (tag is None or r.get("tag") in (None, tag)):
            q += _f(r.get("qty")) or 0
    return int(round(q))


def cmd_protect(a):
    cfg = read_json(a.config, "config", required=False) or {}
    now, today = _clock(a)
    sym = norm(a.symbol)
    state = load_state(a.state)
    rec = _last_entry(state, sym, today)
    if not rec:
        raise TicketError("no entry for %s placed today with its legs in %s; the protective leg comes from the entry "
                          "trader-budget wrote" % (sym, a.state))
    shorted = rec.get("side") == "sell"
    qty = int(a.qty) if a.qty else (_filled_qty(state, sym, today, rec.get("tag"), "sell" if shorted else "buy")
                                    or int(_f(rec.get("qty")) or 0))
    if qty <= 0:
        raise TicketError("no filled quantity for %s: record the fill first (ticket.py result ... --filled-qty, or "
                          "ticket.py fill)" % sym)
    legs = {x.get("role"): x for x in rec["legs"]}
    code = symbols.nse_code(sym)
    if "stop" in legs and shorted:
        args = dict(legs["stop"]["args"])
        args["quantity"] = qty
        order = {"symbol": sym, "side": "buy", "qty": str(qty),
                 "type": "stop_limit" if args.get("order_type") == "SL" else "stop", "time_in_force": "day",
                 "stop_price": _p(args["trigger_price"])}
        if args.get("price") is not None:
            order["limit_price"] = _p(args["price"])
        order.update({k: v for k, v in args.items()})
        order.update({"tool": "orders", "legacy_tool": "place_order",
                      "why": "the protective SL BUY stop for the %s intraday short, right after the sale filled (%d "
                             "shares)" % (sym, qty)})
        what = "SL buy"
    elif "stop" in legs:
        args = dict(legs["stop"]["args"])
        args["quantity"] = qty
        order = {"symbol": sym, "side": "sell", "qty": str(qty),
                 "type": "stop_limit" if args.get("order_type") == "SL" else "stop", "time_in_force": "day",
                 "stop_price": _p(args["trigger_price"])}
        if args.get("price") is not None:
            order["limit_price"] = _p(args["price"])
        order.update({k: v for k, v in args.items()})
        order.update({"tool": "orders", "legacy_tool": "place_order",
                      "why": "the protective stop for the %s %s entry, right after the fill (%d shares)"
                             % (sym, rec.get("product") or "MIS", qty)})
        what = "SL sell"
    elif "gtt_oco" in legs:
        args = dict(legs["gtt_oco"]["args"])
        p, when, src = latest_price(sym, now, a.price, a.prices)
        args["last_price"] = round(p, 2)
        args["lower_quantity"] = args["upper_quantity"] = qty
        for k in ("lower_trigger_value", "upper_trigger_value"):
            gap = abs(float(args[k]) - p) / p * 100
            if gap < 0.25:
                raise TicketError("the GTT %s %s is only %.2f%% from the last price %s; Kite disables a GTT within "
                                  "0.25%%. Wait, or sell by hand" % (k, rupees(args[k]), gap, rupees(p)))
        order = {"symbol": sym, "side": "sell", "qty": str(qty), "type": "limit", "time_in_force": "gtc",
                 "order_class": "oco", "take_profit_limit_price": _p(args["upper_trigger_value"]),
                 "stop_loss_stop_price": _p(args["lower_trigger_value"]),
                 "stop_loss_limit_price": _p(args["lower_limit_price"])}
        order.update(args)
        order.update({"tool": "gtt", "legacy_tool": "place_gtt_order", "product": "CNC",
                      "why": "stop and target for the %s CNC entry as one GTT OCO (%d shares, last price %s from %s)"
                             % (sym, qty, rupees(p), src)})
        what = "GTT OCO"
    else:
        raise TicketError("the %s entry has no stop or GTT leg" % sym)
    order["plan"] = {"product": rec.get("product"), "entry_tag": rec.get("tag"), "flat_by": rec.get("flat_by")}
    replaced = _write_ticket(a.orders, order, cfg, now, "ticket.py protect %s on %s" % (sym, today),
                             "Protective leg. Nothing is placed until trader-risk passes it and you say yes in the chat.")
    print("Protect %s: %s." % (sym, plain(order)))
    print("Wrote it to %s%s." % (a.orders, (" (it replaced %d earlier proposal%s)" % (replaced, "" if replaced == 1 else "s"))
                                 if replaced else ""))
    print("Next: trader-risk (check.py; a sell of shares you hold is an exit, never blocked by the day limits),")
    print("then ticket.py show and the user's yes for this %s." % what)
    if "gtt_oco" in legs:
        print("Remind the user: the shares reach the demat at T+1, so a GTT stop that triggers today may be rejected;")
        print("trader-alerts watches the stop on day 1. If they sell by hand, delete the GTT (gtt mode=delete).")
    return 0


def cmd_target(a):
    cfg = read_json(a.config, "config", required=False) or {}
    now, today = _clock(a)
    sym = norm(a.symbol)
    state = load_state(a.state)
    rec = _last_entry(state, sym, today)
    held, prod = _held(a.portfolio, sym)
    if held < -1e-9 or (rec or {}).get("side") == "sell":
        return _target_short(a, cfg, now, today, sym, rec, held, prod)
    qty = int(a.qty) if a.qty else int(round(held))
    if qty <= 0:
        raise TicketError("no %s shares in %s; pass --qty if you hold some" % (sym, a.portfolio))
    tgt = _f(a.price) if a.price else (rec or {}).get("target")
    if not tgt:
        raise TicketError("no target for %s today: pass --price" % sym)
    tgt = market.round_to_tick(tgt, "down")
    order = {"symbol": sym, "side": "sell", "qty": str(qty), "type": "limit", "time_in_force": "day",
             "limit_price": _p(tgt), "product": (rec or {}).get("product") or prod or "MIS",
             "mode": "modify", "variety": "regular", "order_id": a.stop_order_id, "order_type": "LIMIT",
             "price": round(tgt, 2), "tool": "orders", "legacy_tool": "modify_order",
             "why": "the target %s is here: modify the stop order %s into a LIMIT sell, so only one exit order exists"
                    % (rupees(tgt), a.stop_order_id)}
    replaced = _write_ticket(a.orders, order, cfg, now, "ticket.py target %s on %s" % (sym, today),
                             "Target ticket. Nothing is sent until trader-risk passes it and you say yes in the chat.")
    print("Target %s: %s." % (sym, plain(order)))
    print("Wrote it to %s%s." % (a.orders, " (it replaced %d earlier proposal%s)" % (replaced, "" if replaced == 1 else "s")
                                 if replaced else ""))
    print("If Kite rejects the modify, cancel the stop (orders mode=cancel) and place a SELL LIMIT at %s: the "
          "position is unprotected for those seconds, so say so." % rupees(tgt))
    return 0


def _target_short(a, cfg, now, today, sym, rec, held, prod):
    """target for an intraday short: modify the SL BUY stop into a LIMIT BUY at the target (rounded UP)."""
    qty = int(a.qty) if a.qty else int(round(-held))
    if qty <= 0:
        raise TicketError("no %s short in %s; pass --qty if you are short" % (sym, a.portfolio))
    tgt = _f(a.price) if a.price else (rec or {}).get("target")
    if not tgt:
        raise TicketError("no target for %s today: pass --price" % sym)
    tgt = market.round_to_tick(tgt, "up")
    order = {"symbol": sym, "side": "buy", "qty": str(qty), "type": "limit", "time_in_force": "day",
             "limit_price": _p(tgt), "product": "MIS",
             "mode": "modify", "variety": "regular", "order_id": a.stop_order_id, "order_type": "LIMIT",
             "price": round(tgt, 2), "tool": "orders", "legacy_tool": "modify_order",
             "why": "the short's target %s is here: modify the SL BUY stop %s into a LIMIT buy (cover), so only one "
                    "exit order exists" % (rupees(tgt), a.stop_order_id)}
    replaced = _write_ticket(a.orders, order, cfg, now, "ticket.py target %s on %s" % (sym, today),
                             "Target ticket (cover a short). Nothing is sent until trader-risk passes it and you say "
                             "yes in the chat.")
    print("Target %s (short): %s." % (sym, plain(order)))
    print("Wrote it to %s%s." % (a.orders, " (it replaced %d earlier proposal%s)" % (replaced, "" if replaced == 1 else "s")
                                 if replaced else ""))
    print("If Kite rejects the modify, cancel the stop (orders mode=cancel) and place a BUY LIMIT at %s: the short is "
          "unprotected for those seconds, so say so." % rupees(tgt))
    return 0


def _flatten_tag(state_path, sym, now, today):
    """The entry's ticket tag with role x (flatten), e.g. tr26111901x; tr<YYMMDD>00x without one."""
    rec = _last_entry(load_state(state_path), sym, today)
    t = str((rec or {}).get("tag") or "")
    if re.match(r"^tr\d{8}[a-z]$", t):
        return t[:-1] + "x"
    return "tr%s00x" % now.strftime("%y%m%d")


def cmd_flatten(a):
    cfg = read_json(a.config, "config", required=False) or {}
    sym = norm(a.symbol)
    now, today = _clock(a)
    source = "the broker (portfolio positions, net)"
    held, held_prod = _held(a.portfolio, sym)
    if a.qty is not None:
        qty = _f(a.qty)
        if qty is None or qty <= 0 or abs(qty - round(qty)) > 1e-9:
            raise TicketError("--qty wants the whole number of shares you hold, like --qty 23")
        qty = int(round(qty))
    else:
        qty = int(round(abs(held)))
        source = a.portfolio
        if qty <= 0:
            raise TicketError("nothing to flatten: no %s shares in %s. Check Kite (portfolio mode=positions, the "
                              "net row) and pass --qty if you do hold some" % (sym, a.portfolio))
    plan = read_json(a.plan, "plan", required=False) or {}
    plan_fb = plan.get("flat_by") if norm_or_raw(plan.get("symbol", "")) == sym else None
    prod = (a.product or held_prod or (plan.get("product") if plan_fb else None) or "MIS").upper()
    fb = flat_by_for(now.date(), plan_fb, cfg.get("flat_by")) if prod == "MIS" else None
    p, when, src = latest_price(sym, now, a.price, a.prices)
    cover = held < -1e-9 and a.qty is None or (held < -1e-9 and qty <= -held + 1e-9)
    if cover:
        # an intraday short: a marketable LIMIT BUY (last x 1.005, rounded up) closes it by the flat-by
        lim = market.round_to_tick(p * (2 - FLATTEN_DISCOUNT), "up")
    else:
        lim = market.round_to_tick(p * FLATTEN_DISCOUNT, "down")
    order = {"symbol": sym, "side": "buy" if cover else "sell", "qty": str(qty), "type": "limit", "time_in_force": "day",
             "limit_price": _p(lim), "product": prod}
    if a.stop_order_id:
        order.update({"mode": "modify", "variety": "regular", "order_id": a.stop_order_id, "order_type": "LIMIT",
                      "price": round(lim, 2), "tool": "orders", "legacy_tool": "modify_order"})
    else:
        order.update({"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": symbols.nse_code(sym),
                      "transaction_type": "BUY" if cover else "SELL", "quantity": qty, "order_type": "LIMIT",
                      "price": round(lim, 2),
                      "validity": "DAY", "tag": _flatten_tag(a.state, sym, now, today),
                      "tool": "orders", "legacy_tool": "place_order"})
    order["why"] = (("flat by %s IST: buys back (covers) the %s intraday short before then with a marketable LIMIT "
                     "BUY at %s (last %s from %s x 1.005, rounded up to the tick; qty from %s)"
                     % (fb.strftime("%H:%M") if fb else "the close", sym, rupees(lim), rupees(p), src, source))
                    if cover else
                    "flat by %s IST: closes the %s %s position before then with a marketable LIMIT at %s (last %s "
                    "from %s x 0.995, rounded down to the tick; qty from %s)"
                    % (fb.strftime("%H:%M") if fb else "the end of the swing", sym, prod, rupees(lim), rupees(p), src,
                       source)) if prod == "MIS" else (
                    "time exit for the %s CNC swing: a marketable LIMIT at %s (last %s from %s x 0.995; qty from %s)"
                    % (sym, rupees(lim), rupees(p), src, source))
    order["flat_by"] = fb.strftime("%H:%M") if fb else None
    replaced = _write_ticket(a.orders, order, cfg, now, "ticket.py flatten %s on %s" % (sym, today),
                             "Flatten ticket. Nothing is placed until trader-risk passes it and you say yes in the chat.")
    if prod == "MIS":
        print("Flatten %s: %s (flat by %s IST)." % (sym, plain(order), fb.strftime("%H:%M")))
        if now.time() >= fb:
            print("WARNING: it is already %s IST, at or past the flat-by: send it now. Zerodha squares MIS off from "
                  "15:12 (F&O stocks) for ₹50 + GST an order, and may not manage to." % now.strftime("%H:%M"))
    else:
        print("Flatten %s: %s." % (sym, plain(order)))
    print("Wrote it to %s%s." % (a.orders, (" (it replaced %d earlier proposal%s)" % (replaced, "" if replaced == 1 else "s"))
                                 if replaced else ""))
    if a.qty is None:
        print("The qty comes from %s. Check it against Kite (portfolio mode=positions, the net row) before you say yes."
              % source)
    print("Next:")
    print("  1. trader-risk: check.py. A sell that only closes what you hold is never blocked by the daily")
    print("     limits or the entry window.")
    print("  2. ticket.py show, then the user's yes for this one order.")
    if a.stop_order_id:
        print("  3. This MODIFIES the open stop order %s, so only one exit order exists." % a.stop_order_id)
    else:
        print("  3. If a stop-loss order (or a GTT) is still open for %s, modify it instead (--stop-order-id ID) or" % sym)
        print("     cancel it (orders mode=cancel, Needs approval) right after this fills: a leftover SL sell would open")
        print("     a short in MIS if it triggered.")
    return 0


def cmd_log(a):
    state = load_state(a.state)
    now, today = _clock(a)
    rows = [r for r in state.get("orders", []) if a.all or rec_day(r) == today]
    if not rows:
        print("No decisions recorded%s." % ("" if a.all else " today"))
        return 1
    for r in rows:
        extra = (" id " + r["broker_order_id"]) if r.get("broker_order_id") else ""
        reply = (' reply "%s"' % r["reply"]) if r.get("reply") and r["status"] in ("approved", "declined") else ""
        loss = ""
        if r["status"] == "placed":
            v = r.get("max_loss_net", r.get("max_loss"))
            if v is not None:
                loss = " max loss %s" % money(v)
        idx = ("#%s" % r["index"]) if r.get("index") is not None else "  "
        paper = " [paper]" if r.get("paper") else ""
        print("%s  %s %-9s %s%s%s%s%s" % (r.get("at"), idx, r.get("status"), r.get("plain"), reply, loss, extra, paper))
    placed = sum(1 for r in rows if r.get("status") == "placed")
    print("%d placed%s." % (placed, "" if a.all else " today"))
    return 0


# ---------------------------------------------------------------- the paper journal

def load_paper(path):
    doc = read_json(path, "paper journal", required=False)
    if not isinstance(doc, dict):
        doc = {}
    doc.setdefault("created_by", "trader-broker")
    doc.setdefault("currency", "INR")
    doc["note"] = PAPER_NOTE
    doc.setdefault("orders", [])
    doc.setdefault("trades", [])
    return doc


def _paper_id(doc):
    return "P%d" % (len(doc["orders"]) + 1)


def _entry_fill(args, price):
    """(filled, fill price, why) for a buy at a quote `price`."""
    kt = args.get("order_type")
    lim, trg = _f(args.get("price")), _f(args.get("trigger_price"))
    if kt == "LIMIT":
        if price <= lim + 1e-9:
            return True, min(price, lim), "the last price %s is at or under the limit %s" % (rupees(price), rupees(lim))
        return False, None, "the last price %s is above the limit %s: the order rests" % (rupees(price), rupees(lim))
    if kt == "SL":
        if price < trg - 1e-9:
            return False, None, "the last price %s is under the trigger %s: TRIGGER PENDING" % (rupees(price), rupees(trg))
        if price > lim + 1e-9:
            return False, None, "the last price %s is above the limit %s: triggered but not filled" % (rupees(price),
                                                                                                    rupees(lim))
        return True, price, "triggered at %s, filled inside the limit %s" % (rupees(price), rupees(lim))
    return True, price, "a market order fills at the last price %s" % rupees(price)


def _sell_fill(args, price):
    kt = args.get("order_type")
    lim = _f(args.get("price"))
    if kt == "LIMIT":
        if price >= lim - 1e-9:
            return True, max(price, lim), "the last price %s is at or over the limit %s" % (rupees(price), rupees(lim))
        return False, None, "the last price %s is under the limit %s: the order rests" % (rupees(price), rupees(lim))
    return True, price, "filled at the last price %s" % rupees(price)


def _short_entry_fill(args, price):
    """(filled, fill price, why) for a short SALE at a quote `price` (a LIMIT sell or an SL sell)."""
    kt = args.get("order_type")
    lim, trg = _f(args.get("price")), _f(args.get("trigger_price"))
    if kt == "LIMIT":
        if price >= lim - 1e-9:
            return True, max(price, lim), "the last price %s is at or over the sell limit %s" % (rupees(price),
                                                                                                rupees(lim))
        return False, None, "the last price %s is under the sell limit %s: the order rests" % (rupees(price), rupees(lim))
    if kt == "SL":
        if price > trg + 1e-9:
            return False, None, "the last price %s is above the trigger %s: TRIGGER PENDING" % (rupees(price), rupees(trg))
        if price < lim - 1e-9:
            return False, None, "the last price %s is under the sell limit %s: triggered but not filled" % (
                rupees(price), rupees(lim))
        return True, price, "triggered at %s, sold inside the limit %s" % (rupees(price), rupees(lim))
    return True, price, "a market sale fills at the last price %s" % rupees(price)


def _buy_fill(args, price):
    lim = _f(args.get("price"))
    if args.get("order_type") == "LIMIT":
        if price <= lim + 1e-9:
            return True, min(price, lim), "the last price %s is at or under the limit %s" % (rupees(price), rupees(lim))
        return False, None, "the last price %s is over the limit %s: the order rests" % (rupees(price), rupees(lim))
    return True, price, "bought back at the last price %s" % rupees(price)


def _close_trade(tr, price, when, reason, doc, a, cfg, now, today):
    q = tr["qty"]
    if tr.get("direction") == "short":
        chg = costs.charges(q * price, q * tr["entry_price"], tr["product"])     # buy = the cover, sell = the sale
        apply_fill(a.portfolio, cfg, tr["symbol"], "buy", q, price, today, tr["product"], charges=chg["total"],
                   short=True)
        log_fill(a.state, when, today, tr["symbol"], "buy", q, price,
                 {"kind": "exit", "product": tr["product"], "paper": True, "broker": "paper", "exit_reason": reason,
                  "tag": tr.get("tag"), "charges": chg["total"], "short": True})
        gross = round(q * (tr["entry_price"] - price), 2)
        tr.update({"state": "closed", "exit_price": round(price, 2), "exit_at": ist_iso(when), "exit_reason": reason,
                   "pnl": gross, "charges": chg["total"], "pnl_net": round(gross - chg["total"], 2)})
        for o in doc["orders"]:
            if o.get("trade") == tr["id"] and o.get("status") in ("OPEN", "TRIGGER PENDING"):
                o["status"] = "CANCELLED"
                o["note"] = "cancelled when the short was covered (%s): one exit order per position" % reason
        return "%s %s: bought back %d at %s (%s IST) to cover the short. P&L %s before charges, %s after %s charges." % (
            tr["symbol"], reason, q, rupees(price), when.strftime("%H:%M"), money(gross),
            money(gross - chg["total"]), money(chg["total"]))
    chg = costs.charges(q * tr["entry_price"], q * price, tr["product"])
    apply_fill(a.portfolio, cfg, tr["symbol"], "sell", q, price, today, tr["product"], charges=chg["total"])
    log_fill(a.state, when, today, tr["symbol"], "sell", q, price,
             {"kind": "exit", "product": tr["product"], "paper": True, "broker": "paper", "exit_reason": reason,
              "tag": tr.get("tag"), "charges": chg["total"]})
    gross = round(q * (price - tr["entry_price"]), 2)
    tr.update({"state": "closed", "exit_price": round(price, 2), "exit_at": ist_iso(when), "exit_reason": reason,
               "pnl": gross, "charges": chg["total"], "pnl_net": round(gross - chg["total"], 2)})
    for o in doc["orders"]:
        if o.get("trade") == tr["id"] and o.get("status") in ("OPEN", "TRIGGER PENDING"):
            o["status"] = "CANCELLED"
            o["note"] = "cancelled when the position closed (%s): one exit order per position" % reason
    return "%s %s: %s %d at %s (%s IST). P&L %s before charges, %s after %s charges." % (
        tr["symbol"], reason, "sold", q, rupees(price), when.strftime("%H:%M"), money(gross),
        money(gross - chg["total"]), money(chg["total"]))


def _arm(doc, tr, order, today):
    """The protective legs of a filled paper entry: what a careful trader would place at Kite."""
    legs = {x.get("role"): x for x in order.get("legs") or []}
    if "stop" in legs:
        a = legs["stop"]["args"]
        tr["stop"] = _f(a.get("trigger_price"))
        tr["stop_limit"] = _f(a.get("price"))
    elif "gtt_oco" in legs:
        a = legs["gtt_oco"]["args"]
        tr["stop"] = _f(a.get("lower_trigger_value"))
        tr["stop_limit"] = _f(a.get("lower_limit_price"))
        tr["target_limit"] = _f(a.get("upper_limit_price"))
        tr["gtt"] = True
    else:
        tr["stop"] = _f(order.get("stop_loss_stop_price"))
        tr["stop_limit"] = _f(order.get("stop_loss_limit_price"))
    tr["target"] = _f(order.get("take_profit_limit_price")) or (_f(legs["target"]["args"].get("price"))
                                                               if "target" in legs else None)
    if tr["product"] == "MIS":
        tr["flat_by"] = flat_by_for(datetime.date.fromisoformat(today), order.get("flat_by"),
                                    (order.get("plan") or {}).get("flat_by")).strftime("%H:%M")
    if tr.get("stop"):
        doc["orders"].append({"id": _paper_id(doc), "trade": tr["id"], "role": "gtt_oco" if tr.get("gtt") else "stop",
                              "symbol": tr["symbol"], "side": "buy" if tr.get("direction") == "short" else "sell",
                              "qty": tr["qty"], "product": tr["product"],
                              "order_type": "GTT" if tr.get("gtt") else ("SL" if tr.get("stop_limit") else "SL-M"),
                              "trigger_price": tr["stop"], "price": tr.get("stop_limit"),
                              "target": tr.get("target"), "status": "TRIGGER PENDING", "placed_at": tr["entry_at"]})


def _bars_after(sym, start, now):
    """5-minute bars that START at or after `start` and have ended by `now` (nsetrader.data, delayed)."""
    with pinned_clock(now):
        s = data.get_series(sym, "5m", 7)
    out = []
    for i in range(len(s)):
        st = market.to_ist(s.t[i])
        end = st + datetime.timedelta(minutes=5)
        if st >= start and end <= now:
            out.append((st, end, s.o[i], s.h[i], s.l[i], s.c[i]))
    return out, s.provider


def _walk_short(tr, bars):
    """_walk mirrored for a short: the stop is ABOVE (a high touches it), the target BELOW; a bar touching both is
    the stop; an SL buy that gaps through its limit is taken at the bar's high (conservative)."""
    stop, lim, tgt = tr.get("stop"), tr.get("stop_limit"), tr.get("target")
    fb = hhmm(tr.get("flat_by")) if tr.get("flat_by") else None
    last = None
    for st, end, o, h, l, c in bars:
        if fb is not None and st.time() >= fb:
            if last is not None:
                return "flat-by %s" % tr["flat_by"], last[1], last[0]
            return "flat-by %s" % tr["flat_by"], o, st
        hit_stop = stop is not None and h >= stop - 1e-9
        hit_tgt = tgt is not None and l <= tgt + 1e-9
        if hit_stop:
            if lim is None:
                return "stop", max(stop, o), st
            if o < stop:
                return "stop", lim, st
            if o <= lim:
                return "stop", o, st
            return "stop", h, st
        if hit_tgt:
            return "target", min(tgt, o) if o < tgt else tgt, st
        last = (end, c)
        if fb is not None and end.time() >= fb:
            return "flat-by %s" % tr["flat_by"], c, end
    return None


def _walk(tr, bars):
    """First exit on these bars: (reason, price, time) or None. A bar that touches both the stop and the
    target counts as the stop; a gap through a level fills at the bar's open; a sell SL that gaps through
    its limit is taken at the bar's low (conservative, brokers-india.md §5)."""
    if tr.get("direction") == "short":
        return _walk_short(tr, bars)
    stop, lim, tgt = tr.get("stop"), tr.get("stop_limit"), tr.get("target")
    fb = hhmm(tr.get("flat_by")) if tr.get("flat_by") else None
    last = None
    for st, end, o, h, l, c in bars:
        if fb is not None and st.time() >= fb:
            if last is not None:
                return "flat-by %s" % tr["flat_by"], last[1], last[0]
            return "flat-by %s" % tr["flat_by"], o, st
        hit_stop = stop is not None and l <= stop + 1e-9
        hit_tgt = tgt is not None and h >= tgt - 1e-9
        if hit_stop:
            if lim is None:                      # SL-M: the trigger, or the open after a gap down
                return "stop", min(stop, o), st
            if o > stop:                         # triggered inside the bar: take the limit (the worst inside it)
                return "stop", lim, st
            if o >= lim:                         # opened below the trigger, above the limit: fills at the open
                return "stop", o, st
            return "stop", l, st                 # gapped through the limit: assume the bar's low
        if hit_tgt:
            px = max(tgt, o) if o > tgt else (tr.get("target_limit") or tgt) if tr.get("gtt") else tgt
            return "target", px, st
        last = (end, c)
        if fb is not None and end.time() >= fb:
            return "flat-by %s" % tr["flat_by"], c, end
    return None


def cmd_paper(a):
    cfg = read_json(a.config, "config", required=False) or {}
    if broker_name(cfg) != "paper":
        raise TicketError("this is a LIVE config (\"paper\": false): the paper journal is not used. Use result.")
    now, today = _clock(a)
    doc = load_paper(a.journal)
    msgs = []
    if a.index is not None:
        orders, cfg, risk, state, today, now = _load(a)
        order = _pick(orders, a.index)
        fp = fingerprint(order)
        amo = is_amo(order)
        if amo and (not amo_hours(now.time()) or (market.is_trading_day(now.date())
                                                  and market.OPEN <= now.time() < market.CLOSE)):
            raise TicketError("order %d is an AMO: Kite takes AMOs from 16:00 to 08:58 IST (not 01:00 to 05:30), and "
                              "it is %s. For the session now, size a regular CNC order (trader-budget without --amo), "
                              "then trader-risk and your yes" % (a.index, now.strftime("%a %Y-%m-%d %H:%M IST")))
        rec = latest_for_amo(state, fp, now) if amo else latest(state, fp, today)
        if not rec or rec.get("status") != "approved":
            if rec and rec.get("status") == "placed":
                raise TicketError("order %d is already in the paper journal (%s at %s)"
                                  % (a.index, rec.get("broker_order_id"), rec.get("at")))
            raise TicketError("order %d has no yes recorded today: the paper journal fills only an order you said "
                              "yes to (ticket.py approve)" % a.index)
        late = entry_expired(order, now, cfg) if rec.get("kind", "entry") == "entry" else None
        if late:
            raise TicketError("order %d cannot go in now: %s" % (a.index, late))
        tool, legacy, args = tool_call(order)
        sym = rec["symbol"]
        p, when, src = latest_price(sym, now, a.price, a.prices)
        pid = _paper_id(doc)
        side = rec["side"]
        plan_budget = order_budget(order)
        short_entry = is_short(order)
        open_short = next((t for t in doc["trades"] if t["symbol"] == sym and t["state"] == "open"
                           and t.get("direction") == "short"), None)
        if (side == "buy" and not open_short or short_entry) and not (tool == "gtt" or args.get("mode") == "modify"):
            # before anything is written: the entry's fill must be able to start the paper account
            start_budget(a.portfolio, cfg, plan_budget)
        base = {"id": pid, "symbol": sym, "side": side, "qty": int(_f(rec["qty"]) or 0), "product": rec.get("product"),
                "order_type": args.get("order_type") or ("GTT" if tool == "gtt" else None),
                "price": _f(args.get("price")), "trigger_price": _f(args.get("trigger_price")), "tag": args.get("tag"),
                "fingerprint": fp, "placed_at": ist_iso(now)}
        session = amo_session(now).isoformat() if amo else today
        placed = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fp, "symbol": sym,
                  "side": side, "plain": rec["plain"], "status": "placed", "broker_order_id": pid}
        if amo:
            placed["session"] = session
        _carry(rec, placed)
        state.setdefault("orders", []).append(placed)
        write_json(a.state, state)
        if tool == "gtt" or args.get("mode") == "modify" or (args.get("order_type") in ("SL", "SL-M") and side == "sell"
                                                             and not short_entry) \
                or (args.get("order_type") in ("SL", "SL-M") and side == "buy" and open_short):
            # a protective order: in paper the open trade's stop / target / GTT is updated
            tr = next((t for t in doc["trades"] if t["symbol"] == sym and t["state"] == "open"), None)
            if not tr:
                raise TicketError("no open paper trade in %s to attach this to" % sym)
            if args.get("mode") == "modify" and _f(args.get("price")):
                tr["stop"], tr["stop_limit"] = None, None
                tr["target"] = _f(args["price"])
                if tr.get("direction") == "short":
                    msgs.append("%s: the paper stop became a LIMIT buy at %s." % (sym, rupees(args["price"])))
                    ok, px, why = _buy_fill({"order_type": "LIMIT", "price": args["price"]}, p)
                    if ok:
                        msgs.append(_close_trade(tr, px, when, "limit buy", doc, a, cfg, now, today))
                else:
                    msgs.append("%s: the paper stop became a LIMIT sell at %s." % (sym, rupees(args["price"])))
                    ok, px, why = _sell_fill({"order_type": "LIMIT", "price": args["price"]}, p)
                    if ok:
                        msgs.append(_close_trade(tr, px, when, "limit sell", doc, a, cfg, now, today))
            else:
                msgs.append("%s: protective order armed in the paper journal (%s)." % (sym, plain(order)))
            base["status"] = "TRIGGER PENDING"
            doc["orders"].append(base)
        elif short_entry:
            ok, px, why = _short_entry_fill(args, p)
            base["status"] = "COMPLETE" if ok else ("TRIGGER PENDING" if "TRIGGER" in why else "OPEN")
            base["note"] = why
            doc["orders"].append(base)
            tid = "T%d" % (len(doc["trades"]) + 1)
            tr = {"id": tid, "symbol": sym, "product": rec.get("product") or "MIS", "qty": base["qty"],
                  "entry_order": pid, "tag": args.get("tag"), "state": "open" if ok else "pending",
                  "entry_limit": _f(args.get("price")), "entry_trigger": _f(args.get("trigger_price")),
                  "placed_at": ist_iso(now), "session": session, "direction": "short"}
            if plan_budget:
                tr["budget"] = plan_budget
            doc["trades"].append(tr)
            base["trade"] = tid
            if ok:
                tr["entry_price"] = round(px, 2)
                tr["entry_at"] = ist_iso(now)
                msgs.extend(_new_account_note(a.portfolio, cfg, plan_budget))
                apply_fill(a.portfolio, cfg, sym, "sell", base["qty"], px, today, tr["product"], budget=plan_budget,
                           short=True)
                log_fill(a.state, now, today, sym, "sell", base["qty"], px,
                         {"kind": "entry", "product": tr["product"], "paper": True, "broker": "paper",
                          "tag": args.get("tag"), "broker_order_id": pid, "short": True})
                _arm(doc, tr, order, today)
                msgs.append("PAPER fill: SHORT SALE, SELL %d %s at %s (%s, %s; %s)." % (
                    base["qty"], sym, rupees(px), why, src, when.strftime("%H:%M IST")))
                if tr.get("stop"):
                    msgs.append("Armed: SL BUY stop %s%s, target %s (a limit buy), bought back by %s IST." % (
                        rupees(tr["stop"]), (" (limit %s)" % rupees(tr["stop_limit"])) if tr.get("stop_limit") else "",
                        rupees(tr["target"]) if tr.get("target") else "none", tr.get("flat_by") or "the flat-by"))
                msgs.append("Check it later with: ticket.py paper (it reads the 5-minute bars since the fill).")
            else:
                msgs.append("PAPER: SHORT SALE of %d %s not filled yet: %s. ticket.py paper checks it again on the next "
                            "bars." % (base["qty"], sym, why))
        elif side == "buy" and open_short:
            ok, px, why = _buy_fill(args, p)
            base["status"] = "COMPLETE" if ok else "OPEN"
            base["note"] = why
            doc["orders"].append(base)
            if ok:
                msgs.append(_close_trade(open_short, px, when, "bought back by your order", doc, a, cfg, now, today))
            else:
                msgs.append("PAPER: BUY %d %s (cover) not filled yet: %s." % (base["qty"], sym, why))
        elif side == "buy":
            if amo:
                ok, px = False, None
                why = ("an AMO: Kite sends it to NSE at %s IST on %s; the paper journal fills it from that session's "
                       "5-minute bars" % ("09:15" if args.get("order_type") == "SL" else "09:00", session))
                base["status"] = "AMO REQ RECEIVED"
                base["session"] = session
            else:
                ok, px, why = _entry_fill(args, p)
                base["status"] = "COMPLETE" if ok else ("TRIGGER PENDING" if "TRIGGER" in why else "OPEN")
            base["note"] = why
            doc["orders"].append(base)
            tid = "T%d" % (len(doc["trades"]) + 1)
            tr = {"id": tid, "symbol": sym, "product": rec.get("product") or "MIS", "qty": base["qty"],
                  "entry_order": pid, "tag": args.get("tag"), "state": "open" if ok else "pending",
                  "entry_limit": _f(args.get("price")), "entry_trigger": _f(args.get("trigger_price")),
                  "placed_at": ist_iso(now), "session": session}
            if plan_budget:
                tr["budget"] = plan_budget           # starts portfolio.json if this is the first fill
            doc["trades"].append(tr)
            base["trade"] = tid
            if ok:
                tr["entry_price"] = round(px, 2)
                tr["entry_at"] = ist_iso(now)
                msgs.extend(_new_account_note(a.portfolio, cfg, plan_budget))
                apply_fill(a.portfolio, cfg, sym, "buy", base["qty"], px, today, tr["product"], budget=plan_budget)
                log_fill(a.state, now, today, sym, "buy", base["qty"], px,
                         {"kind": "entry", "product": tr["product"], "paper": True, "broker": "paper",
                          "tag": args.get("tag"), "broker_order_id": pid})
                _arm(doc, tr, order, today)
                msgs.append("PAPER fill: BUY %d %s at %s (%s, %s; %s)." % (base["qty"], sym, rupees(px), why, src,
                                                                          when.strftime("%H:%M IST")))
                if tr.get("stop"):
                    msgs.append("Armed: stop %s%s, target %s%s." % (
                        rupees(tr["stop"]), (" (limit %s)" % rupees(tr["stop_limit"])) if tr.get("stop_limit") else "",
                        rupees(tr["target"]) if tr.get("target") else "none",
                        (", flat by %s IST" % tr["flat_by"]) if tr.get("flat_by") else
                        " on a GTT OCO (the shares reach the demat at T+1)"))
                msgs.append("Check it later with: ticket.py paper (it reads the 5-minute bars since the fill).")
            else:
                msgs.append("PAPER: BUY %d %s not filled yet: %s. ticket.py paper checks it again on the next bars."
                            % (base["qty"], sym, why))
        else:
            ok, px, why = _sell_fill(args, p)
            tr = next((t for t in doc["trades"] if t["symbol"] == sym and t["state"] == "open"), None)
            base["status"] = "COMPLETE" if ok else "OPEN"
            base["note"] = why
            doc["orders"].append(base)
            if ok and tr:
                msgs.append(_close_trade(tr, px, when, "sold by your order", doc, a, cfg, now, today))
            elif ok:
                apply_fill(a.portfolio, cfg, sym, "sell", base["qty"], px, today, rec.get("product"))
                log_fill(a.state, now, today, sym, "sell", base["qty"], px,
                         {"kind": "exit", "product": rec.get("product"), "paper": True, "broker": "paper"})
                msgs.append("PAPER fill: SELL %d %s at %s (%s)." % (base["qty"], sym, rupees(px), why))
            else:
                msgs.append("PAPER: SELL %d %s not filled yet: %s." % (base["qty"], sym, why))
    else:
        state = load_state(a.state)
        opened = [t for t in doc["trades"] if t["state"] in ("open", "pending")]
        if not opened:
            msgs.append("No open paper trades.")
        for tr in opened:
            sym = tr["symbol"]
            if a.price is not None:
                p = _f(a.price)
                bars = [(now, now, p, p, p, p)]
                src = "--price"
            else:
                try:
                    start = parse_time(tr.get("entry_at") or tr["placed_at"])
                    bars, src = _bars_after(sym, start, now)
                except Exception as e:
                    msgs.append("%s: no bars (%s); pass --price" % (sym, str(e).splitlines()[0][:120]))
                    continue
            if tr["state"] == "pending":
                session = tr.get("session") or tr["placed_at"][:10]
                if now.date().isoformat() < session:
                    msgs.append("%s: the paper AMO is queued for the %s session (nothing trades before then)."
                                % (sym, session))
                    continue
                bars = [b for b in bars if b[0].date().isoformat() == session]     # a DAY order: its own session
                filled = None
                shorting = tr.get("direction") == "short"
                for st, end, o, h, l, c in bars:
                    if shorting:
                        if tr.get("entry_trigger"):
                            if l <= tr["entry_trigger"] + 1e-9 and min(o, tr["entry_trigger"]) >= tr["entry_limit"] - 1e-9:
                                filled = (min(o, tr["entry_trigger"]), st)
                                break
                        elif h >= tr["entry_limit"] - 1e-9:
                            filled = (max(o, tr["entry_limit"]), st)
                            break
                        continue
                    if tr.get("entry_trigger"):
                        if h >= tr["entry_trigger"] - 1e-9 and max(o, tr["entry_trigger"]) <= tr["entry_limit"] + 1e-9:
                            filled = (max(o, tr["entry_trigger"]), st)
                            break
                    elif l <= tr["entry_limit"] + 1e-9:
                        filled = (min(o, tr["entry_limit"]), st)
                        break
                cutoff = market.ENTRY_END if tr["product"] == "MIS" else market.CLOSE
                if filled is None:
                    if now.date().isoformat() > session or now.time() >= cutoff:
                        tr["state"] = "cancelled"
                        for o in doc["orders"]:
                            if o.get("id") == tr["entry_order"]:
                                o["status"] = "CANCELLED"
                        msgs.append("%s: the paper entry did not fill by %s IST: cancelled (a DAY order)."
                                    % (sym, cutoff.strftime("%H:%M")))
                    else:
                        msgs.append("%s: the paper entry is still waiting (%s)." % (sym, src))
                    continue
                px, st = filled
                tr.update({"state": "open", "entry_price": round(px, 2), "entry_at": ist_iso(st)})
                for o in doc["orders"]:
                    if o.get("id") == tr["entry_order"]:
                        o["status"] = "COMPLETE"
                        o["note"] = "filled at %s (%s IST bar)" % (rupees(px), st.strftime("%H:%M"))
                msgs.extend(_new_account_note(a.portfolio, cfg, tr.get("budget")))
                eside = "sell" if shorting else "buy"
                apply_fill(a.portfolio, cfg, sym, eside, tr["qty"], px, st.date().isoformat(), tr["product"],
                           budget=tr.get("budget"), short=shorting)
                log_fill(a.state, st, st.date().isoformat(), sym, eside, tr["qty"], px,
                         {"kind": "entry", "product": tr["product"], "paper": True, "broker": "paper"})
                order = {"legs": [], "stop_loss_stop_price": None}
                for r in reversed(state.get("orders", [])):
                    if r.get("broker_order_id") == tr["entry_order"] and r.get("legs"):
                        order = {"legs": r["legs"], "take_profit_limit_price": r.get("target"),
                                 "flat_by": r.get("flat_by")}
                        break
                _arm(doc, tr, order, st.date().isoformat())
                msgs.append("%s: PAPER fill %s %d at %s (%s IST)." % (sym, "SHORT SALE, SELL" if shorting else "BUY",
                                                                     tr["qty"], rupees(px), st.strftime("%H:%M")))
                bars = [b for b in bars if b[0] > st]
            hit = _walk(tr, bars)
            fbt = hhmm(tr.get("flat_by")) if tr.get("flat_by") else None
            if not hit and fbt is not None and (now.time() >= fbt or now.date().isoformat() > tr["entry_at"][:10]):
                px = bars[-1][5] if bars else latest_price(sym, now, None, a.prices)[0]
                hit = ("flat-by %s" % tr["flat_by"], px, bars[-1][1] if bars else now)
            if hit:
                reason, px, when = hit
                msgs.append(_close_trade(tr, px, when, reason, doc, a, cfg, now, today))
            else:
                last = bars[-1] if bars else None
                if last:
                    msgs.append("%s: open, last %s at %s IST (%s). Stop %s, target %s%s." % (
                        sym, rupees(last[5]), last[1].strftime("%H:%M"), src,
                        rupees(tr["stop"]) if tr.get("stop") else "none",
                        rupees(tr["target"]) if tr.get("target") else "none",
                        (", flat by %s IST" % tr["flat_by"]) if tr.get("flat_by") else ""))
                else:
                    msgs.append("%s: open, no new bars yet." % sym)
    write_json(a.journal, doc)
    for m in msgs:
        print(m)
    print(PAPER_NOTE + " " + DISCLAIMER)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Order tickets and your yes (trader-broker, NSE). Never places orders.")
    sub = ap.add_subparsers(dest="cmd")

    def clock(p):
        p.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-11-19 09:36\"")
        p.add_argument("--today", help="YYYY-MM-DD (default: today in IST)")

    def common(p):
        p.add_argument("--orders", default="trader/orders.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--risk", default="trader/state/risk.json")
        p.add_argument("--state", default="trader/state/broker.json")
        clock(p)

    p = sub.add_parser("show", help="render the tickets")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve", help="record the user's explicit yes for one order")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the user's reply, word for word")
    p = sub.add_parser("decline", help="record a no")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply")
    p = sub.add_parser("result", help="LIVE: record what happened after the Allow once / Deny card")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--status", required=True, choices=["placed", "approval_required", "denied", "failed"])
    p.add_argument("--broker-id", help="Kite's order_id (or the GTT trigger_id)")
    p.add_argument("--approval-id", help="Kite's approval_id when it asked for a browser approval")
    p.add_argument("--note")
    p.add_argument("--filled-qty")
    p.add_argument("--filled-price")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p = sub.add_parser("paper", help="PAPER: fill an approved order (--index) or check the open paper trades")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--price", help="the last price to fill at (default: a delayed quote / the 5-minute bars)")
    p.add_argument("--prices", default="trader/prices.json")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--journal", default="trader/state/paper.json")
    p = sub.add_parser("fill", help="record a fill in trader/portfolio.json")
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument("--qty", required=True)
    p.add_argument("--price", required=True)
    p.add_argument("--product", type=str.upper, choices=["MIS", "CNC"])
    p.add_argument("--date", help="YYYY-MM-DD (default: today in IST)")
    p.add_argument("--now")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--state", default="trader/state/broker.json")
    for name, helptext in (("protect", "LIVE: the stop-loss leg (MIS) or GTT OCO (CNC) after the entry fills"),
                           ("target", "LIVE: modify the stop into a LIMIT sell at the target"),
                           ("flatten", "a sell ticket that closes a symbol's position by the flat-by")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--symbol", required=True)
        p.add_argument("--qty", help="shares you hold (default: trader/portfolio.json / the fill)")
        p.add_argument("--price", help="the last price (default: trader/prices.json if fresh, else a delayed quote)")
        p.add_argument("--prices", default="trader/prices.json")
        p.add_argument("--orders", default="trader/orders.json", help="where the ticket is written")
        p.add_argument("--portfolio", default="trader/portfolio.json")
        p.add_argument("--plan", default="trader/plan.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--state", default="trader/state/broker.json")
        if name in ("target", "flatten"):
            p.add_argument("--stop-order-id", required=(name == "target"),
                           help="Kite's order_id of the open stop order, to MODIFY it instead of a new sell")
        if name == "flatten":
            p.add_argument("--product", type=str.upper, choices=["MIS", "CNC"])
        clock(p)
    p = sub.add_parser("log", help="today's decisions")
    p.add_argument("--state", default="trader/state/broker.json")
    clock(p)
    p.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "result": cmd_result,
                "paper": cmd_paper, "fill": cmd_fill, "protect": cmd_protect, "target": cmd_target,
                "flatten": cmd_flatten, "log": cmd_log}[a.cmd](a)
    except TicketError as e:
        print("ticket.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
