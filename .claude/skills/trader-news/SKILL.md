---
name: trader-news
description: >-
  News Monitor for NSE India. Tracks breaking news on every .NS stock you
  watch and flags what moves it: Google News headlines (India edition) per
  company, each company's NSE corporate announcements (results, board
  meetings, dividends, order wins, acquisitions, credit ratings, management
  changes, exchange clarifications) and how far each stock is from its
  previous close in rupees. Shows only what is new since the last check,
  newest first, in IST, tags each item (results, dividend, board meeting,
  order win, deal, regulatory, block/bulk deal, rating, analyst, people,
  halt, macro...) and never repeats one. Keeps .NS symbols exactly as given
  (RELIANCE.NS, M&M.NS, BAJAJ-AUTO.NS). Use when the user says "any news on
  RELIANCE.NS", "why is TCS moving", "what's the news on my watchlist",
  "morning briefing", "pre-market news", "monitor the news", "did anything
  break", "check the NSE announcements", "results kab hai", "any corporate
  action", or after /trader-scanner finds setups.
argument-hint: "[symbols.NS]"
---

# trader-news

A chart can look perfect and still be about to gap on a results day, a board
meeting, an exchange query or an order win. Before a setup becomes a trade,
this skill reads the feeds that carry those first, for every stock on the
watchlist, and tells you only what is new. It also prints how far each stock
is from its previous close, so a headline and a move sit side by side.

