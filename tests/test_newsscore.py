"""nsetrader.newsscore: lexicon sentiment, NSE filing categories, company matching, stories, the news pillar.

Offline on real captures: tests/fixtures/stock/news-labels.json (the research's 273 hand-labelled headlines,
docs/research/stock-analysis-method.md §3.7), tests/fixtures/skills/trader-news/ (Google News India RSS and NSE
announcements captured 24-Nov-2026; results/ holds the TCS and M&M Q2 FY27 results days) and
tests/fixtures/stock/ (google-news/, nse-corporate/). The network is a stub that serves those files; the clock
is pinned with NSETRADER_NOW. Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_newsscore
"""

import datetime
import json
import os
import shutil
import tempfile
import unittest
import urllib.parse

from nsetrader import net, newsfeed, newsscore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEWS = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-news")
STOCK = os.path.join(ROOT, "tests", "fixtures", "stock")
ETNEWS = os.path.join(ROOT, "tests", "fixtures", "news")
UTC = datetime.timezone.utc
NAMES = {"Reliance Industries": "RELIANCE", "Tata Consultancy Services": "TCS", "Mahindra & Mahindra": "M&M",
         "Bajaj Auto": "BAJAJ-AUTO"}
EMPTY_RSS = b"<?xml version='1.0'?><rss><channel><title>none</title></channel></rss>"


def raw(*parts):
    with open(os.path.join(*parts), "rb") as fh:
        return fh.read()


class FakeNet(object):
    """Stands in for nsetrader.net.fetch: serves fixture files by URL, records every URL asked for."""

    def __init__(self, nse_dir=NEWS, google=None, events=b"[]", fail=()):
        self.urls = []
        self.nse_dir = nse_dir
        self.google = google
        self.events = events
        self.fail = fail

    def __call__(self, url, session=None, **kw):
        self.urls.append(url)
        for frag, exc in self.fail:
            if frag in url:
                raise exc
        u = urllib.parse.unquote_plus(url)
        if "news.google.com" in url:
            if self.google is not None:
                return self.google
            for name, code in NAMES.items():
                if '"%s"' % name in u:
                    if "site:economictimes.indiatimes.com" in u:      # the ET site search (since 2026-12-01)
                        return raw(ETNEWS, "gn-et-%s.xml" % code)
                    return raw(NEWS, "google-%s.xml" % code)
            return EMPTY_RSS
        if "economictimes.indiatimes.com" in url:                         # ET section feeds
            for feed, (path, _) in newsfeed.FEEDS.items():
                if url.endswith(path):
                    p = os.path.join(ETNEWS, "et-%s.xml" % feed)
                    return raw(p) if os.path.exists(p) else EMPTY_RSS
        if "corporate-announcements" in url:
            code = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["symbol"][0]
            p = os.path.join(self.nse_dir, "nse-%s.json" % code)
            return raw(p) if os.path.exists(p) else b"[]"
        if "event-calendar" in url:
            return self.events
        if "corporate-board-meetings" in url or "corporates-corporateActions" in url:
            return b"[]"
        raise net.NetError("no fixture for %s" % url, status=404, url=url)


class Base(unittest.TestCase):
    NOW = "2026-11-24 10:00"

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("NSETRADER_NOW", "NSETRADER_CACHE", "NSETRADER_FIXTURES",
                                                      "NSETRADER_PROVIDERS", "NSETRADER_GEMINI")}
        os.environ["NSETRADER_GEMINI"] = "0"          # deterministic offline: the lexicon only
        self.cache = tempfile.mkdtemp(prefix="newsscore-")
        os.environ["NSETRADER_CACHE"] = self.cache
        os.environ["NSETRADER_NOW"] = self.NOW
        os.environ.pop("NSETRADER_FIXTURES", None)
        self.real_fetch = net.fetch

    def tearDown(self):
        net.fetch = self.real_fetch
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.cache, ignore_errors=True)

    def stub(self, **kw):
        fake = FakeNet(**kw)
        net.fetch = fake
        return fake


