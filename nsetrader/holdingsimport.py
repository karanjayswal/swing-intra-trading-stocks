"""Read a broker's holdings download (XLSX, CSV, pasted rows) into NSE holdings (docs/design/holdings.md §4).

    parse(filename, data=None, text=None, mapping=None) -> preview dict (nothing is stored)

Every broker's file is different (Zerodha Console XLSX with a 20-row preamble, Kite's CSV, Groww's XLSX,
Upstox, Angel One, Dhan ...), so nothing here knows a broker: columns are read by meaning (symbol, ISIN,
name, quantity, average price, buy value, buy date) from ordered synonym lists, the header row is the first
one that names an instrument and a quantity, and the preview always returns the file's headers and the
columns it chose, so the page can let the person pick a column the rules missed (`mapping`).

Privacy: only those seven meanings are read; every other column (client id, name, P&L, ...) is dropped
here and the file itself is never written anywhere.

Standard library only (zipfile + xml.etree for XLSX).
"""

import csv
import datetime as dt
import io
import re
import zipfile
import xml.etree.ElementTree as ET

from nsetrader import search, symbols

__all__ = ["parse", "ImportError_", "MEANINGS", "SYNONYMS", "MAX_FILE_BYTES", "PRIVACY_NOTE"]

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED = 20 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLS = 80
HEADER_SCAN_ROWS = 60
NAME_MIN_SCORE = 0.9
NAME_MIN_GAP = 0.05

MEANINGS = ("symbol", "isin", "name", "qty", "avg_price", "buy_value", "buy_date")
INSTRUMENT = ("symbol", "isin", "name")

# normalized header text (see _norm) -> meaning; each list is ordered, the first match in the file wins
SYNONYMS = {
    "symbol": ["symbol", "trading symbol", "tradingsymbol", "instrument", "scrip", "stock symbol", "nse symbol",
               "nse code", "ticker", "script", "scrip symbol", "symbol name", "scrip code nse"],
    "isin": ["isin", "isin code", "isin no", "isin number"],
    "name": ["stock name", "company name", "security name", "scrip name", "script name", "instrument name",
             "company", "name", "stock", "security", "share name", "name of the security", "name of company"],
    "qty": ["quantity", "qty", "total quantity", "total qty", "net qty", "net quantity", "holding quantity",
            "holdings quantity", "quantity held", "qty held", "current qty", "quantity available",
            "available quantity", "available qty", "free quantity", "shares", "no of shares", "number of shares",
            "balance", "units"],
    "avg_price": ["average price", "avg price", "avg cost", "average cost", "average buy price", "avg buy price",
                  "buy avg", "buy average", "average buy cost", "avg buy cost", "buy price", "cost price",
                  "purchase price", "avg rate", "average rate", "avg trading price", "rate"],
    "buy_value": ["buy value", "invested value", "invested", "investment", "investment value", "total cost",
                  "cost value", "amount invested", "invested amount", "total investment", "purchase value"],
    "buy_date": ["buy date", "purchase date", "trade date", "date of purchase", "acquisition date", "date"],
}
# Zerodha Console: "Quantity Available" leaves out pledged shares, which are still the person's holding
QTY_ADD_ON = {"quantity available": ["quantity pledged margin", "quantity pledged loan"]}
CURRENCY_TOKENS = {"rs", "inr", "in", "rupees"}

PRIVACY_NOTE = ("Only the symbol, ISIN or name, quantity, average price and buying date were read. "
                "The file was not stored.")
TOTAL_RE = re.compile(r"^\s*(grand\s+)?(sub\s*)?totals?\b", re.I)
BSE_CODE_RE = re.compile(r"^\d{6}$")
_XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class ImportError_(ValueError):
    """A file that cannot be read (wrong format, too big, damaged). The message is for the person."""


# ------------------------------------------------------------------ text helpers

def _norm(text):
    """Header text for matching: lower case, '&' as 'and', punctuation and currency words dropped."""
    s = str(text or "").replace("₹", " ").replace("&", " and ").lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    words = [w for w in s.split() if w not in CURRENCY_TOKENS]
    return " ".join(words)


def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v).strip()


