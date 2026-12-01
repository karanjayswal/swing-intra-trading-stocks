#!/usr/bin/env python3
"""Rebuild the phase-3 --mock samples (intraday shorts and the zones on every pick) offline. No network.

    python3 app/mock/build_shorts.py            # everything below, then build_news_us.py's pick step
    python3 app/mock/build_shorts.py --no-live  # skip the live-check / news refresh at the end

Writes into app/mock/ (docs/design/shorts-zones.md):

  pick_intraday_short.json    nsetrader.picker.pick(side="short"): 1.0% intraday, ₹1,00,000, max loss ₹1,000, NIFTY 50,
                              on the offline market captures (tests/fixtures/market, real Moneycontrol bars) with the
                              clock pinned to Mon 23 Nov 2026 11:21 IST. KOTAKBANK.NS (a VWAP rejection short) is the
                              best pick; AXISBANK.NS and ICICIBANK.NS follow, not recommended. The server's mock mode
                              answers side short (and, without a route for the file below, side both) with it
  pick_intraday_both.json     the same picker with side="both": 0.6% intraday at 09:46 IST the same day, a mixed list
                              (RELIANCE.NS long best, a TATASTEEL.NS short among the alternatives). The server needs a
                              route to serve it for side both (mock_pick_file)
  chart_<SYM>_{5m,1d}.json    for the symbols of those two samples that had no chart yet: the captures' bars through
                              the sample's moment (5-minute) and the last 260 sessions (daily), drawn by the server's
                              own chart_from_series. Existing chart files are never touched
  pick_swing.json, pick_intraday.json, pick_next_session.json, pick_no_result.json
                              every (long) pick gains "side", "texts", "zones" and the side keys of "orders", built by
                              picker._texts / picker._zones from its own levels (the stand-in engine of build_mock.py
                              does not write them); the stale "Yahoo answered HTTP 429" data note is dropped (Yahoo is
                              no longer a default provider)

At the end it runs build_news_us.py's pick step (live check with zone_status, news) over every pick sample, including the
two above, and rebuilds livecheck.json (the "Re-check now" answer), whose checks are keyed by symbol: a symbol that is a
long in one sample and a short in another keeps the first sample's check (the page ignores a check for the other side).

Educational tool, not investment advice.
"""

import argparse
import gzip
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MARKET = os.path.join(ROOT, "tests", "fixtures", "market")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "app"))
sys.path.insert(0, HERE)

import build_news_us as p2                     # noqa: E402  (clears the engine's env vars, sets a temp cache)
from nsetrader import data, market, picker, setups  # noqa: E402
import server                                  # noqa: E402  (chart_from_series, mock_chart_name)

LONG_FILES = ("pick_swing.json", "pick_intraday.json", "pick_next_session.json", "pick_no_result.json")
STALE_NOTES = ("Yahoo answered HTTP 429",)
SAMPLES = {
    "pick_intraday_short.json": dict(now="2026-11-23 11:21", side="short", target_pct=1.0),
    "pick_intraday_both.json": dict(now="2026-11-23 09:46", side="both", target_pct=0.6),
}
CAPITAL, RISK = 100000, 1000
FIXTURE_NOTE = "Offline fixtures ($NSETRADER_FIXTURES)"
SAMPLE_NOTE = ("Sample: real Moneycontrol 5-minute and daily bars of Mon 23 Nov 2026 (offline captures), replayed by "
               "the picker at %s IST; not live data")


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return json.load(fh)


def picks_of(r):
    return [p for p in [r.get("best")] + list(r.get("alternatives") or []) if p]


# ----------------------------------------------------------------------------- zones + texts on the long samples

def long_candidate(p):
    """The candidate dict picker._zones / _texts read, rebuilt from a (long) Pick of the stand-in engine."""
    e, s, t = p["entry"]["price"], p["stop"]["price"], p["target"]["price"]
    st = setups.Setup(id=p["setup"]["id"], label=p["setup"]["label"], style="intraday" if p["chart"]["interval"] == "5m"
                      else "swing", entry_type=p["entry"]["type"], entry=e, stop=s, stop_basis=p["stop"].get("basis") or "",
                      ta_target=p["target"].get("ta_target"), ta_basis=p["target"].get("ta_basis"),
                      score=p["setup"].get("score") or 50, signals=[], reasons=[],
                      valid_until=p["entry"].get("valid_until"), bar_index=0, meta={}, side="long")
    return {"setup": st, "entry": e, "stop": s, "target": t, "side": "long", "position": {"qty": p["position"]["qty"]},
            "orders": {"buy_limit": p["orders"]["buy_limit"], "sell_limit": None}}


