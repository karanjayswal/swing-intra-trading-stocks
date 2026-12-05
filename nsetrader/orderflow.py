"""Order flow from free NSE data: which sectors and stocks are being bought or sold, over the latest session, the
last 3 sessions and the last 3 months (docs/design/orderflow.md, research: docs/research/orderflow.md).

True order flow (each trade's aggressor side, the order book) needs tick data with the side, which no free source has.
The proxies here are standard methods on what NSE publishes:

  * Bulk volume classification (Easley, Lopez de Prado and O'Hara 2012): a bar's signed value ("delta") =
    traded value x (2 Phi(dP / sigma) - 1). Daily bars come from NSE's bhavcopy; 1-minute bars from Moneycontrol give
    the session's own delta and its cumulative curve (CVD).
  * Delivery-weighted delta: the same sign on the DELIVERED value (DELIV_QTY x average price): what buyers took into
    demat, the closest free proxy for accumulation / distribution.
  * F&O open interest states from NSE's combineoi files: long build-up, short covering, short build-up, long unwinding.
  * The latest bulk / block deals per stock and NSE's market-wide FII / DII cash figures (context).

Net buying % = summed delta / summed value. "vs market" subtracts the whole liquid market's figure (up days carry more
volume, so raw figures lean positive). Breadth = the share of a sector's stocks with positive delivery buying.

The direction reading per time frame ("today", "3d", "3m") comes from Gemini when GEMINI_API_KEY is set (given the
flow numbers AND the measured 12-year evidence for that time frame, nsetrader/data/orderflow_research.json), else from
transparent rules. It is labelled a reading of the flow, never a forecast or a probability, and it never changes the
odds, the verdict or the picker's ranking (DESIGN §10.1).

Public API
  snapshot(now=None) -> dict          market-wide windows, sectors and stocks (cached per session)
  intraday(symbol, now=None) -> dict  1-minute delta for the live / latest session
  stock_block(symbol, now=None, lean=True) -> dict      the Analyze page's "order_flow" block
  market_view(now=None, lean=True, intraday_n=INTRADAY_N) -> dict   GET /api/orderflow
  evidence() -> dict                  the shipped 12-year evidence per time frame
  rules_lean(row, horizon) / gemini_lean(rows) -> readings
"""

import bisect
import concurrent.futures
import csv
import datetime
import gzip
import io
import json
import math
import os
import statistics
import threading
import time
import zipfile

from nsetrader import data, market, net, symbols

__all__ = ["snapshot", "intraday", "stock_block", "market_view", "evidence", "rules_lean", "gemini_lean",
           "HORIZONS", "NOTE", "LEAN_NOTE", "bvc_sign", "oi_state", "live_board", "board_score", "BOARD_NOTE"]

SESSIONS = 63
HORIZONS = (("today", "Today", 1), ("3d", "3 days", 3), ("3m", "3 months", 63))
MIN_TV_CR = 5.0                       # median traded value a day, in crore, for a stock to be ranked
MIN_SECTOR_N = 3
INTRADAY_N = 100                      # the market view reads 1-minute bars for the most traded stocks only
LIST_SECTORS = 3
LIST_STOCKS = 5
UNIVERSE = "nifty500"
COMBINEOI_URL = "https://nsearchives.nseindia.com/archives/nsccl/mwpl/combineoi_%s.zip"
BULK_URL = "https://archives.nseindia.com/content/equities/bulk.csv"
BLOCK_URL = "https://archives.nseindia.com/content/equities/block.csv"
FIIDII_URL = "https://www.nseindia.com/api/fiidiiTradeReact"
EVIDENCE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "orderflow_research.json")
INTRADAY_TTL_S = 300
SNAPSHOT_VERSION = 2
SLOT_S = 300                          # the sector lines and the board's paths use 5-minute steps
BOARD_N = 6                           # cards per side on the board
DEPTH_EDGES = (1, 2, 3, 4, 5)         # market depth buckets, % from the previous close
SIDE_TTL_S = 1800

NOTE = ("Order flow here is a proxy built from NSE's daily files and 1-minute bars (no free source has each trade's "
        "buyer or seller): it describes where money went, it is not a forecast and never changes a probability.")
LEAN_NOTE = ("A reading of the order flow by %s, beside the measured evidence for each time frame: not a forecast, not a "
             "probability and not advice. The odds on this page come from the price history only.")
OI_WORDS = {"long_buildup": "long build-up", "short_covering": "short covering", "short_buildup": "short build-up",
            "long_unwinding": "long unwinding"}

_LOCK = threading.Lock()
_MEM = {}


# ------------------------------------------------------------------ small helpers

def _phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bvc_sign(ret, sd):
    """Bulk volume classification: the signed share of a bar's value, 2 Phi(ret / sd) - 1, in (-1, 1)."""
    if not sd:
        return 0.0
    return 2.0 * _phi(ret / sd) - 1.0


def oi_state(ret, d_oi):
    if ret > 0:
        return "long_buildup" if d_oi > 0 else "short_covering"
    return "short_buildup" if d_oi > 0 else "long_unwinding"


def _r(x, d=4):
    return None if x is None else round(float(x), d)


def _mem(key, ttl, fn):
    now = time.time()
    with _LOCK:
        hit = _MEM.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _LOCK:
        _MEM[key] = (now, val)
    return val


def _offline():
    return bool(os.environ.get("NSETRADER_FIXTURES")) and not (os.environ.get("NSETRADER_PROVIDERS") or "").strip()


def evidence():
    """The 12-year evidence per time frame (scripts/research_orderflow.py), {} when the file is missing."""
    def load():
        try:
            with open(EVIDENCE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}
    return _mem("evidence", 3600, load)


def _evidence_line(h):
    ev = (evidence().get("horizons") or {}).get(h) or {}
    v = ev.get("verdict") or {}
    if not v:
        return None
    span = evidence().get("span") or ["2015", "2026"]
    return {"key": v.get("key"), "text": "On %s to %s of today's NIFTY 200: %s." % (span[0][:4], span[1][:4], v.get("text")),
            "stock_ic": (ev.get("stock") or {}).get("mean_ic"), "t": (ev.get("stock") or {}).get("t_adj"),
            "top_fifth_excess_pct": (ev.get("top_fifth_excess") or {}).get("mean_pct")}


