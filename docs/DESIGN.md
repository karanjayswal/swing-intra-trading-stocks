# Design contract

This is the shared contract for the NSE stock finder (`nsetrader/`, `app/`) and the `trader-*` skills
adapted to India. Modules are built in parallel by different people; anything another module depends
on is pinned here. If you must change a contract, change this file in the same edit and say why.
The detailed references for the 2026-12-01 additions live in `docs/design/`: [data-today.md](design/data-today.md)
(today's bars from free, keyless sources), [livecheck.md](design/livecheck.md) (the live check),
[holdings.md](design/holdings.md) (anonymous portfolios with a view on every holding, 2026-12-03),
[news.md](design/news.md) (one news source, Gemini sentiment, news picks), [us.md](design/us.md) (US stocks) and
[shorts-zones.md](design/shorts-zones.md) (intraday short sales and the zones on every pick, 2026-12-01) and
[strategies.md](design/strategies.md) (the researched swing strategies, the swing default since 2026-12-05) and
[orderflow.md](design/orderflow.md) (order flow: sectors and stocks being bought or sold, 2026-12-05);
the sections below carry their contract text.

## 1. What the product does

The user gives three things:

| input | meaning | example |
| --- | --- | --- |
| capital | rupees available for this trade | 1,00,000 |
| percentage | the **price move** they want from the stock (target profit %) | 3 |
| time period | `intraday`, or a swing horizon in trading sessions | `intraday`, `2d`, `1w`, `2w`, `1m`, `3m`, `Nd`, `Nw`, `Nm` |
| risk | the most they can lose on this trade if the stop is hit: **rupees** (`risk_amount`) or % of capital (`risk_pct`) | ₹30,000 |
| side | `long` (default), `short` (intraday short sales only; the % is the target FALL) or `both` (ranked together) | `long` |

Risk is a main input, entered in rupees by default ("I can take a risk of ₹30k") with a toggle to %.
If neither is given, the default is 1% of capital. Rupees win if both are given. Rupee inputs (capital
and risk) take paise and the usual Indian shorthand everywhere: `2500.50`, `30k`, `5L`, `2.5 lakh`,
`1cr` (the forms `picker.parse_money` accepts); nothing is ever silently reduced to its digits.

**How risk shapes the plan (non-negotiable):** the stop comes from the chart (structure / ATR), never
moved to fit the budget. The quantity is what changes: the largest whole-share quantity whose loss at
the stop, **including charges on both legs**, is at most the risk budget, and whose cost is at most the
capital. So the full capital is not always used; the result says which limit decided the size and by
how much, in plain words. If one share already risks more than the budget, that stock is skipped with
the reason. A budget above 10% of capital is allowed but warned about.

Every pick carries a complete **exit plan** (§6.1 `exit_plan`): the target exit, the stop exit, the
time exit (intraday: the session's flat-by, `market.flat_by(session date)`, which is 15:15, or 15:05 for
sessions 2026-08-03 to 2026-12-04; swing: the close of the last session of the period, if neither has hit), a
breakeven/trailing rule, and numbered plain-language steps the user can follow.

The app scans an NSE universe, runs technical analysis on each chart, and returns the **best stock**
plus up to 4 alternatives, each with: entry (and how to enter), stop loss, target (the user's %, and
the chart's own target for context), **duration** (how long it typically takes to reach the target,
with a calendar ETA), the probability of hitting the target before the stop within the period,
position size, rupee risk and reward net of Indian charges, the reasons, and warnings. It also says
when the requested % is unrealistic for the period and what is realistic. The best stock is always a
trade worth taking by the engine's rule (§5: a positive expected value and reward:risk of at least 1);
when no candidate passes, there is no best stock: the result says why in plain words and shows the
closest candidates, each marked as not recommended with its reason.

Long by default. Intraday (MIS) shorts only when asked (`side` short / both, added 2026-12-01,
[shorts-zones.md](design/shorts-zones.md)): NSE cash shares can be sold short only for the day, so a short is
sold first, its stop sits ABOVE the entry (from the chart), its target is the user's % BELOW, and it is bought back
by the flat-by; `side="short"` with a swing period is refused with the reason, `side="both"` with a swing period
runs long only and warns. Never swing shorts, never leverage, no F&O. Intraday trades use product MIS and are flat
by the session's flat-by (`market.flat_by(d)`: 15:15, or 15:05 for sessions 2026-08-03 to 2026-12-04, never later
than 15:15); swing trades use CNC (delivery). Every pick (long and short) also carries `zones`: the buy zone (a
short: the sell zone) from the entry to its "do not chase" limit, and the target zone from the user's target to the
chart's own target when that is further out, with a suggested partial exit; the stop stays one price.

## 2. Environment facts (verified 2026-11-24)

- Corporate TLS interception. Python's bundled OpenSSL does not trust the proxy CA; `./cacert.pem`
  (138 CA certs, no keys) does. curl trusts it through the macOS keychain.
- Yahoo `query1/query2.finance.yahoo.com/v8/finance/chart/RELIANCE.NS` returns **HTTP 429** from this
  network (rate-limited IP; not TLS). Since 2026-12-01 it is out of the default provider list (§4.4): used
  only when named.
- Moneycontrol `https://priceapi.moneycontrol.com/techCharts/indianMarket/stock/history?symbol=RELIANCE&resolution=5&from=<epoch>&to=<epoch>&countback=<n>&currencyCode=INR`
  works for `resolution` 1, 5, 15, 60, `1D`. TradingView UDF JSON: `{"s":"ok","t":[],"o":[],"h":[],"l":[],"c":[],"v":[]}`.
  Uses the bare NSE code (`M%26M` for M&M). **Verified 2026-11-24** (details in `nsetrader/data.py`):
  the answer is the last `countback` bars at or before `to` (`from` is effectively ignored); 1, 5, 15
  are stamped at the bar **start** (first bar 09:15); every session also has a bar stamped 15:30
  (1-minute: 15:31) that is the closing-auction print, not a continuous bar; resolution 60 is aligned
  to UTC hours (08:30, 09:30 ... IST), so `60m` is built from 15-minute bars from 09:15; `1D` is stamped
  00:00 UTC of the session date. Daily **and** intraday bars are **split/bonus adjusted** (HDFCBANK,
  BAJFINANCE, KOTAKBANK checked against the raw bhavcopy). Depth: 1-minute ~110 sessions, 5/15-minute one
  year, daily many years. The latest daily bar can lag by hours after the close (filled from the
  bhavcopy). Index endpoint `.../indianMarket/index/history?symbol=in%3BNSX` (NIFTY 50; `in;nbx` NIFTY
  BANK). Every NIFTY 500 name (all 501 list rows except the DUMMYHEG placeholder) answers under its
  own NSE code; about 1.5 s per request through the proxy.
  Verified 2026-12-01 (docs/design/data-today.md): the 1D series can have holes inside it, not only at the
  end (NIFTY 50 lacked 26, 27 and 30 Nov while having 1 Dec); its newest daily bar can be stamped 11:00 IST
  instead of 05:30. The 1-minute series carries closing-price bars after the session (stamped 15:31 and/or
  15:58/15:59) whose close equals the bhavcopy CLOSE; the first 1-minute open is not NSE's official open.
  Yahoo is out of the default list (429 here). NSE `chart-databyindex` now answers an empty `grapthData`;
  `quote-equity` is still 403.
- The Economic Times RSS section feeds (`economictimes.indiatimes.com/.../rssfeeds/<id>.cms`) and Google
  News RSS restricted to `site:economictimes.indiatimes.com` answer through the proxy (2026-12-01,
  docs/design/news.md §1); Gemini `generativelanguage.googleapis.com` is reachable (403 without a key).
  US prices: `api.nasdaq.com` and `ts-api.cnbc.com` answer; SEC `data.sec.gov` answers with a declared
  User-Agent (docs/design/us.md §6).
- NSE: `https://www.nseindia.com/api/holiday-master?type=trading` (key `CM` = cash market),
  `/api/marketStatus` work after priming cookies with `GET https://www.nseindia.com/` (that GET may
  return 403 but still sets the cookie) and sending `Referer: https://www.nseindia.com/`.
  `/api/historical/cm/equity` does not work (returns HTML). Verified 2026-11-24: `www.nseindia.com/api/*`
  answers **301 to `www.nseindia.in/api/*`** (urllib follows it); `/api/marketStatus`, `/api/holiday-master`,
  `/api/event-calendar`, `/api/corporate-board-meetings`, `/api/corporates-corporateActions`,
  `/api/allIndices` and `/api/master-quote` (the 218 stocks with derivatives) answered even without
  cookies; `/api/quote-equity` is 403 "Access Denied" even with cookies; `/api/historical/indicesHistory`
  returns HTML. `archives.nseindia.com/content/fo/fo_mktlots.csv` now redirects to a circular PDF.
  Daily index OHLC: `https://archives.nseindia.com/content/indices/ind_close_all_DDMMYYYY.csv`.
- NSE archives (no cookies): `https://archives.nseindia.com/content/indices/ind_nifty{50,100,200,500}list.csv`
  (`Company Name,Industry,Symbol,Series,ISIN Code`), `https://archives.nseindia.com/content/equities/EQUITY_L.csv`,
  daily bhavcopy `https://archives.nseindia.com/products/content/sec_bhavdata_full_DDMMYYYY.csv`
  (OHLC, volume, turnover, delivery %, unadjusted).
- No Node.js. JavaScript syntax check:
  `/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -e 'checkSyntax("app/static/app.js")'`.
  Screenshots: `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --disable-gpu --window-size=1440,1000 --virtual-time-budget=8000 --screenshot=/tmp/shot.png http://127.0.0.1:8765/`.
  That command cannot go below 500 px wide (Chrome clamps the window); for phone widths use
  `python3 app/screenshot.py out.png "<url>" 390 844` (DevTools protocol with device-metrics emulation;
  `SCHEME=light|dark` emulates `prefers-color-scheme`). Run the mock server with `--mock-delay 0` for
  `?demo=` pages. The current set is in `docs/screenshots/`.
- Never send the user's name, employer, machine name or paths to outside services.

## 3. Indian market rules (constants)

| rule | value |
| --- | --- |
| timezone | IST, `datetime.timezone(datetime.timedelta(hours=5, minutes=30), "IST")`; no DST |
| normal session | 09:15 to 15:30 |
| opening range | 09:15 to 09:30 (the 09:15, 09:20, 09:25 five-minute bars) |
| intraday entry window | 09:30 to 14:30 (configurable) |
| flat-by (every day trade) | **15:15** (configurable earlier, never later); **15:05 for session dates 2026-08-03 to 2026-12-04** (`CAS_START <= d < CAS_REVISED`, the first closing-auction rules; see that row); always read it from `market.flat_by(session_date)` (changed 2026-11-24: it was "every date before 2026-12-07", which wrongly gave 15:05 to pre-auction sessions such as the analogs of 2025) |
| pre-open (call auction) | 09:00 to 09:15: orders 09:00-09:10 (market orders only until 09:05, random close 09:08-09:10), matching 09:10-09:12 (since 2026-09-07) |
| closing auction (CAS) | applies to stocks with derivatives (the F&O list). **Until 2026-12-04** their continuous trading ends at **15:15** (auction 15:15-15:35) and brokers auto-square-off MIS from 15:05 (Groww) / 15:10 (Upstox, Angel One) / 15:12 (Zerodha), hence the 15:05 flat-by. **From 2026-12-07** every stock trades continuously to 15:30; auction 15:30-15:40; post-close 15:50-16:00. Daily close of a CAS stock = auction price. Details: `docs/research/india-rules.md` §3 |
| 5-minute session slots | 75 bars, starts 09:15 ... 15:25 (before 2026-12-07, a CAS stock's 15:15-15:25 bars are auction placeholders; drop them) |
| trading day | Monday to Friday, not in the NSE CM holiday list |
| holidays | `nsetrader/data/nse_holidays.json` (official 2026 list from NSE's API; 2024 and 2025 added from NSE's lists for those years, weekday holidays, checked against real daily bars) plus a refreshed copy in `.cache/` |
| years without an official list | trade on weekdays, and add the warning "NSE has not published the <year> holiday list yet" |
| Muhurat trading | a special evening session on Diwali; treated as closed for these strategies (noted in the UI); marked `"muhurat": true` (01-Nov-2024, 21-Oct-2025, 08-Nov-2026), so the data layer drops those bars |
| tick size | `nsetrader/data/tick_sizes.json` (see §4.2); default ₹0.05 if the file is missing. NSE fixes a stock's tick for the month from the previous month-end close, so the engine rounds with the larger of the price's tick and that close's tick (`market.tick_reference`, §4.2) |
| rounding (long) | entry trigger rounds **up** to the tick, stop rounds **down**, target rounds **down** |
| rounding (intraday short) | entry trigger / sell-stop and the sell LIMIT round **down**, the stop and its BUY limit round **up**, the target rounds **up** (closer to the entry) |
| short selling | intraday (MIS) only, bought back by the flat-by the same day; a short not covered goes to NSE's T+1 auction with a penalty; trade-for-trade series (BE, BZ) and ASM / GSM / ESM stocks cannot be shorted intraday (`symbols.series`, `docs/research/india-rules.md` §4.4-4.5) |
| product | intraday `MIS`, swing `CNC` |
| currency | INR; display with Indian grouping (`en-IN`) |

The official 2026 CM list (from NSE, fetched 2026-11-24): 15-Jan Municipal Corporation Election -
Maharashtra; 26-Jan Republic Day; 15-Feb Mahashivratri (Sun); 03-Mar Holi; 21-Mar Id-Ul-Fitr (Sat);
26-Mar Shri Ram Navami; 31-Mar Shri Mahavir Jayanti; 03-Apr Good Friday; 14-Apr Dr. Baba Saheb
Ambedkar Jayanti; 01-May Maharashtra Day; 28-May Bakri Id; 26-Jun Muharram; 15-Aug Independence Day
(Sat); 14-Sep Ganesh Chaturthi; 02-Oct Mahatma Gandhi Jayanti; 20-Oct Dussehra; 08-Nov Diwali Laxmi
Pujan (Sun, Muhurat); 10-Nov Diwali-Balipratipada; 24-Nov Prakash Gurpurb Sri Guru Nanak Dev;
25-Dec Christmas.

The bundled file also holds 2024 (17 weekday holidays, incl. 22-Jan special holiday, 20-May and 20-Nov
elections) and 2025 (14: 26-Feb, 14-Mar, 31-Mar, 10-Apr, 14-Apr, 18-Apr, 01-May, 15-Aug, 27-Aug, 02-Oct,
21-Oct Muhurat, 22-Oct, 05-Nov, 25-Dec), so the two-year lookback counts sessions right.

`nse_holidays.json` shape:

```json
{"source": "https://www.nseindia.com/api/holiday-master?type=trading (CM)", "fetched": "2026-11-24",
 "years": {"2026": [{"date": "2026-01-15", "name": "Municipal Corporation Election - Maharashtra"}, ...]}}
```

A year is "known" when it has a key in `years`.

## 4. Package layout and module APIs

```
nsetrader/              Python package, stdlib only
  __init__.py           __version__, PROJECT_ROOT
  __main__.py           -> cli.main()
  net.py                HTTPS, CA bundle, retries, rate limits, NSE cookie session, disk cache
  market.py             IST clock, NSE calendar, sessions, tick size
  symbols.py            .NS normalization, broker/provider codes, NIFTY universes
  data.py               Series, providers (moneycontrol, nse-bhavcopy; yahoo only when named), fallback, quotes, index
  indicators.py         pure indicator functions
  setups.py             setup detectors (swing + intraday), evaluated "as of bar i" with no look-ahead
  simulate.py           Monte Carlo first-passage, historical analogs, duration
  costs.py              Indian charges, position sizing
  picker.py             the engine: pick(...) -> result dict (§5, §6)
  cli.py                command line
  env.py                settings: os.environ first, then the gitignored .env (GEMINI_API_KEY, GEMINI_MODEL ...)
  livecheck.py          same-day re-check of a pick against the session's bars and quote (§5, docs/design/livecheck.md)
  newsfeed.py           The Economic Times: section RSS feeds, per-company site search, dedupe, seen-store
  gemini.py             Google Gemini headline sentiment and macro digest (key in a header, cache, cap, breaker)
  newspicks.py          world / India market news and news-based stock suggestions (§10.9)
  us/                   US stocks only (NYSE / Nasdaq, dollars, ET), isolated from every NSE module (§11)
  data/                 nse_holidays.json, nifty50/100/200/500.csv, equity_list.csv, fo_stocks.json,
                        tick_sizes.json, charges.json
app/
  server.py             stdlib ThreadingHTTPServer on 127.0.0.1:8765
  static/               index.html, styles.css, app.js, vendor/lightweight-charts.standalone.production.js (v4.2.3)
  mock/                 example API responses for --mock and UI tests
tests/                  unittest; fixtures in tests/fixtures/
.claude/skills/trader-* the skill pack, adapted to NSE, importing nsetrader (§8)
.cache/                 runtime cache (never committed)
trader/                 the skills' working files (never committed)
```

`PROJECT_ROOT` = the folder that holds `nsetrader/`. The skills find it as
`os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))` and insert it on `sys.path`.

### 4.1 net.py

```python
class NetError(Exception):         # .status (int|None), .url, .host
class RateLimited(NetError): ...   # HTTP 429
def ssl_context() -> ssl.SSLContext
    # cached; first existing of: $NSETRADER_CA_BUNDLE, $SSL_CERT_FILE, PROJECT_ROOT/cacert.pem;
    # else the default context; if that fails verification on macOS, export the keychain roots
    # (security find-certificate -a -p <System.keychain> <SystemRootCertificates.keychain>)
    # to .cache/ca-macos.pem and use that. Never CERT_NONE.
def fetch(url, *, headers=None, data=None, timeout=20, retries=2, session=None) -> bytes
    # browser-like User-Agent, gzip handled, exponential backoff on 5xx/timeouts,
    # RateLimited on 429 without retry storms, per-host minimum interval (thread-safe).
def fetch_json(url, **kw) -> object
class Session:                     # cookie jar + default headers
def nse_session() -> Session       # primed with https://www.nseindia.com/ cookies, Referer set; re-primes on 401/403
def cache_path(*parts) -> str      # under PROJECT_ROOT/.cache/ ($NSETRADER_CACHE overrides the root; tests use it)
def cached(key, max_age_s, producer, *, stale_on_error=False) -> bytes   # disk cache helper (max_age_s None = forever)
# also: ca_info() -> {"path", "source"}, write_atomic(path, data), set_min_interval(host, s), NSE_API
```

After an HTTP 429 the host cools down (Retry-After, else 30 s, at most 15 min): calls in that window
raise `RateLimited` without a request, also for threads already queued for the host.

### 4.2 market.py

```python
IST; OPEN = time(9,15); CLOSE = time(15,30); ORB_END = time(9,30)
ENTRY_START = time(9,30); ENTRY_END = time(14,30); FLAT_BY = time(15,15)
def flat_by(d) -> time             # time(15,5) if CAS_START (2026-08-03) <= d < CAS_REVISED (2026-12-07) (CAS stocks
                                   # stopped at 15:15 then), else FLAT_BY; session_status()["flat_by"] and every
                                   # "flat by 15:15" in this file mean flat_by(session date)
def now_ist() -> datetime          # honours $NSETRADER_NOW ("YYYY-MM-DD HH:MM", IST) for tests and demos
def to_ist(epoch_s) -> datetime
def holidays(year=None) -> dict[date, str]
def refresh_holidays() -> dict     # fetch NSE API, write .cache/nse_holidays.json, return summary
def known_years() -> set[int]
def holiday_name(d) -> str | None
def is_trading_day(d) -> bool
def next_trading_day(d, n=1) -> date      # strictly after d
def prev_trading_day(d, n=1) -> date      # strictly before d
def add_trading_days(d, n) -> date        # d itself counts as day 0 if it is a trading day
def trading_days_between(a, b) -> int     # count of trading days in (a, b]
def session_slots(interval_min=5) -> list[time]
def session_status(now=None) -> dict
    # {"now": iso, "date": "YYYY-MM-DD", "state": "pre_open"|"open"|"closed"|"holiday"|"weekend",
    #  "holiday_name": str|None, "open": "09:15", "close": "15:30", "flat_by": "15:15",
    #  "entry_window": ["09:30","14:30"], "in_entry_window": bool, "minutes_to_flat_by": int|None,
    #  "next_open": iso, "next_session_date": "YYYY-MM-DD", "holidays_known_through": "YYYY-12-31",
    #  "warnings": [..]}
def tick_size(price, ref_close=None) -> float
def round_to_tick(price, mode="nearest"|"up"|"down", tick=None, ref_close=None) -> float   # Decimal, no float drift
    # ref_close = the stock's close on the last trading day of the previous month (NSE fixes the month's tick
    # from it): the tick is then the LARGER of tick(price) and tick(ref_close), always valid because the ticks
    # nest. `with tick_reference(close):` sets ref_close for every call in that thread (the picker wraps each
    # stock's setups and plan); month_end_close(series, d) -> float|None finds it in a daily Series.
    # Without a reference the tick comes from the price alone.
# also: CAS_START = date(2026,8,3), CAS_REVISED = date(2026,12,7), CAS_CUTOFF = time(15,15),
#   continuous_end(d, fo=True) -> time (15:15 for a stock with derivatives in [CAS_START, CAS_REVISED), else 15:30),
#   last_completed_session(now=None) -> date, trading_days(a, b) -> list[date] ([a, b]), is_muhurat(d),
#   holiday_warning(year) -> str|None, format_inr(x, decimals=2) -> "₹1,23,456.70", format_indian(x, decimals)
```

Windows are half-open: open for 09:15 <= t < 15:30, entries for 09:30 <= t < 14:30 (so at 14:30 the
window is shut). `session_status()` also returns `"last_session_date"` (the last session that has
closed) and `"timezone"`. `add_trading_days(d, n)` on a non-trading `d`: n >= 1 is the n-th trading
day after d, n == 0 rolls forward to the next trading day; negative n counts back.

`tick_sizes.json` shape (owned by the research step; the loader must accept it):

```json
{"as_of": "YYYY-MM-DD", "source": "<circular/url>", "default": 0.05,
 "bands": [{"max_price": 250, "tick": 0.01}, {"max_price": null, "tick": 0.05}], "notes": "..."}
```

`bands` are checked in order; `max_price` is exclusive; `null` means no upper bound. An empty `bands`
list means use `default` for every price. Example of the monthly rule: CARBORUNIV closed ₹1,030.30 on
30-Oct-2026, so in November it ticks at ₹0.10 even at ₹977 (`round_to_tick(957.57, "down",
ref_close=1030.3)` = 957.50, not 957.55). The skills that build orders use the same reference (§8, done
2026-11-24): trader-pick's `plan.json` carries `tick_ref_close`, trader-budget rounds every order price inside
`market.tick_reference(tick_ref_close)` and copies it into the order's `plan`, and trader-risk checks each
order's prices against it (a plan without it falls back to the price's own tick).

