"""US market heat map (US ONLY: NYSE / Nasdaq, US dollars, New York time; docs/design/heatmap.md §5).

    build(universe="sp100", period="1d", *, now=None, source=None, deadline_s=None) -> dict   (heatmap.md §6)
    build_sector(etf, period="1d", ...) -> dict   the 20 largest holdings of a sector ETF by fund weight (§10)
    holdings(etf, source=None) -> (rows [{ticker, name, weight}], as_of, source text)
    UNIVERSES, PERIODS, SCALE_PCT, SECTOR_ETFS

Sources (free, keyless, through nsetrader.net via us.sources.Source; verified 2026-12-02):
  - api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&download=true: every US-listed stock's last
    sale, % change, volume, market cap and Nasdaq's sector in ONE request (about 7,300 rows; no timestamp, so
    the session is read from the NYSE calendar). The 1D map and every tile's size.
  - us.prices.load (Nasdaq historical, CNBC fallback; split-adjusted, completed sessions only): moves over a
    week or more, the 52-week high, the 20-day average, the typical daily move and relative volume (S&P 100).
  - The SPDR Select Sector ETFs (XLK, XLF, ...) against SPY for the sector table and rotation.

Universes: "sp100" (the bundled S&P 100 with GICS sectors; every period) and "us500" (the 500 largest US
companies in the screener by market cap, with Nasdaq's sector names; 1 day only: one request, no bars). us500
is NOT the S&P 500 and says so.

Offline (source=Source(offline=DIR)): DIR/screener.json and DIR/prices/<TICKER>.csv.

US rules (docs/design/us.md): dollars, ET with IST beside it, the NYSE calendar. This module never imports an
NSE module; it may use the market-neutral nsetrader.mapcore. Nothing here changes a probability.
"""

import concurrent.futures
import datetime as _dt
import io
import json
import math
import re
import time
import xml.etree.ElementTree as ET
import zipfile

from nsetrader import mapcore
from nsetrader.us import market, prices
from nsetrader.us.pick import load_universe
from nsetrader.us.sources import Source, cache_age, cache_read, cache_write

__all__ = ["build", "build_sector", "holdings", "DRILL_ETFS", "DRILL_TOP", "UNIVERSES", "PERIODS", "SCALE_PCT", "SECTOR_ETFS", "NOTE", "DISCLAIMER", "parse_screener",
           "HeatmapError"]

UNIVERSES = ("sp100", "us500")
UNIVERSE_LABELS = {"sp100": "S&P 100", "us500": "US top 500 by market cap"}
UNIVERSE_PERIODS = {"sp100": ("1d", "1w", "1m", "3m", "6m", "ytd", "1y"), "us500": ("1d",)}
PERIODS = ("1d", "1w", "1m", "3m", "6m", "ytd", "1y")
PERIOD_LABELS = {"1d": "1 day", "1w": "1 week", "1m": "1 month", "3m": "3 months", "6m": "6 months",
                 "ytd": "year to date", "1y": "1 year"}
