# US stock recommendations (`nsetrader/us/`)

Contract for the US stock pick, written 2026-12-01 (phase 1: the engine, the CLI and the skill).
Phase 2 wires it into the server (`POST /api/us-pick`), the UI (a "US stocks" tab) and the main CLI;
everything phase 2 needs is pinned here. The NSE contract stays in `docs/DESIGN.md`; section 9 below is
the text to add there.

## 1. Scope and isolation

- Everything US lives in `nsetrader/us/`. NSE modules never import it (a test greps for it:
  `tests/test_us_market.py::TestIsolation`), and it changes no NSE rule or constant. It reuses only
  `nsetrader.net` (HTTPS, CA bundle, cooldowns, disk cache), `nsetrader.env` (settings),
  `nsetrader.indicators` (pure maths) and `nsetrader.DISCLAIMER`; since 2026-12-02 also the market-neutral
  `nsetrader.analystcore` and `nsetrader.stocksummary` (they import only `net`, `env` and `gemini`; tested in
  tests/test_analysts.py) for the US analysis page (docs/design/analysts.md), the market-neutral
  `nsetrader.mapcore` (imports nothing from nsetrader) for the US heat map (docs/design/heatmap.md); since 2026-12-04 the
  market-neutral `nsetrader.outlookcore` (imports only `indicators`) and the storage backends of `nsetrader.holdingsstore`
  (Store, ids, aliases, edit-key hashing; never its NSE `clean`) for US portfolios (`us/holdings`, docs/design/holdings.md
  §11); and `nsetrader/us/smc.py` runs the
  price-structure engine `nsetrader.smc` on daily bars, worded in dollars (`smc.money_format`).
- `nsetrader.simulate` and `nsetrader.odds` are NOT reused: `simulate.first_passage` dates its horizon
  with the NSE calendar (`market.add_trading_days`, IST seeds) and `odds` (method V) is built from
  pooled NIFTY 500 excursion tables. `nsetrader/us/engine.py` has its own small block-bootstrap
  first-passage simulation with the same rules (gap at the open, stop first when one bar touches both).
- US rules (only here): America/New_York via `zoneinfo` (a built-in 2007 US DST rule when the tz
  database is missing; tested equal to zoneinfo over 2026-2027), NYSE regular session 09:30-16:00 ET,
  13:00 early closes, NYSE holidays 2026-2028 bundled; dollars `$1,234.56`; whole shares; long only, no
  leverage, no shorting; daily bars only (no intraday US picks). Times are ET with IST beside them.

## 2. Files

```
nsetrader/us/
  __init__.py        recommend, format_text, load_universe, universes, DISCLAIMER_US, US_DISCLAIMER, LRS_NOTE, FEES_NOTE
  __main__.py, cli.py   python3 -m nsetrader.us [pick|status] ...
  pick.py            recommend() and format_text() (the orchestrator)
  market.py          ET/IST clock, NYSE calendar, sessions, market_status, format_usd, format_et_ist
  prices.py          daily bars: Nasdaq (primary), CNBC (fallback), Breaker, cache
  engine.py          setups, simulate, p_fill, history, size, sell_fees, about, parse_horizon, parse_money
  fundamentals.py    SEC companyfacts -> metrics -> 0-100 score with coverage
  copycat.py         13F-HR of notable filers -> NEW/ADDED/TRIMMED/SOLD OUT per ticker
  news.py            Nasdaq per-symbol RSS headlines, tagged
  sources.py         Source (live or offline folder), SEC headers and pacing, best-effort cache helpers
  LICENSE-trader-skill.txt   MIT notice for the parts ported from trader-skill
  data/sp100.csv           ticker,name,sector,cik,sec_title (101 rows)
  data/universes.json      {"sp100": {file, label, count, source, as_of, fetched, note}}
  data/nyse_calendar.json  holidays + early closes 2026-2028, source and fetch date
  data/fees.json           SEC Section 31 and FINRA TAF rates with sources
  data/filers.json         10 notable 13F filers (6 in "default"), from trader-skill
  data/share_classes.json  CUSIP -> ticker for GOOGL/GOOG/BRK.A/BRK.B
tests/test_us_market.py, test_us_data.py, test_us_engine.py, test_us_signals.py, test_us_recommend.py
tests/fixtures/us/   prices/*.csv (5 tickers x 300 real Nasdaq bars to 2026-11-30), a trimmed Nasdaq and
                     CNBC answer, Apple companyfacts (trimmed), Berkshire submissions + two 13F tables
                     (trimmed), Apple's Nasdaq RSS (4 items)
.claude/skills/us-trader-pick/SKILL.md, pick.py
```

