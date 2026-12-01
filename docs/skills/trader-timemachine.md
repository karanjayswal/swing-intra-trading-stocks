# trader-timemachine on NSE: what changed

`.claude/skills/trader-timemachine/timemachine.py` was converted from the US pack (NYSE 78-bar
sessions, New York time, Yahoo `range=60d&interval=5m`) to NSE India. It imports `nsetrader`
(PROJECT_ROOT = three folders up from the script) for the IST clock (`market.now_ist`, honours
`$NSETRADER_NOW`), NSE trading days and holidays, the 75 session slots (`market.session_slots`), the
session's flat-by (`market.flat_by`), the entry window (`market.ENTRY_START` / `ENTRY_END`), tick
rounding (`market.round_to_tick`), rupees (`market.format_inr`), `.NS` symbols (`symbols.normalize`)
and the bars (`data.get_series` with provider fallback; `data.read_fixture` for `--offline`). The
Monte Carlo and the history replay are this skill's own code (the same algorithm and random draws as
the US reel); it does not use `nsetrader/simulate.py`.

Deleted: the New York / DST clock, the NYSE early-close table and the 1:00 p.m. horizon, the Yahoo URL,
host fallback, 429 back-off and chart parser, and the short (sell) side.

## Command line (same shape)

`timemachine.py run [...]` and `timemachine.py chart [...]` with every US flag: `--plan`, `--symbol`,
`--side`, `--date`, `--entry`, `--stop`, `--target`, `--entry-time`, `--setup`, `--or-minutes`,
`--stop-rule`, `--replays`, `--seed` (19), `--window` (2), `--until`, `--offline`, `--now`; `run --json
--write`; `chart --from`. Errors are still one line starting `timemachine.py: `, exit code 1.

| flag | NSE meaning |
| --- | --- |
| `--symbol` | normalized to `.NS` and kept exactly (`m&m` -> `M&M.NS`, `BAJAJ-AUTO.NS`); `.BO` refused |
| `--side` | still accepts `buy` / `sell`, but `sell` is refused: the Time Machine replays long day trades only (a short's odds are already in the picker's result) |
| `--entry-time` | IST, the entry bar's close: `09:35`, `9:35 AM`, `09:35 IST`; bare 1 to 8 o'clock is p.m. |
| `--until` | IST; on the 5-minute grid, after 09:15 and **no later than `market.flat_by(date)`** (15:15, 15:05 before 2026-12-07); later is refused with the reason |
| `--now` | IST (`"2026-11-19 09:40"`, `...Z` / `+05:30` accepted); pins `$NSETRADER_NOW` for the data layer while it runs |
| `--offline PATH` | an nsetrader Series fixture (`<SYMBOL>_5m.json[.gz]`) or a folder of them; US Yahoo chart files are no longer read |
| `--stop-rule` | `auto`, `or_mid`, `or_low`, `pct` (`or_high` removed with the short side) |
| new: `--sessions N` | how many past sessions to look at (default 60, 20 to 250) |

## Changed defaults and rules

| setting | US | NSE |
| --- | --- | --- |
| session | 78 bars, 09:30-16:00 ET | 75 slots, 09:15 ... 15:25 IST (`market.session_slots(5)`) |
| horizon (`--until` default) | 16:00 (13:00 on early closes) | the plan's `flat_by`, capped at `market.flat_by(date)`: **15:15**, **15:05** on sessions before 2026-12-07. A plan `flat_by` later than that (a US `"15:55"`, or `"15:15"` on a 15:05 day) gives a warning and the cap |
| time exit | the close of the last bar before `--until` | the same: a trade still open is sold at the close of the bar that **ends** at the flat-by (15:10-15:15, or 15:00-15:05), the last price you can act on then. Same convention as `nsetrader/simulate.py` |
| pool | every full 78-bar session in 60 days of Yahoo data | the last `--sessions` (60) sessions before the plan's date, keeping those with every bar from 09:15 up to the `--until` bar. A provider gap there leaves the session out (listed in `short_sessions_left_out`); missing 15:15+ bars (closing-auction placeholders, which Moneycontrol often omits) do not. Slot draws are clamped to 1..last |
| history entries | first close above the range up to the last bar | the same, but the entry bar must close **before 14:30** (the entry window is half-open) and leave a bar to walk; entries round **up**, stops and targets **down** to the NSE tick, like trader-exit |
| history target R | computed from the plan's prices | the plan's declared `target_r` when it is within 0.05 of the prices' R (tick rounding), else the computed one |
| 1R verdict wording | R within 0.005 of 1 | R within 0.03 of 1 (a 1R target rounded down a tick still reads as a coin flip / lean) |
| closed days | NYSE holidays implied by the data | a plan date that is a weekend or an NSE holiday is refused (e.g. 24-Nov-2026, 15-Jan-2026); bars stamped on such days are dropped and counted |
| entry window | none | a warning when the entry bar closes outside 09:30-14:30 (trader-risk blocks it) |
| entry range | closes 9:35 AM to 3:55 PM | closes 09:20 to 5 minutes before the flat-by (15:10, or 15:00) |
| short plans | mirrored | refused: the Time Machine replays long day trades only (the long opening-range rule). A trader-pick intraday short plan (`direction` short, `side` sell) gets "this is a short plan (side sell): the Time Machine replays long day trades only ... A short's odds of target before stop are already in the picker's result" |
| swing plans (2026-11-24, k6) | none | a trader-pick swing plan (`product` CNC, `mode` swing, `interval` 1d, or `hold_until` after `date`) is refused in plain words, exit 1, no traceback: "this is a swing plan (... CNC, daily bars, held until ...): the time machine replays day trades only ... trader-pick already simulated this swing on daily bars" (its `probability` and `duration`) |
| live data | Yahoo only | `data.get_series` (Yahoo, then Moneycontrol; `$NSETRADER_FIXTURES` for fixtures); lookback = calendar days from 63 sessions before the plan's date to now |