def _number(v):
    """1,23,456.70 / ₹ 2,500 / Rs.10 / (123) / 12% -> float; '', '-', 'NA' -> None; bad text -> ValueError."""
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("not a number")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s in ("", "-", "--", "—", "NA", "N/A", "na", "n/a", "nil", "Nil"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    s = re.sub(r"(?i)^(rs\.?|inr|₹)\s*", "", s)
    s = s.replace("₹", "").replace(",", "").replace(" ", "").rstrip("%")
    if not re.fullmatch(r"[-+]?(\d+(\.\d*)?|\.\d+)", s):
        raise ValueError("not a number")
    x = float(s)
    return -x if neg else x


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                       "nov", "dec"), 1)}


def _date(v):
    """ISO, dd-mm-yyyy, dd/mm/yyyy, dd-Mon-yyyy, an Excel serial or a datetime -> date; blank -> None."""
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 20000 <= v <= 80000:
            return dt.date(1899, 12, 30) + dt.timedelta(days=int(v))
        raise ValueError("not a date")
    s = str(v).strip()
    if not s or s in ("-", "--"):
        return None
    s = s.split("T")[0].split(" ")[0]
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", s)
    if m:
        y = int(m.group(3))
        y = y + 2000 if y < 100 else y
        return dt.date(y, int(m.group(2)), int(m.group(1)))      # Indian order: day first
    m = re.fullmatch(r"(\d{1,2})[-/ ]([A-Za-z]{3})[A-Za-z]*[-/ ,]+(\d{2,4})", s)
    if m and m.group(2).lower() in _MONTHS:
        y = int(m.group(3))
        y = y + 2000 if y < 100 else y
        return dt.date(y, _MONTHS[m.group(2).lower()], int(m.group(1)))
    if re.fullmatch(r"\d{5}(\.\d+)?", s):
        return _date(float(s))
    raise ValueError("not a date")


# ------------------------------------------------------------------ readers

def _kind(data):
    head = data[:8]
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "xls"
    if head.startswith(b"%PDF"):
        return "pdf"
    return "text"


def _decode(data):
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _read_text(text):
    """Rows of a CSV / TSV / pasted table, the delimiter sniffed among , ; tab |."""
    lines = [ln for ln in text.splitlines() if ln.strip()][:HEADER_SCAN_ROWS]
    best, best_score = ",", -1
    for d in ("\t", ",", ";", "|"):
        counts = [ln.count(d) for ln in lines]
        if not counts or max(counts) == 0:
            continue
        # the delimiter most rows share, weighted by how many columns it makes
        common = max(set(counts), key=counts.count)
        score = counts.count(common) * (common + 1) if common else 0
        if score > best_score:
            best, best_score = d, score
    rows = []
    for row in csv.reader(io.StringIO(text), delimiter=best):
        rows.append([c.strip() for c in row[:MAX_COLS]])
        if len(rows) > MAX_ROWS + HEADER_SCAN_ROWS:
            raise ImportError_("The file has more than %d rows; export only your holdings." % MAX_ROWS)
    return [("Sheet1", rows)]


def _col_index(ref):
    letters = re.match(r"[A-Z]+", ref or "")
    if not letters:
        return None
    n = 0
    for ch in letters.group(0):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _xml(zf, name, budget):
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    budget[0] -= info.file_size
    if budget[0] < 0 or info.file_size > MAX_XLSX_UNCOMPRESSED:
        raise ImportError_("The spreadsheet is too large once unpacked; export only your holdings.")
    with zf.open(info) as fh:
        raw = fh.read(MAX_XLSX_UNCOMPRESSED + 1)
    if len(raw) > info.file_size or b"<!DOCTYPE" in raw[:2048] or b"<!ENTITY" in raw:
        raise ImportError_("The spreadsheet could not be read safely.")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise ImportError_("The spreadsheet is damaged (%s could not be read)." % name.rsplit("/", 1)[-1])


