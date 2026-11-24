"""nsetrader.search: company name -> NSE symbol (DESIGN 10.2), offline over nsetrader/data/equity_list.csv,
the NIFTY lists and the alias table. The expectations in tests/fixtures/stock/name-search/cases.json (derived
from equity_list.csv and Moneycontrol's autosuggest answers, docs/research/stock-data-sources.md §2) must pass.
"""

import json
import os
import shutil
import tempfile
import time
import unittest

from nsetrader import DATA_DIR, PROJECT_ROOT, search, symbols

CASES = os.path.join(PROJECT_ROOT, "tests", "fixtures", "stock", "name-search", "cases.json")


def codes(rows):
    return [r["symbol"] for r in rows]


class Cases(unittest.TestCase):
    def test_every_research_case(self):
        with open(CASES, encoding="utf-8") as fh:
            cases = json.load(fh)["cases"]
        self.assertGreaterEqual(len(cases), 15)
        for c in cases:
            got = codes(search.search(c["query"], limit=8))
            want = c["expect"]
            if len(want) == 1:
                self.assertEqual(got[:1], want, "%s -> %s" % (c["query"], got[:4]))
            else:
                self.assertEqual(set(got[:len(want)]), set(want), "%s -> %s" % (c["query"], got[:4]))
                self.assertEqual(got[:len(want)], want)          # the order the research lists

    def test_result_shape(self):
        rows = search.search("reliance")
        self.assertTrue(rows)
        for r in rows:
            for k in ("symbol", "name", "industry", "match", "score"):
                self.assertIn(k, r)
            self.assertTrue(r["symbol"].endswith(".NS"))
            self.assertTrue(symbols.is_valid(r["symbol"]))
            self.assertIn(r["match"], ("symbol", "alias", "name", "prefix", "symbol_prefix", "fuzzy"))
            self.assertTrue(0 < r["score"] <= 1)
        top = rows[0]
        self.assertEqual((top["symbol"], top["match"], top["score"]), ("RELIANCE.NS", "symbol", 1.0))
        self.assertEqual(top["name"], "Reliance Industries Ltd.")             # the NIFTY list's name
        self.assertEqual(top["industry"], "Oil Gas & Consumable Fuels")
        self.assertEqual(top["isin"], "INE002A01018")
        self.assertEqual([r["score"] for r in rows], sorted((r["score"] for r in rows), reverse=True))

    def test_symbol_forms_and_ampersand(self):
        for q in ("M&M", "m&m", "M&M.NS", "m%26m.ns", "NSE:M&M", " m&m "):
            self.assertEqual(codes(search.search(q))[:1], ["M&M.NS"], q)
        self.assertEqual(codes(search.search("bajaj-auto"))[:1], ["BAJAJ-AUTO.NS"])
        self.assertEqual(codes(search.search("bajajauto"))[:1], ["BAJAJ-AUTO.NS"])     # "-" left out
        self.assertEqual(codes(search.search("adani ent"))[:1], ["ADANIENT.NS"])       # spaces left out
        self.assertEqual(codes(search.search("NSE:TCS")), ["TCS.NS"])

    def test_aliases_point_at_listed_stocks(self):
        rows, by_code = search._index()
        self.assertGreater(len(rows), 2500)
        for alias, targets in search.ALIASES.items():
            self.assertEqual(alias, search.normalize_text(alias), alias)
            for code in targets:
                self.assertIn(code, by_code, "alias %r -> %s is not in equity_list.csv" % (alias, code))

    def test_aliases_and_ranking(self):
        expect = {"ril": "RELIANCE.NS", "hul": "HINDUNILVR.NS", "zomato": "ETERNAL.NS", "sbi": "SBIN.NS",
                  "lic": "LICI.NS", "airtel": "BHARTIARTL.NS", "l&t": "LT.NS", "L & T": "LT.NS",
                  "infosys": "INFY.NS", "dr reddy": "DRREDDY.NS", "Dr. Reddy's": "DRREDDY.NS",
                  "state bank of india": "SBIN.NS", "hindustan unilever": "HINDUNILVR.NS",
                  "tata consultancy": "TCS.NS", "kotak mahindra": "KOTAKBANK.NS", "bajaj auto": "BAJAJ-AUTO.NS",
                  "maruti": "MARUTI.NS", "itc": "ITC.NS", "suzlon": "SUZLON.NS", "adani ent": "ADANIENT.NS"}
        for q, sym in expect.items():
            self.assertEqual(codes(search.search(q))[:1], [sym], q)
        r = search.search("zomato")[0]
        self.assertEqual(r["match"], "alias")
        self.assertIn("Zomato", r.get("note", ""))
        # whole word before prefix: Infosys before HCL Infosystems
        got = codes(search.search("infosys"))
        self.assertLess(got.index("INFY.NS"), got.index("HCL-INSYS.NS"))
        # a phrase beats scattered single letters ("m and m" is not "M & B Engineering")
        rows = search.search("m&m")
        self.assertEqual(rows[0]["symbol"], "M&M.NS")
        self.assertTrue(all(r["score"] < 0.8 for r in rows[1:]), rows[1:3])

    def test_typos_partial_and_nothing(self):
        self.assertEqual(codes(search.search("relaince"))[:1], ["RELIANCE.NS"])
        self.assertEqual(search.search("relaince")[0]["match"], "fuzzy")
        self.assertEqual(codes(search.search("infosis"))[:1], ["INFY.NS"])
        self.assertEqual(codes(search.search("bajaj atuo"))[:1], ["BAJAJ-AUTO.NS"])
        self.assertEqual(codes(search.search("relia"))[:1], ["RELIANCE.NS"])        # typeahead prefix
        self.assertEqual(search.search("qqxqzz"), [])
        self.assertEqual(search.search(""), [])
        self.assertEqual(search.search(None), [])
        self.assertEqual(len(search.search("bank", limit=3)), 3)
        self.assertEqual(len(search.search("bank", limit=1)), 1)

    def test_speed(self):
        search._index()
        t = time.time()
        for q in ("reliance", "tata motors", "mahindra", "m&m", "hdfc bank", "relia", "relaince", "qqxqzz"):
            search.search(q)
        self.assertLess((time.time() - t) / 8, 0.1)


