"""Tests for nsetrader.picker and the `pick` CLI (DESIGN.md §1, §5, §6.1).

Offline: real NSE bars from tests/fixtures/market/ (Moneycontrol, captured 2026-11-24) through the
fixture provider ($NSETRADER_FIXTURES) with the clock pinned ($NSETRADER_NOW), a throw-away
$NSETRADER_CACHE, no network. The moments used:

  swing        Tue 24 Nov 2026 10:00 (NSE holiday, Prakash Gurpurb): data to the 23 Nov close,
               1 week = Wed 25 Nov .. Tue 1 Dec (5 sessions): no eligible pick for any target (reward:risk
               < 1.0, or under 10% odds counting the fill); 2 weeks at 8% = Wed 25 Nov .. Tue 8 Dec (10
               sessions) has eligible picks after charges (SWING_BEST_*)
  min_rr       Fri 30 Oct 2026 16:40, 1 week at 3%: nothing at min_rr 1.0, a pick with reward:risk < 1 at 0.5
  intraday     Tue 17 Nov 2026 10:16 (live, entry window): last completed 5-minute bar 10:10-10:15,
               where HDFCBANK.NS has opening-range / previous-day-high breakouts
  next session Fri 20 Nov 2026 16:00 (after the close): a plan for Mon 23 Nov; Sat 21 Nov and the
               24 Nov holiday plan for the next session too; 23 Nov 09:20 plans for that same day

Speed, measured live on 2026-11-24 (NIFTY 200 swing, capital 5,00,000, 3%, 1w, risk 30,000) is in the
integration summary; run: NSETRADER_CACHE=$(mktemp -d) python3 -m nsetrader pick --universe nifty200 ...
"""

import copy
import datetime
import functools
import importlib.util
import json
import os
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

from nsetrader import DISCLAIMER, costs, data, market, picker, setups, simulate  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "market")
M5_NAMES = ["RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "TCS.NS", "SBIN.NS", "BHARTIARTL.NS",
            "AXISBANK.NS", "KOTAKBANK.NS", "LT.NS", "ITC.NS", "M&M.NS", "BAJFINANCE.NS", "TATASTEEL.NS",
            "BAJAJ-AUTO.NS"]
SWING_NOW = "2026-11-24 10:00"
SWING_PCT = 5
SWING_BEST_PCT = 8          # 2 weeks at 8% on 24 Nov: eligible picks after charges
SWING_BEST_PERIOD = "2w"
MINRR_NOW = "2026-10-30 16:40"
LIVE_NOW = "2026-11-17 10:16"
NEXT_NOW = "2026-11-20 16:00"
INR_RE = re.compile(r"₹\d{1,3}(,\d{2})*(,\d{3})?(\.\d{2})?|₹\d{1,3}(\.\d{2})?")
NUM = (int, float)

_CACHE = None


def setUpModule():
    global _CACHE
    _CACHE = tempfile.mkdtemp(prefix="nsetrader-picker-test-")


def tearDownModule():
    if _CACHE:
        shutil.rmtree(_CACHE, ignore_errors=True)


