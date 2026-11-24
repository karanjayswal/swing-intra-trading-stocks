# Data sources for the stock-analysis tab (verified 2026-11-24)

What works **from this network** (corporate TLS-intercepting proxy) for analysing one NSE stock typed by
name: name search, valuation snapshot, financials, shareholding, "big people" (analysts, bulk/block deals,
insiders, FII/DII), news, and multi-timeframe price data for Smart Money Concepts (SMC). Every statement
below comes from a live probe made on **Tuesday 24-Nov-2026, 09:07-09:40 IST**, a computation on those
answers, or a cited page. 24-Nov is an NSE holiday, so market answers reflect the **23-Nov-2026 session**.
Trimmed real answers are in [`tests/fixtures/stock/`](../../tests/fixtures/stock/README.md).

Test stocks: RELIANCE, TCS, HDFCBANK, M&M (the `&`), DIXON (mid cap, ₹81,958 crore) and SULA (small cap,
₹1,171 crore, outside the NIFTY Total Market index).

**Bottom line.**
- **NSE's own files can carry almost all of the fundamentals.** XBRL results give EPS TTM, P/E, book value,
  ROE and D/E. The shareholding XBRL gives the full split (promoter, FII, DII, mutual funds, pledge flag).
  NSE APIs give dividends, insider (PIT), SAST, the latest day's bulk/block deals, FII/DII flows and
  sector-index P/E. All of these answered for all six stocks.
- **Moneycontrol is the one-call shortcut for nearly everything,** including analyst consensus counts. Its
  terms of use forbid automated extraction, so it is a fallback and cross-check, not a primary source.
- **No free source gives a consensus target price** that may be used:
  - Moneycontrol returns one but hides it on its free page (a Pro field).
  - Trendlyne marks it Premium.
  - Yahoo answers HTTP 429.

  Broker calls and targets can be taken from news **headlines**, each shown with its source and link.
- **Intraday bars (1/5/15 minute) exist only on Moneycontrol** and only for a rolling 1 year. Daily bars
  go back to 2000 and have the official bhavcopy fallback.

---

## 0. How this was tested

- **Transport.** All HTTPS went through `nsetrader.net` (`ssl_context()` = `cacert.pem`, verification on)
  or `curl --cacert cacert.pem`, with the generic desktop User-Agent `nsetrader.net.USER_AGENT`. No
  personal data went into any request. NSE JSON calls used `net.nse_session()`.
- **Volume.** About 65 Moneycontrol requests; about 30 NSE API by hand plus about 20 made by
  trader-analyst and trader-news; about 60 NSE archive files (mostly XBRL); 12 Google News and 10 publisher
  RSS requests. Spaced at least 0.4 s per host.
- **HTTP 429.** No 429 from Moneycontrol, NSE or Google in this run. Yahoo answered 429 on the first
  request (`blocked/yahoo_quoteSummary_429.txt`).
- **Latency.** Wall time per request through the proxy (ranges over all calls of that kind):

  | host / call | latency |
  | --- | --- |
  | Moneycontrol autosuggest | 1.4-2.8 s |
  | Moneycontrol pricefeed | 1.2-1.7 s |
  | Moneycontrol estimates | 0.9-2.2 s |
  | Moneycontrol stock page | 5.1 s (1.39 MB) |
  | NSE API, first call of a process | 4.5-7.3 s (includes priming two home pages, 1.5-2.3 s each) |
  | NSE API, later calls | 2.0-3.3 s |
  | NSE archives | 1.2-2.4 s |
  | Google News RSS | 1.2-2.0 s |
  | ET / Business Standard / Mint RSS | 0.9-1.4 s |

- **Not probed.** NSE's new site calls `/api/NextApi/...` endpoints (found in its public JavaScript):
  `globalSearch`, `GetQuoteApi?functionName=getSymbolData|getMetaData|...`. They were not probed: this
  session's permission policy refused those calls, and NSE's terms forbid automated collection (§1). I
  also did not try to get past any HTTP 403 "Access Denied" (NSE `quote-equity`, BSE API).

## 1. Terms of use and robots.txt (read on 2026-11-24)

