"""Analyze a US stock (docs/design/analysts.md §3.2, §5): nsetrader.us.analysts, .odds, .search, .analyze, the CLI
and the server's /api/us-search and /api/us-analyze (real mode offline, and --mock).

Offline: tests/fixtures/us (prices incl. SPY, SEC company facts, Berkshire's 13F, Nasdaq RSS) and
tests/fixtures/us/analysts (Nasdaq analyst answers, Finviz rating events, StockAnalysis, Zacks, Google News; captured
2 Dec 2026), clock pinned to Tue 1 Dec 2026 10:00 ET. Gemini off.
Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_us_analyze
"""

import contextlib
import functools
import importlib.util
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from nsetrader.us import analysts as UA
from nsetrader.us import analyze as UZ
from nsetrader.us import cli as ucli
from nsetrader.us import odds as UO
from nsetrader.us import prices, search
from nsetrader.us.sources import Source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "us")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"
NOW = "2026-12-01 10:00"


def _raw(*parts):
    with open(os.path.join(FIX, *parts), "rb") as fh:
        return fh.read()


class _Env(unittest.TestCase):
    KEYS = ("NSETRADER_CACHE", "NSETRADER_GEMINI", "NSETRADER_ANALYST_SOURCES")

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in self.KEYS}
        self.cache = tempfile.mkdtemp(prefix="us-analyze-")
        os.environ.update(NSETRADER_CACHE=self.cache, NSETRADER_GEMINI="0")
        os.environ.pop("NSETRADER_ANALYST_SOURCES", None)

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.cache, ignore_errors=True)


# ====================================================================== sources

class Parsers(unittest.TestCase):
    def test_nasdaq(self):
        cons, views, covering, mean = UA.nasdaq_views(json.loads(_raw("analysts", "nasdaq-targetprice-AAPL.json")),
                                                      json.loads(_raw("analysts", "nasdaq-ratings-AAPL.json")))
        self.assertEqual((cons["n"], cons["buy"], cons["hold"], cons["sell"]), (28, 15, 7, 6))
        self.assertEqual((cons["favor"], cons["neutral"], cons["against"], cons["label"]), (15, 7, 6, "Hold"))
        self.assertEqual((cons["target_mean"], cons["target_low"], cons["target_high"]), (346.9, 261.0, 425.0))
        self.assertEqual(cons["covering"], 29)
        self.assertEqual(len(covering), 29)
        self.assertIn("JPMorgan", covering)
        self.assertIn("Bernstein", covering)
        self.assertEqual(views, [])                                  # no upgrades listed that day
        none = UA.nasdaq_views({"data": None, "status": {"bCodeMessage": [{"errorMessage": "Symbol not exists."}]}}, {})
        self.assertEqual(none[:3], (None, [], []))
        self.assertEqual(UA._nq_error({"status": {"bCodeMessage": [{"errorMessage": "Symbol not exists."}]}}),
                         "Symbol not exists.")

    def test_finviz(self):
        vs = UA.finviz_parse(_raw("analysts", "finviz-AAPL.html"), url="u")
        self.assertGreaterEqual(len(vs), 20)
        self.assertEqual([v["date"] for v in vs], sorted([v["date"] for v in vs], reverse=True))
        cr = next(v for v in vs if v["firm"] == "China Renaissance")
        self.assertEqual((cr["action"], cr["rating"], cr["prev_rating"], cr["stance"], cr["target"]),
                         ("upgrade", "Buy", "Hold", "favor", 425.0))
        jp = next(v for v in vs if v["firm"] == "JP Morgan")
        self.assertEqual((jp["action"], jp["prev_target"], jp["target"]), ("target raised", 315.0, 325.0))
        self.assertTrue(any("&" in v["firm"] and "&amp;" not in v["firm"] for v in vs))

    def test_stockanalysis_us_and_zacks(self):
        from nsetrader import analystcore as C
        r = C.stockanalysis_parse(_raw("analysts", "stockanalysis-AAPL.html"), currency="USD")
        self.assertEqual((r["consensus"]["n"], r["consensus"]["favor"], r["consensus"]["label"]), (44, 26, "Buy"))
        self.assertEqual(r["consensus"]["target_mean"], 347.36)
        self.assertEqual(r["views"][0]["firm"], "Bernstein")
        self.assertEqual(r["views"][0]["analyst"], "Mark Li")
        z = UA.zacks_view(json.loads(_raw("analysts", "zacks-AAPL.json")), "AAPL")
        self.assertEqual((z["firm"], z["stance"], z["kind"]), ("Zacks", "neutral", "quant"))
        self.assertIn("Zacks Rank #3", z["rating"])
        self.assertIsNone(UA.zacks_view({"AAPL": {"zacks_rank": ""}}, "AAPL"))

    def test_rules_extractor(self):
        ex = UA.extract_calls
        self.assertEqual(ex("Apple Price Target Raised to $380.00/Share From $370.00 by Bernstein", 351)[0],
                         {"firm": "Bernstein", "analyst": None, "rating": None, "stance": None, "action": "target raised",
                          "target": 380.0, "prev_target": None})
        c = ex("Evercore just slashed its NVDA price target 60% — from $465 to $186 — after Huang quit", 180)[0]
        self.assertEqual((c["firm"], c["action"], c["target"]), ("Evercore ISI", "target cut", 186.0))
        c = ex("HSBC reiterates Buy rating on Apple stock, keeps $366 price target", 351)[0]
        self.assertEqual((c["firm"], c["rating"], c["stance"], c["action"]), ("HSBC", "Buy", "favor", "maintain"))
        c = ex("Morgan Stanley downgrades Tesla to Underweight", 400)[0]
        self.assertEqual((c["action"], c["stance"]), ("downgrade", "against"))
        self.assertEqual(ex("We're Trimming Our Apple Price Target After Earnings", 351), [])      # a writer's own view
        self.assertEqual(ex("Is Apple a buy before earnings?", 351), [])
        self.assertEqual(ex("Apple stock hits record high", 351), [])                             # no firm named


