---
name: trader-pelosi
description: >-
  The Pelosi Tracker. US ONLY, kept for reference: it covers US politicians
  (members of the US Congress) and US-listed stocks and options, and is not
  applicable to NSE India or to .NS symbols. Watches the trades members of
  Congress must disclose under the US STOCK Act: reads the House Clerk's
  public Periodic Transaction Reports (PTRs) as soon as they are posted,
  alerts once per new filing, and turns each PDF into clean rows (who, owner,
  US stock, ticker, buy or sell, options strike and expiry, trade date,
  amount range in US dollars, how many days it took to disclose). Senate
  reports are covered by a documented manual route. Use only when the user
  explicitly asks about US politicians' trades: "what is Pelosi buying",
  "track Nancy Pelosi", "US Congress trades", "did any congressman buy X",
  "alert me when Pelosi files", or "run the Pelosi skill". Not for Indian
  MPs, SEBI insider disclosures or NSE stocks.
argument-hint: "[member name] [--read]"
---

# trader-pelosi

> **US only. Not applicable to NSE.** This skill reads US Congress trade
> disclosures of US-listed securities. The rest of this pack is converted to
> NSE India (IST, rupees, `.NS`); this one is kept unchanged for reference.
> Indian MPs file no comparable trade reports, and nothing here is an NSE
> trade, a `.NS` symbol or an input to the Indian skills. If the user asks
> about Indian politicians, promoters or insiders, say that this skill does
> not cover them: promoter and insider trades in NSE stocks appear as SEBI
> (PIT) disclosures in NSE's corporate announcements, which `/trader-news`
> reads. Amounts are US dollar ranges; dates are US filing dates.

Members of Congress have to report their trades, their spouse's and their
dependent children's. The House Clerk posts every report as a PDF and lists
them all in one index file per year. This skill reads that index, notices the
moment a new report appears, and reads the report for you.

It is fast. It is not early. A PTR is due within 30 days of the member
learning of the trade and never more than 45 days after it, so by the time
anyone can read it the trade is days or weeks old. There is no inside
information here: only public filings, read quickly. Say that every time.

Tool in this folder (standard library Python; `pdftotext` from poppler is
optional, to read the PDFs locally):

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" --help
```

## What it reads and writes

- Reads `https://disclosures-clerk.house.gov/public_disc/financial-pdfs/<YEAR>FD.zip`
  (one `<Member>` per filing: name, district, FilingType, FilingDate, DocID)
  and each PTR at `.../public_disc/ptr-pdfs/<YEAR>/<DocID>.pdf`.
- Writes `trader/state/pelosi.json` (the DocIDs already shown, so each PTR
  alerts once) and keeps downloaded PDFs in `trader/state/ptr-pdfs/`.
- Reads `trader/portfolio.json` (if it exists) to flag trades in what you hold.
  In this NSE pack the portfolio holds `.NS` symbols, which never match a US
  ticker, so pass `--tickers AAPL NVDA` to flag US names you follow.
- Downloads go through `nsetrader.net` (the proxy's CA bundle; certificate
  checks are never turned off) when the project's `nsetrader` package is
  present, and plain HTTPS otherwise.

## The rules

- **Quote the filing, not a tracker.** Every row comes from the PTR PDF on the
  Clerk's site, with its DocID and link. Third-party trackers are fine for
  browsing but can be off (Capitol Trades showed Pelosi's trade dates one day
  earlier than her PTRs). The PTR wins.
- **Amounts are ranges.** "$1,000,001 - $5,000,000", never "$3 million".
- **Owner matters.** SP is the spouse, JT joint, DC a dependent child, blank
  the member. Pelosi's 2026 trades are all SP: Paul Pelosi.
- **Say the delay.** Each row shows how many days passed between the trade
  and the filing; over 45 is flagged as late.
- **Options are options.** A call bought with a strike and an expiry is not
  a share purchase. The tool reads contracts, strike and expiry from the
  description and marks exercises.

