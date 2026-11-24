"""trader-entry on NSE: the 09:15 open, the 15-minute opening range (the 09:15, 09:20 and 09:25 bars),
level mode, the volume check, waiting / triggered / expired / not-open-yet in IST, no entries from 14:30,
the flat-by of the session, NSE holidays, and the trader/entry.json hand-off to trader-exit.

Offline. Real Moneycontrol bars captured on 2026-11-24 01:45 IST with
    python3 tests/fixtures/skills/trader-scanner/capture.py
into tests/fixtures/skills/trader-entry/ (TCS.NS, M&M.NS, BAJAJ-AUTO.NS, RELIANCE.NS: 5-minute bars of
16 to 23 Nov 2026, 1-minute bars of 20 and 23 Nov, daily bars for the previous close). The clock is
pinned with --now / NSETRADER_NOW. 24-Nov-2026 and 15-Jan-2026 are NSE holidays.

What the fixtures hold (checked by hand from the bars):
  TCS.NS 23 Nov, 5m    range 2,405.00 to 2,433.70; the 09:40 bar closes 2,443.50 at 09:45 (bar 5, 1.00x)
  TCS.NS 23 Nov, 1m    same range; the 09:42 bar closes 2,436.50 at 09:43 (bar 27, 1.81x)
  M&M.NS 23 Nov        range 3,530.80 to 3,568.00; never closes above it (provider data ends 14:25)
  RELIANCE.NS 20 Nov   range 1,360.00 to 1,368.80; the 14:20 bar closes 1,369.20 at 14:25 (bar 61)

Live check (network): NSETRADER_LIVE=1 python3 -m unittest tests.skills.test_entry
"""

import copy
import datetime
import importlib.util
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, ".claude", "skills", "trader-entry")
SCAN_SKILL = os.path.join(ROOT, ".claude", "skills", "trader-scanner")
EXIT_SKILL = os.path.join(ROOT, ".claude", "skills", "trader-exit")
FIX = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-entry")
SCAN_FIX = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-scanner")

_ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None


def setUpModule():
    global _cache_dir
    for k in _ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="entry-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir


def tearDownModule():
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_cache_dir, ignore_errors=True)


