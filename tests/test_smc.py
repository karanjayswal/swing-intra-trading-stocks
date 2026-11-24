"""nsetrader.smc: the SMC engine (DESIGN.md §10.2, docs/research/smc-spec.md).

Offline, on the real bars in tests/fixtures/market (Moneycontrol, captured 2026-11-24; 15m and 60m are built
from the 5-minute files with nsetrader.data.resample, buckets from 09:15). Checked here:

  * no look-ahead: the full run stopped at bar i equals a fresh run on series.upto(i) (events, state, the
    setups Timeline facts), on daily, 60m and 15m bars, and the data layer at an intraday $NSETRADER_NOW
    gives a daily state of the previous session only;
  * pivots equal indicators.swing_points; the port equals docs/research/smc_prototype.py event for event;
  * KNOWN ANSWERS from the spec's worked examples (§12): RELIANCE daily Oct-Nov 2026, HDFCBANK daily,
    TCS 15-minute on Mon 23 Mar 2026 (and its daily context on Fri 20 Mar);
  * JSON shapes of the state, the 22 features, drawables (clipped to the loaded bars, capped), the §10.3
    block of multi_timeframe and the Pick block; the evidence note in every text;
  * unadjusted series restart after a split-like gap (or are refused when too short); the forming bar is
    dropped; speed for 50 stocks.
"""

import importlib.util
import json
import os
import random
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import data, market, smc  # noqa: E402
from nsetrader import indicators as ind  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "market")
PROTO = os.path.join(ROOT, "docs", "research", "smc_prototype.py")
_S = {}


def load(sym, iv="1d"):
    """Fixture Series; 15m / 60m resampled from the 5-minute file (as the spec's prototype does)."""
    key = (sym, iv)
    if key not in _S:
        if iv == "1d":
            _S[key] = data.read_fixture(data.fixture_path(sym, "1d", [FIX]))
        else:
            _S[key] = data.resample(data.read_fixture(data.fixture_path(sym, "5m", [FIX])), iv)
    return _S[key]


def idx_of(s, when):
    """Index of the bar whose state-format time (smc._fmt_time) equals `when`."""
    for k in range(len(s)):
        if smc._fmt_time(s.t[k], s.interval) == when:
            return k
    raise KeyError(when)


def ev_key(e):
    return (e["type"], e["i"], e.get("dir"), e.get("scope"), e.get("level"), e.get("side"), e.get("kind"),
            e.get("held"), e.get("major"), e.get("ob"), e.get("fvg"), e.get("pool"))


def jdump(x):
    return json.dumps(x, sort_keys=True, default=float, allow_nan=False)


def at(eng, when):
    T = lambda k: smc._fmt_time(eng.t[k], eng.interval)   # noqa: E731
    return [e for e in eng.events if T(e["i"]) == when]


# ------------------------------------------------------------------ no look-ahead

