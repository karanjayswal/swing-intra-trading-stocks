"""What the "big people" are doing in one NSE stock (DESIGN.md §10.2, method doc §4).

    big_money(symbol, *, news_items=None, shareholding=None, now=None, last_price=None, daily=None) -> dict

Components (each fails soft; the pillar uses the ones that have something to say):

  A. Broker calls from headlines (extract_calls, a port of the research extractor: 60 houses, rating map,
     rupee targets with Indian grouping, nearest-broker attribution per clause, purchases / sell-offs /
     questions / earnings upgrades rejected, target sanity 0.5-2.0 x the last price). Headlines come from
     one source, The Economic Times: a site-restricted Google News query ('"<company>" target price
     site:economictimes.indiatimes.com when:30d', ET hosts only, nsetrader.newsfeed) plus the news items
     passed in (the news block, also ET only), and must name the company. Syndicated copies (same broker within 3 days) merge. Consensus of the extracted
     calls: one call per broker (its latest), counts, median target and implied upside (2+ targets),
     A = recency-weighted mean of buy +1 / hold 0 / sell -1 (+-0.5 upgrade / downgrade, +-0.25 target raised /
     cut; half-life 45 days; unnamed brokerages x0.5; lists, rating sites and TV tips x0.25). The pillar
     uses A shrunk toward 0 by one neutral pseudo-call (sum(w v) / (sum(w) + 1)), as the news pillar's +2
     shrinks thin news, so one or two headlines cannot max out the score. Always labelled "from
     headlines, not a full consensus". No paywalled target (DESIGN §10.1).
  B. Bulk and block deals: NSE's latest-session files (archives bulk.csv / block.csv, fallback the
     large-deal snapshot API) plus the app's own daily log in .cache/deals/<session date>.json (the
     market-wide snapshot is appended once per session date, so history grows from the first run).
     B = tanh(sum(side x min(3, qty / 20-day average volume) x client weight) / 2), client weight 1 for
     funds / FPIs / insurers, 0.1 for trading desks, 0.5 otherwise. Coverage is reported honestly.
  C. Insider trades (NSE PIT, the latest 20 filings) and SAST Reg 29: only market purchases / sales by
     promoters, directors and KMP count (relatives and small values at half weight), pledge revocation +,
     pledge creation / invocation -, last 90 days; C = tanh(sum(sign x min(1, value / ₹10 crore)) / 2).
     NSE's insider feed looks incomplete for 2025-26: "no trades" is not evidence of none.
  D. Shareholding change QoQ (the fundamentals block passed as `shareholding=`): D = 0.4 sign(d promoter)
     + 0.3 clip(d(FII + DII) / 1 pp) + 0.3 clip(d MF / 0.5 pp) (changes under 0.05 pp count as none);
     a promoter pledge above 20% of the promoter holding gives -0.5.
  Market FII/DII cash flows (latest session) are shown as context, not scored.

Score = 50 + 50 x (0.35 A + 0.15 B + 0.25 C + 0.25 D) over the components with data, weights renormalised.
It is a report of what institutions did, not a forecast, and never changes a probability (DESIGN §10.1).
"""

import csv
import datetime as _dt
import io
import json
import math
import os
import re
import statistics
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from nsetrader import data, market, net, newsfeed, newsscore, symbols

__all__ = ["big_money", "extract_calls", "consensus", "parse_deals_csv", "parse_largedeal", "parse_pit",
           "parse_sast", "parse_fiidii", "holdings_change", "log_deals", "read_deal_log", "CONSENSUS_NOTE"]

IST = market.IST
UTC = _dt.timezone.utc

# ====================================================================== broker calls from headlines

BROKERS = {  # canonical -> regex (case-insensitive); global houses active in India, then Indian houses
    "Morgan Stanley": r"morgan stanley", "Goldman Sachs": r"goldman(?: sachs)?", "JPMorgan": r"j\.?\s?p\.?\s?morgan|jpmorgan",
    "Jefferies": r"jefferies", "CLSA": r"\bclsa\b", "Citi": r"\bciti(?:group|bank)?\b", "Nomura": r"nomura",
    "Macquarie": r"macquarie", "UBS": r"\bubs\b", "HSBC": r"\bhsbc\b", "BofA": r"\bbofa\b|bank of america|bofa securities",
    "Bernstein": r"bernstein", "Barclays": r"barclays", "Deutsche Bank": r"deutsche", "Investec": r"investec",
    "Daiwa": r"daiwa", "Mizuho": r"mizuho", "BNP Paribas": r"bnp paribas", "Cantor Fitzgerald": r"cantor(?: fitzgerald)?",
    "Kotak Institutional Equities": r"kotak (?:institutional|securities|equities)|\bkie\b|"
                                    r"\bkotak\b(?=\s+(?:raises|cuts|sees|maintains|retains|says|upgrades|downgrades|"
                                    r"initiates|target|lifts))",
    "Motilal Oswal": r"motilal(?: oswal)?|\bmosl\b|\bmofsl\b", "ICICI Securities": r"icici sec(?:urities)?|\bi-sec\b",
    "HDFC Securities": r"hdfc sec(?:urities)?", "Axis Securities": r"axis (?:securities|capital|direct)",
    "IIFL": r"\biifl\b", "JM Financial": r"jm financial|\bjm fin\b", "Nuvama": r"nuvama|edelweiss",
    "Ambit": r"\bambit\b", "Emkay": r"\bemkay\b", "Elara": r"\belara\b", "Anand Rathi": r"anand rathi",
    "Prabhudas Lilladher": r"prabhudas|\bpl capital\b", "Sharekhan": r"sharekhan", "Geojit": r"geojit",
    "Centrum": r"centrum", "Dolat Capital": r"dolat", "Equirus": r"equirus", "Antique": r"antique stock|\bantique\b",
    "Systematix": r"systematix", "PhillipCapital": r"phillip ?capital", "SBI Securities": r"sbi sec(?:urities)?|sbicap",
    "Yes Securities": r"yes sec(?:urities)?", "Choice Broking": r"choice (?:broking|equity|institutional)",
    "InCred": r"incred", "Nirmal Bang": r"nirmal bang", "BOB Capital": r"bob capital", "Religare": r"religare",
    "Ventura": r"ventura sec", "LKP Securities": r"\blkp\b", "Arihant Capital": r"arihant capital",
    "Monarch Networth": r"monarch networth", "Spark Capital": r"(?:avendus )?spark capital",
    "Asit C Mehta": r"asit c\.? mehta", "B&K Securities": r"b&k sec",
    "Brokerages (unnamed)": r"\bbrokerages?\b|\banalysts?\b|\bthe street\b|^street\b|"
                            r"(?:\d+|two|three|four|five|six|seven|eight|nine|ten) (?:up|down)grades",
    "Share India": r"share india", "Mirae Asset Sharekhan": r"mirae asset", "SMC Global": r"smc global",
    "Swastika": r"swastika", "Mehta Equities": r"mehta equities", "Bonanza": r"bonanza portfolio",
    "Bajaj Broking": r"bajaj broking", "Angel One": r"angel one|angel broking",
}
UNNAMED = "Brokerages (unnamed)"
NOT_BROKERS = r"marketsmojo|simply wall st|univest|kalkine|tickertape|trendlyne|stock forecast"
_BR = [(name, re.compile(pat, re.I)) for name, pat in BROKERS.items()]
BULL = r"strong buy|buy|accumulate|add|outperform|overweight|positive|long"
NEUT = r"hold|neutral|equal[- ]?weight|market[- ]?perform|sector[- ]?perform|in[- ]line|marketweight"
BEAR = r"sell|reduce|underperform|underweight|negative"
RATING = re.compile(r"(?:upgrade[sd]?|downgrade[sd]?|raises?|cuts?|to|with|maintains?|retains?|reiterates?|keeps?|"
                    r"initiates?(?: coverage)?(?: with)?|rated?|recommends?|says|a|an|gives?|'|\"|\b)\s*['\"‘’]?"
                    r"(%s|%s|%s)['\"‘’]?\b" % (BULL, NEUT, BEAR), re.I)
