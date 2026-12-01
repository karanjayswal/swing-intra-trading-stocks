"""The Vercel entry point (api/index.py) driven the way Vercel's Python runtime drives it: a plain
http.server.HTTPServer with the `handler` class, requests arriving with the deployment's Host.

Offline: the pick runs on tests/fixtures/market with the clock pinned.
"""
import base64
import http.client
import importlib.util
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import HTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = "nse-finder.vercel.app"


def _load_entry():
    spec = importlib.util.spec_from_file_location("nsetrader_vercel_entry", os.path.join(ROOT, "api", "index.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VercelEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entry = _load_entry()
        cls.httpd = HTTPServer(("127.0.0.1", 0), cls.entry.handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()
        cls.cache = tempfile.mkdtemp(prefix="nsetrader-vercel-test-")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.cache, ignore_errors=True)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        h = {"Host": HOST}
        h.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=h)
        res = conn.getresponse()
        out = res.read()
        conn.close()
        return res, out

    def env(self, **extra):
        e = {"NSETRADER_FIXTURES": os.path.join(ROOT, "tests", "fixtures", "market"),
             "NSETRADER_NOW": "2026-11-24 10:00", "NSETRADER_CACHE": self.cache}
        e.update(extra)
        return mock.patch.dict(os.environ, e)

    def test_hosted_server_object(self):
        self.assertTrue(self.entry.SERVER.hosted)
        self.assertFalse(self.entry.SERVER.mock)

    def test_page_and_static_with_the_deployment_host(self):
        res, body = self.request("GET", "/")
        self.assertEqual(res.status, 200)
        self.assertIn(b"<html", body.lower())
        res, _ = self.request("GET", "/static/app.js")
        self.assertEqual(res.status, 200)
        self.assertIn("javascript", res.getheader("Content-Type"))

    def test_rewritten_path_is_restored(self):
        # if Vercel hands the function the rewritten URL, the original path comes back from __path
        res, body = self.request("GET", "/api/index?__path=/api/holidays&year=2026")
        self.assertEqual(res.status, 200)
        doc = json.loads(body)
        self.assertEqual(doc["year"], 2026)
        self.assertTrue(any(h["date"] == "2026-11-24" for h in doc["holidays"]))
        res, body = self.request("GET", "/api/index?__path=/")
        self.assertEqual(res.status, 200)
        self.assertIn(b"<html", body.lower())

    def test_source_files_are_not_served(self):
        for path in ("/nsetrader/picker.py", "/app/server.py", "/static/../server.py", "/README.md"):
            res, _ = self.request("GET", path)
            self.assertEqual(res.status, 404, path)

    def test_cross_site_post_is_refused(self):
        with self.env():
            res, body = self.request("POST", "/api/pick", {"capital": 50000, "pct": 2, "period": "intraday"},
                                     {"Origin": "https://evil.example"})
        self.assertEqual(res.status, 403)
        res, _ = self.request("POST", "/api/pick", {"capital": 50000, "pct": 2, "period": "1w"},
                              {"Origin": "https://" + HOST, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(res.status, 403)

    def test_pick_runs_inside_the_request(self):
        with self.env():
            res, body = self.request("POST", "/api/pick",
                                     {"capital": 500000, "pct": 8, "period": "2w", "risk_amount": 30000,
                                      "universe": "custom", "symbols": "TITAN.NS,INDIGO.NS,BEL.NS"},
                                     {"Origin": "https://" + HOST, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(res.status, 200, body[:300])
        doc = json.loads(body)
        self.assertIn(doc["state"], ("done", "error"))
        self.assertTrue(doc["job_id"])
        self.assertEqual(doc["state"], "done", doc.get("error"))
        result = doc["result"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "swing")
        self.assertEqual(result["inputs"]["risk_amount"], 30000)

    def test_news_picks_and_us_pick_run_inside_the_request(self):
        import functools
        import nsetrader.us as us
        from nsetrader import newspicks
        sug = {"ok": True, "kind": "news_picks", "symbols": ["TITAN.NS", "BEL.NS"], "candidates": [],
               "counts": {}, "note": newspicks.NOTE, "disclaimer": "d"}
        hdr = {"Origin": "https://" + HOST, "Sec-Fetch-Site": "same-origin"}
        with self.env(NSETRADER_GEMINI="0"), mock.patch.object(newspicks, "suggest", lambda *a, **k: sug):
            res, body = self.request("POST", "/api/news-picks", {"capital": 500000, "pct": 8, "period": "2w",
                                                                "risk_amount": 30000}, hdr)
        self.assertEqual(res.status, 200, body[:300])
        doc = json.loads(body)
        self.assertEqual(doc["state"], "done", doc.get("error"))
        self.assertEqual(doc["result"]["pick"]["inputs"]["symbols"], ["TITAN.NS", "BEL.NS"])
        fix = os.path.join(ROOT, "tests", "fixtures", "us")
        seen = {}
        real = us.recommend

        def rec(**kw):
            seen.update(kw)
            return real(offline=fix, **kw)
        with self.env(NSETRADER_US_NOW="2026-12-01 10:00"), mock.patch.object(us, "recommend", rec):
            res, body = self.request("POST", "/api/us-pick", {"capital_usd": 10000, "target_pct": 5, "horizon": "2w",
                                                             "symbols": ["AAPL", "TMO"]}, hdr)
        self.assertEqual(res.status, 200, body[:300])
        doc = json.loads(body)
        self.assertEqual(doc["state"], "done", doc.get("error"))
        self.assertEqual(doc["result"]["kind"], "us-pick")
        self.assertEqual(seen["deadline_s"], 240.0)              # the hosted budget under the 300 s ceiling

    def test_access_key(self):
        with mock.patch.dict(os.environ, {"NSETRADER_ACCESS_KEY": "s3cret-key"}):
            res, _ = self.request("GET", "/")
            self.assertEqual(res.status, 401)
            self.assertIn("Basic", res.getheader("WWW-Authenticate") or "")
            bad = base64.b64encode(b"me:wrong").decode()
            res, _ = self.request("GET", "/", headers={"Authorization": "Basic " + bad})
            self.assertEqual(res.status, 401)
            good = base64.b64encode(b"anyone:s3cret-key").decode()
            res, body = self.request("GET", "/api/holidays?year=2026", headers={"Authorization": "Basic " + good})
            self.assertEqual(res.status, 200)
        res, _ = self.request("GET", "/")                      # no key configured: open
        self.assertEqual(res.status, 200)


class VercelConfigTest(unittest.TestCase):
    def test_vercel_json(self):
        with open(os.path.join(ROOT, "vercel.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["outputDirectory"], "public")          # never the project root (source files)
        fn = cfg["functions"]["api/index.py"]
        self.assertLessEqual(fn["maxDuration"], 300)                 # Hobby plan maximum
        for part in ("tests/**", "docs/**", ".claude/**"):
            self.assertIn(part, fn["excludeFiles"])
        self.assertEqual(cfg["rewrites"][0]["source"], "/(.*)")
        self.assertTrue(cfg["rewrites"][0]["destination"].startswith("/api/index"))

    def test_public_holds_no_source(self):
        files = os.listdir(os.path.join(ROOT, "public"))
        self.assertTrue(all(not f.endswith((".py", ".pem", ".json", ".md")) for f in files), files)


if __name__ == "__main__":
    unittest.main()
