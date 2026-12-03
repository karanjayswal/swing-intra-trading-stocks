# Market heat map (India and US): contract

Written 2026-12-02. Code: `nsetrader/mapcore.py` (market-neutral), `nsetrader/heatmap.py` (NSE),
`nsetrader/us/heatmap.py` (US only), `app/server.py` (`GET /api/heatmap`, `GET /api/us-heatmap`),
`app/static/heatmap.js` (tab "Heat map", `#heatmap`, `#heatmap/us`). Tests: `tests/test_heatmap.py`.
Mock samples: `app/mock/heatmap_*.json`, `app/mock/us_heatmap_*.json` (rebuild: `python3 app/mock/build_heatmap.py`).

## 1. What it is

One tile per stock of an index, sized by market cap (or equal), coloured by its move over a period, grouped by
sector. Beside it: breadth, what moved the map, lists (leaders, laggards, strong stocks in strong sectors, near a
52-week high, unusual moves, unusual volume), the sector table with a rotation label, and a guide to reading it.

**Honesty rules (non-negotiable).**
- Colours and every number describe the past. Nothing here is a forecast, a signal or a probability, and nothing
  here changes a probability: the odds of a move stay on the Analyze tab (`odds`, method V). A tile links there.
- Insight texts describe what happened ("31 of 50 rose", "Narrow move: ...") and never say buy, sell or "will".
- Maps over 3 months or more carry the survivorship note (built from today's index list).
- Every document carries `note` (`heatmap.NOTE`) and `disclaimer` (SEBI line for NSE; SEC/FINRA line for US).

## 2. Why these features (research, 2026-12-02)

Found by a web search. Where a tool's own page could not be read, its features are not claimed here.
- Treemaps nest sector > stock, size = market cap, colour = % change on a diverging scale with a visible clip
  (TradingView's widget offers group by sector, size by cap or volume, colour by 1D/1W/1M/3M/6M/YTD/1Y change,
  gap, relative volume and volatility; StockAnalysis: 1D, 1W, 1M, YTD, 1Y). Squarified layout: Bruls, Huizing &
  van Wijk (2000).
- Breadth: a cap-weighted map or index can be carried by a few giants while most stocks fall. So the page shows
  advances / declines, the size-weighted move, the typical (median) stock, the index, the share above the 20-day
  average, and who contributed the points. A divergence is "worth a closer look", never a signal.
- Momentum and reversal (as historical averages, with caveats): 3-12 month winners kept winning for months
  (Jegadeesh & Titman 1993); industry momentum explains much of it (Moskowitz & Grinblatt 1999); 1-month
  single-stock moves tend to reverse slightly (Jegadeesh 1990; French's ST_Rev). Momentum crashed in 2009 and costs
  eat into it. This is why the sector table shows 1W and 1M side by side, and why the guide says one day's colour
  is mostly noise.
- A move means more against the stock's own volatility: colour by "vs usual move" (move / (20-day daily sigma x
  sqrt(sessions))), 2x or more listed as unusual.
- About 8% of men have red-green colour deficiency: a blue / orange palette, signed numbers on tiles, a legend that
  names the clip, and a table twin of the map.

## 3. `mapcore` (market-neutral; imports nothing from nsetrader)

`summarize(rows, *, bench_pct=None, bench_name=None, gap_scale=1)` fills `weight_pct`, `contribution_pp`,
`vs_group_pp`, `vs_bench_pp` on each row and answers `groups` (cap-weighted and mean move, advances / declines,
best / worst), `breadth` (advances, declines, unchanged, of, pct_up, cap_weighted_pct, equal_weighted_pct,
median_pct, gap_pp, bench_pct, bench_name, above_sma20, above_sma20_of, above_sma20_pct), `contributors`
(up / down, top 5), `lists` and `insights` ({kind, tone, text}: breadth, trend, broad / large / narrow, groups,
near_high, unusual, volume). Without `bench_pct` the map's own size-weighted move is the benchmark and
`bench_name` says "this map, size-weighted". Narrow threshold: 0.5 pt x sqrt(sessions in the period).
`rotation(sectors, bench, "1m", "1w")`: leading / weakening / lagging / improving from the sector's lead over the
benchmark over 1 month and 1 week. A simplified relative-rotation view, not the proprietary RRG.
`history_stats(closes, volumes, last)`: sma20, above_sma20, sigma_pct (20 daily log moves), rvol (latest volume /
mean of the 20 before). `move_in_sigmas(change, sigma, sessions)`.

## 4. NSE (`nsetrader.heatmap.build(universe, period, *, now, offline, live)`)

