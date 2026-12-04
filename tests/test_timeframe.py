"""The time frame the reader picks on the Analyze tab, 1 day to 5 years (DESIGN §10.12).

Offline: synthetic bars for outlookcore.span_view, the tests/fixtures/market bars and the StockNet fake of
tests/test_analyze for the end-to-end analysis, the --mock server for the mock path, and the static files for the UI.
The rules under test: up to 3 months the chance is method V's for that horizon; beyond, there is no probability (the
odds answer for 3 months and say so), only the past over the same length of time, described; the time frame sets
the verdict's weights, the summary's lead and the card order, and never changes a probability.
"""

import contextlib
import datetime as dt
import io
import json
import math
import os
import re
import threading
import time
import unittest
from unittest import mock

from nsetrader import analyze as A
from nsetrader import cli, odds, outlook, outlookcore, stocksummary
from tests.test_analyze import Offline, _daily

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "app", "static")
MOCK = os.path.join(ROOT, "app", "mock")
WILL = re.compile(r"\bwill\b", re.I)


def _bars(years, stock_rate, index_rate, start=dt.date(2020, 1, 1), dip=None):
    """Weekday closes growing at `stock_rate` / `index_rate` a year (compounded per session), with an optional
    (from_index, to_index, factor) dip applied to the stock in between."""
    dates, d = [], start
    end = dt.date(start.year + years, start.month, start.day)
    while d <= end:
        if d.weekday() < 5:
            dates.append(d)
        d += dt.timedelta(days=1)
    n = len(dates)
    per = n / float(years)
    closes = [100.0 * (1 + stock_rate) ** (i / per) for i in range(n)]
    index = {x: 1000.0 * (1 + index_rate) ** (i / per) for i, x in enumerate(dates)}
    if dip:
        a, b, f = dip
        closes = [c * f if a <= i <= b else c for i, c in enumerate(closes)]
    return closes, dates, index


# ====================================================================== the past over the time frame

