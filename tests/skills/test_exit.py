"""trader-exit (NSE) tests. Offline, clock pinned with --now / $NSETRADER_NOW.

Fixtures (real Moneycontrol 5-minute bars, captured 2026-11-24 through nsetrader.data):
  tests/fixtures/skills/trader-exit/M&M.NS_5m.json.gz         sessions 2026-11-18 and 2026-11-19
  tests/fixtures/skills/trader-exit/BAJAJ-AUTO.NS_5m.json.gz  session 2026-11-19
  captured with
    python3 -c "from nsetrader import data; s = data.get_series('M&M.NS', '5m', 130, providers=['moneycontrol'],
                use_cache=False); data.write_fixture(s, OUT)"  (then cut to those sessions with Series.slice)
  tick_sizes_nse.json / tick_sizes_flat.json: pinned tick tables (the NSE price bands, and the flat
  Rs 0.05 fallback) so the numbers here do not move when nsetrader/data/tick_sizes.json is refreshed.

The flat-by is market.flat_by(session): 15:15, but 15:05 on sessions before 2026-12-07 (closing auction:
stocks with derivatives stop continuous trading at 15:15 and brokers square MIS off from 15:05). The
15:15 boundaries are tested on Tue 2026-12-08, the 15:05 rule on the example day.

The worked example: M&M.NS on Thu 2026-11-19. Opening range 09:15-09:30 is 3,354.80 to 3,401.40; the
09:30 bar (bar 3) closes at 3,405.00, so the entry is 3,405.00 at 09:35 IST.
"""

import importlib.util
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, ".claude", "skills", "trader-exit")
FIX = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-exit")
MM = os.path.join(FIX, "M&M.NS_5m.json.gz")
TICKS_NSE = os.path.join(FIX, "tick_sizes_nse.json")
TICKS_FLAT = os.path.join(FIX, "tick_sizes_flat.json")


