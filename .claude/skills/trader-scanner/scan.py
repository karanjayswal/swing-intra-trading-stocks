#!/usr/bin/env python3
"""Chart Scanner for trader-scanner, NSE India. Standard library only (Python 3.9+).

    python3 scan.py universe                                  # NIFTY 200 list -> trader/universe.txt
    python3 scan.py universe --universe nifty500 --refresh    # fresh list from NSE archives first
    python3 scan.py daily                                     # before 09:15 IST: NIFTY 200 daily setups
    python3 scan.py daily --universe nifty50                  # nifty50/100/200/500, all, or a symbol file
    python3 scan.py daily --symbols RELIANCE.NS,M&M.NS,BAJAJ-AUTO.NS    # or --watchlist FILE, --limit 50
    python3 scan.py orb                                       # after 09:35 IST: NIFTY 50 opening-range breakouts
    python3 scan.py orb --at 10:15 --or-minutes 15            # cut the clock at 10:15 IST
    python3 scan.py orb --offline tests/fixtures/skills/trader-scanner --now "2026-11-23 10:15"

universe  The NSE list for --universe (default nifty200) from nsetrader.symbols.universe: the NIFTY
          50/100/200/500 constituents (NSE archives ind_nifty*list.csv) or "all" (EQUITY_L.csv,
          series EQ). Written as SYMBOL|Name lines with .NS symbols. --refresh downloads a fresh copy
          from archives.nseindia.com first; --offline FILE reads one of those CSVs instead.

daily     Pre-market scan of about 2 years of DAILY bars (nsetrader.data.get_many, interval 1d,
          730 days; Moneycontrol, then the NSE bhavcopy). Filters: last close >=
          --min-price (Rs 50), 20-day median turnover (close x volume) >= --min-turnover (Rs 10
          crore), last session volume >= --min-volume (0 = off), at least 30 bars, last bar no more
          than 3 sessions old. Setups, from closes:
            breakout_20d     the last close is above every close of the 20 before it
            breakout_52w     the last close is above every close of the 250 sessions before it
            bull_flag        up more than 10 % over the 10 sessions before the last 5, then the
                             last 5 closes inside a 5 % range
            reclaim_ma20     closed under the 20-day average, then closed above it
            oversold         RSI 14 (Wilder) under 30
            oversold_bounce  RSI 14 was under 30 the session before and the last close is up
          Today's daily bar is left out until the session closes at 15:30 IST. Each hit carries a
          "level" (the last session's high, rounded up to the NSE tick) for trader-entry's level mode.

orb       Opening-range breakouts on 5-minute bars. The range is the first --or-minutes (15) of the
          session: the 09:15, 09:20 and 09:25 bars (09:15 to 09:30 IST). A hit is the first completed
          bar after the range to CLOSE above the range high, at that bar's close time (the 09:30 bar
          closes at 09:35). --min-volume-x X also needs the bar's volume at X times the range bars'
          average. A chart is usable only when every 5-minute bar from 09:15 to the cutoff is there
          (a missing bar is a halt, a thin stock or a provider gap). No scan before the first bar
          after the range has closed (09:35), and none at or after no_entries_after (14:30 IST, from
          trader/config.json, never later than the flat-by): a breakout found then is expired. Every day
          trade is flat by market.flat_by(session date): 15:05 IST before 7-Dec-2026 (closing-auction
          rules), 15:15 IST from then on. Floors: --min-price 50, --min-volume 0.

Clock: IST (UTC+05:30, no DST). --now "2026-11-23 10:15" pins the clock (also for the data layer, through
$NSETRADER_NOW); NSE holidays and weekends come from nsetrader.market. A bar counts only once it has
closed (start + 5 minutes <= the clock).

Data: nsetrader.data (TLS through nsetrader.net; Moneycontrol, then the NSE bhavcopy for daily bars; a
provider that fails trips a shared circuit breaker and the next one answers). Coverage and the provider that served each chart are reported. --offline PATH
reads saved nsetrader fixtures (a folder of <SYMBOL>_<interval>.json[.gz] files, or one such file)
instead of the network.

A scan is a list of charts that match a rule, not a list of stocks to buy.
Exit code 0 when the scan found something, 1 when it did not or could not run.
"""

import argparse
import collections
import csv
import datetime
import io
import json
import os
import re
import statistics
import sys
import threading
import time
import urllib.parse

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import DISCLAIMER, data, market, net, symbols as nse  # noqa: E402

BAR_MIN = 5
MAX_CONFIRM = 200          # the old stage-2 cap; NSE bars come with highs and lows, so nothing is capped
MIN_DAILY_BARS = 30
DAILY_LOOKBACK = 730       # about 2 years of daily bars
INTRADAY_LOOKBACK = 4      # calendar days of 5-minute bars (the scan uses one session)
STALE_SESSIONS = 3
WORKERS = 6
DEFAULT_UNIVERSE = {"universe": "nifty200", "daily": "nifty200", "orb": "nifty50"}
UNIVERSE_FILE = "trader/universe.txt"
DEFAULT_UNTIL = "14:30"
NOTE = "A scan is a list of charts that match a rule, not a list of stocks to buy."
CRORE = 1e7

UNIVERSE_LABEL = {"nifty50": "NIFTY 50", "nifty100": "NIFTY 100", "nifty200": "NIFTY 200",
                  "nifty500": "NIFTY 500", "all": "all NSE EQ-series stocks (EQUITY_L)"}
