"""One page about one NSE stock: price, honest upside odds, technical + SMC, fundamentals, news, big money and a
verdict (DESIGN.md §10; method: docs/research/stock-analysis-method.md).

    analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None) -> dict      shape: DESIGN §10.3
    format_text(result) -> str                                                            what the CLI prints

`query` is a company name ("reliance", "tata motors", "m&m") or a symbol ("RELIANCE.NS", "NSE:TCS"); it goes
through nsetrader.search.resolve. A name that matches nothing, or several stocks about equally ("tata motors",
"bajaj"), returns {"ok": false, "kind": "analysis", "reason": "not_found" | "ambiguous", "query", "message",
"alternatives": [...], "generated_at", "disclaimer"} instead of an analysis (the page shows a choice).

Pipeline (each block fails soft: {"available": false, "reason"}, and the rest still comes back):

  Search        search.resolve(query)
  Prices        data.get_series(sym, "1d", 730) (the picker's two years), data.index_series("NIFTY 50") for
                relative strength and data.get_series(sym, "15m", 120) for the intraday SMC, in parallel
  Technical     indicators on the last COMPLETED daily bar: trend 30, momentum 20, relative strength 15, SMC
                structure 25, volume 10 points (method doc §5.1), scored over the parts with data; support and
                resistance from confirmed 5/5 swing points and the 52-week range; the picker's swing setups
                (setups.detect_swing_at) at that bar
  SMC           smc.multi_timeframe(sym, daily=, intraday=): 1d, 60m (built from 15m) and 15m
  Odds          odds.odds(daily, query={"pct": target_pct or 5, "horizon": horizon}, name=, events=) - method V,
                the ONLY source of probabilities (DESIGN §10.1); corporate events only add warnings
  Fundamentals  fundamentals.fundamentals(sym, price=last price, timeout=)
  News          newsscore.news(sym, horizon=, results=<fundamentals block>)
  Big money     bigmoney.big_money(sym, news_items=<news block>, shareholding=<fundamentals block>,
                last_price=, daily=)
  Analysts      analysts.analysts(sym, last_price=, broker_calls=<the big-money ET calls>): what analysts say, from
                Trendlyne, StockAnalysis (S&P Global), Tickertape and Google News headlines (docs/design/analysts.md);
                shown beside the verdict, it does not vote and never changes a probability
  Outlook       outlook.levels / target_reach / long_term (DESIGN §10.11; no network: the bars and blocks above):
                the levels half of similar past cases touched within 1 week, 1 month and 3 months (method V), how
                soon they touched the brokers' median target, and the long-term record (Strong / Mixed / Weak) with
                its reasons; it does not vote and never changes a probability
  Verdict       weights by horizon (method doc §5.1, DESIGN §10.3): 1d/1w technical .55 news .20 big money .15
                fundamentals .10; 2w .50/.20/.15/.15; 1m .40/.15/.20/.25; 3m .25/.10/.25/.40. A pillar counts only
                with coverage (fundamentals: a score, i.e. >= 50 points of coverage; news: >= 2 scored stories; big
                money: >= 1 source; technical: available); a missing pillar's weight is spread over the rest and
                said so. overall = sum(w s) / sum(w); Bullish >= 60, Bearish <= 40, else Neutral (55-60 / 40-45
                "leaning"). agreement = |overall - 50| x 2 x (share of the used weight pointing the same way,
                neutral pillars (45-55) half) x (weight with data / total weight); Low < 35, Medium 35-65, High.
                The verdict never changes a probability.
  Summary       stocksummary.summarize: three to five plain sentences from the facts above plus the company
                description (Tickertape); Gemini when a key is set, the rules without

Concurrency: the slow pillars run in daemon threads, each with a deadline (TIMEOUTS), so a slow NSE answer
cannot hold the page: news starts right after Search, fundamentals and a first big-money pass as soon as the
daily bars are in. News and big money need the fundamentals (results YoY, shareholding) and news (broker
headlines): their first passes warm the HTTP caches (news 30 min, deals 2 h, NSE filings 1 day), and the final
passes with those inputs then read the caches. A pillar that misses its deadline is "available": false with
"did not answer within N s"; if a final pass fails, the first pass is used and a note says what it lacks.

Clock: `now` ("YYYY-MM-DD HH:MM" IST or a datetime) pins $NSETRADER_NOW for the call, as picker.pick does.
Never investment advice: every result carries DISCLAIMER.
"""

import datetime
import math
import os
import re
import threading
import time

from nsetrader import data, market, search, symbols
from nsetrader import indicators as ind

__all__ = ["analyze", "format_text", "verdict", "technical", "price_block", "outlook_block", "timeframe_block",
           "AnalyzeError", "STAGES", "HORIZONS", "ODDS_HORIZONS", "LONG_HORIZONS", "GENERAL", "CARD_ORDER", "WEIGHTS",
           "KEYS",
           "DISCLAIMER", "HONESTY", "TIMEOUTS"]

STAGES = ("Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "News", "Big money", "Analysts", "Verdict",
          "Summary")
# the time frames the reader picks (DESIGN §10.12). The odds (method V) cover 1 day to 3 months; from 6 months on
# the page looks ahead with scenarios from the company's own numbers (nsetrader.scenarios: never a chance), and the
# odds card answers for 3 months, the longest it measures. "general" is no single time frame: the near term (the
# chances for 1 month) and the long term (the 3-year scenarios) together, the verdict weighing all four evenly
GENERAL = "general"
ODDS_HORIZONS = ("1d", "1w", "2w", "1m", "3m")
LONG_HORIZONS = ("6m", "1y", "3y", "5y")
HORIZONS = (GENERAL,) + ODDS_HORIZONS + LONG_HORIZONS
HORIZON_LABEL = {GENERAL: "General", "1d": "1 day", "1w": "1 week", "2w": "2 weeks", "1m": "1 month",
                 "3m": "3 months", "6m": "6 months", "1y": "1 year", "3y": "3 years", "5y": "5 years"}
SCENARIO_YEARS = {"6m": 0.5, "1y": 1, "3y": 3, "5y": 5, GENERAL: 3}
GENERAL_ODDS = "1m"                 # the general view's question: +5% within 1 month
PILLARS = ("technical", "news", "big_money", "fundamentals")
PILLAR_NAME = {"technical": "Technical", "news": "News", "big_money": "Big money", "fundamentals": "Fundamentals"}
WEIGHTS = {
    "1d": {"technical": 0.55, "news": 0.20, "big_money": 0.15, "fundamentals": 0.10},
    "1w": {"technical": 0.55, "news": 0.20, "big_money": 0.15, "fundamentals": 0.10},
    "2w": {"technical": 0.50, "news": 0.20, "big_money": 0.15, "fundamentals": 0.15},
    "1m": {"technical": 0.40, "news": 0.15, "big_money": 0.20, "fundamentals": 0.25},
    "3m": {"technical": 0.25, "news": 0.10, "big_money": 0.25, "fundamentals": 0.40},
    # beyond the method doc's table (§5.1), the same stated design choice carried on: the longer the time frame,
    # the more the filings and the less the chart and the headlines (not fitted: there is no outcome data)
    "6m": {"technical": 0.20, "news": 0.10, "big_money": 0.25, "fundamentals": 0.45},
    "1y": {"technical": 0.15, "news": 0.05, "big_money": 0.25, "fundamentals": 0.55},
    "3y": {"technical": 0.10, "news": 0.05, "big_money": 0.20, "fundamentals": 0.65},
    "5y": {"technical": 0.10, "news": 0.05, "big_money": 0.20, "fundamentals": 0.65},
    GENERAL: {"technical": 0.25, "news": 0.25, "big_money": 0.25, "fundamentals": 0.25},
}
# the cards in the order each time frame reads them (after the header, the summary and the time-frame card; the
# warnings and the footer stay last): a few days lead with the odds, the chart and the news, a month or a quarter
# with the odds and the analysts, a half-year and longer with the filings and the analysts, the general view with
# the odds, then the levels and the filings
CARD_ORDER = {
    "near": ("verdict", "odds", "chart", "technical", "order_flow", "news", "analysts", "outlook", "big_money",
             "fundamentals"),
    "mid": ("verdict", "odds", "analysts", "outlook", "chart", "technical", "order_flow", "fundamentals", "news",
            "big_money"),
    "long": ("verdict", "fundamentals", "analysts", "big_money", "order_flow", "outlook", "odds", "chart", "technical",
             "news"),
    "general": ("verdict", "odds", "outlook", "fundamentals", "analysts", "chart", "technical", "order_flow", "news",
                "big_money"),
}
HORIZON_KIND = {GENERAL: "general", "1d": "near", "1w": "near", "2w": "near", "1m": "mid", "3m": "mid",
                "6m": "long", "1y": "long", "3y": "long", "5y": "long"}
# the DESIGN §10.3 top-level keys, in order
KEYS = ("ok", "kind", "generated_at", "query", "symbol", "name", "industry", "isin", "alternatives", "price",
        "market", "timeframe", "summary", "odds", "technical", "smc", "fundamentals", "news", "big_money", "analysts", "outlook",
        "order_flow", "verdict", "warnings", "data", "disclaimer")
DISCLAIMER = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and "
              "unofficial. Probabilities are measured from past prices, not promises.")
HONESTY = ("The probabilities come from price history only; the verdict adds the other pillars but never changes "
           "the odds.")
# the page shows the verdict before the odds (DESIGN §10.5), so the method doc's "the chances above" names the card
FOOTNOTE = ("These four readings describe the stock. They do not change the chances in “How far could it go?”: we "
            "found no evidence that they add to them.")
AGREEMENT_HELP = ("Agreement measures how strongly and consistently the four readings point the same way. It is "
                  "not a probability and has not been shown to predict returns.")
SMC_EVIDENCE = ("SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance "
                "(see docs/research/smc-spec.md).")
DAILY_LOOKBACK_DAYS = 730           # = picker.DAILY_LOOKBACK_DAYS (the chart's EMAs print the same values)
INTRADAY_LOOKBACK_DAYS = 120        # = smc.MTF_LOOKBACK["15m"]: 60m is built from these 15m bars
INDEX = "NIFTY 50"
DEFAULT_PCT = 5.0                   # the question the page asks when the user gave no target
TIMEOUTS = {"prices": 45.0, "index": 20.0, "intraday": 30.0, "events": 12.0, "fundamentals": 50.0,
            "news": 30.0, "big_money": 30.0, "final": 15.0, "analysts": 35.0, "summary": 25.0, "order_flow": 40.0}
UNLISTED_PRICES_WAIT = 15.0        # seconds to wait for the prices of a .NS symbol missing from NSE's list
NEWS_MIN_STORIES = 2                # method doc §5.2: news needs >= 2 clusters
FUND_MIN_COVERAGE = 50
BULLISH, BEARISH = 60.0, 40.0
PROVIDER_NAMES = {"moneycontrol": "Moneycontrol", "yahoo": "Yahoo", "nse-bhavcopy": "the NSE bhavcopy",
                  "fixture": "offline fixtures"}
_NOW_LOCK = threading.RLock()


class AnalyzeError(ValueError):
    """Bad input (empty query, unknown horizon, target out of range)."""


# ------------------------------------------------------------------ small helpers

def _inr(x, dp=2):
    return market.format_inr(x, dp) if x is not None else "—"


def _r(x, dp=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, dp) if math.isfinite(x) else None


