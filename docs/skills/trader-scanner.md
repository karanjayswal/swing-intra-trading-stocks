# trader-scanner on NSE: what changed

`.claude/skills/trader-scanner/scan.py` was converted from the US pack (Nasdaq Trader lists, Yahoo spark,
NYSE hours) to NSE India. It now imports `nsetrader` (PROJECT_ROOT = three folders up from the script)
for the IST clock (`market.now_ist`, honours `$NSETRADER_NOW`), the NSE calendar and holidays, the
session's flat-by (`market.flat_by`), tick rounding (`market.round_to_tick`), the universes
(`symbols.universe`), `.NS` normalization (`symbols.normalize`), TLS (`net`) and prices
(`data.get_many` with provider fallback and a progress line).

Deleted: the NYSE holiday and early-close tables, the New York / DST clock, the Nasdaq Trader symbol
directory parser (and its keep/drop rules), the Yahoo spark and v8 fetchers and parsers, and the
two-stage (spark closes, then v8 highs/lows) ORB confirmation. NSE bars come with highs and lows in
one fetch, so every usable chart is checked in one pass.

## Command line (same shape)

`scan.py universe | daily | orb`, with every US flag still accepted:

| flag | NSE meaning |
| --- | --- |
| `--universe` | a list name (`nifty50`, `nifty100`, `nifty200`, `nifty500`, `all`) **or** a file of symbols (the old meaning). For `universe` it is the list to write; `--name` is an alias |
| `--symbols`, `--watchlist`, `--limit` | unchanged; symbols are normalized to `.NS` and kept exactly (`M&M.NS`, `BAJAJ-AUTO.NS`); `.BO` and other suffixes are reported as failures |
| `--now` | IST (`"2026-11-23 10:15"`; `...+05:30` or `...Z` also work). It also pins the data layer (`$NSETRADER_NOW`) |
| `--at`, `--until` | IST `HH:MM` |
| `--offline PATH` | a folder of nsetrader fixtures (`<SYMBOL>_<interval>.json[.gz]`, `Series.to_dict()`), or one such file; for `universe`, an NSE list CSV (`ind_nifty*list.csv` or `EQUITY_L.csv`) |
| `--pause` | optional: seconds between requests to one price host (default: the data layer's per-host pacing) |
| `--max-confirm` | accepted and ignored (no second stage) |
| new: `--refresh` (universe) | download a fresh list from archives.nseindia.com first |
| new: `--min-turnover` (daily) | 20-day median turnover floor in ₹ crore |
| new: `--min-volume-x` (orb) | breakout bar volume against the range bars' average |
| new: `--providers`, `--workers` | data provider order; parallel downloads. The "Fetching ..." line names the order the data layer will really use (`provider_label`: `--providers`, else `$NSETRADER_PROVIDERS`, else "saved fixtures, no network" when `$NSETRADER_FIXTURES` is set, else "yahoo, moneycontrol" plus "nse-bhavcopy" for daily bars; fixed 2026-11-24, it always said "yahoo, moneycontrol") |

## Changed defaults

| setting | US | NSE |
| --- | --- | --- |
| universe | `trader/universe.txt` (Nasdaq Trader, ~5,900 names) | `daily`: NIFTY 200; `orb`: NIFTY 50; `universe`: NIFTY 200 |
| clock | New York, DST | IST, no DST |
| session | 09:30-16:00, 1:00 p.m. early closes | 09:15-15:30, no early closes, NSE holidays |
| opening range | 09:30-09:45 | 09:15-09:30 (the 09:15, 09:20, 09:25 bars) |
| first ORB scan | 9:50 AM | 9:35 AM (the 09:30 bar closes) |
| `no_entries_after` | 15:30 | 14:30, and never later than the session's flat-by |
| flat-by | none | `market.flat_by(day)`: 15:05 before 2026-12-07, 15:15 from then on (config `flat_by` can only make it earlier) |
| entry cutoff check | `cutoff > until` is expired | `cutoff >= until` is expired (half-open window, like `market.session_status`) |
| `--min-price` | $5 | ₹50 |
| `--min-volume` (daily) | 1,000,000 shares | 0 (off); the liquidity floor is `--min-turnover 10` (₹10 crore 20-day median) |
| daily history | 3 months of closes (spark) | about 2 years (730 days) of daily OHLCV |
| stale filter | none | the last daily bar must be at most 3 sessions old (`counts.stale`) |
| `created_at` | UTC `...Z` | IST ISO 8601 with offset (`2026-11-23T10:15:00+05:30`) |
| `as_of` | `"... ET"` | `"2026-11-23 10:15 IST"` (orb), `"2026-11-23 close"` (daily) |
| `source` | `"yahoo"` | the provider that served most charts (`"moneycontrol"`, `"yahoo"`, `"nse-bhavcopy"`, `"fixture"`) |

## trader/watchlist.json

Every US key is kept with its meaning: `created_by`, `created_at`, `mode`, `as_of`, `universe` (a
count), `scanned`, `failed`, `source`, `filters`, `note`, `hits`, `offline`; orb also `unconfirmed`
(always 0 now), `or_minutes`, `interval`.

Added keys (all modes):

| key | value |
| --- | --- |
| `currency` | `"INR"` |
| `exchange` | `"NSE"` |
| `timezone` | `"IST"` |
| `universe_name` | `"nifty200"` etc., or `null` for a file / `--symbols` / offline folder |
| `providers` | `{provider: charts served}` |
| `coverage_pct` | charts fetched / symbols asked, in % |
| `failures` | `{symbol: reason}` for up to 100 failed symbols |
| `disclaimer` | the not-investment-advice note (`nsetrader.DISCLAIMER`) |
| `data_notes` | fallbacks the data layer made ("Yahoo rate limited (HTTP 429), so Moneycontrol served the data") |
| `filters.min_turnover_cr` (daily), `filters.min_volume_x` (orb) | the new filters |
| `lookback_days` (daily) | 730 |
| `range`, `no_entries_after`, `flat_by` (orb) | `"09:15-09:30"`, `"14:30"`, the session's flat-by |

Added hit keys. Daily hits keep `symbol`, `setups`, `price`, `close_date`, `rsi`, `volume` and add
`turnover_cr` (last session, ₹ crore), `level` (last session high rounded **up** to the NSE tick, for
`trader-entry --setup level`), `level_basis`, `high20`, `name`, `industry`. ORB hits keep `symbol`,
`setups`, `price`, `at` (`"9:45 AM"`), `bar_start`, `bar_index`, `or_high`, `or_low`, `pct_over` and add
`close_time` (`"09:45"`), `volume_x`, `name`, `industry`.

New setup tag: `breakout_52w` (the last close above every close of the 250 sessions before it).

## Tests and fixtures

- `python3 -m unittest tests.skills.test_scanner` (offline; `NSETRADER_LIVE=1` adds a live NIFTY 50 scan).
- Fixtures: `tests/fixtures/skills/trader-scanner/` (NIFTY 50, real Moneycontrol bars: ~2 years daily
  through 2026-11-23, 5-minute bars 16-23 Nov 2026), captured with
  `python3 tests/fixtures/skills/trader-scanner/capture.py`.
