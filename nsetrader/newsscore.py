"""News for one NSE stock: headlines + NSE filings, lexicon sentiment, stories, events (DESIGN.md §10.2).

    news(symbol, *, days=30, now=None, horizon="1w", results=None) -> dict

The method is docs/research/stock-analysis-method.md §3 (validated there on 216 hand-labelled headlines:
83.3% on the held-out split, no opposite-sign error; the labelled set is in
tests/fixtures/stock/news-labels.json and tests/test_newsscore.py re-checks it):

  1. Sources (cached through nsetrader.net): ONE news source, The Economic Times (nsetrader.newsfeed:
     the site-restricted Google News RSS '"<Company Name>" OR "<alias>" site:economictimes.indiatimes.com
     when:<days>d', 30 min, plus ET's section feeds, 15 min, shared by every symbol; only ET hosts kept),
     and the company's own NSE corporate announcements for the last `days` (NSE cookie session), shown as
     "NSE filing" (official disclosures, not news; counted apart from the headlines). Upcoming results /
     board meetings come from nsetrader.data.corporate_events(). Headlines are kept only when they name
     the company (full name, NSE code, a common alias such as RIL, guarded so "Tech Mahindra" or "Reliance
     Power" do not count for M&M or RELIANCE). Quote, chart, tag and SEO template pages are dropped.
     Before 2026-12-01 the headlines came from a multi-outlet Google News search; the same story arrived
     from many sites, which is why the single source replaced it (docs/design/news.md).
  2. A headline is scored by an explainable lexicon (score_headline: phrases first, then single terms,
     negation, concessive clauses, hedges, one-offs, questions, a broker-call hook from
     nsetrader.bigmoney.extract_calls), clipped to [-4, +4]. Every hit is returned with its weight and
     reason, so the UI can show why.
  3. NSE filings are scored by category first (filing_score): procedural filings (newspaper copies,
     investor-meet schedules, ESOP-trust transfers, RTA address...) are listed but carry no weight;
     results filings take their sentiment from the filed numbers (revenue and profit YoY from the
     fundamentals pillar, passed as `results=`), never from the letter's wording; orders, ratings,
     management exits, exchange queries, distress, dividends, buybacks, bonus and splits follow §3.4.
  4. Same story, many outlets: greedy single-link clustering per company within 48 hours on content
     words (company words masked), similarity max(Jaccard, 0.75 x overlap / smaller set) >= 0.42.
     A story scores the median of its members.
  5. Pillar: weight per story = recency (half-life 72 h for 1 day / 1 week, 5 days for 2 weeks, 10 days
     for 1 month, 21 days for 3 months; stories older than 4 half-lives are listed, not scored)
     x source (0.5 for aggregators / SEO sites) x breadth (1 + 0.25 log2(outlets), at most 1.5)
     x 0.3 when every member only narrates the price move. S = sum(w s) / (sum(w) + 2) and the
     news score = 50 + 12.5 S (0-100, 50 = neutral; thin news shrinks to 50). With one source every ET
     headline has the same outlet ("The Economic Times"; ET Auto, ET Retail... are its sections), so
     breadth is 1 and the aggregator weight never applies: several ET articles on one story still merge
     into one story and count once.
  6. Gemini (nsetrader.gemini, when GEMINI_API_KEY is set): each ET headline also gets Gemini's reading
     ("gemini": sentiment -1..1, label, relevance, reason) next to the lexicon score. The 0-100 pillar
     stays on the validated lexicon, so it is deterministic and the same with or without a key; Gemini is
     shown, never blended (block "pillar_engine": "lexicon", "engine": the per-item reader).

News never changes a probability (DESIGN §10.1): the score feeds the verdict beside the odds. Headlines
are leads, not facts: every item links to its source.

This module also holds the feed code shared with .claude/skills/trader-news/news.py (parse_rss,
parse_nse, tag, keep_relevant, dedupe, the URLs and the event KEYWORDS), so the hosted app, which does
not ship .claude/, has it too.
"""

import datetime as _dt
import email.utils
import hashlib
import html
import json
import math
import re
import statistics
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from nsetrader import data, market, net, newsfeed, symbols

__all__ = ["news", "score_headline", "filing_score", "cluster_items", "pillar", "company_matcher",
           "parse_rss", "parse_nse", "tag", "keep_relevant", "dedupe", "google_url", "nse_url",
           "company_name", "NewsError", "KEYWORDS", "QUOTE_PAGE", "EVIDENCE_NOTE"]

IST = market.IST
UTC = _dt.timezone.utc

# ====================================================================== feeds (shared with trader-news)

GOOGLE = "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en"
NSE_ANN = net.NSE_API + "corporate-announcements?index=equities&symbol=%s&from_date=%s&to_date=%s"
NSE_SOURCE = "NSE"

# NSE announcement categories ("desc") and texts that matter before a day trade.
IMPORTANT_NSE = re.compile(
    r"outcome of board meeting|financial results?|board meeting intimation|\bdividend|credit rating|"
    r"acquisition|amalgamation|merger|demerger|scheme of arrangement|change in (?:management|director)|"
    r"cessation|resignation|insolvency|bankruptcy|\bdefault|fraud|clarification|spurt in volume|"
    r"price movement|buy ?back|\bbonus|\bsplit|award of order|receipt of order|bagging|letter of award|"
    r"order win|bulk deal|block deal|suspension|delisting|penalty|show cause|search and seizure", re.I)

# (tag, case-insensitive pattern, case-sensitive pattern for acronyms)
KEYWORDS = [
    ("results", r"\bresults?\b|\bearnings\b|\bnet profit\b|\bprofit (?:rises|falls|jumps|drops|up|down)\b|"
                r"\brevenue\b|\bEBITDA\b|\bguidance\b|\bmargins?\b", r"\bQ[1-4]\s?FY\s?\d{2}\b|\bQ[1-4]\b|\bPAT\b|\bEPS\b"),
    ("dividend", r"\bdividends?\b|\brecord date\b", None),
    ("board meeting", r"\bboard meeting\b|\boutcome of board\b|\bboard of directors\b", None),
    ("order win", r"\b(?:bags?|bagged|bagging|wins?|won|secures?|secured|receives?|received|bags)\s+(?:\S+\s+){0,5}"
                  r"(?:orders?|contracts?)\b|\border (?:win|inflow|book)\b|\baward of (?:order|contract)\b|"
                  r"\breceipt of order\b|\bletter of award\b", r"\bLoA\b"),
    ("deal", r"\bacqui(?:re|res|red|ring|sition)\b|\bmergers?\b|\bamalgamation\b|\bdemerger\b|"
             r"\bscheme of arrangement\b|\bbuyout\b|\btakeover\b|\bjoint venture\b|\bstake (?:sale|buy|purchase)\b",
     r"\bJV\b"),
    ("regulatory", r"\bshow[- ]cause\b|\bpenalty\b|\btax demand\b|\bregulator|\bapprovals?\b|\blicen[cs]e\b|"
                   r"\bSEBI order\b", r"\bSEBI\b|\bRBI\b|\bCCI\b|\bIRDAI\b|\bTRAI\b|\bDGCA\b|\bUSFDA\b|\bFDA\b|\bGST\b"),
    ("block/bulk deal", r"\bblock deals?\b|\bbulk deals?\b|\blarge deals?\b|\bblock trades?\b", None),
    ("rating", r"\bcredit rating\b|\bratings?\b", r"\bCRISIL\b|\bICRA\b|\bCARE\b|\bMoody'?s\b|\bFitch\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|\bprice target\b|\btarget price\b|\boutperform\b|"
                r"\bunderperform\b|\boverweight\b|\bunderweight\b|\bbrokerages?\b|\bstock forecast\b", None),
    ("legal", r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|\braids?\b|\bcourt\b|\btribunal\b|\barbitration\b",
     r"\bNCLT\b|\bNCLAT\b|\bED\b|\bCBI\b"),
    ("people", r"\bresign|\bsteps down\b|\bappoint|\bcessation\b|\bchange in management\b|\bchairman\b",
     r"\bCEO\b|\bMD\b|\bCFO\b|\bKMP\b"),
    ("capital", r"\bbuy ?backs?\b|\bbonus\b|\bstock split\b|\brights issue\b|\boffer for sale\b|\bpreferential\b|"
                r"\bfund ?rais|\bdebentures?\b", r"\bQIP\b|\bOFS\b|\bNCDs?\b"),
    ("risk", r"\bdefault\b|\binsolvency\b|\bbankrupt|\bfraud\b|\bpledge|\bdelist|\bhack|\bbreach\b|\boutage\b|"
             r"\bfire\b|\bshutdown\b|\brecall\b", None),
    ("halt", r"\bsuspen(?:d|ded|sion)\b|\btrading halt|\bhalted\b|\bupper circuit\b|\blower circuit\b|"
             r"\bspurt in volume\b|\bprice movement\b", None),
    ("macro", r"\brepo rate\b|\binflation\b|\bunion budget\b|\bcrude\b|\brupee\b|\bnifty\b|\bsensex\b|"
              r"\btariffs?\b|\bmonsoon\b", r"\bRBI policy\b|\bMPC\b|\bCPI\b|\bWPI\b|\bGDP\b|\bFIIs?\b|\bFPIs?\b|\bFed\b"),
]
_KW = [(label, re.compile(ci, re.I), re.compile(cs) if cs else None) for label, ci, cs in KEYWORDS]

# Google News search also returns quote, chart and option-chain pages: not news.
QUOTE_PAGE = re.compile(
    r"share price today|stock price today|stock price live|share price live|share price\s*-\s*live|"
    r"stock price, news, quote|live nse/bse|nse/bse charts|option chain|futures price|\bshare price\s*$|"
    r"news by .+ on tradingview|stock price & chart|interactive stock chart|stock chart\s*[-–|]\s*yahoo|"
    r"\([A-Z0-9&\-]+\.(?:NS|BO)\)\s+(?:stock\s+|share\s+)?(?:price|quote|historical|chart|options|profile|"
    r"key statistics|financials|summary)\b.*[-–|]\s*yahoo", re.I)