class SpanView(unittest.TestCase):
    def test_five_full_years_against_the_index(self):
        closes, dates, index = _bars(6, 0.10, 0.05)
        v = outlookcore.span_view(closes, dates, index, label="5 years", years=5)
        self.assertTrue(v["available"] and v["full_span"])
        self.assertAlmostEqual(v["yearly_pct"], 10.0, delta=0.3)
        self.assertAlmostEqual(v["index_yearly_pct"], 5.0, delta=0.3)
        self.assertEqual((v["vs_index"], v["tone"]), ("ahead of", "good"))
        self.assertEqual(len(v["years"]), 5)
        self.assertTrue(all(y["return_pct"] > 0 and y["index_return_pct"] > 0 for y in v["years"]))
        self.assertLess(v["years"][0]["from"], v["years"][-1]["from"])          # oldest first
        texts = [r["text"] for r in v["reasons"]]
        self.assertIn("over the past 5 years", texts[0])
        self.assertIn("a year", texts[0])
        self.assertTrue(any(t.startswith("Higher in 5 of 5 years; ahead of NIFTY 50 in 5 of 5") for t in texts), texts)
        self.assertIsNone(v["biggest_fall"])                                   # a straight line never fell
        for t in texts + [v["note"]]:
            self.assertNotRegex(t, WILL)

    def test_the_biggest_fall_and_whether_it_recovered(self):
        closes, dates, index = _bars(2, 0.10, 0.05, dip=(300, 340, 0.6))
        v = outlookcore.span_view(closes, dates, index, label="1 year", years=1, money=lambda x: "₹%.2f" % x)
        f = v["biggest_fall"]
        self.assertLessEqual(f["pct"], -39.0)
        self.assertTrue(f["recovered"])
        fall = [r for r in v["reasons"] if r["key"] == "fall"][0]
        self.assertEqual(fall["tone"], "warn")                                  # 30% or more
        self.assertIn("back above that high", fall["text"])
        self.assertIn("over the past year", v["reasons"][0]["text"])
        self.assertNotIn("a year)", v["reasons"][0]["text"])                    # no yearly rate for one year

    def test_fewer_bars_than_the_time_frame(self):
        closes, dates, index = _bars(2, 0.10, 0.10)
        v = outlookcore.span_view(closes, dates, index, label="5 years", years=5)
        self.assertTrue(v["available"])
        self.assertFalse(v["full_span"])
        self.assertEqual(v["since"], dates[0].isoformat())
        self.assertTrue(v["reasons"][0]["text"].startswith("+"))
        self.assertIn("since", v["reasons"][0]["text"])
        short = [r for r in v["reasons"] if r["key"] == "short_history"]
        self.assertEqual(len(short), 1)
        self.assertIn("not the full 5 years", short[0]["text"])
        self.assertEqual(v["vs_index"], "close to")
        too_few = outlookcore.span_view(closes[:30], dates[:30], index, label="1 year", years=1)
        self.assertFalse(too_few["available"])
        self.assertIn("too little price history", too_few["reason"])

    def test_sessions_for_the_short_time_frames(self):
        closes, dates, index = _bars(1, 0.20, 0.0)
        w = outlookcore.span_view(closes, dates, index, label="1 week", sessions=5)
        self.assertEqual((w["sessions"], w["full_span"]), (5, True))
        self.assertAlmostEqual(w["return_pct"], (closes[-1] / closes[-6] - 1) * 100, places=1)
        self.assertIsNone(w["yearly_pct"])
        self.assertFalse([r for r in w["reasons"] if r["key"] in ("fall", "volatility", "years")])
        self.assertIn("over the last 1 week", w["reasons"][0]["text"])
        no_index = outlookcore.span_view(closes, dates, None, label="1 month", sessions=21)
        self.assertIsNone(no_index["vs_index"])
        self.assertIn("no comparison with NIFTY 50", no_index["reasons"][0]["text"])

    def test_threshold_scales_with_time(self):
        self.assertAlmostEqual(outlookcore.beat_threshold(1.0, True), 5.0)
        self.assertAlmostEqual(outlookcore.beat_threshold(1.0, False), 5.0)
        self.assertAlmostEqual(outlookcore.beat_threshold(5.0, True), 5 / math.sqrt(5))
        self.assertAlmostEqual(outlookcore.beat_threshold(5 / 252.0, False), 5 * math.sqrt(5 / 252.0))

    def test_one_year_is_the_long_term_records_year(self):
        # the page shows one "past year": span_view and long_term both count 252 sessions
        closes, dates, index = _bars(3, 0.08, 0.02)
        v = outlookcore.span_view(closes, dates, index, label="1 year", years=1)
        lt = outlookcore.long_term(closes, dates, index, fund=None)
        one = [r["text"] for r in lt["reasons"] if "over 1 year" in r["text"]][0]
        self.assertTrue(one.startswith(v["return_text"]), (one, v["return_text"]))
        self.assertEqual(v["sessions"], outlookcore.YEAR_SESSIONS)

    def test_nse_wrapper_covers_every_time_frame(self):
        self.assertEqual(tuple(outlook.SPANS), A.HORIZONS)
        for k, (label, sessions, years) in outlook.SPANS.items():
            self.assertEqual(label, A.HORIZON_LABEL[k])
            self.assertTrue((sessions is None) != (years is None), k)
            if k in A.ODDS_HORIZONS:
                self.assertEqual(sessions, odds.horizon(k)[1])                 # the odds' own sessions


# ====================================================================== the verdict's weights

class Weights(unittest.TestCase):
    def test_every_time_frame_has_weights_and_an_order(self):
        self.assertEqual(A.HORIZONS, A.ODDS_HORIZONS + A.LONG_HORIZONS)
        self.assertEqual(set(A.WEIGHTS), set(A.HORIZONS))
        tech = [A.WEIGHTS[k]["technical"] for k in A.HORIZONS]
        fund = [A.WEIGHTS[k]["fundamentals"] for k in A.HORIZONS]
        self.assertEqual(tech, sorted(tech, reverse=True))                     # less chart the longer it is
        self.assertEqual(fund, sorted(fund))                                   # more filings
        for k in A.LONG_HORIZONS:
            w = A.WEIGHTS[k]
            self.assertAlmostEqual(sum(w.values()), 1.0)
            self.assertEqual(max(w, key=w.get), "fundamentals")
            self.assertEqual(A.HORIZON_KIND[k], "long")
        for kind, order in A.CARD_ORDER.items():
            self.assertEqual(sorted(order), sorted(A.CARD_ORDER["mid"]), kind)
        self.assertEqual(A.CARD_ORDER["long"][:3], ("verdict", "outlook", "fundamentals"))
        self.assertEqual(A.CARD_ORDER["near"][:3], ("verdict", "odds", "chart"))


# ====================================================================== end to end (fixtures)

