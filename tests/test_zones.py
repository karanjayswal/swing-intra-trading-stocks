"""Buy / sell zones and target zones on every pick, and the live check's zone_status (docs/design/shorts-zones.md).
Offline: hand-made candidates and tests/fixtures/market through the fixture provider."""

import datetime
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import costs, livecheck, market, picker, setups  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "market")
_CACHE = None


def setUpModule():
    global _CACHE
    _CACHE = tempfile.mkdtemp(prefix="nsetrader-zones-test-")


def tearDownModule():
    if _CACHE:
        shutil.rmtree(_CACHE, ignore_errors=True)


def run_pick(now, **kw):
    with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": FIX, "NSETRADER_NOW": now, "NSETRADER_CACHE": _CACHE}):
        os.environ.pop("NSETRADER_PROVIDERS", None)
        return picker.pick(**kw)


def cand(entry, stop, target, entry_type="stop", ta=None, qty=10, side="long"):
    st = setups.Setup(id="x", label="x", style="intraday", entry_type=entry_type, entry=entry, stop=stop,
                      stop_basis="", ta_target=ta, ta_basis="a chart level" if ta else None, score=50, signals=[],
                      reasons=[], valid_until="2026-11-23T10:00:00+05:30", bar_index=0, meta={}, side=side)
    return {"setup": st, "entry": entry, "stop": stop, "target": target, "side": side, "position": {"qty": qty},
            "orders": costs.order_prices(entry, stop, entry_type, side=side)}


CTX = {"mode": "intraday", "pct": 1.0, "flat_by": "15:05"}


class ZoneBlocks(unittest.TestCase):
    def test_long_stop_entry_with_a_chart_target_beyond(self):
        z = picker._zones(cand(1000.0, 990.0, 1010.0, "stop", ta=1018.0, qty=11), CTX)
        ez, tz = z["entry_zone"], z["target_zone"]
        self.assertEqual((z["side"], ez["label"], ez["low"], ez["high"]), ("long", "Buy zone", 1000.0, 1001.0))
        self.assertIn("do not chase", ez["text"])
        self.assertEqual((tz["label"], tz["kind"], tz["low"], tz["high"]), ("Target zone", "zone", 1010.0, 1018.0))
        self.assertEqual((tz["partial"]["qty"], tz["partial"]["price"], tz["partial"]["rest_qty"]), (5, 1010.0, 6))
        self.assertIn("first modify the stop order down to the other 6 shares", tz["partial"]["text"])
        self.assertIn("15-minute bar", tz["partial"]["text"])
        self.assertEqual(z["stop"]["price"], 990.0)                    # the stop stays one price

    def test_long_market_and_limit_entries(self):
        z = picker._zones(cand(1000.0, 990.0, 1010.0, "market"), CTX)
        self.assertEqual((z["entry_zone"]["low"], z["entry_zone"]["high"]), (1000.0, 1001.0))
        self.assertIn("the planned price", z["entry_zone"]["text"])
        z = picker._zones(cand(1000.0, 990.0, 1010.0, "limit"), CTX)
        self.assertEqual((z["entry_zone"]["low"], z["entry_zone"]["high"]), (1000.0, 1000.0))
        self.assertIn("or lower", z["entry_zone"]["text"])

    def test_single_targets(self):
        z = picker._zones(cand(1000.0, 990.0, 1010.0, "stop", ta=None), CTX)
        tz = z["target_zone"]
        self.assertEqual((tz["kind"], tz["low"], tz["high"], tz["partial"]), ("single", 1010.0, 1010.0, None))
        self.assertIn("no resistance above", tz["text"])
        z = picker._zones(cand(1000.0, 990.0, 1010.0, "stop", ta=1005.0), CTX)       # the chart's is closer
        self.assertEqual(z["target_zone"]["kind"], "single")
        self.assertIn("closer than yours", z["target_zone"]["text"])
        z = picker._zones(cand(1000.0, 990.0, 1010.0, "stop", ta=1018.0, qty=1), CTX)  # one share: no split
        self.assertIsNone(z["target_zone"]["partial"])
        self.assertIn("cannot be split", z["target_zone"]["partial_note"])

    def test_short_zones_are_mirrored(self):
        z = picker._zones(cand(1000.0, 1010.0, 990.0, "stop", ta=982.0, qty=20, side="short"), CTX)
        ez, tz = z["entry_zone"], z["target_zone"]
        self.assertEqual((z["side"], ez["label"], ez["low"], ez["high"]), ("short", "Sell zone", 999.0, 1000.0))
        self.assertIn("Below ₹999.00 do not chase", ez["text"])
        self.assertEqual((tz["kind"], tz["low"], tz["high"]), ("zone", 982.0, 990.0))   # BELOW the entry
        self.assertIn("-1%", tz["text"])
        self.assertEqual(tz["partial"]["qty"], 10)
        self.assertIn("buy back 10 shares with a LIMIT", tz["partial"]["text"])
        self.assertIn("above the high", tz["partial"]["text"])
        self.assertEqual(z["stop"]["text"], "Stop: buy back if price trades ₹1,010.00")
        z = picker._zones(cand(1000.0, 1010.0, 990.0, "market", ta=995.0, side="short"), CTX)
        self.assertEqual(z["target_zone"]["kind"], "single")
        self.assertIn("support below", picker._zones(cand(1000.0, 1010.0, 990.0, "market", side="short"),
                                                     CTX)["target_zone"]["text"])

    def test_swing_partial_uses_the_gtt(self):
        z = picker._zones(cand(1000.0, 960.0, 1050.0, "stop", ta=1080.0, qty=40), {"mode": "swing", "pct": 5.0})
        self.assertIn("GTT OCO", z["target_zone"]["partial"]["text"])


