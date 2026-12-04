"""Price data for NSE stocks and indices: Series, providers, fallback, quotes (DESIGN.md §4.4).

Series
  Bars in time order. t is the bar START in epoch seconds (UTC); daily bars are stamped 09:15 IST of
  the session date. Intraday series keep only bars that start inside 09:15 <= t < 15:30 IST on
  trading days. Prices are rounded to 4 decimals (adjusted prices carry float noise such as
  425.1600000000001). Negative volumes are set to 0. `notes` (an addition to the contract, default
  []) records anything the data layer did: fallbacks, patched sessions, dropped bars.

"As of now"
  Every provider reads the clock from market.now_ist() (so $NSETRADER_NOW pins it): bars that start
  after now are never returned, and last_bar_complete is False while the last bar is still forming
  (daily bars end at 15:30 IST). The fixture provider goes further and drops every bar that has not
  ended by now, because a captured file holds the finished bar (that would be look-ahead). Lookback is
  counted back from today (as of now) for live data and from the last bar for fixtures, so fixtures
  keep working however long after the capture date the tests run.

Providers (order: providers=..., else $NSETRADER_PROVIDERS, else "moneycontrol" (changed 2026-12-01; it
was "yahoo,moneycontrol": Yahoo answers HTTP 429 from this network, so it is used only when named, in
providers= or $NSETRADER_PROVIDERS); for daily bars "nse-bhavcopy" is appended as the last resort unless
the list was given explicitly or contains "fixture". When $NSETRADER_FIXTURES is set and
$NSETRADER_PROVIDERS is not, the default list is "fixture" alone, so offline tests never touch the
network. All sources are free and keyless.)

  yahoo         query1.finance.yahoo.com/v8/finance/chart/<SYM>.NS, OHLC split-adjusted
                (adjusted=True). From this network it answers HTTP 429 (verified 2026-11-24), which
                trips the circuit breaker below.
  moneycontrol  priceapi.moneycontrol.com/techCharts/indianMarket/{stock|index}/history (TradingView
                UDF JSON) with the bare NSE code URL-encoded (M%26M, BAJAJ-AUTO, 360ONE all work).
                Verified 2026-11-24:
                  * the answer is the last `countback` bars at or before `to` (`from` is effectively
                    ignored; countback=0 gives "no_data"); an unknown code gives
                    {"s":"error","errmsg":"Invalid request.Wrong symbol"}.
                  * depth: 1-minute about 40,000 bars (~110 sessions); 5- and 15-minute one year;
                    daily back to 2018 and earlier.
                  * resolution 1, 5, 15: t is the bar START (the first bar of a session is 09:15; the
                    5-minute 09:15 bar's high is the max of the 1-minute 09:15-09:19 bars; the
                    15-minute 09:15 low equals the 5-minute 09:25 low). Each session also carries one
                    bar stamped 15:30 (1-minute: 15:31) holding the official closing price and the
                    closing-session volume; it starts at/after the close, so it is dropped here.
                  * the closing auction (DESIGN §3): from 2026-08-03 to 2026-12-04 stocks with
                    derivatives stop continuous trading at 15:15. In this data their 1-minute bars stop
                    at a single 15:15 print, the 5-minute 15:20/15:25 bars (sometimes 15:15 too) are
                    absent or flat placeholders (2026-11-23: flat 15:15-15:28 prints and negative
                    volumes, -6.9 M for TCS 15:20), then the 15:30 bar is the auction print. Other
                    stocks (IRCTC, MRF, NLCINDIA checked) trade normally to 15:25. So for a stock in
                    symbols.fo_list() (and NIFTY 50 / NIFTY BANK) every intraday bar starting at or after
                    15:15 on those sessions is dropped, which leaves 72 five-minute bars per session
                    (09:15 ... 15:10; 71 when the provider skipped one); for any other symbol those bars go only when they are all flat at
                    one price. Before 2026-08-03 and from 2026-12-07 nothing is dropped. Missing slots
                    are left missing.
                  * some sessions stop early for some symbols (M&M and INFY on 2026-11-23 end at
                    14:32 / 14:25 while RELIANCE and TCS run to the close; on 2026-12-04 20 of the
                    NIFTY 50, GAIL among them, stopped at 13:05, 13:45 or 14:30, with one empty 15:59
                    closing-price bar after the hole); `notes` lists closed sessions whose last bar ends
                    before 15:00 (30 minutes before the close), and session_gaps() describes them, and a
                    feed that is 20 minutes or more behind during the session, in plain words.
                  * resolution 60 is aligned to UTC hours (bars at 08:30, 09:30 ... 15:30 IST, the
                    09:15-09:30 part sometimes missing), so 60m here is built from 15-minute bars,
                    bucketed from 09:15 (09:15, 10:15 ... 15:15).
                  * resolution 1D: t is 00:00 UTC (05:30 IST) of the session date; it is re-stamped to
                    09:15 IST. Bars on non-trading days are dropped (their move shows up as the next
                    session's gap): the weekend Union Budget sessions (Sat 2025-02-01, Sun 2026-02-01)
                    and the Muhurat session (Sun 2026-11-08). The latest session can be missing for
                    hours after the close (at 01:00 on 24 Nov the last daily bar was 20 Nov although
                    23 Nov was a full session; on 1-Dec it had the session at 17:05, equal to the
                    bhavcopy); up to 3 missing sessions are filled from the NSE bhavcopy when its
                    previous close matches (noted in `notes`).
                  * interior gaps (added 2026-12-01): on 1-Dec-2026 the NIFTY 50 1D series had 25-Nov and
                    1-Dec but not 26, 27 or 30 Nov (stocks were complete). Sessions missing inside the
                    last GAP_FILL_DAYS = 30 calendar days (up to 5) are inserted from NSE's own daily
                    file (bhavcopy; ind_close_all for an index) when its previous close matches the bar
                    before within 0.5%; filled and unfilled sessions are noted.
                  * TODAY's daily bar (added 2026-12-01): when the 1D series and the bhavcopy still lack
                    today (a trading day, now >= 09:15) and the series ends on the previous session,
                    today's bar is built from the session's 1-minute bars (one more request): open =
                    the first 1-minute open, high/low = their extremes, volume = their sum (continuous
                    trading only: for a CAS stock it leaves out the closing auction), close = the last
                    1-minute close while the session runs (last_bar_complete False, "still forming,
                    as of HH:MM IST"), and after 15:30 the official close from the closing-price bar
                    (the 1-minute bar stamped 15:31, or 15:58/15:59 for some stocks; its close equals
                    the bhavcopy CLOSE: RELIANCE 1369.10, M&M 3422.00, BAJAJ-AUTO 10234.00, IRCTC
                    457.55 on 1-Dec), then last_bar_complete True. Before that bar exists the close is
                    the last continuous trade and the bar stays incomplete. Each case is noted.
                    Verified 1-Dec: built highs/lows within 0.04% of the bhavcopy (BAJAJ-AUTO low
                    10101 vs 10097, RELIANCE 1368.0 vs 1367.7); the
                    Moneycontrol 09:15 open is not NSE's official open (M&M 3484.10 vs 3499.90);
                    volume 93.5% of the bhavcopy for RELIANCE (auction left out), 99.99% for IRCTC.
                  * split/bonus ADJUSTED, daily and intraday, prices and volumes: HDFCBANK (1:1 bonus,
                    ex 26-Aug-2025) daily close 994.10 on 20-Aug-2025 vs bhavcopy 1988.20, volume
                    9,950,228 vs 4,975,114; BAJFINANCE (split 1:2 + bonus 4:1, ex 16-Jun-2025) 933.10
                    vs 9331.00; KOTAKBANK (split 5:1, ex 14-Jan-2026) 5-minute bars on 12-Jan-2026
                    around 425 vs a raw close of 2133.30. So adjusted=True.
                  * NOT every demerger (checked 2026-12-03): VEDL (ex 30-Apr-2026, daily and intraday; its
                    29-Apr daily bar even closed at the ex-date's open, 289.50, where NSE has 773.60), ABFRL
                    (ex 22-May-2025) and RAYMOND (ex 14-May-2025) keep their pre-demerger prices; TMPV, SIEMENS and
                    ITC were adjusted. get_series() therefore back-adjusts every confirmed gap (corporate_adjust:
                    a session close beyond 0.55x / 1.8x the previous one, confirmed by NSE's bhavcopy as an ex-date
                    open that far from PREV_CLOSE; the factor is that open / PREV_CLOSE, prices before the ex-date
                    are multiplied by it, volumes stay, the two sessions around it are rewritten from the bhavcopy,
                    and `notes` says so). On VEDL's ex-date the 5-minute bars 09:15-09:30 were 0.0 placeholders
                    (the special pre-open session): bars with a price <= 0 are dropped (drop_nonpositive).
                  * the daily close equals the bhavcopy CLOSE_PRICE (not LAST_PRICE).
  nse-bhavcopy  archives.nseindia.com/products/content/sec_bhavdata_full_DDMMYYYY.csv, one file per
                session, UNADJUSTED (adjusted=False), daily only, lookback capped at
                $NSETRADER_BHAVCOPY_MAX_DAYS calendar days (default 120). Files are cached forever in
                .cache/bhavcopy/ (gzip); a 404 for a date more than 3 days old is remembered.
  fixture       $NSETRADER_FIXTURES=<dir>[:<dir>...] -> <dir>/<SYMBOL>_<interval>.json or .json.gz
                holding Series.to_dict() (see fixture_filename(): "RELIANCE.NS_1d.json.gz",
                "M&M.NS_5m.json.gz", index "NIFTY_50_1d.json.gz"). The bare code ("RELIANCE_1d.json")
                and the URL-encoded form ("M%26M.NS_5m.json") are accepted too. When the exact interval
                is missing, a finer one is resampled (1m -> 5m/15m/60m, 5m -> 15m/60m, 15m -> 60m, any
                intraday -> 1d). The file's symbol and interval must match the request.

Coverage run (2026-11-24, cold cache, Yahoo rate-limited so everything came from Moneycontrol): the
NIFTY 200 daily, 730 days, through get_many(workers=6): 200/200 in 62 s (about 1.5 s per request
through the proxy, so throughput is roughly workers / 1.5 per second; the per-host floor is 0.15 s),
warm 0.6 s; every one needed its 23-Nov bar from the bhavcopy. The other 301 NIFTY 500 rows with
workers=12: 300 in 78 s, the only miss being NSE's placeholder DUMMYHEG (now left out of universes).
No symbol needed a special provider code (M&M, BAJAJ-AUTO, 360ONE, J&KBANK, ARE&M, NAM-INDIA all work).

Circuit breaker: a provider that answers HTTP 429 is skipped for 15 minutes by every thread (and by
later processes: the state is kept in .cache/provider_state.json). DataError names every provider
tried and why. provider_health() reports "ok" | "rate_limited" | "error" | "unknown" per provider.

Disk cache (.cache/series/<interval>/<SYMBOL>.json.gz): daily bars stay fresh until the next session
open or close passes (re-checked every 30 min while the latest session is still missing or its bar is
incomplete; during market hours every DAILY_FORMING_FRESH_S = 300 s while today's bar is forming or
missing); intraday bars for 60 s during market hours and until the next open otherwise, except that a
copy whose latest session stopped early (or is missing) is re-checked every GAP_RECHECK_S = 1800 s, so a
provider that fills the hole later is seen (added 2026-12-04). A bar stored as incomplete stays
incomplete when read back.

index_series("NIFTY 50") tries the same provider list with index codes (Yahoo ^NSEI; Moneycontrol
"in;NSX" (verified), "in;nbx" for NIFTY BANK) and then, for daily bars, NSE's
archives.nseindia.com/content/indices/ind_close_all_DDMMYYYY.csv (every index's OHLC for one session,
verified; cached per day). Index series have v=0 from Moneycontrol and adjusted=True. A missing
today's index bar is built from the index's 1-minute bars like a stock's (no auction-volume note).

quote() uses the provider list (default Moneycontrol, then the NSE bhavcopy): Yahoo when named, Moneycontrol 1-minute bars (the closing-price bar included) with the previous
close from the daily series, then the latest bhavcopy. NSE's /api/quote-equity answers 403 from here.
corporate_events() reads NSE's /api/event-calendar, /api/corporate-board-meetings and
/api/corporates-corporateActions for one symbol (all verified 200 on 2026-11-24) and keeps dates from
today on; it returns [] on any failure.
"""

