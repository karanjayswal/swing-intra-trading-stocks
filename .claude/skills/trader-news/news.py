#!/usr/bin/env python3
"""News monitor for trader-news (NSE India). Standard library + nsetrader.

Watches headlines from ONE trusted source, The Economic Times, and each
company's NSE corporate announcements (official filings) for the .NS stocks
you watch or hold, and prints only what is new since the last check, newest
first, in IST, with how far each stock is from its previous close and a flag
on anything that touches your symbols.

    python3 news.py                                  # watchlist + plan + portfolio symbols
    python3 news.py --tickers TCS.NS "M&M.NS" BAJAJ-AUTO.NS
    python3 news.py --tickers TCS.NS --all --hours 72  # everything in the last 3 days, seen or not
    python3 news.py --no-sec                         # headlines only (no NSE announcements)
    python3 news.py --no-moves                       # skip the price line per symbol
    python3 news.py --sources et,nse,google          # also the multi-outlet Google News search (old default)

Your symbols, when --tickers is not given: every hit in trader/watchlist.json
(trader-scanner), the symbol in trader/plan.json (trader-exit) and the
positions in trader/portfolio.json. Symbols are NSE symbols kept exactly as
written (a bare code gets ".NS"; ".BO" is refused).

Sources (all HTTPS through nsetrader.net, with the proxy CA bundle;
certificate checks are never turned off). Default: et,nse.
  - et      The Economic Times only (nsetrader.newsfeed): ET's section RSS feeds
            (markets/stocks, stocks news, markets, company, industry; fetched
            once per run, cached 15 min) filtered to items that name the company,
            plus one Google News search restricted to the site per symbol:
            https://news.google.com/rss/search?q="<Company Name>"+OR+"<alias>"+site:economictimes.indiatimes.com+when:<days>d&hl=en-IN&gl=IN&ceid=IN:en
            Only ET hosts are kept (economictimes.indiatimes.com, m.economictimes.com
            and ET's own sections such as ET Auto); tag, quote and keyword pages
            and items older than the window are skipped; one copy per canonical
            URL or normalized title, so a story never shows twice.
  - google  (optional, the old default) the multi-outlet Google News search:
            https://news.google.com/rss/search?q="<Company Name>"+NSE+when:<days>d&hl=en-IN&gl=IN&ceid=IN:en
            Many outlets carry the same story, which is why it is off by default.
  - nse     NSE corporate announcements (the Indian replacement for SEC 8-Ks:
            results, board meetings, dividends, orders, deals, ratings,
            management changes, exchange clarifications), via nsetrader's NSE
            cookie session:
            https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<CODE>&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY
  - yahoo   Yahoo Finance headline RSS for the .NS symbol (optional; it answers
            HTTP 429 from many Indian networks, so it is off by default):
            https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.NS&region=IN&lang=en-IN
  - The move: nsetrader.data.quote() (Moneycontrol, then the NSE
    bhavcopy), the last delayed price against the previous session's close.

Times print in IST. State: trader/state/news.json remembers what you have seen
(30 days) by canonical URL, normalized title and the item id
(nsetrader.newsfeed.item_keys), so an item shows once even when ET posts it in
two sections. Offline: --offline DIR[:DIR2...] reads gn-et-<CODE>.xml (the ET
site search), et-<feed>.xml (ET section feeds), google-<CODE>.xml,
yahoo-<CODE>.xml, nse-<CODE>.json and nsetrader price fixtures
(<SYMBOL>_5m.json.gz, <SYMBOL>_1d.json.gz) from the first DIR that has them.
The tests use it.

Headlines are leads, not facts: open the story or the filing before acting,
and treat nothing here as advice.

The feed code is shared with the app: the ET source, dedupe and seen keys in
nsetrader/newsfeed.py, the NSE parser, tags, relevance and KEYWORDS in
nsetrader/newsscore.py; this file keeps the command line, the offline reader,
the seen-state file and the output.
"""

import argparse
import contextlib
import datetime as _dt
import gzip
import hashlib
import json
import math
import os
import sys
import time
import urllib.parse

SKILL_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from nsetrader import data, market, net, newsfeed, symbols  # noqa: E402
# The feed code (URLs, RSS / NSE parsers, tags, relevance, de-duplication) lives in nsetrader.newsscore,
# shared with the app's "Analyze a stock" tab (the hosted app does not ship .claude/).
from nsetrader.newsscore import (  # noqa: E402,F401
    GOOGLE, IMPORTANT_NSE, KEYWORDS, NAME_SUFFIX, NSE_ANN, NSE_SOURCE, QUOTE_PAGE, NewsError, _KW, company_name,
    dedupe, google_query, google_url, keep_relevant, mention_patterns, nse_url, parse_nse, parse_nse_time,
    parse_rss, parse_time, tag, to_ist)

IST = market.IST
UTC = _dt.timezone.utc
YAHOO = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=IN&lang=en-IN"
KEEP_DAYS = 30
MOVE_PCT = 3.0  # a stock this far from its previous close is flagged as moving
DEFAULT_SOURCES = ("et", "nse")
ALL_SOURCES = ("et", "nse", "google", "yahoo")
ET_LABEL = "ET"                 # The Economic Times, in the text output
FILING_LABEL = "NSE filing"     # the company's own disclosure, not news

