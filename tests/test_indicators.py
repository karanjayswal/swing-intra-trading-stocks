"""nsetrader.indicators: hand-computed vectors, published reference values, warm-up, causality.

Real data: tests/fixtures/engine/setups_nifty50_1d.json.gz (NIFTY 50 stocks + index, daily, ~2 years to
2026-11-23) and setups_intraday_5m.json.gz (8 stocks, 60 sessions of 5-minute bars). Both were captured
from Moneycontrol on 2026-11-24 with `python3 -m nsetrader capture` (the exact command is stored in each
file under "capture").
"""

import datetime
import gzip
import json
import math
import os
import random
import unittest

from nsetrader import data, indicators as ind, market

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "engine")
_BUNDLES = {}


def bundle(name):
    if name not in _BUNDLES:
        with open(os.path.join(FIX, name), "rb") as fh:
            doc = json.loads(gzip.decompress(fh.read()))
        _BUNDLES[name] = {k: data.Series.from_dict(v) for k, v in doc["series"].items()}
    return _BUNDLES[name]


def daily(sym="RELIANCE.NS"):
    return bundle("setups_nifty50_1d.json.gz")[sym]


def m5(sym="RELIANCE.NS"):
    return bundle("setups_intraday_5m.json.gz")[sym]


def stamp(d, hh, mm):
    return int(datetime.datetime.combine(d, datetime.time(hh, mm), market.IST).timestamp())


class AlmostList:
    def assertSeq(self, got, want, places=6):
        self.assertEqual(len(got), len(want))
        for k, (g, w) in enumerate(zip(got, want)):
            if w is None:
                self.assertIsNone(g, "index %d" % k)
            else:
                self.assertIsNotNone(g, "index %d" % k)
                self.assertAlmostEqual(g, w, places=places, msg="index %d" % k)


class TestAverages(unittest.TestCase, AlmostList):
    def test_sma_hand(self):
        self.assertSeq(ind.sma([1, 2, 3, 4, 5], 3), [None, None, 2, 3, 4])

    def test_ema_seeded_with_sma(self):
        # alpha 0.5, seed SMA(2,4,6)=4 at index 2; 4+0.5*(8-4)=6; 6+0.5*(12-6)=9
        self.assertSeq(ind.ema([2, 4, 6, 8, 12], 3), [None, None, 4, 6, 9])

    def test_ema_linear_lag_is_exact(self):
        # on a straight line an SMA-seeded EMA(n) lags by exactly (n-1)/2
        x = [float(k) for k in range(60)]
        e = ind.ema(x, 20)
        self.assertTrue(all(v is None for v in e[:19]))
        for k in range(19, 60):
            self.assertAlmostEqual(e[k], k - 9.5, places=9)

    def test_leading_none_and_restart(self):
        self.assertSeq(ind.ema([None, None, 1, 2, 3, 4], 2), [None, None, None, 1.5, 2.5, 3.5])
        # a None in the middle ends the run; the EMA warms up again
        self.assertSeq(ind.sma([1, 2, None, 3, 5, 7], 2), [None, 1.5, None, None, 4, 6])

    def test_wilder(self):
        # seed mean(2,4)=3, then (3*1+6)/2=4.5, (4.5+0)/2=2.25
        self.assertSeq(ind.wilder([2, 4, 6, 0], 2), [None, 3, 4.5, 2.25])

    def test_bad_period(self):
        with self.assertRaises(ValueError):
            ind.sma([1, 2], 0)


