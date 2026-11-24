# Stock-analysis tab fixtures (real answers, trimmed)

Real responses captured on **Tuesday 24-Nov-2026, 09:07-09:36 IST** from this machine's network (corporate
TLS-intercepting proxy, CA bundle `cacert.pem`, generic desktop User-Agent `nsetrader.net.USER_AGENT`, no
personal details). 24-Nov-2026 is an NSE holiday (Prakash Gurpurb), so every market answer reflects the
**23-Nov-2026 session** (RELIANCE closed ₹1,351.00). Findings and recommendations:
[docs/research/stock-data-sources.md](../../../docs/research/stock-data-sources.md).

Test stocks: RELIANCE (Moneycontrol id `RI`), TCS (`TCS`), HDFCBANK (`HDF01`), M&M (`MM`), DIXON (mid cap,
`DT07`), SULA (small cap, ₹1,171 crore market cap, `SV05`).

## How they were captured

Run from the project root. Everything goes through `nsetrader.net` (certificate checks on):

```bash
# plain GET (Moneycontrol, NSE archives, RSS). Moneycontrol calls add its Referer.
python3 -c 'import sys; sys.path.insert(0, "."); from nsetrader import net; sys.stdout.buffer.write(net.fetch(sys.argv[1], headers={"Referer": "https://www.moneycontrol.com/"}))' "<URL>" > out

# NSE JSON API with the cookie session (primes https://www.nseindia.com/ and https://www.nseindia.in/, Referer set;
# www.nseindia.com/api/* answers 301 to www.nseindia.in/api/*, which urllib follows)
python3 -c 'import sys; sys.path.insert(0, "."); from nsetrader import net; sys.stdout.buffer.write(net.fetch(net.NSE_API + sys.argv[1], session=net.nse_session()))' "<path?query>" > out
```

Trimming (the only edits): JSON lists keep their **first N records unchanged**; RSS files keep the channel
header and the selected `<item>` blocks **byte for byte**; CSVs keep the header and the first rows; XBRL is
whole, gzip-compressed (`mtime=0`). One deliberate redaction: in `mc-estimates/price-forecast_*_redacted.json`
the `high`, `mean` and `low` target prices are set to `null` and `graphData` is cut to 6 points, because the
answer says `"displayLock": "Y"` and Moneycontrol's free page hides those three numbers behind a lock icon
(a Moneycontrol Pro field; see the research doc). Nothing else is changed.

## Files

