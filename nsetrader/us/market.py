"""US market rules for nsetrader.us: the New York clock, the NYSE calendar, sessions and dollars.

Nothing here touches the NSE rules in nsetrader.market; NSE modules never import this package.

    ET                  America/New_York (zoneinfo; a built-in US DST rule when the tz database is missing)
    IST                 UTC+05:30, used only to show times next to ET (the user is in India)
    OPEN, CLOSE         09:30 and 16:00 ET, the NYSE regular (core) session
    EARLY_CLOSE         13:00 ET (day after Thanksgiving, Christmas Eve, some July 3rds)
    now_et(now=None)    the current time in ET; `now` may be an aware datetime, a naive ET datetime or
                        "YYYY-MM-DD HH:MM" (ET); $NSETRADER_US_NOW pins it for demos and tests
    as_et(dt), to_ist(dt), parse_now(text)
    holidays(year=None) -> {date: name};  early_closes(year=None) -> {date: (time, name)}
    known_years() -> set[int];  calendar_warning(d) -> str | None
    is_trading_day(d), session(d) -> (open, close) | None (times in ET)
    next_trading_day(d), prev_trading_day(d), add_trading_days(d, n), trading_days(a, b)
    last_completed_session(now=None) -> date   the latest session whose close has passed
    market_status(now=None) -> dict            open / closed / holiday, with ET and IST times
    format_usd(x, decimals=2) -> "$1,234.56";  format_et_ist(dt) -> "Tue 1 Dec 09:30 ET (20:00 IST)"

Calendar: nsetrader/us/data/nyse_calendar.json, NYSE's published holidays and 13:00 early closes for
2026-2028 (read from https://www.nyse.com/markets/hours-calendars on 2026-12-01). A year outside it
counts every weekday as a session, and calendar_warning() says so.
"""

import datetime as _dt
import json
import os
import re
import threading
from datetime import date, time, timedelta

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CALENDAR_FILE = os.path.join(DATA_DIR, "nyse_calendar.json")

OPEN = time(9, 30)
CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30), "IST")

__all__ = ["ET", "IST", "OPEN", "CLOSE", "EARLY_CLOSE", "now_et", "as_et", "to_ist", "parse_now",
           "holidays", "early_closes", "known_years", "calendar_warning", "is_trading_day", "session",
           "next_trading_day", "prev_trading_day", "add_trading_days", "trading_days",
           "last_completed_session", "market_status", "format_usd", "format_et_ist", "format_date"]


# ------------------------------------------------------------------ the New York clock

def _nth_sunday(year, month, n):
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


class _USEastern(_dt.tzinfo):
    """US Eastern time by the 2007 rule (DST from the 2nd Sunday of March 02:00 to the 1st Sunday of
    November 02:00), for a Python whose zoneinfo has no tz database (some slim containers)."""

    _STD = timedelta(hours=-5)
    _DST = timedelta(hours=-4)

    def _dst_utc_bounds(self, year):
        start = _dt.datetime.combine(_nth_sunday(year, 3, 2), time(7, 0))   # 02:00 EST = 07:00 UTC
        end = _dt.datetime.combine(_nth_sunday(year, 11, 1), time(6, 0))    # 02:00 EDT = 06:00 UTC
        return start, end

    def _is_dst_local(self, dt):
        naive = dt.replace(tzinfo=None)
        start = _dt.datetime.combine(_nth_sunday(dt.year, 3, 2), time(2, 0))
        end = _dt.datetime.combine(_nth_sunday(dt.year, 11, 1), time(1, 0))
        if start <= naive < end:
            return True
        if end <= naive < end + timedelta(hours=1):     # the repeated hour: fold 0 is still DST
            return not getattr(dt, "fold", 0)
        return False

    def utcoffset(self, dt):
        return self._DST if self._is_dst_local(dt) else self._STD

    def dst(self, dt):
        return timedelta(hours=1) if self._is_dst_local(dt) else timedelta(0)

    def tzname(self, dt):
        return "EDT" if self._is_dst_local(dt) else "EST"

    def fromutc(self, dt):
        naive = dt.replace(tzinfo=None)
        start, end = self._dst_utc_bounds(naive.year)
        if start <= naive < end:
            local = naive + self._DST
            fold = 0
        else:
            local = naive + self._STD
            fold = 1 if end <= naive < end + timedelta(hours=1) else 0
        return local.replace(tzinfo=self, fold=fold)

    def __repr__(self):
        return "US/Eastern (built-in rule)"


