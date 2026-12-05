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
The "Analyze a stock" tab in --mock mode (DESIGN 10; samples built by app/mock/build_analysis.py):
/#analyze/RELIANCE.NS, /#analyze/M%26M.NS, /#analyze/tata%20motors (two listings: the choice screen),
/#analyze/qqxqzz (not found), /#analyze/ETERNAL.NS (no sample: the error screen). The result chart's SMC
overlay (first screen) reads app/mock/smc_<SYM>_<interval>.json through /api/chart?smc=1.
US analysis (docs/design/analysts.md): /#analyze/us/AAPL (app/mock/us_analysis_AAPL.json); GET /api/us-search ranks
the S&P 100 offline in --mock mode.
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
HOLDINGS_IMPORT_MAX_BODY = 3 * 1024 * 1024     # a 2 MB broker file as base64 (docs/design/holdings.md §6)
HOLDINGS_TTL_OPEN_S = 60                       # a portfolio's view is re-priced every minute during the session
HOLDINGS_TTL_CLOSED_S = 900
HOLDINGS_BUDGET_S = 90
HOLDINGS_TARGETS_TTL_S = 6 * 3600              # broker targets change a few times a month
HOLDINGS_TARGETS_BUDGET_S = 90                 # broker targets and fundamentals (the long-term profile) per stock
# the two kinds of portfolio (docs/design/holdings.md §11): India (NSE, rupees) and US (NYSE / Nasdaq, dollars), each
# with its own store keys, view module and routes; never added together
HOLDINGS_MARKETS = {
    "nse": {"api": "/api/holdings", "store": "holdingsstore", "view": "holdings", "seed": "holdings_sample.json",
            "edit": "#holdings/%s/edit/%s", "attr": "holdings_store", "cache": "", "currency": "INR"},
    "us": {"api": "/api/us-holdings", "store": "us.holdings", "view": "us.holdings", "seed": "us_holdings_sample.json",
           "edit": "#holdings/us/%s/edit/%s", "attr": "us_holdings_store", "cache": "us:", "currency": "USD"},
}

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
CHART_INTERVALS = ("1d", "5m", "15m", "60m")
BARS_PER_SESSION = {"5m": 75, "15m": 25, "60m": 7}
MOCK_STATES = ("open", "closed", "holiday")
STAGES = ("Universe", "Prices", "Setups", "Simulation", "Ranking")
# the "Analyze a stock" tab (DESIGN 10)
ANALYZE_STAGES = ("Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "News", "Big money", "Analysts",
                  "Verdict", "Summary")
ANALYZE_HORIZONS = ("general", "1d", "1w", "2w", "1m", "3m", "6m", "1y", "3y", "5y")   # NSE time frames (DESIGN 10.12)
ANALYZE_ODDS_HORIZONS = ("1d", "1w", "2w", "1m", "3m")                        # the odds stop at 3 months
US_ANALYZE_HORIZONS = ANALYZE_ODDS_HORIZONS                                   # US: its odds' horizons only
MAX_QUERY_LEN = 60
SEARCH_LIMIT_MAX = 20
# news, news-picks, live check, US (phase 2: docs/design/news.md, livecheck.md, us.md)
NEWS_TTL_S = 10 * 60                # GET /api/news is cached in the server for 10 minutes
HEATMAP_TTL_OPEN_S = 120            # GET /api/heatmap and /api/us-heatmap: cached 2 minutes in a session,
HEATMAP_TTL_CLOSED_S = 15 * 60      # 15 minutes otherwise (docs/design/heatmap.md §7)
ORDERFLOW_TTL_OPEN_S = 300           # GET /api/orderflow: 5 minutes in a session (1-minute bars move),
ORDERFLOW_TTL_CLOSED_S = 30 * 60      # 30 minutes otherwise (docs/design/orderflow.md)
HEATMAP_UNIVERSES = ("nifty50", "nifty100", "nifty200", "nifty500")
US_HEATMAP_UNIVERSES = ("sp100", "us500")
HEATMAP_PERIODS = ("1d", "1w", "1m", "3m", "6m", "ytd", "1y")
HEATMAP_SECTORS = ("NIFTY BANK", "NIFTY PRIVATE BANK", "NIFTY PSU BANK", "NIFTY FINANCIAL SERVICES", "NIFTY IT",
                   "NIFTY AUTO", "NIFTY PHARMA", "NIFTY HEALTHCARE INDEX", "NIFTY FMCG", "NIFTY METAL", "NIFTY ENERGY",
                   "NIFTY OIL & GAS", "NIFTY POWER", "NIFTY REALTY", "NIFTY MEDIA", "NIFTY CAPITAL GOODS",
                   "NIFTY INFRASTRUCTURE", "NIFTY TELECOMMUNICATIONS", "NIFTY CONSUMER SERVICES",
                   "NIFTY INDIA CONSUMPTION", "NIFTY INDIA DEFENCE", "NIFTY PSE", "NIFTY COMMODITIES",
                   "NIFTY MIDCAP 100", "NIFTY SMALLCAP 100")   # = nsetrader.heatmap.SECTOR_INDICES
US_HEATMAP_SECTORS = ("XLK", "XLC", "XLY", "XLP", "XLF", "XLV", "XLI", "XLE", "XLB", "XLU", "XLRE", "QQQ")
NEWS_BUDGET_S = 20.0                # newspicks.market_news budget (inline on Vercel)
NEWS_PICKS_BUDGET_S = 60.0          # newspicks.suggest budget
NEWS_UNIVERSES = ("nifty50", "nifty100", "nifty200", "nifty500", "custom")
MAX_NEWS_SYMBOLS = 50
LIVECHECK_BUDGET_S = 15.0           # POST /api/livecheck: check_many's budget ("re-check now")
MAX_LIVECHECK_PICKS = 10
US_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9]{0,5}(\.[A-Z])?$")
MAX_US_SYMBOLS = 50
US_SIGNALS = ("fundamentals", "copycat", "news")
US_HOSTED_DEADLINE_S = 240.0
US_STAGES = ("Universe", "Prices", "Setups", "Done")
# the US half of "Analyze a stock" (docs/design/analysts.md 5)
US_ANALYZE_STAGES = ("Search", "Prices", "Technical", "SMC", "Odds", "Fundamentals", "Analysts", "13F", "News", "Verdict",
                     "Summary")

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


_KEYLIKE = re.compile(r"AIza[0-9A-Za-z_\-]{20,}")
_KEYPARAM = re.compile(r"(?i)((?:[?&]|\b)key=)[^&\s\"']+")
_KEYHDR = re.compile(r"(?i)(x-goog-api-key\s*[:=]\s*)[^\s,;\"']+")


def scrub_paths(text):
    """Keep local paths (project folder, home folder, user name) and anything shaped like an API key out of
    messages shown in the page."""
    s = str(text)
    s = s.replace(PROJECT_ROOT + os.sep, "").replace(PROJECT_ROOT, ".")
    if _HOME and _HOME not in ("/", ""):
        s = s.replace(_HOME, "~")
    s = _KEYLIKE.sub("[key]", s)
    s = _KEYPARAM.sub(r"\1[key]", s)
    s = _KEYHDR.sub(r"\1[key]", s)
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
    # DESIGN 10.7: "Require bullish SMC structure" (a preference, not an edge: ranking weights do not change)
    smc_filter = body.get("smc_filter", False)
    if smc_filter in (None, ""):
        smc_filter = False
    if not isinstance(smc_filter, bool):
        raise InputError("smc_filter", "smc_filter must be true or false.")
    side = parse_side_field(body.get("side"), period)
    # docs/design/strategies.md: which swing setups run ("top5" researched strategies by default)
    strategies = str(body.get("strategies") or "top5").strip().lower()
    if strategies not in STRATEGY_SETS:
        raise InputError("strategies", "Swing setups must be one of: %s." % ", ".join(STRATEGY_SETS))
    return {"capital": capital, "pct": pct, "period": period, "risk_amount": risk_amount, "risk_pct": risk_pct,
            "universe": universe, "symbols": symbols, "smc_filter": smc_filter, "side": side,
            "strategies": strategies}


STRATEGY_SETS = ("top5", "classic", "both")


SIDES = ("long", "short", "both")
SWING_SHORT_ERROR = ("Short selling is intraday only: NSE cash-market shares can be sold short only for the day (MIS) "
                     "and must be bought back before the close; a delivery (CNC) short that is not covered goes to "
                     "NSE's auction with a penalty, and this tool uses no F&O or leverage. Choose the intraday period "
                     "for a short, or side long for a swing trade.")


def parse_side_field(value, period):
    """side: long (default) | short | both (docs/design/shorts-zones.md). short with a swing period is a 400 that
    says why; both with a swing period runs long only (the picker warns)."""
    if value in (None, ""):
        return "long"
    if not isinstance(value, str):
        raise InputError("side", "Side must be long, short or both.")
    v = value.strip().lower()
    if v not in SIDES:
        raise InputError("side", "Side must be long, short or both.")
    if v == "short" and period != "intraday":
        raise InputError("side", SWING_SHORT_ERROR)
    return v


def parse_analyze_request(body):
    """Validate the POST /api/analyze body (DESIGN 10.4): {query or symbol, target_pct?, horizon?}."""
    if not isinstance(body, dict):
        raise InputError(None, "The request body must be a JSON object.")
    raw_sym, raw_q = body.get("symbol"), body.get("query")
    symbol = None
    if raw_sym not in (None, ""):
        if not isinstance(raw_sym, str):
            raise InputError("symbol", "symbol must be text, like RELIANCE.NS.")
        try:
            symbol = normalize_symbol(raw_sym)
        except InputError as exc:
            raise InputError("symbol", exc.message)
    query = None
    if raw_q not in (None, ""):
        if not isinstance(raw_q, str):
            raise InputError("query", "query must be text, like a company name.")
        query = " ".join(raw_q.split())
        if len(query) > MAX_QUERY_LEN:
            raise InputError("query", "Type at most %d characters." % MAX_QUERY_LEN)
        if any(ord(ch) < 32 for ch in query):
            raise InputError("query", "The name has control characters.")
    if not symbol and not query:
        raise InputError("query", "Type a company name or an NSE symbol, like Reliance or TCS.NS.")
    if query is not None and not symbol and len(query) < 2:
        raise InputError("query", "Type at least 2 characters.")
    target_pct = None
    if body.get("target_pct") not in (None, ""):
        target_pct = _number(body.get("target_pct"), "target_pct", "Target %")
        if not 0 < target_pct <= 50:
            raise InputError("target_pct", "Target % must be more than 0 and at most 50.")
    horizon = str(body.get("horizon") or "1w").strip().lower()
    if horizon not in ANALYZE_HORIZONS:
        raise InputError("horizon", "horizon must be one of: %s." % ", ".join(ANALYZE_HORIZONS))
    return {"query": query or symbol, "symbol": symbol, "target_pct": target_pct, "horizon": horizon}


