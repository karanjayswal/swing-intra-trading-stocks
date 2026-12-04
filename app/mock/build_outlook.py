#!/usr/bin/env python3
"""Add "Levels and long term" (DESIGN §10.11) to the --mock analysis samples. No network.

    python3 app/mock/build_outlook.py

analysis_RELIANCE.json, analysis_M_and_M.json gain "outlook": nsetrader.analyze.outlook_block on the daily bars of
tests/fixtures/market (the same bars the samples were built from) and NIFTY 50, with the sample's own technical
levels, fundamentals and analysts blocks, in nsetrader.analyze.KEYS order. build_analysis.py runs this last, after
build_analysts.py (the block reads the analysts' median target and count).
Educational tool, not investment advice.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["NSETRADER_FIXTURES"] = os.path.join(ROOT, "tests", "fixtures", "market")

from nsetrader import analyze, data  # noqa: E402


def build(name):
    path = os.path.join(HERE, name)
    with open(path, encoding="utf-8") as fh:
        r = json.load(fh)
    daily = data.get_series(r["symbol"], "1d", analyze.DAILY_LOOKBACK_DAYS, providers=["fixture"])
    index = data.index_series(analyze.INDEX, "1d", analyze.DAILY_LOOKBACK_DAYS, providers=["fixture"])
    r["outlook"] = analyze.outlook_block(daily, index, r.get("price"), r.get("technical"), r.get("fundamentals"),
                                         r.get("analysts"))
    out = {k: r[k] for k in analyze.KEYS if k in r}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(json.loads(json.dumps(out, default=str, allow_nan=False)), fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    lt = r["outlook"]["long_term"]
    print("wrote %s: long term %s (%s)" % (name, lt["label"], lt["summary"]))


def main():
    for name in ("analysis_RELIANCE.json", "analysis_M_and_M.json"):
        build(name)


if __name__ == "__main__":
    main()
