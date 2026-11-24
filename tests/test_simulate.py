"""nsetrader.simulate: first passage (daily block bootstrap and same-slot intraday), gaps, the
conservative same-bar rule, flat-by, p_fill, analogs, realistic target and duration / ETA.

Synthetic series make the outcomes exact (every bar alike, or one spike at a known slot); the real
NIFTY 50 fixtures in tests/fixtures/market/ (captured by the foundation step with nsetrader.data)
check determinism, realism and speed on real prices and are skipped when absent.
"""

import datetime
import hashlib
import os
import random
import subprocess
import sys
import time
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from nsetrader import PROJECT_ROOT, market
from nsetrader import simulate as S
from nsetrader.data import Series, read_fixture

MARKET_FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "market")
IST = market.IST


def _fixture(name):
    p = os.path.join(MARKET_FIX, name)
    if not os.path.exists(p):
        raise unittest.SkipTest("fixture %s not captured yet" % name)
    return read_fixture(p)


# ------------------------------------------------------------------ synthetic series

def daily_from_ratios(ratios, *, last_date=date(2026, 11, 20), symbol="TEST.NS", start_price=100.0):
    """A daily Series whose bar k is ratios[k] = (o, h, l, c) relative to the previous close; the
    first bar is a flat start_price bar. Session dates are real NSE trading days ending last_date."""
    n = len(ratios) + 1
    days = [last_date]
    while len(days) < n:
        days.append(market.prev_trading_day(days[-1]))
    days.reverse()
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    pc = start_price
    for k, d in enumerate(days):
        t.append(int(datetime.datetime.combine(d, market.OPEN, IST).timestamp()))
        if k == 0:
            bar = (pc, pc, pc, pc)
        else:
            ro, rh, rl, rc = ratios[k - 1]
            bar = (pc * ro, pc * rh, pc * rl, pc * rc)
        o.append(bar[0]); h.append(bar[1]); l.append(bar[2]); c.append(bar[3])  # noqa: E702
        pc = bar[3]
    return Series(symbol, "1d", "fixture", t, o, h, l, c, [1000] * n, True, 0, True, [])


def random_daily(n=300, seed=7, symbol="RAND.NS", last_date=date(2026, 11, 20)):
    rng = random.Random(seed)
    ratios = []
    for _ in range(n):
        o = 1 + rng.gauss(0, 0.004)
        c = o * (1 + rng.gauss(0.0004, 0.014))
        hi = max(o, c) * (1 + abs(rng.gauss(0, 0.006)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, 0.006)))
        ratios.append((o, hi, lo, c))
    return daily_from_ratios(ratios, last_date=last_date, symbol=symbol)


def intraday_series(days, bar_fn, symbol="SLOT.NS", start_price=100.0):
    """5-minute bars for every slot 09:15..15:25 of each date in `days`; bar_fn(day_index, slot) ->
    (o, h, l, c) as ratios to the previous bar's close (slot 0: to the previous session's close)."""
    t, o, h, l, c = [], [], [], [], []  # noqa: E741
    pc = start_price
    for di, d in enumerate(days):
        base = datetime.datetime.combine(d, market.OPEN, IST)
        for slot in range(75):
            ro, rh, rl, rc = bar_fn(di, slot)
            t.append(int((base + datetime.timedelta(minutes=5 * slot)).timestamp()))
            o.append(pc * ro); h.append(pc * rh); l.append(pc * rl); c.append(pc * rc)  # noqa: E702
            pc = pc * rc
    return Series(symbol, "5m", "fixture", t, o, h, l, c, [100] * len(t), True, 0, True, [])


FLAT = (1.0, 1.0, 1.0, 1.0)


def spike_at(*slots, high=1.10):
    def fn(_di, slot):
        return (1.0, high, 1.0, 1.0) if slot in slots else FLAT
    return fn


def nov_days(n=30, last=date(2026, 11, 23)):
    out = [last]
    while len(out) < n:
        out.append(market.prev_trading_day(out[-1]))
    return list(reversed(out))


def at(text):
    return market.parse_now(text)


class EnvCase(unittest.TestCase):
    """Pins NSETRADER_NOW to a day after the synthetic data so 'today' never matches a series."""

    NOW = "2026-12-20 10:00"

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("NSETRADER_NOW")}
        env["NSETRADER_NOW"] = self.NOW
        self._env = mock.patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self):
        self._env.stop()


# ------------------------------------------------------------------ first passage, daily

