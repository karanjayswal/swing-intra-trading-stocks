"""Holdings storage (docs/design/holdings.md §2, §3): validation, the memory / file / Upstash stores, edit keys,
version checks, the public-site caps, and that nothing personal is ever stored. Offline: Upstash is a fake
Redis behind a stand-in for nsetrader.net.fetch."""

import datetime as dt
import json
import os
import shutil
import tempfile
import unittest

from nsetrader import env, net
from nsetrader import holdingsstore as HS

TODAY = dt.date(2026, 12, 3)
ROWS = [{"symbol": "reliance", "qty": 40, "avg_price": 1287.5, "buy_date": "2024-06-12"},
        {"symbol": "M&M.NS", "qty": "12", "avg_price": "2,990.00"}]


class Clean(unittest.TestCase):
    def test_normalizes_and_drops_extra_fields(self):
        out, merged = HS.clean(ROWS + [{"symbol": "RELIANCE.NS", "qty": 10, "avg_price": 1300, "name": "Karan",
                                        "client_id": "AB1234"}], today=TODAY)
        self.assertEqual(merged, 1)
        self.assertEqual(out[0], {"symbol": "RELIANCE.NS", "qty": 50, "avg_price": 1290.0, "buy_date": "2024-06-12"})
        self.assertEqual(out[1], {"symbol": "M&M.NS", "qty": 12, "avg_price": 2990.0, "buy_date": None})
        self.assertNotIn("Karan", json.dumps(out))

    def test_field_errors(self):
        cases = [([], "holdings"), ("x", "holdings"), ([1], "holdings[0]"),
                 ([{"symbol": "", "qty": 1, "avg_price": 1}], "holdings[0].symbol"),
                 ([{"symbol": "TCS", "qty": 1.5, "avg_price": 1}], "holdings[0].qty"),
                 ([{"symbol": "TCS", "qty": 0, "avg_price": 1}], "holdings[0].qty"),
                 ([{"symbol": "TCS", "qty": True, "avg_price": 1}], "holdings[0].qty"),
                 ([{"symbol": "TCS", "qty": 1, "avg_price": 0}], "holdings[0].avg_price"),
                 ([{"symbol": "TCS", "qty": 1, "avg_price": "abc"}], "holdings[0].avg_price"),
                 ([{"symbol": "TCS", "qty": 1, "avg_price": 1, "buy_date": "2027-01-01"}], "holdings[0].buy_date"),
                 ([{"symbol": "TCS", "qty": 1, "avg_price": 1, "buy_date": "12/01/2025"}], "holdings[0].buy_date"),
                 ([{"symbol": "not a symbol!", "qty": 1, "avg_price": 1}], "holdings[0].symbol")]
        for value, field in cases:
            with self.assertRaises(HS.HoldingsError, msg=repr(value)) as cm:
                HS.clean(value, today=TODAY)
            self.assertEqual(cm.exception.field, field, repr(value))

    def test_merged_lots_respect_the_share_cap(self):
        rows = [{"symbol": "TCS", "qty": 6000000, "avg_price": 1}, {"symbol": "TCS.NS", "qty": 6000000, "avg_price": 1}]
        with self.assertRaises(HS.HoldingsError) as cm:
            HS.clean(rows, today=TODAY)
        self.assertEqual(cm.exception.field, "holdings")

    def test_unlisted_symbols_are_kept(self):
        # ETFs (NIFTYBEES) and new listings are not in the bundled equity list; their prices may still load
        out, _ = HS.clean([{"symbol": "NIFTYBEES", "qty": 10, "avg_price": 250}], today=TODAY)
        self.assertEqual(out[0]["symbol"], "NIFTYBEES.NS")

    def test_at_most_100_stocks(self):
        rows = [{"symbol": "S%03dX" % i, "qty": 1, "avg_price": 1} for i in range(101)]
        with self.assertRaises(HS.HoldingsError):
            HS.clean(rows, today=TODAY)

    def test_ids_and_aliases(self):
        pid = HS.new_id()
        self.assertTrue(HS.valid_id(pid))
        self.assertFalse(HS.valid_id("../etc/pas"))
        self.assertFalse(HS.valid_id("ABCDEFGHIJ"))
        self.assertEqual(HS.alias_for(pid), HS.alias_for(pid))
        self.assertRegex(HS.alias_for(pid), r"^[A-Z][a-z]+ [A-Z][a-z]+$")


