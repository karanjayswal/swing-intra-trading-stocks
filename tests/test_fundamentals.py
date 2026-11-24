"""nsetrader.fundamentals (DESIGN 10.2 / 10.3): NSE XBRL results, valuation, shareholding, dividends, sector
P/E and the 100-point rubric (docs/research/stock-analysis-method.md section 2).

Offline on real NSE answers: tests/fixtures/fundamentals (README there), tests/fixtures/skills/trader-analyst
and tests/fixtures/stock, served by a fake net.fetch keyed on the URL; prices come from tests/fixtures/market
(NSETRADER_FIXTURES) or are passed in. The clock is pinned to 24-Nov-2026 10:00 IST (an NSE holiday, so the
23-Nov close). Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_fundamentals
"""

import glob
import gzip
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse

from nsetrader import PROJECT_ROOT, data, fundamentals as F, net, xbrl

FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures")
FUND = os.path.join(FIX, "fundamentals")
ANALYST = os.path.join(FIX, "skills", "trader-analyst")
STOCK = os.path.join(FIX, "stock")
MARKET = os.path.join(FIX, "market")
CR = 1e7
LIVE = os.environ.get("NSETRADER_LIVE") == "1"

_ENV = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved = {}


def setUpModule():
    for k in _ENV:
        _saved[k] = os.environ.pop(k, None)
    os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"
    os.environ["NSETRADER_FIXTURES"] = MARKET


def tearDownModule():
    for k, v in _saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _read(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return gzip.decompress(raw) if path.endswith(".gz") else raw


def _first(*paths):
    for p in paths:
        for q in (p, p + ".gz"):
            if os.path.isfile(q):
                return q
    return None


def xbrl_file(name):
    return _read(_first(os.path.join(FUND, "xbrl", name), os.path.join(ANALYST, "xbrl", name),
                        os.path.join(STOCK, "nse-xbrl", name), os.path.join(STOCK, "nse-shareholding", name)))


class Router(object):
    """A fake net.fetch: NSE URLs -> fixture files. Anything else is an HTTP 404 (and is recorded)."""

    def __init__(self, missing=(), slow=None):
        self.calls, self.lock, self.missing, self.slow = [], threading.Lock(), tuple(missing), slow or {}

    def path_for(self, url):
        parts = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(parts.query)
        code = (q.get("symbol") or [""])[0]
        if "integrated-filing-results" in url:
            return _first(os.path.join(FUND, "if-%s.json" % code), os.path.join(ANALYST, "if-%s.json" % code),
                          os.path.join(STOCK, "nse-xbrl", "if-%s.json" % code))
        if "corporates-financial-results" in url:
            return _first(os.path.join(FUND, "fr-%s.json" % code), os.path.join(ANALYST, "fr-%s.json" % code))
        if "/corporate/xbrl/" in parts.path:
            name = parts.path.rsplit("/", 1)[-1]
            return _first(os.path.join(FUND, "xbrl", name), os.path.join(ANALYST, "xbrl", name),
                          os.path.join(STOCK, "nse-xbrl", name), os.path.join(STOCK, "nse-shareholding", name))
        if "corporate-share-holdings-master" in url:
            return _first(os.path.join(FUND, "shp-master-%s.json" % code),
                          os.path.join(STOCK, "nse-shareholding", "shp_master_%s.json" % code))
        if "corporates-corporateActions" in url:
            hits = glob.glob(os.path.join(STOCK, "nse-corporate", "corporateActions_%s_*.json" % glob.escape(code)))
            return _first(os.path.join(FUND, "ca-%s.json" % code), *hits)
        if "corporate-pledgedata" in url:
            return _first(os.path.join(FUND, "pledge-%s.json" % code))
        if parts.path.endswith("/api/allIndices"):
            return _first(os.path.join(FUND, "allIndices.json"))
        if parts.path.endswith("ind_niftytotalmarket_list.csv"):
            return os.path.join(STOCK, "nse-market", "ind_niftytotalmarket_list_head.csv")
        return None

    def __call__(self, url, session=None, **kw):
        with self.lock:
            self.calls.append((url, session is not None))
        for sub, secs in self.slow.items():
            if sub in url:
                time.sleep(secs)
        if any(m in url for m in self.missing):
            raise net.NetError("HTTP 404 from fake", status=404, url=url, host="fake")
        path = self.path_for(url)
        if not path:
            raise net.NetError("HTTP 404 from fake", status=404, url=url, host="fake")
        return _read(path)

    def urls(self, sub=""):
        return [u for u, _s in self.calls if sub in u]


class Offline(unittest.TestCase):
    """Each test gets an empty cache and a fresh router."""

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="fund-cache-")
        os.environ["NSETRADER_CACHE"] = self.cache
        self.real = net.fetch
        self.router = Router()
        net.fetch = self.router

    def tearDown(self):
        net.fetch = self.real
        os.environ.pop("NSETRADER_CACHE", None)
        shutil.rmtree(self.cache, ignore_errors=True)

    def route(self, **kw):
        self.router = Router(**kw)
        net.fetch = self.router


