"""US portfolios: anonymous holdings of NYSE / Nasdaq stocks in dollars, with the same readings as the NSE ones
(docs/design/holdings.md §11). US ONLY.

The owner chose (2026-12-04) a separate kind of portfolio for US stocks: its own list and page, dollars only, never
added to an NSE portfolio's rupees. Storage reuses the market-neutral parts of nsetrader.holdingsstore (the Store
backends, ids, aliases, the SHA-256 edit key, the caps) under their own keys (Upstash "nsh:us:", files in
trader/holdings-us/); validation is this module's own (tickers, dollars, New York dates), never the NSE clean().

    clean(holdings) -> (holdings, merged)          raises HoldingsError(field, message); fractional quantities (to 8
                                                   decimals, the owner's choice 2026-12-04: US platforms sell fractions)
    get_store() / set_store(store) / reset_store()  Upstash (env) > files (local) > none (hosted, not set up)
    view(portfolio, *, now=None, source=None, budget_s=90) -> the holdings view (same shape as nsetrader.holdings)
    targets(portfolio, *, now=None, source=None, budget_s=90, read_sites=True) -> brokers' targets + long term

Readings per holding, from the US analysis page's own functions: analyze.price_block and analyze.technical (the
1-month label and brief), nsetrader.us.odds.touch_table (the block bootstrap of the stock's own last two years; SPY
as the base rate) for the 1-month odds, the levels by time frame and how soon similar paths got back to the buying
price, and nsetrader.outlookcore (market-neutral) for the 1-year view and the long-term record against the S&P 500
with the SEC fundamentals score. Descriptive only: no buy / sell / hold, no "will"; analysts never vote and nothing
changes a probability. Not yet back-tested on US history, and the page says so.
"""

import concurrent.futures as cf
import datetime as dt
import os
import re
import threading
import time

from nsetrader import DISCLAIMER, env
from nsetrader import holdingsstore as hs
from nsetrader import outlookcore as core
from nsetrader.us import market, prices, search
from nsetrader.us import odds as us_odds
from nsetrader.us.pick import DISCLAIMER_US, LRS_NOTE

__all__ = ["clean", "get_store", "set_store", "reset_store", "view", "targets", "levels", "reach", "long_term",
           "HoldingsError", "StoreError", "LimitError", "BadKey", "VersionConflict", "MemoryStore", "valid_id",
           "DISCLAIMER_ALL", "NOTE", "TARGETS_NOTE", "OUTLOOK_NOTE", "LONG_NOTE", "PATHS"]

HoldingsError, StoreError, LimitError = hs.HoldingsError, hs.StoreError, hs.LimitError
BadKey, VersionConflict, MemoryStore, valid_id = hs.BadKey, hs.VersionConflict, hs.MemoryStore, hs.valid_id
LONG_NOTE = core.LONG_NOTE

DISCLAIMER_ALL = DISCLAIMER + " " + DISCLAIMER_US
NOTE = ("Each view describes the chart and the odds simulated from the stock's own price history. It is not a "
        "recommendation to buy, hold or sell. Click a holding for the full US analysis.")
TARGETS_NOTE = ("What brokers published (Nasdaq, Finviz, StockAnalysis, Zacks): usually 12-month targets. Not a full "
                "consensus and not a forecast; it never changes a probability.")
OUTLOOK_NOTE = ("Levels from %s simulated paths built from blocks of the stock's own last two years of daily bars (the "
                "US engine's block bootstrap), with the S&P 500 itself (SPY) as the base rate. \"Half of the simulated "
                "paths\" is a frequency, not a target the stock is expected to reach and not a recommendation. This "
                "method has not been back-tested on US history the way method V was on NSE history; 3-month numbers "
                "lean on the last two years, which may not repeat.")
