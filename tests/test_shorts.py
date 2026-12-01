"""Intraday short sales (docs/design/shorts-zones.md): setups, simulation, charges and sizing, ticks, the picker's
side input, the live check and the risk / budget / broker skills. Offline: synthetic bars and tests/fixtures/.
"""

import copy
import datetime
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import costs, data, livecheck, market, picker, setups, simulate, symbols  # noqa: E402
from tests.test_setups import (SESSION, daily_all, daily_before, intraday_all, make_5m, make_daily,  # noqa: E402
                               on_tick)

FIX = os.path.join(ROOT, "tests", "fixtures", "market")
SKILLS = os.path.join(ROOT, ".claude", "skills")
_CACHE = None


def setUpModule():
    global _CACHE
    _CACHE = tempfile.mkdtemp(prefix="nsetrader-shorts-test-")


def tearDownModule():
    if _CACHE:
        shutil.rmtree(_CACHE, ignore_errors=True)


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SKILLS, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_pick(now, **kw):
    with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": now, "NSETRADER_CACHE": _CACHE}):
        os.environ.pop("NSETRADER_PROVIDERS", None)
        return picker.pick(**kw)


def picks_of(res):
    return ([res["best"]] if res["best"] else []) + res["alternatives"]


DAILY = make_daily([(100, 102, 98, 100, 100000)] * 40, last_date=datetime.date(2026, 11, 20))
ORB_DOWN = [("09:15", 99.8, 100.4, 99.2, 99.5, 1000), ("09:20", 99.5, 99.9, 99.1, 99.4, 1000),
            ("09:25", 99.4, 100.0, 99.3, 99.6, 1000)]
PDL_BARS = [("09:15", 98.6, 98.9, 98.4, 98.5, 1000), ("09:20", 98.5, 98.7, 98.3, 98.4, 1000),
            ("09:25", 98.4, 98.6, 98.2, 98.3, 1000), ("09:30", 98.3, 98.4, 98.1, 98.2, 1000),
            ("09:35", 98.2, 98.3, 97.7, 97.8, 3000)]


# ------------------------------------------------------------------ setups