# ---------------------------------------------------------------- parsers

class Parsers(unittest.TestCase):
    def test_shp_reliance_whole_file(self):
        p = F.parse_shp(xbrl_file("SHP_1742991_21102026042504_WEB.xml"))
        c = p["categories"]
        self.assertEqual((p["as_of"], p["symbol"], p["pledge_flag"], p["psu"]), ("2026-09-30", "RELIANCE", False, False))
        self.assertEqual([c[k]["pct"] for k in ("promoter", "public", "fii", "fpi_cat1", "dii", "mf", "insurance", "retail")],
                         [50.44, 49.56, 16.67, 15.98, 21.72, 10.31, 9.47, 7.24])
        self.assertEqual((p["total_shares"], p["holders"]), (13532538722, 5072457))

    def test_shp_tcs_matches_the_method_doc(self):
        c = F.parse_shp(xbrl_file("SHP_1741905_19102026063741_WEB.xml"))["categories"]
        self.assertEqual([c[k]["pct"] for k in ("promoter", "fii", "dii", "mf", "insurance", "retail")],
                         [71.77, 9.01, 13.57, 5.65, 6.8, 4.67])

    def test_shp_without_categories(self):
        with self.assertRaises(xbrl.XbrlError):
            F.parse_shp(b"<xbrl xmlns='http://www.xbrl.org/2003/instance'></xbrl>")
        with self.assertRaises(xbrl.XbrlError):
            F.parse_shp(b"not xml")

    def test_dividends_reliance_and_tcs_specials(self):
        today = F._now("2026-11-24 10:00").date()
        rel = json.loads(_read(glob.glob(os.path.join(STOCK, "nse-corporate", "corporateActions_RELIANCE_*"))[0]))
        d = F.parse_dividends(rel, today, 1351.0)
        self.assertEqual((d["regular_ps"], d["special_ps"], d["yield_pct"]), (6.0, 0.0, 0.44))
        tcs = json.loads(_read(glob.glob(os.path.join(STOCK, "nse-corporate", "corporateActions_TCS_*"))[0]))
        d = F.parse_dividends(tcs, today, 2460.0)
        self.assertEqual((d["regular_ps"], d["special_ps"], d["total_ps"]), (66.0, 46.0, 112.0))
        self.assertEqual((d["yield_pct"], d["yield_incl_special_pct"]), (2.68, 4.55))
        self.assertEqual([(i["ex_date"], i["kind"]) for i in d["items"]],      # newest first, specials apart
                         [("2026-10-14", "interim"), ("2026-07-15", "interim"), ("2026-05-25", "dividend"),
                          ("2026-01-16", "interim"), ("2026-01-16", "special")])

    def test_dividends_restated_across_a_bonus_and_outside_the_window(self):
        rows = [{"exDate": "10-Jan-2026", "subject": "Final Dividend - Rs 10 Per Share"},
                {"exDate": "01-Mar-2026", "subject": "Bonus 1:1"},
                {"exDate": "01-Aug-2026", "subject": "Interim Dividend - Re 0.50 Per Share"},
                {"exDate": "01-Nov-2025", "subject": "Dividend - Rs 99 Per Share"},          # older than 12 months
                {"exDate": "01-Oct-2026", "subject": "Annual General Meeting"}]
        d = F.parse_dividends(rows, F._now("2026-11-24").date(), 100.0)
        self.assertEqual(d["regular_ps"], 5.5)                     # 10 / 2 + 0.50
        self.assertEqual(len(d["adjustments"]), 1)
        rows = [{"exDate": "10-Jan-2026", "subject": "Dividend - Rs 10 Per Share"},
                {"exDate": "01-Mar-2026", "subject": "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"}]
        self.assertEqual(F.parse_dividends(rows, F._now("2026-11-24").date())["regular_ps"], 2.0)
        self.assertIsNone(F.parse_dividends(rows, F._now("2026-11-24").date())["yield_pct"])   # no price

    def test_balance_sheet_reliance_half_year(self):
        bs = F.balance_sheet(xbrl_file("INTEGRATED_FILING_INDAS_1750537_30102026093254_WEB.xml"), "2026-09-30")
        self.assertEqual(round(bs["equity_owners"] / CR), 944404)
        self.assertEqual(round(bs["borrowings"] / CR), 95208 + 289744)
        self.assertEqual(round(bs["cash"] / CR), 181723)
        self.assertEqual((round(bs["cfo"] / CR), bs["cfo_months"]), (93055, 6))
        self.assertEqual(round(bs["borrowings"] / bs["equity_owners"], 2), 0.41)
        # a June quarter has no balance sheet
        self.assertIsNone(F.balance_sheet(xbrl_file("INTEGRATED_FILING_INDAS_1690004_09072026063620_WEB.xml"), "2026-06-30"))

    def test_balance_sheet_lender_and_insurer(self):
        nbfc = F.balance_sheet(xbrl_file("INTEGRATED_FILING_NBFC_INDAS_1742040_19102026075918_WEB.xml"), "2026-09-30")
        self.assertTrue(nbfc["borrowings_lines"])                  # debt securities + borrowings + deposits + sub debt
        self.assertEqual(round(nbfc["borrowings"] / CR), 501982)
        self.assertEqual(round(nbfc["borrowings"] / nbfc["equity_owners"], 2), 4.08)
        gi = F.balance_sheet(xbrl_file("INTEGRATED_FILING_GI_1740432_16102026073544_WEB.xml"), "2026-09-30")
        self.assertEqual(round(gi["equity_owners"] / CR), 18005)    # capital + reserves, not the mis-tagged 815
        li = F.balance_sheet(xbrl_file("INTEGRATED_FILING_LI_1739360_15102026072721_WEB.xml"), "2026-09-30")
        self.assertEqual(round(li["equity_owners"] / CR), 19166)

    def test_bank_ratios_are_fractions_and_zero_means_not_reported(self):
        std = F.bank_ratios(xbrl_file("INTEGRATED_FILING_BANKING_1740912_17102026054806_WEB.xml"), "2026-09-30")
        self.assertEqual((std["gnpa_pct"], std["nnpa_pct"], std["cet1_pct"]), (1.11, 0.37, 18.87))
        cons = F.bank_ratios(xbrl_file("INTEGRATED_FILING_BANKING_1740913_17102026054812_WEB.xml"), "2026-09-30")
        self.assertEqual((cons["gnpa_pct"], cons["nnpa_pct"], cons["cet1_pct"]), (None, None, None))

    def test_insurer_ratios_units(self):
        li = F.insurer_ratios(xbrl_file("INTEGRATED_FILING_LI_1739360_15102026072721_WEB.xml"), "2026-09-30")
        gi = F.insurer_ratios(xbrl_file("INTEGRATED_FILING_GI_1740432_16102026073544_WEB.xml"), "2026-09-30")
        self.assertEqual((li["solvency"], li["combined_ratio_pct"]), (1.8, None))
        self.assertEqual((gi["solvency"], gi["combined_ratio_pct"]), (2.75, 107.0))

    def test_insurer_quarter_through_the_shared_reader(self):
        q = xbrl.quarter_numbers(xbrl.parse_xbrl(xbrl_file("INTEGRATED_FILING_GI_1740432_16102026073544_WEB.xml")))
        self.assertEqual((round(q["revenue"] / CR), round(q["net_income"] / CR), q["eps_diluted"]), (7702, 946, 18.95))
        self.assertFalse(q["bank"])

    def test_index_valuations_and_sector_mapping(self):
        t = F.index_valuations(json.loads(_read(os.path.join(STOCK, "nse-market", "allIndices_sectors.json"))))
        self.assertEqual((t["NIFTY OIL & GAS"]["pe"], t["NIFTY IT"]["pe"], t["NIFTY BANK"]["pb"]), (9.84, 19.36, 1.88))
        self.assertEqual(F.sector_index_for("Information Technology"), "NIFTY IT")
        self.assertEqual(F.sector_index_for("Financial Services", "bank", psu=True), "NIFTY PSU BANK")
        self.assertEqual(F.sector_index_for("Financial Services", "bank"), "NIFTY BANK")
        self.assertEqual(F.sector_index_for("Financial Services", "nbfc"), "NIFTY FINANCIAL SERVICES EX-BANK")
        self.assertEqual(F.sector_index_for("Healthcare", name="Sun Pharmaceutical Industries Ltd."), "NIFTY PHARMA")
        self.assertEqual(F.sector_index_for("Healthcare", name="Apollo Hospitals Enterprise Ltd."), "NIFTY HEALTHCARE INDEX")
        self.assertIsNone(F.sector_index_for("Capital Goods"))
        self.assertIsNone(F.sector_index_for(None))

    def test_lender_inside_needs_a_lending_segment_and_the_debt_gap(self):
        cons = {"segments": ["Automotive", "Farm Equipment", "Financial Services"], "borrowings": 149385 * CR,
                "cash": 8166 * CR, "equity_owners": 97917 * CR}
        self.assertEqual(F._lender_inside(cons, {"borrowings": 527 * CR}), (True, "Financial Services"))
        self.assertEqual(F._lender_inside(cons, None), (None, "Financial Services"))     # standalone unreadable
        tcs = {"segments": ["Banking, Financial Services and Insurance", "Manufacturing"], "borrowings": 0.0,
               "cash": 5106 * CR, "equity_owners": 118986 * CR}
        self.assertEqual(F._lender_inside(tcs, {"borrowings": 0.0}), (False, None))       # a client vertical
        infy = dict(tcs, segments=["Financial Services", "Retail"])
        self.assertEqual(F._lender_inside(infy, {"borrowings": 0.0}), (False, "Financial Services"))   # no debt

    def test_kind_from_the_filing_names(self):
        def kind(file, bank=False, name="X Ltd.", industry=None):
            return F._kind([{"bank": bank, "xbrl": "https://x/" + file, "end": "2026-09-30", "revenue": 1.0}],
                           {}, name, industry, {})
        self.assertEqual(kind("INTEGRATED_FILING_BANKING_1.xml", bank=True), "bank")
        self.assertEqual(kind("INTEGRATED_FILING_NBFC_INDAS_1.xml"), "nbfc")
        self.assertEqual(kind("INTEGRATED_FILING_LI_1.xml"), "insurer")
        self.assertEqual(kind("INTEGRATED_FILING_GI_1.xml"), "insurer")
        self.assertEqual(kind("INTEGRATED_FILING_INDAS_1.xml", name="Shriram Finance Ltd.", industry="Financial Services"),
                         "nbfc")
        self.assertEqual(kind("INTEGRATED_FILING_INDAS_1.xml", name="BSE Ltd.", industry="Financial Services"), "company")
        self.assertEqual(kind("INTEGRATED_FILING_INDAS_1.xml", name="Tata Consultancy Services Ltd."), "company")

    def test_labels(self):
        self.assertEqual([F.label_for(s) for s in (None, 80, 75, 60, 59, 45, 44)],
                         ["Not enough filed data", "Strong", "Strong", "Good", "Mixed", "Mixed", "Weak"])

    def test_shared_reader_is_the_skill_reader(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "facts_shared_check", os.path.join(PROJECT_ROOT, ".claude", "skills", "trader-analyst", "facts.py"))
        facts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(facts)
        self.assertIs(facts.parse_xbrl, xbrl.parse_xbrl)
        self.assertIs(facts.analyse, xbrl.analyse)
        self.assertIs(facts.FactsError, xbrl.XbrlError)