class TestRSI(unittest.TestCase, AlmostList):
    # Wilder's worked example as published by StockCharts (ChartSchool "RSI", cs-rsi.xls)
    CLOSES = [44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433, 46.0826,
              45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028, 46.0328, 46.4116, 46.2222, 45.6439,
              46.2122, 46.2521, 45.7137, 46.4515, 45.7835, 45.3548, 44.0288, 44.1783, 44.2181, 44.5672,
              43.4205, 42.6628, 43.1314]
    PUBLISHED = [70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93, 63.26, 56.06, 62.38, 54.71, 50.42,
                 39.99, 41.46, 41.87, 45.46, 37.30, 33.08, 37.77]

    def test_published_wilder_example(self):
        r = ind.rsi(self.CLOSES, 14)
        self.assertTrue(all(v is None for v in r[:14]))
        self.assertEqual([round(v, 2) for v in r[14:]], self.PUBLISHED)

    def test_rsi2_hand(self):
        # changes +1, -1 -> avg gain 0.5, avg loss 0.5 -> 50; then +1: gain (0.5+1)/2=.75, loss .25 -> 75
        self.assertSeq(ind.rsi([1, 2, 1, 2], 2), [None, None, 50.0, 75.0])

    def test_extremes(self):
        self.assertEqual(ind.rsi(list(range(20)), 14)[-1], 100.0)
        self.assertEqual(ind.rsi([5.0] * 20, 14)[-1], 50.0)
        self.assertEqual(ind.rsi(list(range(20, 0, -1)), 14)[-1], 0.0)


class TestMACD(unittest.TestCase):
    def test_linear_closed_form(self):
        # an SMA-seeded EMA(n) lags a line by (n-1)/2 bars: EMA12 lags 5.5, EMA26 lags 12.5, so the
        # MACD line is 7 bars x slope 2 = 14 exactly, and the signal (EMA9 of a constant) is 14 too
        x = [100.0 + 2 * k for k in range(80)]
        line, sig, hist = ind.macd(x)
        self.assertTrue(all(v is None for v in line[:25]))
        self.assertTrue(all(v is None for v in sig[:33]))
        self.assertIsNotNone(sig[33])
        for k in range(25, 80):
            self.assertAlmostEqual(line[k], 14.0, places=8)
        for k in range(33, 80):
            self.assertAlmostEqual(sig[k], 14.0, places=8)
            self.assertAlmostEqual(hist[k], 0.0, places=8)


class TestATR(unittest.TestCase, AlmostList):
    H = [10, 11, 10.8, 12, 11.5]
    L = [9, 9.5, 10, 10.5, 10.9]
    C = [9.5, 10.5, 10.2, 11.8, 11]

    def test_true_range_hand(self):
        # TR0 = h-l; TR1 = max(1.5, |11-9.5|, |9.5-9.5|); TR2 = max(.8, .3, .5); TR3 = max(1.5, 1.8, .3); TR4 = max(.6,.3,.9)
        self.assertSeq(ind.true_range(self.H, self.L, self.C), [1.0, 1.5, 0.8, 1.8, 0.9])

    def test_atr_wilder_hand(self):
        # first ATR = mean(1, 1.5, .8) = 1.1; (1.1*2+1.8)/3 = 1.3333; (1.3333*2+.9)/3 = 1.18889
        self.assertSeq(ind.atr(self.H, self.L, self.C, 3), [None, None, 1.1, 4.0 / 3, (8.0 / 3 + 0.9) / 3])


class TestBollinger(unittest.TestCase):
    def test_population_stdev_hand(self):
        mid, up, lo, bw = ind.bollinger([1, 2, 3, 4, 5], 5, 2)
        self.assertEqual(mid[:4], [None] * 4)
        self.assertAlmostEqual(mid[4], 3.0)
        self.assertAlmostEqual(up[4], 3 + 2 * math.sqrt(2))   # population sd = sqrt(2), not sqrt(2.5)
        self.assertAlmostEqual(lo[4], 3 - 2 * math.sqrt(2))
        self.assertAlmostEqual(bw[4], 4 * math.sqrt(2) / 3 * 100)

    def test_flat_series_has_zero_bandwidth(self):
        _m, up, lo, bw = ind.bollinger([50.0] * 25)
        self.assertEqual(bw[-1], 0.0)
        self.assertEqual(up[-1], lo[-1])


