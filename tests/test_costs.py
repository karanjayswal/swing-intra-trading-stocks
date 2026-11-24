"""nsetrader.costs: Indian charges (charges.json, Zerodha's formula) to the paisa, and risk-based
position sizing with the charges-inclusive budget (DESIGN.md §1, §4.8)."""

import json
import os
import shutil
import tempfile
import unittest

from nsetrader import DATA_DIR, costs, market

CHARGES_JSON = os.path.join(DATA_DIR, "charges.json")
KEYS = ("brokerage", "stt", "exchange", "sebi", "stamp", "gst", "dp", "total")


def loss_at_stop(qty, entry, stop, product):
    return qty * (entry - stop) + costs.charges(qty * entry, qty * stop, product)["total"]


class Charges(unittest.TestCase):
    def setUp(self):
        costs.reload_charges(CHARGES_JSON)

    def test_worked_examples_in_charges_json(self):
        if not os.path.exists(CHARGES_JSON):
            self.skipTest("charges.json not written yet")
        with open(CHARGES_JSON, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertGreaterEqual(len(doc["worked_examples"]), 5)
        for ex in doc["worked_examples"]:
            i = ex["inputs"]
            got = costs.charges(i["buy_value"], i["sell_value"], i["product"], i.get("broker"))
            for k, v in ex["expected"].items():
                self.assertEqual(round(got[k], 2), v, "%s: %s" % (ex["name"], k))

    def test_india_rules_examples_to_the_paisa(self):
        # docs/research/india-rules.md §1.4
        self.assertEqual(costs.charges(100000, 100000, "MIS"),
                         {"brokerage": 40.0, "stt": 25.0, "exchange": 6.14, "sebi": 0.2, "stamp": 3.0,
                          "gst": 8.34, "dp": 0.0, "total": 82.68})
        self.assertEqual(costs.charges(100000, 100000, "CNC"),
                         {"brokerage": 0.0, "stt": 200.0, "exchange": 6.14, "sebi": 0.2, "stamp": 15.0,
                          "gst": 3.48, "dp": 13.0, "total": 237.82})
        self.assertEqual(costs.charges(100000, 103000, "MIS")["total"], 83.79)
        self.assertEqual(costs.charges(100000, 103000, "CNC")["total"], 240.93)
        for b in ("upstox", "groww", "angelone"):
            self.assertEqual(costs.charges(100000, 100000, "MIS", b)["total"], 82.68, b)
            self.assertEqual(costs.charges(100000, 100000, "CNC", b)["total"], 293.28, b)
            self.assertEqual(costs.charges(10000, 10000, "MIS", b)["total"], 27.34, b)
        self.assertEqual(costs.charges(10000, 10000, "MIS")["total"], 10.82)
        self.assertEqual(costs.charges(10000, 10000, "CNC")["total"], 38.08)
        self.assertEqual(costs.charges(10000, 10000, "CNC", "groww")["total"], 69.94)
        self.assertEqual(costs.charges(10000, 10000, "CNC", "angelone")["total"], 69.94)
        self.assertEqual(costs.charges(10000, 10000, "CNC", "upstox")["total"], 93.54)

    def test_shape_and_legs(self):
        c = costs.charges(0, 0, "CNC")
        self.assertEqual(set(c), set(KEYS))
        self.assertEqual(c["total"], 0.0)
        buy = costs.charges(100000, 0, "CNC")
        self.assertEqual((buy["dp"], buy["total"]), (0.0, 118.74))       # DP only on a sell
        sell = costs.charges(0, 100000, "MIS")
        self.assertEqual(sell["stamp"], 0.0)                              # stamp on the buy only
        self.assertEqual(sell["brokerage"], 20.0)
        small = costs.charges(5000, 5000, "MIS")
        self.assertEqual(small["brokerage"], 3.0)                         # 0.03% below the Rs 20 cap
        for c in (buy, sell, small):
            parts = sum(c[k] for k in KEYS if k != "total")
            self.assertAlmostEqual(c["total"], parts, places=6)

    def test_float_noise_does_not_move_a_paisa(self):
        self.assertEqual(costs.charges(144 * 3459.95, 144 * 3380.05, "CNC"),
                         costs.charges(498232.80, 486727.20, "CNC"))

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            costs.charges(100, 100, "NRML")
        with self.assertRaises(ValueError):
            costs.charges(-1, 0, "MIS")
        with self.assertRaises(ValueError):
            costs.charges(100, 100, "MIS", broker="nobody")
        self.assertEqual(costs.charges(100000, 100000, "mis")["total"], 82.68)

    def test_file_overrides_defaults_key_by_key(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "costs_partial.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"gst_rate": 0.20, "products": {"MIS": {"stt": {"sell": 0.0005}}}}, fh)
            costs.reload_charges(p)
            c = costs.charges(100000, 100000, "MIS")
            self.assertEqual(c["stt"], 50.0)                   # overridden
            self.assertEqual(c["brokerage"], 40.0)             # default kept
            self.assertEqual(c["gst"], 9.27)                   # 20% of 46.34
            self.assertEqual(costs.charges(100000, 100000, "CNC")["stt"], 200.0)
            costs.reload_charges(os.path.join(tmp, "missing.json"))
            self.assertEqual(costs.charges(100000, 100000, "MIS")["total"], 82.68)   # built-in defaults
            self.assertIn("built-in defaults", costs.charges_info()["source"])
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            costs.reload_charges(p)
            self.assertEqual(costs.charges(100000, 100000, "CNC")["total"], 237.82)
            self.assertIsNotNone(costs.charges_info()["error"])
        finally:
            costs.reload_charges(CHARGES_JSON)
            shutil.rmtree(tmp, ignore_errors=True)


class Sizing(unittest.TestCase):
    def setUp(self):
        costs.reload_charges(CHARGES_JSON)

    def assertMaximal(self, p, capital, entry, stop, budget, product):
        q = p["qty"]

        def cash(n):
            return n * entry + costs.charges(n * entry, 0, product)["total"]
        self.assertLessEqual(cash(q), capital + 1e-9)                 # k2: shares + buy-side charges fit
        self.assertLessEqual(loss_at_stop(q, entry, stop, product), budget + 1e-9)
        nxt = q + 1
        self.assertTrue(cash(nxt) > capital or loss_at_stop(nxt, entry, stop, product) > budget,
                        "qty %d is not the largest" % q)

    def test_contract_keys(self):
        p = costs.size_position(500000, 3460, 3380, 3563.8, "CNC", risk_amount=30000)
        for k in ("qty", "value", "capital_used_pct", "limited_by", "risk_budget", "risk_budget_source",
                  "max_loss", "max_loss_net", "budget_used_pct", "profit_at_target", "profit_at_target_net",
                  "return_on_capital_pct", "charges", "product", "skip_reason"):
            self.assertIn(k, p)
        self.assertEqual(set(p["charges"]), {"at_target", "at_stop"})
        self.assertEqual(set(p["charges"]["at_stop"]), set(KEYS))
        json.dumps(p)

    def test_capital_is_the_limit(self):
        # Rs 30,000 risk on Rs 5,00,000: 144 shares of a Rs 3,460 stock use the capital first
        p = costs.size_position(500000, 3460, 3380, 3563.8, "CNC", risk_amount=30000)
        self.assertEqual((p["qty"], p["limited_by"], p["risk_budget_source"]), (144, "capital", "amount"))
        self.assertEqual(p["value"], 498240.0)
        self.assertEqual(p["capital_used_pct"], 99.6)
        self.assertEqual(p["max_loss"], 11520.0)
        at_stop = costs.charges(498240, 144 * 3380, "CNC")
        self.assertEqual(p["charges"]["at_stop"], at_stop)
        self.assertEqual(p["max_loss_net"], round(11520 + at_stop["total"], 2))
        self.assertEqual(p["budget_used_pct"], round(p["max_loss_net"] / 30000 * 100, 1))
        at_tgt = costs.charges(498240, 144 * 3563.8, "CNC")
        self.assertEqual(p["profit_at_target"], 14947.2)
        self.assertEqual(p["profit_at_target_net"], round(14947.2 - at_tgt["total"], 2))
        self.assertEqual(p["return_on_capital_pct"], round(p["profit_at_target_net"] / 500000 * 100, 2))
        self.assertIsNone(p["skip_reason"])
        self.assertGreater(p["qty_by_risk"], 144)
        self.assertIn("Capital decided the size", p["limit_note"])
        self.assertEqual(p["warnings"], [])
        self.assertMaximal(p, 500000, 3460, 3380, 30000, "CNC")

    def test_risk_is_the_limit_and_includes_both_legs_charges(self):
        p = costs.size_position(500000, 500, 400, 515, "CNC", risk_amount=30000)
        self.assertEqual(p["limited_by"], "risk")
        self.assertLess(p["qty"], 300)                      # 300 x Rs 100 = Rs 30,000 before charges
        self.assertLessEqual(p["max_loss_net"], 30000)
        self.assertMaximal(p, 500000, 500, 400, 30000, "CNC")
        # 296 shares: Rs 29,600 + charges(1,48,000 buy, 1,18,400 sell) Rs 313.31 = Rs 29,913.31;
        # 297 shares: Rs 29,700 + Rs 314.35 = Rs 30,014.35, over the budget
        self.assertEqual(p["qty"], 296)
        self.assertEqual(p["max_loss_net"], 29913.31)
        self.assertEqual(round(loss_at_stop(297, 500, 400, "CNC"), 2), 30014.35)
        self.assertIn("risk budget decided the size", p["limit_note"])
        self.assertEqual(p["risk_per_share"], 100.0)        # the stop was not moved

    def test_one_share_exceeds_the_budget(self):
        p = costs.size_position(500000, 25000, 22000, 26000, "CNC", risk_amount=2000)
        self.assertEqual(p["qty"], 0)
        one = loss_at_stop(1, 25000, 22000, "CNC")
        self.assertEqual(p["skip_reason"], "one share risks ₹%s, more than your ₹2,000 budget"
                         % "{:,.2f}".format(one))
        self.assertEqual(p["value"], 0.0)
        self.assertEqual(p["max_loss_net"], 0.0)
        # charges alone can tip one share over: Rs 2,000 of price risk, plus charges
        p = costs.size_position(500000, 25000, 23000, 26000, "CNC", risk_amount=2000)
        self.assertEqual(p["qty"], 0)
        self.assertIn("one share risks", p["skip_reason"])

    def test_one_share_costs_more_than_capital(self):
        p = costs.size_position(20000, 25000, 24900, 25500, "MIS", risk_amount=5000)
        self.assertEqual((p["qty"], p["limited_by"]), (0, "capital"))
        self.assertIn("one share costs ₹25,000.00", p["skip_reason"])

    def test_mis_vs_cnc(self):
        mis = costs.size_position(500000, 500, 495, 510, "MIS", risk_amount=5000)
        cnc = costs.size_position(500000, 500, 495, 510, "CNC", risk_amount=5000)
        self.assertEqual((mis["product"], cnc["product"]), ("MIS", "CNC"))
        self.assertEqual((mis["limited_by"], cnc["limited_by"]), ("risk", "risk"))
        self.assertGreater(mis["qty"], cnc["qty"])          # delivery STT both sides eats the budget
        self.assertEqual(mis["charges"]["at_stop"], costs.charges(mis["qty"] * 500, mis["qty"] * 495, "MIS"))
        self.assertEqual(cnc["charges"]["at_stop"], costs.charges(cnc["qty"] * 500, cnc["qty"] * 495, "CNC"))
        self.assertGreater(cnc["charges"]["at_stop"]["stt"], mis["charges"]["at_stop"]["stt"])
        self.assertEqual(cnc["charges"]["at_stop"]["dp"], 13.0)
        self.assertEqual(mis["charges"]["at_stop"]["dp"], 0.0)
        self.assertMaximal(mis, 500000, 500, 495, 5000, "MIS")
        self.assertMaximal(cnc, 500000, 500, 495, 5000, "CNC")

    def test_risk_pct_and_defaults(self):
        p = costs.size_position(500000, 500, 490, 515, "CNC", risk_pct=2)
        self.assertEqual((p["risk_budget"], p["risk_budget_source"]), (10000.0, "pct"))
        p = costs.size_position(500000, 500, 490, 515, "CNC")
        self.assertEqual((p["risk_budget"], p["risk_budget_source"]), (5000.0, "pct"))      # 1% default
        p = costs.size_position(500000, 500, 490, 515, "CNC", risk_amount=7000, risk_pct=2)
        self.assertEqual((p["risk_budget"], p["risk_budget_source"]), (7000.0, "amount"))  # rupees win

    def test_budget_above_ten_percent_warns(self):
        p = costs.size_position(500000, 500, 400, 515, "CNC", risk_amount=60000)
        self.assertTrue(any("12% of your ₹5,00,000 capital" in w for w in p["warnings"]), p["warnings"])
        p = costs.size_position(500000, 500, 400, 515, "CNC", risk_amount=50000)
        self.assertEqual(p["warnings"], [])

    def test_buy_charges_fit_the_capital(self):
        # k2: 500 shares x Rs 1,000 = the whole capital, but the buy-side charges would take it over: 499
        p = costs.size_position(500000, 1000, 990, 1030, "MIS", risk_amount=30000)
        self.assertEqual((p["qty"], p["limited_by"]), (499, "capital"))
        self.assertLessEqual(p["cash_needed"], 500000)
        self.assertEqual(p["qty_by_capital"], 499)
        self.assertFalse(any("buy-side charges" in w for w in p["warnings"]))
        self.assertIn("Capital decided the size", p["limit_note"])
        p = costs.size_position(1000, 1000, 990, 1030, "CNC", risk_amount=500)
        self.assertEqual(p["qty"], 0)
        self.assertEqual(p["skip_reason"], "one share costs ₹1,000.00 plus ₹1.04 of charges, more than your ₹1,000 "
                                           "capital")

    def test_order_prices_match_trader_budget(self):
        # buy LIMIT = tick_up(entry x 1.001), stop limit = tick_down(stop x 0.9975) (DESIGN §8 defaults)
        o = costs.order_prices(2155.0, 1993.6, "market")
        self.assertEqual((o["buy_limit"], o["stop_limit"]), (2157.2, 1988.6))
        o = costs.order_prices(977.1, 957.57, "stop")
        self.assertEqual((o["entry"], o["buy_limit"], o["stop"], o["stop_limit"]), (977.1, 978.1, 957.55, 955.15))
        o = costs.order_prices(100.0, 99.0, "limit")
        self.assertEqual((o["buy_limit"], o["stop_limit"]), (100.0, 98.75))
        o = costs.order_prices(10.0, 9.99, "stop", entry_buffer_pct=0.0, stop_limit_gap_pct=0.0)
        self.assertEqual((o["buy_limit"], o["stop_limit"]), (10.01, 9.98))          # at least one tick each way
        with market.tick_reference(1030.3):                                          # the month's tick
            o = costs.order_prices(977.1, 957.57, "stop")
        self.assertEqual((o["entry"], o["buy_limit"], o["stop"], o["stop_limit"]), (977.1, 978.1, 957.5, 955.1))

    def test_breakeven_pct(self):
        be = costs.breakeven_pct(500000, "CNC")
        self.assertEqual(be, 0.23)
        v = 500000.0
        for pct, sign in ((be, 1), (be - 0.01, -1)):
            net = v * pct / 100 - costs.charges(v, v * (1 + pct / 100), "CNC")["total"]
            self.assertEqual(net > 0, sign > 0, pct)
        self.assertLess(costs.breakeven_pct(500000, "MIS"), be)
        self.assertGreater(costs.breakeven_pct(20000, "CNC"), be)               # the Rs 13 DP charge weighs more

    def test_many_cases_are_maximal(self):
        cases = [(100000, 1234.5, 1200.1, "MIS", 1000), (100000, 87.65, 85.0, "MIS", 1000),
                 (250000, 2999.9, 2850.0, "CNC", 2500), (1000000, 145.3, 140.25, "CNC", 30000),
                 (75000, 410.0, 409.5, "MIS", 750), (5000000, 18500.0, 18000.0, "CNC", 50000)]
        for cap, e, s, prod, b in cases:
            p = costs.size_position(cap, e, s, e * 1.03, prod, risk_amount=b)
            self.assertMaximal(p, cap, e, s, b, prod)

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            costs.size_position(100000, 100, 100, 110, "MIS")
        with self.assertRaises(ValueError):
            costs.size_position(100000, 100, 95, 99, "MIS")
        with self.assertRaises(ValueError):
            costs.size_position(0, 100, 95, 110, "MIS")
        with self.assertRaises(ValueError):
            costs.size_position(100000, 100, 95, 110, "MIS", risk_amount=0)
        with self.assertRaises(ValueError):
            costs.size_position(100000, 100, 95, 110, "MIS", risk_pct=150)
        with self.assertRaises(ValueError):
            costs.size_position(100000, 100, 95, 110, "BO")


if __name__ == "__main__":
    unittest.main()
