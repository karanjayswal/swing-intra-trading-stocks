"""The view on a portfolio: status, P&L and a brief, honest reading of every holding (docs/design/holdings.md §5).

    view(portfolio, *, now=None, providers=None, budget_s=90) -> {"ok", "kind": "holdings-view", "summary",
                                                                  "rows", "market", "live", "refresh_s", ...}

Per holding, from the same functions as the Analyze tab: analyze.price_block (last, previous close, 52-week
range), smc.multi_timeframe on the daily bars only, analyze.technical (score, label, trend, levels) and
odds.odds (method V: the chance of touching +/-5% and +/-10% within 1 month, with the base rate of a typical
NIFTY 50 stock). Descriptive only: no buy / sell / hold, no "will"; SMC and the label never change a
probability, and every SMC text carries smc.EVIDENCE_NOTE. Prices are delayed (Moneycontrol, then the NSE
bhavcopy); during a session the page asks again every `refresh_s` seconds.

Two more readings answer "what level, in how long, or is it a long-term stock" without advice:
    outlook(daily, ...)    every view: the levels half (and one in five) of similar past cases touched within 1 week,
                           1 month and 3 months, and how soon they got back to the buying price (method V)
    long_term(daily, ...)  the slower targets() call: a Strong / Mixed / Weak record over years from the fundamental
                           score and 1-2 years of prices against NIFTY 50, every measure listed as a reason
"""

import concurrent.futures as cf
import datetime as dt
import math
import time

from nsetrader import market

__all__ = ["view", "targets", "outlook", "long_term", "reach", "year_view", "DISCLAIMER", "NOTE",
           "OUTLOOK_NOTE", "LONG_NOTE", "ODDS_HORIZON", "LOOKBACK_DAYS"]

DISCLAIMER = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and "
              "unofficial. Probabilities are measured from past prices, not promises.")
NOTE = ("Each view describes the chart and the odds measured from price history. It is not a recommendation to "
        "buy, hold or sell. Click a holding for the full analysis.")
ODDS_HORIZON = "1m"
ODDS_LEVELS = (5, 10)
LOOKBACK_DAYS = 730                   # = analyze.DAILY_LOOKBACK_DAYS: the caches are shared with the Analyze tab
REFRESH_OPEN_S = 60
# One session's close against the previous close beyond these is a corporate action the provider has not adjusted
# (a demerger such as Vedanta's on 29-Apr-2026: -61% in one day); NSE's price bands make it impossible otherwise
# for almost every stock. The reading then uses only the bars after it.
CA_DROP = 0.55
CA_JUMP = 1.8
CONCENTRATION_PCT = 25.0
DRAWDOWN_PCT = -20.0
NEAR_52W_PCT = 3.0


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def _inr(x):
    return market.format_inr(x, 2)


def _plain(exc):
    msg = str(exc).strip() or type(exc).__name__
    return msg.splitlines()[0][:200]


def _sector(sym):
    from nsetrader import search, symbols
    info = symbols.info(sym) or {}
    if info.get("industry"):
        return info.get("name"), info["industry"]
    row = search.lookup(sym) or {}
    return row.get("name") or info.get("name"), row.get("industry") or None