class HandLabelled(unittest.TestCase):
    """The research's validation (method doc §3.7): 83.3% on the held-out split, no opposite-sign error."""

    @classmethod
    def setUpClass(cls):
        from nsetrader import bigmoney
        with open(os.path.join(STOCK, "news-labels.json"), encoding="utf-8") as fh:
            cls.doc = json.load(fh)
        cls.pred = {}
        for r in cls.doc["items"]:
            calls = bigmoney.extract_calls(r["title"])
            bc = next((c["rating"] for c in calls if c["rating"] in ("buy", "hold", "sell")), None)
            cls.pred[r["id"]] = newsscore.score_headline(r["title"], company=r["company"], broker_call=bc)["label"]

    def stats(self, split):
        rows = [r for r in self.doc["items"] if r["label"] != "X" and (split is None or r["split"] == split)]
        ok = sum(1 for r in rows if self.pred[r["id"]] == r["label"])
        opposite = sum(1 for r in rows if {self.pred[r["id"]], r["label"]} == {"P", "N"})
        calls = [r for r in rows if self.pred[r["id"]] in "PN"]
        precision = sum(1 for r in calls if self.pred[r["id"]] == r["label"]) / float(len(calls))
        return len(rows), ok / float(len(rows)), opposite, precision

    def test_fixture_is_the_research_set(self):
        self.assertEqual(len(self.doc["items"]), 273)
        self.assertEqual(self.doc["counts"], {"P": 84, "N": 31, "U": 101, "X": 57})

    def test_held_out_accuracy(self):
        n, acc, opposite, precision = self.stats("test")
        self.assertEqual(n, 84)
        self.assertGreaterEqual(acc, 0.83)          # 70 of 84 = 83.3% (majority baseline 44%)
        self.assertEqual(opposite, 0)
        self.assertGreaterEqual(precision, 0.94)    # 94.6% of P/N calls right

    def test_dev_accuracy(self):
        n, acc, opposite, _ = self.stats("dev")
        self.assertEqual(n, 132)
        self.assertGreaterEqual(acc, 0.93)          # 124 of 132 = 93.9%
        self.assertEqual(opposite, 0)


class Headlines(unittest.TestCase):
    def label(self, text, company=None, broker=None):
        return newsscore.score_headline(text, company=company, broker_call=broker)

    def test_concessive_clauses(self):
        self.assertEqual(self.label("Vedanta Iron tumbles 5% despite Q2 loss reduction")["label"], "N")
        self.assertEqual(self.label("IREDA shares jump 7% despite 20% fall in one year", company="IREDA")["label"], "P")

    def test_profit_outweighs_revenue(self):
        r = self.label("Q2 results: Net profit declines 55%, revenue rises 75%")
        self.assertLess(r["score"], 0)
        self.assertEqual(r["label"], "N")

    def test_loss_narrows_and_turnaround(self):
        r = self.label("Company's loss narrows in Q2")
        self.assertIn(("loss narrows", 1.5), [(h["text"], h["weight"]) for h in r["hits"]])
        self.assertEqual(self.label("Firm turns profitable in September quarter")["label"], "P")

    def test_negation_flips_and_halves(self):
        r = self.label("Contractor fails to win order from NHAI")
        self.assertEqual(r["score"], -1.0)
        self.assertIn("(negated)", r["hits"][0]["why"])

    def test_hedges_are_unconfirmed(self):
        r = self.label("Bajaj Finance may launch Rs 11,700-crore QIP to fund growth; shares trade higher")
        self.assertTrue(r["unconfirmed"])

    def test_company_name_is_masked(self):
        self.assertEqual(self.label("HD Fire Protect lists on NSE SME", company="HD Fire Protect")["score"], 0)
        self.assertLess(self.label("HD Fire Protect lists on NSE SME")["score"], 0)    # "fire" without the mask

    def test_context_moves_are_old_news(self):
        r = self.label("Stock down 19% YTD as investors wait")
        self.assertIn(("context move (old news)", 0), [(h["why"], h["weight"]) for h in r["hits"]])

    def test_broker_hook(self):
        r = self.label("Buy Mahindra and Mahindra; target of Rs 3800: ICICI Securities",
                       company="Mahindra & Mahindra", broker="buy")
        self.assertEqual(r["label"], "P")
        self.assertIn("broker call", [h["why"] for h in r["hits"]])
        # already scored by a phrase: no double count
        r = self.label("Jefferies upgrades Infosys", broker="buy")
        self.assertNotIn("broker call", [h["why"] for h in r["hits"]])

    def test_narration_only(self):
        self.assertTrue(newsscore.is_narration(self.label("Reliance shares rise 2%")["hits"]))
        self.assertFalse(newsscore.is_narration(self.label("Promoters buy 4.26 lakh shares")["hits"]))


