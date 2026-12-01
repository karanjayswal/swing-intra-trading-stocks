"""nsetrader.us.prices: Nasdaq / CNBC / CSV parsing, completed bars only, cache, breaker and fallback."""

import datetime as dt
import os
import shutil
import tempfile
import unittest
from datetime import date
from unittest import mock

from nsetrader import PROJECT_ROOT, net
from nsetrader.us import prices
from nsetrader.us.sources import Source

FIX = os.path.join(PROJECT_ROOT, "tests", "fixtures", "us")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"


def _read(*p):
    with open(os.path.join(FIX, *p), "rb") as fh:
        return fh.read()


class FakeSource(Source):
    """Live-looking source whose answers come from a dict {provider: bytes | Exception}."""

    def __init__(self, answers):
        super().__init__(offline=None)
        self.answers = answers
        self.urls = []

    def get(self, url, headers=None, name=None, timeout=20, retries=1):
        self.urls.append(url)
        key = "nasdaq" if "nasdaq" in url else "cnbc"
        a = self.answers[key]
        if isinstance(a, Exception):
            raise a
        return a


class CacheCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"NSETRADER_CACHE": self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestParse(unittest.TestCase):
    def test_nasdaq(self):
        b = prices.parse_nasdaq(_read("prices", "nasdaq-BRK.B.json"), "BRK.B")
        self.assertEqual(len(b), 6)
        self.assertEqual(b.last_date, date(2026, 11, 30))
        self.assertAlmostEqual(b.c[-1], 574.12)
        self.assertAlmostEqual(b.o[-1], 580.868)
        self.assertEqual(b.v[-1], 7359634.0)
        self.assertTrue(all(b.d[i] < b.d[i + 1] for i in range(len(b) - 1)))   # oldest first
        self.assertTrue(all(b.l[i] <= min(b.o[i], b.c[i]) and b.h[i] >= max(b.o[i], b.c[i]) for i in range(len(b))))

    def test_nasdaq_empty_is_an_error(self):
        with self.assertRaises(prices.PriceError):
            prices.parse_nasdaq(b'{"data":{"totalRecords":0,"tradesTable":{"rows":null}},"status":{}}', "X")
        with self.assertRaises(prices.PriceError):
            prices.parse_nasdaq(b"<html>", "X")

    def test_cnbc(self):
        b = prices.parse_cnbc(_read("prices", "cnbc-AAPL.json"), "AAPL")
        self.assertEqual(len(b), 6)
        self.assertEqual(b.last_date, date(2026, 11, 30))
        self.assertGreater(b.c[-1], 0)

    def test_csv_roundtrip_and_upto(self):
        b = prices.parse_csv(_read("prices", "AAPL.csv"), "AAPL")
        self.assertEqual(len(b), 300)
        b2 = prices.parse_csv(prices.to_csv(b), "AAPL")
        self.assertEqual((b2.d, b2.c), (b.d, b.c))
        cut = b.upto(date(2026, 11, 27))
        self.assertEqual(cut.last_date, date(2026, 11, 27))
        self.assertEqual(len(cut), 299)

    def test_normalize_ticker(self):
        self.assertEqual(prices.normalize_ticker(" brk-b "), "BRK.B")
        self.assertEqual(prices.normalize_ticker("BRK/B"), "BRK.B")
        self.assertEqual(prices.normalize_ticker("aapl"), "AAPL")
        self.assertIn("BRK.B", prices.nasdaq_url("BRK.B", date(2026, 12, 1)))
        self.assertIn("todate=2026-12-01", prices.nasdaq_url("AAPL", date(2026, 12, 1)))


