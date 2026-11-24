#!/usr/bin/env python3
"""News monitor for trader-news (NSE India). Standard library + nsetrader.

Watches headlines and NSE corporate announcements for the .NS stocks you
watch or hold and prints only what is new since the last check, newest first,
in IST, with how far each stock is from its previous close and a flag on
anything that touches your symbols.

    python3 news.py                                  # watchlist + plan + portfolio symbols
    python3 news.py --tickers TCS.NS "M&M.NS" BAJAJ-AUTO.NS
    python3 news.py --tickers TCS.NS --all --hours 72  # everything in the last 3 days, seen or not
    python3 news.py --no-sec                         # headlines only (no NSE announcements)
    python3 news.py --no-moves                       # skip the price line per symbol
    python3 news.py --sources google,nse,yahoo       # add Yahoo's .NS feed (often HTTP 429 in India)

Your symbols, when --tickers is not given: every hit in trader/watchlist.json
(trader-scanner), the symbol in trader/plan.json (trader-exit) and the
positions in trader/portfolio.json. Symbols are NSE symbols kept exactly as
written (a bare code gets ".NS"; ".BO" is refused).

Sources, one request each per symbol (all HTTPS through nsetrader.net, with the
proxy CA bundle; certificate checks are never turned off):
  - google  Google News RSS search, India edition (works from this network):
            https://news.google.com/rss/search?q="<Company Name>"+NSE+when:<days>d&hl=en-IN&gl=IN&ceid=IN:en
            Search results are kept only when they name the company (its name,
            its NSE code or "NSE:<CODE>"); quote and option-chain pages are skipped.
  - nse     NSE corporate announcements (the Indian replacement for SEC 8-Ks:
            results, board meetings, dividends, orders, deals, ratings,
            management changes, exchange clarifications), via nsetrader's NSE
            cookie session:
            https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<CODE>&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY
  - yahoo   Yahoo Finance headline RSS for the .NS symbol (optional; it answers
            HTTP 429 from many Indian networks, so it is off by default):
            https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.NS&region=IN&lang=en-IN
  - The move: nsetrader.data.quote() (Yahoo, then Moneycontrol, then the NSE
    bhavcopy), the last delayed price against the previous session's close.

Times print in IST. State: trader/state/news.json remembers what you have seen
(30 days), so an item shows once. Offline: --offline DIR reads
google-<CODE>.xml, yahoo-<CODE>.xml, nse-<CODE>.json and nsetrader price
fixtures (<SYMBOL>_5m.json.gz, <SYMBOL>_1d.json.gz) from DIR. The tests use it.

Headlines are leads, not facts: open the story or the filing before acting,
and treat nothing here as advice.
"""

import argparse
import contextlib
import datetime as _dt
import email.utils
import gzip
import hashlib
import html
import json
import math
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import data, market, net, symbols  # noqa: E402

IST = market.IST
UTC = _dt.timezone.utc
GOOGLE = "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en"
YAHOO = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=IN&lang=en-IN"
NSE_ANN = net.NSE_API + "corporate-announcements?index=equities&symbol=%s&from_date=%s&to_date=%s"
NSE_SOURCE = "NSE"
KEEP_DAYS = 30
MOVE_PCT = 3.0  # a stock this far from its previous close is flagged as moving
DEFAULT_SOURCES = ("google", "nse")
ALL_SOURCES = ("google", "nse", "yahoo")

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


# ---------------------------------------------------------------- time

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


def parse_now(text):
    """--now -> aware UTC. No offset means IST. None -> nsetrader.market.now_ist() (honours NSETRADER_NOW)."""
    if not text:
        return market.now_ist().replace(microsecond=0).astimezone(UTC)
    t = str(text).strip()
    if t.upper().endswith(" IST"):
        t = t[:-4]
    try:
        d = _dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        raise NewsError("--now wants a time like \"2026-11-23 10:00\" (IST) or an ISO time with an offset")
    return market.as_ist(d).astimezone(UTC)


def ist_text(dt, fmt="%Y-%m-%d %H:%M IST"):
    return to_ist(dt).strftime(fmt)


# ---------------------------------------------------------------- inputs

def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def norm(sym):
    try:
        return symbols.normalize(sym)
    except ValueError as e:
        raise NewsError(str(e))