class TestNoLookAhead(unittest.TestCase):
    CASES = (("RELIANCE.NS", "1d"), ("M&M.NS", "1d"), ("HDFCBANK.NS", "1d"), ("NIFTY 50", "1d"),
             ("SBIN.NS", "60m"), ("ITC.NS", "60m"), ("TCS.NS", "15m"), ("BAJAJ-AUTO.NS", "15m"))

    def test_events_and_state_equal_on_cuts(self):
        for sym, iv in self.CASES:
            s = load(sym, iv)
            full = smc.Engine(s, iv).run()
            n = len(s)
            for cut in (n // 3, n // 2, (2 * n) // 3, n - 7):
                part = smc.Engine(s.upto(cut), iv).run()
                self.assertEqual([ev_key(e) for e in full.events if e["i"] <= cut], [ev_key(e) for e in part.events],
                                 (sym, iv, cut))
                stop = smc.Engine(s, iv).run(cut)
                self.assertEqual(jdump(stop.state()), jdump(part.state()), (sym, iv, cut))

    def test_analyze_series_at_random_bars(self):
        rnd = random.Random(7)
        for sym, iv in (("RELIANCE.NS", "1d"), ("TITAN.NS", "1d"), ("TCS.NS", "15m"), ("SBIN.NS", "60m")):
            s = load(sym, iv)
            for _ in range(6):
                i = rnd.randrange(60, len(s))
                a = smc.analyze_series(s.upto(i), iv)
                b = smc.Engine(s, iv).run(i).state()
                self.assertTrue(a["available"])
                self.assertEqual(jdump(a["state"]), jdump(b), (sym, iv, i))

    def test_timeline_facts_are_causal(self):
        """The per-bar facts nsetrader.setups reads equal those of a timeline built on series.upto(i)."""
        rnd = random.Random(11)
        for sym, iv in (("RELIANCE.NS", "1d"), ("AXISBANK.NS", "1d"), ("TCS.NS", "15m"), ("SBIN.NS", "60m")):
            s = load(sym, iv)
            full = smc.Timeline(s, iv)
            for _ in range(5):
                i = rnd.randrange(40, len(s))
                part = smc.Timeline(s.upto(i), iv)
                for attr in ("bias", "itrend", "range_at", "events_at", "bsl_at", "ssl_at", "bull_fvg_at"):
                    self.assertEqual(jdump(getattr(full, attr)[:i + 1]), jdump(getattr(part, attr)), (sym, iv, i, attr))
                eng = smc.Engine(s, iv).run(i)
                self.assertEqual(full.bias[i], eng.swing.trend)
                self.assertEqual(full.itrend[i], eng.internal.trend)

    def test_daily_state_at_an_intraday_now_uses_earlier_sessions(self):
        cache = tempfile.mkdtemp(prefix="nsetrader-smc-test-")
        try:
            env = {"NSETRADER_FIXTURES": FIX, "NSETRADER_CACHE": cache, "NSETRADER_NOW": "2026-11-23 11:02"}
            with mock.patch.dict(os.environ, env):
                os.environ.pop("NSETRADER_PROVIDERS", None)
                r = smc.multi_timeframe("RELIANCE.NS")
                # the same through the `now` argument (pins $NSETRADER_NOW for the call)
                os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"
                r2 = smc.multi_timeframe("RELIANCE.NS", now="2026-11-23 11:02")
                self.assertEqual(os.environ["NSETRADER_NOW"], "2026-11-24 10:00")
        finally:
            shutil.rmtree(cache, ignore_errors=True)
        tf = r["timeframes"]
        self.assertTrue(r["available"])
        self.assertEqual(tf["1d"]["as_of"], "2026-11-20")          # not the forming 23 Nov daily bar
        self.assertEqual(tf["60m"]["as_of"], "2026-11-23 09:15")   # 10:15-11:15 has not ended at 11:02
        self.assertEqual(tf["15m"]["as_of"], "2026-11-23 10:45")   # 10:45-11:00 is the last completed 15m bar
        self.assertEqual(jdump(r["states"]), jdump(r2["states"]))
        # equal to the engine on bars cut by hand at that moment
        d = load("RELIANCE.NS", "1d")
        k = idx_of(d, "2026-11-20")
        self.assertEqual(jdump(r["states"]["1d"]), jdump(smc.Engine(d, "1d").run(k).state()))


class TestPivotsAndPort(unittest.TestCase):
    def test_pivots_equal_indicators_swing_points(self):
        for sym, iv in (("RELIANCE.NS", "1d"), ("M&M.NS", "1d"), ("TCS.NS", "15m"), ("SBIN.NS", "60m")):
            s = load(sym, iv)
            e = smc.Engine(s, iv).run()
            for st in (e.swing, e.internal):
                for kind, arr in (("high", s.h), ("low", s.l)):
                    ref = {(ci, j) for ci, j, _p in ind.swing_points(arr, st.L, st.L, kind)}
                    mine = {(p["ci"], p["j"]) for p in st.pivots if p["kind"] == kind}
                    self.assertEqual(ref, mine, (sym, iv, st.scope, kind))
                    self.assertTrue(all(p["ci"] == p["j"] + st.L for p in st.pivots))

    @unittest.skipUnless(os.path.exists(PROTO), "docs/research/smc_prototype.py is not there")
    def test_port_equals_the_reference_prototype(self):
        spec = importlib.util.spec_from_file_location("smc_prototype_ref", PROTO)
        proto = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proto)
        for sym, iv in (("RELIANCE.NS", "1d"), ("HDFCBANK.NS", "1d"), ("ADANIENT.NS", "1d"), ("NIFTY 50", "1d"),
                        ("TCS.NS", "15m"), ("KOTAKBANK.NS", "15m"), ("SBIN.NS", "60m"), ("INFY.NS", "60m")):
            s = load(sym, iv)
            a = proto.Engine(s, iv).run()
            b = smc.Engine(s, iv).run()
            ka = [ev_key(e)[:6] for e in a.events]
            kb = [ev_key(e)[:6] for e in b.events]
            self.assertEqual(ka, kb, (sym, iv))
            self.assertEqual(jdump(a.state()), jdump(b.state()), (sym, iv))
            self.assertEqual(proto.PARAMS, smc.PARAMS)


# ------------------------------------------------------------------ known answers (spec §12)

