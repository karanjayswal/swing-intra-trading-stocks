"""US name / ticker search for the analysis page (docs/design/analysts.md §5). US ONLY.

    search(query, limit=8, source=None) -> [{"ticker", "name", "sector", "cik", "match", "score", "in_universe", "etf"}]
    resolve(query, source=None) -> {"status": "ok" | "ambiguous" | "not_found", "ticker", "row", "alternatives",
                                    "message"}

Rows: the bundled S&P 100 (nsetrader/us/data/sp100.csv: ticker, name, sector, CIK) first, then SEC's
company_tickers.json (every SEC-registered ticker with its CIK and title; cached 7 days under
us/sec/company_tickers.json, the same file the picker reads for tickers outside the universe). A ticker typed
exactly wins ("aapl", "brk-b", "BRK/B"); otherwise names match on whole words, then prefixes, with a few common
names (google -> GOOGL, facebook -> META, berkshire -> BRK.B).

ETFs (added 2026-12-04, for US portfolios that hold VOO or QQQ): SEC's list names companies, not fund series, so
Nasdaq's ETF screener (api.nasdaq.com/api/screener/etf, about 5,500 rows: symbol and fund name; cached 7 days under
us/nasdaq/etf-screener.json) adds them, marked "etf": True with the sector "ETF" (a ticker SEC already lists, such
as SPY, is marked too). Offline: DIR/nasdaq/etf-screener.json when present.
"""

import json
import re
import time

from nsetrader import net
from nsetrader.us import pick as _pick
from nsetrader.us.prices import NASDAQ_HEADERS, normalize_ticker
from nsetrader.us.sources import Source, sec_headers

__all__ = ["search", "resolve", "rows", "ALIASES"]

ALIASES = {"google": "GOOGL", "alphabet": "GOOGL", "facebook": "META", "meta": "META", "berkshire": "BRK.B",
           "berkshire hathaway": "BRK.B", "jp morgan": "JPM", "jpmorgan": "JPM", "coke": "KO", "coca cola": "KO",
           "pepsi": "PEP", "walmart": "WMT", "nvidia": "NVDA", "tesla": "TSLA", "microsoft": "MSFT", "apple": "AAPL",
           "amazon": "AMZN", "netflix": "NFLX", "intel": "INTC", "amd": "AMD", "boeing": "BA", "disney": "DIS",
           "exxon": "XOM", "chevron": "CVX", "mcdonalds": "MCD", "mcdonald's": "MCD", "starbucks": "SBUX",
           "visa": "V", "mastercard": "MA", "paypal": "PYPL", "salesforce": "CRM", "oracle": "ORCL", "ibm": "IBM",
           "broadcom": "AVGO", "costco": "COST", "home depot": "HD", "goldman": "GS", "goldman sachs": "GS",
           "morgan stanley": "MS", "bank of america": "BAC", "wells fargo": "WFC", "citi": "C", "citigroup": "C",
           "uber": "UBER", "palantir": "PLTR", "eli lilly": "LLY", "lilly": "LLY", "pfizer": "PFE"}
_TICKER = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,5}(?:[.\-/][A-Za-z])?$")
_STOP = re.compile(r"\b(inc|incorporated|corp|corporation|co|company|ltd|plc|holdings?|group|the|class [a-z]|"
                   r"common stock|ordinary shares|n\.?v\.?|s\.?a\.?|ag)\b\.?", re.I)
_CACHE = {}                 # offline folder ("" = live) -> (loaded at, rows, complete)
RETRY_S = 600               # without SEC's list (network down) the S&P 100 rows are used and SEC is retried later
ETF_URL = "https://api.nasdaq.com/api/screener/etf?tableonly=true&limit=10000&download=true"
ETF_HEADERS = dict(NASDAQ_HEADERS, **{"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                                                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"})


def _norm(s):
    s = _STOP.sub(" ", str(s or "").lower().replace("&", " and "))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


def rows(source=None):
    """S&P 100 rows, then SEC's tickers not in it: [{"ticker", "name", "sector", "cik", "in_universe"}]."""
    source = source or Source()
    key = source.offline or ""
    hit = _CACHE.get(key)
    if hit and (hit[2] or time.time() - hit[0] < RETRY_S):
        return hit[1]
    out, seen = [], set()
    complete = False
    for r in _pick.load_universe("sp100"):
        t = r["ticker"].upper()
        seen.add(t)
        out.append({"ticker": t, "name": r.get("name") or r.get("sec_title") or t, "sector": r.get("sector") or None,
                    "cik": str(r.get("cik") or "").zfill(10) if r.get("cik") else None, "in_universe": True})
    holder = {}

    def produce():
        b = source.get(_pick.COMPANY_TICKERS, headers=sec_headers(), name="sec/company_tickers.json", timeout=30)
        holder["b"] = b
        return b

    try:
        if source.offline:
            raw = produce()
        else:
            try:
                raw = net.cached("us/sec/company_tickers.json", 7 * 86400, produce, stale_on_error=True)
            except OSError:
                raw = holder.get("b") or produce()
        doc = json.loads(raw.decode("utf-8"))
        for v in doc.values():
            t = normalize_ticker(str(v.get("ticker") or ""))
            if not t or t in seen:
                continue
            seen.add(t)
            out.append({"ticker": t, "name": v.get("title") or t, "sector": None,
                        "cik": str(v.get("cik_str")).zfill(10), "in_universe": False})
        complete = True
    except (net.NetError, ValueError, AttributeError):
        complete = bool(source.offline)        # offline without the SEC file: the S&P 100 is all there is
    etf_ok = _add_etfs(out, seen, source)
    _CACHE[key] = (time.time(), out, complete and etf_ok)
    return out


