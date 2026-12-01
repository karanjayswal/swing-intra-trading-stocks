"""World and India news, read by Gemini (or the lexicon), and the NSE stocks the news points at.

    market_news(*, now=None, hours=24, budget_s=20.0, limit=40) -> dict
    suggest(universe="nifty100", *, symbols=None, now=None, top=10, hours=48, budget_s=60.0,
            shortlist=12) -> dict

One news source: The Economic Times (nsetrader.newsfeed). market_news() reads ET's world feeds
(international, world/business, US stocks, commodities) and India feeds (markets, stocks, economy), scores
every headline (nsetrader.gemini.score_headlines; lexicon without a key) and asks for a macro digest (risk
score, themes, sector tilts by NSE sectoral index).

suggest() turns that into candidates, cheaply:
  1. one scan of ET's market-wide company feeds (stocks, markets, company, industry; cached 15 min) for
     headlines that name a stock of the universe (newsscore.company_matcher, title only);
  2. those headlines are read once (Gemini batches of <= 40, each headline cached 24 h);
  3. only a shortlist (stocks with a positive, relevant headline; at most `shortlist`) gets the per-company
     ET search (one Google News site query each, 30-min cache, nsetrader.net pacing, 3 at a time);
  4. a stock is a **news** candidate when its recency-weighted news score >= NEWS_SCORE_MIN, it has a
     headline with sentiment >= POS_MIN and relevance >= REL_MIN in the last FRESH_H hours, and no relevant
     negative headline (sentiment <= NEG_MAX, relevance >= REL_MIN) newer than that;
  5. a stock is a **sector** candidate when the macro digest tilts its sectoral index by >= SECTOR_MIN
     (SECTOR_MAP maps the NIFTY list "Industry" to the indices), its own news is not negative, at most
     SECTOR_PER_INDEX per index (stocks with positive news first, then NIFTY 50 members, then list order);
  6. rank = 0.7 x news score + 0.3 x sector tilt (news only: the news score; sector only: 0.5 x tilt).

Each candidate carries its headlines, sentiment and a one-line reason; `symbols` is the list ready for
picker.pick(symbols=...). Technical confirmation is not done here (phase 2 runs the picker and a live-data
check). News never changes a probability (DESIGN §10.1).
"""

import datetime as _dt
import math
import time
from concurrent.futures import ThreadPoolExecutor

from nsetrader import DISCLAIMER, gemini, market, newsfeed, newsscore, symbols

__all__ = ["market_news", "suggest", "sector_indices", "SECTOR_MAP", "NOTE", "THRESHOLDS"]

IST = market.IST
UTC = _dt.timezone.utc

NOTE = "news sentiment read by Gemini from headlines, not a forecast; it never changes a probability"
LEXICON_NOTE = ("news sentiment read by the lexicon from headlines (Gemini not used: %s), not a forecast; "
                "it never changes a probability")

# NIFTY list "Industry" (nsetrader/data/nifty*.csv) -> NSE sectoral indices. Banks also map to NIFTY BANK
# (name contains "Bank"), public-sector banks to NIFTY PSU BANK. Capital Goods, Construction, Construction
# Materials and Telecommunication have no sectoral index of their own: NIFTY INFRASTRUCTURE is the nearest.
# Not mapped (no sector tilt; news candidates only): Consumer Services, Services, Textiles, Diversified.
SECTOR_MAP = {
    "Automobile and Auto Components": ("NIFTY AUTO",),
    "Financial Services": ("NIFTY FINANCIAL SERVICES",),
    "Information Technology": ("NIFTY IT",),
    "Healthcare": ("NIFTY PHARMA", "NIFTY HEALTHCARE"),
    "Fast Moving Consumer Goods": ("NIFTY FMCG",),
    "Metals & Mining": ("NIFTY METAL",),
    "Oil Gas & Consumable Fuels": ("NIFTY OIL & GAS", "NIFTY ENERGY"),
    "Power": ("NIFTY ENERGY",),
    "Realty": ("NIFTY REALTY",),
    "Consumer Durables": ("NIFTY CONSUMER DURABLES",),
    "Media Entertainment & Publication": ("NIFTY MEDIA",),
    "Chemicals": ("NIFTY CHEMICALS",),
    "Capital Goods": ("NIFTY INFRASTRUCTURE",),
    "Construction": ("NIFTY INFRASTRUCTURE",),
    "Construction Materials": ("NIFTY INFRASTRUCTURE",),
    "Telecommunication": ("NIFTY INFRASTRUCTURE",),
}
PSU_BANKS = {"SBIN", "BANKBARODA", "PNB", "CANBK", "UNIONBANK", "INDIANB", "BANKINDIA", "IOB", "UCOBANK",
             "CENTRALBK", "MAHABANK", "PSB"}

