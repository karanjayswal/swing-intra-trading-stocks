"""Fundamentals pillar of the analysis tab (DESIGN 10.2 / 10.3; method: docs/research/stock-analysis-method.md
section 2; sources: docs/research/stock-data-sources.md sections 3-5).

    fundamentals("RELIANCE.NS") -> {"available": True, "score": .., "coverage": {"points", "of"}, "quarters",
                                    "ttm", "valuation", "shareholding", "rubric", "reasons", "warnings", "links"}
    shareholding("TCS.NS")      -> the shareholding block alone (big money reuses it)

Everything comes from NSE (personal, on-demand, cached, low volume), through nsetrader.net:

  quarterly results      nsetrader.xbrl (the reader trader-analyst uses): the integrated-filing and older
                         results lists, one XBRL per quarter (consolidated, as Indian media report). Banks
                         file a banking statement (total income, operating profit before provisions).
  balance sheet, cash    the latest half-year filing (Sep / Mar quarter) holds the balance sheet at the
  flow, segments         quarter end and the 6- or 12-month cash flow. Banks' gross / net NPA and CET1
                         come from the STANDALONE filing (the consolidated one reports 0).
  shares, market cap     total shares in the shareholding-pattern XBRL (else paid-up capital / face value)
  shareholding           /api/corporate-share-holdings-master (promoter / public by quarter, SHP links) and
                         the SHP XBRL of the latest quarters (FII/FPI, DII, MF, insurance, retail, holders,
                         the promoter-pledge flag); /api/corporate-pledgedata only when that flag is set
  dividends              /api/corporates-corporateActions for the last 12 months (specials apart)
  sector P/E             /api/allIndices (fallback: the day's ind_close_all archive) for the index of the
                         stock's NSE industry (NIFTY lists; NIFTY Total Market list for the rest); a size
                         bucket (NIFTY 50 / 100 / MIDCAP 150 / SMALLCAP 250 / MICROCAP 250) when the
                         industry has no sectoral index, named as such
  price                  the `price` argument, else nsetrader.data.quote() (the existing data layer)

No Moneycontrol, no paywalled or locked fields.

Rules (method doc section 2):
  - EPS TTM = TTM profit attributable to owners / shares outstanding now. The sum of the four filed
    diluted EPS is shown beside it and a gap above 5% is flagged (M&M's treasury shares, DIXON's filing).
  - P/E = price / EPS TTM. BVPS, ROE (TTM profit / closing owners' equity) and D/E (gross borrowings /
    owners' equity) come from the latest half-year balance sheet, with its date.
  - The 100-point rubric (growth 30, profitability 20, earnings quality 15, balance sheet 15, valuation 10,
    ownership 10) is scored only on the items that have data: score = earned / available x 100, with
    coverage = available points. Below 50 points of coverage there is no score. Nothing is imputed.
  - Banks (banking XBRL): asset quality 15 (gross NPA 8: <= 1.5% / 3 / 5; one-offs 4; net profit not above
    PBT 3) and capital and credit 15 (net NPA 5: <= 0.5% / 1 / 2; credit cost = provisions / PPOP 5:
    <= 15% / 30 / 50; CET1 5: >= 13% / 11) replace earnings quality and leverage, all from the STANDALONE
    filing; profitability splits ROE 7 (company bands minus 3 points) and ROA 3 (>= 1.5% / 1 / 0.5);
    valuation is P/B vs NIFTY BANK (NIFTY PSU BANK for a public-sector bank), P/E shown beside it.
  - NBFCs (NBFC XBRL, or Financial Services with interest >= half of revenue or a lender's name):
    debt / equity on lender norms (<= 4 full, 4-7 half, > 7 none), no cash-flow or interest-cover item,
    P/E vs NIFTY FINANCIAL SERVICES EX-BANK.
  - Insurers (LI / GI XBRL): growth on gross premium and profit, ROE, one-offs, the solvency ratio (10:
    >= 2.0 / 1.75 / 1.5, IRDAI's minimum) and a general insurer's combined ratio (8: <= 95% / 100 / 105 /
    110), valuation (P/E vs NIFTY FINANCIAL SERVICES) and ownership; margins, cash flow and interest cover
    are not scored, and the value of new business is not in the XBRL, so coverage is lower (said so).
  - A company that consolidates a lender (a "Financial Services" / "Financing" segment and group
    borrowings at least twice the listed company's, e.g. M&M, Bajaj Auto) is scored on its STANDALONE
    leverage, interest cover and cash flow, and the page says why.

Caching (DESIGN 10.2): XBRL files forever (shared with trader-analyst), the results lists 6 h, the
shareholding master and pledge data 1 day (each SHP XBRL forever), corporate actions 1 day, index P/E
30 min while NSE is open (6 h otherwise), the NIFTY lists 7 days.

These numbers describe filings. They are not a forecast, and they never change the odds (DESIGN 10.1).
"""

import concurrent.futures
import csv
import datetime as _dt
import io
import json
import os
import re
import statistics
import sys
import threading
import time
import urllib.parse

from nsetrader import market, net, symbols, xbrl

__all__ = ["fundamentals", "shareholding", "parse_shp", "parse_dividends", "balance_sheet", "scorecard",
           "sector_index_for", "index_valuations", "label_for"]

CRORE = 1e7
DAY = 86400
SHP_MASTER_URL = net.NSE_API + "corporate-share-holdings-master?index=equities&symbol=%s"
CA_URL = net.NSE_API + "corporates-corporateActions?index=equities&symbol=%s&from_date=%s&to_date=%s"
PLEDGE_URL = net.NSE_API + "corporate-pledgedata?index=equities&symbol=%s"
ALL_INDICES_URL = net.NSE_API + "allIndices"
INDEX_ARCHIVE_URL = "https://archives.nseindia.com/content/indices/ind_close_all_%s.csv"
LIST_URL = "https://archives.nseindia.com/content/indices/%s"
QUOTE_PAGE = "https://www.nseindia.com/get-quotes/equity?symbol=%s"
SHP_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-shareholding-pattern"
CACHE = "fundamentals/"
SHP_PARSE_VERSION = "v1"

NOTE = ("These numbers describe what the company filed with NSE. They are not a forecast and do not change "
        "the odds shown above.")
SOURCE = "NSE filings: quarterly results and shareholding pattern (XBRL), corporate actions, index P/E"
SOURCE_SA = ("StockAnalysis (S&P Global data) for the quarterly results, because NSE refuses automated requests to its "
             "website; NSE's index files for the sector P/E")
NOTE_SA = ("These are S&P Global's standardised quarterly figures (via StockAnalysis), not the company's own NSE "
           "filing. They are not a forecast and do not change the odds shown above.")

PILLARS = (("growth", "Growth", 30), ("profitability", "Profitability", 20),
           ("earnings_quality", "Earnings quality", 15), ("balance_sheet", "Balance sheet", 15),
           ("valuation", "Valuation", 10), ("ownership", "Ownership", 10))
BANK_PILLARS = (("growth", "Growth", 30), ("profitability", "Profitability", 20),
                ("asset_quality", "Asset quality", 15), ("capital", "Capital and credit", 15),
                ("valuation", "Valuation", 10), ("ownership", "Ownership", 10))

# NSE industry (NIFTY lists) -> sectoral index in /api/allIndices (research doc 3.1)
SECTOR_INDEX = {
    "Information Technology": "NIFTY IT",
    "Financial Services": "NIFTY FINANCIAL SERVICES",
    "Automobile and Auto Components": "NIFTY AUTO",
    "Fast Moving Consumer Goods": "NIFTY FMCG",
    "Healthcare": "NIFTY HEALTHCARE INDEX",
    "Metals & Mining": "NIFTY METAL",
    "Oil Gas & Consumable Fuels": "NIFTY OIL & GAS",
    "Power": "NIFTY ENERGY",
    "Consumer Durables": "NIFTY CONSUMER DURABLES",
    "Realty": "NIFTY REALTY",
    "Chemicals": "NIFTY CHEMICALS",
    "Construction Materials": "NIFTY CEMENT",
    "Media Entertainment & Publication": "NIFTY MEDIA",
    "Construction": "NIFTY INFRASTRUCTURE",
}

# segment names that mean a lending arm sits inside the consolidated accounts (method doc 2.3); client
# verticals such as TCS's "Banking, Financial Services and Insurance" are not lenders
_LENDER_SEGMENT = re.compile(r"^\s*(financial services|financing|finance|financial services business|"
                             r"lending|retail financing|vehicle finance|credit|nbfc|housing finance)\s*$", re.I)
_NBFC_NAME = re.compile(r"\b(financ\w*|fincorp|capital|credit|housing|fin)\b", re.I)
_INSURER_NAME = re.compile(r"\b(insurance|assurance)\b", re.I)
_PHARMA_NAME = re.compile(r"pharma|laborator|drugs?\b|life ?sciences", re.I)


# ---------------------------------------------------------------- small helpers

def _cr(v, dp=0):
    return "-" if v is None else "₹%s crore" % market.format_indian(v / CRORE, dp)


def _inr(v, dp=2):
    return "-" if v is None else market.format_inr(v, dp)


def _sign(v, dp=1, unit="%"):
    return ("%+." + str(dp) + "f%s") % (v, unit)


def _r(v, dp=2):
    return None if v is None else round(v, dp)