Universes NIFTY 50 / 100 / 200 / 500 (`symbols.universe`, NSE industry as the sector). Periods 1d, 1w (5 sessions),
1m (21), 3m (63), 6m (126), ytd (last session of the previous year), 1y (the session on or before 365 days back).
Colour clip `SCALE_PCT`: 3, 6, 10, 15, 20, 25, 30 %.

Sources (free, keyless, through `nsetrader.net`, cached gzipped under `.cache/heatmap/`; verified 2026-12-02):
- `nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR<DDMMYY>.zip` -> `mcap<DDMMYYYY>.csv`: close, issue
  size and market cap of every security. Tile size = shares x price (rupees crore), full market cap; NSE's indices
  weight by free float, so the map and the index can differ (`size_basis` says so).
- the bhavcopy (`data.latest_bhavcopy`, shared cache): 1D close / prev close, volume, turnover, delivery %, gap,
  and the last 21 sessions for the 20-day numbers.
- `nsearchives.nseindia.com/content/CM_52_wk_High_low_<DDMMYYYY>.csv`: adjusted 52-week high / low.
- `ind_close_all_<DDMMYYYY>.csv`: every index's close for the sector table and the benchmark; NSE's `allIndices`
  API for live index values (best effort). `equity-stockIndices` answered 404 here and is not used.

**Splits and bonuses.** The bhavcopy is not adjusted (on TECHM's 1:1 bonus, 30 Nov 2026, PREV_CLOSE was the raw
₹1,813.90 against an open of ₹911). A share-count change of 20% or more between the two dates (or across the 20-day
window) sends that stock to the provider's split- and bonus-adjusted daily bars (`data.get_series`, the existing
Moneycontrol source). Without them (offline) only a simple ratio p/q (q <= 4, within 0.5%) is applied; anything
else (a preferential issue, a merger) leaves the move blank with the reason in the row's `note`.

**Demergers (2026-12-03).** A demerger does not change the share count, and NSE's files are not adjusted for it:
the bhavcopy's PREV_CLOSE, the market-cap file's closes and even the 52-week file (VEDL's high was still the
pre-demerger ₹795 in Dec 2026; its 1Y tile read -55%). A tile that looks cut (a fall of 40% or more over the
period, or 45% or more below its 52-week high) is re-read from `data.get_series`, which back-adjusts demergers from
NSE's ex-date open / previous close (`data.corporate_adjust`). When that series names a corporate action, its
closes give the move, the 52-week range and the history stats, and the row's `note` says so (VEDL 1Y: +20%). A real
fall reads the same on both, so a false alarm costs one download. Offline builds leave the rows as they are.

**Live.** Before NSE publishes the day's files (during the session and early evening): NIFTY 50 / 100 use the live
(delayed) daily bars of `data.get_many` for the last price (`live: true`, `as_of` today); NIFTY 200 / 500 show the
last published session and say so.

## 5. US (`nsetrader.us.heatmap.build(universe, period, *, now, source, deadline_s)`; US only)

Universes: `sp100` (bundled S&P 100, GICS sectors, every period) and `us500` (the 500 largest US companies in
Nasdaq's screener by market cap, Nasdaq's sector names, warrants / preferreds / non-US listings dropped; 1 day only;
not the S&P 500, said in `notes`).
Sources: `api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&download=true` (one request: last sale,
% change, volume, market cap for ~7,300 stocks; no timestamp, so the session comes from the NYSE calendar: today
once NYSE has opened, else the last close); `us.prices.load` bars (split-adjusted, completed sessions) for longer
periods, the 52-week high and the 20-day numbers; SPDR sector ETFs (XLK ... XLRE) plus QQQ and IWM against SPY for
the sector table (completed sessions). Bar downloads stop at `deadline_s` (25 s for 1 day, 90 s otherwise); stocks
without bars keep the screener's 1D move and lose the 20-day numbers. Dollars, `mcap` in $ billions, ET with IST.
Isolation: imports only `nsetrader.us.*` and `nsetrader.mapcore`; no NSE module imports it.

## 6. Document

`{kind: "heatmap"|"us-heatmap", market: "in"|"us", currency, mcap_unit, universe, universe_label, period,
period_label, periods, universes: [{key, label, periods}], scale_pct, as_of, from, published, live, delayed,
generated_at, timezone, size_basis, bench: {name, change_pct}, rows, groups, breadth, contributors, lists,
insights, sectors: [{name, label, kind: sector|size|theme, last, returns: {period: pct}, rs_long_pp, rs_short_pp,
quadrant}], sector_bench, rotation_windows, providers, notes, note, disclaimer}`; US adds `market_status`,
`generated_at_ist`, `seconds`. Row: `{symbol, name, sector, last, ref, change_pct, mcap, note, high52, low52,
from_high_pct, sma20, above_sma20, sigma_pct, rvol, move_sigmas, weight_pct, contribution_pp, vs_bench_pp,
vs_group_pp}`, NSE adds `turnover_cr`, `deliv_pct`, `gap_pct` (1D from files).

