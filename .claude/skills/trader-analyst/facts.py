#!/usr/bin/env python3
"""Earnings reader for trader-analyst (NSE India). Standard library + nsetrader.

Pulls an NSE-listed company's reported quarterly results from the XBRL files it
files with NSE and lays out what changed, quarter by quarter: revenue from
operations, EBITDA (or a bank's operating profit before provisions), profit
before tax, net profit, diluted EPS, margins, and growth against the same
quarter a year earlier, with the trailing twelve months. It also finds the
results announcement (the "Outcome of Board Meeting" letter and the press
release) and the next board meeting on results from NSE's event calendar.

    python3 facts.py TCS.NS
    python3 facts.py TCS.NS "M&M.NS" --quarters 8
    python3 facts.py HDFCBANK.NS --json
    python3 facts.py TCS.NS INFY.NS BAJAJ-AUTO.NS --metrics trader/metrics.json
    python3 facts.py RELIANCE.NS --standalone

Sources (NSE; no key, no User-Agent needed; all HTTPS through nsetrader.net
with the proxy CA bundle, the API calls with nsetrader's NSE cookie session):
  https://www.nseindia.com/api/integrated-filing-results?index=equities&symbol=<CODE>&type=Integrated%20Filing-%20Financials
      SEBI's Integrated Filing (Financials), every quarter from March 2025 on:
      one XBRL per quarter and basis (consolidated / standalone)
  https://www.nseindia.com/api/corporates-financial-results?index=equities&symbol=<CODE>&period=Quarterly
      the older financial-results filings (to December 2024), for the
      year-earlier comparisons
  https://nsearchives.nseindia.in/corporate/xbrl/<file>.xml   the XBRL itself
  https://www.nseindia.com/api/corporate-announcements?...      the results letter and press release
  nsetrader.data.corporate_events()                            the next board meeting (event calendar)

How the quarters are built:
  - Each XBRL holds the quarter in its "OneD" context (three months, no
    dimensions). Only that context is read: in the pre-2025 files the
    year-to-date context carries the quarter's dates with nine-month values.
    A March filing's quarter is January to March, filed with the year, so
    nothing is derived.
  - Consolidated figures by default (the group, as Indian media report them);
    --standalone for the listed company alone. One basis for every quarter.
  - Net profit is the profit attributable to owners of the parent when the
    filing has it (consolidated), else the profit for the period. EPS is
    diluted EPS from continuing and discontinued operations. Values are in
    rupees in the files and are shown in crore (1 crore = 1,00,00,000).
  - Indian results do not report gross profit, so there is no gross margin.
    EBITDA = profit before exceptional items and tax + finance costs +
    depreciation - other income. Banks file a different statement: revenue is
    total income (interest earned + other income), operating profit is
    before provisions and contingencies.

--metrics FILE merges one row per symbol into a JSON file (for notes or a
sheet): TTM revenue, net profit and EPS in rupees, margins, growth.
Offline: --offline DIR reads if-<CODE>.json, fr-<CODE>.json,
xbrl/<file>.xml[.gz], ann-<CODE>.json and events-<CODE>.json from DIR.

Numbers only: this tool never says whether a stock is a buy.
"""

import argparse
import datetime as _dt
import gzip
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import data, market, net, symbols  # noqa: E402

INTEGRATED_URL = net.NSE_API + "integrated-filing-results?index=equities&symbol=%s&type=Integrated%%20Filing-%%20Financials"
LEGACY_URL = net.NSE_API + "corporates-financial-results?index=equities&symbol=%s&period=Quarterly"
ANN_URL = net.NSE_API + "corporate-announcements?index=equities&symbol=%s&from_date=%s&to_date=%s"
SOURCE = "NSE integrated filings (XBRL)"
CRORE = 1e7
LIST_MAX_AGE = 6 * 3600

