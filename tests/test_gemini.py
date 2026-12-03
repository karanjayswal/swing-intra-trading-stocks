"""nsetrader.gemini: the generateContent call (key in a header, never the URL), JSON output, caching, the
hourly cap, the breaker, the 404/503 model fallback and the lexicon fallback.

Offline: net.fetch is replaced by FakeGemini, which answers in the documented generateContent shape
(candidates[0].content.parts[0].text holding JSON; fixtures constructed in tests/fixtures/news/gemini/). The
.env file is ignored (NSETRADER_ENV_FILE points at a missing file). Live: NSETRADER_LIVE=1 with a real
GEMINI_API_KEY in the environment or .env.
"""

import json
import os
import re
import shutil
import tempfile
import unittest

from nsetrader import env, gemini, net

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEM = os.path.join(ROOT, "tests", "fixtures", "news", "gemini")
FAKE_KEY = "AIzaFAKEtestKEY0123456789abcdefghijkl"
_ENV = ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_MAX_CALLS_PER_HOUR", "NSETRADER_GEMINI", "NSETRADER_ENV_FILE",
        "NSETRADER_CACHE", "NSETRADER_NOW")


def fixture(name):
    with open(os.path.join(GEM, name), encoding="utf-8") as fh:
        return json.load(fh)


def wrap(obj):
    doc = fixture("score_response.json")
    doc["candidates"][0]["content"]["parts"][0]["text"] = json.dumps(obj)
    return json.dumps(doc).encode("utf-8")


def auto_answer(prompt):
    """A plausible model answer for any of gemini's prompts: macro digest from the fixture, else one row per
    numbered line ("12. title"), bullish on rise/gain/jump/record words, bearish on fall/slip/cut/loss words."""
    if "World headlines:" in prompt:
        return json.dumps(fixture("macro_response.json")).encode("utf-8")
    rows = []
    for m in re.finditer(r"^(\d+)\. (.*)$", prompt, re.M):
        text = m.group(2).lower()
        s = 0.6 if re.search(r"\b(rise|rises|gain|gains|jump|jumps|record|surge|soar|rally|rallies|up)\b", text) else \
            -0.5 if re.search(r"\b(fall|falls|slip|slips|cut|cuts|loss|drop|drops|plunge|weak)\b", text) else 0.0
        code = re.match(r"\[([A-Z0-9&\-]+)\]", m.group(2))
        rows.append({"i": int(m.group(1)), "sentiment": s, "label": "neutral", "relevance": 0.9,
                     "symbols": [code.group(1)] if code else [], "sectors": [], "horizon": "days",
                     "reason": "test reading"})
    return wrap({"items": rows})


class FakeGemini(object):
    """Stands in for nsetrader.net.fetch for generativelanguage.googleapis.com; anything else goes to `other`."""

    def __init__(self, answer=None, fail=None, other=None):
        self.calls = []                 # (url, headers, body dict)
        self.answer = answer            # bytes, or callable(prompt) -> bytes; default auto_answer
        self.fail = fail                # exception to raise, or callable(url) -> exception / None
        self.other = other

    def __call__(self, url, data=None, headers=None, **kw):
        if gemini.API_HOST not in url:
            if self.other is None:
                raise net.NetError("no fixture for %s" % url, status=404, url=url)
            return self.other(url, **kw)
        body = json.loads(data) if isinstance(data, (str, bytes)) else data
        self.calls.append((url, dict(headers or {}), body))
        exc = self.fail(url) if callable(self.fail) else self.fail
        if exc is not None:
            raise exc
        prompt = body["contents"][0]["parts"][0]["text"]
        if callable(self.answer):
            return self.answer(prompt)
        return self.answer if self.answer is not None else auto_answer(prompt)


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in _ENV}
        self.cache = tempfile.mkdtemp(prefix="gemini-")
        for k in _ENV:
            os.environ.pop(k, None)
        os.environ["NSETRADER_CACHE"] = self.cache
        os.environ["NSETRADER_ENV_FILE"] = os.path.join(self.cache, "no.env")
        env._reset()
        gemini._reset()
        self.real_fetch = net.fetch
        self.real_write = net.write_atomic

    def tearDown(self):
        net.fetch = self.real_fetch
        net.write_atomic = self.real_write
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        env._reset()
        gemini._reset()
        shutil.rmtree(self.cache, ignore_errors=True)

    def keyed(self, **kw):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        fake = FakeGemini(**kw)
        net.fetch = fake
        return fake