class DailyRules(EnvCase):
    def run_all(self, bar, horizon=5, entry=100.0, stop=95.0, target=105.0, **kw):
        d = daily_from_ratios([bar] * 60)
        return S.first_passage(d, entry, stop, target, horizon, n=400, **kw)

    def test_same_bar_counts_as_the_stop(self):
        r = self.run_all((1.0, 1.06, 0.94, 1.0))          # every bar touches both levels
        self.assertEqual(r["p_stop"], 1.0)
        self.assertEqual(r["p_target"], 0.0)
        self.assertIsNone(r["bars_to_target"])
        self.assertAlmostEqual(r["ev_r"], -1.0)            # exit at the stop price, not below it
        self.assertAlmostEqual(r["close_pct"]["median"], -5.0, places=6)
        self.assertEqual(r["mfe_pct"]["median"], 0.0)       # the high may have come after the low

    def test_target_only(self):
        r = self.run_all((1.0, 1.06, 0.97, 1.0))
        self.assertEqual(r["p_target"], 1.0)
        self.assertEqual(r["bars_to_target"], {"p25": 1, "median": 1, "p75": 1})
        self.assertEqual(r["bars_to_target_hist"], [400, 0, 0, 0, 0])
        self.assertAlmostEqual(r["ev_r"], 1.0)
        self.assertEqual(r["r_at_target"], 1.0)

    def test_neither(self):
        r = self.run_all((1.0, 1.01, 0.99, 1.0))
        self.assertEqual(r["p_neither"], 1.0)
        self.assertAlmostEqual(r["close_pct"]["median"], 0.0, places=6)
        self.assertAlmostEqual(r["mfe_pct"]["median"], 1.0, places=6)

    def test_gap_down_exits_at_the_open(self):
        r = self.run_all((0.90, 0.91, 0.89, 0.90))
        self.assertEqual(r["p_stop"], 1.0)
        self.assertAlmostEqual(r["close_pct"]["median"], -10.0, places=6)   # 90, not the 95 stop
        self.assertAlmostEqual(r["ev_r"], -2.0)

    def test_gap_up_exits_at_the_open_and_counts_as_target(self):
        r = self.run_all((1.10, 1.12, 1.09, 1.10))
        self.assertEqual(r["p_target"], 1.0)
        self.assertAlmostEqual(r["close_pct"]["median"], 10.0, places=6)
        self.assertAlmostEqual(r["ev_r"], 2.0)

    def test_gap_above_target_comes_before_the_low(self):
        r = self.run_all((1.10, 1.12, 0.90, 1.0))          # opens above the target, then falls
        self.assertEqual(r["p_target"], 1.0)
        self.assertAlmostEqual(r["close_pct"]["median"], 10.0, places=6)

    def test_touch_at_exact_levels(self):
        r = self.run_all((1.0, 1.05, 0.99, 1.0))           # high exactly at the target
        self.assertEqual(r["p_target"], 1.0)
        r = self.run_all((1.0, 1.01, 0.95, 1.0))           # low exactly at the stop
        self.assertEqual(r["p_stop"], 1.0)

    def test_rejects_bad_levels(self):
        d = daily_from_ratios([(1.0, 1.01, 0.99, 1.0)] * 60)
        with self.assertRaises(S.SimulationError):
            S.first_passage(d, 100, 101, 105, 5)
        with self.assertRaises(S.SimulationError):
            S.first_passage(d, 100, 95, 99, 5)
        with self.assertRaises(S.SimulationError):
            S.first_passage(d, 100, 95, 105, 0)
        with self.assertRaises(S.SimulationError):
            S.first_passage(daily_from_ratios([(1.0, 1.01, 0.99, 1.0)] * 10), 100, 95, 105, 5)

    def test_contract_keys(self):
        r = S.first_passage(random_daily(), 100.0, 96.0, 104.0, 10, n=500)
        for k in ("p_target", "p_stop", "p_neither", "bars_to_target", "mfe_pct", "close_pct", "ev_r", "n",
                  "seed", "bars_to_target_hist", "p_target_by_bar", "mfe_grid", "start", "end", "method"):
            self.assertIn(k, r)
        for k in ("p25", "median", "p75"):
            self.assertIn(k, r["mfe_pct"])
            self.assertIn(k, r["bars_to_target"])
        self.assertAlmostEqual(r["p_target"] + r["p_stop"] + r["p_neither"], 1.0, places=3)
        self.assertEqual(len(r["bars_to_target_hist"]), 10)
        self.assertEqual(sum(r["bars_to_target_hist"]), round(r["p_target"] * 500))
        self.assertEqual(r["p_target_by_bar"][-1], r["p_target"])
        self.assertEqual(r["mode"], "daily")
        self.assertEqual(r["n"], 500)
        # last bar Fri 20-Nov-2026; Mon 23 is the next session; 24-Nov is a holiday
        self.assertEqual(r["start"], "2026-11-23")
        self.assertEqual(r["end"], market.add_trading_days(date(2026, 11, 23), 9).isoformat())


