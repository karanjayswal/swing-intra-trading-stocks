"""nsetrader.setups: rule checks, entry / stop / target arithmetic, NO LOOK-AHEAD on real data, speed.

Real data (captured from Moneycontrol on 2026-11-24, command stored in each file under "capture"):
  tests/fixtures/engine/setups_nifty50_1d.json.gz   NIFTY 50 stocks + the NIFTY 50 index, daily, ~2 years
  tests/fixtures/engine/setups_intraday_5m.json.gz  8 NIFTY stocks, 60 sessions of 5-minute bars

The look-ahead property checked for every detector:
  detect(series, i) == detect(series truncated to bars 0..i, i)
and for intraday also with the daily series cut before the session (and with the session's own daily
bar present, which must not change anything).
"""

import bisect
import datetime
import gzip
import json
import os
import random
import re
import sys
import time
import unittest

from nsetrader import data, indicators as ind, market, setups

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "engine")
_B = {}


def _bundle(name):
    if name not in _B:
        with open(os.path.join(FIX, name), "rb") as fh:
            doc = json.loads(gzip.decompress(fh.read()))
        _B[name] = {k: data.Series.from_dict(v) for k, v in doc["series"].items()}
    return _B[name]


def daily_all():
    d = dict(_bundle("setups_nifty50_1d.json.gz"))
    idx = d.pop("NIFTY 50")
    return d, idx


def intraday_all():
    return _bundle("setups_intraday_5m.json.gz")


def stamp(d, hh, mm):
    return int(datetime.datetime.combine(d, datetime.time(hh, mm), market.IST).timestamp())


def make_daily(rows, last_date=datetime.date(2026, 11, 20), symbol="TEST.NS"):
    """rows = [(o, h, l, c, v)], the last row on `last_date`, one per trading day."""
    days = [last_date]
    while len(days) < len(rows):
        days.append(market.prev_trading_day(days[-1]))
    days.reverse()
    s = data.Series(symbol, "1d", "fixture", adjusted=True)
    for d, (o, h, l, c, v) in zip(days, rows):
        s.t.append(stamp(d, 9, 15))
        s.o.append(float(o))
        s.h.append(float(h))
        s.l.append(float(l))
        s.c.append(float(c))
        s.v.append(int(v))
    return s


def make_5m(day, bars, symbol="TEST.NS"):
    """bars = [("HH:MM", o, h, l, c, v)] for one session."""
    s = data.Series(symbol, "5m", "fixture", adjusted=True)
    for hm, o, h, l, c, v in bars:
        hh, mm = map(int, hm.split(":"))
        s.t.append(stamp(day, hh, mm))
        s.o.append(float(o))
        s.h.append(float(h))
        s.l.append(float(l))
        s.c.append(float(c))
        s.v.append(int(v))
    return s


def on_tick(x):
    tk = market.tick_size(x)
    q = x / tk
    return abs(q - round(q)) < 1e-6


def index_upto(idx, d):
    dates = [idx.date(k) for k in range(len(idx))]
    return idx.upto(bisect.bisect_right(dates, d) - 1)


def daily_before(dl, d, include=False):
    dates = [dl.date(k) for k in range(len(dl))]
    k = (bisect.bisect_right if include else bisect.bisect_left)(dates, d) - 1
    return dl.upto(k)


BASE = []
for _k in range(60):  # a flat box: closes 99/100, highs 100/101, lows 98/99, ATR = 2
    _c = 99.0 if _k % 2 == 0 else 100.0
    BASE.append((100.0 if _k % 2 == 0 else 99.0, _c + 1, _c - 1, _c, 1000))


# ------------------------------------------------------------------ registry and plumbing

class TestRegistry(unittest.TestCase):
    def test_ids(self):
        self.assertEqual(list(setups.SWING_DETECTORS), ["breakout_20d", "breakout_52w", "pullback_ema20", "bull_flag",
                                                        "squeeze_breakout", "oversold_bounce", "momentum_turn",
                                                        "smc_choch_ob", "smc_sweep_reversal", "smc_fvg_fill"])
        self.assertEqual(list(setups.INTRADAY_DETECTORS), ["orb_breakout", "vwap_reclaim", "pdh_breakout", "gap_and_go",
                                                           "smc_choch_ob_15m", "smc_sweep_reversal_15m", "smc_fvg_fill_15m"])
        self.assertEqual(list(setups.NEXT_SESSION_DETECTORS), ["next_strong_close", "next_nr7_inside", "next_trend"])
        for k in list(setups.SWING_DETECTORS) + list(setups.INTRADAY_DETECTORS) + list(setups.NEXT_SESSION_DETECTORS):
            self.assertIn(k, setups.SETUP_LABELS)

    def test_docstrings_explain_rules(self):
        for table in (setups.SWING_DETECTORS, setups.INTRADAY_DETECTORS, setups.NEXT_SESSION_DETECTORS):
            for k, fn in table.items():
                doc = fn.__doc__ or ""
                self.assertGreater(len(doc), 200, k)                 # every rule is written out
                self.assertTrue("Stop" in doc or "Plan" in doc, k)   # and says where the stop / plan is

    def test_empty_and_short_series(self):
        s = make_daily(BASE[:10])
        self.assertEqual(setups.detect_swing_at(s, -1), [])
        self.assertEqual(setups.detect_next_session(s), [])
        self.assertEqual(setups.history(s), [])
        with self.assertRaises(IndexError):
            setups.detect_swing_at(s, 10)
        with self.assertRaises(KeyError):
            setups.history(s, "no_such_setup")


