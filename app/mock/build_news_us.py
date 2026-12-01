#!/usr/bin/env python3
"""Rebuild the phase-2 --mock samples (live check, news, US stocks) from offline fixtures. No network.

    python3 app/mock/build_news_us.py              # everything below
    python3 app/mock/build_news_us.py --no-picks   # leave pick_*.json alone
    python3 app/mock/build_news_us.py --only analysis   # just the analysis samples' news block

Writes into app/mock/ (docs/design/livecheck.md, news.md, us.md):

  pick_swing.json, pick_intraday.json,      each Pick gains "live_check" (livecheck.summary of livecheck.check run on
  pick_next_session.json,                   the bars of its own chart_<SYM>_{5m,1d}.json at the result's generated_at,
  pick_no_result.json                       quote off; picker._live_apply's rules) and "news" (picker._news_work /
                                            _finish_news on the Economic Times captures with the clock pinned to
                                            generated_at; no Gemini key, so the lexicon answers and says so); the
                                            result gains the "live_check" and "news" blocks and their data notes
  livecheck.json                            POST /api/livecheck ("Re-check now"): check_many a few minutes after each
                                            sample. Intraday: Mon 23 Nov 10:16 IST with the full-session 5-minute
                                            fixtures where they exist (BAJAJ-AUTO.NS and TCS.NS are invalidated: their
                                            buy-stops traded in the 10:10 bar), the chart bars otherwise
  news_market.json                          GET /api/news: newspicks.market_news() on the ET captures of Tue 1 Dec 2026
                                            16:30 IST. Gemini is not reachable offline, so its answers are constructed:
                                            the macro digest is tests/fixtures/news/gemini/macro_response.json and the
                                            headline readings come from a small keyword reader below. The sample says so
                                            in its "notes" (shown on the page)
  news_picks.json                           POST /api/news-picks job result {"news": newspicks.suggest(), "pick":
                                            picker.pick() on the news symbols}. The market fixtures end on Mon 23 Nov, so
                                            the picker runs as of Tue 24 Nov 10:00 IST (also said in the notes)
  us_pick.json, us_status.json              nsetrader.us.recommend() / market.market_status() on tests/fixtures/us with
                                            the clock pinned to Tue 1 Dec 2026 10:00 ET
  analysis_RELIANCE.json, analysis_M_and_M.json
                                            the "news" block becomes newsscore.news() on the captures as of Tue 24 Nov
                                            10:00 IST (The Economic Times headlines and NSE filings; no Gemini key, so the
                                            lexicon reads them and says so), and the verdict is recomputed with that news
                                            score (build_analysis.verdict, same weights). build_analysis.py calls this step
                                            with --only analysis after it writes those files

Educational tool, not investment advice.
"""

import argparse
import copy
import datetime as dt
import gzip
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
FIX = os.path.join(ROOT, "tests", "fixtures")
MARKET = os.path.join(FIX, "market")
US_FIX = os.path.join(FIX, "us")
sys.path.insert(0, ROOT)

CACHE = tempfile.mkdtemp(prefix="nsetrader-mock-p2-")
for k in ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_MAX_CALLS_PER_HOUR", "NSETRADER_GEMINI", "NSETRADER_FIXTURES",
          "NSETRADER_PROVIDERS", "NSETRADER_NOW", "NSETRADER_US_NOW", "NSETRADER_LIVECHECK", "NSETRADER_PICK_NEWS"):
    os.environ.pop(k, None)
os.environ["NSETRADER_CACHE"] = CACHE
os.environ["NSETRADER_ENV_FILE"] = os.path.join(CACHE, "no.env")          # never read the user's .env (a key)

from nsetrader import data, env, gemini, livecheck, market, net, newspicks, picker  # noqa: E402
from tests.test_gemini import FAKE_KEY, fixture as gem_fixture, wrap as gem_wrap  # noqa: E402
from tests.test_newsfeed import ETNet  # noqa: E402   (serves tests/fixtures/news by URL)

PICK_FILES = ("pick_swing.json", "pick_intraday.json", "pick_next_session.json", "pick_no_result.json",
              "pick_intraday_short.json", "pick_intraday_both.json")      # the last two: build_shorts.py (phase 3)
