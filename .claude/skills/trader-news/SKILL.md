---
name: trader-news
description: >-
  News Monitor for NSE India. Tracks breaking news on every .NS stock you
  watch and flags what moves it: headlines from one trusted source, The
  Economic Times (its markets, stocks, company and industry feeds plus a
  per-company search restricted to economictimes.indiatimes.com), each
  company's NSE corporate announcements shown as official NSE filings
  (results, board meetings, dividends, order wins, acquisitions, credit
  ratings, management changes, exchange clarifications) and how far each
  stock is from its previous close in rupees. Shows only what is new since
  the last check, newest first, in IST, tags each item (results, dividend,
  board meeting, order win, deal, regulatory, block/bulk deal, rating,
  analyst, people, halt, macro...) and never repeats one, even when ET
  posts the same story in two sections. Keeps .NS symbols exactly as given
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
python3 "${CLAUDE_SKILL_DIR}/news.py" --no-sec --json                   # ET headlines only
python3 "${CLAUDE_SKILL_DIR}/news.py" --sources et,nse,google           # also the multi-outlet Google search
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
| The Economic Times section feeds (default) | `https://economictimes.indiatimes.com/markets/stocks/news/rssfeeds/2146843.cms`, `/markets/stocks/rssfeeds/2146842.cms`, `/markets/rssfeeds/1977021501.cms`, `/news/company/rssfeeds/2143429.cms`, `/industry/rssfeeds/13352306.cms`: read once per run (cached 15 min), kept when the title names your company |
| The Economic Times per company (default) | `https://news.google.com/rss/search?q="<Company Name>"+OR+"<alias>"+site:economictimes.indiatimes.com+when:<days>d&hl=en-IN&gl=IN&ceid=IN:en`, one request per symbol (cached 30 min). Only ET hosts are kept (economictimes.indiatimes.com, m.economictimes.com, ET's sections such as ET Auto or ET Retail) |
| NSE corporate announcements (default) | `https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<CODE>&from_date=..&to_date=..` through nsetrader's NSE cookie session, shown as **NSE filing**: the company's own disclosure, not news. This replaces SEC 8-Ks |
| Google News RSS, all outlets (optional) | `https://news.google.com/rss/search?q="<Company Name>"+NSE+when:<days>d&hl=en-IN&gl=IN&ceid=IN:en` with `--sources et,nse,google`. Off by default since 1-Dec-2026: dozens of outlets carry the same story |
| Yahoo Finance RSS (optional) | `https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.NS&region=IN&lang=en-IN`. Off by default: it answers HTTP 429 from many Indian networks |
| `nsetrader.data.quote()` | the last delayed price against the previous session's close (Moneycontrol, then the NSE bhavcopy) |
| `trader/state/news.json` | what has been shown, by canonical URL, normalized title and item id (kept 30 days, IST stamps) |

All HTTPS goes through `nsetrader.net` with the proxy's CA bundle;
certificate checks are never turned off.

## The rules

- **Headlines are leads, not facts.** Before telling the user something
  happened, open the story or the NSE filing (the PDF link) and read it.
  Quote the source and link it. Never summarise a paywalled story you could
  not read: say so.
- **Filings beat headlines.** If an NSE filing and an ET headline disagree,
  the filing is what the company told the exchange.
- **Say what it touches.** Every item lists the symbols it touches and its
  tags: results, dividend, board meeting, order win, deal, regulatory,
  block/bulk deal, rating, analyst, legal, people, capital, risk, halt,
  macro. NSE items marked `!` are the categories that move a stock: outcome
  of a board meeting, financial results, dividends, buybacks, bonus and
  splits, acquisitions and schemes of arrangement, credit ratings,
  management changes and resignations, order wins, insolvency or default,
  and exchange clarifications on price or volume.
- **One source: The Economic Times.** Every headline comes from ET (the
  text output shows `ET`, and `via ET Auto` for an ET section). Results are
  kept only when they name the company (its name, its NSE code, a guarded
  nickname such as RIL), ET tag, keyword and quote pages are skipped, and a
  story ET posts in two feeds shows once. The tool says how many it skipped.
  ET's RSS is for personal, non-commercial use with a link back: always
  quote the link.
- **NSE filings are not news.** Items marked `NSE filing` are what the
  company told the exchange. They are listed beside the headlines, never
  counted as a second source of the same story.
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
! 2026-10-08 15:44 IST  TCS.NS         NSE filing    General Updates: Date of Payment of Dividend
      tags: dividend  https://nsearchives.nseindia.in/corporate/TCS_CORPCS_08102026154436_Post_BM_SE_Letter_fin.pdf
  2026-10-08 15:43 IST  TCS.NS         NSE filing    Press Release: A press release dated October 8, 2026, titled "International Growth and Strategic Wins Underpin TCS Q2"
      tags: results  https://nsearchives.nseindia.in/corporate/TCS_CORPCS_08102026154325_PressReleaseletter.pdf
! 2026-10-08 15:42 IST  TCS.NS         NSE filing    Dividend: Board of Directors at its meeting held on October 8, 2026, declared Interim Dividend of Rs. 12 per equity share...
      tags: dividend, board meeting
! 2026-10-08 15:40 IST  TCS.NS         NSE filing    Outcome of Board Meeting: The financial results for the period ended September 30, 2026
      tags: results, board meeting
```

The brief: "TCS filed its September-quarter results at 15:40 IST, after the
cash market's 15:30 close, with an interim dividend of ₹12 a share. Friday's
open will be the first price that reflects them, and a stop does not protect
against a gap."

## Example: Monday 23-Nov-2026, 10:00 IST

`--tickers TCS.NS "M&M.NS" --hours 168`:

```
M&M.NS         ₹3,529.50 -0.44% vs previous close ₹3,545.00 at 10:00 IST
TCS.NS         ₹2,456.20 +3.37% vs previous close ₹2,376.20 at 10:00 IST  MOVING

  2026-11-20 15:19 IST  M&M.NS         NSE filing    Copy of Newspaper Publication regarding Notice of Loss of Share Certificate(s)
      https://nsearchives.nseindia.in/corporate/Deepak_20112026151844_SE_INTIMATION_LOST_OF_SHARE_CERTIFICATE_2026_-_NOVEMBER.pdf
  2026-11-20 01:32 IST  M&M.NS         ET            PPS Motors strengthens Mahindra retail presence with new Pune showroom
      via ET Auto  https://news.google.com/rss/articles/...
! 2026-11-19 17:41 IST  TCS.NS         NSE filing    Copy of Newspaper Publication regarding the IEPF Statutory Reminder letters for Third Interim Dividend 2019-20
      tags: dividend  https://nsearchives.nseindia.in/corporate/TCS_CORPCS_19112026174056_SEInt19112026_v1.pdf
  ...
  2026-11-16 13:30 IST  M&M.NS         ET            Mahindra eyes IPO for electric three-wheeler business in 18 months
      via ET Auto  https://news.google.com/rss/articles/...
note: M&M.NS: skipped 5 ET tag, keyword or quote pages
note: M&M.NS: skipped 2 copies of the same story (same link or title)
note: TCS.NS: skipped 8 ET tag, keyword or quote pages
```

(`--hours 168`, offline on `tests/fixtures/news/` and
`tests/fixtures/skills/trader-news/`.) TCS is up 3.37% with no company
announcement and no ET story behind it: say so. The M&M filing is a routine
notice about lost share certificates, nothing that moves a day trade; the ET
story is a plan ("eyes"), not a decision.

## Example: Tuesday 1-Dec-2026, 16:30 IST

`--tickers BAJAJ-AUTO.NS --hours 48 --no-moves`:

```
  2026-12-01 14:52 IST  BAJAJ-AUTO.NS  ET            Bajaj Auto domestic sales rise 9% to 2.24 lakh units in November
      via ET Auto  https://news.google.com/rss/articles/...
  2026-12-01 07:14 IST  BAJAJ-AUTO.NS  ET            Stock Market Highlights: Sensex ends 538 pts lower, Nifty slips below 25,900; TechM, Bajaj Auto drop 3% each
      tags: macro  https://economictimes.indiatimes.com/markets/stocks/live-blog/.../liveblog/136311208.cms
  2026-11-29 22:40 IST  BAJAJ-AUTO.NS  ET            Bajaj Auto wage talks hit impasse as Chakan workers threaten further agitation
      via ET Auto  https://news.google.com/rss/articles/...
note: BAJAJ-AUTO.NS: skipped 11 ET tag, keyword or quote pages
```

The monthly sales number is a fact the company also files with NSE: check
the NSE filing before treating the headline as the number. The wage talks
are a risk to production, not a result.

## What it never does

- Never invents or embellishes a story, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because of a
  headline.
- Never hammers a server: ET's section feeds once per run, one ET search and
  one NSE request per symbol, a pause between calls, nsetrader's per-host rate
  limits, 15/30-minute caches and its 429 cool-down.
- Never mixes in other outlets by default: `google` (all outlets) and `yahoo`
  are opt-in sources.

## Safety

Education and tooling, not financial advice. Not a SEBI-registered adviser.
This skill only reads and reports. Nothing places an order except
`/trader-broker`, after `/trader-risk` passes and the user types an explicit
yes for that order, and clicks Allow once on Claude's own approval card (the
order tool is set to "Needs approval", never "Always allow"). Paper trading
by default; long only, no leverage, no shorting unless the config allows it
and the user confirms.
