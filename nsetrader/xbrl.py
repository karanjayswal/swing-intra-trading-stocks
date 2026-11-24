"""NSE XBRL reader shared by trader-analyst (facts.py) and the analysis tab (fundamentals.py).

Quarterly results come from the XBRL files listed by two NSE APIs (both through nsetrader.net with
the NSE cookie session):
  https://www.nseindia.com/api/integrated-filing-results?index=equities&symbol=<CODE>&type=Integrated%20Filing-%20Financials
      SEBI's Integrated Filing (Financials), every quarter from March 2025 on: one XBRL per quarter
      and basis (consolidated / standalone)
  https://www.nseindia.com/api/corporates-financial-results?index=equities&symbol=<CODE>&period=Quarterly
      the older financial-results filings (to December 2024), for the year-earlier comparisons
  https://nsearchives.nseindia.in/corporate/xbrl/<file>.xml   the XBRL itself (no cookies)

How a quarter is read (parse_xbrl): each results XBRL holds the quarter in its "OneD" context (three
months, no dimensions). Only that context is read: in the pre-2025 files the year-to-date context
carries the quarter's dates with nine-month values. Net profit is the profit attributable to owners of
the parent when the filing has it (consolidated), else the profit for the period; EPS is diluted EPS.
Banks file a different statement: revenue is total income, operating profit is before provisions.

XbrlDoc reads every fact with its context (instants, durations, dimension members), for what the
quarter reader leaves out: the half-year balance sheet and cash flow in the Q2 / Q4 files, segment
names, a bank's asset-quality ratios, and the shareholding-pattern (SHP) XBRL.

Caching (Fetcher): the filing lists for 6 hours, each XBRL forever, under .cache/http/trader-analyst/
(shared by the skill and the tab, so one warms the other). Offline: Fetcher(offline=DIR) reads
DIR/<name> (or <name>.gz) instead; capture=DIR saves what it fetched.
"""

import concurrent.futures
import datetime as _dt
import gzip
import json
import os
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

from nsetrader import net

__all__ = ["INTEGRATED_URL", "LEGACY_URL", "SOURCE", "CRORE", "LIST_MAX_AGE", "CONCEPTS", "XbrlError", "Fetcher",
           "filings_from_lists", "choose", "xbrl_name", "parse_xbrl", "pick", "quarter_numbers", "pct", "margin",
           "fiscal_label", "share_change", "analyse", "load_quarters", "XbrlDoc", "nse_date", "basis_of"]

INTEGRATED_URL = net.NSE_API + "integrated-filing-results?index=equities&symbol=%s&type=Integrated%%20Filing-%%20Financials"
LEGACY_URL = net.NSE_API + "corporates-financial-results?index=equities&symbol=%s&period=Quarterly"
SOURCE = "NSE integrated filings (XBRL)"
CRORE = 1e7
LIST_MAX_AGE = 6 * 3600

# Each list is in priority order. The last entries are the insurers' statements (life "LI" and general
# "GI" filings: gross premium, profit before / after tax, EPS), which have none of the earlier concepts.
CONCEPTS = {
    "revenue": ["RevenueFromOperations", "GrossPremiumIncome", "GrossPremiumsWritten"],
    "total_income": ["Income"],
    "other_income": ["OtherIncome"],
    "finance_costs": ["FinanceCosts"],
    "depreciation": ["DepreciationDepletionAndAmortisationExpense"],
    "pbt_before_exceptional": ["ProfitBeforeExceptionalItemsAndTax"],
    "exceptional": ["ExceptionalItemsBeforeTax"],
    "pbt": ["ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax", "ProfitLossBeforeTax",
            "ProfitOrLossBeforeTax"],
    "net_income": ["ProfitOrLossAttributableToOwnersOfParent", "ProfitLossForPeriod",
                   "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates", "ProfitLossForThePeriod",
                   "ProfitLossAfterTaxAndExtraordinaryItems", "ProfitLossAfterTax"],
    "eps_diluted": ["DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                    "DilutedEarningsLossPerShareFromContinuingOperations",
                    "DilutedEarningsPerShareAfterExtraordinaryItems", "DilutedEarningsPerShareBeforeExtraordinaryItems",
                    "BasicAndDilutedEPSAfterExtraordinaryItemsNetOfTaxExpenseForThePeriodNotToBeAnnualized"],
    "interest_earned": ["InterestEarned"],
    "interest_expended": ["InterestExpended"],
    "bank_operating_profit": ["OperatingProfitBeforeProvisionAndContingencies"],
    "provisions": ["ProvisionsOtherThanTaxAndContingencies"],
}