def _band(x, cuts, pts):
    """cuts descending; the first cut that x reaches gives its points, else the last points."""
    for c, p in zip(cuts, pts):
        if x >= c:
            return p
    return pts[-1]


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if s in ("", "-", "NA", "N/A", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _now(now):
    if now is None:
        return market.now_ist()
    if isinstance(now, str):
        return market.parse_now(now)
    if isinstance(now, _dt.datetime):
        return market.as_ist(now)
    if isinstance(now, _dt.date):
        return _dt.datetime(now.year, now.month, now.day, 9, 0, tzinfo=market.IST)
    raise ValueError("now must be a datetime, a date or 'YYYY-MM-DD HH:MM'")


def label_for(score):
    """The word for a 0-100 fundamental score."""
    if score is None:
        return "Not enough filed data"
    if score >= 75:
        return "Strong"
    if score >= 60:
        return "Good"
    if score >= 45:
        return "Mixed"
    return "Weak"


def _nse_json(url, key, max_age, timeout=20):
    """An NSE API answer as JSON through the cookie session, disk-cached; an HTML answer is an error and
    is never cached."""
    def produce():
        body = net.fetch(url, session=net.nse_session(), timeout=timeout, retries=1)
        try:
            json.loads(body.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            raise net.NetError("NSE answered %s instead of JSON" % (
                "an HTML page" if body.lstrip()[:1] == b"<" else "something else"), status=200, url=url)
        return body
    raw = net.cached(CACHE + key, max_age, produce)
    return json.loads(raw.decode("utf-8-sig"))


NSE_BLOCKED = "NSE refuses automated requests to its website, HTTP 403"


def _plain_error(exc):
    if isinstance(exc, net.RateLimited):
        return "NSE is rate-limiting requests (HTTP 429); try again in a few minutes"
    if (isinstance(exc, net.NetError) and exc.status == 403 and "nseindia" in ((exc.host or "") + str(exc))) or \
            re.search(r"\b403\b.*nseindia|nseindia.*\b403\b", str(exc or "")):
        return NSE_BLOCKED
    s = str(exc) or exc.__class__.__name__
    return s[:300]


# ---------------------------------------------------------------- shareholding (SHP)

# SHP XBRL dimension members -> our keys (percentages are fractions of the total in the file)
SHP_MEMBERS = {
    "promoter": ("ShareholdingOfPromoterAndPromoterGroupMember",),
    "public": ("PublicShareholdingMember",),
    "fii": ("InstitutionsForeignMember",),
    "fpi_cat1": ("InstitutionsForeignPortfolioInvestorCategoryOneMember",),
    "fpi_cat2": ("InstitutionsForeignPortfolioInvestorCategoryTwoMember",),
    "fdi": ("ForeignDirectInvestmentMember",),
    "dii": ("InstitutionsDomesticMember",),
    "mf": ("MutualFundsOrUTIMember",),
    "insurance": ("InsuranceCompaniesMember",),
    "banks": ("BanksMember",),
    "pension": ("ProvidentFundsOrPensionFundsMember",),
    "aif": ("AlternativeInvestmentFundsMember",),
    "government": ("GovernmentsMember",),
    "retail": ("ResidentIndividualShareholdersHoldingNominalShareCapitalUpToRsTwoLakhMember",),
    "hni": ("ResidentIndividualShareholdersHoldingNominalShareCapitalInExcessOfRsTwoLakhMember",),
    "nri": ("NonResidentIndiansMember",),
    "bodies_corporate": ("BodiesCorporateMember",),
    "non_institutions": ("NonInstitutionsMember",),
    "dr": ("CustodianOrDRHolderMember",),
    "employee_trusts": ("EmployeeBenefitTrustsMember", "EmployeeBenefitsTrustsMember",
                        "SharesHeldByEmployeeTrustsMember"),
    "total": ("ShareholdingPatternMember",),
}
SHP_PCT = "ShareholdingAsAPercentageOfTotalNumberOfShares"
SHP_SHARES = "NumberOfShares"
SHP_HOLDERS = "NumberOfShareholders"


def parse_shp(raw):
    """One shareholding-pattern XBRL -> {"as_of", "symbol", "name", "psu", "pledge_flag", "categories":
    {key: {"pct", "shares", "holders"}}, "total_shares", "holders"}. Individual holders (typed members)
    are skipped. Raises xbrl.XbrlError when the file has no category split."""
    doc = xbrl.XbrlDoc(raw)
    by_member = doc.members([SHP_PCT, SHP_SHARES, SHP_HOLDERS])
    cats = {}
    for key, names in SHP_MEMBERS.items():
        for m in names:
            if m in by_member:
                v = by_member[m]
                pct = v.get(SHP_PCT)
                cats[key] = {"pct": None if pct is None else round(100.0 * pct, 2),
                             "shares": None if v.get(SHP_SHARES) is None else int(v[SHP_SHARES]),
                             "holders": None if v.get(SHP_HOLDERS) is None else int(v[SHP_HOLDERS])}
                break
    if "promoter" not in cats and "public" not in cats:
        raise xbrl.XbrlError("no shareholding categories in the SHP XBRL")

    def flag(concept):
        t = (doc.text(concept) or "").strip().lower()
        return True if t == "true" else False if t == "false" else None
    total = cats.get("total") or {}
    return {"as_of": doc.text("DateOfReport"), "symbol": doc.text("Symbol"), "name": doc.text("NameOfTheCompany"),
            "psu": flag("WhetherTheListedEntityIsPublicSectorUndertaking"),
            "pledge_flag": flag("WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged"),
            "categories": cats, "total_shares": total.get("shares"), "holders": total.get("holders")}


def _shp_parsed(url, timeout):
    """parse_shp of one SHP XBRL, the parsed summary cached forever (the raw file is 0.5-1.5 MB)."""
    name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]

    def produce():
        raw = net.fetch(url, timeout=timeout, retries=1)
        return json.dumps(parse_shp(raw), sort_keys=True)
    raw = net.cached(CACHE + "shp-%s/%s.json" % (SHP_PARSE_VERSION, name), None, produce)
    return json.loads(raw.decode("utf-8"))


def _master_rows(payload):
    """The master list -> one row per quarter end (the latest broadcast wins), newest first."""
    rows = payload if isinstance(payload, list) else (payload or {}).get("data") or []
    best = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        d = xbrl.nse_date(r.get("date"))
        if d is None:
            continue
        k = d.date().isoformat()
        b = xbrl.nse_date(r.get("broadcastDate") or r.get("submissionDate"))
        stamp = b.isoformat() if b else ""
        if k not in best or stamp > best[k][0]:
            best[k] = (stamp, r)
    out = []
    for k in sorted(best, reverse=True):
        r = best[k][1]
        out.append({"as_of": k, "promoter": _num(r.get("pr_and_prgrp")), "public": _num(r.get("public_val")),
                    "employee_trusts": _num(r.get("employeeTrusts")), "xbrl": r.get("xbrl") or None,
                    "filed": (best[k][0] or "")[:10] or None, "remarks": (r.get("remarksWeb") or "").strip() or None,
                    "revised": r.get("revisedStatus")})
    return out


def _pledge(code, timeout):
    """The NSE pledge disclosure: {"pledged_pct" (of promoter holding), "pct_of_total", "as_of",
    "previous_pct"} or None when NSE has no row."""
    q = urllib.parse.quote(code, safe="-")
    doc = _nse_json(PLEDGE_URL % q, "pledge/%s.json" % code, DAY, timeout=timeout)
    rows = doc.get("data") if isinstance(doc, dict) else doc
    rows = [r for r in rows or [] if isinstance(r, dict)]
    if not rows:
        return None

    def when(r):
        d = xbrl.nse_date(r.get("shp"))
        return d.date().isoformat() if d else ""
    rows.sort(key=when, reverse=True)
    cur = rows[0]
    prev = next((r for r in rows[1:] if when(r) < when(cur)), None)
    return {"pledged_pct": _num(cur.get("percSharesPledged")), "pct_of_total": _num(cur.get("percTotShares")),
            "promoter_pct": _num(cur.get("percPromoterHolding")), "as_of": when(cur) or None,
            "previous_pct": _num(prev.get("percSharesPledged")) if prev else None}


def shareholding(symbol, *, quarters=2, now=None, timeout=30):
    """The shareholding block (DESIGN 10.3 fundamentals.shareholding): the latest split from the SHP XBRL,
    QoQ changes against the quarter before (percentage points), promoter / public history from NSE's
    master list (8 quarters; the split for the `quarters` newest), and the promoter pledge. `now` is
    accepted for symmetry with fundamentals(): the latest filed quarter is always used. Fails soft:
    {"available": False, "reason": ...}."""
    try:
        sym = symbols.normalize(symbol)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}
    code = symbols.nse_code(sym)
    q = urllib.parse.quote(code, safe="-")
    warnings = []
    try:
        master = _master_rows(_nse_json(SHP_MASTER_URL % q, "shp-master/%s.json" % code, DAY, timeout=timeout))
    except Exception as exc:  # fail soft
        return {"available": False, "reason": "NSE's shareholding list could not be read (%s)" % _plain_error(exc),
                "source": "NSE shareholding pattern"}
    if not master:
        return {"available": False, "reason": "NSE lists no shareholding pattern for %s" % code,
                "source": "NSE shareholding pattern"}
    splits = {}
    for row in [r for r in master if r["xbrl"]][:max(1, quarters)]:
        try:
            splits[row["as_of"]] = _shp_parsed(row["xbrl"], timeout)
        except Exception as exc:  # one bad file is a note, not a failure
            warnings.append("Shareholding pattern for %s could not be read (%s)." % (row["as_of"], _plain_error(exc)))
    latest = master[0]
    split = splits.get(latest["as_of"])
    prev_row = master[1] if len(master) > 1 else None
    prev_split = splits.get(prev_row["as_of"]) if prev_row else None
    cats = (split or {}).get("categories") or {}

    def pct(c, key):
        return ((c or {}).get(key) or {}).get("pct")
    out = {"available": True, "as_of": latest["as_of"], "filed": latest["filed"],
           "promoter": latest["promoter"] if latest["promoter"] is not None else pct(cats, "promoter"),
           "public": latest["public"] if latest["public"] is not None else pct(cats, "public"),
           "fii": pct(cats, "fii"), "fpi_cat1": pct(cats, "fpi_cat1"), "fpi_cat2": pct(cats, "fpi_cat2"),
           "dii": pct(cats, "dii"), "mf": pct(cats, "mf"), "insurance": pct(cats, "insurance"),
           "banks": pct(cats, "banks"), "pension": pct(cats, "pension"), "retail": pct(cats, "retail"),
           "hni": pct(cats, "hni"), "nri": pct(cats, "nri"), "bodies_corporate": pct(cats, "bodies_corporate"),
           "holders": (split or {}).get("holders"), "total_shares": (split or {}).get("total_shares"),
           "psu": (split or {}).get("psu"), "split_available": bool(split),
           "pledge_flag": (split or {}).get("pledge_flag"), "pledged_pct": None, "pledge_source": None,
           "previous_as_of": prev_row["as_of"] if prev_row else None, "qoq": {}, "history": [],
           "remarks": latest["remarks"], "url": latest["xbrl"], "page": SHP_PAGE,
           "source": "NSE shareholding pattern (SHP XBRL; promoter % on SEBI's A+B+C2 basis)",
           "warnings": warnings}
    if not split:
        warnings.append("The category split (FII, DII, mutual funds) is missing: only promoter and public "
                        "shares are known for %s." % latest["as_of"])
    # QoQ in percentage points: promoter from the master (one definition), the rest from the two SHP files
    qoq = {}
    if prev_row and latest["promoter"] is not None and prev_row["promoter"] is not None:
        qoq["promoter"] = round(latest["promoter"] - prev_row["promoter"], 2)
    if prev_row and latest["public"] is not None and prev_row["public"] is not None:
        qoq["public"] = round(latest["public"] - prev_row["public"], 2)
    if split and prev_split:
        pc = prev_split.get("categories") or {}
        for key in ("fii", "dii", "mf", "insurance", "retail", "hni", "fpi_cat1", "fpi_cat2"):
            a, b = pct(cats, key), pct(pc, key)
            if a is not None and b is not None:
                qoq[key] = round(a - b, 2)
        if (split.get("holders") and prev_split.get("holders")):
            qoq["holders"] = split["holders"] - prev_split["holders"]
    out["qoq"] = qoq
    for row in master[:8]:
        s = splits.get(row["as_of"])
        c = (s or {}).get("categories") or {}
        h = {"as_of": row["as_of"], "promoter": row["promoter"], "public": row["public"]}
        if s:
            h.update({"fii": pct(c, "fii"), "dii": pct(c, "dii"), "mf": pct(c, "mf"),
                      "insurance": pct(c, "insurance"), "retail": pct(c, "retail"), "holders": s.get("holders")})
        out["history"].append(h)
    # pledge: the SHP flag says whether any promoter shares are pledged; the amount only when they are
    if out["promoter"] is not None and out["promoter"] <= 0:
        out["pledge_source"] = "no promoter group"
    elif out["pledge_flag"] is False:
        out["pledged_pct"], out["pledge_source"] = 0.0, "shareholding pattern: no promoter shares pledged"
    else:
        try:
            p = _pledge(code, timeout)
        except Exception as exc:  # fail soft
            p = None
            warnings.append("NSE's pledge data could not be read (%s)." % _plain_error(exc))
        if p and p["pledged_pct"] is not None:
            out["pledged_pct"] = round(p["pledged_pct"], 2)
            out["pledged_of_total_pct"] = p["pct_of_total"]
            out["pledged_previous_pct"] = p["previous_pct"]
            out["pledge_as_of"] = p["as_of"]
            out["pledge_source"] = "NSE pledge disclosure (SAST Regulation 31)"
        elif out["pledge_flag"]:
            warnings.append("The shareholding pattern says some promoter shares are pledged, but NSE's pledge "
                            "data gave no amount.")
    return out