class Analysis(Offline):
    def run_for(self, hz, **kw):
        r = A.analyze("reliance", horizon=hz, **kw)
        self.assertTrue(r["ok"], r)
        self.assertEqual(tuple(r), A.KEYS)
        json.dumps(r, allow_nan=False, ensure_ascii=False)
        return r

    def test_a_long_time_frame_has_no_probability_of_its_own(self):
        r = self.run_for("1y")
        tf, o, v = r["timeframe"], r["odds"], r["verdict"]
        self.assertEqual((tf["key"], tf["label"], tf["kind"], tf["odds_horizon"], tf["odds_cover"]),
                         ("1y", "1 year", "long", "3m", False))
        self.assertEqual(tf["order"], list(A.CARD_ORDER["long"]))
        # the odds answer for 3 months, the furthest they reach, and say so; the numbers are method V's own
        q = o["query"]
        self.assertEqual((q["horizon"], q["asked_horizon"], q["pct"]), ("3m", "1y", 5.0))
        self.assertIn("You picked 1 year. The odds reach 3 months at most", o["horizon_note"])
        direct = odds.odds(_daily("RELIANCE.NS"), query={"pct": 5.0, "horizon": "3m"}, name="Reliance Industries")
        self.assertEqual(q["p_touch"], direct["query"]["p_touch"])
        self.assertEqual(o["touch_up"], direct["touch_up"])
        # the verdict is weighted for 1 year; the time frame names what it leans on
        self.assertEqual(v["horizon"], "1y")
        self.assertEqual({k: p["weight"] for k, p in v["pillars"].items()}, A.WEIGHTS["1y"])
        self.assertIn("leans on the fundamentals (55%) and big money (25%)", tf["text"])
        self.assertTrue(tf["text"].startswith("For 1 year: the chances on this page reach 3 months at most"))
        # the past year, described; no point is a chance for the year
        self.assertTrue(tf["past"]["available"] and tf["past"]["full_span"])
        keys = [p["key"] for p in tf["points"]]
        self.assertEqual(keys[0], "past_return")
        self.assertIn("long_term", keys)
        self.assertIn("fundamentals", keys)
        lv = [p for p in tf["points"] if p["key"] == "levels"]
        self.assertTrue(lv and lv[0]["text"].startswith("The odds stop at 3 months: half of similar past cases"))
        for p in tf["points"]:
            self.assertNotRegex(p["text"], WILL)
            if p["key"] != "levels" and p["key"] != "target":
                self.assertNotRegex(p["text"], r"\d+% chance")
        # the summary leads with the time frame
        s = r["summary"]
        self.assertEqual(s["timeframe"], {"key": "1y", "label": "1 year"})
        self.assertIn("Time frame picked: 1 year (the page has no chance beyond 3 months)", s["text"])
        self.assertNotRegex(s["text"], WILL)
        self.assertTrue(s["points"][0]["text"].startswith("Past 1 year:"))

    def test_five_years_with_two_years_of_bars_says_so(self):
        r = self.run_for("5y")
        past = r["timeframe"]["past"]
        self.assertTrue(past["available"])
        self.assertFalse(past["full_span"])                                    # the fixtures hold about two years
        self.assertTrue(any(p["key"] == "past_short_history" for p in r["timeframe"]["points"]))
        self.assertFalse([n for n in r["data"]["notes"] if "longer daily bars" in n])   # they came back, shorter
        self.assertEqual(r["verdict"]["horizon"], "5y")
        self.assertEqual(r["odds"]["query"]["asked_horizon"], "5y")

    def test_longer_bars_failing_fall_back_to_the_two_years(self):
        real = A.data.get_series

        def flaky(sym, interval, lookback, *a, **kw):
            if lookback == A.SPAN_LOOKBACK_DAYS["3y"]:
                raise A.data.NoData("Moneycontrol: HTTP 503 (test)")
            return real(sym, interval, lookback, *a, **kw)
        with mock.patch.object(A.data, "get_series", flaky):
            r = self.run_for("3y")
        self.assertTrue(r["timeframe"]["past"]["available"])
        self.assertFalse(r["timeframe"]["past"]["full_span"])
        note = [n for n in r["data"]["notes"] if n.startswith("The longer daily bars for 3 years did not come back")]
        self.assertEqual(len(note), 1, r["data"]["notes"])
        self.assertIn("HTTP 503", note[0])
        self.assertTrue(r["odds"]["available"])                                # the rest of the page stands

    def test_a_short_time_frame_quotes_its_own_chance(self):
        r = self.run_for("2w", target_pct=3)
        tf, q = r["timeframe"], r["odds"]["query"]
        self.assertEqual((tf["kind"], tf["odds_horizon"], tf["odds_cover"]), ("near", "2w", True))
        self.assertEqual(q["horizon"], "2w")
        self.assertNotIn("asked_horizon", q)
        self.assertNotIn("horizon_note", r["odds"])
        self.assertEqual(tf["points"][0]["key"], "odds")
        self.assertTrue(tf["points"][0]["text"].startswith(q["text"]))
        self.assertIn(q["base_rate"]["text"], tf["points"][0]["text"])
        conf = r["odds"]["confidence_upside"]["2w"]
        lv = [p for p in tf["points"] if p["key"] == "levels"][0]["text"]
        self.assertIn("%+.1f%%" % conf["50"], lv)
        self.assertIn("within 2 weeks", lv)
        self.assertEqual(tf["text"].split(":")[0], "For 2 weeks")
        self.assertIn("leans on the chart (50%) and the news (20%)", tf["text"])
        self.assertEqual(r["summary"]["timeframe"]["key"], "2w")

    def test_the_time_frame_never_moves_a_probability(self):
        a, b = self.run_for("3m"), self.run_for("5y")
        for key in ("touch_up", "close_up", "touch_down", "confidence_upside", "atr_pct"):
            self.assertEqual(a["odds"][key], b["odds"][key], key)
        self.assertEqual(a["odds"]["query"]["p_touch"], b["odds"]["query"]["p_touch"])

    def test_cli_prints_the_time_frame(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["analyze", "reliance", "--horizon", "5y", "--quiet"])
        self.assertEqual(code, 0, err.getvalue())
        text = out.getvalue()
        self.assertLess(text.index("SUMMARY"), text.index("TIME FRAME (5 years)"))
        self.assertLess(text.index("TIME FRAME (5 years)"), text.index("VERDICT (5 years)"))
        self.assertIn("reach 3 months at most", text)


