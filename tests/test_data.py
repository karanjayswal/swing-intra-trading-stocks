"""nsetrader.data: Series, provider normalization (Moneycontrol, Yahoo, NSE bhavcopy), fixtures,
fallback and circuit breaker, cache freshness, get_many, quote, index_series, corporate events.

Offline: provider answers come from tests/fixtures/data (raw captures) through a fake network, and
tests/fixtures/market (Series fixtures). Live checks need NSETRADER_LIVE=1.
"""

import collections
import datetime
import gzip
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import date
from unittest import mock

from nsetrader import PROJECT_ROOT, data, market, net

RAW = os.path.join(PROJECT_ROOT, "tests", "fixtures", "data")
MARKET = os.path.join(PROJECT_ROOT, "tests", "fixtures", "market")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"


def raw(name, mode="rb"):
    with open(os.path.join(RAW, name), mode) as fh:
        return fh.read()


def hhmm(s, i):
    return s.ist(i).strftime("%H:%M")


class FakeNet:
    """Patches net.fetch / net.fetch_json; routes are (substring, bytes | str | callable | Exception)."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls = []
        self.lock = threading.Lock()

    def fetch(self, url, **kw):
        with self.lock:
            self.calls.append(url)
        for sub, val in self.routes:
            if sub in url:
                if isinstance(val, Exception):
                    raise val
                if callable(val):
                    val = val(url)
                return val if isinstance(val, bytes) else val.encode("utf-8")
        raise net.NetError("HTTP 404 from fake", status=404, url=url, host="fake")

    def fetch_json(self, url, **kw):
        return json.loads(self.fetch(url, **kw).decode("utf-8"))

    def __enter__(self):
        self._p = [mock.patch.object(net, "fetch", self.fetch), mock.patch.object(net, "fetch_json", self.fetch_json)]
        for p in self._p:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self._p:
            p.stop()


class NoNetwork(FakeNet):
    def __init__(self):
        super().__init__([])

    def fetch(self, url, **kw):
        raise AssertionError("unexpected network call: %s" % url)


class DataCase(unittest.TestCase):
    """Fresh cache dir, no NSETRADER_* settings, clean breaker/bhavcopy state."""

    env_extra = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if not k.startswith("NSETRADER_")}
        env["NSETRADER_CACHE"] = self.tmp
        env.update(self.env_extra)
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        self.reset()

    def tearDown(self):
        self.env.stop()
        self.reset()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reset(self):
        data.reset_breakers(memory_only=True)
        data._BHAV_MEM.clear()
        del data._BHAV_ORDER[:]
        data._IDX_MEM.clear()
        net.clear_cooldowns()
        market.reload_holidays()

    def now(self, s):
        os.environ["NSETRADER_NOW"] = s


def make_series(days=("2026-11-19", "2026-11-20", "2026-11-23"), interval="1d"):
    s = data.Series("TCS.NS", interval, "moneycontrol", adjusted=True, fetched_at=1, last_bar_complete=False)
    for k, d in enumerate(days):
        s.t.append(data._daily_stamp(date.fromisoformat(d)))
        s.o.append(100.0 + k)
        s.h.append(102.0 + k)
        s.l.append(99.0 + k)
        s.c.append(101.0 + k)
        s.v.append(1000 * (k + 1))
    return s


def make_intraday(day, until="15:25", interval="5m", symbol="TCS.NS"):
    """One session of flat intraday bars from 09:15 to the bar starting at `until` (IST)."""
    s = data.Series(symbol, interval, "moneycontrol", adjusted=True, fetched_at=1)
    d = date.fromisoformat(day)
    t = int(market.session_open(d).timestamp())
    last = int(datetime.datetime.combine(d, datetime.time.fromisoformat(until), market.IST).timestamp())
    while t <= last:
        s.t.append(t)
        s.o.append(100.0)
        s.h.append(101.0)
        s.l.append(99.0)
        s.c.append(100.5)
        s.v.append(1000)
        t += data.INTERVALS[interval]
    return s


class TestSeries(unittest.TestCase):
    def test_round_trip(self):
        s = make_series()
        d = s.to_dict()
        self.assertEqual(set(d), {"symbol", "interval", "provider", "t", "o", "h", "l", "c", "v", "adjusted",
                                  "fetched_at", "last_bar_complete", "notes"})
        back = data.Series.from_dict(json.loads(json.dumps(d)))
        self.assertEqual(back, s)
        legacy = {k: v for k, v in d.items() if k not in ("notes", "v", "fetched_at")}
        self.assertEqual(len(data.Series.from_dict(legacy)), 3)

    def test_helpers(self):
        s = make_series()
        self.assertEqual(len(s), 3)
        self.assertEqual(s.date(0), date(2026, 11, 19))
        self.assertEqual(s.ist(0).strftime("%H:%M %z"), "09:15 +0530")
        self.assertEqual(s.sessions(), [date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23)])
        self.assertEqual(len(s.session("2026-11-20")), 1)
        self.assertEqual(s.bar_end(0), int(market.session_close(date(2026, 11, 19)).timestamp()))
        self.assertEqual(s.tail(2).t, s.t[1:])
        self.assertFalse(s.tail(2).last_bar_complete)      # still ends on the forming bar
        self.assertTrue(s.upto(0).last_bar_complete)       # an earlier cut is complete
        self.assertEqual(len(s.upto(-1)), 3)
        self.assertEqual(s.slice(1, 2).c, [102.0])
        self.assertEqual(s.bars()[0], {"t": s.t[0], "o": 100.0, "h": 102.0, "l": 99.0, "c": 101.0, "v": 1000})
        self.assertEqual(len(s.tail(0)), 0)

    def test_from_dict_validation(self):
        with self.assertRaises(ValueError):
            data.Series.from_dict({"symbol": "X.NS", "interval": "1d", "t": [1], "o": [1]})
        d = make_series().to_dict()
        d["c"] = d["c"][:2]
        with self.assertRaises(ValueError):
            data.Series.from_dict(d)
        d = make_series().to_dict()
        d["interval"] = "7m"
        with self.assertRaises(ValueError):
            data.Series.from_dict(d)

    def test_intervals(self):
        self.assertEqual(data.normalize_interval("1D"), "1d")
        self.assertEqual(data.normalize_interval("1h"), "60m")
        self.assertEqual(data.normalize_interval("5"), "5m")
        with self.assertRaises(ValueError):
            data.normalize_interval("2m")


class TestMoneycontrol(DataCase):
    def test_5m_bar_start_and_session_filter(self):
        self.now("2026-11-23 16:00")
        j = json.loads(raw("mc_RELIANCE_5_20261119-23.json"))
        stamps = [market.to_ist(t) for t in j["t"]]
        closing = [x for x in stamps if x.time() >= market.CLOSE]
        self.assertTrue(closing)                           # the raw answer has 15:30 bars
        self.assertTrue(any(v < 0 for v in j["v"]))        # and negative volumes
        with FakeNet([("resolution=5&", raw("mc_RELIANCE_5_20261119-23.json"))]) as fake:
            s = data.get_series("RELIANCE.NS", "5m", 10, providers=["moneycontrol"], use_cache=False)
            short = data.get_series("RELIANCE.NS", "5m", 5, providers=["moneycontrol"], use_cache=False)
        url = fake.calls[0]
        self.assertIn("indianMarket/stock/history?symbol=RELIANCE&resolution=5&", url)
        self.assertIn("&to=%d&" % int(market.parse_now("2026-11-23 16:00").timestamp()), url)
        self.assertIn("currencyCode=INR", url)
        self.assertEqual((s.provider, s.interval, s.adjusted), ("moneycontrol", "5m", True))
        # RELIANCE has derivatives: in the closing-auction era continuous bars end before 15:15
        kept = [x for x in stamps if market.OPEN <= x.time() < market.CAS_CUTOFF]
        self.assertEqual(len(s), len(kept))
        self.assertTrue(any(market.CAS_CUTOFF <= x.time() < market.CLOSE for x in stamps))
        for i in range(len(s)):
            self.assertTrue(market.OPEN <= s.ist(i).time() < market.CAS_CUTOFF)
            self.assertGreaterEqual(s.v[i], 0)
        self.assertTrue(any("closing-auction placeholder" in n for n in s.notes))
        self.assertEqual(s.sessions(), [date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23)])
        for d in s.sessions()[1:]:      # 18 Nov is the tail end of the countback window
            self.assertEqual(hhmm(s.session(d), 0), "09:15")
            self.assertEqual(hhmm(s.session(d), len(s.session(d)) - 1), "15:10")
        self.assertTrue(s.last_bar_complete)
        raw_neg = [market.to_ist(t) for t, v in zip(j["t"], j["v"]) if v < 0]
        self.assertTrue(all(x.time() >= market.CAS_CUTOFF for x in raw_neg))   # negatives were placeholders
        # lookback 5 calendar days from 23 Nov keeps 19 Nov onwards
        self.assertEqual(short.sessions(), [date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23)])

    def test_1m_drops_closing_bar(self):
        self.now("2026-11-23 16:00")
        j = json.loads(raw("mc_TCS_1_20261123.json"))
        self.assertEqual(market.to_ist(j["t"][-1]).strftime("%H:%M"), "15:31")
        with FakeNet([("resolution=1&", raw("mc_TCS_1_20261123.json"))]):
            s = data.get_series("TCS", "1m", 1, providers=["moneycontrol"], use_cache=False)
        self.assertEqual(hhmm(s, 0), "09:15")
        self.assertEqual(hhmm(s, len(s) - 1), "15:14")       # 15:15-15:29 are auction placeholders
        self.assertEqual(len(s), sum(1 for t in j["t"] if market.to_ist(t).time() < market.CAS_CUTOFF))

    def test_60m_built_from_15m(self):
        self.now("2026-11-23 16:00")
        with FakeNet([("resolution=15&", raw("mc_RELIANCE_15_20261120-23.json"))]) as fake:
            h = data.get_series("RELIANCE.NS", "60m", 3, providers=["moneycontrol"], use_cache=False)
            q = data.get_series("RELIANCE.NS", "15m", 3, providers=["moneycontrol"], use_cache=False)
        self.assertTrue(all("resolution=15&" in u for u in fake.calls))
        allowed = {"09:15", "10:15", "11:15", "12:15", "13:15", "14:15"}   # no 15:15 bucket in the CAS era
        self.assertEqual({hhmm(h, i) for i in range(len(h))}, allowed)
        day = h.session("2026-11-23")
        fine = q.session("2026-11-23")
        first4 = [i for i in range(len(fine)) if hhmm(fine, i) in ("09:15", "09:30", "09:45", "10:00")]
        self.assertEqual(day.o[0], fine.o[first4[0]])
        self.assertEqual(day.h[0], max(fine.h[i] for i in first4))
        self.assertEqual(day.l[0], min(fine.l[i] for i in first4))
        self.assertEqual(day.c[0], fine.c[first4[-1]])
        self.assertEqual(day.v[0], sum(fine.v[i] for i in first4))
        self.assertTrue(h.last_bar_complete)

    def test_daily_restamped_and_special_sessions_dropped(self):
        self.now("2026-02-06 16:00")
        j = json.loads(raw("mc_RELIANCE_1D_20260127-0206.json"))
        self.assertEqual(market.to_ist(j["t"][0]).strftime("%H:%M"), "05:30")
        self.assertIn(date(2026, 2, 1), [market.to_ist(t).date() for t in j["t"]])
        with FakeNet([("resolution=1D&", raw("mc_RELIANCE_1D_20260127-0206.json"))]):
            s = data.get_series("RELIANCE.NS", "1d", 15, providers=["moneycontrol"], use_cache=False)
        self.assertTrue(all(hhmm(s, i) == "09:15" for i in range(len(s))))
        self.assertNotIn(date(2026, 2, 1), s.sessions())
        self.assertTrue(any("2026-02-01 Sun" in n for n in s.notes))
        self.assertEqual(len(s), len(j["t"]) - 1)

    def test_split_adjusted(self):
        self.now("2026-01-16 16:00")
        with FakeNet([("resolution=1D&", raw("mc_KOTAKBANK_1D_202601.json")),
                      ("resolution=5&", raw("mc_KOTAKBANK_5_20260112-14.json"))]):
            d = data.get_series("KOTAKBANK.NS", "1d", 10, providers=["moneycontrol"], use_cache=False)
            m = data.get_series("KOTAKBANK.NS", "5m", 5, providers=["moneycontrol"], use_cache=False)
        pre = d.session("2026-01-12")
        self.assertLess(pre.c[0], 500)   # raw bhavcopy close that day was 2133.30 (5:1 split ex 14-Jan)
        # before the closing auction (3 Aug 2026) a full session runs to the 15:25 bar
        self.assertEqual(hhmm(m.session("2026-01-12"), len(m.session("2026-01-12")) - 1), "15:25")
        self.assertEqual(len(m.session("2026-01-13")), 75)
        self.assertLess(max(m.session("2026-01-12").h), 500)
        self.assertTrue(d.adjusted and m.adjusted)
        self.assertEqual(round(pre.c[0], 2), pre.c[0])     # float noise rounded away

    def test_latest_session_patched_from_bhavcopy(self):
        self.now("2026-11-24 01:00")
        routes = [("resolution=1D&", raw("mc_RELIANCE_1D_latest_20261124.json")),
                  ("sec_bhavdata_full_23112026", raw("sec_bhavdata_full_23112026_sample.csv"))]
        with FakeNet(routes):
            s = data.get_series("RELIANCE.NS", "1d", 10, providers=["moneycontrol"], use_cache=False)
        self.assertEqual(s.date(len(s) - 1), date(2026, 11, 23))
        self.assertEqual((s.o[-1], s.h[-1], s.l[-1], s.c[-1], s.v[-1]), (1381.0, 1390.0, 1346.9, 1351.0, 15392522))
        self.assertEqual(s.c[-2], 1377.5)
        self.assertTrue(s.last_bar_complete)
        self.assertTrue(any("2026-11-23 added from NSE bhavcopy" in n for n in s.notes))

    def test_patch_refused_on_mismatched_previous_close(self):
        self.now("2026-11-24 01:00")
        csv_text = raw("sec_bhavdata_full_23112026_sample.csv", "r").replace("RELIANCE, EQ, 23-Nov-2026, 1377.50",
                                                                             "RELIANCE, EQ, 23-Nov-2026, 2755.00")
        with FakeNet([("resolution=1D&", raw("mc_RELIANCE_1D_latest_20261124.json")),
                      ("sec_bhavdata_full_23112026", csv_text)]):
            s = data.get_series("RELIANCE.NS", "1d", 10, providers=["moneycontrol"], use_cache=False)
        self.assertEqual(s.date(len(s) - 1), date(2026, 11, 20))
        self.assertTrue(any("not patched" in n for n in s.notes))

    def test_special_symbol_encoding(self):
        self.now("2026-11-24 01:00")
        with FakeNet([("resolution=1D&", raw("mc_RELIANCE_1D_latest_20261124.json"))]) as fake:
            data.get_series("M&M.NS", "1d", 5, providers=["moneycontrol"], use_cache=False)
            data.get_series("BAJAJ-AUTO.NS", "1d", 5, providers=["moneycontrol"], use_cache=False)
        self.assertIn("symbol=M%26M&", fake.calls[0])
        self.assertTrue(any("symbol=BAJAJ-AUTO&" in u for u in fake.calls))

    def test_wrong_symbol(self):
        self.now("2026-11-24 01:00")
        with FakeNet([("moneycontrol", raw("mc_wrong_symbol.json"))]):
            with self.assertRaises(data.DataError) as cm:
                data.get_series("NOTASYMBOL", "1d", 5, providers=["moneycontrol"], use_cache=False)
        self.assertIn("moneycontrol: Moneycontrol: Invalid request.Wrong symbol", str(cm.exception))
        self.assertEqual(data.provider_health()["moneycontrol"], "ok")   # it answered


class TestClosingAuction(DataCase):
    def bars(self, sym, closes_after):
        """A 23-Nov-2026 session 15:00..15:25 with the given closes for the 15:15/15:20/15:25 bars."""
        s = data.Series(sym, "5m", "moneycontrol")
        base = int(market.parse_now("2026-11-23 15:00").timestamp())
        closes = [100.0, 100.5, 101.0] + list(closes_after)
        for k, c in enumerate(closes):
            s.t.append(base + 300 * k)
            s.o.append(c)
            s.h.append(c)
            s.l.append(c)
            s.c.append(c)
            s.v.append(10)
        return s

    def test_rules(self):
        now = market.parse_now("2026-11-23 16:00")
        fo = data._finish(self.bars("TCS.NS", [101.0, 101.2, 101.4]), now, 5)
        self.assertEqual([hhmm(fo, i) for i in range(len(fo))], ["15:00", "15:05", "15:10"])
        other = data._finish(self.bars("IRCTC.NS", [101.0, 101.2, 101.4]), now, 5)   # not F&O, real trades
        self.assertEqual(len(other), 6)
        flat = data._finish(self.bars("IRCTC.NS", [101.0, 101.0, 101.0]), now, 5)   # placeholder signature
        self.assertEqual(len(flat), 3)
        idx = data._finish(self.bars("NIFTY 50", [101.0, 101.2, 101.4]), now, 5)
        self.assertEqual(len(idx), 3)
        s = self.bars("TCS.NS", [101.0, 101.2, 101.4])
        s.t = [t + 14 * 86400 for t in s.t]            # Mon 7-Dec-2026: continuous to 15:30 again
        later = data._finish(s, market.parse_now("2026-12-07 16:00"), 5)
        self.assertEqual(len(later), 6)


class TestYahoo(DataCase):
    def test_parse_and_encode(self):
        self.now("2026-11-24 10:00")
        with FakeNet([("finance.yahoo.com", raw("yahoo_chart_RELIANCE_1d_synthetic.json"))]) as fake:
            s = data.get_series("RELIANCE.NS", "1d", 10, providers=["yahoo"], use_cache=False)
            data.get_series("M&M.NS", "1d", 10, providers=["yahoo"], use_cache=False)
            idx = data.index_series("NIFTY 50", "1d", 10, providers=["yahoo"], use_cache=False)
        self.assertIn("/v8/finance/chart/RELIANCE.NS?", fake.calls[0])
        self.assertIn("interval=1d", fake.calls[0])
        self.assertIn("/chart/M%26M.NS?", fake.calls[1])
        self.assertIn("/chart/%5ENSEI?", fake.calls[2])
        self.assertEqual((s.provider, s.adjusted, len(s)), ("yahoo", True, 3))
        self.assertTrue(all(hhmm(s, i) == "09:15" for i in range(3)))
        self.assertEqual(s.l[1], 1369.0)                   # null low -> min(open, close)
        self.assertEqual(idx.symbol, "NIFTY 50")


class TestFallbackAndBreaker(DataCase):
    def setUp(self):
        super().setUp()
        self.calls = collections.Counter()

        def yahoo(sym, iv, lb, now):
            self.calls["yahoo"] += 1
            raise net.RateLimited("HTTP 429 (rate limited) from query1.finance.yahoo.com", host="query1.finance.yahoo.com")

        def mc(sym, iv, lb, now):
            self.calls["moneycontrol"] += 1
            s = make_series()
            s.symbol = sym
            return s

        self.patch = mock.patch.dict(data.PROVIDERS, {"yahoo": yahoo, "moneycontrol": mc})
        self.patch.start()
        os.environ["NSETRADER_PROVIDERS"] = "yahoo,moneycontrol"

    def tearDown(self):
        self.patch.stop()
        super().tearDown()

    def test_429_trips_breaker_for_15_minutes(self):
        s = data.get_series("TCS.NS", "1d", 30, use_cache=False)
        self.assertEqual(s.provider, "moneycontrol")
        self.assertTrue(s.notes[0].startswith("yahoo: HTTP 429"))
        self.assertEqual(self.calls["yahoo"], 1)
        s = data.get_series("INFY.NS", "1d", 30, use_cache=False)
        self.assertEqual(self.calls["yahoo"], 1)
        self.assertIn("skipped: rate limited", s.notes[0])
        self.assertEqual(data.provider_health()["yahoo"], "rate_limited")
        until = data._breaker_until("yahoo")
        self.assertAlmostEqual(until - time.time(), 900, delta=5)
        self.assertIsNotNone(data.provider_details()["yahoo"]["skip_until"])

    def test_breaker_shared_by_threads_and_processes(self):
        data.get_series("TCS.NS", "1d", 30, use_cache=False)
        res = data.get_many(["SBIN", "ITC", "LT", "INFY", "WIPRO", "HCLTECH", "ONGC", "NTPC"], "1d", 30,
                            workers=6, use_cache=False)
        self.assertTrue(all(isinstance(v, data.Series) for v in res.values()))
        self.assertEqual(self.calls["yahoo"], 1)
        # a later process reads the breaker from .cache/provider_state.json
        data._STATE.update(loaded=False, breakers={}, health={})
        self.assertIsNotNone(data._breaker_until("yahoo"))
        self.assertEqual(data.provider_health()["yahoo"], "rate_limited")

    def test_breaker_expires(self):
        data.get_series("TCS.NS", "1d", 30, use_cache=False)
        data._STATE["breakers"]["yahoo"] = time.time() - 1
        data.get_series("TCS.NS", "1d", 30, use_cache=False)
        self.assertEqual(self.calls["yahoo"], 2)

    def test_data_error_names_every_provider(self):
        def mc_fail(sym, iv, lb, now):
            raise net.NetError("could not reach priceapi.moneycontrol.com: timed out")

        def bhav_fail(sym, iv, lb, now):
            raise data.NoData("TCS is not in the NSE bhavcopy for those dates")

        with mock.patch.dict(data.PROVIDERS, {"moneycontrol": mc_fail, "nse-bhavcopy": bhav_fail}):
            with self.assertRaises(data.DataError) as cm:
                data.get_series("TCS.NS", "1d", 30, use_cache=False)
        e = cm.exception
        self.assertEqual([a[0] for a in e.attempts], ["yahoo", "moneycontrol", "nse-bhavcopy"])
        msg = str(e)
        self.assertIn("yahoo: HTTP 429", msg)
        self.assertIn("moneycontrol: could not reach", msg)
        self.assertIn("nse-bhavcopy: TCS is not in the NSE bhavcopy", msg)
        self.assertEqual(data.provider_health()["moneycontrol"], "error")

    def test_provider_lists(self):
        self.assertEqual(data._provider_list("1d", None), ["yahoo", "moneycontrol", "nse-bhavcopy"])
        self.assertEqual(data._provider_list("5m", None), ["yahoo", "moneycontrol"])
        self.assertEqual(data._provider_list("1d", ["moneycontrol"]), ["moneycontrol"])
        self.assertEqual(data._provider_list("1d", "moneycontrol, nse-bhavcopy"), ["moneycontrol", "nse-bhavcopy"])
        del os.environ["NSETRADER_PROVIDERS"]
        # the default changed 2026-12-01: Moneycontrol only; Yahoo only when asked for by name
        self.assertEqual(data._provider_list("5m", None), ["moneycontrol"])
        self.assertEqual(data._provider_list("1d", None), ["moneycontrol", "nse-bhavcopy"])
        self.assertEqual(data._provider_list("5m", ["yahoo", "moneycontrol"]), ["yahoo", "moneycontrol"])
        os.environ["NSETRADER_FIXTURES"] = MARKET
        self.assertEqual(data._provider_list("1d", None), ["fixture"])
        with self.assertRaises(ValueError):
            data._provider_list("1d", ["bloomberg"])


TODAY = os.path.join(PROJECT_ROOT, "tests", "fixtures", "today")


def today_raw(name):
    with open(os.path.join(TODAY, name), "rb") as fh:
        return fh.read()


class TestTodayBar(DataCase):
    """Today's daily bar when Moneycontrol's 1D series lags (captures of Tue 1-Dec-2026 at 17:38 IST:
    the 1D series cut at 30-Nov, and the session's 1-minute bars with the closing-price bars)."""

    def routes(self, code="RELIANCE", daily=None):
        return [("symbol=%s&resolution=1D&" % code, daily or today_raw("mc_RELIANCE_1D_to_20261130.json")),
                ("symbol=RELIANCE&resolution=1&", today_raw("mc_RELIANCE_1_20261201.json")),
                ("symbol=M%26M&resolution=1&", today_raw("mc_M&M_1_20261201.json"))]

    def daily(self, sym="RELIANCE.NS", code="RELIANCE", daily=None):
        with FakeNet(self.routes(code, daily)) as fake:
            s = data.get_series(sym, "1d", 20, providers=["moneycontrol"], use_cache=False)
        return s, fake

    def test_forming_bar_during_the_session(self):
        self.now("2026-12-01 11:02")
        s, fake = self.daily()
        self.assertTrue(any("resolution=1&" in u for u in fake.calls))
        self.assertEqual(s.date(len(s) - 1), date(2026, 12, 1))
        self.assertEqual(s.date(len(s) - 2), date(2026, 11, 30))
        self.assertEqual(hhmm(s, len(s) - 1), "09:15")
        self.assertEqual((s.o[-1], s.h[-1], s.l[-1], s.c[-1], s.v[-1]), (1378.1, 1388.0, 1375.2, 1375.4, 3577957))
        self.assertFalse(s.last_bar_complete)
        self.assertTrue(any("still forming, as of 11:02 IST" in n for n in s.notes), s.notes)

    def test_after_the_close_with_the_official_close(self):
        self.now("2026-12-01 17:05")
        s, _f = self.daily()
        self.assertEqual(s.date(len(s) - 1), date(2026, 12, 1))
        # 1-Dec bhavcopy: 1378.00 / 1388.00 / 1367.70 / 1369.10, 20,591,561 shares
        self.assertEqual((s.h[-1], s.c[-1]), (1388.0, 1369.1))
        self.assertEqual(s.v[-1], 19251750)                 # continuous trading only (CAS stock)
        self.assertTrue(s.last_bar_complete)
        note = [n for n in s.notes if n.startswith("today's daily bar")][0]
        self.assertIn("the official close 1369.10", note)
        self.assertIn("volume leaves out the closing auction", note)

    def test_closing_price_not_out_yet_is_incomplete(self):
        self.now("2026-12-01 15:40")                       # M&M's closing-price bar is stamped 15:59
        s, _f = self.daily("M&M.NS", "M%26M")
        self.assertEqual((s.date(len(s) - 1), s.c[-1]), (date(2026, 12, 1), 3409.0))
        self.assertFalse(s.last_bar_complete)
        self.assertTrue(any("official close is not out yet" in n for n in s.notes))
        self.now("2026-12-01 17:05")
        s, _f = self.daily("M&M.NS", "M%26M")
        self.assertEqual(s.c[-1], 3422.0)                  # = the bhavcopy close (auction price)
        self.assertTrue(s.last_bar_complete)

    def test_not_built_when_not_needed(self):
        self.now("2026-12-01 09:10")                       # before the open
        s, fake = self.daily()
        self.assertEqual(s.date(len(s) - 1), date(2026, 11, 30))
        self.assertFalse(any("resolution=1&" in u for u in fake.calls))
        self.now("2026-11-30 17:05")                       # the 1D series already has the session
        s, fake = self.daily()
        self.assertFalse(any("resolution=1&" in u for u in fake.calls))
        self.assertFalse(any(n.startswith("today's daily bar") for n in s.notes))

    def test_gap_before_today_is_not_bridged(self):
        self.now("2026-12-01 11:02")
        j = json.loads(today_raw("mc_RELIANCE_1D_to_20261130.json"))
        cut = {k: (v[:-1] if isinstance(v, list) else v) for k, v in j.items()}   # stops at 27-Nov
        s, fake = self.daily(daily=json.dumps(cut).encode())
        self.assertEqual(s.date(len(s) - 1), date(2026, 11, 27))
        self.assertTrue(any("before the previous session" in n for n in s.notes))
        self.assertFalse(any("resolution=1&" in u for u in fake.calls))

    def test_recent_interior_gap_is_filled_from_nse(self):
        # Moneycontrol's NIFTY 50 1D series on 1-Dec-2026 skipped 26, 27 and 30 Nov; here a stock skips 26 Nov
        self.now("2026-11-30 17:05")
        j = json.loads(today_raw("mc_RELIANCE_1D_to_20261130.json"))
        k = [i for i, t in enumerate(j["t"]) if market.to_ist(t).date() == date(2026, 11, 26)][0]
        prev_close, real = j["c"][k - 1], {key: j[key][k] for key in ("o", "h", "l", "c", "v")}
        holed = {key: (v[:k] + v[k + 1:] if isinstance(v, list) else v) for key, v in j.items()}
        rows = {date(2026, 11, 26): {"RELIANCE": {"open": real["o"], "high": real["h"], "low": real["l"],
                                                  "close": real["c"], "prev_close": prev_close, "volume": real["v"]}}}
        with mock.patch.object(data, "_bhav_day", lambda d: rows.get(d)):
            s, _f = self.daily(daily=json.dumps(holed).encode())
        i = s.sessions().index(date(2026, 11, 26))
        self.assertEqual((s.o[i], s.c[i], s.v[i]), (real["o"], real["c"], real["v"]))
        self.assertEqual(hhmm(s, i), "09:15")
        self.assertTrue(any("2026-11-26 missing inside moneycontrol's daily series; filled from the NSE bhavcopy" in n
                            for n in s.notes), s.notes)
        # a previous close that does not match (corporate action) is not used
        rows[date(2026, 11, 26)]["RELIANCE"]["prev_close"] = prev_close * 2
        with mock.patch.object(data, "_bhav_day", lambda d: rows.get(d)):
            s, _f = self.daily(daily=json.dumps(holed).encode())
        self.assertNotIn(date(2026, 11, 26), s.sessions())
        self.assertTrue(any("not filled: 2026-11-26" in n for n in s.notes))

    def test_cache_keeps_an_incomplete_bar_incomplete(self):
        self.now("2026-12-01 15:40")
        with FakeNet(self.routes("M%26M")) as fake:
            a = data.get_series("M&M.NS", "1d", 20, providers=["moneycontrol"])
            n = len(fake.calls)
            self.now("2026-12-01 15:45")
            b = data.get_series("M&M.NS", "1d", 20, providers=["moneycontrol"])
            self.assertEqual(len(fake.calls), n)            # cached ...
            self.assertFalse(b.last_bar_complete)           # ... and still incomplete
            self.now("2026-12-01 16:15")                    # re-checked after 30 minutes
            c = data.get_series("M&M.NS", "1d", 20, providers=["moneycontrol"])
            self.assertGreater(len(fake.calls), n)
        self.assertFalse(a.last_bar_complete)
        self.assertTrue(c.last_bar_complete)

    def test_forming_bar_is_refreshed_every_five_minutes(self):
        self.now("2026-12-01 11:02")
        with FakeNet(self.routes()) as fake:
            data.get_series("RELIANCE.NS", "1d", 20, providers=["moneycontrol"])
            n = len(fake.calls)
            self.now("2026-12-01 11:05")
            data.get_series("RELIANCE.NS", "1d", 20, providers=["moneycontrol"])
            self.assertEqual(len(fake.calls), n)
            self.now("2026-12-01 11:08")
            s = data.get_series("RELIANCE.NS", "1d", 20, providers=["moneycontrol"])
            self.assertGreater(len(fake.calls), n)
        self.assertTrue(any("as of 11:08 IST" in x for x in s.notes))


class TestBhavcopy(DataCase):
    def routes(self):
        return [("sec_bhavdata_full_23112026", raw("sec_bhavdata_full_23112026_sample.csv")),
                ("sec_bhavdata_full_20112026", raw("sec_bhavdata_full_20112026_sample.csv"))]

    def test_daily_unadjusted_series(self):
        self.now("2026-11-24 10:00")
        with FakeNet(self.routes()) as fake:
            s = data.get_series("RELIANCE.NS", "1d", 6, providers=["nse-bhavcopy"], use_cache=False)
        self.assertEqual((s.provider, s.adjusted), ("nse-bhavcopy", False))
        self.assertEqual(s.sessions(), [date(2026, 11, 20), date(2026, 11, 23)])
        self.assertEqual(s.c, [1377.5, 1351.0])
        self.assertEqual(hhmm(s, 0), "09:15")
        self.assertTrue(any("sec_bhavdata_full_18112026" in u for u in fake.calls))  # 404 there
        with FakeNet(self.routes()) as fake:
            data.get_series("TCS.NS", "1d", 6, providers=["nse-bhavcopy"], use_cache=False)
        self.assertEqual(fake.calls, [])   # files and 404s remembered
        data._BHAV_MEM.clear()
        with FakeNet(self.routes()) as fake:
            data.get_series("TCS.NS", "1d", 6, providers=["nse-bhavcopy"], use_cache=False)
        self.assertEqual(fake.calls, [])   # read back from .cache/bhavcopy

    def test_daily_only(self):
        self.now("2026-11-24 10:00")
        with FakeNet(self.routes()):
            with self.assertRaises(data.DataError) as cm:
                data.get_series("RELIANCE.NS", "5m", 2, providers=["nse-bhavcopy"], use_cache=False)
        self.assertIn("daily bars only", str(cm.exception))

    def test_parse_and_latest(self):
        rows = data.parse_bhavcopy(raw("sec_bhavdata_full_23112026_sample.csv", "r"))
        self.assertEqual(rows["21STCENMGM"]["series"], "BE")
        self.assertIsNone(rows["21STCENMGM"]["deliv_pct"])
        r = rows["RELIANCE"]
        self.assertEqual((r["open"], r["high"], r["low"], r["close"], r["prev_close"], r["volume"], r["deliv_pct"]),
                         (1381.0, 1390.0, 1346.9, 1351.0, 1377.5, 15392522, 53.91))
        self.assertEqual(r["date"], "2026-11-23")
        self.assertIn("M&M", rows)
        self.now("2026-11-24 10:00")
        with FakeNet(self.routes()):
            latest = data.latest_bhavcopy()
            older = data.latest_bhavcopy(date(2026, 11, 20))
        self.assertEqual(latest["TCS"]["close"], 2460.0)
        for k in ("open", "high", "low", "close", "prev_close", "volume", "turnover_lakhs", "deliv_pct", "date"):
            self.assertIn(k, latest["TCS"])
        self.assertEqual(older["TCS"]["date"], "2026-11-20")


class TestIndex(DataCase):
    def test_moneycontrol_index_patched_from_nse_file(self):
        self.now("2026-11-24 01:00")
        routes = [("index/history?symbol=in%3BNSX&resolution=1D", raw("mc_NSX_1D_latest_20261124.json")),
                  ("ind_close_all_23112026", raw("ind_close_all_23112026_sample.csv"))]
        with FakeNet(routes):
            s = data.index_series("NIFTY 50", "1d", 10, providers=["moneycontrol"], use_cache=False)
        self.assertEqual((s.symbol, s.provider, s.adjusted), ("NIFTY 50", "moneycontrol", True))
        self.assertEqual(s.date(len(s) - 1), date(2026, 11, 23))
        self.assertEqual(s.c[-1], 25349.65)
        self.assertEqual(s.c[-2], 25800.6)
        self.assertTrue(any("NSE daily index file" in n for n in s.notes))

    def test_archive_fallback_and_none(self):
        self.now("2026-11-24 01:00")
        with FakeNet([("ind_close_all_23112026", raw("ind_close_all_23112026_sample.csv"))]):
            s = data.index_series("nifty 500", "1d", 3, providers=["nse-bhavcopy"], use_cache=False)
            self.assertIsNone(data.index_series("NIFTY 50", "5m", 3, providers=["nse-bhavcopy"], use_cache=False))
        self.assertEqual((s.symbol, s.provider, s.c[-1]), ("NIFTY 500", "nse-bhavcopy", 23748.15))
        with FakeNet([]):
            self.assertIsNone(data.index_series("NIFTY 50", "1d", 5, providers=["moneycontrol"], use_cache=False))


class TestFixtures(DataCase):
    env_extra = {"NSETRADER_FIXTURES": MARKET, "NSETRADER_NOW": "2026-11-24 10:00"}

    def test_daily_fixture_offline(self):
        with NoNetwork():
            s = data.get_series("RELIANCE.NS", "1d", 730)
            idx = data.index_series("NIFTY 50", "1d", 400)
        self.assertEqual(s.provider, "fixture")
        self.assertEqual(s.date(len(s) - 1), date(2026, 11, 23))
        self.assertGreater(len(s), 480)
        self.assertTrue(s.adjusted and s.last_bar_complete)
        self.assertEqual(idx.symbol, "NIFTY 50")
        self.assertEqual(idx.c[-1], 25349.65)
        self.assertEqual(data.provider_health()["fixture"], "ok")

    def test_muhurat_2025_is_dropped(self):
        # 2025 is a known holiday year now: the one-hour Diwali Muhurat session of Tue 21-Oct-2025 (TCS volume
        # 310,644 vs about 3 million) is not kept as a full daily bar
        with NoNetwork():
            s = data.get_series("TCS.NS", "1d", 800)
        days = [s.date(i) for i in range(len(s))]
        self.assertNotIn(date(2025, 10, 21), days)
        self.assertIn(date(2025, 10, 20), days)
        self.assertIn(date(2025, 10, 23), days)
        self.assertNotIn(date(2025, 12, 25), days)
        self.assertTrue(any("2025-10-21 Tue Diwali Laxmi Pujan" in n for n in s.notes), s.notes)

    def test_every_nifty50_daily_and_15_intraday(self):
        from nsetrader import symbols
        with NoNetwork():
            res = data.get_many([r["symbol"] for r in symbols.universe("nifty50")], "1d", 730)
        self.assertEqual(sum(isinstance(v, data.Series) for v in res.values()), 50)
        names = [f for f in os.listdir(MARKET) if f.endswith("_5m.json.gz")]
        self.assertEqual(len(names), 16)   # 15 stocks + NIFTY 50

    def test_as_of_now_no_look_ahead(self):
        os.environ["NSETRADER_NOW"] = "2026-11-20 11:02"
        with NoNetwork():
            m = data.get_series("TCS.NS", "5m", 30)
            d = data.get_series("TCS.NS", "1d", 30)
        self.assertEqual(m.ist(len(m) - 1).strftime("%Y-%m-%d %H:%M"), "2026-11-20 10:55")
        self.assertEqual(d.date(len(d) - 1), date(2026, 11, 19))   # the 20 Nov bar has not closed
        self.assertTrue(m.last_bar_complete and d.last_bar_complete)
        os.environ["NSETRADER_NOW"] = "2026-11-20 11:00"
        with NoNetwork():
            m = data.get_series("TCS.NS", "5m", 30)
        self.assertEqual(hhmm(m, len(m) - 1), "10:55")

    def test_special_symbols_and_lookback(self):
        with NoNetwork():
            mm = data.get_series("M&M.NS", "5m", 10)
            ba = data.get_series("bajaj-auto", "5m", 10)
        self.assertEqual((mm.symbol, ba.symbol), ("M&M.NS", "BAJAJ-AUTO.NS"))
        for s in (mm, ba):
            first = s.date(0)
            self.assertGreater(first, date(2026, 11, 23) - datetime.timedelta(days=10))
        del os.environ["NSETRADER_NOW"]    # real clock: lookback still counts back from the last bar
        with NoNetwork():
            s = data.get_series("TCS.NS", "1d", 30)
        self.assertGreaterEqual(len(s), 18)

    def test_resample_when_interval_missing(self):
        only = os.path.join(self.tmp, "fx")
        os.makedirs(only)
        shutil.copy(os.path.join(MARKET, "RELIANCE.NS_5m.json.gz"), only)
        os.environ["NSETRADER_FIXTURES"] = only
        with NoNetwork():
            d = data.get_series("RELIANCE.NS", "1d", 30)
            q = data.get_series("RELIANCE.NS", "15m", 5)
            h = data.get_series("RELIANCE.NS", "60m", 5)
            m = data.get_series("RELIANCE.NS", "5m", 5)
        last = m.session("2026-11-23")
        self.assertEqual(d.date(len(d) - 1), date(2026, 11, 23))
        self.assertEqual((d.o[-1], d.h[-1], d.l[-1], d.c[-1], d.v[-1]),
                         (last.o[0], max(last.h), min(last.l), last.c[-1], sum(last.v)))
        self.assertTrue({hhmm(q, i)[-2:] for i in range(len(q))} <= {"15", "30", "45", "00"})
        self.assertEqual(hhmm(h, 0), "09:15")
        self.assertEqual((d.interval, q.interval, h.interval), ("1d", "15m", "60m"))
        os.environ["NSETRADER_NOW"] = "2026-11-23 11:02"
        with NoNetwork():
            d = data.get_series("RELIANCE.NS", "1d", 30)
            h = data.get_series("RELIANCE.NS", "60m", 5)
        self.assertEqual(d.date(len(d) - 1), date(2026, 11, 20))    # 23 Nov not finished
        self.assertEqual(h.ist(len(h) - 1).strftime("%d %H:%M"), "23 09:15")   # 10:15 bucket still open

    def test_alternative_names_and_mismatch(self):
        fx = os.path.join(self.tmp, "fx2")
        os.makedirs(fx)
        with gzip.open(os.path.join(MARKET, "TCS.NS_1d.json.gz"), "rt") as fh:
            doc = json.load(fh)
        with open(os.path.join(fx, "TCS_1d.json"), "w") as fh:
            json.dump(doc, fh)
        with gzip.open(os.path.join(MARKET, "M&M.NS_1d.json.gz"), "rt") as fh:
            mdoc = json.load(fh)
        with open(os.path.join(fx, "M%26M.NS_1d.json"), "w") as fh:
            json.dump(mdoc, fh)
        shutil.copy(os.path.join(MARKET, "TCS.NS_1d.json.gz"), os.path.join(fx, "INFY.NS_1d.json.gz"))
        os.environ["NSETRADER_FIXTURES"] = os.pathsep.join([os.path.join(self.tmp, "nowhere"), fx])
        with NoNetwork():
            tcs = data.get_series("TCS.NS", "1d", 30)           # found as TCS_1d.json (bare code, plain JSON)
            self.assertEqual((tcs.provider, tcs.date(len(tcs) - 1)), ("fixture", date(2026, 11, 23)))
            self.assertGreaterEqual(len(tcs), 18)
            self.assertEqual(data.get_series("M&M.NS", "1d", 30).symbol, "M&M.NS")
            with self.assertRaises(data.DataError) as cm:
                data.get_series("INFY.NS", "1d", 30)
            self.assertIn("holds TCS.NS", str(cm.exception))
            with self.assertRaises(data.DataError) as cm:
                data.get_series("SBIN.NS", "1d", 30)
            self.assertIn("SBIN.NS_1d.json.gz", str(cm.exception))

    def test_write_and_read(self):
        s = make_series()
        self.assertEqual(data.fixture_filename("NIFTY 50", "1D"), "NIFTY_50_1d.json.gz")
        self.assertEqual(data.fixture_filename("M&M.NS", "5m", gz=False), "M&M.NS_5m.json")
        p1 = data.write_fixture(s, os.path.join(self.tmp, "w"))
        with open(p1, "rb") as fh:
            b1 = fh.read()
        p2 = data.write_fixture(s, os.path.join(self.tmp, "w"))
        with open(p2, "rb") as fh:
            self.assertEqual(fh.read(), b1)    # deterministic gzip
        self.assertEqual(data.read_fixture(p1), s)

    def test_quote_from_fixture(self):
        with NoNetwork():
            q = data.quote("TCS.NS")
            q2 = data.quote("ADANIENT.NS")
        self.assertEqual(set(q) - {"notes"}, {"symbol", "price", "prev_close", "change_pct", "time", "provider", "delayed"})
        self.assertEqual((q["symbol"], q["price"], q["prev_close"], q["provider"], q["delayed"]),
                         ("TCS.NS", 2460.0, 2376.2, "fixture", True))
        self.assertEqual(q["change_pct"], 3.53)
        self.assertEqual(q2["time"], "2026-11-23T15:30:00+05:30")


class TestCache(DataCase):
    def routes(self):
        return [("resolution=1D&", raw("mc_RELIANCE_1D_latest_20261124.json")),
                ("sec_bhavdata_full_23112026", raw("sec_bhavdata_full_23112026_sample.csv"))]

    def test_disk_cache_hit_and_bypass(self):
        self.now("2026-11-24 01:00")
        with FakeNet(self.routes()) as fake:
            a = data.get_series("RELIANCE.NS", "1d", 10, providers=["moneycontrol"])
            n = len(fake.calls)
            b = data.get_series("RELIANCE.NS", "1d", 10, providers=["moneycontrol"])
            self.assertEqual(len(fake.calls), n)
            self.assertEqual(a.c, b.c)
            data.get_series("RELIANCE.NS", "1d", 10, providers=["moneycontrol"], use_cache=False)
            self.assertGreater(len(fake.calls), n)
            m = len(fake.calls)
            data.get_series("RELIANCE.NS", "1d", 30, providers=["moneycontrol"])   # longer lookback
            self.assertGreater(len(fake.calls), m)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "series", "1d", "RELIANCE.NS.json.gz")))

    def test_freshness_rules(self):
        s = make_series(("2026-11-20", "2026-11-23"))
        s.last_bar_complete = True                       # stored after the close: the 23-Nov bar is final
        meta = {"as_of": int(market.parse_now("2026-11-23 16:00").timestamp())}
        self.assertTrue(data._fresh(meta, s, market.parse_now("2026-11-23 20:00")))
        # added 2026-12-01: today's daily bar stored incomplete (built before the official close was out)
        # is re-checked every 30 minutes; one forming during the session every 5 minutes
        s.last_bar_complete = False
        self.assertTrue(data._fresh(meta, s, market.parse_now("2026-11-23 16:20")))
        self.assertFalse(data._fresh(meta, s, market.parse_now("2026-11-23 16:31")))
        live = {"as_of": int(market.parse_now("2026-11-23 11:00").timestamp())}
        self.assertTrue(data._fresh(live, s, market.parse_now("2026-11-23 11:04")))
        self.assertFalse(data._fresh(live, s, market.parse_now("2026-11-23 11:06")))
        s.last_bar_complete = True
        self.assertTrue(data._fresh(meta, s, market.parse_now("2026-11-24 22:00")))   # holiday
        self.assertFalse(data._fresh(meta, s, market.parse_now("2026-11-25 09:16")))  # next open passed
        behind = make_series(("2026-11-19", "2026-11-20"))
        self.assertTrue(data._fresh(meta, behind, market.parse_now("2026-11-23 16:20")))
        self.assertFalse(data._fresh(meta, behind, market.parse_now("2026-11-23 16:31")))  # retry every 30 min
        m = make_intraday("2026-11-23")                  # a full session, 09:15 ... 15:25
        meta = {"as_of": int(market.parse_now("2026-11-25 11:00").timestamp())}
        self.assertTrue(data._fresh(meta, m, market.parse_now("2026-11-25 11:00") + datetime.timedelta(seconds=50)))
        self.assertFalse(data._fresh(meta, m, market.parse_now("2026-11-25 11:02")))
        meta = {"as_of": int(market.parse_now("2026-11-23 16:00").timestamp())}
        self.assertTrue(data._fresh(meta, m, market.parse_now("2026-11-24 12:00")))
        self.assertFalse(data._fresh(meta, m, market.parse_now("2026-11-25 09:16")))
        # added 2026-12-04: a copy whose latest session stopped early (GAIL 4-Dec, bars to 13:05) or is
        # missing is re-checked every 30 minutes after the close, so a later fill by the provider is seen
        short = make_intraday("2026-11-23", until="13:05")
        self.assertTrue(data._fresh(meta, short, market.parse_now("2026-11-23 16:29")))
        self.assertFalse(data._fresh(meta, short, market.parse_now("2026-11-23 16:31")))
        old = make_intraday("2026-11-20")                # stored on 23-Nov after the close, 23-Nov missing
        self.assertTrue(data._fresh(meta, old, market.parse_now("2026-11-23 16:20")))
        self.assertFalse(data._fresh(meta, old, market.parse_now("2026-11-23 16:31")))

    def test_session_gaps(self):
        now = market.parse_now("2026-12-04 20:00")
        full = make_intraday("2026-12-04", until="15:10", interval="5m")     # a closing-auction session's last bar
        self.assertEqual(data.session_gaps(full, now), [])
        h60 = data.resample(make_intraday("2026-12-04", until="15:00", interval="15m"), "60m")
        self.assertEqual(h60.ist(len(h60) - 1).strftime("%H:%M"), "14:15")    # ends 15:15: not a gap
        self.assertEqual(data.session_gaps(h60, now), [])
        gail = make_intraday("2026-12-04", until="12:45", interval="15m")
        gaps = data.session_gaps(gail, now)
        self.assertEqual([(g["date"], g["state"], g["last_bar"]) for g in gaps], [("2026-12-04", "closed", "12:45")])
        self.assertEqual(gaps[0]["text"], "Moneycontrol's last 15-minute bar for Fri 4 Dec starts at 12:45 IST; "
                                          "the rest of that session (to 15:30) is missing from its feed.")
        self.assertEqual(data.session_gaps(gail, now, since=gail.t[-1] + 1), [])      # outside the window
        self.assertEqual(data.session_gaps(make_series(), now), [])                    # daily: none
        # during the session: 20 minutes or more behind, or no bars today yet
        self.assertEqual(data.session_gaps(gail, market.parse_now("2026-12-04 13:10")), [])
        b = data.session_gaps(gail, market.parse_now("2026-12-04 14:00"))
        self.assertEqual([(g["state"], g["last_bar"]) for g in b], [("behind", "12:45")])
        self.assertIn("60 minutes before now", b[0]["text"])
        y = make_intraday("2026-12-03", interval="15m")
        self.assertEqual(data.session_gaps(y, market.parse_now("2026-12-04 09:30")), [])
        n = data.session_gaps(y, market.parse_now("2026-12-04 09:40"))
        self.assertEqual([(g["state"], g["last_bar"]) for g in n], [("behind", None)])
        self.assertIn("no 15-minute bars for today (Fri 4 Dec) yet", n[0]["text"])


