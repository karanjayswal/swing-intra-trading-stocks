# trader-exit on NSE: what changed

`.claude/skills/trader-exit/exit.py` was converted from the US pack (NYSE hours, New York time, cents,
Yahoo chart JSON) to NSE India. It imports `nsetrader` (PROJECT_ROOT = three folders up from the
script) for the IST clock (`market.now_ist`, honours `$NSETRADER_NOW`), NSE trading days and holidays
(`market.is_trading_day`, `holiday_name`, `next_trading_day`, `holiday_warning`), the session's flat-by
(`market.flat_by`), tick sizes and rounding (`market.tick_size`, `market.round_to_tick`), rupees
(`market.format_inr`), `.NS` symbols (`symbols.normalize`), and the bars for an ATR stop
(`data.get_series` with provider fallback, `data.read_fixture` / `data.fixture_path` for `--offline`).

Deleted: the NYSE holiday and 1:00 p.m. early-close tables, the New York / DST clock, the Yahoo URL,
host fallback and 429 retry code, the Yahoo chart parser, and cent rounding.

## Command line (same shape)

`exit.py plan [...]` and `exit.py show [...]` with every US flag: `--from`, `--symbol`, `--entry`,
`--or-high`, `--or-low`, `--or-minutes`, `--setup orb|level`, `--date`, `--time`, `--entry-bar`,
`--interval 5m|1m`, `--side` (buy only), `--stop`, `--target`, `--flat-by`, `--config`, `--offline`,
`--now`, `--write`, `--json`; `show --plan --now --json`. Exit codes unchanged (0 plan, 1 refused/error).

