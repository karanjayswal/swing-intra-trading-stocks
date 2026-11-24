"""trader-risk (NSE) tests. Offline, clock pinned with --now / $NSETRADER_NOW.

Fixtures (tests/fixtures/skills/, README.md there has the capture commands):
  trader-budget/plan-mm.json          trader-exit's plan for M&M.NS on Thu 2026-11-19 (real Moneycontrol 5-minute
                                      bars: opening range 3,354.80-3,401.40, the 09:30 bar closed 3,405.00)
  trader-risk/orders-mm.json          what trader-budget writes from it with config.example.json (23 shares, MIS)
  trader-risk/orders-bajaj-auto.json  BAJAJ-AUTO.NS the same day (the Rs 1 tick), 8 shares
  trader-risk/orders-tcs-amo.json     a TCS.NS CNC swing entry queued as an AMO on the 24-Nov holiday evening
  trader-risk/prices-mm-0956.json     trader-alerts' prices.json with the 09:55 M&M.NS price (3,452.00)
  trader-broker/M&M.NS_5m.json.gz ... the 2026-11-19 session (for --quote through nsetrader.data)
  trader-budget/tick_sizes_nse.json, charges_zerodha.json: pinned copies of the NSE tick table and the
  Zerodha/NSE charges so the numbers here do not move when the bundled files are refreshed.

Sessions before 2026-12-07 have the 15:05 flat-by (closing-auction rule); the 15:15 boundary is tested on
Tue 2026-12-08.
"""