NEWS_NOW = "2026-12-01 16:30"              # the ET captures: Tue 1 Dec 2026, 16:50-17:15 IST
NEWS_PICK_NOW = "2026-11-24 10:00"         # the market fixtures end on Mon 23 Nov (captured on the 24 Nov holiday)
US_NOW = "2026-12-01 10:00"                # ET; the US price fixtures end on Mon 30 Nov
US_SYMBOLS = ["AAPL", "ABBV", "TMO", "DUK", "MSFT"]
RECHECK_AT = {"pick_intraday.json": "2026-11-23T10:16:00+05:30", "pick_next_session.json": "2026-11-23T16:45:00+05:30",
              "pick_swing.json": "2026-11-24T10:20:00+05:30", "pick_no_result.json": "2026-11-24T10:20:00+05:30",
              "pick_intraday_short.json": "2026-11-23T11:24:00+05:30", "pick_intraday_both.json": "2026-11-23T09:49:00+05:30"}
GEMINI_SAMPLE_NOTE = ("Sample data: the headlines are real Economic Times captures of Tue 1 Dec 2026; the Gemini "
                      "readings and the macro digest are constructed test answers (no live model call offline).")
PICK_SAMPLE_NOTE = ("Sample data: the charts were checked on the offline market captures, whose last session is "
                    "Mon 23 Nov 2026, a week before these headlines; live, both are read at the same moment.")


# ----------------------------------------------------------------------------- helpers

def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        return json.load(fh)


def scrub(obj):
    """No local paths in a sample (tests/test_server.py checks it)."""
    text = json.dumps(obj, ensure_ascii=False, allow_nan=False)
    text = text.replace(ROOT + os.sep, "").replace(ROOT, "").replace(CACHE, "<cache>")
    return json.loads(text)