def _day(d):
    """date or ISO text -> 'Fri 20 Nov'."""
    if isinstance(d, str):
        try:
            d = datetime.date.fromisoformat(d[:10])
        except ValueError:
            return d
    return "%s %d %s" % (d.strftime("%a"), d.day, d.strftime("%b"))


def _iso_now():
    return market.now_ist().replace(microsecond=0).isoformat()


def _short_name(name, code):
    """'Reliance Industries Ltd.' -> 'Reliance Industries' (the headline sentence of method doc §5.4)."""
    if not name:
        return code
    s = re.sub(r"\s*\b(ltd\.?|limited)\s*$", "", name.strip(), flags=re.I).strip(" ,.")
    return s or name


def _plain(exc):
    """A short, path-free reason from an exception."""
    msg = str(exc) or exc.__class__.__name__
    msg = msg.replace(os.path.expanduser("~"), "~")
    return re.sub(r"\s+", " ", msg)[:240]


class _Progress(object):
    def __init__(self, fn):
        self.fn = fn
        self.lock = threading.Lock()

    def __call__(self, stage, done=0, total=0, message=""):
        if not self.fn:
            return
        with self.lock:
            try:
                self.fn(stage, int(done or 0), int(total or 0), message or "")
            except Exception:  # noqa: BLE001 - a failing callback never stops the analysis
                pass


class _Task(object):
    """fn(*a, **kw) in a daemon thread (a pillar that hangs cannot hold the page or the process exit)."""

    def __init__(self, name, fn, *a, **kw):
        self.name = name
        self.result = None
        self.error = None
        self.elapsed = None
        self.t0 = time.time()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(fn, a, kw), name="analyze-" + name, daemon=True)
        self.thread.start()

    def _run(self, fn, a, kw):
        try:
            self.result = fn(*a, **kw)
        except BaseException as exc:  # noqa: BLE001 - reported as the block's reason
            self.error = exc
        finally:
            self.elapsed = time.time() - self.t0
            self.done.set()

    def wait(self, timeout):
        return self.done.wait(max(0.0, float(timeout)))

    @property
    def ok(self):
        return self.done.is_set() and self.error is None


def _unavailable(reason, **extra):
    out = {"available": False, "reason": reason}
    out.update(extra)
    return out


def _fixture_only():
    return bool(os.environ.get("NSETRADER_FIXTURES")) and not (os.environ.get("NSETRADER_PROVIDERS") or "").strip()


def _last_complete(s):
    """Index of the last completed bar (the forming bar of an open session is left out), or -1."""
    if s is None or not len(s):
        return -1
    return len(s) - 1 if s.last_bar_complete else len(s) - 2


# ------------------------------------------------------------------ price

def price_block(daily, now=None):
    """Header numbers from the daily series (its forming bar included: during a session the last price is
    that bar's close, delayed)."""
    n = len(daily)
    i = n - 1
    last = daily.c[i]
    prev = daily.c[i - 1] if n > 1 else None
    lo_i = max(0, n - 250)
    hi52 = max(daily.h[lo_i:])
    lo52 = min(daily.l[lo_i:])
    now = now or market.now_ist()
    if daily.last_bar_complete:
        as_of = market.to_ist(daily.bar_end(i))
    else:
        as_of = min(now, market.to_ist(daily.bar_end(i)))
    out = {
        "last": _r(last), "prev_close": _r(prev),
        "change": _r(last - prev) if prev else None,
        "change_pct": _r((last / prev - 1) * 100) if prev else None,
        "as_of": as_of.replace(microsecond=0).isoformat(),
        "high_52w": _r(hi52), "low_52w": _r(lo52),
        "from_52w_high_pct": _r((last / hi52 - 1) * 100, 1) if hi52 else None,
        "position_52w": _r((last - lo52) / (hi52 - lo52), 3) if hi52 > lo52 else None,
        "provider": daily.provider, "delayed": True, "complete": bool(daily.last_bar_complete),
        "session_date": daily.date(i).isoformat(),
        "spark": [_r(x) for x in daily.c[-60:]],
    }
    return out


# ------------------------------------------------------------------ technical (method doc §5.1)

TECH_PARTS = (("trend", 30), ("momentum", 20), ("relative_strength", 15), ("smc", 25), ("volume", 10))


def _label(score):
    if score is None:
        return "Not available"
    if score >= BULLISH:
        return "Bullish"
    if score >= 55:
        return "Leaning bullish"
    if score <= BEARISH:
        return "Bearish"
    if score <= 45:
        return "Leaning bearish"
    return "Neutral"


def _index_close_on(index, d):
    """The index close on date d or the last session before it."""
    if index is None or not len(index):
        return None
    lo, hi = 0, len(index) - 1
    if index.date(0) > d:
        return None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if index.date(mid) <= d:
            lo = mid
        else:
            hi = mid - 1
    return index.c[lo]


def _levels(s, i, last, atr):
    """Support / resistance from confirmed 5/5 swing points of the last year, the 20-day and 52-week range."""
    lo_i = max(0, i - 249)
    h, l = s.h[lo_i:i + 1], s.l[lo_i:i + 1]
    sup, res = [], []
    for _ci, j, p in ind.swing_points(l, 5, 5, "low"):
        if p < last:
            sup.append({"price": _r(p), "basis": "swing low, %s" % _day(s.date(lo_i + j))})
    for _ci, j, p in ind.swing_points(h, 5, 5, "high"):
        if p > last:
            res.append({"price": _r(p), "basis": "swing high, %s" % _day(s.date(lo_i + j))})
    k20 = max(0, i - 19)
    lo20, hi20 = min(s.l[k20:i + 1]), max(s.h[k20:i + 1])
    if lo20 < last:
        sup.append({"price": _r(lo20), "basis": "20-day low"})
    if hi20 > last:
        res.append({"price": _r(hi20), "basis": "20-day high"})
    lo52, hi52 = min(l), max(h)
    if lo52 < last:
        sup.append({"price": _r(lo52), "basis": "52-week low"})
    if hi52 > last:
        res.append({"price": _r(hi52), "basis": "52-week high"})
    gap = max(0.003 * last, 0.1 * (atr or 0))

    def pick(rows, rev):
        rows = sorted(rows, key=lambda x: x["price"], reverse=rev)
        out = []
        for r in rows:
            near = [o for o in out if abs(o["price"] - r["price"]) <= gap]
            if near:
                if r["basis"] not in near[0]["basis"]:
                    near[0]["basis"] += "; " + r["basis"]
                continue
            out.append(dict(r))
            if len(out) >= 3:
                break
        return out
    return {"support": pick(sup, True), "resistance": pick(res, False)}


def _smc_points(st, mtf_bias):
    """SMC structure, 25 points: daily swing bias 9, internal trend 5, the last swing break 4, premium /
    discount in a bullish range 3, a recent sell-side sweep 2, combined multi-timeframe bias 2."""
    pts = 0.0
    b = st.get("bias", 0)
    pts += 9 if b > 0 else 4.5 if b == 0 else 0
    it = st.get("internal_trend", 0)
    pts += 5 if it > 0 else 2.5 if it == 0 else 0
    lb = st.get("last_swing_break")
    if lb and lb.get("dir", 0) > 0:
        pts += 4 if (lb.get("bars_ago") or 0) <= 20 else 3
    elif not lb:
        pts += 2
    r = st.get("dealing_range") or {}
    z = r.get("zone")
    if b > 0:
        pts += {"discount": 3, "equilibrium": 2, "premium": 1}.get(z, 1)
    elif b == 0:
        pts += 1.5
    sw = st.get("recent_sweep")
    if sw and sw.get("side") == "ssl":
        pts += 2
    elif not sw:
        pts += 1
    if mtf_bias is not None:
        pts += 2 if mtf_bias > 0 else 1 if mtf_bias == 0 else 0
    else:
        pts += 1
    return min(25.0, pts)