def _brief(price, tech):
    """Two or three short descriptive sentences."""
    parts = []
    ind = (tech or {}).get("indicators") or {}
    last = price.get("last")
    trend = (tech or {}).get("trend")
    if tech and tech.get("available") and last:
        e50, e200, rsi = ind.get("ema50"), ind.get("ema200"), ind.get("rsi14")
        # a recent listing (a demerger such as VEDL's, a new IPO) may have no 200-day average yet
        known = [(n, e) for n, e in (("50", e50), ("200", e200)) if e]
        above = [n for n, e in known if last > e]
        below = [n for n, e in known if last <= e]
        head = {"up": "Uptrend", "down": "Downtrend"}.get(trend, "No clear trend")
        bits = []
        if len(above) == 2:
            bits.append("above its 50- and 200-day averages")
        elif len(below) == 2:
            bits.append("below its 50- and 200-day averages")
        elif above and below:
            bits.append("above its %s-day average, below its %s-day" % (above[0], below[0]))
        elif above:
            bits.append("above its %s-day average" % above[0])
        elif below:
            bits.append("below its %s-day average" % below[0])
        if not e200:
            bits.append("too little history for a 200-day average")
        if rsi is not None:
            bits.append("RSI %d" % round(rsi))
        parts.append(head + (": " + ", ".join(bits) if bits else "") + ".")
    f52 = price.get("from_52w_high_pct")
    pos = price.get("position_52w")
    if f52 is not None:
        if f52 >= -0.05:
            parts.append("At its %s." % _span(price, "high"))
        elif pos is not None and pos <= 0.02:
            parts.append("At its %s." % _span(price, "low"))
        else:
            parts.append("%s%% below its %s." % (_fmt1(-f52), _span(price, "high")))
    lv = (tech or {}).get("levels") or {}
    sup = (lv.get("support") or [{}])[0].get("price")
    res = (lv.get("resistance") or [{}])[0].get("price")
    if last and sup and sup < last:
        gap = (1 - sup / last) * 100
        parts.append("Nearest support %s (%s)." % (_inr(sup), "just below" if gap < 0.1 else "%s%% below" % _fmt1(gap)))
    elif last and res and res > last:
        parts.append("Nearest resistance %s (%s%% above)." % (_inr(res), _fmt1((res / last - 1) * 100)))
    return " ".join(parts)


def _span(price, word):
    """ "52-week high", or "high since 30 Apr 2026" when the bars cover less than a year (a new listing, or a
    history cut at a corporate action)."""
    since = price.get("range_since")
    if not since:
        return "52-week " + word
    d = dt.date.fromisoformat(since)
    return "%s since %d %s %d" % (word, d.day, d.strftime("%b"), d.year)


def _fmt1(x):
    s = "%.1f" % x
    return s[:-2] if s.endswith(".0") else s


def _odds_block(daily, last):
    from nsetrader import odds
    o = odds.odds(daily, horizons=(ODDS_HORIZON,),
                  thresholds={ODDS_HORIZON: {"touch": list(ODDS_LEVELS), "close": [5]}})
    if not o.get("available"):
        return {"available": False, "reason": o.get("reason") or "not enough history for the odds"}

    def pick(kind, pct):
        for row in (o.get(kind) or {}).get(ODDS_HORIZON) or []:
            if abs(float(row.get("pct", 0)) - pct) < 1e-9:
                return row
        return {}

    up = {p: pick("touch_up", p) for p in ODDS_LEVELS}
    dn = {p: pick("touch_down", p) for p in ODDS_LEVELS}
    base = {"up_10": odds.base_rate("touch_up", 10, ODDS_HORIZON), "down_10": odds.base_rate("touch_down", 10, ODDS_HORIZON),
            "up_5": odds.base_rate("touch_up", 5, ODDS_HORIZON), "down_5": odds.base_rate("touch_down", 5, ODDS_HORIZON),
            "label": "a typical NIFTY 50 stock"}
    d10, u10 = dn[10].get("p"), up[10].get("p")
    text = None
    if d10 is not None and u10 is not None:
        text = ("Within 1 month: %s chance of touching +10%% (%s) and %s of touching -10%% (%s); a typical NIFTY 50 "
                "stock: %s and %s." % (odds.about(u10), _inr(up[10].get("price") or last * 1.1),
                                       odds.about(d10), _inr(dn[10].get("price") or last * 0.9),
                                       odds.about(base["up_10"]), odds.about(base["down_10"])))
    return {"available": True, "method": "volatility-scaled pooled history (method V)", "horizon": "1 month",
            "atr_pct": o.get("atr_pct"),
            "up_5": _r(up[5].get("p"), 4), "up_10": _r(u10, 4), "down_5": _r(dn[5].get("p"), 4), "down_10": _r(d10, 4),
            "prices": {"up_5": up[5].get("price"), "up_10": up[10].get("price"),
                       "down_5": dn[5].get("price"), "down_10": dn[10].get("price")},
            "base_rate": {k: (_r(v, 4) if k != "label" else v) for k, v in base.items()}, "text": text}