# ====================================================================== the summary

class Summary(unittest.TestCase):
    FACTS = {"price": "Last ₹100.00", "verdict": "Overall reading Bullish", "odds": "About 30% chance of touching +5%",
             "technical": "Chart Bullish", "fundamentals": "Fundamentals Good (72/100)",
             "long_term": "Long-term record: Mixed record", "timeframe": "Time frame picked: 5 years",
             "timeframe_tone": ("positive", "Past 5 years: +40.0%, ahead of NIFTY 50"),
             "technical_tone": ("positive", "Chart bullish"), "fundamentals_tone": ("positive", "Results good")}

    def setUp(self):
        self.old = os.environ.get("NSETRADER_GEMINI")
        os.environ["NSETRADER_GEMINI"] = "0"

    def tearDown(self):
        if self.old is None:
            os.environ.pop("NSETRADER_GEMINI", None)
        else:
            os.environ["NSETRADER_GEMINI"] = self.old

    def test_rules_follow_the_time_frame(self):
        tf = {"key": "5y", "label": "5 years", "odds_cover": False,
              "order": ("price", "timeframe", "verdict", "long_term", "fundamentals", "odds", "technical"),
              "tones": ("timeframe_tone", "fundamentals_tone")}
        s = stocksummary.summarize(company="X", ticker="X.NS", market="NSE India", currency="Indian rupees",
                                   facts=self.FACTS, timeframe=tf)
        t = s["text"]
        self.assertLess(t.index("Time frame picked"), t.index("Long-term record"))
        self.assertLess(t.index("Long-term record"), t.index("About 30% chance"))
        self.assertEqual([p["text"] for p in s["points"]], ["Past 5 years: +40.0%, ahead of NIFTY 50", "Results good"])
        self.assertEqual(s["timeframe"], {"key": "5y", "label": "5 years"})

    def test_without_a_time_frame_nothing_changes(self):
        s = stocksummary.summarize(company="X", ticker="X", market="US", currency="US dollars", facts=self.FACTS)
        self.assertIsNone(s["timeframe"])
        self.assertNotIn("Time frame picked", s["text"])                       # the old order has no such fact
        self.assertNotIn("Past 5 years", " ".join(p["text"] for p in s["points"]))

    def test_the_prompt_forbids_a_chance_beyond_three_months(self):
        text = stocksummary.TIMEFRAME_PROMPT.format(label="5 years", focus="the past",
                                                    nochance=stocksummary.NO_CHANCE.format(label="5 years"))
        self.assertIn("do not give or invent a chance for 5 years", text)
        self.assertIn("reach 3 months at most", text)


# ====================================================================== the server and the mock