def _read_xlsx(data):
    """[(sheet name, rows)] of an .xlsx workbook, in the workbook's sheet order."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ImportError_("The file looks like a spreadsheet but is damaged. Export it again or save it as .csv.")
    with zf:
        names = set(zf.namelist())
        if "mimetype" in names:
            raise ImportError_("This is an OpenDocument file (.ods). Save it as .xlsx or .csv and upload that.")
        if "xl/workbook.xml" not in names:
            raise ImportError_("This zip file is not an Excel workbook. Upload the .xlsx or .csv your broker gives.")
        budget = [MAX_XLSX_UNCOMPRESSED]
        shared = []
        sst = _xml(zf, "xl/sharedStrings.xml", budget)
        if sst is not None:
            for si in sst.iter(_XLSX_NS + "si"):
                shared.append("".join(t.text or "" for t in si.iter(_XLSX_NS + "t")))
        wb = _xml(zf, "xl/workbook.xml", budget)
        rels = _xml(zf, "xl/_rels/workbook.xml.rels", budget)
        targets = {}
        if rels is not None:
            for r in rels.iter(_PKG_REL_NS + "Relationship"):
                t = r.get("Target") or ""
                t = t.lstrip("/")
                targets[r.get("Id")] = t if t.startswith("xl/") else "xl/" + t
        sheets = []
        for i, sh in enumerate(wb.iter(_XLSX_NS + "sheet")):
            rid = sh.get(_REL_NS + "id")
            path = targets.get(rid) or "xl/worksheets/sheet%d.xml" % (i + 1)
            sheets.append((sh.get("name") or "Sheet%d" % (i + 1), path))
        out = []
        for name, path in sheets[:10]:
            root = _xml(zf, path, budget)
            if root is None:
                continue
            rows = []
            for row in root.iter(_XLSX_NS + "row"):
                cells = {}
                for c in row.iter(_XLSX_NS + "c"):
                    ci = _col_index(c.get("r"))
                    if ci is None:
                        ci = len(cells)
                    if ci >= MAX_COLS:
                        continue
                    t = c.get("t")
                    v = c.find(_XLSX_NS + "v")
                    if t == "s":
                        try:
                            val = shared[int(v.text)] if v is not None else ""
                        except (ValueError, IndexError):
                            val = ""
                    elif t == "inlineStr":
                        is_ = c.find(_XLSX_NS + "is")
                        val = "".join(x.text or "" for x in is_.iter(_XLSX_NS + "t")) if is_ is not None else ""
                    elif t in ("str", "e"):
                        val = (v.text or "") if (v is not None and t == "str") else ""
                    elif t == "b":
                        val = (v.text == "1") if v is not None else None
                    else:
                        if v is None or v.text is None:
                            val = None
                        else:
                            try:
                                val = float(v.text)
                            except ValueError:
                                val = v.text
                    cells[ci] = val
                if cells:
                    width = max(cells) + 1
                    rows.append([cells.get(k) for k in range(width)])
                else:
                    rows.append([])
                if len(rows) > MAX_ROWS + HEADER_SCAN_ROWS:
                    raise ImportError_("A sheet has more than %d rows; export only your holdings." % MAX_ROWS)
            out.append((name, rows))
        if not out:
            raise ImportError_("The workbook has no sheets that could be read.")
        return out


# ------------------------------------------------------------------ the header row and the columns

def _match_header(row):
    """{meaning: [column index, ...]} for one candidate header row (by the synonym order), and the headers."""
    norm = [_norm(c) if isinstance(c, str) else "" for c in row]
    cols = {}
    used = set()
    for meaning in MEANINGS:
        for syn in SYNONYMS[meaning]:
            hits = [i for i, n in enumerate(norm) if n == syn and i not in used]
            if hits:
                idx = [hits[0]]
                for extra in QTY_ADD_ON.get(syn, []) if meaning == "qty" else []:
                    idx += [i for i, n in enumerate(norm) if n == extra and i not in used][:1]
                cols[meaning] = idx
                used.update(idx)
                break
    return cols


def _find_table(sheets, mapping):
    """(sheet name, rows, header row index, {meaning: [col idx]}) or None."""
    for name, rows in sheets:
        for ri, row in enumerate(rows[:HEADER_SCAN_ROWS]):
            if sum(1 for c in row if isinstance(c, str) and c.strip()) < 2:
                continue
            if mapping:
                cols = _apply_mapping(row, mapping)
                if cols is None:
                    continue
            else:
                cols = _match_header(row)
            if "qty" in cols and any(k in cols for k in INSTRUMENT):
                return name, rows, ri, cols
    return None


def _apply_mapping(row, mapping):
    """The automatic match on this row with the person's choices on top; None when a chosen header is not here."""
    norm = [_norm(c) if isinstance(c, str) else "" for c in row]
    cols = _match_header(row)
    for meaning, header in mapping.items():
        if header in (None, "", []):
            cols.pop(meaning, None)
            continue
        wanted = header if isinstance(header, list) else [header]
        idx = []
        for hname in wanted:
            n = _norm(hname)
            hit = [i for i, x in enumerate(norm) if x == n]
            if not hit:
                return None
            idx.append(hit[0])
        cols[meaning] = idx
    # a column the person gave to one meaning leaves every other meaning
    for meaning in mapping:
        if meaning in cols:
            for other in list(cols):
                if other != meaning and other not in mapping:
                    rest = [i for i in cols[other] if i not in cols[meaning]]
                    if rest:
                        cols[other] = rest
                    else:
                        cols.pop(other)
    return cols


