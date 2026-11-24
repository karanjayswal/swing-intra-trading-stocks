"""Upside probabilities for the analysis tab: method V, "volatility-scaled pooled history"
(DESIGN.md §10.1-10.3; the evidence is docs/research/stock-analysis-method.md §1 and
docs/research/odds-calibration.md).

How a number is made (from the last COMPLETED daily close C0 of the stock):

    ATR% = indicators.atr(h, l, c, 14)[-1] / c[-1]           the stock's typical daily range now
    k    = X% / ATR%                                         the move in units of that range
    P_touch(+X%, H) = share of pooled past windows whose high reached +k ATRs within H sessions
    P_dip(-X%, H)   = share whose low reached -k ATRs within H sessions
    P_close(+X%, H) = share whose close after H sessions ended at or above +k ATRs
    upside at confidence c = ATR% x the (1 - c) quantile of the pooled excursion (in ATRs)

The pooled windows are every daily window of ~475 of today's NIFTY 500 stocks (2015-2026, at least
300 bars each, windows after 200 bars of history), shipped as quantile grids in
nsetrader/data/excursion_tables.json and rebuilt yearly by scripts/build_excursion_tables.py.
Horizons: 1 session (1d), 5 (1w), 10 (2w), 21 (1m), 63 (3m).

Honesty (DESIGN §10.1): this is the only source of the analysis tab's probabilities. SMC, news,
fundamentals, broker calls and deals never change them. Every probability is a frequency from the
past, shown as "about N%" (whole percent, "under 3%" / "over 97%" at the ends) with the horizon,
the method and the base rate of a typical NIFTY 50 stock. Each one carries an uncertainty band:
the range in which forecasts like it came true in the held-out walk-forward (the stored
reliability table of that target; bins of predicted probability, month-block 90% intervals of
observed - predicted, added to p). The 3-month numbers are probably optimistic (survivorship:
built from stocks still listed today).

API
    odds(series, *, horizons=("1d","1w","2w","1m","3m"), thresholds=None, query=None, name=None,
         events=None) -> dict                      the DESIGN §10.3 "odds" block
    upside_at_confidence(atr_pct, horizon, c) -> float    X in percent with P(touch +X% within H) = c
    downside_at_confidence(atr_pct, horizon, c) -> float  X in percent with P(dip -X% within H) = c
    probability(kind, atr_pct, pct, horizon) -> float     kind "touch_up" | "close_up" | "touch_down"
    band(kind, horizon, pct, p) -> [lo, hi] | None        "came true A-B% of the time" range
    base_rate(kind, pct, horizon) -> float | None         a typical NIFTY 50 stock, last 2 years
    atr_now(series) -> dict                               ATR% at the last completed bar (raises OddsError)
    horizon(h) -> (key, sessions, label)                  "1w" | 5 | "1 week" -> ("1w", 5, "1 week")
    pct_text(p) -> "16%" | "under 3%" | "over 97%";  about(p) -> "about 16%" | "under 3%" | ...
    load_tables(path=None) -> dict                        the shipped JSON (cached)

Inputs: atr_pct and pct are PERCENT (1.62 means 1.62% a day; 5 means +5%). Probabilities are
fractions (0.155). c may be 0.8 or 80.

Speed: the table (~0.2 MB) is parsed once (about 3 ms); odds() then takes about 0.4 ms on 500 daily bars
and 1.3 ms on 3,100 (this laptop, Python 3.12; tests/test_odds.py holds it under 50 ms).
"""

import bisect
import datetime as dt
import json
import math
import os
import threading

from nsetrader import DATA_DIR, indicators, market

__all__ = ["odds", "upside_at_confidence", "downside_at_confidence", "probability", "band", "base_rate",
           "atr_now", "horizon", "pct_text", "about", "load_tables", "OddsError", "HORIZONS", "GRID",
           "METHOD", "TABLE_FILE"]

METHOD = "volatility-scaled pooled history (method V)"
TABLE_FILE = os.path.join(DATA_DIR, "excursion_tables.json")
HORIZONS = (("1d", 1, "1 day"), ("1w", 5, "1 week"), ("2w", 10, "2 weeks"), ("1m", 21, "1 month"),
            ("3m", 63, "3 months"))