PATHS = 2000
MAX_PRICE = 1_000_000.0                     # Berkshire Hathaway class A trades near $700,000
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9]{0,5}(\.[A-Z]{1,2})?$")
REFRESH_OPEN_S = 60
OUTLOOK_HORIZONS = (("1w", 5, "1 week"), ("1m", 21, "1 month"), ("3m", 63, "3 months"))
REACH_HORIZONS = (("1w", "1 week"), ("2w", "2 weeks"), ("1m", "1 month"), ("3m", "3 months"))
WHO = "the simulated paths"
BASE_LABEL = "the S&P 500 itself (SPY)"
CONCENTRATION_PCT = 25.0
DRAWDOWN_PCT = -20.0
NEAR_52W_PCT = 3.0
LONG_TERM_DAYS = 730                        # foreign shares: long-term for Indian capital gains after 24 months
FUND_MIN_COVERAGE = 0.5
QTY_DECIMALS = 8                            # US platforms report fractional shares to 8 decimals (0.14701415 VOO)
ETF_NO_FUNDAMENTALS = "an ETF: a fund files no company results to score"


def _r(x, dp=2):
    return None if x is None else round(float(x), dp)


def _usd(x):
    return market.format_usd(x, 2)


def _plain(exc):
    msg = str(exc).strip() or type(exc).__name__
    return msg.splitlines()[0][:200]


# ------------------------------------------------------------------ validation (dollars, tickers, New York dates)

def _ticker(raw, field):
    if not isinstance(raw, str) or not raw.strip():
        raise HoldingsError(field, "Each holding needs a US ticker (for example AAPL or BRK.B).")
    t = prices.normalize_ticker(raw)
    if t.endswith(".NS"):
        raise HoldingsError(field, "“%s” is an NSE symbol: add it to an India portfolio." % raw.strip()[:30])
    if not TICKER_RE.match(t):
        raise HoldingsError(field, "“%s” is not a US ticker." % raw.strip()[:30])
    return t


def _qty(raw, field):
    """A quantity of shares, fractional allowed (more than 0, at most 10,000,000, rounded to 8 decimals). Indian
    portfolios and every order stay whole shares; only a US portfolio records fractions as the platform does."""
    msg = "The quantity must be a number of shares, such as 10 or 0.14701415."
    if isinstance(raw, bool):
        raise HoldingsError(field, msg)
    if isinstance(raw, str):
        try:
            raw = float(raw.replace(",", "").strip())
        except ValueError:
            raise HoldingsError(field, msg)
    if not isinstance(raw, (int, float)) or raw != raw:
        raise HoldingsError(field, msg)
    q = round(float(raw), QTY_DECIMALS)
    if not 0 < q <= hs.MAX_QTY:
        raise HoldingsError(field, "The quantity must be more than 0 and at most %s shares." % format(hs.MAX_QTY, ","))
    return int(q) if q == int(q) else q


def _price(raw, field):
    msg = "The average price must be a number of dollars."
    if isinstance(raw, bool):
        raise HoldingsError(field, msg)
    if isinstance(raw, str):
        try:
            raw = float(raw.replace(",", "").replace("$", "").replace("US", "").strip())
        except ValueError:
            raise HoldingsError(field, msg)
    if not isinstance(raw, (int, float)) or raw != raw:
        raise HoldingsError(field, msg)
    p = round(float(raw), 2)
    if not 0.01 <= p <= MAX_PRICE:
        raise HoldingsError(field, "The average price must be between $0.01 and $1,000,000.")
    return p


def clean(holdings, today=None):
    """Validated, merged US holdings: ticker, quantity (fractional to 8 decimals), average price in dollars, optional
    buying date (New York calendar). Anything else a client sends is dropped. Same limits as an NSE portfolio."""
    today = today or market.now_et().date()
    if not isinstance(holdings, list):
        raise HoldingsError("holdings", "holdings must be a list of {symbol, qty, avg_price, buy_date?}.")
    if not holdings:
        raise HoldingsError("holdings", "Add at least one holding.")
    if len(holdings) > hs.MAX_HOLDINGS * 3:
        raise HoldingsError("holdings", "A portfolio holds at most %d stocks." % hs.MAX_HOLDINGS)
    rows = []
    for i, h in enumerate(holdings):
        f = "holdings[%d]" % i
        if not isinstance(h, dict):
            raise HoldingsError(f, "Each holding must be an object {symbol, qty, avg_price, buy_date?}.")
        rows.append({"symbol": _ticker(h.get("symbol"), f + ".symbol"),
                     "qty": _qty(h.get("qty"), f + ".qty"),
                     "avg_price": _price(h.get("avg_price"), f + ".avg_price"),
                     "buy_date": hs._buy_date(h.get("buy_date"), f + ".buy_date", today)})
    out, merged = hs.merge(rows)
    for h in out:
        q = round(h["qty"], QTY_DECIMALS)                   # lots of fractions add up with float noise
        h["qty"] = int(q) if q == int(q) else q
        if h["qty"] > hs.MAX_QTY:
            raise HoldingsError("holdings", "%s adds up to %s shares across its rows; the most is %s."
                                % (h["symbol"], format(h["qty"], ","), format(hs.MAX_QTY, ",")))
        if h["avg_price"] > MAX_PRICE:
            raise HoldingsError("holdings", "%s: the merged average price is above $1,000,000." % h["symbol"])
    if len(out) > hs.MAX_HOLDINGS:
        raise HoldingsError("holdings", "A portfolio holds at most %d stocks (this one has %d)."
                            % (hs.MAX_HOLDINGS, len(out)))
    return out, merged