class Determinism(EnvCase):
    def test_seed_from_symbol_and_date(self):
        d = random_daily()
        r = S.first_passage(d, 100.0, 96.0, 104.0, 10, n=300)
        want = int(hashlib.sha256(b"RAND.NS|2026-11-20|").hexdigest()[:12], 16)
        self.assertEqual(r["seed"], want)
        self.assertEqual(S.seed_for("rand.ns", date(2026, 11, 20)), want)
        self.assertNotEqual(S.seed_for("OTHER.NS", "2026-11-20"), want)
        self.assertNotEqual(S.seed_for("RAND.NS", "2026-11-19"), want)

    def test_same_input_same_answer(self):
        d = random_daily()
        a = S.first_passage(d, 100.0, 96.0, 104.0, 10, n=800)
        with mock.patch("time.time", return_value=12345.0):
            b = S.first_passage(d, 100.0, 96.0, 104.0, 10, n=800)
        self.assertEqual(a, b)
        c = S.first_passage(d, 100.0, 96.0, 104.0, 10, n=800, seed=a["seed"] + 1)
        self.assertNotEqual(a["p_target_by_bar"], c["p_target_by_bar"])

    def test_same_answer_in_another_process(self):
        code = ("import tests.test_simulate as T, nsetrader.simulate as S, json;"
                "d = T.random_daily();"
                "r = S.first_passage(d, 100.0, 96.0, 104.0, 10, n=600);"
                "print(json.dumps([r['p_target'], r['p_stop'], r['ev_r'], r['seed']]))")
        outs = []
        for hs in ("0", "12345"):
            env = dict(os.environ, PYTHONHASHSEED=hs)
            outs.append(subprocess.run([sys.executable, "-c", code], cwd=PROJECT_ROOT, env=env, check=True,
                                       capture_output=True, text=True, timeout=60).stdout.strip())
        self.assertEqual(outs[0], outs[1])
        here = S.first_passage(random_daily(), 100.0, 96.0, 104.0, 10, n=600)
        self.assertEqual(outs[0], "[%s, %s, %s, %s]" % (here["p_target"], here["p_stop"], here["ev_r"], here["seed"]))

    def test_longer_horizon_extends_the_same_paths(self):
        d = random_daily()
        short = S.first_passage(d, 100.0, 96.0, 104.0, 5, n=1000)
        long = S.first_passage(d, 100.0, 96.0, 104.0, 15, n=1000)
        self.assertEqual(long["p_target_by_bar"][4], short["p_target"])
        self.assertEqual(long["bars_to_target_hist"][:5], short["bars_to_target_hist"])
        self.assertGreaterEqual(long["p_target"], short["p_target"])

    def test_real_fixture_is_deterministic(self):
        d = _fixture("RELIANCE.NS_1d.json.gz")
        e = market.round_to_tick(d.c[-1] * 1.002, "up")
        a = S.first_passage(d, e, market.round_to_tick(e * 0.96, "down"), market.round_to_tick(e * 1.05, "down"), 5)
        b = S.first_passage(d, e, market.round_to_tick(e * 0.96, "down"), market.round_to_tick(e * 1.05, "down"), 5)
        self.assertEqual(a, b)
        self.assertEqual(a["seed"], S.seed_for("RELIANCE.NS", d.date(len(d) - 1)))
        self.assertEqual(a["n"], 3000)


# ------------------------------------------------------------------ intraday: same slot, flat-by