Runtime reads only `nsetrader/us/data/` (shipped with the Vercel function; `vercel.json` excludes
`tests/`, `docs/`, `.claude/`).

## 3. API

```python
from nsetrader.us import recommend, format_text

recommend(capital_usd=10000, target_pct=5, horizon="2w", risk_usd=None, risk_pct=None, top=5,
          universe="sp100", symbols=None, now=None, progress=None, *, deadline_s=None,
          signals=("fundamentals", "copycat", "news"), offline=None, workers=12, sim_n=2000) -> dict
format_text(result) -> str
load_universe(name="sp100") -> list[{"ticker","name","sector","cik","sec_title"}]
universes() -> {"sp100": {...}}
```

- `capital_usd`, `risk_usd`: numbers or text (`"10k"`, `"$2,500.50"`, `"1.5m"`; `engine.parse_money`).
- `target_pct`: the % move wanted, 0 < x <= 100.
- `horizon`: `Nd` (sessions), `Nw` (5N), `Nm` (21N), or an int; 1-126 sessions. `"intraday"` raises
  ValueError (daily bars only).
- Risk budget: `risk_usd` if given, else `capital x (risk_pct or 1) / 100`; dollars win when both are
  given; a budget over 10% of capital is allowed with a warning.
- `top`: picks returned including the best (default 5: best + 4 alternatives).
- `symbols`: list or "AAPL, MSFT" text; `brk-b`/`BRK/B` -> `BRK.B`. Rows come from the universe when
  listed there; otherwise the CIK and name come from SEC's `company_tickers.json` (cached 7 days).
- `now`: aware datetime, naive ET datetime, or `"YYYY-MM-DD HH:MM"` ET (`... IST`, `...Z` also);
  `$NSETRADER_US_NOW` pins it when `now` is None.
- `progress(stage, done, total, message)`, stages `Universe`, `Prices`, `Setups`, `Done` (the same
  signature as `picker.pick`).
- `deadline_s`: total time budget; default 240 s when `$VERCEL` is set, else 600 s. Phases: prices up
  to 60% of it, analysis to 80%, signals to 95%, the 13F thread joined by 97%. Running out gives a
  partial result (`data.partial: true` and an "Out of time ..." warning), never an exception.
- `signals`: any subset of `fundamentals`, `copycat`, `news`; `()` = technical only. Signals never
  change a probability (tested).
- `offline`: a folder laid out like `tests/fixtures/us/` (no network at all).
- Raises ValueError for bad input only (capital <= 0, target out of range, bad horizon, empty symbols,
  unknown universe). Data failures are reported in the result.

CLI (`python3 -m nsetrader.us`): `pick` (default) or `status`; `--capital`, `--pct`, `--horizon`,
`--risk` | `--risk-pct`, `--top`, `--universe`, `--symbols A B C`, `--now`, `--deadline`,
`--no-fundamentals`, `--no-copycat`, `--no-news`, `--offline DIR`, `--workers`, `--json`, `--quiet`.
Exit 0 = a best stock, 1 = none passed, 2 = bad input or no data loaded.

## 4. Result JSON