HEADS = [{"id": "et:1", "title": "Bajaj Auto domestic sales rise 9% to 2.24 lakh units in November"},
         {"id": "et:2", "title": "Bajaj Auto wage talks hit impasse as Chakan workers threaten further agitation"},
         {"id": "et:3", "title": "Bajaj Auto to showcase Pulsar brand at India Bike Week 2026"}]


class NoKey(Base):
    def test_lexicon_without_a_key(self):
        net.fetch = FakeGemini()
        self.assertFalse(gemini.available())
        self.assertEqual(gemini.status()["reason"], "no GEMINI_API_KEY set")
        r = gemini.score_headlines(HEADS)
        self.assertEqual((r["engine"], r["reason"], r["calls"]), ("lexicon", "no GEMINI_API_KEY set", 0))
        self.assertEqual(len(r["items"]), 3)
        self.assertEqual(r["items"][0]["label"], "bullish")              # "sales rise 9%"
        self.assertTrue(all(-1 <= x["sentiment"] <= 1 for x in r["items"]))
        self.assertTrue(all(x["engine"] == "lexicon" and x["relevance"] is None for x in r["items"]))
        self.assertEqual(net.fetch.calls, [])
        d = gemini.macro_digest(HEADS[:1], HEADS[1:])
        self.assertEqual((d["engine"], d["sector_tilts"]), ("lexicon", {}))
        self.assertIn(d["label"], ("risk-on", "neutral", "risk-off"))
        with self.assertRaises(gemini.GeminiError):
            gemini.generate_json("x", {"type": "OBJECT"})

    def test_turned_off(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        os.environ["NSETRADER_GEMINI"] = "0"
        self.assertFalse(gemini.available())
        self.assertIn("NSETRADER_GEMINI=0", gemini.status()["reason"])

    def test_key_from_the_env_file(self):
        p = os.path.join(self.cache, "x.env")
        with open(p, "w") as fh:
            fh.write("GEMINI_API_KEY=%s\nGEMINI_MODEL=gemini-test-model\n" % FAKE_KEY)
        os.environ["NSETRADER_ENV_FILE"] = p
        env._reset()
        self.assertTrue(gemini.available())
        self.assertEqual(gemini.status()["model"], "gemini-test-model")
        self.assertNotIn(FAKE_KEY, json.dumps(gemini.status()))          # status never shows the key


class Request(Base):
    def test_key_in_header_not_url_and_json_mode(self):
        fake = self.keyed()
        r = gemini.score_headlines(HEADS, context="Company: Bajaj Auto (NSE: BAJAJ-AUTO)")
        self.assertEqual(r["engine"], "gemini")
        self.assertEqual(len(fake.calls), 1)
        url, headers, body = fake.calls[0]
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest"
                              ":generateContent")
        self.assertNotIn(FAKE_KEY, url)
        self.assertNotIn("key=", url)
        self.assertEqual(headers["x-goog-api-key"], FAKE_KEY)
        self.assertEqual(headers["Content-Type"], "application/json")
        gc = body["generationConfig"]
        self.assertEqual(gc["responseMimeType"], "application/json")
        self.assertIn("responseSchema", gc)
        self.assertLessEqual(gc["temperature"], 0.2)
        self.assertIn("do not invent facts", body["systemInstruction"]["parts"][0]["text"])
        prompt = body["contents"][0]["parts"][0]["text"]
        self.assertIn("1. Bajaj Auto domestic sales rise 9%", prompt)
        self.assertNotIn(ROOT, prompt)                                    # no local paths are sent
        self.assertNotIn(os.path.expanduser("~"), json.dumps(body))

    def test_answer_mapping_from_the_fixture(self):
        self.keyed(answer=json.dumps(fixture("score_response.json")).encode())
        r = gemini.score_headlines(HEADS)
        a, b, c = r["items"]
        self.assertEqual((a["sentiment"], a["label"], a["relevance"], a["sectors"]), (0.55, "bullish", 0.95, ["NIFTY AUTO"]))
        self.assertEqual(a["symbols"], ["BAJAJ-AUTO"])
        self.assertEqual(b["symbols"], ["BAJAJ-AUTO"])                   # an unknown code is dropped
        self.assertEqual(b["sectors"], ["NIFTY AUTO"])                   # not an NSE sectoral index: dropped
        self.assertEqual((b["label"], b["horizon"]), ("bearish", "weeks"))
        self.assertEqual(c["label"], "neutral")                          # 0.1 < 0.25: the label follows the number
        self.assertEqual([x["id"] for x in r["items"]], ["et:1", "et:2", "et:3"])
        json.dumps(r)

    def test_fenced_answer_is_parsed(self):
        self.keyed(answer=json.dumps(fixture("fenced_response.json")).encode())
        self.assertEqual(gemini.score_headlines(HEADS)["engine"], "gemini")

    def test_bad_answers_fall_back_to_the_lexicon(self):
        for name, why in (("not_json_response.json", "not valid JSON"), ("blocked_response.json", "blocked"),
                          ("empty_response.json", "empty answer")):
            gemini._reset()
            shutil.rmtree(os.path.join(self.cache, "gemini"), ignore_errors=True)
            self.keyed(answer=json.dumps(fixture(name)).encode())
            r = gemini.score_headlines(HEADS)
            self.assertEqual(r["engine"], "lexicon", name)
            self.assertIn(why, r["reason"], name)

    def test_batches_of_forty(self):
        fake = self.keyed()
        items = [{"title": "Company %d shares rise on order win" % k} for k in range(95)]
        r = gemini.score_headlines(items)
        self.assertEqual(len(fake.calls), 3)                             # 40 + 40 + 15
        self.assertEqual(len(r["items"]), 95)
        self.assertEqual([x["i"] for x in r["items"]], list(range(1, 96)))

    def test_macro_digest(self):
        self.keyed()
        d = gemini.macro_digest(HEADS[:2], HEADS[2:])
        self.assertEqual((d["engine"], d["risk_score"], d["label"]), ("gemini", 0.3, "risk-on"))
        self.assertEqual(set(d["sector_tilts"]), {"NIFTY AUTO", "NIFTY IT"})   # NIFTY SPACE dropped
        self.assertEqual(d["sector_tilts"]["NIFTY AUTO"]["tilt"], 0.45)
        self.assertEqual(d["themes"][0]["direction"], "positive")


