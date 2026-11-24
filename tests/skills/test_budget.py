"""trader-budget (NSE) tests. Offline, clock pinned with --now / $NSETRADER_NOW.

Fixtures (tests/fixtures/skills/, README.md there has the capture commands):
  trader-budget/plan-mm.json          trader-exit's plan for M&M.NS on Thu 2026-11-19 (entry 3,405.00 at 09:35,
                                      stop 3,378.10 = the 09:15-09:30 range midpoint, target 3,458.80 = 2R, flat by 15:05)
  trader-budget/plan-bajaj-auto.json  BAJAJ-AUTO.NS the same day (the Rs 1 tick): entry 10,545, stop 10,486, target 10,663
  trader-budget/plan-tcs-swing.json   a TCS.NS CNC swing plan (buy above the 23-Nov high), trader-pick's keys
  trader-risk/orders-*.json           what size.py writes from those plans (the hand-off to trader-risk)
  trader-risk/prices-mm-0956.json     trader-alerts' prices.json with the 09:55 M&M.NS price (3,452.00)
  trader-broker/*.json.gz             real 5-minute and daily bars for --quote through nsetrader.data
  tick_sizes_nse.json, charges_zerodha.json: pinned NSE tick table and Zerodha/NSE charges.
"""

import copy
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILLS = os.path.join(ROOT, ".claude", "skills")
FIX = os.path.join(ROOT, "tests", "fixtures", "skills")
CFG = os.path.join(SKILLS, "trader-budget", "config.example.json")
TARGETS = os.path.join(SKILLS, "trader-budget", "targets.example.json")
PLAN = os.path.join(FIX, "trader-budget", "plan-mm.json")
PLAN_BJ = os.path.join(FIX, "trader-budget", "plan-bajaj-auto.json")
PLAN_TCS = os.path.join(FIX, "trader-budget", "plan-tcs-swing.json")
ORDERS_MM = os.path.join(FIX, "trader-risk", "orders-mm.json")
ORDERS_BJ = os.path.join(FIX, "trader-risk", "orders-bajaj-auto.json")
ORDERS_TCS = os.path.join(FIX, "trader-risk", "orders-tcs-amo.json")
PRICES = os.path.join(FIX, "trader-risk", "prices-mm-0956.json")
BARS = os.path.join(FIX, "trader-broker")
TICKS = os.path.join(FIX, "trader-budget", "tick_sizes_nse.json")
CHARGES = os.path.join(FIX, "trader-budget", "charges_zerodha.json")


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("nse_skill_%s_%s" % (folder.replace("-", "_"), name),
                                                  os.path.join(SKILLS, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


size = _load("trader-budget", "size")
check = _load("trader-risk", "check")
market, costs = size.market, size.costs

NOW = "2026-11-19 09:36"
TODAY = "2026-11-19"
# the India config, key for key (DESIGN.md §8 defaults + the rupee limits)
CONTRACT_CFG = {
    "currency": "INR", "budget": 100000, "cash_buffer_pct": 10, "max_position_pct": 90, "max_order": 90000,
    "min_order": 500, "max_loss_per_trade": 1000, "max_daily_loss": 3000, "max_trades_per_day": 3,
    "max_orders_per_day": 20, "min_reward_risk": 1.0, "require_stop": True,
    "no_entries_before": "09:30", "no_entries_after": "14:30", "flat_by": "15:15", "product": "MIS",
    "entry_buffer_pct": 0.1, "stop_limit_gap_pct": 0.25, "stop_order_type": "SL", "fractional": False,
    "broker": "paper", "paper": True, "blocked": [], "allow_options": False, "allow_margin": False,
    "allow_short": False,
}
ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved = {}
_cache = None


def setUpModule():
    global _cache
    for k in ENV_KEYS:
        _saved[k] = os.environ.pop(k, None)
    _cache = tempfile.mkdtemp(prefix="nse-budget-cache-")
    os.environ["NSETRADER_CACHE"] = _cache
    market.reload_tick_sizes(TICKS)
    costs.reload_charges(CHARGES)


def tearDownModule():
    market.reload_tick_sizes(market.TICK_FILE)
    costs.reload_charges(costs.CHARGES_FILE)
    for k in ENV_KEYS:
        os.environ.pop(k, None)
        if _saved.get(k) is not None:
            os.environ[k] = _saved[k]
    shutil.rmtree(_cache, ignore_errors=True)


def cfg(**over):
    with open(CFG) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def plan(path=PLAN, **over):
    with open(path, encoding="utf-8") as fh:
        p = json.load(fh)
    p.update(over)
    return p


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(argv)
    return code, out.getvalue(), err.getvalue()


def at(text):
    return size.parse_now(text)


def first_order(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["orders"][0]


class TheExample(unittest.TestCase):
    """₹1,00,000, 10% buffer, ₹1,000 max loss; M&M.NS worst-case risk ₹38.90 -> 23 shares, ₹968.74 with charges."""

    def test_config_example_is_the_india_contract(self):
        with open(CFG) as fh:
            self.assertEqual(json.load(fh), CONTRACT_CFG)
        self.assertEqual(size.DEFAULTS["flat_by"], "15:15")
        self.assertEqual((size.DEFAULTS["no_entries_before"], size.DEFAULTS["no_entries_after"]), ("09:30", "14:30"))
        self.assertEqual((size.DEFAULTS["broker"], size.DEFAULTS["paper"], size.DEFAULTS["currency"]),
                         ("paper", True, "INR"))

    def test_mm_is_23_shares_bound_by_the_max_loss(self):
        s = size.size_trade(plan(), cfg(), today=TODAY)
        self.assertEqual(s["qty"], 23)
        self.assertEqual(s["bound_by"], "max loss")
        self.assertEqual((s["entry"], s["entry_expected"], s["entry_from"], s["entry_kind"]),
                         (3408.5, 3405.0, "plan", "marketable"))
        self.assertEqual((s["stop"], s["stop_limit"], s["target"]), (3378.1, 3369.6, 3458.8))
        self.assertEqual((s["risk_per_share"], s["risk_per_share_plan"], s["reward_risk"]), (38.9, 26.9, 2.0))
        self.assertEqual((s["cost"], s["max_loss"], s["charges_at_stop"], s["max_loss_net"]),
                         (78395.5, 894.7, 74.04, 968.74))
        self.assertEqual(s["profit_at_target_net"], 1081.79)
        self.assertEqual(s["cash_buffer"], 10000)
        self.assertEqual([(l["name"], l["shares"]) for l in s["limits"]],
                         [("max loss", 23), ("position cap", 26), ("max order", 26), ("cash", 26)])
        self.assertEqual([l["name"] for l in s["limits"] if l["binds"]], ["max loss"])
        self.assertEqual((s["flat_by"], s["product"], s["currency"], s["exchange"]), ("15:05", "MIS", "INR", "NSE"))
        self.assertIsNone(s["refusal"])
        self.assertIn("Your risk budget decided the size: 23 shares lose about ₹969", s["limit_note"])

    def test_it_is_nsetrader_costs_size_position(self):
        p = costs.size_position(90000, 3408.5, 3369.6, 3458.8, "MIS", risk_amount=1000)
        s = size.size_trade(plan(), cfg(), today=TODAY)
        self.assertEqual((p["qty"], p["max_loss"], p["max_loss_net"]), (s["qty"], s["max_loss"], s["max_loss_net"]))

    def test_the_kite_order(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(), today=TODAY), 1, TODAY)
        why, pl, legs = o.pop("why"), o.pop("plan"), o.pop("legs")
        self.assertEqual(o, {
            "symbol": "M&M.NS", "side": "buy", "qty": "23", "type": "limit", "time_in_force": "day",
            "limit_price": "3408.50", "order_class": "bracket", "take_profit_limit_price": "3458.80",
            "stop_loss_stop_price": "3378.10", "stop_loss_limit_price": "3369.60",
            "variety": "regular", "exchange": "NSE", "tradingsymbol": "M&M", "transaction_type": "BUY",
            "quantity": 23, "product": "MIS", "order_type": "LIMIT", "price": 3408.5, "validity": "DAY",
            "tag": "tr26111901e", "mode": "place", "tool": "orders", "legacy_tool": "place_order",
            "broker": "kite", "currency": "INR", "style": "intraday", "flat_by": "15:05"})
        self.assertIn("bound by your ₹1,000 max loss per trade", why)
        self.assertIn("₹968.74", why)
        self.assertEqual([l["role"] for l in legs], ["entry", "stop", "target", "flatten"])
        self.assertEqual(legs[0]["args"], {"mode": "place", "variety": "regular", "exchange": "NSE",
                                           "tradingsymbol": "M&M", "transaction_type": "BUY", "quantity": 23,
                                           "product": "MIS", "order_type": "LIMIT", "price": 3408.5,
                                           "validity": "DAY", "tag": "tr26111901e"})
        self.assertEqual((legs[1]["when"], legs[1]["args"]), ("after_entry_fill", {
            "mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "M&M",
            "transaction_type": "SELL", "quantity": 23, "product": "MIS", "order_type": "SL",
            "trigger_price": 3378.1, "price": 3369.6, "validity": "DAY", "tag": "tr26111901s"}))
        self.assertEqual(legs[2]["args"], {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}",
                                           "order_type": "LIMIT", "price": 3458.8})
        self.assertEqual(legs[2]["when"], "ltp >= 3458.80")
        self.assertEqual(legs[3]["when"], "at 14:55 IST (flat by 15:05 IST)")
        self.assertEqual(legs[3]["args"]["price"], "{ltp_x_0.995_rounded_down}")
        self.assertIsInstance(legs[0]["args"]["quantity"], int)
        self.assertEqual((pl["entry"], pl["entry_limit"], pl["stop"], pl["stop_limit"], pl["target"], pl["max_loss"],
                          pl["max_loss_net"], pl["setup"], pl["entry_time"], pl["flat_by"], pl["product"]),
                         (3405.0, 3408.5, 3378.1, 3369.6, 3458.8, 894.7, 968.74, "orb", "09:35", "15:05", "MIS"))

    def test_the_fixture_orders_file_is_what_it_writes_and_trader_risk_passes_it(self):
        o = size.bracket_order(size.size_trade(plan(), cfg(), today=TODAY), 1, TODAY)
        self.assertEqual(o, first_order(ORDERS_MM))
        res = check.check([o], cfg(), now=check.parse_now(NOW))
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])
        self.assertEqual(res["results"][0]["max_loss_net"], 968.74)

    def test_bajaj_auto_on_the_rupee_tick(self):
        s = size.size_trade(plan(PLAN_BJ), cfg(), today=TODAY)
        self.assertEqual((s["symbol"], s["entry"], s["stop_limit"], s["risk_per_share"], s["qty"], s["bound_by"]),
                         ("BAJAJ-AUTO.NS", 10556.0, 10459.0, 97.0, 8, "position cap"))
        o = size.bracket_order(s, 1, TODAY)
        self.assertEqual((o["symbol"], o["tradingsymbol"], o["legs"][1]["args"]["tradingsymbol"]),
                         ("BAJAJ-AUTO.NS", "BAJAJ-AUTO", "BAJAJ-AUTO"))
        self.assertEqual(o, first_order(ORDERS_BJ))

    def test_a_limit_order(self):
        s = size.size_trade(plan(), cfg(), limit=3405.0, today=TODAY)
        self.assertEqual((s["entry"], s["entry_kind"], s["risk_per_share"], s["qty"]), (3405.0, "limit", 35.4, 26))
        o = size.bracket_order(s, 1, TODAY)
        self.assertEqual((o["type"], o["limit_price"], o["order_type"], o["price"]), ("limit", "3405.00", "LIMIT", 3405.0))

    def test_cli_writes_one_order(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "trader", "orders.json")
            none = os.path.join(d, "none")
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", none, "--state", none,
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("Size: 23 shares of M&M.NS = ₹78,395.50 at ₹3,408.50", text)
            self.assertIn("23 x ₹38.90 = ₹894.70 + ₹74.04 charges = ₹968.74", text)
            self.assertIn("<- binds", text)
            self.assertIn("moves up to 15:05 IST", text)
            self.assertIn("not investment advice", text)
            self.assertIn("Wrote 1 proposed order (entry + 3 protective legs)", text)
            with open(out, encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertEqual((doc["status"], doc["paper"], doc["broker"], doc["currency"], doc["exchange"]),
                             ("proposed", True, "paper", "INR", "NSE"))
            self.assertEqual(doc["created_at"], "2026-11-19T09:36:00+05:30")
            self.assertEqual(len(doc["orders"]), 1)
            self.assertEqual(doc["orders"][0]["plan"]["max_loss_net"], 968.74)

    def test_cli_json_and_the_tag_number(self):
        with tempfile.TemporaryDirectory() as d:
            st = os.path.join(d, "broker.json")
            with open(st, "w") as fh:
                json.dump({"orders": [{"status": "placed", "tag": "tr26111901e", "date": TODAY},
                                      {"status": "placed", "tag": "tr26111902e", "date": TODAY}]}, fh)
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state", st,
                                 "--now", NOW, "--json"])
            self.assertEqual(code, 0)
            out = json.loads(text)
            self.assertEqual(out["sizing"]["qty"], 23)
            self.assertEqual(out["orders"][0]["tag"], "tr26111903e")
            self.assertEqual(out["orders"][0]["legs"][1]["args"]["tag"], "tr26111903s")