def _sessions_back(last, n):
    out = [last]
    while len(out) < n:
        out.append(market.prev_trading_day(out[-1]))
    return list(reversed(out))


# ------------------------------------------------------------------ NSE side files

def _combineoi(d):
    """{NSE code: futures-equivalent OI} for session d (NSE archives, cached on disk), None when missing."""
    stamp = d.strftime("%d%m%Y")
    path = net.cache_path("orderflow", "combineoi_%s.csv.gz" % stamp)
    text = None
    if os.path.exists(path):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, EOFError):
            text = None
    if text is None:
        try:
            z = zipfile.ZipFile(io.BytesIO(net.fetch(COMBINEOI_URL % stamp, timeout=25)))
            text = z.read(z.namelist()[0]).decode("latin1")
            net.write_atomic(path, gzip.compress(text.encode("utf-8")))
        except Exception:  # noqa: BLE001 - a missing day only drops the OI reading for it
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


def _deals():
    """({NSE code: net buy value in rupees}, session date text) from the latest bulk and block deal files."""
    def load():
        net_v, when = {}, None
        for url in (BULK_URL, BLOCK_URL):
            try:
                raw = net.fetch(url, timeout=15)
            except Exception:  # noqa: BLE001
                continue
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            for r in csv.DictReader(io.StringIO(text)):
                r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
                try:
                    q = float(r.get("Quantity Traded", "0").replace(",", ""))
                    p = float(r.get("Trade Price / Wght. Avg. Price", "0").replace(",", ""))
                except ValueError:
                    continue
                side = 1 if r.get("Buy/Sell", "").upper().startswith("B") else -1
                code = r.get("Symbol")
                net_v[code] = net_v.get(code, 0.0) + side * q * p
                when = r.get("Date") or when
        return net_v, when
    return _mem("deals", SIDE_TTL_S, load)


def _fiidii():
    def load():
        try:
            j = net.fetch_json(FIIDII_URL, session=net.nse_session(), timeout=12)
            return [{"category": x.get("category"), "date": x.get("date"), "net_cr": float(x.get("netValue"))}
                    for x in j if x.get("netValue") not in (None, "")]
        except Exception:  # noqa: BLE001 - NSE's website API is often blocked (403); context only
            return None
    return _mem("fiidii", SIDE_TTL_S, load)


# ------------------------------------------------------------------ the market-wide snapshot

def _window(rows, sd):
    """Sums over a list of (bhavcopy row, return) pairs."""
    tv = dl = dv = dd = 0.0
    for x, ret in rows:
        val = (x.get("turnover_lakhs") or 0.0) * 1e5
        sign = bvc_sign(ret, sd)
        dvv = (x.get("deliv_qty") or 0) * (x.get("avg_price") or x["close"])
        tv += val
        dl += val * sign
        dv += dvv
        dd += dvv * sign
    return {"tv": tv, "delta": dl, "dv": dv, "ddelta": dd,
            "net_pct": dl / tv if tv else None, "dnet_pct": dd / dv if dv else None,
            "ret": (rows[-1][0]["close"] / rows[0][0]["prev_close"] - 1.0) if rows and rows[0][0].get("prev_close") else None}


def _build_snapshot(last):
    days = _sessions_back(last, SESSIONS + 1)
    bhav = data._bhav_days(days, workers=4)
    have = [d for d in days[1:] if bhav.get(d)]
    if len(have) < 20:
        raise RuntimeError("NSE's daily files are not available (%d of %d sessions)" % (len(have), SESSIONS))
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        oi = dict(zip(days, ex.map(_combineoi, days)))
    uni = symbols.universe(UNIVERSE)
    stocks = {}
    for r in uni:
        sym = r["symbol"]
        code = sym[:-3]
        rows = []
        for d in have:
            x = bhav[d].get(code)
            if x and x.get("prev_close") and x.get("close"):
                rows.append((d, x, x["close"] / x["prev_close"] - 1.0))
        if len(rows) < 0.8 * len(have):
            continue
        sd = statistics.pstdev([x[2] for x in rows]) or None
        if not sd:
            continue
        tvs = [(x.get("turnover_lakhs") or 0) * 1e5 for _d, x, _r in rows]
        med_tv_cr = statistics.median(tvs) / 1e7
        win = {}
        for key, _label, n in HORIZONS:
            part = [(x, rr) for _d, x, rr in rows[-n:]]
            win[key] = _window(part, sd)
        if not win["3m"]["dv"] or med_tv_cr < MIN_TV_CR:
            continue
        dp = [x.get("deliv_pct") for _d, x, _r in rows if x.get("deliv_pct") is not None]
        oi_counts = {k: 0 for k in OI_WORDS}
        oi_last, oi_chg = None, None
        prev = None
        for d, x, rr in rows:
            o = (oi.get(d) or {}).get(code)
            if o is not None and prev is not None:
                st = oi_state(rr, o - prev)
                oi_counts[st] += 1
                oi_last, oi_chg = st, (o - prev) / prev if prev else None
            prev = o if o is not None else prev
        lx = rows[-1][1]
        stocks[sym] = {"symbol": sym, "name": r.get("name"), "sector": r.get("industry") or "Other", "sd": _r(sd, 5),
                       "med_tv_cr": _r(med_tv_cr, 2), "close": lx["close"], "prev_close": lx.get("prev_close"),
                       "as_of": rows[-1][0].isoformat(),
                       "windows": win, "deliv_pct_3m": _r(statistics.fmean(dp), 2) if dp else None,
                       "deliv_pct_10d": _r(statistics.fmean(dp[-10:]), 2) if dp else None,
                       "deliv_pct_today": lx.get("deliv_pct"),
                       "fo": any(v for v in oi_counts.values()), "oi_counts": oi_counts, "oi_last": oi_last,
                       "oi_change_pct": _r(oi_chg)}
    # market line, sectors, ranks
    out = {"session": have[-1].isoformat(), "window": [have[0].isoformat(), have[-1].isoformat()],
           "missing_sessions": [d.isoformat() for d in days[1:] if not bhav.get(d)], "universe": UNIVERSE,
           "min_tv_cr": MIN_TV_CR, "stocks": stocks, "market": {}, "sectors": {}}
    for key, _label, _n in HORIZONS:
        tv = sum(s["windows"][key]["tv"] for s in stocks.values())
        dv = sum(s["windows"][key]["dv"] for s in stocks.values())
        mk = {"net_pct": _r(sum(s["windows"][key]["delta"] for s in stocks.values()) / tv) if tv else None,
              "dnet_pct": _r(sum(s["windows"][key]["ddelta"] for s in stocks.values()) / dv) if dv else None}
        out["market"][key] = mk
        vals = sorted(s["windows"][key]["dnet_pct"] for s in stocks.values() if s["windows"][key]["dnet_pct"] is not None)
        for s in stocks.values():
            w = s["windows"][key]
            w["rel_dnet"] = _r(w["dnet_pct"] - (mk["dnet_pct"] or 0.0)) if w["dnet_pct"] is not None else None
            w["rank_pct"] = _r(100.0 * bisect.bisect_left(vals, w["dnet_pct"]) / max(1, len(vals) - 1), 1) \
                if w["dnet_pct"] is not None else None
        secs = {}
        for s in stocks.values():
            w = s["windows"][key]
            g = secs.setdefault(s["sector"], {"sector": s["sector"], "n": 0, "pos": 0, "tv": 0.0, "delta": 0.0,
                                              "dv": 0.0, "ddelta": 0.0, "rets": []})
            g["n"] += 1
            g["pos"] += (w["dnet_pct"] or 0) > 0
            for k in ("tv", "delta", "dv", "ddelta"):
                g[k] += w[k]
            if w["ret"] is not None:
                g["rets"].append(w["ret"])
        rows = []
        for g in secs.values():
            if g["n"] < MIN_SECTOR_N or not g["dv"]:
                continue
            dn = g["ddelta"] / g["dv"]
            rows.append({"sector": g["sector"], "n": g["n"], "dnet_pct": _r(dn), "net_pct": _r(g["delta"] / g["tv"]),
                         "rel_dnet": _r(dn - (mk["dnet_pct"] or 0.0)), "breadth": _r(g["pos"] / g["n"], 3),
                         "median_ret": _r(statistics.median(g["rets"])) if g["rets"] else None})
        rows.sort(key=lambda x: -(x["rel_dnet"] or 0))
        for k, row in enumerate(rows):
            row["rank"] = k + 1
        out["sectors"][key] = rows
    for s in stocks.values():
        for w in s["windows"].values():
            for k in ("tv", "delta", "dv", "ddelta"):
                w[k] = round(w[k], 0)
            for k in ("net_pct", "dnet_pct", "ret"):
                w[k] = _r(w[k])
    return out