`show` on a trader-pick **swing** plan (2026-11-24, k6; `product` CNC, `mode` swing, `interval` 1d, or a
`hold_until` after its `date`) prints the swing wording: "Exit plan: M&M.NS long on NSE (CNC swing,
delivery), Fri 2026-11-20 to Fri 2026-11-27, Bull flag on daily bars", the entry condition with
`valid_until`, the stop, the target, a "Time exit" line on `hold_until` (by `time_exit.at`, "a CNC holding
is carried overnight") and the trail rule; never "intraday", "no overnight hold" or "1-minute bars". It
notes when the swing has not started or has ended, and that trader-timemachine replays day trades only.
Bar words come from `BAR_WORDS` (`5m` 5-minute, `1m` 1-minute, `1d` daily, ...): a `1d` plan used to say
"1-minute".

| flag | NSE meaning |
| --- | --- |
| `--symbol` | normalized to `.NS` and kept exactly (`m&m` -> `M&M.NS`, `BAJAJ-AUTO.NS`, `NSE:SBIN` -> `SBIN.NS`, `M%26M.NS` -> `M&M.NS`); `.BO` and index names refused |
| `--entry`, `--or-high`, `--or-low`, `price:X` | rupees (`price:₹3,378.10` is accepted) |
| `--time` | IST, the entry bar's close: `09:35`, `9:35 AM`; a bare 1 to 8 o'clock is p.m. (`3:10` = 15:10) |
| `--now` | IST (`"2026-11-19 09:36"`, a bare `"09:36"` is today, `...Z` / `+05:30` accepted); pins `$NSETRADER_NOW` for the data layer while the command runs |
| `--flat-by` | IST `HH:MM`, earlier than the session's limit only (see below) |
| `--offline PATH` | an nsetrader Series fixture (`<SYMBOL>_<interval>.json[.gz]`, `Series.to_dict()`) or a folder of them; the file's symbol and interval must match. US Yahoo chart files are no longer read |
| `--date` | must be an NSE session; without it: today while today's session is before its flat-by, else the next NSE session (with a note) |

## Changed defaults and rules

| setting | US | NSE |
| --- | --- | --- |
| clock | New York, DST | IST (UTC+05:30), no DST |
| money | `$364.18`, cents | `₹3,405.00`, Indian grouping, NSE tick |
| entry | rounded half up to the cent | rounded **up** to the tick (a traded price is already on it; a note when it moves by 0.5 paise or more) |
| stop | rounded down to the cent | rounded **down** to the tick (`market.round_to_tick`, price-band ticks from `nsetrader/data/tick_sizes.json`, ₹0.05 if missing) |
| target | rounded half up to the cent | rounded **down** to the tick, so `reward_risk` can be a hair under the R asked for (BAJAJ-AUTO.NS 1.5R on the ₹1 tick: 1.49) |
| opening range | 09:30-09:45 | 09:15-09:30 (or-mid / or-low); OR high and low snap to the nearest tick |
| `flat_by` default | 15:55 (12:55 on early closes) | `market.flat_by(date)`: **15:15**, and **15:05** on sessions before 2026-12-07 (closing auction: F&O stocks stop continuous trading at 15:15, brokers square MIS off from 15:05). A note explains the 15:05 |
| `flat_by` later than allowed | moved up for an early close; a flag after the close refused | any flag or config later than 15:15 is refused with the reason; a config value between the session's limit and 15:15 (the India default config `"15:15"` on a 15:05 day) moves up to the limit with a note; a `--flat-by` later than the limit is refused |
| flat-by at/before 09:15 | refused only at/after the close | refused ("at or before the 09:15 open") |
| entry window | none | warning (not a refusal) when the entry time is outside `no_entries_before` / `no_entries_after` from the config (default 09:30 / 14:30, half-open: 14:25 ok, 14:30 flagged); an orb entry at or before 09:30 is flagged as inside the opening range. trader-risk blocks such entries |
| closed days | NYSE holidays | refused with the reason for weekends and NSE holidays (e.g. 24-Nov-2026 Prakash Gurpurb Sri Guru Nanak Dev, 15-Jan-2026 Municipal Corporation Election - Maharashtra) and the next session; a year without NSE's list adds "NSE has not published the <year> holiday list yet" |
| shorts | "v2 plans longs only" | "this pack plans longs only"; since 2026-12-01 `exit.py show` refuses an intraday SHORT plan from /trader-pick (`"direction": "short"`) in plain words and points to /trader-budget and /trader-risk, which handle it (docs/design/shorts-zones.md §8) |
| min risk | 0.05 % of the price | unchanged |
| min_reward_risk | 1.0, warning only | unchanged |

## trader/plan.json

Every US key is kept with the same meaning: `created_by`, `symbol`, `side`, `date`, `setup`, `entry`,
`entry_time`, `entry_bar`, `interval`, `opening_range` (`high`, `low`, `minutes`), `stop`, `stop_rule`,
`stop_label`, `target`, `target_r`, `target_label`, `risk_per_share`, `reward_risk`, `flat_by`,
`stop_detail`, `created_at`, `note`, plus `atr` and `atr_bars` for an ATR stop.

Value formats that changed:

| key | US | NSE |
| --- | --- | --- |
| `entry_time` | `"10:15 AM"` (New York) | `"09:35"` (24-hour IST, the entry bar's close). trader-timemachine reads both forms |
| `flat_by` | `"15:55"` | `"15:05"` before 2026-12-07, else `"15:15"` (or earlier from the config) |
| `created_at` | UTC `"...Z"` | IST ISO 8601 with offset (`"2026-11-19T09:36:00+05:30"`) |
| `stop_detail` | `$` amounts | `₹` amounts and the tick, e.g. `"ATR ₹24.05 over the 4 bars to the entry (fewer than 14 so far), rounded down to the ₹0.10 tick"` |

Added keys:

| key | value |
| --- | --- |
| `exchange` | `"NSE"` |
| `currency` | `"INR"` |
| `product` | `"MIS"` (every plan here is a day trade) |
| `timezone` | `"IST"` |
| `tick_size` | the NSE tick at the entry price, e.g. `0.1` for M&M.NS at ₹3,405 |
| `target_detail` | how the target was worked out, e.g. `"₹3,405.00 + 2 x ₹26.90 = ₹3,458.80"` (+ `", rounded down to the ₹1 tick"`) |
| `disclaimer` | `nsetrader.DISCLAIMER`, the not-investment-advice note |
| `atr_source` | ATR stops only: the provider of the bars (`"moneycontrol"`, `"yahoo"`, `"fixture"`) or `"offline"` |

Read from `trader/entry.json` (trader-entry's shape): `symbol`, `side`, `status`, `price`, `setup`,
`date`, `close_time` (preferred, `"09:35"`) or `time` (`"9:35 AM"` or `"09:35"`), `bar_index`,
`interval`, `opening_range`. Read from `trader/config.json`: `flat_by`, `min_reward_risk`,
`no_entries_before`, `no_entries_after` (the last two are new).

## Worked example (real bars)

M&M.NS, Thu 2026-11-19, Moneycontrol 5-minute bars: opening range ₹3,354.80-₹3,401.40, the 09:30 bar
closes at ₹3,405.00. `exit.py plan --stop or-mid --target 1R --write`: stop ₹3,378.10, target
₹3,431.90, risk ₹26.90 (0.79 %), reward:risk 1.0, flat by 15:05 IST. Default 2R: ₹3,458.80.
`atr:1.5`: ATR ₹24.05 over 4 bars, stop ₹3,368.90 (₹0.10 tick), 2R target ₹3,477.20.

## Tests and fixtures

- `python3 -m unittest tests.skills.test_exit` (28 tests, offline, about 0.1 s). The time machine
  tests also run the hand-off `exit.py plan --write` -> `timemachine.py run`.
- Fixtures in `tests/fixtures/skills/trader-exit/`: `M&M.NS_5m.json.gz` (sessions 2026-11-18 and
  2026-11-19) and `BAJAJ-AUTO.NS_5m.json.gz` (2026-11-19), real Moneycontrol bars captured 2026-11-24
  with `data.get_series(sym, "5m", 130, providers=["moneycontrol"], use_cache=False)` and
  `data.write_fixture`, cut to those sessions with `Series.slice`. `tick_sizes_nse.json` (a copy of the
  NSE price-band table) and `tick_sizes_flat.json` (the ₹0.05 fallback) are loaded with
  `market.reload_tick_sizes` so the numbers do not move when the bundled table is refreshed; the
  module restores the bundled table afterwards. `$NSETRADER_CACHE` points at a temp folder during the
  tests.
- Covered: holidays (24-Nov-2026, 15-Jan-2026, weekends, Muhurat Sunday), 09:15 / 09:30 / 14:30 /
  15:05 / 15:15 / 15:30 boundaries, `.NS` round trips (`M&M.NS`, `BAJAJ-AUTO.NS`, `m&m`, `M%26M.NS`,
  `NSE:SBIN`, `.BO` refused), tick directions on the ₹0.01 / ₹0.05 / ₹0.10 / ₹1 bands, every stop and
  target mode, every refusal, the plan.json shape, `$NSETRADER_NOW`.
- Live (run 2026-11-24 with the real clock): `exit.py plan --symbol 'M&M.NS' --entry 3405 --or-high
  3401.40 --or-low 3354.80 --time 09:35 --entry-bar 3 --date 2026-11-19 --stop atr:1.5 --write`
  fetched the bars through `nsetrader.data` (Yahoo HTTP 429, then Moneycontrol) and gave the same ATR
  ₹24.05 and stop ₹3,368.90 as the fixture; `exit.py show` printed it.
