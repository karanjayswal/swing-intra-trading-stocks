"""nsetrader.us.engine: setups without look-ahead, stop rules, the simulation, fill odds, sizing, text."""

import datetime as dt
import math
import os
import unittest

from nsetrader import PROJECT_ROOT
from nsetrader.us import engine, prices
from nsetrader.us.sources import Source

FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "us")


def fixture(t):
    return prices.load(t, now="2026-12-01 10:00", source=Source(offline=FIX))


def synthetic(n=300, drift=0.001, wiggle=0.01, last=None, vol_last=None):
    """A smooth uptrend with a small zig-zag; `last` = (o, h, l, c) overrides the final bar."""
    d0 = dt.date(2025, 1, 1)
    ds, o, h, l, c, v = [], [], [], [], [], []
    p = 100.0
    for i in range(n):
        p *= 1 + drift + (wiggle if i % 2 else -wiggle) * 0.5
        ds.append(d0 + dt.timedelta(days=i))
        o.append(p * 0.998)
        h.append(p * 1.006)
        l.append(p * 0.992)
        c.append(p)
        v.append(1e6)
    if last:
        o[-1], h[-1], l[-1], c[-1] = last
    if vol_last:
        v[-1] = vol_last
    return prices.Bars("SYN", "test", ds, o, h, l, c, v)


class TestText(unittest.TestCase):
    def test_about(self):
        self.assertEqual(engine.about(0.423), "about 42%")
        self.assertEqual(engine.about(0.02), "under 3%")
        self.assertEqual(engine.about(0.99), "over 97%")
        self.assertEqual(engine.about(None), "n/a")

    def test_parse_horizon(self):
        self.assertEqual(engine.parse_horizon("2w"), (10, "2 weeks (10 sessions)"))
        self.assertEqual(engine.parse_horizon("1m")[0], 21)
        self.assertEqual(engine.parse_horizon("3d"), (3, "3 sessions"))
        self.assertEqual(engine.parse_horizon(5)[0], 5)
        for bad in ("intraday", "soon", "0d", "7m"):
            with self.assertRaises(ValueError):
                engine.parse_horizon(bad)

    def test_parse_money(self):
        self.assertEqual(engine.parse_money("10k"), 10000.0)
        self.assertEqual(engine.parse_money("$2,500.50"), 2500.5)
        self.assertEqual(engine.parse_money("1.5m"), 1.5e6)
        with self.assertRaises(ValueError):
            engine.parse_money("lots")

    def test_rounding(self):
        self.assertEqual(engine.round_up(10.001), 10.01)
        self.assertEqual(engine.round_down(10.019), 10.01)
        self.assertEqual(engine.round_up(10.01), 10.01)


class TestSetups(unittest.TestCase):
    def test_fixture_setups(self):
        tmo = engine.detect(fixture("TMO"))
        self.assertEqual([s["id"] for s in tmo], ["pullback_ema20"])
        s = tmo[0]
        self.assertEqual(s["entry_type"], "stop")
        self.assertLess(s["stop"], s["entry"])
        self.assertEqual(s["valid_until"], "2026-12-02")
        self.assertEqual(engine.detect(fixture("MSFT")), [])
        duk = engine.detect(fixture("DUK"))
        self.assertEqual([(x["id"], x["mode"]) for x in duk], [("breakout_20d", "pending")])

    def test_stop_clamp_rules(self):
        for t in ("AAPL", "ABBV", "TMO", "DUK"):
            b = fixture(t)
            for s in engine.detect(b):
                dist = s["entry"] - s["stop"]
                self.assertGreaterEqual(dist + 0.011, 0.5 * s["atr"], t)
                self.assertLessEqual(dist, min(3 * s["atr"], 0.10 * s["entry"]) + 0.011, t)
                self.assertEqual(s["stop"], engine.round_down(s["stop"]))
                self.assertEqual(s["entry"], engine.round_up(s["entry"]))

    def test_no_look_ahead(self):
        b = fixture("AAPL")
        for i in range(engine.MIN_BARS - 1, len(b), 7):
            full = [(s["id"], s["entry"], s["stop"]) for s in engine.detect(b, i)]
            cut = b.upto(b.d[i])
            self.assertEqual(full, [(s["id"], s["entry"], s["stop"]) for s in engine.detect(cut)], b.d[i])

    def test_breakout_on_volume_market_and_extended(self):
        base = synthetic()
        prior_hi = max(base.h[-21:-1])
        c = prior_hi * 1.005
        b = synthetic(last=(prior_hi * 0.999, c * 1.002, prior_hi * 0.995, c), vol_last=3e6)
        got = {s["id"]: s for s in engine.detect(b)}
        self.assertEqual(got["breakout_20d"]["mode"], "market")
        self.assertEqual(got["breakout_20d"]["entry"], engine.round_up(c))
        # the same bar without volume is not a breakout
        b2 = synthetic(last=(prior_hi * 0.999, c * 1.002, prior_hi * 0.995, c), vol_last=1e6)
        self.assertNotIn("breakout_20d", {s["id"]: s for s in engine.detect(b2) if s["mode"] != "pending"})
        # closed more than 1% past the level, within 1 ATR: buy-stop above the high
        c3 = prior_hi * 1.015
        b3 = synthetic(last=(prior_hi, c3 * 1.003, prior_hi * 0.998, c3), vol_last=3e6)
        s3 = [s for s in engine.detect(b3) if s["id"] == "breakout_20d"]
        if s3:  # depends on ATR; when present it must be the extended form
            self.assertEqual(s3[0]["mode"], "extended")
            self.assertEqual(s3[0]["entry"], engine.round_up(c3 * 1.003 + 0.01))

    def test_too_few_bars(self):
        self.assertEqual(engine.detect(synthetic(n=150)), [])

    def test_history_is_walk_forward(self):
        b = fixture("TMO")
        h = engine.history(b, "pullback_ema20", 5, 10)
        self.assertEqual(h["n"], h["target_first"] + h["stop_first"] + h["neither"])
        dates = [e["date"] for e in h["events"]]
        self.assertEqual(dates, sorted(dates))
        cut = engine.history(b.upto(dt.date(2026, 10, 30)), "pullback_ema20", 5, 10)
        self.assertLessEqual(cut["n"], h["n"])


