"""trader-scanner on NSE: NIFTY universes, IST clock, NSE holidays, 2-year daily setups, the 09:15-09:30
opening-range breakout scan on 5-minute bars, and the trader/watchlist.json hand-off.

Offline. Real Moneycontrol bars for the NIFTY 50, captured on 2026-11-24 01:45 IST with
    python3 tests/fixtures/skills/trader-scanner/capture.py
into tests/fixtures/skills/trader-scanner/ (<SYMBOL>_1d.json.gz: about 2 years of daily bars through
Mon 2026-11-23; <SYMBOL>_5m.json.gz: 5-minute bars of 16 to 23 Nov 2026). The clock is pinned with
--now / NSETRADER_NOW. Tue 24-Nov-2026 (Guru Nanak Jayanti) and Thu 15-Jan-2026 are NSE holidays.

Live check (network): NSETRADER_LIVE=1 python3 -m unittest tests.skills.test_scanner
"""

import datetime
import glob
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
SKILL = os.path.join(ROOT, ".claude", "skills", "trader-scanner")
FIX = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-scanner")
ENTRY_FIX = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-entry")

_ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None


def setUpModule():
    global _cache_dir
    for k in _ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="scanner-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir


def tearDownModule():
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_cache_dir, ignore_errors=True)


def _load():
    spec = importlib.util.spec_from_file_location("trader_scanner_nse", os.path.join(SKILL, "scan.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scan = _load()
from nsetrader import data, market, symbols  # noqa: E402  (scan.py put PROJECT_ROOT on sys.path)

D = datetime.date
IST = market.IST


def ist(y, mo, d, h=0, mi=0, s=0):
    return datetime.datetime(y, mo, d, h, mi, s, tzinfo=IST)


def run(argv, **env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items() if v is not None})
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = scan.main(argv)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.getvalue(), err.getvalue()


def load_all(interval):
    out = {}
    for f in sorted(glob.glob(os.path.join(FIX, "*_%s.json.gz" % interval))):
        s = data.read_fixture(f)
        out[s.symbol] = s
    return out


DAILY = load_all("1d")
FIVE = load_all("5m")
SYMS = sorted(DAILY)


class Fixtures(unittest.TestCase):
    def test_real_nifty50_bars(self):
        self.assertEqual(len(DAILY), 50)
        self.assertEqual(len(FIVE), 50)
        self.assertEqual(sorted(DAILY), sorted(r["symbol"] for r in symbols.universe("nifty50")))
        for sym in ("M&M.NS", "BAJAJ-AUTO.NS", "RELIANCE.NS", "TCS.NS"):
            self.assertIn(sym, DAILY)
            self.assertEqual(DAILY[sym].symbol, sym)          # .NS kept exactly, & and - included
        rel = DAILY["RELIANCE.NS"]
        self.assertGreaterEqual(len(rel), 480)                # about 2 years of sessions
        self.assertEqual(rel.date(len(rel) - 1), D(2026, 11, 23))
        self.assertLessEqual(rel.date(0), D(2024, 11, 25))
        self.assertEqual(rel.provider, "moneycontrol")
        self.assertEqual(FIVE["TCS.NS"].sessions()[-1], D(2026, 11, 23))
        # no bar on an NSE holiday or a weekend, except a Diwali Muhurat evening session in the raw capture
        # (Tue 2025-10-21 since the holiday list has 2025): the data layer drops those when it serves the bars
        for s in list(DAILY.values())[:5]:
            for i in range(len(s)):
                d = s.date(i)
                self.assertTrue(market.is_trading_day(d) or market.is_muhurat(d), (s.symbol, d))


class Clock(unittest.TestCase):
    def test_ist_clock(self):
        self.assertEqual(scan.parse_now("2026-11-23 10:15"), ist(2026, 11, 23, 10, 15))
        self.assertEqual(scan.parse_now("2026-11-23 10:15 IST"), ist(2026, 11, 23, 10, 15))
        self.assertEqual(scan.parse_now("2026-11-23T04:45:00Z"), ist(2026, 11, 23, 10, 15))
        self.assertEqual(scan.parse_now("2026-11-23T10:15:00+05:30"), ist(2026, 11, 23, 10, 15))
        self.assertEqual(scan.clock_label(ist(2026, 11, 23, 9, 35)), "9:35 AM")
        self.assertEqual(scan.clock_label(datetime.time(14, 30)), "2:30 PM")
        with self.assertRaises(scan.ScanError):
            scan.parse_now("tomorrow")
        with self.assertRaises(scan.ScanError):
            scan.parse_hhmm("25:00")

    def test_nsetrader_now_pins_the_clock(self):
        os.environ["NSETRADER_NOW"] = "2026-11-23 10:15"
        try:
            self.assertEqual(scan.parse_now(None), ist(2026, 11, 23, 10, 15))
        finally:
            os.environ.pop("NSETRADER_NOW", None)

    def test_closed_reasons(self):
        self.assertEqual(scan.closed_reason(D(2026, 11, 24)), "NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev")
        self.assertEqual(scan.closed_reason(D(2026, 1, 15)), "NSE holiday: Municipal Corporation Election - Maharashtra")
        self.assertEqual(scan.closed_reason(D(2026, 11, 22)), "weekend")
        self.assertEqual(scan.closed_reason(D(2026, 11, 8)), "weekend")          # Diwali Laxmi Pujan, Muhurat (Sunday)
        self.assertIsNone(scan.closed_reason(D(2026, 11, 23)))


class Universe(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_universe_command_writes_ns_symbols(self):
        out = os.path.join(self.d, "trader", "universe.txt")
        code, text, _ = run(["universe", "--out", out])
        self.assertEqual(code, 0)
        self.assertIn("NIFTY 200", text)
        with open(out, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 200)
        syms = [ln.split("|")[0] for ln in lines]
        self.assertIn("M&M.NS", syms)
        self.assertIn("BAJAJ-AUTO.NS", syms)
        self.assertTrue(all(re.match(symbols.NSE_RE, s) for s in syms))
        code, text, _ = run(["universe", "--universe", "nifty50", "--no-write", "--json"])
        doc = json.loads(text)
        self.assertEqual((doc["count"], doc["exchange"]), (50, "NSE"))
        code, text, _ = run(["universe", "--universe", "nifty500", "--no-write", "--json"])
        self.assertEqual(json.loads(text)["count"], len(symbols.universe("nifty500")))
        code, _, err = run(["universe", "--universe", "sensex", "--no-write"])
        self.assertEqual(code, 1)
        self.assertIn("unknown universe", err)

    def test_offline_nse_csvs(self):
        idx = os.path.join(self.d, "ind_test.csv")
        with open(idx, "w") as fh:
            fh.write("Company Name,Industry,Symbol,Series,ISIN Code\n"
                     "Mahindra & Mahindra Ltd.,Automobile and Auto Components,M&M,EQ,INE101A01026\n"
                     "Bajaj Auto Ltd.,Automobile and Auto Components,BAJAJ-AUTO,EQ,INE917I01010\n"
                     "Dummy HEG Ltd.,Capital Goods,DUMMYHEG,EQ,DUM545A01024\n")
        rows = scan.parse_nse_csv(idx)
        self.assertEqual([r["symbol"] for r in rows], ["M&M.NS", "BAJAJ-AUTO.NS"])
        eq = os.path.join(self.d, "EQUITY_L.csv")
        with open(eq, "w") as fh:
            fh.write("SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING\n"
                     "RELIANCE,Reliance Industries Limited,EQ,29-NOV-1995\nXYZBE,Some BE Stock,BE,01-JAN-2020\n")
        self.assertEqual([r["symbol"] for r in scan.parse_nse_csv(eq)], ["RELIANCE.NS"])
        out = os.path.join(self.d, "u.txt")
        code, text, _ = run(["universe", "--offline", idx, "--out", out])
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "M&M.NS|Mahindra & Mahindra Ltd.\nBAJAJ-AUTO.NS|Bajaj Auto Ltd.\n")

    def test_symbols_normalized_and_kept(self):
        syms, bad = scan.normalize_all(["m&m", "BAJAJ-AUTO.NS", " reliance ", "M%26M.NS", "TCS.BO", "RELIANCE.NS"])
        self.assertEqual(syms, ["M&M.NS", "BAJAJ-AUTO.NS", "RELIANCE.NS"])
        self.assertIn("BSE symbol", bad["TCS.BO"])
        txt = os.path.join(self.d, "list.txt")
        with open(txt, "w") as fh:
            fh.write("# mine\nM&M.NS|Mahindra & Mahindra Ltd.\nbajaj-auto\n\nM&M.NS\n")
        self.assertEqual(scan.symbols_from_file(txt), ["M&M.NS", "bajaj-auto", "M&M.NS"])
        js = os.path.join(self.d, "wl.json")
        with open(js, "w") as fh:
            json.dump({"hits": [{"symbol": "M&M.NS"}, {"symbol": "BAJAJ-AUTO.NS"}]}, fh)
        self.assertEqual(scan.symbols_from_file(js), ["M&M.NS", "BAJAJ-AUTO.NS"])
        off = scan.offline_symbols(FIX, ("5m",))
        self.assertEqual(len(off), 50)
        self.assertIn("M&M.NS", off)
        self.assertEqual(scan.universe_key("NIFTY 200"), "nifty200")
        self.assertEqual(scan.universe_key("n50"), "nifty50")


class Daily(unittest.TestCase):
    # closes through Mon 2026-11-23 (read on Wed 25 Nov, the next session after the 24 Nov holiday)
    EXPECT_25 = {
        "APOLLOHOSP.NS": ["breakout_20d", "breakout_52w"], "EICHERMOT.NS": ["breakout_20d"],
        "MAXHEALTH.NS": ["breakout_20d"], "TCS.NS": ["reclaim_ma20"],
        "ASIANPAINT.NS": ["bull_flag"], "BAJAJFINSV.NS": ["bull_flag"], "BAJFINANCE.NS": ["bull_flag"],
        "BSE.NS": ["bull_flag"], "HDFCBANK.NS": ["bull_flag"], "HDFCLIFE.NS": ["bull_flag"],
        "ICICIBANK.NS": ["bull_flag"], "INDIGO.NS": ["bull_flag"], "ITC.NS": ["bull_flag"],
        "JIOFIN.NS": ["bull_flag"], "NESTLEIND.NS": ["bull_flag"], "RELIANCE.NS": ["bull_flag"],
        "SBILIFE.NS": ["bull_flag"], "SBIN.NS": ["bull_flag"], "SHRIRAMFIN.NS": ["bull_flag"],
    }

    def scan_at(self, now, min_price=50, min_volume=0, min_turnover=10):
        return scan.scan_daily(DAILY, SYMS, scan.parse_now(now), min_price, min_volume, min_turnover)

    def test_setups_before_the_next_open(self):
        hits, counts, last = self.scan_at("2026-11-25 09:00")
        self.assertEqual(last, D(2026, 11, 23))
        self.assertEqual({h["symbol"]: h["setups"] for h in hits}, self.EXPECT_25)
        self.assertEqual(counts, {"requested": 50, "fetched": 50, "illiquid": 0, "short": 0, "stale": 0,
                                  "scanned": 50, "hits": 19})
        tcs = [h for h in hits if h["symbol"] == "TCS.NS"][0]
        self.assertEqual((tcs["price"], tcs["rsi"], tcs["close_date"], tcs["volume"]), (2460.0, 57.2, "2026-11-23", 7386320))
        self.assertEqual(tcs["name"], "Tata Consultancy Services Ltd.")
        self.assertEqual(tcs["turnover_cr"], 1817.03)
        # most rupees traded first
        traded = [h["price"] * h["volume"] for h in hits]
        self.assertEqual(traded, sorted(traded, reverse=True))
        self.assertEqual(hits[0]["symbol"], "HDFCBANK.NS")

    def test_rules_checked_by_hand(self):
        # APOLLOHOSP: the 23 Nov close is above the 20 closes before it and the 250 before it
        bars = scan.daily_bars(DAILY["APOLLOHOSP.NS"], scan.parse_now("2026-11-25 09:00"))
        c = [b.c for b in bars]
        self.assertEqual(c[-1], 9257.0)
        self.assertGreater(c[-1], max(c[-21:-1]))
        self.assertGreater(c[-1], max(c[-251:-1]))
        # TCS: closed under its 20-day average on 20 Nov, above it on 23 Nov
        c = [b.c for b in scan.daily_bars(DAILY["TCS.NS"], scan.parse_now("2026-11-25 09:00"))]
        self.assertLess(c[-2], sum(c[-21:-1]) / 20)
        self.assertGreater(c[-1], sum(c[-20:]) / 20)
        # HDFCBANK bull flag: +17.9 % from 30 Oct to 16 Nov, then the last 5 closes in a 4.6 % range
        c = [b.c for b in scan.daily_bars(DAILY["HDFCBANK.NS"], scan.parse_now("2026-11-25 09:00"))]
        self.assertAlmostEqual((c[-6] / c[-16] - 1) * 100, 17.85, places=1)
        self.assertAlmostEqual((max(c[-5:]) - min(c[-5:])) / c[-1] * 100, 4.63, places=1)

    def test_level_is_the_last_high_rounded_up_to_the_tick(self):
        hits, _, _ = self.scan_at("2026-11-25 09:00")
        for h in hits:
            last = scan.daily_bars(DAILY[h["symbol"]], scan.parse_now("2026-11-25 09:00"))[-1]
            self.assertEqual(h["level"], market.round_to_tick(last.h, "up"), h["symbol"])
            self.assertGreaterEqual(h["level"], last.h)
            self.assertIn("previous session high (2026-11-23)", h["level_basis"])

    def test_todays_bar_waits_for_the_1530_close(self):
        before = self.scan_at("2026-11-23 09:00")
        during = self.scan_at("2026-11-23 12:00")
        self.assertEqual(before, during)
        self.assertEqual(before[2], D(2026, 11, 20))
        self.assertEqual(self.scan_at("2026-11-23 15:29")[2], D(2026, 11, 20))
        self.assertEqual(self.scan_at("2026-11-23 15:30")[2], D(2026, 11, 23))
        names = {h["symbol"] for h in before[0]}
        self.assertIn("M&M.NS", names)                     # M&M broke its 20-day closing high on 20 Nov
        self.assertEqual(len(before[0]), 26)

    def test_holidays(self):
        # 24 Nov is a holiday: the latest closes are still 23 Nov's, nothing is invented for the 24th
        hits, counts, last = self.scan_at("2026-11-24 10:00")
        self.assertEqual(last, D(2026, 11, 23))
        self.assertEqual(len(hits), 19)
        # the daily bars skip 15-Jan-2026 (and every NSE holiday) entirely
        days = {DAILY["RELIANCE.NS"].date(i) for i in range(len(DAILY["RELIANCE.NS"]))}
        self.assertNotIn(D(2026, 1, 15), days)
        self.assertNotIn(D(2026, 11, 10), days)
        self.assertIn(D(2026, 1, 14), days)
        self.assertIn(D(2026, 1, 16), days)

    def test_liquidity_filter(self):
        hits, counts, _ = self.scan_at("2026-11-25 09:00", min_price=1000, min_turnover=500)
        self.assertEqual(counts["illiquid"], 38)
        self.assertEqual(counts["scanned"], 12)
        for h in hits:
            self.assertGreaterEqual(h["price"], 1000)

    def test_short_stale_and_empty_charts(self):
        base = DAILY["RELIANCE.NS"]
        short = base.tail(10)
        stale = base.slice(0, len(base) - 6)                # ends 6 sessions before 23 Nov
        empty = base.slice(0, 0)
        hits, counts, last = scan.scan_daily({"A.NS": short, "B.NS": stale, "C.NS": empty},
                                             ["A.NS", "B.NS", "C.NS", "GONE.NS"], scan.parse_now("2026-11-25 09:00"),
                                             50, 0, 10)
        self.assertEqual(hits, [])
        self.assertEqual((counts["fetched"], counts["short"], counts["stale"], counts["illiquid"], counts["scanned"]),
                         (3, 1, 1, 1, 0))
        self.assertIsNone(last)

    def test_rsi_is_wilders(self):
        self.assertIsNone(scan.rsi([1.0] * 10))
        self.assertEqual(scan.rsi([float(x) for x in range(1, 40)]), 100.0)
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                  46.28, 46.28]
        self.assertAlmostEqual(scan.rsi(closes), 70.46, places=1)