class TestRelianceDaily(unittest.TestCase):
    """§12.1 RELIANCE.NS daily, Oct-Nov 2026: equal lows, two CHoCHs, an OB, premium."""

    @classmethod
    def setUpClass(cls):
        cls.s = load("RELIANCE.NS", "1d")
        cls.e = smc.Engine(cls.s, "1d").run()
        cls.T = lambda self_, k: smc._fmt_time(cls.s.t[k], "1d")

    def test_swing_pivots(self):
        T = lambda k: smc._fmt_time(self.s.t[k], "1d")   # noqa: E731
        piv = {(p["kind"], T(p["j"])): p for p in self.e.swing.pivots}
        p = piv[("high", "2026-09-04")]
        self.assertEqual((p["level"], p["label"], T(p["ci"])), (1333.0, "LH", "2026-09-21"))
        p = piv[("low", "2026-10-13")]
        self.assertEqual((p["level"], p["label"], T(p["ci"])), (1152.2, "LL", "2026-10-28"))   # 20 Oct holiday

    def test_equal_lows_confirmed_4_nov(self):
        eq = [e for e in at(self.e, "2026-11-04") if e["type"] == "eq"]
        self.assertEqual(len(eq), 1)
        q = self.e.pools[eq[0]["pool"]]
        self.assertEqual((eq[0]["side"], q["level"], q["count"], q["levels"]), ("ssl", 1152.2, 2, [1152.2, 1152.5]))

    def test_internal_choch_2_nov(self):
        b = [e for e in at(self.e, "2026-11-02") if e["type"] == "break"]
        self.assertEqual([(e["kind"], e["scope"], e["dir"], e["level"]) for e in b], [("CHoCH", "internal", 1, 1234.3)])
        z = self.e.obs[b[0]["ob"]]
        self.assertEqual((z["bottom"], z["top"], smc._fmt_time(self.s.t[z["k"]], "1d")), (1152.5, 1174.6, "2026-10-30"))

    def test_swing_choch_11_nov_with_ob_and_same_bar_bsl_sweep(self):
        evs = at(self.e, "2026-11-11")
        b = [e for e in evs if e["type"] == "break"]
        self.assertEqual([(e["kind"], e["scope"], e["dir"], e["level"]) for e in b], [("CHoCH", "swing", 1, 1333.0)])
        self.assertEqual(smc._fmt_time(self.s.t[b[0]["pivot_j"]], "1d"), "2026-09-04")
        z = self.e.obs[b[0]["ob"]]
        T = lambda k: smc._fmt_time(self.s.t[k], "1d")   # noqa: E731
        self.assertEqual((z["bottom"], z["top"], T(z["k"]), T(z["m"]), z["displacement"], z["scope"]),
                         (1152.2, 1185.5, "2026-10-12", "2026-10-13", "range", "swing"))
        self.assertAlmostEqual((1335.4 - 1333.0) / self.e.atr[b[0]["i"]], 0.08, places=2)   # cleared by 0.08 ATR
        sw = [e for e in evs if e["type"] == "sweep"]
        self.assertEqual([(e["side"], e["level"], e["major"]) for e in sw], [("bsl", 1345.9, True)])

    def test_minor_bsl_sweep_17_nov(self):
        sw = [e for e in at(self.e, "2026-11-17") if e["type"] == "sweep"]
        self.assertEqual([(e["side"], e["level"], e["major"]) for e in sw], [("bsl", 1371.1, False)])

    def test_state_23_nov(self):
        st = self.e.state()
        self.assertEqual(st["as_of"], "2026-11-23")
        self.assertEqual(st["close"], 1351.0)
        self.assertEqual(st["bias"], 1)
        self.assertEqual(st["last_swing_break"]["kind"], "CHoCH")
        self.assertEqual(st["last_swing_break"]["time"], "2026-11-11")
        self.assertEqual(st["last_swing_break"]["bars_ago"], 8)
        r = st["dealing_range"]
        self.assertEqual((r["low"], r["high"], r["zone"], r["position"]), (1152.2, 1390.0, "premium", 0.836))
        self.assertEqual(r["ote"], [1202.14, 1242.56])
        self.assertFalse(r["in_ote"])
        self.assertEqual((st["bull_ob"][0]["bottom"], st["bull_ob"][0]["top"]), (1152.2, 1185.5))
        self.assertEqual(st["bull_ob"][0]["status"], "fresh")
        self.assertAlmostEqual(st["bull_ob"][0]["dist_atr"], -5.58, places=2)
        self.assertEqual((st["ssl"][0]["level"], st["ssl"][0]["kind"]), (1152.2, "equal"))
        self.assertAlmostEqual(st["ssl"][0]["dist_atr"], -6.7, places=1)
        self.assertEqual(st["bsl"][0]["level"], 1473.4)
        self.assertEqual((st["recent_sweep"]["side"], st["recent_sweep"]["level"], st["recent_sweep"]["time"]),
                         ("bsl", 1371.1, "2026-11-17"))

    def test_plain_language_line(self):
        txt = smc.describe(self.e.state())
        self.assertTrue(txt.startswith("Daily structure bullish since Wed 11 Nov (CHoCH above ₹1,333.00). ₹1,351.00 is "
                                       "in the premium half of the ₹1,152.20 - ₹1,390.00 range."), txt)
        self.assertIn("Nearest bullish order block ₹1,152.20 - ₹1,185.50 (5.6 ATR below).", txt)
        self.assertIn("Liquidity below: equal lows ₹1,152.20.", txt)
        self.assertIn("₹1,473.40", txt)
        self.assertIn("Buy-side ₹1,371.10 swept Tue 17 Nov.", txt)
        self.assertTrue(txt.endswith(smc.EVIDENCE_NOTE))