import concurrent.futures
import csv
import datetime
import gzip
import io
import json
import math
import os
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

from nsetrader import PROJECT_ROOT, market, net, symbols

__all__ = ["Series", "DataError", "NoData", "get_series", "get_many", "quote", "index_series",
           "latest_bhavcopy", "corporate_events", "provider_health", "provider_details", "resample",
           "fixture_filename", "write_fixture", "read_fixture", "normalize_interval", "INTERVALS",
           "PROVIDERS", "INDEX_CODES", "corporate_adjust", "drop_nonpositive", "session_gaps"]

INTERVALS = {"1d": 86400, "60m": 3600, "15m": 900, "5m": 300, "1m": 60}
_ALIASES = {"1d": "1d", "d": "1d", "day": "1d", "daily": "1d", "1day": "1d",
            "60m": "60m", "1h": "60m", "h": "60m", "60": "60m", "60min": "60m", "hour": "60m",
            "15m": "15m", "15": "15m", "15min": "15m",
            "5m": "5m", "5": "5m", "5min": "5m",
            "1m": "1m", "1": "1m", "1min": "1m"}
_FINER = {"1d": ["60m", "15m", "5m", "1m"], "60m": ["15m", "5m", "1m"], "15m": ["5m", "1m"], "5m": ["1m"], "1m": []}

BREAKER_S = 900
DEFAULT_PROVIDERS = ("moneycontrol",)   # 2026-12-01: was ("yahoo", "moneycontrol"); Yahoo 429s here
DAILY_FORMING_FRESH_S = 300          # a cached daily series with today's forming (or missing) bar, in session
GAP_RECHECK_S = 1800                 # a cached intraday series whose latest session stopped early (or is missing)
GAP_EARLY_S = 1800                   # a closed session whose last bar ends this long before the close stopped early
GAP_BEHIND_S = 1200                  # in session: the latest bar ended this long ago, the feed is behind
_PRICE_DP = 4


def normalize_interval(interval):
    k = str(interval or "").strip().lower()
    if k not in _ALIASES:
        raise ValueError("unknown interval %r; use one of %s" % (interval, ", ".join(INTERVALS)))
    return _ALIASES[k]


class DataError(Exception):
    """No provider could deliver. .symbol, .interval, .attempts = [(provider, reason), ...]."""

    def __init__(self, symbol, interval, attempts):
        self.symbol = symbol
        self.interval = interval
        self.attempts = list(attempts)
        tried = "; ".join("%s: %s" % a for a in self.attempts) or "no provider was configured"
        super().__init__("No %s data for %s. Tried %s" % (interval, symbol, tried))


class NoData(Exception):
    """The provider answered but has nothing usable for this request."""


# ------------------------------------------------------------------ Series

def _ist_date(epoch):
    return market.to_ist(epoch).date()


def _daily_stamp(d):
    return int(datetime.datetime.combine(d, market.OPEN, market.IST).timestamp())


@dataclass
class Series:
    symbol: str
    interval: str
    provider: str
    t: list = field(default_factory=list)
    o: list = field(default_factory=list)
    h: list = field(default_factory=list)
    l: list = field(default_factory=list)  # noqa: E741 (contract name)
    c: list = field(default_factory=list)
    v: list = field(default_factory=list)
    adjusted: bool = False
    fetched_at: int = 0
    last_bar_complete: bool = True
    notes: list = field(default_factory=list)

    def __len__(self):
        return len(self.t)

    @property
    def interval_seconds(self):
        return INTERVALS.get(self.interval, 86400)

    def ist(self, i):
        """Bar i's start as an IST datetime."""
        return market.to_ist(self.t[i])

    def date(self, i):
        """Bar i's session date (IST)."""
        return _ist_date(self.t[i])

    def bar_end(self, i):
        """Epoch seconds when bar i ends (daily: 15:30 IST; intraday: start + interval, capped at 15:30)."""
        d = self.date(i)
        close = int(market.session_close(d).timestamp())
        if self.interval == "1d":
            return close
        return min(self.t[i] + self.interval_seconds, close) if self.t[i] < close else self.t[i] + self.interval_seconds

    def _take(self, idx, complete=None):
        s = Series(self.symbol, self.interval, self.provider,
                   [self.t[i] for i in idx], [self.o[i] for i in idx], [self.h[i] for i in idx],
                   [self.l[i] for i in idx], [self.c[i] for i in idx], [self.v[i] for i in idx],
                   self.adjusted, self.fetched_at, self.last_bar_complete if complete is None else complete,
                   list(self.notes))
        return s

    def slice(self, start=None, stop=None):
        idx = list(range(len(self.t)))[start:stop]
        keeps_last = bool(idx) and idx[-1] == len(self.t) - 1
        return self._take(idx, None if keeps_last else True)

    def upto(self, i):
        """Bars 0..i inclusive (what a detector may see at bar i)."""
        if i < 0:
            i += len(self.t)
        return self.slice(0, i + 1)

    def tail(self, n):
        n = max(0, int(n))
        return self.slice(len(self.t) - n if n else len(self.t), None)

    def sessions(self):
        """Sorted session dates present in the series."""
        return sorted({_ist_date(x) for x in self.t})

    def session(self, d):
        """The bars of session date d (a date or "YYYY-MM-DD")."""
        d = market._as_date(d)
        idx = [i for i, x in enumerate(self.t) if _ist_date(x) == d]
        keeps_last = bool(idx) and idx[-1] == len(self.t) - 1
        return self._take(idx, None if keeps_last else True)

    def bars(self):
        return [{"t": self.t[i], "o": self.o[i], "h": self.h[i], "l": self.l[i], "c": self.c[i], "v": self.v[i]}
                for i in range(len(self.t))]

    def last_time(self):
        return market.to_ist(self.t[-1]).isoformat() if self.t else None

    def to_dict(self):
        return {"symbol": self.symbol, "interval": self.interval, "provider": self.provider,
                "t": list(self.t), "o": list(self.o), "h": list(self.h), "l": list(self.l),
                "c": list(self.c), "v": list(self.v), "adjusted": bool(self.adjusted),
                "fetched_at": int(self.fetched_at), "last_bar_complete": bool(self.last_bar_complete),
                "notes": list(self.notes)}

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            raise ValueError("a Series dict must be a JSON object")
        missing = [k for k in ("symbol", "interval", "t", "o", "h", "l", "c") if k not in d]
        if missing:
            raise ValueError("Series dict is missing %s" % ", ".join(missing))
        n = len(d["t"])
        v = d.get("v")
        if v is None:
            v = [0] * n
        for k, arr in (("o", d["o"]), ("h", d["h"]), ("l", d["l"]), ("c", d["c"]), ("v", v)):
            if len(arr) != n:
                raise ValueError("Series dict has %d times but %d %s values" % (n, len(arr), k))
        return cls(symbol=str(d["symbol"]), interval=normalize_interval(d["interval"]),
                   provider=str(d.get("provider") or "fixture"),
                   t=[int(x) for x in d["t"]], o=[float(x) for x in d["o"]], h=[float(x) for x in d["h"]],
                   l=[float(x) for x in d["l"]], c=[float(x) for x in d["c"]], v=[int(x or 0) for x in v],
                   adjusted=bool(d.get("adjusted", False)), fetched_at=int(d.get("fetched_at") or 0),
                   last_bar_complete=bool(d.get("last_bar_complete", True)), notes=list(d.get("notes") or []))


# ------------------------------------------------------------------ normalization

def _r(x):
    return round(float(x), _PRICE_DP)