class Filings(unittest.TestCase):
    RES = {"quarters": [{"period": "Q2 FY27", "rev_yoy_pct": 3.4, "profit_yoy_pct": 8.2}],
           "ttm": {"revenue_cr": 250000}}

    def items(self, folder, name, sym):
        return {i["form"]: i for i in newsscore.parse_nse(raw(folder, name), sym)}

    def test_procedural_filings_are_listed_not_scored(self):
        # M&M's "Notice of Loss of Share Certificate(s)" scored -1 on the word "loss" before routing by category
        mm = newsscore.parse_nse(raw(NEWS, "nse-M&M.json"), "M&M.NS")
        loss = next(i for i in mm if "Loss of Share" in i["title"])
        fs = newsscore.filing_score(loss, company="Mahindra & Mahindra")
        self.assertFalse(fs["counted"])
        self.assertEqual(fs["event"], "procedural")
        for it in mm:
            self.assertFalse(newsscore.filing_score(it)["counted"] and it["form"].startswith("Analysts"), it["title"])

    def test_results_from_the_filed_numbers(self):
        tcs = self.items(os.path.join(NEWS, "results"), "nse-TCS.json", "TCS.NS")
        out = tcs["Outcome of Board Meeting"]
        fs = newsscore.filing_score(out, results=self.RES)
        self.assertEqual(fs["event"], "results")
        self.assertTrue(fs["important"])
        self.assertEqual(fs["score"], 1.0)                      # profit +8% -> +1, revenue +3% -> 0
        self.assertIn("from the filed numbers", fs["why"][0]["why"])
        weak = {"quarters": [{"period": "Q2 FY27", "rev_yoy_pct": -6, "profit_yoy_pct": -20}]}
        self.assertEqual(newsscore.filing_score(out, results=weak)["score"], -3.0)
        none = newsscore.filing_score(out)
        self.assertFalse(none["counted"])
        self.assertIn("not supplied", none["note"])

    def test_dividend_rating_people_deal(self):
        tcs = self.items(os.path.join(NEWS, "results"), "nse-TCS.json", "TCS.NS")
        self.assertEqual(newsscore.filing_score(tcs["Dividend"])["score"], 0.5)
        mm = self.items(os.path.join(NEWS, "results"), "nse-M&M.json", "M&M.NS")
        rating = newsscore.filing_score(mm["Credit Rating"])
        self.assertFalse(rating["counted"])                     # direction only in the attached letter
        self.assertEqual(newsscore.filing_score(mm["Cessation"])["score"], 0.0)   # senior management, not a key exit
        deal = newsscore.filing_score(mm["Acquisition"])
        self.assertEqual((deal["event"], deal["score"], deal["counted"]), ("deal", 0.0, True))
        self.assertFalse(newsscore.filing_score(mm["Investor Presentation"])["counted"])
        self.assertFalse(newsscore.filing_score(mm["Related Party Transactions"])["counted"])

    def test_category_table_on_synthetic_texts(self):
        def fs(form, text):
            return newsscore.filing_score({"form": form, "summary": text, "title": "%s: %s" % (form, text)},
                                          results=self.RES, ttm_revenue_cr=25000)
        order = fs("Award of Order / Receipt of Order", "XYZ Ltd has informed the Exchange about receipt of order "
                                                         "worth Rs 1,250 crore from NHAI")
        self.assertEqual((order["event"], order["score"]), ("order win", 2.0))
        self.assertIn("₹1,250 crore", order["note"])
        self.assertIn("5.0% of trailing-12-month revenue", order["note"])
        cfo = fs("Cessation", "Resignation of Mr. A as Chief Financial Officer of the Company")
        self.assertEqual(cfo["score"], -1.5)
        self.assertEqual(fs("Credit Rating", "CRISIL has upgraded the long-term rating to AA+")["score"], 2.0)
        self.assertEqual(fs("Credit Rating", "ICRA has downgraded the rating")["score"], -2.0)
        self.assertEqual(fs("Credit Rating", "CARE has reaffirmed the rating")["score"], 0.0)
        q = fs("Clarification - Spurt in Volume", "The Exchange has sought clarification from the company")
        self.assertEqual((q["event"], q["score"], q["important"]), ("exchange query", 0.0, True))
        bad = fs("Insolvency and Bankruptcy", "Admission of application under section 7 of IBC by NCLT")
        self.assertEqual((bad["event"], bad["score"]), ("distress", -2.5))
        self.assertEqual(fs("Buy Back", "Board approves buyback of shares")["score"], 1.5)
        self.assertEqual(fs("Bonus", "Board recommends bonus issue 1:1")["score"], 1.0)
        self.assertFalse(fs("General Updates", "Date of payment of interim dividend")["counted"])