def _load(folder, name, modname):
    spec = importlib.util.spec_from_file_location(modname, os.path.join(folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


entry = _load(SKILL, "entry", "trader_entry_nse")
from nsetrader import data, market  # noqa: E402  (entry.py put PROJECT_ROOT on sys.path)

IST = market.IST
DT = datetime.datetime
D = datetime.date
TCS5 = os.path.join(FIX, "TCS.NS_5m.json.gz")
TCS1 = os.path.join(FIX, "TCS.NS_1m.json.gz")


def ist(y, mo, d, h=0, mi=0, s=0):
    return DT(y, mo, d, h, mi, s, tzinfo=IST)


def series(sym="TCS.NS", iv="5m"):
    return data.read_fixture(os.path.join(FIX, data.fixture_filename(sym, iv)))


def chart(sym="TCS.NS", iv="5m", settle=False):
    """The whole fixture as a chart: bars after `now` are in it, like a provider that has the day."""
    return entry.chart_from_series(series(sym, iv), settle=settle)


def at(text, sym="TCS.NS", iv="5m", c=None, **kw):
    return entry.evaluate(c if c is not None else chart(sym, iv), entry.parse_now(text), interval=iv, **kw)


def shift_day(c, src, dst):
    """The same session moved to another date (IST has no daylight saving: whole days)."""
    c = copy.deepcopy(c)
    delta = (dst - src).days * 86400
    c["bars"] = [dict(b, t=b["t"] + delta) for b in c["bars"] if market.to_ist(b["t"]).date() == src]
    return c


def capped(c, day, cap, from_slot=3):
    """Every bar of `day` from `from_slot` on stays under `cap` (no breakout)."""
    c = copy.deepcopy(c)
    open_ts = int(market.session_open(day).timestamp())
    for b in c["bars"]:
        if market.to_ist(b["t"]).date() == day and (b["t"] - open_ts) // 300 >= from_slot:
            b["c"] = min(b["c"], cap - 0.2)
            b["o"] = min(b["o"], cap - 0.2)
            b["h"] = min(b["h"], cap - 0.1)
            b["l"] = min(b["l"], b["c"], b["o"])
    return c


def run(argv, **env):
    old = {k: os.environ.get(k) for k in env}
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = entry.main(argv)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.getvalue(), err.getvalue()


class TheWorkedExample(unittest.TestCase):
    def test_tcs_triggers_at_0945_on_the_0940_bar(self):
        r = at("2026-11-23 09:45")
        self.assertEqual(r["status"], "triggered")
        self.assertEqual(r["opening_range"], {"high": 2433.7, "low": 2405.0, "minutes": 15, "bars": 3, "of": 3,
                                              "complete": True, "avg_volume": 152008})
        t = r["trigger"]
        self.assertEqual((t["time"], t["close_time"], t["bar_start"], t["bar_index"], t["price"], t["pct_over"]),
                         ("9:45 AM", "09:45", "09:40", 5, 2443.5, 0.4))
        self.assertEqual(t["volume_x"], 1.0)
        self.assertEqual(r["level"], 2433.7)
        self.assertEqual((r["opens"], r["closes"], r["no_entries_before"], r["no_entries_after"]),
                         ("09:15", "15:30", "09:30", "14:30"))
        self.assertEqual(r["flat_by"], "15:05")                      # market.flat_by(23 Nov 2026)
        self.assertEqual(r["continuous_until"], "15:15")             # TCS has derivatives: closing auction
        text = "\n".join(entry.describe(r))
        self.assertIn("TRIGGERED 9:45 AM IST at ₹2,443.50: the 9:40 bar (bar 5) closed above the range high "
                      "₹2,433.70 (+0.40%).", text)
        self.assertIn("This is the moment to get in, if you take the trade. Nothing was placed.", text)
        self.assertIn("flat by 15:05 IST (closing-auction rules until 4-Dec-2026)", text)

    def test_at_0944_the_0940_bar_is_still_forming(self):
        r = at("2026-11-23 09:44")
        self.assertEqual(r["status"], "waiting")
        self.assertIsNone(r["trigger"])
        self.assertEqual(r["last"], {"bar_start": "09:35", "close": 2429.0, "vs_level_pct": -0.19})
        self.assertEqual(r["forming"]["bar_start"], "09:40")
        self.assertIn("₹4.70 under the range high ₹2,433.70", r["reason"])
        self.assertEqual(at("2026-11-23 09:44:59")["status"], "waiting")
        self.assertEqual(at("2026-11-23 09:45:00")["status"], "triggered")
        self.assertIn("still forming", "\n".join(entry.describe(r)))

    def test_open_and_range_boundaries(self):
        r = at("2026-11-23 09:14")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "pre-open"))
        self.assertIn("NSE opens at 9:15 IST", r["reason"])
        self.assertIn("NOT OPEN YET", "\n".join(entry.describe(r)))
        r = at("2026-11-23 09:15")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "forming"))
        self.assertIsNone(r["opening_range"])
        self.assertIn("0 of 3 range bars closed; the range is set at 9:30 IST", r["reason"])
        r = at("2026-11-23 09:29")
        self.assertEqual(r["phase"], "forming")
        self.assertEqual(r["opening_range"]["bars"], 2)
        self.assertFalse(r["opening_range"]["complete"])
        r = at("2026-11-23 09:30")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "open"))
        self.assertEqual(r["opening_range"]["bars"], 3)
        self.assertTrue(r["opening_range"]["complete"])

    def test_after_the_flat_by_and_the_close_it_stays_triggered_and_says_it_is_late(self):
        r = at("2026-11-23 15:45")
        self.assertEqual((r["status"], r["phase"]), ("triggered", "after-close"))
        self.assertEqual(r["minutes_since"], 360)
        text = "\n".join(entry.describe(r))
        self.assertIn("360 minutes ago", text)
        self.assertIn("past the 15:05 flat-by", text)
        self.assertNotIn("This is the moment", text)
        r = at("2026-11-23 15:10")
        self.assertEqual(r["phase"], "open")
        self.assertIn("past the 15:05 flat-by", r["late_note"])
        # after 15:15 a closing-auction stock has no continuous bars: they are not counted
        self.assertEqual(at("2026-11-23 15:45")["last"]["bar_start"], "15:10")