### 4.3 symbols.py

```python
NSE_RE = r"^[A-Z0-9&\-]{1,20}\.NS$"
def normalize(sym) -> str          # " reliance " -> "RELIANCE.NS"; keeps ".NS"; rejects ".BO"/other suffixes with ValueError
def nse_code(sym) -> str           # "M&M.NS" -> "M&M"
def universe(name="nifty200", refresh=False) -> list[dict]
    # names: nifty50, nifty100, nifty200, nifty500, all (EQUITY_L, series EQ)
    # dict: {"symbol": "TCS.NS", "name": ..., "industry": ..., "isin": ...}
    # bundled CSVs in nsetrader/data/, refresh from NSE archives into .cache/
def info(sym) -> dict | None       # name/industry lookup from the bundled lists (+ "indices": ["nifty50", ...])
def url_code(sym) -> str           # "M&M.NS" -> "M%26M" (query strings)
def provider_code(sym, provider) -> str   # PROVIDER_CODES overrides; none needed on 2026-11-24
def fo_list(refresh=False) -> frozenset[str]   # NSE codes with stock derivatives ("CAS stocks"): bundled
    # nsetrader/data/fo_stocks.json (218 from /api/master-quote, 2026-11-24), refresh into .cache/
def is_fo(sym) -> bool
```

`universe()` leaves out NSE's placeholder rows (`DUMMY...` symbols / `DUM...` ISINs, e.g. "Dummy HEG
Ltd." in the NIFTY 500 list), so `nifty500` has 500 names.

### 4.4 data.py

Demergers (2026-12-03): Moneycontrol adjusts splits and bonuses but not every demerger (VEDL, ABFRL, RAYMOND kept
their old prices). `get_series` back-adjusts a confirmed gap (`data.corporate_adjust`: a session close beyond
0.55x / 1.8x the previous one that NSE's bhavcopy confirms as an ex-date whose open is that far from PREV_CLOSE;
earlier prices x open / PREV_CLOSE, volumes unchanged, noted in `notes`) and drops zero-price placeholder bars
(`data.drop_nonpositive`), for daily and intraday bars from the network providers (never fixtures). The heat map
re-reads a tile that looks cut (a fall of 40% or more over the period, or 45% below its 52-week high) from these
bars when they name a corporate action (docs/design/heatmap.md).

```python
@dataclass
class Series:
    symbol: str            # "RELIANCE.NS"
    interval: str          # "1d" | "60m" | "15m" | "5m" | "1m"
    provider: str          # "yahoo" | "moneycontrol" | "nse-bhavcopy" | "fixture"
    t: list[int]           # bar START, epoch seconds UTC. Daily bars: 09:15 IST of the session date.
    o: list[float]; h: list[float]; l: list[float]; c: list[float]; v: list[int]
    adjusted: bool         # split/bonus adjusted
    fetched_at: int
    last_bar_complete: bool
    notes: list[str] = []  # added: what the data layer did (fallbacks, patched sessions, dropped bars)
    # helpers: __len__, date(i) -> date (IST), ist(i) -> datetime, session(d) -> Series,
    # sessions() -> list[date], tail(n) -> Series, to_dict()/from_dict() (JSON round trip)
    # also: upto(i) (bars 0..i), slice(a, b), bar_end(i) -> epoch, bars() -> [{"t","o","h","l","c","v"}]
def get_series(symbol, interval, lookback_days, *, providers=None, use_cache=True) -> Series
    # provider order: $NSETRADER_PROVIDERS (default "moneycontrol"; Yahoo only when named); daily may
    # fall back to nse-bhavcopy. After a 429 a provider is skipped for 15 minutes (shared circuit breaker).
    # Only bars inside 09:15-15:30 IST on trading days are kept for intraday intervals.
    # Raises DataError (subclass of Exception) naming every provider tried and why.
def get_many(symbols, interval, lookback_days, *, workers=6, progress=None, providers=None, use_cache=True)
    -> dict[str, Series | Exception]
    # progress(done, total, symbol) is called from worker threads; keys are normalized symbols, input order
def quote(symbol) -> dict          # {"symbol","price","prev_close","change_pct","time": iso,"provider","delayed": True}
                                   # (+ "notes" when a provider was skipped); after the close: the official close
def index_series(name="NIFTY 50", interval="1d", lookback_days=400, *, providers=None, use_cache=True) -> Series | None
    # Series.symbol is the index name ("NIFTY 50"); Moneycontrol, then NSE ind_close_all files (daily)
def resample(series, interval) -> Series   # intraday -> coarser, buckets from 09:15 (60m: 09:15 ... 15:15); "1d"
def write_fixture(series, out_dir, gz=True) -> path; read_fixture(path) -> Series; fixture_filename(symbol, interval)
def latest_bhavcopy(d=None) -> dict[str, dict]   # NSE code -> {open,high,low,close,prev_close,volume,turnover_lakhs,deliv_pct,date}
def corporate_events(symbol) -> list[dict]       # best effort: upcoming results/board meetings from NSE; [] on failure
def provider_health() -> dict      # {"yahoo": "ok"|"rate_limited"|"error"|"unknown", ...}
                                   # keys: yahoo, moneycontrol, nse-bhavcopy, nse (+ fixture when set)
```

Data-layer rules (pinned after verification on 2026-11-24; full notes in `nsetrader/data.py`):

- **As of now.** Every provider reads `market.now_ist()` (so `$NSETRADER_NOW` pins it): no bar that
  starts after now is returned, and `last_bar_complete` is False while the last bar is forming (daily
  bars end 15:30). Lookback counts calendar days back from today; for fixtures, from the last bar.
- **Closing auction.** For a stock in `symbols.fo_list()` (and NIFTY 50 / NIFTY BANK), intraday bars
  that start at or after 15:15 on sessions 2026-08-03 ... 2026-12-04 are auction placeholders and are
  dropped (72 five-minute bars, 09:15 ... 15:10). For other symbols those bars go only when all of them
  are flat at one price. The bar stamped 15:30 is the auction print and is outside the session window.
- **Special sessions.** Daily bars on non-trading days (the Union Budget sessions Sat 2025-02-01 and
  Sun 2026-02-01, Muhurat Sun 2026-11-08) are dropped and noted; their move shows up as a gap.
- **Latest session.** When Moneycontrol's daily series stops before `market.last_completed_session()`,
  up to 3 sessions are appended from the NSE bhavcopy (or `ind_close_all` for an index) if the
  bhavcopy's previous close matches; otherwise it is left out and noted.
- **Provider order.** When `$NSETRADER_FIXTURES` is set and `$NSETRADER_PROVIDERS` is not, the default
  list is `fixture` alone (no network). `nse-bhavcopy` is appended for daily bars only when the list
  came from the environment/default; an explicit `providers=` list is used as given.
