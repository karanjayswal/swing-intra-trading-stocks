#!/usr/bin/env python3
"""Price alerts and the NSE clock for trader-alerts (India). Standard library + nsetrader.

    python3 alerts.py clock                          # is NSE open? next open, flat-by countdown
    python3 alerts.py quote TCS.NS --write           # quotes -> trader/prices.json (rupees)
    python3 alerts.py quote --holdings --write       # every symbol in your portfolio and plan
    python3 alerts.py add --from-plan                # stop, target and flat-by (15:15; 15:05 before 7-Dec-2026);
                                                     # a swing plan: stop and target to hold_until + its time exit;
                                                     # an intraday short plan: the stop rings at or ABOVE, the
                                                     # target at or BELOW, and the texts say "cover"
    python3 alerts.py add --symbol TCS.NS --stop 2356
    python3 alerts.py add --symbol TCS.NS --target 2483.20
    python3 alerts.py add --at 15:15 --label "flat by close" --symbol TCS.NS
    python3 alerts.py add --symbol 'M&M.NS' --pct 2
    python3 alerts.py add --opening-bell             # rings once at the 09:15 open
    python3 alerts.py check                          # rings what hit, once; exit 1 if nothing rang
    python3 alerts.py check --now "2026-11-20 15:15" --offline tests/fixtures/skills/trader-alerts
    python3 alerts.py list
    python3 alerts.py reset 'tcs-plan-stop'          # ids are shell-safe (M&M.NS -> mm-plan-stop); quote them anyway

Rule types:
  above / target  the price is at or above "price" (rupees)
  below / stop    the price is at or below "price"
                  A stop or target with "side": "short" (written by --from-plan from an
                  intraday short plan) is mirrored: the stop rings at or ABOVE its
                  price, the target at or BELOW, and the ring says to cover (buy back)
  pct_move        the price moved "pct" percent or more from the previous close
                  (or from "ref" if you give one); "direction": "up" or "down".
                  Only a quote from today's session counts, so a holiday or the
                  minutes before the first bar never replay yesterday's move
  opening_bell    NSE opened today (09:15 IST; rings once per trading day)
  time            the IST clock passed "at" (HH:MM) on an NSE trading day
                  (rings once per trading day). "before_close" is accepted for
                  rules written by the US version; NSE has no early closes, so it
                  changes nothing.

A rule with "date" is only watched on that IST date (rules from an intraday plan
are for the plan's day only), and only a quote from that session can ring it. A rule
with "date" and "until" is watched on every IST date from one to the other (a swing
plan's stop and target: its first session to hold_until), and only a quote from a
session in that range can ring it. Rules from a plan carry "product" (MIS or CNC),
so a ring says what to do: an MIS target is a modify of the stop you send now
(trader-broker ticket.py target), a CNC stop or target is the GTT OCO at the broker.
A plan with "direction": "short" (or "side": "sell", trader-pick's intraday MIS
short, docs/design/shorts-zones.md) gives rules with "side": "short": its stop
sits above the entry and its target below; the flat-by alert is the same
market.flat_by(session) time, worded "cover". A swing short plan is refused: NSE
cash shares can be sold short only intraday. While NSE
is open, no price rule rings on a quote from an earlier session (before the
first 5-minute bar finishes, the delayed quote is still yesterday's close). An above / below alert rings ONCE and then stays quiet
until you reset it, unless the rule has "rearm": true (it re-arms when the
price crosses back). A pct_move alert rings at most once per day.

The clock, calendar and symbols come from nsetrader (PROJECT_ROOT/nsetrader):
  - IST (UTC+05:30, no daylight saving). --now "YYYY-MM-DD HH:MM" is IST; a
    time ending in Z or carrying an offset is converted. Without --now the
    clock is nsetrader.market.now_ist(), which honours $NSETRADER_NOW.
  - NSE cash market: 09:15 to 15:30, opening range 09:15-09:30, new entries
    09:30-14:30, every day trade flat by market.flat_by(session date): 15:15,
    or 15:05 for sessions before 7-Dec-2026 (until 4-Dec-2026 stocks with
    derivatives stop continuous trading at 15:15 for the closing auction and
    brokers square MIS off from about 15:05). Holidays from
    nsetrader/data/nse_holidays.json (NSE's official list; 24-Nov-2026 and
    15-Jan-2026 are closed). Muhurat evening sessions count as closed.
  - Symbols are NSE symbols kept exactly as written (TCS.NS, M&M.NS,
    BAJAJ-AUTO.NS); a bare code gets ".NS". BSE (.BO) symbols are refused.

Quotes (free, delayed, unofficial; for alerts and sizing checks only, never
for timing an order) come from nsetrader.data.quote(): Moneycontrol, then the NSE
bhavcopy (Yahoo only when named: it answers HTTP 429 from many Indian networks). All HTTPS goes through nsetrader.net (the proxy CA bundle, never an
unverified connection). --source picks one provider; --offline DIR reads
nsetrader fixture files (<SYMBOL>_5m.json.gz, <SYMBOL>_1d.json.gz) instead of
the network.
"""

import argparse
import contextlib
import datetime
import json
import os
import re
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import data, market, symbols  # noqa: E402

IST = market.IST
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
SOURCES = ("auto", "yahoo", "moneycontrol", "nse-bhavcopy", "fixture")


