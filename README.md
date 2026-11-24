# NSE stock finder (intraday and swing)

You tell it four things: how much money you have for the trade, the price move you want, how long you
can hold, and the most you can afford to lose (for example ₹30,000). It scans a NIFTY list on the
National Stock Exchange of India, reads each chart, simulates thousands of possible futures from each
stock's own price history, and gives you **one stock with a complete, written trade plan**: when to buy,
where the stop loss goes, the target, how long it usually takes, the odds, how many shares to buy so a
stop-out costs no more than your limit (Indian charges included), and the exact steps to get out.

When no stock is good enough, it says so plainly ("no pick"), explains why, and shows the closest
candidates marked **Not recommended**. It never places an order on its own.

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
`/?demo=intraday`, `/?demo=next`, `/?demo=none`). `--port 9000` and `--no-browser` do what they say.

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
```

Other commands: `python3 -m nsetrader status` (is NSE open, next open, flat-by), `holidays`,
`quote TCS.NS`, `chart RELIANCE.NS`, `universe --name nifty50`, `providers`. Every command has `--help`.

### In Claude Code

Open this folder in Claude Code and type, for example:

```
/trader-pick I have 5 lakh, I want 3% in a week and I can risk ₹30,000
```

The skill asks for anything missing, runs the same engine, explains the plan in plain words and offers
to hand it to the other skills (sizing, risk check, alerts, paper orders; see [Skills](#the-trader-skills)).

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
- **Products:** intraday is MIS (closed the same day), swing is CNC (delivery). Long only. No leverage,
  no margin, no short selling, no F&O.
- **Symbols** are NSE codes with `.NS` (`RELIANCE.NS`, `M&M.NS`, `BAJAJ-AUTO.NS`); a bare code gets
  `.NS`. Money is shown with Indian grouping (₹1,23,456.70).

## The trader skills

Eleven `trader-*` skills (in `.claude/skills/`) were converted from the US market to NSE, plus the new
`trader-pick`. In Claude Code type `/trader-pick`, `/trader-budget` and so on, or just ask ("size this
trade", "is this safe", "alert me when TCS.NS hits 2,400").

| skill | what it does |
| --- | --- |
| `/trader-pick` | the stock picker above; `--write-plan` writes `trader/plan.json` for the rest of the pack |
| `/trader-scanner` | scans NIFTY lists for breakouts, flags, oversold bounces and the opening-range breakout |
| `/trader-news` | Google News (India) headlines and NSE corporate announcements for your watchlist |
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
| Moneycontrol chart API | daily, 5-minute and other intraday bars; NIFTY 50 | the main source on this network; split/bonus adjusted; about 1.5 s per request; the latest daily bar can lag by hours after the close, so it is filled from the NSE bhavcopy |
| Yahoo Finance chart API | daily and intraday bars | tried first, but **answers HTTP 429 (rate-limited) from this network**; after a 429 it is skipped for 15 minutes. It may work elsewhere |
| NSE archives | NIFTY 50/100/200/500 lists, the equity list, daily bhavcopy, index closes | no cookies needed |
| NSE website API | holiday list, market status, corporate events (results, board meetings, ex-dates) | best effort; events inside the holding period become warnings |

All data is **free, delayed and unofficial**. It is good enough to plan; it is not a live trading feed.
Check the price in your broker's app before you place anything. Each result lists which provider served
the bars (`data.notes`).

**Network and `cacert.pem`.** All HTTPS goes through `nsetrader/net.py`, which always verifies
certificates. This machine sits behind a TLS-inspecting proxy that Python's bundled certificates do not
trust, so the project ships `cacert.pem` (a CA bundle, no keys) and uses, in order:
`$NSETRADER_CA_BUNDLE`, `$SSL_CERT_FILE`, then `./cacert.pem`, then the system default. On another
network point `NSETRADER_CA_BUNDLE` at a bundle that works there. Never disable verification.

## Tests

```sh
python3 -m unittest discover -s tests -t .                    # offline, about 70 s (770 tests, 20 skipped)
NSETRADER_LIVE=1 python3 -m unittest discover -s tests -t .   # adds the network checks, about 3 min
```

The offline suite runs on real market data saved in `tests/fixtures/` (NIFTY 50 daily bars for two years
and 5-minute bars for 15 stocks, captured 24 Nov 2026), with the clock pinned. To replay a past moment by
hand:

```sh
NSETRADER_FIXTURES=tests/fixtures/market NSETRADER_NOW="2026-11-11 10:41" \
  python3 -m nsetrader pick --capital 200000 --pct 1 --period intraday --risk 5000
```

## Deploy to Vercel (optional)

The same app runs as one Vercel Python Function (`api/index.py`, configured by `vercel.json`):

1. On vercel.com: **Add New → Project → Import** this GitHub repository. Framework preset: **Other**;
   leave the build and output settings alone (`vercel.json` sets them).
2. Before the first deploy, add an environment variable **`NSETRADER_ACCESS_KEY`** with a long random
   value. A Vercel site is public by default; with the key set, the browser asks for it (any user
   name, the key as the password). Without it anyone with the URL can run scans.
3. Deploy. Every push to `main` redeploys.

What is different from running it locally:

- A search runs inside one request (no background jobs between requests), so the page shows a
  progress bar without live stage counts. Vercel's Hobby plan allows 300 s per request; a cold
  NIFTY 200 scan takes about a minute.
- The cache lives in the function's `/tmp` and lasts only while that instance stays warm, so the
  first search after a quiet spell is a cold one.
- Functions run in Mumbai (`bom1`). Market data is fetched from Vercel's servers, not your PC:
  Yahoo may answer there; NSE and Moneycontrol may block cloud addresses. Check the data-source chip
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
               setups, simulate, costs (Indian charges, sizing), picker, cli
app/           the local web app: server.py + static/ (plain JavaScript, no build) + mock/ samples
.claude/skills/ the trader-* skills
docs/          DESIGN.md (the full contract), research notes, per-skill notes, screenshots
tests/         unittest suites and the saved real-data fixtures
```

## Disclaimer

Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial.
Probabilities are simulations from past prices, not promises. You are responsible for every order you
place. Trade only with money you can afford to lose.
