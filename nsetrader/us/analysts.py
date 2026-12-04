"""What analysts say about one US stock (docs/design/analysts.md §3.2). US ONLY: NYSE / Nasdaq, dollars.

    analysts(ticker, *, name=None, last_price=None, now=None, source=None, budget_s=25) -> dict
    profile(ticker, *, source=None) -> {"text", "source", "url", "sector", "industry", "website"} | None

Sources (each fails soft; NSETRADER_ANALYST_SOURCES switches them; the owner chose all on, 2026-12-02):

  nasdaq        api.nasdaq.com/api/analyst/<T>/targetprice (buy / hold / sell counts, mean / low / high target),
                .../ratings (mean rating, the covering brokers, upgrades and downgrades) and
                /api/company/<T>/company-profile (the description), with the Origin / Referer the price feed uses.
  finviz        finviz.com/quote.ashx?t=<T>: the chart's rating events (date, firm, upgrade / downgrade /
                reiterated, old -> new rating, old -> new target), about 20 of the latest.
  stockanalysis stockanalysis.com/stocks/<t>/forecast/: S&P Global's count (strong buy ... strong sell), mean / low /
                high target and the latest named ratings with the analyst's name.
  zacks         quote-feed.zacks.com/index?t=<T>: the Zacks Rank (1 Strong Buy ... 5 Strong Sell), a quant rating.
  headlines     Google News RSS (US edition, every publisher) for '"<T>" OR "<company>" price target when:90d';
                Gemini reads which are a named firm's call, the rules below without a key.

Isolation (docs/design/us.md §1): this module imports nsetrader.analystcore, which imports only nsetrader.net,
.env and .gemini; no NSE module. It never changes the pick's probability or the verdict.
"""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait

from nsetrader import analystcore as core
from nsetrader.us.sources import Source

__all__ = ["analysts", "profile", "nasdaq_views", "finviz_parse", "zacks_view", "extract_calls", "SOURCES"]

SOURCES = ("nasdaq", "finviz", "stockanalysis", "zacks", "headlines")
NQ_HEADERS = {"Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com",
              "Referer": "https://www.nasdaq.com/"}
NQ_TARGET = "https://api.nasdaq.com/api/analyst/%s/targetprice"
NQ_RATINGS = "https://api.nasdaq.com/api/analyst/%s/ratings"
NQ_PROFILE = "https://api.nasdaq.com/api/company/%s/company-profile"
FINVIZ = "https://finviz.com/quote.ashx?t=%s"
STOCKANALYSIS = "https://stockanalysis.com/stocks/%s/forecast/"
ZACKS = "https://quote-feed.zacks.com/index?t=%s"
STRUCT_TTL_S = 6 * 3600
NEWS_TTL_S = 3600
ZACKS_RANK = {1: ("Strong Buy", "favor"), 2: ("Buy", "favor"), 3: ("Hold", "neutral"), 4: ("Sell", "against"),
              5: ("Strong Sell", "against")}
LABELS = {"nasdaq": "Nasdaq analyst research", "finviz": "Finviz rating changes",
          "stockanalysis": "StockAnalysis (S&P Global)", "zacks": "Zacks Rank (quant)",
          "headlines": "Google News headlines (all publishers)"}


def _getter(source):
    """get(url, name=None, headers2=None): offline files when `source` is offline, else the cached live fetch."""
    if source is not None and source.offline:
        return lambda url, name=None, headers2=None: source.get(url, headers=headers2, name=name)
    live = core.cached_get(STRUCT_TTL_S, prefix="us/analysts")
    return live


def _json(raw):
    return json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)


# ====================================================================== Nasdaq

def _nq_rows(d):
    return (d or {}).get("data") or {}


def _nq_error(d):
    msgs = (((d or {}).get("status") or {}).get("bCodeMessage")) or []
    return "; ".join(str(m.get("errorMessage")) for m in msgs if isinstance(m, dict) and m.get("errorMessage")) or None


