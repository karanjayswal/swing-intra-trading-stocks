"""NSE market heat map (docs/design/heatmap.md §4): one tile per stock of a NIFTY list, sized by market cap and
coloured by its move over a period, grouped by NSE industry; plus the sector indices' moves and rotation.

    build(universe="nifty50", period="1d", *, now=None, offline=None, live=None) -> dict   (heatmap.md §6)
    build_sector(index_name, period="1d", ...) -> dict   one sector index's members (its 20 largest by weight),
                                           benchmark = that index (heatmap.md §10)
    anchor(session, period) -> date        the session whose close the move is measured from
    share_changes(codes, d, *, now=None, offline=None) -> {code: ratio}   share count up / down >= 20% from the
                                           session before d to d (a split, bonus or issue); LookupError when NSE has
                                           not published the market-cap file for d or the session before
    adjusted_prev_close(symbol, d, ratio, raw_prev, *, offline=None) -> float|None   the close before d on the
                                           split-adjusted daily bars, else raw_prev / a simple split ratio, else None
                                           (used by the NIFTY 50 ticker: the bhavcopy's PREV_CLOSE is unadjusted)
    PERIODS, UNIVERSES, SCALE_PCT, SECTOR_INDICES

Sources (free, keyless, all through nsetrader.net; verified from this network 2026-12-02):
  - nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR<DDMMYY>.zip: NSE's daily PR bundle. Its
    mcap<DDMMYYYY>.csv has every security's close, issue size (shares) and market cap. Shares let a move over
    weeks be corrected for a split or bonus (share count up >= 20%: the old close is divided by the ratio).
  - archives.nseindia.com/products/content/sec_bhavdata_full_<DDMMYYYY>.csv (data.latest_bhavcopy): the 1D
    move (NSE's PREV_CLOSE is already adjusted on an ex-date), volume, turnover and delivery %.
  - nsearchives.nseindia.com/content/CM_52_wk_High_low_<DDMMYYYY>.csv: 52-week high and low, adjusted for
    bonus, splits and rights by NSE.
  - archives.nseindia.com/content/indices/ind_close_all_<DDMMYYYY>.csv: every NSE index's close (the sector
    table and the benchmark); www.nseindia.com/api/allIndices (cookie session) for the live index values.
  - During a session NSE has no files yet: for NIFTY 50 / NIFTY 100 the live (delayed) daily bars of
    data.get_many give the last prices; bigger lists show the last published session and say so.
  (www.nseindia.com/api/equity-stockIndices answered 404 here, so it is not used.)

offline=DIR reads the same file names from DIR (tests, mocks): PR<DDMMYY>.zip or mcap<DDMMYYYY>.csv,
sec_bhavdata_full_<DDMMYYYY>.csv, CM_52_wk_High_low_<DDMMYYYY>.csv, ind_close_all_<DDMMYYYY>.csv, allIndices.json
and live_<SYMBOL>.json ({"last", "date"}) for the live rows.

Honesty: colours show past moves. Nothing here is a forecast or changes a probability; the odds of a move live
in the Analyze tab (odds, method V). Every result carries NOTE and DISCLAIMER.
"""

import concurrent.futures
import csv
import datetime as dt
import gzip
import io
import json
import math
import os
import threading
import urllib.parse
import zipfile

from nsetrader import market, mapcore, net, symbols

__all__ = ["build", "build_sector", "sector_members", "SECTOR_LISTS", "DRILL_TOP", "anchor", "share_changes",
           "adjusted_prev_close", "PERIODS", "UNIVERSES", "SCALE_PCT", "SECTOR_INDICES", "NOTE", "DISCLAIMER",
           "parse_mcap", "parse_52w", "parse_index_close", "HeatmapError"]

UNIVERSES = ("nifty50", "nifty100", "nifty200", "nifty500")
UNIVERSE_LABELS = {"nifty50": "NIFTY 50", "nifty100": "NIFTY 100", "nifty200": "NIFTY 200", "nifty500": "NIFTY 500"}
BENCH = {"nifty50": "NIFTY 50", "nifty100": "NIFTY 100", "nifty200": "NIFTY 200", "nifty500": "NIFTY 500"}
PERIODS = ("1d", "1w", "1m", "3m", "6m", "ytd", "1y")
PERIOD_LABELS = {"1d": "1 day", "1w": "1 week", "1m": "1 month", "3m": "3 months", "6m": "6 months",
                 "ytd": "year to date", "1y": "1 year"}
_SESSIONS = {"1d": 1, "1w": 5, "1m": 21, "3m": 63, "6m": 126}
SCALE_PCT = {"1d": 3, "1w": 6, "1m": 10, "3m": 15, "6m": 20, "ytd": 25, "1y": 30}
LIVE_MAX = 100              # live daily bars only for lists this small (one request per stock)
RVOL_SESSIONS = 20          # bhavcopies before the latest one (20-day average, typical move, relative volume)
SPLIT_RATIO = 1.2           # share count change that counts as a split / bonus / consolidation

