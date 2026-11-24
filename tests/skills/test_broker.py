"""trader-broker (NSE) tests. Offline, clock pinned with --now; quotes and bars come from real Moneycontrol
5-minute bars of 2026-11-19 through nsetrader.data with $NSETRADER_FIXTURES=tests/fixtures/skills/trader-broker
(M&M.NS and BAJAJ-AUTO.NS, cut from tests/fixtures/market; README.md in tests/fixtures/skills/ has the commands).

The paper journal (the default) is replayed on that session: M&M.NS's 09:30 bar closed at 3,405.00, the 09:55
bar's high 3,464.50 reached the 2R target 3,458.80, the 15:00 bar closed at 3,506.40 (the flat-by bar on a
15:05 day). The live flow (paper false, broker kite) records the Kite calls without calling anything.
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
CFG_PATH = os.path.join(SKILLS, "trader-budget", "config.example.json")
ORDERS_MM = os.path.join(FIX, "trader-risk", "orders-mm.json")
ORDERS_BJ = os.path.join(FIX, "trader-risk", "orders-bajaj-auto.json")
ORDERS_TCS = os.path.join(FIX, "trader-risk", "orders-tcs-amo.json")
PLAN_MM = os.path.join(FIX, "trader-budget", "plan-mm.json")
BARS = os.path.join(FIX, "trader-broker")
MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
TICKS = os.path.join(FIX, "trader-budget", "tick_sizes_nse.json")
CHARGES = os.path.join(FIX, "trader-budget", "charges_zerodha.json")


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("nse_skill_%s_%s" % (folder.replace("-", "_"), name),
                                                  os.path.join(SKILLS, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ticket = _load("trader-broker", "ticket")
check = _load("trader-risk", "check")
size = _load("trader-budget", "size")
market, costs = ticket.market, ticket.costs

NOW = "2026-11-19 09:36"
TODAY = "2026-11-19"
ENTRY_ARGS = {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "M&M",
              "transaction_type": "BUY", "quantity": 23, "product": "MIS", "order_type": "LIMIT", "price": 3408.5,
              "validity": "DAY", "tag": "tr26111901e"}
MM_PLAIN = ["BUY 23 M&M.NS (NSE:M&M), MIS intraday, limit ₹3,408.50, good for today",
            "stop-loss after the fill: SL sell, trigger ₹3,378.10, limit ₹3,369.60",
            "target ₹3,458.80: the stop is modified into a limit sell there",
            "flat by 15:05 IST: whatever is still open is sold before then",
            "max loss about ₹968.74 including ₹74.04 charges if the stop fills at ₹3,369.60 (it can fill worse in a "
            "fast market or a gap)"]
ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved = {}
_cache = None


def setUpModule():
    global _cache
    for k in ENV_KEYS:
        _saved[k] = os.environ.pop(k, None)
    _cache = tempfile.mkdtemp(prefix="nse-broker-cache-")
    os.environ["NSETRADER_CACHE"] = _cache
    os.environ["NSETRADER_FIXTURES"] = BARS           # quotes and bars offline, from the real 2026-11-19 session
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


def mm(**over):
    with open(ORDERS_MM, encoding="utf-8") as fh:
        o = json.load(fh)["orders"][0]
    o.update(over)
    return o


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


class ExplicitYes(unittest.TestCase):
    BATCH = ["M&M.NS", "BAJAJ-AUTO.NS", "TCS.NS"]

    def yes(self, reply, order=None):
        return ticket.parse_yes(reply, order or mm(), self.BATCH)[0]

    def test_plain_yes_counts(self):
        for r in ("yes", "Yes.", "YES", "y", "yes place it", "Yes, buy it", "yes M&M.NS", "yes m&m", "yes M&M",
                  "yes 23 M&M.NS", "yes 3408.50", "yes 3,408.50", "yes max loss 968.74", "yes ₹968.74", "yes 969",
                  "yes target 3458.80", "yes trigger 3378.10"):
            self.assertTrue(self.yes(r), r)

    def test_anything_else_does_not(self):
        for r in ("", "sure", "ok", "okay", "go", "do it", "haan", "ha", "yeah", "yep", "absolutely", "send it",
                  "yes to all", "yes, all of them", "yes to the rest", "yes both", "yes sab", "yes BAJAJ-AUTO.NS",
                  "yes TCS", "yes 24", "yes 2,000", "yes but make it 30", "yes?", "no", "not yes", "yes, wait",
                  "yes if it is under 3,400", "yes nahi", "yes ruko", "yes, stop 3378.10"):
            self.assertFalse(self.yes(r), r)

    def test_amount_must_match_this_order(self):
        sell = {"symbol": "M&M.NS", "side": "sell", "qty": "23", "type": "limit", "limit_price": "3482.90",
                "product": "MIS"}
        self.assertTrue(self.yes("yes sell 23 M&M.NS", sell))
        self.assertFalse(self.yes("yes sell 24", sell))
        self.assertFalse(self.yes("yes buy 23", sell))
        self.assertFalse(self.yes("yes sell 23 at 3482.90 and 9999", sell))

    def test_a_one_order_batch_still_rejects_another_stock_side_product_or_amount(self):
        """The gate does not depend on what else is in orders.json: one M&M.NS MIS buy, nothing else."""
        o, batch = mm(), ["M&M.NS"]
        for r in ("yes INFY", "yes RELIANCE", "yes infy", "yes reliance", "yes INFY.NS", "yes RELIANCE.BO", "yes IDEA",
                  "yes TAKE", "yes LT",
                  "yes sell 23 M&M", "yes CNC delivery", "yes swing", "yes, short it", "yes 23 shares at 9999",
                  "yes buy 999 RELIANCE at 3408.50", "yes buy 23 at 3408.50 and 24", "yes at market", "yes 23k",
                  "yes 2%", "yes Rs.9999", "yes ₹9,999", "yes order 2", "yes #3", "yes on margin", "yes mtf"):
            ok, why = ticket.parse_yes(r, o, batch, 1)
            self.assertFalse(ok, r)
            self.assertTrue(why, r)
        for r in ("yes", "yes 23 M&M.NS at 3408.50", "yes order 1", "yes #1", "yes buy 23 M&M intraday",
                  "yes, good idea", "yes 23 shares, ₹78,395.50", "yes M&M.NS MIS", "yes take it", "yes, aye"):
            self.assertTrue(ticket.parse_yes(r, o, batch, 1)[0], r)
        self.assertIn("names INFY.NS", ticket.parse_yes("yes INFY", o, batch, 1)[1])
        self.assertIn("sell, but this order is a BUY", ticket.parse_yes("yes sell", o, batch, 1)[1])
        self.assertIn("names order 2, but this is order 1", ticket.parse_yes("yes order 2", o, batch, 1)[1])
        with open(ORDERS_TCS, encoding="utf-8") as fh:
            cnc = json.load(fh)["orders"][0]
        for r in ("yes intraday", "yes MIS", "yes TCS.NS 8 MIS"):
            self.assertFalse(ticket.parse_yes(r, cnc, ["TCS.NS"], 1)[0], r)
        for r in ("yes delivery", "yes amo", "yes 8 TCS.NS CNC at 2504.60"):
            self.assertTrue(ticket.parse_yes(r, cnc, ["TCS.NS"], 1)[0], r)


class TicketShape(unittest.TestCase):
    def test_tool_input_is_the_kite_entry(self):
        self.assertEqual(ticket.tool_input(mm()), ENTRY_ARGS)
        tool, legacy, _ = ticket.tool_call(mm())
        self.assertEqual((tool, legacy, ticket.mcp_name(tool)), ("orders", "place_order", "mcp__kite__orders"))
        self.assertEqual(ticket.legacy_input(mm()), {k: v for k, v in ENTRY_ARGS.items() if k != "mode"})
        self.assertEqual(ticket.tool_input(mm()), mm()["legs"][0]["args"])
        notes = mm(why="x")
        notes["plan"].update(setup="x", risk_budget=1.0)
        self.assertEqual(ticket.fingerprint(mm()), ticket.fingerprint(notes))
        self.assertNotEqual(ticket.fingerprint(mm()), ticket.fingerprint(mm(flat_by="15:29")))

    def test_us_style_orders_are_turned_into_kite_calls(self):
        o = {"symbol": "m&m", "side": "sell", "qty": "23", "type": "limit", "limit_price": "3482.9",
             "time_in_force": "day", "product": "MIS"}
        self.assertEqual(ticket.tool_input(o), {"mode": "place", "variety": "regular", "exchange": "NSE",
                                                "tradingsymbol": "M&M", "transaction_type": "SELL", "quantity": 23,
                                                "product": "MIS", "order_type": "LIMIT", "price": 3482.9,
                                                "validity": "DAY"})
        mkt = dict(o, type="market", limit_price=None)
        self.assertEqual(ticket.tool_input(mkt)["market_protection"], -1)
        self.assertEqual(ticket.tool_input(dict(o, symbol="BAJAJ-AUTO.NS"))["tradingsymbol"], "BAJAJ-AUTO")

    def test_a_modify_sends_only_what_kite_modify_takes(self):
        o = {"symbol": "M&M.NS", "side": "sell", "qty": "23", "type": "limit", "limit_price": "3458.80", "product": "MIS",
             "mode": "modify", "variety": "regular", "order_id": "251119000123999", "order_type": "LIMIT",
             "price": 3458.8, "tool": "orders", "legacy_tool": "modify_order"}
        self.assertEqual(ticket.tool_input(o), {"mode": "modify", "variety": "regular", "order_type": "LIMIT",
                                                "price": 3458.8, "order_id": "251119000123999"})
        self.assertEqual(ticket.tool_call(o)[1], "modify_order")

    def test_plain_english(self):
        self.assertEqual(ticket.plain_parts(mm()), MM_PLAIN)
        self.assertEqual(ticket.max_loss(mm()), (894.7, 968.74, 3378.1))
        with open(ORDERS_TCS, encoding="utf-8") as fh:
            t = json.load(fh)["orders"][0]
        parts = ticket.plain_parts(t)
        self.assertEqual(parts[0], "BUY 8 TCS.NS (NSE:TCS), CNC delivery, stop-limit: trigger ₹2,502.00, limit "
                                   "₹2,504.60, good for today, AMO (after-market order)")
        self.assertIn("GTT OCO sell, stop trigger ₹2,400.00 (limit ₹2,394.00), target trigger ₹2,655.00", parts[1])


class ConnectorExamples(unittest.TestCase):
    def test_desktop_example_is_kite_with_no_keys(self):
        with open(os.path.join(SKILLS, "trader-broker", "claude_desktop_config.example.json")) as fh:
            doc = json.load(fh)
        server = doc["mcpServers"]["kite"]
        self.assertEqual((server["command"], server["args"]), ("npx", ["-y", "mcp-remote", "https://mcp.kite.trade/mcp"]))
        self.assertNotIn("env", server)
        text = json.dumps({k: v for k, v in doc.items() if k != "_comment"}).lower()
        for word in ("api_key", "secret", "password", "totp", "alpaca"):
            self.assertNotIn(word, text)

    def test_permission_examples(self):
        with open(os.path.join(SKILLS, "trader-broker", "settings.paper.example.json")) as fh:
            paper = json.load(fh)["permissions"]
        with open(os.path.join(SKILLS, "trader-broker", "settings.live.example.json")) as fh:
            live = json.load(fh)["permissions"]
        for p in (paper, live):
            self.assertEqual(p["disableBypassPermissionsMode"], "disable")
            for t in p["allow"]:
                self.assertNotIn(t, ("mcp__kite__orders", "mcp__kite__gtt", "mcp__kite__alerts", "mcp__kite__*"))
                self.assertNotIn("place", t)
        for t in ("mcp__kite__orders", "mcp__kite__gtt", "mcp__kite__alerts", "mcp__kite__place_order"):
            self.assertIn(t, paper["deny"])
        for t in ("mcp__kite__orders", "mcp__kite__gtt", "mcp__kite__place_order", "mcp__kite__place_gtt_order"):
            self.assertIn(t, live["ask"])
        self.assertEqual(live["deny"], ["mcp__kite__alerts"])

    def test_skill_files_keep_the_safety_rules_and_drop_the_us_broker(self):
        for name in ("trader-broker", "trader-budget", "trader-risk"):
            with open(os.path.join(SKILLS, name, "SKILL.md"), encoding="utf-8") as fh:
                text = fh.read()
            self.assertTrue(text.startswith("---\nname: %s\ndescription: >-\n" % name), name)
            self.assertIn("\nargument-hint:", text)
            self.assertIn("## Safety", text)
            self.assertIn("Never set an order tool to\n  \"Always allow\"", text)
            self.assertIn("Paper trading by default", text)
            for us in ("Alpaca", "New York", "NYSE", "place_stock_order", "$5,000"):
                self.assertNotIn(us, text, (name, us))
            for nse in ("IST", "₹", ".NS", "NSE"):
                self.assertIn(nse, text, (name, nse))


class Flow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.orders = os.path.join(self.d, "orders.json")
        shutil.copy(ORDERS_MM, self.orders)
        self.cfg = os.path.join(self.d, "config.json")
        shutil.copy(CFG_PATH, self.cfg)
        self.risk = os.path.join(self.d, "state", "risk.json")
        self.state = os.path.join(self.d, "state", "broker.json")
        self.journal = os.path.join(self.d, "state", "paper.json")
        self.pf = os.path.join(self.d, "portfolio.json")
        self.none = os.path.join(self.d, "none")

    def tearDown(self):
        shutil.rmtree(self.d)

    def live(self):
        with open(self.cfg) as fh:
            c = json.load(fh)
        c.update(paper=False, broker="kite")
        with open(self.cfg, "w") as fh:
            json.dump(c, fh)

    def args(self, *extra, **kw):
        return list(extra) + ["--orders", self.orders, "--config", self.cfg, "--risk", self.risk,
                              "--state", self.state, "--now", kw.get("now", NOW)]

    def paper(self, *extra, **kw):
        return self.args("paper", *extra, **kw) + ["--portfolio", self.pf, "--journal", self.journal,
                                                   "--prices", self.none]

    def run_risk(self, now=NOW):
        with redirect_stdout(io.StringIO()):
            return check.main(["--orders", self.orders, "--config", self.cfg, "--portfolio", self.pf,
                               "--prices", self.none, "--state", self.state, "--now", now, "--out", self.risk])

    def doc(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def write_order(self, o):
        with open(self.orders, "w", encoding="utf-8") as fh:
            json.dump({"orders": [o]}, fh, ensure_ascii=False)

    def test_nothing_is_ready_before_the_risk_check(self):
        code, text, _ = run(self.args("show"))
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", text)
        self.assertNotIn("Reply \"yes\"", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("not ready", err)

    def test_the_paper_flow_on_the_real_session(self):
        self.assertEqual(self.run_risk(), 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 0)
        self.assertIn("ORDER 1 of 1, PAPER (local journal, no broker call), Zerodha Kite (NSE)", text)
        for part in MM_PLAIN:
            self.assertIn("  " + part + "\n", text)
        self.assertIn("READY: trader-risk PASS", text)
        self.assertIn("PAPER: no Kite tool is called", text)
        self.assertIn('"tradingsymbol": "M&M"', text)
        self.assertNotIn('"plan"', text)
        self.assertNotIn('"why"', text)
        self.assertNotIn("Allow once", text)

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "sure"))
        self.assertEqual(code, 1)
        self.assertIn("Not recorded", text)
        self.assertFalse(os.path.exists(self.state))
        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "yes 23 M&M.NS"))
        self.assertEqual(code, 0)
        self.assertIn("PAPER account: do NOT call any Kite tool", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("APPROVED", err)

        code, text, _ = run(self.paper("--index", "1"))
        self.assertEqual(code, 0, text)
        self.assertIn("PAPER fill: BUY 23 M&M.NS at ₹3,405.00", text)
        self.assertIn("Armed: stop ₹3,378.10 (limit ₹3,369.60), target ₹3,458.80, flat by 15:05 IST", text)
        code, text, _ = run(self.paper(now="2026-11-19 09:50"))
        self.assertIn("M&M.NS: open, last ₹3,446.60 at 09:50 IST (fixture)", text)
        code, text, _ = run(self.paper(now="2026-11-19 10:05"))
        self.assertIn("M&M.NS target: sold 23 at ₹3,458.80 (09:55 IST). P&L ₹1,237.40 before charges, ₹1,162.29 "
                      "after ₹75.11 charges.", text)
        pf = self.doc(self.pf)
        self.assertEqual((pf["cash"], pf["positions"], pf["currency"], pf["charges_paid"]), (101162.29, [], "INR", 75.11))
        st = self.doc(self.state)
        self.assertEqual([r["status"] for r in st["orders"]], ["approved", "placed", "filled", "filled"])
        appr, plc = st["orders"][0], st["orders"][1]
        self.assertEqual((appr["reply"], appr["kind"], appr["max_loss"], appr["max_loss_net"], appr["date"]),
                         ("yes 23 M&M.NS", "entry", 894.7, 968.74, TODAY))
        self.assertEqual(appr["at"], "2026-11-19T09:36:00+05:30")
        self.assertEqual((plc["broker_order_id"], plc["paper"], plc["tag"], plc["product"]), ("P1", True, "tr26111901e", "MIS"))
        self.assertEqual(st["orders"][3]["exit_reason"], "target")
        journal = self.doc(self.journal)
        self.assertEqual(journal["trades"][0]["state"], "closed")
        self.assertEqual(journal["trades"][0]["pnl_net"], 1162.29)
        self.assertEqual([o["status"] for o in journal["orders"]], ["COMPLETE", "CANCELLED"])

        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-19 10:05"))
        self.assertIn("DONE: placed", text)
        code, text, _ = run(["log", "--state", self.state, "--now", "2026-11-19 10:05"])
        self.assertIn("1 placed today", text)
        self.assertIn("max loss ₹968.74", text)
        self.assertIn("[paper]", text)
        # trader-risk now counts it: a second M&M.NS buy today is a duplicate, and ₹968.74 is used
        res = check.check([mm()], {"budget": 100000}, state=st, now=check.parse_now("2026-11-19 10:30"))
        self.assertIn("already placed today", " ".join(res["results"][0]["reasons"]))
        self.assertEqual((res["today"]["entries_placed"], res["today"]["loss_at_risk"]), (1, 968.74))

    def test_paper_without_a_config_starts_from_the_plan_budget(self):
        # the pick -> budget -> risk -> broker chain with no trader/config.json: trader-risk counts the order's
        # plan.budget, so the paper account must start from it too (it used to stop with "no budget in the
        # config" AFTER recording the order as placed, so a retry said "already in the paper journal")
        os.remove(self.cfg)
        self.assertEqual(self.run_risk(), 0)
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes"))[0], 0)
        code, text, err = run(self.paper("--index", "1"))
        self.assertEqual(code, 0, text + err)
        self.assertIn("Paper account started with ₹1,00,000, the budget trader-budget sized this order with", text)
        self.assertIn("PAPER fill: BUY 23 M&M.NS at ₹3,405.00", text)
        self.assertEqual(self.doc(self.pf)["cash"], round(100000 - 23 * 3405.0, 2))

    def test_paper_with_no_budget_anywhere_fails_before_recording_anything(self):
        os.remove(self.cfg)
        o = mm()
        o["plan"] = dict(o["plan"], budget=None)
        self.write_order(o)
        with open(self.cfg, "w") as fh:                 # a budget for the risk check only
            json.dump({"budget": 100000}, fh)
        self.assertEqual(self.run_risk(), 0)
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes"))[0], 0)
        with open(self.cfg, "w") as fh:
            json.dump({}, fh)
        code, _, err = run(self.paper("--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("no budget in the config to start it from", err)
        self.assertEqual([r["status"] for r in self.doc(self.state)["orders"]], ["approved"])
        self.assertFalse(os.path.exists(self.pf))
        with open(self.cfg, "w") as fh:                 # fixed: the same yes still fills
            json.dump({"budget": 100000}, fh)
        code, text, err = run(self.paper("--index", "1"))
        self.assertEqual(code, 0, text + err)
        self.assertIn("PAPER fill: BUY 23 M&M.NS", text)

    def test_paper_stop_and_flat_by(self):
        self.run_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        run(self.paper("--index", "1"))
        code, text, _ = run(self.paper("--price", "3370", now="2026-11-19 10:00"))
        self.assertIn("M&M.NS stop: sold 23 at ₹3,370.00", text)
        self.assertIn("P&L -₹805 before charges", text)
        # a far target: nothing hits, so the trade is closed at the flat-by bar (15:00, ends 15:05)
        with open(PLAN_MM, encoding="utf-8") as fh:
            p = json.load(fh)
        p["target"] = 3600.0
        with open(CFG_PATH) as fh:
            c = json.load(fh)
        far = size.bracket_order(size.size_trade(p, c, today=TODAY), 2, TODAY)
        os.remove(self.journal)
        os.remove(self.state)
        os.remove(self.pf)
        self.write_order(far)
        self.run_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        run(self.paper("--index", "1"))
        code, text, _ = run(self.paper(now="2026-11-19 12:00"))
        self.assertIn("M&M.NS: open", text)
        code, text, _ = run(self.paper(now="2026-11-19 15:31"))
        self.assertIn("M&M.NS flat-by 15:05: sold 23 at ₹3,506.40 (15:05 IST)", text)

    def test_a_paper_flatten_closes_the_trade(self):
        self.run_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        run(self.paper("--index", "1"))
        code, text, _ = run(["flatten", "--symbol", "M&M.NS", "--orders", self.orders, "--state", self.state,
                             "--portfolio", self.pf, "--config", self.cfg, "--plan", self.none, "--prices", self.none,
                             "--now", "2026-11-19 09:52"])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.doc(self.orders)["orders"][0]["price"], 3429.3)     # 09:45 bar close 3,446.60 x 0.995, down
        self.assertEqual(self.run_risk(now="2026-11-19 09:52"), 0)
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes sell 23", now="2026-11-19 09:52"))[0], 0)
        code, text, _ = run(self.paper("--index", "1", now="2026-11-19 09:52"))
        self.assertIn("M&M.NS sold by your order: sold 23 at ₹3,446.60", text)
        journal = self.doc(self.journal)
        self.assertEqual(journal["trades"][0]["state"], "closed")
        self.assertIn("CANCELLED", [o["status"] for o in journal["orders"]])       # the armed stop goes with it
        self.assertEqual(self.doc(self.pf)["positions"], [])
        code, text, _ = run(self.paper(now="2026-11-19 10:05"))
        self.assertIn("No open paper trades", text)

    def test_a_paper_limit_rests_then_is_cancelled_at_14_30(self):
        with open(PLAN_MM, encoding="utf-8") as fh:
            p = json.load(fh)
        with open(CFG_PATH) as fh:
            c = json.load(fh)
        low = size.bracket_order(size.size_trade(p, c, limit=3400.0, today=TODAY), 1, TODAY)
        self.write_order(low)
        self.run_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        code, text, _ = run(self.paper("--index", "1"))
        self.assertIn("not filled yet: the last price ₹3,405.00 is above the limit ₹3,400.00", text)
        code, text, _ = run(self.paper(now="2026-11-19 11:00"))
        self.assertIn("the paper entry is still waiting", text)
        code, text, _ = run(self.paper(now="2026-11-19 14:31"))
        self.assertIn("did not fill by 14:30 IST: cancelled", text)
        self.assertFalse(os.path.exists(self.pf))

    def test_the_live_kite_flow(self):
        self.live()
        self.assertEqual(self.run_risk(), 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("ORDER 1 of 1, LIVE ACCOUNT, REAL MONEY, Zerodha Kite (NSE)", text)
        self.assertIn("Claude will call the Kite MCP tool `orders` (mcp__kite__orders) with exactly:", text)
        self.assertIn("Allow once places it", text)
        self.assertIn("that approval cannot be given in chat", text)
        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text[text.index("{"):text.index("}") + 1]), ENTRY_ARGS)
        self.assertIn("do NOT call the tool again", text)
        code, _, err = run(self.args("paper", "--index", "1") + ["--journal", self.journal])
        self.assertEqual(code, 1)
        self.assertIn("LIVE config", err)

        code, text, _ = run(self.args("result", "--index", "1", "--status", "approval_required", "--approval-id", "ab12"))
        self.assertEqual(code, 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("WAITING for your approval in Kite", text)
        code, text, _ = run(self.args("result", "--index", "1", "--status", "placed", "--broker-id", "251119000123456",
                                      "--filled-qty", "23", "--filled-price", "3405.20", "--portfolio", self.pf,
                                      now="2026-11-19 09:37"))
        self.assertEqual(code, 0)
        self.assertIn("ticket.py protect --symbol 'M&M.NS'", text)      # quoted: & is special in a shell
        pf = self.doc(self.pf)
        self.assertEqual((pf["cash"], pf["positions"][0]["ticker"], pf["positions"][0]["shares"],
                          pf["positions"][0]["product"]), (21680.4, "M&M.NS", 23, "MIS"))
        st = self.doc(self.state)
        self.assertEqual([r["status"] for r in st["orders"]], ["approved", "approval_required", "placed", "filled"])
        self.assertEqual((st["orders"][2]["broker_order_id"], st["orders"][2]["max_loss_net"]), ("251119000123456", 968.74))

        # the protective stop, right after the fill
        code, text, _ = run(["protect", "--symbol", "m&m", "--orders", self.orders, "--state", self.state,
                             "--config", self.cfg, "--portfolio", self.pf, "--now", "2026-11-19 09:37"])
        self.assertEqual(code, 0, text)
        stop = self.doc(self.orders)["orders"][0]
        self.assertEqual(ticket.tool_input(stop), {
            "mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": "M&M",
            "transaction_type": "SELL", "quantity": 23, "product": "MIS", "order_type": "SL", "price": 3369.6,
            "trigger_price": 3378.1, "validity": "DAY", "tag": "tr26111901s"})
        self.assertEqual(self.run_risk(now="2026-11-19 09:37"), 0)
        self.assertEqual(self.doc(self.risk)["results"][0]["kind"], "exit")
        run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-19 09:37"))
        run(self.args("result", "--index", "1", "--status", "placed", "--broker-id", "251119000123999",
                      now="2026-11-19 09:38"))

        # the target: modify that stop
        code, text, _ = run(["target", "--symbol", "M&M.NS", "--stop-order-id", "251119000123999", "--orders",
                             self.orders, "--state", self.state, "--portfolio", self.pf, "--config", self.cfg,
                             "--now", "2026-11-19 09:56"])
        self.assertEqual(code, 0, text)
        self.assertEqual(ticket.tool_input(self.doc(self.orders)["orders"][0]),
                         {"mode": "modify", "variety": "regular", "order_type": "LIMIT", "price": 3458.8,
                          "order_id": "251119000123999"})
        self.assertEqual(self.run_risk(now="2026-11-19 09:56"), 0)

        # the flat-by: modify the stop into a marketable limit (the 14:50 bar closed 3,500.50 x 0.995 = 3,482.90)
        code, text, _ = run(["flatten", "--symbol", "M&M.NS", "--stop-order-id", "251119000123999", "--orders",
                             self.orders, "--state", self.state, "--portfolio", self.pf, "--config", self.cfg,
                             "--plan", self.none, "--prices", self.none, "--now", "2026-11-19 14:55"])
        self.assertEqual(code, 0, text)
        self.assertIn("(flat by 15:05 IST)", text)
        o = self.doc(self.orders)["orders"][0]
        self.assertEqual(ticket.tool_input(o), {"mode": "modify", "variety": "regular", "order_type": "LIMIT",
                                                "price": 3482.9, "order_id": "251119000123999"})
        self.assertEqual(self.run_risk(now="2026-11-19 14:55"), 0)       # after the 14:30 entry cutoff: an exit

        # without an open stop: a fresh SELL LIMIT, tagged x
        code, text, _ = run(["flatten", "--symbol", "M&M.NS", "--orders", self.orders, "--state", self.state,
                             "--portfolio", self.pf, "--config", self.cfg, "--plan", self.none, "--price", "3501.40",
                             "--now", "2026-11-19 15:06"])
        self.assertIn("WARNING: it is already 15:06 IST, at or past the flat-by", text)
        o = self.doc(self.orders)["orders"][0]
        self.assertEqual(ticket.tool_input(o), {"mode": "place", "variety": "regular", "exchange": "NSE",
                                                "tradingsymbol": "M&M", "transaction_type": "SELL", "quantity": 23,
                                                "product": "MIS", "order_type": "LIMIT", "price": 3483.8,
                                                "validity": "DAY", "tag": "tr26111901x"})

    def test_result_in_paper_mode_and_paper_without_a_yes(self):
        self.run_risk()
        code, _, err = run(self.paper("--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded today", err)
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        code, _, err = run(self.args("result", "--index", "1", "--status", "placed"))
        self.assertEqual(code, 1)
        self.assertIn("PAPER account: nothing was sent to Kite", err)

    def test_cnc_protect_is_a_gtt_oco(self):
        self.live()
        shutil.copy(ORDERS_TCS, self.orders)
        with redirect_stdout(io.StringIO()):
            check.main(["--orders", self.orders, "--config", self.cfg, "--portfolio", self.pf, "--prices", self.none,
                        "--state", self.state, "--now", "2026-11-24 20:00", "--out", self.risk])
        run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-24 20:00"))
        code, text, _ = run(self.args("result", "--index", "1", "--status", "placed", "--broker-id", "251124000000777",
                                      now="2026-11-24 20:01"))
        self.assertEqual(code, 0)
        run(["fill", "--symbol", "TCS.NS", "--side", "buy", "--qty", "8", "--price", "2503.10", "--product", "CNC",
             "--date", "2026-11-24", "--portfolio", self.pf, "--config", self.cfg, "--state", self.state,
             "--now", "2026-11-24 20:02"])
        code, text, _ = run(["protect", "--symbol", "TCS.NS", "--price", "2505.00", "--orders", self.orders,
                             "--state", self.state, "--config", self.cfg, "--portfolio", self.pf,
                             "--now", "2026-11-24 20:03"])
        self.assertEqual(code, 0, text)
        self.assertIn("T+1", text)
        g = self.doc(self.orders)["orders"][0]
        tool, legacy, args = ticket.tool_call(g)
        self.assertEqual((tool, legacy), ("gtt", "place_gtt_order"))
        self.assertEqual(args, {"mode": "place", "exchange": "NSE", "tradingsymbol": "TCS", "transaction_type": "SELL",
                                "product": "CNC", "trigger_type": "two-leg", "last_price": 2505.0,
                                "lower_trigger_value": 2400.0, "lower_quantity": 8, "lower_limit_price": 2394.0,
                                "upper_trigger_value": 2655.0, "upper_quantity": 8, "upper_limit_price": 2649.6})
        code, _, err = run(["protect", "--symbol", "TCS.NS", "--price", "2402", "--orders", self.orders,
                            "--state", self.state, "--config", self.cfg, "--now", "2026-11-24 20:03"])
        self.assertEqual(code, 1)
        self.assertIn("Kite disables a GTT within 0.25%", err)

    def test_flatten_needs_shares_and_follows_the_session(self):
        code, _, err = run(["flatten", "--symbol", "M&M.NS", "--orders", self.orders, "--portfolio", self.pf,
                            "--state", self.state, "--price", "3500", "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("nothing to flatten", err)
        code, text, _ = run(["flatten", "--symbol", "bajaj-auto", "--qty", "8", "--price", "10600", "--orders",
                             self.orders, "--portfolio", self.none, "--plan", self.none, "--config", self.cfg,
                             "--state", self.state, "--now", "2026-12-08 15:05"])
        self.assertEqual(code, 0)
        self.assertIn("(flat by 15:15 IST)", text)
        o = self.doc(self.orders)["orders"][0]
        self.assertEqual((o["symbol"], o["tradingsymbol"], o["price"]), ("BAJAJ-AUTO.NS", "BAJAJ-AUTO", 10547.0))
        self.assertEqual(run(["flatten", "--symbol", "M&M.NS", "--qty", "0", "--orders", self.orders])[0], 1)
        self.assertEqual(run(["flatten", "--symbol", "RELIANCE.BO", "--qty", "1", "--orders", self.orders])[0], 1)

    def test_an_edited_flat_by_is_not_ready_and_never_shown_later_than_the_session(self):
        self.assertEqual(self.run_risk(), 0)
        doc = self.doc(self.orders)
        doc["orders"][0]["flat_by"] = "15:29"
        doc["orders"][0]["plan"]["flat_by"] = "15:29"
        with open(self.orders, "w") as fh:
            json.dump(doc, fh)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("was not in the last risk check", text)
        self.assertIn("flat by 15:05 IST: whatever is still open is sold before then", text)
        self.assertNotIn("15:29", text)
        self.assertEqual(self.run_risk(), 1)          # and trader-risk, seeing it now, blocks it
        self.assertIn("the order's flat_by 15:29 is later than 15:15", json.dumps(self.doc(self.risk), ensure_ascii=False))

    def test_a_pass_runs_out_with_the_entry(self):
        doc = self.doc(self.orders)
        doc["orders"][0]["plan"]["valid_until"] = "2026-11-19T09:45:00+05:30"
        with open(self.orders, "w") as fh:
            json.dump(doc, fh)
        self.assertEqual(self.run_risk(), 0)
        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-19 09:44"))
        self.assertIn("READY: trader-risk PASS", text)
        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-19 09:50"))
        self.assertEqual(code, 1)
        self.assertIn("NOT READY: the plan's entry idea expired at 09:45 IST (valid_until)", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-19 09:50"))
        self.assertEqual(code, 1)
        self.assertIn("expired at 09:45", err)
        # a yes before the expiry, then the paper fill after it: refused too
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-19 09:44"))[0], 0)
        code, _, err = run(self.paper("--index", "1", now="2026-11-19 09:50"))
        self.assertEqual(code, 1)
        self.assertIn("cannot go in now", err)

    def test_an_intraday_pass_does_not_outlive_the_entry_window(self):
        self.assertEqual(self.run_risk(), 0)
        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-19 14:31"))
        self.assertIn("NOT READY: no new intraday entries from 14:30 IST (it is 14:31)", text)

    def test_a_paper_amo_fills_in_its_own_session(self):
        """M&M.NS swing (bull flag): buy above ₹3,430.00 as an AMO on Mon 16-Nov at 20:00. It must rest until the
        17-Nov session (it traded ₹3,430 at 14:05), not be cancelled at the first check."""
        os.environ["NSETRADER_FIXTURES"] = MARKET
        try:
            with open(CFG_PATH) as fh:
                c = json.load(fh)
            c.update(budget=500000, max_loss_per_trade=30000, max_order=500000, max_daily_loss=60000)
            with open(self.cfg, "w") as fh:
                json.dump(c, fh)
            p = {"symbol": "M&M.NS", "side": "buy", "date": "2026-11-17", "entry": 3430.0, "stop": 3292.7,
                 "target": 3635.9, "entry_type": "stop", "product": "CNC", "interval": "1d", "mode": "swing",
                 "valid_until": "2026-11-18", "hold_until": "2026-11-23", "setup": "bull_flag"}
            s = size.size_trade(p, c, today="2026-11-16", amo=True, now=ticket.parse_now("2026-11-16 20:00"))
            self.write_order(size.bracket_order(s, 1, "2026-11-16"))
            self.assertEqual(self.run_risk(now="2026-11-16 20:00"), 0)
            self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-16 20:00"))[0], 0)
            # the next morning, before 08:58, is still the AMO's window: the evening's yes counts
            code, text, _ = run(self.paper("--index", "1", now="2026-11-17 07:00"))
            self.assertEqual(code, 0, text)
            self.assertIn("an AMO: Kite sends it to NSE at 09:15 IST on 2026-11-17", text)
            code, _, err = run(self.paper("--index", "1", now="2026-11-17 07:05"))
            self.assertEqual(code, 1)
            self.assertIn("already in the paper journal", err)
            code, text, _ = run(self.paper(now="2026-11-17 10:00"))
            self.assertIn("M&M.NS: the paper entry is still waiting", text)
            self.assertNotIn("cancelled", text)
            code, text, _ = run(self.paper(now="2026-11-17 14:10"))
            self.assertIn("M&M.NS: PAPER fill BUY 131 at ₹3,430.00 (14:05 IST)", text)
            j = self.doc(self.journal)
            self.assertEqual((j["trades"][0]["state"], j["trades"][0]["session"]), ("open", "2026-11-17"))
            self.assertEqual([o["status"] for o in j["orders"]], ["COMPLETE", "TRIGGER PENDING"])
        finally:
            os.environ["NSETRADER_FIXTURES"] = BARS

    def test_a_paper_amo_rests_from_the_evening_and_is_cancelled_after_its_session(self):
        os.environ["NSETRADER_FIXTURES"] = MARKET
        try:
            with open(CFG_PATH) as fh:
                c = json.load(fh)
            c.update(budget=500000, max_loss_per_trade=30000, max_order=500000, max_daily_loss=60000)
            with open(self.cfg, "w") as fh:
                json.dump(c, fh)
            p = {"symbol": "M&M.NS", "side": "buy", "date": "2026-11-17", "entry": 3600.0, "stop": 3460.0,
                 "target": 3820.0, "entry_type": "stop", "product": "CNC", "interval": "1d", "mode": "swing",
                 "valid_until": "2026-11-18", "hold_until": "2026-11-23", "setup": "bull_flag"}
            s = size.size_trade(p, c, today="2026-11-16", amo=True, now=ticket.parse_now("2026-11-16 20:00"))
            self.write_order(size.bracket_order(s, 1, "2026-11-16"))
            self.assertEqual(self.run_risk(now="2026-11-16 20:00"), 0)
            run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-16 20:00"))
            code, text, _ = run(self.paper("--index", "1", now="2026-11-16 20:01"))
            self.assertIn("not filled yet: an AMO", text)
            self.assertFalse(os.path.exists(self.pf))            # nothing bought on the evening
            code, text, _ = run(self.paper(now="2026-11-16 21:00"))
            self.assertIn("the paper AMO is queued for the 2026-11-17 session", text)
            code, text, _ = run(self.paper(now="2026-11-17 15:31"))
            self.assertIn("did not fill by 15:30 IST: cancelled (a DAY order)", text)
            # an AMO cannot be placed in market hours
            for f in (self.state, self.journal):
                os.remove(f)
            self.write_order(size.bracket_order(s, 2, "2026-11-16"))
            self.run_risk(now="2026-11-16 20:00")
            run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-16 20:00"))
            code, _, err = run(self.paper("--index", "1", now="2026-11-17 10:00"))
            self.assertEqual(code, 1)
            self.assertIn("Kite takes AMOs from 16:00 to 08:58 IST", err)
        finally:
            os.environ["NSETRADER_FIXTURES"] = BARS

    def test_an_edited_order_is_not_ready(self):
        self.run_risk()
        doc = self.doc(self.orders)
        doc["orders"][0]["qty"] = "24"
        doc["orders"][0]["quantity"] = 24
        with open(self.orders, "w") as fh:
            json.dump(doc, fh)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("was not in the last risk check", text)

    def test_yesterdays_check_does_not_count(self):
        self.run_risk(now="2026-11-18 10:00")
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("not today", text)

    def test_blocked_orders_are_never_ready(self):
        self.assertEqual(self.run_risk(now="2026-11-19 09:29"), 1)
        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-19 09:29"))
        self.assertIn("BLOCKED by trader-risk: window: no new intraday entries before 09:30 IST", text)
        code, _, _ = run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-19 09:29"))
        self.assertEqual(code, 1)
        self.assertEqual(self.run_risk(now="2026-11-24 10:00"), 1)
        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-24 10:00"))
        self.assertIn("NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev", text)

    def test_result_needs_an_approval_and_decline_is_logged(self):
        self.run_risk()
        code, _, err = run(self.args("result", "--index", "1", "--status", "failed"))
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded", err)
        code, text, _ = run(self.args("decline", "--index", "1", "--reply", "no thanks"))
        self.assertEqual(code, 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("DONE: declined", text)

    def test_fill_sell_relieves_the_oldest_lot(self):
        pf = {"cash": 0, "positions": [{"ticker": "M&M.NS", "shares": 3, "lots": [
            {"id": "M&M.NS-1", "date": "2025-01-02", "shares": 2, "cost": 6000.0},
            {"id": "M&M.NS-2", "date": "2026-01-02", "shares": 1, "cost": 3300.0}]}]}
        with open(self.pf, "w") as fh:
            json.dump(pf, fh)
        code, text, _ = run(["fill", "--symbol", "m&m", "--side", "sell", "--qty", "2", "--price", "3400",
                             "--date", TODAY, "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(code, 0)
        self.assertIn("cancel or delete it now", text)
        pf = self.doc(self.pf)
        self.assertEqual(pf["cash"], 6800.0)
        lots = pf["positions"][0]["lots"]
        self.assertEqual([l["id"] for l in lots], ["M&M.NS-2"])
        self.assertEqual(self.doc(self.state)["orders"][-1]["symbol"], "M&M.NS")
        code, _, err = run(["fill", "--symbol", "M&M.NS", "--side", "sell", "--qty", "0.5", "--price", "3400",
                            "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(code, 1)
        self.assertIn("NSE shares are whole", err)
        code, _, err = run(["fill", "--symbol", "M&M.NS", "--side", "sell", "--qty", "5", "--price", "3400",
                            "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)

    def test_a_bajaj_auto_paper_round_trip_keeps_the_symbol(self):
        shutil.copy(ORDERS_BJ, self.orders)
        self.assertEqual(self.run_risk(now="2026-11-19 09:41"), 0)
        run(self.args("approve", "--index", "1", "--reply", "yes BAJAJ-AUTO.NS", now="2026-11-19 09:41"))
        code, text, _ = run(self.paper("--index", "1", now="2026-11-19 09:41"))
        self.assertIn("PAPER fill: BUY 8 BAJAJ-AUTO.NS at ₹10,545.00", text)
        self.assertEqual(self.doc(self.pf)["positions"][0]["ticker"], "BAJAJ-AUTO.NS")
        code, text, _ = run(self.paper(now="2026-11-19 15:31"))
        self.assertRegex(text, r"BAJAJ-AUTO\.NS (target|stop|flat-by 15:05): sold 8 at ₹")


if __name__ == "__main__":
    unittest.main()