def _finish(s, now, lookback_days, *, complete_only=False):
    """Sort, de-duplicate, keep session bars, clamp volumes, apply "as of now" and lookback.

    Lookback keeps bars dated after (reference - lookback_days), where the reference is today's date
    (as of `now`) for live data and the last bar's date for fixtures (complete_only), so a fixture
    keeps its history however far the real clock has moved on."""
    now_e = int(now.timestamp())
    rows = {}
    for i in range(len(s.t)):
        c = s.c[i]
        if s.t[i] is None or c is None:
            continue
        o = c if s.o[i] is None else s.o[i]
        h = c if s.h[i] is None else s.h[i]
        lo = c if s.l[i] is None else s.l[i]
        vol = s.v[i] if i < len(s.v) and s.v[i] is not None else 0
        rows[int(s.t[i])] = [o, h, lo, c, vol]
    neg = dropped_time = fixed = 0
    dropped_days = set()
    out = Series(s.symbol, s.interval, s.provider, adjusted=s.adjusted, fetched_at=s.fetched_at or int(time.time()),
                 notes=list(s.notes))
    daily = s.interval == "1d"
    by_t = {}
    for t in sorted(rows):
        o, h, lo, c, vol = rows[t]
        dt = market.to_ist(t)
        d = dt.date()
        if not market.is_trading_day(d):
            dropped_days.add(d)
            continue
        if daily:
            t = _daily_stamp(d)
        else:
            tm = dt.time()
            if tm < market.OPEN or tm >= market.CLOSE:
                dropped_time += 1
                continue
        try:
            vol = int(round(float(vol)))
        except (TypeError, ValueError):
            vol = 0
        if vol < 0:
            neg += 1
            vol = 0
        o, h, lo, c = _r(o), _r(h), _r(lo), _r(c)
        if h < max(o, c) or lo > min(o, c):
            fixed += 1
            h, lo = max(h, o, c), min(lo, o, c)
        by_t[t] = (o, h, lo, c, vol)
    cas_dropped = _drop_cas_placeholders(s.symbol, by_t) if not daily else []
    for t in sorted(by_t):
        o, h, lo, c, vol = by_t[t]
        out.t.append(t)
        out.o.append(o)
        out.h.append(h)
        out.l.append(lo)
        out.c.append(c)
        out.v.append(vol)
    # as of now
    keep = []
    for i in range(len(out.t)):
        if out.t[i] > now_e:
            continue
        if complete_only and out.bar_end(i) > now_e:
            continue
        keep.append(i)
    if len(keep) != len(out.t):
        out = out._take(keep)
    # lookback
    if out.t and lookback_days:
        ref = min(now.date(), _ist_date(out.t[-1])) if complete_only else now.date()
        first_day = ref - datetime.timedelta(days=int(lookback_days))
        idx = [i for i in range(len(out.t)) if _ist_date(out.t[i]) > first_day]
        if len(idx) != len(out.t):
            out = out._take(idx)
    out.last_bar_complete = bool(out.t) and out.bar_end(len(out.t) - 1) <= now_e
    if not daily and out.t:
        short = ["%s (last bar %s)" % (d.isoformat(), out.ist(i).strftime("%H:%M"))
                 for d, i in _short_sessions(out, now_e)]
        if short:
            out.notes.append("%d closed session(s) stop before 15:00 (provider gap): %s%s"
                             % (len(short), ", ".join(short[-5:]), " ..." if len(short) > 5 else ""))
    if cas_dropped and out.t:
        first = out.t[0]
        n = sum(1 for t in cas_dropped if t >= first)
        if n:
            out.notes.append("dropped %d closing-auction placeholder bar(s) at or after 15:15 (CAS stock, "
                             "sessions %s to %s)" % (n, market.CAS_START.isoformat(),
                                                     (market.CAS_REVISED - datetime.timedelta(days=3)).isoformat()))
    if neg:
        out.notes.append("%d negative volume value(s) from %s set to 0" % (neg, s.provider))
    if fixed:
        out.notes.append("%d bar(s) had high/low inside open/close; widened" % fixed)
    if dropped_days and daily and out.t:
        first = out.date(0)
        shown = sorted(d for d in dropped_days if d >= first)
        if shown:
            out.notes.append("dropped bar(s) on non-trading days (special sessions are treated as closed): %s"
                             % ", ".join("%s %s%s" % (d.isoformat(), d.strftime("%a"),
                                                      " " + market.holiday_name(d) if market.holiday_name(d) else "")
                                         for d in shown))
    # a cached or fixture series goes through here again: keep each note once
    out.notes = list(dict.fromkeys(out.notes))
    return out


_CAS_INDICES = {"NIFTY 50", "NIFTY BANK"}   # every constituent has derivatives


def _drop_cas_placeholders(symbol, by_t):
    """Remove intraday bars that start at or after 15:15 on sessions CAS_START <= d < CAS_REVISED for a
    stock with derivatives (continuous trading ended at 15:15; what follows are auction placeholders).
    For other symbols the same bars go only if they are all flat at one price (the placeholder
    signature), so a stock missing from today's F&O list is still handled. Returns the dropped stamps."""
    fo = symbol in _CAS_INDICES or symbols.is_fo(symbol)
    per_day = {}
    for t in by_t:
        dt = market.to_ist(t)
        d = dt.date()
        if market.CAS_START <= d < market.CAS_REVISED and dt.time() >= market.CAS_CUTOFF:
            per_day.setdefault(d, []).append(t)
    dropped = []
    for d, ts in per_day.items():
        if not fo:
            prices = {p for t in ts for p in by_t[t][:4]}
            if len(prices) != 1:
                continue
        for t in ts:
            del by_t[t]
        dropped.extend(ts)
    return sorted(dropped)


def _short_sessions(s, now_e):
    """Closed sessions whose last bar ends GAP_EARLY_S (30 min) or more before the close: the provider
    stopped early. Measured on the bar's end, so a 60-minute 14:15 bar (to 15:15, a closing-auction
    session's last) is not a gap. [(date, index of the session's last bar)], oldest first."""
    last = {}
    for i, t in enumerate(s.t):
        last[_ist_date(t)] = i
    out = []
    for d, i in sorted(last.items()):
        close = int(market.session_close(d).timestamp())
        if close <= now_e and s.bar_end(i) <= close - GAP_EARLY_S:
            out.append((d, i))
    return out


_PROVIDER_LABEL = {"moneycontrol": "Moneycontrol", "yahoo": "Yahoo", "fixture": "The offline fixture"}
_IV_WORD = {"1m": "1-minute", "5m": "5-minute", "15m": "15-minute", "60m": "60-minute"}


def _day_word(d):
    return "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))