# ---------------------------------------------------------------- the method doc's worked examples

class MethodDocExamples(unittest.TestCase):
    """Section 2.4: consolidated filings only, no shareholding, closes of 23-Nov-2026, NSE index P/E."""

    @classmethod
    def setUpClass(cls):
        cls.table = F.index_valuations(json.loads(_read(os.path.join(STOCK, "nse-market", "allIndices_sectors.json"))))

    def card(self, sym, code, index, with_price=True):
        q = xbrl.load_quarters(xbrl.Fetcher(offline=ANALYST), code, wanted=8)["quarters"]
        rows = xbrl.analyse(q, rows_wanted=8)["rows"]
        for r in rows:
            r["finance_costs"] = q[r["end"]]["numbers"]["finance_costs"]
            if r["bank"] and r["exceptional"] is None:
                r["exceptional"] = q[r["end"]]["parsed"]["values"].get("ExceptionalItems")
        bank = rows[0]["bank"]
        bs = F.balance_sheet(q[rows[0]["end"]]["raw"], rows[0]["end"], bank=bank)
        ttm = {"net_income": sum(r["net_income"] for r in rows[:4])}
        v = q[rows[0]["end"]]["parsed"]["values"]
        shares = v["PaidUpValueOfEquityShareCapital"] / v["FaceValueOfEquityShareCapital"]
        price = data.read_fixture(os.path.join(MARKET, data.fixture_filename(sym, "1d"))).c[-1] if with_price else None
        return F.scorecard("bank" if bank else "company", rows, ttm=ttm, bs=bs,
                           valuation={"price": price, "eps_ttm": ttm["net_income"] / shares},
                           sector=dict(self.table[index], index=index), shp=None)

    def pillars(self, card):
        return [card["pillars"][k]["points"] for k in card["pillars"]]

    def test_tcs_80(self):
        c = self.card("TCS.NS", "TCS", "NIFTY IT")
        self.assertEqual((c["score"], c["coverage"]["points"]), (80, 90))
        self.assertEqual(self.pillars(c), [22, 16, 13, 15, 6, None])
        roe = next(i for i in c["items"] if i["item"] == "roe")
        self.assertIn("ROE 43.4%", roe["reason"])

    def test_m_and_m_69_on_the_group_balance_sheet(self):
        c = self.card("M&M.NS", "M&M", "NIFTY AUTO")
        self.assertEqual((c["score"], c["coverage"]["points"]), (69, 90))
        self.assertEqual(self.pillars(c), [28, 14, 7, 3, 10, None])
        lev = next(i for i in c["items"] if i["item"] == "leverage")
        self.assertIn("net debt / equity 1.44", lev["reason"])

    def test_bajaj_auto_82(self):
        c = self.card("BAJAJ-AUTO.NS", "BAJAJ-AUTO", "NIFTY AUTO")
        self.assertEqual((c["score"], c["coverage"]["points"]), (82, 90))
        self.assertEqual(self.pillars(c), [30, 14, 10, 10, 10, None])

    def test_hdfcbank_63_bank_rubric(self):
        c = self.card("HDFCBANK.NS", "HDFCBANK", "NIFTY BANK", with_price=False)
        self.assertEqual((c["score"], c["coverage"]["points"]), (63, 57))
        self.assertEqual([c["pillars"][k]["points"] for k in ("growth", "profitability", "asset_quality")], [18, 11, 7])
        self.assertEqual(list(c["pillars"]), ["growth", "profitability", "asset_quality", "capital", "valuation",
                                              "ownership"])
        gnpa = next(i for i in c["items"] if i["item"] == "gnpa")
        self.assertIsNone(gnpa["points"])
        self.assertIn("standalone", gnpa["reason"])

    def test_no_score_below_50_points_of_coverage(self):
        c = F.scorecard("company", [], shp=None)
        self.assertEqual((c["score"], c["scored"], c["label"], c["coverage"]["points"]), (None, False,
                                                                                         "Not enough filed data", 0))