class ShortSetupRules(unittest.TestCase):
    def test_registries_are_separate_and_long_ones_unchanged(self):
        self.assertEqual(list(setups.SHORT_INTRADAY_DETECTORS),
                         ["orb_breakdown", "vwap_rejection", "pdl_breakdown", "gap_down_and_go"])
        self.assertEqual(list(setups.SHORT_NEXT_SESSION_DETECTORS),
                         ["next_weak_close", "next_nr7_support", "next_downtrend"])
        self.assertEqual(list(setups.NEXT_SESSION_DETECTORS), ["next_strong_close", "next_nr7_inside", "next_trend"])
        for k in setups.SHORT_SETUP_IDS:
            self.assertIn(k, setups.SETUP_LABELS)
            self.assertNotIn(k, setups.INTRADAY_DETECTORS)
            self.assertTrue(setups.SHORT_INTRADAY_DETECTORS.get(k) or setups.SHORT_NEXT_SESSION_DETECTORS.get(k))
        for fn in list(setups.SHORT_INTRADAY_DETECTORS.values()) + list(setups.SHORT_NEXT_SESSION_DETECTORS.values()):
            self.assertIn("Rule", fn.__doc__ or "")

    def test_orb_breakdown_levels(self):
        s = make_5m(SESSION, ORB_DOWN + [("09:30", 99.5, 99.6, 98.8, 98.9, 1500)])
        st = setups.SHORT_INTRADAY_DETECTORS["orb_breakdown"](s, 3, DAILY)
        self.assertIsNotNone(st)
        self.assertEqual((st.side, st.entry_type, st.entry), ("short", "market", 98.9))
        self.assertEqual(st.stop, 99.76)                             # one tick ABOVE the midpoint 99.75
        self.assertIn("midpoint", st.stop_basis)
        self.assertEqual(st.ta_target, 98.0)                         # the previous day's low / 20-day low below
        self.assertEqual(st.valid_until, "2026-11-23T09:40:00+05:30")
        self.assertEqual((st.meta["orb_low"], st.meta["side"]), (99.1, "short"))
        self.assertIn("bought back (flat) by 15:05 IST", st.reasons[-1])
        self.assertTrue(st.stop > st.entry > st.ta_target)
        self.assertEqual(setups.detect_intraday_at(s, 3, DAILY), [])     # the long side sees nothing here

    def test_orb_breakdown_needs_volume_and_the_first_close(self):
        s = make_5m(SESSION, ORB_DOWN + [("09:30", 99.5, 99.6, 98.8, 98.9, 1100)])
        self.assertIsNone(setups.SHORT_INTRADAY_DETECTORS["orb_breakdown"](s, 3, DAILY))
        s = make_5m(SESSION, ORB_DOWN + [("09:30", 99.5, 99.6, 98.9, 99.0, 1500),
                                         ("09:35", 99.0, 99.1, 98.6, 98.7, 1500)])
        self.assertIsNotNone(setups.SHORT_INTRADAY_DETECTORS["orb_breakdown"](s, 3, DAILY))
        self.assertIsNone(setups.SHORT_INTRADAY_DETECTORS["orb_breakdown"](s, 4, DAILY))   # second close below

    def test_nothing_in_the_opening_range_or_after_1430(self):
        s = make_5m(SESSION, ORB_DOWN)
        for i in range(3):
            self.assertEqual(setups.detect_intraday_short_at(s, i, DAILY), [])
        late = [("%02d:%02d" % divmod(9 * 60 + 30 + 5 * k, 60), 99.5, 99.7, 99.3, 99.5, 1000)
                for k in range(int((14 * 60 + 25 - (9 * 60 + 30)) / 5))]
        s = make_5m(SESSION, ORB_DOWN + late + [("14:25", 99.4, 99.5, 98.7, 98.8, 3000)])
        self.assertEqual(setups.detect_intraday_short_at(s, len(s) - 1, DAILY), [])     # ends 14:30: too late

    def test_pdl_and_gap_down(self):
        s = make_5m(SESSION, PDL_BARS)
        found = {x.id: x for x in setups.detect_intraday_short_at(s, 4, DAILY)}
        self.assertEqual(set(found), {"orb_breakdown", "pdl_breakdown", "gap_down_and_go"})
        pdl = found["pdl_breakdown"]
        self.assertEqual((pdl.entry, pdl.stop, pdl.ta_target), (97.8, 98.61, 94.0))       # stop above the 3-bar shelf
        self.assertEqual(pdl.meta["measured_move"], 94.0)                                 # 98 - (102 - 98)
        gap = found["gap_down_and_go"]
        self.assertEqual(gap.stop, 98.91)                                                 # one tick above the ORB high
        self.assertEqual(gap.meta["gap_pct"], -1.4)
        for st in found.values():
            self.assertEqual(st.side, "short")
            self.assertTrue(on_tick(st.entry) and on_tick(st.stop))
            self.assertTrue(0.3 - 1e-6 <= (st.stop - st.entry) / st.entry * 100 <= 2.0 + 0.2)

    def test_stop_clamps_round_up(self):
        st, basis, clamp = setups._intra_stop_short(100.0, [(100.05, "the level")])        # too close: 0.3% minimum
        self.assertEqual((st, clamp), (100.3, "min"))
        st, basis, clamp = setups._intra_stop_short(100.0, [(105.0, "the level")])         # too far: 2% maximum
        self.assertEqual((st, clamp), (102.0, "max"))
        self.assertIn("above entry", basis)

    def test_next_session_weak_close(self):
        rows = [(100, 101, 99, 100, 100000)] * 39 + [(100, 100.5, 96.0, 96.4, 250000)]
        d = make_daily(rows, last_date=datetime.date(2026, 11, 20))
        found = {x.id: x for x in setups.detect_next_session_short_at(d, len(d) - 1)}
        st = found["next_weak_close"]
        self.assertEqual((st.side, st.entry_type, st.style), ("short", "stop", "intraday"))
        self.assertTrue(st.meta["provisional"])
        self.assertEqual(st.meta["session_date"], "2026-11-23")
        self.assertEqual(st.entry, setups._tick_below(min(96.0, 96.4 - 0.2 * st.meta["atr"])))
        self.assertTrue(st.stop > st.entry)
        self.assertEqual(st.valid_until, "2026-11-23T14:30:00+05:30")
        self.assertIn("lower of the plan's entry and one tick below the 09:15-09:30 low", st.stop_basis)
        self.assertEqual(setups.detect_next_session_at(d, len(d) - 1), [])        # no long plan on that close

    def test_no_look_ahead_and_history_on_real_bars(self):
        m5, (dl, _idx) = intraday_all(), daily_all()
        checked = 0
        for sym, s in list(m5.items())[:5]:
            d = dl.get(sym)
            if d is None:
                continue
            for sid, fn in setups.SHORT_INTRADAY_DETECTORS.items():
                for i, st in setups.history(s, sid, daily=d)[:3]:
                    self.assertEqual(st.to_dict(), fn(s, i, d).to_dict())                  # history == detector
                    cut = fn(s.upto(i), i, daily_before(d, s.date(i)))
                    self.assertEqual(st.to_dict(), cut.to_dict(), (sym, sid, i))           # no look-ahead
                    self.assertEqual(st.side, "short")
                    self.assertTrue(st.stop > st.entry)
                    if st.ta_target is not None:
                        self.assertLess(st.ta_target, st.entry)
                    checked += 1
        self.assertGreater(checked, 5)
        for i, st in setups.history(dl["RELIANCE.NS"], "next_nr7_support", start=-40):
            self.assertEqual(st.to_dict(), setups.SHORT_NEXT_SESSION_DETECTORS["next_nr7_support"](
                dl["RELIANCE.NS"].upto(i), i).to_dict())


# ------------------------------------------------------------------ simulation

