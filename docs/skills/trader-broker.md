# trader-broker on NSE: what changed

`.claude/skills/trader-broker/ticket.py` and `SKILL.md` were converted from the US pack (Alpaca's MCP
server and `place_stock_order`, the Interactive Brokers connector, New York time, dollars) to NSE India
with Zerodha's official Kite MCP server, following `docs/research/brokers-india.md`. The script imports
`nsetrader` for the IST clock (`market.now_ist`, `market.parse_now`, `$NSETRADER_NOW`), the flat-by
(`market.flat_by`), tick rounding (`market.round_to_tick`), rupees (`market.format_inr`), `.NS` symbols
(`symbols.normalize`, `nse_code`), charges (`costs.charges`, for paper P&L and the ticket's max loss) and
delayed prices (`data.quote`, `data.get_series` 5-minute bars, with provider fallback) for the paper
journal and the flatten / protect tickets.

Deleted: the New York / DST clock, the Alpaca field list and string typing, the IBKR branch, the Alpaca
setup text and `claude_desktop_config.example.json`'s Alpaca block (keys in env vars).

## The gates (unchanged in spirit)

1. trader-risk PASS for this exact fingerprint today, and (2026-11-24) an entry that has not run out
since: `show` / `approve` say NOT READY for an MIS ticket from another day, past the plan's `valid_until`
time or the `no_entries_after` cutoff (14:30), or a CNC ticket that would reach NSE after the plan's
`valid_until` / `hold_until`. 2. The user's typed yes for that one order (`approve --reply`, word for
word; "haan", "sab", "nahi", "ruko" added to the refusal words). Since 2026-11-24 the yes is checked
against the order itself, not only the batch: any stock the reply names (an NSE code from
`symbols.universe("all")`, a `.NS` or `.BO` symbol) other than the order's, any number that is not one of
the order's amounts (qty, prices, max loss, value; "order N" / "#N" must be its own ticket number), a side,
product or type that contradicts it (sell / short on a buy, buy on a sell, CNC / delivery / swing / amo on
MIS, MIS / intraday on CNC, market on a LIMIT or SL, margin / MTF / F&O ever) and amounts in k / lakh / %
are all "Not recorded". An intraday SHORT SALE ticket (2026-12-01: an order whose `plan.direction` is
"short") accepts "short" / "sell" and refuses "buy"; it is an entry (expiry and window rules apply); its
ticket names the SL BUY stop, the LIMIT buy target and the buy-back by the flat-by; paper trading sells
first and walks the bars mirrored (a bar touching both is the stop, a gap through the SL buy's limit is
taken at the bar's high); `protect` / `target` / `flatten` write BUY tickets for a short (negative shares in
`trader/portfolio.json`, `"short": true` on the position). 3. Claude's
Allow once card, because the Kite write tools are "Needs approval" (Claude Desktop) or `ask` rules (Claude
Code, `settings.live.example.json`). Live Kite `orders` adds Kite's own form / browser approval
(`result --status approval_required --approval-id`, never call the tool again). `gtt` has no Kite approval.
In **paper** mode (the default) no broker tool is called: gates 1 and 2 apply and the local journal fills
the order.

## Command line (same shape, subcommands added)

Kept: `show [--index] [--json]`, `approve --index --reply`, `decline --index [--reply]`,
`result --index --status ... [--broker-id] [--note] [--filled-qty] [--filled-price] [--portfolio]`,
`fill --symbol --side --qty --price [--date] [--portfolio]`, `flatten --symbol [--qty] [--plan]`,
`log [--all]`, with `--orders --config --risk --state --now --today` as before (`--now` is IST).

| change | meaning |
| --- | --- |
| `result --status approval_required`, `--approval-id` | Kite asked for a browser approval: recorded, the ticket shows WAITING, nothing is re-sent |
| `result --status placed` on a paper config | refused: nothing was sent, use `paper` |
| `paper --index N [--price P]` (new) | PAPER: fill the approved order N in `trader/state/paper.json` from a delayed quote (or P); a resting order waits; an entry arms its stop / target / flat-by (MIS) or GTT (CNC). An AMO (2026-11-24) is never filled at placement: it rests as "AMO REQ RECEIVED" with its `session` (the next trading day, or today before 09:15); it is placed only in Kite's AMO hours (16:00-08:58, not 01:00-05:30), and a yes from the evening before counts until 08:58 the next morning |
| `paper [--price P]` (new) | PAPER: check every open paper trade against the 5-minute bars since its fill (or one price) |
| `protect --symbol [--qty] [--price]` (new) | LIVE, after the entry fills: the SL sell (MIS) or the GTT OCO (CNC, checks both triggers are at least 0.25% from the last price) as the next ticket |
| `target --symbol --stop-order-id [--price]` (new) | LIVE: modify the stop into a LIMIT sell at the target |
| `flatten ... [--price] [--stop-order-id] [--product]` | a marketable LIMIT (last price x 0.995, rounded down to the tick; last price from `--price`, a fresh prices.json, else `data.quote`); with `--stop-order-id` a `modify` of that stop; tag `<entry tag>x`; flat-by = min(plan, config, `market.flat_by(today)`); warns when already past it |
| `fill --product MIS\|CNC` | records the product on the position |