# ---------------------------------------------------------------- fundamentals() end to end (offline)

class Reliance(Offline):
    def test_research_numbers(self):
        f = F.fundamentals("RELIANCE.NS")
        self.assertTrue(f["available"], f.get("reason"))
        v = f["valuation"]
        self.assertEqual((f["kind"], f["basis"], f["industry"]), ("company", "consolidated", "Oil Gas & Consumable Fuels"))
        self.assertEqual((v["price"], v["eps_ttm"]), (1351.0, 60.68))
        self.assertAlmostEqual(v["pe"], 22.26, delta=0.015)
        self.assertAlmostEqual(v["bvps"], 697.9, delta=0.05)
        self.assertEqual((v["de"], v["roe_pct"], v["div_yield_pct"], v["mcap_cr"]), (0.41, 8.7, 0.44, 1828246))
        self.assertEqual((v["sector_index"], v["sector_pe"], v["pb"]), ("NIFTY OIL & GAS", 9.84, 1.94))
        self.assertEqual((f["ttm"]["net_profit_cr"], f["ttm"]["eps_filed_sum"]), (82110, 60.68))
        self.assertFalse(f["eps"]["flag"])
        self.assertEqual(f["eps"]["shares"], 13532538722)             # SHP total shares
        q = f["quarters"][0]
        self.assertEqual((q["period"], round(q["revenue_cr"]), q["rev_yoy_pct"], q["eps"]), ("Q2 FY27", 332861, 28.6, 18.88))
        self.assertEqual(len(f["quarters"]), 8)
        self.assertEqual(f["balance_sheet"]["as_of"], "2026-09-30")

    def test_shareholding(self):
        s = F.fundamentals("RELIANCE.NS")["shareholding"]
        self.assertEqual([s[k] for k in ("as_of", "promoter", "fii", "dii", "mf", "insurance", "retail", "holders")],
                         ["2026-09-30", 50.44, 16.67, 21.72, 10.31, 9.47, 7.24, 5072457])
        self.assertEqual((s["pledged_pct"], s["previous_as_of"]), (0.0, "2026-06-30"))
        self.assertEqual((s["qoq"]["promoter"], s["qoq"]["fii"], s["qoq"]["dii"], s["qoq"]["mf"]), (-0.04, -0.53, 0.53, 0.2))
        self.assertEqual(s["history"][0]["fii"], 16.67)
        self.assertNotIn("fii", s["history"][2])                     # older quarters: promoter / public only
        self.assertIn("50.48% (as on June 30, 2026) to 50.44%", s["remarks"])
        self.assertEqual(self.router.urls("corporate-pledgedata"), [])   # the SHP flag says nothing is pledged

    def test_score_reasons_links_and_honesty(self):
        f = F.fundamentals("RELIANCE.NS")
        self.assertEqual((f["score"], f["coverage"], f["label"]), (70, {"points": 100, "of": 100}, "Good"))
        self.assertEqual(sum(p["max"] for p in f["pillars"].values()), 100)
        self.assertIn("P/E 22.3 (₹1,351.00 / EPS of the last 4 quarters ₹60.68) vs NIFTY OIL & GAS P/E 9.8 (2.26 x).",
                      f["reasons"])
        self.assertTrue(any(r.startswith("ROE 8.7%: profit of the last 4 quarters ₹82,110 crore / equity ₹9,44,404 crore")
                            for r in f["reasons"]))
        self.assertEqual(f["links"][0]["label"], "Q2 FY27 results (XBRL, consolidated)")
        self.assertTrue(f["links"][0]["url"].startswith("https://nsearchives.nseindia.in/corporate/ixbrl/"))
        self.assertTrue(any(l["url"].endswith("SHP_1742991_21102026042504_WEB.xml") for l in f["links"]))
        self.assertIn("do not change the odds", f["note"])
        text = json.dumps(f, ensure_ascii=False)                      # JSON-safe, rupees, no em dash, no $
        self.assertNotIn("$", text)
        self.assertNotIn(chr(0x2014), text)

    def test_requests(self):
        F.fundamentals("RELIANCE.NS")
        api = [(u, s) for u, s in self.router.calls if "/api/" in u]
        files = [(u, s) for u, s in self.router.calls if "nsearchives" in u or "archives.nseindia.com" in u]
        self.assertTrue(api and all(s for _u, s in api))             # NSE API: cookie session
        self.assertTrue(files and not any(s for _u, s in files))      # archives: none
        self.assertFalse([u for u, _s in self.router.calls if "moneycontrol" in u or "yahoo" in u])
        results = [u for u in self.router.urls("/corporate/xbrl/") if "/SHP_" not in u]
        self.assertEqual(len(results), 8)                              # 8 quarters, no standalone for RELIANCE
        self.assertEqual(len(self.router.urls("/corporate/xbrl/SHP_")), 2)

    def test_warm_call_is_offline_and_ttls(self):
        F.fundamentals("RELIANCE.NS")
        self.route()
        f = F.fundamentals("RELIANCE.NS")
        self.assertEqual(self.router.calls, [])                       # everything from the disk cache
        self.assertEqual(f["score"], 70)
        # a day later: the shareholding master, corporate actions and index P/E refresh; XBRL never does
        old = time.time() - 2 * 86400
        for path in glob.glob(os.path.join(self.cache, "http", "**", "*"), recursive=True):
            if os.path.isfile(path):
                os.utime(path, (old, old))
        self.route()
        F.fundamentals("RELIANCE.NS")
        urls = [u for u, _s in self.router.calls]
        self.assertTrue(any("corporate-share-holdings-master" in u for u in urls))
        self.assertTrue(any("integrated-filing-results" in u for u in urls))   # lists: 6 hours
        self.assertTrue(any("allIndices" in u for u in urls))
        self.assertFalse(any("/corporate/xbrl/" in u for u in urls))             # results and SHP XBRL: forever


