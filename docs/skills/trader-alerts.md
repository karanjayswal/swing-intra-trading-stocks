# trader-alerts on NSE: what changed

`.claude/skills/trader-alerts/alerts.py` was converted from the US pack (NYSE hours, New York time,
1:00 p.m. early closes, dollars, Yahoo chart JSON and Stooq CSV) to NSE India. It imports `nsetrader`
(PROJECT_ROOT = three folders up from the script) for:

- the IST clock: `market.now_ist()` (honours `$NSETRADER_NOW`), `market.as_ist`;
- the NSE calendar and sessions: `market.session_status()` (state, holiday name, next open, entry
  window, minutes to flat-by, unknown-year warning), `market.is_trading_day`, `market.known_years`,
  `market.flat_by(session_date)`, `market.continuous_end`;
- symbols: `symbols.normalize` / `symbols.nse_code` (`.NS` kept exactly; `M&M.NS`, `BAJAJ-AUTO.NS`;
  `.BO` refused);
- prices: `data.quote()` (Yahoo, then Moneycontrol 1-minute bars with the previous close from daily
  bars, then the NSE bhavcopy; 429 circuit breaker; fixture provider for `--offline`);
- TLS: every request goes through `nsetrader.net` (proxy CA bundle, never unverified);
- money: `market.format_inr` (`₹2,407.00`, Indian grouping).

Deleted: `NYSE_HOLIDAYS`, `NYSE_EARLY_CLOSE`, the DST / New York clock (`eastern_offset`, `to_eastern`,
`eastern_to_utc`), the Yahoo URL / host fallback / 429 retry code, the Stooq URL and parser, the
`day-trader-skill/2.0` User-Agent, `_urlopen` / `_sleep` hooks.

## Command line (same shape)

`clock`, `quote`, `check`, `add`, `list`, `reset` with every US flag. Exit codes unchanged (`clock`
0 open / 1 closed; `check` 0 something rang / 1 nothing; `quote` 0 at least one quote).