| folder / file | request (all GET) | notes |
| --- | --- | --- |
| `mc-autosuggest/<query>.json` | `https://www.moneycontrol.com/mccode/common/autosuggestion_solr.php?classic=true&query=<q>&type=1&format=json` with q = `reliance`, `tata%20motors`, `hdfc%20bank`, `m%26m`, `infosys`, `zomato`, `hul`, `tcs`, `dixon`, `sula%20vineyards`, `lic`, `sbi`, `qqxqzz` (`nomatch.json`) | first 5 rows of each. `pdt_dis_nm` holds `ISIN, NSE code, BSE code` in a `<span>`; `sc_id` is Moneycontrol's id |
| `mc-autosuggest/isin_<ISIN>.json` | same, `query=<ISIN>` | exactly one row: the deterministic NSE symbol -> ISIN -> `sc_id` mapping |
| `mc-pricefeed/<sc_id>.json` | `https://priceapi.moneycontrol.com/pricefeed/nse/equitycash/<sc_id>` | whole answers (~3.4 KB). `UNKNOWN.json` = `sc_id` `ZZZZ99` (`"code":"201"`, `"data":null`) |
| `mc-stockpage/RI_embedded.html` | `https://www.moneycontrol.com/india/stockpricequote/refineries/relianceindustries/RI` (1.39 MB) | only the three embedded JSON blocks, copied byte for byte: `trend_jsn`, `summary_jsn`, the consolidated annual overview |
| `mc-estimates/consensus_<sc_id>.json` | `https://api.moneycontrol.com/mcapi/v1/stock/estimates/consensus?scId=<id>&ex=N&deviceType=W` | whole. Buy / Outperform / Hold / Underperform / Sell counts for 5 months |
| `mc-estimates/analyst-rating_<sc_id>.json` | `.../estimates/analyst-rating?deviceType=W&scId=<id>&ex=N` | whole. Percent split, `finalRating`, `analystCount` |
| `mc-estimates/price-forecast_<sc_id>_redacted.json` | `.../estimates/price-forecast?scId=<id>&ex=N&deviceType=W` | **redacted** (see above) |
| `mc-estimates/consensus_UNKNOWN_http204.txt` | consensus for `ZZZZ99` | the answer was HTTP 204 with an empty body |
| `mc-techcharts/RELIANCE_<res>_*.json` | `https://priceapi.moneycontrol.com/techCharts/indianMarket/stock/history?symbol=RELIANCE&resolution=<res>&from=0&to=<now>&countback=<n>&currencyCode=INR` | arrays sliced by bar: 5m tail of 23-Nov (closing-auction bars, a **negative volume** at 15:20, the 15:30 auction print) plus the flat 0-volume placeholder dated 24-Nov (a holiday); 60m bars of 20/23/24-Nov (stamped 09:30 ... 15:30 IST = whole UTC hours); 15m of 23-Nov; 1D first 3 bars (from 2000-01-03, `countback=20000`) and last 5 (the latest stamped 11:00 IST, the others 05:30 IST) |
| `nse-shareholding/shp_master_RELIANCE.json` | `/api/corporate-share-holdings-master?index=equities&symbol=RELIANCE` | first 5 of 23 quarters. `pr_and_prgrp` = promoter %, `public_val`, `xbrl` = link to the quarter's XBRL |
| `nse-shareholding/SHP_1742991_21102026042504_WEB.xml.gz` | `https://nsearchives.nseindia.in/corporate/xbrl/SHP_1742991_21102026042504_WEB.xml` (RELIANCE, 30-Sep-2026) | whole. Category % via dimension contexts (promoter 50.44, FII 16.67, DII 21.72, MF 10.31, insurance 9.47, holders 50,72,457) |
| `nse-pit/pit_RELIANCE_nodate.json` | `/api/corporates-pit?index=equities&symbol=RELIANCE` | first 6 of 20 (no dates = the latest 20 disclosures) |
| `nse-pit/pit_RELIANCE_01-01-2026_28-02-2026.json` | same `&from_date=01-01-2026&to_date=28-02-2026` | whole (4 rows) |
| `nse-pit/pit_TCS_01-01-2026_24-11-2026_empty.json` | same for TCS, 2026 | whole: **empty** (coverage gap, see the doc) |
| `nse-pit/pit_SULA_nodate.json` | `/api/corporates-pit?index=equities&symbol=SULA` | first 3 |
| `nse-sast/sast_reg29_DIXON.json` | `/api/corporate-sast-reg29?index=equities&symbol=DIXON` | first 5 of 20 |
| `nse-deals/bulk.csv`, `block.csv` | `https://archives.nseindia.com/content/equities/bulk.csv`, `block.csv` | the latest session only (23-Nov-2026); bulk = header + 10 rows, block = whole (5 rows) |
| `nse-deals/snapshot-capital-market-largedeal.json` | `/api/snapshot-capital-market-largedeal` | each list cut to 3 (counts on 23-Nov: 89 bulk, 5 block, 93 short) |
| `nse-deals/historical-bulk-deals_region_blocked.html` | `/api/historical/bulk-deals?symbol=RELIANCE&from=24-11-2025&to=24-11-2026` | whole: an HTML page "This site is not accessible in your region at the moment" (HTTP 200) |
| `nse-market/fiidiiTradeReact.json` | `/api/fiidiiTradeReact` | whole: FII/FPI and DII buy/sell/net (₹ crore) for 23-Nov-2026 only |
| `nse-market/allIndices_sectors.json` | `/api/allIndices` | 11 of 139 rows kept (NIFTY 50, sectoral indices): `pe`, `pb`, `dy` |
| `nse-market/ind_niftytotalmarket_list_head.csv` | `https://archives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv` | header + 5 of 752 rows (industry for the 752 names) |
| `nse-corporate/corporateActions_<SYM>_24-11-2025_24-11-2026.json` | `/api/corporates-corporateActions?index=equities&symbol=<SYM>&from_date=24-11-2025&to_date=24-11-2026` | whole (dividends for the yield) |
| `nse-corporate/announcements_SULA_24-10-2026_24-11-2026.json` | `/api/corporate-announcements?index=equities&symbol=SULA&from_date=24-10-2026&to_date=24-11-2026` | first 3 of 9 |
| `nse-xbrl/INTEGRATED_FILING_INDAS_1750537_...xml.gz` | RELIANCE consolidated, quarter to 30-Sep-2026 (from `/api/integrated-filing-results`) | whole: has the half-year balance sheet (equity ₹9,44,404 crore attributable to owners, borrowings) |
| `nse-xbrl/INTEGRATED_FILING_INDAS_1750473_...xml.gz` | DIXON consolidated, 30-Sep-2026 | whole: filed diluted EPS ₹67.37 does not equal profit to owners / shares (₹56.2); see the doc |
| `nse-xbrl/if-SULA.json`, `nse-xbrl/INTEGRATED_FILING_INDAS_1754235_...xml.gz` | `/api/integrated-filing-results?index=equities&symbol=SULA&type=Integrated%20Filing-%20Financials` and its latest consolidated XBRL | small-cap results case |
| `google-news/gn_<SYM>_*.xml` | `https://news.google.com/rss/search?q=<q>&hl=en-IN&gl=IN&ceid=IN:en` with q = `"Reliance Industries" target price when:30d`; `"Tata Consultancy Services" OR TCS brokerage target when:30d`; `"Mahindra & Mahindra" target price when:30d`; `"HDFC Bank" target price when:30d`; `"Sula Vineyards" when:30d` (URL-encoded) | the items that are broker calls naming the company plus a few that are not (other companies, opinion pieces) as negatives |
| `news-labels.json` | **derived**: the method study's hand-labelled headline set (`docs/research/stock-analysis-method.md` §3.7; 273 headlines from the trader-news fixture feeds and 22 Google News India queries of 24-Nov-2026, labelled P / N / U / X before the scorer was run, dev / test split) | title, company, the query it came from, publisher, label, split only; `tests/test_newsscore.py` re-checks the scorer's 83.3% held-out accuracy on it |
| `google-news/broker_calls_extracted.jsonl` | **derived**: the strict headline extractor's output on the full captures (broker, rating word, target ₹, upside %) | 20 calls: RELIANCE 10, TCS 2, M&M 7, HDFCBANK 1, SULA 0 |
| `publisher-rss/et_*.xml` | `https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms`, `.../markets/rssfeeds/1977021501.cms` | first 5 / 4 items |
| `publisher-rss/bs_*.xml` | `https://www.business-standard.com/rss/markets/news-10601.rss`, `.../rss/companies/quarterly-results-10103.rss` | first 5 / 4 items |
| `publisher-rss/mint_markets.xml` | `https://www.livemint.com/rss/markets` | first 5 items |
| `publisher-rss/mc_latest.xml` | `https://www.moneycontrol.com/rss/latestnews.xml` | first 3 items: **stale**, last item dated 23-Apr-2024 |
| `blocked/bse_api_ComHeadernew_403.html` | `https://api.bseindia.com/BseIndiaAPI/api/ComHeadernew/w?quotetype=EQ&scripcode=500325&seriesid=` (Referer/Origin bseindia.com) | Akamai "Access Denied" (HTTP 403) |
| `blocked/nse_api_search_autocomplete_404.html` | `https://www.nseindia.in/api/search/autocomplete?q=reliance` | HTTP 404 "Resource not found" (the old endpoint is gone) |
| `blocked/yahoo_quoteSummary_429.txt` | `https://query2.finance.yahoo.com/v10/finance/quoteSummary/RELIANCE.NS?modules=financialData,recommendationTrend` | HTTP 429 body |
| `name-search/cases.json` | **derived** test expectations (query -> expected `.NS` symbol, what finds it) | from `nsetrader/data/equity_list.csv` and `mc-autosuggest/` |

Not saved on purpose: Screener.in, Tickertape, Trendlyne and Google Finance pages (their terms allow personal
viewing only and forbid copying or storing the content; the values seen are quoted in the research doc for
cross-checks) and NSE's `/api/NextApi/*` endpoints (not probed).

Terms of use: Moneycontrol (`https://www.moneycontrol.com/cdata/termsofuse.php` §4.4) and NSE
(`https://www.nseindia.in/nse-terms-of-use`) prohibit automated data collection; NSE's copyright page allows
downloading content for personal, non-commercial use. These small samples exist for offline parser tests
only, like the existing `tests/fixtures/data/` files.
