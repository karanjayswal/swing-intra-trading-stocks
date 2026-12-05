"""Order flow (nsetrader/orderflow.py, docs/design/orderflow.md): the classification, the snapshot on synthetic NSE
files, the session's 1-minute delta, the readings (Gemini parsed and capped, the rules fallback) and the wiring.
Offline: no network (NSE files and Gemini are replaced)."""

import datetime
import json
import os
import random
import unittest
from unittest import mock

from nsetrader import data, market
from nsetrader import orderflow as O

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAST = datetime.date(2026, 12, 4)


def _universe():
    rows = []
    for k in range(4):
        rows.append({"symbol": "BUYER%d.NS" % k, "name": "Buyer %d" % k, "industry": "Alpha"})
        rows.append({"symbol": "SELLER%d.NS" % k, "name": "Seller %d" % k, "industry": "Beta"})
    return rows


def _bhav(days):
    """Alpha stocks rise on heavy delivery, fall on light; Beta the other way round."""
    rng = random.Random(5)
    out = {}
    price = {r["symbol"][:-3]: 100.0 for r in _universe()}
    for d in days:
        day = {}
        for r in _universe():
            code = r["symbol"][:-3]
            up = rng.random() < 0.5
            ret = (0.012 if up else -0.012) * (1 + rng.random())
            pc = price[code]
            c = pc * (1 + ret)
            price[code] = c
            heavy = up if r["industry"] == "Alpha" else not up
            vol = 1_000_000
            deliv = int(vol * (0.7 if heavy else 0.2))
            day[code] = {"open": pc, "high": max(pc, c) * 1.002, "low": min(pc, c) * 0.998, "close": c, "prev_close": pc,
                         "avg_price": (pc + c) / 2, "volume": vol, "turnover_lakhs": vol * c / 1e5, "deliv_qty": deliv,
                         "deliv_pct": deliv / vol * 100, "date": d.isoformat(), "series": "EQ"}
        out[d] = day
    return out


class MathTest(unittest.TestCase):
    def test_bvc_sign(self):
        self.assertAlmostEqual(O.bvc_sign(0.0, 0.01), 0.0)
        self.assertGreater(O.bvc_sign(0.01, 0.01), 0.6)
        self.assertLess(O.bvc_sign(-0.01, 0.01), -0.6)
        self.assertAlmostEqual(O.bvc_sign(0.02, 0.01), -O.bvc_sign(-0.02, 0.01))
        self.assertEqual(O.bvc_sign(0.01, 0), 0.0)

    def test_oi_states(self):
        self.assertEqual(O.oi_state(0.01, 5), "long_buildup")
        self.assertEqual(O.oi_state(0.01, -5), "short_covering")
        self.assertEqual(O.oi_state(-0.01, 5), "short_buildup")
        self.assertEqual(O.oi_state(-0.01, -5), "long_unwinding")


class SnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        days = O._sessions_back(LAST, O.SESSIONS + 1)
        bh = _bhav(days)
        oi = {d: {"BUYER0": 1000.0 + k * (10 if k % 2 else -5)} for k, d in enumerate(days)}
        with mock.patch.object(data, "_bhav_days", lambda ds, workers=4: {d: bh.get(d) for d in ds}), \
                mock.patch.object(O, "_combineoi", lambda d: oi.get(d)), \
                mock.patch.object(O.symbols, "universe", lambda name: _universe()):
            cls.snap = O._build_snapshot(LAST)

    def test_windows_and_ranking(self):
        s = self.snap
        self.assertEqual(s["session"], LAST.isoformat())
        self.assertEqual(len(s["stocks"]), 8)
        for h, _l, _n in O.HORIZONS:
            secs = s["sectors"][h]
            self.assertEqual([x["rank"] for x in secs], list(range(1, len(secs) + 1)))
        three = s["sectors"]["3m"]
        self.assertEqual(three[0]["sector"], "Alpha")          # heavy delivery on up days = buying
        self.assertGreater(three[0]["rel_dnet"], 0)
        self.assertLess(three[-1]["rel_dnet"], 0)
        b = s["stocks"]["BUYER1.NS"]["windows"]["3m"]
        self.assertGreater(b["dnet_pct"], s["stocks"]["SELLER1.NS"]["windows"]["3m"]["dnet_pct"])
        self.assertTrue(0 <= b["rank_pct"] <= 100)

    def test_oi_counts(self):
        st = self.snap["stocks"]["BUYER0.NS"]
        self.assertTrue(st["fo"])
        self.assertEqual(sum(st["oi_counts"].values()), O.SESSIONS - 1)
        self.assertIn(st["oi_last"], O.OI_WORDS)
        self.assertFalse(self.snap["stocks"]["BUYER1.NS"]["fo"])

    def test_rules_lean(self):
        top = max(self.snap["stocks"].values(), key=lambda s: s["windows"]["3m"]["rank_pct"])
        for h, _l, _n in O.HORIZONS:
            r = O.rules_lean(top, h)
            self.assertIn(r["direction"], ("positive", "negative", "unclear"))
            self.assertNotIn(" will ", " %s " % r["reason"])
        self.assertEqual(O.rules_lean(top, "today")["direction"], "unclear")


