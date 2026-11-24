"""IST clock, NSE cash-market calendar, sessions and tick sizes (DESIGN.md §3, §4.2).

Clock
  now_ist() honours $NSETRADER_NOW ("YYYY-MM-DD HH:MM" in IST; "YYYY-MM-DDTHH:MM[:SS]" and a bare
  "YYYY-MM-DD" (= 09:00 IST) are accepted too). Everything here is IST (UTC+05:30, no DST); naive
  datetimes passed in are taken to be IST.

Session (NSE CM): open 09:15, close 15:30, opening range 09:15-09:30, entries 09:30-14:30, every day
  trade flat by flat_by(session date): 15:05 for session dates from CAS_START (2026-08-03) up to and
  excluding CAS_REVISED (2026-12-07), and 15:15 otherwise (DESIGN §3: while the first closing-auction
  rules ran, stocks with derivatives stopped continuous trading at 15:15 and brokers squared MIS off
  from 15:05; before 2026-08-03 there was no closing auction and the usual 15:15 applied). From
  CAS_REVISED every stock trades continuously to 15:30 again.
  continuous_end(d, fo) gives the last moment of continuous trading. Windows are half-open: the session is open for 09:15 <= t < 15:30 and new
  entries are allowed for 09:30 <= t < 14:30, so at exactly 14:30 the window is shut and at 15:30 the
  state is "closed". session_slots(5) gives the 75 five-minute bar starts 09:15 ... 15:25.

Calendar
  A trading day is Monday-Friday and not in the NSE CM holiday list. The list is the bundled
  nsetrader/data/nse_holidays.json (official 2026 list from NSE, fetched 2026-11-24) with
  .cache/nse_holidays.json (written by refresh_holidays()) merged over it year by year. A year is
  "known" when it has a key in "years". For an unknown year (e.g. 2027 today) weekdays are trading
  days and session_status() adds the warning "NSE has not published the <year> holiday list yet".
  Diwali Laxmi Pujan carries "muhurat": true (NSE marks it with "*"): the special evening session is
  treated as closed for these strategies.

  refresh_holidays() GETs https://www.nseindia.com/api/holiday-master?type=trading through the NSE
  cookie session (verified 2026-11-24: it answers 200 via a 301 to www.nseindia.in; the payload has
  one list per segment, "CM" is the cash market, rows like {"tradingDate": "15-Jan-2026",
  "weekDay": "Thursday", "description": "...", ...}) and writes .cache/nse_holidays.json.

  add_trading_days(d, n): when d is a trading day it is day 0, so n >= 1 is the n-th trading day
  after d; when d is not a trading day, n >= 1 is still the n-th trading day after d and n == 0 rolls
  forward to the next trading day. Negative n counts backwards. trading_days_between(a, b) counts the
  trading days in (a, b] (negative when b < a).

Tick size
  NSE fixes a stock's tick for a whole month from the close on the last trading day of the previous
  month (tick_sizes.json note 2), so a stock that crossed a band edge since then keeps last month's
  tick. tick_size(price, ref_close=None) / round_to_tick(..., ref_close=None) take that month-end close
  as ref_close and then use the LARGER of the two ticks (the ticks nest, so a price on the coarser grid
  is always valid, also when the reference is an adjusted close). Inside `with tick_reference(close):`
  every call in that thread uses `close` as ref_close (the picker wraps each stock's setups and plan in
  it); month_end_close(series, d) finds the reference in a daily Series. Without a reference the tick
  comes from the price alone (the old behaviour).
  tick_size(price) reads nsetrader/data/tick_sizes.json (written by the research step) when it exists:
  {"default": 0.05, "bands": [{"max_price": 250, "tick": 0.01}, {"max_price": null, "tick": 0.05}]};
  bands are checked in order, max_price is exclusive, null is no upper bound, an empty list means
  "default" for every price. Without the file (or with a malformed one) every price ticks at Rs 0.05.
  The file is re-read when its mtime changes (checked at most every 5 s).
  round_to_tick() works in Decimal (after quantizing the input to 1e-6 so float noise such as
  0.30000000000000004 cannot push a price over a tick); long entries round "up", stops and targets
  "down". If rounding crosses into a band with another tick, it is rounded again with that tick.

format_inr(1234567.5) -> "₹12,34,567.50" (Indian digit grouping) is here so every module shows money
the same way.
"""