# ------------------------------------------------------------------ storage: the NSE store's backends, US keys

_STORE = {"store": None}
_STORE_LOCK = threading.Lock()


def _from_env():
    for url_k, tok_k in (("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"), ("KV_REST_API_URL", "KV_REST_API_TOKEN")):
        url, tok = env.get(url_k), env.get(tok_k)
        if url and tok and url.startswith("https://"):
            return hs.UpstashStore(url, tok, prefix=env.get("NSETRADER_US_HOLDINGS_PREFIX", "nsh:us:") or "nsh:us:")
    if os.environ.get("VERCEL"):
        return hs.NoStore()
    from nsetrader import PROJECT_ROOT
    return hs.FileStore(os.environ.get("NSETRADER_US_HOLDINGS_DIR") or os.path.join(PROJECT_ROOT, "trader",
                                                                                     "holdings-us"))


def get_store():
    with _STORE_LOCK:
        if _STORE["store"] is None:
            _STORE["store"] = _from_env()
        return _STORE["store"]


def set_store(store):
    with _STORE_LOCK:
        _STORE["store"] = store


def reset_store():
    set_store(None)


# ------------------------------------------------------------------ the simulation's readings

def _table(bars, n=PATHS):
    return us_odds.touch_table(bars, n=n)["table"]


def _share_up(tab, key, pct):
    return us_odds._share_at_least(tab[key]["hi"], 1 + pct / 100.0)


def _share_down(tab, key, pct):
    return us_odds._share_at_most(tab[key]["lo"], 1 - pct / 100.0)


def reach(tab, spy_tab, pct, last):
    """How often the simulated paths touched +pct% from the last close within 1 week to 3 months, SPY's share
    beside it, and the first time frame in which half of them did."""
    p = {k: _r(_share_up(tab, k, pct), 4) for k, _l in REACH_HORIZONS}
    base = {k: (_r(_share_up(spy_tab, k, pct), 4) if spy_tab else None) for k, _l in REACH_HORIZONS}
    key, label = core.within(p, REACH_HORIZONS)
    return {"pct": _r(pct), "price": _r(last * (1 + pct / 100.0)), "p": p, "base": base, "within": label,
            "within_key": key}


def _reach_text(what, r):
    return core.reach_text(what, r, money=_usd, who=WHO, base_label=BASE_LABEL)


def levels(bars, tab, spy_tab, *, avg_price=None, atr_pct=None):
    """Levels by time frame (half touched, one in five reached, half dipped) and the way back to the buying price."""
    last = bars.c[-1]
    rows = []
    for key, n, lab in OUTLOOK_HORIZONS:
        v = tab[key]
        rows.append(core.level_row(key, n, lab, last, 100.0 * (us_odds._quantile(v["hi"], 0.5) - 1),
                                   100.0 * (us_odds._quantile(v["hi"], 0.8) - 1),
                                   100.0 * (1 - us_odds._quantile(v["lo"], 0.5))))
    reasons = [{"tone": "info", "text": "Built from its own daily moves over the last two years%s; a calmer stock gets "
                                        "nearer levels." % ("" if atr_pct is None else
                                                            " (daily range, ATR 14, about %s%% of the price)"
                                                            % core.fmt1(atr_pct))}]
    back = None
    if avg_price and avg_price > last * 1.001:
        back = reach(tab, spy_tab, (avg_price / last - 1) * 100, last)
        back["text"] = _reach_text("Back to your buying price", back)
    return {"available": True, "method": us_odds.METHOD, "as_of": bars.last_date.isoformat(), "close": _r(last),
            "atr_pct": _r(atr_pct), "levels": rows, "text": core.levels_text(rows, money=_usd, who=WHO),
            "reasons": reasons, "back_to_cost": back, "note": OUTLOOK_NOTE % "{:,}".format(PATHS)}


