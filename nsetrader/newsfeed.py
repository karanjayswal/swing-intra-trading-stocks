"""One trusted news source: The Economic Times (economictimes.indiatimes.com), plus dedupe and a seen-store.

    company_news(symbol, *, days=30, now=None, name=None) -> dict      # one company's ET headlines
    market_headlines(kind="india"|"world", *, hours=24, now=None) -> dict
    market_items(feeds, *, hours=24, now=None) -> dict                   # any ET section feeds (used by newspicks)
    dedupe_items(items) -> list        canonical URL / guid / normalized title, first copy wins
    SeenStore(path=None)               never show an item twice (keys: canonical id + normalized title)

Why one source: Google News search aggregates dozens of outlets, so one story arrived five times from
five sites (and SEO / aggregator pages). Every headline now comes from The Economic Times only; NSE
corporate announcements stay beside it as the company's own **official filings** (newsscore), never
counted as news.

What was verified from this network on 2026-12-01 (TLS-intercepting proxy, through nsetrader.net with the
CA bundle, generic User-Agent, no cookies), see docs/design/news.md for the full table:

  - ET section RSS feeds answer HTTP 200 in 0.2-0.7 s, 50 items each (36-62 KB), newest first, pubDate
    in +0530: markets/stocks 2146842, markets/stocks/news 2146843, markets 1977021501, news/company 2143429, industry 13352306,
    news/economy 1373380680, news/international 858478126, world/business 134496792, markets/us-stocks
    125741244, markets/commodities 1808152121, markets/forex 1150221130. Links are canonical article URLs
    (.../articleshow/<msid>.cms or /slideshow/<msid>.cms); guid = link.
  - Per company: Google News RSS restricted to the site ('"<Company Name>" site:economictimes.indiatimes.com
    when:30d', India edition) answers in 0.5-1.2 s with 6-100 items, every one from an ET host
    (economictimes.indiatimes.com, m.economictimes.com or an ET vertical such as auto. / energy. /
    retail.economictimes.indiatimes.com). It also returns a few items years old (when: is not honoured
    with site:) and ET tag pages ("... | Tag | bfsi", words joined by '+'): both are dropped here, and the
    <source url> host is checked on every item anyway.
  - ET's own per-company list (stocksupdate_news.cms?companyid=<ET id>, an HTML fragment, 40 items) works
    but needs ET's internal company id (no offline mapping) and ET's robots.txt disallows '/*?companyid=';
    topic pages (/topic/<name>) are rendered by script (3 links in the HTML). So the site-restricted
    Google RSS is the per-company feed, and the ET section feeds add direct-link copies.

ET's RSS terms (economictimes.indiatimes.com/rss.cms): personal, non-commercial use, with a link back to
the article: every item keeps its link. Headlines are leads, not facts.
"""

import datetime as _dt
import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from nsetrader import market, net, symbols

__all__ = ["company_news", "market_headlines", "market_items", "parse_feed", "dedupe_items", "canonical_id",
           "title_key", "is_et_host", "is_junk", "item_keys", "public_item", "SeenStore", "google_site_query",
           "google_site_url", "FEEDS", "WORLD_FEEDS", "INDIA_FEEDS", "COMPANY_FEEDS", "ET_SOURCE", "ET_HOME"]

IST = market.IST
UTC = _dt.timezone.utc

ET_SOURCE = "The Economic Times"
ET_HOME = "https://economictimes.indiatimes.com"
ET_SITE = "economictimes.indiatimes.com"
FEEDS = {  # name -> (path, label); all verified 2026-12-01 (module docstring)
    "stocks": ("/markets/stocks/rssfeeds/2146842.cms", "Markets: Stocks"),
    "stocks-news": ("/markets/stocks/news/rssfeeds/2146843.cms", "Markets: Stocks news"),
    "markets": ("/markets/rssfeeds/1977021501.cms", "Markets"),
    "company": ("/news/company/rssfeeds/2143429.cms", "News: Company"),
    "industry": ("/industry/rssfeeds/13352306.cms", "Industry"),
    "economy": ("/news/economy/rssfeeds/1373380680.cms", "News: Economy"),
    "international": ("/news/international/rssfeeds/858478126.cms", "News: International"),
    "world-business": ("/world/business/rssfeeds/134496792.cms", "World: Business"),
    "us-stocks": ("/markets/us-stocks/rssfeeds/125741244.cms", "Markets: US Stocks"),
    "commodities": ("/markets/commodities/rssfeeds/1808152121.cms", "Markets: Commodities"),
    "forex": ("/markets/forex/rssfeeds/1150221130.cms", "Markets: Forex"),
}
WORLD_FEEDS = ("international", "world-business", "us-stocks", "commodities")
INDIA_FEEDS = ("markets", "stocks", "economy")
COMPANY_FEEDS = ("stocks-news", "stocks", "markets", "company", "industry")
GOOGLE = "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en"
FEED_TTL_S = 900          # ET section feeds: 15 minutes
GOOGLE_TTL_S = 1800       # per-company site search: 30 minutes (DESIGN §10.2 "news 30 min")
FETCH_TIMEOUT_S = 15