# (NSE index name as in ind_close_all, upper case; short label; kind)
SECTOR_INDICES = (
    ("NIFTY BANK", "Bank", "sector"), ("NIFTY PRIVATE BANK", "Private Bank", "sector"),
    ("NIFTY PSU BANK", "PSU Bank", "sector"), ("NIFTY FINANCIAL SERVICES", "Financial Services", "sector"),
    ("NIFTY IT", "IT", "sector"), ("NIFTY AUTO", "Auto", "sector"), ("NIFTY PHARMA", "Pharma", "sector"),
    ("NIFTY HEALTHCARE INDEX", "Healthcare", "sector"), ("NIFTY FMCG", "FMCG", "sector"),
    ("NIFTY METAL", "Metal", "sector"), ("NIFTY ENERGY", "Energy", "sector"), ("NIFTY OIL & GAS", "Oil & Gas", "sector"),
    ("NIFTY POWER", "Power", "sector"), ("NIFTY REALTY", "Realty", "sector"), ("NIFTY MEDIA", "Media", "sector"),
    ("NIFTY CAPITAL GOODS", "Capital Goods", "sector"), ("NIFTY INFRASTRUCTURE", "Infrastructure", "sector"),
    ("NIFTY TELECOMMUNICATIONS", "Telecom", "sector"), ("NIFTY CONSUMER SERVICES", "Consumer Services", "sector"),
    ("NIFTY INDIA CONSUMPTION", "Consumption", "sector"), ("NIFTY INDIA DEFENCE", "Defence", "sector"),
    ("NIFTY PSE", "PSE (state-owned)", "theme"), ("NIFTY COMMODITIES", "Commodities", "theme"),
    ("NIFTY MIDCAP 100", "Midcap 100", "size"), ("NIFTY SMALLCAP 100", "Smallcap 100", "size"),
)
BENCH_SECTORS = "NIFTY 50"
DRILL_TOP = 20              # a sector index with more members shows its 20 largest by weight
LIST_URL = "https://archives.nseindia.com/content/indices/%s"
LIST_TTL_S = 7 * 86400
# NSE's constituent list per sector index (archives.nseindia.com/content/indices/, verified 2026-12-02)
SECTOR_LISTS = {
    "NIFTY BANK": "ind_niftybanklist.csv", "NIFTY PRIVATE BANK": "ind_nifty_privatebanklist.csv",
    "NIFTY PSU BANK": "ind_niftypsubanklist.csv", "NIFTY FINANCIAL SERVICES": "ind_niftyfinancelist.csv",
    "NIFTY IT": "ind_niftyitlist.csv", "NIFTY AUTO": "ind_niftyautolist.csv", "NIFTY PHARMA": "ind_niftypharmalist.csv",
    "NIFTY HEALTHCARE INDEX": "ind_niftyhealthcarelist.csv", "NIFTY FMCG": "ind_niftyfmcglist.csv",
    "NIFTY METAL": "ind_niftymetallist.csv", "NIFTY ENERGY": "ind_niftyenergylist.csv",
    "NIFTY OIL & GAS": "ind_niftyoilgaslist.csv", "NIFTY REALTY": "ind_niftyrealtylist.csv",
    "NIFTY MEDIA": "ind_niftymedialist.csv", "NIFTY CAPITAL GOODS": "ind_niftyCapitalGoods_list.csv",
    "NIFTY INFRASTRUCTURE": "ind_niftyinfralist.csv", "NIFTY INDIA CONSUMPTION": "ind_niftyconsumptionlist.csv",
    "NIFTY INDIA DEFENCE": "ind_niftyindiadefence_list.csv", "NIFTY PSE": "ind_niftypselist.csv",
    "NIFTY COMMODITIES": "ind_niftycommoditieslist.csv", "NIFTY MIDCAP 100": "ind_niftymidcap100list.csv",
    "NIFTY SMALLCAP 100": "ind_niftysmallcap100list.csv",
}
# no list file on NSE's archive: the NIFTY 500 stocks of the matching NSE industry stand in (said on the page)
SECTOR_INDUSTRY = {"NIFTY POWER": "Power", "NIFTY TELECOMMUNICATIONS": "Telecommunication",
                   "NIFTY CONSUMER SERVICES": "Consumer Services"}

PR_URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR%s.zip"
HI52_URL = "https://nsearchives.nseindia.com/content/CM_52_wk_High_low_%s.csv"
INDEX_URL = "https://archives.nseindia.com/content/indices/ind_close_all_%s.csv"
ALL_INDICES_URL = net.NSE_API + "allIndices"

NOTE = ("Colours show how far each stock moved over the period, not where it goes next. One day's colours are "
        "mostly noise; a heat map is a starting point for a closer look, never a signal on its own. Nothing here "
        "changes a probability: the odds of a move are on the Analyze tab.")
DISCLAIMER = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and "
              "unofficial. Probabilities are simulations from past prices, not promises.")


class HeatmapError(Exception):
    pass


# ----------------------------------------------------------------------------- files

_MEM = {}
_MEM_ORDER = []
_LOCK = threading.Lock()


def _remember(key, value):
    with _LOCK:
        if key not in _MEM:
            _MEM_ORDER.append(key)
        _MEM[key] = value
        while len(_MEM_ORDER) > 60:
            _MEM.pop(_MEM_ORDER.pop(0), None)
    return value


def _recall(key):
    with _LOCK:
        return _MEM.get(key, KeyError)


def _offline_text(offline, name):
    path = os.path.join(offline, name)
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        raw = fh.read()
    return raw