# ------------------------------------------------------------------ arithmetic

class TestStopsAndTicks(unittest.TestCase):
    def test_tick_above_below(self):
        self.assertEqual(setups._tick_above(100), 100.01)
        self.assertEqual(setups._tick_above(1234.5), 1234.6)        # 0.10 band
        self.assertEqual(setups._tick_above(1234.52), 1234.6)       # off-grid (adjusted) level
        self.assertEqual(setups._tick_above(1000), 1000.1)          # 1000.05 is not on the >1,000 grid
        self.assertEqual(setups._tick_above(249.995), 250.0)
        self.assertEqual(setups._tick_above(25000), 25005.0)        # Rs 5 tick above 20,000
        self.assertEqual(setups._tick_below(250.0), 249.99)         # the band below has the 0.01 tick
        self.assertEqual(setups._tick_below(100), 99.99)
        self.assertEqual(setups._tick_below(1000.1), 1000.0)

    def test_swing_stop_clamp(self):
        st, basis, clamp = setups._swing_stop(100.0, 99.0, 2.0, "the swing low")
        self.assertEqual((st, clamp), (98.5, None))                 # 99 - 0.25 x 2
        self.assertIn("minus 0.25 x ATR", basis)
        st, basis, clamp = setups._swing_stop(100.0, 99.8, 2.0, "the swing low")
        self.assertEqual((st, clamp), (99.0, "min"))                # at least 0.5 ATR
        self.assertIn("0.5 x ATR", basis)
        st, basis, clamp = setups._swing_stop(100.0, 90.0, 2.0, "the swing low")
        self.assertEqual((st, clamp), (94.0, "max"))                # at most 3 ATR
        self.assertIn("3 x ATR", basis)
        st, basis, clamp = setups._swing_stop(100.0, 70.0, 5.0, "the swing low")
        self.assertEqual((st, clamp), (90.0, "max"))                # at most 10%
        self.assertIn("10%", basis)
        st, _b, clamp = setups._swing_stop(1234.6, 1200.33, 20.0, "x")
        self.assertEqual((st, clamp), (1195.3, None))               # 1195.33 rounded DOWN to the 0.10 tick

    def test_intraday_stop_choice(self):
        st, basis, clamp = setups._intra_stop(101.1, [(100.25, "the opening-range midpoint"), (99.6, "the opening-range low")])
        self.assertEqual((st, clamp), (100.24, None))
        self.assertIn("midpoint", basis)
        st, basis, clamp = setups._intra_stop(100.4, [(100.2, "mid"), (100.1, "the opening-range low")])
        self.assertEqual((st, clamp), (100.09, None))               # midpoint only 0.21% away -> the low
        self.assertIn("low", basis)
        st, basis, clamp = setups._intra_stop(100.4, [(100.3, "mid"), (100.25, "low")])
        self.assertEqual((st, clamp), (100.09, "min"))              # 0.3% minimum
        st, basis, clamp = setups._intra_stop(103.2, [(100.0, "mid"), (97.0, "low")])
        self.assertEqual((st, clamp), (101.13, "max"))              # 2% maximum, rounded down
        self.assertIn("2%", basis)


# ------------------------------------------------------------------ swing rules on synthetic bars

class TestBreakout20dRules(unittest.TestCase):
    def detect(self, rows):
        s = make_daily(rows)
        return s, setups.SWING_DETECTORS["breakout_20d"](s, len(s) - 1)

    def test_fires_market_entry(self):
        s, st = self.detect(BASE + [(100.2, 101.6, 100.0, 101.5, 2000)])
        self.assertIsNotNone(st)
        i = len(s) - 1
        ctx = setups._daily_ctx(s)
        self.assertEqual(st.entry_type, "market")                   # within 1% of the 101.00 level
        self.assertEqual(st.entry, 101.5)
        self.assertEqual(st.meta["trigger"], 101.0)
        self.assertTrue(st.meta["trigger_fired"])
        self.assertEqual(st.stop, market.round_to_tick(98.0 - 0.25 * ctx.atr[i], "down"))  # 10-day low 98 - 0.25 ATR
        self.assertEqual(st.ta_target, 104.0)                       # measured move 101 + (101 - 98)
        self.assertIn("measured move", st.ta_basis)
        self.assertEqual(st.valid_until, market.add_trading_days(s.date(i), 2).isoformat())
        self.assertEqual(st.bar_index, i)
        self.assertTrue(0 <= st.score <= 100)
        names = [g["name"] for g in st.signals]
        self.assertIn("Breakout volume", names)
        self.assertNotIn("Relative strength", names)                # no index given
        json.dumps(st.to_dict())

    def test_needs_volume_close_location_and_freshness(self):
        self.assertIsNone(self.detect(BASE + [(100.2, 101.6, 100.0, 101.5, 1400)])[1])     # 1.4x volume
        self.assertIsNone(self.detect(BASE + [(100.2, 101.6, 100.0, 101.12, 2000)])[1])    # close at 70% of range
        self.assertIsNone(self.detect(BASE + [(100.2, 101.0, 100.0, 100.95, 2000)])[1])    # no close above 101
        two = BASE + [(100.2, 101.6, 100.0, 101.5, 2000), (101.5, 102.4, 101.3, 102.3, 2000)]
        self.assertIsNone(self.detect(two)[1])                      # day 2 is not the first close above

    def test_extended_and_too_extended(self):
        s, st = self.detect(BASE + [(100.5, 102.6, 100.4, 102.5, 2000)])   # 1.5% above, < 1 ATR
        self.assertEqual(st.entry_type, "stop")
        self.assertEqual(st.meta["entry_mode"], "extended")
        self.assertEqual(st.entry, 102.61)                          # one tick above the bar's high
        self.assertEqual(st.meta["order_above"], 102.6)
        self.assertIsNone(self.detect(BASE + [(102.0, 104.6, 102.0, 104.5, 2000)])[1])  # 3.5 > 1 ATR past


