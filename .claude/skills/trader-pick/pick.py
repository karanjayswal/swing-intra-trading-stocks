#!/usr/bin/env python3
"""trader-pick: the best NSE stock for your capital, target %, period and the risk you can take.

A thin wrapper so the skill runs from anywhere: it puts the project (three folders up, the folder that
holds nsetrader/) on sys.path and runs `python3 -m nsetrader pick` with the same flags.

    python3 pick.py --capital 500000 --pct 3 --period 1w --risk 30000 --json
    python3 pick.py --capital 2L --pct 1.5 --period intraday --risk "Rs 5,000" --universe nifty200
    python3 pick.py --capital 500000 --pct 3 --period 2w --risk 1% --symbols 'TCS.NS,M&M.NS' --write-plan

Flags (all of nsetrader.cli's pick): --capital, --pct, --period (intraday, 2d, 1w, 2w, 1m, 3m, Nd),
--risk (rupees: 30000, 30k, "Rs 30,000", "₹30,000"; or "1%" of capital), --risk-pct, --universe
(nifty50/100/200/500, all), --symbols, --top, --no-live-check, --no-news, --json, --write-plan [PATH] (default trader/plan.json in
the current folder), --now "YYYY-MM-DD HH:MM" (IST), --quiet. Exit 0 = a result (with or without a
pick), 1 = bad input or no data. Not investment advice.
"""

import os
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import cli  # noqa: E402

if __name__ == "__main__":
    sys.exit(cli.main(["pick"] + sys.argv[1:]))
