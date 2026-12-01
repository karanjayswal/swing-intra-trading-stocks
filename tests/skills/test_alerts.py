"""trader-alerts on NSE: IST clock, NSE holidays and session boundaries, rupee quotes via nsetrader.data.

Offline. Prices are real Moneycontrol bars in tests/fixtures/skills/trader-alerts (see its README.md
for the capture command), read through nsetrader's fixture provider. The clock is pinned with --now /
NSETRADER_NOW. Live check (network): NSETRADER_LIVE=1 python3 -m unittest tests.skills.test_alerts
"""

import datetime
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, ".claude", "skills", "trader-alerts")
FIX = os.path.join(ROOT, "tests", "fixtures", "skills", "trader-alerts")
PLAN = os.path.join(FIX, "plan-tcs.json")
PLAN_MM = os.path.join(FIX, "plan-mm.json")
PLAN_BAJAJ = os.path.join(FIX, "plan-bajaj-auto.json")
PLAN_SWING = os.path.join(FIX, "plan-mm-swing.json")
PLAN_SHORT = os.path.join(FIX, "plan-short-mm.json")

_ENV_KEYS = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")
_saved_env = {}
_cache_dir = None


def setUpModule():
    global _cache_dir
    for k in _ENV_KEYS:
        _saved_env[k] = os.environ.pop(k, None)
    _cache_dir = tempfile.mkdtemp(prefix="alerts-cache-")
    os.environ["NSETRADER_CACHE"] = _cache_dir


def tearDownModule():
    for k, v in _saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_cache_dir, ignore_errors=True)