def _best_headers(sheets):
    """The most header-like row of the first sheets, for the column pickers when nothing matched."""
    best, best_n = [], 0
    for _name, rows in sheets[:3]:
        for row in rows[:HEADER_SCAN_ROWS]:
            texts = [c.strip() for c in row if isinstance(c, str) and c.strip()]
            numbers = sum(1 for c in row if isinstance(c, (int, float)) and not isinstance(c, bool))
            n = len(texts) - numbers
            if n > best_n:
                best, best_n = texts, n
    return best


def _check_mapping(mapping):
    if mapping is None:
        return None
    if not isinstance(mapping, dict):
        raise ImportError_("mapping must be an object like {\"qty\": \"Qty Held\"}.")
    out = {}
    for k, v in mapping.items():
        if k not in MEANINGS:
            raise ImportError_("mapping: unknown meaning %r (use %s)." % (str(k)[:30], ", ".join(MEANINGS)))
        if v is None or v == "":
            out[k] = None
        elif isinstance(v, str) and len(v) <= 120:
            out[k] = v
        elif isinstance(v, list) and k == "qty" and 0 < len(v) <= 4 and all(isinstance(x, str) and len(x) <= 120 for x in v):
            out[k] = list(v)
        else:
            raise ImportError_("mapping: %s must be the name of one column of the file." % k)
    return out


# ------------------------------------------------------------------ symbols

def _clean_code(raw):
    s = str(raw or "").strip().upper()
    s = re.sub(r"^(NSE|BSE)\s*[:\-]\s*", "", s)
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"(\.NS|\.BO|-EQ|-BE|-BZ|-BL|-SM|-ST)$", "", s)
    return s


class _Resolver:
    def __init__(self):
        self.memo = {}

    def __call__(self, raw_symbol, raw_isin, raw_name):
        key = (raw_symbol, raw_isin, raw_name)
        if key not in self.memo:
            self.memo[key] = self._resolve(raw_symbol, raw_isin, raw_name)
        return self.memo[key]

    @staticmethod
    def _row(r, status="ok", reason=None, candidates=None):
        return {"status": status, "symbol": r["symbol"] if r else None, "name": r.get("name") if r else None,
                "reason": reason, "candidates": candidates or []}

    def _resolve(self, raw_symbol, raw_isin, raw_name):
        code = _clean_code(raw_symbol) if raw_symbol else ""
        isin = str(raw_isin or "").strip().upper()
        if code and BSE_CODE_RE.match(code) and not isin and not raw_name:
            return self._row(None, "skipped", "%s is a BSE scrip code; use the NSE symbol or the ISIN." % code)
        if code and not BSE_CODE_RE.match(code):
            try:
                sym = symbols.normalize(code)
            except ValueError:
                sym = None
            if sym:
                row = search.lookup(sym)
                if row:
                    return self._row(row)
        if isin:
            if isin.startswith("INF"):
                return self._row(None, "skipped", "%s is a mutual fund or ETF unit (ISIN INF...); only NSE "
                                                  "equity shares are covered." % (code or isin))
            row = search.by_isin(isin)
            if row:
                return self._row(row)
        for text in (raw_name, raw_symbol):
            text = " ".join(str(text or "").split())
            if len(text) < 2 or BSE_CODE_RE.match(text):
                continue
            res = search.resolve(text, limit=6)
            cands = [{"symbol": r["symbol"], "name": r.get("name")} for r in (res.get("results") or [])[:5]]
            if res.get("status") == "ok" and res.get("row") and res["row"].get("name"):
                top = res["row"].get("score") or 0
                second = max([a.get("score") or 0 for a in (res.get("results") or [])[1:2]] or [0])
                if top >= NAME_MIN_SCORE and top - second >= NAME_MIN_GAP:
                    return self._row(res["row"])
                return self._row(res["row"], "review", "Matched “%s” by name; check it is the right company."
                                 % text[:60], cands)
            if res.get("status") == "ambiguous" and res.get("alternatives"):
                alts = [{"symbol": a["symbol"], "name": a.get("name")} for a in res["alternatives"][:5]]
                return self._row(None, "review", "“%s” matches more than one NSE company; pick one." % text[:60], alts)
        if code and not BSE_CODE_RE.match(code):
            try:
                sym = symbols.normalize(code)
            except ValueError:
                sym = None
            if sym and symbols.is_valid(sym):
                # an ETF, an SME or a new listing: not in the bundled list, but its prices may still load
                return {"status": "review", "symbol": sym, "name": None, "candidates": [],
                        "reason": "%s is not in the bundled NSE equity list (an ETF, an SME stock or a new "
                                  "listing?); keep it only if it trades on NSE." % sym}
        what = raw_name or raw_symbol or raw_isin
        return self._row(None, "skipped", "“%s” is not an NSE equity in the bundled list." % str(what)[:60])


