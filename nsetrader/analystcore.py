"""What analysts say about one stock, gathered from free sites: the market-neutral core (docs/design/analysts.md).

Used by nsetrader.analysts (NSE, rupees) and nsetrader.us.analysts (US, dollars). It imports only nsetrader.net,
nsetrader.env and nsetrader.gemini, so the US package can use it without importing an NSE module (the NSE /
US isolation of docs/design/us.md §1 stays one-way: NSE modules never import nsetrader.us).

    stance_of(rating) -> "favor" | "neutral" | "against" | None     Buy/Outperform/Overweight/Accumulate -> favor ...
    firm_key(name) / firm_name(name)                               "J.P. Morgan", "JP MORGAN SECUR" -> one firm
    merge_views(views, now, max_age_days=365) -> [view]           one view per firm: its latest
    tally(views) / indicator(named, consensus)                     how many are in favour and how many against
    targets(views, last_price)                                     median / low / high target, implied move
    parse_js(text) / stockanalysis_parse(html, currency)           StockAnalysis.com's embedded page data
    google_news(get, query, region) -> [item]                      Google News RSS (every publisher)
    read(...) -> {"summary", "headline_calls", "engine", ...}      Gemini reads the headlines and sums up; rules without
    build_block(...) -> dict                                       the block the analysis pages show

A view (one firm's call): {"firm", "analyst", "rating", "stance", "action", "target", "prev_target", "date" (ISO),
"source", "url", "title", "kind": "rating" | "report" | "headline" | "quant"}. A consensus row (a site's count of
analysts): {"source", "provider", "n", "strong_buy", "buy", "hold", "sell", "strong_sell", "favor", "neutral",
"against", "label", "target_mean", "target_low", "target_high", "as_of", "url", "note"}.

Sources are switched with NSETRADER_ANALYST_SOURCES (default "all"; "-finviz,-trendlyne" turns two off; a plain
list such as "nasdaq,headlines" keeps only those). Each source's terms are noted in docs/design/analysts.md; the
owner chose to keep them all on (2026-12-02).

Honesty: this is what analysts published, collected from public pages and headlines. It is not a full
consensus, not a forecast, and it never changes a probability (DESIGN §10.1). Gemini only reads and sums up the
items it is given; without a key (or on any failure) the rules below read them and say so.
"""

import datetime as _dt
import email.utils
import hashlib
import html as _html
import json
import re
import statistics
import urllib.parse
import xml.etree.ElementTree as ET

from nsetrader import env, gemini, net

__all__ = ["stance_of", "firm_key", "firm_name", "merge_views", "tally", "indicator", "targets", "parse_js",
           "stockanalysis_parse", "google_news", "read", "build_block", "enabled", "source_ids", "NOTE",
           "GOOGLE_NEWS", "STANCES", "MIN_ANALYSTS"]

STANCES = ("favor", "neutral", "against")
MIN_ANALYSTS = 10                 # the user's ask: at least 10 analysts' views
MAX_AGE_D = 365                   # a firm's call older than a year is dropped
STALE_D = 180                     # older than this is shown as "older"
HEADLINE_DAYS = 90
NOTE = ("What analysts published, gathered from free sites and headlines: not a full consensus and not a "
        "forecast. It never changes a probability.")
GOOGLE_NEWS = {
    "IN": "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en",
    "US": "https://news.google.com/rss/search?q=%s&hl=en-US&gl=US&ceid=US:en",
}
GEMINI_TIMEOUT_S = 25
MAX_HEADLINES = 45
MAX_VIEWS_TO_GEMINI = 40

# politeness: one request a second to the HTML sites (shared by every thread, nsetrader.net)
for _host, _gap in (("stockanalysis.com", 1.0), ("finviz.com", 1.0), ("trendlyne.com", 1.0),
                    ("www.tickertape.in", 0.5), ("api.tickertape.in", 0.5), ("quote-feed.zacks.com", 0.5)):
    if net.min_interval(_host) == net.DEFAULT_MIN_INTERVAL:
        net.set_min_interval(_host, _gap)


# ====================================================================== which sources are on

def source_ids(env_value=None):
    """The NSETRADER_ANALYST_SOURCES setting as (mode, set): ("all", {disabled}) or ("only", {enabled})."""
    raw = env.get("NSETRADER_ANALYST_SOURCES", "") if env_value is None else env_value
    parts = [p.strip().lower() for p in re.split(r"[,\s]+", raw or "") if p.strip()]
    if not parts or parts == ["all"]:
        return "all", set()
    if parts in (["none"], ["off"], ["0"]):
        return "only", set()
    if all(p.startswith("-") for p in parts):
        return "all", {p[1:] for p in parts}
    return "only", {p.lstrip("+") for p in parts if not p.startswith("-")}


def enabled(source_id, env_value=None):
    mode, ids = source_ids(env_value)
    return source_id not in ids if mode == "all" else source_id in ids


# ====================================================================== ratings -> stance

_ARROW = re.compile(r"\s*(?:→|->|&rarr;|=>|›|»)\s*")
_AGAINST = re.compile(r"\bstrong[- ]?sell\b|\bsell\b|\bunder[- ]?perform|\bunder[- ]?weight|\breduce\b|\bnegative\b|"
                      r"\bunderperformer\b|\bavoid\b|\bexit\b|\bbearish\b", re.I)
