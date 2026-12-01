"""nsetrader.bigmoney: broker calls from headlines, consensus, bulk/block deals + the daily log, PIT, SAST,
shareholding change, FII/DII flows and the big-money pillar.

Offline on real captures in tests/fixtures/stock/ (README there): google-news/gn_*.xml (Google News India
'"<company>" target price' searches, 24-Nov-2026), nse-deals/ (bulk.csv, block.csv, the large-deal snapshot and
the region-blocked history page), nse-pit/, nse-sast/, nse-market/fiidiiTradeReact.json; daily bars from
tests/fixtures/market/. The network is a stub that serves those files; the clock is pinned with NSETRADER_NOW.
Live check (4 stocks): NSETRADER_LIVE=1 python3 -m unittest tests.test_bigmoney
"""

import datetime
import json
import math
import os
import shutil
import tempfile
import unittest
import urllib.parse

from nsetrader import bigmoney, data, market, net, newsscore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STOCK = os.path.join(ROOT, "tests", "fixtures", "stock")
MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
UTC = datetime.timezone.utc
GN = {"Reliance Industries": "gn_RELIANCE_target.xml", "Tata Consultancy Services": "gn_TCS_brokerage.xml",
      "Mahindra & Mahindra": "gn_MM_target.xml", "HDFC Bank": "gn_HDFCBANK_target.xml",
      "Sula Vineyards": "gn_SULA.xml"}
# since 2026-12-01 the broker-call search is one source, The Economic Times ('"<company>" target price
# site:economictimes.indiatimes.com when:30d'); captures of that query on 01-Dec-2026 in tests/fixtures/news/
ETNEWS = os.path.join(ROOT, "tests", "fixtures", "news")
GN_ET = {"Reliance Industries": "gn-et-target-RELIANCE.xml", "Tata Consultancy Services": "gn-et-target-TCS.xml",
         "Mahindra & Mahindra": "gn-et-target-M&M.xml", "Bajaj Auto": "gn-et-target-BAJAJ-AUTO.xml"}
EMPTY = b'{"acqNameList": [], "data": []}'
SH = {"as_of": "2026-09-30", "promoter": 50.44, "fii": 16.67, "dii": 21.72, "mf": 10.31, "retail": 7.24,
      "pledged_pct": 0.0, "history": [], "qoq": {"fii": 0.4, "dii": -0.2, "promoter": -0.04, "mf": 0.3}}


def raw(*parts):
    with open(os.path.join(*parts), "rb") as fh:
        return fh.read()


def daily(sym):
    return data.read_fixture(os.path.join(MARKET, data.fixture_filename(sym, "1d")))


class FakeDaily(object):
    def __init__(self, close, volume, n=30):
        self.c = [close] * n
        self.v = [volume] * n

    def __len__(self):
        return len(self.c)


class FakeNet(object):
    def __init__(self, bulk=None, block=None, fail=()):
        self.urls = []
        self.bulk = bulk
        self.block = block
        self.fail = fail

    def __call__(self, url, session=None, **kw):
        self.urls.append(url)
        for frag, exc in self.fail:
            if frag in url:
                raise exc
        u = urllib.parse.unquote_plus(url)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if "news.google.com" in url:
            if "site:economictimes.indiatimes.com" in u:
                for name, f in GN_ET.items():
                    if '"%s"' % name in u:
                        return raw(ETNEWS, f)
                return b"<rss><channel></channel></rss>"
            for name, f in GN.items():
                if '"%s"' % name in u:
                    return raw(STOCK, "google-news", f)
            return b"<rss><channel></channel></rss>"
        if url.endswith("/bulk.csv"):
            return self.bulk if self.bulk is not None else raw(STOCK, "nse-deals", "bulk.csv")
        if url.endswith("/block.csv"):
            return self.block if self.block is not None else raw(STOCK, "nse-deals", "block.csv")
        if "snapshot-capital-market-largedeal" in url:
            return raw(STOCK, "nse-deals", "snapshot-capital-market-largedeal.json")
        if "corporates-pit" in url:
            p = os.path.join(STOCK, "nse-pit", "pit_%s_nodate.json" % q["symbol"][0])
            return raw(p) if os.path.exists(p) else EMPTY
        if "corporate-sast-reg29" in url:
            p = os.path.join(STOCK, "nse-sast", "sast_reg29_%s.json" % q["symbol"][0])
            return raw(p) if os.path.exists(p) else EMPTY
        if "fiidiiTradeReact" in url:
            return raw(STOCK, "nse-market", "fiidiiTradeReact.json")
        raise net.NetError("no fixture for %s" % url, status=404, url=url)