_BY_KEY = {k: (k, n, lab) for k, n, lab in HORIZONS}
_BY_N = {n: (k, n, lab) for k, n, lab in HORIZONS}
_ALIASES = {"1 day": "1d", "day": "1d", "next session": "1d", "1 session": "1d", "1 week": "1w", "week": "1w",
            "5 sessions": "1w", "2 weeks": "2w", "10 sessions": "2w", "1 month": "1m", "month": "1m",
            "21 sessions": "1m", "3 months": "3m", "63 sessions": "3m", "1day": "1d", "1week": "1w",
            "2weeks": "2w", "1month": "1m", "3months": "3m"}
# the table grid (method doc §1.1): touch thresholds (up and down) and close thresholds, percent
GRID = {
    "1d": {"touch": (1, 2, 3, 5), "close": (0, 1)},
    "1w": {"touch": (2, 3, 5, 8, 10), "close": (0, 2, 5)},
    "2w": {"touch": (3, 5, 8, 10, 15), "close": (0, 3, 5)},
    "1m": {"touch": (5, 8, 10, 15, 20), "close": (0, 5, 10)},
    "3m": {"touch": (10, 15, 20, 30), "close": (0, 10, 20)},
}
CONFIDENCE = (80, 50, 20)
MIN_BARS = 30           # below this: not available
SETTLED_BARS = 120      # below this: "new listing" warning
MIN_BAND_N = 300        # a reliability bucket needs this many past forecasts to give a band
_KIND = {"touch_up": "up", "up": "up", "touch": "up", "close_up": "close", "close": "close",
         "touch_down": "down", "down": "down", "dip": "down"}
_END_PHRASE = {"1d": "the next session", "1w": "the week", "2w": "the two weeks", "1m": "the month",
               "3m": "the three months"}

EVIDENCE_NOTE = ("These numbers come from price history only. SMC, news, fundamentals, broker calls and deals "
                 "never change them: we found no evidence that they add to them.")
SURVIVORSHIP_NOTE = "3-month numbers are probably optimistic: built from stocks that are still listed today."
BIG_MOVE_WARNING = ("An 80% chance of +5% in one week has appeared in only about 1 in 1,000 past stock-weeks, "
                    "all in crash-level volatility. Be wary of anyone promising it.")


class OddsError(ValueError):
    """A plain reason why the odds are not available for this input."""


# ------------------------------------------------------------------ tables

_LOCK = threading.Lock()
_CACHE = {}


def load_tables(path=None):
    """The excursion tables (cached per path). Raises OddsError when the file is missing or broken."""
    path = path or TABLE_FILE
    with _LOCK:
        doc = _CACHE.get(path)
        if doc is not None:
            return doc
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            levels = doc["levels"]
            for H in doc["tables"].values():
                for t in H.values():
                    if len(t["q"]) != len(levels):
                        raise ValueError("grid length mismatch")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise OddsError("the probability tables are missing or unreadable (%s); rebuild them with "
                            "python3 scripts/build_excursion_tables.py" % e)
        _CACHE[path] = doc
        return doc


def _table(kind, sessions, tables=None):
    t = tables or load_tables()
    return t["tables"][str(sessions)][kind], t["levels"]


def survival(q, levels, k):
    """P(u >= k) from a quantile grid q at probability `levels` (linear between grid points)."""
    if k <= q[0]:
        return 1.0
    if k > q[-1]:
        return 0.0
    i = bisect.bisect_left(q, k)          # q[i-1] < k <= q[i]
    lo, hi = q[i - 1], q[i]
    frac = (k - lo) / (hi - lo) if hi > lo else 1.0
    return max(0.0, min(1.0, 1.0 - (levels[i - 1] + (levels[i] - levels[i - 1]) * frac)))


def quantile(q, levels, p):
    """Value of the grid at probability level p (0..1)."""
    if p <= 0:
        return q[0]
    if p >= 1:
        return q[-1]
    i = bisect.bisect_right(levels, p)    # levels[i-1] <= p < levels[i]
    a, b = levels[i - 1], levels[i]
    return q[i - 1] + (q[i] - q[i - 1]) * ((p - a) / (b - a))


# ------------------------------------------------------------------ inputs

