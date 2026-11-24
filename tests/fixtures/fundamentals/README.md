# Fundamentals fixtures (real NSE answers, trimmed)

Captured on **Tuesday 24-Nov-2026, 10:10-10:40 IST** (an NSE holiday, so everything reflects the 23-Nov-2026
session and the filings up to then) by running `nsetrader.fundamentals.fundamentals()` live through
`nsetrader.net` (certificate checks on, `cacert.pem`, the generic desktop User-Agent, no personal details)
with `net.fetch` wrapped to save every answer. Used by `tests/test_fundamentals.py` together with the files
that already existed in `tests/fixtures/skills/trader-analyst/` (TCS, M&M, HDFCBANK, BAJAJ-AUTO results
lists and consolidated XBRL) and `tests/fixtures/stock/` (RELIANCE / DIXON / SULA Q2 FY27 XBRL, RELIANCE
shareholding master and SHP XBRL, RELIANCE and TCS corporate actions). Only files missing there are here.

| file | request (all GET) | notes |
| --- | --- | --- |
| `if-<CODE>.json.gz` | `https://www.nseindia.com/api/integrated-filing-results?index=equities&symbol=<CODE>&type=Integrated%20Filing-%20Financials` | RELIANCE, DIXON, SULA; whole, gzip |
| `fr-<CODE>.json.gz` | `https://www.nseindia.com/api/corporates-financial-results?index=equities&symbol=<CODE>&period=Quarterly` | RELIANCE, DIXON, SULA; whole, gzip |
| `xbrl/INDAS_*`, `xbrl/INTEGRATED_FILING_INDAS_*` (consolidated) | `https://nsearchives.nseindia.in/corporate/xbrl/<file>.xml` | the 8 quarters RELIANCE, DIXON and SULA need (Q4 FY25 ... Q1 FY27; Q2 FY27 is in `tests/fixtures/stock/nse-xbrl/`); whole, gzip |
| `xbrl/INTEGRATED_FILING_INDAS_1753613_*` (M&M), `_1746742_*` (BAJAJ-AUTO), `xbrl/INTEGRATED_FILING_BANKING_1740912_*` (HDFCBANK) | same | the **standalone** Q2 FY27 filings (lender rule; a bank's NPA and CET1). The M&M (6.9 MB) and HDFC Bank (1.4 MB) files keep only undimensioned contexts (their dimensional notes, segment tables and related-party lists dropped); BAJAJ-AUTO's is trimmed the same way |
| `xbrl/INTEGRATED_FILING_NBFC_INDAS_1742040_*` (BAJFINANCE), `_LI_1739360_*` (HDFCLIFE), `_GI_1740432_*` (ICICIGI) | same | the latest filing of an NBFC, a life insurer and a general insurer (sector rules); ICICIGI's trimmed like M&M's |
| `xbrl/SHP_*.xml.gz` | the `xbrl` link of each quarter in the shareholding master | 30-Sep-2026 and 30-Jun-2026 for TCS, M&M, HDFCBANK, BAJAJ-AUTO, DIXON, SULA, and 30-Jun-2026 for RELIANCE. **Trimmed**: every fact in a context with a typed member (named individual holders and their PANs, significant beneficial owners) is dropped; the category split (explicit members) and the main facts are kept unchanged |
| `shp-master-<CODE>.json.gz` | `https://www.nseindia.com/api/corporate-share-holdings-master?index=equities&symbol=<CODE>` | whole, gzip |
| `ca-<CODE>.json` | `https://www.nseindia.com/api/corporates-corporateActions?index=equities&symbol=<CODE>&from_date=24-11-2025&to_date=24-11-2026` | whole |
| `pledge-<CODE>.json` | `https://www.nseindia.com/api/corporate-pledgedata?index=equities&symbol=<CODE>` | M&M and BAJAJ-AUTO (their SHP says some promoter shares are pledged); whole |
| `allIndices.json.gz` | `https://www.nseindia.com/api/allIndices` | 26 of 139 rows kept (size and sectoral indices: P/E, P/B, dividend yield); gzip |

Trimming was done with ElementTree (namespaces kept), so the trimmed XML is not byte for byte the original;
`parse_xbrl`, `XbrlDoc` and `parse_shp` give the same values on the trimmed and the original files (checked
when the fixtures were made). Numbers the tests rely on, from these files:

| stock | what | value |
| --- | --- | --- |
| RELIANCE | EPS TTM, P/E at ₹1,351.00, BVPS, D/E, ROE, market cap, yield | ₹60.68, 22.26, ₹697.9, 0.41, 8.7%, ₹18,28,246 crore, 0.44% |
| M&M | EPS TTM vs filed sum; consolidated vs standalone borrowings | ₹155.88 vs ₹172.66; ₹1,49,385 vs ₹527 crore |
| HDFCBANK | standalone gross / net NPA, CET1 | 1.11%, 0.37%, 18.87% (filed as fractions) |
| TCS | promoter, FII, DII, MF, insurance, retail (30-Sep-2026) | 71.77, 9.01, 13.57, 5.65, 6.80, 4.67 |
| HDFCLIFE / ICICIGI | solvency ratio | 1.8 (filed 1.8) / 2.75 (filed 0.0275) |

NSE's terms prohibit automated data collection; these samples exist for offline parser tests only, like the
other fixtures (see `tests/fixtures/stock/README.md`).