class Base(unittest.TestCase):
    NOW = "2026-11-24 10:00"

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("NSETRADER_NOW", "NSETRADER_CACHE", "NSETRADER_FIXTURES",
                                                      "NSETRADER_PROVIDERS")}
        self.cache = tempfile.mkdtemp(prefix="bigmoney-")
        os.environ["NSETRADER_CACHE"] = self.cache
        os.environ["NSETRADER_NOW"] = self.NOW
        os.environ["NSETRADER_FIXTURES"] = MARKET          # any bar request stays offline
        os.environ.pop("NSETRADER_PROVIDERS", None)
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

    def now(self):
        return market.now_ist()


def one(text, last_price=None):
    calls = bigmoney.extract_calls(text, last_price=last_price)
    return calls[0] if len(calls) == 1 else calls


class Extractor(unittest.TestCase):
    def test_fixture_headlines(self):
        P = 1351.0
        c = one("Reliance Share Price Target: JPMorgan Rs 1,675, 23% Upside", P)
        self.assertEqual((c["broker"], c["target"], c["upside_pct"]), ("JPMorgan", 1675.0, 24.0))   # "<Broker> Rs N"
        c = one("Reliance Industries share rebound is not over yet, says JPMorgan. Target price set at Rs 1,675", P)
        self.assertEqual((c["broker"], c["target"]), ("JPMorgan", 1675.0))                         # "set at"
        c = one("RIL share price: Can Mukesh Ambani's Reliance Industries deliver 46% returns? Nuvama retains BUY "
                "rating, revises target price", P)
        self.assertEqual((c["broker"], c["rating"], c["target"]), ("Nuvama", "buy", None))
        c = one("Reliance Industries stock faces Macquarie downgrade and target cut", P)
        self.assertEqual((c["broker"], c["action"], c["rating"]), ("Macquarie", "downgrade", None))
        calls = bigmoney.extract_calls("RIL shares surge 8%: Why Jefferies sees 47% upside but Nomura cuts target by 7%", P)
        self.assertEqual([(x["broker"], x["upside_pct"], x["action"]) for x in calls],
                         [("Jefferies", 47.0, None), ("Nomura", None, "target cut")])               # "but" splits
        c = one("Buy Mahindra and Mahindra; target of Rs 3800: ICICI Securities", 3487.4)
        self.assertEqual((c["broker"], c["rating"], c["target"], c["upside_pct"]), ("ICICI Securities", "buy", 3800.0, 9.0))
        c = one("Buy Mahindra & Mahindra Ltd for the Target Rs. 4,000 by Choice Institutional Equities Ltd", 3487.4)
        self.assertEqual((c["broker"], c["target"]), ("Choice Broking", 4000.0))
        c = one("TCS sees AI revenue growing 15-20% quarterly; Nomura retains 'Buy', target price at Rs 2,630", 2460.0)
        self.assertEqual((c["broker"], c["rating"], c["target"], c["upside_pct"]), ("Nomura", "buy", 2630.0, 6.9))
        c = one("HDFC Bank stock: Citi raises target to Rs 940", 817.8)
        self.assertEqual((c["broker"], c["action"], c["target"]), ("Citi", "target raised", 940.0))
        c = one("M&M shares surge 5% after Q2 results, brokerages maintain bullish outlook")
        self.assertEqual((c["broker"], c["rating"]), ("Brokerages (unnamed)", "buy"))
        self.assertEqual(bigmoney.call_weight(c), 0.5)

    def test_documented_false_positives(self):
        c = one("RIL shares jump 6%, add Rs 86,400 crore in m-cap; Goldman Sachs sets highest target, sees 58% upside")
        self.assertEqual((c["broker"], c["rating"], c["upside_pct"]), ("Goldman Sachs", None, 58.0))   # "add" is not a rating
        self.assertEqual(bigmoney.extract_calls("Promoters buy 4.26 lakh shares from open market"), [])
        self.assertFalse(any(x["rating"] == "buy" for x in
                             bigmoney.extract_calls("Fidelity, Morgan Stanley buy stake in Eternal via block deal")))
        self.assertFalse(any(x["rating"] == "sell" for x in
                             bigmoney.extract_calls("Morgan Stanley warns of a sell-off in IT stocks")))
        self.assertEqual(bigmoney.extract_calls("Should you buy Paytm shares now?"), [])
        self.assertEqual(bigmoney.extract_calls("TCS shares: buy, sell or hold after Q2?"), [])
        c = bigmoney.extract_calls("Jefferies sees earnings upgrades for Infosys")
        self.assertFalse(any(x["action"] == "upgrade" for x in c))
        self.assertFalse(any(x["broker"] and "Kotak" in x["broker"]
                             for x in bigmoney.extract_calls("Kotak Mahindra Bank shares rise 2% after Q2")))
        self.assertEqual(one("Kotak raises target on M&M to Rs 4,000")["broker"], "Kotak Institutional Equities")

    def test_lists_tips_sites(self):
        c = one("9 stocks to buy for the long term: Motilal Oswal bullish on BEL, M&M and BSE; sees up to 45% upside")
        self.assertTrue(c["list"])
        self.assertIsNone(c["upside_pct"])                     # a basket's upside is not this stock's
        self.assertEqual(bigmoney.call_weight(c), 0.25)
        c = one("Diwali Picks 2026 : Mahindra & Mahindra Ltd for the Target Rs.4,377 by Axis Securities Ltd", 3487.4)
        self.assertEqual((c["list"], c["target"]), (False, 4377.0))   # a single-stock article of a series
        c = one("Stock Of The Day Buy HDFC Bank Futures on decline: SL 800 Tgt 828, 835, 842", 817.8)
        self.assertTrue(c["tip"])
        self.assertEqual(bigmoney.call_weight(c), 0.25)
        c = one("MarketsMOJO upgrades Dixon Technologies to Buy")
        self.assertTrue(c["site"])

    def test_targets_ranges_sanity_and_recall_fixes(self):
        c = one("Jefferies target ₹390-430 for the stock", 350.0)
        self.assertEqual(c["target"], 410.0)
        self.assertIn("midpoint", c["checks"][0])
        c = one("JPMorgan retains Overweight on Reliance, target price of Rs 16,750", 1351.0)
        self.assertEqual((c["rating"], c["rating_word"]), ("buy", "Overweight"))
        self.assertIsNone(c["target"])                          # 12x the price: wrong stock or a typo
        self.assertIn("not used", c["checks"][0])
        self.assertEqual(one("Jefferies sees 33% more upside in Reliance")["upside_pct"], 33.0)
        c = one("Infosys draws four downgrades after weak guidance")
        self.assertEqual((c["broker"], c["action"]), ("Brokerages (unnamed)", "downgrade"))
        c = one("Target Rs 933: 37% Upside View")
        self.assertEqual((c["broker"], c["target"], c["upside_pct"]), (None, 933.0, 37.0))
        self.assertEqual(one("Nomura target price of ₹1,23,456 for MRF")["target"], 123456.0)    # Indian grouping
        calls = bigmoney.extract_calls("Morgan Stanley, Goldman Sachs cut target prices on TCS")
        self.assertEqual([(x["broker"], x["action"]) for x in calls],
                         [("Morgan Stanley", "target cut"), ("Goldman Sachs", "target cut")])
        self.assertGreaterEqual(len(bigmoney.BROKERS) - 1, 60)  # 60+ houses plus the unnamed bucket


