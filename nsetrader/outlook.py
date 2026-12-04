"""Levels by time frame and the long-term record of one NSE stock, shared by the Holdings and Analyze tabs
(docs/design/holdings.md §5 "Levels and long term", DESIGN §10.11).

    levels(daily, *, avg_price=None, resistance=None) -> {"available", "levels": [1w, 1m, 3m], "text", "reasons",
                                                           "back_to_cost", "note"}
    reach(atr_pct, pct, last) -> {"pct", "price", "p": {h: p}, "base": {h: p}, "within", "within_key"}
    reach_text(what, reach) -> one sentence with the base rate
    target_reach(atr_pct, last, median, upside_pct) -> reach() of the brokers' median target with its sentence
    long_term(daily, index, *, fund=None, analysts_text=None) -> {"label": "Strong record" | ..., "reasons", ...}
    year_view(daily, index, price) -> the descriptive 1-year block (200-day trend, return against NIFTY 50, falls)

Answers "what level, in how long, or is it a stock for years" without advice: every probability is method V's
(odds), shown as "about N%" with a typical NIFTY 50 stock's share; the long-term label counts six measures fixed in
code (fundamentals, 200-day trend, 1- and 2-year returns against NIFTY 50, biggest fall, volatility) and lists the
analysts beside them, never counting them. Nothing here says buy, sell, hold or "will", and nothing changes a
probability (DESIGN §10.1). No network: the callers pass the bars and the blocks they already have.
"""

import math

from nsetrader import market

__all__ = ["levels", "reach", "reach_text", "target_reach", "long_term", "year_view", "OUTLOOK_NOTE", "LONG_NOTE", "LONG_LABELS",
           "YEAR_NOTE", "OUTLOOK_HORIZONS", "REACH_HORIZONS"]


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def _inr(x):
    return market.format_inr(x, 2)


def _fmt1(x):
    s = "%.1f" % x
    return s[:-2] if s.endswith(".0") else s


# ------------------------------------------------------------------ the year view (descriptive only)

YEAR_SESSIONS = 252
YEAR_NOTE = ("Describes the past year; it is not a forecast. The app's odds reach 3 months at most, so there is no "
             "yearly chance here.")
SLOPE_SESSIONS = 20


def _closes_by_date(series):
    return {series.date(i): series.c[i] for i in range(len(series))}


