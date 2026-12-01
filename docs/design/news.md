# News: one source, Gemini sentiment, news-based suggestions (added 2026-12-01)

This is the contract phase 2 wires into the picker, the server (`/api/news`, `/api/news-picks`), the UI (a
news panel) and the CLI. It extends DESIGN.md §10 (news never changes a probability) and replaces the
multi-outlet Google News source of the analysis tab's news block.

What changed, in one paragraph: headlines now come from **one trusted source, The Economic Times** (ET),
so the same story no longer arrives five times from five outlets. NSE corporate announcements stay beside
the headlines as **official filings** (the company's own disclosures, labelled `NSE filing`, counted
apart). **Google Gemini** reads the sentiment of each headline when a key is set; without a key, over the
hourly cap or on any failure the validated lexicon scorer answers and says so (`engine: "lexicon"` plus the
reason). A new module suggests stocks from **world and India news** (company headlines and the sector
tilts of a macro digest); phase 2 confirms them with the picker and a live-data check.

## 1. What was verified from this network (Tuesday 2026-12-01, 16:00-17:15 IST)

Through `nsetrader.net.fetch` (TLS-intercepting proxy, CA bundle `cacert.pem`, generic desktop
User-Agent, no cookies, certificate checks on).

| request | answer | used for |
| --- | --- | --- |
| `https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms` | 200, 50 items, 37 KB, 0.36 s, newest 15:37 IST, 30 h span | company scan, India feeds |
| `.../markets/stocks/news/rssfeeds/2146843.cms` | 200, 50 items, 52 KB, 0.3 s, ~15 h span | company scan |
| `.../markets/rssfeeds/1977021501.cms` | 200, 50 items, 44 KB, 0.23 s | company scan, India feeds |
| `.../news/company/rssfeeds/2143429.cms` | 200, 48 items, 54 KB, 0.22 s, 19-day span | company scan |
| `.../industry/rssfeeds/13352306.cms` | 200, 50 items, 55 KB, 0.30 s | company scan |
| `.../news/economy/rssfeeds/1373380680.cms` | 200, 50 items, 55 KB, 0.24 s, 6-day span | India feeds |
| `.../news/international/rssfeeds/858478126.cms` (= `/news/international/world-news/...`) | 200, 50 items, 46 KB, 0.25 s | world feeds |
| `.../world/business/rssfeeds/134496792.cms` | 200, 50 items, 62 KB, 0.35 s (US markets, bonds, big tech) | world feeds |
| `.../markets/us-stocks/rssfeeds/125741244.cms` | 200, 50 items, 49 KB, 0.42 s ("Global Market Today") | world feeds |
| `.../markets/commodities/rssfeeds/1808152121.cms` | 200, 50 items, 51 KB, 0.25 s (oil, gold) | world feeds |
| `.../markets/forex/rssfeeds/1150221130.cms` | 200, 50 items, 53 KB, 0.28 s | defined, not in a default set (its items are in the markets feed) |
| `.../world/rssfeeds/134496745.cms`, `/world/money/...` | 200, 50 items; US lifestyle / lottery / social security | not used |
| `.../markets/stocks/recos/rssfeeds/3053611.cms` | 200, 50 items, **stale** (newest 14-May-2026) | not used |
| `.../market-data/stock-recos/rssfeeds/110738315.cms`, `/news/international/business/rssfeeds/2146845.cms` | 200, **0 items** | not used |
| `https://economictimes.indiatimes.com/rss.cms` | 200 HTML: the list of all section feeds | where the ids came from |
| Google News RSS `"<Name>" site:economictimes.indiatimes.com when:30d` (`hl=en-IN&gl=IN&ceid=IN:en`) | 200 in 0.3-1.2 s. RELIANCE 31-100 items, M&M 35-82, TCS 31-100, BAJAJ-AUTO 100, SULA 2-4. **Every `<source url>` was an ET host**: economictimes.indiatimes.com (5-77%), m.economictimes.com, and ET's sections auto. / energy. / retail. / bfsi. / cfo. / hr. ... .economictimes.indiatimes.com. Also: items years old (2017, 2020, 2021: `when:` is not honoured with `site:`), ET tag / author / keyword hub pages ("... \| Tag \| bfsi", "DATA INFRASTRUCTURE", "Business News Live, Share Market News ..."), company quote pages ("Mahindra & Mahindra Ltd."). Kept after the filters for 30 days: RELIANCE 10-22, M&M 2-15, TCS 3-4, BAJAJ-AUTO 9, HDFCBANK 14, SULA 1 | per-company ET headlines |
| the same with the nicknames, `"Reliance Industries" OR "RIL" OR "Reliance" site:...` | RELIANCE kept 10-17 (vs 2 with the name alone) | the query form (`newsfeed.search_terms`) |
| `"<Name>" target price site:economictimes.indiatimes.com when:30d` | RELIANCE 28, M&M 17, TCS 6, BAJAJ-AUTO 57 items, almost all ET hub / quote pages; **no broker call on RIL, M&M or TCS** | big money's broker-call search (thin, see §8) |
| ET company news list `stocksupdate_news.cms?companyid=13215` | 200 HTML fragment, 40 good items, 1.0 s, **but** needs ET's internal company id (no offline mapping; `etsearch.indiatimes.com` lookups answered 404) and ET's robots.txt has `Disallow: /*?companyid=` | **not used** |
| ET company page `/<slug>/stocksupdate/companyid-<id>.cms` | 200, 40 items, but they are BSE announcements, not news | not used |
| ET topic pages `/topic/<name>` | 200, rendered by script: 3 article links in the HTML | not used |
| `POST https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest:generateContent` without a key | HTTP 403 in 0.6 s (reachable through the proxy; unregistered caller) | Gemini; the live call needs the user's key |