def _load_et():
    try:
        from zoneinfo import ZoneInfo
        z = ZoneInfo("America/New_York")
        _dt.datetime(2026, 7, 1, tzinfo=z).utcoffset()
        return z, "zoneinfo"
    except Exception:  # no tz database on this machine
        return _USEastern(), "built-in rule"


ET, ET_SOURCE = _load_et()

_NOW_RX = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?\s*(ET|IST|Z|[+-]\d{2}:?\d{2})?\s*$")


def parse_now(text):
    """"YYYY-MM-DD HH:MM[:SS]" (ET unless it ends with IST, Z or an offset) -> aware ET datetime."""
    m = _NOW_RX.match(str(text))
    if not m:
        try:
            d = _dt.datetime.fromisoformat(str(text).strip())
        except ValueError:
            raise ValueError("a time like 2026-12-01 10:30 (ET) is needed, not %r" % (text,))
        return as_et(d)
    day = date.fromisoformat(m.group(1))
    naive = _dt.datetime.combine(day, time(int(m.group(2)), int(m.group(3)), int(m.group(4) or 0)))
    zone = m.group(5)
    if not zone or zone == "ET":
        return naive.replace(tzinfo=ET)
    if zone == "IST":
        return naive.replace(tzinfo=IST).astimezone(ET)
    if zone == "Z":
        return naive.replace(tzinfo=_dt.timezone.utc).astimezone(ET)
    sign = 1 if zone[0] == "+" else -1
    digits = zone[1:].replace(":", "")
    off = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return naive.replace(tzinfo=_dt.timezone(sign * off)).astimezone(ET)


def as_et(dt):
    """An aware datetime in ET. A naive datetime is taken as ET wall time; a date as its midnight."""
    if isinstance(dt, str):
        return parse_now(dt)
    if isinstance(dt, (int, float)):
        return _dt.datetime.fromtimestamp(dt, ET)
    if not isinstance(dt, _dt.datetime):
        dt = _dt.datetime.combine(dt, time(0, 0))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ET)
    return dt.astimezone(ET)


def now_et(now=None):
    if now is not None:
        return as_et(now)
    pinned = os.environ.get("NSETRADER_US_NOW", "").strip()
    if pinned:
        return parse_now(pinned)
    return _dt.datetime.now(ET)


def to_ist(dt):
    return as_et(dt).astimezone(IST)


# ------------------------------------------------------------------ the NYSE calendar

_CAL_LOCK = threading.Lock()
_CAL = None


def _calendar():
    global _CAL
    with _CAL_LOCK:
        if _CAL is None:
            with open(CALENDAR_FILE, encoding="utf-8") as fh:
                raw = json.load(fh)
            hol, early = {}, {}
            for y, block in raw.get("years", {}).items():
                for h in block.get("holidays", []):
                    hol[date.fromisoformat(h["date"])] = h["name"]
                for e in block.get("early_closes", []):
                    hh, mm = (int(x) for x in e.get("close", "13:00").split(":"))
                    early[date.fromisoformat(e["date"])] = (time(hh, mm), e["name"])
            _CAL = {"holidays": hol, "early": early, "years": {int(y) for y in raw.get("years", {})},
                    "source": raw.get("source"), "fetched": raw.get("fetched")}
        return _CAL


def calendar_info():
    c = _calendar()
    return {"source": c["source"], "fetched": c["fetched"], "years": sorted(c["years"]), "clock": ET_SOURCE}


def holidays(year=None):
    h = _calendar()["holidays"]
    return {d: n for d, n in h.items() if year is None or d.year == year}


def early_closes(year=None):
    e = _calendar()["early"]
    return {d: v for d, v in e.items() if year is None or d.year == year}


def known_years():
    return set(_calendar()["years"])


def calendar_warning(d):
    d = _as_date(d)
    if d.year not in known_years():
        return ("NYSE holidays for %d are not in the bundled calendar; every weekday is counted as a "
                "session" % d.year)
    return None


def _as_date(d):
    if isinstance(d, _dt.datetime):
        return as_et(d).date()
    if isinstance(d, str):
        return date.fromisoformat(d[:10])
    return d


