# NSE stock finder: local web app

A single page served by a small Python standard-library server on `127.0.0.1`. You enter your capital,
the move you want, the time you can hold and the most you can lose; it answers with one stock, the entry,
the stop, the target, how long the move usually takes, the odds, the position size after Indian charges
and a step-by-step exit plan. Contracts: `docs/DESIGN.md` sections 6.1, 6.2 and 7.

## Run it

```
python3 app/server.py                  # live engine (nsetrader), opens http://127.0.0.1:8765/
python3 app/server.py --mock           # sample answers from app/mock/, no engine and no network needed
python3 app/server.py --mock --port 9000 --no-browser --mock-delay 1
```

In live mode the engine modules are imported on each request. While one is missing (for example
`nsetrader.picker`), the endpoint that needs it answers HTTP 503 with a JSON error naming the module, and
the page tells you to try `--mock`. Nothing else is needed: no pip, no build step, no Node.

## Demo pages (with `--mock`)

| URL | shows |
| --- | --- |
| `/?demo=swing` | 4% in 1 week on NIFTY 50, made on the 24 Nov 2026 holiday (BSE.NS pullback, reward:risk 1.25), its alternatives marked not recommended |
| `/?demo=intraday` | 0.8% intraday at 10:12 on Mon 23 Nov 2026, NSE open (BEL.NS VWAP reclaim; the other candidates are marked not recommended) |
| `/?demo=next` | 1% intraday after the close: a plan for Wed 25 Nov (DRREDDY.NS), every time with its day |
| `/?demo=none` | 10% in 2 days: no pick, the reason, the realistic %, and the closest candidates' full plans marked "Not recommended" |
| `/?demo=intraday&recheck=1` | the intraday sample, then "Re-check all" at once: the mock re-check (`livecheck.json`, 10:16 IST) invalidates BAJAJ-AUTO.NS and TCS.NS (their buy-stops traded in the 10:10 bar): dimmed rows with the reason, and the red ribbon when one is chosen |
| `/?demo=next` (also `/?demo=swing`) | live-check **caution** badges (DRREDDY.NS, the best pick, carries the caution warning; the swing sample's are judged on the last session because 24 Nov is a holiday) |
| `/?demo=news` or `/#news` | the News tab: market mood (risk-on, themes, sector tilts), world and India ET headlines, then the news-based ideas job (M&M.NS gets the picker's full card; the other ideas say why there is no trade plan) |
| `/?demo=us` or `/#us` | the US stocks tab, run with $10,000, 5%, 2 weeks: TMO best, ABBV and AAPL alternatives (AAPL carries the SEC fundamentals and Nasdaq headlines) |
| `/?demo=short` | intraday short sales (phase 3, `pick_intraday_short.json`, the real picker on the offline captures at 11:21 IST on Mon 23 Nov): 1% fall, KOTAKBANK.NS (a VWAP rejection short) best, AXISBANK.NS and ICICIBANK.NS not recommended; the SHORT chip, the "sell short / buy back" tiles, the short-sale rules, the orders in sequence (SELL, then the SL BUY) and the sell zone |
| `/?demo=both` | Long and Short ranked together (`pick_intraday_both.json`, 0.6% at 09:46 IST): RELIANCE.NS long best, a TATASTEEL.NS short among the alternatives, each row tagged with its side. Until the server routes side both to this file (see Mock data), the mock answers side both with the short sample |
| `/?demo=swing` (any long sample) | the zones on a long pick: buy zone, target zone with your target vs the chart's and the optional partial exit; the Side control with Short disabled (shorts are intraday only) |
| `/#analyze/RELIANCE.NS`, `/#analyze/M%26M.NS` | the NSE analysis samples, now with the summary card and "what analysts say" (10+ named views from the Trendlyne, StockAnalysis, Tickertape and headline captures of 2 Dec 2026) |
| `/#analyze/us/AAPL` | the US analysis sample (`us_analysis_AAPL.json`: `nsetrader.us.analyze` on `tests/fixtures/us`, Tue 1 Dec 2026 10:00 ET): 17 named analysts, Nasdaq and S&P Global counts, the SPY base rate; switch the tab to US and type "apple" |
| `?state=open\|closed\|holiday` | the market moment the mock reports (top bar, intraday vs next-session plan) |
| `?theme=light\|dark` | theme for this visit only; otherwise the page follows the OS and the Light / Dark switch remembers your choice in `localStorage` |

The mock results are fixed samples: your inputs do not change them (the page says "Sample result").

What the page does with a result (DESIGN.md section 7):

- **The answer first.** Under the Entry / Stop / Target / Duration tiles a one-line summary gives the
  quantity, the worst case against your risk budget, the chance of the target first and the ETA; the
  odds and the position come next, then the exit plan. A next-session plan puts the day on every time.
- **Only trades worth taking are recommended.** The engine's rule: a positive expected value,
  reward:risk of at least 1 (`inputs.min_rr`) and at least a 10% chance of the target first counting the
  odds the entry fills (a buy-above entry's odds are shown "if the entry fills", with the overall chance next
  to them). A pick
  with `"eligible": false` shows "Not recommended" and its `ineligible_reason` on its card, its row and
  a copied plan. With no eligible pick the page says why, gives the realistic % of the closest
  candidate, suggests what to change and shows the closest candidates' full plans, clearly marked.
- **No data** (`scanned.with_data == 0`) is an error card with the providers' notes and Retry, not a
  "no stock clears +3%" verdict. A chart that fails to load says so with Retry / Back to 1D.
- **Stale plans.** Once the entry window (`entry.valid_until`) or the session's flat-by has passed,
  the card says so and stops saying "Buy now"; a live intraday result older than 5 minutes says how old
  its prices are.
- **Live check on every pick** (docs/design/livecheck.md): a badge (`live_check.badge`, tone good / warn / bad /
  neutral / muted, the reason as its tooltip) with "as of HH:MM IST, provider, delayed", the score and an expandable
  list of the same-day signals (+ for, − against, · info); "Re-check now" on the card and "Re-check all" in the meta
  strip call `POST /api/livecheck {picks, mode, horizon}` and redraw the card and the rows without reloading the chart.
  An invalidated pick gets a red ribbon, dimmed levels and a dimmed, struck-through row with the reason; the best pick
  invalidated by a re-check puts a banner above the cards. The page never re-ranks and never changes a probability.
- **News per pick**: "In the news · The Economic Times": the headline count of the last 7 days, the mean reading, the
  latest 3 with sentiment chips, and the engine chip ("Gemini · model" or "word-list fallback: <reason>").
- **News tab** (`static/news.js`, docs/design/news.md): `GET /api/news` (market mood: risk label and score on a
  diverging bar, themes, sector tilts per NSE sectoral index; world and India headline columns with sentiment chips,
  section and time in IST) and the news-based ideas, a `POST /api/news-picks` job with the Find inputs: each idea's
  news reason beside the picker's own pick card (`heroCard`), or a compact card saying why there is no trade plan.
- **US stocks tab** (`static/us.js`, docs/design/us.md): US only, dollars (`NSEMoney.usd`, "$1,234.56"), ET with IST
  from the result's `text` fields, the NYSE clock (`GET /api/us-status`), `POST /api/us-pick` as a job; "about N%" with
  the base rate and the engine's statement verbatim, SEC fundamentals, 13F copycat, Nasdaq news and the verdict beside
  the odds, the LRS and fee notes and the disclaimer.
- **Side: Long / Short / Both** (docs/design/shorts-zones.md), sent as `side` to `/api/pick` and `/api/news-picks`. Short
  is enabled only with the intraday period (NSE cash shares can be sold short only for the day, MIS; no swing shorts, no
  F&O, no leverage): with a swing period it is disabled with that reason as its tooltip and hint, and a chosen Short
  switches back to Long. Choosing Short shows a note (the % is the target fall; the plan is bought back by the flat-by;
  NSE's auction penalty for a short not covered). The % label reads "Target rise", "Target fall" or "Target move", the
  form's footer line follows the side, and a 400 with `field: "side"` is shown under the control.
- **Short cards**: a "SHORT · intraday (MIS)" chip (neutral ink, never green or red), the tiles in the pick's own `texts`
  ("Sell short now", "Stop: buy back if price trades ₹Z", "Buy back (cover) at the target ₹Y"); the target's % reads
  "−1.00% fall" in the gain colour with the words "the short's gain", the stop's "+0.60% rise" in the loss colour; the
  chart labels "Entry (sell)", "Stop (buy back)", "Target (buy back)"; the price ladder runs target, entry, stop; the
  short-sale rules from the pick's warnings (auto square-off and the auction penalty, upper circuit, ASM / GSM / BE) in a
  box under the summary; "Orders, in sequence": SELL, then ONE SL BUY after the fill, then that order modified into the
  target buy or the flat-by buy. The live-check score is `score_for_plan` and its signals count "for" / "against" the
  plan's side. In a list with shorts every row carries a Long / Short tag; the engine's order is kept.
- **Zones on every pick** (long and short): "Buy zone ₹A–₹B" / "Sell zone" under the Entry tile (its text as the
  tooltip), "Target zone ₹A–₹B" under the Target tile when the chart's target is further out, bands on the chart, and a
  Zones block in the exit plan: the entry zone with the live check's `zone_status` chip (In the buy / sell zone, Not
  reached yet, Missed, Through the stop, No price yet; redrawn by "Re-check now"), the target zone with your target vs the
  chart target and the optional partial exit (or its `partial_note`), the stop as one price, and the note that zones
  never change the odds, the size or the ranking. The zone chip also sits next to the live-check badge.
- **Rupee fields** (`static/money.js`) take `2,500.50`, `30k`, `5L`, `2.5 lakh`, `1cr`, like the CLI;
  plain digits are regrouped as you type, anything else is left alone and either understood when you
  leave the field ("30k" becomes "30,000") or flagged.

## Files

| path | what |
| --- | --- |
| `server.py` | `ThreadingHTTPServer`, endpoints, input validation, job registry (results kept 30 min), mock mode |
| `static/index.html`, `styles.css`, `app.js`, `theme.js` | the UI (plain ES2020, no build). Dark and light themes; the OS preference is the default |
| `static/money.js` | rupee text for the Capital and Max loss fields, plus `usd()` / `parseUsd()` for the US tab (no DOM; the tests run it under JavaScriptCore) |
| `static/analysts.js`, `static/us-analyze.js` | the "what analysts say" and summary cards (both markets, `window.NSEAnalysts`) and the US analysis page (`window.NSEUSAnalyze`, route `#analyze/us/<TICKER>`, `GET /api/us-search`, `POST /api/us-analyze`) |
| `static/outlook.js` | "Levels and long term" (`window.NSEOutlook`): the levels table by time frame, the long-term record and its reasons, drawn the same way on the Analyze card and in each holding |
| `static/news.js`, `static/us.js` | the News and US stocks tabs (hash routes `#news`, `#us`; they reuse app.js's helpers and pick card through `window.NSEApp`) |
| `static/vendor/lightweight-charts.standalone.production.js` | TradingView Lightweight Charts v4.2.3 (Apache-2.0); attribution logo kept on every chart |
| `mock/*.json` | `/api/status`, `/api/job` results and `/api/chart` answers for `--mock` and the tests |
| `mock/build_mock.py` | rebuilds every mock file from real Moneycontrol bars |
| `mock/build_shorts.py` | phase-3 samples, offline: `pick_intraday_short.json` and `pick_intraday_both.json` from `nsetrader.picker.pick(side=...)` on `tests/fixtures/market`, the charts of their new symbols, `side` / `texts` / `zones` on the long samples (`picker._texts`, `picker._zones` on each pick's own levels), then `build_news_us.py`'s live check + news step over every pick sample and `livecheck.json` |
| `mock/build_analysts.py` | offline: the `analysts` and `summary` blocks of `analysis_*.json` from `tests/fixtures/analysts`, and `us_analysis_AAPL.json` from `tests/fixtures/us` (run last by `build_analysis.py`) |
| `mock/build_news_us.py` | phase-2 samples, offline: the live check and news blocks of `pick_*.json`, `livecheck.json`, `news_market.json`, `news_picks.json`, `us_pick.json`, `us_status.json`, and the ET + NSE filing news of `analysis_*.json` |
| `mock/ticker.json`, `mock/ticker_open.json`, `mock/build_ticker.py` | the `/api/ticker` samples (NSE closed / open), rebuilt offline from `tests/fixtures/market` through the server's own `build_ticker()` |
| `mock/heatmap_*.json`, `mock/us_heatmap_*.json`, `mock/build_heatmap.py` | the `/api/heatmap` and `/api/us-heatmap` samples (NIFTY 50 every period, NIFTY 200 1D, S&P 100 1D/1W/1M/3M/YTD/1Y, US top 500 1D), captured live; `?demo=heatmap` opens the tab |

## Mock data

Real NIFTY 50 bars from Moneycontrol, captured on 24 Nov 2026 (NSE holiday), last session Mon 23 Nov.
Rebuild (network, through the CA bundle in `./cacert.pem`):

```
python3 app/mock/build_mock.py --raw /tmp/nsetrader-mock-raw     # keeps the raw answers there
python3 app/mock/build_mock.py --raw /tmp/nsetrader-mock-raw --offline
```

The picks come from a small stand-in for the engine inside `build_mock.py` (setups, bootstrap
first-passage simulation, historical analogs) run on exactly the bars written to the chart files, and it
uses `nsetrader.market` (calendar, ticks, flat-by), `nsetrader.symbols` (F&O list, closing-auction bars)
and `nsetrader.costs` (charges, risk-based sizing). So every level in a mock pick matches its chart.
It is not `nsetrader.picker`, but its exit plans use the picker's own rules and wording (breakeven at
+1R or halfway to the target, the session's flat-by, ONE exit order per position: an intraday SL sell
modified into the target or the flat-by sell, a swing GTT OCO; no SL-M), it sizes like the picker on the
orders' worst prices (`costs.order_prices`: the buy limit and the stop's limit), it applies the picker's
recommendation rule and wording (`"eligible"`, `"ineligible_reason"`; the 10% odds count the fill,
p_hit x p_fill; eligible candidates first by p_hit x (0.75 + 0.25 x p_fill), then the rest closest first
by expected value), and the tests check every mock position against `costs.size_position` at those prices. The sample
targets are `--intra-pct 0.8 --swing-pct 4 --next-pct 1.0` (the defaults), chosen so that each sample
except the no-result one has an eligible best pick; the page's `?demo=` presets use the same numbers.

```
python3 app/mock/build_shorts.py      # shorts + zones (phase 3), then the live check + news of every pick sample, offline
python3 app/mock/build_ticker.py      # ticker.json + ticker_open.json from the market fixtures, offline
python3 app/mock/build_heatmap.py     # heat map samples from live data (NSE archives, Nasdaq); --only in|us
python3 app/mock/build_news_us.py     # live check + news on the pick samples, the News and US samples, offline
```

`build_shorts.py` runs the real picker with the clock pinned (`now=`) on the offline captures, so its samples are the
engine's own output (side, texts, zones, orders, the short warnings). Its data note says the bars are the captures of Mon
23 Nov replayed at the sample's moment. After `build_mock.py` (whose stand-in engine writes no zones) run `build_shorts.py`
again. The stale "Yahoo answered HTTP 429" note is gone from the samples: Yahoo is no longer a default provider.

Two mock-mode limits the server can lift (`app/server.py`, not changed by the UI work): `mock_pick_file` answers side
`both` with `pick_intraday_short.json`; serving `pick_intraday_both.json` for side both (intraday, market open) makes
`?demo=both` show the mixed list. And `POST /api/livecheck` in mock mode answers one `livecheck.json` keyed by symbol, so
a symbol that appears in two samples (AXISBANK.NS long in the next-session sample, short in the short sample; KOTAKBANK.NS
short and long; BAJFINANCE.NS swing and intraday) gets the first sample's check; the page ignores a check for the other
side, so such a row keeps its first check after "Re-check".

`build_news_us.py` calls the real modules on the offline fixtures: `livecheck.check` on each pick's own chart bars at
the sample's `generated_at` (quote off) with `picker._live_apply`'s rules; `picker._news_work` / `_finish_news` on the
ET captures (`tests/fixtures/news`, no Gemini key, so the lexicon answers and says so); `newspicks.market_news` and
`suggest` as of Tue 1 Dec 16:30 IST; `picker.pick` on the news symbols on `tests/fixtures/market` (which end on Mon 23
Nov, so the charts are read as of 24 Nov); `nsetrader.us.recommend` on `tests/fixtures/us` as of Tue 1 Dec 10:00 ET;
`newsscore.news` for the analysis samples. Gemini cannot be called offline: the News samples use constructed answers
(the macro fixture and a keyword reader) and say so in their `notes`, which the page shows.

## Tests

```
python3 -m unittest tests.test_server -v
```

Starts the server in mock mode on a free port in a thread and checks every endpoint, the 400s, path
traversal, the Host/Origin/Sec-Fetch-Site checks, that a body left unread by an early error (403, 405,
411, 413, 415) closes the connection so it can never run as a smuggled second request, the job
lifecycle, the result keys of section 6.1, the periods (`Nd`, `Nw`, `Nm`) against `picker.parse_period`,
rupee text against `picker.parse_money`, the ticker, and that the mock picks agree with their own charts,
with `costs.size_position`, with the picker's exit-plan rules and with the recommendation rule. Real
mode runs `nsetrader.picker` through the server on the market fixtures, checks that the daily chart's
EMA 20/50/200 equal the picker's (same 730-day lookback), that chart errors carry no local paths, builds
the ticker from them, and checks the 503 when the picker cannot be imported. The JavaScript is
syntax-checked with JavaScriptCore's `jsc` when it is present, which also runs `money.js`; the colour
tokens in `styles.css` are checked for text >= 4.5:1 and marks >= 3:1 in both themes. Offline.

Screenshots (headless Chrome will not go below 500 px wide, so phone shots go through the DevTools
protocol with device-metrics emulation): `docs/screenshots/`.

## Design notes

- Trading-terminal look: a ticker strip (NSE status, NIFTY 50 with sparkline and breadth, a slow tape
  of the constituents), a candlestick mark, chart-paper grid texture, tabular numerals in tables and
  read-outs. Green / red are kept for up / down, target / stop and gains / losses; blue is the action
  and the entry line. Every text colour is >= 4.5:1 and every mark >= 3:1 on its surface in both themes
  (tested on the tokens: text on the accent uses `--accent-on`, warning-coloured marks `--warning-mark`,
  the "Neither" segment `--neutral-fill`).
- Chart: green hollow candles up, red filled down, volume tinted the same; EMA 20 / 50 / 200 are amber /
  magenta / teal and VWAP is neutral. Those three hues plus the entry blue pass the dataviz validator
  (`validate_palette.py --pairs all`) in light and dark, so at most three coloured lines are shown at
  once (EMA 200 starts hidden on 5-minute charts; the legend buttons toggle each line).
- The chance of the target first is the one hero figure, with a segmented outcome bar (target first /
  neither / stop first) rather than a ring; every chart has a table view.
- All money is shown with `Intl.NumberFormat('en-IN')` (₹1,00,000). All times are IST and say so.
- Keyboard: the tape and the outcome segments are not tab stops (the bar's label and the table carry the
  values); choosing an alternative moves focus to its card's heading; the chart's TradingView link is named.
- Educational tool, not investment advice. Probabilities are simulations from past prices, not promises.
