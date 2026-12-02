"""One page about one US stock (docs/design/analysts.md §5). US ONLY: NYSE / Nasdaq, dollars, New York time.

    analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None, offline=None, deadline_s=None) -> dict
    format_text(result) -> str

Pipeline (each block fails soft with {"available": false, "reason"}; the rest still comes back):

  Search        nsetrader.us.search.resolve (S&P 100, then SEC's tickers; ambiguous / not found -> ok: false)
  Prices        nsetrader.us.prices.load (Nasdaq, then CNBC), plus SPY for the base rate
  Technical     trend (EMA 20/50/200), RSI 14, ATR %, volume, 52-week range, 3-month return vs SPY and the picker's
                setups (engine.detect): a 0-100 score and a label
  SMC           nsetrader.us.smc: Smart Money Concepts on the daily bars (structure, order blocks, fair value gaps,
                liquidity, premium / discount), in dollars, with the US evidence note; descriptive only
  Odds          nsetrader.us.odds (block bootstrap of the stock's own bars; SPY as the base rate): the ONLY source of
                probabilities on this page
  Fundamentals  SEC company facts (nsetrader.us.fundamentals.for_cik): 0-100 with coverage
  Analysts      nsetrader.us.analysts (Nasdaq, Finviz, StockAnalysis, Zacks, headlines; Gemini sums them up)
  13F           nsetrader.us.copycat: what notable 13F filers did last quarter
  News          nsetrader.us.news.headlines (Nasdaq RSS), tagged
  Verdict       technical, fundamentals, 13F and news as in the picker (docs/design/us.md §5 step 8), shown beside
                the odds; analysts are shown apart and do not vote
  Summary       nsetrader.stocksummary (Gemini, rules without a key) with the Nasdaq company description

Nothing here changes a probability. Every result carries nsetrader.DISCLAIMER + the US line and the LRS note.
"""

import datetime as _dt
import os
import threading
import time

from nsetrader import DISCLAIMER, stocksummary
from nsetrader.us import analysts as us_analysts
from nsetrader.us import copycat, engine, market, news, prices, search
from nsetrader.us import fundamentals as us_fund
from nsetrader.us import odds as us_odds
from nsetrader.us import smc as us_smc
from nsetrader.us.pick import DISCLAIMER_US, LRS_NOTE, load_universe
from nsetrader.us.sources import Source

__all__ = ["analyze", "format_text", "STAGES", "KEYS", "HORIZONS", "AnalyzeError"]