POS_MIN = 0.25          # a headline counts as positive (Gemini -1..1; the lexicon's +1 of 4 = 0.25)
NEG_MAX = -0.25
REL_MIN = 0.5           # relevance to the company (Gemini 0..1; the lexicon: 1 / companies named, at most 1)
NEWS_SCORE_MIN = 0.2    # recency-weighted mean of sentiment x relevance over the company's stories
FRESH_H = 48            # the positive headline must be this recent
HALF_LIFE_H = 24.0      # recency weight of a story in the company news score
SECTOR_MIN = 0.3        # macro digest tilt for a sector candidate
SECTOR_PER_INDEX = 3
LIST_PENALTY_N = 4      # a headline naming this many companies or more is a list: relevance x 0.5
THRESHOLDS = {"pos_min": POS_MIN, "neg_max": NEG_MAX, "rel_min": REL_MIN, "news_score_min": NEWS_SCORE_MIN,
              "fresh_h": FRESH_H, "half_life_h": HALF_LIFE_H, "sector_min": SECTOR_MIN,
              "sector_per_index": SECTOR_PER_INDEX}


def sector_indices(industry, code=None, name=None):
    """NSE sectoral indices for a NIFTY list industry (SECTOR_MAP), with the bank refinements."""
    out = list(SECTOR_MAP.get(industry or "", ()))
    if industry == "Financial Services" and name and " bank" in (" " + name.lower()):
        out.insert(0, "NIFTY BANK")
        if code in PSU_BANKS:
            out.append("NIFTY PSU BANK")
    return out


def _now(now):
    return newsscore._as_now(now)


def _iso(t):
    return t.astimezone(IST).isoformat() if isinstance(t, _dt.datetime) else None


def _public(it, g=None):
    d = {"title": it.get("title"), "url": it.get("link"), "published": _iso(it.get("time")),
         "source": newsfeed.ET_SOURCE, "publisher": it.get("publisher"), "feed": it.get("feed"),
         "origin": it.get("origin")}
    if g is not None:
        d.update(sentiment=g.get("sentiment"), label=g.get("label"), relevance=g.get("relevance"),
                 symbols=g.get("symbols") or [], sectors=g.get("sectors") or [], horizon=g.get("horizon"),
                 reason=g.get("reason"), engine=g.get("engine"))
    return d


def _tone(scored):
    """Relevance-weighted mean sentiment of scored items -> (mean, label)."""
    num = den = 0.0
    for g in scored:
        w = g.get("relevance")
        w = 1.0 if w is None else max(0.05, float(w))
        num += w * float(g.get("sentiment") or 0.0)
        den += w
    m = round(num / den, 3) if den else 0.0
    return m, ("bullish" if m >= POS_MIN / 2 else "bearish" if m <= NEG_MAX / 2 else "neutral")


def _engine_of(*engines):
    es = {e for e in engines if e}
    if not es:
        return "lexicon"
    return es.pop() if len(es) == 1 else "mixed"


def _note(engine, reason):
    return NOTE if engine in ("gemini", "mixed") else LEXICON_NOTE % (reason or "not available")


# ====================================================================== market_news