def _load():
    spec = importlib.util.spec_from_file_location("nse_skill_trader_exit", os.path.join(SKILL, "exit.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


exitp = _load()
market = exitp.market

ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None


def setUpModule():
    global _cache_dir
    for k in ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="nse-exit-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir      # nothing in these tests writes the project's .cache/
    market.reload_tick_sizes(TICKS_NSE)


def tearDownModule():
    market.reload_tick_sizes(market.TICK_FILE)
    for k in ENV_KEYS:
        os.environ.pop(k, None)
        if _saved_env.get(k) is not None:
            os.environ[k] = _saved_env[k]
    shutil.rmtree(_cache_dir, ignore_errors=True)


# trader/plan.json for the M&M.NS example, exactly as trader-exit writes it (the US keys, NSE values)
MM_PLAN = {"created_by": "trader-exit", "symbol": "M&M.NS", "side": "buy", "date": "2026-11-19", "setup": "orb",
           "entry": 3405.0, "entry_time": "09:35", "entry_bar": 3, "interval": "5m",
           "opening_range": {"high": 3401.4, "low": 3354.8, "minutes": 15},
           "stop": 3378.1, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
           "target": 3431.9, "target_r": 1.0, "target_label": "1R (one times the risk)",
           "risk_per_share": 26.9, "reward_risk": 1.0, "flat_by": "15:05",
           "exchange": "NSE", "currency": "INR", "product": "MIS", "timezone": "IST", "tick_size": 0.1}
# what trader-entry writes when M&M.NS triggers (its shape; "time" is the trigger bar's close, IST)
MM_ENTRY = {"created_by": "trader-entry", "symbol": "M&M.NS", "setup": "orb", "side": "buy", "date": "2026-11-19",
            "status": "triggered", "time": "09:35", "bar_start": "09:30", "bar_index": 3, "price": 3405.0,
            "level": 3401.4, "interval": "5m", "opening_range": {"high": 3401.4, "low": 3354.8, "minutes": 15},
            "source": "moneycontrol", "checked_at": "2026-11-19T09:35:20+05:30"}
US_KEYS = ("created_by", "symbol", "side", "date", "setup", "entry", "entry_time", "entry_bar", "interval",
           "opening_range", "stop", "stop_rule", "stop_label", "target", "target_r", "target_label",
           "risk_per_share", "reward_risk", "flat_by", "stop_detail", "created_at", "note")
SAFETY = """## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
"""


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = exitp.main(argv)
    return code, out.getvalue(), err.getvalue()


def c(entry_px, stop, target="2R", oh=3401.40, ol=3354.80, atr=None, n=None):
    sr, sp = exitp.parse_stop(stop)
    tr, tp = exitp.parse_target(target)
    return exitp.compute(entry_px, sr, sp, tr, tp, oh, ol, atr, n)


class Math(unittest.TestCase):
    def test_the_example_or_mid_1r(self):
        p = c(3405.00, "or-mid", "1R")
        self.assertEqual(p["stop"], Decimal("3378.10"))          # (3401.40 + 3354.80) / 2, already on the tick
        self.assertEqual(p["risk"], Decimal("26.90"))
        self.assertEqual(p["target"], Decimal("3431.90"))
        self.assertEqual(p["reward_risk"], Decimal("1.00"))
        self.assertEqual(p["target_label"], "1R (one times the risk)")
        self.assertEqual(p["stop_detail"], "(₹3,401.40 + ₹3,354.80) / 2 = ₹3,378.10")
        self.assertEqual(p["tick"], Decimal("0.1"))

    def test_the_default_2r(self):
        p = c(3405.00, "or-mid")
        self.assertEqual(p["target"], Decimal("3458.80"))
        self.assertEqual(p["target_label"], "2R (two times the risk)")
        self.assertEqual(p["target_detail"], "₹3,405.00 + 2 x ₹26.90 = ₹3,458.80")

    def test_feed_floats_give_the_same_rupees(self):
        p = c(3404.9999999999995, "or-mid", "1R", 3401.4000000000001, 3354.7999999999997)
        self.assertEqual((p["entry"], p["stop"], p["target"]), (Decimal("3405.00"), Decimal("3378.10"), Decimal("3431.90")))
        self.assertEqual(p["entry_note"], "")

    def test_other_stops(self):
        p = c(3405.00, "or-low")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("3354.80"), Decimal("50.20"), Decimal("3505.40")))
        p = c(3405.00, "price:3378.19")
        self.assertEqual(p["stop"], Decimal("3378.10"))             # down to the 0.10 tick, away from the entry
        self.assertIn("rounded down to the ₹0.10 tick", p["stop_detail"])
        p = c(3405.00, "price:₹3,378.10")
        self.assertEqual(p["stop"], Decimal("3378.10"))
        p = c(3405.00, "pct:1")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("3370.90"), Decimal("34.10"), Decimal("3473.20")))
        p = c(3405.00, "atr:1.5", atr=24.05, n=4)
        self.assertEqual(p["stop"], Decimal("3368.90"))             # 3405 - 36.075 = 3368.925, down to 3368.90
        self.assertEqual(p["stop_label"], "1.5 x ATR(4) under the entry")
        self.assertIn("(fewer than 14 so far)", p["stop_detail"])

    def test_tick_directions_on_every_band(self):
        # BAJAJ-AUTO.NS at 10,545: the Rs 1 band. Stop and target round DOWN.
        p = c(10545, "price:10486.6", "1.5R")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("10486.00"), Decimal("59.00"), Decimal("10633.00")))
        self.assertIn("rounded down to the ₹1 tick", p["target_detail"])
        self.assertEqual(p["target_r"], Decimal("1.5"))
        self.assertEqual(p["reward_risk"], Decimal("1.49"))         # 88 / 59 after the target rounded down
        # under Rs 250 the tick is 0.01; a 2R target that crosses 250 rounds on the 0.05 grid
        p = c(199.99, "pct:1", "2R")
        self.assertEqual((p["stop"], p["target"]), (Decimal("197.99"), Decimal("203.99")))
        p = c(246.01, "price:244", "2R")
        self.assertEqual(p["target"], Decimal("250.00"))            # 250.03 -> 250.00 on the 0.05 band
        # the entry rounds UP to the tick (a buy-above trigger)
        p = c(2456.03, "pct:1", "1R")
        self.assertEqual(p["entry"], Decimal("2456.10"))
        self.assertIn("rounded up to ₹2,456.10", p["entry_note"])
        # with the flat Rs 0.05 fallback table (no tick_sizes.json) the same BAJAJ-AUTO plan moves
        market.reload_tick_sizes(TICKS_FLAT)
        try:
            p = c(10545, "price:10486.6", "1.5R")
            self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("10486.60"), Decimal("58.40"), Decimal("10632.60")))
            self.assertEqual(market.tick_size(10545), 0.05)
        finally:
            market.reload_tick_sizes(TICKS_NSE)

    def test_target_price_and_rounding(self):
        p = c(3405.00, "or-mid", "price:3440.07")
        self.assertEqual(p["target"], Decimal("3440.00"))
        self.assertEqual(p["reward_risk"], Decimal("1.30"))
        self.assertEqual(p["target_label"], "your price (1.3R)")
        self.assertEqual(p["target_r"], Decimal("1.30"))
        p = c(100, "price:99.01", "1.5R", None, None)
        self.assertEqual(p["target"], Decimal("101.48"))            # 101.485 rounds DOWN on the 0.01 tick

    def test_refusals_say_why(self):
        cases = [("price:3405", "2R", "at or above the entry"),
                 ("price:3410", "2R", "at or above the entry"),
                 ("or-mid", "price:3405", "at or below the entry"),
                 ("price:3404.90", "2R", "too tight to survive the spread"),
                 ("pct:0.04", "2R", "too tight to survive the spread")]
        for stop, target, why in cases:
            with self.assertRaises(exitp.PlanError) as cm:
                c(3405.00, stop, target)
            self.assertIn(why, str(cm.exception), stop)
        # 0.05% of 3,405 is 1.7025: a 1.80 risk is allowed, 1.70 is not
        self.assertEqual(c(3405.00, "price:3403.20")["risk"], Decimal("1.80"))
        with self.assertRaises(exitp.PlanError):
            c(3405.00, "price:3403.30")
        with self.assertRaises(exitp.PlanError):
            c(3370.00, "or-mid")                                     # the midpoint is above this entry
        with self.assertRaises(exitp.PlanError) as cm:
            c(3405.00, "or-mid", "0.001R")                           # rounds down onto the entry
        self.assertIn("at or below the entry", str(cm.exception))
        for bad in ("mid-ish", "pct:100", "price:0", "atr:-1"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_stop(bad)
        for bad in ("0R", "R", "lots", "price:x"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_target(bad)
        with self.assertRaises(exitp.PlanError):
            c(3405.00, "or-mid", oh=None, ol=None)
        with self.assertRaises(exitp.PlanError):
            c(3405.00, "or-mid", oh=3354.80, ol=3401.40)

    def test_rupee_formatting(self):
        self.assertEqual(exitp.money(123456.7), "₹1,23,456.70")
        self.assertEqual(exitp.money_exact(Decimal("3378.125")), "₹3,378.125")
        self.assertEqual(exitp.money_exact(Decimal("3378.1")), "₹3,378.10")


class Bars(unittest.TestCase):
    def setUp(self):
        self.s = exitp.load_series("M&M.NS", "5m", exitp.datetime.date(2026, 11, 19), MM)
        self.day = exitp.datetime.date(2026, 11, 19)

    def test_atr_on_the_session_bars(self):
        bars = exitp.session_bars(self.s, self.day, "5m", upto_slot=3)
        self.assertEqual(len(bars), 4)                              # 09:15, 09:20, 09:25 and the 09:30 entry bar
        trs, prev = [], None
        for b in bars:
            r = b["h"] - b["l"]
            if prev is not None:
                r = max(r, abs(b["h"] - prev), abs(b["l"] - prev))
            trs.append(r)
            prev = b["c"]
        self.assertAlmostEqual(trs[0], 3399.0 - 3354.8, places=6)  # the first bar: no overnight gap
        atr, n = exitp.atr_of(bars)
        self.assertEqual(n, 4)
        self.assertAlmostEqual(atr, 24.05, places=6)
        all_bars = exitp.session_bars(self.s, self.day, "5m")
        self.assertEqual(len(all_bars), 73)                         # 09:15 ... 15:15 (the provider has no 15:20/15:25)
        self.assertEqual(exitp.atr_of(all_bars)[1], 14)

    def test_only_closed_bars_of_that_day(self):
        at = exitp.parse_now("2026-11-19 09:40")
        self.assertEqual(len(exitp.session_bars(self.s, self.day, "5m", now=at)), 5)   # the 09:35 bar ends 09:40
        at = exitp.parse_now("2026-11-19 09:39")
        self.assertEqual(len(exitp.session_bars(self.s, self.day, "5m", now=at)), 4)
        self.assertEqual(len(exitp.session_bars(self.s, exitp.datetime.date(2026, 11, 18), "5m")), 73)
        self.assertEqual(exitp.session_bars(self.s, exitp.datetime.date(2026, 11, 24), "5m"), [])  # NSE holiday

    def test_the_file_must_be_the_symbol(self):
        with self.assertRaises(exitp.PlanError) as cm:
            exitp.load_series("BAJAJ-AUTO.NS", "5m", self.day, MM)
        self.assertIn("holds M&M.NS, not BAJAJ-AUTO.NS", str(cm.exception))
        with self.assertRaises(exitp.PlanError) as cm:
            exitp.load_series("M&M.NS", "1m", self.day, MM)
        self.assertIn("5m bars, not 1m", str(cm.exception))
        s = exitp.load_series("BAJAJ-AUTO.NS", "5m", self.day, FIX)  # a folder works too
        self.assertEqual(s.symbol, "BAJAJ-AUTO.NS")


class Clock(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("NSETRADER_NOW", None)

    def test_now_is_ist(self):
        n = exitp.parse_now("2026-11-19 09:36")
        self.assertEqual((n.hour, n.minute, n.utcoffset().total_seconds()), (9, 36, 19800))
        self.assertEqual(exitp.parse_now("2026-11-19T04:06:00Z"), n)
        self.assertEqual(exitp.parse_now("2026-11-19 09:36 IST"), n)
        os.environ["NSETRADER_NOW"] = "2026-11-19 09:36"
        self.assertEqual(exitp.parse_now(None), n)
        self.assertEqual(exitp.parse_now("10:05").date().isoformat(), "2026-11-19")
        with self.assertRaises(exitp.PlanError):
            exitp.parse_now("Thursday")

    def test_clock_times(self):
        t = exitp.datetime.time
        self.assertEqual(exitp.parse_clock("09:35", "x"), t(9, 35))
        self.assertEqual(exitp.parse_clock("9:35 AM", "x"), t(9, 35))
        self.assertEqual(exitp.parse_clock("3:10", "x"), t(15, 10))     # bare 1 to 8 o'clock is p.m.
        self.assertEqual(exitp.parse_clock("3:10 PM", "x"), t(15, 10))
        self.assertEqual(exitp.parse_clock("12:30", "x"), t(12, 30))
        self.assertEqual(exitp.parse_clock("15:15 IST", "x"), t(15, 15))
        for bad in ("noon", "25:00", "9.35", "13:00 PM"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_clock(bad, "x")

    def test_holidays_and_weekends_are_refused(self):
        now = exitp.parse_now("2026-11-23 10:00")
        for d, words in (("2026-11-24", "NSE holiday (Prakash Gurpurb Sri Guru Nanak Dev)"),
                         ("2026-01-15", "NSE holiday (Municipal Corporation Election - Maharashtra)"),
                         ("2026-11-21", "Saturday: NSE is closed on weekends"),
                         ("2026-11-08", "weekends")):
            with self.assertRaises(exitp.PlanError) as cm:
                exitp.plan_day({"date": d}, now)
            self.assertIn(words, str(cm.exception), d)
        with self.assertRaises(exitp.PlanError) as cm:
            exitp.plan_day({"date": "2026-11-24"}, now)
        self.assertIn("next NSE session is Wed 2026-11-25", str(cm.exception))
        self.assertEqual(exitp.plan_day({"date": "2026-01-16"}, now)[0].isoformat(), "2026-01-16")

    def test_no_date_means_the_next_session_when_today_is_shut(self):
        day, w = exitp.plan_day({"date": None}, exitp.parse_now("2026-11-24 10:00"))   # Gurpurb holiday
        self.assertEqual(day.isoformat(), "2026-11-25")
        self.assertIn("NSE holiday", w[0])
        day, w = exitp.plan_day({"date": None}, exitp.parse_now("2026-11-23 15:04"))
        self.assertEqual((day.isoformat(), w), ("2026-11-23", []))
        day, w = exitp.plan_day({"date": None}, exitp.parse_now("2026-11-23 15:05"))
        self.assertEqual(day.isoformat(), "2026-11-25")              # past the 15:05 flat-by, and 24-Nov is a holiday
        self.assertIn("past its 15:05 flat-by", w[0])
        day, w = exitp.plan_day({"date": None}, exitp.parse_now("2026-12-08 15:14"))
        self.assertEqual((day.isoformat(), w), ("2026-12-08", []))
        day, w = exitp.plan_day({"date": None}, exitp.parse_now("2026-12-08 15:15"))
        self.assertEqual(day.isoformat(), "2026-12-09")
        self.assertIn("past its 15:15 flat-by", w[0])
        day, _ = exitp.plan_day({"date": None}, exitp.parse_now("2026-11-23 15:30"))
        self.assertEqual(day.isoformat(), "2026-11-25")
        day, _ = exitp.plan_day({"date": None}, exitp.parse_now("2026-01-14 16:00"))
        self.assertEqual(day.isoformat(), "2026-01-16")              # 15-Jan-2026 is closed

    def test_a_year_without_a_holiday_list_is_flagged(self):
        if 2027 in market.known_years():
            self.skipTest("NSE has published the 2027 list in this checkout")
        day, w = exitp.plan_day({"date": "2027-01-05"}, exitp.parse_now("2027-01-05 09:40"))
        self.assertIn("NSE has not published the 2027 holiday list yet", " ".join(w))


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)
        os.mkdir("trader")

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)
        os.environ.pop("NSETRADER_FIXTURES", None)
        os.environ.pop("NSETRADER_NOW", None)

    def write(self, path, doc):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def plan(self, *args):
        return run(["plan", "--now", "2026-11-19 09:36"] + list(args))

    def read_plan(self):
        with open(os.path.join("trader", "plan.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_entry_to_plan_end_to_end(self):
        self.write(os.path.join("trader", "entry.json"), MM_ENTRY)
        code, text, err = self.plan("--stop", "or-mid", "--target", "1R", "--write")
        self.assertEqual(code, 0, err)
        p = self.read_plan()
        for k, v in MM_PLAN.items():
            self.assertEqual(p[k], v, k)
        for k in US_KEYS:                                           # the plan.json shape the pack hands on
            self.assertIn(k, p)
        self.assertEqual(p["created_at"], "2026-11-19T09:36:00+05:30")
        self.assertIn("Exit plan: M&M.NS long on NSE (MIS intraday), Thu 2026-11-19", text)
        self.assertIn("Entry         ₹3,405.00 at 09:35 IST (bar 3)", text)
        self.assertIn("Stop          ₹3,378.10  opening-range midpoint", text)
        self.assertIn("Target        ₹3,431.90  1R (one times the risk)", text)
        self.assertIn("Risk a share  ₹26.90 (0.79% of the entry)", text)
        self.assertIn("Reward:risk   1.0", text)
        self.assertIn("Flat by       15:05 IST", text)
        self.assertIn("Note: Flat-by 15:05: not 15:15: on sessions before 7-Dec-2026", text)
        self.assertIn("not a guarantee", text)
        self.assertIn("not investment advice", text)
        self.assertIn("/trader-timemachine", text)
        for never in ("pro" + "fit", "$", "new york", " et ", "nyse"):
            self.assertNotIn(never, text.lower())
        code, text, _ = self.plan("--write")                       # the defaults: or-mid, 2R
        self.assertEqual(self.read_plan()["target"], 3458.8)
        self.assertEqual(self.read_plan()["target_r"], 2.0)
        code, text, _ = run(["show", "--now", "2026-11-19 10:20"])
        self.assertEqual(code, 0)
        self.assertIn("₹3,458.80", text)
        self.assertNotIn("not today", text)
        code, text, _ = run(["show", "--now", "2026-11-20 10:20"])
        self.assertIn("not today", text)
        code, text, _ = run(["show", "--json"])
        self.assertEqual(json.loads(text)["symbol"], "M&M.NS")

    def test_entry_time_in_the_us_style_still_reads(self):
        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, time="9:35 AM"))
        code, text, err = self.plan("--target", "1R", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(text)["entry_time"], "09:35")
        # trader-entry (NSE) writes both: "time" in the US form and "close_time" in 24-hour IST
        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, time="9:35 AM", close_time="09:35",
                                                              flat_by="15:05", currency="INR", exchange="NSE"))
        code, text, err = self.plan("--target", "1R", "--json")
        self.assertEqual((code, json.loads(text)["entry_time"], json.loads(text)["target"]), (0, "09:35", 3431.9))

    def test_manual_flags_and_json(self):
        code, text, err = self.plan("--symbol", "m&m", "--entry", "3405", "--or-high", "3401.40", "--or-low",
                                    "3354.80", "--time", "09:35", "--entry-bar", "3", "--date", "2026-11-19",
                                    "--target", "1R", "--json")
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        for k, v in MM_PLAN.items():
            self.assertEqual(p[k], v, k)
        self.assertEqual(len(p["warnings"]), 1)
        self.assertIn("closing auction", p["warnings"][0])

    def test_ns_symbols_round_trip(self):
        for given, kept in (("M&M.NS", "M&M.NS"), ("m&m", "M&M.NS"), ("M%26M.NS", "M&M.NS"),
                            ("BAJAJ-AUTO.NS", "BAJAJ-AUTO.NS"), ("bajaj-auto", "BAJAJ-AUTO.NS"), ("NSE:SBIN", "SBIN.NS")):
            code, text, err = self.plan("--symbol", given, "--entry", "3405", "--stop", "pct:1", "--date",
                                        "2026-11-19", "--write")
            self.assertEqual(code, 0, (given, err))
            self.assertEqual(self.read_plan()["symbol"], kept, given)
            self.assertIn(kept + " long on NSE", text)
            code, text, _ = run(["show", "--now", "2026-11-19 09:40"])
            self.assertIn(kept + " long", text)
        code, _, err = self.plan("--symbol", "RELIANCE.BO", "--entry", "1380", "--stop", "pct:1")
        self.assertEqual(code, 1)
        self.assertIn(".BO", err)
        code, _, err = self.plan("--symbol", "^NSEI", "--entry", "25000", "--stop", "pct:1")
        self.assertIn("index", err)
        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, symbol="BAJAJ-AUTO.NS", price=10545,
                                                              opening_range={"high": 10532, "low": 10440, "minutes": 15},
                                                              time="09:40", bar_index=4))
        code, text, err = self.plan("--json")
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        self.assertEqual((p["symbol"], p["stop"], p["target"], p["tick_size"]), ("BAJAJ-AUTO.NS", 10486.0, 10663.0, 1.0))

    def test_atr_stop_reads_bars(self):
        self.write(os.path.join("trader", "entry.json"), MM_ENTRY)
        code, text, err = self.plan("--stop", "atr:1.5", "--offline", MM, "--json")
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        self.assertEqual((p["stop"], p["risk_per_share"], p["target"]), (3368.9, 36.1, 3477.2))
        self.assertEqual((p["stop_rule"], p["atr_bars"], p["atr"], p["atr_source"]), ("atr", 4, 24.05, "offline"))
        code, text2, err = self.plan("--stop", "atr:1.5", "--offline", FIX, "--json")   # a folder of fixtures
        self.assertEqual(json.loads(text2)["stop"], 3368.9)
        os.environ["NSETRADER_FIXTURES"] = FIX                     # through nsetrader.data (fixture provider)
        code, text3, err = self.plan("--stop", "atr:1.5", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual((json.loads(text3)["stop"], json.loads(text3)["atr"], json.loads(text3)["atr_source"]),
                         (3368.9, 24.05, "fixture"))
        code, _, err = self.plan("--stop", "atr:1.5", "--offline", MM, "--entry-bar", "1")
        self.assertEqual(code, 1)
        self.assertIn("at least 3 closed", err)
        code, _, err = run(["plan", "--now", "2026-11-19 09:26", "--stop", "atr:1.5", "--offline", MM])
        self.assertIn("found 2", err)                              # only 09:15 and 09:20 had closed by 09:26

    def test_refusals_from_the_cli(self):
        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, status="waiting", time=None, price=None,
                                                              bar_index=None, bar_start=None))
        code, _, err = self.plan()
        self.assertEqual(code, 1)
        self.assertIn("M&M.NS is waiting, not triggered", err)
        code, text, _ = self.plan("--entry", "3401.45", "--json")   # plan ahead just above the range high
        self.assertEqual(code, 0)
        p = json.loads(text)
        self.assertEqual((p["entry"], p["stop"], p["entry_time"]), (3401.5, 3378.1, None))
        self.assertIn("rounded up to ₹3,401.50", " ".join(p["warnings"]))

        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, setup="level", level=3400.0))
        code, _, err = self.plan()
        self.assertIn("level setup has no opening-range stop", err)
        self.assertEqual(self.plan("--stop", "pct:1")[0], 0)

        code, _, err = self.plan("--side", "sell")
        self.assertIn("longs only", err)
        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, side="sell"))
        code, _, err = self.plan()
        self.assertIn("longs only", err)
        self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, date="2026-11-24"))
        code, _, err = self.plan()
        self.assertIn("NSE holiday (Prakash Gurpurb Sri Guru Nanak Dev)", err)
        os.remove(os.path.join("trader", "entry.json"))
        code, _, err = self.plan()
        self.assertIn("no entry", err)
        code, _, err = self.plan("--symbol", "M&M.NS")
        self.assertIn("needs --entry", err)
        code, _, err = self.plan("--symbol", "M&M.NS", "--from", "x.json", "--entry", "1")
        self.assertIn("not both", err)
        code, _, err = self.plan("--symbol", "M&M.NS", "--entry", "3405", "--or-high", "3401.40")
        self.assertIn("both --or-high and --or-low", err)
        code, _, err = self.plan("--symbol", "M&M.NS", "--entry", "3405", "--stop", "pct:1", "--date", "2026-01-15")
        self.assertIn("Municipal Corporation Election", err)
        self.assertNotIn("Traceback", err)

    def test_flat_by_15_15_and_the_entry_window(self):
        # Tue 2026-12-08: the closing-auction change is in force, so the limit is 15:15
        dec = dict(MM_ENTRY, date="2026-12-08")
        self.write(os.path.join("trader", "entry.json"), dec)

        def plan_dec(*args):
            return run(["plan", "--now", "2026-12-08 09:36"] + list(args))
        code, text, _ = plan_dec("--target", "1R", "--json")
        self.assertEqual((json.loads(text)["flat_by"], json.loads(text)["warnings"]), ("15:15", []))
        self.write(os.path.join("trader", "config.json"), {"flat_by": "15:00", "min_reward_risk": 1.5})
        code, text, _ = plan_dec("--target", "1R", "--json")
        p = json.loads(text)
        self.assertEqual(p["flat_by"], "15:00")
        self.assertIn("earlier than the 15:15 default", " ".join(p["warnings"]))
        self.assertIn("under your min_reward_risk 1.5", " ".join(p["warnings"]))
        self.write(os.path.join("trader", "config.json"), {"flat_by": "15:55"})   # a US config left behind
        code, _, err = plan_dec()
        self.assertEqual(code, 1)
        self.assertIn("flat_by in the config 15:55 is after 15:15", err)
        os.remove(os.path.join("trader", "config.json"))
        for late in ("15:20", "15:30", "3:16 PM"):
            code, _, err = plan_dec("--flat-by", late)
            self.assertEqual(code, 1, late)
            self.assertIn("is after 15:15", err)
        code, text, _ = plan_dec("--flat-by", "15:15", "--json")
        self.assertEqual((json.loads(text)["flat_by"], json.loads(text)["warnings"]), ("15:15", []))
        code, _, err = plan_dec("--flat-by", "09:15")
        self.assertIn("before the 09:15 open", err)
        for t, ok in (("15:15", False), ("15:20", False), ("15:10", True)):
            self.write(os.path.join("trader", "entry.json"), dict(dec, time=t, bar_index=None))
            code, text, err = plan_dec("--json")
            self.assertEqual(code == 0, ok, (t, err))
            if not ok:
                self.assertIn("no time left to hold it", err)
        # the entry window is 09:30 <= t < 14:30: a warning here, trader-risk blocks it
        for t, flagged in (("14:25", False), ("14:30", True), ("09:15", True), ("13:00", False)):
            self.write(os.path.join("trader", "entry.json"), dict(dec, time=t, bar_index=None))
            code, text, err = plan_dec("--json")
            self.assertEqual(code, 0, err)
            w = " ".join(json.loads(text)["warnings"])
            self.assertEqual("outside the 09:30-14:30 entry window" in w, flagged, t)
        self.write(os.path.join("trader", "entry.json"), dict(dec, time="09:30", bar_index=None))
        code, text, _ = plan_dec("--json")
        self.assertIn("inside the 09:15-09:30 opening range", " ".join(json.loads(text)["warnings"]))

    def test_flat_by_15_05_before_the_closing_auction_change(self):
        # Thu 2026-11-19 (before 2026-12-07): market.flat_by is 15:05
        self.assertEqual(exitp.session_flat_by(exitp.datetime.date(2026, 11, 19)).strftime("%H:%M"), "15:05")
        self.assertEqual(exitp.session_flat_by(exitp.datetime.date(2026, 12, 7)).strftime("%H:%M"), "15:15")
        self.write(os.path.join("trader", "entry.json"), MM_ENTRY)
        code, text, _ = self.plan("--json")
        p = json.loads(text)
        self.assertEqual(p["flat_by"], "15:05")
        self.assertIn("brokers square MIS off from 15:05", p["warnings"][0])
        self.write(os.path.join("trader", "config.json"), {"flat_by": "15:15"})   # the India default config
        code, text, _ = self.plan("--json")
        p = json.loads(text)
        self.assertEqual(p["flat_by"], "15:05")
        self.assertIn("moved up from 15:15 (flat_by in the config)", p["warnings"][0])
        self.write(os.path.join("trader", "config.json"), {"flat_by": "14:45"})
        code, text, _ = self.plan("--json")
        self.assertEqual(json.loads(text)["flat_by"], "14:45")
        self.assertIn("earlier than the 15:05 default", json.loads(text)["warnings"][0])
        os.remove(os.path.join("trader", "config.json"))
        code, _, err = self.plan("--flat-by", "15:15")
        self.assertEqual(code, 1)
        self.assertIn("--flat-by 15:15 is after the 15:05 flat-by on 2026-11-19", err)
        self.assertIn("closing auction", err)
        code, text, _ = self.plan("--flat-by", "15:05", "--json")
        self.assertEqual((json.loads(text)["flat_by"], json.loads(text)["warnings"]), ("15:05", []))
        for t, ok in (("15:05", False), ("15:00", True)):
            self.write(os.path.join("trader", "entry.json"), dict(MM_ENTRY, time=t, bar_index=None))
            code, text, err = self.plan("--json")
            self.assertEqual(code == 0, ok, (t, err))

    def test_now_from_the_environment(self):
        self.write(os.path.join("trader", "entry.json"), MM_ENTRY)
        os.environ["NSETRADER_NOW"] = "2026-11-19 09:36"
        code, text, err = run(["plan", "--json"])
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        self.assertEqual(p["created_at"], "2026-11-19T09:36:00+05:30")
        self.assertEqual([w for w in p["warnings"] if "closing auction" not in w], [])
        os.environ["NSETRADER_NOW"] = "2026-11-20 09:36"
        code, text, err = run(["plan", "--json"])
        self.assertIn("This plan is for 2026-11-19, not today (2026-11-20).", json.loads(text)["warnings"])

    def test_show_a_swing_plan_from_trader_pick(self):
        """k6: a CNC swing plan (interval 1d) is not a day trade: no 'intraday', 'no overnight hold' or 1-minute."""
        self.write(os.path.join("trader", "plan.json"), {"created_by": "trader-pick", "symbol": "M&M.NS", "side": "buy", "date": "2026-11-20", "setup": "bull_flag",
         "entry": 3526.0, "entry_time": None, "entry_bar": None, "interval": "1d", "opening_range": None,
         "stop": 3290.3, "stop_rule": "price", "stop_label": "chart stop (Bull flag)", "target": 3596.5,
         "target_r": 0.3, "target_label": "your 2% target", "risk_per_share": 235.7, "reward_risk": 0.3,
         "flat_by": "15:05", "exchange": "NSE", "currency": "INR", "product": "CNC", "mode": "swing",
         "setup_label": "Bull flag", "entry_type": "stop", "valid_until": "2026-11-23", "hold_until": "2026-11-27",
         "time_exit": {"at": "2026-11-27 15:05", "action": "If neither has hit by the close of Fri 27 Nov, sell"}})
        code, text, err = run(["show", "--now", "2026-11-23 10:00"])
        self.assertEqual(code, 0, err)
        self.assertIn("Exit plan: M&M.NS long on NSE (CNC swing, delivery), Fri 2026-11-20 to Fri 2026-11-27, Bull "
                      "flag on daily bars", text)
        self.assertIn("Entry         buy above ₹3,526.00, valid until Mon 2026-11-23", text)
        self.assertIn("Time exit     Fri 2026-11-27, by 15:05 IST: if neither the stop nor the target has hit, sell",
                      text)
        for wrong in ("intraday", "no overnight hold", "1-minute", "Flat by", "not today"):
            self.assertNotIn(wrong, text, wrong)
        self.assertIn("trader-timemachine replays day trades only", text)
        code, text, _ = run(["show", "--now", "2026-11-30 10:00"])
        self.assertIn("this swing plan ended on 2026-11-27 (hold_until)", text)
        code, text, _ = run(["show", "--now", "2026-11-19 20:00"])
        self.assertIn("this swing starts on 2026-11-20", text)
        self.assertEqual(exit_mod_bar_words(), ("5-minute", "1-minute", "daily"))

    def test_show_without_a_plan(self):
        code, text, _ = run(["show"])
        self.assertEqual(code, 1)
        self.assertIn("No plan", text)
        self.write(os.path.join("trader", "plan.json"), {"symbol": "M&M.NS"})
        code, _, err = run(["show"])
        self.assertEqual(code, 1)
        self.assertIn("is missing", err)
        self.assertEqual(run([])[0], 1)


