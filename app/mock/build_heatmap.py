"""Rebuild the heat map samples for `python3 app/server.py --mock` from live data (docs/design/heatmap.md §8).

    python3 app/mock/build_heatmap.py            # every sample below
    python3 app/mock/build_heatmap.py --only in  # just the NSE ones (or --only us)

Writes app/mock/heatmap_<universe>_<period>.json (NSE) and app/mock/us_heatmap_<universe>_<period>.json (US):
NIFTY 50 for every period, NIFTY 200 for 1 day, the S&P 100 for 1d / 1w / 1m / 3m / ytd / 1y and the US top
500 for 1 day, and sector drill-downs (heatmap_sector_<INDEX>_<period>.json: NIFTY BANK 1d / 1m, NIFTY ENERGY,
NIFTY IT; us_heatmap_sector_<ETF>_<period>.json: XLK, XLF, QQQ). The documents are what nsetrader.heatmap.build / nsetrader.us.heatmap.build answer, with
"mock": true and the capture time; the mock server serves them as they are.
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

IN_SAMPLES = [("nifty50", p) for p in ("1d", "1w", "1m", "3m", "6m", "ytd", "1y")] + [("nifty200", "1d")]
US_SAMPLES = [("sp100", p) for p in ("1d", "1w", "1m", "3m", "ytd", "1y")] + [("us500", "1d")]
IN_SECTORS = [("NIFTY BANK", "1d"), ("NIFTY ENERGY", "1d"), ("NIFTY IT", "1d"), ("NIFTY BANK", "1m")]
US_SECTORS = [("XLK", "1d"), ("XLF", "1d"), ("QQQ", "1d")]


def slug(name):
    import re
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")


def write(name, doc):
    doc = dict(doc, mock=True)
    path = os.path.join(HERE, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")
    print("wrote %s (%d rows, %.0f KB)" % (name, len(doc["rows"]), os.path.getsize(path) / 1024))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", choices=("in", "us"))
    args = ap.parse_args(argv)
    if args.only in (None, "in"):
        from nsetrader import heatmap
        for u, p in IN_SAMPLES:
            write("heatmap_%s_%s.json" % (u, p), heatmap.build(u, p))
        for name, p in IN_SECTORS:
            write("heatmap_sector_%s_%s.json" % (slug(name), p), heatmap.build_sector(name, p))
    if args.only in (None, "us"):
        from nsetrader.us import heatmap as us_heatmap
        for u, p in US_SAMPLES:
            write("us_heatmap_%s_%s.json" % (u, p), us_heatmap.build(u, p, deadline_s=240))
        for etf, p in US_SECTORS:
            write("us_heatmap_sector_%s_%s.json" % (etf, p), us_heatmap.build_sector(etf, p, deadline_s=240))
    return 0


if __name__ == "__main__":
    sys.exit(main())