NAME_SUFFIX = re.compile(r"[\s,]+(?:Ltd\.?|Limited|Ltd)\s*$", re.I)


class NewsError(Exception):
    pass


def to_ist(dt):
    """Aware datetime -> aware IST datetime (a naive one is taken as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(IST)


def parse_time(value):
    """RFC 822 (RSS) or ISO 8601 -> aware UTC datetime, or None. No offset in ISO text means IST."""
    value = (value or "").strip()
    if not value:
        return None
    d = None
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=IST)
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.astimezone(UTC)


def parse_nse_time(value):
    """NSE "19-Nov-2026 18:35:25" (IST) -> aware UTC datetime, or None."""
    value = (value or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return _dt.datetime.strptime(value, fmt).replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            continue
    return None


def company_name(sym, given=None):
    """A searchable company name: "Tata Consultancy Services Ltd." -> "Tata Consultancy Services"."""
    name = given
    if not name:
        info = symbols.info(sym)
        name = (info or {}).get("name")
    if not name:
        return None
    return NAME_SUFFIX.sub("", name).strip() or None


def google_query(name, code, hours):
    days = max(1, int(math.ceil(float(hours) / 24.0)))
    term = '"%s"' % name if name else code
    return '%s NSE when:%dd' % (term, days)


def google_url(name, code, hours):
    return GOOGLE % urllib.parse.quote_plus(google_query(name, code, hours))


def nse_url(code, now, hours):
    first = (to_ist(now) - _dt.timedelta(hours=hours)).date()
    last = to_ist(now).date()
    return NSE_ANN % (urllib.parse.quote(code, safe="-"), first.strftime("%d-%m-%Y"), last.strftime("%d-%m-%Y"))


def _local(tag_name):
    return tag_name.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def _plain(text):
    """HTML in an RSS description -> plain text."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def parse_rss(payload, ticker, source="Google News"):
    """Google News or Yahoo Finance RSS -> items. Google titles end in " - Publisher": split off."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise NewsError("RSS for %s is not valid XML: %s" % (ticker, exc))
    out = []
    for it in root.iter("item"):
        title = _text(it, "title")
        link = _text(it, "link")
        guid = _text(it, "guid") or link
        publisher = _text(it, "source")
        if publisher and title.endswith(" - " + publisher):
            title = title[:-len(publisher) - 3].rstrip()
        out.append({"id": "rss:" + guid, "source": source, "kind": "headline", "ticker": ticker,
                    "title": title, "summary": _plain(_text(it, "description")), "publisher": publisher or None,
                    "link": link, "time": parse_time(_text(it, "pubDate"))})
    return out


_INFORMED = re.compile(r"^.{0,120}? has (?:informed|submitted to) the Exchange(?:,)?\s*(?:about|regarding|that|,)?\s*",
                       re.I)


def parse_nse(payload, ticker):
    """NSE corporate-announcements JSON -> items."""
    try:
        rows = json.loads(payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload)
    except (ValueError, UnicodeDecodeError) as exc:
        raise NewsError("NSE announcements for %s are not JSON (%s)" % (ticker, exc))
    if isinstance(rows, dict):
        rows = rows.get("data") or []
    if not isinstance(rows, list):
        raise NewsError("NSE announcements for %s have an unexpected shape" % ticker)
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        desc = (r.get("desc") or "Announcement").strip()
        text = re.sub(r"\s+", " ", (r.get("attchmntText") or "").strip())
        short = _INFORMED.sub("", text).strip().rstrip(".")
        short = short[:1].upper() + short[1:] if short else ""
        if not short or short.lower() == desc.lower():
            title = desc
        elif short.lower().startswith(desc.lower()):
            title = short
        else:
            title = "%s: %s" % (desc, short)
        if len(title) > 220:
            title = title[:217].rstrip() + "..."
        hay = "%s %s" % (desc, text)
        out.append({"id": "nse:%s" % (r.get("seq_id") or r.get("an_dt") or title), "source": NSE_SOURCE,
                    "kind": "filing", "form": desc, "ticker": ticker, "title": title, "summary": text,
                    "company": r.get("sm_name"), "important": bool(IMPORTANT_NSE.search(hay)),
                    "link": r.get("attchmntFile") or "", "time": parse_nse_time(r.get("an_dt") or r.get("sort_date"))})
    return out


def mention_patterns(watch):
    """How a headline names each symbol: its NSE code, NSE:<CODE>, <CODE>.NS, or the company name."""
    pats = {}
    for sym, name in watch.items():
        code = symbols.nse_code(sym)
        c = re.escape(code)
        alts = [r"\(%s\)" % c, r"\bNSEI?\s*:\s*%s(?![A-Z0-9&-])" % c, r"(?<![A-Z0-9&-])%s\.NS\b" % c]
        if len(code) >= 3:
            alts.append(r"(?<![A-Za-z0-9&-])%s(?![A-Za-z0-9&-])" % c)
        short = company_name(sym, name)
        if short and len(short) >= 4:
            alts.append(r"(?i:\b%s\b)" % re.escape(short).replace(r"\ ", r"[\s-]+"))
        pats[sym] = re.compile("|".join(alts))
    return pats


def tag(items, watch):
    """Which of your symbols each item touches, and why it matters."""
    pats = mention_patterns(watch)
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        if it["kind"] == "filing":
            hay = "%s %s" % (it.get("form") or "", hay)
        touches = {it["ticker"]} if it["ticker"] in watch else set()
        # mentions already found by a stricter matcher (newsfeed.company_news) are kept
        it["mentions"] = sorted({t for t, rx in pats.items() if rx.search(hay)} | set(it.get("mentions") or []))
        touches.update(it["mentions"])
        it["touches"] = sorted(touches)
        it["tags"] = event_tags(hay)
    return items


def event_tags(text):
    """trader-news' event tags (results, dividend, board meeting, order win, deal, ...) for a text."""
    tags = []
    for label, ci, cs in _KW:
        if ci.search(text) or (cs is not None and cs.search(text)):
            tags.append(label)
    return tags


def keep_relevant(items, notes=None):
    """Drop Google News / ET quote pages, and search results that never name their company."""
    notes = [] if notes is None else notes
    out, quote_pages, off_topic = [], 0, 0
    for it in items:
        if it["kind"] == "headline" and it["source"] in ("Google News", newsfeed.ET_SOURCE):
            if QUOTE_PAGE.search(it["title"]):
                quote_pages += 1
                continue
            if it["ticker"] not in it.get("mentions", []):
                off_topic += 1
                continue
        out.append(it)
    if quote_pages:
        notes.append("skipped %d quote or chart page(s)" % quote_pages)
    if off_topic:
        notes.append("skipped %d search result(s) that do not name the company" % off_topic)
    return out


def dedupe(items):
    """One item per story: same id, or same link, or same title the same day."""
    seen, out = {}, []
    for it in items:
        keys = [it["id"], it["link"],
                "%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(),
                           to_ist(it["time"]).date() if it["time"] else "")]
        hit = next((seen[k] for k in keys if k and k in seen), None)
        if hit is not None:
            touches = hit.setdefault("touches", [])
            for t in it.get("touches", []):
                if t not in touches:
                    touches.append(t)
            touches.sort()
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


# ====================================================================== naming the company

# Nicknames the market uses for a few large companies (matched with the guards below).
ALIASES = {
    "RELIANCE": ["RIL", "Reliance"], "BHARTIARTL": ["Airtel"], "ETERNAL": ["Zomato"], "HINDUNILVR": ["HUL"],
    "SBIN": ["SBI"], "LICI": ["LIC"], "LT": ["L&T", "Larsen"], "M&M": ["Mahindra"], "MARUTI": ["Maruti"],
    "TMPV": ["Tata Motors"], "TMCV": ["Tata Motors"], "KOTAKBANK": ["Kotak Bank"], "ICICIBANK": ["ICICI"],
    "BAJFINANCE": ["Bajaj Fin"], "ADANIENT": ["Adani Ent"], "ULTRACEMCO": ["UltraTech"],
    "SUNPHARMA": ["Sun Pharma"], "HCLTECH": ["HCL Tech"], "POWERGRID": ["Power Grid"], "DRREDDY": ["Dr Reddy"],
    "COALINDIA": ["Coal India"], "HEROMOTOCO": ["Hero Moto"], "EICHERMOT": ["Eicher"], "APOLLOHOSP": ["Apollo Hospitals"],
}
# Words that may follow a short alias ("Reliance shares", "SBI Q2 results"): anything else that is
# capitalised ("Reliance Power", "SBI Life") is another company.
_FOLLOW = set("""share shares stock stocks scrip price prices target targets tp q1 q2 q3 q4 fy25 fy26 fy27 fy28
results result earnings profit profits pat revenue revenues ebitda margin margins ltd limited plc inc group m-cap mcap
rating ratings ipo board order orders dividend dividends buyback bonus split ceo cfo md chairman management deal deals
stake shareholders investors outlook valuation rally rallies jumps jump surges surge soars soar gains gain rises rise
climbs climb falls fall drops drop slips slip slides slide plunges plunge tumbles tumble sinks sink crashes crash hits
hit sees see gets get wins win bags bag posts post reports report signs sign shed sheds tanks tank zooms zoom extends
extend hikes hike cuts cut raises raise up down vs versus and or to in on at as after amid ahead for from with is
are was were has have will may could can q2fy27 q1fy27 q3fy27 q4fy27 says said shareholding promoter promoters
promoters' block bulk market mkt cap analysts analyst brokerage brokerages buy sell hold accumulate""".split())
_GENERIC_FIRST = set("""india indian national state general united global asian bharat hindustan premier super star sun max
bank power capital gujarat punjab kerala bombay delhi mumbai bengal orient eastern western southern northern shree sri
shri new first prime royal golden jai om life great supreme standard central metro prakash ganesh krishna lakshmi laxmi
hind tata bajaj adani hdfc icici kotak aditya birla jsw godrej larsen hero mahindra reliance jindal shriram muthoot
vedanta one the""".split())
_ACRONYM_SKIP = {"of", "and", "&", "the", "(india)", "india"}
_OTHERS_LOCK = threading.Lock()
_OTHERS = {"names": None}


