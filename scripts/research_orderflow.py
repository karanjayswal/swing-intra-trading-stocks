#!/usr/bin/env python3
"""Order flow on NSE from free data: which sectors are being bought or sold, and which stocks inside the bought
sectors, over the last 3 months and the latest session (docs/research/orderflow.md).

True order flow (each trade's aggressor side, bid/ask footprint, cumulative delta from ticks) needs tick-by-tick data
with the side, which no free source gives. This script uses the closest free proxies, each a known method:

  1. Bulk volume classification (Easley, Lopez de Prado and O'Hara 2012): a bar's buy share = Phi(dP / sigma),
     so its signed volume ("delta") = value x (2 Phi(dP / sigma) - 1). Daily bars (bhavcopy) for 3 months; 1-minute
     bars (Moneycontrol) for the latest session, where it is a fair stand-in for a tick-rule delta.
  2. Delivery-weighted delta (NSE only): the same sign applied to the DELIVERED value (DELIV_QTY x average price
     from the bhavcopy): shares that changed hands for delivery, not intraday round trips. This is the "positional
     money" part of the flow.
  3. F&O open interest build-up (combineoi files, the 219 F&O stocks): price up and OI up = long build-up, price up
     and OI down = short covering, price down and OI up = short build-up, price down and OI down = long unwinding.
  4. The latest session's bulk and block deals (net buy - sell value per stock) and NSE's FII / DII cash figures
     (market-wide context only).

Sectors are NSE's 20 industries of NIFTY 500 (every stock in exactly one). A sector's net buying % = its summed
delta / its summed traded (or delivered) value. Breadth = the share of its stocks with a positive delta.

Validation (12 years, the strategy research's cached NIFTY 200 daily series): at every 21st session, sector and stock
3-month BVC flow against the next 21 sessions' return (Spearman rank IC per date, mean and t-statistic), alongside
plain 3-month momentum and the flow left after removing momentum. The delivery measure cannot be tested over
12 years (it needs one bhavcopy per session; the cache keeps what has been read).

Everything here describes what happened; it is not a forecast and not investment advice.

  python3 scripts/research_orderflow.py [--sessions 63] [--universe nifty500] [--no-intraday] [--report PATH]
"""

import argparse
import concurrent.futures
import datetime
import gzip
import io
import json
import math
import os
import statistics
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from nsetrader import data, market, net, symbols  # noqa: E402

COMBINEOI_URL = "https://nsearchives.nseindia.com/archives/nsccl/mwpl/combineoi_%s.zip"
BULK_URL = "https://archives.nseindia.com/content/equities/bulk.csv"
BLOCK_URL = "https://archives.nseindia.com/content/equities/block.csv"
FIIDII_URL = "https://www.nseindia.com/api/fiidiiTradeReact"
MIN_TV_CR = 5.0          # a stock needs a median traded value of at least Rs 5 crore a day to be ranked


def phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def cr(x):
    return x / 1e7


# ------------------------------------------------------------------ data

def sessions_back(last, n):
    out = [last]
    while len(out) < n:
        out.append(market.prev_trading_day(out[-1]))
    return list(reversed(out))


