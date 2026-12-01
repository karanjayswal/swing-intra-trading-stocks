"""Fundamentals screen for nsetrader.us from SEC XBRL company facts, as trader-skill's trader-analyst
and trader-screener do it.

Ported from trader-skill (https://github.com/Jakeschincariol/trader-skill, MIT, (c) 2026 Jake
Schincariol; see nsetrader/us/LICENSE-trader-skill.txt): the concept lists, periods(), quarterly()
(Q4 derived as the 10-K year minus its three quarters), series() and the same-quarter-a-year-earlier
match of trader-analyst/facts.py, and the screener's rule that a missing number stays missing.

Source: https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json (verified 200 on 2026-12-01 with
the declared User-Agent; Apple's is ~3.9 MB, so only the picks are read, and the small derived
summary is what gets cached, for 24 hours).

    metrics(companyfacts, financial=False) -> dict       latest quarter, TTM, growth, margins, debt to equity
    score(m, price=None) -> dict         {"score": 0-100 | None, "coverage": 0-1, "checks": [...], "text"}
    for_cik(cik, source=None, price=None, financial=False) -> dict   fetch (or cache) + metrics + score

Score: six checks, each 0..1 and weighted; the score is the weighted mean of the checks that have
data, and coverage is the share of the weight that had data (banks have no operating margin; a missing
check is never filled in). Revenue growth YoY (0% -> 0, 20%+ -> 1, weight 2), diluted EPS growth YoY
(same scale, 1), TTM net margin (0% -> 0, 25%+ -> 1, 1), TTM operating margin (0% -> 0, 30%+ -> 1, 1),
debt to equity (2.0+ -> 0, 0.3 or less -> 1, 1; skipped for banks and insurers, where debt is the
business), positive TTM EPS (1). It describes reported numbers; it is not a valuation and never
changes a probability.
"""

import datetime as _dt
import json

from nsetrader import net
from nsetrader.us.sources import Source, sec_headers

__all__ = ["metrics", "score", "for_cik", "FACTS_URL", "CONCEPTS", "FundamentalsError"]

FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json"
CACHE_S = 24 * 3600

CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenuesNetOfInterestExpense", "RevenueFromContractWithCustomerIncludingAssessedTax",
                "SalesRevenueNet", "SalesRevenueGoodsNet", "SalesRevenueServicesNet"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
}
DEBT = ["LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"]
DEBT_CURRENT = ["LongTermDebtCurrent", "DebtCurrent"]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]


class FundamentalsError(Exception):
    pass


def _date(s):
    return _dt.date.fromisoformat(s)


def _facts_for(cf, concept, unit_hint=None):
    node = cf.get("facts", {}).get("us-gaap", {}).get(concept)
    if not node:
        return []
    units = node.get("units", {})
    unit = unit_hint if unit_hint in units else next(iter(units), None)
    return units.get(unit, []) if unit else []


def _periods(facts):
    """{(start, end): fact} for duration facts from 10-Q/10-K; the latest filing wins (restatements)."""
    latest = {}
    for f in facts:
        if "start" not in f or f.get("form", "").split("/")[0] not in ("10-Q", "10-K", "20-F", "40-F"):
            continue
        key = (f["start"], f["end"])
        stamp = (f.get("filed", ""), f.get("accn", ""))
        if key not in latest or stamp > (latest[key].get("filed", ""), latest[key].get("accn", "")):
            latest[key] = f
    return latest


def _quarterly(facts):
    per = _periods(facts)
    q, years = {}, []
    for (start, end), f in per.items():
        days = (_date(end) - _date(start)).days
        if 80 <= days <= 100:
            q[end] = {"value": f["val"], "start": start, "end": end, "derived": False, "filed": f.get("filed"),
                      "form": f.get("form")}
        elif 350 <= days <= 380:
            years.append((start, end, f))
    for start, end, f in years:
        if end in q:
            continue
        inside = sorted((v for v in q.values() if v["start"] >= start and v["end"] < end), key=lambda v: v["end"])
        if len(inside) != 3:
            continue
        q[end] = {"value": f["val"] - sum(v["value"] for v in inside),
                  "start": (_date(inside[-1]["end"]) + _dt.timedelta(days=1)).isoformat(), "end": end,
                  "derived": True, "filed": f.get("filed"), "form": f.get("form")}
    return q


