---
name: trader-analyst
description: >-
  The Earnings Analyst for NSE India. Reads a .NS company's quarterly
  results straight from the XBRL it files with NSE (SEBI Integrated Filing -
  Financials, plus older filings for year-earlier quarters) and sums up
  what changed: revenue (a bank's total income), EBITDA or a bank's
  operating profit, profit before tax, net profit and diluted EPS in rupees
  crore, quarter by quarter (Q2 FY27, April-March year) against the same
  quarter a year earlier, with the trailing twelve months, consolidated or
  standalone. Finds NSE's results letter, press release and next results
  board meeting, and flags bonus issues and splits. Reads a concall
  transcript you paste. Use when the user says "how were TCS results",
  "analyze RELIANCE.NS results", "Q2 numbers", "what changed this quarter",
  "is revenue growing", "profit badha ya ghata", "compare margins", "sum up
  the concall", "when are results", or before trading a .NS stock around
  its results. NSE only, not SEC filings.
argument-hint: "[symbols.NS]"
---

# trader-analyst

Results move Indian stocks more than anything else on the calendar, and the
press release is written to put the best number first. This skill reads the
numbers the company actually filed with NSE, lines them up quarter by
quarter, and says plainly what changed. For a day trader it answers two
questions before a trade: what did the last results say, and is the next
board meeting on results inside this trade?

Tool in this folder (standard library Python plus `nsetrader` from the
project root; no keys, no sign-up):

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" --help
```

## What it reads and writes

- Reads NSE's list of results filings for the symbol
  (`/api/integrated-filing-results`, every quarter from March 2025, and
  `/api/corporates-financial-results` for the older ones), then the XBRL file
  of each quarter from `nsearchives.nseindia.in`. All HTTPS goes through
  `nsetrader.net` with the proxy CA bundle and NSE's cookie session.
  Filings are cached in `.cache/` (the lists for six hours, each XBRL for
  good), so a second run is quick.
- Finds the results letter ("Outcome of Board Meeting") and the press release
  among NSE's corporate announcements on the filing day, and the next board
  meeting whose purpose is results from NSE's event calendar (only when the
  company has announced it).
- Writes `trader/metrics.json` with `--metrics`: one row per company (TTM
  revenue, net profit and diluted EPS in rupees, the latest margins and
  growth), for your notes or a spreadsheet. `metrics.example.json` in this
  folder is a real run for TCS.NS, M&M.NS, HDFCBANK.NS and BAJAJ-AUTO.NS on
  2026-11-24.
- Concalls: the tool does not fetch transcripts. If the user pastes one (or
  the company's investor page has it, often linked in NSE's "Analysts/
  Institutional Investor Meet/Con. Call Updates"), read it and sum up what
  management said changed: guidance, margins, demand, order book, anything
  they declined to answer.

## The rules

- **Filed numbers first.** The table comes from the XBRL the company filed
  with NSE. Use the press release for context (guidance, segment colour), and
  say which numbers came from where.
- **Consolidated by default.** That is the group, the figure Indian media
  quote. `--standalone` gives the listed company alone. Never mix the two.
- **Compare like with like.** Growth is against the same quarter a year
  earlier. Quarter-on-quarter changes are shown, but many businesses are
  seasonal (the festive quarter for autos, the March quarter for capital
  goods).
- **Indian statements are different.** There is no gross profit, so there is
  no gross margin. EBITDA = profit before exceptional items and tax + finance
  costs + depreciation - other income. Banks file a separate format: revenue
  is total income (interest earned + other income), and the operating line is
  operating profit before provisions and contingencies (PPOP).
- **Say what is not like for like.** When the share count (net profit / EPS)
  changed by more than 15% from a year earlier, the tool marks the row
  `shares xN` and says EPS growth is not comparable: NSE does not restate old
  EPS after a bonus issue or a split. Use net profit growth instead.
- **Flag one-offs.** Exceptional items inside profit before tax, net profit
  above profit before tax (a tax credit, an associate's profit, discontinued
  operations), or other income worth a quarter or more of profit before tax:
  the tool says so.
- **Say when results are late.** SEBI's listing rules give 45 days after a
  quarter (60 for the March quarter). If that has passed and NSE has nothing,
  the tool prints a NOTE.

## Steps

1. Run it for the companies in question (or the symbols on
   `trader/watchlist.json`):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/facts.py" TCS.NS
   python3 "${CLAUDE_SKILL_DIR}/facts.py" TCS.NS "M&M.NS" BAJAJ-AUTO.NS --metrics trader/metrics.json
   ```

   `--quarters 8` shows two years, `--json` everything machine-readable,
   `--standalone` the listed company alone, `--no-filings` skips the
   announcement and event-calendar lookups. Quote `M&M.NS` in the shell.
2. Open the results letter or the press release (the PDF links) when the
   numbers need context, and read them.
3. Write the summary: one line on the quarter (revenue, net profit, EPS,
   growth), one on margins, one on anything unusual (a one-off, a bonus
   issue, a late filing), and the links. Plain words, real numbers in ₹
   crore, no adjectives the numbers do not support.
4. If the next results board meeting falls inside the planned trade (a swing
   hold, or results announced during market hours), say it before
   `/trader-exit` sets the stop: a stop does not protect against a gap, the
   stock can open past it.

## Example: TCS.NS, Q2 FY27

`facts.py TCS.NS` (run 2026-11-24, consolidated):

```
quarter end fiscal       revenue  rev yoy  EBITDA     PBT     net   net prof  EPS dil EPS yoy
2026-09-30  Q2 FY27       73,188   +11.2%   25.7%   25.5%   19.0%     13,884    38.37  +15.0%
2026-06-30  Q1 FY27       72,275   +13.9%   25.7%   24.8%   18.5%     13,349    36.90   +4.6%
2026-03-31  Q4 FY26       70,698    +9.6%   27.3%   26.0%   19.4%     13,718    37.92  +12.2%
...
Last 4 quarters: revenue ₹2,83,248 crore, net profit ₹51,608 crore, diluted EPS ₹142.64.
```

The summary: "Quarter ending 30-Sep-2026 (Q2 FY27): revenue ₹73,188 crore,
up 11.2% on a year earlier; net profit ₹13,884 crore, up 15.0%; diluted EPS
₹38.37. EBITDA margin flat at 25.7%. Results were announced on 8-Oct at
15:40 IST, after the close, with an interim dividend of ₹12 (results letter
and press release linked). No board meeting for the December quarter is on
NSE's calendar yet; by SEBI's 45-day rule it must report by 14-Feb-2027."

`facts.py HDFCBANK.NS`: total income ₹1,29,359 crore (+9.1%), net profit
₹20,700 crore (+5.6%), diluted EPS ₹13.41 (+5.5%). The four quarters before
it are marked `shares x2.00`: the 1:1 bonus (ex 26-Aug-2025) halved EPS, so
their -41% to -46% EPS changes are not falls in profit. `facts.py
BAJAJ-AUTO.NS`: Q4 FY26 net profit (₹3,662 crore) was above profit before
tax, so something below the operating line is inside it, and the tool says
so when that quarter is the latest.

## What it never does

- Never says a stock is cheap, expensive, a buy or a sell. It reports what
  the company filed.
- Never invents a number the filings do not have, or fills a quarter it
  could not read (it says which quarter and why).
- Never reads US (SEC) filings: for a US company it says NSE has no results
  for it.
- Never hammers NSE: one request per list, one per quarter's XBRL, cached,
  with nsetrader's per-host rate limits.

## Safety

Education and tooling, not financial advice. Not a SEBI-registered adviser.
This skill only reads filings. Nothing places an order except
`/trader-broker`, after `/trader-risk` passes and the user types an explicit
yes for that order, and clicks Allow once on Claude's own approval card (the
order tool is set to "Needs approval", never "Always allow"). Paper trading
by default; long only, no leverage, no shorting unless the config allows it
and the user confirms.