class Odds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = Source(offline=FIX)
        cls.bars = prices.load("AAPL", now=NOW, source=src)
        cls.spy = prices.load("SPY", now=NOW, source=src, assetclass="etf")

    def test_grid_is_monotone_and_deterministic(self):
        o = UO.odds(self.bars, base_bars=self.spy, n=1500)
        self.assertEqual([h["key"] for h in o["horizons"]], ["1d", "1w", "2w", "1m", "3m"])
        for kind in ("touch_up", "close_up", "touch_down"):
            for key, cells in o[kind].items():
                ps = [c["p"] for c in cells]
                self.assertEqual(ps, sorted(ps, reverse=True), (kind, key))        # a bigger move is never likelier
                self.assertTrue(all(0 <= p <= 1 for p in ps))
        for x in range(len(UO.THRESHOLDS)):                                         # a longer window is never less likely
            ps = [o["touch_up"][k][x]["p"] for k in ("1d", "1w", "2w", "1m", "3m")]
            self.assertEqual(ps, sorted(ps), x)
            self.assertTrue(all(o["close_up"][k][x]["p"] <= o["touch_up"][k][x]["p"] for k in ("1d", "1w", "3m")))
        for key, c in o["confidence_upside"].items():
            self.assertLessEqual(c["80"], c["50"])
            self.assertLessEqual(c["50"], c["20"])
        self.assertEqual(UO.odds(self.bars, base_bars=self.spy, n=1500)["touch_up"], o["touch_up"])   # same seed
        q = o["query"]
        self.assertEqual((q["pct"], q["horizon"], q["default"]), (5.0, "1w", True))
        self.assertRegex(q["text"], r"^(About \d+%|Under 3%|Over 97%) chance of touching \+5% \(\$[\d,]+\.\d\d\) within 1 week")
        self.assertIn("SPY", q["base_rate"]["text"])
        self.assertIn("not a calibrated forecast", o["calibration"]["note"])
        self.assertNotIn(" will ", json.dumps(o).lower())
        h = UO.history_rate(self.bars, 5, 5)
        self.assertEqual(h["n"], len(self.bars) - 5)
        self.assertTrue(0 <= h["rate"] <= 1)
        with self.assertRaises(ValueError):
            UO.odds(self.bars, query={"pct": 5, "horizon": "6m"})


class Search(unittest.TestCase):
    def test_resolve(self):
        src = Source(offline=FIX)
        for q, want in (("apple", "AAPL"), ("AAPL", "AAPL"), ("aapl", "AAPL"), ("brk-b", "BRK.B"), ("BRK/B", "BRK.B"),
                        ("google", "GOOGL"), ("berkshire hathaway", "BRK.B"), ("Johnson", "JNJ"), ("jp morgan", "JPM")):
            r = search.resolve(q, source=src)
            self.assertEqual((r["status"], r["ticker"]), ("ok", want), q)
        self.assertEqual(search.resolve("qqzzx", source=src)["status"], "not_found")
        amb = search.resolve("micro", source=src)
        self.assertEqual(amb["status"], "ambiguous")
        self.assertTrue({"MSFT", "MU"} <= {a["ticker"] for a in amb["alternatives"]})


