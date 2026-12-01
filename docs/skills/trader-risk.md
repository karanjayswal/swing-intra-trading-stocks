# trader-risk on NSE: what changed

`.claude/skills/trader-risk/check.py` was converted from the US pack (NYSE hours, New York time, dollars,
Alpaca's `place_stock_order` fields) to the NSE cash market. It imports `nsetrader` (PROJECT_ROOT = three
folders up from the script) for the IST clock (`market.now_ist`, `market.parse_now`, honours
`$NSETRADER_NOW`), the NSE calendar (`is_trading_day`, `holiday_name`, `is_muhurat`, `holiday_warning`,
`next_trading_day`), the session (`OPEN`, `CLOSE`, `ORB_END`, `ENTRY_END`, `flat_by(d)`,
`continuous_end(d, fo)`, `session_status`), tick sizes (`round_to_tick`, `tick_size`), rupees
(`format_inr`), `.NS` symbols (`symbols.normalize`, `nse_code`, `is_fo`), Indian charges
(`costs.charges`) and delayed quotes (`data.quote`, provider fallback Yahoo -> Moneycontrol -> NSE, for
`--quote`).

Deleted: the NYSE holiday table and the 1:00 p.m. early-close table, the New York / DST clock
(`eastern_offset`, `to_eastern`, ...), the US ticker regex, the OCC option regex, the US "send numbers as
strings" warning, and the pattern-day-trader check (`day_trades`, `business_days`).

## Command line (same shape)