class Consensus(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 24, 4, 30, tzinfo=UTC)

    def call(self, broker, stance, days=0.0, weight=1.0, target=None, action=None):
        return {"broker": broker, "stance": stance, "time": self.NOW - datetime.timedelta(days=days),
                "weight": weight, "target": target, "action": action}

    def test_math(self):
        calls = [self.call("A", "buy", 0, target=110.0), self.call("B", "sell", 45, target=90.0),
                 self.call("A", "sell", 10, target=80.0)]                 # A's older call is ignored
        c = bigmoney.consensus(calls, self.NOW, last_price=100.0)
        self.assertEqual((c["n"], c["buy"], c["sell"], c["hold"]), (2, 1, 1, 0))
        self.assertAlmostEqual(c["a"], (1 - 0.5) / 1.5, places=3)        # half-life 45 days
        self.assertAlmostEqual(c["a_pillar"], 0.5 / 2.5, places=3)       # one neutral pseudo-call
        self.assertEqual((c["median_target"], c["upside_pct"]), (100.0, 0.0))
        self.assertEqual(c["note"], "From headlines in the last 30 days, not a full analyst consensus.")
        c = bigmoney.consensus([self.call("C", "buy", 0, weight=0.5, action="upgrade"),
                                self.call("D", None, 0, action="target cut")], self.NOW, last_price=100.0)
        self.assertAlmostEqual(c["a"], (0.5 * 1.5 - 0.25) / 1.5, places=3)
        self.assertEqual((c["unrated"], c["median_target"]), (1, None))   # fewer than 2 targets: no median

    def test_reliance_and_mm_headlines(self):
        now = datetime.datetime(2026, 11, 24, 4, 30, tzinfo=UTC)
        for sym, f, price, n, median, up in (("RELIANCE.NS", "gn_RELIANCE_target.xml", 1351.0, 7, 1685.5, 24.8),
                                             ("M&M.NS", "gn_MM_target.xml", 3487.4, 7, 4065.0, 16.6)):
            heads = [{"title": i["title"], "url": i["link"], "source": i["publisher"], "time": i["time"]}
                     for i in newsscore.parse_rss(raw(STOCK, "google-news", f), sym)]
            calls = bigmoney.collect_calls(heads, newsscore.company_matcher(sym), last_price=price, now=now)
            c = bigmoney.consensus(calls, now, last_price=price)
            self.assertEqual((c["n"], c["median_target"], c["upside_pct"]), (n, median, up), sym)
        jpm = next(x for x in bigmoney.collect_calls(
            [{"title": i["title"], "url": i["link"], "source": i["publisher"], "time": i["time"]}
             for i in newsscore.parse_rss(raw(STOCK, "google-news", "gn_RELIANCE_target.xml"), "RELIANCE.NS")],
            newsscore.company_matcher("RELIANCE.NS"), last_price=1351.0, now=now) if x["broker"] == "JPMorgan")
        self.assertEqual((jpm["copies"], jpm["target"]), (3, 1675.0))    # syndicated copies merge
        self.assertEqual(len(jpm["sources"]), 3)