def nasdaq_views(targetprice, ratings):
    """Nasdaq's two analyst answers -> (consensus row | None, [view], covering firms, mean rating)."""
    tp = _nq_rows(targetprice)
    rt = _nq_rows(ratings)
    co = tp.get("consensusOverview") or {}
    cons = None
    b, h, s = co.get("buy"), co.get("hold"), co.get("sell")
    if all(isinstance(x, (int, float)) for x in (b, h, s)) and b + h + s > 0:
        m = re.search(r"Based on (\d+) analysts", rt.get("ratingsSummary") or "")
        cons = {"source": "Nasdaq", "provider": "nasdaq", "n": int(b + h + s), "strong_buy": None, "buy": int(b),
                "hold": int(h), "sell": int(s), "strong_sell": None, "favor": int(b), "neutral": int(h),
                "against": int(s), "label": rt.get("meanRatingType") or None,
                "target_mean": core._num(co.get("priceTarget")), "target_low": core._num(co.get("lowPriceTarget")),
                "target_high": core._num(co.get("highPriceTarget")), "as_of": None, "url": None,
                "covering": int(m.group(1)) if m else None,
                "note": "Nasdaq's counts of analysts with a buy, hold or sell rating."}
    views = []
    for u in rt.get("upgradesDowngrades") or []:
        if not isinstance(u, dict):
            continue
        firm = u.get("brokerName") or u.get("firm") or u.get("broker") or u.get("researchFirm")
        rating = u.get("ratingChange") or u.get("rating") or u.get("currentRating") or u.get("toRating")
        act = (u.get("action") or u.get("ratingAction") or "").strip().lower() or None
        views.append({"firm": firm, "analyst": None, "rating": core.clean_rating(rating), "stance": core.stance_of(rating),
                      "action": act, "target": core._num(u.get("priceTarget") or u.get("target")), "prev_target": None,
                      "date": core._date(u.get("date") or u.get("actionDate")), "source": "Nasdaq", "url": None,
                      "kind": "rating"})
    for v in views:
        if v["date"]:
            v["date"] = v["date"].isoformat()
    covering = [core.firm_name(x) for x in rt.get("brokerNames") or [] if x]
    return cons, [v for v in views if v["firm"]], covering, rt.get("meanRatingType")


# ====================================================================== Finviz

_FV_EVENT = re.compile(r'\{"dateTimestamp":(\d+),"eventType":"chartEvent/ratings","ratings":(\[.*?\])\}')


def finviz_parse(html, url=None):
    """Finviz's quote page -> [view] from the chart's rating events (newest first)."""
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    views = []
    for ts, arr in _FV_EVENT.findall(html):
        try:
            rows = json.loads(arr)
        except ValueError:
            continue
        d = core._date(int(ts))
        for r in rows:
            if not isinstance(r, dict) or not r.get("analyst"):
                continue
            rating = (r.get("rating") or "").replace("&rarr;", "→").replace("&rarr;", "→")
            tgt = (r.get("targetPrice") or "").replace("&rarr;", "→").replace("&rarr;", "→")
            tparts = [p for p in re.split(r"\s*→\s*", tgt) if p.strip()]
            new_t = core._num(tparts[-1]) if tparts else None
            old_t = core._num(tparts[0]) if len(tparts) >= 2 else None
            act = (r.get("action") or "").strip().lower() or None
            if act == "reiterated" and old_t and new_t:
                act = "target raised" if new_t > old_t else ("target cut" if new_t < old_t else "reiterated")
            views.append({"firm": r["analyst"].replace("&amp;", "&"), "analyst": None,
                          "rating": core.clean_rating(rating), "prev_rating": core.old_rating(rating),
                          "stance": core.stance_of(rating), "action": act, "target": new_t, "prev_target": old_t,
                          "date": d.isoformat() if d else None, "source": "Finviz", "url": url, "kind": "rating"})
    views.sort(key=lambda v: v["date"] or "", reverse=True)
    return views