CONCEPTS = {
    "revenue": ["RevenueFromOperations"],
    "total_income": ["Income"],
    "other_income": ["OtherIncome"],
    "finance_costs": ["FinanceCosts"],
    "depreciation": ["DepreciationDepletionAndAmortisationExpense"],
    "pbt_before_exceptional": ["ProfitBeforeExceptionalItemsAndTax"],
    "exceptional": ["ExceptionalItemsBeforeTax"],
    "pbt": ["ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax"],
    "net_income": ["ProfitOrLossAttributableToOwnersOfParent", "ProfitLossForPeriod",
                   "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates", "ProfitLossForThePeriod"],
    "eps_diluted": ["DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                    "DilutedEarningsLossPerShareFromContinuingOperations",
                    "DilutedEarningsPerShareAfterExtraordinaryItems", "DilutedEarningsPerShareBeforeExtraordinaryItems"],
    "interest_earned": ["InterestEarned"],
    "interest_expended": ["InterestExpended"],
    "bank_operating_profit": ["OperatingProfitBeforeProvisionAndContingencies"],
    "provisions": ["ProvisionsOtherThanTaxAndContingencies"],
}
RESULT_FORMS = ("Outcome of Board Meeting", "Financial Result Updates", "Press Release", "Investor Presentation")


class FactsError(Exception):
    pass


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """NSE through nsetrader.net (disk-cached), or DIR/<name> offline; --capture saves what it fetched."""

    def __init__(self, offline=None, capture=None, pause=0.2):
        self.offline, self.capture, self.pause, self._last = offline, capture, pause, 0.0

    def get(self, url, name, nse_api=False, max_age=LIST_MAX_AGE):
        if self.offline:
            path = os.path.join(self.offline, name)
            for p in (path, path + ".gz"):
                if os.path.isfile(p):
                    with open(p, "rb") as fh:
                        raw = fh.read()
                    return gzip.decompress(raw) if p.endswith(".gz") else raw
            raise FactsError("offline: no file %s" % path)

        def produce():
            gap = time.time() - self._last
            if gap < self.pause:
                time.sleep(self.pause - gap)
            self._last = time.time()
            body = net.fetch(url, session=net.nse_session() if nse_api else None, timeout=30, retries=1)
            if nse_api and body.lstrip()[:1] == b"<":
                raise net.NetError("NSE answered an HTML page instead of JSON", status=200, url=url)
            return body
        try:
            raw = net.cached("trader-analyst/" + name, max_age, produce)
        except net.RateLimited as exc:
            raise FactsError("HTTP 429 (rate limited) from %s; try again in a few minutes" % (exc.host or "NSE"))
        except net.NetError as exc:
            raise FactsError(str(exc))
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
            raise FactsError("%s is not JSON" % name)


# ---------------------------------------------------------------- the filing lists

def _nse_date(s):
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s.title() if "-" in s and s[3:6].isalpha() else s, fmt)
        except ValueError:
            continue
    return None


def _basis(text):
    t = (text or "").lower()
    if t.startswith("consolidated"):
        return "consolidated"
    if t.startswith("standalone") or t.startswith("non-consolidated") or t.startswith("non consolidated"):
        return "standalone"
    return t or "unknown"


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
        end = _nse_date(r.get("qe_Date"))
        filed = _nse_date(r.get("broadcast_Date") or r.get("creation_Date"))
        put({"end": end.date().isoformat() if end else None, "basis": _basis(r.get("consolidated")),
             "filed": filed.strftime("%Y-%m-%d %H:%M") if filed else None, "xbrl": r.get("xbrl"),
             "url": r.get("ixbrl") or r.get("xbrl"), "pdf": r.get("pdf_attach"), "audited": r.get("audited"),
             "source": "integrated", "seq": r.get("seq_Id"), "revision": r.get("type_Sub")})
    for r in legacy if isinstance(legacy, list) else []:
        if (r.get("period") or "Quarterly") != "Quarterly" or (r.get("cumulative") or "Non-cumulative") != "Non-cumulative":
            continue
        end = _nse_date(r.get("toDate"))
        filed = _nse_date(r.get("filingDate") or r.get("broadCastDate"))
        put({"end": end.date().isoformat() if end else None, "basis": _basis(r.get("consolidated")),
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
    "values": {concept: float}, "text": {concept: str}}. Raises FactsError if no quarter context."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FactsError("the XBRL is not valid XML: %s" % exc)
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
        raise FactsError("no three-month period in the XBRL")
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
            "basis": _basis(text.get("NatureOfReportStandaloneConsolidated")),
            "rounding": text.get("LevelOfRounding"), "currency": text.get("DescriptionOfPresentationCurrency") or "INR",
            "symbol": text.get("Symbol"), "name": text.get("NameOfTheCompany"),
            "audited": text.get("WhetherResultsAreAuditedOrUnaudited"), "values": values, "text": text}


def pick(values, key):
    for concept in CONCEPTS[key]:
        if concept in values:
            return values[concept], concept
    return None, None


