"""nsetrader.newsfeed: one news source (The Economic Times), canonical URLs, dedupe, the seen-store.

Offline on real captures made on 01-Dec-2026 from this network (tests/fixtures/news/: ET section RSS feeds
et-<feed>.xml and the per-company Google News site search gn-et-<CODE>.xml; items trimmed byte for byte).
The network is ETNet, which serves those files by URL; the clock is pinned with NSETRADER_NOW.
Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_newsfeed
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
ETNEWS = os.path.join(ROOT, "tests", "fixtures", "news")
UTC = datetime.timezone.utc
NAMES = {"Reliance Industries": "RELIANCE", "Tata Consultancy Services": "TCS", "Mahindra & Mahindra": "M&M",
         "Bajaj Auto": "BAJAJ-AUTO"}
EMPTY_RSS = b"<?xml version='1.0'?><rss><channel><title>none</title></channel></rss>"
NOW = "2026-12-01 16:30"


def raw(name):
    with open(os.path.join(ETNEWS, name), "rb") as fh:
        return fh.read()


class ETNet(object):
    """net.fetch stand-in: ET section feeds and the ET site search from tests/fixtures/news/."""

    def __init__(self, fail=()):
        self.urls = []
        self.fail = fail

    def __call__(self, url, session=None, **kw):
        self.urls.append(url)
        for frag, exc in self.fail:
            if frag in url:
                raise exc
        u = urllib.parse.unquote_plus(url)
        if "news.google.com" in url:
            for name, code in NAMES.items():
                if '"%s"' % name in u and "site:economictimes.indiatimes.com" in u:
                    return raw(("gn-et-target-%s.xml" if "target price" in u else "gn-et-%s.xml") % code)
            return EMPTY_RSS
        for feed, (path, _) in newsfeed.FEEDS.items():
            if url == newsfeed.ET_HOME + path:
                p = os.path.join(ETNEWS, "et-%s.xml" % feed)
                return raw(p) if os.path.exists(p) else EMPTY_RSS
        raise net.NetError("no fixture for %s" % url, status=404, url=url)


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("NSETRADER_NOW", "NSETRADER_CACHE")}
        self.cache = tempfile.mkdtemp(prefix="newsfeed-")
        os.environ["NSETRADER_CACHE"] = self.cache
        os.environ["NSETRADER_NOW"] = NOW
        self.real_fetch = net.fetch
        self.real_write = net.write_atomic

    def tearDown(self):
        net.fetch = self.real_fetch
        net.write_atomic = self.real_write
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.cache, ignore_errors=True)

    def stub(self, **kw):
        fake = ETNet(**kw)
        net.fetch = fake
        return fake


class Parsing(unittest.TestCase):
    def test_et_section_feed(self):
        items = newsfeed.parse_feed(raw("et-stocks.xml"), origin="et-rss", feed="stocks")
        self.assertEqual(len(items), 18)
        it = items[3]
        self.assertEqual(it["source"], "The Economic Times")
        self.assertEqual(it["publisher"], "The Economic Times")
        self.assertTrue(it["canonical"].startswith("et:"))
        self.assertTrue(it["link"].startswith("https://economictimes.indiatimes.com/"))
        self.assertTrue(it["host_ok"])
        self.assertEqual(it["time"].tzinfo, UTC)
        self.assertTrue(it["summary"])                                    # ET's own description
        self.assertNotIn("<", it["summary"])

    def test_google_site_search(self):
        items = newsfeed.parse_feed(raw("gn-et-BAJAJ-AUTO.xml"), origin="google-site", ticker="BAJAJ-AUTO.NS")
        self.assertTrue(items)
        self.assertTrue(all(i["host_ok"] for i in items))                # every <source url> is an ET host
        hosts = {i["host"] for i in items}
        self.assertIn("economictimes.indiatimes.com", hosts)
        auto = next(i for i in items if i["publisher"] == "ET Auto")
        self.assertFalse(auto["title"].endswith(" - ET Auto"))           # " - Publisher" split off
        self.assertTrue(auto["canonical"].startswith("gn:"))
        self.assertEqual(auto["source"], "The Economic Times")

    def test_other_hosts_are_flagged(self):
        rss = (b"<rss><channel><item><title>Bajaj Auto sales rise - Kalkine</title>"
               b"<link>https://news.google.com/rss/articles/XYZ?oc=5</link><guid>XYZ</guid>"
               b"<pubDate>Tue, 01 Dec 2026 07:19:24 GMT</pubDate>"
               b"<source url=\"https://www.kalkine.co.in\">Kalkine</source></item></channel></rss>")
        it = newsfeed.parse_feed(rss, origin="google-site")[0]
        self.assertFalse(it["host_ok"])
        self.assertEqual(it["title"], "Bajaj Auto sales rise")

    def test_hosts(self):
        for h in ("economictimes.indiatimes.com", "auto.economictimes.indiatimes.com", "m.economictimes.com",
                  "ECONOMICTIMES.INDIATIMES.COM"):
            self.assertTrue(newsfeed.is_et_host(h), h)
        for h in ("economictimes.indiatimes.com.evil.example", "notecomomictimes.com", "livemint.com", "", None):
            self.assertFalse(newsfeed.is_et_host(h), h)

    def test_canonical_and_title_keys(self):
        a = "https://economictimes.indiatimes.com/markets/stocks/news/x-y/articleshow/136316135.cms?utm_source=rss"
        b = "https://m.economictimes.com/markets/stocks/news/x-y/articleshow/136316135.cms"
        self.assertEqual(newsfeed.canonical_id(a), "et:136316135")
        self.assertEqual(newsfeed.canonical_id(b), "et:136316135")
        self.assertEqual(newsfeed.canonical_id("https://economictimes.indiatimes.com/a/slideshow/136316135.cms"),
                         "et:136316135")
        self.assertEqual(newsfeed.canonical_id("https://news.google.com/rss/articles/CBMiabc?oc=5"), "gn:CBMiabc")
        self.assertEqual(newsfeed.canonical_id("https://example.com/a/b/?x=1#f"), "https://example.com/a/b")
        self.assertEqual(newsfeed.title_key("Ambani’s Reliance struggles - The Economic Times"),
                         newsfeed.title_key("Ambani's Reliance struggles"))
        self.assertEqual(newsfeed.title_key("S&amp;P 500   rises!"), "s p 500 rises")

    def test_junk(self):
        for t in ("Mahindra+&+mahindra+financial+services+(m&m+finance) | Tag | bfsi", "DATA INFRASTRUCTURE",
                  "goods and services tax appellate tribunal", "Mahindra & Mahindra Ltd.",
                  "Reliance Industries Share Price Live Updates: Disclosure Under Regulation 30",
                  "Business News Live, Share Market News - Read Latest Finance News, IPO, Mutual Funds News",
                  "Stories by Jserrors | Author | ETLegalWorld", "TECH PICKS INFOSYS SHARE PRICE", ""):
            self.assertTrue(newsfeed.is_junk(t), t)
        for t in ("Bajaj Auto domestic sales rise 9% to 2.24 lakh units in November",
                  "RBI policy: repo rate unchanged", "TCS Q2 results: net profit up 8%"):
            self.assertFalse(newsfeed.is_junk(t), t)

    def test_query(self):
        self.assertEqual(newsfeed.google_site_query("Reliance Industries", "RELIANCE", 30),
                         '"Reliance Industries" OR "RIL" OR "Reliance" site:economictimes.indiatimes.com when:30d')
        self.assertEqual(newsfeed.google_site_query("Tata Consultancy Services", "TCS", 2),
                         '"Tata Consultancy Services" OR "TCS" site:economictimes.indiatimes.com when:2d')
        u = newsfeed.google_site_url("Mahindra & Mahindra", "M&M", 30)
        self.assertIn("q=%22Mahindra+%26+Mahindra%22+OR+%22Mahindra%22+site%3Aeconomictimes.indiatimes.com", u)
        self.assertTrue(u.endswith("&hl=en-IN&gl=IN&ceid=IN:en"))

    def test_dedupe(self):
        t = datetime.datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
        items = [{"id": "et:1", "canonical": "et:1", "kind": "headline", "title": "Bajaj Auto sales rise 9%",
                  "link": "https://economictimes.indiatimes.com/a/articleshow/1.cms", "time": t},
                 {"id": "et:1", "canonical": "et:1", "kind": "headline", "title": "Bajaj Auto sales rise 9 pct",
                  "link": "https://economictimes.indiatimes.com/b/articleshow/1.cms", "time": t},
                 {"id": "gn:z", "canonical": "gn:z", "kind": "headline", "title": "Bajaj Auto sales rise 9%!",
                  "link": "https://news.google.com/rss/articles/z", "time": t},
                 {"id": "nse:1", "kind": "filing", "title": "Copy of Newspaper Publication", "link": "a", "time": t},
                 {"id": "nse:2", "kind": "filing", "title": "Copy of Newspaper Publication", "link": "b", "time": t}]
        counts = {}
        out = newsfeed.dedupe_items(items, counts)
        self.assertEqual([i["id"] for i in out], ["et:1", "nse:1", "nse:2"])   # filings only merge on their id
        self.assertEqual(counts["duplicate"], 2)


class Feeds(Base):
    def test_company_news_is_et_only(self):
        fake = self.stub()
        r = newsfeed.company_news("BAJAJ-AUTO", days=30)
        old = newsfeed.company_news("RELIANCE.NS", days=30)
        self.assertTrue(any("older than 30 days" in n for n in old["notes"]))   # Google ignores when: with site:
        self.assertTrue(r["available"])
        self.assertEqual((r["symbol"], r["name"], r["source"]), ("BAJAJ-AUTO.NS", "Bajaj Auto", "The Economic Times"))
        titles = [i["title"] for i in r["items"]]
        self.assertIn("Bajaj Auto domestic sales rise 9% to 2.24 lakh units in November", titles)
        self.assertEqual(len(titles), len({newsfeed.title_key(t) for t in titles}))
        self.assertTrue(all(i["source"] == "The Economic Times" and newsfeed.is_et_host(i["host"]) for i in r["items"]))
        self.assertTrue(all(i["mentions"] == ["BAJAJ-AUTO.NS"] for i in r["items"]))
        cutoff = datetime.datetime(2026, 11, 1, 11, 0, tzinfo=UTC)
        self.assertTrue(all(i["time"] >= cutoff for i in r["items"]))   # the 2017 results are dropped
        self.assertFalse(any(newsfeed.is_junk(t) for t in titles))
        self.assertTrue(any("tag, keyword or quote pages" in n for n in r["notes"]))
        times = [i["time"] for i in r["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        hosts = {urllib.parse.urlsplit(u).hostname for u in fake.urls}
        self.assertEqual(hosts, {"news.google.com", "economictimes.indiatimes.com"})
        self.assertEqual(sum(1 for u in fake.urls if "news.google.com" in u), 2)     # one search per company

    def test_direct_et_link_wins_over_the_google_copy(self):
        self.stub()
        r = newsfeed.company_news("RELIANCE.NS", days=30)
        lead = [i for i in r["items"] if i["title"].startswith("Reliance, Adani Power among 10 stocks")]
        self.assertEqual(len(lead), 1)
        self.assertEqual(lead[0]["origin"], "et-rss")
        self.assertTrue(lead[0]["link"].startswith("https://economictimes.indiatimes.com/"))

    def test_market_headlines(self):
        self.stub()
        w = newsfeed.market_headlines("world", hours=48)
        self.assertEqual(w["kind"], "world")
        self.assertEqual([f["name"] for f in w["feeds"]], list(newsfeed.WORLD_FEEDS))
        self.assertTrue(all(f["ok"] for f in w["feeds"]))
        self.assertTrue(w["items"])
        times = [i["time"] for i in w["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        i = newsfeed.market_headlines("india", hours=48)
        self.assertGreater(i["counts"].get("duplicate", 0), 0)          # the stocks and markets feeds overlap
        self.assertGreater(i["counts"].get("junk", 0), 0)               # "... Share Price Live Updates" pages
        self.assertFalse(any("Share Price Live" in x["title"] for x in i["items"]))
        with self.assertRaises(ValueError):
            newsfeed.market_headlines("mars")

    def test_a_failed_feed_is_a_note(self):
        self.stub(fail=[("/news/international/", net.NetError("HTTP 503 from x", status=503))])
        w = newsfeed.market_headlines("world", hours=48)
        bad = [f for f in w["feeds"] if not f["ok"]]
        self.assertEqual([f["name"] for f in bad], ["international"])
        self.assertTrue(any("International" in n for n in w["notes"]))
        self.assertTrue(w["items"])

    def test_everything_down(self):
        self.stub(fail=[("", net.NetError("down"))])
        r = newsfeed.company_news("TCS.NS", days=7)
        self.assertFalse(r["available"])
        self.assertEqual(r["items"], [])

    def test_cache_write_failure_is_not_an_error(self):
        self.stub()

        def boom(path, data):
            raise OSError("read-only file system")
        net.write_atomic = boom
        r = newsfeed.company_news("M&M.NS", days=30)
        self.assertTrue(r["available"])
        self.assertTrue(r["items"])


class Seen(Base):
    def test_round_trip_and_expiry(self):
        st = newsfeed.SeenStore()
        it = {"id": "et:5", "canonical": "et:5", "kind": "headline", "title": "Bajaj Auto sales rise 9%"}
        twin = {"id": "gn:q", "canonical": "gn:q", "kind": "headline", "title": "Bajaj Auto sales rise 9%"}
        self.assertFalse(st.is_seen(it))
        st.mark([it])
        self.assertTrue(st.is_seen(twin))                                # same story, other feed
        self.assertTrue(st.save())
        self.assertTrue(os.path.exists(os.path.join(self.cache, "news", "seen.json")))
        again = newsfeed.SeenStore()
        self.assertEqual(again.new_only([it, {"id": "et:6", "kind": "headline", "title": "Other"}])[0]["id"], "et:6")
        os.environ["NSETRADER_NOW"] = "2027-01-15 10:00"
        again.prune()
        self.assertFalse(again.is_seen(it))

    def test_unwritable_store_never_raises(self):
        blocker = os.path.join(self.cache, "file")
        with open(blocker, "w") as fh:
            fh.write("x")
        st = newsfeed.SeenStore(path=os.path.join(blocker, "seen.json"))   # a folder that cannot exist
        st.mark([{"id": "et:1", "kind": "headline", "title": "x"}])
        self.assertFalse(st.save())
        bad = os.path.join(self.cache, "bad.json")
        with open(bad, "w") as fh:
            fh.write("{not json")
        self.assertEqual(newsfeed.SeenStore(path=bad).state["seen"], {})


class NewsBlockSource(Base):
    def test_news_block_uses_one_source(self):
        os.environ["NSETRADER_GEMINI"] = "0"
        try:
            from tests.test_newsscore import FakeNet
            net.fetch = FakeNet()
            r = newsscore.news("BAJAJ-AUTO.NS")
        finally:
            os.environ.pop("NSETRADER_GEMINI", None)
        self.assertTrue(r["available"])
        self.assertEqual({i["source"] for i in r["items"] if i["kind"] == "headline"}, {"The Economic Times"})
        self.assertTrue(all(d["outlets"] == 1 for d in r["drivers"]))
        json.loads(json.dumps(r))


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live_et(self):
        for kind in ("india", "world"):
            r = newsfeed.market_headlines(kind, hours=48)
            self.assertTrue(all(f["ok"] for f in r["feeds"]), r["feeds"])
            self.assertTrue(r["items"], kind)
        r = newsfeed.company_news("RELIANCE.NS", days=30)
        self.assertTrue(r["available"], r["sources"])
        self.assertTrue(all(newsfeed.is_et_host(i["host"]) for i in r["items"]))


if __name__ == "__main__":
    unittest.main()