class TestNextSessionRules(unittest.TestCase):
    def test_strong_close_plan_skips_the_holiday(self):
        rows = BASE + [(100.0, 103.0, 99.8, 102.9, 3000)]
        s = make_daily(rows, last_date=datetime.date(2026, 11, 23))   # 24 Nov 2026 is an NSE holiday
        found = {x.id: x for x in setups.detect_next_session(s)}
        self.assertIn("next_strong_close", found)
        st = found["next_strong_close"]
        ctx = setups._daily_ctx(s)
        atr = ctx.atr[len(s) - 1]
        trigger = max(103.0, 102.9 + setups.EXPECTED_ORB_HIGH_ATR * atr)
        self.assertEqual(st.entry, setups._tick_above(trigger))
        self.assertEqual(st.entry_type, "stop")
        self.assertEqual(st.style, "intraday")
        d = (st.entry - st.stop) / st.entry * 100
        self.assertTrue(0.3 - 0.02 <= d <= 2.0 + 0.02, d)
        self.assertEqual(st.valid_until, "2026-11-25T14:30:00+05:30")
        self.assertTrue(st.meta["provisional"])
        self.assertEqual(st.meta["session_date"], "2026-11-25")
        self.assertIn("confirm after 09:30", st.stop_basis)
        self.assertTrue(any("confirm" in r for r in st.reasons))

    def test_uses_last_completed_bar(self):
        rows = BASE + [(100.0, 103.0, 99.8, 102.9, 3000), (102.9, 103.0, 102.0, 102.2, 500)]
        s = make_daily(rows)
        s.last_bar_complete = False                                  # the last bar is still forming
        got = setups.detect_next_session(s)
        self.assertTrue(got)
        self.assertTrue(all(x.bar_index == len(s) - 2 for x in got))


# ------------------------------------------------------------------ intraday rules on synthetic bars

SESSION = datetime.date(2026, 11, 23)
ORB = [("09:15", 100.2, 100.8, 99.6, 100.5, 1000), ("09:20", 100.5, 100.9, 100.1, 100.6, 1000),
       ("09:25", 100.6, 100.7, 100.0, 100.4, 1000)]


def flat_until(hm_end):
    out = []
    t = datetime.datetime.combine(SESSION, datetime.time(9, 30))
    end = datetime.datetime.combine(SESSION, datetime.time(*map(int, hm_end.split(":"))))
    while t < end:
        out.append((t.strftime("%H:%M"), 100.5, 100.8, 100.3, 100.5, 1000))
        t += datetime.timedelta(minutes=5)
    return out