def quarter_numbers(q):
    """The numbers this skill reports for one parsed quarter (rupees; EPS in rupees a share)."""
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
        raise FactsError("no quarterly results could be read")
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


def crore(v, dp=0):
    if v is None:
        return "n/a"
    return "₹%s crore" % market.format_indian(v / CRORE, dp)


def changes(result):
    """Plain sentences: what changed in the latest quarter."""
    rows = result["rows"]
    if not rows:
        return []
    cur = rows[0]
    prev = rows[1] if len(rows) > 1 else None
    out = []
    word = "total income" if cur.get("bank") else "revenue"
    line = "Quarter ending %s (%s, %s): %s %s" % (cur["end"], cur["fiscal"], cur["basis"], word, crore(cur["revenue"]))
    if cur["revenue_yoy"] is not None:
        line += " (%+.1f%% vs a year earlier)" % cur["revenue_yoy"]
    line += ", net profit %s" % crore(cur["net_income"])
    if cur["net_income_yoy"] is not None:
        line += " (%+.1f%%)" % cur["net_income_yoy"]
    if cur["eps_diluted"] is not None:
        line += ", diluted EPS ₹%.2f" % cur["eps_diluted"]
        if cur["eps_yoy"] is not None:
            line += " (%+.1f%%)" % cur["eps_yoy"]
    out.append(line + ".")
    names = (("operating_margin", "Operating profit before provisions" if cur.get("bank") else "EBITDA margin"),
             ("pbt_margin", "Profit before tax margin"), ("net_margin", "Net margin"))
    for key, name in names:
        if cur[key] is None:
            continue
        s = "%s %.1f%%" % (name, cur[key])
        if cur.get("bank") and key == "operating_margin":
            s = "%s %.1f%% of total income" % (name, cur[key])
        if prev and prev[key] is not None:
            s += " (%+.1f points vs the quarter before)" % (cur[key] - prev[key])
        out.append(s + ".")
    if cur.get("share_change"):
        out.append("Diluted EPS is not comparable with a year earlier: the share count is about %.2fx what it was "
                   "(a bonus issue, a split or new shares). Compare net profit instead." % cur["share_change"])
    if cur.get("net_income") is not None and cur.get("pbt") is not None and cur["pbt"] > 0 \
            and cur["net_income"] > cur["pbt"]:
        out.append("Net profit is above profit before tax: a tax credit, an associate's or joint venture's profit, "
                   "or discontinued operations are inside it. Read the notes before reading it as growth.")
    if cur.get("exceptional"):
        out.append("Exceptional items of %s are inside profit before tax this quarter: read the notes before "
                   "reading the profit as growth." % crore(cur["exceptional"]))
    if cur.get("other_income") and cur.get("pbt") and cur["pbt"] > 0 and not cur.get("bank") \
            and cur["other_income"] / cur["pbt"] >= 0.25:
        out.append("Other income (treasury, interest, dividends) is %.0f%% of profit before tax: part of the profit "
                   "is not from operations." % (100.0 * cur["other_income"] / cur["pbt"]))
    if prev and cur["revenue"] is not None and prev["revenue"]:
        out.append("%s %+.1f%% vs the quarter before (many businesses are seasonal: compare with a year "
                   "earlier first)." % (word[:1].upper() + word[1:], pct(cur["revenue"], prev["revenue"])))
    return out


def due_note(result, today):
    """SEBI LODR Reg. 33: quarterly results within 45 days of the quarter end, 60 for the March quarter."""
    if not result["rows"]:
        return None
    last = _dt.date.fromisoformat(result["rows"][0]["end"])
    y, m = last.year, last.month + 3
    if m > 12:
        y, m = y + 1, m - 12
    nxt = (_dt.date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1) - _dt.timedelta(days=1))
    due = nxt + _dt.timedelta(days=60 if nxt.month == 3 else 45)
    if today > due:
        return ("results for the quarter ending %s were due by %s (SEBI LODR: 45 days after the quarter, 60 for "
                "March) and none are on NSE yet: check the company's announcements" % (nxt, due))
    return None


def stale_note(result, filings_seen):
    """A note when NSE lists a newer quarter than the one that could be read."""
    if not result["rows"] or not filings_seen:
        return None
    newest = max(f["end"] for f in filings_seen)
    if newest > result["rows"][0]["end"]:
        f = next(f for f in filings_seen if f["end"] == newest)
        return ("NSE lists results for the quarter ending %s (filed %s), but its XBRL could not be read. Read it "
                "directly: %s" % (newest, f["filed"], f["url"]))
    return None


