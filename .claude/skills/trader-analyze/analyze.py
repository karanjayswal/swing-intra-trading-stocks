#!/usr/bin/env python3
"""trader-analyze: one NSE stock in depth (price, upside odds from method V, technical + SMC, fundamentals,
news, big money, verdict).

A thin wrapper so the skill runs from anywhere: it puts the project (three folders up, the folder that
holds nsetrader/) on sys.path and runs `python3 -m nsetrader analyze` with the same arguments.

    python3 analyze.py reliance --json
    python3 analyze.py "tata motors"                    # two listings: lists both, exit 3
    python3 analyze.py 'M&M.NS' --pct 3 --horizon 2w --json

Arguments (all of nsetrader.cli's analyze): NAME (a company name or a .NS symbol), --pct (the rise asked
about, default 5), --horizon (1d, 1w, 2w, 1m, 3m; default 1w), --json, --now "YYYY-MM-DD HH:MM" (IST),
--quiet. Exit 0 = an analysis, 3 = no single stock for the name (the choices are printed), 1 = bad input.
Not investment advice.
"""

import os
import sys

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import cli  # noqa: E402

if __name__ == "__main__":
    sys.exit(cli.main(["analyze"] + sys.argv[1:]))