class TestADX(unittest.TestCase, AlmostList):
    def test_hand_vector_n2(self):
        # worked by hand: +DM 1,0,1.5,.5  -DM 0,.5,0,0  TR 2,2,3,1.5
        # k=2: sums TR 4, +DM 1, -DM .5 -> +DI 25, -DI 12.5, DX 33.33
        # k=3: TR 4-2+3=5, +DM 1-.5+1.5=2, -DM .5-.25=.25 -> +DI 40, -DI 5, DX 77.78; ADX = mean = 55.56
        # k=4: TR 5-2.5+1.5=4, +DM 2-1+.5=1.5, -DM .125 -> +DI 37.5, -DI 3.125, DX 84.62; ADX (55.56+84.62)/2
        h = [10, 11, 10.5, 12, 12.5]
        l = [8, 9, 8.5, 9.5, 11]
        c = [9, 10.5, 9, 11.5, 12]
        a, p, m = ind.adx(h, l, c, 2)
        dx2, dx3, dx4 = 100 * 12.5 / 37.5, 100 * 35 / 45, 100 * 34.375 / 40.625
        self.assertSeq(p, [None, None, 25.0, 40.0, 37.5])
        self.assertSeq(m, [None, None, 12.5, 5.0, 3.125])
        self.assertSeq(a, [None, None, None, (dx2 + dx3) / 2, ((dx2 + dx3) / 2 + dx4) / 2])

    def test_steady_uptrend(self):
        # every bar: +DM 1, -DM 0, TR 1.5 -> +DI 66.67, -DI 0, ADX 100
        h = [10.0 + k for k in range(40)]
        l = [9.0 + k for k in range(40)]
        c = [9.5 + k for k in range(40)]
        a, p, m = ind.adx(h, l, c, 14)
        self.assertTrue(all(v is None for v in p[:14]))
        self.assertIsNotNone(p[14])
        self.assertTrue(all(v is None for v in a[:27]))
        self.assertIsNotNone(a[27])
        self.assertAlmostEqual(p[-1], 200.0 / 3)
        self.assertAlmostEqual(m[-1], 0.0)
        self.assertAlmostEqual(a[-1], 100.0)


class TestSupertrend(unittest.TestCase):
    def test_hand_vector(self):
        # n=2, mult=1 worked by hand (TradingView rules): ATR 1, 1, 1.1, 1.5, 1.5
        # bar1 starts down at the upper band 11; bar2 keeps 11; bar3 closes 11.9 > 11 -> up, line = lower 10.4;
        # bar4 closes 10.2 < 10.4 -> down, upper resets to 12.25 (prev close was above the old band);
        # bar5 upper falls to 11.25
        h = [10, 10.5, 11, 12, 11.5, 10.5]
        l = [9, 9.5, 10, 11, 10, 9]
        c = [9.5, 10, 10.8, 11.9, 10.2, 9.2]
        line, d = ind.supertrend(h, l, c, 2, 1.0)
        self.assertEqual(d, [None, -1, -1, 1, -1, -1])
        for g, w in zip(line, [None, 11.0, 11.0, 10.4, 12.25, 11.25]):
            if w is None:
                self.assertIsNone(g)
            else:
                self.assertAlmostEqual(g, w)
        line2, d2, up, lo = ind.supertrend(h, l, c, 2, 1.0, bands=True)
        self.assertEqual(line2, line)
        self.assertAlmostEqual(up[3], 11.0)    # the band the bar-3 close went through
        self.assertAlmostEqual(lo[3], 10.4)