def snapshot(now=None):
    """The market-wide order-flow snapshot for the last completed session: cached in memory and on disk."""
    if _offline():
        raise RuntimeError("offline fixtures: NSE's daily files are not read")
    last = market.last_completed_session(now)
    key = "snap:" + last.isoformat()

    def load():
        path = net.cache_path("orderflow", "snapshot_%s.json.gz" % last.isoformat())
        if os.path.exists(path):
            try:
                with gzip.open(path, "rt", encoding="utf-8") as fh:
                    doc = json.load(fh)
                if doc.get("version") == SNAPSHOT_VERSION:
                    return doc
            except (OSError, ValueError, EOFError):
                pass
        doc = _build_snapshot(last)
        doc["version"] = SNAPSHOT_VERSION
        doc["built"] = datetime.datetime.now(market.IST).isoformat(timespec="seconds")
        if doc["session"] == last.isoformat():          # a partial day (file not out yet) is not stored
            try:
                net.write_atomic(path, gzip.compress(json.dumps(doc, separators=(",", ":")).encode("utf-8")))
            except OSError:
                pass
        return doc
    return _mem(key, 6 * 3600, load)


# ------------------------------------------------------------------ the session's 1-minute delta

def _session_date(now=None):
    now = market.as_ist(now) if now is not None else market.now_ist()
    d = now.date()
    if market.is_trading_day(d) and now.time() >= market.OPEN:
        return d, now.time() < market.CLOSE
    return market.last_completed_session(now), False