def technical(daily, index=None, smc_block=None, name=None):
    """The §10.3 "technical" block on the last COMPLETED daily bar. Descriptive: it feeds the verdict, never a
    probability."""
    from nsetrader import setups
    i = _last_complete(daily)
    if i < 30:
        return _unavailable("not enough daily history for the indicators (%d completed bars)" % max(0, i + 1))
    s = daily.upto(i) if i < len(daily) - 1 else daily
    h, l, c, v = s.h, s.l, s.c, s.v
    last = c[i]
    e20, e50, e200 = (ind.ema(c, k)[i] for k in (20, 50, 200))
    rsi = ind.rsi(c, 14)[i]
    adx_t = ind.adx(h, l, c, 14)
    adx = adx_t[0][i] if isinstance(adx_t, tuple) else adx_t[i]
    atr = ind.atr(h, l, c, 14)[i]
    macd = ind.macd(c)
    hist = macd[2][i] if isinstance(macd, tuple) else None
    parts, signals, avail = {}, [], {}

    # trend 30: close > EMA20 (10), EMA20 > EMA50 (10), EMA50 > EMA200 (5), close > EMA200 (5)
    if e20 is not None and e50 is not None:
        t = (10 if last > e20 else 0) + (10 if e20 > e50 else 0)
        mx = 20
        if e200 is not None:
            t += (5 if e50 > e200 else 0) + (5 if last > e200 else 0)
            mx = 30
        parts["trend"], avail["trend"] = t * 30.0 / mx, 30
        up = last > e20 > e50 and (e200 is None or last > e200)
        down = last < e50 and (e200 is None or last < e200)
        trend = "up" if up else "down" if down else "sideways"
        bits = ["Close %s %s EMA20 %s" % (_inr(last), ">" if last > e20 else "<", _inr(e20)),
                "EMA20 %s EMA50 %s" % (">" if e20 > e50 else "<", _inr(e50))]
        if e200 is not None:
            bits.append("EMA50 %s EMA200 %s" % (">" if e50 > e200 else "<", _inr(e200)))
        word = {"up": "Uptrend", "down": "Downtrend", "sideways": "No clear trend"}[trend]
        signals.append({"name": "Trend", "ok": trend == "up", "value": "%s: %s" % (word, ", ".join(bits))})
    else:
        trend = "unknown"
    # momentum 20: RSI 50-70 best, > 75 stretched, < 30 oversold (neutral); MACD histogram sign
    if rsi is not None:
        m = 14 if 50 <= rsi <= 70 else 10 if 70 < rsi <= 75 else 6 if rsi > 75 else 8 if 45 <= rsi < 50 \
            else 8 if rsi < 30 else 5
        m += 6 if (hist or 0) > 0 else 0
        parts["momentum"], avail["momentum"] = float(m), 20
        tag = " (stretched)" if rsi > 75 else " (oversold)" if rsi < 30 else ""
        signals.append({"name": "Momentum", "ok": 50 <= rsi <= 70 and (hist or 0) > 0,
                        "value": "RSI(14) %.1f%s; MACD histogram %s" % (
                            rsi, tag, "positive" if (hist or 0) > 0 else "negative" if hist is not None else "n/a")})
    # relative strength 15: 63-session return vs NIFTY 50
    rs = None
    if i >= 63:
        n0 = _index_close_on(index, s.date(i - 63))
        n1 = _index_close_on(index, s.date(i))
        if n0 and n1:
            ret = (c[i] / c[i - 63] - 1) * 100
            nret = (n1 / n0 - 1) * 100
            rs = ret - nret
            parts["relative_strength"] = 15.0 if rs > 5 else 10.0 if rs > 0 else 5.0 if rs > -5 else 0.0
            avail["relative_strength"] = 15
            signals.append({"name": "Relative strength", "ok": rs > 0,
                            "value": "63 sessions %+.1f%% vs NIFTY 50 %+.1f%% (%+.1f points)" % (ret, nret, rs)})
    # SMC structure 25
    st = None
    if smc_block and smc_block.get("available"):
        st = (smc_block.get("states") or {}).get("1d")
    if st:
        score_b = (smc_block.get("bias") or {}).get("score")
        mtf = None if score_b is None else (1 if score_b > 0.2 else -1 if score_b < -0.2 else 0)
        parts["smc"], avail["smc"] = _smc_points(st, mtf), 25
        lb = st.get("last_swing_break")
        z = (st.get("dealing_range") or {}).get("zone")
        word = {1: "bullish", -1: "bearish"}.get(st.get("bias"), "neutral")
        val = "Daily %s" % word
        if lb:
            val += ", %s %s %s" % (lb["kind"], "up" if lb["dir"] > 0 else "down", _day(lb["time"]))
        if z:
            val += "; %s of the dealing range" % z
        signals.append({"name": "SMC structure", "ok": st.get("bias", 0) > 0, "value": val})
    # volume 10: 20-day up / down volume
    if i >= 21 and any(v[i - 19:i + 1]):
        upv = sum(v[k] or 0 for k in range(i - 19, i + 1) if c[k] >= c[k - 1])
        dnv = sum(v[k] or 0 for k in range(i - 19, i + 1) if c[k] < c[k - 1])
        ratio = upv / float(dnv) if dnv else 9.99
        parts["volume"], avail["volume"] = 10.0 if ratio >= 1.2 else 5.0 if ratio >= 0.8 else 0.0, 10
        signals.append({"name": "Volume", "ok": ratio >= 1.2,
                        "value": "20-day up / down volume %.2f" % ratio})
    got = sum(avail.values())
    score = int(round(100.0 * sum(parts.values()) / got)) if got else None
    lv = _levels(s, i, last, atr)
    found = []
    try:
        found = setups.detect_swing_at(s, i, index=index)
    except Exception:  # noqa: BLE001 - setups are context, never fatal
        found = []
    sets = [{"id": x.id, "label": x.label, "entry_type": x.entry_type, "entry": _r(x.entry), "stop": _r(x.stop),
             "stop_basis": x.stop_basis, "ta_target": _r(x.ta_target), "ta_basis": x.ta_basis,
             "score": int(round(x.score)), "valid_until": x.valid_until} for x in found[:3]]
    missing = [n for n, _mx in TECH_PARTS if n not in avail]
    summary = []
    who = name or s.symbol
    summary.append("%s: %s." % (who, {"up": "uptrend", "down": "downtrend", "sideways": "no clear trend",
                                      "unknown": "trend unknown"}[trend]))
    if rsi is not None:
        summary.append("RSI %.0f%s." % (rsi, ", ADX %.0f" % adx if adx is not None else ""))
    if st:
        summary.append("SMC: %s." % ((smc_block.get("bias") or {}).get("label") or "no clear structure"))
    if lv["support"] or lv["resistance"]:
        summary.append("Nearest support %s, resistance %s." % (
            _inr(lv["support"][0]["price"]) if lv["support"] else "none in the last year",
            _inr(lv["resistance"][0]["price"]) if lv["resistance"] else "none (at a 52-week high)"))
    if sets:
        summary.append("Chart setup now: %s." % sets[0]["label"])
    out = {
        "available": True, "score": score, "label": _label(score), "trend": trend, "as_of": s.date(i).isoformat(),
        "signals": signals,
        "parts": {k: _r(parts.get(k), 1) for k, _mx in TECH_PARTS},
        "coverage": {"points": got, "of": 100, "missing": missing},
        "indicators": {"rsi14": _r(rsi, 1), "adx14": _r(adx, 1), "ema20": _r(e20), "ema50": _r(e50),
                       "ema200": _r(e200), "atr14": _r(atr), "atr_pct": _r(100.0 * atr / last) if atr else None,
                       "macd_hist": _r(hist), "rs_63d": _r(rs, 1)},
        "levels": lv, "setups": sets,
        "summary": " ".join(summary),
        "note": ("Descriptive: trend 30, momentum 20, relative strength 15, SMC structure 25 and volume 10 points, "
                 "scored over the parts with data. Setups are the stock picker's chart patterns at the last close; "
                 "use Find a trade for a sized plan with simulated odds."),
    }
    if missing:
        out["note"] += " Not measured: %s." % ", ".join(m.replace("_", " ") for m in missing)
    return out


# ------------------------------------------------------------------ verdict (method doc §5.2)

_CONFLICT = {
    ("technical", "fundamentals"): ("The chart is strong but the last results were weak.",
                                    "The results are strong but the chart is weak."),
    ("technical", "news"): ("The chart is strong but the news is negative.",
                            "The news is positive but the chart is weak."),
    ("technical", "big_money"): ("The chart is strong but institutions and insiders are leaning out.",
                                 "Institutions and insiders lean in but the chart is weak."),
    ("news", "fundamentals"): ("The news is positive but the last results were weak.",
                               "The results are strong but the news is negative."),
    ("big_money", "fundamentals"): ("Institutions lean in but the last results were weak.",
                                    "The results are strong but institutions are leaning out."),
    ("news", "big_money"): ("The news is positive but institutions are leaning out.",
                            "Institutions lean in but the news is negative."),
}


def _pillar_use(name, block):
    """(score or None, why-not text or None) for one pillar block, with the method doc §5.2 coverage gates."""
    if not isinstance(block, dict) or not block.get("available"):
        return None, "not available"
    s = block.get("score")
    if name == "fundamentals":
        cov = (block.get("coverage") or {}).get("points") or 0
        if s is None or cov < FUND_MIN_COVERAGE:
            return None, "only %d of 100 points of filed data (needs %d)" % (cov, FUND_MIN_COVERAGE)
    elif name == "news":
        n = (block.get("coverage") or {}).get("scored_stories", block.get("stories")) or 0
        if n < NEWS_MIN_STORIES:
            return None, ("no recent stories" if not n else "only 1 recent story") + " (needs %d)" % NEWS_MIN_STORIES
    elif name == "big_money":
        k = (block.get("coverage") or {}).get("components")
        if k is not None and k < 1:
            return None, "none of its 4 sources had anything to say"
    if s is None:
        return None, "no score"
    return float(s), None


def verdict(blocks, horizon="1w"):
    """The §10.3 "verdict" from the four pillar blocks {"technical", "news", "big_money", "fundamentals"}."""
    w = WEIGHTS.get(horizon, WEIGHTS["1w"])
    scores, why_not = {}, {}
    for k in PILLARS:
        s, why = _pillar_use(k, blocks.get(k))
        if s is None:
            why_not[k] = why
        else:
            scores[k] = s
    tot_w = sum(w.values())
    used_w = sum(w[k] for k in scores)
    pillars = {}
    for k in PILLARS:
        blk = blocks.get(k) if isinstance(blocks.get(k), dict) else {}
        pillars[k] = {"score": _r(scores.get(k), 0) if k in scores else None, "weight": w[k],
                      "weight_used": _r(w[k] / used_w, 3) if k in scores and used_w else 0.0,
                      "label": blk.get("label") if k in scores else None,
                      "used": k in scores, "why_not": why_not.get(k)}
    hz_label = "the general view" if horizon == GENERAL else HORIZON_LABEL.get(horizon, horizon)
    weights_txt = "technical %d%%, news %d%%, big money %d%%, fundamentals %d%%" % tuple(
        round(w[k] * 100) for k in PILLARS)
    if not scores:
        return {"label": "Not available", "lean": None, "overall": None, "agreement": None,
                "agreement_label": None, "horizon": horizon, "pillars": pillars,
                "text": "No verdict: none of the four readings had enough data.", "missing": list(why_not),
                "honesty": HONESTY, "footnote": FOOTNOTE, "agreement_help": AGREEMENT_HELP}
    overall = sum(w[k] * scores[k] for k in scores) / used_w
    side = 1 if overall > 50 else -1 if overall < 50 else 0
    same = 0.0
    for k, s in scores.items():
        d = 1 if s >= 55 else -1 if s <= 45 else 0
        same += w[k] * (1.0 if (d == side and d != 0) else 0.5 if d == 0 else 0.0)
    agreement = int(round(abs(overall - 50) * 2 * (same / used_w) * (used_w / tot_w)))
    agreement = max(0, min(100, agreement))
    label = "Bullish" if overall >= BULLISH else "Bearish" if overall <= BEARISH else "Neutral"
    lean = "leaning bullish" if 55 <= overall < BULLISH else "leaning bearish" if BEARISH < overall <= 45 else None
    level = "Low" if agreement < 35 else "Medium" if agreement <= 65 else "High"
    text = "Overall: %s%s · agreement %s (%d/100). Weighted for %s: %s." % (
        label, " (%s)" % lean if lean else "", level, agreement, hz_label, weights_txt)
    if why_not:
        names = [PILLAR_NAME[k] if j == 0 else PILLAR_NAME[k].lower()
                 for j, k in enumerate([k for k in PILLARS if k in why_not])]
        joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        text += " %s had no usable data (%s), so %s spread over the rest." % (
            joined, "; ".join("%s: %s" % (PILLAR_NAME[k].lower(), why_not[k]) for k in PILLARS if k in why_not),
            "their weights are" if len(names) > 1 else "its weight is")
    conflict = None
    for (a, b), (txt_ab, txt_ba) in _CONFLICT.items():
        if a in scores and b in scores:
            if scores[a] >= 65 and scores[b] <= 35:
                conflict = txt_ab
            elif scores[a] <= 35 and scores[b] >= 65:
                conflict = txt_ba
            if conflict:
                break
    if conflict:
        text += " " + conflict
    return {"label": label, "lean": lean, "overall": _r(overall, 1), "agreement": agreement,
            "agreement_label": level, "horizon": horizon, "pillars": pillars, "text": text, "conflict": conflict,
            "missing": [k for k in PILLARS if k in why_not], "honesty": HONESTY, "footnote": FOOTNOTE,
            "agreement_help": AGREEMENT_HELP}


# ------------------------------------------------------------------ data notes and warnings

def _data_block(series_list, timings, sources):
    used = [s for s in series_list if s is not None]
    providers = []
    for s in used:
        if s.provider not in providers:
            providers.append(s.provider)
    for name in sources:
        if name not in providers:
            providers.append(name)
    notes = []
    raw = [n for s in used for n in (s.notes or [])]
    if "fixture" in providers:
        notes.append("Offline fixtures ($NSETRADER_FIXTURES): real Moneycontrol bars captured earlier, not live data.")
    if any(n.startswith("yahoo:") and ("429" in n or "rate" in n.lower()) for n in raw):
        bars_from = ", ".join(PROVIDER_NAMES.get(p, p) for p in providers
                              if p not in ("yahoo", "nse")) or "the fallbacks"
        notes.append("Yahoo answered HTTP 429 (rate-limited from this network); the bars came from %s." % bars_from)
    bhav = sorted({m.group(0) for n in raw if "added from" in n and "bhavcopy" in n
                   for m in [re.search(r"\d{4}-\d{2}-\d{2}", n)] if m})
    if bhav:
        notes.append("The latest session (%s) was filled from the NSE bhavcopy." % ", ".join(bhav))
    for n in raw:
        if "not patched" in n:
            notes.append("The latest session is missing: %s." % n)
    notes.append("Prices are delayed and unofficial; probabilities use the last completed daily close.")
    as_of = None
    for s in used:
        if s.interval == "1d" and len(s):
            i = _last_complete(s)
            if i >= 0:
                as_of = market.to_ist(s.bar_end(i)).isoformat()
            break
    return {"providers": providers, "delayed": True, "as_of": as_of, "notes": notes,
            "timings_s": {k: _r(v, 2) for k, v in timings.items()}}