def is_trading_day(d):
    d = _as_date(d)
    return d.weekday() < 5 and d not in _calendar()["holidays"]


def session(d):
    """(open, close) in ET for a session date, or None when NYSE is shut."""
    d = _as_date(d)
    if not is_trading_day(d):
        return None
    early = _calendar()["early"].get(d)
    return (OPEN, early[0] if early else CLOSE)


def next_trading_day(d):
    d = _as_date(d) + timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def prev_trading_day(d):
    d = _as_date(d) - timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def add_trading_days(d, n):
    """The n-th session after d (n=0: d itself if it is a session, else the next one)."""
    d = _as_date(d)
    if not is_trading_day(d):
        d = next_trading_day(d)
    for _ in range(int(n)):
        d = next_trading_day(d)
    return d


def trading_days(a, b):
    a, b = _as_date(a), _as_date(b)
    out = []
    d = a
    while d <= b:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def last_completed_session(now=None):
    """The latest session date whose close (16:00, or 13:00 on an early close) has passed in ET."""
    n = now_et(now)
    d = n.date()
    s = session(d)
    if s is not None and n.time() >= s[1]:
        return d
    return prev_trading_day(d)


def market_status(now=None):
    """{"state": "open"|"closed"|"holiday", "reason", "now_et", "now_ist", "session_date", "open_et",
    "close_et", "early_close", "holiday", "next_open_et", "next_open_ist", "text", "warning"}"""
    n = now_et(now)
    d = n.date()
    s = session(d)
    hol = _calendar()["holidays"].get(d)
    early = _calendar()["early"].get(d)
    out = {"now_et": n.isoformat(timespec="minutes"), "now_ist": to_ist(n).isoformat(timespec="minutes"),
           "session_date": None, "open_et": None, "close_et": None, "early_close": None, "holiday": hol,
           "next_open_et": None, "next_open_ist": None, "warning": calendar_warning(d)}
    if s is not None:
        out["session_date"] = d.isoformat()
        out["open_et"], out["close_et"] = s[0].strftime("%H:%M"), s[1].strftime("%H:%M")
        out["early_close"] = early[1] if early else None
    if s is not None and s[0] <= n.time() < s[1]:
        out["state"], out["reason"] = "open", "regular session"
        close_dt = _dt.datetime.combine(d, s[1], ET)
        out["text"] = "NYSE is open (closes %s%s)" % (format_et_ist(close_dt, with_day=False),
                                                     ", early close: %s" % early[1] if early else "")
        return out
    if s is not None and n.time() < s[0]:
        nxt = d
        reason = "pre-market"
    else:
        nxt = next_trading_day(d)
        reason = "after the close" if s is not None else ("holiday: %s" % hol if hol else "weekend")
    open_dt = _dt.datetime.combine(nxt, OPEN, ET)
    out["state"] = "holiday" if (s is None and hol) else "closed"
    out["reason"] = reason
    out["next_open_et"] = open_dt.isoformat(timespec="minutes")
    out["next_open_ist"] = to_ist(open_dt).isoformat(timespec="minutes")
    out["text"] = "NYSE is %s (%s); next open %s" % ("closed" if out["state"] == "closed" else "shut",
                                                     reason, format_et_ist(open_dt))
    return out


# ------------------------------------------------------------------ text

def format_usd(x, decimals=2):
    """$1,234.56 (negative: -$1,234.56); None -> "n/a"."""
    if x is None:
        return "n/a"
    sign = "-" if x < 0 else ""
    return "%s$%s" % (sign, "{:,.{}f}".format(abs(float(x)), int(decimals)))


def format_date(d):
    d = _as_date(d)
    return "%s %d %s %d" % (d.strftime("%a"), d.day, d.strftime("%b"), d.year)


def format_et_ist(dt, with_day=True):
    """"Tue 1 Dec 09:30 ET (20:00 IST)"; the IST day is added when it differs from the ET day."""
    e = as_et(dt)
    i = e.astimezone(IST)
    head = "%s %d %s " % (e.strftime("%a"), e.day, e.strftime("%b")) if with_day else ""
    ist = i.strftime("%H:%M")
    if i.date() != e.date():
        ist = "%s %d %s %s" % (i.strftime("%a"), i.day, i.strftime("%b"), ist)
    return "%s%s ET (%s IST)" % (head, e.strftime("%H:%M"), ist)
