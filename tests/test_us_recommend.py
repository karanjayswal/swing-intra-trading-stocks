"""nsetrader.us.recommend(): the result shape on fixtures with a pinned clock, honesty text, the
no-best path, the time budget, format_text and the CLI."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from nsetrader import DISCLAIMER, PROJECT_ROOT
from nsetrader.us import cli, format_text, prices, recommend

FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "us")
SYMS = ["AAPL", "ABBV", "TMO", "DUK", "MSFT"]
NOW = "2026-12-01 10:00"
LIVE = os.environ.get("NSETRADER_LIVE") == "1"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NSETRADER_CACHE": self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_fix(self, **kw):
        args = dict(capital_usd=10000, target_pct=5, horizon="2w", symbols=SYMS, now=NOW, offline=FIX)
        args.update(kw)
        return recommend(**args)


PICK_KEYS = {"rank", "ticker", "name", "sector", "cik", "last", "setup", "entry", "stop", "target", "qty", "position",
             "probability", "duration", "reward_risk", "expected_usd", "expected_usd_note", "reasons", "signals",
             "verdict", "history", "warnings", "recommended", "not_recommended_reason"}


class TestShape(Case):
    def test_result_shape(self):
        r = self.run_fix()
        self.assertEqual(r["kind"], "us-pick")
        self.assertIsNotNone(r["best"])
        self.assertEqual(r["best"]["ticker"], "TMO")
        self.assertEqual([p["ticker"] for p in r["alternatives"]], ["ABBV", "AAPL"])
        for p in [r["best"]] + r["alternatives"]:
            self.assertEqual(set(p), PICK_KEYS)
            self.assertTrue(p["recommended"])
            self.assertIsInstance(p["qty"], int)
            self.assertGreater(p["qty"], 0)
            self.assertLessEqual(p["position"]["max_loss"], r["query"]["risk_usd"])
            self.assertLessEqual(p["position"]["value"], r["query"]["capital_usd"])
            self.assertLess(p["stop"]["price"], p["entry"]["price"])
            self.assertLess(p["entry"]["price"], p["target"]["price"])
            self.assertGreaterEqual(p["reward_risk"], 1.0)
            pr = p["probability"]
            self.assertRegex(pr["text"], r"^(about \d+%|under 3%|over 97%)$")
            self.assertEqual(pr["horizon"], "2 weeks (10 sessions)")
            self.assertIsNotNone(pr["base_rate"])
            self.assertIn("not a promise", pr["statement"])
            self.assertIn("Base rate", pr["statement"])
            self.assertEqual(set(p["signals"]), {"technical", "fundamentals", "copycat", "news"})
            self.assertIn("score", p["signals"]["fundamentals"])
            self.assertIn("coverage", p["signals"]["fundamentals"])
            self.assertIn(p["verdict"]["label"], ("Bullish", "Neutral", "Bearish"))
            self.assertIn("never changes the probability", p["verdict"]["text"])
            self.assertTrue(p["duration"]["text"])
            self.assertIn("SEC Section 31", p["position"]["fees"]["note"])
        aapl = r["alternatives"][1]
        self.assertEqual(aapl["signals"]["fundamentals"]["score"], 80)
        self.assertEqual(aapl["signals"]["copycat"]["items"][0]["status"], "UNCHANGED")
        self.assertEqual(aapl["signals"]["news"]["total"], 4)
        self.assertFalse(r["best"]["signals"]["fundamentals"]["available"])   # no TMO facts in the fixtures

        d = r["data"]
        self.assertEqual((d["requested"], d["loaded"], d["analysed"]), (5, 5, 5))
        self.assertEqual(d["providers"], {"fixture": 5})
        self.assertEqual(d["as_of"]["session"], "2026-11-30")
        self.assertTrue(d["as_of"]["et"].startswith("2026-11-30T16:00-05:00"))
        self.assertTrue(d["as_of"]["ist"].startswith("2026-12-01T02:30+05:30"))
        self.assertFalse(d["partial"])
        self.assertEqual(r["market_status"]["state"], "open")
        self.assertEqual(r["plan_window"]["start"], "2026-12-01")
        self.assertEqual(r["plan_window"]["end"], "2026-12-14")
        self.assertTrue(r["disclaimer"].startswith(DISCLAIMER))
        self.assertIn("not a SEC- or FINRA-registered", r["disclaimer"])
        self.assertIn("Liberalised Remittance Scheme", r["notes"]["lrs"])
        self.assertTrue(any("NYSE is open now" in w for w in r["warnings"]))
        json.dumps(r)   # JSON-serialisable for the server

    def test_deterministic(self):
        a, b = self.run_fix(), self.run_fix()
        for k in ("best", "alternatives", "base_rate"):
            self.assertEqual(json.dumps(a[k], sort_keys=True), json.dumps(b[k], sort_keys=True))

    def test_signals_never_change_probabilities(self):
        a = self.run_fix()
        b = self.run_fix(signals=())
        pa = {p["ticker"]: p["probability"]["p"] for p in [a["best"]] + a["alternatives"]}
        pb = {p["ticker"]: p["probability"]["p"] for p in [b["best"]] + b["alternatives"]}
        self.assertEqual(pa, pb)
        self.assertIsNone(b["best"]["signals"]["fundamentals"])

    def test_risk_pct_and_amount(self):
        r = self.run_fix(risk_pct=0.5)
        self.assertEqual((r["query"]["risk_usd"], r["query"]["risk_source"]), (50.0, "pct"))
        r = self.run_fix(risk_usd="150", risk_pct=0.5)            # dollars win
        self.assertEqual((r["query"]["risk_usd"], r["query"]["risk_source"]), (150.0, "amount"))
        r = self.run_fix(risk_usd=2000)
        self.assertTrue(any("more than 10%" in w for w in r["warnings"]))

    def test_closed_market_plans_next_session(self):
        r = self.run_fix(now="2026-11-28 11:00")                  # Saturday after Thanksgiving
        self.assertEqual(r["market_status"]["state"], "closed")
        self.assertEqual(r["data"]["as_of"]["session"], "2026-11-27")
        self.assertEqual(r["plan_window"]["start"], "2026-11-30")
        self.assertTrue(r["plan_window"]["first_open"]["ist"].startswith("2026-11-30T20:00"))

    def test_no_best(self):
        r = self.run_fix(risk_usd=5)                              # one share risks more than $5 everywhere
        self.assertIsNone(r["best"])
        self.assertIn("No candidate passes", r["no_best_reason"])
        self.assertTrue(r["alternatives"])
        for p in r["alternatives"]:
            self.assertFalse(p["recommended"])
            self.assertIn("risk budget", p["not_recommended_reason"])
        self.assertIn("No best stock", format_text(r))

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            self.run_fix(horizon="intraday")
        with self.assertRaises(ValueError):
            self.run_fix(capital_usd=0)
        with self.assertRaises(ValueError):
            self.run_fix(target_pct=0)

    def test_deadline_gives_partial_result(self):
        real = prices.load

        def slow(t, **kw):
            if t != "AAPL":
                time.sleep(3)
            return real(t, **kw)

        with mock.patch("nsetrader.us.pick.prices.load", side_effect=slow):
            t0 = time.time()
            r = self.run_fix(deadline_s=1.5, workers=5)
        self.assertLess(time.time() - t0, 3.0)
        self.assertTrue(r["data"]["partial"])
        self.assertTrue(any(w.startswith("Out of time while loading prices") for w in r["warnings"]))
        self.assertLess(r["data"]["loaded"], 5)

    def test_format_text(self):
        txt = format_text(self.run_fix())
        self.assertIn("BEST  TMO", txt)
        self.assertIn("$", txt)
        self.assertIn("ET (", txt)
        self.assertIn("IST)", txt)
        self.assertIn("not investment advice", txt)
        self.assertNotIn("₹", txt)


class TestCli(Case):
    def test_cli_json_and_status(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--offline", FIX, "--symbols"] + SYMS + ["--now", NOW, "--json", "--quiet"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["best"]["ticker"], "TMO")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["status", "--now", "2026-12-25 10:00"]), 0)
        self.assertIn("Christmas", out.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["--horizon", "intraday", "--offline", FIX, "--symbols", "AAPL"]), 2)


@unittest.skipUnless(LIVE, "live network test (NSETRADER_LIVE=1)")
class TestLive(Case):
    def test_live_small(self):
        r = recommend(symbols=["AAPL", "MSFT", "JPM"], deadline_s=120)
        self.assertEqual(r["data"]["loaded"], 3)


if __name__ == "__main__":
    unittest.main()
