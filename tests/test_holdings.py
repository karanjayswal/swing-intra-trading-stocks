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


class YearAndTargets(unittest.TestCase):
    """The 1-year view (descriptive: 200-day trend, return against NIFTY 50, biggest fall, volatility; no chance)
    and the brokers' targets (structured sites only: no headlines, no Gemini)."""

    @classmethod
    def setUpClass(cls):
        cls.saved = os.environ.get("NSETRADER_FIXTURES")
        os.environ["NSETRADER_FIXTURES"] = MARKET
        cls.v = H.view({"holdings": PF["holdings"][:2]}, providers=["fixture"], now="2026-11-23 11:00")

    @classmethod
    def tearDownClass(cls):
        if cls.saved is None:
            os.environ.pop("NSETRADER_FIXTURES", None)
        else:
            os.environ["NSETRADER_FIXTURES"] = cls.saved

    def test_year_block(self):
        y = self.v["rows"][0]["year"]
        self.assertTrue(y["available"])
        self.assertEqual(y["horizon"], "1 year")
        self.assertIn(y["label"], ("Long-term uptrend", "Long-term downtrend", "Mixed"))
        self.assertTrue(y["full_year"])
        self.assertIn("200-day average", y["brief"])
        self.assertIn("against NIFTY 50", y["brief"])
        self.assertIn("Biggest fall", y["brief"])
        self.assertLessEqual(y["max_drawdown_pct"], 0)
        self.assertGreater(y["volatility_pct"], 0)
        self.assertAlmostEqual(y["vs_index_pts"], y["return_pct"] - y["index_return_pct"], places=1)
        self.assertIn("not a forecast", y["note"])
        self.assertIsNone(y["targets"])
        self.assertIsNone(re.search(r"\bwill\b|\d+% chance", json.dumps(y)))

    def test_short_history(self):
        from nsetrader import data
        d = data.get_series("RELIANCE.NS", "1d", 730, providers=["fixture"])
        y = H.year_view(d.tail(120), None, {"from_52w_high_pct": -5.0})
        self.assertEqual(y["label"], "Not enough history")
        self.assertFalse(y["full_year"])
        self.assertIn("since ", y["brief"])
        self.assertFalse(H.year_view(d.tail(30), None, {})["available"])

    def test_targets_read_the_sites_only(self):
        from nsetrader import analysts
        seen = []

        def fake(sym, **kw):
            seen.append((sym, kw))
            return {"targets": {"n": 3, "median": 1500.0, "low": 1400.0, "high": 1700.0, "upside_pct": 11.0},
                    "indicator": {"text": "20 analysts counted by StockAnalysis: 18 in favour, 2 neutral, 0 against.",
                                  "label": "Mostly in favour"},
                    "sources": [{"name": "StockAnalysis (S&P Global)", "ok": True}, {"name": "Trendlyne", "ok": False}]}

        real = analysts.analysts
        analysts.analysts = fake
        try:
            doc = H.targets({"holdings": PF["holdings"][:1]}, providers=["fixture"])
        finally:
            analysts.analysts = real
        self.assertEqual(seen[0][0], "RELIANCE.NS")
        self.assertIs(seen[0][1]["headlines"], False)
        self.assertIs(seen[0][1]["use_gemini"], False)
        t = doc["targets"]["RELIANCE.NS"]
        self.assertIn("median ₹1,500.00", t["text"])
        self.assertEqual(t["sources"], ["StockAnalysis (S&P Global)"])
        self.assertIn("not a forecast", doc["note"])

    def test_structured_read_never_calls_gemini(self):
        from nsetrader import analystcore, gemini

        def boom(*a, **k):
            raise AssertionError("Gemini was called")

        real = gemini.generate_json_meta
        gemini.generate_json_meta = boom
        try:
            rd = analystcore.read("Reliance", "RELIANCE.NS", "NSE", "INR", [{"firm": "X", "rating": "Buy"}], [], [],
                                  use_gemini=False)
        finally:
            gemini.generate_json_meta = real
        self.assertEqual(rd["engine"], "rules")