def parse_etfs(raw):
    """[(ticker, fund name)] from Nasdaq's ETF screener answer."""
    doc = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
    data = (doc.get("data") or {}).get("data") or {}
    out = []
    for r in data.get("rows") or []:
        t = normalize_ticker(str(r.get("symbol") or ""))
        name = " ".join(str(r.get("companyName") or "").split())
        if t and name and _TICKER.match(t.replace(".", "")):
            out.append((t, name))
    return out


def _add_etfs(out, seen, source):
    """Add Nasdaq's ETFs to the rows (and mark the ones SEC already listed); False when the list could not be read."""
    holder = {}

    def produce():
        b = source.get(ETF_URL, headers=ETF_HEADERS, name="nasdaq/etf-screener.json", timeout=30)
        parse_etfs(b)                          # a broken answer is not cached
        holder["b"] = b
        return b

    try:
        if source.offline:
            raw = produce()
        else:
            try:
                raw = net.cached("us/nasdaq/etf-screener.json", 7 * 86400, produce, stale_on_error=True)
            except OSError:
                raw = holder.get("b") or produce()
        etfs = parse_etfs(raw)
    except Exception:  # noqa: BLE001 - offline without the file, or Nasdaq down: the stocks still search
        return bool(source.offline)
    by_t = {r["ticker"]: r for r in out}
    for t, name in etfs:
        if t in seen:
            by_t[t]["etf"] = True
            by_t[t]["sector"] = by_t[t].get("sector") or "ETF"
            continue
        seen.add(t)
        out.append({"ticker": t, "name": name, "sector": "ETF", "cik": None, "in_universe": False, "etf": True})
    return True


def search(query, limit=8, source=None):
    q = " ".join(str(query or "").split())
    if len(q) < 1:
        return []
    allrows = rows(source)
    by_t = {r["ticker"]: r for r in allrows}
    scored = {}

    def add(r, score, match):
        t = r["ticker"]
        if t not in scored or scored[t][0] < score:
            scored[t] = (score, match, r)

    tq = normalize_ticker(q) if _TICKER.match(q.replace(" ", "")) else None
    if tq and tq in by_t:
        add(by_t[tq], 100, "ticker")
    nq = _norm(q)
    alias = ALIASES.get(q.lower()) or ALIASES.get(nq)
    if alias and alias in by_t:
        add(by_t[alias], 95, "alias")
    if nq:
        words = nq.split()
        rx_word = re.compile(r"\b%s\b" % r"\b.*\b".join(re.escape(w) for w in words))
        for r in allrows:
            nn = _norm(r["name"])
            if not nn:
                continue
            bonus = 6 if r["in_universe"] else 0
            if nn == nq:
                add(r, 90 + bonus, "name")
            elif nn.startswith(nq):
                add(r, 80 + bonus, "name starts with")
            elif rx_word.search(nn):
                add(r, 70 + bonus, "name")
            elif tq and r["ticker"].startswith(tq) and len(tq) >= 2:
                add(r, 50 + bonus, "ticker starts with")
    out = sorted(scored.values(), key=lambda x: (-x[0], not x[2]["in_universe"], len(x[2]["name"]), x[2]["ticker"]))
    return [dict(r, match=m, score=s) for s, m, r in out[:max(1, int(limit))]]


def resolve(query, source=None):
    res = search(query, limit=8, source=source)
    if not res:
        return {"status": "not_found", "ticker": None, "row": None, "alternatives": [],
                "message": "No US stock matches “%s”. Type the ticker (AAPL) or the company name." % query}
    top = res[0]
    if top["score"] >= 90 or len(res) == 1 or top["score"] - res[1]["score"] >= 10:
        return {"status": "ok", "ticker": top["ticker"], "row": top, "alternatives": res[1:5], "message": None}
    close = [r for r in res if top["score"] - r["score"] < 10]
    return {"status": "ambiguous", "ticker": None, "row": None, "alternatives": close[:8],
            "message": "“%s” matches more than one US stock. Choose one." % query}
