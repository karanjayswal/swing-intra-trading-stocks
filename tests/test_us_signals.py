"""nsetrader.us signals: SEC fundamentals (companyfacts), 13F copycat, Nasdaq headlines. Offline fixtures."""

import os
import unittest
from unittest import mock

from nsetrader import PROJECT_ROOT
from nsetrader.us import copycat, fundamentals, news, pick, sources
from nsetrader.us.sources import Source

FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "us")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"
SRC = Source(offline=FIX)
BRK_LATEST = os.path.join(FIX, "sec", "000119312526463399", "60471.xml")


class TestFundamentals(unittest.TestCase):
    def test_apple_metrics(self):
        f = fundamentals.for_cik("320193", SRC, price=354.0)
        m = f["metrics"]
        self.assertEqual(m["period_end"], "2026-09-26")
        self.assertTrue(m["derived_quarter"])          # fiscal Q4 = the 10-K year minus three 10-Qs
        self.assertEqual(m["revenue_growth_yoy"], 11.7)
        self.assertEqual(m["eps_ttm"], 8.98)
        self.assertEqual(m["debt_to_equity"], 0.79)
        self.assertEqual((f["score"], f["coverage"]), (80, 1.0))
        self.assertEqual(f["pe"], 39.4)
        self.assertIn("score 80/100 on 6 of 6 checks", f["text"])

    def test_missing_stays_missing(self):
        m = {"revenue_growth_yoy": 25.0, "eps_growth_yoy": None, "net_margin_ttm": 30.0,
             "operating_margin_ttm": None, "debt_to_equity": 5.0, "eps_ttm": 3.0, "financial": True}
        s = fundamentals.score(m)
        self.assertEqual(len([c for c in s["checks"] if c["score"] is None]), 3)   # EPS growth, op margin, D/E (bank)
        self.assertEqual(s["score"], 100)
        self.assertLess(s["coverage"], 0.6)
        self.assertIsNone(fundamentals.score(dict(m, eps_ttm=15000.0), price=500.0)["pe"])   # class A EPS

    def test_offline_missing_company(self):
        with self.assertRaises(fundamentals.FundamentalsError):
            fundamentals.for_cik("1", SRC)


class TestCopycat(unittest.TestCase):
    def test_parse_and_aggregate(self):
        with open(BRK_LATEST, "rb") as fh:
            rows = copycat.parse_info_table(fh.read())
        self.assertGreater(len(rows), 8)                  # holdings split across managers
        pos = copycat.aggregate(rows)
        self.assertEqual(len({p["cusip"] for p in pos}), len(pos))
        self.assertEqual(pos[0]["cusip"], "037833100")    # Apple is the largest
        self.assertAlmostEqual(sum(p["pct_of_13f"] for p in pos), 100.0, delta=0.1)

    def test_diff_statuses(self):
        cur = [{"cusip": "A", "shares": 10}, {"cusip": "B", "shares": 5}, {"cusip": "C", "shares": 7}]
        old = [{"cusip": "A", "shares": 8}, {"cusip": "B", "shares": 10}, {"cusip": "D", "shares": 3}]
        got = {d["cusip"]: (d["status"], d["change_pct"]) for d in copycat.diff(cur, old)}
        self.assertEqual(got, {"A": ("ADDED", 25.0), "B": ("TRIMMED", -50.0), "C": ("NEW", None),
                               "D": ("SOLD OUT", -100.0)})

    def test_pick_filings_and_info_table(self):
        import json
        with open(os.path.join(FIX, "sec", "submissions-CIK0001067983.json")) as fh:
            latest, prior = copycat.pick_filings(json.load(fh))
        self.assertEqual((latest["period"], prior["period"]), ("2026-09-30", "2026-06-30"))
        with open(os.path.join(FIX, "sec", "000119312526463399", "index.json")) as fh:
            self.assertEqual(copycat.info_table_name(json.load(fh)), "60471.xml")

    def test_name_index(self):
        ix = copycat.NameIndex(pick.load_universe())
        self.assertEqual(ix.match("APPLE INC"), "AAPL")
        self.assertEqual(ix.match("BANK OF AMER CORP"), "BAC")
        self.assertEqual(ix.match("CAPITAL ONE FINL CORP"), "COF")
        self.assertIsNone(ix.match("BENDING SPOONS SPA"))
        self.assertIsNone(ix.match("ALPHABET INC"))       # two classes: the CUSIP table decides

    def test_load_and_signal(self):
        cc = copycat.load(filers=["0001067983"], source=SRC, universe_rows=pick.load_universe())
        f = cc["filers"][0]
        self.assertEqual((f["period"], f["filed"], f["error"]), ("2026-09-30", "2026-11-16", None))
        self.assertEqual(cc["by_ticker"]["GOOGL"][0]["status"], "UNCHANGED")   # via share_classes.json
        s = copycat.signal(cc, "COF")
        self.assertEqual(s["score"], -1)
        self.assertIn("Berkshire Hathaway held 61.7% fewer shares", s["text"])
        self.assertIn("2026-09-30", s["text"])
        self.assertIn("never changes the probability", s["caveat"])
        none = copycat.signal(cc, "MSFT")
        self.assertEqual((none["score"], none["items"]), (0, []))
        self.assertFalse(copycat.signal(None, "AAPL")["available"])

    def test_missing_filer_is_recorded_not_raised(self):
        cc = copycat.load(filers=["0001067983", "0001336528"], source=SRC, universe_rows=pick.load_universe())
        self.assertIsNone(cc["filers"][0]["error"])
        self.assertIn("offline", cc["filers"][1]["error"])


class TestNews(unittest.TestCase):
    def test_parse_and_window(self):
        h = news.headlines("AAPL", SRC, now="2026-12-01 10:00")
        self.assertTrue(h["available"])
        self.assertEqual(h["total"], 4)
        self.assertTrue(h["items"][0]["published_et"].startswith("2026-12-01T04:35"))
        early = news.headlines("AAPL", SRC, now="2026-11-30 12:00")   # later items are not seen yet
        self.assertEqual(early["total"], 1)
        late = news.headlines("AAPL", SRC, now="2026-12-20 12:00")    # all older than 7 days
        self.assertEqual(late["total"], 0)

    def test_tags_and_unavailable(self):
        self.assertEqual(news.tags("Apple beats earnings, raises dividend"), ["earnings", "capital"])
        self.assertEqual(news.tags("FTC sues over antitrust; data breach"), ["legal", "risk"])
        h = news.headlines("ZZZZ", SRC)
        self.assertFalse(h["available"])

    def test_sec_user_agent_is_generic(self):
        with mock.patch("nsetrader.us.sources.env.get", return_value=""):
            self.assertEqual(sources.sec_headers()["User-Agent"], "nsetrader-research research@example.com")
        with mock.patch("nsetrader.us.sources.env.get", return_value="Example Org ops@example.org"):
            self.assertEqual(sources.sec_headers()["User-Agent"], "Example Org ops@example.org")


@unittest.skipUnless(LIVE, "live network test (NSETRADER_LIVE=1)")
class TestLive(unittest.TestCase):
    def test_sec_and_news(self):
        f = fundamentals.for_cik("320193", Source())
        self.assertIsNotNone(f["score"])
        cc = copycat.load(filers=["0001067983"], source=Source(), universe_rows=pick.load_universe())
        self.assertIsNone(cc["filers"][0]["error"])
        self.assertIn("AAPL", cc["by_ticker"])
        h = news.headlines("AAPL", Source())
        self.assertTrue(h["available"])


if __name__ == "__main__":
    unittest.main()