class TestSimulate(unittest.TestCase):
    def test_deterministic_and_consistent(self):
        b = fixture("AAPL")
        s1 = engine.simulate(b, 360.0, 345.0, 378.0, 10, n=1500)
        s2 = engine.simulate(b, 360.0, 345.0, 378.0, 10, n=1500)
        self.assertEqual(s1, s2)
        self.assertAlmostEqual(s1["p_target"] + s1["p_stop"] + s1["p_neither"], 1.0, places=3)
        longer = engine.simulate(b, 360.0, 345.0, 378.0, 30, n=1500)
        self.assertGreaterEqual(longer["p_target"] + longer["p_stop"], s1["p_target"] + s1["p_stop"] - 0.03)
        far = engine.simulate(b, 360.0, 345.0, 500.0, 10, n=1500)
        self.assertLess(far["p_target"], 0.03)
        self.assertIn("AAPL's last 299 sessions", s1["method"])
        with self.assertRaises(ValueError):
            engine.simulate(b, 360.0, 365.0, 378.0, 10)

    def test_both_touched_counts_as_stop(self):
        # every bar's range covers both levels (+-6%): the conservative rule says stop
        d = [dt.date(2025, 1, 1) + dt.timedelta(days=i) for i in range(120)]
        c = [100.0] * 120
        b = prices.Bars("WIDE", "t", d, list(c), [106.0] * 120, [94.0] * 120, list(c), [1e6] * 120)
        s = engine.simulate(b, 100.0, 97.0, 103.0, 5, n=300)
        self.assertEqual((s["p_target"], s["p_stop"]), (0.0, 1.0))

    def test_gap_exits_at_open(self):
        # every bar gaps up 10% at the open: the target fills at the (better) open
        d = [dt.date(2025, 1, 1) + dt.timedelta(days=i) for i in range(120)]
        c = [100 * 1.1 ** i for i in range(120)]
        o = [x * 1.0 for x in c]
        b = prices.Bars("GAP", "t", d, o, [x * 1.01 for x in c], [x * 0.99 for x in c], c, [1e6] * 120)
        s = engine.simulate(b, 100.0, 95.0, 105.0, 3, n=200)
        self.assertEqual(s["p_target"], 1.0)
        self.assertGreater(s["ev_r"], 1.0)   # the gap paid more than the 1 R target

    def test_p_fill(self):
        b = fixture("AAPL")
        self.assertEqual(engine.p_fill(b, b.c[-1] * 0.99), 1.0)
        near = engine.p_fill(b, b.c[-1] * 1.005)
        far = engine.p_fill(b, b.c[-1] * 1.08)
        self.assertGreater(near, far)
        self.assertLess(far, 0.1)


class TestSizing(unittest.TestCase):
    def test_sell_fees(self):
        f = engine.sell_fees(10000.0, 100)
        self.assertEqual(f["sec"], 0.21)                     # 10,000 x 20.60 / 1e6 = 0.206 -> 0.21
        self.assertEqual(f["taf"], 0.02)                     # 100 x 0.000166 = 0.0166 -> 0.02
        self.assertEqual(f["commission"], 0.0)
        self.assertEqual(engine.sell_fees(1e6, 100000)["taf"], 8.30)   # capped
        self.assertEqual(engine.sell_fees(0, 0)["total"], 0.0)

    def test_risk_limited(self):
        p = engine.size(10000, 100.0, 95.0, 100.0, target=105.0)
        self.assertEqual(p["limited_by"], "risk")
        self.assertEqual(p["qty"], 19)                       # 20 x $5 = $100 leaves nothing for fees
        self.assertLessEqual(p["max_loss"], 100.0)
        self.assertGreater(p["profit_at_target"], 0)
        self.assertIn("19 shares", p["limit_note"])

    def test_capital_limited(self):
        p = engine.size(1000, 100.0, 99.0, 500.0, target=105.0)
        self.assertEqual((p["qty"], p["limited_by"]), (10, "capital"))
        self.assertEqual(p["value"], 1000.0)

    def test_skip_reasons(self):
        p = engine.size(10000, 100.0, 90.0, 5.0)
        self.assertEqual(p["qty"], 0)
        self.assertIn("more than your $5.00 risk budget", p["skip_reason"])
        p = engine.size(50, 100.0, 99.0, 100.0)
        self.assertIn("more than your $50.00 capital", p["skip_reason"])

    def test_whole_shares_long_only(self):
        p = engine.size(12345.67, 123.45, 120.0, 250.0, target=130.0)
        self.assertIsInstance(p["qty"], int)
        self.assertTrue(math.isclose(p["value"], p["qty"] * 123.45, abs_tol=0.01))


if __name__ == "__main__":
    unittest.main()
