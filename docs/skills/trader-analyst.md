# trader-analyst on NSE: what changed

`.claude/skills/trader-analyst/facts.py` was converted from SEC EDGAR (XBRL company facts, 10-Q/10-K,
earnings 8-K EX-99.1, a personal SEC User-Agent, US dollars) to NSE India. NSE's results data **is
reachable from this network**, so the skill reads NSE rather than being marked US-only. It imports
`nsetrader` (PROJECT_ROOT = three folders up) for `.NS` symbols and company names/ISIN
(`symbols.normalize`, `symbols.nse_code`, `symbols.info`), TLS, the NSE cookie session and the disk
cache (`net.fetch`, `net.nse_session`, `net.cached`), the event calendar (`data.corporate_events`), the
IST date (`market.now_ist`) and Indian number grouping (`market.format_indian`).

Deleted: every SEC URL, the CIK lookup, `us-gaap` concepts, the 10-K-minus-three-10-Qs Q4 derivation
(NSE March filings contain the January-March quarter itself), the EX-99 exhibit picker, the
User-Agent requirement.

## Sources probed from this network (2026-11-24)

| endpoint | result | use |
| --- | --- | --- |
| `/api/results-comparision?symbol=<CODE>` | 200, but **stale**: 5 standalone quarters ending Dec-2024, values in lakhs | not used |
| `/api/corporates-financial-results?index=equities&symbol=<CODE>&period=Quarterly` | 200, filings to Dec-2024 with XBRL links | year-earlier quarters before Mar-2025 |
| `/api/integrated-filing-results?index=equities&symbol=<CODE>&type=Integrated%20Filing-%20Financials` | 200, every quarter from Mar-2025 (consolidated + standalone) with XBRL / iXBRL links | the main source |
| `nsearchives.nseindia.in/corporate/xbrl/*.xml` | 200 without cookies, ~100 KB each | the numbers (`RevenueFromOperations`, `ProfitOrLossAttributableToOwnersOfParent`, `DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations` ...; banks `InterestEarned`, `Income`, `OperatingProfitBeforeProvisionAndContingencies`, `DilutedEarningsPerShareAfterExtraordinaryItems`) |
| `/api/corporate-announcements` (filing day +-1) | 200 | results letter and press release links |

Data trap found: the pre-2025 XBRL files give the year-to-date context (`FourD`) the quarter's own
dates with nine-month values. Only the quarter context (`OneD`, checked to span 80-100 days, no
dimensions) is read.

## Command line (same shape)

`facts.py SYMBOL... [--quarters N] [--no-filings] [--metrics FILE] [--offline DIR] [--json]`, exit codes
unchanged (0 all ok, 1 some failed, 2 none / usage).

| flag | NSE meaning |
| --- | --- |
| positional | NSE symbols, normalized to `.NS` (`m&m` -> `M&M.NS`); `.BO` refused |
| `--standalone` | **new**: the listed company alone (default: consolidated) |
| `--now` | **new**: IST time for the "results are late" note (restored after the run) |
| `--cik` | kept, refuses with "give the NSE symbol" (SEC only; hidden) |
| `--user-agent`, `--config` | accepted and ignored (hidden) |
| `--capture DIR` | **new, hidden**: save every fetched file under the offline names (how the fixtures were made) |
| `--offline DIR` | **changed files**: `if-<CODE>.json`, `fr-<CODE>.json`, `xbrl/<file>.xml[.gz]`, `ann-<CODE>.json`, `events-<CODE>.json` |

## Changed numbers and defaults

| item | US | NSE |
| --- | --- | --- |
| units | US$ millions, EPS $ | ₹ crore (1 crore = 1,00,00,000), EPS ₹ a share, Indian grouping (`2,83,248`) |
| fiscal label | from the filing (`Q3 2026`) | Indian FY April-March: `Q2 FY27` for the quarter ending 30-Sep-2026 |
| basis | one entity | consolidated by default, `--standalone`; one basis for every quarter |
| revenue | `Revenues` concepts | `RevenueFromOperations`; banks: total income (`Income` = interest earned + other income) |
| gross margin | from gross profit | always null (Indian statements have no gross profit) |
| operating margin | operating income | EBITDA (PBT before exceptional items + finance costs + depreciation - other income); banks: operating profit before provisions (PPOP) |
| added margin | | `pbt_margin` (profit before tax / revenue) |
| net income | `NetIncomeLoss` | profit attributable to owners of the parent, else profit for the period |
| derived quarters | Q4 = 10-K minus three 10-Qs | none (`derived` is always false) |
| one-off flags | net income above operating income | exceptional items; net profit above PBT; other income >= 25% of PBT; **share count changed > 15% vs a year earlier** (`shares xN`, EPS growth not comparable: bonus / split; HDFC Bank 1:1 bonus Aug-2025, Reliance 1:1 bonus Oct-2024) |
| TTM EPS | sum of 4 | sum of 4, dropped with `eps_note` when the share count changed inside them |
| lag note | SEC facts trail a filed 10-Q | NSE lists a newer quarter whose XBRL could not be read; and results overdue by SEBI LODR (45 days, 60 for March) |
| next report | not available | next board meeting on results from NSE's event calendar (`filings.next_results`) |

## JSON and files

`--json` list items keep `ticker, result, filings, changes, note`. `result` keeps `entity, cik (null),
rows, ttm, concepts` and adds `symbol, basis, currency, notes`. Each row keeps `end, start, fiscal,
derived, revenue, gross_profit (null), operating_income, net_income, eps_diluted, gross_margin (null),
operating_margin, net_margin, revenue_yoy, net_income_yoy, eps_yoy, filed, form` and adds `basis,
operating_basis, pbt, pbt_margin, exceptional, other_income, net_interest_income, bank,
eps_comparable, share_change, audited, url, xbrl`. `filings` keeps `report` (`form, filed, period,
accession, url`; adds `basis, audited, xbrl`) and `earnings_8k` (now the NSE results announcement:
`form, filed, accession, url, index`, `exhibit` = the press release; adds `text`), and adds
`next_results`.

`trader/metrics.json` keeps `as_of, companies[]` and every row key (`ticker, name, cik` (null),
`period_end, revenue_ttm, net_income_ttm, eps_ttm, revenue_growth_yoy, eps_growth_yoy,
net_income_growth_yoy, gross_margin` (null), `operating_margin, net_margin, source`); adds
top-level `currency: "INR", exchange: "NSE"` and per row `isin, exchange, currency, units: "INR",
basis, fiscal`. Amounts are in rupees (not crore). `as_of` is the IST date.
`metrics.example.json` is a real run (TCS.NS, M&M.NS, HDFCBANK.NS, BAJAJ-AUTO.NS, 2026-11-24).

## Tests

`python3 -m unittest tests.skills.test_analyst` (26 tests, offline on real NSE captures in
`tests/fixtures/skills/trader-analyst/`): XBRL quarter parsing (integrated, legacy with the
mislabelled nine-month context, banking), Indian FY labels, TCS Q2 FY27 numbers, YoY from pre-2025
filings, TTM, standalone, M&M.NS / BAJAJ-AUTO.NS round trips, the HDFC Bank bonus flag, net above PBT,
due dates, event calendar, metrics file shape, `.BO` / US symbols / `--cik`, NSE session used for API
calls and not for nsearchives files. Live: `NSETRADER_LIVE=1`.