class TestIntradayRules(unittest.TestCase):
    def setUp(self):
        self.daily = make_daily([(100, 102, 98, 100, 100000)] * 40, last_date=datetime.date(2026, 11, 20))

    def test_orb_breakout_levels(self):
        s = make_5m(SESSION, ORB + [("09:30", 100.5, 101.2, 100.4, 101.1, 1500)])
        st = setups.INTRADAY_DETECTORS["orb_breakout"](s, 3, self.daily)
        self.assertIsNotNone(st)
        self.assertEqual(st.entry_type, "market")
        self.assertEqual(st.entry, 101.1)
        self.assertEqual(st.stop, 100.24)                           # one tick below the midpoint 100.25
        self.assertIn("midpoint", st.stop_basis)
        self.assertEqual(st.ta_target, 102.0)                       # previous day's high / 20-day high
        self.assertEqual(st.valid_until, "2026-11-23T09:40:00+05:30")
        self.assertEqual(st.meta["orb_high"], 100.9)
        self.assertEqual(st.meta["time"], "2026-11-23T09:35:00+05:30")

    def test_orb_needs_volume_and_first_close(self):
        s = make_5m(SESSION, ORB + [("09:30", 100.5, 101.2, 100.4, 101.1, 1100)])
        self.assertIsNone(setups.INTRADAY_DETECTORS["orb_breakout"](s, 3, self.daily))
        s = make_5m(SESSION, ORB + [("09:30", 100.5, 101.2, 100.4, 101.0, 1500),
                                    ("09:35", 101.0, 101.3, 100.9, 101.2, 1500)])
        self.assertIsNotNone(setups.INTRADAY_DETECTORS["orb_breakout"](s, 3, self.daily))
        self.assertIsNone(setups.INTRADAY_DETECTORS["orb_breakout"](s, 4, self.daily))   # second close above

    def test_nothing_before_0930_or_after_1430(self):
        s = make_5m(SESSION, ORB)
        for i in range(3):
            self.assertEqual(setups.detect_intraday_at(s, i, self.daily), [])
        brk = (100.6, 101.2, 100.5, 101.1, 1500)
        s = make_5m(SESSION, ORB + flat_until("14:20") + [("14:20",) + brk])
        st = setups.INTRADAY_DETECTORS["orb_breakout"](s, len(s) - 1, self.daily)
        self.assertIsNotNone(st)                                    # ends 14:25, inside the window
        self.assertLessEqual(st.valid_until, "2026-11-23T14:30:00+05:30")
        s = make_5m(SESSION, ORB + flat_until("14:25") + [("14:25",) + brk])
        self.assertEqual(setups.detect_intraday_at(s, len(s) - 1, self.daily), [])     # ends 14:30: too late

    def test_flat_by_follows_the_session_date(self):
        s = make_5m(SESSION, ORB + [("09:30", 100.5, 101.2, 100.4, 101.1, 1500)])
        st = setups.INTRADAY_DETECTORS["orb_breakout"](s, 3, self.daily)
        self.assertIn("flat by 15:05 IST", st.reasons[-1])          # closing-auction rules until 2026-12-04
        later = datetime.date(2026, 12, 8)
        dl = make_daily([(100, 102, 98, 100, 100000)] * 40, last_date=datetime.date(2026, 12, 7))
        s2 = make_5m(later, ORB + [("09:30", 100.5, 101.2, 100.4, 101.1, 1500)])
        st2 = setups.INTRADAY_DETECTORS["orb_breakout"](s2, 3, dl)
        self.assertIn("flat by 15:15 IST", st2.reasons[-1])

    def test_wide_range_caps_the_stop_at_2pct(self):
        orb = [("09:15", 100, 103, 97, 102, 1000), ("09:20", 102, 102.8, 101, 102.5, 1000),
               ("09:25", 102.5, 102.9, 101.5, 102.6, 1000)]
        s = make_5m(SESSION, orb + [("09:30", 102.7, 103.3, 102.6, 103.2, 1500)])
        st = setups.INTRADAY_DETECTORS["orb_breakout"](s, 3, self.daily)
        self.assertEqual(st.stop, 101.13)
        self.assertEqual(st.meta["stop_clamp"], "max")

    def test_gap_and_go(self):
        daily = make_daily([(100, 101, 99, 100, 100000)] * 40, last_date=datetime.date(2026, 11, 20))
        bars = [("09:15", 102.0, 102.6, 101.6, 102.4, 1000), ("09:20", 102.4, 102.7, 102.1, 102.5, 1000),
                ("09:25", 102.5, 102.5, 101.9, 102.2, 1000), ("09:30", 102.3, 102.9, 102.0, 102.8, 1300)]
        s = make_5m(SESSION, bars)
        st = setups.INTRADAY_DETECTORS["gap_and_go"](s, 3, daily)
        self.assertIsNotNone(st)
        self.assertEqual(st.entry, 102.8)
        self.assertEqual(st.stop, 101.59)                           # one tick below the opening-range low
        self.assertAlmostEqual(st.meta["gap_pct"], 2.0)
        self.assertIsNone(setups.INTRADAY_DETECTORS["pdh_breakout"](s, 3, daily))   # opened above the PDH
        bars[0] = ("09:15", 104.5, 104.8, 104.0, 104.4, 1000)       # a 4.5% gap is too big
        self.assertIsNone(setups.INTRADAY_DETECTORS["gap_and_go"](make_5m(SESSION, bars), 3, daily))

    def test_pdh_breakout(self):
        daily = make_daily([(100, 101, 99, 100, 100000)] * 40, last_date=datetime.date(2026, 11, 20))
        s = make_5m(SESSION, ORB + [("09:30", 100.5, 101.2, 100.4, 101.1, 1500)])
        st = setups.INTRADAY_DETECTORS["pdh_breakout"](s, 3, daily)
        self.assertIsNotNone(st)
        self.assertEqual(st.entry, 101.1)
        self.assertEqual(st.stop, 99.99)                            # below the low of the last 3 bars (100.0)
        self.assertEqual(st.meta["previous_high"], 101.0)
        # the previous daily bar must be the previous TRADING day: drop it and the PDH is unknown
        gap_daily = daily.upto(len(daily) - 2)
        self.assertIsNone(setups.INTRADAY_DETECTORS["pdh_breakout"](s, 3, gap_daily))


# ------------------------------------------------------------------ real data: rules, properties, no look-ahead

class RealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.D, cls.IDX = daily_all()
        cls.M5 = intraday_all()
        cls.swing_events = {}
        cls.next_events = {}
        for sym, s in cls.D.items():
            for i, st in setups.history(s, None, cls.IDX):
                cls.swing_events.setdefault(st.id, []).append((sym, i, st))
            for i, st in setups.history(s, list(setups.NEXT_SESSION_DETECTORS), cls.IDX):
                cls.next_events.setdefault(st.id, []).append((sym, i, st))
        cls.intra_events = {}
        for sym, s in cls.M5.items():
            for i, st in setups.history(s, None, cls.IDX, daily=cls.D[sym]):
                cls.intra_events.setdefault(st.id, []).append((sym, i, st))

    @staticmethod
    def sample(events, k, seed):
        if len(events) <= k:
            return list(events)
        return random.Random(seed).sample(events, k)