_NEUTRAL = re.compile(r"\bhold\b|\bneutral\b|\bequal[- ]?weight|\bmarket[- ]?perform\b|\bsector[- ]?perform\b|"
                      r"\bpeer[- ]?perform\b|\bin[- ]?line\b|\bsector[- ]?weight\b|\bmarket[- ]?weight\b|\bperform\b|"
                      r"\bmixed\b|\bfairly valued\b|\bwait\b", re.I)
_FAVOR = re.compile(r"\bstrong[- ]?buy\b|\bbuy\b|\bout[- ]?perform|\bover[- ]?weight|\baccumulate\b|\badd\b|"
                    r"\bpositive\b|\btop pick\b|\bconviction\b|\bbullish\b|\blong[- ]term buy\b|\bspeculative buy\b", re.I)


def stance_of(rating):
    """A rating word -> favor / neutral / against (None when it is not a rating). "Hold → Buy" reads the new one."""
    if not rating:
        return None
    s = str(rating)
    parts = [p for p in _ARROW.split(s) if p.strip()]
    s = parts[-1] if parts else s
    s = s.replace("&amp;", "&").strip()
    # "Market Outperform" must not read as "Market Perform"; "Underperform" before "perform"
    if _AGAINST.search(s):
        return "against"
    if _FAVOR.search(s):
        return "favor"
    if _NEUTRAL.search(s):
        return "neutral"
    return None


_ACTION_WORD = re.compile(r"^(?:up|down)grade[sd]?$|^initiat\w*$|^maintain\w*$|^reiterat\w*$|^target\b", re.I)


def clean_rating(rating):
    """'Hold &rarr; Buy' -> 'Buy'; 'buy' -> 'Buy'; keeps 'Equal-Weight'."""
    if not rating:
        return None
    parts = [p for p in _ARROW.split(str(rating).replace("&amp;", "&")) if p.strip()]
    s = (parts[-1] if parts else str(rating)).strip().strip("'\"‘’")
    if not s or _ACTION_WORD.match(s):        # "Downgrade" is what the firm did, not its rating
        return None
    return s if any(c.isupper() for c in s[1:]) else s[:1].upper() + s[1:]


def old_rating(rating):
    parts = [p for p in _ARROW.split(str(rating or "").replace("&amp;", "&")) if p.strip()]
    return parts[0].strip() if len(parts) >= 2 else None


# ====================================================================== firm names

# canonical -> regex: the same firm as the sites spell it ("JP MORGAN SECUR" is Nasdaq's 15-character cut)
FIRMS = [
    ("JPMorgan", r"j\.?\s?p\.?\s?morgan|jpmorgan|jp morgan"), ("Goldman Sachs", r"goldman"),
    ("Morgan Stanley", r"morgan stanley"), ("BofA Securities", r"\bb ?of ?a\b|bank of america|\bbofa\b|merrill"),
    ("Citi", r"\bciti(?:group|bank)?\b"), ("Wells Fargo", r"wells fargo"), ("Barclays", r"barclays"),
    ("UBS", r"\bubs\b"), ("Deutsche Bank", r"deutsche"), ("Bernstein", r"bernste|sanford"), ("Jefferies", r"jefferies"),
    ("Evercore ISI", r"evercore"), ("TD Cowen", r"\bcowen\b|td cowen"), ("KeyBanc", r"keybanc|key banc"),
    ("Piper Sandler", r"piper"), ("Raymond James", r"raymond james"), ("Wedbush", r"wedbush"),
    ("Needham", r"needham"), ("Oppenheimer", r"oppenheimer"), ("Rosenblatt", r"rosenblatt"),
    ("Loop Capital", r"loop capital"), ("Monness Crespi Hardt", r"monness"), ("Canaccord Genuity", r"canaccord"), ("Cantor Fitzgerald", r"cantor"), ("Craig-Hallum", r"craig[- ]hallum"),
    ("William Blair", r"william blair"), ("Bank of Montreal", r"bank of montreal"),
    ("Baird", r"\bbaird\b"), ("D.A. Davidson", r"davidson"), ("Edward Jones", r"edward jones"),
    ("Truist", r"truist"), ("Mizuho", r"mizuho"), ("BMO Capital", r"\bbmo\b"), ("RBC Capital", r"\brbc\b"),
    ("Stifel", r"stifel"), ("HSBC", r"\bhsbc\b"), ("Nomura", r"nomura"),
    ("Macquarie", r"macquarie"), ("CLSA", r"\bclsa\b"), ("Daiwa", r"daiwa"), ("BNP Paribas Exane", r"bnp paribas exane|\bexane\b"),
    ("Rothschild & Co Redburn", r"rothschild|redburn"), ("DZ Bank", r"dz bank"), ("China Renaissance", r"china renaissance"),
    ("Tigress Financial", r"tigress"), ("Maxim Group", r"maxim group"), ("Melius Research", r"melius"),
    ("Guggenheim", r"guggenheim"), ("Zacks", r"\bzacks\b"),
    ("Morningstar", r"morningstar"), ("Phillip Securities", r"phillip (?:securities|capital)|phillipcapital"),
    ("Fundamental Research", r"fundamental res"), ("Erste Group", r"erste"), ("Argus", r"\bargus\b"),
    ("CFRA", r"\bcfra\b"), ("Moffett Nathanson", r"moffett"),
    # India
    ("Motilal Oswal", r"motilal|\bmosl\b|\bmofsl\b"), ("ICICI Securities", r"icici sec|icici direct|\bi-sec\b"),
    ("HDFC Securities", r"hdfc sec"), ("Kotak Institutional Equities", r"\bkotak\b"),
    ("Axis Securities", r"axis (?:securities|capital|direct)"), ("Nuvama", r"nuvama|edelweiss"),
    ("JM Financial", r"jm financial|\bjm fin\b"), ("IIFL", r"\biifl\b"), ("Emkay", r"\bemkay\b"),
    ("Ambit", r"\bambit\b"), ("Elara", r"\belara\b"), ("Anand Rathi", r"anand rathi"),
    ("Prabhudas Lilladher", r"prabhudas"), ("Sharekhan", r"sharekhan|mirae asset sharekhan"),
    ("Geojit", r"geojit"), ("Centrum", r"centrum"), ("Dolat Capital", r"dolat"), ("Equirus", r"equirus"),
    ("Antique", r"\bantique\b"), ("Systematix", r"systematix"), ("SBI Securities", r"sbi sec|sbicap"),
    ("Yes Securities", r"yes sec"), ("Choice Broking", r"choice (?:broking|equity|institutional)"),
    ("InCred", r"incred"), ("Nirmal Bang", r"nirmal bang"), ("BOB Capital Markets", r"bob capital"),
    ("Religare", r"religare"), ("Ventura", r"ventura"), ("LKP Securities", r"\blkp\b"),
    ("Arihant Capital", r"arihant"), ("Monarch Networth", r"monarch"), ("Spark Capital", r"spark capital"),
    ("Asit C Mehta", r"asit c"), ("B&K Securities", r"b ?& ?k sec"), ("AUM Capital", r"aum capital"),
    ("Investec", r"investec"), ("Ashika", r"ashika"), ("KR Choksey", r"choksey"), ("Hem Securities", r"hem sec"),
    ("Angel One", r"angel (?:one|broking)"), ("SMC Global", r"smc global"), ("Bajaj Broking", r"bajaj broking"),
    ("Mehta Equities", r"mehta equities"), ("Share India", r"share india"), ("PL Capital", r"\bpl capital\b"),
]
_FIRMS = [(name, re.compile(rx, re.I)) for name, rx in FIRMS]
_SUFFIX = re.compile(r"\b(?:ltd|limited|inc|llc|plc|pvt|private|co|company|corp|corporation|the|group|global|"
                     r"securities|securit\w*|secur|sec|capital|capita|markets?|mkts?|mk|research|res|financial|"
                     r"financi\w*|services|investment|investments|equities|equity|institutional|broking|partners|"
                     r"advisors|holdings?|hld)\b", re.I)


