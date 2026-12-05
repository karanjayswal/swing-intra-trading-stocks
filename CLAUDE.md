# swing-intra-trading-stocks

An NSE (India) stock finder for intraday and swing trades, plus the `trader-*` skill pack
adapted to the Indian market. The full contract every module follows is in
[docs/DESIGN.md](docs/DESIGN.md); read the section for the part you touch before editing.

## Rules that apply everywhere

- **Python 3.9+ standard library only.** No pip installs. JavaScript in the UI is plain ES2020, no build step.
- **Market rules (NSE cash market):** India Standard Time (UTC+05:30, no DST). Session 09:15 to 15:30.
  Opening range 09:15 to 09:30. Intraday entries 09:30 to 14:30. **Every day trade is flat by 15:15**,
  read from `market.flat_by(session_date)`: it returns 15:05 for sessions 2026-08-03 to 2026-12-04, because
  then F&O stocks stop continuous trading at 15:15 (closing auction) and brokers square off MIS
  from 15:05 (docs/research/india-rules.md); 15:15 from 2026-12-07 (and before 2026-08-03). Never later than 15:15.
  Trading days follow the NSE holiday list (`nsetrader/data/nse_holidays.json`, refreshed from NSE's API).
  Never hard-code NYSE hours, New York time, or US holidays.
- **Symbols:** keep `.NS` symbols exactly as given (`RELIANCE.NS`, `M&M.NS`, `BAJAJ-AUTO.NS`). A bare
  symbol is normalized by appending `.NS`. Strip `.NS` only at the edge where a broker API needs the
  bare NSE code. URL-encode `&`.
- **Money:** rupees, shown as `₹1,23,456.70` (Indian digit grouping). Whole shares (one exception: a US portfolio in
  Holdings records fractional quantities to 8 decimals, as US platforms report them; orders stay whole shares). Long by default.
  Intraday (MIS) shorts only when asked (side short/both); never swing shorts, never leverage.
- **Network:** this machine is behind a TLS-intercepting proxy. All HTTPS goes through
  `nsetrader.net` (CA bundle: `$NSETRADER_CA_BUNDLE`, `$SSL_CERT_FILE`, then `./cacert.pem`). Never
  disable certificate verification. Market data comes from Moneycontrol, then NSE archives (free,
  keyless); Yahoo answers HTTP 429 here and is used only when named in `$NSETRADER_PROVIDERS`.
- **News:** headlines from The Economic Times only, plus NSE filings; sentiment from Gemini
  (`GEMINI_API_KEY`) or the lexicon without a key; it never changes a probability (docs/design/news.md).
  Only the "what analysts say" block reads headlines from every publisher (docs/design/analysts.md).
- **US stocks:** `nsetrader/us` is US-only (NYSE/Nasdaq, dollars, ET) and isolated: NSE modules never
  import it and it changes no NSE rule (docs/design/us.md). It may use the market-neutral `analystcore` and
  `stocksummary`, which import only `net`, `env` and `gemini`, and `us/smc` runs the `smc` engine on daily bars
  in dollars (its note: not tested on US history). The US heat map (`us/heatmap`) may use the market-neutral
  `mapcore`, which imports nothing from nsetrader. US portfolios (`us/holdings`) may use the market-neutral
  `outlookcore` (imports only `indicators`) and `holdingsstore`'s storage backends under their own keys.
- **Demergers:** the provider may not adjust them (VEDL, ABFRL, RAYMOND). `data.get_series` back-adjusts a gap
  only when NSE's bhavcopy confirms the ex-date (factor = ex-date open / PREV_CLOSE; volumes unchanged) and drops
  zero-price placeholder bars; the heat map re-reads cut-looking tiles from those bars. Never adjust on a guess.
- **Tests:** `python3 -m unittest discover -s tests -t .` runs offline on fixtures in `tests/fixtures/`.
  Tests that touch the network run only when `NSETRADER_LIVE=1`.
- **Honesty:** probabilities are simulations from the stock's own history, never promises. Every
  user-facing result carries the not-investment-advice note.
- **NSE's website API is blocked (2026-12-03):** every `www.nseindia.com/api/` call answers HTTP 403 (Akamai); its
  archive files still work. Never try to get round the bot protection. Quarterly results fall back to StockAnalysis
  (`saresults`, owner's choice, switchable with `NSETRADER_RESULTS_FALLBACK`); shareholding and NSE filings say unavailable.
- **Analysis tab (DESIGN §10):** `search`, `analyze` (orchestrator), `odds` (method V), `smc`, `fundamentals`
  + `xbrl`, `newsscore`, `bigmoney`, `outlook` (levels by time frame and the long-term record, shared with
  Holdings, §10.11). Probabilities come from `odds` (method V) only, as "about N%" with the
  horizon and the base rate, never "will"; SMC, news, fundamentals, broker calls and the verdict never change
  a probability, and every SMC text carries `smc.EVIDENCE_NOTE`. No new Moneycontrol endpoints for this tab.
  Time frames General and 1d to 5y (§10.12): the odds stop at 3 months, so 6m / 1y / 3y / 5y get no probability of
  their own; they look ahead with `scenarios` (bear / base / bull from profit growth x P/E, stated assumptions, never
  a chance). The final analysis (`summary.conclusion`, Gemini or the rules) comes first and never advises.
- **Analysts and summary (docs/design/analysts.md), NSE and US:** `analysts` / `us/analysts` (Trendlyne,
  StockAnalysis, Tickertape, Nasdaq, Finviz, Zacks, Google News; switch with `NSETRADER_ANALYST_SOURCES`, the
  owner chose all on), `analystcore` (one view per firm, favour / neutral / against, at least 10 analysts or the
  site count it used), `stocksummary`. Gemini sums up, the rules without a key. Shown beside the verdict: they
  never vote and never change a probability. The US page is `us/analyze` (`#analyze/us/<TICKER>`).
- **Heat map (docs/design/heatmap.md), NSE and US:** `mapcore` (market-neutral), `heatmap` (NSE archive files:
  PR market cap, bhavcopy, 52-week, index closes; a share-count change of 20% or more reads the adjusted daily bars,
  never the raw bhavcopy), `us/heatmap` (Nasdaq screener + cached bars). Colours describe the past: no forecast,
  no "will", never changes a probability; every map carries the note and the disclaimer, and 3M+ maps the
  survivorship note.
- **Researched swing strategies (docs/design/strategies.md):** `strategies` (the 23 strategies of
  sofus-nl/swing-trading-strategies as causal daily-bar rules; imports only `indicators`), `scripts/research_strategies.py`
  (backtest with each strategy's own exits on ~12 years of NIFTY 50, vs random entry; ships
  `nsetrader/data/strategy_research.json`, report docs/research/swing-strategies.md). The swing picker runs the top five
  by default (`strategy_set` top5 / classic / both). A pick's strategy record (reliable / unreliable / too few / no
  record for the user's % and period) is a count of past signals, never a probability, and never changes the odds or
  the ranking.
- **Order flow (docs/design/orderflow.md):** `orderflow` (delivery-weighted and 1-minute bulk-volume delta, F&O OI
  states, deals; NSE archive files + Moneycontrol 1-minute bars, no tick data), the Analyze `order_flow` card and
  the "Order flow" tab (`GET /api/orderflow` + `/api/orderflow/board`: market depth, sector flow, bull / bear board). The per-time-frame reading (Gemini, or rules without a key)
  sits beside the measured evidence: "leans positive / negative" or "unclear", never "will" or a probability, and it
  never changes the odds, the verdict or the ranking. Find a trade adds `order_flow_ideas` (up to 3 more plans from
  the stocks money flowed into, same pipeline and bar, a Gemini or rules take); the main picks never change.
- **Holdings (docs/design/holdings.md):** `holdingsstore` (anonymous portfolios: random id, generated alias, SHA-256 of
  the edit key, per holding only symbol / qty / avg_price / buy_date; Upstash Redis on Vercel via `KV_REST_API_URL` +
  `KV_REST_API_TOKEN`, `trader/holdings/` locally, never `/tmp`), `holdingsimport` (any broker's XLSX / CSV / pasted
  rows read by column meaning; the file is never stored) and `holdings` (the view: the Analyze tab's own functions,
  descriptive only, odds from `odds` method V, never buy / sell / hold or "will"). Anyone can view; only the edit key
  edits. The edit key is never logged or stored in clear.
  US portfolios (holdings.md §11, owner's choice): a separate kind (`us/holdings`, `/api/us-holdings`,
  `#holdings/us/<id>`), dollars only, never added to rupees; the NSE holdings model stays as it is.