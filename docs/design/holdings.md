# Holdings: anonymous portfolios with a view on every stock (added 2026-12-03)

The owner asked (2026-12-03) to keep their holdings on the website so they do not have to research each stock
again: every holding shows its buying price, its current status and a view with a brief analysis, and choosing
a holding opens the full analysis. Anyone may look, but the person behind a portfolio stays anonymous. The
final goal is to be dynamic: prices refresh by themselves during the session, and holdings can be changed at
any time.

Decisions taken by the owner on 2026-12-03:

| question | decision |
| --- | --- |
| where the holdings are saved on Vercel | **Upstash Redis** (free tier: 256 MB, 500K commands a month), from Vercel's Marketplace |
| how holdings get in (phase 1) | **manual entry** and **CSV / XLSX upload** (any broker's holdings download), also pasted rows |
| who sees, who edits | **public link + secret edit key**: anyone can view; only the holder of the edit key can change or delete |

Later phases (§10) add a Zerodha Kite sync (the free Kite Connect Personal API, `GET /portfolio/holdings`) and a
Claude + Kite MCP route (`get_holdings`).

## 1. Honesty and privacy rules (non-negotiable)

- **Anonymous by construction.** A portfolio stores only: a random public id, an alias generated from that id
  ("Quiet Falcon"), the SHA-256 of its edit key, timestamps, and per holding the NSE symbol, whole-share
  quantity, average buying price in rupees and an optional buying date. No name, email, phone, broker client
  id, PAN, IP address, user agent or free text is ever stored. An uploaded file is read in memory and
  discarded; only those four columns leave the parser.
- **The edit key is a secret.** 32 random bytes (URL-safe), shown once when the portfolio is created, kept by
  the browser that created it (localStorage, per viewer, a convenience only) and in the edit link
  `#holdings/<id>/edit/<key>` (a URL fragment: browsers never send it to the server). The server receives it
  only in the `X-Edit-Key` header of a write, compares SHA-256 digests in constant time, and never logs it.
  A lost key cannot be recovered; the portfolio stays readable.
- **Descriptive, never advice.** The view on a holding describes the chart and the odds; it never says buy,
  sell, hold or "will". Odds come from `odds` (method V) only, as "about N%" with the horizon and the base
  rate. SMC, the technical label and the flags never change a probability; every SMC text carries
  `smc.EVIDENCE_NOTE`. Every answer carries the not-investment-advice disclaimer.
- **Prices are delayed.** "Live" means the free delayed feed (Moneycontrol, then the NSE bhavcopy), refreshed
  every 60 seconds during the session; the page says how old the prices are.

## 2. Data model

```json
{
  "id": "k7f2qxm4ta",                  // 10 chars, [a-z2-9] minus look-alikes, random (secrets)
  "alias": "Quiet Falcon",             // generated from the id, never chosen by a person
  "created_at": "2026-12-03T10:00:00+05:30",
  "updated_at": "2026-12-03T10:00:00+05:30",
  "version": 3,                        // +1 on every save; a PUT sends the version it edited (409 on mismatch)
  "holdings": [
    {"symbol": "RELIANCE.NS", "qty": 40, "avg_price": 1287.5, "buy_date": "2025-06-12"},
    {"symbol": "M&M.NS", "qty": 12, "avg_price": 2990.0, "buy_date": null}
  ]
}
```

Stored only, never sent: `edit_hash` (hex SHA-256 of the key). One row per symbol: lots of the same stock are
merged (quantity summed, average price weighted by quantity, the earliest buying date kept) and the answer
says so. Limits: 1-100 holdings, quantity 1 to 10,000,000 whole shares, average price ₹0.01 to ₹10,00,000
(rounded to paise; the cap also applies after lots are merged), buying date from 1990-01-01 to today. A symbol
must be a well-formed NSE symbol (`symbols.is_valid`); one outside the bundled equity list (an ETF such as
NIFTYBEES, an SME stock, a new listing) is kept, because its prices may still load. The import marks such rows
`review`, and the view shows "No prices" on a row whose bars fail.

## 3. Storage (`nsetrader/holdingsstore.py`)

```python
store = holdingsstore.get_store()      # chosen once per process, see below
store.status() -> {"backend": "upstash"|"file"|"memory"|"none", "ready": bool, "reason": str|None}
store.create(holdings) -> (portfolio, edit_key)            # raises StoreError / LimitError
store.get(pid) -> portfolio | None                         # public fields only
store.update(pid, edit_key, holdings, version) -> portfolio  # KeyError-> 403, VersionConflict -> 409
store.delete(pid, edit_key) -> True
store.verify(pid, edit_key) -> bool
store.list(limit=50) -> [{"id","alias","count","created_at","updated_at"}]   # newest change first
```

Backend choice, in order:

1. **Upstash** when `UPSTASH_REDIS_REST_URL` + `UPSTASH_REDIS_REST_TOKEN` are set, or the names Vercel's
   Upstash integration injects, `KV_REST_API_URL` + `KV_REST_API_TOKEN`. Plain HTTPS through
   `nsetrader.net.fetch` (CA bundle, never unverified), JSON command arrays posted to the REST URL
   (`["SET", key, value]`) or `/pipeline`. Keys: `nsh:pf:<id>` (the JSON document), `nsh:index` (a sorted
   set, score = updated epoch), `nsh:new:<YYYYMMDDHH>` (portfolios created that hour, expires after 2 h).
   The token is never logged or returned; errors are scrubbed of it.
2. **File** when not hosted (`python3 app/server.py` on the Mac): one JSON file per portfolio in
   `$NSETRADER_HOLDINGS_DIR` (default `trader/holdings/`, gitignored), written atomically.
3. **None** when hosted (`VERCEL`) without Upstash: lists are empty and writes answer 503 with
   "Holdings storage is not set up: connect Upstash Redis to the Vercel project (docs/design/holdings.md §9)".
   The instance's `/tmp` is never used for holdings: it vanishes between instances and would lose them.
4. **Memory** in mock mode (`--mock`) and tests, seeded from `app/mock/holdings_sample.json`.

Abuse limits on the public site (no person is tracked, so the limits are global): at most
`NSETRADER_HOLDINGS_MAX_NEW_PER_HOUR` (default 20) new portfolios an hour and `NSETRADER_HOLDINGS_MAX_TOTAL`
(default 2000) in all; 429 / 507-style 503 with the reason beyond them. A free Upstash database holds far more
than 2000 portfolios of 100 rows (about 8 KB each).

## 4. Import (`nsetrader/holdingsimport.py`)

Every broker's download is different, so the importer does not know brokers: it reads columns by meaning.

```python
holdingsimport.parse(filename, data: bytes | None = None, text: str | None = None, mapping=None) -> preview
```

- **Formats:** `.xlsx` (stdlib `zipfile` + `xml.etree`, every sheet tried in order), `.csv` / `.tsv` / `.txt`
  (delimiter sniffed among `,` `;` tab `|`; UTF-8 with or without BOM, then cp1252), and pasted text (rows
  copied from Excel or a broker's web page arrive tab-separated). Old `.xls`, `.pdf` (a CDSL / NSDL CAS) and
  `.ods` are refused with "save it as .xlsx or .csv". Limits: file 2 MB, uncompressed XLSX parts 20 MB in all
  (a zip bomb is refused), 5,000 rows, 80 columns.
- **Finding the table:** brokers put a preamble above the table (Zerodha Console: client id, name, dates, about
  20 rows). The header is the first row in the first 60 that names an instrument column (symbol, ISIN or
  name) and a quantity column. Matching is on normalized header text (lower case, punctuation and currency
  signs removed) against the synonym lists below; the first match in list order wins.
- **Column meanings and synonyms** (extended when a new broker file shows up; each list is ordered):

| meaning | header examples |
| --- | --- |
| symbol | Symbol, Trading symbol, Tradingsymbol, Instrument, Scrip, Stock symbol, NSE symbol, Ticker, Script |
| isin | ISIN, ISIN code, ISIN no |
| name | Stock name, Company name, Security name, Scrip name, Company, Name, Stock, Security |
| qty | Quantity, Qty, Total quantity, Net qty, Holding quantity, Quantity available + Quantity pledged (margin) + Quantity pledged (loan) (Zerodha Console: summed), Available quantity, Shares, No of shares, Balance |
| avg_price | Average price, Avg price, Avg cost, Average cost, Average buy price, Avg buy price, Buy avg, Buy price, Cost price, Purchase price, Avg rate, Rate |
| buy_value | Buy value, Invested value, Invested, Investment, Total cost, Cost value, Amount invested (avg = value / qty when there is no price column) |
| buy_date | Buy date, Purchase date, Trade date, Date of purchase |

- **The owner's doubt, answered: a file the rules do not understand.** The preview always returns the file's
  `headers` and the `columns` it chose. When a meaning is missing or wrong, the page shows one drop-down per
  meaning, filled with the file's headers; the person picks the right column and the file is parsed again
  with `mapping` (`{"qty": "Qty Held", "avg_price": "Avg. Rate"}`). Nothing is saved until the person
  confirms the preview.
- **Cleaning values:** numbers accept Indian grouping (`1,23,456.70`), `₹` / `Rs.` / `INR`, a trailing `%`,
  `(123)` as negative and `-` / blank as missing. Dates accept ISO, `dd-mm-yyyy`, `dd/mm/yyyy`, `dd-Mon-yyyy`
  and Excel serial numbers.
- **Resolving symbols to `.NS`**, in order: the symbol column (`NSE:` prefix and `-EQ` / `-BE` / `.NS` / `.BO`
  suffixes dropped, then `symbols.normalize`) when it is a known NSE equity; else the ISIN through the bundled
  equity list; else the company name through `search.resolve` (accepted when the best match scores at least
  0.9 and clearly beats the second; otherwise the row is `review` with up to 5 `candidates`). Numeric BSE codes,
  mutual funds (ISIN `INF...`), bonds, SGBs and unknown symbols are `skipped` with the reason ("not an NSE
  equity in the bundled list").
- **Rows:** a row without an instrument or with zero quantity, and total / summary rows ("Total", "Grand
  total"), are skipped silently (counted in `skipped_blank`). Duplicate symbols are merged as in §2.

Preview (no storage):

```json
{"ok": true, "format": "xlsx", "sheet": "Equity", "header_row": 23, "headers": ["Symbol", "ISIN", ...],
 "columns": {"symbol": "Symbol", "isin": "ISIN", "name": null, "qty": ["Quantity Available", "Quantity Pledged (Margin)"],
             "avg_price": "Average Price", "buy_value": null, "buy_date": null},
 "rows": [{"line": 24, "status": "ok|review|skipped", "symbol": "RELIANCE.NS", "name": "Reliance Industries Ltd.",
           "qty": 40, "avg_price": 1287.5, "buy_date": null, "reason": null, "candidates": [],
           "source": {"symbol": "RELIANCE", "isin": "INE002A01018", "name": null}}],
 "holdings": [{"symbol", "qty", "avg_price", "buy_date"}],      // the ok rows, merged: what a save would store
 "counts": {"rows": 12, "ok": 10, "review": 1, "skipped": 1, "skipped_blank": 3, "merged": 0},
 "warnings": ["..."], "privacy": "Only the symbol, ISIN or name, quantity, average price and buying date were read. The file was not stored."}
```

`ok: false` with `error` and `headers` (when any were found) for a file with no table the rules can read.

## 5. The view (`nsetrader/holdings.py`)

```python
holdings.view(portfolio, *, now=None, providers=None, budget_s=60) -> view
```

Daily bars for every holding through `data.get_many(symbols, "1d", 730)` (the picker's and the analysis's two
years, so the caches are shared) and NIFTY 50 for relative strength. Per holding, from the same functions the
Analyze tab uses: `analyze.price_block` (last, previous close, change, 52-week range), `smc.multi_timeframe`
on the daily bars only (no intraday fetch), `analyze.technical` (score, label, trend, RSI, levels, summary) and
`odds.odds` (method V: touch up / down 5% and 10% within 1 month, with the base rate). All of it is fast once
the bars are in (about 20 ms a stock), so a 100-stock portfolio costs only the bar downloads (cached per
instance).

```json
{
  "ok": true, "kind": "holdings-view", "generated_at": "...", "as_of": "...", "market": {"state": "open", ...},
  "live": true, "refresh_s": 60,
  "summary": {"invested": 0, "value": 0, "pnl": 0, "pnl_pct": 0, "day_pnl": 0, "day_pnl_pct": 0,
              "count": 9, "priced": 9, "gainers": 6, "losers": 3,
              "sectors": [{"sector": "Financial Services", "weight_pct": 34.1, "count": 3}],
              "largest": {"symbol": "HDFCBANK.NS", "weight_pct": 22.4}},
  "rows": [{
    "symbol": "RELIANCE.NS", "name": "Reliance Industries Ltd.", "sector": "Oil Gas & Consumable Fuels",
    "qty": 40, "avg_price": 1287.5, "buy_date": "2025-06-12", "held_days": 539,
    "price": { "...": "analyze.price_block" },
    "invested": 51500.0, "value": 54040.0, "pnl": 2540.0, "pnl_pct": 4.93, "day_change_pct": -1.92,
    "day_pnl": -1060.0, "weight_pct": 12.1,
    "view": {"label": "Bullish|Neutral|Bearish", "score": 62, "trend": "up|down|sideways",
             "brief": "Uptrend: above its 50- and 200-day averages, RSI 58. 16% below its 52-week high. Nearest support ₹1,320 (2.3% below).",
             "smc": {"bias": "bullish", "summary": "... " + EVIDENCE_NOTE},
             "levels": {"support": 1320.0, "resistance": 1371.1},
             "odds": {"horizon": "1 month", "up_5": 0.41, "up_10": 0.18, "down_5": 0.38, "down_10": 0.14,
                      "text": "About 14% chance of touching -10% (₹1,215.90) within 1 month; a typical NIFTY 50 stock: about 12%.",
                      "base_rate": {"down_10": 0.12, "label": "a typical NIFTY 50 stock"}},
             "flags": [{"tone": "warn|info|good", "text": "Below its 200-day average"}]},
    "analyze_url": "#analyze/RELIANCE.NS", "error": null
  }],
  "notes": ["..."], "warnings": ["..."], "disclaimer": "..."
}
```

Two horizons per holding (owner's choice, 2026-12-03): **1 month** is the reading above (`view`: label, brief,
flags, the 1-month odds) and **1 year** is descriptive only (`row.year`, `holdings.year_view`), because the odds
tables reach 63 sessions and no yearly chance exists: label (Long-term uptrend: above a rising 200-day average;
Long-term downtrend: below a falling one; Mixed; Not enough history), `return_pct` over the last 252 sessions (or
since the first bar) against NIFTY 50's `index_return_pct`, `max_drawdown_pct`, annualised `volatility_pct` against
NIFTY 50's, `brief` and `note` ("not a forecast"). The brokers' published targets come from a separate, slower call,
`GET /api/holdings/<id>/targets` (`holdings.targets`): the structured sites only (`analysts.analysts(...,
headlines=False, use_gemini=False)`: Trendlyne, StockAnalysis, Tickertape; no Google News, no Gemini, so a portfolio
never spends the Gemini hourly cap), per stock `{n, median, low, high, upside_pct, counted, sources, text}`, cached
6 hours per portfolio version. The page shows them under "1 year" when they arrive.

### Levels and long term (added 2026-12-04)

The owner asked (2026-12-04) for each holding to say what target price to look for, in how many days or months, or
whether it is a stock to keep for years, with the reasons. The owner chose (same day) to keep §1: the answer is
descriptive, never "hold", "sell" or "will". It is a folded block under the two horizons, "Levels and long term".

- **Price levels by time frame** (`row.outlook`, `holdings.outlook`, part of every view, from the daily bars only):
  for 1 week, 1 month and 3 months, the move half of similar past cases touched (`up_50_pct` / `_price`, from
  `odds.upside_at_confidence(atr, h, 50)`), the one one in five reached (`up_20`), and the dip half of them saw
  along the way (`down_50`, `odds.downside_at_confidence`). Reasons: the daily range (ATR 14) the levels scale
  with, and where the nearest resistance sits against them. A holding below its buying price gets
  `back_to_cost` (`holdings.reach`): how often similar cases touched the buying price within 1 week, 2 weeks,
  1 month and 3 months (`odds.probability("touch_up", ...)`, with `odds.base_rate` beside it) and the first time
  frame in which half of them did, or "beyond the 3 months the odds cover". The note carries the 3-month
  survivorship warning.
- **How soon the brokers' median target was reached** (`targets[sym].reach`, the slower call): the same `reach`
  for the median target, with "Brokers usually set targets 12 months ahead"; a median at or below the price says
  so.
- **The long-term record, years** (`long_term[sym]`, `holdings.long_term`, the slower call, which now also reads
  `fundamentals.fundamentals(sym, price=last)`, timeout 30 s, per stock, alongside the analyst sites; budget
  90 s): six counted measures, fixed in code: the fundamental score (>= 60 favourable, < 45 unfavourable), the
  long-term trend (above a rising / below a falling 200-day average), the 1-year and 2-year returns against
  NIFTY 50 over the same sessions (5 points either way), the biggest fall in the year (30% or more
  unfavourable) and volatility against NIFTY 50's (1.75 times or more unfavourable); anything in between counts
  as neither. Label: **Strong record** (at least 3 favourable, 2 more favourable than unfavourable, fundamentals
  not unfavourable), **Weak record** (2 more unfavourable than favourable), **Mixed record**, or **Not enough
  data** (under 3 measures). The strongest and weakest fundamental pillars and the analysts' count are listed
  as reasons but never counted (analysts never vote, docs/design/analysts.md). Note: describes filings and the
  past one to two years, not a forecast and not a recommendation to keep or to sell.
- Mock mode (`--mock`) and `targets(read_sites=False)` read no site and no filing: no brokers' targets, and the
  long-term record from the prices alone.
- Since 2026-12-04 the code lives in `nsetrader/outlook.py` (`levels`, `reach`, `target_reach`, `long_term`,
  `year_view`), shared with the Analyze tab (DESIGN §10.11); `holdings` keeps the old names (`outlook`, `reach`,
  `long_term`, `year_view`). The page draws it with `app/static/outlook.js` (`window.NSEOutlook`), as the Analyze
  card does.

Short and unadjusted histories (found on the first real portfolio, 2026-12-03):
- A recent listing (Vedanta's demerged VAML, VEDPOWER, VISL, VOGL from 15-Jun-2026) has no 200-day average: the
  brief says "too little history for a 200-day average", and a range shorter than a year reads "high since
  15 Jun 2026" instead of "52-week high" (`price.range_since`).
- A provider history not adjusted for a corporate action (VEDL on 29-Apr-2026: -61% close to close) would make the
  52-week range, the averages and the odds describe the old company. A session whose close is below 0.55x or above
  1.8x the previous close (beyond NSE's price bands for almost every stock) cuts the history: the reading uses the
  sessions after it, `view.data_note` says so, and the flag "History cut at a corporate action" shows. Since the
  same day the data layer back-adjusts confirmed demergers for every tab (`data.corporate_adjust`, DESIGN §4.4), so
  this cut is a safety net for a gap NSE's file cannot confirm.
- One holding whose reading fails keeps its row (quantity, price, P&L) with the label "Not available" and the reason;
  it never fails the page.

Flags are descriptive and fixed in code: more than 25% of the portfolio; down 20% or more on the buying
price; below the 200-day average; within 3% of the 52-week high / low; a new 52-week high or low today;
RSI above 75 or below 25. A holding whose bars fail keeps its row with `error` and no price; the summary
counts `priced` and its totals cover the priced rows only (said in `notes`).

Live refresh: the server caches a portfolio's view for 60 seconds during the session (`open` / `pre_open`)
and 15 minutes otherwise; the page re-asks every `refresh_s` while it is visible and the market is open.

## 6. HTTP API (`app/server.py`)

| method | path | body / headers | answer |
| --- | --- | --- | --- |
| GET | `/api/holdings` | `limit` 1-100 (default 50) | `{"storage": status, "portfolios": [list rows], "limits": {...}, "note", "disclaimer"}` |
| POST | `/api/holdings` | JSON `{"holdings": [...]}` | 201 `{"portfolio", "edit_key", "edit_path": "#holdings/<id>/edit/<key>", "merged": n, "note"}` |
| GET | `/api/holdings/<id>` | `view=0` skips the prices | `{"portfolio", "view": §5 or null, "cached": bool}`; 404 unknown id |
| PUT | `/api/holdings/<id>` | `X-Edit-Key`; JSON `{"holdings", "version"}` | `{"portfolio", "merged"}`; 403 wrong key, 409 version changed |
| DELETE | `/api/holdings/<id>` | `X-Edit-Key` | `{"deleted": true}` |
| POST | `/api/holdings/<id>/verify` | `X-Edit-Key` | `{"ok": bool}` (the page checks a pasted key) |
| GET | `/api/holdings/<id>/targets` | | `{"targets": {symbol: {..., "reach"}}, "long_term": {symbol: {...}}, "note", "long_note", "notes", "seconds", "cached"}` (brokers' targets and the long-term record; mock mode: no targets, the price-only record) |
| POST | `/api/holdings/import` | JSON `{"filename", "content_b64"}` or `{"text"}`, optional `mapping` | the §4 preview (nothing stored); body up to 3 MB on this path only |

Same CSRF / Origin, 415 / 411 / 413 and keep-alive rules as every other write. 400 errors carry `field`
(`holdings`, `holdings[3].qty`, `version`, `filename`, `content_b64`, `text`, `mapping`, `id`). 503 when the
store is not set up, with `storage`. Ids are validated (`^[a-z2-9]{10}$`) before any lookup.

## 7. UI: the "Holdings" tab (`app/static/holdings.js`)

Routes: `#holdings` (the public list and "New portfolio"), `#holdings/<id>` (one portfolio, read-only),
`#holdings/<id>/edit/<key>` (the same page with editing; the key is moved to localStorage and the URL is
rewritten to `#holdings/<id>` so it does not linger in the address bar or history).

- **List:** "Your portfolios" (the ones this browser holds a key for) first, then "Public portfolios" (alias,
  holdings count, updated). A note says portfolios are anonymous and public.
- **New / edit:** two ways in, side by side: a manual table (symbol typeahead from `/api/search`, quantity,
  average price, optional date; add / remove rows) and "Upload or paste your broker's holdings file"
  (`.xlsx`, `.csv`, or pasted rows) with a list of where each broker keeps the download. The upload shows the
  §4 preview: chosen columns with drop-downs to fix them, rows with ok / review / skipped chips, a candidate
  picker on review rows, and "Use these N holdings", which fills the manual table. "Save" creates the portfolio
  and shows the edit link once, with Copy and a warning that it cannot be recovered.
- **Portfolio page:** header (alias, holdings count, updated, delayed-price age, market state, auto-refresh
  status); summary tiles (invested, current value, P&L ₹ and %, today's P&L), a sector allocation bar; the
  holdings table: symbol and name, qty, avg buy, last price with today's change, P&L ₹ and %, weight, the view
  chip (Bullish / Neutral / Bearish) with the brief line and flags. Choosing a row opens the full analysis
  (`#analyze/<SYMBOL>`) with a "Your holding" strip on top (qty, avg buy, P&L at the current price) and a link
  back to the portfolio. Phones get cards instead of a table. Green / red only for gains / losses.
- Same design system, both themes, 360 px with no horizontal scroll, keyboard reachable, `aria-live` for
  refreshes, every API value inserted as text.

## 8. Tests (offline)

`tests/test_holdingsimport.py` (Zerodha Console XLSX with its preamble and pledge columns built in the test,
Kite web CSV, Groww XLSX, Upstox CSV, a name-only file, an ISIN-only file, pasted TSV, mapping override, totals
rows, BSE codes and mutual funds skipped, merging, zip-bomb and size limits), `tests/test_holdingsstore.py`
(file and memory stores, an Upstash store over a fake `net.fetch`, edit-key checks, version conflicts, the
hourly and total caps, nothing personal in a stored document), `tests/test_holdings.py` (the view on
`tests/fixtures/market`: totals, weights, flags, odds wording, no "will"; the levels by time frame, the way back to
the buying price, the long-term labels, analysts never counted), `tests/test_holdings_server.py`
(the endpoints, CSRF, 403 / 404 / 409 / 413 / 503).

## 9. Setting up storage on Vercel (once)

1. Vercel dashboard → the project → **Storage** → **Create** → **Upstash for Redis** (Marketplace), free plan,
   region Mumbai (`ap-south-1`) next to the `bom1` function → connect it to the project (all environments).
2. Vercel adds `KV_REST_API_URL` and `KV_REST_API_TOKEN` (also `KV_REST_API_READ_ONLY_TOKEN`, `KV_URL`,
   `REDIS_URL`, unused). An Upstash database made on upstash.com instead gives `UPSTASH_REDIS_REST_URL` and
   `UPSTASH_REDIS_REST_TOKEN`: either pair works.
3. Redeploy. `GET /api/holdings` then answers `"storage": {"backend": "upstash", "ready": true}`.

Locally nothing is needed: portfolios are files in `trader/holdings/`. To use the hosted database from the Mac,
put the two variables in `.env`.

## 10. Later phases (not built yet)

- **Phase 2, Zerodha sync.** A "Sync from Zerodha" button: Kite Connect Personal (free; orders and portfolio,
  no market data) OAuth login → `request_token` → `POST /session/token` (checksum SHA-256 of api_key +
  request_token + api_secret) → `GET /portfolio/holdings` (tradingsymbol, isin, quantity + t1_quantity,
  average_price) → the same validation and merge as an import, then discard the access token. Needs the owner's
  Kite Connect app (`KITE_API_KEY`, `KITE_API_SECRET`, redirect `https://<site>/api/holdings/kite/callback`).
  The access token expires each morning, so a sync is a button, not a background job.
- **Phase 2, Claude route.** A `trader-holdings` skill: "sync my holdings" calls Kite MCP `get_holdings`
  (no keys) and saves through the same API with the stored edit key.
- **Phase 3.** Value history (one snapshot a day in Redis), lots with holding periods (STCG / LTCG), dividends
  and results dates per holding (`data.corporate_events`), alerts on holdings (trader-alerts), more broker
  APIs (Upstox, Dhan, FYERS, Angel SmartAPI are free).

## 11. US portfolios (added 2026-12-04)

The owner asked (2026-12-04) for a way to keep US stocks in Holdings, with the same readings. The owner chose a
**separate US portfolio** (its own list entries and page, dollars only) over a `market` field on the NSE holdings,
and **separate totals**: a US portfolio's dollars are never added to an Indian portfolio's rupees, so no exchange
rate is needed. The NSE data model, `holdingsstore.clean` and `holdingsimport` are unchanged.

- **Module:** `nsetrader/us/holdings.py` (US only, inside the isolated package). `clean()` validates tickers
  (`AAPL`, `BRK.B`; `brk-b` and `BRK/B` normalised; a `.NS` symbol is refused with "add it to an India portfolio"),
  whole shares, the average price in dollars ($0.01 to $1,000,000, Berkshire class A included) and the buying date on
  the New York calendar; lots merge as in §2. Storage reuses `holdingsstore`'s backends, ids, aliases, SHA-256 edit
  keys and caps under its own keys: Upstash `nsh:us:` (`NSETRADER_US_HOLDINGS_PREFIX`), files in
  `trader/holdings-us/` (`NSETRADER_US_HOLDINGS_DIR`), none when hosted without Upstash, memory in mock mode
  (`app/mock/us_holdings_sample.json`, the same demo edit key). Same privacy rules (§1).
- **View** (`view()`, the §5 shape, `kind: "us-holdings-view"`, `currency: "USD"`): prices from `us.prices` (Nasdaq,
  then CNBC; delayed daily closes), SPY for the index; per holding `us.analyze.price_block` and `technical` (the
  1-month label and brief), the 1-month odds of touching +/-5% and +/-10% from `us.odds.touch_table` (2,000 paths of
  the stock's own last two years, block bootstrap; SPY's share as the base rate), the 1-year view and the levels by
  time frame and the way back to the buying price from the same paths, worded by `outlookcore` ("half of the
  simulated paths", dollars, "the S&P 500"). Flags as §5, except "Held over 24 months (long-term for Indian tax on
  foreign shares)". Every view carries the US disclaimer, the LRS note and "not yet back-tested on US history".
- **Targets** (`targets()`): `us.analysts` with `headlines=False, use_gemini=False` (Nasdaq, Finviz, StockAnalysis,
  Zacks; never the Gemini hourly cap), the median target's reach on the same paths, and the long-term record from
  `us.fundamentals.for_cik` (the SEC score, counted from 50% coverage; label Strong >= 75 / Good >= 60 / Mixed >= 45 /
  Weak) and two years of prices against the S&P 500, with the six measures of §5 (`outlookcore.long_term`).
- **Shared rules:** `nsetrader/outlookcore.py` (market-neutral, imports only `nsetrader.indicators`, like `mapcore`)
  holds the year view, the long-term measures and labels, and the sentences; `nsetrader.outlook` (NSE, method V) and
  `us.holdings` (US engine) each bring their own probabilities, index and money.
- **API** (`app/server.py`, the §6 table under `/api/us-holdings`): list, create (`edit_path: "#holdings/us/<id>/edit/
  <key>"`), get, update, delete, verify, targets; no `/import` (404: "add US holdings by hand"). The server keeps
  each kind's caches apart.
- **UI:** "New US portfolio" beside "New portfolio"; routes `#holdings/us/new`, `#holdings/us/<id>`,
  `#holdings/us/<id>/edit/<key>`; the list shows both kinds, tagged "India · ₹" or "US · $"; a US page shows dollars,
  NYSE's state, the ticker typeahead (`/api/us-search`) and a note instead of the file upload; a holding opens
  `#analyze/us/<TICKER>`. Edit keys sit in the same localStorage map, US ids prefixed `us:`.
- **Fractional shares and ETFs (2026-12-04, owner's choice):** a US portfolio's quantity may be fractional, more than 0
  and at most 10,000,000, rounded to 8 decimals (0.14701415 VOO), as US platforms report it; values and P&L use it
  exactly, the page shows up to 8 decimals, and merged lots are rounded again to 8. Indian portfolios and every order
  stay whole shares. ETFs (VOO, QQQ) come from Nasdaq's ETF screener in US search (`etf: true`, sector "ETF"); their
  prices load as ETFs (Nasdaq's `assetclass=etf`, then CNBC), and their long-term record says "No fundamental score
  (an ETF: a fund files no company results to score)". Mock mode reads `app/mock/nasdaq/etf-screener.json`.
- **The median target's price** in the reach sentence is the median itself (it was rebuilt from the rounded percent:
  $99.97 for a $100.00 median), on NSE and US portfolios.
- **Not built yet:** uploading a US broker's file (the importer resolves NSE symbols; a US resolver is the next
  step), and the "Your holding" strip on the US analysis page.
- **Tests:** `tests/test_us_holdings.py` (validation, separate stores and keys, the view and levels on
  `tests/fixtures/us`, the SEC and analyst captures, no will / buy / sell / hold, `outlookcore` imports, the routes).