def _words(s):
    return re.findall(r"[a-z0-9]+", (s or "").lower().replace("&", " and "))


def _listed_names():
    """[(nse code, short name words)] for every EQ company (offline list, loaded once)."""
    with _OTHERS_LOCK:
        if _OTHERS["names"] is None:
            out = []
            try:
                for r in symbols.universe("all"):
                    nm = NAME_SUFFIX.sub("", r.get("name") or "").strip()
                    if nm:
                        out.append((symbols.nse_code(r["symbol"]), _words(nm)))
            except Exception:
                out = []
            _OTHERS["names"] = out
        return _OTHERS["names"]


def _contains(seq, sub):
    n = len(sub)
    return any(seq[i:i + n] == sub for i in range(len(seq) - n + 1)) if n else False


class company_matcher(object):
    """Does a text name this company? matcher(text) -> bool; matcher.find(text) -> [(start, end, form)].

    Forms: the full short name (and "&" <-> "and"), "(CODE)", "NSE: CODE", "CODE.NS", the bare code, a few
    market nicknames (ALIASES), acronyms of the name (RIL, HUL, SBI, BEL, L&T) and a unique first word
    (Dixon, Sula). Every form is rejected when it is part of another listed company's name
    ("Tech Mahindra", "Mahindra & Mahindra Financial Services"); short forms also need the next word to
    be a stock word, lower case, a number or punctuation ("Reliance shares" yes, "Reliance Power" no)."""

    def __init__(self, sym, name=None):
        self.symbol = symbols.normalize(sym)
        self.code = symbols.nse_code(self.symbol)
        self.name = company_name(self.symbol, name) or self.code
        base = re.sub(r"\s*\((?:india|i)\)\s*", " ", self.name, flags=re.I).strip()
        self.own_words = _words(self.name)
        full = {self.name, base}
        for f in list(full):
            if "&" in f:
                full.add(f.replace("&", "and"))
            if re.search(r"\band\b", f):
                full.add(re.sub(r"\band\b", "&", f))
        self.full = sorted((f for f in full if len(f) >= 4), key=len, reverse=True)
        short = set()
        c = self.code
        short.add(c)
        if re.fullmatch(r"[A-Z]{4,}", c):
            short.add(c.title())
        for a in ALIASES.get(c, []):
            short.add(a)
        words = [w for w in re.split(r"\s+", base) if w]
        caps = [w for w in words if w.lower() not in _ACRONYM_SKIP and w[:1].isalpha()]
        acronyms = set()
        if len(caps) >= 2:
            ac = "".join(w[0].upper() for w in caps)
            if "&" in base and len(caps) == 2:
                acronyms.add("%s&%s" % (caps[0][0].upper(), caps[1][0].upper()))
            for cand in (ac, ac + "L"):
                if 3 <= len(cand) <= 5:
                    acronyms.add(cand)
            with_india = "".join(w[0].upper() for w in words if w.lower() not in ("of", "and", "&", "the")
                                 and w[:1].isalpha())
            if 3 <= len(with_india) <= 5:
                acronyms.add(with_india)
        if len(words) >= 2:
            first = words[0]
            low = first.lower()
            if len(first) >= 4 and low not in _GENERIC_FIRST and first[:1].isupper():
                same = [n for code, n in _listed_names() if n and n[0] == low and code != c]
                if not same:
                    short.add(first)
        # an acronym that is another company's NSE code, or the first word of another listed name
        # ("HBL Engineering"), belongs to that company; the market nicknames in ALIASES are kept
        other_codes = {code for code, _ in _listed_names() if code != c}
        other_first = {n[0] for code, n in _listed_names() if code != c and n}
        for a in acronyms:
            if a.upper() not in other_codes and _words(a)[:1] != [] and "".join(_words(a)) not in other_first \
                    and a.lower() not in other_first:
                short.add(a)
        self.short = sorted((s for s in short if s and (s == c or s.upper() not in other_codes
                                                         or s in ALIASES.get(c, []))), key=len, reverse=True)
        own = set(self.own_words) | {w for s in self.short for w in _words(s)}
        self.others = [(code, n) for code, n in _listed_names() if code != c and own & set(n)]
        alts = []
        for f in self.full:
            alts.append((r"(?i:(?<![A-Za-z0-9])%s(?![A-Za-z0-9]))" % re.escape(f).replace(r"\ ", r"[\s-]+"), "full"))
        cc = re.escape(c)
        alts += [(r"\(%s(?:\.NS)?\)" % cc, "code"), (r"\bNSEI?\s*:\s*%s(?![A-Za-z0-9&-])" % cc, "code"),
                 (r"(?<![A-Za-z0-9&-])%s\.NS\b" % cc, "code")]
        for s in self.short:
            if s == c and len(c) < 3:
                continue
            alts.append((r"(?<![A-Za-z0-9&-])%s(?![A-Za-z0-9&-])" % re.escape(s), "short"))
        self._rx = [(re.compile(p), kind) for p, kind in alts]

    def _other_company(self, text, a, b):
        """True when text[a:b] is part of another listed company's name in this text."""
        before = _words(text[max(0, a - 40):a])[-2:]
        match = _words(text[a:b])
        after = _words(text[b:b + 60])[:3]
        for _, n in self.others:
            for k in range(1, len(after) + 1):
                seq = match + after[:k]
                if len(n) >= len(seq) and n[:len(seq)] == seq and not (self.own_words[:len(seq)] == seq):
                    return True
            if before:
                seq = before[-1:] + match
                if _contains(n, seq) and not _contains(self.own_words, seq):
                    return True
        return False

    def _follow_ok(self, text, b):
        rest = text[b:]
        if not rest.strip():
            return True
        if re.match(r"\s*[:;,.!?)\]|'’\"\-–—/]", rest):
            return True
        m = re.match(r"\s+([A-Za-z0-9][A-Za-z0-9&\-.']*)", rest)
        if not m:
            return True
        w = m.group(1)
        if w[0].islower() or w[0].isdigit():
            return True
        low = w.lower().rstrip(".")
        if low in _FOLLOW or low.rstrip("'s") in _FOLLOW:
            return True
        if len(low) >= 3 and any(ow.startswith(low) for ow in self.own_words):
            return True
        return False

    def find(self, text):
        out = []
        for rx, kind in self._rx:
            for m in rx.finditer(text or ""):
                a, b = m.span()
                if kind == "short" and not self._follow_ok(text, b):
                    continue
                if kind != "code" and self._other_company(text, a, b):
                    continue
                out.append((a, b, m.group(0)))
        return out

    def __call__(self, text):
        return bool(self.find(text))

    def mask_words(self):
        """Lower-case words to mask when clustering or scoring (the company's own name)."""
        return set(self.own_words) | {w for s in self.short for w in _words(s)}


# ====================================================================== scoring one headline
# Port of the research scorer (/tmp/sa/newsent.py, method doc §3.2-3.3). Patterns are regex on lower-cased
# text; within the list, a matched span is not re-used.