| source | robots.txt | terms on automated access | what that means here |
| --- | --- | --- | --- |
| NSE (`www.nseindia.in`) | `Allow: /` (only `/market-data-test` disallowed) | [Terms of use](https://www.nseindia.in/nse-terms-of-use): "User is prohibited to conduct any systematic or automated data collection activities (including scraping, data mining, data extraction and data harvesting)". [Copyright](https://www.nseindia.in/nse-copyright): content may be downloaded "for personal, non-commercial or educational purpose" with acknowledgement | The `/api/*` JSON the project already uses (trader-news, trader-analyst, holidays) is in tension with the terms. The archive files (bhavcopy, XBRL, lists) are published for download. Keep it **on-demand, one stock at a time, cached, low volume, personal use**, and credit NSE. NSE's licensed data products are the clean route for anything bigger |
| Moneycontrol | `Disallow` on `/stocks/company_info/*`, `/financials/results/*`, `/techmvc/mc_apis/` among others; API hosts have no robots.txt (`priceapi` answered 503, `api` 504 after 62 s) | [Terms](https://www.moneycontrol.com/cdata/termsofuse.php) §4.4: you shall not "use any automated systems including bots, scrapers, spiders, crawlers, miners or similar technologies to access, monitor, download, copy or extract data or any part of the Site or its content ... without prior express written permission" | Applies to the `priceapi` bars the data layer already uses (DESIGN §2) and to every Moneycontrol call below. **Not recommended as primary** for any new need. Use only as a fallback or cross-check, on demand, and say so in the UI |
| Google News RSS | `User-agent: *` / `Disallow: /`, allowing only `/`, `/home`, `/topics/`, `/publications/`, `/stories/` ...; **`/rss` is not allowed** | [Google terms](https://policies.google.com/terms): no "using automated means to access content ... in violation of the machine-readable instructions on our web pages (for example, robots.txt files ...)" | trader-news already uses `/rss/search`. An RSS feed fetched once per user action is how a feed reader works, but robots.txt does not allow it: a **gray area**; the project owner should decide |
| Economic Times RSS | (site robots allow `/`; `*rssarticleshow*` disallowed) | [ET RSS page](https://economictimes.indiatimes.com/rss.cms): "ET grants you permission to only access and make personal use of its RSS feeds", "for personal, non-commercial use"; content must link back to the article | OK for a personal local tool that shows the headline and links to it |
| Business Standard / Mint RSS | BS disallows `/api/`; RSS paths allowed. Mint allows `/` | RSS listing pages, no extra restriction found | OK for personal use with a link back |
| Screener.in | allows company pages | [Terms](https://www.screener.in/guides/terms/): "personal, non-commercial transitory viewing only ... you may not modify or copy the materials" | Not a data source for the app. Values are quoted below only as cross-checks |
| Tickertape | allows stock pages | [Terms](https://www.tickertape.in/meta/terms): no copying or exploiting "except for downloading material ... for his/her own personal, non-commercial use" | Not used |
| Trendlyne | allows equity pages for `*` | [Terms](https://trendlyne.com/terms/) §6: no redistribution or use "in a searchable, machine-readable database unless separately and specifically authorized in writing" | Not used |
| BSE | `api.bseindia.com` answers 403 Access Denied | (terms page is a client-rendered app; text not readable without JS) | Not reachable |

## 2. Need 1: name search ("reliance", "tata motors", "hdfc bank", "m&m", "infosys")

### 2.1 Offline: `nsetrader/data/equity_list.csv` (works, no network)

2,643 rows (EQ 2,419, BE 184, BZ 40) with symbol, company name, series, listing date, ISIN and face value.
A token-prefix match on the name, with `&` read as "and" and filler words dropped, plus an exact symbol
match (`/tmp` scratch test; results in `tests/fixtures/stock/name-search/cases.json`):

| query | found offline | verdict |
| --- | --- | --- |
| reliance | exact symbol RELIANCE + 6 other "Reliance ..." names | ok (exact symbol first) |
| tata motors | **TMCV** "Tata Motors Limited" and **TMPV** "Tata Motors Passenger Vehicles Limited" | ok, but show both: Tata Motors demerged. TMPV carries the old listing (ISIN INE155A01022); TMCV is the new listing (ISIN INE1TAE01010, BSE 544569) |
| hdfc bank | HDFCBANK | ok |
| m&m | exact symbol M&M (and 41 names containing "&") | ok (exact symbol first) |
| mahindra | 9 names incl. KOTAKBANK (Kotak Mahindra Bank) and M&M | needs ranking |
| infosys | HCL-INSYS, INFY | needs ranking (whole word before prefix) |
| zomato | nothing (renamed to Eternal, symbol ETERNAL) | **alias needed** |
| hul | nothing (HINDUNILVR) | **alias needed** |
| sbi | SBICARD, SBIFUNDS, SBILIFE; SBIN only as a symbol prefix | **alias needed** |
| lic | LICHSGFIN; LICI only as a symbol prefix | **alias needed** |
| l&t | LT, LTF, LTTS | alias or ranking |
| airtel, dixon, sula vineyards, tcs, tata consultancy, bajaj auto, suzlon, maruti, itc, adani ent | right symbol | ok |

Keep the list fresh: `symbols.refresh_universe("all")` re-downloads
`https://archives.nseindia.com/content/equities/EQUITY_L.csv` (no cookies). That matters for new listings
and renames such as TMCV and ETERNAL.

### 2.2 Moneycontrol autosuggest (works; terms-restricted)

- **URL:** `GET https://www.moneycontrol.com/mccode/common/autosuggestion_solr.php?classic=true&query=<q>&type=1&format=json`,
  `Referer: https://www.moneycontrol.com/`. No cookies. 1.4-2.8 s.
- **Fields:**
  - `sc_id`, Moneycontrol's id, needed for its other APIs: RELIANCE `RI`, TCS `TCS`, HDFCBANK `HDF01`,
    M&M `MM`, DIXON `DT07`, SULA `SV05`.
  - `name`, `sc_sector`.
  - `pdt_dis_nm` with `ISIN, NSE code, BSE code` inside a `<span>`.
- **Adds:** renames ("zomato" -> Eternal, `Z01`). Abbreviations still fail:
  - "hul" ranks the BSE-only Hindustan Udyog first and Hindustan Unilever second.
  - "sbi" and "lic" return ETFs and other SBI/LIC entities, not SBIN or LICI, in the top 4.
  - Results include BSE-only names, ETFs, NCDs and delisted companies (Reliance Petroleum, HDFC
    warrants), so filter to rows whose NSE code is in `equity_list.csv`.
- **Deterministic mapping:** querying the **ISIN** returns exactly one row, e.g. `INE101A01026` -> `MM`
  (M&M), `INE142Q01026` -> `SV05`, `INE002A01018` -> `RI` (3 of 3). Use NSE symbol -> ISIN (from
  `equity_list.csv`) -> `sc_id`, and cache it forever.
- **No match** returns one stub row: `"pdt_dis_nm":"No Result Available"` (`mc-autosuggest/nomatch.json`).

### 2.3 NSE search

`/api/search/autocomplete?q=` now answers **HTTP 404** "Resource not found" on www.nseindia.in
(`blocked/nse_api_search_autocomplete_404.html`). The new site searches through
`/api/NextApi/globalSearch/<type>?symbol=<q>`; that was not probed (§0).

**Recommendation.**
- **Primary:** offline search over `equity_list.csv`, plus a small curated alias table (sbi -> SBIN,
  lic -> LICI, hul -> HINDUNILVR, l&t -> LT, ril -> RELIANCE, zomato -> ETERNAL, airtel -> BHARTIARTL,
  tata motors -> TMPV + TMCV, ...). Rank: exact symbol, then alias, then whole-word name, then name prefix,
  then symbol prefix. EQ before BE/BZ, and NIFTY membership (`symbols.info()["indices"]`) breaks ties.
- **Fallback:** Moneycontrol autosuggest, only when the offline search finds nothing, filtered to NSE
  codes in the list.

## 3. Need 2: profile and valuation snapshot

### 3.1 What works

**NSE-derived (recommended primary).** Each field comes from NSE answers that worked for all six stocks:

| field | how | check against other sites |
| --- | --- | --- |
| last price, previous close, 52-week high/low | daily bars (existing data layer: Moneycontrol, then NSE bhavcopy `sec_bhavdata_full_DDMMYYYY.csv`) | RELIANCE 52w ₹1,611.80 / ₹1,152.20 on Moneycontrol, Screener (₹1,612 / ₹1,152) and Google Finance |
| EPS TTM, P/E TTM | NSE XBRL results (trader-analyst path, §4): TTM profit attributable to owners ÷ shares outstanding, cross-checked with the sum of 4 quarters' diluted EPS; P/E = price ÷ EPS | RELIANCE EPS ₹60.68 -> P/E 22.26 (Moneycontrol PECONS 22.26, Google 22.26, Screener 22.3, Tickertape 22.27) |
| shares outstanding, market cap | total shares from the shareholding XBRL (`NumberOfShares`, total context: RELIANCE 13,532,538,722), or paid-up capital ÷ face value from the results XBRL; × price | ₹18,28,246 crore (Moneycontrol MKTCAP 18,28,245.98) |
| book value per share, P/B, debt-to-equity, ROE | half-year balance sheet inside the **Q2 and Q4** results XBRL: `EquityAttributableToOwnersOfParent`, `EquityShareCapital`, `BorrowingsCurrent`, `BorrowingsNoncurrent`. RELIANCE 30-Sep-2026: equity ₹9,44,404 crore -> BVPS ₹697.9 (P/B 1.94); borrowings ₹95,208 + ₹2,89,744 crore -> D/E 0.41 on owners' equity; ROE = TTM profit ₹82,110 crore ÷ equity = 8.7% | Screener: BV ₹698, ROE 8.91%. Moneycontrol: D/E 0.41 (FY26), ROE 8.93% (FY26) |
| ROCE | (TTM PBT + TTM finance costs) ÷ (equity + borrowings); finance costs are in the XBRL (`FinanceCosts`) | Screener 10.3%. **Not computed in this research**: best-effort |
| dividend (12 months), yield | `GET /api/corporates-corporateActions?index=equities&symbol=<CODE>&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY` (`exDate`, `subject` "Dividend - Rs 6 Per Share", `faceVal`). RELIANCE ₹6 ÷ ₹1,351 = 0.44%. TCS: ₹11 + ₹46 (special) + ₹31 + ₹12 + ₹12 in the year, so show specials separately | 0.44% on Moneycontrol, Screener and Google |
| face value, ISIN, listing date | `equity_list.csv` | |
| delivery % | bhavcopy `DELIV_PER` (official, daily) | Moneycontrol DELV 49.03 |
| industry | NIFTY lists: `nifty500.csv` (500 names); `https://archives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv` (752 names, includes the Microcap 250). That covers **743 of 2,419 EQ names (31%)**; SULA is in neither | |
| sector P/E, P/B, dividend yield | `GET /api/allIndices` (139 indices, `pe`, `pb`, `dy`; no cookies needed per DESIGN §2) or the daily archive `ind_close_all_DDMMYYYY.csv` (columns `P/E,P/B,Div Yield`) | 23-Nov: NIFTY OIL & GAS 9.84, NIFTY IT 19.36, NIFTY BANK 13.83, NIFTY AUTO 31.1, NIFTY FMCG 33.93, NIFTY CONSUMER DURABLES 59.26, NIFTY 50 20.65, NIFTY MIDCAP 150 27.95, NIFTY SMALLCAP 250 31.92, NIFTY MICROCAP 250 24.38 |

Industry -> index for the sector P/E (the indices exist in `allIndices`):

| NSE industry | index |
| --- | --- |
| Information Technology | NIFTY IT |
| Financial Services | NIFTY FINANCIAL SERVICES (banks: NIFTY BANK, private banks NIFTY PRIVATE BANK, PSU banks NIFTY PSU BANK) |
| Automobile and Auto Components | NIFTY AUTO |
| Fast Moving Consumer Goods | NIFTY FMCG |
| Healthcare | NIFTY HEALTHCARE INDEX (pharma: NIFTY PHARMA) |
| Metals & Mining | NIFTY METAL |
| Oil Gas & Consumable Fuels | NIFTY OIL & GAS |
| Power | NIFTY ENERGY |
| Consumer Durables | NIFTY CONSUMER DURABLES |
| Realty | NIFTY REALTY |
| Chemicals | NIFTY CHEMICALS |
| Construction Materials | NIFTY CEMENT |
| Media Entertainment & Publication | NIFTY MEDIA |
| Construction | NIFTY INFRASTRUCTURE |
| Capital Goods, Consumer Services, Services, Telecommunication, Textiles, Diversified | no sectoral index: show the size bucket instead (NIFTY 50 / MIDCAP 150 / SMALLCAP 250 / MICROCAP 250) |

The sector P/E depends on its definition: for RELIANCE, NIFTY OIL & GAS 9.84, Moneycontrol `IND_PE`
18.59, Tickertape "Sector PE" 12.20. Always name the index.

**Two EPS definitions disagree.** Show which one is used:

| stock | sum of 4 filed diluted EPS | TTM profit to owners ÷ shares outstanding (Moneycontrol `sc_ttm_cons`) | why |
| --- | --- | --- | --- |
| RELIANCE | 60.68 | 60.68 | same |
| TCS | 142.64 | 142.64 | same |
| HDFCBANK | 51.88 | 51.90 | same |
| SULA | 3.18 | 3.18 | same |
| M&M | 172.66 | **155.88** (₹19,385 crore ÷ 124.35 crore shares) | the filed EPS implies about 112 crore shares (₹4,588 crore ÷ ₹40.90 in Q2): most likely M&M excludes the shares held by its own trusts (treasury shares) |
| DIXON | 286.67 | **253.36** | Q2 FY27 XBRL: profit to owners ₹343.66 crore on 6.115 crore shares is ₹56.2, but the filed diluted EPS is ₹67.37, which is the **total** profit incl. minority interest (₹410.87 crore) per share. The filing is internally inconsistent |

Rule for the app: compute EPS TTM = TTM profit attributable to owners ÷ current shares outstanding, show
the filed-EPS sum next to it, and flag a gap above 5%.

**Moneycontrol pricefeed (fallback / cross-check; terms-restricted).**
- **URL:** `GET https://priceapi.moneycontrol.com/pricefeed/nse/equitycash/<sc_id>`,
  `Referer: https://www.moneycontrol.com/`. No cookies. 1.2-1.7 s, about 3.4 KB, worked for all 6.
- **Fields** (strings unless noted):
  - Price: `pricecurrent`, `priceprevclose`, `OPN`, `AVGP`.
  - Valuation: `PE` (standalone) / `PECONS` (consolidated), `SC_TTM` / `sc_ttm_cons` (EPS TTM), `PB` /
    `PBCONS`, `BV` / `BVCONS`, `IND_PE`, `DY` (number), `FV`.
  - Size: `MKTCAP` (₹ crore, number), `SHRS`.
  - Ranges: `52H` / `52L` with `52HDate` / `52LDate`, `LTH` / `LTL` (lifetime).
  - Trading: `DELV`, `AvgDelVolPer_*`, `DVolAvg5/10/20/30`, `5DayAvg` ... `200DayAvg`,
    `upper/lower_circuit_limit`.
  - Returns: `cl1w/1m/3m/6m/1y/2y/3y/5y/10yPerChange`.
  - Classification: `main_sector`, `newSubsector`, `SC_SUBSEC`.
  - Status: `lastupd`, `market_state`.
- **Unknown id:** `{"code":"201","message":"No data found for given key: stk_ZZZZ99_N","data":null}`
  (HTTP 200).
- **Caveat:** `market_state` said `OPEN` on the 24-Nov holiday.

**Moneycontrol stock page (fallback for ROE / D/E history; terms-restricted).**
`GET https://www.moneycontrol.com/india/stockpricequote/<slug>` (`slug` comes in the pricefeed). 5.1 s,
1.39 MB. It embeds:
- `var trend_jsn` = 5 quarters of Promoter (Holding, Pledge), FII, DII, Public, Others.
- `var summary_jsn` = the latest quarter.
- A consolidated annual block: Revenue, Net Profit, EPS, BVPS, ROE, Debt to Equity for FY22-FY26. It
  appears 7 times; no standalone data is embedded.

### 3.2 What does not work

| source | answer |
| --- | --- |
| NSE `/api/quote-equity?symbol=RELIANCE` and `&section=trade_info` | **HTTP 403** "Access Denied" (Akamai) on www.nseindia.com and www.nseindia.in, with cookies primed by `nse_session()`. Each 403 also makes `fetch()` re-prime the session (2 extra home-page GETs, about 4 s), so **never call it** |
| NSE `/api/equity-meta-info?symbol=RELIANCE` | HTTP 404 |
| BSE `api.bseindia.com/BseIndiaAPI/api/ComHeadernew/w`, `getScripHeaderData/w` (Referer and Origin bseindia.com) | HTTP 403 "Access Denied" |
| Yahoo `query2.finance.yahoo.com/v10/finance/quoteSummary/RELIANCE.NS` | HTTP 429 |
| Google Finance `https://www.google.com/finance/quote/RELIANCE:NSE` | HTML 200 (1.3 MB) with P/E 22.26, EPS ₹60.68, 52w, market cap 18.30T, but **wrong values**: "Shares outstanding 6.34B" (actual 13.53 billion) and "Quarterly dividend ₹1.50" (the dividend was ₹6 a year). Do not use |
| Screener.in, Tickertape, Trendlyne | HTML 200 with the full snapshot. Terms allow personal viewing only (§1). Not used |

**Recommendation.**
- **Primary:** NSE-derived (table above). Price from the existing bars; EPS, BVPS, D/E and ROE from XBRL;
  yield from corporate actions; industry from the NIFTY lists; sector P/E from `allIndices`.
- **Fallback:** Moneycontrol pricefeed, for names outside the NIFTY Total Market (industry, `IND_PE`) and
  as a cross-check, labelled "Moneycontrol".

## 4. Need 3: quarterly and annual financials

**NSE XBRL through trader-analyst (works; recommended primary).**
- **Sources:**
  - `GET /api/integrated-filing-results?index=equities&symbol=<CODE>&type=Integrated%20Filing-%20Financials`
    (quarters from March 2025).
  - `GET /api/corporates-financial-results?index=equities&symbol=<CODE>&period=Quarterly` (older).
  - Each XBRL from `https://nsearchives.nseindia.in/corporate/xbrl/<file>.xml`.
- **Run:** `python3 .claude/skills/trader-analyst/facts.py <SYM> --quarters 5 --no-filings` worked for all
  6 stocks: **18.6-23.5 s cold** per stock (2 lists plus about 8-10 XBRL files), **0.12 s warm** (lists
  cached 6 h, XBRL forever).
- **`--json` gives per quarter:**
  - `revenue`; for banks total income, with `bank: true`.
  - `operating_income`: EBITDA excluding other income, or a bank's PPOP.
  - `pbt`, `exceptional`, `other_income`.
  - `net_income`: attributable to owners.
  - `eps_diluted`.
  - `operating/pbt/net_margin`, `revenue_yoy`, `net_income_yoy`, `eps_yoy`, `eps_comparable` /
    `share_change` (bonus and split flag).
  - `filed`, `audited`, `url` (iXBRL page), `xbrl`.
- **Plus `ttm`.** Margins and YoY are computed by the tool. Banks: NII is `None` in this path (only total
  income and PPOP).
- **Examples (Q2 FY27, consolidated):**
  - RELIANCE revenue ₹3,32,861 crore (+28.6%), net ₹25,548 crore, EPS ₹18.88.
  - HDFCBANK total income ₹1,29,359 crore, PPOP margin 25.4%, net ₹20,700 crore; earlier quarters
    flagged `shares x2.00` (1:1 bonus).
  - DIXON revenue ₹21,794 crore (+46.7%), EBITDA margin 2.7%.
  - SULA revenue ₹145 crore, net ₹8 crore.
- **Annual figures:** sum four quarters (the March filing holds Jan-Mar). The Q2/Q4 files carry the
  half-year balance sheet (§3).
- **Faster alternative:** the Moneycontrol stock page's annual block (Revenue, Net Profit, EPS, BVPS, ROE,
  D/E, FY22-FY26, consolidated) in one 5 s request. Terms-restricted; fallback only.

**Recommendation.**
- **Primary:** NSE XBRL. Cache it; the first analysis of a stock costs about 20 s, so run it in the
  background while the chart part renders.
- **Fallback:** the Moneycontrol stock page's annual block.

## 5. Need 4: shareholding pattern by quarter

**NSE shareholding master (works; primary).**
- **URL:** `GET /api/corporate-share-holdings-master?index=equities&symbol=<CODE>` through
  `nse_session()`. 4.8 s on the first call, 43 KB.
- **RELIANCE:** 23 quarters, newest first: `date` "30-SEP-2026", `pr_and_prgrp` "50.44" (promoter %),
  `public_val` "49.56", `employeeTrusts`, `broadcastDate`, `submissionDate`, `revisedStatus`,
  `remarksWeb` (company notes, e.g. why the promoter % moved), `xbrl`.
- **QoQ promoter change** comes straight from consecutive rows: 50.48 -> 50.44 in the September quarter.

**NSE shareholding XBRL (works; primary for the split).**
- **URL:** the `xbrl` link, e.g.
  `https://nsearchives.nseindia.in/corporate/xbrl/SHP_1742991_21102026042504_WEB.xml`. No cookies, 1.9 s,
  523 KB.
- **Parse:** `ShareholdingAsAPercentageOfTotalNumberOfShares`, `NumberOfShares` and
  `NumberOfShareholders` per **dimension context** (`xbrldi:explicitMember`; skip `typedMember` contexts,
  which are individual holders). RELIANCE 30-Sep-2026:

  | member | % |
  | --- | --- |
  | `ShareholdingOfPromoterAndPromoterGroup` | 50.44 |
  | `PublicShareholding` | 49.56 |
  | `InstitutionsForeign` (FII/FPI) | 16.67 |
  | `InstitutionsForeignPortfolioInvestorCategoryOne` | 15.98 |
  | `InstitutionsDomestic` (DII) | 21.72 |
  | `MutualFundsOrUTI` | 10.31 |
  | `InsuranceCompanies` | 9.47 |
  | `ResidentIndividualShareholdersHoldingNominalShareCapitalUpToRsTwoLakh` | 7.24 |

  Total holders: 50,72,457. Screener shows the same promoter 50.44 and FII 16.67, with DII 21.62 (its
  grouping differs by 0.1 point).
- **Pledge:** this file has only the flag `WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged`; the
  pledged amount fields appear only when shares are pledged.
- **History:** one XBRL per quarter, cached forever, gives QoQ changes for every category.

**Moneycontrol** (`trend_jsn` on the stock page, §3) has 5 quarters including `Pledge`. Its promoter %
uses a different denominator: 49.62% = 6,715,496,096 ÷ 13,532,538,722 (all shares, including those
underlying depository receipts). NSE's 50.44% follows SEBI's (A+B+C2) definition. Do not mix the two.

**BSE:** not reachable (403).

**Recommendation.**
- **Primary:** NSE master (promoter/public trend) plus the latest 2-4 SHP XBRLs (category split, holders,
  pledge flag).
- **Fallback:** Moneycontrol `trend_jsn`, labelled with its definition.

## 6. Need 5: "big people"

### 6.1 (a) Analyst and brokerage recommendations, target prices

**Moneycontrol estimates (works; terms-restricted; free part only).**

| call | URL (`Referer: https://www.moneycontrol.com/`, no cookies) | answer |
| --- | --- | --- |
| consensus | `GET https://api.moneycontrol.com/mcapi/v1/stock/estimates/consensus?scId=<id>&ex=N&deviceType=W` | 5 months of counts by `Buy` / `Outperform` / `Hold` / `Underperform` / `Sell` |
| analyst rating | `.../estimates/analyst-rating?deviceType=W&scId=<id>&ex=N` | % split, `finalRating`, `analystCount` |
| price forecast | `.../estimates/price-forecast?scId=<id>&ex=N&deviceType=W` | weekly price `graphData` plus `high` / `mean` / `low` targets and **`displayLock: "Y"`** for all 6 stocks |

0.9-2.2 s each. Unknown id: HTTP 204, empty body.

Latest month (Nov 2026):

| stock | Buy | Outperform | Hold | Underperform | Sell | `finalRating` |
| --- | --- | --- | --- | --- | --- | --- |
| RELIANCE | 18 | 6 | 1 | 0 | 0 | Buy (25 analysts) |
| TCS | 13 | 11 | 12 | 1 | 3 | Outperform (40) |
| HDFCBANK | 33 | 5 | 2 | 0 | 0 | Buy (40) |
| M&M | 28 | 6 | 2 | 0 | 0 | Buy (36) |
| DIXON | 16 | 6 | 1 | 2 | 2 | Outperform (27) |
| SULA | 1 | 0 | 2 | 0 | 0 | Outperform (3) |

Show the counts, not `finalRating`: SULA's "Outperform" sits on 67% Hold. Tickertape's page agrees on
coverage ("from 25 analysts" for RELIANCE).

**Do not use the target prices.** Moneycontrol's own `stock_forecast.js` replaces HIGH / MEAN / LOW with a
lock icon when `displayLock == "Y"` (`${displayLock == 'Y' ? imgLock : forecastPriceFormat(high)}`). The
consensus target is a Moneycontrol Pro field, and taking it from the JSON would get around their paywall.
The fixtures keep those three values redacted. Trendlyne's consensus and EPS estimates are marked
"Forecaster is a Premium Feature"; Yahoo is 429.

**Headline extraction from Google News RSS (works).**
- **URL:** `GET https://news.google.com/rss/search?q="<Company Name>" target price when:30d&hl=en-IN&gl=IN&ceid=IN:en`
  (URL-encoded). 1.2-2.0 s.
- **Strict filter.** The title must:
  - name the company (its name, alias or NSE code), and
  - name a broker from a list (Motilal Oswal, Jefferies, JPMorgan, Nomura, CLSA, Goldman Sachs,
    Macquarie, Citi, ICICI Securities, Kotak, Nuvama, Elara, Axis Securities, Choice, Religare, BOB
    Capital ...), and
  - carry a rating word or a ₹ target or an "x% upside".
- **Result:** of 47 / 15 / 67 / 97 / 28 items, 10 / 2 / 7 / 1 / 0 broker calls (RELIANCE / TCS / M&M /
  HDFCBANK / SULA). Real examples from 30 days to 24-Nov:
  - 19-Nov, Economic Times: "Reliance Industries share rebound is not over yet, says JPMorgan. Target
    price set at Rs 1,675".
  - 20-Nov, Univest: "RIL Target Price Rs 1,696: Why Religare Sees 47% Upside".
  - 23-Nov, ad-hoc-news.de: "Reliance Industries stock faces Macquarie downgrade and target cut".
  - 01-Nov, ET Now: "Nuvama retains BUY rating, revises target price".
  - 30-Oct, TradingView: "Nomura retains 'Buy', target price at Rs 2,630" (TCS).
  - 07-Nov, Moneycontrol: "Buy Mahindra and Mahindra; target of Rs 3800: ICICI Securities".
  - 06-Nov, Investment Guru India: "Buy Mahindra & Mahindra Ltd for Target Rs 4,130 by Elara Capital".
  - 13-Nov, ad-hoc-news.de: "HDFC Bank stock: Citi raises target to Rs 940".
- **Known misses:**
  - "add Rs 86,400 crore in m-cap" read as an "add" rating.
  - Basket headlines ("9 stocks to buy ... up to 45% upside") carry an upside that is not this stock's.
  - Targets written as "JPMorgan Rs 1,675" are missed by the target regex.
  - Syndicated copies repeat one call.
- **Handling:** deduplicate by (broker, date ± 3 days), show each call as a headline with its link, and
  never average these into a "consensus".
- trader-news' default query (`"<name>" NSE when:<d>d`) mostly brings SEO pages ("Stock Forecast &
  Analyst Predictions"), so use the dedicated `target price` / `brokerage` query.

**Recommendation.**
- **Primary:** headline-extracted broker calls (broker, rating, target if stated, date, source link).
- **Fallback / context:** Moneycontrol consensus counts and analyst rating, labelled "Moneycontrol,
  N analysts", fetched on demand.
- **Never** a consensus target price.

### 6.2 (b) Bulk and block deals

| source | answer |
| --- | --- |
| `https://archives.nseindia.com/content/equities/bulk.csv` and `block.csv` (also `nsearchives.nseindia.com`) | **works**, no cookies, 1.2-1.8 s: the **latest session only** (both `23-NOV-2026` on 24-Nov morning). Columns `Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks` |
| `GET /api/snapshot-capital-market-largedeal` | **works**, 2.1 s: `as_on_date`, `BULK_DEALS_DATA` (89), `BLOCK_DEALS_DATA` (5), `SHORT_DEALS_DATA` (93) for the latest session; keys `date, symbol, name, clientName, buySell, qty, watp, remarks` |
| `GET /api/historical/bulk-deals?symbol=<CODE>&from=DD-MM-YYYY&to=DD-MM-YYYY` and `historical/block-deals` | **do not work**: HTTP 200 with an HTML page, "This site is not accessible in your region at the moment" |

**Recommendation.** History has to be built locally.
- **Primary:** the archive CSVs, downloaded once per session after the close (shared by every stock) and
  kept in `.cache/deals/<date>.csv`.
- **Fallback:** the `largedeal` snapshot.
- **News:** "block/bulk deal" tagged headlines (trader-news tags them) for anything older than the local
  history.
- **UI:** say since when deals are recorded.

### 6.3 (c) Insider / promoter trading (PIT) and SAST

**PIT.** `GET /api/corporates-pit?index=equities&symbol=<CODE>[&from_date=DD-MM-YYYY&to_date=DD-MM-YYYY]`
works (2.0-5.3 s).
- **Without dates:** the latest 20 disclosures.
- **Fields:** `acqName`, `personCategory` (Promoter Group, Immediate relative, KMP, Designated
  Employees...), `tdpTransactionType` (Buy / Sell / Pledge Revoke / Pledge Invoke), `acqMode` (Market
  Purchase / Market Sale / Off Market / Gift ...), `secAcq` (shares), `secVal` (₹), `befAcqSharesPer` /
  `afterAcqSharesPer`, `acqfromDt` / `acqtoDt`, `intimDt`, `date`, `xbrl`.
- **The date filter works:** RELIANCE 01-Jan to 28-Feb-2026 = 4 rows.
- **Coverage looks incomplete for 2025-26:**
  - 01-Jan to 24-Nov-2026: TCS 0 rows, M&M 0, DIXON (2025-26) 0.
  - The newest no-date rows: RELIANCE 18-Feb-2026, M&M 01-Oct-2025, DIXON 08-Mar-2024, SULA 01-Aug-2023.
  - A market-wide week (17-23 Nov 2026, no symbol) returned 0.
  - "No insider trades" from this feed is therefore **not** evidence of none.

**SAST.** `GET /api/corporate-sast-reg29?index=equities&symbol=<CODE>` works (2.1 s, DIXON 20 rows):
`acquirerName`, `promoterType` (Y/N), `acqSaleType`, `acquisitionMode`, `noOfShareAcq` / `noOfShareSale`
/ `noOfShareAft`, `totAftShare` (%), `regType` (Reg29(1)/(2)), `acquirerDate`, `timestamp`, `attachement`.
Example: Sunil Vachani (promoter) sold 16.7 lakh shares in the open market on 23-Jun-2025, leaving 2.13%.

**Recommendation.**
- **Primary:** NSE PIT plus SAST, showing the last 12 months. Label PIT "as filed on NSE; may be
  incomplete".
- **Fallback:** headlines tagged "people" / "promoter" in news. Trendlyne's insider pages are not usable
  (terms).

### 6.4 (d) Market-wide FII/DII cash flows (context)

- **`GET /api/fiidiiTradeReact` works** (2.2 s, 218 bytes). It returns the latest session only:
  `[{"category":"DII","date":"23-Nov-2026","buyValue":"16505.75","sellValue":"19265.87","netValue":"-2760.12"},`
  `{"category":"FII/FPI",...,"netValue":"5672.99"}]` (₹ crore).
- **History:** cache one row per session to build it.
- **NSDL's FPI daily report** (`https://www.fpi.nsdl.co.in/web/Reports/Latest.aspx`) fails at TLS through
  the proxy (`SSLEOFError: UNEXPECTED_EOF_WHILE_READING`).

**Recommendation.**
- **Primary:** `fiidiiTradeReact`, cached daily.
- **Fallback:** omit the context line (it is not stock-specific).

## 7. Need 6: news

| feed | works | scope | notes |
| --- | --- | --- | --- |
| NSE corporate announcements `GET /api/corporate-announcements?index=equities&symbol=<CODE>&from_date=..&to_date=..` (trader-news) | yes, 2.4 s | per company, official | `desc` (category), `attchmntText`, `attchmntFile` (PDF), `an_dt`, `sort_date`, `hasXbrl`. SULA: 9 in a month (analyst / con-call updates, newspaper publications, an "Action(s) initiated or orders passed" disclosure) |
| NSE event calendar, board meetings (`data.corporate_events`) | yes (DESIGN §2) | per company | next results date |
| Google News RSS India (trader-news) | yes, 1.2-2.0 s | per company (search) | `python3 .claude/skills/trader-news/news.py --tickers <6 symbols> --hours 168 --all --dry-run --json` took **29 s**: 59 Google items, 16 NSE items; it skipped 28 quote/chart pages and 68 results that did not name the company. robots.txt gray area (§1) |
| Economic Times RSS: `https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms` (stocks), `.../markets/rssfeeds/1977021501.cms` (markets) | yes, 0.9-1.3 s | market-wide, 50 items, about 21 h span | personal use allowed with a link back; filter by company name |
| Business Standard RSS: `https://www.business-standard.com/rss/markets/news-10601.rss`, `.../rss/companies/quarterly-results-10103.rss` | yes, 1.0-1.3 s | market-wide, 35 items (results feed spans 10 days) | filter by company name |
| Mint RSS `https://www.livemint.com/rss/markets` | yes, 1.4 s | market-wide, 35 items, about 17 h | often "stocks to buy" pieces with targets: feed them to the broker-call extractor |
| Moneycontrol RSS `https://www.moneycontrol.com/rss/latestnews.xml`, `buzzingstocks.xml`, `marketreports.xml` | **stale**: newest item 23-Apr-2024 | | dead; do not use. `https://www.moneycontrol.com/rss/` index answered 503 |
| Yahoo RSS | 429 (DESIGN §2) | | |

**Recommendation.**
- **Primary:** NSE announcements (facts) plus Google News per company (headlines), as trader-news does.
- **Fallback:** ET + Business Standard + Mint market feeds filtered by company name and NSE code. They
  are market-wide, so expect few or no hits for small caps.

## 8. Need 7: price data for SMC (multiple timeframes)

**Moneycontrol techCharts (already the data layer's provider).**
- **URL:**
  `GET https://priceapi.moneycontrol.com/techCharts/indianMarket/stock/history?symbol=<NSE code, & as %26>&resolution=<1|5|15|60|1D>&from=0&to=<epoch>&countback=<n>&currencyCode=INR`.
- **Measured depth** with a large `countback`:

  | resolution | RELIANCE | M&M | SULA (listed Dec-2022) | latency, size |
  | --- | --- | --- | --- | --- |
  | 1D | 2000-01-03 -> 2026-11-23 (6,683 bars with `countback=20000`) | from 2006 with `countback=5000` | 972 bars from 2022-12-22 | 1.9-3.2 s, 43-240 KB |
  | 60 | 1,935 bars, 249 sessions, 2025-11-24 -> 2026-11-23 | same | same | 1.7-3.1 s |
  | 15 | 6,386 bars, 1 year | 6,379 | 6,429 | 2.3-2.9 s, about 290 KB |
  | 5 | 18,631 bars, 1 year | 18,610 | 18,782 | 3.0-3.7 s, about 850 KB |
  | 1 | **91,576 bars, 248 sessions** (`countback=200000`), median 374 bars a session | (60,001 with `countback=60000`) | | 11.8 s, about 4 MB |

- **Intraday is a rolling 1-year window.** `to` = 2025-06-02 gives `{"s":"no_data"}` for 1, 5, 15 and 60.
- **Correction to DESIGN §2.** "1-minute ~110 sessions" was a `countback` limit; 1-minute also reaches a
  full year.
- **60m is unusable natively; build it from 15m** (as the data layer does). Bars are stamped at whole UTC
  hours (08:30, 09:30 ... 15:30 IST). 205 of 249 sessions have 8 bars (an 08:30 bar mixes pre-open and
  continuous trading), and 39 sessions have no 14:30 bar.
- **Anomalies to keep filtering** (`tests/fixtures/stock/mc-techcharts/`):
  - The 5m bar at 15:20 on 23-Nov has **volume -12,666,176**. The 15:15-15:25 bars are closing-auction
    placeholders and the 15:30 bar is the auction print.
  - The holiday **24-Nov has a flat 0-volume 5m bar at 09:25**.
  - The latest 1D bar is stamped 11:00 IST, the others 05:30 IST (00:00 UTC). Key daily bars by IST date.
- **Higher timeframes:** weekly and monthly can be resampled from 1D (20 years); 4-hour from 15m (1 year).
- **No fallback for intraday.** The bhavcopy is daily only and Yahoo is 429. SMC on 60m/15m/5m works only
  while Moneycontrol answers. Daily SMC (order blocks, FVGs, BOS/CHoCH, liquidity pools) has the
  bhavcopy fallback (unadjusted: the data layer patches only the last 3 sessions).

**Recommendation.**
- **Primary:** Moneycontrol 1D (2 years for the engine, up to 20 for weekly structure), 15m (1 year;
  60m and 4h built from it), 5m (60 sessions for entries).
- **Fallback:** NSE bhavcopy for daily.
- **No intraday fallback:** say "intraday timeframes unavailable right now" and run SMC on daily and
  weekly only.

## 9. Request budget and caching (one analysis)

Cold, one stock, about 25 requests:
- Bars: 3 (1D, 15m, 5m).
- XBRL results: 2 lists + about 8 files.
- Shareholding: master + 2 XBRL.
- NSE: corporate actions, announcements, PIT, SAST.
- Google News: 1-2.
- Per session, shared by all stocks: allIndices, fiidii, bulk.csv, block.csv.
- Optional Moneycontrol: pricefeed, consensus, analyst-rating, and autosuggest only on a search miss.

Sequentially that is about 45-60 s, dominated by the XBRL step (about 20 s) and NSE's 2-3 s per call.
Warm (same day), about 6-8 requests and under 10 s.

Suggested TTLs:

| data | TTL |
| --- | --- |
| ISIN -> `sc_id`, XBRL files | forever |
| XBRL lists, SHP master | 6 h |
| corporate actions, PIT, SAST, estimates | 1 day |
| deals, FII/DII | per session (after the close) |
| allIndices, pricefeed | 15 min while open, else until the next session |
| news | 15 min |
| bars | as the data layer does |

## 10. Need -> primary source -> fallback -> what to show when both fail

| need | primary | fallback | when both fail |
| --- | --- | --- | --- |
| 1. Name -> `.NS` symbol | offline `equity_list.csv` + alias table (refresh EQUITY_L weekly) | Moneycontrol autosuggest (filtered to NSE codes in the list; ISIN -> `sc_id`) | "No NSE stock matches '<q>'. Try the NSE symbol (e.g. SBIN) or the full company name", plus the 5 closest names from the offline list (the offline list never fails) |
| 2. Price, 52-week range, delivery % | daily bars (Moneycontrol) | NSE bhavcopy | "No price data right now: analysis not possible" (hard stop) |
| 2. EPS TTM, P/E, BVPS, P/B, D/E, ROE, market cap | NSE XBRL results + SHP total shares + price | Moneycontrol pricefeed (labelled) | each field "—" with "NSE results could not be read (reason); last known <value> as of <date>" when a cached value exists |
| 2. Dividend yield | NSE corporate actions | Moneycontrol `DY` | "—" ("dividend history unavailable") |
| 2. Industry, sector P/E | NIFTY lists + `allIndices` / `ind_close_all` | Moneycontrol `main_sector`, `IND_PE` | the size bucket's P/E (NIFTY 50 / MIDCAP 150 / SMALLCAP 250 / MICROCAP 250), named as such |
| 3. Quarterly / annual financials | NSE XBRL (trader-analyst) | Moneycontrol stock-page annual block | "Results filings could not be read now"; show cached quarters with their dates; never fill a missing quarter |
| 4. Shareholding by quarter | NSE SHP master + SHP XBRL | Moneycontrol `trend_jsn` (its own promoter definition) | "Shareholding unavailable"; show the last cached quarter with its date |
| 5a. Analyst / broker calls | broker-call headlines (Google News + ET/Mint feeds), each with its link | Moneycontrol consensus counts and analyst rating | "No broker calls found in the news in the last 30 days" (or "could not check the news"); **never** a consensus target |
| 5b. Bulk / block deals | NSE archive `bulk.csv` / `block.csv`, accumulated per session | `/api/snapshot-capital-market-largedeal` | "No bulk or block deals recorded since <first recorded date>" or "could not check" |
| 5c. Insider (PIT) / SAST | NSE `corporates-pit` + `corporate-sast-reg29` | "people" / "promoter" headlines | "NSE's insider feed returned nothing for this period; it looks incomplete for 2025-26, so this is not evidence of no trades" |
| 5d. FII/DII flows | NSE `fiidiiTradeReact` (cached daily) | (none) | leave the line out |
| 6. News | NSE announcements + Google News RSS | ET / Business Standard / Mint market feeds filtered by name | "Could not reach the news feeds"; NSE filings and the results calendar still shown if they answered |
| 7. Bars for SMC | Moneycontrol 1D / 15m / 5m (60m and 4h built from 15m) | NSE bhavcopy (daily only) | intraday down: SMC on daily + weekly only, saying so; daily down: hard stop (as row 2) |

## 11. Fields the analysis JSON can rely on vs best-effort

**Can rely on.** Official or derived from official files; worked for all 6 test stocks, including the small
cap; offline-testable with `tests/fixtures/stock/` and the existing fixtures:
- symbol (`.NS`), company name, ISIN, series, face value, listing date
- daily OHLCV, at least 2 years (Moneycontrol, bhavcopy fallback); last close, previous close, 52-week
  high/low (from bars), delivery % (bhavcopy)
- quarterly results, consolidated (standalone on request): revenue / total income, EBITDA or PPOP, PBT,
  net profit to owners, diluted EPS, margins, YoY, TTM, filing date and link, bonus/split flag
- EPS TTM (profit ÷ shares, with the filed-EPS sum and a mismatch flag) and P/E TTM
- book value per share, P/B, debt-to-equity, ROE (from the latest half-year balance sheet; carry its date)
- market cap (price × shares from the SHP XBRL)
- dividends in the last 12 months and the yield (special dividends listed separately)
- shareholding by quarter: promoter %, public % (up to 23 quarters); for the latest quarters FII/FPI,
  DII, mutual funds, insurance, retail < ₹2 lakh, number of holders; QoQ changes; promoter-pledge flag
- NSE corporate announcements and the next results / board-meeting date
- sector-index P/E, P/B, dividend yield (`allIndices` / `ind_close_all`) for names whose industry is
  known from the NIFTY lists
- bulk / block deals of the latest session (market-wide file)
- market-wide FII/DII net flows for the latest session

**Best-effort.** Show with a source label, and allow the field to be absent:
- industry for names outside the NIFTY Total Market (69% of EQ names; Moneycontrol only)
- analyst consensus counts and rating (Moneycontrol, terms-restricted); **no consensus target price at
  all**
- individual broker calls and targets (headline extraction: heuristic, deduplicated, each with its link)
- bulk / block deal history (only what has been recorded locally since the feature started)
- insider trading (PIT: incomplete for 2025-26) and SAST (sparse by nature)
- promoter-pledge amount (present in the XBRL only when shares are pledged)
- ROCE (derived; not checked against a reference here)
- intraday 60m / 15m / 5m / 1m bars for SMC (Moneycontrol only, rolling 1 year, no fallback)
- news headlines (Google News: robots.txt gray area; publisher feeds are market-wide)
- FII/DII history (only what has been cached day by day)
- anything from Moneycontrol used as a fallback (valuation snapshot, annual ROE / D/E history,
  shareholding trend)

**Not a source.** Do not build on these:
- NSE `quote-equity` (403), `equity-meta-info` (404), `search/autocomplete` (404), `historical/bulk-deals`
  and `block-deals` (region-blocked HTML)
- BSE API (403), Yahoo (429), NSDL FPI (TLS failure)
- Moneycontrol RSS (stale since April 2024) and Moneycontrol price-forecast targets (Pro, locked)
- Google Finance (wrong shares outstanding and dividend)
- Screener / Tickertape / Trendlyne (terms)

Not investment advice: these sources describe a company and what others say about it. Probabilities in
the tab must still come from the stock's own price history (`nsetrader.simulate`), never from analyst
targets.
