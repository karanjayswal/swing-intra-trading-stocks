"""Company name -> NSE symbol, for the analysis tab (DESIGN.md §10.2; research: docs/research/stock-data-sources.md §2).

    search("tata motors") -> [{"symbol": "TMCV.NS", "name": "Tata Motors Ltd.", "industry": ..., "match": "alias",
                               "score": 0.97, "isin": ..., "series": "EQ", "note": ...}, {"symbol": "TMPV.NS", ...}]
    resolve("reliance")   -> {"status": "ok" | "ambiguous" | "not_found", "symbol", "row", "results",
                              "alternatives", "message"}          (what analyze() needs)
    closest("relaince")   -> a few look-alike names for a "no match" screen

Offline only, no network: every listed NSE stock from nsetrader/data/equity_list.csv (EQUITY_L: series EQ, BE
and BZ; a refreshed copy in .cache/universe/all.csv from `python3 -m nsetrader universe --name all --refresh`
wins), names and industries from the NIFTY 500 list where it has them, plus a curated alias table (ALIASES).
The research's Moneycontrol autosuggest fallback is NOT used: DESIGN §10.1 forbids new Moneycontrol endpoints
for this tab, and the offline list plus aliases and fuzzy matching find every case in
tests/fixtures/stock/name-search/cases.json.

Normalisation: lower case, "&" read as "and", apostrophes and dots dropped ("Dr. Reddy's" -> "dr reddys"),
every other punctuation a space, filler words dropped (ltd, limited, the). A query ending in ".NS" or "NSE:"
is read as a symbol.

Ranking (score 0-1; the research's order): exact symbol 1.00 (also with "-" / "&" / spaces left out, so
"bajajauto" and "adani ent" find BAJAJ-AUTO and ADANIENT) > alias 0.97 > exact name 0.93 > every query word a
whole word of the name 0.80 (+0.06 when the name starts with the query) > every query word a prefix of a name
word 0.62 (+0.05 likewise) > symbol prefix 0.50 > fuzzy (difflib, only when nothing above matched) 0.30-0.45.
Small tie-breakers: longer names lose a little, EQ series +0.01 (BE / BZ -0.02), NIFTY 50 / 100 / 200 / 500
members +0.015 / +0.012 / +0.008 / +0.004 ("mahindra" -> M&M before M&M Financial and Kotak Mahindra Bank).

An alias with several targets is AMBIGUOUS on purpose ("tata motors": Tata Motors demerged; TMPV keeps the old
listing and ISIN, TMCV is the commercial-vehicle company listed on 12-Nov-2025): resolve() returns
"ambiguous" with both, each with its note, and the page asks which one.
"""

import csv
import difflib
import io
import os
import re
import threading

from nsetrader import symbols

__all__ = ["search", "resolve", "closest", "lookup", "by_isin", "normalize_text", "ALIASES", "MATCH_SCORES", "SearchRow"]

