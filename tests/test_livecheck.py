"""Tests for nsetrader.livecheck (docs/design/livecheck.md). Offline.

Two kinds of input:
  * synthetic Series (built here) for every verdict branch and edge case, passed straight to check() with
    an explicit `now`, so nothing is fetched;
  * real NSE bars from tests/fixtures/market/ through the fixture provider ($NSETRADER_FIXTURES, clock pinned
    with $NSETRADER_NOW, a throw-away $NSETRADER_CACHE), including picks made by picker.pick() on them:
      Tue 17 Nov 2026 10:16  live intraday, HDFCBANK.NS previous-day-high breakout (market entry)
      Mon 23 Nov 2026 15:00  live; M&M.NS's 5-minute bars stop at 14:30 that day (provider gap)
      Tue 24 Nov 2026 10:00  NSE holiday (Prakash Gurpurb): judged on Mon 23 Nov
"""

import copy
import datetime
import json
import os
import shutil
import sys
import tempfile
import time as _time
import unittest
from datetime import date, time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import DISCLAIMER, data, livecheck, market, picker  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "market")
IST = market.IST
TODAY = date(2026, 11, 17)            # a Tuesday, NSE trading day, inside the first closing-auction rules

_CACHE = None


def setUpModule():
    global _CACHE
    _CACHE = tempfile.mkdtemp(prefix="nsetrader-livecheck-test-")


def tearDownModule():
    if _CACHE:
        shutil.rmtree(_CACHE, ignore_errors=True)


