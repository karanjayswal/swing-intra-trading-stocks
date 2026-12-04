"""Levels and long term, market-neutral: the rules and the words shared by the NSE readings (nsetrader.outlook) and
the US ones (nsetrader.us.holdings). It imports only nsetrader.indicators (pure maths), like mapcore and
analystcore, so the isolated US package may use it (docs/design/us.md §1).

Each caller brings its own prices, its own index (NIFTY 50 / the S&P 500), its own money format (₹ / $) and its
own probabilities (method V on NSE, the US engine's bootstrap in the US); this module only measures and words them.

    year_view(closes, dates, index_by_date, *, index=NIFTY) -> the descriptive 1-year block (no probability)
    span_return(closes, dates, index_by_date, sessions) -> (stock %, index %, start date) | None
    long_term(closes, dates, index_by_date, *, fund, analysts_text=None, index=NIFTY) -> the long-term record
    within(p_by_horizon, labels) -> (key, label) of the first horizon with p >= 0.5, or (None, None)
    reach_text(what, r, *, money, who, base_label) -> one sentence about a level above the price
    levels_text(levels, *, money, who) -> one sentence over 1 week, 1 month and 3 months
    resistance_reason(resistance, close, levels, *, money) -> a reason dict | None
    about(p) -> "about 16%" | "under 3%" | "over 97%"

`index` is {"name": "NIFTY 50" | "the S&P 500", "short": "NIFTY 50" | "S&P 500"}; `fund` is normalised by the
caller: None (did not arrive) or {"available", "score", "label", "coverage_text", "reason", "source",
"parts": [{"label", "ratio", "detail"}]}. Nothing here says buy, sell, hold or "will", and nothing changes a
probability.
"""

import math

from nsetrader import indicators as ind

__all__ = ["year_view", "span_return", "long_term", "within", "reach_text", "levels_text", "resistance_reason",
           "about", "pct", "fmt1", "NIFTY", "SP500", "YEAR_NOTE", "LONG_NOTE", "LONG_LABELS", "YEAR_SESSIONS",
           "TWO_YEARS", "BEAT_PTS", "DEEP_FALL_PCT", "SWING_X"]

NIFTY = {"name": "NIFTY 50", "short": "NIFTY 50"}
SP500 = {"name": "the S&P 500", "short": "S&P 500"}
YEAR_SESSIONS = 252
SLOPE_SESSIONS = 20
YEAR_NOTE = ("Describes the past year; it is not a forecast. The app's odds reach 3 months at most, so there is no "
             "yearly chance here.")
LONG_NOTE = ("Describes what the company filed and how the stock behaved over the past one to two years. It is not a "
             "forecast and not a recommendation to keep or to sell: a strong record says nothing certain about the "
             "years ahead. Analysts' counts are shown beside it and are not counted.")
LONG_LABELS = ("Strong record", "Mixed record", "Weak record", "Not enough data")
BEAT_PTS = 5.0           # a return this many points above / below the index's over the same sessions counts
DEEP_FALL_PCT = -30.0
SWING_X = 1.75           # volatility this many times the index's counts as "swings far more than the market"
TWO_YEARS = 480          # sessions for the 2-year return (730 calendar days of bars hold about 495)


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def fmt1(x):
    s = "%.1f" % x
    return s[:-2] if s.endswith(".0") else s


def pct(x):
    return "%+.1f%%" % x


def about(p):
    """Whole percent, "under 3%" / "over 97%" at the ends (as nsetrader.odds.about)."""
    if p is None:
        return "n/a"
    if p < 0.03:
        return "under 3%"
    if p > 0.97:
        return "over 97%"
    return "about %d%%" % int(math.floor(100.0 * p + 0.5))


def _poss(index):
    return index["name"] + "'s"


# ------------------------------------------------------------------ the year

