"""NSE symbols: .NS normalization, provider codes, NIFTY universes (DESIGN.md §4.3).

normalize(" reliance ") -> "RELIANCE.NS". A symbol that already ends in ".NS" keeps it (upper-cased);
a bare one gets ".NS". "NSE:TCS" and URL-encoded input ("M%26M.NS") are accepted. ".BO" (BSE) and any
other suffix raise ValueError, as do index names ("^NSEI", "NIFTY 50": use data.index_series) and
anything outside NSE_RE (letters, digits, "&" and "-", 1 to 20 characters before ".NS").

nse_code("M&M.NS") -> "M&M"; url_code("M&M.NS") -> "M%26M" (for query strings; "-" stays, so
"BAJAJ-AUTO" and "360ONE" pass through unchanged). provider_code(sym, provider) applies
PROVIDER_CODES overrides; none were needed for Moneycontrol across the whole NIFTY 200 on
2026-11-24 (it takes the bare NSE code, URL-encoded), and Yahoo takes the .NS symbol itself.

Universes: nifty50, nifty100, nifty200, nifty500 (NSE archives
https://archives.nseindia.com/content/indices/ind_nifty{50,100,200,500}list.csv, columns
"Company Name,Industry,Symbol,Series,ISIN Code") and all (EQUITY_L.csv, series EQ only; industry filled
from the NIFTY 500 list when known). The CSVs bundled in nsetrader/data/ were downloaded on 2026-11-24
(NIFTY 50/100/200/500 have 50/100/200/501 rows; the 500 list holds a few BE/RR series names and one
placeholder, "Dummy HEG Ltd." (DUMMYHEG, ISIN DUM545A01024), which universe() leaves out).
universe(name, refresh=True) downloads a fresh copy into .cache/universe/<name>.csv, which is preferred
over the bundled copy from then on.

Stocks with derivatives ("CAS stocks", DESIGN §3): fo_list() / is_fo(sym) read nsetrader/data/fo_stocks.json,
the 218 stock underlyings NSE's https://www.nseindia.com/api/master-quote returned on 2026-11-24
(archives.nseindia.com/content/fo/fo_mktlots.csv now redirects to a circular PDF). fo_list(refresh=True)
fetches a fresh copy into .cache/fo_stocks.json. The list is today's; stocks added to or dropped from F&O
since August 2026 are classified by today's membership.
"""

import csv
import io
import json
import os
import re
import threading
import urllib.parse

from nsetrader import DATA_DIR

__all__ = ["NSE_RE", "normalize", "nse_code", "url_code", "provider_code", "is_valid", "universe",
           "refresh_universe", "info", "fo_list", "is_fo", "refresh_fo_list", "UNIVERSES", "PROVIDER_CODES",
           "series", "SHORTABLE_SERIES"]

NSE_RE = r"^[A-Z0-9&\-]{1,20}\.NS$"
_NSE = re.compile(NSE_RE)

ARCHIVES = "https://archives.nseindia.com/content/indices/"
EQUITY_L_URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
LIST_FILES = {"nifty50": "ind_nifty50list.csv", "nifty100": "ind_nifty100list.csv",
              "nifty200": "ind_nifty200list.csv", "nifty500": "ind_nifty500list.csv"}
UNIVERSES = ("nifty50", "nifty100", "nifty200", "nifty500", "all")

# Provider-specific codes for symbols whose bare NSE code a provider does not accept.
# {"moneycontrol": {"M&M.NS": "..."}, "yahoo": {...}}. Empty: the 2026-11-24 coverage run over the
# NIFTY 200 found every symbol under its own NSE code on Moneycontrol.
PROVIDER_CODES = {"moneycontrol": {}, "yahoo": {}}


def normalize(sym):
    """" reliance " -> "RELIANCE.NS"; keeps ".NS"; rejects ".BO" and other suffixes (ValueError)."""
    if not isinstance(sym, str):
        raise ValueError("a symbol must be text, not %r" % (sym,))
    s = urllib.parse.unquote(sym).strip().upper()
    if s.startswith("NSE:"):
        s = s[4:].strip()
    if not s:
        raise ValueError("empty symbol")
    if s.startswith("^") or " " in s:
        raise ValueError("%r looks like an index name, not an NSE stock symbol (use data.index_series)" % sym)
    if s.endswith(".NS"):
        base = s[:-3]
    elif "." in s:
        suffix = s[s.rfind("."):]
        if suffix == ".BO":
            raise ValueError("%r is a BSE symbol (.BO); only NSE symbols (.NS) are supported" % sym)
        raise ValueError("%r has an unsupported suffix %s; use an NSE symbol such as RELIANCE.NS" % (sym, suffix))
    else:
        base = s
    out = base + ".NS"
    if not _NSE.match(out):
        raise ValueError("%r is not a valid NSE symbol (letters, digits, '&' and '-', up to 20 characters)" % sym)
    return out


