"""What analysts say (docs/design/analysts.md): the market-neutral core (nsetrader.analystcore), the NSE sources
(nsetrader.analysts) and the stock summary (nsetrader.stocksummary).

Offline: the captured pages in tests/fixtures/analysts (Trendlyne, StockAnalysis, Tickertape, Google News, captured
2 Dec 2026) through a fake net.fetch; Gemini through a fake generate_json_meta. No network, no key.
Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_analysts
"""

import json
import os
import re
import shutil
import tempfile
import unittest
import urllib.parse
from unittest import mock

from nsetrader import analystcore as C
from nsetrader import analysts as A
from nsetrader import gemini, net, stocksummary

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "analysts")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"
EMPTY_RSS = b"<?xml version='1.0'?><rss><channel><title>none</title></channel></rss>"


def _raw(name):
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read()


class FakeNet(object):
    """Serves the captures by URL; `fail` lists URL fragments that answer HTTP 503."""

    def __init__(self, fail=()):
        self.urls = []
        self.fail = tuple(fail)

    def __call__(self, url, **_kw):
        self.urls.append(url)
        for frag in self.fail:
            if frag in url:
                raise net.NetError("HTTP 503 from fake", status=503, url=url, host="fake")
        u = urllib.parse.unquote(url)
        if "news.google.com" in url:
            return _raw("google-RELIANCE.xml") if "Reliance Industries" in urllib.parse.unquote_plus(url) else EMPTY_RSS
        for code in ("RELIANCE", "M&M"):
            stem = code.replace("&", "_and_")
            if "trendlyne.com/research-reports/stock/%s/" % code in u:
                return _raw("trendlyne-%s.html" % stem)
            if "stockanalysis.com/quote/nse/%s/" % code in u:
                return _raw("stockanalysis-nse-%s.html" % stem)
            if "api.tickertape.in/search" in u and "text=%s&" % code in u:
                return _raw("tickertape-search-%s.json" % stem)
        if "reliance-industries-RELI" in u:
            return _raw("tickertape-RELIANCE.html")
        if "mahindra-and-mahindra-MAHM" in u:
            return _raw("tickertape-M_and_M.html")
        raise net.NetError("HTTP 404 from fake", status=404, url=url, host="fake")


class Offline(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("NSETRADER_CACHE", "NSETRADER_GEMINI", "NSETRADER_ANALYST_SOURCES")}
        self.cache = tempfile.mkdtemp(prefix="analysts-")
        os.environ.update(NSETRADER_CACHE=self.cache, NSETRADER_GEMINI="0")
        os.environ.pop("NSETRADER_ANALYST_SOURCES", None)
        self.real = net.fetch
        self.net = FakeNet()
        net.fetch = self.net

    def tearDown(self):
        net.fetch = self.real
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.cache, ignore_errors=True)


# ====================================================================== the core

