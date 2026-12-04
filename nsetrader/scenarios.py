"""The look ahead for a time frame of 6 months to 5 years: bear / base / bull scenarios from the company's own
numbers (DESIGN §10.12). No network: it reads the fundamentals block the page already has.

    scenarios(fund, last, years, *, targets=None, shareholding=None) -> dict

The owner chose (2026-12-04) scenarios over chances for these time frames: the odds (method V) stop at 3 months,
and a chance for 3 years from history would be weak and optimistic. A scenario works a stated assumption through
to a price; it is not a forecast and not a chance, and nothing here says which one happens or "will".

The rules, fixed in code so the page can state them:

  price at the end = EPS (TTM) x (1 + profit growth a year) ^ years x P/E at the end

  profit growth     the median of the latest four quarters' profit growth on the same quarter a year earlier
                    (revenue growth when the filings give no profit growth), capped at -15% .. +30% a year
                    (GROWTH_FLOOR / GROWTH_CAP: few companies keep a faster rate for years), then blended with
                    LONG_RUN_GROWTH (10% a year, about India's nominal GDP growth), because a fast quarter rarely
                    lasts: the recent rate keeps all its weight under 3 years and half from 3 years on; on a thin
                    basis (revenue only, or a single quarter) half and a quarter (RECENT_WEIGHT)
  bear / base / bull  growth: the lower of 8 points less and half the base / as is / 8 points more (SPREAD_PTS);
                    P/E 0.75x / 1x / 1.2x today's (PE_MULT)
  standstill        the profit growth a year that keeps the price where it is at the bear P/E
  at the sector P/E the base profit at the sector index's P/E, when the filings reader has it

Dividends are left out. Without a positive EPS (a loss) or any growth figure the block says why and has no cases.
"""

import math

from nsetrader import market

__all__ = ["scenarios", "NOTE", "LONG_RUN_GROWTH", "GROWTH_CAP", "GROWTH_FLOOR", "SPREAD_PTS", "PE_MULT", "FADE_FROM_YEARS",
           "RECENT_WEIGHT"]

LONG_RUN_GROWTH = 10.0
GROWTH_CAP, GROWTH_FLOOR = 30.0, -15.0
SPREAD_PTS = 8.0
PE_MULT = {"bear": 0.75, "base": 1.0, "bull": 1.2}
FADE_FROM_YEARS = 3
# weight of the recent growth rate against LONG_RUN_GROWTH: (under 3 years, 3 years or more), by the basis
RECENT_WEIGHT = {"solid": (1.0, 0.5), "thin": (0.5, 0.25)}
HIGH_PE = 60.0
CASE_LABEL = {"bear": "Bear", "base": "Base", "bull": "Bull"}
NOTE = ("Scenarios work stated assumptions through to a price (profit growth a year times a P/E); they are not a "
        "forecast and not a chance, and nothing says which one happens. Dividends are left out. The app's chances "
        "stop at 3 months.")


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def _inr(x):
    return market.format_inr(x, 2)


def _pct(x):
    return "%+.1f%%" % x


def _median(xs):
    xs = sorted(x for x in xs if isinstance(x, (int, float)) and math.isfinite(x))
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2.0


def _years_word(years):
    if years < 1:
        return "%d months" % round(years * 12)
    return "1 year" if years == 1 else "%s years" % ("%g" % years)


def _growth(fund, years):
    """{recent_pct, source, quarters, capped, base_pct, faded} or None without a growth figure."""
    qs = [q for q in (fund.get("quarters") or [])[:4] if isinstance(q, dict)]
    prof = [q.get("profit_yoy_pct") for q in qs if q.get("profit_yoy_pct") is not None]
    rev = [q.get("rev_yoy_pct") for q in qs if q.get("rev_yoy_pct") is not None]
    if prof:
        recent, source, n = _median(prof), "profit", len(prof)
    elif rev:
        recent, source, n = _median(rev), "revenue", len(rev)
    else:
        return None
    capped = max(GROWTH_FLOOR, min(GROWTH_CAP, recent))
    thin = source != "profit" or n < 2
    w = RECENT_WEIGHT["thin" if thin else "solid"][1 if years >= FADE_FROM_YEARS else 0]
    base = w * capped + (1 - w) * LONG_RUN_GROWTH
    return {"recent_pct": _r(recent, 1), "source": source, "quarters": n, "capped": capped != recent,
            "base_pct": _r(base, 1), "recent_weight": w, "thin": thin}


