"""SMC on the first screen (DESIGN.md §10.7): the SMC setups in nsetrader.setups (swing on daily bars, intraday on
15-minute bars built from the 5-minute series), the "smc" block of every Pick and pick(..., smc_filter=True) / CLI
--smc-filter.

Offline. Setups: the bundles in tests/fixtures/engine (50 stocks daily, 8 stocks x 60 sessions of 5-minute bars)
and the market fixtures. Picks: the market fixtures through the fixture provider with the clock pinned
($NSETRADER_NOW), as tests/test_picker.py does:

  SWING_NOW  Tue 24 Nov 2026 10:00 (NSE holiday), 2 weeks at 8%: TITAN.NS is the best pick (bullish SMC)
  Fri 20 Nov 16:00 3% 1w   an smc_sweep_reversal candidate is listed; Fri 13 Nov 16:00 an smc_fvg_fill;
  Fri 25 Sep 16:00 3% 1w   an smc_choch_ob
  LIVE_NOW   Tue 17 Nov 2026 10:16 intraday (daily + 15-minute SMC); NEXT_NOW Fri 20 Nov 16:00 next-session plan
  live 15m   ITC.NS Tue 17 Nov 11:01 smc_choch_ob_15m; INFY.NS Tue 17 Nov 10:01 smc_sweep_reversal_15m;
             TCS.NS Mon 23 Nov 10:46 smc_fvg_fill_15m (each the only candidate of a one-symbol pick)

The intraday variants passed the same no-look-ahead tests as every intraday detector (tests/test_setups.py loops
over INTRADAY_DETECTORS; here also against a fresh 15m engine on series.upto(i)), so they are registered. A 15m
bar is read only on the 5-minute bar that completes it.
"""

import bisect
import copy
import datetime
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import data, market, picker, setups, smc  # noqa: E402
from tests.test_picker import SchemaMixin  # noqa: E402  (a plain mixin: the §6.1 schema checks)

FIX = os.path.join(ROOT, "tests", "fixtures", "market")
ENGINE = os.path.join(ROOT, "tests", "fixtures", "engine", "setups_nifty50_1d.json.gz")
SMC_IDS = ("smc_choch_ob", "smc_sweep_reversal", "smc_fvg_fill")
SMC_15M = ("smc_choch_ob_15m", "smc_sweep_reversal_15m", "smc_fvg_fill_15m")
INTRA_BUNDLE = os.path.join(ROOT, "tests", "fixtures", "engine", "setups_intraday_5m.json.gz")
M5_NAMES = ["RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "TCS.NS", "SBIN.NS", "BHARTIARTL.NS",
            "AXISBANK.NS", "KOTAKBANK.NS", "LT.NS", "ITC.NS", "M&M.NS", "BAJFINANCE.NS", "TATASTEEL.NS",
            "BAJAJ-AUTO.NS"]
SWING_NOW = "2026-11-24 10:00"
LIVE_NOW = "2026-11-17 10:16"
NEXT_NOW = "2026-11-20 16:00"
_CACHE = None
_B = {}


def setUpModule():
    global _CACHE
    _CACHE = tempfile.mkdtemp(prefix="nsetrader-picker-smc-test-")


def tearDownModule():
    if _CACHE:
        shutil.rmtree(_CACHE, ignore_errors=True)