class Deals(Base):
    def test_parse_files(self):
        bulk = bigmoney.parse_deals_csv(raw(STOCK, "nse-deals", "bulk.csv"), "bulk")
        self.assertEqual(len(bulk), 10)
        self.assertEqual(bulk[2], {"date": "2026-11-23", "kind": "bulk", "symbol": "APLAPOLLO",
                                   "name": "Apl Apollo Tubes Ltd", "client": "GRAVITON RESEARCH CAPITAL LLP",
                                   "side": "buy", "qty": 1993475, "price": 1765.13, "remarks": None})
        block = bigmoney.parse_deals_csv(raw(STOCK, "nse-deals", "block.csv"), "block")
        self.assertEqual([r["side"] for r in block], ["buy", "buy", "buy", "sell", "sell"])
        d, b1, b2 = bigmoney.parse_largedeal(raw(STOCK, "nse-deals", "snapshot-capital-market-largedeal.json"))
        self.assertEqual((d, len(b1), len(b2)), ("2026-11-23", 3, 3))
        self.assertEqual(b2[0]["price"], 725.0)
        with self.assertRaises(ValueError):
            bigmoney.parse_deals_csv(raw(STOCK, "nse-deals", "historical-bulk-deals_region_blocked.html"), "bulk")

    def test_client_types(self):
        self.assertEqual(bigmoney.client_type("MICROCURVES TRADING PRIVATE LIMITED"), ("trading desk", 0.1))
        self.assertEqual(bigmoney.client_type("GRAVITON RESEARCH CAPITAL LLP"), ("trading desk", 0.1))
        self.assertEqual(bigmoney.client_type("GOLDMAN SACHS INVESTMENTS MAURITIUS I LIMITED")[0], "institution")
        self.assertEqual(bigmoney.client_type("SBI MUTUAL FUND")[0], "institution")
        self.assertEqual(bigmoney.client_type("RAKESH KUMAR"), ("other", 0.5))
        self.assertEqual(bigmoney._nice_name("STEADVIEW CAPITAL MAURITIUS LIMITED-FDI"),
                         "Steadview Capital Mauritius Limited-FDI")

    def test_log_once_per_session_and_kind(self):
        bulk = bigmoney.parse_deals_csv(raw(STOCK, "nse-deals", "bulk.csv"), "bulk")
        block = bigmoney.parse_deals_csv(raw(STOCK, "nse-deals", "block.csv"), "block")
        self.assertEqual(bigmoney.log_deals({"bulk": bulk, "block": None}, "test"), ["2026-11-23"])
        self.assertEqual(bigmoney.log_deals({"bulk": bulk[:2], "block": None}, "test"), [])   # once per date
        self.assertEqual(bigmoney.log_deals({"bulk": bulk, "block": block}, "test"), ["2026-11-23"])  # fills block
        rows, dates = bigmoney.read_deal_log()
        self.assertEqual((len(rows), dates), (15, [datetime.date(2026, 11, 23)]))
        self.assertEqual(bigmoney.read_deal_log(since=datetime.date(2026, 11, 24)), ([], []))
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "deals", "2026-11-23.json")))

    def test_block_deals_score_and_log_grows(self):
        self.stub()
        r = bigmoney.big_money("LENSKART.NS", last_price=725.0, daily=FakeDaily(725.0, 1000000))
        self.assertEqual(len(r["deals"]), 5)
        self.assertEqual(r["deals"][0]["x_adv"], 11.52)
        # buys 3 + 3 + 0.345 (x ADV, capped at 3), sells 3 + 1.18: B = tanh(2.17 / 2)
        self.assertAlmostEqual(r["components"]["deals"]["value"], round(math.tanh((6.345 - 4.1775) / 2), 3), places=3)
        self.assertIn("latest session only (23-Nov-2026)", r["deals_coverage"])
        self.assertTrue(any("buyers took 1.27 crore shares and sellers sold 1.27 crore, net about zero" in x
                            for x in r["reasons"]))
        # without volume history the deals are sized against each other: about zero net
        shutil.rmtree(os.path.join(self.cache, "http"), ignore_errors=True)
        r = bigmoney.big_money("LENSKART.NS", last_price=725.0, daily=FakeDaily(725.0, 0))
        self.assertLess(abs(r["components"]["deals"]["value"]), 0.05)
        # next session: a new file, the log keeps 23-Nov
        os.environ["NSETRADER_NOW"] = "2026-11-25 19:00"
        shutil.rmtree(os.path.join(self.cache, "http"), ignore_errors=True)
        new_bulk = (b"Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
                    b"25-NOV-2026,LENSKART,Lenskart Solutions Ltd,SBI MUTUAL FUND,BUY,2000000,731.50,-\n")
        hdr = raw(STOCK, "nse-deals", "block.csv").splitlines()[0] + b"\n"
        self.stub(bulk=new_bulk, block=hdr)
        r = bigmoney.big_money("LENSKART.NS", last_price=731.5, daily=FakeDaily(731.5, 1000000))
        self.assertEqual(len(r["deals"]), 6)
        self.assertEqual(r["deals"][0]["client"], "SBI MUTUAL FUND")
        sessions = len(market.trading_days(datetime.date(2026, 10, 26), datetime.date(2026, 11, 25)))
        self.assertEqual(r["deals_coverage"], "latest session plus the app's own log since 23-Nov-2026: 2 of %d "
                                              "sessions in the last 30 days recorded" % sessions)

    def test_falls_back_to_the_snapshot(self):
        self.stub(fail=[("archives.nseindia.com", net.NetError("HTTP 503"))])
        r = bigmoney.big_money("LENSKART.NS", last_price=725.0, daily=FakeDaily(725.0, 1000000))
        src = next(s for s in r["sources"] if s["name"] == "NSE bulk/block deals")
        self.assertEqual((src["ok"], src["source"]), (True, "NSE large-deal snapshot"))
        self.assertEqual(len(r["deals"]), 3)