class ShortSimulation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": "2026-11-20 16:00"}):
            cls.d = data.get_series("HDFCBANK.NS", "1d", 730)
            cls.m5 = data.get_series("HDFCBANK.NS", "5m", 100)

    def test_mirror_is_reciprocal(self):
        m = simulate.mirror_series(self.d, 100.0)
        self.assertAlmostEqual(m.h[5], 10000.0 / self.d.l[5])
        self.assertAlmostEqual(m.l[5], 10000.0 / self.d.h[5])
        self.assertEqual(m.t, self.d.t)
        back = simulate.mirror_series(m, 100.0)
        self.assertAlmostEqual(back.c[-1], self.d.c[-1])

    def test_daily_symmetry(self):
        e = self.d.c[-1]
        s, t = e * 0.97, e * 1.05
        a = simulate.first_passage(self.d, e, s, t, 5, n=1500)
        b = simulate.first_passage(simulate.mirror_series(self.d), e, e * e / s, e * e / t, 5, n=1500, side="short")
        self.assertEqual((a["p_target"], a["p_stop"], a["p_neither"]), (b["p_target"], b["p_stop"], b["p_neither"]))
        self.assertEqual(a["seed"], b["seed"])
        self.assertEqual(b["side"], "short")
        self.assertEqual(a["bars_to_target"], b["bars_to_target"])

    def test_intraday_symmetry_and_fill(self):
        e = self.m5.c[-1]
        s, t = e * 0.99, e * 1.008
        mm = simulate.mirror_series(self.m5)
        a = simulate.first_passage(self.m5, e, s, t, None, slot_aware=True, n=1500)
        b = simulate.first_passage(mm, e, e * e / s, e * e / t, None, slot_aware=True, n=1500, side="short")
        self.assertEqual((a["p_target"], a["p_stop"]), (b["p_target"], b["p_stop"]))
        self.assertEqual((a["start"], a["end"], a["flat_by"]), (b["start"], b["end"], b["flat_by"]))
        self.assertEqual(b["flat_by"], "15:05")                              # the flat-by, never later
        pa = simulate.p_fill(self.m5, e * 1.003, slot_aware=True)
        pb = simulate.p_fill(mm, e / 1.003, slot_aware=True, side="short")
        self.assertEqual(pa, pb)
        self.assertEqual(simulate.p_fill(self.m5, e * 1.01, slot_aware=True, side="short"), 1.0)  # already below

    def test_short_levels_and_outcomes(self):
        e = self.d.c[-1]
        with self.assertRaises(simulate.SimulationError):
            simulate.first_passage(self.d, e, e * 0.98, e * 0.97, 5, side="short")       # stop below a short
        with self.assertRaises(simulate.SimulationError):
            simulate.first_passage(self.d, e, e * 1.02, e * 1.03, 5, side="short")       # target above a short
        sim = simulate.first_passage(self.d, e, e * 1.02, e * 0.97, 5, n=1000, side="short")
        self.assertAlmostEqual(sim["r_at_target"], 1.5, places=3)
        self.assertGreaterEqual(sim["mfe_pct"]["p90"], sim["mfe_pct"]["p10"])
        self.assertEqual(sim["inputs"]["side"], "short")
        dur = simulate.duration_summary(sim, p_hit=0.05, series=self.d)                  # re-runs on the short side
        self.assertIn("unit", dur)

    def test_analogs_bar_touching_both_is_the_stop(self):
        day = datetime.date(2026, 11, 2)
        rows = [(100, 101, 99, 100, 1000)] * 30 + [(100, 100.2, 99.0, 99.2, 1000), (99.2, 101.5, 97.0, 98.0, 1000),
                                                   (98, 98.5, 97.5, 98, 1000)]
        s = make_daily(rows, last_date=day)

        class St:
            id, entry, stop, entry_type = "x", 99.2, 101.0, "market"

        hist = lambda series, sid: [(30, St())]                                # noqa: E731
        an = simulate.analogs(s, "x", 1.5, 2, history=hist, side="short")
        self.assertEqual((an["n"], an["stop_first"], an["side"]), (1, 1, "short"))
        self.assertAlmostEqual(an["events"][0]["r"], -1.0)
        rows[31] = (99.2, 100.0, 97.0, 98.0, 1000)                              # only the target this time
        s = make_daily(rows, last_date=day)
        an = simulate.analogs(s, "x", 1.5, 2, history=hist, side="short")
        self.assertEqual(an["target_first"], 1)
        self.assertEqual(an["events"][0]["target"], market.round_to_tick(99.2 * 0.985, "up"))


# ------------------------------------------------------------------ charges, sizing, ticks