def _env(now):
    return {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": now, "NSETRADER_CACHE": _CACHE}


def run_pick(now, **kw):
    with mock.patch.dict(os.environ, _env(now)):
        os.environ.pop("NSETRADER_PROVIDERS", None)
        # these tests pin the classic swing setups (DESIGN §4.6); the researched strategies, the swing default since
        # 2026-12-05, are tested in tests/test_strategies.py
        kw.setdefault("strategy_set", "classic")
        return picker.pick(**kw)


def picks_of(res):
    return ([res["best"]] if res["best"] else []) + res["alternatives"]


def engine_bundle():
    if "d" not in _B:
        import gzip
        with open(ENGINE, "rb") as fh:
            doc = json.loads(gzip.decompress(fh.read()))
        d = {k: data.Series.from_dict(v) for k, v in doc["series"].items()}
        _B["idx"] = d.pop("NIFTY 50")
        _B["d"] = d
    return _B["d"], _B["idx"]


def market_daily():
    if "m" not in _B:
        out = {}
        for f in sorted(os.listdir(FIX)):
            if f.endswith("_1d.json.gz"):
                s = data.read_fixture(os.path.join(FIX, f))
                out[s.symbol] = s
        _B["midx"] = out.pop("NIFTY 50")
        _B["m"] = out
    return _B["m"], _B["midx"]


def index_upto(idx, d):
    dates = [idx.date(k) for k in range(len(idx))]
    return idx.upto(bisect.bisect_right(dates, d) - 1)


def on_tick(x):
    tk = market.tick_size(x)
    q = x / tk
    return abs(q - round(q)) < 1e-6


def at_date(s, iso):
    for k in range(len(s)):
        if s.date(k).isoformat() == iso:
            return k
    raise KeyError(iso)


# ------------------------------------------------------------------ the setups

class TestSmcSetupRegistry(unittest.TestCase):
    def test_registered(self):
        for sid in SMC_IDS:
            self.assertIn(sid, setups.SWING_DETECTORS)
            self.assertNotIn(sid, setups.INTRADAY_DETECTORS)
            self.assertNotIn(sid, setups.NEXT_SESSION_DETECTORS)
        for sid in SMC_15M:
            self.assertIn(sid, setups.INTRADAY_DETECTORS)
            self.assertNotIn(sid, setups.SWING_DETECTORS)
        for sid, fn in [(k, setups.SWING_DETECTORS[k]) for k in SMC_IDS] + [(k, setups.INTRADAY_DETECTORS[k])
                                                                           for k in SMC_15M]:
            self.assertIn(sid, setups.SETUP_LABELS)
            doc = fn.__doc__
            self.assertGreater(len(doc), 400)
            for word in ("Rule", "Trigger", "Stop", "Descriptive only"):
                self.assertIn(word, doc, sid)
        self.assertEqual(list(setups.SWING_DETECTORS)[-3:], list(SMC_IDS))
        self.assertEqual(list(setups.INTRADAY_DETECTORS)[-3:], list(SMC_15M))


class SmcRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.D, cls.IDX = engine_bundle()
        cls.M, cls.MIDX = market_daily()
        cls.ev = {k: [] for k in SMC_IDS}
        for sym, s in cls.D.items():
            for i, st in setups.history(s, list(SMC_IDS), cls.IDX):
                cls.ev[st.id].append((sym, i, st))
        cls.mev = {k: [] for k in SMC_IDS}
        for sym, s in cls.M.items():
            for i, st in setups.history(s, list(SMC_IDS), cls.MIDX):
                cls.mev[st.id].append((sym, i, st))

    @staticmethod
    def sample(events, k, seed):
        return list(events) if len(events) <= k else random.Random(seed).sample(events, k)


class TestSmcSetupsOnRealData(SmcRealData):
    def test_every_smc_detector_fires(self):
        for sid in SMC_IDS:
            self.assertGreater(len(self.ev[sid]), 5, sid)
            self.assertGreater(len(self.mev[sid]), 5, sid)
        sys.stderr.write("\n  SMC setups on the NIFTY 50 market fixtures (50 stocks, ~100 stock-years): %s\n"
                         % ", ".join("%s %d" % (k, len(v)) for k, v in self.mev.items()))

    def test_no_look_ahead(self):
        for n, sid in enumerate(SMC_IDS):
            fn = setups.SWING_DETECTORS[sid]
            for sym, i, st in self.sample(self.ev[sid], 20, n):
                full = self.D[sym]
                self.assertEqual(fn(full, i, self.IDX), st)
                self.assertEqual(fn(full.upto(i), i, index_upto(self.IDX, full.date(i))), st, (sid, sym, i))
            rnd = random.Random(40 + n)
            syms = sorted(self.D)
            for _ in range(25):
                sym = rnd.choice(syms)
                full = self.D[sym]
                i = rnd.randrange(30, len(full))
                self.assertEqual(fn(full, i, self.IDX), fn(full.upto(i), i, index_upto(self.IDX, full.date(i))),
                                 (sid, sym, i))
        # and on the market fixtures, the last events of each (where a forming bar would hurt most)
        for sid in SMC_IDS:
            fn = setups.SWING_DETECTORS[sid]
            for sym, i, st in self.mev[sid][-8:]:
                full = self.M[sym]
                self.assertEqual(fn(full.upto(i), i, index_upto(self.MIDX, full.date(i))), st, (sid, sym, i))

    def test_detect_swing_at_is_causal_with_the_smc_setups(self):
        rnd = random.Random(9)
        syms = sorted(self.D)
        for _ in range(20):
            sym = rnd.choice(syms)
            full = self.D[sym]
            i = rnd.randrange(200, len(full))
            self.assertEqual(setups.detect_swing_at(full, i, self.IDX),
                             setups.detect_swing_at(full.upto(i), i, index_upto(self.IDX, full.date(i))))

    def test_levels_and_contract(self):
        for sid in SMC_IDS:
            for sym, i, st in self.ev[sid]:
                s = self.D[sym]
                atr = st.meta["atr"]
                self.assertEqual((st.style, st.bar_index), ("swing", i))
                self.assertTrue(on_tick(st.entry) and on_tick(st.stop))
                self.assertLess(st.stop, st.entry)
                d = st.entry - st.stop
                hi = min(3 * atr, 0.10 * st.entry)
                lo = min(0.5 * atr, hi)
                self.assertTrue(lo - 1e-6 <= d <= hi + market.tick_size(st.stop) + 1e-6, (sid, sym, i))
                self.assertEqual(st.valid_until, market.add_trading_days(s.date(i), 2).isoformat())
                if st.ta_target is not None:
                    self.assertTrue(on_tick(st.ta_target))
                    self.assertGreater(st.ta_target, st.entry)
                bsl = st.meta["smc"]["bsl_target"]
                if bsl is not None:
                    # the nearest buy-side liquidity is the chart target unless other resistance is closer
                    self.assertGreaterEqual(bsl, st.entry + 0.5 * atr - 1e-6)
                    self.assertIsNotNone(st.ta_target)
                    self.assertLessEqual(st.ta_target, market.round_to_tick(bsl, "down") + 1e-9)
                    if st.ta_target == market.round_to_tick(bsl, "down"):
                        self.assertIn("buy-side liquidity", st.ta_basis)
                self.assertEqual(st.reasons[-1], smc.EVIDENCE_NOTE)
                self.assertIn(st.meta["smc"]["pattern"], ("choch_ob", "sweep_reversal", "fvg_fill"))
                json.dumps(st.to_dict(), allow_nan=False)

    def test_choch_ob_rule_from_a_fresh_engine(self):
        for sym, i, st in self.ev["smc_choch_ob"]:
            s = self.D[sym]
            e = smc.Engine(s.upto(i), "1d").run()
            m = st.meta["smc"]
            touches = [ev for ev in e.events if ev["i"] == i and ev["type"] == "ob_touch" and ev["dir"] > 0
                       and ev["held"] and round(e.obs[ev["ob"]]["top"], 4) == m["ob_top"]
                       and round(e.obs[ev["ob"]]["bottom"], 4) == m["ob_bottom"]]
            self.assertTrue(touches, (sym, i))
            z = e.obs[touches[0]["ob"]]
            self.assertTrue(any(b["kind"] == "CHoCH" for b in z["breaks"]))
            pos, _zone = e.range_position()
            self.assertEqual(e.range["dir"], 1)
            self.assertTrue(0 <= pos < 0.5)
            self.assertLessEqual(s.l[i], z["top"])
            self.assertGreaterEqual(s.c[i], z["bottom"])
            self.assertEqual((st.entry_type, st.meta["order_above"]), ("stop", s.h[i]))
            struct = min(z["bottom"], s.l[i])
            self.assertEqual(st.meta["structure"], round(struct, 4))
            self.assertEqual(st.stop, setups._swing_stop(st.entry, struct, st.meta["atr"], "x")[0])

    def test_sweep_reversal_rule(self):
        for sym, i, st in self.ev["smc_sweep_reversal"]:
            s = self.D[sym]
            e = smc.Engine(s.upto(i), "1d").run()
            m = st.meta["smc"]
            k = at_date(s, m["sweep_date"])
            self.assertTrue(i - 2 <= k <= i)
            sw = [ev for ev in e.events if ev["i"] == k and ev["type"] == "sweep" and ev["side"] == "ssl"]
            self.assertEqual(sw[0]["level"], m["swept_level"])
            self.assertTrue(all(s.c[b] >= m["swept_level"] for b in range(k, i + 1)))
            self.assertLess(s.l[k], m["swept_level"])
            if m["displacement"] == "range":
                self.assertTrue(s.c[i] > s.o[i] and s.h[i] - s.l[i] >= 1.5 * e.atr[i - 1] - 1e-9)
            else:
                self.assertGreater(s.l[i], s.h[i - 2])
                self.assertGreaterEqual(i - 1, k)
            self.assertEqual(m["sweep_low"], min(s.l[k:i + 1]))
            self.assertEqual((st.entry_type, st.meta["order_above"]), ("stop", s.h[i]))

    def test_fvg_fill_rule(self):
        for sym, i, st in self.ev["smc_fvg_fill"]:
            s = self.D[sym]
            e = smc.Engine(s.upto(i), "1d").run()
            m = st.meta["smc"]
            self.assertEqual(e.swing.trend, 1)
            k = at_date(s, m["touch_date"])
            self.assertTrue(i - 2 <= k <= i)
            f = [x for x in e.fvgs if x["dir"] > 0 and round(x["top"], 4) == m["fvg_top"]
                 and round(x["bottom"], 4) == m["fvg_bottom"] and x["touch_i"] == k]
            self.assertTrue(f, (sym, i))
            self.assertGreater(s.c[i], m["fvg_top"])
            self.assertTrue(all(s.c[b] <= m["fvg_top"] for b in range(k, i)))
            self.assertTrue(all(s.c[b] >= m["fvg_bottom"] for b in range(k, i + 1)))
            self.assertIn(st.entry_type, ("market", "stop"))
            self.assertEqual(st.meta["trigger"], round(m["fvg_top"], 4))
            if st.entry_type == "market":
                self.assertLessEqual(s.c[i], m["fvg_top"] * 1.01 + 1e-9)
            self.assertEqual(st.meta["structure"], round(min(m["fvg_bottom"], min(s.l[k:i + 1])), 4))

    def test_plain_text(self):
        bare = re.compile(r"\b(Close|close|EMA\d+|VWAP) \d")
        for sid in SMC_IDS:
            for _sym, _i, st in self.mev[sid][-30:]:
                names = [g["name"] for g in st.signals]
                self.assertEqual(len(names), len(set(names)), names)
                for t in [g["value"] for g in st.signals] + st.reasons + [st.stop_basis]:
                    self.assertIsNone(bare.search(t), t)
                    self.assertNotRegex(t, r"\b\d{4}-\d{2}-\d{2}\b")       # dates read like the UI
                self.assertTrue(any("₹" in r for r in st.reasons))


def intraday_bundle():
    if "m5" not in _B:
        import gzip
        with open(INTRA_BUNDLE, "rb") as fh:
            doc = json.loads(gzip.decompress(fh.read()))
        _B["m5"] = {k: data.Series.from_dict(v) for k, v in doc["series"].items()}
    return _B["m5"]


def daily_before(dl, d, include=False):
    dates = [dl.date(k) for k in range(len(dl))]
    k = (bisect.bisect_right if include else bisect.bisect_left)(dates, d) - 1
    return dl.upto(k)


class TestSmc15mSetups(unittest.TestCase):
    """The intraday SMC setups: 15-minute bars built from the 5-minute series, read on the bar that completes them."""

    @classmethod
    def setUpClass(cls):
        cls.D, cls.IDX = engine_bundle()
        cls.M5 = intraday_bundle()
        cls.ev = {k: [] for k in SMC_15M}
        for sym, s in cls.M5.items():
            for i, st in setups.history(s, list(SMC_15M), cls.IDX, daily=cls.D[sym]):
                cls.ev[st.id].append((sym, i, st))
        _m, cls.MIDX = market_daily()
        cls.mm5, cls.md = {}, {}
        cls.mev = {k: [] for k in SMC_15M}
        for sym in ("TCS.NS", "INFY.NS", "ITC.NS", "AXISBANK.NS", "SBIN.NS"):
            cls.mm5[sym] = data.read_fixture(data.fixture_path(sym, "5m", [FIX]))
            cls.md[sym] = data.read_fixture(data.fixture_path(sym, "1d", [FIX]))
            for i, st in setups.history(cls.mm5[sym], list(SMC_15M), cls.MIDX, daily=cls.md[sym]):
                cls.mev[st.id].append((sym, i, st))

    def test_every_15m_detector_fires(self):
        for sid in SMC_15M:
            self.assertGreater(len(self.ev[sid]), 3, sid)
            self.assertGreater(len(self.mev[sid]), 3, sid)

    def test_no_look_ahead(self):
        for n, sid in enumerate(SMC_15M):
            fn = setups.INTRADAY_DETECTORS[sid]
            cases = [(self.M5, self.D, self.IDX, x) for x in SmcRealData.sample(self.ev[sid], 12, n)] + \
                    [(self.mm5, self.md, self.MIDX, x) for x in self.mev[sid][-4:]]
            for m5s, dls, idx, (sym, i, st) in cases:
                full, dl = m5s[sym], dls[sym]
                ix = index_upto(idx, full.date(i))
                cut = full.upto(i)
                self.assertEqual(fn(cut, i, daily_before(dl, full.date(i)), ix), st, (sid, sym, i))
                self.assertEqual(fn(cut, i, daily_before(dl, full.date(i), include=True), ix), st, (sid, sym, i))
            rnd = random.Random(70 + n)
            for _ in range(20):
                sym = rnd.choice(sorted(self.M5))
                full = self.M5[sym]
                i = rnd.randrange(300, len(full))
                d = full.date(i)
                self.assertEqual(fn(full, i, self.D[sym], self.IDX),
                                 fn(full.upto(i), i, daily_before(self.D[sym], d), index_upto(self.IDX, d)), (sid, sym, i))

    def test_rules_from_a_fresh_15m_engine(self):
        for sid in SMC_15M:
            for m5s, (sym, i, st) in [(self.M5, x) for x in self.ev[sid]] + [(self.mm5, x) for x in self.mev[sid][-10:]]:
                s = m5s[sym]
                t = s.ist(i)
                self.assertEqual((t.hour * 60 + t.minute - 555) % 15, 10)   # the last 5-minute slot of its bucket
                m15 = data.resample(s.upto(i), "15m")
                k = len(m15) - 1
                self.assertEqual(m15.t[k] + 900, s.t[i] + 300)              # bar i completes 15-minute bar k
                self.assertEqual(s.c[i], m15.c[k])
                m = st.meta["smc"]
                self.assertEqual((m["timeframe"], m["bar_15m"]), ("15m", market.to_ist(m15.t[k]).strftime("%Y-%m-%d %H:%M")))
                e = smc.Engine(m15, "15m").run()
                T = lambda j: market.to_ist(m15.t[j]).strftime("%Y-%m-%d %H:%M")   # noqa: E731
                if m["pattern"] == "choch_ob":
                    hit = [ev for ev in e.events if ev["i"] == k and ev["type"] == "ob_touch" and ev["held"]
                           and round(e.obs[ev["ob"]]["bottom"], 4) == m["ob_bottom"]]
                    self.assertTrue(hit, (sid, sym, i))
                    pos, _z = e.range_position()
                    self.assertTrue(e.range["dir"] == 1 and 0 <= pos < 0.5)
                    self.assertEqual((st.entry_type, st.meta["order_above"]), ("stop", m15.h[k]))
                elif m["pattern"] == "sweep_reversal":
                    sw = [ev for ev in e.events if ev["type"] == "sweep" and ev["side"] == "ssl" and T(ev["i"]) == m["sweep_time"]]
                    self.assertEqual(sw[0]["level"], m["swept_level"])
                    self.assertTrue(k - 2 <= sw[0]["i"] <= k)
                    self.assertEqual((st.entry_type, st.meta["order_above"]), ("stop", m15.h[k]))
                else:
                    self.assertEqual(e.swing.trend, 1)
                    f = [x for x in e.fvgs if x["dir"] > 0 and round(x["top"], 4) == m["fvg_top"] and x["touch_i"] is not None
                         and T(x["touch_i"]) == m["touch_time"]]
                    self.assertTrue(f, (sid, sym, i))
                    self.assertGreater(m15.c[k], m["fvg_top"])
                pct = (st.entry - st.stop) / st.entry * 100
                self.assertTrue(0.3 - 1e-6 <= pct <= 2.0 + market.tick_size(st.stop) / st.entry * 100 + 1e-6, pct)
                self.assertEqual(st.style, "intraday")
                self.assertEqual(st.reasons[-1], smc.EVIDENCE_NOTE)
                self.assertLessEqual(datetime.datetime.fromisoformat(st.valid_until).time(), market.ENTRY_END)


# ------------------------------------------------------------------ the picker

SMC_KEYS = {"bias", "aligned", "last_event", "nearest", "zone", "summary", "available", "evidence_note", "timeframes"}


class SmcSchemaMixin(SchemaMixin):
    """The §6.1 schema checks with the SMC gate: with smc_filter on, a pick whose SMC bias is not bullish is not
    eligible whatever its other numbers; the other three gates are checked as before."""

    def check_pick(self, p, res):
        if res["inputs"].get("smc_filter") and (p.get("smc") or {}).get("bias") != "bullish":
            self.assertFalse(p["eligible"])
            self.assertIn("the SMC filter is on", p["ineligible_reason"])
            q = copy.deepcopy(p)
            ok = (p["scores"]["ev_r_net"] > 0 and p["reward_risk"] >= res["inputs"]["min_rr"] - 0.005
                  and p["probability"]["target_first_overall"] >= picker.MIN_P_HIT - 0.00005)
            if ok:                                  # only the SMC gate keeps it out
                q["eligible"], q["ineligible_reason"] = True, None
            return super().check_pick(q, res)
        return super().check_pick(p, res)


class PickerSmcTest(SmcSchemaMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kw = dict(capital=500000, target_pct=8, period="2w", risk_amount=30000, universe="nifty50")
        cls.off = run_pick(SWING_NOW, **kw)
        cls.on = run_pick(SWING_NOW, smc_filter=True, **kw)

    def check_block(self, b, timeframes):
        self.assertTrue(SMC_KEYS <= set(b), set(b))
        self.assertIn(b["bias"], ("bullish", "bearish", "neutral"))
        self.assertIsInstance(b["aligned"], bool)
        self.assertIn(b["zone"], ("discount", "premium", "equilibrium", None))
        self.assertEqual(set(b["nearest"]), {"bullish_ob", "bullish_fvg", "buy_side_liquidity", "sell_side_liquidity"})
        self.assertTrue(b["summary"].endswith(smc.EVIDENCE_NOTE))
        self.assertEqual(b["timeframes"], timeframes)
        if b["last_event"]:
            self.assertIn(b["last_event"]["type"], ("BOS", "CHoCH"))
            self.assertIn(b["last_event"]["dir"], ("up", "down"))

    def test_schema_and_smc_block(self):
        for r in (self.off, self.on):
            self.check_result(r)
            for p in picks_of(r):
                self.check_block(p["smc"], ["1d"])
                self.assertEqual(p["smc"]["as_of"], {"1d": "2026-11-23"})
        self.assertFalse(self.off["inputs"]["smc_filter"])
        self.assertTrue(self.on["inputs"]["smc_filter"])
        for r in (self.off, self.on):        # fixtures alone: no live check and no news, so the pinned picks hold
            self.assertFalse(r["live_check"]["enabled"])
            self.assertFalse(r["news"]["enabled"])
            self.assertTrue(all(p["live_check"] is None and p["news"] is None for p in picks_of(r)))
        self.assertIn(picker.SMC_FILTER_NOTE, self.on["warnings"])
        self.assertNotIn(picker.SMC_FILTER_NOTE, self.off["warnings"])

    def test_block_equals_the_engine_at_the_plan_bar(self):
        p = self.off["best"]
        with mock.patch.dict(os.environ, _env(SWING_NOW)):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            d = data.get_series(p["symbol"], "1d", picker.DAILY_LOOKBACK_DAYS)
        ref = smc.pick_block(smc.analyze_series(d, "1d")["state"])
        self.assertEqual(json.dumps(p["smc"], sort_keys=True), json.dumps(ref, sort_keys=True))

    def test_filter_never_changes_odds_or_ranking_numbers(self):
        a = {p["symbol"]: p for p in picks_of(self.off)}
        b = {p["symbol"]: p for p in picks_of(self.on)}
        self.assertEqual(set(a), set(b))
        for sym in a:
            for k in ("probability", "scores", "duration", "position", "entry", "stop", "target", "smc", "setup"):
                self.assertEqual(json.dumps(a[sym][k], sort_keys=True), json.dumps(b[sym][k], sort_keys=True), (sym, k))

    def test_filter_marks_non_bullish_candidates(self):
        for p in picks_of(self.on):
            if p["smc"]["bias"] != "bullish":
                self.assertFalse(p["eligible"])
                self.assertIn("the SMC filter is on and its daily SMC structure is %s, not bullish (a preference, "
                              "not an edge)" % p["smc"]["bias"], p["ineligible_reason"])
            else:
                twin = [q for q in picks_of(self.off) if q["symbol"] == p["symbol"]][0]
                self.assertEqual(p["eligible"], twin["eligible"])
                self.assertNotIn("SMC", p["ineligible_reason"] or "")
        for p in picks_of(self.off):
            self.assertNotIn("SMC filter", p["ineligible_reason"] or "")
        self.assertTrue(any(p["smc"]["bias"] != "bullish" for p in picks_of(self.on)))   # the case is exercised
        if self.on["best"]:
            self.assertEqual(self.on["best"]["smc"]["bias"], "bullish")

    def test_filter_demotes_a_bearish_best_pick(self):
        best = self.off["best"]["symbol"]
        real = picker._smc_block

        def fake(c, ctx):
            blk = real(c, ctx)
            if c["symbol"] == best:
                blk = dict(blk, bias="bearish", aligned=False)
            return blk
        kw = dict(capital=500000, target_pct=8, period="2w", risk_amount=30000, universe="nifty50")
        with mock.patch.object(picker, "_smc_block", side_effect=fake):
            off = run_pick(SWING_NOW, **kw)
            on = run_pick(SWING_NOW, smc_filter=True, **kw)
        self.assertEqual(off["best"]["symbol"], best)                     # without the filter nothing changes
        self.check_result(on)
        self.assertNotEqual((on["best"] or {}).get("symbol"), best)
        demoted = [p for p in picks_of(on) if p["symbol"] == best][0]
        self.assertFalse(demoted["eligible"])
        self.assertIn("SMC filter is on", demoted["ineligible_reason"])
        self.assertEqual(demoted["probability"], off["best"]["probability"])
        if on["best"] is None:
            # it was the only eligible one: the reason says the filter is what keeps it out
            self.assertTrue(on["no_pick_reason"].startswith("No stock clears the bar with the SMC filter on: "))
            self.assertIn("the leading one, %s," % best, on["no_pick_reason"])
            self.assertIn("a preference, not an edge", on["no_pick_reason"])
            self.assertTrue(on["no_pick_reason"].endswith(".") and ". " not in on["no_pick_reason"])
        txt = picker.format_text(on)
        self.assertIn("SMC filter on", txt)

    def test_text_shows_smc(self):
        txt = picker.format_text(self.off)
        self.assertIn("  SMC          bullish", txt)
        self.assertIn("  SMC context  ", txt)
        self.assertIn(smc.EVIDENCE_NOTE, txt)
        self.assertNotIn("SMC filter on", txt.splitlines()[1])

    def test_eligibility_unit(self):
        base = {"entry": 100.0, "stop": 95.0, "target": 106.0, "ev_r": 0.1, "ev_r_net": 0.06, "p_hit": 0.3}
        bull = smc.pick_block({"bias": 1, "internal_trend": 1, "dealing_range": None, "bull_ob": [], "bull_fvg": [],
                               "bsl": [], "ssl": [], "last_swing_break": None, "last_internal_break": None,
                               "interval": "1d", "as_of": "2026-11-23", "close": 100.0, "recent_sweep": None})
        bear = dict(bull, bias="bearish")
        self.assertEqual(picker._eligibility(dict(base, smc=bull), 1.0, smc_filter=True), (True, None))
        self.assertEqual(picker._eligibility(dict(base, smc=bear), 1.0), (True, None))       # filter off
        ok, why = picker._eligibility(dict(base, smc=bear), 1.0, smc_filter=True)
        self.assertFalse(ok)
        self.assertEqual(why, "Not eligible for the best pick: the SMC filter is on and its daily SMC structure is "
                              "bearish, not bullish (a preference, not an edge).")
        ok, why = picker._eligibility(dict(base, smc=smc.pick_block(None)), 1.0, smc_filter=True)
        self.assertIn("SMC structure is not available", why)


class PickerSmcSetupsTest(SmcSchemaMixin, unittest.TestCase):
    """The SMC setups go through the same plan, simulation, analogs and gates as every other setup."""

    def test_smc_setups_become_candidates(self):
        seen = set()
        for now, sid in (("2026-11-20 16:00", "smc_sweep_reversal"), ("2026-11-13 16:00", "smc_fvg_fill"),
                         ("2026-09-25 16:00", "smc_choch_ob")):
            r = run_pick(now, capital=500000, target_pct=3, period="1w", risk_amount=30000, universe="nifty50", top=10)
            self.check_result(r)
            ps = [p for p in picks_of(r) if p["setup"]["id"] == sid]
            self.assertTrue(ps, (now, sid))
            for p in ps:
                seen.add(sid)
                self.assertEqual(p["setup"]["label"], setups.SETUP_LABELS[sid])
                self.assertIn(smc.EVIDENCE_NOTE, p["reasons"])
                n_hist = p["probability"]["history"]["n"]
                if n_hist:                           # blended with this stock's own past signals of the setup
                    self.assertIn("blended with %d past setups" % n_hist, p["probability"]["method"])
                else:
                    self.assertIn("no past setups of this setup", p["probability"]["method"])
                self.assertEqual(p["plan_meta"]["setup_meta"]["smc"]["pattern"], sid[4:])
                self.assertEqual(p["setup"]["style"], "swing")
        self.assertEqual(seen, set(SMC_IDS))


class PickerSmcIntradayTest(SmcSchemaMixin, unittest.TestCase):
    def test_live_intraday_block_reads_daily_and_15m(self):
        r = run_pick(LIVE_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000, symbols=M5_NAMES)
        self.check_result(r)
        ps = picks_of(r)
        self.assertTrue(ps)
        for p in ps:
            b = p["smc"]
            self.assertEqual(b["timeframes"], ["1d", "15m"])
            self.assertEqual(b["as_of"]["1d"], "2026-11-16")              # the session before, never today's bar
            self.assertLessEqual(b["as_of"]["15m"], "2026-11-17 10:00")    # 10:00-10:15 is the last completed bar
            self.assertTrue(b["summary"].endswith(smc.EVIDENCE_NOTE))
            self.assertIn(b["bias"], ("bullish", "bearish", "neutral"))
        r2 = run_pick(LIVE_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000, symbols=M5_NAMES,
                      smc_filter=True)
        self.check_result(r2)
        for p in picks_of(r2):
            if p["smc"]["bias"] != "bullish":
                self.assertIn("SMC structure (daily and 15-minute) is", p["ineligible_reason"])

    def test_15m_smc_setups_become_live_candidates(self):
        for now, sym, sid in (("2026-11-17 11:01", "ITC.NS", "smc_choch_ob_15m"),
                              ("2026-11-17 10:01", "INFY.NS", "smc_sweep_reversal_15m"),
                              ("2026-11-23 10:46", "TCS.NS", "smc_fvg_fill_15m")):
            r = run_pick(now, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000, symbols=[sym])
            self.check_result(r)
            ps = picks_of(r)
            self.assertEqual([p["setup"]["id"] for p in ps], [sid], now)
            p = ps[0]
            self.assertEqual((p["setup"]["style"], p["position"]["product"], p["chart"]["interval"]),
                             ("intraday", "MIS", "5m"))
            self.assertIn(smc.EVIDENCE_NOTE, p["reasons"])
            self.assertEqual(p["plan_meta"]["setup_meta"]["smc"]["timeframe"], "15m")
            n_hist = p["probability"]["history"]["n"]
            self.assertIn(("blended with %d past signals on 5-minute bars" % n_hist) if n_hist else
                          "no past signals of this setup", p["probability"]["method"])
            self.assertEqual(p["smc"]["timeframes"], ["1d", "15m"])

    def test_next_session_block(self):
        r = run_pick(NEXT_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000, symbols=M5_NAMES)
        self.check_result(r)
        for p in picks_of(r):
            self.assertEqual(p["smc"]["as_of"]["1d"], "2026-11-20")
            self.assertEqual(p["smc"]["as_of"]["15m"], "2026-11-20 15:00")   # closing auction: last bar 15:00


class CliSmcFilterTest(unittest.TestCase):
    def run_cli(self, now, *args):
        env = dict(os.environ)
        env.pop("NSETRADER_PROVIDERS", None)
        env.update(_env(now))
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        p = subprocess.run([sys.executable, "-m", "nsetrader", "pick"] + list(args), cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=300)
        return p.returncode, p.stdout, p.stderr

    def test_flag(self):
        args = ["--capital", "500000", "--pct", "8", "--period", "2w", "--risk", "30k",
                "--symbols", "TITAN.NS,ASIANPAINT.NS,SUNPHARMA.NS,LT.NS", "--quiet"]
        code, out, err = self.run_cli(SWING_NOW, *(args + ["--smc-filter", "--json"]))
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertTrue(res["inputs"]["smc_filter"])
        self.assertIn(picker.SMC_FILTER_NOTE, res["warnings"])
        for p in picks_of(res):
            self.assertIn("smc", p)
            if p["smc"]["bias"] != "bullish":
                self.assertFalse(p["eligible"])
        code, out, err = self.run_cli(SWING_NOW, *(args + ["--json"]))
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["inputs"]["smc_filter"])
        code, out, err = self.run_cli(SWING_NOW, *(args + ["--smc-filter"]))
        self.assertEqual(code, 0, err)
        self.assertIn("· SMC filter on", out)
        self.assertIn("SMC filter on: only a candidate whose SMC structure is bullish", out)
        code, out, _err = self.run_cli(SWING_NOW, "--help")
        self.assertIn("--smc-filter", out)


if __name__ == "__main__":
    unittest.main()