# ====================================================================== Zacks Rank

def zacks_view(doc, ticker, url=None):
    row = (doc or {}).get(ticker.upper()) or (doc or {}).get(ticker) or {}
    try:
        rank = int(str(row.get("zacks_rank") or "").strip())
    except ValueError:
        return None
    if rank not in ZACKS_RANK:
        return None
    label, stance = ZACKS_RANK[rank]
    upd = (((row.get("source") or {}).get("sungard") or {}).get("updated") or "")[:10]
    return {"firm": "Zacks", "analyst": None, "rating": "%s (Zacks Rank #%d)" % (label, rank), "stance": stance,
            "action": None, "target": None, "prev_target": None, "date": core._date(upd).isoformat()
            if core._date(upd) else None, "source": "Zacks", "url": url, "kind": "quant",
            "note": "A quantitative rank from earnings-estimate revisions, not an analyst's opinion."}


# ====================================================================== headlines (rules without Gemini)

_RATING_WORDS = (r"strong buy|buy|outperform|overweight|accumulate|positive|hold|neutral|equal[- ]weight|"
                 r"market perform|sector perform|peer perform|in-line|sector weight|sell|underperform|underweight|"
                 r"reduce|negative")
_RATING = re.compile(r"\b(?:to|at|with|reiterates?|maintains?|keeps?|rates?|rated|initiates?(?: coverage)?(?: on [^,]{1,40})?"
                     r"(?: with| at)?|a|an)\s+['\"‘’]?(%s)['\"‘’]?\b" % _RATING_WORDS, re.I)
_TGT = re.compile(r"(?:price target|target price|\bPT\b|target)[^$]{0,40}?\$\s?(\d[\d,]*(?:\.\d+)?)"
                  r"(?:\s*(?:/share)?\s*(?:from|vs\.?)\s*\$\s?(\d[\d,]*(?:\.\d+)?))?", re.I)
_FROM_TO = re.compile(r"from\s+\$\s?(\d[\d,]*(?:\.\d+)?)\s+to\s+\$\s?(\d[\d,]*(?:\.\d+)?)", re.I)
_ACTION = re.compile(r"\b(upgrade[sd]?)\b|\b(downgrade[sd]?)\b|\b(initiat\w+|starts? coverage|launch\w* coverage)\b|"
                     r"\b(rais\w+|lift\w*|boost\w*|hik\w+|ups|increas\w+)\b[^.]{0,30}\btarget|\btarget\b[^.]{0,15}\b(raised|lifted|boosted|increased)\b|"
                     r"\b(cut\w*|lower\w*|slash\w*|trim\w*|reduc\w+)\b[^.]{0,30}\btarget|\btarget\b[^.]{0,15}\b(cut|lowered|slashed|trimmed|reduced)\b|"
                     r"\b(reiterat\w+|maintain\w*)\b", re.I)
_SKIP = re.compile(r"\?\s*$|\bmy price target\b|\bour price target\b|\bwe(?:'re| are)\b|\bstocks to\b|\btop \d+\b|"
                   r"\b\d+ (?:stocks|picks)\b|\bvs\.? \b", re.I)


def extract_calls(title, last_price=None):
    """One headline -> [call] when it names a firm and its rating, action or dollar target (no Gemini)."""
    if not title or _SKIP.search(title):
        return []
    firm, pos = None, None
    for canon, rx in core._FIRMS:
        m = rx.search(title)
        if m and (pos is None or m.start() < pos):
            firm, pos = canon, m.start()
    if not firm:
        return []
    act = None
    m = _ACTION.search(title)
    if m:
        g = [i for i, x in enumerate(m.groups()) if x]
        k = g[0] if g else None
        act = {0: "upgrade", 1: "downgrade", 2: "initiate", 3: "target raised", 4: "target raised",
               5: "target cut", 6: "target cut", 7: "maintain"}.get(k)
    rating = None
    rm = _RATING.search(title)
    if rm:
        rating = core.clean_rating(rm.group(1))
    target = None
    fm = _FROM_TO.search(title)
    if fm:
        target = core._num(fm.group(2))
    else:
        tm = _TGT.search(title)
        if tm:
            target = core._num(tm.group(1))
    if target and last_price and not 0.3 * last_price <= target <= 3 * last_price:
        target = None
    if not (act or rating or target):
        return []
    stance = core.stance_of(rating)
    if stance is None and act in ("upgrade", "downgrade"):
        stance = None          # direction is known, the level is not: leave it unrated
    return [{"firm": firm, "analyst": None, "rating": rating, "stance": stance, "action": act, "target": target,
             "prev_target": None}]