class Tcs(Offline):
    def test_tcs_full(self):
        f = F.fundamentals("TCS.NS")
        v, s = f["valuation"], f["shareholding"]
        self.assertEqual((f["score"], f["coverage"]["points"]), (80, 100))
        self.assertEqual((v["eps_ttm"], v["pe"], v["sector_index"], v["sector_pe"]), (142.64, 17.25, "NIFTY IT", 19.36))
        self.assertEqual((v["dividend_ps_12m"], v["special_dividend_ps_12m"], v["div_yield_pct"]), (66.0, 46.0, 2.68))
        self.assertEqual((s["promoter"], s["fii"], s["dii"], s["mf"], s["qoq"]["fii"], s["qoq"]["dii"]),
                         (71.77, 9.01, 13.57, 5.65, -0.05, 0.1))
        self.assertEqual(f["pillars"]["ownership"]["points"], 8)
        self.assertEqual(self.router.urls("_1734606_"), [])            # no lending segment: no standalone download


class LenderInside(Offline):
    def test_m_and_m_standalone_leverage_and_eps_gap(self):
        f = F.fundamentals("M&M.NS")
        self.assertEqual((f["score"], f["coverage"]["points"]), (89, 100))
        lev = {i["item"]: i for i in f["rubric"]}
        self.assertEqual((lev["leverage"]["points"], lev["cfo"]["points"], lev["interest_cover"]["points"]), (10, 8, 5))
        self.assertIn("standalone filing", lev["leverage"]["reason"])
        self.assertTrue(any("lending arm (segment \"Financial Services\")" in w for w in f["warnings"]))
        self.assertEqual(f["valuation"]["de"], 1.53)                    # the group's, shown as filed
        self.assertEqual(f["valuation"]["de_standalone"], 0.01)
        e = f["eps"]
        self.assertEqual((e["ttm"], e["filed_sum"], e["gap_pct"], e["flag"]), (155.88, 172.66, 10.8, True))
        self.assertTrue(any("112.27 crore shares against 124.35 crore" in w for w in f["warnings"]))
        self.assertEqual(f["shareholding"]["pledged_pct"], 0.73)          # from NSE's pledge data
        self.assertEqual(f["shareholding"]["pledge_source"], "NSE pledge disclosure (SAST Regulation 31)")
        self.assertEqual(len(self.router.urls("corporate-pledgedata")), 1)
        self.assertEqual(f["sector"]["index"], "NIFTY AUTO")
        self.assertEqual(self.router.urls("symbol=M%26M")[0].split("symbol=")[1][:5], "M%26M")   # & encoded

    def test_m_and_m_without_the_standalone_filing(self):
        self.route(missing=("_1753613_",))
        f = F.fundamentals("M&M.NS")
        lev = {i["item"]: i for i in f["rubric"]}
        self.assertEqual(lev["leverage"]["points"], 2)                   # the group, lending arm included
        self.assertNotIn("standalone", lev["leverage"]["reason"])
        self.assertTrue(any("standalone filing could not be read" in w for w in f["warnings"]))

    def test_bajaj_auto(self):
        f = F.fundamentals("BAJAJ-AUTO.NS")
        self.assertEqual((f["score"], f["coverage"]["points"]), (92, 100))
        self.assertTrue(any("segment \"Financing\"" in w for w in f["warnings"]))
        self.assertEqual((f["shareholding"]["pledged_pct"], f["shareholding"]["qoq"]["promoter"]), (0.89, 0.94))