def _cached_fetch(url, cache_name, d, now, *, extract=None):
    """Text of a dated NSE file, cached gzipped under .cache/heatmap/; None when NSE has no file (404)."""
    path = net.cache_path("heatmap", cache_name + ".gz")
    missing = path[:-3] + ".missing"
    if os.path.exists(path):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                return fh.read()
        except (OSError, EOFError):
            pass
    if os.path.exists(missing):
        return None
    try:
        raw = net.fetch(url, timeout=40)
    except net.NetError as e:
        if e.status == 404:
            if (now.date() - d).days > 3:
                try:
                    net.write_atomic(missing, b"404")
                except OSError:
                    pass
            return None
        raise
    text = extract(raw) if extract else raw.decode("utf-8", "replace")
    if text is None:
        return None
    try:
        net.write_atomic(path, gzip.compress(text.encode("utf-8")))
    except OSError:
        pass                                        # read-only filesystem: only speed is lost
    return text


def _mcap_from_zip(raw):
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return None
    for n in z.namelist():
        if os.path.basename(n).lower().startswith("mcap") and n.lower().endswith(".csv"):
            return z.read(n).decode("utf-8", "replace")
    return None


def parse_mcap(text):
    """mcap<DDMMYYYY>.csv text -> {NSE code: {"close", "shares", "mcap", "series", "name"}} (EQ preferred)."""
    out = {}
    rdr = csv.reader(io.StringIO(text))
    head = None
    for raw in rdr:
        row = [c.strip() for c in raw]
        if head is None:
            if row and row[0].lower().startswith("trade date"):
                head = [c.lower() for c in row]
            continue
        if len(row) < len(head):
            continue
        r = dict(zip(head, row))
        code, series = r.get("symbol"), r.get("series")
        if not code or series not in ("EQ", "BE", "BZ", "SM", "ST"):
            continue
        try:
            close = float(r.get("close price/paid up value(rs.)", "").replace(",", ""))
            shares = float(r.get("issue size", "").replace(",", ""))
            mcap = float(r.get("market cap(rs.)", "").replace(",", ""))
        except ValueError:
            continue
        if code in out and out[code]["series"] == "EQ":
            continue
        out[code] = {"close": close, "shares": shares, "mcap": mcap, "series": series,
                     "name": " ".join(r.get("security name", "").split())}
    return out


def parse_52w(text):
    """CM_52_wk_High_low CSV -> {NSE code: {"high52", "high52_date", "low52", "low52_date"}} (EQ preferred)."""
    out = {}
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.upper().startswith('"SYMBOL"') or ln.upper().startswith("SYMBOL")), None)
    if start is None:
        return out
    for raw in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
        r = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        code, series = r.get("SYMBOL"), r.get("SERIES")
        try:
            hi = float(r.get("ADJUSTED_52_WEEK_HIGH", ""))
            lo = float(r.get("ADJUSTED_52_WEEK_LOW", ""))
        except ValueError:
            continue
        if not code or (code in out and series != "EQ"):
            continue
        out[code] = {"high52": hi, "high52_date": r.get("52_WEEK_HIGH_DATE"), "low52": lo,
                     "low52_date": r.get("52_WEEK_LOW_DT")}
    return out


def parse_index_close(text):
    """ind_close_all CSV -> {INDEX NAME upper: close}."""
    out = {}
    for raw in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        name = " ".join((r.get("Index Name") or "").upper().split())
        try:
            out[name] = float(r.get("Closing Index Value", ""))
        except ValueError:
            continue
    return out


def _stamp(d):
    return d.strftime("%d%m%Y")


class _Files:
    """The dated NSE files for one build, from the network (cached) or from an offline folder."""

    def __init__(self, now, offline=None):
        self.now = now
        self.offline = offline
        self.notes = []
        self.providers = set()

    def _get(self, kind, d):
        key = (kind, d.isoformat(), self.offline)
        hit = _recall(key)
        if hit is not KeyError:
            return hit
        text = None
        if self.offline:
            if kind == "mcap":
                raw = _offline_text(self.offline, "mcap%s.csv" % _stamp(d))
                if raw is None:
                    z = _offline_text(self.offline, "PR%s.zip" % d.strftime("%d%m%y"))
                    text = _mcap_from_zip(z) if z else None
                else:
                    text = raw.decode("utf-8", "replace")
            else:
                name = {"hi52": "CM_52_wk_High_low_%s.csv", "index": "ind_close_all_%s.csv",
                        "bhav": "sec_bhavdata_full_%s.csv"}[kind] % _stamp(d)
                raw = _offline_text(self.offline, name)
                text = raw.decode("utf-8", "replace") if raw is not None else None
        elif kind == "mcap":
            text = _cached_fetch(PR_URL % d.strftime("%d%m%y"), "mcap%s.csv" % _stamp(d), d, self.now,
                                 extract=_mcap_from_zip)
        elif kind == "hi52":
            text = _cached_fetch(HI52_URL % _stamp(d), "CM_52_wk_High_low_%s.csv" % _stamp(d), d, self.now)
        elif kind == "index":
            text = _cached_fetch(INDEX_URL % _stamp(d), "ind_close_all_%s.csv" % _stamp(d), d, self.now)
        elif kind == "bhav":
            from nsetrader import data                  # lazy: shares data.py's bhavcopy cache and health
            try:
                parsed = data.latest_bhavcopy(d)
            except Exception:
                parsed = None
            return _remember(key, parsed) if parsed is not None else None
        if text is None:
            return None
        parsed = {"mcap": parse_mcap, "hi52": parse_52w, "index": parse_index_close,
                  "bhav": _parse_bhav}[kind](text)
        if not parsed:
            return None
        return _remember(key, parsed)

    def get(self, kind, d):
        try:
            return self._get(kind, d)
        except net.NetError as e:
            self.notes.append("NSE %s file for %s unavailable: %s" % (kind, d.isoformat(), e))
            return None

    def many(self, kind, days, workers=4):
        days = list(days)
        if not days:
            return {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(days))) as ex:
            return dict(zip(days, ex.map(lambda d: self.get(kind, d), days)))