class Rules(unittest.TestCase):
    def test_volume_confirmation_moves_the_trigger(self):
        r = at("2026-11-23 10:30", min_volume_x=1.2)
        t = r["trigger"]
        self.assertEqual((t["time"], t["bar_start"], t["bar_index"], t["price"], t["volume_x"]),
                         ("9:55 AM", "09:50", 7, 2455.3, 1.22))
        r = at("2026-11-23 09:50", min_volume_x=1.2)
        self.assertEqual(r["status"], "waiting")
        self.assertIn("the 9:45 bar closed above at ₹2,451.60 but on 1.17x the range's volume, under your 1.20x",
                      r["reason"])

    def test_level_setup(self):
        r = at("2026-11-23 11:00", setup="level", level=2450.0)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"], r["trigger"]["price"]),
                         ("9:50 AM", 6, 2451.6))
        # a level under the open: the first eligible close is the 09:25 bar's, at 09:30 (no_entries_before)
        r = at("2026-11-23 11:00", setup="level", level=2000.0)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"]), ("9:30 AM", 2))
        with self.assertRaises(entry.EntryError):
            at("2026-11-23 10:30", setup="level")

    def test_no_breakout_waits_then_expires_at_1430(self):
        r = at("2026-11-23 10:15", sym="M&M.NS")
        self.assertEqual(r["status"], "waiting")
        self.assertIn("last close ₹3,516.60 (10:10 bar), ₹51.40 under the range high ₹3,568.00", r["reason"])
        self.assertEqual(at("2026-11-23 14:29", sym="M&M.NS")["status"], "waiting")
        r = at("2026-11-23 14:30", sym="M&M.NS")
        self.assertEqual((r["status"], r["phase"]), ("expired", "after-cutoff"))
        self.assertIn("before 14:30 IST", r["reason"])
        self.assertIn("No entry on this setup today. Nothing was placed.", "\n".join(entry.describe(r)))
        self.assertEqual(at("2026-11-23 15:15", sym="M&M.NS")["phase"], "after-cutoff")
        self.assertEqual(at("2026-11-23 15:30", sym="M&M.NS")["phase"], "after-close")

    def test_a_close_just_before_1430_counts_a_close_at_1430_does_not(self):
        r = at("2026-11-20 14:29", sym="RELIANCE.NS")
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_start"], r["trigger"]["bar_index"],
                          r["trigger"]["price"]), ("2:25 PM", "14:20", 61, 1369.2))
        self.assertEqual(at("2026-11-20 14:24", sym="RELIANCE.NS")["status"], "waiting")
        # move the breakout one bar later: the 14:25 bar closes at 14:30, when the entry window has shut
        c = chart("RELIANCE.NS")
        day = D(2026, 11, 20)
        open_ts = int(market.session_open(day).timestamp())
        for b in c["bars"]:
            if market.to_ist(b["t"]).date() == day:
                sl = (b["t"] - open_ts) // 300
                if sl == 61:
                    b["c"] = 1368.0
                elif sl == 62:
                    b["c"], b["h"] = 1369.5, max(b["h"], 1369.5)
        r = at("2026-11-20 14:30", sym="RELIANCE.NS", c=c)
        self.assertEqual(r["status"], "expired")
        self.assertEqual(r["last"]["close"], 1369.5)            # above the high, but at 14:30
        self.assertEqual(at("2026-11-20 14:29:59", sym="RELIANCE.NS", c=c)["status"], "waiting")

    def test_config_window(self):
        cfg = {"no_entries_before": "09:30", "no_entries_after": "09:40"}
        self.assertEqual(at("2026-11-23 09:45", cfg=cfg)["status"], "expired")
        cfg = {"no_entries_before": "09:50", "no_entries_after": "14:30"}
        r = at("2026-11-23 10:30", cfg=cfg)
        self.assertEqual(r["trigger"]["time"], "9:50 AM")       # the 09:45 bar, the first close at or after 09:50
        r = at("2026-11-23 09:47", cfg=cfg)
        self.assertIn("no entries before 9:50 IST", r["reason"])
        # a US-style cutoff is capped at the session's flat-by, and the flat-by never goes past 15:15
        cfg = entry.resolve_config({"no_entries_after": "15:30", "flat_by": "15:30"})
        self.assertEqual((cfg["flat_by"], cfg["no_entries_after"]), ("15:15", "15:15"))
        r = at("2026-11-23 10:15", sym="M&M.NS", cfg={"no_entries_after": "15:10"})
        self.assertEqual((r["no_entries_after"], r["flat_by"]), ("15:05", "15:05"))
        self.assertTrue(any("15:05" in w for w in r["warnings"]))
        # from 7-Dec-2026 the flat-by is 15:15 again
        c = shift_day(chart(), D(2026, 11, 23), D(2026, 12, 8))
        r = entry.evaluate(c, ist(2026, 12, 8, 9, 45))
        self.assertEqual((r["status"], r["flat_by"], r["continuous_until"]), ("triggered", "15:15", "15:30"))

    def test_or_minutes_30(self):
        r = at("2026-11-23 10:30", or_minutes=30)
        self.assertEqual(r["opening_range"]["bars"], 6)
        self.assertEqual(r["opening_range"]["high"], 2443.6)
        self.assertEqual(r["trigger"]["time"], "9:50 AM")

    def test_bad_inputs(self):
        with self.assertRaises(entry.EntryError):
            at("2026-11-23 10:15", or_minutes=7)
        with self.assertRaises(entry.EntryError):
            entry.evaluate(chart(), entry.parse_now("2026-11-23 10:15"), interval="15m")
        with self.assertRaises(entry.EntryError):
            entry.parse_now("tomorrow")
        with self.assertRaises(entry.EntryError):
            entry.parse_hhmm("25:00", "x")
        self.assertEqual(entry.parse_now("2026-11-23 10:15"), ist(2026, 11, 23, 10, 15))
        self.assertEqual(entry.parse_now("2026-11-23 10:15 IST"), ist(2026, 11, 23, 10, 15))
        self.assertEqual(entry.parse_now("2026-11-23T04:45:00Z"), ist(2026, 11, 23, 10, 15))
        os.environ["NSETRADER_NOW"] = "2026-11-23 08:00"
        try:
            self.assertEqual(entry.parse_now("10:15"), ist(2026, 11, 23, 10, 15))   # today, IST
            self.assertEqual(entry.now_ist(), ist(2026, 11, 23, 8, 0))
        finally:
            os.environ.pop("NSETRADER_NOW", None)

    def test_delayed_data_waits_for_the_bar_to_settle(self):
        c = chart(settle=True)
        cut = int(ist(2026, 11, 23, 9, 45).timestamp())
        c["bars"] = [b for b in c["bars"] if b["t"] < cut]           # the provider has nothing after 09:40 yet
        r = at("2026-11-23 09:45:10", c=c)
        self.assertEqual(r["status"], "waiting")
        self.assertIn("counts once Moneycontrol posts a later bar or a minute has passed", r["lag_note"])
        self.assertEqual(at("2026-11-23 09:46:00", c=c)["status"], "triggered")
        c2 = chart(settle=True)                                       # the 09:45 bar has started: 09:40 is final
        self.assertEqual(at("2026-11-23 09:45:10", c=c2)["status"], "triggered")

    def test_off_grid_bars_are_dropped(self):
        c = chart()
        c["bars"].append({"t": int(ist(2026, 11, 23, 9, 41, 37).timestamp()), "o": 2500.0, "h": 2500.0,
                          "l": 2500.0, "c": 2500.0, "v": 1})
        r = at("2026-11-23 09:43", c=c)
        self.assertEqual(r["status"], "waiting")
        self.assertTrue(all((b["t"] - int(market.session_open(D(2026, 11, 23)).timestamp())) % 300 == 0
                            for b in r["_bars"]))