class TestHdfcbankDaily(unittest.TestCase):
    """§12.2 HDFCBANK.NS daily: BOS down, then a V-shaped CHoCH."""

    @classmethod
    def setUpClass(cls):
        cls.s = load("HDFCBANK.NS", "1d")
        cls.e = smc.Engine(cls.s, "1d").run()

    def test_internal_choch_bear_26_oct(self):
        b = [e for e in at(self.e, "2026-10-26") if e["type"] == "break"]
        self.assertEqual([(e["kind"], e["scope"], e["dir"], e["level"]) for e in b], [("CHoCH", "internal", -1, 690.5)])

    def test_swing_bos_bear_27_oct(self):
        b = [e for e in at(self.e, "2026-10-27") if e["type"] == "break"]
        self.assertEqual([(e["kind"], e["scope"], e["dir"], e["level"]) for e in b], [("BOS", "swing", -1, 681.9)])
        self.assertEqual(smc._fmt_time(self.s.t[b[0]["pivot_j"]], "1d"), "2026-09-11")

    def test_swing_choch_bull_4_nov(self):
        b = [e for e in at(self.e, "2026-11-04") if e["type"] == "break"]
        self.assertEqual([(e["kind"], e["scope"], e["dir"], e["level"], e["dup_of_swing"]) for e in b],
                         [("CHoCH", "swing", 1, 734.9, False), ("CHoCH", "internal", 1, 734.9, True)])  # folded in
        z = self.e.obs[b[0]["ob"]]
        T = lambda k: smc._fmt_time(self.s.t[k], "1d")   # noqa: E731
        self.assertEqual((z["bottom"], z["top"], T(z["k"]), T(z["m"]), z["displacement"]),
                         (669.2, 690.25, "2026-10-27", "2026-10-28", "fvg"))
        self.assertEqual(z["status"], "fresh")             # never revisited by 23 Nov
        st = smc.Engine(self.s, "1d").run(b[0]["i"]).state()
        r = st["dealing_range"]
        self.assertEqual((r["low"], r["high"], r["position"], r["zone"], r["ote"]),
                         (669.2, 741.3, 0.936, "premium", [684.34, 696.6]))
        self.assertEqual([(f["bottom"], f["top"]) for f in st["bull_fvg"][:2]], [(700.75, 719.25), (695.5, 706.05)])


class TestTcs15m(unittest.TestCase):
    """§12.3 TCS.NS 15-minute, Mon 23 Mar 2026: a textbook "sweep, CHoCH, OB" that did not pay."""

    @classmethod
    def setUpClass(cls):
        cls.s = load("TCS.NS", "15m")
        cls.e = smc.Engine(cls.s, "15m").run()

    def test_daily_context_20_mar(self):
        d = load("TCS.NS", "1d")
        st = smc.Engine(d, "1d").run(idx_of(d, "2026-03-20")).state()
        self.assertEqual(st["bias"], -1)
        self.assertEqual((st["last_swing_break"]["kind"], st["last_swing_break"]["time"], st["last_swing_break"]["level"]),
                         ("CHoCH", "2026-02-06", 2960.5))
        self.assertAlmostEqual(st["dealing_range"]["position"], 0.04, places=2)

    def test_pools_before_the_open(self):
        T = lambda k: smc._fmt_time(self.s.t[k], "15m")   # noqa: E731
        lows = {(T(p["j"]), p["level"]) for p in self.e.swing.pivots if p["kind"] == "low"}
        highs = {(T(p["j"]), p["level"]) for p in self.e.swing.pivots if p["kind"] == "high"}
        self.assertIn(("2026-03-19 15:00", 2350.7), lows)
        self.assertIn(("2026-03-20 09:15", 2401.3), highs)

    def test_sweeps_choch_and_ob(self):
        sw = [e for e in at(self.e, "2026-03-23 09:15") if e["type"] == "sweep"]
        self.assertEqual([(e["side"], e["level"], e["major"]) for e in sw], [("ssl", 2350.7, True)])
        sw = [e for e in at(self.e, "2026-03-23 09:30") if e["type"] == "sweep"]
        self.assertEqual([(e["side"], e["level"]) for e in sw], [("bsl", 2401.3)])   # a sweep, not a break
        self.assertFalse([e for e in at(self.e, "2026-03-23 09:30") if e["type"] == "break"])
        b = [e for e in at(self.e, "2026-03-23 10:30") if e["type"] == "break"]
        self.assertEqual([(e["kind"], e["scope"], e["dir"], e["level"]) for e in b], [("CHoCH", "swing", 1, 2401.3)])
        z = self.e.obs[b[0]["ob"]]
        self.assertEqual((z["bottom"], z["top"], smc._fmt_time(self.s.t[z["k"]], "15m")),
                         (2349.6, 2375.7, "2026-03-23 09:15"))   # the up-closing open candle: same-session rule
        t = [e for e in at(self.e, "2026-03-23 11:30") if e["type"] == "ob_touch" and e["ob"] == b[0]["ob"]]
        self.assertEqual(len(t), 1)
        self.assertTrue(t[0]["held"])
        T = lambda k: smc._fmt_time(self.s.t[k], "15m")   # noqa: E731
        self.assertEqual(T(z["break_i"]), "2026-03-30 14:15")          # became a bearish breaker
        self.assertEqual(T(z["breaker_end_i"]), "2026-04-01 09:15")    # the breaker failed
        self.assertEqual(z["status"], "breaker_failed")