Tool in this folder (standard library Python plus `nsetrader` from the
project root, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py"                                   # watchlist + plan + portfolio
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers TCS.NS "M&M.NS" --hours 12
python3 "${CLAUDE_SKILL_DIR}/news.py" --no-sec --json                   # headlines only
python3 "${CLAUDE_SKILL_DIR}/news.py" --sources google,nse,yahoo        # add Yahoo's .NS feed
```

Quote `M&M.NS` in the shell: the `&` is special there. `--now "2026-11-23 10:00"`
pins the clock (IST; without it the clock is `nsetrader.market.now_ist()`,
which honours `NSETRADER_NOW`).

## What it reads and writes

| file / feed | what |
| --- | --- |
| `--tickers`, else `trader/watchlist.json` | the scanner's hits (trader-scanner) |
| `trader/plan.json` | the trade you are planning (trader-exit) |
| `trader/portfolio.json` | what you hold (trader-broker records fills there) |
| Google News RSS, India edition | `https://news.google.com/rss/search?q="<Company Name>"+NSE+when:<days>d&hl=en-IN&gl=IN&ceid=IN:en`. The name comes from NSE's NIFTY / EQUITY_L lists ("Tata Consultancy Services") |
| NSE corporate announcements | `https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<CODE>&from_date=..&to_date=..` through nsetrader's NSE cookie session. This replaces SEC 8-Ks |
| Yahoo Finance RSS (optional) | `https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.NS&region=IN&lang=en-IN`. Off by default: it answers HTTP 429 from many Indian networks |
| `nsetrader.data.quote()` | the last delayed price against the previous session's close (Yahoo, then Moneycontrol, then the NSE bhavcopy) |
| `trader/state/news.json` | what has been shown (kept 30 days, IST stamps) |

All HTTPS goes through `nsetrader.net` with the proxy's CA bundle;
certificate checks are never turned off.

## The rules

- **Headlines are leads, not facts.** Before telling the user something
  happened, open the story or the NSE filing (the PDF link) and read it.
  Quote the source and link it. Never summarise a paywalled story you could
  not read: say so.
- **Filings beat headlines.** If an NSE announcement and a headline disagree,
  the announcement is what the company told the exchange.
- **Say what it touches.** Every item lists the symbols it touches and its
  tags: results, dividend, board meeting, order win, deal, regulatory,
  block/bulk deal, rating, analyst, legal, people, capital, risk, halt,
  macro. NSE items marked `!` are the categories that move a stock: outcome
  of a board meeting, financial results, dividends, buybacks, bonus and
  splits, acquisitions and schemes of arrangement, credit ratings,
  management changes and resignations, order wins, insolvency or default,
  and exchange clarifications on price or volume.
- **Google News is a search.** Results are kept only when they name the
  company (its name, its NSE code or `NSE:<CODE>`), and quote, chart and
  option-chain pages are skipped. The tool says how many it skipped.
- **MOVING** marks a stock 3% or more from its previous close
  (`--move-pct`). A move with no headline is worth saying out loud too. On a
  holiday the move line says which session it is from.
- **No predictions.** Report what was published and how far the price is from
  the previous close. Never say what the stock will do next.

## Steps

1. Run the check: `python3 "${CLAUDE_SKILL_DIR}/news.py"`. Exit code 1 means
   nothing new. `--all` shows items already seen, `--json` gives everything
   machine readable, `--dry-run` leaves the state alone, `--forms "Outcome
   of Board Meeting,Dividend"` keeps only those NSE categories.
2. Read the items that matter: every `!` filing, anything tagged results,
   board meeting, halt, legal, regulatory or risk, and every MOVING symbol
   first.
3. Write a short brief, per symbol: what happened, the source and link, the
   move, and one line on why it matters to the setup (for example "the board
   meets on results this week: an overnight gap can jump past any stop").
4. If a story changes the picture, say so before `/trader-entry` and
   `/trader-exit`: a results date inside the trade, an exchange query, a
   block deal, an order win already priced in. Never act on a headline alone.

During the session: `/loop 15m /trader-news`, or a scheduled task each
morning before the 09:15 open (the pre-open call auction starts at 09:00).

## Example: TCS.NS on its results day

Thursday 8-Oct-2026, checked at 16:00 IST with `--hours 6` (real NSE
announcements):

```
! 2026-10-08 15:44 IST  TCS.NS         NSE           General Updates: Date of Payment of Dividend
      tags: dividend  https://nsearchives.nseindia.in/corporate/TCS_CORPCS_08102026154436_Post_BM_SE_Letter_fin.pdf
  2026-10-08 15:43 IST  TCS.NS         NSE           Press Release: A press release dated October 8, 2026, titled "International Growth and Strategic Wins Underpin TCS Q2"
      tags: results  https://nsearchives.nseindia.in/corporate/TCS_CORPCS_08102026154325_PressReleaseletter.pdf
! 2026-10-08 15:42 IST  TCS.NS         NSE           Dividend: Board of Directors at its meeting held on October 8, 2026, declared Interim Dividend of Rs. 12 per equity share...
      tags: dividend, board meeting
! 2026-10-08 15:40 IST  TCS.NS         NSE           Outcome of Board Meeting: The financial results for the period ended September 30, 2026
      tags: results, board meeting
```

The brief: "TCS filed its September-quarter results at 15:40 IST, after the
cash market's 15:30 close, with an interim dividend of ₹12 a share. Friday's
open will be the first price that reflects them, and a stop does not protect
against a gap."

## Example: Monday 23-Nov-2026, 10:00 IST

`--tickers TCS.NS "M&M.NS" --hours 72`:

```
M&M.NS         ₹3,529.50 -0.44% vs previous close ₹3,545.00 at 10:00 IST
TCS.NS         ₹2,456.20 +3.37% vs previous close ₹2,376.20 at 10:00 IST  MOVING

  2026-11-20 23:38 IST  TCS.NS         Google News   Tata Consultancy Services (NSEI:TCS) Stock Still Looks Discounted Despite A 26% Slide
  2026-11-20 17:44 IST  TCS.NS         Google News   Tata Consultancy Services (NSE: TCS) Among Early Sensex Gainers as IT Stocks Rebound
  2026-11-20 15:19 IST  M&M.NS         NSE           Copy of Newspaper Publication regarding Notice of Loss of Share Certificate(s)
  2026-11-20 15:19 IST  M&M.NS         Google News   Mahindra & Mahindra (NSE:M&M) Issues Duplicate Share Certificate Notice: What Shareholders Should Know
  2026-11-20 13:30 IST  TCS.NS         Google News   Tata Consultancy Services (NSEI:TCS) Stock Forecast & Analyst Predictions
note: skipped 9 Google News quote or chart page(s)
note: skipped 27 Google News result(s) that do not name the company
```

TCS is up 3.37% with no company announcement behind it: say so, and that the
headlines are opinion pieces, not news. The M&M items are a routine notice
about lost share certificates, nothing that moves a day trade.

## What it never does

- Never invents or embellishes a story, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because of a
  headline.
- Never hammers a server: one request per feed per symbol, a pause between
  calls, nsetrader's per-host rate limits and its 429 cool-down.

## Safety

Education and tooling, not financial advice. Not a SEBI-registered adviser.
This skill only reads and reports. Nothing places an order except
`/trader-broker`, after `/trader-risk` passes and the user types an explicit
yes for that order, and clicks Allow once on Claude's own approval card (the
order tool is set to "Needs approval", never "Always allow"). Paper trading
by default; long only, no leverage, no shorting unless the config allows it
and the user confirms.