def _parse_bhav(text):
    from nsetrader import data
    return data.parse_bhavcopy(text)


# ----------------------------------------------------------------------------- dates

def anchor(session, period):
    """The session whose close a move over `period` is measured from (market.prev_trading_day counts)."""
    s = market._as_date(session)
    if period in _SESSIONS:
        return market.prev_trading_day(s, _SESSIONS[period])
    if period == "ytd":
        return market.prev_trading_day(dt.date(s.year, 1, 1))
    if period == "1y":
        d = s - dt.timedelta(days=365)
        return d if market.is_trading_day(d) else market.prev_trading_day(d)
    raise ValueError("period must be one of %s" % ", ".join(PERIODS))


def _target_session(now):
    """Today when today's session has started, else the last session that closed."""
    d = now.date()
    if market.is_trading_day(d) and now.time() >= market.OPEN:
        return d
    return market.last_completed_session(now)


def _latest_with(files, kind, start, tries=7):
    d = start
    for _ in range(tries):
        if files.get(kind, d):
            return d
        d = market.prev_trading_day(d)
    return None


# ----------------------------------------------------------------------------- live

def _live_rows(members, offline=None):
    """{symbol: (last, date)} from the live (delayed) daily bars; offline reads live_<SYMBOL>.json."""
    out = {}
    if offline:
        for sym in members:
            raw = _offline_text(offline, "live_%s.json" % symbols.nse_code(sym).replace("&", "_and_"))
            if raw:
                j = json.loads(raw.decode("utf-8"))
                out[sym] = (float(j["last"]), dt.date.fromisoformat(j["date"]))
        return out
    from nsetrader import data
    got = data.get_many(members, "1d", 15, workers=8)
    for sym in members:
        s = got.get(sym)
        if s is None or isinstance(s, Exception) or len(s) < 1:
            continue
        out[sym] = (float(s.c[-1]), s.date(len(s) - 1))
    return out


def _live_indices(offline=None):
    """{INDEX NAME upper: last} from NSE's allIndices (best effort)."""
    try:
        if offline:
            raw = _offline_text(offline, "allIndices.json")
            j = json.loads(raw.decode("utf-8")) if raw else {}
        else:
            j = net.fetch_json(ALL_INDICES_URL, session=net.nse_session(), timeout=15)
    except (net.NetError, ValueError):
        return {}
    out = {}
    for r in (j or {}).get("data") or []:
        name = " ".join(str(r.get("index") or r.get("indexSymbol") or "").upper().split())
        try:
            out[name] = float(r.get("last"))
        except (TypeError, ValueError):
            continue
    return out


# ----------------------------------------------------------------------------- build

def _nice_ratio(r):
    """The simple ratio p/q (q <= 4) a split, bonus or consolidation would give, when r is within 0.5% of one."""
    if r <= 0:
        return None
    inv = r < 1
    x = 1 / r if inv else r
    if x < SPLIT_RATIO:
        return None
    for q in (1, 2, 3, 4):
        p = round(x * q)
        if p > q and abs(x - p / q) / (p / q) <= 0.005:
            return (q / p) if inv else (p / q)
    return None


def _adjusted_bars(syms, lookback_days, offline=None):
    """{symbol: {date: (close, volume)}} from the provider's split- and bonus-adjusted daily bars
    (data.get_series), for the few stocks whose share count changed. Offline: none (the ratio rule answers)."""
    if offline or not syms:
        return {}
    from nsetrader import data

    def one(sym):
        try:
            ser = data.get_series(sym, "1d", lookback_days)
        except Exception:                                       # noqa: BLE001 - the ratio rule answers
            return sym, None
        return sym, {ser.date(i): (ser.c[i], ser.v[i]) for i in range(len(ser))}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(syms))) as ex:
        return {k: v for k, v in ex.map(one, syms) if v}


# NSE's daily files (the bhavcopy's PREV_CLOSE, the market-cap file's closes, even the 52-week file: VEDL's high was
# still the pre-demerger 795 in Dec 2026) are not adjusted for a demerger, whose share count does not change. A
# stock that looks cut (a fall of CUT_MOVE_PCT or more over the period, or CUT_FROM_HIGH_PCT below its 52-week high)
# is read from data.get_series, which back-adjusts demergers from NSE's ex-date open / previous close
# (data.corporate_adjust); when that series names a corporate action, its closes give the move, the 52-week range and
# the history stats. A real fall reads the same on both, so a false alarm costs one download and changes nothing.
CUT_MOVE_PCT = -40.0
CUT_FROM_HIGH_PCT = -45.0
CA_NOTE = ("adjusted for a corporate action (likely a demerger) that NSE's raw files do not adjust; move from the "
           "adjusted daily bars")


def _looks_cut(row):
    ch, fh = row.get("change_pct"), row.get("from_high_pct")
    return (ch is not None and ch <= CUT_MOVE_PCT) or (fh is not None and fh <= CUT_FROM_HIGH_PCT)


