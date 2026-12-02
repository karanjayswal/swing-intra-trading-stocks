#!/usr/bin/env python3
"""Add "what analysts say" and the summary to the --mock analysis samples, and write the US analysis sample.
No network: every answer comes from the captured pages in tests/fixtures/analysts and tests/fixtures/us.

    python3 app/mock/build_analysts.py

Writes into app/mock/ (docs/design/analysts.md):

  analysis_RELIANCE.json, analysis_M_and_M.json   gain "analysts" (nsetrader.analysts.analysts on the Trendlyne,
                                                  StockAnalysis and Tickertape captures of 2 Dec 2026, the Google News
                                                  capture for Reliance, and the sample's own big-money broker calls)
                                                  and "summary" (nsetrader.stocksummary on the sample's blocks plus
                                                  the Tickertape description), in nsetrader.analyze.KEYS order. The
                                                  clock is the sample's own (Tue 24 Nov 2026), so calls dated later
                                                  are left out, as the real module would on that day.
  us_analysis_AAPL.json                           nsetrader.us.analyze.analyze("AAPL") on tests/fixtures/us with the
                                                  clock pinned to Tue 1 Dec 2026 10:00 ET

Gemini is off (no key offline), so both summaries say "rules" and why. build_analysis.py runs this last.
Educational tool, not investment advice.
"""

import json
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ["NSETRADER_GEMINI"] = "0"
os.environ.setdefault("NSETRADER_CACHE", os.path.join("/tmp", "nsetrader-mock-analysts-cache"))

from nsetrader import analyze, analysts, net, stocksummary  # noqa: E402
from nsetrader.us import analyze as us_analyze  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "analysts")
US_FIX = os.path.join(ROOT, "tests", "fixtures", "us")
EMPTY_RSS = b"<?xml version='1.0'?><rss><channel><title>none</title></channel></rss>"


def _raw(name):
    with open(os.path.join(FIX, name), "rb") as fh:
        return fh.read()


def fake_fetch(url, **_kw):
    u = urllib.parse.unquote(url)
    host = urllib.parse.urlsplit(url).netloc
    if host == "news.google.com":
        return _raw("google-RELIANCE.xml") if "Reliance Industries" in urllib.parse.unquote_plus(url) else EMPTY_RSS
    for code in ("RELIANCE", "M&M"):
        stem = code.replace("&", "_and_")
        if "trendlyne.com/research-reports/stock/%s/" % code in u:
            return _raw("trendlyne-%s.html" % stem)
        if "stockanalysis.com/quote/nse/%s/" % code in u:
            return _raw("stockanalysis-nse-%s.html" % stem)
        if "api.tickertape.in/search" in u and "text=%s&" % code in u:
            return _raw("tickertape-search-%s.json" % stem)
    if "reliance-industries-RELI" in u:
        return _raw("tickertape-RELIANCE.html")
    if "mahindra-and-mahindra-MAHM" in u:
        return _raw("tickertape-M_and_M.html")
    raise net.NetError("HTTP 404 (offline mock build)", status=404, url=url, host=host)


def clean(obj):
    return json.loads(json.dumps(obj, default=str, allow_nan=False))


def build_nse(name):
    path = os.path.join(HERE, name)
    with open(path, encoding="utf-8") as fh:
        r = json.load(fh)
    now = r["generated_at"][:10]
    price = r.get("price") or {}
    an = analysts.analysts(r["symbol"], name=r.get("name"), last_price=price.get("last"),
                           broker_calls=(r.get("big_money") or {}).get("broker_calls"), now=now)
    short = analyze._short_name(r.get("name"), r["symbol"][:-3])
    summ = stocksummary.summarize(company=short, ticker=r["symbol"], market="NSE India", currency="Indian rupees",
                                  facts=analyze._facts(price, r.get("verdict"), an, r.get("odds"), r.get("technical"),
                                                       r.get("fundamentals"), r.get("news"), r.get("big_money")),
                                  about=an.get("profile"))
    an.pop("seconds", None)
    r["analysts"] = an
    r["summary"] = summ
    out = {k: r[k] for k in analyze.KEYS if k in r}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(clean(out), fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print("wrote %s: %d analyst views, indicator %s (%s)" % (name, len(an.get("views") or []),
                                                            an["indicator"]["label"], an["indicator"]["text"]))


def build_us():
    r = us_analyze.analyze("AAPL", offline=US_FIX, now="2026-12-01 10:00")
    r["analysts"].pop("seconds", None)
    path = os.path.join(HERE, "us_analysis_AAPL.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(clean(r), fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print("wrote us_analysis_AAPL.json: %s" % r["analysts"]["indicator"]["text"])


def main():
    real = net.fetch
    net.fetch = fake_fetch
    try:
        for name in ("analysis_RELIANCE.json", "analysis_M_and_M.json"):
            build_nse(name)
    finally:
        net.fetch = real
    build_us()


if __name__ == "__main__":
    main()
