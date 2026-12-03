# NSE stock finder (intraday and swing)

You tell it four things: how much money you have for the trade, the price move you want, how long you
can hold, and the most you can afford to lose (for example ₹30,000). It scans a NIFTY list on the
National Stock Exchange of India, reads each chart, simulates thousands of possible futures from each
stock's own price history, and gives you **one stock with a complete, written trade plan**: when to buy,
where the stop loss goes, the target, how long it usually takes, the odds, how many shares to buy so a
stop-out costs no more than your limit (Indian charges included), and the exact steps to get out.

When no stock is good enough, it says so plainly ("no pick"), explains why, and shows the closest
candidates marked **Not recommended**. It never places an order on its own.

Before a pick is shown it is **checked against today's session** (the live check): the stock's own
5-minute bars and latest price today. If the price has already gone through the plan's stop, its target or
its buy price, that stock cannot be the best pick and the next one takes its place; if today's action leans
against it (below VWAP, falling on heavy volume ...), the pick says "caution". Each pick also shows its
latest **news from The Economic Times** with the sentiment of each headline (read by Google Gemini when
you give it a key, otherwise by a built-in word list). Neither ever changes the odds.

**News picks** start from the news instead of a chart scan: today's world and India headlines (one
trusted source, The Economic Times, each story once) point at stocks and sectors, and those stocks go
through the same picker and live check, so every idea comes out as a real trade plan or with the reason it
did not qualify.

A **US stocks** tab does the same job for US large caps (the S&P 100 or your own tickers) in dollars, on
New York time with IST beside it, with SEC fundamentals, what large investors such as Berkshire Hathaway
held more or less of, and recent headlines next to the odds. It is kept apart from the NSE engine.