class IntradayTest(unittest.TestCase):
    def test_minute_delta(self):
        s = data.Series("X.NS", "1m", "fixture", adjusted=True)
        t0 = int(datetime.datetime.combine(LAST, datetime.time(9, 15), market.IST).timestamp())
        p = 100.0
        for k in range(120):
            p += 0.05 if k % 3 else -0.02            # mostly up
            s.t.append(t0 + 60 * k)
            s.o.append(p)
            s.h.append(p + 0.03)
            s.l.append(p - 0.03)
            s.c.append(p)
            s.v.append(1000)
        x = O._intraday_from(s, LAST)
        self.assertGreater(x["net_pct"], 0.2)
        self.assertEqual(x["bars"], 120)
        self.assertTrue(x["above_vwap"])
        self.assertLessEqual(len(x["cvd"]["values_cr"]), 80)
        self.assertEqual(len(x["cvd"]["times"]), len(x["cvd"]["values_cr"]))


class ReadingTest(unittest.TestCase):
    def row(self):
        w = {"dnet_pct": 0.3, "rel_dnet": 0.2, "net_pct": 0.3, "ret": 0.05, "rank_pct": 95.0}
        return {"symbol": "TEST.NS", "sector": "Alpha", "windows": {"today": dict(w), "3d": dict(w), "3m": dict(w)},
                "fo": False, "oi_counts": {}, "oi_last": None, "deliv_pct_3m": 50, "deliv_pct_10d": 52}

    def test_gemini_parsed_and_capped(self):
        from nsetrader import gemini
        ans = {"stocks": [{"symbol": "TEST", "today": {"direction": "positive", "strength": "moderate", "reason": "It will rise"},
                           "3d": {"direction": "sideways", "strength": "strong", "reason": "x"},
                           "3m": {"direction": "positive", "strength": "moderate", "reason": "steady buying"}}]}
        ev = {"horizons": {"today": {"verdict": {"key": "reversal", "text": "small reversal"}, "top_fifth_excess": {"mean_pct": 0.02}},
                           "3d": {"verdict": {"key": "reversal", "text": "small reversal"}, "top_fifth_excess": {"mean_pct": -0.07}},
                           "3m": {"verdict": {"key": "continuation", "text": "slightly better"}, "top_fifth_excess": {"mean_pct": 2.1}}},
              "span": ["2015-07-23", "2026-12-04"]}
        with mock.patch.object(gemini, "available", lambda: True), \
                mock.patch.object(gemini, "generate_json", lambda *a, **k: ans), \
                mock.patch.object(O, "evidence", lambda: ev):
            out, why = O.gemini_lean([self.row()])
        self.assertIsNone(why)
        r = out["TEST.NS"]
        self.assertEqual(r["today"]["strength"], "weak")            # capped: the measured effect is tiny
        self.assertNotIn("will", r["today"]["reason"].lower().split())
        self.assertEqual(r["3d"]["direction"], "unclear")            # an unknown direction becomes unclear
        self.assertEqual(r["3m"]["strength"], "moderate")            # a measurable effect keeps it
        self.assertEqual(r["3m"]["engine"], "gemini")

    def test_without_gemini_the_rules_answer(self):
        from nsetrader import gemini
        with mock.patch.object(gemini, "available", lambda: False):
            rd, engine, why = O._readings([self.row()])
        self.assertEqual(engine, "rules")
        self.assertIn("GEMINI_API_KEY", why)
        self.assertEqual(set(rd["TEST.NS"]), {"today", "3d", "3m"})
        for x in rd["TEST.NS"].values():
            self.assertEqual(x["engine"], "rules")
            self.assertIn(x["text"].split(" ")[0], ("Leans", "Unclear"))