# ---------------------------------------------------------------- dividends (corporate actions)

_DIV_RE = re.compile(r"((?:special|interim|final)\s+)?dividend\s*(?:[-:]\s*)?(?:of\s*)?(?:rs\.?|re\.?|inr|₹)\s*"
                     r"(?:[-:]\s*)?([0-9]+(?:\.[0-9]+)?)", re.I)
_BONUS_RE = re.compile(r"bonus\s*(\d+)\s*:\s*(\d+)", re.I)
_SPLIT_RE = re.compile(r"(?:split|sub-?division).*?(?:rs\.?|re\.?|₹)\s*([0-9.]+).*?(?:to|into)\s*"
                       r"(?:rs\.?|re\.?|₹)\s*([0-9.]+)", re.I)


def parse_dividends(rows, today, price=None, days=365):
    """Dividends with an ex-date in the `days` before `today` (date) from NSE corporate actions ->
    {"items": [{"ex_date", "amount", "kind", "subject"}], "regular_ps", "special_ps", "total_ps",
    "yield_pct" (regular only), "yield_incl_special_pct", "adjustments": [...]}. Amounts before a bonus
    or split inside the window are restated per share of today."""
    start = today - _dt.timedelta(days=days)
    items, actions = [], []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = xbrl.nse_date(r.get("exDate"))
        if d is None:
            continue
        d = d.date()
        subj = " ".join(str(r.get("subject") or "").split())
        b = _BONUS_RE.search(subj)
        if b and int(b.group(2)) > 0:
            actions.append((d, (int(b.group(1)) + int(b.group(2))) / float(int(b.group(2))), subj))
        s = _SPLIT_RE.search(subj)
        if s:
            try:
                old, new = float(s.group(1).rstrip(".")), float(s.group(2).rstrip("."))
                if new > 0 and old > new:
                    actions.append((d, old / new, subj))
            except ValueError:
                pass
        if not (start < d <= today):
            continue
        for m in _DIV_RE.finditer(subj):
            kind = (m.group(1) or "").strip().lower() or "dividend"
            items.append({"ex_date": d.isoformat(), "amount": float(m.group(2)), "kind": kind, "subject": subj})
    adjustments = []
    for d, factor, subj in actions:
        if not (start < d <= today):
            continue
        for it in items:
            if it["ex_date"] < d.isoformat():
                it["amount"] = round(it["amount"] / factor, 4)
                it["restated"] = True
        adjustments.append("%s (ex %s): earlier dividends divided by %g" % (subj, d.isoformat(), factor))
    items.sort(key=lambda x: x["ex_date"], reverse=True)
    regular = round(sum(i["amount"] for i in items if i["kind"] != "special"), 4)
    special = round(sum(i["amount"] for i in items if i["kind"] == "special"), 4)
    out = {"items": items, "regular_ps": regular, "special_ps": special, "total_ps": round(regular + special, 4),
           "window": [start.isoformat(), today.isoformat()], "adjustments": adjustments,
           "yield_pct": None, "yield_incl_special_pct": None}
    if price:
        out["yield_pct"] = round(100.0 * regular / price, 2)
        out["yield_incl_special_pct"] = round(100.0 * (regular + special) / price, 2)
    return out


def _corporate_actions(code, today, timeout):
    q = urllib.parse.quote(code, safe="-")
    a, b = (today - _dt.timedelta(days=365)).strftime("%d-%m-%Y"), today.strftime("%d-%m-%Y")
    doc = _nse_json(CA_URL % (q, a, b), "ca/%s_%s_%s.json" % (code, a, b), DAY, timeout=timeout)
    return doc if isinstance(doc, list) else (doc or {}).get("data") or []


# ---------------------------------------------------------------- sector valuation

def index_valuations(payload):
    """/api/allIndices -> {INDEX NAME: {"pe", "pb", "dy", "as_of"}} (rows without a P/E are kept with None)."""
    rows = (payload or {}).get("data") if isinstance(payload, dict) else payload
    stamp = (payload or {}).get("timestamp") if isinstance(payload, dict) else None
    out = {}
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("index"):
            continue
        out[" ".join(str(r["index"]).upper().split())] = {
            "pe": _num(r.get("pe")), "pb": _num(r.get("pb")), "dy": _num(r.get("dy")), "as_of": stamp}
    return out


def _index_archive(day, timeout):
    """The day's ind_close_all archive -> index_valuations-shaped dict."""
    stamp = day.strftime("%d%m%Y")

    def produce():
        body = net.fetch(INDEX_ARCHIVE_URL % stamp, timeout=timeout, retries=1)
        if b"Index Name" not in body[:300]:
            raise net.NetError("not an index file", status=200)
        return body
    raw = net.cached(CACHE + "ind_close_all_%s.csv" % stamp, None, produce)
    out = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))):
        r = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        nm = " ".join((r.get("Index Name") or "").upper().split())
        if nm:
            out[nm] = {"pe": _num(r.get("P/E")), "pb": _num(r.get("P/B")), "dy": _num(r.get("Div Yield")),
                       "as_of": day.isoformat()}
    return out


def _sector_table(now, timeout):
    """(valuations by index name, source) from allIndices, else the last session's archive file."""
    open_now = market.is_trading_day(now.date()) and market.OPEN <= now.time() < market.CLOSE
    try:
        doc = _nse_json(ALL_INDICES_URL, "allIndices.json", 1800 if open_now else 6 * 3600, timeout=timeout)
        table = index_valuations(doc)
        if table:
            return table, "NSE allIndices"
    except Exception:  # fall back to the archive
        pass
    day = market.last_completed_session(now)
    return _index_archive(day, timeout), "NSE ind_close_all %s" % day.isoformat()


def _nifty_list(file_name, max_age=7 * DAY, timeout=20):
    """{NSE code: industry} from one NIFTY constituents file in NSE's archives (cached 7 days)."""
    def produce():
        body = net.fetch(LIST_URL % file_name, timeout=timeout, retries=1)
        if b"Symbol" not in body[:400]:
            raise net.NetError("not a constituents file", status=200)
        return body
    raw = net.cached(CACHE + "lists/" + file_name, max_age, produce)
    out = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig", "replace"))):
        r = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        if r.get("Symbol"):
            out[r["Symbol"].upper()] = r.get("Industry") or None
    return out


def _size_bucket(code, info, timeout):
    """The NIFTY size index a stock belongs to, and the words for it."""
    idx = set((info or {}).get("indices") or [])
    if "nifty50" in idx:
        return "NIFTY 50", "its size index"
    if "nifty100" in idx:
        return "NIFTY 100", "its size index"
    if "nifty200" in idx:
        return "NIFTY MIDCAP 150", "its size index"
    if "nifty500" in idx:
        try:
            if code in _nifty_list("ind_niftymidcap150list.csv", timeout=timeout):
                return "NIFTY MIDCAP 150", "its size index"
            return "NIFTY SMALLCAP 250", "its size index"
        except Exception:
            return "NIFTY 500", "the broad index (its size list could not be read)"
    try:
        if code in _nifty_list("ind_niftytotalmarket_list.csv", timeout=timeout):
            return "NIFTY MICROCAP 250", "its size index"
    except Exception:
        pass
    return "NIFTY MICROCAP 250", "the nearest size index (the stock is outside NSE's index lists)"


def sector_index_for(industry, kind="company", name="", psu=False):
    """The sectoral index whose P/E the stock is compared with, or None (then the size bucket)."""
    if kind == "bank":
        return "NIFTY PSU BANK" if psu else "NIFTY BANK"
    if kind == "nbfc":
        return "NIFTY FINANCIAL SERVICES EX-BANK"
    if kind == "insurer":
        return "NIFTY FINANCIAL SERVICES"
    if industry == "Healthcare" and _PHARMA_NAME.search(name or ""):
        return "NIFTY PHARMA"
    return SECTOR_INDEX.get(industry or "")


def _sector(code, info, industry, kind, name, psu, table, timeout):
    want = sector_index_for(industry, kind, name, psu)
    basis = "sector index"
    chosen = None
    if want and (table.get(want) or {}).get("pe") is not None:
        chosen = want
    elif want == "NIFTY FINANCIAL SERVICES EX-BANK" and (table.get("NIFTY FINANCIAL SERVICES") or {}).get("pe"):
        chosen = "NIFTY FINANCIAL SERVICES"
    elif want == "NIFTY PSU BANK" and (table.get("NIFTY BANK") or {}).get("pe"):
        chosen = "NIFTY BANK"
    words = None
    if chosen is None:
        bucket, words = _size_bucket(code, info, timeout)
        basis = "size index"
        if (table.get(bucket) or {}).get("pe") is not None:
            chosen = bucket
        elif (table.get("NIFTY 500") or {}).get("pe") is not None:
            chosen, words = "NIFTY 500", "the broad index"
    if chosen is None:
        return {"index": None, "pe": None, "pb": None, "dy": None, "basis": None, "industry": industry,
                "words": None}
    row = table[chosen]
    return {"index": chosen, "pe": row["pe"], "pb": row["pb"], "dy": row["dy"], "as_of": row.get("as_of"),
            "basis": basis, "industry": industry, "words": words or "its sector index"}


# ---------------------------------------------------------------- results, balance sheet

def balance_sheet(raw, end, bank=False):
    """The balance sheet at `end` and the cash flow for the period ending then, from one results XBRL:
    {"as_of", "equity_owners", "equity_total", "borrowings", "cash", "assets", "cfo", "cfo_months",
    "capex", "profit_period", "segments", "paid_up", "face_value", bank fields}; None when the file has
    no balance sheet at `end` (Q1 and Q3 filings)."""
    doc = xbrl.XbrlDoc(raw)
    eq_owners = doc.instant("EquityAttributableToOwnersOfParent", end)
    eq_total = doc.instant("Equity", end)
    out = {"as_of": end, "segments": [s for s in doc.texts("DescriptionOfReportableSegment")]}
    if eq_owners is None and eq_total is None:
        # banks and insurers: capital + reserves (an insurer's "ShareholdersFunds" tag is unreliable)
        cap = doc.instant("Capital", end)
        if cap is None:
            cap = doc.instant("ShareCapital", end)
        res = doc.instant("ReservesAndSurplus", end)
        if res is not None:
            eq_total = (cap or 0.0) + res
    if bank:
        out.update({"deposits": doc.instant("Deposits", end), "advances": doc.instant("Advances", end),
                    "borrowings_bank": doc.instant("Borrowings", end)})
    eq = eq_owners if eq_owners is not None else eq_total
    if eq is None:
        return None
    bc, bn = doc.instant("BorrowingsCurrent", end), doc.instant("BorrowingsNoncurrent", end)
    funding = None
    if bc is None and bn is None and not bank:
        # a lender's (NBFC) or an insurer's statement: every funding line
        lines = [doc.instant(c, end) for c in ("DebtSecurities", "Borrowings", "Deposits", "SubordinatedLiabilities")]
        if any(v is not None for v in lines):
            funding = sum(v for v in lines if v is not None)
    cfo = doc.durations("CashFlowsFromUsedInOperatingActivities", end)
    months = 12 if 12 in cfo else 6 if 6 in cfo else (max(cfo) if cfo else None)
    profit = None
    if months:
        for concept in ("ProfitLossForPeriod", "ProfitLossForThePeriod"):
            profit = doc.duration(concept, end, months)
            if profit is not None:
                break
    out.update({
        "equity_owners": eq, "equity_total": eq_total if eq_total is not None else eq,
        "borrowings": funding if bc is None and bn is None else (bc or 0.0) + (bn or 0.0),
        "borrowings_current": bc, "borrowings_noncurrent": bn, "borrowings_lines": funding is not None,
        "cash": doc.instant("CashAndCashEquivalents", end), "assets": doc.instant("Assets", end),
        "cfo": cfo.get(months) if months else None, "cfo_months": months,
        "capex": doc.duration("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", end, months)
        if months else None, "profit_period": profit,
        "paid_up": doc.duration("PaidUpValueOfEquityShareCapital", end, 3),
        "face_value": doc.duration("FaceValueOfEquityShareCapital", end, 3),
    })
    return out