# alias (normalised by normalize_text) -> [NSE codes]; one code = a nickname / old name, several = ambiguous
ALIASES = {
    "ril": ["RELIANCE"], "reliance industries": ["RELIANCE"], "jio": ["JIOFIN"], "jio financial": ["JIOFIN"],
    "zomato": ["ETERNAL"], "hul": ["HINDUNILVR"], "hindustan lever": ["HINDUNILVR"], "unilever": ["HINDUNILVR"],
    "sbi": ["SBIN"], "state bank": ["SBIN"], "lic": ["LICI"], "airtel": ["BHARTIARTL"], "bharti": ["BHARTIARTL"],
    "l and t": ["LT"], "landt": ["LT"], "larsen": ["LT"], "l and t finance": ["LTF"], "infosys": ["INFY"],
    "tata motors": ["TMCV", "TMPV"], "tatamotors": ["TMCV", "TMPV"], "tata motors cv": ["TMCV"],
    "tata motors pv": ["TMPV"], "tata motors passenger": ["TMPV"], "tata motors commercial": ["TMCV"],
    "m and m": ["M&M"], "mandm": ["M&M"], "mahindra and mahindra": ["M&M"], "hdfc": ["HDFCBANK"],
    "maruti": ["MARUTI"], "maruti suzuki": ["MARUTI"], "bajaj auto": ["BAJAJ-AUTO"], "icici": ["ICICIBANK"],
    "icici bank": ["ICICIBANK"], "kotak": ["KOTAKBANK"], "kotak bank": ["KOTAKBANK"], "axis": ["AXISBANK"],
    "hero": ["HEROMOTOCO"], "hero honda": ["HEROMOTOCO"], "eicher": ["EICHERMOT"], "royal enfield": ["EICHERMOT"],
    "dmart": ["DMART"], "d mart": ["DMART"], "paytm": ["PAYTM"], "nykaa": ["NYKAA"], "policybazaar": ["POLICYBZR"],
    "policy bazaar": ["POLICYBZR"], "ultratech": ["ULTRACEMCO"], "sun pharma": ["SUNPHARMA"],
    "dr reddy": ["DRREDDY"], "dr reddys": ["DRREDDY"], "reddy": ["DRREDDY"], "mcdowell": ["UNITDSPR"],
    "united spirits": ["UNITDSPR"], "naukri": ["NAUKRI"], "info edge": ["NAUKRI"], "indigo": ["INDIGO"],
    "interglobe": ["INDIGO"], "vodafone": ["IDEA"], "vodafone idea": ["IDEA"], "vi": ["IDEA"],
    "nestle": ["NESTLEIND"], "ongc": ["ONGC"], "hpcl": ["HINDPETRO"], "bpcl": ["BPCL"], "iocl": ["IOC"],
    "indian oil": ["IOC"], "coal india": ["COALINDIA"], "power grid": ["POWERGRID"], "bob": ["BANKBARODA"],
    "bank of baroda": ["BANKBARODA"], "pnb": ["PNB"], "canara": ["CANBK"], "indusind": ["INDUSINDBK"],
    "yes bank": ["YESBANK"], "tata consumer": ["TATACONSUM"], "tata steel": ["TATASTEEL"],
    "tata power": ["TATAPOWER"], "adani enterprises": ["ADANIENT"], "adani ports": ["ADANIPORTS"],
    "adani green": ["ADANIGREEN"], "adani power": ["ADANIPOWER"], "adani total gas": ["ATGL"],
    "adani energy": ["ADANIENSOL"], "motherson": ["MOTHERSON"], "zydus": ["ZYDUSLIFE"], "divis": ["DIVISLAB"],
    "hal": ["HAL"], "hindustan aeronautics": ["HAL"], "bel": ["BEL"], "bhel": ["BHEL"], "irctc": ["IRCTC"],
    "irfc": ["IRFC"], "rvnl": ["RVNL"], "mazagon": ["MAZDOCK"], "mazagon dock": ["MAZDOCK"], "sail": ["SAIL"],
    "vedanta": ["VEDL"], "hindalco": ["HINDALCO"], "jsw steel": ["JSWSTEEL"], "titan": ["TITAN"],
    "asian paints": ["ASIANPAINT"], "pidilite": ["PIDILITIND"], "fevicol": ["PIDILITIND"], "havells": ["HAVELLS"],
    "hcl": ["HCLTECH"], "hcl tech": ["HCLTECH"], "tech mahindra": ["TECHM"], "wipro": ["WIPRO"],
    "cholamandalam": ["CHOLAFIN"], "chola": ["CHOLAFIN"], "muthoot": ["MUTHOOTFIN"], "shriram": ["SHRIRAMFIN"],
    "bajaj finance": ["BAJFINANCE"], "bajaj finserv": ["BAJAJFINSV"], "hdfc life": ["HDFCLIFE"],
    "sbi life": ["SBILIFE"], "sbi card": ["SBICARD"], "sbi cards": ["SBICARD"], "icici lombard": ["ICICIGI"],
    "hdfc amc": ["HDFCAMC"], "max healthcare": ["MAXHEALTH"], "apollo": ["APOLLOHOSP"],
    "apollo hospitals": ["APOLLOHOSP"], "zee": ["ZEEL"], "britannia": ["BRITANNIA"], "dabur": ["DABUR"],
    "godrej consumer": ["GODREJCP"], "varun beverages": ["VBL"], "jubilant": ["JUBLFOOD"],
    "jubilant food": ["JUBLFOOD"], "dominos": ["JUBLFOOD"], "taj": ["INDHOTEL"], "indian hotels": ["INDHOTEL"],
    "tvs": ["TVSMOTOR"], "tvs motor": ["TVSMOTOR"], "ashok leyland": ["ASHOKLEY"], "bosch": ["BOSCHLTD"],
    "exide": ["EXIDEIND"], "ambuja": ["AMBUJACEM"], "shree cement": ["SHREECEM"], "nmdc": ["NMDC"],
    "hindustan zinc": ["HINDZINC"], "suzlon": ["SUZLON"], "inox wind": ["INOXWIND"], "pfc": ["PFC"],
    "rec": ["RECLTD"], "lic housing": ["LICHSGFIN"], "angel one": ["ANGELONE"], "angel broking": ["ANGELONE"],
    "kpit": ["KPITTECH"], "persistent": ["PERSISTENT"], "coforge": ["COFORGE"], "mphasis": ["MPHASIS"],
    "oracle financial": ["OFSS"], "mrf": ["MRF"], "siemens": ["SIEMENS"], "abb": ["ABB"], "trent": ["TRENT"],
    "zudio": ["TRENT"], "westside": ["TRENT"], "grasim": ["GRASIM"], "cipla": ["CIPLA"], "lupin": ["LUPIN"],
    "aurobindo": ["AUROPHARMA"], "torrent pharma": ["TORNTPHARM"], "biocon": ["BIOCON"], "glenmark": ["GLENMARK"],
    "dlf": ["DLF"], "marico": ["MARICO"], "voltas": ["VOLTAS"], "swiggy": ["SWIGGY"], "lenskart": ["LENSKART"],
    "cdsl": ["CDSL"], "mcx": ["MCX"], "bse": ["BSE"], "ntpc": ["NTPC"], "nhpc": ["NHPC"], "gail": ["GAIL"],
}