def _corporate_bars(syms, lookback_days):
    """{symbol: Series} for the symbols whose adjusted daily bars name a corporate-action adjustment."""
    from nsetrader import data

    def one(sym):
        try:
            ser = data.get_series(sym, "1d", lookback_days)
        except Exception:                                       # noqa: BLE001 - the raw numbers stay
            return sym, None
        return sym, ser if any("corporate action" in n and "multiplied by" in n for n in ser.notes) else None
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(syms))) as ex:
        return {k: v for k, v in ex.map(one, syms) if v is not None}


def _fix_unadjusted(rows, changed, a, session, hist_days, use_live, offline):
    """Re-read the rows of stocks that look cut by an unadjusted demerger (see CUT_MOVE_PCT)."""
    sus = [r for r in rows if r["symbol"] not in changed and _looks_cut(r)]
    if offline or not sus:
        return
    lookback = max((session - a).days, 380) + 15
    got = _corporate_bars([r["symbol"] for r in sus], lookback)
    for r in sus:
        ser = got.get(r["symbol"])
        if ser is None:
            continue
        dates = [ser.date(i) for i in range(len(ser))]
        then_i = max((i for i, d in enumerate(dates) if d <= a), default=None)
        now_i = max((i for i, d in enumerate(dates) if d <= session), default=None)
        if then_i is None or now_i is None:
            continue
        last_px = r["last"] if (use_live and r.get("last")) else ser.c[now_i]
        chg = mapcore.pct(last_px, ser.c[then_i])
        if chg is None:
            continue
        r["change_pct"] = chg
        r["ref"] = mapcore.clip(ser.c[then_i])
        lo = max(0, now_i - 249)
        high, low = max(max(ser.h[lo:now_i + 1]), last_px), min(min(ser.l[lo:now_i + 1]), last_px)
        r["high52"], r["low52"] = mapcore.clip(high), mapcore.clip(low)
        r["from_high_pct"] = mapcore.pct(last_px, high)
        by = {dates[i]: (ser.c[i], ser.v[i]) for i in range(len(ser))}
        seq = [by[d] for d in hist_days if d in by]
        if seq:
            r.update(mapcore.history_stats([c for c, _ in seq], [v for _, v in seq], last=last_px))
        r["note"] = CA_NOTE


def _shares_changed(a_row, b_row):
    """The share-count ratio b / a when it moved by SPLIT_RATIO or more, else None."""
    if not a_row or not b_row or not a_row.get("shares"):
        return None
    r = b_row["shares"] / a_row["shares"]
    return r if (r >= SPLIT_RATIO or r <= 1 / SPLIT_RATIO) else None


def share_changes(codes, d, *, now=None, offline=None):
    """{code: shares(d) / shares(session before d)} for the codes whose count moved by SPLIT_RATIO or more."""
    d = market._as_date(d)
    now = market.as_ist(market.parse_now(now)) if isinstance(now, str) else (market.as_ist(now) if now else market.now_ist())
    files = _Files(now, offline)
    prev = market.prev_trading_day(d)
    a, b = files.get("mcap", prev), files.get("mcap", d)
    if not a or not b:
        raise LookupError("NSE's market-cap file for %s is not published yet" % (prev if not a else d).isoformat())
    out = {}
    for code in codes:
        r = _shares_changed(a.get(code), b.get(code))
        if r:
            out[code] = r
    return out


def adjusted_prev_close(symbol, d, ratio, raw_prev, *, offline=None):
    d = market._as_date(d)
    prev = market.prev_trading_day(d)
    by = _adjusted_bars([symbol], 20, offline).get(symbol) or {}
    if prev in by and by[prev][0]:
        return mapcore.clip(by[prev][0])
    nice = _nice_ratio(ratio)
    if nice and raw_prev:
        return mapcore.clip(raw_prev / nice)
    return None


def sector_members(index_name, *, offline=None):
    """(members [{symbol, name, industry}], source text, approximate: bool) for a sector index of SECTOR_INDICES."""
    name = " ".join(str(index_name or "").upper().split())
    if name in SECTOR_LISTS:
        fname = SECTOR_LISTS[name]
        text = None
        if offline:
            raw = _offline_text(offline, fname)
            text = raw.decode("utf-8-sig", "replace") if raw else None
        else:
            path = net.cache_path("heatmap", "lists", fname)
            fresh = os.path.exists(path) and (dt.datetime.now().timestamp() - os.path.getmtime(path)) < LIST_TTL_S
            if fresh:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            else:
                try:
                    text = net.fetch(LIST_URL % fname, timeout=20).decode("utf-8-sig", "replace")
                    if text.startswith("Company Name"):
                        try:
                            net.write_atomic(path, text)
                        except OSError:
                            pass
                except net.NetError:
                    if os.path.exists(path):              # a stale list beats none
                        with open(path, encoding="utf-8") as fh:
                            text = fh.read()
        if text and text.startswith("Company Name"):
            out = []
            for r in csv.DictReader(io.StringIO(text)):
                code = (r.get("Symbol") or "").strip()
                if code and (r.get("Series") or "EQ").strip() in ("EQ", "BE", "BZ"):
                    out.append({"symbol": code + ".NS", "name": (r.get("Company Name") or code).strip(),
                                "industry": (r.get("Industry") or "Other").strip()})
            if out:
                return out, "NSE constituent list (%s)" % fname, False
        raise HeatmapError("NSE's member list for %s is unavailable" % name)
    if name in SECTOR_INDUSTRY:
        ind = SECTOR_INDUSTRY[name]
        out = [m for m in symbols.universe("nifty500") if m.get("industry") == ind]
        if out:
            return out, ("approximation: NSE has no member file for %s on its archive, so these are the NIFTY 500 "
                         "stocks in the %s industry" % (name.title().replace("Nifty", "NIFTY"), ind)), True
    raise ValueError("unknown sector index %r" % index_name)