class Hardening(unittest.TestCase):
    """Regressions from the first real portfolio (2026-12-03): Vedanta's demerged companies (VAML, VEDPOWER, VISL,
    VOGL) have no 200-day average yet, and VEDL's provider history is not adjusted for the 29-Apr-2026 demerger."""

    @classmethod
    def setUpClass(cls):
        cls.saved = os.environ.get("NSETRADER_FIXTURES")
        os.environ["NSETRADER_FIXTURES"] = MARKET
        from nsetrader import data
        cls.daily = data.get_series("RELIANCE.NS", "1d", 730, providers=["fixture"])

    @classmethod
    def tearDownClass(cls):
        if cls.saved is None:
            os.environ.pop("NSETRADER_FIXTURES", None)
        else:
            os.environ["NSETRADER_FIXTURES"] = cls.saved

    def test_brief_without_a_200_day_average(self):
        price = {"last": 100.0, "from_52w_high_pct": -10.0, "position_52w": 0.5, "range_since": "2026-06-15"}
        for e50, word in ((90.0, "above its 50-day average"), (110.0, "below its 50-day average")):
            tech = {"available": True, "trend": "up", "indicators": {"ema50": e50, "ema200": None, "rsi14": 55},
                    "levels": {}}
            b = H._brief(price, tech)
            self.assertIn(word, b)
            self.assertIn("too little history for a 200-day average", b)
            self.assertIn("below its high since 15 Jun 2026", b)
        tech = {"available": True, "trend": "up", "indicators": {"ema50": None, "ema200": None}, "levels": {}}
        self.assertTrue(H._brief(price, tech).startswith("Uptrend"))

    def _unadjusted(self, k=300, factor=2.6):
        """The fixture with every bar before k at 2.6x its price: a demerger the provider did not adjust."""
        s = self.daily.slice(0, None)
        for arr in (s.o, s.h, s.l, s.c):
            for i in range(k):
                arr[i] = arr[i] * factor
        return s, k

    def test_history_is_cut_at_an_unadjusted_corporate_action(self):
        s, k = self._unadjusted()
        cut, note = H.after_corporate_gap(s)
        self.assertEqual(len(cut), len(s) - k - 1)
        self.assertEqual(cut.date(0), s.date(k + 1))
        self.assertIn("not adjusted for a corporate action", note)
        self.assertRegex(note, r"\(-6[12]% in one session")
        same, none = H.after_corporate_gap(self.daily)
        self.assertIs(same, self.daily)
        self.assertIsNone(none)

    def test_the_view_says_so(self):
        s, k = self._unadjusted()
        row = H._one({"symbol": "RELIANCE.NS", "qty": 10, "avg_price": 1000.0}, s, None, s.date(len(s) - 1))
        self.assertIn("corporate action", row["view"]["data_note"])
        self.assertLess(row["price"]["high_52w"], 2000)          # not the old, unadjusted prices
        self.assertEqual(row["price"]["range_since"], s.date(k + 1).isoformat())
        self.assertIn("History cut at a corporate action", [f["text"] for f in H._flags(row, row["price"], None)])

    def test_one_failing_holding_never_fails_the_page(self):
        real = H._brief
        calls = []

        def boom(price, tech):
            calls.append(1)
            if len(calls) == 1:
                raise IndexError("list index out of range")
            return real(price, tech)

        H._brief = boom
        try:
            v = H.view({"holdings": PF["holdings"][:2]}, providers=["fixture"], now="2026-11-23 11:00")
        finally:
            H._brief = real
        bad, good = v["rows"]
        self.assertIsNotNone(bad["value"])                       # quantity, price and P&L survive
        self.assertEqual(bad["view"]["label"], "Not available")
        self.assertIn("IndexError", bad["view"]["reason"])
        self.assertNotEqual(good["view"]["label"], "Not available")
        self.assertEqual(v["summary"]["priced"], 2)


if __name__ == "__main__":
    unittest.main()
