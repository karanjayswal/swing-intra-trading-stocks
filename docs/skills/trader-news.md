# trader-news on NSE: what changed

`.claude/skills/trader-news/news.py` was converted from the US pack (Yahoo Finance headline RSS for US
tickers, SEC EDGAR 8-K Atom feeds with a personal SEC User-Agent, Yahoo chart JSON, New York time) to
NSE India. It imports `nsetrader` (PROJECT_ROOT = three folders up) for the IST clock
(`market.now_ist`, `$NSETRADER_NOW`), `.NS` symbols and company names (`symbols.normalize`,
`symbols.nse_code`, `symbols.info`), TLS and the NSE cookie session (`net.fetch`, `net.nse_session`),
the move vs the previous close (`data.quote`) and rupees (`market.format_inr`).

Deleted: the SEC EDGAR feed, `company_tickers.json` CIK lookup and 8-K item table, the SEC User-Agent
requirement, the Yahoo chart endpoint, the New York / DST clock (`eastern_offset`, `to_eastern`),
`yahoo_symbol` (`BRK.B` -> `BRK-B`).

## Sources probed from this network (2026-11-24)

| source | result | use |
| --- | --- | --- |
| Google News RSS `news.google.com/rss/search?q="<name>"+NSE+when:Nd&hl=en-IN&gl=IN&ceid=IN:en` | 200, 20-100 items | default headline source; quote/chart/option-chain pages and results that do not name the company are dropped (counted in notes); since 2026-11-24 also Yahoo Finance's "(TCS.NS) interactive stock chart" and "(X.NS) Stock Price / Historical / Chart ... - Yahoo Finance" pages (`QUOTE_PAGE`) |
| Yahoo RSS `feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.NS&region=IN&lang=en-IN` | HTTP 429 | optional (`--sources google,nse,yahoo`); a 429 becomes a note |
| NSE `/api/corporate-announcements?index=equities&symbol=<CODE>&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY` (cookie session) | 200 JSON; without dates it returns the whole history (3 MB for RELIANCE) | replaces SEC 8-Ks; the date range is the `--hours` window |

## Command line (same shape)

Every US flag is kept: `--tickers --portfolio --watchlist --plan --state --hours --all --forms
--no-sec --no-moves --move-pct --user-agent --config --offline --now --dry-run --json`. Exit codes
unchanged (0 new items, 1 nothing new, 2 no tickers).

| flag | NSE meaning |
| --- | --- |
| `--tickers` | NSE symbols, normalized to `.NS` (`m&m` -> `M&M.NS`); `.BO` refused |
| `--no-sec` | headlines only, no NSE announcements; new alias `--no-filings` |
| `--forms` | **changed default**: `""` (all NSE categories; was `8-K`); a comma list keeps only matching NSE `desc` categories, e.g. `"Outcome of Board Meeting,Dividend"`. The old value `8-K` is ignored |
| `--user-agent`, `--config` | accepted and ignored (SEC only; hidden from `--help`) |
| `--sources` | **new**: `google,nse` by default; add `yahoo` to try Yahoo's `.NS` RSS |
| `--now` | IST without an offset (was UTC/ISO); `...Z` and offsets accepted |
| `--offline DIR` | **changed files**: `google-<CODE>.xml`, `yahoo-<CODE>.xml`, `nse-<CODE>.json`, and nsetrader price fixtures (`<SYMBOL>_5m.json.gz`, `<SYMBOL>_1d.json.gz`) |

## Changed output

| item | US | NSE |
| --- | --- | --- |
| times | `2026-10-19 08:04 ET` | `2026-11-23 18:34 IST` |
| move line | `TSLA 366.48 +3.31% vs yesterday's close 354.72 at 10:52 ET  MOVING` | `TCS.NS ₹2,456.20 +3.37% vs previous close ₹2,376.20 at 10:00 IST  MOVING`; on another day `at 15:30 IST on 2026-11-23` |
| tags | earnings, analyst, legal, deal, capital, people, risk, halt, regulatory, macro | **results** (replaces earnings), dividend, board meeting, order win, deal, regulatory, block/bulk deal, rating, analyst, legal, people, capital, risk, halt, macro (Indian terms: SEBI, RBI, NCLT, CRISIL/ICRA, QIP/OFS, upper/lower circuit, repo rate, FII/FPI ...) |
| `!` important | 8-K items 1.03, 1.05, 2.02, 2.04, 2.06, 3.01, 4.02, 5.01, 5.02 | NSE categories/texts: outcome of board meeting, financial results, dividend, credit rating, acquisition/merger/scheme, change in management, cessation, resignation, insolvency, default, fraud, clarification, spurt in volume, buyback, bonus, split, order awards, bulk/block deal, suspension, penalty |
| footer | "... Not financial advice." | "... open the story or the NSE filing before acting. Not investment advice." |

JSON (`--json`): kept `checked, moves[], items[], notes[]`; `checked` and item `time` are IST ISO;
added `timezone: "IST"`; `moves[]` keeps `ticker, price, prev_close, pct, time, moving` and adds
`provider`, `currency: "INR"`. Items keep `id, source, kind, ticker, title, summary, link, time,
touches, tags, new` (filings also `form`, `important`); added `publisher` (Google News),
`mentions`, `company` (NSE). NSE ids are `nse:<seq_id>`; headline ids stay `rss:<guid>`.

## Files

| file | kept | added / changed |
| --- | --- | --- |
| `trader/state/news.json` | `seen {fingerprint: stamp}`, `last_check`, 30-day expiry | stamps are IST ISO (UTC stamps still read); `ciks` is no longer written (left alone if present) |
| `trader/watchlist.json`, `trader/plan.json`, `trader/portfolio.json` (read) | `hits[].symbol/ticker/name`, `symbol`, `positions[].ticker/symbol/name` | symbols normalized to `.NS` |

## Tests

`python3 -m unittest tests.skills.test_news` (21 tests, offline, fixtures in
`tests/fixtures/skills/trader-news/`): Google News parsing and publisher split, NSE announcement
parsing with IST times, URL encoding of `M&M` (`%26`), the results-day filings of TCS (8-Oct-2026) and
M&M (5-Nov-2026) tagged and flagged, Indian tags, mentions (`TCS` vs `Tech Mahindra`, `NSE:M&M` vs
`M&MFIN`, `Bajaj Auto` vs `Bajaj Finserv`), quote-page and off-topic filtering, de-duplication,
seen-once state, moves (and on the 24-Nov holiday), `.BO` refused, the NSE cookie session and a Yahoo
429 through a stubbed `net.fetch`. Live: `NSETRADER_LIVE=1`.