class ShortCosts(unittest.TestCase):
    def test_short_charges_put_stt_on_the_sale_and_stamp_on_the_buy_back(self):
        c = costs.short_charges(100000, 99000)
        self.assertEqual(c, costs.charges(99000, 100000, "MIS"))
        self.assertEqual(c["stt"], 25.0)                       # 0.025% of the 1,00,000 sale
        self.assertEqual(c["stamp"], 3.0)                      # 0.003% of the 99,000 buy-back, to the rupee
        with self.assertRaises(ValueError):
            costs.short_charges(100000, 99000, "CNC")

    def test_size_position_short(self):
        p = costs.size_position(100000, 999.0, 1012.6, 980.0, "MIS", risk_amount=1000, side="short")
        q = p["qty"]
        self.assertEqual((p["side"], p["product"], p["limited_by"]), ("short", "MIS", "risk"))

        def loss(n):
            return n * (1012.6 - 999.0) + costs.charges(n * 1012.6, n * 999.0, "MIS")["total"]
        self.assertLessEqual(loss(q), 1000 + 1e-9)
        self.assertGreater(loss(q + 1), 1000)
        self.assertAlmostEqual(p["max_loss_net"], round(loss(q), 2), places=2)
        self.assertAlmostEqual(p["profit_at_target"], q * (999.0 - 980.0), places=2)
        self.assertIn("sold short", p["limit_note"])
        cap = costs.size_position(10000, 999.0, 1012.6, 980.0, "MIS", risk_amount=5000, side="short")
        self.assertEqual((cap["limited_by"], cap["qty"]), ("capital", 10))     # no leverage: the sale is backed
        self.assertLessEqual(cap["cash_needed"], 10000)
        for bad in ((999.0, 990.0, 980.0), (999.0, 1012.6, 1000.0)):
            with self.assertRaises(ValueError):
                costs.size_position(100000, *bad, "MIS", risk_amount=1000, side="short")
        with self.assertRaises(ValueError):
            costs.size_position(100000, 999.0, 1012.6, 980.0, "CNC", risk_amount=1000, side="short")

    def test_tick_rounding_direction(self):
        o = costs.order_prices(1000.03, 1010.01, "stop", side="short")
        self.assertEqual(o["entry"], 1000.0)                   # the trigger rounds DOWN
        self.assertEqual(o["stop"], 1010.1)                    # the stop rounds UP
        self.assertLessEqual(o["sell_limit"], o["entry"] * 0.999 + 1e-9)       # the sell limit rounds DOWN
        self.assertGreaterEqual(o["stop_limit"], o["stop"] * 1.0025 - 1e-9)     # the stop's buy limit rounds UP
        self.assertEqual((o["side"], o["entry_limit"]), ("short", o["sell_limit"]))
        self.assertNotIn("buy_limit", o)
        z = costs.order_prices(10.0, 10.01, "market", side="short", entry_buffer_pct=0, stop_limit_gap_pct=0)
        self.assertEqual((z["sell_limit"], z["stop_limit"]), (9.99, 10.02))   # at least one tick each way
        self.assertEqual(costs.order_prices(1000.0, 990.0)["side"], "long")
        self.assertEqual(picker._target_for(1000.0, 0.83, "short"), 991.7)     # 991.70 exactly: UP = closer
        self.assertEqual(picker._target_for(1000.03, 0.5, "short"), market.round_to_tick(1000.03 * 0.995, "up"))
        self.assertGreater(picker._target_for(1000.03, 0.5, "short"), 1000.03 * 0.995 - 1e-9)
        st, clamp = picker._clamp_stop_short(1000.0, 1000.5)
        self.assertEqual((st, clamp), (1003.0, "min"))


# ------------------------------------------------------------------ the picker

