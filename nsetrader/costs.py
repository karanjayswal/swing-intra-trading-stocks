"""Indian charges for one NSE cash-market trade, and risk-based position sizing (DESIGN.md §1, §4.8).

charges(buy_value, sell_value, product="MIS", broker=None) -> dict
  {"brokerage","stt","exchange","sebi","stamp","gst","dp","total"} in rupees for one scrip with one
  buy order (value buy_value) and one sell order (value sell_value); either may be 0 (that leg pays
  nothing). Rates and the formula come from nsetrader/data/charges.json (written by the research
  step; sources in docs/research/india-rules.md §1). The keys read from that file:
    broker                        default broker key into "brokers" (zerodha)
    gst_rate                      GST on services (0.18)
    sebi_fee_rate                 SEBI turnover fee on buy_value + sell_value (0.000001 = Rs 10/crore)
    rounding.{stt,stamp,brokerage,exchange,sebi,gst,dp}   "rupee" | "paise" | "paise_per_leg"
    products.<MIS|CNC>.stt.{buy,sell}            Securities Transaction Tax rate per leg
    products.<MIS|CNC>.exchange_txn.{buy,sell}   NSE transaction charge (IPFT included since 1-Mar-2026)
    products.<MIS|CNC>.stamp.{buy,sell}          stamp duty rate per leg (buyer pays)
    products.<MIS|CNC>.gst_on                    components GST is charged on (never STT or stamp)
    brokers.<b>.<MIS|CNC>.brokerage.{rate,min_per_order,max_per_order,flat_per_order}
    brokers.<b>.<MIS|CNC>.dp_per_scrip_sell      DP charge before GST, once on a sell (CNC)
  The formula (charges.json "_doc.formula", Zerodha's calculator):
    brokerage_leg(v) = 0 if v == 0 else flat_per_order if set else
                       min(max(v * rate, min_per_order), max_per_order or infinity), to paise per leg
    stt      = round_rupee(buy * stt.buy + sell * stt.sell)
    exchange = round_paise(buy * exchange_txn.buy + sell * exchange_txn.sell)
    sebi     = round_paise((buy + sell) * sebi_fee_rate)
    stamp    = round_rupee(buy * stamp.buy + sell * stamp.sell)
    dp       = dp_per_scrip_sell if sell > 0 else 0
    gst      = round_paise(gst_rate * sum of the (rounded) components named in gst_on)
    total    = brokerage + stt + exchange + sebi + stamp + gst + dp
  Decimal arithmetic, ROUND_HALF_UP; leg values are first rounded to paise. The file is re-read when
  its mtime changes. If it is missing or unreadable, the built-in DEFAULTS below (the same Zerodha /
  NSE rates as of 2026-11-24) are used and charges_info()["source"] says so; a file that has only
  some keys overrides the defaults key by key.

size_position(capital, entry, stop, target, product, *, risk_amount=None, risk_pct=None,
              broker=None) -> dict
  The stop comes from the chart and is never moved here; only the quantity changes.
    budget = risk_amount if given (rupees win when both are given), else capital * (risk_pct or 1) / 100
    qty    = the largest whole number with
             qty * entry + charges(qty * entry, 0).total <= capital    (cash_needed: the shares AND the
                                                                         buy-side charges fit the capital)
             AND qty * (entry - stop) + charges(qty * entry, qty * stop).total <= budget
  The loss at the stop never falls as qty grows, so the risk limit is found by bisection between 0
  and floor(budget / (entry - stop)) (the same answer as stepping down one share at a time), then
  checked again share by share. The capital limit starts at floor(capital / entry) and steps down
  while the buy-side charges push the cash needed over the capital (limited_by stays "capital").
  To size on the prices the pack's orders really use, pass the order_prices() worst case as entry
  and stop (the picker and trader-budget both do): the buy LIMIT and the stop's limit.

order_prices(entry, stop, entry_type="market", *, entry_buffer_pct=0.1, stop_limit_gap_pct=0.25) -> dict
  The limit prices of the pack's orders (DESIGN §8, trader-budget), so a size worked out here holds at
  the prices actually sent: {"entry","buy_limit","stop","stop_limit","entry_buffer_pct",
  "stop_limit_gap_pct","entry_type"}.
    market / stop entries: buy_limit = tick_up(tick_up(entry) x (1 + entry_buffer_pct/100)), at least
                           one tick above the entry (a marketable LIMIT, or the limit of an SL buy whose
                           trigger is the entry)
    limit entries:         buy_limit = tick_up(entry)
    stop_limit = tick_down(tick_down(stop) x (1 - stop_limit_gap_pct/100)), at least one tick below
                 the stop (the limit of the SL sell / GTT stop leg whose trigger is the stop)
  Ticks follow market.round_to_tick (and an enclosing market.tick_reference).
  -> {"qty","value","capital_used_pct","limited_by": "risk"|"capital","risk_budget",
      "risk_budget_source": "amount"|"pct","max_loss","max_loss_net","budget_used_pct",
      "profit_at_target","profit_at_target_net","return_on_capital_pct",
      "charges": {"at_target": charges(...), "at_stop": charges(...)}, "product", "skip_reason",
      plus "broker", "risk_per_share", "risk_pct_of_capital", "qty_by_risk", "qty_by_capital",
      "cash_needed" (value + buy-leg charges), "reward_risk_net", "limit_note" (plain words: which
      limit decided and by how much), "warnings": [...], "assumptions": [...]}
  qty == 0 keeps the same keys with zeros and "skip_reason": "one share risks ₹X, more than your ₹Y
  budget" (X includes both legs' charges) or "one share costs ₹X, more than your ₹Y capital" (or
  "one share costs ₹X plus ₹C of charges, more than your ₹Y capital" when only the charges tip it over).
  A budget above 10% of capital is allowed and warned about. max_loss is the gross loss at the stop,
  max_loss_net adds the charges of the round trip at the stop; profit_at_target(_net) likewise.
  capital_used_pct and budget_used_pct have 1 decimal, return_on_capital_pct
  (= profit_at_target_net / capital) 2 decimals, money 2 decimals.

Intraday short sales (side="short", added 2026-12-01; docs/design/shorts-zones.md). NSE cash shares can be
sold short only intraday (MIS), squared off the same day, so every short function refuses CNC. A short's
SELL leg is the entry and its BUY leg the exit, so its charges are simply charges(buy_value=the buy-back,
sell_value=the sale, "MIS"): STT (intraday, 0.025%) falls on the sell leg, stamp duty (0.003%) on the
buy leg, brokerage / exchange / SEBI / GST as for a long. short_charges(sell_value, buy_value) says it in
the trade's order.
  size_position(..., side="short"): entry = the SELL limit (the lowest price the sale may fill at, its
    worst case), stop = the stop's BUY limit (the highest price the cover may pay); stop > entry > target.
      qty * entry + charges(0, qty * entry).total <= capital   (no leverage: the whole sale value is backed
                                                                 by the capital, though brokers ask less margin)
      qty * (stop - entry) + charges(qty * stop, qty * entry).total <= budget
    profit_at_target = qty * (entry - target); "side" is "short" (every result carries "side").
  order_prices(entry, stop, entry_type, side="short"): the mirror of the long rounding, conservative for
    the short: the entry (a sell-stop trigger, or the reference price) rounds DOWN, the sell LIMIT
    ("do not sell below this") = tick_down(tick_down(entry) x (1 - entry_buffer_pct/100)), at least one tick
    below (a limit entry: the limit itself, rounded UP); the stop rounds UP and its BUY limit =
    tick_up(tick_up(stop) x (1 + stop_limit_gap_pct/100)), at least one tick above. Keys: "entry",
    "sell_limit", "entry_limit" (= sell_limit), "stop", "stop_limit", "side", ... ("buy_limit" is absent).
    The long result also carries "entry_limit" (= buy_limit) and "side": "long".
  A short's target (the picker's) rounds UP, closer to the entry.
"""