def is_valid(sym):
    try:
        normalize(sym)
        return True
    except ValueError:
        return False


def nse_code(sym):
    """"M&M.NS" -> "M&M" (the bare NSE code brokers and Moneycontrol use)."""
    return normalize(sym)[:-3]


def url_code(sym):
    """The bare NSE code, URL-encoded for a query string: "M&M.NS" -> "M%26M"."""
    return urllib.parse.quote(nse_code(sym), safe="-")


def provider_code(sym, provider):
    """The code `provider` knows `sym` by (not URL-encoded)."""
    s = normalize(sym)
    over = PROVIDER_CODES.get(provider, {})
    if s in over:
        return over[s]
    if provider == "yahoo":
        return s
    return s[:-3]


# ------------------------------------------------------------------ universes

_LOCK = threading.Lock()
_PARSED = {}


def _canon(name):
    k = str(name or "nifty200").strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    aliases = {"n50": "nifty50", "n100": "nifty100", "n200": "nifty200", "n500": "nifty500",
               "equity": "all", "equityl": "all", "nse": "all"}
    k = aliases.get(k, k)
    if k not in UNIVERSES:
        raise ValueError("unknown universe %r; use one of %s" % (name, ", ".join(UNIVERSES)))
    return k


def _bundled_path(key):
    return os.path.join(DATA_DIR, "equity_list.csv" if key == "all" else key + ".csv")


def _cache_file(key):
    from nsetrader import net
    return net.cache_path("universe", key + ".csv")


def _source_url(key):
    return EQUITY_L_URL if key == "all" else ARCHIVES + LIST_FILES[key]


def _rows(text):
    rdr = csv.DictReader(io.StringIO(text))
    out = []
    for r in rdr:
        out.append({(k or "").strip(): (v or "").strip() for k, v in r.items()})
    return out


def _validate(key, text):
    rows = _rows(text)
    if key == "all":
        ok = rows and "SYMBOL" in rows[0] and "NAME OF COMPANY" in rows[0]
    else:
        ok = rows and "Symbol" in rows[0] and "Company Name" in rows[0]
    if not ok:
        raise ValueError("NSE answered something that is not the %s list" % key)
    return rows


def refresh_universe(name):
    """Download the list from NSE archives into .cache/universe/<name>.csv; returns the path."""
    from nsetrader import net
    key = _canon(name)
    raw = net.fetch(_source_url(key), timeout=30)
    text = raw.decode("utf-8-sig", "replace")
    _validate(key, text)
    path = _cache_file(key)
    net.write_atomic(path, text.encode("utf-8"))
    with _LOCK:
        _PARSED.pop(path, None)
    return path


def _path_for(key):
    try:
        c = _cache_file(key)
        if os.path.exists(c):
            return c
    except OSError:
        pass
    return _bundled_path(key)


def _load(path, key):
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        raise ValueError("the %s list is missing (%s); run: python3 -m nsetrader universe --name %s --refresh"
                         % (key, path, key))
    with _LOCK:
        hit = _PARSED.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
    with open(path, encoding="utf-8-sig") as fh:
        rows = _validate(key, fh.read())
    out = []
    seen = set()
    for r in rows:
        if key == "all":
            if r.get("SERIES") != "EQ":
                continue
            code, name, industry, isin = r.get("SYMBOL"), r.get("NAME OF COMPANY"), None, r.get("ISIN NUMBER")
        else:
            code, name, industry, isin = r.get("Symbol"), r.get("Company Name"), r.get("Industry"), r.get("ISIN Code")
        if (code or "").upper().startswith("DUMMY") or (isin or "").upper().startswith("DUM"):
            continue  # NSE's placeholder rows (e.g. "Dummy HEG Ltd." during a demerger)
        try:
            sym = normalize(code or "")
        except ValueError:
            continue
        if sym in seen:
            continue
        seen.add(sym)
        out.append({"symbol": sym, "name": name or None, "industry": industry or None, "isin": isin or None})
    with _LOCK:
        _PARSED[path] = (mtime, out)
    return out


