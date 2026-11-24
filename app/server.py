#!/usr/bin/env python3
"""Local web app for the NSE stock finder (DESIGN.md sections 6.2 and 7).

    python3 app/server.py                 real engine (nsetrader), opens the browser
    python3 app/server.py --mock          canned answers from app/mock/*.json (UI work, demos, tests)
    python3 app/server.py --port 9000 --no-browser

Binds to 127.0.0.1 only. Standard library only. The engine modules (nsetrader.market, .data,
.picker, .indicators) are imported lazily on each request, so the server starts and the UI works
even while they are missing; an endpoint that needs a missing module answers 503 with a JSON error.

Demo URLs in --mock mode: /?demo=swing, /?demo=intraday, /?demo=next, /?demo=none
(plus ?state=open|closed|holiday and ?theme=light|dark; without ?theme the page follows the OS
preference until the Light / Dark switch is used).
"""

import argparse
import base64
import datetime as dt
import hmac
import importlib
import json
import math
import os
import re
import secrets
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(APP_DIR)
STATIC_DIR = os.path.join(APP_DIR, "static")
MOCK_DIR = os.path.join(APP_DIR, "mock")
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")
DEFAULT_PORT = 8765
JOB_TTL_S = 30 * 60
MAX_ACTIVE_JOBS = 3
MAX_BODY = 64 * 1024

PERIODS = {"intraday": 0, "2d": 2, "1w": 5, "2w": 10, "1m": 21, "3m": 63}
# the same custom forms as picker.parse_period: Nd = N sessions, Nw = 5N, Nm = 21N (DESIGN 5 and 6.2)
CUSTOM_PERIOD_RE = re.compile(r"^([1-9][0-9]{0,2})([dwm])$")
PERIOD_UNIT_SESSIONS = {"d": 1, "w": 5, "m": 21}
MAX_CUSTOM_SESSIONS = 126
DAILY_CHART_LOOKBACK_DAYS = 730     # = picker.DAILY_LOOKBACK_DAYS, so the chart's EMAs match the pick's
REQUEST_TIMEOUT_S = 30              # a client that stops sending mid-request cannot hold a thread forever
UNIVERSES = ("nifty50", "nifty100", "nifty200", "nifty500", "all", "custom")
SYMBOL_RE = re.compile(r"^[A-Z0-9&\-]{1,20}\.NS$")
MAX_SYMBOLS = 200
JOB_ID_RE = re.compile(r"^[a-f0-9]{16}$")
CHART_INTERVALS = ("1d", "5m")
MOCK_STATES = ("open", "closed", "holiday")
STAGES = ("Universe", "Prices", "Setups", "Simulation", "Ranking")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
       "form-action 'self'")


# ----------------------------------------------------------------------------- errors and helpers