class OneMinute(unittest.TestCase):
    def test_fifteen_one_minute_bars(self):
        r = at("2026-11-23 10:00", iv="1m")
        self.assertEqual(r["opening_range"], {"high": 2433.7, "low": 2405.0, "minutes": 15, "bars": 15, "of": 15,
                                              "complete": True, "avg_volume": 34094})
        t = r["trigger"]
        self.assertEqual((t["time"], t["bar_start"], t["bar_index"], t["price"], t["volume_x"]),
                         ("9:43 AM", "09:42", 27, 2436.5, 1.81))
        self.assertEqual(at("2026-11-23 09:42:59", iv="1m")["status"], "waiting")
        self.assertIsNone(at("2026-11-23 10:00", iv="1m", min_volume_x=2)["trigger"])   # no 2x bar by 10:00

    def test_the_file_and_the_interval_must_agree(self):
        code, _, err = run(["check", "TCS.NS", "--offline", TCS1])
        self.assertEqual(code, 1)
        self.assertIn("TCS.NS has 1m bars, not 5m: use --interval 1m", err)
        code, text, _ = run(["check", "TCS.NS", "--offline", TCS1, "--interval", "1m", "--now", "2026-11-23 09:43"])
        self.assertEqual(code, 0)
        self.assertIn("TRIGGERED 9:43 AM IST at ₹2,436.50", text)


class Calendar(unittest.TestCase):
    def test_holidays_and_weekends_are_closed(self):
        c = shift_day(chart(), D(2026, 11, 23), D(2026, 11, 24))
        r = entry.evaluate(c, ist(2026, 11, 24, 9, 45))
        self.assertEqual((r["status"], r["phase"]), ("no-data", "closed"))
        self.assertIn("NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev", r["reason"])
        self.assertEqual(r["next_open"], "2026-11-25 09:15")
        self.assertIn("MARKET CLOSED", "\n".join(entry.describe(r)))
        c = shift_day(chart(), D(2026, 11, 23), D(2026, 1, 15))
        r = entry.evaluate(c, ist(2026, 1, 15, 9, 45))
        self.assertIn("Municipal Corporation Election - Maharashtra", r["reason"])
        self.assertEqual(r["next_open"], "2026-01-16 09:15")
        r = at("2026-11-22 10:30")
        self.assertEqual((r["status"], r["reason"]), ("no-data", "NSE is closed today (weekend)"))
        self.assertEqual(r["next_open"], "2026-11-23 09:15")
        self.assertEqual(entry.closed_reason(D(2026, 11, 8)), "weekend")   # Diwali Muhurat Sunday

    def test_a_trading_day_shift_keeps_the_trigger(self):
        for day in (D(2026, 11, 25), D(2026, 11, 26), D(2026, 12, 1)):
            c = shift_day(chart(), D(2026, 11, 23), day)
            r = entry.evaluate(c, DT.combine(day, datetime.time(9, 45), IST))
            self.assertEqual((r["status"], r["trigger"]["time"], r["trigger"]["bar_index"]), ("triggered", "9:45 AM", 5))

    def test_empty_data_and_unknown_years(self):
        empty = entry.empty_chart("TCS.NS", "5m", "moneycontrol")
        r = entry.evaluate(empty, ist(2026, 11, 23, 10, 15))
        self.assertEqual((r["status"], r["phase"]), ("no-data", "open"))
        r = at("2026-11-25 10:15")                                  # the provider sent only earlier sessions
        self.assertEqual(r["status"], "no-data")
        c = shift_day(chart(), D(2026, 11, 23), D(2028, 3, 1))
        r = entry.evaluate(c, ist(2028, 3, 1, 9, 45))
        self.assertFalse(r["calendar_known"])
        self.assertIn("NSE has not published the 2028 holiday list yet", r["warnings"])