# notes shown beside an alias target (why "tata motors" has two answers)
ALIAS_NOTES = {
    "TMPV": "Tata Motors Passenger Vehicles: keeps the old TATAMOTORS listing and ISIN INE155A01022",
    "TMCV": "Tata Motors Ltd (commercial vehicles): the new listing from the demerger, listed 12-Nov-2025",
    "ETERNAL": "formerly Zomato",
    "UNITDSPR": "formerly McDowell's",
}

MATCH_SCORES = {"symbol": 1.0, "alias": 0.97, "exact_name": 0.93, "name": 0.80, "prefix": 0.62,
                "symbol_prefix": 0.50, "fuzzy": 0.30}
FILLER = frozenset(("ltd", "limited", "the", "inc", "plc"))
INDEX_BONUS = (("nifty50", 0.015), ("nifty100", 0.012), ("nifty200", 0.008), ("nifty500", 0.004))
SERIES_BONUS = {"EQ": 0.01, "BE": -0.02, "BZ": -0.02}
FUZZY_CUTOFF = 0.78
WEAK_MATCHES = ("name", "prefix", "fuzzy")   # not an exact symbol, alias or exact name
TIE_GAP = 0.03          # resolve(): a weak best match this close to the next one is ambiguous
ALT_MIN_SCORE = 0.8     # resolve(): "Also matched" lists only real name matches