class Insider(Base):
    def test_pit_rows(self):
        rows = bigmoney.parse_pit(raw(STOCK, "nse-pit", "pit_RELIANCE_nodate.json"), now=self.now())
        self.assertEqual(len(rows), 6)
        r = rows[0]
        self.assertEqual((r["date"], r["name"], r["type"], r["mode"], r["shares"], r["value_inr"]),
                         ("2026-02-13", "BALANADU NARAYAN", "Sell", "Off Market", 2320, 3294168.0))
        self.assertFalse(any(x["counted"] for x in rows))         # all older than 90 days on 24-Nov-2026
        feb = bigmoney.parse_pit(raw(STOCK, "nse-pit", "pit_RELIANCE_nodate.json"),
                                 now=datetime.datetime(2026, 2, 20, 10, 0, tzinfo=market.IST))
        by = {x["name"]: x for x in feb}
        self.assertFalse(by["BALANADU NARAYAN"]["counted"])         # off market
        self.assertIn("not a market trade", by["BALANADU NARAYAN"]["reason"])
        pledge = by["Poornima Dileep Choksi"]                       # pledge revoked by a relative: half weight
        self.assertTrue(pledge["counted"])
        self.assertAlmostEqual(pledge["score"], 0.5 * 1678406 / 1e8, places=4)
        sep = bigmoney.parse_pit(raw(STOCK, "nse-pit", "pit_RELIANCE_nodate.json"),
                                 now=datetime.datetime(2025, 10, 1, 10, 0, tzinfo=market.IST))
        sales = [x for x in sep if x["name"] == "Shobha Agarwal"]
        self.assertEqual([x["score"] for x in sales], [round(-0.5 * 34625000 / 1e8, 4), -0.5])   # relative's sales
        sula = bigmoney.parse_pit(raw(STOCK, "nse-pit", "pit_SULA_nodate.json"),
                                  now=datetime.datetime(2023, 8, 15, 10, 0, tzinfo=market.IST))
        self.assertEqual((sula[0]["group"], sula[0]["sign"], sula[0]["score"]), ("promoter", 1, 1.0))
        self.assertEqual(bigmoney.parse_pit(raw(STOCK, "nse-pit", "pit_TCS_01-01-2026_24-11-2026_empty.json")), [])

    def test_sast_and_twins(self):
        rows = bigmoney.parse_sast(raw(STOCK, "nse-sast", "sast_reg29_DIXON.json"),
                                   now=datetime.datetime(2025, 7, 1, 10, 0, tzinfo=market.IST), last_price=15000.0)
        r = rows[0]
        self.assertEqual((r["name"], r["promoter"], r["type"], r["mode"], r["shares_sold"], r["holding_after_pct"]),
                         ("Mr. Sunil Vachani", True, "Sale", "Open Market", 1670000, 2.13))
        self.assertEqual((r["counted"], r["score"]), (True, -1.0))
        self.assertFalse(any(x["counted"] for x in rows[1:]))       # inter-se transfers / old
        pit = [{"counted": True, "sign": -1, "date": "2025-06-23", "name": "Sunil Vachani"}]
        bigmoney._drop_sast_twins(pit, rows)
        self.assertFalse(rows[0]["counted"])
        self.assertIn("same trade", rows[0]["reason"])