class Symbols(unittest.TestCase):
    def test_ns_round_trips(self):
        self.assertEqual(entry.norm_symbol("m&m"), "M&M.NS")
        self.assertEqual(entry.norm_symbol("M%26M.NS"), "M&M.NS")
        self.assertEqual(entry.norm_symbol("BAJAJ-AUTO.NS"), "BAJAJ-AUTO.NS")
        self.assertEqual(entry.norm_symbol(" bajaj-auto "), "BAJAJ-AUTO.NS")
        with self.assertRaises(entry.EntryError) as cm:
            entry.norm_symbol("TCS.BO")
        self.assertIn("BSE symbol", str(cm.exception))
        r = at("2026-11-23 10:15", sym="BAJAJ-AUTO.NS")
        self.assertEqual(r["symbol"], "BAJAJ-AUTO.NS")
        self.assertIn("₹77.00 under the range high ₹10,821.00", r["reason"])
        self.assertEqual(at("2026-11-23 10:15", sym="M&M.NS")["symbol"], "M&M.NS")


def live_provider(c, day, spike=None, calls=None):
    """Bars the way a provider serves them at `now`: closed bars final, the bar in progress showing a
    spike above the high (it closes under later)."""
    base = copy.deepcopy(c)

    def provider(now):
        if calls is not None:
            calls.append(now)
        nts = int(now.timestamp())
        bars = []
        for b in base["bars"]:
            if b["t"] > nts or market.to_ist(b["t"]).date() != day:
                continue
            b = dict(b)
            if b["t"] + 300 > nts and spike is not None:
                b["c"], b["h"] = spike, max(b["h"], spike)
            bars.append(b)
        return dict(base, bars=bars)
    return provider