class AlertError(Exception):
    pass


# ---------------------------------------------------------------- time

def parse_now(text):
    """--now text -> aware IST datetime. No offset means IST. None -> market.now_ist()."""
    if not text:
        return market.now_ist().replace(microsecond=0)
    t = str(text).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    if t.upper().endswith(" IST"):
        t = t[:-4]
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise AlertError("--now wants a time like \"2026-11-20 10:15\" (IST) or ...Z (UTC)")
    return market.as_ist(dt).replace(microsecond=0)


def utc_z(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ist_iso(dt):
    return market.as_ist(dt).replace(microsecond=0).isoformat()


def _hhmm(text):
    m = HHMM.match(str(text or "").strip())
    if not m:
        return None
    return datetime.time(int(m.group(1)), int(m.group(2)))


def market_status(now):
    """The NSE state at `now` (aware IST), from nsetrader.market.session_status()."""
    now = market.as_ist(now)
    st = market.session_status(now)
    d = now.date()
    state = st["state"]
    reason = {"weekend": "weekend", "pre_open": "before the open", "open": "regular session",
              "closed": "after the close"}.get(state, "")
    if state == "holiday":
        reason = "NSE holiday: %s" % st["holiday_name"]
    out = {"now_ist": now.strftime("%Y-%m-%d %H:%M"), "date": st["date"], "weekday": now.strftime("%A"),
           "timezone": "IST (UTC+05:30)", "state": state, "open": state == "open", "reason": reason,
           "holiday_name": st["holiday_name"], "calendar_known": d.year in market.known_years(),
           "early_close": None, "flat_by": st["flat_by"], "entry_window": st["entry_window"],
           "in_entry_window": st["in_entry_window"], "minutes_to_flat_by": st["minutes_to_flat_by"],
           "next_open": "%s %s" % (st["next_open"][:10], st["next_open"][11:16]),
           "warnings": list(st["warnings"])}
    if market.is_trading_day(d):
        out["opens"], out["closes"] = st["open"], st["close"]
    return out


# ---------------------------------------------------------------- quotes

def norm(sym):
    """An NSE symbol exactly as nsetrader writes it ("tcs" -> "TCS.NS", "M&M.NS" stays)."""
    try:
        return symbols.normalize(sym)
    except ValueError as e:
        raise AlertError(str(e))


@contextlib.contextmanager
def _env(**values):
    """Set environment variables for the length of a call, then put them back."""
    saved = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def provider_env(source="auto", offline=None):
    """Environment for nsetrader.data: --offline reads fixtures, --source pins one provider."""
    if offline:
        return {"NSETRADER_FIXTURES": os.path.abspath(offline), "NSETRADER_PROVIDERS": "fixture"}
    if source and source != "auto":
        return {"NSETRADER_PROVIDERS": source}
    return {}


def to_quote(q):
    """nsetrader.data.quote() -> the quote dict this skill prints and stores."""
    when = datetime.datetime.fromisoformat(q["time"]) if q.get("time") else None
    return {"symbol": q["symbol"], "price": float(q["price"]), "prev_close": q.get("prev_close"),
            "change_pct": q.get("change_pct"), "time": utc_z(when) if when else "",
            "time_ist": ist_iso(when) if when else "", "currency": "INR", "exchange": "NSE",
            "source": q.get("provider"), "delayed": True, "notes": q.get("notes") or []}


def get_quotes(syms, source="auto", offline=None):
    """{SYMBOL.NS: quote} and [errors]. One nsetrader.data.quote() call per symbol."""
    quotes, errors = {}, []
    with _env(**provider_env(source, offline)):
        for raw in syms:
            try:
                sym = norm(raw)
            except AlertError as e:
                errors.append(str(e))
                continue
            try:
                quotes[sym] = to_quote(data.quote(sym))
            except data.DataError as e:
                errors.append(str(e))
            except Exception as e:  # one bad symbol never stops the others
                errors.append("%s: %s" % (sym, e))
    return quotes, errors


def write_prices(path, quotes, now, source):
    """Merge quotes into trader/prices.json. Keys kept from the US version (as_of and detail.*.fetched
    in UTC "Z", detail.*.time in UTC "Z"); IST copies and the currency are added."""
    old = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        except (ValueError, OSError):
            old = {}
    prices = dict(old.get("prices", {}))
    detail = dict(old.get("detail", {}))
    stamp, stamp_ist = utc_z(now), ist_iso(now)
    for s, q in quotes.items():
        prices[s] = q["price"]
        detail[s] = {"prev_close": q.get("prev_close"), "change_pct": q.get("change_pct"),
                     "time": q.get("time"), "time_ist": q.get("time_ist"), "source": q.get("source"),
                     "fetched": stamp, "fetched_ist": stamp_ist, "currency": "INR"}
    doc = {"as_of": stamp, "as_of_ist": stamp_ist, "source": source, "currency": "INR", "exchange": "NSE",
           "note": ("Delayed NSE quotes in rupees for alerts and sizing checks. Your broker's price is the one "
                    "that fills. detail.fetched is when each price was read (UTC); *_ist copies are IST."),
           "prices": prices, "detail": detail}
    _write(path, doc)
    return doc


def _write(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def _read(path, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise AlertError("%s is not valid JSON: %s" % (path, e))


def inr(x):
    return market.format_inr(x)


# ---------------------------------------------------------------- rules

PRICE_TYPES = {"above", "below", "stop", "target", "pct_move", "opening_bell", "time"}
NO_QUOTE = {"opening_bell", "time"}


def validate(rule):
    t = rule.get("type")
    if t not in PRICE_TYPES:
        raise AlertError("rule %s: unknown type %r" % (rule.get("id"), t))
    if t not in NO_QUOTE and not rule.get("symbol"):
        raise AlertError("rule %s needs a symbol" % rule.get("id"))
    if rule.get("symbol"):
        norm(rule["symbol"])
    if t in ("above", "below", "stop", "target") and not isinstance(rule.get("price"), (int, float)):
        raise AlertError("rule %s needs a numeric price" % rule.get("id"))
    if t == "pct_move" and not isinstance(rule.get("pct"), (int, float)):
        raise AlertError("rule %s needs a numeric pct" % rule.get("id"))
    if rule.get("side") is not None and str(rule["side"]).lower() not in ("long", "short"):
        raise AlertError("rule %s: side must be long or short, got %r" % (rule.get("id"), rule["side"]))
    if t == "time" and _hhmm(rule.get("at")) is None:
        raise AlertError("rule %s needs \"at\" as an IST time like \"15:15\"" % rule.get("id"))
    if rule.get("date") and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(rule["date"])):
        raise AlertError("rule %s: date must be YYYY-MM-DD" % rule.get("id"))
    if rule.get("until"):
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(rule["until"])):
            raise AlertError("rule %s: until must be YYYY-MM-DD" % rule.get("id"))
        if rule.get("date") and str(rule["until"]) < str(rule["date"]):
            raise AlertError("rule %s: until %s is before its date %s" % (rule.get("id"), rule["until"], rule["date"]))


def in_range(rule, day):
    """Is IST date `day` (YYYY-MM-DD) inside the rule's dates: "date" alone is that day; "date" and "until" (or
    "until" alone) is the range; neither is every day."""
    d, u = rule.get("date"), rule.get("until")
    if u:
        return (not d or str(d) <= day) and day <= str(u)
    return not d or str(d) == day


def active(rule, today):
    """A rule with a "date" is watched on that IST date only; with "until" too, on every date in between."""
    return in_range(rule, today)


def _rang_today(stamp, today):
    """Did a rule that rang at this stamp ring on this IST date? (IST or UTC "Z" stamps.)"""
    if not stamp:
        return False
    s = str(stamp).strip()
    try:
        dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return s[:10] == today
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(IST).date().isoformat() == today


def ring_time(rule, status):
    """The IST time a time rule rings. NSE has no early closes, so before_close changes nothing."""
    return _hhmm(rule.get("at"))


def _rid(rule):
    return rule.get("id") or "%s-%s" % (rule.get("symbol", "market"), rule["type"])


def quote_counts(q, status, rule):
    """Can this quote ring this rule? A delayed quote is the close of the last finished bar, so between
    09:15 and the first bar's end it is still the previous session's close. While NSE is open only a
    quote from today's session counts; a dated rule (a plan's stop or target) only counts a quote from
    its own date. With the market closed, an undated rule may ring on the last close ("last")."""
    qdate = (q.get("time_ist") or "")[:10]
    if not qdate:
        return True
    if status["open"] and qdate != status["date"]:
        return False
    if (rule.get("date") or rule.get("until")) and not in_range(rule, qdate):
        return False
    return True


def evaluate(rules, quotes, status, state, now):
    """Pure function. Returns (rings, new_state). Each ring: {id, symbol, message}. `now` is IST."""
    state = json.loads(json.dumps(state or {}))
    rung = state.setdefault("rung", {})
    today = status["date"]
    local = market.as_ist(now)
    stamp = ist_iso(local)
    rings = []
    for r in rules:
        validate(r)
        rid = _rid(r)
        if not active(r, today):
            continue
        short = _short_rule(r)
        if short:       # an intraday short: the stop is above the price, the target below it
            typ = {"stop": "above", "target": "below"}.get(r["type"], r["type"])
        else:
            typ = {"stop": "below", "target": "above"}.get(r["type"], r["type"])
        if typ == "opening_bell":
            if status["open"] and not _rang_today(rung.get(rid), today):
                rings.append({"id": rid, "symbol": "", "message":
                              "Opening bell: NSE is open (%s IST). Opening range 09:15-09:30, new entries "
                              "09:30-14:30, every day trade flat by %s." % (status["now_ist"], status["flat_by"])})
                rung[rid] = stamp
            continue
        if typ == "time":
            at = ring_time(r, status)
            if status.get("opens") and local.time() >= at and not _rang_today(rung.get(rid), today):
                label = r.get("label") or "time alert"
                msg = "%s%s: it is %s IST (set for %s)" % (label[:1].upper(), label[1:],
                                                           local.strftime("%H:%M"), at.strftime("%H:%M"))
                msg += (", the market closes at %s." % status["closes"]) if status["open"] else \
                    ", the market has closed."
                if status["open"] and market.continuous_end(today, fo=True) < market.CLOSE:
                    msg += (" Until 4-Dec-2026 stocks with derivatives stop continuous trading at %s for the "
                            "closing auction." % market.continuous_end(today, fo=True).strftime("%H:%M"))
                sym = norm(r["symbol"]) if r.get("symbol") else ""
                if sym and str(r.get("product") or "").upper() == "CNC":
                    msg += (" This is the swing's time exit: if %s is still held and neither the stop nor the "
                            "target has hit, sell it: trader-broker flatten --symbol '%s' --product CNC builds the "
                            "sell ticket (delete the GTT OCO first), then trader-risk and your yes. A CNC (delivery) "
                            "holding is never squared off by the broker; it stays in your demat until you sell."
                            % (sym, sym))
                elif sym and short:
                    msg += (" If the %s short is still open, cover it: trader-broker flatten --symbol '%s' builds the "
                            "buy (cover) ticket, then trader-risk and your yes. An intraday (MIS) short left open is "
                            "bought back by the broker near the close, often with an extra charge, and shares that "
                            "cannot be delivered go to NSE's auction." % (sym, sym))
                elif sym:
                    msg += (" If %s is still open, close it: trader-broker flatten --symbol '%s' builds the sell "
                            "ticket, then trader-risk and your yes. An intraday (MIS) position left open is "
                            "squared off by the broker near the close, often with an extra charge."
                            % (sym, sym))
                rings.append({"id": rid, "symbol": sym, "message": msg, "kind": "time",
                              "product": r.get("product")})
                if short:
                    rings[-1]["side"] = "short"
                rung[rid] = stamp
            continue
        sym = norm(r["symbol"])
        q = quotes.get(sym)
        if not q or not quote_counts(q, status, r):
            continue
        p = q["price"]
        if typ in ("above", "below"):
            hit = p >= r["price"] if typ == "above" else p <= r["price"]
            if hit and rid not in rung:
                word = "at or above" if typ == "above" else "at or below"
                label = {"stop": "stop", "target": "target"}.get(r["type"], "alert level")
                live = status["open"] and (q.get("time_ist") or status["date"])[:10] == status["date"]
                if short:
                    msg = "%s %s %s: %s your short's %s %s%s. Cover the short: buy the shares back%s." % (
                        sym, "is" if live else "last", inr(p), word, label, inr(r["price"]),
                        (" (" + r["note"] + ")") if r.get("note") else "",
                        " at the target" if r["type"] == "target" else "")
                else:
                    msg = "%s %s %s: %s your %s %s%s." % (sym, "is" if live else "last", inr(p), word, label,
                                                          inr(r["price"]),
                                                          (" (" + r["note"] + ")") if r.get("note") else "")
                rings.append({"id": rid, "symbol": sym, "message": msg,
                              "kind": r["type"], "price": r["price"], "product": r.get("product")})
                if short:
                    rings[-1]["side"] = "short"
                rung[rid] = stamp
            elif not hit and rid in rung and r.get("rearm"):
                del rung[rid]
        elif typ == "pct_move":
            if q.get("time_ist") and q["time_ist"][:10] != today:
                continue    # the last quote is from an earlier session (holiday, weekend, before the first bar)
            ref = r.get("ref") or q.get("prev_close") or q.get("open")
            if not ref:
                continue
            move = 100.0 * (p / float(ref) - 1)
            want = r.get("direction")
            hit = abs(move) >= r["pct"] and (not want or (want == "up") == (move > 0))
            if hit and not _rang_today(rung.get(rid), today):
                base = "the previous close" if not r.get("ref") else "your reference"
                rings.append({"id": rid, "symbol": sym, "message": "%s moved %+.2f%% to %s (from %s, %s)."
                              % (sym, move, inr(p), inr(float(ref)), base)})
                rung[rid] = stamp
    state["last_check"] = stamp
    return rings, state


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


def _code(sym):
    """A shell-safe id stem: "M&M.NS" -> "mm", "BAJAJ-AUTO.NS" -> "bajaj-auto" ('&' would background a command)."""
    return symbols.nse_code(sym).lower().replace("&", "")


def _short_rule(rule):
    """A stop, target or flat-by rule written from an intraday short plan ("side": "short")."""
    return str(rule.get("side") or "").strip().lower() == "short"


def is_short(plan):
    """A trader-pick intraday short plan (docs/design/shorts-zones.md): "direction" short, or the entry order's
    "side" sell (or short). A plan whose direction and side disagree is refused rather than guessed."""
    direction = str(plan.get("direction") or "").strip().lower()
    side = str(plan.get("side") or "").strip().lower()
    if direction not in ("", "long", "short"):
        raise AlertError("the plan's direction must be long or short, not %r" % plan.get("direction"))
    if side not in ("", "buy", "long", "sell", "short"):
        raise AlertError("the plan's side must be buy (a long) or sell (an intraday short), not %r" % plan.get("side"))
    short_side = side in ("sell", "short")
    if direction and side and (direction == "short") != short_side:
        raise AlertError("the plan disagrees with itself: direction %r but side %r" % (plan.get("direction"),
                                                                                       plan.get("side")))
    return direction == "short" or short_side


def is_swing(plan):
    """A trader-pick swing plan (CNC delivery, daily bars, held over several sessions), not a day trade."""
    if str(plan.get("product") or "").upper() == "CNC" or str(plan.get("mode") or "").lower() == "swing":
        return True
    if str(plan.get("interval") or "").lower() == "1d":
        return True
    d, h = str(plan.get("date") or "")[:10], str(plan.get("hold_until") or "")[:10]
    return bool(d and h and h != d)


def _plan_day(plan, key):
    if not plan.get(key):
        return None
    try:
        return datetime.date.fromisoformat(str(plan[key])[:10])
    except ValueError:
        raise AlertError("the plan's %s %r is not YYYY-MM-DD" % (key, plan[key]))


def flat_by_time(plan_flat=None, cfg_flat=None, day=None):
    """(HH:MM, note|None): the plan's flat_by, else the config's, else market.flat_by(day), and never
    later than market.flat_by(day) (15:15; 15:05 for sessions before 7-Dec-2026)."""
    d = day or market.now_ist().date()
    limit = market.flat_by(d)
    flat = plan_flat or cfg_flat or limit.strftime("%H:%M")
    t = _hhmm(flat)
    if t is None:
        raise AlertError("the plan's flat_by %r is not a time like 15:15" % flat)
    if t > limit:
        why = "NSE's %s flat-by for day trades" % limit.strftime("%H:%M")
        if limit < market.FLAT_BY:
            why += (" on %s (closing-auction rules until 4-Dec-2026: brokers square MIS off from about 15:05)"
                    % market._as_date(d).isoformat())
        return limit.strftime("%H:%M"), ("flat_by %s is after %s; using %s"
                                         % (t.strftime("%H:%M"), why, limit.strftime("%H:%M")))
    return t.strftime("%H:%M"), None


def rules_from_plan(plan, cfg_flat_by=None):
    """trader/plan.json -> alerts. A day trade (MIS): a stop alert, a target alert and a flat-by time alert, for
    the plan's day. A swing (CNC, trader-pick): the stop and target watched from the plan's first session to
    hold_until, and one time alert for the time exit on hold_until (no same-day flat-by)."""
    if not isinstance(plan, dict) or not plan.get("symbol"):
        raise AlertError("the plan has no symbol (run trader-exit first)")
    sym = norm(plan["symbol"])
    swing = is_swing(plan)
    short = is_short(plan)
    if short and swing:
        raise AlertError("this plan is a swing short (%s): it cannot exist. NSE cash-market shares can be sold short "
                         "only intraday (MIS) and must be bought back the same session; this pack never plans a "
                         "delivery (CNC) or swing short" % sym)
    product = "CNC" if swing else "MIS"
    out = []
    for key, typ, word in (("stop", "stop", "plan stop"), ("target", "target", "plan target")):
        v = plan.get(key)
        if not isinstance(v, (int, float)) or v <= 0:
            raise AlertError("the plan has no %s (run trader-exit)" % key)
        label = plan.get("%s_label" % key)
        out.append({"id": "%s-plan-%s" % (_code(sym), key), "symbol": sym, "type": typ, "price": float(v),
                    "note": word + (": " + label if label else ""), "product": product})
    if short:
        stop, target = out[0]["price"], out[1]["price"]
        entry = plan.get("entry")
        if stop <= target or (isinstance(entry, (int, float)) and not target < entry < stop):
            raise AlertError("a short plan needs its target below the entry and its stop above it (target %s, entry "
                             "%s, stop %s): the alerts would point the wrong way"
                             % (inr(target), inr(entry) if isinstance(entry, (int, float)) else "none", inr(stop)))
        for r in out:
            r["side"] = "short"
    if swing:
        start, hold = _plan_day(plan, "date"), _plan_day(plan, "hold_until")
        for r in out:
            if start:
                r["date"] = start.isoformat()
            if hold:
                r["until"] = hold.isoformat()
        if hold:
            te = plan.get("time_exit") if isinstance(plan.get("time_exit"), dict) else {}
            m = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2})", str(te.get("at") or ""))
            at = _hhmm(m.group(2)) if m and m.group(1) == hold.isoformat() else None
            at = at or market.flat_by(hold)
            out.append({"id": "%s-time-exit" % _code(sym), "symbol": sym, "type": "time", "at": at.strftime("%H:%M"),
                        "label": "time exit (the swing's last session)", "date": hold.isoformat(),
                        "product": "CNC", "note": "hold_until %s: if neither the stop nor the target has hit, sell"
                                                  % hold.isoformat()})
        return out
    day = None
    if plan.get("date"):
        try:
            day = datetime.date.fromisoformat(str(plan["date"])[:10])
        except ValueError:
            raise AlertError("the plan's date %r is not YYYY-MM-DD" % plan["date"])
    flat, note = flat_by_time(plan.get("flat_by"), cfg_flat_by, day)
    rule = {"id": "%s-flat-by" % _code(sym), "symbol": sym, "type": "time", "at": flat,
            "label": "flat by close", "before_close": True, "product": "MIS"}
    if short:
        rule["side"] = "short"      # the same time; the ring says cover (buy back) instead of sell
    if note:
        rule["note"] = note
    out.append(rule)
    if plan.get("date"):
        for r in out:
            r["date"] = str(plan["date"])
    return out