import contextlib
import datetime
import json
import os
import threading
import time as _time
from datetime import date, time, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, ROUND_HALF_EVEN

from nsetrader import DATA_DIR

__all__ = ["IST", "OPEN", "CLOSE", "ORB_END", "ENTRY_START", "ENTRY_END", "FLAT_BY", "now_ist", "to_ist",
           "as_ist", "parse_now", "holidays", "refresh_holidays", "known_years", "holiday_name",
           "is_trading_day", "flat_by", "continuous_end", "next_trading_day", "prev_trading_day", "add_trading_days",
           "trading_days_between", "trading_days", "session_slots", "session_status", "session_open",
           "session_close", "last_completed_session", "holiday_warning", "tick_size", "round_to_tick",
           "tick_reference", "month_end_close", "format_inr", "format_indian"]

IST = datetime.timezone(timedelta(hours=5, minutes=30), "IST")
OPEN = time(9, 15)
CLOSE = time(15, 30)
ORB_END = time(9, 30)
ENTRY_START = time(9, 30)
ENTRY_END = time(14, 30)
FLAT_BY = time(15, 15)
FLAT_BY_CAS = time(15, 5)          # session dates in [CAS_START, CAS_REVISED)
CAS_START = date(2026, 8, 3)       # closing auction session live (SEBI 16-Jan-2026, NSE press release 3-Aug-2026)
CAS_REVISED = date(2026, 12, 7)    # continuous trading to 15:30 for every stock again (NSE/CMTR/77355)
CAS_CUTOFF = time(15, 15)          # continuous trading ends here for stocks with derivatives in between

HOLIDAYS_FILE = os.path.join(DATA_DIR, "nse_holidays.json")
TICK_FILE = os.path.join(DATA_DIR, "tick_sizes.json")
DEFAULT_TICK = 0.05
HOLIDAY_API = "https://www.nseindia.com/api/holiday-master?type=trading"
HOLIDAY_SOURCE = HOLIDAY_API + " (CM)"
_MAX_SCAN_DAYS = 3700


# ------------------------------------------------------------------ clock

def parse_now(text):
    """'YYYY-MM-DD HH:MM' (IST) -> aware datetime. Also 'YYYY-MM-DDTHH:MM[:SS]' and 'YYYY-MM-DD'."""
    s = str(text).strip().replace("T", " ")
    if s.endswith("IST"):
        s = s[:-3].strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d":
            dt = dt.replace(hour=9, minute=0)
        return dt.replace(tzinfo=IST)
    try:
        dt = datetime.datetime.fromisoformat(s)
        return as_ist(dt)
    except ValueError:
        raise ValueError("NSETRADER_NOW must look like 'YYYY-MM-DD HH:MM' (IST), not %r" % text)


def now_ist():
    """The current time in IST, or $NSETRADER_NOW when set."""
    env = os.environ.get("NSETRADER_NOW")
    if env and env.strip():
        return parse_now(env)
    return datetime.datetime.now(IST)


def to_ist(epoch_s):
    return datetime.datetime.fromtimestamp(int(epoch_s), IST)