STAGES = ("Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "Analysts", "13F", "News", "Verdict", "Summary")
HORIZONS = ("1d", "1w", "2w", "1m", "3m")
KEYS = ("ok", "kind", "market", "generated_at", "query", "ticker", "name", "sector", "industry", "cik", "alternatives",
        "price", "market_status", "summary", "analysts", "odds", "technical", "smc", "fundamentals", "copycat", "news",
        "verdict", "chart", "warnings", "notes", "data", "disclaimer")
CHART_BARS = 260
DEFAULT_PCT = 5.0
TIMEOUTS = {"prices": 40.0, "fundamentals": 45.0, "analysts": 30.0, "copycat": 45.0, "news": 20.0, "profile": 15.0}
HONESTY = ("The chances come from this stock's own price history only; the verdict and the analysts are shown beside "
           "them and never change them.")


class AnalyzeError(ValueError):
    """Bad input (empty query, unknown horizon, target out of range)."""


class _Task(object):
    def __init__(self, fn, *a, **kw):
        self.result, self.error, self.done = None, None, threading.Event()
        self.t0 = time.time()
        self.elapsed = None
        threading.Thread(target=self._run, args=(fn, a, kw), daemon=True).start()

    def _run(self, fn, a, kw):
        try:
            self.result = fn(*a, **kw)
        except BaseException as exc:  # noqa: BLE001
            self.error = exc
        finally:
            self.elapsed = round(time.time() - self.t0, 2)
            self.done.set()

    def get(self, timeout):
        self.done.wait(max(0.0, timeout - (time.time() - self.t0)))
        if not self.done.is_set():
            return None, "no answer within %d s" % timeout
        if self.error is not None:
            return None, (str(self.error) or type(self.error).__name__)[:200]
        return self.result, None


def _prog(progress, stage, done, total, msg=""):
    if progress:
        try:
            progress(stage, done, total, msg)
        except Exception:  # noqa: BLE001
            pass


def _r(x, dp=2):
    return round(float(x), dp) if x is not None else None


def _usd(x, dp=2):
    return market.format_usd(x, dp) if x is not None else "—"


def _validate(query, target_pct, horizon):
    q = " ".join(str(query or "").split())
    if len(q) < 1:
        raise AnalyzeError("Type a US ticker or company name, like AAPL or Apple.")
    if len(q) > 60:
        raise AnalyzeError("Type at most 60 characters.")
    if horizon not in HORIZONS:
        raise AnalyzeError("horizon must be one of: %s." % ", ".join(HORIZONS))
    if target_pct is not None:
        try:
            target_pct = float(target_pct)
        except (TypeError, ValueError):
            raise AnalyzeError("Target % must be a number.")
        if not 0 < target_pct <= 50:
            raise AnalyzeError("Target % must be more than 0 and at most 50.")
    return q, target_pct


# ------------------------------------------------------------------ blocks

def price_block(bars):
    i = len(bars) - 1
    last, prev = bars.c[i], bars.c[i - 1] if i >= 1 else None
    lo = min(bars.l[max(0, i - 251):i + 1])
    hi = max(bars.h[max(0, i - 251):i + 1])
    s = market.session(bars.d[i])
    close_dt = _dt.datetime.combine(bars.d[i], s[1] if s else market.CLOSE, market.ET)
    return {"available": True, "last": _r(last), "prev_close": _r(prev), "change": _r(last - prev) if prev else None,
            "change_pct": _r(100.0 * (last / prev - 1)) if prev else None, "date": bars.d[i].isoformat(),
            "as_of": close_dt.isoformat(), "as_of_text": "Close " + market.format_et_ist(close_dt),
            "high_52w": _r(hi), "low_52w": _r(lo), "from_52w_high_pct": _r(100.0 * (last / hi - 1)) if hi else None,
            "position_52w": _r((last - lo) / (hi - lo), 3) if hi > lo else None, "provider": bars.provider,
            "currency": "USD", "note": bars.note}


TREND_POINTS = {"strong_up": 35, "up": 28, "mixed": 15, "down": 0, "unknown": 10}
TREND_WORDS = {"strong_up": "Strong uptrend", "up": "Uptrend", "mixed": "Mixed", "down": "Downtrend",
               "unknown": "Not enough history"}


def technical(bars, spy=None):
    """Trend 35, momentum (RSI) 20, relative strength vs SPY 20, volume 10, position in the 52-week range 15."""
    ts = engine.technical_summary(bars)
    i = len(bars) - 1
    parts = {"trend": TREND_POINTS.get(ts["trend"], 10)}
    rsi = ts.get("rsi")
    parts["momentum"] = 0 if rsi is None else 20 if 50 <= rsi <= 70 else 14 if 45 <= rsi < 50 or 70 < rsi <= 78 \
        else 6 if 35 <= rsi < 45 else 2
    ret3 = 100.0 * (bars.c[i] / bars.c[i - 63] - 1) if i >= 63 else None
    rs = None
    if spy is not None and len(spy) > 63 and ret3 is not None:
        spy_ret = 100.0 * (spy.c[-1] / spy.c[-64] - 1)
        rs = ret3 - spy_ret
        parts["relative_strength"] = 20 if rs >= 5 else 14 if rs >= 0 else 7 if rs >= -5 else 0
    rv = ts.get("rvol")
    parts["volume"] = 10 if rv and rv >= 1.2 else 6 if rv and rv >= 0.8 else 3
    pos = None
    if ts.get("high_52w") and ts.get("low_52w") and ts["high_52w"] > ts["low_52w"]:
        pos = (bars.c[i] - ts["low_52w"]) / (ts["high_52w"] - ts["low_52w"])
        parts["range"] = 15 if pos >= 0.75 else 10 if pos >= 0.5 else 5 if pos >= 0.25 else 2
    full = 35 + 20 + 10 + (20 if "relative_strength" in parts else 0) + (15 if "range" in parts else 0)
    score = int(round(100.0 * sum(parts.values()) / full))
    label = "Bullish" if score >= 60 else "Bearish" if score <= 40 else "Neutral"
    setups = []
    try:
        for s in engine.detect(bars):
            setups.append({"id": s.get("id"), "label": engine.SETUP_LABELS.get(s.get("id"), s.get("id")),
                           "mode": s.get("mode"), "entry": s.get("entry"), "stop": s.get("stop"),
                           "score": s.get("score")})
    except Exception:  # noqa: BLE001 - the setups are extra
        setups = []
    signals = [
        {"name": "Trend", "value": TREND_WORDS.get(ts["trend"], ts["trend"]), "detail": ts.get("trend_text"),
         "ok": ts["trend"] in ("strong_up", "up")},
        {"name": "RSI (14)", "value": "%.1f" % rsi if rsi is not None else "—",
         "detail": "momentum zone 50-70" if rsi is not None and 50 <= rsi <= 70 else
         ("overbought above 70" if rsi and rsi > 70 else "below 50"), "ok": rsi is not None and 50 <= rsi <= 70},
        {"name": "vs S&P 500 (3 months)", "value": "%+.1f pp" % rs if rs is not None else "—",
         "detail": "3-month return %+.1f%%" % ret3 if ret3 is not None else None, "ok": rs is not None and rs >= 0},
        {"name": "Volume", "value": "%.2f× average" % rv if rv else "—", "detail": "last session vs the 20 before",
         "ok": bool(rv and rv >= 1.0)},
        {"name": "52-week range", "value": "%d%% of the way up" % round(100 * pos) if pos is not None else "—",
         "detail": "%s to %s" % (_usd(ts.get("low_52w")), _usd(ts.get("high_52w"))), "ok": pos is not None and pos >= 0.5},
    ]
    summary = "%s (%d/100): %s; RSI %s; %s the S&P 500 over 3 months." % (
        label, score, TREND_WORDS.get(ts["trend"], ts["trend"]).lower(), "%.0f" % rsi if rsi is not None else "—",
        ("%.1f pp ahead of" % rs) if rs is not None and rs >= 0 else ("%.1f pp behind" % abs(rs)) if rs is not None
        else "not compared with")
    return {"available": True, "score": score, "label": label, "trend": ts["trend"], "parts": parts,
            "indicators": {"rsi14": rsi, "atr_pct": ts.get("atr_pct"), "rvol": rv, "ema20": ts.get("ema20"),
                           "ema50": ts.get("ema50"), "ema200": ts.get("ema200"), "return_3m_pct": _r(ret3, 1),
                           "vs_spy_3m_pp": _r(rs, 1)},
            "high_52w": ts.get("high_52w"), "low_52w": ts.get("low_52w"), "signals": signals, "setups": setups,
            "summary": summary}


def chart_block(bars, n=CHART_BARS):
    k = max(0, len(bars) - n)
    I = engine._ind_for(bars)
    out = []
    for j in range(k, len(bars)):
        out.append({"time": bars.d[j].isoformat(), "open": _r(bars.o[j]), "high": _r(bars.h[j]), "low": _r(bars.l[j]),
                    "close": _r(bars.c[j]), "volume": int(bars.v[j] or 0), "ema20": _r(I.ema20[j]),
                    "ema50": _r(I.ema50[j]), "ema200": _r(I.ema200[j])})
    return {"available": True, "interval": "1d", "bars": out, "provider": bars.provider, "currency": "USD"}


def verdict(tech, fund, copy, newsig):
    """The picker's four signals (docs/design/us.md §5 step 8) with the page's technical score."""
    parts = {}
    if tech.get("available"):
        parts["technical"] = 1 if tech["score"] >= 60 else -1 if tech["score"] <= 40 or tech["trend"] == "down" else 0
    else:
        parts["technical"] = None
    if fund and fund.get("available") and (fund.get("coverage") or 0) >= 0.5 and fund.get("score") is not None:
        parts["fundamentals"] = 1 if fund["score"] >= 60 else -1 if fund["score"] < 40 else 0
    else:
        parts["fundamentals"] = None
    if copy and copy.get("available"):
        sc = copy.get("score") or 0
        parts["copycat"] = 1 if sc > 0 else -1 if sc < 0 else 0
    else:
        parts["copycat"] = None
    if newsig and newsig.get("available"):
        parts["news"] = -1 if newsig.get("caution") else 0
    else:
        parts["news"] = None
    have = {k: v for k, v in parts.items() if v is not None}
    if not have:
        return {"label": "Not available", "score": None, "agreement": "0/0", "parts": parts, "text":
                "No signal had data.", "honesty": HONESTY}
    total = sum(have.values())
    label = "Bullish" if total >= 2 else "Bearish" if total <= -1 else "Neutral"
    sign = 1 if total > 0 else (-1 if total < 0 else 0)
    agree = sum(1 for v in have.values() if v == sign and v != 0) if sign else sum(1 for v in have.values() if v == 0)
    names = {"technical": "technical", "fundamentals": "fundamentals", "copycat": "13F filers", "news": "news"}
    words = {1: "supports", 0: "neutral", -1: "against"}
    text = "%s: %d of %d signals with data agree (%s)." % (
        label, agree, len(have), ", ".join("%s %s" % (names[k], words[v]) for k, v in have.items()))
    return {"label": label, "score": total, "agreement": "%d/%d" % (agree, len(have)), "parts": parts, "text": text,
            "honesty": HONESTY,
            "footnote": "Analysts are shown in their own card and do not vote here. None of this changes the chances "
                        "in “How far could it go?”."}


def _facts(name, price, tech, odds_b, fund, an, newsig, copy, v, smc_b=None):
    f = {}
    if price.get("available"):
        f["price"] = "Last close %s (%+.2f%%), %s from the 52-week high of %s" % (
            _usd(price["last"]), price.get("change_pct") or 0, "%.1f%%" % price["from_52w_high_pct"]
            if price.get("from_52w_high_pct") is not None else "—", _usd(price.get("high_52w")))
    if v and v.get("label") not in (None, "Not available"):
        f["verdict"] = "Overall reading %s (%s signals agree)" % (v["label"], v.get("agreement"))
    if an and an.get("available"):
        ind = an.get("indicator") or {}
        s = "Analysts: %s — %s" % (ind.get("label"), ind.get("text"))
        tg = an.get("targets") or {}
        if tg.get("median"):
            s += " Median target %s (%+.1f%%)." % (_usd(tg["median"]), tg.get("upside_pct") or 0)
        f["analysts"] = s
        f["analysts_tone"] = ({"up": "positive", "down": "negative"}.get(ind.get("tone"), "neutral"),
                              "Analysts %s: %s of %s in favour" % (str(ind.get("label")).lower(), ind.get("favor"),
                                                                   ind.get("n")) if ind.get("n") else None)
    q = (odds_b or {}).get("query") or {}
    if q.get("text"):
        base = (q.get("base_rate") or {}).get("text")
        f["odds"] = q["text"] + (" " + base if base else "")
    if tech.get("available"):
        f["technical"] = "Chart: " + tech["summary"]
        f["technical_tone"] = ({"Bullish": "positive", "Bearish": "negative"}.get(tech["label"], "neutral"),
                               "Chart %s, %s" % (tech["label"].lower(), TREND_WORDS.get(tech["trend"], "").lower()))
    if smc_b and smc_b.get("available"):
        f["smc"] = "Smart Money Concepts (descriptive, untested on US history): structure " + (smc_b.get("structure") or "")
    if fund and fund.get("available") and fund.get("score") is not None:
        f["fundamentals"] = "Fundamentals from SEC filings: %s" % (fund.get("text") or "%d/100" % fund["score"])
        f["fundamentals_tone"] = ("positive" if fund["score"] >= 60 else "negative" if fund["score"] < 40 else "neutral",
                                  "Reported results score %d/100" % fund["score"])
    if newsig and newsig.get("available"):
        f["news"] = "News: " + (newsig.get("text") or "")
    if copy and copy.get("available"):
        f["copycat"] = "13F filers: " + (copy.get("text") or "")
    return f


# ------------------------------------------------------------------ the orchestrator

def analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None, offline=None, deadline_s=None):
    q, pct = _validate(query, target_pct, horizon)
    t_start = time.time()
    source = Source(offline=offline)
    gen = market.now_et(now)
    gen_d = {"et": gen.isoformat(timespec="minutes"), "ist": market.to_ist(gen).isoformat(timespec="minutes"),
             "text": market.format_et_ist(gen)}
    timings, warnings, notes = {}, [], []

    _prog(progress, "Search", 0, 1, "Matching “%s” to a US ticker" % q[:40])
    t0 = time.time()
    res = search.resolve(q, source=source)
    timings["search"] = round(time.time() - t0, 2)
    if res["status"] != "ok":
        _prog(progress, "Search", 1, 1, "No single match")
        return {"ok": False, "kind": "us-analysis", "market": "US", "reason": res["status"], "query": q,
                "message": res["message"], "alternatives": res["alternatives"], "generated_at": gen_d,
                "disclaimer": DISCLAIMER + " " + DISCLAIMER_US}
    row = res["row"]
    t = row["ticker"]
    name = row["name"]
    _prog(progress, "Search", 1, 1, "%s (%s)" % (name, t))
    deadline = time.time() + float(deadline_s or (240.0 if os.environ.get("VERCEL") else 600.0))

    # slow pieces that need only the ticker start now
    prof_t = _Task(us_analysts.profile, t, source=source)
    news_t = _Task(news.headlines, t, source=source, now=now, days=14, limit=10)
    copy_t = None
    if not offline or os.path.isdir(os.path.join(offline, "sec")):
        try:
            uni = load_universe("sp100")
        except Exception:  # noqa: BLE001
            uni = []
        if row.get("cik") and not any(r["ticker"] == t for r in uni):
            uni = uni + [{"ticker": t, "name": name, "sector": row.get("sector") or "", "cik": row["cik"],
                          "sec_title": name}]
        copy_t = _Task(copycat.load, source=source, universe_rows=uni, deadline=time.time() + TIMEOUTS["copycat"] - 5)

    _prog(progress, "Prices", 0, 2, "Daily bars for %s and SPY" % t)
    t0 = time.time()
    spy_t = _Task(prices.load, "SPY", now=now, source=source, assetclass="etf")
    bars, perr = None, None
    try:
        bars = prices.load(t, now=now, source=source)
        if len(bars) < 80:
            perr, bars = "only %d daily bars" % len(bars), None
    except Exception as exc:  # noqa: BLE001
        perr = (str(exc) or type(exc).__name__)[:200]
    spy, spy_err = spy_t.get(TIMEOUTS["prices"])
    if spy_err:
        notes.append("SPY could not be loaded (%s): no base rate and no comparison with the S&P 500." % spy_err)
    timings["prices"] = round(time.time() - t0, 2)
    _prog(progress, "Prices", 2, 2, "Daily bars" + ("" if bars is not None else " unavailable"))
    last = bars.c[-1] if bars is not None else None

    an_t = _Task(us_analysts.analysts, t, name=name, last_price=last, now=gen, source=source,
                 budget_s=TIMEOUTS["analysts"] - 2)
    fund_t = None
    if row.get("cik"):
        fund_t = _Task(us_fund.for_cik, row["cik"], source=source, price=last,
                       financial=(row.get("sector") or "") == "Financials")

    if bars is None:
        price = {"available": False, "reason": "No daily prices for %s: %s" % (t, perr)}
        tech = {"available": False, "reason": "no daily prices"}
        smc_b = {"available": False, "reason": "no daily prices", "evidence_note": us_smc.EVIDENCE_NOTE_US,
                 "drawables": {"1d": []}}
        odds_b = {"available": False, "reason": "no daily prices", "method": us_odds.METHOD}
        chart = {"available": False, "reason": "no daily prices"}
        warnings.append("No price data for %s right now (%s): the odds and the chart are missing." % (t, perr))
    else:
        price = price_block(bars)
        _prog(progress, "Technical", 0, 1, "Trend, momentum, the S&P 500, volume, 52-week range")
        t0 = time.time()
        try:
            tech = technical(bars, spy=spy)
        except Exception as exc:  # noqa: BLE001
            tech = {"available": False, "reason": "the technical reading failed (%s)" % exc}
        timings["technical"] = round(time.time() - t0, 2)
        _prog(progress, "SMC", 0, 1, "Structure, order blocks, fair value gaps and liquidity on the daily bars")
        t0 = time.time()
        smc_b = us_smc.analyze(bars)
        timings["smc"] = round(time.time() - t0, 2)
        _prog(progress, "SMC", 1, 1, smc_b.get("structure") or smc_b.get("reason") or "")
        _prog(progress, "Odds", 0, 1, "3,000 paths from %s's own history" % t)
        t0 = time.time()
        try:
            odds_b = us_odds.odds(bars, query={"pct": pct if pct is not None else DEFAULT_PCT, "horizon": horizon},
                                  base_bars=spy, name=name)
            odds_b["query"]["default"] = pct is None
        except Exception as exc:  # noqa: BLE001
            odds_b = {"available": False, "reason": "the odds could not be computed (%s)" % exc, "method": us_odds.METHOD}
        timings["odds"] = round(time.time() - t0, 2)
        _prog(progress, "Odds", 1, 1, ((odds_b.get("query") or {}).get("text") or odds_b.get("reason") or "")[:120])
        chart = chart_block(bars)
        if bars.note:
            warnings.append(bars.note)

    def wait(task, stage, what, timeout):
        if task is None:
            return None, "not run"
        _prog(progress, stage, 0, 1, what)
        left = max(1.0, min(timeout, deadline - time.time()))
        out, err = task.get(left)
        _prog(progress, stage, 1, 1, what)
        return out, err

    fund, ferr = wait(fund_t, "Fundamentals", "SEC company facts (10-Q / 10-K)", TIMEOUTS["fundamentals"])
    if fund is None:
        fund = {"available": False, "score": None, "reason": ferr if row.get("cik") else
                "no SEC CIK for %s" % t}
    timings["fundamentals"] = fund_t.elapsed if fund_t else 0.0
    an, aerr = wait(an_t, "Analysts", "Nasdaq, Finviz, StockAnalysis, Zacks and headlines", TIMEOUTS["analysts"])
    if an is None:
        an = {"available": False, "reason": "Analysts: %s" % aerr, "views": [], "consensus": [],
              "indicator": {"n": 0, "label": "Not available", "text": aerr}}
    timings["analysts"] = an_t.elapsed
    copy, cerr = wait(copy_t, "13F", "Berkshire Hathaway and five other 13F filers", TIMEOUTS["copycat"])
    copy_sig = copycat.signal(copy, t) if copy else {"available": False, "score": None, "items": [],
                                                     "text": "13F data not loaded (%s)" % (cerr or "offline"),
                                                     "caveat": copycat.CAVEAT}
    timings["copycat"] = copy_t.elapsed if copy_t else 0.0
    newsig, nerr = wait(news_t, "News", "Nasdaq headlines", TIMEOUTS["news"])
    if newsig is None:
        newsig = {"available": False, "items": [], "text": "headlines not available (%s)" % nerr}
    timings["news"] = news_t.elapsed

    _prog(progress, "Verdict", 0, 1, "Technical, fundamentals, 13F and news")
    v = verdict(tech, fund, copy_sig, newsig)
    _prog(progress, "Verdict", 1, 1, v["text"][:120])

    _prog(progress, "Summary", 0, 1, "Summing up the page")
    t0 = time.time()
    prof, _perr = prof_t.get(TIMEOUTS["profile"])
    about = prof or (an.get("profile") if isinstance(an, dict) else None)
    summ = stocksummary.summarize(company=name, ticker=t, market="US (NYSE / Nasdaq)", currency="US dollars",
                                  facts=_facts(name, price, tech, odds_b, fund, an, newsig, copy_sig, v, smc_b),
                                  about=about)
    timings["summary"] = round(time.time() - t0, 2)
    _prog(progress, "Summary", 1, 1, summ["engine"])

    for blk, label in ((fund, "Fundamentals"), (an, "Analysts")):
        if not blk.get("available"):
            warnings.append("%s: %s" % (label, blk.get("reason") or "not available"))
    warnings.extend((odds_b.get("warnings") or []) if isinstance(odds_b, dict) else [])
    st = market.market_status(now)
    if st.get("warning"):
        warnings.insert(0, st["warning"])
    timings["total"] = round(time.time() - t_start, 2)
    result = {
        "ok": True, "kind": "us-analysis", "market": "US", "generated_at": gen_d, "query": q, "ticker": t,
        "name": name, "sector": row.get("sector") or (prof or {}).get("sector"), "industry": (prof or {}).get("industry"),
        "cik": row.get("cik"), "alternatives": res.get("alternatives") or [], "price": price, "market_status": st,
        "summary": summ, "analysts": an, "odds": odds_b, "technical": tech, "smc": smc_b, "fundamentals": fund, "copycat": copy_sig,
        "news": newsig, "verdict": v, "chart": chart, "warnings": [w for i, w in enumerate(warnings) if w and w not in warnings[:i]],
        "notes": {"lrs": LRS_NOTE, "probability": us_odds.CALIBRATION_NOTE, "analysts": an.get("note")},
        "data": {"providers": [bars.provider] if bars is not None else [], "timings_s": timings, "offline": bool(offline),
                 "notes": notes, "price_error": perr},
        "disclaimer": DISCLAIMER + " " + DISCLAIMER_US,
    }
    return {k: result[k] for k in KEYS}