# ---------------------------------------------------------------- commands

def holdings(a):
    syms = []
    pf = _read(a.portfolio, {})
    for p in pf.get("positions", []) if isinstance(pf, dict) else []:
        syms.append(str(p.get("ticker") or p.get("symbol") or ""))
    plan = _read(a.plan, {})
    if isinstance(plan, dict) and plan.get("symbol"):
        syms.append(str(plan["symbol"]))
    return [s for s in syms if s]


def _dedupe(items):
    out = []
    for s in items:
        if s and s not in out:
            out.append(s)
    return out


def _norm_all(raw):
    out, errs = [], []
    for s in raw:
        try:
            out.append(norm(s))
        except AlertError as e:
            errs.append(str(e))
    return _dedupe(out), errs


def flat_by_passed(st):
    """On an open session: is it at or past the flat-by?"""
    return bool(st["open"]) and st["now_ist"][11:16] >= str(st["flat_by"])


def status_line(st):
    if st["open"]:
        if flat_by_passed(st):
            extra = " The flat-by %s has passed: every day trade should already be closed." % st["flat_by"]
        else:
            extra = " Flat by %s (in %d min)." % (st["flat_by"], st["minutes_to_flat_by"])
        extra += " New entries until 14:30." if st["in_entry_window"] else \
            (" Opening range forming (09:15-09:30)." if st["now_ist"][11:] < "09:30" else
             " No new entries after 14:30.")
        return "NSE OPEN (%s IST, regular session).%s" % (st["now_ist"], extra)
    return "NSE closed (%s IST, %s). Next open %s IST." % (st["now_ist"], st["reason"], st["next_open"])