class TestGetMany(DataCase):
    env_extra = {"NSETRADER_FIXTURES": MARKET, "NSETRADER_NOW": "2026-11-24 10:00"}

    def test_order_errors_and_progress(self):
        seen = []
        main = threading.current_thread()

        def progress(done, total, sym):
            seen.append((done, total, sym, threading.current_thread() is main))

        with NoNetwork():
            res = data.get_many(["reliance", "M&M.NS", "TCS.BO", "NOPE"], "1d", 30, workers=3, progress=progress)
        self.assertEqual(list(res), ["RELIANCE.NS", "M&M.NS", "TCS.BO", "NOPE.NS"])
        self.assertIsInstance(res["RELIANCE.NS"], data.Series)
        self.assertIsInstance(res["TCS.BO"], ValueError)
        self.assertIsInstance(res["NOPE.NS"], data.DataError)
        self.assertEqual(sorted(x[0] for x in seen), [1, 2, 3, 4])
        self.assertTrue(all(x[1] == 4 for x in seen))
        self.assertFalse(any(x[3] for x in seen))     # called from worker threads
        self.assertEqual(data.get_many([], "1d", 30), {})


class TestQuoteMoneycontrol(DataCase):
    def test_closing_bar_and_previous_close(self):
        self.now("2026-11-23 16:00")
        daily = {"s": "ok", "t": [1795132800 - 86400, 1795132800], "o": [2380.0, 2350.0], "h": [2390.0, 2380.0],
                 "l": [2330.0, 2340.0], "c": [2342.7, 2376.2], "v": [1, 1]}
        routes = [("resolution=1&", raw("mc_TCS_1_20261123.json")), ("resolution=1D&", json.dumps(daily)),
                  ("sec_bhavdata_full_23112026", raw("sec_bhavdata_full_23112026_sample.csv"))]
        os.environ["NSETRADER_PROVIDERS"] = "moneycontrol"
        with FakeNet(routes):
            q = data.quote("TCS")
        self.assertEqual((q["price"], q["prev_close"], q["provider"]), (2460.0, 2376.2, "moneycontrol"))
        self.assertEqual(q["time"], "2026-11-23T15:30:00+05:30")