class Stance(unittest.TestCase):
    def test_rating_words(self):
        cases = {"Buy": "favor", "Strong Buy": "favor", "Outperform": "favor", "Market Outperform": "favor",
                 "Overweight": "favor", "Accumulate": "favor", "Add": "favor", "Positive": "favor",
                 "Hold": "neutral", "Neutral": "neutral", "Equal-Weight": "neutral", "Sector Perform": "neutral",
                 "Market Perform": "neutral", "Peer Perform": "neutral", "In-line": "neutral", "Sector Weight": "neutral",
                 "Sell": "against", "Strong Sell": "against", "Underperform": "against", "Underweight": "against",
                 "Reduce": "against", "Hold &rarr; Buy": "favor", "Buy → Hold": "neutral",
                 "Sector Weight &rarr; Underweight": "against", "": None, None: None, "target raised": None}
        for word, want in cases.items():
            self.assertEqual(C.stance_of(word), want, word)
        self.assertEqual(C.clean_rating("Hold &rarr; Buy"), "Buy")
        self.assertEqual(C.clean_rating("buy"), "Buy")
        self.assertEqual(C.old_rating("Neutral &rarr; Outperform"), "Neutral")

    def test_firm_spellings_are_one_firm(self):
        groups = [("JP MORGAN SECUR", "J.P. Morgan", "JPMorgan", "JP Morgan"),
                  ("B OF A GLBL RES", "Bank of America Securities", "BofA Securities"),
                  ("SANFORD BERNSTE", "Bernstein"), ("Rothschild &amp; Co Redburn", "ROTHSCHILD REDB"),
                  ("Prabhudas Lilladhar", "Prabhudas Lilladher"), ("Emkay Global Financial Services", "Emkay"),
                  ("ICICI Direct", "ICICI Securities"), ("Cantor Fitzgera", "Cantor Fitzgerald"),
                  ("Geojit BNP Paribas", "Geojit")]
        for g in groups:
            self.assertEqual(len({C.firm_key(x) for x in g}), 1, g)
        self.assertNotEqual(C.firm_key("Morgan Stanley"), C.firm_key("JPMorgan"))
        self.assertEqual(C.firm_name("JP MORGAN SECUR"), "JPMorgan")
        self.assertEqual(C.firm_name("Some Unknown Advisors"), "Some Unknown Advisors")   # tidied, never invented


