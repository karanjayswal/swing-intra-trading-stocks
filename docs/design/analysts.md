# What analysts say, the stock summary, and Analyze a US stock

Contract written 2026-12-02. The owner asked for three things on "Analyze a stock": (1) the same page for US
stocks, (2) a short summary of the stock, and (3) for both markets, what different analysts say about it, gathered
from free sites, summed up by Gemini, with an indicator of how many are in favour and how many against, from at
least 10 analysts. The NSE rules (`docs/DESIGN.md` §3, §10.1) are unchanged; this file adds to them.

## 1. Honesty (non-negotiable, as DESIGN §10.1)

- Analyst views, the summary and the US verdict **never change a probability**. The NSE odds stay method V; the US
  odds come only from `nsetrader/us/odds.py` (the stock's own history). Tested: switching every analyst source off
  leaves the odds identical.
- The analysts block is **beside** the verdict: it is not a pillar and does not vote (the NSE weights of §10.3 and
  the US verdict of us.md §5 step 8 are untouched).
- Every analysts block carries `NOTE` = "What analysts published, gathered from free sites and headlines: not a full
  consensus and not a forecast. It never changes a probability." The summary carries "A summary of the readings on
  this page, not advice or a forecast. It never changes a probability."
- Gemini is told to use only the items it is given, add no number, make no forecast and never write "will" about the
  price; any "will" left in its text is replaced with "could". Without a key (or on a 429, the hourly cap, the
  breaker or a bad answer) the rules answer and the block says `engine: "rules"` with the reason.

## 2. Sources and their terms (verified 2026-12-02 from this network, through `nsetrader.net`)

The owner chose **all sources on** after being told the terms (2026-12-02). Each is switchable:
`NSETRADER_ANALYST_SOURCES` = `all` (default), `-finviz,-trendlyne` (all but these), `nasdaq,headlines` (only these)
or `none`. Ids: NSE `trendlyne`, `stockanalysis`, `tickertape`, `headlines`, `et`; US `nasdaq`, `finviz`,
`stockanalysis`, `zacks`, `headlines`.

| id | market | URL | what it gives | terms / robots.txt |
| --- | --- | --- | --- | --- |
| trendlyne | NSE | `https://trendlyne.com/research-reports/stock/<CODE>/` (`M%26M`) | ~20 broker research reports: date, broker, target, price at the call, Buy / Accumulate / Hold, upgrade / downgrade / target-change labels, report link; row 1 is Trendlyne's consensus target | robots allows the path; terms (`/terms/`, "Copyright & no retransmission") forbid copying or republishing without written permission |
| stockanalysis | NSE + US | `https://stockanalysis.com/quote/nse/<CODE>/forecast/`, `https://stockanalysis.com/stocks/<t>/forecast/` | S&P Global's count (strong buy, buy, hold, sell, strong sell; monthly), mean / low / high target, the latest ~5 named ratings with the analyst's name | robots allows; terms: "personal, manual use ... You may not use bots, scripts, scrapers" except "search engines, AI agents, or other crawlers that follow our robots.txt" |
| tickertape | NSE | `https://api.tickertape.in/search?text=<CODE>&types=stock`, then `https://www.tickertape.in<slug>` (`__NEXT_DATA__`) | number of analysts and the share with a buy rating (Refinitiv); the company description (used for the summary) | robots allows `/stocks/`; terms page not found |
| nasdaq | US | `https://api.nasdaq.com/api/analyst/<T>/targetprice`, `.../ratings`, `/api/company/<T>/company-profile` | buy / hold / sell counts, mean / low / high target, mean rating, the ~29 covering brokers (names cut at 15 characters), upgrades / downgrades, company description | api.nasdaq.com robots.txt disallows crawlers (as for the prices the app already reads there); terms page not found |
| finviz | US | `https://finviz.com/quote.ashx?t=<T>` | the chart's rating events: date, firm, upgrade / downgrade / reiterated, old → new rating, old → new target (~20 events, ~40 ratings for a large cap) | robots allows `/quote.ashx`; terms page not found |
| zacks | US | `https://quote-feed.zacks.com/index?t=<T>` | Zacks Rank 1-5 (a quantitative rank from estimate revisions: shown as kind `quant`, one view) | terms page not found |
| headlines | NSE + US | Google News RSS, every publisher: NSE `"<company>" (target OR rating OR brokerage OR upgrade OR downgrade) when:90d` (en-IN), US `"<T>" OR "<company>" (price target OR upgrade OR downgrade OR analyst rating) when:90d` (en-US) | named firms' calls in headlines (Mint, Business Standard, CNBC-TV18, Moneycontrol news, ET, Investing.com, Benzinga...); tip sites and rating aggregators are dropped (`JUNK_PUBLISHERS`) | the RSS feed the app already reads |
| et | NSE | the big-money pillar's Economic Times broker calls (`big_money.broker_calls`) | the ET headlines already read for §10.2 | as DESIGN §10.9 |

Rejected: marketbeat.com and marketscreener.com (HTTP 403), en.wikipedia.org REST (HTTP 429 here), Yahoo (429).
Not used: Moneycontrol (DESIGN §10.1: no new Moneycontrol endpoints for this tab). The news pillar keeps one source
(The Economic Times, §10.9); the all-publisher headlines feed this block only.

Politeness: one request a second to stockanalysis.com, finviz.com and trendlyne.com, 0.5 s to Tickertape and Zacks
(`net.set_min_interval`, shared by all threads); structured pages cached 6 h, headline searches 1 h
(`<cache>/analysts/`, `<cache>/us/analysts/`; `/tmp` on Vercel); a 429 cools the host down as everywhere.

## 3. Modules

```
nsetrader/analystcore.py   market-neutral core; imports only nsetrader.net, .env, .gemini (tested), so the US
                           package may use it (the isolation of us.md §1 stays one-way)
nsetrader/analysts.py      NSE: analysts(symbol, *, name=None, last_price=None, broker_calls=None, now=None,
                           budget_s=25) -> block   (broker_calls: a list or a function returning it)
nsetrader/stocksummary.py  market-neutral: summarize(*, company, ticker, market, currency, facts, about=None,
                           timeout=20) -> summary
nsetrader/us/analysts.py   US: analysts(ticker, *, name=None, last_price=None, now=None, source=None, budget_s=25)
                           -> block; profile(ticker, *, source=None) -> about | None
nsetrader/us/odds.py       US touch odds (§5)
nsetrader/us/search.py     search(query, limit=8, source=None), resolve(query, source=None)
nsetrader/us/analyze.py    analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None, offline=None,
                           deadline_s=None) -> page; format_text(page)
```

### 3.1 Method (analystcore)

1. Each source yields **views** (one firm's call: `firm, analyst, rating, stance, action, target, prev_target, date,
   source, url, title, kind` = rating | report | headline | quant) and **consensus rows** (a site's count).
2. Rating → stance: `favor` (buy, strong buy, outperform, overweight, accumulate, add, positive, top pick), `neutral`
   (hold, neutral, equal-weight, market / sector / peer perform, in-line, sector / market weight), `against` (sell,
   strong sell, underperform, underweight, reduce, negative). "Hold → Buy" reads the new rating; "Market Outperform"
   is favor; "Underperform" is against.
3. Headlines: Gemini reads them with the structured views and counts (one call: `read()`, schema `SCHEMA`) and
   returns the headlines that are a NAMED firm's call on this company (firm, rating, stance, action, target), the
   summary (2-4 sentences) and up to 3 points for and against. Unnamed "analysts", absurd targets (outside 0.3-3x the
   last price) and numbers it was not given are dropped. Without Gemini: the NSE rules extractor is the big-money one
   (`bigmoney.extract_calls`, rupee targets), the US one is `us.analysts.extract_calls` (firm list, upgrade /
   downgrade / initiate / target raised / cut / reiterate, rating word, "$X", "from $A to $B" -> B; a writer's own
   "my price target" and questions are skipped).
4. Merge (`merge_views`): firm names normalised (`firm_key`: "JP MORGAN SECUR", "J.P. Morgan" and "JPMorgan" are one
   firm), views older than 365 days or dated after today dropped, **one view per firm: its newest rated call** (an
   unrated headline wins only when the firm has no rated call), a missing target filled from the firm's call with the
   same view within 30 days (a Sell never borrows a Buy's target); `stale` when older than 180 days.
5. Indicator (`indicator`): counts of favour / neutral / against among the named views. When there are at least 10
   named views (the owner's minimum) they are the basis; otherwise the largest site count that splits favour and
   against (S&P Global via StockAnalysis, Nasdaq) is used when it is larger, and the text names it ("25 analysts
   counted by StockAnalysis (S&P Global): 24 in favour, 1 neutral, 0 against."). Fewer than 10 adds "read it as a
   hint, not a consensus". Label: favour >= 75% and against <= 10% "Strongly in favour"; against >= 60% and favour
   <= 15% "Strongly against"; favour >= 55% and > 2x against "Mostly in favour"; against >= 45% and > favour "Mostly
   against"; else "Mixed"; under 3 views "Too few views". Tone up / flat / down; `net` = (favour - against) / n x 100.
6. Targets (`targets`): median, low and high of the named views' targets within 180 days (0.3-3x the last price),
   with the implied move from the last price.

### 3.2 The block (`build_block`, both markets)

```text
{"available", "market": "NSE"|"US", "currency": "INR"|"USD", "company", "ticker", ("symbol" NSE),
 "views": [view + {"sources", "calls", "age_days", "stale"}] (<= 40, newest first), "views_total",
 "named": {"n", "favor", "neutral", "against", "unrated", "recent"},
 "consensus": [row], "indicator": {"basis": "named"|"consensus", "source", "n", "favor", "neutral", "against",
   "favor_pct", "neutral_pct", "against_pct", "net", "label", "tone", "enough", "named_n", "text", ("not_favor")},
 "targets": {"n", "median", "low", "high", "upside_pct", "low_pct", "high_pct", "last_price"},
 "covering": [firm] (US: Nasdaq's covering brokers),
 "summary": {"text", "favor_points", "against_points", "engine": "gemini"|"rules", "model", "reason", "cached"},
 "headlines_read", "headline_calls", "sources": [{"id", "name", "ok", "items", "count", "url", "error"}],
 "window_days": 365, "headline_days": 90, "min_analysts": 10, "enough", "note", "notes", "profile", "as_of",
 "seconds"}
```

Unavailable (no source answered, or all switched off): `{"available": false, "reason", ...}` with the same keys
empty. Each source fails soft and is listed with its error.

## 4. The summary (`nsetrader/stocksummary.py`)

`facts` are short plain sentences the page already shows (price and 52-week position, the verdict, what analysts
say with the median target, the odds answer with its base rate, the technical reading, fundamentals, news, big money
or 13F). `about` is the company description (NSE: Tickertape; US: Nasdaq company-profile). Gemini returns
`summary` (3-5 sentences: what the company does, then what the price, chart, results and analysts say, and the main
caution) and up to 4 `points` with a tone. Rules: the first sentence of the description plus the facts in order,
and the tone points. Shape: `{"text", "points": [{"tone", "text"}], "about", "engine", "model", "reason", "cached",
"note"}`. Since DESIGN §10.12 the same call also returns `conclusion`, the final analysis shown first on the page
(what favours, what argues against, which way and how strongly, the one thing to watch; never advice, checked by
`ADVICE`), with `conclusion_engine` and `conclusion_note`, and takes an optional `timeframe` (NSE only). Market-neutral (imports only gemini); same key, 24-h cache, hourly cap and breaker as the news.

NSE analysis (§10.3): new keys `summary` (after `market`) and `analysts` (after `big_money`); stages
`... "Big money", "Analysts", "Verdict", "Summary"`; timeouts `analysts` 35 s, `summary` 25 s; `data.timings_s`
adds both; `data.notes` adds "Analyst views from <sources> (beside the verdict; they never change a probability).".
The analysts task starts with the slow pillars (after Prices) and waits up to 20 s for the big-money first pass to
fold in its ET broker calls.

## 5. Analyze a US stock (`nsetrader/us/analyze.py`)

US rules as us.md §1 (dollars, ET with IST, NYSE calendar, long only, daily bars). Pipeline and stages:
`Search, Prices, Technical, SMC, Odds, Fundamentals, Analysts, 13F, News, Verdict, Summary`.

- **Search**: `us.search.resolve`: an exact ticker wins (`aapl`, `brk-b`, `BRK/B` -> `BRK.B`); names match the
  S&P 100 first, then SEC's `company_tickers.json` (cached 7 days, retried after 10 minutes when SEC did not answer),
  then ETFs from Nasdaq's ETF screener (VOO, QQQ; SEC's list names companies, not fund series; cached 7 days, rows
  marked `etf`, sector "ETF"; added 2026-12-04 for US portfolios),
  with aliases (google -> GOOGL, facebook -> META, berkshire -> BRK.B ...). Ambiguous / not found -> `{ok: false,
  kind: "us-analysis", reason, query, message, alternatives}` (CLI exit 3).
- **Prices**: `us.prices.load` (Nasdaq, then CNBC) and SPY (`assetclass="etf"`: Nasdaq's historical API needs it).
- **Technical** (0-100): trend 35 (EMA 20/50/200 as the picker), RSI zone 20, 3-month return vs SPY 20, volume 10,
  position in the 52-week range 15 (over the parts with data); >= 60 Bullish, <= 40 Bearish; the picker's setups.
- **SMC** (`us/smc.py`, added 2026-12-02 on the owner's request): the NSE engine `nsetrader.smc` (pure price
  structure: pivots, BOS / CHoCH, order blocks, fair value gaps, liquidity and sweeps, premium / discount, OTE) run
  on the daily bars through a small adapter (`BarsSeries`: 12:00 UTC per session date), worded in dollars via
  `smc.money_format` (a per-thread context; NSE text unchanged) and with its own evidence note: "SMC levels are
  descriptive. They have not been tested on US history; on NSE history they did not improve the odds of a rise
  beyond chance ... They never change the chances above." 1D only (US bars are daily). The block is the NSE
  timeframe block plus `drawables["1d"]` clipped to the chart's 260 bars; the page draws it on the daily chart
  with the NSE overlay primitive and lists it in the "Technical + SMC" card. It does not enter the technical
  score or the verdict.
- **Odds** (`us.odds`): 3,000 block-bootstrap paths (blocks of 5 consecutive daily bars of the last 500, seeded by
  ticker and last date) of 63 sessions; touch / close-at / dip probabilities for 1 day, 1 week, 2 weeks, 1 month,
  3 months x +1, 2, 3, 5, 7.5, 10, 15, 20, 30%; the 80 / 50 / 20% upside per horizon; the base rate is the same on
  SPY; `query.history` counts how often the stock's own last two years did it. Calibration note: "Not yet
  back-tested on US history: these are simulations from this stock's last two years, not a calibrated forecast."
- **Fundamentals** (SEC 0-100 with coverage), **13F** (copycat signal), **News** (Nasdaq RSS, 14 days), as the picker.
- **Verdict**: the picker's four signals (us.md §5 step 8) with this page's technical score; analysts shown apart.
- **Summary**: as §4 with the Nasdaq description.
- **Chart**: the last 260 daily bars with EMA 20/50/200 in the result (`chart.bars`); the SMC overlay comes from
  `smc.drawables["1d"]`.

Result keys (`KEYS`): `ok, kind ("us-analysis"), market ("US"), generated_at {et, ist, text}, query, ticker, name,
sector, industry, cik, alternatives, price, market_status, summary, analysts, odds, technical, smc, fundamentals,
copycat, news, verdict, chart, warnings, notes {lrs, probability, analysts}, data {providers, timings_s, offline,
notes, price_error}, disclaimer` (nsetrader.DISCLAIMER + DISCLAIMER_US). `offline=` reads every request from a
folder laid out like `tests/fixtures/us/` (analyst pages under `analysts/`). Hosted: `deadline_s` 240.
Measured: AAPL 11 s with a cold analyst cache (13F the slowest at 8 s), 0.1 s offline.

## 6. HTTP, CLI, UI

| method | path | body / query | answer |
| --- | --- | --- | --- |
| GET | `/api/us-search` | `q` (1-60 characters), `limit` 1-20 | `{"query", "results": [{"ticker", "name", "sector", "match", "score", "in_universe"}], "mock"}` |
| POST | `/api/us-analyze` | JSON `{query or ticker, target_pct? (0, 50], horizon? 1d|1w|2w|1m|3m}` | local `{"job_id"}` (stages above); hosted: the finished job; 400 `{"error", "field"}` |

`/api/analyze` (NSE) is unchanged apart from the two new keys and stages. Mock mode: `/api/us-search` ranks the S&P
100 offline; `/api/us-analyze` serves `app/mock/us_analysis_AAPL.json` for "apple" / AAPL. The NSE samples
`analysis_RELIANCE.json` and `analysis_M_and_M.json` carry both new blocks (`app/mock/build_analysts.py`, run last
by `build_analysis.py`).

CLI: `python3 -m nsetrader analyze <name>` prints SUMMARY (after the header) and WHAT ANALYSTS SAY (after BIG
MONEY); `python3 -m nsetrader.us analyze apple [--pct 5 --horizon 1w --offline DIR --json]` (also
`python3 -m nsetrader us analyze ...`).

UI ("Analyze a stock" tab): a market switch India (NSE) | US (NYSE / Nasdaq); US routes `#analyze/us/<TICKER>`;
the US typeahead reads `/api/us-search`. The NSE page shows the summary card after the header and the analysts card
after the odds; the US page (`static/us-analyze.js`) shows header, summary, verdict, odds, analysts, chart,
technical, fundamentals, 13F, news, warnings and the LRS note and disclaimer, in dollars only. The shared cards are
`static/analysts.js`.

## 7. Settings

| variable | meaning |
| --- | --- |
| `NSETRADER_ANALYST_SOURCES` | `all` (default), `-a,-b`, `a,b` or `none` (§2) |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_MAX_CALLS_PER_HOUR` | as DESIGN §12; each analysis adds up to two live Gemini calls (analysts, summary), cached 24 h |

## 8. Tests

`tests/test_analysts.py` (core, NSE sources, summary, the neutral modules' imports), `tests/test_us_analyze.py`
(US sources, odds, search, page, CLI, `/api/us-search`, `/api/us-analyze` real and mock), and the existing
`tests/test_analyze.py` / `test_analyze_server.py` (new keys, stages and hosts). Fixtures: `tests/fixtures/analysts/`
(Trendlyne, StockAnalysis, Tickertape and Google News for RELIANCE and M&M) and `tests/fixtures/us/analysts/` plus
`tests/fixtures/us/prices/SPY.csv`, captured 2 Dec 2026 and trimmed. Live: `NSETRADER_LIVE=1`.

## 9. Open issues

- No Gemini key on the build machine: the Gemini path is tested with a fake answer only; the live reading needs the
  owner's key (`NSETRADER_LIVE=1` with `GEMINI_API_KEY` set).
- The HTML sources (Trendlyne, StockAnalysis, Finviz, Tickertape) can change their markup without notice; each
  parser fails soft and the source is listed as failed.
- Google News answered HTTP 429 after many requests in one burst (2026-12-02, while probing); an analysis makes up
  to three Google News requests (ET news, ET targets, analyst headlines), each cached.
- Nasdaq has no analyst data for some tickers (ROKU: "Symbol not exists", BRK.B: "No record found"); Zacks has no
  rank for some (BRK.B, ROKU). Small NSE caps may have fewer than 10 named views: the page says so.
- Reachability from Vercel's `bom1` region of the four HTML sites is untested.

**Additions (2026-12-03).** `analysts.analysts(..., headlines=False, use_gemini=False)` reads the structured sites
only (the holdings' year view asks for a whole portfolio's targets at once and must not spend the Gemini cap);
`analystcore.build_block` / `read` take `use_gemini` (default True). The Gemini response schema must not contain an
empty enum value: the stance enum carried `""` until 2026-12-03 and Gemini refused every analysts request with HTTP
400 ("enum[3]: cannot be empty"); it is now `"unclear"`, and tests/test_gemini.py walks every schema. A 4xx answer's
body now reaches the reason (`net.NetError.body`), so a refusal names Google's own message; the "set GEMINI_API_KEY"
hint shows only when no key is set.