class SlotAware(EnvCase):
    def sim(self, fn, start, entry=100.0, stop=99.0, target=105.0, horizon_bars=None, **kw):
        s = intraday_series(nov_days(30, date(2026, 12, 4)), fn)
        return S.first_passage(s, entry, stop, target, horizon_bars, slot_aware=True, n=300, start=start, **kw)

    def test_horizon_stops_at_15_15(self):
        # a session on/after 2026-12-07: flat by 15:15, so 09:30..15:10 = 69 slots
        r = self.sim(spike_at(72, 73, 74), at("2026-12-08 09:30"))
        self.assertEqual(r["horizon_bars"], 69)
        self.assertEqual(r["flat_by"], "15:15")
        self.assertEqual(r["end"], "2026-12-08T15:15:00+05:30")
        self.assertEqual(r["p_neither"], 1.0)              # the 15:15+ spikes are never simulated
        r = self.sim(spike_at(71), at("2026-12-08 09:30"))  # the 15:10 bar is the last one
        self.assertEqual(r["p_target"], 1.0)
        self.assertEqual(r["bars_to_target"]["median"], 69)

    def test_effective_flat_by_before_7_dec_2026(self):
        r = self.sim(spike_at(70), at("2026-11-25 09:30"))  # 15:05 bar: after the 15:05 flat-by
        self.assertEqual(r["flat_by"], "15:05")
        self.assertEqual(r["horizon_bars"], 67)
        self.assertEqual(r["p_neither"], 1.0)
        r = self.sim(spike_at(69), at("2026-11-25 09:30"))
        self.assertEqual(r["p_target"], 1.0)
        # asking for a later flat-by never extends it
        r = self.sim(spike_at(70), at("2026-11-25 09:30"), flat_by="15:15")
        self.assertEqual(r["flat_by"], "15:05")
        # an earlier one is honoured
        r = self.sim(spike_at(60), at("2026-12-08 09:30"), flat_by="14:00")
        self.assertEqual((r["flat_by"], r["horizon_bars"]), ("14:00", 54))
        self.assertEqual(r["p_neither"], 1.0)

    def test_session_flat_by_only_during_the_first_closing_auction_rules(self):
        # k5: 15:05 for 2026-08-03 <= d < 2026-12-07, 15:15 before and after
        self.assertEqual(S.session_flat_by(date(2026, 8, 3)), datetime.time(15, 5))
        self.assertEqual(S.session_flat_by(date(2026, 12, 4)), datetime.time(15, 5))
        self.assertEqual(S.session_flat_by(date(2026, 7, 31)), datetime.time(15, 15))
        self.assertEqual(S.session_flat_by(date(2025, 11, 24)), datetime.time(15, 15))
        self.assertEqual(S.session_flat_by(date(2026, 12, 7)), datetime.time(15, 15))
        with mock.patch.object(market, "flat_by", None):                # the documented fallback, same rule
            self.assertEqual(S.session_flat_by(date(2026, 7, 31)), datetime.time(15, 15))
            self.assertEqual(S.session_flat_by(date(2026, 11, 25)), datetime.time(15, 5))

    def test_same_slot_sampling(self):
        for block in (1, 5):
            r = self.sim(spike_at(9), at("2026-12-08 09:30"), block=block)   # only the 10:00 bar spikes
            self.assertEqual(r["p_target"], 1.0, block)
            self.assertEqual(r["bars_to_target"], {"p25": 7, "median": 7, "p75": 7})

    def test_horizon_cap_and_late_start(self):
        r = self.sim(spike_at(), at("2026-12-08 15:00"))
        self.assertEqual(r["horizon_bars"], 3)              # 15:00, 15:05, 15:10
        r = self.sim(spike_at(), at("2026-12-08 09:30"), horizon_bars=10)
        self.assertEqual(r["horizon_bars"], 10)
        with self.assertRaises(S.SimulationError):
            self.sim(spike_at(), at("2026-12-08 15:15"))

    def test_off_grid_start_rounds_up(self):
        r = self.sim(spike_at(), at("2026-12-08 10:17"))
        self.assertEqual(r["start"], "2026-12-08T10:20:00+05:30")

    def test_default_start_is_next_session_0930(self):
        r = self.sim(spike_at(), None)                      # data ends Fri 4-Dec, "now" is later
        self.assertEqual(r["start"], "2026-12-07T09:30:00+05:30")
        self.assertEqual(r["session_date"], "2026-12-07")

    def test_live_session_starts_after_the_last_bar(self):
        days = nov_days(30, date(2026, 12, 8))
        s = intraday_series(days, spike_at())
        cut = [i for i, x in enumerate(s.t) if market.to_ist(x) <= at("2026-12-08 11:00")][-1]
        live = s.upto(cut)                                  # bars through the 11:00 bar
        with mock.patch.dict(os.environ, {"NSETRADER_NOW": "2026-12-08 11:05"}):
            r = S.first_passage(live, 100.0, 99.0, 101.0, None, slot_aware=True, n=100)
        self.assertEqual(r["start"], "2026-12-08T11:05:00+05:30")
        self.assertEqual(r["pool"]["to"], "2026-12-07")      # today's bars are not in the pool

    def test_needs_twenty_sessions(self):
        s = intraday_series(nov_days(10, date(2026, 12, 4)), spike_at())
        with self.assertRaises(S.SimulationError):
            S.first_passage(s, 100.0, 99.0, 101.0, None, slot_aware=True, start=at("2026-12-07 09:30"))

    def test_real_fixture(self):
        s = _fixture("RELIANCE.NS_5m.json.gz")
        e = market.round_to_tick(s.c[-1] * 1.001, "up")
        r = S.first_passage(s, e, market.round_to_tick(e * 0.99, "down"), market.round_to_tick(e * 1.01, "down"),
                            None, slot_aware=True, start=at("2026-11-25 09:30"))
        self.assertEqual(r["mode"], "intraday")
        self.assertEqual(r["horizon_bars"], 67)
        self.assertEqual(r["pool"]["sessions"], 60)
        self.assertAlmostEqual(r["p_target"] + r["p_stop"] + r["p_neither"], 1.0, places=3)
        self.assertEqual(r, S.first_passage(s, e, market.round_to_tick(e * 0.99, "down"),
                                            market.round_to_tick(e * 1.01, "down"), None, slot_aware=True,
                                            start=at("2026-11-25 09:30")))


# ------------------------------------------------------------------ p_fill