class MergeAndTally(unittest.TestCase):
    NOW = "2026-12-02"

    def test_one_view_per_firm_newest_rated(self):
        vs = [{"firm": "J.P. Morgan", "rating": "Overweight", "target": 1625, "date": "2026-09-03", "kind": "rating", "source": "StockAnalysis"},
              {"firm": "JPMorgan", "rating": None, "target": 1700, "date": "2026-11-20", "kind": "headline", "source": "Mint"},
              {"firm": "Motilal Oswal", "rating": "Buy", "target": 1750, "date": "2026-03-12", "kind": "report"},
              {"firm": "Motilal Oswal", "rating": "Buy", "target": None, "date": "2026-03-30", "kind": "headline"},
              {"firm": "Old Broker", "rating": "Sell", "date": "2025-06-01", "kind": "report"},          # > 1 year: dropped
              {"firm": "Future Broker", "rating": "Buy", "date": "2027-01-01", "kind": "report"}]        # after now: dropped
        m = C.merge_views(vs, now=self.NOW)
        by = {v["firm"]: v for v in m}
        self.assertEqual(set(by), {"JPMorgan", "Motilal Oswal"})
        self.assertEqual((by["JPMorgan"]["rating"], by["JPMorgan"]["date"], by["JPMorgan"]["calls"]), ("Overweight", "2026-09-03", 2))
        self.assertEqual(by["JPMorgan"]["sources"], ["Mint", "StockAnalysis"])
        self.assertEqual(by["Motilal Oswal"]["target"], 1750)            # filled from the firm's call 18 days earlier
        self.assertEqual(by["Motilal Oswal"]["stance"], "favor")
        self.assertEqual([v["date"] for v in m], sorted([v["date"] for v in m], reverse=True))
        self.assertTrue(by["Motilal Oswal"]["stale"])                    # older than 180 days

    def test_tally_indicator_and_targets(self):
        vs = [{"firm": "F%d" % i, "rating": r, "target": t, "date": "2026-11-%02d" % (i + 1), "kind": "rating"}
              for i, (r, t) in enumerate([("Buy", 110), ("Buy", 120), ("Outperform", 130), ("Hold", 100), ("Sell", 80),
                                          ("Buy", 125), ("Overweight", 140), ("Buy", 115), ("Accumulate", 118),
                                          ("Buy", 400)])]
        m = C.merge_views(vs, now=self.NOW)
        t = C.tally(m)
        self.assertEqual((t["n"], t["favor"], t["neutral"], t["against"]), (10, 8, 1, 1))
        ind = C.indicator(t, [{"source": "Big site", "n": 30, "favor": 3, "neutral": 20, "against": 7}])
        self.assertEqual((ind["basis"], ind["n"], ind["favor"], ind["label"], ind["enough"]),
                         ("named", 10, 8, "Strongly in favour", True))       # 10 named views: those are used
        self.assertEqual(ind["net"], 70)
        tg = C.targets(m, last_price=110)
        self.assertEqual(tg["n"], 9)                                         # $400 is over 3x the price: left out
        self.assertEqual(tg["median"], 118)
        self.assertAlmostEqual(tg["upside_pct"], 7.3)
        few = C.indicator({"n": 4, "favor": 2, "neutral": 1, "against": 1, "unrated": 0, "recent": 4},
                          [{"source": "StockAnalysis (S&P Global)", "n": 25, "favor": 24, "neutral": 1, "against": 0}])
        self.assertEqual((few["basis"], few["n"], few["source"]), ("consensus", 25, "StockAnalysis (S&P Global)"))
        self.assertEqual(few["label"], "Strongly in favour")
        self.assertIn("25 analysts counted by StockAnalysis (S&P Global): 24 in favour, 1 neutral, 0 against.", few["text"])
        split = C.indicator({"n": 0, "favor": 0, "neutral": 0, "against": 0, "unrated": 0, "recent": 0},
                            [{"source": "Tickertape (Refinitiv)", "n": 25, "favor": 24, "neutral": None, "against": None}])
        self.assertEqual(split["basis"], "named")         # a count without the against side is shown, not used
        self.assertEqual(split["label"], "Too few views")
        for f, nu, a, want in ((8, 1, 1, "Strongly in favour"), (6, 3, 1, "Mostly in favour"), (3, 4, 3, "Mixed"),
                               (2, 3, 5, "Mostly against"), (1, 2, 7, "Strongly against"), (1, 1, 0, "Too few views")):
            self.assertEqual(C._label(f, nu, a)[0], want, (f, nu, a))

    def test_sources_switch(self):
        self.assertEqual(C.source_ids(""), ("all", set()))
        self.assertEqual(C.source_ids("all"), ("all", set()))
        self.assertEqual(C.source_ids("-finviz, -trendlyne"), ("all", {"finviz", "trendlyne"}))
        self.assertEqual(C.source_ids("nasdaq,headlines"), ("only", {"nasdaq", "headlines"}))
        self.assertEqual(C.source_ids("none"), ("only", set()))
        self.assertFalse(C.enabled("finviz", "-finviz"))
        self.assertTrue(C.enabled("nasdaq", "-finviz"))
        self.assertFalse(C.enabled("finviz", "nasdaq"))
        self.assertFalse(C.enabled("nasdaq", "none"))

    def test_money_format(self):
        self.assertEqual(C._fmt_money(123456.7, "INR"), "₹1,23,456.70")
        self.assertEqual(C._fmt_money(1625, "INR"), "₹1,625.00")
        self.assertEqual(C._fmt_money(1234.5, "USD"), "$1,234.50")