class PickerSide(unittest.TestCase):
    def test_parse_side_and_the_swing_short(self):
        self.assertEqual(picker.parse_side(None), "long")
        self.assertEqual(picker.parse_side("BOTH"), "both")
        with self.assertRaises(picker.PickError):
            picker.parse_side("sideways")
        with self.assertRaises(picker.PickError) as e:
            picker.parse_side("short", "swing")
        self.assertIn("intraday only", str(e.exception))
        with self.assertRaises(picker.PickError) as e:
            run_pick("2026-11-20 16:00", capital=200000, target_pct=2, period="1w", risk_amount=5000,
                     symbols=["INFY.NS"], side="short")
        self.assertIn("Short selling is intraday only", str(e.exception))

    def test_both_with_a_swing_period_runs_long_and_warns(self):
        r = run_pick("2026-11-24 10:00", capital=500000, target_pct=3, period="1w", risk_amount=30000,
                     symbols=["INFY.NS", "TCS.NS"], side="both")
        self.assertEqual((r["inputs"]["side"], r["inputs"]["side_used"]), ("both", "long"))
        self.assertTrue(any("Shorts are intraday only" in w for w in r["warnings"]))
        self.assertTrue(all(p["side"] == "long" for p in picks_of(r)))

    def test_next_session_short_plan(self):
        r = run_pick("2026-11-20 16:00", capital=200000, target_pct=1.0, period="intraday", risk_amount=5000,
                     universe="nifty50", side="short")
        self.assertTrue(r["horizon"]["next_session_plan"])
        ps = picks_of(r)
        self.assertTrue(ps)
        for p in ps:
            self.assertEqual((p["side"], p["position"]["product"], p["orders"]["exit_order"]),
                             ("short", "MIS", "one SL buy, modified to the target"))
            self.assertTrue(p["stop"]["price"] > p["entry"]["price"] > p["target"]["price"])
            self.assertIn(p["setup"]["id"], setups.SHORT_SETUP_IDS)
            self.assertTrue(p["entry"]["instruction"].startswith("Sell short below"))
            self.assertTrue(p["exit_plan"]["target"]["action"].startswith("Buy back (cover) at the target"))
            self.assertTrue(p["exit_plan"]["stop"]["action"].startswith("Stop: buy back if price trades"))
            self.assertEqual(p["texts"]["entry"], "Sell short below %s" % market.format_inr(p["entry"]["price"]))
            self.assertTrue(any("NSE buys in through its auction" in w for w in p["warnings"]))
            self.assertTrue(any("Upper-circuit risk" in w for w in p["warnings"]))
            self.assertTrue(any("ASM / GSM" in w for w in p["warnings"]))
            self.assertEqual(p["entry"]["zone"], None)
            self.assertIsNone(p["orders"]["buy_limit"])
            self.assertEqual(p["orders"]["sell_limit"], p["position"]["sell_limit"])
            steps = " ".join(p["exit_plan"]["steps"])
            self.assertIn("ONE stop-loss order: an SL BUY", steps)
            self.assertIn("never place a separate target buy".lower(), steps.lower())
        self.assertTrue(any("Short sales are intraday (MIS) only" in w for w in r["warnings"]))
        self.assertIn("SHORT", picker.format_text(r))
        plan = picker.plan_json(r, ps[0])
        self.assertEqual((plan["side"], plan["direction"], plan["product"]), ("sell", "short", "MIS"))
        self.assertEqual(plan["zones"]["side"], "short")
        self.assertIn("rounded up", plan["target_detail"])

    def test_both_ranks_longs_and_shorts_together(self):
        for now, pct in (("2026-11-20 12:11", 0.6), ("2026-11-23 09:46", 0.6)):
            r = run_pick(now, capital=300000, target_pct=pct, period="intraday", risk_amount=5000,
                         universe="nifty50", side="both")
            ps = picks_of(r)
            self.assertEqual({p["side"] for p in ps}, {"long", "short"}, now)
            self.assertEqual(set(r["scanned"]["by_side"]), {"long", "short"})
            self.assertEqual([p["rank"] for p in ps], list(range(1, len(ps) + 1)))
            elig = [p for p in ps if p["eligible"]]
            inel = [p for p in ps if not p["eligible"]]
            self.assertEqual(ps, elig + inel)                       # the same rule for both sides
            keys = [(p["scores"]["rank_score"], p["scores"]["ev_r_net"]) for p in elig]
            self.assertEqual(keys, sorted(keys, reverse=True))
            evs = [p["scores"]["ev_r_net"] for p in inel]
            self.assertEqual(evs, sorted(evs, reverse=True))
            for p in ps:
                ok = (p["scores"]["ev_r_net"] > 0 and p["reward_risk"] >= 1.0 - 0.005
                      and p["probability"]["target_first_overall"] >= picker.MIN_P_HIT - 0.00005)
                self.assertEqual(p["eligible"], ok, p["symbol"])
                if p["side"] == "short":
                    self.assertTrue(p["stop"]["price"] > p["entry"]["price"] > p["target"]["price"])
                    self.assertAlmostEqual(p["reward_risk"], round((p["entry"]["price"] - p["target"]["price"]) /
                                                                   (p["stop"]["price"] - p["entry"]["price"]), 2))
                else:
                    self.assertTrue(p["stop"]["price"] < p["entry"]["price"] < p["target"]["price"])
            json.dumps(r, allow_nan=False)
        r = run_pick("2026-11-20 12:11", capital=300000, target_pct=0.6, period="intraday", risk_amount=5000,
                     universe="nifty50", side="both")
        self.assertEqual((r["best"]["symbol"], r["best"]["side"]), ("BAJAJ-AUTO.NS", "short"))
        only_long = run_pick("2026-11-20 12:11", capital=300000, target_pct=0.6, period="intraday",
                             risk_amount=5000, universe="nifty50")
        self.assertTrue(all(p["side"] == "long" for p in picks_of(only_long)))

    def test_live_check_reads_a_short_pick_in_the_falling_direction(self):
        r = run_pick("2026-11-20 12:11", capital=300000, target_pct=0.6, period="intraday", risk_amount=5000,
                     universe="nifty50", side="both", live_check=True)
        lc = r["best"]["live_check"]
        self.assertEqual((r["best"]["side"], lc["side"], lc["verdict"]), ("short", "short", "confirmed"))
        self.assertIn("below the session VWAP", lc["reason"])
        self.assertEqual(lc["zone_status"]["label"], "In the sell zone")
        self.assertEqual(lc["levels"]["sell_limit"], r["best"]["orders"]["sell_limit"])
        self.assertEqual(r["live_check"]["invalidated"], 0)

    def test_trade_for_trade_series_cannot_be_shorted(self):
        st = setups.Setup(id="orb_breakdown", label="x", style="intraday", entry_type="market", entry=100.0,
                          stop=101.0, stop_basis="", ta_target=None, ta_basis=None, score=50, signals=[], reasons=[],
                          valid_until="2026-11-23T10:00:00+05:30", bar_index=0, meta={}, side="short")
        ctx = {"mode": "intraday", "pct": 0.8, "capital": 100000, "risk_amount": 1000, "risk_pct": None,
               "product": "MIS"}

        class D:
            symbol = "21STCENMGM.NS"
        plan, why = picker._plan_setup(st, ctx, D())
        self.assertIsNone(plan)
        self.assertIn("BE series", why)
        D.symbol = "RELIANCE.NS"
        plan, why = picker._plan_setup(st, ctx, D())
        self.assertEqual((plan["side"], plan["target"]), ("short", 99.2))
        self.assertEqual(symbols.series("RELIANCE.NS"), "EQ")


# ------------------------------------------------------------------ the live check

def _plan(**kw):
    p = {"symbol": "TEST.NS", "mode": "intraday", "side": "short", "entry_type": "market", "entry": 98.9,
         "stop": 99.76, "target": 98.4, "session_date": SESSION.isoformat(), "since": "2026-11-23T09:35:00+05:30",
         "valid_until": "2026-11-23T14:30:00+05:30"}
    p.update(kw)
    return p


