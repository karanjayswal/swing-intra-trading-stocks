"""Quarterly results of an NSE company from StockAnalysis (S&P Global data): the fallback for the fundamentals
pillar while NSE refuses automated requests to its website API (every www.nseindia.com/api call answered HTTP 403
from 2026-12-03; NSE's archive files still answer). The owner chose this source on 2026-12-03; it is the same site
the analysts block already reads (docs/design/analysts.md), and switchable:

    NSETRADER_RESULTS_FALLBACK=stockanalysis (default) | none

    enabled() -> bool
    parse(html, url=None) -> {"rows": [row ...], "shares", "debt", "cash", "as_of", "url"}  (rows: xbrl.analyse's shape)
    fetch(code, timeout=20) -> the same for one NSE code (cached 6 hours), or raises

What it has: revenue, gross profit, operating income (EBITDA only when the page carries it: the row is defined but
was empty for every stock checked on 2026-12-03), net income to owners, diluted EPS (S&P Global's
standardised figures, not the company's own XBRL), the pre-tax margin (so profit before tax), cash and debt. What it
lacks: NSE's balance-sheet facts (equity, so no ROE or debt / equity here), a bank's NPA and capital ratios, an
insurer's solvency, and the shareholding pattern. Standard library only.
"""

import datetime as _dt
import re

from nsetrader import env, net
from nsetrader import xbrl

__all__ = ["enabled", "parse", "fetch", "URL", "SOURCE", "TTL_S"]

URL = "https://stockanalysis.com/quote/nse/%s/financials/?p=quarterly"
SOURCE = "StockAnalysis (S&P Global data)"
TTL_S = 6 * 3600


class ResultsError(ValueError):
    """The page holds no usable quarterly results."""


def enabled():
    return (env.get("NSETRADER_RESULTS_FALLBACK", "stockanalysis") or "stockanalysis").strip().lower() not in (
        "none", "off", "0", "false", "no")


def _array_after(text, marker):
    """The JavaScript array literal that follows `marker` in the page (bracket-balanced, strings respected)."""
    i = text.find(marker)
    if i < 0:
        return None
    i += len(marker)
    if i >= len(text) or text[i] != "[":
        return None
    depth, j, q = 0, i, None
    while j < len(text):
        ch = text[j]
        if q:
            if ch == "\\":
                j += 2
                continue
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
        j += 1
    return None


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _year_before(end):
    d = _dt.date.fromisoformat(end)
    try:
        return d.replace(year=d.year - 1).isoformat()
    except ValueError:                      # 29 Feb
        return d.replace(year=d.year - 1, day=28).isoformat()


def parse(html, url=None):
    from nsetrader import analystcore
    raw = _array_after(html if isinstance(html, str) else html.decode("utf-8", "replace"), "sections:")
    if not raw:
        raise ResultsError("no financial sections on the page")
    sections = analystcore.parse_js(raw)
    by_id = {s.get("id"): (s.get("data") or {}) for s in sections if isinstance(s, dict)}
    inc = by_id.get("revenue-income") or {}
    dates = inc.get("datekey") or []
    if not dates:
        raise ResultsError("no quarterly income statement on the page")

    def series(sec, key):
        d = by_id.get(sec) or {}
        ds = d.get("datekey") or []
        vals = d.get(key) or []
        return {ds[k]: _num(vals[k]) for k in range(min(len(ds), len(vals)))}

    rev, gp, op = series("revenue-income", "revenue"), series("revenue-income", "gp"), series("revenue-income", "opinc")
    ni, eps, ebitda = (series("revenue-income", "netinccmn"), series("revenue-income", "epsdil"),
                       series("revenue-income", "ebitda"))
    pretax = series("margins", "pretaxMargin")
    debt, cash = series("cash-debt", "debt"), series("cash-debt", "cashAndInvestments")
    base = {}
    for end in dates:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(end)) or (rev.get(end) is None and ni.get(end) is None):
            continue
        r, n, e = rev.get(end), ni.get(end), eps.get(end)
        oi = ebitda.get(end) if ebitda.get(end) is not None else op.get(end)
        pbt = round(pretax[end] * r) if pretax.get(end) is not None and r else None
        base[end] = {"revenue": r, "gross_profit": gp.get(end), "operating_income": oi,
                     "operating_basis": "EBITDA (S&P Global)" if ebitda.get(end) is not None else "operating income (S&P Global)",
                     "pbt": pbt, "net_income": n, "eps_diluted": round(e, 2) if e is not None else None}
    if not base:
        raise ResultsError("the quarterly table is empty")
    rows = []
    for end in sorted(base, reverse=True):
        b = base[end]
        prior = base.get(_year_before(end)) or {}
        rows.append({
            "end": end, "start": None, "fiscal": xbrl.fiscal_label(end), "derived": False, "basis": "consolidated",
            "revenue": b["revenue"], "operating_income": b["operating_income"], "operating_basis": b["operating_basis"],
            "pbt": b["pbt"], "exceptional": None, "other_income": None, "net_income": b["net_income"],
            "eps_diluted": b["eps_diluted"], "net_interest_income": None, "bank": False,
            "gross_profit": b["gross_profit"], "gross_margin": xbrl.margin(b["gross_profit"], b["revenue"]),
            "operating_margin": xbrl.margin(b["operating_income"], b["revenue"]),
            "pbt_margin": xbrl.margin(b["pbt"], b["revenue"]), "net_margin": xbrl.margin(b["net_income"], b["revenue"]),
            "revenue_yoy": xbrl.pct(b["revenue"], prior.get("revenue")),
            "net_income_yoy": xbrl.pct(b["net_income"], prior.get("net_income")),
            "eps_yoy": xbrl.pct(b["eps_diluted"], prior.get("eps_diluted")),
            "eps_comparable": True, "share_change": None, "filed": None, "audited": None,
            "form": SOURCE, "url": url, "xbrl": None, "finance_costs": None, "total_profit": None,
            "source": "stockanalysis"})
    top = rows[0]
    shares = top["net_income"] / top["eps_diluted"] if top["net_income"] and top["eps_diluted"] else None
    return {"rows": rows, "shares": shares if shares and shares > 0 else None, "debt": debt.get(top["end"]),
            "cash": cash.get(top["end"]), "as_of": top["end"], "url": url, "source": SOURCE}


def fetch(code, timeout=20):
    from nsetrader import analystcore
    url = URL % code
    get = analystcore.cached_get(TTL_S, prefix="fundamentals", timeout=timeout)
    raw = get(url)
    return parse(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw, url=url)