class Bank(Offline):
    def test_hdfcbank(self):
        f = F.fundamentals("HDFCBANK.NS")
        self.assertEqual((f["kind"], f["score"], f["coverage"]["points"]), ("bank", 70, 93))
        b = f["bank"]
        self.assertEqual((b["gnpa_pct"], b["nnpa_pct"], b["cet1_pct"]), (1.11, 0.37, 18.87))
        items = {i["item"]: i for i in f["rubric"]}
        self.assertEqual([items[k]["points"] for k in ("gnpa", "nnpa", "credit_cost", "cet1", "roe", "roa")],
                         [8, 5, 5, 5, 2, 3])
        self.assertIn("NIFTY BANK P/B 1.88", items["relative"]["reason"])
        self.assertIsNone(items["promoter_change"]["points"])           # no promoter group
        self.assertIn("No promoter group", items["promoter_change"]["reason"])
        v = f["valuation"]
        self.assertEqual((v["eps_ttm"], v["bvps"], v["de"], v["sector_index"]), (51.95, 391.39, None, "NIFTY BANK"))
        self.assertTrue(f["eps"].get("note") is None and not f["eps"]["flag"])   # last 4 are after the bonus
        self.assertEqual(f["quarters"][0]["operating_basis"], "operating profit before provisions")
        self.assertEqual(len(self.router.urls("_1740912_")), 1)          # the standalone quarter, read once

    def test_bank_without_its_standalone_filing(self):
        self.route(missing=("_1740912_",))
        f = F.fundamentals("HDFCBANK.NS")
        items = {i["item"]: i for i in f["rubric"]}
        self.assertTrue(all(items[k]["points"] is None for k in ("gnpa", "nnpa", "credit_cost", "cet1")))
        self.assertTrue(any("standalone filing" in w and "left out" in w for w in f["warnings"]))
        self.assertEqual(f["coverage"]["points"], 70)


