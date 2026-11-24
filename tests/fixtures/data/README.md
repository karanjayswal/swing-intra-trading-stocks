# Raw provider samples (for the parser tests)

Small, unmodified answers from the real endpoints, captured on **2026-11-24 at about 01:37 IST** through
`nsetrader.net` (CA bundle `cacert.pem`), used by `tests/test_data.py` and `tests/test_market.py` with
the network mocked out.

| file | request |
| --- | --- |
| `mc_RELIANCE_5_20261119-23.json` | Moneycontrol stock history, RELIANCE, resolution 5, to 2026-11-23 16:00 IST, countback 228 |
| `mc_TCS_1_20261123.json` | TCS, resolution 1, to 2026-11-23 16:00, countback 372 (has the 15:31 closing bar and a negative volume) |
| `mc_RELIANCE_15_20261120-23.json` | RELIANCE, resolution 15, countback 52 |
| `mc_RELIANCE_1D_20260127-0206.json` | RELIANCE, resolution 1D, to 2026-02-06, countback 10 (has the Sunday 2026-02-01 Budget session) |
| `mc_RELIANCE_1D_latest_20261124.json` | RELIANCE, 1D, to 2026-11-24 01:00, countback 6 (ends 2026-11-20: the 23rd was not published yet) |
| `mc_KOTAKBANK_1D_202601.json`, `mc_KOTAKBANK_5_20260112-14.json` | KOTAKBANK around its 5:1 split (ex 2026-01-14): adjusted |
| `mc_NSX_1D_latest_20261124.json` | Moneycontrol index history `in;NSX` (NIFTY 50), 1D |
| `mc_wrong_symbol.json` | answer for an unknown code |
| `sec_bhavdata_full_{20,23}112026_sample.csv` | NSE bhavcopy, header plus 9 symbols' rows (rows unmodified) |
| `ind_close_all_23112026_sample.csv` | NSE daily index file, header plus Nifty 50 / Nifty Bank / Nifty 500 |
| `nse_holiday_master_CM_20261124.json` | `https://www.nseindia.com/api/holiday-master?type=trading`, the `CM` key only |
| `nse_event_calendar_TCS.json` | `/api/event-calendar?index=equities&symbol=TCS`, last 3 rows plus one **synthetic** future row (marked in `bm_desc`) |
| `yahoo_chart_RELIANCE_1d_synthetic.json` | **synthetic**, hand-written in Yahoo's v8 chart shape (Yahoo answered HTTP 429 from the capture network) |

Capture (Moneycontrol URL pattern; `from` is ignored by the API, `countback` bars end at `to`):

```
https://priceapi.moneycontrol.com/techCharts/indianMarket/{stock|index}/history?symbol=<code>&resolution=<1|5|15|1D>&from=<to-30d>&to=<epoch>&countback=<n>&currencyCode=INR
https://archives.nseindia.com/products/content/sec_bhavdata_full_DDMMYYYY.csv
https://archives.nseindia.com/content/indices/ind_close_all_DDMMYYYY.csv
```
