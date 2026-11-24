"""nsetrader.symbols: .NS normalization and round trips, provider codes, bundled NIFTY universes."""

import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from nsetrader import DATA_DIR, symbols

LIVE = os.environ.get("NSETRADER_LIVE") == "1"


class TestNormalize(unittest.TestCase):
    def test_bare_and_suffixed(self):
        self.assertEqual(symbols.normalize(" reliance "), "RELIANCE.NS")
        self.assertEqual(symbols.normalize("RELIANCE.NS"), "RELIANCE.NS")
        self.assertEqual(symbols.normalize("tcs.ns"), "TCS.NS")
        self.assertEqual(symbols.normalize("NSE:INFY"), "INFY.NS")

    def test_special_characters_round_trip(self):
        for sym, code in (("M&M.NS", "M&M"), ("BAJAJ-AUTO.NS", "BAJAJ-AUTO"), ("360ONE.NS", "360ONE"),
                          ("J&KBANK.NS", "J&KBANK"), ("NAM-INDIA.NS", "NAM-INDIA")):
            self.assertEqual(symbols.normalize(sym), sym)
            self.assertEqual(symbols.nse_code(sym), code)
            self.assertEqual(symbols.normalize(code), sym)
            self.assertEqual(symbols.normalize(symbols.nse_code(sym)), sym)
            self.assertRegex(sym, symbols.NSE_RE)
        self.assertEqual(symbols.normalize("m&m"), "M&M.NS")
        self.assertEqual(symbols.normalize("M%26M.NS"), "M&M.NS")

    def test_url_and_provider_codes(self):
        self.assertEqual(symbols.url_code("M&M.NS"), "M%26M")
        self.assertEqual(symbols.url_code("BAJAJ-AUTO.NS"), "BAJAJ-AUTO")
        self.assertEqual(symbols.url_code("360ONE"), "360ONE")
        self.assertEqual(symbols.provider_code("M&M.NS", "moneycontrol"), "M&M")
        self.assertEqual(symbols.provider_code("M&M", "yahoo"), "M&M.NS")
        with mock.patch.dict(symbols.PROVIDER_CODES["moneycontrol"], {"XYZ.NS": "XYZ1"}):
            self.assertEqual(symbols.provider_code("xyz", "moneycontrol"), "XYZ1")

    def test_rejections(self):
        for bad in ("TCS.BO", "tcs.bo", "RELIANCE.NSE", "TCS.XX", "", "   ", "^NSEI", "NIFTY 50",
                    "BAJAJ AUTO", "A" * 21, "TCS$", None, 123):
            with self.assertRaises(ValueError, msg=repr(bad)):
                symbols.normalize(bad)
        with self.assertRaises(ValueError) as cm:
            symbols.normalize("TCS.BO")
        self.assertIn("BSE", str(cm.exception))
        self.assertFalse(symbols.is_valid("TCS.BO"))
        self.assertTrue(symbols.is_valid("TCS"))


class _TempCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NSETRADER_CACHE": self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestUniverse(_TempCache):
    def test_bundled_files_exist(self):
        for name in ("nifty50", "nifty100", "nifty200", "nifty500", "equity_list"):
            p = os.path.join(DATA_DIR, name + ".csv")
            self.assertTrue(os.path.getsize(p) > 1000, p)

    def test_sizes_and_shape(self):
        self.assertEqual(len(symbols.universe("nifty50")), 50)
        self.assertEqual(len(symbols.universe("nifty100")), 100)
        self.assertEqual(len(symbols.universe("nifty200")), 200)
        n500 = symbols.universe("nifty500")
        self.assertEqual(len(n500), 500)                # 501 rows minus the DUMMYHEG placeholder
        self.assertNotIn("DUMMYHEG.NS", {r["symbol"] for r in n500})
        self.assertGreater(len(symbols.universe("all")), 2000)
        row = symbols.universe("nifty50")[0]
        self.assertEqual(set(row), {"symbol", "name", "industry", "isin"})
        rx = re.compile(symbols.NSE_RE)
        for name in ("nifty500", "all"):
            for r in symbols.universe(name):
                self.assertRegex(r["symbol"], rx)

    def test_nesting_and_default(self):
        s50 = {r["symbol"] for r in symbols.universe("nifty50")}
        s200 = {r["symbol"] for r in symbols.universe()}
        s500 = {r["symbol"] for r in symbols.universe("NIFTY 500")}
        self.assertTrue(s50 <= s200 <= s500)
        self.assertIn("M&M.NS", s50)
        self.assertIn("BAJAJ-AUTO.NS", s50)
        self.assertIn("360ONE.NS", s200)

    def test_all_has_eq_only_with_industry_from_lists(self):
        rows = {r["symbol"]: r for r in symbols.universe("all")}
        self.assertEqual(rows["TCS.NS"]["industry"], "Information Technology")
        self.assertNotIn("21STCENMGM.NS", rows)  # BE series in EQUITY_L

    def test_unknown_universe(self):
        with self.assertRaises(ValueError):
            symbols.universe("sensex")

    def test_info(self):
        i = symbols.info("m&m")
        self.assertEqual(i["symbol"], "M&M.NS")
        self.assertEqual(i["name"], "Mahindra & Mahindra Ltd.")
        self.assertEqual(i["indices"], ["nifty50", "nifty100", "nifty200", "nifty500"])
        self.assertEqual(symbols.info("360ONE.NS")["indices"], ["nifty200", "nifty500"])
        self.assertIsNone(symbols.info("NOTASTOCK"))
        self.assertIsNone(symbols.info("TCS.BO"))

    def test_refresh_goes_to_cache_and_wins(self):
        with open(os.path.join(DATA_DIR, "nifty50.csv"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        fresh = "\n".join(lines[:3]) + "\n"   # header + 2 rows
        with mock.patch("nsetrader.net.fetch", return_value=fresh.encode()) as f:
            rows = symbols.universe("nifty50", refresh=True)
        self.assertIn("ind_nifty50list.csv", f.call_args[0][0])
        self.assertEqual(len(rows), 2)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "universe", "nifty50.csv")))
        self.assertEqual(len(symbols.universe("nifty50")), 2)

    def test_refresh_rejects_html(self):
        with mock.patch("nsetrader.net.fetch", return_value=b"<html>blocked</html>"):
            with self.assertRaises(ValueError):
                symbols.refresh_universe("nifty200")
        self.assertEqual(len(symbols.universe("nifty200")), 200)


@unittest.skipUnless(LIVE, "live network checks need NSETRADER_LIVE=1")
class TestLive(_TempCache):
    def test_refresh_from_nse_archives(self):
        rows = symbols.universe("nifty50", refresh=True)
        self.assertEqual(len(rows), 50)
        self.assertIn("RELIANCE.NS", {r["symbol"] for r in rows})


if __name__ == "__main__":
    unittest.main()
