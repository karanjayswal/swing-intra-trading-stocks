"""The holdings endpoints (docs/design/holdings.md §6) on the mock server (an in-memory store seeded from
app/mock/holdings_sample.json, views from tests/fixtures/market) and in real mode with a file store and with
no store (hosted without Upstash): list, create, view, update with the edit key, 403 / 404 / 409 / 413 / 503,
CSRF, verify, delete, import."""

import base64
import http.client
import importlib.util
import json
import os
import shutil
import tempfile
import threading
import unittest

from nsetrader import holdingsstore as HS
from tests.test_holdingsimport import zerodha_console

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
DEMO_KEY = "mock-demo-edit-key-0000000000"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = _load("nsetrader_app_server_holdings", os.path.join(ROOT, "app", "server.py"))


class _Server(object):
    MOCK = True

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: os.environ.get(k) for k in ("NSETRADER_FIXTURES", "NSETRADER_PROVIDERS")}
        os.environ["NSETRADER_FIXTURES"] = MARKET
        os.environ["NSETRADER_PROVIDERS"] = "fixture"
        cls.httpd = server.make_server(port=0, mock=cls.MOCK)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for k, v in cls.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def call(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        hdrs = {"Host": "127.0.0.1:%d" % self.port}
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        if data is not None:
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(data))
        hdrs.update(headers or {})
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            doc = json.loads(payload.decode("utf-8"))
        except ValueError:
            doc = payload
        return resp.status, doc