class _Contract(object):
    """The same checks for every store."""

    def make(self):
        raise NotImplementedError

    def test_round_trip(self):
        st = self.make()
        rows, _ = HS.clean(ROWS, today=TODAY)
        pf, key = st.create(rows)
        self.assertTrue(HS.valid_id(pf["id"]))
        self.assertNotIn("edit_hash", pf)
        self.assertEqual(pf["version"], 1)
        self.assertEqual(st.get(pf["id"])["holdings"], rows)
        self.assertTrue(st.verify(pf["id"], key))
        self.assertFalse(st.verify(pf["id"], key[:-1] + ("A" if key[-1] != "A" else "B")))
        self.assertFalse(st.verify(pf["id"], "short"))
        with self.assertRaises(HS.BadKey):
            st.update(pf["id"], "x" * 43, rows[:1], 1)
        with self.assertRaises(HS.VersionConflict):
            st.update(pf["id"], key, rows[:1], 5)
        pf2 = st.update(pf["id"], key, rows[:1], 1)
        self.assertEqual(pf2["version"], 2)
        self.assertEqual(st.get(pf["id"])["count"], 1)
        listed = st.list()
        self.assertEqual(listed[0]["id"], pf["id"])
        self.assertEqual(set(listed[0]), {"id", "alias", "count", "created_at", "updated_at"})
        with self.assertRaises(KeyError):
            st.update("abcdefghij", key, rows, None)
        self.assertTrue(st.delete(pf["id"], key))
        self.assertIsNone(st.get(pf["id"]))
        self.assertEqual(st.list(), [])

    def test_hourly_cap(self):
        os.environ["NSETRADER_HOLDINGS_MAX_NEW_PER_HOUR"] = "2"
        try:
            st = self.make()
            rows, _ = HS.clean(ROWS, today=TODAY)
            st.create(rows)
            st.create(rows)
            with self.assertRaises(HS.LimitError):
                st.create(rows)
        finally:
            os.environ.pop("NSETRADER_HOLDINGS_MAX_NEW_PER_HOUR", None)

    def test_total_cap(self):
        os.environ["NSETRADER_HOLDINGS_MAX_TOTAL"] = "1"
        try:
            st = self.make()
            rows, _ = HS.clean(ROWS, today=TODAY)
            st.create(rows)
            with self.assertRaises(HS.LimitError):
                st.create(rows)
        finally:
            os.environ.pop("NSETRADER_HOLDINGS_MAX_TOTAL", None)


class Memory(_Contract, unittest.TestCase):
    def make(self):
        return HS.MemoryStore()