def bank_ratios(raw, end):
    """A bank's standalone quarter: gross / net NPA %, CET1 %, ROA (as filed), provisions and PPOP.
    Zeros count as "not reported" (the consolidated filing carries 0 for all of them)."""
    doc = xbrl.XbrlDoc(raw)

    def q(concept):
        # XBRL files a percentage as a fraction (HDFC Bank, Q2 FY27 standalone: PercentageOfGrossNpa 0.0111)
        v = doc.duration(concept, end, 3)
        if v in (None, 0, 0.0):
            return None
        return round(100.0 * v, 2) if abs(v) <= 1 else round(v, 2)
    return {"as_of": end, "gnpa_pct": q("PercentageOfGrossNpa"), "nnpa_pct": q("PercentageOfNpa"),
            "cet1_pct": q("CET1Ratio"),
            "provisions": doc.duration("ProvisionsOtherThanTaxAndContingencies", end, 3),
            "ppop": doc.duration("OperatingProfitBeforeProvisionAndContingencies", end, 3)}


def insurer_ratios(raw, end):
    """An insurer's quarter: solvency ratio (times the required capital) and a general insurer's combined
    ratio (%). Filers use different units (HDFC Life 1.8, ICICI Lombard 0.0275 for 2.75x), so the solvency
    ratio is normalised to "times"."""
    doc = xbrl.XbrlDoc(raw)
    sol = doc.duration("SolvencyRatio", end, 3)
    if sol is None:
        sol = doc.instant("SolvencyRatio", end)
    if sol is not None:
        sol = sol * 100.0 if 0 < sol < 0.1 else sol / 100.0 if sol >= 10 else sol
    comb = doc.duration("CombinedRatio", end, 3)
    if comb is not None:
        comb = comb * 100.0 if comb < 5 else comb
    return {"as_of": end, "solvency": None if not sol else round(sol, 2),
            "combined_ratio_pct": None if not comb else round(comb, 1)}


def _half_year_end(rows):
    """Quarter ends among `rows` that carry a balance sheet (September and March), newest first."""
    return [r["end"] for r in rows if r["end"][5:7] in ("03", "09")]


def _consecutive(rows, n):
    if len(rows) < n:
        return False
    first, last = _dt.date.fromisoformat(rows[n - 1]["end"]), _dt.date.fromisoformat(rows[0]["end"])
    return (last - first).days < 92 * (n - 1) + 10


def _results(fetcher, code, deadline, notes):
    """Consolidated (else standalone) quarters, plus the standalone filings the rubric needs:
    {"basis", "filings", "quarters", "standalone": {end: {...}}}. A bank's latest standalone quarter
    (asset quality) is read alongside; the standalone half-year filing only when the consolidated one
    shows a lending segment (method doc 2.3)."""
    filings = xbrl.filing_lists(fetcher, code, notes)
    if not filings:
        raise xbrl.XbrlError("NSE lists no quarterly results for %s" % code)
    basis, chosen = xbrl.choose(filings, None, wanted=8)

    def standalone_for(ends):
        return [f for f in filings if f["basis"] == "standalone" and f["end"] in ends]
    extras = []
    if basis == "consolidated" and chosen and "BANKING" in (chosen[0].get("xbrl") or "").upper():
        extras = standalone_for([chosen[0]["end"]])
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    try:
        f_main = ex.submit(xbrl.read_filings, fetcher, chosen, notes, 4, deadline)
        f_std = ex.submit(xbrl.read_filings, fetcher, extras, [], 1, deadline) if extras else None
        quarters = f_main.result()
        standalone = f_std.result() if f_std else {}
    finally:
        ex.shutdown(wait=False)
    if not quarters:
        raise xbrl.XbrlError("none of the results XBRL files could be read")
    if basis == "consolidated" and not extras:
        hy = [e for e in sorted(quarters, reverse=True) if e[5:7] in ("03", "09")]
        if hy:
            try:
                segs = xbrl.XbrlDoc(quarters[hy[0]]["raw"]).texts("DescriptionOfReportableSegment")
            except xbrl.XbrlError:
                segs = []
            if any(_LENDER_SEGMENT.match(x) for x in segs) and time.time() < deadline:
                standalone = xbrl.read_filings(fetcher, standalone_for([hy[0]]), [], 1, deadline)
    return {"basis": basis, "filings": filings, "quarters": quarters, "standalone": standalone}


# ---------------------------------------------------------------- the rubric

def _item(items, pillar, key, label, mx, points=None, reason=""):
    items.append({"pillar": pillar, "item": key, "label": label, "points": points, "max": mx, "reason": reason})


def _year_earlier(rows, row):
    target = _dt.date.fromisoformat(row["end"]) - _dt.timedelta(days=365)
    for r in rows:
        if abs((_dt.date.fromisoformat(r["end"]) - target).days) <= 10:
            return r
    return None