def build_sector(index_name, period="1d", *, now=None, offline=None, live=None, top=DRILL_TOP):
    """The heat map of one sector index's members (heatmap.md §10): its 20 largest by weight when it has more.
    Weight = the stock's share of the members' full market cap (NSE's own index weights use free float with caps
    and are not published as a file). The benchmark is the sector index itself."""
    name = " ".join(str(index_name or "").upper().split())
    meta = next((x for x in SECTOR_INDICES if x[0] == name), None)
    if meta is None:
        raise ValueError("unknown sector index %r" % index_name)
    period = (period or "1d").lower()
    if period not in PERIODS:
        raise ValueError("period must be one of %s" % ", ".join(PERIODS))
    members, source, approx = sector_members(name, offline=offline)
    nowp = market.as_ist(market.parse_now(now)) if isinstance(now, str) else (market.as_ist(now) if now else market.now_ist())
    files = _Files(nowp, offline)
    published = _latest_with(files, "mcap", _target_session(nowp))
    mc = files.get("mcap", published) if published else None
    if not mc:
        raise HeatmapError("NSE's daily market-cap files are unavailable for the last 7 sessions")
    caps = {m["symbol"]: (mc.get(symbols.nse_code(m["symbol"])) or {}).get("mcap") or 0.0 for m in members}
    total = sum(caps.values())
    weights = {s: round(c / total * 100, 3) if total else None for s, c in caps.items()}
    ranked = sorted(members, key=lambda m: -caps[m["symbol"]])
    shown = ranked[:top]
    shown_w = sum(weights[m["symbol"]] or 0 for m in shown)
    label = meta[1]
    drill = {"index": name, "label": label, "kind": meta[2], "total": len(members), "shown": len(shown),
             "shown_weight_pct": round(shown_w, 1), "top": top, "source": source, "approximate": approx,
             "weight_basis": ("weight = share of the %s members' full market cap (NSE's index weights use free "
                              "float with caps)" % ("listed" if approx else name.title().replace("Nifty", "NIFTY")))}
    doc = build("nifty50", period, now=now, offline=offline, live=live,
                _sector={"members": shown, "label": name.replace("NIFTY", "NIFTY", 1), "bench": name,
                         "weights": weights, "drill": drill})
    if len(members) > len(shown):
        doc["notes"].insert(0, "%s has %d members; showing the %d largest by weight (%s%% of its market cap)." % (
            name, len(members), len(shown), ("%.0f" % shown_w)))
    if approx:
        doc["notes"].insert(0, source[0].upper() + source[1:] + ".")
    return doc


def _ratio_note(r):
    if r >= 1:
        return "adjusted for a split or bonus (shares x%s)" % ("%.2f" % r).rstrip("0").rstrip(".")
    return "adjusted for a share consolidation (shares x%.2f)" % r