class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.test_server import Client, server
        cls.server = server
        cls.httpd = server.make_server(port=0, mock=True, mock_delay=0.05)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def job(self, body):
        res, doc = self.c.json("POST", "/api/analyze", body)
        self.assertEqual(res.status, 200, doc)
        deadline = time.time() + 15
        while time.time() < deadline:
            _res, job = self.c.json("GET", "/api/job/" + doc["job_id"])
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.05)
        self.fail("the mock job did not finish")

    def test_validation(self):
        p = self.server.parse_analyze_request({"query": "reliance", "horizon": "1Y"})
        self.assertEqual(p["horizon"], "1y")
        self.assertEqual(self.server.ANALYZE_HORIZONS, A.HORIZONS)
        with self.assertRaises(self.server.InputError):
            self.server.parse_us_analyze_request({"query": "apple", "horizon": "1y"})   # US: 1 day to 3 months

    def test_mock_answers_each_time_frame(self):
        r = self.job({"query": "reliance", "horizon": "5y"})["result"]
        self.assertEqual((r["timeframe"]["key"], r["verdict"]["horizon"]), ("5y", "5y"))
        self.assertEqual((r["odds"]["query"]["horizon"], r["odds"]["query"]["asked_horizon"]), ("3m", "5y"))
        self.assertIn("You picked 5 years", r["odds"]["horizon_note"])
        self.assertEqual(r["summary"]["timeframe"]["label"], "5 years")
        r = self.job({"symbol": "M&M.NS", "horizon": "1y", "target_pct": 12})["result"]
        self.assertEqual((r["odds"]["query"]["pct"], r["odds"]["query"]["horizon"]), (12.0, "3m"))
        r = self.job({"query": "reliance"})["result"]
        self.assertEqual(r["timeframe"]["key"], "1w")

    def test_mock_side_files_match_the_engine(self):
        for name in ("analysis_RELIANCE_timeframes.json", "analysis_M_and_M_timeframes.json"):
            with open(os.path.join(MOCK, name), encoding="utf-8") as fh:
                tfs = json.load(fh)
            self.assertEqual(tuple(tfs), A.HORIZONS)
            for hz, x in tfs.items():
                self.assertEqual(set(x), {"timeframe", "verdict", "summary", "odds"})
                self.assertEqual((x["timeframe"]["key"], x["verdict"]["horizon"]), (hz, hz))
                self.assertEqual(x["odds"]["query"]["horizon"], hz if hz in A.ODDS_HORIZONS else "3m")
                self.assertNotRegex(x["timeframe"]["text"] + x["summary"]["text"], WILL)


# ====================================================================== the page

class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def read(name):
            with open(os.path.join(STATIC, name), encoding="utf-8") as f:
                return f.read()
        cls.html, cls.az, cls.an, cls.css = read("index.html"), read("analyze.js"), read("analysts.js"), read("styles.css")

    def test_the_picker_offers_every_time_frame(self):
        vals = re.findall(r'<input type="radio" name="az-hz" value="([0-9a-z]+)"( checked)?>', self.html)
        self.assertEqual(tuple(v for v, _c in vals), A.HORIZONS)
        self.assertEqual([v for v, c in vals if c], ["1w"])
        self.assertIn('<legend class="az-tf__k">Time frame</legend>', self.html)
        self.assertIn("6 months and longer: the stock's past over that time, its results and the analysts (no chance)",
                      self.html)

    def test_the_page_follows_the_time_frame(self):
        for needle in ("function timeframeCard(", "function orderedCards(", "r.timeframe.order", "HZ_TAIL",
                       '"#analyze/" + encSym(r.symbol) + hzSuffix(rhz)', "No chance beyond 3 months",
                       "o.horizon_note", "ODDS_HZ.map((k) => h(\"option\"", "US pages cover 1 day to 3 months",
                       "saveHz(v)"):
            self.assertIn(needle, self.az)
        # the odds question no longer rewrites the verdict: that follows the time frame picked at the top
        self.assertNotIn("Z.result.verdict = res.verdict", self.az)
        self.assertIn('"For " + o.timeframe', self.an)
        for cls in (".az-tf ", ".az-tfc__tiles", ".az-yr ", ".az-grid > .is-wide", ".az-odds__stop"):
            self.assertIn(cls, self.css)
        card = self.az[self.az.index("function timeframeCard("):self.az.index("// \"Your holding\" strip")]
        self.assertNotRegex(card, WILL)


if __name__ == "__main__":
    unittest.main()