def _intraday_gap_warnings(m15):
    """The 15-minute bars' latest session stopped early or the feed is behind (data.session_gaps; GAIL on
    4-Dec-2026 stopped at 12:45): say so, with what it touches. The price and the odds use the daily bar."""
    if m15 is None or not len(m15):
        return []
    try:
        gaps = data.session_gaps(m15)
    except Exception:  # noqa: BLE001 - a warning, never a reason to fail the analysis
        return []
    latest = m15.date(len(m15) - 1).isoformat()
    return ["%s The 15-minute and 60-minute charts and their SMC readings stop there too; the price and the odds "
            "use the daily bar." % g["text"] for g in gaps if g["state"] == "behind" or g["date"] == latest]


def _market_warning(st, daily):
    state = st.get("state")
    last = None
    if daily is not None and len(daily):
        i = _last_complete(daily)
        if i >= 0:
            last = daily.date(i)
    nxt = st.get("next_session_date")
    if state in ("holiday", "weekend"):
        why = ("(%s)" % st.get("holiday_name")) if state == "holiday" and st.get("holiday_name") else "(weekend)"
        return "NSE is closed today %s. Prices are the %s close; the next session is %s." % (
            why, _day(last) if last else "last", _day(nxt) if nxt else "the next trading day")
    if state == "open":
        return ("NSE is open: the price is delayed and still moving; the odds are measured from the %s close." %
                (_day(last) if last else "last"))
    if state == "pre_open":
        return "NSE opens at 09:15 IST: prices and odds are from the %s close." % (_day(last) if last else "last")
    return None


def _dedupe(lines):
    out, seen = [], set()
    for x in lines:
        if not x:
            continue
        k = re.sub(r"\W+", " ", str(x).lower()).strip()
        if k in seen:
            continue
        seen.add(k)
        out.append(str(x))
    return out


# ------------------------------------------------------------------ the orchestrator

def _validate(query, target_pct, horizon):
    if not isinstance(query, str) or len(" ".join(query.split())) < 1:
        raise AnalyzeError("type a company name or an NSE symbol, like Reliance or TCS.NS")
    q = " ".join(query.split())
    if len(q) > 60:
        raise AnalyzeError("the name is too long (at most 60 characters)")
    hz = str(horizon or "1w").strip().lower()
    if hz not in HORIZONS:
        raise AnalyzeError("horizon must be one of %s" % ", ".join(HORIZONS))
    pct = None
    if target_pct is not None:
        try:
            pct = float(str(target_pct).replace("%", "").strip())
        except ValueError:
            raise AnalyzeError("the target must be a percent, like 5")
        if not (0 < pct <= 50) or not math.isfinite(pct):
            raise AnalyzeError("the target must be more than 0% and at most 50%")
    return q, pct, hz


def analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None, timeouts=None):
    """The DESIGN §10.3 analysis of one stock (see the module docstring). Raises AnalyzeError on bad input;
    data problems never raise (blocks come back "available": false)."""
    q, pct, hz = _validate(query, target_pct, horizon)
    if now is not None:
        nv = now if isinstance(now, str) else market.as_ist(now).strftime("%Y-%m-%d %H:%M:%S")
        with _NOW_LOCK:
            old = os.environ.get("NSETRADER_NOW")
            os.environ["NSETRADER_NOW"] = str(nv)
            try:
                market.now_ist()        # a malformed `now` fails here, before any thread starts
                return _analyze(q, pct, hz, progress, timeouts)
            finally:
                if old is None:
                    os.environ.pop("NSETRADER_NOW", None)
                else:
                    os.environ["NSETRADER_NOW"] = old
    return _analyze(q, pct, hz, progress, timeouts)


def _early(q, res, gen):
    return {"ok": False, "kind": "analysis", "reason": res["status"], "query": q, "message": res["message"],
            "alternatives": res["alternatives"], "generated_at": gen, "disclaimer": DISCLAIMER}