ET's RSS terms (`economictimes.indiatimes.com/rss.cms`, research doc stock-data-sources.md): personal,
non-commercial use, with a link back to the article. Every item keeps its link.

**Choice for per-company news:** the site-restricted Google News RSS, plus ET's section feeds filtered by
company name (direct ET links, fresher, shared by every symbol). ET's own per-company list is better
content but is disallowed by robots.txt and needs an id mapping we do not have.

## 2. Modules and signatures

```python
# nsetrader/newsfeed.py  (the ET source; shared with .claude/skills/trader-news)
ET_SOURCE = "The Economic Times"; ET_HOME = "https://economictimes.indiatimes.com"
FEEDS = {name: (path, label)}           # stocks, stocks-news, markets, company, industry, economy,
                                        # international, world-business, us-stocks, commodities, forex
WORLD_FEEDS = ("international", "world-business", "us-stocks", "commodities")
INDIA_FEEDS = ("markets", "stocks", "economy")
COMPANY_FEEDS = ("stocks-news", "stocks", "markets", "company", "industry")
FEED_TTL_S = 900; GOOGLE_TTL_S = 1800; FETCH_TIMEOUT_S = 15

def company_news(symbol, *, days=30, now=None, name=None, feeds=COMPANY_FEEDS, google=True,
                 timeout=15, matcher=None, market=None, fetch=None, hours=None) -> dict
def market_headlines(kind="india"|"world", *, hours=24, now=None, limit=80, timeout=15) -> dict
def market_items(feeds, *, hours=24, now=None, timeout=15, workers=4, fetch=None) -> dict
def parse_feed(payload, *, origin="et-rss"|"google-site", feed=None, ticker=None) -> list
def dedupe_items(items, counts=None) -> list
def canonical_id(url, guid=None) -> str       # "et:<msid>" | "gn:<google article id>" | url without query
def title_key(title) -> str                   # normalized title
def is_et_host(host) -> bool; def is_junk(title) -> bool
def item_keys(item) -> list                   # seen-store keys
def google_site_query(name, code=None, days=30) -> str; def google_site_url(...) -> str
def fetch_cached(url, key, ttl, validate=..., timeout=15, session=None) -> bytes   # cache write failure = no cache
class SeenStore(path=None, keep_days=30): load(), is_seen(it), mark(items, now=None), prune(now=None),
                                          new_only(items), save() -> bool          # never raises

# nsetrader/gemini.py
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
DEFAULT_MODEL = "gemini-flash-lite-latest"; FALLBACK_MODEL = "gemini-flash-latest"
TIMEOUT_S = 20; CACHE_TTL_S = 86400; MAX_BATCH = 40; DEFAULT_MAX_CALLS_PER_HOUR = 30
SECTOR_INDICES = ("NIFTY AUTO", "NIFTY BANK", "NIFTY FINANCIAL SERVICES", "NIFTY PSU BANK", "NIFTY IT",
                  "NIFTY PHARMA", "NIFTY HEALTHCARE", "NIFTY FMCG", "NIFTY METAL", "NIFTY ENERGY",
                  "NIFTY OIL & GAS", "NIFTY REALTY", "NIFTY CONSUMER DURABLES", "NIFTY MEDIA",
                  "NIFTY INFRASTRUCTURE", "NIFTY CHEMICALS")
SYSTEM_PROMPT, SCORE_PROMPT, MACRO_PROMPT    # module constants
def available() -> bool
def status() -> {"available", "reason", "model", "fallback_model", "calls_last_hour", "max_calls_per_hour",
                 "paused_s", "paused_reason"}                     # never the key
def generate_json(prompt, schema, *, model=None, timeout=20, system=SYSTEM_PROMPT) -> dict | list
def generate_json_meta(...) -> (obj, {"model", "cached", "seconds"})   # raises GeminiError(.reason, .status)
def score_headlines(items, *, context="", about="the company or market it names", company=None,
                    timeout=20) -> dict                           # never raises
def macro_digest(world_items, india_items, *, timeout=20, limit=40) -> dict   # never raises
def lexicon_scores(items, reason, company=None) -> dict; def lexicon_digest(world, india, reason) -> dict
def scrub(text) -> str

# nsetrader/newspicks.py
NOTE = "news sentiment read by Gemini from headlines, not a forecast; it never changes a probability"
def market_news(*, now=None, hours=24, budget_s=20.0, limit=40) -> dict        # never raises
def suggest(universe="nifty100", *, symbols=None, now=None, top=10, hours=48, budget_s=60.0,
            shortlist=12) -> dict                                                # never raises
def sector_indices(industry, code=None, name=None) -> list
SECTOR_MAP, PSU_BANKS, THRESHOLDS

# nsetrader/newsscore.py (public API unchanged; additions)
def news(symbol, *, days=30, now=None, horizon="1w", results=None, gemini_timeout=None) -> dict
NSE_FILING_LABEL = "NSE filing"; GEMINI_TIMEOUT_S = 12; GEMINI_NOTE

# nsetrader/bigmoney.py (signature unchanged)
ET_TARGET_SOURCE = "The Economic Times (target price search)"; def et_target_query(name) -> str
```