PROVIDER_LABEL = {"yahoo": "Yahoo", "moneycontrol": "Moneycontrol", "nse-bhavcopy": "NSE bhavcopy",
                  "fixture": "saved fixture"}

SETUPS = [
    ("breakout_20d", "20-day closing-high breakout"),
    ("breakout_52w", "52-week closing-high breakout"),
    ("bull_flag", "bull flag"),
    ("reclaim_ma20", "reclaimed the 20-day average"),
    ("oversold", "oversold (RSI under 30)"),
    ("oversold_bounce", "oversold bounce"),
]
LABEL = dict(SETUPS)


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- time (IST)

def parse_now(text):
    """--now -> aware IST datetime. "2026-11-23 10:15" is IST; an offset or Z makes it absolute.
    Empty -> market.now_ist() (which honours $NSETRADER_NOW)."""
    if not text:
        return market.now_ist().replace(microsecond=0)
    t = text.strip()
    if t.upper().endswith(" IST"):
        t = t[:-4].strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        return market.parse_now(t).replace(microsecond=0)
    except ValueError:
        raise ScanError('--now wants an IST time like "2026-11-23 10:15" (or ...+05:30, or ...Z for UTC)')


def parse_hhmm(text, flag="--at"):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ScanError("%s wants an IST time like 10:15" % flag)
    return datetime.time(int(m.group(1)), int(m.group(2)))


def clock_label(t):
    """datetime or time -> '10:15 AM'."""
    h = t.hour % 12 or 12
    return "%d:%02d %s" % (h, t.minute, "AM" if t.hour < 12 else "PM")


def hm(t):
    return "%02d:%02d" % (t.hour, t.minute)


def day_label(d):
    return "%s %s" % (d.strftime("%a"), d.isoformat())


def closed_reason(d):
    """Why NSE has no session on d, or None when d is a trading day."""
    if market.is_trading_day(d):
        return None
    if d.weekday() >= 5:
        return "weekend"
    name = market.holiday_name(d) or "holiday"
    if market.is_muhurat(d):
        return "NSE holiday: %s (only the evening Muhurat session, treated as closed)" % name
    return "NSE holiday: " + name


def iso_ist(dt):
    return market.as_ist(dt).replace(microsecond=0).isoformat()


def r2(x):
    return None if x is None else round(float(x), 2) + 0.0


def money(x):
    return market.format_inr(x)


def _p(x):
    return market.format_indian(x)


# ---------------------------------------------------------------- symbols and universes

def symbols_from_file(path):
    """A text file (SYMBOL or SYMBOL|Name a line, # comments) or a watchlist.json / JSON list."""
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if text.lstrip().startswith(("{", "[")):
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        items = doc.get("hits", []) if isinstance(doc, dict) else doc
        return [str(x.get("symbol") if isinstance(x, dict) else x).strip() for x in items if x]
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(ln.split("|")[0].strip())
    return out


def normalize_all(raw):
    """[raw symbols] -> ([unique .NS symbols in order], {raw: why it is not an NSE symbol})."""
    out, bad = [], {}
    for s in raw:
        try:
            sym = nse.normalize(s)
        except ValueError as e:
            bad[s] = str(e)
            continue
        if sym not in out:
            out.append(sym)
    return out, bad


_UNIVERSE_ALIASES = {"n50": "nifty50", "n100": "nifty100", "n200": "nifty200", "n500": "nifty500",
                     "equity": "all", "equityl": "all", "nse": "all"}


def universe_key(name):
    """"NIFTY 200" / "nifty-200" / "n200" -> "nifty200" (the names nsetrader.symbols.universe takes)."""
    k = str(name or "").strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    return _UNIVERSE_ALIASES.get(k, k)


def universe_rows(name, refresh=False):
    """[{"symbol","name","industry","isin"}] for a NIFTY list or "all"."""
    try:
        return nse.universe(name, refresh=refresh)
    except net.NetError as e:
        raise ScanError("could not download the %s list from NSE archives: %s" % (name, e))
    except ValueError as e:
        raise ScanError(str(e))


def parse_nse_csv(path):
    """An NSE archives CSV (ind_nifty*list.csv or EQUITY_L.csv) -> universe rows."""
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    with open(path, encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(io.StringIO(fh.read())))
    out, seen = [], set()
    for raw in rows:
        r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        if "Symbol" in r:
            code, name, ind = r.get("Symbol"), r.get("Company Name"), r.get("Industry")
        elif "SYMBOL" in r:
            if r.get("SERIES") not in (None, "", "EQ"):
                continue
            code, name, ind = r.get("SYMBOL"), r.get("NAME OF COMPANY"), None
        else:
            raise ScanError("%s is not an NSE list (it needs a Symbol or SYMBOL column)" % path)
        if (code or "").upper().startswith("DUMMY"):
            continue
        try:
            sym = nse.normalize(code or "")
        except ValueError:
            continue
        if sym not in seen:
            seen.add(sym)
            out.append({"symbol": sym, "name": name or None, "industry": ind or None})
    if not out:
        raise ScanError("no NSE symbols in %s" % path)
    return out


FIXTURE_RE = re.compile(r"^(?P<stem>.+)_(?P<iv>1d|60m|15m|5m|1m)\.json(\.gz)?$")


def offline_symbols(folder, intervals):
    """Symbols that have a fixture file in `folder` for one of `intervals`."""
    out = []
    for f in sorted(os.listdir(folder)):
        m = FIXTURE_RE.match(f)
        if not m or m.group("iv") not in intervals:
            continue
        try:
            sym = nse.normalize(urllib.parse.unquote(m.group("stem")))
        except ValueError:
            continue  # an index fixture such as NIFTY_50_1d
        if sym not in out:
            out.append(sym)
    return out