# ====================================================================== the block and the page

class UsBlock(_Env):
    def test_aapl_block_offline(self):
        b = UA.analysts("AAPL", name="Apple Inc.", last_price=354.0, now="2026-12-01", source=Source(offline=FIX))
        self.assertTrue(b["available"])
        self.assertEqual((b["market"], b["currency"]), ("US", "USD"))
        self.assertEqual({s["id"] for s in b["sources"] if s["ok"]},
                         {"nasdaq", "finviz", "stockanalysis", "zacks", "headlines"})
        self.assertGreaterEqual(b["named"]["n"], 10)
        self.assertTrue(b["enough"])
        self.assertEqual(b["indicator"]["basis"], "named")
        self.assertEqual({c["provider"] for c in b["consensus"]}, {"nasdaq", "stockanalysis"})
        self.assertEqual(len(b["covering"]), 29)
        self.assertNotIn("₹", json.dumps(b, ensure_ascii=False))
        self.assertIn("never changes a probability", b["note"])

    def test_switch_off(self):
        os.environ["NSETRADER_ANALYST_SOURCES"] = "-finviz,-stockanalysis"
        b = UA.analysts("AAPL", name="Apple Inc.", last_price=354.0, now="2026-12-01", source=Source(offline=FIX))
        self.assertFalse({"finviz", "stockanalysis"} & {s["id"] for s in b["sources"]})
        self.assertTrue(any("Switched off" in n for n in b["notes"]))