def _hz(h):
    """"1w" | 5 | "5" | "1 week" -> ("1w", 5, "1 week"); OddsError for anything else."""
    if isinstance(h, bool):
        raise OddsError("unknown horizon %r" % (h,))
    if isinstance(h, (int, float)) and not isinstance(h, bool):
        if float(h) == int(h) and int(h) in _BY_N:
            return _BY_N[int(h)]
        raise OddsError("horizon %r sessions is not one of 1, 5, 10, 21, 63" % (h,))
    s = str(h or "").strip().lower()
    if s.isdigit() and int(s) in _BY_N:
        return _BY_N[int(s)]
    s = _ALIASES.get(s, s)
    if s in _BY_KEY:
        return _BY_KEY[s]
    raise OddsError("unknown horizon %r: use 1d, 1w, 2w, 1m or 3m" % (h,))


horizon = _hz


def _kind(kind):
    k = _KIND.get(str(kind).lower())
    if not k:
        raise OddsError("unknown kind %r: use touch_up, close_up or touch_down" % (kind,))
    return k


def _check_atr(atr_pct):
    try:
        a = float(atr_pct)
    except (TypeError, ValueError):
        raise OddsError("no usable volatility (ATR)")
    if not (a > 0) or math.isinf(a):
        raise OddsError("no usable volatility (ATR)")
    return a


def _conf(c):
    c = float(c)
    if c > 1:
        c = c / 100.0
    if not (0 < c < 1):
        raise OddsError("confidence must be between 0 and 1 (or 0 and 100)")
    return c


# ------------------------------------------------------------------ core numbers

def probability(kind, atr_pct, pct, horizon, *, tables=None):
    """P(kind, +/-pct% within horizon) for a stock whose ATR(14) is atr_pct % of its close.

    touch_up: a daily high reaches C0 x (1 + pct/100) within H sessions; touch_down: a daily low
    reaches C0 x (1 - pct/100); close_up: the close of session H is at or above C0 x (1 + pct/100)."""
    kd = _kind(kind)
    a = _check_atr(atr_pct)
    _key, n, _lab = _hz(horizon)
    t, levels = _table(kd, n, tables)
    return survival(t["q"], levels, float(pct) / a)


def upside_at_confidence(atr_pct, horizon, c, *, tables=None):
    """The X (percent) with P(touch +X% within horizon) = c: "c of similar cases reached at least +X%"."""
    a = _check_atr(atr_pct)
    _key, n, _lab = _hz(horizon)
    t, levels = _table("up", n, tables)
    return a * quantile(t["q"], levels, 1.0 - _conf(c))


def downside_at_confidence(atr_pct, horizon, c, *, tables=None):
    """The X (percent) with P(dip -X% at some point within horizon) = c."""
    a = _check_atr(atr_pct)
    _key, n, _lab = _hz(horizon)
    t, levels = _table("down", n, tables)
    return a * quantile(t["q"], levels, 1.0 - _conf(c))


def _rel_row(rel, p):
    for row in rel or ():
        lo_p, hi_p = row[0], row[1]
        if lo_p <= p < hi_p or (hi_p >= 1.0 and p >= lo_p):
            return row
    return None


def band(kind, horizon, pct, p, *, tables=None):
    """[lo, hi]: how often forecasts like p came true in the held-out walk-forward.

    Reads the stored reliability table of this target (kind, horizon, threshold), else the one
    pooled over the horizon's thresholds; takes the bucket p falls in (at least MIN_BAND_N past
    forecasts) and returns p + the 90% interval of (observed - predicted) there. None when no
    bucket has enough history."""
    if p is None:
        return None
    t = tables or load_tables()
    cal = t.get("calibration") or {}
    kd = _kind(kind)
    _key, n, _lab = _hz(horizon)
    row = None
    tgt = (cal.get("targets") or {}).get("%s|%d|%g" % (kd, n, float(pct)))
    if tgt:
        row = _rel_row(tgt.get("rel"), p)
        if row is not None and row[2] < MIN_BAND_N:
            row = None
    if row is None:
        pooled = (cal.get("pooled") or {}).get("%s|%d" % (kd, n))
        if pooled:
            row = _rel_row(pooled.get("rel"), p)
            if row is not None and row[2] < MIN_BAND_N:
                row = None
    if row is None:
        return None
    lo = max(0.0, min(1.0, p + row[5]))
    hi = max(0.0, min(1.0, p + row[6]))
    if hi < lo:
        lo, hi = hi, lo
    return [round(lo, 3), round(hi, 3)]