def _vol(closes):
    """Annualised volatility (%) of daily log returns."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 20:
        return None
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252) * 100


def _max_drawdown(closes):
    peak, worst = None, 0.0
    for c in closes:
        peak = c if peak is None or c > peak else peak
        if peak:
            worst = min(worst, c / peak - 1)
    return worst * 100


def year_view(daily, index, price):
    """The descriptive 1-year block: long-term trend (200-day average and its slope), the return against NIFTY 50
    over the same sessions, the biggest fall, volatility against NIFTY 50. No probability: odds stop at 3 months."""
    from nsetrader import indicators as ind
    n = len(daily)
    c = daily.c
    if n < 60:
        return {"available": False, "reason": "less than three months of prices", "note": YEAR_NOTE}
    start = max(0, n - 1 - YEAR_SESSIONS)
    window = c[start:]
    since = daily.date(start)
    full_year = n - 1 >= YEAR_SESSIONS
    last = c[-1]
    ret = (last / c[start] - 1) * 100 if c[start] else None
    ema = ind.ema(c, 200)
    e_now = ema[-1]
    e_then = ema[-1 - SLOPE_SESSIONS] if n > SLOPE_SESSIONS else None
    slope = None
    if e_now and e_then:
        slope = (e_now / e_then - 1) * 100
    idx_ret = idx_vol = None
    if index is not None and len(index):
        by = _closes_by_date(index)
        d0, d1 = daily.date(start), daily.date(n - 1)
        a = by.get(d0) or next((by[d] for d in sorted(by) if d >= d0), None)
        b = by.get(d1) or next((by[d] for d in sorted(by, reverse=True) if d <= d1), None)
        if a and b:
            idx_ret = (b / a - 1) * 100
        idx_vol = _vol([by[d] for d in sorted(by) if d0 <= d <= d1])
    vol = _vol(window)
    dd = _max_drawdown(window)
    if not e_now:
        label, trend = "Not enough history", "too little history for a 200-day average"
    else:
        above = last > e_now
        rising = slope is not None and slope > 0.5
        falling = slope is not None and slope < -0.5
        if above and rising:
            label = "Long-term uptrend"
        elif not above and falling:
            label = "Long-term downtrend"
        else:
            label = "Mixed"
        trend = "%s its 200-day average (%s%%), which is %s" % (
            "above" if above else "below", "%+.1f" % ((last / e_now - 1) * 100),
            "rising" if rising else "falling" if falling else "flat")
    span = "over 1 year" if full_year else "since %d %s %d" % (since.day, since.strftime("%b"), since.year)
    bits = [trend[0].upper() + trend[1:] + "."]
    if ret is not None:
        s = "%s%% %s" % ("%+.1f" % ret, span)
        if idx_ret is not None:
            s += " against NIFTY 50's %s%%" % ("%+.1f" % idx_ret)
        bits.append(s + ".")
    bits.append("Biggest fall in that time %s%%%s." % (_fmt1(dd), "" if vol is None else
                "; volatility %d%% a year%s" % (round(vol), "" if idx_vol is None else " (NIFTY 50: %d%%)" % round(idx_vol))))
    return {"available": True, "label": label, "horizon": "1 year", "since": since.isoformat(), "full_year": full_year,
            "return_pct": _r(ret), "index_return_pct": _r(idx_ret),
            "vs_index_pts": _r(ret - idx_ret) if ret is not None and idx_ret is not None else None,
            "above_200d": (last > e_now) if e_now else None, "ema200": _r(e_now), "ema200_slope_pct": _r(slope),
            "max_drawdown_pct": _r(dd), "volatility_pct": _r(vol, 1), "index_volatility_pct": _r(idx_vol, 1),
            "from_high_pct": price.get("from_52w_high_pct"), "brief": " ".join(bits), "targets": None,
            "note": YEAR_NOTE}


# ------------------------------------------------------------------ the outlook: price levels by horizon (method V)

OUTLOOK_HORIZONS = ("1w", "1m", "3m")
REACH_HORIZONS = ("1w", "2w", "1m", "3m")
OUTLOOK_NOTE = ("Levels measured from past prices (method V: the stock's daily range read against the pooled history "
                "of about 475 NSE stocks). \"Half of similar cases\" is a frequency from the past, not a target the "
                "stock is expected to reach and not a recommendation. 3-month numbers are probably optimistic: built "
                "from stocks that are still listed today.")


def _pct(x):
    return "%+.1f%%" % x


def reach(atr_pct, pct, last):
    """How often similar past cases touched +pct% from the last close, per horizon, with the base rate:
    {"pct", "price", "p": {h: p}, "base": {h: p}, "within": "1 month" | None, "within_key"}. `within` is the
    first horizon in which at least half of them did; None when even 3 months fell short."""
    from nsetrader import odds
    p, base = {}, {}
    within = within_key = None
    for key in REACH_HORIZONS:
        p[key] = _r(odds.probability("touch_up", atr_pct, pct, key), 4)
        base[key] = _r(odds.base_rate("touch_up", pct, key), 4)
        if within is None and p[key] is not None and p[key] >= 0.5:
            within_key, within = key, odds.horizon(key)[2]
    return {"pct": _r(pct), "price": _r(last * (1 + pct / 100.0)) if last else None, "p": p, "base": base,
            "within": within, "within_key": within_key}


def reach_text(what, r):
    """One sentence about a level above the price: the first horizon half the similar cases reached it in, or the
    3-month share when none did, always with a typical NIFTY 50 stock's share beside it."""
    from nsetrader import odds
    p3, b3 = r["p"].get("3m"), r["base"].get("3m")
    base = "" if b3 is None else "; a typical NIFTY 50 stock: %s" % odds.about(b3)
    if r["within"]:
        k = r["within_key"]
        bk = r["base"].get(k)
        return ("%s %s (%s): half of similar past cases touched it within %s (%s; a typical NIFTY 50 stock: %s)."
                % (what, _inr(r["price"]), _pct(r["pct"]), r["within"], odds.about(r["p"][k]),
                   odds.about(bk) if bk is not None else "n/a"))
    return ("%s %s (%s): beyond the 3 months the odds cover; %s of similar past cases touched it within 3 months%s."
            % (what, _inr(r["price"]), _pct(r["pct"]), odds.about(p3), base))