def parse_us_analyze_request(body):
    """Validate the POST /api/us-analyze body: {query or ticker, target_pct?, horizon?} (US only)."""
    if not isinstance(body, dict):
        raise InputError(None, "The request body must be a JSON object.")
    ticker = None
    raw_t = body.get("ticker")
    if raw_t not in (None, ""):
        if not isinstance(raw_t, str):
            raise InputError("ticker", "ticker must be text, like AAPL or BRK.B.")
        t = raw_t.strip().upper().replace("/", ".")
        if "-" in t and len(t.split("-")[-1]) == 1:
            t = t.replace("-", ".")
        if not US_TICKER_RE.match(t):
            raise InputError("ticker", "“%s” is not a US ticker (letters, like AAPL or BRK.B)." % raw_t.strip()[:20])
        ticker = t
    query = None
    raw_q = body.get("query")
    if raw_q not in (None, ""):
        if not isinstance(raw_q, str):
            raise InputError("query", "query must be text, like a company name.")
        query = " ".join(raw_q.split())
        if len(query) > MAX_QUERY_LEN:
            raise InputError("query", "Type at most %d characters." % MAX_QUERY_LEN)
        if any(ord(ch) < 32 for ch in query):
            raise InputError("query", "The name has control characters.")
    if not ticker and not query:
        raise InputError("query", "Type a US company name or ticker, like Apple or AAPL.")
    target_pct = None
    if body.get("target_pct") not in (None, ""):
        target_pct = _number(body.get("target_pct"), "target_pct", "Target %")
        if not 0 < target_pct <= 50:
            raise InputError("target_pct", "Target % must be more than 0 and at most 50.")
    horizon = str(body.get("horizon") or "1w").strip().lower()
    if horizon not in US_ANALYZE_HORIZONS:
        raise InputError("horizon", "horizon must be one of: %s." % ", ".join(US_ANALYZE_HORIZONS))
    return {"query": ticker or query, "ticker": ticker, "target_pct": target_pct, "horizon": horizon}


def _int_field(value, field, label, lo, hi, default):
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise InputError(field, "%s must be a whole number." % label)
    try:
        n = int(str(value).strip()) if not isinstance(value, (int, float)) else value
    except ValueError:
        raise InputError(field, "%s must be a whole number." % label)
    if isinstance(n, float):
        if not n.is_integer():
            raise InputError(field, "%s must be a whole number." % label)
        n = int(n)
    if not lo <= n <= hi:
        raise InputError(field, "%s must be between %d and %d." % (label, lo, hi))
    return n


def parse_news_picks_request(body):
    """POST /api/news-picks: the /api/pick inputs (capital, pct or target_pct, period, risk_amount / risk_pct,
    smc_filter) plus universe (nifty50/100/200/500, or custom with symbols), top (1-20 news candidates) and
    optional symbols (at most 50)."""
    if not isinstance(body, dict):
        raise InputError(None, "The request body must be a JSON object.")
    b = dict(body)
    universe = str(b.pop("universe", None) or "nifty100").strip().lower().replace(" ", "")
    b["universe"] = "nifty200"                      # the picker runs on the news symbols, not a universe
    params = parse_pick_request(b)
    if params["symbols"]:
        universe = "custom"
    if universe not in NEWS_UNIVERSES:
        raise InputError("universe", "Universe must be one of: %s." % ", ".join(NEWS_UNIVERSES))
    if universe == "custom" and not params["symbols"]:
        raise InputError("symbols", "Add at least one .NS symbol for a custom list.")
    if params["symbols"] and len(params["symbols"]) > MAX_NEWS_SYMBOLS:
        raise InputError("symbols", "at most %d symbols for news picks (got %d)." % (MAX_NEWS_SYMBOLS,
                                                                                     len(params["symbols"])))
    params["universe"] = universe
    params["top"] = _int_field(body.get("top"), "top", "top", 1, 20, 10)
    return params


def parse_livecheck_request(body):
    """POST /api/livecheck: {"pick": <Pick>} or {"symbol", "plan"} or {"picks": [<Pick>, ...]} (at most 10);
    optional "horizon" (the result's horizon) and "mode". -> {"items": [(symbol, pick or plan, kind)], ...}."""
    if not isinstance(body, dict):
        raise InputError(None, "The request body must be a JSON object.")
    hz = body.get("horizon")
    if hz is not None and not isinstance(hz, dict):
        raise InputError("horizon", "horizon must be the result's horizon object.")
    mode = body.get("mode")
    if mode not in (None, "", "intraday", "swing"):
        raise InputError("mode", "mode must be intraday or swing.")
    items = []
    if body.get("picks") is not None:
        picks = body["picks"]
        if not isinstance(picks, list) or not picks:
            raise InputError("picks", "picks must be a non-empty list of picks.")
        if len(picks) > MAX_LIVECHECK_PICKS:
            raise InputError("picks", "at most %d picks at a time." % MAX_LIVECHECK_PICKS)
        for p in picks:
            if not isinstance(p, dict):
                raise InputError("picks", "each pick must be an object as /api/pick returns it.")
            items.append(("pick", p, None))
    elif body.get("pick") is not None:
        if not isinstance(body["pick"], dict):
            raise InputError("pick", "pick must be an object as /api/pick returns it.")
        items.append(("pick", body["pick"], None))
    elif body.get("plan") is not None:
        if not isinstance(body["plan"], dict):
            raise InputError("plan", "plan must be an object with symbol, mode, entry, stop and target.")
        raw = body.get("symbol") or body["plan"].get("symbol")
        if not raw or not isinstance(raw, str):
            raise InputError("symbol", "symbol is required (for example TCS.NS).")
        try:
            sym = normalize_symbol(raw)
        except InputError as exc:
            raise InputError("symbol", exc.message)
        items.append(("plan", body["plan"], sym))
    else:
        raise InputError("pick", "Send {\"pick\": <a pick>} or {\"symbol\": \"TCS.NS\", \"plan\": {...}}.")
    return {"items": items, "result": {"horizon": hz or {}, "mode": mode or None}}


def parse_us_pick_request(body, us_engine, us_pick):
    """POST /api/us-pick (docs/design/us.md §9): {capital_usd, target_pct, horizon, risk_usd?, risk_pct?, top?,
    universe?, symbols?, signals?}. 400 {"error", "field"} for each bad value."""
    if not isinstance(body, dict):
        raise InputError(None, "The request body must be a JSON object.")

    def money(field, label, required):
        v = body.get(field)
        if v in (None, ""):
            if required:
                raise InputError(field, "%s is required, in dollars (for example 10000 or 10k)." % label)
            return None
        if isinstance(v, bool):
            raise InputError(field, "%s must be a dollar amount." % label)
        try:
            x = us_engine.parse_money(v)
        except (ValueError, TypeError):
            raise InputError(field, "%s must be a dollar amount like 10000, 10k or $2,500.50." % label)
        if x is None or not math.isfinite(x) or x <= 0:
            raise InputError(field, "%s must be more than $0." % label)
        return float(x)
    capital = money("capital_usd", "Capital", True)
    if capital > 1e10:
        raise InputError("capital_usd", "Capital above $10 billion is not supported.")
    pct = _number(body.get("target_pct", body.get("pct")), "target_pct", "Target %")
    if not 0 < pct <= 100:
        raise InputError("target_pct", "Target % must be more than 0 and at most 100.")
    horizon = body.get("horizon") or "2w"
    if not isinstance(horizon, (str, int)) or isinstance(horizon, bool):
        raise InputError("horizon", "horizon must be text like 2d, 1w, 2w, 1m or 3m.")
    try:
        us_engine.parse_horizon(horizon.strip().lower() if isinstance(horizon, str) else horizon)
    except ValueError as exc:
        raise InputError("horizon", str(exc))
    risk_usd = money("risk_usd", "Max loss", False)
    if risk_usd is not None and risk_usd > capital:
        raise InputError("risk_usd", "Max loss must be at most your capital.")
    risk_pct = None
    if body.get("risk_pct") not in (None, ""):
        risk_pct = _number(body.get("risk_pct"), "risk_pct", "Risk %")
        if not 0 < risk_pct <= 100:
            raise InputError("risk_pct", "Risk % must be more than 0 and at most 100.")
    top = _int_field(body.get("top"), "top", "top", 1, 10, 5)
    universe = str(body.get("universe") or "sp100").strip().lower()
    if universe not in us_pick.universes():
        raise InputError("universe", "universe must be one of: %s." % ", ".join(sorted(us_pick.universes())))
    raw = body.get("symbols")
    symbols = None
    if raw not in (None, "", []):
        if isinstance(raw, str):
            parts = [x for x in re.split(r"[\s,;]+", raw) if x]
        elif isinstance(raw, list) and all(isinstance(x, str) for x in raw):
            parts = raw
        else:
            raise InputError("symbols", "symbols must be a list of tickers or text like \"AAPL, MSFT\".")
        symbols, seen = [], set()
        for t in parts:
            norm = t.strip().upper().replace("/", ".")
            if "-" in norm and len(norm.split("-")[-1]) == 1:
                norm = norm.replace("-", ".")
            if not US_TICKER_RE.match(norm):
                raise InputError("symbols", "%s is not a US ticker (letters, like AAPL or BRK.B)." % t[:16])
            if norm not in seen:
                seen.add(norm)
                symbols.append(norm)
        if len(symbols) > MAX_US_SYMBOLS:
            raise InputError("symbols", "at most %d tickers at a time (got %d)." % (MAX_US_SYMBOLS, len(symbols)))
    sig = body.get("signals")
    if sig is None:
        signals = US_SIGNALS
    else:
        if not isinstance(sig, list) or any(x not in US_SIGNALS for x in sig):
            raise InputError("signals", "signals must be a list of: %s." % ", ".join(US_SIGNALS))
        signals = tuple(dict.fromkeys(sig))
    return {"capital_usd": capital, "target_pct": pct, "horizon": horizon, "risk_usd": risk_usd,
            "risk_pct": risk_pct, "top": top, "universe": universe, "symbols": symbols, "signals": signals}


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
        extra = {}
        if params.get("smc_filter"):
            # DESIGN 10.7; passed only to a picker that takes it, so an older engine still runs
            try:
                import inspect
                if "smc_filter" in inspect.signature(picker.pick).parameters:
                    extra["smc_filter"] = True
            except (TypeError, ValueError):
                pass
        extra.update(_side_extra(picker, params))
        try:
            import inspect
            if "strategy_set" in inspect.signature(picker.pick).parameters:
                extra["strategy_set"] = params.get("strategies") or "top5"
        except (TypeError, ValueError):
            pass
        result = picker.pick(capital=params["capital"], target_pct=params["pct"], period=params["period"],
                             risk_amount=params["risk_amount"], risk_pct=params["risk_pct"], universe=universe,
                             symbols=params["symbols"], progress=progress, **extra)
        if params.get("smc_filter") and not extra and isinstance(result, dict):
            result.setdefault("warnings", []).append(
                "The SMC filter is not available in this engine yet; the search ran without it.")
        job.finish(clean_json(result))
    except Exception as exc:
        traceback.print_exc()
        job.fail("%s: %s" % (type(exc).__name__, exc))


