"""Market heat map (docs/design/heatmap.md): nsetrader.mapcore, nsetrader.heatmap (NSE), nsetrader.us.heatmap (US),
the server's GET /api/heatmap and /api/us-heatmap (--mock and validation) and the page (static/heatmap.js, CSS).

Offline: the NSE files and the US screener / bars are written into a temporary folder by the tests themselves
(small synthetic lists patched in for symbols.universe / load_universe), so every number has a known answer.
Live check: NSETRADER_LIVE=1 python3 -m unittest tests.test_heatmap
"""

import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from nsetrader import heatmap as HM
from nsetrader import mapcore as MC
from nsetrader import market
from nsetrader.us import heatmap as UHM
from nsetrader.us.sources import Source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "app", "static")
MOCK = os.path.join(ROOT, "app", "mock")
LIVE = os.environ.get("NSETRADER_LIVE") == "1"
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"


# ----------------------------------------------------------------------------- mapcore

class TestMapcore(unittest.TestCase):
    def rows(self):
        return [
            {"symbol": "BIG.NS", "name": "Big", "sector": "A", "change_pct": 4.0, "mcap": 800.0, "from_high_pct": -1.0, "rvol": 2.5},
            {"symbol": "B2.NS", "name": "B2", "sector": "A", "change_pct": -1.0, "mcap": 50.0},
            {"symbol": "C1.NS", "name": "C1", "sector": "B", "change_pct": -1.0, "mcap": 50.0, "move_sigmas": -2.4},
            {"symbol": "C2.NS", "name": "C2", "sector": "B", "change_pct": -2.0, "mcap": 50.0},
            {"symbol": "C3.NS", "name": "C3", "sector": "B", "change_pct": -0.5, "mcap": 50.0},
            {"symbol": "NA.NS", "name": "No data", "sector": "B", "change_pct": None, "mcap": 10.0},
        ]

    def test_weights_contributions_and_groups(self):
        rows = self.rows()
        out = MC.summarize(rows, bench_pct=1.0, bench_name="IDX")
        live = [r for r in rows if r["change_pct"] is not None]
        self.assertAlmostEqual(sum(r["weight_pct"] for r in live), 100.0, places=2)
        self.assertAlmostEqual(rows[0]["weight_pct"], 80.0, places=2)
        self.assertAlmostEqual(rows[0]["contribution_pp"], 3.2, places=3)       # 0.8 x 4
        self.assertEqual(rows[0]["vs_bench_pp"], 3.0)
        b = out["breadth"]
        self.assertEqual((b["advances"], b["declines"], b["of"]), (1, 4, 5))
        self.assertAlmostEqual(b["cap_weighted_pct"], 3.2 - 0.05 - 0.05 - 0.1 - 0.025, places=2)
        self.assertEqual(b["median_pct"], -1.0)
        ga = next(g for g in out["groups"] if g["name"] == "A")
        self.assertEqual(ga["count"], 2)
        self.assertAlmostEqual(ga["change_pct"], (4 * 800 - 50) / 850, places=2)
        self.assertAlmostEqual(rows[1]["vs_group_pp"], -1.0 - ga["change_pct"], places=2)
        self.assertEqual(out["contributors"]["up"][0]["symbol"], "BIG.NS")
        self.assertEqual(out["lists"]["leaders"][0]["symbol"], "BIG.NS")
        self.assertEqual(out["lists"]["near_high"][0]["symbol"], "BIG.NS")
        self.assertEqual(out["lists"]["unusual_volume"][0]["symbol"], "BIG.NS")
        self.assertEqual(out["lists"]["unusual_moves"][0]["symbol"], "C1.NS")

    def test_narrow_move_is_flagged_without_predicting(self):
        out = MC.summarize(self.rows())
        kinds = {i["kind"]: i for i in out["insights"]}
        self.assertIn("narrow", kinds)                       # map +2.97% while the typical stock fell
        self.assertIn("BIG", kinds["narrow"]["text"])
        self.assertEqual(kinds["narrow"]["tone"], "warn")
        for i in out["insights"]:
            self.assertNotRegex(i["text"].lower(), r"\bwill\b|\bbuy\b|\bsell\b")
        # no index number: the map's own size-weighted move stands in, and says so
        self.assertEqual(out["breadth"]["bench_name"], "this map, size-weighted")

    def test_broad_and_large_cases(self):
        same = [{"symbol": "S%d" % i, "sector": "A", "change_pct": 1.0, "mcap": 10.0} for i in range(5)]
        self.assertIn("broad", [i["kind"] for i in MC.summarize(same)["insights"]])
        led = [{"symbol": "G", "sector": "A", "change_pct": 1.5, "mcap": 100.0}] + \
              [{"symbol": "S%d" % i, "sector": "A", "change_pct": 0.6, "mcap": 5.0} for i in range(5)]
        self.assertIn("large", [i["kind"] for i in MC.summarize(led)["insights"]])

    def test_rotation_quadrants(self):
        bench = {"returns": {"1m": 2.0, "1w": 0.5}}
        secs = [{"name": "L", "returns": {"1m": 5.0, "1w": 1.0}}, {"name": "W", "returns": {"1m": 5.0, "1w": -1.0}},
                {"name": "G", "returns": {"1m": -1.0, "1w": 0.0}}, {"name": "I", "returns": {"1m": -1.0, "1w": 2.0}},
                {"name": "N", "returns": {"1m": None, "1w": 2.0}}]
        MC.rotation(secs, bench)
        self.assertEqual([s["quadrant"] for s in secs], ["leading", "weakening", "lagging", "improving", None])
        self.assertEqual(secs[0]["rs_long_pp"], 3.0)
        self.assertEqual(secs[3]["rs_short_pp"], 1.5)

    def test_history_stats_and_sigmas(self):
        closes = [100 + i for i in range(21)]                 # 100 .. 120
        vols = [1000] * 20 + [3000]
        st = MC.history_stats(closes, vols)
        self.assertAlmostEqual(st["sma20"], sum(closes[-20:]) / 20, places=2)
        self.assertTrue(st["above_sma20"])
        self.assertEqual(st["rvol"], 3.0)
        self.assertGreater(st["sigma_pct"], 0)
        self.assertFalse(MC.history_stats(closes, vols, last=50)["above_sma20"])
        self.assertEqual(MC.history_stats([1, 2], [1, 2]), {"sma20": None, "above_sma20": None, "sigma_pct": None, "rvol": None})
        self.assertEqual(MC.move_in_sigmas(4.0, 1.0, 4), 2.0)      # 4% over 4 sessions of a 1% stock = 2 sigma
        self.assertIsNone(MC.move_in_sigmas(4.0, None, 4))

    def test_mapcore_is_market_neutral(self):
        with open(os.path.join(ROOT, "nsetrader", "mapcore.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotRegex(src, r"^\s*(from|import)\s+nsetrader", "mapcore imports nothing from nsetrader")


# ----------------------------------------------------------------------------- NSE (offline files)

STOCKS = [  # code, industry, shares (latest), close path (21 sessions, oldest first)
    ("AAA", "Financial Services"), ("BBB", "Information Technology"), ("CCC", "Information Technology"),
    ("DDD", "Automobile and Auto Components"),
]


def _universe(_name="nifty50", refresh=False):
    return [{"symbol": c + ".NS", "name": c + " Ltd.", "industry": ind, "isin": ""} for c, ind in STOCKS]


class NseFiles:
    """Writes the NSE daily files build() reads, for the 21 sessions up to `last` plus the anchors."""

    def __init__(self, folder, last):
        self.dir = folder
        self.last = last
        self.days = [last]
        for _ in range(HM.RVOL_SESSIONS):
            self.days.append(market.prev_trading_day(self.days[-1]))
        self.days.reverse()

    def prices(self, code, d):
        i = self.days.index(d) if d in self.days else -1
        if code == "AAA":            # 90 .. 110, volume doubling on the last day
            return (90.0 + i if i >= 0 else 80.0), (2000 if d == self.last else 1000), 1e9
        if code == "BBB":            # 2:1 split on the last day: 200 -> 104 (+4% adjusted)
            return (104.0, 5000, 1e9) if d == self.last else (200.0, 2500, 5e8)
        if code == "CCC":            # preferential issue x2.53 on the last day, price unchanged
            return (50.0, 100, 2.53e8) if d == self.last else (50.0, 100, 1e8)
        if code == "DDD":            # listed on the last session (issue price 290)
            return (300.0, 10, 1e7) if d == self.last else None
        raise KeyError(code)

    def write(self, extra_days=()):
        for d in sorted(set(self.days) | set(extra_days)):
            self._mcap(d)
            self._bhav(d)
        self._hi52(self.last)
        self._index(self.last, 25000.0)
        self._index(self.days[-2], 24500.0)

    def _mcap(self, d):
        lines = ["Trade Date,Symbol,Series,Security Name,Category,Last Trade Date,Face Value(Rs.),Issue Size,"
                 "Close Price/Paid up value(Rs.),Market Cap(Rs.)"]
        for code, _ in STOCKS:
            p = self.prices(code, d)
            if p:
                lines.append("%s,%s,EQ,%s LTD,Listed,%s,10.00,%d,%.2f,%.2f" % (
                    d.strftime("%d %b %Y").upper(), code, code, d.strftime("%d %b %Y").upper(), p[2], p[0], p[0] * p[2]))
        self._put("mcap%s.csv" % d.strftime("%d%m%Y"), lines)

    def _bhav(self, d):
        lines = ["SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
                 "AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER"]
        prev = market.prev_trading_day(d)
        for code, _ in STOCKS:
            p = self.prices(code, d)
            if not p:
                continue
            pp = self.prices(code, prev) or (p[0], 0, 0)
            prev_close = 290.0 if code == "DDD" and not self.prices(code, prev) else pp[0]
            lines.append("%s, EQ, %s, %.2f, %.2f, %.2f, %.2f, %.2f, %.2f, %.2f, %d, %.2f, 10, %d, 40.00" % (
                code, d.strftime("%d-%b-%Y"), prev_close, prev_close * 1.01, p[0] * 1.02, p[0] * 0.98, p[0], p[0],
                p[0], p[1], p[0] * p[1] / 1e5, p[1] // 2))
        self._put("sec_bhavdata_full_%s.csv" % d.strftime("%d%m%Y"), lines)

    def _hi52(self, d):
        lines = ['"Disclaimer - adjusted"', '"Effective for %s"' % d.isoformat(),
                 '"SYMBOL","SERIES","Adjusted_52_Week_High","52_Week_High_Date","Adjusted_52_Week_Low","52_Week_Low_DT"',
                 '"AAA","EQ","   120.00","01-JAN-2026","    70.00","01-MAR-2026"',
                 '"BBB","EQ","   110.00","01-JAN-2026","    80.00","01-MAR-2026"']
        self._put("CM_52_wk_High_low_%s.csv" % d.strftime("%d%m%Y"), lines)

    def _index(self, d, nifty):
        lines = ["Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change",
                 "Nifty 50,%s,1,1,1,%.2f,0" % (d.strftime("%d-%m-%Y"), nifty),
                 "Nifty IT,%s,1,1,1,%.2f,0" % (d.strftime("%d-%m-%Y"), nifty / 700)]
        self._put("ind_close_all_%s.csv" % d.strftime("%d%m%Y"), lines)

    def _put(self, name, lines):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


class TestNseHeatmap(unittest.TestCase):
    LAST = dt.date(2026, 12, 2)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hm-nse-")
        self.files = NseFiles(self.tmp, self.LAST)
        self.files.write()
        HM._MEM.clear(); HM._MEM_ORDER.clear()
        self.patch = mock.patch.object(HM.symbols, "universe", _universe)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, period="1d", now="2026-12-02 19:00", **kw):
        return HM.build("nifty50", period, now=now, offline=self.tmp, **kw)

    def row(self, doc, code):
        return next(r for r in doc["rows"] if r["symbol"] == code + ".NS")

    def test_one_day_map(self):
        d = self.build()
        self.assertEqual((d["kind"], d["market"], d["as_of"], d["from"], d["live"]), ("heatmap", "in", "2026-12-02", "2026-12-01", False))
        a = self.row(d, "AAA")
        self.assertEqual((a["last"], a["ref"], a["change_pct"]), (110.0, 109.0, 0.92))
        self.assertEqual(a["mcap"], 11000.0)                          # 1e9 shares x 110 / 1e7 = rupees crore
        self.assertEqual(a["from_high_pct"], round((110 / 120 - 1) * 100, 2))
        self.assertTrue(a["above_sma20"])
        self.assertEqual(a["rvol"], 2.0)
        self.assertEqual(a["gap_pct"], 1.0)                           # open = prev close x 1.01
        self.assertEqual(a["deliv_pct"], 40.0)
        self.assertEqual(d["scale_pct"], 3)
        self.assertEqual(d["bench"]["name"], "NIFTY 50")
        self.assertEqual(d["bench"]["change_pct"], round((25000 / 24500 - 1) * 100, 2))
        self.assertIn(d["note"], [HM.NOTE])
        self.assertIn("not investment advice", d["disclaimer"].lower())

    def test_split_on_the_ex_date_is_adjusted_and_an_issue_is_not(self):
        d = self.build()
        b = self.row(d, "BBB")       # bhavcopy PREV_CLOSE 200 is the raw close: never a -48% day
        self.assertEqual(b["change_pct"], 4.0)
        self.assertIn("split or bonus (shares x2)", b["note"])
        self.assertIsNone(b["gap_pct"])
        c = self.row(d, "CCC")       # x2.53 is no split ratio and no adjusted bars offline: no move, said why
        self.assertIsNone(c["change_pct"])
        self.assertIn("x2.53", c["note"])
        self.assertTrue(any("No 1 day move for 1 stock" in n for n in d["notes"]))
        self.assertIsNone(b["sma20"])                                 # history spans the split: dropped offline

    def test_new_listing_and_longer_period(self):
        d1 = self.build("1d")
        self.assertEqual(self.row(d1, "DDD")["change_pct"], round((300 / 290 - 1) * 100, 2))
        d = self.build("1w")
        self.assertEqual(d["from"], market.prev_trading_day(self.LAST, 5).isoformat())
        self.assertIn("not listed", self.row(d, "DDD")["note"])
        a = self.row(d, "AAA")
        self.assertEqual(a["change_pct"], round((110 / 105 - 1) * 100, 2))
        self.assertEqual(a["move_sigmas"], MC.move_in_sigmas(a["change_pct"], a["sigma_pct"], 5))

    def test_long_periods_carry_the_survivorship_note(self):
        self.files.write(extra_days=[HM.anchor(self.LAST, "3m")])
        d = self.build("3m")
        self.assertEqual(self.row(d, "AAA")["change_pct"], round((110 / 80 - 1) * 100, 2))
        self.assertTrue(any("survivorship" in n for n in d["notes"]))
        self.assertEqual(d["scale_pct"], 15)

    def test_live_session_uses_live_prices_for_small_lists(self):
        with open(os.path.join(self.tmp, "live_AAA.json"), "w") as fh:
            json.dump({"last": 121.0, "date": "2026-12-03"}, fh)
        d = self.build("1d", now="2026-12-03 11:00")
        self.assertTrue(d["live"])
        self.assertEqual(d["as_of"], "2026-12-03")
        self.assertEqual(d["published"], "2026-12-02")
        a = self.row(d, "AAA")
        self.assertEqual(a["change_pct"], 10.0)                       # 121 against Wednesday's 110
        self.assertTrue(any("Live prices for 1 of 4" in n for n in d["notes"]))
        off = self.build("1d", now="2026-12-03 11:00", live=False)
        self.assertFalse(off["live"])
        self.assertEqual(off["as_of"], "2026-12-02")

    def write_list(self, fname, codes):
        lines = ["Company Name,Industry,Symbol,Series,ISIN Code"] + ["%s Ltd.,Information Technology,%s,EQ,X" % (c, c) for c in codes]
        with open(os.path.join(self.tmp, fname), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def test_sector_drill_down(self):
        self.write_list("ind_niftyitlist.csv", ["AAA", "BBB", "DDD"])
        d = HM.build_sector("nifty it", "1d", now="2026-12-02 19:00", offline=self.tmp)
        self.assertEqual((d["universe"], d["universe_label"], d["size_key"]), ("sector", "NIFTY IT", "index_weight_pct"))
        x = d["drill"]
        self.assertEqual((x["index"], x["total"], x["shown"], x["approximate"]), ("NIFTY IT", 3, 3, False))
        self.assertIn("ind_niftyitlist.csv", x["source"])
        w = {r["symbol"]: r["index_weight_pct"] for r in d["rows"]}
        caps = {"AAA.NS": 110 * 1e9, "BBB.NS": 104 * 1e9, "DDD.NS": 300 * 1e7}
        self.assertAlmostEqual(w["AAA.NS"], caps["AAA.NS"] / sum(caps.values()) * 100, places=2)
        self.assertAlmostEqual(sum(w.values()), 100.0, places=1)
        self.assertEqual(d["bench"]["name"], "NIFTY IT")                    # compared with the sector index itself
        self.assertEqual(d["breadth"]["bench_name"], "NIFTY IT")
        self.assertTrue(all(r["vs_bench_pp"] is not None for r in d["rows"] if r["change_pct"] is not None))
        # more members than the cut: the largest by weight, and the page is told how much they cover
        top = HM.build_sector("NIFTY IT", "1d", now="2026-12-02 19:00", offline=self.tmp, top=2)
        self.assertEqual([r["symbol"] for r in top["rows"]], ["AAA.NS", "BBB.NS"])
        self.assertEqual((top["drill"]["shown"], top["drill"]["total"]), (2, 3))
        self.assertTrue(top["notes"][0].startswith("NIFTY IT has 3 members; showing the 2 largest by weight"))
        self.assertTrue(all(sec["drill"] for sec in d["sectors"]))
        with self.assertRaises(ValueError):
            HM.build_sector("NIFTY SOMETHING", "1d", offline=self.tmp)
        with self.assertRaises(HM.HeatmapError):                           # no list file offline
            HM.build_sector("NIFTY BANK", "1d", now="2026-12-02 19:00", offline=self.tmp)

    def test_sector_without_a_list_file_is_marked_approximate(self):
        power = lambda name="nifty50", refresh=False: [{"symbol": "AAA.NS", "name": "AAA Ltd.", "industry": "Power"},
                                                       {"symbol": "BBB.NS", "name": "BBB Ltd.", "industry": "Banks"}]
        with mock.patch.object(HM.symbols, "universe", power):
            d = HM.build_sector("NIFTY POWER", "1d", now="2026-12-02 19:00", offline=self.tmp)
        self.assertTrue(d["drill"]["approximate"])
        self.assertEqual([r["symbol"] for r in d["rows"]], ["AAA.NS"])
        self.assertTrue(d["notes"][0].startswith("Approximation: NSE has no member file"))
        self.assertTrue(next(sec for sec in HM.SECTOR_INDICES if sec[0] == "NIFTY POWER"))

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            HM.build("nifty9", "1d", offline=self.tmp)
        with self.assertRaises(ValueError):
            HM.build("nifty50", "2w", offline=self.tmp)
        empty = tempfile.mkdtemp(prefix="hm-empty-")
        try:
            with self.assertRaises(HM.HeatmapError):
                HM.build("nifty50", "1d", now="2026-12-02 19:00", offline=empty)
        finally:
            shutil.rmtree(empty, ignore_errors=True)

    def test_parsers(self):
        self.assertEqual(HM._nice_ratio(2.0), 2.0)
        self.assertEqual(HM._nice_ratio(1.25), 1.25)
        self.assertEqual(HM._nice_ratio(0.1), 0.1)
        self.assertIsNone(HM._nice_ratio(2.53))
        self.assertIsNone(HM._nice_ratio(1.68))
        self.assertIsNone(HM._nice_ratio(1.1))
        with open(os.path.join(self.tmp, "CM_52_wk_High_low_02122026.csv"), encoding="utf-8") as fh:
            hi = HM.parse_52w(fh.read())
        self.assertEqual(hi["AAA"]["high52"], 120.0)
        with open(os.path.join(self.tmp, "ind_close_all_02122026.csv"), encoding="utf-8") as fh:
            idx = HM.parse_index_close(fh.read())
        self.assertEqual(idx["NIFTY 50"], 25000.0)

    def test_anchors(self):
        s = dt.date(2026, 12, 2)
        self.assertEqual(HM.anchor(s, "1d"), market.prev_trading_day(s))
        self.assertEqual(HM.anchor(s, "ytd"), market.prev_trading_day(dt.date(2026, 1, 1)))
        self.assertTrue(market.is_trading_day(HM.anchor(s, "1y")))
        self.assertLessEqual(HM.anchor(s, "1y"), s - dt.timedelta(days=365))

    @unittest.skipUnless(LIVE, "set NSETRADER_LIVE=1 for the live NSE check")
    def test_live_nifty50(self):
        self.patch.stop()
        try:
            d = HM.build("nifty50", "1d")
        finally:
            self.patch.start()
        self.assertGreaterEqual(len([r for r in d["rows"] if r["change_pct"] is not None]), 45)
        self.assertTrue(d["sectors"])


# ----------------------------------------------------------------------------- US (offline screener and bars)

US_MEMBERS = [{"ticker": "AAPL", "name": "Apple", "sector": "Information Technology"},
              {"ticker": "BRK.B", "name": "Berkshire Hathaway", "sector": "Financials"},
              {"ticker": "XOM", "name": "ExxonMobil", "sector": "Energy"}]


class TestUsHeatmap(unittest.TestCase):
    NOW = "2026-12-02 18:00"          # after the close (ET)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hm-us-")
        os.makedirs(os.path.join(self.tmp, "prices"))
        from nsetrader.us import market as um
        last = um.last_completed_session(self.NOW)
        days = [last]
        while len(days) < 300:
            days.append(um.prev_trading_day(days[-1]))
        days.reverse()
        self.days = days
        for t, base in (("AAPL", 100.0), ("BRK.B", 400.0), ("XOM", 50.0), ("SPY", 500.0), ("XLK", 200.0), ("XLE", 90.0)):
            lines = ["date,open,high,low,close,volume"]
            for i, d in enumerate(days):
                c = base * (1 + 0.001 * i)
                lines.append("%s,%.4f,%.4f,%.4f,%.4f,%d" % (d.isoformat(), c, c * 1.01, c * 0.99, c, 1000 * (3 if d == last else 1)))
            with open(os.path.join(self.tmp, "prices", "%s.csv" % t), "w") as fh:
                fh.write("\n".join(lines) + "\n")
        self.last_close = {t: base * (1 + 0.001 * (len(days) - 1)) for t, base in (("AAPL", 100.0), ("BRK.B", 400.0), ("XOM", 50.0))}
        rows = [{"symbol": "AAPL", "name": "Apple Inc. Common Stock", "lastsale": "$%.2f" % self.last_close["AAPL"], "pctchange": "1.250%",
                 "volume": "100", "marketCap": "4,000,000,000,000", "country": "United States", "sector": "Technology"},
                {"symbol": "BRK/B", "name": "Berkshire Hathaway Inc.", "lastsale": "$%.2f" % self.last_close["BRK.B"], "pctchange": "-0.500%",
                 "volume": "100", "marketCap": "1000000000000.00", "country": "United States", "sector": ""},
                {"symbol": "XOM", "name": "Exxon Mobil Corporation Common Stock", "lastsale": "$%.2f" % self.last_close["XOM"], "pctchange": "0.000%",
                 "volume": "100", "marketCap": "500000000000", "country": "United States", "sector": "Energy"},
                {"symbol": "TSM", "name": "Taiwan Semiconductor ADS", "lastsale": "$200", "pctchange": "2%",
                 "volume": "1", "marketCap": "900000000000", "country": "Taiwan", "sector": "Technology"},
                {"symbol": "ABCW", "name": "ABC Corp Warrant", "lastsale": "$1", "pctchange": "9%",
                 "volume": "1", "marketCap": "9000000000000", "country": "United States", "sector": "Finance"}]
        with open(os.path.join(self.tmp, "screener.json"), "w") as fh:
            json.dump({"data": {"asOf": None, "rows": rows}, "status": {"rCode": 200}}, fh)
        self.patch = mock.patch.object(UHM, "load_universe", lambda name="sp100": [dict(m, **{"cik": ""}) for m in [
            {"ticker": m["ticker"], "name": m["name"], "sector": m["sector"]} for m in US_MEMBERS]])
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, universe="sp100", period="1d"):
        return UHM.build(universe, period, now=self.NOW, source=Source(offline=self.tmp))

    def test_parse_screener_class_shares(self):
        with open(os.path.join(self.tmp, "screener.json"), "rb") as fh:
            sc = UHM.parse_screener(fh.read())
        self.assertIn("BRK.B", sc)
        self.assertEqual(sc["AAPL"]["mcap"], 4e12)
        self.assertEqual(sc["AAPL"]["change_pct"], 1.25)

    def test_one_day_from_the_screener(self):
        d = self.build()
        self.assertEqual((d["kind"], d["market"], d["currency"]), ("us-heatmap", "us", "USD"))
        a = next(r for r in d["rows"] if r["symbol"] == "AAPL")
        self.assertEqual(a["change_pct"], 1.25)
        self.assertEqual(a["mcap"], 4000.0)                           # US dollars, billions
        self.assertEqual(a["rvol"], 3.0)
        self.assertTrue(a["above_sma20"])
        self.assertEqual(len(d["sectors"]), 2)                        # XLK, XLE (the others have no bars offline)
        self.assertIn("SEC", d["disclaimer"])
        self.assertEqual(d["timezone"], "America/New_York")

    def test_one_month_from_bars(self):
        d = self.build(period="1m")
        a = next(r for r in d["rows"] if r["symbol"] == "AAPL")
        n = len(self.days) - 1
        self.assertAlmostEqual(a["change_pct"], round(((1 + 0.001 * n) / (1 + 0.001 * (n - 21)) - 1) * 100, 2), places=1)
        self.assertEqual(d["from"], self.days[-22].isoformat())

    def test_top500_filters_and_is_one_day_only(self):
        d = self.build("us500", "1d")
        syms = [r["symbol"] for r in d["rows"]]
        self.assertEqual(syms[0], "AAPL")
        self.assertNotIn("TSM", syms)                                 # not a US company
        self.assertNotIn("ABCW", syms)                                # a warrant
        self.assertTrue(any("not the official S&P 500" in n for n in d["notes"]))
        with self.assertRaises(ValueError):
            self.build("us500", "1w")

    def write_xlsx(self, name, rows):
        """A minimal .xlsx (inline strings) shaped like SSGA's holdings file."""
        import zipfile as zf

        def cell(ref, v):
            return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, v)
        body = "".join('<row r="%d">%s</row>' % (i + 1, "".join(cell("%s%d" % ("ABCDEFGH"[j], i + 1), v) for j, v in enumerate(r)))
                       for i, r in enumerate(rows))
        sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                 "<sheetData>%s</sheetData></worksheet>" % body)
        with zf.ZipFile(os.path.join(self.tmp, name), "w") as z:
            z.writestr("xl/worksheets/sheet1.xml", sheet)

    def test_sector_fund_drill_down(self):
        self.write_xlsx("holdings-xlk.xlsx", [["Fund Name:", "Technology Select Sector SPDR"], ["Ticker Symbol:", "XLK"],
                                             ["Holdings:", "As of 01-Dec-2026"], [],
                                             ["Name", "Ticker", "Identifier", "SEDOL", "Weight", "Sector", "Shares Held", "Local Currency"],
                                             ["APPLE INC", "AAPL", "x", "x", "15.5", "-", "1", "USD"],
                                             ["EXXON MOBIL", "XOM", "x", "x", "5.25", "-", "1", "USD"],
                                             ["BERKSHIRE B", "BRK.B", "x", "x", "2.0", "-", "1", "USD"],
                                             ["US DOLLAR", "-", "x", "x", "0.3", "-", "1", "USD"]])
        rows, as_of, src = UHM.holdings("XLK", Source(offline=self.tmp))
        self.assertEqual([r["ticker"] for r in rows], ["AAPL", "XOM", "BRK.B"])      # the cash line is dropped
        self.assertEqual(as_of, "01-Dec-2026")
        d = UHM.build_sector("xlk", "1d", now=self.NOW, source=Source(offline=self.tmp), top=2)
        self.assertEqual((d["universe"], d["size_key"], d["bench"]["name"]), ("sector", "index_weight_pct", "XLK"))
        self.assertEqual([r["symbol"] for r in d["rows"]], ["AAPL", "XOM"])
        self.assertEqual(d["rows"][0]["index_weight_pct"], 15.5)
        self.assertEqual((d["drill"]["shown"], d["drill"]["total"], d["drill"]["shown_weight_pct"]), (2, 3, 20.8))
        self.assertTrue(d["notes"][0].startswith("XLK holds 3 stocks; showing the 2 largest by weight"))
        self.assertEqual(d["rows"][1]["sector"], "Other")                           # Nasdaq gave no industry
        self.assertTrue(next(x for x in d["sectors"] if x["name"] == "XLK")["drill"])
        with self.assertRaises(ValueError):
            UHM.build_sector("IWM", "1d", now=self.NOW, source=Source(offline=self.tmp))

    def test_nasdaq100_weights_by_market_cap(self):
        with open(os.path.join(self.tmp, "nasdaq100.json"), "w") as fh:
            json.dump({"data": {"data": {"rows": [{"symbol": "AAPL", "companyName": "Apple Inc. Common Stock", "marketCap": "3,000"},
                                                   {"symbol": "XOM", "companyName": "Exxon", "marketCap": "1,000"}]}}}, fh)
        rows, _, src = UHM.holdings("QQQ", Source(offline=self.tmp))
        self.assertEqual([(r["ticker"], r["weight"]) for r in rows], [("AAPL", 75.0), ("XOM", 25.0)])
        self.assertIn("market cap", src)

    def test_us_module_stays_isolated(self):
        with open(os.path.join(ROOT, "nsetrader", "us", "heatmap.py"), encoding="utf-8") as fh:
            src = fh.read()
        imports = re.findall(r"^\s*(?:from|import)\s+(nsetrader[\w.]*)(?:\s+import\s+([\w, ]+))?", src, re.M)
        for mod, names in imports:
            allowed = mod.startswith("nsetrader.us") or (mod == "nsetrader" and names.strip() == "mapcore")
            self.assertTrue(allowed, (mod, names))
        for name in ("heatmap.py",):
            with open(os.path.join(ROOT, "nsetrader", name), encoding="utf-8") as fh:
                self.assertNotIn("nsetrader.us", fh.read())


# ----------------------------------------------------------------------------- server

def load_server():
    spec = importlib.util.spec_from_file_location("nsetrader_app_server_hm", os.path.join(ROOT, "app", "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestHeatmapServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import http.client
        cls.http = http.client
        cls.server = load_server()
        cls.httpd = cls.server.make_server(port=0, mock=True, mock_delay=0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path, method="GET"):
        conn = self.http.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res.status, (json.loads(body) if body else None)

    def test_mock_samples(self):
        for path, kind in (("/api/heatmap?universe=nifty50&period=1d", "heatmap"),
                           ("/api/heatmap?universe=nifty50&period=1y", "heatmap"),
                           ("/api/us-heatmap?universe=sp100&period=1m", "us-heatmap"),
                           ("/api/us-heatmap?universe=us500&period=1d", "us-heatmap")):
            status, doc = self.get(path)
            self.assertEqual(status, 200, (path, doc))
            self.assertEqual(doc["kind"], kind)
            self.assertTrue(doc["mock"])
            for k in ("rows", "groups", "breadth", "insights", "sectors", "note", "disclaimer", "as_of", "scale_pct"):
                self.assertIn(k, doc, (path, k))
            self.assertTrue(all("change_pct" in r and "mcap" in r for r in doc["rows"]))
        status, doc = self.get("/api/heatmap")                          # defaults: NIFTY 50, 1 day
        self.assertEqual((status, doc["universe"], doc["period"]), (200, "nifty50", "1d"))

    def test_sector_samples_and_lists(self):
        status, doc = self.get("/api/heatmap?sector=NIFTY%20BANK&period=1d")
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["universe"], doc["drill"]["index"], doc["size_key"]), ("sector", "NIFTY BANK", "index_weight_pct"))
        status, doc = self.get("/api/us-heatmap?sector=xlk&period=1d")
        self.assertEqual((status, doc["drill"]["index"]), (200, "XLK"))
        for path in ("/api/heatmap?sector=NIFTY%20NOPE", "/api/us-heatmap?sector=IWM", "/api/us-heatmap?sector=NIFTY%20BANK"):
            status, doc = self.get(path)
            self.assertEqual((status, doc["field"]), (400, "sector"), path)
        status, doc = self.get("/api/heatmap?sector=NIFTY%20AUTO&period=1y")
        self.assertEqual(status, 404)
        self.assertIn("sector_NIFTY_BANK_1d", doc["samples"])
        # the server's own lists (mock mode imports no engine) match the modules
        self.assertEqual(self.server.HEATMAP_SECTORS, tuple(x[0] for x in HM.SECTOR_INDICES))
        self.assertEqual(self.server.US_HEATMAP_SECTORS, UHM.DRILL_ETFS)

    def test_validation(self):
        for path, field in (("/api/heatmap?universe=sp100", "universe"), ("/api/heatmap?period=2w", "period"),
                            ("/api/us-heatmap?universe=nifty50", "universe"), ("/api/us-heatmap?universe=us500&period=1w", "period")):
            status, doc = self.get(path)
            self.assertEqual(status, 400, path)
            self.assertEqual(doc["field"], field, path)
        status, doc = self.get("/api/heatmap?universe=nifty500&period=1y")   # no such sample: says which exist
        self.assertEqual(status, 404)
        self.assertIn("nifty50_1d", doc["samples"])
        status, _ = self.get("/api/heatmap", method="DELETE")
        self.assertEqual(status, 405)

    def test_ticker_corrects_a_split_day(self):
        from nsetrader import symbols

        class Splits:
            def share_changes(self, codes, d):
                self.day = d
                return {"TECHM": 2.0, "GONE": 2.53}

            def adjusted_prev_close(self, sym, d, ratio, raw_prev):
                return 906.95 if sym == "TECHM.NS" else None

        rows = [("TECHM.NS", 950.5, 1813.9, "2026-11-30"), ("RELIANCE.NS", 1383.4, 1382.6, "2026-11-30"),
                ("GONE.NS", 50.0, 50.0, "2026-11-30")]
        sp = Splits()
        fixed, notes = self.server.ticker_adjust_splits(rows, symbols, sp)
        self.assertEqual(sp.day, dt.date(2026, 11, 30))
        movers = {m["symbol"]: m["change_pct"] for m in self.server.ticker_movers(fixed)}
        self.assertEqual(movers, {"TECHM.NS": 4.8, "RELIANCE.NS": 0.06})       # never -47.6%
        self.assertTrue(any("TECHM" in n and "906.95" in n for n in notes))
        self.assertTrue(any("GONE left out" in n for n in notes))

        class Late:
            def share_changes(self, codes, d):
                raise LookupError("NSE's market-cap file for 2026-11-30 is not published yet")
        same, notes = self.server.ticker_adjust_splits(rows, symbols, Late())
        self.assertEqual(same, rows)
        self.assertIn("not published yet", notes[0])
        self.assertEqual(self.server.ticker_adjust_splits(rows, symbols, None), (rows, []))

    def test_share_changes_and_adjusted_prev_close_offline(self):
        tmp = tempfile.mkdtemp(prefix="hm-split-")
        try:
            NseFiles(tmp, dt.date(2026, 12, 2)).write()
            HM._MEM.clear(); HM._MEM_ORDER.clear()
            ch = HM.share_changes(["AAA", "BBB", "CCC", "DDD"], "2026-12-02", now="2026-12-02 19:00", offline=tmp)
            self.assertEqual(ch, {"BBB": 2.0, "CCC": 2.53})
            self.assertEqual(HM.adjusted_prev_close("BBB.NS", "2026-12-02", 2.0, 200.0, offline=tmp), 100.0)
            self.assertIsNone(HM.adjusted_prev_close("CCC.NS", "2026-12-02", 2.53, 50.0, offline=tmp))
            with self.assertRaises(LookupError):
                HM.share_changes(["AAA"], "2026-12-03", now="2026-12-03 19:00", offline=tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_every_mock_sample_is_complete(self):
        names = [n for n in os.listdir(MOCK) if re.match(r"^(us_)?heatmap_\w+_\w+\.json$", n)]
        self.assertGreaterEqual(len(names), 10)
        for n in names:
            with open(os.path.join(MOCK, n), encoding="utf-8") as fh:
                doc = json.load(fh)
            u, p = re.match(r"^(?:us_)?heatmap_(\w+?)_(\w+)\.json$", n).groups() if "_sector_" not in n else \
                ("sector", re.match(r".*_(\w+?)\.json$", n).group(1))
            self.assertEqual((doc["universe"], doc["period"]), (u, p), n)
            if u == "sector":
                self.assertLessEqual(doc["drill"]["shown"], 20, n)
                self.assertEqual(len(doc["rows"]), doc["drill"]["shown"], n)
            self.assertIn("not investment advice", doc["disclaimer"].lower(), n)
            self.assertEqual(doc["market"], "us" if n.startswith("us_") else "in", n)


# ----------------------------------------------------------------------------- page

class TestHeatmapPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def read(*p):
            with open(os.path.join(STATIC, *p), encoding="utf-8") as fh:
                return fh.read()
        cls.js, cls.css, cls.html, cls.app = read("heatmap.js"), read("styles.css"), read("index.html"), read("app.js")

    def test_wired_into_the_page(self):
        self.assertIn('href="#heatmap" data-tab="heatmap"', self.html)
        self.assertIn('id="heatmap-tab"', self.html)
        self.assertLess(self.html.index("/static/app.js"), self.html.index("/static/heatmap.js"))
        self.assertIn("heatmap: { el: \"#heatmap-tab\"", self.app)
        self.assertIn("window.NSEHeatmap", self.app)
        self.assertIn('"/api/heatmap"', self.js)
        self.assertIn('"/api/us-heatmap"', self.js)
        self.assertIn('"#analyze/us/"', self.js)
        self.assertIn("function openDrill(", self.js)
        self.assertIn('"/sector/"', self.js)
        self.assertIn("{ sector: S.drill.name, period: sel.period }", self.js)
        self.assertIn("(?:\\/sector\\/(.+))?", self.app)

    def test_text_only_and_honest(self):
        self.assertNotIn("innerHTML", self.js)
        self.assertNotIn("insertAdjacentHTML", self.js)
        self.assertIn("never changes a probability", self.js)
        self.assertIn("Not investment advice", self.js)
        self.assertNotRegex(self.js, r"\bwill (rise|fall|go up|go down)\b")
        self.assertIn("survivorship", self.js)

    def test_palette_tokens_contrast_in_both_themes(self):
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
            for pal in ("hm", "hmcb"):
                for step in ("n3", "n2", "n1", "z", "p1", "p2", "p3"):
                    bg, ink = t["--%s-%s" % (pal, step)], t["--%s-ink-%s" % (pal, step)]
                    self.assertGreaterEqual(ratio(bg, ink), 4.5, (theme, pal, step))
                    if theme == "light":
                        self.assertEqual(nojs["--%s-%s" % (pal, step)].strip(), bg.strip())
                        self.assertEqual(nojs["--%s-ink-%s" % (pal, step)].strip(), ink.strip())
                # the strong steps stand out from the surface as marks
                for step in ("n3", "p3"):
                    self.assertGreaterEqual(ratio(t["--%s-%s" % (pal, step)], t["--surface"]), 3.0, (theme, pal, step))
        for step in ("n3", "n2", "n1", "z", "p1", "p2", "p3"):
            self.assertIn(".hm-%s { background: var(--hm-%s); color: var(--hm-ink-%s); }" % (step, step, step), css)
            self.assertIn('.hm[data-palette="cb"] .hm-%s { background: var(--hmcb-%s); color: var(--hmcb-ink-%s); }' % (step, step, step), css)

    @unittest.skipUnless(os.path.exists(JSC), "JavaScriptCore not available")
    def test_squarify_fills_the_box(self):
        src = self.js[self.js.index("  function worst("):self.js.index("  // ------------------------------------------------------------------ shell")]
        script = src + """
const items = [50, 30, 10, 5, 3, 1, 1].map((v, i) => ({ v: v, id: i }));
const out = squarify(items, 0, 0, 400, 300);
let area = 0, ok = out.length === items.length;
for (const t of out) {
  area += t.w * t.h;
  if (t.x < -1e-6 || t.y < -1e-6 || t.x + t.w > 400 + 1e-6 || t.y + t.h > 300 + 1e-6) ok = false;
  const want = t.it.v / 100 * 400 * 300;
  if (Math.abs(t.w * t.h - want) > 1e-6 * want + 1e-6) ok = false;
}
print(JSON.stringify({ ok: ok, area: Math.round(area) }));
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(script)
            path = fh.name
        try:
            out = subprocess.run([JSC, path], capture_output=True, text=True, timeout=20).stdout.strip()
        finally:
            os.unlink(path)
        self.assertEqual(json.loads(out), {"ok": True, "area": 120000})


if __name__ == "__main__":
    unittest.main()