def combineoi(d):
    """{NSE code: futures-equivalent OI} for session d, cached; None when missing."""
    stamp = d.strftime("%d%m%Y")
    path = net.cache_path("orderflow", "combineoi_%s.csv.gz" % stamp)
    text = None
    if os.path.exists(path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            text = fh.read()
    else:
        try:
            z = zipfile.ZipFile(io.BytesIO(net.fetch(COMBINEOI_URL % stamp, timeout=30)))
            text = z.read(z.namelist()[0]).decode("latin1")
            net.write_atomic(path, gzip.compress(text.encode("utf-8")))
        except Exception:  # noqa: BLE001
            return None
    out = {}
    for line in text.splitlines()[1:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 7:
            try:
                out[parts[3]] = float(parts[6])
            except ValueError:
                pass
    return out


def deals():
    """{NSE code: net buy value in rupees} from the latest bulk + block deal files, and the session date."""
    net_v, when = {}, None
    for url in (BULK_URL, BLOCK_URL):
        try:
            raw = net.fetch(url, timeout=20)
        except Exception:  # noqa: BLE001
            continue
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        import csv
        for r in csv.DictReader(io.StringIO(text)):
            r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
            try:
                q = float(r.get("Quantity Traded", "0").replace(",", ""))
                p = float(r.get("Trade Price / Wght. Avg. Price", "0").replace(",", ""))
            except ValueError:
                continue
            side = 1 if r.get("Buy/Sell", "").upper().startswith("B") else -1
            net_v[r.get("Symbol")] = net_v.get(r.get("Symbol"), 0.0) + side * q * p
            when = r.get("Date") or when
    return net_v, when


def fiidii():
    try:
        j = net.fetch_json(FIIDII_URL, session=net.nse_session(), timeout=15)
        return [{"category": x.get("category"), "date": x.get("date"), "net_cr": float(x.get("netValue"))} for x in j]
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ the 3-month daily flow

def daily_flow(universe, days, bhav, oi, sd_of=None):
    """Per stock: sums over the window of traded value, BVC delta, delivered value, delivery delta, OI states."""
    codes = {r["symbol"]: r["symbol"][:-3] for r in universe}
    stocks = {}
    for r in universe:
        sym, code = r["symbol"], codes[r["symbol"]]
        rows = [(d, bhav[d].get(code)) for d in days if bhav.get(d)]
        rows = [(d, x) for d, x in rows if x and x.get("prev_close") and x.get("close")]
        if len(rows) < 0.8 * len(days):
            continue
        rets = [x["close"] / x["prev_close"] - 1.0 for _d, x in rows]
        sd = (sd_of or {}).get(sym) or statistics.pstdev(rets) or None
        if not sd:
            continue
        st = {"symbol": sym, "name": r.get("name"), "sector": r.get("industry") or "Other", "tv": 0.0, "delta": 0.0,
              "dv": 0.0, "ddelta": 0.0, "up_days": 0, "days": len(rows), "tvs": [], "dpct": [],
              "oi": {"long_buildup": 0, "short_covering": 0, "short_buildup": 0, "long_unwinding": 0}, "oi_flow": 0.0,
              "oi_abs": 0.0, "last": None, "first": rows[0][1]["prev_close"]}
        prev_oi = None
        for (d, x), ret in zip(rows, rets):
            tv = (x.get("turnover_lakhs") or 0.0) * 1e5
            sign = 2.0 * phi(ret / sd) - 1.0
            dv = (x.get("deliv_qty") or 0) * (x.get("avg_price") or x["close"])
            st["tv"] += tv
            st["delta"] += tv * sign
            st["dv"] += dv
            st["ddelta"] += dv * sign
            st["up_days"] += ret > 0
            st["tvs"].append(tv)
            if x.get("deliv_pct") is not None:
                st["dpct"].append(x["deliv_pct"])
            o = (oi.get(d) or {}).get(code)
            if o is not None and prev_oi is not None:
                doi = o - prev_oi
                key = ("long_buildup" if doi > 0 else "short_covering") if ret > 0 else (
                    "short_buildup" if doi > 0 else "long_unwinding")
                st["oi"][key] += 1
                st["oi_flow"] += math.copysign(abs(doi) * x["close"], ret)
                st["oi_abs"] += abs(doi) * x["close"]
                st["oi_last"] = key
            prev_oi = o if o is not None else prev_oi
            st["last"] = x
        st["ret"] = st["last"]["close"] / st["first"] - 1.0
        st["sd"] = sd
        st["med_tv_cr"] = cr(statistics.median(st["tvs"]))
        st["net_pct"] = st["delta"] / st["tv"] if st["tv"] else 0.0
        st["dnet_pct"] = st["ddelta"] / st["dv"] if st["dv"] else 0.0
        st["deliv_pct_63"] = statistics.fmean(st["dpct"]) if st["dpct"] else None
        st["deliv_pct_10"] = statistics.fmean(st["dpct"][-10:]) if st["dpct"] else None
        st["oi_net_pct"] = st["oi_flow"] / st["oi_abs"] if st["oi_abs"] else None
        del st["tvs"], st["dpct"]
        stocks[sym] = st
    return stocks


MIN_SECTOR_N = 3


def by_sector(stocks, keys=("tv", "delta", "dv", "ddelta")):
    out = {}
    for st in stocks.values():
        if st["dv"] <= 0:
            continue
        s = out.setdefault(st["sector"], {"sector": st["sector"], "n": 0, "pos": 0, "dpos": 0, "rets": [],
                                         **{k: 0.0 for k in keys}})
        s["n"] += 1
        s["pos"] += st["net_pct"] > 0
        s["dpos"] += st["dnet_pct"] > 0
        s["rets"].append(st["ret"])
        for k in keys:
            s[k] += st[k]
    for s in out.values():
        s["net_pct"] = s["delta"] / s["tv"] if s["tv"] else 0.0
        s["dnet_pct"] = s["ddelta"] / s["dv"] if s["dv"] else 0.0
        s["breadth"] = s["pos"] / s["n"]
        s["dbreadth"] = s["dpos"] / s["n"]
        s["ret"] = statistics.median(s["rets"])
        del s["rets"]
    return out


def market_line(stocks):
    tv = sum(v["tv"] for v in stocks.values())
    dv = sum(v["dv"] for v in stocks.values())
    return {"net_pct": sum(v["delta"] for v in stocks.values()) / tv if tv else 0.0,
            "dnet_pct": sum(v["ddelta"] for v in stocks.values()) / dv if dv else 0.0}


# ------------------------------------------------------------------ the latest session, 1-minute bars

def intraday_flow(syms, session, workers=6):
    """Per stock on `session`: BVC delta over 1-minute bars (whole day and the last hour), as % of traded value."""
    got = data.get_many(syms, "1m", 6, workers=workers, providers=["moneycontrol"])
    out = {}
    for sym, s in got.items():
        if isinstance(s, Exception):
            continue
        try:
            day = s.session(session)
        except Exception:  # noqa: BLE001
            continue
        if len(day) < 60:
            continue
        c, v = day.c, day.v
        dps = [c[k] - c[k - 1] for k in range(1, len(c))]
        sd = statistics.pstdev(dps) or 1e-9
        tot = dlt = tot_l = dlt_l = 0.0
        last_hour_from = len(c) - 60
        cvd = 0.0
        cvd_path = []
        for k in range(1, len(c)):
            val = (v[k] or 0) * c[k]
            d = val * (2.0 * phi(dps[k - 1] / sd) - 1.0)
            tot += val
            dlt += d
            cvd += d
            cvd_path.append(cvd)
            if k >= last_hour_from:
                tot_l += val
                dlt_l += d
        out[sym] = {"tv": tot, "delta": dlt, "net_pct": dlt / tot if tot else 0.0,
                    "last_hour_pct": dlt_l / tot_l if tot_l else 0.0, "bars": len(c),
                    "ret": c[-1] / day.o[0] - 1.0 if day.o[0] else 0.0,
                    "cvd_low_to_close": (cvd - min(cvd_path)) / tot if tot else 0.0}
    return out


# ------------------------------------------------------------------ validation (12 years, daily bars)

def spearman(a, b):
    def ranks(x):
        order = sorted(range(len(x)), key=lambda k: x[k])
        r = [0.0] * len(x)
        k = 0
        while k < len(order):
            j = k
            while j + 1 < len(order) and x[order[j + 1]] == x[order[k]]:
                j += 1
            for m in range(k, j + 1):
                r[order[m]] = (k + j) / 2.0
            k = j + 1
        return r
    ra, rb = ranks(a), ranks(b)
    ma, mb = statistics.fmean(ra), statistics.fmean(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return num / den if den else 0.0


def resid(y, x):
    mx, my = statistics.fmean(x), statistics.fmean(y)
    vx = sum((a - mx) ** 2 for a in x)
    b = sum((a - mx) * (c - my) for a, c in zip(x, y)) / vx if vx else 0.0
    return [c - my - b * (a - mx) for a, c in zip(x, y)]


def _summ(ics):
    if len(ics) < 5:
        return {"n": len(ics)}
    m = statistics.fmean(ics)
    sd = statistics.stdev(ics)
    return {"n": len(ics), "mean_ic": round(m, 4), "t": round(m / (sd / math.sqrt(len(ics))), 2) if sd else None,
            "share_positive": round(sum(1 for x in ics if x > 0) / len(ics), 3)}


HORIZONS = (("today", 1, 1, 1), ("3d", 3, 3, 3), ("3m", 63, 63, 21))   # (key, flow window, forward, step)


def _load_arrays(series_dir, universe):
    sector_of = {r["symbol"]: r.get("industry") or "Other" for r in universe}
    ser = {}
    for sym in sector_of:
        p = os.path.join(series_dir, data.fixture_filename(sym, "1d"))
        if os.path.exists(p):
            s = data.read_fixture(p)
            if len(s) > 400:
                ser[sym] = s
    if not ser:
        return None
    dates = sorted({s.date(k) for s in ser.values() for k in range(len(s))})
    pos = {d: k for k, d in enumerate(dates)}
    T = len(dates)
    arr = {}
    for sym, s in ser.items():
        c, dl, tv = [None] * T, [None] * T, [None] * T
        rets = []
        for k in range(len(s)):
            j = pos[s.date(k)]
            c[j] = s.c[k]
            if k >= 1 and s.c[k - 1]:
                r = s.c[k] / s.c[k - 1] - 1.0
                rets.append(r)
                win = rets[-21:-1]
                sd = statistics.pstdev(win) if len(win) >= 10 else None
                if sd:
                    val = s.c[k] * (s.v[k] or 0)
                    tv[j] = val
                    dl[j] = val * (2.0 * phi(r / sd) - 1.0)
        arr[sym] = (c, dl, tv)
    return {"dates": dates, "arr": arr, "sector_of": sector_of}


def validate_h(A, look, fwd, step):
    """Flow over `look` sessions vs the return over the next `fwd`, every `step` sessions: rank ICs (stock, sector,
    flow after momentum) and the top-fifth-by-flow stocks' average excess return over all stocks (points)."""
    dates, arr, sector_of = A["dates"], A["arr"], A["sector_of"]
    T = len(dates)
    res = {"sector": [], "stock": [], "stock_resid": [], "sector_resid": []}
    excess, excess_top_sector = [], []
    for t in range(300, T - fwd, step):
        rows, sec = [], {}
        for sym, (c, dl, tv) in arr.items():
            if c[t] is None or c[t - look] is None or c[t + fwd] is None:
                continue
            tvs = [tv[k] for k in range(t - look + 1, t + 1) if tv[k]]
            dls = [dl[k] for k in range(t - look + 1, t + 1) if dl[k] is not None]
            if len(tvs) < max(1, 0.8 * look) or sum(tvs) <= 0:
                continue
            flow = sum(dls) / sum(tvs)
            mom = c[t] / c[t - look] - 1.0
            fw = c[t + fwd] / c[t] - 1.0
            rows.append((sym, flow, mom, fw))
            g = sec.setdefault(sector_of[sym], {"d": 0.0, "v": 0.0, "m": [], "f": []})
            g["d"] += sum(dls)
            g["v"] += sum(tvs)
            g["m"].append(mom)
            g["f"].append(fw)
        if len(rows) >= 30:
            fl, mo, fw = [r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows]
            res["stock"].append(spearman(fl, fw))
            res["stock_resid"].append(spearman(resid(fl, mo), fw))
            srt = sorted(rows, key=lambda r: -r[1])
            q = max(1, len(srt) // 5)
            excess.append(statistics.fmean(r[3] for r in srt[:q]) - statistics.fmean(fw))
        secs = [(k, g["d"] / g["v"], statistics.fmean(g["m"]), statistics.fmean(g["f"])) for k, g in sec.items()
                if len(g["m"]) >= 3]
        if len(secs) >= 8:
            fl, mo, fw = [x[1] for x in secs], [x[2] for x in secs], [x[3] for x in secs]
            res["sector"].append(spearman(fl, fw))
            res["sector_resid"].append(spearman(resid(fl, mo), fw))
            top = [x[0] for x in sorted(secs, key=lambda x: -x[1])[:3]]
            inside = sorted([r for r in rows if sector_of[r[0]] in top], key=lambda r: -r[1])
            if len(inside) >= 10:
                q = max(1, len(inside) // 5)
                excess_top_sector.append(statistics.fmean(r[3] for r in inside[:q]) - statistics.fmean(r[3] for r in rows))
    out = {k: _summ(v) for k, v in res.items()}
    overlap = math.sqrt(fwd / step) if fwd > step else 1.0      # overlapping windows overstate t by about this
    for v in out.values():
        if v.get("t") is not None:
            v["t_adj"] = round(v["t"] / overlap, 2)
    for name, xs in (("top_fifth_excess", excess), ("top_fifth_in_top_sectors_excess", excess_top_sector)):
        out[name] = {"n": len(xs), "mean_pct": round(statistics.fmean(xs) * 100, 3) if xs else None,
                     "share_positive": round(sum(1 for x in xs if x > 0) / len(xs), 3) if xs else None}
    out["look"], out["fwd"], out["step"] = look, fwd, step
    return out


def verdict_of(v):
    """A plain-words reading of one horizon's evidence for a stock: the rank link (overlap-adjusted t) and whether
    the most-bought fifth actually did better or worse than all stocks."""
    st, ex = v["stock"], v["top_fifth_excess"]
    t, m = st.get("t_adj") or 0.0, st.get("mean_ic") or 0.0
    gap = ex.get("mean_pct") or 0.0
    if abs(t) < 1.5:
        return {"key": "none", "text": "no reliable link between this flow and the next move"}
    if m < 0:
        return {"key": "reversal", "text": "heavy buying was followed by slightly weaker moves (a small reversal); "
                                           "the most-bought fifth did %+.2f points vs all stocks" % gap}
    strength = "weak" if abs(t) < 2 else "modest"
    return {"key": "continuation", "text": "heavy buying was followed by slightly better moves (%s); the most-bought "
                                           "fifth did %+.2f points vs all stocks" % (strength, gap)}


def validate(series_dir, universe):
    A = _load_arrays(series_dir, universe)
    if A is None:
        return None
    out = {"stocks": len(A["arr"]), "span": [A["dates"][300].isoformat(), A["dates"][-1].isoformat()], "horizons": {}}
    for key, look, fwd, step in HORIZONS:
        v = validate_h(A, look, fwd, step)
        v["verdict"] = verdict_of(v)
        out["horizons"][key] = v
    return out


# ------------------------------------------------------------------ main

def pct(x, d=1):
    return "-" if x is None else ("%+." + str(d) + "f%%") % (x * 100)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sessions", type=int, default=63)
    ap.add_argument("--universe", default="nifty500")
    ap.add_argument("--no-intraday", action="store_true")
    ap.add_argument("--no-validate", action="store_true")
    ap.add_argument("--series-dir", default=os.path.join(ROOT, ".cache", "strategy_series"))
    ap.add_argument("--json", default=os.path.join(ROOT, ".cache", "orderflow", "orderflow.json"))
    ap.add_argument("--report", default=None)
    a = ap.parse_args(argv)
    t0 = time.time()
    uni = symbols.universe(a.universe)
    last = market.last_completed_session()
    days = sessions_back(last, a.sessions + 1)
    print("sessions %s .. %s (%d), universe %s (%d)" % (days[1], days[-1], len(days) - 1, a.universe, len(uni)),
          flush=True)
    bhav = data._bhav_days(days, workers=4)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        oi = dict(zip(days, ex.map(combineoi, days)))
    print("bhavcopy files %d / %d, combineoi files %d / %d (%.0fs)" % (
        sum(1 for v in bhav.values() if v), len(days), sum(1 for v in oi.values() if v), len(days), time.time() - t0),
        flush=True)
    window = days[1:]
    stocks = daily_flow(uni, window, bhav, oi)
    liquid = {k: v for k, v in stocks.items() if v["med_tv_cr"] >= MIN_TV_CR and v["dv"] > 0}
    sectors = {k: v for k, v in by_sector(liquid).items() if v["n"] >= MIN_SECTOR_N}
    mkt = market_line(liquid)
    for v in sectors.values():
        v["rel_dnet"] = v["dnet_pct"] - mkt["dnet_pct"]
        v["rel_net"] = v["net_pct"] - mkt["net_pct"]

    # the latest session
    sd_of = {k: v["sd"] for k, v in stocks.items()}
    today = ({k: dict(v) for k, v in daily_flow(uni, [last], bhav, {}, sd_of=sd_of).items()}
             if bhav.get(last) else {})
    for sym, st in today.items():
        if sym in stocks:
            st["sector"] = stocks[sym]["sector"]
    oi_prev, oi_last = oi.get(days[-2]) or {}, oi.get(last) or {}
    for sym, st in today.items():
        code = sym[:-3]
        if code in oi_prev and code in oi_last:
            ret = st["ret"]
            doi = oi_last[code] - oi_prev[code]
            st["oi_state"] = ("long_buildup" if doi > 0 else "short_covering") if ret > 0 else (
                "short_buildup" if doi > 0 else "long_unwinding")
            st["oi_change_pct"] = doi / oi_prev[code] if oi_prev[code] else None
    today_liq = {k: v for k, v in today.items() if k in liquid}
    today_sec = by_sector(today_liq)
    mkt_today = market_line(today_liq)
    dl, deal_date = deals()
    intra, intra_sec = {}, {}
    if not a.no_intraday:
        print("1-minute bars for %d liquid stocks ..." % len(liquid), flush=True)
        intra = intraday_flow(sorted(liquid), last)
        for sym, x in intra.items():
            x["sector"] = stocks[sym]["sector"]
        for sym, x in intra.items():
            g = intra_sec.setdefault(x["sector"], {"tv": 0.0, "delta": 0.0, "n": 0, "pos": 0})
            g["tv"] += x["tv"]
            g["delta"] += x["delta"]
            g["n"] += 1
            g["pos"] += x["net_pct"] > 0
        for g in intra_sec.values():
            g["net_pct"] = g["delta"] / g["tv"] if g["tv"] else 0.0
            g["breadth"] = g["pos"] / g["n"]
        print("  %d stocks with 1-minute bars (%.0fs)" % (len(intra), time.time() - t0), flush=True)
    fd = fiidii()
    val = None if a.no_validate else validate(a.series_dir, symbols.universe("nifty500"))

    # ---- print
    order = sorted(sectors.values(), key=lambda s: -s["dnet_pct"])
    print("\nSECTORS, last %d sessions (%s .. %s), liquid NIFTY 500 stocks (median traded value >= Rs %g cr)"
          % (len(window), window[0], window[-1], MIN_TV_CR))
    mi = (sum(g["delta"] for g in intra_sec.values()) / sum(g["tv"] for g in intra_sec.values())) if intra_sec else None
    print("Market (all liquid stocks): delivery net %s, BVC net %s; latest session delivery net %s, 1-minute net %s"
          % (pct(mkt["dnet_pct"]), pct(mkt["net_pct"]), pct(mkt_today["dnet_pct"]), pct(mi)))
    print("%-34s %3s %9s %8s %9s %8s %8s | %9s %9s %s" % ("sector", "n", "deliv net", "vs mkt", "BVC net", "breadth",
                                                         "3m ret", "today dlv", "today 1m", "1m brd"))
    for s in order:
        td = today_sec.get(s["sector"], {})
        ti = intra_sec.get(s["sector"], {})
        print("%-34s %3d %9s %8s %9s %7.0f%% %8s | %9s %9s %s" % (
            s["sector"][:34], s["n"], pct(s["dnet_pct"]), pct(s["rel_dnet"]), pct(s["net_pct"]), s["dbreadth"] * 100,
            pct(s["ret"]), pct(td.get("dnet_pct")), pct(ti.get("net_pct")),
            ("%.0f%%" % (ti["breadth"] * 100)) if ti else "-"))
    top_secs = [s["sector"] for s in order[:3]]
    bottom = [s["sector"] for s in order[-3:]]
    print("\nTOP STOCKS INSIDE THE 3 MOST-BOUGHT SECTORS (by 3-month delivery net buying)")
    picks = {}
    for sec in top_secs:
        rows = sorted([v for v in liquid.values() if v["sector"] == sec], key=lambda v: -v["dnet_pct"])
        picks[sec] = [r["symbol"] for r in rows[:8]]
        print("\n  %s" % sec)
        print("  %-15s %9s %9s %8s %11s %11s %-15s | %9s %9s %9s %s" % (
            "stock", "deliv net", "BVC net", "3m ret", "deliv% 3m", "deliv% 10d", "F&O OI (3m)", "today dlv",
            "today 1m", "last hr", "OI today"))
        for r in rows[:8]:
            td = today.get(r["symbol"], {})
            ix = intra.get(r["symbol"], {})
            oi_txt = ("+%d / -%d" % (r["oi"]["long_buildup"] + r["oi"]["short_covering"],
                                     r["oi"]["short_buildup"] + r["oi"]["long_unwinding"])) if r["oi_abs"] else "not F&O"
            print("  %-15s %9s %9s %8s %10.1f%% %10.1f%% %-15s | %9s %9s %9s %s" % (
                r["symbol"], pct(r["dnet_pct"]), pct(r["net_pct"]), pct(r["ret"]), r["deliv_pct_63"] or 0,
                r["deliv_pct_10"] or 0, oi_txt, pct(td.get("dnet_pct")), pct(ix.get("net_pct")),
                pct(ix.get("last_hour_pct")), (td.get("oi_state") or "-").replace("_", " ")))
    print("\nMOST-SOLD SECTORS: %s" % ", ".join(bottom))
    if dl:
        big = sorted(((k, v) for k, v in dl.items() if v), key=lambda x: -abs(x[1]))[:8]
        print("Bulk / block deals %s, biggest net: %s" % (deal_date, ", ".join("%s %+.0f cr" % (k, cr(v)) for k, v in big)))
    if fd:
        print("FII / DII cash (NSE): %s" % "; ".join("%s %s net %+.0f cr" % (x["category"], x["date"], x["net_cr"]) for x in fd))
    if val:
        print("\nVALIDATION (%d NIFTY 200 stocks, %s .. %s): flow over the window vs the same-length future"
              % (val["stocks"], val["span"][0], val["span"][1]))
        for key, v in val["horizons"].items():
            print("  %-6s dates %4d  stock IC %+.3f (t %5s)  after momentum %+.3f (t %5s)  sector IC %+.3f (t %5s)  "
                  "top fifth vs all %+.2f pts (%s positive)  top fifth in top sectors %+.2f pts  -> %s" % (
                      key, v["stock"]["n"], v["stock"].get("mean_ic", 0), v["stock"].get("t_adj"),
                      v["stock_resid"].get("mean_ic", 0), v["stock_resid"].get("t"), v["sector"].get("mean_ic", 0),
                      v["sector"].get("t"), v["top_fifth_excess"]["mean_pct"] or 0,
                      v["top_fifth_excess"]["share_positive"], v["top_fifth_in_top_sectors_excess"]["mean_pct"] or 0,
                      v["verdict"]["text"]))
        ev = os.path.join(ROOT, "nsetrader", "data", "orderflow_research.json")
        with open(ev, "w", encoding="utf-8") as f:
            json.dump({"built": datetime.date.today().isoformat(), "method": "bulk volume classification on daily "
                       "bars, flow over the window vs the same-length future return, Spearman rank IC per date",
                       "universe": "today's NIFTY 200 (cached 12-year daily series)", **val}, f, indent=1)
        print("  wrote %s" % ev)
    out = {"built": datetime.datetime.now(market.IST).isoformat(timespec="seconds"),
           "window": [window[0].isoformat(), window[-1].isoformat()], "session": last.isoformat(),
           "universe": a.universe, "min_tv_cr": MIN_TV_CR, "market": mkt, "market_today": mkt_today,
           "sectors": order, "top_sectors": top_secs,
           "top_stocks": picks, "stocks": liquid, "today": today_liq, "today_sectors": today_sec,
           "intraday": intra, "intraday_sectors": intra_sec, "deals": {"date": deal_date, "net": dl},
           "fiidii": fd, "validation": val}
    os.makedirs(os.path.dirname(a.json), exist_ok=True)
    with open(a.json, "w", encoding="utf-8") as f:
        json.dump(out, f, default=str)
    print("\nwrote %s in %.0fs" % (a.json, time.time() - t0))


if __name__ == "__main__":
    main()