class TestCorporateEvents(DataCase):
    def test_upcoming_only(self):
        self.now("2026-11-24 10:00")
        ca = [{"symbol": "TCS", "exDate": "15-Jan-2027", "recDate": "15-Jan-2027", "subject": "Interim Dividend"},
              {"symbol": "TCS", "exDate": "14-Oct-2026", "recDate": "14-Oct-2026", "subject": "Interim Dividend"}]
        routes = [("event-calendar", raw("nse_event_calendar_TCS.json")), ("corporate-board-meetings", "[]"),
                  ("corporates-corporateActions", json.dumps(ca))]
        with FakeNet(routes) as fake:
            ev = data.corporate_events("TCS.NS")
        self.assertTrue(all("symbol=TCS" in u for u in fake.calls))
        self.assertEqual([(e["date"], e["type"]) for e in ev],
                         [("2027-01-08", "board_meeting"), ("2027-01-15", "corporate_action")])
        self.assertEqual(set(ev[0]), {"date", "type", "purpose", "description", "source"})
        self.assertEqual(data.provider_health()["nse"], "ok")

    def test_failure_is_empty(self):
        self.now("2026-11-24 10:00")
        with FakeNet([("nseindia", net.NetError("HTTP 403 from www.nseindia.com", status=403))]):
            self.assertEqual(data.corporate_events("TCS.NS"), [])
        self.assertEqual(data.corporate_events("TCS.BO"), [])
        with FakeNet([("nseindia", "<html>blocked</html>")]):
            self.assertEqual(data.corporate_events("INFY.NS"), [])