import copy
import datetime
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
MM_PATH = os.path.join(FIX, "trader-risk", "orders-mm.json")
BJ_PATH = os.path.join(FIX, "trader-risk", "orders-bajaj-auto.json")
TCS_PATH = os.path.join(FIX, "trader-risk", "orders-tcs-amo.json")
PRICES_PATH = os.path.join(FIX, "trader-risk", "prices-mm-0956.json")
BARS = os.path.join(FIX, "trader-broker")
TICKS = os.path.join(FIX, "trader-budget", "tick_sizes_nse.json")
CHARGES = os.path.join(FIX, "trader-budget", "charges_zerodha.json")


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("nse_skill_%s_%s" % (folder.replace("-", "_"), name),
                                                  os.path.join(SKILLS, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check = _load("trader-risk", "check")
ticket = _load("trader-broker", "ticket")
market, costs = check.market, check.costs

NOW = "2026-11-19 09:36"
TODAY = "2026-11-19"
ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved = {}
_cache = None


def setUpModule():
    global _cache
    for k in ENV_KEYS:
        _saved[k] = os.environ.pop(k, None)
    _cache = tempfile.mkdtemp(prefix="nse-risk-cache-")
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


def at(text):
    return check.parse_now(text)


def cfg(**over):
    with open(CFG_PATH) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def first(path, **over):
    with open(path, encoding="utf-8") as fh:
        o = json.load(fh)["orders"][0]
    o.update(over)
    return o


def mm(**over):
    return first(MM_PATH, **over)


def tcs(**over):
    return first(TCS_PATH, **over)


def resize(o, n):
    """The same order for n shares (every quantity field and leg)."""
    o = copy.deepcopy(o)
    o["qty"], o["quantity"] = str(n), n
    for leg in o.get("legs") or []:
        a = leg["args"]
        for k in ("quantity", "lower_quantity", "upper_quantity"):
            if k in a:
                a[k] = n
    return o


def regular(o):
    """A CNC order as a regular (not AMO) order."""
    o = copy.deepcopy(o)
    o["variety"] = "regular"
    o["legs"][0]["args"]["variety"] = "regular"
    return o


def bracket(sym, qty, entry, stop, target, product="MIS"):
    """A minimal valid Kite bracket (LIMIT entry, SL stop leg) like trader-budget's, prices on the tick."""
    code = check.symbols.nse_code(sym)
    sl = market.round_to_tick(stop * 0.9975, "down")
    entry_args = {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": code,
                  "transaction_type": "BUY", "quantity": qty, "product": product, "order_type": "LIMIT",
                  "price": entry, "validity": "DAY"}
    o = {"symbol": sym, "side": "buy", "qty": str(qty), "type": "limit", "time_in_force": "day",
         "limit_price": "%.2f" % entry, "order_class": "bracket", "take_profit_limit_price": "%.2f" % target,
         "stop_loss_stop_price": "%.2f" % stop, "stop_loss_limit_price": "%.2f" % sl}
    o.update({k: v for k, v in entry_args.items()})
    o["legs"] = [{"role": "entry", "when": "now", "tool": "orders", "args": entry_args},
                 {"role": "stop", "when": "after_entry_fill", "tool": "orders",
                  "args": {"mode": "place", "variety": "regular", "exchange": "NSE", "tradingsymbol": code,
                           "transaction_type": "SELL", "quantity": qty, "product": product, "order_type": "SL",
                           "trigger_price": stop, "price": sl, "validity": "DAY"}}]
    o["plan"] = {"entry": entry, "stop": stop, "target": target}
    return o


def sell(sym, qty, px, product="MIS", **over):
    o = {"symbol": sym, "side": "sell", "qty": str(qty), "type": "limit", "time_in_force": "day",
         "limit_price": "%.2f" % px, "variety": "regular", "exchange": "NSE",
         "tradingsymbol": check.symbols.nse_code(sym), "transaction_type": "SELL", "quantity": qty,
         "product": product, "order_type": "LIMIT", "price": px, "validity": "DAY"}
    o.update(over)
    return o


def placed(sym, side="buy", day=TODAY, loss=968.74, kind=None, status="placed"):
    r = {"symbol": sym, "side": side, "status": status, "date": day, "at": day + "T09:40:00+05:30"}
    if loss is not None:
        r["max_loss_net"] = loss
        r["max_loss"] = round(loss - 70, 2)
    if kind:
        r["kind"] = kind
    return r


def verdicts(res):
    return [r["verdict"] for r in res["results"]]


def reasons(res, i=0):
    return " | ".join(res["results"][i]["reasons"])


def warnings(res, i=0):
    return " | ".join(res["results"][i]["warnings"])


def one(order, now=NOW, **over):
    return check.check([order], cfg(**over), now=at(now))


class TheExample(unittest.TestCase):
    """M&M.NS on Thu 2026-11-19: 23 shares, entry limit 3,408.50, stop 3,378.10 (limit 3,369.60), target 3,458.80."""

    def test_the_mm_order_passes_every_check(self):
        res = one(mm())
        r = res["results"][0]
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertEqual(r["reasons"], [])
        self.assertEqual(r["warnings"], [])
        self.assertEqual((r["symbol"], r["tradingsymbol"], r["exchange"], r["product"], r["kind"]),
                         ("M&M.NS", "M&M", "NSE", "MIS", "entry"))
        self.assertEqual((r["entry_ref"], r["entry_ref_from"], r["entry_expected"]), (3408.5, "limit", 3405.0))
        self.assertEqual((r["stop"], r["stop_limit"], r["target"]), (3378.1, 3369.6, 3458.8))
        self.assertEqual((r["risk_per_share"], r["max_loss"], r["charges_at_stop"], r["max_loss_net"]),
                         (38.9, 894.7, 74.04, 968.74))
        self.assertEqual(r["reward_risk"], 2.0)
        self.assertEqual((r["value"], r["value_usd"]), (78395.5, 78395.5))
        self.assertEqual(res["cash_after"], 21604.5)
        self.assertEqual((res["date"], res["now_ist"], res["currency"]), (TODAY, NOW, "INR"))
        self.assertEqual(res["limits"], {"max_loss_per_trade": 1000.0, "max_daily_loss": 3000.0, "max_trades_per_day": 3})
        self.assertIs(res["paper"], True)
        self.assertIn("not investment advice", res["disclaimer"])
        self.assertIn("flat by 15:05 IST today", " ".join(r["info"]))

    def test_the_charges_are_nsetrader_costs(self):
        c = costs.charges(23 * 3408.5, 23 * 3369.6, "MIS")["total"]
        self.assertEqual(c, 74.04)

    def test_24_shares_is_blocked_by_the_max_loss_only(self):
        res = one(resize(mm(), 24))
        self.assertEqual(verdicts(res), ["BLOCK"])
        self.assertEqual(res["results"][0]["reasons"],
                         ["loss: 24 shares x ₹38.90 risk a share = ₹933.60 at the stop, plus ₹75.28 charges = "
                          "₹1,008.88, over your ₹1,000 max loss per trade"])

    def test_bajaj_auto_on_the_rupee_tick(self):
        res = one(first(BJ_PATH), now="2026-11-19 09:41")
        r = res["results"][0]
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertEqual((r["symbol"], r["tradingsymbol"], r["entry_ref"], r["stop"], r["stop_limit"]),
                         ("BAJAJ-AUTO.NS", "BAJAJ-AUTO", 10556.0, 10486.0, 10459.0))
        self.assertEqual((r["risk_per_share"], r["max_loss_net"]), (97.0, 853.49))

    def test_fingerprint_is_shared_with_the_broker(self):
        o = mm()
        self.assertEqual(check.fingerprint(o), ticket.fingerprint(o))
        notes = copy.deepcopy(o)
        notes["why"] = "anything"
        notes["plan"].update(setup="x", risk_budget=1.0, max_loss_net=1.0, entry_time="10:00")
        self.assertEqual(check.fingerprint(notes), check.fingerprint(o))
        self.assertNotEqual(check.fingerprint(resize(o, 24)), check.fingerprint(o))
        moved = copy.deepcopy(o)
        moved["legs"][1]["args"]["trigger_price"] = 3370.0
        self.assertNotEqual(check.fingerprint(moved), check.fingerprint(o))
        # what trader-risk reads besides the Kite fields: the flat-by, the style and the plan's levels and dates
        for key, val in (("flat_by", "15:29"), ("style", "swing")):
            self.assertNotEqual(check.fingerprint(dict(o, **{key: val})), check.fingerprint(o), key)
        for key, val in (("flat_by", "15:29"), ("date", "2026-11-20"), ("valid_until", "2026-11-19T15:00:00+05:30"),
                         ("entry", 3300.0), ("stop", 3300.0), ("provisional", True), ("budget", 1.0)):
            edited = copy.deepcopy(o)
            edited["plan"][key] = val
            self.assertNotEqual(check.fingerprint(edited), check.fingerprint(o), key)
            self.assertEqual(check.fingerprint(edited), ticket.fingerprint(edited), key)
        self.assertEqual(check.FINGERPRINT_FIELDS, ticket.FINGERPRINT_FIELDS)
        self.assertEqual(check.PLAN_FINGERPRINT_KEYS, ticket.PLAN_FINGERPRINT_KEYS)
        self.assertEqual(len(check.fingerprint(o)), 16)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "state", "risk.json")
            none = os.path.join(d, "none")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = check.main(["--orders", MM_PATH, "--config", CFG_PATH, "--portfolio", none,
                                   "--prices", none, "--state", none, "--now", NOW, "--out", out])
            text = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("PASS  #1 buy M&M.NS 23 shares, entry (MIS intraday)", text)
            self.assertIn("entry ₹3,408.50 (the limit price), expected ₹3,405.00 (the plan's entry), stop ₹3,378.10 "
                          "(limit ₹3,369.60), target ₹3,458.80: risk ₹38.90 a share to the stop's limit", text)
            self.assertIn("max loss ₹894.70 + ₹74.04 charges = ₹968.74 (limit ₹1,000), reward:risk 2.00 (min 1), worst "
                          "case 1.29 (the limit to the target vs to the stop's limit)", text)
            self.assertIn("1 passed, 0 blocked at Thu 2026-11-19 09:36 IST", text)
            self.assertIn("Cash after the passed orders: ₹21,604.50 (paper account)", text)
            self.assertIn("not investment advice", text)
            with open(out, encoding="utf-8") as fh:
                rec = json.load(fh)
            self.assertEqual(rec["date"], TODAY)
            self.assertEqual(rec["checked_at"], "2026-11-19T09:36:00+05:30")
            self.assertEqual(rec["results"][0]["kind"], "entry")
            self.assertEqual(rec["results"][0]["fingerprint"], check.fingerprint(mm()))

    def test_nsetrader_now_pins_the_clock(self):
        os.environ["NSETRADER_NOW"] = "2026-11-19 09:29"
        try:
            res = check.check([mm()], cfg())
        finally:
            os.environ.pop("NSETRADER_NOW", None)
        self.assertIn("no new intraday entries before 09:30 IST (it is 09:29)", reasons(res))


class Window(unittest.TestCase):
    def test_intraday_boundaries_on_a_15_05_day(self):
        cases = [("09:14", "window: the market is closed (Thu 2026-11-19 09:14 IST; the NSE session is 09:15 to 15:30)"),
                 ("09:15", "window: no new intraday entries before 09:30 IST (it is 09:15) (the 09:15-09:30 opening "
                           "range is still forming)"),
                 ("09:29", "window: no new intraday entries before 09:30 IST (it is 09:29)"),
                 ("14:30", "window: no new intraday entries from 14:30 IST (it is 14:30)"),
                 ("15:05", "window: it is 15:05, at or after today's flat-by 15:05 IST"),
                 ("15:15", "window: continuous trading in M&M.NS ends at 15:15 IST today"),
                 ("15:30", "window: the market is closed (Thu 2026-11-19 15:30 IST")]
        for t, want in cases:
            res = one(mm(), now="2026-11-19 " + t)
            self.assertEqual(verdicts(res), ["BLOCK"], t)
            self.assertIn(want, reasons(res), t)
        for t in ("09:30", "12:00", "14:29"):
            self.assertEqual(verdicts(one(mm(), now="2026-11-19 " + t)), ["PASS"], t)

    def test_the_15_15_flat_by_after_the_closing_auction_change(self):
        o = mm(flat_by=None)
        o["plan"] = dict(o["plan"], flat_by=None, date="2026-12-08")
        self.assertEqual(market.flat_by(datetime.date(2026, 12, 8)), datetime.time(15, 15))
        res = one(o, now="2026-12-08 14:30")
        self.assertIn("no new intraday entries from 14:30 IST", reasons(res))
        self.assertEqual(verdicts(one(o, now="2026-12-08 15:14", no_entries_after=None)), ["PASS"])
        res = one(o, now="2026-12-08 15:15", no_entries_after=None)
        self.assertIn("at or after today's flat-by 15:15 IST", reasons(res))
        self.assertNotIn("continuous trading", reasons(res))
        res = one(o, now="2026-12-08 15:15", no_entries_after=None, flat_by="15:10")
        self.assertIn("flat-by 15:10 IST", reasons(res))

    def test_nse_holidays_and_weekends_are_closed(self):
        res = one(mm(), now="2026-11-24 10:15")
        self.assertIn("window: NSE is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev, "
                      "Tue 2026-11-24 10:15 IST)", reasons(res))
        res = one(mm(), now="2026-01-15 10:00")
        self.assertIn("NSE holiday: Municipal Corporation Election - Maharashtra", reasons(res))
        res = one(mm(), now="2026-11-21 10:00")
        self.assertIn("NSE is closed today (weekend, Sat 2026-11-21", reasons(res))
        res = one(mm(), now="2026-11-08 18:00")
        self.assertIn("Muhurat", reasons(res))

    def test_a_year_without_the_nse_list_warns(self):
        o = mm(flat_by="15:05")
        o["plan"] = dict(o["plan"], date="2027-03-02")
        res = one(o, now="2027-03-02 10:00")
        self.assertEqual(verdicts(res), ["PASS"], reasons(res))
        self.assertIn("NSE has not published the 2027 holiday list yet", warnings(res))

    def test_the_window_can_be_switched_off_but_the_market_must_be_open(self):
        res = one(mm(), now="2026-11-19 09:16", no_entries_before=None, no_entries_after=None)
        self.assertEqual(verdicts(res), ["PASS"])
        res = one(mm(), now="2026-11-24 10:15", no_entries_before=None, no_entries_after=None)
        self.assertIn("NSE is closed today", reasons(res))
        with self.assertRaises(check.RiskError):
            one(mm(), no_entries_before="9.30am")

    def test_a_flat_by_later_than_15_15_is_blocked(self):
        res = one(mm(), flat_by="15:30")
        self.assertIn("flat-by: your config's flat_by 15:30 is later than 15:15 IST", reasons(res))
        res = one(mm(flat_by="15:20"))
        self.assertIn("the order's flat_by 15:20 is later than 15:15", reasons(res))

    def test_the_clock_is_ist_not_the_machine(self):
        t = at("2026-11-19 09:36")
        self.assertEqual(t.utcoffset(), datetime.timedelta(hours=5, minutes=30))
        self.assertEqual(at("2026-11-19T04:06:00Z"), t)
        self.assertEqual(at("2026-11-19T09:36:00+05:30"), t)
        res = check.check([mm()], cfg(), now=at("2026-11-19T03:59:00Z"))        # 09:29 IST
        self.assertIn("(it is 09:29)", reasons(res))


MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
BIG = dict(budget=500000, max_loss_per_trade=30000, max_order=500000, max_daily_loss=60000)


def tcs_mis(**plan):
    """The TCS.NS intraday order of Fri 2026-11-13 (trader-pick's 09:40 opening-range breakout, entry ₹2,441.70,
    stop ₹2,421.80, target ₹2,466.10, valid until 09:45) as trader-budget sizes it for ₹30,000: 184 shares,
    a marketable LIMIT at ₹2,444.20, the SL sell's limit ₹2,415.70."""
    o = bracket("TCS.NS", 184, 2444.2, 2421.8, 2466.1)
    o["plan"] = dict({"entry": 2441.7, "stop": 2421.8, "target": 2466.1, "date": "2026-11-13", "product": "MIS",
                      "valid_until": "2026-11-13T09:45:00+05:30", "flat_by": "15:05", "mode": "intraday"}, **plan)
    return o


class Stale(unittest.TestCase):
    """An entry is only good while its plan is: trader-budget refuses a stale plan, so trader-risk must too."""

    def test_yesterdays_intraday_order_is_blocked(self):
        res = one(mm(), now="2026-11-20 10:00")
        self.assertEqual(verdicts(res), ["BLOCK"])
        self.assertIn("stale: this intraday (MIS) order was planned for Thu 2026-11-19 and today is Fri 2026-11-20 "
                      "(IST)", reasons(res))
        self.assertIn("Make a new plan", reasons(res))
        # the weekend in between does not matter, and Monday is stale too
        self.assertIn("stale:", reasons(one(mm(), now="2026-11-23 10:00")))
        # no plan date: the orders file's created_at says which session it is for
        o = mm()
        o["plan"].pop("date")
        res = check.check([o], cfg(), now=at("2026-11-20 10:00"), created_at="2026-11-19T09:36:00+05:30")
        self.assertIn("this intraday (MIS) order was written on Thu 2026-11-19", reasons(res))
        self.assertEqual(verdicts(check.check([o], cfg(), now=at("2026-11-20 10:00"))), ["PASS"])

    def test_an_entry_idea_past_its_valid_until_is_blocked(self):
        o = mm()
        o["plan"]["valid_until"] = "2026-11-19T09:45:00+05:30"
        self.assertEqual(verdicts(one(o, now="2026-11-19 09:44")), ["PASS"])
        for t in ("09:45", "11:30"):
            res = one(o, now="2026-11-19 " + t)
            self.assertEqual(verdicts(res), ["BLOCK"], t)
            self.assertIn("expired: the plan's entry idea expired at 09:45 IST on Thu 2026-11-19 (valid_until) and it "
                          "is %s" % t, reasons(res))

    def test_a_swing_order_past_its_valid_until_or_hold_until_is_blocked(self):
        o = regular(tcs())               # planned for Wed 25-Nov, valid until Thu 26-Nov, held to Wed 9-Dec
        self.assertEqual((o["plan"]["valid_until"], o["plan"]["hold_until"]), ("2026-11-26", "2026-12-09"))
        self.assertEqual(verdicts(one(o, now="2026-11-26 10:00")), ["PASS"])
        for t, day in (("2026-11-27 10:00", "Fri 2026-11-27"), ("2026-12-15 10:00", "Tue 2026-12-15")):
            res = one(o, now=t)
            self.assertEqual(verdicts(res), ["BLOCK"], t)
            self.assertIn("expired: the swing plan's entry was valid until Thu 2026-11-26 and this order is for %s" % day,
                          reasons(res))
        # an AMO counts from the session it reaches NSE
        self.assertEqual(verdicts(one(tcs(), now="2026-11-25 20:00")), ["PASS"])
        res = one(tcs(), now="2026-11-26 20:00")
        self.assertIn("this order would reach NSE on Fri 2026-11-27", reasons(res))
        held = copy.deepcopy(o)
        held["plan"].update(valid_until="2026-12-31", hold_until="2026-11-30")
        res = one(held, now="2026-12-01 10:00")
        self.assertIn("expired: the swing plan's holding period ended on Mon 2026-11-30 (hold_until)", reasons(res))
        # no valid_until (a trader-exit plan sized as CNC): the plan's own date, as trader-budget reads it
        old = copy.deepcopy(o)
        old["plan"].pop("valid_until")
        self.assertIn("valid until Wed 2026-11-25", reasons(one(old, now="2026-11-26 10:00")))

    def test_a_provisional_next_session_plan_is_blocked(self):
        for flags in ({"provisional": True}, {"next_session_plan": True}):
            o = mm()
            o["plan"].update(flags)
            res = one(o, now="2026-11-19 10:00")
            self.assertEqual(verdicts(res), ["BLOCK"], flags)
            self.assertIn("provisional: the plan is a next-session plan whose levels wait for the 09:15-09:30 opening "
                          "range of Thu 2026-11-19", reasons(res))
        o = regular(tcs())
        o["plan"]["next_session_plan"] = True        # a swing plan made after the close is not provisional
        self.assertEqual(verdicts(one(o, now="2026-11-25 10:00")), ["PASS"])

    def test_exits_are_never_stale(self):
        pf = {"cash": 21604.5, "positions": [{"ticker": "M&M.NS", "shares": 23, "product": "MIS"}]}
        flat = sell("M&M.NS", 23, 3482.9, plan={"date": "2026-11-18", "provisional": True,
                                                 "valid_until": "2026-11-18T09:45:00+05:30"})
        res = check.check([flat], cfg(), portfolio=pf, prices={"M&M.NS": 3300.0}, now=at("2026-11-19 14:55"))
        self.assertEqual((verdicts(res), res["results"][0]["kind"]), (["PASS"], "exit"), reasons(res))


class PriceThroughTheLevels(unittest.TestCase):
    def test_the_13_nov_tcs_order_at_noon_is_stopped_out(self):
        """At 12:00 on 13-Nov TCS.NS was ₹2,415.40, under the stop (₹2,421.80) and its limit (₹2,415.70)."""
        os.environ["NSETRADER_FIXTURES"] = MARKET
        try:
            with tempfile.TemporaryDirectory() as d:
                none = os.path.join(d, "none")
                p = os.path.join(d, "orders.json")
                c = os.path.join(d, "config.json")
                with open(p, "w") as fh:
                    json.dump({"created_at": "2026-11-13T09:43:00+05:30",
                               "orders": [tcs_mis(valid_until="2026-11-13T14:30:00+05:30")]}, fh)
                with open(c, "w") as fh:
                    json.dump(cfg(**BIG), fh)
                base = ["--orders", p, "--config", c, "--portfolio", none, "--prices", none, "--state", none,
                        "--quote", "--no-write", "--json"]
                for now, want in (("2026-11-13 12:00", 1), ("2026-11-13 09:43", 0)):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        code = check.main(base + ["--now", now])
                    res = json.loads(buf.getvalue())
                    self.assertEqual(code, want, (now, reasons(res)))
                self.assertEqual(verdicts(res), ["PASS"])
                buf = io.StringIO()
                with redirect_stdout(buf):
                    check.main(base + ["--now", "2026-11-13 12:00"])
                res = json.loads(buf.getvalue())
                self.assertIn("stopped out: TCS.NS last ₹2,415.40 is at or below the stop ₹2,421.80: the setup has "
                              "failed", reasons(res))
                # the finding's own order, valid until 09:45: on Mon 16-Nov it is stale and stopped out (₹2,420.00)
                with open(p, "w") as fh:
                    json.dump({"orders": [tcs_mis()]}, fh)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(check.main(base + ["--now", "2026-11-16 10:00"]), 1)
                why = reasons(json.loads(buf.getvalue()))
                self.assertIn("stale: this intraday (MIS) order was planned for Fri 2026-11-13", why)
                self.assertIn("stopped out: TCS.NS last ₹2,420.00", why)
        finally:
            os.environ.pop("NSETRADER_FIXTURES", None)

    def test_a_price_at_the_target_means_the_move_happened(self):
        o = tcs_mis(valid_until="2026-11-13T14:30:00+05:30")
        res = check.check([o], cfg(**BIG), prices={"TCS.NS": 2466.1}, now=at("2026-11-13 10:00"))
        self.assertIn("target: TCS.NS last ₹2,466.10 is already at or above the target ₹2,466.10: the move has "
                      "happened", reasons(res))
        self.assertEqual(verdicts(check.check([o], cfg(**BIG), prices={"TCS.NS": 2440.0}, now=at("2026-11-13 10:00"))),
                         ["PASS"])

    def test_with_nse_shut_the_last_close_counts(self):
        """An AMO in the evening: the delayed quote is the last session's close."""
        last = at("2026-11-23 15:30")
        res = check.check([tcs()], cfg(), prices={"TCS.NS": 2390.0}, price_times={"TCS.NS": last},
                          now=at("2026-11-24 20:00"))
        self.assertIn("stopped out: TCS.NS last ₹2,390.00 is at or below the stop ₹2,400.00", reasons(res))
        old = at("2026-11-20 15:30")          # a price from an earlier session is not the latest
        res = check.check([tcs()], cfg(), prices={"TCS.NS": 2390.0}, price_times={"TCS.NS": old},
                          now=at("2026-11-24 20:00"))
        self.assertEqual(verdicts(res), ["PASS"], reasons(res))
        # while NSE is open only a fresh price counts
        res = check.check([mm()], cfg(), prices={"M&M.NS": 3300.0}, price_times={"M&M.NS": at("2026-11-19 09:00")},
                          now=at("2026-11-19 09:36"))
        self.assertEqual(verdicts(res), ["PASS"], reasons(res))


class Listing(unittest.TestCase):
    def test_a_symbol_not_listed_on_nse_is_blocked(self):
        for raw in ("AAPL", "AAPL.NS"):
            o = bracket("AAPL.NS", 10, 2444.2, 2421.8, 2490.0)
            o["symbol"] = raw
            res = one(o, now="2026-11-13 09:43")
            self.assertEqual(verdicts(res), ["BLOCK"], raw)
            self.assertIn("asset: AAPL is not in NSE's EQ-series equity list", reasons(res))
            self.assertIn("python3 -m nsetrader universe --name all --refresh", reasons(res))
        for sym in ("M&M.NS", "BAJAJ-AUTO.NS", "TCS.NS"):
            self.assertTrue(check.listed_on_nse(sym), sym)
        # getting out of something you hold is never blocked by it
        pf = {"cash": 0, "positions": [{"ticker": "AAPL.NS", "shares": 10, "product": "CNC"}]}
        res = check.check([sell("AAPL.NS", 10, 2400.0, product="CNC")], cfg(), portfolio=pf, now=at("2026-11-19 10:00"))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("exit, not blocked: asset: AAPL is not in NSE's EQ-series equity list", warnings(res))


class WorstCase(unittest.TestCase):
    def test_the_worst_case_reward_risk_is_printed_and_warned(self):
        res = check.check([tcs_mis()], cfg(**BIG), now=at("2026-11-13 09:43"))
        r = res["results"][0]
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertEqual((r["reward_risk"], r["reward_risk_worst"]), (1.23, 0.77))
        self.assertIn("reward:risk 1.23 (min 1), worst case 0.77 (the limit to the target vs to the stop's limit)",
                      " ".join(r["info"]))
        self.assertIn("worst case reward:risk 0.77 is under your minimum 1: filled at its limit ₹2,444.20 and stopped "
                      "at the stop's limit ₹2,415.70, the trade makes ₹21.90 a share at the target ₹2,466.10 and loses "
                      "₹28.50 at the stop", warnings(res))
        r = one(mm())["results"][0]
        self.assertEqual(r["reward_risk_worst"], 1.29)
        self.assertEqual(r["warnings"], [])


class NoConfig(unittest.TestCase):
    def test_the_budget_trader_budget_sized_with_is_used(self):
        res = check.check([mm()], {}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"], reasons(res))
        self.assertIn("budget: no budget in trader/config.json, so the ₹1,00,000 budget trader-budget sized the order "
                      "with (the plan's capital) is used", " ".join(res["warnings"]))
        self.assertEqual(res["limits"]["max_loss_per_trade"], 1000.0)
        o = mm()
        o["plan"].pop("budget")
        with self.assertRaises(check.RiskError):
            check.check([o], {}, now=at(NOW))


class Swing(unittest.TestCase):
    """TCS.NS CNC: buy above 2,502.00 (SL, limit 2,504.60), stop 2,400.00 (limit 2,394.00), target 2,655.00, 8 shares."""

    def test_the_amo_passes_in_kite_amo_hours_on_the_holiday_evening(self):
        res = one(tcs(), now="2026-11-24 20:00")
        r = res["results"][0]
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertEqual((r["product"], r["variety"], r["order_type"], r["entry_ref"], r["stop"], r["stop_limit"]),
                         ("CNC", "amo", "SL", 2504.6, 2400.0, 2394.0))
        self.assertEqual((r["max_loss"], r["max_loss_net"], r["reward_risk"]), (884.8, 943.6, 1.5))
        self.assertIn("AMO: it goes to the exchange at 09:00 (LIMIT) or 09:15 (SL) IST on Wed 2026-11-25", warnings(res))
        for t in ("2026-11-24 16:00", "2026-11-25 00:30", "2026-11-25 06:00", "2026-11-25 08:57"):
            self.assertEqual(verdicts(one(tcs(), now=t)), ["PASS"], t)

    def test_amo_hours(self):
        for t in ("2026-11-24 10:15", "2026-11-24 15:59", "2026-11-25 03:00", "2026-11-25 08:58"):
            res = one(tcs(), now=t)
            self.assertIn("Kite takes AMOs from 16:00 to 08:58 IST", reasons(res), t)
        res = one(tcs(), now="2026-11-25 10:00")
        self.assertIn("an AMO (after-market order) is for outside market hours", reasons(res))

    def test_a_regular_cnc_order_is_not_bound_by_the_intraday_window(self):
        o = regular(tcs())
        for t in ("09:15", "09:29", "14:30", "14:45", "15:14"):
            self.assertEqual(verdicts(one(o, now="2026-11-25 " + t)), ["PASS"], t)
        res = one(o, now="2026-11-25 15:20")
        self.assertIn("continuous trading in TCS.NS ends at 15:15 IST today", reasons(res))
        res = one(o, now="2026-11-24 20:00")
        self.assertIn("NSE is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev", reasons(res))
        self.assertIn("can be queued as an AMO", reasons(res))
        res = one(o, now="2026-11-25 09:10")
        self.assertIn("the market is closed", reasons(res))
        later = copy.deepcopy(o)
        later["plan"].update(date="2026-12-08", valid_until="2026-12-09", hold_until="2026-12-15")
        self.assertEqual(verdicts(one(later, now="2026-12-08 15:20")), ["PASS"])

    def test_gtt_rules(self):
        o = copy.deepcopy(tcs())
        o["legs"][1]["args"]["product"] = "MIS"
        self.assertIn("no GTT for MIS", reasons(one(o, now="2026-11-24 20:00")))
        o = copy.deepcopy(tcs())
        o["legs"][1]["args"]["lower_trigger_value"] = 2390.0
        self.assertIn("the GTT leg's lower_trigger_value 2390 differs", reasons(one(o, now="2026-11-24 20:00")))
        gtt = {"symbol": "TCS.NS", "side": "sell", "qty": "8", "type": "limit", "time_in_force": "gtc",
               "order_class": "oco", "take_profit_limit_price": "2655.00", "stop_loss_stop_price": "2400.00",
               "stop_loss_limit_price": "2394.00", "mode": "place", "exchange": "NSE", "tradingsymbol": "TCS",
               "transaction_type": "SELL", "product": "CNC", "trigger_type": "two-leg", "last_price": 2505.0,
               "lower_trigger_value": 2400.0, "lower_quantity": 8, "lower_limit_price": 2394.0,
               "upper_trigger_value": 2655.0, "upper_quantity": 8, "upper_limit_price": 2649.6, "tool": "gtt"}
        pf = {"cash": 80000, "positions": [{"ticker": "TCS.NS", "shares": 8, "product": "CNC",
                                             "lots": [{"date": "2026-11-25", "shares": 8, "cost": 20040.0}]}]}
        res = check.check([gtt], cfg(), portfolio=pf, now=at("2026-11-25 09:20"))
        self.assertEqual((verdicts(res), res["results"][0]["kind"]), (["PASS"], "exit"), reasons(res))
        res = check.check([dict(gtt, last_price=2404.0)], cfg(), portfolio=pf, now=at("2026-11-25 09:20"))
        self.assertIn("Kite disables a GTT within 0.25%", reasons(res))


class DayLimits(unittest.TestCase):
    def test_daily_loss_and_trades_per_day(self):
        two = {"orders": [placed("TCS.NS"), placed("INFY.NS")]}
        res = check.check([mm()], cfg(), state=two, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("today before this: 2 of 3 trades, ₹1,937.48 of ₹3,000 daily loss", res["results"][0]["info"][-2])
        three = {"orders": [placed("TCS.NS"), placed("INFY.NS"), placed("SBIN.NS")]}
        res = check.check([mm()], cfg(), state=three, now=at(NOW))
        why = reasons(res)
        self.assertIn("trades: 3 entries placed today", why)
        self.assertIn("daily loss: ₹2,906.22 already at risk today plus ₹968.74 for this one = ₹3,874.96, over your "
                      "₹3,000 daily loss limit", why)
        yesterday = {"orders": [placed(s, day="2026-11-18") for s in ("TCS.NS", "INFY.NS", "SBIN.NS")]}
        self.assertEqual(verdicts(check.check([mm()], cfg(), state=yesterday, now=at(NOW))), ["PASS"])

    def test_exits_and_declines_do_not_count_as_trades(self):
        st = {"orders": [placed("TCS.NS"), placed("TCS.NS", side="sell", kind="exit", loss=None),
                         placed("INFY.NS", status="declined"), placed("SBIN.NS", status="failed")]}
        res = check.check([mm()], cfg(), state=st, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertEqual(res["today"]["entries_placed"], 1)
        self.assertEqual(res["today"]["loss_at_risk"], 968.74)

    def test_the_batch_counts_toward_the_daily_limits(self):
        orders = [bracket(s, 10, 500.0, 480.0, 560.0) for s in ("SBIN.NS", "ITC.NS", "INFY.NS", "TCS.NS")]
        res = check.check(orders, cfg(max_loss_per_trade=1000, max_daily_loss=700), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS", "PASS", "BLOCK"])
        why = reasons(res, 3)
        self.assertIn("trades: 0 entries placed today plus 3 passed earlier", why)
        self.assertIn("daily loss:", why)

    def test_the_default_limits_follow_the_budget(self):
        c = {"budget": 200000}
        res = check.check([mm()], c, now=at(NOW))
        self.assertEqual(res["limits"]["max_loss_per_trade"], 2000.0)      # 1% of the budget
        self.assertEqual(res["limits"]["max_daily_loss"], 6000.0)          # 3 x the per-trade limit
        res = check.check([mm()], {"budget": 50000, "risk_pct": 1.5}, now=at(NOW))
        self.assertIn("over your ₹750 per-trade risk (1.5% of ₹50,000)", reasons(res))

    def test_the_daily_order_limit(self):
        st = {"orders": [placed("T%d.NS" % i, loss=10) for i in range(20)]}
        res = check.check([mm()], cfg(max_trades_per_day=0, max_daily_loss=0), state=st, now=at(NOW))
        self.assertIn("daily limit: 20 placed today", reasons(res))
        dup = {"orders": [placed("M&M.NS")]}
        res = check.check([mm()], cfg(), state=dup, now=at(NOW))
        self.assertIn("duplicate: a buy M&M.NS was already placed today", reasons(res))

    def test_no_pattern_day_trader_rule(self):
        res = check.check([mm()], cfg(pdt_guard=True), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("pdt_guard is a US (FINRA) rule; NSE has no pattern-day-trader rule", " ".join(res["warnings"]))
        self.assertIsNone(res["today"]["day_trades_5d"])

    def test_us_key_names_are_read_as_rupees(self):
        c = {"budget": 100000, "max_loss_per_trade_usd": 900}
        res = check.check([mm()], c, now=at(NOW))
        self.assertIn("over your ₹900 max loss per trade", reasons(res))
        self.assertIn("max_loss_per_trade_usd is the US pack's name", " ".join(res["warnings"]))

    def test_size_position_cash_and_margin(self):
        self.assertIn("over your ₹50,000 max order", reasons(one(mm(), max_order=50000)))
        self.assertIn("under your ₹1,00,000 minimum order", reasons(one(mm(), min_order=100000)))
        self.assertIn("position: M&M.NS would be ₹78,395.50", reasons(one(mm(), max_position_pct=50)))
        res = check.check([mm()], cfg(), portfolio={"cash": 50000, "positions": []}, now=at(NOW))
        self.assertIn("that would be margin or MIS leverage", reasons(res))
        res = check.check([mm()], cfg(), portfolio={"cash": 85000, "positions": []}, now=at(NOW))
        self.assertIn("under your 10% buffer", reasons(res))
        res = check.check([mm()], cfg(allow_margin=True, cash_buffer_pct=0), portfolio={"cash": 50000, "positions": []},
                          now=at(NOW))
        self.assertNotIn("margin", reasons(res))

    def test_a_stop_is_required_and_on_the_right_side(self):
        o = mm()
        for k in ("order_class", "take_profit_limit_price", "stop_loss_stop_price", "stop_loss_limit_price", "legs"):
            o.pop(k)
        o["plan"] = {"entry": 3405.0}
        self.assertIn("stop: no stop", reasons(one(o)))
        res = one(o, require_stop=False, min_reward_risk=0)
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("no stop", warnings(res))
        o["plan"] = {"entry": 3405.0, "stop": 3378.1, "target": 3458.8}
        res = one(o)
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("in the plan only", warnings(res))
        self.assertIn("must be below the entry ₹3,408.50", reasons(one(bracket("M&M.NS", 23, 3408.5, 3410.0, 3458.8))))

    def test_reward_risk(self):
        o = bracket("M&M.NS", 23, 3408.5, 3378.1, 3420.0)
        o["plan"]["entry"] = 3405.0
        self.assertIn("reward:risk: 0.56 (target ₹3,420.00, entry ₹3,405.00, stop ₹3,378.10) is under your minimum 1",
                      reasons(one(o)))
        self.assertEqual(verdicts(one(o, min_reward_risk=0.5)), ["PASS"])
        self.assertIn("target: the target ₹3,400.00 must be above", reasons(one(bracket("M&M.NS", 2, 3408.5, 3378.1,
                                                                                       3400.0))))


class KiteFormat(unittest.TestCase):
    def test_market_orders_need_market_protection(self):
        o = sell("M&M.NS", 23, 3400.0, order_type="MARKET", type="market", limit_price=None, price=None,
                 side="buy", transaction_type="BUY")
        o["plan"] = {"entry": 3405.0, "stop": 3378.1, "target": 3458.8}
        self.assertIn("a MARKET order through the Kite API needs market_protection", reasons(one(o)))
        res = one(dict(o, market_protection=-1))
        self.assertNotIn("market_protection", reasons(res))
        self.assertEqual(res["results"][0]["entry_ref_from"], "plan")

    def test_prices_must_be_on_the_nse_tick(self):
        self.assertIn("limit_price 3408.55 is not on the NSE tick (₹0.1 at that price)",
                      reasons(one(mm(limit_price="3408.55", price=3408.55))))
        o = copy.deepcopy(first(BJ_PATH))
        o["legs"][1]["args"]["price"] = 10459.5
        self.assertIn("the stop leg's price 10459.5 is not on the NSE tick (₹1 at that price)",
                      reasons(one(o, now="2026-11-19 09:41")))

    def test_both_views_must_agree(self):
        self.assertIn("qty '23' and quantity 24 disagree", reasons(one(mm(quantity=24))))
        self.assertIn("tradingsymbol 'MM' is not the NSE code of M&M.NS", reasons(one(mm(tradingsymbol="MM"))))
        self.assertIn("type 'limit' and order_type 'SL' disagree", reasons(one(mm(order_type="SL"))))
        self.assertIn("side 'buy' and transaction_type 'SELL' disagree", reasons(one(mm(transaction_type="SELL"))))
        self.assertIn("limit_price 3408.50 and price 3409.0 disagree", reasons(one(mm(price=3409.0))))
        o = copy.deepcopy(mm())
        o["legs"][1]["args"]["trigger_price"] = 3370.0
        self.assertIn("the stop leg's trigger 3370 differs from stop_loss_stop_price 3378.1", reasons(one(o)))
        o = copy.deepcopy(mm())
        o["legs"][1]["args"]["quantity"] = 30
        self.assertIn("the stop leg is for 30 shares, the entry for 23", reasons(one(o)))

    def test_whole_shares_no_notional_and_a_product(self):
        self.assertIn("NSE orders are whole shares", reasons(one(mm(qty="8.5", quantity=None))))
        self.assertIn("a rupee amount (notional) is not an NSE order", reasons(one(mm(notional="50000"))))
        o = mm()
        o.pop("product")
        o["plan"] = {k: v for k, v in o["plan"].items() if k != "product"}
        self.assertIn("no product: say MIS (intraday) or CNC (delivery)", reasons(one(o)))

    def test_varieties_and_order_kinds_this_pack_does_not_use(self):
        self.assertIn("variety 'co' is a cover order", reasons(one(mm(variety="co"))))
        self.assertIn("variety 'iceberg'", reasons(one(mm(variety="iceberg"))))
        self.assertIn("autoslice", reasons(one(mm(autoslice=True))))
        self.assertIn("an AMO is for CNC (delivery) orders here", reasons(one(mm(variety="amo"))))
        self.assertIn("Kite has no good-till-cancelled order", reasons(one(mm(time_in_force="gtc"))))
        self.assertIn("NSE has no extended hours", reasons(one(mm(extended_hours=True))))

    def test_a_market_leg_needs_market_protection(self):
        o = copy.deepcopy(mm())
        o["legs"][1]["args"].update({"order_type": "SL-M"})
        o["legs"][1]["args"].pop("price")
        o.pop("stop_loss_limit_price")
        self.assertIn("the stop leg is SL-M without market_protection", reasons(one(o)))
        o["legs"][1]["args"]["market_protection"] = -1
        self.assertEqual(verdicts(one(o)), ["PASS"])

    def test_the_stop_waits_for_the_fill(self):
        o = copy.deepcopy(mm())
        o["legs"][1]["when"] = "now"
        self.assertIn("a sell stop placed first would open a short", reasons(one(o)))

    def test_stop_limit_sides(self):
        o = mm(type="stop_limit", order_type="SL", stop_price="3410.00", trigger_price=3410.0)
        self.assertIn("an SL buy needs its trigger 3410 at or below its limit 3408.5", reasons(one(o)))
        pf = {"cash": 21604.5, "positions": [{"ticker": "M&M.NS", "shares": 23, "product": "MIS"}]}
        bad = sell("M&M.NS", 23, 3380.0, order_type="SL", type="stop_limit", trigger_price=3370.0, stop_price="3370.00")
        res = check.check([bad], cfg(), portfolio=pf, prices={"M&M.NS": 3420.0}, now=at(NOW))
        self.assertIn("an SL sell needs its trigger 3370 at or above its limit 3380", reasons(res))


class Assets(unittest.TestCase):
    def test_only_nse_cash_market_stocks(self):
        self.assertIn("BSE symbol (.BO)", reasons(one(mm(symbol="RELIANCE.BO", tradingsymbol=None))))
        self.assertIn("looks like an index name", reasons(one(mm(symbol="^NSEI", tradingsymbol=None))))
        crypto = mm(symbol="BTC/USD", tradingsymbol=None)
        self.assertIn("asset:", reasons(one(crypto)))
        self.assertIn("exchange BSE; this pack trades NSE", reasons(one(mm(exchange="BSE"))))
        self.assertIn("product NRML is for F&O", reasons(one(mm(product="NRML"))))
        self.assertIn("margin: product MTF is margin trading funding", reasons(one(mm(product="MTF"))))

    def test_options_and_futures_are_off_unless_allowed(self):
        opt = {"symbol": "NIFTY26DEC24000CE", "side": "buy", "qty": "75", "type": "limit", "limit_price": "120.00",
               "time_in_force": "day", "exchange": "NFO", "product": "MIS", "tradingsymbol": "NIFTY26DEC24000CE"}
        self.assertIn("is an option or future (F&O); F&O is off", reasons(one(opt)))
        fut = dict(opt, symbol="RELIANCE26DECFUT", tradingsymbol="RELIANCE26DECFUT", exchange="NSE")
        self.assertIn("option or future", reasons(one(fut)))
        res = one(opt, allow_options=True, require_stop=False, min_reward_risk=0)
        self.assertNotIn("F&O is off", reasons(res))
        self.assertIn("options can lose 100%", warnings(res))

    def test_ns_symbols_round_trip(self):
        o = mm(symbol="m&m")
        res = one(o)
        r = res["results"][0]
        self.assertEqual((r["verdict"], r["symbol"], r["tradingsymbol"]), ("PASS", "M&M.NS", "M&M"))
        self.assertIn("has no .NS; read as M&M.NS", warnings(res))
        self.assertEqual(one(mm(symbol="M%26M.NS"))["results"][0]["symbol"], "M&M.NS")
        bj = first(BJ_PATH)
        self.assertEqual(one(bj, now="2026-11-19 09:41")["results"][0]["symbol"], "BAJAJ-AUTO.NS")
        self.assertIn("blocked: M&M.NS is on your blocked list", reasons(one(mm(), blocked=["m&m"])))
        self.assertIn("blocked: BAJAJ-AUTO.NS", reasons(one(bj, now="2026-11-19 09:41", blocked=["BAJAJ-AUTO"])))
        kite_only = {k: v for k, v in mm().items() if k not in check.COMPAT_FIELDS}
        r = one(kite_only)["results"][0]
        self.assertEqual((r["verdict"], r["symbol"], r["amount"]), ("PASS", "M&M.NS", "23 shares"), r["reasons"])


class FreshPrices(unittest.TestCase):
    def market_order(self):
        o = bracket("M&M.NS", 23, 3408.5, 3378.1, 3458.8)
        for k in ("limit_price", "price"):
            o.pop(k)
        o.update({"type": "market", "order_type": "MARKET", "market_protection": -1})
        o["legs"][0]["args"].update({"order_type": "MARKET", "market_protection": -1})
        o["legs"][0]["args"].pop("price")
        o["plan"] = {"entry": 3405.0, "stop": 3378.1, "target": 3458.8}
        return o

    def test_a_fresh_higher_price_is_the_entry_of_a_market_order(self):
        with open(PRICES_PATH) as fh:
            prices, times = check.load_prices(json.load(fh))
        self.assertEqual(prices, {"M&M.NS": 3452.0})
        self.assertEqual(times["M&M.NS"], at("2026-11-19 09:55"))
        res = check.check([self.market_order()], cfg(), prices=prices, price_times=times, now=at("2026-11-19 09:56"))
        r = res["results"][0]
        self.assertEqual((r["entry_ref"], r["entry_ref_from"]), (3452.0, "price"))
        self.assertIn("reward:risk: 0.09", reasons(res))
        self.assertIn("M&M.NS last ₹3,452.00 is above the plan's entry ₹3,405.00", " ".join(r["info"]))

    def test_a_stale_or_future_price_is_not_used(self):
        with open(PRICES_PATH) as fh:
            prices, times = check.load_prices(json.load(fh))
        for now in ("2026-11-19 10:30", "2026-11-19 09:40"):
            res = check.check([self.market_order()], cfg(), prices=prices, price_times=times, now=at(now))
            self.assertEqual(res["results"][0]["entry_ref"], 3405.0, now)
            self.assertIn("older than 15 minutes", warnings(res))

    def test_a_limit_order_is_measured_from_its_limit(self):
        with open(PRICES_PATH) as fh:
            prices, times = check.load_prices(json.load(fh))
        res = check.check([mm()], cfg(), prices=prices, price_times=times, now=at("2026-11-19 09:56"))
        r = res["results"][0]
        self.assertEqual((r["verdict"], r["entry_ref"], r["entry_expected"], r["max_loss_net"]),
                         ("PASS", 3408.5, 3408.5, 968.74))
        self.assertEqual(r["reward_risk"], 1.65)

    def test_a_lower_price_does_not_shrink_the_risk(self):
        res = check.check([self.market_order()], cfg(), prices={"M&M.NS": 3390.0}, now=at(NOW))
        self.assertEqual(res["results"][0]["entry_ref"], 3405.0)

    def test_quote_through_nsetrader_data(self):
        os.environ["NSETRADER_FIXTURES"] = BARS
        try:
            with tempfile.TemporaryDirectory() as d:
                none = os.path.join(d, "none")
                p = os.path.join(d, "orders.json")
                with open(p, "w") as fh:
                    json.dump({"orders": [self.market_order()]}, fh)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = check.main(["--orders", p, "--config", CFG_PATH, "--portfolio", none, "--prices", none,
                                       "--state", none, "--now", "2026-11-19 09:56", "--quote", "--no-write"])
        finally:
            os.environ.pop("NSETRADER_FIXTURES", None)
        text = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("quote M&M.NS ₹3,452.00 at 2026-11-19 09:55 IST (fixture, delayed)", text)
        self.assertIn("reward:risk: 0.09", text)


class Exits(unittest.TestCase):
    PF = {"cash": 21604.5, "positions": [{"ticker": "M&M.NS", "shares": 23, "product": "MIS",
                                           "lots": [{"date": TODAY, "shares": 23, "cost": 78315.0}]}]}

    def test_getting_out_is_never_blocked_by_the_day_limits(self):
        full = {"orders": [placed("M&M.NS"), placed("TCS.NS"), placed("INFY.NS")] +
                          [placed("T%d.NS" % i, loss=1) for i in range(20)] +
                          [placed("M&M.NS", side="sell", kind="exit", loss=None)]}
        c = cfg(blocked=["M&M.NS"], max_order=100, max_daily_loss=50)
        flat = sell("M&M.NS", 23, 3482.9)
        for now in ("2026-11-24 10:00", "2026-11-19 14:55", "2026-11-19 15:20"):
            res = check.check([flat], c, portfolio=self.PF, state=full, now=at(now))
            r = res["results"][0]
            self.assertEqual((r["verdict"], r["kind"]), ("PASS", "exit"), (now, r["reasons"]))
        why = warnings(res)
        for word in ("blocked:", "duplicate:", "daily limit:"):
            self.assertIn("exit, not blocked: " + word, why)

    def test_a_modify_of_the_stop_is_an_exit(self):
        mod = sell("M&M.NS", 23, 3458.8, mode="modify", order_id="251119000123999", tool="orders",
                   legacy_tool="modify_order")
        res = check.check([mod], cfg(), portfolio=self.PF, now=at("2026-11-19 09:56"))
        self.assertEqual((verdicts(res), res["results"][0]["kind"]), (["PASS"], "exit"))

    def test_a_partial_exit_and_the_rest(self):
        half = sell("M&M.NS", 12, 3480.0)
        rest = sell("M&M.NS", 11, 3480.0)
        res = check.check([half, rest], cfg(), portfolio=self.PF, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS"])
        self.assertEqual([r["kind"] for r in res["results"]], ["exit", "exit"])
        res = check.check([half, half, half], cfg(), portfolio=self.PF, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "BLOCK", "BLOCK"])
        self.assertIn("short:", reasons(res, 1))

    def test_format_asset_and_short_still_apply_to_a_sell(self):
        res = check.check([sell("M&M.NS", 23, 3480.0, price=None, limit_price=None)], cfg(), portfolio=self.PF,
                          now=at(NOW))
        self.assertIn("a LIMIT order needs a limit price", reasons(res))
        res = check.check([sell("M&M.NS", 30, 3480.0)], cfg(), portfolio=self.PF, now=at(NOW))
        self.assertIn("short: selling more M&M.NS than you hold (23 shares)", reasons(res))
        res = check.check([sell("M&M.NS", 23, 3480.0)], cfg(), now=at(NOW))
        self.assertIn("record the fill first", reasons(res))
        no_prod = sell("M&M.NS", 23, 3480.0)
        no_prod.pop("product")
        res = check.check([no_prod], cfg(), portfolio=self.PF, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("taken as MIS, the product of the M&M.NS you hold", warnings(res))

    def test_buy_then_sell_in_one_batch(self):
        res = check.check([mm(), sell("M&M.NS", 23, 3458.8)], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS"])
        self.assertEqual(res["results"][1]["kind"], "exit")

    def test_live_account_warns(self):
        res = one(mm(), paper=False, broker="kite")
        self.assertIn("LIVE", res["warnings"][0])
        self.assertIs(res["paper"], False)


class Cli(unittest.TestCase):
    def test_prices_file_freshness(self):
        with tempfile.TemporaryDirectory() as d:
            o = FreshPrices().market_order()
            p = os.path.join(d, "orders.json")
            with open(p, "w") as fh:
                json.dump({"orders": [o]}, fh)
            none = os.path.join(d, "none")
            base = ["--orders", p, "--config", CFG_PATH, "--portfolio", none, "--prices", PRICES_PATH,
                    "--state", none, "--no-write"]
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(check.main(base + ["--now", "2026-11-19 09:56"]), 1)
            self.assertIn("reward:risk: 0.09", buf.getvalue())
            with redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(base + ["--now", "2026-11-19 10:30"]), 0)

    def test_json_output(self):
        with tempfile.TemporaryDirectory() as d:
            none = os.path.join(d, "none")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = check.main(["--orders", TCS_PATH, "--config", CFG_PATH, "--portfolio", none, "--prices", none,
                                   "--state", none, "--now", "2026-11-24 20:00", "--no-write", "--json"])
            self.assertEqual(code, 0)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["market"]["state"], "holiday")
            self.assertEqual(res["market"]["holiday_name"], "Prakash Gurpurb Sri Guru Nanak Dev")
            self.assertEqual(res["results"][0]["symbol"], "TCS.NS")

    def test_errors_are_one_line(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(check.main(["--orders", "/nonexistent.json", "--no-write"]), 1)
        self.assertIn("no orders file", err.getvalue())
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(check.main(["--orders", MM_PATH, "--now", "noon", "--no-write"]), 1)
        self.assertIn("--now wants", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(check.main(["--orders", MM_PATH, "--today", "monday", "--no-write"]), 1)
        self.assertIn("--today wants", err.getvalue())


if __name__ == "__main__":
    unittest.main()
