"""Real-mode server paths of the "Analyze a stock" tab (DESIGN 10.4): GET /api/search, POST /api/analyze as a
background job (local) and inline (hosted, api/index.py), /api/chart with interval 1d / 15m / 5m and smc=1, and
smc_filter passed through POST /api/pick.

Offline: bars from tests/fixtures/market (NSETRADER_FIXTURES), NSE / Google News answers from the captured
fixtures through tests.test_analyze.StockNet, clock pinned to 24-Nov-2026 10:00 IST.
"""

import http.client
import importlib.util
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import HTTPServer

from nsetrader import analyze as A
from nsetrader import net
from tests.test_analyze import MARKET, NOW, StockNet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = "nse-finder.vercel.app"
_ENV = ("NSETRADER_NOW", "NSETRADER_FIXTURES", "NSETRADER_PROVIDERS", "NSETRADER_CACHE")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = _load("nsetrader_app_server_analyze", os.path.join(ROOT, "app", "server.py"))


class _Env(object):
    @classmethod
    def offline_on(cls):
        cls.saved = {k: os.environ.get(k) for k in _ENV}
        cls.cache = tempfile.mkdtemp(prefix="analyze-server-")
        os.environ.update(NSETRADER_NOW=NOW, NSETRADER_FIXTURES=MARKET, NSETRADER_CACHE=cls.cache)
        os.environ.pop("NSETRADER_PROVIDERS", None)
        cls.real_fetch = net.fetch
        cls.net = StockNet()
        net.fetch = cls.net

    @classmethod
    def offline_off(cls):
        net.fetch = cls.real_fetch
        for k, v in cls.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.cache, ignore_errors=True)