def cmd_clock(a):
    st = market_status(parse_now(a.now))
    if a.json:
        print(json.dumps(st, indent=2, ensure_ascii=False))
    else:
        print("IST %s (%s): NSE %s, %s." % (st["now_ist"], st["weekday"], "OPEN" if st["open"] else "closed",
                                           st["reason"]))
        if st.get("opens"):
            print("Today's session: %s to %s IST. Opening range 09:15-09:30, new entries %s-%s, every day "
                  "trade flat by %s." % (st["opens"], st["closes"], st["entry_window"][0], st["entry_window"][1],
                                         st["flat_by"]))
        if st["open"] and flat_by_passed(st):
            print("The flat-by %s has passed: every day trade should already be closed (sell what is still open "
                  "now: trader-broker flatten)." % st["flat_by"])
        elif st["open"]:
            print("Flat by %s in %d min." % (st["flat_by"], st["minutes_to_flat_by"]))
        else:
            print("Next open: %s IST." % st["next_open"])
        for w in st["warnings"]:
            print("note: " + w)
    return 0 if st["open"] else 1


def cmd_quote(a):
    syms, bad = _norm_all(list(a.symbols) + (holdings(a) if a.holdings else []))
    if not syms and not bad:
        raise AlertError("which symbols? alerts.py quote TCS.NS 'M&M.NS', or --holdings")
    now = parse_now(a.now)
    quotes, errors = get_quotes(syms, a.source, a.offline) if syms else ({}, [])
    errors = bad + errors
    if a.write and quotes:
        write_prices(a.write, quotes, now, ",".join(sorted({q["source"] for q in quotes.values()})))
    if a.json:
        print(json.dumps({"quotes": quotes, "errors": errors}, indent=2, ensure_ascii=False))
    else:
        for s in syms:
            q = quotes.get(s)
            if q:
                chg = ""
                if q.get("prev_close"):
                    chg = " (%+.2f%% vs prev close %s)" % (100.0 * (q["price"] / q["prev_close"] - 1),
                                                           inr(q["prev_close"]))
                when = q["time_ist"][:16].replace("T", " ") + " IST" if q.get("time_ist") else ""
                print("%-14s %s%s  %s  [%s]" % (s, inr(q["price"]), chg, when, q["source"]))
        for e in errors:
            print("error: " + e)
        if a.write and quotes:
            print("Wrote %d price(s) to %s." % (len(quotes), a.write))
        print("Quotes are free, delayed and unofficial: for alerts only. Your broker's price is the one that fills.")
    return 0 if quotes else 1