PHRASES = [
    # dev-round additions (2026-11-24, from dev errors only)
    (r"(?:nse|bse|exchange|shareholders?'?|members?'?) (?:in-principle )?approval", 0, "procedural approval"),
    (r"recover\w* (?:\S+\s+){0,5}from (?:\S+\s+){0,4}lows?", 2, "recovery from low"),
    (r"(?:shares?|stock|scrip)\s+(?:\S+\s+){0,1}(?:falls?|drops?|declines?|slips?|tumbles?|plunges?|crash(?:es)?|sinks?|fell|dropped|slumped|tanks?|close[sd]? lower|trades? lower|ends? lower)", -1.5, "stock fell"),
    (r"(?:shares?|stock|scrip)\s+(?:\S+\s+){0,1}(?:rises?|jumps?|gains?|surges?|rall(?:y|ies)|soars?|climbs?|spurts?|advances?|rose|jumped|gained|surged|close[sd]? higher|trades? higher|ends? higher)", 1.5, "stock rose"),
    (r"\d+(?:\.\d+)?\s?%\s+lower", -2, "price down"),
    (r"\d+(?:\.\d+)?\s?%\s+higher", 2, "price up"),
    (r"(?:down|up|fell|rose|lower|higher|gained|lost)\s+\d+(?:\.\d+)?\s?%\s+(?:ytd|year[- ]to[- ]date|in (?:one|a|1) year|this year|from (?:its )?(?:52[- ]week |record |all[- ]time )?(?:high|low|peak))", 0, "context move (old news)"),
    (r"(?:revenue|sales|topline|income)\s+(?:\S+\s+){0,2}(?:jumps?|surges?|soars?|rises?|grows?|climbs?|up|increases?|zooms?|doubles?)", 1, "revenue up"),
    (r"(?:revenue|sales|topline|income)\s+(?:\S+\s+){0,2}(?:falls?|drops?|declines?|plunges?|slumps?|dips?|down|decreases?|shrinks?)", -1, "revenue down"),
    (r"resumes? (?:operations|production|supplies|work)|restarts? (?:production|operations)", 1, "operations resumed"),
    (r"(?:holdings?|stake)\s+(?:\S+\s+){0,1}(?:surpass\w*|cross\w*|above|exceed\w*)\s+\d+(?:\.\d+)?\s?%", 1.5, "holder crossed threshold"),
    (r"cross(?:es|ed|ing)? (?:\S+\s+){0,5}high", 1.5, "crossed a high"),
    (r"signs? (?:an? )?(?:mou|pact|agreement)|\bmou\b|\bpact\b|strategic partnership", 1, "agreement"),
    (r"overtakes?|overtook", 1, "overtakes"),
    # results
    (r"loss (?:narrows|narrowed|reduc\w*|shrinks)", 1.5, "loss narrowed"),
    (r"(?:profit|pat|earnings|ebitda) (?:turnaround|turns positive)|turns? profitable|profit turnaround|returns? to profit", 2, "turnaround"),
    (r"loss widens|widening loss|deeper into (?:the )?red|swings? to (?:a )?loss|net loss", -2, "loss"),
    (r"record (?:profit|revenue|sales|quarter|high|order)", 2, "record"),
    (r"(?:profit|pat|earnings|ebitda|margins?)\s+(?:\S+\s+){0,2}(?:jumps?|surges?|soars?|rises?|grows?|climbs?|up|increases?|zooms?|doubles?|beats?)", 2, "results up"),
    (r"(?:profit|pat|earnings|ebitda|margins?)\s+(?:\S+\s+){0,2}(?:falls?|drops?|declines?|plunges?|slumps?|dips?|down|decreases?|shrinks?|misses?|halves?|tanks?)", -2, "results down"),
    (r"beats? (?:estimates|expectations|street)", 2, "beat"),
    (r"miss(?:es)? (?:estimates|expectations|street)|below (?:estimates|expectations)", -2, "miss"),
    (r"(?:raises?|ups|hikes?|upgrades?) (?:its |fy\d\d )?(?:guidance|outlook|forecast)", 2, "guidance up"),
    (r"(?:cuts?|lowers?|slashes?|trims?) (?:its |fy\d\d )?(?:guidance|outlook|forecast)", -2, "guidance cut"),
    (r"margin pressure|margins? (?:face|under) pressure", -1, "margin pressure"),
    # analysts / brokers
    (r"(?:raises?|hikes?|ups) (?:the |its )?(?:price )?target|target (?:price )?(?:raised|hiked)", 2, "target raised"),
    (r"(?:cuts?|lowers?|slashes?|trims?) (?:the |its )?(?:price )?target|target (?:price )?(?:cut|lowered|slashed)", -2, "target cut"),
    (r"initiates?\s+(?:coverage\s+)?(?:with\s+)?(?:an?\s+)?['\"]?(?:buy|outperform|overweight|add|accumulate)", 2, "initiate buy"),
    (r"\b(?:buy|outperform|overweight|accumulate|add) (?:rating|call|recommendation)|rated (?:a )?buy|maintains? buy|retains? buy|reiterates? buy|\bbuy\b[^,;:]{0,40}\btarget\b", 2, "buy call"),
    (r"\b(?:sell|underperform|underweight|reduce) (?:rating|call|recommendation)|rated (?:a )?sell|\bis rated sell\b", -2, "sell call"),
    (r"\bupgrades?\b|\bupgraded\b", 2, "upgrade"),
    (r"\bdowngrades?\b|\bdowngraded\b", -2, "downgrade"),
    (r"\d+(?:\.\d+)?%\s+upside|upside (?:potential|of)", 1.5, "upside"),
    (r"\d+(?:\.\d+)?%\s+downside|downside risk", -1.5, "downside"),
    (r"overvalued", -1.5, "overvalued"),
    (r"undervalued|looks? (?:discounted|cheap)", 1.5, "undervalued"),
    # orders, approvals, business
    (r"\b(?:bags?|bagged|wins?|won|secures?|secured|receives?|received|bags)\b(?:\s+\S+){0,6}?\s+(?:orders?|contracts?|deals?|mandates?)\b|order (?:win|inflow)s?|letter of (?:award|intent)|\bloi\b|\bloa\b", 2, "order win"),
    (r"order (?:book|backlog) (?:hits|rises|grows|swells|at record)|order backlog", 1, "order book"),
    (r"(?:usfda|fda|dcgi|cdsco|rbi|sebi|cci|government|cabinet)\s+(?:\S+\s+){0,2}(?:nod|approval|approves|clears)|(?:gets?|wins?|receives?|secures?) (?:\S+\s+){0,2}(?:nod|approval|clearance)", 2, "approval"),
    (r"warning letter|import alert|form 483|\boai\b|halt production|halts? production|production halt|plant shut", -2, "regulatory hit"),
    (r"show[- ]cause|sebi (?:notice|order|ban|probe)|\bpenalty\b|\bfined?\b|gst (?:demand|notice)|tax (?:demand|notice)|income tax raid|\braids?\b|business disincentive", -2, "regulatory action"),
    (r"\bfraud\b|\bdefault(?:s|ed)?\b|insolvency|bankruptcy|\bnclt\b|forensic audit|auditor resign\w*", -2.5, "distress"),
    (r"(?:ceo|cfo|md|chairman|auditor|founder)\s+(?:\S+\s+){0,3}(?:resigns?|quits?|steps down|exits?)|resignation of (?:the )?(?:ceo|cfo|md|auditor)", -1.5, "key exit"),
    (r"rating (?:reaffirmed|affirmed|retained)|reaffirms? rating", 0, "rating affirmed"),
    (r"(?:credit )?rating (?:upgrade|raised)|upgrades? (?:its )?(?:credit )?rating", 2, "credit upgrade"),
    (r"(?:credit )?rating (?:downgrade|cut)|downgrades? (?:its )?(?:credit )?rating|outlook (?:to )?negative", -2, "credit downgrade"),
    # ownership / capital
    (r"promoters?(?: group)?\s+(?:\S+\s+){0,2}(?:buys?|bought|acquires?|raises? stake|increases? stake|hikes? stake|purchase)", 2, "promoter buying"),
    (r"promoters?(?: group)?\s+(?:\S+\s+){0,3}(?:sells?|sold|offloads?|trims?|cuts? stake|pares?|dilutes?)|stake sale by promoter|offer for sale|\bofs\b", -1.5, "promoter selling"),
    (r"pledge(?:d)? (?:shares )?(?:released|revoked|reduced)|release of pledge|revokes? pledge", 1.5, "pledge released"),
    (r"pledge(?:s|d)?\b|encumb(?:ered|rance)", -1.5, "pledge"),
    (r"(?:cfo|ceo|director|insider|kmp)\s+(?:\S+\s+){0,3}(?:buys?|acquires?|bought)", 1, "insider buying"),
    (r"(?:offloads?|dumps?|sells?|sold) (?:\S+\s+){0,3}(?:shares|stake)", -1, "stake sold"),
    (r"buy ?back", 1.5, "buyback"),
    (r"bonus (?:issue|shares)|stock split", 1, "bonus/split"),
    (r"(?:special |interim |final )?dividend", 0.5, "dividend"),
    (r"\bqip\b|rights issue|preferential (?:issue|allotment)|share sale|fund ?rais\w*|warrants?", 0, "capital raise"),
    (r"inflows? (?:likely|expected)|msci (?:inclusion|rejig)|index inclusion", 1, "index flows"),
    (r"(?:fiis?|fpis?|mutual funds?|dii|lic)\s+(?:\S+\s+){0,2}(?:raise|increase|hike|buy|add)", 1.5, "institutions buying"),
    (r"(?:fiis?|fpis?|mutual funds?|dii|lic)\s+(?:\S+\s+){0,2}(?:cut|reduce|trim|sell|exit)", -1.5, "institutions selling"),
    # price action (facts)
    (r"(?:hits?|at|to|touches?|fresh|new) (?:a )?(?:fresh |new )?(?:52[- ]week|one[- ]year|1[- ]year|all[- ]time|record|multi[- ]year|\d+[- ]month) high", 2, "new high"),
    (r"(?:hits?|at|to|touches?|fresh|new) (?:a )?(?:fresh |new )?(?:52[- ]week|one[- ]year|1[- ]year|all[- ]time|record|multi[- ]year|\d+[- ]month) lows?|52[- ]week lows?", -2, "new low"),
    (r"upper circuit", 2, "upper circuit"),
    (r"lower circuit", -2, "lower circuit"),
    (r"(?:jumps?|surges?|soars?|rall(?:y|ies)|zooms?|spurts?|climbs?|gains?|rises?|up|advances?|jumped|surged|rallied|rose|gained)\s+(?:\S+\s+){0,2}\d+(?:\.\d+)?\s?%", 2, "price up"),
    (r"(?:falls?|drops?|plunges?|slumps?|tumbles?|crash(?:es)?|sinks?|tanks?|slides?|declines?|down|dips?|fell|dropped|plunged|slumped|tumbled|crashed|sank|declined|slipped|slips?)\s+(?:\S+\s+){0,2}\d+(?:\.\d+)?\s?%", -2, "price down"),
    (r"(?:winning|longest winning) streak", 1.5, "winning streak"),
    (r"(?:losing|longest losing) streak", -1.5, "losing streak"),
    (r"market cap (?:erosion|wiped|loss)|wipes? out", -2, "value erosion"),
    (r"\bdebt[- ]free\b|debt reduction|deleverag\w*", 1, "deleveraging"),
    (r"pulls? out of|exits? (?:from )?platform|boycott", -1, "partner exit"),
    (r"\bdelay(?:s|ed)?\b", -1, "delay"),
]
_PHRASES = [(re.compile(p), w, why) for p, w, why in PHRASES]
TERMS = {
    # positive
    "rally": 1.5, "rallies": 1.5, "surges": 1.5, "surge": 1.5, "soars": 1.5, "jumps": 1.5, "zooms": 1.5,
    "gains": 1, "gainers": 1, "rises": 1, "rise": 0.5, "advance": 1, "advances": 1, "rebound": 1,
    "rebounds": 1, "recover": 1, "recovers": 1, "recovered": 1, "higher": 0.5, "strong": 1, "growth": 0.5,
    "leader": 1, "leads": 0.5, "wins": 1, "win": 1, "approval": 1, "nod": 1, "expansion": 0.5, "milestone": 0.5,
    "crosses": 0.5, "record": 1, "best": 0.5, "favourite": 1, "boost": 1, "boosts": 1, "boosting": 1,
    "upside": 1, "outperform": 1.5, "beat": 1, "tops": 0.5, "bullish": 1.5, "demand": 0.5, "turnaround": 1.5,
    # negative
    "falls": -1, "fall": -1, "drops": -1, "drop": -1, "declines": -1, "decline": -1, "slips": -1, "slides": -1,
    "dips": -1, "dip": -0.5,  # added 2026-11-24 after a live miss; the labelled set's accuracy is unchanged
    "plunges": -2, "plunge": -2, "crash": -2, "crashes": -2, "tumbles": -2, "slumps": -2, "sinks": -1.5,
    "lower": -0.5, "weak": -1, "weakness": -1, "pressure": -0.5, "concern": -1, "concerns": -1, "worried": -1,
    "worries": -1, "risk": -0.5, "risks": -0.5, "headwinds": -1, "losses": -1, "loss": -1, "erosion": -1.5,
    "cut": -0.5, "cuts": -0.5, "probe": -1.5, "lawsuit": -1.5, "strike": -1,
    "outage": -1, "fire": -1, "recall": -1.5, "bearish": -1.5, "selloff": -1.5, "sell-off": -1.5, "bear": -1,
    "disincentive": -1, "drubbing": -1.5, "losers": -1,
}
NEG = re.compile(r"\b(?:not|no|never|fails? to|yet to|without|denies|denied|unlikely to)\b")
HEDGE = re.compile(r"\b(?:may|might|could|reportedly|likely|eyes|eyeing|plans? to|planning|considers?|considering|"
                   r"mulls?|speculation|rumou?rs?|sources say|in talks|proposes?|set to)\b")
