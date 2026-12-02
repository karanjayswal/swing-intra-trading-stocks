"""Daily US bars for nsetrader.us: Nasdaq first, CNBC as the fallback, a breaker on HTTP 429.

Verified from this network on 2026-12-01 (through nsetrader.net and the proxy CA bundle):
  - api.nasdaq.com/api/quote/<T>/historical?assetclass=stocks&fromdate=YYYY-MM-DD&limit=9999&todate=YYYY-MM-DD
    answers 200 JSON with a desktop-browser User-Agent plus Origin/Referer https://www.nasdaq.com
    (~1.3-2.7 s). Rows are newest first, "MM/DD/YYYY", "$352.18", "7,359,634"; split-adjusted (NVDA's
    2023 closes are ~$14). `todate` must be today: a window that ends in the past answered 0 rows.
    A share class uses a dot (BRK.B; the answer's symbol is "BRK/B"; "BRK%2FB" is 404). PRIMARY.
  - ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=<T> answers 200 JSON with 500 daily bars (two
    years, despite the name; "5Y" is weekly), strings for prices, tradeTime "YYYYMMDD000000",
    split-adjusted, BRK.B works. FALLBACK.
  - query1.finance.yahoo.com v8 chart: HTTP 429 (as for NSE). stooq.com/q/d/l/?s=aapl.us&i=d: HTTP 200 with
    an HTML "requires JavaScript to verify your browser" page (also with &apikey=); stooq's quote CSV
    /q/l/: 404. cdn.cboe.com delayed_quotes historical: 403. priceapi.moneycontrol.com usMarket: 404.

    load(ticker, *, now=None, source=None, providers=("nasdaq", "cnbc"), breaker=None, assetclass="stocks") -> Bars
    parse_nasdaq(raw, ticker) -> Bars;  parse_cnbc(raw, ticker) -> Bars;  parse_csv(raw, ticker) -> Bars
    Breaker()  per run: a provider that answers 429 (or 4 failures in a row) is skipped for the rest

Bars hold only completed sessions: a bar dated after market.last_completed_session(now) (today's,
still forming) is dropped before anything is cached or analysed.

Cache: net.cache_path("us", "prices", "<provider>-<TICKER>.csv"), a compact CSV. It is used as is
when its last bar is the last completed session; otherwise it is refetched, at most every 20 minutes
(the provider can lag the close). A failed fetch falls back to the stale copy with a note.
"""

import datetime as _dt
import json
import threading
import urllib.parse

from nsetrader import net
from nsetrader.us import market
from nsetrader.us.sources import Source, OfflineMissing, cache_read, cache_write, cache_age

__all__ = ["Bars", "PriceError", "Breaker", "load", "parse_nasdaq", "parse_cnbc", "parse_csv", "to_csv",
           "nasdaq_url", "cnbc_url", "PROVIDERS", "normalize_ticker"]

PROVIDERS = ("nasdaq", "cnbc")
NASDAQ_HEADERS = {"Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com",
                  "Referer": "https://www.nasdaq.com/"}
LOOKBACK_DAYS = 760
REFETCH_S = 20 * 60


class PriceError(Exception):
    pass


class Bars:
    """Daily bars, oldest first. d: list[date]; o, h, l, c, v: list[float]."""

    def __init__(self, ticker, provider, d, o, h, l, c, v):  # noqa: E741
        self.ticker = ticker
        self.provider = provider
        self.d, self.o, self.h, self.l, self.c, self.v = d, o, h, l, c, v
        self.note = None
        self.cached = False

    def __len__(self):
        return len(self.c)

    @property
    def last_date(self):
        return self.d[-1] if self.d else None

    def upto(self, last_date):
        """A copy without bars after last_date."""
        k = len(self.d)
        while k and self.d[k - 1] > last_date:
            k -= 1
        b = Bars(self.ticker, self.provider, self.d[:k], self.o[:k], self.h[:k], self.l[:k], self.c[:k],
                 self.v[:k])
        b.note = self.note
        b.cached = self.cached
        return b