class Parsers(unittest.TestCase):
    def test_parse_js(self):
        self.assertEqual(C.parse_js('{a:1,b:"x:y",c:void 0,d:[{e:null,f:true}],g:\'it\\\'s\'}'),
                         {"a": 1, "b": "x:y", "c": None, "d": [{"e": None, "f": True}], "g": "it's"})

    def test_stockanalysis_nse(self):
        r = C.stockanalysis_parse(_raw("stockanalysis-nse-RELIANCE.html"), currency="INR", url="u")
        c = r["consensus"]
        self.assertEqual((c["n"], c["favor"], c["neutral"], c["against"], c["label"]), (25, 24, 1, 0, "Strong Buy"))
        self.assertEqual((c["target_mean"], c["target_low"], c["target_high"]), (1610.0, 1280.0, 1890.0))
        self.assertEqual(c["source"], "StockAnalysis (S&P Global)")
        firms = [v["firm"] for v in r["views"]]
        self.assertIn("Goldman Sachs", firms)
        gs = next(v for v in r["views"] if v["firm"] == "Goldman Sachs")
        self.assertEqual((gs["rating"], gs["stance"], gs["target"], gs["analyst"]), ("Buy", "favor", 1870.0, "Nikhil Bhandari"))
        self.assertTrue(all(v["analyst"] != "Unknown Analyst" for v in r["views"]))
        self.assertEqual(C.stockanalysis_parse(b"<html>nothing</html>"), {"consensus": None, "views": []})

    def test_google_rss_drops_tip_sites(self):
        items = C.parse_rss(_raw("google-RELIANCE.xml"))
        self.assertGreater(len(items), 10)
        self.assertTrue(all(it["title"] and not it["title"].endswith(" - " + (it["publisher"] or "\0")) for it in items))
        kept, url = C.google_news(lambda u, name=None: _raw("google-RELIANCE.xml"), "q", "IN")
        self.assertTrue(url.startswith("https://news.google.com/rss/search?q=q&hl=en-IN"))
        self.assertFalse([it for it in kept if C.JUNK_PUBLISHERS.search(it["publisher"] or "")])
        self.assertLess(len(kept), len(items) + 1)


class GeminiRead(unittest.TestCase):
    """read(): Gemini picks the analyst calls out of the headlines and sums up; the rules without a key."""

    HEADS = [{"title": "Jefferies upgrades Reliance to Buy, target Rs 1,750", "publisher": "Mint", "date": "2026-11-20", "url": "h1"},
             {"title": "Sensex ends higher led by banks", "publisher": "ET", "date": "2026-11-21", "url": "h2"},
             {"title": "Analysts see more upside in Reliance", "publisher": "BS", "date": "2026-11-22", "url": "h3"}]

    def test_gemini_answer_becomes_views(self):
        answer = {"headline_calls": [
            {"h": 1, "firm": "Jefferies", "rating": "Buy", "stance": "favor", "action": "upgrade", "target": 1750},
            {"h": 3, "firm": "Analysts", "rating": "", "stance": "favor", "action": "none", "target": 0},      # unnamed
            {"h": 9, "firm": "Ghost", "rating": "Buy", "stance": "favor", "action": "none", "target": 0},      # no such h
            {"h": 2, "firm": "Nomura", "rating": "Buy", "stance": "favor", "action": "none", "target": 99999}],  # absurd
            "summary": "Most analysts are positive and the stock will rise.", "favor_points": ["Retail growth"],
            "against_points": []}
        seen = {}

        def fake(prompt, schema, **kw):
            seen["prompt"], seen["system"] = prompt, kw.get("system")
            return answer, {"model": "gemini-test", "cached": False, "seconds": 0.1}
        with mock.patch.object(gemini, "available", return_value=True), \
                mock.patch.object(gemini, "generate_json_meta", side_effect=fake):
            r = C.read("Reliance Industries", "RELIANCE.NS", "NSE", "INR", [], self.HEADS, [], last_price=1350)
        self.assertEqual(r["engine"], "gemini")
        self.assertEqual([c["firm"] for c in r["headline_calls"]], ["Jefferies", "Nomura"])
        j = r["headline_calls"][0]
        self.assertEqual((j["stance"], j["action"], j["target"], j["source"], j["date"], j["kind"]),
                         ("favor", "upgrade", 1750.0, "Mint", "2026-11-20", "headline"))
        self.assertIsNone(r["headline_calls"][1]["target"])               # 99999 is not a target for a ₹1,350 stock
        self.assertNotIn("will", r["summary"].lower())                     # "will rise" -> "could rise"
        self.assertIn("H1. Jefferies upgrades Reliance", seen["prompt"])
        self.assertIn("no forecast of your own", seen["system"])

    def test_rules_without_gemini(self):
        with mock.patch.object(gemini, "available", return_value=False):
            r = C.read("Reliance Industries", "RELIANCE.NS", "NSE", "INR", [], self.HEADS, [], last_price=1350,
                       fallback=A.fallback_calls(1350))
        self.assertEqual(r["engine"], "rules")
        self.assertEqual([(c["firm"], c["stance"], c["target"], c["action"]) for c in r["headline_calls"]],
                         [("Jefferies", "favor", 1750.0, "upgrade")])
        self.assertIsNone(r["summary"])                                    # build_block writes the rules summary

    def test_gemini_failure_falls_back(self):
        with mock.patch.object(gemini, "available", return_value=True), \
                mock.patch.object(gemini, "generate_json_meta", side_effect=gemini.GeminiError("Gemini rate limit (HTTP 429)")):
            r = C.read("Reliance Industries", "RELIANCE.NS", "NSE", "INR", [], self.HEADS, [], fallback=A.fallback_calls(1350))
        self.assertEqual((r["engine"], r["reason"]), ("rules", "Gemini rate limit (HTTP 429)"))
        self.assertEqual(len(r["headline_calls"]), 1)