def _flags(row, price, tech):
    out = []
    if (row.get("view") or {}).get("data_note"):
        out.append({"tone": "info", "text": "History cut at a corporate action"})
    w = row.get("weight_pct")
    if w is not None and w > CONCENTRATION_PCT:
        out.append({"tone": "warn", "text": "%s%% of the portfolio" % _fmt1(w)})
    p = row.get("pnl_pct")
    if p is not None and p <= DRAWDOWN_PCT:
        out.append({"tone": "warn", "text": "Down %s%% on your buying price" % _fmt1(-p)})
    ind = (tech or {}).get("indicators") or {}
    last = price.get("last")
    if last and ind.get("ema200") and last < ind["ema200"]:
        out.append({"tone": "warn", "text": "Below its 200-day average"})
    f52 = price.get("from_52w_high_pct")
    pos = price.get("position_52w")
    lo = price.get("low_52w")
    if f52 is not None and f52 > -NEAR_52W_PCT:
        out.append({"tone": "good", "text": ("At its %s" % _span(price, "high")) if f52 >= -0.05
                    else "Within %d%% of its %s" % (NEAR_52W_PCT, _span(price, "high"))})
    elif last and lo and pos is not None and (last / lo - 1) * 100 < NEAR_52W_PCT:
        out.append({"tone": "warn", "text": ("At its %s" % _span(price, "low")) if pos <= 0.0
                    else "Within %d%% of its %s" % (NEAR_52W_PCT, _span(price, "low"))})
    rsi = ind.get("rsi14")
    if rsi is not None and rsi >= 75:
        out.append({"tone": "info", "text": "RSI %d: stretched after a fast rise" % round(rsi)})
    elif rsi is not None and rsi <= 25:
        out.append({"tone": "info", "text": "RSI %d: stretched after a fast fall" % round(rsi)})
    if row.get("held_days") is not None and row["held_days"] > 365:
        out.append({"tone": "info", "text": "Held over a year (long-term for capital gains)"})
    return out