## Files

**`trader/orders.json`** (read, and written by protect / target / flatten): the document keeps the US
keys (`created_by` "trader-broker", `created_at` now IST ISO, `status`, `paper`, `note`, `source`,
`orders`) and adds `broker`, `currency`, `exchange`, `timezone`, `disclaimer`. Orders it writes keep the
US keys (`symbol` `.NS`, `side`, `qty`, `type`, `time_in_force`, `limit_price` / `stop_price`, `why`;
GTT: `order_class` "oco" with `take_profit_limit_price` / `stop_loss_*`) and carry the Kite fields
(`mode`, `variety`, `exchange`, `tradingsymbol`, `transaction_type`, `quantity`, `product`,
`order_type`, `price`, `trigger_price`, `validity`, `tag`, `order_id` for a modify, the GTT fields,
`tool`, `legacy_tool`), plus `flat_by` (flatten) and `plan` (protect: `product`, `entry_tag`, `flat_by`).

**The tool call** (`tool_call(order)`): the Kite arguments come from the order's Kite fields (for a
bracket, its entry leg), else they are built from the US keys (MARKET / SL-M get `market_protection: -1`).
A `modify` sends only what Kite's modify takes (`mode, variety, order_id, order_type, quantity, price,
trigger_price, validity, disclosed_quantity`). The legacy call (`place_order`, `modify_order`,
`place_gtt_order`, ...) is the same minus `mode`, `market_protection`, `autoslice`, `approval_*`.

**`trader/state/broker.json`** (append only). Every US record key is kept: `at` (now IST ISO with
`+05:30`, was New York), `date` (IST), `index`, `fingerprint`, `symbol` (`.NS`), `side`, `qty`, `kind`,
`max_loss`, `stop`, `plain`, `status`, `reply`, `paper`, `broker`, `broker_order_id`, `note`, `price`.
Added: `max_loss_net` (with charges; trader-risk's daily loss uses it), `product`, `tag`, `tool`,
`legacy_tool`, `exchange`, `tradingsymbol`, `approval_id`, `currency`; on approvals and placed entries
`legs`, `flat_by`, `target`, `stop_limit` (protect reads them); on paper fills `exit_reason`, `charges`.
Statuses: `approved`, `declined`, `approval_required` (new), `placed`, `denied`, `failed`, `filled`.
`broker` is "paper" (paper config) or the config's broker ("kite").

**`trader/portfolio.json`**: `cash`, `positions[].ticker` (`.NS`), `shares`, `lots` kept; added
`currency` ("INR"), `positions[].exchange` ("NSE"), `positions[].product`, and `charges_paid` (paper
exits pay their charges out of `cash`). Fills must be whole shares. A missing file is started with the
config's `budget`, else (no `trader/config.json` budget) with the order's `plan.budget`, the budget
trader-budget sized it with and trader-risk counted; with neither, the fill is refused before anything
is recorded, so the same yes still works once a budget is set.

**`trader/state/paper.json`** (new): `created_by`, `currency`, `note`, `orders` (paper orders with
Kite-like statuses AMO REQ RECEIVED / OPEN / TRIGGER PENDING / COMPLETE / CANCELLED, `id` P1..., `trade`,
`role`, prices, `placed_at`, `session` (AMO), `note`) and `trades` (`id` T1..., `symbol`, `product`, `qty`,
`placed_at`, `session` (the NSE session the DAY entry is for), `entry_price`, `entry_at`, `stop`,
`stop_limit`, `target`, `flat_by` or `gtt`, `state` pending / open / closed / cancelled, `exit_price`,
`exit_at`, `exit_reason`, `pnl`, `charges`, `pnl_net`). The paper `placed` record in `broker.json` of an
AMO also carries `session`.

**Examples in the skill folder:** `claude_desktop_config.example.json` (the Kite remote via
`npx -y mcp-remote https://mcp.kite.trade/mcp`, no keys: Kite is OAuth), `settings.paper.example.json`
(deny every Kite write tool, allow reads, bypass mode off), `settings.live.example.json` (`ask` for
`orders` / `gtt` and the legacy write names, `deny` `alerts`).