def _vol(closes):
    """Annualised volatility (%) of daily log returns."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a and b and a > 0 and b > 0]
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


def _index_at(by, d, after):
    if d in by:
        return by[d]
    keys = sorted(by) if after else sorted(by, reverse=True)
    return next((by[k] for k in keys if (k >= d if after else k <= d)), None)


def span_return(closes, dates, index_by_date, sessions):
    """(stock %, index %, start date) over the last `sessions` sessions, or None when the bars are shorter."""
    n = len(closes)
    if n - 1 < sessions:
        return None
    start = n - 1 - sessions
    c0, c1 = closes[start], closes[-1]
    if not c0:
        return None
    idx = None
    if index_by_date:
        a = _index_at(index_by_date, dates[start], True)
        b = _index_at(index_by_date, dates[-1], False)
        if a and b:
            idx = (b / a - 1) * 100
    return (c1 / c0 - 1) * 100, idx, dates[start]


def year_view(closes, dates, index_by_date, *, index=NIFTY, from_high_pct=None):
    """The descriptive 1-year block: long-term trend (200-day average and its slope), the return against the index
    over the same sessions, the biggest fall, volatility against the index's. No probability: odds stop at 3 months."""
    n = len(closes)
    if n < 60:
        return {"available": False, "reason": "less than three months of prices", "note": YEAR_NOTE}
    start = max(0, n - 1 - YEAR_SESSIONS)
    window = closes[start:]
    since = dates[start]
    full_year = n - 1 >= YEAR_SESSIONS
    last = closes[-1]
    ret = (last / closes[start] - 1) * 100 if closes[start] else None
    ema = ind.ema(list(closes), 200)
    e_now = ema[-1]
    e_then = ema[-1 - SLOPE_SESSIONS] if n > SLOPE_SESSIONS else None
    slope = (e_now / e_then - 1) * 100 if e_now and e_then else None
    idx_ret = idx_vol = None
    if index_by_date:
        d0, d1 = dates[start], dates[-1]
        a, b = _index_at(index_by_date, d0, True), _index_at(index_by_date, d1, False)
        if a and b:
            idx_ret = (b / a - 1) * 100
        idx_vol = _vol([index_by_date[d] for d in sorted(index_by_date) if d0 <= d <= d1])
    vol = _vol(window)
    dd = _max_drawdown(window)
    if not e_now:
        label, trend = "Not enough history", "too little history for a 200-day average"
    else:
        above = last > e_now
        rising = slope is not None and slope > 0.5
        falling = slope is not None and slope < -0.5
        label = ("Long-term uptrend" if above and rising else "Long-term downtrend" if not above and falling
                 else "Mixed")
        trend = "%s its 200-day average (%s%%), which is %s" % (
            "above" if above else "below", "%+.1f" % ((last / e_now - 1) * 100),
            "rising" if rising else "falling" if falling else "flat")
    span = "over 1 year" if full_year else "since %d %s %d" % (since.day, since.strftime("%b"), since.year)
    bits = [trend[0].upper() + trend[1:] + "."]
    if ret is not None:
        s = "%s%% %s" % ("%+.1f" % ret, span)
        if idx_ret is not None:
            s += " against %s %s%%" % (_poss(index), "%+.1f" % idx_ret)
        bits.append(s + ".")
    bits.append("Biggest fall in that time %s%%%s." % (fmt1(dd), "" if vol is None else
                "; volatility %d%% a year%s" % (round(vol), "" if idx_vol is None else
                                                 " (%s: %d%%)" % (index["short"], round(idx_vol)))))
    return {"available": True, "label": label, "horizon": "1 year", "since": since.isoformat(), "full_year": full_year,
            "return_pct": _r(ret), "index": index["short"], "index_return_pct": _r(idx_ret),
            "vs_index_pts": _r(ret - idx_ret) if ret is not None and idx_ret is not None else None,
            "above_200d": (last > e_now) if e_now else None, "ema200": _r(e_now), "ema200_slope_pct": _r(slope),
            "max_drawdown_pct": _r(dd), "volatility_pct": _r(vol, 1), "index_volatility_pct": _r(idx_vol, 1),
            "from_high_pct": from_high_pct, "brief": " ".join(bits), "targets": None, "note": YEAR_NOTE}


# ------------------------------------------------------------------ the long-term record

def _vs(ret, idx, span, index):
    """(tone, text, counted) for a return against the index over the same sessions."""
    if idx is None:
        return ("info", "%s %s (no comparison with %s)." % (pct(ret), span, index["name"]), False)
    d = ret - idx
    tone = "good" if d >= BEAT_PTS else "warn" if d <= -BEAT_PTS else "info"
    word = {"good": "ahead of", "warn": "behind", "info": "close to"}[tone]
    return (tone, "%s %s, %s %s %s." % (pct(ret), span, word, _poss(index), pct(idx)), True)


def fund_reasons(fund):
    """Reasons from a normalised fundamentals block (the 0-100 score of the market's own filings reader)."""
    if not fund:
        return [{"tone": "info", "counted": False, "text": "Fundamentals did not arrive in time."}]
    score = fund.get("score")
    if not fund.get("available") or score is None:
        why = fund.get("reason") or "not available"
        return [{"tone": "info", "counted": False, "text": "No fundamental score (%s)." % str(why).rstrip(".")}]
    tone = "good" if score >= 60 else "warn" if score < 45 else "info"
    out = [{"tone": tone, "counted": True, "key": "fundamentals",
            "text": "Fundamentals %d of 100 (%s)%s." % (score, fund.get("label") or "", fund.get("coverage_text") or "")}]
    parts = [p for p in fund.get("parts") or [] if p.get("ratio") is not None]
    if parts:
        best = max(parts, key=lambda p: p["ratio"])
        worst = min(parts, key=lambda p: p["ratio"])
        if best["ratio"] >= 0.7:
            out.append({"tone": "good", "counted": False, "text": "Strongest part: %s, %s." % (best["label"], best["detail"])})
        if worst is not best and worst["ratio"] <= 0.4:
            out.append({"tone": "warn", "counted": False, "text": "Weakest part: %s, %s." % (worst["label"], worst["detail"])})
    return out


