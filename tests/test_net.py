"""nsetrader.net: CA bundle order, fetch (gzip, retries, 429, re-prime), rate limits, disk cache.

Offline: a local HTTP server on 127.0.0.1 stands in for the internet. Live checks need NSETRADER_LIVE=1.
"""

import gzip
import http.server
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from nsetrader import PROJECT_ROOT, net

LIVE = os.environ.get("NSETRADER_LIVE") == "1"


class _Handler(http.server.BaseHTTPRequestHandler):
    hits = {}
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def _count(self):
        with self.lock:
            self.hits[self.path] = self.hits.get(self.path, 0) + 1
            return self.hits[self.path]

    def _send(self, code, body=b"", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        n = self._count()
        p = self.path
        if p == "/ok":
            self._send(200, b"hello")
        elif p == "/gzip":
            self._send(200, gzip.compress(b'{"a": 1}'), {"Content-Encoding": "gzip"})
        elif p == "/headers":
            self._send(200, json.dumps({"ua": self.headers.get("User-Agent"),
                                        "referer": self.headers.get("Referer")}).encode())
        elif p == "/429":
            self._send(429, b"Too Many Requests", {"Retry-After": "2"})
        elif p == "/flaky":
            self._send(500 if n <= 2 else 200, b"ok" if n > 2 else b"err")
        elif p == "/always500":
            self._send(503, b"down")
        elif p == "/404":
            self._send(404, b"no")
        elif p == "/html":
            self._send(200, b"<!DOCTYPE html><html>NSE</html>")
        elif p == "/prime":
            self._send(403, b"denied", {"Set-Cookie": "nsit=abc%d; Path=/" % n})
        elif p == "/always403":
            self._send(403, b"denied")
        elif p == "/api":
            cookie = self.headers.get("Cookie") or ""
            if n == 1 or "nsit=" not in cookie:
                self._send(403, b"denied")
            else:
                self._send(200, json.dumps({"cookie": cookie}).encode())
        else:
            self._send(404, b"?")

    def do_POST(self):
        self._count()
        length = int(self.headers.get("Content-Length") or 0)
        self._send(200, self.rfile.read(length))


class LocalServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        _Handler.hits.clear()
        net.clear_cooldowns()
        self._backoff = mock.patch.object(net, "_backoff", lambda attempt: None)
        self._backoff.start()

    def tearDown(self):
        self._backoff.stop()
        net.clear_cooldowns()


class TestRefused(LocalServerCase):
    """A host that still answers 403 after a fresh prime (NSE's API since 2026-12-03) is not asked again for
    REFUSED_S: later requests fail at once, without priming, so a page's budget is not spent on refusals."""

    def test_refusal_is_remembered(self):
        s = net.Session(prime_urls=[self.base + "/prime"])
        with self.assertRaises(net.NetError) as cm:
            net.fetch(self.base + "/always403", session=s)
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(_Handler.hits.get("/always403"), 2)             # the first try and one after re-priming
        primes = s.prime_count
        self.assertIn("127.0.0.1", net.refused_hosts())
        with self.assertRaises(net.NetError) as cm:
            net.fetch(self.base + "/always403", session=s)
        self.assertEqual(cm.exception.status, 403)
        self.assertIn("not asking again", str(cm.exception))
        self.assertEqual(_Handler.hits.get("/always403"), 2)             # nothing sent
        self.assertEqual(s.prime_count, primes)                          # no priming either
        net.clear_cooldowns()
        self.assertEqual(net.refused_hosts(), {})
        self.assertEqual(net.fetch(self.base + "/ok"), b"hello")

    def test_a_403_without_a_session_is_not_remembered(self):
        with self.assertRaises(net.NetError):
            net.fetch(self.base + "/always403")
        self.assertEqual(net.refused_hosts(), {})

    def test_a_reprime_that_works_is_not_a_refusal(self):
        s = net.Session(prime_urls=[self.base + "/prime"])
        net.fetch(self.base + "/api", session=s)
        self.assertEqual(net.refused_hosts(), {})


class TestFetch(LocalServerCase):
    def test_plain_and_gzip(self):
        self.assertEqual(net.fetch(self.base + "/ok"), b"hello")
        self.assertEqual(net.fetch_json(self.base + "/gzip"), {"a": 1})

    def test_browser_user_agent_and_custom_header(self):
        j = net.fetch_json(self.base + "/headers", headers={"Referer": "https://example.invalid/"})
        self.assertTrue(j["ua"].startswith("Mozilla/5.0"))
        self.assertNotIn("nsetrader", j["ua"].lower())
        self.assertEqual(j["referer"], "https://example.invalid/")

    def test_post(self):
        self.assertEqual(net.fetch(self.base + "/post", data={"x": "1&2"}), b"x=1%262")

    def test_429_raises_rate_limited_without_retry_and_cools_down(self):
        with self.assertRaises(net.RateLimited) as cm:
            net.fetch(self.base + "/429", retries=5)
        self.assertEqual(cm.exception.status, 429)
        self.assertEqual(cm.exception.host, "127.0.0.1")
        self.assertEqual(_Handler.hits["/429"], 1)
        # inside the Retry-After window no request goes out at all
        with self.assertRaises(net.RateLimited):
            net.fetch(self.base + "/ok")
        self.assertNotIn("/ok", _Handler.hits)
        self.assertTrue(issubclass(net.RateLimited, net.NetError))

    def test_429_stops_threads_queued_for_the_host(self):
        net.set_min_interval("127.0.0.1", 0.2)
        try:
            errors = []

            def go():
                try:
                    net.fetch(self.base + "/429")
                except net.RateLimited as e:
                    errors.append(e)

            threads = [threading.Thread(target=go) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(errors), 5)
            self.assertEqual(_Handler.hits["/429"], 1)   # one request, not a retry storm
        finally:
            net.set_min_interval("127.0.0.1", 0.0)

    def test_5xx_retried_with_backoff(self):
        self.assertEqual(net.fetch(self.base + "/flaky", retries=2), b"ok")
        self.assertEqual(_Handler.hits["/flaky"], 3)

    def test_5xx_gives_up(self):
        with self.assertRaises(net.NetError) as cm:
            net.fetch(self.base + "/always500", retries=1)
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(_Handler.hits["/always500"], 2)

    def test_4xx_not_retried(self):
        with self.assertRaises(net.NetError) as cm:
            net.fetch(self.base + "/404", retries=3)
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(_Handler.hits["/404"], 1)

    def test_fetch_json_rejects_html(self):
        with self.assertRaises(net.NetError) as cm:
            net.fetch_json(self.base + "/html")
        self.assertIn("expected JSON", str(cm.exception))

    def test_connection_error_is_net_error(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        srv.server_close()  # nothing listens there now
        with self.assertRaises(net.NetError) as cm:
            net.fetch("http://127.0.0.1:%d/ok" % port, retries=1, timeout=2)
        self.assertIsNone(cm.exception.status)

    def test_session_primes_and_reprimes_on_403(self):
        s = net.Session(headers={"Referer": self.base + "/"}, prime_urls=[self.base + "/prime"])
        j = net.fetch_json(self.base + "/api", session=s)
        self.assertIn("nsit=", j["cookie"])
        self.assertEqual(s.prime_count, 2)       # primed once up front, again after the 403
        self.assertEqual(_Handler.hits["/api"], 2)
        self.assertIn("nsit", s.cookies())


class TestRateLimit(unittest.TestCase):
    def test_min_interval_is_shared_by_threads(self):
        host = "rate-test.invalid"
        net.set_min_interval(host, 0.05)
        stamps = []
        lock = threading.Lock()

        def go():
            net._wait_turn(host)
            with lock:
                stamps.append(time.monotonic())

        t0 = time.monotonic()
        threads = [threading.Thread(target=go) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stamps.sort()
        self.assertGreaterEqual(stamps[-1] - t0, 0.05 * 5 - 0.02)
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        self.assertGreaterEqual(min(gaps), 0.03)

    def test_known_hosts_have_intervals(self):
        self.assertGreater(net.min_interval("priceapi.moneycontrol.com"), 0)
        self.assertGreater(net.min_interval("www.nseindia.com"), 0)
        self.assertGreaterEqual(net.min_interval("query1.finance.yahoo.com"), 1.0)


class TestCABundle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.a = os.path.join(self.tmp, "a.pem")
        self.b = os.path.join(self.tmp, "b.pem")
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(self.root)
        self.c = os.path.join(self.root, "cacert.pem")
        for p in (self.a, self.b, self.c):
            open(p, "w").close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        net.reset_ssl_context()

    def test_order(self):
        env = {"NSETRADER_CA_BUNDLE": self.a, "SSL_CERT_FILE": self.b}
        self.assertEqual(net.resolve_ca_bundle(env, self.root)[:2], (self.a, "NSETRADER_CA_BUNDLE"))
        self.assertEqual(net.resolve_ca_bundle({"SSL_CERT_FILE": self.b}, self.root)[:2], (self.b, "SSL_CERT_FILE"))
        self.assertEqual(net.resolve_ca_bundle({}, self.root)[:2], (self.c, "cacert.pem"))
        os.remove(self.c)
        self.assertEqual(net.resolve_ca_bundle({}, self.root)[:2], (None, "default"))

    def test_missing_env_file_is_skipped(self):
        env = {"NSETRADER_CA_BUNDLE": os.path.join(self.tmp, "nope.pem"), "SSL_CERT_FILE": self.b}
        path, source, skipped = net.resolve_ca_bundle(env, self.root)
        self.assertEqual((path, source), (self.b, "SSL_CERT_FILE"))
        self.assertEqual(skipped, [("NSETRADER_CA_BUNDLE", env["NSETRADER_CA_BUNDLE"])])

    def test_ssl_context_uses_env_bundle_and_never_cert_none(self):
        real = os.path.join(PROJECT_ROOT, "cacert.pem")
        if not os.path.exists(real):
            self.skipTest("cacert.pem not present")
        with mock.patch.dict(os.environ, {"NSETRADER_CA_BUNDLE": real}):
            net.reset_ssl_context()
            ctx = net.ssl_context()
            self.assertIs(ctx, net.ssl_context())  # cached
            self.assertEqual(net.ca_info(), {"path": real, "source": "NSETRADER_CA_BUNDLE"})
            import ssl
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)

    def test_unreadable_bundle_falls_through(self):
        with open(self.a, "w") as fh:
            fh.write("not a certificate")
        real = os.path.join(PROJECT_ROOT, "cacert.pem")
        env = {"NSETRADER_CA_BUNDLE": self.a}
        if os.path.exists(real):
            env["SSL_CERT_FILE"] = real
        with mock.patch.dict(os.environ, env), mock.patch.object(net, "_warn") as warn:
            net.reset_ssl_context()
            net.ssl_context()
            self.assertNotEqual(net.ca_info()["path"], self.a)
            self.assertTrue(warn.called)


class TestCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NSETRADER_CACHE": self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cache_path_is_under_cache_root(self):
        p = net.cache_path("a", "b.json")
        self.assertEqual(p, os.path.join(self.tmp, "a", "b.json"))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "a")))
        self.assertTrue(net.cache_path("..", "x").startswith(self.tmp))

    def test_default_root_is_project_cache(self):
        with mock.patch.dict(os.environ, {"NSETRADER_CACHE": ""}):
            self.assertEqual(net.cache_root(), os.path.join(PROJECT_ROOT, ".cache"))

    def test_cached(self):
        calls = []

        def produce():
            calls.append(1)
            return b"data%d" % len(calls)

        self.assertEqual(net.cached("k/1?x=y", 60, produce), b"data1")
        self.assertEqual(net.cached("k/1?x=y", 60, produce), b"data1")
        self.assertEqual(len(calls), 1)
        self.assertEqual(net.cached("k/1?x=y", 0, produce), b"data2")
        self.assertEqual(net.cached("k/1?x=y", None, produce), b"data2")

    def test_stale_on_error(self):
        net.cached("k2", 60, lambda: b"old")

        def boom():
            raise net.NetError("down")

        self.assertEqual(net.cached("k2", 0, boom, stale_on_error=True), b"old")
        with self.assertRaises(net.NetError):
            net.cached("k2", 0, boom)


@unittest.skipUnless(LIVE, "live network checks need NSETRADER_LIVE=1")
class TestLive(unittest.TestCase):
    def test_nse_archives(self):
        body = net.fetch("https://archives.nseindia.com/content/indices/ind_nifty50list.csv")
        self.assertTrue(body.startswith(b"Company Name,Industry,Symbol,Series,ISIN Code"))

    def test_nse_session_market_status(self):
        j = net.fetch_json(net.NSE_API + "marketStatus", session=net.nse_session())
        self.assertIn("marketState", j)

    def test_yahoo_answers_or_rate_limits(self):
        try:
            j = net.fetch_json("https://query1.finance.yahoo.com/v8/finance/chart/RELIANCE.NS?range=5d&interval=1d")
            self.assertIn("chart", j)
        except net.RateLimited as e:
            self.assertEqual(e.status, 429)


if __name__ == "__main__":
    unittest.main()