def read_symbols(a, mode, offline_syms=None):
    """-> (symbols, universe_name or None, {raw: why invalid}, {symbol: info row})."""
    info = {}
    name = None
    if a.symbols:
        raw = [s for s in re.split(r"[,\s]+", a.symbols) if s]
    elif a.watchlist:
        raw = symbols_from_file(a.watchlist)
    elif offline_syms is not None and not a.universe:
        raw = list(offline_syms)  # offline: every chart in the folder, unless a list was given
        if not raw:
            raise ScanError("no saved charts for this scan in %s" % a.offline)
    else:
        u = a.universe or DEFAULT_UNIVERSE[mode]
        if os.path.isfile(u):
            raw = symbols_from_file(u)
        else:
            try:
                rows = nse.universe(u)
            except ValueError:
                if os.path.sep in u or u.endswith((".txt", ".json", ".csv")):
                    raise ScanError("no file at %s: run `scan.py universe` first, or pass --symbols" % u)
                raise ScanError("--universe wants nifty50, nifty100, nifty200, nifty500, all, or a file of "
                                "symbols, not %r" % u)
            name = universe_key(u)
            raw = [r["symbol"] for r in rows]
            info = {r["symbol"]: r for r in rows}
    syms, bad = normalize_all(raw)
    if a.limit:
        syms = syms[:a.limit]
    if not syms:
        raise ScanError("no symbols to scan" + (" (%s)" % "; ".join(bad.values()) if bad else ""))
    return syms, name, bad, info


def lookup_info(sym, info):
    row = info.get(sym)
    if row is None:
        try:
            row = nse.info(sym) or {}
        except Exception:
            row = {}
        info[sym] = row
    return row


# ---------------------------------------------------------------- fetching