def _env(now):
    env = {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": now, "NSETRADER_CACHE": _CACHE}
    return env


def run_pick(now, **kw):
    with mock.patch.dict(os.environ, _env(now)):
        os.environ.pop("NSETRADER_PROVIDERS", None)
        # these tests pin the classic swing setups (DESIGN §4.6); the researched strategies, the swing default since
        # 2026-12-05, are tested in tests/test_strategies.py
        kw.setdefault("strategy_set", "classic")
        return picker.pick(**kw)


def picks_of(res):
    return ([res["best"]] if res["best"] else []) + res["alternatives"]


def _strip_volatile(res):
    r = copy.deepcopy(res)
    r.pop("generated_at", None)
    r.pop("timing", None)
    return r


# ------------------------------------------------------------------ §6.1 schema

def _is(v, types):
    if types is None:
        return v is None
    if not isinstance(types, tuple):
        types = (types,)
    if v is None:
        return None in types
    if isinstance(v, bool):
        return bool in types
    return isinstance(v, tuple(t for t in types if t is not None))


TOP = {"ok": bool, "generated_at": str, "inputs": dict, "mode": str, "horizon": dict, "market": dict,
       "regime": dict, "data": dict, "scanned": dict, "best": (dict, None), "alternatives": list,
       "no_pick_reason": (str, None), "warnings": list, "disclaimer": str}
INPUTS = {"capital": NUM, "target_pct": NUM, "period": str, "risk_amount": NUM + (None,),
          "risk_pct": NUM + (None,), "risk_budget": NUM, "universe": str, "symbols": (list, None)}
HORIZON = {"sessions": int, "label": str, "start": str, "end": str, "flat_by": (str, None),
           "entry_window": (list, None), "session_date": (str, None), "next_session_plan": bool}
MARKET = {"now": str, "date": str, "state": str, "holiday_name": (str, None), "open": str, "close": str,
          "flat_by": str, "entry_window": list, "in_entry_window": bool, "minutes_to_flat_by": (int, None),
          "next_open": str, "next_session_date": str, "holidays_known_through": (str, None), "warnings": list}
REGIME = {"index": str, "trend": str, "close": NUM + (None,), "above_ema20": (bool, None),
          "above_ema50": (bool, None), "above_ema200": (bool, None), "note": str}
DATA = {"providers_used": list, "delayed": bool, "as_of": (str, None), "notes": list}
SCANNED = {"universe": int, "with_data": int, "liquid": int, "with_setup": int, "simulated": int}
PICK = {"rank": int, "symbol": str, "name": (str, None), "industry": (str, None), "last_price": NUM,
        "last_time": str, "setup": dict, "entry": dict, "stop": dict, "target": dict, "reward_risk": NUM,
        "probability": dict, "duration": dict, "position": dict, "exit_plan": dict, "signals": list,
        "reasons": list, "warnings": list, "realistic_target_pct": NUM, "scores": dict, "chart": dict}
SETUP = {"id": str, "label": str, "score": int}
ENTRY = {"type": str, "price": NUM, "zone": None, "valid_until": str, "instruction": str}
STOP = {"price": NUM, "pct": NUM, "basis": str}
TARGET = {"price": NUM, "pct": NUM, "basis": str, "ta_target": NUM + (None,), "ta_basis": (str, None)}
PROB = {"target_first": NUM, "stop_first": NUM, "neither": NUM, "p_fill": NUM + (None,), "method": str,
        "history": dict}
HIST = {"n": int, "target_first": int, "stop_first": int, "neither": int, "hit_rate": NUM + (None,)}
DURATION = {"median": (int, None), "p25": (int, None), "p75": (int, None), "unit": str, "label": str,
            "eta": (str, None), "eta_label": (str, None), "likely_within_period": bool}
POSITION = {"qty": int, "value": NUM, "capital_used_pct": NUM, "limited_by": str, "product": str,
            "risk_budget": NUM, "risk_budget_source": str, "budget_used_pct": NUM, "max_loss": NUM,
            "max_loss_net": NUM, "profit_at_target": NUM, "profit_at_target_net": NUM,
            "return_on_capital_pct": NUM, "charges": dict, "skip_reason": None}
EXIT = {"target": dict, "stop": dict, "time_exit": dict, "trail": str, "steps": list}
SCORES = {"rank_score": NUM, "setup": NUM, "p_hit": NUM, "ev_r": NUM, "liquidity_cr": NUM}
CHART = {"interval": str, "levels": dict}


class SchemaMixin:
    def check(self, obj, spec, where):
        self.assertIsInstance(obj, dict, where)
        for k, t in spec.items():
            self.assertIn(k, obj, "%s is missing %r" % (where, k))
            self.assertTrue(_is(obj[k], t), "%s[%r] = %r is not %r" % (where, k, obj[k], t))

    def check_result(self, res):
        self.check(res, TOP, "result")
        self.assertTrue(res["ok"])
        self.assertEqual(res["disclaimer"], DISCLAIMER)
        self.check(res["inputs"], INPUTS, "inputs")
        self.check(res["horizon"], HORIZON, "horizon")
        self.check(res["market"], MARKET, "market")
        self.check(res["regime"], REGIME, "regime")
        self.assertEqual(res["regime"]["index"], "NIFTY 50")
        self.assertIn(res["regime"]["trend"], ("up", "sideways", "down", "unknown"))
        self.check(res["data"], DATA, "data")
        self.assertTrue(res["data"]["delayed"])
        self.check(res["scanned"], SCANNED, "scanned")
        sc = res["scanned"]
        self.assertGreaterEqual(sc["universe"], sc["with_data"])
        self.assertGreaterEqual(sc["with_data"], sc["liquid"])
        self.assertGreaterEqual(sc["liquid"], sc["with_setup"])
        self.assertGreaterEqual(sc["with_setup"], sc["simulated"])
        datetime.datetime.fromisoformat(res["generated_at"])
        json.dumps(res, allow_nan=False, ensure_ascii=False)       # strict JSON: no NaN / inf
        picks = picks_of(res)
        for p in picks:
            self.check_pick(p, res)
        ranks = [p["rank"] for p in picks]
        self.assertEqual(ranks, list(range(1, len(picks) + 1)))
        # k1: eligible picks first, ranked by p_hit x (0.75 + 0.25 x p_fill), then ev_r_net; then the rest by ev_r_net
        elig = [p for p in picks if p["eligible"]]
        inel = [p for p in picks if not p["eligible"]]
        self.assertEqual(picks, elig + inel, "eligible picks come first")
        keys = [(p["scores"]["rank_score"], p["scores"]["ev_r_net"]) for p in elig]
        self.assertEqual(keys, sorted(keys, reverse=True), "eligible picks are ranked best first")
        evs = [p["scores"]["ev_r_net"] for p in inel]
        self.assertEqual(evs, sorted(evs, reverse=True), "closest candidates are ranked by ev_r_net")
        if res["best"] is None:
            self.assertTrue(res["no_pick_reason"])
            self.assertEqual(elig, [], "no best pick means nothing is eligible")
        else:
            self.assertIsNone(res["no_pick_reason"])
            self.assertTrue(res["best"]["eligible"])
        self.assertIsInstance(res["inputs"]["min_rr"], float)

    def check_pick(self, p, res):
        w = "pick %s" % p.get("symbol")
        self.check(p, PICK, w)
        self.assertRegex(p["symbol"], r"^[A-Z0-9&\-]{1,20}\.NS$")
        self.check(p["setup"], SETUP, w + ".setup")
        self.check(p["entry"], ENTRY, w + ".entry")
        self.assertIn(p["entry"]["type"], ("market", "stop", "limit"))
        self.check(p["stop"], STOP, w + ".stop")
        self.check(p["target"], TARGET, w + ".target")
        self.check(p["probability"], PROB, w + ".probability")
        self.check(p["probability"]["history"], HIST, w + ".probability.history")
        self.check(p["duration"], DURATION, w + ".duration")
        self.check(p["position"], POSITION, w + ".position")
        for leg in ("at_target", "at_stop"):
            self.assertIn(leg, p["position"]["charges"])
            self.assertTrue(_is(p["position"]["charges"][leg]["total"], NUM))
        self.check(p["exit_plan"], EXIT, w + ".exit_plan")
        for k in ("target", "stop"):
            self.check(p["exit_plan"][k], {"price": NUM, "action": str}, w + ".exit_plan." + k)
        self.check(p["exit_plan"]["time_exit"], {"at": str, "action": str}, w + ".exit_plan.time_exit")
        self.assertTrue(p["exit_plan"]["steps"])
        for s in p["exit_plan"]["steps"]:
            self.assertIsInstance(s, str)
        self.check(p["scores"], SCORES, w + ".scores")
        # k1 eligibility: ev_r_net > 0 (after charges), reward:risk >= min_rr, p_hit >= MIN_P_HIT
        min_rr = res["inputs"]["min_rr"]
        ok = (p["scores"]["ev_r_net"] > 0 and p["reward_risk"] >= min_rr - 0.005
              and p["probability"]["target_first_overall"] >= picker.MIN_P_HIT - 0.00005
              and (p.get("live_check") or {}).get("verdict") != "invalidated")   # live check: today's prices
        self.assertIsInstance(p["eligible"], bool)
        self.assertEqual(p["eligible"], ok, w)
        if p["eligible"]:
            self.assertIsNone(p["ineligible_reason"])
        else:
            self.assertTrue(p["ineligible_reason"].startswith("Not eligible for the best pick: "))
            self.assertIn(p["ineligible_reason"], p["warnings"])
        pf = p["probability"]["p_fill"]
        self.assertEqual(p["probability"]["conditional_on_fill"], pf is not None)
        self.assertAlmostEqual(p["probability"]["target_first_overall"],
                               p["probability"]["target_first"] * (1.0 if pf is None else pf), places=3)
        self.assertAlmostEqual(p["scores"]["rank_score"],
                               p["scores"]["p_hit"] * (1.0 if pf is None else 0.75 + 0.25 * pf), places=3)
        self.check(p["chart"], CHART, w + ".chart")
        for k in ("entry", "stop", "target", "ta_target"):
            self.assertIn(k, p["chart"]["levels"])
        for sig in p["signals"]:
            self.check(sig, {"name": str, "value": str, "ok": bool}, w + ".signal")
        for r in p["reasons"] + p["warnings"]:
            self.assertIsInstance(r, str)
        # levels: stop < entry < target, on the NSE tick, target = entry x (1 + pct) rounded down
        e, s, t = p["entry"]["price"], p["stop"]["price"], p["target"]["price"]
        self.assertLess(s, e)
        self.assertLess(e, t)
        ref = p["plan_meta"]["tick_ref_close"]
        for x in (e, s, t, p["orders"]["buy_limit"], p["orders"]["stop_limit"]):
            # on the stock's tick for the month (the larger of the price's and the month-end close's tick)
            self.assertAlmostEqual(market.round_to_tick(x, "nearest", ref_close=ref), x, places=6)
        pct = res["inputs"]["target_pct"]
        self.assertAlmostEqual(t, market.round_to_tick(e * (1 + pct / 100.0), "down"), places=6)
        self.assertEqual(p["chart"]["levels"]["entry"], e)
        self.assertEqual(p["exit_plan"]["stop"]["price"], s)
        self.assertEqual(p["exit_plan"]["target"]["price"], t)
        pr = p["probability"]
        self.assertAlmostEqual(pr["target_first"] + pr["stop_first"] + pr["neither"], 1.0, places=3)
        for k in ("target_first", "stop_first", "neither"):
            self.assertTrue(0.0 <= pr[k] <= 1.0)
        self.assertEqual(p["scores"]["p_hit"], round(pr["target_first"], 4))
        self.assertAlmostEqual(p["reward_risk"], round((t - e) / (e - s), 2), places=2)
        # risk sizing (§1): within capital and the rupee budget, charges included
        pos = p["position"]
        cap = res["inputs"]["capital"]
        budget = res["inputs"]["risk_budget"]
        self.assertGreater(pos["qty"], 0)
        self.assertLessEqual(pos["qty"] * e, cap + 1e-6)
        self.assertLessEqual(pos["max_loss_net"], budget + 1e-6)
        self.assertEqual(pos["risk_budget"], budget)
        self.assertEqual(pos["product"], "CNC" if res["mode"] == "swing" else "MIS")
        # sized on the orders' worst prices (the buy limit and the stop's limit), as trader-budget does,
        # on NSE's monthly tick (the previous month-end close is the reference, DESIGN §4.2)
        with market.tick_reference((p.get("plan_meta") or {}).get("tick_ref_close")):
            od = costs.order_prices(e, s, p["entry"]["type"])
        self.assertEqual((p["orders"]["buy_limit"], p["orders"]["stop_limit"]), (od["buy_limit"], od["stop_limit"]))
        self.assertEqual((pos["buy_limit"], pos["stop_limit"]), (od["buy_limit"], od["stop_limit"]))
        again = costs.size_position(cap, od["buy_limit"], od["stop_limit"], t, pos["product"],
                                    risk_amount=res["inputs"]["risk_amount"], risk_pct=res["inputs"]["risk_pct"])
        self.assertEqual(again["qty"], pos["qty"])
        self.assertEqual(again["limited_by"], pos["limited_by"])
        q, L, SL = pos["qty"], od["buy_limit"], od["stop_limit"]
        # F1/F16: the worst fill the plan allows (buy at the limit, stop filled at its limit) is within the budget
        self.assertLessEqual(q * (L - SL) + costs.charges(q * L, q * SL, pos["product"])["total"], budget + 1e-6)
        # k2: the shares and the buy-side charges fit the capital
        self.assertLessEqual(pos["cash_needed"], cap + 1e-6)
        self.assertGreater(pos["profit_at_target_net"], 0, "a target that loses money after charges is skipped")
        self.assertIn(market.format_inr(L), p["entry"]["instruction"] + " ".join(p["exit_plan"]["steps"]))
        # plain-language rupees in the exit steps
        steps = " ".join(p["exit_plan"]["steps"])
        self.assertIn(market.format_inr(e), steps)
        self.assertIn(market.format_inr(s), steps)
        self.assertIn(market.format_inr(t), steps)
        # one exit order per position (docs/research/brokers-india.md): never a stop AND a separate target sell
        self.assertNotIn("SL-M", steps + p["exit_plan"]["stop"]["action"])
        self.assertNotIn("and the target sell", steps)
        self.assertIn("ONE", steps)
        if res["mode"] == "swing":
            self.assertIn("GTT OCO", steps)
        else:
            self.assertIn("modify it into a LIMIT sell at %s" % market.format_inr(t), steps)
            self.assertIn("Never place a separate target sell", steps)
        self.assertIn(market.format_inr(SL), steps)
        self.assertIn(market.format_inr(budget, 0), steps)
        self.assertIn("including charges", steps)


# ------------------------------------------------------------------ swing

class SwingTest(SchemaMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stages = []
        cls.res = run_pick(SWING_NOW, capital=500000, target_pct=SWING_BEST_PCT, period=SWING_BEST_PERIOD,
                           risk_amount=30000, universe="nifty50", progress=lambda *a: cls.stages.append(a))

    def test_schema_and_levels(self):
        self.check_result(self.res)
        self.assertIsNotNone(self.res["best"])
        self.assertEqual(len(self.res["alternatives"]), 4)

    def test_mode_and_horizon(self):
        r = self.res
        self.assertEqual(r["mode"], "swing")
        hz = r["horizon"]
        self.assertEqual((hz["sessions"], hz["start"], hz["end"]), (10, "2026-11-25", "2026-12-08"))
        self.assertEqual(hz["label"], "2 weeks (10 sessions)")
        self.assertIsNone(hz["flat_by"])
        self.assertIsNone(hz["entry_window"])
        self.assertIsNone(hz["session_date"])
        self.assertFalse(hz["next_session_plan"])
        self.assertEqual(r["market"]["state"], "holiday")
        self.assertTrue(any("closed today" in w and "Prakash Gurpurb" in w for w in r["warnings"]), r["warnings"])
        self.assertEqual(r["inputs"]["risk_amount"], 30000)
        self.assertEqual(r["inputs"]["risk_budget"], 30000)
        self.assertEqual(r["inputs"]["universe"], "nifty50")
        self.assertEqual(r["data"]["providers_used"], ["fixture"])
        self.assertEqual(r["data"]["as_of"], "2026-11-23T15:30:00+05:30")

    def test_swing_pick_details(self):
        b = self.res["best"]
        self.assertEqual(b["chart"]["interval"], "1d")
        self.assertEqual(b["duration"]["unit"], "sessions")
        if b["duration"]["eta"]:
            eta = datetime.date.fromisoformat(b["duration"]["eta"])
            self.assertTrue(market.is_trading_day(eta))
            self.assertTrue(datetime.date(2026, 11, 25) <= eta)
            self.assertRegex(b["duration"]["eta_label"], r"^by (Mon|Tue|Wed|Thu|Fri) \d{1,2} [A-Z][a-z]{2}$")
        if b["entry"]["type"] == "stop":
            self.assertIsNotNone(b["probability"]["p_fill"])
            self.assertRegex(b["entry"]["valid_until"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertIn("valid until", b["entry"]["instruction"])
            self.assertIn("limit %s" % market.format_inr(b["orders"]["buy_limit"]), b["entry"]["instruction"])
            self.assertTrue(b["probability"]["conditional_on_fill"])
            self.assertIn("if the entry fills", picker.format_text(self.res))
        self.assertEqual(b["target"]["basis"], "your 8% target")
        self.assertTrue(b["probability"]["method"].startswith("3,000 simulated paths"))

    def test_exit_plan_swing(self):
        for p in [self.res["best"]] + self.res["alternatives"]:
            ex = p["exit_plan"]
            self.assertEqual(ex["time_exit"]["at"], "2026-12-08 15:15")        # market.flat_by(8 Dec) = 15:15
            self.assertIn("If neither has hit by the close of Tue 8 Dec, sell at market", ex["time_exit"]["action"])
            self.assertIn("cancel the GTT", ex["time_exit"]["action"])
            self.assertIn(ex["time_exit"]["action"], ex["steps"])
            self.assertIn("up to the entry", ex["trail"])
            self.assertIn(ex["trail"], ex["steps"])
            self.assertIn("(CNC, delivery)", ex["steps"][0])
            self.assertTrue(ex["steps"][0].startswith("Buy %s share" % market.format_indian(p["position"]["qty"], 0)))
            worst = [s for s in ex["steps"] if s.startswith("Worst case at the stop")]
            self.assertEqual(len(worst), 1)
            self.assertIn("of your ₹30,000 risk budget", worst[0])
            self.assertIn(market.format_inr(p["position"]["max_loss_net"], 0), worst[0])
            self.assertIn("Sell all at %s" % market.format_inr(p["target"]["price"]), ex["target"]["action"])
            self.assertIn("Stop-loss sell at %s" % market.format_inr(p["stop"]["price"]), ex["stop"]["action"])
            self.assertIn("GTT OCO stop leg", ex["stop"]["action"])
            self.assertIn("GTT OCO target leg", ex["target"]["action"])
            self.assertIn("modify the GTT's stop leg", ex["trail"])
            for s in ex["steps"]:
                for m in re.finditer(r"₹[\d,]+(\.\d+)?", s):
                    self.assertRegex(m.group(0), r"^₹(\d{1,2},)?(\d{2},)*\d{1,3}(\.\d{2})?$", s)

    def test_progress_stages(self):
        names = [a[0] for a in self.stages]
        for st in picker.STAGES:
            self.assertIn(st, names)
        first = [names.index(st) for st in picker.STAGES]
        self.assertEqual(first, sorted(first), "stages come in the UI's order")
        for a in self.stages:
            self.assertEqual(len(a), 4)
            stage, done, total, msg = a
            self.assertIsInstance(done, int)
            self.assertIsInstance(total, int)
            self.assertIsInstance(msg, str)

    def test_deterministic(self):
        again = run_pick(SWING_NOW, capital=500000, target_pct=SWING_BEST_PCT, period=SWING_BEST_PERIOD,
                         risk_amount=30000, universe="nifty50")
        self.assertEqual(json.dumps(_strip_volatile(self.res), sort_keys=True),
                         json.dumps(_strip_volatile(again), sort_keys=True))

    def test_bad_progress_callback_does_not_break(self):
        def boom(*a):
            raise RuntimeError("callback bug")
        r = run_pick(SWING_NOW, capital=500000, target_pct=3, period="1w", risk_amount=30000,
                     symbols=["INDIGO.NS", "BEL.NS"], progress=boom)
        self.assertTrue(r["ok"])

    def test_top_and_symbols(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=3, period="1w", risk_amount=30000,
                     symbols="indigo, BEL.NS,INDIGO.NS", top=2)
        self.assertEqual(r["inputs"]["universe"], "custom")
        self.assertEqual(r["inputs"]["symbols"], ["INDIGO.NS", "BEL.NS"])
        self.assertEqual(r["scanned"]["universe"], 2)
        self.assertLessEqual(len(r["alternatives"]), 1)
        self.check_result(r)

    def test_text_output(self):
        txt = picker.format_text(self.res)
        b = self.res["best"]
        for s in ("BEST PICK", "ALTERNATIVES", "Entry", "Stop loss", "Target", "Duration", "Probability",
                  "Quantity", "Worst case", "Exit plan", b["symbol"], market.format_inr(b["entry"]["price"]),
                  "1. Buy", DISCLAIMER, "Wed 25 Nov 2026 to Tue 8 Dec 2026", "₹5,00,000", "₹30,000",
                  "min reward:risk 1.0", "Average"):
            self.assertIn(s, txt)
        self.assertLess(txt.index("BEST PICK"), txt.index("ALTERNATIVES"))


class RiskSizingTest(SchemaMixin, unittest.TestCase):
    """Rs 30,000 risk: capital-limited and risk-limited sizes, the >10% warning, skips (§1)."""

    SYMS = ["INDIGO.NS", "ADANIPORTS.NS", "BEL.NS", "TITAN.NS", "HCLTECH.NS"]

    def test_risk_limited(self):
        r = run_pick(SWING_NOW, capital=50_00_000, target_pct=SWING_PCT, period="1w", risk_amount=30000,
                     symbols=self.SYMS)
        self.check_result(r)
        self.assertTrue(picks_of(r))
        for p in picks_of(r):
            pos = p["position"]
            self.assertEqual(pos["limited_by"], "risk")
            self.assertLessEqual(pos["max_loss_net"], 30000)
            e, s, t = p["entry"]["price"], p["stop"]["price"], p["target"]["price"]
            one_more = costs.size_position(10 ** 9, e, s, t, "CNC", risk_amount=10 ** 9)
            # one more share would cost more than the budget at the orders' worst prices (charges included)
            L, SL = p["orders"]["buy_limit"], p["orders"]["stop_limit"]
            q = pos["qty"] + 1
            loss = q * (L - SL) + costs.charges(q * L, q * SL, "CNC")["total"]
            self.assertGreater(loss, 30000)
            self.assertGreater(one_more["qty"], 0)
            self.assertIn("risk budget decided the size", pos["limit_note"])
            self.assertLess(pos["capital_used_pct"], 100)
        self.assertFalse(any("risk budget of" in w for w in r["warnings"]))

    def test_capital_limited_and_budget_warning(self):
        r = run_pick(SWING_NOW, capital=1_00_000, target_pct=SWING_PCT, period="1w", risk_amount=30000,
                     symbols=self.SYMS)
        self.check_result(r)
        self.assertTrue(picks_of(r))
        for p in picks_of(r):
            pos = p["position"]
            self.assertEqual(pos["limited_by"], "capital")
            q, L = pos["qty"] + 1, p["orders"]["buy_limit"]
            self.assertGreater(q * L + costs.charges(q * L, 0, "CNC")["total"], 100000)   # k2: cash incl. charges
            self.assertIn("Capital decided the size", pos["limit_note"])
        w = [x for x in r["warnings"] if "risk budget of ₹30,000 is 30% of your ₹1,00,000 capital" in x]
        self.assertEqual(len(w), 1, r["warnings"])
        for p in picks_of(r):
            self.assertFalse(any("risk budget of" in x for x in p["warnings"]), "said once, not per pick")

    def test_risk_pct_and_default(self):
        r = run_pick(SWING_NOW, capital=10_00_000, target_pct=3, period="1w", risk_pct=2, symbols=self.SYMS)
        self.assertEqual(r["inputs"]["risk_budget"], 20000)
        self.assertEqual(r["inputs"]["risk_budget_source"], "pct")
        if r["best"]:
            self.assertEqual(r["best"]["position"]["risk_budget_source"], "pct")
        d = run_pick(SWING_NOW, capital=10_00_000, target_pct=3, period="1w", symbols=self.SYMS)
        self.assertEqual(d["inputs"]["risk_budget"], 10000)          # default 1% of capital
        both = run_pick(SWING_NOW, capital=10_00_000, target_pct=3, period="1w", risk_amount=7000, risk_pct=5,
                        symbols=self.SYMS)
        self.assertEqual(both["inputs"]["risk_budget"], 7000)        # rupees win

    def test_skip_when_one_share_exceeds_budget(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=3, period="1w", risk_amount=12, symbols=self.SYMS)
        self.check_result(r)
        sc = r["scanned"]
        self.assertEqual(sc["sized"], 0)
        self.assertGreater(sc["skipped_by_size"], 0)
        self.assertEqual(sc["skipped_by_size"], len(sc["skip_reasons"]))
        for x in sc["skip_reasons"]:
            self.assertRegex(x["reason"], r"^one share risks ₹[\d,]+\.\d{2}, more than your ₹12 budget$")
        self.assertIsNone(r["best"])
        self.assertEqual(r["alternatives"], [])
        self.assertIn("risk budget", r["no_pick_reason"])

    def test_skip_when_one_share_exceeds_capital(self):
        r = run_pick(SWING_NOW, capital=1000, target_pct=3, period="1w", risk_amount=500,
                     symbols=["INDIGO.NS", "TITAN.NS"])
        sc = r["scanned"]
        self.assertGreater(sc["skipped_by_size"], 0)
        for x in sc["skip_reasons"]:
            self.assertRegex(x["reason"], r"^one share costs ₹[\d,]+\.\d{2}, more than your ₹1,000 capital$")

    def test_bad_inputs(self):
        bad = [dict(capital=0, target_pct=3, period="1w"), dict(capital=1000, target_pct=0, period="1w"),
               dict(capital=1000, target_pct=60, period="1w"), dict(capital=1000, target_pct=3, period="9y"),
               dict(capital=1000, target_pct=3, period="200d"),
               dict(capital=1000, target_pct=3, period="1w", risk_amount=2000),
               dict(capital=1000, target_pct=3, period="1w", risk_pct=0),
               dict(capital=1000, target_pct=3, period="1w", symbols=["TCS.BO"])]
        bad += [dict(capital=1000, target_pct=3, period="1w", min_rr=-1),
                dict(capital=1000, target_pct=3, period="1w", min_rr=11),
                dict(capital=1000, target_pct=3, period="1w", min_rr="lots")]
        for kw in bad:
            with self.assertRaises(picker.PickError, msg=str(kw)):
                run_pick(SWING_NOW, **kw)


class StretchTest(SchemaMixin, unittest.TestCase):
    def test_unrealistic_target(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=20, period="2d", risk_amount=30000, universe="nifty50")
        self.check_result(r)
        self.assertTrue(any(w.startswith("Your 20% in 2 days (2 sessions) is a stretch: the best candidate has a ")
                            and "% is realistic." in w for w in r["warnings"]), r["warnings"])
        picks = ([r["best"]] if r["best"] else []) + r["alternatives"]
        self.assertTrue(picks)
        if r["best"] is None:
            self.assertRegex(r["no_pick_reason"], r"^No stock clears the bar for \+20% in 2 days \(2 sessions\): none of "
                                                  r"the \d+ candidates .*; the closest, [A-Z0-9&\-]+\.NS, has a \d+% "
                                                  r"chance( if its entry fills \(it fills on about \d+% of paths\))?, "
                                                  r"reward:risk [\d.]+ and -?[\d.]+ R on average after charges; .*about "
                                                  r"[\d.]+% is realistic in 2 days \(2 sessions\)")
        for p in picks:
            self.assertLess(p["realistic_target_pct"], 20)
            self.assertFalse(p["duration"]["likely_within_period"] and p["probability"]["target_first"] < 0.2)


# ------------------------------------------------------------------ intraday

class IntradayLiveTest(SchemaMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = run_pick(LIVE_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000,
                           symbols=M5_NAMES)

    def test_schema(self):
        self.check_result(self.res)
        self.assertIsNotNone(self.res["best"])

    def test_live_horizon(self):
        hz = self.res["horizon"]
        self.assertEqual(self.res["mode"], "intraday")
        self.assertFalse(hz["next_session_plan"])
        self.assertEqual(hz["session_date"], "2026-11-17")
        self.assertEqual((hz["start"], hz["end"]), ("2026-11-17", "2026-11-17"))
        self.assertEqual(hz["flat_by"], "15:05")                 # market.flat_by(17 Nov 2026), closing auction
        self.assertEqual(hz["entry_window"], ["09:30", "14:30"])
        self.assertEqual(self.res["market"]["state"], "open")
        self.assertTrue(any("exit everything by 15:05 IST" in w for w in self.res["warnings"]))

    def test_setups_from_the_last_completed_bar(self):
        b = self.res["best"]
        with mock.patch.dict(os.environ, _env(LIVE_NOW)):
            m5 = data.get_series(b["symbol"], "5m", picker.INTRADAY_LOOKBACK_DAYS)
            d1 = data.get_series(b["symbol"], "1d", picker.DAILY_LOOKBACK_DAYS)
            idx = data.index_series("NIFTY 50", "1d", picker.DAILY_LOOKBACK_DAYS)
        self.assertEqual(m5.ist(len(m5) - 1).strftime("%Y-%m-%d %H:%M"), "2026-11-17 10:10")   # no look-ahead
        found = setups.detect_intraday_at(m5, len(m5) - 1, d1, idx)
        self.assertIn(b["setup"]["id"], [s.id for s in found])
        st = [s for s in found if s.id == b["setup"]["id"]][0]
        self.assertEqual(b["entry"]["price"], st.entry)
        self.assertEqual(b["stop"]["price"], st.stop)
        self.assertEqual(b["entry"]["valid_until"], st.valid_until)

    def test_intraday_pick_details(self):
        b = self.res["best"]
        self.assertEqual(b["position"]["product"], "MIS")
        self.assertEqual(b["chart"]["interval"], "5m")
        du = b["duration"]
        self.assertEqual(du["unit"], "minutes")
        if du["eta"]:
            self.assertRegex(du["eta"], r"^\d{2}:\d{2}$")
            self.assertLessEqual(du["eta"], "15:05")
            self.assertGreaterEqual(du["eta"], "10:15")
            self.assertRegex(du["eta_label"], r"^(by about \d{2}:\d{2} IST|not before the 15:05 flat-by)$")
        vu = datetime.datetime.fromisoformat(b["entry"]["valid_until"])
        self.assertLessEqual(vu.time(), datetime.time(14, 30))
        self.assertEqual(vu.date(), datetime.date(2026, 11, 17))
        ex = b["exit_plan"]
        self.assertEqual(ex["time_exit"]["at"], "2026-11-17 15:05")
        self.assertTrue(ex["time_exit"]["action"].startswith("Exit everything by 15:05 IST"))
        self.assertEqual(ex["steps"][-1], ex["time_exit"]["action"])
        self.assertIn("(MIS, intraday)", ex["steps"][0])
        self.assertIn("15-minute bar", ex["trail"])

    def test_no_setup_outside_signal_bars(self):
        # 09:31: only the opening range exists; nothing has fired on a completed post-09:30 bar yet
        r = run_pick("2026-11-17 09:31", capital=200000, target_pct=0.8, period="intraday", risk_amount=5000,
                     symbols=M5_NAMES)
        self.check_result(r)
        self.assertFalse(r["horizon"]["next_session_plan"])
        if r["best"] is None and not r["alternatives"]:
            self.assertIn("5-minute bars", r["no_pick_reason"])


class NextSessionTest(SchemaMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = run_pick(NEXT_NOW, capital=200000, target_pct=1.5, period="intraday", risk_amount=5000,
                           universe="nifty50")

    def test_schema(self):
        self.check_result(self.res)
        self.assertTrue(self.res["best"] or self.res["alternatives"])

    def test_plan_for_next_session(self):
        r = self.res
        hz = r["horizon"]
        self.assertTrue(hz["next_session_plan"])
        self.assertEqual(hz["session_date"], "2026-11-23")
        self.assertEqual(hz["flat_by"], "15:05")
        self.assertEqual(hz["label"], "Plan for Mon 23 Nov, flat by 15:05")
        self.assertTrue(any("This is a plan for Mon 23 Nov 2026" in w for w in r["warnings"]), r["warnings"])
        for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
            self.assertTrue(p["setup"]["id"].startswith("next_"))
            self.assertEqual(p["entry"]["type"], "stop")
            self.assertEqual(p["entry"]["valid_until"], "2026-11-23T14:30:00+05:30")
            self.assertIn("after 09:30 on Mon 23 Nov", p["entry"]["instruction"])
            steps = p["exit_plan"]["steps"]
            self.assertTrue(steps[0].startswith("On Mon 23 Nov wait for the 09:15-09:30 opening range"))
            self.assertTrue(any("re-run the pick after 09:30" in s for s in steps))
            self.assertEqual(p["exit_plan"]["time_exit"]["at"], "2026-11-23 15:05")
            self.assertIn("Levels are provisional until the 09:15-09:30 opening range is known on Mon 23 Nov.",
                          p["warnings"])
            self.assertEqual(p["duration"]["unit"], "minutes")
            self.assertIsNotNone(p["probability"]["p_fill"])

    def test_one_stop_rule_after_0930(self):                         # F7
        for p in picks_of(self.res):
            confirm = [s for s in p["exit_plan"]["steps"] if s.startswith("After 09:30 confirm the levels")]
            self.assertEqual(len(confirm), 1, p["exit_plan"]["steps"])
            for txt in (confirm[0], p["stop"]["basis"]):
                self.assertIn("one tick below the 09:15-09:30 midpoint", txt)
                self.assertIn("one tick above the 09:15-09:30 high", txt)
                self.assertIn("0.3", txt)
            self.assertNotIn("keep the stop at", confirm[0])

    def test_holiday_weekend_and_preopen_plan_next_session(self):
        for now, session, word in (("2026-11-24 10:00", "2026-11-25", "Prakash Gurpurb"),
                                   ("2026-11-21 11:00", "2026-11-23", "weekend"),
                                   ("2026-11-20 14:45", "2026-11-23", "entry window"),
                                   ("2026-11-23 09:20", "2026-11-23", "opening range has not finished")):
            r = run_pick(now, capital=200000, target_pct=1.5, period="intraday", risk_amount=5000,
                         symbols=M5_NAMES)
            self.check_result(r)
            hz = r["horizon"]
            self.assertTrue(hz["next_session_plan"], now)
            self.assertEqual(hz["session_date"], session, now)
            self.assertTrue(any(word in w for w in r["warnings"]), (now, r["warnings"]))
            for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
                self.assertEqual(p["entry"]["valid_until"][:10], session)

    def test_deterministic(self):
        again = run_pick(NEXT_NOW, capital=200000, target_pct=1.5, period="intraday", risk_amount=5000,
                         universe="nifty50")
        self.assertEqual(json.dumps(_strip_volatile(self.res), sort_keys=True),
                         json.dumps(_strip_volatile(again), sort_keys=True))


class PrerankAndClockTest(SchemaMixin, unittest.TestCase):
    def test_live_prerank_keeps_the_cap(self):
        with mock.patch.object(picker, "INTRADAY_MAX_NAMES", 10):
            r = run_pick(LIVE_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000,
                         universe="nifty50")
        self.check_result(r)
        sc = r["scanned"]
        self.assertEqual(sc["dropped"]["pre_ranked_out"], sc["liquid"] - 10)
        self.assertTrue(any("kept the top 10 for 5-minute bars" in n for n in r["data"]["notes"]))
        kept = 10 - sc["dropped"].get("no_intraday_bars", 0)
        self.assertGreaterEqual(kept, 0)

    def test_now_argument_pins_the_clock(self):
        with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": FIX, "NSETRADER_CACHE": _CACHE}):
            os.environ.pop("NSETRADER_NOW", None)
            os.environ.pop("NSETRADER_PROVIDERS", None)
            a = picker.pick(500000, 3, "1w", risk_amount=30000, symbols=["INDIGO.NS", "BEL.NS"],
                            now=datetime.datetime(2026, 11, 24, 10, 0, tzinfo=market.IST), strategy_set="classic")
            self.assertNotIn("NSETRADER_NOW", os.environ)          # restored afterwards
        b = run_pick(SWING_NOW, capital=500000, target_pct=3, period="1w", risk_amount=30000,
                     symbols=["INDIGO.NS", "BEL.NS"])
        self.assertEqual(json.dumps(_strip_volatile(a), sort_keys=True), json.dumps(_strip_volatile(b), sort_keys=True))
        self.assertEqual(a["generated_at"], "2026-11-24T10:00:00+05:30")


# ------------------------------------------------------------------ eligibility (k1) and the review fixes

def _stub_setup(entry, stop, entry_type="stop", valid_until="2026-11-26", meta=None, score=60.0):
    return setups.Setup(id="breakout_20d", label="20-day breakout on volume", style="swing", entry_type=entry_type,
                        entry=entry, stop=stop, stop_basis="test", ta_target=None, ta_basis=None, score=score,
                        signals=[], reasons=[], valid_until=valid_until, bar_index=0, meta=dict(meta or {}))


class EligibilityTest(SchemaMixin, unittest.TestCase):
    """k1: the best pick needs ev_r_net > 0 (after charges), reward:risk >= min_rr (default 1.0) and p_hit >= MIN_P_HIT."""

    @classmethod
    def setUpClass(cls):
        cls.none = run_pick(SWING_NOW, capital=500000, target_pct=3, period="1w", risk_amount=30000,
                            universe="nifty50")

    def test_no_eligible_candidate(self):
        r = self.none
        self.check_result(r)
        self.assertIsNone(r["best"])
        alts = r["alternatives"]
        self.assertTrue(alts)
        self.assertTrue(all(not p["eligible"] for p in alts))
        evs = [p["scores"]["ev_r_net"] for p in alts]
        self.assertEqual(evs, sorted(evs, reverse=True), "closest candidates by ev_r_net")
        lead = alts[0]
        why = r["no_pick_reason"]
        self.assertTrue(why.startswith("No stock clears the bar for +3% in 1 week (5 sessions): none of the "), why)
        self.assertIn("the closest, %s, has a %d%% chance" % (lead["symbol"],
                                                               round(lead["probability"]["target_first"] * 100)), why)
        self.assertIn("reward:risk %.2f and " % lead["reward_risk"], why)
        self.assertIn("would give it reward:risk 1.0", why)          # what would work, with numbers
        self.assertIn("is realistic in 1 week (5 sessions)", why)
        self.assertTrue(why.endswith(".") and ". " not in why, "one sentence")
        txt = picker.format_text(r)
        self.assertIn("NO PICK: " + why, txt)
        self.assertIn("CLOSEST CANDIDATES (none is eligible", txt)
        self.assertIn("Not eligible for the best pick: reward:risk", txt)
        self.assertNotIn("BEST PICK", txt)

    def test_min_rr_lowers_the_bar(self):
        base = run_pick(MINRR_NOW, capital=500000, target_pct=3, period="1w", risk_amount=30000, universe="nifty50")
        self.assertIsNone(base["best"])
        r = run_pick(MINRR_NOW, capital=500000, target_pct=3, period="1w", risk_amount=30000, universe="nifty50",
                     min_rr=0.5)
        self.check_result(r)
        self.assertEqual(r["inputs"]["min_rr"], 0.5)
        self.assertIsNotNone(r["best"])
        self.assertGreaterEqual(r["best"]["reward_risk"], 0.5)
        self.assertLess(r["best"]["reward_risk"], 1.0)
        self.assertGreater(r["best"]["scores"]["ev_r_net"], 0)

    def test_rarely_filled_buy_stop_is_not_eligible(self):           # F4: odds counting the fill
        r = self.none
        sun = [p for p in r["alternatives"] if p["symbol"] == "SUNPHARMA.NS"]
        if not sun:
            self.skipTest("SUNPHARMA.NS is not among the closest candidates")
        p = sun[0]
        self.assertTrue(p["probability"]["conditional_on_fill"])
        self.assertLess(p["probability"]["target_first_overall"], picker.MIN_P_HIT)
        self.assertIn("counting the fill", p["ineligible_reason"])
        if r["alternatives"][0] is p:
            self.assertIn("if its entry fills (it fills on about", r["no_pick_reason"])

    def test_eligibility_and_ranking_rules(self):
        def cand(sym, rank, ev, score=50.0, liq=100.0):
            return {"symbol": sym, "rank_score": rank, "ev_r": ev, "ev_r_net": ev, "setup": _stub_setup(100, 95, score=score),
                    "liquidity_cr": liq}
        cs = [cand("D.NS", 0.40, 0.10, liq=50), cand("A.NS", 0.40, 0.20), cand("C.NS", 0.40, 0.10, score=70),
              cand("B.NS", 0.50, 0.01), cand("E.NS", 0.40, 0.10, liq=500)]
        order = [c["symbol"] for c in sorted(cs, key=picker._eligible_key)]
        self.assertEqual(order, ["B.NS", "A.NS", "C.NS", "E.NS", "D.NS"])   # odds, then ev_r_net, setup, liquidity
        base = {"entry": 100.0, "stop": 95.0, "target": 106.0, "ev_r": 0.1, "ev_r_net": 0.06, "p_hit": 0.3}
        self.assertEqual(picker._eligibility(dict(base), 1.0), (True, None))
        ok, why = picker._eligibility(dict(base, target=104.0), 1.0)
        self.assertFalse(ok)
        self.assertIn("reward:risk 0.80 is below the 1.0 minimum", why)
        ok, why = picker._eligibility(dict(base, ev_r_net=-0.004), 1.0)        # positive before charges is not enough
        self.assertFalse(ok)
        self.assertIn("the average simulated outcome after charges is -0.004 R (0.10 R before charges), not positive", why)
        ok, why = picker._eligibility(dict(base, p_hit=0.0976), 1.0)
        self.assertIn("under 10% (9.8%)", why)
        ok, why = picker._eligibility(dict(base, p_hit=0.41, probability={"p_fill": 0.16}), 1.0)   # F4: count the fill
        self.assertFalse(ok)
        self.assertIn("counting the fill is under 10% (6.6%: 41% if filled x 16% fill)", why)
        self.assertTrue(picker._eligibility(dict(base, p_hit=0.41, probability={"p_fill": 0.8}), 1.0)[0])
        self.assertTrue(picker._eligibility(dict(base, target=104.0), 0.5)[0])


class OrderPricesTest(SchemaMixin, unittest.TestCase):
    """F1/F16: sized on the orders' worst prices; the plan never allows a fill that breaks the budget."""

    def test_intraday_market_entry_cannot_chase_past_the_budget(self):
        r = run_pick("2026-11-19 10:50", capital=5000000, target_pct=1.5, period="intraday", risk_amount=5000,
                     symbols="BAJAJ-AUTO.NS")
        self.check_result(r)
        p = picks_of(r)[0]
        self.assertEqual(p["entry"]["type"], "market")
        L, SL, q = p["orders"]["buy_limit"], p["orders"]["stop_limit"], p["position"]["qty"]
        self.assertEqual(L, market.round_to_tick(p["entry"]["price"] * 1.001, "up"))
        self.assertIn("do not chase above %s" % market.format_inr(L), p["exit_plan"]["steps"][0])
        self.assertLessEqual(q * (L - SL) + costs.charges(q * L, q * SL, "MIS")["total"], 5000)

    def test_swing_market_entry_has_a_limit(self):
        r = run_pick("2026-11-23 14:00", capital=5000000, target_pct=3, period="1w", risk_amount=30000,
                     symbols="TRENT.NS")
        p = picks_of(r)[0]
        self.assertEqual(p["entry"]["type"], "market")
        L = p["orders"]["buy_limit"]
        self.assertIn("LIMIT buy at %s" % market.format_inr(L), p["exit_plan"]["steps"][0])
        self.assertIn("LIMIT buy at %s" % market.format_inr(L), p["entry"]["instruction"])
        self.assertNotIn("more than 1% above", p["entry"]["instruction"] + " ".join(p["exit_plan"]["steps"]))
        q, SL = p["position"]["qty"], p["orders"]["stop_limit"]
        self.assertLessEqual(q * (L - SL) + costs.charges(q * L, q * SL, "CNC")["total"], 30000)

    def test_analogs_get_a_partial_of_setups_history(self):          # k3
        seen = []
        real = simulate.analogs

        def spy(series, setup_id, target_pct, horizon_bars, **kw):
            seen.append(kw.get("history"))
            return real(series, setup_id, target_pct, horizon_bars, **kw)
        with mock.patch.object(simulate, "analogs", spy):
            run_pick(LIVE_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000,
                     symbols=["HDFCBANK.NS"])
            run_pick(SWING_NOW, capital=500000, target_pct=SWING_PCT, period="1w", risk_amount=30000,
                     symbols=["TITAN.NS"])
        self.assertGreaterEqual(len(seen), 2)
        for h in seen:
            self.assertIsInstance(h, functools.partial)
            self.assertIs(h.func, setups.history)
            self.assertIn("index", h.keywords)
        self.assertTrue(any("daily" in h.keywords for h in seen))

    def test_live_stop_entry_fill_odds_end_at_valid_until(self):     # F9
        now = "2026-11-06 09:36"
        r = run_pick(now, capital=200000, target_pct=1.0, period="intraday", risk_amount=5000, symbols="M&M.NS")
        p = picks_of(r)[0]
        self.assertEqual(p["entry"]["type"], "stop")
        until = datetime.datetime.fromisoformat(p["entry"]["valid_until"]).strftime("%H:%M")
        with mock.patch.dict(os.environ, _env(now)):
            m5 = data.get_series("M&M.NS", "5m", picker.INTRADAY_LOOKBACK_DAYS)
            want = simulate.p_fill(m5, p["entry"]["price"], slot_aware=True, until=until)
            to_1430 = simulate.p_fill(m5, p["entry"]["price"], slot_aware=True)
        self.assertEqual(p["probability"]["p_fill"], round(want, 4))
        self.assertLess(want, to_1430)

    def test_tick_reference_is_the_month_end_close(self):           # F11
        r = run_pick(SWING_NOW, capital=500000, target_pct=SWING_PCT, period="1w", risk_amount=30000,
                     symbols=["TITAN.NS", "BEL.NS"])
        with mock.patch.dict(os.environ, _env(SWING_NOW)):
            for p in picks_of(r):
                d1 = data.get_series(p["symbol"], "1d", picker.DAILY_LOOKBACK_DAYS)
                self.assertEqual(p["plan_meta"]["tick_ref_close"], market.month_end_close(d1, "2026-11-25"))
                self.assertEqual(p["plan_meta"]["tick_size"],
                                 market.tick_size(p["entry"]["price"], p["plan_meta"]["tick_ref_close"]))


class InSessionSwingTest(SchemaMixin, unittest.TestCase):
    """F2/F12: a swing pick made while NSE is open starts on the next session and says so."""

    def test_plan_starts_on_the_next_session(self):
        r = run_pick("2026-11-23 14:00", capital=500000, target_pct=3, period="1w", risk_amount=30000,
                     universe="nifty50")
        self.check_result(r)
        self.assertEqual((r["horizon"]["start"], r["horizon"]["end"]), ("2026-11-25", "2026-12-01"))
        self.assertTrue(any(w.startswith("NSE is open now (14:00 IST), so this swing plan starts at the open on "
                                         "Wed 25 Nov") for w in r["warnings"]), r["warnings"])
        self.assertTrue(picks_of(r))
        for p in picks_of(r):
            text = p["entry"]["instruction"] + " " + " ".join(p["exit_plan"]["steps"])
            self.assertNotIn("Mon 23 Nov", text)                     # never worded around a time already past
            self.assertNotIn("at the open on Mon", text)
            self.assertGreaterEqual(p["entry"]["valid_until"], "2026-11-25")

    def test_before_the_open_the_plan_starts_today(self):
        r = run_pick("2026-11-23 09:00", capital=500000, target_pct=3, period="1w", risk_amount=30000,
                     symbols=["TRENT.NS", "INDIGO.NS", "BEL.NS"])
        self.assertEqual(r["horizon"]["start"], "2026-11-23")
        self.assertFalse(any("NSE is open now" in w for w in r["warnings"]))

    def test_todays_forming_bar_drops_used_setups(self):
        class Daily:
            last_bar_complete = False

            def __init__(self, h, l, c):  # noqa: E741
                self.d = [datetime.date(2026, 11, 20), datetime.date(2026, 11, 23)]
                self.h, self.l, self.c = [104.0, h], [99.0, l], [103.0, c]

            def __len__(self):
                return 2

            def date(self, i):
                return self.d[i]
        ctx = {"mode": "swing", "start": datetime.date(2026, 11, 25), "in_session": True,
               "today": datetime.date(2026, 11, 23)}
        stop_entry = _stub_setup(105.0, 95.0, "stop", "2026-11-25")
        self.assertIsNone(picker._swing_skip(stop_entry, {"daily": Daily(104.5, 100.0, 104.0)}, ctx))
        self.assertIn("buy-stop ₹105.00 already traded today (high ₹106.00)",
                      picker._swing_skip(stop_entry, {"daily": Daily(106.0, 100.0, 104.0)}, ctx))
        self.assertIn("stop ₹95.00 already traded today (low ₹94.50)",
                      picker._swing_skip(stop_entry, {"daily": Daily(104.0, 94.5, 96.0)}, ctx))
        mkt = _stub_setup(103.0, 95.0, "market", "2026-11-25")
        self.assertIn("above the plan's buy limit ₹103.11",
                      picker._swing_skip(mkt, {"daily": Daily(104.0, 100.0, 103.5)}, ctx))
        done = Daily(106.0, 94.0, 104.0)
        done.last_bar_complete = True
        self.assertIsNone(picker._swing_skip(stop_entry, {"daily": done}, ctx))     # not today's forming bar
        old = _stub_setup(105.0, 95.0, "stop", "2026-11-24")
        self.assertIn("expired on Tue 24 Nov", picker._swing_skip(old, {"daily": done}, dict(ctx, in_session=False)))


class ChargesAndTextTest(unittest.TestCase):
    """F5/F13 (targets that charges eat), F6/F8/F18 text details."""

    def test_target_below_the_charges_is_refused(self):
        for pct in (0.05, 0.2):
            with self.assertRaises(picker.PickError) as cm:
                run_pick(SWING_NOW, capital=500000, target_pct=pct, period="2d", risk_amount=30000,
                         universe="nifty50")
            self.assertIn("does not cover the round-trip charges", str(cm.exception))
        with self.assertRaises(picker.PickError):
            run_pick(NEXT_NOW, capital=200000, target_pct=0.01, period="intraday", risk_amount=5000,
                     symbols=M5_NAMES)

    def test_small_target_warns_and_never_loses_at_the_target(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=0.3, period="2d", risk_amount=30000, universe="nifty50")
        self.assertTrue(any("small next to the round-trip charges" in w for w in r["warnings"]), r["warnings"])
        for p in picks_of(r):
            self.assertGreater(p["position"]["profit_at_target_net"], 0)
            self.assertNotIn("-₹", " ".join(p["exit_plan"]["steps"]))

    def test_plan_setup_skips_a_target_eaten_by_charges(self):
        ctx = {"mode": "swing", "pct": 0.25, "capital": 5000000, "risk_amount": 200.0, "risk_pct": None,
               "product": "CNC"}
        plan, why = picker._plan_setup(_stub_setup(1000.0, 990.0, "market"), ctx, None)
        self.assertIsNone(plan)
        self.assertIn("round-trip charges", why)
        self.assertIn("would lose about", why)
        plan, why = picker._plan_setup(_stub_setup(500.0, 495.0, "market"), dict(ctx, pct=0.015), None)
        self.assertIsNone(plan)
        self.assertIn("less than two ticks", why)
        self.assertEqual(picker._fmt_r(-0.004), "-0.004")
        self.assertEqual(picker._fmt_r(0.213), "0.21")

    def test_stop_clamp_rounds_down_and_warns(self):
        self.assertEqual(picker._clamp_stop(6340.0, 5816.5, 174.3836, "swing"), (5816.5, None))
        self.assertEqual(picker._clamp_stop(6340.0, 5700.0, 174.3836, "swing"),
                         (market.round_to_tick(6340.0 - 3 * 174.3836, "down"), "max"))
        self.assertEqual(picker._clamp_stop(1000.0, 999.5, None, "intraday"), (997.0, "min"))
        r = run_pick("2026-11-19 12:30", capital=200000, target_pct=1.5, period="intraday", risk_amount=5000,
                     symbols="BHARTIARTL.NS")
        p = picks_of(r)[0]
        self.assertIn("the minimum", p["stop"]["basis"])
        self.assertEqual((p["plan_meta"]["stop_clamp"], p["plan_meta"]["stop_clamp_source"]), ("min", "setup"))
        self.assertTrue(any("smallest stop distance allowed" in w for w in p["warnings"]), p["warnings"])

    def test_unlikely_alternatives_show_no_due_date(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=15, period="2d", risk_amount=30000, universe="nifty50")
        for p in picks_of(r):
            du = p["duration"]
            if not du["likely_within_period"] and du["median"] is None:
                self.assertIsNone(du["eta_label"])
                self.assertIn("not reached in most paths even in 6 sessions", du["label"])
        for line in picker.format_text(r).splitlines():
            if line.startswith("  #"):
                self.assertNotRegex(line, r"0% target first.*· by ")

    def test_data_note_names_the_provider(self):
        s = data.Series("TCS.NS", "1d", "moneycontrol",
                        notes=["yahoo: HTTP 429 rate limited; skipping yahoo for 15 minutes"])
        with mock.patch.dict(os.environ, _env(SWING_NOW)):
            block = picker._data_block([s], [], None, 1)
        self.assertTrue(any(n.endswith("used Moneycontrol") for n in block["notes"]), block["notes"])

    def test_text_header_names_the_provider(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=SWING_PCT, period="1w", risk_amount=30000,
                     symbols=["TITAN.NS"])
        self.assertIn("Data: offline fixtures, delayed", picker.format_text(r))

    def test_docstring_rank_formula(self):
        self.assertNotIn("rank_score = p_hit +", picker.__doc__)
        self.assertIn("p_hit x (0.75 + 0.25 x p_fill)", picker.__doc__)


# ------------------------------------------------------------------ live check and news per pick (phase 2)

_PINNED = ("probability", "scores", "duration", "position", "entry", "stop", "target", "setup", "orders",
           "reward_risk", "smc")


def _same_numbers(test, a, b, syms=None):
    a = {p["symbol"]: p for p in picks_of(a)}
    b = {p["symbol"]: p for p in picks_of(b)}
    for sym in syms or (set(a) & set(b)):
        for k in _PINNED:
            test.assertEqual(json.dumps(a[sym][k], sort_keys=True), json.dumps(b[sym][k], sort_keys=True), (sym, k))


def _forced(verdicts):
    """A check_many that runs the real check, then forces the verdict of the named symbols (mechanism tests)."""
    from nsetrader import livecheck
    real = livecheck.check_many

    def fake(items, **kw):
        out = real(items, **kw)
        for sym, v in verdicts.items():
            if sym in out:
                out[sym] = dict(out[sym], verdict=v, verdict_label=v.title(),
                                reason="the stop ₹1.00 traded at ₹0.90 (forced in the test)",
                                badge={"label": "Live: " + v, "tone": "bad", "title": "forced"})
        return out
    return fake


class LiveCheckTest(SchemaMixin, unittest.TestCase):
    """pick(live_check=...) on the fixture series (docs/design/livecheck.md §6): off by default under fixtures;
    on, it never changes a probability, a score, a level or a quantity; an invalidated pick loses the best spot."""

    @classmethod
    def setUpClass(cls):
        cls.kw = dict(capital=200000, target_pct=0.8, period="intraday", risk_amount=5000, symbols=M5_NAMES)
        cls.off = run_pick(LIVE_NOW, **cls.kw)
        cls.on = run_pick(LIVE_NOW, live_check=True, **cls.kw)

    def test_off_by_default_under_fixtures(self):
        self.assertEqual(self.off["live_check"]["enabled"], False)
        self.assertIn("fixtures", self.off["live_check"]["reason"])
        self.assertFalse(self.off["inputs"]["live_check"])
        self.assertFalse(self.off["news"]["enabled"])
        for p in picks_of(self.off):
            self.assertIsNone(p["live_check"])
            self.assertIsNone(p["news"])
        with mock.patch.dict(os.environ, {"NSETRADER_LIVECHECK": "0", "NSETRADER_PICK_NEWS": "off"}):
            self.assertEqual(picker._switch(None, "NSETRADER_LIVECHECK"), False)
            self.assertEqual(picker._switch(None, "NSETRADER_PICK_NEWS"), False)
            self.assertEqual(picker._switch(True, "NSETRADER_LIVECHECK"), True)
            self.assertEqual(picker.live_check_enabled()[0], False)
        with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": ""}):
            os.environ.pop("NSETRADER_LIVECHECK", None)
            self.assertEqual(picker._switch(None, "NSETRADER_LIVECHECK"), True)
            self.assertEqual(picker.live_check_enabled(), (True, None))

    def test_on_confirms_the_live_pick_and_changes_no_number(self):
        r = self.on
        self.check_result(r)
        self.assertTrue(r["inputs"]["live_check"])
        self.assertEqual(r["best"]["symbol"], self.off["best"]["symbol"])
        self.assertEqual([p["symbol"] for p in picks_of(r)], [p["symbol"] for p in picks_of(self.off)])
        _same_numbers(self, self.off, r)
        lc = r["best"]["live_check"]
        self.assertEqual(lc["verdict"], "confirmed", lc["reason"])
        self.assertEqual(lc["session_state"], "live")
        self.assertEqual(lc["as_of"], "2026-11-17T10:15:00+05:30")
        self.assertEqual(lc["provider"], "fixture")
        for k in ("verdict", "verdict_label", "reason", "score", "signals", "badge", "note", "last_price", "levels"):
            self.assertIn(k, lc)
        blk = r["live_check"]
        self.assertTrue(blk["enabled"])
        self.assertGreaterEqual(blk["checked"], 1)
        self.assertEqual(blk["invalidated"], 0)
        self.assertEqual(blk["session_state"], "live")
        self.assertLessEqual(blk["seconds"], blk["budget_s"] + 5)
        self.assertTrue(any(n.startswith("Live check: ") for n in r["data"]["notes"]))
        self.assertIn("Live check   CONFIRMED", picker.format_text(r))

    def test_holiday_swing_is_judged_on_the_last_session(self):
        r = run_pick(SWING_NOW, capital=500000, target_pct=SWING_BEST_PCT, period=SWING_BEST_PERIOD,
                     risk_amount=30000, universe="nifty50", live_check=True)
        base = run_pick(SWING_NOW, capital=500000, target_pct=SWING_BEST_PCT, period=SWING_BEST_PERIOD,
                        risk_amount=30000, universe="nifty50")
        self.check_result(r)
        self.assertEqual(r["best"]["symbol"], base["best"]["symbol"])
        _same_numbers(self, base, r)
        self.assertEqual(r["live_check"]["session_state"], "holiday")
        for p in picks_of(r):
            self.assertNotEqual(p["live_check"]["verdict"], "invalidated")
            self.assertFalse(any(w.startswith("Live check") for w in p["warnings"]), p["warnings"])

    def test_invalidated_best_is_replaced_or_leaves_no_pick(self):
        best = self.off["best"]["symbol"]
        from nsetrader import livecheck
        with mock.patch.object(livecheck, "check_many", _forced({best: "invalidated"})):
            r = run_pick(LIVE_NOW, live_check=True, **self.kw)
        self.check_result(r)
        _same_numbers(self, self.off, r)
        moved = next(p for p in picks_of(r) if p["symbol"] == best)
        self.assertFalse(moved["eligible"])
        self.assertIn("today's prices invalidated it: the stop", moved["ineligible_reason"])
        self.assertEqual(moved["warnings"][0], moved["ineligible_reason"])
        self.assertEqual(r["live_check"]["invalidated"], 1)
        others = [p for p in picks_of(self.off) if p["eligible"] and p["symbol"] != best]
        if others:
            self.assertEqual(r["best"]["symbol"], others[0]["symbol"])
        else:
            self.assertIsNone(r["best"])
            self.assertTrue(r["no_pick_reason"].startswith("No pick right now: today's prices invalidated the "
                                                           "candidate that qualified"), r["no_pick_reason"])
            self.assertIn(best, r["no_pick_reason"])

    def test_caution_and_no_live_data_warn_only(self):
        best = self.off["best"]["symbol"]
        from nsetrader import livecheck
        for verdict, start in (("caution", "Live check (as of 10:15 IST"), ("no_live_data", "Live check skipped: ")):
            with mock.patch.object(livecheck, "check_many", _forced({best: verdict})):
                r = run_pick(LIVE_NOW, live_check=True, **self.kw)
            self.assertEqual(r["best"]["symbol"], best, verdict)
            self.assertTrue(r["best"]["eligible"])
            self.assertTrue(any(w.startswith(start) for w in r["best"]["warnings"]), (verdict, r["best"]["warnings"]))
            _same_numbers(self, self.off, r)

    def test_replacement_and_second_round_unit(self):
        """_live_check on bare candidates: invalidated leaders leave the eligible list in order, a second round
        checks the eligible ones the first round did not reach, the rest keep their order."""
        from nsetrader import livecheck

        class St:
            score = 50

        def cand(sym, rank, ev, eligible=True):
            return {"symbol": sym, "eligible": eligible, "ineligible_reason": None if eligible else
                    "Not eligible for the best pick: reward:risk 0.50 is below the 1.0 minimum.",
                    "rank_score": rank, "ev_r_net": ev, "setup": St(), "liquidity_cr": 100.0}
        elig = [cand("A%d.NS" % k, 0.9 - k / 100.0, 0.5) for k in range(6)]
        inel = [cand("Z.NS", 0.2, -0.1, eligible=False)]
        seen = []

        def fake_many(items, **kw):
            seen.append([it["symbol"] for it in items])
            return {it["symbol"]: dict(livecheck._failed(it["symbol"], None, market.now_ist(), "x"),
                                       verdict="invalidated" if it["symbol"] in ("A0.NS", "A1.NS", "A2.NS", "A3.NS")
                                       else "confirmed", reason="its target traded") for it in items}
        ctx = {"mode": "swing"}
        with mock.patch.object(picker, "_plan_for_check", lambda c, ctx, hz: {"symbol": c["symbol"]}), \
                mock.patch.object(livecheck, "check_many", fake_many):
            e2, i2, blk, inv = picker._live_check(list(elig), list(inel), 1, ctx, {}, picker._Progress(None),
                                                  _time_now())
        self.assertEqual(seen[0], ["A0.NS", "A1.NS", "A2.NS", "A3.NS", "Z.NS"])      # top 1 + 3 spares + 1 ineligible
        self.assertEqual(seen[1], ["A4.NS"])                                          # the new leader, unchecked
        self.assertEqual([c["symbol"] for c in e2], ["A4.NS", "A5.NS"])
        self.assertEqual([c["symbol"] for c in i2][:1], ["A0.NS"])
        self.assertEqual(blk["rounds"], 2)
        self.assertEqual(blk["invalidated"], 4)
        self.assertEqual([s for s, _w in inv], ["A0.NS", "A1.NS", "A2.NS", "A3.NS"])
        self.assertTrue(all("today's prices invalidated it: its target traded." in c["ineligible_reason"]
                            for c in i2 if c["symbol"].startswith("A")))

    def test_hosted_budget(self):
        with mock.patch.dict(os.environ, {"VERCEL": "1"}):
            self.assertEqual(picker._time_left_budget(_time_now(), 25, 20), 20.0)
            self.assertEqual(picker._time_left_budget(_time_now() - 275, 25, 20), 0.0)
        os.environ.pop("VERCEL", None)
        self.assertEqual(picker._time_left_budget(_time_now() - 1000, 25, 20), 25.0)


def _time_now():
    import time
    return time.time()


class NewsPerPickTest(unittest.TestCase):
    """pick(news=True) with the ET fixtures (tests/fixtures/news) and Gemini off: one block per pick, a bearish
    warning only for clearly bearish news, never a change to a number or the order."""

    def _run(self, fake_scores=None):
        from nsetrader import gemini, newsfeed
        fix = os.path.join(ROOT, "tests", "fixtures", "news")

        def fetch(url):
            for name, (path, _label) in newsfeed.FEEDS.items():
                if path in url:
                    fn = os.path.join(fix, "et-%s.xml" % name)
                    if os.path.isfile(fn):
                        with open(fn, "rb") as f:
                            return f.read()
            return b"<rss><channel></channel></rss>"
        real_market = newsfeed.market_items
        real_company = newsfeed.company_news

        news_now = "2026-12-01 18:00"            # the ET fixtures were captured on 1 Dec; the picks use 24 Nov bars

        def market_items(feeds, **kw):
            kw.update(fetch=fetch, now=news_now)
            return real_market(feeds, **kw)

        def company_news(sym, **kw):
            kw.update(fetch=fetch, now=news_now, google=False)
            return real_company(sym, **kw)
        patches = [mock.patch.object(newsfeed, "market_items", market_items),
                   mock.patch.object(newsfeed, "company_news", company_news),
                   mock.patch.dict(os.environ, {"NSETRADER_GEMINI": "0"})]
        if fake_scores is not None:
            patches.append(mock.patch.object(gemini, "lexicon_scores", fake_scores))
        for pt in patches:
            pt.start()
        try:
            # HDFCBANK.NS is the live intraday pick here and the ET fixtures name it three times
            kw = dict(capital=200000, target_pct=0.8, period="intraday", risk_amount=5000, symbols=M5_NAMES)
            return run_pick(LIVE_NOW, news=True, **kw), run_pick(LIVE_NOW, **kw)
        finally:
            for pt in reversed(patches):
                pt.stop()

    def test_news_blocks(self):
        r, base = self._run()
        self.assertTrue(r["news"]["enabled"])
        self.assertEqual(r["news"]["engine"], "lexicon")
        _same_numbers(self, base, r)
        self.assertEqual([p["symbol"] for p in picks_of(r)], [p["symbol"] for p in picks_of(base)])
        for p in picks_of(r):
            nb = p["news"]
            self.assertEqual(nb["source"], "The Economic Times")
            if not nb["available"]:
                continue
            self.assertLessEqual(len(nb["latest"]), picker.NEWS_LATEST)
            self.assertEqual(nb["engine"], "lexicon")
            self.assertIn("Gemini not used", nb["note"])
            for row in nb["latest"]:
                self.assertTrue(row["url"].startswith("https://economictimes.indiatimes.com/"), row["url"])
                self.assertIn(row["label"], ("bullish", "bearish", "neutral"))
        self.assertTrue(any(p["news"]["available"] and p["news"]["count"] for p in picks_of(r)))
        self.assertTrue(any(n.startswith("News: Economic Times headlines") for n in r["data"]["notes"]))

    def test_bearish_news_warns(self):
        def all_bearish(items, reason, company=None):
            return {"engine": "lexicon", "reason": reason, "model": None, "calls": 0, "cached": False,
                    "items": [{"i": k + 1, "id": it.get("id"), "sentiment": -0.6, "label": "bearish",
                               "relevance": None, "reason": "lexicon: test", "engine": "lexicon"}
                              for k, it in enumerate(items)]}
        r, base = self._run(all_bearish)
        _same_numbers(self, base, r)
        hit = [p for p in picks_of(r) if p["news"]["available"] and p["news"].get("scored", 0) >= 2]
        self.assertTrue(hit)
        for p in hit:
            self.assertTrue(any(w.startswith("News check: ") and "never changes the odds" in w for w in p["warnings"]))
        self.assertEqual(r["news"]["bearish"], len(hit))


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "live network test (NSETRADER_LIVE=1)")
class LiveTest(SchemaMixin, unittest.TestCase):
    """Real Moneycontrol / NSE data, real clock: NIFTY 50 swing and an intraday pick (live or next session)."""

    def _live(self, **kw):
        with mock.patch.dict(os.environ, {}):
            for k in ("NSETRADER_FIXTURES", "NSETRADER_NOW", "NSETRADER_PROVIDERS"):
                os.environ.pop(k, None)
            return picker.pick(**kw)

    def test_live_swing_nifty50(self):
        r = self._live(capital=500000, target_pct=3, period="1w", risk_amount=30000, universe="nifty50")
        self.check_result(r)
        self.assertNotIn("fixture", r["data"]["providers_used"])
        self.assertGreaterEqual(r["scanned"]["with_data"], 45)

    def test_live_intraday(self):
        r = self._live(capital=200000, target_pct=1.5, period="intraday", risk_amount=5000, universe="nifty50")
        self.check_result(r)
        self.assertEqual(r["mode"], "intraday")


# ------------------------------------------------------------------ parsing

class ParseTest(unittest.TestCase):
    def test_period(self):
        self.assertEqual(picker.parse_period("intraday"), ("intraday", 1, "Intraday"))
        self.assertEqual(picker.parse_period("1w"), ("swing", 5, "1 week (5 sessions)"))
        self.assertEqual(picker.parse_period("2d")[1], 2)
        self.assertEqual(picker.parse_period("2w")[1], 10)
        self.assertEqual(picker.parse_period("1m")[1], 21)
        self.assertEqual(picker.parse_period("3m")[1], 63)
        self.assertEqual(picker.parse_period("7d"), ("swing", 7, "7 sessions"))
        self.assertEqual(picker.parse_period("126d")[1], 126)
        self.assertEqual(picker.parse_period("1d"), ("swing", 1, "1 session"))
        for bad in ("0d", "127d", "1y", "", "soon"):
            with self.assertRaises(picker.PickError):
                picker.parse_period(bad)

    def test_money_and_risk(self):
        for text, v in (("30000", 30000), ("30k", 30000), ("30K", 30000), ("Rs 30,000", 30000),
                        ("Rs. 30,000", 30000), ("₹30,000", 30000), ("INR 5,00,000", 500000), ("5L", 500000),
                        ("1.5 lakh", 150000), ("2cr", 2e7), (25000, 25000), ("₹ 1,23,456.70", 123456.7)):
            self.assertAlmostEqual(picker.parse_money(text), v, msg=text)
        self.assertEqual(picker.parse_risk("1%"), (None, 1.0))
        self.assertEqual(picker.parse_risk("2.5 %"), (None, 2.5))
        self.assertEqual(picker.parse_risk("₹30,000"), (30000.0, None))
        self.assertEqual(picker.parse_risk(None), (None, None))
        for bad in ("thirty", "30x", "Rs"):
            with self.assertRaises(picker.PickError):
                picker.parse_money(bad)


# ------------------------------------------------------------------ plan.json and the CLI

def _load_skill(name, script):
    path = os.path.join(ROOT, ".claude", "skills", name, script)
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("skill_" + name.replace("-", "_"), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EXIT_KEYS = ["created_by", "symbol", "side", "date", "setup", "entry", "entry_time", "entry_bar", "interval",
             "opening_range", "stop", "stop_rule", "stop_label", "target", "target_r", "target_label",
             "risk_per_share", "reward_risk", "flat_by", "stop_detail", "created_at", "note", "exchange",
             "currency", "product", "timezone", "tick_size", "target_detail", "disclaimer"]


class PlanJsonTest(unittest.TestCase):
    def test_swing_plan_shape(self):
        res = run_pick(SWING_NOW, capital=500000, target_pct=SWING_BEST_PCT, period=SWING_BEST_PERIOD,
                       risk_amount=30000, symbols=["INDIGO.NS", "BEL.NS", "TITAN.NS"])
        with mock.patch.dict(os.environ, _env(SWING_NOW)):
            plan = picker.plan_json(res)
        for k in EXIT_KEYS:
            self.assertIn(k, plan)
        b = res["best"]
        self.assertEqual(plan["symbol"], b["symbol"])
        self.assertEqual((plan["entry"], plan["stop"], plan["target"]),
                         (b["entry"]["price"], b["stop"]["price"], b["target"]["price"]))
        self.assertEqual(plan["date"], "2026-11-25")
        self.assertEqual(plan["side"], "buy")
        self.assertEqual(plan["product"], "CNC")
        self.assertEqual(plan["interval"], "1d")
        self.assertEqual(plan["flat_by"], "15:15")                # market.flat_by(8 Dec), the time-exit day
        self.assertEqual(plan["hold_until"], "2026-12-08")
        self.assertEqual(plan["qty"], b["position"]["qty"])
        self.assertEqual(plan["created_at"], "2026-11-24T10:00:00+05:30")
        self.assertAlmostEqual(plan["risk_per_share"], round(b["entry"]["price"] - b["stop"]["price"], 2))
        self.assertEqual(plan["exit_steps"], b["exit_plan"]["steps"])
        # the month's tick reference goes to trader-budget / trader-risk with the plan (DESIGN §4.2)
        self.assertEqual(plan["tick_ref_close"], b["plan_meta"]["tick_ref_close"])
        self.assertIsNotNone(plan["tick_ref_close"])
        self.assertEqual(plan["tick_size"], b["plan_meta"]["tick_size"])
        json.dumps(plan, allow_nan=False)

    def test_intraday_plan_feeds_the_time_machine(self):
        res = run_pick(LIVE_NOW, capital=200000, target_pct=0.8, period="intraday", risk_amount=5000,
                       symbols=M5_NAMES)
        with mock.patch.dict(os.environ, _env(LIVE_NOW)):
            plan = picker.plan_json(res)
        self.assertEqual(plan["date"], "2026-11-17")
        self.assertEqual(plan["product"], "MIS")
        self.assertEqual(plan["interval"], "5m")
        self.assertEqual(plan["flat_by"], "15:05")
        self.assertEqual(plan["entry_time"], "10:15")             # the signal bar's close
        self.assertEqual(plan["entry_bar"], 11)                   # the 10:10 bar (09:15 is bar 0)
        if res["best"]["setup"]["id"] == "orb_breakout":
            self.assertEqual(plan["setup"], "orb")
            self.assertEqual(plan["opening_range"]["minutes"], 15)
        tm = _load_skill("trader-timemachine", "timemachine.py")
        if tm is None or not hasattr(tm, "normalize_plan"):
            self.skipTest("trader-timemachine is not available")
        with mock.patch.dict(os.environ, _env(LIVE_NOW)):
            norm = tm.normalize_plan(plan, "trader/plan.json")
        self.assertEqual(norm["symbol"], plan["symbol"])
        self.assertEqual(norm["entry_bar"], 11)
        self.assertEqual(norm["entry_time"], "10:15")

    def test_no_pick_no_plan(self):
        res = run_pick(SWING_NOW, capital=500000, target_pct=3, period="1w", risk_amount=100, symbols=["TITAN.NS"])
        with self.assertRaises(picker.PickError):
            picker.plan_json(res)


class CliTest(unittest.TestCase):
    def run_cli(self, now, *args, cwd=None):
        env = dict(os.environ)
        env.pop("NSETRADER_PROVIDERS", None)
        env.update(_env(now))
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        args = list(args)
        if "--strategies" not in args:
            args += ["--strategies", "classic"]     # the classic swing setups (see run_pick)
        p = subprocess.run([sys.executable, "-m", "nsetrader", "pick"] + args, cwd=cwd or ROOT, env=env,
                           capture_output=True, text=True, timeout=300)
        return p.returncode, p.stdout, p.stderr

    def test_json_with_rupee_risk_forms(self):
        outs = []
        for risk in ("30000", "30k", "Rs 30,000", "₹30,000"):
            code, out, err = self.run_cli(SWING_NOW, "--capital", "500000", "--pct", "3", "--period", "1w",
                                          "--risk", risk, "--symbols", "INDIGO.NS,BEL.NS,TITAN.NS", "--json",
                                          "--quiet")
            self.assertEqual(code, 0, err)
            res = json.loads(out)
            self.assertEqual(res["inputs"]["risk_amount"], 30000, risk)
            self.assertEqual(res["inputs"]["risk_budget"], 30000)
            outs.append(_strip_volatile(res))
        for o in outs[1:]:
            self.assertEqual(json.dumps(o, sort_keys=True), json.dumps(outs[0], sort_keys=True))

    def test_percent_risk(self):
        code, out, err = self.run_cli(SWING_NOW, "--capital", "5L", "--pct", "3%", "--period", "1w", "--risk", "1%",
                                      "--symbols", "INDIGO.NS,BEL.NS", "--json", "--quiet")
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertEqual(res["inputs"]["capital"], 500000)
        self.assertIsNone(res["inputs"]["risk_amount"])
        self.assertEqual(res["inputs"]["risk_pct"], 1.0)
        self.assertEqual(res["inputs"]["risk_budget"], 5000)

    def test_human_plan_and_write_plan(self):
        tmp = tempfile.mkdtemp(prefix="nsetrader-pick-cli-")
        try:
            code, out, err = self.run_cli(SWING_NOW, "--capital", "500000", "--pct", "8", "--period", "2w",
                                          "--risk", "30000", "--universe", "nifty50", "--top", "3",
                                          "--write-plan", cwd=tmp)
            self.assertEqual(code, 0, err)
            for s in ("BEST PICK", "Exit plan", "Worst case", "Probability", "Duration", "ALTERNATIVES",
                      DISCLAIMER, "Wrote trader/plan.json"):
                self.assertIn(s, out)
            self.assertIn("Prices", err)                          # progress on stderr
            path = os.path.join(tmp, "trader", "plan.json")
            with open(path, encoding="utf-8") as fh:
                plan = json.load(fh)
            for k in EXIT_KEYS:
                self.assertIn(k, plan)
            self.assertEqual(plan["created_by"], "trader-pick")
            ex = os.path.join(ROOT, ".claude", "skills", "trader-exit", "exit.py")
            if os.path.exists(ex):
                env = dict(os.environ, **_env(SWING_NOW))
                p = subprocess.run([sys.executable, ex, "show", "--plan", path, "--json"], cwd=tmp, env=env,
                                   capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(json.loads(p.stdout)["symbol"], plan["symbol"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_intraday_next_session_cli(self):
        code, out, err = self.run_cli(NEXT_NOW, "--capital", "200000", "--pct", "1.5", "--period", "intraday",
                                      "--risk", "5000", "--universe", "nifty50", "--quiet")
        self.assertEqual(code, 0, err)
        self.assertIn("intraday plan for Mon 23 Nov 2026", out)
        self.assertIn("flat by 15:05 IST", out)

    def test_write_plan_of_a_next_session_plan_says_it_is_provisional(self):
        # trader-budget refuses and trader-risk blocks a provisional plan, so the CLI must not say "Next: sizes it"
        tmp = tempfile.mkdtemp(prefix="nsetrader-pick-cli-")
        try:
            code, out, err = self.run_cli(NEXT_NOW, "--capital", "200000", "--pct", "1.5", "--period", "intraday",
                                          "--risk", "5000", "--universe", "nifty50", "--quiet", "--write-plan",
                                          cwd=tmp)
            self.assertEqual(code, 0, err)
            self.assertIn("BEST PICK", out)
            self.assertIn("It is a provisional plan for 2026-11-23", out)
            self.assertIn("refuse it until you run this pick again after 09:30 IST that day", out)
            self.assertNotIn("Next: /trader-budget sizes it", out)
            with open(os.path.join(tmp, "trader", "plan.json"), encoding="utf-8") as fh:
                self.assertTrue(json.load(fh)["next_session_plan"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_min_rr_flag(self):
        code, out, err = self.run_cli(MINRR_NOW, "--capital", "500000", "--pct", "3", "--period", "1w", "--risk",
                                      "30000", "--universe", "nifty50", "--min-rr", "0.5", "--json", "--quiet")
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertEqual(res["inputs"]["min_rr"], 0.5)
        self.assertIsNotNone(res["best"])
        code, out, err = self.run_cli(MINRR_NOW, "--capital", "500000", "--pct", "3", "--period", "1w", "--risk",
                                      "30000", "--universe", "nifty50", "--quiet")
        self.assertEqual(code, 0, err)
        self.assertIn("NO PICK: No stock clears the bar", out)
        self.assertIn("min reward:risk 1.0", out)

    def test_bad_input_exit_code(self):
        code, out, err = self.run_cli(SWING_NOW, "--capital", "500000", "--pct", "3", "--period", "1w", "--risk",
                                      "lots")
        self.assertEqual(code, 1)
        self.assertIn("not an amount in rupees", err)
        code, out, err = self.run_cli(SWING_NOW, "--capital", "500000", "--pct", "3", "--period", "1y")
        self.assertEqual(code, 1)
        self.assertIn("period", err)


if __name__ == "__main__":
    unittest.main()