def session_gaps(series, now=None, *, since=None, limit=3):
    """Where an intraday series stops short, in plain words, newest last (at most `limit`):
    [{"date": "YYYY-MM-DD", "state": "closed" | "behind", "last_bar": "HH:MM" (start, IST) or None,
      "text": str}].

    "closed": a finished session whose last bar ends 30 minutes or more before the close (the provider's
    feed has a hole to the close; the daily bar and the quote still carry the official close).
    "behind": during the session, the latest bar ended GAP_BEHIND_S (20 min) or more ago, or today has no
    bars yet 20 minutes after the open. `since` (epoch) keeps the sessions from that bar on (a chart's
    window). Daily series have no gaps here. Describes the data only; nothing is filled in."""
    if series is None or getattr(series, "interval", "1d") == "1d" or not len(series):
        return []
    now = market.as_ist(now) if now is not None else market.now_ist()
    now_e = int(now.timestamp())
    src = _PROVIDER_LABEL.get(series.provider, series.provider or "The provider")
    what = _IV_WORD.get(series.interval, series.interval)
    out = []
    for d, i in _short_sessions(series, now_e):
        if since is not None and series.t[i] < since:
            continue
        hm = market.to_ist(series.t[i]).strftime("%H:%M")
        out.append({"date": d.isoformat(), "state": "closed", "last_bar": hm,
                    "text": "%s's last %s bar for %s starts at %s IST; the rest of that session (to %s) is "
                            "missing from its feed." % (src, what, _day_word(d), hm,
                                                        market.session_close(d).strftime("%H:%M"))})
    today = now.date()
    if market.is_trading_day(today) and market.session_open(today) <= now < market.session_close(today):
        i = len(series) - 1
        end = series.bar_end(i)
        cont = int(datetime.datetime.combine(today, market.continuous_end(today, symbols.is_fo(series.symbol)),
                                             now.tzinfo).timestamp())
        ref = min(now_e, cont)
        if series.date(i) < today:
            if now_e - int(market.session_open(today).timestamp()) >= GAP_BEHIND_S:
                out.append({"date": today.isoformat(), "state": "behind", "last_bar": None,
                            "text": "%s has sent no %s bars for today (%s) yet; its latest starts at %s IST on %s."
                                    % (src, what, _day_word(today), series.ist(i).strftime("%H:%M"),
                                       _day_word(series.date(i)))})
        elif ref - end >= GAP_BEHIND_S:
            hm = series.ist(i).strftime("%H:%M")
            out.append({"date": today.isoformat(), "state": "behind", "last_bar": hm,
                        "text": "%s's latest %s bar starts at %s IST, %d minutes before now: its feed is behind, "
                                "so the latest part of today is not shown yet." % (src, what, hm, (now_e - end) // 60)})
    return out[-limit:] if limit else out


def resample(series, interval, now=None):
    """Aggregate an intraday Series to a coarser interval, buckets aligned to 09:15 IST
    (60m: 09:15, 10:15 ... 15:15). interval "1d" gives one bar per session stamped 09:15 IST."""
    iv = normalize_interval(interval)
    if iv == series.interval:
        return series._take(range(len(series.t)))
    if INTERVALS[iv] < series.interval_seconds or series.interval == "1d":
        raise ValueError("cannot resample %s bars to %s" % (series.interval, iv))
    out = Series(series.symbol, iv, series.provider, adjusted=series.adjusted, fetched_at=series.fetched_at,
                 last_bar_complete=series.last_bar_complete, notes=list(series.notes))
    step = INTERVALS[iv]
    cur = None
    for i in range(len(series.t)):
        t = series.t[i]
        d = _ist_date(t)
        op = int(market.session_open(d).timestamp())
        b = _daily_stamp(d) if iv == "1d" else op + ((t - op) // step) * step
        if cur != b:
            cur = b
            out.t.append(b)
            out.o.append(series.o[i])
            out.h.append(series.h[i])
            out.l.append(series.l[i])
            out.c.append(series.c[i])
            out.v.append(series.v[i])
        else:
            out.h[-1] = max(out.h[-1], series.h[i])
            out.l[-1] = min(out.l[-1], series.l[i])
            out.c[-1] = series.c[i]
            out.v[-1] += series.v[i]
    if out.t and series.t:
        end = out.bar_end(len(out.t) - 1)
        if now is not None:
            # the provider has sent everything up to `now`: a bucket that has ended is complete
            out.last_bar_complete = end <= int(now.timestamp())
        else:
            out.last_bar_complete = series.last_bar_complete and end <= series.bar_end(len(series.t) - 1)
    out.notes.append("built from %s bars" % series.interval)
    return out


# ------------------------------------------------------------------ circuit breaker and health

_STATE_LOCK = threading.Lock()
_STATE = {"loaded": False, "breakers": {}, "health": {}}
KNOWN_PROVIDERS = ("yahoo", "moneycontrol", "nse-bhavcopy", "nse", "fixture")


def _state_file():
    return net.cache_path("provider_state.json")


def _load_state():
    if _STATE["loaded"]:
        return
    _STATE["loaded"] = True
    try:
        with open(_state_file(), encoding="utf-8") as fh:
            doc = json.load(fh)
        now = time.time()
        for k, until in (doc.get("breakers") or {}).items():
            if float(until) > now:
                _STATE["breakers"][k] = float(until)
        for k, h in (doc.get("health") or {}).items():
            if isinstance(h, dict) and now - float(h.get("at", 0)) < 6 * 3600:
                _STATE["health"][k] = h
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _save_state():
    try:
        doc = {"breakers": _STATE["breakers"], "health": _STATE["health"]}
        net.write_atomic(_state_file(), json.dumps(doc, indent=1))
    except OSError:
        pass


def _record(provider, state, detail=None):
    with _STATE_LOCK:
        _load_state()
        prev = _STATE["health"].get(provider)
        _STATE["health"][provider] = {"state": state, "at": int(time.time()), "detail": detail}
        if prev is None or prev.get("state") != state:
            _save_state()


def _trip(provider, detail):
    with _STATE_LOCK:
        _load_state()
        until = time.time() + BREAKER_S
        _STATE["breakers"][provider] = until
        _STATE["health"][provider] = {"state": "rate_limited", "at": int(time.time()), "detail": detail}
        _save_state()
    return until


def _breaker_until(provider):
    with _STATE_LOCK:
        _load_state()
        until = _STATE["breakers"].get(provider)
        if until and until > time.time():
            return until
        if until:
            _STATE["breakers"].pop(provider, None)
        return None


def reset_breakers(memory_only=False):
    """Forget breakers and health (tests)."""
    with _STATE_LOCK:
        _STATE["breakers"].clear()
        _STATE["health"].clear()
        _STATE["loaded"] = bool(memory_only)
        if not memory_only:
            try:
                os.remove(_state_file())
            except OSError:
                pass


def provider_health():
    """{"yahoo": "ok"|"rate_limited"|"error"|"unknown", "moneycontrol": ..., "nse-bhavcopy": ..., "nse": ...}"""
    names = ["yahoo", "moneycontrol", "nse-bhavcopy", "nse"]
    if os.environ.get("NSETRADER_FIXTURES"):
        names.append("fixture")
    out = {}
    with _STATE_LOCK:
        _load_state()
        now = time.time()
        for n in names:
            if _STATE["breakers"].get(n, 0) > now:
                out[n] = "rate_limited"
            else:
                h = _STATE["health"].get(n)
                out[n] = h.get("state", "unknown") if h else "unknown"
    return out


def provider_details():
    """{provider: {"state", "detail", "at" (ISO IST), "skip_until" (ISO IST)|None}}"""
    health = provider_health()
    out = {}
    with _STATE_LOCK:
        for n, st in health.items():
            h = _STATE["health"].get(n) or {}
            until = _STATE["breakers"].get(n)
            out[n] = {"state": st, "detail": h.get("detail"),
                      "at": market.to_ist(h["at"]).isoformat() if h.get("at") else None,
                      "skip_until": market.to_ist(until).isoformat() if until and until > time.time() else None}
    return out


# ------------------------------------------------------------------ Yahoo

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/%s?period1=%d&period2=%d&interval=%s&includePrePost=false"
_YAHOO_MAX_DAYS = {"1m": 7, "5m": 59, "15m": 59, "60m": 729, "1d": 36500}


def _parse_yahoo(payload, symbol, interval):
    try:
        res = payload["chart"]["result"]
    except (KeyError, TypeError):
        raise NoData("Yahoo answered something unexpected")
    if not res:
        err = ((payload.get("chart") or {}).get("error") or {}) if isinstance(payload, dict) else {}
        raise NoData("Yahoo has no data (%s)" % (err.get("description") or "unknown symbol"))
    r = res[0] or {}
    q = (((r.get("indicators") or {}).get("quote")) or [{}])[0] or {}
    ts = r.get("timestamp") or []
    s = Series(symbol, interval, "yahoo", adjusted=True, fetched_at=int(time.time()))

    def at(key, i):
        arr = q.get(key) or []
        return arr[i] if i < len(arr) else None

    for i, t in enumerate(ts):
        c = at("close", i)
        if t is None or c is None:
            continue
        s.t.append(int(t))
        s.o.append(at("open", i))
        s.h.append(at("high", i))
        s.l.append(at("low", i))
        s.c.append(c)
        s.v.append(at("volume", i) or 0)
    return s, (r.get("meta") or {})


def _yahoo_fetch(ysym, interval, lookback_days, now):
    days = min(int(lookback_days) + 3, _YAHOO_MAX_DAYS[interval])
    p2 = int(now.timestamp()) + 60
    p1 = p2 - days * 86400
    url = YAHOO_CHART % (urllib.parse.quote(ysym, safe=".-"), p1, p2, interval)  # M%26M.NS, %5ENSEI
    return net.fetch_json(url, headers={"Accept": "application/json"}, timeout=15, retries=1)


def _yahoo_series(sym, interval, lookback_days, now):
    payload = _yahoo_fetch(symbols.provider_code(sym, "yahoo"), interval, lookback_days, now)
    s, _meta = _parse_yahoo(payload, sym, interval)
    return s


# ------------------------------------------------------------------ Moneycontrol

MC_HISTORY = ("https://priceapi.moneycontrol.com/techCharts/indianMarket/%s/history?symbol=%s&resolution=%s"
              "&from=%d&to=%d&countback=%d&currencyCode=INR")
_MC_RES = {"1m": "1", "5m": "5", "15m": "15", "1d": "1D"}
_MC_PER_SESSION = {"1m": 376, "5m": 76, "15m": 26, "1d": 1}
_MC_MAX_COUNT = {"1m": 40000, "5m": 20000, "15m": 20000, "1d": 20000}


def _mc_raw(code, interval, lookback_days, now, kind="stock"):
    """Moneycontrol UDF JSON for one code (not yet normalized). interval in 1m/5m/15m/1d."""
    sessions = int(math.ceil(int(lookback_days) * 5 / 7.0)) + 5
    count = min(_MC_MAX_COUNT[interval], max(5, sessions * _MC_PER_SESSION[interval]))
    to = int(now.timestamp())
    frm = to - (int(lookback_days) + 7) * 86400
    url = MC_HISTORY % (kind, urllib.parse.quote(code, safe="-"), _MC_RES[interval], frm, to, count)
    j = net.fetch_json(url, headers={"Accept": "application/json, text/plain, */*"}, timeout=20)
    if not isinstance(j, dict):
        raise NoData("Moneycontrol answered something unexpected")
    st = j.get("s")
    if st == "no_data":
        raise NoData("Moneycontrol has no bars for %s in that range" % code)
    if st != "ok":
        msg = j.get("errmsg") or st or "unknown error"
        raise NoData("Moneycontrol: %s (code %s)" % (msg, code))
    return j


def _mc_to_series(j, symbol, interval, provider="moneycontrol", adjusted=True):
    s = Series(symbol, interval, provider, adjusted=adjusted, fetched_at=int(time.time()))
    t = j.get("t") or []
    for key in ("o", "h", "l", "c"):
        if len(j.get(key) or []) != len(t):
            raise NoData("Moneycontrol returned arrays of different lengths")
    v = j.get("v") or [0] * len(t)
    s.t, s.o, s.h, s.l, s.c = list(t), list(j["o"]), list(j["h"]), list(j["l"]), list(j["c"])
    s.v = list(v) + [0] * (len(t) - len(v))
    return s


def _mc_series(sym, interval, lookback_days, now, *, code=None, kind="stock", out_symbol=None):
    code = code or symbols.provider_code(sym, "moneycontrol")
    out_symbol = out_symbol or sym
    if interval == "60m":
        j = _mc_raw(code, "15m", lookback_days, now, kind)
        fine = _finish(_mc_to_series(j, out_symbol, "15m"), now, lookback_days)
        s = resample(fine, "60m", now)
        s.notes = [n for n in s.notes if not n.startswith("built from")]
        s.notes.append("60m built from Moneycontrol 15-minute bars (its own 60-minute bars are aligned to UTC hours)")
        return s, True
    j = _mc_raw(code, interval, lookback_days, now, kind)
    return _mc_to_series(j, out_symbol, interval), False


# ------------------------------------------------------------------ NSE bhavcopy

BHAV_URL = "https://archives.nseindia.com/products/content/sec_bhavdata_full_%s.csv"
_BHAV_MEM = {}
_BHAV_ORDER = []
_BHAV_LOCK = threading.Lock()
_BHAV_DAY_LOCKS = {}
_SERIES_PREF = ("EQ", "BE", "BZ", "SM", "ST")


def _num(x):
    x = (x or "").strip()
    if x in ("", "-", "NA"):
        return None
    try:
        return float(x)
    except ValueError:
        return None


def parse_bhavcopy(text):
    """sec_bhavdata_full CSV text -> {NSE code: row dict} (EQ preferred over BE/BZ/SM/ST)."""
    rdr = csv.DictReader(io.StringIO(text))
    best = {}
    for raw in rdr:
        r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        code, series = r.get("SYMBOL"), r.get("SERIES")
        if not code or series not in _SERIES_PREF:
            continue
        try:
            d = datetime.datetime.strptime(r.get("DATE1", ""), "%d-%b-%Y").date()
        except ValueError:
            continue
        close = _num(r.get("CLOSE_PRICE"))
        if close is None:
            continue
        row = {"open": _num(r.get("OPEN_PRICE")), "high": _num(r.get("HIGH_PRICE")),
               "low": _num(r.get("LOW_PRICE")), "close": close, "last": _num(r.get("LAST_PRICE")),
               "prev_close": _num(r.get("PREV_CLOSE")), "avg_price": _num(r.get("AVG_PRICE")),
               "volume": int(_num(r.get("TTL_TRD_QNTY")) or 0),
               "turnover_lakhs": _num(r.get("TURNOVER_LACS")), "trades": int(_num(r.get("NO_OF_TRADES")) or 0),
               "deliv_qty": int(_num(r.get("DELIV_QTY")) or 0) if _num(r.get("DELIV_QTY")) is not None else None,
               "deliv_pct": _num(r.get("DELIV_PER")), "date": d.isoformat(), "series": series}
        prev = best.get(code)
        if prev is None or _SERIES_PREF.index(series) < _SERIES_PREF.index(prev["series"]):
            best[code] = row
    return best


def _bhav_day(d):
    """Parsed bhavcopy for session date d, or None when NSE has no file (holiday / not yet published)."""
    key = d.isoformat()
    with _BHAV_LOCK:
        if key in _BHAV_MEM:
            return _BHAV_MEM[key]
        lock = _BHAV_DAY_LOCKS.setdefault(key, threading.Lock())
    with lock:
        with _BHAV_LOCK:
            if key in _BHAV_MEM:
                return _BHAV_MEM[key]
        stamp = d.strftime("%d%m%Y")
        path = net.cache_path("bhavcopy", "sec_bhavdata_full_%s.csv.gz" % stamp)
        missing = path[:-7] + ".missing"
        text = None
        if os.path.exists(path):
            try:
                with gzip.open(path, "rt", encoding="utf-8") as fh:
                    text = fh.read()
            except (OSError, EOFError):
                text = None
        if text is None and os.path.exists(missing):
            return None
        if text is None:
            try:
                raw = net.fetch(BHAV_URL % stamp, timeout=30)
            except net.NetError as e:
                if e.status == 404:
                    _record("nse-bhavcopy", "ok", "no file for %s" % d.isoformat())
                    if (market.now_ist().date() - d).days > 3:
                        net.write_atomic(missing, b"404")
                    return None
                _record("nse-bhavcopy", "rate_limited" if isinstance(e, net.RateLimited) else "error", str(e))
                raise
            _record("nse-bhavcopy", "ok")
            text = raw.decode("utf-8", "replace")
            if "SYMBOL" not in text[:200]:
                return None
            net.write_atomic(path, gzip.compress(text.encode("utf-8")))
        parsed = parse_bhavcopy(text)
        with _BHAV_LOCK:
            _BHAV_MEM[key] = parsed
            _BHAV_ORDER.append(key)
            while len(_BHAV_ORDER) > 200:
                _BHAV_MEM.pop(_BHAV_ORDER.pop(0), None)
        return parsed


def _bhav_days(days, workers=4):
    out = {}
    todo = list(days)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo) or 1))) as ex:
        for d, res in zip(todo, ex.map(_bhav_day, todo)):
            out[d] = res
    return out