def firm_name(name):
    """The display name of a firm ("JP MORGAN SECUR" -> "JPMorgan"); an unknown name is tidied, not invented."""
    if not name:
        return None
    s = re.sub(r"\s+", " ", str(name).replace("&amp;", "&")).strip(" .,-")
    for canon, rx in _FIRMS:
        if rx.search(s):
            return canon
    if s.isupper() and len(s) > 4:
        s = " ".join(w if len(w) <= 3 else w.title() for w in s.split())
    return s


def firm_key(name):
    """A key that is the same for every spelling of one firm."""
    n = firm_name(name)
    if not n:
        return ""
    for canon, _rx in _FIRMS:
        if canon == n:
            return re.sub(r"[^a-z0-9]", "", canon.lower())
    k = _SUFFIX.sub(" ", n.lower())
    k = re.sub(r"[^a-z0-9]", "", k)
    return k or re.sub(r"[^a-z0-9]", "", n.lower())


# ====================================================================== dates

def _date(x):
    """date | datetime | 'YYYY-MM-DD...' | 'Jun 22, 2026' | '22 Jun 2026' | epoch seconds -> date (or None)."""
    if x is None or x == "":
        return None
    if isinstance(x, _dt.datetime):
        return x.date()
    if isinstance(x, _dt.date):
        return x
    if isinstance(x, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(x), _dt.timezone.utc).date()
        except (OverflowError, OSError, ValueError):
            return None
    s = str(x).strip()
    try:
        return _dt.date.fromisoformat(s[:10])
    except ValueError:
        pass
    s = re.sub(r",?\s*(?:midnight|noon|\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?)\s*$", "", s, flags=re.I).strip(" ,")
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %b %Y", "%d %B %Y", "%m/%d/%Y", "%b. %d, %Y", "%d-%b-%Y"):
        try:
            return _dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _today(now):
    if now is None:
        return _dt.datetime.now(_dt.timezone.utc).date()
    return _date(now) or _dt.datetime.now(_dt.timezone.utc).date()


def _num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x) if x == x else None
    s = re.sub(r"[^\d.\-]", "", str(x).replace(",", ""))
    try:
        return float(s) if s not in ("", "-", ".") else None
    except ValueError:
        return None


# ====================================================================== one view per firm

KIND_RANK = {"rating": 3, "report": 3, "quant": 1, "headline": 2}


