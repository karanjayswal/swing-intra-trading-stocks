#!/usr/bin/env python3
"""Rebuild the --mock answers of GET /api/ticker from the real market fixtures (no network).

    python3 app/mock/build_ticker.py

ticker.json       NSE closed (the --mock "closed" and "holiday" states): app/server.py's own
                  build_ticker() on tests/fixtures/market with the clock at Tue 24 Nov 2026 10:16 IST,
                  so NIFTY 50 and its 50 constituents show the Mon 23 Nov close.
ticker_open.json  NSE open (the --mock "open" state, the intraday sample's moment, Mon 23 Nov 10:12 IST):
                  NIFTY 50 and the 15 stocks that have 5-minute fixtures, at the 10:05 bar (ending 10:10),
                  against the Fri 20 Nov close; the 23 Nov daily candle is the one still forming.

The fixtures are real Moneycontrol / NSE data captured on 2026-11-24 (tests/fixtures/market/README.md).
"""

import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
FIX = os.path.join(ROOT, "tests", "fixtures", "market")
os.environ["NSETRADER_FIXTURES"] = FIX
os.environ.pop("NSETRADER_PROVIDERS", None)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(HERE))

import server  # noqa: E402  (app/server.py)
from nsetrader import data, market, symbols  # noqa: E402

IST = server.IST
OPEN_NOW = "2026-11-23 10:12"
CLOSED_NOW = "2026-11-24 10:16"
INTRA_SYMBOLS = ["RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "TCS.NS", "SBIN.NS", "BHARTIARTL.NS",
                 "AXISBANK.NS", "KOTAKBANK.NS", "LT.NS", "ITC.NS", "M&M.NS", "BAJFINANCE.NS", "TATASTEEL.NS",
                 "BAJAJ-AUTO.NS"]


class Live:
    """A daily Series plus today's forming bar, shaped like data.Series for ticker_index_entry()."""

    def __init__(self, daily, bars5):
        d0 = dt.datetime.fromtimestamp(bars5.t[0], IST).date()
        self.provider = daily.provider
        self.o = list(daily.o) + [bars5.o[0]]
        self.h = list(daily.h) + [max(bars5.h)]
        self.l = list(daily.l) + [min(bars5.l)]
        self.c = list(daily.c) + [bars5.c[-1]]
        self.dates = [daily.date(i) for i in range(len(daily))] + [d0]
        self.last_bar_complete = False

    def __len__(self):
        return len(self.c)

    def date(self, i):
        return self.dates[i]


def today_5m(series, day):
    out = series.session(day)
    if not len(out):
        raise SystemExit("no 5-minute bars for %s on %s" % (series.symbol, day))
    return out


def write(name, doc):
    with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    ix = doc["indices"][0] if doc["indices"] else {}
    print("wrote %s: %s %s (%s%%), %d movers, breadth %s" % (
        name, ix.get("name"), ix.get("last"), ix.get("change_pct"), len(doc["movers"]), doc["breadth"]))


def closed():
    os.environ["NSETRADER_NOW"] = CLOSED_NOW
    doc = server.build_ticker(data, symbols, market)
    doc["generated_at"] = "2026-11-24T10:16:03+05:30"
    doc["state"] = "holiday"
    write("ticker.json", doc)


def open_session():
    os.environ["NSETRADER_NOW"] = OPEN_NOW
    day = dt.date(2026, 11, 23)
    nifty_d = data.index_series("NIFTY 50", "1d", 120)          # ends Fri 20 Nov: 23 Nov has not closed yet
    nifty_5 = today_5m(data.index_series("NIFTY 50", "5m", 5), day)
    index = server.ticker_index_entry(Live(nifty_d, nifty_5), "NIFTY 50")
    rows = []
    for sym in INTRA_SYMBOLS:
        d1 = data.get_series(sym, "1d", 15)
        b5 = today_5m(data.get_series(sym, "5m", 5), day)
        rows.append((sym, b5.c[-1], d1.c[-1], day.isoformat()))
    movers = server.ticker_movers(rows)
    last_end = dt.datetime.fromtimestamp(nifty_5.t[-1] + 300, IST)
    doc = {"generated_at": "2026-11-23T10:12:40+05:30", "as_of": index["as_of"],
           "as_of_time": last_end.isoformat(timespec="seconds"), "intraday": True, "delayed": True,
           "universe": "nifty50", "indices": [index], "movers": movers, "breadth": server.ticker_breadth(movers),
           "providers": ["fixture"], "state": "open",
           "notes": ["Sample: the 15 NIFTY 50 stocks with 5-minute fixtures, at the bar ending %s IST"
                     % last_end.strftime("%H:%M")]}
    write("ticker_open.json", doc)


if __name__ == "__main__":
    closed()
    open_session()