class Progress(object):
    """One progress line on stderr while get_many works (called from worker threads)."""

    def __init__(self, label, total, enabled):
        self.label, self.total, self.enabled = label, total, enabled
        self.tty = enabled and hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
        self.step = max(1, total // 10)
        self.lock = threading.Lock()

    def __call__(self, done, total, sym):
        if not self.enabled:
            return
        with self.lock:
            if self.tty:
                sys.stderr.write("\r  %s %d/%d  %-20s" % (self.label, done, total, sym))
                if done == total:
                    sys.stderr.write("\n")
                sys.stderr.flush()
            elif done == total or done % self.step == 0:
                sys.stderr.write("  %s %d/%d (%s)\n" % (self.label, done, total, sym))


def provider_label(interval, providers=None):
    """What the data layer will actually use, in order (nsetrader.data's own rule: --providers, else
    $NSETRADER_PROVIDERS, else "fixture" alone when $NSETRADER_FIXTURES is set, else moneycontrol; daily
    bars add the NSE bhavcopy)."""
    try:
        names = data._provider_list(interval, providers)
    except Exception:
        names = None
    if not names:
        if providers:
            names = providers.split(",") if isinstance(providers, str) else list(providers)
        elif os.environ.get("NSETRADER_PROVIDERS"):
            names = os.environ["NSETRADER_PROVIDERS"].split(",")
        elif os.environ.get("NSETRADER_FIXTURES"):
            names = ["fixture"]
        else:
            names = list(getattr(data, "DEFAULT_PROVIDERS", ("moneycontrol",))) + (["nse-bhavcopy"] if interval == "1d" else [])
    names = [n.strip() for n in names if n and n.strip()]
    if names == ["fixture"]:
        return "saved fixtures, no network"
    return "data layer: " + ", ".join(names)


def fetch_series(syms, interval, lookback, a, label):
    """data.get_many -> ({sym: Series}, {sym: why}, Counter(provider), [fallback notes])."""
    show = not getattr(a, "json", False) and not getattr(a, "quiet", False)
    if show:
        print("Fetching %s%s bars for %s symbols (%s)..." % (
            "about 2 years of " if interval == "1d" else "", "daily" if interval == "1d" else "5-minute",
            "{:,}".format(len(syms)), provider_label(interval, a.providers)), file=sys.stderr)
    got = data.get_many(syms, interval, lookback, workers=a.workers, progress=Progress(label, len(syms), show),
                        providers=a.providers)
    series, failed = {}, {}
    for sym in syms:
        res = got.get(sym)
        if isinstance(res, data.Series) and len(res):
            series[sym] = res
        elif isinstance(res, Exception):
            failed[sym] = str(res)[:300]
        else:
            failed[sym] = "no bars"
    providers = collections.Counter(s.provider for s in series.values())
    return series, failed, providers, fallback_notes(series.values())


def fallback_notes(series_list):
    """Plain lines about providers that were tried before the one that answered."""
    tried = collections.OrderedDict()
    extra = set()
    for s in series_list:
        for n in s.notes:
            m = re.match(r"^(yahoo|moneycontrol|nse-bhavcopy|fixture): (.*)$", n)
            if m and m.group(1) != s.provider:
                why = m.group(2)
                kind = "rate limited (HTTP 429)" if ("429" in why or "rate limited" in why) else "failed"
                tried.setdefault((m.group(1), kind), set()).add(s.provider)
            if "bhavcopy" in n and "unadjusted" in n:
                extra.add("NSE bhavcopy prices are unadjusted and cover the last 120 days only")
            if n.startswith("fixture ") and "provider at capture" in n:
                cap = re.search(r"provider at capture: ([\w-]+)", n)
                if cap:
                    extra.add("saved fixtures, captured from %s" % PROVIDER_LABEL.get(cap.group(1), cap.group(1)))
    out = []
    for (prov, kind), by in tried.items():
        out.append("%s %s, so %s served the data" % (PROVIDER_LABEL.get(prov, prov), kind,
                                                      " and ".join(sorted(PROVIDER_LABEL.get(b, b) for b in by))))
    return out + sorted(extra)


def provider_line(providers, n_syms):
    if not providers:
        return "no provider answered"
    return ", ".join("%s %s" % (PROVIDER_LABEL.get(p, p), "{:,}".format(c)) for p, c in providers.most_common())


# ---------------------------------------------------------------- daily setups

def rsi(closes, n=14):
    """Wilder's RSI on closes."""
    if len(closes) < n + 1:
        return None
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


Bar = collections.namedtuple("Bar", "date o h l c v")


def daily_bars(series, now):
    """[Bar] of COMPLETE daily bars as of `now`: a session's bar counts once it has closed (15:30 IST);
    anything dated after the clock is dropped."""
    out = {}
    for i in range(len(series)):
        d = series.date(i)
        if market.session_close(d) > now:
            continue
        out[d] = Bar(d, float(series.o[i]), float(series.h[i]), float(series.l[i]), float(series.c[i]),
                     int(series.v[i] or 0))
    return [out[k] for k in sorted(out)]


def find_setups(closes):
    """closes (oldest first, >= 30) -> (setup keys, numbers)."""
    c = closes
    last = c[-1]
    hi20 = max(c[-21:-1])
    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    r = rsi(c)
    r_prev = rsi(c[:-1])
    hi52 = max(c[-251:-1]) if len(c) >= 251 else None
    tags = []
    if last > hi20:
        tags.append("breakout_20d")
    if hi52 is not None and last > hi52:
        tags.append("breakout_52w")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull_flag")
    if c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    if r is not None and r < 30:
        tags.append("oversold")
    if r_prev is not None and r_prev < 30 and last > c[-2]:
        tags.append("oversold_bounce")
    return tags, {"rsi": r, "rsi_prev": r_prev, "high20": hi20, "high52w": hi52, "ma20": ma20,
                  "run_pct": run * 100, "range5_pct": rng5 * 100}


def scan_daily(data_, syms, now, min_price, min_volume, min_turnover_cr=0.0, info=None):
    """Pure. data_ = {SYM: Series of daily bars}. Returns (hits, counts, last_date)."""
    info = {} if info is None else info
    hits, dates = [], collections.Counter()
    counts = {"requested": len(syms), "fetched": 0, "illiquid": 0, "short": 0, "stale": 0, "scanned": 0}
    last_session = market.last_completed_session(now)
    for sym in syms:
        s = data_.get(sym)
        if s is None:
            continue
        counts["fetched"] += 1
        bars = daily_bars(s, now)
        price = bars[-1].c if bars else None
        vol = bars[-1].v if bars else None
        turnover = statistics.median([b.c * b.v for b in bars[-20:]]) / CRORE if bars else None
        if (price is None or price < min_price or (min_volume > 0 and vol < min_volume)
                or (min_turnover_cr > 0 and turnover < min_turnover_cr)):
            counts["illiquid"] += 1
            continue
        if len(bars) < MIN_DAILY_BARS:
            counts["short"] += 1
            continue
        if market.trading_days_between(bars[-1].date, last_session) > STALE_SESSIONS:
            counts["stale"] += 1
            continue
        counts["scanned"] += 1
        d_last = bars[-1].date
        dates[d_last] += 1
        closes = [b.c for b in bars]
        tags, nums = find_setups(closes)
        if tags:
            row = lookup_info(sym, info)
            last = bars[-1]
            hits.append({"symbol": sym, "setups": tags, "price": r2(last.c), "close_date": d_last.isoformat(),
                         "rsi": round(nums["rsi"], 1), "volume": int(last.v),
                         "turnover_cr": round(last.c * last.v / CRORE, 2),
                         "level": market.round_to_tick(last.h, "up"),
                         "level_basis": "previous session high (%s)" % d_last.isoformat(),
                         "high20": r2(max(b.h for b in bars[-20:])),
                         "name": row.get("name"), "industry": row.get("industry")})
    hits.sort(key=lambda h: (-(h["price"] * (h["volume"] or 0)), h["symbol"]))  # most rupees traded first
    last_date = max(dates, key=lambda d: (dates[d], d)) if dates else None
    counts["hits"] = len(hits)
    return hits, counts, last_date


# ---------------------------------------------------------------- opening-range breakout

def slot(day, k):
    return datetime.datetime.combine(day, market.OPEN, market.IST) + datetime.timedelta(minutes=BAR_MIN * k)


def session_bars(series, day, cutoff):
    """5-minute bars of `day` that are complete at `cutoff` (aware IST), on the 09:15 grid, inside
    09:15-15:30. Sorted, one per slot."""
    open_dt = slot(day, 0)
    open_ts = int(open_dt.timestamp())
    close_dt = market.session_close(day)
    out = {}
    for i, ts in enumerate(series.t):
        st = market.to_ist(ts)
        if st.date() != day or (ts - open_ts) % (BAR_MIN * 60):
            continue  # another day, or off the 5-minute grid
        if st < open_dt or st >= close_dt:
            continue
        if st + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue  # still in progress at the cutoff
        out[ts] = {"start": st, "o": float(series.o[i]), "h": float(series.h[i]), "l": float(series.l[i]),
                   "c": float(series.c[i]), "v": int(series.v[i] or 0)}
    return [out[k] for k in sorted(out)]


def usable(bars, day, cutoff, n_range):
    """Every slot from 09:15 to the cutoff is there, and at least the range."""
    end = min(cutoff, market.session_close(day))
    want = int((end - slot(day, 0)).total_seconds() // (BAR_MIN * 60))
    if want < n_range or len(bars) != want:
        return False
    return all(b["start"] == slot(day, k) for k, b in enumerate(bars))


def orb_hit(bars, n_range, min_volume_x=None):
    """The first completed bar after the range to CLOSE above the range high (and, with min_volume_x,
    on at least that multiple of the range bars' average volume)."""
    rng = bars[:n_range]
    oh = max(b["h"] for b in rng)
    ol = min(b["l"] for b in rng)
    avg = sum(b["v"] for b in rng) / float(len(rng))
    for k in range(n_range, len(bars)):
        b = bars[k]
        if b["c"] > oh:
            vx = (b["v"] / avg) if avg else None
            if min_volume_x and (vx is None or vx < min_volume_x):
                continue
            closes_at = b["start"] + datetime.timedelta(minutes=BAR_MIN)
            return {"price": r2(b["c"]), "at": clock_label(closes_at), "close_time": hm(closes_at),
                    "bar_start": hm(b["start"]), "bar_index": k, "or_high": r2(oh), "or_low": r2(ol),
                    "pct_over": r2((b["c"] / oh - 1) * 100), "volume_x": r2(vx), "_t": closes_at}
    return None


def orb_window(now, at, or_minutes, until, explicit_day=None, flat_by=None):
    """-> (day, cutoff aware IST) or raise ScanError with the plain message. flat_by defaults to
    market.flat_by(day) (15:05 before 7-Dec-2026, 15:15 from then on)."""
    now = market.as_ist(now)
    day = explicit_day or now.date()
    flat_by = flat_by or market.flat_by(day)
    if or_minutes < BAR_MIN or or_minutes % BAR_MIN or or_minutes > 120:
        raise ScanError("--or-minutes wants a multiple of 5 from 5 to 120 (15 is the classic: 09:15 to 09:30)")
    why = closed_reason(day)
    if why:
        nxt = market.next_trading_day(day)
        raise ScanError("No session on %s (%s): NSE is closed. The next session is %s from 09:15 IST. Run orb on a "
                        "trading day after the opening range, or replay a past day with --offline and --at."
                        % (day_label(day), why, day_label(nxt)))
    range_end = slot(day, or_minutes // BAR_MIN)
    first_close = range_end + datetime.timedelta(minutes=BAR_MIN)
    close_dt = market.session_close(day)
    if at is not None:
        cutoff = datetime.datetime.combine(day, at, market.IST)
        if explicit_day is None and cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s IST)." % (hm(at), clock_label(now)))
        if cutoff > close_dt:
            raise ScanError("--at %s is after the %s IST close on %s." % (hm(at), clock_label(close_dt), day_label(day)))
    else:
        cutoff = now.replace(second=0, microsecond=0)
        if cutoff >= close_dt:
            raise ScanError("NSE closed at %s IST on %s. Replay the session with --at 10:15."
                            % (clock_label(close_dt), day_label(day)))
    if cutoff < first_close:
        raise ScanError("It is %s IST: the %d-minute opening range runs 9:15 to %s and the first bar after it "
                        "closes at %s. Run orb again after %s."
                        % (clock_label(cutoff), or_minutes, clock_label(range_end).replace(" AM", "").replace(" PM", ""),
                           clock_label(first_close), clock_label(first_close)))
    if until is not None and cutoff.time() >= until:
        raise ScanError("It is %s IST, at or after %s, your last time for new entries (no_entries_after): an "
                        "opening-range breakout found now is expired, and every day trade is flat by %s. Run orb "
                        "next session after %s, or replay today with --at 10:15."
                        % (clock_label(cutoff), hm(until), hm(flat_by), clock_label(first_close)))
    return day, cutoff


def scan_orb(stage1, syms, day, cutoff, or_minutes, min_price=0.0, min_volume=0, min_volume_x=None):
    """stage1 = {SYM: Series of 5-minute bars}. Returns (hits, counts, failed {sym: why})."""
    n_range = or_minutes // BAR_MIN
    counts = {"requested": len(syms), "fetched": 0, "unusable": 0, "illiquid": 0, "scanned": 0,
              "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed = [], {}
    for sym in syms:
        s = stage1.get(sym)
        if s is None:
            continue
        counts["fetched"] += 1
        bars = session_bars(s, day, cutoff)
        if not usable(bars, day, cutoff, n_range):
            counts["unusable"] += 1
            continue
        vol = sum(b["v"] for b in bars)
        if bars[-1]["c"] < min_price or vol < min_volume:
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        h = orb_hit(bars, n_range, min_volume_x)
        if h:
            hits.append(dict({"symbol": sym, "setups": ["orb"]}, **h))
    counts["candidates"] = counts["confirmed"] = counts["scanned"]
    hits.sort(key=lambda x: (x["_t"], x["symbol"]))
    for h in hits:
        del h["_t"]
    counts["hits"] = len(hits)
    return hits, counts, failed


# ---------------------------------------------------------------- files

def read_config(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except ValueError as e:
        raise ScanError("%s is not valid JSON: %s" % (path, e))
    return cfg if isinstance(cfg, dict) else {}


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    net.write_atomic(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


def _sym_width(rows):
    return max([len(r["symbol"]) for r in rows] + [6])


# ---------------------------------------------------------------- setup shared by daily and orb

def prepare(a):
    """Pin the clock and point the data layer at fixtures when asked. Returns now (aware IST)."""
    now = parse_now(a.now)
    if a.now:
        os.environ["NSETRADER_NOW"] = now.strftime("%Y-%m-%d %H:%M:%S")
    if a.pause is not None:
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com", "priceapi.moneycontrol.com"):
            net.set_min_interval(host, max(0.0, a.pause))
    a.offline_file = None
    if a.offline:
        path = os.path.abspath(a.offline)
        if os.path.isdir(path):
            folder = path
        elif os.path.isfile(path):
            folder = os.path.dirname(path)
            a.offline_file = path
        else:
            raise ScanError("no offline file or folder at %s" % a.offline)
        os.environ["NSETRADER_FIXTURES"] = folder
        a.providers = "fixture"
        a.offline_dir = folder
    return now


def offline_list(a, intervals):
    if not a.offline:
        return None
    if a.offline_file:
        m = FIXTURE_RE.match(os.path.basename(a.offline_file))
        if not m:
            raise ScanError("%s is not an nsetrader fixture (<SYMBOL>_<interval>.json[.gz])" % a.offline)
        try:
            return [nse.normalize(urllib.parse.unquote(m.group("stem")))]
        except ValueError as e:
            raise ScanError(str(e))
    return offline_symbols(a.offline_dir, intervals)


def base_doc(a, now, mode, syms, bad, uname, counts, failed, providers):
    nfailed = len(syms) - counts["fetched"] + len(bad)
    total = len(syms) + len(bad)
    main = providers.most_common(1)[0][0] if providers else None
    doc = collections.OrderedDict([
        ("created_by", "trader-scanner"), ("created_at", iso_ist(now)), ("mode", mode), ("as_of", None),
        ("universe", total), ("scanned", counts["scanned"]), ("failed", nfailed), ("source", main)])
    doc["currency"] = "INR"
    doc["exchange"] = "NSE"
    doc["timezone"] = "IST"
    doc["universe_name"] = uname
    doc["providers"] = dict(providers.most_common())
    doc["coverage_pct"] = round(100.0 * counts["fetched"] / total, 1) if total else 0.0
    fails = dict(failed)
    fails.update(bad)
    doc["failures"] = {k: fails[k] for k in list(fails)[:100]}
    return doc, nfailed, total


# ---------------------------------------------------------------- commands

def cmd_universe(a):
    t0 = time.time()
    name = a.universe or DEFAULT_UNIVERSE["universe"]
    if a.offline:
        rows = parse_nse_csv(a.offline)
        source = os.path.basename(a.offline)
        label = "NSE list %s" % source
    else:
        if os.path.isfile(name):
            raise ScanError("universe wants a list name (nifty50, nifty100, nifty200, nifty500, all); "
                            "daily and orb read files with --universe FILE")
        rows = universe_rows(name, refresh=a.refresh)
        label = UNIVERSE_LABEL.get(universe_key(name), name)
        source = "downloaded now from archives.nseindia.com" if a.refresh else \
            "bundled NSE archives list (--refresh downloads a fresh one)"
    if not a.no_write:
        d = os.path.dirname(a.out)
        if d:
            os.makedirs(d, exist_ok=True)
        net.write_atomic(a.out, "".join("%s|%s\n" % (r["symbol"], r.get("name") or "") for r in rows))
    if a.json:
        print(json.dumps({"count": len(rows), "universe": name, "source": source,
                          "out": None if a.no_write else a.out, "exchange": "NSE",
                          "symbols": [r["symbol"] for r in rows], "seconds": round(time.time() - t0, 1)}, indent=2))
    else:
        print("%s (%s): %s NSE symbols, .NS kept as given." % (label, source, "{:,}".format(len(rows))))
        sample = [r["symbol"] for r in rows[:8]]
        print("First few: %s%s" % (", ".join(sample), " ..." if len(rows) > 8 else ""))
        if not a.no_write:
            print("Wrote %s (one SYMBOL|Name a line). daily and orb read it with --universe %s." % (a.out, a.out))
    return 0 if rows else 1


def cmd_daily(a):
    t0 = time.time()
    now = prepare(a)
    syms, uname, bad, info = read_symbols(a, "daily", offline_list(a, ("1d", "60m", "15m", "5m", "1m")))
    series, failed, providers, notes = fetch_series(syms, "1d", DAILY_LOOKBACK, a, "daily bars")
    hits, counts, last_date = scan_daily(series, syms, now, a.min_price, a.min_volume, a.min_turnover, info)
    doc, nfailed, total = base_doc(a, now, "daily", syms, bad, uname, counts, failed, providers)
    doc["as_of"] = ("%s close" % last_date.isoformat()) if last_date else None
    doc["lookback_days"] = DAILY_LOOKBACK
    doc["filters"] = {"min_price": a.min_price, "min_volume": a.min_volume, "min_turnover_cr": a.min_turnover}
    doc["note"] = NOTE
    doc["disclaimer"] = DISCLAIMER
    doc["data_notes"] = notes
    doc["hits"] = hits
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2, ensure_ascii=False))
        return 0 if hits else 1
    print("Daily scan, %s IST, closes through %s (%s, about 2 years of daily bars)." % (
        now.strftime("%a %Y-%m-%d %H:%M"), last_date.isoformat() if last_date else "nothing",
        UNIVERSE_LABEL.get(uname, "%s symbols" % "{:,}".format(total)) if uname else "your list of %d" % total))
    print("Fetched %s of %s charts%s. %s passed the liquidity filter (%s+, median daily turnover %s crore+%s)%s; "
          "%s scanned." % (
              "{:,}".format(counts["fetched"]), "{:,}".format(total),
              (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
              "{:,}".format(counts["fetched"] - counts["illiquid"]), money(a.min_price).replace(".00", ""),
              money(a.min_turnover).replace(".00", ""),
              (", %s+ shares" % "{:,}".format(a.min_volume)) if a.min_volume else "",
              "".join([(", %d had under %d sessions" % (counts["short"], MIN_DAILY_BARS)) if counts["short"] else "",
                       (", %d stale (last bar more than %d sessions old)" % (counts["stale"], STALE_SESSIONS))
                       if counts["stale"] else ""]),
              "{:,}".format(counts["scanned"])))
    print("Data: %s (coverage %.1f%%; delayed, unofficial)." % (provider_line(providers, total), doc["coverage_pct"]))
    for n in notes:
        print("  " + n + ".")
    if hits:
        per = [(k, sum(1 for h in hits if k in h["setups"])) for k, _ in SETUPS]
        print("%d chart%s matched a setup: %s." % (len(hits), "" if len(hits) == 1 else "s",
                                                  ", ".join("%d %s" % (n, LABEL[k]) for k, n in per if n)))
        print("Most traded first (price x volume, last session):")
    else:
        print("No setups.")
    w = _sym_width(hits[:a.show])
    for h in hits[:a.show]:
        print("  %-*s %12s  RSI %5.1f  %s" % (w, h["symbol"], money(h["price"]), h["rsi"],
                                              ", ".join(LABEL[t] for t in h["setups"])))
    if len(hits) > a.show:
        print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    if not a.no_write:
        print("Wrote %s (mode daily, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print(NOTE + " Next: pick one chart, then /trader-news SYMBOL.")
    print(DISCLAIMER)
    return 0 if hits else 1


def cmd_orb(a):
    t0 = time.time()
    now = prepare(a)
    at = parse_hhmm(a.at) if a.at else None
    cfg = read_config(a.config)
    until_cfg = parse_hhmm(a.until or cfg.get("no_entries_after") or DEFAULT_UNTIL, "--until")
    flat_cfg = parse_hhmm(cfg.get("flat_by") or hm(market.FLAT_BY), "flat_by")
    if a.min_volume_x is not None and a.min_volume_x <= 0:
        raise ScanError("--min-volume-x must be above 0")
    explicit_day = None
    off = offline_list(a, ("5m", "1m"))
    if a.offline and not a.now:
        # offline replay without a clock: the latest session in the saved charts, cut at --at
        days = []
        for sym in (off or [])[:5]:
            p = data.fixture_path(sym, "5m", [a.offline_dir]) or data.fixture_path(sym, "1m", [a.offline_dir])
            if p:
                s = data.read_fixture(p)
                if len(s):
                    days.append(s.date(len(s) - 1))
        if days:
            explicit_day = max(days)
            if at is None:
                raise ScanError("offline replay: give --at HH:MM (IST) or --now \"YYYY-MM-DD HH:MM\"")
            os.environ["NSETRADER_NOW"] = "%s 15:30:00" % explicit_day.isoformat()
    # the flat-by of the session scanned (market.flat_by: 15:05 before 7-Dec-2026, 15:15 after), never
    # later in the config; no new entry at or after it
    session_day = explicit_day or now.date()
    flat_by = min(flat_cfg, market.flat_by(session_day))
    until = min(until_cfg, flat_by)
    day, cutoff = orb_window(now, at, a.or_minutes, until, explicit_day, flat_by)
    syms, uname, bad, info = read_symbols(a, "orb", off)
    series, failed, providers, notes = fetch_series(syms, "5m", INTRADAY_LOOKBACK, a, "5-minute bars")
    hits, counts, failed2 = scan_orb(series, syms, day, cutoff, a.or_minutes, a.min_price, a.min_volume,
                                     a.min_volume_x)
    failed.update(failed2)
    for h in hits:
        row = lookup_info(h["symbol"], info)
        h["name"], h["industry"] = row.get("name"), row.get("industry")
    doc, nfailed, total = base_doc(a, now if not explicit_day else cutoff, "orb", syms, bad, uname, counts, failed,
                                   providers)
    range_end = slot(day, a.or_minutes // BAR_MIN)
    doc["as_of"] = "%s %s IST" % (day.isoformat(), hm(cutoff))
    doc["unconfirmed"] = counts["unconfirmed"]
    doc["or_minutes"] = a.or_minutes
    doc["interval"] = "%dm" % BAR_MIN
    doc["range"] = "%s-%s" % (hm(slot(day, 0)), hm(range_end))
    doc["no_entries_after"] = hm(until)
    doc["flat_by"] = hm(flat_by)
    doc["filters"] = {"min_price": a.min_price, "min_volume": a.min_volume, "min_volume_x": a.min_volume_x}
    doc["note"] = NOTE
    doc["disclaimer"] = DISCLAIMER
    doc["data_notes"] = notes
    doc["hits"] = hits
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2, ensure_ascii=False))
        return 0 if hits else 1
    print("Opening-range breakout scan, %s %s IST: %d-minute range (9:15 to %s), 5-minute bars, %s."
          % (day_label(day), clock_label(cutoff), a.or_minutes, hm(range_end).lstrip("0"),
             UNIVERSE_LABEL.get(uname, "your list of %d" % total) if uname else "your list of %d" % total))
    print("Fetched %s of %s charts%s; %s usable%s%s."
          % ("{:,}".format(counts["fetched"]), "{:,}".format(total),
             (" (%s failed or had no data)" % "{:,}".format(nfailed)) if nfailed else "",
             "{:,}".format(counts["scanned"]),
             (" (%s with a missing bar)" % "{:,}".format(counts["unusable"])) if counts["unusable"] else "",
             (", %s under the price / volume floor" % "{:,}".format(counts["illiquid"])) if counts["illiquid"] else ""))
    print("Data: %s (coverage %.1f%%; delayed, unofficial)." % (provider_line(providers, total), doc["coverage_pct"]))
    for n in notes:
        print("  " + n + ".")
    if hits:
        print("%d of %s charts closed above their opening-range high by %s%s:"
              % (len(hits), "{:,}".format(counts["scanned"]), clock_label(cutoff),
                 (" on at least %.2fx the range's volume" % a.min_volume_x) if a.min_volume_x else ""))
        w = _sym_width(hits[:a.show])
        for h in hits[:a.show]:
            print("  %8s  %-*s %12s  range %s to %s  %+.2f%% over" % (
                h["at"], w, h["symbol"], money(h["price"]), _p(h["or_low"]), _p(h["or_high"]), h["pct_over"]))
        if len(hits) > a.show:
            print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    else:
        print("No chart closed above its opening-range high by %s." % clock_label(cutoff))
    if not a.no_write:
        print("Wrote %s (mode orb, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print("No new entries from %s IST; every day trade is flat by %s IST." % (hm(until), hm(flat_by)))
    print(NOTE + " Next: pick one chart, then /trader-news SYMBOL and /trader-entry SYMBOL.")
    print(DISCLAIMER)
    return 0 if hits else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="Chart Scanner (trader-scanner, NSE India): daily setups and "
                                             "opening-range breakouts. Times are IST.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("universe", help="an NSE list (NIFTY 50/100/200/500 or all) -> trader/universe.txt")
    p.add_argument("--universe", "--name", dest="universe", help="nifty50, nifty100, nifty200 (default), nifty500, all")
    p.add_argument("--refresh", action="store_true", help="download a fresh list from archives.nseindia.com first")
    p.add_argument("--out", default=UNIVERSE_FILE)
    p.add_argument("--offline", metavar="FILE", help="an NSE list CSV (ind_nifty*list.csv or EQUITY_L.csv)")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--pause", type=float, default=None, help="kept for compatibility (not used here)")
    p.add_argument("--json", action="store_true")

    def common(p, min_price, min_volume):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--symbols", help="comma-separated NSE symbols (RELIANCE.NS,M&M.NS; a bare code gets .NS)")
        g.add_argument("--watchlist", metavar="FILE", help="a watchlist.json (hits) or a text file of symbols")
        p.add_argument("--universe", help="nifty50, nifty100, nifty200, nifty500, all, or a file of symbols")
        p.add_argument("--limit", type=int, help="scan only the first N symbols")
        p.add_argument("--min-price", type=float, default=min_price, help="rupees (default %s)" % _n(min_price))
        p.add_argument("--min-volume", type=int, default=min_volume, help="shares (default %d = off)" % min_volume)
        p.add_argument("--offline", metavar="PATH", help="a folder of nsetrader fixtures, or one fixture file")
        p.add_argument("--now", help='pretend it is this IST time ("2026-11-23 10:15")')
        p.add_argument("--out", default="trader/watchlist.json")
        p.add_argument("--no-write", action="store_true")
        p.add_argument("--providers", help="data providers in order, e.g. moneycontrol or yahoo,moneycontrol")
        p.add_argument("--workers", type=int, default=WORKERS, help="parallel downloads (%d)" % WORKERS)
        p.add_argument("--pause", type=float, default=None,
                       help="seconds between requests to one price host (default: the data layer's pacing)")
        p.add_argument("--show", type=int, default=50, help="hits to print (all are written)")
        p.add_argument("--quiet", action="store_true")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("daily", help="pre-market setups from about 2 years of daily bars")
    common(p, 50.0, 0)
    p.add_argument("--min-turnover", type=float, default=10.0,
                   help="20-day median turnover floor, Rs crore (default 10; 0 = off)")
    p = sub.add_parser("orb", help="opening-range breakouts so far today (09:15-09:30 range)")
    common(p, 50.0, 0)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--min-volume-x", type=float, help="breakout bar volume vs the range bars' average")
    p.add_argument("--max-confirm", type=int, default=MAX_CONFIRM,
                   help="kept for compatibility: NSE bars carry highs and lows, every chart is checked")
    p.add_argument("--at", help="cut the clock at this IST time, HH:MM")
    p.add_argument("--until", help="no new entries from HH:MM IST (default: config no_entries_after, 14:30)")
    p.add_argument("--config", default="trader/config.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    saved = {k: os.environ.get(k) for k in ("NSETRADER_NOW", "NSETRADER_FIXTURES")}
    try:
        return {"universe": cmd_universe, "daily": cmd_daily, "orb": cmd_orb}[a.cmd](a)
    except ScanError as e:
        print("scan.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("scan.py: stopped", file=sys.stderr)
        return 1
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


if __name__ == "__main__":
    sys.exit(main())