def scorecard(kind, rows, *, ttm=None, bs=None, leverage=None, bank=None, valuation=None, sector=None,
              shp=None, lender_note=None, insurer=None):
    """The 100-point rubric over what is present (method doc 2.2 / 2.3). Pure: every input is a dict.

    kind: company | bank | nbfc | insurer. rows: xbrl.analyse() rows, newest first (8 for the full
    growth and margin items). ttm: {"net_income"}. bs: balance_sheet() of the latest half-year (the basis
    of the rows). leverage: {"bs", "row", "basis"} used for net debt, interest cover and cash flow (the
    standalone filing for a company that consolidates a lender; default bs and rows[0]). bank:
    bank_ratios() of the standalone filing. insurer: insurer_ratios(). valuation: {"price", "eps_ttm",
    "pe", "pb"}. sector: {"index", "pe", "pb", "words"}. shp: shareholding().
    Returns {"items", "pillars", "score", "coverage", "earned", "label"}."""
    items = []
    q = rows[0] if rows else {}
    word = {"bank": "Total income", "insurer": "Gross premium"}.get(kind, "Revenue")
    is_bank = kind == "bank"
    # ---------------- growth (30)
    prior = _year_earlier(rows, q) if q else None
    ry = q.get("revenue_yoy")
    if ry is not None:
        _item(items, "growth", "revenue_yoy", "%s growth on a year earlier" % word, 8,
              _band(ry, [20, 10, 5, 0], [8, 6, 4, 2, 0]),
              "%s %s on the same quarter a year earlier (%s: %s vs %s)." % (
                  word, _sign(ry), q["fiscal"], _cr(q.get("revenue")), _cr((prior or {}).get("revenue"))))
    else:
        _item(items, "growth", "revenue_yoy", "%s growth on a year earlier" % word, 8, None,
              "No year-earlier quarter in the filings read.")
    ni, ny = q.get("net_income"), q.get("net_income_yoy")
    if ni is not None and ni <= 0:
        _item(items, "growth", "profit_yoy", "Net profit growth on a year earlier", 8, 0,
              "Net loss of %s in %s." % (_cr(-ni), q["fiscal"]))
    elif ny is not None:
        _item(items, "growth", "profit_yoy", "Net profit growth on a year earlier", 8,
              _band(ny, [25, 12, 5, 0], [8, 6, 4, 2, 0]),
              "Net profit %s on a year earlier (%s vs %s)." % (_sign(ny), _cr(ni), _cr((prior or {}).get("net_income"))))
    else:
        _item(items, "growth", "profit_yoy", "Net profit growth on a year earlier", 8, None,
              "No year-earlier quarter in the filings read.")
    if _consecutive(rows, 8) and all(r.get("revenue") for r in rows[:8]):
        t1, t0 = sum(r["revenue"] for r in rows[:4]), sum(r["revenue"] for r in rows[4:8])
        g = 100.0 * (t1 / t0 - 1)
        _item(items, "growth", "ttm_revenue", "Last 4 quarters vs the 4 before", 7,
              _band(g, [15, 8, 3, 0], [7, 5, 3, 1, 0]),
              "%s of the last 4 quarters %s vs %s in the 4 before (%s)." % (word, _cr(t1), _cr(t0), _sign(g)))
    else:
        _item(items, "growth", "ttm_revenue", "Last 4 quarters vs the 4 before", 7, None,
              "Fewer than 8 consecutive quarters were filed or read.")
    ys = [r.get("net_income_yoy") for r in rows[:4]]
    if len(ys) == 4 and all(y is not None for y in ys):
        k = sum(1 for y in ys if y > 0)
        _item(items, "growth", "consistency", "Quarters with profit growth", 7, {4: 7, 3: 5, 2: 3, 1: 1, 0: 0}[k],
              "%d of the last 4 quarters grew net profit on a year earlier." % k)
    else:
        _item(items, "growth", "consistency", "Quarters with profit growth", 7, None,
              "Fewer than 4 year-on-year comparisons in the filings read.")
    # ---------------- profitability (20)
    om_label = "Operating profit before provisions" if is_bank else "EBITDA margin"
    if kind == "insurer":
        _item(items, "profitability", "margin_history", "%s vs its own history" % om_label, 6, None,
              "Not scored for insurers: their margins depend on reserving, which the XBRL does not show.")
        _item(items, "profitability", "net_margin_yoy", "Net margin vs a year earlier", 4, None,
              "Not scored for insurers.")
    else:
        om = [r.get("operating_margin") for r in rows[:8] if r.get("operating_margin") is not None]
        if q.get("operating_margin") is not None and len(om) >= 5:
            med = statistics.median(om[1:])
            d = om[0] - med
            _item(items, "profitability", "margin_history", "%s vs its own history" % om_label, 6,
                  _band(d, [1, -1, -3], [6, 4, 2, 0]),
                  "%s %.1f%% of %s vs %.1f%%, its median over the previous %d quarters (%s points)." % (
                      "Operating profit before provisions" if is_bank else "EBITDA (excluding other income)",
                      om[0], "total income" if is_bank else "revenue", med, len(om) - 1, _sign(d, 1, "")))
        else:
            _item(items, "profitability", "margin_history", "%s vs its own history" % om_label, 6, None,
                  "Fewer than 5 quarters with the margin.")
        if prior and prior.get("net_margin") is not None and q.get("net_margin") is not None:
            d = q["net_margin"] - prior["net_margin"]
            _item(items, "profitability", "net_margin_yoy", "Net margin vs a year earlier", 4,
                  _band(d, [1, -1], [4, 2, 0]),
                  "Net margin %.1f%% vs %.1f%% a year earlier." % (q["net_margin"], prior["net_margin"]))
        else:
            _item(items, "profitability", "net_margin_yoy", "Net margin vs a year earlier", 4, None,
                  "No year-earlier margin.")
    ttm_ni = (ttm or {}).get("net_income")
    eq = (bs or {}).get("equity_owners")
    roe = None
    roe_max = 7 if is_bank else 10
    if eq and ttm_ni is not None:
        roe = 100.0 * ttm_ni / eq
        pts = 0 if eq <= 0 else _band(roe, [20, 15, 10, 5], [10, 8, 5, 2, 0])
        if is_bank:
            pts = max(0, pts - 3)
        _item(items, "profitability", "roe", "Return on equity", roe_max, pts,
              "ROE %.1f%%: profit of the last 4 quarters %s / equity %s at %s%s." % (
                  roe, _cr(ttm_ni), _cr(eq), bs["as_of"],
                  " (bank bands: 3 points below a company's)" if is_bank else ""))
    else:
        _item(items, "profitability", "roe", "Return on equity", roe_max, None,
              "Equity is in the half-year filings only (September and March) and none was read."
              if not bs else "Fewer than 4 quarters of profit.")
    if is_bank:
        assets = (bs or {}).get("assets")
        if assets and ttm_ni is not None:
            roa = 100.0 * ttm_ni / assets
            _item(items, "profitability", "roa", "Return on assets", 3, _band(roa, [1.5, 1.0, 0.5], [3, 2, 1, 0]),
                  "ROA %.2f%%: profit of the last 4 quarters / assets %s at %s." % (roa, _cr(assets), bs["as_of"]))
        else:
            _item(items, "profitability", "roa", "Return on assets", 3, None, "Assets not read.")
    # ---------------- earnings quality (15) / asset quality (15)
    lev = leverage or {"bs": bs, "row": q, "basis": None}
    lbs, lrow = lev.get("bs"), lev.get("row") or q
    on_std = " (standalone filing: %s)" % lender_note if lev.get("basis") == "standalone" and lender_note else ""
    if is_bank:
        g = (bank or {}).get("gnpa_pct")
        if g is not None:
            _item(items, "asset_quality", "gnpa", "Gross NPA", 8, _band(-g, [-1.5, -3, -5], [8, 5, 2, 0]),
                  "Gross NPA %.2f%% of loans at %s (standalone filing)." % (g, bank["as_of"]))
        else:
            _item(items, "asset_quality", "gnpa", "Gross NPA", 8, None,
                  "Gross NPA was not found: only the bank's standalone filing reports it (the consolidated one "
                  "shows 0).")
    elif kind == "nbfc":
        _item(items, "earnings_quality", "cfo", "Operating cash flow vs profit", 8, None,
              "Not scored for lenders: a growing lender's operating cash flow is negative by design.")
    elif kind == "insurer":
        cr = (insurer or {}).get("combined_ratio_pct")
        if cr is not None:
            _item(items, "earnings_quality", "combined_ratio", "Underwriting (combined ratio)", 8,
                  _band(-cr, [-95, -100, -105, -110], [8, 6, 3, 1, 0]),
                  "Combined ratio %.1f%%: claims and costs %s premiums (%s)." % (
                      cr, "within" if cr <= 100 else "above", insurer["as_of"]))
        else:
            _item(items, "earnings_quality", "combined_ratio", "Underwriting (combined ratio)", 8, None,
                  "No combined ratio in the filing (life insurers do not report one; their value of new "
                  "business is not in the XBRL).")
    else:
        cfo, prof, months = (lbs or {}).get("cfo"), (lbs or {}).get("profit_period"), (lbs or {}).get("cfo_months")
        if cfo is not None and prof is not None and prof > 0:
            ratio = cfo / prof
            _item(items, "earnings_quality", "cfo", "Operating cash flow vs profit", 8,
                  _band(ratio, [1.0, 0.8, 0.5], [8, 6, 3, 0]),
                  "%s operating cash flow %s = %.2f x net profit of %s%s." % (
                      "Half-year" if months == 6 else "%d-month" % months, _cr(cfo), ratio, _cr(prof), on_std))
        elif cfo is not None and prof is not None:
            _item(items, "earnings_quality", "cfo", "Operating cash flow vs profit", 8, None,
                  "Loss-making period: the ratio means nothing.")
        else:
            _item(items, "earnings_quality", "cfo", "Operating cash flow vs profit", 8, None,
                  "The cash-flow statement is in the half-year filings only, and none was read.")
    pillar_q = "asset_quality" if is_bank else "earnings_quality"
    pbt = q.get("pbt")
    if pbt is not None and pbt > 0:
        exc = abs(q.get("exceptional") or 0.0)
        oi = q.get("other_income") or 0.0
        bad = (exc > 0.05 * pbt) + ((oi > 0.25 * pbt) if not is_bank else 0)
        _item(items, pillar_q, "one_offs", "One-off items", 4, {0: 4, 1: 2}.get(bad, 0),
              "Exceptional items %.1f%% of profit before tax%s." % (
                  100.0 * exc / pbt, "" if is_bank else ", other income %.1f%%" % (100.0 * oi / pbt)))
        above = (q.get("net_income") or 0.0) > pbt
        _item(items, pillar_q, "net_vs_pbt", "Net profit not above profit before tax", 3, 0 if above else 3,
              "Net profit is above profit before tax (a tax credit, an associate's profit or discontinued "
              "operations)." if above else "Net profit is below profit before tax, as normal.")
    else:
        _item(items, pillar_q, "one_offs", "One-off items", 4, None, "Loss before tax: not measured.")
        _item(items, pillar_q, "net_vs_pbt", "Net profit not above profit before tax", 3, None,
              "Loss before tax: not measured.")
    # ---------------- balance sheet (15) / capital and credit (15)
    if is_bank:
        b = bank or {}
        n = b.get("nnpa_pct")
        _item(items, "capital", "nnpa", "Net NPA", 5, None if n is None else _band(-n, [-0.5, -1, -2], [5, 3, 1, 0]),
              "Net NPA %.2f%% (standalone filing)." % n if n is not None else
              "Net NPA was not found (only the bank's standalone filing reports it).")
        prov, ppop = b.get("provisions"), b.get("ppop")
        if prov is not None and ppop:
            cc = 100.0 * prov / ppop
            _item(items, "capital", "credit_cost", "Credit cost (provisions / operating profit)", 5,
                  _band(-cc, [-15, -30, -50], [5, 3, 1, 0]),
                  "Provisions %s = %.0f%% of operating profit before provisions (standalone)." % (_cr(prov), cc))
        else:
            _item(items, "capital", "credit_cost", "Credit cost (provisions / operating profit)", 5, None,
                  "Provisions were not found (they are read from the bank's standalone filing).")
        c = b.get("cet1_pct")
        _item(items, "capital", "cet1", "Core capital (CET1)", 5,
              None if c is None else _band(c, [13, 11], [5, 3, 0]),
              "CET1 ratio %.2f%% (standalone filing)." % c if c is not None else
              "CET1 was not found (only the bank's standalone filing reports it).")
    else:
        beq = (lbs or {}).get("equity_owners")
        borrow = (lbs or {}).get("borrowings")
        cash = (lbs or {}).get("cash") or 0.0
        if kind == "nbfc":
            if beq and borrow is not None:
                de = borrow / beq
                _item(items, "balance_sheet", "leverage", "Debt to equity (lender norms)", 10,
                      _band(-de, [-4, -7], [10, 5, 0]),
                      "Borrowings %s = %.2f x equity (a lender's raw material: up to 4 x is normal)." % (_cr(borrow), de))
            else:
                _item(items, "balance_sheet", "leverage", "Debt to equity (lender norms)", 10, None,
                      "Borrowings are in the half-year filings only, and none was read.")
            _item(items, "balance_sheet", "interest_cover", "Interest cover", 5, None,
                  "Not scored for lenders: interest is their cost of goods.")
        elif kind == "insurer":
            sol = (insurer or {}).get("solvency")
            if sol is not None:
                _item(items, "balance_sheet", "solvency", "Solvency ratio", 10,
                      _band(sol, [2.0, 1.75, 1.5], [10, 7, 4, 0]),
                      "Solvency ratio %.2f x the required capital (IRDAI minimum 1.50) at %s." % (sol, insurer["as_of"]))
            else:
                _item(items, "balance_sheet", "solvency", "Solvency ratio", 10, None,
                      "No solvency ratio in the filing.")
            _item(items, "balance_sheet", "interest_cover", "Interest cover", 5, None,
                  "Not scored for insurers: their borrowings are small subordinated debt.")
        else:
            if beq and borrow is not None:
                nd = borrow - cash
                de = nd / beq
                _item(items, "balance_sheet", "leverage", "Net debt to equity", 10,
                      _band(-de, [0, -0.3, -0.7, -1.5], [10, 8, 5, 2, 0]),
                      "Borrowings %s, cash %s: net debt / equity %.2f%s%s." % (
                          _cr(borrow), _cr(cash), de, " (net cash)" if de <= 0 else "", on_std))
            else:
                _item(items, "balance_sheet", "leverage", "Net debt to equity", 10, None,
                      "Borrowings are in the half-year filings only, and none was read." if not lbs else
                      "Borrowings are not tagged in the filing.")
            fc, lpbt = lrow.get("finance_costs"), lrow.get("pbt")
            if fc is not None and lpbt is not None:
                if fc <= 0:
                    _item(items, "balance_sheet", "interest_cover", "Interest cover", 5, 5, "No finance costs.")
                else:
                    cov = (lpbt + fc) / fc
                    _item(items, "balance_sheet", "interest_cover", "Interest cover", 5,
                          _band(cov, [8, 4, 2], [5, 3, 1, 0]),
                          "Profit before interest and tax = %.1f x finance costs (%s)%s." % (
                              cov, lrow.get("fiscal") or "latest quarter", on_std))
            else:
                _item(items, "balance_sheet", "interest_cover", "Interest cover", 5, None,
                      "Finance costs are not tagged in the filing.")
    # ---------------- valuation (10)
    v = valuation or {}
    s = sector or {}
    price, eps = v.get("price"), v.get("eps_ttm")
    if is_bank and v.get("pb") and s.get("pb"):
        rel = v["pb"] / s["pb"]
        pe_txt = ""
        if v.get("pe") and s.get("pe"):
            pe_txt = " P/E %.1f vs %.1f." % (v["pe"], s["pe"])
        _item(items, "valuation", "relative", "P/B vs its sector", 10, _band(-rel, [-0.8, -1.2], [10, 6, 2]),
              "P/B %.2f (%s / book value %s a share) vs %s P/B %.2f (%.2f x).%s" % (
                  v["pb"], _inr(price), _inr(v.get("bvps")), s.get("index"), s["pb"], rel, pe_txt))
    elif price and eps is not None and eps <= 0:
        _item(items, "valuation", "relative", "P/E vs its sector", 10, 0,
              "Loss-making over the last 4 quarters (EPS %s)." % _inr(eps))
    elif price and eps and s.get("pe"):
        pe = price / eps
        rel = pe / s["pe"]
        _item(items, "valuation", "relative", "P/E vs its sector", 10, _band(-rel, [-0.8, -1.2], [10, 6, 2]),
              "P/E %.1f (%s / EPS of the last 4 quarters %s) vs %s P/E %.1f (%.2f x)%s." % (
                  pe, _inr(price), _inr(eps), s.get("index"), s["pe"], rel,
                  "" if s.get("basis") != "size index" else ", %s" % s.get("words")))
    else:
        why = ("no price" if not price else "fewer than 4 quarters of profit or no share count" if eps is None
               else "no sector P/E")
        _item(items, "valuation", "relative", "P/E vs its sector", 10, None, "Not measured: %s." % why)
    # ---------------- ownership (10)
    sh = shp or {}
    if not sh.get("available"):
        for key, label, mx in (("promoter_change", "Promoter holding change", 3), ("pledge", "Promoter pledge", 4),
                               ("institutions_change", "FII + DII holding change", 3)):
            _item(items, "ownership", key, label, mx, None, "Shareholding pattern not available.")
    else:
        prom, dq = sh.get("promoter"), (sh.get("qoq") or {}).get("promoter")
        if prom is not None and prom <= 0:
            _item(items, "ownership", "promoter_change", "Promoter holding change", 3, None,
                  "No promoter group (a widely held company).")
            _item(items, "ownership", "pledge", "Promoter pledge", 4, None, "No promoter group.")
        else:
            if dq is not None:
                pts = 3 if dq > 0.25 else 2 if dq >= -0.25 else 1 if dq >= -1 else 0
                _item(items, "ownership", "promoter_change", "Promoter holding change", 3, pts,
                      "Promoters hold %.2f%% (%s points on the quarter before)." % (prom, _sign(dq, 2, "")))
            else:
                _item(items, "ownership", "promoter_change", "Promoter holding change", 3, None,
                      "Only one quarter of shareholding.")
            pl = sh.get("pledged_pct")
            if pl is not None:
                pts = 4 if pl <= 0 else 3 if pl < 5 else 1 if pl <= 20 else 0
                prev = sh.get("pledged_previous_pct")
                rising = prev is not None and pl > prev + 0.01
                if rising:
                    pts = max(0, pts - 1)
                _item(items, "ownership", "pledge", "Promoter pledge", 4, pts,
                      "No promoter shares are pledged." if pl <= 0 else
                      "%.2f%% of promoter shares are pledged%s." % (pl, ", up from %.2f%%" % prev if rising else ""))
            else:
                _item(items, "ownership", "pledge", "Promoter pledge", 4, None, "Pledge data not available.")
        qq = sh.get("qoq") or {}
        if qq.get("fii") is not None and qq.get("dii") is not None:
            d = qq["fii"] + qq["dii"]
            pts = 3 if d >= 0.5 else 0 if d <= -0.5 else 2
            _item(items, "ownership", "institutions_change", "FII + DII holding change", 3, pts,
                  "Foreign (%s) and domestic institutions (%s) together %s points on the quarter before "
                  "(mutual funds %s)." % (_pct_text(sh.get("fii")), _pct_text(sh.get("dii")), _sign(d, 2, ""),
                                          _sign(qq["mf"], 2, "") if qq.get("mf") is not None else "n/a"))
        else:
            _item(items, "ownership", "institutions_change", "FII + DII holding change", 3, None,
                  "The institutional split is not available for two quarters.")
    # ---------------- totals
    pillars = {}
    for key, name, mx in (BANK_PILLARS if is_bank else PILLARS):
        mine = [i for i in items if i["pillar"] == key]
        have = [i for i in mine if i["points"] is not None]
        pillars[key] = {"label": name, "max": mx, "available": sum(i["max"] for i in have),
                        "points": sum(i["points"] for i in have) if have else None}
    avail = sum(i["max"] for i in items if i["points"] is not None)
    earned = sum(i["points"] for i in items if i["points"] is not None)
    score = int(round(100.0 * earned / avail)) if avail else None
    scored = avail >= 50
    return {"items": items, "pillars": pillars, "earned": earned, "coverage": {"points": avail, "of": 100},
            "score": score if scored else None, "partial_score": score, "scored": scored,
            "label": label_for(score if scored else None)}


