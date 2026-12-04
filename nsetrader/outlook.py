"""Levels by time frame and the long-term record of one NSE stock, shared by the Holdings and Analyze tabs
(docs/design/holdings.md §5 "Levels and long term", DESIGN §10.11).

    levels(daily, *, avg_price=None, resistance=None) -> {"available", "levels": [1w, 1m, 3m], "text", "reasons",
                                                           "back_to_cost", "note"}
    reach(atr_pct, pct, last) -> {"pct", "price", "p": {h: p}, "base": {h: p}, "within", "within_key"}
    reach_text(what, reach) -> one sentence with the base rate
    target_reach(atr_pct, last, median, upside_pct) -> reach() of the brokers' median target with its sentence
    long_term(daily, index, *, fund=None, analysts_text=None) -> {"label": "Strong record" | ..., "reasons", ...}
    year_view(daily, index, price) -> the descriptive 1-year block (200-day trend, return against NIFTY 50, falls)
    span_view(daily, index, key) -> what the stock did over the last 1 day ... 5 years (outlookcore.span_view)

Answers "what level, in how long, or is it a stock for years" without advice: every probability is method V's
(odds), shown as "about N%" with a typical NIFTY 50 stock's share; the long-term label counts six measures fixed in
code (fundamentals, 200-day trend, 1- and 2-year returns against NIFTY 50, biggest fall, volatility) and lists the
analysts beside them, never counting them. Nothing here says buy, sell, hold or "will", and nothing changes a
probability (DESIGN §10.1). No network: the callers pass the bars and the blocks they already have.

The rules and the words live in nsetrader.outlookcore (market-neutral, shared with nsetrader.us.holdings); this
module adds the NSE side: method V for every probability, NIFTY 50 as the index, rupees, and the NSE fundamentals
block read into the core's form.
"""

from nsetrader import market
from nsetrader import outlookcore as core
from nsetrader.outlookcore import LONG_LABELS, LONG_NOTE, SPAN_NOTE, YEAR_NOTE  # noqa: F401 - part of this module's API

__all__ = ["levels", "reach", "reach_text", "target_reach", "long_term", "year_view", "span_view", "OUTLOOK_NOTE",
           "LONG_NOTE", "LONG_LABELS", "YEAR_NOTE", "SPAN_NOTE", "OUTLOOK_HORIZONS", "REACH_HORIZONS", "SPANS"]

OUTLOOK_HORIZONS = ("1w", "1m", "3m")
# the time frames of the Analyze tab (DESIGN §10.12): (label, sessions, calendar years). Up to 3 months they are the
# odds' horizons, counted in sessions; from 6 months on there is no probability, and a year or more counts calendar
# years back from the last bar
SPANS = {"1d": ("1 day", 1, None), "1w": ("1 week", 5, None), "2w": ("2 weeks", 10, None),
         "1m": ("1 month", 21, None), "3m": ("3 months", 63, None), "6m": ("6 months", 126, None),
         "1y": ("1 year", None, 1), "3y": ("3 years", None, 3), "5y": ("5 years", None, 5)}
REACH_HORIZONS = ("1w", "2w", "1m", "3m")
OUTLOOK_NOTE = ("Levels measured from past prices (method V: the stock's daily range read against the pooled history "
                "of about 475 NSE stocks). \"Half of similar cases\" is a frequency from the past, not a target the "
                "stock is expected to reach and not a recommendation. 3-month numbers are probably optimistic: built "
                "from stocks that are still listed today.")
WHO = "similar past cases"
BASE_LABEL = "a typical NIFTY 50 stock"


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def _inr(x):
    return market.format_inr(x, 2)


def _pct(x):
    return core.pct(x)


def _cols(series):
    """(closes, dates, {date: close}) of a data.Series."""
    if series is None or not len(series):
        return [], [], {}
    dates = [series.date(i) for i in range(len(series))]
    return list(series.c), dates, dict(zip(dates, series.c))


# ------------------------------------------------------------------ the year view (descriptive only)

def year_view(daily, index, price):
    """The descriptive 1-year block against NIFTY 50 (outlookcore.year_view). No probability: odds stop at 3 months."""
    closes, dates, _ = _cols(daily)
    return core.year_view(closes, dates, _cols(index)[2], index=core.NIFTY,
                          from_high_pct=(price or {}).get("from_52w_high_pct"))


def span_view(daily, index, key):
    """What the stock did over the last 1 day ... 5 years against NIFTY 50 (outlookcore.span_view), in rupees.
    Descriptive only: the same length of time in the past, no probability."""
    label, sessions, years = SPANS[key]
    closes, dates, _ = _cols(daily)
    v = core.span_view(closes, dates, _cols(index)[2], label=label, sessions=sessions, years=years, index=core.NIFTY,
                       money=_inr)
    v["horizon"] = key
    return v


# ------------------------------------------------------------------ the outlook: price levels by horizon (method V)

