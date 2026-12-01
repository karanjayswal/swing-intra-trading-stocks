"""nsetrader.newspicks: world + India news with sentiment, the macro digest, and news-based candidates.

Offline: ET captures of 01-Dec-2026 (tests/fixtures/news/, served by tests.test_newsfeed.ETNet) and a fake
Gemini (tests.test_gemini.FakeGemini, the documented generateContent shape). Clock pinned to 01-Dec-2026
16:30 IST. Live: NSETRADER_LIVE=1 python3 -m unittest tests.test_newspicks
"""

import json
import os
import shutil
import tempfile
import time
import unittest

from nsetrader import DISCLAIMER, env, gemini, net, newspicks
from tests.test_gemini import FAKE_KEY, FakeGemini
from tests.test_newsfeed import ETNet

_ENV = ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_MAX_CALLS_PER_HOUR", "NSETRADER_GEMINI", "NSETRADER_ENV_FILE",
        "NSETRADER_CACHE", "NSETRADER_NOW")


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in _ENV}
        for k in _ENV:
            os.environ.pop(k, None)
        self.cache = tempfile.mkdtemp(prefix="newspicks-")
        os.environ.update(NSETRADER_CACHE=self.cache, NSETRADER_NOW="2026-12-01 16:30",
                          NSETRADER_ENV_FILE=os.path.join(self.cache, "no.env"))
        env._reset()
        gemini._reset()
        self.real_fetch = net.fetch
        self.et = ETNet()

    def tearDown(self):
        net.fetch = self.real_fetch
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        env._reset()
        gemini._reset()
        shutil.rmtree(self.cache, ignore_errors=True)

    def lexicon(self):
        net.fetch = self.et

    def with_gemini(self, **kw):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        fake = FakeGemini(other=self.et, **kw)
        net.fetch = fake
        return fake


class Mapping(unittest.TestCase):
    def test_sector_indices(self):
        self.assertEqual(newspicks.sector_indices("Automobile and Auto Components"), ["NIFTY AUTO"])
        self.assertEqual(newspicks.sector_indices("Financial Services", "HDFCBANK", "HDFC Bank Ltd."),
                         ["NIFTY BANK", "NIFTY FINANCIAL SERVICES"])
        self.assertEqual(newspicks.sector_indices("Financial Services", "SBIN", "State Bank of India"),
                         ["NIFTY BANK", "NIFTY FINANCIAL SERVICES", "NIFTY PSU BANK"])
        self.assertEqual(newspicks.sector_indices("Financial Services", "BAJFINANCE", "Bajaj Finance Ltd."),
                         ["NIFTY FINANCIAL SERVICES"])
        self.assertEqual(newspicks.sector_indices("Oil Gas & Consumable Fuels"), ["NIFTY OIL & GAS", "NIFTY ENERGY"])
        self.assertEqual(newspicks.sector_indices("Consumer Services"), [])
        for idx in sum((list(v) for v in newspicks.SECTOR_MAP.values()), []):
            self.assertIn(idx, gemini.SECTOR_INDICES)


class MarketNews(Base):
    def test_lexicon_without_a_key(self):
        self.lexicon()
        r = newspicks.market_news()
        self.assertEqual((r["ok"], r["kind"], r["source"], r["engine"]), (True, "market_news", "The Economic Times",
                                                                         "lexicon"))
        self.assertEqual(r["engine_reason"], "no GEMINI_API_KEY set")
        self.assertIn("not a forecast", r["note"])
        self.assertIn("never changes a probability", r["note"])
        self.assertIn("lexicon", r["note"])
        self.assertEqual(r["disclaimer"], DISCLAIMER)
        for kind in ("world", "india"):
            blk = r[kind]
            self.assertTrue(blk["items"], kind)
            self.assertTrue(all(-1 <= i["sentiment"] <= 1 and i["engine"] == "lexicon" for i in blk["items"]))
            self.assertTrue(all(i["published"].endswith("+05:30") for i in blk["items"]))
            self.assertIn(blk["label"], ("bullish", "neutral", "bearish"))
        self.assertEqual((r["macro"]["engine"], r["macro"]["sector_tilts"]), ("lexicon", {}))
        self.assertIn("total", r["timings_s"])
        self.assertNotIn(FAKE_KEY, json.dumps(r))
        json.dumps(r)

    def test_gemini_reading_and_digest(self):
        fake = self.with_gemini()
        r = newspicks.market_news()
        self.assertEqual(r["engine"], "gemini")
        self.assertEqual(r["note"], newspicks.NOTE)
        self.assertEqual(r["macro"]["label"], "risk-on")
        self.assertEqual(set(r["macro"]["sector_tilts"]), {"NIFTY AUTO", "NIFTY IT"})
        self.assertEqual(len(fake.calls), 3)                           # world, India, digest
        self.assertTrue(all(len(c[2]["contents"][0]["parts"][0]["text"]) < 40000 for c in fake.calls))
        self.assertTrue(all(i["engine"] == "gemini" for i in r["world"]["items"]))
        self.assertFalse(r["gemini"]["paused_reason"])
        fake.calls.clear()
        newspicks.market_news()
        self.assertEqual(fake.calls, [])                               # cached for every later visitor
        self.assertNotIn(FAKE_KEY, json.dumps(r))

    def test_time_budget(self):
        self.with_gemini()
        r = newspicks.market_news(budget_s=0.0)
        self.assertEqual(r["engine"], "lexicon")
        self.assertIn("time budget", r["engine_reason"])
        self.assertTrue(r["world"]["items"])

    def test_gemini_failure_is_not_fatal(self):
        self.with_gemini(fail=net.NetError("HTTP 500", status=500, url="x"))
        r = newspicks.market_news()
        self.assertTrue(r["ok"])
        self.assertEqual(r["engine"], "lexicon")
        self.assertIn("HTTP 500", r["engine_reason"])


