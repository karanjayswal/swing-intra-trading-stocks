"""What analysts say about one NSE stock (docs/design/analysts.md §3.1). Rupees, .NS symbols kept as given.

    analysts(symbol, *, name=None, last_price=None, broker_calls=None, now=None, budget_s=25) -> dict
    (broker_calls: the big-money block's "broker_calls", or a function returning them, called after the fetches)

Sources (each fails soft and is switched with NSETRADER_ANALYST_SOURCES; the owner chose all on, 2026-12-02):

  trendlyne     https://trendlyne.com/research-reports/stock/<CODE>/  broker research reports: date, broker,
                target, the price at the call, Buy / Accumulate / Hold..., upgrade / downgrade labels and the
                report link (about 20 rows, the first is Trendlyne's consensus target). Terms: no copying or
                republishing without written permission (docs/design/analysts.md §2).
  stockanalysis https://stockanalysis.com/quote/nse/<CODE>/forecast/  S&P Global's analyst count (strong buy ...
                strong sell), mean / low / high target and the latest named ratings. Terms: personal manual use;
                crawlers that follow robots.txt are allowed.
  tickertape    https://api.tickertape.in/search?text=<CODE>&types=stock, then the stock page: the number of
                analysts and the share with a buy rating (Refinitiv), plus the company description.
  headlines     Google News RSS, every publisher (Mint, Business Standard, CNBC-TV18, Moneycontrol news, ET...),
                '"<company>" (target OR rating OR brokerage OR upgrade OR downgrade) when:90d'; Gemini reads which
                are a named broker's call (nsetrader.analystcore.read), the big-money extractor without a key.
  et            the broker calls the big-money pillar already found in Economic Times headlines (broker_calls=).

The news pillar stays on The Economic Times only (DESIGN §10.9): these headlines feed this block alone.
It never changes a probability, the news score or the verdict.
"""

import datetime as _dt
import html as _html
import json
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait

from nsetrader import analystcore as core
from nsetrader import bigmoney, market, symbols

__all__ = ["analysts", "trendlyne_parse", "tickertape_parse", "from_broker_calls", "fallback_calls", "SOURCES"]

SOURCES = ("trendlyne", "stockanalysis", "tickertape", "headlines", "et")
TRENDLYNE = "https://trendlyne.com/research-reports/stock/%s/"
STOCKANALYSIS = "https://stockanalysis.com/quote/nse/%s/forecast/"
TT_SEARCH = "https://api.tickertape.in/search?text=%s&types=stock"
TT_PAGE = "https://www.tickertape.in%s"
STRUCT_TTL_S = 6 * 3600
NEWS_TTL_S = 3600
TT_HEADERS = {"Accept": "application/json, text/plain, */*", "Origin": "https://www.tickertape.in",
              "Referer": "https://www.tickertape.in/"}


# ====================================================================== Trendlyne research reports