class MonthlyTick(unittest.TestCase):
    """NSE fixes a stock's tick for the month from the previous month-end close (DESIGN.md §3, §4.2): a stock
    at ₹990 after a ₹1,030.30 month-end close ticks at ₹0.10, not ₹0.05. trader-pick's plan carries that close
    as "tick_ref_close"; trader-budget rounds inside it and trader-risk checks against it."""

    def mk(self, **over):
        return plan(symbol="CARBORUNIV.NS", entry=989.9, stop=970.0, target=1019.5, **over)

    def test_order_prices_use_the_months_tick_and_trader_risk_checks_them(self):
        s = size.size_trade(self.mk(tick_ref_close=1030.3), cfg(), today=TODAY)
        self.assertEqual((s["entry"], s["stop_limit"], s["tick_ref_close"]), (990.9, 967.5, 1030.3))
        o = size.bracket_order(s, 1, TODAY)
        self.assertEqual(o["plan"]["tick_ref_close"], 1030.3)
        stop_leg = [leg for leg in o["legs"] if leg["role"] == "stop"][0]
        self.assertEqual(stop_leg["args"]["price"], 967.5)
        res = check.check([o], CONTRACT_CFG, now=check.parse_now(NOW))
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])

    def test_without_the_reference_the_price_alone_sets_the_tick(self):
        s = size.size_trade(self.mk(), cfg(), today=TODAY)
        self.assertEqual(s["stop_limit"], 967.55)                 # on the ₹0.05 grid of a ₹967 price
        o = size.bracket_order(s, 1, TODAY)
        self.assertNotIn("tick_ref_close", o["plan"])
        o["plan"]["tick_ref_close"] = 1030.3                     # the month's tick is ₹0.10: trader-risk blocks it
        res = check.check([o], CONTRACT_CFG, now=check.parse_now(NOW))
        r = res["results"][0]
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("stop_loss_limit_price 967.55 is not on the NSE tick", " ".join(r["reasons"]))
        # and the reference never leaks to the next order or call
        self.assertEqual(market.round_to_tick(967.57, "down"), 967.55)