`now` everywhere: None (the clock, honours `NSETRADER_NOW`), an aware datetime, or `"YYYY-MM-DD HH:MM"` IST.

### Item shapes

Internal item (newsfeed; `time` is an aware UTC datetime; `newsfeed.public_item()` turns it into JSON):

```json
{"id": "et:136316135", "canonical": "et:136316135", "source": "The Economic Times",
 "publisher": "The Economic Times" , "host": "economictimes.indiatimes.com", "kind": "headline",
 "ticker": "BAJAJ-AUTO.NS", "title": "...", "summary": "ET's description (empty for the site search)",
 "link": "https://economictimes.indiatimes.com/.../articleshow/136316135.cms", "time": "<datetime>",
 "origin": "et-rss" | "google-site", "feed": "stocks" | null, "mentions": ["BAJAJ-AUTO.NS"]}
```

`publisher` is the ET section for the site search ("ET Auto", "ET Retail", "ETHRWorld.com", or
"ET Supplychain" for a bare host); `source` is always "The Economic Times".

`company_news()` -> `{"symbol", "name", "source", "query", "items": [internal], "sources": [{"name": "The
Economic Times section feeds" | "The Economic Times (Google News site search)", "ok", "items", "kept",
"feeds", "error", "query"}], "counts": {"fetched", "other_host", "junk", "off_topic", "outside_window",
"duplicate"}, "notes": ["skipped 3 ET tag, keyword or quote pages", ...], "available", "as_of"}`.

`market_headlines()` / `market_items()` -> `{"items": [internal], "feeds": [{"name", "label", "url", "ok",
"items", "error", "seconds"}], "counts", "notes"}` (+ `kind, source, hours, as_of` for market_headlines).

### Filters (in this order)

1. host: the `<source url>` of a site-search item must be an ET host
   (`(^|\.)economictimes\.(indiatimes\.)?com$`); section-feed links are ET by construction;