class Fill(EnvCase):
    def test_daily_two_sessions(self):
        d = daily_from_ratios([(1.0, 1.015, 0.995, 1.01)] * 60)
        last = d.c[-1]
        self.assertEqual(S.p_fill(d, last * 0.99), 1.0)            # already through
        self.assertEqual(S.p_fill(d, last * 1.025), 1.0)           # day 2 high = 1.02515 x
        self.assertEqual(S.p_fill(d, last * 1.03), 0.0)
        self.assertEqual(S.p_fill(d, last * 1.03, horizon_bars=3), 1.0)

    def test_intraday_before_14_30_and_not_in_the_opening_range(self):
        s = intraday_series(nov_days(30, date(2026, 12, 4)), spike_at(1))   # 09:20 spike
        self.assertEqual(S.p_fill(s, s.c[-1] * 1.05, slot_aware=True), 0.0)
        s = intraday_series(nov_days(30, date(2026, 12, 4)), spike_at(62))  # 14:25 bar: fills
        self.assertEqual(S.p_fill(s, s.c[-1] * 1.05, slot_aware=True), 1.0)
        s = intraday_series(nov_days(30, date(2026, 12, 4)), spike_at(63))  # 14:30 bar: too late
        self.assertEqual(S.p_fill(s, s.c[-1] * 1.05, slot_aware=True), 0.0)

    def test_real_fixture_between_0_and_1(self):
        d = _fixture("TCS.NS_1d.json.gz")
        p = S.p_fill(d, market.round_to_tick(d.c[-1] * 1.01, "up"))
        self.assertTrue(0.0 < p < 1.0, p)
        self.assertEqual(p, S.p_fill(d, market.round_to_tick(d.c[-1] * 1.01, "up")))
        self.assertLessEqual(S.p_fill(d, d.c[-1] * 1.03), p)


# ------------------------------------------------------------------ analogs

def stub(i, entry, stop, entry_type="stop", sid="stub_setup"):
    return SimpleNamespace(id=sid, entry=entry, stop=stop, entry_type=entry_type, bar_index=i)