def as_ist(dt):
    """Aware datetime in IST. A naive datetime is taken to be IST already."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _as_date(d):
    if isinstance(d, datetime.datetime):
        return as_ist(d).date()
    if isinstance(d, date):
        return d
    if isinstance(d, str):
        return date.fromisoformat(d.strip()[:10])
    raise TypeError("expected a date, got %r" % (d,))


def flat_by(d):
    """The latest time a day trade may stay open on session date d: 15:05 while the first closing-auction
    rules ran (CAS_START 2026-08-03 <= d < CAS_REVISED 2026-12-07), else 15:15."""
    return FLAT_BY_CAS if CAS_START <= _as_date(d) < CAS_REVISED else FLAT_BY


def continuous_end(d, fo=True):
    """When continuous trading ends on d: 15:15 for a stock with derivatives (fo) while the first CAS
    rules applied (CAS_START <= d < CAS_REVISED), else 15:30."""
    d = _as_date(d)
    if fo and CAS_START <= d < CAS_REVISED:
        return CAS_CUTOFF
    return CLOSE


def session_open(d):
    return datetime.datetime.combine(_as_date(d), OPEN, IST)


def session_close(d):
    return datetime.datetime.combine(_as_date(d), CLOSE, IST)


# ------------------------------------------------------------------ holidays

_HOL_LOCK = threading.RLock()
_HOL = None


def _cache_file():
    from nsetrader import net
    return net.cache_path("nse_holidays.json")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _load():
    global _HOL
    with _HOL_LOCK:
        if _HOL is not None:
            return _HOL
        bundled = _read_json(HOLIDAYS_FILE) or {}
        cache = None
        try:
            p = _cache_file()
            if os.path.exists(p):
                cache = _read_json(p)
        except OSError:
            cache = None
        years = {}
        sources = {}
        for label, doc in (("bundled", bundled), ("cache", cache)):
            if not isinstance(doc, dict):
                continue
            for y, items in (doc.get("years") or {}).items():
                try:
                    yi = int(y)
                except ValueError:
                    continue
                if isinstance(items, list):
                    years[yi] = items
                    sources[yi] = label
        by_date, muhurat = {}, set()
        for yi, items in years.items():
            for e in items:
                try:
                    d = date.fromisoformat(str(e["date"])[:10])
                except (KeyError, ValueError, TypeError):
                    continue
                by_date[d] = str(e.get("name") or "Holiday")
                if e.get("muhurat"):
                    muhurat.add(d)
        _HOL = {"by_date": by_date, "years": set(years), "muhurat": muhurat, "sources": sources,
                "fetched": (cache or {}).get("fetched") or bundled.get("fetched")}
        return _HOL


def reload_holidays():
    """Drop the in-memory calendar so the next call re-reads the files."""
    global _HOL
    with _HOL_LOCK:
        _HOL = None


def holidays(year=None):
    """{date: name} for `year`, or for every known year when year is None."""
    by = _load()["by_date"]
    if year is None:
        return dict(sorted(by.items()))
    y = int(year)
    return {d: n for d, n in sorted(by.items()) if d.year == y}


def known_years():
    return set(_load()["years"])


def holiday_name(d):
    return _load()["by_date"].get(_as_date(d))


def is_muhurat(d):
    return _as_date(d) in _load()["muhurat"]


def holiday_warning(year):
    """The warning for a year without an official list, else None."""
    y = int(year)
    if y in known_years():
        return None
    return "NSE has not published the %d holiday list yet" % y


def is_trading_day(d):
    d = _as_date(d)
    return d.weekday() < 5 and d not in _load()["by_date"]


def next_trading_day(d, n=1):
    """The n-th trading day strictly after d."""
    d = _as_date(d)
    if n < 1:
        raise ValueError("n must be >= 1")
    count = 0
    for _ in range(_MAX_SCAN_DAYS * max(1, n)):
        d += timedelta(days=1)
        if is_trading_day(d):
            count += 1
            if count == n:
                return d
    raise RuntimeError("no trading day found")  # pragma: no cover


def prev_trading_day(d, n=1):
    """The n-th trading day strictly before d."""
    d = _as_date(d)
    if n < 1:
        raise ValueError("n must be >= 1")
    count = 0
    for _ in range(_MAX_SCAN_DAYS * max(1, n)):
        d -= timedelta(days=1)
        if is_trading_day(d):
            count += 1
            if count == n:
                return d
    raise RuntimeError("no trading day found")  # pragma: no cover


def add_trading_days(d, n):
    """d is day 0 when it is a trading day; see the module docstring for the other cases."""
    d = _as_date(d)
    n = int(n)
    if n == 0:
        return d if is_trading_day(d) else next_trading_day(d)
    if n > 0:
        return next_trading_day(d, n)
    return prev_trading_day(d, -n)


def trading_days_between(a, b):
    """Number of trading days in (a, b]; negative when b < a."""
    a, b = _as_date(a), _as_date(b)
    if b == a:
        return 0
    sign = 1
    if b < a:
        a, b, sign = b, a, -1
    n = 0
    d = a
    while d < b:
        d += timedelta(days=1)
        if is_trading_day(d):
            n += 1
    return sign * n


def trading_days(a, b):
    """List of trading days in [a, b]."""
    a, b = _as_date(a), _as_date(b)
    out = []
    d = a
    while d <= b:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def last_completed_session(now=None):
    """The most recent session that has closed as of `now`."""
    now = as_ist(now) if now is not None else now_ist()
    d = now.date()
    if is_trading_day(d) and now.time() >= CLOSE:
        return d
    return prev_trading_day(d)


def parse_holiday_master(payload, segment="CM"):
    """NSE holiday-master JSON -> {"2026": [{"date","name"[,"muhurat"]}, ...]} for one segment."""
    rows = (payload or {}).get(segment) if isinstance(payload, dict) else None
    if not rows:
        raise ValueError("the holiday list has no %r segment" % segment)
    years = {}
    for r in rows:
        try:
            d = datetime.datetime.strptime(str(r["tradingDate"]).strip(), "%d-%b-%Y").date()
        except (KeyError, ValueError):
            continue
        raw = str(r.get("description") or "Holiday").strip()
        e = {"date": d.isoformat(), "name": raw.rstrip("*").strip() or "Holiday"}
        if raw.endswith("*"):
            e["muhurat"] = True
        years.setdefault(str(d.year), []).append(e)
    for y in years:
        years[y].sort(key=lambda e: e["date"])
    if not years:
        raise ValueError("the holiday list had no readable dates")
    return years


def refresh_holidays():
    """Fetch NSE's holiday list, write .cache/nse_holidays.json (merged over the bundled file when
    read) and return a summary {"source","fetched","path","years": {year: count},"known_years",
    "added","removed"}."""
    from nsetrader import net
    before = holidays()
    payload = net.fetch_json(HOLIDAY_API, session=net.nse_session())
    years = parse_holiday_master(payload, "CM")
    doc = {"source": HOLIDAY_SOURCE, "fetched": now_ist().date().isoformat(), "years": years}
    path = _cache_file()
    net.write_atomic(path, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    reload_holidays()
    after = holidays()
    added = sorted(d.isoformat() for d in set(after) - set(before))
    removed = sorted(d.isoformat() for d in set(before) - set(after))
    return {"source": HOLIDAY_SOURCE, "fetched": doc["fetched"], "path": path,
            "years": {y: len(v) for y, v in sorted(years.items())},
            "known_years": sorted(known_years()), "added": added, "removed": removed}


# ------------------------------------------------------------------ sessions

def session_slots(interval_min=5):
    """Bar start times of a full session: 09:15, 09:20, ... 15:25 for 5-minute bars (75)."""
    step = int(interval_min)
    if step <= 0:
        raise ValueError("interval_min must be positive")
    out = []
    m = OPEN.hour * 60 + OPEN.minute
    end = CLOSE.hour * 60 + CLOSE.minute
    while m < end:
        out.append(time(m // 60, m % 60))
        m += step
    return out


def _iso(dt):
    return as_ist(dt).replace(microsecond=0).isoformat()


def session_status(now=None):
    """The market state for `now` (default now_ist()); shape in DESIGN.md §4.2. "flat_by" and
    "minutes_to_flat_by" use flat_by(today). Extra keys: "last_session_date" (the last session that
    has closed) and "timezone"."""
    now = as_ist(now) if now is not None else now_ist()
    d, t = now.date(), now.time()
    hol = holiday_name(d)
    if d.weekday() >= 5:
        state = "weekend"
    elif hol:
        state = "holiday"
    elif t < OPEN:
        state = "pre_open"
    elif t < CLOSE:
        state = "open"
    else:
        state = "closed"
    is_open = state == "open"
    minutes_to_flat_by = None
    fb = flat_by(d)
    if is_open:
        flat = datetime.datetime.combine(d, fb, IST)
        minutes_to_flat_by = max(0, int((flat - now).total_seconds() // 60))
    if state == "pre_open":
        nxt = session_open(d)
    else:
        nxt = session_open(next_trading_day(d))
    warnings = []
    for y in sorted({d.year, nxt.year}):
        w = holiday_warning(y)
        if w:
            warnings.append(w)
    if hol and is_muhurat(d):
        warnings.append("%s has a Muhurat trading evening session; these strategies treat the day as "
                        "closed" % hol)
    ky = known_years()
    return {
        "now": _iso(now),
        "date": d.isoformat(),
        "state": state,
        "holiday_name": hol,
        "open": OPEN.strftime("%H:%M"),
        "close": CLOSE.strftime("%H:%M"),
        "flat_by": fb.strftime("%H:%M"),
        "entry_window": [ENTRY_START.strftime("%H:%M"), ENTRY_END.strftime("%H:%M")],
        "in_entry_window": bool(is_open and ENTRY_START <= t < ENTRY_END),
        "minutes_to_flat_by": minutes_to_flat_by,
        "next_open": _iso(nxt),
        "next_session_date": nxt.date().isoformat(),
        "last_session_date": last_completed_session(now).isoformat(),
        "holidays_known_through": ("%d-12-31" % max(ky)) if ky else None,
        "timezone": "IST (UTC+05:30)",
        "warnings": warnings,
    }


# ------------------------------------------------------------------ tick size

_TICK_LOCK = threading.Lock()
_TICK = {"path": TICK_FILE, "mtime": None, "checked": 0.0, "table": None}


def _parse_tick_table(doc):
    default = Decimal(str(doc.get("default", DEFAULT_TICK)))
    if default <= 0:
        raise ValueError("default tick must be positive")
    bands = []
    for b in doc.get("bands") or []:
        tick = Decimal(str(b["tick"]))
        if tick <= 0:
            raise ValueError("tick must be positive")
        mp = b.get("max_price")
        bands.append((None if mp is None else Decimal(str(mp)), tick))
    return {"default": default, "bands": bands}


def load_tick_sizes(path=None):
    """Parse a tick_sizes.json; returns {"default": Decimal, "bands": [(max_price|None, tick)],
    "source": path|None}. Missing or malformed -> flat DEFAULT_TICK."""
    path = path or _TICK["path"]
    doc = _read_json(path) if path and os.path.exists(path) else None
    if doc is None:
        return {"default": Decimal(str(DEFAULT_TICK)), "bands": [], "source": None}
    try:
        table = _parse_tick_table(doc)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return {"default": Decimal(str(DEFAULT_TICK)), "bands": [], "source": None, "error": "malformed"}
    table["source"] = path
    return table


def reload_tick_sizes(path=None):
    """Force a re-read (optionally from another file, for tests). Returns the table."""
    with _TICK_LOCK:
        if path is not None:
            _TICK["path"] = path
        _TICK["table"] = None
        _TICK["mtime"] = None
        _TICK["checked"] = 0.0
    return _tick_table()


def _tick_table():
    with _TICK_LOCK:
        now = _time.monotonic()
        if _TICK["table"] is not None and now - _TICK["checked"] < 5.0:
            return _TICK["table"]
        _TICK["checked"] = now
        try:
            mtime = os.path.getmtime(_TICK["path"])
        except OSError:
            mtime = None
        if _TICK["table"] is None or mtime != _TICK["mtime"]:
            _TICK["table"] = load_tick_sizes(_TICK["path"])
            _TICK["mtime"] = mtime
        return _TICK["table"]


def _band_tick(price):
    table = _tick_table()
    p = Decimal(str(price))
    for maxp, tick in table["bands"]:
        if maxp is None or p < maxp:
            return tick
    return table["default"]


_TICK_REF = threading.local()


def _ref(ref_close):
    if ref_close is None:
        ref_close = getattr(_TICK_REF, "value", None)
    try:
        ref = float(ref_close) if ref_close is not None else None
    except (TypeError, ValueError):
        return None
    return ref if ref is not None and ref > 0 else None


def _tick_dec(price, ref_close=None):
    """The band tick of `price`, or the larger of it and the reference close's tick."""
    tk = _band_tick(price)
    ref = _ref(ref_close)
    if ref is not None:
        tk = max(tk, _band_tick(ref))
    return tk