def _bhav_series(sym, interval, lookback_days, now):
    if interval != "1d":
        raise NoData("the NSE bhavcopy has daily bars only")
    cap = int(os.environ.get("NSETRADER_BHAVCOPY_MAX_DAYS") or 120)
    span = min(int(lookback_days), cap)
    last = market.last_completed_session(now)
    days = market.trading_days(last - datetime.timedelta(days=span), last)
    code = symbols.nse_code(sym)
    got = _bhav_days(days)
    s = Series(sym, "1d", "nse-bhavcopy", adjusted=False, fetched_at=int(time.time()))
    for d in days:
        day = got.get(d)
        row = day.get(code) if day else None
        if not row:
            continue
        s.t.append(_daily_stamp(d))
        s.o.append(row["open"])
        s.h.append(row["high"])
        s.l.append(row["low"])
        s.c.append(row["close"])
        s.v.append(row["volume"])
    if not s.t:
        raise NoData("%s is not in the NSE bhavcopy for those dates" % code)
    s.notes.append("NSE bhavcopy: unadjusted prices, last %d calendar days only" % span)
    return s


def latest_bhavcopy(d=None):
    """{NSE code: {open, high, low, close, prev_close, volume, turnover_lakhs, deliv_pct, date, ...}} for
    session d, or for the latest session NSE has published (looking back up to 7 sessions)."""
    if d is not None:
        d = market._as_date(d)
        res = _bhav_day(d)
        if res is None:
            raise DataError("bhavcopy", "1d", [("nse-bhavcopy", "no bhavcopy for %s" % d.isoformat())])
        return res
    day = market.last_completed_session(market.now_ist())
    tried = []
    for _ in range(7):
        res = _bhav_day(day)
        if res:
            return res
        tried.append(day.isoformat())
        day = market.prev_trading_day(day)
    raise DataError("bhavcopy", "1d", [("nse-bhavcopy", "no file for %s" % ", ".join(tried))])


def _patch_daily(s, now, row_for_day, source):
    """Append up to 3 sessions missing at the end of a daily series from another source."""
    if s.interval != "1d" or not s.t:
        return s
    target = market.last_completed_session(now)
    last = s.date(len(s) - 1)
    missing = market.trading_days(last + datetime.timedelta(days=1), target)
    if not missing or len(missing) > 3:
        return s
    added = []
    for d in missing:
        try:
            row = row_for_day(d)
        except Exception:
            row = None
        if not row or row.get("close") is None:
            break
        prev = s.c[-1]
        pc = row.get("prev_close")
        if pc and prev and abs(pc / prev - 1) > 0.005:
            s.notes.append("%s is missing from %s and %s's previous close (%.2f) does not match %.2f "
                           "(corporate action?); not patched" % (d.isoformat(), s.provider, source, pc, prev))
            break
        s.t.append(_daily_stamp(d))
        s.o.append(_r(row.get("open") or row["close"]))
        s.h.append(_r(row.get("high") or row["close"]))
        s.l.append(_r(row.get("low") or row["close"]))
        s.c.append(_r(row["close"]))
        s.v.append(int(row.get("volume") or 0))
        added.append(d.isoformat())
    if added:
        s.last_bar_complete = True
        s.notes.append("%s added from %s (%s had not published %s yet)"
                       % (", ".join(added), source, s.provider, "them" if len(added) > 1 else "it"))
    return s


def _bhav_row(code):
    def get(d):
        day = _bhav_day(d)
        return day.get(code) if day else None
    return get


GAP_FILL_DAYS = 30          # interior gaps this recent (calendar days) are filled from NSE's daily files
GAP_FILL_MAX = 5


def _fill_recent_gaps(s, now, row_for_day, source):
    """Insert trading sessions missing INSIDE the last GAP_FILL_DAYS of a daily series (Moneycontrol's
    NIFTY 50 1D series on 1-Dec-2026 had 25-Nov and 1-Dec but not 26, 27 and 30 Nov) from NSE's own
    daily file for that session, when its previous close matches the bar before (within 0.5%)."""
    if s.interval != "1d" or len(s) < 2:
        return s
    have = {s.date(i) for i in range(len(s))}
    first = max(s.date(0), now.date() - datetime.timedelta(days=GAP_FILL_DAYS))
    missing = [d for d in market.trading_days(first, s.date(len(s) - 1)) if d not in have]
    if not missing:
        return s
    rows = {s.t[i]: (s.o[i], s.h[i], s.l[i], s.c[i], s.v[i]) for i in range(len(s))}
    added, skipped = [], []
    for d in missing[:GAP_FILL_MAX]:
        try:
            row = row_for_day(d)
        except Exception:
            row = None
        if not row or row.get("close") is None:
            skipped.append(d.isoformat())
            continue
        before = [t for t in rows if t < _daily_stamp(d)]
        prev = rows[max(before)][3] if before else None
        pc = row.get("prev_close")
        if pc and prev and abs(pc / prev - 1) > 0.005:
            skipped.append(d.isoformat())
            continue
        c = row["close"]
        rows[_daily_stamp(d)] = (_r(row.get("open") or c), _r(row.get("high") or c), _r(row.get("low") or c),
                                 _r(c), int(row.get("volume") or 0))
        added.append(d.isoformat())
    if added:
        complete = s.last_bar_complete
        ts = sorted(rows)
        s.t = ts
        s.o, s.h, s.l, s.c, s.v = ([rows[t][k] for t in ts] for k in range(5))
        s.last_bar_complete = complete
        s.notes.append("%s missing inside %s's daily series; filled from %s" % (", ".join(added), s.provider, source))
    left = skipped + [d.isoformat() for d in missing[GAP_FILL_MAX:]]
    if left:
        s.notes.append("%d recent session(s) missing from %s's daily series and not filled: %s"
                       % (len(left), s.provider, ", ".join(left)))
    return s


def _today_from_intraday(s, now, code, kind="stock"):
    """Append TODAY's daily bar built from Moneycontrol 1-minute bars when the 1D series (and the
    bhavcopy) do not have it yet: during the session it is forming (last_bar_complete False, close = the
    last 1-minute close); after the close its close is the official closing price from the 1-minute bar
    stamped at/after 15:30 (complete), or, before that bar exists, the last continuous trade (still
    marked incomplete). Volume is the sum of the session's continuous 1-minute bars (for a CAS stock on
    2026-08-03 .. 2026-12-04 that leaves out the closing auction). Every case is noted."""
    today = now.date()
    if s.interval != "1d" or not s.t or not market.is_trading_day(today) or now < market.session_open(today):
        return s
    last = s.date(len(s) - 1)
    if last >= today:
        return s
    if last != market.prev_trading_day(today):
        s.notes.append("today's daily bar was not built: the daily bars stop at %s, before the previous session"
                       % last.isoformat())
        return s
    try:
        j = _mc_raw(code, "1m", 1, now, kind)
        raw = _mc_to_series(j, s.symbol, "1m")
    except (net.NetError, NoData) as e:
        s.notes.append("today's daily bar is missing (Moneycontrol's daily series lags) and its 1-minute bars "
                       "failed: %s" % e)
        return s
    now_e = int(now.timestamp())
    close_e = int(market.session_close(today).timestamp())
    official = None
    for i, t in enumerate(raw.t):       # the closing-price bar: stamped 15:30 or later (15:31, 15:58/15:59)
        if t is not None and close_e <= t <= now_e and _ist_date(t) == today and raw.c[i] is not None:
            official = raw.c[i]
    m1 = _finish(raw, now, 1)
    idx = [i for i in range(len(m1)) if m1.date(i) == today]
    if not idx:
        s.notes.append("today's daily bar is missing (Moneycontrol's daily series lags) and there are no "
                       "1-minute bars for today yet")
        return s
    o, h = m1.o[idx[0]], max(m1.h[i] for i in idx)
    lo, c = min(m1.l[i] for i in idx), m1.c[idx[-1]]
    v = sum(m1.v[i] for i in idx)
    as_of = market.to_ist(min(now_e, m1.bar_end(idx[-1]))).strftime("%H:%M")
    if now_e >= close_e and official is not None:
        c, complete = official, True
        how = "the official close %s from its closing-price bar" % ("%.2f" % official)
    elif now_e >= close_e:
        complete = False
        how = ("the last continuous trade at %s; the official close is not out yet, so the bar counts as "
               "incomplete" % as_of)
    else:
        complete = False
        how = "still forming, as of %s IST" % as_of
    h, lo = max(h, c), min(lo, c)
    s.t.append(_daily_stamp(today))
    s.o.append(_r(o))
    s.h.append(_r(h))
    s.l.append(_r(lo))
    s.c.append(_r(c))
    s.v.append(int(v))
    s.last_bar_complete = complete
    vol_note = ""
    if kind == "stock" and market.CAS_START <= today < market.CAS_REVISED and symbols.is_fo(s.symbol):
        vol_note = "; volume leaves out the closing auction"
    s.notes.append("today's daily bar was built from %d Moneycontrol 1-minute bars (its daily series had not "
                   "published %s yet): %s%s" % (len(idx), today.isoformat(), how, vol_note))
    return s


# ------------------------------------------------------------------ fixtures