def exit_mod_bar_words():
    return tuple(exitp.BAR_WORDS[k] for k in ("5m", "1m", "1d"))


class Source(unittest.TestCase):
    def test_no_us_market_code_left(self):
        with open(os.path.join(SKILL, "exit.py"), encoding="utf-8") as fh:
            src = fh.read()
        for gone in ("NYSE", "New York", "eastern", "EARLY_CLOSE", "finance.yahoo.com", "urllib.request", "stooq",
                     "nasdaq", "15:55"):
            self.assertNotIn(gone, src, gone)
        self.assertIsNone(re.search(r"[\"']\$", src))            # no "$..." dollar strings
        self.assertIn("from nsetrader import", src)
        self.assertIn("market.round_to_tick", src)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-exit\ndescription: >-\n"))
        head = text.split("---", 2)[1]
        self.assertIn("argument-hint:", head)
        self.assertGreater(len(text.splitlines()), 60)
        self.assertEqual(text[text.index("## Safety"):], SAFETY)
        low = " ".join(text.lower().split())
        for must in ("before the entry", "a stop is a plan, not a guarantee", "day trading loses most people money",
                     "/trader-timemachine", "/trader-budget", "longs only", "₹3,378.10", "₹3,431.90", "₹26.90",
                     "₹3,458.80", "₹3,368.90", "too tight to survive the spread", "15:15 ist", "09:15-09:30", "m&m.ns",
                     "bajaj-auto.ns", "nifty 50", "24-nov-2026", "15-jan-2026", "rounds it down to the nse tick"):
            self.assertIn(must, low, must)
        for never in ("—", "tick " + "by tick", "real " + "time", "pro" + "fit", "new york", "nyse", "$3",
                      "tsla", " et,", " et)"):
            self.assertNotIn(never, low, never)


if __name__ == "__main__":
    unittest.main()