- **Breaker state** is shared by threads and kept in `.cache/provider_state.json` for later processes.
- **Today's daily bar** (2026-12-01, docs/design/data-today.md). When the daily series lacks today (trading
  day, now >= 09:15, the series ends on the previous session), it is built from today's 1-minute bars:
  forming during the session (`last_bar_complete` False, "still forming, as of HH:MM IST"), and after the
  close with the official closing price from the closing-price bar (then complete); before that bar exists it
  stays incomplete. Volume is continuous trading only (a CAS stock's auction is left out). Noted every time.
- **Interior gaps.** Sessions missing inside the last 30 days (up to 5) are filled from the bhavcopy /
  `ind_close_all` when the previous close matches, and noted.
- **Freshness.** A daily series whose last bar is forming or missing is refreshed every 5 minutes in market
  hours; an incomplete bar stays incomplete in the cache. An intraday copy stored after the close whose latest
  session stopped early or is missing is re-checked every 30 minutes (`GAP_RECHECK_S`), not kept to the next open.
- **Provider gaps** (2026-12-04: Moneycontrol's bars for 20 of the NIFTY 50, GAIL among them, stopped at 13:05,
  13:45 or 14:30 while NSE's daily file shows a full session). `session_gaps(series, now, since=, limit=3)` lists,
  in plain words, a closed session whose last bar ENDS 30 minutes or more before the close (so a 60-minute 14:15
  bar, a closing-auction session's last, is not one) and, during the session, a feed 20 minutes or more behind
  (or no bars today 20 minutes after the open). Nothing is filled in: no free source has intraday bars (NSE's
  API is blocked, its archives are daily). `/api/chart` returns them as `gaps`, the charts show them above the
  candles, and the analysis adds a warning for the latest session; the price and the odds use the daily bar.
- **No broker token, no key.** Every source is free and keyless (Moneycontrol, NSE archives); an INDstocks
  integration was tried and removed on 2026-12-01. `provider_health()` keeps the `yahoo` key (it reads
  `unknown` unless Yahoo is named); `/api/status` and `providers --check` say "not used by default".

### 4.5 indicators.py

Pure functions on lists of floats, returning a list the same length with `None` during warm-up:
`sma, ema, rsi (Wilder, 14), macd (12,26,9) -> (line, signal, hist), atr (Wilder, 14),
bollinger (20, 2) -> (mid, upper, lower, bandwidth), adx (14) -> (adx, plus_di, minus_di),
supertrend (10, 3) -> (line, direction), vwap (resets each session; needs t), obv,
rolling_max, rolling_min, relative_volume, swing_highs/lows (left, right), donchian`.

Pinned conventions (added with the implementation; the module docstring has the details):
- Every value is causal: `f(x[:i+1])[i] == f(x)[i]` exactly. Leading `None` inputs are skipped
  (chained indicators); a `None` in the middle restarts the warm-up.
- EMA and Wilder smoothing are seeded with the SMA of the first n values. RSI first value at index n;
  ATR (TR[0] = h - l) at n-1; ADX's +DI/-DI at n and ADX at 2n-1; MACD line at 25, signal at 33.
- Bollinger uses the population standard deviation; `bandwidth` is `(upper - lower) / mid * 100` (%).
- `supertrend` follows TradingView (`ta.supertrend`); direction is `+1` up / `-1` down, the first defined
  bar starts down. `supertrend(..., bands=True)` also returns `(final_upper, final_lower)`.
- `swing_highs/lows` put the pivot price at its CONFIRMATION index (pivot bar + right), never at the
  pivot bar; `swing_points(values, left, right, kind)` gives `(confirm_index, pivot_index, price)`.
- `relative_volume(v, n)` is `v[i] / mean(v[i-n .. i-1])` (bars before i).
- Additions: `wilder, true_range, stdev, slot_relative_volume(t, v, sessions=10, min_sessions=5)`
  (volume vs the same IST time-of-day slot over earlier sessions), `swing_points, narrow_range (NR7),
  inside_bar, close_location, shift`.

### 4.6 setups.py

```python
@dataclass
class Setup:
    id: str                 # e.g. "breakout_20d", "pullback_ema20", "bull_flag", "orb_breakout"
    label: str              # "Pullback to the 20-day EMA in an uptrend"
    style: str              # "swing" | "intraday"
    entry_type: str         # "market" (buy now) | "stop" (buy above trigger) | "limit" (buy on dip)
    entry: float            # trigger / limit / last price, tick-rounded
    stop: float             # structural stop, tick-rounded
    stop_basis: str         # "below the 10-day swing low", "opening-range midpoint", "2 x ATR"
    ta_target: float | None # chart target (resistance, measured move)
    ta_basis: str | None
    score: float            # 0-100 setup quality
    signals: list[dict]     # [{"name": "Trend", "value": "Close > EMA20 > EMA50 > EMA200", "ok": True}]
    reasons: list[str]      # plain-language bullets
    valid_until: str        # ISO date or datetime when the entry idea expires
    bar_index: int          # the bar it was evaluated on
    meta: dict              # (addition, default {}) the numbers behind the decision, see below
def detect_swing_at(daily: Series, i: int, index: Series | None = None) -> list[Setup]
def detect_intraday_at(intraday: Series, i: int, daily: Series, index: Series | None = None) -> list[Setup]
def detect_next_session(daily: Series, index: Series | None = None) -> list[Setup]   # pre-market intraday plan
# additions:
def detect_next_session_at(daily, i, index=None) -> list[Setup]   # the plan made after daily bar i
SWING_DETECTORS, NEXT_SESSION_DETECTORS: {setup_id: fn(daily, i, index=None) -> Setup | None}
INTRADAY_DETECTORS: {setup_id: fn(intraday, i, daily, index=None) -> Setup | None}
def history(series, setup_id=None, index=None, *, daily=None, start=None, end=None) -> list[(i, Setup)]
    # indicators computed once per Series (LRU cache keyed on the object + its last bar); equals the
    # detect_* calls bar by bar; fits simulate.analogs(history=...). Treat a Series as immutable.
```

Every detector reads only bars `<= i`. The live call uses the last completed bar; history (analogs)
loops `i` over the past. That is the no-look-ahead guarantee; tests must check it.
`index` is the NIFTY 50 daily series for relative strength; without it that part of the score is left
out and the other parts are re-weighted. Intraday detectors read only daily bars dated before the
session.

Setup ids: swing `breakout_20d, breakout_52w, pullback_ema20, bull_flag, squeeze_breakout,
oversold_bounce, momentum_turn`; intraday `orb_breakout, vwap_reclaim, pdh_breakout, gap_and_go`;
next-session (style "intraday", always `entry_type` "stop", `meta.provisional` true)
`next_strong_close, next_nr7_inside, next_trend`. The exact rule of each is in its docstring.

Pinned entry / stop / target rules:
- Swing entry: trigger fired on bar i and the close within 1% of it -> "market" at the close rounded
  up; fired but more than 1% past -> "stop" one tick above bar i's high (dropped beyond 1 x ATR past);
  trigger not fired yet -> "stop" one tick above the trigger (the first valid price strictly above it).
  `valid_until` = `add_trading_days(bar date, 2)`.
- Swing stop: structure - 0.25 x ATR(14), distance clamped to [0.5 x ATR, min(3 x ATR, 10%)].
- Intraday: signal bars start >= 09:30 and end < 14:30; market within 0.5% of the trigger, else one
  tick above the signal bar's high (dropped beyond 0.5 x daily ATR past); `valid_until` is an IST
  datetime <= 14:30 the same day; stop one tick below the structure, 0.3% to 2% below entry.
- Next-session: entry one tick above max(previous day's high, close + 0.2 x ATR = the expected
  opening-range high, calibrated on 600 real sessions); provisional stop 0.21 x ATR below (half the
  median opening range), 0.3%-2%; `valid_until` = next session 14:30. One confirmation rule after 09:30,
  the same in `stop_basis`, the reasons and the picker's exit steps (changed 2026-11-24; the exit step used
  to keep the provisional stop): the entry becomes the higher of the plan's entry and one tick above the
  09:15-09:30 high, the stop one tick below the 09:15-09:30 midpoint, kept 0.3%-2% below that entry, and
  the quantity is re-sized for the budget.
- `ta_target`: nearest resistance >= 0.5 x ATR above entry (swing) among confirmed swing highs (5/5),
  the prior 20-day and 52-week highs and the setup's measured move; intraday at most 2 x daily ATR
  away. Rounding: entry up, stop down, target down (`market.round_to_tick`).
- `meta` keys: date, time (intraday bar end), trigger (the setup's level), order_above (the price a
  buy-stop sits one tick above), trigger_fired, entry_mode (market | extended | pending), atr,
  atr_pct, structure, stop_clamp (None | "min" | "max"), risk_pct, nearest_resistance, room_r, rs_3m,
  rvol, measured_move, instruction, score_parts; next-session plans add provisional, session_date.
- Intraday shorts (2026-12-01, [shorts-zones.md](design/shorts-zones.md)): `Setup.side` ("long" default |
  "short"); `detect_intraday_short_at(intraday, i, daily, index=None)`, `detect_next_session_short_at(daily, i,
  index=None)`, `SHORT_INTRADAY_DETECTORS` (`orb_breakdown`, `vwap_rejection`, `pdl_breakdown`, `gap_down_and_go`),
  `SHORT_NEXT_SESSION_DETECTORS` (`next_weak_close`, `next_nr7_support`, `next_downtrend`), `SHORT_SETUP_IDS`;
  `history()` runs them when named. The mirrored rules: first 5-minute close below the 09:15-09:30 low on >= 1.2x
  the range volume; VWAP rejection with EMA9 < EMA21; first close below the previous day's low on relative volume
  >= 1.5; a 1-4% gap down whose highs hold below the opening-range high; next-session plans sell one tick below
  min(previous low, close - 0.2 x ATR) with a provisional stop 0.21 x ATR above. Stop one tick above the structure,
  0.3%-2% above the entry; chart target = the nearest support below (swing lows 5/5, 20-day / 52-week low, today's
  and the previous day's low, measured moves), at most 2 x daily ATR. The long setups and their registries are
  unchanged.
- Text (2026-11-24): prices in `signals` and `reasons` are rupees (`₹2,142.30`, also EMAs and VWAP), dates
  read like the UI (`Fri 20 Nov`, the year added only when it differs from the bar's), each signal name
  appears once (a setup's own trend rule is folded into the "Trend" row), and "no chart resistance
  overhead" is said only when there is none (a resistance below the user's target is named instead).

### 4.7 simulate.py

```python
def first_passage(series, entry, stop, target, horizon_bars, *, n=3000, seed=None, block=5,
                  lookback_bars=500, slot_aware=False, flat_by=None, start=None,
                  lookback_sessions=60, carry_overnight=False) -> dict
    # resample whole bars as ratios to the prior close (o/pc, h/pc, l/pc, c/pc); block bootstrap for
    # daily, same-time-of-day slot sampling for intraday (slot_aware=True, horizon ends at flat_by).
    # A bar that touches both stop and target counts as the STOP (conservative). A bar that OPENS
    # beyond a level exits at the open (gap) and counts as that level (the open is the first print).
    # Intraday: `block` consecutive slots come from one past session (block=1 = slot by slot, as the
    # time machine); pool = the last `lookback_sessions` sessions before the simulated one; start =
    # first simulated slot (default: next slot of a live session, else 09:30 of the next session);
    # flat_by default market.flat_by(session date), never later; the last bar is the one ending at it.
    # -> {"p_target","p_stop","p_neither","bars_to_target": {"p25","median","p75"} | None,
    #     "mfe_pct": {"p10","p25","median","p75","p90"}, "close_pct": {"p5","p25","median","p75","p95","mean"},
    #     "ev_r", "n", "seed",
    #     "bars_to_target_hist": [...], "p_target_by_bar": [...], "mfe_grid": [21], "r_at_target",
    #     "mode": "daily"|"intraday", "horizon_bars", "start", "end", "flat_by", "bar_minutes", "pool",
    #     "method", "inputs"}
    # mfe_pct = run-up above entry before the stop within the horizon, ignoring the target;
    # close_pct = % from entry where the trade closes (target / stop / time exit); ev_r before charges.
def p_fill(series, trigger, *, horizon_bars=None, n=3000, seed=None, block=5, lookback_bars=500,
           slot_aware=False, until=None, start=None, lookback_sessions=60) -> float
    # odds a buy-stop trades within 2 sessions (swing) or before 14:30 (intraday, not in the 09:15-09:30 range)
def analogs(series, setup_id, target_pct, horizon_bars, *, detector=None, history=None, max_events=200) -> dict
    # history(series, setup_id) -> [(i, Setup)] (setups.history fits), or detector(series, i) -> [Setup];
    # walk forward with the same target % and setup stop; a stop entry fills only if the trigger trades
    # (2 sessions / before 14:30). One trade at a time: a signal on or before the previous filled trade's
    # exit bar is skipped, so events never overlap and n counts each trade once (each event has "exit_i");
    # periods running past the data are "open".
    # -> {"n","target_first","stop_first","neither","hit_rate" (None if n == 0),"bars_to_target_median","dates": [...],
    #     "bars_to_target","signals","filled","not_filled","open","p_fill","ev_r","unit","events"}
def realistic_target_pct(sim, odds=0.5) -> float   # the % with about 50% odds within the horizon (0.1 steps, down)
def duration_summary(sim, *, p_hit=None, analog=None, series=None, long_sim=None, start=None) -> dict
    # the §6.1 "duration" dict (+ "basis","p_within_period","note"); p_hit < 0.2 -> 3x longer simulation,
    # whose typical time and ETA are given only when it reaches the target on >= 20% of its paths
    # (LONG_MIN_P); otherwise median / eta / eta_label are None and the label says "not reached in most
    # paths even in N sessions" (a handful of hits would only echo the longer horizon's end)
def seed_for(symbol, as_of, salt="") -> int; def session_flat_by(d) -> time   # = market.flat_by(d)
```

Shorts (2026-12-01): `first_passage(..., side="short")`, `p_fill(..., side="short")` (a sell-stop: a low at or
below the trigger) and `analogs(..., side="short")` read the same bars in the falling direction (target below, stop
above, flat at the flat-by, a bar touching both is the STOP); first_passage / p_fill walk `mirror_series(series)`
(o' = K²/o, h' = K²/l, l' = K²/h, c' = K²/c) with mirrored levels, so a short on a series has exactly the odds of a
long on its mirror; `mfe_pct` is then the fall in %, `ev_r` in R = stop - entry; results carry `"side"`.

Seeds are deterministic (derived from symbol + date) so the same data gives the same answer:
`seed=None` (the default; it was `0` before 2026-11-24, changed so the default IS the symbol + date
seed) uses `seed_for(symbol, date of the last complete bar)`; each path has its own stream, so a
longer horizon extends the same paths.

### 4.8 costs.py

```python
def charges(buy_value, sell_value, product="MIS"|"CNC", broker=None) -> dict
    # reads nsetrader/data/charges.json; -> {"brokerage","stt","exchange","sebi","stamp","gst","dp","total"}
    # broker: a key of charges.json "brokers" (default its "broker", zerodha)
def size_position(capital, entry, stop, target, product, *, risk_amount=None, risk_pct=None, broker=None) -> dict
    # budget = risk_amount if given, else capital * (risk_pct or 1.0) / 100
    # qty = largest whole number with qty * entry + charges(buy qty@entry) <= capital (cash_needed <= capital;
    #       changed 2026-11-24, it was qty * entry <= capital, and limited_by stays "capital") AND
    #       qty * (entry - stop) + charges(buy qty@entry, sell qty@stop) <= budget
    #       (start from floor(budget / (entry - stop)) and step down; charges make it non-linear)
    # qty == 0 -> {"qty": 0, "skip_reason": "one share risks ₹X, more than your ₹Y budget"}
    #             (or "one share costs ₹X, more than your ₹Y capital", or "... ₹X plus ₹C of charges, ..."
    #             when only the buy charges tip it over); all other keys kept, zeroed
    # -> {"qty","value","capital_used_pct","limited_by": "risk"|"capital","risk_budget","risk_budget_source": "amount"|"pct",
    #     "max_loss","max_loss_net","budget_used_pct","profit_at_target","profit_at_target_net",
    #     "return_on_capital_pct","charges": {"at_target": {...}, "at_stop": {...}}, "product", "skip_reason": null,
    #     "broker","risk_per_share","risk_pct_of_capital","qty_by_risk","qty_by_capital",
    #     "cash_needed" (value + buy-leg charges),"reward_risk_net","limit_note" (plain words),
    #     "warnings" (budget > 10% of capital),"assumptions"}
def order_prices(entry, stop, entry_type="market", *, entry_buffer_pct=0.1, stop_limit_gap_pct=0.25) -> dict
    # the limits of the pack's orders (§8, trader-budget's rounding): buy_limit = tick_up(tick_up(entry) x 1.001)
    # (at least one tick above; a limit entry's buy_limit is the entry itself), stop_limit =
    # tick_down(tick_down(stop) x 0.9975) (at least one tick below) -> {"entry","buy_limit","stop","stop_limit",
    # "entry_buffer_pct","stop_limit_gap_pct","entry_type"}. Size on (buy_limit, stop_limit) to hold the
    # budget at the worst prices the orders allow; the picker and trader-budget both do.
def breakeven_pct(value, product, broker=None) -> float
    # the smallest move in % (to 0.01) that profits after the round-trip charges on a buy worth `value`
```

Shorts (2026-12-01): `short_charges(sell_value, buy_value, product="MIS")` (= `charges(buy_value, sell_value)`:
STT on the sale, stamp on the buy-back; CNC raises); `size_position(..., side="short")` sizes on the sell limit and
the stop's BUY limit: qty x (stop limit - sell limit) + charges <= budget and qty x sell limit + the sale's charges
<= capital (no leverage); `order_prices(..., side="short")` -> `sell_limit` = tick_down(tick_down(entry) x 0.999)
(a limit entry: the limit, rounded up), `stop_limit` = tick_up(tick_up(stop) x 1.0025), each at least one tick
away; every result carries `"side"` and `"entry_limit"` (= buy_limit or sell_limit).

`charges.json` is written by the research step (rates as of its date, with sources). `costs.py` must
read the keys that file defines; document them in the file itself. If the file is missing or broken,
built-in defaults equal to the 2026-11-24 Zerodha/NSE rates are used (a partial file overrides them
key by key).

## 5. The picker

`picker.pick(capital, target_pct, period, risk_amount=None, risk_pct=None, universe="nifty200",
symbols=None, top=5, now=None, progress=None, *, min_rr=1.0, live_check=None, news=None, side="long") -> dict`
(shape in §6).
`progress(stage, done, total, message)`. Risk handling per §1: `costs.size_position(..., risk_amount=,
risk_pct=)` on the orders' worst prices (below); candidates with qty 0 are dropped with their reason
counted in `scanned`. `min_rr` (CLI `--min-rr`, 0 to 10) is the lowest reward:risk the best pick may have.

**Mode.** `period == "intraday"` gives intraday; anything else is swing with N sessions
(`2d`=2, `1w`=5, `2w`=10, `1m`=21, `3m`=63, `Nd`=N, 1 <= N <= 126).

**Swing.**
1. Universe, then 2 years of daily bars. Drop: fewer than 120 bars, price < ₹50, 20-day median traded
   value (close x volume) < ₹10 crore, last bar older than 3 sessions.
2. Market regime from NIFTY 50: trend up / sideways / down from close vs EMA20/EMA50/EMA200. A down
   regime lowers scores and adds a warning; it never silently hides results.
3. Setups at the last completed daily bar. At least: 20-day breakout on volume, 52-week-high
   breakout, pullback to EMA20 in an uptrend, bull flag, volatility squeeze breakout (Bollinger
   bandwidth / NR7 / inside bar), oversold bounce in a long-term uptrend, MACD/Supertrend momentum
   turn with ADX > 20. Score from trend alignment, ADX, relative strength vs NIFTY (3-month), volume,
   room to resistance vs the user's target, and whether the stock's daily range can plausibly cover
   the target within the horizon.
4. Plan per candidate: entry from the setup; target = entry x (1 + pct/100) rounded down; stop from
   the setup, clamped to between 0.5 x ATR and min(3 x ATR, 10%) below entry (one tick of slack for a
   stop the setup already rounded down; a clamped stop always rounds down and is warned about, whether
   the setup or the picker clamped it). Reward:risk is shown; below `min_rr` the candidate cannot be the
   best pick (step 6). Size on the prices the orders really use, `costs.order_prices`: the buy LIMIT
   (entry + 0.1%, or the SL buy's limit for a buy-stop) and the stop's limit (stop - 0.25%), so the loss
   at the worst fill the plan allows, charges included, stays within the budget, and the quantity equals
   trader-budget's before its own config caps (changed 2026-11-24: sizing at the bare entry and stop let a
   0.5% / 1% worse fill lose up to 140% of the budget).
5. For the top ~30 candidates by setup score: `first_passage` over the horizon plus `analogs`.
   p_hit = blend of simulation and history (history weight min(n/30, 0.5)). Also `p_fill` for stop
   entries (does price trade through the trigger in the first 2 sessions).
6. Eligibility, then rank (changed 2026-11-24). A candidate is ELIGIBLE for the best pick only if
   ev_r_net > 0 (the average outcome after charges; a trade that only pays before charges loses money on average), reward:risk >= `min_rr` (default 1.0) and its odds counting the fill,
   `target_first_overall` = p_hit x p_fill (p_fill = 1 for market entries), are at least 0.10. Eligible candidates rank by
   `rank_score` = p_hit x (0.75 + 0.25 x p_fill) (p_fill = 1 for market entries), then ev_r_net, then setup
   score, then liquidity, then symbol; the candidates that are not eligible follow, closest first by
   ev_r_net. Deterministic. Every Pick says `eligible` and `ineligible_reason`.
7. Duration: median sessions to target among hits (p25 to p75), blended with the analog median; ETA
   via `add_trading_days` from the first session. If p_hit < 0.2, say "unlikely within this period"
   and give the typical time to reach the target from a 3x longer simulation.

**Intraday.**
- Session date: today if it is a trading day and now is before 14:30; otherwise the next trading day,
  and the result is a **plan for the next session** (levels confirmed after 09:30).
- During the entry window: 5-minute bars (about 60 sessions, for same-slot simulation) for the liquid
  part of the universe (20-day median traded value >= ₹25 crore; if more than 80 names, pre-rank on
  daily data: relative volume, gap, ATR %, trend, then keep the top 80; log what was dropped).
- Setups at the last completed 5-minute bar: opening-range breakout (first 5-minute close above the
  09:15-09:30 high after 09:30, volume >= 1.2x the range average), VWAP pullback-and-reclaim in an
  uptrend, previous-day-high breakout, gap-and-go holding above the opening-range low.
- Before the session: `detect_next_session` picks names from daily data (strong close near the high
  on volume, NR7/inside day under resistance, clean uptrend with ATR % enough for the target) and
  plans "buy above the opening-range high or the previous day's high, whichever is higher".
- Stop distance for intraday between 0.3% and 2% of entry. Simulation runs from the entry slot to
  the session's flat-by only (`market.flat_by(session date)`: 15:15, or 15:05 for sessions 2026-08-03 to
  2026-12-04); anything open then exits at the close of the bar ending at it. Duration in minutes, ETA
  as a clock time, never later than the flat-by.

**Shorts (side, 2026-12-01; [shorts-zones.md](design/shorts-zones.md)).** `side` "long" (default) | "short" |
"both" (`picker.parse_side`). Shorts run only in intraday mode (live, or as a next-session plan): `side="short"`
with a swing period raises `PickError(SWING_SHORT_REASON)`, `side="both"` with a swing period runs long only and
warns. A short candidate: the setup's stop clamped to 0.3%-2% ABOVE the entry (rounded up), target = entry x (1 -
pct/100) rounded UP, sized on `costs.order_prices(side="short")` (the sell limit and the stop's buy limit) with
`costs.size_position(side="short")`; a target not below the sell limit, or whose profit after charges is not
positive, is skipped; a stock in a trade-for-trade series (`symbols.series` BE / BZ) is skipped. Simulation,
analogs and p_fill run with `side="short"`; the pre-score's regime factor is mirrored (0.85 in an UP regime) and
the room factor (0.9 when the chart's support is above the user's target). With "both", long and short setups of
a stock are tried in one score order (one candidate per stock) and every candidate is ranked by the same
eligibility and ranking rules, so the best pick and the alternatives can mix sides. Short picks say "Sell short
below ₹X", "Buy back (cover) at the target ₹Y", "Stop: buy back if price trades ₹Z"; their exit orders are ONE SL
BUY placed right after the sale fills, modified into a LIMIT buy at the target or a marketable LIMIT buy at the
flat-by; their warnings add the broker's auto square-off time, the auction penalty of a short not covered,
upper-circuit risk and the ASM / GSM / T2T rule. Every pick (long and short) carries `zones` (`picker._zones`):
informational, they never change the ranking or a probability.

**Realism.** Every pick has `realistic_target_pct`. If the best p_hit < 0.25, the result warns:
"Your X% in <period> is a stretch: the best candidate has a P% chance. About Y% is realistic."

**Charges.** A target % that cannot beat the round-trip charges even with the whole capital in one trade
(`costs.breakeven_pct(capital, product)`, about 0.23% for CNC on ₹5L) raises `PickError`; one under twice
that is warned about. Per candidate, a target less than two ticks above the entry, not above the buy
limit, or whose `profit_at_target_net` is not positive is skipped with the reason (it can never be shown
as a winner that loses money at the target).

**Speed.** NIFTY 200 swing within about 90 s on a cold cache, about 15 s warm. Cache daily bars until
the next session's open; intraday bars for 60 s.

**Pinned with the implementation (2026-11-24; `nsetrader/picker.py` docstring has the details).**
These make the rules above exact; nothing above changes meaning.
- Signature additions (keyword-only): `pick(..., *, events=None, workers=None)`: `events` checks
  `data.corporate_events` for the final picks (default on, off when `$NSETRADER_FIXTURES` alone picks
  the data); `workers` = download threads (default 10). `now` (datetime or "YYYY-MM-DD HH:MM") pins
  `$NSETRADER_NOW` for the call. Bad input raises `picker.PickError` (a `ValueError`). Also exported:
  `format_text(result)`, `plan_json(result, pick=None)`, `write_plan(result, path=None)`,
  `parse_period`, `parse_money` ("30k", "Rs 30,000", "₹30,000", "5L", "2cr"), `parse_risk` ("1%" ->
  percent), `parse_pct`, `STAGES`. `period` also takes `Nw` (5N sessions) and `Nm` (21N).
- Progress stages are exactly `"Universe", "Prices", "Setups", "Simulation", "Ranking"`.
- Swing horizon starts today if today is a trading day before its 09:15 open, else the next trading
  day (changed 2026-11-24, it was "before 15:30": during a session the setups still come from
  yesterday's completed bar, so "buy at the open today" was already in the past). During a session a
  warning says the plan starts on the next session and that today's move is not in it; when the daily
  series already has today's forming bar, setups whose stop or buy-stop today's prices traded, or whose
  market entry is above its buy limit, are dropped with the reason, and a setup whose `valid_until` is
  before the start is dropped. Intraday: 09:30 <= now < 14:30 on a trading day is
  live; **before 09:30 on a trading day the result is a next-session plan for today** (the opening
  range is not known yet); after 14:30, on holidays and weekends, for the next trading day.
  Next-session plans use `detect_next_session_at` on the last daily bar dated before the session (a
  warning when that bar is not the session right before it).
- Per stock, the setups are tried in score order and the first whose plan sizes to >= 1 share is the
  candidate (one candidate per stock). The top-30 selection uses `pre_score` = setup score x 0.85 in
  a down regime x reach (1.0 when ATR % x sqrt(sessions) covers the target %, 0.85 up to 1.5x, 0.7
  beyond; intraday uses the minutes left in the session) x 0.9 when the chart target is below the user's
  target. Ties by symbol.
- Live intraday: setups on the last completed 5-minute bar, plus the 2 bars before it while their own
  `valid_until` is still ahead, no low has touched their stop since, a buy-stop has not already traded,
  and the last close of a market entry is still at or under its buy limit (a marketable LIMIT would still
  fill; was "within 0.5%"). A live buy-stop's `p_fill` runs only to the setup's own `valid_until` (15
  minutes after the signal bar), not to 14:30. Next-session plans fetch 5-minute bars only for
  their top 40 candidates and simulate from 09:30 of the session; their analogs walk the same plan one
  session forward on daily bars (conservative: a bar touching both levels is the stop).
- `analogs` gets `history=functools.partial(setups.history, index=<NIFTY 50>)` for swing, with
  `daily=<daily bars>` for live intraday and `end=<plan bar>` for next-session plans.
- Ticks: every price of a stock's plan (setup entry and stop, target, breakeven, order limits) is rounded
  inside `market.tick_reference(month_end_close(daily, first session))`, so it is on the tick NSE set for
  that month; `plan_meta.tick_size` / `tick_ref_close` record it.
- `probability` blends stop-first, neither and `ev_r` with the same history weight as p_hit; the
  simulation's own numbers are kept in `probability.simulated`. For a buy-stop the paths start filled, so
  `target_first` is the chance IF the entry fills: `conditional_on_fill` is true, the text says "if the
  entry fills", and `target_first_overall` = target_first x p_fill (for a market entry it equals
  target_first).
- Ranking (step 6): eligible candidates by `rank_score = p_hit x (0.75 + 0.25 x p_fill)`, then ev_r_net,
  setup score, liquidity, symbol (a lexicographic order, no weighted sum; it replaced `p_hit x fill +
  0.10 x ev + 0.05 x setup + 0.02 x liquidity` on 2026-11-24, which let a negative-EV or R:R < 1 trade be
  the best pick).
- `best` is the top ELIGIBLE candidate; with none eligible `best` is null, `alternatives` are the closest
  candidates by ev_r_net (after charges) and `no_pick_reason` is one sentence with why and what would work (see §6.1).
- Exit orders (2026-11-24, docs/research/brokers-india.md "at most one live exit order per position"):
  intraday = ONE SL sell (trigger = stop, limit = the stop's limit) placed right after the fill, modified
  into a LIMIT sell at the target when price gets there, up to the entry at the breakeven point and then
  trailed, or into a marketable LIMIT at the flat-by; never a separate target sell (a leftover MIS stop can open a short).
  Swing = ONE GTT OCO holding the stop leg (trigger, limit) and the target leg. No SL-M. Entries are LIMIT
  (market entries: the buy limit, "do not chase above") or SL buys (trigger and buy limit).
- Swing time exit: the last session of the period at `market.flat_by(that date)` (15:05 for sessions
  2026-08-03 to 2026-12-04: stocks with derivatives stop continuous trading at 15:15), so the §6.1
  example's time exit reads `"2026-12-01 15:05"`. Breakeven rule: at +1R, or halfway to the target
  when the target is closer than 1.2R; then trail under the previous session's low (swing) or the last
  completed 15-minute bar's low (intraday).
- A risk budget above 10% of capital is warned once in `result.warnings` (not per pick). A year without
  NSE's holiday list inside the horizon adds that warning. A custom list of 20 symbols or fewer names
  every dropped symbol and why in `warnings`. Corporate events inside the holding period become pick
  warnings and an exit step; NSE gets 15 s in total for them.
- Live check (`nsetrader/livecheck.py`, docs/design/livecheck.md): after ranking, the top `top + 3`
  eligible candidates and the listed ineligible ones are re-read against the session's own 5-minute bars and
  the live quote (`livecheck.check_many` with the in-memory series, budget 25 s, on Vercel min(20 s, the time
  left - 10 s); never raises). "invalidated" (the stop, the target, a buy-stop's trigger or a market entry's
  buy limit has traded since the plan's start, or the entry idea expired) makes a candidate ineligible with
  "today's prices invalidated it: <reason>", so the next eligible one becomes best (a second round checks
  eligible candidates the first round did not reach); with none left `best` is null and `no_pick_reason`
  says today's prices invalidated the candidates that qualified. "caution" (2+ of 6 bearish same-day signals)
  and "no_live_data" add a pick warning while the judged session is live or closed. It never changes a
  probability, a score, a level or a quantity. `live_check=None` = on, except when `$NSETRADER_FIXTURES`
  alone picks the data (like `events`) or `$NSETRADER_LIVECHECK=0`; CLI `--no-live-check`.
- News per pick (docs/design/news.md): the final picks get a compact `news` block: the Economic Times
  headlines naming the company in the last 7 days (count, the latest 3), their sentiment read by Gemini (or
  the lexicon with the reason) and the engine; one shared fetch of ET's company feeds and one Gemini batch,
  20 s in all, never raises. Clearly bearish news (mean <= -0.25, at least 2 bearish headlines, more than the
  bullish ones) adds a "News check: ..." pick warning. It never changes the ranking or a probability.
  `news=None` = on, except under fixtures alone or `$NSETRADER_PICK_NEWS=0`; CLI `--no-news`.
- Measured live 2026-11-24 (Moneycontrol, Yahoo 429): NIFTY 200 swing 61.9 s cold, 3.1 s warm;
  NIFTY 200 intraday next-session plan 52 s first run (5-minute bars + NSE events), 2.7 s warm.

## 6. JSON contracts

### 6.1 `pick()` result and `GET /api/job/<id>` → `result`

The example is a real run (live Moneycontrol bars to the 23 Nov close, run on the 24 Nov holiday;
refreshed 2026-11-24 after the review; `python3 -m nsetrader pick --capital 5L --pct 3 --period 1w
--risk 30k --universe nifty200 --json`), trimmed with "...":

```json
{
  "ok": true,
  "generated_at": "2026-11-24T05:02:40+05:30",
  "inputs": {"capital": 500000.0, "target_pct": 3.0, "period": "1w", "risk_amount": 30000.0, "risk_pct": null,
             "risk_budget": 30000.0, "risk_budget_source": "amount", "risk_pct_used": null, "universe": "nifty200",
             "symbols": null, "top": 5, "min_rr": 1.0},
  "mode": "swing",
  "horizon": {"sessions": 5, "label": "1 week (5 sessions)", "start": "2026-11-25", "end": "2026-12-01",
              "flat_by": null, "entry_window": null, "session_date": null, "next_session_plan": false,
              "time_exit": "2026-12-01 15:05"},
  "market": { "...": "market.session_status()" },
  "regime": {"index": "NIFTY 50", "trend": "up", "close": 25349.65, "above_ema20": true, "above_ema50": true, "above_ema200": true, "note": "..."},
  "data": {"providers_used": ["moneycontrol"], "delayed": true, "as_of": "2026-11-23T15:30:00+05:30",
           "notes": ["Yahoo answered HTTP 429 (rate-limited from this network); used Moneycontrol", "..."]},
  "scanned": {"universe": 200, "with_data": 200, "liquid": 196, "with_setup": 28, "simulated": 28, "sized": 28, "...": "..."},
  "best": { "...": "Pick" },
  "alternatives": [ { "...": "Pick (here: 4 candidates with reward:risk 0.40-0.63, eligible false)" } ],
  "no_pick_reason": null,
  "warnings": ["NSE is closed today for Prakash Gurpurb Sri Guru Nanak Dev. Entries start Wed 25 Nov."],
  "disclaimer": "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Probabilities are simulations from past prices, not promises."
}
```

`Pick` (shape example from a live run before 2026-11-24's switch to the after-charges rule: under the current rule this MOTHERSON.NS pick, `ev_r_net` -0.058, would be `"eligible": false`; the shape is unchanged):

```json
{
  "rank": 1,
  "symbol": "MOTHERSON.NS", "name": "Samvardhana Motherson International Ltd.", "industry": "Automobile and Auto Components",
  "last_price": 165.76, "last_time": "2026-11-23T15:30:00+05:30",
  "setup": {"id": "squeeze_breakout", "label": "Volatility squeeze breakout", "score": 61, "style": "swing"},
  "entry": {"type": "stop", "price": 166.54, "zone": null, "valid_until": "2026-11-26", "trigger": 166.53, "qty": 2995,
            "limit": 166.71,
            "instruction": "Buy above ₹166.54 (SL buy, CNC: trigger ₹166.54, limit ₹166.71), valid until Thu 26 Nov"},
  "stop": {"price": 163.13, "pct": -2.05, "basis": "below the squeeze low of Mon 23 Nov at ₹164.52 minus 0.25 x ATR"},
  "target": {"price": 171.53, "pct": 3.0, "basis": "your 3% target", "ta_target": 169.69,
             "ta_basis": "swing high of ₹169.69 on Wed 11 Nov; 20-day high ₹169.69"},
  "reward_risk": 1.46,
  "eligible": true, "ineligible_reason": null,
  "probability": {"target_first": 0.4164, "stop_first": 0.4385, "neither": 0.1451, "p_fill": 0.806,
                  "conditional_on_fill": true, "target_first_overall": 0.3356,
                  "method": "3,000 simulated paths of 5 sessions, built from blocks of 5 consecutive bars of MOTHERSON.NS's last 491 bars, blended with 18 past setups (history weight 50%); the odds assume the buy-stop has filled: it fills on about 81% of simulated paths",
                  "history": {"n": 18, "target_first": 8, "stop_first": 6, "neither": 4, "hit_rate": 0.4444}},
  "duration": {"median": 2, "p25": 1, "p75": 3, "unit": "sessions", "label": "about 2 sessions (1 to 3)",
               "eta": "2026-11-26", "eta_label": "by Thu 26 Nov", "likely_within_period": true},
  "position": {"qty": 2995, "value": 499296.45, "capital_used_pct": 99.9, "limited_by": "capital", "product": "CNC",
               "risk_budget": 30000.0, "risk_budget_source": "amount", "budget_used_pct": 43.5,
               "max_loss": 11950.05, "max_loss_net": 13064.3, "profit_at_target": 14435.9, "profit_at_target_net": 13294.67,
               "return_on_capital_pct": 2.66, "charges": {"at_target": {"total": 1141.23}, "at_stop": {"total": 1114.25}},
               "cash_needed": 499889.13, "buy_limit": 166.71, "stop_limit": 162.72, "skip_reason": null},
  "orders": {"entry_type": "stop", "trigger": 166.54, "buy_limit": 166.71, "stop_trigger": 163.13, "stop_limit": 162.72,
             "target": 171.53, "entry_buffer_pct": 0.1, "stop_limit_gap_pct": 0.25, "exit_order": "gtt_oco"},
  "exit_plan": {
    "target": {"price": 171.53, "action": "Sell all at ₹171.53 (the GTT OCO target leg)"},
    "stop": {"price": 163.13, "action": "Stop-loss sell at ₹163.13, limit ₹162.72 (the GTT OCO stop leg), placed right after the buy fills"},
    "time_exit": {"at": "2026-12-01 15:05", "action": "If neither has hit by the close of Tue 1 Dec, sell at market (by 15:05 IST) and cancel the GTT"},
    "trail": "When price reaches ₹169.95 (+1R), modify the GTT's stop leg up to the entry ₹166.54; after that trail it under the previous session's low",
    "breakeven_at": 169.95,
    "steps": ["Buy 2,995 shares of MOTHERSON.NS (CNC, delivery) only if price trades above ₹166.54 by Thu 26 Nov: an SL buy with trigger ₹166.54 and limit ₹166.71, so a gap above ₹166.71 does not fill; otherwise skip the trade",
              "Right after the fill, place ONE GTT OCO sell order for the 2,995 shares: stop leg trigger ₹163.13 (limit ₹162.72) and target leg ₹171.53. It holds both exits across sessions and cancels the other leg when one fills; never add a second sell order for the same shares",
              "Worst case at the stop: about ₹13,064 including charges if you buy at the limit ₹166.71 and the stop fills at its limit ₹162.72 (43.5% of your ₹30,000 risk budget); a gap through the stop can lose more",
              "..."]
  },
  "signals": [{"name": "Squeeze", "value": "NR7 (narrowest range of 7 sessions) + inside bar on Mon 23 Nov", "ok": true}, "..."],
  "reasons": ["..."],
  "warnings": ["Entry ₹166.54 is above the last price ₹165.76: it only fills if price trades through it by Thu 26 Nov (about 81% of simulated paths do)."],
  "realistic_target_pct": 1.7,
  "scores": {"rank_score": 0.3962, "setup": 61, "p_hit": 0.4164, "ev_r": 0.036, "ev_r_net": -0.058, "liquidity_cr": 251.6},
  "chart": {"interval": "1d", "levels": {"entry": 166.54, "stop": 163.13, "target": 171.53, "ta_target": 169.69}}
}
```

For intraday: `duration.unit = "minutes"`, `eta` is `"HH:MM"`, `eta_label` like `"by about 11:40 IST"`,
`horizon.flat_by` = `market.flat_by(session date)` (`"15:05"` until 4-Dec-2026, then `"15:15"`), `horizon.entry_window = ["09:30","14:30"]`, `position.product = "MIS"`,
`chart.interval = "5m"`.

When nothing qualifies, `best` is `null`, `no_pick_reason` says why in one plain sentence, and
`alternatives` holds the **closest candidates** (same Pick shape) so the UI can show them for context.
(Added by the app; the UI relies on it.) `picker.pick` (k1, 2026-11-24): `best` is null when no
candidate is eligible (ev_r_net > 0, reward:risk >= `min_rr`, p_hit >= 0.10) or when no candidate survives
(then `alternatives` is `[]`; "p_hit >= 0.10" counts the fill: p_hit x p_fill); the closest candidates are
ranked by ev_r_net, and the sentence names why
nothing is eligible, the closest one's chance, reward:risk and average R, and what would work, for
example (fixtures, 24 Nov): "No stock clears the bar for +3% in 1 week (5 sessions): none of the 8
candidates has a positive average outcome after charges, reward:risk of at least 1.0 and at least a 10% chance counting
the fill; the closest, SUNPHARMA.NS, has a 25% chance if its entry fills (it fills on about 4% of paths),
reward:risk 0.59 and 0.05 R on average; a target of about 5.1% would give it reward:risk 1.0 on its 5.05%
stop and about 1.8% is realistic in 1 week (5 sessions), so a smaller target or a longer period would fit
better." When there is a best pick, the other eligible candidates follow it and then the
closest ineligible ones (each with `eligible: false` and its `ineligible_reason`, e.g. "Not eligible for
the best pick: reward:risk 0.55 is below the 1.0 minimum." for LAURUSLABS.NS in the example run). The picks
are numbered 1.. in every case.
The CLI prints "NO PICK: <reason>" and "CLOSEST CANDIDATES (none is eligible; ranked by average outcome)".

Keys added by the picker (2026-11-24; additions only, every key above keeps its meaning; `horizon.flat_by`
is `market.flat_by(session date)`, i.e. `"15:05"` for sessions 2026-08-03 to 2026-12-04):
- result: `timing: {"seconds"}`; `inputs.risk_budget_source` (`"amount"|"pct"`), `inputs.risk_pct_used`
  (the % behind a pct budget, 1.0 by default), `inputs.top`; `inputs.universe` is `"custom"` and
  `inputs.symbols` the normalized list when symbols are given; swing `horizon.time_exit` (`"YYYY-MM-DD HH:MM"`);
  `regime.ema20/ema50/ema200/as_of` (`trend` may be `"unknown"` without NIFTY 50 data).
- `scanned`: `sized` (candidates with qty >= 1), `skipped_by_size`, `skip_reasons` (first 20
  `{"symbol","reason"}` from `costs.size_position`, e.g. "one share risks ₹X, more than your ₹Y budget"),
  `dropped` (`no_data, short_history, low_price, illiquid, stale`, plus `pre_ranked_out` and
  `no_intraday_bars` when they apply), `simulation_errors` when a simulation failed.
- `data.notes` also says when the series are offline fixtures, when the NSE bhavcopy filled the latest
  session, which symbols had no data, and whether corporate events were checked.
- Pick: `setup.style`; `entry.trigger`, `entry.qty`, `entry.limit` (the buy limit); intraday
  `entry.valid_until` is an ISO datetime (next-session plans: 14:30 of the session), swing a date;
  `eligible`, `ineligible_reason` (k1); `orders` = the order prices the plan was sized on (`entry_type`,
  `trigger` (buy-stops), `buy_limit`, `stop_trigger`, `stop_limit`, `target`, `entry_buffer_pct`,
  `stop_limit_gap_pct`, `exit_order` "gtt_oco" | "one SL sell, modified to the target");
  `probability.simulated` (`target_first, stop_first, neither, n, seed, start, end`),
  `probability.history_weight`, `probability.conditional_on_fill`, `probability.target_first_overall`;
  `probability.p_fill` is null for market entries; `duration.basis/p_within_period/note`
  (`simulate.duration_summary`); `position` carries every `costs.size_position` key (`limit_note`,
  `cash_needed`, `qty_by_risk`, `qty_by_capital`, `risk_per_share`, `reward_risk_net`, `warnings`,
  `assumptions` ...) computed at `buy_limit` and `stop_limit` (so `value` is qty x buy limit and
  `max_loss_net` the loss at the stop's limit), plus `buy_limit`, `stop_limit`, `sized_on`;
  `exit_plan.breakeven_at`; `scores.ev_r_net` (EV in R after average charges), `scores.pre_score`;
  `scores.rank_score` is p_hit x (0.75 + 0.25 x p_fill); `plan_meta` (`setup_meta` = `Setup.meta`,
  `opening_range`, `signal_bar_end`, `stop_clamp`, `stop_clamp_source` ("setup" | "picker"),
  `provisional`, `tick_size`, `tick_ref_close`) for `plan_json`.
- result: `inputs.min_rr`.
- Pick (2026-12-01): `live_check` = `livecheck.summary()` (`verdict` invalidated | no_live_data | caution |
  confirmed | neutral, `verdict_label`, `reason`, `reasons`, `score` -3..+3, `signals`, `session_state`,
  `session_date`, `as_of`, `provider`, `delayed`, `stale_minutes`, `badge` {label, tone, title}, `note`,
  `last_price`, `latest_price`, `change_pct`, `vwap`, `levels`) or null when the check was off; `news` =
  `{available, source: "The Economic Times", days, count, latest: [{title, url, published, publisher,
  sentiment, label, relevance, reason, engine}] (<= 3), scored, sentiment, label, bullish, bearish, neutral,
  engine, engine_reason, model, note}` (or `{available: false, reason}`), null when news was off.
- Pick (2026-12-01, phase 3, [shorts-zones.md](design/shorts-zones.md) §3-4): `side` ("long" | "short", also in
  `setup`, `entry`, `orders`, `position`, `plan_meta`); `orders.entry_limit`, `orders.entry_transaction` /
  `exit_transaction`, a short's `orders.sell_limit` and `position.sell_limit` (its `buy_limit` keys are null);
  `texts` {side_label, action, entry, target, stop, direction}; `zones` {side, entry_zone {low, high, label, text,
  entry_type}, target_zone {low, high, label, text, kind "zone" | "single", your_target, chart_target, partial
  {qty, price, rest_qty, rest_toward, text} | null, partial_note}, stop {price, text}, note}; `live_check` gains
  `side`, `score_for_plan`, `zone_status`. Result: `inputs.side`, `inputs.side_used`, `scanned.by_side`.
- result (2026-12-01): `live_check` {enabled, checked, invalidated, caution, no_live_data, confirmed,
  neutral, seconds, budget_s, rounds, session_state, session_date, as_of, providers, note} (off:
  {enabled: false, reason, checked: 0}); `news` {enabled, checked, bearish, engine, engine_reason, seconds,
  budget_s, source, days} (off: {enabled: false, reason}); `inputs.live_check`, `inputs.news`; `data.notes`
  gains the "Live check: ..." and "News: ..." lines.

### 6.2 HTTP API (`app/server.py`, bound to 127.0.0.1 only)

| method | path | body / query | answer |
| --- | --- | --- | --- |
| GET | `/` and `/static/*` | | the UI |
| GET | `/api/status` | | `market.session_status()` plus `"providers": data.provider_health()` |
| POST | `/api/pick` | JSON `{capital, pct, period, risk_amount?, risk_pct?, universe, symbols, side?}` | `{"job_id": "..."}` (400 with `{"error"}` on bad input: capital > 0; 0 < pct <= 50; 0 < risk_amount <= capital; 0 < risk_pct <= 100; period as `picker.parse_period`: `intraday`, `2d`, `1w`, `2w`, `1m`, `3m`, `Nd`, `Nw` (5N sessions) or `Nm` (21N), 1 to 126 sessions; `side` long (default) / short / both, `field` "side", and `short` with a swing period is a 400 that says shorts are intraday only, [shorts-zones.md](design/shorts-zones.md) §1) |
| GET | `/api/job/<id>` | | `{"state": "queued"|"running"|"done"|"error", "progress": {"stage","done","total","message"}, "result": <6.1>|null, "error": str|null}` |
| GET | `/api/chart` | `symbol, interval=1d|5m, bars=180` | `{"symbol","interval","provider","bars":[{"time","open","high","low","close","volume"}],"overlays":{"ema20":[{"time","value"}],"ema50":[],"ema200":[],"vwap":[]}}` |
| GET | `/api/holidays` | `year` | `{"year", "known": bool, "holidays": [{"date","name","weekday"}]}` |
| GET | `/api/ticker` | | the NIFTY 50 strip (added 2026-11-24, see below) |
| GET | `/api/news` | `hours` (1-72, default 24) | `newspicks.market_news()` (docs/design/news.md §4) + `"cached"`, `"mock"`; cached in the server 10 minutes per `hours` |
| POST | `/api/news-picks` | JSON: the `/api/pick` inputs (`capital`, `pct` or `target_pct`, `period`, `risk_amount?`, `risk_pct?`, `smc_filter?`, `side?`) + `universe` (nifty50/100/200/500, default nifty100; `custom` with `symbols`, at most 50) + `top` (1-20 news candidates, default 10) | a job (`{"job_id"}`; hosted: the finished job). `result` = `{"kind": "news_picks", "news": <suggest() result>, "pick": <§6.1 result on suggest's symbols, live check included> or null, "reason": null or the plain-words reason when the news named no stock, "note", "disclaimer"}`; progress stage `News`, then the picker's five |
| POST | `/api/livecheck` | JSON `{"pick": <Pick>}` or `{"symbol", "plan"}` or `{"picks": [...]}` (<= 10); optional `horizon`, `mode` | synchronous "re-check now" (`livecheck.check_many`, 15 s): `{"symbol", "live_check": summary, "check": full result, "checks": {symbol: summary}, "seconds", "budget_s", "note", "disclaimer"}`; 400 `field` pick / picks / plan / symbol / mode |
| POST | `/api/us-pick` | JSON `{capital_usd, target_pct, horizon, risk_usd?, risk_pct?, top?, universe?: "sp100", symbols?, signals?}` | a job running `nsetrader.us.recommend` (`result.kind == "us-pick"`, docs/design/us.md §4; hosted: inline, `deadline_s` 240); 400 `field` capital_usd / target_pct / horizon / risk_usd / risk_pct / top / universe / symbols / signals; 503 `{"missing": "nsetrader.us"}` |
| GET | `/api/us-status` | | `nsetrader.us.market.market_status()` (NYSE open / closed / holiday in ET with IST) |
| GET | `/api/heatmap` | `universe` (nifty50/100/200/500), `period` (1d/1w/1m/3m/6m/ytd/1y) | the NSE heat map (docs/design/heatmap.md §6, §7), cached per pair |
| GET | `/api/us-heatmap` | `universe` (sp100, us500 = 1d only), `period` | the US heat map (US only; heatmap.md §5) |
| GET | `/api/holdings` | `limit` 1-100 | the public portfolio list and `storage` status (docs/design/holdings.md §6) |
| POST | `/api/holdings` | JSON `{holdings: [{symbol, qty, avg_price, buy_date?}]}` | 201 `{portfolio, edit_key, edit_path, merged}`; 429 over the hourly cap, 503 without storage |
| GET / PUT / DELETE | `/api/holdings/<id>` | PUT: `X-Edit-Key` + `{holdings, version}`; DELETE: `X-Edit-Key`; GET `view=0` skips prices | `{portfolio, view, cached}` / `{portfolio, merged}` / `{deleted}`; 403 wrong key, 404, 409 version changed |
| POST | `/api/holdings/<id>/verify` | `X-Edit-Key` | `{ok}` |
| POST | `/api/holdings/import` | JSON `{filename, content_b64}` or `{text}`, optional `mapping` (body up to 3 MB on this path only) | the import preview (holdings.md §4); nothing is stored |

`/api/chart` (real mode, 2026-12-04) also returns `"gaps": [{"date","state": "closed"|"behind","last_bar": "HH:MM"|null,"text"}]`
(`data.session_gaps` over the chart's window; `[]` for daily charts); the mock samples leave it out.

Chart times: daily bars use `"YYYY-MM-DD"` strings; intraday bars use epoch seconds **shifted by
+19800** so Lightweight Charts (which renders UTC) shows IST on the axis.

`python3 app/server.py --mock` serves `app/mock/*.json` instead of running the engine (for UI work
and tests). `--port` and `--no-browser` flags; by default it opens the browser.

Server details pinned by the app (additions, nothing above changes):
- `/api/status` also returns `"mock": bool` and `"engine_ready": bool` (`nsetrader.picker` importable), and
  (2026-12-01) `"gemini"`: `gemini.status()` (`available, reason, model, fallback_model, calls_last_hour,
  max_calls_per_hour, paused_s, paused_reason`; never the key), `"data_providers"`: `{order, source,
  default, daily_fallback: "nse-bhavcopy", yahoo: "not used by default ..."}` and `"live_check"`:
  `{enabled, reason}` (`picker.live_check_enabled()`).
- New POST endpoints follow the same CSRF / Origin, 415 / 411 / 413 and keep-alive rules as `/api/pick`;
  errors are scrubbed of local paths and of anything shaped like an API key (`AIza...`, `key=`,
  `x-goog-api-key`). Mock mode (`--mock`) serves `app/mock/news_market.json`, `news_picks.json` (a job),
  `us_pick.json` (a job), `us_status.json` and `livecheck.json`; the pick samples gain `live_check` / `news`
  (null when a sample has none, plus the result blocks).
- Errors are JSON `{"error": str, ...}`: 400 adds `"field"` (`capital`, `pct`, `period`, `risk_amount`,
  `risk_pct`, `universe`, `symbols`, `side`, `symbol`, `interval`, `bars`, `year`, `state`); 503 adds
  `"missing": "nsetrader.<module>"` when a module cannot be imported (modules are imported lazily, per
  request); 403 for a foreign `Host` or `Origin` header; 415 for a non-JSON body; 413 over 64 KB;
  429 while 3 searches are running; `/api/chart` answers 502 when the data layer fails. Error texts
  never carry local paths (the project folder, the home folder or a user name are scrubbed).
- CSRF and keep-alive (2026-11-24): every method other than GET / HEAD / OPTIONS is refused with 403
  before anything else when `Origin` is not this server or `Sec-Fetch-Site` is `cross-site` /
  `same-site`. Any answer sent before a declared body has been read (403, 405, 411, 413, 415, 400)
  carries `Connection: close` and the connection is dropped, so the unread bytes can never run as a
  second request (a cross-site `text/plain` POST smuggling a same-origin `/api/pick`). A body must have
  a `Content-Length` (411 for `Transfer-Encoding`); a stalled request times out after 30 s.
- `capital` and `risk_amount` may also be text in the forms `picker.parse_money` takes (`"30k"`,
  `"5L"`, `"2.5 lakh"`, `"₹2,500.50"`, `"1cr"`); the page sends numbers.
- `/api/chart` daily bars use the picker's own lookback (730 calendar days, `picker.DAILY_LOOKBACK_DAYS`)
  for up to 300 bars, so EMA 20/50/200 on the chart print the same values as the pick's reasons.
- `/api/pick` also accepts `risk` as an old name for `risk_pct`; a bare symbol gets `.NS`; `universe`
  may be `custom` (then `symbols` is required). Jobs are kept 30 minutes after they finish.
- `/api/*` is `Cache-Control: no-store`; static files are served only from `app/static/` (no path
  traversal) with a CSP of `script-src 'self'`.
- Mock mode: `?state=open|closed|holiday` on `/api/status` and `/api/pick` picks the market moment
  (`--mock-state` sets the default, `--mock-delay` the seconds a search takes, default 4); intraday
  with a closed or holiday state answers `pick_next_session.json`; symbols containing `NONE` answer
  `pick_no_result.json`; `side` short / both answers `pick_intraday_short.json` when it exists, else the
  intraday sample (2026-12-01). The page accepts `?demo=swing|intraday|next|none` (fills the form and runs)
  and `?theme=light|dark`. `app/mock/build_mock.py` rebuilds every mock file from real Moneycontrol
  bars (see `app/README.md`). The mock picks are sized by `costs.size_position` on `costs.order_prices` (the buy limit and the
  stop's limit, like the picker) and their `exit_plan` is worded by the same rules as `picker._exit_plan`
  (breakeven at +1R, or halfway to the target when the target is closer than 1.2R; swing time exit at
  `market.flat_by(last session)`; one exit order: an intraday SL sell modified into the target, a swing GTT
  OCO, no SL-M); tests check both (mocks rebuilt offline 2026-11-24 by the final check to match).
  Every mock pick carries `"eligible"` and `"ineligible_reason"` by the engine's rule (positive `ev_r`,
  reward:risk >= 1, odds counting the fill p_hit x p_fill >= 0.10, §5): `best` is eligible, alternatives may not be, and the no-result
  sample's closest candidates are all `"eligible": false`.
- `/api/ticker` (added 2026-11-24 for the top strip, read-only, no input):
  `{"generated_at", "as_of": "YYYY-MM-DD", "as_of_time"?: iso, "intraday": bool, "delayed": true,
  "universe": "nifty50", "indices": [{"name": "NIFTY 50", "last", "prev_close", "change", "change_pct",
  "as_of", "provider", "spark": [last 40 closes], "candles": [{"d","o","h","l","c"}], "live": bool}],
  "movers": [{"symbol", "last", "prev_close", "change_pct", "as_of"}] (NIFTY 50 list order),
  "breadth": {"advances", "declines", "unchanged", "of"}, "providers": [...], "state", "notes": [...],
  "mock": bool}`. Real mode: `data.index_series("NIFTY 50", "1d")`; constituents from one NSE bhavcopy
  (`data.latest_bhavcopy()`), or from `data.get_many(..., "1d")` under `$NSETRADER_FIXTURES`, when the
  bhavcopy fails, or while the index's daily bar is still forming (`live`, so every row is from the
  same moment). The bhavcopy's PREV_CLOSE is unadjusted on a split / bonus day, so a share-count change of 20% or
  more (`heatmap.share_changes`) takes the previous close from the adjusted daily bars, or leaves the row out with
  a note (`ticker_adjust_splits`, 2026-12-02). Cached in the server for 2 minutes during a session, 15 minutes otherwise; 502 when
  nothing can be built. Mock mode: `ticker_open.json` for `?state=open` (the intraday sample's
  10:12 moment: 15 stocks with 5-minute fixtures), else `ticker.json` (the 23 Nov close);
  `app/mock/build_ticker.py` rebuilds both from `tests/fixtures/market` through the server's own code.

## 7. UI

Single page, no build step, works offline except for market data. A trading-terminal look with a
**dark and a light theme of equal quality** (changed 2026-11-24, was "dark by default"): the default
follows the OS (`prefers-color-scheme`, also without JS); a visible Light / Dark switch in the top bar
overrides it and is remembered in localStorage (wrapped in try/catch; `?theme=` previews without
saving). Colour roles: green / red only for up / down, target / stop and gains / losses; blue for the
action, the entry line and focus; text >= 4.5:1 and marks >= 3:1 on their surface in both themes.
Responsive down to 360 px wide with no horizontal scroll; keyboard accessible; `aria-live` progress;
`prefers-reduced-motion` stops every animation (the tape becomes a static, scrollable row that keeps
its edge fade and is not a tab stop). The colour-token pairs are checked by `tests/test_server.py`.

- **Ticker strip** (above the top bar, added 2026-11-24; `/api/ticker`): the NSE status pill, NIFTY 50
  last value and change (arrow + colour + sign) with a sparkline, NIFTY 50 breadth (up / down), and a
  slowly scrolling tape of the constituents' last price and % change (paused on hover), labelled
  "Close <date>" or "Delayed · HH:MM IST" (also on phones, next to the tape). It wraps onto two rows
  on phones. Without data it says so with the server's `notes`.
- **Top bar:** product name (candlestick mark), live IST clock, next open, and during a session a
  "Flat by HH:MM" countdown (the session's `flat_by`: 15:05 for sessions 2026-08-03 to 2026-12-04, 15:15 from 2026-12-07). Data-source chip (for example "Moneycontrol,
  delayed"); the Light / Dark switch. Sticky on desktop; it scrolls away on phones.
- **Inputs:** capital with Indian grouping as you type and presets (₹25k, ₹50k, ₹1L, ₹5L); target %
  with a slider and presets (1, 2, 3, 5, 10); period as a segmented control (Intraday, 2 days,
  1 week, 2 weeks, 1 month, 3 months, custom sessions); **max loss you can take** as a main input in
  rupees with Indian grouping (e.g. ₹30,000) and a ₹ / % toggle (default 1% when empty); advanced:
  universe (NIFTY 50/100/200/500, custom list of `.NS` symbols). One primary button: "Find the best stock".
  The rupee fields keep a decimal point and accept `30k`, `5L`, `2.5 lakh`, `1cr` (`app/static/money.js`,
  the forms `picker.parse_money` takes): plain digits are regrouped as you type, anything else is left
  as typed, shown as understood when you leave the field ("30k" becomes "30,000") or flagged as a field
  error; text is never silently reduced to its digits. On desktop the form panel is sticky and fits the
  window (it scrolls inside itself) with the button pinned at its bottom; every result also has a
  "Change inputs" button.
- **Exit plan panel** on the best-pick card (and on an alternative or closest candidate when it is the
  focus): the numbered `exit_plan.steps`, with the target, stop, time exit and breakeven / trailing rule
  (each with its price or time), plus "worst case ₹X including charges = Y% of your ₹Z risk budget".
  A max loss above 10% of capital shows a warning chip under the input before the search runs.
- **Progress:** stages Universe, Prices, Setups, Simulation, Ranking, with a bar and the current symbol.
  A stage reported as one step (`total` <= 1, e.g. "Ranking · 0 of 1" while NSE events are checked)
  shows a moving stripe instead of a frozen 0 %; a note says the first scan of the day takes about a
  minute for NIFTY 200 and later scans a few seconds.
- **Best pick card:** symbol, name, sector, setup badge; big Entry / Stop / Target numbers with % from
  entry; Duration ("about 3 sessions, by Fri 27 Nov" or "about 1h 15m, by about 11:40 IST"); the
  probability of target first within the period as the one hero figure, with a segmented outcome bar
  (target first / neither / stop first) instead of a ring, because the data-viz rules used for the UI
  rule out donuts for part-to-whole; reward:risk;
  a price ladder (stop, entry, target on one scale with the last price marked) carrying reward:risk;
  position, led by which limit set the size in plain words ("Size set by your capital" / "Size set by
  your ₹30,000 risk", or the skip reason), then qty, capital used, profit at target net of charges,
  return on capital, charges, capital left free, and a bar of the loss at the stop against the budget;
  realism meter; "Why this stock" signal checklist; warnings.
  Order (2026-11-24, the answer first): head, Entry / Stop / Target / Duration, a one-line summary
  ("Buy 180 shares · Worst case ₹29,918 (99.7% of ₹30,000) · 58% chance of target first · By Thu 26 Nov"),
  odds and position side by side, the exit plan, the price ladder, realism, why. On phones the last
  price is a small inline line, a long stop basis is clamped to two lines ("Show more"), and the scan
  details and data notes move below the cards. A next-session plan puts its day on every time ("until
  Wed 25 Nov, 14:30 IST", "by about 10:25 IST on Wed 25 Nov", time exit "Wed 25 Nov, 15:05 IST"); every
  clock time says IST. Once `entry.valid_until` (a swing date: its 15:30 close) or a live session's
  flat-by has passed, the card says "Entry window closed ...", the entry reads "Window closed" and the
  levels dim; a live intraday result older than 5 minutes says how old its prices are.
  A pick with `"eligible": false` is marked everywhere it appears: a "Not recommended" badge and a
  ribbon with the reason on its card (and on a copied plan), a flag on its row.
- **Chart:** Lightweight Charts candlesticks (green hollow = up, red filled = down) + volume tinted the
  same way + EMA20/50/200 (amber / magenta / teal) and VWAP (neutral) for intraday, price lines for
  entry (blue), stop (red), target (green) and the chart target (grey, dotted); the legend buttons
  show / hide each line, and EMA 200 starts hidden on 5-minute charts so no more than three coloured
  lines are on screen (the overlay colours pass the dataviz all-pairs check with the entry blue in both
  themes); 1D / 5m toggle; a table view of the last 20 bars; TradingView attribution kept.
- **Alternatives:** ranks 2 to 5 as rows (symbol, setup, entry/stop/target, p_hit, ETA, R:R) in the
  picker's order; choosing one makes it the focus card and chart (focus moves to its heading). The
  setup label wraps to two lines (full text in its title). The copy explains the ranking: a pick needs
  a positive expected value, reward:risk of at least `inputs.min_rr` (1) and a 10% chance counting the fill
  (a buy-stop's odds read "if the entry fills" on the card, the summary and a copied plan, with
  `probability.target_first_overall` beside them; the row label says "if filled" on phones); those that
  pass are ranked by the chance of the target first (weighted by the fill odds), then EV and setup.
- **Chart failure:** the subtitle names the requested interval, the entry / stop / target keys stay in
  the legend, the table says there are no bars, and the message (no local paths) has Retry and
  "Back to 1D" / "Try 5m"; clicking the pressed interval again retries.
- **Empty and error states:** market holiday, data provider down (and which fallback was used), no
  setup meets the target (show the closest and the realistic %), bad input. The empty page also shows
  the last 30 NIFTY 50 daily candles from `/api/ticker` with a hover read-out.
  - *Data provider down* (`scanned.with_data == 0`): an error card "Market data unavailable" with
    `data.notes`, the provider status and Retry; no target-% wording.
  - *No pick* (`best` null): the title names the period ("today", "on Wed 25 Nov", "in 1 week"), the
    engine's `no_pick_reason`, the realistic % of the closest candidate (`alternatives[0]`, the one the
    reason names), a suggestion, and actions: "Try X% instead" (only when that target still gives the
    closest candidate reward:risk >= the minimum), "Try <longer period> instead" (swing) or "Try a
    2-day swing instead" (intraday). With no setup at all (`scanned.with_setup == 0`) the title is "No
    intraday setup right now" / "No setup in ..." with "Search again" (live intraday also "Search again
    in 5 min", a visible, cancellable countdown). The closest candidates follow as rows and the first
    one's full card, each marked "Not recommended: <reason>".
- **Footer:** the disclaimer, "intraday trades are flat by <the session's flat-by> IST" (15:05 for
  sessions 2026-08-03 to 2026-12-04, 15:15 from 2026-12-07; from `/api/status`), long by default (intraday
  shorts only when asked), no leverage.
- **Live check on every pick** (phase 2, 2026-12-01; docs/design/livecheck.md, app/README.md): a badge from
  `live_check.badge` (tone good / warn / bad / neutral / muted, the reason as its tooltip) with "as of HH:MM IST,
  provider, delayed" and the score, plus an expandable list of the same-day `signals` (+ for, - against, · info).
  "Re-check now" on the card and "Re-check all" in the meta strip call `POST /api/livecheck {picks, mode, horizon}`
  and redraw the card and the rows without reloading the chart. An invalidated pick gets a red ribbon, dimmed
  levels and a dimmed, struck-through row with the reason; the best pick invalidated by a re-check puts a banner
  above the cards. The page never re-ranks and never changes a probability.
- **In the news** (per pick): "In the news · The Economic Times" with the headline count of the last 7 days, the
  mean reading, the latest 3 with sentiment chips, and an engine chip ("Gemini · model", or "word-list fallback:
  <reason>").
- **Tabs and routes:** four tabs with hash routes: "Find a trade" `#find`, "Analyze a stock" `#analyze`, "News"
  `#news` (`static/news.js`: `GET /api/news` market mood with the risk label and score on a diverging bar, themes,
  sector tilts per NSE sectoral index, world and India headline columns; the news-based ideas as a
  `POST /api/news-picks` job with the Find inputs, each idea's news reason beside the picker's own card or a
  compact card saying why there is no trade plan) and "US stocks · US only" `#us` (`static/us.js`: dollars, ET with
  IST, the NYSE clock from `GET /api/us-status`, `POST /api/us-pick` as a job; docs/design/us.md). A hash route
  never jumps to an element. Demo URLs (mock server): `?demo=news`, `?demo=us`, and `&recheck=1` on any demo
  (e.g. `?demo=intraday&recheck=1` runs "Re-check all" at once: the mock re-check invalidates BAJAJ-AUTO.NS and
  TCS.NS).
- **Shorts and zones (phase 3, contract only so far):** the side control, the "SHORT · intraday (MIS)" chip, the
  zone bands and the zone-status chip follow [shorts-zones.md](design/shorts-zones.md) §1 and §7: a short's target
  is BELOW its entry, so it is never coloured like a long's gain without its label.

## 8. Skills (`.claude/skills/trader-*`)

The pack keeps its shape (each skill: `SKILL.md` + one script, files under `trader/`), converted to
NSE. Scripts import `nsetrader` (§4) for the clock, calendar, symbols, TLS and data instead of their
own NYSE code. Everything user-facing says IST, ₹, NSE, `.NS`.

| skill | change |
| --- | --- |
| trader-scanner | universe = NIFTY lists / EQUITY_L via `symbols.universe`; ORB 09:15-09:30; daily setups; `.NS` |
| trader-news | headlines for `.NS` from one source, The Economic Times (`nsetrader.newsfeed`; the multi-outlet Google News search only with `--sources ...,google`), NSE corporate announcements as official filings instead of SEC 8-Ks; IST |
| trader-entry | 09:15 open, 15-minute ORB, NSE holidays, no early closes, data via `nsetrader.data` |
| trader-exit | `flat_by` default 15:15; tick rounding via `market.round_to_tick`; IST |
| trader-timemachine | 75 five-minute slots, horizon to 15:15, IST, `.NS` |
| trader-risk | `.NS` ticker check, entry window 09:30-14:30, flat-by 15:15, ₹ limits, MIS/CNC, NSE hours |
| trader-budget | ₹ sizing, Indian charges via `costs`, order JSON in the Indian broker's shape (research) |
| trader-broker | Indian broker connector (research: Zerodha Kite MCP or equivalent), paper by default, same three gates |
| trader-alerts | NSE hours and holidays, opening bell 09:15, flat-by 15:15, quotes via `nsetrader.data` |
| trader-analyst | NSE financial results if reachable; otherwise clearly marked US-only |
| trader-pelosi | US Congress only; marked as not applicable to NSE, unchanged otherwise |
| trader-pick (new) | `/trader-pick`: capital, percentage, period and risk (₹ or %) -> runs `python3 -m nsetrader pick --json` from PROJECT_ROOT (`pick.py` in the skill folder is the same command from anywhere), explains the result, can write `trader/plan.json` (`--write-plan`) for the rest of the pack; `--side long\|short\|both` (intraday shorts only, 2026-12-01) |

**Intraday shorts in the pack (2026-12-01, [shorts-zones.md](design/shorts-zones.md) §8).** A short plan.json
(`picker.plan_json` of a short pick) has `"side": "sell"`, `"direction": "short"` (long plans: `"direction":
"long"`), `"product": "MIS"`, the stop above the entry and the target below, plus `entry_limit`, `stop_limit` and
`zones`. trader-budget sizes it into ONE order in Kite's shape: the SELL entry now, ONE SL BUY stop after the fill,
the target and the flat-by as modifies of that stop (`"position_side": "short"`, `plan.direction` "short", which
trader-risk and trader-broker add to `PLAN_FINGERPRINT_KEYS`). trader-risk passes a short only as an intraday MIS
order with its SL BUY stop above the entry, within the max loss (sell limit to the stop's buy limit, both legs'
charges), inside 09:30-14:30 and before the flat-by; a CNC or swing short is always blocked. trader-broker tickets
it as a "SHORT SALE", paper-trades it in the falling direction and writes BUY-side protect / target / flatten
tickets. trader-entry, trader-exit and trader-timemachine stay long only (exit.py show and the time machine refuse
a short plan in plain words); trader-alerts `--from-plan` does not read `direction` yet (set a short's alerts by
hand).

`trader/config.json` defaults for India: `"currency": "INR"`, `"flat_by": "15:15"`,
`"no_entries_before": "09:30"`, `"no_entries_after": "14:30"`, `"paper": true`, `"broker": "paper"`.

Hand-off files keep every US key with its meaning; skills only add keys. `trader/watchlist.json`
(trader-scanner) and `trader/entry.json` (trader-entry) add `"currency": "INR"`, `"exchange": "NSE"`,
`"timezone": "IST"` (entry.json also `"product": "MIS"`, `"flat_by"` = `market.flat_by(date)`,
`"entry_window"`, `"close_time"`); their timestamps (`created_at`, `checked_at`) are ISO 8601 with
`+05:30`; `source` is the provider that served the bars; `entry.json["time"]` stays `"9:45 AM"` style
(IST) because trader-exit parses it. A trigger counts only when its bar closes inside the half-open
entry window (09:30 <= close < 14:30, never at or after the flat-by). Full key lists:
`docs/skills/trader-scanner.md`, `docs/skills/trader-entry.md`.

`trader/plan.json` from `python3 -m nsetrader pick --write-plan` (`picker.plan_json`, the best pick)
has every trader-exit key (`docs/skills/trader-exit.md`) with `"created_by": "trader-pick"`,
`"stop_rule": "price"`, `"product"` `"MIS"` or `"CNC"`, `"interval"` `"5m"` (intraday) or `"1d"` (swing),
`"date"` = the session (intraday) or the first session of the swing period, `"flat_by"` =
`market.flat_by` of that session (intraday) or of the swing's last session; live intraday plans set
`"entry_time"` (the signal bar's close, `"10:15"`) and `"entry_bar"` (09:15 = bar 0) so
trader-timemachine can replay them, an opening-range breakout is `"setup": "orb"` with its
`"opening_range"`; next-session and swing plans leave `entry_time` / `entry_bar` / `opening_range` null.
Added keys: `mode`, `next_session_plan`, `provisional`, `setup_id`, `setup_label`, `entry_type`,
`entry_instruction`, `valid_until`, `hold_until` (the last session of the period), `time_exit`, `trail`,
`exit_steps`, `qty`, `risk_budget`, `risk_budget_source`, `max_loss`, `max_loss_net`,
`profit_at_target_net`, `capital`, `probability`, `duration`, `source`, `tick_ref_close` (the previous
month-end close that sets the month's tick, §4.2). For swing plans the time exit is
on `hold_until`. A **swing plan** is one with `product` CNC, `mode` swing, `interval` 1d, or a `hold_until`
after its `date` (decided 2026-11-24, k6): trader-alerts `add --from-plan` writes its stop and target
rules with `"date"` = the first session and `"until"` = `hold_until` (watched every session in between;
only a quote from a session in that range rings them) and one time rule `<code>-time-exit` on
`hold_until` at `time_exit.at` (else `market.flat_by(hold_until)`), never a flat-by on the entry day;
trader-exit `show` prints it as a CNC swing (first session to `hold_until`, daily bars, a "Time exit"
line); trader-timemachine refuses it in plain words ("replays day trades only") and points to the pick's
own simulation. Alert rules from a plan carry `"product"` (MIS / CNC) so a ring says what to do: an MIS
target is a modify of the stop the user sends now (trader-broker `ticket.py target`; nothing rests at
Kite), an MIS stop is the SL sell placed after the fill, a CNC stop or target is the GTT OCO's leg. Rule
ids are shell-safe (`&` dropped: `M&M.NS` gives `mm-plan-stop`).

`trader/orders.json` (trader-budget -> trader-risk -> trader-broker; added 2026-11-24 so the three skills
and anything that reads the order agree; full key lists in `docs/skills/trader-budget.md`,
`trader-risk.md`, `trader-broker.md`): the US document and order keys are kept with NSE values
(`symbol` `.NS`, `qty` whole shares as a string, `type` `"limit"`/`"stop_limit"`, `order_class`
`"bracket"` = entry plus protective legs, `take_profit_limit_price` / `stop_loss_stop_price` /
`stop_loss_limit_price` as rupee strings, `why`, `plan`; `created_at` is IST ISO). Each order adds the
Zerodha Kite fields of the call to make now (`docs/research/brokers-india.md` §3.4: `variety`, `exchange`
"NSE", `tradingsymbol` = `symbols.nse_code`, `transaction_type`, `quantity` (int), `product` MIS/CNC,
`order_type` LIMIT/SL (never MARKET or SL-M without `market_protection`), `price`, `trigger_price`,
`validity`, `tag` `tr<YYMMDD><NN><role>`, `mode`, `tool`, `legacy_tool`) and `legs`
(`[{"role","when","tool","legacy_tool","args"}]`: MIS entry -> stop (SL sell after the fill) -> target
and flatten (modifies of that stop); CNC entry -> `gtt_oco`). Prices are tick-rounded (buy up, stop /
stop limit / target down) and the size is worked out from the buy limit to the stop's limit with both
legs' charges (`costs.size_position`). The order's `plan` block (notes, never sent to Kite) carries the
plan's `entry`, `stop`, `target`, `flat_by`, `product`, `date`, and since 2026-11-24 `valid_until`,
`hold_until`, `mode`, `provisional`, `next_session_plan` and `budget` (the budget it was sized with). The
fingerprint trader-risk records (identical in trader-broker) covers the US keys, the Kite keys, `legs`,
`flat_by`, `style` and those plan keys (`PLAN_FINGERPRINT_KEYS`), so an order edited after its PASS is not
READY; `why` and the other plan notes are left out.

**An entry is only good while its plan is** (added 2026-11-24). trader-budget refuses to size, and
trader-risk blocks, an entry when: an intraday (MIS) plan is for another session (trader-risk: the
order's `plan.date`, else the orders file's `created_at`); now is at or past an intraday `valid_until`
time; a swing (CNC) order would reach NSE (today, or an AMO's session: the next trading day, or today
before 09:15) after the plan's `valid_until` date (else its `date`) or `hold_until`; the plan is
provisional (`provisional`, or `next_session_plan` on MIS: the levels wait for the 09:15-09:30 opening
range, re-run the pick after 09:30); or a fresh price (prices.json / quote, under 15 minutes old; with
NSE shut, a price from the last completed session) is at or below the stop trigger ("stopped out") or at
or above the target. trader-risk also blocks an entry whose NSE code is not in `symbols.universe("all")`
(an exit only warns), prints the worst-case reward:risk (limit to target vs limit to the stop's limit)
with a warning under `min_reward_risk`, and, with no config budget and no portfolio, checks against the
order's `plan.budget`. trader-broker shows an entry READY only while that still holds (and, for MIS,
before `no_entries_after`); its yes must name nothing but this order (no other NSE code or `.NS` / `.BO`
symbol, every number one of its amounts, no contradicting side, product or type word), with one order in
the batch too. A paper AMO is never filled when placed: it rests for its session and is cancelled only
after that session's close. Config money limits are rupees under `max_loss_per_trade`, `max_daily_loss`,
`max_order`, `min_order` (the US `*_usd` names are still read as rupees), plus `risk_pct`, `product`,
`entry_buffer_pct` (0.1), `stop_limit_gap_pct` (0.25), `stop_order_type` ("SL"); `max_orders_per_day`
defaults to 20. There is no pattern-day-trader rule on NSE (`pdt_guard` is ignored). Paper trading
(`"paper": true`) never calls a broker tool: trader-broker fills approved orders in
`trader/state/paper.json` from delayed `nsetrader.data` prices and writes the fills to
`trader/state/broker.json` and `trader/portfolio.json` like live fills (a new `portfolio.json` starts from the
config's `budget`, else the order's `plan.budget`, the same fallback trader-risk uses; added 2026-11-24 after
the end-to-end run, where the first paper fill without a config failed). Without a `trader/config.json`,
trader-budget's lines say "the default" (the plan's capital, 1% of it per trade), never "your config".

## 9. Testing

- `python3 -m unittest discover -s tests -t .` must pass offline. Fixtures are real data captured once
  (`tests/fixtures/`), with the capture command in a comment.
- `tests/test_server.py` also runs `app/static/money.js` under JavaScriptCore (`jsc`, when present) for
  the rupee-field parsing, checks the colour-token contrast pairs of `styles.css` in both themes, the
  keep-alive request-smuggling guard, and that the mock picks follow the recommendation rule.
- Live checks: `NSETRADER_LIVE=1 python3 -m unittest ...`.
- **Market fixtures and the `fixture` provider.** `tests/fixtures/market/` holds real Moneycontrol data
  captured on 2026-11-24 with `python3 -m nsetrader capture ...` (exact commands in its README.md):
  daily bars 2024-11-21 .. 2026-11-23 for the 50 NIFTY 50 stocks and `NIFTY 50`, and 5-minute bars
  2025-11-24 .. 2026-11-23 (246 sessions) for RELIANCE, HDFCBANK, ICICIBANK, INFY, TCS, SBIN,
  BHARTIARTL, AXISBANK, KOTAKBANK, LT, ITC, M&M, BAJFINANCE, TATASTEEL, BAJAJ-AUTO and `NIFTY 50`.
  Engine tests set `NSETRADER_FIXTURES=<dir>[<os.pathsep><dir>...]` (relative paths resolve against
  the project root) plus `NSETRADER_NOW`, and call `data.get_series` / `get_many` / `index_series` /
  `quote` as usual:
  - files are `<dir>/<SYMBOL>_<interval>.json[.gz]` holding `Series.to_dict()`; the name is
    `data.fixture_filename(symbol, interval)` (`M&M.NS_5m.json.gz`, `NIFTY_50_1d.json.gz`); the bare
    code (`TCS_1d.json`) and URL-encoded (`M%26M.NS_1d.json`) names are accepted too;
  - only bars that have **ended** by `now_ist()` are returned, so `NSETRADER_NOW="2026-11-20 11:02"`
    replays that session up to the 10:55 bar, and the daily series ends on 19 Nov (no look-ahead);
  - a missing interval is resampled from a finer file (5m -> 15m / 60m / 1d);
  - the file's symbol and interval must match; a missing file raises `DataError` naming the file
    expected; nothing touches the network. Write new fixtures with `data.write_fixture(series, dir)`.
  Raw provider answers for the parser tests are in `tests/fixtures/data/` (README there).
- Pin the clock with `NSETRADER_NOW` in tests. Cover: holidays (24-Nov-2026 is closed, 15-Jan-2026
  is closed), weekends, 09:14/09:15/14:30/15:15/15:30 boundaries, `.NS` round trips including
  `M&M.NS` and `BAJAJ-AUTO.NS`, tick rounding directions, no look-ahead in detectors, deterministic
  simulation, the JSON shapes above.

## 10. Stock analysis tab and SMC (added 2026-11-24)

The user types a company name and gets one page: price, an honest **upside-probability table**,
technical analysis **including Smart Money Concepts (SMC)**, fundamentals, news, and what the "big
people" are doing (broker calls with targets, FII/DII/MF/promoter holdings, pledges, bulk/block deals,
insider and SAST filings), rolled into a verdict. SMC is also added to the first screen (§10.7).

Research behind every rule here (read the section you implement before coding):
`docs/research/stock-data-sources.md` (what works from this network, terms of use, fixtures in
`tests/fixtures/stock/`), `docs/research/smc-spec.md` + `docs/research/smc_prototype.py` (exact SMC
rules, parameters, drawing, measured evidence), `docs/research/stock-analysis-method.md` (probability
method V, calibration, fundamentals rubric, news scorer, broker-call extractor, verdict weights, exact UI
wording). The method study's scratch code and 12-year data are in `/tmp/sa/` (may vanish on reboot;
copy what you need into the repo, never the raw data).

### 10.1 Non-negotiable honesty rules

- Upside probabilities come from **method V** (volatility-scaled pooled history, method doc §1) only.
  SMC, news, fundamentals, broker calls and deals **never change a probability**: the research found
  no measurable edge for SMC (21,499 stock-days, 12-year check) and the other pillars cannot be tested
  yet. They feed the verdict and are shown beside the odds.
- Every probability is shown as "about N%" with the horizon, the method in one line, and the base
  rate for context (e.g. "a typical NIFTY 50 stock: about 16% for +5% within a week"). Never "will".
- "Upside at confidence": for c = 80/50/20%, the X with P(touch +X% within H) = c.
- Data-source terms: NSE-derived data and news headlines are the primaries. Do not add new
  Moneycontrol endpoints for this tab (its terms forbid automated extraction); price bars keep using
  the existing data layer. No paywalled/locked fields (e.g. Moneycontrol Pro target prices).
- SMC text always carries: "SMC levels are descriptive. On NSE history they did not improve the odds
  of a rise beyond chance (see docs/research/smc-spec.md)."

### 10.2 Modules

NSE's website API (2026-12-03): every automated request to `www.nseindia.com/api/` now answers HTTP 403 (Akamai bot
protection; checked from the Mac and from Vercel), while NSE's archive files (bhavcopy, market-cap, 52-week, index
closes, bulk / block deals) still answer. The app does not try to get round the protection. The owner chose: quarterly
results fall back to StockAnalysis (S&P Global data, `nsetrader.saresults`, `NSETRADER_RESULTS_FALLBACK=stockanalysis`
by default, `none` to turn it off) only when NSE refuses; a bank, NBFC or insurer is shown without a score (its rubric
needs NSE's NPA / capital / solvency facts); shareholding, pledges, corporate actions and NSE filings in the news are
marked unavailable with the reason ("NSE refuses automated requests to its website, HTTP 403"). A host that still
answers 403 after the session re-primed its cookies is not asked again for 30 minutes (`net.REFUSED_S`; later calls fail
at once with the same 403): before that, each refusal cost a re-prime and a retry, several times per analysis, and the
news block ran past its 30 s budget on Vercel.

```python
nsetrader/smc.py          # port of docs/research/smc_prototype.py: causal Engine.step bar by bar
def analyze_series(series, timeframe) -> dict      # state + events + zones for one timeframe
def multi_timeframe(symbol, *, daily=None, now=None) -> dict   # 1d, 60m (from 15m), 15m
def state_features(state) -> dict                  # the 22 numeric features (descriptive only)
def drawables(result, *, max_items=40) -> list     # boxes/lines/markers for the chart (spec §9, App. A)

nsetrader/odds.py         # method V
def odds(series, *, horizons=("1d","1w","2w","1m","3m"), thresholds=None, query=None) -> dict
def upside_at_confidence(atr_pct, horizon, c) -> float
# tables: nsetrader/data/excursion_tables.json (built by scripts/build_excursion_tables.py from
# ~500 NIFTY 500 daily series; refresh yearly; document the survivorship caveat)

nsetrader/fundamentals.py # NSE XBRL results (reuse trader-analyst's code, do not duplicate it),
                          # derived valuation, shareholding (SHP XBRL), pledge, sector P/E, 0-100 rubric
def fundamentals(symbol, *, now=None, timeout=60) -> dict

nsetrader/newsscore.py    # headlines (reuse trader-news fetchers) + NSE announcements, lexicon
                          # sentiment, same-story clustering, event tags, upcoming events
def news(symbol, *, days=30, now=None) -> dict
nsetrader/bigmoney.py     # broker calls from headlines (extractor in method doc §4), consensus of
                          # extracted calls, shareholding changes QoQ, pledge, bulk/block deals (latest
                          # session + the app's own daily log in .cache/deals/), PIT, SAST, FII/DII flows
def big_money(symbol, *, news_items=None, shareholding=None, now=None) -> dict

nsetrader/search.py       # name -> .NS: equity_list.csv + alias table (zomato->ETERNAL, hul->HINDUNILVR,
                          # sbi->SBIN, lic->LICI, airtel->BHARTIARTL, tata motors->TMPV and TMCV, ...)
def search(query, *, limit=8) -> list[dict]        # [{"symbol","name","industry","match","score"}]

nsetrader/outlook.py      # levels by time frame (method V) and the long-term record; no network, shared with
                          # the Holdings tab (§10.11)
def levels(daily, *, avg_price=None, resistance=None) -> dict
def long_term(daily, index, *, fund=None, analysts_text=None) -> dict

nsetrader/analyze.py      # orchestrator
def analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None) -> dict   # §10.3; horizon general, 1d-5y (§10.12)
```

Each pillar module fails soft: on a data error it returns its block with `"available": false` and a
plain reason; `analyze` still returns everything else. Cache per source (XBRL forever, lists 6 h,
news 30 min, SHP 1 day) through `nsetrader.net`. Stages for `progress`: Search, Prices, Technical,
SMC, Odds, Fundamentals, News, Big money, Verdict.

### 10.3 `analyze()` result (also `GET /api/job/<id>` -> `result` for an analysis)

```json
{
  "ok": true, "kind": "analysis", "generated_at": "2026-11-24T10:00:00+05:30",
  "query": "reliance", "symbol": "RELIANCE.NS", "name": "Reliance Industries Ltd.", "industry": "Oil Gas & Consumable Fuels",
  "isin": "INE002A01018", "alternatives": [{"symbol": "...", "name": "..."}],
  "price": {"last": 1351.2, "prev_close": 1360.1, "change": -8.9, "change_pct": -0.65, "as_of": "...",
            "high_52w": 1420.0, "low_52w": 1115.0, "from_52w_high_pct": -4.8, "provider": "moneycontrol"},
  "market": { "...": "market.session_status()" },
  "odds": {
    "available": true, "method": "volatility-scaled pooled history (method V)", "atr_pct": 1.62,
    "horizons": [{"key": "1d", "sessions": 1, "label": "1 day"}, {"key": "1w", "sessions": 5, "label": "1 week"},
                 {"key": "2w", "sessions": 10, "label": "2 weeks"}, {"key": "1m", "sessions": 21, "label": "1 month"},
                 {"key": "3m", "sessions": 63, "label": "3 months"}],
    "touch_up":   {"1w": [{"pct": 1, "p": 0.71, "band": [0.69, 0.73]}, {"pct": 5, "p": 0.155, "band": [0.14, 0.17]}]},
    "close_up":   {"1w": [{"pct": 5, "p": 0.06}]},
    "touch_down": {"1w": [{"pct": 5, "p": 0.13}]},
    "confidence_upside": {"1w": {"80": 0.8, "50": 2.0, "20": 4.4}},
    "query": {"pct": 5, "horizon": "1w", "p_touch": 0.155, "p_close": 0.06,
              "text": "About 16% chance of touching +5% (₹1,418.80) within 1 week; about 6% of closing the week at or above it."},
    "base_rate": {"label": "a typical NIFTY 50 stock", "touch_5pct_1w": 0.162, "upside_80_1w": 0.7},
    "calibration": {"brier_skill_pct": {"touch_3pct_1w": 6.2, "touch_5pct_1w": 7.9}, "years": "2014-2026",
                    "note": "When this method said 80%, it happened 79.9% of the time (1 week, 12 years)."},
    "notes": ["..."]
  },
  "technical": {"available": true, "score": 62, "label": "Bullish", "trend": "up",
                "signals": [{"name": "Trend", "value": "...", "ok": true}], "indicators": {"rsi14": 58.2, "adx14": 24.1, "ema20": 0, "ema50": 0, "ema200": 0, "atr14": 0},
                "levels": {"support": [{"price": 1320.0, "basis": "..."}], "resistance": [{"price": 1420.0, "basis": "..."}]},
                "setups": [{"id": "pullback_ema20", "label": "...", "entry": 0, "stop": 0, "ta_target": 0}], "summary": "..."},
  "smc": {"available": true, "bias": {"combined": "bullish", "1d": "bullish", "60m": "neutral", "15m": "bearish"},
          "timeframes": {"1d": {"structure": "...", "last_event": {"type": "CHoCH", "dir": "up", "time": "...", "level": 0},
                                "zones": {"bullish_ob": [], "bearish_ob": [], "bullish_fvg": [], "bearish_fvg": []},
                                "liquidity": {"buy_side": [], "sell_side": []}, "premium_discount": {"zone": "premium", "eq": 0, "range": [0, 0]},
                                "recent_sweep": null}},
          "drawables": {"1d": [], "60m": [], "15m": []}, "summary": "...",
          "evidence_note": "SMC levels are descriptive. On NSE history they did not improve the odds of a rise beyond chance."},
  "fundamentals": {"available": true, "score": 80, "coverage": {"points": 85, "of": 100}, "label": "Strong",
                   "quarters": [{"period": "Q2 FY27", "revenue_cr": 0, "ebitda_cr": 0, "net_profit_cr": 0, "eps": 0, "rev_yoy_pct": 0, "profit_yoy_pct": 0}],
                   "ttm": {"revenue_cr": 0, "net_profit_cr": 0, "eps": 0},
                   "valuation": {"pe": 22.3, "pb": 1.9, "eps_ttm": 60.68, "bvps": 697.9, "roe_pct": 8.7, "de": 0.41,
                                 "mcap_cr": 1828246, "div_yield_pct": 0.44, "sector_index": "NIFTY OIL & GAS", "sector_pe": 9.84},
                   "shareholding": {"as_of": "2026-09-30", "promoter": 50.44, "fii": 16.67, "dii": 21.72, "mf": 10.31,
                                    "retail": 7.24, "pledged_pct": 0.0, "history": [], "qoq": {"fii": 0.4, "dii": -0.2, "promoter": 0}},
                   "reasons": ["..."], "warnings": ["..."], "links": [{"label": "Q2 FY27 results (XBRL)", "url": "..."}]},
  "news": {"available": true, "score": 58, "label": "Mildly positive", "stories": 9,
           "items": [{"title": "...", "source": "...", "url": "...", "published": "...", "sentiment": 0.6, "tags": ["order win"], "story": 3}],
           "upcoming": [{"date": "...", "event": "Board meeting: results"}], "summary": "..."},
  "big_money": {"available": true, "score": 64, "label": "Supportive",
                "broker_calls": [{"broker": "JPMorgan", "rating": "Overweight", "stance": "buy", "target": 1675.0, "upside_pct": 24.0,
                                  "date": "...", "title": "...", "url": "..."}],
                "consensus": {"n": 10, "buy": 8, "hold": 1, "sell": 1, "median_target": 1690.0, "upside_pct": 25.1, "window_days": 30,
                              "note": "From headlines in the last 30 days, not a full analyst consensus."},
                "holdings_change": {"fii_qoq": 0.4, "dii_qoq": -0.2, "mf_qoq": 0.1, "promoter_qoq": 0.0, "pledged_pct": 0.0},
                "deals": [{"date": "...", "kind": "bulk|block", "client": "...", "side": "buy|sell", "qty": 0, "price": 0}],
                "deals_coverage": "latest session plus the app's own log since <date>",
                "insider": [], "sast": [], "fii_dii_market": {"date": "...", "fii_net_cr": 5672.99, "dii_net_cr": -2760.12},
                "reasons": ["..."]},
  "outlook": {"available": true, "note": "...",                       // §10.11; after "analysts" (§10.10)
              "levels": {"available": true, "atr_pct": 2.2, "levels": [{"horizon": "1w", "label": "1 week", "up_50_pct": 2.1,
                         "up_50_price": 1379.5, "up_20_pct": 4.4, "up_20_price": 1410.1, "down_50_pct": 1.8, "down_50_price": 1326.4}],
                         "text": "Half of similar past cases touched ...", "reasons": [{"tone": "info", "text": "..."}],
                         "back_to_cost": null, "note": "..."},
              "target_reach": {"pct": 14.0, "price": 1540.1, "p": {"1w": 0.01, "2w": 0.03, "1m": 0.09, "3m": 0.32},
                               "base": {"3m": 0.27}, "within": null, "text": "The median target ..."},
              "long_term": {"label": "Mixed record", "summary": "Mixed record: 1 of 6 measures favourable, 1 unfavourable.",
                            "favourable": 1, "unfavourable": 1, "measures": 6,
                            "reasons": [{"tone": "good|warn|info", "counted": true, "text": "Fundamentals 68 of 100 (Fair), ..."}],
                            "note": "..."}},
  "verdict": {"label": "Bullish", "agreement": 68, "horizon": "1w",
              "pillars": {"technical": {"score": 62, "weight": 0.55}, "news": {"score": 58, "weight": 0.20},
                          "big_money": {"score": 64, "weight": 0.15}, "fundamentals": {"score": 80, "weight": 0.10}},
              "text": "...", "honesty": "The probabilities come from price history only; the verdict adds the other pillars but never changes the odds."},
  "warnings": ["..."], "data": {"providers": ["..."], "notes": ["..."], "timings_s": {"fundamentals": 19.2}},
  "disclaimer": "Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and unofficial. Probabilities are measured from past prices, not promises."
}
```

Weights by horizon (method doc §5): 1d/1w technical .55, news .20, big money .15, fundamentals .10;
1m .40/.15/.20/.25; 3m .25/.10/.25/.40. A missing pillar's weight is spread over the rest and said so.

### 10.4 HTTP API additions (`app/server.py`)

| method | path | body / query | answer |
| --- | --- | --- | --- |
| GET | `/api/search` | `q` (2+ chars), `limit` | `{"query", "results": [{"symbol","name","industry","match","score"}]}` |
| POST | `/api/analyze` | JSON `{query or symbol, target_pct?, horizon?}` | local: `{"job_id"}`; hosted: the finished job (as `/api/pick`) |
| GET | `/api/chart` | adds `interval=15m|60m` and `smc=1` | adds `"smc": {"drawables": [...], "summary": "..."}` |
| GET | `/api/us-search` | `q` (1-60 chars), `limit` 1-20 | `{"query", "results": [{"ticker","name","sector","match","score","in_universe"}]}` (analysts.md §6) |
| POST | `/api/us-analyze` | JSON `{query or ticker, target_pct?, horizon?}` | as `/api/analyze`; `result.kind == "us-analysis"` |

### 10.5 UI: second tab "Analyze a stock"

A tab bar under the top strip: **Find a trade** | **Analyze a stock** (hash routes `#find`, `#analyze/RELIANCE.NS`).
The analyze tab: a large search box with typeahead (`/api/search`, keyboard navigable), recent searches
(localStorage, try/catch); then, top to bottom: header (name, symbol, sector, price, change, 52-week
position); **verdict** card (label, agreement, the four pillar bars with weights, the honesty line);
**odds** card (the question form "Will it go up by [5]% in [1 week]?" answered as "about N%" with the
base rate, a heatmap grid of touch probabilities horizons x thresholds, the 80/50/20% upside line per
horizon, close-at and downside rows behind a toggle, the method and calibration in one line); **chart**
with candles, EMAs and SMC overlays (order blocks/FVGs as boxes, BOS/CHoCH lines, liquidity dashed
lines, sweep markers; 1D/60m/15m toggle; overlay toggles); **technical + SMC** card; **fundamentals**
card (score + coverage, quarterly table, valuation tiles with sector P/E, shareholding bars with QoQ
arrows, pledge); **news** card (sentiment-tagged stories, upcoming events); **big money** card (broker
calls table with targets/upside/links and the "headlines, not a full consensus" note, holdings change,
deals, insider/SAST); warnings; disclaimer. As built, the order is: header, summary, verdict, odds, what analysts
say, **levels and long term** (§10.11), chart, technical + SMC, fundamentals, news, big money, warnings, footer. Since
§10.12 the Final analysis comes first, then the summary and a "Your time frame" card, and the cards after them follow the time frame picked. Same design system, both themes, phone layout, empty /
loading (staged, ~20-40 s cold because of NSE XBRL) / error / ambiguous-name states.

### 10.6 Skill

`/trader-analyze` (`.claude/skills/trader-analyze/`): Claude runs `python3 -m nsetrader analyze <name>
[--pct 5 --horizon 1w] --json` and writes the analysis in plain words in the §10.3 order, quoting the
odds exactly as "about N%" with the base rate, never inflating them with SMC/news/fundamentals.

### 10.7 SMC on the first screen ("Find a trade")

- Every Pick gains `"smc": {"bias": "bullish|bearish|neutral", "aligned": bool, "last_event": {...},
  "nearest": {"bullish_ob": ..., "bullish_fvg": ..., "buy_side_liquidity": ..., "sell_side_liquidity": ...},
  "zone": "discount|premium|equilibrium", "summary": "..."}` (daily for swing; 15m + daily for intraday).
- New detectors in `setups.py` (same no-look-ahead tests, same simulation and eligibility gates):
  `smc_choch_ob` (bullish CHoCH, then a pullback into a bullish OB in discount; buy-stop above the
  retest bar; stop below the OB minus 0.25 x ATR), `smc_sweep_reversal` (sell-side liquidity sweep with
  a close back inside and bullish displacement; stop below the sweep low), `smc_fvg_fill` (uptrend, a
  bullish FVG is filled and price closes back above it; stop below the FVG). Their `ta_target` is the
  nearest buy-side liquidity when it is closer than other resistance.
- `pick(..., smc_filter=False)` / CLI `--smc-filter` / UI toggle "Require bullish SMC structure": when on,
  a candidate whose SMC bias is not bullish is not eligible for best (reason says so); still listed.
  Ranking weights do not change (SMC showed no edge); the UI says the filter is a preference, not an edge.
- The result chart shows SMC overlays (toggle) via `/api/chart?smc=1`.

### 10.8 As built (2026-11-24): additions to the contracts above

Everything above still holds; these are the additive keys and arguments the implementation settled on.

- **Signatures.** `analyze(query, *, target_pct=None, horizon="1w", now=None, progress=None, timeouts=None)`
  raises `analyze.AnalyzeError` (a ValueError) on bad input; data problems never raise. A name that does not
  resolve to one stock returns `{ok: false, kind: "analysis", reason: "ambiguous"|"not_found", query, message,
  alternatives, generated_at, disclaimer}` (CLI exit code 3). `odds(series, *, horizons, thresholds, query,
  name=None, events=None, tables=None)`; `fundamentals(symbol, *, now=None, timeout=60, price=None)`;
  `fundamentals.shareholding(symbol, *, quarters=2, now=None, timeout=30)`; `news(symbol, *, days=30, now=None,
  horizon="1w", results=None)`; `big_money(symbol, *, news_items=None, shareholding=None, now=None,
  last_price=None, daily=None)`; `smc.analyze_series(series, timeframe=None, *, params=None, keep_bars=400,
  events=60)` (resamples a finer intraday series); `smc.multi_timeframe(symbol, *, daily=None, now=None,
  intraday=None, max_items=40)`; `smc.drawables(result, *, max_items=40, bars=None, first_time=None)` returns a
  flat typed list (`range|zone|line|liquidity|pivot|marker`), clipped to the last 130 daily / 150 intraday bars
  by default; `search.resolve(query)`, `search.closest`, `search.lookup`. New shared module `nsetrader/xbrl.py`
  (the NSE XBRL reader used by `fundamentals` and the trader-analyst skill); the trader-news feed code lives in
  `nsetrader/newsscore.py` (the hosted app does not ship `.claude/`).
- **odds block** adds `symbol, as_of, close, bars, cases, direction {h: p}, confidence_downside,
  confidence_upside[h].dip_50, warnings`, a `price` and a `band` on every cell; probabilities are stored to 4
  decimals. `query` adds `sessions, label, price, k, p_dip, band, cases, headline, came_true, confidence_row,
  direction, base_rate {label, p_touch, text}` (the base rate of the question asked), `stretch` (P < 20%),
  `warning` (1d/1w and pct >= 5), `note` (3 months: survivorship) and `default` (true when no target was given;
  the question is then +5% within the horizon). Calibration quotes the shipped tables (475 NIFTY 500 stocks,
  held-out 2016-2026): Brier skill +5.9% (+3%/1w), +7.1% (+5%/1w); the 80% level came true 79.5% of the time
  (docs/research/odds-calibration.md).
- **verdict** adds `lean, overall, agreement_label, conflict, missing, footnote, agreement_help` and per pillar
  `weight_used, label, used, why_not`. Coverage gates: fundamentals need a score (>= 50 points of coverage),
  news >= 2 scored stories, big money >= 1 component. Weights for 2w: technical .50, news .20, big money .15,
  fundamentals .15. The footnote names the odds card ("the chances in “How far could it go?”"), because the
  page shows the verdict first.
- **Pick `smc` block** (§10.7) adds `available, range_position, timeframes, parts, as_of, evidence_note`, and
  `last_event` carries `scope` (swing|internal), `bars_ago`, `timeframe`. `inputs.smc_filter`; with the filter
  on, `picker.SMC_FILTER_NOTE` is in `warnings`. The SMC setups' reasons end with `smc.EVIDENCE_NOTE`; intraday
  `smc_*_15m` variants read a 15m bar only on the 5-minute bar that completes it.
- **HTTP.** `/api/search`: `q` 2-60 characters, `limit` 1-20. `/api/analyze`: `query` 2-60 characters or
  `symbol` (the .NS regex), `target_pct` in (0, 50], `horizon` in 1d|1w|2w|1m|3m; same CSRF / 415 / 413 rules as
  `/api/pick`; hosted mode answers inline. `/api/chart` takes `interval` 1d|60m|15m|5m and `smc=1|0`; a 5-minute
  chart gets the 15-minute structure. `/api/pick` takes `smc_filter` (bool).

### 10.9 News source and sentiment (2026-12-01; contract: docs/design/news.md)

Headlines come from one source, The Economic Times (`nsetrader/newsfeed.py`: ET section RSS feeds plus a
per-company Google News search restricted to `site:economictimes.indiatimes.com`, ET hosts only, deduped by
canonical URL and normalized title). NSE corporate announcements are the company's official filings,
labelled "NSE filing" and counted apart from the headlines. `nsetrader/gemini.py` reads headline sentiment
with Google Gemini (generateContent, JSON output, key in the `x-goog-api-key` header, 24-h cache, hourly cap,
breaker); without a key or on failure the lexicon answers, labelled `engine: "lexicon"` with the reason. The
news pillar's 0-100 score stays on the validated lexicon; Gemini's reading is shown beside it and never
changes a probability or the score. `nsetrader/newspicks.py` gives world / India market news with a macro
digest (`market_news`) and news-based candidates (`suggest`) whose `symbols` feed `picker.pick(symbols=...)`;
every result says "news sentiment read by Gemini from headlines, not a forecast; it never changes a
probability" and carries the disclaimer. The analysis tab's news block says "Economic Times headlines and
NSE filings" (progress) and "headlines from The Economic Times" (data note), and adds `engine`,
`engine_reason` and `gemini` (§10.3 keys unchanged). The picker's per-pick `news` block (§5, §6.1) reads the
same feeds. Server: `GET /api/news`, `POST /api/news-picks` (§6.2). CLI: `python3 -m nsetrader news`,
`news-picks`.

### 10.10 What analysts say and the summary (2026-12-02; contract: docs/design/analysts.md)

Two blocks are added to the analysis (§10.3): `summary` (after `market`) and `analysts` (after `big_money`); the
stages become `Search, Prices, Technical, SMC, Odds, Fundamentals, News, Big money, Analysts, Verdict, Summary`.
`nsetrader/analysts.py` gathers what analysts say from free sites (Trendlyne broker reports, StockAnalysis with S&P
Global's count, Tickertape's count, Google News headlines from every publisher, and the big-money ET broker calls),
one view per firm (its newest rated call), and `nsetrader/analystcore.py` (market-neutral, shared with the US page)
counts how many are in favour, neutral and against: the named views when there are at least 10, else the largest
site count, and says which. Gemini reads the headlines (which are a named firm's call) and sums the views up; the
rules answer without a key. `nsetrader/stocksummary.py` writes three to five plain sentences from the facts the page
already shows plus the company description. Both blocks are shown beside the verdict: they do not vote, and they
never change a probability (§10.1). Sources are switchable with `NSETRADER_ANALYST_SOURCES`; the owner chose all on
after being told each site's terms (analysts.md §2). The news pillar stays The Economic Times only (§10.9).

### 10.11 Levels and long term (2026-12-04; contract: docs/design/holdings.md §5 "Levels and long term")

The owner asked (2026-12-04) for the Holdings tab's "what level, in how long, or is it a stock for years" reading on
the Analyze tab too. `nsetrader/outlook.py` holds it for both tabs (moved out of `holdings`, which keeps the old
names), and `analyze.outlook_block` adds the `outlook` block (§10.3) after `analysts`, from what the page already has
(no network, no new stage): `outlook.levels` on the daily bars with the nearest resistance (for 1 week, 1 month and 3
months: the move half of similar past cases touched, the one one in five reached, the dip half of them saw; method V,
the same ATR as the odds block), `outlook.target_reach` of the analysts' median target (how often similar cases
touched it within 1 week to 3 months, with a typical NIFTY 50 stock's share, and the first time frame half of them
did), and `outlook.long_term` from the bars, NIFTY 50 and the fundamentals block (Strong / Mixed / Weak record over
six measures fixed in code, each a reason; the analysts' count is listed, never counted). The page knows no buying
price, so `back_to_cost` is null here. The card ("Levels and long term", `app/static/outlook.js`, the same renderer
as the Holdings fold) sits after "What analysts say". It does not vote in the verdict, changes no probability, and
never says buy, sell, hold or "will" (§10.1). The CLI text prints it as "LEVELS AND LONG TERM". The mock samples get
it from `app/mock/build_outlook.py`, which `build_analysis.py` runs last.

### 10.12 The time frame: General, 1 day to 5 years, and the final analysis (2026-12-04)

The owner asked (2026-12-04) for a time frame on the Analyze tab that changes what the page says, with a summary for
it at the top; then for 6 months and longer to **look ahead** ("the analysis of the next 3 years", not the past),
plus a **General** option, and a **final analysis by Gemini** first on the page. Offered chances to 3 years (method V
extended: weak, about four independent 3-year periods, optimistic because only stocks still listed are in it) or
scenarios, the owner chose scenarios. Everything above still holds; this adds:

- **Time frames.** `analyze.HORIZONS` = `GENERAL` ("general") + `ODDS_HORIZONS` (1d, 1w, 2w, 1m, 3m) +
  `LONG_HORIZONS` (6m, 1y, 3y, 5y); the CLI `--horizon`, `POST /api/analyze` (`horizon`, default 1w) and the page take
  all ten. `/api/us-analyze` stays at 1d-3m (`US_ANALYZE_HORIZONS`); the US page greys out General and 6m+.
- **No probability beyond 3 months (§10.1).** Method V's tables stop at 63 sessions. For 6m-5y the odds block
  answers the question for 3 months, for General for 1 month, with `query.asked_horizon` and `horizon_note` ("You
  picked 3 years. The odds reach 3 months at most ..."); the numbers are those horizons' own. The news half-life
  follows the same horizon. The time frame never changes a probability.
- **Verdict weights** (a stated design choice continuing method doc §5.1, not fitted): 6m technical .20, news .10,
  big money .25, fundamentals .45; 1y .15/.05/.25/.55; 3y and 5y .10/.05/.20/.65; General .25 each.
- **Scenarios** (`nsetrader/scenarios.py`, no network, from the fundamentals block; `scenarios(fund, last, years, *,
  targets=None)`): price at the end = EPS (TTM) x (1 + profit growth a year)^years x P/E. Profit growth = the median of
  the latest four quarters' profit YoY (revenue YoY when the filings give none), capped at -15% .. +30%, blended with
  10% a year (about India's nominal GDP growth): the recent rate keeps all its weight under 3 years and half from 3
  years, a quarter / half on a thin basis (revenue only or one quarter). Bear / base / bull: growth min(base - 8,
  base / 2) / base / base + 8; P/E 0.75x / 1x / 1.2x today's (price / EPS). Also the base profit at the sector index's
  P/E, the "standstill" growth (the price unchanged at the bear P/E), ROE, debt, pledge, the analysts' 12-month target.
  Years: 6m 0.5, 1y 1, 3y 3, 5y 5, General 3. A loss (EPS <= 0), no EPS or no growth figure: no cases, the reason. Every
  text says scenarios are stated assumptions, not a forecast and not a chance; dividends are left out.
- **`timeframe` block** (a top-level key after `market`, before `summary`; `analyze.timeframe_block`, no network):
  `{available, key, label, kind: general | near (1d-2w) | mid (1m, 3m) | long (6m-5y), odds_horizon, odds_cover,
  weights, leans_on, order, past, scenarios, points: [{tone: good|warn|info, key, text, group}], text, note}`. Near
  and mid: the question's chance with its base rate, the levels half / one in five of similar past cases touched
  within that time and the dip half saw (`confidence_upside`), the chart (15-minute SMC bias for 1d, daily otherwise),
  the news (1d-2w), results or ex-dates due inside the time frame, and the last span of the same length (`past`:
  `outlook.span_view`, sessions back, against NIFTY 50). Long: `past` is null (a look ahead), `scenarios` and their
  drivers, the fundamental score. General: the 1-month near-term points (`group: near`) and the 3-year scenario
  points (`group: long`).
- **Summary and final analysis** (`stocksummary.summarize(..., timeframe=)`): the facts gain `timeframe`,
  `scenarios`, `long_term` and `caution` (the time frame's first caution, else the verdict's conflict); Gemini is told
  the time frame, what to lead with, and beyond 3 months not to give or invent a chance. The same call returns
  `conclusion`, the **final analysis** (3-4 sentences: what favours, what argues against, which way the readings
  lean and how strongly, the one thing to watch; never buy / sell / hold advice, no new numbers, never "will");
  an answer matching `stocksummary.ADVICE` is replaced by the rules' conclusion ("Final reading for X over 3 years:
  ... In favour: ... Against: ... To watch: ..."). `summary` adds `timeframe {key, label}`, `conclusion`,
  `conclusion_engine` (gemini | rules) and `conclusion_note`. The US page passes no time frame (unchanged otherwise)
  and shows its conclusion too.
- **Page.** A "Time frame" picker under the search (General, then 1 day ... 5 years with dividers; 1 week by default,
  kept in localStorage under `nsetrader.az.timeframe`, try/catch) and in the link (`#analyze/RELIANCE.NS/3y`; a bare
  link keeps the picked one). Changing it re-reads the stock. Order after the header: **Final analysis**
  (`NSEAnalysts.finalCard`, badge "For 3 years" / "General view", "Summed up by Gemini" or by rules), Summary, **Your
  time frame** (`timeframeCard`: near / mid the points; long the scenario table, the base case highlighted, the
  sector-P/E row, the drivers, the notes, badge "Scenarios, not chances"; General near term and long term side by
  side), then the cards in `timeframe.order`: near = verdict, odds, chart, technical, news, analysts, outlook, big
  money, fundamentals; mid = the §10.5 order; long = verdict, fundamentals, analysts, big money, outlook, odds, chart,
  technical, news; general = verdict, odds, outlook, fundamentals, analysts, chart, technical, news, big money.
  Fundamentals and news sit side by side only when adjacent. The odds card's question offers 1d-3m and shows
  `horizon_note`; asking it changes only the odds. The CLI prints "FINAL ANALYSIS (Gemini|rules)" first and "TIME
  FRAME (<label>)" after the summary.
- **Mock.** `app/mock/build_outlook.py` writes `analysis_<NAME>_timeframes.json` (`{hz: {timeframe, verdict,
  summary, odds}}` for all ten); the mock server swaps them in for the time frame asked.

## 11. US stocks (added 2026-12-01; contract: docs/design/us.md)

`nsetrader/us/` recommends US large caps (the S&P 100, or the user's tickers) for a dollar capital, a target
%, a swing horizon (2d-126 sessions, no intraday) and a dollar risk. It is isolated: NSE modules never import
it and it changes no rule in §3; its own rules are America/New_York time shown with IST, the NYSE session
09:30-16:00 ET with 13:00 early closes and NYSE holidays (`nsetrader/us/data/nyse_calendar.json`, 2026-2028
from nyse.com), dollars `$1,234.56`, whole shares, long only. Prices: api.nasdaq.com historical (primary) and
ts-api.cnbc.com (fallback), both through `nsetrader.net`; Yahoo (429) and stooq (JavaScript check page) are
not used. Setups: 20-day breakout on volume and pullback to EMA20 in an uptrend, stop from structure clamped
to [0.5 ATR, min(3 ATR, 10%)]. The probability is a block-bootstrap first-passage simulation from the
stock's own daily history, shown as "about N%" with the horizon and a base rate (median over the scan with a
2-ATR stop); eligibility and ranking follow §5 step 6. SEC fundamentals (0-100 with coverage), 13F copycat
(Berkshire Hathaway and five other filers) and Nasdaq headlines are shown beside it with a verdict and never
change it. Every result carries `DISCLAIMER` plus a US line (not a SEC/FINRA-registered adviser) and a
neutral LRS note for India residents. API: `nsetrader.us.recommend(...)`, `format_text`, `python3 -m
nsetrader.us` (also `python3 -m nsetrader us ...`); server `POST /api/us-pick`, `GET /api/us-status`
(§6.2). Parts are ported from trader-skill (MIT; `nsetrader/us/LICENSE-trader-skill.txt`).

### 11.1 Analyze a US stock (2026-12-02; contract: docs/design/analysts.md §5)

The "Analyze a stock" tab has a market switch: India (NSE) | US (NYSE / Nasdaq), routes `#analyze/us/<TICKER>`.
`nsetrader/us/analyze.py` builds the US page (`kind: "us-analysis"`): search (`us/search.py`: S&P 100, then SEC's
tickers), price and 52-week range, a technical score, Smart Money Concepts on the daily bars (`us/smc.py`: the
NSE engine worded in dollars, "not tested on US history"), the odds (`us/odds.py`: a block bootstrap of the stock's own
daily bars, SPY as the base rate, "about N%", not back-tested on US history and said so), SEC fundamentals, what
analysts say (`us/analysts.py`: Nasdaq counts and covering brokers, Finviz rating changes, StockAnalysis, Zacks
Rank, headlines), 13F filers, Nasdaq headlines, the picker's verdict (analysts do not vote) and the summary. US
rules as §11 (dollars, ET with IST). Server: `GET /api/us-search`, `POST /api/us-analyze` (inline on Vercel,
`deadline_s` 240); CLI `python3 -m nsetrader.us analyze <name>`. US modules may import the market-neutral
`nsetrader.analystcore` and `nsetrader.stocksummary` (which import only `net`, `env`, `gemini`), and `us/smc.py`
uses the price-structure engine `nsetrader.smc`; NSE modules still never import `nsetrader.us`.

## 12. Hosting (Vercel, added 2026-12-01)

The app is published on Vercel from GitHub: `api/index.py` is one Python function (a `handler` class over
`app/server.py`'s Handler) and `vercel.json` rewrites every path to it (`maxDuration` 300, region `bom1`;
`tests/`, `docs/`, `.claude/`, `app/mock/` are not shipped). Hosted mode differs from `python3 app/server.py`
only where serverless needs it:

- **Inline jobs.** `POST /api/pick`, `/api/analyze`, `/api/news-picks` and `/api/us-pick` run inside the
  request and answer the finished job (`{"job_id", "state", "progress", "result", "error"}`): the next
  request may land on another instance and nothing runs between requests.
- **Time budgets** under the 300 s ceiling: the picker's live check min(20 s, 280 s - elapsed - 10 s), its
  news per pick 20 s (same cap), `/api/news` 20 s (`market_news(budget_s=20)`, cached 10 minutes per
  instance), `/api/news-picks` 60 s for `suggest()` and then the picker on its few symbols,
  `/api/us-pick` `deadline_s` 240 (a partial result past it, never an error), `/api/livecheck` 15 s.
  Measured cold: NIFTY 200 swing pick about 62 s, S&P 100 US pick 29-43 s, `market_news` about 2 s.
- **Filesystem.** Read-only except `/tmp`: `api/index.py` sets `NSETRADER_CACHE=/tmp/nsetrader-cache`, so
  every cache (bars, ET feeds, Gemini answers, the news seen-store, US prices and SEC data) lives there per
  instance; every cache write is best effort (a failed write only loses speed).
- **Security.** The Host check is skipped (the platform routes by Host); the CSRF check compares `Origin`
  with the deployment's own host (`NSETRADER_ALLOWED_HOSTS` adds more); error texts carry no paths or keys.
  The site is public unless `NSETRADER_ACCESS_KEY` is set (HTTP Basic auth, any user name, the key as the
  password); the owner chose to keep it public, so `GEMINI_MAX_CALLS_PER_HOUR` is the quota guard.
- **Environment variables** (Vercel project settings; there is no `.env` on Vercel and `.env` is never
  committed; `nsetrader.env.get` reads `os.environ` first):

| variable | needed | meaning |
| --- | --- | --- |
| `GEMINI_API_KEY` | for Gemini | the Google AI Studio key (secret). Unset = the lexicon reads the headlines and says so |
| `GEMINI_MODEL` | optional | default `gemini-flash-lite-latest`; on 404 / 503 one retry with `gemini-flash-latest` |
| `GEMINI_MAX_CALLS_PER_HOUR` | optional | live Gemini calls per instance per rolling hour (default 30); cached readings do not count |
| `NSETRADER_ACCESS_KEY` | optional | require the key (Basic auth); unset = public |
| `NSETRADER_SEC_USER_AGENT` | optional | a declared contact for SEC requests (US fundamentals / 13F) |
| `NSETRADER_ANALYST_SOURCES` | optional | analyst sources: `all` (default), `-finviz,-trendlyne`, `nasdaq,headlines` or `none` (analysts.md §2) |
| `KV_REST_API_URL`, `KV_REST_API_TOKEN` | for Holdings | set by Vercel's Upstash for Redis integration (or `UPSTASH_REDIS_REST_URL` / `_TOKEN`); unset = holdings cannot be saved (holdings.md §9) |
| `NSETRADER_HOLDINGS_MAX_NEW_PER_HOUR`, `NSETRADER_HOLDINGS_MAX_TOTAL` | optional | public-site caps on new portfolios (default 20 an hour, 2000 in all) |
| `VERCEL` | set by the platform | turns on the hosted budgets (picker, US 240 s) |

Nothing else is needed: market data, ET news, NSE filings and US prices are free and keyless. Holdings need the
one Upstash database (free tier); without it the Holdings tab says so and saves nothing (an instance's `/tmp` is
never used for holdings).

## 13. Market heat map, India and US (added 2026-12-02; contract: docs/design/heatmap.md)

Fifth tab "Heat map" (`#heatmap`, `#heatmap/us`): one tile per stock, sized by market cap (or equal), coloured by the
move over 1D to 1Y, the move against the index, or the move against the stock's own usual move; grouped by sector;
with breadth, contributors, lists, the sector table with a rotation label (leading / weakening / lagging /
improving over 1 month and 1 week) and a guide. `nsetrader.mapcore` is market-neutral (imports nothing from
nsetrader) and is shared; `nsetrader.heatmap` reads NSE's daily archive files (PR market cap, bhavcopy, 52-week,
index closes), with split / bonus handling by share count; `nsetrader.us.heatmap` (US only) reads Nasdaq's screener
and the cached daily bars. Colours describe the past: nothing on the page is a forecast or changes a probability,
every document carries the note and the disclaimer, and maps of 3 months or more carry the survivorship note.
Choosing a sector in the sector table opens that sector's own stocks (its 20 largest by weight; heatmap.md §10).

## 14. Holdings, anonymous portfolios (added 2026-12-03; contract: docs/design/holdings.md)

Sixth tab "Holdings" (`#holdings`, `#holdings/<id>`, `#holdings/<id>/edit/<key>`): a person keeps their NSE holdings
(symbol, whole-share quantity, average buying price, optional buying date) on the site and sees, for each one, the
buying price, the current status (last price, today's change, P&L in rupees and %, weight) and a view with a brief
analysis; choosing a holding opens the full analysis (`#analyze/<SYMBOL>`) with a "Your holding" strip. Holdings
get in by manual entry or by uploading / pasting any broker's holdings download (`nsetrader.holdingsimport`: XLSX
via `zipfile`, CSV / TSV / pasted rows; columns read by meaning, with drop-downs when the rules miss one).
`nsetrader.holdingsstore` keeps portfolios anonymous (a random id, a generated alias, the SHA-256 of the edit key,
the four fields per holding; no name, email, client id or IP) in Upstash Redis on Vercel, in `trader/holdings/` on
the Mac. Anyone may view a portfolio; only the holder of its secret edit key may change or delete it.
`nsetrader.holdings.view` reads each holding with the Analyze tab's own functions (price block, daily SMC,
technical, `odds` method V for +/-5% and +/-10% within 1 month with the base rate) and flags; it is descriptive,
never buy / sell / hold advice, never "will", and changes no probability. Prices are the free delayed feed,
re-asked every 60 seconds while NSE is open. Each holding has two horizons: 1 month (the reading and its odds) and
1 year (descriptive: the 200-day trend, the year's return against NIFTY 50, the biggest fall, volatility, and the
brokers' published targets from `GET /api/holdings/<id>/targets`; no yearly chance, the odds reach 3 months). Phase 2 (planned): Zerodha Kite Connect Personal sync and a Kite MCP
skill (holdings.md §10). US portfolios (2026-12-04, holdings.md §11): a separate kind in dollars (`nsetrader/us/holdings.py`,
`/api/us-holdings`, `#holdings/us/<id>`) with the same readings from the US engine (SPY as the index and base rate,
SEC fundamentals), never added to an Indian portfolio's rupees; the shared rules live in `nsetrader/outlookcore.py`.

## 15. Researched swing strategies (added 2026-12-05; contract: docs/design/strategies.md)

The 23 strategies of github.com/sofus-nl/swing-trading-strategies are written as causal daily-bar rules in
`nsetrader/strategies.py` (#05 VWAP Reclaim is intraday and not testable here) and backtested by
`scripts/research_strategies.py` with each strategy's own exits on about 12 years of today's NIFTY 50 (per-stock
records over today's NIFTY 200), against random entry with the same exits; the five most reliable (qualifiers ranked
by the lower bound of the 95% interval of the average R after charges) ship in `nsetrader/data/strategy_research.json`
and the report is docs/research/swing-strategies.md. Each tested strategy is a swing setup `strat_<slug>` (§4.6:
`detect_swing_at(..., setup_ids=)`; the classic set is unchanged when `setup_ids` is None). The swing picker runs the
top five by default (`pick(..., strategy_set="top5" | "classic" | "both")`, §5), with the same entry, stop clamp,
sizing, simulation, eligibility and ranking as every setup. Each strategy pick carries `strategy`: the research
numbers and the stock's own record for the user's % and period (reliable / unreliable / too few / no record), a count
of past signals, never a probability; it never changes a probability or the ranking (§6.1 keys in strategies.md §4).

## 16. Order flow (added 2026-12-05; contract: docs/design/orderflow.md)

`nsetrader/orderflow.py` reads order flow from free NSE data (no free source has each trade's side): bulk volume
classification on the bhavcopy's daily bars and on Moneycontrol's 1-minute bars, the same sign on NSE's delivered
value (the main buying measure), F&O open-interest states from `combineoi`, the latest bulk / block deals and the
FII / DII figures. Windows: the latest session, 3 sessions, 63 sessions. Sectors are NSE's NIFTY 500 industries,
"vs market" removes the market-wide tilt. The Analyze result gains `order_flow` (a card after the technical card; it
does not vote in the verdict). The "Order flow" tab (`#orderflow`, `app/static/orderflow.js`) shows market depth,
sector flow lines and a bull / bear board of the F&O stocks (`GET /api/orderflow/board`, `orderflow.live_board`)
and the most-bought sectors and stocks per time frame (`GET /api/orderflow`). Find a trade adds `order_flow_ideas`
(orderflow.md §5): up to 3 more eligible plans from the stocks money flowed into over the period's window, built by
the same pipeline, each with a Gemini (or rules) take; the best pick, the alternatives and the odds are unchanged. Each stock gets a reading per time frame from Gemini (given the measured 12-year
evidence, `nsetrader/data/orderflow_research.json`) or transparent rules: "Leans positive / negative (weak /
moderate)" or "Unclear", never a forecast, a probability or "will", and it never changes the odds, the verdict or the
picker's ranking.