def _intraday_from(s, session):
    try:
        day = s.session(session)
    except Exception:  # noqa: BLE001
        return None
    if day is None or len(day) < 15:
        return None
    c, v, t = day.c, day.v, day.t
    dps = [c[k] - c[k - 1] for k in range(1, len(c))]
    sd = statistics.pstdev(dps) or None
    if not sd:
        return None
    tot = dlt = tot_l = dlt_l = cvd = 0.0
    path = []
    last_from = len(c) - 60
    pv = vv = 0.0
    for k in range(len(c)):
        pv += c[k] * (v[k] or 0)
        vv += v[k] or 0
        if k == 0:
            path.append(0.0)
            continue
        val = (v[k] or 0) * c[k]
        d = val * bvc_sign(dps[k - 1], sd)
        tot += val
        dlt += d
        cvd += d
        path.append(cvd)
        if k >= last_from:
            tot_l += val
            dlt_l += d
    step = max(1, -(-len(path) // 75))          # at most about 75 points for the curve, the last one always kept
    idx = list(range(0, len(path), step))
    if idx[-1] != len(path) - 1:
        idx.append(len(path) - 1)
    times = [datetime.datetime.fromtimestamp(int(t[k]) + 60, market.IST).strftime("%H:%M") for k in idx]
    vwap = pv / vv if vv else None
    # the last close at or before each 5-minute mark from 09:20 to 15:30 (None before the first bar)
    open_e = int(datetime.datetime.combine(session, market.OPEN, market.IST).timestamp())
    grid, j = [], -1
    for slot in range(1, 76):
        edge = open_e + slot * SLOT_S
        while j + 1 < len(c) and int(t[j + 1]) + 60 <= edge:
            j += 1
        grid.append(round(c[j], 4) if j >= 0 else None)
    return {"session": session.isoformat(), "bars": len(c), "px5": grid, "net_pct": _r(dlt / tot if tot else None),
            "last_hour_pct": _r(dlt_l / tot_l if tot_l else None), "value_cr": _r(tot / 1e7, 2),
            "ret": _r(c[-1] / day.o[0] - 1.0 if day.o[0] else None), "last": c[-1], "vwap": _r(vwap, 2),
            "above_vwap": (c[-1] > vwap) if vwap else None, "as_of": times[-1] if times else None,
            "cvd": {"times": times, "values_cr": [round(path[k] / 1e7, 3) for k in idx]}}


def intraday(symbol, now=None):
    """1-minute delta of `symbol` for the live session (or the latest one), cached 5 minutes."""
    session, live = _session_date(now)

    def load():
        try:
            s = data.get_series(symbol, "1m", 6, providers=["moneycontrol"])
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": "no 1-minute bars (%s)" % str(exc)[:120]}
        x = _intraday_from(s, session)
        if x is None:
            return {"available": False, "reason": "no 1-minute bars for %s yet" % session.isoformat()}
        x.update(available=True, live=live)
        try:      # Moneycontrol's bars sometimes stop early (docs/DESIGN.md §4.4 "Provider gaps"): say so
            since = int(datetime.datetime.combine(session, market.OPEN, market.IST).timestamp())
            gaps = [g for g in data.session_gaps(s, now, since=since, limit=1) if g.get("date") == session.isoformat()]
        except Exception:  # noqa: BLE001
            gaps = []
        if gaps:
            x["gap_note"] = "%s The delta covers the bars that came." % gaps[-1]["text"]
        return x
    return _mem("intra:%s:%s" % (symbol, session.isoformat()), INTRADAY_TTL_S if live else 6 * 3600, load)


# ------------------------------------------------------------------ the direction reading

def rules_lean(row, horizon):
    """A transparent reading without Gemini, built on the measured evidence for the time frame."""
    ev = (_evidence_line(horizon) or {}).get("key")
    w = (row.get("windows") or {}).get(horizon) or {}
    rank = w.get("rank_pct")
    ret = w.get("ret")
    if horizon == "3m":
        if ev == "continuation" and rank is not None and rank >= 80 and (ret or 0) >= 0:
            return {"direction": "positive", "strength": "weak", "engine": "rules",
                    "reason": "In the top fifth for 3-month delivery buying with the price up; on NSE history the "
                              "most-bought fifth went on to do slightly better than the rest."}
        if ev == "continuation" and rank is not None and rank <= 20 and (ret or 0) <= 0:
            return {"direction": "negative", "strength": "weak", "engine": "rules",
                    "reason": "In the bottom fifth for 3-month delivery buying with the price down; on NSE history the "
                              "most-sold names went on to do slightly worse."}
        return {"direction": "unclear", "strength": "weak", "engine": "rules",
                "reason": "The 3-month flow is not at an extreme, or the price disagrees with it."}
    return {"direction": "unclear", "strength": "weak", "engine": "rules",
            "reason": "On NSE history, heavy buying over %s was followed by a small reversal for a single stock, "
                      "too small to lean on." % ("one session" if horizon == "today" else "3 sessions")}


LEAN_SCHEMA = {"type": "OBJECT", "properties": {"stocks": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {
        "symbol": {"type": "STRING"},
        "today": {"type": "OBJECT", "properties": {"direction": {"type": "STRING", "enum": ["positive", "negative", "unclear"]},
                                                  "strength": {"type": "STRING", "enum": ["weak", "moderate"]},
                                                  "reason": {"type": "STRING"}},
                  "required": ["direction", "strength", "reason"]},
        "3d": {"type": "OBJECT", "properties": {"direction": {"type": "STRING", "enum": ["positive", "negative", "unclear"]},
                                               "strength": {"type": "STRING", "enum": ["weak", "moderate"]},
                                               "reason": {"type": "STRING"}},
               "required": ["direction", "strength", "reason"]},
        "3m": {"type": "OBJECT", "properties": {"direction": {"type": "STRING", "enum": ["positive", "negative", "unclear"]},
                                               "strength": {"type": "STRING", "enum": ["weak", "moderate"]},
                                               "reason": {"type": "STRING"}},
               "required": ["direction", "strength", "reason"]}},
    "required": ["symbol", "today", "3d", "3m"]}}}, "required": ["stocks"]}

LEAN_SYSTEM = (
    "You read order-flow data for NSE (India) stocks and give a cautious directional LEAN for three time frames: the "
    "next session ('today'), the next 3 sessions ('3d') and the next 3 months ('3m'). You are not a forecaster and never "
    "promise: say 'positive', 'negative' or 'unclear', with strength 'weak' or 'moderate' (never strong). Use ONLY the "
    "numbers given. For each time frame you are also given what 12 years of NSE data showed about this kind of flow; "
    "follow that evidence: where it says there is no reliable link or a reversal that is too small to use, answer "
    "'unclear' unless several independent signals agree. Delivery buying means shares taken for delivery on up moves; "
    "'vs market' removes the market-wide tilt; F&O long build-up / short covering are bullish states, short build-up / "
    "long unwinding bearish. Reasons: one short sentence each, plain English, no advice, no 'will', no price targets.")


def _lean_payload(row, intra=None, deals_cr=None):
    w = row.get("windows") or {}

    def wv(k):
        x = w.get(k) or {}
        return {"delivery_net_pct": _pct(x.get("dnet_pct")), "vs_market_pct": _pct(x.get("rel_dnet")),
                "traded_value_net_pct": _pct(x.get("net_pct")), "price_change_pct": _pct(x.get("ret")),
                "rank_percentile": x.get("rank_pct")}
    p = {"symbol": row["symbol"], "sector": row.get("sector"), "last_session": wv("today"), "last_3_sessions": wv("3d"),
         "last_3_months": wv("3m"), "delivery_pct_3m_avg": row.get("deliv_pct_3m"),
         "delivery_pct_10d_avg": row.get("deliv_pct_10d"), "fo_oi_states_3m": row.get("oi_counts") if row.get("fo") else None,
         "fo_oi_last_session": OI_WORDS.get(row.get("oi_last")), "sector_rank_3m": row.get("sector_rank_3m"),
         "sector_rank_3d": row.get("sector_rank_3d"), "sector_rank_today": row.get("sector_rank_today")}
    if intra and intra.get("available"):
        p["intraday"] = {"net_pct": _pct(intra.get("net_pct")), "last_hour_net_pct": _pct(intra.get("last_hour_pct")),
                         "above_vwap": intra.get("above_vwap"), "live": intra.get("live")}
    if deals_cr:
        p["bulk_block_net_cr"] = round(deals_cr, 1)
    return p