def cmd_check(a):
    doc = _read(a.rules, None)
    if not doc or not doc.get("rules"):
        raise AlertError("no rules in %s: add some with alerts.py add --from-plan" % a.rules)
    rules = doc["rules"]
    now = parse_now(a.now)
    status = market_status(now)
    watched = [r for r in rules if active(r, status["date"])]
    syms = _dedupe([norm(r["symbol"]) for r in watched if r.get("type") not in NO_QUOTE and r.get("symbol")])
    quotes, errors = (get_quotes(syms, a.source, a.offline) if syms else ({}, []))
    state = _read(a.state, {})
    rings, state = evaluate(rules, quotes, status, state, now)
    if not a.no_write:
        _write(a.state, state)
        if quotes:
            write_prices(a.prices_out, quotes, now, ",".join(sorted({q["source"] for q in quotes.values()})))
    if a.json:
        print(json.dumps({"market": status, "rings": rings, "errors": errors,
                          "quotes": {s: q["price"] for s, q in quotes.items()}}, indent=2, ensure_ascii=False))
    else:
        print(status_line(status))
        for r in rings:
            print("ALERT " + r["message"])
        if not rings:
            print("Nothing hit. %d rule(s) watched today%s." % (
                len(watched), (", " + ", ".join("%s %s" % (s, inr(quotes[s]["price"])) for s in syms if s in quotes))
                if quotes else ""))
        for e in errors:
            print("error: " + e)
        if rings:
            print("An alert is information, not an order.")
            for line in ring_advice(rings):
                print(line)
            print("To close a position yourself: trader-broker flatten, then trader-risk and your yes.")
    return 0 if rings else 1