class MidAndSmall(Offline):
    def test_dixon_filed_eps_gap(self):
        f = F.fundamentals("DIXON.NS", price=13390.0)
        v, e = f["valuation"], f["eps"]
        self.assertEqual((e["filed_sum"], e["flag"], e["gap_pct"]), (286.67, True, 13.1))
        self.assertAlmostEqual(e["ttm"], 253.4, delta=0.2)
        self.assertAlmostEqual(v["pe"], 52.85, delta=0.1)
        self.assertEqual((v["sector_index"], v["sector_pe"], v["price_provider"]), ("NIFTY CONSUMER DURABLES", 59.26, "given"))
        self.assertTrue(any("minority interest" in w for w in f["warnings"]))
        self.assertEqual((f["score"], f["coverage"]["points"]), (65, 100))

    def test_sula_outside_the_index_lists(self):
        f = F.fundamentals("SULA.NS", price=138.64)
        v = f["valuation"]
        self.assertEqual((v["eps_ttm"], v["mcap_cr"], v["div_yield_pct"]), (3.18, 1171, 1.44))
        self.assertAlmostEqual(v["pe"], 43.6, delta=0.05)
        self.assertEqual((f["sector"]["index"], f["sector"]["basis"]), ("NIFTY MICROCAP 250", "size index"))
        self.assertIsNone(f["industry"])
        self.assertTrue(any("NIFTY MICROCAP 250, the nearest size index" in w for w in f["warnings"]))
        self.assertEqual((f["score"], f["label"]), (43, "Weak"))
        self.assertEqual(f["shareholding"]["retail"], 44.38)