## Step 1: what has been filed

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --member pelosi
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --since 2026-10-01        # every member
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --member "Josh Gottheimer" --year 2025
```

`--member` takes a last name, "First Last" or "Last, First", and repeats.
`--type ''` lists every filing type (annual reports are type O).

## Step 2: watch for new ones

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" new --member pelosi --read
```

Shows only PTRs not seen at the last check (the first run shows the last 45
days), downloads and reads them with `--read`, and records them in the state
file. Exit code 1 means nothing new. In January it also checks last year's
index. The Clerk rebuilds the index file about once a day (the copy read on
2026-10-13 was stamped 09:00 that morning), so checking every hour on weekdays
is plenty: run it with `/loop 1h` or a scheduled task.

## Step 3: read a report

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" fetch 20035143
python3 "${CLAUDE_SKILL_DIR}/ptr.py" parse ptr.txt --filed 2026-08-21 --json
```

`fetch` saves the PDF and, if `pdftotext` is installed, prints the rows. If it
is not installed, open the saved PDF and read it directly: you can read PDFs.
`parse` turns `pdftotext -layout` text into rows. Check the row count against
the PDF when a report runs over several pages.

## Example: a real alert

```
NEW Periodic Transaction Report: Hon. Nancy Pelosi (CA11) filed 2026-08-21, doc 20035143
  - spouse purchase, Bloom Energy Corporation Class A Common Stock (BE): 100 call
    options, $100 strike, expires 2027-06-17, $1,000,001 - $5,000,000, traded
    2026-07-24, disclosed 28 days later
```

The same PTR also shows 10,000 and 5,000 BE shares, a second block of 100 BE
calls on 07/28, Intel shares and 50 Intel calls ($50 strike, 6/17/27), and a
private real estate LLC with no ticker. Her other 2026 PTRs: 20033725
(01/23), 20034836 (06/23, Intel and Uber calls) and 20035553 (10/02, a real
estate LLC). Then: "This is a public disclosure filed 28 days after the trade.
It says what Paul Pelosi bought in July, not what anyone will buy next."

If the user wants to act on it: the rest of this pack trades NSE stocks only
(IST, rupees, `.NS`), so a US stock in a PTR is outside it. `/trader-scanner`,
`/trader-entry`, `/trader-budget`, `/trader-risk` and `/trader-broker` do not
take US tickers. A disclosure is weeks old in any case: a reason to look at a
chart, never a setup, and never a reason to copy an options trade.

## The Senate: the manual route

Senate reports live at `https://efdsearch.senate.gov`. Before searching, the
site asks you to tick a box agreeing to the legal limits on how the reports
may be used. That is an agreement for the person to accept, so this skill
does not click it or automate it. The route:

1. The user opens `https://efdsearch.senate.gov/search/` in their browser and
   accepts the agreement themselves.
2. They pick the report type "Periodic Transactions", type the senator's last
   name, set the date range and search.
3. They open the report: electronic filings show a table of transactions,
   paper filings are scanned images.
4. They paste the table (or a screenshot, or the saved page) into the chat,
   and you write it up in the same shape as the House rows, with the report
   link, and the same 45-day caveat.

## What it never does

- Never says or implies a member has inside information, or that copying a
  politician beats the market. No return claims.
- Never presents a range as an exact dollar figure or a tracker's date as the
  trade date.
- Never places an order, and never copies options trades.
- Never automates the Senate agreement or any login.

## Safety

- US only and kept for reference: not applicable to NSE, `.NS` symbols or Indian politicians.
- Education and tooling, not financial advice. Nothing in this pack is a
  recommendation to buy or sell anything.
- Paper trading by default (`"paper": true` in `trader/config.json`).
- Nothing places an order except `/trader-broker`, and only after
  `/trader-risk` passes AND the user types an explicit yes for that order in
  the chat, AND the brokerage tool is set to "Needs approval" in Claude
  (Customize > Connectors > tool permissions) so Claude's own "Allow once /
  Deny" card appears too. Never "Always allow" an order tool.
- No options, margin, shorting or leverage unless the config allows it and
  the user confirms.
- Congressional trades are PUBLIC disclosures filed up to 45 days after the
  trade (STOCK Act). This skill reads them fast; it has no inside
  information, and it says so.