def build(universe="nifty50", period="1d", *, now=None, offline=None, live=None, _sector=None):
    """The heat map document (heatmap.md §6). live: None = automatic (session started and the list is small
    enough), False = files only. _sector (build_sector): {"members", "label", "bench", "drill"}."""
    universe = (universe or "nifty50").lower()
    period = (period or "1d").lower()
    if _sector is None and universe not in UNIVERSES:
        raise ValueError("universe must be one of %s" % ", ".join(UNIVERSES))
    if period not in PERIODS:
        raise ValueError("period must be one of %s" % ", ".join(PERIODS))
    now = market.as_ist(market.parse_now(now)) if isinstance(now, str) else (market.as_ist(now) if now else market.now_ist())
    files = _Files(now, offline)
    notes = files.notes
    members = _sector["members"] if _sector else symbols.universe(universe)
    label = _sector["label"] if _sector else UNIVERSE_LABELS[universe]
    bench_name = _sector["bench"] if _sector else BENCH[universe]
    target = _target_session(now)

    # the latest session NSE has published files for
    published = _latest_with(files, "mcap", target)
    if published is None:
        raise HeatmapError("NSE's daily market-cap files are unavailable for the last 7 sessions")
    use_live = False
    if published < target and live is not False and len(members) <= LIVE_MAX:
        use_live = True
    elif published < target:
        notes.append("NSE publishes the day's files after the close; this map shows %s, the last published "
                     "session%s." % (published.strftime("%a %d %b"),
                                     "" if len(members) <= LIVE_MAX else " (live prices only for NIFTY 50 and NIFTY 100)"))
    session = target if use_live else published
    a = anchor(session, period)
    mc_now = files.get("mcap", published)
    mc_then = files.get("mcap", a) if a != published else mc_now
    if mc_then is None:
        a2 = _latest_with(files, "mcap", a)
        if a2 is None:
            raise HeatmapError("no NSE market-cap file near %s" % a.isoformat())
        notes.append("No NSE file for %s; measured from %s." % (a.isoformat(), a2.isoformat()))
        a, mc_then = a2, files.get("mcap", a2)
    bhav = files.get("bhav", published) if not use_live or period == "1d" else None
    hi52 = files.get("hi52", published) or {}
    if not hi52:
        notes.append("52-week highs unavailable for %s." % published.isoformat())
    live_px = {}
    if use_live:
        try:
            live_px = {s: v for s, v in _live_rows([m["symbol"] for m in members], offline).items() if v[1] == session}
        except Exception as e:                                  # noqa: BLE001 - the files still answer
            notes.append("Live prices unavailable (%s); showing %s." % (type(e).__name__, published.isoformat()))
        if not live_px:
            use_live, session = False, published
            a = anchor(session, period)
            mc_then = files.get("mcap", a) or mc_then
            bhav = files.get("bhav", published)
    hist_days = _history_days(published)
    stats = _history(files, hist_days, [symbols.nse_code(m["symbol"]) for m in members])
    mc_hist = files.get("mcap", hist_days[0]) or {}
    n_sessions = max(1, len(market.trading_days(a, session)) - 1)

    rows = []
    changed = {}
    hist_changed = set()
    for m in members:
        sym = m["symbol"]
        code = symbols.nse_code(sym)
        now_row, then_row = (mc_now or {}).get(code), (mc_then or {}).get(code)
        row = {"symbol": sym, "name": m.get("name") or (now_row or {}).get("name") or code,
               "sector": m.get("industry") or "Other", "last": None, "ref": None, "change_pct": None,
               "mcap": None, "note": None}
        last = None
        if use_live and sym in live_px:
            last = live_px[sym][0]
        elif now_row:
            last = now_row["close"]
        b = (bhav or {}).get(code) if (bhav and not use_live) else None
        if b and b.get("close"):
            last = b["close"]
        ref = None
        ratio = _shares_changed(then_row, now_row)
        if ratio:
            changed[sym] = (ratio, row)
            ref = then_row["close"]
        elif period == "1d" and not use_live and b and b.get("prev_close"):
            ref = b["prev_close"]
        elif then_row and now_row:
            ref = then_row["close"]
        elif now_row and not then_row:
            row["note"] = "not listed on %s" % a.strftime("%d %b %Y")
        if now_row and last:
            row["mcap"] = round(now_row["shares"] * last / 1e7, 2)          # rupees crore
        row["last"] = mapcore.clip(last)
        row["ref"] = mapcore.clip(ref)
        row["change_pct"] = mapcore.pct(last, ref)
        h = hi52.get(code)
        if h and last:
            high = max(h["high52"], last)
            row["high52"] = mapcore.clip(high)
            row["from_high_pct"] = mapcore.pct(last, high)
            row["low52"] = mapcore.clip(min(h["low52"], last))
        if b and not use_live:
            row["turnover_cr"] = mapcore.clip((b.get("turnover_lakhs") or 0) / 100)
            row["deliv_pct"] = mapcore.clip(b.get("deliv_pct"))
        hs = stats.get(code) or {}
        if _shares_changed(mc_hist.get(code), now_row):
            hist_changed.add(sym)
            hs = {}
        row.update(mapcore.history_stats(hs.get("closes") or [], hs.get("volumes") or [], last=last))
        row["gap_pct"] = hs.get("gap_pct") if (period == "1d" and not use_live and sym not in changed) else None
        rows.append(row)

    adj = _adjusted_bars(sorted(set(changed) | hist_changed), max((session - a).days, (published - hist_days[0]).days) + 15,
                         offline) if (changed or hist_changed) else {}
    for row in rows:
        by = adj.get(row["symbol"])
        if row["symbol"] in hist_changed and by:
            seq = [by[d] for d in hist_days if d in by]
            row.update(mapcore.history_stats([c for c, _ in seq], [v for _, v in seq], last=row["last"]))
    if changed:
        for sym, (ratio, row) in changed.items():
            by = adj.get(sym) or {}
            then = (by.get(a) or (None, None))[0]
            last_px = row["last"] if use_live else (by.get(session) or (None, None))[0]
            chg = mapcore.pct(last_px, then)
            nice = _nice_ratio(ratio)
            if chg is not None:
                row["change_pct"] = chg
                row["ref"] = mapcore.clip(row["last"] / (1 + chg / 100)) if row["last"] else None
                row["note"] = "share count changed x%.2f; move from split- and bonus-adjusted daily bars" % ratio
            elif nice:
                row["ref"] = mapcore.clip(row["ref"] / nice)
                row["change_pct"] = mapcore.pct(row["last"], row["ref"])
                row["note"] = _ratio_note(nice)
            else:
                row["change_pct"] = row["ref"] = None
                row["note"] = ("share count changed x%.2f (a split, bonus, issue or merger) and no adjusted bars "
                               "were available" % ratio)

    _fix_unadjusted(rows, changed, a, session, hist_days, use_live, offline)

    for row in rows:
        row["move_sigmas"] = mapcore.move_in_sigmas(row["change_pct"], row.get("sigma_pct"), n_sessions)

    missing = [r["symbol"] for r in rows if r["change_pct"] is None]
    if len(missing) == len(rows):
        raise HeatmapError("no stock of %s has prices for %s" % (label, period))
    if missing:
        notes.append("No %s move for %d stock%s: %s." % (PERIOD_LABELS[period], len(missing),
                                                          "" if len(missing) == 1 else "s",
                                                          ", ".join(symbols.nse_code(s) for s in missing[:8])
                                                          + ("…" if len(missing) > 8 else "")))
    if use_live and len(live_px) < len(members):
        notes.append("Live prices for %d of %d stocks; the rest show %s's close." % (
            len(live_px), len(members), published.strftime("%a %d %b")))

    if period in ("3m", "6m", "ytd", "1y"):
        notes.append("Built from today's %s list: stocks that left the index during the period are missing "
                     "(survivorship bias), so the map looks better than the index did." % label)
    sectors, bench = _sector_table(files, session, published, use_live, offline, bench_name)
    bench_pct = bench.get("returns", {}).get(period) if bench else None
    if _sector:
        for r in rows:
            r["index_weight_pct"] = _sector["weights"].get(r["symbol"])
    summary = mapcore.summarize(rows, bench_pct=bench_pct, bench_name=bench_name,
                                weight_key="index_weight_pct" if _sector else "mcap",
                                gap_scale=math.sqrt(_SESSIONS.get(period, 126 if period == "ytd" else 252)))
    mapcore.rotation(sectors, {"returns": (bench or {}).get("sector_bench_returns") or {}})
    provs = ["nse-archives (PR market cap%s)" % (", bhavcopy" if bhav else "")]
    if use_live:
        provs.append("moneycontrol (live daily bars, delayed)")
    return {
        "kind": "heatmap", "market": "in", "currency": "INR", "mcap_unit": "₹ crore",
        "universe": "sector" if _sector else universe, "universe_label": label,
        "period": period, "period_label": PERIOD_LABELS[period], "periods": list(PERIODS),
        "universes": [{"key": k, "label": UNIVERSE_LABELS[k], "periods": list(PERIODS)} for k in UNIVERSES],
        "scale_pct": SCALE_PCT[period],
        "as_of": session.isoformat(), "from": a.isoformat(), "published": published.isoformat(),
        "live": bool(use_live), "delayed": True,
        "generated_at": now.isoformat(timespec="seconds"), "timezone": "Asia/Kolkata",
        "size_basis": (_sector["drill"]["weight_basis"] if _sector else
                       "full market cap (NSE issue size x price); NSE's own indices weight by free float"),
        "bench": {"name": bench_name, "change_pct": mapcore.clip(bench_pct)},
        "drill": _sector["drill"] if _sector else None,
        "size_key": "index_weight_pct" if _sector else "mcap",
        "rows": rows, "groups": summary["groups"], "breadth": summary["breadth"],
        "contributors": summary["contributors"], "lists": summary["lists"], "insights": summary["insights"],
        "sectors": sectors, "sector_bench": BENCH_SECTORS, "rotation_windows": {"long": "1m", "short": "1w"},
        "providers": provs, "notes": notes, "note": NOTE, "disclaimer": DISCLAIMER,
    }