class TestLoad(CacheCase):
    def test_offline_fixture_drops_forming_bar(self):
        src = Source(offline=FIX)
        b = prices.load("AAPL", now="2026-12-01 10:00", source=src)
        self.assertEqual(b.provider, "fixture")
        self.assertEqual(b.last_date, date(2026, 11, 30))
        b = prices.load("AAPL", now="2026-11-30 15:59", source=src)     # 30 Nov still forming
        self.assertEqual(b.last_date, date(2026, 11, 27))

    def test_primary_then_cache(self):
        src = FakeSource({"nasdaq": _read("prices", "nasdaq-BRK.B.json"), "cnbc": net.NetError("no")})
        b = prices.load("BRK.B", now="2026-12-01 10:00", source=src)
        self.assertEqual((b.provider, b.cached), ("nasdaq", False))
        self.assertEqual(len(src.urls), 1)
        b = prices.load("BRK.B", now="2026-12-01 10:00", source=src)   # fresh: last bar = last session
        self.assertEqual((b.provider, b.cached), ("nasdaq", True))
        self.assertEqual(len(src.urls), 1)

    def test_breaker_on_429_falls_back_to_cnbc(self):
        br = prices.Breaker()
        src = FakeSource({"nasdaq": net.RateLimited("429", host="api.nasdaq.com"), "cnbc": _read("prices", "cnbc-AAPL.json")})
        b = prices.load("AAPL", now="2026-12-01 10:00", source=src, breaker=br)
        self.assertEqual(b.provider, "cnbc")
        self.assertIn("nasdaq", br.state())
        src.urls.clear()
        b = prices.load("GOOGL", now="2026-12-01 10:00", source=src, breaker=br)   # nasdaq not tried again
        self.assertEqual(b.provider, "cnbc")
        self.assertEqual(len(src.urls), 1)
        self.assertIn("cnbc.com", src.urls[0])

    def test_breaker_counts_failures_not_missing_tickers(self):
        br = prices.Breaker(trip_after=2)
        br.fail("nasdaq", prices.PriceError("no bars"))
        br.fail("nasdaq", prices.PriceError("no bars"))
        self.assertTrue(br.allowed("nasdaq"))
        br.fail("nasdaq", net.NetError("HTTP 500"))
        br.fail("nasdaq", net.NetError("HTTP 500"))
        self.assertFalse(br.allowed("nasdaq"))

    def test_stale_copy_when_everything_fails(self):
        src = FakeSource({"nasdaq": _read("prices", "nasdaq-BRK.B.json"), "cnbc": net.NetError("down")})
        prices.load("BRK.B", now="2026-12-01 10:00", source=src)
        path = net.cache_path("us", "prices", "nasdaq-BRK_B.csv")
        old = os.path.getmtime(path) - 3600
        os.utime(path, (old, old))
        src.answers["nasdaq"] = net.NetError("down")
        b = prices.load("BRK.B", now="2026-12-02 17:00", source=src)   # wants 2 Dec, cache has 30 Nov
        self.assertTrue(b.cached)
        self.assertIn("stale copy", b.note)

    def test_nothing_at_all(self):
        src = FakeSource({"nasdaq": net.NetError("down"), "cnbc": prices.PriceError("none")})
        with self.assertRaises(prices.PriceError):
            prices.load("ZZZZ", now="2026-12-01 10:00", source=src)

    def test_read_only_cache_is_not_fatal(self):
        src = FakeSource({"nasdaq": _read("prices", "nasdaq-BRK.B.json"), "cnbc": net.NetError("no")})
        with mock.patch("nsetrader.net.write_atomic", side_effect=OSError("read-only")):
            b = prices.load("BRK.B", now="2026-12-01 10:00", source=src)
        self.assertEqual(b.provider, "nasdaq")


@unittest.skipUnless(LIVE, "live network test (NSETRADER_LIVE=1)")
class TestLive(CacheCase):
    def test_nasdaq_and_cnbc(self):
        now = dt.datetime.now(dt.timezone.utc)
        b = prices.load("AAPL", now=now, providers=("nasdaq",))
        self.assertGreater(len(b), 400)
        c = prices.load("MSFT", now=now, providers=("cnbc",))
        self.assertGreater(len(c), 400)


if __name__ == "__main__":
    unittest.main()