def long_term(closes, dates, index_by_date, *, fund, analysts_text=None, index=NIFTY):
    """The long-term record of one stock: what its filings and its last one to two years of prices describe.

    Counted measures (fixed in code): the fundamental score (>= 60 favourable, < 45 unfavourable), the long-term
    trend (200-day average and its slope), the 1-year and 2-year returns against the index (5 points either way),
    the biggest fall in the year (30% or more is unfavourable) and volatility against the index's (1.75 times or more
    is unfavourable); a measure in between counts as neither. The label: "Strong record" with at least 3 favourable
    and 2 more favourable than unfavourable (and fundamentals not unfavourable), "Weak record" with 2 more
    unfavourable than favourable, "Mixed record" otherwise, "Not enough data" under 3 measures. Analysts are shown,
    never counted (docs/design/analysts.md: they never vote)."""
    reasons = list(fund_reasons(fund))
    year = year_view(closes, dates, index_by_date, index=index) if closes else {"available": False}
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
            tone, text, counted = _vs(year["return_pct"], year.get("index_return_pct"), span, index)
            reasons.append({"tone": tone, "counted": counted, "text": text})
        two = span_return(closes, dates, index_by_date, TWO_YEARS)
        if two:
            tone, text, counted = _vs(two[0], two[1], "over 2 years", index)
            reasons.append({"tone": tone, "counted": counted, "text": text})
        dd = year.get("max_drawdown_pct")
        if dd is not None:
            reasons.append({"tone": "warn" if dd <= DEEP_FALL_PCT else "info", "counted": True,
                            "text": "Biggest fall from a high within the past year: %s%%." % fmt1(-dd)})
        vol, ivol = year.get("volatility_pct"), year.get("index_volatility_pct")
        if vol and ivol:
            x = vol / ivol
            reasons.append({"tone": "warn" if x >= SWING_X else "info", "counted": True,
                            "text": "Swings about %s times as much as %s (%d%% a year against %d%%)." % (
                                fmt1(round(x, 1)), index["name"], round(vol), round(ivol))})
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
                                                   "source": fund.get("source")},
            "reasons": reasons, "note": LONG_NOTE}


# ------------------------------------------------------------------ levels and their sentences

def within(p_by_horizon, labels):
    """(key, label) of the first horizon (in `labels` order) whose share is at least one half, or (None, None)."""
    for key, label in labels:
        p = p_by_horizon.get(key)
        if p is not None and p >= 0.5:
            return key, label
    return None, None


def reach_text(what, r, *, money, who, base_label):
    """One sentence about a level above the price: the first horizon in which half of `who` (similar past cases /
    the simulated paths) touched it, or the 3-month share when none did, with the base rate's share beside it."""
    p3, b3 = r["p"].get("3m"), r["base"].get("3m")
    if r["within"]:
        k = r["within_key"]
        bk = r["base"].get(k)
        return ("%s %s (%s): half of %s touched it within %s (%s; %s: %s)."
                % (what, money(r["price"]), pct(r["pct"]), who, r["within"], about(r["p"][k]), base_label,
                   about(bk) if bk is not None else "n/a"))
    base = "" if b3 is None else "; %s: %s" % (base_label, about(b3))
    return ("%s %s (%s): beyond the 3 months the odds cover; %s of %s touched it within 3 months%s."
            % (what, money(r["price"]), pct(r["pct"]), about(p3), who, base))


def levels_text(levels, *, money, who):
    """The levels table in one sentence (1 week, 1 month, 3 months)."""
    by = {x["horizon"]: x for x in levels}
    w, m, q = by["1w"], by["1m"], by["3m"]
    return ("Half of %s touched %s (%s) within 1 week, %s (%s) within 1 month and %s (%s) within 3 months; one in "
            "five reached %s (%s) within 3 months, and half dipped %s (%s) at some point in those 3 months."
            % (who, pct(w["up_50_pct"]), money(w["up_50_price"]), pct(m["up_50_pct"]), money(m["up_50_price"]),
               pct(q["up_50_pct"]), money(q["up_50_price"]), pct(q["up_20_pct"]), money(q["up_20_price"]),
               pct(-q["down_50_pct"]), money(q["down_50_price"])))


def resistance_reason(resistance, close, levels, *, money):
    """Where the nearest resistance above the price sits against the 1-month and 3-month levels."""
    if not resistance or not close or resistance <= close:
        return None
    by = {x["horizon"]: x for x in levels}
    m, q = by["1m"], by["3m"]
    where = ("below the 1-month level" if resistance < m["up_50_price"] else
             "between the 1-month and 3-month levels" if resistance < q["up_50_price"] else "above the 3-month level")
    return {"tone": "info", "text": "Nearest resistance %s (%s), %s." % (money(resistance), pct((resistance / close - 1) * 100), where)}


def level_row(key, sessions, label, close, up50, up20, down50):
    """One row of the levels table from the three percents."""
    return {"horizon": key, "label": label, "sessions": sessions,
            "up_50_pct": _r(up50), "up_50_price": _r(close * (1 + up50 / 100)),
            "up_20_pct": _r(up20), "up_20_price": _r(close * (1 + up20 / 100)),
            "down_50_pct": _r(down50), "down_50_price": _r(close * (1 - down50 / 100))}