# ---------------------------------------------------------------- filings and events

def results_announcement(fetcher, code, filed):
    """The results letter ("Outcome of Board Meeting") and press release around the filing date."""
    if not filed:
        return None
    d = _dt.date.fromisoformat(filed[:10])
    url = ANN_URL % (urllib.parse.quote(code, safe="-"), (d - _dt.timedelta(days=1)).strftime("%d-%m-%Y"),
                     (d + _dt.timedelta(days=1)).strftime("%d-%m-%Y"))
    rows = fetcher.json(url, "ann-%s.json" % code, nse_api=True, max_age=None)
    if not isinstance(rows, list):
        return None
    hits = [r for r in rows if (r.get("desc") or "") in RESULT_FORMS]
    if not hits:
        return None

    def first(desc, rx=None):
        for r in sorted(hits, key=lambda r: r.get("sort_date") or "", reverse=False):
            if r.get("desc") == desc and (rx is None or re.search(rx, r.get("attchmntText") or "", re.I)):
                return r
        return None
    letter = first("Outcome of Board Meeting", r"financial results") or first("Outcome of Board Meeting") or \
        first("Financial Result Updates")
    press = first("Press Release")
    base = letter or press
    when = _nse_date(base.get("an_dt"))
    return {"form": base.get("desc"), "filed": when.strftime("%Y-%m-%d %H:%M") if when else None,
            "accession": base.get("seq_id"), "url": base.get("attchmntFile"),
            "exhibit": (press or {}).get("attchmntFile"), "index": base.get("attchmntFile"),
            "text": base.get("attchmntText")}


def next_results_meeting(fetcher, sym, code):
    """The next board meeting whose purpose mentions results, from NSE's event calendar."""
    if fetcher.offline:
        try:
            events = fetcher.json("", "events-%s.json" % code)
        except FactsError:
            return None
    else:
        events = data.corporate_events(sym)
        if fetcher.capture:
            with open(os.path.join(fetcher.capture, "events-%s.json" % code), "w", encoding="utf-8") as fh:
                json.dump(events, fh, indent=1, ensure_ascii=False)
    today = market.now_ist().date().isoformat()
    for e in events or []:
        purpose = "%s %s" % (e.get("purpose") or "", e.get("description") or "")
        if e.get("type") == "board_meeting" and e.get("date", "") >= today and re.search(r"result", purpose, re.I):
            return {"date": e["date"], "purpose": (e.get("purpose") or "").strip(), "source": e.get("source")}
    return None


# ---------------------------------------------------------------- output

def _cr(v):
    return "-" if v is None else market.format_indian(v / CRORE, 0)


def _p(v):
    return "-" if v is None else "%+.1f%%" % v if v < 0 or v > 0 else "0.0%"


def _pm(v):
    return "-" if v is None else "%.1f%%" % v


def render(sym, result, filings):
    bank = any(r.get("bank") for r in result["rows"])
    out = ["%s (%s), %s results. ₹ crore except EPS (₹ a share). Source: %s." % (
        result["entity"], sym, result["basis"], SOURCE), ""]
    out.append("%-11s %-9s %10s %8s %7s %7s %7s %10s %8s %7s" % (
        "quarter end", "fiscal", "income" if bank else "revenue", "rev yoy", "PPOP" if bank else "EBITDA",
        "PBT", "net", "net prof", "EPS dil", "EPS yoy"))
    for r in result["rows"]:
        out.append("%-11s %-9s %10s %8s %7s %7s %7s %10s %8s %7s" % (
            r["end"], r["fiscal"], _cr(r["revenue"]), _p(r["revenue_yoy"]), _pm(r["operating_margin"]),
            _pm(r["pbt_margin"]), _pm(r["net_margin"]), _cr(r["net_income"]),
            "-" if r["eps_diluted"] is None else "%.2f" % r["eps_diluted"], _p(r["eps_yoy"]))
            + ("  shares x%.2f" % r["share_change"] if r.get("share_change") else ""))
    t = result["ttm"]
    if t:
        out.append("")
        out.append("Last 4 quarters: %s %s, net profit %s, diluted EPS %s." % (
            "total income" if bank else "revenue", crore(t.get("revenue")), crore(t.get("net_income")),
            "₹%.2f" % t["eps_diluted"] if t.get("eps_diluted") is not None else
            ("n/a (%s)" % t["eps_note"] if t.get("eps_note") else "-")))
    out.append("")
    out.append("What changed:")
    for line in changes(result):
        out.append("  - " + line)
    if filings:
        out.append("")
        rep, ann, nxt = filings.get("report"), filings.get("earnings_8k"), filings.get("next_results")
        if rep:
            out.append("Latest results filing (%s, %s): quarter ending %s, filed %s IST  %s" % (
                rep["basis"], rep.get("audited") or "", rep["period"], rep["filed"], rep["url"]))
        if ann:
            out.append("Results announcement (%s): %s IST  %s" % (ann["form"], ann["filed"], ann["url"]))
            if ann.get("exhibit") and ann["exhibit"] != ann["url"]:
                out.append("Press release: %s" % ann["exhibit"])
        if nxt:
            out.append("Next board meeting on results: %s (%s)." % (nxt["date"], nxt.get("source") or "NSE"))
    for note in (result.get("notes") or []):
        out.append("")
        out.append("NOTE: " + note)
    if any(r.get("share_change") for r in result["rows"]):
        out.append("")
        out.append("shares xN: the share count (net profit / EPS) is N times a year earlier, so that EPS growth "
                   "is not like for like (bonus, split or new shares). NSE does not restate old EPS.")
    if bank:
        out.append("")
        out.append("A bank files a different statement: income is interest earned + other income, PPOP is the "
                   "operating profit before provisions and contingencies.")
    return "\n".join(out) + "\n"