class Matching(unittest.TestCase):
    CASES = {
        "M&M.NS": [("Tech Mahindra shares fall 3%", False), ("Mahindra Finance Q2 results", False),
                   ("Kotak Mahindra Bank shares rise", False), ("Mahindra shares jump after SUV sales", True),
                   ("M&M Q2 results: profit up", True), ("Mahindra & Mahindra Financial Services shares", False),
                   ("M&MFIN Share Price Today - M&M Financial Services", False),
                   ("Buy Mahindra and Mahindra; target of Rs 3800", True),
                   ("Mahindra & Mahindra (NSE:M&M) Issues Duplicate Share Certificate Notice", True)],
        "RELIANCE.NS": [("Reliance Power shares jump", False), ("Reliance shares rise", True), ("RIL Q2 results", True),
                        ("Reliance Infrastructure shares", False), ("Reliance Share Price Target: JPMorgan Rs 1,675", True),
                        ("Reliance Jio files IPO papers", False)],
        "SBIN.NS": [("SBI Life shares", False), ("SBI shares rise after Q2", True), ("State Bank of India Q2", True)],
        "LT.NS": [("L&T bags order", True), ("L&T Finance shares", False), ("Larsen & Toubro wins contract", True)],
        "TCS.NS": [("Nifty IT jumps over 1% as TCS, Tech Mahindra, HCL Tech gain", True),
                   ("Tata Consultancy Services Limited (TCS.NS) stock", True), ("Tata Steel shares", False)],
        "HDFCBANK.NS": [("HDFC Bank stock: Citi raises target", True), ("HDFC Life shares", False), ("HBL shares jump", False)],
        "ETERNAL.NS": [("Zomato shares fall", True), ("Eternal shares jump", True)],
        "DIXON.NS": [("Dixon Tech shares rally", True), ("Dixon shares", True)],
        "BAJAJ-AUTO.NS": [("Bajaj Auto (NSE:BAJAJ-AUTO) October Sales", True), ("Bajaj Finance shares", False)],
        "IDEA.NS": [("Vodafone Idea shares", True), ("Good idea to buy?", False)],
    }

    def test_names_codes_aliases_and_other_companies(self):
        for sym, cases in self.CASES.items():
            m = newsscore.company_matcher(sym)
            for text, expected in cases:
                self.assertEqual(m(text), expected, "%s: %r" % (sym, text))

    def test_symbols_kept_exactly(self):
        m = newsscore.company_matcher("m&m")
        self.assertEqual((m.symbol, m.code, m.name), ("M&M.NS", "M&M", "Mahindra & Mahindra"))
        self.assertEqual(newsscore.company_matcher("BAJAJ-AUTO.NS").symbol, "BAJAJ-AUTO.NS")


class Stories(unittest.TestCase):
    T0 = datetime.datetime(2026, 11, 20, 6, 0, tzinfo=UTC)

    def item(self, title, hours=0):
        return {"title": title, "time": self.T0 + datetime.timedelta(hours=hours)}

    def test_same_story_many_outlets(self):
        titles = ["Tata Steel to acquire 26.4% in APL Apollo Tubes for $1.67 billion",
                  "Tata Steel to Acquire 26.38% Stake in APL Apollo Tubes (NSE:APLAPOLLO) in Rs 2,100 Per Share Deal",
                  "Tata Steel to Buy 26.4% of APL Apollo for $1.7 Billion, Sets Up $3 Billion Asset Swap",
                  "Tata Steel to buy controlling stake in APL Apollo",
                  "Tata Steel charts 12-month debt reduction plan for APL Apollo"]
        items = [self.item(t, h) for h, t in enumerate(titles)]
        stories = newsscore.cluster_items(items, mask={"tata", "steel"})
        self.assertEqual(sorted(len(s) for s in stories), [1, 4])
        self.assertEqual(items[-1]["story"], 2)      # the follow-up stays its own story

    def test_48_hour_limit(self):
        a = self.item("India shares higher at close of trade; Nifty 50 up 1.58%")
        b = self.item("India shares higher at close of trade; Nifty 50 up 0.23%", hours=72)
        c = self.item("India shares higher at close of trade; Nifty 50 up 0.23%", hours=20)
        self.assertEqual(len(newsscore.cluster_items([a, b])), 2)
        self.assertEqual(len(newsscore.cluster_items([a, c])), 1)