def ring_advice(rings):
    """What to do after a stop or target rings, by product: this pack's MIS target is a modify that has to be sent
    now (there is no resting target order); its MIS stop is the SL sell placed after the fill (an intraday short's:
    the SL BUY, and every exit covers it); a CNC trade's stop and target are one GTT OCO at the broker."""
    out = []
    for r in rings:
        kind, sym, prod = r.get("kind"), r.get("symbol"), str(r.get("product") or "").upper()
        if kind not in ("stop", "target") or not sym:
            continue
        px = inr(r["price"]) if isinstance(r.get("price"), (int, float)) else "the target"
        mis_target = ("%s target: move the exit now. An intraday (MIS) target in this pack is not resting at the "
                      "broker: trader-broker ticket.py target --symbol '%s' --stop-order-id <your stop's Kite "
                      "order_id> modifies your SL sell into a LIMIT sell at %s (one exit order), then trader-risk "
                      "and your yes. Paper trading: ticket.py paper checks the paper trade." % (sym, sym, px))
        cnc = ("%s %s: the GTT OCO at the broker should have fired that leg (it needs the shares in your demat, "
               "T+1, and a CDSL TPIN or DDPI authorisation): check the holding and record the fill with "
               "trader-broker (ticket.py fill). If it did not fire, sell by hand: ticket.py flatten --symbol '%s' "
               "--product CNC." % (sym, kind, sym))
        if r.get("side") == "short":        # an intraday (MIS) short: every exit is a BUY that covers it
            if kind == "target":
                out.append("%s target (short): cover now. An intraday (MIS) short's target in this pack is not resting "
                           "at the broker: trader-broker ticket.py target --symbol '%s' --stop-order-id <your stop's "
                           "Kite order_id> modifies your SL BUY into a LIMIT buy at %s that covers the short (one exit "
                           "order), then trader-risk and your yes. Paper trading: ticket.py paper checks the paper "
                           "trade." % (sym, sym, px))
            else:
                out.append("%s stop (short): the SL BUY you placed after the sale filled should have triggered at the "
                           "broker and covered the short: check the position and record the fill (ticket.py fill; "
                           "paper: ticket.py paper). If it has not filled (an SL limit can be skipped in a fast rise), "
                           "cover now: ticket.py flatten --symbol '%s' writes the BUY that covers it, then trader-risk "
                           "and your yes." % (sym, sym))
        elif kind == "target" and prod == "MIS":
            out.append(mis_target)
        elif kind == "stop" and prod == "MIS":
            out.append("%s stop: the SL sell you placed after the fill should have triggered at the broker: check "
                       "the position and record the fill (ticket.py fill; paper: ticket.py paper). If it has not "
                       "filled (an SL limit can be skipped in a fast fall), get out now: ticket.py flatten --symbol "
                       "'%s', then trader-risk and your yes." % (sym, sym))
        elif prod == "CNC":
            out.append(cnc)
        elif kind == "target":
            out.append("If %s is an intraday (MIS) trade from trader-budget: %s If it is a CNC trade with a GTT "
                       "OCO, that GTT's target leg should have fired." % (sym, mis_target[len(sym) + 9:]))
        else:
            out.append("%s stop: check the position at the broker (an MIS SL sell, or a CNC GTT OCO, should have "
                       "triggered) and record the fill with trader-broker; if nothing filled, ticket.py flatten "
                       "--symbol '%s'." % (sym, sym))
    return out