def merge_views(views, now=None, max_age_days=MAX_AGE_D):
    """Views from every source -> one per firm (its latest call; the same day prefers a structured source and a
    rating over none), newest first. Older than `max_age_days` are dropped; a missing target is filled from the
    firm's other calls within 30 days. Each kept view lists every source that carried the firm ("sources")."""
    today = _today(now)
    cutoff = today - _dt.timedelta(days=max_age_days)
    by = {}
    for v in views or []:
        if not isinstance(v, dict) or not v.get("firm"):
            continue
        d = _date(v.get("date"))
        if d is not None and (d < cutoff or d > today + _dt.timedelta(days=2)):
            continue
        key = firm_key(v["firm"])
        if not key:
            continue
        v = dict(v, firm=firm_name(v["firm"]), date=d.isoformat() if d else None)
        if v.get("stance") is None:
            v["stance"] = stance_of(v.get("rating"))
        by.setdefault(key, []).append(v)
    out = []
    for key, vs in by.items():
        vs.sort(key=lambda v: (v["date"] or "", v.get("stance") is not None, KIND_RANK.get(v.get("kind"), 0)),
                reverse=True)
        # the firm's newest RATED call; an unrated headline (a target change) only wins when nothing is rated
        rated = [v for v in vs if v.get("stance")]
        rated_src = rated[0] if rated else vs[0]
        best = dict(rated_src)
        if best.get("target") is None:          # only from a call with the same view: a Sell never borrows a Buy's target
            bd = _date(best["date"])
            for v in vs:
                vd = _date(v["date"])
                if v is rated_src or not v.get("target") or (v.get("stance") or best.get("stance")) != best.get("stance"):
                    continue
                if bd and vd and abs((bd - vd).days) <= 30:
                    best["target"] = v["target"]
                    break
        srcs = []
        for v in vs:
            if v.get("source") and v["source"] not in srcs:
                srcs.append(v["source"])
        best["sources"] = srcs
        best["calls"] = len(vs)
        d = _date(best["date"])
        best["age_days"] = (today - d).days if d else None
        best["stale"] = bool(d and (today - d).days > STALE_D)
        out.append(best)
    out.sort(key=lambda v: (v["date"] or ""), reverse=True)
    return out


def tally(views):
    """Counts of the merged views by stance."""
    c = {"n": 0, "favor": 0, "neutral": 0, "against": 0, "unrated": 0, "recent": 0}
    for v in views or []:
        st = v.get("stance")
        if st in STANCES:
            c[st] += 1
            c["n"] += 1
            if not v.get("stale"):
                c["recent"] += 1
        else:
            c["unrated"] += 1
    return c


def _label(favor, neutral, against):
    n = favor + neutral + against
    if n < 3:
        return "Too few views", "none"
    f, a = favor / float(n), against / float(n)
    if f >= 0.75 and a <= 0.10:
        return "Strongly in favour", "up"
    if a >= 0.6 and f <= 0.15:
        return "Strongly against", "down"
    if f >= 0.55 and f > 2 * a:
        return "Mostly in favour", "up"
    if a >= 0.45 and a > f:
        return "Mostly against", "down"
    return "Mixed", "flat"


def _counts_text(n, favor, neutral, against, who):
    bits = ["%d in favour" % favor]
    if neutral is not None:
        bits.append("%d neutral" % neutral)
    bits.append("%d against" % against)
    return "%d %s: %s." % (n, who, ", ".join(bits))


def indicator(named, consensus):
    """How many are in favour and how many against. Uses the named views when there are at least MIN_ANALYSTS of
    them, else the largest count a site reports (when it is bigger), and says which."""
    best = None
    for c in consensus or []:
        if c.get("n") and c.get("favor") is not None and c.get("against") is not None:
            if best is None or c["n"] > best["n"]:
                best = c
    use_named = named["n"] >= MIN_ANALYSTS or best is None or best["n"] <= named["n"]
    if use_named:
        n, f, nu, a = named["n"], named["favor"], named["neutral"], named["against"]
        basis, src = "named", None
        who = "analysts and brokerages we found by name" if n != 1 else "analyst found by name"
    else:
        n, f, a = best["n"], best["favor"], best["against"]
        nu = best.get("neutral")
        if nu is None:
            nu = max(0, n - f - a)
        basis, src = "consensus", best.get("source")
        who = "analysts counted by %s" % best.get("source")
    label, tone = _label(f, nu or 0, a)
    out = {"basis": basis, "source": src, "n": n, "favor": f, "neutral": nu, "against": a,
           "favor_pct": round(100.0 * f / n, 1) if n else None,
           "neutral_pct": round(100.0 * (nu or 0) / n, 1) if n else None,
           "against_pct": round(100.0 * a / n, 1) if n else None,
           "net": round(100.0 * (f - a) / n) if n else None, "label": label, "tone": tone,
           "enough": n >= MIN_ANALYSTS, "named_n": named["n"]}
    if n:
        out["text"] = _counts_text(n, f, nu, a, who)
        if best and best.get("neutral") is None and basis == "consensus":
            out["text"] = "%d %s: %d in favour, %d hold or sell (the site does not split them)." % (n, who, f, n - f)
            out["neutral"] = None
            out["against"] = None
            out["not_favor"] = n - f
            out["against_pct"] = None
            out["neutral_pct"] = None
            out["net"] = None
            label, tone = (("Strongly in favour", "up") if f >= 0.75 * n else ("Mostly in favour", "up")
                           if f >= 0.55 * n else ("Mixed", "flat"))
            out["label"], out["tone"] = label, tone
    else:
        out["text"] = "No analyst views found."
    if n and n < MIN_ANALYSTS:
        out["text"] += " Fewer than %d: read it as a hint, not a consensus." % MIN_ANALYSTS
    return out