def fixture_dirs():
    raw = os.environ.get("NSETRADER_FIXTURES") or ""
    out = []
    for p in raw.split(os.pathsep):
        p = p.strip()
        if not p:
            continue
        if not os.path.isabs(p) and not os.path.isdir(p) and os.path.isdir(os.path.join(PROJECT_ROOT, p)):
            p = os.path.join(PROJECT_ROOT, p)
        out.append(p)
    return out


def _fixture_stem(symbol):
    return str(symbol).strip().replace(" ", "_")


def fixture_filename(symbol, interval, gz=True):
    """"RELIANCE.NS" + "1d" -> "RELIANCE.NS_1d.json.gz"; "NIFTY 50" -> "NIFTY_50_1d.json.gz"."""
    return "%s_%s.json%s" % (_fixture_stem(symbol), normalize_interval(interval), ".gz" if gz else "")


def _fixture_candidates(symbol, interval):
    stems = [_fixture_stem(symbol)]
    if symbol.endswith(".NS"):
        code = symbol[:-3]
        stems += [code, urllib.parse.quote(symbol, safe="-."), urllib.parse.quote(code, safe="-")]
    seen, out = set(), []
    for st in stems:
        for ext in (".json.gz", ".json"):
            name = "%s_%s%s" % (st, interval, ext)
            if name not in seen:
                seen.add(name)
                out.append(name)
    return out


def fixture_path(symbol, interval, dirs=None):
    for d in (dirs if dirs is not None else fixture_dirs()):
        for name in _fixture_candidates(symbol, interval):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


def read_fixture(path):
    """Load a fixture file (.json or .json.gz) into a Series."""
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                doc = json.load(fh)
        else:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
    except (OSError, EOFError, ValueError) as e:
        raise NoData("could not read fixture %s: %s" % (os.path.basename(path), e))
    try:
        return Series.from_dict(doc)
    except (ValueError, TypeError, KeyError) as e:
        raise NoData("fixture %s is not a Series: %s" % (os.path.basename(path), e))


def write_fixture(series, out_dir, gz=True):
    """Write Series.to_dict() as <out_dir>/<SYMBOL>_<interval>.json[.gz]; returns the path."""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, fixture_filename(series.symbol, series.interval, gz))
    body = json.dumps(series.to_dict(), separators=(",", ":")).encode("utf-8")
    net.write_atomic(path, gzip.compress(body, mtime=0) if gz else body)
    return path


def _same_symbol(a, b):
    if a == b:
        return True
    try:
        return symbols.normalize(a) == symbols.normalize(b)
    except ValueError:
        return _fixture_stem(a).upper() == _fixture_stem(b).upper()


def _fixture_series(sym, interval, lookback_days, now):
    dirs = fixture_dirs()
    if not dirs:
        raise NoData("NSETRADER_FIXTURES is not set")
    path = fixture_path(sym, interval, dirs)
    src_iv = interval
    if path is None:
        for finer in _FINER[interval]:
            path = fixture_path(sym, finer, dirs)
            if path:
                src_iv = finer
                break
    if path is None:
        raise NoData("no fixture %s in %s" % (fixture_filename(sym, interval), os.pathsep.join(dirs)))
    s = read_fixture(path)
    if not _same_symbol(s.symbol, sym):
        raise NoData("fixture %s holds %s, not %s" % (os.path.basename(path), s.symbol, sym))
    if s.interval != src_iv:
        raise NoData("fixture %s holds %s bars, not %s" % (os.path.basename(path), s.interval, src_iv))
    s.symbol = sym
    s.notes.append("fixture %s (provider at capture: %s)" % (os.path.basename(path), s.provider))
    s.provider = "fixture"
    if src_iv != interval:
        fine = _finish(s, now, lookback_days + 7, complete_only=True)
        return resample(fine, interval), True
    return s, False


# ------------------------------------------------------------------ registry and fallback

def _run_yahoo(sym, iv, lb, now):
    return _finish(_yahoo_series(sym, iv, lb, now), now, lb)


def _run_moneycontrol(sym, iv, lb, now):
    s, done = _mc_series(sym, iv, lb, now)
    if not done:
        s = _finish(s, now, lb)
    if iv == "1d":
        s = _fill_recent_gaps(s, now, _bhav_row(symbols.nse_code(sym)), "the NSE bhavcopy")
        s = _patch_daily(s, now, _bhav_row(symbols.nse_code(sym)), "NSE bhavcopy")
        s = _today_from_intraday(s, now, symbols.provider_code(sym, "moneycontrol"))
    return s


def _run_bhavcopy(sym, iv, lb, now):
    return _finish(_bhav_series(sym, iv, lb, now), now, lb)


def _run_fixture(sym, iv, lb, now):
    s, _resampled = _fixture_series(sym, iv, lb, now)
    return _finish(s, now, lb, complete_only=True)


PROVIDERS = {"yahoo": _run_yahoo, "moneycontrol": _run_moneycontrol, "nse-bhavcopy": _run_bhavcopy,
             "fixture": _run_fixture}


def _provider_list(interval, providers):
    explicit = providers is not None
    if explicit:
        names = providers.split(",") if isinstance(providers, str) else list(providers)
    else:
        env = os.environ.get("NSETRADER_PROVIDERS")
        if env and env.strip():
            names = env.split(",")
        elif os.environ.get("NSETRADER_FIXTURES"):
            names = ["fixture"]
        else:
            names = list(DEFAULT_PROVIDERS)
    names = [n.strip().lower() for n in names if n and n.strip()]
    for n in names:
        if n not in PROVIDERS:
            raise ValueError("unknown data provider %r; use %s" % (n, ", ".join(PROVIDERS)))
    if not explicit and interval == "1d" and "fixture" not in names and "nse-bhavcopy" not in names:
        names.append("nse-bhavcopy")
    return names


def _attempt(name, fn, attempts):
    """Run one provider call with breaker bookkeeping; returns the result or None."""
    until = _breaker_until(name)
    if until:
        attempts.append((name, "skipped: rate limited (HTTP 429), next try after %s IST"
                         % market.to_ist(until).strftime("%H:%M")))
        return None
    try:
        res = fn()
    except net.RateLimited as e:
        _trip(name, str(e))
        attempts.append((name, "HTTP 429 rate limited; skipping %s for 15 minutes" % name))
        return None
    except NoData as e:
        _record(name, "ok", str(e))
        attempts.append((name, str(e)))
        return None
    except net.NetError as e:
        _record(name, "error", str(e))
        attempts.append((name, str(e)))
        return None
    except (ValueError, KeyError, TypeError, IndexError, OSError) as e:
        _record(name, "error", "%s: %s" % (type(e).__name__, e))
        attempts.append((name, "%s: %s" % (type(e).__name__, e)))
        return None
    _record(name, "ok")
    return res


# ------------------------------------------------------------------ series cache

def _cache_file(sym, iv):
    return net.cache_path("series", iv, _fixture_stem(sym).replace("/", "_") + ".json.gz")


def _boundaries_crossed(a, b):
    """True if a session open (09:15) or close (+5 min) lies in (a, b]."""
    if b <= a:
        return False
    if (b - a).days > 10:
        return True
    d = a.date()
    while d <= b.date():
        if market.is_trading_day(d):
            for bt in (market.session_open(d), market.session_close(d) + datetime.timedelta(minutes=5)):
                if a < bt <= b:
                    return True
        d += datetime.timedelta(days=1)
    return False


def _in_session(dt):
    return market.is_trading_day(dt.date()) and market.OPEN <= dt.time() < market.CLOSE


def _fresh(meta, s, now):
    as_of = market.to_ist(meta["as_of"])
    if now <= as_of:
        return True
    if s.interval == "1d":
        if _boundaries_crossed(as_of, now):
            return False
        age = (now - as_of).total_seconds()
        last = s.date(len(s) - 1) if s.t else None
        if last is not None and _in_session(now) and (last < now.date() or not s.last_bar_complete):
            return age < DAILY_FORMING_FRESH_S      # today's daily bar is forming (or missing): re-check
        if last is not None and (last < market.last_completed_session(now) or not s.last_bar_complete):
            return age < 1800
        return True
    if (now - as_of).total_seconds() <= 60:
        return True
    if _in_session(as_of) or _in_session(now) or _boundaries_crossed(as_of, now):
        return False
    # stored after the close: fresh until the next open, unless the latest session stopped early or is
    # missing (the provider may fill the hole later): then re-checked every GAP_RECHECK_S
    if s.t and (now - as_of).total_seconds() >= GAP_RECHECK_S:
        last_d = s.date(len(s) - 1)
        try:
            missing = last_d < market.last_completed_session(as_of)
        except Exception:  # noqa: BLE001 - calendar outside the known years
            missing = False
        if missing or any(d == last_d for d, _ in _short_sessions(s, int(as_of.timestamp()))):
            return False
    return True


def _cache_get(sym, iv, lookback_days, names, now):
    path = _cache_file(sym, iv)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            doc = json.load(fh)
        meta = doc["meta"]
        s = Series.from_dict(doc["series"])
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        return None
    if s.provider not in names or int(meta.get("lookback_days", 0)) < int(lookback_days):
        return None
    if not _fresh(meta, s, now):
        return None
    out = _finish(s, now, lookback_days)
    if not out.t:
        return None
    # a bar still forming when the copy was stored stays incomplete, even if it has ended since; so does a
    # daily bar stored as incomplete after its end (today's bar built before the official close was out)
    stored_complete = bool(s.last_bar_complete) or s.t[-1] != out.t[-1]
    out.last_bar_complete = stored_complete and \
        out.bar_end(len(out) - 1) <= min(int(now.timestamp()), int(meta["as_of"]))
    return out


def _cache_put(s, lookback_days, now):
    try:
        doc = {"meta": {"lookback_days": int(lookback_days), "as_of": int(now.timestamp()),
                        "stored_at": int(time.time())}, "series": s.to_dict()}
        net.write_atomic(_cache_file(s.symbol, s.interval),
                         gzip.compress(json.dumps(doc, separators=(",", ":")).encode("utf-8")))
    except OSError:
        pass


# ------------------------------------------------------------------ corporate actions the provider did not adjust

# Moneycontrol adjusts splits and bonuses, but not every demerger: VEDL (ex 30-Apr-2026, daily AND intraday, the
# 29-Apr daily bar even carried the ex-date's open as its close), ABFRL (ex 22-May-2025) and RAYMOND (ex 14-May-2025)
# keep their pre-demerger prices, while TMPV, SIEMENS and ITC were adjusted (checked 2026-12-03). A session whose
# close is below CA_LOW or above CA_HIGH times the previous one is beyond NSE's price bands for almost every stock;
# NSE's own daily file then names the ex-date (the session whose OPEN, set in the special pre-open session, is that
# far from its PREV_CLOSE) and the factor open / prev_close, the ratio NSE itself uses. Every bar before the ex-date
# is multiplied by it (volumes stay: a demerger does not change the share count), the two sessions around it are
# rewritten from NSE's file, and `notes` says so. Unconfirmed gaps are left as they are, with a note.
CA_LOW = 0.55
CA_HIGH = 1.8
CA_RETRY_S = 600
_CA_MEMO = {}
_CA_LOCK = threading.Lock()


