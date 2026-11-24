# trader-entry on NSE: what changed

`.claude/skills/trader-entry/entry.py` was converted from the US pack (Yahoo v8 chart JSON, NYSE
hours) to NSE India. It imports `nsetrader` (PROJECT_ROOT = three folders up from the script) for the
IST clock (`market.now_ist`, honours `$NSETRADER_NOW`), NSE trading days and holidays, the session's
flat-by (`market.flat_by`) and continuous-trading end (`market.continuous_end`, with `symbols.is_fo`),
tick rounding (`market.round_to_tick`), `.NS` normalization (`symbols.normalize`), TLS (`net`) and
bars (`data.get_series` with provider fallback; `data.read_fixture` for `--offline`).

Deleted: the NYSE holiday and early-close tables and the early-close cutoff shift, the New York / DST
clock, the Yahoo URL builder, range picker, 429 retry loop and v8 parser.

## Command line (same shape)

`entry.py check SYMBOL | watch SYMBOL | watchlist`, with every US flag still accepted: `--setup orb|level`,
`--or-minutes`, `--interval 5m|1m`, `--level`, `--min-volume-x`, `--side` (buy only), `--now`,
`--offline`, `--config`, `--write`, `--json`, `--every`, `--until`, `--out`, `--watchlist`.

| flag | NSE meaning |
| --- | --- |
| `SYMBOL` | normalized to `.NS` and printed exactly (`M&M.NS`, `BAJAJ-AUTO.NS`); `.BO` refused |
| `--now` | IST (`"2026-11-23 10:15"`, a bare `"10:15"` is today; `...+05:30` or `...Z` work too); pins the data layer |
| `--until` | IST `HH:MM` |
| `--offline PATH` | an nsetrader fixture file (`<SYMBOL>_<interval>.json[.gz]`) or a folder of them; bars not closed by the clock are cut, so a replay never peeks |
| `--level` | rupees, rounded **up** to the NSE tick (a warning says so when it changes) |
| new: `--providers` | data provider order, e.g. `moneycontrol` |

## Changed defaults and rules

| setting | US | NSE |
| --- | --- | --- |
| clock | New York, DST | IST, no DST |
| open / opening range | 09:30; 09:30, 09:35, 09:40 bars | 09:15; 09:15, 09:20, 09:25 bars (09:15-09:30) |
| `no_entries_before` | 09:45 | 09:30 |
| `no_entries_after` | 15:30 (moved up on early closes) | 14:30; a bar must close **before** it (half-open window, like `market.session_status`): the 14:20 bar closing at 14:25 can trigger, the 14:25 bar closing at 14:30 cannot |
| flat-by | none | new config key `flat_by` (default 15:15), never later than `market.flat_by(day)` (15:05 before 2026-12-07, 15:15 from then on); `no_entries_after` is capped at it |
| closing auction | none | bars that start at or after `market.continuous_end(day, fo)` (15:15 for F&O stocks until 2026-12-04) are ignored as auction placeholders |
| early closes | 1:00 p.m. days | none on NSE (removed) |
| closed days | NYSE holidays 2026-2027 | NSE holidays from `nsetrader.market` (weekends; Muhurat days treated as closed); unknown years add "NSE has not published the <year> holiday list yet" |
| live data lag | Yahoo `regularMarketTime` | the newest closed bar counts once a later bar exists or 60 s after its close (live, unpinned clock only) |
| `checked_at` | UTC `...Z` | IST ISO 8601 with offset (`2026-11-23T09:45:00+05:30`) |
| `source` | `"yahoo"` | the provider that served the bars (`"moneycontrol"`, `"yahoo"`, `"fixture"`) |
| `next_open` | `"YYYY-MM-DD 09:30"` | `"YYYY-MM-DD 09:15"` (IST) |

`time` keeps the US form (`"9:45 AM"`, the trigger bar's close time, now IST) because trader-exit
parses it; `bar_start` stays `"HH:MM"`.

## trader/entry.json

Every US key is kept: `created_by`, `symbol`, `setup`, `side`, `date`, `status`, `time`, `bar_start`,
`bar_index`, `price`, `level`, `interval`, `opening_range` (`high`, `low`, `minutes`), `source`,
`checked_at`, `reason`.

Added keys:

| key | value |
| --- | --- |
| `close_time` | trigger bar close, `"09:45"` (24-hour IST) |
| `volume_x` | trigger bar volume / opening-range average |
| `currency` | `"INR"` |
| `exchange` | `"NSE"` |
| `product` | `"MIS"` (intraday) |
| `timezone` | `"IST"` |
| `entry_window` | `[no_entries_before, no_entries_after]`, e.g. `["09:30", "14:30"]` |
| `flat_by` | the session's flat-by, e.g. `"15:05"` on 2026-11-23 |
| `disclaimer` | the not-investment-advice note |

The `check --json` / `watchlist --json` result adds `timezone`, `provider`, `captured_from` (fixture
replays), `continuous_until`, `flat_by`, `warnings`, `late_note`; it no longer has `early_close`.

## Tests and fixtures

- `python3 -m unittest tests.skills.test_entry` (offline; `NSETRADER_LIVE=1` adds a live replay of
  TCS.NS on 2026-11-23). It also runs the hand-off into the converted trader-exit
  (`exit.py plan --from trader/entry.json --write`) and the scanner's watchlist into `entry.py watchlist`.
- Fixtures: `tests/fixtures/skills/trader-entry/` (TCS.NS, M&M.NS, BAJAJ-AUTO.NS, RELIANCE.NS; real
  Moneycontrol 5-minute, 1-minute and daily bars), captured with
  `python3 tests/fixtures/skills/trader-scanner/capture.py`.