# ET hosts: the main site, the mobile host and the ET verticals (auto., energy., retail. ...): one publisher.
_ET_HOST = re.compile(r"(?:^|\.)economictimes\.(?:indiatimes\.)?com$", re.I)
_MSID = re.compile(r"/(?:articleshow|slideshow|videoshow|liveblog|photostory|podcast)/(\d{5,})\.cms", re.I)
# not news: ET tag / topic pages, quote pages, keyword pages whose words are joined by '+'
ET_JUNK = re.compile(r"\|\s*Tag\s*\||\|\s*Author\s*\||\|\s*ET$| - Tag$|^Stories by |^[^\s]*[A-Za-z]\+[A-Za-z][^\s]*(?:\s|$)|"
                     r"^Business News Live, Share Market News|\bLatest News,? (?:Photos|Videos)\b|"
                     r"\bstock price live\b|\bshare price live\b|\bshare price today\b|\bstock price today\b|"
                     r"\bshare price\s*$|\bstock price\s*$|\bshare price target\s*$", re.I)
# keyword / hub pages: a title in all capitals or all lower case, or just a company name ("Mahindra & Mahindra Ltd.")
_HUB_TITLE = re.compile(r"^[A-Z0-9&\-.,'’ ]+$|^[a-z0-9&\-.,'’ ]+$|^[A-Z][\w&.\-'’ ]{1,60}\s(?:Ltd\.?|Limited)$")


# ====================================================================== small helpers

def is_et_host(host):
    return bool(host) and bool(_ET_HOST.search(host.strip().lower().rstrip(".")))


