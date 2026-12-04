"""Tests for app/server.py (DESIGN.md sections 6.1 and 6.2).

Starts the server in --mock mode on a free port in a thread and talks to it over HTTP; also checks
the pure helpers (validation, job registry, chart overlays) and that the mock data in app/mock/
follows the result contract and matches its own chart files. Offline: no network is touched.

    python3 -m unittest tests.test_server -v
"""

import contextlib
import datetime as dt
import http.client
import importlib.util
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK = os.path.join(ROOT, "app", "mock")
STATIC = os.path.join(ROOT, "app", "static")
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "market")
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"


def load_server():
    spec = importlib.util.spec_from_file_location("nsetrader_app_server", os.path.join(ROOT, "app", "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = load_server()

RESULT_KEYS = {"ok", "generated_at", "inputs", "mode", "horizon", "market", "regime", "data", "scanned", "best",
               "alternatives", "no_pick_reason", "warnings", "disclaimer"}
INPUT_KEYS = {"capital", "target_pct", "period", "risk_amount", "risk_pct", "risk_budget", "universe", "symbols"}
HORIZON_KEYS = {"sessions", "label", "start", "end", "flat_by", "entry_window", "session_date", "next_session_plan"}
PICK_KEYS = {"rank", "symbol", "name", "industry", "last_price", "last_time", "setup", "entry", "stop", "target",
             "reward_risk", "probability", "duration", "position", "exit_plan", "signals", "reasons", "warnings",
             "realistic_target_pct", "scores", "chart", "eligible", "ineligible_reason"}
POSITION_KEYS = {"qty", "value", "capital_used_pct", "limited_by", "product", "risk_budget", "risk_budget_source",
                 "budget_used_pct", "max_loss", "max_loss_net", "profit_at_target", "profit_at_target_net",
                 "return_on_capital_pct", "charges", "skip_reason"}
STATUS_KEYS = {"now", "date", "state", "holiday_name", "open", "close", "flat_by", "entry_window", "in_entry_window",
               "minutes_to_flat_by", "next_open", "next_session_date", "holidays_known_through", "warnings",
               "providers"}
JOB_KEYS = {"state", "progress", "result", "error"}
TICKER_KEYS = {"generated_at", "as_of", "intraday", "delayed", "universe", "indices", "movers", "breadth", "providers",
               "state", "notes", "mock"}
INDEX_KEYS = {"name", "last", "prev_close", "change", "change_pct", "as_of", "provider", "spark", "candles", "live"}


@contextlib.contextmanager
def env(**values):
    """Set (value) or unset (None) environment variables for the block, then restore them."""
    old = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class Client:
    def __init__(self, port):
        self.port = port

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        payload = res.read()
        conn.close()
        return res, payload

    def json(self, method, path, body=None, headers=None, raw=None):
        res, payload = self.request(method, path, body, headers, raw)
        try:
            doc = json.loads(payload.decode("utf-8"))
        except ValueError:
            doc = None
        return res, doc


class MockServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0, mock=True, mock_delay=0.4)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.port)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    # ---------------------------------------------------------------- helpers
    def pick(self, body, query=""):
        res, doc = self.c.json("POST", "/api/pick" + query, body)
        self.assertEqual(res.status, 200, doc)
        self.assertRegex(doc["job_id"], r"^[a-f0-9]{16}$")
        return doc["job_id"]

    def wait(self, job_id, timeout=10):
        seen = set()
        deadline = time.time() + timeout
        while time.time() < deadline:
            res, doc = self.c.json("GET", "/api/job/" + job_id)
            self.assertEqual(res.status, 200)
            self.assertEqual(set(doc), JOB_KEYS)
            seen.add(doc["state"])
            if doc["state"] in ("done", "error"):
                return doc, seen
            time.sleep(0.05)
        self.fail("job %s did not finish" % job_id)

    def body(self, **kw):
        b = {"capital": 100000, "pct": 3, "period": "1w", "risk_amount": 1000, "universe": "nifty200", "symbols": None}
        b.update(kw)
        return b

    # ---------------------------------------------------------------- static
    def test_index_served_with_csp(self):
        res, payload = self.c.request("GET", "/")
        self.assertEqual(res.status, 200)
        self.assertTrue(res.getheader("Content-Type").startswith("text/html"))
        self.assertIn("script-src 'self'", res.getheader("Content-Security-Policy"))
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn(b"Find the best stock", payload)

    def test_page_has_ticker_theme_switch_and_risk_input(self):
        res, payload = self.c.request("GET", "/")
        html = payload.decode("utf-8")
        for needle in ('id="tape"', 'id="status-pill"', 'id="idx"', 'id="breadth"', 'data-theme-set="light"',
                       'data-theme-set="dark"', 'id="risk"', 'data-unit="amount"', 'data-unit="pct"', 'id="risk-warn"',
                       "Max loss you can take", "Find the best stock", 'href="#results"', 'aria-live="polite"'):
            self.assertIn(needle, html)
        self.assertNotIn("<script>", html)          # no inline scripts under the CSP
        with open(os.path.join(STATIC, "theme.js"), encoding="utf-8") as f:
            theme = f.read()
        self.assertIn("prefers-color-scheme: light", theme)     # the OS preference is the default
        self.assertIn("localStorage", theme)
        self.assertIn("catch", theme)                           # storage may be blocked
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as f:
            css = f.read()
        self.assertIn(':root[data-theme="light"]', css)
        self.assertIn(":root:not([data-theme])", css)          # no-JS fallback follows the OS
        self.assertIn("prefers-reduced-motion", css)           # the tape stops moving

    def test_static_content_types(self):
        for path, ctype in (("/static/app.js", "text/javascript"), ("/static/styles.css", "text/css"),
                            ("/static/favicon.svg", "image/svg+xml"), ("/favicon.ico", "image/svg+xml"),
                            ("/static/vendor/lightweight-charts.standalone.production.js", "text/javascript")):
            res, payload = self.c.request("GET", path)
            self.assertEqual(res.status, 200, path)
            self.assertTrue(res.getheader("Content-Type").startswith(ctype), (path, res.getheader("Content-Type")))
        res, payload = self.c.request("GET", "/static/vendor/lightweight-charts.standalone.production.js")
        self.assertIn(b"Lightweight Charts", payload[:300])
        self.assertIn(b"v4.2.3", payload[:300])
        res, payload = self.c.request("HEAD", "/static/app.js")
        self.assertEqual(res.status, 200)
        self.assertEqual(payload, b"")

    def test_path_traversal_blocked(self):
        for path in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2fserver.py",
                     "/static/vendor/../../server.py", "/static/%2e%2e%2f%2e%2e%2fCLAUDE.md", "/static//etc/passwd",
                     "/static/..%5cserver.py", "/static/app.js%00.png", "/../app/server.py", "/static/",
                     "/static/vendor", "/server.py", "/mock/pick_swing.json"):
            res, payload = self.c.request("GET", path)
            self.assertEqual(res.status, 404, path)
            self.assertNotIn(b"ThreadingHTTPServer", payload, path)
            self.assertNotIn(b"swing-intra-trading-stocks", payload, path)

    def test_unknown_paths_and_methods(self):
        res, doc = self.c.json("GET", "/api/nope")
        self.assertEqual(res.status, 404)
        self.assertIn("error", doc)
        res, doc = self.c.json("GET", "/api/pick")
        self.assertEqual(res.status, 405)
        res, doc = self.c.json("POST", "/api/status", {})
        self.assertEqual(res.status, 405)
        res, _ = self.c.request("GET", "/nothing-here")
        self.assertEqual(res.status, 404)

    def test_host_header_checked(self):
        res, doc = self.c.json("GET", "/api/status", headers={"Host": "attacker.example:%d" % self.port})
        self.assertEqual(res.status, 403)
        res, doc = self.c.json("GET", "/api/status", headers={"Host": "localhost:%d" % self.port})
        self.assertEqual(res.status, 200)

    def test_cross_origin_post_refused(self):
        res, doc = self.c.json("POST", "/api/pick", self.body(), headers={"Origin": "https://attacker.example"})
        self.assertEqual(res.status, 403)
        res, doc = self.c.json("POST", "/api/pick", self.body(), headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(res.status, 403)
        res, doc = self.c.json("POST", "/api/pick", self.body(), headers={"Origin": "http://127.0.0.1:%d" % self.port,
                                                                           "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(res.status, 200)
        self.wait(doc["job_id"])

    # ---------------------------------------------------------------- keep-alive / request smuggling
    def raw_exchange(self, data, wait=1.0):
        """Send raw bytes on one connection and read until the server closes it (or `wait` passes)."""
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            s.sendall(data)
            s.settimeout(wait)
            out = b""
            while True:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    return out, False
                if not chunk:
                    return out, True
                out += chunk
        finally:
            s.close()

    def smuggled_pick(self):
        b = json.dumps(self.body(universe="nifty50"))
        return ("POST /api/pick HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\n"
                "Content-Length: %d\r\n\r\n%s" % (self.port, len(b), b))

    def jobs_now(self):
        with self.httpd.jobs.lock:
            return set(self.httpd.jobs.jobs)

    def test_cross_site_body_is_not_run_as_a_second_request(self):
        # a text/plain cross-site POST (no preflight) whose body is a complete same-origin /api/pick
        inner = self.smuggled_pick()
        cases = [
            "POST /api/pick HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nOrigin: https://evil.example\r\n"
            "Content-Type: text/plain\r\nContent-Length: %d\r\n\r\n%s" % (self.port, len(inner), inner),
            "POST /api/pick HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: text/plain\r\n"     # 415
            "Content-Length: %d\r\n\r\n%s" % (self.port, len(inner), inner),
            "POST /api/status HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: text/plain\r\n"   # 405
            "Content-Length: %d\r\n\r\n%s" % (self.port, len(inner), inner),
            "POST /api/pick HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\n"  # chunked
            "Transfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (self.port, len(inner), inner),
            "GET /api/status HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: %d\r\n\r\n%s"  # GET with a body
            % (self.port, len(inner), inner),
        ]
        for raw in cases:
            before = self.jobs_now()
            out, closed = self.raw_exchange(raw.encode())
            first = out.split(b"\r\n", 1)[0]
            self.assertTrue(closed, (first, "the server must drop the connection"))
            self.assertEqual(out.count(b"HTTP/1.1 "), 1, out[:400])
            self.assertIn(b"Connection: close", out)
            self.assertEqual(self.jobs_now() - before, set(), (first, "the smuggled request created a job"))

    def test_keep_alive_still_serves_several_requests(self):
        req = ("GET /api/status HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % self.port) * 2
        out, closed = self.raw_exchange(req.encode(), wait=0.6)
        self.assertEqual(out.count(b"HTTP/1.1 200"), 2)
        self.assertFalse(closed)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)   # a real pick keeps it open too
        conn.request("POST", "/api/pick", body=json.dumps(self.body()), headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        job = json.loads(res.read())["job_id"]
        self.assertIsNone(res.getheader("Connection"))
        conn.request("GET", "/api/job/" + job)
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.wait(job)

    # ---------------------------------------------------------------- status
    def test_status_states(self):
        for query, state in (("", "open"), ("?state=open", "open"), ("?state=closed", "closed"),
                             ("?state=holiday", "holiday")):
            res, doc = self.c.json("GET", "/api/status" + query)
            self.assertEqual(res.status, 200, query)
            self.assertIn("no-store", res.getheader("Cache-Control"))
            self.assertTrue(STATUS_KEYS <= set(doc), STATUS_KEYS - set(doc))
            self.assertEqual(doc["state"], state)
            self.assertTrue(doc["mock"])
            self.assertIsInstance(doc["providers"], dict)
            dt.datetime.fromisoformat(doc["now"])
        res, doc = self.c.json("GET", "/api/status?state=holiday")
        self.assertEqual(doc["holiday_name"], "Prakash Gurpurb Sri Guru Nanak Dev")
        self.assertEqual(doc["next_session_date"], "2026-11-25")
        res, doc = self.c.json("GET", "/api/status?state=open")
        self.assertEqual(doc["flat_by"], "15:05")      # session before 2026-12-07 (closing-auction rules)
        self.assertIsInstance(doc["minutes_to_flat_by"], int)
        res, doc = self.c.json("GET", "/api/status?state=sideways")
        self.assertEqual(res.status, 400)

    # ---------------------------------------------------------------- pick validation
    def test_pick_rejects_bad_input(self):
        cases = [
            ({"capital": 0}, "capital"), ({"capital": -5}, "capital"), ({"capital": "abc"}, "capital"),
            ({"capital": True}, "capital"), ({"capital": None}, "capital"), ({"capital": float("1e12")}, "capital"),
            ({"pct": 0}, "pct"), ({"pct": 50.01}, "pct"), ({"pct": -1}, "pct"), ({"pct": "x"}, "pct"),
            ({"period": "5y"}, "period"), ({"period": "0d"}, "period"), ({"period": "127d"}, "period"),
            ({"period": ""}, "period"), ({"period": "1w; drop"}, "period"), ({"period": "7m"}, "period"),
            ({"period": "26w"}, "period"), ({"period": "0w"}, "period"), ({"period": "3x"}, "period"),
            ({"capital": "5 lakhs!"}, "capital"), ({"risk_amount": "30kk"}, "risk_amount"),
            ({"risk_amount": "2500.50.1"}, "risk_amount"),
            ({"risk_amount": 0}, "risk_amount"), ({"risk_amount": 100001}, "risk_amount"),
            ({"risk_amount": -1}, "risk_amount"),
            ({"risk_amount": None, "risk_pct": 0}, "risk_pct"), ({"risk_amount": None, "risk_pct": 100.5}, "risk_pct"),
            ({"universe": "sensex"}, "universe"),
            ({"universe": "custom", "symbols": None}, "symbols"),
            ({"symbols": ["RELIANCE.BO"]}, "symbols"), ({"symbols": ["BAD SYM.NS!"]}, "symbols"),
            ({"symbols": "TOOLONGSYMBOLNAME12345"}, "symbols"), ({"symbols": [1, 2]}, "symbols"),
            ({"symbols": {"a": 1}}, "symbols"),
        ]
        for patch, field in cases:
            res, doc = self.c.json("POST", "/api/pick", self.body(**patch))
            self.assertEqual(res.status, 400, (patch, doc))
            self.assertIn("error", doc)
            self.assertEqual(doc.get("field"), field, (patch, doc))

    def test_pick_rejects_bad_bodies(self):
        res, doc = self.c.json("POST", "/api/pick", raw=b"{not json", headers={"Content-Type": "application/json"})
        self.assertEqual(res.status, 400)
        res, doc = self.c.json("POST", "/api/pick", raw=b"[1,2]", headers={"Content-Type": "application/json"})
        self.assertEqual(res.status, 400)
        res, doc = self.c.json("POST", "/api/pick", raw=json.dumps(self.body()).encode(),
                               headers={"Content-Type": "text/plain"})
        self.assertEqual(res.status, 415)
        res, doc = self.c.json("POST", "/api/pick", raw=b"x" * (server.MAX_BODY + 1),
                               headers={"Content-Type": "application/json"})
        self.assertEqual(res.status, 413)

    def test_parse_pick_request_normalizes(self):
        p = server.parse_pick_request({"capital": "1,00,000", "pct": "2.5", "period": " 7D ", "risk_pct": "1.5",
                                       "universe": "NIFTY 50", "symbols": " reliance , m&m.ns  BAJAJ-AUTO reliance"})
        self.assertEqual(p["capital"], 100000.0)
        self.assertEqual(p["pct"], 2.5)
        self.assertEqual(p["period"], "7d")
        self.assertEqual(p["risk_pct"], 1.5)
        self.assertIsNone(p["risk_amount"])
        self.assertEqual(p["universe"], "nifty50")
        self.assertEqual(p["symbols"], ["RELIANCE.NS", "M&M.NS", "BAJAJ-AUTO.NS"])
        p = server.parse_pick_request({"capital": 500000, "pct": 3, "period": "1w", "risk_amount": 30000})
        self.assertEqual((p["risk_amount"], p["risk_pct"], p["universe"], p["symbols"]), (30000.0, None, "nifty200", None))
        p = server.parse_pick_request({"capital": 500000, "pct": 3, "period": "intraday"})
        self.assertEqual((p["risk_amount"], p["risk_pct"]), (None, None))   # the picker defaults to 1%
        p = server.parse_pick_request({"capital": 500000, "pct": 50, "period": "126d", "risk": 2})
        self.assertEqual((p["pct"], p["period"], p["risk_pct"]), (50.0, "126d", 2.0))
        for period in ("intraday", "2d", "1w", "2w", "1m", "3m", "1d", "3w", "25w", "6m", "4m"):
            self.assertEqual(server.parse_pick_request({"capital": 1, "pct": 1, "period": period})["period"], period)
        # rupee text in the forms picker.parse_money takes (the UI sends numbers; other clients may not)
        for text, value in (("30k", 30000.0), ("30K", 30000.0), ("5L", 500000.0), ("2.5 lakh", 250000.0),
                            ("₹2,500.50", 2500.5), ("Rs 30,000", 30000.0), ("1cr", 1e7), ("1.5 crore", 1.5e7)):
            p = server.parse_pick_request({"capital": "2cr", "pct": 3, "period": "1w", "risk_amount": text})
            self.assertEqual((p["capital"], p["risk_amount"]), (2e7, value), text)

    def test_periods_match_the_picker(self):
        try:
            from nsetrader import picker
        except ImportError:
            self.skipTest("nsetrader.picker not importable")
        for period in ("2d", "1w", "2w", "1m", "3m", "1d", "7d", "126d", "127d", "3w", "25w", "26w", "1m", "6m",
                       "7m", "0d"):
            try:
                want = picker.parse_period(period)[1]
            except ValueError:
                want = None
            got = server.period_sessions(period)
            if got is not None and not 1 <= got <= server.MAX_CUSTOM_SESSIONS:
                got = None
            self.assertEqual(got, want, period)

    # ---------------------------------------------------------------- job lifecycle
    def check_result(self, r):
        self.assertTrue(RESULT_KEYS <= set(r), RESULT_KEYS - set(r))
        self.assertTrue(INPUT_KEYS <= set(r["inputs"]), INPUT_KEYS - set(r["inputs"]))
        self.assertTrue(HORIZON_KEYS <= set(r["horizon"]))
        for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
            self.assertTrue(PICK_KEYS <= set(p), (p.get("symbol"), PICK_KEYS - set(p)))
            self.assertTrue(POSITION_KEYS <= set(p["position"]), POSITION_KEYS - set(p["position"]))
            self.assertGreater(p["position"]["qty"], 0)
            self.assertLess(p["stop"]["price"], p["entry"]["price"])
            self.assertGreater(p["target"]["price"], p["entry"]["price"])
            pr = p["probability"]
            self.assertAlmostEqual(pr["target_first"] + pr["stop_first"] + pr["neither"], 1.0, delta=0.021)
            self.assertTrue({"target", "stop", "time_exit", "trail", "steps"} <= set(p["exit_plan"]))
            self.assertTrue(p["symbol"].endswith(".NS"))
        self.assertIn("not investment advice", r["disclaimer"])

    def test_swing_job_lifecycle(self):
        job = self.pick(self.body())
        res, doc = self.c.json("GET", "/api/job/" + job)
        self.assertIn(doc["state"], ("queued", "running", "done"))
        self.assertTrue({"stage", "done", "total", "message"} <= set(doc["progress"]))
        doc, seen = self.wait(job)
        self.assertEqual(doc["state"], "done")
        self.assertIn("running", seen)
        self.assertIsNone(doc["error"])
        r = doc["result"]
        self.check_result(r)
        self.assertEqual(r["mode"], "swing")
        self.assertEqual(r["best"]["chart"]["interval"], "1d")
        self.assertEqual(r["best"]["duration"]["unit"], "sessions")
        self.assertEqual(r["best"]["position"]["product"], "CNC")
        self.assertIsNone(r["horizon"]["flat_by"])

    def test_intraday_job_open_market(self):
        doc, _ = self.wait(self.pick(self.body(period="intraday", pct=0.8)))
        r = doc["result"]
        self.check_result(r)
        self.assertEqual(r["mode"], "intraday")
        self.assertFalse(r["horizon"]["next_session_plan"])
        self.assertEqual(r["horizon"]["flat_by"], "15:05")
        self.assertEqual(r["horizon"]["entry_window"], ["09:30", "14:30"])
        b = r["best"]
        self.assertEqual((b["duration"]["unit"], b["position"]["product"], b["chart"]["interval"]), ("minutes", "MIS", "5m"))
        self.assertRegex(b["duration"]["eta"], r"^\d\d:\d\d$")
        self.assertLessEqual(b["duration"]["eta"], r["horizon"]["flat_by"])

    def test_intraday_job_closed_market_is_next_session_plan(self):
        for state in ("closed", "holiday"):
            doc, _ = self.wait(self.pick(self.body(period="intraday"), "?state=" + state))
            r = doc["result"]
            self.check_result(r)
            self.assertTrue(r["horizon"]["next_session_plan"])
            self.assertEqual(r["horizon"]["session_date"], "2026-11-25")

    def test_no_result_job(self):
        doc, _ = self.wait(self.pick(self.body(universe="custom", symbols=["NONE.NS"], pct=10, period="2d")))
        r = doc["result"]
        self.check_result(r)
        self.assertIsNone(r["best"])
        self.assertTrue(r["no_pick_reason"])
        self.assertTrue(r["alternatives"])
        self.assertTrue(any("stretch" in w for w in r["warnings"]))

    def test_unknown_job(self):
        res, doc = self.c.json("GET", "/api/job/0123456789abcdef")
        self.assertEqual(res.status, 404)
        res, doc = self.c.json("GET", "/api/job/../../etc/passwd")
        self.assertEqual(res.status, 404)
        res, doc = self.c.json("GET", "/api/job/")
        self.assertEqual(res.status, 404)

    # ---------------------------------------------------------------- chart
    def test_chart_intraday_and_daily(self):
        res, doc = self.c.json("GET", "/api/chart?symbol=TECHM.NS&interval=5m&bars=100")
        self.assertEqual(res.status, 200)
        self.assertEqual(set(doc), {"symbol", "interval", "provider", "bars", "overlays"})
        self.assertEqual((doc["symbol"], doc["interval"]), ("TECHM.NS", "5m"))
        self.assertEqual(len(doc["bars"]), 100)
        self.assertEqual(set(doc["overlays"]), {"ema20", "ema50", "ema200", "vwap"})
        self.assertTrue(doc["overlays"]["vwap"])
        first = doc["bars"][0]["time"]
        for b in doc["bars"]:
            self.assertEqual(set(b), {"time", "open", "high", "low", "close", "volume"})
            self.assertIsInstance(b["time"], int)
            # epoch +19800: reading the shifted value as UTC shows IST session times
            t = dt.datetime.fromtimestamp(b["time"], dt.timezone.utc).time()
            self.assertTrue(dt.time(9, 15) <= t < dt.time(15, 30), t)
            self.assertTrue(b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"])
        for series in doc["overlays"].values():
            self.assertTrue(all(p["time"] >= first for p in series))
        res, doc = self.c.json("GET", "/api/chart?symbol=bse&interval=1d")   # bare code -> BSE.NS, default 180 bars
        self.assertEqual(res.status, 200)
        self.assertEqual(doc["symbol"], "BSE.NS")
        self.assertEqual(len(doc["bars"]), 180)
        self.assertRegex(doc["bars"][-1]["time"], r"^\d{4}-\d\d-\d\d$")
        self.assertEqual(doc["overlays"]["vwap"], [])
        self.assertEqual(len(doc["overlays"]["ema200"]), 180)

    def test_chart_errors(self):
        for q, status in (("symbol=NOPE.NS", 404), ("symbol=", 400), ("", 400), ("symbol=RELIANCE.BO", 400),
                          ("symbol=TCS.NS&interval=1h", 400), ("symbol=TCS.NS&bars=abc", 400),
                          ("symbol=TCS.NS&bars=5", 400), ("symbol=TCS.NS&bars=99999", 400),
                          ("symbol=..%2F..%2Fserver", 400)):
            res, doc = self.c.json("GET", "/api/chart?" + q)
            self.assertEqual(res.status, status, (q, doc))
            self.assertIn("error", doc)

    # ---------------------------------------------------------------- ticker
    def test_ticker_follows_the_mock_market_state(self):
        res, closed = self.c.json("GET", "/api/ticker?state=holiday")
        self.assertEqual(res.status, 200)
        self.assertEqual(set(closed), TICKER_KEYS)
        self.assertTrue(closed["mock"])
        ix = closed["indices"][0]
        self.assertEqual(set(ix), INDEX_KEYS)
        self.assertEqual((ix["name"], ix["last"], ix["prev_close"], ix["as_of"]), ("NIFTY 50", 25349.65, 25800.6, "2026-11-23"))
        self.assertAlmostEqual(ix["change"], ix["last"] - ix["prev_close"], places=2)
        self.assertEqual(ix["spark"], [k["c"] for k in ix["candles"]])
        self.assertFalse(ix["live"] or closed["intraday"])
        self.assertEqual(len(closed["movers"]), 50)
        b = closed["breadth"]
        self.assertEqual(b["advances"] + b["declines"] + b["unchanged"], b["of"])
        self.assertEqual(b["advances"], sum(1 for m in closed["movers"] if m["change_pct"] > 0))
        for m in closed["movers"]:
            self.assertRegex(m["symbol"], r"^[A-Z0-9&\-]{1,20}\.NS$")
            self.assertAlmostEqual(m["change_pct"], round((m["last"] / m["prev_close"] - 1) * 100, 2), places=2)
        self.assertIn("M&M.NS", [m["symbol"] for m in closed["movers"]])
        res, live = self.c.json("GET", "/api/ticker?state=open")
        self.assertEqual(res.status, 200)
        self.assertTrue(live["intraday"])
        lx = live["indices"][0]
        self.assertTrue(lx["live"])
        self.assertEqual(lx["prev_close"], 25800.6)            # Fri 20 Nov close; 23 Nov is still forming
        self.assertEqual(lx["candles"][-1]["d"], "2026-11-23")
        self.assertLessEqual(live["as_of_time"], "2026-11-23T10:12")
        res, doc = self.c.json("GET", "/api/ticker?state=sideways")
        self.assertEqual(res.status, 400)
        res, doc = self.c.json("POST", "/api/ticker", {})
        self.assertEqual(res.status, 405)

    # ---------------------------------------------------------------- holidays
    def test_holidays(self):
        res, doc = self.c.json("GET", "/api/holidays?year=2026")
        self.assertEqual(res.status, 200)
        self.assertEqual(doc["year"], 2026)
        self.assertTrue(doc["known"])
        days = {h["date"]: h for h in doc["holidays"]}
        self.assertEqual(days["2026-11-24"]["weekday"], "Tuesday")
        self.assertIn("Guru Nanak", days["2026-11-24"]["name"])
        self.assertIn("2026-01-15", days)
        res, doc = self.c.json("GET", "/api/holidays?year=2031")
        self.assertFalse(doc["known"])
        self.assertEqual(doc["holidays"], [])
        for bad in ("abc", "1999", "20266"):
            res, doc = self.c.json("GET", "/api/holidays?year=" + bad)
            self.assertEqual(res.status, 400, bad)


class RealModeCase(unittest.TestCase):
    """Real (non-mock) mode: endpoints answer from nsetrader, or 503 with a clear error when a module is missing."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0, mock=False)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_pick_503_without_engine(self):
        body = {"capital": 100000, "pct": 3, "period": "1w"}
        if importlib.util.find_spec("nsetrader.picker") is not None:
            self.skipTest("nsetrader.picker exists; the real engine would run")
        res, doc = self.c.json("POST", "/api/pick", body)
        self.assertEqual(res.status, 503)
        self.assertEqual(doc["missing"], "nsetrader.picker")
        self.assertIn("--mock", doc["error"])
        res, doc = self.c.json("POST", "/api/pick", {"capital": 0, "pct": 3, "period": "1w"})
        self.assertEqual(res.status, 400)   # validation runs before the engine check

    def test_pick_503_when_the_picker_cannot_be_imported(self):
        real = server.optional_module

        def no_picker(name):
            if name == "picker":
                server.optional_module.errors["picker"] = "ImportError: No module named 'nsetrader.picker'"
                return None
            return real(name)

        no_picker.errors = real.errors
        server.optional_module = no_picker
        try:
            res, doc = self.c.json("POST", "/api/pick", {"capital": 100000, "pct": 3, "period": "1w", "risk_amount": 1000})
            self.assertEqual(res.status, 503)
            self.assertEqual(doc["missing"], "nsetrader.picker")
            self.assertIn("--mock", doc["error"])
            res, doc = self.c.json("GET", "/api/status")
            self.assertEqual(res.status, 200)
            self.assertFalse(doc["engine_ready"])
        finally:
            server.optional_module = real

    def test_real_pick_through_the_server_on_fixtures(self):
        if importlib.util.find_spec("nsetrader.picker") is None:
            self.skipTest("nsetrader.picker not written yet")
        body = {"capital": 500000, "pct": 3, "period": "1w", "risk_amount": 30000, "universe": "custom",
                "symbols": ["TITAN.NS", "BEL.NS", "HCLTECH.NS", "INDIGO.NS", "ADANIPORTS.NS", "M&M.NS"]}
        with tempfile.TemporaryDirectory() as cache, env(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW="2026-11-24 10:16",
                                                          NSETRADER_PROVIDERS=None, NSETRADER_CACHE=cache):
            res, doc = self.c.json("POST", "/api/pick", body)
            self.assertEqual(res.status, 200, doc)
            deadline = time.time() + 240
            while time.time() < deadline:
                res, job = self.c.json("GET", "/api/job/" + doc["job_id"])
                if job["state"] in ("done", "error"):
                    break
                time.sleep(0.2)
        self.assertEqual(job["state"], "done", job.get("error"))
        r = job["result"]
        self.assertTrue(RESULT_KEYS <= set(r), RESULT_KEYS - set(r))
        self.assertEqual((r["inputs"]["risk_amount"], r["inputs"]["risk_budget"]), (30000.0, 30000.0))
        for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
            self.assertTrue(POSITION_KEYS <= set(p["position"]), POSITION_KEYS - set(p["position"]))
            self.assertTrue({"target", "stop", "time_exit", "trail", "steps"} <= set(p["exit_plan"]))
            self.assertIn(p["position"]["limited_by"], ("risk", "capital"))
            self.assertLessEqual(p["position"]["max_loss_net"], 30000.0)
            self.assertLessEqual(p["position"]["value"], 500000.0)
            self.assertTrue(p["exit_plan"]["time_exit"]["at"].endswith("15:05"))   # 1 Dec 2026 is before 7 Dec
            if "eligible" in p:                   # the engine's recommendation rule (DESIGN 5 ranking)
                self.assertEqual(p["eligible"] is False, bool(p.get("ineligible_reason")), p["symbol"])
        if r["best"] is not None and "eligible" in r["best"]:
            self.assertTrue(r["best"]["eligible"])
        json.dumps(r, allow_nan=False)

    def test_daily_chart_emas_match_the_pickers_lookback(self):
        try:
            from nsetrader import data, indicators, picker
        except ImportError:
            self.skipTest("nsetrader not importable")
        self.assertEqual(server.DAILY_CHART_LOOKBACK_DAYS, picker.DAILY_LOOKBACK_DAYS)
        with tempfile.TemporaryDirectory() as cache, env(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW="2026-11-24 10:16",
                                                          NSETRADER_PROVIDERS=None, NSETRADER_CACHE=cache):
            s = data.get_series("TITAN.NS", "1d", picker.DAILY_LOOKBACK_DAYS)
            want = {k: round(indicators.ema(list(s.c), k)[-1], 2) for k in (20, 50, 200)}
            for bars in (100, 180, 260):          # the API default is 180, the page asks for 260
                res, doc = self.c.json("GET", "/api/chart?symbol=TITAN.NS&interval=1d&bars=%d" % bars)
                self.assertEqual(res.status, 200, doc)
                self.assertEqual(len(doc["bars"]), bars)
                got = {k: doc["overlays"]["ema%d" % k][-1]["value"] for k in (20, 50, 200)}
                self.assertEqual(got, want, bars)

    def test_chart_names_a_provider_gap(self):
        # added 2026-12-04: Moneycontrol's bars can stop hours before the close (GAIL 4-Dec at 13:05); the chart
        # says so in "gaps" instead of looking like the day ended there. The M&M fixture stops at 14:25 on 23-Nov.
        if importlib.util.find_spec("nsetrader.data") is None:
            self.skipTest("nsetrader.data not written yet")
        with tempfile.TemporaryDirectory() as cache, env(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW="2026-11-25 08:00",
                                                          NSETRADER_PROVIDERS=None, NSETRADER_CACHE=cache):
            res, doc = self.c.json("GET", "/api/chart?symbol=M%26M.NS&interval=5m&bars=150")
            self.assertEqual(res.status, 200, doc)
            self.assertEqual([(g["date"], g["state"], g["last_bar"]) for g in doc["gaps"]],
                             [("2026-11-23", "closed", "14:25")])
            self.assertIn("5-minute bar for Mon 23 Nov starts at 14:25 IST", doc["gaps"][0]["text"])
            res, doc = self.c.json("GET", "/api/chart?symbol=M%26M.NS&interval=1d&bars=100")
            self.assertEqual((res.status, doc["gaps"]), (200, []))

    def test_chart_error_has_no_local_paths(self):
        if importlib.util.find_spec("nsetrader.data") is None:
            self.skipTest("nsetrader.data not written yet")
        with tempfile.TemporaryDirectory() as cache, env(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW="2026-11-24 10:16",
                                                          NSETRADER_PROVIDERS=None, NSETRADER_CACHE=cache):
            res, doc = self.c.json("GET", "/api/chart?symbol=TITAN.NS&interval=5m")   # no 5-minute fixture
        self.assertEqual(res.status, 502, doc)
        self.assertIn("5-minute", doc["error"])
        for leak in (server.PROJECT_ROOT, os.path.expanduser("~"), "/Users/"):
            self.assertNotIn(leak, doc["error"])
        self.assertEqual(server.scrub_paths("no file in %s/tests/x and /Users/someone/y"
                                            % server.PROJECT_ROOT), "no file in tests/x and ~/y")

    def test_ticker_from_fixtures(self):
        if importlib.util.find_spec("nsetrader.data") is None:
            self.skipTest("nsetrader.data not written yet")
        self.httpd.ticker_cache = None
        with tempfile.TemporaryDirectory() as cache, env(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW="2026-11-24 10:16",
                                                          NSETRADER_PROVIDERS=None, NSETRADER_CACHE=cache):
            res, doc = self.c.json("GET", "/api/ticker")
        self.httpd.ticker_cache = None
        self.assertEqual(res.status, 200, doc)
        self.assertFalse(doc["mock"])
        self.assertEqual(doc["indices"][0]["last"], 25349.65)
        self.assertEqual(len(doc["movers"]), 50)
        self.assertEqual(doc["providers"], ["fixture"])
        with open(os.path.join(MOCK, "ticker.json"), encoding="utf-8") as f:
            sample = json.load(f)
        self.assertEqual(sample["movers"], doc["movers"])        # the mock sample is this exact answer

    def test_status_from_market(self):
        if importlib.util.find_spec("nsetrader.market") is None:
            res, doc = self.c.json("GET", "/api/status")
            self.assertEqual(res.status, 503)
            return
        old = os.environ.get("NSETRADER_NOW")
        os.environ["NSETRADER_NOW"] = "2026-11-24 10:00"
        try:
            res, doc = self.c.json("GET", "/api/status")
        finally:
            if old is None:
                os.environ.pop("NSETRADER_NOW", None)
            else:
                os.environ["NSETRADER_NOW"] = old
        self.assertEqual(res.status, 200, doc)
        self.assertTrue(STATUS_KEYS <= set(doc), STATUS_KEYS - set(doc))
        self.assertEqual(doc["state"], "holiday")
        self.assertFalse(doc["mock"])

    def test_holidays_from_market(self):
        if importlib.util.find_spec("nsetrader.market") is None:
            self.skipTest("nsetrader.market not written yet")
        res, doc = self.c.json("GET", "/api/holidays?year=2026")
        self.assertEqual(res.status, 200, doc)
        self.assertTrue(doc["known"])
        self.assertIn("2026-11-24", [h["date"] for h in doc["holidays"]])


class Phase2RealCase(unittest.TestCase):
    """Real mode, offline: /api/news, /api/news-picks, /api/livecheck, /api/us-pick, /api/us-status and the new
    /api/status fields (docs/design/news.md, livecheck.md, us.md). Network calls are replaced by fixtures."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0, mock=False)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.httpd.server_address[1])
        cls.cache = tempfile.mkdtemp(prefix="nsetrader-server-p2-")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        import shutil
        shutil.rmtree(cls.cache, ignore_errors=True)

    def fx(self, now="2026-11-24 10:00", **extra):
        e = dict(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW=now, NSETRADER_PROVIDERS=None,
                 NSETRADER_CACHE=self.cache, NSETRADER_GEMINI="0")
        e.update(extra)
        return env(**e)

    def wait(self, job_id, timeout=240):
        deadline = time.time() + timeout
        while time.time() < deadline:
            res, job = self.c.json("GET", "/api/job/" + job_id)
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.1)
        self.fail("job did not finish")

    def test_status_has_gemini_providers_and_live_check_never_the_key(self):
        with self.fx(GEMINI_API_KEY="AIzaTESTKEYTESTKEYTESTKEYTESTKEY00", NSETRADER_GEMINI="1"):
            res, payload = self.c.request("GET", "/api/status")
        self.assertEqual(res.status, 200)
        self.assertNotIn(b"AIzaTESTKEY", payload)
        doc = json.loads(payload)
        self.assertTrue({"available", "reason", "model", "calls_last_hour", "max_calls_per_hour"} <= set(doc["gemini"]))
        self.assertTrue(doc["gemini"]["available"])
        self.assertEqual(doc["data_providers"]["order"], ["fixture"])
        self.assertIn("not used by default", doc["data_providers"]["yahoo"])
        self.assertEqual(doc["live_check"]["enabled"], False)             # fixtures alone: nothing live to check
        with env(NSETRADER_FIXTURES=None, NSETRADER_PROVIDERS=None, NSETRADER_LIVECHECK=None):
            _res, doc = self.c.json("GET", "/api/status")
        self.assertEqual(doc["live_check"], {"enabled": True, "reason": None})
        self.assertEqual(doc["data_providers"]["order"], ["moneycontrol"])

    def test_news_is_cached_and_validated(self):
        from unittest import mock
        from nsetrader import newspicks
        calls = []

        def fake(**kw):
            calls.append(kw)
            return {"ok": True, "kind": "market_news", "world": {"items": []}, "india": {"items": []},
                    "note": newspicks.NOTE, "disclaimer": "d"}
        self.httpd.news_cache.clear()
        with mock.patch.object(newspicks, "market_news", fake):
            res, a = self.c.json("GET", "/api/news")
            res2, b = self.c.json("GET", "/api/news")
            res3, c = self.c.json("GET", "/api/news?hours=48")
        self.httpd.news_cache.clear()
        self.assertEqual((res.status, res2.status, res3.status), (200, 200, 200))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], {"hours": 24, "budget_s": server.NEWS_BUDGET_S})
        self.assertEqual((a["cached"], b["cached"], c["cached"]), (False, True, False))
        self.assertEqual(a["kind"], "market_news")
        for q in ("hours=0", "hours=73", "hours=abc", "hours=-1"):
            res, doc = self.c.json("GET", "/api/news?" + q)
            self.assertEqual(res.status, 400, q)
            self.assertEqual(doc["field"], "hours")
        res, _ = self.c.json("POST", "/api/news", {"x": 1})
        self.assertEqual(res.status, 405)

    def test_news_picks_runs_suggest_then_the_picker(self):
        from unittest import mock
        from nsetrader import newspicks
        seen = {}

        def fake_suggest(universe, **kw):
            seen.update(kw, universe=universe)
            return {"ok": True, "kind": "news_picks", "symbols": ["TITAN.NS", "INDIGO.NS", "BEL.NS"],
                    "candidates": [], "counts": {"scanned_headlines": 9}, "note": newspicks.NOTE, "disclaimer": "d"}
        body = {"capital": 500000, "pct": 8, "period": "2w", "risk_amount": 30000, "universe": "nifty50", "top": 5}
        with self.fx(), mock.patch.object(newspicks, "suggest", fake_suggest):
            res, doc = self.c.json("POST", "/api/news-picks", body)
            self.assertEqual(res.status, 200, doc)
            job = self.wait(doc["job_id"])
        self.assertEqual(job["state"], "done", job.get("error"))
        r = job["result"]
        self.assertEqual(seen["universe"], "nifty50")
        self.assertEqual(seen["top"], 5)
        self.assertEqual(seen["budget_s"], server.NEWS_PICKS_BUDGET_S)
        self.assertEqual(r["news"]["symbols"], ["TITAN.NS", "INDIGO.NS", "BEL.NS"])
        self.assertIsNone(r["reason"])
        self.assertEqual(r["pick"]["inputs"]["universe"], "custom")
        self.assertEqual(r["pick"]["inputs"]["symbols"], ["TITAN.NS", "INDIGO.NS", "BEL.NS"])
        self.assertIn("live_check", r["pick"])
        self.assertTrue(RESULT_KEYS <= set(r["pick"]))

    def test_news_picks_without_symbols_says_why(self):
        from unittest import mock
        from nsetrader import newspicks
        empty = {"ok": True, "kind": "news_picks", "symbols": [], "candidates": [],
                 "counts": {"scanned_headlines": 40, "naming_universe": 3}, "note": newspicks.NOTE, "disclaimer": "d"}
        with self.fx(), mock.patch.object(newspicks, "suggest", lambda *a, **k: empty):
            res, doc = self.c.json("POST", "/api/news-picks", {"capital": 100000, "pct": 3, "period": "1w"})
            job = self.wait(doc["job_id"])
        r = job["result"]
        self.assertIsNone(r["pick"])
        self.assertIn("does not point at any stock", r["reason"])
        self.assertIn("40 Economic Times headlines", r["reason"])

    def test_news_picks_validation(self):
        bad = [({"pct": 3, "period": "1w"}, "capital"),
               ({"capital": 1e5, "pct": 3, "period": "1w", "universe": "all"}, "universe"),
               ({"capital": 1e5, "pct": 3, "period": "1w", "universe": "custom"}, "symbols"),
               ({"capital": 1e5, "pct": 3, "period": "1w", "top": 0}, "top"),
               ({"capital": 1e5, "pct": 3, "period": "1w", "top": 21}, "top"),
               ({"capital": 1e5, "pct": 3, "period": "1w", "symbols": ["A%d" % k for k in range(51)]}, "symbols"),
               ({"capital": 1e5, "pct": 3, "period": "soon"}, "period")]
        for body, field in bad:
            res, doc = self.c.json("POST", "/api/news-picks", body)
            self.assertEqual(res.status, 400, body)
            self.assertEqual(doc["field"], field, body)
        p = server.parse_news_picks_request({"capital": "5L", "pct": 3, "period": "1w", "symbols": "tcs, m&m"})
        self.assertEqual((p["universe"], p["symbols"], p["top"]), ("custom", ["TCS.NS", "M&M.NS"], 10))

    def test_livecheck_now(self):
        plan = {"mode": "intraday", "entry": 818.95, "stop": 812.6, "target": 827.1, "session_date": "2026-11-17",
                "since": "2026-11-17T10:15:00+05:30", "valid_until": "2026-11-17T10:30:00+05:30"}
        with self.fx("2026-11-17 10:16"):
            res, doc = self.c.json("POST", "/api/livecheck", {"symbol": "HDFCBANK.NS", "plan": plan})
        self.assertEqual(res.status, 200, doc)
        self.assertEqual(doc["symbol"], "HDFCBANK.NS")
        self.assertIn(doc["live_check"]["verdict"], ("invalidated", "no_live_data", "caution", "confirmed", "neutral"))
        self.assertEqual(doc["check"]["provider"], "fixture")
        self.assertEqual(set(doc["checks"]), {"HDFCBANK.NS"})
        self.assertEqual(doc["budget_s"], server.LIVECHECK_BUDGET_S)
        self.assertIn("not a forecast", doc["note"])
        self.assertTrue(doc["disclaimer"])
        bad = [({"symbol": "HDFCBANK.NS", "plan": dict(plan, stop=900)}, "plan"),
               ({"symbol": "HDFCBANK.BO", "plan": plan}, "symbol"),
               ({"plan": "x"}, "plan"),
               ({}, "pick"),
               ({"pick": [1]}, "pick"),
               ({"picks": []}, "picks"),
               ({"picks": [{}] * 11}, "picks"),
               ({"pick": {"symbol": "TCS.NS"}}, "pick"),
               ({"pick": {}, "mode": "weekly"}, "mode")]
        for body, field in bad:
            res, doc = self.c.json("POST", "/api/livecheck", body)
            self.assertEqual(res.status, 400, (body, doc))
            self.assertEqual(doc["field"], field, body)

    def test_us_pick_and_status(self):
        from unittest import mock
        import functools
        import nsetrader.us as us
        fix = os.path.join(ROOT, "tests", "fixtures", "us")
        body = {"capital_usd": "10k", "target_pct": 5, "horizon": "2w", "symbols": "AAPL, ABBV, TMO, DUK, MSFT"}
        with env(NSETRADER_CACHE=self.cache, NSETRADER_US_NOW="2026-12-01 10:00"), \
                mock.patch.object(us, "recommend", functools.partial(us.recommend, offline=fix)):
            res, doc = self.c.json("POST", "/api/us-pick", body)
            self.assertEqual(res.status, 200, doc)
            job = self.wait(doc["job_id"])
            res, st = self.c.json("GET", "/api/us-status")
        self.assertEqual(job["state"], "done", job.get("error"))
        r = job["result"]
        self.assertEqual(r["kind"], "us-pick")
        self.assertEqual(r["best"]["ticker"], "TMO")
        self.assertEqual(r["query"]["capital_usd"], 10000)
        self.assertEqual(res.status, 200)
        self.assertIn(st["state"], ("open", "closed", "holiday"))
        self.assertIn("now_et", st)
        bad = [({"target_pct": 5}, "capital_usd"),
               ({"capital_usd": 0, "target_pct": 5}, "capital_usd"),
               ({"capital_usd": "lots", "target_pct": 5}, "capital_usd"),
               ({"capital_usd": 1e4, "target_pct": 0}, "target_pct"),
               ({"capital_usd": 1e4, "target_pct": 5, "horizon": "intraday"}, "horizon"),
               ({"capital_usd": 1e4, "target_pct": 5, "horizon": "9m"}, "horizon"),
               ({"capital_usd": 1e4, "target_pct": 5, "risk_usd": 2e4}, "risk_usd"),
               ({"capital_usd": 1e4, "target_pct": 5, "risk_pct": 101}, "risk_pct"),
               ({"capital_usd": 1e4, "target_pct": 5, "universe": "nifty50"}, "universe"),
               ({"capital_usd": 1e4, "target_pct": 5, "symbols": ["RELIANCE.NS"]}, "symbols"),
               ({"capital_usd": 1e4, "target_pct": 5, "signals": ["astrology"]}, "signals"),
               ({"capital_usd": 1e4, "target_pct": 5, "top": 11}, "top")]
        for b, field in bad:
            res, doc = self.c.json("POST", "/api/us-pick", b)
            self.assertEqual(res.status, 400, (b, doc))
            self.assertEqual(doc["field"], field, b)
        res, _ = self.c.json("GET", "/api/us-pick")
        self.assertEqual(res.status, 405)

    def test_new_posts_refuse_cross_site(self):
        for path in ("/api/news-picks", "/api/livecheck", "/api/us-pick"):
            res, _ = self.c.json("POST", path, {"capital": 1}, {"Origin": "https://evil.example"})
            self.assertEqual(res.status, 403, path)
            res, _ = self.c.json("POST", path, {"capital": 1}, {"Sec-Fetch-Site": "cross-site"})
            self.assertEqual(res.status, 403, path)

    def test_errors_scrub_keys(self):
        self.assertEqual(server.scrub_paths("bad AIzaSyA1234567890abcdefghijk and ?key=abc123&x=1 x-goog-api-key: zz"),
                         "bad [key] and ?key=[key]&x=1 x-goog-api-key: [key]")


class Phase2MockCase(unittest.TestCase):
    """--mock mode serves the app/mock samples for the new endpoints, and the pick samples carry the phase-2 keys."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0, mock=True, mock_delay=0.1)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def wait(self, job_id):
        deadline = time.time() + 15
        while time.time() < deadline:
            _res, job = self.c.json("GET", "/api/job/" + job_id)
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.05)
        self.fail("mock job did not finish")

    def test_samples_exist(self):
        for name in ("news_market.json", "news_picks.json", "us_pick.json", "us_status.json", "livecheck.json"):
            self.assertTrue(os.path.isfile(os.path.join(MOCK, name)), name)

    def test_get_endpoints(self):
        for path in ("/api/news", "/api/us-status"):
            res, doc = self.c.json("GET", path)
            self.assertEqual(res.status, 200, path)
            self.assertTrue(doc["mock"])
        res, doc = self.c.json("GET", "/api/status")
        self.assertIn("gemini", doc)
        self.assertIn("live_check", doc)
        self.assertIn("not used by default", doc["data_providers"]["yahoo"])

    def test_jobs_and_livecheck(self):
        res, doc = self.c.json("POST", "/api/news-picks", {"capital": 100000, "pct": 3, "period": "1w"})
        self.assertEqual(res.status, 200, doc)
        job = self.wait(doc["job_id"])
        self.assertEqual(job["state"], "done", job.get("error"))
        self.assertTrue({"news", "pick"} <= set(job["result"]))
        res, doc = self.c.json("POST", "/api/us-pick", {"capital_usd": 10000, "target_pct": 5, "horizon": "2w"})
        self.assertEqual(res.status, 200, doc)
        job = self.wait(doc["job_id"])
        self.assertEqual(job["state"], "done", job.get("error"))
        self.assertEqual(job["result"]["kind"], "us-pick")
        res, doc = self.c.json("POST", "/api/us-pick", {"capital_usd": 10000, "target_pct": 5, "horizon": "intraday"})
        self.assertEqual(res.status, 400)
        res, doc = self.c.json("POST", "/api/livecheck", {"symbol": "TCS.NS", "plan": {"mode": "swing", "entry": 2,
                                                                                       "stop": 1, "target": 3}})
        self.assertEqual(res.status, 200, doc)
        self.assertTrue(doc["mock"])

    def test_pick_samples_carry_live_check_and_news(self):
        res, doc = self.c.json("POST", "/api/pick", {"capital": 100000, "pct": 3, "period": "1w", "risk_amount": 1000})
        job = self.wait(doc["job_id"])
        r = job["result"]
        self.assertIn("live_check", r)
        self.assertIn("news", r)
        for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
            self.assertIn("live_check", p)
            self.assertIn("news", p)


class HelperCase(unittest.TestCase):
    def test_job_registry_limits_and_expiry(self):
        reg = server.JobRegistry(ttl=60, max_active=2)
        a, b = reg.create(), reg.create()
        with self.assertRaises(server.ApiError) as ctx:
            reg.create()
        self.assertEqual(ctx.exception.status, 429)
        a.finish({"ok": True})
        c = reg.create()                       # a finished, so there is room again
        self.assertIs(reg.get(a.id), a)
        a.finished = time.time() - 61
        self.assertIsNone(reg.get(a.id))       # pruned after the TTL
        self.assertIs(reg.get(c.id), c)
        b.set_progress("Prices", 3, 10, "x")
        self.assertEqual(b.snapshot()["state"], "running")
        b.fail("boom")
        self.assertEqual((b.snapshot()["state"], b.snapshot()["error"]), ("error", "boom"))

    def test_chart_from_series_overlays(self):
        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))

        class FakeSeries:
            provider = "fixture"

        s = FakeSeries()
        s.t, s.o, s.h, s.l, s.c, s.v = [], [], [], [], [], []
        for day in (dt.date(2026, 11, 20), dt.date(2026, 11, 23)):
            for k in range(75):
                t0 = dt.datetime.combine(day, dt.time(9, 15), ist) + dt.timedelta(minutes=5 * k)
                px = 100 + k * 0.1
                s.t.append(int(t0.timestamp()))
                s.o.append(px); s.h.append(px + 0.5); s.l.append(px - 0.5); s.c.append(px + 0.2); s.v.append(1000)
        doc = server.chart_from_series(s, "TEST.NS", "5m", 100)
        self.assertEqual(len(doc["bars"]), 100)
        self.assertEqual(doc["bars"][0]["time"], s.t[50] + 19800)
        vw = {p["time"]: p["value"] for p in doc["overlays"]["vwap"]}
        first_of_day = s.t[75] + 19800             # VWAP resets on 23 Nov: the first bar's VWAP is its typical price
        self.assertAlmostEqual(vw[first_of_day], (s.h[75] + s.l[75] + s.c[75]) / 3, places=2)
        self.assertEqual(len(doc["overlays"]["ema200"]), 0 if len(s.c) < 200 else 100)
        self.assertEqual(len(doc["overlays"]["ema20"]), 100)
        e = server.ema_local([1, 2, 3, 4, 5, 6], 3)
        self.assertEqual(e[:2], [None, None])
        self.assertAlmostEqual(e[2], 2.0)
        self.assertAlmostEqual(e[3], 3.0)

    def test_ticker_helpers(self):
        class S:
            provider = "fixture"
            last_bar_complete = False

            def __init__(self, c):
                self.c = c
                self.o, self.h, self.l = [x - 1 for x in c], [x + 2 for x in c], [x - 2 for x in c]

            def __len__(self):
                return len(self.c)

            def date(self, i):
                return dt.date(2026, 11, 2) + dt.timedelta(days=i)

        e = server.ticker_index_entry(S([100.0, 102.0, 99.0]), "NIFTY 50", n=2)
        self.assertEqual((e["last"], e["prev_close"], e["change"], e["change_pct"]), (99.0, 102.0, -3.0, -2.94))
        self.assertEqual([k["c"] for k in e["candles"]], [102.0, 99.0])
        self.assertTrue(e["live"])
        self.assertIsNone(server.ticker_index_entry(S([100.0]), "NIFTY 50"))
        self.assertIsNone(server.ticker_index_entry(None, "NIFTY 50"))
        movers = server.ticker_movers([("A.NS", 110, 100, "2026-11-23"), ("B.NS", 90, 100, "2026-11-23"),
                                       ("C.NS", 100, 100, "2026-11-23"), ("D.NS", None, 100, "x"), ("E.NS", 5, 0, "x"),
                                       ("F.NS", float("nan"), 1, "x")])
        self.assertEqual([m["symbol"] for m in movers], ["A.NS", "B.NS", "C.NS"])
        self.assertEqual([m["change_pct"] for m in movers], [10.0, -10.0, 0.0])
        self.assertEqual(server.ticker_breadth(movers), {"advances": 1, "declines": 1, "unchanged": 1, "of": 3})

    def test_clean_json(self):
        out = server.clean_json({"a": float("nan"), "b": dt.date(2026, 11, 24), "c": (1, 2), "d": float("inf")})
        self.assertEqual(out, {"a": None, "b": "2026-11-24", "c": [1, 2], "d": None})


class MockDataCase(unittest.TestCase):
    """The mock files follow the contracts and agree with their charts."""

    def load(self, name):
        with open(os.path.join(MOCK, name), encoding="utf-8") as f:
            return json.load(f)

    def test_picks_match_their_charts(self):
        for name in ("pick_swing.json", "pick_intraday.json", "pick_next_session.json", "pick_no_result.json"):
            r = self.load(name)
            self.assertTrue(RESULT_KEYS <= set(r), name)
            for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
                iv = p["chart"]["interval"]
                chart = self.load(server.mock_chart_name(p["symbol"], iv))
                self.assertEqual(chart["symbol"], p["symbol"])
                bars = chart["bars"]
                last = bars[-1]
                ref = last
                if r["horizon"]["next_session_plan"]:
                    # planned after the close: last_price is the official (closing-auction) close of the daily bar
                    ref = self.load(server.mock_chart_name(p["symbol"], "1d"))["bars"][-1]
                self.assertAlmostEqual(ref["close"], p["last_price"], places=2, msg=(name, p["symbol"]))
                lo = min(b["low"] for b in bars[-120:])
                hi = max(b["high"] for b in bars[-120:])
                for lvl in (p["entry"]["price"], p["stop"]["price"]):
                    self.assertTrue(lo * 0.9 <= lvl <= hi * 1.1, (name, p["symbol"], lvl, lo, hi))
                self.assertTrue(os.path.isfile(os.path.join(MOCK, server.mock_chart_name(p["symbol"], "1d"))))
                self.assertTrue(os.path.isfile(os.path.join(MOCK, server.mock_chart_name(p["symbol"], "5m"))))
                if iv == "5m":
                    # no bar after the moment the pick was made (no look-ahead in the sample)
                    gen = dt.datetime.fromisoformat(r["generated_at"])
                    self.assertLessEqual(last["time"] - 19800, gen.timestamp())


class MockConsistencyCase(unittest.TestCase):
    """The samples use the engine's own sizing and the picker's exit-plan rules (DESIGN 1 and 6.1)."""

    def setUp(self):
        try:
            from nsetrader import costs, market
        except ImportError:
            self.skipTest("nsetrader not importable")
        self.costs, self.market = costs, market

    def picks(self):
        for name in ("pick_swing.json", "pick_intraday.json", "pick_next_session.json", "pick_no_result.json"):
            with open(os.path.join(MOCK, name), encoding="utf-8") as f:
                r = json.load(f)
            for p in ([r["best"]] if r["best"] else []) + r["alternatives"]:
                yield name, r, p

    def test_positions_equal_size_position(self):
        n = 0
        for name, r, p in self.picks():
            inp, pos = r["inputs"], p["position"]
            # sized like the picker: on the buy limit and the stop's limit (costs.order_prices, DESIGN 5 step 4)
            op = self.costs.order_prices(p["entry"]["price"], p["stop"]["price"], p["entry"]["type"])
            self.assertEqual((pos["buy_limit"], pos["stop_limit"]), (op["buy_limit"], op["stop_limit"]))
            self.assertEqual((p["entry"]["limit"], p["orders"]["buy_limit"], p["orders"]["stop_limit"]),
                             (op["buy_limit"], op["buy_limit"], op["stop_limit"]))
            ref = self.costs.size_position(inp["capital"], op["buy_limit"], op["stop_limit"], p["target"]["price"],
                                           pos["product"], risk_amount=inp["risk_amount"], risk_pct=inp["risk_pct"])
            for k in ("qty", "value", "limited_by", "risk_budget", "risk_budget_source", "budget_used_pct", "max_loss",
                      "max_loss_net", "profit_at_target_net", "capital_used_pct", "return_on_capital_pct", "skip_reason"):
                self.assertEqual(pos[k], ref[k], (name, p["symbol"], k))
            self.assertEqual(inp["risk_budget"], pos["risk_budget"])
            n += 1
        self.assertGreaterEqual(n, 18)
        limits = {p["position"]["limited_by"] for _, _, p in self.picks()}
        self.assertEqual(limits, {"risk", "capital"})                    # both wordings are on show

    def test_eligibility_follows_the_recommendation_rule(self):
        # best = a positive expected value, reward:risk >= 1 and p_hit x p_fill >= 0.10 (the odds counting the
        # fill, picker._eligibility); everything else is marked
        seen = {True: 0, False: 0}
        for name, r, p in self.picks():
            sc = p["scores"]
            pf = p["probability"].get("p_fill")
            rule = sc["ev_r"] > 0 and p["reward_risk"] >= 1 and sc["p_hit"] * (1 if pf is None else pf) >= 0.10
            self.assertEqual(p["eligible"], rule, (name, p["symbol"]))
            if p["eligible"]:
                self.assertIsNone(p["ineligible_reason"])
            else:
                self.assertIsInstance(p["ineligible_reason"], str)
                self.assertTrue(p["ineligible_reason"])
            seen[p["eligible"]] += 1
            if r["best"] is p:
                self.assertTrue(p["eligible"], name)
            if r["best"] is None:
                self.assertFalse(p["eligible"], name)
                self.assertTrue(r["no_pick_reason"])
        self.assertTrue(seen[True] and seen[False])            # both cards are on show in the demos
        # the page's ?demo= presets fill the form with each sample's own inputs
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            js = f.read()
        for demo, name in (("swing", "pick_swing.json"), ("intraday", "pick_intraday.json"),
                           ("next", "pick_next_session.json"), ("none", "pick_no_result.json")):
            with open(os.path.join(MOCK, name), encoding="utf-8") as f:
                want = json.load(f)["inputs"]["target_pct"]
            m = re.search(r"\b%s: \{ capital: \d+, pct: ([0-9.]+)," % demo, js)
            self.assertIsNotNone(m, demo)
            self.assertEqual(float(m.group(1)), want, demo)

    def test_exit_plans_follow_the_picker_rules(self):
        for name, r, p in self.picks():
            xp, pos = p["exit_plan"], p["position"]
            e, s, t = p["entry"]["price"], p["stop"]["price"], p["target"]["price"]
            self.assertEqual((xp["target"]["price"], xp["stop"]["price"]), (t, s))
            self.assertTrue(e < xp["breakeven_at"] < t, (name, p["symbol"]))   # the rule can trigger before the target
            word = "+1R" if (t - e) / (e - s) > 1.2 else "halfway to the target"
            self.assertIn(word, xp["trail"])
            steps = " | ".join(xp["steps"])
            self.assertIn("Buy %d share" % pos["qty"], steps)
            self.assertIn(self.market.format_inr(pos["max_loss_net"], 0), steps)
            self.assertIn(self.market.format_inr(pos["risk_budget"], 0) + " risk budget", steps)
            day = dt.date.fromisoformat(xp["time_exit"]["at"][:10])
            self.assertEqual(xp["time_exit"]["at"][11:], self.market.flat_by(day).strftime("%H:%M"))
            if r["horizon"]["next_session_plan"]:
                self.assertIn("opening range", xp["steps"][0])
            # one exit order per position (docs/research/brokers-india.md): never SL-M, never a second sell
            text = json.dumps(xp, ensure_ascii=False)
            self.assertNotIn("SL-M", text)
            self.assertNotIn("and the target sell", text)
            if r["mode"] == "intraday":
                self.assertIn("place ONE stop-loss order", steps)
                self.assertIn("Never place a separate target sell", steps)
            else:
                self.assertIn("place ONE GTT OCO sell order", steps)
            self.assertIn("if you buy at the limit %s" % self.market.format_inr(pos["buy_limit"]), steps)


class FrontEndCase(unittest.TestCase):
    def test_js_syntax(self):
        if not os.path.exists(JSC):
            self.skipTest("JavaScriptCore jsc not available")
        for name in ("app.js", "theme.js", "money.js", "news.js", "us.js"):
            out = subprocess.run([JSC, "-e", 'checkSyntax("%s")' % os.path.join(STATIC, name)],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, (name, out.stdout, out.stderr))

    def run_jsc(self, script):
        if not os.path.exists(JSC):
            self.skipTest("JavaScriptCore jsc not available")
        out = subprocess.run([JSC, "-e", script], capture_output=True, text=True, timeout=60, cwd=STATIC)
        self.assertEqual(out.returncode, 0, (out.stdout, out.stderr))
        return out.stdout

    def test_money_fields_keep_decimals_and_indian_shorthand(self):
        # app/static/money.js parses the Capital and Max loss fields (the forms picker.parse_money takes)
        cases = ["2500.50", "2,500.50", "₹30,000", "Rs 30,000", "30k", "30K", "5L", "2.5 lakh", "1.5 lakhs", "5 lac",
                 "1cr", "1.5 crore", "30 thousand", "abc", "12a", "2.5.5", "30kk", ""]
        out = self.run_jsc('load("money.js"); print(JSON.stringify(%s.map((t) => NSEMoney.parse(t))));'
                           % json.dumps(cases))
        got = dict(zip(cases, json.loads(out.strip().splitlines()[-1])))
        want = {"2500.50": 2500.5, "2,500.50": 2500.5, "₹30,000": 30000, "Rs 30,000": 30000, "30k": 30000,
                "30K": 30000, "5L": 500000, "2.5 lakh": 250000, "1.5 lakhs": 150000, "5 lac": 500000, "1cr": 1e7,
                "1.5 crore": 1.5e7, "30 thousand": 30000}
        for text, value in want.items():
            self.assertTrue(got[text]["ok"], text)
            self.assertEqual(got[text]["value"], value, text)
        for text in ("abc", "12a", "2.5.5", "30kk"):
            self.assertFalse(got[text]["ok"], text)
            self.assertIn("not an amount", got[text]["error"])
        self.assertTrue(got[""]["empty"])
        try:
            from nsetrader import picker
        except ImportError:
            return
        for text, value in want.items():
            self.assertEqual(picker.parse_money(text), value, text)          # same answers as the engine
        # typing keeps the point and the suffix; plain digits are regrouped the Indian way
        out = self.run_jsc('load("money.js"); print(JSON.stringify([["250000", 6], ["2,500.", 6], ["2,500.5", 7], '
                           '["30k", 3], ["2.5 la", 6], ["1234567", 7]].map((x) => NSEMoney.typing(x[0], x[1]).text)));')
        self.assertEqual(json.loads(out.strip().splitlines()[-1]),
                         ["2,50,000", "2,500.", "2,500.5", "30k", "2.5 la", "12,34,567"])
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotIn('replace(/[^\\d]/g, "")', js)       # no field strips text down to its digits any more
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertLess(html.index("/static/money.js"), html.index("/static/app.js"))

    def test_colour_tokens_meet_the_contrast_promise(self):
        # DESIGN 7 and app/README.md: text >= 4.5:1 and marks >= 3:1 on their surface, in both themes
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as f:
            css = f.read()

        def block(start, end):
            body = css[css.index(start):css.index(end)]
            return dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", body))

        themes = {"dark": block(':root[data-theme="dark"]', ':root[data-theme="light"]'),
                  "light": block(':root[data-theme="light"]', "@media (prefers-color-scheme: light)")}
        nojs = block("@media (prefers-color-scheme: light)", "*, *::before, *::after")
        for k, v in nojs.items():                                  # the no-JS light copy says the same
            if k in themes["light"]:
                self.assertEqual(v.strip(), themes["light"][k].strip(), k)

        def hexes(theme, name):
            v = themes[theme][name].strip()
            m = re.match(r"var\((--[a-z0-9-]+)\)$", v)
            if m:
                return hexes(theme, m.group(1))
            return re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", v)

        def lum(hx):
            hx = hx.lstrip("#")
            if len(hx) == 3:
                hx = "".join(c * 2 for c in hx)
            ch = [int(hx[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
            return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]

        def ratio(a, b):
            la, lb = sorted((lum(a), lum(b)), reverse=True)
            return (la + 0.05) / (lb + 0.05)

        text_pairs = [("--accent-on", "--accent"), ("--primary-ink", "--primary-bg"), ("--primary-ink", "--primary-bg-hover"),
                      ("--neutral-on", "--neutral-fill"), ("--up-on", "--up-fill"), ("--down-on", "--down-fill"),
                      ("--entry-label-ink", "--entry-line")]
        for ink in ("--ink", "--ink-2", "--ink-3", "--up-text", "--down-text", "--warning-text", "--accent-text"):
            text_pairs += [(ink, "--surface"), (ink, "--surface-2")]
        text_pairs += [("--ink-3", "--page"), ("--ink-2", "--page")]
        mark_pairs = []
        for mark in ("--neutral-fill", "--up-fill", "--down-fill", "--warning-mark", "--up", "--down", "--entry-line",
                     "--candle-up", "--candle-down"):
            mark_pairs += [(mark, "--surface"), (mark, "--surface-2")]
        fails = []
        for theme in themes:
            for pairs, need in ((text_pairs, 4.5), (mark_pairs, 3.0)):
                for fg, bg in pairs:
                    for a in hexes(theme, fg):
                        for b in hexes(theme, bg):
                            if ratio(a, b) < need:
                                fails.append((theme, fg, a, bg, b, round(ratio(a, b), 2)))
        self.assertEqual(fails, [])
        # the selected rank chip and the skip link use the accent's own ink; the realism meter a mark colour
        self.assertRegex(css, r"\.alt\[aria-current=\"true\"\] \.alt__rank \{[^}]*color: var\(--accent-on\)")
        self.assertRegex(css, r"\.skip \{[^}]*color: var\(--accent-on\)")
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            self.assertIn('warning: "var(--warning-mark)"', f.read())

    def test_ui_guards_for_the_reviewed_bugs(self):
        # source-level guards for fixes checked by hand in the browser (see app/README.md); each line names
        # the bug it keeps from coming back
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            js = f.read()
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as f:
            css = f.read()
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
            html = f.read()
        # the no-pick card's realistic % is the lead candidate's, as in the engine's reason, not the max
        self.assertNotIn("Math.max.apply(null, alts.map((a) => a.realistic_target_pct)", js)
        self.assertIn("lead && ok(lead.realistic_target_pct)", js)
        # /api/ticker answers "notes" (a list), not "note"; no "Close —" without a date
        self.assertNotIn("t.note ||", js)
        self.assertIn("(t.notes || [])", js)
        # a data outage is its own state; intraday no-setup and next-session wording
        for text in ("Market data unavailable", "No intraday setup right now", "Search again in 5 min",
                     '"on " + dayLabel(hz.session_date)', "Try a 2-day swing instead"):
            self.assertIn(text, js)
        # the entry window expires on screen; next-session times carry their day
        self.assertIn("function updateStale()", js)
        self.assertIn("Window closed", js)
        self.assertIn('" on " + dayLabel(hz.session_date)', js)
        # odds table: short header + caption inside a scroll box; facts wrap instead of an ellipsis
        self.assertIn('h("th", { scope: "col", text: "Outcome" })', js)
        self.assertIn(".table-scroll", css)
        fact_dd = re.search(r"\.fact dd \{([^}]*)\}", css).group(1)
        self.assertNotIn("ellipsis", fact_dd)
        self.assertNotIn("nowrap", fact_dd)
        # the sticky panel fits the window and pins its button
        panel = re.search(r"\.panel \{([^}]*)\}", css).group(1)
        self.assertIn("max-height", panel)
        self.assertIn("overflow-y: auto", panel)
        self.assertRegex(css, r"\.form__submit \{ position: sticky; bottom: 0")
        self.assertIn('class="form__submit"', html)
        # one-step progress stages are indeterminate, not a frozen 0 %
        self.assertIn("is-indeterminate", js)
        self.assertIn(".stage.is-indeterminate", css)
        # chart failure: retry is possible and the level legend stays
        self.assertNotIn("if (S.interval === v ||", js)
        self.assertIn("Back to 1D", js)
        # accessibility: no focusable unnamed segments, the tape is not a tab stop, focus follows the choice
        self.assertNotIn('tabindex: "0"', js)
        self.assertIn('id="tape-scroll" aria-hidden="true" tabindex="-1"', html)
        self.assertIn("hd.focus(", js)
        # the reduced-motion tape keeps its fade (no half glyph at the edge)
        reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
        reduced = reduced[:reduced.index("@media", 10)]
        self.assertNotIn("mask-image: none", reduced)
        # a buy-stop's odds are "if the entry fills", with the chance counting the fill beside them (the engine's
        # probability.conditional_on_fill / target_first_overall)
        self.assertIn("function fillCond(p)", js)
        self.assertIn('", if the entry fills."', js)
        self.assertIn("pr.target_first_overall", js)
        # one exit order per position in the plan line (never "a stop-loss ... and a target" as two sells)
        self.assertNotIn('"Then a stop-loss at "', js)
        self.assertIn("Then ONE exit order: an SL sell at", js)
        self.assertIn("Then ONE GTT OCO sell", js)
        # every clock time says IST
        self.assertIn('istTime(r.data.as_of)', js)
        self.assertIn('timeLabel(st.next_open) + " IST"', js)

    def test_css_tokens_exist_in_both_themes(self):
        with open(os.path.join(STATIC, "styles.css"), encoding="utf-8") as f:
            css = f.read()
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            js = f.read()
        dark = css[css.index(':root[data-theme="dark"]'):css.index(':root[data-theme="light"]')]
        light = css[css.index(':root[data-theme="light"]'):css.index("@media (prefers-color-scheme: light)")]
        used = set(re.findall(r'tok\("(--[a-z0-9-]+)"\)', js))
        self.assertTrue({"--candle-up", "--candle-down", "--entry-line", "--up", "--down"} <= used, used)
        for name in used:
            self.assertIn(name + ":", dark, name)
            if name not in ("--good", "--critical"):          # aliases of --up / --down, defined once
                self.assertIn(name + ":", light, name)



# ============================================================================ the "Analyze a stock" tab (DESIGN 10)

ANALYSIS_KEYS = {"ok", "kind", "generated_at", "query", "symbol", "name", "industry", "isin", "alternatives", "price",
                 "market", "odds", "technical", "smc", "fundamentals", "news", "big_money", "verdict", "warnings", "data",
                 "disclaimer"}
ODDS_KEYS = {"available", "method", "atr_pct", "horizons", "touch_up", "close_up", "touch_down", "confidence_upside",
             "query", "base_rate", "calibration", "notes"}
SMC_EVIDENCE = ("SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance "
                "(see docs/research/smc-spec.md).")
ANALYSIS_MOCKS = ("analysis_RELIANCE.json", "analysis_M_and_M.json")


def drawable_times(d):
    """Every bar time a drawables document (smc-spec 9.2) refers to."""
    out = []
    for z in d.get("zones", []):
        out += [z["from"], z["created"]] + ([z["to"]] if z.get("to") is not None else [])
    for ln in d.get("lines", []):
        out += [ln["from"], ln["to"]]
    for q in d.get("liquidity", []):
        out += [q["from"]] + ([q["to"]] if q.get("to") is not None else [])
    out += [m["time"] for m in d.get("markers", [])] + [p["time"] for p in d.get("pivots", [])]
    if d.get("range"):
        out.append(d["range"]["from"])
    return out


class AnalyzeMockServerCase(unittest.TestCase):
    """/api/search, /api/analyze and /api/chart?smc=1 in --mock mode (DESIGN 10.4), plus the first screen's
    SMC filter (10.7)."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0, mock=True, mock_delay=0.3)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def run_job(self, path, body, timeout=15):
        res, doc = self.c.json("POST", path, body)
        self.assertEqual(res.status, 200, doc)
        self.assertRegex(doc["job_id"], r"^[a-f0-9]{16}$")
        stages, deadline = [], time.time() + timeout
        while time.time() < deadline:
            res, job = self.c.json("GET", "/api/job/" + doc["job_id"])
            self.assertEqual(res.status, 200)
            self.assertEqual(set(job), JOB_KEYS)
            if job["progress"]["stage"] not in stages:
                stages.append(job["progress"]["stage"])
            if job["state"] in ("done", "error"):
                return job, stages
            time.sleep(0.03)
        self.fail("job did not finish")

    # ---------------------------------------------------------------- search
    def test_search_ranks_symbol_alias_and_name(self):
        def first(q):
            res, doc = self.c.json("GET", "/api/search?q=" + urllib_quote(q))
            self.assertEqual(res.status, 200, doc)
            self.assertEqual(set(doc), {"query", "results"})
            for r in doc["results"]:
                self.assertEqual(set(r), {"symbol", "name", "industry", "match", "score"})
                self.assertRegex(r["symbol"], r"^[A-Z0-9&\-]{1,20}\.NS$")
            return doc["results"]
        self.assertEqual((first("reliance")[0]["symbol"], first("reliance")[0]["match"]), ("RELIANCE.NS", "symbol"))
        self.assertEqual(first("m&m")[0]["symbol"], "M&M.NS")                 # the & survives the URL
        self.assertEqual(first("RELIANCE.NS")[0]["symbol"], "RELIANCE.NS")
        self.assertEqual(first("sbi")[0]["symbol"], "SBIN.NS")                # alias table
        self.assertEqual(first("infosys")[0]["symbol"], "INFY.NS")            # whole-word name match
        tata = first("tata motors")
        self.assertEqual({r["symbol"] for r in tata[:2]}, {"TMPV.NS", "TMCV.NS"})   # two listings after the demerger
        self.assertEqual(tata[0]["score"], tata[1]["score"])
        self.assertEqual(first("qqxqzz"), [])
        res, doc = self.c.json("GET", "/api/search?q=mahi&limit=2")
        self.assertEqual(len(doc["results"]), 2)

    def test_search_rejects_bad_input(self):
        for q, field in (("q=r", "q"), ("", "q"), ("q=" + "x" * 61, "q"), ("q=tcs&limit=0", "limit"),
                         ("q=tcs&limit=21", "limit"), ("q=tcs&limit=abc", "limit"), ("q=a%01b", "q")):
            res, doc = self.c.json("GET", "/api/search?" + q)
            self.assertEqual(res.status, 400, q)
            self.assertEqual(doc.get("field"), field, q)
        res, doc = self.c.json("POST", "/api/search", {"q": "tcs"})
        self.assertEqual(res.status, 405)

    # ---------------------------------------------------------------- analyze
    def test_analyze_job_lifecycle_and_contract(self):
        job, stages = self.run_job("/api/analyze", {"query": "reliance"})
        self.assertEqual(job["state"], "done", job["error"])
        r = job["result"]
        self.assertTrue(ANALYSIS_KEYS <= set(r), ANALYSIS_KEYS - set(r))
        self.assertEqual((r["ok"], r["kind"], r["symbol"], r["query"]), (True, "analysis", "RELIANCE.NS", "reliance"))
        self.assertTrue(set(stages) - {"Queued"} <= set(server.ANALYZE_STAGES), stages)
        self.assertIn("Fundamentals", stages)
        self.assertIn("not investment advice", r["disclaimer"])
        res, again = self.c.json("POST", "/api/analyze", {"symbol": "M&M.NS"})
        self.assertEqual(res.status, 200)

    def test_analyze_answers_a_typed_question_exactly(self):
        job, _ = self.run_job("/api/analyze", {"symbol": "m&m", "target_pct": 7, "horizon": "2w"})
        q = job["result"]["odds"]["query"]
        self.assertEqual((q["pct"], q["horizon"]), (7.0, "2w"))
        # method V from the reference tables: k = 7 / ATR%, 10 sessions
        with open(os.path.join(MOCK, "odds_v_tables.json"), encoding="utf-8") as f:
            tables = json.load(f)["curves"]
        atr = job["result"]["odds"]["atr_pct"]
        self.assertAlmostEqual(q["p_touch"], round(server._v_share(tables, "up", 10, 7 / atr), 3), places=3)
        self.assertRegex(q["text"], r"^(About \d+%|Under 3%|Over 97%) chance of touching \+7% \(₹[\d,]+\.\d\d\) within 2 weeks")
        self.assertLess(q["p_close"], q["p_touch"])
        lo, hi = q["band"]
        self.assertLessEqual(lo, q["p_touch"] + 1e-9)
        # a question already in the grid is answered with the grid's own number
        job, _ = self.run_job("/api/analyze", {"symbol": "RELIANCE.NS", "target_pct": 5, "horizon": "1w"})
        o = job["result"]["odds"]
        cell = [x for x in o["touch_up"]["1w"] if x["pct"] == 5][0]
        self.assertAlmostEqual(o["query"]["p_touch"], cell["p"], places=2)

    def test_analyze_ambiguous_not_found_and_unknown(self):
        job, _ = self.run_job("/api/analyze", {"query": "tata motors"})
        r = job["result"]
        self.assertEqual((r["ok"], r["kind"], r["reason"]), (False, "analysis", "ambiguous"))
        self.assertEqual({a["symbol"] for a in r["alternatives"]}, {"TMPV.NS", "TMCV.NS"})
        self.assertIn("demerged", r["message"])
        job, _ = self.run_job("/api/analyze", {"query": "qqxqzz"})
        r = job["result"]
        self.assertEqual((r["ok"], r["reason"]), (False, "not_found"))
        self.assertIn("qqxqzz", r["message"])
        self.assertIsInstance(r["alternatives"], list)
        job, _ = self.run_job("/api/analyze", {"symbol": "ETERNAL.NS"})       # no sample for it in mock mode
        self.assertEqual(job["state"], "error")
        self.assertIn("RELIANCE.NS and M&M.NS", job["error"])
        self.assertNotIn(ROOT, job["error"])

    def test_analyze_rejects_bad_input(self):
        cases = [({}, "query"), ({"query": ""}, "query"), ({"query": "r"}, "query"), ({"query": "x" * 61}, "query"),
                 ({"query": 5}, "query"), ({"symbol": "RELIANCE.BO"}, "symbol"), ({"symbol": ["TCS"]}, "symbol"),
                 ({"symbol": "BAD SYM!"}, "symbol"), ({"query": "tcs", "target_pct": 0}, "target_pct"),
                 ({"query": "tcs", "target_pct": 51}, "target_pct"), ({"query": "tcs", "target_pct": "x"}, "target_pct"),
                 ({"query": "tcs", "horizon": "10y"}, "horizon"), ({"query": "tcs", "horizon": "intraday"}, "horizon")]
        for body, field in cases:
            res, doc = self.c.json("POST", "/api/analyze", body)
            self.assertEqual(res.status, 400, (body, doc))
            self.assertEqual(doc.get("field"), field, (body, doc))
        res, doc = self.c.json("GET", "/api/analyze")
        self.assertEqual(res.status, 405)
        res, doc = self.c.json("POST", "/api/analyze", raw=json.dumps({"query": "tcs"}).encode(),
                               headers={"Content-Type": "text/plain"})
        self.assertEqual(res.status, 415)
        res, doc = self.c.json("POST", "/api/analyze", {"query": "tcs"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(res.status, 403)                      # CSRF guard, as for /api/pick
        p = server.parse_analyze_request({"query": "  Tata   Motors ", "target_pct": "7.5", "horizon": "1M"})
        self.assertEqual((p["query"], p["symbol"], p["target_pct"], p["horizon"]), ("Tata Motors", None, 7.5, "1m"))
        p = server.parse_analyze_request({"symbol": "m&m"})
        self.assertEqual((p["symbol"], p["query"], p["horizon"]), ("M&M.NS", "M&M.NS", "1w"))

    # ---------------------------------------------------------------- chart: 60m / 15m and SMC overlays
    def test_chart_smc_overlay_sits_on_the_chart_bars(self):
        for sym, iv in (("RELIANCE.NS", "1d"), ("RELIANCE.NS", "60m"), ("RELIANCE.NS", "15m"), ("M%26M.NS", "1d"),
                        ("M%26M.NS", "15m"), ("BSE.NS", "1d"), ("BEL.NS", "5m")):
            res, doc = self.c.json("GET", "/api/chart?symbol=%s&interval=%s&bars=2000&smc=1" % (sym, iv))
            self.assertEqual(res.status, 200, (sym, iv, doc))
            self.assertEqual(set(doc), {"symbol", "interval", "provider", "bars", "overlays", "smc"})
            smc = doc["smc"]
            self.assertTrue(smc["available"])
            self.assertEqual(smc["evidence_note"], SMC_EVIDENCE)
            self.assertTrue(smc["summary"])
            d = smc["drawables"]
            self.assertTrue({"zones", "lines", "liquidity", "markers", "pivots", "range"} <= set(d))
            times = {b["time"] for b in doc["bars"]}
            missing = [t for t in drawable_times(d) if t not in times]
            self.assertEqual(missing, [], (sym, iv))
            for z in d["zones"]:
                self.assertLess(z["bottom"], z["top"] + 1e-9)
                self.assertIn(z["colour"], ("up", "down"))
            for m in d["markers"]:
                self.assertIn(m["side"], ("ssl", "bsl"))
            if iv != "1d":
                self.assertIsInstance(doc["bars"][-1]["time"], int)
        res, doc = self.c.json("GET", "/api/chart?symbol=RELIANCE.NS&interval=60m&bars=50")
        self.assertEqual(res.status, 200)
        self.assertNotIn("smc", doc)
        self.assertEqual(len(doc["bars"]), 50)
        res, doc = self.c.json("GET", "/api/chart?symbol=TCS.NS&interval=1d&smc=1")
        self.assertEqual(res.status, 200)
        self.assertTrue(doc["smc"]["available"])
        res, doc = self.c.json("GET", "/api/chart?symbol=TCS.NS&interval=60m")    # no 60m sample for a pick stock
        self.assertEqual(res.status, 404)
        res, doc = self.c.json("GET", "/api/chart?symbol=TCS.NS&smc=maybe")
        self.assertEqual((res.status, doc.get("field")), (400, "smc"))

    # ---------------------------------------------------------------- first screen: SMC on picks and the filter
    def test_picks_carry_smc_and_the_filter_is_a_preference(self):
        res, doc = self.c.json("POST", "/api/pick", {"capital": 100000, "pct": 4, "period": "1w", "risk_amount": 1000,
                                                     "universe": "nifty50"})
        job = doc["job_id"]
        while True:
            res, j = self.c.json("GET", "/api/job/" + job)
            if j["state"] in ("done", "error"):
                break
            time.sleep(0.03)
        plain = j["result"]
        self.assertFalse(plain["inputs"]["smc_filter"])
        for p in [plain["best"]] + plain["alternatives"]:
            s = p["smc"]
            self.assertIn(s["bias"], ("bullish", "bearish", "neutral"))
            self.assertIn(s["zone"], ("premium", "discount", "equilibrium", None))
            self.assertIsInstance(s["aligned"], bool)
            self.assertTrue({"bullish_ob", "bullish_fvg", "buy_side_liquidity", "sell_side_liquidity"} <= set(s["nearest"]))
            self.assertEqual(s["evidence_note"], SMC_EVIDENCE)
        # intraday sample: the best pick (BEL) is not bullish, so with the filter nothing is eligible
        job, _ = self.run_job("/api/pick", {"capital": 100000, "pct": 0.8, "period": "intraday", "risk_amount": 1000,
                                            "universe": "nifty50", "smc_filter": True})
        r = job["result"]
        self.assertTrue(r["inputs"]["smc_filter"])
        self.assertIsNone(r["best"])
        self.assertIn("SMC", r["no_pick_reason"])
        self.assertEqual([p["rank"] for p in r["alternatives"]], list(range(1, len(r["alternatives"]) + 1)))
        for p in r["alternatives"]:
            self.assertFalse(p["eligible"])
            if p["smc"]["bias"] != "bullish":
                self.assertIn("SMC structure", p["ineligible_reason"])
        self.assertTrue(any("preference, not an edge" in w for w in r["warnings"]))
        # the odds never change with the filter (SMC showed no edge)
        job2, _ = self.run_job("/api/pick", {"capital": 100000, "pct": 0.8, "period": "intraday", "risk_amount": 1000,
                                             "universe": "nifty50"})
        before = {p["symbol"]: p["probability"]["target_first"] for p in [job2["result"]["best"]] + job2["result"]["alternatives"]}
        after = {p["symbol"]: p["probability"]["target_first"] for p in r["alternatives"]}
        self.assertEqual(before, after)
        res, doc = self.c.json("POST", "/api/pick", {"capital": 100000, "pct": 3, "period": "1w", "smc_filter": "yes"})
        self.assertEqual((res.status, doc.get("field")), (400, "smc_filter"))
        self.assertFalse(server.parse_pick_request({"capital": 1, "pct": 1, "period": "1w"})["smc_filter"])
        self.assertTrue(server.parse_pick_request({"capital": 1, "pct": 1, "period": "1w", "smc_filter": True})["smc_filter"])


def urllib_quote(text):
    import urllib.parse
    return urllib.parse.quote(text)


class AnalysisMockDataCase(unittest.TestCase):
    """app/mock/analysis_*.json follow DESIGN 10.3 and the honesty rules of 10.1."""

    def load(self, name):
        with open(os.path.join(MOCK, name), encoding="utf-8") as f:
            return json.load(f)

    def test_contract_and_honesty(self):
        tables = self.load("odds_v_tables.json")["curves"]
        for name in ANALYSIS_MOCKS:
            r = self.load(name)
            self.assertTrue(ANALYSIS_KEYS <= set(r), (name, ANALYSIS_KEYS - set(r)))
            self.assertEqual(server.mock_analysis_name(r["symbol"]), name)
            o = r["odds"]
            self.assertTrue(ODDS_KEYS <= set(o), (name, ODDS_KEYS - set(o)))
            self.assertEqual(o["method"], "volatility-scaled pooled history (method V)")
            hz = {h["key"]: h["sessions"] for h in o["horizons"]}
            self.assertEqual(hz, {"1d": 1, "1w": 5, "2w": 10, "1m": 21, "3m": 63})
            for key, rows in o["touch_up"].items():
                ps = [x["p"] for x in sorted(rows, key=lambda x: x["pct"])]
                self.assertEqual(ps, sorted(ps, reverse=True), (name, key))      # a bigger move is never likelier
                for x in rows:
                    self.assertTrue(0 <= x["p"] <= 1)
                    # every number is method V on the stock's ATR, nothing added (DESIGN 10.1)
                    self.assertAlmostEqual(x["p"], round(server._v_share(tables, "up", hz[key], x["pct"] / o["atr_pct"]), 3),
                                           delta=0.006, msg=(name, key, x))
            for key, c in o["confidence_upside"].items():
                self.assertLess(c["80"], c["50"])
                self.assertLess(c["50"], c["20"])
            q = o["query"]
            self.assertRegex(q["text"], r"^About \d+% chance of touching \+5% \(₹[\d,]+\.\d\d\) within 1 week; about \d+% of closing")
            self.assertEqual(o["base_rate"]["touch_5pct_1w"], 0.162)
            self.assertIn("79.9%", o["calibration"]["note"])
            self.assertEqual(r["smc"]["evidence_note"], SMC_EVIDENCE)
            self.assertEqual(set(r["smc"]["drawables"]), {"1d", "60m", "15m"})
            self.assertEqual(set(r["smc"]["timeframes"]), {"1d", "60m", "15m"})
            v = r["verdict"]
            self.assertIn(v["label"], ("Bullish", "Neutral", "Bearish"))
            self.assertIn("never changes the odds", v["honesty"])
            self.assertAlmostEqual(sum(p["weight"] for p in v["pillars"].values()), 1.0, places=6)
            want = sum(v["pillars"][k]["weight"] * r[k]["score"] for k in ("technical", "news", "big_money", "fundamentals"))
            self.assertAlmostEqual(v["overall"], want, delta=0.06)
            self.assertTrue(0 <= v["agreement"] <= 100)
            cs = r["big_money"]["consensus"]
            self.assertEqual(cs["note"], "From headlines in the last 30 days, not a full analyst consensus.")
            self.assertEqual(cs["n"], len(r["big_money"]["broker_calls"]))
            # no new Moneycontrol endpoints, no paywalled fields: headline links and NSE files only
            blob = json.dumps(r)
            for banned in ("priceapi.moneycontrol", "api.moneycontrol", "price-forecast", "mccode", "displayLock"):
                self.assertNotIn(banned, blob, (name, banned))
            for it in r["news"]["items"] + r["big_money"]["broker_calls"]:
                # NSE filings link to NSE's own files; Economic Times items are site-search links or ET pages
                if it.get("official") or it.get("source") == "NSE filing":
                    ok = it["url"].startswith(("https://nsearchives.nseindia.in/", "https://nsearchives.nseindia.com/",
                                               "https://www.nseindia.com/", "https://www.nseindia.in/",
                                               "https://nseindia.in/", "https://archives.nseindia.com/"))
                else:
                    ok = it["url"].startswith(("https://news.google.com/", "https://economictimes.indiatimes.com/",
                                               "https://m.economictimes.com/"))
                self.assertTrue(ok, it["url"])
            for l in r["fundamentals"]["links"]:
                self.assertTrue(l["url"].startswith("https://nsearchives.nseindia.in/"), l["url"])
            self.assertIn("not investment advice", r["disclaimer"])
            dumped = json.dumps(r, allow_nan=False)
            self.assertNotIn(ROOT, dumped)

    def test_analysis_drawables_match_the_chart_files(self):
        for name in ANALYSIS_MOCKS:
            r = self.load(name)
            for iv in ("1d", "60m", "15m"):
                chart = self.load(server.mock_chart_name(r["symbol"], iv))
                times = {b["time"] for b in chart["bars"]}
                d = r["smc"]["drawables"][iv]
                self.assertEqual([t for t in drawable_times(d) if t not in times], [], (name, iv))
                self.assertEqual(d, self.load(server.mock_chart_name(r["symbol"], iv).replace("chart_", "smc_", 1))["drawables"])
        rel = self.load("analysis_RELIANCE.json")
        st = rel["smc"]["timeframes"]["1d"]
        # smc-spec 12.1: the swing CHoCH of Wed 11 Nov above 1,333.00, premium of the 1,152.20 - 1,390.00 range
        self.assertEqual((st["last_event"]["type"], st["last_event"]["time"], st["last_event"]["level"]), ("CHoCH", "2026-11-11", 1333.0))
        self.assertEqual((st["premium_discount"]["zone"], st["premium_discount"]["range"]), ("premium", [1152.2, 1390.0]))

    def test_ambiguous_and_search_samples(self):
        amb = self.load("analysis_ambiguous.json")
        self.assertEqual((amb["ok"], amb["reason"], amb["query"]), (False, "ambiguous", "tata motors"))
        idx = self.load("search_index.json")
        syms = {r["symbol"] for r in idx["rows"]}
        self.assertTrue({"RELIANCE.NS", "M&M.NS", "TMPV.NS", "TMCV.NS", "SBIN.NS"} <= syms)
        for alias, codes in idx["aliases"].items():
            for c in codes:
                self.assertIn(c + ".NS", syms, alias)


class AnalyzeFrontEndCase(unittest.TestCase):
    """Source-level guards for the analyze tab and the first screen's SMC (DESIGN 10.5, 10.7)."""

    @classmethod
    def setUpClass(cls):
        def read(name):
            with open(os.path.join(STATIC, name), encoding="utf-8") as f:
                return f.read()
        cls.js, cls.az, cls.smc, cls.css, cls.html = (read("app.js"), read("analyze.js"), read("smc-overlay.js"),
                                                      read("styles.css"), read("index.html"))

    def test_new_scripts_parse_and_load_in_order(self):
        if os.path.exists(JSC):
            for name in ("analyze.js", "smc-overlay.js"):
                out = subprocess.run([JSC, "-e", 'checkSyntax("%s")' % os.path.join(STATIC, name)],
                                     capture_output=True, text=True, timeout=60)
                self.assertEqual(out.returncode, 0, (name, out.stdout, out.stderr))
        h = self.html
        self.assertLess(h.index("lightweight-charts.standalone"), h.index("/static/smc-overlay.js"))
        self.assertLess(h.index("/static/smc-overlay.js"), h.index("/static/app.js"))
        self.assertLess(h.index("/static/app.js"), h.index("/static/analyze.js"))
        for src in (self.az, self.smc):
            self.assertNotIn("innerHTML", src)                        # API text is inserted as text only
            self.assertNotIn("eval(", src)

    def test_tabs_search_and_states(self):
        h = self.html
        for needle in ('href="#find"', 'href="#analyze"', 'href="#news"', 'href="#us"', 'aria-current="page"',
                       'role="combobox"', 'aria-controls="az-list"',
                       'aria-autocomplete="list"', 'role="listbox"', 'id="az-recent"', 'id="az-view"'):
            self.assertIn(needle, h)
        self.assertNotIn('id="analyze"', h)            # a hash route must not jump to an element
        for needle in ("ArrowDown", "ArrowUp", "Escape", "aria-activedescendant", "aria-selected"):
            self.assertIn(needle, self.az)
        # recent searches live in localStorage, always inside try / catch
        self.assertEqual(self.az.count("window.localStorage."), self.az.count("try { window.localStorage.") +
                         self.az.count("JSON.parse(window.localStorage.") +
                         self.az.count("try { const v = window.localStorage."))
        self.assertIn("try {\n      const v = JSON.parse(window.localStorage.", self.az)
        for text in ("about 20-40 s", "Which \u201c", "No NSE stock matches", "The analysis failed", "More than one match"):
            self.assertIn(text, self.az)
        self.assertIn('hashchange', self.js)
        self.assertIn('"#analyze/" + encSym(', self.az)
        self.assertIn("encodeURIComponent(s)", self.az)                 # M&M.NS -> M%26M.NS in the route and the API

    def test_exact_honesty_wording(self):
        # method doc 5.4 and DESIGN 10.1: "about N%", the horizon, the base rate, no SMC boost
        for text in ("How far could it go? (from history, not a forecast)", "Forecasts like this came true ",
                     "4 in 5 similar cases reached at least +", " · 1 in 2 reached +", " · 1 in 5 reached +",
                     "and 1 in 2 dipped at least −", "close to a coin flip. None of the methods we tested could call the direction better than that.",
                     "is a stretch for this stock: it happened in ", "is a 50/50 move.",
                     "An 80% chance of +5% in one week has appeared in only about 1 in 1,000 past stock-weeks, all in crash-level volatility. Be wary of anyone promising it.",
                     "Agreement measures how strongly and consistently the four readings point the same way. It is not a probability and has not been shown to predict returns.",
                     "They do not change the chances in", "Overall: ", " · agreement ", "Stocks moving like ", "past cases.",
                     "not a full analyst consensus", "Base rate", "under 3%", "over 97%"):
            self.assertIn(text, self.az, text)
        self.assertIn(SMC_EVIDENCE, self.az)
        self.assertIn(SMC_EVIDENCE, self.smc)
        self.assertIn(SMC_EVIDENCE, self.js)
        self.assertNotIn("will rise", self.az.lower())
        self.assertNotIn("guarantee", self.az.lower())
        # probabilities are never printed with decimals
        self.assertNotIn("p_touch * 100).toFixed", self.az)

    def test_reads_the_engine_fields_the_review_found(self):
        # the base rate of the question asked, the 3-month survivorship note, the verdict's conflict and
        # why a pillar had no data; SMC zones the price is inside and internal breaks; old filings with years
        for needle in ("q.base_rate && q.base_rate.text", "q.note || hz === \"3m\"", "v.conflict", "why_not",
                       "z.inside ?", "tf.internal_trend", "scope === \"internal\" ? \" (internal)\"",
                       "function dayYear", "clipRows(", "x.action", "cs.unrated"):
            self.assertIn(needle, self.az, needle)
        self.assertIn('ev.scope === "internal" ? "Internal "', self.js)

    def test_first_screen_smc_pieces(self):
        h = self.html
        self.assertIn('id="smc-filter"', h)
        self.assertIn("Require bullish SMC structure", h)
        self.assertIn("A preference, not an edge", h)
        self.assertIn("smc_filter: smcFilter", self.js)
        self.assertIn("function smcChips(p, r)", self.js)
        self.assertIn('(S.smcOn ? "&smc=1" : "")', self.js)
        self.assertIn("Search without the SMC filter", self.js)

    def test_overlay_reads_both_drawable_shapes(self):
        # spec 9.2's dict (the mock, the prototype) and nsetrader.smc.drawables()'s flat typed list
        if not os.path.exists(JSC):
            self.skipTest("JavaScriptCore jsc not available")
        with open(os.path.join(MOCK, "smc_RELIANCE_1d.json"), encoding="utf-8") as f:
            d = json.load(f)["drawables"]
        flat = [dict(d["range"], type="range")] + [dict(z, type="zone") for z in d["zones"]] + \
            [dict(x, type="line") for x in d["lines"]] + [dict(q, type="liquidity") for q in d["liquidity"]] + \
            [dict(m, type="marker") for m in d["markers"]] + [dict(p, type="pivot") for p in d["pivots"]]
        script = ("var window = this; load(%s); var a = NSESmc.normalize(%s), b = NSESmc.normalize(%s);"
                  "var c = {up: '#22c55e', down: '#f04452', neutral: '#8591a3'};"
                  "print(JSON.stringify([NSESmc.counts(a), NSESmc.counts(b), NSESmc.markers(b, c).length, NSESmc.rows(b).length,"
                  " NSESmc.rgba('#22c55e', 0.13), NSESmc.normalize(null).zones.length, NSESmc.markers(b, c, {liquidity: false}).length]));"
                  % (json.dumps(os.path.join(STATIC, "smc-overlay.js")), json.dumps(d), json.dumps(flat)))
        out = subprocess.run([JSC, "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        a, b, nmarks, nrows, wash, empty, hidden = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(a, b)
        self.assertEqual(a["zones"], len(d["zones"]))
        self.assertEqual(nmarks, len(d["markers"]))
        self.assertEqual(nrows, len(d["zones"]) + len(d["lines"]) + len(d["liquidity"]) + len(d["markers"]) + 1)
        self.assertEqual(wash, "rgba(34,197,94,0.13)")
        self.assertEqual((empty, hidden), (0, 0))

    def test_smc_overlay_uses_primitives_and_never_the_entry_blue(self):
        s = self.smc
        for needle in ("attached(p)", "detached()", "updateAllViews()", "paneViews()", 'zOrder()', "useBitmapCoordinateSpace",
                       "timeToCoordinate", "priceToCoordinate", '"bottom"', '"top"', "setLineDash"):
            self.assertIn(needle, s)
        self.assertIn('tok("--up")', s)
        self.assertIn('tok("--down")', s)
        self.assertIn('tok("--ink-3")', s)
        for banned in ("--accent", "--entry-line", "--focus"):
            self.assertNotIn(banned, s)
        self.assertIn("candles.attachPrimitive(", self.az)
        self.assertIn("candles.attachPrimitive(", self.js)
        self.assertIn("SMC.markers(", self.az)
        # 1D / 60m / 15m toggle and the four layer toggles
        self.assertIn('["1d", "60m", "15m"]', self.az)
        self.assertIn('LAYERS = ["zones", "structure", "liquidity", "range"]', s)
        # the overlay is re-created with the chart on a theme change
        self.assertIn('"nse:theme"', self.az)
        self.assertIn('new CustomEvent("nse:theme"', self.js)

    def test_heatmap_tokens_meet_contrast_and_exist_in_both_themes(self):
        css = self.css

        def block(start, end):
            return dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", css[css.index(start):css.index(end)]))

        dark = block(':root[data-theme="dark"]', ':root[data-theme="light"]')
        light = block(':root[data-theme="light"]', "@media (prefers-color-scheme: light)")
        nojs = block("@media (prefers-color-scheme: light)", "*, *::before, *::after")

        def lum(hx):
            hx = hx.strip().lstrip("#")
            ch = [int(hx[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            ch = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
            return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]

        def ratio(a, b):
            la, lb = sorted((lum(a), lum(b)), reverse=True)
            return (la + 0.05) / (lb + 0.05)

        for theme, t in (("dark", dark), ("light", light)):
            lums = []
            for i in range(6):
                bg, ink = t["--heat-%d" % i], t["--heat-ink-%d" % i]
                self.assertGreaterEqual(ratio(bg, ink), 4.5, (theme, i))      # the value printed in every cell
                lums.append(lum(bg))
                if theme == "light":
                    self.assertEqual(nojs["--heat-%d" % i].strip(), bg.strip())
            # one hue, monotone lightness: light theme light -> dark, dark theme dark -> bright
            self.assertEqual(lums, sorted(lums, reverse=(theme == "light")), theme)
            self.assertGreaterEqual(ratio(t["--heat-4"], t["--surface"]), 3.0, theme)   # bars that use it as a mark
        used = set(re.findall(r'tok\("(--[a-z0-9-]+)"\)', self.az + self.smc))
        for name in used:
            self.assertIn(name + ":", css[css.index(':root[data-theme="dark"]'):css.index(':root[data-theme="light"]')], name)
            self.assertIn(name + ":", css[css.index(':root[data-theme="light"]'):css.index("@media (prefers-color-scheme: light)")], name)
        self.assertIn(".heat-5 { background: var(--heat-5); color: var(--heat-ink-5); }", css)


class AnalyzeRealModeCase(unittest.TestCase):
    """Real mode keeps a clean seam: 503 naming the module until nsetrader.search / .analyze exist."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0, mock=False)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.c = Client(cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_search_and_analyze_seams(self):
        if importlib.util.find_spec("nsetrader.search") is None:
            res, doc = self.c.json("GET", "/api/search?q=reliance")
            self.assertEqual(res.status, 503)
            self.assertEqual(doc["missing"], "nsetrader.search")
        res, doc = self.c.json("GET", "/api/search?q=r")
        self.assertEqual(res.status, 400)                      # validation runs before the module check
        if importlib.util.find_spec("nsetrader.analyze") is None:
            res, doc = self.c.json("POST", "/api/analyze", {"query": "reliance"})
            self.assertEqual(res.status, 503)
            self.assertEqual(doc["missing"], "nsetrader.analyze")
            self.assertIn("--mock", doc["error"])
        res, doc = self.c.json("POST", "/api/analyze", {"query": ""})
        self.assertEqual(res.status, 400)

    def test_real_chart_60m_15m_and_smc_field(self):
        with tempfile.TemporaryDirectory() as cache, env(NSETRADER_FIXTURES=FIXTURES, NSETRADER_NOW="2026-11-24 10:16",
                                                          NSETRADER_PROVIDERS=None, NSETRADER_CACHE=cache):
            for iv, per_day in (("60m", 7), ("15m", 25)):
                res, doc = self.c.json("GET", "/api/chart?symbol=RELIANCE.NS&interval=%s&bars=120&smc=1" % iv)
                if res.status == 503:
                    self.skipTest("data layer not importable")
                self.assertEqual(res.status, 200, doc)
                self.assertEqual(len(doc["bars"]), 120)
                self.assertIsInstance(doc["bars"][0]["time"], int)
                self.assertIn("smc", doc)
                self.assertIn("available", doc["smc"])
                if not doc["smc"]["available"]:
                    self.assertTrue(doc["smc"]["reason"])
                gaps = {b2["time"] - b1["time"] for b1, b2 in zip(doc["bars"], doc["bars"][1:])}
                self.assertIn({"60m": 3600, "15m": 900}[iv], gaps)


if __name__ == "__main__":
    unittest.main()