class Orb(unittest.TestCase):
    def scan_at(self, now, syms=None, or_minutes=15, min_price=50, min_volume_x=None):
        until = datetime.time(14, 30)
        day, cutoff = scan.orb_window(scan.parse_now(now), None, or_minutes, until)
        return scan.scan_orb(FIVE, syms or SYMS, day, cutoff, or_minutes, min_price, 0, min_volume_x)

    def test_the_worked_example_at_1015(self):
        hits, counts, failed = self.scan_at("2026-11-23 10:15")
        self.assertEqual([h["symbol"] for h in hits], ["TECHM.NS", "HINDUNILVR.NS", "TCS.NS", "INFY.NS", "HCLTECH.NS"])
        self.assertEqual([h["at"] for h in hits], ["9:40 AM", "9:45 AM", "9:45 AM", "9:50 AM", "10:10 AM"])
        self.assertEqual(counts["scanned"], 50)
        self.assertEqual(counts["unusable"], 0)
        self.assertEqual(failed, {})
        tcs = [h for h in hits if h["symbol"] == "TCS.NS"][0]
        self.assertEqual(tcs, {"symbol": "TCS.NS", "setups": ["orb"], "price": 2443.5, "at": "9:45 AM",
                               "close_time": "09:45", "bar_start": "09:40", "bar_index": 5, "or_high": 2433.7,
                               "or_low": 2405.0, "pct_over": 0.4, "volume_x": 1.0})

    def test_a_broad_morning(self):
        hits, counts, _ = self.scan_at("2026-11-20 10:15")
        self.assertEqual(len(hits), 27)
        self.assertEqual(len(self.scan_at("2026-11-20 11:00")[0]), 31)
        self.assertEqual(len(self.scan_at("2026-11-20 09:35")[0]), 13)     # the 09:30 bar, closed at 09:35
        self.assertEqual(self.scan_at("2026-11-23 09:35")[0], [])

    def test_the_range_is_the_0915_0920_0925_bars(self):
        day = D(2026, 11, 23)
        bars = scan.session_bars(FIVE["TCS.NS"], day, ist(2026, 11, 23, 9, 30))
        self.assertEqual([scan.hm(b["start"]) for b in bars], ["09:15", "09:20", "09:25"])
        self.assertEqual(max(b["h"] for b in bars), 2433.7)
        self.assertEqual(min(b["l"] for b in bars), 2405.0)
        self.assertEqual(scan.slot(day, 0), ist(2026, 11, 23, 9, 15))
        self.assertEqual(scan.slot(day, 74), ist(2026, 11, 23, 15, 25))

    def test_in_progress_bar(self):
        self.assertEqual(self.scan_at("2026-11-23 09:44", syms=["TCS.NS"])[0], [])   # the 09:40 bar ends at 09:45
        self.assertEqual(self.scan_at("2026-11-23 09:45", syms=["TCS.NS"])[0][0]["at"], "9:45 AM")
        hits = self.scan_at("2026-11-23 14:29", syms=["TCS.NS"])[0]
        self.assertEqual(hits[0]["price"], 2443.5)                                     # still the first close above

    def test_volume_and_30_minute_range(self):
        hits, _, _ = self.scan_at("2026-11-23 10:15", min_volume_x=1.2)
        self.assertEqual([(h["symbol"], h["at"], h["volume_x"]) for h in hits],
                         [("HINDUNILVR.NS", "9:45 AM", 1.92), ("TECHM.NS", "9:45 AM", 1.55), ("TCS.NS", "9:55 AM", 1.22)])
        hits, _, _ = self.scan_at("2026-11-23 10:15", or_minutes=30)
        self.assertEqual([(h["symbol"], h["at"]) for h in hits],
                         [("INFY.NS", "9:50 AM"), ("TCS.NS", "9:50 AM"), ("TECHM.NS", "10:05 AM"), ("HCLTECH.NS", "10:10 AM")])
        self.assertEqual([h["or_high"] for h in hits if h["symbol"] == "TCS.NS"], [2443.6])

    def test_a_provider_gap_makes_a_chart_unusable(self):
        # on 23 Nov Moneycontrol's 5-minute data for 7 NIFTY names stops at 13:35
        hits, counts, _ = self.scan_at("2026-11-23 14:00")
        self.assertEqual(counts["unusable"], 7)
        self.assertEqual(counts["scanned"], 43)
        day = D(2026, 11, 23)
        cut = ist(2026, 11, 23, 14, 0)
        self.assertFalse(scan.usable(scan.session_bars(FIVE["ADANIENT.NS"], day, cut), day, cut, 3))
        self.assertTrue(scan.usable(scan.session_bars(FIVE["M&M.NS"], day, cut), day, cut, 3))

    def test_off_grid_and_out_of_session_bars_are_dropped(self):
        s = FIVE["TCS.NS"].session(D(2026, 11, 23))
        s.t = list(s.t)
        s.t[4] += 37                                              # a tick off the 5-minute grid
        bars = scan.session_bars(s, D(2026, 11, 23), ist(2026, 11, 23, 10, 0))
        self.assertNotIn("09:35", [scan.hm(b["start"]) for b in bars])
        self.assertFalse(scan.usable(bars, D(2026, 11, 23), ist(2026, 11, 23, 10, 0), 3))

    def test_stage_one_flag_is_gone_but_counts_keep_their_keys(self):
        _, counts, _ = self.scan_at("2026-11-23 10:15")
        for k in ("requested", "fetched", "unusable", "illiquid", "scanned", "candidates", "confirmed",
                  "unconfirmed", "hits"):
            self.assertIn(k, counts)
        self.assertEqual(counts["unconfirmed"], 0)

    def test_window_boundaries(self):
        until = datetime.time(14, 30)

        def msg(now, at=None, until=until, or_minutes=15):
            with self.assertRaises(scan.ScanError) as cm:
                scan.orb_window(scan.parse_now(now), at, or_minutes, until)
            return str(cm.exception)

        def ok(now, at=None):
            return scan.orb_window(scan.parse_now(now), at, 15, until)

        self.assertIn("Run orb again after 9:35 AM", msg("2026-11-23 09:14"))
        self.assertIn("Run orb again after 9:35 AM", msg("2026-11-23 09:15"))
        self.assertIn("runs 9:15 to 9:30", msg("2026-11-23 09:30"))
        self.assertIn("Run orb again after 9:35 AM", msg("2026-11-23 09:34"))
        self.assertEqual(ok("2026-11-23 09:35"), (D(2026, 11, 23), ist(2026, 11, 23, 9, 35)))
        self.assertEqual(ok("2026-11-23 14:29")[1], ist(2026, 11, 23, 14, 29))
        self.assertIn("expired", msg("2026-11-23 14:30"))                       # the entry window is shut at 14:30
        self.assertIn("flat by 15:05", msg("2026-11-23 15:15"))         # market.flat_by(23 Nov) = 15:05
        self.assertIn("flat by 15:15", msg("2026-12-08 14:30"))         # from 7-Dec-2026 it is 15:15 again
        self.assertEqual(ok("2026-12-08 14:29")[1], ist(2026, 12, 8, 14, 29))
        self.assertIn("NSE closed at 3:30 PM IST", msg("2026-11-23 15:30", until=None))
        self.assertIn("expired", msg("2026-11-23 11:30", until=datetime.time(11, 0)))
        self.assertIn("NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev", msg("2026-11-24 10:15"))
        self.assertIn("next session is Wed 2026-11-25", msg("2026-11-24 10:15"))
        self.assertIn("Municipal Corporation Election", msg("2026-01-15 10:15"))
        self.assertIn("weekend", msg("2026-11-22 10:15"))
        self.assertIn("later than now", msg("2026-11-23 10:00", at=datetime.time(10, 15)))
        self.assertIn("after the 3:30 PM IST close", msg("2026-11-23 17:00", at=datetime.time(15, 45)))
        self.assertEqual(ok("2026-11-23 16:30", at=datetime.time(10, 15)), (D(2026, 11, 23), ist(2026, 11, 23, 10, 15)))
        with self.assertRaises(scan.ScanError):
            scan.orb_window(scan.parse_now("2026-11-23 10:15"), None, 7, until)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.t = os.path.join(self.d, "trader")
        self.wl = os.path.join(self.t, "watchlist.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_orb_end_to_end_and_the_watchlist_shape(self):
        code, text, err = run(["orb", "--offline", FIX, "--now", "2026-11-23 10:15", "--out", self.wl])
        self.assertEqual(code, 0, err)
        self.assertIn("Opening-range breakout scan, Mon 2026-11-23 10:15 AM IST: 15-minute range (9:15 to 9:30)", text)
        self.assertIn("Fetched 50 of 50 charts; 50 usable.", text)
        self.assertIn("coverage 100.0%", text)
        self.assertIn("captured from Moneycontrol", text)
        self.assertIn("5 of 50 charts closed above their opening-range high by 10:15 AM", text)
        self.assertRegex(text, r"9:45 AM  TCS\.NS +₹2,443\.50  range 2,405\.00 to 2,433\.70  \+0\.40% over")
        self.assertIn("every day trade is flat by 15:05 IST", text)   # closing-auction rules until 4-Dec-2026
        self.assertIn("not a list of stocks to buy", text)
        self.assertIn("not investment advice", text)
        self.assertIn("5-minute bars 50/50", err)                    # the progress line
        doc = self.read(self.wl)
        # every key of the US watchlist is still there
        for k in ("created_by", "created_at", "mode", "as_of", "universe", "scanned", "failed", "unconfirmed",
                  "source", "or_minutes", "interval", "filters", "note", "hits"):
            self.assertIn(k, doc)
        self.assertEqual({k: doc[k] for k in ("created_by", "created_at", "mode", "as_of", "universe", "scanned",
                                              "failed", "source", "or_minutes", "interval")},
                         {"created_by": "trader-scanner", "created_at": "2026-11-23T10:15:00+05:30", "mode": "orb",
                          "as_of": "2026-11-23 10:15 IST", "universe": 50, "scanned": 50, "failed": 0,
                          "source": "fixture", "or_minutes": 15, "interval": "5m"})
        self.assertEqual((doc["currency"], doc["exchange"], doc["timezone"], doc["range"], doc["no_entries_after"],
                          doc["flat_by"]), ("INR", "NSE", "IST", "09:15-09:30", "14:30", "15:05"))
        self.assertEqual(doc["providers"], {"fixture": 50})
        self.assertEqual(doc["coverage_pct"], 100.0)
        tcs = [h for h in doc["hits"] if h["symbol"] == "TCS.NS"][0]
        self.assertEqual({k: tcs[k] for k in ("symbol", "setups", "price", "at", "bar_start", "bar_index", "or_high",
                                              "or_low", "pct_over")},
                         {"symbol": "TCS.NS", "setups": ["orb"], "price": 2443.5, "at": "9:45 AM", "bar_start": "09:40",
                          "bar_index": 5, "or_high": 2433.7, "or_low": 2405.0, "pct_over": 0.4})
        self.assertEqual(tcs["industry"], "Information Technology")

        # the hits read back as a watchlist; an offline replay with --at instead of --now
        code, text, _ = run(["orb", "--offline", FIX, "--at", "10:15", "--watchlist", self.wl, "--json", "--no-write"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], len(out["hits"])), (5, 5, 5))
        self.assertEqual(out["as_of"], "2026-11-23 10:15 IST")

    def test_data_layer_fixtures_and_symbol_round_trips(self):
        # no --offline: nsetrader.data reads $NSETRADER_FIXTURES (the fixture provider), symbols kept as given
        code, text, err = run(["orb", "--now", "2026-11-23 10:15", "--symbols", "TCS.NS,M&M.NS,bajaj-auto,TCS.BO",
                               "--json", "--no-write"], NSETRADER_FIXTURES=FIX)
        self.assertEqual(code, 0, err)
        out = json.loads(text)
        self.assertEqual(out["universe"], 4)
        self.assertEqual(out["scanned"], 3)
        self.assertEqual(out["failed"], 1)
        self.assertIn("BSE symbol", out["failures"]["TCS.BO"])
        self.assertEqual([h["symbol"] for h in out["hits"]], ["TCS.NS"])
        code, text, _ = run(["daily", "--now", "2026-11-23 09:00", "--symbols", "M&M.NS,BAJAJ-AUTO.NS", "--json",
                             "--no-write"], NSETRADER_FIXTURES=FIX)
        out = json.loads(text)
        self.assertEqual([h["symbol"] for h in out["hits"]], ["M&M.NS"])
        self.assertEqual(out["hits"][0]["name"], "Mahindra & Mahindra Ltd.")

    def test_the_first_line_names_the_providers_the_data_layer_will_use(self):
        code, text, err = run(["orb", "--now", "2026-11-23 10:15", "--symbols", "TCS.NS", "--no-write"],
                              NSETRADER_FIXTURES=FIX, NSETRADER_PROVIDERS=None)
        self.assertEqual(code, 0, err)
        self.assertIn("Fetching 5-minute bars for 1 symbols (saved fixtures, no network)...", err)
        self.assertNotIn("yahoo", err.split("\n")[0])
        self.assertEqual(scan.provider_label("1d", "moneycontrol"), "data layer: moneycontrol")
        old = {k: os.environ.pop(k, None) for k in ("NSETRADER_FIXTURES", "NSETRADER_PROVIDERS")}
        try:
            # Yahoo left the default list on 2026-12-01 (HTTP 429 from this network); it runs only when named
            self.assertEqual(scan.provider_label("1d"), "data layer: moneycontrol, nse-bhavcopy")
            self.assertEqual(scan.provider_label("5m"), "data layer: moneycontrol")
            os.environ["NSETRADER_PROVIDERS"] = "moneycontrol"
            self.assertEqual(scan.provider_label("5m"), "data layer: moneycontrol")
        finally:
            os.environ.pop("NSETRADER_PROVIDERS", None)
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v

    def test_default_daily_universe_is_nifty200_and_coverage_is_said(self):
        code, text, err = run(["daily", "--now", "2026-11-25 09:00", "--out", self.wl], NSETRADER_FIXTURES=FIX)
        self.assertEqual(code, 0, err)
        self.assertIn("(NIFTY 200, about 2 years of daily bars)", text)
        self.assertIn("Fetched 50 of 200 charts (150 failed or had no data)", text)
        self.assertIn("coverage 25.0%", text)
        doc = self.read(self.wl)
        self.assertEqual((doc["mode"], doc["universe"], doc["universe_name"], doc["scanned"], doc["failed"]),
                         ("daily", 200, "nifty200", 50, 150))
        self.assertEqual(doc["as_of"], "2026-11-23 close")
        self.assertEqual(len(doc["hits"]), 19)
        self.assertEqual(len(doc["failures"]), 100)               # capped
        self.assertEqual(doc["filters"], {"min_price": 50.0, "min_volume": 0, "min_turnover_cr": 10.0})
        for k in ("created_by", "created_at", "mode", "as_of", "universe", "scanned", "failed", "source", "filters",
                  "note", "hits"):
            self.assertIn(k, doc)

    def test_plain_messages_and_exit_codes(self):
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-11-24 10:15", "--out", self.wl])
        self.assertEqual(code, 1)
        self.assertIn("No session on Tue 2026-11-24 (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev)", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(os.path.exists(self.wl))
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-01-15 10:15"])
        self.assertIn("Municipal Corporation Election", err)
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-11-23 09:20", "--out", self.wl])
        self.assertIn("after 9:35 AM", err)
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-11-23 14:30", "--out", self.wl])
        self.assertIn("expired", err)
        os.makedirs(self.t)
        cfg = os.path.join(self.t, "config.json")
        with open(cfg, "w") as fh:
            json.dump({"no_entries_after": "10:00"}, fh)
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-11-23 10:15", "--config", cfg])
        self.assertEqual(code, 1)
        self.assertIn("expired", err)
        with open(cfg, "w") as fh:
            json.dump({"no_entries_after": "15:30"}, fh)               # a US-style value: capped at the flat-by
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-11-23 15:20", "--config", cfg])
        self.assertIn("at or after 15:05", err)                     # 23 Nov's flat-by caps the config
        code, _, err = run(["orb", "--offline", FIX, "--now", "2026-11-23 15:06", "--config", cfg])
        self.assertIn("at or after 15:05", err)
        code, _, err = run(["orb", "--offline", FIX])
        self.assertIn("--at HH:MM", err)
        code, text, _ = run(["orb", "--offline", FIX, "--now", "2026-11-23 09:40", "--symbols", "TCS.NS",
                             "--out", self.wl])
        self.assertEqual(code, 1)                                   # no breakout yet, but the empty list is written
        self.assertIn("No chart closed above its opening-range high by 9:40 AM", text)
        self.assertEqual(self.read(self.wl)["hits"], [])
        code, _, err = run(["daily", "--universe", os.path.join(self.d, "nope.txt")])
        self.assertEqual(code, 1)
        self.assertIn("scan.py universe", err)
        code, _, err = run(["daily", "--universe", "sensex"])
        self.assertIn("--universe wants nifty50", err)
        code, _, err = run(["daily", "--offline", os.path.join(self.d, "nothing-here")])
        self.assertIn("no offline file", err)
        empty = os.path.join(self.d, "empty")
        os.makedirs(empty)
        code, _, err = run(["daily", "--offline", empty])
        self.assertEqual(code, 1)
        self.assertIn("no saved charts", err)

    def test_offline_single_file_and_limit(self):
        one = os.path.join(FIX, "M&M.NS_1d.json.gz")
        code, text, _ = run(["daily", "--offline", one, "--now", "2026-11-23 09:00", "--json", "--no-write"])
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"]), (1, 1))
        self.assertEqual(out["hits"][0]["symbol"], "M&M.NS")
        self.assertEqual(out["hits"][0]["setups"], ["breakout_20d"])
        code, text, _ = run(["daily", "--offline", FIX, "--limit", "3", "--now", "2026-11-23 09:00", "--json",
                             "--no-write"])
        self.assertEqual(json.loads(text)["universe"], 3)

    def test_daily_text_and_json(self):
        code, text, _ = run(["daily", "--offline", FIX, "--now", "2026-11-25 09:00", "--no-write", "--show", "3"])
        self.assertEqual(code, 0)
        self.assertIn("Daily scan, Wed 2026-11-25 09:00 IST, closes through 2026-11-23", text)
        self.assertIn("19 charts matched a setup: 3 20-day closing-high breakout, 1 52-week closing-high breakout, "
                      "15 bull flag, 1 reclaimed the 20-day average.", text)
        self.assertRegex(text, r"HDFCBANK\.NS +₹817\.80  RSI  65\.2  bull flag")
        self.assertIn("... and 16 more", text)
        self.assertIn("₹50+, median daily turnover ₹10 crore+", text)
        code, text, _ = run(["daily", "--offline", FIX, "--now", "2026-11-25 09:00", "--json", "--no-write"])
        out = json.loads(text)
        self.assertEqual(out["note"], "A scan is a list of charts that match a rule, not a list of stocks to buy.")
        self.assertEqual(out["counts"]["hits"], 19)
        self.assertEqual(out["currency"], "INR")


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-scanner\ndescription: >-\n"))
        self.assertIn("\nargument-hint:", text.split("\n---\n")[0])
        self.assertGreater(len(text.splitlines()), 80)
        low = " ".join(text.lower().split())
        for must in ("matched a rule", "not a list of stocks to buy", "nifty 200", "nifty 50", ".ns", "ist",
                     "09:15", "09:30", "14:30", "15:15", "m&m.ns", "bajaj-auto.ns", "tcs.ns", "₹2,443.50",
                     "never places", "/trader-news", "/trader-entry", "coverage"):
            self.assertTrue(must in low, must)
        for never in ("—", "tick " + "by tick", "real " + "time", "nyse", "new york",
                      "nasdaq", "yahoo spark"):
            self.assertFalse(never in low, never)
        self.assertIsNone(re.search(r"\$\d", text))              # rupees, not dollars
        # every safety rule of the pack is kept, word for word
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
    def test_daily_scan_nifty50_live(self):
        d = tempfile.mkdtemp()
        try:
            code, text, err = run(["daily", "--universe", "nifty50", "--out", os.path.join(d, "w.json")],
                                  NSETRADER_FIXTURES=None, NSETRADER_CACHE=d)
            self.assertIn("Fetched", text, err)
            with open(os.path.join(d, "w.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertGreaterEqual(doc["coverage_pct"], 90.0)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