def _series(cf, key):
    unit = "USD/shares" if key == "eps_diluted" else "USD"
    merged = {}
    for concept in CONCEPTS[key]:
        for end, v in _quarterly(_facts_for(cf, concept, unit)).items():
            merged.setdefault(end, dict(v, concept=concept))
    return merged


def _yoy(series, end, days=365, slack=10):
    target = _date(end) - _dt.timedelta(days=days)
    best = None
    for e in series:
        gap = abs((_date(e) - target).days)
        if gap <= slack and (best is None or gap < best[0]):
            best = (gap, e)
    return series[best[1]]["value"] if best else None


def _pct(a, b):
    if a is None or b in (None, 0):
        return None
    return round(100.0 * (a - b) / abs(b), 1)


def _ttm(series):
    last4 = sorted(series)[-4:]
    if len(last4) == 4 and (_date(last4[-1]) - _date(last4[0])).days < 300:
        return sum(series[e]["value"] for e in last4), last4[-1]
    return None, None


def _instant(cf, concepts):
    """The latest instant value (balance sheet) among concepts, with its date."""
    best = None
    for c in concepts:
        for f in _facts_for(cf, c, "USD"):
            if "start" in f or f.get("form", "").split("/")[0] not in ("10-Q", "10-K", "20-F", "40-F"):
                continue
            stamp = (f.get("end", ""), f.get("filed", ""))
            if best is None or stamp > best[0]:
                best = (stamp, f["val"], f.get("end"))
        if best:
            break
    return (best[1], best[2]) if best else (None, None)


def metrics(cf, financial=False):
    s = {k: _series(cf, k) for k in CONCEPTS}
    rev, ni, oi, eps = s["revenue"], s["net_income"], s["operating_income"], s["eps_diluted"]
    if not rev and not ni:
        raise FundamentalsError("no quarterly revenue or net income in the XBRL facts")
    latest = max(set(rev) | set(ni))
    r_now = rev.get(latest, {}).get("value")
    e_now = eps.get(latest, {}).get("value")
    rev_ttm, _ = _ttm(rev)
    ni_ttm, _ = _ttm(ni)
    oi_ttm, _ = _ttm(oi)
    eps_ttm, _ = _ttm(eps)
    debt, debt_date = _instant(cf, DEBT)
    debt_cur, _ = _instant(cf, DEBT_CURRENT)
    eq, eq_date = _instant(cf, EQUITY)
    total_debt = (debt or 0) + (debt_cur or 0) if (debt is not None or debt_cur is not None) else None
    base = rev.get(latest) or ni.get(latest) or {}
    return {
        "entity": cf.get("entityName"), "cik": str(cf.get("cik", "")).zfill(10),
        "period_end": latest, "filed": base.get("filed"), "form": base.get("form"),
        "derived_quarter": bool(base.get("derived")),
        "revenue_q": r_now, "revenue_growth_yoy": _pct(r_now, _yoy(rev, latest)),
        "eps_q": round(e_now, 2) if e_now is not None else None, "eps_growth_yoy": _pct(e_now, _yoy(eps, latest)),
        "revenue_ttm": rev_ttm, "net_income_ttm": ni_ttm, "eps_ttm": round(eps_ttm, 2) if eps_ttm is not None else None,
        "net_margin_ttm": round(100.0 * ni_ttm / rev_ttm, 1) if ni_ttm is not None and rev_ttm else None,
        "operating_margin_ttm": round(100.0 * oi_ttm / rev_ttm, 1) if oi_ttm is not None and rev_ttm else None,
        "total_debt": total_debt, "equity": eq, "balance_date": eq_date or debt_date,
        "debt_to_equity": round(total_debt / eq, 2) if total_debt is not None and eq and eq > 0 else None,
        "financial": bool(financial),
        "concepts": {k: sorted({v.get("concept") for v in s[k].values()}) for k in s},
    }