def _one(h, daily, index, today):
    """One holding's row from its daily bars (or the error that stopped them)."""
    from nsetrader import analyze, data, smc
    sym = h["symbol"]
    name, sector = _sector(sym)
    short = analyze._short_name(name, sym[:-3]) if name else sym[:-3]
    row = {"symbol": sym, "name": name, "sector": sector or "Other", "qty": h["qty"], "avg_price": h["avg_price"],
           "buy_date": h.get("buy_date"), "held_days": None, "price": None,
           "invested": _r(h["qty"] * h["avg_price"]), "value": None, "pnl": None, "pnl_pct": None,
           "day_change_pct": None, "day_pnl": None, "weight_pct": None, "view": None,
           "analyze_url": "#analyze/" + sym, "error": None}
    if h.get("buy_date"):
        try:
            row["held_days"] = (today - dt.date.fromisoformat(h["buy_date"])).days
        except ValueError:
            pass
    if isinstance(daily, Exception) or daily is None or not len(daily):
        row["error"] = "No prices: %s" % (_plain(daily) if isinstance(daily, Exception) else "no daily bars")
        return row
    gap_note = None
    if len(daily) > 1:
        daily, gap_note = after_corporate_gap(daily)
    price = analyze.price_block(daily)
    # price_block's range covers the last 250 sessions; fewer bars is a shorter range, said as such
    price["range_since"] = daily.date(0).isoformat() if len(daily) < 245 else None
    row["price"] = price
    last, prev = price.get("last"), price.get("prev_close")
    q = h["qty"]
    row["value"] = _r(q * last)
    row["pnl"] = _r(q * (last - h["avg_price"]))
    row["pnl_pct"] = _r((last / h["avg_price"] - 1) * 100)
    if prev:
        row["day_change_pct"] = price.get("change_pct")
        row["day_pnl"] = _r(q * (last - prev))
    try:
        empty = data.Series(symbol=sym, interval="15m", provider="none")
        smc_b = smc.multi_timeframe(sym, daily=daily, intraday=empty)
    except Exception as exc:  # noqa: BLE001
        smc_b = {"available": False, "reason": _plain(exc)}
    try:
        tech = analyze.technical(daily, index=index, smc_block=smc_b, name=short)
    except Exception as exc:  # noqa: BLE001
        tech = {"available": False, "reason": _plain(exc)}
    try:
        odds_b = _odds_block(daily, last)
    except Exception as exc:  # noqa: BLE001
        odds_b = {"available": False, "reason": _plain(exc)}
    lv = tech.get("levels") or {}
    sup = next((x.get("price") for x in lv.get("support") or [] if x.get("price") and x["price"] < last), None)
    res = next((x.get("price") for x in lv.get("resistance") or [] if x.get("price") and x["price"] > last), None)
    smc_summary = smc_b.get("summary") or ""
    if smc_b.get("available") and smc.EVIDENCE_NOTE not in smc_summary:
        smc_summary = (smc_summary + " " + smc.EVIDENCE_NOTE).strip()
    row["view"] = {
        "label": tech.get("label") if tech.get("available") else "Not available",
        "score": tech.get("score"), "trend": tech.get("trend"),
        "brief": _brief(price, tech),
        "rsi": ((tech.get("indicators") or {}).get("rsi14")),
        "smc": {"available": bool(smc_b.get("available")),
                "bias": ((smc_b.get("bias") or {}).get("combined") if smc_b.get("available") else None),
                "summary": smc_summary or None, "evidence_note": smc.EVIDENCE_NOTE},
        "levels": {"support": sup, "resistance": res},
        "odds": odds_b, "flags": [],
        "reason": None if tech.get("available") else tech.get("reason"),
        "data_note": gap_note,
        "horizon": "1 month",
    }
    try:
        row["year"] = year_view(daily, index, price)
    except Exception as exc:  # noqa: BLE001 - the month view still stands
        row["year"] = {"available": False, "reason": "the year view failed (%s)" % type(exc).__name__,
                       "note": YEAR_NOTE}
    try:
        row["outlook"] = outlook(daily, avg_price=h["avg_price"], resistance=res)
    except Exception as exc:  # noqa: BLE001 - the rest of the row still stands
        row["outlook"] = {"available": False, "reason": "the levels failed (%s)" % type(exc).__name__,
                          "note": OUTLOOK_NOTE}
    row["_tech"] = tech
    return row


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


def _reach_text(what, r):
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


def outlook(daily, *, avg_price=None, resistance=None):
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
        r["text"] = _reach_text("Back to your buying price", r)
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


# ------------------------------------------------------------------ analysts' targets (a separate, slower call)

TARGETS_NOTE = ("What brokers published (Trendlyne, StockAnalysis, Tickertape): usually 12-month targets. Not a full "
                "consensus and not a forecast; it never changes a probability.")


TARGETS_TIMEOUT_S = 20
FUNDAMENTALS_TIMEOUT_S = 30


def _one_target(sym, last, atr_pct=None):
    from nsetrader import analysts
    b = analysts.analysts(sym, last_price=last, budget_s=TARGETS_TIMEOUT_S, headlines=False, use_gemini=False)
    tg = b.get("targets") or {}
    ind_ = b.get("indicator") or {}
    out = {"n": tg.get("n") or 0, "median": tg.get("median"), "low": tg.get("low"), "high": tg.get("high"),
           "upside_pct": tg.get("upside_pct"), "low_pct": tg.get("low_pct"), "high_pct": tg.get("high_pct"),
           "counted": ind_.get("text"), "label": ind_.get("label"),
           "sources": [s["name"] for s in b.get("sources") or [] if s.get("ok")], "reach": None}
    if out["median"]:
        out["text"] = ("Brokers' targets: median %s (%s%% from %s), %d target%s from %s to %s."
                       % (_inr(out["median"]), "%+.1f" % out["upside_pct"] if out["upside_pct"] is not None else "?",
                          _inr(last), out["n"], "" if out["n"] == 1 else "s", _inr(out["low"]), _inr(out["high"])))
        up = out["upside_pct"]
        if atr_pct and last and up is not None:
            if up > 0.1:
                r = reach(atr_pct, up, last)
                r["text"] = _reach_text("The median target", r) + " Brokers usually set targets 12 months ahead."
            else:
                r = {"pct": _r(up), "price": out["median"], "p": {}, "base": {}, "within": None, "within_key": None,
                     "text": "The median target is %s the last price (%s)." % (
                         "at" if up > -0.1 else "below", _pct(up))}
            out["reach"] = r
    else:
        out["text"] = "No recent broker targets on the free sites checked."
    return out