# ------------------------------------------------------------------ text (the CLI)

def format_text(res):
    if not res.get("ok"):
        lines = [res.get("message") or "No analysis."]
        for a in res.get("alternatives") or []:
            lines.append("  %-7s %s" % (a["ticker"], a["name"]))
        lines.append(res.get("disclaimer", ""))
        return "\n".join(lines)
    p, L = res["price"], []
    L.append("%s (%s) · %s" % (res["name"], res["ticker"], res.get("sector") or "US stock"))
    if p.get("available"):
        L.append("  %s  %+.2f (%+.2f%%)  · %s · 52w %s - %s" % (_usd(p["last"]), p.get("change") or 0,
                                                            p.get("change_pct") or 0, p["as_of_text"],
                                                            _usd(p["low_52w"]), _usd(p["high_52w"])))
    s = res["summary"]
    L += ["", "SUMMARY (%s)" % s["engine"], "  " + s["text"]]
    a = res["analysts"]
    L += ["", "WHAT ANALYSTS SAY"]
    if a.get("available"):
        ind = a["indicator"]
        L.append("  %s · %s" % (ind["label"], ind["text"]))
        tg = a.get("targets") or {}
        if tg.get("median"):
            L.append("  Median target %s (%+.1f%%), range %s - %s (%d targets)" % (
                _usd(tg["median"]), tg.get("upside_pct") or 0, _usd(tg["low"]), _usd(tg["high"]), tg["n"]))
        for c in a.get("consensus") or []:
            L.append("  %s: %s analysts%s" % (c["source"], c["n"], ", consensus %s" % c["label"] if c.get("label") else ""))
        for vw in a["views"][:12]:
            L.append("    %-26s %-18s %-9s %10s  %s  (%s)" % (vw["firm"][:26], (vw.get("rating") or "—")[:18],
                                                         vw.get("stance") or "—", _usd(vw.get("target")),
                                                         vw.get("date") or "", vw.get("source")))
        L.append("  " + a["summary"]["text"])
        L.append("  " + a["note"])
    else:
        L.append("  " + (a.get("reason") or "not available"))
    v = res["verdict"]
    L += ["", "VERDICT", "  " + v["text"], "  " + v["honesty"]]
    o = res["odds"]
    L += ["", "HOW FAR COULD IT GO? (from its own history, not a forecast)"]
    if o.get("available"):
        q = o["query"]
        L.append("  " + q["text"])
        if q.get("base_rate"):
            L.append("  Base rate: " + q["base_rate"]["text"])
        if (q.get("history") or {}).get("text"):
            L.append("  " + q["history"]["text"])
        L.append("  " + us_odds.CALIBRATION_NOTE)
    else:
        L.append("  " + o.get("reason", ""))
    t = res["technical"]
    L += ["", "TECHNICAL + SMC", "  " + (t.get("summary") or t.get("reason") or "")]
    sm = res.get("smc") or {}
    if sm.get("available"):
        L.append("  SMC (1D): " + (sm.get("summary") or ""))
    else:
        L.append("  SMC: " + (sm.get("reason") or "not available"))
    f = res["fundamentals"]
    L += ["", "FUNDAMENTALS (SEC)", "  " + ("%s/100, coverage %d%%: %s" % (f["score"], round(100 * (f.get("coverage") or 0)),
                                                                         f.get("text") or "")
                                          if f.get("available") else f.get("reason") or "not available")]
    L += ["", "13F FILERS", "  " + (res["copycat"].get("text") or "")]
    n = res["news"]
    L += ["", "NEWS", "  " + (n.get("text") or "")]
    for it in (n.get("items") or [])[:5]:
        L.append("    - " + it["title"])
    if res["warnings"]:
        L += ["", "WARNINGS"] + ["  - " + w for w in res["warnings"]]
    L += ["", res["notes"]["lrs"], res["disclaimer"]]
    return "\n".join(L)
