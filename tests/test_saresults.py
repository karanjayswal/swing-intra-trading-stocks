"""The fundamentals fallback while NSE refuses automated requests (HTTP 403 from www.nseindia.com/api since
2026-12-03): quarterly results from StockAnalysis (S&P Global data), nsetrader.saresults, and how fundamentals()
uses them. Offline: a trimmed StockAnalysis page in tests/fixtures/fundamentals, every NSE call stubbed."""

import os
import unittest

from nsetrader import env, net, saresults
from nsetrader import fundamentals as F

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "fixtures", "fundamentals", "stockanalysis-financials-RELIANCE.html")


def page():
    with open(PAGE, encoding="utf-8") as fh:
        return fh.read()


class Parse(unittest.TestCase):
    def test_rows(self):
        r = saresults.parse(page(), url="u")
        rows = r["rows"]
        self.assertEqual(len(rows), 9)
        self.assertEqual([x["end"] for x in rows[:2]], ["2026-09-30", "2026-06-30"])
        top = rows[0]
        self.assertEqual(top["fiscal"], "Q2 FY27")
        self.assertEqual(top["basis"], "consolidated")
        self.assertEqual(top["source"], "stockanalysis")
        self.assertAlmostEqual(top["revenue"] / 1e7, 330601, delta=1)
        self.assertAlmostEqual(top["net_income"] / 1e7, 25548, delta=1)
        self.assertEqual(top["eps_diluted"], 18.88)
        self.assertEqual(top["operating_basis"], "operating income (S&P Global)")   # the page has no EBITDA values
        self.assertAlmostEqual(top["pbt"] / 1e7, 38912, delta=5)            # pre-tax margin x revenue
        year_ago = next(x for x in rows if x["end"] == "2025-09-30")
        self.assertAlmostEqual(top["revenue_yoy"], round(100 * (top["revenue"] / year_ago["revenue"] - 1), 1), places=1)
        self.assertAlmostEqual(r["shares"] / 1e7, 1353, delta=1)            # net income / diluted EPS
        self.assertGreater(r["debt"], 0)

    def test_ebitda_when_the_page_has_it(self):
        html = ('<script>x={sections:[{id:"revenue-income",data:{datekey:["2026-09-30"],revenue:[1000],opinc:[100],'
                'netinccmn:[50],epsdil:[5],ebitda:[150]}}]}</script>')
        top = saresults.parse(html)["rows"][0]
        self.assertEqual((top["operating_income"], top["operating_basis"]), (150.0, "EBITDA (S&P Global)"))
        self.assertIsNone(top["pbt"])                                        # no margins section

    def test_leading_dot_numbers(self):
        self.assertIn(".0", page())                                          # the site writes .05771
        from nsetrader import analystcore
        self.assertEqual(analystcore.parse_js("{a:.5,b:-.25,c:[1.5,.07]}"), {"a": 0.5, "b": -0.25, "c": [1.5, 0.07]})

    def test_bad_pages(self):
        for html in ("<html>nothing</html>", "<script>x={sections:[]}</script>",
                     '<script>x={sections:[{id:"revenue-income",data:{datekey:[]}}]}</script>'):
            with self.assertRaises(saresults.ResultsError):
                saresults.parse(html)

    def test_switch(self):
        saved = os.environ.get("NSETRADER_RESULTS_FALLBACK")
        try:
            os.environ["NSETRADER_RESULTS_FALLBACK"] = "none"
            env._reset()
            self.assertFalse(saresults.enabled())
            os.environ["NSETRADER_RESULTS_FALLBACK"] = "stockanalysis"
            self.assertTrue(saresults.enabled())
        finally:
            if saved is None:
                os.environ.pop("NSETRADER_RESULTS_FALLBACK", None)
            else:
                os.environ["NSETRADER_RESULTS_FALLBACK"] = saved
            env._reset()


class Fallback(unittest.TestCase):
    """fundamentals() with NSE refusing every API call."""

    def setUp(self):
        self.saved = {k: getattr(F, k) for k in ("_results", "shareholding", "_corporate_actions", "_sector_table",
                                                 "_price")}
        self.real_fetch = saresults.fetch
        blocked = net.NetError("HTTP 403 from www.nseindia.com", status=403, host="www.nseindia.com")

        def refuse(*a, **k):
            raise blocked

        F._results = refuse
        F._corporate_actions = refuse
        F.shareholding = lambda sym, **k: {"available": False,
                                           "reason": "NSE's shareholding list could not be read (%s)" % F.NSE_BLOCKED}
        F._sector_table = lambda now, timeout: None
        F._price = lambda sym, price, now: {"last": 1335.7, "as_of": "2026-12-03", "provider": "test"}
        saresults.fetch = lambda code, timeout=20: saresults.parse(page(), url=saresults.URL % code)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(F, k, v)
        saresults.fetch = self.real_fetch

    def test_company_is_scored_from_stockanalysis(self):
        f = F.fundamentals("RELIANCE.NS", timeout=30)
        self.assertTrue(f["available"])
        self.assertEqual(f["results_source"], "stockanalysis")
        self.assertEqual(f["quarters"][0]["period"], "Q2 FY27")
        self.assertIn("NSE refuses automated requests", f["reason"])
        self.assertIn("StockAnalysis", f["reason"])
        self.assertIn("S&P Global", f["note"])
        self.assertIn("StockAnalysis", f["source"])
        self.assertEqual(f["links"][0]["label"], "Quarterly results (StockAnalysis, S&P Global data)")
        self.assertIsNotNone(f["valuation"]["pe"])                          # price / (TTM profit / shares)
        self.assertIsNone(f["valuation"]["roe_pct"])                        # no NSE balance sheet
        self.assertTrue(any("left out" in w for w in f["warnings"]))
        self.assertIn("NSE refuses", f["shareholding"]["reason"])

    def test_bank_is_shown_without_a_score(self):
        f = F.fundamentals("HDFCBANK.NS", timeout=30)
        self.assertEqual(f["results_source"], "stockanalysis")
        self.assertIsNone(f["score"])
        self.assertEqual(f["label"], "Not scored while NSE is blocked")
        self.assertTrue(f["quarters"])
        self.assertTrue(any("Banks, lenders and insurers" in w for w in f["warnings"]))

    def test_switched_off(self):
        os.environ["NSETRADER_RESULTS_FALLBACK"] = "none"
        env._reset()
        try:
            f = F.fundamentals("RELIANCE.NS", timeout=30)
        finally:
            os.environ.pop("NSETRADER_RESULTS_FALLBACK", None)
            env._reset()
        self.assertFalse(f["available"])
        self.assertIn("NSE refuses automated requests", f["reason"])

    def test_plain_error_wording(self):
        self.assertEqual(F._plain_error(net.NetError("HTTP 403 from www.nseindia.com", status=403,
                                                     host="www.nseindia.com")), F.NSE_BLOCKED)
        self.assertEqual(F._plain_error(ValueError("integrated list: HTTP 403 from www.nseindia.com")), F.NSE_BLOCKED)
        self.assertEqual(F._plain_error(ValueError("HTTP 500 from www.nseindia.com")), "HTTP 500 from www.nseindia.com")


if __name__ == "__main__":
    unittest.main()