class Holdings(unittest.TestCase):
    def test_d_and_text(self):
        out, D, _ = bigmoney.holdings_change(SH)
        # promoter -0.04 pp is noise (0); FII + DII +0.2 pp -> 0.3 x 0.2; MF +0.3 pp -> 0.3 x 0.6
        self.assertAlmostEqual(D, 0.24)
        self.assertEqual((out["fii_qoq"], out["dii_qoq"], out["mf_qoq"], out["promoter_qoq"]), (0.4, -0.2, 0.3, -0.04))
        self.assertEqual(out["text"], "In the September 2026 quarter: FPI holding rose from 16.27% to 16.67%; domestic "
                                      "institutions' holding fell from 21.92% to 21.72%; mutual fund holding rose from "
                                      "10.01% to 10.31%.")
        pledged = dict(SH, pledged_pct=35.0, qoq={"promoter": 1.0})
        out, D, _ = bigmoney.holdings_change(pledged)
        self.assertAlmostEqual(D, 0.4 - 0.5)
        self.assertIn("pledged 35.0%", out["text"])
        hist = {"as_of": "2026-09-30", "promoter": 50.44, "fii": 16.67,
                "history": [{"promoter": 50.44, "fii": 16.67}, {"promoter": 50.48, "fii": 17.67}]}
        out, D, _ = bigmoney.holdings_change({"shareholding": hist})          # the whole fundamentals block
        self.assertEqual((out["fii_qoq"], out["promoter_qoq"]), (-1.0, -0.04))
        self.assertAlmostEqual(D, -0.3)
        self.assertEqual(bigmoney.holdings_change(None), (None, None, []))
        self.assertEqual(bigmoney.holdings_change({"available": False}), (None, None, []))

    def test_fii_dii(self):
        f = bigmoney.parse_fiidii(raw(STOCK, "nse-market", "fiidiiTradeReact.json"))
        self.assertEqual((f["date"], f["fii_net_cr"], f["dii_net_cr"]), ("2026-11-23", 5672.99, -2760.12))
        self.assertEqual(f["text"], "FII/FPI net bought ₹5,672.99 crore and DII net sold ₹2,760.12 crore in the cash "
                                    "market on 23-Nov-2026 (market-wide, not this stock).")


