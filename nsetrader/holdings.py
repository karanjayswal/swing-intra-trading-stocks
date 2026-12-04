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
import time

from nsetrader import market
# the year view, the levels by time frame and the long-term record live in nsetrader.outlook (shared with the Analyze
# tab); the old names stay for callers of this module
from nsetrader.outlook import LONG_LABELS, LONG_NOTE, OUTLOOK_NOTE, YEAR_NOTE, long_term, reach, target_reach, year_view
from nsetrader.outlook import levels as outlook
from nsetrader.outlook import reach_text as _reach_text  # noqa: F401 - tests use the old name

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
        out["reach"] = target_reach(atr_pct, last, out["median"], out["upside_pct"])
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