def mock_pick_file(params, state):
    # intraday side short -> pick_intraday_short.json, side both -> pick_intraday_both.json (a mixed long/short
    # list), each when it exists (app/mock/build_shorts.py; docs/design/shorts-zones.md §6); else the long sample
    if params["symbols"] and any("NONE" in s for s in params["symbols"]):
        return "pick_no_result.json"
    side = params.get("side")
    if params["period"] == "intraday" and side in ("short", "both") and state not in ("closed", "holiday"):
        for name in (("pick_intraday_both.json",) if side == "both" else ()) + ("pick_intraday_short.json",):
            if os.path.isfile(os.path.join(MOCK_DIR, name)):
                return name
    if params["period"] == "intraday":
        return "pick_next_session.json" if state in ("closed", "holiday") else "pick_intraday.json"
    return "pick_swing.json"


MOCK_NAMES = ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "BHARTIARTL", "SBIN", "LT", "ITC", "AXISBANK",
              "KOTAKBANK", "BAJFINANCE", "HCLTECH", "MARUTI", "SUNPHARMA", "TITAN", "ULTRACEMCO", "NTPC", "TECHM",
              "M&M", "BAJAJ-AUTO", "BSE", "INDIGO", "TRENT", "DRREDDY", "GRASIM", "CIPLA", "SHRIRAMFIN", "BEL",
              "HINDALCO", "JSWSTEEL", "TATASTEEL", "POWERGRID", "COALINDIA", "ONGC", "ASIANPAINT", "NESTLEIND"]


def mock_pick_smc(result):
    """Add each Pick's "smc" block (DESIGN 10.7) from app/mock/smc_picks.json (build_analysis.py)."""
    path = os.path.join(MOCK_DIR, "smc_picks.json")
    if not os.path.isfile(path):
        return result
    table = read_json_file(path).get("picks", {})
    for p in ([result["best"]] if result.get("best") else []) + list(result.get("alternatives") or []):
        block = table.get("%s|%s" % (p.get("symbol"), result.get("mode")))
        if block:
            p["smc"] = block
    return result


def mock_smc_filter(result):
    """The picker's SMC filter on a mock result (DESIGN 10.7): a candidate whose SMC bias is not bullish is not
    eligible for best (it stays listed, with the reason); the order does not change."""
    picks = ([result["best"]] if result.get("best") else []) + list(result.get("alternatives") or [])
    for p in picks:
        bias = (p.get("smc") or {}).get("bias") or "unknown"
        if bias != "bullish":
            why = "Not eligible for the best pick: its SMC structure is %s and you asked for bullish SMC structure." % bias
            if p.get("eligible") is False and p.get("ineligible_reason"):
                p["ineligible_reason"] = p["ineligible_reason"].rstrip(". ") + "; its SMC structure is also %s." % bias
            else:
                p["ineligible_reason"] = why
            p["eligible"] = False
            p.setdefault("warnings", []).append(why)
    eligible = [p for p in picks if p.get("eligible")]
    rest = [p for p in picks if not p.get("eligible")]
    result["inputs"]["smc_filter"] = True
    result.setdefault("warnings", []).append(
        "SMC filter on: only a stock with bullish SMC structure can be the best pick. It is a preference, not an edge: "
        "SMC showed no measurable edge on NSE history, so the odds and the ranking are unchanged.")
    if eligible:
        result["best"], result["alternatives"] = eligible[0], eligible[1:] + rest
    else:
        result["best"], result["alternatives"] = None, rest
        if result.get("no_pick_reason") is None:
            result["no_pick_reason"] = ("No stock clears the bar with bullish SMC structure: the candidates that pass the "
                                        "other checks do not have a bullish SMC structure, and the others miss the bar. "
                                        "Turn the SMC filter off to see the plain ranking.")
    for k, p in enumerate(([result["best"]] if result["best"] else []) + result["alternatives"], 1):
        p["rank"] = k
    return result


def run_mock_pick(job, params, state, delay):
    """Staged progress over about `delay` seconds, then the canned result."""
    name = mock_pick_file(params, state)
    result = mock_pick_phase2(mock_pick_smc(read_json_file(os.path.join(MOCK_DIR, name))))
    result["inputs"]["smc_filter"] = False
    result["inputs"].setdefault("side", params.get("side") or "long")
    if params.get("smc_filter"):
        result = mock_smc_filter(result)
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


# ----------------------------------------------------------------------------- news, live check, US (phase 2)

def _side_extra(picker, params):
    """side= for a picker that takes it (docs/design/shorts-zones.md); "long" is the default and is not passed."""
    side = params.get("side") or "long"
    if side == "long":
        return {}
    try:
        import inspect
        if "side" in inspect.signature(picker.pick).parameters:
            return {"side": side}
    except (TypeError, ValueError):
        pass
    raise ValueError("this engine cannot plan short sales yet (picker.pick has no side)")


def _pick_extra(picker, params):
    extra = {}
    if params.get("smc_filter"):
        try:
            import inspect
            if "smc_filter" in inspect.signature(picker.pick).parameters:
                extra["smc_filter"] = True
        except (TypeError, ValueError):
            pass
    extra.update(_side_extra(picker, params))
    return extra


def no_news_symbols_reason(sug):
    c = (sug or {}).get("counts") or {}
    n = c.get("scanned_headlines")
    named = c.get("naming_universe")
    bits = []
    if n is not None:
        bits.append("%d Economic Times headline%s read" % (n, "" if n == 1 else "s"))
    if named is not None:
        bits.append("%d named a stock of the list" % named)
    tail = (" (%s)" % ", ".join(bits)) if bits else ""
    return ("The news does not point at any stock right now%s: no headline was positive and relevant enough, and no "
            "sector was tilted far enough. No trade plan was built; try again later or a wider list." % tail)


def run_real_news_picks(job, params):
    """suggest() from the news, then picker.pick() on its symbols with the same inputs (live check included)."""
    newspicks = optional_module("newspicks")
    picker = optional_module("picker")
    if newspicks is None or picker is None:
        missing = "newspicks" if newspicks is None else "picker"
        job.fail("nsetrader.%s is not available: %s" % (missing, optional_module.errors.get(missing)))
        return

    def progress(stage, done=0, total=0, message=""):
        job.set_progress(stage, done, total, message)
    try:
        job.set_progress("News", 0, 1, "Reading The Economic Times (world, India and company news)")
        uni = params["universe"] if params["universe"] != "custom" else "nifty100"
        sug = newspicks.suggest(uni, symbols=params["symbols"], top=params["top"], budget_s=NEWS_PICKS_BUDGET_S)
        sug = clean_json(sug)
        syms = list(sug.get("symbols") or [])
        job.set_progress("News", 1, 1, "%d stock%s from the news" % (len(syms), "" if len(syms) == 1 else "s"))
        out = {"kind": "news_picks", "news": sug, "pick": None, "reason": None,
               "note": sug.get("note"), "disclaimer": sug.get("disclaimer")}
        if not syms:
            out["reason"] = no_news_symbols_reason(sug)
            job.finish(out)
            return
        res = picker.pick(capital=params["capital"], target_pct=params["pct"], period=params["period"],
                          risk_amount=params["risk_amount"], risk_pct=params["risk_pct"], symbols=syms,
                          progress=progress, **_pick_extra(picker, params))
        out["pick"] = clean_json(res)
        out["disclaimer"] = res.get("disclaimer") or out["disclaimer"]
        job.finish(out)
    except Exception as exc:
        traceback.print_exc()
        job.fail("%s: %s" % (type(exc).__name__, exc))


def run_real_us_pick(job, params, hosted=False):
    try:
        us = importlib.import_module("nsetrader.us")
    except Exception as exc:
        job.fail("nsetrader.us is not available: %s: %s" % (type(exc).__name__, exc))
        return

    def progress(stage, done=0, total=0, message=""):
        job.set_progress(stage, done, total, message)
    try:
        job.set_progress("Universe", 0, 0, "Starting")
        res = us.recommend(capital_usd=params["capital_usd"], target_pct=params["target_pct"],
                           horizon=params["horizon"], risk_usd=params["risk_usd"], risk_pct=params["risk_pct"],
                           top=params["top"], universe=params["universe"], symbols=params["symbols"],
                           progress=progress, deadline_s=US_HOSTED_DEADLINE_S if hosted else None,
                           signals=params["signals"])
        job.finish(clean_json(res))
    except Exception as exc:
        traceback.print_exc()
        job.fail("%s: %s" % (type(exc).__name__, exc))


def run_real_us_analysis(job, params, hosted=False):
    try:
        mod = importlib.import_module("nsetrader.us.analyze")
    except Exception as exc:
        job.fail("The US analysis is not available: %s: %s" % (type(exc).__name__, exc))
        return

    def progress(stage, done=0, total=0, message=""):
        job.set_progress(stage, done, total, message)
    try:
        job.set_progress("Search", 0, 0, "Matching the name")
        res = mod.analyze(params["ticker"] or params["query"], target_pct=params["target_pct"],
                          horizon=params["horizon"], progress=progress,
                          deadline_s=US_HOSTED_DEADLINE_S if hosted else None)
        job.finish(clean_json(res))
    except Exception as exc:
        if isinstance(exc, getattr(mod, "AnalyzeError", ())):
            job.fail("Cannot analyze that: %s." % str(exc).rstrip("."))
            return
        traceback.print_exc()
        job.fail("%s: %s" % (type(exc).__name__, exc))


def mock_us_rows():
    """The S&P 100 rows (no network) for the US typeahead in --mock mode."""
    us_search = importlib.import_module("nsetrader.us.search")
    us_sources = importlib.import_module("nsetrader.us.sources")
    return us_search, us_sources.Source(offline=MOCK_DIR)