class XbrlError(Exception):
    pass


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """NSE through nsetrader.net (disk-cached), or DIR/<name> offline; `capture` saves what it fetched."""

    def __init__(self, offline=None, capture=None, pause=0.2, cache_prefix="trader-analyst/"):
        self.offline, self.capture, self.pause, self._last = offline, capture, pause, 0.0
        self.cache_prefix = cache_prefix
        self._lock = threading.Lock()

    def _space(self):
        if not self.pause:
            return
        with self._lock:
            gap = time.time() - self._last
            wait = self.pause - gap if gap < self.pause else 0.0
            self._last = time.time() + wait
        if wait > 0:
            time.sleep(wait)

    def get(self, url, name, nse_api=False, max_age=LIST_MAX_AGE, timeout=30):
        if self.offline:
            path = os.path.join(self.offline, name)
            for p in (path, path + ".gz"):
                if os.path.isfile(p):
                    with open(p, "rb") as fh:
                        raw = fh.read()
                    return gzip.decompress(raw) if p.endswith(".gz") else raw
            raise XbrlError("offline: no file %s" % path)

        def produce():
            self._space()
            body = net.fetch(url, session=net.nse_session() if nse_api else None, timeout=timeout, retries=1)
            if nse_api and body.lstrip()[:1] == b"<":
                raise net.NetError("NSE answered an HTML page instead of JSON", status=200, url=url)
            return body
        try:
            raw = net.cached(self.cache_prefix + name, max_age, produce)
        except net.RateLimited as exc:
            raise XbrlError("HTTP 429 (rate limited) from %s; try again in a few minutes" % (exc.host or "NSE"))
        except net.NetError as exc:
            raise XbrlError(str(exc))
        if self.capture:
            path = os.path.join(self.capture, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if name.endswith(".xml"):
                path += ".gz"
                raw_out = gzip.compress(raw, mtime=0)
            else:
                raw_out = raw
            with open(path, "wb") as fh:
                fh.write(raw_out)
        return raw

    def json(self, url, name, **kw):
        raw = self.get(url, name, **kw)
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            raise XbrlError("%s is not JSON" % name)


# ---------------------------------------------------------------- the filing lists

def nse_date(s):
    """NSE's date strings ("30-SEP-2026", "08-Oct-2026 22:07:00", "30-09-2026", "2026-09-30") -> datetime."""
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s.title() if "-" in s and s[3:6].isalpha() else s, fmt)
        except ValueError:
            continue
    return None


def basis_of(text):
    t = (text or "").lower()
    if t.startswith("consolidated"):
        return "consolidated"
    if t.startswith("standalone") or t.startswith("non-consolidated") or t.startswith("non consolidated"):
        return "standalone"
    return t or "unknown"


_nse_date, _basis = nse_date, basis_of


def filings_from_lists(integrated, legacy):
    """[{"end","basis","filed","xbrl","url","audited","source","seq"}], one per (quarter end, basis):
    the latest filing wins (a revision replaces the original)."""
    out = {}

    def put(row):
        if not row["end"] or not row["xbrl"]:
            return
        k = (row["end"], row["basis"])
        if k not in out or (row["filed"] or "") > (out[k]["filed"] or ""):
            out[k] = row
    for r in (integrated or {}).get("data", []) if isinstance(integrated, dict) else (integrated or []):
        if "Financials" not in (r.get("type") or "Integrated Filing- Financials"):
            continue
        end = nse_date(r.get("qe_Date"))
        filed = nse_date(r.get("broadcast_Date") or r.get("creation_Date"))
        put({"end": end.date().isoformat() if end else None, "basis": basis_of(r.get("consolidated")),
             "filed": filed.strftime("%Y-%m-%d %H:%M") if filed else None, "xbrl": r.get("xbrl"),
             "url": r.get("ixbrl") or r.get("xbrl"), "pdf": r.get("pdf_attach"), "audited": r.get("audited"),
             "source": "integrated", "seq": r.get("seq_Id"), "revision": r.get("type_Sub")})
    for r in legacy if isinstance(legacy, list) else []:
        if (r.get("period") or "Quarterly") != "Quarterly" or (r.get("cumulative") or "Non-cumulative") != "Non-cumulative":
            continue
        end = nse_date(r.get("toDate"))
        filed = nse_date(r.get("filingDate") or r.get("broadCastDate"))
        put({"end": end.date().isoformat() if end else None, "basis": basis_of(r.get("consolidated")),
             "filed": filed.strftime("%Y-%m-%d %H:%M") if filed else None, "xbrl": r.get("xbrl"),
             "url": r.get("xbrl"), "pdf": None, "audited": r.get("audited"), "source": "legacy",
             "seq": r.get("seqNumber"), "revision": None})
    return sorted(out.values(), key=lambda f: (f["end"], f["basis"]), reverse=True)


