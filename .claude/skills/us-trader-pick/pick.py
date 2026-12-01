#!/usr/bin/env python3
"""us-trader-pick: the best US stock (NYSE/Nasdaq S&P 100 large caps) for your dollars, target %, holding
period and the dollars you can lose. US ONLY: for NSE India use trader-pick.

A thin wrapper so the skill runs from anywhere: it puts the project (three folders up, the folder that
holds nsetrader/) on sys.path and runs `python3 -m nsetrader.us` with the same flags.

    python3 pick.py --capital 10000 --pct 5 --horizon 2w --risk 100 --json
    python3 pick.py --capital 25k --pct 3 --horizon 1m --risk-pct 0.5 --symbols AAPL MSFT NVDA BRK.B
    python3 pick.py status            # is NYSE open now (ET and IST)

Exit 0 = a best stock, 1 = none passed (closest shown), 2 = bad input or no data. Not investment advice.
"""

import os
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader.us import cli  # noqa: E402

if __name__ == "__main__":
    sys.exit(cli.main(sys.argv[1:]))