def run_mock_us_analysis(job, params, delay):
    us_search, src = mock_us_rows()
    job.set_progress("Search", 1, 1, "Matching “%s” to a US ticker" % params["query"][:40])
    time.sleep(delay * 0.05)
    res = us_search.resolve(params["ticker"] or params["query"], source=src)
    if res["status"] != "ok":
        job.finish({"ok": False, "kind": "us-analysis", "market": "US", "reason": res["status"],
                    "query": params["query"], "message": res["message"], "alternatives": clean_json(res["alternatives"]),
                    "disclaimer": "Educational tool, not investment advice."})
        return
    name = "us_analysis_%s.json" % re.sub(r"[^A-Z0-9]", "_", res["ticker"])
    path = os.path.join(MOCK_DIR, name)
    if not os.path.isfile(path):
        job.fail("Mock mode has a sample US analysis for AAPL only (try “apple”). Start the server without "
                 "--mock to analyze %s with live data." % res["ticker"])
        return
    result = read_json_file(path)
    result["query"] = params["query"]
    if params["target_pct"] is not None or params["horizon"] != "1w":
        # answer the question asked: the same US odds on the sample's own fixture bars (offline, well under a second)
        try:
            us_odds = importlib.import_module("nsetrader.us.odds")
            us_prices = importlib.import_module("nsetrader.us.prices")
            fix = os.path.join(PROJECT_ROOT, "tests", "fixtures", "us")
            src = mock_us_rows()[1].__class__(offline=fix)
            bars = us_prices.load(res["ticker"], now="2026-12-01 10:00", source=src)
            spy = us_prices.load("SPY", now="2026-12-01 10:00", source=src, assetclass="etf")
            odds = clean_json(us_odds.odds(bars, query={"pct": params["target_pct"] or 5.0, "horizon": params["horizon"]},
                                           base_bars=spy, name=result.get("name")))
            odds["query"]["default"] = params["target_pct"] is None
            result["odds"] = odds
        except Exception:
            traceback.print_exc()          # without the fixtures the sample's own question stays
    plan = [("Prices", 2, 0.12, "Daily bars and SPY"), ("Technical", 1, 0.04, "Trend, momentum, volume"),
            ("SMC", 1, 0.03, "Structure, order blocks, gaps and liquidity on the daily bars"),
            ("Odds", 1, 0.06, "3,000 paths from the stock's own history"),
            ("Fundamentals", 1, 0.2, "SEC company facts"),
            ("Analysts", 2, 0.2, "Nasdaq, Finviz, StockAnalysis, Zacks and headlines"),
            ("13F", 1, 0.14, "Notable 13F filers"), ("News", 1, 0.08, "Nasdaq headlines"),
            ("Verdict", 1, 0.03, "Four signals"), ("Summary", 1, 0.08, "Summing up the page")]
    mock_staged(job, plan, delay, result)


def mock_doc(name):
    """An app/mock sample, or 404 when the sample is not there yet (the UI agent writes them)."""
    path = os.path.join(MOCK_DIR, name)
    if not os.path.isfile(path):
        raise ApiError(404, "No mock sample %s yet." % name)
    return read_json_file(path)


def mock_staged(job, plan, delay, result):
    for stage, total, share, msg in plan:
        steps = max(1, min(total, 6))
        for k in range(1, steps + 1):
            job.set_progress(stage, max(1, round(total * k / steps)), total, msg)
            time.sleep(delay * share / steps)
    job.finish(result)


def run_mock_news_picks(job, params, state, delay):
    doc = mock_doc("news_picks.json")
    if not (isinstance(doc, dict) and "news" in doc and "pick" in doc):
        # a bare suggest() sample: pair it with the swing pick sample
        pick = read_json_file(os.path.join(MOCK_DIR, mock_pick_file(dict(params, symbols=None), state)))
        doc = {"kind": "news_picks", "news": doc, "pick": pick, "reason": None, "note": doc.get("note"),
               "disclaimer": doc.get("disclaimer")}
    mock_staged(job, [("News", 1, 0.3, "Reading The Economic Times"), ("Prices", 10, 0.3, "Daily bars"),
                      ("Setups", 10, 0.15, "Checking setups"), ("Simulation", 5, 0.15, "Simulating 3,000 paths"),
                      ("Ranking", 1, 0.1, "Live check")], delay, doc)


def run_mock_us_pick(job, params, delay):
    doc = mock_doc("us_pick.json")
    mock_staged(job, [("Universe", 1, 0.1, "S&P 100"), ("Prices", 101, 0.6, "Daily bars"),
                      ("Setups", 101, 0.25, "Setups and simulation"), ("Done", 1, 0.05, "Done")], delay, doc)


def mock_pick_phase2(result):
    """Phase-2 keys on an older pick sample: the result's live_check / news blocks and each pick's keys."""
    result.setdefault("live_check", {"enabled": False, "reason": "mock sample without a live check", "checked": 0})
    result.setdefault("news", {"enabled": False, "reason": "mock sample without news"})
    for p in ([result["best"]] if result.get("best") else []) + list(result.get("alternatives") or []):
        p.setdefault("live_check", None)
        p.setdefault("news", None)
    return result


def data_providers_status():
    """The provider order the data layer will use now and the defaults (never a secret)."""
    data = optional_module("data")
    default = list(getattr(data, "DEFAULT_PROVIDERS", ("moneycontrol",))) if data is not None else ["moneycontrol"]
    env = (os.environ.get("NSETRADER_PROVIDERS") or "").strip()
    if env:
        order, source = [x.strip() for x in env.split(",") if x.strip()], "NSETRADER_PROVIDERS"
    elif os.environ.get("NSETRADER_FIXTURES"):
        order, source = ["fixture"], "NSETRADER_FIXTURES"
    else:
        order, source = list(default), "default"
    return {"order": order, "source": source, "default": default, "daily_fallback": "nse-bhavcopy",
            "yahoo": "used" if "yahoo" in order else "not used by default (name it in NSETRADER_PROVIDERS to use it)"}


def gemini_status():
    gem = optional_module("gemini")
    if gem is None:
        return {"available": False, "reason": "nsetrader.gemini could not be imported"}
    try:
        st = dict(gem.status())
    except Exception as exc:
        return {"available": False, "reason": "status failed: %s" % type(exc).__name__}
    st.pop("key", None)
    return st


def live_check_status():
    picker = optional_module("picker")
    if picker is None or not hasattr(picker, "live_check_enabled"):
        return {"enabled": False, "reason": "the engine is not available"}
    on, why = picker.live_check_enabled()
    return {"enabled": bool(on), "reason": why}


# ----------------------------------------------------------------------------- analysis (DESIGN 10): search + analyze
# Seam for the integration: run_real_search / run_real_analysis / real_chart_smc call the nsetrader modules;
# everything named mock_* reads app/mock (built by app/mock/build_analysis.py) and runs without the engine.

def run_real_search(query, limit):
    search = require_module("search", "Name search")
    try:
        rows = search.search(query, limit=limit)
    except Exception as exc:
        traceback.print_exc()
        raise ApiError(502, "Name search failed: %s: %s" % (type(exc).__name__, exc))
    return {"query": query, "results": clean_json(rows)}


def run_real_analysis(job, params):
    analyze = optional_module("analyze")
    if analyze is None:
        job.fail("The analysis (nsetrader.analyze) is not available: %s" % optional_module.errors.get("analyze"))
        return

    def progress(stage, done=0, total=0, message=""):
        job.set_progress(stage, done, total, message)

    try:
        job.set_progress("Search", 0, 0, "Matching the name")
        result = analyze.analyze(params["symbol"] or params["query"], target_pct=params["target_pct"],
                                 horizon=params["horizon"], progress=progress)
        job.finish(clean_json(result))
    except Exception as exc:
        bad_input = getattr(analyze, "AnalyzeError", None)
        if bad_input is not None and isinstance(exc, bad_input):
            job.fail("Cannot analyze that: %s." % str(exc).rstrip("."))     # the input, not the engine
            return
        traceback.print_exc()
        job.fail("%s: %s" % (type(exc).__name__, exc))


SMC_EVIDENCE_NOTE = ("SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond "
                     "chance (see docs/research/smc-spec.md).")


def real_chart_smc(series, interval, first_time=None):
    """The /api/chart?smc=1 addition in real mode: {"available", "interval", "drawables", "summary",
    "evidence_note"} from nsetrader.smc (a 5-minute chart gets the 15-minute structure, whose bar times are
    5-minute bar times too), clipped to the chart's first bar; {"available": false, "reason"} otherwise."""
    smc = optional_module("smc")
    if smc is None or not hasattr(smc, "analyze_series") or not hasattr(smc, "drawables"):
        return {"available": False, "reason": "SMC overlays are not available yet (nsetrader.smc)."}
    smc_iv = "15m" if interval == "5m" else interval
    try:
        res = smc.analyze_series(series, smc_iv)
        if not res or not res.get("available"):
            return {"available": False, "reason": "No SMC reading: %s." % ((res or {}).get("reason") or "not enough bars")}
        # the module's own window (the last 130 daily / 150 intraday bars, what the chart shows first); a
        # 5-minute chart covers fewer 15-minute bars than that, so its objects are clipped to its first bar
        try:
            draw = smc.drawables(res, first_time=first_time) if (first_time is not None and smc_iv != interval) \
                else smc.drawables(res)
        except TypeError:
            draw = smc.drawables(res)
        out = {"available": True, "interval": interval, "smc_interval": smc_iv, "drawables": draw,
               "summary": res.get("summary"), "bias": res.get("structure"),
               "evidence_note": res.get("evidence_note") or SMC_EVIDENCE_NOTE}
        if smc_iv != interval:
            out["note"] = "15-minute structure drawn on the 5-minute chart (SMC is read on 15-minute bars)."
        return clean_json(out)
    except Exception as exc:
        traceback.print_exc()
        return {"available": False, "reason": "SMC could not be computed: %s" % type(exc).__name__}


def mock_file_stem(symbol):
    return re.sub(r"[^A-Z0-9\-]", lambda m: "_and_" if m.group(0) == "&" else "_", symbol[:-3])


def mock_analysis_name(symbol):
    return "analysis_%s.json" % mock_file_stem(symbol)


_MOCK_SEARCH = {}


def mock_search_index():
    if not _MOCK_SEARCH:
        doc = read_json_file(os.path.join(MOCK_DIR, "search_index.json"))
        _MOCK_SEARCH.update(rows=doc["rows"], aliases=doc.get("aliases", {}))
    return _MOCK_SEARCH


def _words(text):
    return re.findall(r"[a-z0-9]+", str(text).lower().replace("&", " and "))


def mock_search(query, limit=8):
    """A small stand-in for nsetrader.search over app/mock/search_index.json. Ranking as the research
    recommends: exact symbol, alias, whole-word name, name prefix, symbol prefix."""
    idx = mock_search_index()
    q = " ".join(query.lower().split())
    code = q.upper()[:-3] if q.upper().endswith(".NS") else q.upper()
    by_code = {r["symbol"][:-3]: r for r in idx["rows"]}
    qw = [w for w in _words(q) if w not in ("ltd", "limited", "the")]
    found = {}

    def add(row, match, score):
        if row["symbol"] not in found or found[row["symbol"]]["score"] < score:
            found[row["symbol"]] = dict(row, match=match, score=round(score, 3))

    if code in by_code:
        add(by_code[code], "symbol", 1.0)
    for alias, codes in idx["aliases"].items():
        if q == alias:
            for c in codes:
                if c in by_code:
                    add(by_code[c], "alias", 0.95)
    for r in idx["rows"]:
        nw = [w for w in _words(r["name"]) if w not in ("ltd", "limited", "the")]
        if qw and all(w in nw for w in qw):
            add(r, "name", 0.8 + (0.05 if nw[:len(qw)] == qw else 0) - 0.002 * len(nw))
        elif qw and all(any(n.startswith(w) for n in nw) for w in qw):
            add(r, "prefix", 0.6 - 0.002 * len(nw))
        elif len(code) >= 2 and r["symbol"].startswith(code):
            add(r, "symbol_prefix", 0.5 - 0.01 * (len(r["symbol"]) - len(code)))
    rows = sorted(found.values(), key=lambda x: (-x["score"], x["symbol"]))
    return [{k: r.get(k) for k in ("symbol", "name", "industry", "match", "score")} for r in rows[:limit]]