class File(_Contract, unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="holdings-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self):
        return HS.FileStore(self.dir)

    def test_the_key_is_never_on_disk(self):
        st = self.make()
        rows, _ = HS.clean(ROWS, today=TODAY)
        pf, key = st.create(rows)
        with open(os.path.join(self.dir, pf["id"] + ".json"), encoding="utf-8") as fh:
            raw = fh.read()
        self.assertNotIn(key, raw)
        doc = json.loads(raw)
        self.assertEqual(set(doc), {"id", "alias", "created_at", "updated_at", "version", "edit_hash", "holdings"})
        self.assertEqual(set(doc["holdings"][0]), {"symbol", "qty", "avg_price", "buy_date"})


class FakeRedis(object):
    """Just enough Redis for the store, behind a fake net.fetch."""

    TOKEN = "AXtokenSECRET123"

    def __init__(self):
        self.kv, self.z, self.calls = {}, {}, []
        self.fail = None

    def run(self, cmd):
        op, args = cmd[0].upper(), cmd[1:]
        if op == "GET":
            return self.kv.get(args[0])
        if op == "SET":
            self.kv[args[0]] = args[1]
            return "OK"
        if op == "DEL":
            return 1 if self.kv.pop(args[0], None) is not None else 0
        if op == "MGET":
            return [self.kv.get(k) for k in args]
        if op == "INCR":
            self.kv[args[0]] = str(int(self.kv.get(args[0], "0")) + 1)
            return int(self.kv[args[0]])
        if op == "EXPIRE":
            return 1
        if op == "ZADD":
            self.z.setdefault(args[0], {})[args[2]] = float(args[1])
            return 1
        if op == "ZREM":
            return 1 if self.z.get(args[0], {}).pop(args[1], None) is not None else 0
        if op == "ZCARD":
            return len(self.z.get(args[0], {}))
        if op == "ZREVRANGE":
            items = sorted(self.z.get(args[0], {}).items(), key=lambda kv: -kv[1])
            return [k for k, _ in items[int(args[1]):int(args[2]) + 1]]
        raise AssertionError("unexpected command %s" % op)

    def fetch(self, url, *, headers=None, data=None, timeout=20, retries=2, session=None):
        self.calls.append((url, headers))
        if self.fail:
            raise net.NetError(self.fail)
        assert headers["Authorization"] == "Bearer " + self.TOKEN
        body = json.loads(data.decode("utf-8"))
        if url.endswith("/pipeline"):
            return json.dumps([{"result": self.run(c)} for c in body]).encode()
        return json.dumps({"result": self.run(body)}).encode()


class Upstash(_Contract, unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.real = net.fetch
        net.fetch = self.redis.fetch

    def tearDown(self):
        net.fetch = self.real

    def make(self):
        return HS.UpstashStore("https://example-12345.upstash.io", FakeRedis.TOKEN)

    def test_layout_and_secret_token(self):
        st = self.make()
        rows, _ = HS.clean(ROWS, today=TODAY)
        pf, key = st.create(rows)
        self.assertIn("nsh:pf:" + pf["id"], self.redis.kv)
        self.assertIn(pf["id"], self.redis.z["nsh:index"])
        self.assertNotIn(key, json.dumps(self.redis.kv))
        self.assertNotIn(FakeRedis.TOKEN, repr(st))
        self.assertTrue(all(u.startswith("https://example-12345.upstash.io") for u, _ in self.redis.calls))
        self.assertTrue(all(FakeRedis.TOKEN not in u for u, _ in self.redis.calls))

    def test_errors_never_carry_the_token(self):
        st = self.make()
        self.redis.fail = "HTTP 401 from example.upstash.io token=" + FakeRedis.TOKEN
        with self.assertRaises(HS.StoreError) as cm:
            st.list()
        self.assertNotIn(FakeRedis.TOKEN, str(cm.exception))
        self.assertIn("Upstash", str(cm.exception))


class Choice(unittest.TestCase):
    KEYS = ("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_URL", "KV_REST_API_TOKEN", "VERCEL",
            "NSETRADER_ENV_FILE")

    def setUp(self):
        self.saved = {k: os.environ.pop(k, None) for k in self.KEYS}
        os.environ["NSETRADER_ENV_FILE"] = os.path.join(tempfile.gettempdir(), "no-such-env-file-holdings")
        env._reset()
        HS.reset_store()

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        env._reset()
        HS.reset_store()

    def test_local_is_files(self):
        self.assertIsInstance(HS.get_store(), HS.FileStore)

    def test_hosted_without_upstash_is_none(self):
        os.environ["VERCEL"] = "1"
        st = HS.get_store()
        self.assertIsInstance(st, HS.NoStore)
        self.assertFalse(st.status()["ready"])
        self.assertIn("Upstash", st.status()["reason"])
        self.assertEqual(st.list(), [])
        with self.assertRaises(HS.StoreError):
            st.create([])

    def test_vercel_integration_names(self):
        os.environ.update(VERCEL="1", KV_REST_API_URL="https://x.upstash.io", KV_REST_API_TOKEN="t")
        self.assertIsInstance(HS.get_store(), HS.UpstashStore)

    def test_upstash_names_win_and_need_https(self):
        os.environ.update(UPSTASH_REDIS_REST_URL="http://plain.example", UPSTASH_REDIS_REST_TOKEN="t")
        self.assertIsInstance(HS.get_store(), HS.FileStore)


if __name__ == "__main__":
    unittest.main()