class TestVolume(unittest.TestCase, AlmostList):
    def test_vwap_resets_each_session(self):
        d1, d2 = datetime.date(2026, 11, 20), datetime.date(2026, 11, 23)
        t = [stamp(d1, 9, 15), stamp(d1, 9, 20), stamp(d2, 9, 15), stamp(d2, 9, 20)]
        h, l, c = [10, 12, 20, 22], [8, 10, 18, 20], [9, 11, 19, 21]
        v = [100, 300, 50, 50]
        # session 1: 9, (9*100 + 11*300)/400 = 10.5; session 2 restarts at 19, then (19+21)/2 = 20
        self.assertSeq(ind.vwap(h, l, c, v, t), [9, 10.5, 19, 20])

    def test_vwap_without_volume_is_running_mean(self):
        d1 = datetime.date(2026, 11, 20)
        t = [stamp(d1, 9, 15), stamp(d1, 9, 20)]
        self.assertSeq(ind.vwap([10, 12], [8, 10], [9, 11], [0, 0], t), [9, 10])

    def test_vwap_real_session_reset(self):
        s = m5()
        vw = ind.vwap(s.h, s.l, s.c, s.v, s.t)
        for i in range(1, len(s)):
            if s.date(i) != s.date(i - 1):
                self.assertEqual(s.ist(i).strftime("%H:%M"), "09:15")
                self.assertAlmostEqual(vw[i], (s.h[i] + s.l[i] + s.c[i]) / 3)

    def test_obv_hand(self):
        self.assertEqual(ind.obv([10, 11, 11, 10, 12], [100, 200, 300, 400, 500]), [0, 200, 200, -200, 300])

    def test_relative_volume(self):
        self.assertSeq(ind.relative_volume([10, 10, 10, 20, 5], 3), [None, None, None, 2.0, 5 / (40 / 3)])
        self.assertEqual(ind.relative_volume([0, 0, 0, 5], 3), [None, None, None, None])

    def test_slot_relative_volume(self):
        days = market.trading_days(datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))[:8]
        t, v = [], []
        for k, d in enumerate(days):
            for hh, mm in ((9, 15), (9, 20)):
                t.append(stamp(d, hh, mm))
                v.append((k + 1) * (10 if mm == 15 else 1))
        r = ind.slot_relative_volume(t, v, sessions=10, min_sessions=5)
        self.assertTrue(all(x is None for x in r[:10]))           # first 5 sessions: not enough history
        # session 6 (k=5), 09:15 slot: 60 / mean(10,20,30,40,50) = 2.0; 09:20 slot: 6 / 3 = 2.0
        self.assertAlmostEqual(r[10], 2.0)
        self.assertAlmostEqual(r[11], 2.0)
        self.assertAlmostEqual(r[12], 70 / 35.0)                  # k=6: 70 / mean(10..60)


class TestStructure(unittest.TestCase):
    def test_swing_highs_confirmed_late(self):
        x = [1, 3, 2, 5, 4, 3, 6, 2, 1]
        self.assertEqual(ind.swing_points(x, 1, 1, "high"), [(2, 1, 3), (4, 3, 5), (7, 6, 6)])
        self.assertEqual(ind.swing_highs(x, 1, 1), [None, None, 3, None, 5, None, None, 6, None])

    def test_flat_top_is_one_pivot(self):
        # x[j] > left side and >= right side: the first bar of a flat top is the pivot
        self.assertEqual(ind.swing_points([1, 2, 5, 5, 3, 2], 2, 2, "high"), [(4, 2, 5)])

    def test_swing_lows(self):
        x = [5, 3, 4, 1, 2, 3]
        self.assertEqual(ind.swing_points(x, 1, 1, "low"), [(2, 1, 3), (4, 3, 1)])
        self.assertEqual(ind.swing_lows(x, 1, 2), [None, None, None, None, None, 1])

    def test_swing_points_are_causal(self):
        s = daily("TCS.NS")
        full = ind.swing_points(s.h, 5, 5, "high")
        for k in range(20, len(s), 37):
            pre = ind.swing_points(s.h[:k + 1], 5, 5, "high")
            self.assertEqual(pre, [p for p in full if p[0] <= k])

    def test_rolling_and_donchian(self):
        x = [3, 1, 4, 1, 5, 9, 2, 6]
        self.assertEqual(ind.rolling_max(x, 3), [None, None, 4, 4, 5, 9, 9, 9])
        self.assertEqual(ind.rolling_min(x, 3), [None, None, 1, 1, 1, 1, 2, 2])
        up, lo, mid = ind.donchian(x, [v - 1 for v in x], 3)
        self.assertEqual((up[4], lo[4], mid[4]), (5, 0, 2.5))
        s = daily()
        rm = ind.rolling_max(s.h, 20)
        for k in range(19, len(s)):
            self.assertEqual(rm[k], max(s.h[k - 19:k + 1]))

    def test_nr7_and_inside_bar(self):
        h = [10, 10, 10, 10, 10, 10, 9.6, 9.5]
        l = [8, 8, 8, 8, 8, 8, 9.0, 9.1]
        nr = ind.narrow_range(h, l, 7)
        self.assertEqual(nr[:6], [None] * 6)
        self.assertTrue(nr[6])
        self.assertTrue(ind.inside_bar(h, l)[7])
        self.assertFalse(ind.inside_bar([10, 11], [9, 9.5])[1])

    def test_close_location_and_shift(self):
        self.assertEqual(ind.close_location([10, 5], [8, 5], [9.5, 5]), [0.75, 0.5])
        self.assertEqual(ind.shift([1, 2, 3], 1), [None, 1, 2])