def _odds_block(tab, spy_tab, last):
    up = {p: _share_up(tab, "1m", p) for p in (5, 10)}
    dn = {p: _share_down(tab, "1m", p) for p in (5, 10)}
    base = {"up_10": _share_up(spy_tab, "1m", 10), "down_10": _share_down(spy_tab, "1m", 10),
            "up_5": _share_up(spy_tab, "1m", 5), "down_5": _share_down(spy_tab, "1m", 5),
            "label": BASE_LABEL} if spy_tab else {"label": BASE_LABEL}
    text = ("Within 1 month: %s of the simulated paths touched +10%% (%s) and %s touched -10%% (%s)%s."
            % (core.about(up[10]), _usd(last * 1.1), core.about(dn[10]), _usd(last * 0.9),
               "; the S&P 500 itself (SPY): %s and %s" % (core.about(base["up_10"]), core.about(base["down_10"]))
               if spy_tab else ""))
    return {"available": True, "method": us_odds.METHOD, "horizon": "1 month",
            "up_5": _r(up[5], 4), "up_10": _r(up[10], 4), "down_5": _r(dn[5], 4), "down_10": _r(dn[10], 4),
            "prices": {"up_5": _r(last * 1.05), "up_10": _r(last * 1.1), "down_5": _r(last * 0.95),
                       "down_10": _r(last * 0.9)},
            "base_rate": {k: (_r(v, 4) if k != "label" else v) for k, v in base.items()}, "text": text,
            "calibration": us_odds.CALIBRATION_NOTE}


# ------------------------------------------------------------------ one holding

def _info(rows_by):
    return lambda t: rows_by.get(t) or {}


def _brief(price, tech):
    from nsetrader.us.analyze import TREND_WORDS
    ind = (tech or {}).get("indicators") or {}
    last = price.get("last")
    parts = []
    if tech and tech.get("available") and last:
        known = [(n, ind.get(k)) for n, k in (("50", "ema50"), ("200", "ema200")) if ind.get(k)]
        above = [n for n, e in known if last > e]
        below = [n for n, e in known if last <= e]
        bits = []
        if len(above) == 2:
            bits.append("above its 50- and 200-day averages")
        elif len(below) == 2:
            bits.append("below its 50- and 200-day averages")
        elif above and below:
            bits.append("above its %s-day average, below its %s-day" % (above[0], below[0]))
        if not ind.get("ema200"):
            bits.append("too little history for a 200-day average")
        if ind.get("rsi14") is not None:
            bits.append("RSI %d" % round(ind["rsi14"]))
        head = TREND_WORDS.get(tech.get("trend"), "No clear trend")
        parts.append(head + (": " + ", ".join(bits) if bits else "") + ".")
    f52 = price.get("from_52w_high_pct")
    if f52 is not None:
        if f52 >= -0.05:
            parts.append("At its 52-week high.")
        elif (price.get("position_52w") or 1) <= 0.02:
            parts.append("At its 52-week low.")
        else:
            parts.append("%s%% below its 52-week high." % core.fmt1(-f52))
    if ind.get("vs_spy_3m_pp") is not None:
        d = ind["vs_spy_3m_pp"]
        parts.append("%s the S&P 500 by %s points over 3 months." % ("Ahead of" if d >= 0 else "Behind", core.fmt1(abs(d))))
    return " ".join(parts)