2. junk: `newsfeed.ET_JUNK` (tag / author / event pages, "+"-joined keyword pages, "Share Price Live
   Updates", "Business News Live, Share Market News"), titles all in capitals or all lower case, a bare
   company name ending in "Ltd." / "Limited", and newsscore's `QUOTE_PAGE` / `SEO_PAGE`;
3. window: inside `days` (or `hours`), not after the clock + 10 min;
4. company: `newsscore.company_matcher` on the title (site search: title + summary, which is the title);
5. dedupe: first copy wins on the canonical id, the link, or `"t:" + title_key` (filings on their id only).
   The section feeds are read before the site search, so a direct ET link wins over Google's redirect.

### Seen-store

Keys (`item_keys`): `u:` + sha1(canonical id)[:16], `t:` + sha1(title_key)[:16] (headlines only), and the
trader-news legacy sha1(id)[:16]. File: `{"seen": {key: first-seen IST ISO}, "last_check"}`, 30 days.
Default path `net.cache_path("news", "seen.json")` (so `.cache/` locally, `$NSETRADER_CACHE` on Vercel);
the trader-news skill keeps its own `trader/state/news.json` in the same format. Reads and writes are
best effort: an unreadable, corrupt or read-only file never fails a request.

## 3. Gemini

Request (`gemini._post`):

```
POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
Content-Type: application/json
x-goog-api-key: <GEMINI_API_KEY>                  (a header; the URL never carries the key)
{"systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
 "contents": [{"role": "user", "parts": [{"text": prompt}]}],
 "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json",
                      "responseSchema": <schema>, "maxOutputTokens": 8192}}
```

Answer read from `candidates[0].content.parts[*].text` (a ```json fence is tolerated). A block
(`promptFeedback.blockReason`), an empty text, a non-JSON text or a wrong shape is a GeminiError -> lexicon.

Settings, read with `nsetrader.env.get` (the real environment first, then `.env`):

| variable | default | meaning |
| --- | --- | --- |
| `GEMINI_API_KEY` | blank | blank = Gemini not available (lexicon, reason "no GEMINI_API_KEY set") |
| `GEMINI_MODEL` | `gemini-flash-lite-latest` | on HTTP 404 or 503 the call is retried once with `gemini-flash-latest` |
| `GEMINI_MAX_CALLS_PER_HOUR` | `30` | live calls per process per rolling hour; cached answers do not count |
| `NSETRADER_GEMINI` | on | `0` / `off` turns Gemini off (the offline tests set it) |

Safety rails, per process: the hourly cap ("Gemini hourly cap reached (30 calls per hour)"); a breaker
(HTTP 429 opens it for max(Retry-After, 60 s), on top of nsetrader.net's per-host 429 cool-down; 401/403
for an hour, "Gemini rejected the API key (HTTP 403)"; three other failures in a row for 5 minutes;
400 = "Gemini refused the request"); one retry with the fallback model on 404/503; a per-call timeout
inside the caller's budget.

Cache (24 h, `net.cache_path("gemini", ...)`, shared by every user of the process / instance):
- per headline: sha256("item-v1", model, context, about, title, summary) -> the normalized reading; a new
  batch sends only the headlines not read before;
- per call: sha256(model, schema, system, prompt) -> the answer (the macro digest, repeated batches).
Writes are best effort (read-only disk = no cache, never an error).

Privacy: only public headlines, ET summaries (cut to 220 characters), company names and NSE codes are
sent. No user input, capital, positions, paths, host names or machine details. No error text carries the
key or a header: GeminiError messages are built from the HTTP status, and `scrub()` removes the key,
`key=` parameters, `x-goog-api-key` values and anything shaped like a Google API key (`AIza...`) from
every reason and model-written text before it reaches a result. nsetrader.net does not read error bodies.

Prompts (module constants): judge only what the headline and summary say, no outside knowledge, no
invented facts, numbers or companies; opinion / question / price narration stays near 0.

`score_headlines()` item: `{"i", "id", "sentiment": -1..1, "label": "bullish" (>= 0.25) | "bearish"
(<= -0.25) | "neutral", "relevance": 0..1 (None from the lexicon), "symbols": ["BAJAJ-AUTO"] (NSE codes
known to the bundled lists only), "sectors": [SECTOR_INDICES only], "horizon": "intraday" | "days" |
"weeks" | "months" | "unclear", "reason": "one line", "engine": "gemini" | "lexicon", "cached"}`; result
`{"engine": "gemini" | "lexicon" | "mixed", "reason", "model", "items", "calls", "cached"}`. The label is
recomputed from the number (the model's label is not trusted).

`macro_digest()`: `{"engine", "reason", "model", "risk_score": -1..1, "label": "risk-on" (>= 0.2) |
"neutral" | "risk-off" (<= -0.2), "themes": [{"theme", "direction": "positive" | "negative" | "mixed",
"headlines": ["W3", "I1"]}], "sector_tilts": {"NIFTY AUTO": {"tilt": 0.45, "reason": "..."}}, "summary",
"calls", "cached"}`. Unknown indices are dropped.

Lexicon fallback: `newsscore.score_headline` / 4, clipped to -1..1, x0.3 when it only narrates the price
move; labels with the same 0.25 cut; relevance None; the digest is the mean tone with no sector tilts.

## 4. `newspicks.market_news()` (for `GET /api/news`)

Fetches the world and India feeds in parallel (timeout min(15, budget/2) each, 15-min cache), keeps the
newest `limit` (40) of each, then runs three Gemini calls in parallel (world scores, India scores, digest)
with the time left. Budget 20 s by default: with less than 4 s left the lexicon answers, reason "time
budget used up before Gemini (20 s)".

```json
{"ok": true, "kind": "market_news", "generated_at": "2026-12-01T16:30:00+05:30", "source": "The Economic Times",
 "hours": 24, "engine": "gemini" | "lexicon" | "mixed", "engine_reason": null, "model": "gemini-flash-lite-latest",
 "world": {"items": [{"title", "url", "published", "source", "publisher", "feed", "origin",
                      "sentiment", "label", "relevance", "symbols", "sectors", "horizon", "reason", "engine"}],
           "count": 40, "sentiment": 0.08, "label": "neutral", "engine", "engine_reason",
           "feeds": [{"name", "label", "url", "ok", "items", "error", "seconds"}], "skipped": {"junk": 0, ...}},
 "india": {"...": "same"},
 "macro": {"engine", "reason", "model", "risk_score", "label", "themes", "sector_tilts", "summary"},
 "gemini": {"available", "reason", "model", "fallback_model", "calls_last_hour", "max_calls_per_hour",
            "paused_s", "paused_reason"},
 "timings_s": {"fetch": 2.02, "gemini": 0.04, "total": 2.06}, "budget_s": 20.0, "notes": [],
 "note": "news sentiment read by Gemini from headlines, not a forecast; it never changes a probability",
 "disclaimer": "<nsetrader.DISCLAIMER>"}
```

Block `sentiment` = relevance-weighted mean (relevance None counts 1); label bullish >= 0.125, bearish <=
-0.125. With the lexicon, `note` reads "news sentiment read by the lexicon from headlines (Gemini not used:
<reason>), not a forecast; it never changes a probability".

## 5. `newspicks.suggest()` (for `GET /api/news-picks`)

Steps and thresholds (`newspicks.THRESHOLDS`):

1. `market_news(budget_s=min(25, budget_s x 0.4))`.
2. One scan of `COMPANY_FEEDS` over `hours` (48): titles that name a stock of the universe
   (company_matcher per stock; 0.7 s for NIFTY 100, 1.9 s for NIFTY 500 cold).
3. Those headlines are scored once (`about="each company it names"`). Relevance to one company: Gemini's
   relevance, halved when Gemini's `symbols` list does not include the stock; lexicon: 1 / companies named;
   both halved for a list headline naming >= 4 stocks (`LIST_PENALTY_N`).
4. Shortlist (at most `shortlist` = 12): stocks with a headline of sentiment >= `POS_MIN` 0.25 and
   relevance >= `REL_MIN` 0.5, best first. Only these get the per-company ET site search (3 at a time,
   nsetrader.net pacing, 30-min cache; skipped once 75% of the budget is gone); new headlines are scored
   with the company in brackets.
5. News score = sum(w s r) / (sum(w) + 0.25), w = 0.5^(age_h / 24). **News candidate:** news score >=
   `NEWS_SCORE_MIN` 0.2, a headline with s >= 0.25 and r >= 0.5 in the last `FRESH_H` 48 h, and no relevant
   negative headline (s <= -0.25, r >= 0.5) newer than it.
6. **Sector candidate:** the digest tilts an index by >= `SECTOR_MIN` 0.3; up to `SECTOR_PER_INDEX` 3 stocks of
   that index whose own news score is not negative (positive news first, then NIFTY 50 members, then list
   order). The lexicon gives no tilts, so without Gemini there are only news candidates.
7. Rank: both -> 0.7 x news + 0.3 x tilt; news only -> news + 0.3 x max(0, tilt); sector only -> 0.5 x tilt.

Sector map (NIFTY list `Industry` -> `SECTOR_INDICES`): Automobile and Auto Components -> NIFTY AUTO;
Financial Services -> NIFTY FINANCIAL SERVICES (+ NIFTY BANK when the name contains "Bank", + NIFTY PSU BANK
for SBIN, BANKBARODA, PNB, CANBK, UNIONBANK, INDIANB, BANKINDIA, IOB, UCOBANK, CENTRALBK, MAHABANK, PSB);
Information Technology -> NIFTY IT; Healthcare -> NIFTY PHARMA + NIFTY HEALTHCARE; Fast Moving Consumer Goods
-> NIFTY FMCG; Metals & Mining -> NIFTY METAL; Oil Gas & Consumable Fuels -> NIFTY OIL & GAS + NIFTY ENERGY;
Power -> NIFTY ENERGY; Realty -> NIFTY REALTY; Consumer Durables -> NIFTY CONSUMER DURABLES; Media
Entertainment & Publication -> NIFTY MEDIA; Chemicals -> NIFTY CHEMICALS; Capital Goods, Construction,
Construction Materials, Telecommunication -> NIFTY INFRASTRUCTURE (nearest; no sectoral index of their own).
Not mapped (news candidates only): Consumer Services, Services, Textiles, Diversified.

```json
{"ok": true, "kind": "news_picks", "generated_at": "...", "source": "The Economic Times",
 "universe": "nifty100" | "custom", "universe_size": 100, "hours": 48,
 "engine": "gemini" | "lexicon" | "mixed", "engine_reason": null,
 "candidates": [{"symbol": "MARUTI.NS", "name": "Maruti Suzuki India Ltd.", "industry": "Automobile and Auto Components",
                 "sector_indices": ["NIFTY AUTO"], "basis": ["company news", "sector tilt"], "rank_score": 0.379,
                 "news_score": 0.349, "sector_tilt": 0.45,
                 "headlines": [{"title", "url", "published", "source", "publisher", "feed", "origin", "sentiment",
                                "label", "relevance", "symbols", "sectors", "horizon", "reason", "engine",
                                "relevance_to_company"}],
                 "headline_count": 2,
                 "reason": "ET 30-Nov 13:18: \"Maruti Suzuki inks pact ...\" read bullish (+0.60, Gemini); NIFTY AUTO tilted +0.45 by today's world and India headlines (...)."}],
 "symbols": ["MARUTI.NS", "..."],
 "macro": {"...": "as market_news"}, "market": {"world": {"sentiment", "label", "count"}, "india": {"...": ""}},
 "counts": {"scanned_headlines": 95, "naming_universe": 26, "companies_named": 23, "shortlist": 3, "candidates": 1},
 "thresholds": {"pos_min": 0.25, "neg_max": -0.25, "rel_min": 0.5, "news_score_min": 0.2, "fresh_h": 48,
                "half_life_h": 24.0, "sector_min": 0.3, "sector_per_index": 3},
 "timings_s": {"market_news", "scan", "score_scan", "company_search", "score_company", "total"},
 "budget_s": 60.0, "notes": [], "next_step": "picker.pick(..., symbols=result['symbols']) for technical confirmation",
 "note": "<NOTE or the lexicon note>", "disclaimer": "<nsetrader.DISCLAIMER>"}
```

`symbols` is ready for `picker.pick(capital, target_pct, period, ..., symbols=result["symbols"])`. Nothing
here is a technical confirmation or a forecast.

## 6. The analysis tab's news block (`newsscore.news`)

Same keys as before (DESIGN §10.3/§10.8) plus:

- block: `source: "The Economic Times"`, `pillar_engine: "lexicon"`, `engine` (who read the headlines:
  "gemini" | "lexicon" | "mixed"), `engine_reason`, `gemini: {engine, reason, model, calls, cached,
  mean_sentiment, bullish, bearish, neutral, note}`, `coverage.news_source`;
- item: `publisher` (ET section), `official` (true for NSE filings), `gemini` (`{sentiment, label,
  relevance, horizon, reason, symbols, sectors}` or null); filings have `source: "NSE filing"`; drivers
  carry `kind` and the same source labels;
- `sources`: "The Economic Times section feeds", "The Economic Times (Google News site search)",
  "NSE announcements (official filings)", "NSE event calendar" (was "Google News", "NSE announcements").

**The 0-100 pillar stays lexicon-based** (validated: 83.3% on the held-out headlines, no opposite-sign
error) and is deterministic offline, with or without a key. Gemini is shown per headline and never
blended. With one source every ET headline has the same outlet, so the breadth factor is 1 and the
aggregator weight never applies; several ET articles on one story still merge (48-h clustering) and
count once. The summary now says "N Economic Times headline(s) and M NSE filing(s)". NSE filings remain
scored by category (results from the filed numbers) and are listed apart from the headline count.
Gemini adds at most one call per analysis for headlines not read before (12-s timeout); analyze's second
pass hits the per-headline cache.

Changes analyze.py needs (read-only for this phase; phase 2):
- the progress text "Google News headlines and NSE announcements" (stage News) -> "Economic Times headlines
  and NSE filings";
- the data note "; headlines from Google News (India)" -> "; headlines from The Economic Times";
- optional: pass `gemini_timeout=min(12, remaining)` from the news task budget; show `news.engine` and
  `news.gemini.note` next to the news card. No change to weights, gates or the verdict.
- `.claude/skills/trader-analyze/SKILL.md` and README still say "Google News India headlines": update.

## 7. Vercel (api/index.py, vercel.json)

- Environment variables for the Vercel project (phase 2 lists them in the README): **`GEMINI_API_KEY`**
  (secret; leave unset to run on the lexicon), `GEMINI_MODEL` (optional, default
  `gemini-flash-lite-latest`), **`GEMINI_MAX_CALLS_PER_HOUR`** (optional, default 30 per instance; set lower
  for a public site), `NSETRADER_ACCESS_KEY` (existing, optional Basic auth: the best protection of the
  Gemini quota on a public deployment). `NSETRADER_CACHE` is set by api/index.py (`/tmp/nsetrader-cache`).
  There is no `.env` on Vercel; `env.get` reads `os.environ` first.
- Read-only deployment: every cache (ET feeds, Gemini answers, the seen-store) goes through
  `net.cache_path()` -> `/tmp/nsetrader-cache`, per instance. Every write is best effort
  (`newsfeed.fetch_cached` falls back to an uncached fetch on OSError, `SeenStore.save()` returns False,
  Gemini's `_cache_put` returns False).
- Quota: the cap is per instance (each warm instance has its own counter and cache); cached readings
  are reused across users of the instance; above the cap the cache still serves, the rest falls back to
  the lexicon with "Gemini hourly cap reached".
- Budgets: `/api/news` should call `market_news(budget_s=20)` inline (measured 2.1 s cold, 0.05 s warm
  without Gemini; a Gemini call is typically a few seconds); `/api/news-picks` `suggest(budget_s=60)`
  (measured 1.6-5.3 s cold without Gemini). Both stay far under Vercel's 300-s ceiling and never raise.
- No response may include the key: results carry only scrubbed reasons; `gemini.status()` has no key.

## 8. Big money

Broker calls now come from ET only: the site search `"<company>" target price
site:economictimes.indiatimes.com when:30d` (non-ET hosts and junk dropped, counted in a note) plus the
news block's ET headlines. Verified on 2026-12-01: that search holds mostly ET hub pages and no call on
RIL, M&M or TCS, so the broker-call component (A) will be absent more often than with the multi-outlet
search (it found 10 calls for RELIANCE on 24-Nov). That is the price of one source; the extractor itself
is unchanged and still runs on every ET headline the news block passes in. ET's recos feed
(`/markets/stocks/recos/rssfeeds/3053611.cms`, 33 of 50 items with extractable calls) would be the right
source but has not been updated since 14-May-2026; re-check it before using it.

## 9. Timings measured (2026-12-01, this network, no Gemini key)

| call | cold | warm (cache) |
| --- | --- | --- |
| one ET section feed | 0.2-2.0 s | 0 |
| `market_news()` (7 feeds in parallel) | 2.06 s | 0.05 s |
| `suggest("nifty100")` | 1.95 s (scan 0.71, 3 company searches 1.19) | 0.27 s |
| `suggest("nifty500")` | 5.28 s (market news 1.82, scan 1.85, 5 searches 1.60) | 1.6 s |
| `newsscore.news("RELIANCE.NS")` (ET + NSE filings + events) | 2.96 s | - |
| `company_news("HDFCBANK.NS")` | 0.56 s | - |
| Gemini, per call | not measured (no key yet); 20-s timeout, 12 s inside news() | 0 (cache) |

Gemini calls per cold run: market_news 3 (world, India, digest); suggest 3 + 1-2 (scan) + 0-1 (shortlist);
news() 0-1. With the per-headline cache a refresh 15 minutes later sends only the new headlines.

## 10. CLI and UI (phase 2)

- CLI: `python3 -m nsetrader news [--json]` -> market_news(); `python3 -m nsetrader news-picks [--universe
  nifty100|nifty200|nifty500] [--symbols ...] [--top 10] [--json]` -> suggest(); text output quotes the
  sentiment as a reading ("read bullish by Gemini"), the engine, the note and the disclaimer.
- Server: `GET /api/news?hours=24` and `GET /api/news-picks?universe=nifty100&top=10&symbols=A.NS,B.NS`
  (symbols optional, the .NS regex, at most 50; universe nifty50|nifty100|nifty200|nifty500; top 1-20).
  Hosted mode answers inline with the budgets above; local mode may run news-picks as a job.
- UI news panel: world and India columns (headline, ET section, time IST, a sentiment chip with the
  engine, the one-line reason), the macro card (risk label, themes, sector tilts as diverging bars), then
  the suggestions (basis chips "company news" / "sector tilt", the reason, the headlines, a "Check with the
  picker" action that calls /api/pick with `symbols`). Always show the note and the disclaimer; with the
  lexicon say "Gemini not used: <reason>".

## 11. Text DESIGN.md §10 should gain

> **10.9 News source and sentiment (2026-12-01).** Headlines come from one source, The Economic Times
> (`nsetrader/newsfeed.py`: ET section RSS feeds plus a per-company Google News search restricted to
> `site:economictimes.indiatimes.com`, ET hosts only, deduped by canonical URL and normalized title). NSE
> corporate announcements are the company's official filings, labelled "NSE filing" and counted apart from
> the headlines. `nsetrader/gemini.py` reads headline sentiment with Google Gemini (generateContent, JSON
> output, key in the `x-goog-api-key` header, 24-h cache, hourly cap, breaker); without a key or on failure
> the lexicon answers, labelled `engine: "lexicon"` with the reason. The news pillar's 0-100 score stays on
> the validated lexicon; Gemini's reading is shown beside it and never changes a probability or the score.
> `nsetrader/newspicks.py` gives world / India market news with a macro digest (`market_news`) and
> news-based candidates (`suggest`) whose `symbols` feed `picker.pick(symbols=...)`; every result says
> "news sentiment read by Gemini from headlines, not a forecast; it never changes a probability" and
> carries the disclaimer. Contract: docs/design/news.md.

## 12. Tests and fixtures

Fixtures (`tests/fixtures/news/`, captured 2026-12-01 16:50-17:15 IST through nsetrader.net, `<item>` blocks
kept byte for byte): `et-<feed>.xml` for stocks, stocks-news, markets, company, industry, economy,
international, world-business, us-stocks, commodities, forex (10-18 items each: those naming a NIFTY 100
stock plus a few others); `gn-et-<CODE>.xml` for RELIANCE, TCS, M&M, BAJAJ-AUTO (the alias query of
`google_site_query`, up to 30 items naming the company, 12 others, 2 older than 20-Oct);
`gn-et-target-<CODE>.xml` (the big-money query); `gemini/*.json` constructed in the documented
generateContent shape (score, macro, fenced, not-JSON, blocked, empty).

New tests: `tests/test_newsfeed.py` (18), `tests/test_gemini.py` (17), `tests/test_newspicks.py` (9); live
classes run with `NSETRADER_LIVE=1` (Gemini's also needs a key). Changed: see the final report.

## 13. Open issues

- Per-company ET recall is modest: Google's site index of ET is full of hub pages, and an ET story that names
  the company only in its body is dropped by the title rule (TCS: 3-4 kept items a month).
- "Tata Motors" is an alias of both TMPV and TMCV (newsscore.ALIASES), so a PV headline also counts for TMCV.
- Gemini has not been called live (the key is blank): prompts and schemas follow the documented REST shape and
  are tested on constructed fixtures only. Run `NSETRADER_LIVE=1 python3 -m unittest tests.test_gemini` once the
  key is set, and check the 404/503 fallback model name.
- The hourly cap and cache are per process / per Vercel instance, not global.