# ------------------------------------------------------------------ rows

def _get(row, idx):
    return row[idx] if idx < len(row) else None


def _first(row, cols, meaning):
    for i in cols.get(meaning, [])[:1]:
        v = _get(row, i)
        if v is not None and _cell_text(v) != "":
            return v
    return None


def _qty(row, cols):
    total, seen = 0.0, False
    for i in cols.get("qty", []):
        x = _number(_get(row, i))
        if x is not None:
            total += x
            seen = True
    return total if seen else None


def _is_total(row, cols):
    for meaning in INSTRUMENT:
        v = _first(row, cols, meaning)
        if isinstance(v, str) and TOTAL_RE.match(v):
            return True
    first = next((c for c in row if c not in (None, "")), None)
    return isinstance(first, str) and bool(TOTAL_RE.match(first))


def _header_names(header_row, cols):
    out = {}
    for meaning in MEANINGS:
        idx = cols.get(meaning)
        if not idx:
            out[meaning] = None
        elif meaning == "qty" and len(idx) > 1:
            out[meaning] = [_cell_text(header_row[i]) for i in idx]
        else:
            out[meaning] = _cell_text(header_row[idx[0]])
    return out


def parse(filename, data=None, text=None, mapping=None, *, today=None):
    """The §4 preview of one file (`data` bytes) or pasted rows (`text`). Never raises for a bad file: the
    answer is {"ok": False, "error": ..., "headers": [...]}. Raises ImportError_ only for a bad `mapping`."""
    from nsetrader import holdingsstore
    mapping = _check_mapping(mapping)
    today = today or dt.date.today()
    fname = str(filename or "").strip()[:200]
    try:
        if text is not None:
            if len(text.encode("utf-8")) > MAX_FILE_BYTES:
                raise ImportError_("The pasted text is larger than 2 MB; paste only your holdings.")
            fmt, sheets = "pasted", _read_text(text)
        else:
            if data is None or not len(data):
                raise ImportError_("The file is empty.")
            if len(data) > MAX_FILE_BYTES:
                raise ImportError_("The file is larger than 2 MB; export only your holdings.")
            kind = _kind(data)
            if kind == "xls":
                raise ImportError_("This is an old Excel file (.xls). Open it and save it as .xlsx or .csv, "
                                   "then upload that.")
            if kind == "pdf":
                raise ImportError_("PDF statements (for example a CDSL / NSDL CAS) are not read yet. Download "
                                   "the holdings as .xlsx or .csv from your broker instead.")
            if kind == "zip":
                fmt, sheets = "xlsx", _read_xlsx(data)
            else:
                ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else "csv"
                fmt = ext if ext in ("csv", "tsv", "txt") else "csv"
                sheets = _read_text(_decode(data))
    except ImportError_ as exc:
        return {"ok": False, "error": str(exc), "headers": [], "format": None, "privacy": PRIVACY_NOTE}

    found = _find_table(sheets, mapping)
    if found is None:
        headers = _best_headers(sheets)
        if mapping:
            err = ("The chosen columns were not found together in one header row of the file. "
                   "Pick them again from the list.")
        else:
            err = ("No holdings table was found: no row names both a stock (symbol, ISIN or name) and a "
                   "quantity. Pick the columns below, or export the holdings again from your broker.")
        return {"ok": False, "error": err, "headers": headers, "format": fmt, "privacy": PRIVACY_NOTE,
                "columns": {m: None for m in MEANINGS}}
    sheet, rows, hi, cols = found
    header_row = rows[hi]
    headers = [_cell_text(c) for c in header_row if _cell_text(c)]
    resolver = _Resolver()
    out_rows, warnings = [], []
    counts = {"rows": 0, "ok": 0, "review": 0, "skipped": 0, "skipped_blank": 0, "merged": 0}
    for ri in range(hi + 1, len(rows)):
        row = rows[ri]
        if not any(_cell_text(c) for c in row):
            continue
        raw = {m: _first(row, cols, m) for m in INSTRUMENT}
        if not any(raw.values()) or _is_total(row, cols):
            counts["skipped_blank"] += 1
            continue
        if len(out_rows) >= MAX_ROWS:
            warnings.append("Only the first %d rows were read." % MAX_ROWS)
            break
        src = {m: _cell_text(raw[m]) or None for m in INSTRUMENT}
        item = {"line": ri + 1, "status": "ok", "symbol": None, "name": None, "qty": None, "avg_price": None,
                "buy_date": None, "reason": None, "candidates": [], "source": src}
        problems = []
        try:
            q = _qty(row, cols)
        except ValueError:
            q, problems = None, ["the quantity is not a number"]
        if q is not None and q <= 0 and not problems:
            counts["skipped_blank"] += 1      # a sold-out row (quantity 0)
            continue
        if q is not None:
            if abs(q - round(q)) > 1e-6:
                problems.append("the quantity %s is not a whole number of shares" % _cell_text(q))
            else:
                item["qty"] = int(round(q))
        elif not problems:
            problems.append("no quantity")
        try:
            avg = _number(_first(row, cols, "avg_price"))
        except ValueError:
            avg, problems = None, problems + ["the average price is not a number"]
        if (avg is None or avg <= 0) and item["qty"]:
            try:
                value = _number(_first(row, cols, "buy_value"))
            except ValueError:
                value = None
            if value and value > 0:
                avg = value / item["qty"]
        if avg is not None and avg > 0:
            item["avg_price"] = round(avg, 2)
        elif not any("average price" in p for p in problems):
            problems.append("no average buying price: type it in")
        try:
            d = _date(_first(row, cols, "buy_date"))
            if d and (d > today or d.year < 1990):
                d = None
            item["buy_date"] = d.isoformat() if d else None
        except (ValueError, OverflowError):
            item["buy_date"] = None
        res = resolver(src["symbol"], src["isin"], src["name"])
        item.update(symbol=res["symbol"], name=res["name"], candidates=res["candidates"])
        if res["status"] == "skipped":
            item.update(status="skipped", reason=res["reason"])
        elif problems:
            item.update(status="review", reason=(problems[0][0].upper() + problems[0][1:] + "."))
        elif res["status"] == "review":
            item.update(status="review", reason=res["reason"])
        counts["rows"] += 1
        counts[item["status"]] += 1
        out_rows.append(item)
    ok_rows = [{"symbol": r["symbol"], "qty": r["qty"], "avg_price": r["avg_price"], "buy_date": r["buy_date"]}
               for r in out_rows if r["status"] == "ok"]
    merged, n_merged = holdingsstore.merge(ok_rows)
    counts["merged"] = n_merged
    if n_merged:
        warnings.append("%d row%s of a stock already listed %s merged into one holding (quantity summed, "
                        "average price weighted)." % (n_merged, "" if n_merged == 1 else "s",
                                                      "was" if n_merged == 1 else "were"))
    if len(merged) > holdingsstore.MAX_HOLDINGS:
        warnings.append("A portfolio holds at most %d stocks; only the first %d would be saved."
                        % (holdingsstore.MAX_HOLDINGS, holdingsstore.MAX_HOLDINGS))
    if not cols.get("avg_price") and not cols.get("buy_value"):
        warnings.append("No average price column was found; pick it below or type each price in.")
    if not out_rows:
        warnings.append("The table has a header but no holdings under it.")
    return {"ok": True, "format": fmt, "sheet": sheet if fmt == "xlsx" else None, "header_row": hi + 1,
            "headers": headers, "columns": _header_names(header_row, cols), "rows": out_rows,
            "holdings": merged[:holdingsstore.MAX_HOLDINGS], "counts": counts, "warnings": warnings,
            "privacy": PRIVACY_NOTE}