def targets(views, last_price=None, max_age_days=STALE_D):
    """Median, low and high price target of the recent named views (one per firm)."""
    ts = [float(v["target"]) for v in views or [] if v.get("target") and not v.get("stale")
          and (v.get("age_days") is None or v["age_days"] <= max_age_days)]
    if last_price:
        ts = [t for t in ts if 0.3 * last_price <= t <= 3.0 * last_price]   # a pre-split or mistyped target
    if not ts:
        return {"n": 0, "median": None, "low": None, "high": None, "upside_pct": None, "last_price": last_price}
    med = statistics.median(ts)
    up = round(100.0 * (med / float(last_price) - 1), 1) if last_price else None
    return {"n": len(ts), "median": round(med, 2), "low": round(min(ts), 2), "high": round(max(ts), 2),
            "upside_pct": up, "last_price": last_price,
            "low_pct": round(100.0 * (min(ts) / float(last_price) - 1), 1) if last_price else None,
            "high_pct": round(100.0 * (max(ts) / float(last_price) - 1), 1) if last_price else None}


# ====================================================================== StockAnalysis.com (US and NSE)

_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def parse_js(text):
    """A JavaScript object / array literal (SvelteKit's page data: bare keys, void 0) -> Python."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            q = ch
            j = i + 1
            buf = []
            while j < n and text[j] != q:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j:j + 2])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            s = "".join(buf)
            if q == "'":
                s = s.replace('"', '\\"').replace("\\'", "'")
            out.append('"' + s + '"')
            i = j + 1
            continue
        m = _IDENT.match(text, i) if (ch.isalpha() or ch in "_$") else None
        if m:
            word = m.group(0)
            j = m.end()
            k = j
            while k < n and text[k] in " \t\r\n":
                k += 1
            if k < n and text[k] == ":" and (not out or out[-1].rstrip()[-1:] in "{,"):
                out.append('"%s"' % word)
            elif word == "void":
                out.append("null")
                j = k + 1 if k < n and text[k] == "0" else j
            elif word in ("undefined", "NaN", "Infinity"):
                out.append("null")
            else:
                out.append(word)
            i = j
            continue
        if ch == "." and i + 1 < n and text[i + 1].isdigit() and (i == 0 or not text[i - 1].isdigit()):
            out.append("0.")                  # JavaScript's .05771 / -.5 is not JSON: 0.05771 / -0.5
            i += 1
            continue
        out.append(ch)
        i += 1
    return json.loads("".join(out))


def _grab(html, key):
    """The literal after `key:` ([...] or {...}) in the page's script, or None."""
    m = re.search(r"[{,]%s:([\[{])" % re.escape(key), html)
    if not m:
        return None
    start = m.start(1)
    depth, k, n = 0, start, len(html)
    while k < n:
        ch = html[k]
        if ch == '"':
            k += 1
            while k < n and html[k] != '"':
                k += 2 if html[k] == "\\" else 1
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                return html[start:k + 1]
        k += 1
    return None


_SA_TEXT = re.compile(r"According to (\d+) analysts?(?: polled by ([^,]+))?, .{0,120}? consensus rating of "
                      r"\"([^\"]+)\" and an average price target of [^\d]{0,6}([\d,]+(?:\.\d+)?)"
                      r"(?:.{0,200}?lowest is [^\d]{0,6}([\d,]+(?:\.\d+)?).{0,40}?highest is [^\d]{0,6}([\d,]+(?:\.\d+)?))?",
                      re.S)


def stockanalysis_parse(html, currency=None, url=None):
    """A StockAnalysis.com forecast page -> {"consensus": row | None, "views": [view]}."""
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    views, consensus = [], None
    raw = _grab(html, "ratings")
    if raw:
        try:
            rows = parse_js(raw)
        except ValueError:
            rows = []
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or not r.get("firm"):
                continue
            if currency and r.get("curr") and r["curr"] != currency:
                continue
            analyst = r.get("analyst")
            views.append({
                "firm": r["firm"], "analyst": None if not analyst or analyst == "Unknown Analyst" else analyst,
                "rating": clean_rating(r.get("rating_new")), "prev_rating": clean_rating(r.get("rating_old")) or None,
                "stance": stance_of(r.get("rating_new")), "action": (r.get("action_rt") or "").lower() or None,
                "target": _num(r.get("pt_now")), "prev_target": _num(r.get("pt_old")), "date": r.get("date"),
                "source": "StockAnalysis", "url": url, "kind": "rating"})
    rec = _grab(html, "recommendations")
    latest = None
    if rec:
        try:
            recs = parse_js(rec)
            recs = [x for x in recs if isinstance(x, dict) and x.get("total")]
            latest = max(recs, key=lambda x: x.get("date") or "") if recs else None
        except ValueError:
            latest = None
    text = _html.unescape(re.sub(r"<!--.*?-->|<[^>]+>", "", html))
    m = _SA_TEXT.search(text)
    if latest or m:
        sb, b = int(latest.get("strongBuy") or 0) if latest else None, int(latest.get("buy") or 0) if latest else None
        hd = int(latest.get("hold") or 0) if latest else None
        s, ss = int(latest.get("sell") or 0) if latest else None, int(latest.get("strongSell") or 0) if latest else None
        n = int(m.group(1)) if m else (sb + b + hd + s + ss)
        if latest and (sb + b + hd + s + ss) > 0:
            n = sb + b + hd + s + ss
        consensus = {
            "source": "StockAnalysis (%s)" % (m.group(2).strip() if m and m.group(2) else "S&P Global"),
            "provider": "stockanalysis", "n": n, "strong_buy": sb, "buy": b, "hold": hd, "sell": s, "strong_sell": ss,
            "favor": (sb + b) if latest else None, "neutral": hd, "against": (s + ss) if latest else None,
            "label": (m.group(3).strip() if m else (latest or {}).get("consensus")),
            "target_mean": _num(m.group(4)) if m else None, "target_low": _num(m.group(5)) if m else None,
            "target_high": _num(m.group(6)) if m else None, "as_of": (latest or {}).get("date"), "url": url,
            "note": "Counts as of the latest month StockAnalysis shows."}
    return {"consensus": consensus, "views": views}