def _pct(x):
    return None if x is None else round(x * 100, 2)


def gemini_lean(rows, *, intra=None, deals=None, timeout=20.0):
    """{symbol: {horizon: reading}} for up to 20 rows from one Gemini call; None when Gemini is not available or fails."""
    try:
        from nsetrader import gemini
    except Exception:  # noqa: BLE001
        return None, "the Gemini module could not be loaded"
    if not gemini.available():
        return None, "no GEMINI_API_KEY (or Gemini is off)"
    rows = rows[:LEAN_BATCH]
    ev = {h: (_evidence_line(h) or {}).get("text") for h, _l, _n in HORIZONS}
    payload = {"evidence_by_time_frame": ev, "stocks": [_lean_payload(r, (intra or {}).get(r["symbol"]),
                                                                      (deals or {}).get(r["symbol"])) for r in rows]}
    prompt = ("Order-flow readings (percentages are % of value) and the measured evidence per time frame:\n"
              + json.dumps(payload, separators=(",", ":")) + "\nGive the lean for every stock listed, same symbols.")
    try:
        obj = gemini.generate_json(prompt, LEAN_SCHEMA, timeout=timeout, system=LEAN_SYSTEM)
    except Exception as exc:  # noqa: BLE001 - the rules answer instead
        return None, "Gemini did not answer (%s)" % gemini.scrub(str(exc))[:120]
    out = {}
    for it in (obj or {}).get("stocks") or []:
        sym = it.get("symbol")
        if not sym:
            continue
        if not sym.endswith(".NS"):
            sym += ".NS"
        rd = {}
        for h, _l, _n in HORIZONS:
            x = it.get(h) or {}
            d = x.get("direction") if x.get("direction") in ("positive", "negative", "unclear") else "unclear"
            s = x.get("strength") if x.get("strength") in ("weak", "moderate") else "weak"
            reason = " ".join(str(x.get("reason") or "").split())[:240]
            reason = reason.replace(" will ", " may ")
            ev = _evidence_line(h) or {}
            if ev.get("key") != "continuation" or abs(ev.get("top_fifth_excess_pct") or 0.0) < 0.5:
                s = "weak"        # the measured effect for this time frame is too small for more than a weak lean
            rd[h] = {"direction": d, "strength": s, "reason": reason, "engine": "gemini"}
        out[sym] = rd
    return out, None


LEAN_BATCH = 20


def _readings(rows, *, intra=None, deals=None, lean=True):
    """{symbol: {horizon: reading}} with each reading's engine, and the engine note. Gemini reads LEAN_BATCH stocks a
    call; a stock it skipped gets the rules reading (each reading names its engine)."""
    g, why = None, "the reading was turned off"
    if lean:
        g = {}
        for k in range(0, len(rows), LEAN_BATCH):
            part, why = gemini_lean(rows[k:k + LEAN_BATCH], intra=intra, deals=deals)
            if part is None:
                break
            g.update(part)
        g = g or None
    out = {}
    for r in rows:
        rd = {}
        for h, label, _n in HORIZONS:
            x = (g or {}).get(r["symbol"], {}).get(h) or rules_lean(r, h)
            x = dict(x, horizon=h, label=label, evidence=_evidence_line(h))
            x["text"] = _lean_text(x)
            rd[h] = x
        out[r["symbol"]] = rd
    engine = "gemini" if g else "rules"
    return out, engine, (None if g else why)


def _lean_text(x):
    if x["direction"] == "unclear":
        return "Unclear"
    return "Leans %s (%s)" % (x["direction"], x["strength"])


# ------------------------------------------------------------------ the Analyze block

def _sector_ranks(snap, sector):
    out = {}
    for h, _l, _n in HORIZONS:
        rows = (snap.get("sectors") or {}).get(h) or []
        hit = next((x for x in rows if x["sector"] == sector), None)
        out[h] = hit
    return out


def stock_block(symbol, now=None, lean=True):
    """The Analyze page's "order_flow" block: the stock's windows, its sector's place, the session's 1-minute delta,
    F&O OI, deals, and the reading per time frame beside the evidence. Never raises."""
    try:
        snap = snapshot(now)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": "order flow unavailable: %s" % str(exc)[:160], "note": NOTE}
    row = (snap.get("stocks") or {}).get(symbol)
    intra = intraday(symbol, now) if not _offline() else {"available": False, "reason": "offline"}
    if row is None:
        return {"available": False, "note": NOTE, "intraday": intra,
                "reason": "%s is not among the liquid NIFTY 500 stocks the order-flow snapshot covers (median traded "
                          "value of at least ₹%g crore a day)" % (symbol, MIN_TV_CR)}
    row = dict(row)
    secs = _sector_ranks(snap, row["sector"])
    for h, _l, _n in HORIZONS:
        row["sector_rank_%s" % h] = (secs.get(h) or {}).get("rank")
    deals, deal_date = _deals()
    dcr = (deals or {}).get(symbol[:-3])
    readings, engine, why = _readings([row], intra={symbol: intra}, deals={symbol: (dcr or 0) / 1e7} if dcr else None,
                                      lean=lean)
    windows = []
    for h, label, n in HORIZONS:
        w = row["windows"][h]
        sec = secs.get(h) or {}
        windows.append({"key": h, "label": label, "sessions": n, "delivery_net_pct": w["dnet_pct"],
                        "vs_market": w["rel_dnet"], "traded_net_pct": w["net_pct"], "ret": w["ret"],
                        "rank_pct": w["rank_pct"], "sector": row["sector"], "sector_rank": sec.get("rank"),
                        "sectors": len((snap.get("sectors") or {}).get(h) or []), "sector_vs_market": sec.get("rel_dnet"),
                        "reading": readings[symbol][h]})
    n_sec = len((snap.get("sectors") or {}).get("3m") or [])
    summary = _stock_summary(row, windows, secs, n_sec)
    return {"available": True, "symbol": symbol, "session": snap["session"], "window": snap["window"],
            "sector": row["sector"], "windows": windows, "intraday": intra,
            "delivery_pct": {"3m": row["deliv_pct_3m"], "10d": row["deliv_pct_10d"], "today": row["deliv_pct_today"]},
            "fo": {"is_fo": row["fo"], "counts_3m": row["oi_counts"], "last": row["oi_last"],
                   "last_label": OI_WORDS.get(row["oi_last"]), "change_pct": row["oi_change_pct"]} if row["fo"] else None,
            "deals": {"date": deal_date, "net_cr": round(dcr / 1e7, 2)} if dcr else None,
            "market": snap["market"], "summary": summary, "engine": engine, "engine_reason": why,
            "lean_note": LEAN_NOTE % ("Gemini" if engine == "gemini" else "transparent rules (no Gemini)"),
            "note": NOTE, "sources": ["NSE bhavcopy (delivery)", "NSE combineoi (F&O OI)", "NSE bulk / block deals",
                                      "Moneycontrol 1-minute bars"]}