def targets(portfolio, *, providers=None, budget_s=45, read_sites=True):
    """{"targets": {symbol: {...}}, "long_term": {symbol: {...}}, "note", "notes", "seconds"}.

    targets: the published broker targets of every holding, without headlines or Gemini (one request per site per
    stock, cached by the analysts module), with `reach`: how soon half of similar past cases touched the median
    (method V). long_term: the profile of long_term() from the fundamentals (the Analyze tab's score) and the
    stock's own 1-2 years of prices. read_sites=False (mock mode, tests) reads no site: no targets, no
    fundamentals, the long-term profile from the prices alone."""
    from nsetrader import data, odds
    t0 = time.time()
    syms = [h["symbol"] for h in portfolio.get("holdings") or []]
    out, funds, series, missing = {}, {}, {}, []
    try:
        index = data.index_series("NIFTY 50", "1d", LOOKBACK_DAYS, providers=providers)
    except Exception:  # noqa: BLE001 - the profile then compares nothing with NIFTY 50, and says so
        index = None

    def bars(sym):
        if sym not in series:
            try:
                s = data.get_series(sym, "1d", LOOKBACK_DAYS, providers=providers)
                series[sym] = after_corporate_gap(s)[0] if len(s) > 1 else s
            except Exception:  # noqa: BLE001 - targets are still listed, without the % from the last price
                series[sym] = None
        return series[sym]

    def job_targets(sym):
        s = bars(sym)
        last = s.c[-1] if s is not None and len(s) else None
        atr = None
        try:
            atr = odds.atr_now(s)["atr_pct"] if s is not None else None
        except odds.OddsError:
            pass
        return _one_target(sym, last, atr)

    def job_fund(sym):
        from nsetrader import fundamentals
        s = bars(sym)
        last = s.c[-1] if s is not None and len(s) else None
        return fundamentals.fundamentals(sym, price=last, timeout=FUNDAMENTALS_TIMEOUT_S)

    for sym in syms:
        bars(sym)
    if read_sites and syms:
        pool = cf.ThreadPoolExecutor(max_workers=min(6, max(1, 2 * len(syms))), thread_name_prefix="holdings-targets")
        try:
            futs = {}
            for sym in syms:
                futs[pool.submit(job_targets, sym)] = ("t", sym)
                futs[pool.submit(job_fund, sym)] = ("f", sym)
            done, pending = cf.wait(futs, timeout=budget_s)
            for f in done:
                kind, sym = futs[f]
                try:
                    res = f.result()
                except Exception as exc:  # noqa: BLE001
                    res = {"n": 0, "text": "The analyst sites could not be read (%s)." % type(exc).__name__} \
                        if kind == "t" else {"available": False, "reason": "failed (%s)" % type(exc).__name__}
                (out if kind == "t" else funds)[sym] = res
            for f in pending:
                kind, sym = futs[f]
                if kind == "t" and sym not in missing:
                    missing.append(sym)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    long_ = {}
    for sym in syms:
        try:
            long_[sym] = long_term(series.get(sym), index, fund=funds.get(sym) if read_sites else
                                   {"available": False, "reason": "the filings are not read in this mode"},
                                   analysts_text=(out.get(sym) or {}).get("counted"))
        except Exception as exc:  # noqa: BLE001 - one stock's profile never fails the call
            long_[sym] = {"available": False, "label": "Not enough data", "reasons": [], "note": LONG_NOTE,
                          "summary": "The long-term reading failed (%s)." % type(exc).__name__}
    notes = ["No answer within %d s for %s." % (budget_s, ", ".join(missing))] if missing else []
    late = [s for s in syms if read_sites and s not in funds]
    if late:
        notes.append("Fundamentals did not arrive within %d s for %s; their long-term profile uses the prices only."
                     % (budget_s, ", ".join(late)))
    return {"targets": out, "long_term": long_, "note": TARGETS_NOTE, "long_note": LONG_NOTE, "notes": notes,
            "seconds": round(time.time() - t0, 2)}