def normalize_ticker(t):
    """"brk-b" / "BRK/B" / "BRK.B" -> "BRK.B"; "aapl" -> "AAPL"."""
    t = str(t or "").strip().upper().replace("/", ".")
    if "-" in t and len(t.split("-")[-1]) == 1:
        t = t.replace("-", ".")
    return t


def nasdaq_url(ticker, today, assetclass="stocks"):
    frm = today - _dt.timedelta(days=LOOKBACK_DAYS)
    return ("https://api.nasdaq.com/api/quote/%s/historical?assetclass=%s&fromdate=%s&limit=9999&todate=%s"
            % (urllib.parse.quote(ticker, safe="."), assetclass, frm.isoformat(), today.isoformat()))


def cnbc_url(ticker):
    return "https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=%s" % urllib.parse.quote(ticker, safe=".")


def _num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).replace("$", "").replace(",", "").strip()
    if not s or s.upper() in ("N/A", "NA", "--", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _build(ticker, provider, rows):
    """rows: (date, o, h, l, c, v) in any order, possibly with duplicates and gaps."""
    seen = {}
    for r in rows:
        d, o, h, l, c, v = r  # noqa: E741
        if d is None or c is None or c <= 0:
            continue
        o = o if o and o > 0 else c
        h = max(x for x in (h, o, c) if x)
        l = min(x for x in (l, o, c) if x)  # noqa: E741
        seen[d] = (o, h, l, c, v or 0.0)
    ds = sorted(seen)
    if not ds:
        raise PriceError("%s: no usable bars from %s" % (ticker, provider))
    return Bars(ticker, provider, ds, [seen[d][0] for d in ds], [seen[d][1] for d in ds],
                [seen[d][2] for d in ds], [seen[d][3] for d in ds], [seen[d][4] for d in ds])


def parse_nasdaq(raw, ticker):
    try:
        doc = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    except ValueError:
        raise PriceError("%s: Nasdaq did not answer JSON" % ticker)
    data = (doc or {}).get("data") or {}
    rows = ((data.get("tradesTable") or {}).get("rows")) or []
    if not rows:
        msg = ((doc or {}).get("status") or {}).get("bCodeMessage")
        raise PriceError("%s: Nasdaq has no bars%s" % (ticker, " (%s)" % msg if msg else ""))
    out = []
    for r in rows:
        try:
            d = _dt.datetime.strptime(r.get("date", ""), "%m/%d/%Y").date()
        except ValueError:
            continue
        out.append((d, _num(r.get("open")), _num(r.get("high")), _num(r.get("low")), _num(r.get("close")),
                    _num(r.get("volume"))))
    return _build(ticker, "nasdaq", out)


def parse_cnbc(raw, ticker):
    try:
        doc = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    except ValueError:
        raise PriceError("%s: CNBC did not answer JSON" % ticker)
    bars = ((doc or {}).get("barData") or {}).get("priceBars") or []
    if not bars:
        raise PriceError("%s: CNBC has no bars" % ticker)
    out = []
    for b in bars:
        tt = str(b.get("tradeTime") or "")
        try:
            d = _dt.date(int(tt[:4]), int(tt[4:6]), int(tt[6:8]))
        except ValueError:
            continue
        out.append((d, _num(b.get("open")), _num(b.get("high")), _num(b.get("low")), _num(b.get("close")),
                    _num(b.get("volume"))))
    return _build(ticker, "cnbc", out)


def to_csv(bars):
    lines = ["date,open,high,low,close,volume"]
    for i in range(len(bars)):
        lines.append("%s,%.4f,%.4f,%.4f,%.4f,%d" % (bars.d[i].isoformat(), bars.o[i], bars.h[i], bars.l[i],
                                                   bars.c[i], int(bars.v[i] or 0)))
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_csv(raw, ticker, provider="csv"):
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    out = []
    for line in text.splitlines():
        if not line or line.startswith(("date", "#")):
            continue
        p = line.split(",")
        if len(p) < 6:
            continue
        try:
            out.append((_dt.date.fromisoformat(p[0]), _num(p[1]), _num(p[2]), _num(p[3]), _num(p[4]), _num(p[5])))
        except ValueError:
            continue
    return _build(ticker, provider, out)


class Breaker:
    """Skips a provider for the rest of a run after a 429 or `trip_after` failures in a row."""

    def __init__(self, trip_after=4):
        self.trip_after = trip_after
        self.lock = threading.Lock()
        self.fails = {}
        self.open = {}

    def allowed(self, provider):
        with self.lock:
            return provider not in self.open

    def ok(self, provider):
        with self.lock:
            self.fails[provider] = 0

    def fail(self, provider, err):
        with self.lock:
            if isinstance(err, net.RateLimited):
                self.open[provider] = "HTTP 429 (rate limited)"
                return
            if isinstance(err, PriceError):
                return  # the ticker has no data there; not the provider's fault
            self.fails[provider] = self.fails.get(provider, 0) + 1
            if self.fails[provider] >= self.trip_after:
                self.open[provider] = "%d failures in a row (last: %s)" % (self.fails[provider], err)

    def state(self):
        with self.lock:
            return dict(self.open)


def _fetch(provider, ticker, today, source, assetclass="stocks"):
    if provider == "nasdaq":
        raw = source.get(nasdaq_url(ticker, today, assetclass), headers=NASDAQ_HEADERS, name="prices/nasdaq-%s.json" % ticker,
                         timeout=25)
        return parse_nasdaq(raw, ticker)
    if provider == "cnbc":
        raw = source.get(cnbc_url(ticker), name="prices/cnbc-%s.json" % ticker, timeout=25)
        return parse_cnbc(raw, ticker)
    raise ValueError("unknown provider %r" % provider)


def load(ticker, *, now=None, source=None, providers=PROVIDERS, breaker=None, use_cache=True, assetclass="stocks"):
    """Completed daily bars for `ticker` (about two years). Raises PriceError when nothing works.
    assetclass: "stocks", or "etf" for an exchange-traded fund such as SPY (Nasdaq's historical API needs it).

    Offline (source.offline): prices/<TICKER>.csv first, then prices/nasdaq-<T>.json, prices/cnbc-<T>.json."""
    ticker = normalize_ticker(ticker)
    source = source or Source()
    breaker = breaker or Breaker()
    n = market.now_et(now)
    last_session = market.last_completed_session(n)
    if source.offline:
        try:
            raw = source.get("file:prices/%s.csv" % ticker, name="prices/%s.csv" % ticker)
            return parse_csv(raw, ticker, provider="fixture").upto(last_session)
        except OfflineMissing:
            pass
    errors = []
    stale = None
    for provider in providers:
        key = ("prices", "%s-%s.csv" % (provider, ticker.replace(".", "_")))
        if use_cache and not source.offline:
            raw = cache_read(*key)
            if raw:
                try:
                    cached = parse_csv(raw, ticker, provider=provider).upto(last_session)
                    age = cache_age(*key)
                    if cached.last_date >= last_session or (age is not None and age < REFETCH_S):
                        cached.provider = provider
                        cached.cached = True
                        return cached
                    stale = stale or cached
                except PriceError:
                    pass
        if not breaker.allowed(provider):
            errors.append("%s skipped (%s)" % (provider, breaker.state().get(provider)))
            continue
        try:
            bars = _fetch(provider, ticker, n.date(), source, assetclass).upto(last_session)
            breaker.ok(provider)
        except (net.NetError, PriceError) as e:
            if not isinstance(e, OfflineMissing):
                breaker.fail(provider, e)
            errors.append("%s: %s" % (provider, e))
            continue
        if len(bars) == 0:
            errors.append("%s: no completed bars" % provider)
            continue
        if use_cache and not source.offline:
            cache_write(*key, to_csv(bars))
        bars.cached = False
        return bars
    if stale is not None:
        stale.cached = True
        stale.note = "stale copy from the cache (last bar %s): %s" % (stale.last_date, "; ".join(errors))
        return stale
    raise PriceError("%s: no daily bars (%s)" % (ticker, "; ".join(errors) or "no provider"))