```text
{
 "kind": "us-pick", "market": "US",
 "query": {"capital_usd", "target_pct", "horizon", "horizon_sessions", "horizon_label", "risk_usd",
           "risk_source": "amount"|"pct", "risk_pct_of_capital", "top", "universe", "symbols"|null, "signals"},
 "best": Pick | null,
 "alternatives": [Pick],            # recommended ones when best exists; else the closest, recommended false
 "no_best_reason": str | null,      # plain words, with a count of why candidates failed
 "candidates_found": int, "candidates_passing": int,
 "base_rate": {"p", "text", "n", "basis"},
 "market_status": {"state": "open"|"closed"|"holiday", "reason", "now_et", "now_ist", "session_date",
                   "open_et", "close_et", "early_close", "holiday", "next_open_et", "next_open_ist",
                   "text", "warning"},
 "plan_window": {"start", "end", "first_open": {"et","ist","text"}, "last_close": {"et","ist","text"}},
 "data": {"universe", "requested", "loaded", "analysed", "failed": [{"ticker","reason"}] (<= 30),
          "failed_count", "skipped": [{"ticker","reason"}] (<= 30), "skipped_count",
          "providers": {"nasdaq": n, "cnbc": n, "fixture": n}, "cached": n, "breaker": {provider: why},
          "as_of": {"session", "et", "ist", "text"}, "generated_at": {"et","ist","text"},
          "sources": {...}, "timings": {"prices_s","analysis_s","signals_s","total_s"},
          "deadline_s", "partial": bool, "offline": bool, "copycat_filers": [{cik,name,person,period,filed,accession,prior_period,error}]},
 "warnings": [str],
 "notes": {"lrs", "fees", "copycat", "probability"},
 "disclaimer": nsetrader.DISCLAIMER + " " + DISCLAIMER_US,
 "disclaimer_us": DISCLAIMER_US
}

Pick = {
 "rank", "ticker", "name", "sector", "cik",
 "last": {"price", "date", "text", "provider"},
 "setup": {"id": "breakout_20d"|"pullback_ema20", "label", "score" (0-100), "mode": "market"|"extended"|"pending"},
 "entry": {"price", "type": "market"|"stop", "how", "valid_until" (date), "text"},
 "stop": {"price", "basis", "pct", "text"},
 "target": {"price", "pct", "text", "chart_resistance" (52-week high above the entry) | null},
 "qty": int,
 "position": {"qty", "value", "capital_used_pct", "limited_by": "risk"|"capital", "limit_note", "risk_budget",
              "risk_per_share", "max_loss" (fees included), "profit_at_target" (net), "skip_reason",
              "fees": {"at_stop": {"sec","taf","commission","total"}, "at_target": {...}, "commission": 0.0, "note"}},
 "probability": {"p", "text": "about 36%"|"under 3%"|"over 97%", "p_stop", "p_neither", "p_fill", "p_fill_text",
                 "overall" (p x p_fill), "overall_text", "rank_score", "ev_r", "ev_r_net", "horizon" (label),
                 "horizon_sessions", "start", "end", "base_rate", "base_rate_text", "base_rate_basis",
                 "method", "n", "seed", "statement" (one honest sentence), "conditional_on_fill": bool},
 "duration": {"median_sessions", "p25", "p75", "eta_date", "text"},
 "reward_risk", "expected_usd", "expected_usd_note",
 "reasons": [str],
 "signals": {"technical": {"setup","setup_score","trend","trend_text","rsi","atr_pct","rvol","ema20","ema50",
                           "ema200","high_52w","low_52w","score_parts"},
             "fundamentals": {"available","score" (0-100|null),"coverage" (0-1),"checks":[{name,value,score,weight,text}],
                              "pe","text","metrics","as_of","filed","source"} | null when not requested,
             "copycat": {"available","score","items":[{filer,person,status,change_pct,pct_of_13f,shares,period,filed,issuer}],
                         "text","filers_checked","caveat"} | null,
             "news": {"available","items":[{title,link,published,published_et,by,tickers,tags}],"counts","caution",
                      "text","source","total"} | null},
 "verdict": {"label": "Bullish"|"Neutral"|"Bearish", "score", "agreement": "2/4", "parts", "text"},
 "history": {"n","target_first","stop_first","neither","open","hit_rate","from","to","events","text","note"} | null,
 "warnings": [str],
 "recommended": bool, "not_recommended_reason": str | null
}
```