def market_news(*, now=None, hours=24, budget_s=20.0, limit=40):
    """World + India ET headlines with their sentiment and the macro digest, inside `budget_s` seconds
    (fetch + Gemini; what does not fit falls back to the lexicon and says so). Never raises."""
    t0 = time.time()
    now_ist = _now(now)
    fetch_timeout = max(3.0, min(newsfeed.FETCH_TIMEOUT_S, budget_s * 0.5))
    with ThreadPoolExecutor(max_workers=2) as pool:
        fw = pool.submit(newsfeed.market_headlines, "world", hours=hours, now=now_ist, timeout=fetch_timeout)
        fi = pool.submit(newsfeed.market_headlines, "india", hours=hours, now=now_ist, timeout=fetch_timeout)
        res = {}
        for kind, f in (("world", fw), ("india", fi)):
            try:
                res[kind] = f.result()
            except Exception as exc:
                res[kind] = {"items": [], "feeds": [], "counts": {}, "notes": ["%s feeds failed: %s" % (kind, exc)]}
    t_fetch = time.time() - t0
    world = res["world"]["items"][:limit]
    india = res["india"]["items"][:limit]
    left = budget_s - (time.time() - t0)
    notes = res["world"].get("notes", []) + res["india"].get("notes", [])

    def lex_all(reason):
        return (gemini.lexicon_scores(world, reason), gemini.lexicon_scores(india, reason),
                gemini.lexicon_digest(world, india, reason))
    t1 = time.time()
    if not gemini.available():
        sw, si, dg = lex_all(gemini.status()["reason"])
    elif left < 4:
        sw, si, dg = lex_all("time budget used up before Gemini (%.0f s)" % budget_s)
    else:
        g_to = max(3.0, left - 0.5)
        with ThreadPoolExecutor(max_workers=3) as pool:
            a = pool.submit(gemini.score_headlines, world, context="World news from The Economic Times",
                            about="Indian listed stocks and the Indian market", timeout=g_to)
            b = pool.submit(gemini.score_headlines, india, context="India news from The Economic Times",
                            about="Indian listed stocks and the Indian market", timeout=g_to)
            c = pool.submit(gemini.macro_digest, world, india, timeout=g_to)
            try:
                sw, si, dg = a.result(), b.result(), c.result()
            except Exception as exc:   # never fail the request
                sw, si, dg = lex_all("Gemini failed: %s" % gemini.scrub(exc))
    t_gem = time.time() - t1

    def block(kind, items, sc, src):
        rows = [_public(it, g) for it, g in zip(items, sc["items"])]
        mean, label = _tone(sc["items"])
        return {"items": rows, "count": len(rows), "sentiment": mean, "label": label, "engine": sc["engine"],
                "engine_reason": sc.get("reason"), "feeds": src.get("feeds", []),
                "skipped": src.get("counts", {})}
    engine = _engine_of(sw["engine"], si["engine"], dg["engine"])
    reason = "; ".join(sorted({r for r in (sw.get("reason"), si.get("reason"), dg.get("reason")) if r})) or None
    macro = {k: dg.get(k) for k in ("engine", "reason", "model", "risk_score", "label", "themes", "sector_tilts",
                                    "summary")}
    return {
        "ok": True, "kind": "market_news", "generated_at": now_ist.isoformat(), "source": newsfeed.ET_SOURCE,
        "hours": hours, "engine": engine, "engine_reason": reason,
        "model": sw.get("model") or si.get("model") or dg.get("model"),
        "world": block("world", world, sw, res["world"]), "india": block("india", india, si, res["india"]),
        "macro": macro, "gemini": gemini.status(),
        "timings_s": {"fetch": round(t_fetch, 2), "gemini": round(t_gem, 2), "total": round(time.time() - t0, 2)},
        "budget_s": budget_s, "notes": notes, "note": _note(engine, reason), "disclaimer": DISCLAIMER,
    }


# ====================================================================== suggest