ONEOFF = re.compile(r"one[- ]time|one[- ]off|exceptional|impairment|write[- ]?(?:off|down)")
QUESTION = re.compile(r"\?\s*$|^(?:why|how|what|should|can|will|is|are|did)\b")
BROKER_HITS = ("buy call", "sell call", "initiate buy", "upgrade", "downgrade")
NARRATION = ("stock rose", "stock fell", "price up", "price down", "new high", "new low", "winning streak",
             "losing streak")
SCORE_CLIP = 4.0


def _drop_concessive(t):
    t2 = re.sub(r"^ ?despite [^,;:]+,\s*", " ", t)
    t2 = re.sub(r"\b(?:despite|even as|notwithstanding)\b[^;:|]*", "", t2)
    return t2


def _clauses(t):
    parts = re.split(r";|\s\|\s|\s[-–—]\s", t)
    return [p for p in parts if p and p.strip()]


def _mask(text, company):
    if not company:
        return text
    for w in sorted(set(re.findall(r"[A-Za-z&]+", company)), key=len, reverse=True):
        if len(w) >= 3 and w.lower() not in ("ltd", "limited", "india", "the"):
            text = re.sub(r"(?i)\b%s\b" % re.escape(w), "CO", text)
    return text


def score_headline(text, company=None, broker_call=None):
    """One headline -> {"score", "label": "P"|"N"|"U", "hits": [{"text","weight","why"}], "unconfirmed"}.

    company: the analysed company's name (its words are masked, so "HD Fire Protect" is not a fire);
    broker_call: "buy"|"hold"|"sell" from the broker-call extractor for this headline (adds +-2 unless a
    phrase already scored the call). Label P if score >= +1, N if <= -1, else U. Not clipped here."""
    raw = text or ""
    t = " " + re.sub(r"\s+", " ", _mask(raw, company).lower().replace("’", "'")) + " "
    t = _drop_concessive(t)
    hits = []
    total = 0.0
    for ci, clause in enumerate(_clauses(t)):
        w_clause = 1.0 if ci == 0 else 0.6
        used = [False] * len(clause)
        for rx, w, why in _PHRASES:
            for m in rx.finditer(clause):
                a, b = m.span()
                if any(used[a:b]):
                    continue
                for k in range(a, b):
                    used[k] = True
                pre = clause[max(0, a - 25):a]
                ww, reason = w, why
                if NEG.search(pre.split(",")[-1]):
                    ww, reason = -w * 0.5, why + " (negated)"
                hits.append({"text": m.group(0).strip(), "weight": round(ww * w_clause, 2), "why": reason})
                total += ww * w_clause
        for m in re.finditer(r"[a-z][a-z\-']+", clause):
            a, b = m.span()
            if any(used[a:b]):
                continue
            w = TERMS.get(m.group(0))
            if w is None:
                continue
            toks = clause[max(0, a - 30):a].split()[-3:]
            ww, reason = w, "term"
            if NEG.search(" ".join(toks)):
                ww, reason = -w * 0.5, "term (negated)"
            hits.append({"text": m.group(0), "weight": round(ww * w_clause, 2), "why": reason})
            total += ww * w_clause
    if broker_call and not any(h["why"] in BROKER_HITS for h in hits):
        w = {"buy": 2.0, "sell": -2.0}.get(broker_call, 0.0)
        if w:
            hits.append({"text": "broker: " + broker_call, "weight": w, "why": "broker call"})
            total += w
    unconfirmed = bool(HEDGE.search(t))
    if unconfirmed:
        total *= 0.5
    if total < 0 and ONEOFF.search(t) and any(h["why"] == "results down" for h in hits):
        total *= 0.5
    if QUESTION.search(raw.strip().lower()) and abs(total) < 2:
        total *= 0.5
    label = "P" if total >= 1.0 else ("N" if total <= -1.0 else "U")
    return {"score": round(total, 2), "label": label, "hits": hits, "unconfirmed": unconfirmed}


def _broker_rating(title):
    try:
        from nsetrader import bigmoney
        calls = bigmoney.extract_calls(title)
    except Exception:
        return None
    return next((c["rating"] for c in calls if c.get("rating") in ("buy", "hold", "sell")), None)


def is_narration(hits):
    """True when every weighted hit only narrates the price move (the technical pillar already sees it)."""
    weighted = [h for h in hits if h["weight"]]
    return bool(weighted) and all(h["why"] in NARRATION for h in weighted)


# ====================================================================== NSE filings by category (§3.4)

PROCEDURAL = re.compile(
    r"newspaper publication|loss of share certificate|duplicate share certificate|\biepf\b|"
    r"registrar(?: and| &)? (?:share )?transfer agent|\brta\b|change in (?:the )?(?:corporate office |registered office )?"
    r"address|trading window|analysts?/institutional investor meet|investor meet|investors'? meet|"
    r"institutional investors|con\.? ?call|conference call|earnings call|schedule of (?:analyst|investor|meet)|"
    r"participat\w* in (?:the )?(?:investor|institutional|conference|summit)|transcript|audio[- ]video recording|"
    r"link of (?:audio|recording)|recording of|employees? (?:stock|welfare) (?:option )?trust|esop trust|"
    r"esop|employee stock option|machine readable|legible copy|investor presentation|press/analyst presentation|"
    r"related party transactions|certificate under (?:sebi|regulation)|reg(?:ulation)?\.? ?74\s*\(5\)|"
    r"compliance certificate|statement of investor complaints|shareholders? meeting|book closure|postal ballot|"
    r"e-voting|record date|closure of trading|re-lodgement|special window|statutory reminder|"
    r"loss of (?:share )?certificates?|issue of duplicate|change in registrar|kmp contact|"
    r"disclosure under (?:regulation|reg\.) 7|integrated filing|copy of (?:the )?notice|date of payment|"
    r"payment of (?:the )?(?:interim |final |special )?dividend|tds on dividend", re.I)
RESULTS_FILING = re.compile(r"financial results?|unaudited|audited (?:standalone|consolidated)|results for the|"
                            r"quarter(?:ly)? results", re.I)
ORDER_FILING = re.compile(r"award of order|receipt of order|bagging|letter of (?:award|intent)|order win|"
                          r"orders? received|bags? (?:an? )?orders?|work order", re.I)
KEY_PEOPLE = re.compile(r"\b(?:ceo|cfo|md|managing director|chief executive|chief financial|whole[- ]time director|"
                        r"chairman|chairperson|statutory auditor|auditor)\b", re.I)
ORDER_VALUE = re.compile(r"(?:₹|rs\.?|inr)\s?(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(crore|cr\b|lakh|million|mn|bn|billion)",
                         re.I)


def _results_reading(results):
    """(score, why) from the filed numbers: latest quarter's profit and revenue YoY, or None."""
    q = None
    if isinstance(results, dict):
        qs = results.get("quarters") or []
        q = qs[0] if qs else None
    elif isinstance(results, (list, tuple)) and results:
        q = results[0]
    if not isinstance(q, dict):
        return None
    p = q.get("profit_yoy_pct")
    r = q.get("rev_yoy_pct")
    if p is None and r is None:
        return None
    s = 0.0
    bits = []
    if p is not None:
        p = float(p)
        s += 2 if p >= 15 else 1 if p >= 5 else 0 if p > -5 else -1 if p > -15 else -2
        bits.append("profit %+.0f%% YoY" % p)
    if r is not None:
        r = float(r)
        s += 1 if r >= 10 else -1 if r <= -5 else 0
        bits.append("revenue %+.0f%% YoY" % r)
    s = max(-3.0, min(3.0, s))
    return s, "results: %s (%s, from the filed numbers)" % (", ".join(bits), q.get("period") or "latest quarter")