class ShortLiveCheck(unittest.TestCase):
    def check(self, extra, plan=None, now="2026-11-23 09:46"):
        bars = make_5m(SESSION, ORB_DOWN + [("09:30", 99.5, 99.6, 98.8, 98.9, 1500)] + extra)
        return livecheck.check("TEST.NS", plan or _plan(), now=now, bars=bars, daily=DAILY, quote=False)

    def test_plan_rules(self):
        p = livecheck.normalize_plan(_plan())
        self.assertEqual((p["side"], p["sell_limit"], p["buy_limit"]), ("short", 98.8, None))
        with self.assertRaises(livecheck.PlanError):
            livecheck.normalize_plan(_plan(stop=98.0))                     # a short's stop is above
        with self.assertRaises(livecheck.PlanError):
            livecheck.normalize_plan(_plan(mode="swing"))                  # no swing shorts

    def test_invalidations_are_mirrored(self):
        r = self.check([("09:35", 98.9, 99.8, 98.85, 99.0, 900), ("09:40", 99.0, 99.1, 98.9, 99.0, 900)])
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("The stop ₹99.76 above the entry has already traded", r["reason"])
        r = self.check([("09:35", 98.9, 98.95, 98.3, 98.5, 900), ("09:40", 98.5, 98.6, 98.45, 98.5, 900)])
        self.assertIn("The target ₹98.40 below the entry has already traded", " ".join(r["reasons"]))
        r = self.check([("09:35", 98.9, 98.95, 98.6, 98.7, 900), ("09:40", 98.7, 98.75, 98.6, 98.7, 900)])
        self.assertIn("below the plan's sell limit ₹98.80", " ".join(r["reasons"]))
        self.assertEqual(r["zone_status"]["status"], "missed")
        self.assertEqual(r["zone_status"]["label"], "Missed (fell past the limit)")
        r = self.check([("09:35", 98.9, 98.95, 98.7, 98.85, 900), ("09:40", 98.85, 98.9, 98.82, 98.85, 900)],
                       plan=_plan(entry_type="stop", entry=98.75))
        self.assertIn("The sell-stop ₹98.75 has already traded", r["reason"])

    def test_confirmed_and_zone_for_a_short(self):
        r = self.check([("09:35", 98.9, 98.95, 98.82, 98.85, 900), ("09:40", 98.85, 98.9, 98.81, 98.82, 900)])
        self.assertNotEqual(r["verdict"], "invalidated")
        self.assertEqual(r["side"], "short")
        self.assertEqual(r["score_for_plan"], -r["score"])
        self.assertEqual(r["zone_status"]["status"], "in_zone")
        self.assertEqual(r["zone_status"]["label"], "In the sell zone")
        self.assertIn(r["verdict"], ("confirmed", "neutral", "caution"))
        if r["verdict"] == "confirmed":
            self.assertIn("below the session VWAP", r["reason"])
        s = livecheck.summary(r)
        self.assertEqual((s["side"], s["zone_status"]["status"]), ("short", "in_zone"))
        self.assertIn("(SHORT)", livecheck.format_text(r))

    def _trend_session(self, step):
        bars, px = [], 100.0
        t = datetime.datetime.combine(SESSION, datetime.time(9, 15))
        for _k in range(30):
            nxt = px + step
            bars.append((t.strftime("%H:%M"), px, max(px, nxt) + 0.03, min(px, nxt) - 0.03, nxt, 1000))
            px = nxt
            t += datetime.timedelta(minutes=5)
        return make_5m(SESSION, bars), px

    def test_confirmed_and_caution_are_mirrored(self):
        bars, last = self._trend_session(-0.03)            # a falling session: it leans with a short
        plan = _plan(entry=last, stop=last + 1.5, target=last - 1.0, since="2026-11-23T11:45:00+05:30")
        r = livecheck.check("TEST.NS", plan, now="2026-11-23 11:46", bars=bars, daily=DAILY, quote=False)
        self.assertEqual(r["verdict"], "confirmed", r["reason"])
        self.assertIn("below the session VWAP", r["reason"])
        self.assertGreater(r["score_for_plan"], 0)
        long_plan = dict(plan, side="long", stop=last - 1.0, target=last + 1.5)
        r = livecheck.check("TEST.NS", long_plan, now="2026-11-23 11:46", bars=bars, daily=DAILY, quote=False)
        self.assertEqual(r["verdict"], "caution")                  # the same session is a caution for a long
        bars, last = self._trend_session(+0.03)            # a rising session: caution for a short
        plan = _plan(entry=last, stop=last + 1.5, target=last - 1.0, since="2026-11-23T11:45:00+05:30")
        r = livecheck.check("TEST.NS", plan, now="2026-11-23 11:46", bars=bars, daily=DAILY, quote=False)
        self.assertEqual(r["verdict"], "caution", r["reason"])
        self.assertIn("bullish signs a short should not have", r["reason"])

    def test_provisional_short_moves_the_trigger_down(self):
        plan = _plan(entry_type="stop", entry=99.2, stop=99.9, target=98.0, provisional=True,
                     since="2026-11-23T09:30:00+05:30")
        bars = make_5m(SESSION, ORB_DOWN)
        r = livecheck.check("TEST.NS", plan, now="2026-11-23 09:31", bars=bars, daily=DAILY, quote=False)
        self.assertEqual(r["levels"]["trigger"], 99.09)                     # one tick below the ORB low 99.10
        self.assertIn("one tick below the 09:15-09:30 low", r["levels"]["trigger_note"])