def cmd_add(a):
    doc = _read(a.rules, {"rules": []})
    doc.setdefault("rules", [])
    if a.from_plan:
        plan = _read(a.plan, None)
        if plan is None:
            raise AlertError("no plan at %s (run trader-exit first)" % a.plan)
        cfg = _read(a.config, {}) if a.config else {}
        new = rules_from_plan(plan, (cfg or {}).get("flat_by"))
        ids = {r["id"] for r in new}
        doc["rules"] = [r for r in doc["rules"] if r.get("id") not in ids] + new
        state = _read(a.state, {})
        if state.get("rung"):
            for i in ids:
                state["rung"].pop(i, None)
            _write(a.state, state)
        _write(a.rules, doc)
        for r in new:
            print("Added %s: %s" % (r["id"], json.dumps(r, ensure_ascii=False)))
            if r.get("note") and r["type"] == "time":
                print("note: " + r["note"])
        if any(_short_rule(r) for r in new):
            print("An intraday (MIS) short: the stop alert rings at or above %s, the target alert at or below %s, "
                  "and the short is covered (bought back) by %s IST." % (inr(new[0]["price"]), inr(new[1]["price"]),
                                                                        new[2]["at"]))
        print("Run alerts.py check every few minutes while the trade is open (a scheduled task or /loop). "
              "Free quotes are delayed; the broker's stop-loss and target orders are what actually get you out.")
        return 0
    if a.opening_bell:
        rule = {"id": a.id or "opening-bell", "type": "opening_bell"}
    elif a.at:
        if _hhmm(a.at) is None:
            raise AlertError("--at wants an IST time like 15:15")
        rule = {"id": a.id or ("time-%s" % a.at.replace(":", "")), "type": "time", "at": a.at,
                "label": a.label or "time alert"}
        if a.symbol:
            rule["symbol"] = norm(a.symbol)
        if a.before_close:
            rule["before_close"] = True
    else:
        if not a.symbol:
            raise AlertError("--symbol is required (or --from-plan, --at, --opening-bell)")
        sym = norm(a.symbol)
        if a.above is not None:
            rule = {"type": "above", "price": a.above}
        elif a.below is not None:
            rule = {"type": "below", "price": a.below}
        elif a.stop is not None:
            rule = {"type": "stop", "price": a.stop}
        elif a.target is not None:
            rule = {"type": "target", "price": a.target}
        elif a.pct is not None:
            rule = {"type": "pct_move", "pct": a.pct}
            if a.direction:
                rule["direction"] = a.direction
        else:
            raise AlertError("give one of --above, --below, --stop, --target or --pct")
        val = rule.get("price", rule.get("pct"))
        rule = dict({"id": a.id or ("%s-%s-%s" % (_code(sym), rule["type"], _n(val)))}, symbol=sym, **rule)
        if a.rearm:
            rule["rearm"] = True
        if a.note:
            rule["note"] = a.note
    if a.date:
        rule["date"] = a.date
    validate(rule)
    if any(r.get("id") == rule["id"] for r in doc["rules"]):
        raise AlertError("a rule with id %s already exists" % rule["id"])
    doc["rules"].append(rule)
    _write(a.rules, doc)
    print("Added %s: %s" % (rule["id"], json.dumps(rule, ensure_ascii=False)))
    return 0


