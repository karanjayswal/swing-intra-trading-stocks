"""trader-news on NSE: The Economic Times (default since 2026-12-01), the optional multi-outlet Google News RSS
(India edition), NSE corporate announcements (official filings), moves via nsetrader.data.

The Check tests below pin --sources google,nse to keep exercising the multi-outlet captures of 24-Nov-2026; the
EconomicTimes tests run the default (et,nse) on tests/fixtures/news/ (ET captures of 01-Dec-2026).

Offline on real captures in tests/fixtures/skills/trader-news (README.md there has the capture commands):
google-<CODE>.xml (Google News search, 24-Nov-2026), nse-<CODE>.json (NSE corporate announcements
9-Nov to 23-Nov-2026), results/nse-<CODE>.json (TCS 7-10 Oct and M&M 1-8 Nov 2026, the results days)
and nsetrader price fixtures. Clock pinned with --now / NSETRADER_NOW.
Live check (network): NSETRADER_LIVE=1 python3 -m unittest tests.skills.test_news
"""

import datetime
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, ".claude", "skills", "trader-news")
DIR = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-news")
RESULTS = os.path.join(DIR, "results")
ETDIR = os.path.join(ROOT, "tests", "fixtures", "news")
NOW = "2026-11-23 10:00"
UTC = datetime.timezone.utc

_ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None


def setUpModule():
    global _cache_dir
    for k in _ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="news-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir


def tearDownModule():
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_cache_dir, ignore_errors=True)