class TestSwingOnRealData(RealData):
    def test_every_detector_fires_on_real_data(self):
        for sid in setups.SWING_DETECTORS:
            self.assertGreater(len(self.swing_events.get(sid, [])), 5, sid)
        for sid in setups.NEXT_SESSION_DETECTORS:
            self.assertGreater(len(self.next_events.get(sid, [])), 5, sid)

    def test_no_look_ahead_swing(self):
        for n, (sid, fn) in enumerate(setups.SWING_DETECTORS.items()):
            for sym, i, st in self.sample(self.swing_events[sid], 25, n):
                full = self.D[sym]
                cut = full.upto(i)
                self.assertEqual(fn(full, i, self.IDX), st)
                self.assertEqual(fn(cut, i, index_upto(self.IDX, full.date(i))), st, "%s %s %d" % (sid, sym, i))
            # bars where it did not fire must not fire on the truncated series either
            rnd = random.Random(100 + n)
            syms = sorted(self.D)
            for _ in range(15):
                sym = rnd.choice(syms)
                full = self.D[sym]
                i = rnd.randrange(30, len(full))
                a = fn(full, i, self.IDX)
                b = fn(full.upto(i), i, index_upto(self.IDX, full.date(i)))
                self.assertEqual(a, b, "%s %s %d" % (sid, sym, i))

    def test_no_look_ahead_detect_swing_at_and_next_session(self):
        rnd = random.Random(5)
        syms = sorted(self.D)
        for _ in range(25):
            sym = rnd.choice(syms)
            full = self.D[sym]
            i = rnd.randrange(200, len(full))
            cut = full.upto(i)
            ix = index_upto(self.IDX, full.date(i))
            self.assertEqual(setups.detect_swing_at(full, i, self.IDX), setups.detect_swing_at(cut, i, ix))
            self.assertEqual(setups.detect_next_session_at(full, i, self.IDX), setups.detect_next_session(cut, ix))
        for n, (sid, fn) in enumerate(setups.NEXT_SESSION_DETECTORS.items()):
            for sym, i, st in self.sample(self.next_events[sid], 15, 50 + n):
                full = self.D[sym]
                self.assertEqual(fn(full.upto(i), i, index_upto(self.IDX, full.date(i))), st)

    def test_history_equals_bar_by_bar(self):
        s = self.D["ICICIBANK.NS"]
        h = setups.history(s, None, self.IDX)
        manual = []
        for i in range(len(s)):
            for st in setups.detect_swing_at(s, i, self.IDX):
                manual.append((i, st.id, st))
        self.assertEqual(sorted((i, st.id) for i, st in h), sorted((i, k) for i, k, _ in manual))
        by = {(i, st.id): st for i, st in h}
        for i, k, st in manual:
            self.assertEqual(by[(i, k)], st)
        one = setups.history(s, "pullback_ema20", self.IDX, start=300, end=400)
        self.assertEqual(one, [(i, st) for i, st in h if st.id == "pullback_ema20" and 300 <= i < 400])

    def test_levels_and_contract(self):
        for sid, evs in self.swing_events.items():
            for sym, i, st in evs:
                s = self.D[sym]
                atr = st.meta["atr"]
                self.assertEqual((st.id, st.style, st.bar_index), (sid, "swing", i))
                self.assertIn(st.entry_type, ("market", "stop"))
                self.assertTrue(on_tick(st.entry) and on_tick(st.stop), (sid, sym, i, st.entry, st.stop))
                self.assertLess(st.stop, st.entry)
                d = st.entry - st.stop
                hi = min(3 * atr, 0.10 * st.entry)
                lo = min(0.5 * atr, hi)
                tick = market.tick_size(st.stop)
                self.assertTrue(lo - 1e-6 <= d <= hi + tick + 1e-6, (sid, sym, i, d, lo, hi))
                if st.ta_target is not None:
                    self.assertTrue(on_tick(st.ta_target))
                    self.assertGreater(st.ta_target, st.entry)
                    self.assertTrue(st.ta_basis)
                self.assertEqual(st.valid_until, market.add_trading_days(s.date(i), 2).isoformat())
                if st.entry_type == "market":
                    self.assertLessEqual(s.c[i], st.meta["trigger"] * 1.01 + 1e-9)
                    self.assertEqual(st.entry, market.round_to_tick(s.c[i], "up"))
                else:
                    above = st.meta["order_above"]
                    self.assertGreater(st.entry, above)
                    self.assertLessEqual(st.entry - above, market.tick_size(above) + 1e-6)  # one tick above
                    self.assertGreaterEqual(above, s.c[i] - 1e-9)    # never a buy-stop below the price
                if st.meta["entry_mode"] == "extended":
                    self.assertLessEqual(s.c[i] - st.meta["trigger"], atr + 1e-6)
                self.assertTrue(0 <= st.score <= 100)
                self.assertTrue(st.signals and all(set(g) == {"name", "value", "ok"} and isinstance(g["ok"], bool)
                                                   for g in st.signals))
                self.assertTrue(st.reasons and all(isinstance(r, str) and r for r in st.reasons))
        json.dumps([st.to_dict() for evs in self.swing_events.values() for _s, _i, st in evs[:3]])

    def test_documented_rules_hold(self):
        """Recompute each setup's rule from the raw bars, independently of the detector's code."""
        ema = {}

        def e(sym, n):
            if (sym, n) not in ema:
                ema[(sym, n)] = ind.ema(self.D[sym].c, n)
            return ema[(sym, n)]
        for sym, i, st in self.swing_events["breakout_20d"]:
            s = self.D[sym]
            lvl = max(s.h[i - 20:i])
            self.assertGreater(s.c[i], lvl)
            self.assertLessEqual(s.c[i - 1], max(s.h[i - 21:i - 1]))
            self.assertGreaterEqual(s.v[i], 1.5 * sum(s.v[i - 20:i]) / 20 - 1e-6)
            self.assertGreaterEqual((s.c[i] - s.l[i]) / (s.h[i] - s.l[i]), 0.75 - 1e-9)
            self.assertAlmostEqual(st.meta["trigger"], lvl, places=3)
        for sym, i, st in self.swing_events["breakout_52w"]:
            s = self.D[sym]
            self.assertGreater(s.c[i], max(s.h[max(0, i - 252):i]))
            self.assertGreaterEqual(i, 201)
        for sym, i, st in self.swing_events["pullback_ema20"]:
            s = self.D[sym]
            self.assertTrue(s.c[i] > e(sym, 50)[i] > e(sym, 200)[i])
            self.assertGreater(e(sym, 20)[i], e(sym, 20)[i - 5])
            self.assertTrue(s.c[i] > s.o[i] and s.c[i] > e(sym, 20)[i])
            self.assertEqual(st.entry_type, "stop")
            self.assertEqual(st.meta["order_above"], s.h[i])        # one tick above the reversal bar's high
        for sym, i, st in self.swing_events["bull_flag"]:
            self.assertGreaterEqual(st.meta["pole_pct"], 8.0)
            self.assertTrue(3 <= st.meta["flag_sessions"] <= 10)
            self.assertGreaterEqual(st.stop, 0)
        for sym, i, st in self.swing_events["oversold_bounce"]:
            s = self.D[sym]
            r2, r14 = ind.rsi(s.c, 2), ind.rsi(s.c, 14)
            self.assertGreater(s.c[i], e(sym, 200)[i])
            self.assertTrue(any(r2[k] < 10 or r14[k] < 35 for k in range(i - 3, i)))
            self.assertTrue(s.c[i] > s.o[i] and s.c[i] > s.c[i - 1])
        for sym, i, st in self.swing_events["momentum_turn"]:
            s = self.D[sym]
            a, p, m = ind.adx(s.h, s.l, s.c, 14)
            line, sig, _h = ind.macd(s.c)
            _st, d = ind.supertrend(s.h, s.l, s.c)
            self.assertTrue(a[i] > 20 and p[i] > m[i])
            self.assertTrue((line[i] > sig[i] and line[i - 1] <= sig[i - 1]) or (d[i] == 1 and d[i - 1] == -1))
        for sym, i, st in self.swing_events["squeeze_breakout"]:
            self.assertTrue(st.meta["squeeze"])

    def test_scores_without_index(self):
        s = self.D["LT.NS"]
        with_idx = setups.history(s, None, self.IDX)
        without = setups.history(s, None)
        self.assertEqual([(i, x.id) for i, x in with_idx], [(i, x.id) for i, x in without])
        for _i, x in without:
            self.assertNotIn("Relative strength", [g["name"] for g in x.signals])
            self.assertTrue(0 <= x.score <= 100)

    def test_next_session_plans_on_real_data(self):
        for sid, evs in self.next_events.items():
            for sym, i, st in evs[:200]:
                s = self.D[sym]
                self.assertEqual(st.entry_type, "stop")
                self.assertTrue(st.meta["provisional"])
                self.assertGreater(st.entry, s.h[i])                 # above the previous day's high
                self.assertTrue(on_tick(st.entry) and on_tick(st.stop))
                d = (st.entry - st.stop) / st.entry * 100
                self.assertTrue(0.3 - 0.05 <= d <= 2.0 + 0.05, d)
                if st.ta_target is not None:
                    self.assertLessEqual(st.ta_target, st.entry + 2 * st.meta["atr"] + 1e-6)
                nxt = market.next_trading_day(s.date(i))
                self.assertEqual(st.valid_until, "%sT14:30:00+05:30" % nxt.isoformat())