def _flags(row, price, tech):
    out = []
    w = row.get("weight_pct")
    if w is not None and w > CONCENTRATION_PCT:
        out.append({"tone": "warn", "text": "%s%% of the portfolio" % core.fmt1(w)})
    p = row.get("pnl_pct")
    if p is not None and p <= DRAWDOWN_PCT:
        out.append({"tone": "warn", "text": "Down %s%% on your buying price" % core.fmt1(-p)})
    ind = (tech or {}).get("indicators") or {}
    last = price.get("last")
    if last and ind.get("ema200") and last < ind["ema200"]:
        out.append({"tone": "warn", "text": "Below its 200-day average"})
    f52, lo = price.get("from_52w_high_pct"), price.get("low_52w")
    if f52 is not None and f52 > -NEAR_52W_PCT:
        out.append({"tone": "good", "text": "At its 52-week high" if f52 >= -0.05
                    else "Within %d%% of its 52-week high" % NEAR_52W_PCT})
    elif last and lo and (last / lo - 1) * 100 < NEAR_52W_PCT:
        out.append({"tone": "warn", "text": "Within %d%% of its 52-week low" % NEAR_52W_PCT})
    rsi = ind.get("rsi14")
    if rsi is not None and rsi >= 75:
        out.append({"tone": "info", "text": "RSI %d: stretched after a fast rise" % round(rsi)})
    elif rsi is not None and rsi <= 25:
        out.append({"tone": "info", "text": "RSI %d: stretched after a fast fall" % round(rsi)})
    if row.get("held_days") is not None and row["held_days"] > LONG_TERM_DAYS:
        out.append({"tone": "info", "text": "Held over 24 months (long-term for Indian tax on foreign shares)"})
    return out


def _base_row(h, info):
    return {"symbol": h["symbol"], "name": info.get("name"), "sector": info.get("sector") or "Other",
            "etf": bool(info.get("etf")), "qty": h["qty"],
            "avg_price": h["avg_price"], "buy_date": h.get("buy_date"), "held_days": None, "price": None,
            "invested": _r(h["qty"] * h["avg_price"]), "value": None, "pnl": None, "pnl_pct": None,
            "day_change_pct": None, "day_pnl": None, "weight_pct": None, "view": None, "year": None,
            "outlook": None, "currency": "USD", "analyze_url": "#analyze/us/" + h["symbol"], "error": None}


def _one(h, bars, spy, spy_tab, info, today):
    from nsetrader.us import analyze as us_an
    row = _base_row(h, info)
    if h.get("buy_date"):
        try:
            row["held_days"] = (today - dt.date.fromisoformat(h["buy_date"])).days
        except ValueError:
            pass
    if isinstance(bars, Exception) or bars is None or not len(bars):
        row["error"] = "No prices: %s" % (_plain(bars) if isinstance(bars, Exception) else "no daily bars")
        return row
    price = us_an.price_block(bars)
    row["price"] = price
    last, prev = price["last"], price.get("prev_close")
    q = h["qty"]
    row.update(value=_r(q * last), pnl=_r(q * (last - h["avg_price"])), pnl_pct=_r((last / h["avg_price"] - 1) * 100))
    if prev:
        row["day_change_pct"] = price.get("change_pct")
        row["day_pnl"] = _r(q * (last - prev))
    try:
        tech = us_an.technical(bars, spy=spy)
    except Exception as exc:  # noqa: BLE001
        tech = {"available": False, "reason": _plain(exc)}
    try:
        tab = _table(bars)
    except Exception as exc:  # noqa: BLE001 - too little history to simulate
        tab, tab_err = None, _plain(exc)
    odds_b = _odds_block(tab, spy_tab, last) if tab else {"available": False, "reason": tab_err}
    row["view"] = {"label": tech.get("label") if tech.get("available") else "Not available",
                   "score": tech.get("score"), "trend": tech.get("trend"), "brief": _brief(price, tech),
                   "rsi": (tech.get("indicators") or {}).get("rsi14"),
                   "smc": {"available": False, "bias": None, "summary": None, "evidence_note": None},
                   "levels": {"support": None, "resistance": None}, "odds": odds_b, "flags": [],
                   "reason": None if tech.get("available") else tech.get("reason"), "data_note": None,
                   "horizon": "1 month"}
    spy_by = dict(zip(spy.d, spy.c)) if spy is not None else {}
    row["year"] = core.year_view(list(bars.c), list(bars.d), spy_by, index=core.SP500,
                                 from_high_pct=price.get("from_52w_high_pct"))
    if tab:
        row["outlook"] = levels(bars, tab, spy_tab, avg_price=h["avg_price"],
                                atr_pct=(tech.get("indicators") or {}).get("atr_pct"))
    else:
        row["outlook"] = {"available": False, "reason": tab_err, "note": OUTLOOK_NOTE % "{:,}".format(PATHS)}
    row["_tech"] = tech
    return row