def _universe_rows(universe, syms):
    if syms:
        rows = []
        for s in syms:
            try:
                sym = symbols.normalize(s)
            except ValueError:
                continue
            info = symbols.info(sym) or {}
            rows.append({"symbol": sym, "name": info.get("name"), "industry": info.get("industry")})
        return rows
    return symbols.universe(universe)


def _company_score(entries, now_utc):
    """entries [(item, g, rel)] -> recency-weighted mean of sentiment x relevance over stories."""
    if not entries:
        return 0.0
    num = den = 0.0
    for it, g, rel in entries:
        age_h = max(0.0, (now_utc - it["time"]).total_seconds() / 3600.0) if it.get("time") else 72.0
        w = 0.5 ** (age_h / HALF_LIFE_H)
        num += w * float(g["sentiment"]) * rel
        den += w
    return num / (den + 0.25)         # a little shrink: one mild headline is not a strong signal


def _rel(g, code, n_named):
    """Relevance of a scored headline to one company."""
    if g.get("engine") == "gemini" and g.get("relevance") is not None:
        r = float(g["relevance"])
        if g.get("symbols") and code not in g["symbols"]:
            r *= 0.5
    else:
        r = 1.0 / max(1, n_named)
    if n_named >= LIST_PENALTY_N:
        r *= 0.5
    return round(min(1.0, r), 3)