| flag | NSE meaning |
| --- | --- |
| `--now` | IST (`"2026-11-20 15:05"`; `...Z` and `+HH:MM` converted; `" IST"` suffix accepted). Pins `$NSETRADER_NOW` for nsetrader while the command runs, so quotes are "as of" that time too |
| `--source` | **changed choices**: `auto` (default: nsetrader's order) / `yahoo` / `moneycontrol` / `nse-bhavcopy` / `fixture`. US `stooq` removed |
| `--offline DIR` | **changed**: a folder of nsetrader fixture Series (`<SYMBOL>_5m.json.gz`, `<SYMBOL>_1d.json.gz`), not `yahoo-<T>.json` / `stooq-<T>.csv` |
| `--at` | IST `HH:MM` |
| `--before-close` | kept, accepted, does nothing (NSE has no early closes) |
| `--symbol`, `quote SYM...` | normalized to `.NS` |

## Changed defaults and behaviour

| setting | US | NSE |
| --- | --- | --- |
| clock | New York, DST | IST (UTC+05:30) |
| session | 09:30-16:00, early closes 13:00 | 09:15-15:30, no early closes; holidays from `nse_holidays.json` (24-Nov-2026, 15-Jan-2026 ...); Muhurat counts as closed |
| opening bell | 09:30 | 09:15 |
| plan flat-by default | plan `flat_by`, else config, else 15:55 | plan, else config, else `market.flat_by(plan date)`: **15:15**, **15:05 for sessions before 2026-12-07**; anything later is pulled back to that limit with a `note` on the rule |
| swing plans (2026-11-24, k6) | none | `add --from-plan` on a swing plan (`product` CNC, `mode` swing, `interval` 1d, or `hold_until` after `date`): the stop and target rules get `"date"` = the first session and `"until"` = `hold_until` (watched every session in between), and one time rule `<code>-time-exit` on `hold_until` at `time_exit.at` (else `market.flat_by(hold_until)`); no "flat by close" rule on the entry day. Its ring says "This is the swing's time exit ... flatten --symbol '...' --product CNC" |
| after a stop / target rings (2026-11-24) | "a bracket's legs already sit at the broker" | by the rule's `product`: an **MIS target** is a modify that must be sent now ("move the exit now: ticket.py target --symbol '...' --stop-order-id ..."); an MIS stop is the SL sell placed after the fill (check, record, else flatten); a **CNC** stop / target is the GTT OCO's leg (T+1, TPIN/DDPI; else flatten --product CNC); no product: both |
| intraday short plans (2026-12-01, docs/design/shorts-zones.md) | none | `add --from-plan` reads `direction` / `side`: a plan with `direction` "short" (or `side` "sell") gives `<code>-plan-stop`, `<code>-plan-target` and `<code>-flat-by` with `"side": "short"`. The stop rings at or **above** its price, the target at or **below**; the rings say "Cover the short: buy the shares back", and the advice is the short's (the SL BUY after the sale, `ticket.py target` modifying it into a LIMIT buy, `flatten` writing the covering BUY). The flat-by time is unchanged (`market.flat_by(plan date)`), worded "cover it". Refused: a swing short (CNC / swing / 1d / `hold_until` after `date`: "it cannot exist"), levels not target < entry < stop ("the alerts would point the wrong way"), `direction` and `side` disagreeing. Long plans unchanged |
| status after the flat-by (2026-11-24) | "Flat by 15:05 in 0 min" | "The flat-by 15:05 has passed: every day trade should already be closed" (`clock` and `check`, open session at or after `flat_by`) |
| `before_close` | rings 3 h earlier on early closes | no effect |
| price rules on a stale quote | rang on whatever quote came back | while NSE is open only a quote from today's session counts (before 09:20 the delayed quote is still yesterday's close), and a dated rule only counts a quote from its own date |
| `pct_move` | any quote | only a quote from today's session (a holiday never replays the last move) |
| rule ids | `tsla-plan-stop` | `<nse code lower, & dropped>-plan-stop`: `tcs-plan-stop`, `mm-plan-stop` (shell-safe since 2026-11-24: an unquoted `m&m-plan-stop` backgrounded the command), `bajaj-auto-flat-by`; `reset` still finds an old `m&m-...` id |
| state stamps (`trader/state/alerts.json` `rung.*`, `last_check`) | UTC `...Z` | IST ISO (`2026-11-20T15:05:00+05:30`); old UTC stamps are still read |
| messages | `$`, "New York" | `₹`, "IST"; the flat-by alert adds the closing-auction note before 4-Dec-2026 and the MIS square-off note |
| `clock --json` / `check --json` `market` | `now_new_york`, `open`, `reason`, `early_close`, `opens`, `closes`, `next_open`, `calendar_known`, `weekday`, `date` | same keys except **`now_new_york` -> `now_ist`**; `early_close` is always null; added `state`, `holiday_name`, `timezone`, `flat_by`, `entry_window`, `in_entry_window`, `minutes_to_flat_by`, `warnings` |
| quote dict (`quote --json`) | `symbol, price, open, high, low, prev_close, time, currency, source` | `symbol, price, prev_close, change_pct, time` (UTC Z), `time_ist`, `currency: "INR"`, `exchange: "NSE"`, `source` (the nsetrader provider), `delayed: true`, `notes`; `open/high/low` dropped (nsetrader's quote has none) |

## Files (shapes kept, keys added)

| file | kept | added |
| --- | --- | --- |
| `trader/prices.json` | `as_of` (UTC Z), `source`, `note`, `prices.<SYM>`, `detail.<SYM>.prev_close/time/source/fetched` (UTC Z) | `as_of_ist`, `currency: "INR"`, `exchange: "NSE"`, `detail.<SYM>.change_pct`, `.time_ist`, `.fetched_ist`, `.currency`. Keys are `.NS` symbols (`M&M.NS`). `source` is the comma list of providers used |
| `trader/alerts.json` | `rules[]` with `id, type, symbol, price, pct, ref, direction, at, label, before_close, date, rearm, note` | `note` on a flat-by rule whose time was pulled back; `until` (YYYY-MM-DD, the last date a ranged rule is watched; only a quote from a session in [`date`, `until`] rings it); `product` ("MIS" / "CNC", on rules from a plan); `side` ("short" on the stop, target and flat-by rules of an intraday short plan: stop above, target below; absent = long) |
| `trader/state/alerts.json` | `rung`, `last_check` | (values now IST ISO) |
| `trader/plan.json` (read) | `symbol, stop, target, stop_label, target_label, flat_by, date` | trader-pick's `product`, `mode`, `interval`, `hold_until`, `time_exit` (swing plans); `direction`, `side`, `entry` (an intraday short plan) |
| `trader/config.json` (read) | `flat_by` | |
| `trader/portfolio.json` (read) | `positions[].ticker` / `.symbol` | |

## Tests

`python3 -m unittest tests.skills.test_alerts` (40 tests, offline; since 2026-11-24 also the M&M.NS swing
plan `plan-mm-swing.json` watched 20-Nov to 27-Nov with its time exit, range rules, the MIS target advice,
shell-safe ids and the after-flat-by wording; since 2026-12-01 the M&M.NS intraday short
`plan-short-mm.json` on 18-Nov, a target day, with the mirrored stop / target, the cover wording and
advice, the 15:05 flat-by, the refusals (swing short, levels the wrong way, direction vs side) and the
long plans unchanged): NSE holidays 24-Nov-2026 and
15-Jan-2026, weekends, 09:14 / 09:15 / 09:29 / 09:30 / 14:29 / 14:30 / 15:04 / 15:05 / 15:14 / 15:15 /
15:29 / 15:30 boundaries, flat-by 15:05 before 7-Dec-2026 and 15:15 after, `.NS` round trips
(`m&m`, `M%26M.NS`, `BAJAJ-AUTO.NS`, `.BO` refused), quotes through `nsetrader.data.quote`, the
prices.json shape, and three real days from `tests/fixtures/skills/trader-alerts/` (TCS.NS 20-Nov
neither, BAJAJ-AUTO.NS 16-Nov stop, M&M.NS 19-Nov target). Live: `NSETRADER_LIVE=1`.
