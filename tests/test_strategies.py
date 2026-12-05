"""The researched swing strategies (nsetrader/strategies.py, docs/design/strategies.md): the registry, no look-ahead,
the backtester's conservative fills, the research file, the per-stock record and the picker / server / UI wiring.
Offline: the NIFTY 50 engine fixture (tests/fixtures/engine) and the market fixtures (tests/fixtures/market)."""

import datetime
import gzip
import json
import os
import random
import shutil
import tempfile
import unittest
from unittest import mock

from nsetrader import data, market, picker, setups
from nsetrader import strategies as S

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "tests", "fixtures", "engine")
MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
SWING_NOW = "2026-11-24 10:00"
_B = {}


def daily_all():
    if "d" not in _B:
        with open(os.path.join(ENGINE, "setups_nifty50_1d.json.gz"), "rb") as fh:
            doc = json.loads(gzip.decompress(fh.read()))
        _B["d"] = {k: data.Series.from_dict(v) for k, v in doc["series"].items()}
    d = dict(_B["d"])
    idx = d.pop("NIFTY 50")
    return d, idx


def stamp(d):
    return int(datetime.datetime.combine(d, datetime.time(9, 15), market.IST).timestamp())


def make_daily(rows, last_date=datetime.date(2026, 11, 20)):
    days = [last_date]
    while len(days) < len(rows):
        days.append(market.prev_trading_day(days[-1]))
    days.reverse()
    s = data.Series("TEST.NS", "1d", "fixture", adjusted=True)
    for d, (o, h, l, c) in zip(days, rows):
        s.t.append(stamp(d))
        s.o.append(o)
        s.h.append(h)
        s.l.append(l)
        s.c.append(c)
        s.v.append(100000)
    s.last_bar_complete = True
    return s


class RegistryTest(unittest.TestCase):
    def test_all_23_strategies_numbered_with_sources(self):
        self.assertEqual(len(S.STRATEGIES), 23)
        self.assertEqual(sorted(st.number for st in S.STRATEGIES.values()), list(range(1, 24)))
        for st in S.STRATEGIES.values():
            self.assertTrue(st.source.startswith("https://github.com/sofus-nl/swing-trading-strategies/blob/main/"
                                                 "strategies/%02d-" % st.number), st.source)
            self.assertTrue(st.rules and st.exits)
        untestable = [k for k, st in S.STRATEGIES.items() if not st.testable]
        self.assertEqual(untestable, ["vwap_reclaim"])

    def test_detectors_registered_for_every_tested_strategy(self):
        ids = [setups.strategy_setup_id(k) for k, st in S.STRATEGIES.items() if st.testable]
        self.assertEqual(list(setups.STRATEGY_DETECTORS), ids)
        for sid in ids:
            self.assertTrue(setups.is_strategy_setup(sid))
            self.assertTrue(setups.SETUP_LABELS[sid].startswith("Strategy #"))
        # the classic swing set is unchanged
        self.assertFalse(any(setups.is_strategy_setup(k) for k in setups.SWING_DETECTORS))


class ResearchFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = S.load_research()

    def test_shape_and_top5(self):
        r = self.r
        self.assertIsNotNone(r, "nsetrader/data/strategy_research.json must ship")
        top = r["top5"]
        self.assertEqual(len(top), 5)
        self.assertEqual(S.top5(), top)
        for k in top:
            doc = r["strategies"][k]
            self.assertTrue(S.STRATEGIES[k].testable)
            self.assertTrue(doc["qualifies"] or k in r["top5_filled"], k)
            self.assertGreater(doc["pooled"]["nifty50"]["n"], 0)
            self.assertIn("excursions", doc)
        # qualifiers come before fillers, each group by the lower bound of the 95% interval
        qual = [k for k in top if r["strategies"][k]["qualifies"]]
        self.assertEqual(top[:len(qual)], qual)
        lows = [r["strategies"][k]["ci95_avg_r"][0] for k in qual]
        self.assertEqual(lows, sorted(lows, reverse=True))
        self.assertEqual(len(r["meta"]["nifty50"]), 50)

    def test_calibration_grid(self):
        g = self.r["calibration"]["rs_grid"]
        self.assertEqual(len(g), 101)
        self.assertEqual(g, sorted(g))
        self.assertEqual(S._pct_rank(g, g[0] - 1), 0.0)
        self.assertEqual(S._pct_rank(g, g[-1] + 1), 100.0)
        self.assertAlmostEqual(S._pct_rank(g, g[50]), 50.0, places=6)