class ApiError(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status = int(status)
        self.message = message
        self.extra = extra


class InputError(ApiError):
    def __init__(self, field, message):
        super().__init__(400, message, field=field)


def optional_module(name):
    """Import nsetrader.<name> or return None. Retried on every call, so a module written while the
    server runs is picked up without a restart."""
    try:
        return importlib.import_module("nsetrader." + name)
    except Exception as exc:  # ImportError, or a half-written module raising SyntaxError etc.
        optional_module.errors[name] = "%s: %s" % (type(exc).__name__, exc)
        return None


optional_module.errors = {}


def require_module(name, what):
    mod = optional_module(name)
    if mod is None:
        raise ApiError(503, "%s is not available yet: nsetrader.%s could not be imported (%s). "
                            "Run with --mock to try the UI." % (what, name, optional_module.errors.get(name)),
                       missing="nsetrader." + name)
    return mod


def clean_json(obj):
    """Make engine output JSON-safe: dates to ISO, dataclasses/objects with to_dict, NaN/inf to None."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, (dt.datetime, dt.date, dt.time)):
        return obj.isoformat()
    if hasattr(obj, "to_dict"):
        return clean_json(obj.to_dict())
    if hasattr(obj, "__dataclass_fields__"):
        import dataclasses
        return clean_json(dataclasses.asdict(obj))
    return str(obj)


def read_json_file(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


_HOME = os.path.expanduser("~")
_ABS_USER_PATH = re.compile(r"(?:/Users|/home)/[^/\s'\"]+")


def scrub_paths(text):
    """Keep local paths (project folder, home folder, user name) out of messages shown in the page."""
    s = str(text)
    s = s.replace(PROJECT_ROOT + os.sep, "").replace(PROJECT_ROOT, ".")
    if _HOME and _HOME not in ("/", ""):
        s = s.replace(_HOME, "~")
    return _ABS_USER_PATH.sub("~", s)


# ----------------------------------------------------------------------------- input validation

_MONEY_WORDS = (("crore", 1e7), ("cr", 1e7), ("lakhs", 1e5), ("lakh", 1e5), ("lac", 1e5), ("l", 1e5),
                ("thousand", 1e3), ("k", 1e3))


def _money_text(txt):
    """'30k', '5L', '2.5 lakh', '1cr', 'Rs 30,000' -> float (the forms picker.parse_money accepts)."""
    s = txt.strip().lower().replace("₹", "").replace(",", "").replace("_", "").strip()
    s = re.sub(r"^(rs\.?|inr|rupees?)\s*", "", s).strip()
    s = re.sub(r"\s*(rupees?|rs\.?|inr)$", "", s).strip()
    for word, mult in _MONEY_WORDS:
        if re.match(r"^[0-9]*\.?[0-9]+\s*%s$" % word, s):
            return float(s[: -len(word)].strip()) * mult
    return float(s)


def _number(value, field, label, money=False):
    if isinstance(value, bool) or value is None:
        raise InputError(field, "%s is required and must be a number." % label)
    if isinstance(value, str):
        try:
            value = _money_text(value) if money else float(
                value.replace(",", "").replace("₹", "").replace("%", "").strip())
        except ValueError:
            raise InputError(field, "%s must be a number, not %r." % (label, value[:40]))
    if not isinstance(value, (int, float)):
        raise InputError(field, "%s must be a number." % label)
    value = float(value)
    if not math.isfinite(value):
        raise InputError(field, "%s must be a finite number." % label)
    return value


def normalize_symbol(raw):
    s = str(raw).strip().upper()
    if not s:
        return None
    if s.endswith(".NS"):
        pass
    elif "." in s:
        raise InputError("symbols", "%s is not an NSE symbol: use the .NS form (for example RELIANCE.NS)." % s[:24])
    else:
        s += ".NS"
    if not SYMBOL_RE.match(s):
        raise InputError("symbols", "%s is not a valid NSE symbol (letters, digits, & and - only, then .NS)." % s[:24])
    return s


def parse_symbols(value):
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        items = re.split(r"[\s,;]+", value)
    elif isinstance(value, list):
        items = value
    else:
        raise InputError("symbols", "symbols must be a list or a comma-separated string.")
    out, seen = [], set()
    for item in items:
        if not isinstance(item, str):
            raise InputError("symbols", "each symbol must be text.")
        s = normalize_symbol(item)
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    if len(out) > MAX_SYMBOLS:
        raise InputError("symbols", "at most %d symbols at a time (got %d)." % (MAX_SYMBOLS, len(out)))
    return out or None


def period_sessions(period):
    if period in PERIODS:
        return PERIODS[period]
    m = CUSTOM_PERIOD_RE.match(period)
    if m:
        return int(m.group(1)) * PERIOD_UNIT_SESSIONS[m.group(2)]
    return None


def parse_pick_request(body):
    """Validate the POST /api/pick body. Returns the normalized dict or raises InputError."""
    if not isinstance(body, dict):
        raise InputError(None, "The request body must be a JSON object.")
    capital = _number(body.get("capital"), "capital", "Capital", money=True)
    if capital <= 0:
        raise InputError("capital", "Capital must be more than ₹0.")
    if capital > 1e11:
        raise InputError("capital", "Capital above ₹10,000 crore is not supported.")
    pct = _number(body.get("pct", body.get("target_pct")), "pct", "Target %")
    if not 0 < pct <= 50:
        raise InputError("pct", "Target % must be more than 0 and at most 50.")
    period = str(body.get("period") or "").strip().lower().replace(" ", "")
    n = period_sessions(period)
    if n is None:
        raise InputError("period", "Period must be intraday, 2d, 1w, 2w, 1m, 3m or a custom length like 7d "
                                   "(sessions), 3w (weeks of 5 sessions) or 2m (months of 21 sessions).")
    if period not in PERIODS and not 1 <= n <= MAX_CUSTOM_SESSIONS:
        raise InputError("period", "A custom period must be 1 to %d sessions (%s is %d)."
                         % (MAX_CUSTOM_SESSIONS, period, n))
    # risk: rupees (risk_amount) and/or % of capital (risk_pct, legacy name "risk"); rupees win in the
    # picker when both are given; neither means 1% of capital (DESIGN.md section 1)
    amount_raw = body.get("risk_amount")
    risk_amount = None
    if amount_raw not in (None, ""):
        risk_amount = _number(amount_raw, "risk_amount", "Max loss", money=True)
        if not 0 < risk_amount <= capital:
            raise InputError("risk_amount", "Max loss must be more than \u20b90 and at most your capital.")
    pct_raw = body.get("risk_pct", body.get("risk"))
    risk_pct = None
    if pct_raw not in (None, ""):
        risk_pct = _number(pct_raw, "risk_pct", "Risk %")
        if not 0 < risk_pct <= 100:
            raise InputError("risk_pct", "Risk % must be more than 0 and at most 100.")
    universe = str(body.get("universe") or "nifty200").strip().lower().replace(" ", "")
    if universe not in UNIVERSES:
        raise InputError("universe", "Universe must be one of: %s." % ", ".join(UNIVERSES))
    symbols = parse_symbols(body.get("symbols"))
    if universe == "custom" and not symbols:
        raise InputError("symbols", "Add at least one .NS symbol for a custom list.")
    return {"capital": capital, "pct": pct, "period": period, "risk_amount": risk_amount, "risk_pct": risk_pct,
            "universe": universe, "symbols": symbols}


# ----------------------------------------------------------------------------- jobs

class Job:
    def __init__(self, job_id):
        self.id = job_id
        self.state = "queued"
        self.progress = {"stage": "Queued", "done": 0, "total": 0, "message": "Waiting to start"}
        self.result = None
        self.error = None
        self.created = time.time()
        self.finished = None
        self.lock = threading.Lock()

    def set_progress(self, stage, done=0, total=0, message=""):
        with self.lock:
            if self.state == "queued":
                self.state = "running"
            self.progress = {"stage": str(stage), "done": int(done or 0), "total": int(total or 0),
                             "message": str(message or "")}

    def finish(self, result):
        with self.lock:
            self.result = result
            self.state = "done"
            self.finished = time.time()

    def fail(self, message):
        with self.lock:
            self.error = scrub_paths(message)
            self.state = "error"
            self.finished = time.time()

    def snapshot(self):
        with self.lock:
            return {"state": self.state, "progress": dict(self.progress), "result": self.result,
                    "error": self.error}


class JobRegistry:
    def __init__(self, ttl=JOB_TTL_S, max_active=MAX_ACTIVE_JOBS):
        self.ttl = ttl
        self.max_active = max_active
        self.jobs = {}
        self.lock = threading.Lock()

    def prune(self):
        now = time.time()
        with self.lock:
            for jid in [j.id for j in self.jobs.values() if j.finished and now - j.finished > self.ttl]:
                del self.jobs[jid]

    def create(self):
        self.prune()
        with self.lock:
            active = sum(1 for j in self.jobs.values() if j.state in ("queued", "running"))
            if active >= self.max_active:
                raise ApiError(429, "%d searches are already running; wait for one to finish." % active)
            job = Job(secrets.token_hex(8))
            self.jobs[job.id] = job
            return job

    def get(self, job_id):
        self.prune()
        with self.lock:
            return self.jobs.get(job_id)


def run_real_pick(job, params):
    picker = optional_module("picker")
    if picker is None:
        job.fail("The engine (nsetrader.picker) is not available: %s" % optional_module.errors.get("picker"))
        return

    def progress(stage, done=0, total=0, message=""):
        job.set_progress(stage, done, total, message)

    universe = params["universe"]
    if universe == "custom":
        universe = "nifty200"  # ignored by the picker when symbols are given
    try:
        job.set_progress("Universe", 0, 0, "Starting")
        result = picker.pick(capital=params["capital"], target_pct=params["pct"], period=params["period"],
                             risk_amount=params["risk_amount"], risk_pct=params["risk_pct"], universe=universe,
                             symbols=params["symbols"], progress=progress)
        job.finish(clean_json(result))
    except Exception as exc:
        traceback.print_exc()
        job.fail("%s: %s" % (type(exc).__name__, exc))


def mock_pick_file(params, state):
    if params["symbols"] and any("NONE" in s for s in params["symbols"]):
        return "pick_no_result.json"
    if params["period"] == "intraday":
        return "pick_next_session.json" if state in ("closed", "holiday") else "pick_intraday.json"
    return "pick_swing.json"


MOCK_NAMES = ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "BHARTIARTL", "SBIN", "LT", "ITC", "AXISBANK",
              "KOTAKBANK", "BAJFINANCE", "HCLTECH", "MARUTI", "SUNPHARMA", "TITAN", "ULTRACEMCO", "NTPC", "TECHM",
              "M&M", "BAJAJ-AUTO", "BSE", "INDIGO", "TRENT", "DRREDDY", "GRASIM", "CIPLA", "SHRIRAMFIN", "BEL",
              "HINDALCO", "JSWSTEEL", "TATASTEEL", "POWERGRID", "COALINDIA", "ONGC", "ASIANPAINT", "NESTLEIND"]


def run_mock_pick(job, params, state, delay):
    """Staged progress over about `delay` seconds, then the canned result."""
    name = mock_pick_file(params, state)
    result = read_json_file(os.path.join(MOCK_DIR, name))
    sc = result.get("scanned") or {}
    universe = int(sc.get("universe") or 50)
    uni = str(result.get("inputs", {}).get("universe") or "nifty200")
    uni = "the custom" if params["symbols"] else uni.upper().replace("NIFTY", "NIFTY ")
    plan = [("Universe", 1, 0.08, "Loading %s list" % uni),
            ("Prices", max(1, int(sc.get("with_data") or universe)), 0.42, "Bars"),
            ("Setups", max(1, int(sc.get("liquid") or universe)), 0.2, "Checking setups"),
            ("Simulation", max(1, int(sc.get("simulated") or 5)), 0.22, "Simulating 3,000 paths"),
            ("Ranking", 1, 0.08, "Ranking candidates")]
    if params["symbols"]:
        names = [s[:-3] for s in params["symbols"]]
    else:
        names = MOCK_NAMES
    for stage, total, share, msg in plan:
        steps = min(total, 12)
        for k in range(1, steps + 1):
            done = max(1, round(total * k / steps))
            sym = names[(done * 7 + len(stage)) % len(names)] + ".NS"
            text = msg if stage in ("Universe", "Ranking") else "%s · %s" % (msg, sym)
            if stage == "Prices":
                text = "%s bars · %s" % ("5-minute" if params["period"] == "intraday" else "Daily", sym)
            job.set_progress(stage, done, total, text)
            time.sleep(delay * share / steps)
    job.finish(result)


# ----------------------------------------------------------------------------- chart helpers

def ema_local(values, n):
    out = [None] * len(values)
    if len(values) < n:
        return out
    s = sum(values[:n]) / n
    out[n - 1] = s
    a = 2.0 / (n + 1)
    for i in range(n, len(values)):
        s = values[i] * a + s * (1 - a)
        out[i] = s
    return out


def vwap_local(t, h, l, c, v):
    out, pv, vv, day = [], 0.0, 0.0, None
    for i in range(len(t)):
        d = dt.datetime.fromtimestamp(t[i], IST).date()
        if d != day:
            pv = vv = 0.0
            day = d
        tp = (h[i] + l[i] + c[i]) / 3.0
        vol = max(0, v[i] or 0)
        pv += tp * vol
        vv += vol
        out.append(pv / vv if vv else tp)
    return out


def ema_series(values, n):
    ind = optional_module("indicators")
    fn = getattr(ind, "ema", None) if ind else None
    if fn:
        try:
            out = list(fn(values, n))
            if len(out) == len(values):
                return out
        except Exception:
            pass
    return ema_local(values, n)


def chart_from_series(series, symbol, interval, bars):
    t = list(series.t)
    o, h, l, c, v = list(series.o), list(series.h), list(series.l), list(series.c), list(series.v)
    n = len(t)
    if n == 0:
        raise ApiError(502, "No bars for %s (%s)." % (symbol, interval))
    emas = {k: ema_series(c, k) for k in (20, 50, 200)}
    vw = vwap_local(t, h, l, c, v) if interval != "1d" else None
    start = max(0, n - bars)
    out_bars = []
    ov = {"ema20": [], "ema50": [], "ema200": [], "vwap": []}
    for i in range(start, n):
        if interval == "1d":
            tm = dt.datetime.fromtimestamp(t[i], IST).date().isoformat()
        else:
            tm = int(t[i]) + 19800
        out_bars.append({"time": tm, "open": o[i], "high": h[i], "low": l[i], "close": c[i],
                         "volume": max(0, int(v[i] or 0))})
        for k in (20, 50, 200):
            x = emas[k][i]
            if x is not None and math.isfinite(x):
                ov["ema%d" % k].append({"time": tm, "value": round(x, 2)})
        if vw is not None:
            ov["vwap"].append({"time": tm, "value": round(vw[i], 2)})
    return {"symbol": symbol, "interval": interval, "provider": getattr(series, "provider", "unknown"),
            "bars": out_bars, "overlays": ov}


def slice_chart(doc, bars):
    out = dict(doc)
    out["bars"] = doc["bars"][-bars:]
    if out["bars"]:
        first = out["bars"][0]["time"]
        out["overlays"] = {k: [p for p in v if p["time"] >= first] for k, v in doc.get("overlays", {}).items()}
    return out


def mock_chart_name(symbol, interval):
    return "chart_%s_%s.json" % (re.sub(r"[^A-Z0-9\-]", lambda m: "_and_" if m.group(0) == "&" else "_",
                                        symbol[:-3]), interval)


# ----------------------------------------------------------------------------- ticker (NIFTY 50 strip)

TICKER_INDEX = "NIFTY 50"
TICKER_UNIVERSE = "nifty50"
TICKER_SPARK = 40
TICKER_TTL_OPEN_S = 120
TICKER_TTL_CLOSED_S = 15 * 60


def _r2(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, 2) if math.isfinite(x) else None


def _pct(a, b):
    a, b = _r2(a), _r2(b)
    if a is None or not b:
        return None
    return round((a / b - 1) * 100, 2)


def ticker_index_entry(series, name=TICKER_INDEX, n=TICKER_SPARK):
    """Last close, change and the last n daily candles of an index Series (None if too short)."""
    if series is None or len(series) < 2:
        return None
    c = list(series.c)
    last, prev = c[-1], c[-2]
    start = max(0, len(series) - n)
    candles = []
    for i in range(start, len(series)):
        candles.append({"d": series.date(i).isoformat(), "o": _r2(series.o[i]), "h": _r2(series.h[i]),
                        "l": _r2(series.l[i]), "c": _r2(series.c[i])})
    return {"name": name, "last": _r2(last), "prev_close": _r2(prev), "change": _r2(last - prev),
            "change_pct": _pct(last, prev), "as_of": series.date(len(series) - 1).isoformat(),
            "provider": getattr(series, "provider", None), "spark": [k["c"] for k in candles],
            "candles": candles, "live": not getattr(series, "last_bar_complete", True)}


def ticker_movers(rows):
    """rows: [(symbol, last, prev_close, as_of)] -> movers in the given order, without bad rows."""
    out = []
    for sym, last, prev, as_of in rows:
        chg = _pct(last, prev)
        if _r2(last) is None or chg is None:
            continue
        out.append({"symbol": sym, "last": _r2(last), "prev_close": _r2(prev), "change_pct": chg, "as_of": as_of})
    return out


def ticker_breadth(movers):
    adv = sum(1 for m in movers if m["change_pct"] > 0)
    dec = sum(1 for m in movers if m["change_pct"] < 0)
    return {"advances": adv, "declines": dec, "unchanged": len(movers) - adv - dec, "of": len(movers)}


def build_ticker(data, symbols_mod, market=None):
    """The /api/ticker document from the real data layer: NIFTY 50 daily (index_series) and the NIFTY 50
    constituents' last close vs the previous close. Uses one NSE bhavcopy file when the network is in
    play, the daily bars (get_many) under $NSETRADER_FIXTURES or when the bhavcopy fails."""
    notes = []
    index = None
    try:
        index = ticker_index_entry(data.index_series(TICKER_INDEX, "1d", 120), TICKER_INDEX)
    except Exception as exc:
        notes.append("%s unavailable: %s" % (TICKER_INDEX, exc))
    if index is None and not notes:
        notes.append("%s unavailable from every source" % TICKER_INDEX)
    try:
        members = [u["symbol"] for u in symbols_mod.universe(TICKER_UNIVERSE)]
    except Exception as exc:
        members = []
        notes.append("NIFTY 50 list unavailable: %s" % exc)
    # a daily bar still forming means the session is live: then every row must come from the same live
    # daily bars (the bhavcopy only has the last close)
    live = bool(index) and index.get("live")
    rows, provider = [], None
    if members and not live and not os.environ.get("NSETRADER_FIXTURES"):
        try:
            bhav = data.latest_bhavcopy()
            for sym in members:
                r = bhav.get(symbols_mod.nse_code(sym))
                if r:
                    rows.append((sym, r.get("close"), r.get("prev_close"), str(r.get("date") or "")))
            provider = "nse-bhavcopy"
        except Exception as exc:
            notes.append("NSE bhavcopy unavailable (%s); used daily bars" % type(exc).__name__)
            rows = []
    if members and not rows:
        got = data.get_many(members, "1d", 15, workers=8)
        for sym in members:
            s = got.get(sym)
            if s is None or isinstance(s, Exception) or len(s) < 2:
                continue
            rows.append((sym, s.c[-1], s.c[-2], s.date(len(s) - 1).isoformat()))
            provider = provider or getattr(s, "provider", None)
    movers = ticker_movers(rows)
    status = None
    if market is not None:
        try:
            status = market.session_status()
        except Exception:
            status = None
    return {"generated_at": dt.datetime.now(IST).isoformat(timespec="seconds"),
            "as_of": (index or {}).get("as_of") or (movers[0]["as_of"] if movers else None),
            "intraday": bool(live), "delayed": True, "universe": TICKER_UNIVERSE,
            "indices": [index] if index else [], "movers": movers, "breadth": ticker_breadth(movers),
            "providers": sorted({p for p in [(index or {}).get("provider"), provider] if p}),
            "state": (status or {}).get("state"), "notes": notes}


# ----------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "nsetrader-app/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT_S

    # ---- plumbing
    def log_message(self, fmt, *args):
        if self.server.verbose:
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _declares_body(self):
        """True when the request says a body follows (Content-Length > 0, a bad length or any
        Transfer-Encoding). Until read_body() has consumed it, those bytes must never be parsed as
        another request on this keep-alive connection (request smuggling past the Origin check)."""
        if self.headers.get("Transfer-Encoding"):
            return True
        raw = (self.headers.get("Content-Length") or "").strip()
        if not raw:
            return False
        try:
            return int(raw) != 0
        except ValueError:
            return True

    def _send(self, status, body, ctype, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if getattr(self, "body_pending", False):
            # answered before the body was read (403 Origin, 405, 413, 415, 400): drop the connection
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj):
        body = json.dumps(clean_json(obj), ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8",
                   {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})

    def send_error_json(self, status, message, **extra):
        payload = {"error": scrub_paths(message)}
        payload.update(extra)
        self.send_json(status, payload)

    def access_ok(self):
        """Optional shared access key ($NSETRADER_ACCESS_KEY): HTTP Basic auth, any user name, the key
        as the password. Meant for a hosted copy (Vercel), which is public by default."""
        key = os.environ.get("NSETRADER_ACCESS_KEY", "")
        if not key:
            return True
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.lower().startswith("basic "):
            return False
        try:
            user_pass = base64.b64decode(auth.split(None, 1)[1], validate=True).decode("utf-8")
        except Exception:
            return False
        given = user_pass.split(":", 1)[1] if ":" in user_pass else ""
        return hmac.compare_digest(given.encode("utf-8"), key.encode("utf-8"))

    def host_ok(self):
        if getattr(self.server, "hosted", False):
            # hosted (Vercel): the platform routes by Host; the DNS-rebinding guard only matters on 127.0.0.1
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True
        port = self.server.server_address[1]
        allowed = {"127.0.0.1:%d" % port, "localhost:%d" % port, "[::1]:%d" % port}
        if port == 80:
            allowed |= {"127.0.0.1", "localhost"}
        return host in allowed

    def origin_ok(self):
        """A state-changing request must come from this page: a foreign Origin, or a browser's
        Sec-Fetch-Site saying another site sent it, is refused (CSRF from any web page)."""
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site in ("cross-site", "same-site"):
            return False
        origin = self.headers.get("Origin")
        if not origin:
            return True
        if getattr(self.server, "hosted", False):
            netloc = urllib.parse.urlsplit(origin.strip()).netloc.lower()
            hosts = {(self.headers.get(h) or "").strip().lower() for h in ("Host", "X-Forwarded-Host")}
            hosts |= {h.strip().lower() for h in os.environ.get("NSETRADER_ALLOWED_HOSTS", "").split(",")}
            hosts.discard("")
            return netloc in hosts or site == "same-origin"
        port = self.server.server_address[1]
        return origin.lower() in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port)

    def dispatch(self, method):
        self.body_pending = self._declares_body()
        try:
            if not self.access_ok():
                return self._send(401, b"Sign in with this app's access key (any user name, the key as the password).\n",
                                  "text/plain; charset=utf-8",
                                  {"WWW-Authenticate": 'Basic realm="nsetrader", charset="UTF-8"', "Cache-Control": "no-store"})
            if not self.host_ok():
                raise ApiError(403, "Unexpected Host header; open the app at http://127.0.0.1:%d/"
                               % self.server.server_address[1])
            if method not in ("GET", "HEAD", "OPTIONS") and not self.origin_ok():
                # checked before anything else; the unread body is dropped with the connection
                raise ApiError(403, "Cross-site requests are not allowed.")
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path.startswith("/api/"):
                self.route_api(method, path, query)
            elif method in ("GET", "HEAD"):
                self.route_static(path)
            else:
                raise ApiError(405, "Method not allowed.")
        except ApiError as exc:
            if self.path.startswith("/api/") or exc.status in (400, 403, 405, 429, 503):
                self.send_error_json(exc.status, exc.message, **exc.extra)
            else:
                self._send(exc.status, (exc.message + "\n").encode("utf-8"), "text/plain; charset=utf-8",
                           {"Cache-Control": "no-store"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            traceback.print_exc()
            try:
                self.send_error_json(500, "Internal error: %s" % type(exc).__name__)
            except Exception:
                pass

    def do_GET(self):
        self.dispatch("GET")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_OPTIONS(self):
        self.dispatch("OPTIONS")

    # ---- static
    def route_static(self, path):
        if path in ("/", "/index.html"):
            rel = "index.html"
        elif path == "/favicon.ico":
            rel = "favicon.svg"
        elif path.startswith("/static/"):
            rel = urllib.parse.unquote(path[len("/static/"):])
        else:
            raise ApiError(404, "Not found.")
        if "\x00" in rel or "\\" in rel or rel.startswith("/") or any(p in ("..", "") for p in rel.split("/")):
            raise ApiError(404, "Not found.")
        full = os.path.realpath(os.path.join(STATIC_DIR, rel))
        root = os.path.realpath(STATIC_DIR)
        if os.path.commonpath([full, root]) != root or not os.path.isfile(full):
            raise ApiError(404, "Not found.")
        ext = os.path.splitext(full)[1].lower()
        ctype = CONTENT_TYPES.get(ext)
        if ctype is None:
            raise ApiError(404, "Not found.")
        with open(full, "rb") as f:
            body = f.read()
        extra = {"Cache-Control": "no-cache"}
        if ext == ".html":
            extra["Content-Security-Policy"] = CSP
        self._send(200, body, ctype, extra)

    # ---- api
    def route_api(self, method, path, query):
        if path == "/api/status" and method in ("GET", "HEAD"):
            return self.api_status(query)
        if path == "/api/pick":
            if method != "POST":
                raise ApiError(405, "Use POST for /api/pick.")
            return self.api_pick(query)
        if path.startswith("/api/job/") and method in ("GET", "HEAD"):
            return self.api_job(path[len("/api/job/"):])
        if path == "/api/chart" and method in ("GET", "HEAD"):
            return self.api_chart(query)
        if path == "/api/holidays" and method in ("GET", "HEAD"):
            return self.api_holidays(query)
        if path == "/api/ticker" and method in ("GET", "HEAD"):
            return self.api_ticker(query)
        if path in ("/api/status", "/api/chart", "/api/holidays", "/api/ticker") or path.startswith("/api/job/"):
            raise ApiError(405, "Method not allowed.")
        raise ApiError(404, "Unknown API path %s." % path[:60])

    def mock_state(self, query):
        state = (query.get("state") or [self.server.mock_state])[0].strip().lower()
        if state not in MOCK_STATES:
            raise InputError("state", "state must be one of: %s." % ", ".join(MOCK_STATES))
        return state

    def api_status(self, query):
        if self.server.mock:
            state = self.mock_state(query)
            doc = read_json_file(os.path.join(MOCK_DIR, "status_%s.json" % state))
            # let the mock clock run from the captured moment
            elapsed = time.time() - self.server.started
            now = dt.datetime.fromisoformat(doc["now"]) + dt.timedelta(seconds=elapsed)
            doc["now"] = now.isoformat(timespec="seconds")
            if doc.get("minutes_to_flat_by") is not None:
                doc["minutes_to_flat_by"] = max(0, int(doc["minutes_to_flat_by"] - elapsed // 60))
            doc["mock"] = True
            doc["engine_ready"] = True
            return self.send_json(200, doc)
        market = require_module("market", "The market calendar")
        try:
            doc = clean_json(market.session_status())
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(500, "market.session_status() failed: %s: %s" % (type(exc).__name__, exc))
        data = optional_module("data")
        providers = {}
        if data is not None and hasattr(data, "provider_health"):
            try:
                providers = clean_json(data.provider_health())
            except Exception as exc:
                providers = {"error": "%s: %s" % (type(exc).__name__, exc)}
        else:
            doc.setdefault("warnings", []).append("Data layer (nsetrader.data) is not available yet.")
        doc["providers"] = providers
        doc["mock"] = False
        doc["engine_ready"] = optional_module("picker") is not None
        return self.send_json(200, doc)

    def read_body(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "Send the request as application/json.")
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(411, "Send the body with a Content-Length (no Transfer-Encoding).")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "Bad Content-Length.")
        if length <= 0:
            raise InputError(None, "The request body is empty.")
        if length > MAX_BODY:
            raise ApiError(413, "The request body is too large.")
        raw = self.rfile.read(length)
        self.body_pending = len(raw) != length      # a short read leaves the stream unusable
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise InputError(None, "The request body is not valid JSON.")

    def api_pick(self, query):
        if not self.origin_ok():          # also checked in dispatch() for every non-GET method
            raise ApiError(403, "Cross-site requests are not allowed.")
        params = parse_pick_request(self.read_body())
        if self.server.mock:
            state = self.mock_state(query)
            job = self.server.jobs.create()
            target, args = run_mock_pick, (job, params, state, self.server.mock_delay)
        else:
            require_module("picker", "The engine")
            job = self.server.jobs.create()
            target, args = run_real_pick, (job, params)
        if getattr(self.server, "hosted", False):
            # serverless (Vercel): nothing may run between requests, and the next request can land on
            # another instance, so the search runs inside this request and the answer carries the result
            target(*args)
            snap = job.snapshot()
            snap["job_id"] = job.id
            return self.send_json(200, snap)
        threading.Thread(target=target, args=args, name="pick-" + job.id, daemon=True).start()
        return self.send_json(200, {"job_id": job.id})

    def api_job(self, job_id):
        if not JOB_ID_RE.match(job_id):
            raise ApiError(404, "Unknown job id.")
        job = self.server.jobs.get(job_id)
        if job is None:
            raise ApiError(404, "Unknown or expired job (results are kept for 30 minutes).")
        return self.send_json(200, job.snapshot())

    def api_chart(self, query):
        raw_sym = (query.get("symbol") or [""])[0]
        if not raw_sym.strip():
            raise InputError("symbol", "symbol is required (for example TCS.NS).")
        try:
            symbol = normalize_symbol(raw_sym)
        except InputError as exc:
            raise InputError("symbol", exc.message)
        interval = (query.get("interval") or ["1d"])[0].strip().lower()
        if interval not in CHART_INTERVALS:
            raise InputError("interval", "interval must be 1d or 5m.")
        try:
            bars = int((query.get("bars") or ["180"])[0])
        except ValueError:
            raise InputError("bars", "bars must be a whole number.")
        if not 10 <= bars <= 2000:
            raise InputError("bars", "bars must be between 10 and 2000.")
        if self.server.mock:
            path = os.path.join(MOCK_DIR, mock_chart_name(symbol, interval))
            if not os.path.isfile(path):
                raise ApiError(404, "No mock chart for %s (%s)." % (symbol, interval), symbol=symbol)
            return self.send_json(200, slice_chart(read_json_file(path), bars))
        data = require_module("data", "The data layer")
        if interval == "1d":
            # the picker's own 2 years, so EMA 20/50/200 (seeded from their first SMA) print the same
            # values on the chart as in the pick's "Why this stock"; longer only for very long charts
            lookback = max(DAILY_CHART_LOOKBACK_DAYS, int((bars + 220) * 1.5) + 10) if bars > 300 \
                else DAILY_CHART_LOOKBACK_DAYS
        else:
            lookback = int(math.ceil((bars + 220) / 75.0) * 1.6) + 4
        try:
            series = data.get_series(symbol, interval, lookback)
        except Exception as exc:
            raise ApiError(502, "No %s chart data for %s from the data providers: %s"
                           % ("daily" if interval == "1d" else "5-minute", symbol, exc), symbol=symbol)
        return self.send_json(200, chart_from_series(series, symbol, interval, bars))

    def api_ticker(self, query):
        """The NIFTY 50 strip: index close and change, breadth, the constituents' last close (DESIGN 6.2)."""
        if self.server.mock:
            # the open-market sample is the 23 Nov 10:10 snapshot; closed / holiday show the 23 Nov close
            name = "ticker_open.json" if self.mock_state(query) == "open" else "ticker.json"
            doc = read_json_file(os.path.join(MOCK_DIR, name))
            doc["mock"] = True
            return self.send_json(200, doc)
        data = require_module("data", "The data layer")
        syms = require_module("symbols", "The symbol lists")
        market = optional_module("market")
        srv = self.server
        with srv.ticker_lock:
            ttl = TICKER_TTL_CLOSED_S
            if market is not None:
                try:
                    if market.session_status().get("state") in ("open", "pre_open"):
                        ttl = TICKER_TTL_OPEN_S
                except Exception:
                    pass
            hit = srv.ticker_cache
            if hit is None or time.time() - hit[0] > ttl:
                try:
                    doc = clean_json(build_ticker(data, syms, market))
                except Exception as exc:
                    traceback.print_exc()
                    if hit is None:
                        raise ApiError(502, "No index data: %s: %s" % (type(exc).__name__, exc))
                    doc = dict(hit[1], stale=True)
                else:
                    srv.ticker_cache = (time.time(), doc)
            else:
                doc = hit[1]
        doc = dict(doc)
        doc["mock"] = False
        return self.send_json(200, doc)

    def api_holidays(self, query):
        raw_year = (query.get("year") or [""])[0].strip()
        if raw_year:
            if not re.match(r"^\d{4}$", raw_year):
                raise InputError("year", "year must be four digits, like 2026.")
            year = int(raw_year)
        else:
            year = dt.datetime.now(IST).year
        if not 2000 <= year <= 2100:
            raise InputError("year", "year must be between 2000 and 2100.")
        if self.server.mock:
            path = os.path.join(PROJECT_ROOT, "nsetrader", "data", "nse_holidays.json")
            if not os.path.isfile(path):
                path = os.path.join(MOCK_DIR, "holidays.json")
            doc = read_json_file(path)
            rows = doc.get("years", {}).get(str(year))
            known = rows is not None
            hol = [(dt.date.fromisoformat(r["date"]), r["name"]) for r in rows or []]
        else:
            market = require_module("market", "The market calendar")
            try:
                known = year in set(market.known_years())
                hol = sorted(market.holidays(year).items())
            except Exception as exc:
                raise ApiError(500, "market.holidays() failed: %s: %s" % (type(exc).__name__, exc))
        out = []
        for d, name in hol:
            if isinstance(d, str):
                d = dt.date.fromisoformat(d)
            out.append({"date": d.isoformat(), "name": name, "weekday": d.strftime("%A")})
        doc = {"year": year, "known": bool(known), "holidays": out}
        if not known:
            doc["warning"] = "NSE has not published the %d holiday list yet" % year
        return self.send_json(200, doc)


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, mock=False, mock_delay=4.0, mock_state="open", verbose=False):
        super().__init__(addr, Handler)
        self.mock = mock
        self.mock_delay = float(mock_delay)
        self.mock_state = mock_state
        self.verbose = verbose
        self.jobs = JobRegistry()
        self.started = time.time()
        self.ticker_cache = None            # (fetched_at, /api/ticker doc)
        self.ticker_lock = threading.Lock()

    def handle_error(self, request, client_address):
        # a browser or client dropping a keep-alive connection is normal; anything else is logged
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def make_server(port=DEFAULT_PORT, mock=False, mock_delay=4.0, mock_state="open", verbose=False):
    """Build (not start) the server on 127.0.0.1. port=0 picks a free port."""
    return AppServer(("127.0.0.1", port), mock=mock, mock_delay=mock_delay, mock_state=mock_state,
                     verbose=verbose)