def _load():
    spec = importlib.util.spec_from_file_location("trader_alerts_nse", os.path.join(SKILL, "alerts.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alerts = _load()
from nsetrader import data, market  # noqa: E402  (alerts put PROJECT_ROOT on sys.path)


def ist(text):
    return alerts.parse_now(text)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(argv)
    return code, out.getvalue(), err.getvalue()


def plan_rules(path=PLAN):
    with open(path) as fh:
        return alerts.rules_from_plan(json.load(fh))


def fixture_quotes(syms, now):
    os.environ["NSETRADER_NOW"] = now
    try:
        return alerts.get_quotes(syms, offline=FIX)
    finally:
        os.environ.pop("NSETRADER_NOW", None)


class Calendar(unittest.TestCase):
    def test_no_nyse_code_left(self):
        for name in ("NYSE_HOLIDAYS", "NYSE_EARLY_CLOSE", "eastern_offset", "to_eastern", "stooq_url",
                     "parse_stooq", "yahoo_url"):
            self.assertFalse(hasattr(alerts, name), name)
        with open(os.path.join(SKILL, "alerts.py"), encoding="utf-8") as fh:
            src = fh.read()
        for word in ("New York", "NYSE", "stooq", "16:00", "15:55", "DST"):
            self.assertNotIn(word, src, word)

    def test_nse_holidays_2026(self):
        gurpurb = alerts.market_status(ist("2026-11-24 10:00"))
        self.assertFalse(gurpurb["open"])
        self.assertEqual(gurpurb["state"], "holiday")
        self.assertIn("Guru Nanak", gurpurb["reason"])
        self.assertEqual(gurpurb["next_open"], "2026-11-25 09:15")
        self.assertNotIn("opens", gurpurb)
        jan = alerts.market_status(ist("2026-01-15 11:00"))
        self.assertFalse(jan["open"])
        self.assertIn("Municipal Corporation Election", jan["reason"])
        self.assertEqual(jan["next_open"], "2026-01-16 09:15")
        self.assertTrue(alerts.market_status(ist("2026-01-16 11:00"))["open"])
        self.assertEqual(alerts.market_status(ist("2026-11-21 10:00"))["reason"], "weekend")
        self.assertEqual(alerts.market_status(ist("2026-11-21 10:00"))["next_open"], "2026-11-23 09:15")
        self.assertIsNone(alerts.market_status(ist("2026-11-20 10:00"))["early_close"])

    def test_session_boundaries(self):
        def st(t):
            return alerts.market_status(ist("2026-11-20 " + t))
        self.assertEqual((st("09:14")["open"], st("09:14")["reason"]), (False, "before the open"))
        self.assertEqual(st("09:14")["next_open"], "2026-11-20 09:15")
        self.assertTrue(st("09:15")["open"])
        self.assertFalse(st("09:29")["in_entry_window"])
        self.assertTrue(st("09:30")["in_entry_window"])
        self.assertTrue(st("14:29")["in_entry_window"])
        self.assertFalse(st("14:30")["in_entry_window"])
        self.assertEqual(st("15:04")["minutes_to_flat_by"], 1)        # 15:05 flat-by before 7-Dec-2026
        self.assertEqual(st("15:05")["minutes_to_flat_by"], 0)
        dec = alerts.market_status(ist("2026-12-08 15:14"))             # 15:15 from 7-Dec-2026
        self.assertEqual((dec["flat_by"], dec["minutes_to_flat_by"]), ("15:15", 1))
        self.assertEqual(alerts.market_status(ist("2026-12-08 15:15"))["minutes_to_flat_by"], 0)
        self.assertTrue(st("15:29")["open"])
        self.assertEqual((st("15:30")["open"], st("15:30")["reason"]), (False, "after the close"))
        self.assertEqual(st("15:30")["next_open"], "2026-11-23 09:15")   # Fri -> Mon
        self.assertEqual((st("10:00")["opens"], st("10:00")["closes"], st("10:00")["flat_by"]),
                         ("09:15", "15:30", "15:05"))
        self.assertEqual(st("10:00")["entry_window"], ["09:30", "14:30"])

    def test_parse_now_is_ist(self):
        self.assertEqual(ist("2026-11-20 10:15").isoformat(), "2026-11-20T10:15:00+05:30")
        self.assertEqual(ist("2026-11-20T10:15").isoformat(), "2026-11-20T10:15:00+05:30")
        self.assertEqual(ist("2026-11-20T04:45:00Z").isoformat(), "2026-11-20T10:15:00+05:30")
        self.assertEqual(ist("2026-11-20 10:15 IST").isoformat(), "2026-11-20T10:15:00+05:30")
        with self.assertRaises(alerts.AlertError):
            ist("tomorrow")
        os.environ["NSETRADER_NOW"] = "2026-11-25 09:20"
        try:
            self.assertEqual(alerts.parse_now(None).isoformat(), "2026-11-25T09:20:00+05:30")
        finally:
            del os.environ["NSETRADER_NOW"]

    def test_unknown_year_says_so(self):
        st = alerts.market_status(ist("2028-03-01 10:00"))
        self.assertFalse(st["calendar_known"])
        self.assertTrue(any("has not published the 2028" in w for w in st["warnings"]))


class Quotes(unittest.TestCase):
    def test_fixture_quote_in_rupees(self):
        q, errors = fixture_quotes(["TCS.NS"], "2026-11-20 10:25")
        self.assertEqual(errors, [])
        t = q["TCS.NS"]
        self.assertEqual((t["price"], t["prev_close"]), (2407.0, 2342.7))   # 10:20 bar close, 19-Nov close
        self.assertEqual(t["time_ist"], "2026-11-20T10:25:00+05:30")
        self.assertEqual(t["time"], "2026-11-20T04:55:00Z")
        self.assertEqual((t["currency"], t["exchange"], t["source"], t["delayed"]), ("INR", "NSE", "fixture", True))

    def test_symbols_round_trip(self):
        q, errors = fixture_quotes(["m&m", "BAJAJ-AUTO.NS", "M%26M.NS", "RELIANCE"], "2026-11-19 10:00")
        self.assertEqual(errors, [])
        self.assertEqual(sorted(q), ["BAJAJ-AUTO.NS", "M&M.NS", "RELIANCE.NS"])
        self.assertEqual(q["M&M.NS"]["price"], 3464.0)          # the 09:55 bar close
        self.assertEqual(q["M&M.NS"]["symbol"], "M&M.NS")
        q, errors = fixture_quotes(["RELIANCE.BO", "ZZZZ.NS"], "2026-11-19 10:00")
        self.assertEqual(q, {})
        self.assertIn("BSE", errors[0])
        self.assertIn("ZZZZ.NS", errors[1])

    def test_holiday_quote_is_the_last_close(self):
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-24 10:00")
        self.assertEqual(q["TCS.NS"]["price"], 2460.0)
        self.assertEqual(q["TCS.NS"]["prev_close"], 2376.2)

    def test_quotes_go_through_nsetrader_data(self):
        calls = []
        real = data.quote

        def fake(sym):
            calls.append((sym, os.environ.get("NSETRADER_PROVIDERS")))
            if sym == "INFY.NS":
                raise data.DataError(sym, "quote", [("moneycontrol", "HTTP 500")])
            return {"symbol": sym, "price": 100.5, "prev_close": 100.0, "change_pct": 0.5,
                    "time": "2026-11-20T10:20:00+05:30", "provider": "moneycontrol", "delayed": True}
        data.quote = fake
        try:
            os.environ["NSETRADER_PROVIDERS"] = "yahoo,moneycontrol"
            q, errors = alerts.get_quotes(["TCS.NS", "INFY.NS"], source="moneycontrol")
            self.assertEqual(os.environ["NSETRADER_PROVIDERS"], "yahoo,moneycontrol")   # restored
        finally:
            data.quote = real
            os.environ.pop("NSETRADER_PROVIDERS", None)
        self.assertEqual(calls, [("TCS.NS", "moneycontrol"), ("INFY.NS", "moneycontrol")])
        self.assertEqual(sorted(q), ["TCS.NS"])
        self.assertEqual(q["TCS.NS"]["source"], "moneycontrol")
        self.assertIn("No quote data for INFY.NS", errors[0])

    def test_prices_json_shape(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "prices.json")
            q, _ = fixture_quotes(["TCS.NS"], "2026-11-20 10:25")
            alerts.write_prices(path, q, ist("2026-11-20 10:25"), "fixture")
            q2, _ = fixture_quotes(["M&M.NS"], "2026-11-20 10:30")
            doc = alerts.write_prices(path, q2, ist("2026-11-20 10:30"), "fixture")
        finally:
            shutil.rmtree(d)
        self.assertEqual(doc["prices"], {"TCS.NS": 2407.0, "M&M.NS": 3507.3})
        self.assertEqual((doc["as_of"], doc["as_of_ist"]), ("2026-11-20T05:00:00Z", "2026-11-20T10:30:00+05:30"))
        self.assertEqual((doc["currency"], doc["exchange"]), ("INR", "NSE"))
        self.assertEqual(doc["detail"]["TCS.NS"]["fetched"], "2026-11-20T04:55:00Z")
        self.assertEqual(doc["detail"]["TCS.NS"]["prev_close"], 2342.7)
        for k in ("prev_close", "time", "source", "fetched"):
            self.assertIn(k, doc["detail"]["M&M.NS"])


class Rules(unittest.TestCase):
    def setUp(self):
        self.q, _ = fixture_quotes(["TCS.NS", "M&M.NS", "BAJAJ-AUTO.NS"], "2026-11-20 10:25")
        self.now = ist("2026-11-20 10:25")
        self.open = alerts.market_status(self.now)

    def at(self, text, rules, state=None, quotes=None):
        now = ist(text)
        return alerts.evaluate(rules, self.q if quotes is None else quotes, alerts.market_status(now),
                               state or {}, now)

    def test_a_target_rings_once_in_rupees(self):
        rules = [{"id": "tcs-2400", "symbol": "TCS.NS", "type": "above", "price": 2400}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertEqual(len(rings), 1)
        self.assertIn("TCS.NS is ₹2,407.00: at or above your alert level ₹2,400.00", rings[0]["message"])
        self.assertEqual(st["rung"]["tcs-2400"], "2026-11-20T10:25:00+05:30")
        self.assertEqual(alerts.evaluate(rules, self.q, self.open, st, self.now)[0], [])

    def test_a_quote_from_an_earlier_session_never_rings_today(self):
        rules = plan_rules()                                   # dated 2026-11-20
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-20 09:15")  # 19-Nov close 2,342.70 < stop 2,356.00
        self.assertEqual(q["TCS.NS"]["time_ist"][:10], "2026-11-19")
        self.assertEqual(self.at("2026-11-20 09:15", rules, quotes=q)[0], [])
        undated = [{"id": "lvl", "symbol": "TCS.NS", "type": "below", "price": 2356}]
        self.assertEqual(self.at("2026-11-20 09:16", undated, quotes=q)[0], [])         # open: stale quote
        rings, _ = self.at("2026-11-19 18:00", undated, quotes=q)                         # evening: last close
        self.assertIn("TCS.NS last ₹2,342.70: at or below your alert level ₹2,356.00", rings[0]["message"])
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-20 09:20")  # 09:15 bar closed 2,387.80
        self.assertEqual(self.at("2026-11-20 09:20", undated, quotes=q)[0], [])
        dated_wrong_day = [dict(undated[0], id="old", date="2026-11-19", type="above", price=2300)]
        self.assertEqual(self.at("2026-11-20 09:20", dated_wrong_day, quotes=q)[0], [])

    def test_stop_and_rearm(self):
        rules = [{"id": "mm-stop", "symbol": "M&M.NS", "type": "stop", "price": 3540, "rearm": True}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertIn("M&M.NS is ₹3,505.00: at or below your stop ₹3,540.00", rings[0]["message"])
        q = json.loads(json.dumps(self.q))
        q["M&M.NS"]["price"] = 3545.0
        rings, st = alerts.evaluate(rules, q, self.open, st, self.now)
        self.assertEqual(rings, [])
        self.assertNotIn("mm-stop", st["rung"])
        q["M&M.NS"]["price"] = 3539.0
        self.assertEqual(len(alerts.evaluate(rules, q, self.open, st, self.now)[0]), 1)

    def test_pct_move_from_the_previous_close(self):
        tcs = [{"id": "tcs-2", "symbol": "TCS.NS", "type": "pct_move", "pct": 2}]
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-20 09:30")       # 09:25 bar close 2,381.70: +1.66%
        self.assertEqual(self.at("2026-11-20 09:30", tcs, quotes=q)[0], [])
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-20 10:20")       # 10:15 bar close 2,398.40: +2.38%
        rings, st = self.at("2026-11-20 10:20", tcs, quotes=q)
        self.assertIn("TCS.NS moved +2.38% to ₹2,398.40 (from ₹2,342.70, the previous close)", rings[0]["message"])
        self.assertEqual(self.at("2026-11-20 10:25", tcs, st)[0], [])  # once a day
        down = [{"id": "tcs-dn", "symbol": "TCS.NS", "type": "pct_move", "pct": 1, "direction": "down"}]
        self.assertEqual(self.at("2026-11-20 10:25", down)[0], [])
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-24 10:00")       # holiday: 23-Nov close 2,460.00, +3.53%
        self.assertEqual(self.at("2026-11-24 10:00", tcs, quotes=q)[0], [])
        q, _ = fixture_quotes(["TCS.NS"], "2026-11-23 10:00")       # the same move on its own day rings
        self.assertIn("TCS.NS moved", self.at("2026-11-23 10:00", tcs, quotes=q)[0][0]["message"])

    def test_opening_bell_at_0915_once_per_trading_day(self):
        rules = [{"id": "bell", "type": "opening_bell"}]
        self.assertEqual(self.at("2026-11-20 09:14", rules, quotes={})[0], [])
        rings, st = self.at("2026-11-20 09:15", rules, quotes={})
        self.assertIn("Opening bell: NSE is open (2026-11-20 09:15 IST)", rings[0]["message"])
        self.assertIn("flat by 15:05", rings[0]["message"])                    # before 7-Dec-2026
        rings, _ = self.at("2026-12-08 09:15", rules, quotes={})
        self.assertIn("flat by 15:15", rings[0]["message"])
        self.assertEqual(self.at("2026-11-20 11:00", rules, st, quotes={})[0], [])
        self.assertEqual(self.at("2026-11-24 09:15", rules, st, quotes={})[0], [])   # Guru Nanak Jayanti
        self.assertEqual(self.at("2026-01-15 09:15", rules, quotes={})[0], [])      # Maharashtra election
        self.assertEqual(len(self.at("2026-11-25 09:16", rules, st, quotes={})[0]), 1)

    def test_the_plan_gives_a_stop_a_target_and_a_flat_by(self):
        rules = plan_rules()
        self.assertEqual([(r["id"], r["type"]) for r in rules],
                         [("tcs-plan-stop", "stop"), ("tcs-plan-target", "target"), ("tcs-flat-by", "time")])
        self.assertEqual((rules[0]["price"], rules[1]["price"]), (2356.0, 2483.2))
        self.assertEqual((rules[2]["at"], rules[2]["label"]), ("15:05", "flat by close"))
        self.assertTrue(all(r["date"] == "2026-11-20" and r["symbol"] == "TCS.NS" for r in rules))
        rings, st = self.at("2026-11-20 10:25", rules)            # 2,407.00: between stop and target
        self.assertEqual(rings, [])
        q = json.loads(json.dumps(self.q))
        q["TCS.NS"]["price"] = 2355.95
        rings, st = self.at("2026-11-20 11:30", rules, st, q)
        self.assertEqual([r["id"] for r in rings], ["tcs-plan-stop"])
        self.assertIn("TCS.NS is ₹2,355.95: at or below your stop ₹2,356.00 (plan stop: opening-range midpoint)",
                      rings[0]["message"])
        q["TCS.NS"]["price"] = 2483.2
        self.assertEqual([r["id"] for r in self.at("2026-11-20 12:00", rules, st, q)[0]], ["tcs-plan-target"])

    def test_a_short_plan_points_the_other_way(self):
        """M&M.NS intraday short on Wed 18-Nov (docs/design/shorts-zones.md): the stop rings at or ABOVE ₹3,405.60,
        the target at or BELOW ₹3,351.90, both say cover; the flat-by is the session's market.flat_by."""
        rules = plan_rules(PLAN_SHORT)
        self.assertEqual([(r["id"], r["type"], r.get("side"), r["date"], r["product"]) for r in rules],
                         [("mm-plan-stop", "stop", "short", "2026-11-18", "MIS"),
                          ("mm-plan-target", "target", "short", "2026-11-18", "MIS"),
                          ("mm-flat-by", "time", "short", "2026-11-18", "MIS")])
        self.assertEqual((rules[0]["price"], rules[1]["price"]), (3405.6, 3351.9))
        self.assertEqual(rules[2]["at"], market.flat_by(datetime.date(2026, 11, 18)).strftime("%H:%M"))
        self.assertEqual(rules[2]["at"], "15:05")
        with open(PLAN_SHORT) as fh:
            plan = json.load(fh)
        self.assertTrue(alerts.is_short(plan))
        dec = alerts.rules_from_plan(dict(plan, date="2026-12-08", hold_until="2026-12-08", flat_by=None))
        self.assertEqual(dec[2]["at"], "15:15")                                  # from 7-Dec-2026
        q, _ = fixture_quotes(["M&M.NS"], "2026-11-18 10:30")                    # 10:25 bar closed 3,378.30
        self.assertEqual(q["M&M.NS"]["time_ist"][:10], "2026-11-18")
        rings, st = self.at("2026-11-18 10:30", rules, quotes=q)
        self.assertEqual(rings, [])                                              # between target and stop
        q["M&M.NS"]["price"] = 3300.0       # far below the stop: a long's stop would ring here, a short's must not
        rings, _ = self.at("2026-11-18 10:30", rules[:1], quotes=q)
        self.assertEqual(rings, [])
        q["M&M.NS"]["price"] = 3405.6
        rings, st = self.at("2026-11-18 11:00", rules, st, q)
        self.assertEqual([(r["id"], r["side"]) for r in rings], [("mm-plan-stop", "short")])
        self.assertIn("M&M.NS is ₹3,405.60: at or above your short's stop ₹3,405.60 (plan stop: opening-range "
                      "midpoint). Cover the short: buy the shares back.", rings[0]["message"])
        advice = alerts.ring_advice(rings)[0]
        self.assertIn("M&M.NS stop (short): the SL BUY you placed after the sale filled", advice)
        self.assertIn("ticket.py flatten --symbol 'M&M.NS' writes the BUY that covers it", advice)
        self.assertNotIn("SL sell", advice)
        q["M&M.NS"]["price"] = 3352.0
        self.assertEqual(self.at("2026-11-18 12:00", rules[1:2], quotes=q)[0], [])
        q["M&M.NS"]["price"] = 3351.9
        rings, _ = self.at("2026-11-18 12:00", rules[1:2], quotes=q)
        self.assertIn("M&M.NS is ₹3,351.90: at or below your short's target ₹3,351.90 (plan target: 2R (two times "
                      "the risk)). Cover the short: buy the shares back at the target.", rings[0]["message"])
        advice = alerts.ring_advice(rings)[0]
        self.assertIn("M&M.NS target (short): cover now", advice)
        self.assertIn("modifies your SL BUY into a LIMIT buy at ₹3,351.90 that covers the short", advice)
        rings, _ = self.at("2026-11-18 15:05", rules[2:], quotes={})
        self.assertIn("Flat by close: it is 15:05 IST (set for 15:05)", rings[0]["message"])
        self.assertIn("If the M&M.NS short is still open, cover it: trader-broker flatten --symbol 'M&M.NS' builds "
                      "the buy (cover) ticket", rings[0]["message"])
        self.assertNotIn("sell ticket", rings[0]["message"])
        self.assertEqual(self.at("2026-11-18 15:04", rules[2:], quotes={})[0], [])

    def test_a_short_plan_is_read_from_side_or_direction_and_checked(self):
        with open(PLAN_SHORT) as fh:
            plan = json.load(fh)
        base = plan_rules(PLAN_SHORT)
        no_dir = dict(plan)
        del no_dir["direction"]
        self.assertEqual(alerts.rules_from_plan(no_dir), base)                  # side "sell" alone is a short
        self.assertEqual(alerts.rules_from_plan(dict(plan, side=None)), base)   # direction alone too
        for change, words in ((dict(product="CNC"), "swing short"), (dict(mode="swing"), "swing short"),
                              (dict(interval="1d"), "swing short"), (dict(hold_until="2026-11-20"), "swing short"),
                              (dict(stop=3380.0), "wrong way"), (dict(target=3390.0), "wrong way"),
                              (dict(entry=3410.0), "wrong way"), (dict(side="buy"), "disagrees"),
                              (dict(direction="long"), "disagrees"), (dict(direction="sideways"), "direction"),
                              (dict(side="hold"), "side must be")):
            with self.assertRaises(alerts.AlertError, msg=change) as cm:
                alerts.rules_from_plan(dict(plan, **change))
            self.assertIn(words, str(cm.exception), change)
        with self.assertRaises(alerts.AlertError):
            alerts.validate(dict(base[0], side="up"))

    def test_long_plans_are_unchanged(self):
        for path in (PLAN, PLAN_MM, PLAN_BAJAJ, PLAN_SWING):
            with open(path) as fh:
                plan = json.load(fh)
            self.assertFalse(alerts.is_short(plan), path)
            rules = alerts.rules_from_plan(plan)
            self.assertFalse(any("side" in r for r in rules), path)
            self.assertEqual(alerts.rules_from_plan(dict(plan, direction="long")), rules, path)
        rules = plan_rules()
        q = json.loads(json.dumps(self.q))
        q["TCS.NS"]["price"] = 2500.0                                            # above a long's stop: no stop ring
        self.assertEqual([r["id"] for r in self.at("2026-11-20 11:00", rules, quotes=q)[0]], ["tcs-plan-target"])

    def test_flat_by_rings_once_per_trading_day(self):
        rules = plan_rules()[2:]
        self.assertEqual(self.at("2026-11-20 15:04", rules)[0], [])
        rings, st = self.at("2026-11-20 15:05", rules)
        self.assertEqual(len(rings), 1)
        self.assertIn("Flat by close: it is 15:05 IST (set for 15:05), the market closes at 15:30", rings[0]["message"])
        self.assertIn("stop continuous trading at 15:15 for the closing auction", rings[0]["message"])
        self.assertIn("trader-broker flatten --symbol 'TCS.NS'", rings[0]["message"])
        self.assertIn("MIS", rings[0]["message"])
        self.assertEqual(self.at("2026-11-20 15:29", rules, st)[0], [])
        rings, _ = self.at("2026-11-20 15:30", rules)
        self.assertIn("the market has closed", rings[0]["message"])
        self.assertEqual(self.at("2026-11-23 15:16", rules, st)[0], [])        # plan rules: their day only

    def test_flat_by_is_never_later_than_market_flat_by(self):
        with open(PLAN) as fh:
            plan = json.load(fh)
        plan["flat_by"] = "15:55"                       # a US-era plan
        rules = alerts.rules_from_plan(plan)
        self.assertEqual(rules[2]["at"], "15:05")       # 20-Nov-2026: closing-auction rules
        self.assertIn("after NSE's 15:05 flat-by", rules[2]["note"])
        plan["flat_by"] = "15:15"                       # what a plan made before the 15:05 rule says
        self.assertEqual(alerts.rules_from_plan(plan)[2]["at"], "15:05")
        dec = dict(plan, date="2026-12-08")
        self.assertEqual(alerts.rules_from_plan(dec)[2]["at"], "15:15")
        self.assertNotIn("note", alerts.rules_from_plan(dec)[2])
        self.assertEqual(alerts.rules_from_plan(dict(dec, flat_by="15:55"))[2]["at"], "15:15")
        del plan["flat_by"]
        self.assertEqual(alerts.rules_from_plan(plan, "15:00")[2]["at"], "15:00")   # config, earlier is fine
        self.assertEqual(alerts.rules_from_plan(plan)[2]["at"], "15:05")           # default for 20-Nov
        self.assertEqual(alerts.rules_from_plan(dict(plan, date="2026-12-08"))[2]["at"], "15:15")
        with self.assertRaises(alerts.AlertError):
            alerts.rules_from_plan(dict(plan, flat_by="3pm"))

    def test_time_alerts_skip_holidays_and_weekends(self):
        rule = [{"id": "flat", "type": "time", "at": "15:15", "label": "flat by close", "before_close": True}]
        self.assertEqual(self.at("2026-11-24 15:16", rule)[0], [])       # Prakash Gurpurb
        self.assertEqual(self.at("2026-01-15 15:16", rule)[0], [])       # Municipal election, Maharashtra
        self.assertEqual(self.at("2026-11-21 15:16", rule)[0], [])       # Saturday
        self.assertEqual(self.at("2026-11-25 15:14", rule)[0], [])
        rings, st = self.at("2026-11-25 15:15", rule)
        self.assertEqual(st["rung"]["flat"], "2026-11-25T15:15:00+05:30")
        self.assertIn("set for 15:15", rings[0]["message"])
        # a UTC stamp written by the US version still counts for its IST day
        self.assertTrue(alerts._rang_today("2026-11-25T09:45:00Z", "2026-11-25"))
        self.assertFalse(alerts._rang_today("2026-11-24T20:00:00Z", "2026-11-24"))   # 01:30 IST on the 25th

    def test_the_example_rules_are_valid(self):
        with open(os.path.join(SKILL, "alerts.example.json")) as fh:
            rules = json.load(fh)["rules"]
        for r in rules:
            alerts.validate(r)
        self.assertEqual([r for r in rules if r["id"].startswith("tcs-plan") or r["id"] == "tcs-flat-by"],
                         plan_rules())

    def test_bad_rules(self):
        for bad in ({"id": "x", "type": "moon"}, {"id": "x", "type": "above", "symbol": "TCS.NS"},
                    {"id": "x", "type": "time", "at": "3pm"}, {"id": "x", "type": "above", "symbol": "TCS.BO",
                                                                "price": 1}):
            with self.assertRaises(alerts.AlertError):
                alerts.evaluate([bad], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.rules_from_plan({"symbol": "TCS.NS", "stop": 2356})


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.rules = os.path.join(self.d, "alerts.json")
        self.state = os.path.join(self.d, "state", "alerts.json")
        self.prices = os.path.join(self.d, "prices.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def check(self, now):
        return run(["check", "--rules", self.rules, "--state", self.state, "--prices-out", self.prices,
                    "--offline", FIX, "--now", now])

    def add_plan(self, plan):
        return run(["add", "--from-plan", "--plan", plan, "--rules", self.rules, "--state", self.state,
                    "--config", os.path.join(self.d, "none.json")])

    def test_the_reel_tcs_20_nov(self):
        code, text, _ = self.add_plan(PLAN)
        self.assertEqual(code, 0)
        self.assertIn("Added tcs-flat-by", text)
        self.assertEqual(run(["add", "--rules", self.rules, "--opening-bell"])[0], 0)
        self.assertEqual(run(["add", "--rules", self.rules, "--symbol", "TCS.NS", "--pct", "2"])[0], 0)

        code, text, _ = self.check("2026-11-20 09:15")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Opening bell", text)
        self.assertIn("Opening range forming", text)
        # the delayed quote at 09:15 is 19-Nov's close (2,342.70), below the stop: it must not ring the stop
        self.assertEqual(text.count("ALERT"), 1)
        self.assertNotIn("your stop", text)
        code, text, _ = self.check("2026-11-20 10:20")
        self.assertIn("ALERT TCS.NS moved +2.38%", text)
        code, text, _ = self.check("2026-11-20 10:25")
        self.assertEqual(code, 1)
        self.assertIn("NSE OPEN (2026-11-20 10:25 IST, regular session). Flat by 15:05 (in 280 min). "
                      "New entries until 14:30.", text)
        self.assertIn("Nothing hit. 5 rule(s) watched today, TCS.NS ₹2,407.00.", text)
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["prices"], {"TCS.NS": 2407.0})
        self.assertEqual(doc["detail"]["TCS.NS"]["time_ist"], "2026-11-20T10:25:00+05:30")
        self.assertEqual(doc["detail"]["TCS.NS"]["fetched"], "2026-11-20T04:55:00Z")

        code, text, _ = self.check("2026-11-20 14:45")
        self.assertIn("No new entries after 14:30", text)
        self.assertEqual(self.check("2026-11-20 15:04")[0], 1)
        code, text, _ = self.check("2026-11-20 15:05")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Flat by close: it is 15:05 IST (set for 15:05), the market closes at 15:30.", text)
        self.assertIn("not an order", text)
        self.assertEqual(self.check("2026-11-20 15:17")[0], 1)
        code, text, _ = self.check("2026-11-24 09:30")                      # holiday: no bell
        self.assertEqual(code, 1)
        self.assertIn("NSE closed (2026-11-24 09:30 IST, NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev). "
                      "Next open 2026-11-25 09:15 IST.", text)
        self.assertNotIn("moved", text)          # 23-Nov's +3.53% is not replayed on the holiday
        code, text, _ = self.check("2026-11-23 09:16")
        self.assertIn("ALERT Opening bell", text)
        self.assertNotIn("moved", text)          # no 23-Nov bar has finished yet: the quote is 20-Nov's close
        code, text, _ = self.check("2026-11-23 09:20")
        self.assertIn("Nothing hit. 2 rule(s) watched today, TCS.NS ₹2,421.90.", text)   # +1.92%

        code, text, _ = self.add_plan(PLAN)          # a new plan replaces the plan rules and re-arms them
        with open(self.rules) as fh:
            ids = [r["id"] for r in json.load(fh)["rules"]]
        self.assertEqual(sorted(ids), ["opening-bell", "tcs-flat-by", "tcs-pct_move-2", "tcs-plan-stop", "tcs-plan-target"])
        with open(self.state) as fh:
            self.assertNotIn("tcs-flat-by", json.load(fh)["rung"])

    def test_a_stop_day_bajaj_auto(self):
        self.add_plan(PLAN_BAJAJ)
        code, text, _ = self.check("2026-11-16 09:40")     # 09:35 bar closed 10,831.00 (its low 10,795 is not a quote)
        self.assertEqual(code, 1)
        self.assertIn("BAJAJ-AUTO.NS ₹10,831.00", text)
        code, text, _ = self.check("2026-11-16 09:45")     # 09:40 bar closed 10,804.00
        self.assertEqual(code, 0)
        self.assertIn("ALERT BAJAJ-AUTO.NS is ₹10,804.00: at or below your stop ₹10,811.00", text)

    def test_a_target_day_m_and_m(self):
        self.add_plan(PLAN_MM)
        with open(self.rules) as fh:
            self.assertEqual([r["id"] for r in json.load(fh)["rules"]], ["mm-plan-stop", "mm-plan-target", "mm-flat-by"])
        self.assertEqual(self.check("2026-11-19 09:55")[0], 1)    # 09:50 bar closed 3,452.00
        code, text, _ = self.check("2026-11-19 10:00")            # 09:55 bar closed 3,464.00
        self.assertEqual(code, 0)
        self.assertIn("ALERT M&M.NS is ₹3,464.00: at or above your target ₹3,458.80 (plan target: 2R", text)
        # the pack's MIS target is a modify of the stop that has to be sent now: nothing rests at the broker
        self.assertIn("M&M.NS target: move the exit now. An intraday (MIS) target in this pack is not resting at the "
                      "broker: trader-broker ticket.py target --symbol 'M&M.NS' --stop-order-id <your stop's Kite "
                      "order_id> modifies your SL sell into a LIMIT sell at ₹3,458.80", text)
        self.assertNotIn("already sit at the broker", text)

    def test_a_short_target_day_m_and_m(self):
        """M&M.NS short on 18-Nov: sold at ₹3,387.70 (09:55 bar), the 12:25 bar closed ₹3,345.00 below the
        ₹3,351.90 target; the stop ₹3,405.60 above was never reached."""
        code, text, _ = self.add_plan(PLAN_SHORT)
        self.assertEqual(code, 0, text)
        self.assertIn("An intraday (MIS) short: the stop alert rings at or above ₹3,405.60, the target alert at or "
                      "below ₹3,351.90, and the short is covered (bought back) by 15:05 IST.", text)
        code, text, _ = self.check("2026-11-18 10:00")            # 09:55 bar closed 3,387.70: the entry
        self.assertEqual(code, 1)
        self.assertIn("Nothing hit. 3 rule(s) watched today, M&M.NS ₹3,387.70.", text)
        self.assertEqual(self.check("2026-11-18 12:25")[0], 1)    # 12:20 bar closed 3,352.50
        code, text, _ = self.check("2026-11-18 12:30")            # 12:25 bar closed 3,345.00
        self.assertEqual(code, 0)
        self.assertIn("ALERT M&M.NS is ₹3,345.00: at or below your short's target ₹3,351.90", text)
        self.assertIn("Cover the short: buy the shares back at the target.", text)
        self.assertIn("M&M.NS target (short): cover now.", text)
        self.assertNotIn("short's stop", text)
        self.assertEqual(self.check("2026-11-18 13:00")[0], 1)    # rings once
        code, text, _ = self.check("2026-11-18 15:05")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Flat by close: it is 15:05 IST (set for 15:05)", text)
        self.assertIn("If the M&M.NS short is still open, cover it", text)

    def test_a_swing_short_plan_is_refused(self):
        with open(PLAN_SHORT) as fh:
            plan = json.load(fh)
        path = os.path.join(self.d, "plan.json")
        with open(path, "w") as fh:
            json.dump(dict(plan, product="CNC", mode="swing", interval="1d", hold_until="2026-11-25"), fh)
        code, text, err = self.add_plan(path)
        self.assertEqual(code, 1)
        self.assertIn("swing short", err)
        self.assertIn("only intraday (MIS)", err)
        self.assertFalse(os.path.exists(self.rules))

    def test_ids_are_shell_safe_and_reset_takes_the_old_form(self):
        self.add_plan(PLAN_MM)
        self.check("2026-11-19 10:00")
        for rid in ("'mm-plan-target'", "m&m-plan-target"):
            code, text, _ = run(["reset", rid.strip("'"), "--state", self.state])
            if rid.startswith("'"):
                self.assertEqual((code, text.strip()), (0, "Re-armed mm-plan-target."))
            else:
                self.assertEqual(code, 1)          # already re-armed
        code, _, _ = run(["add", "--rules", self.rules, "--symbol", "M&M.NS", "--pct", "2"])
        with open(self.rules) as fh:
            ids = [r["id"] for r in json.load(fh)["rules"]]
        self.assertIn("mm-pct_move-2", ids)
        self.assertFalse(any("&" in i for i in ids))
        self.assertEqual(alerts._code("BAJAJ-AUTO.NS"), "bajaj-auto")
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("reset m&m", text)
        self.assertNotIn("m&m-plan", text)

    def test_a_swing_plan_is_watched_until_hold_until(self):
        """M&M.NS swing from trader-pick: stop and target from Fri 20-Nov to Fri 27-Nov, one time exit on 27-Nov
        (k6: no same-day flat-by); a stop rings on Mon 23-Nov too, not only on the first session."""
        code, text, _ = self.add_plan(PLAN_SWING)
        self.assertEqual(code, 0, text)
        with open(self.rules) as fh:
            rules = json.load(fh)["rules"]
        self.assertEqual([(r["id"], r["type"], r.get("date"), r.get("until"), r.get("product")) for r in rules],
                         [("mm-plan-stop", "stop", "2026-11-20", "2026-11-27", "CNC"),
                          ("mm-plan-target", "target", "2026-11-20", "2026-11-27", "CNC"),
                          ("mm-time-exit", "time", "2026-11-27", None, "CNC")])
        self.assertEqual(rules[2]["at"], "15:05")
        self.assertNotIn("flat-by", " ".join(r["id"] for r in rules))
        rules[0]["price"] = 3600.0                  # a stop above the market, to see it ring
        with open(self.rules, "w") as fh:
            json.dump({"rules": rules}, fh)
        code, text, _ = self.check("2026-11-19 20:00")              # before the first session: not watched
        self.assertIn("Nothing hit. 0 rule(s) watched today", text)
        code, text, _ = self.check("2026-11-20 11:00")
        self.assertIn("ALERT M&M.NS is ₹3,510.40: at or below your stop ₹3,600.00", text)
        self.assertIn("the GTT OCO at the broker should have fired that leg", text)
        run(["reset", "mm-plan-stop", "--state", self.state])
        code, text, _ = self.check("2026-11-23 11:00")
        self.assertEqual(code, 0, text)
        self.assertIn("ALERT M&M.NS is ₹3,516.20: at or below your stop ₹3,600.00", text)
        self.assertNotIn("Flat by close", text)
        # the time exit rings on hold_until only, with the swing's wording
        r = [x for x in rules if x["id"] == "mm-time-exit"]
        st = alerts.market_status(ist("2026-11-27 15:05"))
        rings, _ = alerts.evaluate(r, {}, st, {}, ist("2026-11-27 15:05"))
        self.assertIn("This is the swing's time exit", rings[0]["message"])
        self.assertIn("flatten --symbol 'M&M.NS' --product CNC", rings[0]["message"])
        st = alerts.market_status(ist("2026-11-23 15:05"))
        self.assertEqual(alerts.evaluate(r, {}, st, {}, ist("2026-11-23 15:05"))[0], [])
        self.assertTrue(alerts.is_swing({"product": "MIS", "interval": "1d"}))
        self.assertFalse(alerts.is_swing({"product": "MIS", "date": "2026-11-13", "hold_until": "2026-11-13"}))

    def test_a_range_rule_only_counts_quotes_from_its_range(self):
        rule = {"id": "s", "symbol": "M&M.NS", "type": "stop", "price": 3600.0, "date": "2026-11-20",
                "until": "2026-11-27"}
        alerts.validate(rule)
        st = alerts.market_status(ist("2026-11-21 10:00"))       # Saturday: the 20-Nov close is in range
        q = {"M&M.NS": {"price": 3500.0, "time_ist": "2026-11-20T15:30:00+05:30"}}
        self.assertEqual(len(alerts.evaluate([rule], q, st, {}, ist("2026-11-21 10:00"))[0]), 1)
        q = {"M&M.NS": {"price": 3500.0, "time_ist": "2026-11-19T15:30:00+05:30"}}
        st = alerts.market_status(ist("2026-11-20 09:16"))       # before the first bar: 19-Nov's close
        self.assertEqual(alerts.evaluate([rule], q, st, {}, ist("2026-11-20 09:16"))[0], [])
        with self.assertRaises(alerts.AlertError):
            alerts.validate(dict(rule, until="2026-11-19"))
        with self.assertRaises(alerts.AlertError):
            alerts.validate(dict(rule, until="27-Nov"))

    def test_after_the_flat_by_the_clock_says_it_has_passed(self):
        code, text, _ = run(["clock", "--now", "2026-11-23 15:10"])
        self.assertIn("The flat-by 15:05 has passed: every day trade should already be closed", text)
        self.assertNotIn("in 0 min", text)
        code, text, _ = run(["clock", "--now", "2026-11-23 15:04"])
        self.assertIn("Flat by 15:05 in 1 min.", text)
        self.add_plan(PLAN)
        code, text, _ = self.check("2026-11-23 15:20")
        self.assertIn("The flat-by 15:05 has passed: every day trade should already be closed.", text)
        self.assertNotIn("(in 0 min)", text)

    def test_add_time_and_target(self):
        code, _, _ = run(["add", "--rules", self.rules, "--at", "15:15", "--label", "flat by close",
                          "--before-close", "--symbol", "tcs"])
        self.assertEqual(code, 0)
        code, _, _ = run(["add", "--rules", self.rules, "--symbol", "bajaj-auto", "--target", "10952",
                          "--date", "2026-11-16"])
        self.assertEqual(code, 0)
        with open(self.rules) as fh:
            rules = json.load(fh)["rules"]
        self.assertEqual(rules[0], {"id": "time-1515", "type": "time", "at": "15:15", "label": "flat by close",
                                    "symbol": "TCS.NS", "before_close": True})
        self.assertEqual(rules[1], {"id": "bajaj-auto-target-10952", "symbol": "BAJAJ-AUTO.NS", "type": "target",
                                    "price": 10952.0, "date": "2026-11-16"})
        self.assertEqual(run(["add", "--rules", self.rules, "--at", "3pm"])[0], 1)
        code, _, err = run(["add", "--rules", self.rules, "--symbol", "TCS.BO", "--above", "1"])
        self.assertEqual(code, 1)
        self.assertIn("BSE", err)
        code, _, err = run(["add", "--rules", self.rules, "--from-plan", "--plan", os.path.join(self.d, "none")])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)
        code, _, err = run(["add", "--rules", self.rules, "--symbol", "TCS.NS", "--target", "10952"])
        self.assertEqual(code, 0)
        code, _, err = run(["add", "--rules", self.rules, "--symbol", "TCS.NS", "--target", "10952"])
        self.assertIn("already exists", err)

    def test_quote_write_merges(self):
        code, text, _ = run(["quote", "TCS.NS", "M&M.NS", "--offline", FIX, "--write", self.prices,
                             "--now", "2026-11-20T04:55:00Z"])
        self.assertEqual(code, 0, text)
        self.assertIn("TCS.NS         ₹2,407.00 (+2.74% vs prev close ₹2,342.70)  2026-11-20 10:25 IST  [fixture]", text)
        self.assertIn("M&M.NS         ₹3,505.00 (-0.11% vs prev close ₹3,509.00)", text)
        self.assertIn("delayed", text)
        run(["quote", "BAJAJ-AUTO.NS", "--offline", FIX, "--write", self.prices, "--now", "2026-11-20 10:30"])
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(doc["prices"]), ["BAJAJ-AUTO.NS", "M&M.NS", "TCS.NS"])
        self.assertEqual(doc["detail"]["TCS.NS"]["fetched"], "2026-11-20T04:55:00Z")
        self.assertEqual(doc["source"], "fixture")

    def test_quote_holdings_from_portfolio_and_plan(self):
        pf = os.path.join(self.d, "portfolio.json")
        with open(pf, "w") as fh:
            json.dump({"cash": 0, "positions": [{"ticker": "M&M.NS", "shares": 1}, {"symbol": "bajaj-auto"}]}, fh)
        code, text, _ = run(["quote", "--holdings", "--portfolio", pf, "--plan", PLAN, "--offline", FIX,
                             "--now", "2026-11-20 11:00", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(text)["quotes"]), ["BAJAJ-AUTO.NS", "M&M.NS", "TCS.NS"])

    def test_clock_exit_codes(self):
        code, text, _ = run(["clock", "--now", "2026-11-20 10:15"])
        self.assertEqual(code, 0)
        self.assertIn("NSE OPEN", text)
        self.assertIn("flat by 15:05", text)
        code, text, _ = run(["clock", "--now", "2026-12-08 10:15"])
        self.assertIn("flat by 15:15", text)
        code, text, _ = run(["clock", "--now", "2026-11-24 10:00"])
        self.assertEqual(code, 1)
        self.assertIn("Prakash Gurpurb", text)
        self.assertIn("Next open: 2026-11-25 09:15 IST.", text)
        code, text, _ = run(["clock", "--now", "2026-01-15 10:00", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)["holiday_name"], "Municipal Corporation Election - Maharashtra")
        self.assertEqual(run(["clock", "--now", "2026-11-20 15:30"])[0], 1)
        self.assertEqual(run(["clock", "--now", "2026-11-20 09:14"])[0], 1)

    def test_check_without_rules(self):
        code, _, err = run(["check", "--rules", self.rules, "--offline", FIX])
        self.assertEqual(code, 1)
        self.assertIn("no rules", err)

    def test_env_is_restored_after_a_command(self):
        before = {k: os.environ.get(k) for k in _ENV_KEYS}
        self.check("2026-11-20 10:25") if os.path.exists(self.rules) else None
        run(["quote", "TCS.NS", "--offline", FIX, "--now", "2026-11-20 10:25"])
        self.assertEqual({k: os.environ.get(k) for k in _ENV_KEYS}, before)


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1", "set NSETRADER_LIVE=1 for network checks")
class Live(unittest.TestCase):
    def test_live_quote(self):
        os.environ.pop("NSETRADER_CACHE", None)
        try:
            q, errors = alerts.get_quotes(["TCS.NS", "M&M.NS"])
        finally:
            os.environ["NSETRADER_CACHE"] = _cache_dir
        self.assertEqual(sorted(q), ["M&M.NS", "TCS.NS"], errors)
        self.assertGreater(q["TCS.NS"]["price"], 0)


if __name__ == "__main__":
    unittest.main()