def _crore(value, unit):
    v = float(value.replace(",", ""))
    u = unit.lower()
    if u.startswith("lakh"):
        return v / 100.0
    if u in ("million", "mn"):
        return v / 10.0
    if u in ("bn", "billion"):
        return v * 100.0
    return v


def filing_score(item, company=None, results=None, ttm_revenue_cr=None):
    """An NSE filing -> {"score", "counted", "event", "why": [...], "note", "important"} by category first.

    counted False: procedural filings (listed, not scored), results filings without the filed numbers and
    credit ratings whose direction the filing text does not state. Otherwise the score follows §3.4."""
    form = (item.get("form") or "").strip()
    text = "%s %s" % (form, item.get("summary") or item.get("title") or "")
    low = text.lower()
    f = form.lower()
    out = {"score": 0.0, "counted": True, "event": None, "why": [], "note": None,
           "important": bool(item.get("important"))}

    def lex():
        sc = score_headline(item.get("title") or text, company=company)
        return sc["score"], sc["hits"]

    if re.search(r"insolvency|bankruptcy|\bdefault\b|fraud", f) or re.search(
            r"\binsolvency\b|\bnclt\b.*(?:admit|initiat)|\bfraud\b|default in (?:payment|repayment)", low):
        out.update(score=-2.5, event="distress", important=True)
        out["why"].append({"text": form or "distress", "weight": -2.5, "why": "insolvency / default / fraud filing"})
        return out
    if re.search(r"clarification|spurt in volume|price movement", f) or re.search(
            r"clarification (?:sought|on|regarding).{0,40}(?:price|volume|news)|spurt in (?:the )?volume", low):
        out.update(event="exchange query", important=True,
                   note="exchange query on a price or volume move: important, not scored either way")
        return out
    if RESULTS_FILING.search(text) and re.search(r"outcome of board meeting|financial results|press release|results", f):
        out["event"] = "results"
        out["important"] = True
        reading = _results_reading(results)
        if reading is None:
            out.update(counted=False, note="results filing: scored from the filed numbers, which were not supplied "
                                           "(see the fundamentals card)")
        else:
            out["score"], why = reading
            out["why"].append({"text": "filed results", "weight": out["score"], "why": why})
        return out
    if f.startswith("outcome of board meeting") and not RESULTS_FILING.search(text):
        s, hits = lex()
        out.update(score=s, event="board meeting")
        out["why"] += hits
        return out
    if "credit rating" in f or re.search(r"\bcredit rating\b", low):
        out["event"] = "rating"
        if re.search(r"upgrad|rating (?:raised|revised upward)|revised (?:upward|to positive)|outlook (?:revised )?to positive", low):
            out["score"] = 2.0
            out["why"].append({"text": "upgrade", "weight": 2.0, "why": "credit rating upgrade"})
        elif re.search(r"downgrad|rating (?:cut|lowered|revised downward)|outlook (?:revised )?to negative|watch with negative", low):
            out["score"] = -2.0
            out["why"].append({"text": "downgrade", "weight": -2.0, "why": "credit rating downgrade"})
        elif re.search(r"reaffirm|affirm|retain|maintain", low):
            out["why"].append({"text": "reaffirmed", "weight": 0.0, "why": "rating reaffirmed"})
        else:
            out.update(counted=False, note="credit rating filing: the direction is in the attached letter, not "
                                           "the filing text; open it")
        return out
    if ORDER_FILING.search(text):
        out["event"] = "order win"
        s, hits = lex()
        if re.search(r"cancel|terminat|withdraw", low):
            s = min(s, -1.5)
            hits = hits + [{"text": "order cancelled", "weight": -1.5, "why": "order cancelled"}]
        elif s < 2:
            hits = hits + [{"text": form or "order", "weight": 2.0 - s, "why": "order received (filing)"}]
            s = 2.0
        out["score"] = s
        out["why"] += hits
        m = ORDER_VALUE.search(text)
        if m:
            cr = _crore(m.group(1), m.group(2))
            note = "order worth about ₹%s crore" % market.format_indian(cr, 0 if cr >= 100 else 1)
            if ttm_revenue_cr:
                note += " (%.1f%% of trailing-12-month revenue)" % (100.0 * cr / float(ttm_revenue_cr))
            out["note"] = note
        return out
    if re.search(r"change in management|cessation|resignation|change in directors?|appointment", f):
        out["event"] = "people"
        exit_ = re.search(r"cessation|resign|steps? down|ceas|retire", low)
        if exit_ and KEY_PEOPLE.search(low) and not re.search(r"independent director|senior management personnel", low):
            out["score"] = -1.5
            out["why"].append({"text": "key person exit", "weight": -1.5, "why": "CEO / CFO / MD / auditor exit"})
            out["important"] = True
        else:
            out["why"].append({"text": form, "weight": 0.0, "why": "management change (not a key exit)"})
        return out
    if re.search(r"acquisition|amalgamation|merger|demerger|scheme of arrangement", f):
        out["event"] = "deal"
        out["why"].append({"text": form, "weight": 0.0, "why": "deal: no value judgement in the filing"})
        return out
    for rx, w, ev in ((r"buy ?back", 1.5, "buyback"), (r"\bbonus\b", 1.0, "bonus"),
                      (r"\bsplit\b|sub-?division", 1.0, "split"), (r"\bdividend\b", 0.5, "dividend")):
        if re.search(rx, f) or (re.search(rx, low) and re.search(r"declar|recommend|approv|record date", low)
                                and not PROCEDURAL.search(low)):
            if re.search(r"date of payment|payment of dividend|tds|intimation of record date", low) and ev == "dividend":
                break
            out.update(score=w, event=ev)
            out["why"].append({"text": ev, "weight": w, "why": ev})
            return out
    if PROCEDURAL.search(text) or re.search(r"^(?:copy of newspaper publication|trading window|"
                                            r"analysts/institutional investor meet|investor presentation|"
                                            r"related party transactions|shareholders meeting)", f):
        out.update(counted=False, event="procedural", note="procedural filing: listed, not scored")
        return out
    s, hits = lex()
    out["score"] = s
    out["why"] += hits
    if re.search(r"action\(s\) initiated|orders? passed", f):
        out["event"] = "regulatory"
        out["important"] = True
        if not hits:
            out["note"] = "action by an authority: the details are in the attached filing"
    return out


# ====================================================================== stories (same story, many outlets)

STOP = set("""a an the of to in on for and or with as at by from its it is are be has have after amid over into up down
shares share stock stocks price ltd limited india indian nse bse says said rs inr cr crore lakh worth deal
q1 q2 q3 q4 fy27 fy26 today this that what why how will may could check""".split())
CLUSTER_THRESHOLD = 0.42
CLUSTER_HOURS = 48


def _tokens(title, mask=()):
    t = (title or "").lower().replace("’", "'")
    words = re.findall(r"[a-z][a-z&\-']+|\d+(?:\.\d+)?", t)
    return {w for w in words if (w not in STOP and len(w) > 2 or re.fullmatch(r"\d+(?:\.\d+)?", w))
            and w not in mask}