def universe(name="nifty200", refresh=False):
    """[{"symbol": "TCS.NS", "name", "industry", "isin"}] for nifty50/100/200/500 or all."""
    key = _canon(name)
    if refresh:
        refresh_universe(key)
    rows = [dict(r) for r in _load(_path_for(key), key)]
    if key == "all":
        ind = {r["symbol"]: r["industry"] for r in _load(_path_for("nifty500"), "nifty500")}
        for r in rows:
            r["industry"] = ind.get(r["symbol"])
    return rows


def info(sym):
    """{"symbol","name","industry","isin","indices": ["nifty50", ...]} from the bundled lists, or None."""
    try:
        s = normalize(sym)
    except ValueError:
        return None
    found = None
    indices = []
    for key in ("nifty50", "nifty100", "nifty200", "nifty500"):
        try:
            rows = _load(_path_for(key), key)
        except ValueError:
            continue
        for r in rows:
            if r["symbol"] == s:
                indices.append(key)
                if found is None:
                    found = dict(r)
                break
    if found is None:
        try:
            for r in _load(_path_for("all"), "all"):
                if r["symbol"] == s:
                    found = dict(r)
                    break
        except ValueError:
            pass
    if found is None:
        return None
    found["indices"] = indices
    return found


# ------------------------------------------------------------------ the NSE series of a stock (EQ, BE, BZ ...)

SHORTABLE_SERIES = ("EQ",)          # trade-for-trade series (BE, BZ) settle every trade: no intraday square-off
_SERIES = {"path": None, "mtime": None, "map": {}}


def series(sym):
    """The stock's NSE series from EQUITY_L ("EQ", "BE", "BZ", ...), or None when it is not in the list
    (a new listing, an ETF, a typo). Trade-for-trade series (BE, BZ) cannot be squared off intraday, so they
    can never be sold short intraday (docs/research/india-rules.md §4.4)."""
    try:
        code = nse_code(sym)
    except ValueError:
        return None
    path = _path_for("all")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    with _LOCK:
        if _SERIES["path"] == path and _SERIES["mtime"] == mtime:
            return _SERIES["map"].get(code)
    try:
        with open(path, encoding="utf-8-sig") as fh:
            rows = _rows(fh.read())
        m = {(r.get("SYMBOL") or "").upper(): (r.get("SERIES") or "").upper() or None for r in rows}
    except (OSError, ValueError):
        m = {}
    with _LOCK:
        _SERIES.update(path=path, mtime=mtime, map=m)
    return m.get(code)


# ------------------------------------------------------------------ stocks with derivatives (F&O)

FO_URL = "https://www.nseindia.com/api/master-quote"
FO_FILE = os.path.join(DATA_DIR, "fo_stocks.json")
_FO = {"path": None, "mtime": None, "codes": frozenset()}


def _fo_cache_file():
    from nsetrader import net
    return net.cache_path("fo_stocks.json")


def refresh_fo_list():
    """Fetch NSE's list of stock underlyings into .cache/fo_stocks.json; returns the path."""
    from nsetrader import market, net
    j = net.fetch_json(FO_URL, session=net.nse_session())
    if not isinstance(j, list) or len(j) < 50 or not all(isinstance(x, str) for x in j):
        raise ValueError("NSE's master-quote answer is not a list of F&O symbols")
    codes = sorted({x.strip().upper() for x in j if x.strip()})
    doc = {"source": FO_URL, "fetched": market.now_ist().date().isoformat(), "symbols": codes}
    path = _fo_cache_file()
    net.write_atomic(path, json.dumps(doc, indent=0) + "\n")
    with _LOCK:
        _FO["path"] = None
    return path


def fo_list(refresh=False):
    """frozenset of NSE codes (bare, e.g. "M&M") that have stock derivatives."""
    if refresh:
        refresh_fo_list()
    path = FO_FILE
    try:
        c = _fo_cache_file()
        if os.path.exists(c):
            path = c
    except OSError:
        pass
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return frozenset()
    with _LOCK:
        if _FO["path"] == path and _FO["mtime"] == mtime:
            return _FO["codes"]
    try:
        with open(path, encoding="utf-8") as fh:
            codes = frozenset(str(x).upper() for x in (json.load(fh).get("symbols") or []))
    except (OSError, ValueError, AttributeError):
        codes = frozenset()
    with _LOCK:
        _FO.update(path=path, mtime=mtime, codes=codes)
    return codes


def is_fo(sym):
    """True when the stock has derivatives (so it is in the closing auction, DESIGN §3)."""
    try:
        return nse_code(sym) in fo_list()
    except ValueError:
        return False