def choose(filings, basis=None, wanted=10):
    """The filings to read: one basis for every quarter (the newest quarter's consolidated by default),
    newest first, `wanted` quarters at most."""
    if not filings:
        return None, []
    if basis is None:
        newest = filings[0]["end"]
        bases = {f["basis"] for f in filings if f["end"] == newest}
        basis = "consolidated" if "consolidated" in bases else sorted(bases)[0]
    rows = [f for f in filings if f["basis"] == basis]
    return basis, rows[:wanted]


def xbrl_name(url):
    return "xbrl/" + os.path.basename(urllib.parse.urlsplit(url).path)


# ---------------------------------------------------------------- one XBRL file

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _days(start, end):
    return (_dt.date.fromisoformat(end) - _dt.date.fromisoformat(start)).days


def parse_xbrl(raw):
    """The quarter in one results XBRL: {"start","end","basis","rounding","currency","symbol","name",
    "values": {concept: float}, "text": {concept: str}}. Raises XbrlError if no quarter context."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise XbrlError("the XBRL is not valid XML: %s" % exc)
    contexts = {}
    for c in root:
        if _local(c.tag) != "context":
            continue
        per, dims = {}, False
        for e in c.iter():
            n = _local(e.tag)
            if n in ("startDate", "endDate", "instant"):
                per[n] = (e.text or "").strip()
            elif n in ("explicitMember", "typedMember"):
                dims = True
        contexts[c.get("id")] = (per, dims)
    quarter = None
    order = ["OneD"] + sorted(k for k in contexts if k != "OneD")
    for cid in order:
        per, dims = contexts.get(cid, ({}, True))
        if dims or "startDate" not in per or "endDate" not in per:
            continue
        try:
            if 80 <= _days(per["startDate"], per["endDate"]) <= 100:
                quarter = cid
                break
        except ValueError:
            continue
    if quarter is None:
        raise XbrlError("no three-month period in the XBRL")
    values, text = {}, {}
    for e in root:
        if e.get("contextRef") != quarter:
            continue
        n = _local(e.tag)
        v = (e.text or "").strip()
        if e.get("unitRef"):
            try:
                values.setdefault(n, float(v))
            except ValueError:
                pass
        else:
            text.setdefault(n, v)
    per = contexts[quarter][0]
    return {"start": per["startDate"], "end": per["endDate"],
            "basis": basis_of(text.get("NatureOfReportStandaloneConsolidated")),
            "rounding": text.get("LevelOfRounding"), "currency": text.get("DescriptionOfPresentationCurrency") or "INR",
            "symbol": text.get("Symbol"), "name": text.get("NameOfTheCompany"),
            "audited": text.get("WhetherResultsAreAuditedOrUnaudited"), "values": values, "text": text}


def pick(values, key):
    for concept in CONCEPTS[key]:
        if concept in values:
            return values[concept], concept
    return None, None


def quarter_numbers(q):
    """The numbers trader-analyst reports for one parsed quarter (rupees; EPS in rupees a share)."""
    v = q["values"]
    out, used = {}, {}
    for key in CONCEPTS:
        out[key], used[key] = pick(v, key)
    bank = out["revenue"] is None and out["interest_earned"] is not None
    if bank:
        out["revenue"], used["revenue"] = out["total_income"], used["total_income"]
        out["operating_income"] = out["bank_operating_profit"]
        out["operating_basis"] = "operating profit before provisions"
        if out["interest_earned"] is not None and out["interest_expended"] is not None:
            out["net_interest_income"] = out["interest_earned"] - out["interest_expended"]
    else:
        base = out["pbt_before_exceptional"]
        if base is None and out["pbt"] is not None:
            base = out["pbt"] - (out["exceptional"] or 0.0)
        parts = (base, out["finance_costs"], out["depreciation"])
        if all(p is not None for p in parts):
            out["operating_income"] = base + out["finance_costs"] + out["depreciation"] - (out["other_income"] or 0.0)
        else:
            out["operating_income"] = None
        out["operating_basis"] = "EBITDA (excluding other income)"
    out["bank"] = bank
    out["concepts"] = {k: c for k, c in used.items() if c}
    return out


class XbrlDoc(object):
    """Every fact in one XBRL with its context, for instants, durations and dimension members.

    contexts: {id: {"start", "end", "instant", "members": [member local names], "typed": bool}};
    facts: [(concept, context id, float or None, text)] in file order."""

    def __init__(self, raw):
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise XbrlError("the XBRL is not valid XML: %s" % exc)
        self.contexts, self.facts = {}, []
        for c in root:
            if _local(c.tag) != "context":
                continue
            info = {"start": None, "end": None, "instant": None, "members": [], "typed": False}
            for e in c.iter():
                n = _local(e.tag)
                if n == "startDate":
                    info["start"] = (e.text or "").strip()
                elif n == "endDate":
                    info["end"] = (e.text or "").strip()
                elif n == "instant":
                    info["instant"] = (e.text or "").strip()
                elif n == "explicitMember":
                    info["members"].append(_local((e.text or "").strip().split(":")[-1]))
                elif n == "typedMember":
                    info["typed"] = True
            self.contexts[c.get("id")] = info
        for e in root:
            cid = e.get("contextRef")
            if not cid:
                continue
            text = (e.text or "").strip()
            num = None
            if e.get("unitRef"):
                try:
                    num = float(text)
                except ValueError:
                    num = None
            self.facts.append((_local(e.tag), cid, num, text))

    def _plain(self, cid):
        c = self.contexts.get(cid)
        return c is not None and not c["members"] and not c["typed"]

    def instant(self, concept, date):
        """The undimensioned value of `concept` at the instant `date` (ISO), or None."""
        for n, cid, v, _t in self.facts:
            if n == concept and v is not None and self._plain(cid) and self.contexts[cid]["instant"] == date:
                return v
        return None

    def duration(self, concept, end, months=None):
        """The undimensioned value of `concept` for a period ending `end` (ISO) that lasts `months`
        (3, 6, 9 or 12; None = any), or None."""
        for n, cid, v, _t in self.facts:
            if n != concept or v is None or not self._plain(cid):
                continue
            c = self.contexts[cid]
            if c["end"] != end or not c["start"]:
                continue
            if months is None or round(_days(c["start"], c["end"]) / 30.44) == months:
                return v
        return None

    def durations(self, concept, end):
        """{months: value} for every undimensioned period of `concept` ending `end`."""
        out = {}
        for n, cid, v, _t in self.facts:
            if n != concept or v is None or not self._plain(cid):
                continue
            c = self.contexts[cid]
            if c["end"] == end and c["start"]:
                out.setdefault(int(round(_days(c["start"], c["end"]) / 30.44)), v)
        return out

    def text(self, concept):
        """The first undimensioned text of `concept`, or None."""
        for n, cid, _v, t in self.facts:
            if n == concept and self._plain(cid):
                return t
        return None

    def texts(self, concept):
        """Every text of `concept` in any context (e.g. segment names), unique, in file order."""
        seen = []
        for n, _cid, _v, t in self.facts:
            if n == concept and t and t not in seen:
                seen.append(t)
        return seen

    def members(self, concepts, typed=False):
        """{member: {concept: value}} for contexts with one explicit member (no typed members unless
        `typed`); numeric facts only."""
        want = set(concepts)
        out = {}
        for n, cid, v, _t in self.facts:
            if n not in want or v is None:
                continue
            c = self.contexts.get(cid)
            if not c or len(c["members"]) != 1 or (c["typed"] and not typed):
                continue
            out.setdefault(c["members"][0], {}).setdefault(n, v)
        return out


# ---------------------------------------------------------------- analysis

def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return round(100.0 * (a - b) / abs(b), 1)


def margin(part, whole):
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, 1)


def fiscal_label(end):
    """Indian financial year (April-March): quarter ending 2026-09-30 -> "Q2 FY27"."""
    d = _dt.date.fromisoformat(end)
    q = {6: 1, 9: 2, 12: 3, 3: 4}.get(d.month)
    fy = d.year + (1 if d.month > 3 else 0)
    if q is None:
        return "FY%02d" % (fy % 100)
    return "Q%d FY%02d" % (q, fy % 100)


def _yoy_match(series_, end, days=365, slack=10):
    target = _dt.date.fromisoformat(end) - _dt.timedelta(days=days)
    best = None
    for e in series_:
        gap = abs((_dt.date.fromisoformat(e) - target).days)
        if gap <= slack and (best is None or gap < best[0]):
            best = (gap, e)
    return series_[best[1]] if best else None


def share_change(ni, eps, ni_then, eps_then, tolerance=0.15):
    """The implied share count now / a year earlier (net profit / EPS), when it moved by more than
    `tolerance` (a bonus issue, a split, a buyback or new shares make EPS growth meaningless), else None."""
    if None in (ni, eps, ni_then, eps_then) or ni <= 0 or eps <= 0 or ni_then <= 0 or eps_then <= 0:
        return None
    ratio = (ni / eps) / (ni_then / eps_then)
    if abs(ratio - 1.0) > tolerance:
        return round(ratio, 2)
    return None


def analyse(quarters, rows_wanted=6, name=None, basis=None):
    """quarters: {end: {"numbers": quarter_numbers(...), "filing": {...}, "parsed": parse_xbrl(...)}}."""
    if not quarters:
        raise XbrlError("no quarterly results could be read")
    ends = sorted(quarters, reverse=True)
    nums = {e: quarters[e]["numbers"] for e in ends}
    rows = []
    for end in ends[:rows_wanted]:
        n = nums[end]
        r, ni, eps = n["revenue"], n["net_income"], n["eps_diluted"]
        prior = _yoy_match(nums, end) or {}
        f = quarters[end]["filing"]
        shares = share_change(ni, eps, prior.get("net_income"), prior.get("eps_diluted"))
        rows.append({
            "end": end, "start": quarters[end]["parsed"]["start"], "fiscal": fiscal_label(end), "derived": False,
            "basis": quarters[end]["parsed"]["basis"] or basis,
            "revenue": r, "operating_income": n["operating_income"], "operating_basis": n["operating_basis"],
            "pbt": n["pbt"], "exceptional": n["exceptional"], "other_income": n["other_income"],
            "net_income": ni, "eps_diluted": round(eps, 2) if eps is not None else None,
            "net_interest_income": n.get("net_interest_income"), "bank": n["bank"],
            "gross_profit": None, "gross_margin": None,
            "operating_margin": margin(n["operating_income"], r), "pbt_margin": margin(n["pbt"], r),
            "net_margin": margin(ni, r),
            "revenue_yoy": pct(r, prior.get("revenue")), "net_income_yoy": pct(ni, prior.get("net_income")),
            "eps_yoy": pct(eps, prior.get("eps_diluted")),
            "eps_comparable": shares is None, "share_change": shares,
            "filed": (f.get("filed") or "")[:10] or None, "form": "Integrated Filing- Financials"
            if f.get("source") == "integrated" else "Financial Results", "audited": f.get("audited"),
            "url": f.get("url"), "xbrl": f.get("xbrl"),
        })
    ttm = {}
    for key in ("revenue", "net_income", "eps_diluted"):
        have = [e for e in sorted(nums) if nums[e].get(key) is not None]
        last4 = have[-4:]
        if len(last4) == 4 and last4[-1] == ends[0] and \
                (_dt.date.fromisoformat(last4[-1]) - _dt.date.fromisoformat(last4[0])).days < 300:
            ttm[key] = sum(nums[e][key] for e in last4)
    if "eps_diluted" in ttm:
        last4 = [e for e in sorted(nums) if nums[e].get("eps_diluted") and nums[e].get("net_income")][-4:]
        counts = [nums[e]["net_income"] / nums[e]["eps_diluted"] for e in last4
                  if nums[e]["net_income"] > 0 and nums[e]["eps_diluted"] > 0]
        if len(counts) == 4 and max(counts) / min(counts) > 1.15:
            del ttm["eps_diluted"]
            ttm["eps_note"] = "the share count changed inside the last four quarters, so their EPS do not add up"
        else:
            ttm["eps_diluted"] = round(ttm["eps_diluted"], 2)
    latest = quarters[ends[0]]["parsed"]
    concepts = {}
    for e in ends:
        for k, c in nums[e]["concepts"].items():
            concepts.setdefault(k, [])
            if c not in concepts[k]:
                concepts[k].append(c)
    return {"entity": name or latest.get("name"), "symbol": latest.get("symbol"), "cik": None,
            "basis": basis or latest.get("basis"), "currency": latest.get("currency") or "INR",
            "rows": rows, "ttm": ttm, "concepts": concepts}


# ---------------------------------------------------------------- one company's quarters

def filing_lists(fetcher, code, notes=None):
    """Every results filing NSE lists for one NSE code (filings_from_lists of both APIs)."""
    notes = [] if notes is None else notes
    q = urllib.parse.quote(code, safe="-")
    integrated = fetcher.json(INTEGRATED_URL % q, "if-%s.json" % code, nse_api=True)
    try:
        legacy = fetcher.json(LEGACY_URL % q, "fr-%s.json" % code, nse_api=True)
    except XbrlError as exc:
        legacy = []
        if not (fetcher.offline and "no file" in str(exc)):
            notes.append("older results list: %s" % exc)
    return filings_from_lists(integrated, legacy)


def read_filings(fetcher, filings, notes=None, workers=1, deadline=None):
    """Download and parse each filing's XBRL: {end: {"parsed","filing","numbers","raw"}}. A file that
    cannot be read becomes a note. workers > 1 downloads in parallel threads; `deadline` (epoch s) stops
    waiting for slow files (they become notes too)."""
    notes = [] if notes is None else notes

    def one(f):
        return f, fetcher.get(f["xbrl"], xbrl_name(f["xbrl"]), max_age=None)
    got = []
    if workers <= 1:
        for f in filings:
            try:
                got.append(one(f))
            except XbrlError as exc:
                notes.append("quarter ending %s: %s" % (f["end"], exc))
    else:
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        try:
            futs = {ex.submit(one, f): f for f in filings}
            wait = None if deadline is None else max(0.0, deadline - time.time())
            done, pending = concurrent.futures.wait(futs, timeout=wait)
            for fut in futs:
                f = futs[fut]
                if fut in pending:
                    notes.append("quarter ending %s: the XBRL did not arrive in time" % f["end"])
                    continue
                try:
                    got.append(fut.result())
                except XbrlError as exc:
                    notes.append("quarter ending %s: %s" % (f["end"], exc))
        finally:
            ex.shutdown(wait=False)
    parsed = {}
    for f, raw in got:
        try:
            p = parse_xbrl(raw)
        except XbrlError as exc:
            notes.append("quarter ending %s: %s" % (f["end"], exc))
            continue
        if p["end"] != f["end"]:
            notes.append("quarter ending %s: its XBRL holds %s to %s; skipped" % (f["end"], p["start"], p["end"]))
            continue
        parsed[p["end"]] = {"parsed": p, "filing": f, "numbers": quarter_numbers(p), "raw": raw}
    return parsed


def load_quarters(fetcher, code, basis=None, wanted=10, notes=None, workers=1, deadline=None):
    """The lists, the chosen basis and up to `wanted` parsed quarters for one NSE code:
    {"filings": all listed, "basis", "chosen": the filings read, "quarters": read_filings(...)}.
    Raises XbrlError when NSE lists nothing (or nothing on that basis)."""
    notes = [] if notes is None else notes
    filings = filing_lists(fetcher, code, notes)
    if not filings:
        raise XbrlError("NSE has no quarterly results for %s (is it an NSE-listed company? US companies file "
                        "with the SEC, which this NSE version does not read)" % code)
    basis, chosen = choose(filings, basis, wanted=wanted)
    if not chosen:
        raise XbrlError("NSE has no %s results for %s; try %s" % (
            basis, code, "--standalone" if basis == "consolidated" else "without --standalone"))
    quarters = read_filings(fetcher, chosen, notes, workers=workers, deadline=deadline)
    return {"filings": filings, "basis": basis, "chosen": chosen, "quarters": quarters}