class Analogs(EnvCase):
    def daily(self):
        bars = [(100.0, 100.2, 99.8, 100.0)] * 200
        bars = [list(b) for b in bars]
        bars[61] = [100.0, 101.5, 99.9, 101.2]      # A: buy-stop 101 fills intrabar
        bars[62] = [101.2, 104.5, 101.0, 104.0]     # A: target 104.03 on the 2nd session
        bars[81] = [102.0, 102.5, 101.5, 102.0]     # B: gaps above the 101 trigger -> fill at 102
        bars[82] = [101.0, 101.2, 97.5, 98.0]       # B: stop at 98
        bars[141] = [95.0, 95.5, 94.0, 95.0]        # G: market entry, gap below the 97 stop
        bars[161] = [100.0, 101.5, 97.9, 100.0]     # H: fills and touches the stop in one bar
        days = [date(2026, 11, 20)]
        while len(days) < 200:
            days.append(market.prev_trading_day(days[-1]))
        days.reverse()
        t = [int(datetime.datetime.combine(d, market.OPEN, IST).timestamp()) for d in days]
        return Series("ANLG.NS", "1d", "fixture", t, [b[0] for b in bars], [b[1] for b in bars],
                      [b[2] for b in bars], [b[3] for b in bars], [1000] * 200, True, 0, True, [])

    SIGNALS = {
        60: stub(60, 101.0, 98.0),                 # A target
        61: stub(61, 101.0, 98.0),                 # E: inside A's trade -> skipped
        80: stub(80, 101.0, 98.0),                 # B stop after a gap fill
        100: stub(100, 101.0, 98.0),               # C never trades -> not filled
        120: stub(120, 100.0, 97.0, "market"),     # D neither, exits at the period's last close
        140: stub(140, 100.0, 97.0, "market"),     # G gap through the stop
        160: stub(160, 101.0, 98.0),               # H same-bar fill and stop
        196: stub(196, 101.0, 98.0),               # F period runs past the data -> open
    }

    def detector(self, series, i):
        self.max_seen = max(getattr(self, "max_seen", -1), i)
        s = self.SIGNALS.get(i)
        return [s, stub(i, 1.0, 0.5, sid="other")] if s else [stub(i, 1.0, 0.5, sid="other")]

    def test_walk_forward(self):
        d = self.daily()
        a = S.analogs(d, "stub_setup", 3.0, 5, detector=self.detector)
        self.assertLess(self.max_seen, len(d) - 1)            # never asks for the last bar's future
        self.assertEqual((a["n"], a["target_first"], a["stop_first"], a["neither"]), (5, 1, 3, 1))
        self.assertEqual((a["signals"], a["filled"], a["not_filled"], a["open"]), (7, 5, 1, 1))
        self.assertEqual(a["hit_rate"], 0.2)
        self.assertEqual(a["bars_to_target_median"], 2)
        self.assertEqual(a["dates"], [d.date(i).isoformat() for i in (60, 80, 120, 140, 160)])
        ev = {e["i"]: e for e in a["events"]}
        tgt = market.round_to_tick(101.0 * 1.03, "down")    # 104.03 with the 0.01 tick below Rs 250
        self.assertEqual((ev[60]["fill"], ev[60]["target"], ev[60]["exit"]), (101.0, tgt, tgt))
        self.assertEqual((ev[80]["fill"], ev[80]["exit"], ev[80]["r"]), (102.0, 98.0, -1.0))
        self.assertEqual((ev[120]["outcome"], ev[120]["exit"], ev[120]["bars"]), ("neither", 100.0, 5))
        self.assertEqual((ev[140]["outcome"], ev[140]["exit"], ev[140]["r"]), ("stop", 95.0, -1.667))
        self.assertEqual((ev[160]["outcome"], ev[160]["bars"]), ("stop", 1))

    def test_history_callable_gives_the_same_answer(self):
        d = self.daily()
        hist = lambda series, sid: [(i, s) for i, s in sorted(self.SIGNALS.items()) if s.id == sid]  # noqa: E731
        self.assertEqual(S.analogs(d, "stub_setup", 3.0, 5, history=hist),
                         S.analogs(d, "stub_setup", 3.0, 5, detector=self.detector))
        self.assertEqual(S.analogs(d, "nothing", 3.0, 5, history=hist)["hit_rate"], None)

    def test_max_events_keeps_the_latest(self):
        d = self.daily()
        a = S.analogs(d, "stub_setup", 3.0, 5, detector=self.detector, max_events=2)
        self.assertEqual(a["signals"], 2)
        self.assertEqual(a["open"], 1)
        self.assertEqual(a["dates"], [d.date(160).isoformat()])

    def test_needs_a_detector(self):
        with self.assertRaises(ValueError):
            S.analogs(self.daily(), "x", 3.0, 5)

    def test_intraday(self):
        days = nov_days(25, date(2026, 11, 20))

        def fn(di, slot):
            if di == 1 and slot == 15:
                return (1.0, 1.012, 1.0, 1.0)       # 10:30 bar reaches +1%
            if di == 3 and slot == 62:
                return (1.0, 1.003, 1.0, 1.0)       # 14:25 bar trades a buy-stop
            if di == 4 and slot == 63:
                return (1.0, 1.003, 1.0, 1.0)       # 14:30 bar: too late to fill
            return FLAT
        s = intraday_series(days, fn)
        sig = {}
        for di in (1, 2):                           # market entries at the 09:45 bar
            i = di * 75 + 6
            sig[i] = stub(i, round(s.c[i], 4), round(s.c[i] * 0.995, 4), "market", "orb")
        for di in (3, 4):                           # buy-stop just above at 14:20
            i = di * 75 + 61
            sig[i] = stub(i, round(s.c[i] * 1.002, 4), round(s.c[i] * 0.995, 4), "stop", "orb")
        hist = lambda series, sid: sorted(sig.items())  # noqa: E731
        a = S.analogs(s, "orb", 1.0, None, history=hist)
        ev = {e["i"]: e for e in a["events"]}
        first = ev[75 + 6]
        self.assertEqual((first["outcome"], first["bars"]), ("target", 9))     # 09:50 .. 10:30
        second = ev[150 + 6]
        self.assertEqual(second["outcome"], "neither")
        self.assertEqual(second["bars"], 63)        # 09:50 .. 15:00, flat by 15:05 before 7-Dec-2026
        self.assertIn(225 + 61, ev)                 # filled at 14:25
        self.assertNotIn(300 + 61, ev)              # 14:30 is too late
        self.assertEqual((a["filled"], a["not_filled"]), (3, 1))
        self.assertEqual(a["unit"], "bars")
        self.assertEqual(a["dates"][0], days[1].isoformat() + " 09:45")

    def test_events_never_overlap(self):
        # k4: a signal while the previous trade of the same setup is still open is skipped; n counts trades once
        d = daily_from_ratios([(1.0, 1.004, 0.997, 1.002)] * 120)
        sig = {i: stub(i, round(d.c[i], 4), round(d.c[i] * 0.97, 4), "market") for i in range(40, 110)}
        a = S.analogs(d, "stub_setup", 3.0, 10, history=lambda series, sid: sorted(sig.items()))
        self.assertGreater(a["n"], 1)
        self.assertEqual(a["n"], len(a["events"]))
        for prev, e in zip(a["events"], a["events"][1:]):
            self.assertGreater(e["i"], prev["exit_i"])
        for e in a["events"]:
            self.assertGreaterEqual(e["exit_i"], e["i"])
        try:
            from nsetrader import setups
        except ImportError:
            raise unittest.SkipTest("setups.py is not built yet")
        for name in ("RELIANCE.NS_1d.json.gz", "TCS.NS_1d.json.gz", "TITAN.NS_1d.json.gz"):
            real = _fixture(name)
            for sid in setups.SWING_DETECTORS:
                b = S.analogs(real, sid, 3.0, 10, history=setups.history)
                for prev, e in zip(b["events"], b["events"][1:]):
                    self.assertGreater(e["i"], prev["exit_i"], (name, sid))

    def test_real_setups_history(self):
        try:
            from nsetrader import setups
        except ImportError:
            raise unittest.SkipTest("setups.py is not built yet")
        d = _fixture("RELIANCE.NS_1d.json.gz")
        found = setups.history(d, None)
        if not found:
            self.skipTest("no swing setups in the fixture")
        sid = found[-1][1].id
        a = S.analogs(d, sid, 3.0, 5, history=setups.history)
        b = S.analogs(d, sid, 3.0, 5, detector=lambda ser, i: setups.detect_swing_at(ser, i))
        self.assertEqual(a["n"], b["n"])
        self.assertEqual(a["dates"], b["dates"])
        self.assertEqual(a["target_first"] + a["stop_first"] + a["neither"], a["n"])
        self.assertEqual(a["n"] + a["not_filled"] + a["open"], a["signals"])


