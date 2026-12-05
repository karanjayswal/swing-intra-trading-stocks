"""nsetrader.analyze (DESIGN 10.3): the orchestrator, the technical block, the verdict and the CLI.

Offline, end to end: daily / 5-minute bars from tests/fixtures/market (NSETRADER_FIXTURES), and every NSE and
Google News request answered from the real captures the pillar owners use (tests/fixtures/fundamentals,
tests/fixtures/skills/trader-analyst and trader-news, tests/fixtures/stock), through a fake net.fetch keyed on
the URL (StockNet). The clock is pinned to Tue 24-Nov-2026 10:00 IST (an NSE holiday, so the 23-Nov close).
Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_analyze
"""

import contextlib
import copy
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from nsetrader import analyze as A
from nsetrader import bigmoney, cli, data, fundamentals, net, newsscore, odds
from tests.test_bigmoney import FakeNet as BigNet
from tests.test_bigmoney import GN
from tests.test_fundamentals import Router
from tests.test_newsscore import NAMES, NEWS
from tests.test_newsscore import FakeNet as NewsNet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
STOCK = os.path.join(ROOT, "tests", "fixtures", "stock")
ANALYSTS = os.path.join(ROOT, "tests", "fixtures", "analysts")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"
NOW = "2026-11-24 10:00"
EMPTY_RSS = b"<?xml version='1.0'?><rss><channel><title>none</title></channel></rss>"
ALLOWED_HOSTS = {"news.google.com", "www.nseindia.com", "www.nseindia.in", "archives.nseindia.com",
                 "nsearchives.nseindia.com", "nsearchives.nseindia.in",
                 "economictimes.indiatimes.com",     # the one news source since 2026-12-01 (ET section feeds)
                 # what analysts say (docs/design/analysts.md): broker reports, S&P Global counts, Tickertape
                 "trendlyne.com", "stockanalysis.com", "api.tickertape.in", "www.tickertape.in"}
_ENV = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE", "NSETRADER_GEMINI")


def _raw(*parts):
    with open(os.path.join(*parts), "rb") as fh:
        return fh.read()


class StockNet(object):
    """A fake net.fetch for a whole analysis: NSE filings (fundamentals' Router), Google News (the news query
    from the trader-news captures, the "target price" query from the big-money captures), NSE announcements,
    deals, PIT, SAST and FII/DII. Anything else is an HTTP 404 (and is recorded)."""

    def __init__(self, fail=()):
        self.urls = []
        self.lock = threading.Lock()
        self.router = Router()
        self.big = BigNet()
        self.etnews = NewsNet()
        self.fail = tuple(fail)

    def __call__(self, url, session=None, **kw):
        with self.lock:
            self.urls.append(url)
        for frag in self.fail:
            if frag in url:
                raise net.NetError("HTTP 503 from fake", status=503, url=url, host="fake")
        u = urllib.parse.unquote_plus(url)
        host = urllib.parse.urlsplit(url).netloc
        if host in ("trendlyne.com", "stockanalysis.com", "api.tickertape.in", "www.tickertape.in"):
            return analyst_fixture(url)
        if "economictimes" in u:              # one news source since 2026-12-01: ET site search + section feeds
            return self.big(url, session=session) if "target price" in u else self.etnews(url, session=session)
        if "news.google.com" in url:
            if "target price" in u:
                for name, f in GN.items():
                    if '"%s"' % name in u:
                        return _raw(STOCK, "google-news", f)
                return EMPTY_RSS
            for name, code in NAMES.items():
                if '"%s"' % name in u:
                    return _raw(NEWS, "google-%s.xml" % code)
            return EMPTY_RSS
        path = self.router.path_for(url)
        if path:
            return self.router(url, session=session)
        if "corporate-announcements" in url:
            code = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["symbol"][0]
            p = os.path.join(NEWS, "nse-%s.json" % code)
            return _raw(p) if os.path.exists(p) else b"[]"
        if "event-calendar" in url or "corporate-board-meetings" in url:
            return b"[]"
        return self.big(url, session=session)

    def hosts(self):
        return {urllib.parse.urlsplit(u).netloc for u in self.urls}


def analyst_fixture(url):
    """The captured analyst pages (tests/fixtures/analysts, RELIANCE and M&M); anything else is an HTTP 404."""
    u = urllib.parse.unquote(url)
    for code in ("RELIANCE", "M&M"):
        stem = code.replace("&", "_and_")
        if "trendlyne.com/research-reports/stock/%s/" % code in u:
            return _raw(ANALYSTS, "trendlyne-%s.html" % stem)
        if "stockanalysis.com/quote/nse/%s/" % code in u:
            return _raw(ANALYSTS, "stockanalysis-nse-%s.html" % stem)
        if "api.tickertape.in/search" in u and "text=%s&" % code in u:
            return _raw(ANALYSTS, "tickertape-search-%s.json" % stem)
    if "www.tickertape.in/stocks/reliance-industries-RELI" in u:
        return _raw(ANALYSTS, "tickertape-RELIANCE.html")
    if "www.tickertape.in/stocks/mahindra-and-mahindra-MAHM" in u:
        return _raw(ANALYSTS, "tickertape-M_and_M.html")
    raise net.NetError("HTTP 404 from fake", status=404, url=url, host=urllib.parse.urlsplit(url).netloc)