`check.py [--orders] [--config] [--portfolio] [--prices] [--state] [--now] [--today] [--out] [--no-write]
[--json]`, exit 0 = every order passed, 1 = a block or an error. Added: `--quote` (fresh delayed quotes for
every order's symbol through `nsetrader.data.quote`; used as fresh prices when under 15 minutes old).
`--now` is IST (`"2026-11-19 09:36"`, `"09:36"` = today, `...Z` / `+05:30` accepted); `--today` is an IST date.

## Rules that changed

| rule | US | NSE |
| --- | --- | --- |
| clock | New York, DST | IST (UTC+05:30), `market.now_ist()` |
| calendar | NYSE holidays 2026-27, early closes | NSE CM holidays from `nse_holidays.json` (24-Nov-2026 Prakash Gurpurb, 15-Jan-2026 Municipal Corporation Election - Maharashtra, ...); Muhurat day closed; a year without NSE's list = weekdays open + warning |
| session | 09:30-16:00 | 09:15-15:30 (half-open); a stock with derivatives stops continuous trading at 15:15 on sessions 3-Aug ... 4-Dec-2026 (`market.continuous_end`) |
| intraday window | `no_entries_before` 09:45, `no_entries_after` 15:30, `t > after` blocks | 09:30 / 14:30, half-open (`t < before` or `t >= after` blocks); 09:15-09:30 is named the opening range |
| flat-by | not checked | MIS entries blocked at or after the flat-by: min(config, order, `market.flat_by(today)`) = 15:15, or 15:05 before 2026-12-07; a flat_by later than 15:15 blocks; a config 15:15 on a 15:05 day moves up (info line) |
| products | none | `MIS` (intraday: window + flat-by) and `CNC` (swing: market open only, or an AMO); `NRML` (F&O) blocked as an asset, `MTF` blocked as margin unless `allow_margin` |
| AMO | none | `"variety": "amo"` only for CNC, only in Kite's AMO hours 16:00-08:58 IST excluding 01:00-05:30 (brokers-india.md §2), blocked during market hours; warning with the session it reaches NSE |
| loss | qty x (entry - stop) | qty x (entry limit - the stop's limit price) **plus the charges of both legs** (`costs.charges`, product-aware), against `max_loss_per_trade` (rupees), else `risk_pct` % of the budget (default 1%, DESIGN §1) |
| reward:risk | from the loss entry | from the expected fill (plan entry or a fresh higher price, capped at the limit) to the stop trigger, as trader-exit sets it; the worst case (the limit to the target vs the limit to the stop's limit, `reward_risk_worst`) is printed too, with a warning when it is under `min_reward_risk` (added 2026-11-24) |
| stale / expired (added 2026-11-24) | not checked | entries only: an MIS order whose `plan.date` (else the orders file's `created_at`) is not today (`stale:`); now at or past an intraday `plan.valid_until` time (`expired:`); a CNC order that reaches NSE (today, or an AMO's session: the next trading day, or today before 09:15) after `plan.valid_until` (else `plan.date`) or `plan.hold_until` (`expired:`) |
| provisional (added 2026-11-24) | none | entries only: `plan.provisional`, or `plan.next_session_plan` on MIS: the levels wait for the 09:15-09:30 opening range (`provisional:`) |
| price through the levels (added 2026-11-24) | none | entries only: a fresh price (prices.json / `--quote`, under 15 minutes; with NSE shut, a price from the last completed session) at or below the stop trigger (`stopped out:`), or at or above the target (`target:`) |
| daily loss | sum of today's `max_loss` | sum of today's `max_loss_net` (with charges; `max_loss` for older records), default limit 3 x the per-trade limit |
| order format | Alpaca: strings, notional, brackets, `gtc` | Kite: whole shares only, no notional, MARKET / SL-M need `market_protection`, SL trigger/limit sides, every price (also in the legs) on the NSE tick (the month's tick: checked inside `market.tick_reference(plan.tick_ref_close)` when the order's plan carries the previous month-end close, added 2026-11-24), the Kite and US fields must agree, variety co/bo/iceberg/auction and autoslice blocked, a product is required, GTT only for CNC, a stop leg must wait for the entry fill, no GTC on a regular order, no extended hours |
| asset | US ticker regex, OCC options, crypto | `symbols.normalize` (`.BO`, indices, junk refused), F&O (exchange NFO/BFO, `...CE/PE`, `...FUT`) unless `allow_options`, crypto, any exchange but NSE; a code not in NSE's EQ-series list (`symbols.universe("all")`, the bundled EQUITY_L) blocks an entry with a refresh hint and is a warning on an exit (added 2026-11-24: `AAPL` read as `AAPL.NS` used to pass) |
| short | sell more than held | blocked, except a planned intraday short (2026-12-01): MIS, an SL BUY stop leg above the entry placed after the sale fills, not a swing / AMO plan; then every entry rule mirrored (max loss from the sell limit to the stop's buy limit with charges, 09:30-14:30 before the flat-by, stopped out at or above the stop, cash behind the sale). A CNC / swing short is always blocked, even with `allow_short`; a BUY that covers a short is an exit (docs/design/shorts-zones.md §8) |
| cash | "that would be margin" | "margin or MIS leverage (up to 5x at Indian brokers); this pack uses none" |
| pattern day trader | `pdt_guard` (FINRA's $25,000 rule, 3 day trades in 5 days) | **dropped**: NSE has no such rule. A config with `pdt_guard: true` is accepted and ignored with a warning; `today.day_trades_5d` is always null |
| money | `$1,250` | `₹1,23,456.70` (Indian grouping; whole rupees without `.00` in sentences) |

Why the pattern-day-trader rule is gone: it is a US FINRA margin-account rule. Indian equity brokers have
no equivalent count of day trades; the limits that matter here are the rupee loss limits, trades per
day and orders per day, which this check keeps, plus SEBI's upfront-margin rules (which only matter with
leverage, and this pack uses none).

## Defaults (`DEFAULTS`, the same as trader-budget's)

| key | US | NSE |
| --- | --- | --- |
| `currency` | (none) | `"INR"` (added) |
| `cash_buffer_pct` | 10 | 10 |
| `max_position_pct` | 75 | 90 |
| `max_order_usd` | 4000 | `max_order`: none (added; `max_order_usd` read as rupees) |
| `min_order_usd` | 5 | `min_order`: 500 (added) |
| `max_loss_per_trade_usd` | 50 | `max_loss_per_trade`: none -> `risk_pct` (added, default 1% of the budget) |
| `max_daily_loss_usd` | 150 | `max_daily_loss`: none -> 3 x the per-trade limit (added) |
| `max_trades_per_day` | 3 | 3 |
| `max_orders_per_day` | 10 | 20 (an intraday trade is up to four Kite calls) |
| `no_entries_before` / `no_entries_after` | 09:45 / 15:30 | 09:30 / 14:30 |
| `flat_by` | 15:55 | 15:15 (15:05 in effect before 2026-12-07) |
| `broker` | (alpaca) | `"paper"` |
| `pdt_guard` | false | removed from the defaults; ignored with a warning if set |

The US money-limit names (`max_loss_per_trade_usd`, `max_daily_loss_usd`, `max_order_usd`,
`min_order_usd`) are still read, as rupees, when the India name is absent (a warning says so). `capital`
is read as `budget` when `budget` is missing.

## Files

**`trader/orders.json`** (read): the document and each order keep every US key (see
`docs/skills/trader-budget.md` for the full shape). Read in addition: `exchange`, `tradingsymbol`,
`transaction_type`, `quantity`, `product`, `order_type`, `price`, `trigger_price`, `validity`, `variety`,
`tag`, `market_protection`, `autoslice`, `mode`, `order_id`, `tool`, the GTT fields, `legs` and
`flat_by`, and from `plan`: `entry`, `stop`, `target`, `flat_by`, `product`, `date`, `valid_until`,
`hold_until`, `mode`, `provisional`, `next_session_plan`, `budget`. The document's `created_at` dates an
intraday order without `plan.date`. A Kite-only order (no US keys) works too. The fingerprint
(`FINGERPRINT_FIELDS` + `PLAN_FINGERPRINT_KEYS`, shared with trader-broker) covers the US keys, the Kite
keys, `legs`, `flat_by`, `style` and those plan keys (since 2026-11-24: an order whose flat-by or plan
dates were edited after a PASS is no longer READY); `why` and the other plan notes are left out.

No `budget` in the config and no portfolio: the largest `plan.budget` (else `plan.capital`) of the orders
is the account, with a warning (added 2026-11-24, so a fresh folder checks against the same budget
trader-budget sized with; the per-trade limit is still the config's, else 1% of it).

**`trader/prices.json`** (read): trader-alerts' shape; keys are `.NS` symbols; the price time is
`detail.<sym>.time`, else `time_ist`, else `fetched`, else `as_of`.

**`trader/portfolio.json`** (read): `positions[].ticker` (or `symbol`) normalized to `.NS`; added:
`positions[].product` is used for a sell with no product.

**`trader/state/broker.json`** (read): placed records today; `max_loss_net` preferred over `max_loss`.

**`trader/state/risk.json`** (written). Every US key is kept: `date`, `now_new_york` (kept for the shape;
it now holds the IST time, the same as `now_ist`), `paper`, `results`, `pass`, `block`, `warnings`,
`cash_after`, `today` (`day_trades_5d` always null), `checked_at` (now IST ISO with `+05:30`, was UTC
`Z`), `orders_file`, `prices_as_of`. Added: `now_ist`, `timezone`, `currency`, `exchange`, `market`
(`state`, `holiday_name`, `flat_by`, `entry_window`, `next_open` from `market.session_status`), `limits`
(`max_loss_per_trade`, `max_daily_loss`, `max_trades_per_day` as applied), `notes` (the `--quote`
lines), `disclaimer`. Each result keeps `index`, `symbol` (`.NS`), `side`, `kind`, `amount`, `value_usd`
(kept for the shape; rupees, the same as `value`), `entry_ref`, `entry_ref_from`, `stop`, `target`,
`risk_per_share`, `max_loss`, `reward_risk`, `fingerprint`, `verdict`, `reasons`, `warnings`, `info`, and
adds `value`, `exchange`, `tradingsymbol`, `product`, `variety`, `order_type`, `entry_expected`,
`stop_limit`, `charges_at_stop`, `max_loss_net`, `reward_risk_worst`.

## Worked example (real bars)

M&M.NS, Thu 2026-11-19 (Moneycontrol 5-minute bars, opening range ₹3,354.80-₹3,401.40, the 09:30 bar
closed at ₹3,405.00). trader-budget's order (23 shares, LIMIT ₹3,408.50, SL ₹3,378.10 / ₹3,369.60, target
₹3,458.80) at 09:36: PASS, max loss ₹894.70 + ₹74.04 charges = ₹968.74 of the ₹1,000 limit, reward:risk
2.00, flat by 15:05. 24 shares: BLOCK (₹1,008.88). Window boundaries that day: 09:14 closed, 09:15 / 09:29
before 09:30, 09:30 and 14:29 pass, 14:30 shut, 15:05 at the flat-by, 15:15 closing auction, 15:30
closed. TCS.NS CNC AMO (8 shares, ₹943.60 at risk): PASS at 20:00 on the 24-Nov holiday, BLOCK at 10:15
the same day and at 03:00 (AMO hours).

## Tests and live run

- `python3 -m unittest tests.skills.test_risk` (64 tests, offline, about 0.5 s). Fixtures:
  `tests/fixtures/skills/trader-risk/` (orders written by `size.py`, a prices.json) and the pinned tick /
  charges tables in `tests/fixtures/skills/trader-budget/`; `--quote` runs offline on
  `tests/fixtures/skills/trader-broker/` (real M&M.NS bars, `$NSETRADER_FIXTURES`). README.md files there
  have the commands.
- Covered: holidays (24-Nov-2026, 15-Jan-2026, weekend, Muhurat Sunday, the unpublished 2027 list), the
  09:14 / 09:15 / 09:29 / 09:30 / 14:29 / 14:30 / 15:05 / 15:15 / 15:30 boundaries on a 15:05 day and
  14:30 / 15:14 / 15:15 on Tue 2026-12-08 (15:15 flat-by), CNC regular vs AMO hours (16:00, 00:30,
  03:00, 06:00, 08:57, 08:58), the closing-auction cut-off for CNC, `.NS` round trips (`m&m`, `M%26M.NS`,
  `BAJAJ-AUTO.NS`, a Kite-only order, blocked lists by bare code), ₹0.10 and ₹1 tick checks, every Kite
  format rule, F&O / BSE / index / crypto / NRML / MTF, charges in the loss, daily loss and trade limits,
  batch accounting, exits never blocked, fresh / stale / lower prices, `$NSETRADER_NOW`, CLI and JSON;
  since 2026-11-24 also yesterday's MIS order, an expired `valid_until` (intraday time, swing date, an AMO
  that reaches NSE after it), `hold_until`, provisional plans, the 13-Nov TCS.NS order at 12:00 (quote
  ₹2,415.40 under the ₹2,421.80 stop, `--quote` on `tests/fixtures/market`), a price at the target, the
  last close with NSE shut, an unlisted `AAPL`, the worst-case reward:risk (1.23 vs 0.77) and the
  no-config budget.
- Live (2026-11-24 03:00 IST, the real clock, a holiday): `check.py --quote` fetched TCS.NS through
  `nsetrader.data` (Yahoo skipped after its HTTP 429, Moneycontrol answered: ₹2,460.00, the 23-Nov
  close) and blocked the AMO because 03:00 is inside Kite's 01:00-05:30 AMO blackout. Exit code 1.