@contextlib.contextmanager
def tick_reference(ref_close):
    """Within the block, tick_size() and round_to_tick() in this thread use `ref_close` (the stock's
    close on the last trading day of the previous month) as their reference; None clears it."""
    old = getattr(_TICK_REF, "value", None)
    _TICK_REF.value = ref_close
    try:
        yield
    finally:
        _TICK_REF.value = old


def month_end_close(series, d):
    """The close of the last daily bar of the month before `d`'s month (NSE's monthly tick reference),
    or None when the series has no bar in that month. `series` needs len(), .date(i) and .c."""
    if series is None:
        return None
    d = _as_date(d)
    first = d.replace(day=1)
    prev_first = (first - timedelta(days=1)).replace(day=1)
    for i in range(len(series) - 1, -1, -1):
        bd = series.date(i)
        if bd >= first:
            continue
        if bd < prev_first:
            return None
        c = series.c[i]
        return float(c) if c else None
    return None


def tick_size(price, ref_close=None):
    """The NSE tick for `price` (Rs); with a month-end reference close, the larger of the two ticks."""
    return float(_tick_dec(price, ref_close))


_ROUNDING = {"up": ROUND_CEILING, "down": ROUND_FLOOR, "nearest": ROUND_HALF_UP}


def round_to_tick(price, mode="nearest", tick=None, ref_close=None):
    """Round to the tick: mode "nearest" | "up" | "down". Decimal arithmetic, no float drift.
    ref_close (or an enclosing tick_reference) makes the tick the larger of the price's and the
    reference close's (see the module docstring)."""
    if mode not in _ROUNDING:
        raise ValueError("mode must be 'nearest', 'up' or 'down'")
    p = Decimal(str(price)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    if p < 0:
        raise ValueError("price must not be negative")
    tk = Decimal(str(tick)) if tick is not None else _tick_dec(p, ref_close)
    r = (p / tk).to_integral_value(rounding=_ROUNDING[mode]) * tk
    if tick is None:
        tk2 = _tick_dec(r, ref_close)
        if tk2 != tk:
            r = (r / tk2).to_integral_value(rounding=_ROUNDING[mode]) * tk2
    return float(r)


# ------------------------------------------------------------------ money

def format_indian(value, decimals=2):
    """1234567.5 -> "12,34,567.50" (Indian digit grouping)."""
    q = Decimal(str(value)).quantize(Decimal(1).scaleb(-decimals) if decimals > 0 else Decimal(1),
                                     rounding=ROUND_HALF_UP)
    neg = q < 0
    s = format(abs(q), "f")
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    out = whole + ("." + frac if decimals > 0 else "")
    return ("-" if neg else "") + out


def format_inr(value, decimals=2):
    """1234567.5 -> "₹12,34,567.50"; negatives as "-₹500.00"."""
    s = format_indian(value, decimals)
    if s.startswith("-"):
        return "-₹" + s[1:]
    return "₹" + s