class Watch(unittest.TestCase):
    OPTS = {"setup": "orb", "or_minutes": 15, "interval": "5m", "level": None, "min_volume_x": None, "cfg": None}

    def loop(self, provider, start, **kw):
        clock = entry.SimClock(entry.parse_now(start))
        lines, fired = [], []
        code, res = entry.watch_loop(provider, clock.now, clock.sleep, lines.append, dict(self.OPTS),
                                     on_trigger=lambda r, now: fired.append((r, now)), **kw)
        return code, res, lines, fired, clock

    def test_fires_on_the_first_closed_bar_not_the_spike_in_progress(self):
        calls = []
        p = live_provider(chart(), D(2026, 11, 23), spike=2440.0, calls=calls)
        code, res, lines, fired, clock = self.loop(p, "2026-11-23 09:37", every=60)
        self.assertEqual(code, 0)
        self.assertEqual(len(fired), 1)
        self.assertEqual((fired[0][0]["trigger"]["time"], fired[0][0]["trigger"]["price"]), ("9:45 AM", 2443.5))
        self.assertEqual([c.strftime("%H:%M:%S") for c in calls], ["09:37:00", "09:40:02", "09:45:02"])
        text = "\n".join(lines)
        self.assertIn(" 9:35 bar  closed ₹2,429.00  ₹4.70 under ₹2,433.70", text)
        self.assertIn(" 9:40 bar  closed ₹2,443.50  TRIGGERED", text)
        self.assertEqual(text.count("TRIGGERED"), 1)

    def test_from_before_the_open_prints_the_range_bar_by_bar(self):
        code, res, lines, fired, clock = self.loop(live_provider(chart(), D(2026, 11, 23)), "2026-11-23 09:00", every=30)
        self.assertEqual(code, 0)
        self.assertIn("not open yet", lines[0])
        self.assertIn("watching from the first bar's close at 9:20", lines[0])
        text = "\n".join(lines)
        self.assertIn(" 9:25 bar  closed ₹2,405.90  opening range set: high ₹2,433.70, low ₹2,405.00", text)
        self.assertEqual(sum(1 for x in lines if " bar  closed " in x), 6)     # 09:15 ... 09:40, one line each

    def test_a_computer_that_dozes_off_catches_up_when_it_wakes(self):
        class Dozing(entry.SimClock):
            naps = 0

            def sleep(self, seconds):
                entry.SimClock.sleep(self, seconds)
                self.naps += 1
                if self.naps == 2:
                    self.t += datetime.timedelta(minutes=7)
        clock = Dozing(ist(2026, 11, 23, 9, 31))
        calls, lines = [], []
        code, res = entry.watch_loop(live_provider(chart(), D(2026, 11, 23), calls=calls), clock.now, clock.sleep,
                                     lines.append, dict(self.OPTS), every=30)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0].strftime("%H:%M:%S"), "09:31:00")
        self.assertEqual(res["trigger"]["time"], "9:45 AM")
        self.assertIn(" 9:35 bar  closed", "\n".join(lines))

    def test_expires_at_1430_and_until(self):
        mm = live_provider(chart("M&M.NS"), D(2026, 11, 23))
        code, res, lines, fired, clock = self.loop(mm, "2026-11-23 14:00", every=300)
        self.assertEqual(code, 1)
        self.assertEqual(res["status"], "expired")
        self.assertEqual(fired, [])
        self.assertEqual(clock.now().strftime("%H:%M"), "14:30")
        until = ist(2026, 11, 23, 11, 0)
        code, res, lines, fired, clock = self.loop(mm, "2026-11-23 10:30", every=300, until=until)
        self.assertEqual(code, 1)
        self.assertIn("--until 11:00", lines[-1])

    def test_closed_day_and_repeated_errors(self):
        code, _, lines, _, _ = self.loop(live_provider(chart(), D(2026, 11, 23)), "2026-11-24 10:00")
        self.assertEqual(code, 1)
        self.assertIn("NSE is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev)", lines[0])
        self.assertIn("Next session: 2026-11-25 09:15 IST", lines[0])

        def broken(now):
            raise entry.EntryError("No 5m data for TCS.NS. Tried moneycontrol: HTTP 503")
        code, _, lines, _, _ = self.loop(broken, "2026-11-23 10:00", every=30)
        self.assertEqual(code, 1)
        self.assertIn("Stopping after 5 failed reads", lines[-1])


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_check_write_is_the_contract_shape(self):
        code, text, _ = run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:45", "--write"])
        self.assertEqual(code, 0)
        self.assertIn("TCS.NS  Mon 2026-11-23 09:45 IST  opening-range breakout (15-minute range) on 5-minute bars "
                      "(saved fixture of Moneycontrol bars, delayed, can lag)", text)
        self.assertIn("TRIGGERED 9:45 AM IST at ₹2,443.50", text)
        self.assertIn("/trader-exit", text)
        self.assertIn("not investment advice", text)
        e = self.read(os.path.join("trader", "entry.json"))
        want = {"created_by": "trader-entry", "symbol": "TCS.NS", "setup": "orb", "side": "buy", "date": "2026-11-23",
                "status": "triggered", "time": "9:45 AM", "bar_start": "09:40", "bar_index": 5, "price": 2443.5,
                "level": 2433.7, "interval": "5m", "opening_range": {"high": 2433.7, "low": 2405.0, "minutes": 15},
                "source": "fixture", "checked_at": "2026-11-23T09:45:00+05:30"}
        for k, v in want.items():
            self.assertEqual(e[k], v, k)
        self.assertIn("reason", e)
        added = {"close_time": "09:45", "volume_x": 1.0, "currency": "INR", "exchange": "NSE", "product": "MIS",
                 "timezone": "IST", "entry_window": ["09:30", "14:30"], "flat_by": "15:05"}
        for k, v in added.items():
            self.assertEqual(e[k], v, k)

    def test_the_entry_hands_off_to_trader_exit(self):
        run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:45", "--write"])
        exitmod = _load(EXIT_SKILL, "exit", "trader_exit_for_entry_test")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = exitmod.main(["plan", "--from", os.path.join("trader", "entry.json"), "--now", "2026-11-23 09:46",
                                 "--write"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("TCS.NS", out.getvalue())
        self.assertIn("₹2,443.50", out.getvalue())
        plan = self.read(os.path.join("trader", "plan.json"))
        self.assertEqual((plan["symbol"], plan["entry"], plan["date"]), ("TCS.NS", 2443.5, "2026-11-23"))

    def test_check_waiting_json_and_exit_codes(self):
        code, text, _ = run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:44", "--json"])
        self.assertEqual(code, 1)
        r = json.loads(text)
        self.assertEqual(r["status"], "waiting")
        self.assertNotIn("_bars", r)
        self.assertIsNone(r["forming"])                              # a replay never shows a bar in progress
        code, text, _ = run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:44", "--write", "e.json"])
        self.assertEqual(self.read("e.json")["status"], "waiting")
        code, text, _ = run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-24 10:00"])
        self.assertEqual(code, 1)
        self.assertIn("MARKET CLOSED  NSE is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev).", text)

    def test_offline_file_folder_and_mismatch(self):
        code, text, _ = run(["check", "tcs.ns", "--offline", TCS5, "--now", "2026-11-23 09:45"])
        self.assertEqual(code, 0)
        code, _, err = run(["check", "M&M.NS", "--offline", TCS5])
        self.assertEqual(code, 1)
        self.assertIn("holds TCS.NS, not M&M.NS", err)
        code, _, err = run(["check", "ZZZZ.NS", "--offline", FIX])
        self.assertIn("no offline file for ZZZZ.NS", err)
        # without --now an offline file is read as of the close of its last bar
        code, text, _ = run(["check", "TCS.NS", "--offline", TCS5, "--json"])
        r = json.loads(text)
        self.assertEqual(r["now"], "2026-11-23 15:30:00")
        self.assertEqual(r["status"], "triggered")

    def test_data_layer_path_and_previous_close(self):
        # no --offline: nsetrader.data.get_series with $NSETRADER_FIXTURES (the fixture provider)
        code, text, err = run(["check", "M&M.NS", "--now", "2026-11-23 10:15", "--json"], NSETRADER_FIXTURES=FIX)
        self.assertEqual(code, 1, err)
        r = json.loads(text)
        self.assertEqual((r["symbol"], r["status"], r["provider"]), ("M&M.NS", "waiting", "fixture"))
        self.assertEqual(r["prev_close"], 3545.0)                    # M&M's 20 Nov close, from the daily bars
        code, text, _ = run(["check", "BAJAJ-AUTO.NS", "--now", "2026-11-23 10:15", "--json"], NSETRADER_FIXTURES=FIX)
        self.assertEqual(json.loads(text)["opening_range"]["high"], 10821.0)

    def test_level_is_rounded_up_to_the_tick(self):
        code, text, _ = run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 11:00", "--setup", "level",
                             "--level", "2450.03", "--json"])
        r = json.loads(text)
        self.assertEqual(r["level"], market.round_to_tick(2450.03, "up"))
        self.assertGreater(r["level"], 2450.03)
        self.assertTrue(any("rounded up to the NSE tick" in w for w in r["warnings"]))

    def test_longs_only_and_flag_errors(self):
        code, _, err = run(["check", "TCS.NS", "--offline", FIX, "--side", "short"])
        self.assertEqual(code, 1)
        self.assertIn("longs only", err)
        code, _, err = run(["check", "TCS.NS", "--offline", FIX, "--level", "300"])
        self.assertIn("--level is for --setup level", err)
        code, _, err = run(["check", "TCS.NS", "--offline", FIX, "--setup", "level"])
        self.assertIn("needs --level", err)
        code, _, err = run(["check", "TCS.BO", "--offline", FIX])
        self.assertIn("BSE symbol", err)

    def test_config_is_read(self):
        os.mkdir("trader")
        with open(os.path.join("trader", "config.json"), "w") as fh:
            json.dump({"no_entries_after": "09:40"}, fh)
        code, text, _ = run(["check", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:45"])
        self.assertEqual(code, 1)
        self.assertIn("EXPIRED", text)
        with open(os.path.join("trader", "config.json"), "w") as fh:
            fh.write("{nope")
        code, _, err = run(["check", "TCS.NS", "--offline", FIX])
        self.assertIn("not valid JSON", err)

    def test_watch_replays_the_file_and_writes_the_entry(self):
        code, text, _ = run(["watch", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:20", "--every", "30"])
        self.assertEqual(code, 0)
        self.assertIn(" 9:40 bar  closed ₹2,443.50  TRIGGERED", text)
        self.assertEqual(self.read(os.path.join("trader", "entry.json"))["bar_index"], 5)
        code, text, _ = run(["watch", "TCS.NS", "--offline", FIX, "--now", "2026-11-23 09:20", "--until", "09:35",
                             "--out", "x.json"])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists("x.json"))
        code, text, _ = run(["watch", "M&M.NS", "--offline", FIX, "--now", "2026-11-23 13:50", "--every", "300"])
        self.assertEqual(code, 1)
        self.assertIn("EXPIRED", text)

    def test_watchlist_from_the_scanner(self):
        # the scanner's orb watchlist (real NIFTY 50 bars) read straight back by the entry timer
        scan = _load(SCAN_SKILL, "scan", "trader_scanner_for_entry_test")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = scan.main(["orb", "--offline", SCAN_FIX, "--now", "2026-11-23 10:15", "--quiet",
                              "--symbols", "TCS.NS,M&M.NS,BAJAJ-AUTO.NS,INFY.NS"])
        self.assertEqual(code, 0, err.getvalue())
        wl = self.read(os.path.join("trader", "watchlist.json"))
        self.assertEqual([h["symbol"] for h in wl["hits"]], ["TCS.NS", "INFY.NS"])
        wl["hits"] += [{"symbol": "M&M.NS"}, {"symbol": "BAJAJ-AUTO.NS"}, {"symbol": "ZZZZ.NS"}, {"symbol": "TCS.BO"}]
        with open(os.path.join("trader", "watchlist.json"), "w", encoding="utf-8") as fh:
            json.dump(wl, fh)
        code, text, _ = run(["watchlist", "--offline", SCAN_FIX, "--now", "2026-11-23 10:15"])
        self.assertEqual(code, 0)
        rows = text.splitlines()
        self.assertTrue(re.match(r"TCS\.NS +triggered  9:45 AM +₹2,443\.50 +₹2,433\.70", rows[1]), rows[1])
        self.assertTrue(re.match(r"INFY\.NS +triggered  9:50 AM +₹1,123\.00", rows[2]), rows[2])
        self.assertTrue(re.match(r"M&M\.NS +waiting", rows[3]), rows[3])
        self.assertTrue(re.match(r"BAJAJ-AUTO\.NS +waiting", rows[4]), rows[4])
        self.assertIn("ZZZZ.NS", rows[5])
        self.assertIn("error: no offline file", rows[5])
        self.assertIn("BSE symbol", rows[6])
        self.assertIn("2 of 6 triggered", text)
        code, text, _ = run(["watchlist", "--offline", SCAN_FIX, "--now", "2026-11-23 09:40", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)[0]["result"]["status"], "waiting")
        code, _, err = run(["watchlist", "--watchlist", "missing.json"])
        self.assertIn("run /trader-scanner first", err)

    def test_watchlist_level_mode_reads_the_scanner_level(self):
        os.mkdir("trader")
        with open(os.path.join("trader", "watchlist.json"), "w", encoding="utf-8") as fh:
            json.dump({"created_by": "trader-scanner", "hits": [{"symbol": "TCS.NS", "level": 2450.0}]}, fh)
        code, text, _ = run(["watchlist", "--offline", FIX, "--now", "2026-11-23 11:00", "--setup", "level", "--json"])
        self.assertEqual(code, 0)
        r = json.loads(text)[0]["result"]
        self.assertEqual((r["level"], r["trigger"]["time"]), (2450.0, "9:50 AM"))


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-entry\ndescription: >-\n"))
        self.assertIn("\nargument-hint:", text.split("\n---\n")[0])
        self.assertGreater(len(text.splitlines()), 60)
        low = " ".join(text.lower().split())
        for must in ("bar by bar", "can lag", "day trading loses most people money", "/trader-exit", "longs only",
                     "in the background", "/loop", "nothing was placed", "9:45 am", "₹2,443.50", "bar 5", "ist",
                     "tcs.ns", "m&m.ns", "bajaj-auto.ns", "09:15", "09:30", "14:30", "15:05", "15:15", "nse holiday"):
            self.assertTrue(must in low, must)
        for never in ("—", "tick " + "by tick", "real " + "time", "pro" + "fit", "nyse", "new york",
                      "early close"):
            self.assertFalse(never in low, never)
        self.assertIsNone(re.search(r"\$\d", text))
        for rule in SAFETY:
            self.assertTrue(rule in " ".join(text.split()), rule)


SAFETY = [
    "Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.",
    "Paper trading by default (`\"paper\": true`). Going live is the user's own decision, in their own config.",
    "Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk "
    "passed that exact order today, the user typed an explicit yes for that one order in the chat, and the "
    "user clicked Allow once on Claude's own card because the order tool is set to \"Needs approval\" "
    "(Customize > Connectors > tool permissions). Never set an order tool to \"Always allow\".",
    "No options, margin, short selling or leverage unless the config allows it and the user confirms.",
    "Broker keys live in environment variables or the Claude Desktop config, never in the chat.",
]


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "live network check: set NSETRADER_LIVE=1")
class Live(unittest.TestCase):
    def test_check_replays_a_past_session_live(self):
        d = tempfile.mkdtemp()
        try:
            code, text, err = run(["check", "TCS.NS", "--now", "2026-11-23 09:45", "--json"],
                                  NSETRADER_FIXTURES=None, NSETRADER_CACHE=d)
            r = json.loads(text)
            self.assertIn(r["provider"], ("yahoo", "moneycontrol"))
            self.assertEqual(r["opening_range"]["high"], 2433.7)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