RS = r"(?:₹|rs\.?|inr|rupees?)\s?"
NUM = r"(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
TARGET = [
    re.compile(r"(?:target|tp|price target|target price)(?: price)?(?: of| at| to| is| set at| raised to| cut to| hiked to|"
               r" lowered to| revised to)?\s*:?\s*" + RS + NUM, re.I),
    re.compile(RS + NUM + r"\s*(?:target|tp|price target)", re.I),
    re.compile(r"\btgt\.?\s*" + NUM, re.I),
    re.compile(r"(?:sees?|seeing|upside to|downside to)\s+(?:the stock (?:at|to)\s+)?" + RS + NUM, re.I),
]
RANGE_TAIL = re.compile(r"\s*(?:-|–|to)\s*(?:₹|rs\.?\s?)?" + NUM, re.I)
UPSIDE = re.compile(r"(\d+(?:\.\d+)?)\s?%\s+(?:more\s+|further\s+|additional\s+)?(upside|downside)|"
                    r"(upside|downside) (?:potential )?of (?:up to |about |nearly )?(\d+(?:\.\d+)?)\s?%", re.I)
LIST_RX = re.compile(r"\b\d+\s+(?:\S+\s+){0,3}(?:stocks|recommendations|picks)\b|stocks to (?:buy|watch)|top \d+|"
                     r"\b(?:stock|top|\d+)\s+picks\b|\bpicks\s+[^,;:]{2,40},|\bradar\b|lists? \d+", re.I)
QUESTION_BUY = re.compile(r"(?:to|you|investors|should\s+\S+)\s+buy\b(?:\s+\S+){0,3}\s*\?|time to buy|good time to buy|"
                          r"buy,? sell,? (?:or )?hold|buy or sell|should you buy|buy now\?", re.I)
QUESTION_ANY = re.compile(r"buy,?\s+sell,?\s+(?:or\s+)?hold|(?:buy|sell)\s+or\s+(?:sell|hold|buy)|"
                          r"sell,?\s+(?:or\s+)?hold\s*\?", re.I)
PURCHASE = re.compile(r"\b(?:as|and|while)\s+(?:\S+\s+){0,4}buys?\b(?!\s+(?:rating|call|view))|\bbuys?\s+"
                      r"(?:[\d.,]+\s*(?:lakh|crore|million|mn|cr)?\s+)?(?:\S+\s+){0,1}(?:shares|stake)\b", re.I)
ACTION = re.compile(r"(rais\w*|hik\w*|ups|increas\w*|lift\w*)\s+(?:its\s+|the\s+)?(?:price\s+)?target|target\s+(?:price\s+)?"
                    r"(?:raised|hiked|increased)|(cut\w*|lower\w*|slash\w*|trim\w*|reduc\w*)\s+(?:its\s+|the\s+)?(?:price\s+)?"
                    r"target|target\s+(?:price\s+)?(?:cut|lowered|slashed|trimmed)|(?<!earnings )(?<!estimate )\b(upgrade[sd]?)\b|"
                    r"(?<!earnings )\b(downgrade[sd]?)\b|\b(initiat\w*)\b", re.I)
BULL_WORDS = re.compile(r"stays? bullish|remains? bullish|bullish (?:call|view|stance|outlook)|maintains? (?:a )?bullish|"
                        r"sees? (?:more|further) upside|top pick", re.I)
TIP_RX = re.compile(r"\btgt\b|\bsl\s*\d|stock of the day", re.I)
STANCE_VALUE = {"buy": 1.0, "hold": 0.0, "sell": -1.0}
ACTION_VALUE = {"upgrade": 0.5, "downgrade": -0.5, "target raised": 0.25, "target cut": -0.25}
CONSENSUS_NOTE = "From headlines in the last 30 days, not a full analyst consensus."
CALL_HALF_LIFE_D = 45.0
A_PSEUDO = 1.0  # the pillar's A is shrunk toward 0 by one neutral pseudo-call: two headlines cannot max it out


def _num(s):
    return float(s.replace(",", ""))


def bucket(word):
    w = word.lower()
    if re.fullmatch(BULL, w):
        return "buy"
    if re.fullmatch(NEUT, w):
        return "hold"
    if re.fullmatch(BEAR, w):
        return "sell"
    return None


def extract_calls(text, last_price=None):
    """Brokerage calls in one headline -> [{"broker", "rating" ("buy"|"hold"|"sell"|None), "rating_word",
    "action", "target", "upside_pct", "list", "tip", "site", "checks": [...]}], one per broker named.

    Each rating / target / upside / action goes to the broker nearest to it in the same clause (clauses
    split on ";", "|" and "but"); brokers named together share them. With last_price, a target outside
    0.5-2.0 x the price is dropped (with the reason in checks) and the implied upside replaces a stated one."""
    text = text or ""
    clauses = [(m.start(), m.end()) for m in re.finditer(r"[^;|]+?(?=;|\||\bbut\b|$)|(?<=\bbut\b)[^;|]+", text)]

    def clause_of(pos):
        for k, (a, b) in enumerate(clauses):
            if a <= pos < b:
                return k
        return -1
    found = []
    for name, rx in _BR:
        for m in rx.finditer(text):
            found.append((m.start(), m.end(), name))
    site = re.search(NOT_BROKERS, text, re.I)
    if site:
        found.append((site.start(), site.end(), site.group(0)))
    found.sort()
    if any(n != UNNAMED and n is not None for _, _, n in found):
        found = [f for f in found if f[2] != UNNAMED]
    seen, brokers_ = set(), []
    for a, b, name in found:
        if name not in seen:
            seen.add(name)
            brokers_.append((a, b, name))
    qspans = [(m.start(), m.end()) for rx in (QUESTION_BUY, QUESTION_ANY) for m in rx.finditer(text)]
    pspans = [(m.start(), m.end()) for m in PURCHASE.finditer(text)]
    items = []   # (pos, kind, value)
    for m in RATING.finditer(text):
        b = bucket(m.group(1))
        if b is None:
            continue
        word = m.group(1).lower()
        s = m.start(1)
        if any(a <= s < e for a, e in qspans) or (word == "buy" and any(a <= s < e for a, e in pspans)):
            continue
        tail = text[m.end(1):m.end(1) + 5].lower()
        if word == "sell" and (tail.startswith("-off") or tail.startswith("off")):
            continue
        ctx = text[max(0, s - 14):m.end(1) + 14].lower()
        if word == "buy" and re.search(r"promoters?|insiders?|fiis?|\blic\b|mutual fund|to buy (?:a |the )?(?:stake|controlling|\d)", ctx):
            continue
        if word in ("add", "long", "positive", "negative", "reduce") and not re.search(
                r"rating|call|to ['\"‘]?%s|['\"‘]%s['\"’]|%s rating|maintain|retain|initiat|upgrade|downgrade" % (word, word, word), ctx):
            continue
        if word == "sell" and re.search(r"sells?\s+(?:\S+\s+){0,3}(?:shares|stake)", text[s:s + 40].lower()):
            continue
        items.append((s, "rating", (b, m.group(1))))
    for m in BULL_WORDS.finditer(text):
        items.append((m.start(), "rating_implied", ("buy", "bullish")))
    for m in ACTION.finditer(text):
        g = m.groups()
        low = m.group(0).lower()
        act = ("target raised" if g[0] or "raised" in low or "hiked" in low or "increased" in low else
               "target cut" if g[1] or re.search(r"cut|lowered|slashed|trimmed", low) else
               "upgrade" if g[2] else "downgrade" if g[3] else "initiate")
        items.append((m.start(), "action", act))
    range_checks = {}
    extra = [re.compile(r"(?:buy|sell|hold|accumulate|add|reduce)\s*,\s*" + RS + NUM, re.I)]
    for a, b, name in brokers_:
        m = re.match(r"\s*:?\s*" + RS + NUM, text[b:], re.I)
        if m and not re.match(r"\s*(?:crore|cr|lakh|bn|billion)", text[b + m.end():]):
            items.append((b + m.start(1), "target", _num(m.group(1))))
    for rx in TARGET + extra:
        for m in rx.finditer(text):
            v = _num(m.group(1))
            if re.match(r"\s*(?:crore|cr\b|lakh|bn|billion|mn|million)", text[m.end(1):], re.I):
                continue
            rm = RANGE_TAIL.match(text[m.end(1):])
            if rm:
                v2 = _num(rm.group(1))
                if v < v2 <= 1.5 * v:
                    range_checks[m.start(1)] = "target range %s-%s: midpoint used" % (m.group(1), rm.group(1))
                    v = (v + v2) / 2.0
            if v >= 1:
                items.append((m.start(1), "target", v))
    for m in UPSIDE.finditer(text):
        val = float(m.group(1) or m.group(4))
        word = (m.group(2) or m.group(3)).lower()
        items.append((m.start(), "upside", val * (1 if word == "upside" else -1)))
    is_list = bool(LIST_RX.search(text))
    if not brokers_:
        kinds = {k for _, k, _ in items}
        upgraded = re.search(r"\b(?:upgraded|downgraded) to\b", text, re.I)
        if not ({"target", "rating"} <= kinds) and not ({"target", "upside"} <= kinds) and not upgraded:
            return []
        brokers_ = [(0, 0, None)]
    calls = {name: {"broker": name, "rating": None, "rating_word": None, "action": None, "target": None,
                    "upside_pct": None, "list": is_list, "tip": bool(TIP_RX.search(text)), "site": False,
                    "checks": []} for _, _, name in brokers_}
    groups = []
    for bk in brokers_:
        if groups and bk[2] is not None and groups[-1][-1][2] is not None and \
                re.fullmatch(r"[\s,&]*(?:and)?[\s,&]*", text[groups[-1][-1][1]:bk[0]] or ""):
            groups[-1].append(bk)
        else:
            groups.append([bk])
    for pos, kind, value in sorted(items, key=lambda x: x[0]):
        cl = clause_of(pos)
        same = [g for g in groups if clause_of(g[0][0]) == cl] or groups
        g = min(same, key=lambda gg: min(min(abs(pos - x[0]), abs(pos - x[1])) for x in gg))
        for bk in g:
            c = calls[bk[2]]
            if kind in ("rating", "rating_implied"):
                if c["rating"] is None:
                    c["rating"], c["rating_word"] = value
            elif kind == "upside":
                if c["upside_pct"] is None:
                    c["upside_pct"] = value
            elif c[kind] is None:
                c[kind] = value
                if kind == "target" and pos in range_checks:
                    c["checks"].append(range_checks[pos])
    out = []
    for c in calls.values():
        if c["rating"] is None and c["action"] in ("upgrade", "downgrade"):
            if c["action"] == "upgrade":
                c["rating"], c["rating_word"] = "buy", "upgrade"
            else:
                c["rating_word"] = "downgrade"
        if c["action"] == "initiate" and c["rating"] is None:
            c["action"] = "initiate coverage"
        if c["target"] and last_price:
            ratio = c["target"] / float(last_price)
            if not 0.5 <= ratio <= 2.0:
                c["checks"].append("target %s is %.0f%% from the last price %s: not used" % (
                    market.format_inr(c["target"], 0), 100 * (ratio - 1), market.format_inr(last_price)))
                c["target"] = None
            else:
                c["upside_pct"] = round(100.0 * (ratio - 1), 1)
        if c["broker"] and re.fullmatch(NOT_BROKERS, c["broker"], re.I):
            c["site"] = True
            c["checks"].append("%s is a rating site / aggregator, not a brokerage (weight 0.25)" % c["broker"])
        if c["broker"] in (UNNAMED, None):
            c["checks"].append("no brokerage named (weight 0.5)")
        if c["tip"]:
            c["checks"].append("short-term trading tip (TV / chat), not a research call: weight 0.25")
        if c["list"]:
            c["checks"].append("multi-stock list headline (weight 0.25)")
            if c["upside_pct"] is not None and c["target"] is None:
                c["checks"].append("the list's upside (%.0f%%) is not this stock's: not used" % c["upside_pct"])
                c["upside_pct"] = None
        if c["rating"] is None and c["target"] is None and c["upside_pct"] is None and c["action"] is None:
            continue
        out.append(c)
    return out


