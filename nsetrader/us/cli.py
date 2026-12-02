"""Command line for nsetrader.us.recommend().

    python3 -m nsetrader.us --capital 10000 --pct 5 --horizon 2w --risk 100
    python3 -m nsetrader.us --capital 25k --pct 3 --horizon 1w --risk-pct 0.5 --symbols AAPL MSFT NVDA
    python3 -m nsetrader.us --json > pick.json
    python3 -m nsetrader.us status            # NYSE open / closed / holiday now, in ET and IST
    python3 -m nsetrader.us analyze apple --pct 5 --horizon 1w   # one page about one US stock (analysts too)

Exit codes: 0 a best stock was found, 1 none passed (closest candidates shown), 2 bad input or no data.
analyze: 0 done, 2 bad input, 3 the name matched no single US stock (the choices are printed).
"""

import argparse
import json
import sys

from nsetrader.us import market
from nsetrader.us.pick import format_text, recommend, universes


def _parser():
    ap = argparse.ArgumentParser(prog="python3 -m nsetrader.us",
                                 description="US stock pick (NYSE/Nasdaq large caps). Educational, not investment advice.")
    ap.add_argument("command", nargs="?", default="pick", choices=["pick", "status", "analyze"],
                    help="pick (default), status (is NYSE open now) or analyze <ticker or name>")
    ap.add_argument("query", nargs="*", help="analyze: the ticker or company name (AAPL, apple, brk-b)")
    ap.add_argument("--capital", default="10000", help="dollars available, e.g. 10000, 25k (default 10000)")
    ap.add_argument("--pct", type=float, default=None, help="target move in %% (default 5)")
    ap.add_argument("--horizon", default=None, help="holding period: 2d, 1w, 2w, 1m, 3m, Nd/Nw/Nm (default 2w; "
                                                    "analyze: 1d, 1w, 2w, 1m or 3m, default 1w)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--risk", help="most you can lose on the trade, in dollars (e.g. 100, 1.5k)")
    g.add_argument("--risk-pct", type=float, help="most you can lose, as %% of capital (default 1)")
    ap.add_argument("--top", type=int, default=5, help="picks to return, best included (default 5)")
    ap.add_argument("--universe", default="sp100", choices=sorted(universes()), help="bundled list (default sp100)")
    ap.add_argument("--symbols", nargs="+", help="your own tickers instead of the universe (AAPL BRK.B ...)")
    ap.add_argument("--now", help="pin the clock: 'YYYY-MM-DD HH:MM' in ET (demos, tests)")
    ap.add_argument("--deadline", type=float, help="time budget in seconds (default 600; 240 on Vercel)")
    ap.add_argument("--no-fundamentals", action="store_true", help="skip SEC fundamentals")
    ap.add_argument("--no-copycat", action="store_true", help="skip the 13F copycat signal")
    ap.add_argument("--no-news", action="store_true", help="skip headlines")
    ap.add_argument("--offline", metavar="DIR", help="read every request from files in DIR (tests)")
    ap.add_argument("--workers", type=int, default=12, help="parallel price downloads (default 12)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--quiet", action="store_true", help="no progress on stderr")
    return ap


def main(argv=None):
    a = _parser().parse_args(argv)
    if a.command == "status":
        st = market.market_status(a.now)
        print(json.dumps(st, indent=1) if a.json else st["text"])
        return 0
    if a.command == "analyze":
        return _analyze(a)
    if a.query:
        sys.stderr.write("error: unexpected arguments %s (did you mean: analyze %s?)\n" % (" ".join(a.query), " ".join(a.query)))
        return 2
    a.pct = 5.0 if a.pct is None else a.pct
    a.horizon = a.horizon or "2w"
    sig = [s for s, off in (("fundamentals", a.no_fundamentals), ("copycat", a.no_copycat), ("news", a.no_news))
           if not off]

    def prog(stage, done, total, msg):
        if not a.quiet and stage == "Prices" and (done % 10 == 0 or done == total):
            sys.stderr.write("prices %d/%d\n" % (done, total))

    try:
        res = recommend(capital_usd=a.capital, target_pct=a.pct, horizon=a.horizon, risk_usd=a.risk,
                        risk_pct=a.risk_pct, top=a.top, universe=a.universe, symbols=a.symbols, now=a.now,
                        progress=prog, deadline_s=a.deadline, signals=sig, offline=a.offline, workers=a.workers)
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    if a.json:
        print(json.dumps(res, indent=1, default=str))
    else:
        print(format_text(res))
    if res["best"]:
        return 0
    return 2 if not res["data"]["loaded"] else 1


def _analyze(a):
    from nsetrader.us import analyze as us_analyze
    q = " ".join(a.query or [])

    def prog(stage, done, total, msg):
        if not a.quiet:
            sys.stderr.write("  %-12s %s\n" % (stage, msg))

    try:
        res = us_analyze.analyze(q, target_pct=a.pct, horizon=a.horizon or "1w", now=a.now, progress=prog,
                                 offline=a.offline, deadline_s=a.deadline)
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    print(json.dumps(res, indent=1, default=str) if a.json else us_analyze.format_text(res))
    return 0 if res.get("ok") else 3
