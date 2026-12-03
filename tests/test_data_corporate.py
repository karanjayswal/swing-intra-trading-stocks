"""Corporate actions the provider did not adjust (nsetrader.data.corporate_adjust, drop_nonpositive).

Modelled on VEDL's demerger (ex-date 30-Apr-2026): Moneycontrol kept the old prices and its 29-Apr daily bar
carried the ex-date's open (289.50) as its close, while NSE's file has 29-Apr closing at 773.60 and 30-Apr opening
at 289.50 against that previous close. Also ABFRL / RAYMOND (the gap on the real ex-date), an unconfirmed gap, the
intraday series and the special pre-open session's zero-price placeholder bars. Offline: NSE's daily file is a stub.
"""

import datetime as dt
import os
import unittest

from nsetrader import data, market

D = dt.date


def _bhav(close_29=773.6, ex_open=289.5, ex=D(2026, 4, 30)):
    """{date: {code: row}} as data._bhav_day returns, for VEDL."""
    prev = market.prev_trading_day(ex)
    return {
        prev: {"VEDL": {"open": 745.0, "high": 780.0, "low": 732.2, "close": close_29, "prev_close": 739.3,
                        "volume": 54738724}},
        ex: {"VEDL": {"open": ex_open, "high": 292.0, "low": 268.7, "close": 271.55, "prev_close": close_29,
                      "volume": 73870853}},
    }


def daily(shift_bar=True, provider="moneycontrol"):
    """VEDL-like daily bars 2-Mar .. 29-May-2026: ~740 before the ex-date, ~280 after."""
    days = market.trading_days(D(2026, 3, 2), D(2026, 5, 29))
    s = data.Series("VEDL.NS", "1d", provider, adjusted=True)
    for d in days:
        if d < D(2026, 4, 29) or (d == D(2026, 4, 29) and not shift_bar):
            o, c = 740.0, 742.0
        elif d == D(2026, 4, 29):
            o, c = 745.0, 289.5                      # the provider's bar: today's open, tomorrow's open as close
        else:
            o, c = 281.0, 280.0
        s.t.append(data._daily_stamp(d))
        s.o.append(o)
        s.h.append(max(o, c) + 5)
        s.l.append(min(o, c) - 5)
        s.c.append(c)
        s.v.append(1000)
    return s


class _Stub(object):
    def setUp(self):
        self.saved_now = os.environ.get("NSETRADER_NOW")
        os.environ["NSETRADER_NOW"] = "2026-12-03 18:00"
        self.real = data._bhav_day
        self.files = _bhav()
        self.asked = []

        def fake(d):
            self.asked.append(d)
            return self.files.get(d, {})

        data._bhav_day = fake
        data._CA_MEMO.clear()

    def tearDown(self):
        data._bhav_day = self.real
        data._CA_MEMO.clear()
        if self.saved_now is None:
            os.environ.pop("NSETRADER_NOW", None)
        else:
            os.environ["NSETRADER_NOW"] = self.saved_now


class Daily(_Stub, unittest.TestCase):
    def test_vedl_shape_is_back_adjusted_with_nse_factor(self):
        s = daily()
        out = data.corporate_adjust(s)
        self.assertIsNot(out, s)
        f = 289.5 / 773.6
        i28 = [k for k in range(len(s)) if s.date(k) == D(2026, 4, 28)][0]
        self.assertAlmostEqual(out.c[i28], 742.0 * f, places=3)
        self.assertAlmostEqual(out.h[0], s.h[0] * f, places=3)
        i29 = i28 + 1
        self.assertAlmostEqual(out.c[i29], 773.6 * f, places=3)           # rebuilt from NSE's file
        self.assertAlmostEqual(out.o[i29], 745.0 * f, places=3)
        self.assertEqual(out.v[i29], 54738724)
        i30 = i29 + 1
        self.assertEqual(out.c[i30], 271.55)                              # the ex-date disagreed with NSE: rewritten
        self.assertEqual(out.c[i30 + 1:], s.c[i30 + 1:])                  # after the ex-date: untouched
        self.assertEqual(out.v[:i28 + 1], s.v[:i28 + 1])                  # volumes stay (no share count change)
        ratios = [out.c[k] / out.c[k - 1] for k in range(1, len(out))]
        self.assertTrue(all(0.55 <= r <= 1.8 for r in ratios))
        self.assertTrue(any("multiplied by 0.3742" in n and "30 Apr 2026" in n for n in out.notes))
        self.assertEqual(s.c[i29], 289.5)                                 # the input is not modified

    def test_gap_on_the_real_ex_date(self):
        # ABFRL / RAYMOND: the provider's bars match NSE's, the gap is on the ex-date itself
        s = daily(shift_bar=False)
        k30 = [k for k in range(len(s)) if s.date(k) == D(2026, 4, 30)][0]
        self.files = _bhav(close_29=742.0, ex_open=281.0)
        out = data.corporate_adjust(s)
        self.assertAlmostEqual(out.c[k30 - 1], 742.0 * 281.0 / 742.0, places=3)
        self.assertTrue(any("multiplied by" in n for n in out.notes))

    def test_idempotent(self):
        once = data.corporate_adjust(daily())
        again = data.corporate_adjust(once)
        self.assertIs(again, once)

    def test_unconfirmed_gap_is_left_alone_with_a_note(self):
        self.files = {}
        s = daily()
        out = data.corporate_adjust(s)
        self.assertEqual(out.c, s.c)
        self.assertTrue(any("could not confirm" in n for n in out.notes))

    def test_nse_open_inside_the_band_is_no_corporate_action(self):
        self.files = _bhav(ex_open=700.0)
        out = data.corporate_adjust(daily())
        self.assertTrue(any("could not confirm" in n for n in out.notes))

    def test_failures_are_retried_later_successes_remembered(self):
        self.files = {}
        data.corporate_adjust(daily())
        n = len(self.asked)
        data.corporate_adjust(daily())
        self.assertEqual(len(self.asked), n)                              # memo within CA_RETRY_S
        self.files = _bhav()
        data._CA_MEMO.clear()
        data.corporate_adjust(daily())
        n = len(self.asked)
        data.corporate_adjust(daily())
        self.assertEqual(len(self.asked), n)

    def test_untouched_series(self):
        quiet = daily()
        quiet.c = [740.0] * len(quiet)
        self.assertIs(data.corporate_adjust(quiet), quiet)
        for prov in ("fixture", "nse-bhavcopy"):
            s = daily(provider=prov)
            self.assertIs(data.corporate_adjust(s), s)
        raw = daily()
        raw.adjusted = False
        self.assertIs(data.corporate_adjust(raw), raw)
        self.assertEqual(self.asked, [])