class Resolve(unittest.TestCase):
    def test_single_match(self):
        r = search.resolve("reliance")
        self.assertEqual((r["status"], r["symbol"]), ("ok", "RELIANCE.NS"))
        self.assertTrue(all(set(a) == {"symbol", "name"} for a in r["alternatives"]))
        self.assertLessEqual(len(r["alternatives"]), 4)
        self.assertNotIn("RELIANCE.NS", codes(r["alternatives"]))
        self.assertEqual(search.resolve("hdfc bank")["symbol"], "HDFCBANK.NS")
        self.assertEqual(search.resolve("m&m")["alternatives"], [])

    def test_tata_motors_is_ambiguous(self):
        r = search.resolve("tata motors")
        self.assertEqual(r["status"], "ambiguous")
        self.assertIsNone(r["symbol"])
        self.assertEqual(codes(r["alternatives"]), ["TMCV.NS", "TMPV.NS"])
        notes = " ".join(a["note"] for a in r["alternatives"])
        self.assertIn("INE155A01022", notes)
        self.assertIn("demerg", r["message"])
        self.assertIn("TMPV", r["message"])

    def test_group_names_ask(self):
        for q, first in (("bajaj", None), ("adani", None), ("mahindra", "M&M.NS")):
            r = search.resolve(q)
            self.assertEqual(r["status"], "ambiguous", q)
            self.assertGreaterEqual(len(r["alternatives"]), 2)
            if first:
                self.assertEqual(r["alternatives"][0]["symbol"], first)
        self.assertEqual(search.resolve("bajaj finance")["symbol"], "BAJFINANCE.NS")

    def test_not_found_suggests(self):
        r = search.resolve("qqxqzz")
        self.assertEqual(r["status"], "not_found")
        self.assertIn("qqxqzz", r["message"])
        self.assertIsInstance(r["alternatives"], list)
        sug = search.closest("hindustan unilevr")
        self.assertIn("HINDUNILVR.NS", codes(sug))

    def test_symbols_taken_as_given(self):
        r = search.resolve("TMPV.NS")
        self.assertEqual((r["status"], r["symbol"], r["listed"]), ("ok", "TMPV.NS", True))
        self.assertEqual(r["row"]["isin"], "INE155A01022")
        r = search.resolve("NEWLISTING.NS")                       # not in the bundled list: still tried
        self.assertEqual((r["status"], r["symbol"], r["listed"]), ("ok", "NEWLISTING.NS", False))
        self.assertIsNone(r["row"]["name"])
        r = search.resolve("tcs.ns")
        self.assertEqual(r["symbol"], "TCS.NS")


class RefreshedList(unittest.TestCase):
    """A refreshed EQUITY_L in .cache/universe/all.csv wins over the bundled copy (new listings, renames)."""

    def setUp(self):
        self.saved = os.environ.get("NSETRADER_CACHE")
        self.tmp = tempfile.mkdtemp(prefix="search-")
        os.environ["NSETRADER_CACHE"] = self.tmp
        os.makedirs(os.path.join(self.tmp, "universe"))
        with open(os.path.join(DATA_DIR, "equity_list.csv"), encoding="utf-8") as fh:
            text = fh.read()
        text = text.rstrip("\n") + "\nZZNEWCO,Zebra Zinc Newco Limited,EQ,20-NOV-2026,10,1,INE000Z01019,10\n"
        with open(os.path.join(self.tmp, "universe", "all.csv"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("NSETRADER_CACHE", None)
        else:
            os.environ["NSETRADER_CACHE"] = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)
        search._index()                                           # back to the bundled list

    def test_new_listing_is_found(self):
        r = search.search("zebra zinc")
        self.assertEqual(codes(r)[:1], ["ZZNEWCO.NS"])
        self.assertEqual(r[0]["isin"], "INE000Z01019")
        self.assertIsNone(r[0]["industry"])


if __name__ == "__main__":
    unittest.main()