def _case(key, eps, growth, pe, years, last):
    eps_t = eps * (1 + growth / 100.0) ** years
    price = eps_t * pe
    ret = (price / last - 1) * 100
    yearly = ((price / last) ** (1.0 / years) - 1) * 100 if years >= 1 and price > 0 else None
    return {"key": key, "label": CASE_LABEL.get(key, key), "growth_pct": _r(growth, 1), "pe": _r(pe, 1),
            "eps": _r(eps_t), "price": _r(price), "return_pct": _r(ret, 1), "yearly_pct": _r(yearly, 1)}


def scenarios(fund, last, years, *, targets=None, shareholding=None):
    """Bear / base / bull prices after `years` (0.5, 1, 3, 5) from the fundamentals block (see the module
    docstring): {"available", "years", "label", "eps_ttm", "pe_now", "sector_pe", "growth", "cases", "sector_case",
    "standstill_growth_pct", "drivers", "text", "note"}; {"available": False, "reason"} when it cannot be done."""
    label = _years_word(years)
    out = {"available": False, "years": years, "label": label, "note": NOTE}
    if not isinstance(fund, dict) or not fund.get("available"):
        out["reason"] = "the results filings did not arrive (%s)" % str(
            (fund or {}).get("reason") or "not available").rstrip(".")
        return out
    val = fund.get("valuation") or {}
    eps = val.get("eps_ttm") or (fund.get("ttm") or {}).get("eps")
    if not last or last <= 0:
        out["reason"] = "no price"
        return out
    if eps is None:
        out["reason"] = "the filings give no earnings per share"
        return out
    if eps <= 0:
        out["reason"] = "the company made a loss over the last four quarters (EPS %s): there is no profit to grow" % _inr(eps)
        return out
    g = _growth(fund, years)
    if g is None:
        out["reason"] = "the filings give no growth on a year earlier"
        return out
    pe_now = last / eps                                     # the P/E at this very price (the filings' pe rounds)
    base_g = g["base_pct"]
    bear_g = min(base_g - SPREAD_PTS, base_g / 2.0) if base_g > 0 else base_g - SPREAD_PTS
    cases = [_case("bear", eps, bear_g, pe_now * PE_MULT["bear"], years, last),
             _case("base", eps, base_g, pe_now * PE_MULT["base"], years, last),
             _case("bull", eps, base_g + SPREAD_PTS, pe_now * PE_MULT["bull"], years, last)]
    sector_pe = val.get("sector_pe")
    sector_case = None
    if sector_pe and sector_pe > 0:
        sector_case = _case("sector", eps, base_g, sector_pe, years, last)
        sector_case.update(label="At the sector's P/E", index=val.get("sector_index"))
    bear_pe = pe_now * PE_MULT["bear"]
    standstill = ((last / (eps * bear_pe)) ** (1.0 / years) - 1) * 100

    # the sentences
    basis = "%s growth on a year earlier%s, %s: %s" % (
        g["source"], "" if g["source"] == "profit" else " (no profit growth in the filings read)",
        "the latest quarter" if g["quarters"] == 1 else "median of the latest %d quarters" % g["quarters"],
        _pct(g["recent_pct"]))
    if g["capped"]:
        basis += ", capped at %s" % _pct(GROWTH_CAP if g["recent_pct"] > GROWTH_CAP else GROWTH_FLOOR)
    if g["recent_weight"] < 1:
        basis += "; blended with %s a year (%d%% weight on the recent rate%s)" % (
            _pct(LONG_RUN_GROWTH), round(g["recent_weight"] * 100), ", a thin basis" if g["thin"] else "")
    b, lo, hi = cases[1], cases[0], cases[2]

    def line(c):
        return "%s: profit %s a year at a P/E of %s gives %s (%s%s)" % (
            c["label"], _pct(c["growth_pct"]), "%.1f" % c["pe"], _inr(c["price"]), _pct(c["return_pct"]),
            "" if c["yearly_pct"] is None or years < 2 else ", %s a year" % _pct(c["yearly_pct"]))
    text = ("In %s, if profit grows %s a year and the P/E stays at %s, the price would be about %s (%s); bear %s "
            "(%s), bull %s (%s)." % (label, _pct(base_g), "%.1f" % pe_now, _inr(b["price"]), _pct(b["return_pct"]),
                                     _inr(lo["price"]), _pct(lo["return_pct"]), _inr(hi["price"]),
                                     _pct(hi["return_pct"])))
    drivers = [{"tone": "info", "key": "case_" + c["key"], "text": line(c) + "."} for c in cases]
    drivers.append({"tone": "warn" if g["thin"] else "info", "key": "growth",
                    "text": "Growth assumed: " + basis + "."})
    drivers.append({"tone": "warn" if standstill > LONG_RUN_GROWTH else "info", "key": "standstill",
                    "text": "If the P/E falls to %s (0.75x today's), profit has to grow about %s a year for the "
                            "price just to stand still over %s." % ("%.1f" % bear_pe, _pct(standstill), label)})
    if sector_case:
        prem = (pe_now / sector_pe - 1) * 100
        drivers.append({"tone": "warn" if prem > 50 else "good" if prem < -20 else "info", "key": "sector",
                        "text": "Today's P/E %s is %s the %s P/E of %s; at that P/E the base profit would give %s "
                                "(%s)." % ("%.1f" % pe_now, ("%d%% above" % round(prem)) if prem > 0 else
                                           ("%d%% below" % round(-prem)), sector_case.get("index") or "sector",
                                           "%.1f" % sector_pe, _inr(sector_case["price"]),
                                           _pct(sector_case["return_pct"]))})
    if pe_now > HIGH_PE:
        drivers.append({"tone": "warn", "key": "high_pe",
                        "text": "A P/E above %d makes every scenario fragile: a small change in growth moves the "
                                "price a lot." % HIGH_PE})
    roe = val.get("roe_pct")
    if roe is not None:
        drivers.append({"tone": "good" if roe >= 18 else "warn" if roe < 10 else "info", "key": "roe",
                        "text": "Return on equity %s%%: %s." % ("%.1f" % roe, "high, growth can come from its own "
                                "profits" if roe >= 18 else "low, growth needs more capital or better margins"
                                if roe < 10 else "middling")})
    de = val.get("de") if val.get("de") is not None else val.get("net_debt_equity")
    if de is not None:
        drivers.append({"tone": "warn" if de > 1 else "good" if de < 0.3 else "info", "key": "debt",
                        "text": "%sebt %s times equity%s." % ("Net d" if val.get("de") is None else "D", "%.2f" % de,
                                                           ": a slower year bites harder" if de > 1 else "")})
    pledged = (shareholding or fund.get("shareholding") or {}).get("pledged_pct")
    if pledged:
        drivers.append({"tone": "warn", "key": "pledge",
                        "text": "Promoters have pledged %s%% of their shares: a falling price can force sales." %
                                ("%.1f" % pledged)})
    tg = targets or {}
    if tg.get("median") and tg.get("n"):
        drivers.append({"tone": "info", "key": "target",
                        "text": "Analysts' median 12-month target %s (%s, %d analysts, %s to %s)%s." % (
                            _inr(tg["median"]), _pct(tg.get("upside_pct") or 0), tg["n"],
                            _inr(tg.get("low")) if tg.get("low") else "—", _inr(tg.get("high")) if tg.get("high")
                            else "—", "" if years <= 1 else "; brokers rarely publish targets beyond a year")})
    out.update({"available": True, "eps_ttm": _r(eps), "pe_now": _r(pe_now, 1), "sector_pe": _r(sector_pe, 1),
                "sector_index": val.get("sector_index"), "growth": dict(g, basis=basis, long_run_pct=LONG_RUN_GROWTH,
                                                                       spread_pts=SPREAD_PTS),
                "pe_mult": dict(PE_MULT), "cases": cases, "sector_case": sector_case,
                "standstill_growth_pct": _r(standstill, 1), "drivers": drivers, "text": text})
    return out