## 7. HTTP

`GET /api/heatmap?universe=nifty50|nifty100|nifty200|nifty500&period=1d|1w|1m|3m|6m|ytd|1y` and
`GET /api/us-heatmap?universe=sp100|us500&period=...` answer §6 plus `mock`, `cached`. `sector=<NSE sector index>`
or `sector=<ETF>` answers that sector's drill-down instead (§10; 400 `field` sector for anything else). 400 with `field` universe /
period (`us500` with a period other than 1d is a 400); 502 when nothing can be built (a stale copy is served with
`stale: true` when one exists); 503 `missing` when the module cannot be imported; 405 for other methods. Cached in
the server per (market, universe, period) with its own lock: 2 minutes while that market is open, 15 minutes
otherwise. Hosted (Vercel): synchronous, the same cache per instance. Mock mode serves the sample for the pair or
a 404 listing `samples`.

## 8. Mock samples

NIFTY 50 for every period, NIFTY 200 for 1 day, S&P 100 for 1d / 1w / 1m / 3m / ytd / 1y, US top 500 for 1 day,
captured live on 2 Dec 2026 by `app/mock/build_heatmap.py` (not shipped to Vercel).

## 9. UI (`static/heatmap.js`, DESIGN §7 rules)

Market switch India (NSE) | US (NYSE / Nasdaq); controls Index, Period (periods a list lacks are disabled with the
reason), Colour by (Move / vs index / vs usual move), Tile size (Market cap / Equal), Colours (Red / green, Blue /
orange; remembered per viewer in localStorage, try/catch). Breadth card; the map (squarified, sector header strips
that zoom into a sector; tiles are buttons with one tab stop and arrow-key movement, labelled with symbol, name,
sector and move; hover / focus tooltip) with a Map / Table switch (sortable table, the accessible twin) and a legend
naming the clip; side column with the chosen stock (numbers + "Analyze" link to `#analyze/<SYM>` or
`#analyze/us/<TICKER>`) and the lists; the sector table (cells coloured on each period's clip, rotation chip with
its numbers in the tooltip); the guide (collapsed) with sources; notes, note and disclaimer. Tile colours are seven
diverging steps (`--hm-*`, `--hmcb-*` in both themes and the no-JS copy) whose ink is >= 4.5:1 (tested). Phones:
taller map, one column, no horizontal page scroll.

## 10. Sector drill-down (added 2026-12-02)

Choosing a sector in the sector table opens the heat map of that sector's own stocks; with more than 20 members it
shows the 20 largest by weight and says what share of the index or fund they cover. Routes `#heatmap/sector/<INDEX>`
and `#heatmap/us/sector/<ETF>`; the banner names the source and the weight basis and has "Back to <list>".
- **NSE** (`heatmap.build_sector(index, period)`): members from NSE's constituent file per sector index
  (`archives.nseindia.com/content/indices/ind_nifty...list.csv`, `SECTOR_LISTS`, cached 7 days; 22 of 25 indices).
  NIFTY POWER, NIFTY TELECOMMUNICATIONS and NIFTY CONSUMER SERVICES have no file there: the NIFTY 500 stocks of the
  matching NSE industry stand in, marked "approximate" everywhere. Weight = the stock's share of the members' full
  market cap: NSE's own index weights use free float with caps and are not published as a file, so a low-float
  company (LIC in NIFTY MIDCAP 100) weighs more here than in the index; the page says which weight it uses.
- **US** (`us.heatmap.build_sector(etf, period)`): the Select Sector SPDRs' daily holdings file from State Street
  (`ssga.com/.../holdings-daily-us-en-<etf>.xlsx`, read with zipfile + XML, real fund weights, "as of" date) and, for
  QQQ, Nasdaq's Nasdaq-100 list weighted by market cap; cached 12 hours. IWM has no free list and is not clickable.
  Tiles are grouped by Nasdaq's industry.
- Both: tiles sized by that weight (`size_key: "index_weight_pct"`, "Index weight" on the size control), the
  benchmark is the sector index or fund itself (so "vs index" means against the sector), contributions and breadth
  are over the shown stocks; the document adds `drill: {index, label, kind, total, shown, shown_weight_pct, top,
  source, approximate, weight_basis[, as_of]}` and each row `index_weight_pct`. Sector rows carry `drill` and
  `drill_approx`. Nothing here changes a probability.
