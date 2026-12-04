"""The time frame the reader picks on the Analyze tab: General, 1 day to 5 years (DESIGN §10.12).

Offline: synthetic bars for outlookcore.span_view, synthetic fundamentals for nsetrader.scenarios, the
tests/fixtures/market bars and the StockNet fake of tests/test_analyze for the end-to-end analysis, a fake Gemini for
the final analysis, the --mock server for the mock path, and the static files for the UI. The rules under test: up
to 3 months the chance is method V's for that horizon; beyond, there is no probability (the odds answer for 3 months
and say so) and the page looks ahead with scenarios, stated assumptions; General reads the near term and the 3-year
scenarios together; the final analysis never advises; the time frame never changes a probability.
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
from nsetrader import cli, odds, outlook, outlookcore, scenarios, stocksummary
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
        self.assertEqual(tuple(outlook.SPANS), A.ODDS_HORIZONS + A.LONG_HORIZONS)
        for k, (label, sessions, years) in outlook.SPANS.items():
            self.assertEqual(label, A.HORIZON_LABEL[k])
            self.assertTrue((sessions is None) != (years is None), k)
            if k in A.ODDS_HORIZONS:
                self.assertEqual(sessions, odds.horizon(k)[1])                 # the odds' own sessions


# ====================================================================== the scenarios (6 months to 5 years)

def _fund(eps=50.0, profit=(20.0, 22.0, 18.0, 24.0), revenue=(15.0,), pe=None, sector_pe=25.0, roe=20.0, de=0.2):
    qs = []
    for i in range(max(len(profit), len(revenue))):
        qs.append({"period": "Q%d" % i, "profit_yoy_pct": profit[i] if i < len(profit) else None,
                   "rev_yoy_pct": revenue[i] if i < len(revenue) else None})
    return {"available": True, "quarters": qs, "ttm": {"eps": eps},
            "valuation": {"eps_ttm": eps, "pe": pe, "sector_pe": sector_pe, "sector_index": "NIFTY TEST", "roe_pct": roe,
                          "de": de}}


class Scenarios(unittest.TestCase):
    def test_the_arithmetic_is_the_stated_rule(self):
        last = 1000.0
        sc = scenarios.scenarios(_fund(), last, 3)
        self.assertTrue(sc["available"])
        g = sc["growth"]
        self.assertEqual((g["source"], g["quarters"], g["recent_pct"]), ("profit", 4, 21.0))     # median of four
        self.assertAlmostEqual(g["base_pct"], 0.5 * 21 + 0.5 * scenarios.LONG_RUN_GROWTH, places=1)   # 3 years: halfway
        by = {c["key"]: c for c in sc["cases"]}
        pe = last / 50.0
        for key, gr in (("bear", min(g["base_pct"] - 8, g["base_pct"] / 2)), ("base", g["base_pct"]),
                        ("bull", g["base_pct"] + 8)):
            want = 50.0 * (1 + gr / 100.0) ** 3 * pe * scenarios.PE_MULT[key]
            self.assertAlmostEqual(by[key]["price"], want, delta=0.02, msg=key)
        self.assertLess(by["bear"]["price"], by["base"]["price"])
        self.assertLess(by["base"]["price"], by["bull"]["price"])
        # standstill: the growth that keeps the price where it is at the bear P/E
        s = sc["standstill_growth_pct"]
        self.assertAlmostEqual(50.0 * (1 + s / 100.0) ** 3 * pe * 0.75, last, delta=1.0)
        self.assertEqual(sc["sector_case"]["pe"], 25.0)
        self.assertIn("not a forecast and not a chance", sc["note"])
        for t in [sc["text"]] + [d["text"] for d in sc["drivers"]]:
            self.assertNotRegex(t, WILL)
            self.assertNotRegex(t, r"\d+% chance")

    def test_short_time_frames_keep_the_recent_rate_and_caps_hold(self):
        one = scenarios.scenarios(_fund(), 1000.0, 1)
        self.assertEqual(one["growth"]["base_pct"], 21.0)                     # under 3 years: all its weight
        hot = scenarios.scenarios(_fund(profit=(80.0, 90.0)), 1000.0, 1)
        self.assertTrue(hot["growth"]["capped"])
        self.assertEqual(hot["growth"]["base_pct"], scenarios.GROWTH_CAP)
        self.assertIn("capped at +30.0%", hot["growth"]["basis"])

    def test_a_thin_basis_leans_on_the_long_run_rate(self):
        sc = scenarios.scenarios(_fund(profit=(), revenue=(28.0,)), 1000.0, 3)
        g = sc["growth"]
        self.assertEqual((g["source"], g["thin"]), ("revenue", True))
        self.assertAlmostEqual(g["base_pct"], 0.25 * 28 + 0.75 * scenarios.LONG_RUN_GROWTH, places=1)
        growth = [d for d in sc["drivers"] if d["key"] == "growth"][0]
        self.assertEqual(growth["tone"], "warn")
        self.assertIn("thin basis", growth["text"])

    def test_no_scenarios_without_a_profit(self):
        self.assertIn("made a loss", scenarios.scenarios(_fund(eps=-3.0), 1000.0, 3)["reason"])
        self.assertIn("no growth", scenarios.scenarios(_fund(profit=(), revenue=()), 1000.0, 3)["reason"])
        self.assertFalse(scenarios.scenarios({"available": False, "reason": "NSE refused"}, 1000.0, 3)["available"])
        self.assertFalse(scenarios.scenarios(_fund(), None, 3)["available"])

    def test_risks_are_named(self):
        sc = scenarios.scenarios(_fund(roe=6.0, de=1.8, pe=None), 1000.0, 5, targets={"n": 6, "median": 1200.0,
                                                                                         "upside_pct": 20.0})
        keys = {d["key"]: d for d in sc["drivers"]}
        self.assertEqual((keys["roe"]["tone"], keys["debt"]["tone"]), ("warn", "warn"))
        self.assertIn("brokers rarely publish targets beyond a year", keys["target"]["text"])


# ====================================================================== the verdict's weights

class Weights(unittest.TestCase):
    def test_every_time_frame_has_weights_and_an_order(self):
        self.assertEqual(A.HORIZONS, (A.GENERAL,) + A.ODDS_HORIZONS + A.LONG_HORIZONS)
        self.assertEqual(set(A.WEIGHTS), set(A.HORIZONS))
        dated = A.ODDS_HORIZONS + A.LONG_HORIZONS
        tech = [A.WEIGHTS[k]["technical"] for k in dated]
        fund = [A.WEIGHTS[k]["fundamentals"] for k in dated]
        self.assertEqual(tech, sorted(tech, reverse=True))                     # less chart the longer it is
        self.assertEqual(fund, sorted(fund))                                   # more filings
        self.assertEqual(set(A.WEIGHTS[A.GENERAL].values()), {0.25})           # the general view: evenly
        for k in A.LONG_HORIZONS:
            w = A.WEIGHTS[k]
            self.assertAlmostEqual(sum(w.values()), 1.0)
            self.assertEqual(max(w, key=w.get), "fundamentals")
            self.assertEqual(A.HORIZON_KIND[k], "long")
        for kind, order in A.CARD_ORDER.items():
            self.assertEqual(sorted(order), sorted(A.CARD_ORDER["mid"]), kind)
        self.assertEqual(A.CARD_ORDER["long"][:3], ("verdict", "fundamentals", "analysts"))
        self.assertEqual(A.CARD_ORDER["near"][:3], ("verdict", "odds", "chart"))
        self.assertEqual(A.CARD_ORDER["general"][:2], ("verdict", "odds"))
        self.assertIn("the general view", A.verdict({"technical": {"available": True, "score": 70, "label": "x"}},
                                                    A.GENERAL)["text"])


# ====================================================================== end to end (fixtures)

class Analysis(Offline):
    def run_for(self, hz, **kw):
        r = A.analyze("m&m", horizon=hz, **kw)
        self.assertTrue(r["ok"], r)
        self.assertEqual(tuple(r), A.KEYS)
        json.dumps(r, allow_nan=False, ensure_ascii=False)
        return r

    def test_three_years_looks_ahead_with_scenarios(self):
        r = self.run_for("3y")
        tf, o, v = r["timeframe"], r["odds"], r["verdict"]
        self.assertEqual((tf["key"], tf["label"], tf["kind"], tf["odds_horizon"], tf["odds_cover"]),
                         ("3y", "3 years", "long", "3m", False))
        self.assertIsNone(tf["past"])                                          # a look ahead, not the past
        sc = tf["scenarios"]
        self.assertTrue(sc["available"], sc.get("reason"))
        self.assertEqual((sc["years"], [c["key"] for c in sc["cases"]]), (3, ["bear", "base", "bull"]))
        self.assertEqual(sc, scenarios.scenarios(r["fundamentals"], r["price"]["last"], 3,
                                                 targets=r["analysts"].get("targets")))
        self.assertTrue(tf["text"].startswith("For 3 years: the chances on this page reach 3 months at most"))
        self.assertIn(sc["text"], tf["text"])
        self.assertIn("leans on the fundamentals (65%)", tf["text"])
        # the odds answer for 3 months and say so; the numbers are method V's own
        q = o["query"]
        self.assertEqual((q["horizon"], q["asked_horizon"]), ("3m", "3y"))
        self.assertIn("You picked 3 years. The odds reach 3 months at most", o["horizon_note"])
        direct = odds.odds(_daily("M&M.NS"), query={"pct": 5.0, "horizon": "3m"}, name="Mahindra & Mahindra")
        self.assertEqual(o["touch_up"], direct["touch_up"])
        self.assertEqual({k: p["weight"] for k, p in v["pillars"].items()}, A.WEIGHTS["3y"])
        for p in tf["points"]:
            self.assertNotRegex(p["text"], WILL)
            self.assertNotRegex(p["text"], r"\d+% chance")
        s = r["summary"]
        self.assertEqual(s["timeframe"], {"key": "3y", "label": "3 years"})
        self.assertIn("Scenarios (assumptions, not forecasts): In 3 years", s["text"])
        self.assertTrue(s["points"][0]["text"].startswith("Base scenario 3 years:"))

    def test_general_reads_near_and_long_term(self):
        r = self.run_for("general")
        tf, q = r["timeframe"], r["odds"]["query"]
        self.assertEqual((tf["kind"], tf["label"], tf["odds_horizon"]), ("general", "General", "1m"))
        self.assertEqual((q["horizon"], q["asked_horizon"]), ("1m", "general"))
        self.assertIn("General view", r["odds"]["horizon_note"])
        groups = {p["group"] for p in tf["points"]}
        self.assertEqual(groups, {"near", "long"})
        near = [p for p in tf["points"] if p["group"] == "near"]
        self.assertTrue(near[0]["text"].startswith(q["text"]))
        self.assertEqual(tf["scenarios"]["years"], 3)
        self.assertTrue(tf["text"].startswith("General view. Near term: " + q["text"]))
        self.assertIn("all four readings evenly (25% each)", tf["text"])
        self.assertEqual(r["verdict"]["horizon"], "general")
        self.assertIn("Weighted for the general view", r["verdict"]["text"])

    def test_short_time_frames_quote_their_own_chance(self):
        r = self.run_for("2w", target_pct=3)
        tf, q = r["timeframe"], r["odds"]["query"]
        self.assertEqual((tf["kind"], tf["odds_horizon"], tf["odds_cover"]), ("near", "2w", True))
        self.assertIsNone(tf["scenarios"])
        self.assertNotIn("asked_horizon", q)
        self.assertNotIn("horizon_note", r["odds"])
        self.assertEqual(tf["points"][0]["key"], "odds")
        self.assertTrue(tf["points"][0]["text"].startswith(q["text"]))
        conf = r["odds"]["confidence_upside"]["2w"]
        lv = [p for p in tf["points"] if p["key"] == "levels"][0]["text"]
        self.assertIn("%+.1f%%" % conf["50"], lv)
        self.assertIn("leans on the chart (50%) and the news (20%)", tf["text"])

    def test_the_time_frame_never_moves_a_probability(self):
        a, b, c = self.run_for("3m"), self.run_for("5y"), self.run_for("general")
        for key in ("touch_up", "close_up", "touch_down", "confidence_upside", "atr_pct"):
            self.assertEqual(a["odds"][key], b["odds"][key], key)
            self.assertEqual(a["odds"][key], c["odds"][key], key)
        self.assertEqual(a["odds"]["query"]["p_touch"], b["odds"]["query"]["p_touch"])

    def test_the_final_analysis_comes_first(self):
        r = self.run_for("5y")
        s = r["summary"]
        self.assertEqual(s["conclusion_engine"], "rules")                      # NSETRADER_GEMINI=0
        self.assertTrue(s["conclusion"].startswith("Final reading for Mahindra & Mahindra over 5 years: overall reading"))
        self.assertIn("To watch:", s["conclusion"])
        self.assertNotRegex(s["conclusion"], WILL)
        self.assertIn("not advice to buy, sell or hold", s["conclusion_note"])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["analyze", "m&m", "--horizon", "5y", "--quiet"])
        self.assertEqual(code, 0, err.getvalue())
        text = out.getvalue()
        order = ["FINAL ANALYSIS (rules)", "SUMMARY", "TIME FRAME (5 years)", "VERDICT (5 years)"]
        pos = [text.index(x) for x in order]
        self.assertEqual(pos, sorted(pos))


# ====================================================================== the summary and the final analysis

class Summary(unittest.TestCase):
    FACTS = {"price": "Last ₹100.00", "verdict": "Overall reading Bullish (agreement Medium)",
             "odds": "About 30% chance of touching +5%", "technical": "Chart Bullish",
             "fundamentals": "Fundamentals Good (72/100)", "scenarios": "Scenarios (assumptions, not forecasts): ...",
             "timeframe": "Time frame picked: 5 years",
             "timeframe_tone": ("positive", "Base scenario 5 years: ₹180.00 (+80.0%), an assumption"),
             "technical_tone": ("negative", "Chart bearish"), "fundamentals_tone": ("positive", "Results good"),
             "caution": "Debt 1.5 times equity."}
    TF = {"key": "5y", "label": "5 years", "odds_cover": False,
          "order": ("price", "timeframe", "scenarios", "verdict", "fundamentals", "odds", "technical"),
          "tones": ("timeframe_tone", "fundamentals_tone")}

    def setUp(self):
        self.old = os.environ.get("NSETRADER_GEMINI")
        os.environ["NSETRADER_GEMINI"] = "0"

    def tearDown(self):
        if self.old is None:
            os.environ.pop("NSETRADER_GEMINI", None)
        else:
            os.environ["NSETRADER_GEMINI"] = self.old

    def summarize(self, **kw):
        return stocksummary.summarize(company="X Ltd", ticker="X.NS", market="NSE India", currency="Indian rupees",
                                      facts=self.FACTS, **kw)

    def test_rules_follow_the_time_frame(self):
        s = self.summarize(timeframe=self.TF)
        t = s["text"]
        self.assertLess(t.index("Time frame picked"), t.index("Scenarios (assumptions"))
        self.assertLess(t.index("Scenarios (assumptions"), t.index("About 30% chance"))
        self.assertEqual([p["text"] for p in s["points"]],
                         ["Base scenario 5 years: ₹180.00 (+80.0%), an assumption", "Results good"])
        self.assertEqual(s["timeframe"], {"key": "5y", "label": "5 years"})

    def test_the_rules_conclusion(self):
        c = self.summarize(timeframe=self.TF)["conclusion"]
        self.assertEqual(c, "Final reading for X Ltd over 5 years: overall reading Bullish (agreement Medium). "
                            "In favour: base scenario 5 years: ₹180.00 (+80.0%), an assumption; results good. "
                            "Against: chart bearish. To watch: debt 1.5 times equity.")

    def test_without_a_time_frame_nothing_changes(self):
        s = stocksummary.summarize(company="X", ticker="X", market="US", currency="US dollars", facts=self.FACTS)
        self.assertIsNone(s["timeframe"])
        self.assertNotIn("Time frame picked", s["text"])
        self.assertTrue(s["conclusion"].startswith("Final reading for X: overall reading Bullish"))

    def test_gemini_writes_it_and_advice_is_refused(self):
        def fake(answer):
            return lambda prompt, schema, **kw: (dict(answer, summary="A plain summary.", points=[]),
                                                 {"model": "gemini-test", "cached": False})
        good = {"conclusion": "The results and the analysts lean in favour; the chart is weak. Watch the debt."}
        bad = {"conclusion": "Everything lines up, so investors should buy the stock now."}
        with mock.patch.object(stocksummary.gemini, "available", return_value=True):
            with mock.patch.object(stocksummary.gemini, "generate_json_meta", side_effect=fake(good)) as g:
                s = self.summarize(timeframe=self.TF)
            prompt = g.call_args[0][0]
            self.assertIn("conclusion: the final analysis, three or four plain sentences for 5 years", prompt)
            self.assertIn("do not give or invent a chance for 5 years", prompt)
            self.assertEqual((s["conclusion"], s["conclusion_engine"]), (good["conclusion"], "gemini"))
            with mock.patch.object(stocksummary.gemini, "generate_json_meta", side_effect=fake(bad)):
                s = self.summarize(timeframe=self.TF)
            self.assertEqual(s["conclusion_engine"], "rules")                  # advice is never shown
            self.assertTrue(s["conclusion"].startswith("Final reading for X Ltd"))
            self.assertIn("conclusion", stocksummary.SCHEMA["required"])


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
        self.assertEqual(self.server.parse_analyze_request({"query": "tcs", "horizon": "General"})["horizon"], "general")
        self.assertEqual(self.server.ANALYZE_HORIZONS, A.HORIZONS)
        for hz in ("1y", "general"):
            with self.assertRaises(self.server.InputError):
                self.server.parse_us_analyze_request({"query": "apple", "horizon": hz})   # US: 1 day to 3 months

    def test_mock_answers_each_time_frame(self):
        r = self.job({"query": "reliance", "horizon": "3y"})["result"]
        self.assertEqual((r["timeframe"]["key"], r["verdict"]["horizon"]), ("3y", "3y"))
        self.assertTrue(r["timeframe"]["scenarios"]["available"])
        self.assertEqual((r["odds"]["query"]["horizon"], r["odds"]["query"]["asked_horizon"]), ("3m", "3y"))
        self.assertTrue(r["summary"]["conclusion"].startswith("Final reading for Reliance Industries over 3 years"))
        r = self.job({"symbol": "M&M.NS", "horizon": "general", "target_pct": 12})["result"]
        self.assertEqual((r["odds"]["query"]["pct"], r["odds"]["query"]["horizon"]), (12.0, "1m"))
        self.assertEqual(r["timeframe"]["kind"], "general")
        r = self.job({"query": "reliance"})["result"]
        self.assertEqual(r["timeframe"]["key"], "1w")
        self.assertTrue(r["summary"]["conclusion"])

    def test_mock_side_files_match_the_engine(self):
        for name in ("analysis_RELIANCE_timeframes.json", "analysis_M_and_M_timeframes.json"):
            with open(os.path.join(MOCK, name), encoding="utf-8") as fh:
                tfs = json.load(fh)
            self.assertEqual(tuple(tfs), A.HORIZONS)
            for hz, x in tfs.items():
                self.assertEqual(set(x), {"timeframe", "verdict", "summary", "odds"})
                self.assertEqual((x["timeframe"]["key"], x["verdict"]["horizon"]), (hz, hz))
                self.assertEqual(x["odds"]["query"]["horizon"], A._odds_horizon(hz))
                self.assertEqual(bool(x["timeframe"]["scenarios"]), hz in A.LONG_HORIZONS + (A.GENERAL,))
                self.assertNotRegex(x["timeframe"]["text"] + x["summary"]["text"] + x["summary"]["conclusion"], WILL)


# ====================================================================== the page

class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def read(name):
            with open(os.path.join(STATIC, name), encoding="utf-8") as f:
                return f.read()
        cls.html, cls.az, cls.an, cls.css, cls.us = (read("index.html"), read("analyze.js"), read("analysts.js"),
                                                     read("styles.css"), read("us-analyze.js"))

    def test_the_picker_offers_every_time_frame(self):
        vals = re.findall(r'<input type="radio" name="az-hz" value="([0-9a-z]+)"( checked)?>', self.html)
        self.assertEqual(tuple(v for v, _c in vals), A.HORIZONS)
        self.assertEqual([v for v, c in vals if c], ["1w"])
        self.assertIn('<legend class="az-tf__k">Time frame</legend>', self.html)
        self.assertIn("6 months and longer: scenarios from the company's own profit growth and P/E (assumptions, "
                      "never a chance)", self.html)

    def test_the_page_follows_the_time_frame(self):
        for needle in ("function timeframeCard(", "function scenarioTable(", "function orderedCards(",
                       "r.timeframe.order", "HZ_TAIL", '"#analyze/" + encSym(r.symbol) + hzSuffix(rhz)',
                       "Scenarios, not chances", "Chances + scenarios", "o.horizon_note",
                       'ODDS_HZ.map((k) => h("option"', "US pages cover 1 day to 3 months", "saveHz(v)",
                       "AN.finalCard(r.summary, sumOpts)"):
            self.assertIn(needle, self.az)
        self.assertLess(self.az.index("AN.finalCard(r.summary, sumOpts)"), self.az.index("AN.summaryCard(r.summary, sumOpts)"))
        self.assertIn("AN.finalCard(r.summary, opts)", self.us)
        self.assertNotIn("Z.result.verdict = res.verdict", self.az)
        for needle in ("function finalCard(", '"Final analysis"', "not advice to buy, sell or hold"):
            self.assertIn(needle, self.an)
        for cls in (".az-tf ", ".az-scen ", ".an-final ", ".az-grid > .is-wide", ".az-odds__stop", ".seg--first-long"):
            self.assertIn(cls, self.css)
        for gone in (".az-yr", "az-tfc__tiles"):
            self.assertNotIn(gone, self.css + self.az)
        card = self.az[self.az.index("function scenarioTable("):self.az.index("// \"Your holding\" strip")]
        self.assertNotRegex(card, WILL)


if __name__ == "__main__":
    unittest.main()