def cmd_list(a):
    doc = _read(a.rules, {"rules": []})
    state = _read(a.state, {})
    if not doc.get("rules"):
        print("No rules yet.")
        return 1
    for r in doc["rules"]:
        rid = r.get("id")
        rung = state.get("rung", {}).get(rid)
        print("%-24s %s%s" % (rid, json.dumps({k: v for k, v in r.items() if k != "id"}, ensure_ascii=False),
                              ("  (rang %s)" % rung) if rung else ""))
    return 0


def cmd_reset(a):
    state = _read(a.state, {})
    if a.id not in state.get("rung", {}) and a.id.replace("&", "") in state.get("rung", {}):
        a.id = a.id.replace("&", "")
    if a.id not in state.get("rung", {}):
        print("%s has not rung (nothing to reset)." % a.id)
        return 1
    del state["rung"][a.id]
    _write(a.state, state)
    print("Re-armed %s." % a.id)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Price alerts and the NSE clock (trader-alerts, India).")
    sub = ap.add_subparsers(dest="cmd")

    def net(p):
        p.add_argument("--source", default="auto", choices=SOURCES,
                       help="quote provider (default auto: Moneycontrol, then the NSE bhavcopy)")
        p.add_argument("--offline", metavar="DIR", help="read nsetrader fixture files from DIR, no network")
        p.add_argument("--now", help="pretend it is this time (no offset = IST)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("clock", help="is NSE open?")
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("quote", help="latest delayed quotes")
    net(p)
    p.add_argument("symbols", nargs="*")
    p.add_argument("--holdings", action="store_true", help="add symbols from your portfolio and plan")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--write", nargs="?", const="trader/prices.json", metavar="PATH",
                   help="save to prices.json (default trader/prices.json)")
    p = sub.add_parser("check", help="check every rule, ring what hit")
    net(p)
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p.add_argument("--prices-out", default="trader/prices.json")
    p.add_argument("--no-write", action="store_true")
    p = sub.add_parser("add", help="add a rule")
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p.add_argument("--symbol")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--above", type=float)
    g.add_argument("--below", type=float)
    g.add_argument("--stop", type=float)
    g.add_argument("--target", type=float)
    g.add_argument("--pct", type=float)
    g.add_argument("--opening-bell", action="store_true")
    g.add_argument("--at", metavar="HH:MM", help="a time alert, IST")
    g.add_argument("--from-plan", action="store_true", help="stop, target and flat-by from the plan")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--config", default="trader/config.json", help="flat_by when the plan has none")
    p.add_argument("--label", help="what a time alert says, e.g. \"flat by close\"")
    p.add_argument("--before-close", action="store_true",
                   help="kept for US-era rules; NSE has no early closes, so it changes nothing")
    p.add_argument("--date", help="watch this rule on this IST date only (YYYY-MM-DD)")
    p.add_argument("--direction", choices=["up", "down"])
    p.add_argument("--rearm", action="store_true")
    p.add_argument("--note")
    p.add_argument("--id")
    p = sub.add_parser("list", help="list the rules")
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p = sub.add_parser("reset", help="re-arm a rule that rang")
    p.add_argument("id")
    p.add_argument("--state", default="trader/state/alerts.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        # pin nsetrader's clock to --now so quotes are "as of" that time too
        now_env = {}
        if getattr(a, "now", None):
            now_env["NSETRADER_NOW"] = parse_now(a.now).strftime("%Y-%m-%d %H:%M:%S")
        with _env(**now_env):
            return {"clock": cmd_clock, "quote": cmd_quote, "check": cmd_check, "add": cmd_add,
                    "list": cmd_list, "reset": cmd_reset}[a.cmd](a)
    except AlertError as e:
        print("alerts.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