Every user-facing view must show `disclaimer`, and for the user in India `notes.lrs`.

## 5. Method

Per stock, on the last COMPLETED daily bar (a bar dated after `market.last_completed_session(now)` is
dropped before anything is cached or analysed):

1. Indicators (`nsetrader.indicators`): EMA 20/50/200, RSI 14, ATR 14 (Wilder), relative volume vs
   the 20 bars before, rolling highs/lows. At least 220 bars.
2. Setups (`engine.detect`, no look-ahead; tested bar by bar against truncated series):
   - `breakout_20d`: close above the highest high of the 20 bars before, volume >= 1.5x average, close
     above EMA200. Within 1% past the level: buy at the close (`market`); further but within 1 ATR: a
     buy-stop one cent above the bar's high (`extended`); not fired yet but within 1 ATR below the level
     in an uptrend: a buy-stop one cent above it (`pending`, take it only on volume).
   - `pullback_ema20`: EMA20 > EMA50 > EMA200 and close above EMA50, a low within 1% of EMA20 in the
     last 3 bars, close >= 99.5% of EMA20, RSI 40-65: buy-stop one cent above the bar's high.
   - Stop: structure (10-day low / 5-day low) - 0.25 ATR, distance clamped to [0.5 ATR,
     min(3 ATR, 10%)], rounded down to the cent. Entry rounds up. Target = entry x (1 + pct/100),
     rounded down. `valid_until` = 2 sessions.
   - Score 0-100: trend 30, volume 20, RSI zone 20, room to the 52-week high in R 15, ATR% band 15.
3. Probability (`engine.simulate`): 2,000 paths x horizon sessions, a block bootstrap (5 consecutive
   past bars as ratios to the prior close) from the stock's last 500 completed bars; gap at the open
   exits at the open; a bar touching both levels counts as the stop; neither -> out at the last close.
   Deterministic seed (sha256 of ticker + last bar date). `p_fill`: the same bootstrap, odds that a
   buy-stop trades within 2 sessions.
4. Base rate: for every scanned stock, entry at its close, stop 2 ATR below, the same target % and
   horizon; the median of those simulated chances (`base_rate`).
5. Sizing (`engine.size`): the most whole shares with qty x entry <= capital and qty x (entry - stop)
   + sell fees at the stop <= risk budget. Commission $0. Sell fees: SEC Section 31 $20.60 per $1M
   sold (from 2026-04-04, SEC advisory 2026-2) and FINRA TAF $0.000166/share, max $8.30 (last known
   rate; finra.org answered 403, not re-verified), each rounded up to the cent.