def call_weight(c):
    w = 1.0
    if c.get("broker") in (UNNAMED, None):
        w = 0.5
    if c.get("site") or c.get("tip") or c.get("list"):
        w = 0.25
    return w


def _stance(c):
    """(stance, inferred) from the rating, else from the implied upside."""
    if c.get("rating") in STANCE_VALUE:
        return c["rating"], False
    up = c.get("upside_pct")
    if up is not None:
        return ("buy" if up >= 10 else "sell" if up <= -5 else "hold"), True
    return None, False


def _when_ist(t):
    return t.astimezone(IST) if t else None


def collect_calls(headlines, matcher, last_price=None, now=None, window_days=30):
    """Headlines [{"title","url","source","time"}] -> deduplicated calls on this company, newest first."""
    now = now or market.now_ist()
    cutoff = now - _dt.timedelta(days=window_days)
    raw = []
    seen_titles = set()
    for h in headlines:
        title = h.get("title") or ""
        key = re.sub(r"[^a-z0-9]", "", title.lower())[:80]
        if not title or key in seen_titles:
            continue
        seen_titles.add(key)
        t = h.get("time")
        if t is not None and (t < cutoff or t > now + _dt.timedelta(minutes=10)):
            continue
        if newsscore.QUOTE_PAGE.search(title) or not matcher(title):
            continue
        for c in extract_calls(title, last_price=last_price):
            stance, inferred = _stance(c)
            raw.append(dict(c, stance=stance, stance_inferred=inferred, time=t, title=title,
                            url=h.get("url") or h.get("link"), source=h.get("source") or h.get("publisher"),
                            weight=call_weight(c)))
    raw.sort(key=lambda c: c["time"] or cutoff, reverse=True)
    merged = []
    for c in raw:
        twin = None
        for m in merged:
            if m["broker"] == c["broker"] and m["time"] and c["time"] and \
                    abs((m["time"] - c["time"]).total_seconds()) <= 3 * 86400:
                twin = m
                break
        if twin is None:
            c = dict(c, copies=1, sources=[c["source"]] if c["source"] else [])
            merged.append(c)
            continue
        twin["copies"] += 1
        if c["source"] and c["source"] not in twin["sources"]:
            twin["sources"].append(c["source"])
        for k in ("rating", "rating_word", "action", "target"):
            if twin.get(k) is None and c.get(k) is not None:
                twin[k] = c[k]
        if twin.get("target") is not None and last_price:
            twin["upside_pct"] = round(100.0 * (twin["target"] / float(last_price) - 1), 1)
        elif twin.get("upside_pct") is None and c.get("upside_pct") is not None:
            twin["upside_pct"] = c["upside_pct"]
        if twin.get("stance") is None or (twin.get("stance_inferred") and c.get("stance") and not c.get("stance_inferred")):
            twin["stance"], twin["stance_inferred"] = c["stance"], c["stance_inferred"]
        twin["weight"] = max(twin["weight"], c["weight"])
        for chk in c["checks"]:
            if chk not in twin["checks"]:
                twin["checks"].append(chk)
    for m in merged:
        if m.get("stance") is None or m.get("stance_inferred"):
            st, inf = _stance(m)
            if st is not None:
                m["stance"], m["stance_inferred"] = st, inf
    return merged


def _rating_label(c):
    w = c.get("rating_word")
    if w and w.lower() not in ("upgrade", "downgrade", "bullish"):
        return w.strip("'\"‘’").title().replace("Equal-Weight", "Equal-weight")
    if c.get("action") in ("upgrade", "downgrade"):
        return c["action"].title()
    if w == "bullish":
        return "Bullish"
    return None