## trader/timemachine.json

Every US key is kept: `created_by`, `created_at`, `source`, `data` (`symbol`, `interval`, `range`,
`last_bar`, `dropped`, `short_sessions_left_out`), `plan`, `mc` (all US keys: `replays`, `seed`,
`window`, `bars_left`, `p_target`, `p_stop`, `p_neither`, `p_green`, `median_close`, `p5_close`,
`p95_close`, `avg_R`, `r_at_target`, `band_paths`, `bands`, `sample_paths`, `hist`, `until`,
`pool_sessions`, `pool_from`, `pool_to`, `band_times`), `history` (`sessions`, `triggered`, `target`,
`stop`, `close`, `green`, `avg_R`, `rule`, `trades`), `verdict`, `verdict_notes`, `warnings`, `note`.

Value formats that changed: `created_at` IST ISO with `+05:30`; `source` is the provider that served
the bars (`"moneycontrol"`, `"yahoo"`, `"fixture"`) or `"offline"`; `data.range` is
`"last 60 sessions"`; `data.last_bar` is `"YYYY-MM-DD HH:MM IST"`; `mc.until` and `band_times` are IST
`"HH:MM"`; `history.trades[].time` is the entry bar's close in 24-hour IST; `plan.entry_time` is
`"HH:MM"`.

Added keys:

| key | value |
| --- | --- |
| `exchange`, `currency`, `timezone` | `"NSE"`, `"INR"`, `"IST"` (top level) |
| `disclaimer` | `nsetrader.DISCLAIMER` |
| `data.provider`, `data.adjusted`, `data.notes` | the Series' provider, split/bonus adjustment flag and the data layer's notes (fallbacks, dropped auction bars) |
| `data.dropped.not_trading_day` | bars stamped on a weekend or NSE holiday |
| `plan.exchange`, `plan.currency`, `plan.product` | `"NSE"`, `"INR"`, `"MIS"` |

## Worked example (real bars)

M&M.NS, Thu 2026-11-19 (a 15:05 flat-by day), entry ₹3,405.00 at 09:35 IST (bar 3), stop ₹3,378.10,
target ₹3,431.90 (1R), run at 09:40 IST, seed 19: 66 bars to 15:05, pool 58 sessions
(2026-08-21 to 2026-11-18; 2026-08-24 and 2026-11-12 left out for gaps). Target first 53.1 %, stop
first 36.5 %, neither 10.5 %, green 57.8 %, median at 15:05 ₹3,404.91 (90 % between ₹3,345.84 and
₹3,468.15), average R +0.163. History: 34 triggers, 14 target, 11 stop, 9 neither, average R +0.066.
Verdict: "Leans toward the target". The same bars re-stamped onto sessions after 2026-12-07 and replayed
to 15:15 give 53.3 % / 38.2 % / 8.4 % (the 15:15 horizon test).

## Tests and fixtures

- `python3 -m unittest tests.skills.test_timemachine` (50 tests, offline, about 13 s; the live test
  runs with `NSETRADER_LIVE=1`).
- Fixtures in `tests/fixtures/skills/trader-timemachine/`: `M&M.NS_5m.json.gz` and
  `BAJAJ-AUTO.NS_5m.json.gz`, 88 sessions 2026-07-17 to 2026-11-23 of real Moneycontrol 5-minute bars,
  captured 2026-11-24 with `data.get_series(sym, "5m", 130, providers=["moneycontrol"],
  use_cache=False)` and `data.write_fixture(s, "tests/fixtures/skills/trader-timemachine")`;
  `tick_sizes_nse.json` is a pinned copy of the NSE price-band tick table.
- Covered: the 75 slots, IST parsing, the 15:05 and 15:15 horizons (`market.flat_by`), `--until` and
  entry boundaries (09:15, 09:25 / 09:30, 14:25 / 14:30, 15:00 / 15:05, 15:10 / 15:15, 15:30),
  holidays (24-Nov-2026, 15-Jan-2026, weekend, holiday-stamped bars), short sessions, the 20-session
  minimum, today never in the pool, in-progress bars dropped, determinism and RNG stability, the
  verdict thresholds, `.NS` round trips (`M&M.NS`, `BAJAJ-AUTO.NS`, `m&m`, `M%26M.NS`, `NSE:M&M`,
  `.BO` refused), tick rounding of the history, the data layer path (`$NSETRADER_FIXTURES`), the
  exit -> time machine hand-off, the CLI and the ASCII chart.
- Live (run 2026-11-24 with the real clock): `timemachine.py run --write` on the plan from
  `exit.py plan ... --write` fetched M&M.NS through `nsetrader.data` (Yahoo HTTP 429, then Moneycontrol,
  about 5 s) and `timemachine.py chart --from` drew it; the 1R example run live gave exactly the
  fixture numbers (53.07 % / 36.47 % / 10.46 %, average R +0.163, history 34 / +0.066).