class TestIntradayOnRealData(RealData):
    def test_every_detector_fires_on_real_data(self):
        for sid in setups.INTRADAY_DETECTORS:
            self.assertGreater(len(self.intra_events.get(sid, [])), 3, sid)

    def test_no_look_ahead_intraday(self):
        for n, (sid, fn) in enumerate(setups.INTRADAY_DETECTORS.items()):
            for sym, i, st in self.sample(self.intra_events[sid], 10, n):
                full = self.M5[sym]
                d = full.date(i)
                dl = self.D[sym]
                ix = index_upto(self.IDX, d)
                self.assertEqual(fn(full, i, dl, self.IDX), st)
                cut = full.upto(i)
                self.assertEqual(fn(cut, i, daily_before(dl, d), ix), st, "%s %s %d" % (sid, sym, i))
                self.assertEqual(fn(cut, i, daily_before(dl, d, include=True), ix), st)
            rnd = random.Random(200 + n)
            syms = sorted(self.M5)
            for _ in range(6):
                sym = rnd.choice(syms)
                full = self.M5[sym]
                i = rnd.randrange(800, len(full))
                d = full.date(i)
                a = fn(full, i, self.D[sym], self.IDX)
                b = fn(full.upto(i), i, daily_before(self.D[sym], d), index_upto(self.IDX, d))
                self.assertEqual(a, b, "%s %s %d" % (sid, sym, i))

    def test_entry_window_and_levels(self):
        for sid, evs in self.intra_events.items():
            for sym, i, st in evs:
                s = self.M5[sym]
                start = s.ist(i)
                end = start + datetime.timedelta(minutes=5)
                self.assertGreaterEqual(start.time(), market.ENTRY_START)
                self.assertLess(end.time(), market.ENTRY_END)
                vu = datetime.datetime.fromisoformat(st.valid_until)
                self.assertEqual(vu.date(), start.date())
                self.assertTrue(end <= vu <= datetime.datetime.combine(start.date(), market.ENTRY_END, market.IST))
                self.assertTrue(on_tick(st.entry) and on_tick(st.stop))
                pct = (st.entry - st.stop) / st.entry * 100
                tol = market.tick_size(st.stop) / st.entry * 100 + 1e-6
                self.assertTrue(0.3 - 1e-6 <= pct <= 2.0 + tol, (sid, sym, i, pct))
                if st.ta_target is not None:
                    self.assertGreater(st.ta_target, st.entry)
                    self.assertLessEqual(st.ta_target, st.entry + 2 * st.meta["atr"] + 1e-6)  # within a day's reach
                self.assertEqual(st.style, "intraday")
                self.assertTrue(0 <= st.score <= 100)

    def test_documented_rules_hold(self):
        for sym, i, st in self.intra_events["orb_breakout"]:
            s = self.M5[sym]
            sess = [k for k in range(len(s)) if s.date(k) == s.date(i)]
            orb = [k for k in sess if s.ist(k).time() < market.ORB_END]
            oh = max(s.h[k] for k in orb)
            self.assertGreater(s.c[i], oh)
            self.assertTrue(all(s.c[k] <= oh for k in sess if k < i))          # the first close above
            self.assertGreaterEqual(s.v[i], 1.2 * sum(s.v[k] for k in orb) / len(orb) - 1e-6)
            self.assertAlmostEqual(st.meta["orb_high"], oh, places=4)
        for sym, i, st in self.intra_events["pdh_breakout"]:
            s, dl = self.M5[sym], self.D[sym]
            prev = market.prev_trading_day(s.date(i))
            pdh = [dl.h[k] for k in range(len(dl)) if dl.date(k) == prev][0]
            self.assertGreater(s.c[i], pdh)
            self.assertAlmostEqual(st.meta["previous_high"], pdh, places=4)
        for sym, i, st in self.intra_events["gap_and_go"]:
            self.assertTrue(1.0 <= st.meta["gap_pct"] <= 4.0)
        for sym, i, st in self.intra_events["vwap_reclaim"]:
            self.assertGreater(self.M5[sym].c[i], st.meta["vwap"])