def mock_closest(query, n=5):
    import difflib
    rows = mock_search_index()["rows"]
    names = {r["name"].lower(): r for r in rows}
    names.update({r["symbol"][:-3].lower(): r for r in rows})
    out = []
    for key in difflib.get_close_matches(query.lower(), list(names), n=n * 2, cutoff=0.3):
        r = names[key]
        if r["symbol"] not in [x["symbol"] for x in out]:
            out.append({"symbol": r["symbol"], "name": r["name"], "industry": r.get("industry")})
    return out[:n]


def mock_resolve(params):
    """(symbol, result-or-None): a symbol to analyze, or a finished not-found / ambiguous answer."""
    if params["symbol"]:
        return params["symbol"], None
    q = params["query"]
    rows = mock_search(q, limit=8)
    disclaimer = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and "
                  "unofficial. Probabilities are measured from past prices, not promises.")
    gen = dt.datetime.now(IST).isoformat(timespec="seconds")
    if not rows:
        return None, {"ok": False, "kind": "analysis", "reason": "not_found", "query": q, "generated_at": gen,
                      "message": "No NSE stock matches “%s”. Try the NSE symbol (for example SBIN) or the full "
                                 "company name." % q[:40],
                      "alternatives": mock_closest(q), "disclaimer": disclaimer}
    top = rows[0]
    ties = [r for r in rows if r["score"] >= top["score"] - 1e-9]
    if top["match"] != "symbol" and len(ties) > 1:
        path = os.path.join(MOCK_DIR, "analysis_ambiguous.json")
        doc = read_json_file(path) if os.path.isfile(path) else {}
        if doc.get("query") != q.lower():
            doc = {"ok": False, "kind": "analysis", "reason": "ambiguous", "query": q, "disclaimer": disclaimer,
                   "message": "“%s” matches %d NSE stocks. Choose one." % (q[:40], len(ties)),
                   "alternatives": ties}
        doc["generated_at"] = gen
        return None, doc
    return top["symbol"], None


# method V for a typed question in mock mode: the Appendix A reference tables written by build_analysis.py
def _v_share(table, kind, h, k):
    pts = sorted([tuple(p) for p in table[str(h)][kind]])
    if k <= pts[0][0]:
        return pts[0][1]
    for (k0, s0), (k1, s1) in zip(pts, pts[1:]):
        if k0 <= k <= k1:
            return s0 + (s1 - s0) * (k - k0) / ((k1 - k0) or 1)
    (k0, s0), (k1, s1) = pts[-2], pts[-1]
    return 0.0 if s0 <= 0 or s1 <= 0 else s1 * (s1 / s0) ** ((k - k1) / (k1 - k0))


def mock_odds_query(odds, pct, horizon):
    path = os.path.join(MOCK_DIR, "odds_v_tables.json")
    if not os.path.isfile(path):
        return odds.get("query")
    table = read_json_file(path)["curves"]
    hz = {h["key"]: h for h in odds.get("horizons", [])}
    h = hz.get(horizon) or {"sessions": {"1d": 1, "1w": 5, "2w": 10, "1m": 21, "3m": 63}[horizon]}
    sessions = h["sessions"]
    atr = odds["atr_pct"]
    pt = _v_share(table, "up", sessions, pct / atr)
    pc = _v_share(table, "close", sessions, pct / atr)
    c0 = odds.get("close")
    word = lambda p: "under 3%" if p < 0.03 else "over 97%" if p > 0.97 else "about %d%%" % round(p * 100)  # noqa: E731
    lo, hi = (pt - 0.02, pt + 0.02) if pt < 0.5 else (pt - 0.09, pt - 0.03) if pt < 0.8 else (pt - 0.05, pt)
    label = {"1d": "1 day", "1w": "1 week", "2w": "2 weeks", "1m": "1 month", "3m": "3 months"}[horizon]
    span = {"1d": "the next session", "1w": "the week", "2w": "the two weeks", "1m": "the month", "3m": "the three months"}[horizon]
    price = round(c0 * (1 + pct / 100.0), 2) if c0 else None
    pct_txt = ("%.2f" % pct).rstrip("0").rstrip(".")
    text = "%s chance of touching +%s%%%s within %s; %s of closing %s at or above it." % (
        word(pt).capitalize(), pct_txt, " (₹%s)" % format_indian_plain(price) if price else "", label, word(pc), span)
    return {"pct": pct, "horizon": horizon, "p_touch": round(pt, 3), "p_close": round(pc, 3), "price": price,
            "band": [round(max(0.0, lo), 3), round(min(1.0, hi), 3)], "cases": h.get("cases"), "text": text}


def format_indian_plain(x):
    """1418.55 -> '1,418.55' (Indian grouping, 2 decimals), for mock texts."""
    s = "%.2f" % x
    whole, frac = s.split(".")
    neg = whole.startswith("-")
    whole = whole.lstrip("-")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1])
        whole = head + "," + tail
    return ("-" if neg else "") + whole + "." + frac


def run_mock_analysis(job, params, delay):
    """Staged progress over about `delay` seconds (the real first look takes 20-40 s), then the sample."""
    symbol, early = mock_resolve(params)
    job.set_progress("Search", 1, 1, "Matching “%s” to an NSE symbol" % params["query"][:40])
    time.sleep(delay * 0.05)
    if early is not None:
        job.finish(early)
        return
    path = os.path.join(MOCK_DIR, mock_analysis_name(symbol))
    if not os.path.isfile(path):
        job.fail("Mock mode has sample analyses for RELIANCE.NS and M&M.NS only (try “reliance” or “m&m”). "
                 "Start the server without --mock to analyze %s with live data." % symbol)
        return
    result = read_json_file(path)
    result["query"] = params["query"]
    hz = params["horizon"]
    # the time frame (DESIGN 10.12): build_outlook.py wrote what the page changes for each one beside the sample
    side = path[:-5] + "_timeframes.json"
    if hz != "1w" and os.path.isfile(side):
        tf = (read_json_file(side) or {}).get(hz) or {}
        for key in ("timeframe", "verdict", "summary", "odds"):
            if tf.get(key) is not None:
                result[key] = tf[key]
    if params["target_pct"] is not None:
        odds = result.get("odds") or {}
        if odds.get("available"):
            odds_hz = hz if hz in ANALYZE_ODDS_HORIZONS else "1m" if hz == "general" else "3m"
            odds["query"] = mock_odds_query(odds, params["target_pct"], odds_hz)
            if odds_hz != hz:
                odds["query"]["asked_horizon"] = hz
    plan = [("Prices", 3, 0.08, "Daily, 60-minute and 15-minute bars"),
            ("Technical", 1, 0.04, "Trend, momentum, relative strength, volume"),
            ("SMC", 3, 0.08, "Structure, order blocks, gaps and liquidity on 1D, 60m and 15m"),
            ("Odds", 1, 0.03, "Pooled history scaled by volatility (method V)"),
            ("Fundamentals", 4, 0.42, "NSE results filings (XBRL) and shareholding"),
            ("News", 2, 0.14, "Economic Times headlines and NSE filings"),
            ("Big money", 4, 0.12, "Broker calls, holdings, deals, insider filings"),
            ("Analysts", 2, 0.06, "Trendlyne, StockAnalysis, Tickertape and headlines"),
            ("Verdict", 1, 0.04, "Weighing the four readings"),
            ("Summary", 1, 0.03, "Summing up the page")]
    for stage, total, share, msg in plan:
        for k in range(1, total + 1):
            job.set_progress(stage, k, total, "%s · %s" % (msg, symbol))
            time.sleep(delay * share / total)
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


def chart_gaps(data, series, bars):
    """Where the provider's intraday bars stop short inside the chart's window (data.session_gaps: a closed
    session that ends early, or a feed 20 minutes or more behind during the session), so the page can say
    so instead of looking like the day ended there. [] for daily charts or when the check is unavailable."""
    fn = getattr(data, "session_gaps", None)
    if fn is None or not len(series) or series.interval == "1d":
        return []
    try:
        return clean_json(fn(series, since=series.t[max(0, len(series) - bars)]))
    except Exception:  # noqa: BLE001 - a note, never a reason to fail the chart
        traceback.print_exc()
        return []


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


def ticker_adjust_splits(rows, symbols_mod, splits):
    """Bhavcopy rows [(symbol, close, prev_close, date)] with the previous close corrected on a split / bonus day.
    NSE's bhavcopy PREV_CLOSE is the raw close before the ex-date (TECHM's 1:1 bonus on 30 Nov 2026 read -47%),
    so a share-count change of 20% or more (heatmap.share_changes) takes the previous close from the adjusted
    daily bars (heatmap.adjusted_prev_close); a row that cannot be corrected is left out. -> (rows, notes)"""
    if not rows or splits is None:
        return rows, []
    try:
        day = dt.date.fromisoformat(rows[0][3])
        changed = splits.share_changes([symbols_mod.nse_code(r[0]) for r in rows], day)
    except Exception as exc:
        return rows, ["Split / bonus check unavailable (%s)" % (exc if isinstance(exc, LookupError) else type(exc).__name__)]
    out, notes = [], []
    for sym, last, prev, as_of in rows:
        ratio = changed.get(symbols_mod.nse_code(sym))
        if not ratio:
            out.append((sym, last, prev, as_of))
            continue
        try:
            adj = splits.adjusted_prev_close(sym, day, ratio, prev)
        except Exception:
            adj = None
        if adj:
            out.append((sym, last, adj, as_of))
            notes.append("%s: share count x%.2f on %s, previous close adjusted to %.2f" % (
                symbols_mod.nse_code(sym), ratio, as_of, adj))
        else:
            notes.append("%s left out: share count x%.2f on %s and no adjusted previous close" % (
                symbols_mod.nse_code(sym), ratio, as_of))
    return out, notes