def _cells(row):
    row = re.sub(r"<script.*?</script>", "", row, flags=re.S)
    return [_html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<td[^>]*>(.*?)(?=<td|</tr>)", row, re.S)]


def _tl_action(row):
    m = re.search(r'title="[^"]*?\b(upgraded|downgraded|maintained|initiated)\b([^"]*)"', row)
    if not m:
        return None
    verb, rest = m.group(1), m.group(2)
    if "target" in rest:
        return {"upgraded": "target raised", "downgraded": "target cut"}.get(verb, "maintain")
    return {"upgraded": "upgrade", "downgraded": "downgrade", "initiated": "initiate"}.get(verb, "maintain")


def trendlyne_parse(html, code, url=None):
    """Trendlyne's research-reports page -> {"views", "consensus", "company_ok"}."""
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    want = urllib.parse.quote(code, safe="-").upper()
    found = {_html.unescape(urllib.parse.unquote(x)).upper() for x in re.findall(r"trendlyne\.com/equity/\d+/([^/\"]+)/", html)}
    company_ok = code.upper() in found or want in found
    views, cons = [], None
    i = html.find("<tbody")
    j = html.find("</tbody>", i) if i >= 0 else -1
    if i < 0 or j < 0 or not company_ok:
        return {"views": [], "consensus": None, "company_ok": company_ok}
    for row in re.findall(r"<tr.*?</tr>", html[i:j], re.S):
        c = _cells(row)
        if len(c) < 9:
            continue
        date_s, firm_cell, target_s, reco = c[1], c[3], c[5], c[8]
        bm = re.search(r'class="point broker-link"[^>]*>([^<]+)</a>', row)
        firm = _html.unescape(bm.group(1)).strip() if bm else re.sub(r"\s+(?:Reco|Target)\b.*$", "", firm_cell).strip()
        target = core._num(target_s)
        if "Consensus" in firm_cell:
            cons = {"source": "Trendlyne consensus", "provider": "trendlyne", "n": None, "favor": None,
                    "neutral": None, "against": None, "label": core.clean_rating(reco), "target_mean": target,
                    "target_low": None, "target_high": None, "as_of": core._date(date_s).isoformat()
                    if core._date(date_s) else None, "url": url,
                    "note": "Trendlyne's consensus target; it does not show the number of analysts free."}
            continue
        pre_split = any("Pre-Bonus" in x or "Split" in x for x in c[6:8])
        link = re.search(r'"url":\s*"(https://trendlyne\.com/posts/[^"]+)"', row)
        d = core._date(date_s)
        views.append({"firm": firm, "analyst": None, "rating": core.clean_rating(reco), "stance": core.stance_of(reco),
                      "action": _tl_action(row), "target": None if pre_split else target, "prev_target": None,
                      "date": d.isoformat() if d else None, "source": "Trendlyne",
                      "url": link.group(1) if link else url, "kind": "report",
                      "note": "target set before a bonus or split" if pre_split else None})
    return {"views": views, "consensus": cons, "company_ok": True}


# ====================================================================== Tickertape

def tickertape_parse(page):
    """The Tickertape stock page -> {"consensus": row | None, "description": text | None, "name", "sector"}."""
    if isinstance(page, bytes):
        page = page.decode("utf-8", "replace")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        raise ValueError("no page data")
    doc = json.loads(m.group(1))
    props = (doc.get("props") or {}).get("pageProps") or {}
    fc = ((props.get("securitySummary") or {}).get("forecast")) or {}
    info = ((props.get("securityInfo") or {}).get("info")) or {}
    cons = None
    n = fc.get("totalReco")
    pct = fc.get("percBuyReco")
    if isinstance(n, (int, float)) and n > 0 and isinstance(pct, (int, float)):
        favor = int(round(n * pct / 100.0))
        cons = {"source": "Tickertape (Refinitiv)", "provider": "tickertape", "n": int(n), "favor": favor,
                "neutral": None, "against": None, "not_favor": int(n) - favor, "buy_pct": round(float(pct), 1),
                "label": None, "target_mean": None, "target_low": None, "target_high": None, "as_of": None,
                "url": None, "note": "Tickertape shows the share with a buy rating; hold and sell are not split."}
    desc = re.sub(r"\s+", " ", info.get("description") or "").strip() or None
    return {"consensus": cons, "description": desc, "name": info.get("name"), "sector": info.get("sector")}


def _tickertape(get, code):
    raw = get(TT_SEARCH % urllib.parse.quote(code, safe=""), name="analysts/tickertape-search-%s.json" % code,
              headers2=TT_HEADERS)
    doc = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    rows = ((doc.get("data") or {}).get("stocks")) or []
    hit = next((r for r in rows if str(r.get("ticker") or "").upper() == code.upper() and r.get("slug")), None)
    if not hit:
        raise ValueError("Tickertape does not list %s" % code)
    url = TT_PAGE % hit["slug"]
    out = tickertape_parse(get(url, name="analysts/tickertape-%s.html" % code))
    out["url"] = url
    if out["consensus"]:
        out["consensus"]["url"] = url
    return out


# ====================================================================== ET broker calls (the big-money pillar)

_STANCE = {"buy": "favor", "hold": "neutral", "sell": "against"}


def from_broker_calls(calls):
    """big_money["broker_calls"] -> views (headline kind, The Economic Times)."""
    out = []
    for c in calls or []:
        if not isinstance(c, dict) or not c.get("broker") or c["broker"] in (bigmoney.UNNAMED, "Unnamed source"):
            continue
        if c.get("source") and core.JUNK_PUBLISHERS.search(c["source"]):     # tip sites, as for the headlines
            continue
        out.append({"firm": c["broker"], "analyst": None, "rating": core.clean_rating(c.get("rating")),
                    "stance": _STANCE.get(c.get("stance")) if not c.get("stance_inferred") else None,
                    "action": c.get("action"), "target": c.get("target"), "prev_target": None,
                    "date": c.get("date"), "source": c.get("source") or "The Economic Times", "url": c.get("url"),
                    "title": c.get("title"), "kind": "headline", "read_by": "rules"})
    return out


def fallback_calls(last_price):
    """The rules extractor for one headline (no Gemini): the big-money broker-call extractor."""
    def fn(title):
        out = []
        for c in bigmoney.extract_calls(title, last_price=last_price):
            if not c.get("broker") or c["broker"] == bigmoney.UNNAMED or c.get("list") or c.get("tip") or c.get("site"):
                continue
            st = _STANCE.get(c.get("rating"))
            out.append({"firm": c["broker"], "analyst": None, "rating": c.get("rating_word") and core.clean_rating(c["rating_word"]),
                        "stance": st, "action": c.get("action"), "target": c.get("target"), "prev_target": None})
        return out
    return fn


def headline_query(name):
    return '"%s" (target OR rating OR brokerage OR upgrade OR downgrade) when:%dd' % (name, core.HEADLINE_DAYS)


# ====================================================================== the block

def _short(name, code):
    if not name:
        return code
    return re.sub(r"\s*\b(ltd\.?|limited)\s*$", "", name.strip(), flags=re.I).strip(" ,.") or name


def analysts(symbol, *, name=None, last_price=None, broker_calls=None, now=None, budget_s=25.0,
             gemini_timeout=core.GEMINI_TIMEOUT_S, headlines=True, use_gemini=True):
    """The analysts block of an NSE analysis (docs/design/analysts.md §4). Never raises for data problems.
    headlines=False skips the Google News search and use_gemini=False the Gemini read: the structured sites only
    (the holdings' year view, docs/design/holdings.md §5, asks for targets of a whole portfolio at once)."""
    sym = symbols.normalize(symbol)
    code = symbols.nse_code(sym)
    info = symbols.info(sym) or {}
    full = name or info.get("name") or code
    short = _short(full, code)
    today = core._today(now) if now is not None else market.now_ist().date()
    get_struct = core.cached_get(STRUCT_TTL_S)
    get_news = core.cached_get(NEWS_TTL_S)
    jobs = {}
    if core.enabled("trendlyne"):
        jobs["trendlyne"] = lambda: get_struct(TRENDLYNE % urllib.parse.quote(code, safe="-"),
                                               name="analysts/trendlyne-%s.html" % code)
    if core.enabled("stockanalysis"):
        jobs["stockanalysis"] = lambda: get_struct(STOCKANALYSIS % urllib.parse.quote(code, safe="-"),
                                                   name="analysts/stockanalysis-nse-%s.html" % code)
    if core.enabled("tickertape"):
        jobs["tickertape"] = lambda: _tickertape(get_struct, code)
    if headlines and core.enabled("headlines"):
        jobs["headlines"] = lambda: core.google_news(get_news, headline_query(short), "IN")
    got, errs = {}, {}
    t0 = time.time()
    pool = ThreadPoolExecutor(max_workers=4)
    futs = {k: pool.submit(f) for k, f in jobs.items()}
    wait(list(futs.values()), timeout=max(1.0, budget_s - 2.0))
    for k, f in futs.items():
        if not f.done():
            errs[k] = "no answer within %d s" % budget_s
            continue
        try:
            got[k] = f.result()
        except Exception as exc:  # noqa: BLE001 - reported per source
            errs[k] = _why(exc)
    pool.shutdown(wait=False)

    views, consensus, sources, notes = [], [], [], []
    profile = None
    labels = {"trendlyne": "Trendlyne research reports", "stockanalysis": "StockAnalysis (S&P Global)",
              "tickertape": "Tickertape (Refinitiv)", "headlines": "Google News headlines (all publishers)",
              "et": "Economic Times broker calls"}
    if "trendlyne" in got:
        url = TRENDLYNE % urllib.parse.quote(code, safe="-")
        try:
            r = trendlyne_parse(got["trendlyne"], code, url=url)
            if not r["company_ok"]:
                raise ValueError("the page is not about %s" % code)
            views += r["views"]
            if r["consensus"]:
                consensus.append(r["consensus"])
            sources.append({"id": "trendlyne", "name": labels["trendlyne"], "ok": True, "items": len(r["views"]),
                            "url": url})
        except Exception as exc:  # noqa: BLE001
            errs["trendlyne"] = _why(exc)
    if "stockanalysis" in got:
        url = STOCKANALYSIS % urllib.parse.quote(code, safe="-")
        try:
            r = core.stockanalysis_parse(got["stockanalysis"], currency="INR", url=url)
            for v in r["views"]:
                v["url"] = url
            views += r["views"]
            if r["consensus"]:
                consensus.append(r["consensus"])
            if not r["views"] and not r["consensus"]:
                raise ValueError("no analyst data on the page")
            sources.append({"id": "stockanalysis", "name": labels["stockanalysis"], "ok": True,
                            "items": len(r["views"]), "count": (r["consensus"] or {}).get("n"), "url": url})
        except Exception as exc:  # noqa: BLE001
            errs["stockanalysis"] = _why(exc)
    if "tickertape" in got:
        r = got["tickertape"]
        if r.get("consensus"):
            consensus.append(r["consensus"])
        if r.get("description"):
            profile = {"text": r["description"], "source": "Tickertape", "url": r.get("url"), "sector": r.get("sector")}
        sources.append({"id": "tickertape", "name": labels["tickertape"], "ok": bool(r.get("consensus") or
                                                                                    r.get("description")),
                        "items": (r.get("consensus") or {}).get("n") or 0, "url": r.get("url"),
                        "error": None if r.get("consensus") else "no analyst count on the page"})
    want_headlines, headlines = headlines, []
    if want_headlines and "headlines" in got:
        items, url = got["headlines"]
        matcher = _matcher(sym)
        headlines = [it for it in items if matcher is None or matcher(it["title"])]
        sources.append({"id": "headlines", "name": labels["headlines"], "ok": True, "items": len(headlines),
                        "url": url})
    if callable(broker_calls):          # analyze passes a function that waits briefly for the big-money pass
        try:
            broker_calls = broker_calls()
        except Exception:  # noqa: BLE001
            broker_calls = None
    et = from_broker_calls(broker_calls) if core.enabled("et") else []
    if broker_calls is not None and core.enabled("et"):
        views += et
        sources.append({"id": "et", "name": labels["et"], "ok": True, "items": len(et)})
    for k, why in errs.items():
        sources.append({"id": k, "name": labels.get(k, k), "ok": False, "error": why})
    off = [labels[k] for k in SOURCES if not core.enabled(k)]
    if off:
        notes.append("Switched off: %s (NSETRADER_ANALYST_SOURCES)." % ", ".join(off))
    block = core.build_block(market="NSE", currency="INR", company=short, ticker=sym, views=views,
                             consensus=consensus, headlines=headlines, sources=sources, last_price=last_price,
                             now=today, fallback=fallback_calls(last_price), extra_notes=notes,
                             timeout=gemini_timeout, profile=profile, use_gemini=use_gemini)
    block["symbol"] = sym
    block["seconds"] = round(time.time() - t0, 2)
    return block


def _matcher(sym):
    try:
        from nsetrader import newsscore
        return newsscore.company_matcher(sym)
    except Exception:  # noqa: BLE001 - without it every headline of the query is kept
        return None


def _why(exc):
    msg = str(exc) or exc.__class__.__name__
    return re.sub(r"\s+", " ", msg)[:200]