_SESSIONS = {"1d": 1, "1w": 5, "1m": 21, "3m": 63, "6m": 126}
SCALE_PCT = {"1d": 3, "1w": 6, "1m": 10, "3m": 15, "6m": 20, "ytd": 25, "1y": 30}
SCREENER_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&download=true"
SCREENER_HEADERS = dict(prices.NASDAQ_HEADERS, **{
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36"})
BENCH = "SPY"
SECTOR_ETFS = (
    ("XLK", "Technology", "sector"), ("XLC", "Communication Services", "sector"),
    ("XLY", "Consumer Discretionary", "sector"), ("XLP", "Consumer Staples", "sector"),
    ("XLF", "Financials", "sector"), ("XLV", "Health Care", "sector"), ("XLI", "Industrials", "sector"),
    ("XLE", "Energy", "sector"), ("XLB", "Materials", "sector"), ("XLU", "Utilities", "sector"),
    ("XLRE", "Real Estate", "sector"),
    ("QQQ", "Nasdaq 100", "size"), ("IWM", "Russell 2000 (small caps)", "size"),
)
DRILL_TOP = 20
SSGA_URL = ("https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/"
            "holdings-daily-us-en-%s.xlsx")
NDX_URL = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"
DRILL_ETFS = ("XLK", "XLC", "XLY", "XLP", "XLF", "XLV", "XLI", "XLE", "XLB", "XLU", "XLRE", "QQQ")   # IWM: no free list
HOLDINGS_TTL_S = 12 * 3600
_TICKER = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
_SKIP_WORDS = ("warrant", "right", " unit", "preferred", "depositary", "notes due", "%")

NOTE = ("Colours show how far each stock moved over the period, not where it goes next. One day's colours are "
        "mostly noise; a heat map is a starting point for a closer look, never a signal on its own. Nothing here "
        "changes a probability: the odds of a move are on the Analyze tab.")
DISCLAIMER = ("Educational tool, not investment advice. Not a SEC- or FINRA-registered adviser. Data is delayed "
              "and unofficial. Probabilities are simulations from past prices, not promises.")


class HeatmapError(Exception):
    pass


def _num(x):
    s = str(x or "").replace("$", "").replace(",", "").replace("%", "").strip()
    if s in ("", "NA", "N/A", "--"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse_screener(raw):
    """Screener JSON -> {TICKER (dot for a class, BRK.B): {"last", "change_pct", "volume", "mcap", "name",
    "sector", "country"}}."""
    j = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    data = j.get("data") or {}
    rows = data.get("rows") or (data.get("table") or {}).get("rows") or []
    out = {}
    for r in rows:
        t = str(r.get("symbol") or "").strip().upper().replace("/", ".")
        if not t:
            continue
        out[t] = {"last": _num(r.get("lastsale")), "change_pct": _num(r.get("pctchange")),
                  "volume": _num(r.get("volume")), "mcap": _num(r.get("marketCap")),
                  "name": str(r.get("name") or "").strip(), "sector": str(r.get("sector") or "").strip(),
                  "industry": str(r.get("industry") or "").strip(),
                  "country": str(r.get("country") or "").strip()}
    return out


def _anchor(session, period):
    if period in _SESSIONS:
        d = session
        for _ in range(_SESSIONS[period]):
            d = market.prev_trading_day(d)
        return d
    if period == "ytd":
        return market.prev_trading_day(_dt.date(session.year, 1, 1))
    if period == "1y":
        d = session - _dt.timedelta(days=365)
        return d if market.is_trading_day(d) else market.prev_trading_day(d)
    raise ValueError(period)


def _close_on(bars, d):
    """The close on session d, or on the last session before it that the bars have."""
    k = None
    for i in range(len(bars.d) - 1, -1, -1):
        if bars.d[i] <= d:
            k = i
            break
    return bars.c[k] if k is not None else None


def _short_name(name):
    for cut in (" Common Stock", " Class A", " Class B", " Class C", " Ordinary Shares", " Inc.", " Corporation"):
        name = name.replace(cut, "")
    return name.strip(" ,")


def _members(universe, screen):
    if universe == "sp100":
        return [{"ticker": r["ticker"].upper(), "name": r["name"], "sector": r["sector"] or "Other"}
                for r in load_universe("sp100")]
    rows = [(t, r) for t, r in screen.items()
            if r.get("mcap") and r.get("country") == "United States" and r.get("last")
            and not any(w in r["name"].lower() for w in _SKIP_WORDS) and "^" not in t]
    rows.sort(key=lambda tr: -tr[1]["mcap"])
    return [{"ticker": t, "name": _short_name(r["name"]), "sector": r["sector"] or "Other"} for t, r in rows[:500]]


def _load_many(tickers, now, source, deadline, assetclass="stocks"):
    """{ticker: Bars} for as many as answer before the deadline (shared breaker: a 429 stops the rest)."""
    breaker = prices.Breaker()
    out = {}

    def one(t):
        if time.time() > deadline:
            return t, None
        try:
            return t, prices.load(t, now=now, source=source, breaker=breaker, assetclass=assetclass)
        except prices.PriceError:
            return t, None
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for t, b in ex.map(one, tickers):
            if b is not None and len(b):
                out[t] = b
    return out


def _xlsx_rows(raw):
    """The first sheet of an .xlsx as lists of cell texts (stdlib zip + XML; enough for SSGA's holdings file)."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(raw))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(ns + "si"):
            shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
    out = []
    for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(ns + "row"):
        vals = []
        for c in row.iter(ns + "c"):
            v = c.find(ns + "v")
            if v is not None and v.text is not None:
                vals.append(shared[int(v.text)] if c.get("t") == "s" else v.text)
            else:
                t = c.find(ns + "is/" + ns + "t")
                vals.append(t.text if t is not None else "")
        out.append(vals)
    return out


def parse_ssga(raw):
    """SSGA holdings .xlsx -> ([{ticker, name, weight}], as_of text)."""
    rows = _xlsx_rows(raw)
    as_of, head, out = None, None, []
    for r in rows:
        if r and r[0] == "Holdings:" and len(r) > 1:
            as_of = r[1].replace("As of", "").strip()
        if head is None:
            if r and r[0] == "Name" and "Weight" in r:
                head = r
            continue
        d = dict(zip(head, r))
        t = (d.get("Ticker") or "").strip().upper()
        w = _num(d.get("Weight"))
        if _TICKER.match(t) and w and w > 0:
            out.append({"ticker": t, "name": " ".join((d.get("Name") or t).split()).title(), "weight": w})
    return out, as_of


def holdings(etf, source=None):
    """A sector ETF's holdings with weights in %: SSGA's daily file for the Select Sector SPDRs, Nasdaq's
    Nasdaq-100 list (weights = market-cap share) for QQQ. Cached 12 hours."""
    etf = (etf or "").upper()
    if etf not in DRILL_ETFS:
        raise ValueError("no free holdings list for %s" % etf)
    source = source or Source()
    key = ("heatmap", "holdings-%s.json" % etf)
    if source.live:
        raw = cache_read(*key)
        age = cache_age(*key)
        if raw and age is not None and age < HOLDINGS_TTL_S:
            j = json.loads(raw.decode("utf-8"))
            return j["rows"], j["as_of"], j["source"]
    if etf == "QQQ":
        j = json.loads(source.get(NDX_URL, headers=SCREENER_HEADERS, name="nasdaq100.json", timeout=30).decode("utf-8"))
        rows = (((j.get("data") or {}).get("data") or {}).get("rows")) or []
        caps = [(str(r.get("symbol") or "").upper().replace("/", "."), str(r.get("companyName") or ""),
                 _num(r.get("marketCap")) or 0.0) for r in rows]
        total = sum(c for _, _, c in caps)
        out = [{"ticker": t, "name": _short_name(nm), "weight": round(c / total * 100, 4)}
               for t, nm, c in caps if _TICKER.match(t) and c > 0 and total]
        as_of, src = None, "Nasdaq-100 list from Nasdaq; weight = share of the members' market cap (the index uses a modified cap weighting)"
    else:
        raw = source.get(SSGA_URL % etf.lower(), headers={"User-Agent": SCREENER_HEADERS["User-Agent"]},
                         name="holdings-%s.xlsx" % etf.lower(), timeout=30)
        out, as_of = parse_ssga(raw)
        src = "%s holdings from State Street (SSGA)%s; weight = the fund's weight" % (etf, (" as of " + as_of) if as_of else "")
    if not out:
        raise HeatmapError("the holdings list for %s came back empty" % etf)
    out.sort(key=lambda r: -r["weight"])
    if source.live:
        cache_write(*key, json.dumps({"rows": out, "as_of": as_of, "source": src}).encode("utf-8"))
    return out, as_of, src


def build_sector(etf, period="1d", *, now=None, source=None, deadline_s=None, top=DRILL_TOP):
    """The heat map of one sector ETF's largest holdings (heatmap.md §10): its 20 largest by fund weight, grouped
    by Nasdaq's industry, sized by that weight; the benchmark is the ETF itself."""
    etf = (etf or "").upper()
    meta = next((x for x in SECTOR_ETFS if x[0] == etf), None)
    if meta is None or etf not in DRILL_ETFS:
        raise ValueError("no stock list for %s (pick one of %s)" % (etf, ", ".join(DRILL_ETFS)))
    period = (period or "1d").lower()
    if period not in PERIODS:
        raise ValueError("period must be one of %s" % ", ".join(PERIODS))
    source = source or Source()
    rows, as_of, src = holdings(etf, source)
    shown = rows[:top]
    drill = {"index": etf, "label": meta[1], "kind": meta[2], "total": len(rows), "shown": len(shown),
             "shown_weight_pct": round(sum(r["weight"] for r in shown), 1), "top": top, "source": src,
             "approximate": False, "as_of": as_of, "weight_basis": src.split("; ", 1)[-1]}
    doc = build("sp100", period, now=now, source=source, deadline_s=deadline_s,
                _sector={"members": [{"ticker": r["ticker"], "name": r["name"], "sector": None} for r in shown],
                         "label": "%s (%s)" % (meta[1], etf), "bench": etf,
                         "weights": {r["ticker"]: r["weight"] for r in shown}, "drill": drill})
    if len(rows) > len(shown):
        doc["notes"].insert(0, "%s holds %d stocks; showing the %d largest by weight (%s%% of the fund)." % (
            etf, len(rows), len(shown), ("%.0f" % drill["shown_weight_pct"])))
    return doc


def build(universe="sp100", period="1d", *, now=None, source=None, deadline_s=None, _sector=None):
    """The US heat map document (heatmap.md §6). deadline_s bounds the bar downloads (default 25 s for 1 day,
    90 s otherwise; the first load of a day fetches ~115 charts, later loads read the cache): stocks without
    bars keep their 1D move but lose the 20-day numbers."""
    universe = (universe or "sp100").lower()
    period = (period or "1d").lower()
    if universe not in UNIVERSES:
        raise ValueError("universe must be one of %s" % ", ".join(UNIVERSES))
    if period not in PERIODS:
        raise ValueError("period must be one of %s" % ", ".join(PERIODS))
    if _sector is None and period not in UNIVERSE_PERIODS[universe]:
        raise ValueError("%s has the 1-day map only (one request for 500 stocks); pick the S&P 100 for %s"
                         % (UNIVERSE_LABELS[universe], PERIOD_LABELS[period]))
    source = source or Source()
    n = market.now_et(now)
    status = market.market_status(n)
    started = time.time()
    deadline = started + float(deadline_s or (25 if period == "1d" else 90))
    notes = []

    # the session the screener describes: today once NYSE has opened, else the last close
    today = n.date()
    sess = market.session(today)
    session = today if (sess is not None and n.time() >= sess[0]) else market.last_completed_session(n)
    live = status.get("state") == "open"
    completed = market.last_completed_session(n)

    screen = {}
    try:
        screen = parse_screener(source.get(SCREENER_URL, headers=SCREENER_HEADERS, name="screener.json", timeout=30))
    except Exception as e:                                          # noqa: BLE001 - bars still answer for sp100
        notes.append("Nasdaq screener unavailable (%s); sizes are equal and the 1D move comes from daily bars."
                     % type(e).__name__)
    if universe == "us500" and not screen:
        raise HeatmapError("the Nasdaq screener is unavailable, so the top-500 map cannot be built")
    members = _sector["members"] if _sector else _members(universe, screen)
    label = _sector["label"] if _sector else UNIVERSE_LABELS[universe]
    if _sector:
        for m in members:                       # group a sector's stocks by Nasdaq's industry
            m["sector"] = (screen.get(m["ticker"]) or {}).get("industry") or "Other"

    bars = {}
    etfs = {}
    etfs = _load_many([BENCH] + [e[0] for e in SECTOR_ETFS], n, source, deadline, assetclass="etf")
    if universe == "sp100" or _sector:
        bars = _load_many([m["ticker"] for m in members], n, source, deadline)
        if len(bars) < len(members):
            notes.append("Daily bars for %d of %d stocks; the rest have no 20-day numbers%s." % (
                len(bars), len(members), "" if period == "1d" else " and no move"))
    a = _anchor(session, period)
    n_sessions = max(1, len(market.trading_days(a, session)) - 1)

    rows = []
    for m in members:
        t = m["ticker"]
        sc = screen.get(t) or {}
        b = bars.get(t)
        row = {"symbol": t, "name": m["name"], "sector": m["sector"], "last": None, "ref": None,
               "change_pct": None, "mcap": None, "note": None}
        last = sc.get("last")
        if last is None and b is not None:
            last = b.c[-1]
        if period == "1d" and sc.get("change_pct") is not None and last:
            row["change_pct"] = mapcore.clip(sc["change_pct"])
            row["ref"] = mapcore.clip(last / (1 + sc["change_pct"] / 100))
        elif b is not None and last:
            ref = _close_on(b, a)
            if session > completed and b.last_date < completed:
                ref = None                                          # stale bars: no honest move
            row["ref"] = mapcore.clip(ref)
            row["change_pct"] = mapcore.pct(last, ref)
        row["last"] = mapcore.clip(last)
        if sc.get("mcap"):
            row["mcap"] = round(sc["mcap"] / 1e9, 3)                 # US dollars, billions
        if b is not None and last:
            hi = max(b.h[-252:] + [last])
            lo = min(b.l[-252:] + [last])
            row["high52"], row["low52"] = mapcore.clip(hi), mapcore.clip(lo)
            row["from_high_pct"] = mapcore.pct(last, hi)
            row.update(mapcore.history_stats(b.c[-21:], b.v[-21:], last=last))
        else:
            row.update({"sma20": None, "above_sma20": None, "sigma_pct": None, "rvol": None})
        row["move_sigmas"] = mapcore.move_in_sigmas(row["change_pct"], row.get("sigma_pct"), n_sessions)
        rows.append(row)

    if not screen:
        for r in rows:
            r["mcap"] = 1.0                                          # equal sizes without the screener
    missing = [r["symbol"] for r in rows if r["change_pct"] is None]
    if len(missing) == len(rows):
        raise HeatmapError("no stock of %s has prices for %s" % (label, PERIOD_LABELS[period]))
    if missing:
        notes.append("No %s move for %d stock%s: %s." % (PERIOD_LABELS[period], len(missing),
                                                          "" if len(missing) == 1 else "s",
                                                          ", ".join(missing[:8]) + ("…" if len(missing) > 8 else "")))
    if period in ("3m", "6m", "ytd", "1y"):
        notes.append("Built from today's %s: stocks that left during the period are missing (survivorship bias)."
                     % ("holdings" if _sector else "S&P 100 list"))
    if universe == "us500":
        notes.append("The 500 largest US companies in Nasdaq's screener by market cap, not the official S&P 500; "
                     "sectors are Nasdaq's names. No 20-day numbers (one request, no daily bars).")

    sectors, bench = _sector_table(etfs, session, completed)
    if sectors and session > completed:
        notes.append("The sector table uses completed sessions (last %s); the stock tiles include today."
                     % market.format_date(completed))
    bench_name = _sector["bench"] if _sector else BENCH
    bench_row = next((x for x in sectors if x["name"] == bench_name), None) if _sector else bench
    bench_pct = (bench_row or {}).get("returns", {}).get(period) if (bench_row and session == completed) else None
    if _sector:
        for r in rows:
            r["index_weight_pct"] = _sector["weights"].get(r["symbol"])
    summary = mapcore.summarize(rows, bench_pct=bench_pct, bench_name=bench_name if bench_pct is not None else None,
                                weight_key="index_weight_pct" if _sector else "mcap",
                                gap_scale=math.sqrt(_SESSIONS.get(period, 126 if period == "ytd" else 252)))
    mapcore.rotation(sectors, bench or {})
    provs = []
    if screen:
        provs.append("nasdaq screener (delayed)")
    if bars or etfs:
        provs.append("nasdaq / cnbc daily bars")
    return {
        "kind": "us-heatmap", "market": "us", "currency": "USD", "mcap_unit": "$ billion",
        "universe": "sector" if _sector else universe, "universe_label": label,
        "period": period, "period_label": PERIOD_LABELS[period], "periods": list(UNIVERSE_PERIODS[universe]),
        "universes": [{"key": k, "label": UNIVERSE_LABELS[k], "periods": list(UNIVERSE_PERIODS[k])} for k in UNIVERSES],
        "scale_pct": SCALE_PCT[period],
        "as_of": session.isoformat(), "from": a.isoformat(), "published": completed.isoformat(),
        "live": bool(live), "delayed": True, "market_status": status,
        "generated_at": n.isoformat(timespec="seconds"), "generated_at_ist": market.to_ist(n).isoformat(timespec="seconds"),
        "timezone": "America/New_York",
        "size_basis": _sector["drill"]["weight_basis"] if _sector else "market cap from Nasdaq's screener",
        "bench": {"name": bench_name, "change_pct": mapcore.clip(bench_pct)},
        "drill": _sector["drill"] if _sector else None,
        "size_key": "index_weight_pct" if _sector else "mcap",
        "rows": rows, "groups": summary["groups"], "breadth": summary["breadth"],
        "contributors": summary["contributors"], "lists": summary["lists"], "insights": summary["insights"],
        "sectors": sectors, "sector_bench": BENCH, "rotation_windows": {"long": "1m", "short": "1w"},
        "providers": provs, "notes": notes, "note": NOTE, "disclaimer": DISCLAIMER,
        "seconds": round(time.time() - started, 1),
    }


def _sector_table(etfs, session, completed):
    """Sector ETF rows with returns over every period from completed sessions, and SPY as the benchmark."""
    if BENCH not in etfs:
        return [], None
    end = min(session, completed)

    def returns(b):
        last = _close_on(b, end)
        return last, {p: mapcore.pct(last, _close_on(b, _anchor(end, p))) for p in PERIODS}
    rows = []
    for t, label, kind in SECTOR_ETFS:
        b = etfs.get(t)
        if b is None:
            continue
        last, ret = returns(b)
        rows.append({"name": t, "label": label, "kind": kind, "last": mapcore.clip(last), "returns": ret,
                     "drill": t in DRILL_ETFS, "drill_approx": False})
    blast, bret = returns(etfs[BENCH])
    return rows, {"name": BENCH, "last": mapcore.clip(blast), "returns": bret}
