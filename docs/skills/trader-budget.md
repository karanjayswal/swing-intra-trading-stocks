# trader-budget on NSE: what changed

`.claude/skills/trader-budget/size.py` was converted from the US pack (dollars, New York time, Alpaca's
`place_stock_order` bracket) to NSE India. It imports `nsetrader` for the IST clock (`market.now_ist`,
`market.parse_now`, `$NSETRADER_NOW`), the session flat-by (`market.flat_by`), tick rounding
(`market.round_to_tick`: entry and buy limits UP, stops, stop limits and targets DOWN; inside
`market.tick_reference(plan["tick_ref_close"])` when trader-pick's plan gives the previous month-end close,
so the prices sit on the month's NSE tick, and the order's `plan` keeps `tick_ref_close` for trader-risk), rupees
(`market.format_inr`), `.NS` symbols (`symbols.normalize`, `nse_code`), the sizing
(`costs.size_position`: the risk budget includes the charges of both legs; `costs.charges`) and delayed
quotes (`data.quote` for `--quote`).

Deleted: the New York / DST clock, cent rounding, dollar formatting, the Alpaca string-typed bracket,
fractional and notional orders (NSE shares are whole), the `--cents` behaviour (the flag is accepted and
hidden).

## Command line (same shape, flags added)

`size.py [--plan] [--config] [--budget] [--limit [PRICE]] [--prices] [--portfolio] [--now] [--write [PATH]]
[--json]`, weights mode `--weights` / `--targets` / `--top` / `--whole-shares`; exit 0 = an order, 1 = a
refusal or an error. Added:

| flag | meaning |
| --- | --- |
| `--risk` | the most to lose on this trade: rupees (`30000`, `30,000`, `₹30,000`, `Rs 30,000`, `30k`, `0.3L`, `2 crore`) or a percent of the budget (`1%`). "I can risk ₹30,000" = `--risk 30000` |
| `--budget` | now also accepts `1L`, `₹1,00,000`; `--capital` is a hidden alias |
| `--buy-above [PRICE]` | an SL (stop-limit) buy that triggers at PRICE (or the plan's entry) |
| `--product MIS\|CNC` | intraday (default: the plan's, else the config's, else MIS) or delivery/swing |
| `--amo` | queue a CNC entry as an after-market order |
| `--quote` | a fresh delayed quote through `nsetrader.data.quote` (used only when under 15 minutes old) |
| `--state` | `trader/state/broker.json`, read for the order tag's ticket number |

## How it sizes and what it writes

1. The reference price: `--limit`; else the plan's entry, or a fresh higher price (prices.json or
   `--quote`, under 15 minutes old; with NSE shut, a price from the last completed session counts, with
   a note, so an evening AMO is checked against the close). The price is read for a `--limit` order too
   (for the refusals below). The buy is a **marketable LIMIT** at reference x (1 + `entry_buffer_pct`, 0.1%) rounded
   up (research: never MARKET; Kite's API MARKET / SL-M orders need market protection); `--limit` is a
   plain LIMIT; `--buy-above` or a plan with `"entry_type": "stop"` is an SL buy (trigger = the level,
   limit = + the buffer); a plan with `"entry_type": "limit"` (trader-pick) is a LIMIT at its entry.
2. The stop: the plan's stop rounded down (never moved); an SL sell with the limit `stop_limit_gap_pct`
   (0.25%) lower, rounded down (`"stop_order_type": "SL-M"` gives SL-M with `market_protection: -1`).
3. The size: `costs.size_position(capital = the smallest money limit, entry = the buy limit, stop = the
   stop's limit, target, product, risk_amount = the risk budget)`: the largest whole quantity whose loss
   at the worst-case prices plus both legs' charges fits the risk budget. The four limits are reported
   (max loss, position cap, max order, cash after the buffer) with the one that decided. The risk budget:
   `--risk`, else `max_loss_per_trade`, else the plan's `risk_budget` (trader-pick) when the config has
   no `max_loss_per_trade`, else `risk_pct`, else 1% of the budget. The budget: `--budget`, else
   `budget`, else the plan's `capital`.
4. Refusals (no order written): zero shares (one share already risks more), reward:risk under
   `min_reward_risk` (from the expected fill to the stop trigger), under `min_order`, stop not below /
   target not above the entry, an intraday plan for another day, a swing plan past its `valid_until`,
   blocked symbol, a sell plan that is not a short plan (stop below the entry), a CNC / AMO / swing short,
   NRML / MTF, a flat_by later than 15:15, `--amo` on MIS. Since 2026-12-01 a short plan (`"direction":
   "short"`, from /trader-pick) is sized as an intraday MIS short: a SELL entry (marketable LIMIT sell =
   reference - the buffer, rounded down; LIMIT sell; or an SL sell below the level), ONE SL BUY stop after the
   fill (rounded up, limit + the gap), the target / flat-by as modifies of it (`ltp <= target`;
   `{ltp_x_1.005_rounded_up}`); sized from the sell limit up to the stop's buy limit with both legs' charges;
   the order adds `"position_side": "short"` and `plan.direction` / `plan.side` "short"; its sizing has
   `"side": "sell"`, `"direction": "short"`, `entry_kind` "sell_below" for an SL sell, `sell_charges`
   (docs/design/shorts-zones.md §8). Added 2026-11-24 (the
   same cases trader-risk now blocks): a price at or below the stop ("already stopped out") or at or
   above the target ("the move has already happened"), whatever the entry type (it used to be ignored:
   "a lower price never shrinks the risk"); an intraday plan at or past its `valid_until` time; an AMO
   that reaches NSE (the next session) after a swing plan's `valid_until`; a **provisional** plan
   (`provisional` true, or `next_session_plan` on MIS): before its session "re-run after 09:30 that
   day", on the session day before 09:30 "the opening range is not complete yet", after 09:30 "re-run
   /trader-pick (or trader-entry and trader-exit) for confirmed levels". trader-budget never sizes the
   pre-open levels: the opening range decides them.
5. Warnings: a risk budget over 10% of the budget; cash plus buy charges above the money available;
   `--risk` above the config's per-trade limit when the loss is too ("trader-risk will block it until the
   config says so"); an MIS sizing at or after 14:30. Without a `trader/config.json` the messages say
   "the default" ("budget: no trader/config.json, so the plan's capital ... is used and the pack's
   default rules apply", "the default flat_by (none in trader/config.json)", "with no
   trader/config.json, trader-risk holds every trade to the default ₹5,000 (1% of the budget)"), never
   "your config". `load_config` marks what the file set (`_file`, `_keys`).

## trader/orders.json (written)

The document keeps every US key: `created_by` ("trader-budget"), `created_at` (now IST ISO with `+05:30`,
was UTC `Z`), `status` ("proposed"), `paper`, `note`, `source`, `orders` (ONE order). Added: `broker`
(the config's, default "paper"), `currency` ("INR"), `exchange` ("NSE"), `timezone` ("IST"),
`disclaimer`.

The order keeps every US key the risk and broker scripts read, with NSE values: `symbol` (`.NS`, exactly
as given), `side` ("buy"), `qty` (string, whole shares), `type` ("limit", or "stop_limit" for an SL buy),
`time_in_force` ("day"), `limit_price` (string, rupees), `stop_price` (SL buy only), `order_class`
("bracket": the entry plus its protective legs; Kite has no bracket order, the legs do it),
`take_profit_limit_price`, `stop_loss_stop_price`, `stop_loss_limit_price` (strings), `why`, `plan`.
`plan` keeps `entry` (the expected fill), `stop`, `target`, `risk_per_share` (now the worst case: buy
limit minus the stop's limit), `max_loss` (gross, rupees), `setup`, `entry_time`, `flat_by`, and adds
`entry_limit`, `stop_limit`, `risk_per_share_plan`, `max_loss_net`, `charges_at_stop`,
`profit_at_target_net`, `risk_budget`, `risk_budget_source`, `product`, `date`, `reward_risk`, and
(2026-11-24, for trader-risk's stale / expired / provisional checks and its no-config budget)
`valid_until`, `hold_until`, `mode` ("intraday" / "swing"), `provisional`, `next_session_plan`, `budget`
(the budget it was sized with).

Added on the order (the Kite entry, per `docs/research/brokers-india.md` §3.4): `variety` ("regular" /
"amo"), `exchange` ("NSE"), `tradingsymbol` (the bare NSE code: "M&M", "BAJAJ-AUTO"), `transaction_type`
("BUY"), `quantity` (integer), `product` ("MIS" / "CNC"), `order_type` ("LIMIT" / "SL"), `price`,
`trigger_price` (SL), `validity` ("DAY"), `tag` (`tr` + YYMMDD + ticket number + role, e.g.
`tr26111901e`), `mode` ("place"), `tool` ("orders"), `legacy_tool` ("place_order"), `broker` ("kite"),
`currency`, `style` ("intraday" / "swing"), `flat_by` (MIS: "15:05" before 2026-12-07, else "15:15";
CNC: null), and `legs`:

- MIS: `entry` (now) -> `stop` (`after_entry_fill`, `qty_from: entry.filled_quantity`, SL sell, tag
  `...s`) -> `target` (`ltp >= <target>`, a `modify` of `{stop.order_id}` into a LIMIT at the target) ->
  `flatten` (`at <flat_by - 10 min> IST`, a `modify` into a LIMIT at `{ltp_x_0.995_rounded_down}`).
- CNC: `entry` (now, or "now, as an AMO ...") -> `gtt_oco` (`after_entry_fill`, tool `gtt`, legacy
  `place_gtt_order`, two-leg SELL CNC: stop trigger + its limit, target trigger + a limit 0.2% under it,
  `last_price: "{ltp}"`).

Each leg is `{"role", "when", "tool", "legacy_tool", "args"}`; `args` is exactly what is sent to Kite
for that leg, after its own risk check and yes. Weights-mode orders are CNC marketable LIMIT buys with
the same Kite fields and no legs; the weights result keeps the US keys `dollars` and `min_order_usd`
(rupees, the same as the added `rupees` and `min_order`) and adds `currency`, `price` and `shares` on
every position (whole shares are always on).

## trader/config.json (read; `config.example.json`)

| key | US | NSE |
| --- | --- | --- |
| `currency` | (none) | `"INR"` (added) |
| `budget` | 5000 | 100000 (rupees) |
| `cash_buffer_pct` | 10 | 10 |
| `max_position_pct` | 75 | 90 |
| `max_order_usd` / `min_order_usd` | 4000 / 5 | `max_order` 90000 / `min_order` 500 (added; the `_usd` names are still read as rupees) |
| `max_loss_per_trade_usd` | 50 | `max_loss_per_trade` 1000 (added; 1% of ₹1 lakh) |
| `max_daily_loss_usd` | 150 | `max_daily_loss` 3000 (added) |
| `risk_pct` | (none) | added, optional: % of the budget when there is no `max_loss_per_trade` (default 1) |
| `max_trades_per_day` | 3 | 3 |
| `max_orders_per_day` | 10 | 20 |
| `min_reward_risk`, `require_stop` | 1.0, true | unchanged |
| `no_entries_before` / `no_entries_after` | 09:45 / 15:30 New York | 09:30 / 14:30 IST |
| `flat_by` | 15:55 | 15:15 (DESIGN §8; 15:05 in effect before 2026-12-07) |
| `product` | (none) | `"MIS"` (added) |
| `entry_buffer_pct`, `stop_limit_gap_pct`, `stop_order_type` | (none) | 0.1, 0.25, `"SL"` (added) |
| `fractional` | false | false (always: whole shares) |
| `broker` | "alpaca" | `"paper"` (DESIGN §8); live is `"kite"` |
| `paper`, `blocked`, `allow_options`, `allow_margin`, `allow_short` | | unchanged |
| `pdt_guard` | false | removed (no NSE equivalent; trader-risk ignores it with a warning) |
| `sec_user_agent` | a SEC contact string | removed from the example (the NSE skills do not call SEC) |

`targets.example.json`: the US 13F split is replaced by an illustrative five-stock NIFTY 50 split
(RELIANCE.NS, HDFCBANK.NS, TCS.NS, M&M.NS, BAJAJ-AUTO.NS).

## Worked example (real bars)

M&M.NS, Thu 2026-11-19, trader-exit's plan from the Moneycontrol 5-minute bars: entry ₹3,405.00 at 09:35,
stop ₹3,378.10 (opening-range midpoint), target ₹3,458.80 (2R), flat by 15:05. Example config: buy LIMIT
₹3,408.50, SL ₹3,378.10 / ₹3,369.60, worst-case risk ₹38.90; limits 23 / 26 / 26 / 26 -> **23 shares**
(₹78,395.50), max loss ₹894.70 + ₹74.04 charges = ₹968.74, about ₹1,081.79 at the target after
charges. "I can risk ₹30,000" with a ₹10 lakh budget: 264 shares (the 90% position cap decides; the risk
alone allows 747), max loss ₹10,632.74. BAJAJ-AUTO.NS on the ₹1 tick: LIMIT ₹10,556, SL ₹10,486 /
₹10,459, 8 shares. TCS.NS CNC AMO: SL buy ₹2,502.00 / ₹2,504.60, GTT OCO ₹2,400.00 / ₹2,655.00, 8 shares,
₹943.60 at risk.

## Tests and live run

- `python3 -m unittest tests.skills.test_budget` (35 tests, offline). Fixtures:
  `tests/fixtures/skills/trader-budget/` (plans made by trader-exit itself from real bars, a trader-pick
  style swing plan, pinned tick and charges tables) and `tests/fixtures/skills/trader-risk/` (the orders
  it writes; the tests check the files are, key for key, what it writes and that trader-risk passes
  them). `--quote` runs offline on `tests/fixtures/skills/trader-broker/`.
- Covered: the India config contract, the M&M.NS numbers, `costs.size_position` equality, the Kite order
  and legs key by key, the ₹1 tick, `--risk` parsing (rupees, lakh, crore, %), "I can risk ₹30,000",
  the default 1% risk, each limit binding, the stop never moved, fresh / stale / lower prices,
  `--quote`, portfolio cash, every refusal, the 15:05 / 15:15 flat-by and the tag date, CNC + GTT, AMO,
  `valid_until`, trader-pick's `entry_type` / `capital` / `risk_budget`, weights mode in whole shares,
  `.NS` round trips (M&M.NS, BAJAJ-AUTO.NS, `m&m`, `M%26M`, `.BO` refused), CLI and JSON.
- Live (2026-11-24 02:59 IST, the real clock, a holiday): `size.py --quote --amo --write` on the TCS.NS
  swing plan fetched a quote through `nsetrader.data` (Yahoo skipped after HTTP 429, Moneycontrol:
  ₹2,460.00 at 2026-11-23 15:30), correctly did not use it (older than 15 minutes), sized 8 shares and
  wrote the order with its GTT leg in 8.7 s. Exit code 0.