def consensus(calls, now, window_days=30, last_price=None):
    """One call per broker (its latest) -> counts, median target (2+ targets), implied upside, A in [-1, 1]."""
    latest = {}
    for c in sorted(calls, key=lambda c: c["time"] or now, reverse=True):
        latest.setdefault(c["broker"] or "(no broker named)", c)
    picks = list(latest.values())
    counts = {"buy": 0, "hold": 0, "sell": 0, "unrated": 0}
    num = den = 0.0
    for c in picks:
        counts[c["stance"] if c.get("stance") in counts else "unrated"] += 1
        v = STANCE_VALUE.get(c.get("stance"), 0.0)
        act = c.get("action")
        if act == "initiate coverage" and c.get("stance") == "buy":
            v += 0.5
        v += ACTION_VALUE.get(act, 0.0)
        if c.get("stance") is None and act not in ACTION_VALUE:
            continue
        age_d = max(0.0, (now - c["time"]).total_seconds() / 86400.0) if c.get("time") else window_days
        w = (0.5 ** (age_d / CALL_HALF_LIFE_D)) * c.get("weight", 1.0)
        num += w * v
        den += w
    targets = [c["target"] for c in picks if c.get("target") and c.get("weight", 1.0) >= 0.5]
    med = statistics.median(targets) if len(targets) >= 2 else None
    up = round(100.0 * (med / float(last_price) - 1), 1) if med and last_price else None
    a = max(-1.0, min(1.0, num / den)) if den > 0 else None
    shrunk = max(-1.0, min(1.0, num / (den + A_PSEUDO))) if den > 0 else None
    return {"n": len(picks), "buy": counts["buy"], "hold": counts["hold"], "sell": counts["sell"],
            "unrated": counts["unrated"], "median_target": round(med, 2) if med else None, "upside_pct": up,
            "targets_n": len(targets), "window_days": window_days, "a": None if a is None else round(a, 3),
            "a_pillar": None if shrunk is None else round(shrunk, 3), "weight_sum": round(den, 3),
            "note": CONSENSUS_NOTE}


# ====================================================================== bulk and block deals

BULK_URL = "https://archives.nseindia.com/content/equities/bulk.csv"
BLOCK_URL = "https://archives.nseindia.com/content/equities/block.csv"
LARGEDEAL_PATH = "snapshot-capital-market-largedeal"
DEALS_TTL_S = 2 * 3600
DESK = re.compile(r"\btrading\b|securities (?:pvt|private)|microcurves|graviton|qe securities|\bhrti\b|junomoneta|"
                  r"tower research|citadel securities|alphagrep|irage|nk securities|mathisys|jump trading|optiver|"
                  r"silverleaf|dovetail|estee advisors", re.I)
INSTITUTION = re.compile(r"mutual fund|\bmf\b|asset management|\bamc\b|insurance|pension|provident fund|sovereign|"
                         r"monetary authority|investment authority|government of|\bfunds?\b|mauritius|\bfpi\b|\bfii\b|"
                         r"\bodi\b|-odi|\bfdi\b|-fdi|goldman sachs|morgan stanley|societe generale|bnp paribas|citigroup|"
                         r"j ?p ?morgan|nomura|\bubs\b|hsbc|vanguard|blackrock|fidelity|norges|abu dhabi|\bgic\b|temasek|"
                         r"capital group|wellington|invesco|steadview|ltr focus|plc\b|\bl\.?p\.?$|master fund|"
                         r"life insurance corporation|trust(?:ee)?s? (?:company|ltd)", re.I)


def _int(v):
    try:
        return int(float(str(v).replace(",", "").strip()))
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        s = str(v).replace(",", "").strip()
        return float(s) if s not in ("", "-", "None", "null") else None
    except (TypeError, ValueError):
        return None