def base_rate(kind, pct, horizon, *, tables=None):
    """The raw share for a typical NIFTY 50 stock (today's members, last 2 years of windows)."""
    t = tables or load_tables()
    br = t.get("base_rate") or {}
    kd = _kind(kind)
    _key, n, _lab = _hz(horizon)
    try:
        g = br["tables"][str(n)][kd]
    except (KeyError, TypeError):
        return None
    if not g.get("n"):
        return None
    return survival(g["q"], br["levels"], float(pct) / 100.0)


def _base_quantile(kind, horizon, p, tables=None):
    t = tables or load_tables()
    br = t.get("base_rate") or {}
    _key, n, _lab = _hz(horizon)
    try:
        g = br["tables"][str(n)][kind]
    except (KeyError, TypeError):
        return None
    if not g.get("n"):
        return None
    return 100.0 * quantile(g["q"], br["levels"], p)


# ------------------------------------------------------------------ the series

def atr_now(series):
    """{"atr_pct", "close", "as_of", "bars", "dropped_forming_bar"} at the last COMPLETED daily bar.

    Raises OddsError with a plain reason: no series, not daily bars, under MIN_BARS bars, or no ATR."""
    if series is None or not hasattr(series, "c") or not hasattr(series, "h"):
        raise OddsError("no daily price history")
    if getattr(series, "interval", "1d") != "1d":
        raise OddsError("needs daily bars (got %s bars)" % series.interval)
    n = len(series.c)
    dropped = False
    if n and getattr(series, "last_bar_complete", True) is False:
        n -= 1                                   # today's bar is still forming: use the last close
        dropped = True
    if n < MIN_BARS:
        raise OddsError("not enough history: %d daily bar%s, need at least %d" % (n, "" if n == 1 else "s",
                                                                                MIN_BARS))
    h, l, c = series.h[:n], series.l[:n], series.c[:n]  # noqa: E741
    if any(x is None for x in c[-15:]) or any(x is None for x in h[-15:]) or any(x is None for x in l[-15:]):
        raise OddsError("no usable volatility (ATR): missing prices in the last 15 bars")
    a = indicators.atr(h, l, c, 14)[-1]
    c0 = c[-1]
    if a is None or not c0 or c0 <= 0 or not (a > 0):
        raise OddsError("no usable volatility (ATR) on the last bar")
    try:
        as_of = series.date(n - 1).isoformat()
    except Exception:  # noqa: BLE001 - a foreign series object without dates
        as_of = None
    return {"atr_pct": 100.0 * a / c0, "close": float(c0), "as_of": as_of, "bars": n, "dropped_forming_bar": dropped}


# ------------------------------------------------------------------ wording

def pct_text(p):
    """Whole percent; "under 3%" below 3%, "over 97%" above 97% (method doc §5.4)."""
    if p is None:
        return "n/a"
    if p < 0.03:
        return "under 3%"
    if p > 0.97:
        return "over 97%"
    return "%d%%" % int(math.floor(100.0 * p + 0.5))


def about(p):
    t = pct_text(p)
    return t if t.startswith(("under", "over", "n/a")) else "about " + t


def _cap(s):
    return s[:1].upper() + s[1:]


def _fmt_pct(x):
    """5 -> "5", 7.5 -> "7.5", 2.25 -> "2.25"."""
    return ("%.2f" % float(x)).rstrip("0").rstrip(".")


def _lvl(x):
    return "%.1f" % x


def _cases(n):
    return market.format_indian(int(round(n, -3)) if n >= 10000 else int(n), 0)


def _range_text(b):
    lo, hi = pct_text(b[0]), pct_text(b[1])
    if lo == hi:
        return lo
    if lo.endswith("%") and hi.endswith("%") and not lo.startswith(("under", "over")) and \
            not hi.startswith(("under", "over")):
        return "%s-%s" % (lo[:-1], hi)
    return "%s to %s" % (lo, hi)


# ------------------------------------------------------------------ the odds block