def _pct_text(v):
    return "n/a" if v is None else "%.2f%%" % v


# ---------------------------------------------------------------- one company

def _kind(rows, info, name, industry, quarters):
    """company | bank | nbfc | insurer: from the statement NSE received (banking / NBFC / LI / GI XBRL
    names), then the name and the NSE industry (method doc 2.3)."""
    if rows and rows[0].get("bank"):
        return "bank"
    files = " ".join(os.path.basename((r.get("xbrl") or "")).upper() for r in rows[:2])
    if "_LI_" in files or "_GI_" in files:
        return "insurer"
    nm = name or ""
    if _INSURER_NAME.search(nm) or (industry or "").lower() == "insurance":
        return "insurer"
    if "NBFC" in files:
        return "nbfc"
    if industry == "Financial Services" or (not industry and _NBFC_NAME.search(nm)):
        latest = quarters.get(rows[0]["end"]) if rows else None
        vals = (latest or {}).get("parsed", {}).get("values", {}) if latest else {}
        interest = vals.get("InterestEarned") or vals.get("InterestIncome") or vals.get("RevenueFromInterest")
        rev = rows[0].get("revenue") if rows else None
        if (interest and rev and interest >= 0.5 * rev) or _NBFC_NAME.search(nm):
            return "nbfc"
    return "company"


def _lender_inside(bs_cons, bs_std):
    """(True, note) when the consolidated accounts carry a lending arm (method doc 2.3): a finance-like
    reportable segment and consolidated borrowings well above the listed company's own."""
    if not bs_cons:
        return False, None
    segs = [s for s in bs_cons.get("segments") or [] if _LENDER_SEGMENT.match(s)]
    if not segs:
        return False, None
    cb = bs_cons.get("borrowings") or 0.0
    ceq = bs_cons.get("equity_owners") or 0.0
    cnet = (cb - (bs_cons.get("cash") or 0.0)) / ceq if ceq else None
    if bs_std is None:
        return None, segs[0]
    sb = bs_std.get("borrowings") or 0.0
    if cnet is not None and cnet >= 0.3 and cb >= 2.0 * max(sb, 1.0):
        return True, segs[0]
    return False, segs[0]


def _price(sym, price, now):
    """The last price: the `price` argument, else the latest daily close from the data layer (cached
    bars; Moneycontrol, then the NSE bhavcopy), else a delayed quote."""
    if price:
        return {"last": float(price), "as_of": None, "provider": "given"}
    from nsetrader import data  # the existing data layer (bars stay there)
    try:
        s = data.get_series(sym, "1d", 30)
        if len(s):
            i = len(s) - 1
            return {"last": s.c[i], "as_of": s.date(i).isoformat(), "provider": s.provider,
                    "complete": bool(s.last_bar_complete)}
    except Exception:  # fall through to a quote
        pass
    q = data.quote(sym)
    return {"last": q["price"], "as_of": q.get("time"), "provider": q.get("provider")}


def _unavailable(symbol, reason, **extra):
    out = {"available": False, "reason": reason, "symbol": symbol, "score": None, "label": label_for(None),
           "coverage": {"points": 0, "of": 100}, "quarters": [], "ttm": {}, "valuation": {},
           "shareholding": {"available": False, "reason": reason}, "rubric": [], "reasons": [], "warnings": [],
           "links": [], "note": NOTE, "source": SOURCE}
    out.update(extra)
    return out


def fundamentals(symbol, *, now=None, timeout=60, price=None):
    """The fundamentals block of analyze() (DESIGN 10.3). `price` (rupees) skips the quote lookup; `now`
    (datetime, date or 'YYYY-MM-DD HH:MM' IST) sets the dividend window and the dates. Never raises for a
    data problem: {"available": False, "reason": ...} when nothing could be read."""
    t0 = time.time()
    try:
        sym = symbols.normalize(symbol)
    except ValueError as exc:
        return _unavailable(symbol, str(exc))
    try:
        return _fundamentals(sym, _now(now), timeout, price, t0)
    except Exception as exc:  # the pillar never takes the page down
        return _unavailable(sym, "Fundamentals could not be built (%s)." % _plain_error(exc),
                            timings_s={"total": round(time.time() - t0, 2)})