def watch_from_files(portfolio="trader/portfolio.json", watchlist="trader/watchlist.json",
                     plan="trader/plan.json"):
    """{SYMBOL.NS: name or None}: the scanner's hits, the planned trade and your holdings."""
    out = {}

    def add(sym, name=None, override=False):
        try:
            s = norm(sym)
        except NewsError:
            return
        if override or s not in out:
            out[s] = name or out.get(s)

    wl = load_json(watchlist) or {}
    for h in wl.get("hits", []):
        sym = h.get("symbol") or h.get("ticker")
        if sym:
            add(sym, h.get("name"), override=True)
    pl = load_json(plan) or {}
    if pl.get("symbol"):
        add(pl["symbol"], pl.get("name"))
    pf = load_json(portfolio) or {}
    for p in pf.get("positions", []):
        sym = p.get("ticker") or p.get("symbol")
        if sym:
            add(sym, p.get("name"), override=True)
    return out


def company_name(sym, given=None):
    """A searchable company name: "Tata Consultancy Services Ltd." -> "Tata Consultancy Services"."""
    name = given
    if not name:
        info = symbols.info(sym)
        name = (info or {}).get("name")
    if not name:
        return None
    return NAME_SUFFIX.sub("", name).strip() or None


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """GET through nsetrader.net (or read DIR/<name> offline). Polite pause between requests."""

    def __init__(self, offline=None, pause=0.3):
        self.offline = offline
        self.pause = pause
        self._last = 0.0

    def get(self, url, name, session=None):
        if self.offline:
            path = os.path.join(self.offline, name)
            for p in (path, path + ".gz"):
                if os.path.isfile(p):
                    with open(p, "rb") as fh:
                        raw = fh.read()
                    return gzip.decompress(raw) if p.endswith(".gz") else raw
            raise NewsError("offline: no file %s" % path)
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        try:
            return net.fetch(url, session=session, timeout=25, retries=1)
        except net.RateLimited as exc:
            raise NewsError("HTTP 429 (rate limited) from %s" % (exc.host or "the server"))
        except net.NetError as exc:
            raise NewsError(str(exc))


def google_query(name, code, hours):
    days = max(1, int(math.ceil(float(hours) / 24.0)))
    term = '"%s"' % name if name else code
    return '%s NSE when:%dd' % (term, days)


def google_url(name, code, hours):
    return GOOGLE % urllib.parse.quote_plus(google_query(name, code, hours))


def yahoo_url(sym):
    return YAHOO % urllib.parse.quote(sym, safe=".-")


def nse_url(code, now, hours):
    first = (to_ist(now) - _dt.timedelta(hours=hours)).date()
    last = to_ist(now).date()
    return NSE_ANN % (urllib.parse.quote(code, safe="-"), first.strftime("%d-%m-%Y"), last.strftime("%d-%m-%Y"))