def _host(url):
    try:
        return (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def canonical_id(url, guid=None):
    """A stable id for dedupe: "et:<msid>" for an ET article, "gn:<id>" for a Google News article link,
    else the URL without query / fragment, host lower-cased (m.economictimes.com -> economictimes.indiatimes.com)."""
    for u in (url, guid):
        if not u:
            continue
        m = _MSID.search(u)
        if m and (is_et_host(_host(u)) or not _host(u)):
            return "et:" + m.group(1)
    u = (url or guid or "").strip()
    if not u:
        return ""
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return u
    host = (p.hostname or "").lower()
    if host == "news.google.com" and "/articles/" in p.path:
        return "gn:" + p.path.rsplit("/", 1)[-1]
    if not host and guid and not url:
        return "guid:" + u
    if host in ("m.economictimes.com", "economictimes.com", "www.economictimes.com"):
        host = ET_SITE
    return "https://%s%s" % (host, p.path.rstrip("/")) if host else u


def title_key(title):
    """Normalized title for dedupe: lower case, HTML entities and curly quotes folded, punctuation dropped."""
    t = html.unescape(title or "").lower().replace("’", "'").replace("‘", "'").replace("​", "")
    t = re.sub(r"\s+-\s+(?:the economic times|et [a-z]+(?: ?world)?|economictimes|[a-z.]*economictimes[a-z.]*)$", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return t[:140]


def is_junk(title):
    """ET tag pages, keyword pages and quote pages are not news."""
    from nsetrader import newsscore
    t = (title or "").strip()
    if not t or ET_JUNK.search(t) or newsscore.QUOTE_PAGE.search(t) or newsscore.SEO_PAGE.search(t):
        return True
    return bool(_HUB_TITLE.match(t)) and len(t.split()) >= 1


def search_terms(name, code=None):
    """The company's name, then the market nicknames in newsscore.ALIASES ("RIL", "Airtel"), then a short
    all-letter NSE code ("TCS", "ITC"): ET headlines often use the short form."""
    from nsetrader import newsscore
    terms = [name] if name else []
    for a in newsscore.ALIASES.get(code or "", []):
        if a not in terms:
            terms.append(a)
    if code and re.fullmatch(r"[A-Z]{3,5}", code) and code not in terms and not name == code:
        terms.append(code)
    return terms or [code]


def google_site_query(name, code=None, days=30):
    """'"<Company Name>" OR "<alias>" site:economictimes.indiatimes.com when:<days>d' (search_terms)."""
    terms = search_terms(name, code)
    q = " OR ".join('"%s"' % t for t in terms if t)
    return '%s site:%s when:%dd' % (q, ET_SITE, max(1, int(days)))


def google_site_url(name, code=None, days=30):
    return GOOGLE % urllib.parse.quote_plus(google_site_query(name, code, days))


def feed_url(name):
    return ET_HOME + FEEDS[name][0]


def _now_utc(now):
    from nsetrader import newsscore
    return newsscore._as_now(now).astimezone(UTC)


# ====================================================================== fetching (cache writes are best effort)

def _validate_rss(raw):
    ET.fromstring(raw)


def fetch_cached(url, key, ttl, validate=_validate_rss, timeout=FETCH_TIMEOUT_S, session=None):
    """Bytes through nsetrader.net's disk cache (stale copy on a network error). A cache that cannot be
    written (read-only disk) never fails the request: the answer is fetched and returned uncached."""
    def produce():
        raw = net.fetch(url, timeout=timeout, retries=1, session=session)
        if validate is not None:
            validate(raw)
        return raw
    try:
        return net.cached(key, ttl, produce, stale_on_error=True)
    except OSError:
        return produce()


def _key(prefix, url):
    return "%s/%s" % (prefix, hashlib.sha1(url.encode("utf-8")).hexdigest()[:20])


def _why(exc):
    if isinstance(exc, net.RateLimited):
        return "HTTP 429 (rate limited) from %s" % (exc.host or "the server")
    if isinstance(exc, ET.ParseError):
        return "the answer is not valid RSS (%s)" % exc
    return str(exc) or exc.__class__.__name__


# ====================================================================== parsing

def _local(tag_name):
    return tag_name.rsplit("}", 1)[-1]


def _child(el, name):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _ctext(el, name):
    c = _child(el, name)
    return (c.text or "").strip() if c is not None else ""


def _plain(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def parse_feed(payload, *, origin, feed=None, ticker=None):
    """ET section RSS (origin "et-rss") or a Google News site search (origin "google-site") -> items.

    Item: {"id" (canonical), "canonical", "source": "The Economic Times", "publisher" ("The Economic Times",
    "ET Auto"...), "host", "kind": "headline", "ticker", "title", "summary", "link", "time" (aware UTC),
    "origin", "feed"}. Google titles lose their " - <publisher>" suffix; items whose <source url> host is
    not an ET host get "host_ok": False (the caller drops them)."""
    from nsetrader import newsscore
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise newsscore.NewsError("RSS is not valid XML: %s" % exc)
    out = []
    for it in root.iter("item"):
        title = _plain(_ctext(it, "title"))
        link = _ctext(it, "link")
        guid = _ctext(it, "guid")
        src = _child(it, "source")
        publisher = (src.text or "").strip() if src is not None else ""
        src_url = (src.get("url") or "") if src is not None else ""
        if origin == "google-site":
            host = _host(src_url)
            if publisher and title.endswith(" - " + publisher):
                title = title[:-len(publisher) - 3].rstrip()
            summary = ""   # Google's description is the title again plus a link
        else:
            host = _host(link) or ET_SITE
            publisher = publisher or ET_SOURCE
            summary = _plain(_ctext(it, "description"))
        low = publisher.lower()
        if low in ("economictimes.indiatimes.com", "m.economictimes.com", "economictimes.com", ""):
            publisher = ET_SOURCE
        elif low.endswith(".economictimes.indiatimes.com"):          # "supplychain.economictimes..." -> "ET Supplychain"
            publisher = "ET " + low.split(".", 1)[0].title()
        cid = canonical_id(link, guid)
        out.append({"id": cid, "canonical": cid, "source": ET_SOURCE, "publisher": publisher, "host": host,
                    "host_ok": is_et_host(host), "kind": "headline", "ticker": ticker, "title": title,
                    "summary": summary, "link": link, "time": newsscore.parse_time(_ctext(it, "pubDate")),
                    "origin": origin, "feed": feed})
    return out


def dedupe_items(items, counts=None):
    """First copy wins: same canonical id, same guid/link, or the same normalized title. Filings are only
    merged on their id (NSE titles such as "Copy of Newspaper Publication" repeat legitimately)."""
    seen, out = set(), []
    n = 0
    for it in items:
        keys = [k for k in (it.get("canonical") or it.get("id"), it.get("link")) if k]
        if it.get("kind") != "filing":
            tk = title_key(it.get("title"))
            if tk:
                keys.append("t:" + tk)
        if any(k in seen for k in keys):
            n += 1
            continue
        seen.update(keys)
        out.append(it)
    if counts is not None:
        counts["duplicate"] = counts.get("duplicate", 0) + n
    return out


def _window(items, now_utc, hours, counts):
    cutoff = now_utc - _dt.timedelta(hours=hours)
    ahead = now_utc + _dt.timedelta(minutes=10)
    out = []
    for it in items:
        t = it.get("time")
        if t is not None and (t < cutoff or t > ahead):
            counts["outside_window"] = counts.get("outside_window", 0) + 1
            continue
        out.append(it)
    return out


def _clean(items, counts):
    out = []
    for it in items:
        if not it.get("host_ok", True):
            counts["other_host"] = counts.get("other_host", 0) + 1
            continue
        if is_junk(it.get("title")):
            counts["junk"] = counts.get("junk", 0) + 1
            continue
        out.append(it)
    return out


def public_item(it):
    """An item as plain JSON (IST ISO time)."""
    d = {k: v for k, v in it.items() if k not in ("host_ok",)}
    t = it.get("time")
    d["published"] = t.astimezone(IST).isoformat() if isinstance(t, _dt.datetime) else None
    d.pop("time", None)
    d["url"] = it.get("link")
    return d


# ====================================================================== the section feeds

def _fetch_feed(name, timeout=FETCH_TIMEOUT_S, fetch=None):
    url = feed_url(name)
    if fetch is not None:
        return fetch(url)
    return fetch_cached(url, _key("news/et-feed", url), FEED_TTL_S, timeout=timeout)


def market_items(feeds, *, hours=24, now=None, timeout=FETCH_TIMEOUT_S, workers=4, fetch=None):
    """ET section feeds -> {"items" (deduped, newest first, internal: time is a datetime), "feeds": [...],
    "counts", "notes"}. Feeds are fetched in parallel (each cached 15 min); a failed feed is a note.
    fetch: optional callable(url) -> bytes used instead of the cached network fetch (trader-news --offline)."""
    now_utc = _now_utc(now)
    feeds = [f for f in feeds if f in FEEDS]
    got, errs, took = {}, {}, {}

    def one(name):
        t0 = time.time()
        try:
            return name, _fetch_feed(name, timeout=timeout, fetch=fetch), None, time.time() - t0
        except Exception as exc:  # fail soft per feed
            return name, None, _why(exc), time.time() - t0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(feeds) or 1))) as pool:
        for name, raw, err, dt_s in pool.map(one, feeds):
            took[name] = dt_s
            if err:
                errs[name] = err
            else:
                got[name] = raw
    items, rows, notes = [], [], []
    counts = {}
    for name in feeds:
        row = {"name": name, "label": FEEDS[name][1], "url": feed_url(name), "ok": name in got, "items": 0,
               "error": errs.get(name), "seconds": round(took.get(name, 0.0), 2)}
        if name in got:
            try:
                parsed = parse_feed(got[name], origin="et-rss", feed=name)
                row["items"] = len(parsed)
                items += parsed
            except Exception as exc:
                row.update(ok=False, error=_why(exc))
        if row["error"]:
            notes.append("ET %s feed could not be read: %s" % (FEEDS[name][1], row["error"]))
        rows.append(row)
    items = _window(_clean(items, counts), now_utc, hours, counts)
    items = dedupe_items(items, counts)
    items.sort(key=lambda i: i.get("time") or now_utc, reverse=True)
    return {"items": items, "feeds": rows, "counts": counts, "notes": notes}