class NoLookAheadTest(unittest.TestCase):
    """A rule at bar i reads only bars <= i: the same answer on the series cut at i."""

    @classmethod
    def setUpClass(cls):
        S.load_research()
        cls.daily, cls.index = daily_all()

    def test_every_strategy_on_cut_series(self):
        rng = random.Random(3)
        syms = sorted(self.daily)[:12]
        checked = fired = 0
        for sym in syms:
            s = self.daily[sym]
            full = S.Ctx(s, self.index)
            for slug, st in S.STRATEGIES.items():
                if not st.testable:
                    continue
                hits = [i for i in range(253, full.n) if S.signal(slug, full, i) is not None]
                sample = hits[:3] + rng.sample(range(253, full.n), 3)
                for i in sample:
                    cut = S.Ctx(s.upto(i), self.index)
                    a, b = S.signal(slug, full, i), S.signal(slug, cut, i)
                    self.assertEqual(a, b, (sym, slug, i))
                    checked += 1
                    fired += a is not None
        self.assertGreater(fired, 10)
        self.assertGreater(checked, 100)

    def test_detectors_on_cut_series(self):
        ids = [setups.strategy_setup_id(k) for k in S.top5()]
        n = 0
        for sym in sorted(self.daily)[:15]:
            s = self.daily[sym]
            for i, st in setups.history(s, ids, self.index):
                cut = setups.detect_swing_at(s.upto(i), i, self.index, setup_ids=[st.id])
                self.assertEqual([x.to_dict() for x in cut], [st.to_dict()], (sym, st.id, i))
                n += 1
                if n > 25:
                    return
        self.assertGreater(n, 0)

    def test_detected_setup_shape(self):
        ids = [setups.strategy_setup_id(k) for k in S.top5()]
        for sym in sorted(self.daily):
            h = setups.history(self.daily[sym], ids, self.index)
            if h:
                i, st = h[-1]
                break
        self.assertEqual(st.style, "swing")
        self.assertEqual(st.entry_type, "market")
        self.assertLess(st.stop, st.entry)
        self.assertIn("strategy", st.meta)
        self.assertEqual(setups.strategy_setup_id(st.meta["strategy"]["slug"]), st.id)
        names = [g["name"] for g in st.signals]
        self.assertEqual(len(names), len(set(names)), names)        # each signal name once