class Risk(unittest.TestCase):
    """The risk is a main input, in rupees by default ("I can risk ₹30,000") or a % of the budget."""

    def test_parse_risk(self):
        for text in ("30000", "30,000", "₹30,000", "Rs 30,000", "Rs. 30000", "rs30000", "30k", "30 K", "0.3L",
                     "0.3 lakh", "₹30,000.00"):
            self.assertEqual(size.parse_risk(text), (30000.0, None), text)
        self.assertEqual(size.parse_risk("1%"), (None, 1.0))
        self.assertEqual(size.parse_risk("1.5 %"), (None, 1.5))
        self.assertEqual(size.parse_inr("1L"), 100000.0)
        self.assertEqual(size.parse_inr("₹1,00,000"), 100000.0)
        self.assertEqual(size.parse_inr("2 crore"), 20000000.0)
        for bad in ("lots", "-5", "0", "150%", "30 bucks"):
            with self.assertRaises(size.SizeError):
                size.parse_risk(bad)

    def test_i_can_risk_30000(self):
        c = cfg(budget=1000000, max_order=900000, max_loss_per_trade=30000, max_daily_loss=90000)
        s = size.size_trade(plan(), c, today=TODAY, risk_amount=30000)
        self.assertEqual((s["risk_budget"], s["risk_budget_source"]), (30000.0, "amount"))
        self.assertEqual([(l["name"], l["shares"]) for l in s["limits"]],
                         [("max loss", 747), ("position cap", 264), ("max order", 264), ("cash", 264)])
        self.assertEqual((s["qty"], s["bound_by"], s["cost"], s["max_loss_net"]), (264, "position cap", 899844.0, 10632.74))
        self.assertIn("the risk budget alone would allow 747 shares", s["limit_note"])
        self.assertEqual(s["warnings"], [])
        o = size.bracket_order(s, 1, TODAY)
        res = check.check([o], c, now=check.parse_now(NOW))
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])

    def test_more_risk_than_the_config_allows_warns(self):
        s = size.size_trade(plan(), cfg(budget=1000000, max_order=900000), today=TODAY, risk_amount=30000)
        self.assertEqual(s["qty"], 264)
        self.assertIn("trader/config.json holds every trade to ₹1,000", " ".join(s["warnings"]))
        self.assertIn("set \"max_loss_per_trade\": 30000", " ".join(s["warnings"]))
        s = size.size_trade(plan(), cfg(), today=TODAY, risk_amount=30000)
        self.assertIn("is 30% of your ₹1,00,000 budget", " ".join(s["warnings"]))

    def test_risk_as_a_percent_and_the_default(self):
        s = size.size_trade(plan(), cfg(budget=500000, max_order=None), today=TODAY, risk_pct=1)
        self.assertEqual((s["risk_budget"], s["risk_budget_source"]), (5000.0, "pct"))
        c = cfg()
        c.pop("max_loss_per_trade")
        s = size.size_trade(plan(), c, today=TODAY)
        self.assertEqual((s["risk_budget"], s["risk_words"]), (1000.0, "1% of your ₹1,00,000 budget (risk_pct)"))
        s = size.size_trade(plan(), dict(c, risk_pct=0.5), today=TODAY)
        self.assertEqual((s["risk_budget"], s["qty"]), (500.0, 11))

    def test_the_cli_risk_flag(self):
        code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state", "/nonexistent",
                             "--now", NOW, "--risk", "Rs 30,000", "--budget", "10L", "--json"])
        out = json.loads(text)
        self.assertEqual((code, out["sizing"]["risk_budget"], out["sizing"]["budget"]), (0, 30000.0, 1000000.0))
        self.assertEqual(out["sizing"]["qty"], 26)       # the ₹90,000 max order of the example config decides
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", NOW, "--risk", "lots"])
        self.assertEqual(code, 1)
        self.assertIn("--risk wants rupees", err)