def _out_of_band(ratio):
    return not (CA_LOW <= ratio <= CA_HIGH)


def _session_last_closes(s):
    """[(date, first index, last index)] per session, in order."""
    out = []
    for i, t in enumerate(s.t):
        d = _ist_date(t)
        if out and out[-1][0] == d:
            out[-1][2] = i
        else:
            out.append([d, i, i])
    return out


def _ca_candidates(s):
    """Session dates whose close is out of band against the previous session's close."""
    sess = _session_last_closes(s)
    out = []
    for k in range(1, len(sess)):
        prev, cur = s.c[sess[k - 1][2]], s.c[sess[k][2]]
        if prev and prev > 0 and cur > 0 and _out_of_band(cur / prev):
            out.append(sess[k][0])
    return out


def _ca_confirm(code, d):
    """{"ex", "factor", "row", "prev_row"} from NSE's daily files for a gap seen on session d, or None."""
    key = (code, d.isoformat())
    now = time.time()
    with _CA_LOCK:
        hit = _CA_MEMO.get(key)
        if hit and (hit[1] is not None or now - hit[0] < CA_RETRY_S):
            return hit[1]
    found = None
    try:
        for ex in (d, market.next_trading_day(d)):
            if ex > market.now_ist().date():
                break
            row = (_bhav_day(ex) or {}).get(code)
            if not row or not row.get("open") or not row.get("prev_close"):
                continue
            if _out_of_band(row["open"] / row["prev_close"]):
                prev_row = (_bhav_day(market.prev_trading_day(ex)) or {}).get(code)
                found = {"ex": ex, "factor": row["open"] / row["prev_close"], "row": row, "prev_row": prev_row}
                break
    except Exception:  # noqa: BLE001 (network, parsing): the gap stays unconfirmed
        found = None
    with _CA_LOCK:
        _CA_MEMO[key] = (now, found)
    return found


def _set_bar(s, i, row, f=1.0):
    s.o[i], s.h[i], s.l[i], s.c[i] = (_r(row["open"] * f), _r(row["high"] * f), _r(row["low"] * f),
                                      _r(row["close"] * f))
    if row.get("volume") is not None:
        s.v[i] = int(row["volume"])


def _fmt_day(d):
    return "%d %s %d" % (d.day, d.strftime("%b"), d.year)


def drop_nonpositive(s):
    """`s` without bars that carry a price <= 0 (Moneycontrol's placeholders while a special pre-open session runs:
    VEDL's 5-minute bars 09:15-09:30 on its demerger ex-date, 30-Apr-2026, were all 0.0), noted; `s` itself when
    there are none."""
    bad = [i for i in range(len(s)) if min(s.o[i], s.h[i], s.l[i], s.c[i]) <= 0]
    if not bad:
        return s
    keep = [i for i in range(len(s)) if i not in set(bad)]
    out = s._take(keep, s.last_bar_complete if keep and keep[-1] == len(s) - 1 else True)
    days = sorted({_fmt_day(s.date(i)) for i in bad})
    out.notes.append("dropped %d bar(s) with a zero price (provider placeholders) on %s"
                     % (len(bad), ", ".join(days[:5]) + (" ..." if len(days) > 5 else "")))
    return out


def corporate_adjust(s):
    """A copy of `s` with every confirmed, unadjusted corporate-action gap back-adjusted (see above); `s` itself
    when there is nothing to do. Only provider-adjusted stock series are touched (not the raw bhavcopy, which
    smc.unadjusted_start handles, nor fixtures, which must stay offline)."""
    if (not len(s) or not s.adjusted or s.provider in ("fixture", "nse-bhavcopy")
            or not str(s.symbol).endswith(".NS")):
        return s
    cands = _ca_candidates(s)
    if not cands:
        return s
    code = symbols.nse_code(s.symbol)
    out = s._take(list(range(len(s))))
    for d in reversed(cands):
        info = _ca_confirm(code, d)
        if info is None:
            out.notes.append("a %s move on %s looks like a corporate action the provider did not adjust, but "
                             "NSE's daily file could not confirm it; the bars before it are left unadjusted"
                             % ("one-session", _fmt_day(d)))
            continue
        ex, f = info["ex"], info["factor"]
        prev_day = market.prev_trading_day(ex)
        sess = _session_last_closes(out)
        for day, first, last in sess:
            if day >= ex:
                break
            for i in range(first, last + 1):
                out.o[i], out.h[i], out.l[i], out.c[i] = (_r(out.o[i] * f), _r(out.h[i] * f), _r(out.l[i] * f),
                                                          _r(out.c[i] * f))
        by_day = {day: (first, last) for day, first, last in sess}
        if out.interval == "1d":
            if info.get("prev_row") and prev_day in by_day:
                _set_bar(out, by_day[prev_day][0], info["prev_row"], f)
            if ex in by_day:
                i = by_day[ex][0]
                if out.o[i] <= 0 or abs(out.c[i] / info["row"]["close"] - 1) > 0.005:
                    _set_bar(out, i, info["row"])
        out.notes.append("prices before %s multiplied by %.4f for a corporate action (likely a demerger) the provider "
                         "had not adjusted: NSE's ex-date open %s / previous close %s"
                         % (_fmt_day(ex), f, market.format_inr(info["row"]["open"]),
                            market.format_inr(info["row"]["prev_close"])))
    return out


# ------------------------------------------------------------------ public API

def get_series(symbol, interval, lookback_days, *, providers=None, use_cache=True):
    """Bars for one NSE symbol; see the module docstring for providers, fallback and caching."""
    sym = symbols.normalize(symbol)
    iv = normalize_interval(interval)
    lookback_days = int(lookback_days)
    if lookback_days <= 0:
        raise ValueError("lookback_days must be positive")
    names = _provider_list(iv, providers)
    now = market.now_ist()
    if use_cache and names != ["fixture"]:
        hit = _cache_get(sym, iv, lookback_days, names, now)
        if hit is not None:
            return corporate_adjust(drop_nonpositive(hit))
    attempts = []
    for name in names:
        fn = PROVIDERS[name]
        s = _attempt(name, lambda: fn(sym, iv, lookback_days, now), attempts)
        if s is None:
            continue
        if not len(s):
            attempts.append((name, "no bars in the requested range"))
            continue
        s.notes = ["%s: %s" % a for a in attempts] + s.notes
        if use_cache and name != "fixture":
            _cache_put(s, lookback_days, now)
        return corporate_adjust(drop_nonpositive(s))
    raise DataError(sym, iv, attempts)


def get_many(symbols_, interval, lookback_days, *, workers=6, progress=None, providers=None, use_cache=True):
    """{symbol: Series | Exception} in input order; progress(done, total, symbol) runs in worker threads."""
    items = list(symbols_)
    total = len(items)
    lock = threading.Lock()
    counter = [0]
    results = [None] * total

    def one(i, raw):
        try:
            key = symbols.normalize(raw)
        except ValueError as e:
            key, res = raw, e
        else:
            try:
                res = get_series(key, interval, lookback_days, providers=providers, use_cache=use_cache)
            except Exception as e:  # each symbol reports its own failure
                res = e
        results[i] = (key, res)
        with lock:
            counter[0] += 1
            done = counter[0]
        if progress is not None:
            try:
                progress(done, total, key)
            except Exception:
                pass

    if total:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(int(workers), total))) as ex:
            list(ex.map(lambda a: one(*a), enumerate(items)))
    out = {}
    for pair in results:
        if pair is not None:
            out[pair[0]] = pair[1]
    return out


# ------------------------------------------------------------------ indices

INDEX_CODES = {
    "NIFTY 50": {"yahoo": "^NSEI", "moneycontrol": "in;NSX", "nse": "Nifty 50"},
    "NIFTY BANK": {"yahoo": "^NSEBANK", "moneycontrol": "in;nbx", "nse": "Nifty Bank"},
    "NIFTY NEXT 50": {"yahoo": "^NSMIDCP", "nse": "Nifty Next 50"},
    "NIFTY 100": {"yahoo": "^CNX100", "nse": "Nifty 100"},
    "NIFTY 200": {"yahoo": "^CNX200", "nse": "Nifty 200"},
    "NIFTY 500": {"yahoo": "^CRSLDX", "nse": "Nifty 500"},
}
INDEX_ALL_URL = "https://archives.nseindia.com/content/indices/ind_close_all_%s.csv"
_IDX_MEM = {}
_IDX_LOCK = threading.Lock()


def _index_key(name):
    k = " ".join(str(name or "NIFTY 50").upper().replace("_", " ").split())
    k = {"NIFTY": "NIFTY 50", "NIFTY50": "NIFTY 50", "^NSEI": "NIFTY 50", "BANKNIFTY": "NIFTY BANK",
         "BANK NIFTY": "NIFTY BANK", "NIFTYBANK": "NIFTY BANK", "^NSEBANK": "NIFTY BANK"}.get(k, k)
    return k


def _index_day(d):
    """{index name upper: {open, high, low, close, volume, prev_close}} for session d, or None."""
    key = d.isoformat()
    with _IDX_LOCK:
        if key in _IDX_MEM:
            return _IDX_MEM[key]
    stamp = d.strftime("%d%m%Y")
    path = net.cache_path("indices", "ind_close_all_%s.csv" % stamp)
    missing = path + ".missing"
    text = None
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    elif os.path.exists(missing):
        return None
    else:
        try:
            raw = net.fetch(INDEX_ALL_URL % stamp, timeout=20)
        except net.NetError as e:
            if e.status == 404:
                if (market.now_ist().date() - d).days > 3:
                    net.write_atomic(missing, b"404")
                return None
            raise
        text = raw.decode("utf-8", "replace")
        if "Index Name" not in text[:200]:
            return None
        net.write_atomic(path, text.encode("utf-8"))
    out = {}
    for raw in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        nm = (r.get("Index Name") or "").upper()
        close = _num(r.get("Closing Index Value"))
        if not nm or close is None:
            continue
        pts = _num(r.get("Points Change"))
        out[" ".join(nm.split())] = {"open": _num(r.get("Open Index Value")), "high": _num(r.get("High Index Value")),
                                     "low": _num(r.get("Low Index Value")), "close": close,
                                     "volume": int(_num(r.get("Volume")) or 0),
                                     "prev_close": (close - pts) if pts is not None else None}
    with _IDX_LOCK:
        _IDX_MEM[key] = out
    return out