class TradeTest(unittest.TestCase):
    """The backtester's fills are conservative (simulate_trade with fixed levels)."""

    def run_trade(self, tail):
        rows = [(100, 101, 99, 100)] * 21 + tail + [(100, 101, 99, 100)] * 30
        s = make_daily(rows)
        ctx = S.Ctx(s)
        lv = lambda entry, atr: (97.0, 104.0, None)          # noqa: E731
        return S.simulate_trade("rsi_pullback", ctx, 20, S.Signal(checks=[]), levels=lv)

    def test_stop_and_target_in_one_bar_is_the_stop(self):
        t = self.run_trade([(100, 105, 96, 100)])
        self.assertEqual(t.exit_reason, "stop")
        self.assertAlmostEqual(t.r_gross, -1.0)

    def test_gap_through_the_stop_fills_at_the_open(self):
        t = self.run_trade([(100, 101, 99, 100), (95, 96, 94, 95)])
        self.assertEqual(t.exit_reason, "stop (gap)")
        self.assertAlmostEqual(t.r_gross, -5.0 / 3.0)

    def test_target_and_charges(self):
        t = self.run_trade([(100, 101, 99, 100), (100, 104.5, 99, 104)])
        self.assertEqual(t.exit_reason, "target")
        self.assertAlmostEqual(t.r_gross, 4.0 / 3.0)
        self.assertAlmostEqual(t.r, 4.0 / 3.0 - 0.0025 * 100 / 3.0)

    def test_time_limit_exits_at_the_close(self):
        t = self.run_trade([])
        self.assertEqual(t.exit_reason, "time limit")
        self.assertEqual(t.exit_i - t.entry_i + 1, S.STRATEGIES["rsi_pullback"].max_hold)
        self.assertAlmostEqual(t.r_gross, 0.0)
        self.assertLess(t.r, 0.0)

    def test_plan_levels_takes_the_tighter_stop_with_a_floor(self):
        rows = [(100, 101, 99, 100)] * 40
        ctx = S.Ctx(make_daily(rows))
        atr = ctx.atr[30]
        sig = S.Signal(checks=[], struct_stop=99.5, stop_desc="x")      # 0.25 ATR below: under the floor
        stop, _t1, _t2, desc = S.plan_levels("ma_stack_confluence", ctx, 30, sig, 100.0)
        self.assertAlmostEqual(stop, 100.0 - S.MIN_STOP_ATR * atr)
        sig = S.Signal(checks=[], struct_stop=98.0, stop_desc="the EMA21")
        stop, t1, _t2, desc = S.plan_levels("ma_stack_confluence", ctx, 30, sig, 100.0)
        self.assertEqual((stop, desc), (98.0, "the EMA21"))           # tighter than 1.5 ATR
        self.assertAlmostEqual(t1, 100.0 + 2.5 * atr)

    def test_excursions_stop_at_the_stop(self):
        rows = [(100, 101, 99, 100)] * 21 + [(100, 103, 99, 102), (102, 108, 96, 100)] + [(100, 101, 99, 100)] * 130
        ctx = S.Ctx(make_daily(rows))
        e = S.excursions(ctx, 20, 97.0)
        self.assertEqual(len(e), len(S.HORIZONS))
        self.assertEqual(e[0], 3.0)        # 1 session: the high of 103
        self.assertEqual(e[-1], 3.0)       # the 108 came on the bar that hit the stop: not counted


class RecordTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = S.load_research()
        cls.slug = cls.r["top5"][0]
        ex = cls.r["strategies"][cls.slug]["excursions"]
        cls.sym = max(ex, key=lambda k: len(ex[k]))
        cls.rows = ex[cls.sym]

    def test_counts_match_the_rows(self):
        rec = S.record_for(self.slug, self.sym, 3, 7)            # 7 sessions -> the 5-session horizon
        tg = rec["target"]
        self.assertEqual(tg["sessions_used"], 5)
        k = 2 + list(S.HORIZONS).index(5)
        vals = [row[k] for row in self.rows if row[k] is not None]
        self.assertEqual(tg["n"], len(vals))
        self.assertEqual(tg["hits"], sum(1 for v in vals if v >= 3))
        want = ("reliable" if tg["hits"] / tg["n"] >= 0.5 else "unreliable") if tg["n"] >= S.RELIABLE_MIN_N else "too_few"
        self.assertEqual(tg["verdict"], want)
        self.assertEqual(rec["reliable"], want == "reliable")
        self.assertIn("not a probability", rec["note"])

    def test_unknown_symbol_has_no_record(self):
        rec = S.record_for(self.slug, "NOTREAL.NS", 3, 5)
        self.assertFalse(rec["in_research"])
        self.assertEqual(rec["target"]["verdict"], "no_record")
        self.assertFalse(rec["reliable"])


class PickerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = tempfile.mkdtemp(prefix="nsetrader-strat-test-")
        env = {"NSETRADER_FIXTURES": MARKET, "NSETRADER_NOW": SWING_NOW, "NSETRADER_CACHE": cls.cache}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            cls.top = picker.pick(500000, 3, "2w", risk_amount=30000, universe="nifty50")
            cls.classic = picker.pick(500000, 3, "2w", risk_amount=30000, universe="nifty50", strategy_set="classic")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.cache, ignore_errors=True)

    @staticmethod
    def picks(r):
        return ([r["best"]] if r["best"] else []) + r["alternatives"]

    def test_top5_is_the_swing_default(self):
        r = self.top
        self.assertEqual(r["inputs"]["strategy_set_used"], "top5")
        sres = r["strategies"]
        self.assertTrue(sres["enabled"])
        self.assertEqual([t["slug"] for t in sres["top5"]], S.top5())
        ps = self.picks(r)
        self.assertTrue(ps, r.get("no_pick_reason"))
        allowed = {setups.strategy_setup_id(k) for k in S.top5()}
        for p in ps:
            self.assertIn(p["setup"]["id"], allowed)
            sb = p["strategy"]
            self.assertIn(sb["verdict"], ("reliable", "unreliable", "too_few", "no_record"))
            self.assertEqual(sb["target_record"]["target_pct"], 3.0)
            self.assertEqual(sb["target_record"]["sessions_used"], 10)
            self.assertIn("not a probability", sb["note"])
            self.assertEqual(p["symbol"] in sres["reliable_picks"], sb["reliable"])
        for p in ps:
            row = [g for g in p["signals"] if g["name"] == "Strategy record"]
            self.assertEqual(len(row), 1)
            self.assertEqual(row[0]["ok"], p["strategy"]["reliable"])
            self.assertTrue(any(t.startswith("Strategy research: #") for t in p["reasons"]))
        txt = picker.format_text(r)
        self.assertIn("Setups: the 5 most reliable researched strategies", txt)
        if r["alternatives"]:
            self.assertIn("Strategy record: ", txt)

    def test_classic_set_has_no_strategy_blocks(self):
        r = self.classic
        self.assertEqual(r["inputs"]["strategy_set_used"], "classic")
        self.assertFalse(r["strategies"]["enabled"])
        for p in self.picks(r):
            self.assertFalse(setups.is_strategy_setup(p["setup"]["id"]))
            self.assertIsNone(p["strategy"])
            self.assertFalse(any(g["name"] == "Strategy record" for g in p["signals"]))

    def test_the_record_never_changes_the_odds(self):
        for p in self.picks(self.top):
            pr = p["probability"]
            self.assertAlmostEqual(pr["target_first"] + pr["stop_first"] + pr["neither"], 1.0, places=3)
            self.assertNotIn("strategy", pr)

    def test_parse_strategy_set(self):
        self.assertEqual(picker.parse_strategy_set(None), "top5")
        self.assertEqual(picker.parse_strategy_set("Classic"), "classic")
        self.assertEqual(picker.parse_strategy_set("all"), "both")
        with self.assertRaises(picker.PickError):
            picker.parse_strategy_set("magic")


class ServerAndUiTest(unittest.TestCase):
    def test_server_parses_strategies(self):
        from app import server
        base = {"capital": 500000, "pct": 3, "period": "1w"}
        self.assertEqual(server.parse_pick_request(base)["strategies"], "top5")
        self.assertEqual(server.parse_pick_request(dict(base, strategies="both"))["strategies"], "both")
        with self.assertRaises(server.InputError) as cm:
            server.parse_pick_request(dict(base, strategies="nope"))
        self.assertEqual(cm.exception.extra.get("field"), "strategies")

    def test_ui_files_unchanged_record_rides_existing_fields(self):
        # the owner's call (2026-12-05): the UI keeps its format; the record travels in the existing signals and
        # reasons lists, which the UI already renders
        with open(os.path.join(ROOT, "app", "static", "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn('id="strategies"', html)

if __name__ == "__main__":
    unittest.main()