def _fundamentals(sym, now, timeout, price, t0):
    code = symbols.nse_code(sym)
    info = symbols.info(sym) or {}
    deadline = t0 + max(2.0, float(timeout))
    per_call = max(5.0, min(30.0, float(timeout) / 2))
    fetcher = xbrl.Fetcher(pause=0)
    notes, warnings, timings = [], [], {}
    tlock = threading.Lock()

    def timed(name, fn, *a):
        s = time.time()
        try:
            return fn(*a), None
        except Exception as exc:  # each part fails soft
            return None, exc
        finally:
            with tlock:  # a part that timed out may still finish while the result is built
                timings[name] = round(time.time() - s, 2)

    def timings_now():
        with tlock:
            return dict(timings, total=round(time.time() - t0, 2))
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=5)
    try:
        jobs = {
            "results": pool.submit(timed, "results", _results, fetcher, code, deadline, notes),
            "shareholding": pool.submit(timed, "shareholding", lambda: shareholding(sym, now=now, timeout=per_call)),
            "dividends": pool.submit(timed, "dividends", _corporate_actions, code, now.date(), per_call),
            "sector": pool.submit(timed, "sector", _sector_table, now, per_call),
            "price": pool.submit(timed, "price", _price, sym, price, now),
        }
        concurrent.futures.wait(list(jobs.values()), timeout=max(0.0, deadline - time.time()))
        got = {}
        for k, fut in jobs.items():
            if fut.done():
                got[k] = fut.result()
            else:
                got[k] = (None, TimeoutError("no answer within %d s" % int(timeout)))
    finally:
        pool.shutdown(wait=False)
    res, res_err = got["results"]
    shp, shp_err = got["shareholding"]
    ca_rows, ca_err = got["dividends"]
    table_src, sec_err = got["sector"]
    px, px_err = got["price"]
    if shp is None:
        shp = {"available": False, "reason": "Shareholding could not be read (%s)." % _plain_error(shp_err)}
    parts = {"results": "ok" if res else "error: %s" % _plain_error(res_err),
             "shareholding": "ok" if shp.get("available") else "error: %s" % shp.get("reason"),
             "dividends": "ok" if ca_rows is not None else "error: %s" % _plain_error(ca_err),
             "sector": "ok" if table_src else "error: %s" % _plain_error(sec_err),
             "price": "ok" if px else "error: %s" % _plain_error(px_err)}
    sa, sa_err = None, None
    if res is None:
        # NSE's API refused (HTTP 403 for every automated request since 2026-12-03): the owner's chosen fallback
        from nsetrader import saresults
        if saresults.enabled() and time.time() < deadline - 2:
            try:
                sa = saresults.fetch(code, timeout=min(20.0, max(3.0, deadline - time.time())))
                parts["results"] = "stockanalysis (NSE: %s)" % _plain_error(res_err)
            except Exception as exc:  # noqa: BLE001 - the pillar still reports what failed
                sa_err = exc
    if res is None and sa is None and not shp.get("available"):
        why = "NSE results filings could not be read (%s)" % _plain_error(res_err)
        if sa_err is not None:
            why += "; StockAnalysis could not be read either (%s)" % _plain_error(sa_err)
        return _unavailable(sym, why + ".", name=info.get("name"), parts=parts, timings_s=timings_now())
    last = px["last"] if px else None
    name = info.get("name") or (res and next(iter(res["quarters"].values()))["parsed"].get("name")) or code
    rows, quarters, basis = [], {}, None
    if res:
        quarters, basis = res["quarters"], res["basis"]
        analysed = xbrl.analyse(quarters, rows_wanted=8, name=name, basis=basis)
        rows = analysed["rows"]
        for r in rows:
            r["finance_costs"] = quarters[r["end"]]["numbers"].get("finance_costs")
            vals = quarters[r["end"]]["parsed"]["values"]
            r["total_profit"] = vals.get("ProfitLossForPeriod", vals.get("ProfitLossForThePeriod"))
            if r.get("bank") and r.get("exceptional") is None:
                r["exceptional"] = quarters[r["end"]]["parsed"]["values"].get("ExceptionalItems")
        notes_due = _due(rows, now.date())
        if notes_due:
            warnings.append(notes_due)
    elif sa:
        rows, basis = sa["rows"][:8], "consolidated"
        warnings.append("%s, so the quarterly results are S&P Global's standardised figures from StockAnalysis, not "
                        "the company's own filing: return on equity, debt / equity and cash flow are left out."
                        % _plain_error(res_err))
    else:
        warnings.append("Results filings could not be read (%s); only the shareholding is shown." %
                        _plain_error(res_err))
    industry = info.get("industry")
    if not industry:
        try:
            industry = _nifty_list("ind_niftytotalmarket_list.csv", timeout=per_call).get(code)
        except Exception:
            industry = None
    kind = _kind(rows, info, name, industry, quarters) if rows else "company"
    # ---- balance sheet (latest half-year) on the basis of the rows, and the standalone one (NSE's XBRL only)
    bs = bs_std = bank = None
    if rows and res:
        for end in _half_year_end(rows):
            bs = balance_sheet(quarters[end]["raw"], end, bank=kind == "bank")
            if bs:
                break
        std = res.get("standalone") or {}
        if bs and bs["as_of"] in std:
            bs_std = balance_sheet(std[bs["as_of"]]["raw"], bs["as_of"], bank=kind == "bank")
            if bs_std is not None:
                bs_std["numbers"] = std[bs["as_of"]]["numbers"]
                bs_std["fiscal"] = xbrl.fiscal_label(bs["as_of"])
        if kind == "bank":
            latest_std = std.get(rows[0]["end"])
            if latest_std:
                bank = bank_ratios(latest_std["raw"], rows[0]["end"])
            elif basis == "standalone":
                bank = bank_ratios(quarters[rows[0]["end"]]["raw"], rows[0]["end"])
            if not bank or bank.get("gnpa_pct") is None:
                warnings.append("Gross and net NPA, CET1 and credit cost come from the bank's standalone filing, "
                                "which could not be read: those items are left out.")
        if not bs:
            warnings.append("No half-year balance sheet among the filings read: ROE, book value and debt are "
                            "left out.")
    insurer = None
    if rows and res and kind == "insurer":
        insurer = insurer_ratios(quarters[rows[0]["end"]]["raw"], rows[0]["end"])
    # ---- TTM, shares, EPS, valuation
    ttm = {}
    if _consecutive(rows, 4) and all(r.get("net_income") is not None for r in rows[:4]):
        ttm["net_income"] = sum(r["net_income"] for r in rows[:4])
        if all(r.get("revenue") is not None for r in rows[:4]):
            ttm["revenue"] = sum(r["revenue"] for r in rows[:4])
        if all(r.get("pbt") is not None for r in rows[:4]):
            ttm["pbt"] = sum(r["pbt"] for r in rows[:4])
        if all(r.get("finance_costs") is not None for r in rows[:4]):
            ttm["finance_costs"] = sum(r["finance_costs"] for r in rows[:4])
        if all(r.get("total_profit") is not None for r in rows[:4]):
            ttm["total_profit"] = sum(r["total_profit"] for r in rows[:4])
        if all(r.get("eps_diluted") is not None for r in rows[:4]):
            ttm["eps_filed_sum"] = round(sum(r["eps_diluted"] for r in rows[:4]), 2)
            ttm["eps_filed_comparable"] = _same_share_count(rows[:4], quarters) if res else True
        ttm["quarters"] = [r["fiscal"] for r in rows[:4]]
    elif rows:
        warnings.append("Fewer than 4 consecutive quarters were read: no trailing-twelve-month figures.")
    shares, shares_src, shares_as_of = None, None, None
    if shp.get("available") and shp.get("total_shares"):
        shares, shares_src = float(shp["total_shares"]), "shareholding pattern %s" % shp["as_of"]
        shares_as_of = shp["as_of"]
    elif sa and sa.get("shares"):
        shares = sa["shares"]
        shares_src = "net income / diluted EPS (%s, S&P Global)" % rows[0]["fiscal"]
        shares_as_of = rows[0]["end"]
    elif rows and res:
        top = quarters[rows[0]["end"]]["parsed"]["values"]
        pu, fv = top.get("PaidUpValueOfEquityShareCapital"), top.get("FaceValueOfEquityShareCapital")
        if pu and fv:
            shares, shares_src = pu / fv, "paid-up capital / face value (%s)" % rows[0]["fiscal"]
            shares_as_of = rows[0]["end"]
    divs = None
    if ca_rows is not None:
        divs = parse_dividends(ca_rows, now.date(), last)
        # a bonus or split after the date of the share count changes today's count (prices are adjusted)
        if shares and shares_as_of:
            for r in ca_rows:
                d = xbrl.nse_date(r.get("exDate"))
                subj = " ".join(str(r.get("subject") or "").split())
                if not d or not (shares_as_of < d.date().isoformat() <= now.date().isoformat()):
                    continue
                b, s = _BONUS_RE.search(subj), _SPLIT_RE.search(subj)
                f = None
                if b and int(b.group(2)):
                    f = (int(b.group(1)) + int(b.group(2))) / float(int(b.group(2)))
                elif s:
                    try:
                        f = float(s.group(1).rstrip(".")) / float(s.group(2).rstrip("."))
                    except (ValueError, ZeroDivisionError):
                        f = None
                if f and f > 1:
                    shares *= f
                    shares_src += ", x%g for %s (ex %s)" % (f, subj, d.date().isoformat())
    eps = None
    eps_block = {}
    if shares and ttm.get("net_income") is not None:
        eps = ttm["net_income"] / shares
        eps_block = {"ttm": round(eps, 2), "method": "profit of the last 4 quarters attributable to owners / "
                     "shares outstanding", "shares": int(round(shares)), "shares_source": shares_src,
                     "filed_sum": ttm.get("eps_filed_sum"), "gap_pct": None, "flag": False}
        fs = ttm.get("eps_filed_sum")
        if fs:
            gap = 100.0 * (fs - eps) / abs(eps) if eps else None
            eps_block["gap_pct"] = None if gap is None else round(gap, 1)
            if not ttm.get("eps_filed_comparable"):
                eps_block["note"] = ("The four filed EPS straddle a bonus issue or split, so their sum is not "
                                     "comparable; this page divides profit by today's shares.")
            elif gap is not None and abs(gap) > 5:
                eps_block["flag"] = True
                why = _eps_gap_reason(ttm, shares, fs)
                warnings.append("EPS: profit of the last 4 quarters / %s shares gives %s; the four filed diluted "
                                "EPS add up to %s (%s apart). %s This page uses the first." % (
                                    market.format_indian(shares / CRORE, 2) + " crore", _inr(eps), _inr(fs),
                                    "%.1f%%" % abs(gap), why))
    sector = {"index": None, "pe": None, "pb": None}
    if table_src:
        table, sec_source = table_src
        sector = _sector(code, info, industry, kind, name, shp.get("psu"), table, per_call)
        sector["source"] = sec_source
        if sector.get("basis") == "size index":
            warnings.append("%s, so the P/E is compared with %s, %s." % (
                "Its industry (%s) has no sectoral index" % industry if industry else
                "NSE's index lists give no industry for it", sector["index"], sector["words"]))
    else:
        warnings.append("Sector P/E could not be read (%s)." % _plain_error(sec_err))
    eq = (bs or {}).get("equity_owners")
    val = {"price": last, "price_as_of": px.get("as_of") if px else None,
           "price_provider": px.get("provider") if px else None,
           "eps_ttm": eps_block.get("ttm"), "eps_filed_sum": ttm.get("eps_filed_sum"),
           "pe": round(last / eps, 2) if last and eps and eps > 0 else None,
           "bvps": round(eq / shares, 2) if eq and shares else None,
           "roe_pct": round(100.0 * ttm["net_income"] / eq, 1) if eq and ttm.get("net_income") is not None else None,
           "de": None, "net_de": None, "mcap_cr": round(last * shares / CRORE) if last and shares else None,
           "div_yield_pct": (divs or {}).get("yield_pct"),
           "div_yield_incl_special_pct": (divs or {}).get("yield_incl_special_pct"),
           "dividend_ps_12m": (divs or {}).get("regular_ps"), "special_dividend_ps_12m": (divs or {}).get("special_ps"),
           "sector_index": sector.get("index"), "sector_pe": sector.get("pe"), "sector_pb": sector.get("pb"),
           "sector_basis": sector.get("basis"), "balance_sheet_as_of": (bs or {}).get("as_of"),
           "shares": eps_block.get("shares") or (int(round(shares)) if shares else None), "roce_pct": None}
    if val["bvps"] and last:
        val["pb"] = round(last / val["bvps"], 2)
    else:
        val["pb"] = None
    if val["pe"] and sector.get("pe"):
        val["pe_vs_sector"] = round(val["pe"] / sector["pe"], 2)
    if bs and kind != "bank" and eq and bs.get("borrowings") is not None:
        val["de"] = round(bs["borrowings"] / eq, 2)
        val["net_de"] = round((bs["borrowings"] - (bs.get("cash") or 0.0)) / eq, 2)
        cap = (bs.get("equity_total") or eq) + bs["borrowings"]
        if ttm.get("pbt") is not None and ttm.get("finance_costs") is not None and cap > 0:
            val["roce_pct"] = round(100.0 * (ttm["pbt"] + ttm["finance_costs"]) / cap, 1)
    # ---- lender inside? (score leverage and cash flow on the standalone filing)
    leverage, lender_note = None, None
    if kind == "company" and bs:
        inside, seg = _lender_inside(bs, bs_std)
        if inside:
            lender_note = "the consolidated accounts include a lending arm (segment \"%s\")" % seg
            std_row = dict(bs_std["numbers"])
            std_row["fiscal"] = bs_std["fiscal"]
            leverage = {"bs": bs_std, "row": std_row, "basis": "standalone"}
            sb = bs_std.get("borrowings") or 0.0
            warnings.append("Leverage and cash flow are scored on the standalone filing: the consolidated "
                            "accounts include a lending arm (segment \"%s\"), whose borrowings (%s of %s "
                            "group borrowings) are its raw material, not the main business's debt." % (
                                seg, _cr((bs.get("borrowings") or 0.0) - sb), _cr(bs.get("borrowings"))))
            if bs_std.get("equity_owners") and bs_std.get("borrowings") is not None:
                val["de_standalone"] = round(bs_std["borrowings"] / bs_std["equity_owners"], 2)
        elif inside is None:
            warnings.append("The consolidated accounts include a lending arm (segment \"%s\") and the standalone "
                            "filing could not be read, so leverage and cash flow are scored on the group, "
                            "lender included." % seg)
    financial = kind != "company" or industry == "Financial Services"
    if sa and financial:
        # a bank, lender or insurer is scored on NSE's filings (NPAs, capital, solvency); revenue growth and margins
        # would score it like a manufacturer, so there is no score until NSE answers again
        card = {"score": None, "partial_score": None, "scored": False, "label": "Not scored while NSE is blocked",
                "coverage": {"points": 0, "of": 100}, "pillars": [], "items": []}
        warnings.append("Banks, lenders and insurers are scored on NSE's filings (NPAs, capital, solvency), which "
                        "NSE now refuses: the quarterly figures are shown without a score.")
    else:
        card = scorecard(kind, rows, ttm=ttm, bs=bs, leverage=leverage, bank=bank, valuation=val, sector=sector,
                         shp=shp, lender_note=lender_note, insurer=insurer)
    if not card["scored"] and not (sa and financial):
        warnings.append("Not enough filed data for a fundamental score (%d of 100 points could be measured; "
                        "50 are needed)." % card["coverage"]["points"])
    if kind == "insurer":
        warnings.append("Insurers: the value of new business and embedded value are not in NSE's XBRL, so the "
                        "score covers growth, return on equity, solvency%s, valuation and ownership." % (
                            ", the combined ratio" if (insurer or {}).get("combined_ratio_pct") else ""))
    warnings.extend(shp.get("warnings") or [])
    for n in notes:
        if "older results list" not in n:
            warnings.append("Results: %s." % n.rstrip("."))
    quarters_out = [_quarter_out(r) for r in rows]
    links = []
    if sa and not res:
        links.append({"label": "Quarterly results (StockAnalysis, S&P Global data)", "url": sa["url"]})
    if rows and res:
        links.append({"label": "%s results (XBRL, %s)" % (rows[0]["fiscal"], rows[0]["basis"]), "url": rows[0]["url"]})
        if bs and bs["as_of"] != rows[0]["end"]:
            hy = next((r for r in rows if r["end"] == bs["as_of"]), None)
            if hy:
                links.append({"label": "%s results with the balance sheet (XBRL)" % hy["fiscal"], "url": hy["url"]})
    if shp.get("available") and shp.get("url"):
        links.append({"label": "Shareholding pattern %s (XBRL)" % shp["as_of"], "url": shp["url"]})
    links.append({"label": "NSE quote and filings", "url": QUOTE_PAGE % urllib.parse.quote(code, safe="-")})
    shp_out = {k: v for k, v in shp.items() if k != "warnings"}
    out = {
        "available": True, "reason": None if res else (
            "%s; quarterly results from StockAnalysis (S&P Global data) instead." % _plain_error(res_err) if sa
            else parts["results"]), "symbol": sym, "name": name, "results_source": "nse" if res else (
            "stockanalysis" if sa else None),
        "industry": industry, "kind": kind, "basis": basis, "as_of": rows[0]["end"] if rows else None,
        "score": card["score"], "partial_score": card["partial_score"], "label": card["label"],
        "coverage": card["coverage"], "pillars": card["pillars"], "rubric": card["items"],
        "quarters": quarters_out,
        "ttm": {"revenue_cr": _r(ttm["revenue"] / CRORE, 0) if ttm.get("revenue") is not None else None,
                "net_profit_cr": _r(ttm["net_income"] / CRORE, 0) if ttm.get("net_income") is not None else None,
                "eps": eps_block.get("ttm"), "eps_filed_sum": ttm.get("eps_filed_sum"),
                "quarters": ttm.get("quarters", [])},
        "eps": eps_block, "valuation": val, "sector": sector,
        "balance_sheet": _bs_out(bs, bs_std, kind),
        "bank": bank, "insurer": insurer, "dividends": divs, "shareholding": shp_out,
        "reasons": [i["reason"] for i in card["items"] if i["points"] is not None],
        "missing": [{"item": i["label"], "why": i["reason"]} for i in card["items"] if i["points"] is None],
        "warnings": _dedupe(warnings), "links": links, "parts": parts,
        "note": NOTE_SA if (sa and not res) else NOTE, "source": SOURCE_SA if (sa and not res) else SOURCE,
        "generated_at": now.replace(microsecond=0).isoformat(),
        "timings_s": timings_now(),
    }
    return out