class Pillar(Base):
    def test_reliance_end_to_end(self):
        # Since 2026-12-01 the broker-call search reads one source, The Economic Times. Its site search for
        # '"Reliance Industries" target price' (captured 01-Dec, clock 24-Nov) holds ET hub and quote pages but no
        # broker call on RIL, so A is absent and the shareholding change alone speaks. (With the multi-outlet
        # Google capture this test had 10 calls, median target 1685.5, Macquarie's downgrade first.) Broker calls
        # still come from the news block's ET headlines: test_news_items_are_scanned.
        fake = self.stub()
        r = bigmoney.big_money("RELIANCE", shareholding=SH, daily=daily("RELIANCE.NS"))
        self.assertTrue(r["available"])
        self.assertEqual(r["symbol"], "RELIANCE.NS")
        D = r["components"]["holdings"]["value"]
        self.assertEqual(r["score"], int(round(50 + 50 * D)))
        self.assertEqual(r["label"], "Supportive")
        self.assertEqual(r["coverage"]["components"], 1)
        self.assertEqual((r["consensus"]["n"], r["consensus"]["median_target"], r["broker_calls"]), (0, None, []))
        self.assertEqual(r["last_price"], 1351.0)
        self.assertEqual(r["sources"][0]["name"], "The Economic Times (target price search)")
        self.assertTrue(r["sources"][0]["ok"])
        self.assertTrue(any("not from The Economic Times or not news" in n for n in r["notes"]))
        self.assertTrue(any("No broker calls on Reliance Industries" in x for x in r["reasons"]))
        self.assertTrue(any("not evidence of none" in x for x in r["reasons"]))
        self.assertEqual(r["fii_dii_market"]["fii_net_cr"], 5672.99)
        self.assertEqual(len(r["insider"]), 6)
        self.assertIn("may be incomplete", r["insider_note"].replace("looks incomplete", "may be incomplete"))
        hosts = {urllib.parse.urlsplit(u).hostname for u in fake.urls}
        self.assertTrue(hosts <= {"news.google.com", "archives.nseindia.com", "www.nseindia.com"}, hosts)
        self.assertFalse(any("moneycontrol" in u for u in fake.urls))   # no new Moneycontrol endpoint (DESIGN §10.1)
        self.assertIn('q=%22Reliance+Industries%22+target+price+site%3Aeconomictimes.indiatimes.com+when%3A30d',
                      "".join(fake.urls))
        json.loads(json.dumps(r))                                    # plain JSON for the API

    def test_news_items_are_scanned(self):
        self.stub()
        items = {"items": [{"title": "Jefferies upgrades Reliance Industries to Buy, target Rs 1,800", "kind": "headline",
                            "url": "https://example.invalid/a", "source": "Mint",
                            "published": "2026-11-23T18:00:00+05:30"},
                           {"title": "Copy of Newspaper Publication", "kind": "filing", "source": "NSE"}]}
        r = bigmoney.big_money("RELIANCE.NS", news_items=items, daily=daily("RELIANCE.NS"))
        jef = next(c for c in r["broker_calls"] if c["broker"] == "Jefferies")
        self.assertEqual((jef["target"], jef["action"], jef["stance"], jef["date"]), (1800.0, "upgrade", "buy", "2026-11-23"))
        for k in ("broker", "rating", "stance", "target", "upside_pct", "date", "title", "url", "source"):
            self.assertIn(k, jef)
        # 1 since 2026-12-01: the ET target-price search adds none (it was 3 with the multi-outlet Google capture)
        self.assertEqual(r["consensus"]["targets_n"], 1)
        self.assertTrue(any("not a full analyst consensus" in x for x in r["reasons"]))

    def test_no_signal_and_fail_soft(self):
        self.stub()
        r = bigmoney.big_money("SULA.NS", last_price=300.0, daily=FakeDaily(300.0, 100000))
        self.assertEqual((r["score"], r["label"], r["coverage"]["components"]), (50, "No signal", 0))
        self.assertTrue(any("No broker calls" in x for x in r["reasons"]))
        shutil.rmtree(self.cache, ignore_errors=True)
        self.stub(fail=[("", net.NetError("network down"))])
        r = bigmoney.big_money("SULA.NS", last_price=300.0, daily=FakeDaily(300.0, 100000))
        self.assertFalse(r["available"])
        self.assertIn("Could not reach", r["reason"])
        self.assertEqual((r["holdings_change"]["available"], r["holdings_change"]["fii_qoq"]), (False, None))
        r = bigmoney.big_money("SULA.NS", shareholding={"available": False, "reason": "x"}, last_price=300.0,
                               daily=FakeDaily(300.0, 100000))
        self.assertFalse(r["available"])
        r = bigmoney.big_money("SULA.NS", shareholding=SH, last_price=300.0, daily=FakeDaily(300.0, 100000))
        self.assertTrue(r["available"])                            # the shareholding block still says something
        self.assertEqual(r["coverage"]["components"], 1)
        self.assertEqual(r["deals_coverage"], "could not check bulk/block deals")

    def test_labels(self):
        self.assertEqual([bigmoney.label_for(s, 2) for s in (70, 57, 50, 43, 30)],
                         ["Supportive", "Leaning supportive", "Neutral", "Leaning negative", "Negative"])
        self.assertEqual(bigmoney.label_for(50, 0), "No signal")


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_four_stocks(self):
        for sym in ("RELIANCE.NS", "TCS.NS", "M&M.NS", "SULA.NS"):
            r = bigmoney.big_money(sym)
            self.assertTrue(r["available"], r.get("reason"))
            self.assertTrue(0 <= r["score"] <= 100)
            self.assertTrue(any(s["ok"] for s in r["sources"]), r["sources"])


if __name__ == "__main__":
    unittest.main()