class TestHealth(DataCase):
    def test_shape(self):
        h = data.provider_health()
        self.assertEqual(set(h), {"yahoo", "moneycontrol", "nse-bhavcopy", "nse"})
        self.assertTrue(set(h.values()) <= {"ok", "rate_limited", "error", "unknown"})
        os.environ["NSETRADER_FIXTURES"] = MARKET
        self.assertIn("fixture", data.provider_health())


@unittest.skipUnless(LIVE, "live network checks need NSETRADER_LIVE=1")
class TestLive(DataCase):
    def test_moneycontrol_daily_and_intraday(self):
        d = data.get_series("RELIANCE.NS", "1d", 730, providers=["moneycontrol"])
        self.assertGreater(len(d), 400)
        self.assertTrue(d.adjusted)
        self.assertGreaterEqual(d.date(len(d) - 1), market.last_completed_session() - datetime.timedelta(days=5))
        m5 = data.get_series("RELIANCE.NS", "5m", 30, providers=["moneycontrol"])
        m1 = data.get_series("RELIANCE.NS", "1m", 5, providers=["moneycontrol"])
        for s in (m5, m1):
            self.assertTrue(all(market.OPEN <= s.ist(i).time() < market.CLOSE for i in range(len(s))))
        # bar-start convention: the 5m 09:15 bar spans the 1m 09:15..09:19 bars
        day = sorted(set(m1.sessions()) & set(m5.sessions()))[-1]
        a, b = m5.session(day), m1.session(day)
        first5 = [i for i in range(len(b)) if b.ist(i).strftime("%H:%M") <= "09:19"]
        self.assertEqual(hhmm(a, 0), "09:15")
        self.assertEqual(a.o[0], b.o[first5[0]])
        self.assertEqual(a.h[0], max(b.h[i] for i in first5))

    def test_index_quote_bhavcopy_events(self):
        idx = data.index_series("NIFTY 50", "1d", 400)
        self.assertIsNotNone(idx)
        self.assertGreater(len(idx), 200)
        q = data.quote("M&M.NS")
        self.assertGreater(q["price"], 0)
        self.assertIn("RELIANCE", data.latest_bhavcopy())
        self.assertIsInstance(data.corporate_events("TCS.NS"), list)
        self.assertIn(data.provider_health()["moneycontrol"], ("ok", "error", "rate_limited"))


if __name__ == "__main__":
    unittest.main()
