"""US portfolios (docs/design/holdings.md §11): validation in dollars, their own store keys, the view on the bars in
tests/fixtures/us (SPY as the index and base rate), levels by time frame, the way back to the buying price, the
long-term record with the SEC and analyst captures, no advice and no "will", the market-neutral core, and the
/api/us-holdings routes on the mock server."""

import json
import os
import re
import shutil
import tempfile
import unittest

from nsetrader import holdingsstore as HS
from nsetrader import outlookcore as core
from nsetrader.us import holdings as U
from nsetrader.us.sources import Source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
US = os.path.join(ROOT, "tests", "fixtures", "us")
PF = {"holdings": [{"symbol": "AAPL", "qty": 5, "avg_price": 190.0, "buy_date": "2024-03-14"},
                   {"symbol": "MSFT", "qty": 3, "avg_price": 610.0, "buy_date": None},
                   {"symbol": "ABBV", "qty": 6, "avg_price": 168.4, "buy_date": None},
                   {"symbol": "ZZZZ", "qty": 1, "avg_price": 10.0, "buy_date": None}]}


class Clean(unittest.TestCase):
    def test_tickers_dollars_and_merging(self):
        rows, merged = U.clean([{"symbol": "aapl", "qty": "5", "avg_price": "$190.50"},
                                {"symbol": "brk-b", "qty": 2, "avg_price": 480},
                                {"symbol": "AAPL", "qty": 5, "avg_price": 210.5, "buy_date": "2024-03-14"}],
                               today=__import__("datetime").date(2026, 12, 4))
        self.assertEqual(merged, 1)
        self.assertEqual([r["symbol"] for r in rows], ["AAPL", "BRK.B"])
        self.assertEqual((rows[0]["qty"], rows[0]["avg_price"], rows[0]["buy_date"]), (10, 200.5, "2024-03-14"))
        self.assertEqual(set(rows[0]), {"symbol", "qty", "avg_price", "buy_date"})

    def test_refusals_name_the_field(self):
        for bad, field in (([{"symbol": "RELIANCE.NS", "qty": 1, "avg_price": 1}], "holdings[0].symbol"),
                           ([{"symbol": "TOO-LONG-1", "qty": 1, "avg_price": 1}], "holdings[0].symbol"),
                           ([{"symbol": "AAPL", "qty": 0, "avg_price": 1}], "holdings[0].qty"),
                           ([{"symbol": "AAPL", "qty": "abc", "avg_price": 1}], "holdings[0].qty"),
                           ([{"symbol": "AAPL", "qty": 1, "avg_price": 2_000_000}], "holdings[0].avg_price"),
                           ([], "holdings")):
            with self.assertRaises(U.HoldingsError) as cm:
                U.clean(bad)
            self.assertEqual(cm.exception.field, field)
        with self.assertRaises(U.HoldingsError) as cm:
            U.clean([{"symbol": "AAPL", "qty": 1, "avg_price": "₹500"}])
        self.assertIn("dollars", str(cm.exception))

    def test_fractional_shares(self):
        """US platforms sell fractions (the owner's choice, 2026-12-04): to 8 decimals; lots add up without noise."""
        rows, merged = U.clean([{"symbol": "VOO", "qty": "0.14701415", "avg_price": 678.17},
                                {"symbol": "VOO", "qty": 0.1, "avg_price": 600},
                                {"symbol": "KO", "qty": 0.123456789, "avg_price": 94},
                                {"symbol": "MSFT", "qty": 2.0, "avg_price": 470}])
        self.assertEqual(merged, 1)
        self.assertEqual([r["qty"] for r in rows], [0.24701415, 0.12345679, 2])
        self.assertIsInstance(rows[2]["qty"], int)