def _safe_one(h, bars, spy, spy_tab, info, today):
    try:
        return _one(h, bars, spy, spy_tab, info, today)
    except Exception as exc:  # noqa: BLE001 - one holding never fails the page
        row = _base_row(h, info)
        row["error"] = "No view: the reading failed (%s)" % type(exc).__name__
        return row


def _fetch(tickers, now, source, budget_s, etfs=()):
    out = {}
    pool = cf.ThreadPoolExecutor(max_workers=min(6, max(1, len(tickers))), thread_name_prefix="us-holdings")
    try:
        futs = {pool.submit(prices.load, t, now=now, source=source,
                            assetclass="etf" if t in etfs else "stocks"): t for t in tickers}
        futs[pool.submit(prices.load, "SPY", now=now, source=source, assetclass="etf")] = "SPY"
        done, pending = cf.wait(futs, timeout=budget_s)
        for f in done:
            try:
                out[futs[f]] = f.result()
            except Exception as exc:  # noqa: BLE001
                out[futs[f]] = exc
        for f in pending:
            out[futs[f]] = TimeoutError("the prices did not arrive within %d s" % budget_s)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def _rows_by(source):
    try:
        return {r["ticker"]: r for r in search.rows(source=source)}
    except Exception:  # noqa: BLE001 - names and sectors are extras
        return {}


def view(portfolio, *, now=None, source=None, budget_s=90):
    """The holdings view of a US portfolio, in the same shape as nsetrader.holdings.view (dollars, ET)."""
    t0 = time.time()
    n = market.now_et(now)
    today = n.date()
    holdings = list(portfolio.get("holdings") or [])
    st = market.market_status(n)
    notes, warnings = [], []
    tickers = [h["symbol"] for h in holdings]
    rows_by = _rows_by(source) if tickers else {}
    etfs = {t for t in tickers if (rows_by.get(t) or {}).get("etf")}
    bars = _fetch(tickers, now, source, budget_s, etfs) if tickers else {}
    spy = bars.get("SPY")
    if isinstance(spy, Exception) or spy is None:
        if tickers:
            notes.append("SPY bars unavailable (%s): no S&P 500 comparison or base rate." % (
                _plain(spy) if isinstance(spy, Exception) else "no bars"))
        spy, spy_tab = None, None
    else:
        try:
            spy_tab = _table(spy)
        except Exception:  # noqa: BLE001
            spy_tab = None
    info = _info(rows_by)
    rows = [_safe_one(h, bars.get(h["symbol"]), spy, spy_tab, info(h["symbol"]), today) for h in holdings]
    priced = [r for r in rows if r["value"] is not None]
    value = sum(r["value"] for r in priced)
    invested = sum(r["invested"] for r in priced)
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
        warnings.append("%s is %s%% of the portfolio's value." % (largest["symbol"], core.fmt1(largest["value"] / value * 100)))
    live = st.get("state") == "open"
    notes.append(("Prices are delayed daily closes (Nasdaq, then CNBC); the page refreshes every %d seconds while NYSE "
                  "is open." % REFRESH_OPEN_S) if live else "%s: prices are the last session's close." % st.get("text", "NYSE is closed"))
    notes.append(LRS_NOTE)
    as_of = max((r["price"]["as_of"] for r in priced if r["price"].get("as_of")), default=None)
    summary = {"invested": _r(invested), "value": _r(value), "pnl": _r(value - invested),
               "pnl_pct": _r((value / invested - 1) * 100) if invested else None,
               "day_pnl": _r(day_pnl), "day_pnl_pct": _r(day_pnl / prev_value * 100) if prev_value else None,
               "count": len(rows), "priced": len(priced),
               "gainers": sum(1 for r in priced if (r["pnl"] or 0) > 0),
               "losers": sum(1 for r in priced if (r["pnl"] or 0) < 0), "sectors": sec_rows,
               "largest": {"symbol": largest["symbol"], "weight_pct": largest["weight_pct"]} if largest else None}
    # the page's clock and market pill read the NSE fields; the US state is said in its own words
    market_b = {"state": st.get("state") if st.get("state") in ("open", "closed", "holiday") else "closed",
                "text": st.get("text"), "exchange": "NYSE", "us": st}
    return {"ok": True, "kind": "us-holdings-view", "market_code": "us", "currency": "USD",
            "generated_at": n.replace(microsecond=0).isoformat(), "as_of": as_of, "market": market_b, "live": live,
            "refresh_s": REFRESH_OPEN_S if live else None, "summary": summary, "rows": rows,
            "providers": sorted({r["price"].get("provider") for r in priced if r["price"].get("provider")}),
            "notes": notes, "warnings": warnings, "note": NOTE, "disclaimer": DISCLAIMER_ALL,
            "seconds": round(time.time() - t0, 2)}