def build_ticker(data, symbols_mod, market=None, splits="auto"):
    """The /api/ticker document from the real data layer: NIFTY 50 daily (index_series) and the NIFTY 50
    constituents' last close vs the previous close. Uses one NSE bhavcopy file when the network is in
    play, the daily bars (get_many) under $NSETRADER_FIXTURES or when the bhavcopy fails. Bhavcopy rows go
    through ticker_adjust_splits (splits: the nsetrader.heatmap module by default, None to skip)."""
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
        if rows:
            rows, split_notes = ticker_adjust_splits(rows, symbols_mod,
                                                     optional_module("heatmap") if splits == "auto" else splits)
            notes.extend(split_notes)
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
        if path == "/api/search" and method in ("GET", "HEAD"):
            return self.api_search(query)
        if path == "/api/analyze":
            if method != "POST":
                raise ApiError(405, "Use POST for /api/analyze.")
            return self.api_analyze(query)
        if path == "/api/news" and method in ("GET", "HEAD"):
            return self.api_news(query)
        if path == "/api/us-status" and method in ("GET", "HEAD"):
            return self.api_us_status(query)
        if path == "/api/us-search" and method in ("GET", "HEAD"):
            return self.api_us_search(query)
        if path == "/api/heatmap" and method in ("GET", "HEAD"):
            return self.api_heatmap(query, "in")
        if path == "/api/us-heatmap" and method in ("GET", "HEAD"):
            return self.api_heatmap(query, "us")
        if path == "/api/orderflow" and method in ("GET", "HEAD"):
            return self.api_orderflow(query)
        if path == "/api/orderflow/board" and method in ("GET", "HEAD"):
            return self.api_orderflow(query, board=True)
        if path == "/api/holdings" or path.startswith("/api/holdings/"):
            return self.route_holdings(method, path, query)
        if path == "/api/us-holdings" or path.startswith("/api/us-holdings/"):
            return self.route_holdings(method, path, query, "us")
        for name, fn in (("/api/news-picks", self.api_news_picks), ("/api/livecheck", self.api_livecheck),
                         ("/api/us-pick", self.api_us_pick), ("/api/us-analyze", self.api_us_analyze)):
            if path == name:
                if method != "POST":
                    raise ApiError(405, "Use POST for %s." % name)
                return fn(query)
        if path in ("/api/status", "/api/chart", "/api/holidays", "/api/ticker", "/api/search", "/api/news",
                    "/api/us-status", "/api/us-search", "/api/heatmap", "/api/us-heatmap",
                    "/api/orderflow", "/api/orderflow/board") or path.startswith("/api/job/"):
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
            doc.setdefault("gemini", {"available": False, "reason": "mock mode", "model": None,
                                      "calls_last_hour": 0, "max_calls_per_hour": None, "paused_s": 0,
                                      "paused_reason": None})
            doc.setdefault("data_providers", {"order": ["moneycontrol"], "source": "default",
                                              "default": ["moneycontrol"], "daily_fallback": "nse-bhavcopy",
                                              "yahoo": "not used by default (name it in NSETRADER_PROVIDERS "
                                                       "to use it)"})
            doc.setdefault("live_check", {"enabled": True, "reason": None})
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
        doc["data_providers"] = data_providers_status()
        doc["gemini"] = gemini_status()
        doc["live_check"] = live_check_status()
        doc["mock"] = False
        doc["engine_ready"] = optional_module("picker") is not None
        return self.send_json(200, doc)

    def read_body(self, limit=MAX_BODY):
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
        if length > limit:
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

    def api_search(self, query):
        """Name -> .NS typeahead (DESIGN 10.4): {"query", "results": [{"symbol","name","industry","match","score"}]}."""
        q = " ".join((query.get("q") or [""])[0].split())
        if len(q) < 2:
            raise InputError("q", "Type at least 2 characters.")
        if len(q) > MAX_QUERY_LEN or any(ord(ch) < 32 for ch in q):
            raise InputError("q", "Type at most %d characters of a company name or symbol." % MAX_QUERY_LEN)
        try:
            limit = int((query.get("limit") or ["8"])[0])
        except ValueError:
            raise InputError("limit", "limit must be a whole number.")
        if not 1 <= limit <= SEARCH_LIMIT_MAX:
            raise InputError("limit", "limit must be between 1 and %d." % SEARCH_LIMIT_MAX)
        if self.server.mock:
            return self.send_json(200, {"query": q, "results": mock_search(q, limit)})
        return self.send_json(200, run_real_search(q, limit))

    def api_analyze(self, query):
        if not self.origin_ok():          # also checked in dispatch() for every non-GET method
            raise ApiError(403, "Cross-site requests are not allowed.")
        params = parse_analyze_request(self.read_body())
        if self.server.mock:
            job = self.server.jobs.create()
            target, args = run_mock_analysis, (job, params, self.server.mock_delay)
        else:
            require_module("analyze", "The stock analysis")
            job = self.server.jobs.create()
            target, args = run_real_analysis, (job, params)
        if getattr(self.server, "hosted", False):
            target(*args)                 # serverless: the answer carries the finished job, as /api/pick
            snap = job.snapshot()
            snap["job_id"] = job.id
            return self.send_json(200, snap)
        threading.Thread(target=target, args=args, name="analyze-" + job.id, daemon=True).start()
        return self.send_json(200, {"job_id": job.id})

    def _start_job(self, target, args, name):
        """The job pattern of /api/pick: a thread locally; inline on Vercel (the answer carries the result)."""
        job = args[0]
        if getattr(self.server, "hosted", False):
            target(*args)
            snap = job.snapshot()
            snap["job_id"] = job.id
            return self.send_json(200, snap)
        threading.Thread(target=target, args=args, name=name + "-" + job.id, daemon=True).start()
        return self.send_json(200, {"job_id": job.id})

    def api_news(self, query):
        """World and India headlines from The Economic Times with their sentiment (newspicks.market_news),
        cached in the server for NEWS_TTL_S."""
        raw = (query.get("hours") or ["24"])[0].strip()
        if not re.match(r"^\d{1,2}$", raw) or not 1 <= int(raw) <= 72:
            raise InputError("hours", "hours must be a whole number from 1 to 72.")
        hours = int(raw)
        if self.server.mock:
            doc = mock_doc("news_market.json")
            doc["mock"] = True
            return self.send_json(200, doc)
        newspicks = require_module("newspicks", "The news")
        srv = self.server
        with srv.news_lock:
            hit = srv.news_cache.get(hours)
            if hit is None or time.time() - hit[0] > NEWS_TTL_S:
                try:
                    doc = clean_json(newspicks.market_news(hours=hours, budget_s=NEWS_BUDGET_S))
                except Exception as exc:
                    traceback.print_exc()
                    if hit is None:
                        raise ApiError(502, "The news could not be read: %s: %s" % (type(exc).__name__, exc))
                    doc = dict(hit[1], stale=True)
                else:
                    srv.news_cache[hours] = (time.time(), doc)
                cached = False
            else:
                doc, cached = hit[1], True
        doc = dict(doc)
        doc["mock"] = False
        doc["cached"] = cached
        return self.send_json(200, doc)

    def api_news_picks(self, query):
        if not self.origin_ok():
            raise ApiError(403, "Cross-site requests are not allowed.")
        params = parse_news_picks_request(self.read_body())
        if self.server.mock:
            state = self.mock_state(query)
            job = self.server.jobs.create()
            return self._start_job(run_mock_news_picks, (job, params, state, self.server.mock_delay), "news-picks")
        require_module("newspicks", "The news picks")
        require_module("picker", "The engine")
        job = self.server.jobs.create()
        return self._start_job(run_real_news_picks, (job, params), "news-picks")

    def api_livecheck(self, query):
        """Re-check one pick (or up to 10) against today's session now (livecheck.check_many, 15 s budget)."""
        if not self.origin_ok():
            raise ApiError(403, "Cross-site requests are not allowed.")
        req = parse_livecheck_request(self.read_body())
        if self.server.mock:
            doc = mock_doc("livecheck.json")
            doc["mock"] = True
            return self.send_json(200, doc)
        lc = require_module("livecheck", "The live check")
        items = []
        for kind, obj, sym in req["items"]:
            field = "plan" if kind == "plan" else ("picks" if len(req["items"]) > 1 else "pick")
            try:
                plan = lc.plan_from_pick(obj, req["result"]) if kind == "pick" else lc.normalize_plan(obj, sym)
            except (lc.PlanError, ValueError, TypeError, KeyError, AttributeError) as exc:
                raise InputError(field, "The plan cannot be checked: %s" % exc)
            items.append({"symbol": plan["symbol"], "plan": plan})
        t0 = time.time()
        try:
            out = lc.check_many(items, budget_s=LIVECHECK_BUDGET_S)
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(502, "The live check failed: %s: %s" % (type(exc).__name__, exc))
        checks = {sym: lc.summary(r) for sym, r in out.items()}
        first = items[0]["symbol"]
        return self.send_json(200, {"symbol": first, "live_check": checks.get(first), "check": out.get(first),
                                    "checks": checks, "seconds": round(time.time() - t0, 2),
                                    "budget_s": LIVECHECK_BUDGET_S, "note": lc.NOTE,
                                    "disclaimer": (out.get(first) or {}).get("disclaimer"), "mock": False})

    # ---- holdings (docs/design/holdings.md §6; US portfolios §11: the same routes under /api/us-holdings)
    def _hm(self, mk):
        return HOLDINGS_MARKETS[mk]

    def _holdings_store(self, mk="nse"):
        m = self._hm(mk)
        hs = require_module(m["store"], "Holdings")
        srv = self.server
        if srv.mock:
            if getattr(srv, m["attr"], None) is None:
                seed = []
                path = os.path.join(MOCK_DIR, m["seed"])
                if os.path.isfile(path):
                    seed = read_json_file(path).get("portfolios") or []
                setattr(srv, m["attr"], hs.MemoryStore(seed))
            return hs, getattr(srv, m["attr"])
        return hs, hs.get_store()

    def _edit_key(self):
        key = (self.headers.get("X-Edit-Key") or "").strip()
        if not key:
            raise ApiError(403, "Send the portfolio's edit key in the X-Edit-Key header.")
        return key

    def _holdings_call(self, hs, fn, *a, mk="nse"):
        """Run a store call and turn its errors into answers."""
        try:
            return fn(*a)
        except hs.HoldingsError as exc:
            raise InputError(exc.field, str(exc))
        except hs.LimitError as exc:
            raise ApiError(429, str(exc))
        except hs.StoreError as exc:
            raise ApiError(503, str(exc), storage=self._holdings_store(mk)[1].status())
        except hs.BadKey as exc:
            raise ApiError(403, str(exc))
        except hs.VersionConflict as exc:
            raise ApiError(409, str(exc), version=exc.current)
        except KeyError:
            raise ApiError(404, "No portfolio with this id.")

    def route_holdings(self, method, path, query, mk="nse"):
        base = self._hm(mk)["api"]
        rest = path[len(base):].strip("/")
        parts = rest.split("/") if rest else []
        if not parts:
            if method in ("GET", "HEAD"):
                return self.api_holdings_list(query, mk)
            if method == "POST":
                return self.api_holdings_create(mk)
            raise ApiError(405, "Use GET or POST for %s." % base)
        if parts == ["import"]:
            if mk != "nse":
                raise ApiError(404, "Uploading a broker file works for India (NSE) portfolios; add US holdings by hand.")
            if method != "POST":
                raise ApiError(405, "Use POST for /api/holdings/import.")
            return self.api_holdings_import()
        pid = parts[0]
        hs = require_module(self._hm(mk)["store"], "Holdings")
        if not hs.valid_id(pid):
            raise InputError("id", "A portfolio id is 10 letters and digits.")
        if len(parts) == 2 and parts[1] == "targets":
            if method not in ("GET", "HEAD"):
                raise ApiError(405, "Use GET for %s/<id>/targets." % base)
            return self.api_holdings_targets(pid, mk)
        if len(parts) == 2 and parts[1] == "verify":
            if method != "POST":
                raise ApiError(405, "Use POST for %s/<id>/verify." % base)
            _hs, store = self._holdings_store(mk)
            return self.send_json(200, {"ok": bool(self._holdings_call(hs, store.verify, pid, self._edit_key(), mk=mk))})
        if len(parts) != 1:
            raise ApiError(404, "Unknown API path %s." % path[:60])
        if method in ("GET", "HEAD"):
            return self.api_holdings_get(pid, query, mk)
        if method == "PUT":
            return self.api_holdings_update(pid, mk)
        if method == "DELETE":
            hs, store = self._holdings_store(mk)
            self._holdings_call(hs, store.delete, pid, self._edit_key(), mk=mk)
            self._holdings_forget(pid, mk)
            return self.send_json(200, {"deleted": True, "id": pid})
        raise ApiError(405, "Use GET, PUT or DELETE for %s/<id>." % base)

    def api_holdings_list(self, query, mk="nse"):
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except ValueError:
            raise InputError("limit", "limit must be a whole number.")
        if not 1 <= limit <= 100:
            raise InputError("limit", "limit must be between 1 and 100.")
        hs, store = self._holdings_store(mk)
        rows = self._holdings_call(hs, store.list, limit, mk=mk)
        view = optional_module(self._hm(mk)["view"])
        disclaimer = getattr(view, "DISCLAIMER_ALL", None) or getattr(view, "DISCLAIMER", None)
        return self.send_json(200, {"storage": store.status(), "portfolios": rows, "limits": store.limits(),
                                    "market": mk, "currency": self._hm(mk)["currency"],
                                    "note": "Portfolios are anonymous and public: anyone with the link can see "
                                            "them; only the holder of the edit key can change them.",
                                    "disclaimer": disclaimer, "mock": bool(self.server.mock)})

    def _holdings_body(self, hs, body):
        if not isinstance(body, dict):
            raise InputError(None, "Send a JSON object {\"holdings\": [...]}.")
        try:
            return hs.clean(body.get("holdings"))
        except hs.HoldingsError as exc:
            raise InputError(exc.field, str(exc))

    def api_holdings_create(self, mk="nse"):
        body = self.read_body()
        hs, store = self._holdings_store(mk)
        holdings, merged = self._holdings_body(hs, body)
        portfolio, key = self._holdings_call(hs, store.create, holdings, mk=mk)
        return self.send_json(201, {"portfolio": portfolio, "edit_key": key, "market": mk,
                                    "edit_path": self._hm(mk)["edit"] % (portfolio["id"], key), "merged": merged,
                                    "note": "Keep the edit link: it is the only way to change this portfolio, and it "
                                            "cannot be recovered."})

    def api_holdings_update(self, pid, mk="nse"):
        key = self._edit_key()
        body = self.read_body()
        hs, store = self._holdings_store(mk)
        holdings, merged = self._holdings_body(hs, body)
        version = body.get("version")
        if version is not None and (isinstance(version, bool) or not isinstance(version, int) or version < 1):
            raise InputError("version", "version must be the portfolio's version number.")
        portfolio = self._holdings_call(hs, store.update, pid, key, holdings, version, mk=mk)
        self._holdings_forget(pid, mk)
        return self.send_json(200, {"portfolio": portfolio, "merged": merged})

    def _holdings_forget(self, pid, mk="nse"):
        cache = getattr(self.server, "holdings_cache", None)
        ck = self._hm(mk)["cache"]
        if cache is not None:
            with self.server.holdings_lock:
                cache.pop(ck + pid, None)
                cache.pop(("targets", ck + pid), None)

    def _holdings_open(self, mk):
        """Is the portfolio's exchange in its session now (the view's cache lasts a minute then)?"""
        if mk == "us":
            usm = optional_module("us.market")
            return usm is not None and usm.market_status().get("state") == "open"
        market = optional_module("market")
        return market is not None and market.session_status().get("state") == "open"

    def _holdings_compute(self, mod, mk, what, portfolio):
        """The view ("view") or the targets ("targets") of a portfolio; mock mode reads the fixture bars only."""
        fn = getattr(mod, what)
        if self.server.mock:
            if mk == "us":
                from nsetrader.us.sources import Source
                kw = {"source": Source(offline=os.path.join(PROJECT_ROOT, "tests", "fixtures", "us"))}
            else:
                os.environ.setdefault("NSETRADER_FIXTURES", os.path.join(PROJECT_ROOT, "tests", "fixtures", "market"))
                kw = {"providers": ["fixture"]}
            return fn(portfolio, read_sites=False, **kw) if what == "targets" else fn(portfolio, **kw)
        return fn(portfolio, budget_s=HOLDINGS_TARGETS_BUDGET_S if what == "targets" else HOLDINGS_BUDGET_S)

    def api_holdings_get(self, pid, query, mk="nse"):
        hs, store = self._holdings_store(mk)
        portfolio = self._holdings_call(hs, store.get, pid, mk=mk)
        if portfolio is None:
            status = store.status()
            if not status.get("ready"):
                raise ApiError(503, status.get("reason") or "Holdings storage is not set up.", storage=status)
            raise ApiError(404, "No portfolio with this id (it may have been deleted).")
        portfolio = dict(portfolio, market=mk, currency=self._hm(mk)["currency"])
        want_view = (query.get("view") or ["1"])[0].strip() not in ("0", "false", "no")
        if not want_view:
            return self.send_json(200, {"portfolio": portfolio, "view": None, "cached": False})
        mod = require_module(self._hm(mk)["view"], "The holdings view")
        srv = self.server
        if getattr(srv, "holdings_lock", None) is None:
            srv.holdings_lock = threading.Lock()
            srv.holdings_cache = {}
        ttl = HOLDINGS_TTL_OPEN_S if self._holdings_open(mk) else HOLDINGS_TTL_CLOSED_S
        key = (portfolio["version"], portfolio.get("updated_at"))
        ck = self._hm(mk)["cache"] + pid
        with srv.holdings_lock:
            hit = srv.holdings_cache.get(ck)
        if hit and hit[0] == key and time.time() - hit[1] < ttl:
            return self.send_json(200, {"portfolio": portfolio, "view": hit[2], "cached": True})
        try:
            doc = self._holdings_compute(mod, mk, "view", portfolio)
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(502, "The holdings view failed: %s: %s" % (type(exc).__name__, exc))
        doc["mock"] = bool(srv.mock)
        with srv.holdings_lock:
            if len(srv.holdings_cache) > 200:
                srv.holdings_cache.clear()
            srv.holdings_cache[ck] = (key, time.time(), doc)
        return self.send_json(200, {"portfolio": portfolio, "view": doc, "cached": False})

    def api_holdings_targets(self, pid, mk="nse"):
        """Brokers' published targets and the long-term profile (fundamentals + 1-2 years of prices) of every holding,
        slower than the view, so a separate call; cached per portfolio version for HOLDINGS_TARGETS_TTL_S."""
        hs, store = self._holdings_store(mk)
        portfolio = self._holdings_call(hs, store.get, pid, mk=mk)
        if portfolio is None:
            raise ApiError(404, "No portfolio with this id (it may have been deleted).")
        mod = require_module(self._hm(mk)["view"], "The holdings view")
        if self.server.mock:
            doc = self._holdings_compute(mod, mk, "targets", portfolio)
            doc["notes"] = ["Mock mode: the analyst sites and the filings are not read."] + doc.get("notes", [])
            return self.send_json(200, dict(doc, mock=True, cached=False))
        srv = self.server
        if getattr(srv, "holdings_lock", None) is None:
            srv.holdings_lock = threading.Lock()
            srv.holdings_cache = {}
        ckey = ("targets", self._hm(mk)["cache"] + pid)
        vkey = (portfolio["version"], portfolio.get("updated_at"))
        with srv.holdings_lock:
            hit = srv.holdings_cache.get(ckey)
        if hit and hit[0] == vkey and time.time() - hit[1] < HOLDINGS_TARGETS_TTL_S:
            return self.send_json(200, dict(hit[2], cached=True))
        try:
            doc = self._holdings_compute(mod, mk, "targets", portfolio)
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(502, "The analyst targets failed: %s" % type(exc).__name__)
        doc["mock"] = False
        with srv.holdings_lock:
            srv.holdings_cache[ckey] = (vkey, time.time(), doc)
        return self.send_json(200, dict(doc, cached=False))

    def api_holdings_import(self):
        body = self.read_body(limit=HOLDINGS_IMPORT_MAX_BODY)
        imp = require_module("holdingsimport", "The holdings import")
        if not isinstance(body, dict):
            raise InputError(None, "Send {\"filename\", \"content_b64\"} or {\"text\"}.")
        filename = body.get("filename")
        if filename is not None and (not isinstance(filename, str) or len(filename) > 200):
            raise InputError("filename", "filename must be the file's name.")
        text, data = body.get("text"), None
        if text is not None:
            if not isinstance(text, str) or not text.strip():
                raise InputError("text", "Paste the rows of your holdings table.")
        else:
            b64 = body.get("content_b64")
            if not isinstance(b64, str) or not b64:
                raise InputError("content_b64", "Send the file as base64 in content_b64, or pasted rows in text.")
            try:
                data = base64.b64decode(b64, validate=True)
            except (ValueError, TypeError):
                raise InputError("content_b64", "content_b64 is not valid base64.")
        try:
            doc = imp.parse(filename, data=data, text=text, mapping=body.get("mapping"))
        except imp.ImportError_ as exc:
            raise InputError("mapping", str(exc))
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(502, "The file could not be read: %s" % type(exc).__name__)
        doc["mock"] = bool(self.server.mock)
        return self.send_json(200, doc)

    def _us(self):
        try:
            return (importlib.import_module("nsetrader.us"), importlib.import_module("nsetrader.us.engine"),
                    importlib.import_module("nsetrader.us.pick"), importlib.import_module("nsetrader.us.market"))
        except Exception as exc:
            raise ApiError(503, "US stocks are not available: nsetrader.us could not be imported (%s)."
                           % type(exc).__name__, missing="nsetrader.us")

    def api_us_pick(self, query):
        if not self.origin_ok():
            raise ApiError(403, "Cross-site requests are not allowed.")
        body = self.read_body()
        _us, engine, pick_mod, _market = self._us()
        params = parse_us_pick_request(body, engine, pick_mod)       # pure validation, also in mock mode
        if self.server.mock:
            job = self.server.jobs.create()
            return self._start_job(run_mock_us_pick, (job, params, self.server.mock_delay), "us-pick")
        job = self.server.jobs.create()
        return self._start_job(run_real_us_pick, (job, params, bool(getattr(self.server, "hosted", False))),
                               "us-pick")

    def api_us_search(self, query):
        """US name -> ticker typeahead: {"query", "results": [{"ticker", "name", "sector", "match", "score"}]}."""
        q = " ".join((query.get("q") or [""])[0].split())
        if len(q) < 1:
            raise InputError("q", "Type at least 1 character.")
        if len(q) > MAX_QUERY_LEN or any(ord(ch) < 32 for ch in q):
            raise InputError("q", "Type at most %d characters of a company name or ticker." % MAX_QUERY_LEN)
        try:
            limit = int((query.get("limit") or ["8"])[0])
        except ValueError:
            raise InputError("limit", "limit must be a whole number.")
        if not 1 <= limit <= SEARCH_LIMIT_MAX:
            raise InputError("limit", "limit must be between 1 and %d." % SEARCH_LIMIT_MAX)
        try:
            if self.server.mock:
                us_search, src = mock_us_rows()
                rows = us_search.search(q, limit=limit, source=src)
            else:
                us_search = importlib.import_module("nsetrader.us.search")
                rows = us_search.search(q, limit=limit)
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(502, "US name search failed: %s" % type(exc).__name__)
        keep = ("ticker", "name", "sector", "match", "score", "in_universe")
        return self.send_json(200, {"query": q, "results": [{k: r.get(k) for k in keep} for r in rows],
                                    "mock": bool(self.server.mock)})

    def api_us_analyze(self, query):
        if not self.origin_ok():
            raise ApiError(403, "Cross-site requests are not allowed.")
        params = parse_us_analyze_request(self.read_body())
        job = self.server.jobs.create()
        if self.server.mock:
            return self._start_job(run_mock_us_analysis, (job, params, self.server.mock_delay), "us-analyze")
        return self._start_job(run_real_us_analysis, (job, params, bool(getattr(self.server, "hosted", False))),
                               "us-analyze")

    def api_us_status(self, query):
        if self.server.mock:
            doc = mock_doc("us_status.json")
            doc["mock"] = True
            return self.send_json(200, doc)
        _us, _engine, _pick, us_market = self._us()
        try:
            doc = clean_json(us_market.market_status())
        except Exception as exc:
            traceback.print_exc()
            raise ApiError(500, "The NYSE clock failed: %s" % type(exc).__name__)
        doc["mock"] = False
        return self.send_json(200, doc)

    def api_heatmap(self, query, mkt):
        """GET /api/heatmap (NSE) and /api/us-heatmap (US only): the market heat map document
        (docs/design/heatmap.md §6, §7), cached per (market, universe, period)."""
        unis = HEATMAP_UNIVERSES if mkt == "in" else US_HEATMAP_UNIVERSES
        universe = (query.get("universe") or [unis[0]])[0].strip().lower()
        if universe not in unis:
            raise InputError("universe", "universe must be one of: %s." % ", ".join(unis))
        period = (query.get("period") or ["1d"])[0].strip().lower()
        if period not in HEATMAP_PERIODS:
            raise InputError("period", "period must be one of: %s." % ", ".join(HEATMAP_PERIODS))
        sector = " ".join((query.get("sector") or [""])[0].upper().split())
        if sector:
            known = HEATMAP_SECTORS if mkt == "in" else US_HEATMAP_SECTORS
            if sector not in known:
                raise InputError("sector", "sector must be one of: %s." % ", ".join(known))
            universe = "sector:" + sector
        if mkt == "us" and universe == "us500" and period != "1d":
            raise InputError("period", "The US top 500 map has 1 day only (one request for 500 stocks); "
                                       "pick the S&P 100 for longer periods.")
        if self.server.mock:
            slug = re.sub(r"[^A-Z0-9]+", "_", sector).strip("_") if sector else universe
            name = "%sheatmap_%s%s_%s.json" % ("us_" if mkt == "us" else "", "sector_" if sector else "", slug, period)
            path = os.path.join(MOCK_DIR, name)
            if not os.path.isfile(path):
                pre = "us_heatmap_" if mkt == "us" else "heatmap_"
                samples = sorted(f[len(pre):-5] for f in os.listdir(MOCK_DIR)
                                 if f.startswith(pre) and f.endswith(".json"))
                raise ApiError(404, "The mock server has no %s %s sample; start without --mock for live data."
                               % (universe, period), samples=samples)
            doc = read_json_file(path)
            doc["mock"] = True
            doc["cached"] = False
            return self.send_json(200, doc)
        if mkt == "in":
            mod = require_module("heatmap", "The heat map")
            market = optional_module("market")

            def is_open():
                return market is not None and market.session_status().get("state") in ("open", "pre_open")
        else:
            mod = require_module("us.heatmap", "The US heat map")
            us_market = require_module("us.market", "The NYSE clock")

            def is_open():
                return us_market.market_status().get("state") == "open"
        srv = self.server
        if getattr(srv, "heatmap_lock", None) is None:
            srv.heatmap_lock = threading.Lock()
            srv.heatmap_cache = {}
        key = (mkt, universe, period)
        with srv.heatmap_lock:
            entry = srv.heatmap_cache.setdefault(key, {"lock": threading.Lock(), "hit": None})
        with entry["lock"]:
            try:
                ttl = HEATMAP_TTL_OPEN_S if is_open() else HEATMAP_TTL_CLOSED_S
            except Exception:
                ttl = HEATMAP_TTL_OPEN_S
            hit = entry["hit"]
            if hit is None or time.time() - hit[0] > ttl:
                try:
                    doc = clean_json(mod.build_sector(sector, period) if sector else mod.build(universe, period))
                except ValueError as exc:
                    raise InputError("period", str(exc))
                except Exception as exc:
                    traceback.print_exc()
                    if hit is None:
                        raise ApiError(502, "The heat map could not be built: %s: %s" % (type(exc).__name__, exc))
                    doc = dict(hit[1], stale=True)
                else:
                    entry["hit"] = (time.time(), doc)
                cached = False
            else:
                doc, cached = hit[1], True
        doc = dict(doc)
        doc["mock"] = False
        doc["cached"] = cached
        return self.send_json(200, doc)

    def api_orderflow(self, query, board=False):
        """GET /api/orderflow (docs/design/orderflow.md): sectors ranked by buying for today, 3 days and 3 months, the
        most-bought stocks inside the top sectors and a reading per time frame. GET /api/orderflow/board: market
        depth, the sector flow lines and the bull / bear board of the F&O stocks. One shared build at a time each,
        cached."""
        if self.server.mock:
            path = os.path.join(MOCK_DIR, "orderflow_board.json" if board else "orderflow.json")
            if not os.path.isfile(path):
                raise ApiError(404, "The mock server has no order-flow sample; start without --mock for live data.")
            doc = read_json_file(path)
            doc["mock"] = True
            doc["cached"] = False
            return self.send_json(200, doc)
        mod = require_module("orderflow", "Order flow")
        market = optional_module("market")
        srv = self.server
        key = "board" if board else "view"
        if getattr(srv, "orderflow_locks", None) is None:
            srv.orderflow_locks = {"board": threading.Lock(), "view": threading.Lock()}
            srv.orderflow_hits = {"board": None, "view": None}
        with srv.orderflow_locks[key]:
            try:
                is_open = market is not None and market.session_status().get("state") in ("open", "pre_open")
            except Exception:
                is_open = True
            ttl = ORDERFLOW_TTL_OPEN_S if is_open else ORDERFLOW_TTL_CLOSED_S
            hit = srv.orderflow_hits[key]
            if hit is None or time.time() - hit[0] > ttl:
                try:
                    doc = clean_json(mod.live_board() if board else mod.market_view())
                except Exception as exc:
                    traceback.print_exc()
                    if hit is None:
                        raise ApiError(502, "Order flow could not be built: %s: %s" % (type(exc).__name__, exc))
                    doc = dict(hit[1], stale=True)
                else:
                    srv.orderflow_hits[key] = (time.time(), doc)
                cached = False
            else:
                doc, cached = hit[1], True
        doc = dict(doc)
        doc["mock"] = False
        doc["cached"] = cached
        return self.send_json(200, doc)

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
            raise InputError("interval", "interval must be 1d, 60m, 15m or 5m.")
        try:
            bars = int((query.get("bars") or ["180"])[0])
        except ValueError:
            raise InputError("bars", "bars must be a whole number.")
        if not 10 <= bars <= 2000:
            raise InputError("bars", "bars must be between 10 and 2000.")
        want_smc = (query.get("smc") or ["0"])[0].strip().lower()
        if want_smc not in ("0", "1", "true", "false", ""):
            raise InputError("smc", "smc must be 1 or 0.")
        want_smc = want_smc in ("1", "true")
        if self.server.mock:
            path = os.path.join(MOCK_DIR, mock_chart_name(symbol, interval))
            if not os.path.isfile(path):
                raise ApiError(404, "No mock chart for %s (%s)." % (symbol, interval), symbol=symbol)
            doc = slice_chart(read_json_file(path), bars)
            if want_smc:
                smc_path = os.path.join(MOCK_DIR, mock_chart_name(symbol, interval).replace("chart_", "smc_", 1))
                if os.path.isfile(smc_path):
                    extra = read_json_file(smc_path)
                    extra.pop("symbol", None)
                    extra.setdefault("available", True)
                    doc["smc"] = extra
                else:
                    doc["smc"] = {"available": False, "reason": "No SMC sample for %s (%s)." % (symbol, interval)}
            return self.send_json(200, doc)
        data = require_module("data", "The data layer")
        if interval == "1d":
            # the picker's own 2 years, so EMA 20/50/200 (seeded from their first SMA) print the same
            # values on the chart as in the pick's "Why this stock"; longer only for very long charts
            lookback = max(DAILY_CHART_LOOKBACK_DAYS, int((bars + 220) * 1.5) + 10) if bars > 300 \
                else DAILY_CHART_LOOKBACK_DAYS
        else:
            lookback = int(math.ceil((bars + 220) / float(BARS_PER_SESSION[interval])) * 1.6) + 4
        try:
            series = data.get_series(symbol, interval, lookback)
        except Exception as exc:
            what = {"1d": "daily", "5m": "5-minute", "15m": "15-minute", "60m": "60-minute"}[interval]
            raise ApiError(502, "No %s chart data for %s from the data providers: %s" % (what, symbol, exc), symbol=symbol)
        doc = chart_from_series(series, symbol, interval, bars)
        doc["gaps"] = chart_gaps(data, series, bars)
        if want_smc:
            doc["smc"] = real_chart_smc(series, interval, doc["bars"][0]["time"] if doc["bars"] else None)
        return self.send_json(200, doc)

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
        self.news_cache = {}                # hours -> (fetched_at, /api/news doc)
        self.news_lock = threading.Lock()
        self.heatmap_cache = {}             # (market, universe, period) -> {"lock", "hit": (fetched_at, doc)}
        self.heatmap_lock = threading.Lock()
        self.holdings_cache = {}            # portfolio id -> ((version, updated_at), fetched_at, view)
        self.holdings_lock = threading.Lock()
        self.holdings_store = None          # mock mode: a MemoryStore seeded from app/mock/holdings_sample.json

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