def after_corporate_gap(daily):
    """(series, note): the sessions after the last unadjusted corporate-action gap (close-to-close), or the series
    as it is with note None."""
    c = daily.c
    cut = None
    for i in range(1, len(c)):
        if c[i - 1] and c[i - 1] > 0 and not (CA_DROP <= c[i] / c[i - 1] <= CA_JUMP):
            cut = i
    if cut is None:
        return daily, None
    move = (c[cut] / c[cut - 1] - 1) * 100
    when = daily.date(cut)
    note = ("Prices before %s are not adjusted for a corporate action (%+.0f%% in one session, likely a demerger "
            "or split): the 52-week range, averages and odds use only the %d sessions since."
            % ("%d %s %d" % (when.day, when.strftime("%b"), when.year), move, len(c) - cut - 1))
    # the gap session itself opened (and may have peaked) at the old prices: start the session after it
    return daily.slice(cut + 1, None), note


def _safe_one(h, daily, index, today):
    """_one(), but a failure in one holding's reading costs only that reading, never the page: the row keeps
    its quantity, buying price and (when the prices loaded) its value and P&L."""
    try:
        return _one(h, daily, index, today)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        row = {"symbol": h["symbol"], "name": None, "sector": "Other", "qty": h["qty"], "avg_price": h["avg_price"],
               "buy_date": h.get("buy_date"), "held_days": None, "price": None,
               "invested": _r(h["qty"] * h["avg_price"]), "value": None, "pnl": None, "pnl_pct": None,
               "day_change_pct": None, "day_pnl": None, "weight_pct": None, "view": None,
               "analyze_url": "#analyze/" + h["symbol"], "error": None}
        try:
            from nsetrader import analyze
            if daily is not None and not isinstance(daily, Exception) and len(daily):
                price = analyze.price_block(daily)
                last, prev = price.get("last"), price.get("prev_close")
                row.update(price=price, value=_r(h["qty"] * last), pnl=_r(h["qty"] * (last - h["avg_price"])),
                           pnl_pct=_r((last / h["avg_price"] - 1) * 100),
                           day_change_pct=price.get("change_pct") if prev else None,
                           day_pnl=_r(h["qty"] * (last - prev)) if prev else None)
        except Exception:  # noqa: BLE001
            pass
        reason = "the reading failed (%s)" % type(exc).__name__
        if row["value"] is None:
            row["error"] = "No view: %s" % reason
        else:
            row["view"] = {"label": "Not available", "score": None, "trend": None, "brief": "", "rsi": None,
                           "smc": {"available": False, "bias": None, "summary": None, "evidence_note": None},
                           "levels": {"support": None, "resistance": None},
                           "odds": {"available": False, "reason": reason}, "flags": [], "reason": reason}
        return row


def _fetch(symbols_, providers, budget_s):
    """{symbol: Series | Exception}; whatever has not arrived within budget_s is an error."""
    from nsetrader import data
    out = {}
    pool = cf.ThreadPoolExecutor(max_workers=min(6, max(1, len(symbols_))), thread_name_prefix="holdings")
    try:
        futs = {pool.submit(data.get_series, s, "1d", LOOKBACK_DAYS, providers=providers): s for s in symbols_}
        done, pending = cf.wait(futs, timeout=budget_s)
        for f in done:
            s = futs[f]
            try:
                out[s] = f.result()
            except Exception as exc:  # noqa: BLE001
                out[s] = exc
        for f in pending:
            out[futs[f]] = TimeoutError("the prices did not arrive within %d s" % budget_s)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)       # Python 3.9+
    return out


