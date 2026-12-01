"""trader-timemachine (NSE) tests. Offline, clock pinned with --now / $NSETRADER_NOW.

Fixtures (real Moneycontrol 5-minute bars, 88 sessions 2026-07-17 to 2026-11-23, captured 2026-11-24
through nsetrader.data):
  tests/fixtures/skills/trader-timemachine/M&M.NS_5m.json.gz
  tests/fixtures/skills/trader-timemachine/BAJAJ-AUTO.NS_5m.json.gz
  captured with
    python3 -c "from nsetrader import data; s = data.get_series('M&M.NS', '5m', 130, providers=['moneycontrol'],
                use_cache=False); data.write_fixture(s, 'tests/fixtures/skills/trader-timemachine')"
  tick_sizes_nse.json: a pinned copy of the NSE price-band tick table (history rounds to the tick).
The provider has no 15:20 / 15:25 bars on most days since Aug 2026: the pool only needs the bars up to
the one that ends at the flat-by, so those sessions still count.

The flat-by is market.flat_by(plan date): 15:05 on sessions before 2026-12-07 (closing auction), 15:15
from then on. The example day (Thu 2026-11-19) replays to 15:05. For the 15:15 horizon the same real
bars are re-stamped, session by session, onto the NSE sessions ending Thu 2026-12-10 (moved()); that
run reproduces the original 15:15 numbers bit for bit.

The example: M&M.NS on Thu 2026-11-19, entry 3,405.00 at 09:35 IST (bar 3), stop 3,378.10 (the
opening-range midpoint), target 3,431.90 (1R), run at 09:40 IST.
"""

import datetime
import hashlib
import importlib.util
import io
import json
import os
import random
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILLS = os.path.join(ROOT, ".claude", "skills")
SKILL = os.path.join(SKILLS, "trader-timemachine")
DIR = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-timemachine")
MM = os.path.join(DIR, "M&M.NS_5m.json.gz")
BAJAJ = os.path.join(DIR, "BAJAJ-AUTO.NS_5m.json.gz")
TICKS_NSE = os.path.join(DIR, "tick_sizes_nse.json")