class ZonesOnPicks(unittest.TestCase):
    def check_pick(self, p, mode):
        z = p["zones"]
        ez, tz = z["entry_zone"], z["target_zone"]
        e, t = p["entry"]["price"], p["target"]["price"]
        self.assertEqual(z["side"], p["side"])
        self.assertLessEqual(ez["low"], ez["high"])
        self.assertIn(ez["label"], ("Buy zone", "Sell zone"))
        if p["side"] == "long":
            self.assertEqual(ez["low"], e)
            self.assertEqual(ez["high"], p["orders"]["buy_limit"])
            self.assertEqual(tz["low"], t)
            self.assertGreaterEqual(tz["high"], t)
        else:
            self.assertEqual(ez["high"], e)
            self.assertEqual(ez["low"], p["orders"]["sell_limit"])
            self.assertEqual(tz["high"], t)
            self.assertLessEqual(tz["low"], t)
        if tz["partial"]:
            self.assertEqual(tz["partial"]["qty"] + tz["partial"]["rest_qty"], p["position"]["qty"])
            self.assertEqual(tz["partial"]["price"], t)
            self.assertEqual(tz["kind"], "zone")
        self.assertIn("never change the odds", z["note"])
        self.assertIn(p["texts"]["action"], ("BUY", "SELL"))

    def test_swing_intraday_and_short_picks_carry_zones(self):
        runs = [("2026-11-24 10:00", dict(capital=500000, target_pct=8, period="2w", risk_amount=30000,
                                          universe="nifty50"), "swing"),
                ("2026-11-17 10:16", dict(capital=200000, target_pct=0.8, period="intraday", risk_amount=5000,
                                          universe="nifty50"), "intraday"),
                ("2026-11-23 11:21", dict(capital=200000, target_pct=0.5, period="intraday", risk_amount=5000,
                                          universe="nifty50", side="short"), "intraday")]
        seen = set()
        for now, kw, mode in runs:
            r = run_pick(now, **kw)
            ps = ([r["best"]] if r["best"] else []) + r["alternatives"]
            self.assertTrue(ps, now)
            for p in ps:
                self.check_pick(p, mode)
                seen.add((p["side"], p["zones"]["target_zone"]["kind"]))
            if r["best"]:
                plan = picker.plan_json(r)
                self.assertEqual(plan["zones"], r["best"]["zones"])
                self.assertEqual(plan["direction"], r["best"]["side"])
        self.assertIn(("short", "zone"), seen)
        self.assertTrue(any(s == "long" for s, _k in seen))