# ------------------------------------------------------------------ shapes, text and drawables

STATE_KEYS = {"interval", "as_of", "close", "atr", "bias", "internal_trend", "last_swing_break", "last_internal_break",
              "swing_high", "swing_low", "dealing_range", "bull_ob", "bear_ob", "breaker_above", "breaker_below",
              "bull_fvg", "bear_fvg", "bsl", "ssl", "recent_sweep", "inducement", "features"}


class TestShapes(unittest.TestCase):
    def test_state_and_features(self):
        for sym, iv in (("RELIANCE.NS", "1d"), ("TCS.NS", "15m"), ("SBIN.NS", "60m")):
            r = smc.analyze_series(load(sym, iv), iv)
            st = r["state"]
            self.assertEqual(set(st), STATE_KEYS)
            self.assertIn(st["bias"], (-1, 0, 1))
            for k in ("bull_ob", "bear_ob", "bull_fvg", "bear_fvg", "bsl", "ssl"):
                self.assertLessEqual(len(st[k]), 3)
            for z in st["bull_ob"] + st["bull_fvg"]:
                self.assertLessEqual(z["bottom"], st["close"])
                self.assertAlmostEqual(z["dist_atr"], (z["top"] - st["close"]) / st["atr"], delta=0.02)
                self.assertEqual(z["inside"], z["bottom"] <= st["close"] <= z["top"])
            near = [z["top"] for z in st["bull_ob"]]
            self.assertEqual(near, sorted(near, reverse=True))      # nearest first
            for q in st["bsl"]:
                self.assertGreaterEqual(q["level"], st["close"])
                self.assertIn(q["kind"], ("equal", "swing", "internal"))
            f = smc.state_features(st)
            self.assertEqual(tuple(f), smc.FEATURE_KEYS)
            self.assertEqual(len(f), 22)
            for v in f.values():
                self.assertTrue(v is None or isinstance(v, (int, float)))
            for k in ("bars", "start_index", "notes", "events", "summary", "structure", "last_event"):
                self.assertIn(k, r)
            self.assertTrue(r["summary"].endswith(smc.EVIDENCE_NOTE))
            json.dumps(r, allow_nan=False)
            self.assertEqual(smc.state_features(None), {})

    def test_drawables_are_clipped_and_capped(self):
        for sym, iv in (("RELIANCE.NS", "1d"), ("HDFCBANK.NS", "1d"), ("TCS.NS", "15m"), ("SBIN.NS", "60m")):
            s = load(sym, iv)
            r = smc.analyze_series(s, iv)
            for bars, cap in ((None, 40), (70, 40), (130, 12), (300, 80)):
                out = smc.drawables(r, max_items=cap, bars=bars)
                nb = bars or smc.DRAW_BARS[iv]
                first = smc.lwc_time(s.t[len(s) - nb], iv)
                self.assertLessEqual(len(out), cap)
                self.assertTrue(out)
                for x in out:
                    self.assertIn(x["type"], ("range", "zone", "line", "liquidity", "pivot", "marker"))
                    self.assertFalse([k for k in x if k.startswith("_")])
                    for k in ("from", "time"):
                        if k in x:
                            self.assertGreaterEqual(x[k], first, (sym, iv, bars, x))
                    for k in ("to",):
                        if x.get(k) is not None:
                            self.assertGreaterEqual(x[k], first)
                    if x["type"] == "zone":
                        self.assertIn(x["kind"], ("ob", "breaker", "fvg", "ifvg"))
                        self.assertIn(x["colour"], ("up", "down"))
                        self.assertLessEqual(x["bottom"], x["top"])
                        self.assertIsNone(x["to"])
                        self.assertIn(x["status"], ("fresh", "mitigated", "breaker", "open", "partial", "inverse"))
                    if x["type"] == "line":
                        self.assertIn(x["kind"], ("BOS", "CHoCH"))
                        self.assertLessEqual(x["from"], x["to"])
                    if x["type"] == "liquidity":
                        self.assertIn(x["label"], ("BSL", "SSL", "EQH", "EQL"))
                        self.assertIn(x["status"], ("active", "swept", "taken"))
                    if x["type"] == "marker":
                        self.assertIn(x["text"], ("SSL swept", "BSL swept"))
                        self.assertEqual(x["position"], "belowBar" if x["side"] == "ssl" else "aboveBar")
                mk = [x["time"] for x in out if x["type"] == "marker"]
                self.assertEqual(mk, sorted(mk))           # setMarkers needs them sorted
                self.assertEqual([x["type"] for x in out][:1], ["range"])
                json.dumps(out, allow_nan=False)
            # first_time clips the same way as bars
            k = len(s) - 50
            a = smc.drawables(r, first_time=smc.lwc_time(s.t[k], iv))
            b = smc.drawables(r, bars=50)
            self.assertEqual(a, b)
            if iv == "1d":
                self.assertTrue(all(isinstance(x.get("from", x.get("time")), str) for x in a))
            else:
                self.assertTrue(all(isinstance(x.get("from", x.get("time")), int) for x in a))
        self.assertEqual(smc.drawables({"available": False}), [])

    def test_reliance_chart_objects(self):
        s = load("RELIANCE.NS", "1d")
        out = smc.drawables(smc.analyze_series(s, "1d"), max_items=60)
        lines = [(x["kind"], x["scope"], x["level"], x["to"]) for x in out if x["type"] == "line"]
        self.assertIn(("CHoCH", "swing", 1333.0, "2026-11-11"), lines)
        zones = [(x["kind"], x["bottom"], x["top"], x["status"]) for x in out if x["type"] == "zone"]
        # spec §9.2: zones containing the close plus the nearest 3 above and 3 below; the swing OB
        # 1,152.20-1,185.50 is the 4th below on 23 Nov, so it is in the state but not on the chart
        self.assertEqual(zones, [("ifvg", 1371.6, 1391.3, "inverse"), ("fvg", 1393.5, 1417.5, "open"),
                                 ("ifvg", 1437.0, 1450.0, "inverse"), ("breaker", 1314.9, 1345.9, "breaker"),
                                 ("breaker", 1304.1, 1333.0, "breaker"), ("fvg", 1320.0, 1324.0, "partial")])
        e = smc.Engine(s, "1d").run()
        below = sorted([(z["top"], z["bottom"]) for z in e.obs if z["end_i"] is None and z["displacement"]
                        and z["top"] < 1351.0 and z["status"] in ("fresh", "mitigated", "breaker")] +
                       [(f["top"], f["bottom"]) for f in e.fvgs if f["end_i"] is None and f["top"] < 1351.0
                        and f["status"] in ("open", "partial", "inverse")], reverse=True)
        self.assertEqual(sorted(z[1] for z in zones if z[2] < 1351.0), sorted(b for _t, b in below[:3]))
        self.assertIn((1185.5, 1152.2), below[3:])
        self.assertIn(("fvg", 1320.0, 1324.0, "partial"), zones)     # only the unfilled part of 1,320-1,327
        liq =[(x["label"], x["level"], x["status"]) for x in out if x["type"] == "liquidity"]
        self.assertIn(("EQL", 1152.2, "active"), liq)
        marks = [(x["time"], x["text"]) for x in out if x["type"] == "marker"]
        self.assertIn(("2026-11-11", "BSL swept"), marks)
        rng = out[0]
        self.assertEqual((rng["low"], rng["high"], rng["ote"]), (1152.2, 1390.0, [1202.14, 1242.56]))

    def test_combine_bias(self):
        mk = lambda b: {"bias": b}   # noqa: E731
        cb = smc.combine_bias({"1d": mk(1), "60m": mk(1), "15m": mk(-1)})   # RELIANCE 23 Nov (spec §8.1)
        self.assertEqual((cb["score"], cb["label"], cb["aligned"]), (0.6, "bullish", False))
        cb = smc.combine_bias({"1d": mk(1), "60m": mk(1), "15m": mk(1)})
        self.assertEqual((cb["score"], cb["aligned"], cb["label"]), (1.0, True, "bullish, all timeframes agree"))
        cb = smc.combine_bias({"1d": mk(1), "60m": mk(-1), "15m": mk(-1)})
        self.assertEqual(cb["label"], "bullish daily, lower timeframes pulling back")
        cb = smc.combine_bias({"1d": mk(0), "15m": mk(1)})
        self.assertEqual(cb["label"], "no clear daily structure")
        self.assertEqual(smc.combine_bias({})["score"], 0.0)

    def test_pick_block(self):
        d = smc.Engine(load("RELIANCE.NS", "1d"), "1d").run().state()
        m = smc.Engine(load("RELIANCE.NS", "15m"), "15m").run().state()
        b = smc.pick_block(d)
        self.assertEqual((b["bias"], b["aligned"], b["zone"], b["timeframes"]), ("bullish", True, "premium", ["1d"]))
        self.assertEqual(set(b["nearest"]), {"bullish_ob", "bullish_fvg", "buy_side_liquidity", "sell_side_liquidity"})
        self.assertEqual((b["nearest"]["bullish_ob"]["bottom"], b["nearest"]["bullish_ob"]["top"]), (1152.2, 1185.5))
        self.assertEqual(b["nearest"]["sell_side_liquidity"]["level"], 1152.2)
        self.assertEqual(b["last_event"]["type"], "CHoCH")
        self.assertTrue(b["summary"].endswith(smc.EVIDENCE_NOTE))
        bi = smc.pick_block(d, m)                          # daily +1, 15m -1: the daily sign leads
        self.assertEqual((bi["bias"], bi["aligned"], bi["timeframes"]), ("bullish", False, ["1d", "15m"]))
        self.assertEqual(bi["last_event"]["timeframe"], "15m")
        none = smc.pick_block(None)
        self.assertEqual((none["available"], none["bias"], none["aligned"]), (False, "neutral", False))
        self.assertIn(smc.EVIDENCE_NOTE, none["summary"])
        json.dumps([b, bi, none], allow_nan=False)

    def test_multi_timeframe_block_shape(self):
        d = load("RELIANCE.NS", "1d")
        m5 = data.read_fixture(data.fixture_path("RELIANCE.NS", "5m", [FIX]))
        r = smc.multi_timeframe("RELIANCE.NS", daily=d, intraday=m5)
        self.assertTrue(r["available"])
        self.assertEqual(set(r["bias"]), {"combined", "1d", "60m", "15m", "score", "label", "aligned"})
        self.assertEqual((r["bias"]["combined"], r["bias"]["1d"], r["bias"]["60m"], r["bias"]["15m"], r["bias"]["score"]),
                         ("bullish", "bullish", "bullish", "bearish", 0.6))
        for iv in ("1d", "60m", "15m"):
            tf = r["timeframes"][iv]
            self.assertTrue(tf["available"])
            for k in ("structure", "last_event", "zones", "liquidity", "premium_discount", "recent_sweep"):
                self.assertIn(k, tf)
            self.assertEqual(set(tf["zones"]) >= {"bullish_ob", "bearish_ob", "bullish_fvg", "bearish_fvg"}, True)
            self.assertEqual(set(tf["liquidity"]), {"buy_side", "sell_side"})
            self.assertEqual(set(tf["premium_discount"]) >= {"zone", "eq", "range"}, True)
            self.assertLessEqual(len(r["drawables"][iv]), 40)
        self.assertEqual(r["timeframes"]["1d"]["premium_discount"]["zone"], "premium")
        self.assertEqual(r["evidence_note"], smc.EVIDENCE_NOTE)
        self.assertTrue(r["summary"].endswith(smc.EVIDENCE_NOTE))
        self.assertIn("smc_mtf_score", r["features"])
        self.assertIn("h1_smc_bias", r["features"])
        self.assertIn("m15_smc_bias", r["features"])
        self.assertEqual(len(r["features"]), 22 * 3 + 1)
        json.dumps(r, allow_nan=False)
        # fails soft without intraday bars
        r2 = smc.multi_timeframe("RELIANCE.NS", daily=d, intraday=data.Series("RELIANCE.NS", "5m", "fixture"))
        self.assertTrue(r2["available"])
        self.assertFalse(r2["timeframes"]["15m"]["available"])
        self.assertEqual(r2["drawables"]["15m"], [])