## The paper fill model (brokers-india.md §5)

A buy LIMIT fills when the delayed last price (or a later bar's low) is at or under the limit, at that
price (or the bar's open if it opened lower); a buy SL fills once its trigger trades, inside its limit; a
DAY entry not filled by 14:30 (MIS) or the close (CNC) **of its own session** is cancelled (only that
session's bars can fill it; an AMO's session is the one it reaches NSE in, so an evening AMO waits for
the next day instead of being cancelled at the first check). After the fill the journal arms the
stop, the target and the flat-by. Bars are 5-minute bars from `nsetrader.data` that start at or after
the fill (the bar in progress is skipped) and have ended by now. A bar touching both stop and target
counts as the stop; a sell SL that triggers inside a bar fills at its limit, one that opens under the
trigger fills at the open, one that gaps through its limit at the bar's low (conservative); the target
fills at its price (or the open on a gap up); an MIS trade still open exits at the close of the bar
ending at the flat-by. Charges from `costs.charges`, paid out of the paper cash. Paper fills are written
to `broker.json` and `portfolio.json` exactly like live fills, so trader-risk behaves the same.

## Worked example (real bars)

M&M.NS, Thu 2026-11-19: the 23-share MIS ticket (LIMIT ₹3,408.50, SL ₹3,378.10 / ₹3,369.60, target
₹3,458.80, flat by 15:05, max loss ₹968.74 with charges). "yes 23 M&M.NS" at 09:36, `paper --index 1`
fills at the 09:35 last price ₹3,405.00; `paper` at 10:05 sees the 09:55 bar's high ₹3,464.50 and sells
at the target ₹3,458.80: +₹1,237.40, +₹1,162.29 after ₹75.11 charges; paper cash ₹1,01,162.29. A stop at
₹3,370 loses ₹805 before charges; with a far target the trade closes at the 15:00 bar's close ₹3,506.40
at the 15:05 flat-by. Live: `orders` place (entry) -> `result placed --filled-qty 23 --filled-price
3405.20` -> `protect` (SL sell, tag `tr26111901s`) -> `target --stop-order-id` (modify to LIMIT ₹3,458.80)
-> `flatten --stop-order-id` at 14:55 (modify to LIMIT ₹3,482.90 = ₹3,500.50 x 0.995).

## Tests and live run

- `python3 -m unittest tests.skills.test_broker` (31 tests, offline; real M&M.NS and BAJAJ-AUTO.NS bars
  of 2026-11-19 in `tests/fixtures/skills/trader-broker/` through `$NSETRADER_FIXTURES`).
- Covered: the explicit-yes parser (incl. Hindi "haan", "sab", "nahi", "ruko"; other symbols in the batch;
  wrong numbers), the Kite tool call and legacy call, US-style orders turned into Kite calls, modify
  arguments, the plain ticket, the connector and permission examples (no keys, no write tool in allow,
  alerts denied), the SKILL.md frontmatter and safety rules with no US broker left, the full paper flow
  (target, stop, flat-by, a resting limit cancelled at 14:30), the live flow (approval_required, placed
  with fill, protect, target, flatten by modify and by a new SELL LIMIT), CNC protect as a GTT OCO with the
  0.25% rule, the 15:05 / 15:15 flat-by, NOT READY / BLOCKED / edited / yesterday's checks, holidays,
  declines, fills (oldest lot, whole shares, `m&m` -> `M&M.NS`), BAJAJ-AUTO.NS kept exactly; since
  2026-11-24 a one-order batch rejecting "yes INFY", "yes sell ...", "yes CNC delivery", "yes, short it",
  "yes 23 shares at 9999", "yes buy 999 RELIANCE at ..." and "yes order 2", an edited `flat_by` (NOT
  READY, and never shown later than the session's flat-by), a PASS that runs out with `valid_until` and
  at 14:30, and the paper AMO of Mon 16-Nov 20:00 that fills on 17-Nov at 14:05 (`tests/fixtures/market`)
  or is cancelled after its own session's 15:30.
- Live (2026-11-24 03:00 IST, the real clock, a holiday): `ticket.py show` on the live-sized TCS.NS AMO
  showed it BLOCKED by trader-risk (AMO blackout 01:00-05:30); `ticket.py flatten --symbol M&M.NS --qty 23`
  priced a marketable limit from a live Moneycontrol quote (₹3,469.90); `ticket.py paper` reported no
  open paper trades; `ticket.py log` had nothing for today. No broker tool was called (none can be: this
  script has no network write path).