def _load():
    spec = importlib.util.spec_from_file_location("trader_news_nse", os.path.join(SKILL, "news.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


news = _load()
from nsetrader import net  # noqa: E402


def raw(name, folder=DIR):
    with open(os.path.join(folder, name), "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = news.main(args)
    return code, out.getvalue(), err.getvalue()


WATCH = {"TCS.NS": None, "M&M.NS": None, "BAJAJ-AUTO.NS": None}


class Feeds(unittest.TestCase):
    def test_google_news_rss(self):
        items = news.parse_rss(raw("google-TCS.xml"), "TCS.NS")
        self.assertEqual(len(items), 27)
        first = items[0]
        self.assertEqual(first["publisher"], "Yahoo Finance UK")
        self.assertFalse(first["title"].endswith("Yahoo Finance UK"))     # " - Publisher" split off
        self.assertEqual(first["time"], datetime.datetime(2026, 11, 21, 9, 51, 47, tzinfo=UTC))
        self.assertTrue(first["link"].startswith("https://news.google.com/rss/articles/"))
        self.assertTrue(first["id"].startswith("rss:"))
        self.assertEqual(first["source"], "Google News")

    def test_nse_announcements_replace_8ks(self):
        items = news.parse_nse(raw("nse-TCS.json", RESULTS), "TCS.NS")
        self.assertEqual(len(items), 9)
        res = items[-1]
        self.assertEqual(res["form"], "Outcome of Board Meeting")
        self.assertEqual(res["title"], "Outcome of Board Meeting: The financial results for the period ended "
                                       "September 30, 2026")
        self.assertTrue(res["important"])
        self.assertEqual(res["id"], "nse:" + json.loads(raw("nse-TCS.json", RESULTS))[-1]["seq_id"])
        self.assertTrue(res["link"].startswith("https://nsearchives.nseindia.in/corporate/"))
        # "08-Oct-2026 15:40:12" is IST: 10:10:12 UTC
        self.assertEqual(res["time"], datetime.datetime(2026, 10, 8, 10, 10, 12, tzinfo=UTC))
        self.assertFalse(items[0]["important"])                  # a newspaper copy
        mm = news.parse_nse(raw("nse-M&M.json", RESULTS), "M&M.NS")
        self.assertEqual(len(mm), 17)
        self.assertEqual(mm[0]["company"], "Mahindra & Mahindra Limited")

    def test_times_are_ist(self):
        self.assertEqual(news.parse_nse_time("19-Nov-2026 18:35:25").isoformat(), "2026-11-19T13:05:25+00:00")
        self.assertEqual(news.parse_time("Mon, 23 Nov 2026 07:58:58 GMT").hour, 7)
        self.assertEqual(news.parse_time("2026-11-23T10:00").isoformat(), "2026-11-23T04:30:00+00:00")
        self.assertEqual(news.parse_now("2026-11-23 10:00").isoformat(), "2026-11-23T04:30:00+00:00")
        self.assertEqual(news.parse_now("2026-11-23T04:30:00Z").isoformat(), "2026-11-23T04:30:00+00:00")
        self.assertEqual(news.ist_text(datetime.datetime(2026, 11, 23, 4, 30, tzinfo=UTC)), "2026-11-23 10:00 IST")
        self.assertIsNone(news.parse_time("soon"))
        os.environ["NSETRADER_NOW"] = "2026-11-25 09:20"
        try:
            self.assertEqual(news.parse_now(None).isoformat(), "2026-11-25T03:50:00+00:00")
        finally:
            del os.environ["NSETRADER_NOW"]

    def test_urls(self):
        u = news.google_url("Mahindra & Mahindra", "M&M", 48)
        self.assertTrue(u.startswith("https://news.google.com/rss/search?q=%22Mahindra+%26+Mahindra%22+NSE+when%3A2d"))
        self.assertTrue(u.endswith("&hl=en-IN&gl=IN&ceid=IN:en"))
        now = news.parse_now("2026-11-23 10:00")
        self.assertEqual(news.nse_url("M&M", now, 72),
                         "https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=M%26M"
                         "&from_date=20-11-2026&to_date=23-11-2026")
        self.assertIn("symbol=BAJAJ-AUTO&", news.nse_url("BAJAJ-AUTO", now, 6))
        self.assertIn("s=M%26M.NS&region=IN", news.yahoo_url("M&M.NS"))
        self.assertEqual(news.company_name("TCS.NS"), "Tata Consultancy Services")
        self.assertEqual(news.company_name("M&M.NS"), "Mahindra & Mahindra")
        self.assertEqual(news.company_name("BAJAJ-AUTO.NS"), "Bajaj Auto")

    def test_no_us_sources_left(self):
        with open(os.path.join(SKILL, "news.py"), encoding="utf-8") as fh:
            src = fh.read()
        for word in ("sec.gov", "EDGAR", "New York", "to_eastern", "company_tickers", "region=US"):
            self.assertNotIn(word, src, word)


class Tagging(unittest.TestCase):
    def test_nse_results_day_tags(self):
        items = news.tag(news.parse_nse(raw("nse-TCS.json", RESULTS), "TCS.NS"), {"TCS.NS": None})
        by = {i["form"]: i for i in items}
        self.assertEqual(by["Outcome of Board Meeting"]["tags"], ["results", "board meeting"])
        self.assertEqual(by["Dividend"]["tags"][:2], ["dividend", "board meeting"])
        self.assertIn("results", by["Press Release"]["tags"])          # "... Underpin TCS Q2"
        mm = news.tag(news.parse_nse(raw("nse-M&M.json", RESULTS), "M&M.NS"), {"M&M.NS": None})
        by = {i["form"]: i for i in mm}
        self.assertEqual(by["Credit Rating"]["tags"], ["rating"])
        self.assertEqual(by["Acquisition"]["tags"], ["deal"])
        self.assertIn("people", by["Cessation"]["tags"])
        self.assertIn("people", by["Change in Management"]["tags"])
        self.assertTrue(all(by[k]["important"] for k in ("Credit Rating", "Acquisition", "Cessation")))

    def test_indian_day_trading_tags(self):
        def tags(title):
            it = {"id": "x", "source": "Google News", "kind": "headline", "ticker": "TCS.NS",
                  "title": title, "summary": "", "link": "", "time": None}
            return news.tag([it], {"TCS.NS": None})[0]["tags"]
        self.assertIn("order win", tags("Larsen & Toubro bags ₹2,500 crore order from NHAI"))
        self.assertIn("order win", tags("BEL secures orders worth Rs 572 crore"))
        self.assertIn("block/bulk deal", tags("Promoter sells 2% stake in block deal on NSE"))
        self.assertIn("regulatory", tags("SEBI issues show-cause notice to company"))
        self.assertIn("halt", tags("Stock hits upper circuit; NSE seeks clarification on price movement"))
        self.assertIn("rating", tags("CRISIL reaffirms AAA rating"))
        self.assertIn("analyst", tags("Brokerages raise target price after Q2"))
        self.assertIn("macro", tags("RBI policy: MPC keeps repo rate unchanged; Nifty rises"))
        self.assertIn("capital", tags("Board approves buyback and 1:1 bonus"))
        self.assertEqual(tags("Company shifts registered office"), [])

    def test_touches_by_name_and_code(self):
        def touches(title):
            it = {"id": "x", "source": "Google News", "kind": "headline", "ticker": "TCS.NS",
                  "title": title, "summary": "", "link": "", "time": None}
            return news.tag([it], WATCH)[0]["mentions"]
        self.assertEqual(touches("Nifty IT jumps over 1% as TCS, Tech Mahindra, HCL Tech gain"), ["TCS.NS"])
        self.assertEqual(touches("Mahindra & Mahindra (NSE:M&M) Issues Duplicate Share Certificate Notice"), ["M&M.NS"])
        self.assertEqual(touches("Mahindra Finance NSE:M&MFIN BofA Investor Meet"), [])
        self.assertEqual(touches("Bajaj Auto (NSE:BAJAJ-AUTO) October Sales: Domestic Up 10%"), ["BAJAJ-AUTO.NS"])
        self.assertEqual(touches("Bajaj Finserv Share Price Today"), [])
        self.assertEqual(touches("Tata Consultancy Services Limited (TCS.NS) stock"), ["TCS.NS"])

    def test_google_quote_pages_and_off_topic_results_are_skipped(self):
        notes = []
        items = news.parse_rss(raw("google-M&M.xml"), "M&M.NS")
        kept = news.keep_relevant(news.tag(items, WATCH), notes)
        titles = [i["title"] for i in kept]
        self.assertTrue(all("M&M" in t or "Mahindra & Mahindra" in t for t in titles), titles)
        self.assertFalse(any("Share Price Today" in t for t in titles))
        self.assertFalse(any("Tech Mahindra" in t for t in titles))
        self.assertTrue(any("quote or chart page" in n for n in notes))
        self.assertTrue(any("do not name the company" in n for n in notes))
        nse = news.tag(news.parse_nse(raw("nse-M&M.json"), "M&M.NS"), WATCH)
        self.assertEqual(len(news.keep_relevant(nse, [])), len(nse))         # filings are never filtered

    def test_yahoo_chart_and_quote_pages_are_not_headlines(self):
        for t in ("Tata Consultancy Services Limited (TCS.NS) interactive stock chart – Yahoo Finance",
                  "Tata Consultancy Services Limited (TCS.NS) Stock Price, News, Quote & History - Yahoo Finance",
                  "Mahindra & Mahindra Limited (M&M.NS) Stock Historical Prices & Data - Yahoo Finance",
                  "Bajaj Auto Limited (BAJAJ-AUTO.NS) Stock Chart - Yahoo Finance"):
            self.assertTrue(news.QUOTE_PAGE.search(t), t)
        for t in ("Mahindra & Mahindra (M&M.NS) shares jump after SUV sales - Yahoo Finance",
                  "TCS Q2 results: net profit rises 5% to Rs 12,075 crore", "TCS shares: chart pattern says buy"):
            self.assertFalse(news.QUOTE_PAGE.search(t), t)

    def test_dedupe_merges_the_same_story(self):
        a = news.parse_rss(raw("google-TCS.xml"), "TCS.NS")
        b = news.parse_rss(raw("google-TCS.xml"), "M&M.NS")
        items = news.dedupe(news.tag(a + b, {"TCS.NS": None, "M&M.NS": None}))
        self.assertEqual(len(items), 27)
        self.assertEqual(items[0]["touches"], ["M&M.NS", "TCS.NS"])


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")
        none = os.path.join(self.tmp.name, "none.json")
        self.base = ["--offline", DIR, "--state", self.state, "--now", NOW,
                     "--portfolio", none, "--watchlist", none, "--plan", none, "--sources", "google,nse"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_items_once_newest_first_in_ist(self):
        code, out, err = run(["--tickers", "TCS.NS", "M&M.NS", "BAJAJ-AUTO.NS", "--hours", "72", "--json"] + self.base)
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        times = [i["time"] for i in doc["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue(all(t.endswith("+05:30") for t in times))
        self.assertEqual(doc["checked"], "2026-11-23T10:00:00+05:30")
        self.assertEqual(len(doc["items"]), 6)
        self.assertEqual({i["source"] for i in doc["items"]}, {"Google News", "NSE"})
        self.assertFalse(any(t > "2026-11-23T10:10" for t in times))     # nothing after the pinned clock
        code, out, _ = run(["--tickers", "TCS.NS", "M&M.NS", "BAJAJ-AUTO.NS", "--hours", "72"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)

    def test_text_lines_and_moves(self):
        code, out, err = run(["--tickers", "TCS.NS", "M&M.NS", "--hours", "72", "--dry-run"] + self.base)
        self.assertEqual(code, 0, err)
        self.assertIn("TCS.NS         ₹2,456.20 +3.37% vs previous close ₹2,376.20 at 10:00 IST  MOVING", out)
        self.assertIn("M&M.NS         ₹3,529.50 -0.44% vs previous close ₹3,545.00 at 10:00 IST", out)
        self.assertIn("  2026-11-20 15:19 IST  M&M.NS         NSE filing    Copy of Newspaper Publication", out)
        self.assertIn("via Kalkine India", out)
        self.assertIn("Checked 2026-11-23 10:00 IST", out)
        self.assertIn("Not investment advice", out)
        self.assertNotIn(" ET", out)
        self.assertNotIn(chr(0x2014), out.split("Checked")[1])
        self.assertFalse(os.path.exists(self.state))

    def test_results_day_filings_are_flagged(self):
        base = ["--offline", RESULTS] + self.base[2:]
        base[base.index("--now") + 1] = "2026-10-08 16:00"
        code, out, err = run(["--tickers", "TCS.NS", "--hours", "6", "--no-moves"] + base)
        self.assertEqual(code, 0, err)
        self.assertIn("! 2026-10-08 15:40 IST  TCS.NS         NSE filing    Outcome of Board Meeting: The financial "
                      "results for the period ended September 30, 2026", out)
        self.assertIn("tags: results, board meeting", out)
        self.assertIn("! 2026-10-08 15:42 IST  TCS.NS         NSE filing    Dividend: Board of Directors", out)
        self.assertNotIn("22:38", out)                                    # after the pinned 16:00 clock
        code, out, _ = run(["--tickers", "TCS.NS", "--hours", "6", "--no-moves", "--all", "--dry-run",
                            "--forms", "Dividend"] + base)
        self.assertEqual(len([l for l in out.splitlines() if " NSE filing    " in l]), 1)

    def test_moves_on_a_holiday_say_which_session(self):
        base = list(self.base)
        base[base.index("--now") + 1] = "2026-11-24 10:00"
        code, out, _ = run(["--tickers", "TCS.NS", "--hours", "1", "--dry-run", "--no-sec"] + base)
        self.assertIn("TCS.NS         ₹2,460.00 +3.53% vs previous close ₹2,376.20 at 15:30 IST on 2026-11-23  MOVING", out)
        quiet = {"ticker": "TCS.NS", "price": 100.0, "prev_close": 99.0, "pct": 1.01, "time": None}
        self.assertNotIn("MOVING", news.render_moves([quiet])[0])
        self.assertIn("MOVING", news.render_moves([quiet], move_pct=1.0)[0])

    def test_no_price_fixture_means_no_move_line_and_no_note(self):
        code, out, _ = run(["--tickers", "RELIANCE.NS", "--hours", "72", "--dry-run"] + self.base)
        self.assertNotIn("vs previous close", out)
        self.assertNotIn("note: price", out)
        self.assertIn("RELIANCE.NS", out)

    def test_tickers_from_watchlist_and_plan(self):
        wl = os.path.join(self.tmp.name, "watchlist.json")
        with open(wl, "w") as fh:
            json.dump({"created_by": "trader-scanner", "hits": [{"symbol": "m&m", "setups": ["orb"]}]}, fh)
        plan = os.path.join(self.tmp.name, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"created_by": "trader-exit", "symbol": "TCS.NS"}, fh)
        self.assertEqual(sorted(news.watch_from_files("/nonexistent.json", wl, plan)), ["M&M.NS", "TCS.NS"])
        args = list(self.base)
        args[args.index("--watchlist") + 1] = wl
        code, out, err = run(["--json", "--dry-run", "--hours", "72"] + args)
        self.assertEqual(code, 0, err)
        tickers = {t for i in json.loads(out)["items"] for t in i["touches"]}
        self.assertEqual(tickers, {"M&M.NS"})

    def test_bad_and_missing_tickers(self):
        code, _, err = run(self.base)
        self.assertEqual(code, 2)
        self.assertIn("no tickers", err)
        code, _, err = run(["--tickers", "RELIANCE.BO"] + self.base)
        self.assertEqual(code, 2)
        self.assertIn("BSE", err)

    def test_headlines_only(self):
        code, out, _ = run(["--tickers", "M&M.NS", "--hours", "72", "--dry-run", "--no-sec", "--no-moves"] + self.base)
        self.assertNotIn(" NSE filing    ", out)
        self.assertIn("Google News", out)

    def test_state_forgets_after_30_days(self):
        state = {"seen": {"old": "2026-10-01T10:00:00+05:30", "new": "2026-11-20T10:00:00+05:30"}, "ciks": {"X": "1"}}
        now = news.parse_now(NOW)
        news.remember([], state, now)
        self.assertNotIn("old", state["seen"])
        self.assertIn("new", state["seen"])
        self.assertEqual(state["last_check"], "2026-11-23T10:00:00+05:30")
        self.assertEqual(state["ciks"], {"X": "1"})          # keys from the US version are left alone


class EconomicTimes(unittest.TestCase):
    """The default sources since 2026-12-01: The Economic Times + NSE filings, never repeating an item."""
    NOW = "2026-12-01 16:30"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")
        none = os.path.join(self.tmp.name, "none.json")
        self.base = ["--offline", os.pathsep.join([ETDIR, DIR]), "--state", self.state, "--now", self.NOW,
                     "--portfolio", none, "--watchlist", none, "--plan", none, "--no-moves"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_is_one_source_and_never_repeats(self):
        self.assertEqual(news.DEFAULT_SOURCES, ("et", "nse"))
        code, out, err = run(["--tickers", "BAJAJ-AUTO.NS", "M&M.NS", "--hours", "48", "--json"] + self.base)
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        heads = [i for i in doc["items"] if i["kind"] == "headline"]
        self.assertTrue(heads)
        self.assertEqual({i["source"] for i in heads}, {"The Economic Times"})
        self.assertTrue(all("economictimes" in (i["host"] or "") for i in heads))
        titles = [i["title"] for i in heads]
        self.assertEqual(len(titles), len(set(titles)))                       # one copy per story
        self.assertIn("Bajaj Auto domestic sales rise 9% to 2.24 lakh units in November", titles)
        self.assertFalse(any("| Tag |" in t or "Share Price Live" in t for t in titles))
        code, out, _ = run(["--tickers", "BAJAJ-AUTO.NS", "M&M.NS", "--hours", "48"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)
        code, out, _ = run(["--tickers", "BAJAJ-AUTO.NS", "M&M.NS", "--hours", "48", "--all", "--dry-run"] + self.base)
        self.assertIn("ET            Bajaj Auto domestic sales rise 9%", out)
        self.assertIn("via ET Auto", out)
        self.assertIn("Headlines from The Economic Times", out)

    def test_same_title_from_another_feed_is_not_new(self):
        it = {"id": "et:1", "canonical": "et:1", "kind": "headline", "title": "Bajaj Auto sales rise 9%"}
        twin = {"id": "gn:abc", "canonical": "gn:abc", "kind": "headline", "title": "Bajaj Auto sales rise 9% "}
        state = {}
        now = news.parse_now(self.NOW)
        news.remember([dict(it, time=now)], state, now)
        shown = news.select([dict(twin, time=now, ticker="BAJAJ-AUTO.NS")], state, now)
        self.assertEqual(shown, [])
        filing = {"id": "nse:9", "kind": "filing", "title": "Copy of Newspaper Publication"}
        other = {"id": "nse:10", "kind": "filing", "title": "Copy of Newspaper Publication"}
        news.remember([dict(filing, time=now)], state, now)
        self.assertEqual(len(news.select([dict(other, time=now)], state, now)), 1)   # filings: by id only


class Network(unittest.TestCase):
    """The online path goes through nsetrader.net: NSE with the cookie session, 429s become notes."""

    def setUp(self):
        self.real = net.fetch
        self.calls = []

    def tearDown(self):
        net.fetch = self.real

    def test_sources_and_sessions(self):
        def fake(url, session=None, **kw):
            self.calls.append((url, session))
            if "feeds.finance.yahoo.com" in url:
                raise net.RateLimited("HTTP 429", url=url, host="feeds.finance.yahoo.com")
            if "news.google.com" in url:
                return raw("google-M&M.xml")
            return raw("nse-M&M.json")
        net.fetch = fake
        f = news.Fetcher(pause=0)
        errors = []
        items = news.collect(f, {"M&M.NS": None}, news.parse_now(NOW), sources=("google", "nse", "yahoo"),
                             hours=72, errors=errors)
        urls = [u for u, _ in self.calls]
        self.assertEqual(len(urls), 3)
        self.assertIn("q=%22Mahindra+%26+Mahindra%22+NSE+when%3A3d", urls[0])
        self.assertIn("s=M%26M.NS", urls[1])
        self.assertIn("corporate-announcements?index=equities&symbol=M%26M&from_date=20-11-2026", urls[2])
        self.assertIsNone(self.calls[0][1])
        self.assertIs(self.calls[2][1], net.nse_session())
        self.assertEqual(errors, ["Yahoo Finance headlines for M&M.NS: HTTP 429 (rate limited) from "
                                  "feeds.finance.yahoo.com"])
        self.assertEqual(len([i for i in items if i["source"] == "NSE"]), 10)


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live_feeds(self):
        errors = []
        items = news.collect(news.Fetcher(), {"TCS.NS": None}, news.parse_now(None), hours=72, errors=errors)
        self.assertTrue(items, errors)


if __name__ == "__main__":
    unittest.main()