def _analyze(q, pct, hz, progress, timeouts):
    from nsetrader import odds as odds_mod
    T = dict(TIMEOUTS)
    T.update(timeouts or {})
    odds_hz = _odds_horizon(hz)                     # the odds and the news stop at 3 months
    prog = _Progress(progress)
    t_start = time.time()
    timings = {}
    gen = _iso_now()
    warnings, notes = [], []

    # ---- Search
    prog("Search", 0, 1, "Matching “%s” to an NSE symbol" % q[:40])
    t0 = time.time()
    res = search.resolve(q)
    timings["search"] = time.time() - t0
    if res["status"] != "ok":
        prog("Search", 1, 1, "No single match")
        return _early(q, res, gen)
    sym = res["symbol"]
    code = sym[:-3]
    row = res.get("row") or {}
    info = symbols.info(sym) or {}
    name = row.get("name") or info.get("name") or code
    industry = row.get("industry") or info.get("industry")
    isin = row.get("isin") or info.get("isin")
    short = _short_name(name, code)
    prog("Search", 1, 1, "%s (%s)" % (short, sym))

    pillar_mods = {}
    for mod in ("fundamentals", "newsscore", "bigmoney", "smc", "analysts", "stocksummary", "orderflow"):
        try:
            pillar_mods[mod] = __import__("nsetrader." + mod, fromlist=[mod])
        except Exception as exc:  # noqa: BLE001 - a broken pillar module must not take the page down
            pillar_mods[mod] = None
            notes.append("nsetrader.%s could not be loaded (%s)" % (mod, _plain(exc)))

    # the news feeds do not need prices: start them now (the final pass reads their 30-minute cache)
    news_pre = None
    if pillar_mods["newsscore"] is not None:
        news_pre = _Task("news", pillar_mods["newsscore"].news, sym, horizon=odds_hz)
    events_t = None
    if not _fixture_only():
        events_t = _Task("events", data.corporate_events, sym)

    # ---- Prices
    prog("Prices", 0, 3, "Daily, NIFTY 50 and 15-minute bars for %s" % sym)
    t0 = time.time()
    daily_t = _Task("daily", data.get_series, sym, "1d", DAILY_LOOKBACK_DAYS)
    index_t = _Task("index", data.index_series, INDEX, "1d", DAILY_LOOKBACK_DAYS)
    intra_t = _Task("intraday", data.get_series, sym, "15m", INTRADAY_LOOKBACK_DAYS)
    # a typed .NS symbol that is not in NSE's list is most likely a typo: do not hold the page for the slow
    # bhavcopy fallback (Moneycontrol answers "wrong symbol" within seconds; a fresh listing still loads)
    prices_wait = T["prices"] if res.get("listed", True) else min(T["prices"], UNLISTED_PRICES_WAIT)
    daily_t.wait(prices_wait)
    daily, daily_err = None, None
    if daily_t.ok and daily_t.result is not None and len(daily_t.result):
        daily = daily_t.result
    else:
        daily_err = _plain(daily_t.error) if daily_t.error else (
            "no daily bars within %d s" % prices_wait if not daily_t.done.is_set() else "no daily bars")
    if daily is None and not res.get("listed", True):
        # a typed .NS symbol that is not in NSE's list and has no prices: not a stock we know
        return _early(q, {"status": "not_found", "alternatives": search.closest(code),
                          "message": "%s is not in NSE's equity list and no prices came back for it (%s)."
                                     % (sym, daily_err)}, gen)
    prog("Prices", 1, 3, "Daily bars" + ("" if daily is not None else " unavailable"))
    index_t.wait(min(T["index"], max(0.0, T["prices"] - (time.time() - t0))))
    index = index_t.result if index_t.ok else None
    prog("Prices", 2, 3, "NIFTY 50" + ("" if index is not None else " unavailable"))
    timings["prices"] = time.time() - t0

    price, last = None, None
    if daily is not None:
        price = price_block(daily)
        last = price["last"]
    else:
        price = _unavailable("No daily prices for %s: %s" % (sym, daily_err))
        warnings.append("No price data for %s right now (%s): the odds, technical and SMC readings are missing."
                        % (sym, daily_err))

    # the slow pillars that need the price start now
    fund_t = None
    if pillar_mods["fundamentals"] is not None:
        fund_t = _Task("fundamentals", pillar_mods["fundamentals"].fundamentals, sym,
                       timeout=max(5.0, T["fundamentals"] - 5.0), price=last)
    big_pre = None
    if pillar_mods["bigmoney"] is not None:
        big_pre = _Task("big_money", pillar_mods["bigmoney"].big_money, sym, last_price=last, daily=daily)
    an_t = None
    if pillar_mods["analysts"] is not None:
        def _et_calls(wait_s=min(20.0, T["analysts"] - 10.0)):
            # the big-money first pass found the Economic Times broker calls; wait a little for them
            if big_pre is None:
                return None
            big_pre.wait(max(0.0, wait_s - (time.time() - big_pre.t0)))
            r = big_pre.result if big_pre.ok and isinstance(big_pre.result, dict) else None
            return (r or {}).get("broker_calls") if r and r.get("available") else None
        an_mod = pillar_mods["analysts"]
        an_t = _Task("analysts", lambda: an_mod.analysts(sym, name=name, last_price=last, broker_calls=_et_calls,
                                                         budget_s=max(5.0, T["analysts"] - 8.0)))

    # order flow (docs/design/orderflow.md): beside the verdict, it never votes or changes a probability
    of_t = None
    if pillar_mods["orderflow"] is not None and not _fixture_only():
        of_t = _Task("order_flow", pillar_mods["orderflow"].stock_block, sym)

    # ---- Technical + SMC (SMC first: the technical score reads its daily structure)
    prog("Technical", 0, 1, "Trend, momentum, relative strength, SMC structure, volume")
    smc_block = None
    t0 = time.time()
    if daily is not None and pillar_mods["smc"] is not None:
        prog("SMC", 0, 3, "Waiting for 15-minute bars")
        intra_t.wait(T["intraday"])
        m15 = intra_t.result if intra_t.ok else None
        if m15 is None:
            why = _plain(intra_t.error) if intra_t.error else "no answer within %d s" % T["intraday"]
            notes.append("15-minute bars unavailable (%s): SMC is daily only." % why)
            m15 = data.Series(symbol=sym, interval="15m", provider="none")
        prog("SMC", 1, 3, "Structure, order blocks, gaps and liquidity on 1D, 60m and 15m")
        try:
            smc_block = pillar_mods["smc"].multi_timeframe(sym, daily=daily, intraday=m15)
        except Exception as exc:  # noqa: BLE001
            smc_block = _unavailable("SMC could not be computed (%s)" % _plain(exc), evidence_note=SMC_EVIDENCE)
    elif daily is None:
        smc_block = _unavailable("no daily prices", evidence_note=SMC_EVIDENCE)
    else:
        smc_block = _unavailable("the SMC module is not available", evidence_note=SMC_EVIDENCE)
    timings["smc"] = time.time() - t0

    t0 = time.time()
    if daily is not None:
        try:
            tech = technical(daily, index=index, smc_block=smc_block, name=short)
        except Exception as exc:  # noqa: BLE001
            tech = _unavailable("the technical reading failed (%s)" % _plain(exc))
    else:
        tech = _unavailable("no daily prices")
    timings["technical"] = time.time() - t0
    if index is None and daily is not None:
        notes.append("NIFTY 50 could not be loaded: relative strength is left out of the technical score.")
    prog("SMC", 3, 3, (smc_block.get("bias") or {}).get("label") or smc_block.get("reason") or "")
    smc_out = _smc_out(smc_block)

    # ---- Odds (method V; events only add warnings)
    prog("Odds", 0, 1, "Pooled history scaled by volatility (method V)")
    t0 = time.time()
    events = []
    if events_t is not None:
        events_t.wait(T["events"])
        if events_t.ok and isinstance(events_t.result, list):
            events = events_t.result
    query_q = {"pct": pct if pct is not None else DEFAULT_PCT, "horizon": odds_hz}
    if daily is not None:
        try:
            odds_block = odds_mod.odds(daily, query=query_q, name=short, events=events)
        except Exception as exc:  # noqa: BLE001
            odds_block = _unavailable("the odds could not be computed (%s)" % _plain(exc), method=odds_mod.METHOD)
        if odds_block.get("available") and isinstance(odds_block.get("query"), dict):
            odds_block["query"]["default"] = pct is None
            if odds_hz != hz:
                odds_block["query"]["asked_horizon"] = hz
                odds_block["horizon_note"] = horizon_note(hz)
    else:
        odds_block = _unavailable("no daily prices for %s" % sym, method=odds_mod.METHOD)
    timings["odds"] = time.time() - t0
    prog("Odds", 1, 1, ((odds_block.get("query") or {}).get("text") or odds_block.get("reason") or "")[:120])

    # ---- Fundamentals
    fund = _await(fund_t, T["fundamentals"], prog, "Fundamentals", "NSE results filings (XBRL) and shareholding",
                  t_start)
    if fund is None:
        fund = _task_unavailable(fund_t, "fundamentals", T["fundamentals"])
    timings["fundamentals"] = 0.0 if fund_t is None else (fund_t.elapsed if fund_t.elapsed is not None
                                                          else time.time() - fund_t.t0)

    # ---- News (final pass with the filed numbers; the first pass warmed the feed cache)
    news = _await(news_pre, T["news"], prog, "News", "Economic Times headlines and NSE filings", t_start)
    if pillar_mods["newsscore"] is not None and news_pre is not None and news_pre.done.is_set() \
            and isinstance(fund, dict) and fund.get("available") and fund.get("quarters"):
        prog("News", 1, 2, "Reading results filings from the filed numbers")
        fin = _Task("news-final", pillar_mods["newsscore"].news, sym, horizon=odds_hz, results=fund)
        fin.wait(T["final"])
        if fin.ok and isinstance(fin.result, dict) and (fin.result.get("available") or news is None):
            news = fin.result
        elif news is not None:
            news.setdefault("notes", []).append("results filings were scored without the filed numbers "
                                                "(the second pass did not finish)")
    if news is None:
        news = _task_unavailable(news_pre, "news", T["news"])
    timings["news"] = (time.time() - news_pre.t0) if news_pre else 0.0

    # ---- Big money (final pass with the news items and the shareholding)
    big = _await(big_pre, T["big_money"], prog, "Big money", "Broker calls, holdings, deals, insider filings",
                 t_start)
    if pillar_mods["bigmoney"] is not None and big_pre is not None and big_pre.done.is_set():
        prog("Big money", 1, 2, "Adding broker calls from the news and the shareholding change")
        fin = _Task("big-money-final", pillar_mods["bigmoney"].big_money, sym,
                    news_items=news if news.get("available") else None,
                    shareholding=fund if fund.get("available") else None, last_price=last, daily=daily)
        fin.wait(T["final"])
        if fin.ok and isinstance(fin.result, dict) and (fin.result.get("available") or big is None):
            big = fin.result
        elif big is not None:
            big.setdefault("notes", []).append("the shareholding change and news headlines were not added "
                                               "(the second pass did not finish)")
    if big is None:
        big = _task_unavailable(big_pre, "big money", T["big_money"])
    timings["big_money"] = (time.time() - big_pre.t0) if big_pre else 0.0

    # ---- Analysts (beside the verdict: it does not vote)
    an = _await(an_t, T["analysts"], prog, "Analysts", "Trendlyne, StockAnalysis, Tickertape and headlines", t_start)
    if an is None:
        an = _task_unavailable(an_t, "analysts", T["analysts"])
        an.setdefault("views", [])
        an.setdefault("consensus", [])
        an.setdefault("indicator", {"n": 0, "label": "Not available", "text": an.get("reason")})
    timings["analysts"] = (an_t.elapsed if an_t is not None and an_t.elapsed is not None else
                           (time.time() - an_t.t0 if an_t else 0.0))

    # ---- Order flow (beside the verdict: it does not vote)
    of_b = _await(of_t, T["order_flow"], prog, "Order flow", "NSE delivery, F&O open interest and 1-minute delta",
                  t_start) if of_t is not None else None
    if of_b is None:
        of_b = (_task_unavailable(of_t, "order flow", T["order_flow"]) if of_t is not None else
                _unavailable("order flow is not read with offline fixtures" if _fixture_only() else
                             "the order-flow module is not available"))
    timings["order_flow"] = (time.time() - of_t.t0) if of_t else 0.0

    # ---- Levels and long term (beside the verdict: it does not vote)
    try:
        outlook_b = outlook_block(daily, index, price, tech, fund, an)
    except Exception as exc:  # noqa: BLE001 - the rest of the page still stands
        outlook_b = _unavailable("the levels and long-term record failed (%s)" % _plain(exc))

    # ---- Verdict
    prog("Verdict", 0, 1, "Weighing the four readings")
    t0 = time.time()
    v = verdict({"technical": tech, "news": news, "big_money": big, "fundamentals": fund}, hz)
    timings["verdict"] = time.time() - t0
    prog("Verdict", 1, 1, v.get("text", "")[:120])

    # ---- the time frame the reader picked (no network: the blocks above)
    try:
        tf = timeframe_block(hz, daily=daily, index=index, odds_block=odds_block, tech=tech, smc_b=smc_out,
                             news=news, fund=fund, outlook_b=outlook_b, an=an, v=v, last=last)
    except Exception as exc:  # noqa: BLE001 - the rest of the page still stands
        tf = _unavailable("the time-frame reading failed (%s)" % _plain(exc), key=hz, label=HORIZON_LABEL[hz],
                          kind=HORIZON_KIND[hz], order=list(CARD_ORDER[HORIZON_KIND[hz]]))

    # ---- Summary
    prog("Summary", 0, 1, "Summing up the page")
    t0 = time.time()
    about = an.get("profile") if isinstance(an, dict) else None
    if pillar_mods["stocksummary"] is not None:
        try:
            summ = pillar_mods["stocksummary"].summarize(
                company=short, ticker=sym, market="NSE India", currency="Indian rupees",
                facts=_facts(price, v, an, odds_block, tech, fund, news, big, tf=tf, outlook_b=outlook_b),
                about=about, timeout=max(5.0, T["summary"] - 5.0), timeframe=_summary_timeframe(tf))
        except Exception as exc:  # noqa: BLE001
            summ = _unavailable("the summary failed (%s)" % _plain(exc), text=None, about=about)
    else:
        summ = _unavailable("the summary module is not available", text=None, about=about)
    timings["summary"] = time.time() - t0
    prog("Summary", 1, 1, summ.get("engine") or "")
    timings["total"] = time.time() - t_start

    # ---- warnings, data, market
    try:
        st = market.session_status()
    except Exception as exc:  # noqa: BLE001
        st = {"state": "unknown", "warnings": ["market calendar unavailable: %s" % _plain(exc)]}
    warnings.insert(0, _market_warning(st, daily))
    if daily is not None:
        i = _last_complete(daily)
        try:
            lcs = market.last_completed_session()
            if i >= 0 and daily.date(i) < market.prev_trading_day(lcs, 2):
                warnings.append("The latest daily bar is from %s: the prices may be stale." % _day(daily.date(i)))
        except Exception:  # noqa: BLE001 - calendar outside the known years
            pass
    warnings.extend(_intraday_gap_warnings(intra_t.result if intra_t.ok else None))
    warnings.extend(st.get("warnings") or [])
    if isinstance(odds_block, dict):
        warnings.extend(odds_block.get("warnings") or [])
    for blk in (news, big):
        if isinstance(blk, dict):
            warnings.extend(blk.get("warnings") or [])
    for key, blk, label in (("fundamentals", fund, "Fundamentals"), ("news", news, "News"),
                            ("big_money", big, "Big money"), ("analysts", an, "Analysts")):
        if isinstance(blk, dict) and not blk.get("available"):
            warnings.append("%s: %s" % (label, blk.get("reason") or "not available"))
    sources = []
    if any(isinstance(b, dict) and b.get("available") for b in (fund, news, big)):
        sources.append("nse")
    intraday = intra_t.result if intra_t.ok else None
    dblock = _data_block([daily, index, intraday], timings, sources)
    if sources:
        dblock["notes"].append("Results, shareholding, deals and insider filings from NSE%s." % (
            "; headlines from The Economic Times" if isinstance(news, dict) and news.get("available") else ""))
    if isinstance(an, dict) and an.get("available"):
        used = [x["name"] for x in an.get("sources") or [] if x.get("ok")]
        if used:
            dblock["notes"].append("Analyst views from %s (beside the verdict; they never change a probability)."
                                   % ", ".join(used))
    dblock["notes"].extend(notes)

    result = {
        "ok": True, "kind": "analysis", "generated_at": gen, "query": q, "symbol": sym, "name": name,
        "industry": industry, "isin": isin, "alternatives": res.get("alternatives") or [],
        "price": price, "market": st, "timeframe": tf, "summary": summ, "odds": odds_block, "technical": tech, "smc": smc_out,
        "fundamentals": fund, "news": news, "big_money": big, "analysts": an, "outlook": outlook_b,
        "order_flow": of_b, "verdict": v,
        "warnings": _dedupe(warnings), "data": dblock, "disclaimer": DISCLAIMER,
    }
    return {k: result[k] for k in KEYS}


OUTLOOK_NOTE = ("Levels and long term describe the past: the levels come from the same price history as the odds, the "
                "long-term record from the filings and the last one to two years of prices. They do not vote in the "
                "verdict and do not change a probability.")


def outlook_block(daily, index, price, tech, fund, an):
    """The §10.11 "outlook" block from what the page already has (no network): outlook.levels on the daily bars
    (with the nearest resistance above the price), outlook.target_reach of the analysts' median target, and
    outlook.long_term from the bars, NIFTY 50, the fundamentals block and the analysts' count (shown, not counted)."""
    from nsetrader import outlook
    if daily is None or not len(daily):
        return _unavailable("no daily prices", note=OUTLOOK_NOTE)
    last = (price or {}).get("last") or daily.c[-1]
    lv = (tech or {}).get("levels") or {}
    res = next((x.get("price") for x in lv.get("resistance") or [] if x.get("price") and x["price"] > last), None)
    levels = outlook.levels(daily, resistance=res)
    an = an if isinstance(an, dict) else {}
    tg = an.get("targets") or {} if an.get("available") else {}
    reach = outlook.target_reach(levels.get("atr_pct"), last, tg.get("median"), tg.get("upside_pct")) \
        if levels.get("available") else None
    counted = (an.get("indicator") or {}).get("text") if an.get("available") else None
    lt = outlook.long_term(daily, index, fund=fund if isinstance(fund, dict) else None, analysts_text=counted)
    return {"available": bool(levels.get("available") or lt.get("available")), "levels": levels,
            "target_reach": reach, "long_term": lt, "note": OUTLOOK_NOTE}