def _same_share_count(rows, quarters):
    """True when the filed share capital (paid-up / face value) is the same in every row's filing (within
    15%): no bonus issue or split, so the filed EPS can be added up."""
    counts = []
    for r in rows:
        v = quarters[r["end"]]["parsed"]["values"]
        pu, fv = v.get("PaidUpValueOfEquityShareCapital"), v.get("FaceValueOfEquityShareCapital")
        if pu and fv:
            counts.append(pu / fv)
    if len(counts) < 2:
        return not any(r.get("share_change") for r in rows)
    return max(counts) / min(counts) <= 1.15


def _eps_gap_reason(ttm, shares, filed_sum):
    """Plain words for why the filed EPS and profit / shares disagree (research doc 3.1: M&M, DIXON)."""
    if not filed_sum or filed_sum <= 0:
        return ""
    implied = ttm["net_income"] / filed_sum
    text = "The filed EPS implies about %s crore shares against %s crore outstanding." % (
        market.format_indian(implied / CRORE, 2), market.format_indian(shares / CRORE, 2))
    tp = ttm.get("total_profit")
    whole = tp / shares if tp and shares else None
    if whole and abs(tp - ttm["net_income"]) / abs(tp) > 0.02 and abs(whole - filed_sum) / filed_sum < 0.03:
        text += (" It is close to the group's whole profit including minority interest per share (%s), so the "
                 "filing may have used that; leaving out shares held by the company's own trusts (treasury "
                 "shares) is the other usual reason." % _inr(whole))
    else:
        text += " The usual reason is that shares held by the company's own trusts (treasury shares) are left out."
    return text


def _quarter_out(r):
    def cr(v):
        return None if v is None else round(v / CRORE, 2)
    return {"period": r["fiscal"], "end": r["end"], "basis": r["basis"], "revenue_cr": cr(r["revenue"]),
            "ebitda_cr": cr(r["operating_income"]), "operating_basis": r["operating_basis"],
            "pbt_cr": cr(r["pbt"]), "net_profit_cr": cr(r["net_income"]), "eps": r["eps_diluted"],
            "rev_yoy_pct": r["revenue_yoy"], "profit_yoy_pct": r["net_income_yoy"], "eps_yoy_pct": r["eps_yoy"],
            "ebitda_margin_pct": r["operating_margin"], "net_margin_pct": r["net_margin"],
            "nii_cr": cr(r.get("net_interest_income")), "eps_comparable": r["eps_comparable"],
            "share_change": r["share_change"], "filed": r["filed"], "audited": r["audited"], "url": r["url"]}


def _bs_out(bs, bs_std, kind):
    if not bs:
        return None

    def cr(v):
        return None if v is None else round(v / CRORE, 0)
    out = {"as_of": bs["as_of"], "equity_cr": cr(bs.get("equity_owners")), "borrowings_cr": cr(bs.get("borrowings")),
           "cash_cr": cr(bs.get("cash")), "assets_cr": cr(bs.get("assets")), "cfo_cr": cr(bs.get("cfo")),
           "cfo_months": bs.get("cfo_months"), "capex_cr": cr(bs.get("capex")), "segments": bs.get("segments")}
    if kind == "bank":
        out.update({"deposits_cr": cr(bs.get("deposits")), "advances_cr": cr(bs.get("advances"))})
    if bs_std:
        out["standalone"] = {"equity_cr": cr(bs_std.get("equity_owners")), "borrowings_cr": cr(bs_std.get("borrowings")),
                             "cash_cr": cr(bs_std.get("cash")), "cfo_cr": cr(bs_std.get("cfo")),
                             "cfo_months": bs_std.get("cfo_months")}
    return out


def _due(rows, today):
    """SEBI LODR Reg. 33: results within 45 days of the quarter end, 60 for the March quarter."""
    if not rows:
        return None
    last = _dt.date.fromisoformat(rows[0]["end"])
    y, m = last.year, last.month + 3
    if m > 12:
        y, m = y + 1, m - 12
    nxt = _dt.date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1) - _dt.timedelta(days=1)
    due = nxt + _dt.timedelta(days=60 if nxt.month == 3 else 45)
    if today > due:
        return ("Results for the quarter ending %s were due by %s and none are on NSE yet: these numbers may be "
                "stale." % (nxt.isoformat(), due.isoformat()))
    return None


def _dedupe(lines):
    seen, out = set(), []
    for l in lines:
        if l and l not in seen:
            seen.add(l)
            out.append(l)
    return out


def main(argv=None):
    """python3 -m nsetrader.fundamentals SYMBOL [--price 1351] [--json]: a quick look (or a live check)."""
    import argparse
    ap = argparse.ArgumentParser(description="Fundamentals of one NSE stock from its NSE filings.")
    ap.add_argument("symbol")
    ap.add_argument("--price", type=float)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    f = fundamentals(a.symbol, price=a.price, timeout=a.timeout)
    if a.json:
        print(json.dumps(f, indent=1, ensure_ascii=False, default=str))
        return 0 if f.get("available") else 1
    if not f.get("available"):
        print("%s: fundamentals unavailable: %s" % (a.symbol, f.get("reason")))
        return 1
    v = f["valuation"]
    print("%s (%s, %s, %s basis): score %s/100 (%s) on %d of 100 points" % (
        f["name"], f["symbol"], f["kind"], f["basis"], f["score"] if f["score"] is not None else "-", f["label"],
        f["coverage"]["points"]))
    print("  price %s  EPS TTM %s  P/E %s  P/B %s  BVPS %s  ROE %s%%  D/E %s  mcap %s crore  yield %s%%  vs %s P/E %s" % (
        _inr(v["price"]), _inr(v["eps_ttm"]), v["pe"], v["pb"], _inr(v["bvps"]), v["roe_pct"], v["de"],
        market.format_indian(v["mcap_cr"], 0) if v["mcap_cr"] else "-", v["div_yield_pct"], v["sector_index"],
        v["sector_pe"]))
    for i in f["rubric"]:
        print("  %-17s %-44s %5s/%-2d %s" % (i["pillar"], i["label"], "-" if i["points"] is None else i["points"],
                                            i["max"], i["reason"]))
    sh = f["shareholding"]
    if sh.get("available"):
        print("  shareholding %s: promoter %s, FII %s, DII %s, MF %s, retail %s, pledged %s, QoQ %s" % (
            sh["as_of"], sh["promoter"], sh["fii"], sh["dii"], sh["mf"], sh["retail"], sh["pledged_pct"], sh["qoq"]))
    for w in f["warnings"]:
        print("  ! " + w)
    print("  timings %s" % f["timings_s"])
    print("Numbers as filed with NSE. Not investment advice.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