class Intraday(_Stub, unittest.TestCase):
    def series(self):
        s = data.Series("VEDL.NS", "15m", "moneycontrol", adjusted=True)
        for d, px in ((D(2026, 4, 28), 742.0), (D(2026, 4, 29), 773.0), (D(2026, 4, 30), 285.0)):
            for k in range(25):
                t = int(dt.datetime.combine(d, dt.time(9, 15), market.IST).timestamp()) + 900 * k
                zero = d == D(2026, 4, 30) and k == 0
                s.t.append(t)
                for arr, x in ((s.o, px), (s.h, px + 2), (s.l, px - 2), (s.c, px)):
                    arr.append(0.0 if zero else x)
                s.v.append(0 if zero else 10)
        return s

    def test_placeholders_dropped_then_scaled(self):
        s = data.drop_nonpositive(self.series())
        self.assertEqual(len(s), 74)
        self.assertTrue(any("zero price" in n for n in s.notes))
        out = data.corporate_adjust(s)
        f = 289.5 / 773.6
        self.assertAlmostEqual(out.c[0], 742.0 * f, places=3)
        self.assertEqual(out.c[-1], 285.0)
        self.assertEqual(out.session(D(2026, 4, 30)).ist(0).strftime("%H:%M"), "09:30")

    def test_drop_nonpositive_is_identity_on_clean_bars(self):
        s = daily()
        self.assertIs(data.drop_nonpositive(s), s)


class Heatmap(_Stub, unittest.TestCase):
    """heatmap._fix_unadjusted: a tile that looks cut is re-read from the adjusted bars (VEDL's 1Y read -55%)."""

    def test_cut_tile_is_reread(self):
        from nsetrader import heatmap
        adj = data.corporate_adjust(daily())
        real = heatmap._corporate_bars
        heatmap._corporate_bars = lambda syms, lookback: {"VEDL.NS": adj}
        try:
            vedl = {"symbol": "VEDL.NS", "last": 280.0, "ref": 740.0, "change_pct": -62.16, "from_high_pct": -64.0,
                    "high52": 780.0, "low52": 270.0, "note": None}
            fell = {"symbol": "XYZ.NS", "last": 50.0, "ref": 100.0, "change_pct": -50.0, "from_high_pct": -50.0,
                    "high52": 100.0, "low52": 50.0, "note": None}
            calm = {"symbol": "TCS.NS", "last": 100.0, "ref": 98.0, "change_pct": 2.0, "from_high_pct": -5.0,
                    "note": None}
            heatmap._fix_unadjusted([vedl, fell, calm], {}, D(2026, 3, 2), D(2026, 5, 29), [D(2026, 5, 29)],
                                    False, None)
        finally:
            heatmap._corporate_bars = real
        f = 289.5 / 773.6
        self.assertAlmostEqual(vedl["ref"], round(742.0 * f, 2), places=2)
        self.assertAlmostEqual(vedl["change_pct"], round((280.0 / (742.0 * f) - 1) * 100, 2), places=1)
        self.assertLess(vedl["high52"], 400)
        self.assertEqual(vedl["note"], heatmap.CA_NOTE)
        self.assertEqual(fell["change_pct"], -50.0)          # no adjusted series named a corporate action
        self.assertIsNone(fell["note"])
        self.assertEqual(calm["change_pct"], 2.0)

    def test_offline_maps_are_left_alone(self):
        from nsetrader import heatmap
        row = {"symbol": "VEDL.NS", "last": 280.0, "change_pct": -62.0, "from_high_pct": -64.0, "note": None}
        heatmap._fix_unadjusted([row], {}, D(2026, 3, 2), D(2026, 5, 29), [], False, "/some/offline/dir")
        self.assertEqual(row["change_pct"], -62.0)


if __name__ == "__main__":
    unittest.main()