class Offline(unittest.TestCase):
    """Pinned clock, fixture bars, an empty cache and StockNet for every test."""

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in _ENV}
        self.cache = tempfile.mkdtemp(prefix="analyze-")
        os.environ.update(NSETRADER_NOW=NOW, NSETRADER_FIXTURES=MARKET, NSETRADER_CACHE=self.cache,
                          NSETRADER_GEMINI="0")      # deterministic offline: no Gemini call even with a key
        os.environ.pop("NSETRADER_PROVIDERS", None)
        self.real_fetch = net.fetch
        self.net = StockNet()
        net.fetch = self.net

    def tearDown(self):
        net.fetch = self.real_fetch
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.cache, ignore_errors=True)


def _daily(sym):
    return data.get_series(sym, "1d", A.DAILY_LOOKBACK_DAYS)


# ====================================================================== end to end (RELIANCE)

class EndToEnd(Offline):
    def setUp(self):
        super().setUp()
        self.stages = []
        t = time.time()
        self.res = A.analyze("reliance", progress=lambda s, d, n, m: self.stages.append((s, d, n, m)))
        self.secs = time.time() - t

    def test_shape_is_exactly_design_10_3(self):
        r = self.res
        self.assertEqual(tuple(r.keys()), A.KEYS)
        self.assertEqual(set(A.KEYS), {"ok", "kind", "generated_at", "query", "symbol", "name", "industry", "isin",
                                       "alternatives", "price", "market", "timeframe", "summary", "odds",
                                       "technical", "smc",
                                       "fundamentals", "news", "big_money", "analysts", "outlook", "order_flow",
                                       "verdict", "warnings", "data", "disclaimer"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["kind"], "analysis")
        self.assertEqual((r["query"], r["symbol"], r["isin"]), ("reliance", "RELIANCE.NS", "INE002A01018"))
        self.assertEqual(r["name"], "Reliance Industries Ltd.")
        self.assertEqual(r["industry"], "Oil Gas & Consumable Fuels")
        self.assertTrue(r["generated_at"].startswith("2026-11-24T10:00"))
        self.assertTrue(all(set(a) == {"symbol", "name"} for a in r["alternatives"]))
        self.assertEqual(r["disclaimer"], "Educational tool, not investment advice. Not a SEBI-registered adviser. "
                                          "Data is delayed and unofficial. Probabilities are measured from past "
                                          "prices, not promises.")
        json.dumps(r, allow_nan=False, ensure_ascii=False)                   # JSON-safe as it is
        self.assertLess(self.secs, 20)

    def test_price_and_market(self):
        p = self.res["price"]
        self.assertEqual((p["last"], p["prev_close"], p["change"], p["change_pct"]), (1351.0, 1377.5, -26.5, -1.92))
        self.assertEqual(p["as_of"], "2026-11-23T15:30:00+05:30")
        self.assertTrue(p["complete"] and p["delayed"])
        self.assertLessEqual(p["low_52w"], p["last"])
        self.assertGreaterEqual(p["high_52w"], p["last"])
        self.assertAlmostEqual(p["from_52w_high_pct"], round((1351.0 / p["high_52w"] - 1) * 100, 1))
        self.assertEqual(len(p["spark"]), 60)
        m = self.res["market"]
        self.assertEqual((m["state"], m["next_session_date"]), ("holiday", "2026-11-25"))
        self.assertIn("Prakash Gurpurb", self.res["warnings"][0])

    def test_odds_are_method_v_only(self):
        o = self.res["odds"]
        self.assertTrue(o["available"])
        self.assertEqual(o["method"], odds.METHOD)
        q = o["query"]
        self.assertEqual((q["pct"], q["horizon"], q["default"]), (5, "1w", True))
        self.assertAlmostEqual(q["p_touch"], 0.155, delta=0.01)              # method doc §1.6: 15.5%
        self.assertTrue(q["text"].startswith("About 15% chance of touching +5% (₹1,418.55) within 1 week"))
        self.assertIn("Reliance Industries does now", q["headline"])        # "Ltd." left out of the sentence
        self.assertIn("typical NIFTY 50 stock", q["base_rate"]["text"])
        self.assertNotIn(" will ", (q["text"] + q["headline"]).lower())
        # identical to a direct method-V call: SMC, news, fundamentals and big money change nothing
        direct = odds.odds(_daily("RELIANCE.NS"), query={"pct": 5.0, "horizon": "1w"}, name="Reliance Industries",
                           events=[])
        got = copy.deepcopy(o)
        got["query"].pop("default")
        self.assertEqual(got, direct)

    def test_pillars_are_wired_with_each_others_output(self):
        r = self.res
        daily = _daily("RELIANCE.NS")
        f = fundamentals.fundamentals("RELIANCE.NS", price=1351.0)
        self.assertTrue(r["fundamentals"]["available"])
        self.assertEqual(r["fundamentals"]["score"], f["score"])
        self.assertEqual(r["fundamentals"]["valuation"]["pe"], f["valuation"]["pe"])     # P/E at ₹1,351
        n = newsscore.news("RELIANCE.NS", horizon="1w", results=f)
        self.assertTrue(r["news"]["available"])
        self.assertEqual((r["news"]["score"], r["news"]["stories"]), (n["score"], n["stories"]))
        b = bigmoney.big_money("RELIANCE.NS", news_items=n, shareholding=f, last_price=1351.0, daily=daily)
        self.assertTrue(r["big_money"]["available"])
        self.assertEqual(r["big_money"]["score"], b["score"])
        self.assertEqual(r["big_money"]["components"], b["components"])
        self.assertTrue(r["big_money"]["components"]["holdings"]["used"])      # the shareholding was passed in
        # since 2026-12-01 broker calls come from ET headlines only; the captures hold none on RIL before 24-Nov
        # (it was >= 1 with the multi-outlet Google capture), so the wiring is checked by equality
        self.assertEqual(r["big_money"]["broker_calls"], b["broker_calls"])

    def test_technical_and_smc(self):
        t = self.res["technical"]
        self.assertTrue(t["available"])
        self.assertEqual(t["trend"], "up")
        self.assertEqual(t["coverage"]["points"], 100)
        self.assertEqual(t["score"], round(sum(t["parts"].values())))
        self.assertEqual([s["name"] for s in t["signals"]],
                         ["Trend", "Momentum", "Relative strength", "SMC structure", "Volume"])
        self.assertEqual(t["indicators"]["atr_pct"], 2.2)
        for x in t["levels"]["support"]:
            self.assertLess(x["price"], 1351.0)
        for x in t["levels"]["resistance"]:
            self.assertGreater(x["price"], 1351.0)
        s = self.res["smc"]
        self.assertTrue(s["available"])
        self.assertNotIn("states", s)
        self.assertNotIn("features", s)
        self.assertEqual(set(s["timeframes"]), {"1d", "60m", "15m"})
        self.assertEqual(s["bias"]["1d"], "bullish")
        ev = s["timeframes"]["1d"]["last_event"]
        self.assertEqual((ev["type"], ev["dir"], ev["time"], ev["level"]), ("CHoCH", "up", "2026-11-11", 1333.0))
        self.assertTrue(s["summary"].endswith(A.SMC_EVIDENCE))
        self.assertEqual(s["evidence_note"], A.SMC_EVIDENCE)
        self.assertIsInstance(s["drawables"]["1d"], list)

    def test_verdict_follows_the_weights(self):
        v = self.res["verdict"]
        w = A.WEIGHTS["1w"]
        used = {k: p["score"] for k, p in v["pillars"].items() if p["used"]}
        self.assertEqual(set(used), {"technical", "news", "big_money", "fundamentals"})
        overall = sum(w[k] * s for k, s in used.items()) / sum(w[k] for k in used)
        self.assertAlmostEqual(v["overall"], overall, delta=0.6)          # pillar scores are shown rounded
        self.assertEqual(v["horizon"], "1w")
        self.assertEqual({k: p["weight"] for k, p in v["pillars"].items()}, w)
        self.assertEqual(v["honesty"], A.HONESTY)
        self.assertIn(v["label"], ("Bullish", "Neutral", "Bearish"))
        self.assertTrue(v["text"].startswith("Overall: %s" % v["label"]))
        self.assertTrue(0 <= v["agreement"] <= 100)

    def test_analysts_and_summary_beside_the_verdict(self):
        an = self.res["analysts"]
        self.assertTrue(an["available"], an.get("reason"))
        ok = {x["id"] for x in an["sources"] if x["ok"]}
        self.assertTrue({"trendlyne", "stockanalysis", "tickertape"} <= ok, an["sources"])
        self.assertTrue(an["views"])
        self.assertIn("never changes a probability", an["note"])
        self.assertEqual(an["currency"], "INR")
        self.assertNotIn("analysts", self.res["verdict"]["pillars"])          # beside the verdict, not a pillar
        s = self.res["summary"]
        self.assertEqual(s["engine"], "rules")                                 # NSETRADER_GEMINI=0
        self.assertTrue(s["text"].startswith("Reliance Industries Limited is engaged in refining"))
        self.assertNotRegex(s["text"].lower(), r"\bwill\b")
        self.assertIn("never changes a probability", s["note"])
        for k in ("analysts", "summary"):
            self.assertIn(k, self.res["data"]["timings_s"])
        self.assertTrue(any(n.startswith("Analyst views from ") for n in self.res["data"]["notes"]))

    def test_progress_stages_in_order(self):
        seen = []
        for s, _d, _n, _m in self.stages:
            if s not in seen:
                seen.append(s)
        self.assertEqual(tuple(seen), A.STAGES)

    def test_only_nse_and_google_news_are_asked(self):
        hosts = self.net.hosts()
        self.assertTrue(hosts)
        self.assertLessEqual(hosts, ALLOWED_HOSTS, hosts)
        self.assertFalse([u for u in self.net.urls if "moneycontrol" in u])
        self.assertIn("timings_s", self.res["data"])
        for k in ("search", "prices", "technical", "smc", "odds", "fundamentals", "news", "big_money", "verdict",
                  "total"):
            self.assertIn(k, self.res["data"]["timings_s"])
        self.assertEqual(self.res["data"]["providers"][0], "fixture")


# ====================================================================== the other paths

class Paths(Offline):
    def test_ampersand_symbol_target_and_horizon(self):
        r = A.analyze("M&M.NS", target_pct=3, horizon="2w")
        self.assertTrue(r["ok"])
        self.assertEqual(r["symbol"], "M&M.NS")
        q = r["odds"]["query"]
        self.assertEqual((q["pct"], q["horizon"], q["default"]), (3, "2w", False))
        self.assertIn("within 2 weeks", q["text"])
        self.assertEqual(r["verdict"]["horizon"], "2w")
        self.assertEqual(r["verdict"]["pillars"]["technical"]["weight"], 0.50)
        self.assertTrue(r["fundamentals"]["available"])
        self.assertTrue(any("M%26M" in u for u in self.net.urls))              # & URL-encoded for NSE

    def test_ambiguous_and_not_found(self):
        r = A.analyze("tata motors")
        self.assertEqual(set(r), {"ok", "kind", "reason", "query", "message", "alternatives", "generated_at",
                                  "disclaimer"})
        self.assertEqual((r["ok"], r["kind"], r["reason"]), (False, "analysis", "ambiguous"))
        self.assertEqual([a["symbol"] for a in r["alternatives"]], ["TMCV.NS", "TMPV.NS"])
        self.assertEqual(self.net.urls, [])                                   # nothing fetched for a choice
        r = A.analyze("qqxqzz")
        self.assertEqual((r["ok"], r["reason"]), (False, "not_found"))
        self.assertIn("qqxqzz", r["message"])
        r = A.analyze("ZZZZNOPE.NS")                                          # not listed and no prices
        self.assertEqual((r["ok"], r["reason"]), (False, "not_found"))
        self.assertIn("not in NSE's equity list", r["message"])

    def test_listed_stock_without_prices_fails_soft(self):
        r = A.analyze("sula vineyards")                                       # no market fixture for SULA
        self.assertTrue(r["ok"])
        self.assertEqual(r["symbol"], "SULA.NS")
        for k in ("odds", "technical", "smc", "price"):
            self.assertFalse(r[k]["available"], k)
            self.assertTrue(r[k]["reason"])
        self.assertTrue(any("No price data" in w for w in r["warnings"]))
        self.assertFalse(r["verdict"]["pillars"]["technical"]["used"])
        self.assertTrue(r["news"]["available"] or r["fundamentals"]["available"])

    def test_network_down_keeps_the_price_side(self):
        net.fetch = StockNet(fail=("http",))
        r = A.analyze("reliance")
        self.assertTrue(r["ok"])
        self.assertTrue(r["odds"]["available"] and r["technical"]["available"] and r["smc"]["available"])
        for k in ("fundamentals", "news", "big_money"):
            self.assertFalse(r[k]["available"], k)
            self.assertIsNone(r[k].get("score"))
        v = r["verdict"]
        self.assertEqual([k for k, p in v["pillars"].items() if p["used"]], ["technical"])
        self.assertEqual(v["pillars"]["technical"]["weight_used"], 1.0)
        self.assertIn("so their weights are spread over the rest", v["text"])
        self.assertTrue(any(w.startswith("Fundamentals:") for w in r["warnings"]))
        # the same probabilities as with every pillar answering
        net.fetch = self.net
        full = A.analyze("reliance")
        self.assertEqual(r["odds"]["touch_up"], full["odds"]["touch_up"])
        self.assertEqual(r["odds"]["query"], full["odds"]["query"])

    def test_extreme_pillars_never_move_the_odds(self):
        hot = {"available": True, "score": 100, "label": "Very positive", "coverage": {"points": 100, "of": 100,
               "scored_stories": 9, "components": 4}, "stories": 9, "quarters": []}
        cold = dict(hot, score=0, label="Very negative")
        outs = []
        for blk in (hot, cold):
            with mock.patch("nsetrader.fundamentals.fundamentals", lambda *a, **k: dict(blk)), \
                    mock.patch("nsetrader.newsscore.news", lambda *a, **k: dict(blk)), \
                    mock.patch("nsetrader.bigmoney.big_money", lambda *a, **k: dict(blk)):
                outs.append(A.analyze("reliance"))
        self.assertEqual(outs[0]["odds"], outs[1]["odds"])
        self.assertNotEqual(outs[0]["verdict"]["overall"], outs[1]["verdict"]["overall"])

    def test_a_slow_pillar_times_out(self):
        def slow(*a, **k):
            time.sleep(3)
            return {"available": True, "score": 90}
        t = time.time()
        with mock.patch("nsetrader.fundamentals.fundamentals", slow):
            r = A.analyze("reliance", timeouts={"fundamentals": 1.0})
        self.assertLess(time.time() - t, 2.9)
        self.assertFalse(r["fundamentals"]["available"])
        self.assertIn("did not answer within 1 s", r["fundamentals"]["reason"])
        self.assertFalse(r["verdict"]["pillars"]["fundamentals"]["used"])
        self.assertTrue(r["news"]["available"])                               # the first pass is used

    def test_an_unlisted_symbol_does_not_hold_the_page(self):
        # a typed .NS symbol missing from NSE's list (most likely a typo) waits UNLISTED_PRICES_WAIT for prices,
        # not the full prices deadline, before the page says "not found"
        def slow(*a, **k):
            time.sleep(3)
            raise data.DataError("no bars")
        t = time.time()
        with mock.patch.object(A, "UNLISTED_PRICES_WAIT", 0.5), mock.patch("nsetrader.data.get_series", slow):
            r = A.analyze("ZZZZNOPE.NS")
        self.assertLess(time.time() - t, 2.5)
        self.assertEqual((r["ok"], r["reason"]), (False, "not_found"))
        self.assertIn("within 0 s", r["message"])

    def test_a_crashing_pillar_is_reported(self):
        def boom(*a, **k):
            raise RuntimeError("parser exploded")
        with mock.patch("nsetrader.newsscore.news", boom):
            r = A.analyze("reliance")
        self.assertTrue(r["ok"])
        self.assertFalse(r["news"]["available"])
        self.assertIn("parser exploded", r["news"]["reason"])
        self.assertTrue(r["big_money"]["available"])

    def test_now_is_pinned_and_restored(self):
        r = A.analyze("RELIANCE.NS", now="2026-11-20 11:02")
        self.assertEqual(r["price"]["session_date"], "2026-11-19")         # the forming 20 Nov bar is not there
        self.assertEqual(r["odds"]["as_of"], "2026-11-19")
        self.assertEqual(r["market"]["state"], "open")
        self.assertTrue(r["generated_at"].startswith("2026-11-20T11:02"))
        self.assertEqual(os.environ["NSETRADER_NOW"], NOW)

    def test_bad_input(self):
        for kw in ({"target_pct": 0}, {"target_pct": 60}, {"target_pct": "abc"}, {"horizon": "10y"},
                   {"horizon": "4m"}):
            with self.assertRaises(A.AnalyzeError):
                A.analyze("reliance", **kw)
        for q in ("", "   ", None, "x" * 61):
            with self.assertRaises(A.AnalyzeError):
                A.analyze(q)


# ====================================================================== technical and verdict units

class Technical(Offline):
    def test_scored_on_the_last_completed_bar(self):
        d = _daily("RELIANCE.NS")
        idx = data.index_series("NIFTY 50", "1d", 730)
        base = A.technical(d, index=idx)
        forming = copy.deepcopy(d)
        forming.t.append(d.t[-1] + 86400 * 2)
        for k, x in (("o", 1500.0), ("h", 1700.0), ("l", 1000.0), ("c", 1690.0), ("v", 10 ** 9)):
            getattr(forming, k).append(x)
        forming.last_bar_complete = False
        self.assertEqual(A.technical(forming, index=idx), base)

    def test_parts_with_and_without_inputs(self):
        d = _daily("RELIANCE.NS")
        t = A.technical(d)
        self.assertEqual(t["coverage"]["points"], 60)                       # no NIFTY 50 (15), no SMC (25)
        self.assertEqual(t["coverage"]["missing"], ["relative_strength", "smc"])
        self.assertIn("Not measured: relative strength, smc", t["note"])
        self.assertIsNone(t["parts"]["relative_strength"])
        for name, mx in A.TECH_PARTS:
            if t["parts"][name] is not None:
                self.assertTrue(0 <= t["parts"][name] <= mx)
        short = d.upto(25)
        self.assertFalse(A.technical(short)["available"])


class PriceBlock(Offline):
    def test_forming_bar_is_the_last_price(self):
        import datetime
        from nsetrader import market
        d = copy.deepcopy(_daily("RELIANCE.NS"))
        start = int(market.as_ist(datetime.datetime(2026, 11, 25, 9, 15)).timestamp())
        d.t.append(start)
        for k, x in (("o", 1352.0), ("h", 1362.0), ("l", 1349.0), ("c", 1360.2), ("v", 10 ** 6)):
            getattr(d, k).append(x)
        d.last_bar_complete = False
        now = market.as_ist(datetime.datetime(2026, 11, 25, 11, 40))
        p = A.price_block(d, now=now)
        self.assertEqual((p["last"], p["prev_close"], p["complete"]), (1360.2, 1351.0, False))
        self.assertEqual(p["change_pct"], round((1360.2 / 1351.0 - 1) * 100, 2))
        self.assertEqual(p["as_of"], "2026-11-25T11:40:00+05:30")             # delayed, not the bar's end
        self.assertEqual(p["session_date"], "2026-11-25")
        self.assertEqual(A.price_block(d, now=market.as_ist(datetime.datetime(2026, 11, 25, 16, 0)))["as_of"],
                         "2026-11-25T15:30:00+05:30")

    def test_text_for_a_choice(self):
        txt = A.format_text(A.analyze("tata motors"))
        self.assertIn("Choose one:", txt)
        self.assertIn("TMPV.NS", txt)
        self.assertTrue(txt.rstrip().endswith("not promises."))


def _blk(score, **cov):
    return {"available": True, "score": score, "label": A._label(score), "coverage": dict(cov)}


class IntradayGap(unittest.TestCase):
    """Added 2026-12-04: Moneycontrol's 15-minute bars for GAIL stopped at 12:45 on 4-Dec (20 NIFTY 50 stocks
    stopped early that day); the analysis warns about the latest session only, and never for an older one."""

    def test_warns_about_the_latest_session_only(self):
        from tests.test_data import make_intraday
        now = "2026-12-04 20:00"
        with mock.patch.dict(os.environ, {"NSETRADER_NOW": now}):
            gail = make_intraday("2026-12-04", until="12:45", interval="15m", symbol="GAIL.NS")
            w = A._intraday_gap_warnings(gail)
            self.assertEqual(len(w), 1)
            self.assertTrue(w[0].startswith("Moneycontrol's last 15-minute bar for Fri 4 Dec starts at 12:45 IST"))
            self.assertIn("the price and the odds use the daily bar", w[0])
            old = make_intraday("2026-12-03", until="12:45", interval="15m", symbol="GAIL.NS")
            full = make_intraday("2026-12-04", until="15:00", interval="15m", symbol="GAIL.NS")
            old.t += full.t
            old.o += full.o
            old.h += full.h
            old.l += full.l
            old.c += full.c
            old.v += full.v
            self.assertEqual(A._intraday_gap_warnings(old), [])           # 3-Dec stopped early, 4-Dec is whole
            self.assertEqual(A._intraday_gap_warnings(None), [])


class Verdict(unittest.TestCase):
    def test_weights_match_the_design(self):
        self.assertEqual(A.WEIGHTS["1w"], {"technical": 0.55, "news": 0.20, "big_money": 0.15, "fundamentals": 0.10})
        self.assertEqual(A.WEIGHTS["1m"], {"technical": 0.40, "news": 0.15, "big_money": 0.20, "fundamentals": 0.25})
        self.assertEqual(A.WEIGHTS["3m"], {"technical": 0.25, "news": 0.10, "big_money": 0.25, "fundamentals": 0.40})
        self.assertEqual(A.WEIGHTS["1d"], A.WEIGHTS["1w"])
        for w in A.WEIGHTS.values():
            self.assertAlmostEqual(sum(w.values()), 1.0)

    def full(self, t, n, b, f):
        return {"technical": _blk(t), "news": _blk(n, scored_stories=5), "big_money": _blk(b, components=3),
                "fundamentals": _blk(f, points=80)}

    def test_arithmetic_and_agreement(self):
        v = A.verdict(self.full(70, 60, 50, 40), "1w")
        overall = 0.55 * 70 + 0.20 * 60 + 0.15 * 50 + 0.10 * 40
        self.assertAlmostEqual(v["overall"], round(overall, 1))
        # bullish side: technical and news agree (0.75), big money neutral counts half (0.075), fundamentals not
        self.assertEqual(v["agreement"], round(abs(overall - 50) * 2 * (0.75 + 0.075)))
        self.assertEqual(v["label"], "Bullish")
        self.assertEqual(v["agreement_label"], "Low")
        self.assertEqual(v["text"].split(" · ")[0], "Overall: Bullish")
        self.assertEqual(v["footnote"], A.FOOTNOTE)
        self.assertIn("not a probability", v["agreement_help"])
        # the page shows the verdict before the odds (DESIGN 10.5): the footnote names the odds card, not "above"
        self.assertIn("How far could it go?", A.FOOTNOTE)
        self.assertNotIn("chances above", A.FOOTNOTE)

    def test_labels_and_lean(self):
        cases = ((60, "Bullish", None), (57, "Neutral", "leaning bullish"), (50, "Neutral", None),
                 (43, "Neutral", "leaning bearish"), (40, "Bearish", None))
        for s, label, lean in cases:
            v = A.verdict(self.full(s, s, s, s), "1w")
            self.assertEqual((v["label"], v["lean"]), (label, lean), s)
        self.assertEqual(A.verdict(self.full(90, 90, 90, 90), "1w")["agreement_label"], "High")
        self.assertEqual(A.verdict(self.full(50, 50, 50, 50), "1w")["agreement"], 0)

    def test_coverage_gates_and_renormalisation(self):
        blocks = {"technical": _blk(70), "news": _blk(80, scored_stories=1), "big_money": _blk(80, components=0),
                  "fundamentals": _blk(80, points=40)}
        v = A.verdict(blocks, "3m")
        self.assertEqual([k for k, p in v["pillars"].items() if p["used"]], ["technical"])
        self.assertEqual(v["overall"], 70.0)
        self.assertEqual(v["pillars"]["technical"]["weight_used"], 1.0)
        self.assertIn("only 1 recent story", v["pillars"]["news"]["why_not"])
        self.assertIn("40 of 100 points", v["pillars"]["fundamentals"]["why_not"])
        self.assertIn("News, big money and fundamentals had no usable data", v["text"])
        # agreement scales with the share of weight that had data (0.25 of the 3-month weights)
        self.assertEqual(v["agreement"], round(20 * 2 * 1.0 * 0.25))
        none = A.verdict({"technical": {"available": False, "reason": "x"}}, "1w")
        self.assertEqual((none["label"], none["overall"]), ("Not available", None))

    def test_conflict_is_named(self):
        v = A.verdict(self.full(80, 50, 50, 25), "1w")
        self.assertEqual(v["conflict"], "The chart is strong but the last results were weak.")
        self.assertIn(v["conflict"], v["text"])
        self.assertIsNone(A.verdict(self.full(60, 55, 50, 45), "1w")["conflict"])


# ====================================================================== CLI

class Cli(Offline):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_json(self):
        code, out, err = self.run_cli("analyze", "reliance", "--pct", "5", "--horizon", "1w", "--json")
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertEqual(tuple(doc), A.KEYS)
        self.assertEqual(doc["symbol"], "RELIANCE.NS")
        self.assertIn("Prices", err)                                          # progress on stderr

    def test_text_in_design_order(self):
        code, out, _err = self.run_cli("analyze", "m&m", "--quiet")
        self.assertEqual(code, 0)
        order = ["Mahindra & Mahindra Ltd. (M&M.NS)", "SUMMARY (rules)", "TIME FRAME (1 week)", "VERDICT (1 week)",
                 "HOW FAR COULD IT GO?",
                 "TECHNICAL + SMC", "FUNDAMENTALS", "NEWS", "BIG MONEY", "WHAT ANALYSTS SAY", "WARNINGS",
                 "Educational tool"]
        pos = [out.index(x) for x in order]
        self.assertEqual(pos, sorted(pos))
        self.assertRegex(out, r"About \d+% chance of touching \+5%")
        self.assertIn("a typical NIFTY 50 stock", out)
        self.assertIn("SMC levels are descriptive", out)
        self.assertNotRegex(out.lower(), r"\bwill (rise|hit|reach|go)\b")

    def test_ambiguous_exit_status(self):
        code, out, _err = self.run_cli("analyze", "tata", "motors", "--quiet")
        self.assertEqual(code, 3)
        self.assertIn("TMCV.NS", out)
        self.assertIn("TMPV.NS", out)
        self.assertIn("python3 -m nsetrader analyze TMCV.NS", out)
        code, _out, err = self.run_cli("analyze", "reliance", "--pct", "70", "--quiet")
        self.assertEqual(code, 1)
        self.assertIn("at most 50%", err)


# ====================================================================== the /trader-analyze skill

SKILL = os.path.join(ROOT, ".claude", "skills", "trader-analyze")


class Skill(Offline):
    def test_skill_file(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-analyze\ndescription: >-\n"))
        head = text.split("---", 2)[1]
        self.assertIn("argument-hint:", head)
        with open(os.path.join(ROOT, ".claude", "skills", "trader-exit", "SKILL.md"), encoding="utf-8") as fh:
            exit_md = fh.read()
        self.assertEqual(text[text.index("## Safety"):], exit_md[exit_md.index("## Safety"):])   # the pack's text
        low = " ".join(text.lower().split())
        for must in ("python3 -m nsetrader analyze", "--json", "about n%", "base rate", "method v",
                     "never** raise or lower", "coin flip", "smc levels are descriptive", "not a full analyst consensus",
                     "1 in 1,000", "m&m.ns", "bajaj-auto.ns", "tmpv", "tmcv", "ist", "₹1,418.55", "24-nov-2026",
                     "/trader-pick", "disclaimer"):
            self.assertIn(must, low, must)
        for never in ("new york", "nyse", "usd", "will rise", "guaranteed profit"):
            self.assertNotIn(never, low, never)
        self.assertNotRegex(low, r"\$\s?\d")                               # no dollar amounts

    def test_wrapper_runs_from_anywhere(self):
        import runpy
        import sys
        out = io.StringIO()
        argv = sys.argv
        sys.argv = ["analyze.py", "reliance", "--json", "--quiet"]
        try:
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ex:
                runpy.run_path(os.path.join(SKILL, "analyze.py"), run_name="__main__")
        finally:
            sys.argv = argv
        self.assertEqual(ex.exception.code, 0)
        doc = json.loads(out.getvalue())
        self.assertEqual(doc["symbol"], "RELIANCE.NS")
        # the skill's worked example quotes this sentence (fixture bars = the 23-Nov close)
        self.assertTrue(doc["odds"]["query"]["text"].startswith(
            "About 15% chance of touching +5% (₹1,418.55) within 1 week; about 7% of closing the week"))


@unittest.skipUnless(LIVE, "set NSETRADER_LIVE=1 for the live analysis")
class Live(unittest.TestCase):
    def test_reliance_live(self):
        t = time.time()
        r = A.analyze("reliance")
        self.assertTrue(r["ok"])
        self.assertTrue(r["odds"]["available"])
        self.assertTrue(r["technical"]["available"])
        self.assertLess(time.time() - t, 90)
        print("\nlive RELIANCE: %s, verdict %s, %.1f s" % (r["odds"]["query"]["text"], r["verdict"]["text"][:60],
                                                          time.time() - t))


# ====================================================================== levels and long term (DESIGN §10.11)

class LevelsAndLongTerm(Offline):
    """The "outlook" block: method V levels by time frame, how soon similar cases touched the analysts' median, the
    long-term record from the fundamentals block and the bars; beside the verdict, never a vote or a probability."""

    def setUp(self):
        super().setUp()
        self.res = A.analyze("reliance")
        self.o = self.res["outlook"]

    def test_block(self):
        o = self.o
        self.assertTrue(o["available"])
        self.assertIn("do not change a probability", o["note"])
        lev = o["levels"]
        self.assertEqual([x["horizon"] for x in lev["levels"]], ["1w", "1m", "3m"])
        # the same ATR as the odds block: one method, one volatility
        self.assertAlmostEqual(lev["atr_pct"], self.res["odds"]["atr_pct"], places=1)
        self.assertIsNone(lev["back_to_cost"])                    # the page knows no buying price
        lt = o["long_term"]
        from nsetrader import outlook
        self.assertIn(lt["label"], outlook.LONG_LABELS)
        texts = [r["text"] for r in lt["reasons"]]
        fund = self.res["fundamentals"]
        if fund.get("score") is not None:
            self.assertTrue(any(t.startswith("Fundamentals %d of 100" % fund["score"]) for t in texts), texts)
        an = [r for r in lt["reasons"] if r["text"].startswith("Analysts (not counted)")]
        self.assertEqual(len(an), 1 if self.res["analysts"].get("available") else 0)
        self.assertTrue(all(not r["counted"] for r in an))

    def test_target_reach(self):
        tg = (self.res["analysts"].get("targets") or {})
        r = self.o["target_reach"]
        if not tg.get("median"):
            self.assertIsNone(r)
            return
        self.assertAlmostEqual(r["pct"], tg["upside_pct"], places=1)
        self.assertIn("12 months", r["text"])
        self.assertIn("a typical NIFTY 50 stock", r["text"])

    def test_no_vote_no_forecast(self):
        blocks = {k: self.res[k] for k in ("technical", "news", "big_money", "fundamentals")}
        self.assertEqual(A.verdict(blocks, "1w")["label"], self.res["verdict"]["label"])
        blob = json.dumps(self.o, ensure_ascii=False)
        self.assertIsNone(re.search(r"\bwill\b", blob, re.I))
        lt = self.o["long_term"]
        for t in [lt["label"], lt["summary"]] + [r["text"] for r in lt["reasons"] + self.o["levels"]["reasons"]]:
            if t.startswith("Analysts (not counted)"):
                continue                                          # the analysts' own count, quoted
            self.assertIsNone(re.search(r"\b(buy|sell|hold)\b", t, re.I), t)
        self.assertIn("LEVELS AND LONG TERM", A.format_text(self.res))

    def test_without_prices(self):
        b = A.outlook_block(None, None, {}, {}, {}, {})
        self.assertFalse(b["available"])



if __name__ == "__main__":
    unittest.main()