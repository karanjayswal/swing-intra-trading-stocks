#!/usr/bin/env python3
"""Capture the real NSE fixtures used by tests/skills/test_scanner.py and test_entry.py.

    python3 tests/fixtures/skills/trader-scanner/capture.py            # what was run on 2026-11-24 01:45 IST

Writes Series.to_dict() files (nsetrader.data.write_fixture) through the normal data layer, with
Moneycontrol as the provider (Yahoo answers HTTP 429 from the capture network):

  tests/fixtures/skills/trader-scanner/<SYM>_1d.json.gz   NIFTY 50, about 2 years of daily bars
  tests/fixtures/skills/trader-scanner/<SYM>_5m.json.gz   NIFTY 50, 5-minute bars, the last ~6 sessions
  tests/fixtures/skills/trader-entry/<SYM>_5m.json.gz     RELIANCE, M&M, BAJAJ-AUTO, TCS 5-minute bars
  tests/fixtures/skills/trader-entry/<SYM>_1m.json.gz     the same four, 1-minute bars, the last ~2 sessions
  tests/fixtures/skills/trader-entry/<SYM>_1d.json.gz     the same four, daily bars (previous close)
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
sys.path.insert(0, ROOT)

from nsetrader import data, symbols  # noqa: E402

SCAN = HERE
ENTRY = os.path.join(os.path.dirname(HERE), "trader-entry")
ENTRY_SYMS = ["RELIANCE.NS", "M&M.NS", "BAJAJ-AUTO.NS", "TCS.NS"]


def grab(syms, interval, days, out):
    got = data.get_many(syms, interval, days, workers=4, providers="moneycontrol", use_cache=False)
    bad = []
    for sym, s in got.items():
        if isinstance(s, Exception):
            bad.append("%s: %s" % (sym, s))
            continue
        data.write_fixture(s, out)
    print("%s %s: %d of %d written to %s" % (interval, days, len(got) - len(bad), len(syms), out))
    for b in bad:
        print("  failed " + b)


def main():
    nifty50 = [r["symbol"] for r in symbols.universe("nifty50")]
    grab(nifty50, "1d", 730, SCAN)
    grab(nifty50, "5m", 10, SCAN)
    grab(ENTRY_SYMS, "5m", 10, ENTRY)
    grab(ENTRY_SYMS, "1m", 3, ENTRY)
    grab(ENTRY_SYMS, "1d", 30, ENTRY)


if __name__ == "__main__":
    main()