# ------------------------------------------------------------------ targets and the long-term record (slower)

def _fund(f):
    """nsetrader.us.fundamentals.for_cik's block in outlookcore's form."""
    if not f:
        return None
    if f.get("error"):
        return {"available": False, "score": None, "reason": f["error"]}
    checks = f.get("checks") or []
    have = [c for c in checks if c.get("score") is not None]
    cov = f.get("coverage")
    score = f.get("score")
    if score is None or cov is None or cov < FUND_MIN_COVERAGE:
        return {"available": False, "score": None,
                "reason": "only %d of %d SEC checks had data" % (len(have), len(checks)) if checks else "no SEC data"}
    label = "Strong" if score >= 75 else "Good" if score >= 60 else "Mixed" if score >= 45 else "Weak"

    def lab(name):
        return name if name[:2].isupper() else name[:1].lower() + name[1:]
    parts = [{"label": lab(c["name"]), "ratio": c["score"], "detail": c.get("text") or ""} for c in have]
    return {"available": True, "score": score, "label": label, "source": "sec",
            "coverage_text": ", %d of %d SEC checks measured" % (len(have), len(checks)), "parts": parts}


def long_term(bars, spy, *, fund=None, analysts_text=None):
    """The long-term record of one US stock: outlookcore.long_term against the S&P 500 (SPY) with the SEC score."""
    closes = list(bars.c) if bars is not None else []
    dates = list(bars.d) if bars is not None else []
    spy_by = dict(zip(spy.d, spy.c)) if spy is not None else {}
    return core.long_term(closes, dates, spy_by, fund=_fund(fund), analysts_text=analysts_text, index=core.SP500)


def _one_target(t, name, last, tab, spy_tab, source):
    from nsetrader.us import analysts as us_analysts
    b = us_analysts.analysts(t, name=name, last_price=last, source=source, budget_s=20, headlines=False,
                             use_gemini=False)
    tg = b.get("targets") or {}
    ind_ = b.get("indicator") or {}
    out = {"n": tg.get("n") or 0, "median": tg.get("median"), "low": tg.get("low"), "high": tg.get("high"),
           "upside_pct": tg.get("upside_pct"), "counted": ind_.get("text"), "label": ind_.get("label"),
           "sources": [s["name"] for s in b.get("sources") or [] if s.get("ok")], "reach": None}
    if out["median"]:
        up = out["upside_pct"]
        out["text"] = ("Brokers' targets: median %s (%s%% from %s), %d target%s from %s to %s."
                       % (_usd(out["median"]), "%+.1f" % up if up is not None else "?", _usd(last), out["n"],
                          "" if out["n"] == 1 else "s", _usd(out["low"]), _usd(out["high"])))
        if tab and last and up is not None:
            if up > 0.1:
                r = reach(tab, spy_tab, up, last)
                r["price"] = _r(out["median"])
                r["text"] = _reach_text("The median target", r) + " Brokers usually set targets 12 months ahead."
            else:
                r = {"pct": _r(up), "price": out["median"], "p": {}, "base": {}, "within": None, "within_key": None,
                     "text": "The median target is %s the last price (%s)." % ("at" if up > -0.1 else "below",
                                                                               core.pct(up))}
            out["reach"] = r
    else:
        out["text"] = "No recent broker targets on the free sites checked."
    return out