def _history_days(published):
    """The latest session and the RVOL_SESSIONS before it, oldest first."""
    days = [published]
    for _ in range(RVOL_SESSIONS):
        days.append(market.prev_trading_day(days[-1]))
    return days[::-1]


def _history(files, days, codes):
    """{code: {"closes", "volumes", "gap_pct"}} over the bhavcopies of `days` (best effort). The bhavcopy is not
    adjusted for splits or bonuses (its PREV_CLOSE is the raw close before an ex-date), so build() drops these
    numbers for a stock whose share count changed in the window and reads its adjusted daily bars instead."""
    got = files.many("bhav", days)
    published = days[-1]
    have = [got[x] for x in days if got.get(x)]
    if not have or not got.get(published):
        return {}
    out = {}
    for code in codes:
        seq = [day[code] for day in have if code in day]
        if not seq or seq[-1].get("date") != published.isoformat():
            continue
        last = seq[-1]
        out[code] = {"closes": [r["close"] for r in seq], "volumes": [float(r.get("volume") or 0) for r in seq],
                     "gap_pct": mapcore.pct(last.get("open"), last.get("prev_close"))}
    return out


def _sector_table(files, session, published, use_live, offline, bench_name):
    """Sector index rows with returns over every period, the universe benchmark and NIFTY 50's returns."""
    anchors = {p: anchor(session, p) for p in PERIODS}
    days = sorted(set(anchors.values()) | {published})
    got = files.many("index", days)
    now_close = dict(got.get(published) or {})
    if use_live:
        live = _live_indices(offline)
        if live:
            now_close.update(live)
        else:
            files.notes.append("Live index values unavailable; the sector table shows %s's close."
                               % published.strftime("%a %d %b"))
    if not now_close:
        files.notes.append("NSE index closes unavailable; no sector table.")
        return [], None

    def returns(name):
        last = now_close.get(name)
        out = {}
        for p, d in anchors.items():
            then = (got.get(d) or {}).get(name)
            out[p] = mapcore.pct(last, then)
        return last, out

    rows = []
    for name, label, kind in SECTOR_INDICES:
        if name not in now_close:
            continue
        last, ret = returns(name)
        rows.append({"name": name, "label": label, "kind": kind, "last": mapcore.clip(last), "returns": ret,
                     "drill": True, "drill_approx": name not in SECTOR_LISTS})
    blast, bret = returns(bench_name)
    _, sret = returns(BENCH_SECTORS)
    return rows, {"name": bench_name, "last": mapcore.clip(blast), "returns": bret, "sector_bench_returns": sret}
