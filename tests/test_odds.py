"""nsetrader.odds (method V) and scripts/build_excursion_tables.py.

Offline: the shipped tables (nsetrader/data/excursion_tables.json), the NIFTY 50 daily fixtures in
tests/fixtures/market (23-Nov-2026 close) and synthetic series. The clock is pinned with NSETRADER_NOW.

Known values come from two places:
  * the method doc (docs/research/stock-analysis-method.md §1.6, Appendix A), built from 152 stocks:
    the shipped tables (475 NIFTY 500 stocks) must agree within the stated tolerances;
  * the shipped tables themselves (docs/research/odds-calibration.md): pinned to +-0.5 points, so a
    yearly rebuild that moves them more than that shows up here and gets re-pinned on purpose.
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import random
import tempfile
import time
import unittest
from unittest import mock

from nsetrader import PROJECT_ROOT, market
from nsetrader import odds as O
from nsetrader.data import Series, read_fixture, write_fixture

MARKET_FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "market")
IST = market.IST
KEYS = ("1d", "1w", "2w", "1m", "3m")
NOW = "2026-11-24 10:00"


def _fixture(sym):
    p = os.path.join(MARKET_FIX, "%s_1d.json.gz" % sym)
    if not os.path.exists(p):
        raise unittest.SkipTest("fixture %s missing" % p)
    return read_fixture(p)


def synthetic(n=300, *, seed=3, daily_range=0.02, last_date=datetime.date(2026, 11, 20), symbol="SYN.NS",
              flat=False, complete=True):
    """A daily Series on real NSE trading days ending last_date (random walk, given typical range)."""
    days = [last_date]
    while len(days) < n:
        days.append(market.prev_trading_day(days[-1]))
    days.reverse()
    rng = random.Random(seed)
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    pc = 100.0
    for d in days:
        t.append(int(datetime.datetime.combine(d, market.OPEN, IST).timestamp()))
        if flat:
            bar = (pc, pc, pc, pc)
        else:
            op = pc * (1 + rng.gauss(0, daily_range / 4))
            cl = op * (1 + rng.gauss(0, daily_range / 2))
            hi = max(op, cl) * (1 + abs(rng.gauss(0, daily_range / 3)))
            lo = min(op, cl) * (1 - abs(rng.gauss(0, daily_range / 3)))
            bar = (op, hi, lo, cl)
        o.append(bar[0]); h.append(bar[1]); l.append(bar[2]); c.append(bar[3])  # noqa: E702
        pc = bar[3]
    return Series(symbol, "1d", "fixture", t, o, h, l, c, [1000] * n, True, 0, complete, [])


class PinnedClock(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"NSETRADER_NOW": NOW})
        p.start()
        self.addCleanup(p.stop)


# ------------------------------------------------------------------ the shipped tables

class TestTables(unittest.TestCase):
    def test_file_compact_and_complete(self):
        self.assertLess(os.path.getsize(O.TABLE_FILE), 2 * 1024 * 1024)
        t = O.load_tables()
        self.assertEqual(t["method"], O.METHOD)
        lv = t["levels"]
        self.assertEqual(lv[0], 0.0)
        self.assertEqual(lv[-1], 1.0)
        self.assertTrue(all(a < b for a, b in zip(lv, lv[1:])))
        for H in ("1", "5", "10", "21", "63"):
            for kind in ("up", "down", "close"):
                g = t["tables"][H][kind]
                self.assertGreater(g["n"], 500000, (H, kind))
                self.assertEqual(len(g["q"]), len(lv))
                self.assertTrue(all(a <= b for a, b in zip(g["q"], g["q"][1:])), (H, kind))
        src = t["source"]
        self.assertGreaterEqual(src["stocks"], 400)
        self.assertIn("nifty500", src["universe"])
        self.assertIn("survivorship", src)
        self.assertIn("yearly", src["refresh"])
        self.assertTrue(src["first_window"].startswith("2015"))
        self.assertTrue(src["last_bar"].startswith("2026-11"))

    def test_appendix_a_vectors(self):
        """The method doc's 152-stock tables (Appendix A) against the shipped 475-stock tables.

        Up/down excursions within 1 point up to 21 sessions (scaling by ATR carries across the wider
        universe); the 3-month and close-after-H rows within 2.5 points (the broader NIFTY 500 drifted
        up less than the NIFTY 100-heavy study sample). The exact port is checked in TestBuildScript."""
        ks = [0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]
        appendix = {
            (1, "up"): [71.0, 42.1, 24.0, 13.7, 4.9, 2.0, 1.0, 0.5, 0.2, 0.1, 0.0, 0.0, 0.0],
            (1, "down"): [62.1, 36.7, 20.1, 10.8, 3.3, 1.3, 0.6, 0.3, 0.1, 0.0, 0.0, 0.0, 0.0],
            (1, "close"): [31.8, 19.1, 11.1, 6.3, 2.2, 0.9, 0.4, 0.2, 0.1, 0.0, 0.0, 0.0, 0.0],
            (5, "up"): [87.4, 73.0, 60.1, 48.9, 31.4, 19.6, 12.2, 7.7, 3.3, 1.5, 0.8, 0.2, 0.1],
            (5, "down"): [81.8, 67.5, 54.4, 42.9, 25.8, 15.1, 8.7, 5.0, 1.8, 0.7, 0.4, 0.1, 0.0],
            (5, "close"): [44.0, 36.7, 30.2, 24.3, 15.4, 9.5, 5.9, 3.7, 1.5, 0.7, 0.3, 0.1, 0.0],
            (10, "up"): [91.5, 81.8, 72.5, 64.0, 48.7, 36.0, 26.2, 18.9, 9.9, 5.3, 2.9, 1.0, 0.4],
            (10, "down"): [87.0, 76.6, 66.5, 57.2, 41.0, 28.6, 19.5, 13.0, 5.8, 2.7, 1.3, 0.4, 0.2],
            (10, "close"): [47.8, 42.6, 37.5, 32.9, 24.7, 18.0, 13.0, 9.3, 4.7, 2.5, 1.3, 0.4, 0.2],
            (21, "up"): [94.5, 88.3, 82.2, 76.4, 65.3, 54.8, 45.4, 37.2, 24.3, 15.6, 10.1, 4.3, 2.0],
            (21, "down"): [90.9, 83.6, 76.2, 69.2, 56.1, 44.5, 34.6, 26.5, 15.0, 8.4, 4.7, 1.8, 0.8],
            (21, "close"): [51.6, 48.0, 44.5, 41.1, 34.7, 28.8, 23.7, 19.2, 12.3, 7.8, 5.0, 2.1, 1.0],
            (63, "up"): [97.3, 94.3, 91.2, 88.3, 82.4, 76.4, 70.5, 64.8, 53.7, 43.8, 35.4, 22.8, 14.7],
            (63, "down"): [94.1, 89.4, 84.6, 80.0, 71.0, 62.7, 54.7, 47.4, 35.0, 25.2, 18.0, 9.2, 4.8],
            (63, "close"): [56.5, 54.6, 52.7, 50.7, 47.0, 43.3, 39.7, 36.2, 29.7, 24.1, 19.5, 12.5, 8.0],
        }
        t = O.load_tables()
        for (H, kind), row in appendix.items():
            tol = 1.0 if (H <= 21 and kind != "close") else 2.5
            q = t["tables"][str(H)][kind]["q"]
            for k, want in zip(ks, row):
                got = 100 * O.survival(q, t["levels"], k)
                self.assertAlmostEqual(got, want, delta=tol, msg="H=%d %s k=%g" % (H, kind, k))

    def test_worked_example_appendix_a(self):
        # ATR 2.0% and +5% in 1 week: k = 2.5 -> about 12% (Appendix A 12.2%)
        self.assertAlmostEqual(O.probability("touch_up", 2.0, 5, "1w"), 0.122, delta=0.01)
        # 80/50/20 levels 2.0 x (0.38 / 0.97 / 1.98) = +0.8 / +1.9 / +4.0 %
        self.assertAlmostEqual(O.upside_at_confidence(2.0, "1w", 80), 0.76, delta=0.03)
        self.assertAlmostEqual(O.upside_at_confidence(2.0, "1w", 50), 1.94, delta=0.05)
        self.assertAlmostEqual(O.upside_at_confidence(2.0, "1w", 20), 3.96, delta=0.08)
        # P(dip -2% at some point) = S_down,5(1.0) = 42.9%; P(close higher) about 52%
        self.assertAlmostEqual(O.probability("touch_down", 2.0, 2, "1w"), 0.429, delta=0.01)
        self.assertAlmostEqual(O.probability("close_up", 2.0, 0, "1w"), 0.51, delta=0.02)

    def test_calibration_block(self):
        cal = O.load_tables()["calibration"]
        bss = cal["brier_skill_pct"]
        # method doc §1.4 on 152 stocks: +6.2 / +7.9 / +9.0; the shipped 475-stock walk-forward
        self.assertGreater(bss["touch_3pct_1w"], 4.0)
        self.assertGreater(bss["touch_5pct_1w"], 5.0)
        self.assertGreater(bss["touch_2pct_1d"], 6.0)
        self.assertAlmostEqual(bss["touch_3pct_1w"], 5.9, delta=0.5)
        self.assertAlmostEqual(bss["touch_5pct_1w"], 7.1, delta=0.5)
        self.assertLess(abs(bss["close_0pct_1m"]), 0.5)          # direction: no skill, by design
        cov = cal["coverage"]["5"]
        self.assertAlmostEqual(cov["80"]["hit"], 0.80, delta=0.02)
        self.assertAlmostEqual(cov["50"]["hit"], 0.50, delta=0.03)
        self.assertAlmostEqual(cov["20"]["hit"], 0.20, delta=0.03)
        self.assertIn("When this method said 80%", cal["note"])
        self.assertEqual(cal["years"], "2016-2026")
        # every grid target has a reliability table whose buckets add up to n
        for key, tgt in cal["targets"].items():
            self.assertEqual(sum(r[2] for r in tgt["rel"]), tgt["n"], key)
        self.assertEqual(len(cal["targets"]), sum(2 * len(g["touch"]) + len(g["close"]) for g in O.GRID.values()))


# ------------------------------------------------------------------ monotonicity and consistency

class TestShape(unittest.TestCase):
    ATRS = (0.6, 1.0, 1.5, 2.2, 3.0, 4.5, 7.0, 12.0)

    def test_higher_threshold_lower_probability(self):
        for a in self.ATRS:
            for key in KEYS:
                for kind in ("touch_up", "touch_down", "close_up"):
                    xs = [0.1 * i for i in range(0, 600)]
                    ps = [O.probability(kind, a, x, key) for x in xs]
                    for (x1, p1), (x2, p2) in zip(zip(xs, ps), zip(xs[1:], ps[1:])):
                        self.assertGreaterEqual(p1, p2, (a, key, kind, x1, x2))
                    self.assertGreater(ps[0], ps[-1])
                    self.assertTrue(all(0.0 <= p <= 1.0 for p in ps))

    def test_longer_horizon_higher_touch_probability(self):
        for a in self.ATRS:
            for x in (0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 50):
                for kind in ("touch_up", "touch_down"):
                    ps = [O.probability(kind, a, x, key) for key in KEYS]
                    for p1, p2 in zip(ps, ps[1:]):
                        self.assertLessEqual(p1, p2 + 1e-9, (a, x, kind, ps))

    def test_more_volatile_stock_higher_touch_probability(self):
        for key in KEYS:
            for x in (2, 5, 10):
                ps = [O.probability("touch_up", a, x, key) for a in self.ATRS]
                self.assertEqual(ps, sorted(ps), (key, x))

    def test_confidence_levels_sit_on_the_touch_curve(self):
        for a in self.ATRS:
            for key in KEYS:
                lv = {c: O.upside_at_confidence(a, key, c) for c in (80, 50, 20)}
                self.assertLess(lv[80], lv[50])
                self.assertLess(lv[50], lv[20])
                for c, x in lv.items():
                    self.assertAlmostEqual(O.probability("touch_up", a, x, key), c / 100.0, delta=0.002,
                                           msg=(a, key, c))
                    d = O.downside_at_confidence(a, key, c)
                    self.assertAlmostEqual(O.probability("touch_down", a, d, key), c / 100.0, delta=0.002)
                # c as a fraction or a percent
                self.assertEqual(O.upside_at_confidence(a, key, 0.8), lv[80])
        for c in (80, 50, 20):
            ys = [O.upside_at_confidence(2.0, key, c) for key in KEYS]
            self.assertEqual(ys, sorted(ys))

    def test_scale_invariance(self):
        # method V depends on pct / ATR only
        self.assertAlmostEqual(O.probability("touch_up", 2.0, 4, "1w"), O.probability("touch_up", 1.0, 2, "1w"),
                               places=12)
        self.assertAlmostEqual(O.upside_at_confidence(3.0, "1m", 50), 1.5 * O.upside_at_confidence(2.0, "1m", 50),
                               places=9)

    def test_inputs(self):
        self.assertEqual(O.horizon("1w"), ("1w", 5, "1 week"))
        self.assertEqual(O.horizon(63), ("3m", 63, "3 months"))
        self.assertEqual(O.horizon("2 weeks"), ("2w", 10, "2 weeks"))
        self.assertEqual(O.horizon("21"), ("1m", 21, "1 month"))
        for bad in ("2d", 7, "", None, True):
            with self.assertRaises(O.OddsError):
                O.horizon(bad)
        with self.assertRaises(O.OddsError):
            O.probability("touch_up", 0, 5, "1w")
        with self.assertRaises(O.OddsError):
            O.probability("sideways", 2, 5, "1w")
        with self.assertRaises(O.OddsError):
            O.upside_at_confidence(2, "1w", 150)
        self.assertEqual(O.probability("touch_up", 2.0, 400, "1d"), 0.0)

    def test_wording(self):
        self.assertEqual(O.pct_text(0.029), "under 3%")
        self.assertEqual(O.pct_text(0.03), "3%")
        self.assertEqual(O.pct_text(0.155), "16%")
        self.assertEqual(O.pct_text(0.97), "97%")
        self.assertEqual(O.pct_text(0.971), "over 97%")
        self.assertEqual(O.about(0.4), "about 40%")
        self.assertEqual(O.about(0.01), "under 3%")


# ------------------------------------------------------------------ the odds block

class TestOddsBlock(PinnedClock):
    def test_reliance_known_values(self):
        r = O.odds(_fixture("RELIANCE.NS"), query={"pct": 5, "horizon": "1w"})
        self.assertTrue(r["available"])
        self.assertEqual(r["as_of"], "2026-11-23")
        self.assertEqual(r["close"], 1351.0)
        self.assertAlmostEqual(r["atr_pct"], 2.20, delta=0.005)       # method doc §1.6: ATR 2.20%
        q = r["query"]
        self.assertAlmostEqual(q["p_touch"], 0.155, delta=0.005)      # method doc: V gives 15.5%
        self.assertAlmostEqual(q["p_close"], 0.071, delta=0.005)
        self.assertAlmostEqual(q["p_dip"], 0.106, delta=0.005)
        self.assertEqual(q["price"], 1418.55)
        self.assertEqual(q["text"], "About 15% chance of touching +5% (₹1,418.55) within 1 week; about 7% "
                                    "of closing the week at or above it.")
        cu = r["confidence_upside"]["1w"]                             # method doc: honest 80% level +0.8%
        self.assertAlmostEqual(cu["80"], 0.83, delta=0.03)
        self.assertAlmostEqual(cu["50"], 2.11, delta=0.05)
        self.assertAlmostEqual(cu["20"], 4.38, delta=0.08)
        row = {x["pct"]: x for x in r["touch_up"]["1w"]}
        self.assertEqual(sorted(row), [2, 3, 5, 8, 10])
        self.assertEqual(row[5]["p"], q["p_touch"])
        self.assertAlmostEqual(row[2]["p"], 0.522, delta=0.005)
        lo, hi = row[5]["band"]
        self.assertLessEqual(lo, hi)
        self.assertTrue(0.13 <= lo <= 0.19 and 0.14 <= hi <= 0.20, row[5]["band"])

    def test_method_doc_quoted_stocks(self):
        # §1.6: at the 23-Nov-2026 close V gives RELIANCE 15.5%, BAJAJ-AUTO 16.5%, HDFCBANK 18.5%, TCS 25.3%
        # for +5% within one week, and 80% levels of +0.8 / +0.9 / +0.9 / +1.1 %.
        want = {"RELIANCE.NS": (2.20, 0.155, 0.8), "BAJAJ-AUTO.NS": (2.26, 0.165, 0.9),
                "HDFCBANK.NS": (2.41, 0.185, 0.9), "TCS.NS": (2.84, 0.253, 1.1)}
        for sym, (atr, p, x80) in want.items():
            r = O.odds(_fixture(sym), horizons=("1w",), query={"pct": 5, "horizon": "1w"})
            self.assertAlmostEqual(r["atr_pct"], atr, delta=0.01, msg=sym)
            self.assertAlmostEqual(r["query"]["p_touch"], p, delta=0.01, msg=sym)
            self.assertAlmostEqual(r["confidence_upside"]["1w"]["80"], x80, delta=0.06, msg=sym)

    def test_block_shape(self):
        r = O.odds(_fixture("TCS.NS"))
        self.assertEqual([h["key"] for h in r["horizons"]], list(KEYS))
        self.assertEqual([h["sessions"] for h in r["horizons"]], [1, 5, 10, 21, 63])
        self.assertEqual(r["method"], "volatility-scaled pooled history (method V)")
        for key in KEYS:
            self.assertEqual([x["pct"] for x in r["touch_up"][key]], list(O.GRID[key]["touch"]))
            self.assertEqual([x["pct"] for x in r["touch_down"][key]], list(O.GRID[key]["touch"]))
            self.assertEqual([x["pct"] for x in r["close_up"][key]], list(O.GRID[key]["close"]))
            self.assertEqual(set(r["confidence_upside"][key]), {"80", "50", "20", "dip_50"})
            self.assertEqual(r["confidence_upside"][key]["dip_50"], r["confidence_downside"][key]["50"])
            self.assertEqual(r["horizons"][KEYS.index(key)]["cases"], r["cases"][key])
            ps = [x["p"] for x in r["touch_up"][key]]
            self.assertEqual(ps, sorted(ps, reverse=True))
            for x in r["touch_up"][key] + r["touch_down"][key] + r["close_up"][key]:
                self.assertTrue(0 <= x["p"] <= 1)
                if x["band"] is not None:
                    self.assertTrue(0 <= x["band"][0] <= x["band"][1] <= 1)
            self.assertAlmostEqual(r["direction"][key], r["close_up"][key][0]["p"], places=3)
            self.assertTrue(0.45 <= r["direction"][key] <= 0.60)
        self.assertNotIn("query", r)
        self.assertIn(O.EVIDENCE_NOTE, r["notes"])
        self.assertIn(O.SURVIVORSHIP_NOTE, r["notes"])
        self.assertTrue(r["notes"][0].startswith("Method:"))
        self.assertEqual(r["warnings"], [])
        json.dumps(r)

    def test_base_rate_block(self):
        r = O.odds(_fixture("TCS.NS"), horizons=("1w",))
        br = r["base_rate"]
        self.assertEqual(br["label"], "a typical NIFTY 50 stock")
        # method doc §1.6 (NIFTY 50, Nov 2024 - Nov 2026): +5% in a week 16.2%, 80% level +0.7%, close >= 0 50.4%
        self.assertAlmostEqual(br["touch_5pct_1w"], 0.162, delta=0.01)
        self.assertAlmostEqual(br["upside_80_1w"], 0.7, delta=0.1)
        self.assertAlmostEqual(br["close_up_0_1w"], 0.504, delta=0.01)
        self.assertEqual(br["text"], "A typical NIFTY 50 stock: about 16% for +5% within a week.")
        self.assertEqual(br["stocks"], 50)
        # the rest of §1.6's row for 1 week
        for x, want in ((2, 0.507), (3, 0.348), (8, 0.055), (10, 0.025)):
            self.assertAlmostEqual(O.base_rate("up", x, "1w"), want, delta=0.01, msg=x)
        for x, want in ((1, 0.433), (2, 0.178), (3, 0.077)):
            self.assertAlmostEqual(O.base_rate("up", x, "1d"), want, delta=0.01, msg=x)

    def test_base_rate_matches_fixtures(self):
        """The shipped base rate equals a direct count over the NIFTY 50 fixtures (same 2 years)."""
        from nsetrader import symbols
        n50 = {r["symbol"] for r in symbols.universe("nifty50")}
        hits = tot = 0
        for f in sorted(os.listdir(MARKET_FIX)):
            if not f.endswith("_1d.json.gz"):
                continue
            s = read_fixture(os.path.join(MARKET_FIX, f))
            if s.symbol not in n50:
                continue
            for j in range(len(s) - 5):
                tot += 1
                hits += max(s.h[j + 1:j + 6]) >= 1.05 * s.c[j]
        if tot < 10000:
            self.skipTest("NIFTY 50 fixtures incomplete")
        self.assertAlmostEqual(O.base_rate("up", 5, "1w"), hits / float(tot), delta=0.01)

    def test_calibration_in_block(self):
        r = O.odds(_fixture("TCS.NS"), horizons=("1w",))
        c = r["calibration"]
        self.assertIn("touch_3pct_1w", c["brier_skill_pct"])
        self.assertIn("touch_5pct_1w", c["brier_skill_pct"])
        self.assertEqual(c["years"], "2016-2026")
        self.assertRegex(c["note"], r"^When this method said 80%, it happened \d\d\.\d% of the time \(1 week")

    def test_query_wording(self):
        r = O.odds(_fixture("RELIANCE.NS"), query={"pct": 5, "horizon": "1w"}, name="Reliance Industries")
        q = r["query"]
        self.assertEqual(q["headline"], "Stocks moving like Reliance Industries does now (about 2.2% a day) traded "
                                        "at least +5% higher within 1 week in 15% of 11,00,000 past cases.")
        self.assertRegex(q["came_true"], r"^Forecasts like this came true \d+-\d+% of the time \(2016-2026, \d+ NSE "
                                         r"stocks\)\.$")
        self.assertRegex(q["confidence_row"], r"^4 in 5 similar cases reached at least \+0\.8% · 1 in 2 reached "
                                              r"\+2\.1% · 1 in 5 reached \+4\.4% · and 1 in 2 dipped at least "
                                              r"−\d\.\d% along the way\.$")
        self.assertIn("close to a coin flip", q["direction"])
        self.assertTrue(q["direction"].startswith("Ending the week higher: about "), q["direction"])
        self.assertTrue(q["stretch"].startswith("+5% in 1 week is a stretch for this stock"))
        self.assertIn("1 in 1,000", q["warning"])
        self.assertEqual(q["base_rate"]["text"], "A typical NIFTY 50 stock: about 16% for +5% within 1 week.")
        # never "will", always "about" / "under" / "over"
        for text in (q["text"], q["headline"], q["came_true"], q["stretch"], q["direction"]):
            self.assertNotRegex(text.lower(), r"\bwill\b")

    def test_query_off_grid_and_edges(self):
        s = _fixture("RELIANCE.NS")
        q = O.odds(s, horizons=("1w",), query={"pct": 7.5, "horizon": "2 weeks"})["query"]
        self.assertEqual((q["pct"], q["horizon"], q["sessions"]), (7.5, "2w", 10))
        p5 = O.probability("touch_up", 2.2, 5, "2w")
        p10 = O.probability("touch_up", 2.2, 10, "2w")
        self.assertTrue(p10 < q["p_touch"] < p5)
        self.assertIsNotNone(q["band"])                       # pooled reliability of the horizon
        self.assertIn("+7.5%", q["text"])
        tiny = O.odds(s, horizons=("1d",), query={"pct": 30, "horizon": "1d"})["query"]
        self.assertTrue(tiny["text"].startswith("Under 3% chance of touching +30%"))
        self.assertNotIn("stretch", O.odds(s, query={"pct": 1, "horizon": "1m"})["query"])
        q3 = O.odds(s, horizons=("1w",), query={"pct": 10, "horizon": "3m"})
        self.assertEqual(q3["query"]["note"], O.SURVIVORSHIP_NOTE)
        self.assertIn(O.SURVIVORSHIP_NOTE, q3["notes"])
        for bad in ({"pct": -2, "horizon": "1w"}, {"pct": "x", "horizon": "1w"}, {"pct": 5, "horizon": "6w"},
                    {"pct": 0, "horizon": "1w"}, {"horizon": "1w"}):
            r = O.odds(s, horizons=("1w",), query=bad)
            self.assertTrue(r["available"])
            self.assertIn("error", r["query"], bad)

    def test_thresholds_and_horizons(self):
        s = _fixture("INFY.NS")
        r = O.odds(s, horizons=("1m", "1w", "1w"), thresholds=[1, 4, 6.5])
        self.assertEqual([h["key"] for h in r["horizons"]], ["1m", "1w"])
        self.assertEqual([x["pct"] for x in r["touch_up"]["1w"]], [1, 4, 6.5])
        self.assertEqual([x["pct"] for x in r["close_up"]["1m"]], [1, 4, 6.5])
        self.assertNotIn(O.SURVIVORSHIP_NOTE, r["notes"])
        r = O.odds(s, horizons=("1w",), thresholds={"1w": {"touch": [4], "close": [0, 1]}})
        self.assertEqual([x["pct"] for x in r["touch_up"]["1w"]], [4])
        self.assertEqual([x["pct"] for x in r["close_up"]["1w"]], [0, 1])
        with self.assertRaises(ValueError):
            O.odds(s, thresholds=[-3])
        self.assertFalse(O.odds(s, horizons=("5w",))["available"])

    def test_events_inside_horizon(self):
        s = _fixture("RELIANCE.NS")
        # 24-Nov-2026 is a holiday: the next session is 25-Nov, so 1 day = 25-Nov, 1 week ends 01-Dec
        ev = [{"date": "2026-11-27", "type": "board_meeting", "purpose": "Financial Results"},
              {"date": "2026-11-20", "type": "board_meeting", "purpose": "Past meeting"}]
        r = O.odds(s, events=ev)
        self.assertEqual(len(r["warnings"]), 1)
        self.assertTrue(r["warnings"][0].startswith("Financial Results on 27-Nov-2026 falls inside 1 week"))
        self.assertEqual(O.odds(s, horizons=("1d",), events=ev)["warnings"], [])

    def test_speed(self):
        s = _fixture("RELIANCE.NS")
        O.odds(s)
        long = synthetic(3200, seed=11)
        t0 = time.perf_counter()
        for _ in range(10):
            O.odds(s, query={"pct": 5, "horizon": "1w"})
            O.odds(long, query={"pct": 5, "horizon": "1w"})
        per = (time.perf_counter() - t0) / 20
        self.assertLess(per, 0.05)


class TestUnavailable(PinnedClock):
    def test_short_history(self):
        r = O.odds(synthetic(20))
        self.assertFalse(r["available"])
        self.assertEqual(r["reason"], "not enough history: 20 daily bars, need at least 30")
        self.assertEqual(r["method"], O.METHOD)
        self.assertIn(O.EVIDENCE_NOTE, r["notes"])
        self.assertFalse(O.odds(synthetic(29))["available"])
        ok = O.odds(synthetic(30))
        self.assertTrue(ok["available"])
        self.assertIn("New listing", ok["warnings"][0])
        self.assertTrue(O.odds(synthetic(100))["warnings"])
        self.assertEqual(O.odds(synthetic(120))["warnings"], [])

    def test_missing_atr(self):
        r = O.odds(synthetic(200, flat=True))
        self.assertFalse(r["available"])
        self.assertIn("volatility (ATR)", r["reason"])
        s = synthetic(200)
        s.c[-3] = None
        r = O.odds(s)
        self.assertFalse(r["available"])
        self.assertIn("missing prices", r["reason"])

    def test_not_a_daily_series(self):
        self.assertEqual(O.odds(None)["reason"], "no daily price history")
        self.assertEqual(O.odds("RELIANCE.NS")["reason"], "no daily price history")
        s = synthetic(200)
        s.interval = "5m"
        self.assertIn("needs daily bars", O.odds(s)["reason"])

    def test_forming_bar_is_dropped(self):
        s = synthetic(200, complete=False)
        r = O.odds(s)
        self.assertTrue(r["available"])
        self.assertEqual(r["bars"], 199)
        self.assertEqual(r["as_of"], s.date(198).isoformat())
        self.assertEqual(r["close"], round(s.c[198], 2))
        self.assertTrue(any("still forming" in n for n in r["notes"]))

    def test_missing_tables(self):
        with mock.patch.object(O, "TABLE_FILE", os.path.join(tempfile.gettempdir(), "no-such-tables.json")):
            r = O.odds(synthetic(200))
        self.assertFalse(r["available"])
        self.assertIn("build_excursion_tables.py", r["reason"])


# ------------------------------------------------------------------ the build script

def _load_build_module():
    path = os.path.join(PROJECT_ROOT, "scripts", "build_excursion_tables.py")
    spec = importlib.util.spec_from_file_location("build_excursion_tables", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestBuildScript(PinnedClock):
    @classmethod
    def setUpClass(cls):
        cls.B = _load_build_module()

    def test_tables_equal_direct_counts(self):
        """A build from 4 fixture series: every table cell equals the share counted window by window."""
        B = self.B
        syms = ("RELIANCE.NS", "TCS.NS", "INFY.NS", "SBIN.NS")
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for sym in syms:
                s = _fixture(sym)
                paths[sym] = write_fixture(s, d)
            with contextlib.redirect_stderr(io.StringIO()):
                doc, _rep = B.build(paths, nifty50=syms, calibration=False, universe_label="test")
            out = os.path.join(d, "t.json")
            with open(out, "w") as fh:
                json.dump(doc, fh)
            with open(out) as fh:
                t = json.load(fh)
        self.assertEqual(t["source"]["stocks"], 4)
        for H in (1, 5, 21):
            us = {"up": [], "down": [], "close": []}
            for sym in syms:
                s = _fixture(sym)
                a = B.atr_fraction(s)
                for j in range(B.WARMUP, len(s) - H):
                    us["up"].append((max(s.h[j + 1:j + H + 1]) / s.c[j] - 1) / a[j])
                    us["down"].append((1 - min(s.l[j + 1:j + H + 1]) / s.c[j]) / a[j])
                    us["close"].append((s.c[j + H] / s.c[j] - 1) / a[j])
            for kind, vals in us.items():
                g = t["tables"][str(H)][kind]
                self.assertEqual(g["n"], len(vals))
                for k in (0.0, 0.25, 0.5, 1.0, 1.5, 2.0, 3.0):
                    direct = sum(1 for v in vals if v >= k) / float(len(vals))
                    got = O.survival(g["q"], t["levels"], k)
                    self.assertAlmostEqual(got, direct, delta=0.004, msg=(H, kind, k))
            # the runtime and the build read the grid the same way
            q = t["tables"][str(H)]["up"]["q"]
            for k in (0.3, 0.9, 2.2):
                self.assertAlmostEqual(B.surv(q, k), O.survival(q, t["levels"], k), places=12)
                self.assertAlmostEqual(B.quant(q, 0.37), O.quantile(q, t["levels"], 0.37), places=12)
        # base rate: raw outcomes of the NIFTY 50 members over the last 2 years
        self.assertGreater(t["base_rate"]["tables"]["5"]["up"]["n"], 1500)

    def test_walk_forward_has_no_look_ahead(self):
        """Calibration on the fixtures: every refit grid only uses windows that ended before it."""
        B = self.B
        syms = ("RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ITC.NS", "LT.NS", "SBIN.NS", "INFY.NS", "ICICIBANK.NS",
                "AXISBANK.NS", "M&M.NS", "BAJAJ-AUTO.NS", "TATASTEEL.NS")
        start = datetime.date(2026, 5, 4)
        with tempfile.TemporaryDirectory() as d:
            paths = {sym: write_fixture(_fixture(sym), d) for sym in syms}
            with contextlib.redirect_stderr(io.StringIO()):
                doc, rep = B.build(paths, nifty50=(), calib_start=start, step=1,
                                   calibration=True, universe_label="test")
        cal = doc["calibration"]
        self.assertEqual(rep["refits"], ["2026-05-04"])
        self.assertTrue(rep["test_dates"][0] >= "2026-05-04")
        # the refit pool holds exactly the windows whose LAST bar is before the refit month
        for H in (1, 5, 21, 63):
            ended = 0
            for sym in syms:
                s = _fixture(sym)
                a = B.atr_fraction(s)
                for j in range(B.WARMUP, len(s) - H):
                    if a[j] is not None and s.date(j + H) < datetime.date(2026, 5, 1):
                        ended += 1
            self.assertEqual(rep["refit_pool"]["2026-05-04"][str(H)], ended, H)
        self.assertIn("up|5|5", cal["targets"])
        for key, tgt in cal["targets"].items():
            self.assertTrue(0 <= tgt["base_rate"] <= 1)
            self.assertEqual(sum(r[2] for r in tgt["rel"]), tgt["n"])
        self.assertGreater(cal["coverage"]["5"]["80"]["n"], 1000)

    def test_quantile_helpers(self):
        B = self.B
        v = sorted(random.Random(5).gauss(0, 1) for _ in range(20001))
        q = B.quantile_grid(v, B.LEVELS)
        self.assertEqual(q[0], v[0])
        self.assertEqual(q[-1], v[-1])
        for k in (-2.0, -0.5, 0.0, 0.7, 2.5, 3.5):
            direct = sum(1 for x in v if x >= k) / float(len(v))
            self.assertAlmostEqual(B.surv(q, k), direct, delta=0.0006, msg=k)
        self.assertAlmostEqual(B.quant(q, 0.5), v[10000], delta=0.01)
        self.assertEqual(B.surv(q, v[0] - 1), 1.0)
        self.assertEqual(B.surv(q, v[-1] + 1), 0.0)


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "live network test (set NSETRADER_LIVE=1)")
class TestLive(unittest.TestCase):
    def test_live_daily_series(self):
        from nsetrader import data
        s = data.get_series("M&M.NS", "1d", 400)
        r = O.odds(s, query={"pct": 5, "horizon": "1w"}, name="Mahindra & Mahindra")
        self.assertTrue(r["available"], r.get("reason"))
        self.assertTrue(0.3 < r["atr_pct"] < 15)
        self.assertTrue(0 < r["query"]["p_touch"] < 1)
        self.assertIn("Mahindra & Mahindra", r["query"]["headline"])


if __name__ == "__main__":
    unittest.main()