# ====================================================================== NSE sources

class Trendlyne(unittest.TestCase):
    def test_reliance_reports(self):
        r = A.trendlyne_parse(_raw("trendlyne-RELIANCE.html"), "RELIANCE", url="u")
        self.assertTrue(r["company_ok"])
        self.assertEqual(len(r["views"]), 20)
        self.assertEqual((r["consensus"]["label"], r["consensus"]["target_mean"]), ("Buy", 1610.0))
        first = r["views"][0]
        self.assertEqual((first["firm"], first["date"], first["target"], first["rating"], first["stance"]),
                         ("BOB Capital Markets Ltd.", "2026-06-22", 1610.0, "Buy", "favor"))
        self.assertTrue(first["url"].startswith("https://trendlyne.com/posts/"))
        acts = {v["action"] for v in r["views"]}
        self.assertTrue({"target cut", "target raised", "upgrade", "downgrade"} <= acts, acts)
        pre = [v for v in r["views"] if v.get("note")]
        self.assertTrue(pre and all(v["target"] is None for v in pre))          # pre-bonus targets are not used

    def test_m_and_m_and_wrong_company(self):
        self.assertTrue(A.trendlyne_parse(_raw("trendlyne-M_and_M.html"), "M&M")["company_ok"])
        bad = A.trendlyne_parse(_raw("trendlyne-RELIANCE.html"), "TCS")
        self.assertEqual((bad["company_ok"], bad["views"]), (False, []))

    def test_tickertape(self):
        r = A.tickertape_parse(_raw("tickertape-RELIANCE.html"))
        self.assertEqual((r["consensus"]["n"], r["consensus"]["favor"], r["consensus"]["buy_pct"]), (25, 24, 96.0))
        self.assertIsNone(r["consensus"]["against"])
        self.assertTrue(r["description"].startswith("Reliance Industries Limited is engaged in refining"))
        with self.assertRaises(ValueError):
            A.tickertape_parse("<html></html>")

    def test_et_broker_calls(self):
        calls = [{"broker": "Jefferies", "rating": "Buy", "stance": "buy", "stance_inferred": False, "target": 1700.0,
                  "date": "2026-11-20", "source": "The Economic Times", "url": "https://economictimes.indiatimes.com/x",
                  "title": "Jefferies says buy", "action": None},
                 {"broker": "Brokerages (unnamed)", "stance": "buy", "date": "2026-11-20"},
                 {"broker": "Nomura", "stance": "buy", "stance_inferred": True, "upside_pct": 20, "date": "2026-11-19"}]
        vs = A.from_broker_calls(calls)
        self.assertEqual([(v["firm"], v["stance"]) for v in vs], [("Jefferies", "favor"), ("Nomura", None)])
        self.assertEqual(vs[0]["kind"], "headline")