def headline_query(ticker, name):
    return '"%s" OR "%s" (price target OR upgrade OR downgrade OR analyst rating) when:%dd' % (
        ticker, name, core.HEADLINE_DAYS)


# ====================================================================== profile and the block

def profile(ticker, *, source=None):
    get = _getter(source)
    t = ticker.upper()
    try:
        d = _nq_rows(_json(get(NQ_PROFILE % t.replace(".", "%2F"), name="analysts/nasdaq-profile-%s.json" % t,
                               headers2=NQ_HEADERS)))
    except Exception:  # noqa: BLE001
        return None
    text = ((d.get("CompanyDescription") or {}).get("value") or "").strip()
    if not text:
        return None
    return {"text": re.sub(r"\s+", " ", text), "source": "Nasdaq", "url": "https://www.nasdaq.com/market-activity/stocks/%s"
            % t.lower().replace(".", "."), "sector": (d.get("Sector") or {}).get("value"),
            "industry": (d.get("Industry") or {}).get("value"), "website": (d.get("CompanyUrl") or {}).get("value")}


def _short(name, ticker):
    if not name:
        return ticker
    s = re.sub(r"[,.]?\s*\b(inc|incorporated|corp|corporation|co|company|ltd|plc|holdings?|group|class [ab])\b\.?",
               "", name, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" ,.&")
    return s or name