class Store(unittest.TestCase):
    """The NSE store's backends under US keys: a US portfolio never shows in the NSE list, and back."""

    def test_separate_folders(self):
        base = tempfile.mkdtemp(prefix="us-holdings-")
        try:
            nse, us = HS.FileStore(os.path.join(base, "nse")), HS.FileStore(os.path.join(base, "us"))
            pu, key = us.create(U.clean([{"symbol": "AAPL", "qty": 1, "avg_price": 200}])[0])
            self.assertEqual(nse.list(), [])
            self.assertEqual([r["id"] for r in us.list()], [pu["id"]])
            self.assertTrue(us.verify(pu["id"], key))
            with open(os.path.join(base, "us", pu["id"] + ".json"), encoding="utf-8") as fh:
                stored = json.load(fh)
            self.assertNotIn(key, json.dumps(stored))
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_env_choice(self):
        saved = {k: os.environ.get(k) for k in ("KV_REST_API_URL", "KV_REST_API_TOKEN", "VERCEL",
                                                "NSETRADER_US_HOLDINGS_DIR", "UPSTASH_REDIS_REST_URL",
                                                "UPSTASH_REDIS_REST_TOKEN", "NSETRADER_ENV_FILE")}
        from nsetrader import env
        try:
            for k in saved:
                os.environ.pop(k, None)
            os.environ["NSETRADER_ENV_FILE"] = os.path.join(tempfile.gettempdir(), "no-such-env-file-us-holdings")
            env._reset()
            os.environ.update(KV_REST_API_URL="https://example.upstash.io", KV_REST_API_TOKEN="t0ken")
            U.reset_store()
            st = U.get_store()
            self.assertEqual((st.backend, st.prefix), ("upstash", "nsh:us:"))
            self.assertNotIn("t0ken", repr(st))
            os.environ.pop("KV_REST_API_URL")
            os.environ["VERCEL"] = "1"
            U.reset_store()
            self.assertEqual(U.get_store().backend, "none")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            env._reset()
            U.reset_store()