# ------------------------------------------------------------------ realism and duration

class Realism(EnvCase):
    def test_realistic_target_has_about_even_odds(self):
        d = random_daily(400, seed=11)
        sim = S.first_passage(d, 100.0, 96.0, 110.0, 10)
        pct = S.realistic_target_pct(sim)
        self.assertGreater(pct, 0.0)
        self.assertEqual(pct, round(pct, 1))
        check = S.first_passage(d, 100.0, 96.0, 100.0 * (1 + pct / 100.0), 10)
        self.assertTrue(0.45 <= check["p_target"] <= 0.56, (pct, check["p_target"]))
        self.assertGreaterEqual(S.realistic_target_pct(sim, odds=0.25), pct)
        self.assertLessEqual(S.realistic_target_pct(sim, odds=0.75), pct)

    def test_realistic_target_flat(self):
        sim = S.first_passage(daily_from_ratios([(1.0, 1.02, 0.99, 1.0)] * 60), 100.0, 95.0, 110.0, 5, n=100)
        self.assertEqual(S.realistic_target_pct(sim), 2.0)


class Duration(EnvCase):
    def fake(self, start, med, p25=None, p75=None, p=0.5, horizon=5):
        return {"mode": "daily", "horizon_bars": horizon, "p_target": p, "start": start, "n": 3000,
                "bars_to_target": {"p25": p25 or med, "median": med, "p75": p75 or med}}

    def test_eta_skips_the_24_nov_holiday_and_the_weekend(self):
        dur = S.duration_summary(self.fake("2026-11-20", 3, 2, 4))     # Fri 20, Mon 23, (Tue 24 shut), Wed 25
        self.assertEqual(dur["eta"], "2026-11-25")
        self.assertEqual(dur["eta_label"], "by Wed 25 Nov")
        self.assertEqual(dur["label"], "about 3 sessions (2 to 4)")
        self.assertEqual((dur["median"], dur["p25"], dur["p75"], dur["unit"]), (3, 2, 4, "sessions"))
        self.assertTrue(dur["likely_within_period"])
        dur = S.duration_summary(self.fake("2026-11-24", 1))            # starts on the holiday
        self.assertEqual((dur["eta"], dur["eta_label"], dur["label"]), ("2026-11-25", "by Wed 25 Nov", "about 1 session"))
        dur = S.duration_summary(self.fake("2026-11-25", 3, 2, 5))      # the DESIGN §6.1 example
        self.assertEqual((dur["eta"], dur["eta_label"]), ("2026-11-27", "by Fri 27 Nov"))

    def test_from_a_simulation(self):
        d = daily_from_ratios([(1.0, 1.03, 0.99, 1.02)] * 60)          # last bar Fri 20-Nov-2026
        sim = S.first_passage(d, 100.0, 95.0, 104.0, 5, n=200)
        self.assertEqual(sim["bars_to_target"]["median"], 2)
        dur = S.duration_summary(sim)
        self.assertEqual(sim["start"], "2026-11-23")
        self.assertEqual((dur["eta"], dur["eta_label"]), ("2026-11-25", "by Wed 25 Nov"))

    def test_blends_with_history(self):
        analog = {"n": 30, "bars_to_target_median": 5}
        dur = S.duration_summary(self.fake("2026-11-25", 3, 2, 4), analog=analog)    # weight 0.5 -> 4
        self.assertEqual(dur["median"], 4)
        self.assertIn("30 past setups", dur["basis"])
        dur = S.duration_summary(self.fake("2026-11-25", 3, 2, 4), analog={"n": 6, "bars_to_target_median": 13})
        self.assertEqual(dur["median"], 5)                                           # 0.8 x 3 + 0.2 x 13
        self.assertEqual(dur["p75"], 5)

    def test_unlikely_uses_a_3x_longer_simulation(self):
        d = daily_from_ratios([(1.0, 1.005, 0.999, 1.004)] * 60)       # +0.4% a day: target on day 10
        sim = S.first_passage(d, 100.0, 95.0, 104.0, 5, n=200)
        self.assertEqual(sim["p_target"], 0.0)
        dur = S.duration_summary(sim, series=d)
        self.assertFalse(dur["likely_within_period"])
        self.assertEqual(dur["median"], 10)
        self.assertIn("unlikely within 5 sessions", dur["label"])
        self.assertIn("3x longer simulation (15 sessions)", dur["basis"])
        self.assertEqual(dur["eta"], market.add_trading_days(date(2026, 11, 23), 9).isoformat())
        none = S.duration_summary(sim)                                   # no series, no long_sim, no hits
        self.assertIsNone(none["median"])
        self.assertIsNone(none["eta"])
        self.assertIn("not reached", none["label"])

    def test_intraday_eta_clock(self):
        s = intraday_series(nov_days(30, date(2026, 12, 4)), spike_at(28))            # the 11:35 bar
        sim = S.first_passage(s, 100.0, 99.0, 105.0, None, slot_aware=True, n=200, start=at("2026-12-08 09:30"))
        dur = S.duration_summary(sim)
        self.assertEqual((dur["median"], dur["unit"]), (130, "minutes"))
        self.assertEqual((dur["eta"], dur["eta_label"]), ("11:40", "by about 11:40 IST"))
        self.assertEqual(dur["label"], "about 2h 10m")

    def test_intraday_unlikely_is_capped_at_flat_by(self):
        s = intraday_series(nov_days(30, date(2026, 12, 4)), spike_at(9))             # 10:00 only
        sim = S.first_passage(s, 100.0, 99.0, 105.0, None, slot_aware=True, n=200, start=at("2026-12-08 13:00"))
        self.assertEqual(sim["p_target"], 0.0)
        dur = S.duration_summary(sim, series=s)
        # carried over: 13:00..15:25 (30 bars) then the next session's 09:15..10:00 (10 bars)
        self.assertEqual(dur["median"], 200)
        self.assertEqual(dur["eta"], "15:15")
        self.assertEqual(dur["eta_label"], "not before the 15:15 flat-by")
        self.assertFalse(dur["likely_within_period"])
        self.assertIn("longer than the time left", dur["label"])

    def test_thin_long_simulation_gives_no_eta(self):
        # F6: 15% in 2 sessions on TITAN: the 6-session re-run hits on a handful of paths, all near its end, so
        # their median would only echo that horizon; no typical time and no ETA then
        d = _fixture("TITAN.NS_1d.json.gz")
        sim = S.first_passage(d, 4686.8, 4493.0, 5389.5, 2, start="2026-11-25")
        long_sim = S.first_passage(d, 4686.8, 4493.0, 5389.5, 6, start="2026-11-25")
        self.assertLess(long_sim["p_target"], S.LONG_MIN_P)
        dur = S.duration_summary(sim, series=d)
        self.assertEqual((dur["median"], dur["eta"], dur["eta_label"]), (None, None, None))
        self.assertFalse(dur["likely_within_period"])
        self.assertIn("unlikely within 2 sessions", dur["label"])
        self.assertIn("not reached in most paths even in 6 sessions", dur["label"])
        self.assertEqual(S.duration_summary(sim, long_sim=long_sim)["eta"], None)
        # enough hits in the longer run: the typical time and its ETA stay
        near = S.first_passage(d, 4686.8, 4493.0, 4900.0, 2, start="2026-11-25")
        long_near = S.first_passage(d, 4686.8, 4493.0, 4900.0, 6, start="2026-11-25")
        self.assertLess(near["p_target"], S.UNLIKELY_P)
        self.assertGreaterEqual(long_near["p_target"], S.LONG_MIN_P)
        dur = S.duration_summary(near, series=d)
        self.assertIsNotNone(dur["eta"])
        self.assertIn("when it gets there it typically takes", dur["label"])

    def test_format_minutes(self):
        self.assertEqual([S.format_minutes(m) for m in (5, 45, 60, 75, 130)], ["5m", "45m", "1h", "1h 15m", "2h 10m"])