def _thresholds_for(key, thresholds):
    g = GRID[key]
    if thresholds is None:
        return list(g["touch"]), list(g["close"])
    if isinstance(thresholds, dict):
        v = thresholds.get(key)
        if v is None:
            return list(g["touch"]), list(g["close"])
        if isinstance(v, dict):
            return list(v.get("touch", g["touch"])), list(v.get("close", g["close"]))
        return list(v), list(v)
    return list(thresholds), list(thresholds)


def _clean(xs):
    out = []
    for x in xs:
        try:
            x = float(x)
        except (TypeError, ValueError):
            raise ValueError("threshold %r is not a number" % (x,))
        if not (0 <= x < 100) or math.isnan(x):
            raise ValueError("threshold %r must be between 0 and 100 (percent)" % (x,))
        out.append(int(x) if x == int(x) else x)
    return sorted(set(out))


def _events_inside(events, as_of, sessions):
    """Results / board meetings (data.corporate_events rows) dated within the next `sessions` sessions."""
    if not events or not as_of:
        return []
    try:
        d0 = dt.date.fromisoformat(as_of)
        end = market.add_trading_days(market.next_trading_day(d0), sessions - 1)
    except Exception:  # noqa: BLE001 - calendar outside the known years
        return []
    out = []
    for e in events:
        try:
            d = dt.date.fromisoformat(str(e.get("date"))[:10])
        except (ValueError, AttributeError, TypeError):
            continue
        if d0 < d <= end:
            out.append(e)
    return out


def _event_warnings(events, as_of, hz):
    """One warning per known event inside a tabulated horizon, naming the shortest one that holds it."""
    out = []
    seen = set()
    for key, n, lab in sorted(hz, key=lambda h: h[1]):
        for e in _events_inside(events, as_of, n):
            ident = (str(e.get("date"))[:10], e.get("purpose"), e.get("type"))
            if ident in seen:
                continue
            seen.add(ident)
            what = _cap(str(e.get("purpose") or e.get("type") or "a corporate event").replace("_", " ")).rstrip(".")
            when = dt.date.fromisoformat(ident[0]).strftime("%d-%b-%Y")
            longer = "" if n == max(h[1] for h in hz) else " (and the longer horizons)"
            out.append("%s on %s falls inside %s%s: the odds do not model this known event, so treat them as "
                       "rougher than usual." % (what, when, lab, longer))
    return out


def _unavailable(reason, notes=None):
    return {"available": False, "reason": reason, "method": METHOD, "notes": list(notes or []) + [EVIDENCE_NOTE]}