def reach(atr_pct, pct, last):
    """How often similar past cases touched +pct% from the last close, per horizon, with the base rate:
    {"pct", "price", "p": {h: p}, "base": {h: p}, "within": "1 month" | None, "within_key"}. `within` is the
    first horizon in which at least half of them did; None when even 3 months fell short."""
    from nsetrader import odds
    p = {k: _r(odds.probability("touch_up", atr_pct, pct, k), 4) for k in REACH_HORIZONS}
    base = {k: _r(odds.base_rate("touch_up", pct, k), 4) for k in REACH_HORIZONS}
    key, label = core.within(p, [(k, odds.horizon(k)[2]) for k in REACH_HORIZONS])
    return {"pct": _r(pct), "price": _r(last * (1 + pct / 100.0)) if last else None, "p": p, "base": base,
            "within": label, "within_key": key}


def reach_text(what, r):
    """One sentence about a level above the price, with a typical NIFTY 50 stock's share beside it."""
    return core.reach_text(what, r, money=_inr, who=WHO, base_label=BASE_LABEL)


def target_reach(atr_pct, last, median, upside_pct):
    """How soon half of similar past cases touched the brokers' median target (reach() with its sentence), or the
    plain fact that the median is at or below the price; None without a median, a price or a volatility."""
    if not (atr_pct and last and median) or upside_pct is None:
        return None
    if upside_pct > 0.1:
        r = reach(atr_pct, upside_pct, last)
        r["price"] = _r(median)                  # the median itself, not rebuilt from a rounded percent
        r["text"] = reach_text("The median target", r) + " Brokers usually set targets 12 months ahead."
        return r
    return {"pct": _r(upside_pct), "price": _r(median), "p": {}, "base": {}, "within": None, "within_key": None,
            "text": "The median target is %s the last price (%s)." % ("at" if upside_pct > -0.1 else "below",
                                                                      _pct(upside_pct))}


def levels(daily, *, avg_price=None, resistance=None):
    """The near-term levels of one stock, from its daily bars only (fast, part of every view):

    per horizon (1 week, 1 month, 3 months) the move half of similar past cases touched (+X% and its price), the
    one one in five reached, and the dip half of them saw along the way; for a holding below its buying price, how
    soon similar cases got back to it. Every number is method V's (odds.upside_at_confidence / probability); the
    levels describe the past, they are not targets and never say "will"."""
    from nsetrader import odds
    try:
        info = odds.atr_now(daily)
    except odds.OddsError as exc:
        return {"available": False, "reason": str(exc), "note": OUTLOOK_NOTE}
    a, c0 = info["atr_pct"], info["close"]
    rows = []
    for key in OUTLOOK_HORIZONS:
        _k, n, lab = odds.horizon(key)
        rows.append(core.level_row(key, n, lab, c0, odds.upside_at_confidence(a, key, 50),
                                   odds.upside_at_confidence(a, key, 20), odds.downside_at_confidence(a, key, 50)))
    reasons = [{"tone": "info", "text": "Its daily range (ATR 14) is about %s%% of the price; the levels scale with it "
                                        "(a calmer stock gets nearer levels)." % core.fmt1(a)}]
    res = core.resistance_reason(resistance, c0, rows, money=_inr)
    if res:
        reasons.append(res)
    back = None
    if avg_price and avg_price > c0 * 1.001:
        back = reach(a, (avg_price / c0 - 1) * 100, c0)
        back["text"] = reach_text("Back to your buying price", back)
    return {"available": True, "method": odds.METHOD, "as_of": info["as_of"], "close": _r(c0), "atr_pct": _r(a),
            "levels": rows, "text": core.levels_text(rows, money=_inr, who=WHO), "reasons": reasons,
            "back_to_cost": back, "note": OUTLOOK_NOTE}


# ------------------------------------------------------------------ the long-term record (years; descriptive only)

def _fund(fund):
    """The NSE fundamentals block (nsetrader.fundamentals) in outlookcore's form."""
    if not fund:
        return None
    score = fund.get("score")
    if not fund.get("available") or score is None:
        why = fund.get("label") if fund.get("available") else (fund.get("reason") or "not available")
        return {"available": False, "score": None, "label": fund.get("label"), "reason": why,
                "source": fund.get("results_source")}
    cov = (fund.get("coverage") or {}).get("points")
    parts = [{"label": p["label"].lower(), "ratio": p["points"] / p["available"],
              "detail": "%s of %s points" % (core.fmt1(p["points"]), core.fmt1(p["available"]))}
             for p in (fund.get("pillars") or {}).values() if p.get("available") and p.get("points") is not None]
    return {"available": True, "score": score, "label": fund.get("label"), "source": fund.get("results_source"),
            "coverage_text": "" if cov is None else ", %d of 100 points measured" % cov, "parts": parts}


def long_term(daily, index, *, fund=None, analysts_text=None):
    """The long-term record of one NSE stock (outlookcore.long_term against NIFTY 50, with the NSE fundamentals
    score). Analysts are shown, never counted (docs/design/analysts.md: they never vote)."""
    closes, dates, _ = _cols(daily)
    return core.long_term(closes, dates, _cols(index)[2], fund=_fund(fund), analysts_text=analysts_text,
                          index=core.NIFTY)