class PlanRules(unittest.TestCase):
    def test_zero_shares_is_a_plain_refusal(self):
        s = size.size_trade(plan(stop=3300.0), cfg(), today=TODAY, risk_amount=50)
        self.assertEqual(s["qty"], 0)
        self.assertIn("one share risks ₹120.43", s["refusal"])
        self.assertIn("more than your ₹50 risk (--risk)", s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(plan(stop=3300.0), fh)
            out = os.path.join(d, "orders.json")
            code, text, _ = run(["--plan", p, "--config", CFG, "--portfolio", os.path.join(d, "none"), "--state",
                                 os.path.join(d, "none"), "--now", NOW, "--risk", "50", "--write", out])
            self.assertEqual(code, 1)
            self.assertIn("No order:", text)
            self.assertFalse(os.path.exists(out))

    def test_the_stop_is_never_moved(self):
        for r in (500, 1000, 5000):
            s = size.size_trade(plan(), cfg(max_order=None, max_position_pct=100, cash_buffer_pct=0), today=TODAY,
                                risk_amount=r)
            self.assertEqual((s["stop"], s["stop_limit"]), (3378.1, 3369.6), r)

    def test_each_limit_can_bind(self):
        self.assertEqual(size.size_trade(plan(), cfg(max_order=50000), today=TODAY)["bound_by"], "max order")
        s = size.size_trade(plan(), cfg(max_position_pct=20), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (5, "position cap"))
        s = size.size_trade(plan(), cfg(), cash=40000, today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"], s["cash_available"]), (8, "cash", 30000))
        s = size.size_trade(plan(), cfg(max_loss_per_trade=5000), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (26, "position cap"))

    def test_a_fresh_higher_price_means_a_bigger_risk(self):
        s = size.size_trade(plan(), cfg(min_reward_risk=0), price=3452.0, today=TODAY)
        self.assertEqual((s["entry_expected"], s["entry_from"], s["entry"], s["risk_per_share"]),
                         (3452.0, "price", 3455.5, 85.9))
        self.assertEqual((s["qty"], s["reward_risk"], s["max_loss_net"]), (11, 0.09, 984.28))
        s = size.size_trade(plan(), cfg(), price=3452.0, today=TODAY)
        self.assertIn("reward:risk 0.09 (target ₹3,458.80, entry ₹3,452.00, stop ₹3,378.10) is under your minimum 1",
                      s["refusal"])
        self.assertIsNone(size.bracket_order(s))
        lower = size.size_trade(plan(), cfg(), price=3390.0, today=TODAY)
        self.assertEqual((lower["entry_expected"], lower["qty"]), (3405.0, 23))

    def test_prices_file_is_used_only_when_fresh(self):
        base = ["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state", "/nonexistent",
                "--prices", PRICES, "--json"]
        code, text, _ = run(base + ["--now", "2026-11-19 09:56"])
        out = json.loads(text)
        self.assertEqual((code, out["sizing"]["entry_expected"], out["orders"]), (1, 3452.0, []))
        self.assertIn("above the plan's entry", out["notes"][0])
        out = json.loads(run(base + ["--now", "2026-11-19 10:30"])[1])
        self.assertEqual(out["sizing"]["qty"], 23)
        self.assertIn("not used", out["notes"][0])

    def test_a_fresh_quote_through_nsetrader_data(self):
        os.environ["NSETRADER_FIXTURES"] = BARS
        try:
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state",
                                 "/nonexistent", "--now", "2026-11-19 09:36", "--quote", "--json"])
            out = json.loads(text)
            self.assertEqual((code, out["sizing"]["entry_expected"], out["sizing"]["qty"]), (0, 3405.0, 23))
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state",
                                 "/nonexistent", "--now", "2026-11-19 09:56", "--quote", "--json"])
            out = json.loads(text)
            self.assertEqual((code, out["sizing"]["entry_expected"]), (1, 3452.0))
            self.assertIn("as of 09:55 IST", out["notes"][0])
        finally:
            os.environ.pop("NSETRADER_FIXTURES", None)

    def test_the_portfolio_cash_caps_the_size(self):
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"cash": 40000, "positions": []}, fh)
            out = json.loads(run(["--plan", PLAN, "--config", CFG, "--portfolio", pf, "--state", "/nonexistent",
                                  "--now", NOW, "--json"])[1])
            self.assertEqual((out["sizing"]["qty"], out["sizing"]["bound_by"]), (8, "cash"))

    def test_bad_plans(self):
        for p, word in ((plan(stop=3410.0), "not below the entry"),
                        (plan(target=3400.0), "already happened"),
                        (plan(target=None), "positive target"),
                        (plan(side="sell"), "long (buy) trades only"),
                        (plan(symbol=""), "no symbol"),
                        (plan(symbol="RELIANCE.BO"), "BSE symbol"),
                        (plan(product="NRML"), "F&O"),
                        (plan(product="MTF"), "margin trading funding")):
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(p, cfg(), today=TODAY)
            self.assertIn(word, str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), price=3460.0, today=TODAY)
        self.assertIn("already happened", str(e.exception))
        for blocked in (["m&m"], ["M&M.NS"], ["M%26M"]):
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(plan(), cfg(blocked=blocked), today=TODAY)
            self.assertIn("blocked list", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), today="2026-11-20")
        self.assertIn("make a new plan", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(next_session_plan=True, date="2026-11-25"), cfg(), today="2026-11-24")
        self.assertIn("a provisional plan for the next session (2026-11-25)", str(e.exception))
        self.assertIn("On that day after 09:30 IST re-run /trader-pick", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(flat_by="15:30"), today=TODAY)
        self.assertIn("later than 15:15", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), today=TODAY, amo=True)
        self.assertIn("an AMO is for a CNC", str(e.exception))

    def test_under_the_minimum_order(self):
        cheap = plan(symbol="IDEA.NS", entry=10.0, stop=9.5, target=11.0)
        s = size.size_trade(cheap, cfg(min_order=500), today=TODAY, risk_amount=20)
        self.assertGreater(s["qty"], 0)
        self.assertIn("under your ₹500 minimum order", s["refusal"])
        self.assertIsNone(size.bracket_order(s))

    def test_the_flat_by_follows_the_session(self):
        s = size.size_trade(plan(date="2026-12-08", flat_by="15:15"), cfg(), today="2026-12-08")
        self.assertEqual(s["flat_by"], "15:15")
        o = size.bracket_order(s, 1, "2026-12-08")
        self.assertEqual(o["legs"][3]["when"], "at 15:05 IST (flat by 15:15 IST)")
        self.assertEqual(o["tag"], "tr26120801e")
        s = size.size_trade(plan(), cfg(flat_by="14:45"), today=TODAY)
        self.assertEqual(s["flat_by"], "14:45")

    def test_missing_plan_and_weights_only_flags(self):
        code, _, err = run(["--plan", "/nonexistent/plan.json", "--config", CFG, "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", NOW, "--top", "2"])
        self.assertEqual(code, 1)
        self.assertIn("--weights", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", "tomorrow"])
        self.assertEqual(code, 1)
        self.assertIn("--now wants", err)
        self.assertNotIn("Traceback", err)


class StalePlans(unittest.TestCase):
    """A plan that has run out is refused, the same way trader-risk blocks the order."""

    def test_a_provisional_next_session_plan_is_refused_on_its_session_day_too(self):
        """AXISBANK.NS on 23-Nov: trader-pick's pre-open plan (entry ₹1,452.30, stop ₹1,445.70) is provisional; the
        real 09:15-09:30 range (₹1,406.40-₹1,457.50) is what decides, so neither 08:30 nor 09:45 sizes it."""
        p = plan(symbol="AXISBANK.NS", entry=1452.3, stop=1445.7, target=1466.8, date="2026-11-23", provisional=True,
                 next_session_plan=True, valid_until="2026-11-23T14:30:00+05:30", flat_by="15:05")
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(p, cfg(), today="2026-11-23", now=at("2026-11-23 08:30"))
        self.assertIn("the 09:15-09:30 opening range is not complete yet (it is 08:30 IST)", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(p, cfg(), today="2026-11-23", now=at("2026-11-23 09:45"), price=1414.1)
        self.assertIn("re-run /trader-pick (or trader-entry and trader-exit) for levels the opening range confirmed",
                      str(e.exception))
        with self.assertRaises(size.SizeError):
            size.size_trade(dict(p, provisional=False), cfg(), today="2026-11-23")      # next_session_plan, MIS
        swing = plan(PLAN_TCS, next_session_plan=True)                                   # a swing plan is not
        self.assertEqual(size.size_trade(swing, cfg(), today="2026-11-25")["qty"], 8)

    def test_an_intraday_plan_past_its_valid_until_is_refused(self):
        p = plan(valid_until="2026-11-19T09:45:00+05:30")
        self.assertEqual(size.size_trade(p, cfg(), today=TODAY, now=at("2026-11-19 09:44"))["qty"], 23)
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(p, cfg(), today=TODAY, now=at("2026-11-19 12:00"))
        self.assertIn("the plan's entry idea expired at 09:45 IST on 2026-11-19 (valid_until) and it is 12:00",
                      str(e.exception))

    def test_an_amo_that_reaches_nse_after_valid_until_is_refused(self):
        s = size.size_trade(plan(PLAN_TCS), cfg(), today="2026-11-25", amo=True, now=at("2026-11-25 20:00"))
        self.assertEqual(s["qty"], 8)
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(PLAN_TCS), cfg(), today="2026-11-26", amo=True, now=at("2026-11-26 20:00"))
        self.assertIn("an AMO placed now reaches NSE on 2026-11-27, after the swing plan's valid_until 2026-11-26",
                      str(e.exception))

    def test_a_price_through_the_stop_or_the_target_is_refused(self):
        for kw in ({}, {"limit": 3400.0}, {"buy_above": True}):
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(plan(), cfg(), price=3378.1, today=TODAY, **kw)
            self.assertIn("M&M.NS last ₹3,378.10 is at or below the stop ₹3,378.10: the trade is already stopped out",
                          str(e.exception), kw)
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(plan(), cfg(), price=3470.0, today=TODAY, **kw)
            self.assertIn("is at or above the target ₹3,458.80: the move has already happened", str(e.exception), kw)
        self.assertEqual(size.size_trade(plan(), cfg(), price=3379.0, today=TODAY)["qty"], 23)

    def test_a_limit_order_still_reads_the_price(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump({"as_of": "2026-11-19T04:25:00Z", "prices": {"M&M.NS": 3370.0}}, fh)
            code, _, err = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state",
                                "/nonexistent", "--prices", pp, "--limit", "--now", "2026-11-19 09:56"])
            self.assertEqual(code, 1)
            self.assertIn("is at or below the stop", err)

    def test_with_nse_shut_the_last_close_is_the_price(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:          # the 23-Nov close, read on the 24-Nov holiday evening
                json.dump({"as_of": "2026-11-23T10:00:00Z", "prices": {"TCS.NS": 2390.0}}, fh)
            base = ["--plan", PLAN_TCS, "--config", CFG, "--portfolio", "/nonexistent", "--state", "/nonexistent",
                    "--prices", pp, "--amo"]
            code, _, err = run(base + ["--now", "2026-11-24 20:00"])
            self.assertEqual(code, 1)
            self.assertIn("TCS.NS last ₹2,390.00 is at or below the stop ₹2,400.00", err)
            with open(pp, "w") as fh:          # an older session's price is not the latest: not used
                json.dump({"as_of": "2026-11-20T10:00:00Z", "prices": {"TCS.NS": 2390.0}}, fh)
            code, text, _ = run(base + ["--now", "2026-11-24 20:00"])
            self.assertEqual(code, 0, text)
            self.assertIn("not used", text)

    def test_the_order_carries_the_plan_dates_for_trader_risk(self):
        o = first_order(ORDERS_TCS)["plan"]
        self.assertEqual((o["date"], o["valid_until"], o["hold_until"], o["mode"], o["provisional"], o["budget"]),
                         ("2026-11-25", "2026-11-26", "2026-12-09", "swing", False, 100000.0))
        o = first_order(ORDERS_MM)["plan"]
        self.assertEqual((o["date"], o["valid_until"], o["mode"], o["product"]), (TODAY, None, "intraday", "MIS"))
        # what trader-risk then does with them
        late = check.check([first_order(ORDERS_TCS)], cfg(), now=check.parse_now("2026-11-26 20:00"))
        self.assertIn("expired:", " ".join(late["results"][0]["reasons"]))


class NoConfig(unittest.TestCase):
    """trader-pick's 'Next: /trader-budget sizes it, /trader-risk checks it' in a fresh folder."""

    def test_the_messages_say_default_not_your_config(self):
        p = plan(capital=500000, risk_budget=30000)
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "plan.json")
            with open(pp, "w") as fh:
                json.dump(p, fh)
            out = os.path.join(d, "orders.json")
            none = os.path.join(d, "none")
            code, text, _ = run(["--plan", pp, "--config", none, "--portfolio", none, "--state", none,
                                 "--now", NOW, "--risk", "30000", "--write", out])
            self.assertEqual(code, 0, text)
            self.assertIn("budget: no trader/config.json, so the plan's capital ₹5,00,000 (trader-pick) is used and "
                          "the pack's default rules apply", text)
            self.assertIn("the default flat_by (none in trader/config.json) 15:15 moves up to 15:05 IST", text)
            self.assertNotIn("your config", text)
            self.assertIn("with no trader/config.json, trader-risk holds every trade to the default ₹5,000 (1% of the "
                          "budget): trader-risk will block a loss of", text)
            with open(out, encoding="utf-8") as fh:
                o = json.load(fh)["orders"][0]
            self.assertEqual(o["plan"]["budget"], 500000.0)
            # trader-risk agrees: it uses the same budget and blocks the loss budget predicted
            res = check.check([o], {}, now=check.parse_now(NOW))
            self.assertEqual(res["limits"]["max_loss_per_trade"], 5000.0)
            self.assertIn("loss:", " ".join(res["results"][0]["reasons"]))
            self.assertIn("budget trader-budget sized the order with", " ".join(res["warnings"]))