class ZoneStatus(unittest.TestCase):
    def status(self, plan, latest, **lv):
        p = livecheck.normalize_plan(dict({"symbol": "TEST.NS", "mode": "intraday",
                                           "session_date": "2026-11-23"}, **plan))
        levels = {"latest_price": latest, "trigger": p["trigger"], "buy_limit": p.get("buy_limit"),
                  "sell_limit": p.get("sell_limit"), "entry_limit": p["entry_limit"], "in_play": True}
        levels.update(lv)
        return livecheck.zone_status(p, levels)

    def test_long_stop_entry(self):
        plan = {"entry_type": "stop", "entry": 1000.0, "stop": 990.0, "target": 1015.0}
        self.assertEqual(self.status(plan, 998.0)["status"], "wait")
        self.assertEqual(self.status(plan, 998.0)["label"], "Not reached yet (wait)")
        zs = self.status(plan, 1000.5)
        self.assertEqual((zs["status"], zs["label"], zs["low"], zs["high"]), ("in_zone", "In the buy zone", 1000.0,
                                                                             1001.0))
        self.assertEqual(self.status(plan, 1002.0)["label"], "Missed (ran past the limit)")
        self.assertEqual(self.status(plan, 989.0)["status"], "past_stop")
        self.assertEqual(self.status(plan, None)["status"], "no_price")

    def test_long_market_and_limit(self):
        mk = {"entry_type": "market", "entry": 1000.0, "stop": 990.0, "target": 1015.0}
        self.assertEqual(self.status(mk, 999.0)["status"], "in_zone")
        self.assertEqual(self.status(mk, 1001.5)["status"], "missed")
        lm = {"entry_type": "limit", "entry": 1000.0, "stop": 990.0, "target": 1015.0}
        self.assertEqual(self.status(lm, 1003.0)["status"], "wait")
        self.assertEqual(self.status(lm, 999.5)["status"], "in_zone")

    def test_short_mirrors(self):
        plan = {"side": "short", "entry_type": "stop", "entry": 1000.0, "stop": 1010.0, "target": 985.0}
        self.assertEqual(self.status(plan, 1002.0)["status"], "wait")
        zs = self.status(plan, 999.5)
        self.assertEqual((zs["status"], zs["label"], zs["low"], zs["high"]), ("in_zone", "In the sell zone", 999.0,
                                                                             1000.0))
        miss = self.status(plan, 998.0)
        self.assertEqual((miss["status"], miss["label"]), ("missed", "Missed (fell past the limit)"))
        self.assertEqual(self.status(plan, 1011.0)["status"], "past_stop")
        mk = {"side": "short", "entry_type": "market", "entry": 1000.0, "stop": 1010.0, "target": 985.0}
        self.assertEqual(self.status(mk, 1003.0)["status"], "in_zone")       # a higher sale is better
        self.assertEqual(self.status(mk, 998.5)["status"], "missed")

    def test_the_check_reports_it_without_changing_the_verdict(self):
        from tests.test_setups import SESSION, make_5m, make_daily
        daily = make_daily([(100, 102, 98, 100, 100000)] * 40, last_date=datetime.date(2026, 11, 20))
        bars = make_5m(SESSION, [("09:15", 100.0, 100.3, 99.8, 100.1, 1000), ("09:20", 100.1, 100.4, 100.0, 100.2, 1000),
                                 ("09:25", 100.2, 100.3, 100.0, 100.1, 1000), ("09:30", 100.1, 100.2, 99.9, 100.0, 1000)])
        plan = {"symbol": "TEST.NS", "mode": "intraday", "entry_type": "stop", "entry": 100.5, "stop": 99.5,
                "target": 101.5, "session_date": "2026-11-23", "since": "2026-11-23T09:35:00+05:30",
                "valid_until": "2026-11-23T14:30:00+05:30"}
        r = livecheck.check("TEST.NS", plan, now="2026-11-23 09:36", bars=bars, daily=daily, quote=False)
        self.assertEqual(r["zone_status"]["status"], "wait")
        self.assertEqual(livecheck.summary(r)["zone_status"]["label"], "Not reached yet (wait)")
        self.assertIn("Zone: Not reached yet (wait)", livecheck.format_text(r))


if __name__ == "__main__":
    unittest.main()