class Pillar(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 24, 4, 30, tzinfo=UTC)

    def story(self, s, age_h=0.0, n=1, aggregator=False, narration=False, counted=True, outlets=None):
        t = self.NOW - datetime.timedelta(hours=age_h)
        return [{"title": "item %d" % k, "time": t, "sentiment": s, "counted": counted, "aggregator": aggregator,
                 "narration": narration, "outlet": "outlet %d" % (k if outlets is None else k % outlets),
                 "story": 1} for k in range(n)]

    def test_formula(self):
        S, score, rows = newsscore.pillar([self.story(4.0)], self.NOW)
        self.assertAlmostEqual(S, 4.0 / 3.0)                    # w = 1: S = 4 / (1 + 2)
        self.assertEqual(score, 67)                             # 50 + 12.5 x 1.33
        S, score, _ = newsscore.pillar([self.story(4.0, age_h=72)], self.NOW)
        self.assertAlmostEqual(S, 2.0 / 2.5)                    # one half-life: w = 0.5
        S, _, _ = newsscore.pillar([self.story(2.0, n=4)], self.NOW)
        self.assertAlmostEqual(S, 2.0 * 1.5 / 3.5)              # 4 outlets: breadth 1.5
        S, _, _ = newsscore.pillar([self.story(2.0, aggregator=True)], self.NOW)
        self.assertAlmostEqual(S, 1.0 / 2.5)
        S, _, _ = newsscore.pillar([self.story(2.0, narration=True)], self.NOW)
        self.assertAlmostEqual(S, 0.6 / 2.3)
        S, score, rows = newsscore.pillar([self.story(3.0, age_h=13 * 24)], self.NOW)   # beyond 4 half-lives
        self.assertEqual((S, score, rows[0]["counted"]), (0.0, 50, False))
        S, score, _ = newsscore.pillar([self.story(-3.0, counted=False)], self.NOW)      # procedural only
        self.assertEqual(score, 50)

    def test_median_of_members_and_labels(self):
        st = self.story(0.0, n=3)
        for it, s in zip(st, (-1.0, 2.0, 3.0)):
            it["sentiment"] = s
        _, _, rows = newsscore.pillar([st], self.NOW)
        self.assertEqual(rows[0]["score"], 2.0)
        self.assertEqual([newsscore.label_for(x) for x in (70, 58, 50, 40, 30)],
                         ["Positive", "Mildly positive", "Neutral", "Mildly negative", "Negative"])


