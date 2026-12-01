"""Optional headlines for nsetrader.us: one source, Nasdaq's per-symbol RSS feed.

trader-skill's trader-news reads Yahoo's headline RSS and SEC 8-K Atom feeds. From this network on
2026-12-01, feeds.finance.yahoo.com answered HTTP 429; the SEC 8-K Atom feed answered 200 but took ~7 s
a company. https://www.nasdaq.com/feed/rssoutbound?symbol=<T> answered 200 (~1-3 s) with title, link,
pubDate (RFC 822, UTC), dc:creator and nasdaq:tickers, so it is the single source here. A share class
goes as BRK.B (BRK-B gets unrelated general news); items whose nasdaq:tickers do not name the stock are
dropped, since the feed pads an unknown symbol with general market news. When it fails
the news signal is simply "not available"; nothing else depends on it.

The topic tags are trader-news's KEYWORDS (MIT, (c) 2026 Jake Schincariol; see
nsetrader/us/LICENSE-trader-skill.txt). Headlines are leads, not facts, and never change a probability.

    headlines(ticker, source=None, now=None, days=7, limit=5) -> {"available","items","counts","text","source"}
    parse_rss(raw) -> [{"title","link","published" (ISO UTC),"by","tickers"}]
"""

import datetime as _dt
import email.utils
import re
import urllib.parse
import xml.etree.ElementTree as ET

from nsetrader import net
from nsetrader.us import market
from nsetrader.us.sources import Source

__all__ = ["headlines", "parse_rss", "tags", "FEED", "KEYWORDS", "CAUTION_TAGS"]

FEED = "https://www.nasdaq.com/feed/rssoutbound?symbol=%s"
CACHE_S = 15 * 60
KEYWORDS = [
    ("earnings", r"\bearnings\b|\bresults\b|\bEPS\b|\bguidance\b|\bforecast\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|price target|\boutperform\b|\bunderperform\b"),
    ("legal", r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|\bSEC charges\b|\bantitrust\b|\bjudge\b|\bcourt\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bbuyout\b|\btakeover\b|\bdeal\b"),
    ("capital", r"\bdividend\b|\bbuyback\b|\brepurchase\b|\bstock split\b|\boffering\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bresign|\bsteps down\b|\bappoint"),
    ("risk", r"\brecall\b|\bbankrupt|\bdefault\b|\bdelist|\bhack|\bbreach\b|\boutage\b"),
]
CAUTION_TAGS = ("legal", "risk")
_RX = [(t, re.compile(p, re.I)) for t, p in KEYWORDS]


def tags(title):
    return [t for t, rx in _RX if rx.search(title or "")]


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_rss(raw):
    root = ET.fromstring(raw)
    out = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        f = {}
        for ch in item:
            f.setdefault(_local(ch.tag), (ch.text or "").strip())
        pub = None
        if f.get("pubDate"):
            try:
                pub = email.utils.parsedate_to_datetime(f["pubDate"]).astimezone(_dt.timezone.utc)
            except (TypeError, ValueError):
                pub = None
        out.append({"title": re.sub(r"\s+", " ", f.get("title", "")).strip(), "link": f.get("link"),
                    "published": pub.isoformat() if pub else None, "by": f.get("creator") or None,
                    "tickers": [t for t in (f.get("tickers") or "").split(",") if t]})
    return out


def headlines(ticker, source=None, now=None, days=7, limit=5):
    source = source or Source()
    url = FEED % urllib.parse.quote(ticker, safe=".")
    res = {"available": False, "items": [], "counts": {}, "caution": [], "text": "", "source": url}
    holder = {}

    def produce():
        b = source.get(url, name="news/nasdaq-%s.xml" % ticker, timeout=20, retries=0)
        parse_rss(b)  # only cache a feed that parses
        holder["b"] = b
        return b

    try:
        if source.offline:
            raw = produce()
        else:
            try:
                raw = net.cached("us/news/nasdaq-%s.xml" % ticker.replace(".", "_"), CACHE_S, produce)
            except OSError:
                raw = holder.get("b") or produce()
        items = parse_rss(raw)
    except (net.NetError, ET.ParseError) as e:
        res["text"] = "headlines not available (%s)" % (str(e)[:120])
        return res
    cutoff = market.now_et(now).astimezone(_dt.timezone.utc) - _dt.timedelta(days=days)
    recent = []
    want = ticker.upper()
    for it in items:
        tick = {t.strip().upper().replace("/", ".").replace("-", ".") for t in it["tickers"]}
        if tick and want not in tick:
            continue  # the feed falls back to general news for a symbol it does not know
        if it["published"] and _dt.datetime.fromisoformat(it["published"]) < cutoff:
            continue
        if it["published"] and _dt.datetime.fromisoformat(it["published"]) > cutoff + _dt.timedelta(days=days, hours=1):
            continue  # stamped after `now` (a pinned clock): not seen yet
        it["tags"] = tags(it["title"])
        if it["published"]:
            it["published_et"] = market.as_et(_dt.datetime.fromisoformat(it["published"])).isoformat(timespec="minutes")
        recent.append(it)
    counts = {}
    for it in recent:
        for t in it["tags"]:
            counts[t] = counts.get(t, 0) + 1
    res.update(available=True, items=recent[:limit], counts=counts, total=len(recent),
               caution=[it["title"] for it in recent if set(it["tags"]) & set(CAUTION_TAGS)][:3])
    if not recent:
        res["text"] = "no headlines in the last %d days" % days
    else:
        top = ", ".join("%s %d" % (k, v) for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) or "untagged"
        res["text"] = "%d headline%s in the last %d days (%s)%s" % (
            len(recent), "" if len(recent) == 1 else "s", days, top,
            "; check: " + res["caution"][0] if res["caution"] else "")
    return res