class Swing(unittest.TestCase):
    """TCS.NS CNC: buy above 2,502.00, stop 2,400.00, target 2,655.00 (1.5R)."""

    def test_a_cnc_entry_with_a_gtt_oco(self):
        s = size.size_trade(plan(PLAN_TCS), cfg(), today="2026-11-25")
        self.assertEqual((s["product"], s["entry_kind"], s["trigger"], s["entry"], s["stop_limit"]),
                         ("CNC", "buy_above", 2502.0, 2504.6, 2394.0))
        self.assertEqual((s["qty"], s["max_loss"], s["charges_at_stop"], s["max_loss_net"], s["flat_by"]),
                         (8, 884.8, 58.8, 943.6, None))
        o = size.bracket_order(s, 2, "2026-11-25")
        self.assertEqual((o["type"], o["stop_price"], o["limit_price"], o["order_type"], o["trigger_price"],
                          o["price"], o["product"], o["style"], o["tag"]),
                         ("stop_limit", "2502.00", "2504.60", "SL", 2502.0, 2504.6, "CNC", "swing", "tr26112502e"))
        self.assertEqual([l["role"] for l in o["legs"]], ["entry", "gtt_oco"])
        g = o["legs"][1]
        self.assertEqual((g["tool"], g["legacy_tool"], g["when"]), ("gtt", "place_gtt_order", "after_entry_fill"))
        self.assertEqual(g["args"], {"mode": "place", "exchange": "NSE", "tradingsymbol": "TCS", "transaction_type": "SELL",
                                     "product": "CNC", "trigger_type": "two-leg", "last_price": "{ltp}",
                                     "lower_trigger_value": 2400.0, "lower_quantity": 8, "lower_limit_price": 2394.0,
                                     "upper_trigger_value": 2655.0, "upper_quantity": 8, "upper_limit_price": 2649.6})

    def test_an_amo_on_the_holiday_evening_is_the_fixture(self):
        s = size.size_trade(plan(PLAN_TCS), cfg(), today="2026-11-24", amo=True)
        o = size.bracket_order(s, 1, "2026-11-24")
        self.assertEqual((o["variety"], o["legs"][0]["args"]["variety"]), ("amo", "amo"))
        self.assertIn("09:15 IST on the next session", o["legs"][0]["when"])
        self.assertEqual(o, first_order(ORDERS_TCS))
        res = check.check([o], cfg(), now=check.parse_now("2026-11-24 20:00"))
        self.assertEqual(res["results"][0]["verdict"], "PASS", res["results"][0]["reasons"])

    def test_a_swing_plan_is_good_until_valid_until(self):
        self.assertEqual(size.size_trade(plan(PLAN_TCS), cfg(), today="2026-11-26")["qty"], 8)
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(PLAN_TCS), cfg(), today="2026-11-27")
        self.assertIn("valid until 2026-11-26", str(e.exception))

    def test_a_limit_entry_and_trader_picks_capital_and_risk(self):
        p = plan(PLAN_TCS, entry_type="limit", entry=2450.0, capital=500000, risk_budget=30000)
        c = cfg()
        c.pop("budget")
        c.pop("max_loss_per_trade")
        s = size.size_trade(p, c, today="2026-11-25")
        self.assertEqual((s["entry_kind"], s["entry"], s["budget"], s["risk_budget"]), ("limit", 2450.0, 500000.0, 30000.0))
        self.assertIn("the plan's ₹30,000 risk budget", s["risk_words"])
        self.assertTrue(any("trader-pick" in n for n in s["notes"]))
        s = size.size_trade(p, cfg(), today="2026-11-25")
        self.assertEqual(s["risk_budget"], 1000.0)
        self.assertTrue(any("Pass --risk 30000 to use the plan's" in n for n in s["notes"]))

    def test_the_cli_product_and_buy_above_flags(self):
        code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--state", "/nonexistent",
                             "--now", NOW, "--product", "CNC", "--buy-above", "3410", "--json"])
        out = json.loads(text)
        self.assertEqual(code, 0)
        o = out["orders"][0]
        self.assertEqual((o["product"], o["order_type"], o["trigger_price"], o["price"]), ("CNC", "SL", 3410.0, 3413.5))
        self.assertEqual(o["legs"][1]["role"], "gtt_oco")