def _load(folder, name, alias):
    spec = importlib.util.spec_from_file_location(alias, os.path.join(SKILLS, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tm = _load("trader-timemachine", "timemachine", "nse_skill_trader_timemachine")
data, market = tm.data, tm.market

ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None
SERIES = data.read_fixture(MM)
NOW = "2026-11-19 09:40"
NOW_IST = tm.parse_now(NOW)

# the plan as trader-exit writes it for the M&M.NS example (docs/skills/trader-exit.md)
PLAN = {"created_by": "trader-exit", "symbol": "M&M.NS", "side": "buy", "date": "2026-11-19", "setup": "orb",
        "entry": 3405.0, "entry_time": "09:35", "entry_bar": 3, "interval": "5m",
        "opening_range": {"high": 3401.4, "low": 3354.8, "minutes": 15},
        "stop": 3378.1, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
        "target": 3431.9, "target_r": 1.0, "target_label": "1R (one times the risk)",
        "risk_per_share": 26.9, "reward_risk": 1.0, "flat_by": "15:05",
        "exchange": "NSE", "currency": "INR", "product": "MIS", "timezone": "IST", "tick_size": 0.1}

# fingerprints of the seed-19 runs on the fixture: prove the same draws on any machine
SIM_BANDS = "09c4ce04bbf60d04"            # 2026-11-19, to 15:05
SIM_PATHS = "4d08935a15b61219"
SIM_TRADES = "b03f5c16de5e2180"
SIM_HIST = {"lo": 3321.32, "hi": 3497.85,
            "bins": [110, 113, 157, 214, 325, 394, 464, 585, 664, 791, 828, 801, 736, 699, 645, 571, 466, 380,
                     292, 217, 177, 109, 61, 48]}
SIM_BANDS_1515 = "b26e241451bee26f"       # the same bars on sessions after 2026-12-07, to 15:15
SIM_PATHS_1515 = "a0ac4a2706c75012"


def setUpModule():
    global _cache_dir
    for k in ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="nse-tm-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir
    market.reload_tick_sizes(TICKS_NSE)


def tearDownModule():
    market.reload_tick_sizes(market.TICK_FILE)
    for k in ENV_KEYS:
        os.environ.pop(k, None)
        if _saved_env.get(k) is not None:
            os.environ[k] = _saved_env[k]
    shutil.rmtree(_cache_dir, ignore_errors=True)


def sha(x):
    return hashlib.sha256(json.dumps(x).encode("utf-8")).hexdigest()[:16]


def plan(**kw):
    raw = dict(PLAN)
    raw.update(kw)
    return tm.normalize_plan(raw)


def machine(p=None, series=None, now=NOW_IST, **kw):
    return tm.time_machine(SERIES if series is None else series, p or plan(), now, **kw)


def edited(keep=None, move=None):
    """A copy of the fixture Series, keeping only bars where keep(dt_ist) is true and moving
    bars with move(dt_ist) -> new epoch (or None to leave them)."""
    s = data.read_fixture(MM)
    idx = [i for i in range(len(s)) if keep is None or keep(s.ist(i))]
    out = s._take(idx)
    if move:
        for j in range(len(out)):
            t = move(out.ist(j))
            if t is not None:
                out.t[j] = t
    return out


def moved(upto="2026-11-19", last_day=datetime.date(2026, 12, 10)):
    """The fixture's sessions up to `upto`, re-stamped in order onto the NSE sessions ending `last_day`
    (same IST times of day; IST has no DST). Returns (series, {old date: new date})."""
    s = data.read_fixture(MM)
    days = [d for d in s.sessions() if d.isoformat() <= upto]
    targets = [last_day]
    while len(targets) < len(days):
        targets.append(market.prev_trading_day(targets[-1]))
    targets.reverse()
    shift = {d: (t - d).days * 86400 for d, t in zip(days, targets)}
    out = s._take([i for i in range(len(s)) if s.date(i) in shift])
    out.t = [t + shift[market.to_ist(t).date()] for t in out.t]
    return out, dict(zip(days, targets))


MOVED, MOVED_MAP = moved()
DEC = "2026-12-10"
DEC_NOW = tm.parse_now("2026-12-10 09:40")


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = tm.main(argv)
    return code, out.getvalue(), err.getvalue()


class Example(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = machine()

    def test_the_example_odds(self):
        m = self.doc["mc"]
        self.assertEqual((m["replays"], m["seed"], m["window"], m["until"]), (10000, 19, 2, "15:05"))
        self.assertEqual(m["pool_sessions"], 58)
        self.assertEqual(m["bars_left"], 66)                         # 09:35 to 15:05
        self.assertEqual((m["pool_from"], m["pool_to"]), ("2026-08-21", "2026-11-18"))
        self.assertEqual((m["p_target"], m["p_stop"], m["p_neither"], m["p_green"]), (0.5307, 0.3647, 0.1046, 0.5779))
        self.assertEqual((m["median_close"], m["p5_close"], m["p95_close"]), (3404.91, 3345.84, 3468.15))
        self.assertEqual((m["avg_R"], m["r_at_target"]), (0.163, 1.0))

    def test_bit_for_bit(self):
        m = self.doc["mc"]
        self.assertEqual(sha(m["bands"]), SIM_BANDS)
        self.assertEqual(len(m["sample_paths"]), 160)
        self.assertEqual(sha(m["sample_paths"]), SIM_PATHS)
        self.assertEqual(m["hist"], SIM_HIST)
        self.assertEqual(m["bands"][-1], [3345.58, 3380.84, 3403.92, 3430.66, 3467.7])

    def test_the_history_replay(self):
        h = self.doc["history"]
        self.assertEqual((h["sessions"], h["triggered"]), (58, 34))
        self.assertEqual((h["target"], h["stop"], h["close"], h["green"]), (14, 11, 9, 18))
        self.assertEqual(h["avg_R"], 0.066)
        self.assertEqual(h["rule"], {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0})
        slim = [{"date": t["date"], "entry": t["entry"], "outcome": t["outcome"], "R": t["R"]} for t in h["trades"]]
        self.assertEqual(sha(slim), SIM_TRADES)
        first = h["trades"][0]
        self.assertEqual((first["date"], first["time"], first["entry"], first["stop"], first["target"], first["outcome"]),
                         ("2026-08-25", "12:35", 3423.1, 3412.3, 3433.9, "stop"))
        for t in h["trades"]:
            self.assertLess(t["time"], "14:30")                      # entries only inside the entry window
            self.assertGreaterEqual(t["time"], "09:35")              # after the 09:15-09:30 opening range
            self.assertEqual(market.round_to_tick(t["stop"], "down"), t["stop"])
            self.assertEqual(market.round_to_tick(t["target"], "down"), t["target"])
            self.assertEqual(market.round_to_tick(t["entry"], "up"), t["entry"])
            self.assertNotEqual(t["date"], "2026-11-19")

    def test_the_verdict(self):
        self.assertEqual(self.doc["verdict"], "Leans toward the target: target first 53.1 % vs stop first 36.5 %.")
        gap, share, even = tm.lean(self.doc["mc"])
        self.assertEqual((round(share, 3), even), (0.593, 0.5))
        self.assertEqual(self.doc["verdict_notes"], [])

    def test_bands_start_at_the_entry_and_end_at_the_flat_by(self):
        m = self.doc["mc"]
        self.assertEqual(m["bands"][0], [3405.0] * 5)
        self.assertEqual(len(m["bands"]), 67)
        self.assertEqual((m["band_times"][0], m["band_times"][-1], len(m["band_times"])), ("09:35", "15:05", 67))
        self.assertTrue(all(p[0] == 3405.0 and len(p) == 67 for p in m["sample_paths"]))

    def test_the_plan_is_carried_through(self):
        p = self.doc["plan"]
        self.assertEqual((p["symbol"], p["entry"], p["stop"], p["target"], p["entry_bar"], p["entry_time"]),
                         ("M&M.NS", 3405.0, 3378.1, 3431.9, 3, "09:35"))
        self.assertEqual((p["risk_per_share"], p["target_r"], p["flat_by"]), (26.9, 1.0, "15:05"))
        self.assertEqual((p["exchange"], p["currency"], p["product"]), ("NSE", "INR", "MIS"))
        self.assertEqual(self.doc["warnings"], [])
        self.assertEqual((self.doc["exchange"], self.doc["currency"], self.doc["timezone"]), ("NSE", "INR", "IST"))
        self.assertEqual(self.doc["created_at"], "2026-11-19T09:40:00+05:30")
        self.assertEqual(self.doc["data"]["last_bar"], "2026-11-19 09:35 IST")
        self.assertEqual(self.doc["data"]["short_sessions_left_out"],
                         [{"date": "2026-08-24", "bars": 69}, {"date": "2026-11-12", "bars": 69}])

    def test_the_text_report(self):
        text = "\n".join(tm.report(self.doc))
        for line in ("M&M.NS buy (NSE, MIS intraday), Thursday 2026-11-19: entry ₹3,405.00 at 09:35 IST (bar 3), "
                     "stop ₹3,378.10, target ₹3,431.90 (1R, risk ₹26.90 a share).",
                     "10,000 replays", "09:35 to 15:05 IST (66 five-minute bars)", "seed 19", "58 full sessions",
                     "target first   53.1 %", "stop first     36.5 %",
                     "neither        10.5 %   still open at 15:05 IST, sold at that price",
                     "green          57.8 %", "median ₹3,404.91, 90 % of replays between ₹3,345.84 and ₹3,468.15",
                     "Average R: +0.163", "fired 34 times: 14 target, 11 stop, 9 neither. Average R +0.066",
                     "entry before 14:30, stop at the opening-range midpoint, 1R target", "out by 15:05 IST",
                     "Leans toward the target: target first 53.1 % vs stop first 36.5 %.",
                     "Left out 2 short session(s)", "2026-08-24, 2026-11-12", "not a prediction", "--seed 19",
                     "not investment advice"):
            self.assertIn(line, text)
        for word in ("profit", "P&L", "guarantee", "real time", "tick by tick", "New York", " ET", "4:00 PM", "$"):
            self.assertNotIn(word, text)


class AfterTheAuctionChange(unittest.TestCase):
    """Sessions from 2026-12-07: the flat-by is 15:15, the horizon is the bar that ends at 15:15."""

    @classmethod
    def setUpClass(cls):
        cls.doc = machine(plan(date=DEC, flat_by="15:15"), series=MOVED, now=DEC_NOW)

    def test_the_15_15_horizon(self):
        m = self.doc["mc"]
        self.assertEqual(MOVED_MAP[datetime.date(2026, 11, 19)].isoformat(), DEC)
        self.assertEqual((m["until"], m["bars_left"], m["band_times"][-1], len(m["bands"])), ("15:15", 68, "15:15", 69))
        self.assertEqual((m["p_target"], m["p_stop"], m["p_neither"], m["p_green"]), (0.5335, 0.3825, 0.084, 0.5741))
        self.assertEqual((m["median_close"], m["avg_R"], m["pool_sessions"]), (3405.83, 0.151, 58))
        self.assertEqual((m["pool_from"], m["pool_to"]), ("2026-09-10", "2026-12-09"))
        self.assertEqual(sha(m["bands"]), SIM_BANDS_1515)
        self.assertEqual(sha(m["sample_paths"]), SIM_PATHS_1515)
        h = self.doc["history"]
        self.assertEqual((h["triggered"], h["target"], h["stop"], h["close"], h["avg_R"]), (34, 16, 13, 5, 0.074))
        self.assertEqual(self.doc["verdict"], "Leans toward the target: target first 53.3 % vs stop first 38.2 %.")
        self.assertIn("still open at 15:15 IST", "\n".join(tm.report(self.doc)))

    def test_no_plan_flat_by_still_ends_at_15_15_and_not_later(self):
        p = plan(date=DEC, flat_by=None)
        self.assertEqual(machine(p, series=MOVED, now=DEC_NOW, replays=300)["mc"]["until"], "15:15")
        for bad in ("15:20", "15:30", "3:20 PM"):
            with self.assertRaises(tm.TMError) as cm:
                machine(p, series=MOVED, now=DEC_NOW, until=bad, replays=10)
            self.assertIn("no later than 15:15 IST (every day trade is flat by 15:15 IST)", str(cm.exception))
        doc = machine(plan(date=DEC, flat_by="15:55"), series=MOVED, now=DEC_NOW, replays=200)  # a US plan
        self.assertEqual(doc["mc"]["until"], "15:15")
        self.assertIn("after 15:15", doc["warnings"][0])

    def test_entry_boundaries_at_15_15(self):
        later = tm.parse_now("2026-12-10 15:20")
        doc = machine(plan(date=DEC, flat_by="15:15", entry_time="15:10", entry_bar=None, entry=3514.0, stop=3500.0,
                           target=3530.0), series=MOVED, now=later, replays=200)
        self.assertEqual((doc["mc"]["bars_left"], doc["mc"]["band_times"]), (1, ["15:10", "15:15"]))
        self.assertIn("outside the 09:30-14:30 entry window", doc["warnings"][-1])
        with self.assertRaises(tm.TMError) as cm:
            plan(date=DEC, entry_time="15:15", entry_bar=None)
        self.assertIn("between 09:20 and 15:10 IST", str(cm.exception))

    def test_a_gap_before_15_15_leaves_a_session_out_but_15_20_does_not(self):
        p = plan(date=DEC, flat_by="15:15")
        cut = MOVED._take([i for i in range(len(MOVED)) if MOVED.ist(i).strftime("%H:%M") < "15:15"])
        self.assertEqual(machine(p, series=cut, now=DEC_NOW, replays=300)["mc"]["pool_sessions"], 58)
        cut = MOVED._take([i for i in range(len(MOVED)) if MOVED.ist(i).strftime("%H:%M") < "15:10"])
        with self.assertRaises(tm.TMError) as cm:                 # the bar that ends at 15:15 is needed
            machine(p, series=cut, now=DEC_NOW)
        self.assertIn("only 0 full session(s)", str(cm.exception))


class Seeds(unittest.TestCase):
    def test_same_seed_same_numbers(self):
        a = machine(replays=2000, seed=5)["mc"]
        b = machine(replays=2000, seed=5)["mc"]
        self.assertEqual(a, b)

    def test_another_seed_gives_other_numbers(self):
        m = machine(seed=7)["mc"]
        self.assertNotEqual((m["p_target"], m["p_stop"], m["median_close"]), (0.5307, 0.3647, 3404.91))
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)
        self.assertNotEqual(sha(m["bands"]), SIM_BANDS)

    def test_the_draws_are_stable_across_pythons(self):
        r = random.Random(19)
        self.assertEqual([r.randint(-2, 2) for _ in range(8)], [-2, 2, -2, 2, -1, 1, 0, 2])
        self.assertEqual(r.choice(range(59)), 18)

    def test_window_replays_and_sessions(self):
        a = machine(replays=500, window=0)["mc"]
        self.assertEqual((a["replays"], a["window"]), (500, 0))
        self.assertNotEqual(a["bands"], machine(replays=500)["mc"]["bands"])
        for bad in (dict(replays=0), dict(window=11), dict(sessions=10)):
            with self.assertRaises(tm.TMError):
                machine(**bad)
        m = machine(replays=300, sessions=30)["mc"]
        self.assertEqual((m["pool_sessions"], m["pool_to"]), (29, "2026-11-18"))   # 30 looked at, 2026-11-12 left out


class Session(unittest.TestCase):
    def test_75_slots_ist_and_the_flat_by(self):
        self.assertEqual(tm.SESSION_BARS, 75)
        self.assertEqual((tm.SLOTS[0].strftime("%H:%M"), tm.SLOTS[-1].strftime("%H:%M")), ("09:15", "15:25"))
        self.assertEqual((tm.OPEN_MIN, tm.FLAT_MIN, tm.CLOSE_MIN), (9 * 60 + 15, 15 * 60 + 15, 15 * 60 + 30))
        self.assertEqual(tm.session_flat_min(datetime.date(2026, 11, 19)), 15 * 60 + 5)
        self.assertEqual(tm.session_flat_min(datetime.date(2026, 12, 4)), 15 * 60 + 5)
        self.assertEqual(tm.session_flat_min(datetime.date(2026, 12, 7)), 15 * 60 + 15)
        n = tm.parse_now("2026-11-19T04:10:00Z")
        self.assertEqual(n, NOW_IST)
        self.assertEqual(n.utcoffset().total_seconds(), 19800)
        os.environ["NSETRADER_NOW"] = NOW
        try:
            self.assertEqual(tm.parse_now(None), NOW_IST)
        finally:
            os.environ.pop("NSETRADER_NOW")
        self.assertEqual(tm.parse_clock("09:35", "x"), 575)
        self.assertEqual(tm.parse_clock("9:35 AM", "x"), 575)
        self.assertEqual(tm.parse_clock("3:15", "x"), 915)          # a bare 1 to 8 o'clock is p.m.
        self.assertEqual(tm.parse_clock("15:15 IST", "x"), 915)

    def test_the_in_progress_bar_is_dropped(self):
        bars, dropped = tm.parse_series(SERIES, NOW_IST)
        last = bars[-1]
        self.assertEqual((last["date"], last["start"], last["slot"]), ("2026-11-19", "09:35", 4))   # ends 09:40
        self.assertEqual(dropped["not_complete"], 203)
        self.assertEqual((dropped["off_grid"], dropped["outside_hours"], dropped["no_price"]), (0, 0, 0))
        entry = [b for b in bars if b["date"] == "2026-11-19" and b["slot"] == 3][0]
        self.assertEqual((entry["start"], entry["c"]), ("09:30", 3405.0))
        bars = tm.parse_series(SERIES, tm.parse_now("2026-11-19 09:39"))[0]
        self.assertEqual(bars[-1]["start"], "09:30")
        self.assertEqual(machine(now=tm.parse_now("2026-11-19 09:35"), replays=200)["mc"]["pool_sessions"], 58)
        with self.assertRaises(tm.TMError) as cm:
            machine(now=tm.parse_now("2026-11-19 09:34"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("09:25 bar", str(cm.exception))

    def test_holidays_are_refused_and_never_in_the_pool(self):
        for d, words in (("2026-11-24", "NSE holiday (Prakash Gurpurb Sri Guru Nanak Dev)"),
                         ("2026-01-15", "NSE holiday (Municipal Corporation Election - Maharashtra)"),
                         ("2026-11-21", "Saturday: NSE is closed on weekends")):
            with self.assertRaises(tm.TMError) as cm:
                plan(date=d)
            self.assertIn(words, str(cm.exception), d)
            self.assertIn("no session to replay", str(cm.exception))
        # bars stamped on a holiday (the 2026-11-18 session moved onto Tue 2026-11-24) are dropped
        shift = 6 * 86400

        def move(dt):
            return int(dt.timestamp()) + shift if dt.date().isoformat() == "2026-11-18" else None
        s = edited(move=move)
        bars, dropped = tm.parse_series(s, tm.parse_now("2026-11-25 10:00"))
        self.assertEqual(dropped["not_trading_day"], 73)
        self.assertNotIn("2026-11-24", {b["date"] for b in bars})
        doc = machine(series=s, replays=200)
        self.assertEqual(doc["mc"]["pool_to"], "2026-11-17")
        self.assertEqual(doc["data"]["dropped"]["not_trading_day"], 73)

    def test_a_gap_before_the_flat_by_leaves_a_session_out_but_later_bars_do_not(self):
        doc = machine(series=edited(keep=lambda dt: not (dt.date().isoformat() == "2026-10-15"
                                                         and dt.strftime("%H:%M") == "11:45")), replays=300)
        self.assertEqual(doc["mc"]["pool_sessions"], 57)
        self.assertIn({"date": "2026-10-15", "bars": 69}, doc["data"]["short_sessions_left_out"])
        self.assertNotIn("2026-10-15", [t["date"] for t in doc["history"]["trades"]])
        self.assertIn("Left out 3 short session(s)", "\n".join(tm.report(doc)))
        doc = machine(series=edited(keep=lambda dt: dt.strftime("%H:%M") < "15:05"), replays=300)   # nothing after 15:05
        self.assertEqual(doc["mc"]["pool_sessions"], 58)
        with self.assertRaises(tm.TMError) as cm:                  # the bar that ends at 15:05 is needed
            machine(series=edited(keep=lambda dt: dt.strftime("%H:%M") < "15:00"))
        self.assertIn("only 0 full session(s)", str(cm.exception))
        self.assertEqual(machine(series=edited(keep=lambda dt: dt.strftime("%H:%M") < "15:00"), until="15:00",
                                 replays=200)["mc"]["pool_sessions"], 58)

    def test_today_is_not_in_the_pool(self):
        doc = machine(replays=200, now=tm.parse_now("2026-11-25 10:00"))
        self.assertEqual(doc["mc"]["pool_to"], "2026-11-18")
        self.assertNotIn("2026-11-19", [t["date"] for t in doc["history"]["trades"]])
        self.assertEqual(doc["data"]["last_bar"], "2026-11-23 14:25 IST")   # Moneycontrol's bars stop early that day

    def test_fewer_than_20_sessions_is_refused(self):
        dates = [d for d, _ in tm.full_sessions(tm.split_sessions(tm.parse_series(SERIES, NOW_IST)[0]),
                                                "2026-11-19", 69)[0]]
        for n, ok in ((19, False), (20, True)):
            keep = set(dates[-n:]) | {"2026-11-19"}
            s = edited(keep=lambda dt: dt.date().isoformat() in keep)
            if ok:
                self.assertEqual(machine(series=s, replays=200)["mc"]["pool_sessions"], 20)
            else:
                with self.assertRaises(tm.TMError) as cm:
                    machine(series=s)
                self.assertIn("only 19 full session(s)", str(cm.exception))
                self.assertIn("at least 20", str(cm.exception))

    def test_empty_and_wrong_data(self):
        empty = edited(keep=lambda dt: False)
        with self.assertRaises(tm.TMError) as cm:
            machine(series=empty)
        self.assertIn("no complete 5-minute bars", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(symbol="BAJAJ-AUTO.NS", entry=10545, stop=10486, target=10604, entry_time="09:40",
                         entry_bar=None))
        self.assertIn("data is for M&M.NS but the plan is for BAJAJ-AUTO.NS", str(cm.exception))
        coarse = data.resample(SERIES, "15m")
        with self.assertRaises(tm.TMError) as cm:
            machine(series=coarse)
        self.assertIn("needs 5-minute bars", str(cm.exception))


class Plans(unittest.TestCase):
    def test_an_entry_not_in_the_data_is_refused(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(date="2026-11-25"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("no bars for that day", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:                     # 09:45 has not closed at 09:40
            machine(plan(entry_time="09:45", entry_bar=None))
        self.assertIn("not in the data", str(cm.exception))

    def test_plan_checks(self):
        cases = [
            (dict(entry_time="09:37", entry_bar=None), "5-minute grid"),
            (dict(entry_time="15:05", entry_bar=None), "between 09:20 and 15:00 IST"),   # a 15:05 flat-by day
            (dict(entry_time="15:15", entry_bar=None), "before the 15:05 flat-by"),
            (dict(entry_time="09:15", entry_bar=None), "between 09:20 and"),
            (dict(entry_time="15:30", entry_bar=None), "between 09:20 and"),
            (dict(entry_bar=9), "disagrees with itself"),
            (dict(entry_time=None, entry_bar=None), "entry_time"),
            (dict(interval="1m"), "5-minute bars only"),
            (dict(stop=3410.0), "stop < entry < target"),
            (dict(side="sell"), "replays long day trades only"),
            (dict(side="short"), "already in the picker's result"),
            (dict(symbol=""), "NSE ticker"),
            (dict(symbol="RELIANCE.BO"), ".BO"),
            (dict(entry="abc"), "number for entry"),
            (dict(date="19 Nov"), "date like"),
            (dict(opening_range={"minutes": 7}), "multiple of 5"),
        ]
        for change, words in cases:
            with self.assertRaises(tm.TMError, msg=change) as cm:
                plan(**change)
            self.assertIn(words, str(cm.exception), change)

    def test_entry_bar_or_entry_time_alone(self):
        self.assertEqual(plan(entry_time=None)["entry_time"], "09:35")
        self.assertEqual(plan(entry_bar=None)["entry_bar"], 3)
        self.assertEqual(plan(entry_time="9:35 AM", entry_bar=None)["entry_bar"], 3)
        self.assertEqual(plan(entry_time="09:35 IST", entry_bar=None)["entry_bar"], 3)
        self.assertEqual(plan(entry_time="15:00", entry_bar=None)["entry_bar"], 68)
        self.assertEqual(plan(date=DEC, entry_time="15:10", entry_bar=None)["entry_bar"], 70)

    def test_ns_symbols_round_trip(self):
        for given in ("M&M.NS", "m&m", "M%26M.NS", "NSE:M&M"):
            self.assertEqual(plan(symbol=given)["symbol"], "M&M.NS", given)
        self.assertEqual(plan(symbol="bajaj-auto")["symbol"], "BAJAJ-AUTO.NS")
        b = data.read_fixture(BAJAJ)
        p = tm.normalize_plan({"symbol": "BAJAJ-AUTO.NS", "date": "2026-11-19", "entry": 10545, "stop": 10486,
                               "target": 10604, "entry_time": "09:40", "setup": "orb", "target_r": 1})
        doc = tm.time_machine(b, p, tm.parse_now("2026-11-19 09:45"))
        m = doc["mc"]
        self.assertEqual((doc["plan"]["symbol"], m["pool_sessions"], m["p_target"], m["p_stop"], m["until"]),
                         ("BAJAJ-AUTO.NS", 58, 0.5198, 0.4703, "15:05"))
        self.assertEqual(doc["history"]["rule"]["stop_rule"], "or_mid")     # worked out from the day's range
        self.assertEqual(doc["history"]["triggered"], 27)
        for t in doc["history"]["trades"]:                                    # Rs 0.50 / Rs 1 ticks up there
            self.assertEqual(market.round_to_tick(t["stop"], "down"), t["stop"])
            self.assertEqual(market.round_to_tick(t["target"], "down"), t["target"])
        self.assertEqual(doc["verdict"], "Close to a coin flip: target first 52.0 % vs stop first 47.0 %.")
        self.assertIn("BAJAJ-AUTO.NS buy", "\n".join(tm.report(doc)))

    def test_until_cuts_the_replay(self):
        doc = machine(until="15:00", replays=500)
        m = doc["mc"]
        self.assertEqual((m["until"], m["bars_left"], m["band_times"][-1]), ("15:00", 65, "15:00"))
        self.assertIn("still open at 15:00 IST", "\n".join(tm.report(doc)))
        self.assertEqual(machine(until="3:00 PM", replays=500)["mc"], m)
        self.assertEqual(machine(plan(flat_by="15:00"), replays=500)["mc"], m)     # the plan's flat_by is the default
        self.assertEqual(machine(until="15:05", replays=500)["mc"], machine(replays=500)["mc"])
        for bad, words in (("09:35", "nothing to replay"), ("15:10", "no later than 15:05"),
                           ("15:15", "no later than 15:05"), ("15:30", "closing auction"), ("15:02", "5-minute grid"),
                           ("noon", "IST time"), ("09:15", "after the 09:15 open")):
            with self.assertRaises(tm.TMError) as cm:
                machine(until=bad, replays=10)
            self.assertIn(words, str(cm.exception), bad)
        for fb in ("15:15", "15:55"):                                              # a plan made before the rule
            doc = machine(plan(flat_by=fb), replays=200)
            self.assertEqual(doc["mc"]["until"], "15:05")
            self.assertIn("after 15:05", doc["warnings"][0])
            self.assertIn("closing auction", doc["warnings"][0])

    def test_entry_boundaries(self):
        later = tm.parse_now("2026-11-19 15:20")
        doc = machine(plan(entry_time="15:00", entry_bar=None, entry=3507.0, stop=3495.0, target=3520.0),
                      now=later, replays=200)
        self.assertEqual((doc["mc"]["bars_left"], doc["mc"]["band_times"]), (1, ["15:00", "15:05"]))
        self.assertIn("outside the 09:30-14:30 entry window", doc["warnings"][-1])
        d14 = machine(plan(entry_time="14:30", entry_bar=None, entry=3500.0, stop=3480.0, target=3520.0),
                      now=later, replays=200)
        self.assertTrue(any("outside the 09:30-14:30 entry window" in w for w in d14["warnings"]))
        d1425 = machine(plan(entry_time="14:25", entry_bar=None, entry=3500.0, stop=3480.0, target=3520.0),
                        now=later, replays=200)
        self.assertFalse(any("entry window" in w for w in d1425["warnings"]))
        d0930 = machine(plan(entry_time="09:30", entry_bar=None, entry=3390.0, stop=3380.0, target=3400.0),
                        now=later, replays=200)
        self.assertFalse(any("entry window" in w for w in d0930["warnings"]))
        d0925 = machine(plan(entry_time="09:25", entry_bar=None, entry=3390.0, stop=3380.0, target=3400.0),
                        now=later, replays=200)
        self.assertTrue(any("entry window" in w for w in d0925["warnings"]))

    def test_an_entry_outside_its_bar_is_flagged(self):
        doc = machine(plan(entry=3450.0, stop=3420.0, target=3480.0), replays=200)
        self.assertIn("outside that bar's range", doc["warnings"][0])

    def test_tick_rounding(self):
        self.assertEqual(tm.tick_down(3378.125), 3378.1)                  # Rs 0.10 band
        self.assertEqual(tm.tick_up(3378.11), 3378.2)
        self.assertEqual(tm.tick_down(10486.6), 10486.0)                  # Rs 1 band
        self.assertEqual(tm.tick_down(199.999), 199.99)                   # Rs 0.01 band
        self.assertEqual(tm.tick_down(3354.7999999999997), 3354.8)

    def test_the_stop_rule_is_worked_out_when_not_given(self):
        rule = machine(plan(stop_rule=None), replays=100)["history"]["rule"]
        self.assertEqual(rule["stop_rule"], "or_mid")
        rule = machine(plan(stop_rule=None, stop=3354.8, target=3455.2, target_r=1.0), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["target_r"]), ("or_low", 1.0))
        rule = machine(plan(stop_rule="atr", stop=3368.9, target=3477.2, target_r=2.0), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["stop_pct"], rule["target_r"]), ("pct", 1.0602, 2.0))

    def test_a_setup_other_than_orb_skips_the_history(self):
        doc = machine(plan(setup="level"), replays=200)
        self.assertIsNone(doc["history"]["rule"])
        self.assertIn("orb", doc["history"]["note"])
        self.assertEqual(doc["mc"]["pool_sessions"], 58)
        self.assertIn("History: skipped", "\n".join(tm.report(doc)))

    def test_the_verdict_thresholds_at_1r(self):
        self.assertTrue(tm.verdict({"p_target": 0.30, "p_stop": 0.26}).startswith("Close to a coin flip"))
        self.assertTrue(tm.verdict({"p_target": 0.40, "p_stop": 0.30}).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict({"p_target": 0.20, "p_stop": 0.30}).startswith("Leans toward the stop"))
        self.assertTrue(tm.verdict({"p_target": 0.60, "p_stop": 0.30}).startswith("Strongly toward the target"))
        self.assertEqual(tm.verdict({"p_target": 0.10, "p_stop": 0.60, "r_at_target": 1.0}),
                         "Strongly toward the stop: target first 10.0 % vs stop first 60.0 %.")
        self.assertTrue(tm.verdict({"p_target": 0.30, "p_stop": 0.26, "r_at_target": 0.98}).startswith(
            "Close to a coin flip: target first"))                        # a 1R target rounded down a tick
        self.assertEqual(tm.verdict({"p_target": 0.0, "p_stop": 0.0, "until": "15:05"}),
                         "No replay reached the target or the stop by 15:05 IST: the price at 15:05 IST decides every one.")

    def test_a_2r_target_is_judged_against_its_break_even(self):
        mc = {"p_target": 0.241, "p_stop": 0.505, "p_neither": 0.254, "r_at_target": 2.0, "avg_R": 0.095}
        self.assertEqual(tm.verdict(mc), "Close to break-even: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 32 % (target first 24.1 % vs stop "
                                         "first 50.5 %).")
        self.assertEqual(tm.verdict_notes(mc), [])
        lean = dict(mc, p_target=0.15, p_stop=0.55)
        self.assertTrue(tm.verdict(lean).startswith("Leans toward the stop: at 2R the target has to come first in "
                                                    "33 % of the replays that hit one side; it did in 21 %"))
        self.assertEqual(tm.verdict_notes(lean), ["Average R is +0.095 all the same: the replays that hit neither "
                                                  "pull it the other way."])
        self.assertTrue(tm.verdict(dict(mc, p_target=0.30, p_stop=0.40)).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict(dict(mc, p_target=0.40, p_stop=0.40)).startswith("Strongly toward the target"))
        self.assertIn("at 1.5R the target has to come first in 40 %", tm.verdict(dict(mc, r_at_target=1.5)))
        many = {"p_target": 0.2, "p_stop": 0.2, "p_neither": 0.6, "r_at_target": 1.0, "until": "15:05"}
        self.assertEqual(tm.verdict_notes(many), ["60.0 % of the replays hit neither by 15:05 IST; the price at "
                                                  "15:05 IST decides those."])

    def test_2r_on_the_fixture_near_break_even(self):
        doc = machine(plan(target=3458.8, target_r=2.0))
        m = doc["mc"]
        self.assertEqual((m["r_at_target"], m["p_target"], m["p_stop"], m["p_neither"], m["avg_R"]),
                         (2.0, 0.2069, 0.4255, 0.3676, 0.14))
        self.assertEqual(doc["verdict"], "Close to break-even: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 33 % (target first 20.7 % vs stop "
                                         "first 42.5 %).")
        self.assertEqual(doc["verdict_notes"], [])
        self.assertEqual(doc["history"]["rule"]["target_r"], 2.0)

    def test_2r_on_the_fixture_a_lean(self):
        doc = machine(plan(stop=3390.0, target=3435.0, stop_rule="pct", target_r=None))
        m = doc["mc"]
        self.assertEqual((m["r_at_target"], m["p_target"], m["p_stop"], m["avg_R"]), (2.0, 0.3906, 0.5767, 0.218))
        self.assertEqual(doc["verdict"], "Leans toward the target: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 40 % (target first 39.1 % vs stop "
                                         "first 57.7 %).")
        self.assertEqual(doc["history"]["rule"], {"setup": "orb", "or_minutes": 15, "stop_rule": "pct",
                                                  "target_r": 2.0, "stop_pct": 0.4405})
        self.assertIn("entry before 14:30, stop 0.44 % under the entry, 2R target", "\n".join(tm.report(doc)))


class Data(unittest.TestCase):
    """The bars come through nsetrader.data: the fixture provider stands in for Yahoo / Moneycontrol."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, "plan.json")
        with open(self.plan, "w", encoding="utf-8") as fh:
            json.dump(PLAN, fh)

    def tearDown(self):
        os.environ.pop("NSETRADER_FIXTURES", None)
        os.environ.pop("NSETRADER_PROVIDERS", None)
        shutil.rmtree(self.d)

    def test_fetch_through_the_data_layer(self):
        os.environ["NSETRADER_FIXTURES"] = DIR
        code, text, err = run(["run", "--plan", self.plan, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        self.assertEqual(doc["source"], "fixture")
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["p_stop"], doc["mc"]["pool_sessions"]), (0.5307, 0.3647, 58))
        self.assertEqual(doc["history"]["triggered"], 34)
        self.assertNotIn("NSETRADER_NOW", os.environ)               # --now is pinned only while it runs

    def test_lookback_covers_60_sessions_before_the_plan(self):
        calls = []
        real = data.get_series

        def spy(sym, interval, lookback_days, **kw):
            calls.append((sym, interval, lookback_days))
            return real(sym, interval, lookback_days, **kw)
        os.environ["NSETRADER_FIXTURES"] = DIR
        data.get_series = spy
        try:
            s = tm.fetch_series("M&M.NS", datetime.date(2026, 11, 19), tm.parse_now("2026-11-25 10:00"))
        finally:
            data.get_series = real
        sym, iv, lb = calls[0]
        self.assertEqual((sym, iv), ("M&M.NS", "5m"))
        start = market.add_trading_days("2026-11-19", -63)
        self.assertEqual(lb, (datetime.date(2026, 11, 25) - start).days + 1)
        self.assertGreaterEqual(len([d for d in s.sessions() if d.isoformat() < "2026-11-19"]), 60)

    def test_no_data_is_one_plain_line(self):
        os.environ["NSETRADER_FIXTURES"] = self.d                   # an empty folder: the provider has nothing
        code, text, err = run(["run", "--plan", self.plan, "--now", NOW])
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("No 5m data for M&M.NS", err)
        self.assertNotIn("Traceback", err)

    @unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "live check: set NSETRADER_LIVE=1")
    def test_live_bars(self):
        os.environ.pop("NSETRADER_FIXTURES", None)
        last = market.last_completed_session()
        s = tm.fetch_series("M&M.NS", last, market.now_ist())
        bars, dropped = tm.parse_series(s, market.now_ist())
        self.assertGreater(len(tm.split_sessions(bars)), 40)
        self.assertEqual((s.symbol, s.interval), ("M&M.NS", "5m"))


class Handoff(unittest.TestCase):
    """trader-exit writes trader/plan.json; the time machine reads it unchanged."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)
        os.mkdir("trader")

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def test_exit_then_time_machine(self):
        exitp = _load("trader-exit", "exit", "nse_skill_trader_exit_for_tm")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = exitp.main(["plan", "--symbol", "M&M.NS", "--entry", "3405", "--or-high", "3401.40", "--or-low",
                               "3354.80", "--time", "09:35", "--entry-bar", "3", "--date", "2026-11-19", "--target",
                               "1R", "--now", "2026-11-19 09:36", "--write"])
        self.assertEqual(code, 0, err.getvalue())
        code, text, err = run(["run", "--offline", MM, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        self.assertEqual((doc["plan"]["symbol"], doc["plan"]["entry_time"], doc["plan"]["flat_by"], doc["plan"]["from"]),
                         ("M&M.NS", "09:35", "15:05", os.path.join("trader", "plan.json")))
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["avg_R"], doc["history"]["avg_R"]), (0.5307, 0.163, 0.066))


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, "trader", "plan.json")
        os.makedirs(os.path.dirname(self.plan))
        with open(self.plan, "w", encoding="utf-8") as fh:
            json.dump(PLAN, fh, indent=2)
        self.out = os.path.join(self.d, "trader", "timemachine.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_a_swing_plan_says_it_replays_day_trades_only(self):
        """k6: a trader-pick swing plan (CNC, 1d) is refused in plain words, no traceback, pointing to the pick."""
        swing = {"created_by": "trader-pick", "symbol": "M&M.NS", "side": "buy", "date": "2026-11-20", "setup": "bull_flag",
         "entry": 3526.0, "entry_time": None, "entry_bar": None, "interval": "1d", "opening_range": None,
         "stop": 3290.3, "stop_rule": "price", "stop_label": "chart stop (Bull flag)", "target": 3596.5,
         "target_r": 0.3, "target_label": "your 2% target", "risk_per_share": 235.7, "reward_risk": 0.3,
         "flat_by": "15:05", "exchange": "NSE", "currency": "INR", "product": "CNC", "mode": "swing",
         "setup_label": "Bull flag", "entry_type": "stop", "valid_until": "2026-11-23", "hold_until": "2026-11-27",
         "time_exit": {"at": "2026-11-27 15:05", "action": "If neither has hit by the close of Fri 27 Nov, sell"}}
        with open(self.plan, "w", encoding="utf-8") as fh:
            json.dump(swing, fh)
        code, text, err = run(["run", "--plan", self.plan, "--offline", MM, "--now", NOW])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)
        self.assertIn("this is a swing plan (M&M.NS CNC, daily bars, held until 2026-11-27): the time machine replays "
                      "day trades only", err)
        self.assertIn("trader-pick already simulated this swing", err)
        self.assertIn("\"probability\"", err)
        for k, v in (("interval", "5m"), ("mode", None), ("product", None), ("hold_until", None)):
            only = dict(swing, **{k: v})
            with self.assertRaises(tm.TMError):
                tm.normalize_plan(only)

    def test_run_with_the_plan_end_to_end(self):
        code, text, err = run(["run", "--plan", self.plan, "--offline", MM, "--now", NOW, "--write", self.out])
        self.assertEqual(code, 0, err)
        self.assertIn("target first   53.1 %", text)
        self.assertIn("Leans toward the target: target first 53.1 % vs stop first 36.5 %.", text)
        self.assertIn("Wrote %s." % self.out, text)
        self.assertIn("/trader-budget", text)
        with open(self.out, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(k for k in ("plan", "mc", "history") if k in doc), ["history", "mc", "plan"])
        self.assertEqual((doc["created_by"], doc["source"], doc["currency"]), ("trader-timemachine", "offline", "INR"))
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["avg_R"]), (0.5307, 0.163))
        self.assertEqual(sha(doc["mc"]["sample_paths"]), SIM_PATHS)
        self.assertEqual((doc["history"]["triggered"], doc["history"]["avg_R"]), (34, 0.066))
        self.assertEqual(doc["plan"]["from"], self.plan)

    def test_json_output(self):
        code, text, _ = run(["run", "--plan", self.plan, "--offline", MM, "--now", NOW, "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(text)
        self.assertEqual(doc["mc"]["p_stop"], 0.3647)
        self.assertNotIn("sample_paths", doc["mc"])
        self.assertEqual(doc["verdict"][:23], "Leans toward the target")
        self.assertFalse(os.path.exists(self.out))

    def test_the_plan_as_flags_matches_the_file(self):
        code, text, err = run(["run", "--symbol", "m&m", "--date", "2026-11-19", "--entry", "3405",
                               "--stop", "3378.10", "--target", "3431.90", "--entry-time", "09:35",
                               "--offline", MM, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["p_green"], doc["mc"]["until"]), (0.5307, 0.5779, "15:05"))
        self.assertEqual((doc["plan"]["symbol"], doc["plan"]["stop_rule"]), ("M&M.NS", "or_mid"))
        self.assertEqual((doc["history"]["target"], doc["history"]["stop"], doc["history"]["avg_R"]), (14, 11, 0.066))
        code, _, err = run(["run", "--symbol", "M&M.NS", "--entry", "3405", "--offline", MM])
        self.assertEqual(code, 1)
        self.assertIn("--stop", err)
        code, _, err = run(["run", "--symbol", "M&M.NS", "--side", "sell", "--entry", "3405", "--stop", "3431.9",
                            "--target", "3378.1", "--entry-time", "09:35", "--date", "2026-11-19", "--offline", MM,
                            "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("replays long day trades only", err)
        self.assertIn("already in the picker's result", err)
        self.assertNotIn("never shorts", err)

    def test_now_from_the_environment(self):
        os.environ["NSETRADER_NOW"] = NOW
        try:
            code, text, err = run(["run", "--plan", self.plan, "--offline", MM, "--json", "--replays", "300"])
        finally:
            os.environ.pop("NSETRADER_NOW")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(text)["data"]["last_bar"], "2026-11-19 09:35 IST")

    def test_offline_folder_and_default_paths(self):
        shutil.copy(MM, self.d)
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            code, text, err = run(["run", "--offline", ".", "--now", NOW, "--replays", "500", "--write"])
            self.assertEqual(code, 0, err)
            self.assertTrue(os.path.exists(os.path.join("trader", "timemachine.json")))
            code, text, err = run(["chart", "--from"])
            self.assertEqual(code, 0, err)
            self.assertIn("* median", text)
            with open(os.path.join("trader", "timemachine.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["mc"]["replays"], 500)
        finally:
            os.chdir(cwd)

    def test_errors_are_one_plain_line(self):
        for argv in (["run", "--plan", os.path.join(self.d, "nope.json")],
                     ["run", "--plan", self.plan, "--offline", os.path.join(self.d, "missing.json.gz")],
                     ["run", "--plan", self.plan, "--offline", self.d],
                     ["run", "--plan", self.plan, "--offline", MM, "--now", NOW, "--until", "9:00"],
                     ["run", "--plan", self.plan, "--offline", MM, "--now", NOW, "--until", "15:15"],
                     ["run", "--plan", self.plan, "--offline", MM, "--now", NOW, "--until", "15:30"],
                     ["run", "--plan", self.plan, "--offline", BAJAJ, "--now", NOW],
                     ["chart", "--from", os.path.join(self.d, "nope.json")]):
            code, text, err = run(argv)
            self.assertEqual(code, 1, argv)
            self.assertEqual(len(err.strip().splitlines()), 1, err)
            self.assertTrue(err.startswith("timemachine.py: "), err)
            self.assertNotIn("Traceback", err)
        self.assertEqual(run([])[0], 1)

    def test_chart(self):
        run(["run", "--plan", self.plan, "--offline", MM, "--now", NOW, "--write", self.out])
        code, text, _ = run(["chart", "--from", self.out])
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertIn("M&M.NS 2026-11-19, 2,000 replay paths from the 09:35 IST entry (seed 19)", lines[0])
        self.assertTrue(any(l.startswith("  3431.90 |") and l.endswith("  target") for l in lines))
        self.assertTrue(any(l.startswith("  3378.10 |") and l.endswith("  stop") for l in lines))
        self.assertTrue(any(l.startswith("  3405.00 |*") and l.endswith("  entry") for l in lines))
        self.assertIn("09:35", text)
        self.assertIn("15:05  IST", text)
        self.assertEqual(lines[-1], "Leans toward the target: target first 53.1 % vs stop first 36.5 %.")
        code, again, _ = run(["chart", "--plan", self.plan, "--offline", MM, "--now", NOW])
        self.assertEqual(again, text)


class Source(unittest.TestCase):
    def test_no_us_market_code_and_its_own_simulator(self):
        with open(os.path.join(SKILL, "timemachine.py"), encoding="utf-8") as fh:
            src = fh.read()
        for gone in ("NYSE", "New York", "eastern", "EARLY_CLOSE", "finance.yahoo.com", "urllib.request", "query2",
                     "stooq", "16:00", "4:00 PM"):
            self.assertNotIn(gone, src, gone)
        self.assertNotRegex(src, r"import[^\n]*simulate|simulate\.(first_passage|analogs)")
        self.assertIn("from nsetrader import", src)
        self.assertIn("market.flat_by", src)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        with open(os.path.join(ROOT, "tests", "skills", "test_exit.py"), encoding="utf-8") as fh:
            src = fh.read()
        safety = src[src.index('SAFETY = """') + len('SAFETY = """'):]
        safety = safety[:safety.index('"""')]
        self.assertTrue(text.startswith("---\nname: trader-timemachine\ndescription: >-\n"))
        self.assertIn("argument-hint:", text.split("---", 2)[1])
        self.assertGreater(len(text.splitlines()), 60)
        self.assertEqual(text[text.index("## Safety"):], safety)
        low = " ".join(text.lower().split())
        for must in ("not a prediction", "day trading loses most people money", "/trader-budget", "seed 19",
                     "15:15", "15:05", "7-dec-2026", "closing auction", "75 slots", "09:15 to 15:25", "m&m.ns",
                     "bajaj-auto.ns", "₹3,405.00", "₹3,378.10", "₹3,431.90", "53.1 %", "36.5 %", "10.5 %", "57.8 %",
                     "₹3,404.91", "₹3,345.84", "₹3,468.15", "+0.163", "fired 34 times", "+0.066",
                     "leans toward the target", "close to break-even", "20.7 %", "42.5 %", "24-nov-2026",
                     "15-jan-2026", "a bar that touches both counts as the stop", "53.3 %", "38.2 %"):
            self.assertIn(must, low, must)
        for never in ("—", "tick " + "by tick", "real " + "time", "new york", "nyse", "4:00 pm", "tsla", "$3",
                      "yahoo keeps"):
            self.assertNotIn(never, low, never)


if __name__ == "__main__":
    unittest.main()