6. Eligibility and rank (the NSE picker's rule, DESIGN §5 step 6, in dollars): qty >= 1, reward:risk
   >= 1, ev_r_net > 0 (average R after fees), p x p_fill >= 0.10. Rank by p x (0.75 + 0.25 p_fill),
   then ev_r_net, setup score, ticker. Per stock the setup with the higher rank score is kept.
7. For the picks only: the walk-forward `history` of the setup on that stock (one trade at a time;
   shown beside, never blended into the probability), fundamentals, copycat, news, verdict.
8. Verdict: technical +1 (setup score >= 60 in an uptrend) / -1 (below EMA200) / 0; fundamentals +1
   (score >= 60) / -1 (< 40) / 0, only with coverage >= 50%; copycat sign of (NEW+ADDED) - (TRIMMED+SOLD
   OUT); news -1 when a legal/risk-tagged headline appeared in 7 days, else 0. Total >= 2 Bullish, <= -1
   Bearish, else Neutral; `agreement` = signals with data that point the same way.

Fundamentals score (`fundamentals.score`): revenue growth YoY (0% -> 0, 20%+ -> 1, weight 2), diluted
EPS growth YoY (same, 1), TTM net margin (0 -> 0, 25%+ -> 1, 1), TTM operating margin (0 -> 0, 30%+ -> 1,
1), debt to equity (2.0+ -> 0, <= 0.3 -> 1, 1; skipped for the Financials sector), TTM EPS > 0 (1).
Score = weighted mean of the checks with data; coverage = their share of the weight. Missing stays
missing (banks have no operating margin). P/E = price / TTM EPS when positive (dropped below 2: another
share class's EPS, as Berkshire's). Q4 is derived as the 10-K year minus three 10-Qs (`derived_quarter`).

## 6. Data sources (verified 2026-12-01 through `nsetrader.net` and the proxy CA bundle)

| use | URL | result |
| --- | --- | --- |
| daily bars, PRIMARY | `https://api.nasdaq.com/api/quote/<T>/historical?assetclass=stocks&fromdate=<today-760d>&limit=9999&todate=<today>` with Origin/Referer `https://www.nasdaq.com` | 200 JSON, ~1.3-2.7 s, ~500 rows newest first, `$`-strings, split-adjusted (NVDA 2023 closes ~$14). A window whose `todate` is in the past answered 0 rows. `BRK.B` works (`BRK%2FB` 404) |
| daily bars, FALLBACK | `https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=<T>` | 200 JSON, 500 daily bars (2 years despite the name; `5Y` is weekly, `2Y`/`3Y` have no `barData`), split-adjusted, `BRK.B` works |
| (rejected) Yahoo chart / RSS | `query1.finance.yahoo.com/v8/finance/chart/AAPL`, `feeds.finance.yahoo.com/rss/2.0/headline?s=AAPL` | 429 |
| (rejected) stooq | `https://stooq.com/q/d/l/?s=aapl.us&i=d` (also `&apikey=`) | 200 but an HTML "requires JavaScript to verify your browser" page; `/q/l/` quote CSV 404 |
| (rejected) Cboe | `cdn.cboe.com/api/global/delayed_quotes/charts/historical/AAPL.json` | 403 |
| (rejected) Moneycontrol US | `priceapi.moneycontrol.com/techCharts/usMarket/stock/history?symbol=AAPL...` | 404 |
| SEC tickers | `https://www.sec.gov/files/company_tickers.json` | 200, 0.8 MB (used only for symbols outside the bundled universe) |
| SEC facts | `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` | 200, Apple 3.9 MB (picks only; the derived summary is cached 24 h) |
| SEC filings | `https://data.sec.gov/submissions/CIK##########.json`, `https://www.sec.gov/Archives/edgar/data/<cik>/<acc>/index.json` and the information table XML | 200 (Berkshire's 13F-HR for 2026-09-30 filed 2026-11-16, acc 0001193125-26-463399) |
| SEC 8-K Atom (upstream trader-news) | `https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=...&type=8-K&output=atom` | 200 but ~7 s; not used |
| news | `https://www.nasdaq.com/feed/rssoutbound?symbol=<T>` | 200 RSS, ~1-3 s; an unknown symbol (`BRK-B`) is padded with general news, so items are kept only when `nasdaq:tickers` names the stock |
| (alternative) Google News | `https://news.google.com/rss/search?q=AAPL+stock&hl=en-US&gl=US&ceid=US:en` | 200; not used (one source) |
| NYSE calendar | `https://www.nyse.com/markets/hours-calendars` | 200; holidays and early closes 2026-2028 copied into `data/nyse_calendar.json` |
| fees | `https://www.sec.gov/rules-regulations/fee-rate-advisories/2026-2` | 200: $20.60 per million from 2026-04-04; `www.finra.org` 403 |
| universe | `https://en.wikipedia.org/wiki/S%26P_100` (edited 2026-11-15) | 200; 101 rows (GOOGL and GOOG) into `data/sp100.csv` |

SEC: a declared User-Agent `nsetrader-research research@example.com` (generic; no personal details),
override with `NSETRADER_SEC_USER_AGENT`; paced at 0.3 s per SEC host (at most ~6.7 requests a second
in all, under SEC's 10). Nasdaq 0.15 s, CNBC 0.2 s, nasdaq.com RSS 0.4 s minimum intervals (shared by
all threads, `net.set_min_interval`). A 429 trips the per-run `prices.Breaker` (and `net`'s host
cooldown); 4 network failures in a row also trip it; a ticker with no data does not.

## 7. Cache, deadline, Vercel

- Cache (best effort, never required; every write is wrapped so a read-only filesystem only loses
  speed): `cache_path("us", "prices", "<provider>-<TICKER>.csv")` (fresh while its last bar is the last
  completed session; otherwise refetched at most every 20 minutes; a stale copy is used with a note if
  every provider fails), `us/fundamentals/CIK*.json` (24 h), `us/13f/submissions-CIK*.json` (12 h),
  `us/13f/positions-<accession>.json` (forever: a filing never changes), `us/news/nasdaq-<T>.xml`
  (15 min), `us/sec/company_tickers.json` (7 days). On Vercel `api/index.py` sets
  `NSETRADER_CACHE=/tmp/nsetrader-cache`.
- Environment variables: none required, no secrets, no API keys. Optional: `NSETRADER_SEC_USER_AGENT`
  (a declared contact for SEC; set it in the Vercel project only with an address you choose to send),
  `NSETRADER_US_NOW` (pin the clock for demos), `VERCEL` (set by the platform; makes the default
  deadline 240 s).
- Hosted requests run inline with a 300 s ceiling: call `recommend(..., deadline_s=240)` (the default
  there). The cold S&P 100 run measured below uses about 12-18% of that budget.
- Open risk: the hosted region (`bom1`) talks to Nasdaq from a cloud IP; Nasdaq's CDN may answer
  differently there than from this network. The breaker moves to CNBC after a 429 or 4 failures in a
  row, so a blocked primary costs at most a few timeouts (20-25 s each, in parallel).

## 8. Timings (this laptop, Python 3.12, through the proxy, 2026-12-01)

| run | wall time | prices | analysis | signals |
| --- | --- | --- | --- | --- |
| S&P 100, empty cache, 8 workers | 42.7 s | 35.9 s | 0.35 s | 6.3 s |
| S&P 100, empty cache, 12 workers (default) | 28.8 s | 22.9 s | 0.34 s | 5.5 s |
| S&P 100, warm cache | 0.6 s | 0.15 s | 0.32 s | 0.01 s |
| S&P 100, warm prices, news expired | 6.5 s | 0.15 s | 0.32 s | 5.9 s |
| offline fixtures (5 stocks) | 0.05 s | | | |

Against the 240 s hosted budget, a cold run uses 29-43 s (12-18%).

## 9. Phase 2 wiring

Server (`app/server.py`; hosted: inline like `/api/pick`):

| method | path | body | answer |
| --- | --- | --- | --- |
| POST | `/api/us-pick` | JSON `{capital_usd, target_pct, horizon, risk_usd?, risk_pct?, top?, universe?: "sp100", symbols?: [str] or "A, B", signals?: [..]}` | `{"job_id"}` locally (a job like `/api/pick`, progress stages `Universe`, `Prices`, `Setups`, `Done`); hosted: the result inline. 400 `{"error","field"}` for the ValueErrors in §3 (`capital_usd`, `target_pct`, `horizon`, `risk_usd`, `risk_pct`, `symbols`, `universe`) |
| GET | `/api/job/<id>` | | unchanged; `result` is §4 (`result.kind == "us-pick"`) |
| GET | `/api/us-status` | | `nsetrader.us.market.market_status()` |

The server imports `nsetrader.us` lazily per request (503 `{"missing": "nsetrader.us"}` if it cannot).
Pass `progress` through and `deadline_s` (240 hosted; locally the default). Error texts must not carry
local paths.

UI: a third tab "US stocks", clearly labelled US only: dollars inputs (capital, risk in $ or %),
target %, horizon (2d, 1w, 2w, 1m, 3m; no intraday), optional tickers. Show the best pick card and the
alternatives like the NSE result, in `$` (never `₹`), times as `"... ET (... IST)"` using the `text`
fields, the probability `statement` verbatim, the signals with the verdict and its "never changes the
probability" text, every warning, `notes.lrs`, `notes.fees` and `disclaimer`. A partial result shows a
banner from `data.partial` and the "Out of time" warning.

Main CLI: `python3 -m nsetrader us [flags]` should call `nsetrader.us.cli.main(argv)` (same flags as
`python3 -m nsetrader.us`).

## 10. Text to add to docs/DESIGN.md

> ### 11. US stocks (added 2026-12-01; contract: docs/design/us.md)
>
> `nsetrader/us/` recommends US large caps (the S&P 100, or the user's tickers) for a dollar capital,
> a target %, a swing horizon (2d-126 sessions, no intraday) and a dollar risk. It is isolated: NSE
> modules never import it and it changes no rule in §3; its own rules are America/New_York time shown
> with IST, the NYSE session 09:30-16:00 ET with 13:00 early closes and NYSE holidays
> (`nsetrader/us/data/nyse_calendar.json`, 2026-2028 from nyse.com), dollars `$1,234.56`, whole
> shares, long only. Prices: api.nasdaq.com historical (primary) and ts-api.cnbc.com (fallback), both
> through `nsetrader.net`; Yahoo (429) and stooq (JavaScript check page) are not used. Setups: 20-day
> breakout on volume and pullback to EMA20 in an uptrend, stop from structure clamped to [0.5 ATR,
> min(3 ATR, 10%)]. The probability is a block-bootstrap first-passage simulation from the stock's own
> daily history, shown as "about N%" with the horizon and a base rate (median over the scan with a
> 2-ATR stop); eligibility and ranking follow §5 step 6. SEC fundamentals (0-100 with coverage), 13F
> copycat (Berkshire Hathaway and five other filers) and Nasdaq headlines are shown beside it with a
> verdict and never change it. Every result carries `DISCLAIMER` plus a US line (not a SEC/FINRA-
> registered adviser) and a neutral LRS note for India residents. API: `nsetrader.us.recommend(...)`,
> `format_text`, `python3 -m nsetrader.us`; server `POST /api/us-pick` (phase 2). Parts are ported
> from trader-skill (MIT; `nsetrader/us/LICENSE-trader-skill.txt`).

## 11. Attribution

Ported from trader-skill (https://github.com/Jakeschincariol/trader-skill, MIT, (c) 2026 Jake
Schincariol; the LICENSE is identical to `.claude/skills/trader-LICENSE.txt`), with the notice kept in
`nsetrader/us/LICENSE-trader-skill.txt` and in the module docstrings:

- trader-analyst/facts.py: concept lists, periods/quarterly (derived Q4)/series, the YoY match -> `fundamentals.py`
- trader-screener: the rule-and-score idea and "missing stays missing" -> `fundamentals.score`
- trader-copycat/edgar13f.py: filing choice, information-table parsing, value multiplier, aggregation,
  name normalisation and matching, the diff; `filers.json` and `share_classes.json` subsets -> `copycat.py`
- trader-news/news.py: the headline KEYWORDS tags -> `news.py` (sources changed: Yahoo is 429 here)
- trader-alerts/alerts.py: the NYSE calendar approach (re-checked against nyse.com) -> `market.py`
- trader-pelosi: not ported (House PTRs are PDFs and politicians' trades are outside this pick); the
  repo's existing `.claude/skills/trader-pelosi` stays the place for that.

## 12. Open issues

- FINRA TAF rate not re-verified (finra.org 403 from this network); `data/fees.json` marks it.
- The S&P 100 list is from Wikipedia, not S&P DJI; refresh `data/sp100.csv` on index changes.
- No earnings calendar: every pick warns to check the next report date. Nasdaq has one
  (`api.nasdaq.com/api/analyst/<T>/earnings-date`, not verified here) for phase 2.
- 13F coverage is six concentrated filers; Pershing Square's newest 13F-HR in EDGAR on 2026-12-01 is
  for 2026-03-31, and the signal says when a filer's quarter is older.
- Hosted (Vercel `bom1`) reachability of api.nasdaq.com and ts-api.cnbc.com is untested.
- NYSE calendar beyond 2028 is weekdays-only with a warning.