# ---------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def _plain(text):
    """HTML in an RSS description -> plain text."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def parse_rss(data, ticker, source="Google News"):
    """Google News or Yahoo Finance RSS -> items. Google titles end in " - Publisher": split off."""
    try:
        root = ET.fromstring(data)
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


def parse_nse(data, ticker):
    """NSE corporate-announcements JSON -> items."""
    try:
        rows = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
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
        it["mentions"] = sorted(t for t, rx in pats.items() if rx.search(hay))
        touches.update(it["mentions"])
        it["touches"] = sorted(touches)
        tags = []
        for label, ci, cs in _KW:
            if ci.search(hay) or (cs is not None and cs.search(hay)):
                tags.append(label)
        it["tags"] = tags
    return items


def keep_relevant(items, notes=None):
    """Drop Google News quote pages, and search results that never name their company."""
    notes = [] if notes is None else notes
    out, quote_pages, off_topic = [], 0, 0
    for it in items:
        if it["kind"] == "headline" and it["source"] == "Google News":
            if QUOTE_PAGE.search(it["title"]):
                quote_pages += 1
                continue
            if it["ticker"] not in it.get("mentions", []):
                off_topic += 1
                continue
        out.append(it)
    if quote_pages:
        notes.append("skipped %d Google News quote or chart page(s)" % quote_pages)
    if off_topic:
        notes.append("skipped %d Google News result(s) that do not name the company" % off_topic)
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
            for t in it.get("touches", []):
                if t not in hit["touches"]:
                    hit["touches"].append(t)
            hit["touches"].sort()
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- moves

@contextlib.contextmanager
def _env(**values):
    saved = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def collect_moves(watch, now, offline=None, errors=None):
    """[{"ticker","price","prev_close","pct","time","provider"}] from nsetrader.data.quote()."""
    errors = [] if errors is None else errors
    env = {"NSETRADER_NOW": to_ist(now).strftime("%Y-%m-%d %H:%M:%S")}
    if offline:
        env.update(NSETRADER_FIXTURES=os.path.abspath(offline), NSETRADER_PROVIDERS="fixture")
    out = []
    with _env(**env):
        for t in sorted(watch):
            try:
                q = data.quote(t)
            except data.DataError as exc:
                if not offline:
                    errors.append("price for %s: %s" % (t, exc))
                continue
            except Exception as exc:
                errors.append("price for %s: %s" % (t, exc))
                continue
            if not q.get("prev_close"):
                continue
            pct = q.get("change_pct")
            if pct is None:
                pct = round((q["price"] / q["prev_close"] - 1) * 100, 2)
            out.append({"ticker": t, "price": round(float(q["price"]), 2), "prev_close": round(float(q["prev_close"]), 2),
                        "pct": pct, "time": parse_time(q.get("time")), "provider": q.get("provider")})
    return out


# ---------------------------------------------------------------- the check

def collect(fetcher, watch, now, sources=DEFAULT_SOURCES, hours=48, forms=None, errors=None):
    errors = [] if errors is None else errors
    items = []
    for t in sorted(watch):
        code = symbols.nse_code(t)
        if "google" in sources:
            try:
                name = company_name(t, watch.get(t))
                items += parse_rss(fetcher.get(google_url(name, code, hours), "google-%s.xml" % code), t,
                                   "Google News")
            except NewsError as exc:
                if not (fetcher.offline and "no file" in str(exc)):
                    errors.append("Google News for %s: %s" % (t, exc))
        if "yahoo" in sources:
            try:
                items += parse_rss(fetcher.get(yahoo_url(t), "yahoo-%s.xml" % code), t, "Yahoo Finance")
            except NewsError as exc:
                if not (fetcher.offline and "no file" in str(exc)):
                    errors.append("Yahoo Finance headlines for %s: %s" % (t, exc))
        if "nse" in sources:
            try:
                rows = parse_nse(fetcher.get(nse_url(code, now, hours), "nse-%s.json" % code,
                                             session=None if fetcher.offline else net.nse_session()), t)
                if forms:
                    rows = [r for r in rows if any(f.lower() in (r.get("form") or "").lower() for f in forms)]
                items += rows
            except NewsError as exc:
                if not (fetcher.offline and "no file" in str(exc)):
                    errors.append("NSE announcements for %s: %s" % (t, exc))
    return items


def select(items, state, now, hours=48, show_all=False):
    """Items within the window; only unseen ones unless show_all."""
    seen = state.setdefault("seen", {})
    cutoff = now - _dt.timedelta(hours=hours)
    ahead = now + _dt.timedelta(minutes=10)  # a pinned --now: nothing from after it
    out = []
    for it in items:
        if it["time"] is not None and (it["time"] < cutoff or it["time"] > ahead):
            continue
        fp = fingerprint(it)
        it["new"] = fp not in seen
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = to_ist(now).isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = now - _dt.timedelta(days=KEEP_DAYS)

    def recent(v):
        t = parse_time(v)
        return t is None or t >= cutoff
    state["seen"] = {k: v for k, v in seen.items() if recent(v)}
    state["last_check"] = stamp


def render_moves(moves, move_pct=MOVE_PCT, now=None):
    out = []
    for m in moves:
        flag = "MOVING" if abs(m["pct"]) >= move_pct else ""
        when = ""
        if m.get("time"):
            same_day = now is not None and to_ist(m["time"]).date() == to_ist(now).date()
            when = " at %s" % ist_text(m["time"], "%H:%M IST" if same_day else "%H:%M IST on %Y-%m-%d")
        out.append("%-14s %s %+.2f%% vs previous close %s%s  %s" % (
            m["ticker"], market.format_inr(m["price"]), m["pct"], market.format_inr(m["prev_close"]),
            when, flag))
    return out


def render(items, errors, now, moves=None, move_pct=MOVE_PCT):
    out = render_moves(moves or [], move_pct, now)
    if out:
        out.append("")
    if not items:
        out.append("Nothing new.")
    for it in items:
        when = ist_text(it["time"]) if it["time"] else "time unknown"
        mark = "!" if it.get("important") else " "
        who = ",".join(it["touches"]) or it["ticker"]
        out.append("%s %s  %-14s %-13s %s" % (mark, when, who, it["source"], it["title"]))
        extra = []
        if it.get("publisher"):
            extra.append("via " + it["publisher"])
        if it["tags"]:
            extra.append("tags: " + ", ".join(it["tags"]))
        extra.append(it["link"])
        out.append("      " + "  ".join(e for e in extra if e))
    for e in errors:
        out.append("note: %s" % e)
    out.append("Checked %s. Headlines are leads, not facts; open the story or the NSE filing before acting. "
               "Not investment advice." % ist_text(now))
    return "\n".join(out) + "\n"


def _json_ready(items):
    out = []
    for it in items:
        d = dict(it)
        d["time"] = to_ist(it["time"]).isoformat() if it["time"] else None
        out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tickers", nargs="*", help="NSE symbols (default: watchlist + plan + portfolio)")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--watchlist", default="trader/watchlist.json")
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--state", default="trader/state/news.json")
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--sources", default=",".join(DEFAULT_SOURCES),
                    help="comma list of google, nse, yahoo (default google,nse)")
    ap.add_argument("--forms", default="", help="only these NSE announcement categories, comma separated "
                                                "(e.g. \"Outcome of Board Meeting,Dividend\"); default all")
    ap.add_argument("--no-sec", "--no-filings", dest="no_filings", action="store_true",
                    help="headlines only, no NSE announcements (--no-sec is the old name)")
    ap.add_argument("--no-moves", action="store_true", help="skip the price line per symbol")
    ap.add_argument("--move-pct", type=float, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--user-agent", help=argparse.SUPPRESS)  # SEC only; not used for NSE
    ap.add_argument("--config", default="trader/config.json", help=argparse.SUPPRESS)
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help="pretend it is this time (no offset = IST)")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    errors = []
    if args.tickers:
        watch = {}
        for t in args.tickers:
            try:
                watch[norm(t)] = None
            except NewsError as exc:
                errors.append(str(exc))
        known = watch_from_files(args.portfolio, args.watchlist, args.plan)
        watch.update({t: known[t] for t in watch if known.get(t)})
    else:
        watch = watch_from_files(args.portfolio, args.watchlist, args.plan)
    if not watch:
        print("news: no tickers. Pass --tickers TCS.NS ..., or run /trader-scanner first (it writes "
              "trader/watchlist.json).%s" % ("".join(" " + e for e in errors)), file=sys.stderr)
        return 2
    try:
        now = parse_now(args.now)
    except NewsError as exc:
        print("news: %s" % exc, file=sys.stderr)
        return 2
    sources = [s.strip().lower() for s in args.sources.split(",") if s.strip()]
    bad = [s for s in sources if s not in ALL_SOURCES]
    if bad:
        print("news: unknown source %s (use google, nse, yahoo)" % ", ".join(bad), file=sys.stderr)
        return 2
    if args.no_filings:
        sources = [s for s in sources if s != "nse"]
    state = load_json(args.state) or {}
    fetcher = Fetcher(offline=args.offline)
    forms = [f.strip() for f in args.forms.split(",") if f.strip() and f.strip().upper() != "8-K"]
    items = collect(fetcher, watch, now, sources=sources, hours=args.hours, forms=forms, errors=errors)
    items = dedupe(keep_relevant(tag(items, watch), errors))
    shown = select(items, state, now, hours=args.hours, show_all=args.all)
    moves = [] if args.no_moves else collect_moves(watch, now, args.offline, errors)
    if args.json:
        mv = [dict(m, time=to_ist(m["time"]).isoformat() if m.get("time") else None,
                   moving=abs(m["pct"]) >= args.move_pct, currency="INR") for m in moves]
        print(json.dumps({"checked": to_ist(now).isoformat(), "timezone": "IST", "moves": mv,
                          "items": _json_ready(shown), "notes": errors}, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(shown, errors, now, moves, args.move_pct))
    if not args.dry_run:
        remember(items, state, now)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(i["new"] for i in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