def analysts(ticker, *, name=None, last_price=None, now=None, source=None, budget_s=25.0,
             gemini_timeout=core.GEMINI_TIMEOUT_S, headlines=True, use_gemini=True):
    """The analysts block of a US analysis (docs/design/analysts.md §4). Never raises for data problems.
    headlines=False skips the Google News search and use_gemini=False the Gemini read: the structured sites only
    (the US holdings' targets, which must not spend the Gemini hourly cap), as nsetrader.analysts does."""
    t = ticker.upper()
    short = _short(name, t)
    get = _getter(source)
    get_news = get if source is not None and source.offline else core.cached_get(NEWS_TTL_S, prefix="us/analysts")
    nq = t
    jobs = {}
    if core.enabled("nasdaq"):
        jobs["nasdaq"] = lambda: (_json(get(NQ_TARGET % nq, name="analysts/nasdaq-targetprice-%s.json" % t, headers2=NQ_HEADERS)),
                                  _json(get(NQ_RATINGS % nq, name="analysts/nasdaq-ratings-%s.json" % t, headers2=NQ_HEADERS)))
    if core.enabled("finviz"):
        jobs["finviz"] = lambda: get(FINVIZ % t.replace(".", "-"), name="analysts/finviz-%s.html" % t)
    if core.enabled("stockanalysis"):
        jobs["stockanalysis"] = lambda: get(STOCKANALYSIS % t.lower(), name="analysts/stockanalysis-%s.html" % t)
    if core.enabled("zacks"):
        jobs["zacks"] = lambda: _json(get(ZACKS % t.replace(".", "-"), name="analysts/zacks-%s.json" % t))
    if headlines and core.enabled("headlines"):
        jobs["headlines"] = lambda: core.google_news(get_news, headline_query(t, short), "US")
    got, errs = {}, {}
    t0 = time.time()
    pool = ThreadPoolExecutor(max_workers=5)
    futs = {k: pool.submit(f) for k, f in jobs.items()}
    wait(list(futs.values()), timeout=max(1.0, budget_s - 2.0))
    for k, f in futs.items():
        if not f.done():
            errs[k] = "no answer within %d s" % budget_s
            continue
        try:
            got[k] = f.result()
        except Exception as exc:  # noqa: BLE001
            errs[k] = re.sub(r"\s+", " ", str(exc) or type(exc).__name__)[:200]
    pool.shutdown(wait=False)

    views, consensus, sources, covering, notes = [], [], [], [], []
    if "nasdaq" in got:
        try:
            cons, vs, covering, _mean = nasdaq_views(*got["nasdaq"])
            if cons:
                cons["url"] = "https://www.nasdaq.com/market-activity/stocks/%s/analyst-research" % t.lower()
                consensus.append(cons)
            views += vs
            if not cons and not vs and not covering:
                why = _nq_error(got["nasdaq"][0]) or _nq_error(got["nasdaq"][1])
                raise ValueError("no analyst data for %s%s" % (t, " (Nasdaq: %s)" % why if why else ""))
            sources.append({"id": "nasdaq", "name": LABELS["nasdaq"], "ok": True, "items": len(vs),
                            "count": (cons or {}).get("n"), "url": (cons or {}).get("url")})
        except Exception as exc:  # noqa: BLE001
            errs["nasdaq"] = re.sub(r"\s+", " ", str(exc))[:200]
    if "finviz" in got:
        url = FINVIZ % t.replace(".", "-")
        vs = finviz_parse(got["finviz"], url=url)
        views += vs
        sources.append({"id": "finviz", "name": LABELS["finviz"], "ok": bool(vs), "items": len(vs), "url": url,
                        "error": None if vs else "no rating events on the page"})
    if "stockanalysis" in got:
        url = STOCKANALYSIS % t.lower()
        r = core.stockanalysis_parse(got["stockanalysis"], currency="USD", url=url)
        views += r["views"]
        if r["consensus"]:
            consensus.append(r["consensus"])
        sources.append({"id": "stockanalysis", "name": LABELS["stockanalysis"], "ok": bool(r["views"] or r["consensus"]),
                        "items": len(r["views"]), "count": (r["consensus"] or {}).get("n"), "url": url,
                        "error": None if (r["views"] or r["consensus"]) else "no analyst data on the page"})
    if "zacks" in got:
        url = "https://www.zacks.com/stock/quote/%s" % t
        z = zacks_view(got["zacks"], t, url=url)
        if z:
            views.append(z)
        sources.append({"id": "zacks", "name": LABELS["zacks"], "ok": z is not None, "items": 1 if z else 0,
                        "url": url, "error": None if z else "no Zacks Rank for %s" % t})
    headlines = []
    if "headlines" in got:
        items, url = got["headlines"]
        rx = re.compile(r"\b%s\b|%s" % (re.escape(t), re.escape(short)), re.I)
        headlines = [it for it in items if rx.search(it["title"])]
        sources.append({"id": "headlines", "name": LABELS["headlines"], "ok": True, "items": len(headlines), "url": url})
    for k, why in errs.items():
        sources.append({"id": k, "name": LABELS.get(k, k), "ok": False, "error": why})
    off = [LABELS[k] for k in SOURCES if not core.enabled(k)]
    if off:
        notes.append("Switched off: %s (NSETRADER_ANALYST_SOURCES)." % ", ".join(off))
    block = core.build_block(market="US", currency="USD", company=short, ticker=t, views=views, consensus=consensus,
                             headlines=headlines, sources=sources, last_price=last_price, now=now,
                             fallback=lambda title: extract_calls(title, last_price), covering=covering,
                             extra_notes=notes, timeout=gemini_timeout, use_gemini=use_gemini)
    block["seconds"] = round(time.time() - t0, 2)
    return block