# ------------------------------------------------------------------ speed

class Speed(EnvCase):
    def test_thirty_candidates_take_a_few_seconds(self):
        names = sorted(f for f in os.listdir(MARKET_FIX) if f.endswith("_1d.json.gz") and ".NS_" in f) \
            if os.path.isdir(MARKET_FIX) else []
        if len(names) < 10:
            self.skipTest("market fixtures not captured yet")
        daily = [read_fixture(os.path.join(MARKET_FIX, f)) for f in names[:30]]
        while len(daily) < 30:
            daily.append(daily[len(daily) % len(names)])
        t0 = time.perf_counter()
        for d in daily:
            e = d.c[-1]
            S.first_passage(d, e, e * 0.95, e * 1.08, 126)
        swing = time.perf_counter() - t0
        intra_names = sorted(f for f in os.listdir(MARKET_FIX) if f.endswith("_5m.json.gz") and ".NS_" in f)[:30]
        m5 = [read_fixture(os.path.join(MARKET_FIX, f)) for f in intra_names]
        t0 = time.perf_counter()
        runs = 0
        while runs < 30 and m5:
            s = m5[runs % len(m5)]
            e = s.c[-1]
            S.first_passage(s, e, e * 0.99, e * 1.015, None, slot_aware=True, start=at("2026-12-08 09:30"))
            runs += 1
        intra = time.perf_counter() - t0
        sys.stderr.write("\n[speed] 30 x first_passage(n=3000): 126 daily bars %.2fs, 69 slots %.2fs\n"
                         % (swing, intra))
        self.assertLess(swing, 10.0)
        self.assertLess(intra, 10.0)


if __name__ == "__main__":
    unittest.main()