def _lin(x, lo, hi):
    if x is None:
        return None
    if hi > lo:
        return max(0.0, min(1.0, (x - lo) / (hi - lo)))
    return max(0.0, min(1.0, (lo - x) / (lo - hi)))


def score(m, price=None):
    checks = []

    def add(name, value, part, weight, text):
        checks.append({"name": name, "value": value, "score": None if part is None else round(part, 2),
                       "weight": weight, "text": text})

    g = m.get("revenue_growth_yoy")
    add("Revenue growth (YoY)", g, _lin(g, 0, 20), 2, "n/a" if g is None else "%+.1f%% vs the same quarter a year earlier" % g)
    e = m.get("eps_growth_yoy")
    add("EPS growth (YoY)", e, _lin(e, 0, 20), 1, "n/a" if e is None else "%+.1f%% diluted EPS vs a year earlier" % e)
    nm = m.get("net_margin_ttm")
    add("Net margin (TTM)", nm, _lin(nm, 0, 25), 1, "n/a" if nm is None else "%.1f%%" % nm)
    om = m.get("operating_margin_ttm")
    add("Operating margin (TTM)", om, _lin(om, 0, 30), 1,
        "n/a (not tagged; usual for banks and insurers)" if om is None else "%.1f%%" % om)
    de = None if m.get("financial") else m.get("debt_to_equity")
    add("Debt to equity", de, _lin(de, 2.0, 0.3), 1,
        "skipped for a financial company" if m.get("financial") else "n/a" if de is None else "%.2f" % de)
    et = m.get("eps_ttm")
    add("Profitable (TTM EPS > 0)", et, None if et is None else (1.0 if et > 0 else 0.0), 1,
        "n/a" if et is None else "TTM diluted EPS $%.2f" % et)
    total_w = sum(c["weight"] for c in checks)
    have = [c for c in checks if c["score"] is not None]
    w = sum(c["weight"] for c in have)
    sc = round(100 * sum(c["score"] * c["weight"] for c in have) / w) if w else None
    pe = round(price / et, 1) if price and et and et > 0 else None
    if pe is not None and pe < 2:
        pe = None  # EPS of another share class (Berkshire reports EPS per Class A share)
    cov = round(w / total_w, 2)
    text = ("score %s/100 on %d of %d checks (coverage %d%%), quarter ending %s%s"
            % (sc if sc is not None else "n/a", len(have), len(checks), round(cov * 100), m.get("period_end"),
               ", P/E %.1f" % pe if pe else ""))
    return {"score": sc, "coverage": cov, "checks": checks, "pe": pe, "text": text}


def for_cik(cik, source=None, price=None, financial=False):
    """Fetch (or reuse a cached summary of) a company's facts and score them. Raises FundamentalsError."""
    source = source or Source()
    cik = str(cik).zfill(10)
    url = FACTS_URL % cik
    holder = {}

    def produce():
        raw = source.get(url, headers=sec_headers(), name="sec/companyfacts-CIK%s.json" % cik, timeout=40)
        try:
            cf = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise FundamentalsError("SEC did not answer JSON for CIK %s" % cik)
        b = json.dumps(metrics(cf, financial=financial)).encode("utf-8")
        holder["b"] = b
        return b

    try:
        if source.offline:
            blob = produce()
        else:
            try:
                blob = net.cached("us/fundamentals/CIK%s.json" % cik, CACHE_S, produce, stale_on_error=True)
            except OSError:  # read-only cache: keep what was fetched
                blob = holder.get("b") or produce()
    except net.NetError as e:
        raise FundamentalsError("SEC company facts for CIK %s: %s" % (cik, e))
    m = json.loads(blob.decode("utf-8"))
    out = score(m, price=price)
    out.update({"metrics": m, "as_of": m.get("period_end"), "filed": m.get("filed"),
                "source": url, "available": out["score"] is not None})
    return out