class Suggest(Base):
    def check_shape(self, r):
        self.assertEqual((r["ok"], r["kind"], r["source"]), (True, "news_picks", "The Economic Times"))
        self.assertEqual(r["symbols"], [c["symbol"] for c in r["candidates"]])
        self.assertEqual(r["disclaimer"], DISCLAIMER)
        self.assertIn("never changes a probability", r["note"])
        self.assertIn("picker.pick", r["next_step"])
        self.assertEqual(r["thresholds"], newspicks.THRESHOLDS)
        for c in r["candidates"]:
            self.assertTrue(c["symbol"].endswith(".NS"))
            self.assertTrue(c["basis"])
            self.assertTrue(c["reason"])
            if "company news" in c["basis"]:
                self.assertGreaterEqual(c["news_score"], newspicks.NEWS_SCORE_MIN)
                self.assertTrue(c["headlines"])
                self.assertTrue(any(h["sentiment"] >= newspicks.POS_MIN for h in c["headlines"]))
            if "sector tilt" in c["basis"]:
                self.assertGreaterEqual(c["sector_tilt"], newspicks.SECTOR_MIN)
        json.dumps(r)

    def test_with_gemini(self):
        fake = self.with_gemini()
        t = time.time()
        r = newspicks.suggest("nifty100", top=10)
        self.assertLess(time.time() - t, 10)
        self.check_shape(r)
        self.assertEqual(r["engine"], "gemini")
        self.assertEqual(r["note"], newspicks.NOTE)
        bases = {b for c in r["candidates"] for b in c["basis"]}
        self.assertIn("sector tilt", bases)                            # NIFTY AUTO +0.45 in the digest
        auto = [c for c in r["candidates"] if "sector tilt" in c["basis"]]
        self.assertTrue(all("NIFTY AUTO" in c["sector_indices"] for c in auto))
        self.assertLessEqual(len(auto), newspicks.SECTOR_PER_INDEX + len([c for c in auto if "company news" in c["basis"]]))
        self.assertIn("company news", bases)
        # per-company ET searches only for the shortlist, never for the whole universe
        searches = [u for u in self.et.urls if "news.google.com" in u]
        self.assertLessEqual(len(searches), r["counts"]["shortlist"])
        self.assertLessEqual(r["counts"]["shortlist"], 12)
        self.assertLessEqual(len(fake.calls), 8)

    def test_lexicon_and_custom_symbols(self):
        self.lexicon()
        r = newspicks.suggest(symbols=["BAJAJ-AUTO", "M&M.NS", "TCS.NS", "HDFCBANK.NS"])
        self.check_shape(r)
        self.assertEqual((r["engine"], r["universe"], r["universe_size"]), ("lexicon", "custom", 4))
        self.assertTrue(all(c["symbol"] in ("BAJAJ-AUTO.NS", "M&M.NS", "TCS.NS", "HDFCBANK.NS") for c in r["candidates"]))
        self.assertTrue(all("sector tilt" not in c["basis"] for c in r["candidates"]))   # no tilts from the lexicon

    def test_network_down(self):
        net.fetch = ETNet(fail=[("", net.NetError("down"))])
        r = newspicks.suggest("nifty50")
        self.assertTrue(r["ok"])
        self.assertEqual(r["candidates"], [])
        self.assertTrue(r["notes"])


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live(self):
        t = time.time()
        r = newspicks.market_news()
        self.assertTrue(r["world"]["items"] and r["india"]["items"])
        self.assertLess(time.time() - t, 25)
        s = newspicks.suggest("nifty100")
        self.assertTrue(s["ok"])


if __name__ == "__main__":
    unittest.main()