import copy
import json
import math
import os
import threading
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP

from nsetrader import DATA_DIR, market

__all__ = ["charges", "short_charges", "size_position", "order_prices", "breakeven_pct", "load_charges", "reload_charges",
           "charges_info", "brokers", "DEFAULTS", "CHARGES_FILE", "PRODUCTS", "BUDGET_WARN_PCT",
           "ENTRY_BUFFER_PCT", "STOP_LIMIT_GAP_PCT", "SIDES"]

CHARGES_FILE = os.path.join(DATA_DIR, "charges.json")
PRODUCTS = ("MIS", "CNC")
BUDGET_WARN_PCT = 10.0
DEFAULT_RISK_PCT = 1.0
ENTRY_BUFFER_PCT = 0.1        # trader-budget's entry_buffer_pct: buy LIMIT this far above the entry
STOP_LIMIT_GAP_PCT = 0.25     # trader-budget's stop_limit_gap_pct: the stop's limit this far below it
SIDES = ("long", "short")

# Built-in fallback, identical to charges.json as of 2026-11-24 (Zerodha, NSE). The file wins key by key.
DEFAULTS = {
    "as_of": "2026-11-24",
    "exchange": "NSE",
    "currency": "INR",
    "broker": "zerodha",
    "gst_rate": 0.18,
    "sebi_fee_rate": 0.000001,
    "rounding": {"mode": "half_up", "stt": "rupee", "stamp": "rupee", "brokerage": "paise_per_leg",
                 "exchange": "paise", "sebi": "paise", "gst": "paise", "dp": "paise"},
    "products": {
        "MIS": {"stt": {"buy": 0.0, "sell": 0.00025},
                "exchange_txn": {"buy": 0.0000307, "sell": 0.0000307},
                "stamp": {"buy": 0.00003, "sell": 0.0},
                "gst_on": ["brokerage", "exchange", "sebi"]},
        "CNC": {"stt": {"buy": 0.001, "sell": 0.001},
                "exchange_txn": {"buy": 0.0000307, "sell": 0.0000307},
                "stamp": {"buy": 0.00015, "sell": 0.0},
                "gst_on": ["brokerage", "exchange", "sebi", "dp"]},
    },
    "brokers": {
        "zerodha": {
            "MIS": {"brokerage": {"rate": 0.0003, "min_per_order": 0.0, "max_per_order": 20.0, "flat_per_order": None},
                    "dp_per_scrip_sell": 0.0},
            "CNC": {"brokerage": {"rate": 0.0, "min_per_order": 0.0, "max_per_order": 0.0, "flat_per_order": None},
                    "dp_per_scrip_sell": 13.0},
        },
    },
}