class TestCausalityOnRealData(unittest.TestCase):
    """f(x[:k+1])[k] == f(x)[k] exactly, for every indicator, on real NSE bars."""

    def check(self, fn, n, ks, label):
        full = fn(n)
        for k in ks:
            pre = fn(k + 1)
            if isinstance(full, tuple):
                for a, b in zip(full, pre):
                    self.assertEqual(a[k], b[k], "%s at %d" % (label, k))
            else:
                self.assertEqual(full[k], pre[k], "%s at %d" % (label, k))

    def test_daily_indicators(self):
        s = daily("HDFCBANK.NS")
        h, l, c, v = s.h, s.l, s.c, s.v
        n = len(s)
        rnd = random.Random(7)
        ks = sorted(rnd.sample(range(1, n), 40)) + [n - 1]
        fns = {
            "sma": lambda m: ind.sma(c[:m], 20), "ema": lambda m: ind.ema(c[:m], 200),
            "rsi": lambda m: ind.rsi(c[:m], 14), "rsi2": lambda m: ind.rsi(c[:m], 2),
            "macd": lambda m: ind.macd(c[:m]), "atr": lambda m: ind.atr(h[:m], l[:m], c[:m], 14),
            "boll": lambda m: ind.bollinger(c[:m], 20, 2), "adx": lambda m: ind.adx(h[:m], l[:m], c[:m], 14),
            "st": lambda m: ind.supertrend(h[:m], l[:m], c[:m], 10, 3, bands=True), "obv": lambda m: ind.obv(c[:m], v[:m]),
            "rmax": lambda m: ind.rolling_max(h[:m], 252), "rmin": lambda m: ind.rolling_min(l[:m], 20),
            "rvol": lambda m: ind.relative_volume(v[:m], 20), "donch": lambda m: ind.donchian(h[:m], l[:m], 20),
            "nr7": lambda m: ind.narrow_range(h[:m], l[:m], 7), "inside": lambda m: ind.inside_bar(h[:m], l[:m]),
            "swh": lambda m: ind.swing_highs(h[:m], 5, 5), "swl": lambda m: ind.swing_lows(l[:m], 3, 3),
        }
        for name, fn in fns.items():
            self.check(fn, n, ks, name)

    def test_intraday_indicators(self):
        s = m5("SBIN.NS")
        n = len(s)
        ks = list(range(0, n, 397)) + [n - 1]
        self.check(lambda m: ind.vwap(s.h[:m], s.l[:m], s.c[:m], s.v[:m], s.t[:m]), n, ks, "vwap")
        self.check(lambda m: ind.slot_relative_volume(s.t[:m], s.v[:m]), n, ks, "slot rvol")
        self.check(lambda m: ind.ema(s.c[:m], 21), n, ks, "ema21")

    def test_ranges_on_real_data(self):
        s = daily("INFY.NS")
        r = [x for x in ind.rsi(s.c, 14) if x is not None]
        self.assertTrue(all(0 <= x <= 100 for x in r))
        a = [x for x in ind.atr(s.h, s.l, s.c, 14) if x is not None]
        self.assertTrue(all(x > 0 for x in a))
        adx_, p, m = ind.adx(s.h, s.l, s.c, 14)
        self.assertTrue(all(0 <= x <= 100 for x in adx_ if x is not None))
        _line, d = ind.supertrend(s.h, s.l, s.c)
        self.assertTrue(set(x for x in d if x is not None) <= {1, -1})


if __name__ == "__main__":
    unittest.main()