def _sim(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return max(inter / float(len(a | b)), inter / float(min(len(a), len(b))) * 0.75)


def cluster_items(items, mask=(), threshold=CLUSTER_THRESHOLD, hours=CLUSTER_HOURS):
    """Greedy single-link clustering, oldest first: an item joins the most similar story that has a member
    within `hours` of it (similarity >= threshold). Sets item["story"] (1 = the oldest story); returns the
    stories as lists of items."""
    order = sorted(items, key=lambda it: it.get("time") or _dt.datetime.max.replace(tzinfo=UTC))
    stories = []
    toks = {}
    gap = _dt.timedelta(hours=hours)
    for it in order:
        tk = _tokens(it.get("title"), mask)
        toks[id(it)] = tk
        best, best_s = None, 0.0
        for st in stories:
            s = 0.0
            for o in st:
                if it.get("time") and o.get("time") and abs(it["time"] - o["time"]) > gap:
                    continue
                s = max(s, _sim(tk, toks[id(o)]))
            if s > best_s:
                best, best_s = st, s
        if best is not None and best_s >= threshold:
            best.append(it)
        else:
            stories.append([it])
    for k, st in enumerate(stories, 1):
        for it in st:
            it["story"] = k
    return stories


# ====================================================================== the pillar

HALF_LIFE_H = {"1d": 72.0, "1w": 72.0, "2w": 120.0, "1m": 240.0, "3m": 504.0}
AGGREGATOR = re.compile(r"kalkine|univest|simply wall|marketsmojo|scanx|tradingview|equitypandit|multibagg|"
                        r"ad-hoc-news", re.I)
SEO_PAGE = re.compile(r"share price prediction|share price target 20\d\d|price target 20\d\d|"
                      r"stock forecast (?:&|and) analyst predictions|outlook for the week|"
                      r"share price live|stock price prediction", re.I)
EVIDENCE_NOTE = ("News describes the stock; it does not change the probabilities. Headline tone is not the "
                 "market's verdict, and there is no archive yet to show that it adds to price history.")


def label_for(score):
    if score is None:
        return "Unavailable"
    if score >= 65:
        return "Positive"
    if score >= 55:
        return "Mildly positive"
    if score > 45:
        return "Neutral"
    if score > 35:
        return "Mildly negative"
    return "Negative"


def pillar(stories, now, half_life_h=72.0, window_h=None):
    """stories (lists of scored items) -> (S, score 0-100, per-story rows). Items need "time", "sentiment",
    "counted", "narration", "aggregator", "outlet". Window: 4 half-lives unless given."""
    window_h = 4 * half_life_h if window_h is None else window_h
    num = den = 0.0
    rows = []
    for st in stories:
        members = [x for x in st if x.get("counted")]
        times = [x["time"] for x in st if x.get("time")]
        first = min(times) if times else None
        age_h = (now - first).total_seconds() / 3600.0 if first else window_h
        row = {"story": st[0].get("story"), "items": len(st), "first_seen": first, "age_h": round(age_h, 1),
               "score": None, "weight": 0.0, "counted": False, "lead": st[0]}
        if not members or age_h > window_h:
            rows.append(row)
            continue
        rec = 0.5 ** (max(0.0, age_h) / half_life_h)
        src = max(0.5 if x.get("aggregator") else 1.0 for x in members)
        outlets = len({x.get("outlet") or x.get("title") for x in members})
        breadth = min(1.5, 1 + 0.25 * math.log2(max(1, outlets)))
        s = statistics.median(x["sentiment"] for x in members)
        narr = all(x.get("narration") for x in members)
        w = rec * src * breadth * (0.3 if narr else 1.0)
        num += w * s
        den += w
        lead = max(members, key=lambda x: (abs(x["sentiment"]), x.get("time") or first))
        row.update(score=round(s, 2), weight=round(w, 3), counted=True, outlets=outlets, narration=narr,
                   lead=lead)
        rows.append(row)
    S = num / (den + 2.0)
    return S, int(round(50 + 12.5 * S)), rows


# ====================================================================== upcoming events

def upcoming_events(symbol, now=None, limit=6):
    """Results / board meetings / corporate actions ahead, from nsetrader.data.corporate_events()."""
    today = (now or market.now_ist()).date()
    out = []
    try:
        rows = data.corporate_events(symbol)
    except Exception:
        rows = []
    for e in rows:
        try:
            d = _dt.date.fromisoformat(e.get("date"))
        except (TypeError, ValueError):
            continue
        if d < today:
            continue
        purpose = re.sub(r"\s+", " ", (e.get("purpose") or e.get("description") or "")).strip()
        if e.get("type") == "board_meeting":
            if re.search(r"result|financial", purpose, re.I):
                event = "Board meeting: results"
            else:
                event = "Board meeting: %s" % (purpose[:80] or "agenda not stated")
        else:
            event = "Ex-date: %s" % (purpose[:80] or "corporate action")
        out.append({"date": d.isoformat(), "event": event, "type": e.get("type"), "purpose": purpose or None,
                    "days_away": (d - today).days, "source": e.get("source")})
    return out[:limit]


# ====================================================================== news()

CACHE_TTL_S = 1800  # news: 30 minutes (DESIGN §10.2)
MAX_ITEMS = 50


def _as_now(now):
    if now is None:
        return market.now_ist()
    if isinstance(now, str):
        return market.parse_now(now)
    if isinstance(now, _dt.datetime):
        return market.as_ist(now)
    raise TypeError("now must be a datetime, a 'YYYY-MM-DD HH:MM' IST string or None")


def _fetch_cached(url, key, ttl=CACHE_TTL_S, session=None, validate=None):
    """Bytes through the disk cache (stale copy on error). validate(bytes) may raise: then nothing is stored."""
    def produce():
        raw = net.fetch(url, session=session, timeout=25, retries=1)
        if validate is not None:
            validate(raw)
        return raw
    return net.cached(key, ttl, produce, stale_on_error=True)


def _key(prefix, url):
    return "%s/%s" % (prefix, hashlib.sha1(url.encode("utf-8")).hexdigest()[:20])


def _validate_rss(raw):
    ET.fromstring(raw)


def _validate_json(raw):
    json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)


def fetch_google(query, label="Google News"):
    """Google News RSS (India edition) for a raw query -> bytes (cached 30 min)."""
    url = GOOGLE % urllib.parse.quote_plus(query)
    try:
        return _fetch_cached(url, _key("news/google", url), validate=_validate_rss)
    except net.RateLimited as exc:
        raise NewsError("%s: HTTP 429 (rate limited) from %s" % (label, exc.host or "the server"))
    except (net.NetError, ET.ParseError, ValueError) as exc:
        raise NewsError("%s: %s" % (label, exc))


def _fetch_nse_announcements(code, now, days):
    url = nse_url(code, now, days * 24)
    try:
        return _fetch_cached(url, _key("news/nse-announcements", url), session=net.nse_session(),
                             validate=_validate_json)
    except net.RateLimited as exc:
        raise NewsError("HTTP 429 (rate limited) from %s" % (exc.host or "NSE"))
    except (net.NetError, ValueError, UnicodeDecodeError) as exc:
        if isinstance(exc, net.NetError) and exc.status == 403:
            # since 2026-12-03 NSE refuses every automated request to www.nseindia.com/api
            raise NewsError("NSE refuses automated requests to its website (HTTP 403), so its official filings are "
                            "unavailable for now; The Economic Times headlines still count")
        raise NewsError("NSE answered %s" % (str(exc) or "with something that is not JSON"))


def _iso(dt):
    return to_ist(dt).isoformat() if dt else None


NSE_FILING_LABEL = "NSE filing"
GEMINI_TIMEOUT_S = 12
GEMINI_NOTE = ("news sentiment read by Gemini from headlines, not a forecast; it never changes a probability")
LEXICON_NOTE = ("news sentiment read by the lexicon from headlines (Gemini not used: %s), not a forecast; "
                "it never changes a probability")


def _engine_note(out):
    """The note that matches the engine that actually read the headlines (2026-12-01: it always said Gemini)."""
    if out.get("engine") in ("gemini", "mixed"):
        out["note"] = GEMINI_NOTE
    else:
        out["note"] = LEXICON_NOTE % (out.get("reason") or "not available")
    return out


def _gemini_reading(heads, name, code, timeout=None):
    return _engine_note(_gemini_reading_raw(heads, name, code, timeout))


def _gemini_reading_raw(heads, name, code, timeout=None):
    """Gemini's reading of the ET headlines, attached as item["gemini"]; the lexicon pillar is untouched.
    Without a key (or on any failure) every item gets "gemini": None and the reason is returned."""
    from nsetrader import gemini
    out = {"engine": "lexicon", "reason": None, "model": None, "calls": 0, "cached": False,
           "mean_sentiment": None, "bullish": 0, "bearish": 0, "neutral": 0, "note": GEMINI_NOTE}
    for it in heads:
        it["gemini"] = None
    if not gemini.available():
        out["reason"] = gemini.status()["reason"]
        return out
    if not heads:
        out.update(engine="gemini", reason="no headlines to read")
        return out
    try:
        res = gemini.score_headlines(
            [{"id": it.get("id"), "title": it["title"], "summary": it.get("summary")} for it in heads],
            context="Company: %s (NSE: %s)" % (name, code), about="%s (NSE: %s)" % (name, code), company=name,
            timeout=GEMINI_TIMEOUT_S if timeout is None else timeout)
    except Exception as exc:   # never fail the news block
        out["reason"] = "Gemini reading failed: %s" % gemini.scrub(exc)
        return out
    vals = []
    for it, g in zip(heads, res["items"]):
        if g.get("engine") != "gemini":
            continue
        it["gemini"] = {k: g.get(k) for k in ("sentiment", "label", "relevance", "horizon", "reason", "symbols",
                                               "sectors")}
        vals.append(g["sentiment"])
        out[g["label"]] = out.get(g["label"], 0) + 1
    out.update(engine=res["engine"], reason=res["reason"], model=res["model"], calls=res["calls"],
               cached=res["cached"], mean_sentiment=round(sum(vals) / len(vals), 3) if vals else None)
    return out