def main(argv=None):
    ap = argparse.ArgumentParser(description="NSE stock finder: local web app (127.0.0.1 only).")
    ap.add_argument("--mock", action="store_true", help="serve app/mock/*.json instead of running the engine")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="port (default %d)" % DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--mock-delay", type=float, default=4.0, help="seconds a mock search takes (default 4)")
    ap.add_argument("--mock-state", choices=MOCK_STATES, default="open",
                    help="market state the mock reports when the page does not ask (default open)")
    ap.add_argument("--verbose", action="store_true", help="log every request")
    args = ap.parse_args(argv)
    if not 0 <= args.port <= 65535:
        ap.error("port must be 0-65535")
    try:
        httpd = make_server(args.port, mock=args.mock, mock_delay=args.mock_delay, mock_state=args.mock_state,
                            verbose=args.verbose)
    except OSError as exc:
        sys.stderr.write("Cannot listen on 127.0.0.1:%d (%s). Is it already running? Try --port.\n"
                         % (args.port, exc.strerror or exc))
        return 2
    url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    mode = "mock data" if args.mock else "live engine"
    print("NSE stock finder (%s) on %s  - Ctrl+C to stop" % (mode, url), flush=True)
    if not args.mock:
        missing = [m for m in ("market", "data", "picker") if optional_module(m) is None]
        if missing:
            print("  note: nsetrader.%s not importable yet; those endpoints answer 503 (try --mock)"
                  % ", nsetrader.".join(missing), flush=True)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