def target_reach(atr_pct, last, median, upside_pct):
    """How soon half of similar past cases touched the brokers' median target (reach() with its sentence), or the
    plain fact that the median is at or below the price; None without a median, a price or a volatility."""
    if not (atr_pct and last and median) or upside_pct is None:
        return None
    if upside_pct > 0.1:
        r = reach(atr_pct, upside_pct, last)
        r["text"] = reach_text("The median target", r) + " Brokers usually set targets 12 months ahead."
        return r
    return {"pct": _r(upside_pct), "price": _r(median), "p": {}, "base": {}, "within": None, "within_key": None,
            "text": "The median target is %s the last price (%s)." % ("at" if upside_pct > -0.1 else "below",
                                                                      _pct(upside_pct))}


def levels(daily, *, avg_price=None, resistance=None):
    """The near-term levels of one holding, from its daily bars only (fast, part of every view):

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
    levels = []
    for key in OUTLOOK_HORIZONS:
        _k, n, lab = odds.horizon(key)
        u50 = odds.upside_at_confidence(a, key, 50)
        u20 = odds.upside_at_confidence(a, key, 20)
        d50 = odds.downside_at_confidence(a, key, 50)
        levels.append({"horizon": key, "label": lab, "sessions": n,
                       "up_50_pct": _r(u50), "up_50_price": _r(c0 * (1 + u50 / 100)),
                       "up_20_pct": _r(u20), "up_20_price": _r(c0 * (1 + u20 / 100)),
                       "down_50_pct": _r(d50), "down_50_price": _r(c0 * (1 - d50 / 100))})
    by = {x["horizon"]: x for x in levels}
    w, m, q = by["1w"], by["1m"], by["3m"]
    text = ("Half of similar past cases touched %s (%s) within 1 week, %s (%s) within 1 month and %s (%s) within "
            "3 months; one in five reached %s (%s) within 3 months, and half dipped %s (%s) at some point in those "
            "3 months." % (_pct(w["up_50_pct"]), _inr(w["up_50_price"]), _pct(m["up_50_pct"]), _inr(m["up_50_price"]),
                           _pct(q["up_50_pct"]), _inr(q["up_50_price"]), _pct(q["up_20_pct"]), _inr(q["up_20_price"]),
                           _pct(-q["down_50_pct"]), _inr(q["down_50_price"])))
    reasons = [{"tone": "info", "text": "Its daily range (ATR 14) is about %s%% of the price; the levels scale with it "
                                        "(a calmer stock gets nearer levels)." % _fmt1(a)}]
    if resistance and resistance > c0:
        rp = (resistance / c0 - 1) * 100
        where = ("below the 1-month level" if resistance < m["up_50_price"] else
                 "between the 1-month and 3-month levels" if resistance < q["up_50_price"] else
                 "above the 3-month level")
        reasons.append({"tone": "info", "text": "Nearest resistance %s (%s), %s." % (_inr(resistance), _pct(rp), where)})
    back = None
    if avg_price and avg_price > c0 * 1.001:
        r = reach(a, (avg_price / c0 - 1) * 100, c0)
        r["text"] = reach_text("Back to your buying price", r)
        back = r
    return {"available": True, "method": odds.METHOD, "as_of": info["as_of"], "close": _r(c0), "atr_pct": _r(a),
            "levels": levels, "text": text, "reasons": reasons, "back_to_cost": back, "note": OUTLOOK_NOTE}


# ------------------------------------------------------------------ the long-term profile (years; descriptive only)

LONG_NOTE = ("Describes what the company filed and how the stock behaved over the past one to two years. It is not a "
             "forecast and not a recommendation to keep or to sell: a strong record says nothing certain about the "
             "years ahead. Analysts' counts are shown beside it and are not counted.")
LONG_LABELS = ("Strong record", "Mixed record", "Weak record", "Not enough data")
BEAT_PTS = 5.0           # a return this many points above / below NIFTY 50's over the same sessions counts
DEEP_FALL_PCT = -30.0
SWING_X = 1.75           # volatility this many times NIFTY 50's counts as "swings far more than the market"
TWO_YEARS = 480          # sessions for the 2-year return (730 calendar days of bars hold about 495)


def _span_return(daily, index, sessions):
    """(stock %, NIFTY 50 %, start date) over the last `sessions` sessions, or None when the bars are shorter."""
    n = len(daily)
    if n - 1 < sessions:
        return None
    start = n - 1 - sessions
    c0, c1 = daily.c[start], daily.c[-1]
    if not c0:
        return None
    ret = (c1 / c0 - 1) * 100
    idx = None
    if index is not None and len(index):
        by = _closes_by_date(index)
        d0, d1 = daily.date(start), daily.date(n - 1)
        a = by.get(d0) or next((by[d] for d in sorted(by) if d >= d0), None)
        b = by.get(d1) or next((by[d] for d in sorted(by, reverse=True) if d <= d1), None)
        if a and b:
            idx = (b / a - 1) * 100
    return ret, idx, daily.date(start)


def _vs(ret, idx, span):
    """A (tone, text, counted) reason for a return against NIFTY 50 over the same sessions."""
    if idx is None:
        return ("info", "%s %s (no NIFTY 50 comparison)." % (_pct(ret), span), False)
    d = ret - idx
    tone = "good" if d >= BEAT_PTS else "warn" if d <= -BEAT_PTS else "info"
    word = {"good": "ahead of", "warn": "behind", "info": "close to"}[tone]
    return (tone, "%s %s, %s NIFTY 50's %s." % (_pct(ret), span, word, _pct(idx)), True)


def _fund_reasons(fund):
    """Reasons from the fundamentals block (the Analyze tab's 0-100 score over the company's filings)."""
    out = []
    if not fund:
        return [{"tone": "info", "counted": False, "text": "Fundamentals did not arrive in time."}]
    score = fund.get("score")
    if not fund.get("available") or score is None:
        why = fund.get("label") if fund.get("available") else (fund.get("reason") or "not available")
        return [{"tone": "info", "counted": False, "text": "No fundamental score (%s)." % str(why).rstrip(".")}]
    cov = (fund.get("coverage") or {}).get("points")
    tone = "good" if score >= 60 else "warn" if score < 45 else "info"
    out.append({"tone": tone, "counted": True, "key": "fundamentals",
                "text": "Fundamentals %d of 100 (%s)%s." % (score, fund.get("label") or "",
                                                           "" if cov is None else ", %d of 100 points measured" % cov)})
    pillars = [p for p in (fund.get("pillars") or {}).values() if p.get("available") and p.get("points") is not None]
    if pillars:
        ratio = lambda p: p["points"] / p["available"]   # noqa: E731
        best, worst = max(pillars, key=ratio), min(pillars, key=ratio)
        if ratio(best) >= 0.7:
            out.append({"tone": "good", "counted": False, "text": "Strongest part: %s, %s of %s points." % (
                best["label"].lower(), _fmt1(best["points"]), _fmt1(best["available"]))})
        if worst is not best and ratio(worst) <= 0.4:
            out.append({"tone": "warn", "counted": False, "text": "Weakest part: %s, %s of %s points." % (
                worst["label"].lower(), _fmt1(worst["points"]), _fmt1(worst["available"]))})
    return out


def long_term(daily, index, *, fund=None, analysts_text=None):
    """The long-term profile of one holding: what its filings and its last one to two years of prices describe.

    Counted measures (fixed in code): the fundamental score (>= 60 favourable, < 45 unfavourable), the long-term
    trend (200-day average and its slope), the 1-year and 2-year returns against NIFTY 50 (5 points either way),
    the biggest fall in the year (30% or more is unfavourable) and volatility against NIFTY 50's (1.75 times or more
    is unfavourable); a measure in between counts as neither. The label:
    "Strong record" with at least 3 favourable and 2 more favourable than unfavourable (and fundamentals not
    unfavourable), "Weak record" with 2 more unfavourable than favourable, "Mixed record" otherwise, "Not enough
    data" under 3 measures. Analysts are shown, never counted (docs/design/analysts.md: they never vote)."""
    reasons = list(_fund_reasons(fund))
    price = {}
    year = year_view(daily, index, price) if daily is not None and len(daily) else {"available": False}
    if year.get("available"):
        lab = year.get("label")
        if lab in ("Long-term uptrend", "Long-term downtrend"):
            reasons.append({"tone": "good" if lab == "Long-term uptrend" else "warn", "counted": True,
                            "text": "%s: %s its 200-day average, which is %s." % (
                                lab, "above" if year.get("above_200d") else "below",
                                "rising" if lab == "Long-term uptrend" else "falling")})
        elif year.get("ema200"):
            reasons.append({"tone": "info", "counted": True,
                            "text": "No clear long-term trend: the price and the 200-day average's slope disagree."})
        if year.get("return_pct") is not None:
            span = "over 1 year" if year.get("full_year") else "since %s" % year.get("since")
            tone, text, counted = _vs(year["return_pct"], year.get("index_return_pct"), span)
            reasons.append({"tone": tone, "counted": counted, "text": text})
        two = _span_return(daily, index, TWO_YEARS)
        if two:
            tone, text, counted = _vs(two[0], two[1], "over 2 years")
            reasons.append({"tone": tone, "counted": counted, "text": text})
        dd = year.get("max_drawdown_pct")
        if dd is not None:
            reasons.append({"tone": "warn" if dd <= DEEP_FALL_PCT else "info", "counted": True,
                            "text": "Biggest fall from a high within the past year: %s%%." % _fmt1(-dd)})
        vol, ivol = year.get("volatility_pct"), year.get("index_volatility_pct")
        if vol and ivol:
            x = vol / ivol
            reasons.append({"tone": "warn" if x >= SWING_X else "info", "counted": True,
                            "text": "Swings about %s times as much as NIFTY 50 (%d%% a year against %d%%)." % (
                                _fmt1(round(x, 1)), round(vol), round(ivol))})
    else:
        reasons.append({"tone": "info", "counted": False, "text": "Too little price history for a long-term reading."})
    if analysts_text:
        reasons.append({"tone": "info", "counted": False, "text": "Analysts (not counted): %s" % analysts_text})
    counted = [r for r in reasons if r["counted"]]
    good = sum(1 for r in counted if r["tone"] == "good")
    bad = sum(1 for r in counted if r["tone"] == "warn")
    fund_bad = any(r.get("key") == "fundamentals" and r["tone"] == "warn" for r in reasons)
    if len(counted) < 3:
        label = "Not enough data"
    elif good >= 3 and good - bad >= 2 and not fund_bad:
        label = "Strong record"
    elif bad - good >= 2:
        label = "Weak record"
    else:
        label = "Mixed record"
    summary = ("%s: %d of %d measures favourable, %d unfavourable." % (label, good, len(counted), bad)
               if label != "Not enough data" else "Not enough data: %d measure%s." % (
                   len(counted), "" if len(counted) == 1 else "s"))
    return {"available": label != "Not enough data", "label": label, "horizon": "years", "summary": summary,
            "favourable": good, "unfavourable": bad, "measures": len(counted),
            "fundamentals": None if not fund else {"score": fund.get("score"), "label": fund.get("label"),
                                                   "source": fund.get("results_source")},
            "reasons": reasons, "note": LONG_NOTE}
