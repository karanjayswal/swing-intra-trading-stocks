# trader-analyst fixtures

Real NSE captures made on 2026-11-24 (IST) through `nsetrader.net` by the tool itself:

```
python3 .claude/skills/trader-analyst/facts.py TCS.NS "M&M.NS" HDFCBANK.NS BAJAJ-AUTO.NS --capture tests/fixtures/skills/trader-analyst
python3 .claude/skills/trader-analyst/facts.py TCS.NS --standalone --quarters 4 --capture tests/fixtures/skills/trader-analyst
```

| file | source |
| --- | --- |
| `if-<CODE>.json` | `https://www.nseindia.com/api/integrated-filing-results?index=equities&symbol=<CODE>&type=Integrated%20Filing-%20Financials` (quarters from March 2025) |
| `fr-<CODE>.json` | `https://www.nseindia.com/api/corporates-financial-results?index=equities&symbol=<CODE>&period=Quarterly` (older filings, to December 2024) |
| `xbrl/<file>.xml.gz` | the XBRL files those lists point to, `https://nsearchives.nseindia.in/corporate/xbrl/<file>.xml` (gzip-compressed here) |
| `ann-<CODE>.json` | `https://www.nseindia.com/api/corporate-announcements?...` for the day before to the day after the latest results filing |
| `events-<CODE>.json` | `nsetrader.data.corporate_events()` (NSE event calendar, board meetings, corporate actions): empty on 24-Nov, no results meeting announced yet |

Known numbers used by the tests (consolidated, quarter ending 30-Sep-2026, Q2 FY27):

| symbol | revenue (₹ crore) | YoY | net profit (₹ crore) | diluted EPS (₹) |
| --- | --- | --- | --- | --- |
| TCS.NS | 73,188 | +11.2% | 13,884 | 38.37 |
| M&M.NS | 57,553 | +24.8% | 4,588 | 40.90 |
| HDFCBANK.NS (total income) | 1,29,359 | +9.1% | 20,700 | 13.41 |
| BAJAJ-AUTO.NS | 25,126 | +59.7% | 3,436 | 124.30 |

HDFC Bank's 1:1 bonus (ex 26-Aug-2025) halves EPS from Q2 FY26 on; the tool flags those year-on-year
EPS changes as not comparable (`shares x2.00`).