def _stock_summary(row, windows, secs, n_sec):
    w3 = windows[2]
    sec = secs.get("3m") or {}
    word = ("bought" if (w3["vs_market"] or 0) > 0.02 else "sold" if (w3["vs_market"] or 0) < -0.02 else "in line")
    txt = ("Over 3 months %s was %s on delivery: %s of its delivered value was net buying (%s vs the market; rank %s of "
           "100 among liquid NIFTY 500 stocks)." % (row["symbol"], {"bought": "net bought", "sold": "net sold",
                                                                    "in line": "about in line with the market"}[word],
                                                   _ptxt(w3["delivery_net_pct"]), _ptxt(w3["vs_market"]),
                                                   int(round(w3["rank_pct"] or 0))))
    if sec:
        txt += " Its sector, %s, ranks %d of %d for 3-month buying (%s vs the market, %d%% of its stocks net bought)." % (
            row["sector"], sec["rank"], n_sec, _ptxt(sec["rel_dnet"]), round((sec["breadth"] or 0) * 100))
    return txt


def _ptxt(x):
    return "-" if x is None else "%+.1f%%" % (x * 100)


# ------------------------------------------------------------------ the market view (GET /api/orderflow)

def market_view(now=None, lean=True, intraday_n=INTRADAY_N, progress=None):
    """Sectors ranked by buying for each time frame, the most-bought stocks inside the top sectors, the most-sold
    sectors, today's 1-minute flow for the most traded stocks, deals and FII / DII, with a reading per listed stock."""
    t0 = time.time()

    def prog(msg):
        if progress:
            try:
                progress(msg)
            except Exception:  # noqa: BLE001
                pass
    prog("Reading NSE's daily files")
    snap = snapshot(now)
    stocks = snap["stocks"]
    session, live = _session_date(now)
    # the session's 1-minute flow for the most traded stocks
    top_tv = sorted(stocks.values(), key=lambda s: -(s["med_tv_cr"] or 0))[:intraday_n]
    prog("1-minute bars for %d stocks" % len(top_tv))
    intra = {}
    if intraday_n and not _offline():
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            for s, x in zip(top_tv, ex.map(lambda s: intraday(s["symbol"], now), top_tv)):
                if x.get("available"):
                    intra[s["symbol"]] = x
    intra_sec = {}
    for sym, x in intra.items():
        g = intra_sec.setdefault(stocks[sym]["sector"], {"sector": stocks[sym]["sector"], "n": 0, "pos": 0,
                                                         "v": 0.0, "d": 0.0})
        g["n"] += 1
        g["pos"] += (x["net_pct"] or 0) > 0
        g["v"] += x["value_cr"] or 0
        g["d"] += (x["value_cr"] or 0) * (x["net_pct"] or 0)
    tot_v = sum(g["v"] for g in intra_sec.values())
    mkt_intra = (sum(g["d"] for g in intra_sec.values()) / tot_v) if tot_v else None
    intra_rows = sorted(({"sector": k, "n": g["n"], "net_pct": _r(g["d"] / g["v"]) if g["v"] else None,
                          "rel": _r(g["d"] / g["v"] - (mkt_intra or 0)) if g["v"] else None,
                          "breadth": _r(g["pos"] / g["n"], 3)} for k, g in intra_sec.items() if g["n"] >= 2),
                        key=lambda x: -(x["rel"] or 0))
    # lists per time frame: the top sectors and their most-bought stocks
    frames, picked = [], {}
    for h, label, n in HORIZONS:
        secs = snap["sectors"][h]
        top = secs[:LIST_SECTORS]
        groups = []
        for sec in top:
            members = [s for s in stocks.values() if s["sector"] == sec["sector"]]
            members.sort(key=lambda s: -(s["windows"][h]["rel_dnet"] or -9))
            rows = []
            for s in members[:LIST_STOCKS]:
                picked[s["symbol"]] = s
                rows.append(s["symbol"])
            groups.append({"sector": sec, "stocks": rows})
        frames.append({"key": h, "label": label, "sessions": n, "market": snap["market"][h], "sectors": secs,
                       "top": groups, "sold": list(reversed(secs[-LIST_SECTORS:])), "evidence": _evidence_line(h)})
    for s in picked.values():
        for h, _l, _n in HORIZONS:
            hit = next((x for x in snap["sectors"][h] if x["sector"] == s["sector"]), None)
            s["sector_rank_%s" % h] = (hit or {}).get("rank")
    prog("Reading the flow")
    deals, deal_date = _deals()
    rows = list(picked.values())
    readings, engine, why = _readings(rows, intra=intra, deals={k + ".NS": v / 1e7 for k, v in (deals or {}).items()},
                                      lean=lean)
    out_stocks = {}
    for s in rows:
        sym = s["symbol"]
        x = intra.get(sym)
        out_stocks[sym] = {"symbol": sym, "name": s["name"], "sector": s["sector"], "close": s["close"],
                           "windows": {h: {k: s["windows"][h][k] for k in ("dnet_pct", "rel_dnet", "net_pct", "ret",
                                                                           "rank_pct")} for h, _l, _n in HORIZONS},
                           "deliv_pct_3m": s["deliv_pct_3m"], "deliv_pct_10d": s["deliv_pct_10d"],
                           "oi_last": OI_WORDS.get(s["oi_last"]) if s["fo"] else None,
                           "intraday": {k: x.get(k) for k in ("net_pct", "last_hour_pct", "above_vwap", "ret", "as_of")}
                           if x else None,
                           "deals_cr": round(deals[sym[:-3]] / 1e7, 2) if deals and deals.get(sym[:-3]) else None,
                           "readings": readings.get(sym)}
    big_deals = sorted(((k, v) for k, v in (deals or {}).items() if v), key=lambda kv: -abs(kv[1]))[:10]
    return {"ok": True, "kind": "orderflow", "session": snap["session"], "window": snap["window"],
            "live": live, "intraday_session": session.isoformat(), "universe": UNIVERSE, "min_tv_cr": MIN_TV_CR,
            "frames": frames, "stocks": out_stocks,
            "intraday": {"stocks": len(intra), "of": len(top_tv), "market_net_pct": _r(mkt_intra), "sectors": intra_rows,
                         "note": "1-minute bars of the %d most traded stocks%s" % (len(top_tv), ", live" if live else "")},
            "deals": {"date": deal_date, "biggest": [{"symbol": k + ".NS", "net_cr": round(v / 1e7, 2)} for k, v in big_deals]},
            "fiidii": _fiidii(), "engine": engine, "engine_reason": why,
            "lean_note": LEAN_NOTE % ("Gemini" if engine == "gemini" else "transparent rules (no Gemini)"),
            "note": NOTE, "missing_sessions": snap.get("missing_sessions") or [],
            "seconds": round(time.time() - t0, 1)}