def odds(series, *, horizons=("1d", "1w", "2w", "1m", "3m"), thresholds=None, query=None, name=None,
         events=None, tables=None):
    """The DESIGN §10.3 "odds" block for a daily Series (method V).

    Bad or short data never raises: the block comes back {"available": False, "reason": ...}, and a bad
    `query` gives "query": {"error": ...}. Malformed `thresholds` (a caller bug) raise ValueError.

    horizons    keys (or session counts) to tabulate, in the order given
    thresholds  None = the method-doc grid; a list = these percents for every horizon and kind; a
                dict {"1w": [..]} or {"1w": {"touch": [..], "close": [..]}} per horizon
    query       {"pct": 5, "horizon": "1w"} -> adds "query" (the user's own question, answered exactly)
    name        the company name for the headline sentence (default: the bare NSE code)
    events      data.corporate_events(symbol) rows: a result date inside a horizon adds a warning
    """
    try:
        t = tables or load_tables()
    except OddsError as e:
        return _unavailable(str(e))
    try:
        info = atr_now(series)
    except OddsError as e:
        return _unavailable(str(e))
    a = info["atr_pct"]
    c0 = info["close"]
    try:
        hz = [_hz(h) for h in (horizons or ())]
    except OddsError as e:
        return _unavailable(str(e))
    seen = set()
    hz = [h for h in hz if not (h[0] in seen or seen.add(h[0]))]
    src = t.get("source") or {}
    cal = t.get("calibration") or {}
    warnings = []
    notes = []
    if info["bars"] < SETTLED_BARS:
        warnings.append("New listing: only %d daily bars, so its volatility may not be settled yet." % info["bars"])
    if info["dropped_forming_bar"]:
        notes.append("Measured from the last completed close (%s); today's bar is still forming." % info["as_of"])
    sym = getattr(series, "symbol", None) or ""
    who = name or (sym[:-3] if sym.endswith(".NS") else sym) or "this stock"

    out = {
        "available": True,
        "method": METHOD,
        "symbol": sym or None,
        "as_of": info["as_of"],
        "close": round(c0, 2),
        "atr_pct": round(a, 2),
        "bars": info["bars"],
        "horizons": [{"key": k, "sessions": n, "label": lab, "cases": t["tables"][str(n)]["up"]["n"]}
                     for k, n, lab in hz],
        "touch_up": {}, "close_up": {}, "touch_down": {},
        "confidence_upside": {}, "confidence_downside": {},
        "direction": {},
        "cases": {},
    }
    for key, n, lab in hz:
        touch_x, close_x = _thresholds_for(key, thresholds)
        touch_x, close_x = _clean(touch_x), _clean(close_x)
        tu, td, tc = t["tables"][str(n)]["up"], t["tables"][str(n)]["down"], t["tables"][str(n)]["close"]
        lv = t["levels"]
        out["cases"][key] = tu["n"]
        rows_u, rows_d, rows_c = [], [], []
        for x in touch_x:
            p = survival(tu["q"], lv, x / a)
            rows_u.append({"pct": x, "p": round(p, 4), "band": band("up", n, x, p, tables=t),
                           "price": round(c0 * (1 + x / 100.0), 2)})
            p = survival(td["q"], lv, x / a)
            rows_d.append({"pct": x, "p": round(p, 4), "band": band("down", n, x, p, tables=t),
                           "price": round(c0 * (1 - x / 100.0), 2)})
        for x in close_x:
            p = survival(tc["q"], lv, x / a)
            rows_c.append({"pct": x, "p": round(p, 4), "band": band("close", n, x, p, tables=t),
                           "price": round(c0 * (1 + x / 100.0), 2)})
        out["touch_up"][key] = rows_u
        out["touch_down"][key] = rows_d
        out["close_up"][key] = rows_c
        out["confidence_upside"][key] = {str(c): round(a * quantile(tu["q"], lv, 1 - c / 100.0), 2)
                                         for c in CONFIDENCE}
        out["confidence_downside"][key] = {str(c): round(a * quantile(td["q"], lv, 1 - c / 100.0), 2)
                                           for c in CONFIDENCE}
        # "... and 1 in 2 dipped at least -D50% along the way" (method doc §5.4) beside the upside levels
        out["confidence_upside"][key]["dip_50"] = out["confidence_downside"][key]["50"]
        out["direction"][key] = round(survival(tc["q"], lv, 0.0), 3)     # P(close after H >= C0)

    warnings.extend(_event_warnings(events, info["as_of"], hz))
    if query is not None:
        out["query"] = _query(query, a, c0, who, t, cal, src)

    out["base_rate"] = _base_block(t)
    out["calibration"] = _cal_block(cal, src)
    stocks = src.get("stocks")
    years = _years(src)
    n1w = t["tables"]["5"]["up"]["n"]
    notes.insert(0, "Method: the move is measured in units of the stock's daily range (ATR 14, about %s%% a day) "
                    "and read against %s past windows per horizon from %s NSE stocks (%s). A frequency from the "
                    "past, not a forecast." % (_lvl(a), _cases(n1w), stocks, years))
    notes.append(EVIDENCE_NOTE)
    if any(k == "3m" for k, _n, _l in hz) or (out.get("query") or {}).get("horizon") == "3m":
        notes.append(SURVIVORSHIP_NOTE)
    out["notes"] = notes
    out["warnings"] = warnings
    return out


def _years(src):
    a, b = (src.get("first_window") or "")[:4], (src.get("last_window") or "")[:4]
    return "%s-%s" % (a, b) if a and b else "history"


def _base_block(t):
    br = t.get("base_rate") or {}
    if not br.get("tables"):
        return None
    p5 = base_rate("up", 5, "1w", tables=t)
    u80 = _base_quantile("up", "1w", 0.2, tables=t)
    c0 = base_rate("close", 0, "1w", tables=t)
    return {
        "label": br.get("label", "a typical NIFTY 50 stock"),
        "period": br.get("period"),
        "stocks": br.get("stocks"),
        "median_atr_pct": br.get("median_atr_pct"),
        "touch_5pct_1w": round(p5, 3) if p5 is not None else None,
        "upside_80_1w": round(u80, 2) if u80 is not None else None,
        "close_up_0_1w": round(c0, 3) if c0 is not None else None,
        "text": "%s: %s for +5%% within a week." % (_cap(br.get("label", "a typical NIFTY 50 stock")), about(p5)),
    }