# ------------------------------------------------------------------ the skills: budget -> risk -> broker

def short_plan(**kw):
    p = {"created_by": "trader-pick", "symbol": "KOTAKBANK.NS", "side": "sell", "direction": "short",
         "date": "2026-11-23", "entry": 507.95, "stop": 511.0, "target": 502.9, "entry_type": "market",
         "product": "MIS", "mode": "intraday", "flat_by": "15:05", "valid_until": "2026-11-23T11:30:00+05:30",
         "risk_budget": 2000, "capital": 200000, "setup": "vwap_rejection"}
    p.update(kw)
    return p


class ShortSkills(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.size = _load("size_short_t", "trader-budget/size.py")
        cls.risk = _load("check_short_t", "trader-risk/check.py")
        cls.ticket = _load("ticket_short_t", "trader-broker/ticket.py")
        cls.now = market.parse_now("2026-11-23 11:22")
        cls.cfg = {"budget": 200000, "max_loss_per_trade": 2000, "min_reward_risk": 1.0}

    def order(self, **kw):
        s = self.size.size_trade(short_plan(**kw), self.cfg, today="2026-11-23", now=self.now)
        self.assertIsNone(s["refusal"], s["refusal"])
        return s, self.size.bracket_order(s, 1, "2026-11-23")

    def test_budget_writes_sell_first_then_the_sl_buy(self):
        s, o = self.order()
        self.assertEqual((s["side"], s["direction"], s["product"]), ("sell", "short", "MIS"))
        self.assertEqual(s["entry"], market.round_to_tick(507.95 * 0.999, "down"))      # the sell limit
        self.assertEqual(s["stop_limit"], market.round_to_tick(511.0 * 1.0025, "up"))    # the stop's buy limit
        self.assertLessEqual(s["max_loss_net"], 2000)
        legs = [(l["role"], l["args"].get("transaction_type"), l["args"].get("order_type")) for l in o["legs"]]
        self.assertEqual(legs, [("entry", "SELL", "LIMIT"), ("stop", "BUY", "SL"), ("target", None, "LIMIT"),
                                ("flatten", None, "LIMIT")])
        self.assertEqual(o["legs"][1]["when"], "after_entry_fill")
        self.assertEqual(o["legs"][2]["when"], "ltp <= 502.90")
        self.assertEqual((o["transaction_type"], o["side"], o["plan"]["direction"]), ("SELL", "sell", "short"))
        self.assertIn("SHORT SALE", self.size.plan_report(s, o))
        _s, so = self.order(entry_type="stop")
        self.assertEqual((so["order_type"], so["trigger_price"]), ("SL", 507.95))

    def test_budget_refuses_swing_and_cnc_shorts(self):
        for bad in ({"product": "CNC"}, {"mode": "swing"}):
            with self.assertRaises(self.size.SizeError) as e:
                self.size.size_trade(short_plan(**bad), self.cfg, today="2026-11-23", now=self.now)
            self.assertIn("intraday (MIS) only", str(e.exception))
        with self.assertRaises(self.size.SizeError):
            self.size.size_trade(short_plan(), self.cfg, price=511.5, today="2026-11-23", now=self.now)  # stopped

    def test_risk_allows_an_intraday_mis_short_with_its_sl_buy(self):
        _s, o = self.order()
        r = self.risk.check([o], self.cfg, now=self.now)["results"][0]
        self.assertEqual((r["verdict"], r["kind"], r["short"]), ("PASS", "entry", True), r["reasons"])
        self.assertLessEqual(r["max_loss_net"], 2000)

    def test_risk_blocks(self):
        _s, o = self.order()
        cnc = copy.deepcopy(o)
        cnc["product"] = "CNC"
        for leg in cnc["legs"]:
            if "product" in leg["args"]:
                leg["args"]["product"] = "CNC"
        r = self.risk.check([cnc], self.cfg, now=self.now)["results"][0]
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertTrue(any("delivery (CNC) short sale is never allowed" in x for x in r["reasons"]))
        no_stop = copy.deepcopy(o)
        no_stop["legs"] = [l for l in no_stop["legs"] if l["role"] != "stop"]
        r = self.risk.check([no_stop], self.cfg, now=self.now)["results"][0]
        self.assertTrue(any("needs its stop: an SL BUY" in x for x in r["reasons"]))
        late = self.risk.check([o], self.cfg, now=market.parse_now("2026-11-23 14:31"))["results"][0]
        self.assertTrue(any(x.startswith("window:") for x in late["reasons"]), late["reasons"])
        tight = dict(self.cfg, max_loss_per_trade=500)
        r = self.risk.check([o], tight, now=self.now)["results"][0]
        self.assertTrue(any(x.startswith("loss:") for x in r["reasons"]))
        r = self.risk.check([o], self.cfg, now=self.now, prices={"KOTAKBANK.NS": 511.2},
                            price_times={"KOTAKBANK.NS": self.now})["results"][0]
        self.assertTrue(any(x.startswith("stopped out:") and "at or above the stop" in x for x in r["reasons"]))
        swing = copy.deepcopy(o)
        swing["plan"]["mode"] = "swing"
        r = self.risk.check([swing], self.cfg, now=self.now)["results"][0]
        self.assertTrue(any("shorts are intraday only" in x for x in r["reasons"]))
        sell_now = copy.deepcopy(o)
        sell_now["legs"][1]["when"] = "now"
        r = self.risk.check([sell_now], self.cfg, now=self.now)["results"][0]
        self.assertEqual(r["verdict"], "BLOCK")

    def test_broker_ticket_yes_and_paper(self):
        _s, o = self.order()
        parts = self.ticket.plain_parts(o)
        self.assertTrue(parts[0].startswith("SHORT SALE: SELL"))
        self.assertIn("stop-loss after the fill: SL buy", " / ".join(parts))
        self.assertIn("bought back before then", " / ".join(parts))
        self.assertTrue(self.ticket.parse_yes("yes short it", o, [o["symbol"]], 1)[0])
        self.assertFalse(self.ticket.parse_yes("yes buy", o, [o["symbol"]], 1)[0])
        self.assertEqual(self.ticket.kind_of(o, None), "entry")
        gross, net, _stop = self.ticket.max_loss(o)
        self.assertLessEqual(net, 2000)
        tmp = tempfile.mkdtemp(prefix="short-paper-")
        try:
            pf = os.path.join(tmp, "portfolio.json")
            self.ticket.apply_fill(pf, {"budget": 200000}, "KOTAKBANK.NS", "sell", 10, 507.0, "2026-11-23",
                                   "MIS", short=True)
            held, _p = self.ticket._held(pf, "KOTAKBANK.NS")
            self.assertEqual(held, -10)
            self.ticket.apply_fill(pf, {"budget": 200000}, "KOTAKBANK.NS", "buy", 10, 505.0, "2026-11-23", "MIS")
            with open(pf) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["positions"], [])
            self.assertAlmostEqual(doc["cash"], 200000 + 20.0)
            tr = {"direction": "short", "stop": 511.0, "stop_limit": 512.3, "target": 502.9, "flat_by": "15:05"}
            t0 = market.parse_now("2026-11-23 11:25")
            bar = lambda h, l, o=507.0: (t0, t0 + datetime.timedelta(minutes=5), o, h, l, o)   # noqa: E731
            self.assertEqual(self.ticket._walk(tr, [bar(511.5, 502.0)])[0], "stop")          # both: the stop
            self.assertEqual(self.ticket._walk(tr, [bar(508.0, 502.5)])[:2], ("target", 502.9))
            self.assertEqual(self.ticket._walk(tr, [bar(520.0, 513.0, 514.0)])[1], 520.0)    # gapped through
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_exit_and_timemachine_refuse_a_short_plan(self):
        tmp = tempfile.mkdtemp(prefix="short-plan-")
        try:
            path = os.path.join(tmp, "plan.json")
            with open(path, "w") as fh:
                json.dump(dict(short_plan(), risk_per_share=3.05, reward_risk=1.66), fh)
            ex = _load("exit_short_t", "trader-exit/exit.py")

            class A:
                plan, json, now = path, False, "2026-11-23 11:22"
            with self.assertRaises(ex.PlanError) as e:
                ex.cmd_show(A())
            self.assertIn("plans and shows longs only", str(e.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ShortServerAndCli(unittest.TestCase):
    def test_server_validates_side(self):
        sys.path.insert(0, os.path.join(ROOT, "app"))
        import server
        base = {"capital": 100000, "pct": 1, "period": "intraday", "risk_amount": 1000, "universe": "nifty50"}
        self.assertEqual(server.parse_pick_request(base)["side"], "long")
        self.assertEqual(server.parse_pick_request(dict(base, side="short"))["side"], "short")
        self.assertEqual(server.parse_pick_request(dict(base, period="1w", side="both"))["side"], "both")
        for bad in ({"side": "sideways"}, {"side": 3}, {"side": "short", "period": "1w"}):
            with self.assertRaises(server.InputError) as e:
                server.parse_pick_request(dict(base, **bad))
            self.assertEqual((e.exception.status, e.exception.extra.get("field")), (400, "side"))
        with self.assertRaises(server.InputError) as e:
            server.parse_pick_request(dict(base, side="short", period="2w"))
        self.assertIn("intraday only", str(e.exception))
        np_ = server.parse_news_picks_request(dict(base, side="both"))
        self.assertEqual(np_["side"], "both")
        self.assertEqual(server.mock_pick_file(dict(base, side="short", symbols=None), "open"),
                         "pick_intraday_short.json" if os.path.isfile(os.path.join(server.MOCK_DIR,
                                                                                    "pick_intraday_short.json"))
                         else "pick_intraday.json")

    def test_cli_side_flag(self):
        from nsetrader import cli
        with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": FIX, "NSETRADER_CACHE": _CACHE}):
            with mock.patch.object(cli, "_err") as err:
                rc = cli.main(["pick", "--capital", "200000", "--pct", "1", "--period", "1w", "--risk", "5000",
                               "--symbols", "INFY.NS", "--side", "short", "--now", "2026-11-20 16:00", "--quiet"])
            os.environ.pop("NSETRADER_NOW", None)
        self.assertEqual(rc, 1)
        self.assertIn("Short selling is intraday only", " ".join(str(c) for c in err.call_args_list))


if __name__ == "__main__":
    unittest.main()