ODDS_STOP_NOTE = ("You picked %s. The odds reach 3 months at most (the history tables go no further), so this question "
                  "is answered for 3 months; the time-frame card looks further ahead with scenarios, not chances.")
GENERAL_ODDS_NOTE = ("General view: the question is asked for 1 month; pick another period in the list. The long term "
                     "is in the time-frame card, as scenarios, not chances.")
TIMEFRAME_NOTE = ("Readings for the time frame you picked. Up to 3 months the chance comes from the odds (method V). "
                  "Beyond 3 months there is no chance on this page: the scenarios work the company's own profit "
                  "growth and P/E through to a price, as stated assumptions. Nothing here is a forecast or advice, "
                  "and the time frame never changes a probability.")
PILLAR_WORD = {"technical": "the chart", "news": "the news", "big_money": "big money",
               "fundamentals": "the fundamentals"}


def _odds_horizon(hz):
    """The odds' horizon for a time frame: itself up to 3 months, 3 months beyond, 1 month for the general view."""
    return hz if hz in ODDS_HORIZONS else GENERAL_ODDS if hz == GENERAL else ODDS_HORIZONS[-1]


def horizon_note(hz):
    """The odds card's line when the question's horizon is not the time frame picked."""
    return GENERAL_ODDS_NOTE if hz == GENERAL else ODDS_STOP_NOTE % HORIZON_LABEL[hz]


def _leans_on(hz):
    w = WEIGHTS[hz]
    if len(set(w.values())) == 1:
        return "all four readings evenly (%d%% each)" % round(100.0 / len(w))
    top = sorted(PILLARS, key=lambda k: -w[k])[:2]
    return "%s (%d%%) and %s (%d%%)" % (PILLAR_WORD[top[0]], round(w[top[0]] * 100), PILLAR_WORD[top[1]],
                                         round(w[top[1]] * 100))


def _level_point(conf, close, label):
    """Half of similar past cases touched +X%, one in five +Y%, half dipped Z% (method V's confidence row)."""
    if not conf or not close or conf.get("50") is None:
        return None
    up50, up20, dip = conf.get("50"), conf.get("20"), conf.get("dip_50")
    t = "Half of similar past cases touched %+.1f%% (%s) within %s" % (up50, _inr(close * (1 + up50 / 100.0)), label)
    if up20 is not None:
        t += "; one in five reached %+.1f%% (%s)" % (up20, _inr(close * (1 + up20 / 100.0)))
    if dip is not None:
        t += "; half dipped %.1f%% (%s) at some point" % (dip, _inr(close * (1 - dip / 100.0)))
    return t + "."


def _near_points(hz, label, q, conf, close, tech, smc_b, news, span, group=None):
    """The near-term points (1 day to 3 months, and the general view's near term): the chance asked, the levels,
    the chart, the news, events due inside the period, the last span of the same length."""
    from nsetrader import outlook
    pts = []

    def add(tone, key, text):
        if text:
            pts.append({"tone": tone, "key": key, "text": text, "group": group})

    if q.get("text"):
        br = (q.get("base_rate") or {}).get("text")
        add("info", "odds", q["text"] + (" " + br if br else ""))
    add("info", "levels", _level_point(conf, close, label))
    if isinstance(tech, dict) and tech.get("available"):
        lab = tech.get("label")
        t = "Chart %s (%s/100), trend %s" % (lab, tech.get("score"), tech.get("trend"))
        bias = (smc_b or {}).get("bias") or {} if isinstance(smc_b, dict) and smc_b.get("available") else {}
        tf_bias = bias.get("15m") if hz == "1d" else bias.get("1d")
        if tf_bias:
            t += "; SMC structure %s on the %s chart (descriptive)" % (tf_bias, "15-minute" if hz == "1d" else "daily")
        add("good" if lab == "Bullish" else "warn" if lab == "Bearish" else "info", "technical", t + ".")
    if isinstance(news, dict) and news.get("available") and HORIZON_KIND.get(hz) in ("near", "general"):
        sc = news.get("score")
        add("good" if (sc or 50) >= 60 else "warn" if (sc or 50) <= 40 else "info", "news",
            "News %s (%s/100) over the recent stories." % (news.get("label"), sc))
    key = hz if hz in ODDS_HORIZONS else GENERAL_ODDS
    days = int(math.ceil(outlook.SPANS[key][1] * 7 / 5.0)) + 1
    due = [e for e in ((news or {}).get("upcoming") or []) if isinstance(e, dict)
           and e.get("days_away") is not None and 0 <= e["days_away"] <= days]
    if due:
        add("warn", "events", "Inside %s: %s. Prices can jump on such days." % (
            "your time frame" if hz in ODDS_HORIZONS else "the next month", "; ".join(
                "%s on %s" % (e.get("event"), _day(e.get("date"))) for e in due[:3])))
    if span and span.get("available"):
        add(span.get("tone") or "info", "past", span["reasons"][0]["text"])
    return pts


def _long_points(sc, fund, an, group=None):
    """The look-ahead points (6 months to 5 years, and the general view's long term): the scenarios and what moves
    them, the fundamental score. Never a chance."""
    pts = []
    if sc.get("available"):
        for d in sc.get("drivers") or []:
            pts.append(dict(d, group=group))
    else:
        pts.append({"tone": "info", "key": "scenarios", "group": group,
                    "text": "No scenarios for %s: %s." % (sc.get("label"), sc.get("reason") or "not available")})
    if isinstance(fund, dict) and fund.get("available") and fund.get("score") is not None:
        s = fund["score"]
        pts.append({"tone": "good" if s >= 60 else "warn" if s < 45 else "info", "key": "fundamentals",
                    "group": group, "text": "Fundamentals %d of 100 (%s)%s" % (
                        s, fund.get("label"), ": " + fund["reasons"][0] if fund.get("reasons") else ".")})
    return pts


def timeframe_block(hz, *, daily, index, odds_block=None, tech=None, smc_b=None, news=None, fund=None,
                    outlook_b=None, an=None, v=None, last=None):
    """The §10.12 "timeframe" block: what the page says for the time frame the reader picked, from the blocks it
    already has (no network).

    1 day to 3 months: the chance of the question asked and the levels half / one in five of similar past cases
    touched within that time (method V, from the odds block), the chart, the news and events due inside the time
    frame, and the last span of the same length. 6 months to 5 years: the look ahead, as bear / base / bull
    scenarios from the company's own profit growth and P/E (nsetrader.scenarios) and what moves them; no
    probability (the odds stop at 3 months). General: the near term (1 month) and the 3-year scenarios together.
    Every point is descriptive or a stated assumption; none changes a probability, a score or the verdict."""
    from nsetrader import outlook, scenarios as scen
    label, kind = HORIZON_LABEL[hz], HORIZON_KIND[hz]
    odds_hz = _odds_horizon(hz)
    ob = odds_block if isinstance(odds_block, dict) and odds_block.get("available") else {}
    q = ob.get("query") or {}
    close = ob.get("close")
    conf = (ob.get("confidence_upside") or {}).get(odds_hz)
    price = last or close
    an = an if isinstance(an, dict) else {}
    targets = an.get("targets") if an.get("available") else None
    sc, span, points = None, None, []
    if kind in ("near", "mid"):
        span = outlook.span_view(daily, index, hz) if daily is not None and len(daily) else \
            {"available": False, "reason": "no daily prices", "label": label}
        points = _near_points(hz, label, q, conf, close, tech, smc_b, news, span)
    elif kind == "long":
        sc = scen.scenarios(fund, price, SCENARIO_YEARS[hz], targets=targets)
        points = _long_points(sc, fund, an)
    else:
        sc = scen.scenarios(fund, price, SCENARIO_YEARS[hz], targets=targets)
        points = (_near_points(hz, HORIZON_LABEL[GENERAL_ODDS], q, conf, close, tech, smc_b, news, None, "near") +
                  _long_points(sc, fund, an, "long"))
    if kind == "long":
        text = ("For %s: the chances on this page reach 3 months at most, so this time frame looks ahead with "
                "scenarios from the company's own numbers. " % label) + (
            sc["text"] if sc.get("available") else "No scenarios: %s." % sc.get("reason"))
    elif kind == "general":
        near = q.get("text") or "no chance could be measured for 1 month."
        far = sc["text"] if sc.get("available") else "no 3-year scenarios (%s)." % sc.get("reason")
        text = "General view. Near term: %s Long term: %s" % (near, far[0].lower() + far[1:] if
                                                               far.startswith("In ") else far)
    else:
        text = "For %s: %s" % (label, q["text"]) if q.get("text") else "For %s: no chance could be measured." % label
    vfor = "the general view" if kind == "general" else label
    if isinstance(v, dict) and v.get("label") and v.get("overall") is not None:
        text += " The verdict for %s is %s%s; it leans on %s." % (vfor, v["label"], " (%s)" % v["lean"] if v.get("lean")
                                                                  else "", _leans_on(hz))
    else:
        text += " The verdict for %s leans on %s." % (vfor, _leans_on(hz))
    return {"available": True, "key": hz, "label": label, "kind": kind, "odds_horizon": odds_hz,
            "odds_cover": kind in ("near", "mid"), "weights": dict(WEIGHTS[hz]), "leans_on": _leans_on(hz),
            "order": list(CARD_ORDER[kind]), "past": span, "scenarios": sc, "points": points, "text": text,
            "note": TIMEFRAME_NOTE}


def _summary_timeframe(tf):
    """What stocksummary.summarize needs to know about the time frame (the label, whether the odds cover it, the
    order the facts are read in, what to lead with)."""
    if not isinstance(tf, dict) or not tf.get("key"):
        return None
    kind = tf.get("kind")
    order = {
        "long": ("price", "timeframe", "scenarios", "verdict", "fundamentals", "analysts", "big_money", "long_term",
                 "odds", "technical", "news"),
        "general": ("price", "timeframe", "verdict", "odds", "technical", "scenarios", "fundamentals", "analysts",
                    "news", "big_money"),
        "near": ("price", "timeframe", "verdict", "odds", "technical", "news", "analysts", "fundamentals", "big_money"),
    }.get(kind, ("price", "timeframe", "verdict", "odds", "analysts", "technical", "fundamentals", "news",
                 "big_money"))
    focus = {
        "long": ("the look ahead: the base, bear and bull scenarios as given (stated assumptions about profit growth "
                 "and the P/E, not forecasts), what moves them, the results and the analysts; the chances on the page "
                 "stop at 3 months, so say there is no chance for this time frame"),
        "general": ("both the near term (the chance for 1 month and the chart) and the long term (the 3-year "
                    "scenarios as given, stated assumptions, not forecasts, and the results)"),
        "near": "the chance for that time frame, the chart and the news",
    }.get(kind, "the chance for that time frame, the analysts and the chart")
    tones = {"long": ("timeframe_tone", "fundamentals_tone", "analysts_tone"),
             "general": ("technical_tone", "timeframe_tone", "fundamentals_tone", "analysts_tone")}.get(
        kind, ("timeframe_tone", "technical_tone", "analysts_tone", "fundamentals_tone"))
    return {"key": tf["key"], "label": tf.get("label"), "odds_cover": bool(tf.get("odds_cover")), "order": order,
            "focus": focus, "tones": tones}