# ------------------------------------------------------------------ data quirks

class TestDataQuirks(unittest.TestCase):
    def _split_series(self):
        """RELIANCE daily with the bars before 2026-06-01 doubled (a raw 1:2 split / 1:1 bonus), unadjusted."""
        s = load("RELIANCE.NS", "1d")
        raw = s.slice(0, None)
        k = idx_of(s, "2026-06-01")
        for arr in (raw.o, raw.h, raw.l, raw.c):
            for j in range(k):
                arr[j] = arr[j] * 2
        raw.adjusted = False
        raw.provider = "nse-bhavcopy"
        return s, raw, k

    def test_unadjusted_series_restarts_after_a_split_gap(self):
        s, raw, k = self._split_series()
        start, note = smc.unadjusted_start(raw)
        self.assertEqual(start, k)
        self.assertIn("corporate action", note)
        r = smc.analyze_series(raw, "1d")
        self.assertTrue(r["available"])
        self.assertEqual(r["start_index"], k)
        self.assertTrue(any("not split/bonus adjusted" in n for n in r["notes"]))
        ref = smc.Engine(s.slice(k, None), "1d").run().state()      # same as starting after the action date
        self.assertEqual(jdump(r["state"]), jdump(ref))
        tl = smc.Timeline(raw, "1d")
        self.assertEqual(tl.start, k)
        self.assertEqual(set(tl.bias[:k]), {0})
        # the same bars marked adjusted would run straight through the fake gap
        raw.adjusted = True
        self.assertEqual(smc.unadjusted_start(raw), (0, None))

    def test_unadjusted_without_a_gap_runs_with_a_note_and_short_remainder_is_refused(self):
        s = load("TITAN.NS", "1d").slice(0, None)
        s.adjusted = False
        r = smc.analyze_series(s, "1d")
        self.assertTrue(r["available"])
        self.assertEqual(r["start_index"], 0)
        self.assertTrue(any("no corporate-action-sized gap" in n for n in r["notes"]))
        _s, raw, k = self._split_series()
        short = raw.slice(k - 40, k + 10)            # 40 raw bars, the split gap, then only 10 bars
        r = smc.analyze_series(short, "1d")
        self.assertFalse(r["available"])
        self.assertIn("needs %d" % smc.MIN_BARS, r["reason"])

    def test_forming_bar_is_dropped(self):
        s = load("HDFCBANK.NS", "1d").slice(0, None)
        s.last_bar_complete = False
        r = smc.analyze_series(s, "1d")
        self.assertEqual(r["as_of"], s.date(len(s) - 2).isoformat())
        self.assertTrue(any("forming" in n for n in r["notes"]))

    def test_short_and_empty(self):
        s = load("HDFCBANK.NS", "1d")
        r = smc.analyze_series(s.upto(10), "1d")
        self.assertFalse(r["available"])
        self.assertEqual(smc.drawables(r), [])
        self.assertFalse(smc.analyze_series(None, "1d")["available"])
        tl = smc.Timeline(s.slice(0, 0), "1d")
        self.assertEqual(tl.n, 0)

    def test_coarser_timeframe_is_resampled_finer_refused(self):
        m5 = data.read_fixture(data.fixture_path("TCS.NS", "5m", [FIX]))
        a = smc.analyze_series(m5, "15m")
        b = smc.analyze_series(load("TCS.NS", "15m"), "15m")
        self.assertTrue(a["available"])
        self.assertEqual(jdump(a["state"]), jdump(b["state"]))
        self.assertEqual(smc.drawables(a), smc.drawables(b))
        self.assertTrue(any("built from 5m bars" in n for n in a["notes"]))
        c = smc.analyze_series(load("TCS.NS", "1d"), "15m")
        self.assertFalse(c["available"])
        self.assertIn("cannot be turned into", c["reason"])

    def test_steps_must_be_in_order(self):
        e = smc.Engine(load("ITC.NS", "1d"), "1d")
        e.step(0)
        with self.assertRaises(ValueError):
            e.step(5)