class RealLocal(_Env, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.offline_on()
        cls.httpd = server.make_server(port=0, mock=False)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.offline_off()

    def call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {"Host": "127.0.0.1:%d" % self.port}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers.update({"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % self.port})
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        doc = json.loads(res.read() or b"null")
        conn.close()
        return res.status, doc

    def run_job(self, body, limit=60):
        status, doc = self.call("POST", "/api/analyze", body)
        self.assertEqual(status, 200, doc)
        self.assertEqual(set(doc), {"job_id"})
        stages = []
        end = time.time() + limit
        while time.time() < end:
            status, snap = self.call("GET", "/api/job/%s" % doc["job_id"])
            self.assertEqual(status, 200)
            stages.append(snap["progress"]["stage"])
            if snap["state"] in ("done", "error"):
                return snap, stages
            time.sleep(0.05)
        self.fail("the analysis job did not finish in %d s" % limit)

    # ---- /api/search
    def test_search(self):
        status, doc = self.call("GET", "/api/search?q=tata%20motors")
        self.assertEqual(status, 200)
        self.assertEqual(doc["query"], "tata motors")
        self.assertEqual([r["symbol"] for r in doc["results"]][:2], ["TMCV.NS", "TMPV.NS"])
        for r in doc["results"]:
            for k in ("symbol", "name", "industry", "match", "score"):
                self.assertIn(k, r)
        status, doc = self.call("GET", "/api/search?q=m%26m&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(doc["results"][0]["symbol"], "M&M.NS")
        self.assertLessEqual(len(doc["results"]), 2)
        status, doc = self.call("GET", "/api/search?q=qqxqzz")
        self.assertEqual((status, doc["results"]), (200, []))
        status, doc = self.call("GET", "/api/search?q=r")
        self.assertEqual((status, doc["field"]), (400, "q"))
        status, doc = self.call("GET", "/api/search?q=tcs&limit=99")
        self.assertEqual((status, doc["field"]), (400, "limit"))

    # ---- /api/analyze (a background job, like /api/pick)
    def test_analyze_job(self):
        snap, stages = self.run_job({"query": "reliance"})
        self.assertEqual(snap["state"], "done", snap.get("error"))
        r = snap["result"]
        self.assertEqual(tuple(r), A.KEYS)
        self.assertTrue(r["ok"])
        self.assertEqual(r["symbol"], "RELIANCE.NS")
        self.assertTrue(r["odds"]["available"])
        self.assertEqual(r["odds"]["query"]["horizon"], "1w")
        self.assertTrue(set(stages) <= set(A.STAGES) | {"Queued"}, stages)

    def test_analyze_symbol_with_question(self):
        snap, _ = self.run_job({"symbol": "M&M.NS", "target_pct": 3, "horizon": "2w"})
        self.assertEqual(snap["state"], "done", snap.get("error"))
        q = snap["result"]["odds"]["query"]
        self.assertEqual((q["pct"], q["horizon"], q["default"]), (3, "2w", False))
        self.assertEqual(snap["result"]["symbol"], "M&M.NS")

    def test_analyze_choice_and_not_found(self):
        snap, _ = self.run_job({"query": "tata motors"})
        self.assertEqual(snap["state"], "done")
        r = snap["result"]
        self.assertEqual((r["ok"], r["reason"]), (False, "ambiguous"))
        self.assertEqual([a["symbol"] for a in r["alternatives"]], ["TMCV.NS", "TMPV.NS"])
        snap, _ = self.run_job({"query": "qqxqzz"})
        self.assertEqual((snap["result"]["ok"], snap["result"]["reason"]), (False, "not_found"))

    def test_analyze_validation(self):
        for body, field in (({"query": "x"}, "query"), ({"query": "tcs", "target_pct": 80}, "target_pct"),
                            ({"query": "tcs", "horizon": "10y"}, "horizon"), ({"symbol": "TCS.BO"}, "symbol")):
            status, doc = self.call("POST", "/api/analyze", body)
            self.assertEqual((status, doc.get("field")), (400, field), body)

    # ---- /api/chart with SMC
    def test_chart_smc_real(self):
        status, doc = self.call("GET", "/api/chart?symbol=RELIANCE.NS&interval=1d&bars=260&smc=1")
        self.assertEqual(status, 200, doc)
        self.assertEqual(len(doc["bars"]), 260)
        s = doc["smc"]
        self.assertTrue(s["available"], s)
        self.assertIsInstance(s["drawables"], list)
        self.assertTrue(s["drawables"])
        self.assertIn("did not improve the odds", s["evidence_note"])
        times = {b["time"] for b in doc["bars"]}
        for d in s["drawables"]:
            if d["type"] == "marker":
                self.assertIn(d["time"], times)
        status, doc = self.call("GET", "/api/chart?symbol=M%26M.NS&interval=5m&bars=150&smc=1")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["smc"].get("smc_interval"), "15m")
        status, doc = self.call("GET", "/api/chart?symbol=TCS.NS&interval=15m&bars=120")
        self.assertEqual(status, 200)
        self.assertNotIn("smc", doc)                                        # unchanged without smc=1

    # ---- /api/pick passes smc_filter to the picker
    def test_pick_smc_filter_real(self):
        body = {"capital": 500000, "pct": 4, "period": "2w", "risk_amount": 20000, "universe": "custom",
                "symbols": "RELIANCE.NS,TCS.NS", "smc_filter": True}
        status, doc = self.call("POST", "/api/pick", body)
        self.assertEqual(status, 200, doc)
        end = time.time() + 120
        snap = None
        while time.time() < end:
            _s, snap = self.call("GET", "/api/job/%s" % doc["job_id"])
            if snap["state"] in ("done", "error"):
                break
            time.sleep(0.1)
        self.assertEqual(snap["state"], "done", snap.get("error"))
        res = snap["result"]
        self.assertTrue(res["inputs"].get("smc_filter"))
        self.assertTrue(any("SMC filter" in w for w in res["warnings"]), res["warnings"])
        self.assertFalse(any("not available in this engine" in w for w in res["warnings"]))


class Hosted(_Env, unittest.TestCase):
    """api/index.py (Vercel): /api/analyze runs inside the request and answers with the finished job."""

    @classmethod
    def setUpClass(cls):
        cls.offline_on()
        cls.entry = _load("nsetrader_vercel_entry_analyze", os.path.join(ROOT, "api", "index.py"))
        cls.httpd = HTTPServer(("127.0.0.1", 0), cls.entry.handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.offline_off()

    def post(self, path, body, origin="https://" + HOST, site="same-origin"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        headers = {"Host": HOST, "Origin": origin, "Content-Type": "application/json"}
        if site:
            headers["Sec-Fetch-Site"] = site
        conn.request("POST", path, body=json.dumps(body).encode("utf-8"), headers=headers)
        res = conn.getresponse()
        doc = json.loads(res.read() or b"null")
        conn.close()
        return res.status, doc

    def test_analyze_inline(self):
        status, doc = self.post("/api/analyze", {"query": "m&m", "target_pct": 4})
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["state"], "done", doc.get("error"))
        self.assertTrue(doc["job_id"])
        r = doc["result"]
        self.assertEqual(tuple(r), A.KEYS)
        self.assertEqual((r["symbol"], r["odds"]["query"]["pct"]), ("M&M.NS", 4))
        status, doc = self.post("/api/analyze", {"query": "tata motors"})
        self.assertEqual((status, doc["state"], doc["result"]["reason"]), (200, "done", "ambiguous"))

    def test_search_and_csrf(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("GET", "/api/search?q=hul", headers={"Host": HOST})
        res = conn.getresponse()
        doc = json.loads(res.read())
        conn.close()
        self.assertEqual(res.status, 200)
        self.assertEqual(doc["results"][0]["symbol"], "HINDUNILVR.NS")
        status, _doc = self.post("/api/analyze", {"query": "reliance"}, origin="https://evil.example", site=None)
        self.assertEqual(status, 403)
        status, _doc = self.post("/api/analyze", {"query": "reliance"}, site="cross-site")
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
