"""python3 -m nsetrader ...: every subcommand offline (fixtures, pinned clock); live checks with NSETRADER_LIVE=1."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from nsetrader import PROJECT_ROOT, cli, data, market, net

MARKET = os.path.join(PROJECT_ROOT, "tests", "fixtures", "market")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if not k.startswith("NSETRADER_")}
        env.update({"NSETRADER_CACHE": self.tmp, "NSETRADER_FIXTURES": MARKET, "NSETRADER_NOW": "2026-11-24 10:00"})
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        data.reset_breakers(memory_only=True)
        market.reload_holidays()
        self.nonet = [mock.patch.object(net, "fetch", side_effect=AssertionError("network")),
                      mock.patch.object(net, "fetch_json", side_effect=AssertionError("network"))]

    def tearDown(self):
        self.env.stop()
        data.reset_breakers(memory_only=True)
        market.reload_holidays()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *argv, network=False):
        out, err = io.StringIO(), io.StringIO()
        patches = [] if network else self.nonet
        for p in patches:
            p.start()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(list(argv))
        finally:
            for p in patches:
                p.stop()
        return code, out.getvalue(), err.getvalue()


class TestCommands(CliCase):
    def test_status(self):
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("Holiday: Prakash Gurpurb Sri Guru Nanak Dev", out)
        self.assertIn("Wed 25 Nov 2026 09:15 IST", out)
        self.assertIn("flat by 15:05", out)          # until 2026-12-04 (closing auction)
        code, out, _ = self.run_cli("status", "--json")
        st = json.loads(out)
        self.assertEqual(st["state"], "holiday")
        self.assertIn("providers", st)
        self.assertIn("fixture", st["providers"])

    def test_status_open_shows_flat_by_countdown(self):
        os.environ["NSETRADER_NOW"] = "2026-11-25 14:00"
        code, out, _ = self.run_cli("status")
        self.assertIn("Entry window: open", out)
        self.assertIn("Flat by 15:05 in 65 min", out)
        os.environ["NSETRADER_NOW"] = "2026-12-08 14:00"
        code, out, _ = self.run_cli("status")
        self.assertIn("Flat by 15:15 in 75 min", out)

    def test_holidays(self):
        code, out, _ = self.run_cli("holidays", "--year", "2026")
        self.assertEqual(code, 0)
        self.assertIn("Tue 24 Nov 2026  Prakash Gurpurb Sri Guru Nanak Dev", out)
        self.assertIn("Thu 15 Jan 2026  Municipal Corporation Election - Maharashtra", out)
        self.assertIn("Muhurat", out)
        code, out, _ = self.run_cli("holidays", "--year", "2027")
        self.assertIn("NSE has not published the 2027 holiday list yet", out)
        code, out, _ = self.run_cli("holidays", "--year", "2026", "--json")
        doc = json.loads(out)
        self.assertEqual((doc["year"], doc["known"], len(doc["holidays"])), (2026, True, 20))
        self.assertEqual(doc["holidays"][-2], {"date": "2026-11-24", "name": "Prakash Gurpurb Sri Guru Nanak Dev",
                                               "weekday": "Tuesday"})

    def test_holidays_refresh(self):
        payload = {"CM": [{"tradingDate": "26-Jan-2027", "weekDay": "Tuesday", "description": "Republic Day"}]}
        with mock.patch.object(net, "fetch_json", return_value=payload):
            code, out, _ = self.run_cli("holidays", "--year", "2027", "--refresh", network=True)
        self.assertEqual(code, 0)
        self.assertIn("Refreshed from NSE", out)
        self.assertIn("Tue 26 Jan 2027  Republic Day", out)

    def test_universe(self):
        code, out, _ = self.run_cli("universe", "--name", "nifty50", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn("nifty50: 50 symbols", out)
        self.assertIn("... 45 more", out)
        code, out, _ = self.run_cli("universe", "--name", "nifty200", "--json")
        rows = json.loads(out)
        self.assertEqual(len(rows), 200)
        self.assertIn("M&M.NS", {r["symbol"] for r in rows})

    def test_chart(self):
        code, out, _ = self.run_cli("chart", "M&M.NS", "--bars", "3")
        self.assertEqual(code, 0)
        self.assertIn("M&M.NS  1d bars", out)
        self.assertIn("provider: fixture", out)
        self.assertIn("Mon 23 Nov 2026", out)
        self.assertIn("₹3,487.40", out)                 # 23 Nov close from the bhavcopy
        self.assertIn("26,93,707", out)                 # Indian grouping for volume
        self.assertIn("Not investment advice", out)
        code, out, _ = self.run_cli("chart", "TCS.NS", "--interval", "5m", "--days", "3", "--json")
        s = data.Series.from_dict(json.loads(out))
        self.assertEqual((s.symbol, s.interval, s.provider), ("TCS.NS", "5m", "fixture"))
        code, out, _ = self.run_cli("chart", "NIFTY 50", "--bars", "1")
        self.assertIn("NIFTY 50  1d bars", out)
        self.assertIn("₹25,349.65", out)

    def test_quote(self):
        code, out, _ = self.run_cli("quote", "tcs")
        self.assertEqual(code, 0)
        self.assertIn("TCS.NS  ₹2,460.00  +3.53% vs previous close ₹2,376.20", out)
        self.assertIn("IST", out)
        code, out, _ = self.run_cli("quote", "TCS.NS", "--json")
        self.assertEqual(json.loads(out)["provider"], "fixture")

    def test_providers(self):
        code, out, _ = self.run_cli("providers")
        self.assertEqual(code, 0)
        self.assertIn("Provider order: fixture", out)
        code, out, _ = self.run_cli("providers", "--json")
        doc = json.loads(out)
        self.assertIn("yahoo", doc["providers"])
        self.assertIn("source", doc["ca_bundle"])

    def test_capture_writes_fixtures(self):
        out_dir = os.path.join(self.tmp, "cap")
        code, out, err = self.run_cli("capture", "--symbols", "TCS.NS,M&M", "--index", "NIFTY 50",
                                      "--interval", "1d", "--days", "60", "--out", out_dir, "--quiet")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(sorted(os.listdir(out_dir)), ["M&M.NS_1d.json.gz", "NIFTY_50_1d.json.gz", "TCS.NS_1d.json.gz"])
        s = data.read_fixture(os.path.join(out_dir, "M&M.NS_1d.json.gz"))
        self.assertEqual(s.symbol, "M&M.NS")
        self.assertIn("Captured 3 of 3 series", out)
        code, out, _ = self.run_cli("capture", "--symbols", "NOPE", "--interval", "1d", "--days", "10",
                                    "--out", out_dir, "--quiet")
        self.assertEqual(code, 1)
        self.assertIn("FAILED NOPE.NS", out)

    def test_providers_yahoo_not_used_by_default(self):
        del os.environ["NSETRADER_FIXTURES"]
        with mock.patch.object(cli, "_probe", side_effect=lambda n: ("ok", "probed " + n, 0.0)) as probe:
            code, out, _ = self.run_cli("providers", "--check")
        self.assertEqual(code, 0)
        self.assertIn("Provider order: moneycontrol", out)
        self.assertRegex(out, r"yahoo\s+not used\s+not used by default")
        self.assertNotIn("yahoo", [c.args[0] for c in probe.call_args_list])
        os.environ["NSETRADER_PROVIDERS"] = "yahoo,moneycontrol"
        with mock.patch.object(cli, "_probe", side_effect=lambda n: ("ok", "probed " + n, 0.0)) as probe:
            self.run_cli("providers", "--check")
        self.assertIn("yahoo", [c.args[0] for c in probe.call_args_list])

    def test_livecheck(self):
        args = ("livecheck", "HDFCBANK.NS", "--entry", "818.95", "--stop", "812.6", "--target", "827.1", "--mode",
                "intraday", "--since", "2026-11-17T10:15:00+05:30", "--valid-until", "2026-11-17T10:30:00+05:30",
                "--now", "2026-11-17 10:16")
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        self.assertIn("LIVE CHECK HDFCBANK.NS: CONFIRMED", out)
        self.assertIn("not a forecast", out)
        code, out, err = self.run_cli(*(args + ("--json",)))
        self.assertEqual(json.loads(out)["verdict"], "confirmed")
        plan = json.dumps({"mode": "intraday", "entry": 818.95, "stop": 812.6, "target": 827.1,
                           "session_date": "2026-11-17", "since": "2026-11-17T10:15:00+05:30",
                           "valid_until": "2026-11-17T10:30:00+05:30"})
        code, out, err = self.run_cli("livecheck", "HDFCBANK.NS", "--plan", plan, "--now", "2026-11-17 10:16", "--json")
        self.assertEqual(json.loads(out)["verdict"], "confirmed")
        code, _, err = self.run_cli("livecheck", "HDFCBANK.NS", "--entry", "818")
        self.assertEqual(code, 2)
        code, _, err = self.run_cli("livecheck", "HDFCBANK.NS", "--entry", "800", "--stop", "810", "--target", "820")
        self.assertEqual(code, 1)
        self.assertIn("stop < entry < target", err)

    def test_news_and_news_picks_text(self):
        from nsetrader import newspicks, picker
        doc = {"ok": True, "source": "The Economic Times", "hours": 24, "engine": "lexicon",
               "engine_reason": "no GEMINI_API_KEY set", "macro": {"label": "neutral", "risk_score": 0.0,
                                                                   "sector_tilts": {}},
               "world": {"count": 1, "label": "neutral", "sentiment": 0.0,
                         "items": [{"title": "Oil steadies", "published": "2026-12-01T16:00:00+05:30",
                                    "label": "neutral", "sentiment": 0.0}]},
               "india": {"count": 0, "items": []}, "notes": [], "note": newspicks.LEXICON_NOTE % "no key",
               "disclaimer": "D"}
        with mock.patch.object(newspicks, "market_news", lambda **kw: doc):
            code, out, _ = self.run_cli("news", "--quiet")
        self.assertEqual(code, 0)
        self.assertIn("read by the lexicon; Gemini not used: no GEMINI_API_KEY set", out)
        self.assertIn("Oil steadies", out)
        sug = {"source": "The Economic Times", "universe": "custom", "hours": 48, "engine": "lexicon",
               "engine_reason": "no key", "symbols": ["TITAN.NS"], "note": "N", "disclaimer": "D",
               "candidates": [{"symbol": "TITAN.NS", "basis": ["company news"], "rank_score": 0.4, "reason": "R"}]}
        seen = {}

        def fake_pick(*a, **kw):
            seen.update(kw)
            return {"stub": True}
        with mock.patch.object(newspicks, "suggest", lambda *a, **k: sug), \
                mock.patch.object(picker, "pick", fake_pick), mock.patch.object(picker, "format_text", lambda r: "PLAN"):
            code, out, _ = self.run_cli("news-picks", "--symbols", "TITAN.NS", "--capital", "5L", "--pct", "8",
                                        "--period", "2w", "--risk", "30k", "--quiet")
        self.assertEqual(code, 0)
        self.assertIn("TITAN.NS", out)
        self.assertIn("PLAN", out)
        self.assertEqual(seen["symbols"], ["TITAN.NS"])
        self.assertEqual(seen["risk_amount"], 30000.0)

    def test_us_delegates(self):
        fix = os.path.join(PROJECT_ROOT, "tests", "fixtures", "us")
        code, out, err = self.run_cli("us", "--offline", fix, "--symbols", "AAPL", "TMO", "--now", "2026-12-01 10:00",
                                      "--json", "--quiet")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["kind"], "us-pick")
        code, out, _ = self.run_cli("us", "status", "--now", "2026-12-01 10:00")
        self.assertEqual(code, 0)
        self.assertIn("NYSE", out)

    @unittest.skipIf(importlib.util.find_spec("nsetrader.picker") is not None, "the picker exists now")
    def test_pick_stub(self):
        code, _, err = self.run_cli("pick", "--capital", "100000", "--pct", "3", "--period", "1w")
        self.assertEqual(code, 2)
        self.assertIn("not built yet", err)

    def test_friendly_errors(self):
        code, _, err = self.run_cli("chart", "TCS.BO")
        self.assertEqual(code, 1)
        self.assertIn("BSE", err)
        code, _, err = self.run_cli("chart", "NOPE.NS")
        self.assertEqual(code, 1)
        self.assertIn("No data", err)
        code, _, err = self.run_cli("universe", "--name", "sensex")
        self.assertEqual(code, 1)
        self.assertIn("unknown universe", err)
        code, _, err = self.run_cli()
        self.assertEqual(code, 2)

    def test_module_entry_point(self):
        env = dict(os.environ)
        p = subprocess.run([sys.executable, "-m", "nsetrader", "status", "--json"], cwd=PROJECT_ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["date"], "2026-11-24")


@unittest.skipUnless(LIVE, "live network checks need NSETRADER_LIVE=1")
class TestLive(CliCase):
    def setUp(self):
        super().setUp()
        del os.environ["NSETRADER_FIXTURES"]
        del os.environ["NSETRADER_NOW"]

    def test_providers_check(self):
        code, out, _ = self.run_cli("providers", "--check", network=True)
        self.assertEqual(code, 0)
        self.assertIn("moneycontrol", out)
        self.assertIn("check: ok", out)

    def test_chart_and_quote_live(self):
        code, out, err = self.run_cli("chart", "BAJAJ-AUTO.NS", "--interval", "5m", "--bars", "3", network=True)
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("quote", "M&M.NS", network=True)
        self.assertEqual(code, 0, err)
        self.assertIn("₹", out)


if __name__ == "__main__":
    unittest.main()