def targets(portfolio, *, now=None, source=None, budget_s=90, read_sites=True):
    """{"targets": {ticker: {...}}, "long_term": {ticker: {...}}, "note", "long_note", "notes", "seconds"}: brokers'
    published targets (structured sites only: no headlines, no Gemini) with how soon half of the simulated paths
    touched the median, and the long-term record from the SEC fundamentals score and two years of prices against
    the S&P 500. read_sites=False (mock mode, tests) reads no site: no targets, no SEC, prices only."""
    from nsetrader.us import fundamentals as us_fund
    t0 = time.time()
    tickers = [h["symbol"] for h in portfolio.get("holdings") or []]
    rows_by = _rows_by(source) if tickers else {}
    bars = _fetch(tickers, now, source, min(45, budget_s),
                  {t for t in tickers if (rows_by.get(t) or {}).get("etf")}) if tickers else {}
    spy = bars.get("SPY")
    spy = None if isinstance(spy, Exception) else spy
    try:
        spy_tab = _table(spy) if spy is not None else None
    except Exception:  # noqa: BLE001
        spy_tab = None
    info = _info(rows_by)
    out, funds, missing = {}, {}, []
    tabs = {}
    for t in tickers:
        b = bars.get(t)
        if b is not None and not isinstance(b, Exception) and len(b):
            try:
                tabs[t] = _table(b)
            except Exception:  # noqa: BLE001
                tabs[t] = None

    def last_of(t):
        b = bars.get(t)
        return b.c[-1] if b is not None and not isinstance(b, Exception) and len(b) else None

    def job_t(t):
        return _one_target(t, info(t).get("name"), last_of(t), tabs.get(t), spy_tab, source)

    def job_f(t):
        row = info(t)
        if row.get("etf"):
            return {"error": ETF_NO_FUNDAMENTALS}
        if not row.get("cik"):
            return {"error": "no SEC company id (CIK) for %s" % t}
        try:
            return us_fund.for_cik(row["cik"], source=source, price=last_of(t),
                                   financial=(row.get("sector") or "") == "Financials")
        except Exception as exc:  # noqa: BLE001
            return {"error": _plain(exc)}

    if read_sites and tickers:
        pool = cf.ThreadPoolExecutor(max_workers=min(6, 2 * len(tickers)), thread_name_prefix="us-holdings-targets")
        try:
            futs = {}
            for t in tickers:
                futs[pool.submit(job_t, t)] = ("t", t)
                futs[pool.submit(job_f, t)] = ("f", t)
            done, pending = cf.wait(futs, timeout=budget_s)
            for f in done:
                kind, t = futs[f]
                try:
                    res = f.result()
                except Exception as exc:  # noqa: BLE001
                    res = {"n": 0, "text": "The analyst sites could not be read (%s)." % type(exc).__name__} \
                        if kind == "t" else {"error": type(exc).__name__}
                (out if kind == "t" else funds)[t] = res
            missing = sorted({futs[f][1] for f in pending if futs[f][0] == "t"})
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    long_ = {}
    for t in tickers:
        b = bars.get(t)
        b = None if isinstance(b, Exception) else b
        fund = funds.get(t) if read_sites else {"error": "the filings are not read in this mode"}
        try:
            long_[t] = long_term(b, spy, fund=fund, analysts_text=(out.get(t) or {}).get("counted"))
        except Exception as exc:  # noqa: BLE001
            long_[t] = {"available": False, "label": "Not enough data", "reasons": [], "note": LONG_NOTE,
                        "summary": "The long-term reading failed (%s)." % type(exc).__name__}
    notes = ["No answer within %d s for %s." % (budget_s, ", ".join(missing))] if missing else []
    late = [t for t in tickers if read_sites and t not in funds]
    if late:
        notes.append("SEC fundamentals did not arrive within %d s for %s; their long-term record uses the prices "
                     "only." % (budget_s, ", ".join(late)))
    return {"targets": out, "long_term": long_, "note": TARGETS_NOTE, "long_note": LONG_NOTE, "notes": notes,
            "seconds": round(time.time() - t0, 2)}