def _facts(price, v, an, odds_block, tech, fund, news, big, tf=None, outlook_b=None):
    """Short plain sentences the page already shows, for the summary (stocksummary.summarize)."""
    f = {}
    if isinstance(price, dict) and price.get("last") is not None:
        s = "Last %s (%+.2f%%)" % (_inr(price["last"]), price.get("change_pct") or 0)
        if price.get("high_52w"):
            s += ", %+.1f%% from the 52-week high of %s" % (price.get("from_52w_high_pct") or 0, _inr(price["high_52w"]))
        f["price"] = s
    if isinstance(tf, dict) and tf.get("available") and tf.get("label"):
        past = tf.get("past") or {}
        sc = tf.get("scenarios") or {}
        kind = tf.get("kind")
        if kind == "long":
            f["timeframe"] = ("Time frame picked: %s. The page has no chance beyond 3 months; it looks ahead with "
                              "scenarios instead" % tf["label"])
        elif kind == "general":
            f["timeframe"] = ("General view: the near term (the chance for 1 month) and the long term (3-year "
                              "scenarios, not chances)")
        else:
            f["timeframe"] = "Time frame picked: %s" % tf["label"] + (
                ". " + past["reasons"][0]["text"] if past.get("available") else "")
        if sc.get("available"):
            f["scenarios"] = "Scenarios (assumptions, not forecasts): " + sc["text"]
            b = next(c for c in sc["cases"] if c["key"] == "base")
            f["timeframe_tone"] = ("positive" if b["return_pct"] > 0 else "negative",
                                   "Base scenario %s: %s (%+.1f%%), an assumption" % (
                                       sc["label"], _inr(b["price"]), b["return_pct"]))
        elif past.get("available"):
            f["timeframe_tone"] = ({"good": "positive", "warn": "negative"}.get(past.get("tone"), "neutral"),
                                   "Past %s: %s, %s %s" % (tf["label"], past.get("return_text"),
                                                           past.get("vs_index") or "no comparison with",
                                                           past.get("index") or "the index"))
        # the one thing to watch, for the final analysis: the time frame's first caution, else the verdict's conflict
        warn = next((p["text"] for p in tf.get("points") or [] if p.get("tone") == "warn"
                     and p.get("key") != "growth"), None)
        if warn:
            f["caution"] = warn
    if not f.get("caution") and isinstance(v, dict) and v.get("conflict"):
        f["caution"] = v["conflict"]
    lt = (outlook_b or {}).get("long_term") if isinstance(outlook_b, dict) else None
    if isinstance(lt, dict) and lt.get("available") and lt.get("summary"):
        f["long_term"] = "Long-term record: " + lt["summary"]
    if isinstance(v, dict) and v.get("overall") is not None:
        f["verdict"] = "Overall reading %s%s (agreement %s)" % (v["label"], " (%s)" % v["lean"] if v.get("lean") else "",
                                                               v.get("agreement_label"))
    if isinstance(an, dict) and an.get("available"):
        ind = an.get("indicator") or {}
        s = "Analysts: %s — %s" % (ind.get("label"), ind.get("text"))
        tg = an.get("targets") or {}
        if tg.get("median") and tg.get("n", 0) >= 2:
            s += " Median target %s (%+.1f%%)." % (_inr(tg["median"]), tg.get("upside_pct") or 0)
        f["analysts"] = s
        f["analysts_tone"] = ({"up": "positive", "down": "negative"}.get(ind.get("tone"), "neutral"),
                              "Analysts %s: %s of %s in favour" % (str(ind.get("label")).lower(), ind.get("favor"),
                                                                   ind.get("n")) if ind.get("n") else None)
    q = (odds_block or {}).get("query") or {} if isinstance(odds_block, dict) else {}
    if q.get("text"):
        f["odds"] = q["text"] + ((" Base rate: " + q["base_rate"]["text"]) if (q.get("base_rate") or {}).get("text") else "")
    if isinstance(tech, dict) and tech.get("available"):
        f["technical"] = "Chart %s (%s/100), trend %s" % (tech.get("label"), tech.get("score"), tech.get("trend"))
        f["technical_tone"] = ({"Bullish": "positive", "Bearish": "negative"}.get(tech.get("label"), "neutral"),
                               "Chart %s, trend %s" % (str(tech.get("label")).lower(), tech.get("trend")))
    if isinstance(fund, dict) and fund.get("available") and fund.get("score") is not None:
        f["fundamentals"] = "Fundamentals %s (%d/100)%s" % (fund.get("label"), fund["score"],
                                                           ": " + fund["reasons"][0] if fund.get("reasons") else "")
        f["fundamentals_tone"] = ("positive" if fund["score"] >= 60 else "negative" if fund["score"] < 40 else "neutral",
                                  "Results %s (%d/100)" % (str(fund.get("label")).lower(), fund["score"]))
    if isinstance(news, dict) and news.get("available"):
        f["news"] = "News %s (%s/100)%s" % (news.get("label"), news.get("score"),
                                            ": " + news["summary"] if news.get("summary") else "")
    if isinstance(big, dict) and big.get("available"):
        f["big_money"] = "Big money %s%s" % (big.get("label"), ": " + big["reasons"][0] if big.get("reasons") else "")
    return f


def _await(task, timeout, prog, stage, what, t_start):
    """Wait for a pillar task up to `timeout` s from its start, reporting progress once a second."""
    if task is None:
        return None
    end = task.t0 + float(timeout)
    k = 0
    while not task.done.is_set():
        left = end - time.time()
        if left <= 0:
            break
        prog(stage, 0, 1, "%s · %.0f s" % (what, time.time() - t_start))
        task.wait(min(1.0, left))
        k += 1
    if task.done.is_set():
        prog(stage, 1, 1, what)
    if task.ok and isinstance(task.result, dict):
        return task.result
    return None


def _task_unavailable(task, what, timeout):
    if task is None:
        return _unavailable("the %s module is not available" % what, score=None, label="Not available")
    if not task.done.is_set():
        return _unavailable("%s did not answer within %d s" % (what.capitalize(), timeout), score=None,
                            label="Not available")
    return _unavailable("%s failed: %s" % (what.capitalize(), _plain(task.error) if task.error else "no answer"),
                        score=None, label="Not available")


def _smc_out(b):
    """The §10.3 smc block: the per-bar states and feature vectors stay inside (they are the technical score's
    input), the page gets bias, timeframes, drawables, summary and the evidence note."""
    if not isinstance(b, dict):
        return _unavailable("no SMC reading", evidence_note=SMC_EVIDENCE)
    out = {k: v for k, v in b.items() if k not in ("states", "features")}
    out.setdefault("evidence_note", SMC_EVIDENCE)
    if out.get("available") and out.get("summary") and SMC_EVIDENCE not in out["summary"]:
        out["summary"] = out["summary"].rstrip() + " " + SMC_EVIDENCE
    return out


# ------------------------------------------------------------------ text output (the CLI)

def _wrap(text, width=96, indent="  "):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(indent + cur)
            cur = w
        else:
            cur = (cur + " " + w) if cur else w
    if cur:
        lines.append(indent + cur)
    return "\n".join(lines)