class WiringTest(unittest.TestCase):
    def test_offline_fixtures_never_read_the_network(self):
        with mock.patch.dict(os.environ, {"NSETRADER_FIXTURES": "x"}):
            os.environ.pop("NSETRADER_PROVIDERS", None)
            b = O.stock_block("RELIANCE.NS")
        self.assertFalse(b["available"])
        self.assertIn("offline", b["reason"])

    def test_evidence_file_ships(self):
        ev = O.evidence()
        self.assertEqual(set(ev.get("horizons", {})), {"today", "3d", "3m"})
        for v in ev["horizons"].values():
            self.assertIn(v["verdict"]["key"], ("none", "reversal", "continuation"))

    def test_analyze_has_the_block(self):
        from nsetrader import analyze
        self.assertIn("order_flow", analyze.KEYS)
        for order in analyze.CARD_ORDER.values():
            self.assertIn("order_flow", order)

    def test_server_mock_route(self):
        from app import server
        import threading
        import urllib.request
        srv = server.make_server(port=0, mock=True, mock_delay=0)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            with urllib.request.urlopen("http://127.0.0.1:%d/api/orderflow" % port, timeout=10) as r:
                doc = json.loads(r.read())
            self.assertEqual(doc["kind"], "orderflow")
            self.assertTrue(doc["mock"])
            self.assertEqual([f["key"] for f in doc["frames"]], ["today", "3d", "3m"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ui_has_the_tab_and_the_card(self):
        def read(*p):
            with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
                return f.read()
        html, app, of, az, hm = (read("app", "static", "index.html"), read("app", "static", "app.js"),
                                 read("app", "static", "orderflow.js"), read("app", "static", "analyze.js"),
                                 read("app", "static", "heatmap.js"))
        self.assertIn('href="#orderflow" data-tab="orderflow"', html)
        self.assertIn('id="orderflow-tab"', html)
        self.assertIn('<script src="/static/orderflow.js"></script>', html)
        self.assertIn('orderflow: { el: "#orderflow-tab"', app)
        for part in ("function depthCard(b)", "function sectorLinesCard(b)", "function boardCard(b)", "function whereCard(f)",
                     "/api/orderflow/board"):
            self.assertIn(part, of)
        self.assertNotIn("/api/orderflow", hm)          # moved out of the heat map
        self.assertIn("order_flow: () => flowCard(r)", az)

    def test_server_mock_board(self):
        from app import server
        import threading
        import urllib.request
        srv = server.make_server(port=0, mock=True, mock_delay=0)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            with urllib.request.urlopen("http://127.0.0.1:%d/api/orderflow/board" % port, timeout=10) as r:
                doc = json.loads(r.read())
            self.assertEqual(doc["kind"], "orderflow_board")
            self.assertEqual(sum(b["up"] for b in doc["depth"]["buckets"]), doc["depth"]["up"])
            self.assertEqual(len(doc["sector_lines"]["times"]), 75)
            for c in doc["board"]["bull"]:
                self.assertGreaterEqual(c["agree"], 3)
            for c in doc["board"]["bear"]:
                self.assertGreaterEqual(c["agree"], 3)
        finally:
            srv.shutdown()
            srv.server_close()


class BoardScoreTest(unittest.TestCase):
    def row(self, oi="long_buildup", d3=0.2):
        return {"sd": 0.015, "fo": True, "oi_last": oi, "windows": {"3d": {"rel_dnet": d3}}}

    def test_agreeing_readings(self):
        sc, agree, parts = O.board_score(self.row(), {"last": 103.0, "net_pct": 0.2}, 100.0)
        self.assertGreater(sc, 0.25)
        self.assertEqual(agree, 4)
        self.assertEqual(set(parts), {"move", "delta", "oi", "delivery_3d"})

    def test_mixed_readings_do_not_agree(self):
        sc, agree, _parts = O.board_score(self.row(oi="short_buildup", d3=-0.2), {"last": 103.0, "net_pct": 0.2}, 100.0)
        self.assertLessEqual(agree, 2)

    def test_too_few_readings(self):
        sc, agree, _parts = O.board_score({"sd": 0.015, "fo": False, "windows": {}}, {"last": 101.0}, 100.0)
        self.assertEqual((sc, agree), (0.0, 0))


if __name__ == "__main__":
    unittest.main()