class NseBlock(Offline):
    def test_reliance_end_to_end(self):
        b = A.analysts("RELIANCE.NS", last_price=1351.0, now="2026-12-02",
                       broker_calls=lambda: [{"broker": "Nomura", "rating": "Buy", "stance": "buy", "target": 1800.0,
                                              "date": "2026-11-28", "source": "The Economic Times", "url": "et"}])
        self.assertTrue(b["available"])
        self.assertEqual((b["market"], b["currency"], b["symbol"]), ("NSE", "INR", "RELIANCE.NS"))
        ok = {s["id"] for s in b["sources"] if s["ok"]}
        self.assertEqual(ok, {"trendlyne", "stockanalysis", "tickertape", "headlines", "et"})
        firms = {v["firm"] for v in b["views"]}
        self.assertTrue({"Goldman Sachs", "JPMorgan", "Jefferies", "Motilal Oswal", "Nomura"} <= firms, firms)
        self.assertGreaterEqual(b["named"]["n"], 10)                         # the user's ask: at least 10 views
        self.assertTrue(b["enough"])
        self.assertEqual(b["indicator"]["basis"], "named")
        self.assertEqual(b["indicator"]["n"], b["named"]["n"])
        self.assertEqual(b["indicator"]["favor"] + b["indicator"]["neutral"] + b["indicator"]["against"], b["named"]["n"])
        self.assertEqual(len({C.firm_key(v["firm"]) for v in b["views"]}), len(b["views"]))      # one per firm
        self.assertEqual(b["summary"]["engine"], "rules")
        self.assertTrue(b["summary"]["text"])
        self.assertIn("never changes a probability", b["note"])
        self.assertTrue(any("GEMINI_API_KEY" in n for n in b["notes"]))
        self.assertEqual(b["profile"]["source"], "Tickertape")
        self.assertEqual({c["provider"] for c in b["consensus"]}, {"stockanalysis", "tickertape", "trendlyne"})
        tg = b["targets"]
        self.assertTrue(tg["low"] <= tg["median"] <= tg["high"])
        json.dumps(b, allow_nan=False)

    def test_sources_fail_soft_and_switch_off(self):
        self.net.fail = ("trendlyne.com", "stockanalysis.com")
        b = A.analysts("RELIANCE.NS", last_price=1351.0, now="2026-12-02")
        bad = {s["id"]: s for s in b["sources"] if not s["ok"]}
        self.assertEqual(set(bad), {"trendlyne", "stockanalysis"})
        self.assertIn("503", bad["trendlyne"]["error"])
        self.assertTrue(b["available"])                                      # Tickertape and headlines answered
        os.environ["NSETRADER_ANALYST_SOURCES"] = "none"
        self.net.fail = ()
        off = A.analysts("RELIANCE.NS", last_price=1351.0, now="2026-12-02")
        self.assertFalse(off["available"])
        self.assertIn("switched off", off["reason"])
        self.assertEqual(off["views"], [])
        os.environ["NSETRADER_ANALYST_SOURCES"] = "-headlines,-tickertape"
        shutil.rmtree(self.cache, ignore_errors=True)
        k = len(self.net.urls)
        some = A.analysts("RELIANCE.NS", last_price=1351.0, now="2026-12-02")
        self.assertTrue(self.net.urls[k:])
        self.assertFalse([u for u in self.net.urls[k:] if "news.google.com" in u or "tickertape" in u])
        self.assertTrue(any("Switched off" in n for n in some["notes"]))

    def test_m_and_m_url_encodes_the_ampersand(self):
        b = A.analysts("M&M.NS", last_price=3400.0, now="2026-12-02")
        self.assertTrue(b["available"])
        self.assertTrue(any("research-reports/stock/M%26M/" in u for u in self.net.urls))
        self.assertTrue(any("quote/nse/M%26M/forecast/" in u for u in self.net.urls))
        self.assertTrue(any(s["id"] == "trendlyne" and s["ok"] for s in b["sources"]))