class View(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = Source(offline=US)
        cls.v = U.view(PF, source=cls.src, now="2026-12-01 10:00")
        cls.rows = {r["symbol"]: r for r in cls.v["rows"]}

    def test_shape_and_totals(self):
        v = self.v
        self.assertEqual((v["kind"], v["currency"], v["market_code"]), ("us-holdings-view", "USD", "us"))
        s = v["summary"]
        priced = [r for r in v["rows"] if r["value"] is not None]
        self.assertEqual((s["count"], s["priced"]), (4, 3))
        self.assertAlmostEqual(s["value"], sum(r["value"] for r in priced), places=1)
        self.assertAlmostEqual(sum(r["weight_pct"] for r in priced), 100.0, delta=0.2)
        self.assertIn("ZZZZ", self.rows["ZZZZ"]["error"] + " ".join(v["notes"]))
        self.assertTrue(any("Liberalised Remittance Scheme" in n for n in v["notes"]))
        self.assertIn("not investment advice", v["disclaimer"])

    def test_row(self):
        r = self.rows["AAPL"]
        self.assertEqual((r["name"], r["currency"], r["analyze_url"]), ("Apple Inc.", "USD", "#analyze/us/AAPL"))
        self.assertIn(r["view"]["label"], ("Bullish", "Neutral", "Bearish"))
        o = r["view"]["odds"]
        self.assertIn("the S&P 500 itself (SPY)", o["text"])
        self.assertIn("$", o["text"])
        self.assertIn("against the S&P 500's", r["year"]["brief"])
        self.assertTrue(any("24 months" in f["text"] for f in r["view"]["flags"]))   # held since March 2024

    def test_levels_and_back_to_cost(self):
        o = self.rows["MSFT"]["outlook"]
        self.assertEqual([x["horizon"] for x in o["levels"]], ["1w", "1m", "3m"])
        ups = [x["up_50_pct"] for x in o["levels"]]
        self.assertEqual(ups, sorted(ups))
        self.assertIn("Half of the simulated paths touched", o["text"])
        self.assertIn("not been back-tested on US history", o["note"])
        b = o["back_to_cost"]
        self.assertEqual(b["price"], 610.0)
        self.assertIn("Back to your buying price $610.00", b["text"])
        self.assertIn("the S&P 500 itself (SPY)", b["text"])
        self.assertIsNone(self.rows["AAPL"]["outlook"]["back_to_cost"])

    def test_never_advice_or_will(self):
        blob = json.dumps(self.v, ensure_ascii=False)
        self.assertIsNone(re.search(r"\bwill\b", blob, re.I))
        for r in self.v["rows"]:
            vw = r["view"] or {}
            o = r["outlook"] or {}
            for s in [vw.get("brief") or "", o.get("text") or ""] + [f["text"] for f in vw.get("flags", [])]:
                self.assertIsNone(re.search(r"\b(buy|sell|hold)\b", s, re.I), s)


class Targets(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.get("NSETRADER_GEMINI")
        os.environ["NSETRADER_GEMINI"] = "0"

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("NSETRADER_GEMINI", None)
        else:
            os.environ["NSETRADER_GEMINI"] = self.saved

    def test_sites_and_sec(self):
        from nsetrader.us import analysts
        seen = []
        real = analysts.analysts

        def spy(*a, **k):
            seen.append(k)
            return real(*a, **k)
        analysts.analysts = spy
        try:
            doc = U.targets({"holdings": PF["holdings"][:1]}, source=Source(offline=US), now="2026-12-01 10:00")
        finally:
            analysts.analysts = real
        self.assertIs(seen[0]["headlines"], False)
        self.assertIs(seen[0]["use_gemini"], False)
        t = doc["targets"]["AAPL"]
        self.assertIn("Brokers' targets: median $", t["text"])
        self.assertTrue(t["reach"]["text"])
        if t["reach"].get("p"):
            self.assertEqual(t["reach"]["price"], t["median"])              # the median itself, not $99.97 for $100
        lt = doc["long_term"]["AAPL"]
        texts = [r["text"] for r in lt["reasons"]]
        self.assertTrue(any(x.startswith("Fundamentals ") and "SEC checks measured" in x for x in texts), texts)
        self.assertTrue(any("the S&P 500's" in x for x in texts), texts)
        self.assertTrue(all(not r["counted"] for r in lt["reasons"] if r["text"].startswith("Analysts")))
        self.assertIn(lt["label"], core.LONG_LABELS)

    def test_without_the_sites(self):
        doc = U.targets(PF, source=Source(offline=US), now="2026-12-01 10:00", read_sites=False)
        self.assertEqual(doc["targets"], {})
        self.assertEqual(set(doc["long_term"]), {"AAPL", "MSFT", "ABBV", "ZZZZ"})
        self.assertEqual(doc["long_term"]["ZZZZ"]["label"], "Not enough data")


class ETFs(unittest.TestCase):
    """ETFs (VOO, QQQ) come from Nasdaq's ETF screener: SEC's list names companies, not fund series."""

    def test_search_finds_etfs(self):
        from nsetrader.us import search
        search._CACHE.clear()
        try:
            src = Source(offline=US)
            top = search.search("Vanguard S&P 500 ETF", source=src)[0]
            self.assertEqual((top["ticker"], top["sector"], top["etf"]), ("VOO", "ETF", True))
            self.assertEqual(search.search("QQQ", source=src)[0]["ticker"], "QQQ")
            self.assertTrue(next(r for r in search.rows(src) if r["ticker"] == "SPY")["etf"])
        finally:
            search._CACHE.clear()

    def test_an_etf_holding(self):
        from nsetrader.us import search
        search._CACHE.clear()
        pf = {"holdings": [{"symbol": "SPY", "qty": 0.5, "avg_price": 600.0, "buy_date": None}]}
        try:
            v = U.view(pf, source=Source(offline=US), now="2026-12-01 10:00")
            doc = U.targets(pf, source=Source(offline=US), now="2026-12-01 10:00", read_sites=False)
            os.environ["NSETRADER_GEMINI"] = "0"
            from nsetrader.us import analysts
            real = analysts.analysts
            analysts.analysts = lambda *a, **k: {"targets": {}, "indicator": {}, "sources": []}
            try:
                live = U.targets(pf, source=Source(offline=US), now="2026-12-01 10:00")
            finally:
                analysts.analysts = real
                os.environ.pop("NSETRADER_GEMINI", None)
        finally:
            search._CACHE.clear()
        r = v["rows"][0]
        self.assertTrue(r["etf"])
        self.assertAlmostEqual(r["value"], 0.5 * r["price"]["last"], places=1)
        self.assertTrue(r["outlook"]["available"])
        self.assertIn(doc["long_term"]["SPY"]["label"], core.LONG_LABELS)
        texts = [x["text"] for x in live["long_term"]["SPY"]["reasons"]]
        self.assertIn("No fundamental score (an ETF: a fund files no company results to score).", texts)


class Core(unittest.TestCase):
    def test_core_is_market_neutral(self):
        with open(os.path.join(ROOT, "nsetrader", "outlookcore.py"), encoding="utf-8") as fh:
            src = fh.read()
        imports = re.findall(r"^\s*(?:from|import)\s+([\w.]+)", src, re.M)
        self.assertEqual(sorted(set(i for i in imports if i.startswith("nsetrader"))), ["nsetrader"])
        self.assertIn("from nsetrader import indicators as ind", src)
        self.assertEqual(core.about(0.164), "about 16%")
        self.assertEqual(core.about(0.01), "under 3%")


class Routes(unittest.TestCase):
    """/api/us-holdings on the mock server: the US portfolio seeded from app/mock/us_holdings_sample.json."""

    @classmethod
    def setUpClass(cls):
        from tests.test_holdings_server import _Server
        cls.S = type("S", (_Server, unittest.TestCase), {"runTest": lambda self: None})
        cls.S.setUpClass()
        cls.s = cls.S()

    @classmethod
    def tearDownClass(cls):
        cls.S.tearDownClass()

    def call(self, *a, **k):
        return self.s.call(*a, **k)

    def test_list_view_targets(self):
        st, doc = self.call("GET", "/api/us-holdings")
        self.assertEqual((st, doc["currency"], doc["market"]), (200, "USD", "us"))
        ids = [p["id"] for p in doc["portfolios"]]
        self.assertIn("usdemo7kfq", ids)
        st, nse = self.call("GET", "/api/holdings")
        self.assertNotIn("usdemo7kfq", [p["id"] for p in nse["portfolios"]])
        st, doc = self.call("GET", "/api/us-holdings/usdemo7kfq")
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc["portfolio"]["currency"], "USD")
        self.assertEqual(doc["view"]["kind"], "us-holdings-view")
        st, doc = self.call("GET", "/api/us-holdings/usdemo7kfq/targets")
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc["targets"], {})
        self.assertTrue(doc["long_term"])

    def test_create_update_delete(self):
        st, doc = self.call("POST", "/api/us-holdings", {"holdings": [{"symbol": "aapl", "qty": 2, "avg_price": 200}]})
        self.assertEqual(st, 201, doc)
        pid, key = doc["portfolio"]["id"], doc["edit_key"]
        self.assertEqual(doc["edit_path"], "#holdings/us/%s/edit/%s" % (pid, key))
        self.assertEqual(self.call("GET", "/api/holdings/" + pid)[0], 404)              # not an NSE portfolio
        st, doc = self.call("PUT", "/api/us-holdings/" + pid, {"holdings": [{"symbol": "MSFT", "qty": 1, "avg_price": 400}],
                                                               "version": 1}, headers={"X-Edit-Key": key})
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc["portfolio"]["holdings"][0]["symbol"], "MSFT")
        st, doc = self.call("PUT", "/api/us-holdings/" + pid, {"holdings": [{"symbol": "RELIANCE.NS", "qty": 1,
                                                                             "avg_price": 4}]}, headers={"X-Edit-Key": key})
        self.assertEqual((st, doc["field"]), (400, "holdings[0].symbol"))
        self.assertEqual(self.call("DELETE", "/api/us-holdings/" + pid, headers={"X-Edit-Key": "x" * 30})[0], 403)
        self.assertEqual(self.call("DELETE", "/api/us-holdings/" + pid, headers={"X-Edit-Key": key})[0], 200)

    def test_no_import(self):
        self.assertEqual(self.call("POST", "/api/us-holdings/import", {"text": "AAPL\t1\t2"})[0], 404)


if __name__ == "__main__":
    unittest.main()
