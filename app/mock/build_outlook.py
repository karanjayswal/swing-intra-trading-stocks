#!/usr/bin/env python3
"""Add "Levels and long term" (DESIGN §10.11) and the time frames (DESIGN §10.12) to the --mock analysis samples.
No network.

    python3 app/mock/build_outlook.py

analysis_RELIANCE.json, analysis_M_and_M.json gain "outlook": nsetrader.analyze.outlook_block on the daily bars of
tests/fixtures/market (the same bars the samples were built from) and NIFTY 50, with the sample's own technical
levels, fundamentals and analysts blocks, in nsetrader.analyze.KEYS order; and "timeframe" with the time-frame-aware
"summary" for the default 1 week.

analysis_RELIANCE_timeframes.json, analysis_M_and_M_timeframes.json hold, for every time frame (1d ... 5y), what the
page changes for it: {"<hz>": {"timeframe", "verdict", "summary", "odds"}} (nsetrader.analyze.timeframe_block,
verdict and stocksummary on the sample's blocks; the odds question answered by the mock server's own
mock_odds_query, for 3 months beyond 3 months, so the card and the time-frame text quote the same numbers).
app/server.py's mock mode swaps them in for the time frame asked. The fixtures hold about two years of bars, so the
3- and 5-year views say they cover only those two years. build_analysis.py runs this last, after build_analysts.py
(the blocks read the analysts' median target and count). Gemini is off: the summaries say "rules".
Educational tool, not investment advice.
"""

import copy
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["NSETRADER_FIXTURES"] = os.path.join(ROOT, "tests", "fixtures", "market")
os.environ["NSETRADER_GEMINI"] = "0"

from nsetrader import analyze, data, stocksummary  # noqa: E402


def clean(obj):
    return json.loads(json.dumps(obj, default=str, allow_nan=False))


def _server():
    """app/server.py as a module, for its mock_odds_query (the answer the mock gives a typed question)."""
    spec = importlib.util.spec_from_file_location("nsetrader_mock_server", os.path.join(ROOT, "app", "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _odds_for(srv, odds, hz):
    o = copy.deepcopy(odds or {})
    if not o.get("available"):
        return o
    ohz = hz if hz in analyze.ODDS_HORIZONS else analyze.ODDS_HORIZONS[-1]
    q = o.get("query") or {}
    if q.get("horizon") != ohz:
        o["query"] = srv.mock_odds_query(o, q.get("pct", analyze.DEFAULT_PCT), ohz)
        o["query"]["default"] = q.get("default", True)
    if ohz != hz:
        o["query"]["asked_horizon"] = hz
        o["horizon_note"] = analyze.ODDS_STOP_NOTE % analyze.HORIZON_LABEL[hz]
    return o


def timeframes(r, daily, index, srv):
    """{hz: {"timeframe", "verdict", "summary", "odds"}} for every time frame, from the sample's blocks."""
    span_daily = data.get_series(r["symbol"], "1d", max(analyze.SPAN_LOOKBACK_DAYS.values()), providers=["fixture"])
    span_index = data.index_series(analyze.INDEX, "1d", max(analyze.SPAN_LOOKBACK_DAYS.values()), providers=["fixture"])
    short = analyze._short_name(r.get("name"), r["symbol"][:-3])
    an = r.get("analysts") or {}
    blocks = {"technical": r.get("technical"), "news": r.get("news"), "big_money": r.get("big_money"),
              "fundamentals": r.get("fundamentals")}
    out = {}
    for hz in analyze.HORIZONS:
        long_bars = hz in analyze.SPAN_LOOKBACK_DAYS
        o = _odds_for(srv, r.get("odds"), hz)
        v = analyze.verdict(blocks, hz)
        tf = analyze.timeframe_block(hz, daily=span_daily if long_bars else daily,
                                     index=span_index if long_bars else index, odds_block=o, tech=r.get("technical"),
                                     smc_b=r.get("smc"), news=r.get("news"), fund=r.get("fundamentals"),
                                     outlook_b=r.get("outlook"), an=an, v=v)
        summ = stocksummary.summarize(
            company=short, ticker=r["symbol"], market="NSE India", currency="Indian rupees",
            facts=analyze._facts(r.get("price"), v, an, o, r.get("technical"), r.get("fundamentals"), r.get("news"),
                                 r.get("big_money"), tf=tf, outlook_b=r.get("outlook")),
            about=an.get("profile"), timeframe=analyze._summary_timeframe(tf))
        out[hz] = {"timeframe": tf, "verdict": v, "summary": summ, "odds": o}
    return out


def build(name, srv):
    path = os.path.join(HERE, name)
    with open(path, encoding="utf-8") as fh:
        r = json.load(fh)
    daily = data.get_series(r["symbol"], "1d", analyze.DAILY_LOOKBACK_DAYS, providers=["fixture"])
    index = data.index_series(analyze.INDEX, "1d", analyze.DAILY_LOOKBACK_DAYS, providers=["fixture"])
    r["outlook"] = analyze.outlook_block(daily, index, r.get("price"), r.get("technical"), r.get("fundamentals"),
                                         r.get("analysts"))
    tfs = timeframes(r, daily, index, srv)
    r["timeframe"] = tfs["1w"]["timeframe"]
    r["summary"] = tfs["1w"]["summary"]
    out = {k: r[k] for k in analyze.KEYS if k in r}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(clean(out), fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    side = name.replace(".json", "_timeframes.json")
    with open(os.path.join(HERE, side), "w", encoding="utf-8") as fh:
        json.dump(clean(tfs), fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    lt = r["outlook"]["long_term"]
    print("wrote %s: long term %s (%s)" % (name, lt["label"], lt["summary"]))
    print("wrote %s: %s" % (side, ", ".join("%s %s" % (k, x["verdict"].get("label")) for k, x in tfs.items())))


def main():
    srv = _server()
    for name in ("analysis_RELIANCE.json", "analysis_M_and_M.json"):
        build(name, srv)


if __name__ == "__main__":
    main()