# ------------------------------------------------------------------ speed

class TestSpeed(unittest.TestCase):
    def test_fifty_stocks(self):
        syms = sorted(f[:-len("_1d.json.gz")] for f in os.listdir(FIX) if f.endswith("_1d.json.gz") and
                      not f.startswith("NIFTY"))
        series = [load(s, "1d") for s in syms]
        t0 = time.time()
        for s in series:
            r = smc.analyze_series(s, "1d")
            self.assertTrue(r["available"])
            smc.drawables(r)
        daily = time.time() - t0
        t0 = time.time()
        for s in series:
            smc.Timeline(s, "1d")
        tl = time.time() - t0
        m15 = load("TCS.NS", "15m")
        t0 = time.time()
        smc.analyze_series(m15, "15m")
        one15 = time.time() - t0
        sys.stderr.write("\n  smc timing: %d stocks x ~495 daily bars analyze+drawables %.2f s, Timeline %.2f s; "
                         "TCS 15m (%d bars, one year) %.2f s\n" % (len(series), daily, tl, len(m15), one15))
        self.assertEqual(len(series), 50)
        self.assertLess(daily, 10.0)
        self.assertLess(tl, 10.0)
        self.assertLess(one15, 5.0)


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "live network test (set NSETRADER_LIVE=1)")
class TestLive(unittest.TestCase):
    def test_multi_timeframe_live(self):
        t0 = time.time()
        r = smc.multi_timeframe("RELIANCE.NS")
        took = time.time() - t0
        sys.stderr.write("\n  live smc.multi_timeframe(RELIANCE.NS) %.1f s; bias %s; notes %s\n"
                         % (took, r["bias"], r["notes"][:3]))
        self.assertTrue(r["available"], r.get("reason"))
        self.assertTrue(r["timeframes"]["1d"]["available"])
        self.assertLessEqual(r["timeframes"]["1d"]["as_of"], market.now_ist().date().isoformat())
        self.assertTrue(r["summary"].endswith(smc.EVIDENCE_NOTE))
        json.dumps(r, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