# ====================================================================== the summary

class Summary(unittest.TestCase):
    FACTS = {"price": "Last ₹1,351.00 (-1.92%)", "verdict": "Overall reading Bullish (agreement Medium)",
             "analysts": "Analysts: Strongly in favour — 11 analysts and brokerages we found by name",
             "analysts_tone": ("positive", "Analysts strongly in favour: 11 of 11 in favour"),
             "odds": "About 15% chance of touching +5% (₹1,418.55) within 1 week"}
    ABOUT = {"text": "Reliance Industries Limited is engaged in refining. It also runs retail.", "source": "Tickertape", "url": "u"}

    def test_rules(self):
        with mock.patch.object(gemini, "available", return_value=False):
            s = stocksummary.summarize(company="Reliance Industries", ticker="RELIANCE.NS", market="NSE India",
                                       currency="Indian rupees", facts=self.FACTS, about=self.ABOUT)
        self.assertEqual(s["engine"], "rules")
        self.assertTrue(s["text"].startswith("Reliance Industries Limited is engaged in refining."))
        self.assertNotIn("It also runs retail", s["text"])                   # one sentence of the description
        self.assertIn("About 15% chance", s["text"])
        self.assertEqual(s["points"], [{"tone": "positive", "text": "Analysts strongly in favour: 11 of 11 in favour"}])
        self.assertEqual(s["note"], stocksummary.NOTE)

    def test_gemini_and_honesty(self):
        seen = {}

        def fake(prompt, schema, **kw):
            seen["prompt"] = prompt
            return ({"summary": "Reliance refines oil. The stock will rise soon.",
                     "points": [{"tone": "positive", "text": "Analysts will stay bullish"}, {"tone": "odd", "text": "x"}]},
                    {"model": "m", "cached": True, "seconds": 0})
        with mock.patch.object(gemini, "available", return_value=True), \
                mock.patch.object(gemini, "generate_json_meta", side_effect=fake):
            s = stocksummary.summarize(company="Reliance Industries", ticker="RELIANCE.NS", market="NSE India",
                                       currency="Indian rupees", facts=self.FACTS, about=self.ABOUT)
        self.assertEqual((s["engine"], s["model"], s["cached"]), ("gemini", "m", True))
        self.assertNotRegex(s["text"] + json.dumps(s["points"]), r"\bwill\b")
        self.assertEqual(len(s["points"]), 1)                                # unknown tones are dropped
        self.assertIn("About 15% chance", seen["prompt"])
        self.assertNotIn("analysts_tone", seen["prompt"])                   # only the plain sentences are sent

    def test_neutral_modules_import_no_nse_module(self):
        # the US package uses these two: they may import only net, env and gemini (docs/design/us.md §1)
        for name in ("analystcore.py", "stocksummary.py"):
            with open(os.path.join(ROOT, "nsetrader", name), encoding="utf-8") as fh:
                src = fh.read()
            mods = set(re.findall(r"^from nsetrader import ([\w, ]+)$", src, re.M))
            used = {m.strip() for line in mods for m in line.split(",")}
            self.assertLessEqual(used, {"env", "gemini", "net"}, (name, used))
            self.assertNotRegex(src, r"^import nsetrader\.|^from nsetrader\.\w+ import", name)


@unittest.skipUnless(LIVE, "live: NSETRADER_LIVE=1")
class Live(unittest.TestCase):
    def test_reliance_live(self):
        b = A.analysts("RELIANCE.NS", last_price=1350.0)
        self.assertTrue(b["available"], b.get("reason"))
        self.assertGreaterEqual(b["indicator"]["n"], 10, b["indicator"])


if __name__ == "__main__":
    unittest.main()