class FailSoft(Offline):
    def test_nothing_answers(self):
        self.route(missing=("http",))
        f = F.fundamentals("RELIANCE.NS", price=1351.0)
        self.assertFalse(f["available"])
        self.assertIn("could not be read", f["reason"])
        self.assertEqual((f["score"], f["coverage"]["points"]), (None, 0))
        json.dumps(f)

    def test_results_down_shareholding_up(self):
        self.route(missing=("integrated-filing-results",))
        f = F.fundamentals("RELIANCE.NS")
        self.assertTrue(f["available"])
        self.assertIsNone(f["score"])                                   # 10 points of coverage: no score
        self.assertEqual(f["shareholding"]["promoter"], 50.44)
        self.assertTrue(f["reason"].startswith("error"))
        self.assertTrue(any("Results filings could not be read" in w for w in f["warnings"]))

    def test_shareholding_down(self):
        self.route(missing=("share-holdings-master",))
        f = F.fundamentals("TCS.NS")
        self.assertTrue(f["available"])
        self.assertFalse(f["shareholding"]["available"])
        self.assertIn("could not be read", f["shareholding"]["reason"])
        self.assertEqual((f["score"], f["coverage"]["points"]), (80, 90))   # the method doc's TCS again
        self.assertEqual(f["eps"]["shares_source"], "paid-up capital / face value (Q2 FY27)")

    def test_sector_falls_back_to_the_archive_file(self):
        csv_text = ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,"
                    "Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield\n"
                    "Nifty IT,23-11-2026,1,1,1,1,0,0,0,0,19.36,5.54,3.62\n")
        router = Router(missing=("allIndices",))
        base = router.__call__

        def fetch(url, session=None, **kw):
            if "ind_close_all_23112026.csv" in url:
                return csv_text.encode("utf-8")
            return base(url, session=session, **kw)
        net.fetch = fetch
        f = F.fundamentals("TCS.NS")
        self.assertEqual((f["sector"]["index"], f["sector"]["pe"]), ("NIFTY IT", 19.36))
        self.assertEqual(f["sector"]["source"], "NSE ind_close_all 2026-11-23")

    def test_bad_symbol_and_unlisted(self):
        f = F.fundamentals("RELIANCE.BO")
        self.assertFalse(f["available"])
        self.assertIn("BSE", f["reason"])
        f = F.fundamentals("ZZZZNOTLISTED.NS", price=10.0)
        self.assertFalse(f["available"])

    def test_timeout_returns_what_arrived(self):
        self.route(slow={"allIndices": 4})
        t = time.time()
        f = F.fundamentals("TCS.NS", timeout=2)
        self.assertLess(time.time() - t, 3.5)
        self.assertTrue(f["available"])
        self.assertIn("no answer within 2 s", f["parts"]["sector"])
        self.assertIsNone(f["sector"]["index"])

    def test_never_raises(self):
        orig = F._fundamentals

        def boom(*a, **kw):
            raise RuntimeError("unexpected")
        F._fundamentals = boom
        try:
            f = F.fundamentals("TCS.NS")
        finally:
            F._fundamentals = orig
        self.assertFalse(f["available"])
        self.assertIn("unexpected", f["reason"])


class Shareholding(Offline):
    def test_public_function(self):
        s = F.shareholding("DIXON.NS")
        self.assertEqual((s["as_of"], s["promoter"], s["fii"], s["dii"], s["mf"]), ("2026-09-30", 28.5, 18.96, 28.71, 19.26))
        self.assertEqual((s["qoq"]["fii"], s["qoq"]["mf"]), (1.09, -0.79))
        self.assertEqual(len(s["history"]), 8)

    def test_one_quarter_only(self):
        s = F.shareholding("TCS.NS", quarters=1)
        self.assertEqual(s["fii"], 9.01)
        self.assertNotIn("fii", s["qoq"])                                # no second split to compare
        self.assertEqual(s["qoq"]["promoter"], 0.0)                     # from the master list


@unittest.skipUnless(LIVE, "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live_four_stocks(self):
        cache = tempfile.mkdtemp(prefix="fund-live-")
        saved = {k: os.environ.pop(k, None) for k in ("NSETRADER_NOW", "NSETRADER_FIXTURES")}
        os.environ["NSETRADER_CACHE"] = cache
        try:
            for sym in ("RELIANCE.NS", "M&M.NS", "HDFCBANK.NS", "SULA.NS"):
                t = time.time()
                cold = F.fundamentals(sym)
                t_cold = time.time() - t
                t = time.time()
                warm = F.fundamentals(sym)
                t_warm = time.time() - t
                self.assertTrue(cold["available"], "%s: %s" % (sym, cold.get("reason")))
                self.assertIsNotNone(cold["score"], sym)
                self.assertTrue(cold["shareholding"]["available"], sym)
                self.assertGreater(cold["valuation"]["pe"] or 0, 0, sym)
                self.assertEqual(cold["score"], warm["score"])
                self.assertLess(t_warm, 10, sym)
                print("\n%s cold %.1f s, warm %.1f s, score %s" % (sym, t_cold, t_warm, cold["score"]))
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
            os.environ.pop("NSETRADER_CACHE", None)
            shutil.rmtree(cache, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