class Page(_Env):
    @classmethod
    def setUpClass(cls):
        saved = os.environ.get("NSETRADER_GEMINI")
        os.environ["NSETRADER_GEMINI"] = "0"
        cls.stages = []
        cls.r = UZ.analyze("apple", offline=FIX, now=NOW, progress=lambda s, d, n, m: cls.stages.append(s))
        if saved is None:
            os.environ.pop("NSETRADER_GEMINI", None)
        else:
            os.environ["NSETRADER_GEMINI"] = saved

    def test_shape(self):
        r = self.r
        self.assertEqual(tuple(r), UZ.KEYS)
        self.assertTrue(r["ok"])
        self.assertEqual((r["kind"], r["market"], r["ticker"], r["name"]), ("us-analysis", "US", "AAPL", "Apple Inc."))
        seen = []
        for s in self.stages:
            if s not in seen:
                seen.append(s)
        self.assertEqual(tuple(seen), UZ.STAGES)
        json.dumps(r, allow_nan=False, default=str)
        self.assertNotIn("₹", json.dumps(r, ensure_ascii=False, default=str))
        self.assertIn("SEC- or FINRA-registered", r["disclaimer"])
        self.assertIn("Liberalised Remittance Scheme", r["notes"]["lrs"])

    def test_blocks(self):
        r = self.r
        p = r["price"]
        self.assertEqual((p["last"], p["date"], p["currency"]), (354.0, "2026-11-30", "USD"))
        self.assertIn("ET", p["as_of_text"])
        self.assertIn("IST", p["as_of_text"])
        self.assertTrue(r["technical"]["available"])
        self.assertIn(r["technical"]["label"], ("Bullish", "Neutral", "Bearish"))
        self.assertTrue(r["odds"]["available"])
        self.assertTrue(r["fundamentals"]["available"])
        self.assertTrue(r["copycat"]["available"])
        self.assertTrue(r["news"]["available"])
        self.assertTrue(r["analysts"]["available"])
        self.assertEqual(len(r["chart"]["bars"]), UZ.CHART_BARS)
        self.assertEqual(r["chart"]["bars"][-1]["time"], "2026-11-30")
        v = r["verdict"]
        self.assertIn(v["label"], ("Bullish", "Neutral", "Bearish"))
        self.assertIn("never change them", v["honesty"])
        self.assertNotIn("analysts", v["parts"])                       # analysts are shown apart, they do not vote
        s = r["summary"]
        self.assertEqual(s["engine"], "rules")
        self.assertTrue(s["text"].startswith("Apple revolutionized personal technology"))
        self.assertEqual(s["about"]["source"], "Nasdaq")

    def test_smc_in_dollars_never_changes_the_odds(self):
        sm = self.r["smc"]
        self.assertTrue(sm["available"], sm.get("reason"))
        self.assertEqual(sm["timeframe"], "1d")
        self.assertIn(sm["bias"], ("bullish", "bearish", "neutral"))
        self.assertTrue(sm["summary"].endswith(sm["evidence_note"]))
        self.assertIn("not been tested on US history", sm["evidence_note"])
        self.assertIn("$", sm["summary"])
        blob = json.dumps(sm, ensure_ascii=False)
        self.assertNotIn("₹", blob)
        times = {b["time"] for b in self.r["chart"]["bars"]}
        draw = sm["drawables"]["1d"]
        self.assertTrue(draw)
        for d in draw:                                                   # the overlay sits on the chart's bars
            for k in ("from", "time"):
                if d.get(k):
                    self.assertIn(d[k], times, d)
        self.assertNotIn("smc", self.r["verdict"]["parts"])
        from nsetrader.us import smc as usmc
        bars = prices.load("AAPL", now=NOW, source=Source(offline=FIX))
        again = usmc.analyze(bars)
        self.assertEqual(again["drawables"], sm["drawables"])
        self.assertFalse(usmc.analyze(None)["available"])
        # the NSE text is untouched by the dollar wording (a context, per thread)
        from nsetrader import smc as nsmc
        self.assertEqual(nsmc._inr(1234.5), "₹1,234.50")
        with nsmc.money_format(lambda x: "$%.2f" % x):
            self.assertEqual(nsmc._inr(1234.5), "$1234.50")
        self.assertEqual(nsmc._inr(1234.5), "₹1,234.50")

    def test_analysts_never_change_the_odds(self):
        os.environ["NSETRADER_ANALYST_SOURCES"] = "none"
        r2 = UZ.analyze("AAPL", offline=FIX, now=NOW)
        self.assertFalse(r2["analysts"]["available"])
        self.assertEqual(r2["odds"]["touch_up"], self.r["odds"]["touch_up"])
        self.assertEqual(r2["odds"]["query"]["p_touch"], self.r["odds"]["query"]["p_touch"])
        self.assertEqual(r2["verdict"]["label"], self.r["verdict"]["label"])

    def test_question_and_bad_input(self):
        r = UZ.analyze("AAPL", offline=FIX, now=NOW, target_pct=3, horizon="1m")
        q = r["odds"]["query"]
        self.assertEqual((q["pct"], q["horizon"], q["default"]), (3.0, "1m", False))
        for args in ({"query": ""}, {"query": "AAPL", "horizon": "6m"}, {"query": "AAPL", "target_pct": 0},
                     {"query": "AAPL", "target_pct": 80}):
            with self.assertRaises(UZ.AnalyzeError):
                UZ.analyze(args.pop("query"), offline=FIX, now=NOW, **args)
        nf = UZ.analyze("qqzzx", offline=FIX, now=NOW)
        self.assertEqual((nf["ok"], nf["reason"], nf["kind"]), (False, "not_found", "us-analysis"))
        amb = UZ.analyze("micro", offline=FIX, now=NOW)
        self.assertEqual(amb["reason"], "ambiguous")

    def test_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ucli.main(["analyze", "apple", "--offline", FIX, "--now", NOW, "--quiet"])
        self.assertEqual(code, 0, err.getvalue())
        text = out.getvalue()
        order = ["Apple Inc. (AAPL)", "SUMMARY", "WHAT ANALYSTS SAY", "VERDICT", "HOW FAR COULD IT GO?", "TECHNICAL + SMC",
                 "FUNDAMENTALS (SEC)", "13F FILERS", "NEWS", "Educational tool"]
        pos = [text.index(x) for x in order]
        self.assertEqual(pos, sorted(pos))
        self.assertNotRegex(text.lower(), r"\bwill (rise|hit|reach|go)\b")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ucli.main(["analyze", "qqzzx", "--offline", FIX, "--quiet"]), 3)
            self.assertEqual(ucli.main(["analyze", "aapl", "--offline", FIX, "--horizon", "6m", "--quiet"]), 2)


# ====================================================================== the server