def normalize_text(text):
    """'Dr. Reddy's Laboratories Ltd.' -> 'dr reddys laboratories'; 'M&M' -> 'm and m'; filler words dropped."""
    s = str(text or "").lower().replace("&", " and ")
    s = re.sub(r"['’`.]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(w for w in s.split() if w not in FILLER)


def _compact(text):
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def _nice_name(name):
    """Shouty EQUITY_L names ("ETERNAL LIMITED") read better in title case; others are kept."""
    if name and name.upper() == name and len(name) > 4:
        return " ".join(w.capitalize() if w.isalpha() else w for w in name.split())
    return name


class SearchRow(object):
    __slots__ = ("symbol", "code", "name", "industry", "isin", "series", "words", "norm", "compact", "bonus")

    def __init__(self, code, name, industry, isin, series, bonus):
        self.code = code
        self.symbol = code + ".NS"
        self.name = name
        self.industry = industry
        self.isin = isin
        self.series = series
        self.norm = normalize_text(name)
        self.words = self.norm.split()
        self.compact = _compact(code)
        self.bonus = bonus

    def out(self, match, score, note=None):
        d = {"symbol": self.symbol, "name": self.name, "industry": self.industry, "match": match,
             "score": round(min(1.0, score), 3), "isin": self.isin, "series": self.series}
        if note:
            d["note"] = note
        return d


_LOCK = threading.Lock()
_INDEX = {"key": None, "rows": None, "by_code": None}


def _list_path():
    try:
        return symbols._path_for("all")
    except Exception:  # noqa: BLE001 - fall back to the bundled copy
        from nsetrader import DATA_DIR
        return os.path.join(DATA_DIR, "equity_list.csv")


def _index():
    """The rows (cached; rebuilt when the list file changes)."""
    path = _list_path()
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        key = (path, None)
    with _LOCK:
        if _INDEX["key"] == key and _INDEX["rows"] is not None:
            return _INDEX["rows"], _INDEX["by_code"]
    names, industries, member = {}, {}, {}
    for uni, bonus in INDEX_BONUS:
        try:
            for r in symbols.universe(uni):
                code = r["symbol"][:-3]
                member.setdefault(code, bonus)
                if r.get("name") and code not in names:
                    names[code] = r["name"]
                if r.get("industry") and code not in industries:
                    industries[code] = r["industry"]
        except (ValueError, OSError):
            continue
    rows, by_code = [], {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
    except OSError:
        text = ""
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        code = (r.get("SYMBOL") or "").upper()
        isin = r.get("ISIN NUMBER") or None
        if not code or code.startswith("DUMMY") or (isin or "").upper().startswith("DUM"):
            continue
        if not symbols.is_valid(code) or code in by_code:
            continue
        series = r.get("SERIES") or None
        name = names.get(code) or _nice_name(r.get("NAME OF COMPANY") or code)
        row = SearchRow(code, name, industries.get(code), isin, series,
                        member.get(code, 0.0) + SERIES_BONUS.get(series, -0.02))
        # the EQUITY_L name is searchable too when the NIFTY list shortens it ("Ltd." vs "Limited" etc.)
        alt = normalize_text(r.get("NAME OF COMPANY") or "")
        if alt and alt != row.norm and len(alt.split()) > len(row.words):
            row.norm = alt
            row.words = alt.split()
        rows.append(row)
        by_code[code] = row
    with _LOCK:
        _INDEX.update(key=key, rows=rows, by_code=by_code)
    return rows, by_code


def _symbol_query(q):
    """'tcs.ns', 'NSE:TCS', 'm%26m.ns' -> 'TCS' / 'M&M'; None when it does not look like a symbol."""
    s = q.strip()
    up = s.upper()
    if up.startswith("NSE:") or up.endswith(".NS") or "%26" in up:
        try:
            return symbols.nse_code(s)
        except ValueError:
            return None
    return None


def _name_score(row, qw):
    """(match, score) for the query words against one company name, or None."""
    nw = row.words
    if not qw or not nw:
        return None
    n = len(nw)
    if nw == qw:
        return "exact_name", MATCH_SCORES["exact_name"]
    if all(w in nw for w in qw):
        m = len(qw)
        starts = nw[:m] == qw
        together = starts or any(nw[k:k + m] == qw for k in range(1, n - m + 1))
        # "m and m" must not match "M and B Engineering" as strongly as a phrase does
        return "name", MATCH_SCORES["name"] + (0.06 if starts else 0.0) - (0.0 if together else 0.05) - 0.002 * n
    # every query word a prefix of a name word, in order
    k = 0
    for w in qw:
        while k < n and not nw[k].startswith(w):
            k += 1
        if k >= n:
            return None
        k += 1
    starts = nw[0].startswith(qw[0])
    return "prefix", MATCH_SCORES["prefix"] + (0.05 if starts else 0.0) - 0.002 * n


def _fuzzy(rows, q, qw, limit):
    """difflib look-alikes for a typo ("relaince", "infosis", "bajaj atuo"): name prefix or symbol."""
    out = []
    qc = _compact(q)
    for row in rows:
        best = 0.0
        head = " ".join(row.words[:max(1, len(qw))])
        for cand in (head, row.norm):
            if not cand:
                continue
            sm = difflib.SequenceMatcher(None, q, cand)
            if sm.real_quick_ratio() >= FUZZY_CUTOFF and sm.quick_ratio() >= FUZZY_CUTOFF:
                best = max(best, sm.ratio())
        if len(qc) >= 3:
            sm = difflib.SequenceMatcher(None, qc, row.compact)
            if sm.real_quick_ratio() >= FUZZY_CUTOFF and sm.quick_ratio() >= FUZZY_CUTOFF:
                best = max(best, sm.ratio())
        if best >= FUZZY_CUTOFF:
            out.append((row, MATCH_SCORES["fuzzy"] + 0.15 * (best - FUZZY_CUTOFF) / (1 - FUZZY_CUTOFF)))
    out.sort(key=lambda x: (-(x[1] + x[0].bonus), x[0].code))
    return out[:limit]


def _search(query, limit):
    rows, by_code = _index()
    q = normalize_text(query)
    found = {}

    def add(row, match, score, note=None, ambiguous=None):
        total = score + row.bonus if match not in ("symbol",) and not ambiguous else score
        cur = found.get(row.code)
        if cur is None or cur[1] < total:
            found[row.code] = (row, total, match, note, ambiguous)

    code = _symbol_query(query)
    if code and code in by_code:
        add(by_code[code], "symbol", MATCH_SCORES["symbol"])
        return found
    raw_compact = _compact(code if code else query)
    if raw_compact:
        for row in rows:
            if row.compact == raw_compact:
                exact = row.code == (code or str(query).strip().upper())
                add(row, "symbol", MATCH_SCORES["symbol"] if exact else 0.99)
    if not q:
        return found
    targets = ALIASES.get(q) or ALIASES.get(q.replace(" ", ""))
    if targets:
        multi = len(targets) > 1
        for k, c in enumerate(targets):
            row = by_code.get(c)
            if row is not None:
                add(row, "alias", MATCH_SCORES["alias"] - 0.001 * k, ALIAS_NOTES.get(c) if (multi or c in ALIAS_NOTES)
                    else None, ambiguous=tuple(targets) if multi else None)
    qw = q.split()
    qc = q.replace(" ", "").upper()
    for row in rows:
        hit = _name_score(row, qw)
        if hit:
            add(row, hit[0], hit[1])
        elif len(qc) >= 2 and row.compact.startswith(qc) and row.compact != qc:
            add(row, "symbol_prefix", MATCH_SCORES["symbol_prefix"] - 0.01 * min(10, len(row.compact) - len(qc)))
    if not found:
        for row, score in _fuzzy(rows, q, qw, limit):
            add(row, "fuzzy", score)
    return found


def _ranked(found, limit):
    items = sorted(found.values(), key=lambda x: (-x[1], x[0].code))
    out = []
    for row, score, match, note, _amb in items[:limit]:
        out.append(row.out("name" if match == "exact_name" else match, score, note))
    return out, items


def search(query, *, limit=8):
    """[{"symbol","name","industry","match","score","isin","series"(,"note")}] best first; [] for no match.
    match: symbol | alias | name | prefix | symbol_prefix | fuzzy."""
    if not isinstance(query, str):
        return []
    limit = max(1, min(50, int(limit)))
    out, _items = _ranked(_search(query, limit), limit)
    return out


def closest(query, n=5):
    """Look-alike names for the "no match" screen (looser than search's fuzzy tier)."""
    rows, _by = _index()
    q = normalize_text(query)
    if not q:
        return []
    pool = {}
    for row in rows:
        pool.setdefault(row.norm, row)
        pool.setdefault(row.code.lower(), row)
    out, seen = [], set()
    for key in difflib.get_close_matches(q, list(pool), n=n * 3, cutoff=0.55):
        row = pool[key]
        if row.code not in seen:
            seen.add(row.code)
            out.append({"symbol": row.symbol, "name": row.name, "industry": row.industry})
        if len(out) >= n:
            break
    return out


def lookup(symbol):
    """The list row of one .NS symbol as a search result dict (match "symbol"), or None when not listed."""
    try:
        code = symbols.nse_code(symbol)
    except ValueError:
        return None
    _rows, by_code = _index()
    row = by_code.get(code)
    return row.out("symbol", 1.0) if row else None


def by_isin(isin):
    """The list row of the NSE equity with this ISIN (match "isin"), or None (holdings imports, docs/design/holdings.md §4)."""
    key = str(isin or "").strip().upper()
    if not re.fullmatch(r"IN[A-Z0-9]{10}", key):
        return None
    rows, _by_code = _index()
    with _LOCK:
        cached = _INDEX.get("by_isin")
        if cached is None or cached[0] is not rows:
            cached = (rows, {r.isin.upper(): r for r in rows if r.isin})
            _INDEX["by_isin"] = cached
    row = cached[1].get(key)
    return row.out("isin", 1.0) if row else None


def resolve(query, *, limit=8):
    """What the analysis needs from a typed name:

      {"status": "ok", "symbol": "RELIANCE.NS", "row": {...}, "results": [...], "alternatives": [{symbol, name}],
       "message": None}
      {"status": "ambiguous", "symbol": None, "alternatives": [{symbol, name, industry, match, score, note}], "message"}
      {"status": "not_found", "symbol": None, "alternatives": closest(query), "message"}

    A ".NS" symbol (or "NSE:CODE") is taken as given, listed or not (a new listing may be missing from the
    bundled list). A multi-target alias ("tata motors") is ambiguous, and so is a best match that is only a
    name / prefix / fuzzy match within TIE_GAP of the next one (a group name such as "bajaj" or "adani", or a
    typo close to several names); anything else takes the best match and lists up to 4 others (score >= 0.8)
    as alternatives."""
    q = " ".join(str(query or "").split())
    code = _symbol_query(q)
    if code:
        sym = code + ".NS"
        row = lookup(sym) or {"symbol": sym, "name": None, "industry": None, "match": "symbol", "score": 1.0,
                              "isin": None, "series": None}
        return {"status": "ok", "symbol": sym, "row": row, "results": [row], "alternatives": [], "message": None,
                "listed": row.get("name") is not None}
    found = _search(q, limit)
    results, items = _ranked(found, limit)
    if not results:
        return {"status": "not_found", "symbol": None, "row": None, "results": [], "alternatives": closest(q),
                "message": "No NSE stock matches “%s”. Try the NSE symbol (for example SBIN) or the full "
                           "company name." % q[:40]}
    top = items[0]
    amb = top[4]
    if amb:
        group = [r for r in results if r["symbol"][:-3] in amb]
        if len(group) > 1:
            names = ", ".join("%s (%s)" % (r["symbol"][:-3], r["name"]) for r in group)
            msg = "“%s” matches %d NSE listings: %s. Choose one." % (q[:40], len(group), names)
            if set(amb) == {"TMPV", "TMCV"}:
                msg = ("“%s” matches two NSE listings: Tata Motors demerged. TMPV (Tata Motors Passenger "
                       "Vehicles) keeps the old listing and ISIN; TMCV (Tata Motors Ltd, the commercial-vehicle "
                       "business) listed on 12-Nov-2025. Choose one." % q[:40])
            return {"status": "ambiguous", "symbol": None, "row": None, "results": results, "alternatives": group,
                    "message": msg}
    best = results[0]
    if best["match"] in WEAK_MATCHES and len(results) > 1 and results[1]["match"] in WEAK_MATCHES \
            and results[1]["score"] >= best["score"] - TIE_GAP:
        # a group name ("bajaj", "tata", "adani", "mahindra") or a typo close to several names: ask
        group = [r for r in results if r["match"] in WEAK_MATCHES and r["score"] >= best["score"] - TIE_GAP][:6]
        return {"status": "ambiguous", "symbol": None, "row": None, "results": results, "alternatives": group,
                "message": "\u201c%s\u201d matches %d NSE stocks about equally well. Choose one." % (q[:40], len(group))}
    alts = [{"symbol": r["symbol"], "name": r["name"]} for r in results[1:]
            if r["match"] in ("symbol", "alias", "name", "prefix") and r["score"] >= ALT_MIN_SCORE][:4]
    return {"status": "ok", "symbol": best["symbol"], "row": best, "results": results, "alternatives": alts,
            "message": None, "listed": True}