def market_headlines(kind="india", *, hours=24, now=None, limit=80, timeout=FETCH_TIMEOUT_S):
    """World or India market headlines from ET's section feeds (WORLD_FEEDS / INDIA_FEEDS), newest first."""
    if kind not in ("india", "world"):
        raise ValueError("kind must be 'india' or 'world'")
    res = market_items(WORLD_FEEDS if kind == "world" else INDIA_FEEDS, hours=hours, now=now, timeout=timeout)
    res["items"] = res["items"][:limit]
    res.update(kind=kind, source=ET_SOURCE, hours=hours, as_of=_now_utc(now).astimezone(IST).isoformat())
    return res


# ====================================================================== one company

def company_news(symbol, *, days=30, now=None, name=None, feeds=COMPANY_FEEDS, google=True,
                 timeout=FETCH_TIMEOUT_S, matcher=None, market=None, fetch=None, hours=None):
    """One company's ET headlines over `days`: the site-restricted Google News RSS (per company) plus the ET
    section feeds (market-wide, cached 15 min, shared by every symbol) filtered to items that name it.

    Kept: ET hosts only, not tag / quote / keyword pages, inside the window, naming the company
    (newsscore.company_matcher: name, NSE code, guarded aliases; section-feed items on the title, Google
    items on the title), one copy per canonical URL / normalized title (the direct ET link wins over the
    Google redirect). `market` may pass an already-fetched market_items() result; `fetch` a callable(url)
    -> bytes instead of the cached network fetch; `hours` narrows the window below `days` (trader-news).
    -> {"symbol", "name", "source", "query", "items", "sources": [...], "counts", "notes", "available"}"""
    from nsetrader import newsscore
    sym = symbols.normalize(symbol)
    code = symbols.nse_code(sym)
    now_utc = _now_utc(now)
    days = max(1, int(days))
    win_h = float(hours) if hours else days * 24.0
    m = matcher or newsscore.company_matcher(sym, name)
    nm = m.name
    query = google_site_query(nm, code, days)
    counts, notes, sources = {}, [], []

    def g():
        url = GOOGLE % urllib.parse.quote_plus(query)
        if fetch is not None:
            return fetch(url)
        return fetch_cached(url, _key("news/et-google", url), GOOGLE_TTL_S, timeout=timeout)

    raw_g, err_g = None, None
    mk = market
    with ThreadPoolExecutor(max_workers=2) as pool:
        fg = pool.submit(g) if google else None
        fm = pool.submit(market_items, feeds, hours=win_h, now=now_utc, timeout=timeout, fetch=fetch) \
            if (mk is None and feeds) else None
        if fg is not None:
            try:
                raw_g = fg.result()
            except Exception as exc:
                err_g = _why(exc)
        if fm is not None:
            try:
                mk = fm.result()
            except Exception as exc:
                mk = {"items": [], "feeds": [], "counts": {}, "notes": ["ET section feeds failed: %s" % _why(exc)]}

    direct = []
    if mk is not None:
        ok_feeds = [f for f in mk.get("feeds", []) if f.get("ok")]
        for it in _window(mk.get("items", []), now_utc, win_h, {}):
            if m(it.get("title") or ""):
                c = dict(it, ticker=sym, mentions=[sym])
                direct.append(c)
        sources.append({"name": "The Economic Times section feeds", "ok": bool(ok_feeds) or not mk.get("feeds"),
                        "items": len(direct), "feeds": [f["name"] for f in ok_feeds],
                        "error": "; ".join(f["error"] for f in mk.get("feeds", []) if f.get("error")) or None})
    heads = []
    if google:
        if raw_g is not None:
            try:
                parsed = parse_feed(raw_g, origin="google-site", ticker=sym)
                counts["fetched"] = len(parsed)
                for it in _window(_clean(parsed, counts), now_utc, win_h, counts):
                    if not m("%s %s" % (it["title"], it.get("summary") or "")):
                        counts["off_topic"] = counts.get("off_topic", 0) + 1
                        continue
                    it["mentions"] = [sym]
                    heads.append(it)
                sources.append({"name": "The Economic Times (Google News site search)", "ok": True,
                                "items": len(parsed), "kept": len(heads), "error": None, "query": query})
            except newsscore.NewsError as exc:
                err_g = str(exc)
        if err_g:
            sources.append({"name": "The Economic Times (Google News site search)", "ok": False, "items": 0,
                            "kept": 0, "error": err_g, "query": query})
            notes.append("ET headlines (site search) could not be read: %s" % err_g)
    items = dedupe_items(direct + heads, counts)
    items.sort(key=lambda i: i.get("time") or now_utc, reverse=True)
    for k, label in (("other_host", "not from an ET host"), ("junk", "ET tag, keyword or quote pages"),
                     ("off_topic", "results that do not name %s" % nm),
                     ("outside_window", "older than %s (or after the clock)" % (
                         "%d days" % days if not hours else "%g hours" % win_h)),
                     ("duplicate", "copies of the same story (same link or title)")):
        if counts.get(k):
            notes.append("skipped %d %s" % (counts[k], label))
    available = any(s.get("ok") for s in sources)
    return {"symbol": sym, "name": nm, "source": ET_SOURCE, "query": query, "items": items, "sources": sources,
            "counts": counts, "notes": notes, "available": available,
            "as_of": now_utc.astimezone(IST).isoformat()}