def metrics_row(sym, result, isin=None):
    rows = result["rows"]
    cur = rows[0] if rows else {}
    t = result["ttm"]
    return {"ticker": sym, "name": result["entity"], "cik": None, "isin": isin, "exchange": "NSE",
            "currency": "INR", "units": "INR", "basis": result["basis"],
            "period_end": cur.get("end"), "fiscal": cur.get("fiscal"), "revenue_ttm": t.get("revenue"),
            "net_income_ttm": t.get("net_income"), "eps_ttm": t.get("eps_diluted"),
            "revenue_growth_yoy": cur.get("revenue_yoy"), "eps_growth_yoy": cur.get("eps_yoy"),
            "net_income_growth_yoy": cur.get("net_income_yoy"),
            "gross_margin": None, "operating_margin": cur.get("operating_margin"),
            "net_margin": cur.get("net_margin"), "source": SOURCE}


# ---------------------------------------------------------------- one company

def company(fetcher, sym, quarters=6, basis=None, want_filings=True, notes=None):
    notes = [] if notes is None else notes
    code = symbols.nse_code(sym)
    q = urllib.parse.quote(code, safe="-")
    integrated = fetcher.json(INTEGRATED_URL % q, "if-%s.json" % code, nse_api=True)
    try:
        legacy = fetcher.json(LEGACY_URL % q, "fr-%s.json" % code, nse_api=True)
    except FactsError as exc:
        legacy = []
        if not (fetcher.offline and "no file" in str(exc)):
            notes.append("older results list: %s" % exc)
    filings = filings_from_lists(integrated, legacy)
    if not filings:
        raise FactsError("NSE has no quarterly results for %s (is it an NSE-listed company? US companies file "
                         "with the SEC, which this NSE version does not read)" % code)
    basis, chosen = choose(filings, basis, wanted=quarters + 4)
    if not chosen:
        raise FactsError("NSE has no %s results for %s; try %s" % (
            basis, code, "--standalone" if basis == "consolidated" else "without --standalone"))
    parsed = {}
    for f in chosen:
        try:
            p = parse_xbrl(fetcher.get(f["xbrl"], xbrl_name(f["xbrl"]), max_age=None))
        except FactsError as exc:
            notes.append("quarter ending %s: %s" % (f["end"], exc))
            continue
        if p["end"] != f["end"]:
            notes.append("quarter ending %s: its XBRL holds %s to %s; skipped" % (f["end"], p["start"], p["end"]))
            continue
        parsed[p["end"]] = {"parsed": p, "filing": f, "numbers": quarter_numbers(p)}
    info = symbols.info(sym) or {}
    result = analyse(parsed, rows_wanted=quarters, name=info.get("name"), basis=basis)
    seen = [f for f in filings if f["basis"] == basis]
    note = stale_note(result, seen)
    if note:
        notes.append(note)
    due = due_note(result, market.now_ist().date())
    if due:
        notes.append(due)
    result["notes"] = notes
    out_filings = None
    if want_filings:
        top = parsed[result["rows"][0]["end"]]["filing"]
        out_filings = {"report": {"form": "Integrated Filing- Financials" if top["source"] == "integrated"
                                  else "Financial Results", "basis": basis, "audited": top.get("audited"),
                                  "filed": top["filed"], "period": top["end"], "accession": top.get("seq"),
                                  "url": top["url"], "xbrl": top["xbrl"]},
                       "earnings_8k": None, "next_results": None}
        try:
            out_filings["earnings_8k"] = results_announcement(fetcher, code, top["filed"])
        except FactsError as exc:
            if not (fetcher.offline and "no file" in str(exc)):
                notes.append("results announcement: %s" % exc)
        try:
            out_filings["next_results"] = next_results_meeting(fetcher, sym, code)
        except Exception as exc:  # the event calendar is best effort
            notes.append("event calendar: %s" % exc)
    return result, out_filings, info.get("isin")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tickers", nargs="*", help="NSE symbols, e.g. TCS.NS M&M.NS (a bare code gets .NS)")
    ap.add_argument("--cik", help=argparse.SUPPRESS)  # SEC only
    ap.add_argument("--quarters", type=int, default=6)
    ap.add_argument("--standalone", action="store_true", help="the listed company alone, not the group")
    ap.add_argument("--no-filings", action="store_true", help="skip the announcement and event-calendar links")
    ap.add_argument("--metrics", metavar="FILE", help="merge a row per symbol into this JSON")
    ap.add_argument("--user-agent", help=argparse.SUPPRESS)  # SEC only; NSE needs none
    ap.add_argument("--config", default="trader/config.json", help=argparse.SUPPRESS)
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--capture", metavar="DIR", help=argparse.SUPPRESS)  # save fetched files (fixtures)
    ap.add_argument("--now", help="pretend it is this IST time (for the due-date note)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cik:
        print("facts: --cik is an SEC (US) identifier; this version reads NSE filings. Give the NSE symbol, "
              "e.g. facts.py TCS.NS", file=sys.stderr)
        return 2
    if not args.tickers:
        ap.print_help()
        return 2
    saved_now = os.environ.get("NSETRADER_NOW")
    if args.now:
        os.environ["NSETRADER_NOW"] = market.parse_now(args.now).strftime("%Y-%m-%d %H:%M:%S")
    try:
        return _run(args)
    finally:
        if saved_now is None:
            os.environ.pop("NSETRADER_NOW", None)
        else:
            os.environ["NSETRADER_NOW"] = saved_now


def _run(args):
    fetcher = Fetcher(offline=args.offline, capture=args.capture)
    results, rows, failed = [], [], 0
    for t in args.tickers:
        try:
            sym = symbols.normalize(t)
        except ValueError as exc:
            print("facts: %s" % exc, file=sys.stderr)
            failed += 1
            continue
        notes = []
        try:
            result, filings, isin = company(fetcher, sym, quarters=args.quarters,
                                            basis="standalone" if args.standalone else None,
                                            want_filings=not args.no_filings, notes=notes)
        except FactsError as exc:
            print("facts: %s: %s" % (sym, exc), file=sys.stderr)
            failed += 1
            continue
        results.append({"ticker": sym, "result": result, "filings": filings, "changes": changes(result),
                        "note": "; ".join(result["notes"]) or None})
        rows.append(metrics_row(sym, result, isin))
        if not args.json:
            sys.stdout.write(render(sym, result, filings))
            sys.stdout.write("\n")
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    if args.metrics and rows:
        existing = {}
        if os.path.isfile(args.metrics):
            with open(args.metrics, encoding="utf-8") as fh:
                existing = {r["ticker"]: r for r in json.load(fh).get("companies", [])}
        for r in rows:
            existing[r["ticker"]] = r
        folder = os.path.dirname(args.metrics)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.metrics, "w", encoding="utf-8") as fh:
            json.dump({"as_of": market.now_ist().date().isoformat(), "currency": "INR", "exchange": "NSE",
                       "companies": sorted(existing.values(), key=lambda r: r["ticker"])},
                      fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        if not args.json:
            print("wrote %s (%d companies)" % (args.metrics, len(existing)))
    if not args.json and results:
        print("Numbers as filed with NSE. Not investment advice.")
    return 0 if results and not failed else (1 if results else 2)


if __name__ == "__main__":
    sys.exit(main())