def suggest(universe="nifty100", *, symbols=None, now=None, top=10, hours=48, budget_s=60.0, shortlist=12):
    """News-based candidates (see the module docstring). Never raises on data problems."""
    import nsetrader.symbols as _symbols  # the parameter `symbols` shadows the module name
    t0 = time.time()
    now_ist = _now(now)
    now_utc = now_ist.astimezone(UTC)
    timings, notes = {}, []
    rows = _universe_rows(universe, symbols)
    by_sym = {r["symbol"]: r for r in rows}

    # 1. world + India news and the macro digest
    mn = market_news(now=now_ist, hours=24, budget_s=min(25.0, budget_s * 0.4))
    timings["market_news"] = mn["timings_s"]["total"]

    # 2. one scan of the market-wide company feeds
    t = time.time()
    scan = newsfeed.market_items(newsfeed.COMPANY_FEEDS, hours=hours, now=now_utc)
    notes += scan.get("notes", [])
    matchers = {}
    for r in rows:
        try:
            matchers[r["symbol"]] = newsscore.company_matcher(r["symbol"], r.get("name"))
        except Exception:
            continue
    named = {}                  # canonical id -> [symbols named in the title]
    for it in scan["items"]:
        hits = [s for s, m in matchers.items() if m(it.get("title") or "")]
        if hits:
            named[it["canonical"] or it["id"]] = hits
    scan_items = [it for it in scan["items"] if (it["canonical"] or it["id"]) in named]
    timings["scan"] = round(time.time() - t, 2)

    t = time.time()
    left = budget_s - (time.time() - t0)
    sc = gemini.score_headlines(scan_items, context="Indian company news from The Economic Times",
                                about="each company it names", timeout=max(3.0, min(25.0, left * 0.5))) \
        if scan_items else {"engine": "gemini" if gemini.available() else "lexicon",
                            "reason": None if gemini.available() else gemini.status()["reason"], "items": []}
    timings["score_scan"] = round(time.time() - t, 2)
    per = {}                    # symbol -> [(item, g, rel)]
    for it, g in zip(scan_items, sc["items"]):
        hits = named[it["canonical"] or it["id"]]
        for s in hits:
            per.setdefault(s, []).append((it, g, _rel(g, _symbols.nse_code(s), len(hits))))

    # 3. shortlist -> per-company ET search
    def best_pos(entries):
        return max([g["sentiment"] * rel for it, g, rel in entries
                    if g["sentiment"] >= POS_MIN and rel >= REL_MIN] or [0.0])
    short = sorted((s for s in per if best_pos(per[s]) > 0), key=lambda s: -best_pos(per[s]))[:shortlist]
    t = time.time()
    extra = {}
    if short:
        def one(sym):
            if time.time() - t0 > budget_s * 0.75:
                return sym, None, "time budget"
            try:
                cn = newsfeed.company_news(sym, days=max(2, int(math.ceil(hours / 24.0))), now=now_utc,
                                           matcher=matchers[sym], market=scan)
                return sym, cn, None
            except Exception as exc:
                return sym, None, str(exc)
        with ThreadPoolExecutor(max_workers=3) as pool:
            for sym, cn, err in pool.map(one, short):
                if err:
                    notes.append("ET search for %s skipped: %s" % (sym, err))
                    continue
                seen = {e[0]["canonical"] or e[0]["id"] for e in per.get(sym, [])}
                extra[sym] = [it for it in cn["items"] if (it["canonical"] or it["id"]) not in seen
                              and it.get("origin") == "google-site"]
    timings["company_search"] = round(time.time() - t, 2)
    t = time.time()
    flat = [(s, it) for s in short for it in extra.get(s, [])]
    if flat:
        left = budget_s - (time.time() - t0)
        lines = [dict(it, title="[%s] %s" % (_symbols.nse_code(s), it["title"])) for s, it in flat]
        sc2 = gemini.score_headlines(lines, context="Each headline is about the NSE company in [brackets]",
                                     about="the company in [brackets]", timeout=max(3.0, min(20.0, left - 2)))
        for (s, it), g in zip(flat, sc2["items"]):
            per.setdefault(s, []).append((it, g, _rel(dict(g, symbols=g.get("symbols") or []),
                                                      _symbols.nse_code(s), 1)))
    else:
        sc2 = {"engine": None, "reason": None}
    timings["score_company"] = round(time.time() - t, 2)

    # 4./5./6. candidates
    tilts = (mn.get("macro") or {}).get("sector_tilts") or {}
    cands = {}
    for s, entries in per.items():
        entries = sorted(entries, key=lambda e: e[0].get("time") or now_utc, reverse=True)
        score = _company_score(entries, now_utc)
        fresh_pos = [e for e in entries if e[1]["sentiment"] >= POS_MIN and e[2] >= REL_MIN and e[0].get("time")
                     and (now_utc - e[0]["time"]).total_seconds() <= FRESH_H * 3600]
        neg = [e for e in entries if e[1]["sentiment"] <= NEG_MAX and e[2] >= REL_MIN]
        newest_pos = fresh_pos[0][0]["time"] if fresh_pos else None
        newer_neg = [e for e in neg if newest_pos and e[0].get("time") and e[0]["time"] > newest_pos]
        r = by_sym.get(s, {})
        idx = sector_indices(r.get("industry"), _symbols.nse_code(s), r.get("name"))
        tilt = max([tilts[i]["tilt"] for i in idx if i in tilts] or [None], key=lambda x: -9 if x is None else x)
        ok_news = score >= NEWS_SCORE_MIN and fresh_pos and not newer_neg
        cands[s] = {"entries": entries, "news_score": round(score, 3), "news_ok": bool(ok_news), "indices": idx,
                    "tilt": tilt, "negative": score < 0}
    # sector candidates
    for index, row in sorted(tilts.items(), key=lambda kv: -kv[1]["tilt"]):
        if row["tilt"] < SECTOR_MIN:
            continue
        members = [r for r in rows if index in sector_indices(r.get("industry"), _symbols.nse_code(r["symbol"]),
                                                              r.get("name"))]

        def order(r):
            c = cands.get(r["symbol"])
            in50 = "nifty50" in ((_symbols.info(r["symbol"]) or {}).get("indices") or [])
            return (-(c["news_score"] if c else 0.0), not in50)
        added = 0
        for r in sorted(members, key=order):
            c = cands.get(r["symbol"])
            if c and c["negative"]:
                continue
            if c is None:
                c = cands[r["symbol"]] = {"entries": [], "news_score": 0.0, "news_ok": False,
                                          "indices": sector_indices(r.get("industry"), _symbols.nse_code(r["symbol"]),
                                                                    r.get("name")), "tilt": None, "negative": False}
            if c["tilt"] is None or row["tilt"] > c["tilt"]:
                c["tilt"] = row["tilt"]
            c.setdefault("sector_hits", []).append(index)
            added += 1
            if added >= SECTOR_PER_INDEX:
                break
    out = []
    for s, c in cands.items():
        sector_ok = bool(c.get("sector_hits"))
        if not c["news_ok"] and not sector_ok:
            continue
        if c["news_ok"] and sector_ok:
            rank = 0.7 * c["news_score"] + 0.3 * (c["tilt"] or 0.0)
        elif c["news_ok"]:
            rank = c["news_score"] + 0.3 * max(0.0, c["tilt"] or 0.0)
        else:
            rank = 0.5 * (c["tilt"] or 0.0)
        r = by_sym.get(s, {})
        heads = []
        for it, g, rel in c["entries"][:4]:
            h = _public(it, g)
            h["title"] = it.get("title")
            h["relevance_to_company"] = rel
            heads.append(h)
        basis = (["company news"] if c["news_ok"] else []) + (["sector tilt"] if sector_ok else [])
        bits = []
        if c["news_ok"]:
            top_pos = next(e for e in c["entries"] if e[1]["sentiment"] >= POS_MIN and e[2] >= REL_MIN)
            bits.append("ET %s: \"%s\" read %s (%+.2f, %s)" % (
                top_pos[0]["time"].astimezone(IST).strftime("%d-%b %H:%M") if top_pos[0].get("time") else "",
                (top_pos[0].get("title") or "")[:110], top_pos[1]["label"], top_pos[1]["sentiment"],
                "Gemini" if top_pos[1].get("engine") == "gemini" else "lexicon"))
        if sector_ok:
            ix = max(c["sector_hits"], key=lambda i: tilts[i]["tilt"])
            bits.append("%s tilted %+.2f by today's world and India headlines (%s)" % (
                ix, tilts[ix]["tilt"], tilts[ix]["reason"][:140]))
        out.append({"symbol": s, "name": r.get("name"), "industry": r.get("industry"),
                    "sector_indices": c["indices"], "basis": basis, "rank_score": round(rank, 3),
                    "news_score": c["news_score"], "sector_tilt": c["tilt"],
                    "headlines": heads, "headline_count": len(c["entries"]), "reason": "; ".join(bits) + "."})
    out.sort(key=lambda x: (-x["rank_score"], x["symbol"]))
    out = out[:max(1, int(top))]
    engine = _engine_of(mn["engine"], sc.get("engine"), sc2.get("engine"))
    reason = "; ".join(sorted({x for x in (mn.get("engine_reason"), sc.get("reason"), sc2.get("reason")) if x})) or None
    timings["total"] = round(time.time() - t0, 2)
    return {
        "ok": True, "kind": "news_picks", "generated_at": now_ist.isoformat(), "source": newsfeed.ET_SOURCE,
        "universe": "custom" if symbols else universe, "universe_size": len(rows), "hours": hours,
        "engine": engine, "engine_reason": reason, "candidates": out, "symbols": [c["symbol"] for c in out],
        "macro": mn.get("macro"), "market": {"world": {k: mn["world"][k] for k in ("sentiment", "label", "count")},
                                             "india": {k: mn["india"][k] for k in ("sentiment", "label", "count")}},
        "counts": {"scanned_headlines": len(scan["items"]), "naming_universe": len(scan_items),
                   "companies_named": len(per), "shortlist": len(short), "candidates": len(out)},
        "thresholds": dict(THRESHOLDS), "timings_s": timings, "budget_s": budget_s, "notes": notes,
        "next_step": "picker.pick(..., symbols=result['symbols']) for technical confirmation",
        "note": _note(engine, reason), "disclaimer": DISCLAIMER,
    }