def _index_row(nse_name):
    want = nse_name.upper()

    def get(d):
        day = _index_day(d)
        return day.get(want) if day else None
    return get


def _index_from_archives(key, nse_name, lookback_days, now):
    last = market.last_completed_session(now)
    days = market.trading_days(last - datetime.timedelta(days=int(lookback_days)), last)
    want = nse_name.upper()
    rows = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for d, day in zip(days, ex.map(_index_day, days)):
            if day and want in day:
                rows[d] = day[want]
    if not rows:
        raise NoData("%s is not in NSE's daily index files" % nse_name)
    s = Series(key, "1d", "nse-bhavcopy", adjusted=True, fetched_at=int(time.time()))
    for d in sorted(rows):
        r = rows[d]
        s.t.append(_daily_stamp(d))
        s.o.append(r["open"] if r["open"] is not None else r["close"])
        s.h.append(r["high"] if r["high"] is not None else r["close"])
        s.l.append(r["low"] if r["low"] is not None else r["close"])
        s.c.append(r["close"])
        s.v.append(r["volume"])
    s.notes.append("NSE daily index files (ind_close_all)")
    return s


def index_series(name="NIFTY 50", interval="1d", lookback_days=400, *, providers=None, use_cache=True):
    """An index as a Series (symbol = "NIFTY 50"), or None when every source fails."""
    key = _index_key(name)
    iv = normalize_interval(interval)
    codes = INDEX_CODES.get(key, {"nse": key})
    names = _provider_list(iv, providers)
    now = market.now_ist()
    lb = int(lookback_days)
    if use_cache and names != ["fixture"]:
        hit = _cache_get(key, iv, lb, [n for n in names] + ["nse-bhavcopy"], now)
        if hit is not None:
            return hit
    attempts = []

    def yahoo():
        if "yahoo" not in codes:
            raise NoData("no Yahoo code for %s" % key)
        s, _m = _parse_yahoo(_yahoo_fetch(codes["yahoo"], iv, lb, now), key, iv)
        return _finish(s, now, lb)

    def moneycontrol():
        if "moneycontrol" not in codes:
            raise NoData("no Moneycontrol code for %s" % key)
        s, done = _mc_series(key, iv, lb, now, code=codes["moneycontrol"], kind="index", out_symbol=key)
        if not done:
            s = _finish(s, now, lb)
        if iv == "1d" and codes.get("nse"):
            s = _fill_recent_gaps(s, now, _index_row(codes["nse"]), "NSE's daily index file")
            s = _patch_daily(s, now, _index_row(codes["nse"]), "NSE daily index file")
        if iv == "1d":
            s = _today_from_intraday(s, now, codes["moneycontrol"], "index")
        return s

    def archives():
        if iv != "1d":
            raise NoData("NSE's index files are daily only")
        return _finish(_index_from_archives(key, codes.get("nse") or key, lb, now), now, lb)

    def fixture():
        s, _done = _fixture_series(key, iv, lb, now)
        return _finish(s, now, lb, complete_only=True)

    table = {"yahoo": yahoo, "moneycontrol": moneycontrol, "nse-bhavcopy": archives, "fixture": fixture}
    for n in names:
        s = _attempt(n, table[n], attempts)
        if s is not None and len(s):
            s.adjusted = True
            s.notes = ["%s: %s" % a for a in attempts] + s.notes
            if use_cache and n != "fixture":
                _cache_put(s, lb, now)
            return s
    return None


# ------------------------------------------------------------------ quotes

def _prev_close_for(sym, session_date):
    try:
        d = get_series(sym, "1d", 20)
    except DataError:
        return None
    for i in range(len(d) - 1, -1, -1):
        if d.date(i) < session_date:
            return d.c[i]
    return None


def _quote_dict(sym, price, prev, when, provider):
    chg = None
    if prev:
        chg = round((price / prev - 1) * 100, 2)
    return {"symbol": sym, "price": _r(price), "prev_close": None if prev is None else _r(prev),
            "change_pct": chg, "time": market.as_ist(when).replace(microsecond=0).isoformat(),
            "provider": provider, "delayed": True}


def quote(symbol):
    """{"symbol","price","prev_close","change_pct","time","provider","delayed": True}"""
    sym = symbols.normalize(symbol)
    now = market.now_ist()
    names = _provider_list("1d", None)
    attempts = []

    def yahoo():
        payload = _yahoo_fetch(sym, "1m", 2, now)
        s, meta = _parse_yahoo(payload, sym, "1m")
        price = meta.get("regularMarketPrice")
        if price is None:
            if not s.c:
                raise NoData("Yahoo gave no price")
            price = s.c[-1]
        when = market.to_ist(meta.get("regularMarketTime") or (s.t[-1] if s.t else now.timestamp()))
        prev = meta.get("previousClose") or meta.get("chartPreviousClose")
        return _quote_dict(sym, price, prev, when, "yahoo")

    def moneycontrol():
        j = _mc_raw(symbols.provider_code(sym, "moneycontrol"), "1m", 3, now)
        ts = j.get("t") or []
        idx = [i for i, t in enumerate(ts) if market.is_trading_day(_ist_date(t)) and t <= now.timestamp()]
        if not idx:
            raise NoData("Moneycontrol gave no recent bars")
        i = idx[-1]
        start = market.to_ist(ts[i])
        close_dt = market.session_close(start.date())
        # the bar stamped 15:30/15:31 is the official closing price
        when = close_dt if start >= close_dt else min(start + datetime.timedelta(minutes=1), now)
        prev = _prev_close_for(sym, start.date())
        if now >= close_dt and start.time() < datetime.time(15, 29):
            # the session is over but the 1-minute data stopped early: use NSE's official close
            try:
                row = (_bhav_day(start.date()) or {}).get(symbols.nse_code(sym))
            except net.NetError:
                row = None
            if row:
                q = _quote_dict(sym, row["close"], row.get("prev_close") or prev, close_dt, "nse-bhavcopy")
                q["notes"] = ["Moneycontrol's 1-minute bars stop at %s; official close from the NSE bhavcopy"
                              % start.strftime("%H:%M")]
                return q
        return _quote_dict(sym, j["c"][i], prev, when, "moneycontrol")

    def bhavcopy():
        rows = latest_bhavcopy()
        row = rows.get(symbols.nse_code(sym))
        if not row:
            raise NoData("%s is not in the latest bhavcopy" % sym)
        when = market.session_close(row["date"])
        return _quote_dict(sym, row["close"], row.get("prev_close"), when, "nse-bhavcopy")

    def fixture():
        for iv in ("1m", "5m", "1d"):
            try:
                s, _d = _fixture_series(sym, iv, 10, now)
            except NoData:
                continue
            s = _finish(s, now, 10, complete_only=True)
            if not s.t:
                continue
            d = s.date(len(s) - 1)
            if iv == "1d":
                prev = s.c[-2] if len(s) > 1 else None
                return _quote_dict(sym, s.c[-1], prev, market.session_close(d), "fixture")
            price, when, prev = s.c[-1], market.to_ist(s.bar_end(len(s) - 1)), None
            try:
                ds, _x = _fixture_series(sym, "1d", 30, now)
                ds = _finish(ds, now, 30, complete_only=True)
                prev = next((ds.c[k] for k in range(len(ds) - 1, -1, -1) if ds.date(k) < d), None)
                if ds.t and ds.date(len(ds) - 1) == d:
                    # the session is over: its official close (the auction price for CAS stocks)
                    price, when = ds.c[-1], market.session_close(d)
            except NoData:
                pass
            return _quote_dict(sym, price, prev, when, "fixture")
        raise NoData("no fixture for %s" % sym)

    table = {"yahoo": yahoo, "moneycontrol": moneycontrol, "nse-bhavcopy": bhavcopy, "fixture": fixture}
    for n in names:
        q = _attempt(n, table[n], attempts)
        if q is not None:
            if attempts:
                q["notes"] = ["%s: %s" % a for a in attempts] + q.get("notes", [])
            return q
    raise DataError(sym, "quote", attempts)


# ------------------------------------------------------------------ corporate events

def _nse_get(path, max_age_s=6 * 3600):
    url = net.NSE_API + path

    def produce():
        return net.fetch(url, session=net.nse_session(), timeout=20)

    raw = net.cached("nse/" + path, max_age_s, produce)
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        # an HTML answer: drop it from the cache so the next call tries again
        try:
            os.remove(net._key_path("nse/" + path))
        except OSError:
            pass
        raise net.NetError("NSE answered HTML for %s" % path.split("?")[0], status=200)


def _parse_nse_date(s):
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s[:11], fmt).date()
        except ValueError:
            continue
    return None


def corporate_events(symbol):
    """Upcoming results / board meetings / corporate actions for one symbol from NSE, sorted by date:
    [{"date","type": "board_meeting"|"corporate_action","purpose","description","source"}]. [] on failure."""
    try:
        code = symbols.nse_code(symbol)
    except ValueError:
        return []
    today = market.now_ist().date()
    q = urllib.parse.quote(code, safe="-")
    feeds = (
        ("event-calendar?index=equities&symbol=%s" % q, "date", "symbol", "board_meeting",
         "purpose", "bm_desc", "NSE event calendar"),
        ("corporate-board-meetings?index=equities&symbol=%s" % q, "bm_date", "bm_symbol", "board_meeting",
         "bm_purpose", "bm_desc", "NSE board meetings"),
        ("corporates-corporateActions?index=equities&symbol=%s" % q, "exDate", "symbol", "corporate_action",
         "subject", None, "NSE corporate actions"),
    )
    out, ok, errors = [], 0, []
    for path, date_key, sym_key, kind, purpose_key, desc_key, source in feeds:
        try:
            rows = _nse_get(path)
            ok += 1
        except Exception as e:
            errors.append("%s: %s" % (path.split("?")[0], e))
            continue
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict):
                continue
            d = _parse_nse_date(r.get(date_key))
            if not d or d < today or (r.get(sym_key) or code) != code:
                continue
            if desc_key:
                desc = r.get(desc_key)
            else:
                desc = "ex-date %s, record date %s" % (r.get("exDate"), r.get("recDate"))
            out.append({"date": d.isoformat(), "type": kind, "purpose": r.get(purpose_key),
                        "description": desc, "source": source})
    if ok:
        _record("nse", "ok")
    elif errors:
        _record("nse", "error", "; ".join(errors))
    seen, uniq = set(), []
    for e in sorted(out, key=lambda e: (e["date"], e["type"], e["source"] != "NSE event calendar")):
        k = (e["date"], e["type"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    return uniq
