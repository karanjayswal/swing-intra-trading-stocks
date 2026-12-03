"""The holdings view (docs/design/holdings.md §5) on the bars in tests/fixtures/market: totals, weights,
flags, the odds wording (about N%, with the base rate), the SMC evidence note, and no forecasts ("will")."""

import json
import os
import re
import unittest

from nsetrader import holdings as H
from nsetrader import smc

MARKET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "market")
PF = {"holdings": [
    {"symbol": "RELIANCE.NS", "qty": 40, "avg_price": 1287.5, "buy_date": "2024-06-12"},
    {"symbol": "M&M.NS", "qty": 12, "avg_price": 2990.0, "buy_date": None},
    {"symbol": "HDFCBANK.NS", "qty": 100, "avg_price": 1700.0, "buy_date": "2025-10-01"},
    {"symbol": "NOPE.NS", "qty": 1, "avg_price": 10.0, "buy_date": None}]}


class View(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = os.environ.get("NSETRADER_FIXTURES")
        os.environ["NSETRADER_FIXTURES"] = MARKET
        cls.v = H.view(PF, providers=["fixture"], now="2026-11-23 11:00")
        cls.rows = {r["symbol"]: r for r in cls.v["rows"]}

    @classmethod
    def tearDownClass(cls):
        if cls.saved is None:
            os.environ.pop("NSETRADER_FIXTURES", None)
        else:
            os.environ["NSETRADER_FIXTURES"] = cls.saved

    def test_shape(self):
        v = self.v
        self.assertTrue(v["ok"])
        self.assertEqual(v["kind"], "holdings-view")
        self.assertEqual([r["symbol"] for r in v["rows"]], [h["symbol"] for h in PF["holdings"]])
        self.assertIn("not investment advice", v["disclaimer"])
        self.assertIn("not a recommendation", v["note"])

    def test_totals_cover_the_priced_rows(self):
        s = self.v["summary"]
        priced = [r for r in self.v["rows"] if r["value"] is not None]
        self.assertEqual(s["count"], 4)
        self.assertEqual(s["priced"], 3)
        self.assertAlmostEqual(s["value"], sum(r["value"] for r in priced), places=1)
        self.assertAlmostEqual(s["invested"], sum(r["invested"] for r in priced), places=1)
        self.assertAlmostEqual(s["pnl"], s["value"] - s["invested"], places=1)
        self.assertAlmostEqual(sum(r["weight_pct"] for r in priced), 100.0, delta=0.2)
        self.assertAlmostEqual(sum(x["weight_pct"] for x in s["sectors"]), 100.0, delta=0.2)
        self.assertTrue(any("NOPE.NS" in n for n in self.v["notes"]))

    def test_row_numbers(self):
        r = self.rows["RELIANCE.NS"]
        last = r["price"]["last"]
        self.assertAlmostEqual(r["value"], 40 * last, places=1)
        self.assertAlmostEqual(r["pnl"], 40 * (last - 1287.5), places=1)
        self.assertAlmostEqual(r["pnl_pct"], (last / 1287.5 - 1) * 100, places=1)
        self.assertEqual(r["analyze_url"], "#analyze/RELIANCE.NS")
        self.assertGreater(r["held_days"], 365)
        self.assertIsNone(self.rows["M&M.NS"]["held_days"])

    def test_missing_prices_keep_the_row(self):
        r = self.rows["NOPE.NS"]
        self.assertIsNone(r["value"])
        self.assertIsNone(r["view"])
        self.assertTrue(r["error"].startswith("No prices"))
        self.assertEqual(r["invested"], 10.0)

    def test_view_block(self):
        vw = self.rows["RELIANCE.NS"]["view"]
        self.assertIn(vw["label"], ("Bullish", "Leaning bullish", "Neutral", "Leaning bearish", "Bearish"))
        self.assertTrue(vw["brief"])
        o = vw["odds"]
        self.assertTrue(o["available"])
        self.assertEqual(o["horizon"], "1 month")
        for k in ("up_5", "up_10", "down_5", "down_10"):
            self.assertTrue(0 <= o[k] <= 1, k)
        self.assertGreater(o["up_5"], o["up_10"])
        self.assertRegex(o["text"], r"about \d+% chance of touching \+10%")
        self.assertIn("a typical NIFTY 50 stock", o["text"])
        self.assertIn(smc.EVIDENCE_NOTE, vw["smc"]["summary"])

    def test_flags(self):
        hdfc = [f["text"] for f in self.rows["HDFCBANK.NS"]["view"]["flags"]]
        self.assertTrue(any(t.startswith("Down ") for t in hdfc), hdfc)            # 1:1 bonus since that price
        self.assertTrue(any("of the portfolio" in t for t in hdfc), hdfc)
        rel = [f["text"] for f in self.rows["RELIANCE.NS"]["view"]["flags"]]
        self.assertIn("Held over a year (long-term for capital gains)", rel)
        for r in self.v["rows"]:
            for f in (r["view"] or {}).get("flags", []):
                self.assertIn(f["tone"], ("warn", "info", "good"))

    def test_live_during_the_session(self):
        self.assertTrue(self.v["live"])
        self.assertEqual(self.v["refresh_s"], H.REFRESH_OPEN_S)
        closed = H.view({"holdings": PF["holdings"][:1]}, providers=["fixture"], now="2026-11-22 11:00")
        self.assertFalse(closed["live"])
        self.assertIsNone(closed["refresh_s"])
        self.assertTrue(any("weekend" in n for n in closed["notes"]))

    def test_never_a_forecast_or_advice(self):
        text = json.dumps(self.v, ensure_ascii=False)
        self.assertIsNone(re.search(r"\bwill\b", text, re.I))
        for r in self.v["rows"]:
            vw = r["view"] or {}
            for s in [vw.get("brief") or ""] + [f["text"] for f in vw.get("flags", [])]:
                self.assertIsNone(re.search(r"\b(buy|sell|hold)\b", s, re.I), s)

    def test_empty_portfolio(self):
        v = H.view({"holdings": []}, providers=["fixture"], now="2026-11-23 11:00")
        self.assertEqual(v["summary"]["count"], 0)
        self.assertEqual(v["rows"], [])


if __name__ == "__main__":
    unittest.main()