# ====================================================================== the seen-store

def item_keys(it):
    """Keys that identify an item across feeds: canonical id, normalized title (headlines only) and the
    trader-news legacy fingerprint (sha1 of the id), so an existing state file keeps working."""
    keys = []
    iid = it.get("canonical") or it.get("id") or ""
    if iid:
        keys.append("u:" + hashlib.sha1(iid.encode("utf-8")).hexdigest()[:16])
    if it.get("kind") != "filing":
        tk = title_key(it.get("title"))
        if tk:
            keys.append("t:" + hashlib.sha1(tk.encode("utf-8")).hexdigest()[:16])
    if it.get("id"):
        keys.append(hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16])
    return keys


class SeenStore(object):
    """{"seen": {key: first-seen IST ISO}, "last_check": ISO} on disk (default .cache/news/seen.json through
    nsetrader.net.cache_path, so $NSETRADER_CACHE / Vercel's /tmp is honoured). Reads and writes are best
    effort: a missing, corrupt or read-only file never fails a request. Keys expire after keep_days."""

    def __init__(self, path=None, keep_days=30):
        self.path = path
        self.keep_days = keep_days
        self._lock = threading.Lock()
        self.state = {}
        self.load()

    def _path(self):
        if self.path:
            return self.path
        try:
            return net.cache_path("news", "seen.json")
        except OSError:
            return None

    def load(self):
        p = self._path()
        st = {}
        if p:
            try:
                with open(p, encoding="utf-8") as fh:
                    st = json.load(fh)
            except (OSError, ValueError):
                st = {}
        if not isinstance(st, dict):
            st = {}
        st.setdefault("seen", {})
        self.state = st
        return st

    def is_seen(self, it):
        seen = self.state.get("seen", {})
        return any(k in seen for k in item_keys(it))

    def mark(self, items, now=None):
        stamp = _now_utc(now).astimezone(IST).isoformat()
        with self._lock:
            seen = self.state.setdefault("seen", {})
            for it in items:
                for k in item_keys(it):
                    seen.setdefault(k, stamp)
            self.state["last_check"] = stamp
            self.prune(now)

    def prune(self, now=None):
        from nsetrader import newsscore
        cutoff = _now_utc(now) - _dt.timedelta(days=self.keep_days)
        seen = self.state.get("seen", {})
        keep = {}
        for k, v in seen.items():
            t = newsscore.parse_time(v) if isinstance(v, str) else None
            if t is None or t >= cutoff:
                keep[k] = v
        self.state["seen"] = keep

    def new_only(self, items):
        return [it for it in items if not self.is_seen(it)]

    def save(self):
        """True when written. Never raises."""
        p = self._path()
        if not p:
            return False
        try:
            d = os.path.dirname(p)
            if d:
                os.makedirs(d, exist_ok=True)
            net.write_atomic(p, json.dumps(self.state, indent=2) + "\n")
            return True
        except OSError:
            return False