MARKET_FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "market")


@unittest.skipUnless(os.path.isdir(MARKET_FIX), "tests/fixtures/market not captured")
class TestNoLookAheadOnMarketFixtures(unittest.TestCase):
    """The same no-look-ahead property on the foundation's own captured fixtures, when they exist."""

    def load(self, sym, iv):
        p = data.fixture_path(sym, iv, [MARKET_FIX])
        return data.read_fixture(p) if p else None

    def test_swing_and_intraday(self):
        idx = self.load("NIFTY 50", "1d")
        checked = 0
        for sym in ("RELIANCE.NS", "TCS.NS", "M&M.NS", "BAJAJ-AUTO.NS", "SBIN.NS"):
            d = self.load(sym, "1d")
            if d is None or len(d) < 260:
                continue
            ev = setups.history(d, None, idx)
            for i, st in ev[-6:]:
                ix = index_upto(idx, d.date(i)) if idx is not None else None
                self.assertEqual(setups.SWING_DETECTORS[st.id](d.upto(i), i, ix), st, (sym, i, st.id))
                checked += 1
            m = self.load(sym, "5m")
            if m is None:
                continue
            for i, st in setups.history(m, None, idx, daily=d)[-4:]:
                day = m.date(i)
                ix = index_upto(idx, day) if idx is not None else None
                self.assertEqual(setups.INTRADAY_DETECTORS[st.id](m.upto(i), i, daily_before(d, day), ix), st)
                checked += 1
        self.assertGreater(checked, 0)


