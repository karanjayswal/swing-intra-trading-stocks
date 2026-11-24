"""trader-analyst on NSE: quarterly results from NSE's XBRL filings (Integrated Filing - Financials).

Offline on real captures in tests/fixtures/skills/trader-analyst (README.md there: captured 24-Nov-2026
with `facts.py TCS.NS M&M.NS HDFCBANK.NS BAJAJ-AUTO.NS --capture <dir>` and
`facts.py TCS.NS --standalone --quarters 4 --capture <dir>`): the NSE filing lists (if-, fr-), every
quarter's XBRL (xbrl/*.xml.gz), the results announcements (ann-) and the event calendar (events-).
Live check (network): NSETRADER_LIVE=1 python3 -m unittest tests.skills.test_analyst
"""

import gzip
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, ".claude", "skills", "trader-analyst")
DIR = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-analyst")

_ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None


def setUpModule():
    global _cache_dir
    for k in _ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="analyst-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir
    os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"


def tearDownModule():
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_cache_dir, ignore_errors=True)


def _load():
    spec = importlib.util.spec_from_file_location("trader_analyst_nse", os.path.join(SKILL, "facts.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


facts = _load()
from nsetrader import net  # noqa: E402

CR = 1e7


def offline():
    return facts.Fetcher(offline=DIR)


def company(sym, **kw):
    return facts.company(offline(), sym, **kw)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = facts.main(args)
    return code, out.getvalue(), err.getvalue()


def xbrl(name):
    with gzip.open(os.path.join(DIR, "xbrl", name + ".gz"), "rb") as fh:
        return fh.read()


class Xbrl(unittest.TestCase):
    def test_integrated_filing_quarter(self):
        q = facts.parse_xbrl(xbrl("INTEGRATED_FILING_INDAS_1734607_08102026100810_WEB.xml"))
        self.assertEqual((q["start"], q["end"], q["basis"], q["symbol"]), ("2026-07-01", "2026-09-30", "consolidated", "TCS"))
        self.assertEqual(q["rounding"], "Crores")
        self.assertEqual(q["values"]["RevenueFromOperations"], 731880000000.0)
        n = facts.quarter_numbers(q)
        self.assertEqual(n["net_income"], 138840000000.0)          # attributable to owners of the parent
        self.assertEqual(n["eps_diluted"], 38.37)
        self.assertFalse(n["bank"])
        self.assertEqual(n["operating_basis"], "EBITDA (excluding other income)")

    def test_legacy_filing_reads_the_quarter_not_the_nine_months(self):
        # pre-2025 files label the year-to-date context with the quarter's own dates
        q = facts.parse_xbrl(xbrl("INDAS_117182_1341298_09012025093940.xml"))
        self.assertEqual((q["start"], q["end"]), ("2024-10-01", "2024-12-31"))
        self.assertEqual(round(q["values"]["RevenueFromOperations"] / CR), 63973)   # TCS Q3 FY25, not 9 months

    def test_bank_filing(self):
        q = facts.parse_xbrl(xbrl("INTEGRATED_FILING_BANKING_1740913_17102026054812_WEB.xml"))
        n = facts.quarter_numbers(q)
        self.assertTrue(n["bank"])
        self.assertEqual(n["concepts"]["revenue"], "Income")
        self.assertEqual(round(n["revenue"] / CR), 129359)
        self.assertEqual(n["operating_basis"], "operating profit before provisions")
        self.assertEqual(n["eps_diluted"], 13.41)
        self.assertEqual(round(n["net_interest_income"] / CR), round((951316300000 - 506674300000) / CR))

    def test_bad_xbrl(self):
        with self.assertRaises(facts.FactsError):
            facts.parse_xbrl(b"not xml")
        with self.assertRaises(facts.FactsError):
            facts.parse_xbrl(b"<xbrl xmlns='http://www.xbrl.org/2003/instance'></xbrl>")

    def test_fiscal_labels_are_indian_fy(self):
        self.assertEqual(facts.fiscal_label("2026-09-30"), "Q2 FY27")
        self.assertEqual(facts.fiscal_label("2026-12-31"), "Q3 FY27")
        self.assertEqual(facts.fiscal_label("2027-03-31"), "Q4 FY27")
        self.assertEqual(facts.fiscal_label("2026-06-30"), "Q1 FY27")


class Tcs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result, cls.filings, cls.isin = company("TCS.NS", quarters=8)

    def test_latest_quarter(self):
        q = self.result["rows"][0]
        self.assertEqual((q["end"], q["fiscal"], q["basis"]), ("2026-09-30", "Q2 FY27", "consolidated"))
        self.assertEqual(round(q["revenue"] / CR), 73188)
        self.assertEqual(q["revenue_yoy"], 11.2)                   # vs 65,799 crore in Q2 FY26
        self.assertEqual(round(q["net_income"] / CR), 13884)
        self.assertEqual((q["eps_diluted"], q["eps_yoy"]), (38.37, 15.0))
        self.assertEqual((q["operating_margin"], q["pbt_margin"], q["net_margin"]), (25.7, 25.5, 19.0))
        self.assertIsNone(q["gross_margin"])                       # Indian results have no gross profit
        self.assertFalse(q["derived"])
        self.assertTrue(q["eps_comparable"])

    def test_quarters_and_year_earlier_from_the_older_filings(self):
        rows = self.result["rows"]
        self.assertEqual([r["fiscal"] for r in rows], ["Q2 FY27", "Q1 FY27", "Q4 FY26", "Q3 FY26", "Q2 FY26",
                                                       "Q1 FY26", "Q4 FY25", "Q3 FY25"])
        q3 = next(r for r in rows if r["fiscal"] == "Q3 FY26")
        self.assertEqual(q3["revenue_yoy"], 4.9)                   # vs Q3 FY25 from a pre-2025 filing
        self.assertEqual(q3["form"], "Integrated Filing- Financials")
        self.assertEqual(rows[-1]["form"], "Financial Results")

    def test_trailing_twelve_months(self):
        t = self.result["ttm"]
        self.assertEqual(round(t["revenue"] / CR), 283248)
        self.assertEqual(round(t["net_income"] / CR), 51608)
        self.assertEqual(t["eps_diluted"], 142.64)

    def test_what_changed_in_words(self):
        lines = facts.changes(self.result)
        self.assertEqual(lines[0], "Quarter ending 2026-09-30 (Q2 FY27, consolidated): revenue ₹73,188 crore "
                                   "(+11.2% vs a year earlier), net profit ₹13,884 crore (+15.0%), diluted EPS "
                                   "₹38.37 (+15.0%).")
        self.assertTrue(any(l.startswith("EBITDA margin 25.7%") for l in lines))
        self.assertTrue(any("seasonal" in l for l in lines))

    def test_filings_and_announcement(self):
        rep, ann = self.filings["report"], self.filings["earnings_8k"]
        self.assertEqual((rep["period"], rep["filed"], rep["audited"]), ("2026-09-30", "2026-10-08 22:07", "Audited"))
        self.assertTrue(rep["url"].startswith("https://nsearchives.nseindia.in/corporate/ixbrl/"))
        self.assertEqual((ann["form"], ann["filed"]), ("Outcome of Board Meeting", "2026-10-08 15:40"))
        self.assertTrue(ann["exhibit"].endswith("PressReleaseletter.pdf"))
        self.assertIsNone(self.filings["next_results"])            # no results meeting announced yet
        self.assertEqual(self.isin, "INE467B01029")

    def test_standalone(self):
        r, _, _ = company("TCS.NS", quarters=4, basis="standalone", want_filings=False)
        self.assertEqual(r["basis"], "standalone")
        self.assertEqual(round(r["rows"][0]["revenue"] / CR), 60441)
        self.assertEqual(r["rows"][0]["eps_diluted"], 38.98)


class OtherCompanies(unittest.TestCase):
    def test_m_and_m_round_trip(self):
        r, f, _ = company("M&M.NS")
        q = r["rows"][0]
        self.assertEqual(r["entity"], "Mahindra & Mahindra Ltd.")
        self.assertEqual((round(q["revenue"] / CR), q["revenue_yoy"], q["eps_diluted"]), (57553, 24.8, 40.9))
        self.assertTrue(f["earnings_8k"]["url"].startswith("https://nsearchives.nseindia.in/corporate/"))

    def test_bank_and_a_bonus_issue(self):
        r, _, _ = company("HDFCBANK.NS")
        rows = {x["fiscal"]: x for x in r["rows"]}
        self.assertTrue(rows["Q2 FY27"]["bank"])
        self.assertEqual(rows["Q2 FY27"]["eps_yoy"], 5.5)
        self.assertTrue(rows["Q2 FY27"]["eps_comparable"])
        # 1:1 bonus (ex 26-Aug-2025): EPS halved, profit did not
        self.assertEqual(rows["Q1 FY27"]["share_change"], 2.0)
        self.assertFalse(rows["Q1 FY27"]["eps_comparable"])
        self.assertEqual(r["ttm"]["eps_diluted"], 51.88)           # the last four are all after the bonus
        r["rows"] = r["rows"][1:]
        self.assertTrue(any("not comparable with a year earlier" in l for l in facts.changes(r)))

    def test_bajaj_auto_hyphen_and_net_above_pbt(self):
        r, _, _ = company("BAJAJ-AUTO.NS")
        self.assertEqual(r["rows"][0]["eps_diluted"], 124.3)
        q4 = next(x for x in r["rows"] if x["fiscal"] == "Q4 FY26")
        self.assertGreater(q4["net_income"], q4["pbt"])
        r["rows"] = [x for x in r["rows"] if x["end"] <= q4["end"]]
        self.assertTrue(any("above profit before tax" in l for l in facts.changes(r)))

    def test_ttm_eps_is_dropped_across_a_share_count_change(self):
        r, _, _ = company("HDFCBANK.NS", quarters=6)
        quarters = {}
        # rebuild without the two newest quarters, so the last four include the pre-bonus Q1 FY26
        f = offline()
        lists = facts.filings_from_lists(f.json("", "if-HDFCBANK.json"), f.json("", "fr-HDFCBANK.json"))
        _, chosen = facts.choose(lists, None, wanted=10)
        for f in chosen[2:]:
            p = facts.parse_xbrl(offline().get(f["xbrl"], facts.xbrl_name(f["xbrl"])))
            quarters[p["end"]] = {"parsed": p, "filing": f, "numbers": facts.quarter_numbers(p)}
        res = facts.analyse(quarters, rows_wanted=4)
        self.assertNotIn("eps_diluted", res["ttm"])
        self.assertIn("share count changed", res["ttm"]["eps_note"])


class Notes(unittest.TestCase):
    def test_results_due_dates(self):
        result = {"rows": [{"end": "2026-09-30"}]}
        self.assertIsNone(facts.due_note(result, facts._dt.date(2027, 2, 14)))
        self.assertIn("2026-12-31 were due by 2027-02-14", facts.due_note(result, facts._dt.date(2027, 2, 15)))
        march = {"rows": [{"end": "2026-12-31"}]}                  # the March quarter gets 60 days
        self.assertIn("2027-03-31 were due by 2027-05-30", facts.due_note(march, facts._dt.date(2027, 6, 1)))

    def test_next_results_meeting_from_the_event_calendar(self):
        d = tempfile.mkdtemp()
        try:
            with open(os.path.join(d, "events-TCS.json"), "w") as fh:
                json.dump([{"date": "2026-11-20", "type": "board_meeting", "purpose": "Financial Results"},
                           {"date": "2027-01-08", "type": "corporate_action", "purpose": "Dividend"},
                           {"date": "2027-01-09", "type": "board_meeting", "purpose": "Financial Results/Dividend",
                            "source": "NSE event calendar"}], fh)
            nxt = facts.next_results_meeting(facts.Fetcher(offline=d), "TCS.NS", "TCS")
        finally:
            shutil.rmtree(d)
        self.assertEqual(nxt, {"date": "2027-01-09", "purpose": "Financial Results/Dividend",
                               "source": "NSE event calendar"})

    def test_one_offs_are_flagged(self):
        row = {"end": "2026-09-30", "fiscal": "Q2 FY27", "basis": "consolidated", "derived": False, "bank": False,
               "revenue": 100.0 * CR, "net_income": 30.0 * CR, "pbt": 40.0 * CR, "operating_income": 30.0 * CR,
               "exceptional": -5.0 * CR, "other_income": 12.0 * CR, "eps_diluted": 1.0, "revenue_yoy": 1.0,
               "net_income_yoy": 1.0, "eps_yoy": 1.0, "operating_margin": 30.0, "pbt_margin": 40.0,
               "net_margin": 30.0, "share_change": None}
        lines = facts.changes({"rows": [row]})
        self.assertTrue(any("Exceptional items of ₹-5 crore" in l for l in lines))
        self.assertTrue(any("Other income" in l and "30% of profit before tax" in l for l in lines))


class Cli(unittest.TestCase):
    def test_table_and_metrics_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trader", "metrics.json")
            code, out, err = run(["TCS.NS", "M&M.NS", "--offline", DIR, "--metrics", path])
            self.assertEqual(code, 0, err)
            with open(path) as fh:
                doc = json.load(fh)
        self.assertIn("Tata Consultancy Services Ltd. (TCS.NS), consolidated results. ₹ crore except EPS", out)
        self.assertIn("2026-09-30  Q2 FY27       73,188   +11.2%   25.7%   25.5%   19.0%     13,884    38.37  +15.0%", out)
        self.assertIn("Last 4 quarters: revenue ₹2,83,248 crore, net profit ₹51,608 crore, diluted EPS ₹142.64.", out)
        self.assertIn("Not investment advice", out)
        self.assertIn("wrote", out)
        self.assertNotIn("$", out)
        self.assertNotIn(chr(0x2014), out)
        rows = {r["ticker"]: r for r in doc["companies"]}
        self.assertEqual(sorted(rows), ["M&M.NS", "TCS.NS"])
        self.assertEqual((doc["currency"], doc["as_of"]), ("INR", "2026-11-24"))
        t = rows["TCS.NS"]
        self.assertEqual((t["eps_ttm"], t["revenue_growth_yoy"], t["period_end"]), (142.64, 11.2, "2026-09-30"))
        for k in ("ticker", "name", "cik", "period_end", "revenue_ttm", "net_income_ttm", "eps_ttm",
                  "revenue_growth_yoy", "eps_growth_yoy", "net_income_growth_yoy", "gross_margin",
                  "operating_margin", "net_margin", "source"):
            self.assertIn(k, t)
        self.assertEqual((t["currency"], t["exchange"], t["basis"]), ("INR", "NSE", "consolidated"))

    def test_bank_table(self):
        code, out, err = run(["HDFCBANK.NS", "--offline", DIR, "--no-filings"])
        self.assertEqual(code, 0, err)
        self.assertIn("income  rev yoy    PPOP", out)
        self.assertIn("shares x2.00", out)
        self.assertIn("A bank files a different statement", out)

    def test_json_output(self):
        code, out, err = run(["TCS.NS", "--offline", DIR, "--json", "--quarters", "4"])
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertEqual(len(doc[0]["result"]["rows"]), 4)
        self.assertEqual(doc[0]["result"]["concepts"]["revenue"], ["RevenueFromOperations"])
        self.assertEqual(doc[0]["ticker"], "TCS.NS")
        self.assertEqual(doc[0]["filings"]["report"]["period"], "2026-09-30")

    def test_not_on_nse_bse_and_cik(self):
        d = tempfile.mkdtemp()
        try:
            with open(os.path.join(d, "if-AAPL.json"), "w") as fh:
                json.dump({"data": [], "size": 20, "page": -1, "totalCount": 0}, fh)
            with open(os.path.join(d, "fr-AAPL.json"), "w") as fh:
                json.dump([], fh)
            code, _, err = run(["AAPL", "--offline", d])
        finally:
            shutil.rmtree(d)
        self.assertEqual(code, 2)
        self.assertIn("facts: AAPL.NS: NSE has no quarterly results for AAPL", err)
        self.assertIn("SEC", err)
        code, _, err = run(["RELIANCE.BO", "--offline", DIR])
        self.assertEqual(code, 2)
        self.assertIn("BSE", err)
        code, _, err = run(["--cik", "320193"])
        self.assertEqual(code, 2)
        self.assertIn("NSE symbol", err)
        code, out, err = run(["TCS.NS", "ZZZZ.NS", "--offline", DIR, "--no-filings"])
        self.assertEqual(code, 1)                                    # one worked, one failed

    def test_now_flag_does_not_leak(self):
        before = os.environ.get("NSETRADER_NOW")
        run(["TCS.NS", "--offline", DIR, "--now", "2027-03-01 10:00", "--no-filings"])
        self.assertEqual(os.environ.get("NSETRADER_NOW"), before)

    def test_no_sec_code_left(self):
        with open(os.path.join(SKILL, "facts.py"), encoding="utf-8") as fh:
            src = fh.read()
        for word in ("data.sec.gov", "company_tickers", "us-gaap", "User-Agent with your name"):
            self.assertNotIn(word, src, word)


class Network(unittest.TestCase):
    """Online, NSE API calls use the cookie session; XBRL files on nsearchives do not."""

    def setUp(self):
        self.real = net.fetch
        self.calls = []

    def tearDown(self):
        net.fetch = self.real

    def test_requests(self):
        def fake(url, session=None, **kw):
            self.calls.append((url, session is not None))
            name = None
            if "integrated-filing-results" in url:
                name = "if-M&M.json"
            elif "corporates-financial-results" in url:
                name = "fr-M&M.json"
            elif "corporate-announcements" in url:
                name = "ann-M&M.json"
            if name:
                with open(os.path.join(DIR, name), "rb") as fh:
                    return fh.read()
            return xbrl(os.path.basename(url))
        net.fetch = fake
        r, f, _ = facts.company(facts.Fetcher(pause=0), "M&M.NS", quarters=2, want_filings=True)
        self.assertEqual(round(r["rows"][0]["revenue"] / CR), 57553)
        api = [(u, s) for u, s in self.calls if "/api/" in u]
        files = [(u, s) for u, s in self.calls if "nsearchives" in u]
        self.assertTrue(api[0][0].endswith("integrated-filing-results?index=equities&symbol=M%26M"
                                           "&type=Integrated%20Filing-%20Financials"))
        self.assertTrue(all(s for _, s in api))
        self.assertTrue(files and not any(s for _, s in files))
        self.assertEqual(len(files), 6)                              # 2 rows + 4 for the year-earlier quarters


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live_tcs(self):
        os.environ.pop("NSETRADER_NOW", None)
        try:
            r, _, _ = facts.company(facts.Fetcher(), "TCS.NS", quarters=2, want_filings=False)
        finally:
            os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"
        self.assertTrue(r["rows"][0]["revenue"] > 0)


if __name__ == "__main__":
    unittest.main()