# ------------------------------------------------------------------ the live board (the Order flow tab)

OI_SCORE = {"long_buildup": 1.0, "short_covering": 0.5, "short_buildup": -1.0, "long_unwinding": -0.5}
BOARD_NOTE = ("The board ranks liquid F&O stocks by four order-flow readings: today's move against the stock's usual "
              "move, the 1-minute delta, the last session's F&O open-interest state (NSE's end-of-day file: intraday OI "
              "is not free) and 3-session delivery buying against the market. A stock is listed only when at least 3 of "
              "the 4 agree; the dots count how many agree. It describes the flow, it is not a forecast, a probability "
              "or advice, and it never changes the odds.")


def _clip(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def _slot_times():
    out = []
    for slot in range(1, 76):
        m = 9 * 60 + 15 + slot * 5
        out.append("%02d:%02d" % (m // 60, m % 60))
    return out


def board_score(row, intra, base):
    """(score in -1..1, agreeing readings 0..4, parts) for one F&O stock; parts name each reading."""
    parts = {}
    last = (intra or {}).get("last")
    if last and base:
        ret = last / base - 1.0
        parts["move"] = _clip((ret / row["sd"]) / 2.0) if row.get("sd") else None
    if intra and intra.get("net_pct") is not None:
        parts["delta"] = _clip(intra["net_pct"] / 0.3)
    if row.get("fo") and row.get("oi_last") in OI_SCORE:
        parts["oi"] = OI_SCORE[row["oi_last"]]
    d3 = ((row.get("windows") or {}).get("3d") or {}).get("rel_dnet")
    if d3 is not None:
        parts["delivery_3d"] = _clip(d3 / 0.3)
    vals = [v for v in parts.values() if v is not None]
    if len(vals) < 3:
        return 0.0, 0, parts
    sc = sum(vals) / len(vals)
    sign = 1 if sc > 0 else -1
    agree = sum(1 for v in vals if v * sign > 0.05)
    return sc, agree, parts


def _smc_card(symbol, side):
    """The nearest order block (bullish for a bull card, bearish for a bear card) and the liquidity below / above on
    15-minute bars built from the 1-minute ones. Descriptive (smc.EVIDENCE_NOTE)."""
    try:
        from nsetrader import smc
        s = data.get_series(symbol, "1m", 6, providers=["moneycontrol"])
        r = smc.analyze_series(s, "15m")
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)[:120]}
    if not r.get("available"):
        return {"available": False, "reason": r.get("reason")}
    st = r["state"]
    first = lambda xs: xs[0] if isinstance(xs, list) and xs else (xs if isinstance(xs, dict) else None)  # noqa: E731
    ob = first(st.get("bull_ob" if side == "bull" else "bear_ob"))      # nearest first (smc state lists)
    ssl, bsl = first(st.get("ssl")), first(st.get("bsl"))
    return {"available": True, "timeframe": "15m", "bias": {1: "bullish", -1: "bearish"}.get(st.get("bias"), "neutral"),
            "zone": {"top": _r(ob.get("top"), 2), "bottom": _r(ob.get("bottom"), 2), "status": ob.get("status")} if ob else None,
            "s1": _r(ssl.get("level"), 2) if ssl else None, "r1": _r(bsl.get("level"), 2) if bsl else None,
            "note": smc.EVIDENCE_NOTE}


def live_board(now=None, lean=True, progress=None, workers=8):
    """The Order flow tab's live part: market depth, sector flow lines and the bull / bear board of the liquid F&O
    stocks, for the live session (or the latest one)."""
    t0 = time.time()

    def prog(msg):
        if progress:
            try:
                progress(msg)
            except Exception:  # noqa: BLE001
                pass
    prog("Reading NSE's daily files")
    snap = snapshot(now)
    session, live = _session_date(now)
    fo = [s for s in snap["stocks"].values() if s.get("fo")]
    prog("1-minute bars for %d F&O stocks" % len(fo))
    intra = {}
    if not _offline():
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            for s, x in zip(fo, ex.map(lambda s: intraday(s["symbol"], now), fo)):
                if x.get("available") and x.get("session") == session.isoformat():
                    intra[s["symbol"]] = x
    # the previous close of the session the 1-minute bars belong to, and the latest price: the official close from
    # NSE's bhavcopy once the session is over and the file is out (Moneycontrol's 1-minute feed can stop early),
    # else the last 1-minute bar
    base, last_px = {}, {}
    closed_file = not live
    for s in fo:
        done = s.get("as_of") == session.isoformat()
        b = s.get("prev_close") if done else s.get("close")
        if b:
            base[s["symbol"]] = b
        x = intra.get(s["symbol"])
        if closed_file and done:
            last_px[s["symbol"]] = s.get("close")
        elif x and x.get("last"):
            last_px[s["symbol"]] = x["last"]
    # market depth
    ups = [0] * (len(DEPTH_EDGES) + 1)
    downs = [0] * (len(DEPTH_EDGES) + 1)
    flat = 0
    moves = {}
    for sym in intra:
        if not base.get(sym) or not last_px.get(sym):
            continue
        m = (last_px[sym] / base[sym] - 1.0) * 100
        moves[sym] = m
        if abs(m) < 0.005:
            flat += 1
            continue
        k = bisect.bisect_right(DEPTH_EDGES, abs(m))
        (ups if m > 0 else downs)[k] += 1
    labels = ["0-1%", "1-2%", "2-3%", "3-4%", "4-5%", "5%+"]
    n_up, n_dn = sum(ups), sum(downs)
    depth = {"n": len(moves), "up": n_up, "down": n_dn, "flat": flat,
             "up_share": _r(n_up / len(moves), 3) if moves else None,
             "buckets": [{"label": labels[k], "up": ups[k], "down": downs[k]} for k in range(len(labels))]}
    # sector flow lines: the equal-weight average move of the sector's F&O stocks at each 5-minute mark
    times = _slot_times()
    by_sec = {}
    for sym, x in intra.items():
        b = base.get(sym)
        if not b or not x.get("px5"):
            continue
        by_sec.setdefault(snap["stocks"][sym]["sector"], []).append([((v / b - 1.0) * 100) if v else None for v in x["px5"]])
    lines = []
    for sec, paths in by_sec.items():
        if len(paths) < 2:
            continue
        vals = []
        for k in range(len(times)):
            col = [p[k] for p in paths if p[k] is not None]
            vals.append(round(sum(col) / len(col), 3) if len(col) >= 2 else None)
        last_k = max((k for k, v in enumerate(vals) if v is not None), default=None)
        if last_k is None:
            continue
        lines.append({"sector": sec, "n": len(paths), "values": vals, "last": vals[last_k], "last_time": times[last_k]})
    lines.sort(key=lambda x: -(x["last"] or 0))
    # the board
    scored = []
    for s in fo:
        x = intra.get(s["symbol"])
        sc, agree, parts = board_score(s, dict(x or {}, last=last_px.get(s["symbol"])) if x else None,
                                       base.get(s["symbol"]))
        if agree:
            scored.append((sc, agree, parts, s, x))
    bull_all = sorted([z for z in scored if z[0] > 0.25 and z[1] >= 3], key=lambda z: (-z[0], -z[1]))
    bear_all = sorted([z for z in scored if z[0] < -0.25 and z[1] >= 3], key=lambda z: (z[0], -z[1]))
    bull, bear = bull_all[:BOARD_N], bear_all[:BOARD_N]
    listed = {z[3]["symbol"] for z in bull + bear}
    prog("Order blocks and readings for %d stocks" % len(listed))
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        smcs = dict(zip([z[3]["symbol"] for z in bull + bear],
                        ex.map(lambda z: _smc_card(z[3]["symbol"], "bull" if z[0] > 0 else "bear"), bull + bear)))
    rows = []
    for z in bull + bear:
        r = dict(z[3])
        for h, _l, _n in HORIZONS:
            hit = next((q for q in snap["sectors"][h] if q["sector"] == r["sector"]), None)
            r["sector_rank_%s" % h] = (hit or {}).get("rank")
        rows.append(r)
    readings, engine, why = _readings(rows, intra=intra, lean=lean) if rows else ({}, "rules", None)

    def card(z, side):
        sc, agree, parts, s, x = z
        sym = s["symbol"]
        return {"symbol": sym, "name": s["name"], "sector": s["sector"], "side": side, "score": _r(sc, 3),
                "agree": agree, "of": sum(1 for v in parts.values() if v is not None), "parts": {k: _r(v, 3) for k, v in parts.items()},
                "price": last_px.get(sym), "move_pct": _r(moves.get(sym), 2),
                "delta_pct": x.get("net_pct") if x else None, "last_hour_pct": x.get("last_hour_pct") if x else None,
                "above_vwap": x.get("above_vwap") if x else None, "vwap": x.get("vwap") if x else None,
                "oi_last": OI_WORDS.get(s.get("oi_last")), "oi_change_pct": s.get("oi_change_pct"),
                "delivery_3d_vs_market": s["windows"]["3d"]["rel_dnet"], "delivery_3m_vs_market": s["windows"]["3m"]["rel_dnet"],
                "smc": smcs.get(sym), "readings": {h: (readings.get(sym) or {}).get(h) for h in ("today", "3d")},
                "gap_note": x.get("gap_note") if x else None}
    return {"ok": True, "kind": "orderflow_board", "session": session.isoformat(), "live": live,
            "as_of": max((x.get("as_of") or "") for x in intra.values()) if intra else None,
            "universe": "liquid F&O stocks", "fo_stocks": len(fo), "with_bars": len(intra),
            "depth": depth, "sector_lines": {"times": times, "lines": lines, "basis": "equal-weight average move of the "
                                             "sector's F&O stocks from the previous close"},
            "board": {"bull": [card(z, "bull") for z in bull], "bear": [card(z, "bear") for z in bear],
                      "bull_qualified": len(bull_all), "bear_qualified": len(bear_all),
                      "choppy": len(scored) - len(bull_all) - len(bear_all), "scored": len(scored), "note": BOARD_NOTE},
            "price_basis": ("NSE's official close (bhavcopy)" if (not live and any(s.get("as_of") == session.isoformat()
                                                                               for s in fo)) else "the last 1-minute bar"),
            "evidence": {h: _evidence_line(h) for h in ("today", "3d")}, "engine": engine, "engine_reason": why,
            "lean_note": LEAN_NOTE % ("Gemini" if engine == "gemini" else "transparent rules (no Gemini)"),
            "note": NOTE, "seconds": round(time.time() - t0, 1)}