class NewsBlock(Base):
    def test_worked_examples(self):
        # as of 24-Nov 10:00 IST, 1 week (half-life 72 h), headlines from The Economic Times only (since
        # 2026-12-01; tests/fixtures/news/gn-et-*.xml) + NSE filings. Before the switch the multi-outlet Google
        # captures gave RELIANCE 56 (10 stories, a promoter-buying story from 2 outlets), M&M 50, BAJAJ-AUTO 50.
        fake = self.stub()
        r = newsscore.news("RELIANCE")
        self.assertTrue(r["available"])
        self.assertEqual((r["symbol"], r["score"], r["label"]), ("RELIANCE.NS", 51, "Neutral"))
        self.assertEqual(r["stories"], 6)
        self.assertEqual((r["coverage"]["headlines"], r["coverage"]["filings"]), (18, 5))
        self.assertIn("Indian refiners race to secure oil tankers", r["drivers"][0]["title"])
        self.assertEqual(r["drivers"][0]["outlets"], 1)                         # one source: breadth 1
        self.assertEqual(r["source"], "The Economic Times")
        heads = [i for i in r["items"] if i["kind"] == "headline"]
        self.assertTrue(heads)
        self.assertEqual({i["source"] for i in heads}, {"The Economic Times"})
        self.assertEqual({i["source"] for i in r["items"] if i["kind"] == "filing"}, {"NSE filing"})
        self.assertTrue(all(i["official"] for i in r["items"] if i["kind"] == "filing"))
        self.assertEqual((r["pillar_engine"], r["engine"]), ("lexicon", "lexicon"))
        self.assertIn("NSETRADER_GEMINI=0", r["engine_reason"])
        mm = newsscore.news("M&M.NS")
        self.assertEqual((mm["score"], mm["label"]), (50, "Neutral"))
        self.assertEqual(mm["coverage"]["procedural"], 9)
        bj = newsscore.news("BAJAJ-AUTO.NS")
        self.assertEqual((bj["score"], bj["label"], bj["stories"]), (53, "Neutral", 4))
        hosts = {urllib.parse.urlsplit(u).hostname for u in fake.urls}
        self.assertEqual(hosts, {"news.google.com", "www.nseindia.com",          # no Moneycontrol, no Yahoo
                                 "economictimes.indiatimes.com"})
        self.assertIn("q=%22Mahindra+%26+Mahindra%22+OR+%22Mahindra%22+site%3Aeconomictimes.indiatimes.com+when%3A30d",
                      "".join(fake.urls))

    def test_items_shape_ist_and_window(self):
        self.stub()
        r = newsscore.news("TCS.NS")
        times = [i["published"] for i in r["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue(all(t.endswith("+05:30") for t in times))
        self.assertTrue(all(t <= "2026-11-24T10:10" for t in times))
        for it in r["items"]:
            for k in ("title", "source", "url", "published", "sentiment", "tags", "story", "counted", "why"):
                self.assertIn(k, it)
            self.assertTrue(-4 <= it["sentiment"] <= 4)
        self.assertTrue(any(not i["counted"] for i in r["items"] if i["kind"] == "filing"))
        self.assertIn("not change the probabilities", r["evidence_note"])
        json.loads(json.dumps(r))                                   # plain JSON for the API
        self.assertIn("leads, not facts", r["summary"])
        self.assertFalse(any("Share Price Today" in i["title"] for i in r["items"]))
        self.assertFalse(any("Stock Forecast & Analyst Predictions" in i["title"] for i in r["items"]))

    def test_results_day_counted_once_from_the_numbers(self):
        os.environ["NSETRADER_NOW"] = "2026-10-08 16:00"
        self.stub(nse_dir=os.path.join(NEWS, "results"), google=EMPTY_RSS)
        res = {"quarters": [{"period": "Q2 FY27", "rev_yoy_pct": 3.4, "profit_yoy_pct": 8.2}]}
        r = newsscore.news("TCS.NS", days=2, results=res)
        results = [i for i in r["items"] if i["event"] == "results"]
        self.assertEqual(sum(1 for i in results if i["counted"]), 1)
        press = next(i for i in r["items"] if i["category"] == "Press Release")
        self.assertFalse(press["counted"])                       # the company's own wording is not scored
        self.assertIn("counted once", press["note"])
        board = next(i for i in r["items"] if i["category"] == "Outcome of Board Meeting")
        self.assertEqual(board["sentiment"], 1.0)
        self.assertNotIn("22:38", json.dumps(r["items"]))       # after the pinned 16:00 clock
        self.assertGreater(r["score"], 50)

    def test_upcoming_results_warn(self):
        os.environ["NSETRADER_NOW"] = "2027-01-08 10:00"
        ev = json.dumps([{"symbol": "TCS", "purpose": "Financial Results", "bm_desc": "To consider Q3 results",
                          "date": "14-Jan-2027"}, {"symbol": "TCS", "purpose": "Dividend", "date": "01-Jan-2027"}])
        self.stub(google=EMPTY_RSS, events=ev.encode())
        r = newsscore.news("TCS.NS")
        self.assertEqual(r["upcoming"][0]["event"], "Board meeting: results")
        self.assertEqual((r["upcoming"][0]["date"], r["upcoming"][0]["days_away"]), ("2027-01-14", 6))
        self.assertEqual(len(r["upcoming"]), 1)                  # the past one is dropped
        self.assertTrue(any("Results are due on 14-Jan-2027" in w for w in r["warnings"]))

    def test_fails_soft(self):
        self.stub(fail=[("news.google.com", net.RateLimited("HTTP 429", url="x", host="news.google.com"))])
        r = newsscore.news("M&M.NS")
        self.assertTrue(r["available"])
        self.assertTrue(any("429" in n for n in r["notes"]))
        ok = {s["name"]: s["ok"] for s in r["sources"]}
        self.assertEqual((ok["The Economic Times (Google News site search)"], ok["NSE announcements (official filings)"]),
                         (False, True))
        self.stub(fail=[("news.google.com", net.NetError("down")), ("nseindia", net.NetError("down")),
                        ("economictimes", net.NetError("down"))])
        shutil.rmtree(self.cache, ignore_errors=True)
        r = newsscore.news("BAJAJ-AUTO.NS")
        self.assertFalse(r["available"])
        self.assertIn("Could not reach the news feeds", r["reason"])
        self.assertIsNone(r["score"])

    def test_nse_html_answer_is_an_error_not_cached(self):
        good = FakeNet()

        def html_then_good(url, session=None, **kw):
            if "corporate-announcements" in url:
                return raw(STOCK, "nse-deals", "historical-bulk-deals_region_blocked.html")
            return good(url, session=session, **kw)
        net.fetch = html_then_good

        def nse_ok(r):
            return next(s["ok"] for s in r["sources"] if s["name"].startswith("NSE announcements"))
        r = newsscore.news("M&M.NS")
        self.assertEqual(nse_ok(r), False)
        net.fetch = good
        r = newsscore.news("M&M.NS")
        self.assertEqual(nse_ok(r), True)                        # the HTML page was not kept in the cache

    def test_horizon_half_life(self):
        self.stub()
        r = newsscore.news("RELIANCE.NS", horizon="3m")
        self.assertEqual((r["coverage"]["half_life_h"], r["coverage"]["window_days"]), (504.0, 30.0))
        self.assertEqual(newsscore.news("RELIANCE.NS", horizon="bogus")["horizon"], "1w")


class SharedWithTraderNews(unittest.TestCase):
    def test_trader_news_imports_the_shared_code(self):
        with open(os.path.join(ROOT, ".claude", "skills", "trader-news", "news.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("from nsetrader.newsscore import", src)
        self.assertNotIn("def parse_rss", src)
        self.assertTrue(newsscore.google_url("Mahindra & Mahindra", "M&M", 48).startswith(
            "https://news.google.com/rss/search?q=%22Mahindra+%26+Mahindra%22+NSE+when%3A2d&hl=en-IN"))


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live_news(self):
        for sym in ("RELIANCE.NS", "TCS.NS", "M&M.NS", "SULA.NS"):
            r = newsscore.news(sym)
            self.assertTrue(r["available"], r.get("reason"))
            self.assertTrue(0 <= r["score"] <= 100)
            self.assertTrue(r["items"], sym)


if __name__ == "__main__":
    unittest.main()


class EngineNoteTest(unittest.TestCase):
    """2026-12-01: the "gemini" block's note names the engine that really read the headlines."""

    def test_note_matches_the_engine(self):
        from unittest import mock
        from nsetrader import gemini, newsscore
        with mock.patch.object(gemini, "available", return_value=False), \
                mock.patch.object(gemini, "status", return_value={"reason": "no GEMINI_API_KEY"}):
            out = newsscore._gemini_reading([{"id": "1", "title": "Company wins order"}], "Company", "CO")
        self.assertEqual(out["engine"], "lexicon")
        self.assertTrue(out["note"].startswith("news sentiment read by the lexicon"), out["note"])
        self.assertIn("no GEMINI_API_KEY", out["note"])
        fake = {"items": [{"engine": "gemini", "sentiment": 0.5, "label": "bullish", "relevance": 0.9}],
                "engine": "gemini", "reason": None, "model": "m", "calls": 1, "cached": False}
        with mock.patch.object(gemini, "available", return_value=True), \
                mock.patch.object(gemini, "score_headlines", return_value=fake):
            out = newsscore._gemini_reading([{"id": "1", "title": "Company wins order"}], "Company", "CO")
        self.assertEqual(out["engine"], "gemini")
        self.assertEqual(out["note"], newsscore.GEMINI_NOTE)