def news(symbol, *, days=30, now=None, horizon="1w", results=None, gemini_timeout=None):
    """The news block of an analysis (DESIGN §10.3 "news"). Fails soft: {"available": False, "reason"}
    only when no source answered.

    results: optional, the fundamentals block (or its "quarters" list) so that results filings are read
    from the filed numbers (latest quarter's profit and revenue YoY) and order values can be compared with
    trailing-12-month revenue. gemini_timeout: seconds for the Gemini reading of the ET headlines
    (default GEMINI_TIMEOUT_S; only used when nsetrader.gemini.available())."""
    sym = symbols.normalize(symbol)
    code = symbols.nse_code(sym)
    now_ist = _as_now(now)
    now_utc = now_ist.astimezone(UTC)
    days = max(1, int(days))
    horizon = horizon if horizon in HALF_LIFE_H else "1w"
    half_life = HALF_LIFE_H[horizon]
    window_h = min(4 * half_life, days * 24.0)
    matcher = company_matcher(sym)
    name = matcher.name
    notes, warnings = [], []
    sources = []

    def et():
        return newsfeed.company_news(sym, days=days, now=now_utc, matcher=matcher)

    def nse():
        return _fetch_nse_announcements(code, now_utc, days)

    def events():
        return upcoming_events(sym, now_ist)

    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_g, fut_n, fut_e = pool.submit(et), pool.submit(nse), pool.submit(events)
        cn = raw_n = None
        err_g = err_n = None
        try:
            cn = fut_g.result()
        except Exception as exc:
            err_g = str(exc) or exc.__class__.__name__
        try:
            raw_n = fut_n.result()
        except Exception as exc:
            err_n = str(exc) or exc.__class__.__name__
        try:
            upcoming = fut_e.result()
        except Exception:
            upcoming = []

    items = []
    if cn is not None:
        for it in cn["items"]:
            it["tags"] = event_tags("%s %s" % (it["title"], it.get("summary") or ""))
            items.append(it)
        sources += [dict(src) for src in cn["sources"]]
        notes += cn["notes"]
        if not cn["available"]:
            err_g = "; ".join(src.get("error") or "" for src in cn["sources"] if src.get("error")) or \
                "no answer from The Economic Times"
    if err_g:
        if cn is None:
            sources.append({"name": "The Economic Times", "ok": False, "items": 0, "error": err_g})
            notes.append("The Economic Times could not be read: %s" % err_g)
    if raw_n is not None:
        try:
            filings = parse_nse(raw_n, sym)
            for it in filings:
                it["tags"] = event_tags("%s %s %s" % (it.get("form") or "", it["title"], it.get("summary") or ""))
            items += filings
            sources.append({"name": "NSE announcements (official filings)", "ok": True, "items": len(filings),
                            "error": None})
        except NewsError as exc:
            err_n = str(exc)
    if err_n:
        sources.append({"name": "NSE announcements (official filings)", "ok": False, "items": 0, "error": err_n})
        notes.append("NSE announcements could not be read: %s" % err_n)
    sources.append({"name": "NSE event calendar", "ok": True, "items": len(upcoming), "error": None,
                    "note": "best effort: an empty list may also mean NSE did not answer"})

    if err_g and err_n:
        return {"available": False, "symbol": sym, "name": name, "score": None, "label": "Unavailable",
                "reason": "Could not reach the news feeds (%s)." % "; ".join(e for e in (err_g, err_n) if e),
                "items": [], "stories": 0, "upcoming": upcoming, "sources": sources, "notes": notes,
                "source": newsfeed.ET_SOURCE, "evidence_note": EVIDENCE_NOTE, "as_of": now_ist.isoformat()}

    cutoff = now_utc - _dt.timedelta(days=days)
    ahead = now_utc + _dt.timedelta(minutes=10)
    items = [it for it in dedupe(items) if it["time"] is None or cutoff <= it["time"] <= ahead]

    ttm_rev = None
    if isinstance(results, dict):
        ttm_rev = (results.get("ttm") or {}).get("revenue_cr")

    def _day(it):
        return to_ist(it["time"]).date() if it["time"] else None
    results_days = {_day(it) for it in items if it["kind"] == "filing" and RESULTS_FILING.search(
        "%s %s" % (it.get("form") or "", it.get("summary") or it["title"]))
        and re.search(r"outcome of board meeting|financial results|press release|results", (it.get("form") or "").lower())}
    counted_results = set()
    for it in sorted(items, key=lambda x: x["time"] or now_utc):
        # one source: every ET headline has the same outlet (breadth 1); filings are the company's own
        it["outlet"] = newsfeed.ET_SOURCE if it.get("source") == newsfeed.ET_SOURCE else \
            (it.get("publisher") or it["source"])
        it["aggregator"] = bool(it["kind"] == "headline" and it.get("source") != newsfeed.ET_SOURCE
                                and AGGREGATOR.search(it.get("publisher") or ""))
        if it["kind"] == "filing":
            fs = filing_score(it, company=name, results=results, ttm_revenue_cr=ttm_rev)
            day = _day(it)
            form = (it.get("form") or "").lower()
            if fs["event"] == "results":
                if day in counted_results and fs["counted"]:
                    fs.update(counted=False, note="same results as an earlier filing that day: counted once")
                counted_results.add(day)
            elif day in results_days and (form.startswith("outcome of board meeting") or form.startswith("press release")):
                fs.update(counted=False, event="results", score=0.0, why=[],
                          note="part of the results announcement that day: the results are counted once, from the "
                               "filed numbers, not from the company's wording")
            it["sentiment"] = max(-SCORE_CLIP, min(SCORE_CLIP, fs["score"]))
            it["counted"] = fs["counted"]
            it["why"] = fs["why"]
            it["note"] = fs["note"]
            it["event"] = fs["event"]
            it["important"] = fs["important"]
            it["unconfirmed"] = False
            it["narration"] = False
            if fs["event"] and fs["event"] not in it["tags"]:
                it["tags"] = it["tags"] + [fs["event"]]
        else:
            sc = score_headline(it["title"], company=name, broker_call=_broker_rating(it["title"]))
            it["sentiment"] = max(-SCORE_CLIP, min(SCORE_CLIP, sc["score"]))
            it["counted"] = True
            it["why"] = sc["hits"]
            it["note"] = "unconfirmed (hedged wording)" if sc["unconfirmed"] else None
            it["event"] = None
            it["important"] = False
            it["unconfirmed"] = sc["unconfirmed"]
            it["narration"] = is_narration(sc["hits"])
            if it["aggregator"]:
                it["note"] = ((it["note"] + "; ") if it["note"] else "") + "aggregator / SEO site: half weight"

    gem = _gemini_reading([it for it in items if it["kind"] == "headline"], name, code, gemini_timeout)

    stories = cluster_items(items, mask=matcher.mask_words())
    S, score, rows = pillar(stories, now_utc, half_life_h=half_life, window_h=window_h)
    scored = [r for r in rows if r["counted"]]
    for r in rows:
        for it in stories[r["story"] - 1]:
            it["weight"] = r["weight"] if it.get("counted") else 0.0

    n_head = sum(1 for it in items if it["kind"] == "headline")
    n_fil = sum(1 for it in items if it["kind"] == "filing")
    n_proc = sum(1 for it in items if it["kind"] == "filing" and it.get("event") == "procedural")
    if not scored:
        score_out, label = 50, "No recent news"
    else:
        score_out, label = score, label_for(score)

    drivers = []
    for r in sorted((r for r in scored if r["score"]), key=lambda r: -abs(r["weight"] * r["score"]))[:5]:
        lead = r["lead"]
        drivers.append({"story": r["story"], "title": lead["title"], "score": r["score"], "weight": r["weight"],
                        "items": r["items"], "outlets": r.get("outlets", 1), "first_seen": _iso(r["first_seen"]),
                        "url": lead.get("link"),
                        "source": NSE_FILING_LABEL if lead.get("kind") == "filing" else lead.get("outlet"),
                        "kind": lead.get("kind"),
                        "why": [h for h in lead.get("why", []) if h["weight"]][:4]})

    for e in upcoming:
        if e["event"] == "Board meeting: results" and e["days_away"] <= 10:
            warnings.append("Results are due on %s (board meeting): the price can move sharply around them."
                            % _dt.date.fromisoformat(e["date"]).strftime("%d-%b-%Y"))
            break
    if any(it.get("event") == "exchange query" for it in items):
        warnings.append("NSE asked the company about a price or volume move in the last %d days." % days)
    if any(it.get("event") == "distress" for it in items):
        warnings.append("An insolvency, default or fraud filing appeared in the last %d days." % days)

    out_items = []
    for it in sorted(items, key=lambda x: x["time"] or now_utc, reverse=True)[:MAX_ITEMS]:
        s = it["sentiment"]
        out_items.append({
            "title": it["title"], "source": NSE_FILING_LABEL if it["kind"] == "filing" else it.get("outlet"),
            "publisher": it.get("publisher") if it["kind"] == "headline" else None,
            "official": it["kind"] == "filing", "url": it.get("link"), "published": _iso(it["time"]),
            "kind": it["kind"], "category": it.get("form") if it["kind"] == "filing" else None,
            "sentiment": round(s, 2),
            "tone": "positive" if s >= 1 else "negative" if s <= -1 else "neutral",
            "tags": it.get("tags", []), "story": it.get("story"), "counted": bool(it.get("counted")),
            "weight": round(it.get("weight") or 0.0, 3), "important": bool(it.get("important")),
            "unconfirmed": bool(it.get("unconfirmed")), "event": it.get("event"), "note": it.get("note"),
            "why": [h for h in it.get("why", []) if h["weight"]][:6], "gemini": it.get("gemini")})

    window_days = window_h / 24.0
    wd = ("%d" % window_days) if abs(window_days - round(window_days)) < 1e-9 else ("%.1f" % window_days)
    parts = ["%d stor%s in the last %s days" % (len(scored), "y" if len(scored) == 1 else "ies", wd)]
    parts.append("(%d Economic Times headline%s and %d NSE filing%s in %d days; %d procedural filing%s listed, "
                 "not scored)" % (n_head, "" if n_head == 1 else "s", n_fil, "" if n_fil == 1 else "s", days,
                                  n_proc, "" if n_proc == 1 else "s"))
    if scored:
        summary = "%s %s: %s (%d/100)." % (parts[0], parts[1], label.lower(), score_out)
        if drivers:
            d = drivers[0]
            summary += " Biggest driver: \"%s\" (%+.1f%s)." % (
                d["title"][:110], d["score"], ", %d articles" % d["items"] if d["items"] > 1 else "")
    else:
        summary = "No scored news in the last %s days %s, so the news reading is neutral (50/100)." % (wd, parts[1])
    summary += " Headlines are leads, not facts: open the story or the NSE filing before acting."

    return {
        "available": True, "symbol": sym, "name": name, "score": score_out, "label": label,
        "stories": len(scored), "weighted_sentiment": round(S, 3),
        "items": out_items, "items_total": len(items),
        "drivers": drivers, "upcoming": upcoming, "summary": summary,
        "coverage": {"headlines": n_head, "filings": n_fil, "procedural": n_proc, "clusters": len(stories),
                     "scored_stories": len(scored), "listed_days": days, "window_days": round(window_days, 1),
                     "half_life_h": half_life, "news_source": newsfeed.ET_SOURCE},
        "horizon": horizon, "source": newsfeed.ET_SOURCE,
        "pillar_engine": "lexicon", "engine": gem["engine"], "engine_reason": gem["reason"],
        "gemini": {k: gem[k] for k in ("engine", "reason", "model", "calls", "cached", "mean_sentiment",
                                       "bullish", "bearish", "neutral", "note")},
        "method": ("headlines from one source (The Economic Times) plus the company's NSE filings; explainable "
                   "lexicon on each headline, NSE filings by category, several articles on one story merged "
                   "within 48 h, recency-weighted; 50 + 12.5 x weighted score (method doc §3). Gemini's reading "
                   "is shown per headline when a key is set and never changes the score"),
        "scale": "item sentiment from -4 (very negative) to +4 (very positive); 0 = neutral",
        "sources": sources, "notes": notes, "warnings": warnings, "evidence_note": EVIDENCE_NOTE,
        "as_of": now_ist.isoformat(),
    }