# ====================================================================== Google News (every publisher)

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_rss(raw):
    """Google News RSS -> [{"title", "url", "publisher", "time" (aware UTC), "date"}]."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise ValueError("not an RSS feed")
    out = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        f = {}
        for ch in item:
            f.setdefault(_local(ch.tag), ((ch.text or "").strip(), ch.attrib))
        title = re.sub(r"\s+", " ", (f.get("title") or ("", {}))[0]).strip()
        pub = (f.get("source") or ("", {}))[0] or None
        if pub and title.endswith(" - " + pub):
            title = title[:-len(pub) - 3].rstrip()
        t = None
        if f.get("pubDate"):
            try:
                t = email.utils.parsedate_to_datetime(f["pubDate"][0]).astimezone(_dt.timezone.utc)
            except (TypeError, ValueError):
                t = None
        if title:
            out.append({"title": title, "url": (f.get("link") or ("", {}))[0] or None, "publisher": pub, "time": t,
                        "date": t.date().isoformat() if t else None})
    return out


# publishers that are tip sites, auto-written pages or rating aggregators, not news of a firm's call
JUNK_PUBLISHERS = re.compile(r"univest|simply wall|multibagg|shareprice-target|scanx|sahi\b|marketsmojo|kalkine|"
                             r"stock forecast|niftytrader|intellectia|coinpedia|blockchain|tickertape|trendlyne|"
                             r"stocktwits|tipranks|marketbeat|defense world|etf daily|ticker report|wallstreet ?zen|"
                             r"financial ?content|investing\.com india|stockinvest|gurufocus|zacks", re.I)


def google_news(get, query, region="IN"):
    """Headlines for `query` from every publisher Google News lists (cached an hour by the caller's get)."""
    url = GOOGLE_NEWS[region] % urllib.parse.quote_plus(query)
    raw = get(url, name="analysts/google-%s.xml" % hashlib.sha1(query.encode("utf-8")).hexdigest()[:12])
    items = parse_rss(raw)
    return [it for it in items if not (it.get("publisher") and JUNK_PUBLISHERS.search(it["publisher"]))], url


def cached_get(ttl_s, *, prefix="analysts", headers=None, timeout=15):
    """A get(url, name=None, headers=None) for the live sources: net.fetch through the disk cache (`ttl_s`), best
    effort (a read-only cache only loses speed)."""
    def get(url, name=None, headers2=None):
        h = dict(headers or {})
        h.update(headers2 or {})
        holder = {}

        def produce():
            b = net.fetch(url, headers=h or None, timeout=timeout, retries=0)
            holder["b"] = b
            return b

        key = "%s/%s" % (prefix, hashlib.sha256(url.encode("utf-8")).hexdigest()[:32])
        try:
            return net.cached(key, ttl_s, produce)
        except OSError:
            return holder.get("b") or produce()
    return get


# ====================================================================== Gemini reads, rules without

SYSTEM = ("You summarise what stock analysts and brokerages said about one listed company, for a research tool. "
          "Use only the numbered items you are given: no outside knowledge, no prices or targets you were not "
          "given, no forecast of your own, never the word 'will' about the price. A journalist's or blogger's "
          "own view is not an analyst call. Reply with JSON that matches the schema exactly.")

PROMPT = """Company: {company} ({ticker}, {market}). Prices are in {currency}. Last price: {last}.

Structured analyst ratings already collected (one line each: firm, rating, target, date, source):
{views}

Site counts of analysts:
{consensus}

Headlines from the last {days} days (numbered):
{headlines}

Tasks:
1. headline_calls: for every headline that reports a NAMED brokerage, bank or research firm's rating, upgrade, downgrade, coverage start or price target ON THIS COMPANY, return h (its number), firm (as named), rating (the firm's rating word, or "" if not stated), stance ("favor" for buy/outperform/overweight/accumulate or a clearly positive call, "against" for sell/underperform/underweight/reduce or a clearly negative call, "neutral" for hold/neutral/equal-weight, "unclear" if unclear), action (one of: upgrade, downgrade, initiate, maintain, target raised, target cut, none), target (the new price target as a number, or 0 if none). Skip headlines that are not such a call (market reports, lists of many stocks, opinion pieces, questions).
2. summary: two to four plain sentences on what the analysts say overall: how many are in favour or against, the target range if given, and what changed recently (upgrades, downgrades, target changes). Only facts from the items above.
3. favor_points: up to 3 short reasons (max 15 words each) that the items themselves give for a positive view; [] if none are stated.
4. against_points: up to 3 short reasons the items give for caution; [] if none are stated."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "headline_calls": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "h": {"type": "INTEGER"}, "firm": {"type": "STRING"}, "rating": {"type": "STRING"},
            # Gemini refuses a schema with an empty enum value (HTTP 400, 2026-12-03): "unclear", not ""
            "stance": {"type": "STRING", "enum": ["favor", "neutral", "against", "unclear"]},
            "action": {"type": "STRING", "enum": ["upgrade", "downgrade", "initiate", "maintain", "target raised",
                                                   "target cut", "none"]},
            "target": {"type": "NUMBER"}},
            "required": ["h", "firm", "rating", "stance", "action", "target"]}},
        "summary": {"type": "STRING"},
        "favor_points": {"type": "ARRAY", "items": {"type": "STRING"}},
        "against_points": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["headline_calls", "summary", "favor_points", "against_points"]}


def _inr(x):
    """1234567.5 -> '₹12,34,567.50' (Indian digit grouping, as nsetrader.market.format_inr)."""
    neg = x < 0
    whole, frac = ("%.2f" % abs(float(x))).split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    s = ",".join(groups + [tail]) if groups else tail
    return ("-" if neg else "") + "₹" + s + "." + frac


def _fmt_money(x, currency):
    if x is None:
        return "—"
    if currency == "INR":
        return _inr(x)
    return ("-$" if float(x) < 0 else "$") + "{:,.2f}".format(abs(float(x)))


def _view_line(i, v, currency):
    bits = [v.get("firm") or "?", v.get("rating") or (v.get("stance") or "no rating")]
    if v.get("target"):
        bits.append("target " + _fmt_money(v["target"], currency))
    if v.get("action"):
        bits.append(v["action"])
    bits.append(v.get("date") or "undated")
    bits.append(v.get("source") or "")
    return "V%d. %s" % (i, " | ".join(b for b in bits if b))


def _cons_line(c, currency):
    s = "%s: %s analysts" % (c.get("source"), c.get("n"))
    if c.get("favor") is not None:
        s += ", %s in favour" % c["favor"]
    if c.get("neutral") is not None:
        s += ", %s neutral" % c["neutral"]
    if c.get("against") is not None:
        s += ", %s against" % c["against"]
    if c.get("label"):
        s += ", consensus %s" % c["label"]
    if c.get("target_mean"):
        s += ", mean target %s" % _fmt_money(c["target_mean"], currency)
    return s


def _gemini_calls(rows, headlines, currency, last_price):
    calls = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        try:
            h = int(r.get("h"))
        except (TypeError, ValueError):
            continue
        if not 1 <= h <= len(headlines) or not (r.get("firm") or "").strip():
            continue
        it = headlines[h - 1]
        firm = r["firm"].strip()
        if re.search(r"^(?:analysts?|brokerages?|the street|wall street|experts?)$", firm, re.I):
            continue
        tgt = _num(r.get("target"))
        if tgt is not None and (tgt <= 0 or (last_price and not 0.3 * last_price <= tgt <= 3 * last_price)):
            tgt = None
        st = r.get("stance") or None
        if st not in STANCES:
            st = stance_of(r.get("rating"))
        act = r.get("action") if r.get("action") not in (None, "", "none") else None
        calls.append({"firm": firm, "analyst": None, "rating": clean_rating(r.get("rating")) or None, "stance": st,
                      "action": act, "target": tgt, "prev_target": None, "date": it.get("date"),
                      "source": it.get("publisher") or "Google News", "url": it.get("url"), "title": it.get("title"),
                      "kind": "headline", "read_by": "gemini"})
    return calls


def rules_summary(company, named, ind, tg, views, currency, consensus):
    """The summary without Gemini: counts, targets and the latest changes, in plain words."""
    out = []
    if ind.get("n"):
        out.append("%s: %s" % (ind["label"], ind["text"]))
    if tg.get("median") and tg.get("n", 0) >= 2:
        s = "The median target of %d recent targets is %s" % (tg["n"], _fmt_money(tg["median"], currency))
        if tg.get("upside_pct") is not None:
            s += " (%+.1f%% from the last price)" % tg["upside_pct"]
        s += ", range %s to %s." % (_fmt_money(tg["low"], currency), _fmt_money(tg["high"], currency))
        out.append(s)
    changes = [v for v in views if v.get("action") in ("upgrade", "downgrade", "initiate", "target raised",
                                                       "target cut", "raises", "lowers", "upgrades", "downgrades",
                                                       "initiates") and not v.get("stale")]
    if changes:
        parts = []
        for v in changes[:3]:
            a = v["action"].replace("upgrades", "upgrade").replace("downgrades", "downgrade").replace(
                "raises", "target raised").replace("lowers", "target cut").replace("initiates", "initiate")
            parts.append("%s (%s%s, %s)" % (v["firm"], a, ", " + v["rating"] if v.get("rating") else "", v.get("date") or "undated"))
        out.append("Recent changes: " + "; ".join(parts) + ".")
    for c in consensus or []:
        if c.get("label") and c.get("n") and (ind.get("basis") == "named" or c.get("source") != ind.get("source")):
            out.append("%s reports a consensus of %s from %d analysts." % (c["source"], c["label"], c["n"]))
            break
    if not out:
        out.append("No analyst ratings or price targets on %s were found on the free sites checked." % company)
    return " ".join(out)


def read(company, ticker, market, currency, views, headlines, consensus, *, last_price=None, fallback=None,
         timeout=GEMINI_TIMEOUT_S, days=HEADLINE_DAYS, use_gemini=True):
    """Gemini reads the headlines (which are analyst calls, and what they say) and writes the summary.

    fallback(title) -> [call] is the rules extractor used without Gemini (or when it fails), per market.
    Returns {"engine": "gemini" | "rules", "reason", "model", "cached", "headline_calls": [view], "summary": text
    | None (filled later by build_block for the rules), "favor_points", "against_points"}."""
    headlines = list(headlines or [])[:MAX_HEADLINES]
    if use_gemini and gemini.available() and (headlines or views):
        try:
            prompt = PROMPT.format(
                company=company, ticker=ticker, market=market, currency=currency,
                last=_fmt_money(last_price, currency) if last_price else "unknown",
                views="\n".join(_view_line(i + 1, v, currency) for i, v in enumerate(views[:MAX_VIEWS_TO_GEMINI]))
                      or "(none)",
                consensus="\n".join(_cons_line(c, currency) for c in consensus or []) or "(none)",
                days=days,
                headlines="\n".join("H%d. %s (%s, %s)" % (i + 1, gemini.scrub(h["title"])[:220], h.get("publisher") or "",
                                                         h.get("date") or "") for i, h in enumerate(headlines))
                          or "(none)")
            obj, meta = gemini.generate_json_meta(prompt, SCHEMA, timeout=timeout, system=SYSTEM)
            calls = _gemini_calls((obj or {}).get("headline_calls"), headlines, currency, last_price)
            summ = re.sub(r"\s+", " ", str((obj or {}).get("summary") or "")).strip() or None
            if summ and re.search(r"\bwill\b", summ, re.I):
                summ = re.sub(r"\bwill\b", "could", summ, flags=re.I)
            return {"engine": "gemini", "reason": None, "model": meta.get("model"), "cached": meta.get("cached"),
                    "headline_calls": calls, "summary": summ,
                    "favor_points": [str(x)[:140] for x in (obj or {}).get("favor_points") or []][:3],
                    "against_points": [str(x)[:140] for x in (obj or {}).get("against_points") or []][:3]}
        except gemini.GeminiError as exc:
            reason = exc.reason
        except Exception as exc:  # noqa: BLE001 - a bad answer falls back to the rules
            reason = "Gemini's answer could not be used (%s)" % type(exc).__name__
    else:
        reason = gemini.status().get("reason") if not gemini.available() else "nothing to read"
    calls = []
    for it in headlines:
        for c in (fallback(it["title"]) if fallback else []) or []:
            calls.append(dict(c, date=it.get("date"), source=it.get("publisher") or "Google News", url=it.get("url"),
                              title=it.get("title"), kind="headline", read_by="rules"))
    return {"engine": "rules", "reason": reason, "model": None, "cached": False, "headline_calls": calls,
            "summary": None, "favor_points": [], "against_points": []}


# ====================================================================== the block

def build_block(*, market, currency, company, ticker, views, consensus, headlines, sources, last_price=None,
                now=None, fallback=None, covering=None, extra_notes=None, timeout=GEMINI_TIMEOUT_S, profile=None,
                use_gemini=True):
    """Everything the pages show about the analysts (docs/design/analysts.md §4)."""
    structured = [v for v in views or [] if v.get("kind") != "headline"]
    pre_headline = [v for v in views or [] if v.get("kind") == "headline"]
    merged_pre = merge_views(structured + pre_headline, now=now)
    rd = read(company, ticker, market, currency, merged_pre, headlines, consensus, last_price=last_price,
              fallback=fallback, timeout=timeout, use_gemini=use_gemini)
    merged = merge_views(structured + pre_headline + rd["headline_calls"], now=now)
    named = tally(merged)
    ind = indicator(named, consensus)
    tg = targets(merged, last_price)
    summary = rd["summary"] or rules_summary(company, named, ind, tg, merged, currency, consensus)
    notes = list(extra_notes or [])
    if rd["engine"] == "rules" and use_gemini:
        if gemini.available():
            notes.append("Headlines read by rules: Gemini could not read them this time (%s)."
                         % (rd["reason"] or "no answer"))
        else:
            notes.append("Headlines read by rules (%s): set GEMINI_API_KEY for Gemini to read and sum them up."
                         % (rd["reason"] or "Gemini not available"))
    ok_sources = [s for s in sources if s.get("ok")]
    if not ok_sources and not merged:
        return {"available": False, "market": market, "currency": currency,
                "reason": "No analyst source answered (%s)." % "; ".join(
                    "%s: %s" % (s["name"], s.get("error") or "no data") for s in sources) if sources else
                "every analyst source is switched off (NSETRADER_ANALYST_SOURCES)",
                "views": [], "named": named, "consensus": [], "indicator": ind, "targets": tg,
                "summary": {"text": None, "engine": rd["engine"], "reason": rd["reason"]}, "sources": sources,
                "note": NOTE, "notes": notes, "profile": profile}
    return {
        "available": True, "market": market, "currency": currency, "company": company, "ticker": ticker,
        "views": merged[:40], "views_total": len(merged), "named": named, "consensus": consensus or [],
        "indicator": ind, "targets": tg, "covering": covering or [],
        "summary": {"text": summary, "favor_points": rd["favor_points"], "against_points": rd["against_points"],
                    "engine": rd["engine"], "model": rd["model"], "reason": rd["reason"], "cached": rd["cached"]},
        "headlines_read": len(headlines or []), "headline_calls": len(rd["headline_calls"]),
        "sources": sources, "window_days": MAX_AGE_D, "headline_days": HEADLINE_DAYS,
        "min_analysts": MIN_ANALYSTS, "enough": ind.get("enough", False),
        "note": NOTE, "notes": notes, "profile": profile,
        "as_of": _today(now).isoformat(),
    }