def _date(s):
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%B-%Y", "%d %b %Y"):
        try:
            return _dt.datetime.strptime(s[:11].strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_deals_csv(text, kind):
    """NSE archives bulk.csv / block.csv -> [{"date","kind","symbol","name","client","side","qty","price","remarks"}]."""
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig", "replace")
    if "<html" in text[:500].lower():
        raise ValueError("NSE answered an HTML page, not the %s deals file" % kind)
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if not r or r[0].strip().lower() == "date":
            continue
        if len(r) < 7:
            continue
        d = _date(r[0])
        side = r[4].strip().lower()
        if d is None or side not in ("buy", "sell"):
            continue
        rows.append({"date": d.isoformat(), "kind": kind, "symbol": r[1].strip().upper(), "name": r[2].strip(),
                     "client": re.sub(r"\s+", " ", r[3]).strip(), "side": side, "qty": _int(r[5]),
                     "price": _float(r[6]), "remarks": (r[7].strip() if len(r) > 7 and r[7].strip() not in ("-", "") else None)})
    return rows


def parse_largedeal(payload):
    """NSE /api/snapshot-capital-market-largedeal -> (session date, bulk rows, block rows)."""
    doc = json.loads(payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload)
    if not isinstance(doc, dict):
        raise ValueError("unexpected large-deal answer")
    out = {}
    for kind, key in (("bulk", "BULK_DEALS_DATA"), ("block", "BLOCK_DEALS_DATA")):
        rows = []
        for r in doc.get(key) or []:
            d = _date(r.get("date"))
            side = (r.get("buySell") or "").strip().lower()
            if d is None or side not in ("buy", "sell"):
                continue
            rows.append({"date": d.isoformat(), "kind": kind, "symbol": (r.get("symbol") or "").upper(),
                         "name": r.get("name"), "client": re.sub(r"\s+", " ", r.get("clientName") or "").strip(),
                         "side": side, "qty": _int(r.get("qty")), "price": _float(r.get("watp")),
                         "remarks": r.get("remarks") if r.get("remarks") not in (None, "-") else None})
        out[kind] = rows
    d = _date(doc.get("as_on_date"))
    return (d.isoformat() if d else None), out.get("bulk", []), out.get("block", [])


def _deal_dir():
    return net.cache_path("deals", "x").rsplit(os.sep, 1)[0]


def log_deals(rows_by_kind, source, saved_at=None):
    """Append the market-wide snapshot to .cache/deals/<session date>.json, once per session date and kind.
    rows_by_kind: {"bulk": rows or None, "block": rows or None} (None = that file could not be read).
    Returns the dates written."""
    by_date = {}
    for kind, rows in rows_by_kind.items():
        if rows is None:
            continue
        for r in rows:
            by_date.setdefault(r["date"], {}).setdefault(kind, []).append(r)
    written = []
    for d, kinds in sorted(by_date.items()):
        path = net.cache_path("deals", "%s.json" % d)
        doc = None
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            doc = None
        changed = False
        if not isinstance(doc, dict):
            doc = {"date": d, "saved_at": saved_at, "source": source, "bulk": None, "block": None}
            changed = True
        for kind in ("bulk", "block"):
            if doc.get(kind) is None and rows_by_kind.get(kind) is not None:
                doc[kind] = kinds.get(kind, [])
                doc.setdefault("sources", {})[kind] = source
                changed = True
        if changed:
            net.write_atomic(path, json.dumps(doc, ensure_ascii=False, indent=0))
            written.append(d)
    return written


def read_deal_log(since=None):
    """(rows, dates recorded) from .cache/deals/, dates >= since (a date)."""
    folder = _deal_dir()
    rows, dates = [], []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return rows, dates
    for fn in names:
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.json", fn)
        if not m:
            continue
        d = _dt.date.fromisoformat(m.group(1))
        if since is not None and d < since:
            continue
        try:
            with open(os.path.join(folder, fn), encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        dates.append(d)
        for kind in ("bulk", "block"):
            rows += doc.get(kind) or []
    return rows, dates


def client_type(name):
    if DESK.search(name or ""):
        return "trading desk", 0.1
    if INSTITUTION.search(name or ""):
        return "institution", 1.0
    return "other", 0.5


def _short_qty(q):
    if q is None:
        return "?"
    if q >= 1e7:
        return "%s crore" % ("%.2f" % (q / 1e7)).rstrip("0").rstrip(".")
    if q >= 1e5:
        return "%s lakh" % ("%.1f" % (q / 1e5)).rstrip("0").rstrip(".")
    return market.format_indian(q, 0)


_KEEP_UPPER = {"llp", "fdi", "odi", "fpi", "fii", "pvt", "ltd", "plc", "ii", "iii", "iv", "hrti", "qe", "nk", "sbi",
               "hdfc", "icici", "uti", "lic", "bnp", "ubs", "hsbc", "jp", "gic", "ag", "sa", "nv", "lp", "mf", "kmp"}


def _nice_name(name):
    """"STEADVIEW CAPITAL MAURITIUS LIMITED-FDI" -> "Steadview Capital Mauritius Limited-FDI"."""
    def fix(m):
        w = m.group(0)
        low = w.lower()
        if low in ("pvt", "ltd"):
            return low.title()
        return w.upper() if low in _KEEP_UPPER else w[:1].upper() + w[1:].lower()
    return re.sub(r"[A-Za-z]+", fix, name or "")


def _fmt_date(d):
    if isinstance(d, str):
        d = _dt.date.fromisoformat(d[:10])
    return d.strftime("%d-%b-%Y")


# ====================================================================== insider (PIT) and SAST

PIT_PATH = "corporates-pit?index=equities&symbol=%s"
SAST_PATH = "corporate-sast-reg29?index=equities&symbol=%s"
FIIDII_PATH = "fiidiiTradeReact"
NSE_DAY_TTL_S = 24 * 3600
TEN_CRORE = 1e8
INSIDER_WINDOW_D = 90
PIT_NOTE = ("As filed on NSE (the latest 20 disclosures). NSE's insider feed looks incomplete for 2025-26, "
            "so no trades here is not evidence of none.")


def _category(cat):
    c = (cat or "").lower()
    if "promoter" in c:
        return "promoter"
    if "director" in c:
        return "director"
    if "kmp" in c or "key managerial" in c:
        return "kmp"
    if "relative" in c:
        return "relative"
    if "employee" in c:
        return "employee"
    return "other"


def parse_pit(payload, now=None, window_days=INSIDER_WINDOW_D):
    """NSE corporates-pit JSON -> rows newest first, each with "counted", "sign", "score" and "reason"."""
    doc = json.loads(payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload)
    rows = doc.get("data") if isinstance(doc, dict) else doc
    if not isinstance(rows, list):
        raise ValueError("unexpected PIT answer")
    today = (now or market.now_ist()).date()
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        d = _date(r.get("acqfromDt")) or _date(r.get("date"))
        typ = (r.get("tdpTransactionType") or "").strip()
        mode = (r.get("acqMode") or "").strip()
        cat = _category(r.get("personCategory"))
        shares = _int(r.get("secAcq"))
        value = _float(r.get("secVal"))
        row = {"date": d.isoformat() if d else None, "to": (_date(r.get("acqtoDt")) or d or today).isoformat(),
               "filed": (_date(r.get("intimDt")) or _date(r.get("date")) or d or today).isoformat(),
               "name": (r.get("acqName") or "").strip(), "category": r.get("personCategory"), "group": cat,
               "type": typ, "mode": mode, "shares": shares, "value_inr": value,
               "before_pct": _float(r.get("befAcqSharesPer")), "after_pct": _float(r.get("afterAcqSharesPer")),
               "url": r.get("xbrl"), "counted": False, "sign": 0, "score": 0.0, "reason": None}
        tl, ml = typ.lower(), mode.lower()
        sign, wt = 0, 0.0
        if "pledge" in tl or "pledge" in ml or "revok" in ml:
            if re.search(r"revok|release", tl + " " + ml):
                sign = 1
            else:
                sign = -1
            wt = 1.0 if cat == "promoter" else 0.5 if cat == "relative" else 0.0
            why = "pledge %s" % ("revoked" if sign > 0 else "created / invoked")
        elif "market" in ml and "off" not in ml and ("purchase" in ml or "sale" in ml or "open" in ml
                                                      or tl in ("buy", "sell")):
            sign = 1 if (tl == "buy" or "purchase" in ml) else -1
            wt = 1.0 if cat in ("promoter", "director", "kmp") else 0.5 if cat == "relative" else 0.0
            why = "market %s by %s" % ("purchase" if sign > 0 else "sale", r.get("personCategory") or "an insider")
        else:
            why = "%s (%s): not a market trade" % (mode or typ or "transfer", typ or "-")
        if d is None or (today - d).days > window_days:
            row["reason"] = "older than %d days" % window_days if d else "no date"
        elif wt == 0:
            row["reason"] = why if sign == 0 else "%s: not counted (only promoters, directors, KMP and their " \
                                                  "relatives count)" % why
        else:
            if value is not None and value < 1e6:
                wt *= 0.5
                why += " (small value: half weight)"
            if cat == "relative":
                why += " (immediate relative: half weight)"
            size = min(1.0, (value or 0.0) / TEN_CRORE) if value else 0.1
            row.update(counted=True, sign=sign, score=round(sign * size * wt, 4), reason=why)
        out.append(row)
    out.sort(key=lambda x: (x["date"] or "", x["filed"]), reverse=True)
    return out


def parse_sast(payload, now=None, window_days=INSIDER_WINDOW_D, last_price=None):
    """NSE corporate-sast-reg29 JSON -> rows newest first (Reg 29 acquisitions / sales of 5%+ holders)."""
    doc = json.loads(payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload)
    rows = doc.get("data") if isinstance(doc, dict) else doc
    if not isinstance(rows, list):
        raise ValueError("unexpected SAST answer")
    today = (now or market.now_ist()).date()
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        span = (r.get("acquirerDate") or "").split(" to ")
        d = _date(span[0]) if span and span[0] else None
        filed = _date(r.get("timestamp")) or _date(r.get("sysTime"))
        typ = (r.get("acqSaleType") or "").strip()
        mode = (r.get("acquisitionMode") or "").strip()
        acq, sold = _int(r.get("noOfShareAcq")), _int(r.get("noOfShareSale"))
        promoter = (r.get("promoterType") or "").upper() == "Y"
        row = {"date": (d or filed).isoformat() if (d or filed) else None, "filed": filed.isoformat() if filed else None,
               "name": (r.get("acquirerName") or "").strip(), "promoter": promoter, "type": typ, "mode": mode,
               "shares_acquired": acq, "shares_sold": sold, "holding_after_pct": _float(r.get("totAftShare")),
               "regulation": r.get("regType"), "url": r.get("attachement"), "counted": False, "sign": 0,
               "score": 0.0, "reason": None}
        when = d or filed
        sign = 1 if typ.lower().startswith("acq") else -1 if typ.lower().startswith("sale") else 0
        if when is None or (today - when).days > window_days:
            row["reason"] = "older than %d days" % window_days
        elif "market" not in mode.lower():
            row["reason"] = "%s: not a market trade" % (mode or "transfer")
        elif sign == 0:
            row["reason"] = "type not stated"
        else:
            shares = acq if sign > 0 else sold
            value = shares * float(last_price) if shares and last_price else None
            size = min(1.0, value / TEN_CRORE) if value else 0.5
            wt = 1.0 if promoter else 0.5
            row.update(counted=True, sign=sign, score=round(sign * size * wt, 4),
                       reason="open-market %s by %s" % ("acquisition" if sign > 0 else "sale",
                                                        "a promoter" if promoter else "a 5%+ holder"))
        out.append(row)
    out.sort(key=lambda x: (x["date"] or ""), reverse=True)
    return out


def _name_key(s):
    return {w for w in re.findall(r"[a-z]+", (s or "").lower()) if len(w) > 2 and w not in ("mr", "mrs", "ms", "the")}


def _drop_sast_twins(pit_rows, sast_rows):
    """A promoter's market sale often appears in both PIT and SAST: count it once (PIT wins)."""
    for s in sast_rows:
        if not s["counted"]:
            continue
        for p in pit_rows:
            if not p["counted"] or p["sign"] != s["sign"] or not p["date"] or not s["date"]:
                continue
            gap = abs((_dt.date.fromisoformat(p["date"]) - _dt.date.fromisoformat(s["date"])).days)
            if gap <= 3 and _name_key(p["name"]) & _name_key(s["name"]):
                s.update(counted=False, score=0.0, reason="same trade as the PIT filing by %s" % p["name"])
                break
    return sast_rows


# ====================================================================== shareholding and market flows

def _qoq(sh, key):
    q = sh.get("qoq") or {}
    v = q.get(key)
    if v is None:
        v = sh.get("%s_qoq" % key)
    if v is None:
        hist = sh.get("history") or []
        if len(hist) >= 2 and isinstance(hist[0], dict) and isinstance(hist[1], dict):
            a, b = hist[0].get(key), hist[1].get(key)
            if a is not None and b is not None:
                v = float(a) - float(b)
    return None if v is None else round(float(v), 2)


QUARTER_NAME = {3: "March", 6: "June", 9: "September", 12: "December"}


def holdings_change(shareholding):
    """The fundamentals shareholding block -> (holdings_change dict, D or None, sentences)."""
    if isinstance(shareholding, dict) and isinstance(shareholding.get("shareholding"), dict):
        shareholding = shareholding["shareholding"]
    if not isinstance(shareholding, dict) or shareholding.get("available") is False:
        return None, None, []
    sh = shareholding
    out = {"as_of": sh.get("as_of"), "promoter": sh.get("promoter"), "fii": sh.get("fii"), "dii": sh.get("dii"),
           "mf": sh.get("mf"), "fii_qoq": _qoq(sh, "fii"), "dii_qoq": _qoq(sh, "dii"), "mf_qoq": _qoq(sh, "mf"),
           "promoter_qoq": _qoq(sh, "promoter"), "pledged_pct": sh.get("pledged_pct")}
    texts = []
    qname = ""
    try:
        d = _dt.date.fromisoformat(str(sh.get("as_of"))[:10])
        qname = " in the %s %d quarter" % (QUARTER_NAME.get(d.month, d.strftime("%B")), d.year)
    except (TypeError, ValueError):
        pass
    labels = {"promoter": "promoter holding", "fii": "FPI holding", "dii": "domestic institutions' holding",
              "mf": "mutual fund holding"}
    moves = []
    for k in ("promoter", "fii", "dii", "mf"):
        dv, cur = out["%s_qoq" % k], out.get(k)
        if dv is None or cur is None or abs(dv) < 0.05:
            continue
        prev = float(cur) - dv
        moves.append("%s %s from %.2f%% to %.2f%%" % (labels[k], "rose" if dv > 0 else "fell", prev, float(cur)))
    if moves:
        lead = ("In the %s" % qname[8:]) if qname else "Last quarter"
        texts.append("%s: %s" % (lead, "; ".join(moves)))
    have = [out[k] is not None for k in ("promoter_qoq", "fii_qoq", "dii_qoq", "mf_qoq")]
    if not any(have):
        return out, None, texts

    def clip(x):
        return max(-1.0, min(1.0, x))
    dp = out["promoter_qoq"] or 0.0
    D = 0.4 * (0 if abs(dp) < 0.05 else (1 if dp > 0 else -1))
    inst = (out["fii_qoq"] or 0.0) + (out["dii_qoq"] or 0.0)
    D += 0.3 * clip((0 if abs(inst) < 0.05 else inst) / 1.0)
    mf = out["mf_qoq"] or 0.0
    D += 0.3 * clip((0 if abs(mf) < 0.05 else mf) / 0.5)
    pledge = out.get("pledged_pct")
    if pledge is not None and float(pledge) > 20:
        D -= 0.5
        texts.append("promoters have pledged %.1f%% of their holding (above 20%%)" % float(pledge))
    elif pledge is not None and float(pledge) > 0:
        texts.append("promoters have pledged %.1f%% of their holding" % float(pledge))
    out["text"] = ("; ".join(texts) + ".") if texts else "No meaningful change in the main holder groups%s." % qname
    return out, clip(D), texts


def parse_fiidii(payload):
    rows = json.loads(payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload)
    if not isinstance(rows, list):
        raise ValueError("unexpected FII/DII answer")
    out = {}
    for r in rows:
        cat = (r.get("category") or "").upper()
        key = "fii" if "FII" in cat or "FPI" in cat else "dii" if "DII" in cat else None
        if not key:
            continue
        d = _date(r.get("date"))
        if d:
            out["date"] = d.isoformat()
        out["%s_buy_cr" % key] = _float(r.get("buyValue"))
        out["%s_sell_cr" % key] = _float(r.get("sellValue"))
        out["%s_net_cr" % key] = _float(r.get("netValue"))
    if "fii_net_cr" not in out and "dii_net_cr" not in out:
        raise ValueError("no FII/DII rows")

    def says(label, v):
        if v is None:
            return None
        return "%s net %s %s crore" % (label, "bought" if v >= 0 else "sold", market.format_inr(abs(v)))
    bits = [b for b in (says("FII/FPI", out.get("fii_net_cr")), says("DII", out.get("dii_net_cr"))) if b]
    out["text"] = "%s in the cash market on %s (market-wide, not this stock)." % (
        " and ".join(bits), _fmt_date(out["date"]) if out.get("date") else "the latest session")
    return out


# ====================================================================== fetching (cached, fail soft)

def _nse_json(path, ttl):
    def validate(raw):
        json.loads(raw.decode("utf-8-sig"))
    return newsscore._fetch_cached(net.NSE_API + path, "bigmoney/nse/" + path, ttl=ttl,
                                   session=net.nse_session(), validate=validate)


def _archive_csv(url, kind):
    def validate(raw):
        parse_deals_csv(raw, kind)
    return newsscore._fetch_cached(url, "bigmoney/archives/%s.csv" % kind, ttl=DEALS_TTL_S, validate=validate)


def _why(exc):
    if isinstance(exc, net.RateLimited):
        return "HTTP 429 (rate limited) from %s" % (exc.host or "the server")
    if isinstance(exc, net.NetError) and exc.status == 403 and "nseindia" in ((exc.host or "") + str(exc)):
        # since 2026-12-03 NSE refuses every automated request to www.nseindia.com/api (its archive files still answer)
        return "NSE refuses automated requests to its website (HTTP 403), so this is unavailable for now"
    msg = re.sub(r"https?://\S+", "", str(exc) or exc.__class__.__name__)
    msg = re.sub(r"\s+", " ", msg).strip()
    return msg if len(msg) <= 140 else msg[:137].rstrip() + "..."


# ====================================================================== the pillar

WEIGHTS = {"broker_calls": 0.35, "deals": 0.15, "insider": 0.25, "holdings": 0.25}


def label_for(score, components):
    if score is None:
        return "Unavailable"
    if components == 0:
        return "No signal"
    if score >= 60:
        return "Supportive"
    if score >= 55:
        return "Leaning supportive"
    if score > 45:
        return "Neutral"
    if score > 40:
        return "Leaning negative"
    return "Negative"


def _as_now(now):
    return newsscore._as_now(now)


ET_TARGET_SOURCE = "The Economic Times (target price search)"


def et_target_query(name):
    """'"<company>" target price site:economictimes.indiatimes.com when:30d' (one source: ET)."""
    return '"%s" target price site:%s when:30d' % (name, newsfeed.ET_SITE)


def _et_target_search(name):
    url = newsfeed.GOOGLE % urllib.parse.quote_plus(et_target_query(name))
    try:
        return newsfeed.fetch_cached(url, newsfeed._key("bigmoney/et-target", url), newsfeed.GOOGLE_TTL_S)
    except net.RateLimited as exc:
        raise newsscore.NewsError("%s: HTTP 429 (rate limited) from %s" % (ET_TARGET_SOURCE, exc.host or "the server"))
    except (net.NetError, ValueError) as exc:
        raise newsscore.NewsError("%s: %s" % (ET_TARGET_SOURCE, exc))
    except Exception as exc:  # ET.ParseError from the RSS check
        raise newsscore.NewsError("%s: %s" % (ET_TARGET_SOURCE, exc))


def _items_to_headlines(news_items):
    if isinstance(news_items, dict):
        news_items = news_items.get("items") or []
    out = []
    for it in news_items or []:
        if not isinstance(it, dict) or (it.get("kind") not in (None, "headline")):
            continue
        t = it.get("time")
        if t is None and it.get("published"):
            t = newsscore.parse_time(it["published"])
        out.append({"title": it.get("title"), "url": it.get("url") or it.get("link"),
                    "source": it.get("source") if it.get("source") not in ("Google News",) else it.get("publisher"),
                    "time": t})
    return out


def big_money(symbol, *, news_items=None, shareholding=None, now=None, last_price=None, daily=None):
    """The big-money block of an analysis (DESIGN §10.3 "big_money"). Fails soft per source.

    news_items: the news block (or its "items") whose headlines are scanned for broker calls too;
    shareholding: the fundamentals shareholding block (or the whole fundamentals block);
    last_price / daily: the last price and the daily Series already loaded (sanity checks of targets,
    implied upside, deal size vs the 20-day average volume); fetched through the data layer when absent."""
    sym = symbols.normalize(symbol)
    code = symbols.nse_code(sym)
    now_ist = _as_now(now)
    now_utc = now_ist.astimezone(UTC)
    matcher = newsscore.company_matcher(sym)
    name = matcher.name
    notes, reasons, warnings, sources = [], [], [], []
    q = symbols.url_code(sym)

    adv20 = None
    if daily is not None and len(daily):
        if last_price is None:
            last_price = daily.c[-1]
        vols = [v for v in daily.v[-20:] if v]
        adv20 = sum(vols) / float(len(vols)) if vols else None
    if last_price is None or adv20 is None:
        try:
            s = data.get_series(sym, "1d", 60)
            if last_price is None and len(s):
                last_price = s.c[-1]
            vols = [v for v in s.v[-20:] if v]
            if adv20 is None and vols:
                adv20 = sum(vols) / float(len(vols))
        except Exception as exc:
            notes.append("price history unavailable (%s): targets are not checked against the price" % _why(exc))

    jobs = {
        "google": lambda: _et_target_search(name),
        "bulk": lambda: _archive_csv(BULK_URL, "bulk"),
        "block": lambda: _archive_csv(BLOCK_URL, "block"),
        "pit": lambda: _nse_json(PIT_PATH % q, NSE_DAY_TTL_S),
        "sast": lambda: _nse_json(SAST_PATH % q, NSE_DAY_TTL_S),
        "fiidii": lambda: _nse_json(FIIDII_PATH, DEALS_TTL_S),
    }
    got, errs = {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {k: pool.submit(f) for k, f in jobs.items()}
        for k, f in futs.items():
            try:
                got[k] = f.result()
            except Exception as exc:
                errs[k] = _why(exc)

    comps = {}

    # ---- A. broker calls
    headlines = []
    if "google" in got:
        try:
            n_other = 0
            for it in newsfeed.parse_feed(got["google"], origin="google-site", ticker=sym):
                if not it["host_ok"] or newsfeed.is_junk(it["title"]):
                    n_other += 1
                    continue
                headlines.append({"title": it["title"], "url": it["link"], "source": it.get("publisher"),
                                  "time": it["time"]})
            sources.append({"name": ET_TARGET_SOURCE, "ok": True, "items": len(headlines)})
            if n_other:
                notes.append("skipped %d target-price result(s) not from The Economic Times or not news" % n_other)
        except newsscore.NewsError as exc:
            errs["google"] = str(exc)
    if "google" in errs:
        sources.append({"name": ET_TARGET_SOURCE, "ok": False, "error": errs["google"]})
        notes.append("broker-call headlines could not be read: %s" % errs["google"])
    extra = _items_to_headlines(news_items)
    calls = collect_calls(headlines + extra, matcher, last_price=last_price, now=now_utc)
    cons = consensus(calls, now_utc, last_price=last_price)
    broker_calls = []
    for c in calls:
        broker_calls.append({
            "broker": c["broker"] or "Unnamed source", "rating": _rating_label(c), "stance": c.get("stance"),
            "stance_inferred": bool(c.get("stance_inferred")), "action": c.get("action"),
            "target": round(c["target"], 2) if c.get("target") else None, "upside_pct": c.get("upside_pct"),
            "date": _when_ist(c["time"]).date().isoformat() if c.get("time") else None,
            "published": _when_ist(c["time"]).isoformat() if c.get("time") else None,
            "title": c["title"], "url": c.get("url"), "source": c.get("source"), "copies": c.get("copies", 1),
            "weight": c["weight"], "checks": c["checks"]})
    if "google" in got or extra:
        if cons["a_pillar"] is not None:
            comps["broker_calls"] = cons["a_pillar"]
        if calls:
            line = "%d broker call%s in headlines in the last 30 days (Buy %d · Hold %d · Sell %d%s)" % (
                cons["n"], "" if cons["n"] == 1 else "s", cons["buy"], cons["hold"], cons["sell"],
                " · %d unrated" % cons["unrated"] if cons["unrated"] else "")
            if cons["median_target"]:
                line += "; median target %s (%+.1f%% from %s)" % (
                    market.format_inr(cons["median_target"]), cons["upside_pct"], market.format_inr(last_price))
            reasons.append(line + ". " + CONSENSUS_NOTE)
            top = broker_calls[0]
            bits = [top["broker"]]
            if top["rating"]:
                bits.append(top["rating"])
            elif top["action"]:
                bits.append(top["action"])
            if top["target"]:
                bits.append("target %s" % market.format_inr(top["target"], 0) +
                            (" (%+.0f%%)" % top["upside_pct"] if top["upside_pct"] is not None else ""))
            elif top["upside_pct"] is not None:
                bits.append("%+.0f%% upside stated" % top["upside_pct"])
            reasons.append("Latest call: %s, %s (%s)." % (", ".join(bits), _fmt_date(top["date"]) if top["date"] else "date unknown",
                                                          top["source"] or "headline"))
        else:
            reasons.append("No broker calls on %s found in the news in the last 30 days." % name)

    # ---- B. deals
    latest_rows = {"bulk": None, "block": None}
    deal_source = "NSE archives bulk.csv / block.csv"
    for kind in ("bulk", "block"):
        if kind in got:
            try:
                latest_rows[kind] = parse_deals_csv(got[kind], kind)
            except ValueError as exc:
                errs[kind] = str(exc)
    if latest_rows["bulk"] is None or latest_rows["block"] is None:
        try:
            raw = _nse_json(LARGEDEAL_PATH, DEALS_TTL_S)
            _, b1, b2 = parse_largedeal(raw)
            if latest_rows["bulk"] is None:
                latest_rows["bulk"] = b1
            if latest_rows["block"] is None:
                latest_rows["block"] = b2
            deal_source = "NSE large-deal snapshot"
        except Exception as exc:
            errs["largedeal"] = _why(exc)
    deals_ok = latest_rows["bulk"] is not None or latest_rows["block"] is not None
    latest_date = None
    if deals_ok:
        dates = sorted({r["date"] for k in latest_rows.values() if k for r in k})
        latest_date = dates[-1] if dates else None
        try:
            log_deals(latest_rows, deal_source, saved_at=now_ist.isoformat())
        except OSError as exc:
            notes.append("could not write the deal log: %s" % exc)
        sources.append({"name": "NSE bulk/block deals", "ok": True, "source": deal_source,
                        "session": latest_date, "rows": sum(len(k or []) for k in latest_rows.values())})
    else:
        sources.append({"name": "NSE bulk/block deals", "ok": False,
                        "error": "; ".join(errs.get(k, "") for k in ("bulk", "block", "largedeal") if errs.get(k))})
        notes.append("bulk/block deals could not be read")
    since = (now_ist - _dt.timedelta(days=30)).date()
    log_rows, log_dates = read_deal_log(since)
    seen_deals, deals = set(), []
    for r in log_rows + [r for k in latest_rows.values() if k for r in k]:
        if r.get("symbol") != code:
            continue
        k = (r["date"], r["kind"], r["client"], r["side"], r["qty"], r["price"])
        if k in seen_deals or _dt.date.fromisoformat(r["date"]) < since:
            continue
        seen_deals.add(k)
        ctype, cw = client_type(r["client"])
        x_adv = (r["qty"] / adv20) if adv20 and r.get("qty") else None
        deals.append(dict(r, client_type=ctype, client_weight=cw, x_adv=round(x_adv, 2) if x_adv else None,
                          _x_adv=x_adv,
                          value_cr=round(r["qty"] * r["price"] / 1e7, 2) if r.get("qty") and r.get("price") else None))
    deals.sort(key=lambda r: (r["date"], r["qty"] or 0), reverse=True)
    last_done = min(now_ist.date(), market.last_completed_session(now_ist))
    sessions = market.trading_days(since, last_done)
    recorded = sorted({d for d in log_dates if since <= d <= now_ist.date()})
    if latest_date:
        ld = _dt.date.fromisoformat(latest_date)
        if ld not in recorded:
            recorded.append(ld)
            recorded.sort()
    if not deals_ok and not recorded:
        deals_coverage = "could not check bulk/block deals"
    elif len(recorded) <= 1:
        deals_coverage = ("latest session only (%s): the app keeps its own daily log from now on, so older deals "
                          "are not known yet" % (_fmt_date(recorded[0]) if recorded else "unknown"))
    else:
        deals_coverage = ("latest session plus the app's own log since %s: %d of %d sessions in the last 30 days "
                          "recorded" % (_fmt_date(recorded[0]), len(recorded), len(sessions) or len(recorded)))
    if deals:
        total = 0.0
        qtys = [r["qty"] for r in deals if r.get("qty")]
        mean_q = sum(qtys) / float(len(qtys)) if qtys else None
        for r in deals:
            sign = 1 if r["side"] == "buy" else -1
            if r.get("_x_adv"):
                size = min(3.0, r["_x_adv"])
            elif mean_q and r.get("qty"):
                size = min(3.0, r["qty"] / mean_q)   # no volume history: sizes relative to each other
            else:
                size = 1.0
            total += sign * size * r["client_weight"]
        comps["deals"] = math.tanh(total / 2.0)
        bought = sum(r["qty"] or 0 for r in deals if r["side"] == "buy" and r["client_weight"] >= 0.5)
        sold = sum(r["qty"] or 0 for r in deals if r["side"] == "sell" and r["client_weight"] >= 0.5)
        days_ = sorted({r["date"] for r in deals})
        when = ("on %s" % _fmt_date(days_[0])) if len(days_) == 1 else "between %s and %s" % (
            _fmt_date(days_[0]), _fmt_date(days_[-1]))
        kinds = sorted({r["kind"] for r in deals})
        line = "%d %s deal%s in %s %s" % (len(deals), "/".join(kinds), "" if len(deals) == 1 else "s", code, when)
        if bought or sold:
            line += ": buyers took %s shares and sellers sold %s" % (_short_qty(bought), _short_qty(sold))
            if bought and sold and abs(bought - sold) <= 0.1 * max(bought, sold):
                line += ", net about zero"
            if any(r["client_weight"] < 0.5 for r in deals):
                line += " (trading desks left out)"
        big = max(deals, key=lambda r: (r["client_weight"], r["qty"] or 0))
        line += "; largest: %s %s %s" % (_nice_name(big["client"]), "bought" if big["side"] == "buy" else "sold",
                                         _short_qty(big["qty"]))
        if big.get("x_adv"):
            line += " (%.1f x the 20-day average volume)" % big["x_adv"]
        if big.get("price"):
            line += " at %s" % market.format_inr(big["price"])
        reasons.append(line + ".")
        if not adv20:
            notes.append("deal sizes are compared with each other, not with the average volume (no price history)")
    elif deals_ok or recorded:
        reasons.append("No bulk or block deals in %s recorded since %s." % (
            code, _fmt_date(recorded[0]) if recorded else _fmt_date(since)))

    # ---- C. insider (PIT) and SAST
    pit_rows, sast_rows = [], []
    pit_ok = sast_ok = False
    if "pit" in got:
        try:
            pit_rows = parse_pit(got["pit"], now=now_ist)
            pit_ok = True
        except (ValueError, UnicodeDecodeError) as exc:
            errs["pit"] = "NSE PIT answer was not readable (%s)" % exc
    if "sast" in got:
        try:
            sast_rows = parse_sast(got["sast"], now=now_ist, last_price=last_price)
            sast_ok = True
        except (ValueError, UnicodeDecodeError) as exc:
            errs["sast"] = "NSE SAST answer was not readable (%s)" % exc
    sast_rows = _drop_sast_twins(pit_rows, sast_rows)
    sources.append({"name": "NSE insider trades (PIT)", "ok": pit_ok, "rows": len(pit_rows),
                    "error": errs.get("pit")})
    sources.append({"name": "NSE SAST Reg 29", "ok": sast_ok, "rows": len(sast_rows), "error": errs.get("sast")})
    counted = [r for r in pit_rows + sast_rows if r["counted"]]
    if counted:
        comps["insider"] = math.tanh(sum(r["score"] for r in counted) / 2.0)
        for r in sorted(counted, key=lambda r: -abs(r["score"]))[:2]:
            what = r["reason"]
            val = r.get("value_inr")
            reasons.append("%s: %s%s, %s." % (r["name"].title(), what,
                                               " worth %s" % market.format_inr(val, 0) if val else "",
                                               _fmt_date(r["date"])))
    elif pit_ok or sast_ok:
        newest = next((r["date"] for r in pit_rows if r["date"]), None)
        reasons.append("No promoter, director or KMP market trades filed in the last %d days%s. %s" % (
            INSIDER_WINDOW_D, " (newest insider filing: %s)" % _fmt_date(newest) if newest else "",
            "NSE's insider feed looks incomplete for 2025-26, so this is not evidence of none."))
    if not pit_ok and "pit" in errs:
        notes.append("insider trades could not be read: %s" % errs["pit"])
    if not sast_ok and "sast" in errs:
        notes.append("SAST filings could not be read: %s" % errs["sast"])

    # ---- D. shareholding
    hold, D, hold_texts = holdings_change(shareholding)
    if D is not None:
        comps["holdings"] = D
        reasons.append(hold.get("text") or "")
    elif shareholding is None:
        notes.append("shareholding not supplied: the holdings change comes from the fundamentals card")
    if hold is None:
        why = "shareholding not supplied"
        if isinstance(shareholding, dict):
            inner = shareholding.get("shareholding") if isinstance(shareholding.get("shareholding"), dict) else shareholding
            why = inner.get("reason") or "shareholding unavailable"
        hold = {"available": False, "reason": why, "as_of": None, "fii_qoq": None, "dii_qoq": None, "mf_qoq": None,
                "promoter_qoq": None, "pledged_pct": None, "text": None}
    else:
        hold["available"] = True
    if hold.get("pledged_pct") is not None and float(hold["pledged_pct"]) > 20:
        warnings.append("Promoter pledge is %.1f%% of the promoter holding." % float(hold["pledged_pct"]))

    # ---- FII/DII context
    flows = None
    if "fiidii" in got:
        try:
            flows = parse_fiidii(got["fiidii"])
        except (ValueError, UnicodeDecodeError) as exc:
            errs["fiidii"] = str(exc)
    sources.append({"name": "NSE FII/DII flows", "ok": flows is not None, "error": errs.get("fiidii")})

    any_ok = any(s.get("ok") for s in sources) or D is not None
    if not any_ok:
        return {"available": False, "symbol": sym, "name": name, "score": None, "label": "Unavailable",
                "reason": "Could not reach NSE or the news feeds (%s)." % "; ".join(
                    "%s: %s" % (k, v) for k, v in sorted(errs.items())),
                "broker_calls": [], "consensus": cons, "holdings_change": hold, "deals": [],
                "deals_coverage": deals_coverage, "insider": [], "sast": [], "fii_dii_market": None,
                "reasons": [], "notes": notes, "sources": sources, "as_of": now_ist.isoformat()}

    wsum = sum(WEIGHTS[k] for k in comps)
    if comps:
        x = sum(WEIGHTS[k] * comps[k] for k in comps) / wsum
        score = int(round(50 + 50 * x))
    else:
        score = 50
    label = label_for(score, len(comps))
    components = {k: {"value": round(comps[k], 3) if k in comps else None, "weight": WEIGHTS[k],
                      "used": k in comps} for k in WEIGHTS}
    names = {"broker_calls": "broker calls", "deals": "bulk/block deals", "insider": "insider / SAST trades",
             "holdings": "shareholding change"}
    coverage = {"components": len(comps), "of": 4, "used": [names[k] for k in WEIGHTS if k in comps],
                "text": "%d of 4 sources have something to say (%s)" % (
                    len(comps), ", ".join(names[k] for k in WEIGHTS if k in comps) or "none")}
    if flows:
        reasons.append(flows["text"])
    return {
        "available": True, "symbol": sym, "name": name, "score": score, "label": label,
        "broker_calls": broker_calls[:20], "consensus": cons,
        "holdings_change": hold,
        "deals": [{k: v for k, v in r.items() if not k.startswith("_")} for r in deals[:20]],
        "deals_coverage": deals_coverage,
        "insider": pit_rows[:20], "insider_note": PIT_NOTE, "insider_window_days": INSIDER_WINDOW_D,
        "sast": sast_rows[:20],
        "fii_dii_market": flows,
        "components": components, "coverage": coverage,
        "reasons": [r for r in reasons if r], "warnings": warnings, "notes": notes, "sources": sources,
        "last_price": last_price, "method": ("50 + 50 x (0.35 broker calls + 0.15 deals + 0.25 insider/SAST + "
                                             "0.25 shareholding change) over the parts with data (method doc §4.5)"),
        "evidence_note": ("A report of what institutions and insiders did, not a forecast: it never changes the "
                          "probabilities."),
        "as_of": now_ist.isoformat(),
    }