_PAISE = Decimal("0.01")
_RUPEE = Decimal("1")
_ZERO = Decimal("0")
_KEYS = ("brokerage", "stt", "exchange", "sebi", "stamp", "gst", "dp", "total")

_LOCK = threading.Lock()
_STATE = {"path": CHARGES_FILE, "mtime": None, "table": None, "source": None, "error": None}


# ------------------------------------------------------------------ the rate table

def _merge(base, over):
    """Deep merge: dicts merge key by key, everything else in `over` replaces `base`."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_charges(path=None):
    """The rate table: DEFAULTS overridden key by key by the JSON file at `path` (default
    nsetrader/data/charges.json). Returns (table, source, error)."""
    path = path or _STATE["path"]
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return copy.deepcopy(DEFAULTS), "built-in defaults (no %s)" % os.path.basename(path), "missing"
    except (OSError, ValueError) as e:
        return copy.deepcopy(DEFAULTS), "built-in defaults (%s unreadable)" % os.path.basename(path), str(e)
    doc = {k: v for k, v in doc.items() if not k.startswith("_")}
    return _merge(DEFAULTS, doc), path, None


def reload_charges(path=None):
    """Force a re-read (optionally from another file, for tests); returns the table."""
    with _LOCK:
        if path is not None:
            _STATE["path"] = path
        _STATE["table"] = None
        _STATE["mtime"] = None
    return _table()


def _table():
    with _LOCK:
        try:
            mtime = os.path.getmtime(_STATE["path"])
        except OSError:
            mtime = None
        if _STATE["table"] is None or mtime != _STATE["mtime"]:
            table, source, err = load_charges(_STATE["path"])
            _STATE.update(table=table, source=source, error=err, mtime=mtime)
        return _STATE["table"]


def charges_info():
    """{"source","as_of","broker","error"} of the table in use."""
    t = _table()
    return {"source": _STATE["source"], "as_of": t.get("as_of"), "broker": t.get("broker"),
            "error": _STATE["error"]}


def brokers():
    """Broker keys the table knows."""
    return sorted((_table().get("brokers") or {}).keys())


def _product(product):
    p = str(product or "").strip().upper()
    if p not in PRODUCTS:
        raise ValueError("product must be MIS (intraday) or CNC (delivery), not %r" % (product,))
    return p


# ------------------------------------------------------------------ charges

def _dec(x):
    return Decimal(str(x if x is not None else 0))


def _money(v):
    """A leg value in rupees as Decimal paise (float noise from qty x price removed)."""
    d = Decimal(str(float(v)))
    if d < 0:
        raise ValueError("trade values must not be negative")
    return d.quantize(_PAISE, rounding=ROUND_HALF_UP)


def _round(x, how):
    return x.quantize(_RUPEE if how == "rupee" else _PAISE, rounding=ROUND_HALF_UP)


def _brokerage_leg(v, spec):
    if v <= 0:
        return _ZERO
    flat = spec.get("flat_per_order")
    if flat is not None:
        return _round(_dec(flat), "paise")
    rate = spec.get("rate")
    if rate is None:
        return _ZERO
    amt = v * _dec(rate)
    lo = spec.get("min_per_order")
    if lo:
        amt = max(amt, _dec(lo))
    hi = spec.get("max_per_order")
    if hi is not None:
        amt = min(amt, _dec(hi))
    return _round(amt, "paise")


def _charges_dec(buy, sell, prod, broker):
    t = _table()
    lev = t["products"][prod]
    bname = broker or t.get("broker") or "zerodha"
    try:
        bspec = t["brokers"][bname][prod]
    except KeyError:
        raise ValueError("unknown broker %r; known: %s" % (bname, ", ".join(brokers())))
    rnd = t.get("rounding") or {}
    brokerage = _brokerage_leg(buy, bspec.get("brokerage") or {}) + _brokerage_leg(sell, bspec.get("brokerage") or {})
    stt = _round(buy * _dec(lev["stt"]["buy"]) + sell * _dec(lev["stt"]["sell"]), rnd.get("stt", "rupee"))
    exchange = _round(buy * _dec(lev["exchange_txn"]["buy"]) + sell * _dec(lev["exchange_txn"]["sell"]),
                      rnd.get("exchange", "paise"))
    sebi = _round((buy + sell) * _dec(t["sebi_fee_rate"]), rnd.get("sebi", "paise"))
    stamp = _round(buy * _dec(lev["stamp"]["buy"]) + sell * _dec(lev["stamp"].get("sell", 0)),
                   rnd.get("stamp", "rupee"))
    dp = _round(_dec(bspec.get("dp_per_scrip_sell", 0)), rnd.get("dp", "paise")) if sell > 0 else _ZERO
    parts = {"brokerage": brokerage, "stt": stt, "exchange": exchange, "sebi": sebi, "stamp": stamp, "dp": dp}
    gst_base = sum((parts[k] for k in lev.get("gst_on") or [] if k in parts), _ZERO)
    gst = _round(_dec(t["gst_rate"]) * gst_base, rnd.get("gst", "paise"))
    parts["gst"] = gst
    parts["total"] = brokerage + stt + exchange + sebi + stamp + gst + dp
    return parts


def charges(buy_value, sell_value, product="MIS", broker=None):
    """Charges in rupees for one buy leg and one sell leg; see the module docstring."""
    parts = _charges_dec(_money(buy_value), _money(sell_value), _product(product), broker)
    return {k: float(parts[k]) for k in _KEYS}


def _side(side):
    s = str(side or "long").strip().lower()
    if s not in SIDES:
        raise ValueError("side must be long or short, not %r" % (side,))
    return s


def _short_product(product):
    p = _product(product)
    if p != "MIS":
        raise ValueError("a short sale is intraday only (MIS): NSE cash shares cannot be shorted for delivery "
                         "(CNC), so a swing short is never planned here")
    return p


def short_charges(sell_value, buy_value, product="MIS", broker=None):
    """Charges of an intraday short: the SELL leg first (sell_value, the entry), then the BUY leg that covers it
    (buy_value, the exit). The same formula as charges(): STT on the sell leg, stamp duty on the buy leg."""
    return charges(buy_value, sell_value, _short_product(product), broker)


# ------------------------------------------------------------------ position sizing

def _r2(x):
    return float(Decimal(str(x)).quantize(_PAISE, rounding=ROUND_HALF_UP))


def _pct(num, den, places=1):
    if not den:
        return 0.0
    q = Decimal(1).scaleb(-places)
    return float((Decimal(str(num)) / Decimal(str(den)) * 100).quantize(q, rounding=ROUND_HALF_UP))


def _inr0(x):
    return market.format_inr(x, 0)


def _int_in(n):
    return market.format_indian(n, 0)


def size_position(capital, entry, stop, target, product, *, risk_amount=None, risk_pct=None, broker=None,
                  side="long"):
    """Whole-share quantity for a long trade (or, side="short", an intraday short sale) within the capital and
    the risk budget (charges included); see the module docstring."""
    side = _side(side)
    if side == "short":
        return _size_short(capital, entry, stop, target, product, risk_amount=risk_amount, risk_pct=risk_pct,
                           broker=broker)
    prod = _product(product)
    cap = Decimal(str(float(capital)))
    e = Decimal(str(float(entry)))
    s = Decimal(str(float(stop)))
    tgt = None if target is None else Decimal(str(float(target)))
    if cap <= 0:
        raise ValueError("capital must be more than zero")
    if e <= 0 or s <= 0:
        raise ValueError("entry and stop must be positive prices")
    if s >= e:
        raise ValueError("the stop (%s) must be below the entry (%s) for a long trade" % (s, e))
    if tgt is not None and tgt <= e:
        raise ValueError("the target (%s) must be above the entry (%s)" % (tgt, e))
    if risk_amount is not None:
        budget = Decimal(str(float(risk_amount)))
        if budget <= 0:
            raise ValueError("the risk amount must be more than zero")
        source = "amount"
    else:
        pct = DEFAULT_RISK_PCT if risk_pct is None else float(risk_pct)
        if not 0 < pct <= 100:
            raise ValueError("the risk % must be more than 0 and at most 100")
        budget = cap * Decimal(str(pct)) / 100
        source = "pct"
    budget = budget.quantize(_PAISE, rounding=ROUND_HALF_UP)
    rps = e - s

    def loss(q):
        if q <= 0:
            return _ZERO
        return q * rps + _charges_dec(_money(q * e), _money(q * s), prod, broker)["total"]

    # the risk limit: the largest q with loss(q) <= budget (loss never falls as q grows)
    hi = int((budget / rps).to_integral_value(rounding=ROUND_FLOOR))
    lo = 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if loss(mid) <= budget:
            lo = mid
        else:
            hi = mid - 1
    q_risk = lo
    while q_risk > 0 and loss(q_risk) > budget:       # belt and braces: step down share by share
        q_risk -= 1
    q_cap = int((cap / e).to_integral_value(rounding=ROUND_FLOOR))

    def cash(q):
        return q * e + _charges_dec(_money(q * e), _ZERO, prod, broker)["total"] if q > 0 else _ZERO
    while q_cap > 0 and cash(q_cap) > cap:              # the buy-side charges must fit the capital too
        q_cap -= 1
    qty = min(q_risk, q_cap)
    limited_by = "capital" if q_cap < q_risk else "risk"

    warnings = []
    risk_pct_cap = _pct(budget, cap, 2)
    if budget > cap * Decimal(str(BUDGET_WARN_PCT)) / 100:
        warnings.append("Your risk budget of %s is %s%% of your %s capital. That is allowed, but it is a lot "
                        "to lose on one trade; many traders risk 1-2%% per trade."
                        % (_inr0(budget), _fmt_pct(risk_pct_cap), _inr0(cap)))
    one_loss = loss(1)
    skip = None
    if q_risk == 0:
        skip = "one share risks %s, more than your %s budget" % (market.format_inr(one_loss), _inr0(budget))
        limited_by = "risk"
    elif q_cap == 0:
        if e > cap:
            skip = "one share costs %s, more than your %s capital" % (market.format_inr(e), _inr0(cap))
        else:
            skip = "one share costs %s plus %s of charges, more than your %s capital" % (
                market.format_inr(e), market.format_inr(cash(1) - e), _inr0(cap))
        limited_by = "capital"

    value = qty * e
    at_stop = _charges_dec(_money(value), _money(qty * s), prod, broker) if qty else _zero_charges()
    at_target = (_charges_dec(_money(value), _money(qty * tgt), prod, broker) if qty and tgt is not None
                 else _zero_charges())
    buy_only = _charges_dec(_money(value), _ZERO, prod, broker) if qty else _zero_charges()
    max_loss = qty * rps
    max_loss_net = max_loss + at_stop["total"]
    profit = qty * (tgt - e) if tgt is not None else None
    profit_net = profit - at_target["total"] if profit is not None else None
    cash_needed = value + buy_only["total"]          # never above the capital (the capital limit above)

    out = {
        "qty": qty,
        "value": _r2(value),
        "capital_used_pct": _pct(value, cap, 1),
        "limited_by": limited_by,
        "risk_budget": _r2(budget),
        "risk_budget_source": source,
        "max_loss": _r2(max_loss),
        "max_loss_net": _r2(max_loss_net),
        "budget_used_pct": _pct(max_loss_net, budget, 1),
        "profit_at_target": _r2(profit) if profit is not None else None,
        "profit_at_target_net": _r2(profit_net) if profit_net is not None else None,
        "return_on_capital_pct": _pct(profit_net, cap, 2) if profit_net is not None else None,
        "charges": {"at_target": {k: float(at_target[k]) for k in _KEYS},
                    "at_stop": {k: float(at_stop[k]) for k in _KEYS}},
        "product": prod,
        "skip_reason": skip,
        "broker": broker or _table().get("broker"),
        "risk_per_share": _r2(rps),
        "risk_pct_of_capital": risk_pct_cap,
        "qty_by_risk": q_risk,
        "qty_by_capital": q_cap,
        "cash_needed": _r2(cash_needed),
        "reward_risk_net": (round(float(profit_net / max_loss_net), 2)
                            if qty and profit_net is not None and max_loss_net > 0 else None),
        "limit_note": None,
        "warnings": warnings,
        "side": "long",
        "assumptions": ["The loss at the stop assumes the stop-loss order fills at its price; a gap through "
                        "the stop can lose more.",
                        "Charges are %s %s rates for NSE as of %s." % (
                            (broker or _table().get("broker") or "zerodha").title(),
                            "intraday (MIS)" if prod == "MIS" else "delivery (CNC)", _table().get("as_of"))],
    }
    out["limit_note"] = skip or _limit_note(out, cap, budget)
    return out


def _size_short(capital, entry, stop, target, product, *, risk_amount=None, risk_pct=None, broker=None):
    """size_position for an intraday short sale (module docstring): entry = the sell limit, stop = the stop's
    buy limit; the sell leg is the entry, the buy leg the exit."""
    prod = _short_product(product)
    cap = Decimal(str(float(capital)))
    e = Decimal(str(float(entry)))
    s = Decimal(str(float(stop)))
    tgt = None if target is None else Decimal(str(float(target)))
    if cap <= 0:
        raise ValueError("capital must be more than zero")
    if e <= 0 or s <= 0:
        raise ValueError("entry and stop must be positive prices")
    if s <= e:
        raise ValueError("the stop (%s) must be above the entry (%s) for a short sale" % (s, e))
    if tgt is not None and (tgt >= e or tgt <= 0):
        raise ValueError("the target (%s) must be below the entry (%s) for a short sale" % (tgt, e))
    if risk_amount is not None:
        budget = Decimal(str(float(risk_amount)))
        if budget <= 0:
            raise ValueError("the risk amount must be more than zero")
        source = "amount"
    else:
        pct = DEFAULT_RISK_PCT if risk_pct is None else float(risk_pct)
        if not 0 < pct <= 100:
            raise ValueError("the risk % must be more than 0 and at most 100")
        budget = cap * Decimal(str(pct)) / 100
        source = "pct"
    budget = budget.quantize(_PAISE, rounding=ROUND_HALF_UP)
    rps = s - e

    def loss(q):
        if q <= 0:
            return _ZERO
        return q * rps + _charges_dec(_money(q * s), _money(q * e), prod, broker)["total"]

    hi = int((budget / rps).to_integral_value(rounding=ROUND_FLOOR))
    lo = 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if loss(mid) <= budget:
            lo = mid
        else:
            hi = mid - 1
    q_risk = lo
    while q_risk > 0 and loss(q_risk) > budget:
        q_risk -= 1
    q_cap = int((cap / e).to_integral_value(rounding=ROUND_FLOOR))

    def cash(q):
        # no leverage: the whole sale value stays backed by the capital, plus the sell leg's charges
        return q * e + _charges_dec(_ZERO, _money(q * e), prod, broker)["total"] if q > 0 else _ZERO
    while q_cap > 0 and cash(q_cap) > cap:
        q_cap -= 1
    qty = min(q_risk, q_cap)
    limited_by = "capital" if q_cap < q_risk else "risk"
    warnings = []
    risk_pct_cap = _pct(budget, cap, 2)
    if budget > cap * Decimal(str(BUDGET_WARN_PCT)) / 100:
        warnings.append("Your risk budget of %s is %s%% of your %s capital. That is allowed, but it is a lot "
                        "to lose on one trade; many traders risk 1-2%% per trade."
                        % (_inr0(budget), _fmt_pct(risk_pct_cap), _inr0(cap)))
    one_loss = loss(1)
    skip = None
    if q_risk == 0:
        skip = "one share risks %s, more than your %s budget" % (market.format_inr(one_loss), _inr0(budget))
        limited_by = "risk"
    elif q_cap == 0:
        if e > cap:
            skip = "one share sold short is worth %s, more than your %s capital (no leverage)" % (
                market.format_inr(e), _inr0(cap))
        else:
            skip = "one share sold short is worth %s plus %s of charges, more than your %s capital" % (
                market.format_inr(e), market.format_inr(cash(1) - e), _inr0(cap))
        limited_by = "capital"
    value = qty * e
    at_stop = _charges_dec(_money(qty * s), _money(value), prod, broker) if qty else _zero_charges()
    at_target = (_charges_dec(_money(qty * tgt), _money(value), prod, broker) if qty and tgt is not None
                 else _zero_charges())
    sell_only = _charges_dec(_ZERO, _money(value), prod, broker) if qty else _zero_charges()
    max_loss = qty * rps
    max_loss_net = max_loss + at_stop["total"]
    profit = qty * (e - tgt) if tgt is not None else None
    profit_net = profit - at_target["total"] if profit is not None else None
    cash_needed = value + sell_only["total"]
    out = {
        "qty": qty,
        "value": _r2(value),
        "capital_used_pct": _pct(value, cap, 1),
        "limited_by": limited_by,
        "risk_budget": _r2(budget),
        "risk_budget_source": source,
        "max_loss": _r2(max_loss),
        "max_loss_net": _r2(max_loss_net),
        "budget_used_pct": _pct(max_loss_net, budget, 1),
        "profit_at_target": _r2(profit) if profit is not None else None,
        "profit_at_target_net": _r2(profit_net) if profit_net is not None else None,
        "return_on_capital_pct": _pct(profit_net, cap, 2) if profit_net is not None else None,
        "charges": {"at_target": {k: float(at_target[k]) for k in _KEYS},
                    "at_stop": {k: float(at_stop[k]) for k in _KEYS}},
        "product": prod,
        "skip_reason": skip,
        "broker": broker or _table().get("broker"),
        "risk_per_share": _r2(rps),
        "risk_pct_of_capital": risk_pct_cap,
        "qty_by_risk": q_risk,
        "qty_by_capital": q_cap,
        "cash_needed": _r2(cash_needed),
        "reward_risk_net": (round(float(profit_net / max_loss_net), 2)
                            if qty and profit_net is not None and max_loss_net > 0 else None),
        "limit_note": None,
        "warnings": warnings,
        "side": "short",
        "assumptions": ["The loss at the stop assumes the stop-loss BUY order fills at its limit; a gap up through "
                        "the stop can lose more.",
                        "A short sale is intraday only (MIS): it must be bought back the same day. The capital "
                        "backs the whole sale value (no leverage), although brokers ask for less margin.",
                        "Charges are %s intraday (MIS) rates for NSE as of %s: STT on the sell leg, stamp duty on "
                        "the buy leg." % ((broker or _table().get("broker") or "zerodha").title(),
                                          _table().get("as_of"))],
    }
    out["limit_note"] = skip or _limit_note(out, cap, budget, short=True)
    return out


def order_prices(entry, stop, entry_type="market", *, entry_buffer_pct=ENTRY_BUFFER_PCT,
                 stop_limit_gap_pct=STOP_LIMIT_GAP_PCT, side="long"):
    """The buy LIMIT and the stop's limit the pack's orders use for this entry and stop (module
    docstring; the same rounding as trader-budget). side="short": the sell LIMIT and the stop's BUY limit,
    rounded the conservative way for a short."""
    entry = float(entry)
    stop = float(stop)
    if entry <= 0 or stop <= 0:
        raise ValueError("entry and stop must be positive prices")
    et = str(entry_type or "market").lower()
    if _side(side) == "short":
        e = market.round_to_tick(entry, "up" if et == "limit" else "down")
        if et == "limit":
            sell_limit = e
        else:
            sell_limit = market.round_to_tick(e * (1.0 - float(entry_buffer_pct) / 100.0), "down")
            if sell_limit >= e:
                sell_limit = market.round_to_tick(max(e - market.tick_size(max(e - 1e-6, 0.0)), 0.0), "down")
        st = market.round_to_tick(stop, "up")
        stop_limit = market.round_to_tick(st * (1.0 + float(stop_limit_gap_pct) / 100.0), "up")
        if stop_limit <= st:
            stop_limit = market.round_to_tick(st + market.tick_size(st), "up")
        return {"entry": e, "sell_limit": sell_limit, "entry_limit": sell_limit, "stop": st,
                "stop_limit": stop_limit, "entry_buffer_pct": float(entry_buffer_pct),
                "stop_limit_gap_pct": float(stop_limit_gap_pct), "entry_type": et, "side": "short"}
    e = market.round_to_tick(entry, "up")
    if et == "limit":
        buy_limit = e
    else:
        buy_limit = market.round_to_tick(e * (1.0 + float(entry_buffer_pct) / 100.0), "up")
        if buy_limit <= e:
            buy_limit = market.round_to_tick(e + market.tick_size(e), "up")
    st = market.round_to_tick(stop, "down")
    stop_limit = market.round_to_tick(st * (1.0 - float(stop_limit_gap_pct) / 100.0), "down")
    if stop_limit >= st:
        stop_limit = market.round_to_tick(max(st - market.tick_size(st), 0.0), "down")
    return {"entry": e, "buy_limit": buy_limit, "entry_limit": buy_limit, "stop": st, "stop_limit": stop_limit,
            "entry_buffer_pct": float(entry_buffer_pct), "stop_limit_gap_pct": float(stop_limit_gap_pct),
            "entry_type": et, "side": "long"}


def breakeven_pct(value, product, broker=None):
    """The smallest price move in % (to 0.01) that leaves a profit after the round-trip charges on a
    buy worth `value` rupees (charges are lowest, in %, on the largest trade)."""
    value = float(value)
    if value <= 0:
        raise ValueError("value must be positive")
    prod = _product(product)

    def net(pct):
        return value * pct / 100.0 - float(_charges_dec(_money(value), _money(value * (1 + pct / 100.0)), prod,
                                                       broker)["total"])
    lo, hi = 0.0, 0.01
    while net(hi) <= 0 and hi < 100:
        lo, hi = hi, hi * 2
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if net(mid) > 0:
            hi = mid
        else:
            lo = mid
    return math.ceil(hi * 100 - 1e-9) / 100.0


def _fmt_pct(x):
    s = ("%.1f" % x)
    return s[:-2] if s.endswith(".0") else s


def _zero_charges():
    return {k: _ZERO for k in _KEYS}


def _limit_note(p, cap, budget, short=False):
    qty = p["qty"]
    word = "share" if qty == 1 else "shares"
    if short:
        loss_txt = ("At the stop they lose about %s including charges, %s%% of your %s risk budget"
                    % (_inr0(p["max_loss_net"]), _fmt_pct(p["budget_used_pct"]), _inr0(budget)))
        if p["limited_by"] == "capital":
            return ("Capital decided the size: %s %s sold short are worth %s of your %s (%s%%; no leverage). %s; "
                    "the budget alone would allow %s shares." % (_int_in(qty), word, market.format_inr(p["value"]),
                                                                _inr0(cap), _fmt_pct(p["capital_used_pct"]),
                                                                loss_txt, _int_in(p["qty_by_risk"])))
        return ("Your risk budget decided the size: %s %s sold short lose about %s at the stop including charges, "
                "%s%% of your %s budget. The sale is worth %s of your %s capital (capital alone would allow %s "
                "shares)." % (_int_in(qty), word, _inr0(p["max_loss_net"]), _fmt_pct(p["budget_used_pct"]),
                              _inr0(budget), market.format_inr(p["value"]), _inr0(cap), _int_in(p["qty_by_capital"])))
    loss_txt = ("At the stop they lose about %s including charges, %s%% of your %s risk budget"
                % (_inr0(p["max_loss_net"]), _fmt_pct(p["budget_used_pct"]), _inr0(budget)))
    if p["limited_by"] == "capital":
        more = p["qty_by_risk"] - qty
        return ("Capital decided the size: %s %s cost %s of your %s (%s%%). %s; the budget alone would "
                "allow %s shares (%s more)." % (_int_in(qty), word, market.format_inr(p["value"]), _inr0(cap),
                                                 _fmt_pct(p["capital_used_pct"]), loss_txt, _int_in(p["qty_by_risk"]),
                                                 _int_in(more)))
    free = cap - Decimal(str(p["value"]))
    return ("Your risk budget decided the size: %s %s lose about %s at the stop including charges, %s%% of "
            "your %s budget. They cost %s, so %s of your %s capital stays free (capital alone would allow %s "
            "shares)." % (_int_in(qty), word, _inr0(p["max_loss_net"]), _fmt_pct(p["budget_used_pct"]),
                          _inr0(budget), market.format_inr(p["value"]), _inr0(free), _inr0(cap),
                          _int_in(p["qty_by_capital"])))