def _cal_block(cal, src):
    if not cal:
        return None
    out = {
        "brier_skill_pct": dict(cal.get("brier_skill_pct") or {}),
        "years": cal.get("years"),
        "stocks": cal.get("stocks"),
        "protocol": cal.get("protocol"),
    }
    if cal.get("note"):
        out["note"] = cal["note"]
    cov = (cal.get("coverage") or {}).get("5") or {}
    if cov:
        out["coverage_1w"] = {c: v.get("hit") for c, v in cov.items()}
    return out


def _query(query, a, c0, who, t, cal, src):
    try:
        pct = float(query.get("pct"))
    except (TypeError, ValueError, AttributeError):
        return {"error": "the target must be a percent, e.g. 5"}
    if math.isnan(pct) or not (0 < pct < 100):
        return {"error": "the target must be a rise between 0% and 100%"}
    try:
        key, n, lab = _hz(query.get("horizon", "1w"))
    except OddsError as e:
        return {"error": str(e)}
    pct_out = int(pct) if pct == int(pct) else round(pct, 2)
    lv = t["levels"]
    T = t["tables"][str(n)]
    k = pct / a
    pt = survival(T["up"]["q"], lv, k)
    pc = survival(T["close"]["q"], lv, k)
    pd = survival(T["down"]["q"], lv, k)
    b = band("up", n, pct, pt, tables=t)
    price = c0 * (1 + pct / 100.0)
    x80, x50, x20 = (a * quantile(T["up"]["q"], lv, 1 - c / 100.0) for c in CONFIDENCE)
    d50 = a * quantile(T["down"]["q"], lv, 0.5)
    pu = survival(T["close"]["q"], lv, 0.0)
    br = base_rate("up", pct, n, tables=t)
    xs = _fmt_pct(pct)
    out = {
        "pct": pct_out, "horizon": key, "sessions": n, "label": lab,
        "price": round(price, 2), "k": round(k, 3),
        "p_touch": round(pt, 4), "p_close": round(pc, 4), "p_dip": round(pd, 4),
        "band": b, "cases": T["up"]["n"],
        "text": "%s chance of touching +%s%% (%s) within %s; %s of closing %s at or above it." % (
            _cap(about(pt)), xs, market.format_inr(price), lab, about(pc), _END_PHRASE[key]),
        "headline": ("Stocks moving like %s does now (about %s%% a day) traded at least +%s%% higher within %s in "
                     "%s of %s past cases." % (who, _lvl(a), xs, lab, pct_text(pt), _cases(T["up"]["n"]))),
        "confidence_row": ("4 in 5 similar cases reached at least +%s%% · 1 in 2 reached +%s%% · 1 in 5 "
                           "reached +%s%% · and 1 in 2 dipped at least −%s%% along the way."
                           % (_lvl(x80), _lvl(x50), _lvl(x20), _lvl(d50))),
        "direction": ("Ending %s higher: %s, close to a coin flip. None of the methods we tested could call the "
                      "direction better than that." % (_END_PHRASE[key], about(pu))),
        "base_rate": None,
    }
    if b:
        out["came_true"] = "Forecasts like this came true %s of the time (%s, %s NSE stocks)." % (
            _range_text(b), cal.get("years") or _years(src), cal.get("stocks") or src.get("stocks"))
    if br is not None:
        label = (t.get("base_rate") or {}).get("label", "a typical NIFTY 50 stock")
        out["base_rate"] = {"label": label, "p_touch": round(br, 3),
                            "text": "%s: %s for +%s%% within %s." % (_cap(label), about(br), xs, lab)}
    if pt < 0.20:
        out["stretch"] = ("+%s%% in %s is a stretch for this stock: it happened in %s of similar cases. About +%s%% "
                          "is a 50/50 move." % (xs, lab, about(pt), _lvl(x50)))
    if n <= 5 and pct >= 5:
        out["warning"] = BIG_MOVE_WARNING
    if n == 63:
        out["note"] = SURVIVORSHIP_NOTE
    return out