A second tab, **Analyze a stock**, takes one company name ("reliance", "tata motors", "m&m") and writes
one honest page about it: the chance of a move measured from history (with the base rate of a typical
stock next to it), the chart with Smart Money Concepts, the results NSE has on file, the news and what
the big money did, with a short summary of the stock and **what analysts say**: views of named brokerages
and banks gathered from free sites (at least 10 where they exist), summed up by Gemini, with a count of how
many are in favour and how many against. A switch on the same tab analyzes a **US stock** (AAPL, "apple",
BRK.B) the same way, in dollars. See [Analyze a stock](#analyze-a-stock-the-second-tab).

> Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and
> unofficial. Probabilities are simulations from past prices, not promises. SEBI's own study found that
> about 7 in 10 individual intraday traders in the cash segment lost money in FY2022-23.

![Real result, light theme](docs/screenshots/real-engine-swing-light-desktop.png)

| | |
| --- | --- |
| ![Dark theme](docs/screenshots/real-engine-swing-dark-desktop.png) | ![Phone](docs/screenshots/real-engine-swing-light-phone.png) ![Phone, dark](docs/screenshots/real-engine-swing-dark-phone.png) |

The pictures above are a real run (live Moneycontrol bars to the Mon 23 Nov 2026 close). Full pages:
[light](docs/screenshots/real-engine-swing-light-desktop-full.png),
[dark](docs/screenshots/real-engine-swing-dark-desktop-full.png),
[phone](docs/screenshots/real-engine-swing-light-phone-full.png). More states (sample data):
[intraday](docs/screenshots/intraday-light-desktop.png),
[next-session plan](docs/screenshots/next-light-desktop.png),
[no pick](docs/screenshots/none-dark-desktop.png),
[empty page](docs/screenshots/empty-light-desktop.png), all in `docs/screenshots/`.

## Quick start

You need Python 3.9 or newer. Nothing to install: everything is the Python standard library.

Optional: to have Google Gemini read the news sentiment, copy `.env.example` to `.env` and put your key
in it (`GEMINI_API_KEY=...`, from Google AI Studio). `.env` is in `.gitignore`: never commit it. Without a
key everything works and the news is read by the built-in word list (the page says so).

### In the browser

```sh
cd swing-intra-trading-stocks
python3 app/server.py            # opens http://127.0.0.1:8765/ (only on this computer)
```

Type your capital (`5,00,000`, `5L` and `2.5 lakh` all work), the target %, the period and the
**max loss you can take** in rupees (or switch it to %), then **Find the best stock**. The first NIFTY 200
scan of the day takes about a minute (it downloads two years of daily bars for 200 stocks); later scans
take a few seconds. Stop the server with Ctrl+C.

`python3 app/server.py --mock` shows sample answers without any network (`/?demo=swing`,
`/?demo=intraday`, `/?demo=next`, `/?demo=none`; the analysis samples are `/#analyze/RELIANCE.NS`,
`/#analyze/M%26M.NS`, `/#analyze/tata%20motors` and `/#analyze/qqxqzz`). `--port 9000` and
`--no-browser` do what they say.

The **Analyze a stock** tab (or `http://127.0.0.1:8765/#analyze/RELIANCE.NS`) takes a company name or a
`.NS` symbol. The first look at a stock takes about 10-25 s (NSE's results filings are slow to download);
a second look within the cache lifetimes takes under a second.

### On the command line

```sh
# 5 lakh, +3% in one week, I can lose at most ₹30,000 (NIFTY 200 is the default list)
python3 -m nsetrader pick --capital 500000 --pct 3 --period 1w --risk 30000

# the same in shorthand, only NIFTY 50 stocks, also write trader/plan.json for the skills
python3 -m nsetrader pick --capital 5L --pct 3 --period 1w --risk 30k --universe nifty50 --write-plan

# intraday: 5 lakh, +1%, at most ₹30,000 at risk (outside 09:30-14:30 IST it plans the next session)
python3 -m nsetrader pick --capital 5L --pct 1 --period intraday --risk "₹30,000"

# your own list, risk as 1% of capital, machine-readable output
python3 -m nsetrader pick --capital 300000 --pct 5 --period 1m --risk 1% --symbols 'TCS.NS,M&M.NS,BAJAJ-AUTO.NS' --json

# only a stock with bullish Smart Money Concepts structure may be the best pick (a preference, not an edge)
python3 -m nsetrader pick --capital 5L --pct 3 --period 1w --risk 30k --smc-filter

# one stock in depth: odds of +5% within a week (the default question), technical + SMC, fundamentals,
# news, big money, verdict
python3 -m nsetrader analyze reliance
python3 -m nsetrader analyze 'M&M.NS' --pct 3 --horizon 2w        # your own question: +3% within 2 weeks
python3 -m nsetrader analyze "hdfc bank" --pct 10 --horizon 3m --json
python3 -m nsetrader analyze "tata motors"                         # two listings: exit code 3, choose one

# today's world and India news from The Economic Times, with each headline's sentiment
python3 -m nsetrader news

# stocks the news points at, each run through the picker (same inputs as pick) and the live check
python3 -m nsetrader news-picks --capital 5L --pct 3 --period 1w --risk 30k --universe nifty100

# re-check one plan against today's session: is the setup still valid as written?
python3 -m nsetrader livecheck HDFCBANK.NS --entry 818.95 --stop 812.6 --target 827.1 --mode intraday

# US stocks: $10,000, +5% in 2 weeks, at most $100 at risk (the S&P 100 by default)
python3 -m nsetrader us --capital 10000 --pct 5 --horizon 2w --risk 100
python3 -m nsetrader us status                                     # is NYSE open, in ET and IST
python3 -m nsetrader us analyze apple --pct 5 --horizon 1w         # one US stock in depth, analysts included
```

`pick --no-live-check` skips the check against today's session (`NSETRADER_LIVECHECK=0` does the same),
`--no-news` the headlines. Other commands: `python3 -m nsetrader status` (is NSE open, next open,
flat-by), `holidays`, `quote TCS.NS`, `chart RELIANCE.NS`, `universe --name nifty50`, `providers`. Every
command has `--help`.

### In Claude Code

Open this folder in Claude Code and type, for example:

```
/trader-pick I have 5 lakh, I want 3% in a week and I can risk ₹30,000
```

The skill asks for anything missing, runs the same engine, explains the plan in plain words and offers
to hand it to the other skills (sizing, risk check, alerts, paper orders; see [Skills](#the-trader-skills)).

```
/trader-analyze what are the chances M&M goes up 5% this week?
```

runs `python3 -m nsetrader analyze` and writes the analysis in plain words, quoting the odds exactly as
"about N%" with the base rate.

## The inputs

| input | what it means | examples |
| --- | --- | --- |
| Capital | the rupees available for **this** trade | `100000`, `1,00,000`, `1L`, `5 lakh`, `2500.50` |
| Target % | the price move you want from the stock | `3` (= +3%) |
| Period | `intraday` (in and out the same day), or a swing horizon in trading sessions | `intraday`, `2d`, `1w` (5 sessions), `2w`, `1m` (21), `3m` (63), `7d`, `3w` |
| Max loss | the most you can lose if the stop is hit, in rupees, or a % of capital | `30000`, `30k`, `"Rs 30,000"`, `1%` (default 1% of capital) |
| List | which stocks to scan | `nifty50`, `nifty100`, `nifty200` (default), `nifty500`, `all`, or `--symbols` |

The stop always comes from the chart. Your max loss never moves the stop; it decides **how many shares**
you buy. A max loss above 10% of capital is allowed but warned about.

## What the answer means

| part | what it tells you |
| --- | --- |
| **Entry** and its condition | the price and how to buy. *Buy above ₹166.54* is a buy-stop: an SL buy order (trigger ₹166.54, limit ₹166.71) that only fills if the price trades up through the trigger, and not at all if it gaps above the limit. *Buy now / at the open* is a LIMIT buy with a "do not chase above ₹X" limit. Every entry says until when it is valid. |
| **Stop loss** | where you are wrong, taken from the chart (a swing low, the opening-range midpoint ...), with its basis in words. Swing stops stay between 0.5 and 3 x ATR (at most 10%); intraday stops between 0.3% and 2%. |
| **Target** | your % from the entry, rounded down to NSE's tick, plus the chart's own target (the next resistance) for context. **Reward:risk** = (target - entry) / (entry - stop). |
| **Duration / ETA** | how long the move typically takes in the simulations that reached the target (sessions for swing, minutes for intraday) and a calendar date or IST clock time. "Unlikely within the period" when fewer than 1 in 5 paths get there. |
| **Odds** | out of 3,000 simulated paths built from the stock's own past bars (blended with every past time the same setup appeared on that stock): target first, stop first, or neither by the end. For a buy-above entry the odds are **"if the entry fills"**, shown with how often it fills and the overall chance. A bar that touches both levels counts as the stop. These are estimates, not promises. |
| **Quantity** | whole shares, the largest number whose loss at the stop (worst fills the orders allow, plus brokerage, STT, exchange, SEBI, stamp duty, GST and DP charges) fits your max loss, and whose cost plus buy charges fits your capital. It says which of the two limits decided. |
| **Worst case** | the rupee loss at the stop **including charges**, and what share of your max loss it is. A gap through the stop (bad news overnight, a fast market) can lose more; it says so. |
| **Best case** | the profit at the target after charges, and the return on your capital. |
| **Exit plan** | numbered steps in IST and rupees: the buy, the ONE exit order (intraday: one SL sell placed right after the fill, modified into the target sell or the flat-by sell, never a second sell order, which could open a short; swing: one GTT OCO holding the stop and the target), the breakeven-then-trail rule (+1R, or halfway to the target), and the time exit (intraday: by the flat-by; swing: the close of the last session of the period). |
| **Realistic %** | the move that has about even odds for this stock in this period, so you can see whether your ask is a stretch. |
| **Alternatives** | up to 4 more candidates in rank order, each with its own full plan. |
| **Live check** | a same-day read of the stock's 5-minute bars and latest price: *Confirmed*, *Neutral*, *Caution* (two or more signs against it today), *Invalidated* (the stop, the target or the entry has already traded, or the entry expired: it cannot be the best pick) or *No live data*, with the time it is "as of". It is not a forecast and never changes the odds. |
| **News** | the latest Economic Times headlines that name the company (last 7 days), each read bullish, bearish or neutral by Gemini (or the word list), and who read them. Clearly bearish news adds a warning; it never changes the odds or the ranking. |

**Why a pick can be "Not recommended".** The best pick must pass three tests: a **positive average
simulated outcome after charges** (expected value in R, net of brokerage, STT, stamp duty and the rest), **reward:risk of at least 1.0** (change with
`--min-rr`), and **at least a 10% chance of the target first, counting the odds the entry fills**.
Candidates that pass are ranked by their chance of the target first (weighted by the fill odds), then
expected value, setup quality and liquidity. Anything that fails is shown with the reason, for example
"reward:risk 0.53 is below the 1.0 minimum". When nothing passes, the answer is **NO PICK** with one
sentence saying why and what would work (a smaller target, a longer period). A target % below the
round-trip charges is refused outright.

### Two real examples (24 Nov 2026, an NSE holiday)

**Swing, 3% in 1 week**: `pick --capital 500000 --pct 3 --period 1w --risk 30000` (NIFTY 200, live
Moneycontrol bars to the 23 Nov close) gives **NO PICK**: the 28 candidates' chart stops are about 4-6%
below their entries, so a 3% target pays less than it risks (reward:risk under 1). The answer names the
closest one (HINDPETRO.NS: a target of about 5.7% would give reward:risk 1.0 on its 5.67% stop; about
2.7% is realistic in a week) and still shows each close candidate's full plan, marked Not recommended.

**Swing, 6% in 2 weeks**: `pick --capital 500000 --pct 6 --period 2w --risk 30000` gives
**LAURUSLABS.NS**, pullback to the 20-day EMA in an uptrend, plan for Wed 25 Nov to Tue 8 Dec. Buy above
₹2,382.40 (SL buy, limit ₹2,384.80) until Thu 26 Nov; stop ₹2,252.40 (-5.46%, below the pullback low of
19 Nov minus 0.25 x ATR); target ₹2,525.30 (+6%); reward:risk 1.10; about 5 sessions (4 to 7), by Tue
1 Dec; 48% target first if the entry fills (it fills on about 88% of paths, so about 42% overall), 22%
stop first; +0.41 R on average after charges; 209 shares (your ₹30,000 risk decided the size); worst
case about ₹29,957 including charges = 99.9% of the budget; about ₹28,210 at the target after charges.
One GTT OCO after the fill; breakeven at ₹2,453.90; time exit Tue 8 Dec by 15:15 IST.

**Intraday**: the same request at 10:20 on Mon 23 Nov (`--capital 200000 --pct 1.5 --period intraday
--risk 5000`, replayed on the saved fixtures) gave **NO PICK: no intraday setup on the last completed
5-minute bars, try again in 5 to 10 minutes**, which is the honest answer at that moment. At 10:41 on
Wed 11 Nov (+1%) it gave **RELIANCE.NS**, VWAP pullback and reclaim: LIMIT buy at ₹1,342.30 (price about
₹1,340.90) before 10:45 IST, stop ₹1,336.80 (SL sell, limit ₹1,333.40), target ₹1,354.30, reward:risk
3.27, 18% target first before the 15:05 flat-by (flagged as a stretch; about 0.3% is realistic intraday),
148 shares, worst case about ₹1,434 including charges.

Every number changes with every new bar. Re-run the pick before acting on it.

## Analyze a stock (the second tab)

![Analyze a stock, light theme](docs/screenshots/analyze-reliance-light-desktop.png)

| | |
| --- | --- |
| ![Odds, dark theme](docs/screenshots/analyze-reliance-odds-dark-desktop.png) | ![Small cap on a phone](docs/screenshots/analyze-sula-light-phone.png) ![Phone, dark](docs/screenshots/analyze-sula-dark-phone.png) |

Real runs on 24 Nov 2026 (an NSE holiday, prices to the 23 Nov close). Full pages:
[RELIANCE, light](docs/screenshots/analyze-reliance-light-desktop-full.png),
[SULA (small cap) on a phone, dark](docs/screenshots/analyze-sula-dark-phone-full.png); the
[15-minute SMC chart](docs/screenshots/analyze-reliance-15m-light-desktop.png) and the
["which tata motors?" choice](docs/screenshots/analyze-choice-light-desktop.png).

Type a company name or a symbol (typos and nicknames work: "zomato" finds ETERNAL.NS, "sbi" SBIN.NS; a
name that fits several stocks, like "tata motors" or "bajaj", shows a choice). The page then shows, top to
bottom:

| part | what it shows |
| --- | --- |
| **Header** | last price (delayed), the day's change and where it sits in its 52-week range |
| **Summary** | what the company does (its description from Tickertape, Nasdaq for US stocks) and three to five plain sentences that sum up the page, with a few key points; written by Gemini from the page's own facts when a key is set, by simple rules without one |
| **Verdict** | Bullish / Neutral / Bearish from four readings (technical, news, big money, fundamentals) weighted by your horizon, an agreement score (how strongly and consistently they point the same way; **not a probability**), and which readings had no data |
| **How far could it go?** | "Will it go up by [5]% in [1 week]?" answered as **about N%**, a grid of the chance of touching +X% within 1 day, 1 week, 2 weeks, 1 month and 3 months, the moves reached with 80 / 50 / 20% confidence, and (behind a toggle) the chance of closing at or above a level and of dipping |
| **Chart** | daily, 60-minute and 15-minute candles with Smart Money Concepts drawn on them: order blocks and fair value gaps as boxes, BOS / CHoCH lines, liquidity pools as dashed lines, sweeps as markers |
| **Technical + SMC** | trend, momentum, relative strength against NIFTY 50, volume, support and resistance, the picker's chart setups at the last close, and the SMC state on each timeframe |
| **Fundamentals** | the quarterly results NSE has on file (XBRL), P/E against the sector index, P/B, ROE, debt, dividend yield, shareholding (promoter, FII, DII, mutual funds, retail) with quarter-on-quarter changes and pledges, and a 0-100 score that counts only items the filings answer (no score below 50 points of coverage) |
| **News** | The Economic Times headlines that name the company (one source, each story once; Gemini reads each headline's sentiment when a key is set) and the company's own NSE filings, scored, merged by story, and upcoming results dates |
| **Big money** | broker calls and targets found in headlines (shown with their source; "from headlines, not a full analyst consensus"), FII / DII / mutual fund holding changes, bulk and block deals, insider (PIT) and takeover (SAST) filings, and the day's market-wide FII / DII flow as context |
| **What analysts say** | one view per brokerage or bank (its latest rating and target, with the date and a link) from Trendlyne research reports, StockAnalysis (S&P Global's count), Tickertape's count and headlines from every publisher (for US stocks: Nasdaq, Finviz, StockAnalysis, Zacks Rank and headlines); a bar of how many are **in favour, neutral and against** (the named views when there are 10 or more, else the largest count a site reports, and it says which), the median and range of targets, and a summary of what they say. Shown beside the verdict: it does not vote and never changes a probability |

**US stocks on the same tab.** Switch to **US (NYSE / Nasdaq)** and type a ticker or a name. The US page shows
the same parts in dollars, with New York times and IST: summary, verdict (technical, SEC fundamentals, 13F
filers, news), Smart Money Concepts on the daily chart (order blocks, fair value gaps, BOS / CHoCH, liquidity;
not tested on US history, and it says so), how far it could go (simulated from the stock's own two years, with the S&P 500 itself as the
base rate; not back-tested on US history yet, and the page says so), what analysts say, the chart, technical,
fundamentals, 13F holdings and Nasdaq headlines.

**How to read the odds honestly.** Every probability on the page comes from one method only (method V):
the stock's move is measured in units of its own daily range (ATR) and read against about 11 lakh past
windows per horizon from 475 NSE stocks (2015-2026). It is a frequency from the past, not a forecast:

- Read "about 15% chance of touching +5% (₹1,418.55) within 1 week" as: of past cases that moved like this
  stock does now, about 15 in 100 traded at least that high at some point within a week. Touching a level
  is not closing there; the closing chance is shown beside it (about 7% here).
- **Compare it with the base rate** printed next to it: a typical NIFTY 50 stock has about 16% for +5%
  within a week. A number near the base rate says the stock is ordinary, not special.
- "Forecasts like this came true 16-18% of the time" is the held-out check: tables rebuilt each year from
  data that had already happened, then tested on the years after (2016-2026). When the method said 80%,
  it happened 79.5% of the time.
- Whether it **ends** the period higher is about a coin flip, and the page says so: no method we tested
  could call the direction.
- 3-month numbers are probably optimistic: the pool holds only stocks still listed today.
- **SMC, news, fundamentals, broker targets and the verdict never change a probability.** They are shown
  beside the odds because we found no evidence that they add to them. Results, news or a market fall can
  do what history never did.

Live headline odds on 24 Nov 2026 (23 Nov close), +5% within 1 week, against the base rate of about 16%
for a typical NIFTY 50 stock: RELIANCE.NS about 15% (ATR 2.2% a day), M&M.NS about 22%, TCS.NS about 25%,
SULA.NS (a small cap, 3.4% a day) about 32%. They change with every new bar.

**Smart Money Concepts** (order blocks, fair value gaps, break of structure, change of character,
liquidity sweeps, premium / discount) are computed bar by bar with no look-ahead (`nsetrader/smc.py`,
rules in `docs/research/smc-spec.md`). Every SMC text carries this note, and we mean it: *"SMC levels are
descriptive. On NSE history they did not improve the odds of a rise beyond chance (see
docs/research/smc-spec.md)."* The same holds for the three SMC chart setups the picker now scans
(`smc_choch_ob`, `smc_sweep_reversal`, `smc_fvg_fill`, plus 15-minute intraday versions): against the same
stock entered at every close with the same stop, none showed an edge (every 95% interval includes zero), so
they get no ranking bonus.

**SMC on the first screen.** Every pick carries its SMC reading (chips on the card, a line in "Why this
stock"), the result chart has an **SMC** overlay toggle, and Advanced has **Require bullish SMC structure**
(`--smc-filter`): a stock whose structure is not bullish stays listed but cannot be the best pick. It is a
preference, not an edge; the odds and the ranking do not change.

![SMC on a pick's chart](docs/screenshots/find-smc-chart-light-desktop.png)

More: [SMC chips on the candidates](docs/screenshots/find-smc-light-desktop.png),
[the chart, dark](docs/screenshots/find-smc-chart-dark-desktop.png),
[phone](docs/screenshots/find-smc-dark-phone.png), [the filter on](docs/screenshots/find-smc-filter-light-desktop.png).

## Heat map (India and US)

The **Heat map** tab (`#heatmap`, `#heatmap/us`) draws every stock of NIFTY 50 / 100 / 200 / 500, the S&P 100 or the
500 largest US companies as one tile: the bigger the company, the bigger the tile; the colour is its move over 1D,
1W, 1M, 3M, 6M, YTD or 1Y. You can also colour by the move against the index (relative strength) or against the
stock's own usual move (to spot moves that are large *for that stock*), switch to equal tile sizes (a few giants
dominate a cap-sized map), and use a blue / orange palette for red-green colour blindness.

Around the map:
- **Breadth:** how many rose and fell, the size-weighted move against the typical stock and the index, the share above
  their 20-day average, and which stocks contributed the points ("narrow move" when a few giants set the colour).
- **Lists:** leaders, laggards, strong stocks in the strongest sectors, stocks near their 52-week high, unusual moves
  and unusual volume.
- **Sector table:** NSE sector indices or the US SPDR sector ETFs over every period, each labelled Leading, Weakening,
  Lagging or Improving against NIFTY 50 / SPY over 1 month and 1 week.
- **Sector drill-down:** choose a sector in that table to see the heat map of its own stocks (the 20 largest by
  weight when it has more): NSE's member list for each sector index, or the fund's holdings and weights for the US
  sector ETFs and QQQ.
- **How to use it:** breadth first, then sectors over two windows, then strong stocks in strong sectors. Read one day's
  colour as mostly noise, then open the stock in **Analyze** for the odds. Sources are on the page.

The colours describe the past. The heat map is not a forecast and never changes a probability. Data: NSE's daily
archive files (market cap, bhavcopy, 52-week highs, index closes; live delayed prices for NIFTY 50 / 100 during the
session), and Nasdaq's screener plus daily bars for the US. API: `GET /api/heatmap?universe=nifty50&period=1m`,
`GET /api/us-heatmap?universe=sp100&period=1w`. Contract: [docs/design/heatmap.md](docs/design/heatmap.md).

## Holdings (your portfolio, anonymous)

The **Holdings** tab (`#holdings`) keeps your NSE holdings on the site so you don't have to research each stock again.
For every holding it shows your buying price, the current status (last price, today's change, P&L in rupees and
percent, its weight in the portfolio) and a view with a brief analysis: the trend, the 52-week position, the nearest
support, a few descriptive flags (more than 25% of the portfolio, below its 200-day average, held over a year ...)
and the odds of touching +10% and -10% within a month against a typical NIFTY 50 stock. Click a holding for the
full analysis. During the session prices refresh every minute (the free feed is delayed).

**Getting holdings in:** type them in (symbol, quantity, average price, optional date), or upload / paste the
holdings file your broker lets you download (Zerodha Console XLSX, Kite CSV, Groww, Upstox, Angel One, Dhan, ...).
Each broker's layout is different, so columns are read by meaning; when one is missed you pick it from a list, and
nothing is saved until you confirm the preview. Use the average price your broker shows today (brokers adjust it
after bonuses and splits).

**Anonymous and public:** a portfolio is a random id with a generated name ("Quiet Falcon"). No name, email, client id
or IP is stored, and the uploaded file is never kept. Anyone with the link can see it; only the secret edit link
(shown once, kept in your browser) can change or delete it. On Vercel it needs one free Upstash Redis database
(Storage → Upstash for Redis, connect it to the project); locally portfolios are files in `trader/holdings/`.
Contract: [docs/design/holdings.md](docs/design/holdings.md).

## Indian market rules it follows

- **India Standard Time** (IST, UTC+05:30, no daylight saving) everywhere.
- **Session 09:15 to 15:30.** The opening range is 09:15 to 09:30 (the first three 5-minute bars).
- **New intraday entries only from 09:30 to 14:30.** Outside that window, on weekends and holidays, an
  intraday request becomes a **plan for the next session**, with levels that are provisional until the
  opening range is known (re-run it after 09:30 that day; the sizing and risk skills refuse the
  provisional plan until then).
- **Every day trade is flat by 15:15 IST**, never later. **Exception until Fri 4 Dec 2026:** stocks with
  derivatives stop continuous trading at 15:15 for NSE's closing auction and brokers square off MIS from
  about 15:05, so for sessions up to 4-Dec-2026 the flat-by is **15:05**. From Mon 7 Dec 2026 it is 15:15
  again (all stocks trade continuously to 15:30). The code reads it from `market.flat_by(session date)`.
- **NSE holidays** from NSE's own list (`nsetrader/data/nse_holidays.json`: 2024, 2025 and 2026; Muhurat
  evening sessions are treated as closed). For a year NSE has not published yet (2027 today), weekdays
  count as trading days and every result warns about it. **Refresh it in December** once NSE publishes
  the 2027 list:

  ```sh
  python3 -m nsetrader holidays --refresh          # fetches NSE's list into .cache/nse_holidays.json
  python3 -m nsetrader holidays --year 2027        # check it
  ```
- **Ticks:** prices are rounded to NSE's tick (entry up, stop and target down), using the month's tick
  that NSE fixes from the previous month-end close.
- **Products:** intraday is MIS (closed the same day), swing is CNC (delivery). Long by default; no
  leverage, no margin, no F&O. **Intraday shorts only when you ask** (`--side short`, or `--side both` to rank
  longs and shorts together; the same `side` in the app's API): NSE cash shares can be sold short only for the
  day, so a short is sold first, its stop sits above the entry, your % is the target *fall*, and it is bought
  back by the flat-by (15:05 IST until 4 Dec 2026, then 15:15). A swing short is refused with the reason (a short
  not covered goes to NSE's auction with a penalty). Every pick, long or short, also shows its buy (or sell) zone
  up to the "do not chase" limit and a target zone when the chart's own target is further out, with a suggested
  half-out partial exit; the stop stays one price. Example: `python3 -m nsetrader pick --capital 2L --pct 0.8
  --period intraday --risk 5k --side both`. Contract: [docs/design/shorts-zones.md](docs/design/shorts-zones.md).
- **Symbols** are NSE codes with `.NS` (`RELIANCE.NS`, `M&M.NS`, `BAJAJ-AUTO.NS`); a bare code gets
  `.NS`. Money is shown with Indian grouping (₹1,23,456.70).

## The trader skills

Eleven `trader-*` skills (in `.claude/skills/`) were converted from the US market to NSE, plus the new
`trader-pick` and `trader-analyze`. In Claude Code type `/trader-pick`, `/trader-budget` and so on, or just ask ("size this
trade", "is this safe", "alert me when TCS.NS hits 2,400").

| skill | what it does |
| --- | --- |
| `/trader-pick` | the stock picker above; `--write-plan` writes `trader/plan.json` for the rest of the pack |
| `/trader-analyze` | one stock in depth (the second tab): odds as "about N%" with the base rate, technical + SMC, fundamentals, news, big money, verdict |
| `/trader-scanner` | scans NIFTY lists for breakouts, flags, oversold bounces and the opening-range breakout |
| `/trader-news` | The Economic Times headlines and NSE corporate announcements (official filings) for your watchlist, each item once |
| `/us-trader-pick` | the US stock pick (S&P 100 or your tickers, dollars, ET), US only |
| `/trader-entry` | watches a setup bar by bar and says when it triggers (09:15-09:30 opening range, entries until 14:30) |
| `/trader-exit` | sets the stop and target for a day trade and writes `trader/plan.json` |
| `/trader-timemachine` | replays a day trade 10,000 times from 5-minute bars, plus every past time the setup fired |
| `/trader-budget` | sizes the trade to your rules with Indian charges and writes ONE order in Zerodha Kite's shape to `trader/orders.json` |
| `/trader-risk` | checks every order against your limits (max loss per trade and per day, reward:risk, entry window, flat-by, ticks, stale or provisional plans) and prints PASS or BLOCK |
| `/trader-broker` | shows each order as a ticket, records your yes, fills it in a local paper journal (default) or sends it to Zerodha's Kite MCP server |
| `/trader-alerts` | price, stop, target and time alerts (flat-by, swing time exit, the 09:15 bell); NSE open or closed |
| `/trader-analyst` | quarterly results from the XBRL a company files with NSE |
| `/trader-pelosi` | US only, kept for reference (US Congress trading disclosures); not for NSE |

**The chain** for one trade:

```
/trader-pick --write-plan  ->  trader/plan.json
/trader-budget             ->  trader/orders.json   (whole shares, charges, Kite order + its exit legs)
/trader-risk               ->  PASS or BLOCK        (recorded for this exact order)
/trader-broker             ->  ticket, your yes, paper fill (or Kite)
/trader-alerts add --from-plan                       (stop, target, flat-by / swing time exit)
```

Before using the skills, copy the rules file and set your own numbers (without it the defaults are the
plan's capital as the budget and **1% of it as the max loss per trade**, so a ₹30,000-risk swing plan on
₹5 lakh would be blocked):

```sh
mkdir -p trader && cp .claude/skills/trader-budget/config.example.json trader/config.json
# then edit: "budget": 500000, "max_loss_per_trade": 30000, "max_daily_loss": 60000, "product": "CNC" ...
```

The skills keep their working files in `trader/` (never committed). Full contracts: `docs/DESIGN.md`
section 8 and `docs/skills/*.md`.

## Data sources and their limits

| source | used for | notes |
| --- | --- | --- |
| Moneycontrol chart API | daily, 5-minute and other intraday bars (today's too); NIFTY 50 | **the price source**, then the NSE bhavcopy; split/bonus adjusted; about 1.5 s per request; the latest daily bar can lag by hours after the close, so it is filled from the NSE bhavcopy, and during the session today's bar is built from today's 1-minute bars |
| Yahoo Finance chart API | daily and intraday bars | **not used by default**: it answers HTTP 429 (rate-limited) from this network. Name it in `NSETRADER_PROVIDERS=yahoo,moneycontrol` to try it elsewhere |
| NSE archives | NIFTY 50/100/200/500 lists, the equity list, daily bhavcopy, index closes | no cookies needed |
| NSE website API | holiday list, market status, corporate events (results, board meetings, ex-dates); for the analysis tab: corporate announcements, corporate actions (dividends), shareholding masters, pledges, insider (PIT) and takeover (SAST) filings, the large-deal snapshot, FII / DII flows, sector-index P/E | best effort, one stock at a time, cached (lists 6 h, shareholding 1 day, news 30 min) |
| NSE archives (XBRL) | quarterly results and shareholding patterns as filed, bulk and block deal files, `ind_close_all` index P/E | XBRL files are cached for good; the app keeps its own daily log of bulk / block deals in `.cache/deals/` from its first run |
| The Economic Times (its RSS section feeds, plus a Google News search restricted to economictimes.indiatimes.com) | the only news source: market, world and company headlines; broker calls and targets quoted in them | headlines are leads, not facts; each item links to its ET article; the same story is shown once |
| Google Gemini API (optional, your key) | reads the sentiment of each headline and a short world / India digest | only public headlines are sent; answers cached 24 h; at most 30 calls an hour by default; without a key a built-in word list answers |
| Nasdaq and CNBC (US tab) | US daily bars | Nasdaq first, CNBC if it fails |
| SEC EDGAR (US tab) | US company fundamentals and 13F holdings of large investors | public filings, paced under SEC's limit |
| Trendlyne, StockAnalysis, Tickertape (NSE) and Nasdaq, Finviz, StockAnalysis, Zacks (US), plus Google News headlines from every publisher | "what analysts say": named firms' ratings and targets, and analyst counts | one stock at a time, cached 6 h (headlines 1 h), one request a second to each HTML site; StockAnalysis's terms allow only personal manual use (and crawlers that follow robots.txt) and Trendlyne's forbid republishing: the owner chose to keep them on; switch any off with `NSETRADER_ANALYST_SOURCES=-finviz,-trendlyne` (docs/design/analysts.md §2) |

All data is **free, delayed and unofficial**. It is good enough to plan; it is not a live trading feed.
Check the price in your broker's app before you place anything. Each result lists which provider served
the bars (`data.notes`).

**Terms of use.** None of these sources licenses automated use (details and quotes in
`docs/research/stock-data-sources.md` §1). NSE's terms prohibit systematic or automated collection, but
allow downloads for personal, non-commercial or educational use with credit; Moneycontrol's forbid
automated extraction; Google's robots.txt does not list `/rss`. So the app stays **on demand, one stock at
a time, cached, low volume, for personal use**, credits its sources, adds no new Moneycontrol calls for the
analysis tab (price bars keep using the existing data layer) and reads no paywalled or locked field (no
consensus target price). Anything bigger needs a licensed data feed.

**Network and `cacert.pem`.** All HTTPS goes through `nsetrader/net.py`, which always verifies
certificates. This machine sits behind a TLS-inspecting proxy that Python's bundled certificates do not
trust, so the project ships `cacert.pem` (a CA bundle, no keys) and uses, in order:
`$NSETRADER_CA_BUNDLE`, `$SSL_CERT_FILE`, then `./cacert.pem`, then the system default. On another
network point `NSETRADER_CA_BUNDLE` at a bundle that works there. Never disable verification.

## Tests

```sh
python3 -m unittest discover -s tests -t .                    # offline, about 4 min (1,223 tests, 32 skipped)
NSETRADER_LIVE=1 python3 -m unittest discover -s tests -t .   # adds the network checks, about 6 min
```

The offline suite runs on real market data saved in `tests/fixtures/` (NIFTY 50 daily bars for two years
and 5-minute bars for 15 stocks, captured 24 Nov 2026; NSE filings, news and deal answers for the analysis
tab in `tests/fixtures/stock/` and `tests/fixtures/fundamentals/`; the analyst pages in `tests/fixtures/analysts/`
and `tests/fixtures/us/analysts/`), with the clock pinned. To replay a past moment by
hand:

```sh
NSETRADER_FIXTURES=tests/fixtures/market NSETRADER_NOW="2026-11-11 10:41" \
  python3 -m nsetrader pick --capital 200000 --pct 1 --period intraday --risk 5000
```

## Deploy on Vercel

The same app runs as one Vercel Python Function (`api/index.py`, configured by `vercel.json`):

1. Push this repository to GitHub. On vercel.com: **Add New → Project → Import** it. Framework preset:
   **Other**; leave the build and output settings alone (`vercel.json` sets them).
2. In the project's **Settings → Environment Variables** add:

   | variable | |
   | --- | --- |
   | `GEMINI_API_KEY` | **required for Gemini** news sentiment, the analysts summary and the stock summary (your Google AI Studio key). Without it the site works: the news is read by the built-in word list and the summaries by simple rules |
   | `GEMINI_MODEL` | optional, default `gemini-flash-lite-latest` |
   | `GEMINI_MAX_CALLS_PER_HOUR` | optional, default 30 per instance; set it lower to protect your Gemini quota on a public site |
   | `NSETRADER_ACCESS_KEY` | optional: with it, the browser asks for the key (any user name, the key as the password). Without it the site is public and anyone with the URL can run scans |
   | `NSETRADER_ANALYST_SOURCES` | optional: which analyst sites to read, `all` by default; `-finviz,-trendlyne` turns two off, `none` all (docs/design/analysts.md §2) |

   Nothing else is needed: the market data, the news and the US prices are free and need no keys. There
   is no `.env` on Vercel, and `.env` must never be committed (it is in `.gitignore`).
3. Deploy. Every push to `main` redeploys.

What is different from running it locally:

- A search, an analysis, a news-picks run or a US pick runs inside one request (no background jobs
  between requests), so the page shows a progress bar without live stage counts. Vercel's Hobby plan
  allows 300 s per request; a cold NIFTY 200 scan takes about a minute, a cold analysis 10-25 s, a cold US
  pick 30-45 s. Each part has its own deadline inside that: the live check up to 20 s, the news per pick
  20 s, the market news 20 s (then cached for 10 minutes), the news suggestions 60 s, the US pick 240 s.
- The cache lives in the function's `/tmp` and lasts only while that instance stays warm, so the
  first search after a quiet spell is a cold one, and the bulk / block deal log stays short.
- Functions run in Mumbai (`bom1`). Market data is fetched from Vercel's servers, not your PC:
  NSE, Moneycontrol, The Economic Times or Nasdaq may answer differently from cloud addresses. Check the data-source chip
  and the data notes after the first search. `cacert.pem` is not needed (and not in the repo).
- Only `/`, `/static/*` and `/api/*` are served; the Python source and the tests are not.

## Safety

- **Nothing here places an order by itself.** The picker, the sizing and the risk check only write files.
- **Paper trading is the default** (`"paper": true` in `trader/config.json`): trader-broker fills approved
  orders in a local journal (`trader/state/paper.json`) from delayed prices and never calls a broker.
- **Three gates for every real order** (and every leg of it): (1) trader-risk passed **this exact order**
  today; (2) you typed an explicit **yes** for this one order (a yes that names another stock, quantity,
  side or product is rejected); (3) you clicked **Allow once** on Claude's own permission card, because
  the Kite order tools are set to "Needs approval". Zerodha's Kite may add its own approval on top.
- **Going live with Zerodha** uses Zerodha's official Kite MCP server (`https://mcp.kite.trade/mcp`, OAuth
  in the browser, no API keys or passwords in the chat). Setup steps: `.claude/skills/trader-broker/SKILL.md`.
  On your first login, check in Kite that the connection works with a read (holdings, margins) before you
  approve any order, keep the order tools on "Needs approval" (never "Always allow"), and expect to sign
  in again daily (Kite's token ends at 06:00 IST).
- The stop loss is an order, not a promise: in a gap or a fast market it can fill worse than planned.

## Project layout

```
nsetrader/     the engine (stdlib only): net, market (IST, NSE calendar, ticks), symbols, data, indicators,
               setups, simulate, costs (Indian charges, sizing), picker, cli; for the analysis tab:
               search (name -> .NS), analyze (the orchestrator), odds (method V, tables in
               data/excursion_tables.json), smc, fundamentals + xbrl, newsscore, bigmoney; livecheck
               (today's session), newsfeed (The Economic Times), gemini (sentiment), newspicks, env (.env);
               analysts (what analysts say, NSE), analystcore + stocksummary (market-neutral, shared with US);
               heatmap (the NSE heat map) + mapcore (market-neutral heat map arithmetic, shared with US);
               holdings (the portfolio view), holdingsstore (anonymous storage), holdingsimport (broker files)
nsetrader/us/  US stocks only (NYSE / Nasdaq, dollars, ET), kept apart from the NSE engine; analyze, analysts,
               odds and search for the US analysis page; heatmap for the US heat map
scripts/       build_excursion_tables.py (rebuilds the odds tables; refresh yearly)
app/           the local web app: server.py + static/ (plain JavaScript, no build) + mock/ samples
.claude/skills/ the trader-* skills
docs/          DESIGN.md (the full contract), design/ (live check, news, today's data, US, analysts, heat map, holdings), research notes,
               per-skill notes, screenshots
tests/         unittest suites and the saved real-data fixtures
```

## Disclaimer

Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial.
Probabilities are simulations from past prices, not promises. You are responsible for every order you
place. Trade only with money you can afford to lose.