def _env(now):
    return {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": now, "NSETRADER_CACHE": _CACHE}


# ------------------------------------------------------------------ synthetic data

def _epoch(d, hhmm):
    h, m = hhmm
    return int(datetime.datetime.combine(d, time(h, m), IST).timestamp())


def _slots(until=(15, 30)):
    out = []
    m = 9 * 60 + 15
    end = until[0] * 60 + until[1]
    while m < end:
        out.append((m // 60, m % 60))
        m += 5
    return out


def _prev_days(d, n):
    out = []
    x = d
    for _ in range(n):
        x = market.prev_trading_day(x)
        out.append(x)
    return sorted(out)


def make_m5(symbol, today_bars, *, today=TODAY, prev_sessions=10, base=100.0, prev_vol=1000, last_complete=True,
            prev_until=(15, 15)):
    """5-minute Series: `prev_sessions` quiet sessions at `base` (volume prev_vol per bar, bars to prev_until)
    and today's bars as [(hh, mm, o, h, l, c, v), ...]."""
    s = data.Series(symbol, "5m", "synthetic")
    for d in _prev_days(today, prev_sessions):
        for i, hm in enumerate(_slots(prev_until)):
            p = base + (0.05 if i % 2 else -0.05)
            s.t.append(_epoch(d, hm))
            s.o.append(base)
            s.h.append(round(max(base, p) + 0.1, 2))
            s.l.append(round(min(base, p) - 0.1, 2))
            s.c.append(round(p, 2))
            s.v.append(prev_vol)
    for hh, mm, o, h, lo, c, v in today_bars:
        s.t.append(_epoch(today, (hh, mm)))
        s.o.append(o)
        s.h.append(h)
        s.l.append(lo)
        s.c.append(c)
        s.v.append(v)
    s.last_bar_complete = last_complete
    return s


def make_daily(symbol, *, today=TODAY, n=40, close=100.0, rng=2.0, today_bar=None):
    """Daily Series of n sessions before `today` at `close` (high/low +-rng/2, so ATR about rng = 2%)."""
    s = data.Series(symbol, "1d", "synthetic")
    for d in _prev_days(today, n):
        s.t.append(_epoch(d, (9, 15)))
        s.o.append(close)
        s.h.append(close + rng / 2)
        s.l.append(close - rng / 2)
        s.c.append(close)
        s.v.append(100000)
    if today_bar:
        o, h, lo, c = today_bar
        s.t.append(_epoch(today, (9, 15)))
        s.o.append(o)
        s.h.append(h)
        s.l.append(lo)
        s.c.append(c)
        s.v.append(100000)
    return s


def ramp(start_hm, end_hm, p0, p1, vol=1000, wick=0.1):
    """Bars from start_hm to end_hm (exclusive) with closes moving linearly p0 -> p1."""
    slots = [x for x in _slots() if start_hm <= x < end_hm]
    out = []
    n = len(slots)
    prev = p0
    for i, (hh, mm) in enumerate(slots):
        c = round(p0 + (p1 - p0) * (i + 1) / n, 2)
        o = prev
        out.append((hh, mm, o, round(max(o, c) + wick, 2), round(min(o, c) - wick, 2), c, vol))
        prev = c
    return out


def plan(**kw):
    p = {"symbol": "TESTCO.NS", "mode": "intraday", "entry_type": "market", "entry": 103.0, "stop": 95.0,
         "target": 120.0, "session_date": TODAY.isoformat(),
         "since": datetime.datetime.combine(TODAY, time(9, 15), IST).isoformat()}
    p.update(kw)
    return p


def at(hh, mm, d=TODAY):
    return datetime.datetime.combine(d, time(hh, mm), IST)


def run(p, now, m5, daily=None, quote=False, symbol=None):
    return livecheck.check(symbol or p["symbol"], p, now=now, bars=m5,
                           daily=daily if daily is not None else make_daily(symbol or p["symbol"]), quote=quote)


UP = ramp((9, 15), (11, 0), 100.0, 104.0, vol=1500)          # steady climb, price ends at 104
DOWN = ramp((9, 15), (11, 0), 100.0, 97.0, vol=1800)         # steady fall to 97 (1.5 x the 2% ATR down)
FLAT = [(hh, mm, 100.0, 100.0, 100.0, 100.0, 1000) for hh, mm in _slots() if (hh, mm) < (11, 0)]


# ------------------------------------------------------------------ tests

class SessionStateTest(unittest.TestCase):
    def test_states(self):
        self.assertEqual(livecheck.session_to_judge(at(9, 0)), ("pre_open", date(2026, 11, 16), None))
        self.assertEqual(livecheck.session_to_judge(at(9, 15)), ("live", TODAY, None))
        self.assertEqual(livecheck.session_to_judge(at(15, 29)), ("live", TODAY, None))
        self.assertEqual(livecheck.session_to_judge(at(15, 30)), ("closed", TODAY, None))
        st, d, name = livecheck.session_to_judge("2026-11-24 10:00")
        self.assertEqual((st, d), ("holiday", date(2026, 11, 23)))
        self.assertIn("Guru Nanak", name)
        self.assertEqual(livecheck.session_to_judge("2026-11-21 10:00"), ("holiday", date(2026, 11, 20), "weekend"))


class VerdictTest(unittest.TestCase):
    def test_confirmed(self):
        r = run(plan(entry=104.0, target=125.0), at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["verdict"], "confirmed", r["reasons"])
        self.assertEqual(r["session_state"], "live")
        t = r["technicals"]
        self.assertAlmostEqual(t["last_price"], 104.0)
        self.assertGreater(t["last_price"], t["vwap"])
        self.assertEqual(t["ema_order"], "9>21")
        self.assertEqual(t["opening_range"]["state"], "complete")
        self.assertEqual(t["opening_range"]["position"], "above")
        self.assertAlmostEqual(t["rel_volume"], 1.5, places=2)
        self.assertEqual(t["rel_volume_sessions"], 10)
        self.assertGreater(r["score"], 0)
        self.assertLessEqual(r["score"], 3)
        self.assertEqual(r["as_of"], at(11, 0).isoformat())
        self.assertEqual(r["stale_minutes"], 0)
        self.assertEqual(r["provider"], "synthetic")
        self.assertEqual(r["badge"]["tone"], "good")

    def test_caution(self):
        r = run(plan(entry=97.0, stop=90.0, target=110.0), at(11, 0), make_m5("TESTCO.NS", DOWN))
        self.assertEqual(r["verdict"], "caution", r["reasons"])
        bear = {s["name"] for s in r["signals"] if s["bullish"] is False}
        for name in ("vwap", "open", "ema", "rsi", "day_change_atr", "volume"):
            self.assertIn(name, bear)
        self.assertEqual(r["score"], -3)               # clamped
        self.assertTrue(any("leans against" in w for w in r["warnings"]))
        self.assertIn("bearish signs", r["reason"])

    def test_neutral(self):
        r = run(plan(entry=100.0, stop=95.0, target=110.0), at(11, 0), make_m5("TESTCO.NS", FLAT))
        self.assertEqual(r["verdict"], "neutral", r["reasons"])
        self.assertLessEqual(abs(r["score"]), 1)          # at most the EMA pair, a hair apart on flat bars
        bear = [s for s in r["signals"] if s["bullish"] is False and s["name"] in livecheck.CAUTION_SIGNALS]
        self.assertLess(len(bear), livecheck.CAUTION_MIN)

    def test_one_bearish_sign_is_not_caution(self):
        bars = UP + [(11, 0, 104.0, 104.1, 103.0, 103.1, 1500)]   # a red bar after the climb
        r = run(plan(entry=104.0, target=125.0), at(11, 5), make_m5("TESTCO.NS", bars))
        bear = [s for s in r["signals"] if s["bullish"] is False and s["name"] in livecheck.CAUTION_SIGNALS]
        self.assertLess(len(bear), livecheck.CAUTION_MIN)
        self.assertNotEqual(r["verdict"], "caution")

    def test_signal_shape_and_rupees(self):
        r = run(plan(), at(11, 0), make_m5("TESTCO.NS", UP))
        for s in r["signals"]:
            self.assertEqual(set(s), {"name", "value", "bullish", "text"})
            self.assertIn(s["bullish"], (True, False, None))
        self.assertTrue(any("₹" in s["text"] for s in r["signals"]))
        self.assertEqual(r["disclaimer"], DISCLAIMER)
        self.assertIn("not a forecast", r["note"])


class InvalidationTest(unittest.TestCase):
    def test_stop_traded_since_start(self):
        bars = UP + [(11, 0, 104.0, 104.2, 94.9, 103.9, 1500)]
        r = run(plan(entry=104.0, target=125.0), at(11, 10), make_m5("TESTCO.NS", bars))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("stop ₹95.00 has already traded", r["reason"])
        self.assertIn("₹94.90", r["reason"])

    def test_stop_below_before_the_signal_does_not_count(self):
        # an ORB pick: the opening range low (99.4) sits below the stop (99.5) by design; only bars from the
        # signal bar's end count (picker._live_setups)
        orb = [(9, 15, 100.0, 100.4, 99.4, 100.2, 2000), (9, 20, 100.2, 100.5, 100.0, 100.4, 2000),
               (9, 25, 100.4, 100.6, 100.1, 100.5, 2000), (9, 30, 100.5, 101.2, 100.4, 101.1, 3000),
               (9, 35, 101.1, 101.4, 100.9, 101.3, 2500)]
        p = plan(entry=101.15, buy_limit=101.4, stop=99.5, target=104.0, since=at(9, 35).isoformat(),
                 valid_until=at(9, 50).isoformat())
        r = run(p, at(9, 40), make_m5("TESTCO.NS", orb))
        self.assertNotEqual(r["verdict"], "invalidated", r["reasons"])
        self.assertEqual(r["levels"]["low_since"], 100.9)
        p["since"] = at(9, 15).isoformat()
        r2 = run(p, at(9, 40), make_m5("TESTCO.NS", orb))
        self.assertEqual(r2["verdict"], "invalidated")

    def test_target_traded(self):
        bars = UP + [(11, 0, 104.0, 120.5, 103.9, 104.5, 1500)]
        r = run(plan(entry=104.0, target=120.0, buy_limit=125.0), at(11, 10), make_m5("TESTCO.NS", bars))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("target ₹120.00 has already traded", r["reason"])

    def test_market_entry_above_buy_limit(self):
        r = run(plan(entry=103.0, buy_limit=103.15), at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("above the plan's buy limit ₹103.15", r["reason"])
        self.assertIn("do not chase", r["reason"])

    def test_default_buy_limit_from_costs(self):
        p = livecheck.normalize_plan(plan(entry=103.0))
        self.assertEqual(p["buy_limit"], 103.11)          # entry + 0.1%, rounded up to the tick
        self.assertEqual(livecheck.normalize_plan(plan(entry_type="limit", entry=99.0))["buy_limit"], 99.0)

    def test_buy_stop_traded_missed_fill(self):
        bars = UP[:-1] + [(10, 55, 103.9, 104.3, 103.8, 104.05, 1500)]
        p = plan(entry_type="stop", entry=104.2, buy_limit=104.35, target=125.0)
        r = run(p, at(11, 0), make_m5("TESTCO.NS", bars))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("buy-stop ₹104.20 has already traded", r["reason"])
        self.assertIn("missed fill", r["reason"])

    def test_buy_stop_traded_through_buy_limit(self):
        p = plan(entry_type="buy-stop", entry=102.0, buy_limit=102.1, target=125.0)
        r = run(p, at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["plan"]["entry_type"], "stop")
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("traded through its buy limit ₹102.10", r["reason"])

    def test_buy_stop_not_yet_triggered(self):
        p = plan(entry_type="stop", entry=105.0, buy_limit=105.15, target=125.0)
        r = run(p, at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["verdict"], "confirmed", r["reasons"])

    def test_limit_entry_above_its_limit_is_waiting(self):
        p = plan(entry_type="limit", entry=101.0, stop=97.0, target=125.0)
        r = run(p, at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertNotEqual(r["verdict"], "invalidated", r["reasons"])

    def test_expired(self):
        p = plan(entry=104.0, target=125.0, valid_until=at(10, 20).isoformat())
        r = run(p, at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("expired at 10:20 IST", r["reason"])
        p = plan(mode="swing", entry=104.0, target=125.0, valid_until="2026-11-16", session_date=None)
        r = run(p, at(11, 0), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("expired", r["reason"])

    def test_quote_price_counts_for_levels(self):
        q = {"symbol": "TESTCO.NS", "price": 106.0, "prev_close": 100.0, "change_pct": 6.0,
             "time": at(11, 2).isoformat(), "provider": "synthetic", "delayed": True}
        r = run(plan(entry=104.0, buy_limit=104.15, target=125.0), at(11, 2), make_m5("TESTCO.NS", UP), quote=q)
        self.assertEqual(r["verdict"], "invalidated")
        self.assertEqual(r["technicals"]["latest_price_source"], "quote")
        self.assertEqual(r["technicals"]["last_price"], 104.0)     # the signals keep the completed bar
        self.assertEqual(r["providers"]["quote"], "synthetic")

    def test_invalidated_wins_over_stale(self):
        bars = UP + [(11, 0, 104.0, 104.2, 94.0, 103.9, 1500)]
        r = run(plan(entry=104.0, target=125.0), at(12, 0), make_m5("TESTCO.NS", bars))
        self.assertEqual(r["verdict"], "invalidated")


class FormingBarTest(unittest.TestCase):
    def test_forming_bar_reported_separately(self):
        bars = UP + [(11, 0, 104.0, 104.6, 103.9, 104.5, 400)]
        m5 = make_m5("TESTCO.NS", bars, last_complete=False)
        r = run(plan(entry=104.0, buy_limit=104.6, target=125.0), at(11, 2), m5)
        self.assertEqual(r["technicals"]["bars"], len(UP))
        self.assertEqual(r["technicals"]["last_price"], 104.0)
        self.assertEqual(r["forming_bar"]["start"], at(11, 0).isoformat())
        self.assertEqual(r["forming_bar"]["close"], 104.5)
        self.assertEqual(r["technicals"]["latest_price_source"], "forming 5-minute bar")
        self.assertEqual(r["verdict"], "confirmed")

    def test_forming_bar_through_the_stop_invalidates(self):
        bars = UP + [(11, 0, 104.0, 104.1, 94.5, 95.5, 4000)]
        m5 = make_m5("TESTCO.NS", bars, last_complete=False)
        r = run(plan(entry=104.0, target=125.0), at(11, 2), m5)
        self.assertEqual(r["verdict"], "invalidated")

    def test_future_bars_ignored(self):
        bars = UP + [(11, 5, 104.0, 130.0, 90.0, 104.5, 4000), (11, 10, 104.0, 130.0, 90.0, 104.5, 4000)]
        r = run(plan(entry=104.0, target=125.0), at(11, 2), make_m5("TESTCO.NS", bars))
        self.assertEqual(r["verdict"], "confirmed")
        self.assertTrue(any("start after now" in n for n in r["notes"]))


class NoLiveDataTest(unittest.TestCase):
    def test_first_bar_not_done(self):
        r = run(plan(), at(9, 17), make_m5("TESTCO.NS", []))
        self.assertEqual(r["verdict"], "no_live_data")
        self.assertIn("09:20", r["reason"])

    def test_no_bar_today(self):
        r = run(plan(), at(10, 30), make_m5("TESTCO.NS", []))
        self.assertEqual(r["verdict"], "no_live_data")
        self.assertIn("has arrived", r["reason"])
        self.assertEqual(r["badge"]["tone"], "muted")

    def test_stale(self):
        r = run(plan(entry=104.0, target=125.0), at(11, 20), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["stale_minutes"], 20)
        self.assertEqual(r["verdict"], "no_live_data")
        self.assertIn("20 minutes ago", r["reason"])
        r = run(plan(entry=104.0, target=125.0), at(11, 15), make_m5("TESTCO.NS", UP))
        self.assertEqual(r["verdict"], "confirmed")       # 15 minutes is not more than 15

    def test_fetch_failure_is_a_reason_not_a_crash(self):
        err = data.DataError("TESTCO.NS", "5m", [("moneycontrol", "HTTP 500")])
        with mock.patch.object(data, "get_series", side_effect=err), \
                mock.patch.object(data, "quote", side_effect=err):
            r = livecheck.check("TESTCO.NS", plan(), now=at(11, 0))
        self.assertEqual(r["verdict"], "no_live_data")
        self.assertIn("HTTP 500", r["reason"])


class ClosingAuctionTest(unittest.TestCase):
    def _bars_to_close(self, d):
        bars = ramp((9, 15), (15, 15), 100.0, 104.0)
        # placeholders in the closing-auction window: a flat print far away and a nonsense low
        bars += [(15, 15, 104.0, 104.0, 80.0, 104.0, 0), (15, 20, 104.0, 104.0, 104.0, 104.0, 0),
                 (15, 25, 104.0, 104.0, 104.0, 104.0, 0)]
        return bars

    def test_fo_stock_drops_bars_from_1515_during_cas(self):
        d = date(2026, 11, 23)
        m5 = make_m5("RELIANCE.NS", self._bars_to_close(d), today=d)
        p = plan(symbol="RELIANCE.NS", entry=104.0, target=125.0, session_date=d.isoformat(),
                 since=at(9, 15, d).isoformat())
        r = livecheck.check("RELIANCE.NS", p, now=at(15, 25, d), bars=m5, daily=make_daily("RELIANCE.NS", today=d),
                            quote=False)
        self.assertNotEqual(r["verdict"], "invalidated", r["reasons"])
        self.assertEqual(r["technicals"]["last_bar"], "15:10")
        self.assertEqual(r["continuous_end"], "15:15")
        self.assertEqual(r["stale_minutes"], 0)          # capped at 15:15, so not stale at 15:25
        self.assertTrue(any("closing-auction" in n for n in r["notes"]))
        self.assertTrue(any("closing auction" in n for n in r["notes"]))

    def test_after_cas_revised_bars_to_1525_count(self):
        d = date(2026, 12, 8)
        m5 = make_m5("RELIANCE.NS", self._bars_to_close(d), today=d)
        p = plan(symbol="RELIANCE.NS", entry=104.0, target=125.0, session_date=d.isoformat(),
                 since=at(9, 15, d).isoformat())
        r = livecheck.check("RELIANCE.NS", p, now=at(15, 30, d), bars=m5, daily=make_daily("RELIANCE.NS", today=d),
                            quote=False)
        self.assertEqual(r["session_state"], "closed")
        self.assertEqual(r["technicals"]["last_bar"], "15:25")
        self.assertEqual(r["continuous_end"], "15:30")
        self.assertEqual(r["verdict"], "invalidated")    # the 15:15 bar's low ₹80 is a real trade now

    def test_non_fo_stock_keeps_its_bars(self):
        d = date(2026, 11, 23)
        m5 = make_m5("NLCINDIA.NS", self._bars_to_close(d), today=d)
        p = plan(symbol="NLCINDIA.NS", entry=104.0, target=125.0, session_date=d.isoformat(),
                 since=at(9, 15, d).isoformat())
        r = livecheck.check("NLCINDIA.NS", p, now=at(15, 40, d), bars=m5, daily=make_daily("NLCINDIA.NS", today=d),
                            quote=False)
        self.assertEqual(r["technicals"]["last_bar"], "15:25")
        self.assertEqual(r["continuous_end"], "15:30")


class EarlyStopAndClosedTest(unittest.TestCase):
    def test_session_that_stopped_early(self):
        bars = ramp((9, 15), (14, 30), 100.0, 103.0)
        tb = (100.0, 103.6, 99.8, 103.4)                    # the official daily bar: close 103.40
        m5 = make_m5("M&M.NS", bars)
        daily = make_daily("M&M.NS", today_bar=tb)
        p = plan(symbol="M&M.NS", mode="swing", entry=103.5, buy_limit=103.65, target=125.0, session_date=None,
                 since=at(9, 15).isoformat())
        r = livecheck.check("M&M.NS", p, now=at(16, 0), bars=m5, daily=daily, quote=False)
        self.assertEqual(r["symbol"], "M&M.NS")
        self.assertEqual(r["session_state"], "closed")
        self.assertEqual(r["technicals"]["last_price"], 103.4)
        self.assertEqual(r["technicals"]["last_price_source"], "official close (daily bar)")
        self.assertEqual(r["technicals"]["high"], 103.6)
        self.assertEqual(r["stale_minutes"], 45)            # 14:30 -> 15:15 (CAS stock)
        self.assertTrue(any("stop at 14:30" in n for n in r["notes"]))
        self.assertNotEqual(r["verdict"], "no_live_data")

    def test_same_session_live_after_early_stop_is_stale(self):
        bars = ramp((9, 15), (14, 30), 100.0, 103.0)
        r = livecheck.check("M&M.NS", plan(symbol="M&M.NS", entry=103.0, target=125.0), now=at(15, 0),
                            bars=make_m5("M&M.NS", bars), daily=make_daily("M&M.NS"), quote=False)
        self.assertEqual(r["verdict"], "no_live_data")
        self.assertIn("14:30", r["reason"])


class PreOpenHolidayTest(unittest.TestCase):
    def test_pre_open_judges_last_session_and_levels_wait(self):
        prev = date(2026, 11, 16)
        m5 = make_m5("TESTCO.NS", UP, today=prev)
        p = plan(mode="swing", entry=104.0, buy_limit=104.15, target=125.0, session_date=None,
                 since=at(9, 15).isoformat(), valid_until="2026-11-19")
        r = livecheck.check("TESTCO.NS", p, now=at(8, 50), bars=m5, daily=make_daily("TESTCO.NS", today=prev))
        self.assertEqual(r["session_state"], "pre_open")
        self.assertEqual(r["session_date"], "2026-11-16")
        self.assertFalse(r["levels"]["in_play"])
        self.assertIn("Judged on the last session, Mon 16 Nov", r["reason"])
        self.assertIsNone(r["quote"])                        # no quote is fetched before the open

    def test_holiday(self):
        d = date(2026, 11, 23)
        m5 = make_m5("TESTCO.NS", DOWN, today=d)
        p = plan(mode="swing", entry=97.0, stop=90.0, target=110.0, session_date=None,
                 since="2026-11-25T09:15:00+05:30")
        r = livecheck.check("TESTCO.NS", p, now="2026-11-24 10:00", bars=m5, daily=make_daily("TESTCO.NS", today=d))
        self.assertEqual(r["session_state"], "holiday")
        self.assertIn("Guru Nanak", r["holiday_name"])
        self.assertEqual(r["verdict"], "caution")
        self.assertIn("NSE is closed today", r["reasons"][0])

    def test_swing_window_spans_sessions(self):
        # a swing plan from Mon 16 Nov 09:15: Monday's daily low under the stop invalidates on Tuesday too
        daily = make_daily("TESTCO.NS", n=40)
        daily.l[-1] = 94.0
        p = plan(mode="swing", entry=104.0, target=125.0, session_date=None, since=at(9, 15, date(2026, 11, 16)).isoformat())
        r = livecheck.check("TESTCO.NS", p, now=at(11, 0), bars=make_m5("TESTCO.NS", UP, prev_sessions=0),
                            daily=daily, quote=False)
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("Mon 16 Nov", r["reason"])


class ProvisionalPlanTest(unittest.TestCase):
    def test_trigger_moves_above_the_opening_range(self):
        orb = [(9, 15, 100.0, 101.0, 99.8, 100.8, 2000), (9, 20, 100.8, 101.4, 100.6, 101.2, 2000),
               (9, 25, 101.2, 101.5, 101.0, 101.3, 2000), (9, 30, 101.3, 101.4, 101.1, 101.2, 1500)]
        p = plan(entry_type="stop", entry=100.9, stop=99.0, target=106.0, provisional=True, since=None)
        r = run(p, at(9, 36), make_m5("TESTCO.NS", orb))
        self.assertEqual(r["plan"]["since"], at(9, 30).isoformat())
        self.assertEqual(r["levels"]["trigger"], 101.51)
        self.assertNotEqual(r["verdict"], "invalidated", r["reasons"])   # 100.9 traded in the range: not a fill
        self.assertTrue(any("one tick above the 09:15-09:30 high" in n for n in r["notes"]))
        self.assertTrue(any("provisional" in w for w in r["warnings"]))

    def test_no_room_when_the_trigger_passes_the_target(self):
        orb = [(9, 15, 100.0, 104.0, 99.8, 103.8, 2000), (9, 20, 103.8, 104.4, 103.6, 104.2, 2000),
               (9, 25, 104.2, 104.5, 104.0, 104.3, 2000), (9, 30, 104.3, 104.4, 104.1, 104.2, 1500)]
        p = plan(entry_type="stop", entry=100.9, stop=99.0, target=104.0, provisional=True, since=None)
        r = run(p, at(9, 36), make_m5("TESTCO.NS", orb))
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("no room", r["reason"])


class PlanTest(unittest.TestCase):
    def test_bad_plans(self):
        with self.assertRaises(livecheck.PlanError):
            livecheck.normalize_plan(plan(stop=110.0))
        with self.assertRaises(livecheck.PlanError):
            livecheck.normalize_plan(plan(mode="weekly"))
        with self.assertRaises(livecheck.PlanError):
            livecheck.normalize_plan(plan(entry_type="bracket"))
        with self.assertRaises(livecheck.PlanError):
            livecheck.normalize_plan(plan(symbol="RELIANCE.BO"))

    def test_symbols_kept(self):
        for sym in ("M&M.NS", "BAJAJ-AUTO.NS"):
            self.assertEqual(livecheck.normalize_plan(plan(symbol=sym))["symbol"], sym)
        self.assertEqual(livecheck.normalize_plan(plan(symbol="reliance"))["symbol"], "RELIANCE.NS")

    def test_swing_since_from_last_time(self):
        self.assertEqual(livecheck._swing_since("2026-11-23T15:30:00+05:30").isoformat(),
                         "2026-11-25T09:15:00+05:30")              # 24 Nov is a holiday
        self.assertEqual(livecheck._swing_since("2026-11-17T10:00:00+05:30").isoformat(),
                         "2026-11-17T09:15:00+05:30")              # a forming daily bar: today counts


class FixtureTest(unittest.TestCase):
    """Real bars through the fixture provider and picks made by picker.pick()."""

    @classmethod
    def setUpClass(cls):
        with mock.patch.dict(os.environ, _env("2026-11-17 10:16")):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            cls.live = picker.pick(500000, 1, "intraday", risk_amount=5000,
                                   symbols=["HDFCBANK.NS", "RELIANCE.NS", "M&M.NS", "TCS.NS"], events=False)
        with mock.patch.dict(os.environ, _env("2026-11-24 10:00")):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            cls.swing = picker.pick(500000, 8, "2w", risk_amount=30000,
                                    symbols=["M&M.NS", "LT.NS", "TCS.NS", "RELIANCE.NS"], events=False,
                                    strategy_set="classic")     # the classic swing setups (DESIGN §4.6)

    def _picks(self, res):
        return ([res["best"]] if res["best"] else []) + res["alternatives"]

    def test_plan_from_live_intraday_pick(self):
        p = next(x for x in self._picks(self.live) if x["symbol"] == "HDFCBANK.NS")
        pl = livecheck.plan_from_pick(p, self.live)
        self.assertEqual(pl["mode"], "intraday")
        self.assertEqual(pl["entry_type"], p["orders"]["entry_type"])
        self.assertEqual(pl["buy_limit"], p["orders"]["buy_limit"])
        self.assertEqual(pl["stop"], p["stop"]["price"])
        self.assertEqual(pl["target"], p["target"]["price"])
        self.assertEqual(pl["since"], "2026-11-17T%s:00+05:30" % p["plan_meta"]["signal_bar_end"])
        self.assertEqual(pl["flat_by"], "15:05")
        before = copy.deepcopy(p)
        with mock.patch.dict(os.environ, _env("2026-11-17 10:16")):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            r = livecheck.check(p["symbol"], pl)
        self.assertEqual(p, before)                       # the pick (and its probability) is untouched
        self.assertEqual(r["provider"], "fixture")
        self.assertEqual(r["session_state"], "live")
        self.assertEqual(r["as_of"], "2026-11-17T10:15:00+05:30")
        self.assertEqual(r["verdict"], "confirmed", r["reasons"])
        json.dumps(r)                                     # JSON-ready
        txt = livecheck.format_text(r)
        self.assertIn("LIVE CHECK HDFCBANK.NS: CONFIRMED", txt)
        self.assertIn(DISCLAIMER, txt)

    def test_live_pick_expires(self):
        p = next(x for x in self._picks(self.live) if x["symbol"] == "HDFCBANK.NS")
        with mock.patch.dict(os.environ, _env("2026-11-17 10:16")):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            r = livecheck.check(p["symbol"], livecheck.plan_from_pick(p), now="2026-11-17 10:45")
            self.assertEqual(os.environ["NSETRADER_NOW"], "2026-11-17 10:16")     # restored
        self.assertEqual(r["verdict"], "invalidated")
        self.assertIn("expired", r["reason"])

    def test_swing_pick_on_a_holiday(self):
        picks = self._picks(self.swing)
        self.assertTrue(picks)
        for p in picks:
            pl = livecheck.plan_from_pick(p, self.swing)
            self.assertEqual(pl["mode"], "swing")
            self.assertEqual(pl["since"], "2026-11-25T09:15:00+05:30")
        with mock.patch.dict(os.environ, _env("2026-11-24 10:00")):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            out = livecheck.check_many(picks)
        self.assertEqual(list(out), [p["symbol"] for p in picks])
        for sym, r in out.items():
            self.assertEqual(r["session_state"], "holiday")
            self.assertEqual(r["session_date"], "2026-11-23")
            self.assertFalse(r["levels"]["in_play"])
            self.assertNotEqual(r["verdict"], "invalidated")

    def test_mm_stopped_early_live(self):
        p = plan(symbol="M&M.NS", mode="swing", entry=3500.0, stop=3400.0, target=3800.0, session_date=None,
                 since="2026-11-23T09:15:00+05:30")
        with mock.patch.dict(os.environ, _env("2026-11-23 15:00")):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            r = livecheck.check("M&M.NS", p)
        self.assertEqual(r["symbol"], "M&M.NS")
        self.assertEqual(r["verdict"], "no_live_data")
        self.assertEqual(r["as_of"], "2026-11-23T14:30:00+05:30")
        self.assertEqual(r["quote"]["symbol"], "M&M.NS")


class CheckManyTest(unittest.TestCase):
    def test_budget_bad_items_and_order(self):
        def slow(p, now, *a):
            if p["symbol"] == "SLOWCO.NS":
                _time.sleep(1.5)
            return {"symbol": p["symbol"], "verdict": "neutral"}

        seen = []
        items = [plan(symbol="FASTCO.NS"), plan(symbol="SLOWCO.NS"), {"symbol": "BADCO.NS", "mode": "swing"},
                 ("OKCO.NS", plan(symbol="OKCO.NS"))]
        with mock.patch.object(livecheck, "_check", side_effect=slow):
            t0 = _time.monotonic()
            out = livecheck.check_many(items, now=at(11, 0), workers=4, budget_s=0.5,
                                       progress=lambda d, t, s: seen.append((d, t, s)))
            took = _time.monotonic() - t0
        self.assertLess(took, 1.4)
        self.assertEqual(list(out), ["FASTCO.NS", "SLOWCO.NS", "BADCO.NS", "OKCO.NS"])
        self.assertEqual(out["FASTCO.NS"]["verdict"], "neutral")
        self.assertEqual(out["SLOWCO.NS"]["verdict"], "no_live_data")
        self.assertIn("did not arrive within 0.5 s", out["SLOWCO.NS"]["reason"])
        self.assertEqual(out["BADCO.NS"]["verdict"], "no_live_data")
        self.assertIn("could not be checked", out["BADCO.NS"]["reason"])
        self.assertEqual(out["BADCO.NS"]["disclaimer"], DISCLAIMER)
        self.assertEqual(sorted(s for _d, _t, s in seen), ["FASTCO.NS", "OKCO.NS", "SLOWCO.NS"])
        self.assertEqual(max(d for d, _t, _s in seen), 4)

    def test_items_carry_series_and_summary(self):
        p = plan(entry=104.0, target=125.0)
        with mock.patch.object(data, "get_series", side_effect=AssertionError("no fetch expected")), \
                mock.patch.object(data, "quote", side_effect=AssertionError("no fetch expected")):
            out = livecheck.check_many([{"symbol": "TESTCO.NS", "plan": p, "bars": make_m5("TESTCO.NS", UP),
                                         "daily": make_daily("TESTCO.NS"), "quote": False}], now=at(11, 0))
        r = out["TESTCO.NS"]
        self.assertEqual(r["verdict"], "confirmed", r["reasons"])
        sm = livecheck.summary(r)
        for k in ("verdict", "reason", "score", "signals", "session_state", "as_of", "provider", "delayed",
                  "stale_minutes", "badge", "note", "levels", "last_price"):
            self.assertIn(k, sm)
        self.assertEqual(sm["badge"]["label"], "Live: confirmed")
        json.dumps(sm)

    def test_never_raises(self):
        with mock.patch.object(livecheck, "_check", side_effect=RuntimeError("boom")):
            out = livecheck.check_many([plan()], now=at(11, 0))
        self.assertEqual(out["TESTCO.NS"]["verdict"], "no_live_data")
        self.assertIn("boom", out["TESTCO.NS"]["reason"])
        self.assertIsInstance(livecheck.check_many(None), dict)
        self.assertIsInstance(livecheck.check_many([object()]), dict)


if __name__ == "__main__":
    unittest.main()