def view(portfolio, *, now=None, providers=None, budget_s=90):
    """The §5 view of a portfolio ({"holdings": [...]}, as holdingsstore.public returns it)."""
    from nsetrader import data
    t0 = time.time()
    if isinstance(now, str):
        now = market.parse_now(now)
    now = market.as_ist(now) if now is not None else market.now_ist()
    today = now.date()
    holdings = list(portfolio.get("holdings") or [])
    st = market.session_status(now)
    notes, warnings = [], []
    syms = [h["symbol"] for h in holdings]
    bars = _fetch(syms, providers, budget_s) if syms else {}
    try:
        index = data.index_series("NIFTY 50", "1d", LOOKBACK_DAYS, providers=providers)
    except Exception as exc:  # noqa: BLE001
        index = None
        notes.append("NIFTY 50 bars unavailable (%s): relative strength is left out." % _plain(exc))
    rows = [_safe_one(h, bars.get(h["symbol"]), index, today) for h in holdings]
    priced = [r for r in rows if r["value"] is not None]
    value = sum(r["value"] for r in priced)
    invested_p = sum(r["invested"] for r in priced)
    for r in rows:
        if r["value"] is not None and value > 0:
            r["weight_pct"] = _r(r["value"] / value * 100, 1)
        tech = r.pop("_tech", None)
        if r["view"] is not None:
            r["view"]["flags"] = _flags(r, r["price"], tech)
    day_pnl = sum(r["day_pnl"] for r in priced if r["day_pnl"] is not None)
    prev_value = value - day_pnl
    sectors = {}
    for r in priced:
        s = sectors.setdefault(r["sector"], {"sector": r["sector"], "value": 0.0, "count": 0})
        s["value"] += r["value"]
        s["count"] += 1
    sec_rows = sorted(sectors.values(), key=lambda s: -s["value"])
    for s in sec_rows:
        s["weight_pct"] = _r(s["value"] / value * 100, 1) if value else None
        s["value"] = _r(s["value"])
    largest = max(priced, key=lambda r: r["value"]) if priced else None
    missing = [r["symbol"] for r in rows if r["value"] is None]
    if missing:
        notes.append("No prices for %s; the totals cover the other %d holding%s."
                     % (", ".join(missing[:8]) + (" ..." if len(missing) > 8 else ""), len(priced),
                        "" if len(priced) == 1 else "s"))
    if largest is not None and value and largest["value"] / value * 100 > CONCENTRATION_PCT and len(priced) > 1:
        warnings.append("%s is %s%% of the portfolio's value." % (largest["symbol"],
                                                                   _fmt1(largest["value"] / value * 100)))
    as_of = max((r["price"]["as_of"] for r in priced if r["price"].get("as_of")), default=None)
    providers_used = sorted({r["price"].get("provider") for r in priced if r["price"].get("provider")})
    live = st.get("state") == "open"
    summary = {
        "invested": _r(invested_p), "value": _r(value), "pnl": _r(value - invested_p),
        "pnl_pct": _r((value / invested_p - 1) * 100) if invested_p else None,
        "day_pnl": _r(day_pnl), "day_pnl_pct": _r(day_pnl / prev_value * 100) if prev_value else None,
        "count": len(rows), "priced": len(priced),
        "gainers": sum(1 for r in priced if (r["pnl"] or 0) > 0),
        "losers": sum(1 for r in priced if (r["pnl"] or 0) < 0),
        "sectors": sec_rows,
        "largest": {"symbol": largest["symbol"], "weight_pct": largest["weight_pct"]} if largest else None,
    }
    if not live:
        notes.append({"pre_open": "NSE opens at 09:15 IST",
                      "holiday": "NSE is closed today (%s)" % (st.get("holiday_name") or "a trading holiday"),
                      "weekend": "NSE is closed for the weekend"}.get(st.get("state"), "NSE has closed for the day")
                     + ": prices are the last session's close.")
    else:
        notes.append("Prices are delayed (free feed); the page refreshes every %d seconds while NSE is open."
                     % REFRESH_OPEN_S)
    return {"ok": True, "kind": "holdings-view", "generated_at": now.replace(microsecond=0).isoformat(),
            "as_of": as_of, "market": st, "live": live, "refresh_s": REFRESH_OPEN_S if live else None,
            "summary": summary, "rows": rows, "providers": providers_used,
            "notes": notes, "warnings": warnings, "note": NOTE, "disclaimer": DISCLAIMER,
            "seconds": round(time.time() - t0, 2)}