def _load_server():
    spec = importlib.util.spec_from_file_location("nsetrader_app_server_us_analyze", os.path.join(ROOT, "app", "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = _load_server()


class _Server(object):
    def __init__(self, mock_mode):
        self.httpd = server.make_server(port=0, mock=mock_mode, mock_delay=0.1)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def call(self, method, path, body=None):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % self.port}
        conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=headers)
        res = conn.getresponse()
        doc = json.loads(res.read() or b"null")
        conn.close()
        return res.status, doc

    def wait(self, job_id, timeout=120):
        deadline = time.time() + timeout
        while time.time() < deadline:
            _s, job = self.call("GET", "/api/job/" + job_id)
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.05)
        raise AssertionError("job did not finish")

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ServerReal(_Env):
    @classmethod
    def setUpClass(cls):
        cls.s = _Server(False)

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_us_analyze_job(self):
        with mock.patch.object(UZ, "analyze", functools.partial(UZ.analyze, offline=FIX, now=NOW)):
            st, doc = self.s.call("POST", "/api/us-analyze", {"query": "apple", "target_pct": 4, "horizon": "2w"})
            self.assertEqual(st, 200, doc)
            job = self.s.wait(doc["job_id"])
        self.assertEqual(job["state"], "done", job.get("error"))
        r = job["result"]
        self.assertEqual((r["kind"], r["ticker"], r["odds"]["query"]["pct"], r["odds"]["query"]["horizon"]),
                         ("us-analysis", "AAPL", 4, "2w"))
        self.assertTrue(set(job["progress"]) >= {"stage"})
        self.assertIn(job["progress"]["stage"], server.US_ANALYZE_STAGES)

    def test_validation(self):
        for body, field in (({}, "query"), ({"ticker": "AAPL!"}, "ticker"), ({"query": "apple", "horizon": "6m"}, "horizon"),
                            ({"query": "apple", "target_pct": 70}, "target_pct"), ({"query": "x" * 61}, "query"),
                            ({"ticker": 5}, "ticker")):
            st, doc = self.s.call("POST", "/api/us-analyze", body)
            self.assertEqual((st, doc.get("field")), (400, field), body)
        st, _ = self.s.call("GET", "/api/us-analyze")
        self.assertEqual(st, 405)
        self.assertEqual(server.parse_us_analyze_request({"ticker": "brk-b"})["ticker"], "BRK.B")


class ServerMock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = _Server(True)

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_search_and_sample(self):
        st, doc = self.s.call("GET", "/api/us-search?q=apple&limit=3")
        self.assertEqual(st, 200)
        self.assertEqual(doc["results"][0]["ticker"], "AAPL")
        self.assertLessEqual(len(doc["results"]), 3)
        self.assertEqual(set(doc["results"][0]), {"ticker", "name", "sector", "match", "score", "in_universe"})
        st, doc = self.s.call("GET", "/api/us-search?q=&limit=3")
        self.assertEqual((st, doc["field"]), (400, "q"))
        st, doc = self.s.call("GET", "/api/us-search?q=a&limit=99")
        self.assertEqual((st, doc["field"]), (400, "limit"))
        st, doc = self.s.call("POST", "/api/us-analyze", {"query": "apple"})
        job = self.s.wait(doc["job_id"])
        self.assertEqual(job["state"], "done", job.get("error"))
        self.assertEqual((job["result"]["kind"], job["result"]["ticker"]), ("us-analysis", "AAPL"))
        self.assertEqual(tuple(job["result"]), UZ.KEYS)
        st, doc = self.s.call("POST", "/api/us-analyze", {"query": "msft"})
        job = self.s.wait(doc["job_id"])
        self.assertEqual(job["state"], "error")
        self.assertIn("AAPL only", job["error"])
        st, doc = self.s.call("POST", "/api/us-analyze", {"query": "qqzzx"})
        job = self.s.wait(doc["job_id"])
        self.assertEqual((job["result"]["ok"], job["result"]["reason"]), (False, "not_found"))

    def test_nse_samples_carry_analysts_and_summary(self):
        from nsetrader import analyze as A
        for name in ("analysis_RELIANCE.json", "analysis_M_and_M.json"):
            with open(os.path.join(ROOT, "app", "mock", name), encoding="utf-8") as fh:
                r = json.load(fh)
            self.assertEqual(tuple(r), A.KEYS, name)
            an = r["analysts"]
            self.assertTrue(an["available"], name)
            self.assertGreaterEqual(an["indicator"]["n"], 10, name)
            self.assertIn("never changes a probability", an["note"])
            self.assertTrue(r["summary"]["text"])
            self.assertIn("never changes a probability", r["summary"]["note"])


@unittest.skipUnless(LIVE, "live: NSETRADER_LIVE=1")
class Live(unittest.TestCase):
    def test_aapl_live(self):
        r = UZ.analyze("AAPL")
        self.assertTrue(r["ok"])
        self.assertTrue(r["analysts"]["available"], r["analysts"].get("reason"))
        self.assertGreaterEqual(r["analysts"]["indicator"]["n"], 10)


if __name__ == "__main__":
    unittest.main()