def save(name, obj):
    obj = scrub(obj)
    path = os.path.join(HERE, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print("wrote", os.path.relpath(path, ROOT))


def stem(symbol):
    return symbol.replace(".NS", "").replace("&", "_and_")


def chart_series(symbol, iv):
    """A data.Series from app/mock/chart_<SYM>_<iv>.json (the bars the page draws). Chart times: a date for 1d,
    IST wall-clock seconds for 5m (server.chart_from_series shifts by +05:30)."""
    path = os.path.join(HERE, "chart_%s_%s.json" % (stem(symbol), iv))
    if not os.path.isfile(path):
        return None
    doc = load(os.path.basename(path))
    t = []
    for b in doc["bars"]:
        if iv == "1d":
            d = dt.date.fromisoformat(b["time"])
            t.append(int(dt.datetime.combine(d, dt.time(9, 15), market.IST).timestamp()))
        else:
            t.append(int(b["time"]) - 19800)
    bars = doc["bars"]
    return data.Series(symbol=symbol, interval=iv, provider=doc.get("provider") or "moneycontrol", t=t,
                       o=[b["open"] for b in bars], h=[b["high"] for b in bars], l=[b["low"] for b in bars],
                       c=[b["close"] for b in bars], v=[b.get("volume") or 0 for b in bars])


def fixture_series(symbol, iv):
    path = os.path.join(MARKET, data.fixture_filename(symbol, iv)) if hasattr(data, "fixture_filename") else \
        os.path.join(MARKET, "%s_%s.json.gz" % (symbol, iv))
    if not os.path.isfile(path):
        return None
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return data.Series.from_dict(json.load(fh))


def completed_by(series, now):
    """Only the 5-minute bars completed at `now` (a full-session chart shared with a later sample must not leak the
    rest of the day into an earlier sample's live check)."""
    if series is None:
        return None
    ts = now.timestamp()
    keep = [i for i, t in enumerate(series.t) if t + 300 <= ts]
    if len(keep) == len(series.t):
        return series
    pick = lambda xs: [xs[i] for i in keep]  # noqa: E731
    return data.Series(symbol=series.symbol, interval=series.interval, provider=series.provider, t=pick(series.t),
                       o=pick(series.o), h=pick(series.h), l=pick(series.l), c=pick(series.c), v=pick(series.v))


def plan_for(p, r):
    """livecheck.plan_from_pick, with a next-session plan marked provisional (the picker's plan_meta says so; the
    older mock picks have no plan_meta)."""
    plan = livecheck.plan_from_pick(p, r)
    hz = r.get("horizon") or {}
    if hz.get("next_session_plan") and not (p.get("plan_meta") or {}).get("provisional"):
        sd = dt.date.fromisoformat(hz["session_date"])
        plan["provisional"] = True
        plan["since"] = dt.datetime.combine(sd, market.ORB_END, market.IST).isoformat()
        plan = livecheck.normalize_plan(plan)
    return plan


def picks_of(r):
    return [p for p in [r.get("best")] + list(r.get("alternatives") or []) if p]


# ----------------------------------------------------------------------------- pick_*.json: live check + news

LIVE_PREFIXES = ("Live check", "News check:", "News per pick", "News: ")


def strip_phase2(r):
    """Make a re-run idempotent: drop what this script added before."""
    r.pop("live_check", None)
    r.pop("news", None)
    d = r.get("data") or {}
    d["notes"] = [n for n in d.get("notes") or [] if not str(n).startswith(LIVE_PREFIXES)]
    for p in picks_of(r):
        p.pop("live_check", None)
        p.pop("news", None)
        p["warnings"] = [w for w in p.get("warnings") or [] if not str(w).startswith(LIVE_PREFIXES)]


def add_live_check(r):
    now = dt.datetime.fromisoformat(r["generated_at"])
    done = []
    for p in picks_of(r):
        res = livecheck.check(p["symbol"], plan_for(p, r), now=now, bars=completed_by(chart_series(p["symbol"], "5m"), now),
                              daily=chart_series(p["symbol"], "1d"), quote=False)
        c = {"symbol": p["symbol"], "eligible": p.get("eligible"), "ineligible_reason": p.get("ineligible_reason")}
        invalid = []
        picker._live_apply(c, res, invalid)
        p["live_check"] = c["live_summary"]
        p["eligible"] = c["eligible"]
        if c.get("ineligible_reason"):
            p["ineligible_reason"] = c["ineligible_reason"]
        p["warnings"] = list(p.get("warnings") or []) + c["live_warnings"]
        done.append(res)
    counts = {v: sum(1 for x in done if x["verdict"] == v) for v in livecheck.VERDICTS}
    as_ofs = sorted(x["as_of"] for x in done if x.get("as_of"))
    state = done[0]["session_state"] if done else livecheck.session_to_judge(now)[0]
    sdate = done[0]["session_date"] if done else None
    provs = sorted({x["provider"] for x in done if x.get("provider")})
    block = {"enabled": True, "checked": len(done), "invalidated": counts["invalidated"], "caution": counts["caution"],
             "no_live_data": counts["no_live_data"], "confirmed": counts["confirmed"], "neutral": counts["neutral"],
             "seconds": 0.12, "budget_s": picker.LIVE_BUDGET_S, "rounds": 1, "session_state": state,
             "session_date": sdate, "as_of": as_ofs[-1] if as_ofs else None, "providers": provs}
    what = ("today's 5-minute bars" if state in ("live", "closed") else
            "the last session's 5-minute bars (%s)" % market.format_day(dt.date.fromisoformat(sdate))
            if sdate and hasattr(market, "format_day") else "the last session's 5-minute bars")
    tail = ["%d %s" % (counts[v], v.replace("_", " ")) for v in ("invalidated", "caution", "no_live_data") if counts[v]]
    block["note"] = "Live check: %d pick%s re-read against %s (%s, delayed)%s%s" % (
        len(done), "" if len(done) == 1 else "s", what, ", ".join(provs) or "no provider",
        (" as of %s IST" % as_ofs[-1][11:16]) if as_ofs else "", "; " + ", ".join(tail) if tail else "; none invalidated")
    r["live_check"] = block
    r.setdefault("data", {}).setdefault("notes", []).append(block["note"])


def add_news(r):
    now = r["generated_at"][:16].replace("T", " ")
    os.environ["NSETRADER_NOW"] = now
    try:
        final = [{"symbol": p["symbol"]} for p in picks_of(r)]
        if not final:
            return
        box = {"budget": picker.NEWS_BUDGET_S, "t0": 0.0, "done": False}
        picker._news_work([c["symbol"] for c in final], picker.NEWS_BUDGET_S, box)
        import time
        box["t0"] = time.time()
        block = picker._finish_news((None, box), final, None)
        block["seconds"] = 0.4
        line = block.pop("note_line", None)
        for p, c in zip(picks_of(r), final):
            p["news"] = c.get("news_block")
            p["warnings"] = list(p.get("warnings") or []) + list(c.get("news_warnings") or [])
        r["news"] = block
        if line:
            r.setdefault("data", {}).setdefault("notes", []).append(line)
    finally:
        os.environ.pop("NSETRADER_NOW", None)


def pick_files():
    """The pick samples that exist (the phase-3 ones are written by build_shorts.py)."""
    return [n for n in PICK_FILES if os.path.isfile(os.path.join(HERE, n))]


def build_picks():
    net.fetch = ETNet()
    env._reset()
    gemini._reset()
    for name in pick_files():
        r = load(name)
        strip_phase2(r)
        add_live_check(r)
        add_news(r)
        save(name, r)
        print("   ", ", ".join("%s %s" % (p["symbol"], p["live_check"]["verdict"]) for p in picks_of(r)))


def build_livecheck():
    checks, full, first = {}, {}, None
    for name in pick_files():
        r = load(name)
        at = dt.datetime.fromisoformat(RECHECK_AT[name])
        for p in picks_of(r):
            if p["symbol"] in checks:
                continue
            bars = fixture_series(p["symbol"], "5m") if r.get("mode") == "intraday" else None
            res = livecheck.check(p["symbol"], plan_for(p, r), now=at, bars=bars or chart_series(p["symbol"], "5m"),
                                  daily=fixture_series(p["symbol"], "1d") or chart_series(p["symbol"], "1d"), quote=False)
            checks[p["symbol"]] = livecheck.summary(res)
            full[p["symbol"]] = res
            first = first or p["symbol"]
    doc = {"symbol": first, "live_check": checks[first], "check": full[first], "checks": checks, "seconds": 0.31,
           "budget_s": 15.0, "note": livecheck.NOTE, "disclaimer": full[first].get("disclaimer"),
           "sample_note": "Sample re-check: every mock symbol, a few minutes after its sample (intraday at 10:16 IST "
                          "on Mon 23 Nov with the full-session 5-minute captures where they exist)."}
    save("livecheck.json", doc)
    print("   ", ", ".join("%s %s" % (s, c["verdict"]) for s, c in checks.items()))


# ----------------------------------------------------------------------------- news (constructed Gemini answers)

POS = re.compile(r"\b(rise|rises|rose|gain|gains|jump|jumps|jumped|record|surge|surges|soar|soars|rally|rallies|"
                 r"rallied|beat|beats|wins|win|approves|approved|growth|grows|higher|inflows|upgrade|upgrades|buy|"
                 r"strong|boost|boosts|expands|upside|hits high|top gainers?)\b")
NEG = re.compile(r"\b(fall|falls|fell|slip|slips|slipped|cut|cuts|loss|losses|drop|drops|dropped|plunge|plunges|"
                 r"weak|weaker|lower|selloff|sell-off|downgrade|downgrades|probe|penalty|outflows|lawsuit|strike|"
                 r"slump|slumps|crash|tumble|tumbles|decline|declines|losers?)\b")


def gemini_answer(prompt):
    """A constructed generateContent answer: the macro fixture for the digest; for headlines a keyword reading
    (the label is recomputed from the number by nsetrader.gemini, as for a real answer)."""
    if "World headlines:" in prompt:
        return json.dumps(gem_fixture("macro_response.json")).encode("utf-8")
    rows = []
    for m in re.finditer(r"^(\d+)\. (.*)$", prompt, re.M):
        text = m.group(2)
        low = text.lower()
        pos, neg = POS.search(low), NEG.search(low)
        if pos and not neg:
            s, why = 0.55, "the headline reports “%s”" % pos.group(1)
        elif neg and not pos:
            s, why = -0.5, "the headline reports “%s”" % neg.group(1)
        elif pos and neg:
            s, why = 0.05, "mixed: “%s” against “%s”" % (pos.group(1), neg.group(1))
        else:
            s, why = 0.0, "no clear direction in the headline"
        code = re.match(r"\[([A-Z0-9&\-]+)\]", text)
        rows.append({"i": int(m.group(1)), "sentiment": s, "label": "neutral", "relevance": 0.85 if code else 0.6,
                     "symbols": [code.group(1)] if code else [], "sectors": [], "horizon": "days", "reason": why})
    return gem_wrap({"items": rows})


class GeminiSample(object):
    """net.fetch: the Gemini endpoint answers gemini_answer(); everything else goes to the ET captures."""

    def __init__(self):
        self.et = ETNet()

    def __call__(self, url, data=None, headers=None, **kw):
        if gemini.API_HOST not in url:
            return self.et(url, **kw)
        body = json.loads(data) if isinstance(data, (str, bytes)) else data
        return gemini_answer(body["contents"][0]["parts"][0]["text"])


def with_gemini_sample():
    os.environ["GEMINI_API_KEY"] = FAKE_KEY
    env._reset()
    gemini._reset()
    net.fetch = GeminiSample()


def without_gemini():
    os.environ.pop("GEMINI_API_KEY", None)
    env._reset()
    gemini._reset()
    net.fetch = ETNet()


def build_news():
    with_gemini_sample()
    os.environ["NSETRADER_NOW"] = NEWS_NOW
    try:
        m = newspicks.market_news(hours=24)
        m["timings_s"] = {"fetch": 2.06, "gemini": 1.8, "total": 3.9}
        m.setdefault("notes", []).append(GEMINI_SAMPLE_NOTE)
        m["gemini"] = dict(m.get("gemini") or {}, calls_last_hour=3, paused_s=0)
        save("news_market.json", m)
        print("    engine %s, world %d, india %d, %s" % (m["engine"], m["world"]["count"], m["india"]["count"], m["macro"]["label"]))
        sug = newspicks.suggest("nifty100", top=10)
        sug.setdefault("notes", []).extend([GEMINI_SAMPLE_NOTE, PICK_SAMPLE_NOTE])
    finally:
        os.environ.pop("NSETRADER_NOW", None)
    # the picker on the news symbols, on the market fixtures (they end on Mon 23 Nov)
    without_gemini()
    os.environ["NSETRADER_FIXTURES"] = MARKET
    try:
        res = picker.pick(100000, 3, "1w", symbols=sug["symbols"], now=NEWS_PICK_NOW, live_check=True, news=True)
    finally:
        os.environ.pop("NSETRADER_FIXTURES", None)
    doc = {"kind": "news_picks", "news": sug, "pick": res, "reason": None, "note": sug.get("note"),
           "disclaimer": res.get("disclaimer") or sug.get("disclaimer")}
    save("news_picks.json", doc)
    print("    %d ideas %s; picker best %s, %d alternatives" % (len(sug["candidates"]), sug["symbols"],
                                                              (res.get("best") or {}).get("symbol"), len(res.get("alternatives") or [])))


# ----------------------------------------------------------------------------- US

def build_us():
    from nsetrader.us import market as us_market, recommend
    r = recommend(capital_usd=10000, target_pct=5, horizon="2w", symbols=US_SYMBOLS, now=US_NOW, offline=US_FIX)
    save("us_pick.json", r)
    st = us_market.market_status(US_NOW)
    save("us_status.json", st)
    print("    best %s; alternatives %s; NYSE %s" % ((r.get("best") or {}).get("ticker"),
                                                   [a["ticker"] for a in r.get("alternatives") or []], st["state"]))


# ----------------------------------------------------------------------------- analysis_*.json: ET + NSE filings

ANALYSIS = (("analysis_RELIANCE.json", "RELIANCE.NS"), ("analysis_M_and_M.json", "M&M.NS"))
ANALYSIS_NOW = "2026-11-24 10:00"


def build_analysis_news():
    sys.path.insert(0, HERE)
    import build_analysis                                   # verdict() and WEIGHTS of the analysis samples
    from nsetrader import newsscore
    from tests.test_newsscore import FakeNet                # ET captures, Google site search, NSE filings by URL
    without_gemini()
    net.fetch = FakeNet()
    os.environ["NSETRADER_NOW"] = ANALYSIS_NOW
    try:
        for name, sym in ANALYSIS:
            r = load(name)
            n = newsscore.news(sym)
            r["news"] = n
            old = r.get("verdict") or {}
            scores = {k: (r.get(k) or {}).get("score") for k in ("technical", "news", "big_money", "fundamentals")}
            ver = build_analysis.verdict(scores, old.get("horizon") or "1w")
            tail = (old.get("text") or "").split("fundamentals %d%%." % round(ver["pillars"]["fundamentals"]["weight"] * 100), 1)
            if len(tail) == 2 and tail[1].strip():
                ver["text"] += " " + tail[1].strip()
            for k, v in old.items():
                ver.setdefault(k, v)
            r["verdict"] = ver
            d = r.get("data") or {}
            d["notes"] = [x.replace("headlines from Google News (India)", "headlines from The Economic Times, filings from NSE")
                          for x in d.get("notes") or []]
            save(name, r)
            print("    %s news %s %s (%d stories, %s), verdict %s %.1f" % (sym, n.get("score"), n.get("label"), n.get("stories") or 0,
                                                                     n.get("engine"), ver["label"], ver["overall"]))
    finally:
        os.environ.pop("NSETRADER_NOW", None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--no-picks", action="store_true", help="leave pick_*.json and livecheck.json alone")
    ap.add_argument("--only", choices=("picks", "news", "us", "analysis"), help="build just this part")
    args = ap.parse_args(argv)
    real_fetch = net.fetch
    want = (lambda part: args.only == part) if args.only else (lambda part: part != "picks" or not args.no_picks)
    try:
        if want("picks"):
            build_picks()
            build_livecheck()
        if want("news"):
            build_news()
        if want("us"):
            build_us()
        if want("analysis"):
            build_analysis_news()
    finally:
        net.fetch = real_fetch
        shutil.rmtree(CACHE, ignore_errors=True)


if __name__ == "__main__":
    main()