def add_zones(name):
    r = load(name)
    ctx = {"mode": r["mode"], "pct": r["inputs"]["target_pct"], "flat_by": (r.get("horizon") or {}).get("flat_by") or "15:15"}
    for p in picks_of(r):
        c = long_candidate(p)
        p["side"] = "long"
        p["setup"]["side"] = "long"
        o = p["orders"]
        o.update(side="long", entry_limit=o["buy_limit"], entry_transaction="BUY", exit_transaction="SELL")
        p["texts"] = picker._texts(c)
        p["zones"] = picker._zones(c, ctx)
    r.setdefault("inputs", {}).setdefault("side", "long")
    r["inputs"].setdefault("side_used", "long")
    d = r.get("data") or {}
    d["notes"] = [n for n in d.get("notes") or [] if not str(n).startswith(STALE_NOTES)]
    p2.save(name, r)
    print("   ", ", ".join("%s %s" % (p["symbol"], p["zones"]["target_zone"]["kind"]) for p in picks_of(r)))


# ----------------------------------------------------------------------------- the real picker: short / both

def fixture(symbol, iv):
    path = os.path.join(MARKET, "%s_%s.json.gz" % (symbol, iv))
    if not os.path.isfile(path):
        return None
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return data.Series.from_dict(json.load(fh))


def cut(series, n_keep, until_ts=None):
    """The last n_keep bars (completed by until_ts, a bar is complete 5 minutes after its start)."""
    idx = [i for i, t in enumerate(series.t) if until_ts is None or t + 300 <= until_ts]
    idx = idx[-n_keep:]
    pick = lambda xs: [xs[i] for i in idx]  # noqa: E731
    return data.Series(symbol=series.symbol, interval=series.interval, provider="moneycontrol", t=pick(series.t),
                       o=pick(series.o), h=pick(series.h), l=pick(series.l), c=pick(series.c), v=pick(series.v))


def write_charts(symbol, now):
    until = int(market.parse_now(now).timestamp())
    for iv, bars, keep, upto in (("5m", 375, 375 + 600, until), ("1d", 260, 260 + 400, None)):
        name = server.mock_chart_name(symbol, iv)
        if os.path.isfile(os.path.join(HERE, name)):
            continue
        s = fixture(symbol, iv)
        if s is None:
            print("    no %s capture for %s" % (iv, symbol))
            continue
        p2.save(name, server.chart_from_series(cut(s, keep, upto), symbol, iv, bars))


def run_sample(name, spec):
    os.environ["NSETRADER_FIXTURES"] = MARKET
    try:
        r = picker.pick(capital=CAPITAL, target_pct=spec["target_pct"], period="intraday", risk_amount=RISK,
                        universe="nifty50", now=spec["now"], side=spec["side"], live_check=False, news=False)
    finally:
        os.environ.pop("NSETRADER_FIXTURES", None)
    d = r.setdefault("data", {})
    d["providers_used"] = ["moneycontrol"]
    d["notes"] = [(SAMPLE_NOTE % spec["now"][11:]) if str(n).startswith(FIXTURE_NOTE) else n for n in d.get("notes") or []]
    r.pop("live_check", None)
    r.pop("news", None)
    for p in picks_of(r):
        p.pop("live_check", None)
        p.pop("news", None)
        write_charts(p["symbol"], spec["now"])
    p2.save(name, r)
    print("    best %s; %s" % ((r.get("best") or {}).get("symbol"),
                               ", ".join("%s %s %s" % (p["side"], p["symbol"], "ok" if p["eligible"] else "no") for p in picks_of(r))))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-live", action="store_true", help="skip the live check / news refresh (build_news_us.py)")
    args = ap.parse_args(argv)
    try:
        for name in LONG_FILES:
            add_zones(name)
        for name, spec in SAMPLES.items():
            run_sample(name, spec)
        if not args.no_live:
            real = p2.net.fetch
            try:
                p2.build_picks()
                p2.build_livecheck()
            finally:
                p2.net.fetch = real
    finally:
        import shutil
        shutil.rmtree(p2.CACHE, ignore_errors=True)


if __name__ == "__main__":
    main()