class WeightsMode(unittest.TestCase):
    PRICES = {"RELIANCE.NS": 1351.0, "HDFCBANK.NS": 1012.4, "TCS.NS": 2460.0, "M&M.NS": 3405.0,
              "BAJAJ-AUTO.NS": 10643.0}

    def rows(self):
        with open(TARGETS, encoding="utf-8") as fh:
            return size.parse_weights(json.load(fh))

    def test_the_example_split_in_whole_shares(self):
        r = size.size(self.rows(), {"budget": 200000, "cash_buffer_pct": 10, "max_position_pct": 30, "min_order": 500},
                      prices=self.PRICES)
        self.assertEqual([p["ticker"] for p in r["positions"]],
                         ["RELIANCE.NS", "HDFCBANK.NS", "TCS.NS", "M&M.NS", "BAJAJ-AUTO.NS"])
        for p in r["positions"]:
            self.assertEqual(p["shares"], int(p["shares"]))
            self.assertAlmostEqual(p["rupees"], p["shares"] * self.PRICES[p["ticker"]], places=2)
            self.assertLessEqual(p["rupees"], 60000)
        self.assertAlmostEqual(r["invested"] + r["idle"], 180000, places=2)
        self.assertTrue(r["whole_shares"])
        orders = size.orders_from(r, "example")
        o = orders[0]
        self.assertEqual((o["symbol"], o["tradingsymbol"], o["product"], o["order_type"], o["transaction_type"]),
                         ("RELIANCE.NS", "RELIANCE", "CNC", "LIMIT", "BUY"))
        self.assertEqual(o["quantity"], int(o["qty"]))
        self.assertEqual(o["price"], market.round_to_tick(1351.0 * 1.001, "up"))
        self.assertEqual(orders[3]["tradingsymbol"], "M&M")

    def test_prices_are_required(self):
        with self.assertRaises(size.SizeError) as e:
            size.size(self.rows(), {"budget": 200000}, prices={"RELIANCE.NS": 1351.0})
        self.assertIn("NSE shares are whole", str(e.exception))

    def test_cap_redistributes_and_small_slices_drop(self):
        w = size.parse_weights({"SBIN.NS": 60, "ITC.NS": 30, "INFY.NS": 10})
        r = size.size(w, {"budget": 100000, "cash_buffer_pct": 0, "max_position_pct": 40, "min_order": 1},
                      prices={"SBIN.NS": 100.0, "ITC.NS": 100.0, "INFY.NS": 100.0})
        self.assertEqual({p["ticker"]: p["rupees"] for p in r["positions"]},
                         {"SBIN.NS": 40000, "ITC.NS": 40000, "INFY.NS": 20000})
        w = size.parse_weights({"SBIN.NS": 90, "ITC.NS": 7, "INFY.NS": 3})
        r = size.size(w, {"budget": 10000, "cash_buffer_pct": 10, "max_position_pct": 100, "min_order": 500},
                      prices={"SBIN.NS": 100.0, "ITC.NS": 100.0, "INFY.NS": 100.0})
        self.assertNotIn("INFY.NS", [p["ticker"] for p in r["positions"]])
        self.assertEqual(r["dropped"][0]["ticker"], "INFY.NS")

    def test_blocked_top_and_symbols(self):
        r = size.size(self.rows(), {"budget": 200000, "max_position_pct": 100, "blocked": ["m&m"]}, prices=self.PRICES)
        self.assertNotIn("M&M.NS", [p["ticker"] for p in r["positions"]])
        r = size.size(self.rows(), {"budget": 200000, "max_position_pct": 100}, prices=self.PRICES, top=2)
        self.assertEqual(sorted(p["ticker"] for p in r["positions"]), ["HDFCBANK.NS", "RELIANCE.NS"])
        self.assertEqual(size.weights_from_arg("M&M.NS=25,BAJAJ-AUTO.NS=75"), {"M&M.NS": "25", "BAJAJ-AUTO.NS": "75"})
        with self.assertRaises(size.SizeError):
            size.parse_weights({"RELIANCE.BO": 1})

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "config.json")
            with open(c, "w") as fh:
                json.dump({"budget": 200000, "cash_buffer_pct": 10, "max_position_pct": 30, "min_order": 500}, fh)
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump({"prices": self.PRICES}, fh)
            out = os.path.join(d, "trader", "orders.json")
            code, text, _ = run(["--targets", TARGETS, "--config", c, "--prices", pp, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("left idle", text)
            self.assertIn("require_stop", text)
            self.assertIn("CNC LIMIT", text)
            with open(out, encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertEqual([o["symbol"] for o in doc["orders"]],
                             ["RELIANCE.NS", "HDFCBANK.NS", "TCS.NS", "M&M.NS", "BAJAJ-AUTO.NS"])
            code, _, err = run(["--targets", "/nonexistent/targets.json", "--config", c])
            self.assertEqual(code, 1)
            self.assertIn("no weights file", err)


if __name__ == "__main__":
    unittest.main()