def format_text(res):
    """The analysis in plain words, in the §10.3 order (header, verdict, odds, technical + SMC, fundamentals,
    news, big money, warnings, disclaimer). Probabilities are "about N%" with the horizon and the base rate."""
    L = []
    if not res.get("ok"):
        L.append(res.get("message") or "No analysis.")
        alts = res.get("alternatives") or []
        if alts:
            L.append("")
            L.append("Did you mean:" if res.get("reason") == "not_found" else "Choose one:")
            for a in alts:
                L.append("  %-14s %s%s" % (a["symbol"], a.get("name") or "", (" (%s)" % a["note"]) if a.get("note") else ""))
            L.append("")
            L.append("Run again with the symbol, e.g.: python3 -m nsetrader analyze %s" % alts[0]["symbol"])
        L.append("")
        L.append(res.get("disclaimer") or DISCLAIMER)
        return "\n".join(L)
    p = res.get("price") or {}
    head = "%s (%s)" % (res.get("name") or res["symbol"], res["symbol"])
    if res.get("industry"):
        head += " · %s" % res["industry"]
    L.append(head)
    L.append("=" * min(96, len(head)))
    if p.get("available", True) and p.get("last") is not None:
        line = "Last %s" % _inr(p["last"])
        if p.get("change") is not None:
            line += "  %+.2f (%+.2f%%)" % (p["change"], p["change_pct"])
        line += "  · %s %s, delayed" % ("close" if p.get("complete") else "as of", (p.get("as_of") or "")[:16].replace("T", " "))
        L.append(line)
        if p.get("high_52w"):
            L.append("52-week range %s - %s (%+.1f%% from the high)" % (_inr(p["low_52w"]), _inr(p["high_52w"]),
                                                                     p.get("from_52w_high_pct") or 0))
    else:
        L.append("Price: %s" % p.get("reason", "unavailable"))
    alts = res.get("alternatives") or []
    if alts:
        L.append("Also matched: %s" % ", ".join(a["symbol"] for a in alts[:4]))
    L.append("")

    sm = res.get("summary") or {}
    if sm.get("conclusion"):
        L.append("FINAL ANALYSIS (%s)" % ("Gemini" if sm.get("conclusion_engine") == "gemini" else "rules"))
        L.append(_wrap(sm["conclusion"]))
        L.append(_wrap(sm.get("conclusion_note") or ""))
        L.append("")
    if sm.get("text"):
        L.append("SUMMARY (%s)" % ("Gemini" if sm.get("engine") == "gemini" else "rules"))
        L.append(_wrap(sm["text"]))
        for pt in sm.get("points") or []:
            L.append(_wrap("%s %s" % ({"positive": "+", "negative": "-"}.get(pt.get("tone"), "·"), pt.get("text"))))
        L.append("")

    tf = res.get("timeframe") or {}
    if tf.get("available"):
        L.append("TIME FRAME (%s)" % tf.get("label"))
        if tf.get("text"):
            L.append(_wrap(tf["text"]))
        for pt in tf.get("points") or []:
            L.append(_wrap("%s %s" % ({"good": "+", "warn": "-"}.get(pt.get("tone"), "·"), pt.get("text"))))
        L.append(_wrap(tf.get("note") or TIMEFRAME_NOTE))
        L.append("")

    v = res.get("verdict") or {}
    L.append("VERDICT (%s)" % HORIZON_LABEL.get(v.get("horizon"), v.get("horizon")))
    if v.get("overall") is not None:
        L.append("  Overall: %s%s · agreement %s (%d/100)" % (v["label"], " (%s)" % v["lean"] if v.get("lean") else "",
                                                           v["agreement_label"], v["agreement"]))
    else:
        L.append("  %s" % v.get("text", "No verdict."))
    for k in PILLARS:
        pv = (v.get("pillars") or {}).get(k) or {}
        if pv.get("used"):
            L.append("  %-13s %3d/100 %-18s weight %d%%" % (PILLAR_NAME[k], pv["score"], pv.get("label") or "",
                                                          round(pv["weight"] * 100)))
        else:
            L.append("  %-13s   no data (%s)" % (PILLAR_NAME[k], pv.get("why_not") or "not available"))
    if v.get("conflict"):
        L.append(_wrap(v["conflict"]))
    L.append(_wrap(v.get("honesty") or HONESTY))
    L.append("")

    o = res.get("odds") or {}
    L.append("HOW FAR COULD IT GO? (from history, not a forecast)")
    if o.get("available"):
        qy = o.get("query") or {}
        if qy.get("text"):
            L.append(_wrap(qy["text"]))
        if qy.get("headline"):
            L.append(_wrap(qy["headline"]))
        if qy.get("came_true"):
            L.append(_wrap(qy["came_true"]))
        if (qy.get("base_rate") or {}).get("text"):
            L.append(_wrap("For context, %s" % qy["base_rate"]["text"][0].lower() + qy["base_rate"]["text"][1:]))
        if qy.get("confidence_row"):
            L.append(_wrap(qy["confidence_row"]))
        for k in ("stretch", "warning", "direction", "note"):
            if qy.get(k):
                L.append(_wrap(qy[k]))
        from nsetrader import odds as odds_mod
        L.append("  Touch +X% within (about):")
        for hzo in o.get("horizons") or []:
            cells = o.get("touch_up", {}).get(hzo["key"]) or []
            L.append("    %-9s %s" % (hzo["label"], "  ".join("+%s%%: %s" % (_num(c["pct"]), odds_mod.pct_text(c["p"]))
                                                           for c in cells)))
        L.append("  Upside at 80% / 50% / 20% confidence:")
        for hzo in o.get("horizons") or []:
            cu = (o.get("confidence_upside") or {}).get(hzo["key"]) or {}
            L.append("    %-9s +%s%% / +%s%% / +%s%%" % (hzo["label"], _pct1(cu.get("80")), _pct1(cu.get("50")),
                                                       _pct1(cu.get("20"))))
        for n in (o.get("notes") or [])[:1]:
            L.append(_wrap(n))
    else:
        L.append("  Not available: %s" % o.get("reason", "no data"))
    L.append("")

    t = res.get("technical") or {}
    L.append("TECHNICAL + SMC")
    if t.get("available"):
        L.append("  Score %s/100 (%s), trend %s" % (t.get("score"), t.get("label"), t.get("trend")))
        for sgl in t.get("signals") or []:
            L.append("  %s %-18s %s" % ("+" if sgl.get("ok") else "-", sgl["name"], sgl["value"]))
        lv = t.get("levels") or {}
        if lv.get("support"):
            L.append("  Support:    %s" % "; ".join("%s (%s)" % (_inr(x["price"]), x["basis"]) for x in lv["support"]))
        if lv.get("resistance"):
            L.append("  Resistance: %s" % "; ".join("%s (%s)" % (_inr(x["price"]), x["basis"]) for x in lv["resistance"]))
        for stp in t.get("setups") or []:
            L.append("  Setup: %s - entry %s, stop %s%s" % (stp["label"], _inr(stp["entry"]), _inr(stp["stop"]),
                                                          ", chart target %s" % _inr(stp["ta_target"]) if stp.get("ta_target") else ""))
    else:
        L.append("  Not available: %s" % t.get("reason", "no data"))
    s = res.get("smc") or {}
    if s.get("available"):
        b = s.get("bias") or {}
        L.append("  SMC bias: %s (1D %s, 60m %s, 15m %s)" % (b.get("label") or b.get("combined"), b.get("1d") or "—",
                                                          b.get("60m") or "—", b.get("15m") or "—"))
        tf = (s.get("timeframes") or {}).get("1d") or {}
        if tf.get("summary"):
            L.append(_wrap(tf["summary"]))
    else:
        L.append("  SMC: %s" % (s.get("reason") or "not available"))
    L.append(_wrap(s.get("evidence_note") or SMC_EVIDENCE))
    L.append("")

    f = res.get("fundamentals") or {}
    L.append("FUNDAMENTALS")
    if f.get("available"):
        cov = f.get("coverage") or {}
        L.append("  Score %s (%s), %s of %s points of filed data" % (
            "%d/100" % f["score"] if f.get("score") is not None else "none", f.get("label"), cov.get("points"),
            cov.get("of", 100)))
        for qr in (f.get("quarters") or [])[:4]:
            L.append("  %-8s revenue %s cr (%s YoY), net profit %s cr (%s YoY), EPS %s" % (
                qr.get("period") or qr.get("fiscal") or "", _num(qr.get("revenue_cr")), _pct(qr.get("rev_yoy_pct")),
                _num(qr.get("net_profit_cr")), _pct(qr.get("profit_yoy_pct")), _num(qr.get("eps"))))
        val = f.get("valuation") or {}
        bits = []
        for k, lab, unit in (("pe", "P/E", ""), ("sector_pe", "sector P/E", ""), ("pb", "P/B", ""),
                             ("roe_pct", "ROE", "%"), ("de", "D/E", ""), ("div_yield_pct", "dividend yield", "%")):
            if val.get(k) is not None:
                bits.append("%s %s%s" % (lab, _num(val[k]), unit))
        if bits:
            L.append("  " + ", ".join(bits))
        sh = f.get("shareholding") or {}
        if sh.get("available", True) and sh.get("promoter") is not None:
            L.append("  Holdings %s: promoter %s%%, FII %s%%, DII %s%%, MF %s%%, retail %s%%" % (
                sh.get("as_of"), _num(sh.get("promoter")), _num(sh.get("fii")), _num(sh.get("dii")),
                _num(sh.get("mf")), _num(sh.get("retail"))))
        for r in (f.get("reasons") or [])[:4]:
            L.append(_wrap("· " + r))
    else:
        L.append("  Not available: %s" % f.get("reason", "no data"))
    L.append("")

    n = res.get("news") or {}
    L.append("NEWS")
    if n.get("available"):
        L.append("  %s/100 %s" % (n.get("score"), n.get("label")))
        if n.get("summary"):
            L.append(_wrap(n["summary"]))
        g = n.get("gemini") or {}
        if n.get("engine"):
            L.append(_wrap("Headlines read by %s%s; the 0-100 score stays on the validated lexicon. %s" % (
                "Gemini" if n["engine"] in ("gemini", "mixed") else "the lexicon",
                (" (Gemini not used: %s)" % n["engine_reason"]) if n["engine"] == "lexicon" and n.get("engine_reason")
                else "", g.get("note") or "")))
        for it in (n.get("items") or [])[:5]:
            L.append(_wrap("%+.1f %s (%s)" % (it.get("sentiment") or 0, it["title"], it.get("source") or "")))
        for e in (n.get("upcoming") or [])[:3]:
            L.append("  Upcoming: %s %s" % (e.get("date"), e.get("event")))
    else:
        L.append("  Not available: %s" % n.get("reason", "no data"))
    L.append("")

    bm = res.get("big_money") or {}
    L.append("BIG MONEY")
    if bm.get("available"):
        L.append("  %s/100 %s · %s" % (bm.get("score"), bm.get("label"), (bm.get("coverage") or {}).get("text", "")))
        for r in (bm.get("reasons") or [])[:5]:
            L.append(_wrap("· " + r))
        cons = bm.get("consensus") or {}
        if cons.get("note") and cons.get("n"):
            L.append(_wrap(cons["note"]))
    else:
        L.append("  Not available: %s" % bm.get("reason", "no data"))
    L.append("")

    an = res.get("analysts") or {}
    L.append("WHAT ANALYSTS SAY")
    if an.get("available"):
        ind = an.get("indicator") or {}
        L.append(_wrap("%s · %s" % (ind.get("label"), ind.get("text"))))
        tg = an.get("targets") or {}
        if tg.get("median"):
            L.append("  Median target %s (%+.1f%%), range %s - %s (%d recent targets)" % (
                _inr(tg["median"]), tg.get("upside_pct") or 0, _inr(tg["low"]), _inr(tg["high"]), tg["n"]))
        for c in an.get("consensus") or []:
            if c.get("n"):
                L.append("  %s: %d analysts%s" % (c["source"], c["n"], ", consensus %s" % c["label"] if c.get("label") else ""))
        for vw in (an.get("views") or [])[:12]:
            L.append("    %-26s %-12s %-8s %12s  %s  (%s)" % (vw["firm"][:26], (vw.get("rating") or "—")[:12],
                                                          vw.get("stance") or "—", _inr(vw.get("target"), 0),
                                                          vw.get("date") or "", vw.get("source") or ""))
        if (an.get("summary") or {}).get("text"):
            L.append(_wrap(an["summary"]["text"]))
        L.append(_wrap(an.get("note") or ""))
    else:
        L.append("  Not available: %s" % an.get("reason", "no data"))
    L.append("")

    ol = res.get("outlook") or {}
    L.append("LEVELS AND LONG TERM (from the past, not a forecast)")
    lev = ol.get("levels") or {}
    if lev.get("available"):
        L.append("  %-10s %16s %16s %16s" % ("Within", "Half touched", "1 in 5 reached", "Half dipped"))
        for x in lev.get("levels") or []:
            L.append("  %-10s %16s %16s %16s" % (
                x["label"], "%+.1f%% %s" % (x["up_50_pct"], _inr(x["up_50_price"], 0)),
                "%+.1f%% %s" % (x["up_20_pct"], _inr(x["up_20_price"], 0)),
                "%+.1f%% %s" % (-x["down_50_pct"], _inr(x["down_50_price"], 0))))
        for r in lev.get("reasons") or []:
            L.append(_wrap("· " + r["text"]))
    else:
        L.append("  Levels not available: %s" % (lev.get("reason") or ol.get("reason") or "no data"))
    if (ol.get("target_reach") or {}).get("text"):
        L.append(_wrap(ol["target_reach"]["text"]))
    lt = ol.get("long_term") or {}
    if lt:
        L.append("  Long term (years): %s" % (lt.get("summary") or lt.get("label")))
        for r in lt.get("reasons") or []:
            L.append(_wrap({"good": "+ ", "warn": "! "}.get(r.get("tone"), "· ") + r["text"]))
    L.append(_wrap(ol.get("note") or OUTLOOK_NOTE))
    L.append("")

    if res.get("warnings"):
        L.append("WARNINGS")
        for w in res["warnings"]:
            L.append(_wrap("! " + w))
        L.append("")
    d = res.get("data") or {}
    tm = d.get("timings_s") or {}
    if tm:
        L.append("Data: %s · %.1f s (fundamentals %.1f s, news %.1f s, big money %.1f s)" % (
            ", ".join(d.get("providers") or []), tm.get("total") or 0, tm.get("fundamentals") or 0,
            tm.get("news") or 0, tm.get("big_money") or 0))
    L.append(res.get("disclaimer") or DISCLAIMER)
    return "\n".join(L)


def _num(x):
    if x is None:
        return "—"
    if isinstance(x, (int, float)):
        if abs(x) >= 1000:
            return market.format_indian(x, 0) if hasattr(market, "format_indian") else "%.0f" % x
        return ("%.2f" % x).rstrip("0").rstrip(".")
    return str(x)


def _pct(x):
    return "—" if x is None else "%+.1f%%" % x


def _pct1(x):
    return "—" if x is None else "%.1f" % x