class CacheCapBreaker(Base):
    def test_answers_are_cached_per_headline(self):
        fake = self.keyed()
        r1 = gemini.score_headlines(HEADS)
        r2 = gemini.score_headlines(HEADS)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual((r2["engine"], r2["calls"], r2["cached"]), ("gemini", 0, True))
        self.assertEqual([x["sentiment"] for x in r1["items"]], [x["sentiment"] for x in r2["items"]])
        more = HEADS + [{"title": "Bajaj Auto shares jump 4% on export growth"}]
        gemini.score_headlines(more)
        self.assertEqual(len(fake.calls), 2)
        prompt = fake.calls[1][2]["contents"][0]["parts"][0]["text"]
        self.assertIn("1. Bajaj Auto shares jump 4%", prompt)            # only the new headline is sent
        self.assertNotIn("wage talks", prompt)
        self.assertTrue(os.listdir(os.path.join(self.cache, "gemini")))

    def test_cache_write_failure_never_fails(self):
        self.keyed()

        def boom(path, data):
            raise OSError("read-only file system")
        net.write_atomic = boom
        r = gemini.score_headlines(HEADS)
        self.assertEqual(r["engine"], "gemini")

    def test_hourly_cap(self):
        os.environ["GEMINI_MAX_CALLS_PER_HOUR"] = "1"
        fake = self.keyed()
        self.assertEqual(gemini.score_headlines(HEADS[:1])["engine"], "gemini")
        r = gemini.score_headlines(HEADS[1:])
        self.assertEqual(r["engine"], "lexicon")
        self.assertIn("Gemini hourly cap reached", r["reason"])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(gemini.score_headlines(HEADS[:1])["engine"], "gemini")   # cached: still served
        self.assertEqual(gemini.status()["calls_last_hour"], 1)

    def test_429_opens_the_breaker(self):
        fake = self.keyed(fail=net.RateLimited("HTTP 429", url="u", host=gemini.API_HOST, retry_after=5))
        r = gemini.score_headlines(HEADS)
        self.assertEqual(r["engine"], "lexicon")
        self.assertIn("429", r["reason"])
        r = gemini.score_headlines([{"title": "Another headline rises"}])
        self.assertIn("paused", r["reason"])
        self.assertEqual(len(fake.calls), 1)                             # no second request while paused
        self.assertGreaterEqual(gemini.status()["paused_s"], 59)

    def test_404_falls_back_to_the_stable_model(self):
        fake = self.keyed(fail=lambda url: net.NetError("HTTP 404", status=404, url=url)
                          if "flash-lite" in url else None)
        r = gemini.score_headlines(HEADS)
        self.assertEqual((r["engine"], r["model"]), ("gemini", "gemini-flash-latest"))
        self.assertEqual([c[0].rsplit("/", 1)[-1] for c in fake.calls],
                         ["gemini-flash-lite-latest:generateContent", "gemini-flash-latest:generateContent"])

    def test_rejected_key_is_never_echoed(self):
        self.keyed(fail=net.NetError("HTTP 403 for https://x/?key=%s x-goog-api-key: %s" % (FAKE_KEY, FAKE_KEY),
                                     status=403, url="u"))
        r = gemini.score_headlines(HEADS)
        self.assertEqual(r["engine"], "lexicon")
        self.assertIn("rejected the API key", r["reason"])
        self.assertNotIn(FAKE_KEY, json.dumps(r))
        self.assertNotIn(FAKE_KEY, json.dumps(gemini.status()))

    def test_400_says_what_gemini_said(self):
        body = (b'{"error": {"code": 400, "message": "* GenerateContentRequest.generation_config.response_schema.'
                b'properties[stance].enum[3]: cannot be empty\\n", "status": "INVALID_ARGUMENT"}}')
        self.keyed(fail=net.NetError("HTTP 400 from host", status=400, url="u", body=body))
        r = gemini.score_headlines(HEADS)
        self.assertEqual(r["engine"], "lexicon")
        self.assertIn("refused the request (HTTP 400: * GenerateContentRequest", r["reason"])
        self.assertIn("cannot be empty", r["reason"])

    def test_400_bad_key_is_a_rejected_key(self):
        body = ('{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key. %s", '
                '"status": "INVALID_ARGUMENT"}}' % FAKE_KEY).encode()
        self.keyed(fail=net.NetError("HTTP 400 from host", status=400, url="u", body=body))
        r = gemini.score_headlines(HEADS)
        self.assertIn("rejected the API key (HTTP 400", r["reason"])
        self.assertNotIn(FAKE_KEY, json.dumps(r))
        self.assertGreater(gemini.status()["paused_s"], 0)

    def test_scrub(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        t = gemini.scrub("url ?key=%s&alt=json header x-goog-api-key: %s raw %s other AIzaSyDdIfferentKey1234567890abcd"
                         % (FAKE_KEY, FAKE_KEY, FAKE_KEY))
        self.assertNotIn(FAKE_KEY, t)
        self.assertNotIn("AIzaSyD", t)
        self.assertIn("[key]", t)


class Schemas(unittest.TestCase):
    """Every responseSchema sent to Gemini: one empty enum value makes Gemini refuse the whole request with HTTP 400
    (the analysts' stance enum carried "" until 2026-12-03)."""

    def walk(self, node, path):
        if isinstance(node, dict):
            if "enum" in node:
                for i, v in enumerate(node["enum"]):
                    self.assertIsInstance(v, str, "%s.enum[%d]" % (path, i))
                    self.assertTrue(v.strip(), "%s.enum[%d] is empty" % (path, i))
                self.assertEqual(len(set(node["enum"])), len(node["enum"]), path + ".enum has duplicates")
            if "type" in node:
                self.assertIn(node["type"], ("OBJECT", "ARRAY", "STRING", "NUMBER", "INTEGER", "BOOLEAN"), path)
            for k, v in node.items():
                self.walk(v, path + "." + k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                self.walk(v, "%s[%d]" % (path, i))

    def test_no_empty_enum_values(self):
        from nsetrader import analystcore, stocksummary
        for name, schema in (("gemini._SCORE_SCHEMA", gemini._SCORE_SCHEMA), ("gemini._MACRO_SCHEMA", gemini._MACRO_SCHEMA),
                             ("analystcore.SCHEMA", analystcore.SCHEMA), ("stocksummary.SCHEMA", stocksummary.SCHEMA)):
            self.walk(schema, name)


@unittest.skipUnless(os.environ.get("NSETRADER_LIVE") == "1" and env.get("GEMINI_API_KEY"),
                     "set NSETRADER_LIVE=1 and GEMINI_API_KEY for the live Gemini check")
class Live(unittest.TestCase):
    def test_live_score(self):
        r = gemini.score_headlines(HEADS, context="Company: Bajaj Auto (NSE: BAJAJ-AUTO)")
        self.assertEqual(r["engine"], "gemini", r["reason"])
        self.assertGreater(r["items"][0]["sentiment"], 0)


if __name__ == "__main__":
    unittest.main()