class Mock(_Server, unittest.TestCase):
    def test_list(self):
        st, doc = self.call("GET", "/api/holdings")
        self.assertEqual(st, 200)
        self.assertEqual(doc["storage"]["backend"], "memory")
        ids = [p["id"] for p in doc["portfolios"]]
        self.assertIn("demo2k7fqx", ids)
        self.assertNotIn("edit_hash", json.dumps(doc))
        self.assertIn("anonymous", doc["note"])
        self.assertEqual(self.call("GET", "/api/holdings?limit=0")[0], 400)

    def test_view(self):
        st, doc = self.call("GET", "/api/holdings/demo2k7fqx")
        self.assertEqual(st, 200)
        self.assertEqual(doc["portfolio"]["alias"], HS.alias_for("demo2k7fqx"))
        self.assertEqual(doc["view"]["kind"], "holdings-view")
        self.assertEqual(len(doc["view"]["rows"]), doc["portfolio"]["count"])
        self.assertFalse(doc["cached"])
        self.assertTrue(self.call("GET", "/api/holdings/demo2k7fqx")[1]["cached"])
        st, doc = self.call("GET", "/api/holdings/demo2k7fqx?view=0")
        self.assertIsNone(doc["view"])

    def test_ids(self):
        self.assertEqual(self.call("GET", "/api/holdings/abcdefghij")[0], 404)
        st, doc = self.call("GET", "/api/holdings/..%2F..%2Fx")
        self.assertEqual(st, 400)
        self.assertEqual(doc["field"], "id")
        self.assertEqual(self.call("GET", "/api/holdings/demo2k7fqx/extra")[0], 404)

    def test_create_update_delete(self):
        st, doc = self.call("POST", "/api/holdings", {"holdings": [
            {"symbol": "tcs", "qty": 3, "avg_price": "3,400.50"}, {"symbol": "TCS.NS", "qty": 1, "avg_price": 3500}]})
        self.assertEqual(st, 201, doc)
        pid, key = doc["portfolio"]["id"], doc["edit_key"]
        self.assertEqual(doc["edit_path"], "#holdings/%s/edit/%s" % (pid, key))
        self.assertEqual(doc["merged"], 1)
        self.assertEqual(doc["portfolio"]["holdings"], [{"symbol": "TCS.NS", "qty": 4, "avg_price": 3425.38,
                                                         "buy_date": None}])
        new = {"holdings": [{"symbol": "INFY", "qty": 2, "avg_price": 1500}], "version": 1}
        self.assertEqual(self.call("PUT", "/api/holdings/" + pid, new)[0], 403)              # no key
        self.assertEqual(self.call("PUT", "/api/holdings/" + pid, new, {"X-Edit-Key": "z" * 43})[0], 403)
        st, doc = self.call("PUT", "/api/holdings/" + pid, dict(new, version=9), {"X-Edit-Key": key})
        self.assertEqual(st, 409)
        self.assertEqual(doc["version"], 1)
        st, doc = self.call("PUT", "/api/holdings/" + pid, new, {"X-Edit-Key": key})
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc["portfolio"]["version"], 2)
        self.assertEqual(self.call("POST", "/api/holdings/%s/verify" % pid, None, {"X-Edit-Key": key})[1], {"ok": True})
        self.assertEqual(self.call("POST", "/api/holdings/%s/verify" % pid, None, {"X-Edit-Key": "q" * 30})[1],
                         {"ok": False})
        self.assertEqual(self.call("DELETE", "/api/holdings/" + pid, None, {"X-Edit-Key": "q" * 30})[0], 403)
        self.assertEqual(self.call("DELETE", "/api/holdings/" + pid, None, {"X-Edit-Key": key})[0], 200)
        self.assertEqual(self.call("GET", "/api/holdings/" + pid)[0], 404)

    def test_update_reprices_the_view(self):
        _st, doc = self.call("POST", "/api/holdings", {"holdings": [{"symbol": "SBIN", "qty": 5, "avg_price": 700}]})
        pid, key = doc["portfolio"]["id"], doc["edit_key"]
        self.assertEqual(len(self.call("GET", "/api/holdings/" + pid)[1]["view"]["rows"]), 1)
        self.call("PUT", "/api/holdings/" + pid, {"holdings": [{"symbol": "SBIN", "qty": 5, "avg_price": 700},
                                                              {"symbol": "ITC", "qty": 5, "avg_price": 400}]},
                  {"X-Edit-Key": key})
        st, doc = self.call("GET", "/api/holdings/" + pid)
        self.assertFalse(doc["cached"])
        self.assertEqual(len(doc["view"]["rows"]), 2)

    def test_bad_input_names_the_field(self):
        st, doc = self.call("POST", "/api/holdings", {"holdings": [{"symbol": "TCS", "qty": 1.5, "avg_price": 1}]})
        self.assertEqual(st, 400)
        self.assertEqual(doc["field"], "holdings[0].qty")
        self.assertEqual(self.call("POST", "/api/holdings", {"holdings": []})[1]["field"], "holdings")
        st, doc = self.call("PUT", "/api/holdings/demo2k7fqx", {"holdings": [{"symbol": "TCS", "qty": 1, "avg_price": 1}],
                                                                "version": "x"}, {"X-Edit-Key": DEMO_KEY})
        self.assertEqual((st, doc.get("field")), (400, "version"))

    def test_csrf(self):
        body = {"holdings": [{"symbol": "TCS", "qty": 1, "avg_price": 1}]}
        self.assertEqual(self.call("POST", "/api/holdings", body, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/holdings", body, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.call("DELETE", "/api/holdings/demo2k7fqx", None,
                                   {"X-Edit-Key": DEMO_KEY, "Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("GET", "/api/holdings/demo2k7fqx?view=0")[0], 200)      # still there

    def test_import_xlsx_and_text(self):
        b64 = base64.b64encode(zerodha_console()).decode()
        st, doc = self.call("POST", "/api/holdings/import", {"filename": "holdings.xlsx", "content_b64": b64})
        self.assertEqual(st, 200, doc)
        self.assertTrue(doc["ok"])
        self.assertEqual(len(doc["holdings"]), 3)
        st, doc = self.call("POST", "/api/holdings/import", {"text": "Symbol\tQty\tAvg Price\nTCS\t1\t3000\n"})
        self.assertEqual(doc["holdings"][0]["symbol"], "TCS.NS")
        st, doc = self.call("POST", "/api/holdings/import", {"text": "a,b\n1,2\n", "mapping": {"colour": "a"}})
        self.assertEqual((st, doc["field"]), (400, "mapping"))
        self.assertEqual(self.call("POST", "/api/holdings/import", {"content_b64": "@@@"})[1]["field"], "content_b64")
        self.assertEqual(self.call("POST", "/api/holdings/import", {"filename": "a"})[1]["field"], "content_b64")
        self.assertEqual(self.call("GET", "/api/holdings/import")[0], 405)

    def test_body_limits(self):
        big = json.dumps({"text": "x" * (70 * 1024)}).encode()
        self.assertEqual(self.call("POST", "/api/holdings/import", raw=big)[0], 200)          # import: 3 MB
        self.assertEqual(self.call("POST", "/api/holdings", raw=big)[0], 413)                 # others: 64 KB
        # over 3 MB: refused from the headers alone, before any body is read
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.putrequest("POST", "/api/holdings/import", skip_host=True)
        conn.putheader("Host", "127.0.0.1:%d" % self.port)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(server.HOLDINGS_IMPORT_MAX_BODY + 10))
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual(resp.status, 413)
        self.assertEqual(resp.getheader("Connection"), "close")
        resp.read()
        conn.close()

    def test_targets_endpoint(self):
        st, doc = self.call("GET", "/api/holdings/demo2k7fqx/targets")
        self.assertEqual(st, 200)
        self.assertEqual(doc["targets"], {})                     # mock mode never reads the analyst sites
        self.assertTrue(doc["long_term"])                        # ... but gives the price-only long-term record
        self.assertIn("not a recommendation", doc["long_note"])
        self.assertIn("not a forecast", doc["note"])
        self.assertEqual(self.call("POST", "/api/holdings/demo2k7fqx/targets")[0], 405)
        self.assertEqual(self.call("GET", "/api/holdings/abcdefghij/targets")[0], 404)

    def test_methods(self):
        self.assertEqual(self.call("PATCH", "/api/holdings/demo2k7fqx")[0] in (405, 501), True)
        self.assertEqual(self.call("PUT", "/api/holdings")[0], 405)


class RealFiles(_Server, unittest.TestCase):
    MOCK = False

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="holdings-server-")
        HS.set_store(HS.FileStore(cls.dir))
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        HS.reset_store()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_create_then_view_from_files(self):
        st, doc = self.call("POST", "/api/holdings", {"holdings": [{"symbol": "RELIANCE", "qty": 4, "avg_price": 1200}]})
        self.assertEqual(st, 201, doc)
        pid = doc["portfolio"]["id"]
        self.assertTrue(os.path.isfile(os.path.join(self.dir, pid + ".json")))
        st, doc = self.call("GET", "/api/holdings/" + pid)
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc["view"]["rows"][0]["symbol"], "RELIANCE.NS")
        self.assertIsNotNone(doc["view"]["rows"][0]["value"])
        self.assertEqual(self.call("GET", "/api/holdings")[1]["storage"]["backend"], "file")


class RealNoStore(_Server, unittest.TestCase):
    MOCK = False

    @classmethod
    def setUpClass(cls):
        HS.set_store(HS.NoStore())
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        HS.reset_store()

    def test_not_set_up(self):
        st, doc = self.call("GET", "/api/holdings")
        self.assertEqual(st, 200)
        self.assertFalse(doc["storage"]["ready"])
        self.assertEqual(doc["portfolios"], [])
        st, doc = self.call("POST", "/api/holdings", {"holdings": [{"symbol": "TCS", "qty": 1, "avg_price": 1}]})
        self.assertEqual(st, 503)
        self.assertIn("Upstash", doc["error"])
        self.assertFalse(doc["storage"]["ready"])
        self.assertEqual(self.call("GET", "/api/holdings/abcdefghij")[0], 503)


if __name__ == "__main__":
    unittest.main()
