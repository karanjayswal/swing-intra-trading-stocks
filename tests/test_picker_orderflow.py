"""Find a trade's order-flow ideas (picker "order_flow_ideas", docs/design/orderflow.md §5): the time-frame window,
the candidate rule, the takes, and the guarantee that the ideas never change the main result. Offline: the market
fixtures, a stand-in order-flow snapshot, no Gemini."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from nsetrader import orderflow, picker, symbols

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "market")
SWING_NOW = "2026-11-24 10:00"


def fake_snapshot(syms):
    """Every stock 'bought' over every window except the first five; sectors ranked by name."""
    stocks, secs = {}, {}
    for k, sym in enumerate(syms):
        info = symbols.info(sym) or {}
        sec = info.get("industry") or "Other"
        bought = k >= 5
        w = {"dnet_pct": 0.2 if bought else -0.1, "rel_dnet": 0.05 + k / 1000 if bought else -0.05, "net_pct": 0.1,
             "ret": 0.02 if bought else -0.02, "rank_pct": 50.0}
        stocks[sym] = {"symbol": sym, "name": info.get("name"), "sector": sec, "fo": True, "oi_last": "long_buildup",
                       "oi_counts": {}, "deliv_pct_3m": 50.0, "deliv_pct_10d": 50.0, "sd": 0.015,
                       "windows": {"today": dict(w), "3d": dict(w), "3m": dict(w)}}
        secs[sec] = secs.get(sec, 0) + 1
    rows = [{"sector": s, "n": n, "rel_dnet": 0.02, "dnet_pct": 0.1, "breadth": 0.6, "rank": i + 1}
            for i, (s, n) in enumerate(sorted(secs.items()))]
    return {"session": "2026-11-23", "stocks": stocks, "sectors": {"today": rows, "3d": rows, "3m": rows}}


class RulesTest(unittest.TestCase):
    def test_flow_horizon(self):
        self.assertEqual(picker.flow_horizon("intraday", 1), "today")
        self.assertEqual(picker.flow_horizon("swing", 2), "today")
        self.assertEqual(picker.flow_horizon("swing", 5), "3d")
        self.assertEqual(picker.flow_horizon("swing", 10), "3d")
        self.assertEqual(picker.flow_horizon("swing", 21), "3m")
        self.assertEqual(picker.flow_horizon("swing", 63), "3m")

    def test_candidates_are_bought_with_the_price_up(self):
        syms = ["A%d.NS" % k for k in range(10)]
        snap = fake_snapshot(syms)
        out = picker.flow_candidates(snap, "3m", syms, exclude={"A9.NS"})
        self.assertNotIn("A9.NS", out)                          # already a main pick
        for sym in out:
            w = snap["stocks"][sym]["windows"]["3m"]
            self.assertGreater(w["rel_dnet"], 0)
            self.assertGreaterEqual(w["ret"], 0)
        self.assertEqual(len(out), 4)                            # A5..A8
        self.assertEqual(out, sorted(out, key=lambda s: -snap["stocks"][s]["windows"]["3m"]["rel_dnet"]))

    def test_takes_without_and_with_gemini(self):
        from nsetrader import gemini
        p = {"symbol": "X.NS", "setup": {"label": "Bull flag"}, "entry": {"price": 100}, "stop": {"price": 95},
             "target": {"price": 106, "pct": 6.0}, "reward_risk": 1.2,
             "probability": {"target_first": 0.55, "conditional_on_fill": False},
             "order_flow": {"label": "3 months", "delivery_net": 0.09, "vs_market": 0.025, "oi_last": "long build-up",
                            "reading": {"text": "Leans positive (weak)"}}}
        with mock.patch.object(gemini, "available", lambda: False):
            takes, engine, why = picker._takes([p], "3m")
        self.assertEqual(engine, "rules")
        self.assertIn("55%", takes["X.NS"][0])
        ans = {"items": [{"symbol": "X", "take": 'It will rise: delivery "+9.0%" and a "55%" chance.'}]}
        with mock.patch.object(gemini, "available", lambda: True), \
                mock.patch.object(gemini, "generate_json", lambda *a, **k: ans):
            takes, engine, why = picker._takes([p], "3m")
        self.assertEqual((engine, takes["X.NS"][1]), ("gemini", "gemini"))
        self.assertNotIn("will", takes["X.NS"][0].split())
        self.assertNotIn('"', takes["X.NS"][0])


class AssemblyTest(unittest.TestCase):
    """_order_flow_ideas keeps eligible plans only, numbers them and adds the flow and the take."""

    def plan(self, sym, eligible):
        return {"symbol": sym, "eligible": eligible, "setup": {"label": "Bull flag"}, "entry": {"price": 100.0, "type": "stop"},
                "stop": {"price": 95.0, "pct": -5.0}, "target": {"price": 106.0, "pct": 6.0}, "reward_risk": 1.2,
                "probability": {"target_first": 0.5, "conditional_on_fill": True}, "position": {"qty": 10, "max_loss_net": 60}}

    def test_assembly(self):
        syms = ["A%d.NS" % k for k in range(10)]
        snap = fake_snapshot(syms)
        sub = {"best": self.plan("A8.NS", True), "alternatives": [self.plan("A7.NS", False), self.plan("A6.NS", True),
                                                                   self.plan("A5.NS", True), self.plan("A9.NS", True)],
               "scanned": {"with_setup": 5}}
        args = dict(capital=500000, target_pct=6, period="1m", risk_amount=10000, risk_pct=None, events=False,
                    workers=2, min_rr=1.0, live_check=False, side="long")
        with mock.patch.object(orderflow, "snapshot", lambda now=None: snap), \
                mock.patch.object(orderflow, "_readings", lambda rows, **k: ({}, "rules", None)), \
                mock.patch.object(picker, "_pick", lambda *a, **k: sub), \
                mock.patch.dict(os.environ, {"NSETRADER_GEMINI": "0"}):
            fi = picker._order_flow_ideas(args, "swing", 21, "1 month", syms, set(), 0.0 + __import__("time").time())
        self.assertTrue(fi["enabled"])
        self.assertEqual([p["symbol"] for p in fi["picks"]], ["A8.NS", "A6.NS", "A5.NS"])   # eligible, at most 3
        self.assertEqual([p["rank"] for p in fi["picks"]], [1, 2, 3])
        for p in fi["picks"]:
            self.assertEqual(p["order_flow"]["label"], "3 months")
            self.assertGreater(p["order_flow"]["vs_market"], 0)
            self.assertEqual(p["take"]["engine"], "rules")
            self.assertIn("50%", p["take"]["text"])
        self.assertEqual(fi["scanned"]["eligible"], 4)

    def test_short_side_has_no_ideas(self):
        fi = picker._order_flow_ideas({"side": "short"}, "intraday", 1, "Intraday", [], set(), __import__("time").time())
        self.assertFalse(fi["enabled"])


class PickTest(unittest.TestCase):
    """With the ideas on, the best pick, the alternatives and every probability stay exactly the same."""

    @classmethod
    def setUpClass(cls):
        cls.cache = tempfile.mkdtemp(prefix="nsetrader-flow-ideas-")
        syms = [r["symbol"] for r in symbols.universe("nifty50")]
        env = {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": SWING_NOW, "NSETRADER_CACHE": cls.cache, "NSETRADER_GEMINI": "0"}
        kw = dict(capital=500000, target_pct=3, period="1m", risk_amount=30000, universe="nifty50",
                  strategy_set="classic", events=False, live_check=False, news=False)
        with mock.patch.dict(os.environ, env):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            with mock.patch.object(orderflow, "snapshot", lambda now=None: fake_snapshot(syms)), \
                    mock.patch.object(orderflow, "_readings", lambda rows, **k: ({}, "rules", None)):
                cls.on = picker.pick(order_flow=True, **kw)
            cls.off = picker.pick(order_flow=False, **kw)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.cache, ignore_errors=True)

    @staticmethod
    def main(r):
        keep = {k: r[k] for k in ("best", "alternatives", "no_pick_reason")}
        return json.dumps(keep, sort_keys=True, default=str)

    def test_main_result_unchanged(self):
        self.assertEqual(self.main(self.on), self.main(self.off))
        self.assertFalse(self.off["order_flow_ideas"]["enabled"])

    def test_ideas_block(self):
        fi = self.on["order_flow_ideas"]
        self.assertTrue(fi["enabled"], fi)
        self.assertEqual(fi["horizon"], "3m")
        main = {p["symbol"] for p in ([self.on["best"]] if self.on["best"] else []) + self.on["alternatives"]}
        self.assertTrue(set(fi["candidates"]).isdisjoint(main))
        self.assertLessEqual(len(fi["picks"]), picker.ORDER_FLOW_IDEAS_N)
        for k, p in enumerate(fi["picks"]):
            self.assertEqual(p["rank"], k + 1)
            self.assertTrue(p["eligible"])
            self.assertIn(p["symbol"], fi["candidates"])
            self.assertEqual(p["order_flow"]["horizon"], "3m")
            self.assertEqual(p["take"]["engine"], "rules")
            self.assertIn("not advice", p["take"]["note"])
        if not fi["picks"]:
            self.assertTrue(fi.get("reason"))
        txt = picker.format_text(self.on)
        self.assertIn("ORDER-FLOW IDEAS", txt)

    def test_off_under_fixtures_by_default(self):
        with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": FIX}):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            self.assertFalse(picker._switch(None, "NSETRADER_PICK_ORDERFLOW"))

    def test_ui_renders_the_card(self):
        with open(os.path.join(ROOT, "app", "static", "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("function ideasCard(r)", js)
        self.assertEqual(js.count("blocks.push(ideasCard(r));"), 2)


if __name__ == "__main__":
    unittest.main()