# ---------------------------------------------------------------- time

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


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """GET through nsetrader.net (or read <DIR>/<name> offline; DIR may list several folders joined by
    os.pathsep, the first that has the file wins). Polite pause between requests."""

    def __init__(self, offline=None, pause=0.3):
        self.offline = offline
        self.pause = pause
        self._last = 0.0

    def dirs(self):
        return [d for d in (self.offline or "").split(os.pathsep) if d]

    def get(self, url, name, session=None):
        if self.offline:
            for d in self.dirs():
                path = os.path.join(d, name)
                for p in (path, path + ".gz"):
                    if os.path.isfile(p):
                        with open(p, "rb") as fh:
                            raw = fh.read()
                        return gzip.decompress(raw) if p.endswith(".gz") else raw
            raise NewsError("offline: no file %s" % os.path.join(self.dirs()[0] if self.dirs() else "", name))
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


    def et_fetch(self, code=None):
        """A fetch(url) -> bytes for nsetrader.newsfeed when offline: ET section feeds -> et-<feed>.xml, the
        ET site search -> gn-et-<CODE>.xml. None online (newsfeed then uses its cached network fetch)."""
        if not self.offline:
            return None

        def fetch(url):
            for feed in newsfeed.FEEDS:
                if url == newsfeed.feed_url(feed):
                    return self.get(url, "et-%s.xml" % feed)
            return self.get(url, "gn-et-%s.xml" % code)
        return fetch


def yahoo_url(sym):
    return YAHOO % urllib.parse.quote(sym, safe=".-")


def fingerprint(it):
    """The legacy key (sha1 of the id); newsfeed.item_keys adds the canonical URL and normalized title."""
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


def seen_keys(it):
    return newsfeed.item_keys(it)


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
    market_et = None
    if "et" in sources:
        market_et = newsfeed.market_items(newsfeed.COMPANY_FEEDS, hours=hours, now=now, fetch=fetcher.et_fetch())
        for f in market_et.get("feeds", []):
            if f.get("error") and not (fetcher.offline and "no file" in f["error"]):
                errors.append("The Economic Times %s feed: %s" % (f["label"], f["error"]))
    for t in sorted(watch):
        code = symbols.nse_code(t)
        if "et" in sources:
            cn = newsfeed.company_news(t, days=max(1, int(math.ceil(hours / 24.0))), hours=hours, now=now,
                                       name=watch.get(t), market=market_et, fetch=fetcher.et_fetch(code))
            for src in cn["sources"]:
                err = src.get("error")
                if err and src["name"].endswith("site search") and not (fetcher.offline and "no file" in err):
                    errors.append("The Economic Times for %s: %s" % (t, err))
            for n in cn["notes"]:
                if n.startswith("skipped ") and "older than" not in n:
                    errors.append("%s: %s" % (t, n))
            items += cn["items"]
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
        it["new"] = not any(k in seen for k in seen_keys(it))
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = to_ist(now).isoformat()
    for it in items:
        for k in seen_keys(it):
            seen.setdefault(k, stamp)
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
        label = FILING_LABEL if it.get("kind") == "filing" else \
            ET_LABEL if it["source"] == newsfeed.ET_SOURCE else it["source"]
        out.append("%s %s  %-14s %-13s %s" % (mark, when, who, label, it["title"]))
        extra = []
        if it.get("publisher") and it["publisher"] != newsfeed.ET_SOURCE:
            extra.append("via " + it["publisher"])
        if it["tags"]:
            extra.append("tags: " + ", ".join(it["tags"]))
        extra.append(it["link"])
        out.append("      " + "  ".join(e for e in extra if e))
    for e in errors:
        out.append("note: %s" % e)
    out.append("Checked %s. Headlines from The Economic Times; NSE filings are the company's own disclosures. "
               "Headlines are leads, not facts; open the story or the NSE filing before acting. "
               "Not investment advice." % ist_text(now))
    return "\n".join(out) + "\n"


def _json_ready(items):
    out = []
    for it in items:
        d = {k: v for k, v in it.items() if k != "host_ok"}
        d["time"] = to_ist(it["time"]).isoformat() if it["time"] else None
        if it.get("kind") == "filing":
            d["label"] = FILING_LABEL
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
                    help="comma list of et, nse, google, yahoo (default et,nse: The Economic Times + NSE filings)")
    ap.add_argument("--forms", default="", help="only these NSE announcement categories, comma separated "
                                                "(e.g. \"Outcome of Board Meeting,Dividend\"); default all")
    ap.add_argument("--no-sec", "--no-filings", dest="no_filings", action="store_true",
                    help="headlines only, no NSE announcements (--no-sec is the old name)")
    ap.add_argument("--no-moves", action="store_true", help="skip the price line per symbol")
    ap.add_argument("--move-pct", type=float, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--user-agent", help=argparse.SUPPRESS)  # SEC only; not used for NSE
    ap.add_argument("--config", default="trader/config.json", help=argparse.SUPPRESS)
    ap.add_argument("--offline", metavar="DIR", help="read captured files from DIR (several: DIR%sDIR2)" % os.pathsep)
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
        print("news: unknown source %s (use et, nse, google, yahoo)" % ", ".join(bad), file=sys.stderr)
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