class TestSpeed(unittest.TestCase):
    def test_history_speed(self):
        D, idx = daily_all()
        setups.clear_cache()
        t0 = time.time()
        setups.history(D["RELIANCE.NS"], None, idx)
        one = time.time() - t0
        setups.clear_cache()
        t0 = time.time()
        n = 0
        for s in D.values():
            n += len(setups.history(s, None, idx))
        fifty = time.time() - t0
        m5 = intraday_all()
        setups.clear_cache()
        t0 = time.time()
        for sym, s in m5.items():
            setups.history(s, None, idx, daily=D[sym])
        intra = time.time() - t0
        sys.stderr.write("\n  setups.history timing: 1 stock x %d daily bars %.3f s; %d stocks %.2f s (%d setups); "
                         "%d stocks x 60 sessions of 5-minute bars %.2f s\n"
                         % (len(D["RELIANCE.NS"]), one, len(D), fifty, n, len(m5), intra))
        self.assertLess(one, 2.0)
        self.assertLess(fifty, 30.0)
        self.assertLess(intra, 20.0)

    def test_cache_notices_new_bars(self):
        D, idx = daily_all()
        s = D["TCS.NS"]
        part = s.upto(len(s) - 2)
        a = setups.detect_swing_at(part, -1, idx)
        part.t.append(s.t[-1])
        for k in ("o", "h", "l", "c", "v"):
            getattr(part, k).append(getattr(s, k)[-1])
        self.assertEqual(setups.detect_swing_at(part, -1, idx), setups.detect_swing_at(s, -1, idx))
        self.assertEqual(setups.detect_swing_at(part, len(s) - 2, idx), a)


class TestPlainText(unittest.TestCase):
    """Review fixes: no contradictory resistance lines (F17); rupees, short dates and no repeated trend rows
    (F18); one stop rule for next-session plans (F7)."""

    def test_no_contradictory_resistance_lines(self):
        e = {"mode": "pending", "desc": "the reversal bar's high", "trigger": 2155.0}
        out = setups._swing_plan_reasons(e, 2155.10, 1993.60, "below the pullback low", None, None,
                                         datetime.date(2026, 11, 26), (2177.80, "20-day high"), 0.14)
        self.assertFalse(any("No chart resistance overhead" in r for r in out), out)
        self.assertTrue(any(r.startswith("Resistance at ₹2,177.80 (20-day high)") for r in out), out)
        self.assertTrue(any(r.startswith("Caution: resistance at ₹2,177.80 is only 0.1R") for r in out), out)
        out = setups._swing_plan_reasons(e, 2155.10, 1993.60, "below the pullback low", None, None,
                                         datetime.date(2026, 11, 26), None, None)
        self.assertTrue(any(r.startswith("No chart resistance overhead within 52 weeks") for r in out), out)

    def test_short_dates(self):
        self.assertEqual(setups._day(datetime.date(2026, 11, 20)), "Fri 20 Nov")
        self.assertEqual(setups._day(datetime.date(2026, 11, 6)), "Fri 6 Nov")
        self.assertEqual(setups._day(datetime.date(2025, 11, 26), datetime.date(2026, 11, 20)), "Wed 26 Nov 2025")
        self.assertEqual(setups._day(datetime.date(2026, 11, 2), datetime.date(2026, 11, 20)), "Mon 2 Nov")

    def _texts(self):
        out = []
        for sym in ("RELIANCE.NS", "TCS.NS", "TITAN.NS", "AXISBANK.NS"):
            p = os.path.join(MARKET_FIX, data.fixture_filename(sym, "1d"))
            if not os.path.exists(p):
                continue
            d = data.read_fixture(p)
            out += setups.history(d, None, start=len(d) - 260)
            out += setups.history(d, list(setups.NEXT_SESSION_DETECTORS), start=len(d) - 120)
        p = os.path.join(MARKET_FIX, data.fixture_filename("HDFCBANK.NS", "5m"))
        if os.path.exists(p):
            m5 = data.read_fixture(p)
            out += setups.history(m5, None, start=len(m5) - 75 * 15)
        return out

    def test_signals_use_rupees_short_dates_and_no_repeated_trend_rows(self):
        found = self._texts()
        if not found:
            self.skipTest("no market fixtures")
        bare = re.compile(r"\b(Close|close|EMA\d+|VWAP|EMA9|EMA21) \d")
        months = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
        long_date = re.compile(r"\b0\d " + months + r"\b|(?<!Mon |Tue |Wed |Thu |Fri |Sat |Sun )\b\d{1,2} "
                               + months + r" \d{4}")
        with_year = re.compile(r"(Mon|Tue|Wed|Thu|Fri) \d{1,2} [A-Z][a-z]{2} (\d{4})")
        for i, st in found:
            names = [s["name"] for s in st.signals]
            self.assertEqual(len(names), len(set(names)), names)
            self.assertFalse({"Uptrend", "Clean uptrend", "Long-term uptrend"} & set(names), names)
            texts = [s["value"] for s in st.signals] + list(st.reasons)
            for t in texts:
                self.assertIsNone(bare.search(t), t)
                self.assertIsNone(long_date.search(t), t)
                for m in with_year.finditer(t):
                    self.assertNotEqual(int(m.group(2)), datetime.date.fromisoformat(st.meta["date"][:10]).year, t)
            self.assertFalse(any(r.startswith("Uptrend: Close") for r in st.reasons), st.reasons)
            if st.id.startswith("next_"):
                for t in (st.stop_basis, " ".join(st.reasons)):
                    self.assertIn("one tick below the 09:15-09:30 midpoint", t)
                    self.assertIn("one tick above the 09:15-09:30 high", t)
                self.assertIn("confirm after 09:30", st.stop_basis)


if __name__ == "__main__":
    unittest.main()
