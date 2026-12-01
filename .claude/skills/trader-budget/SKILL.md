---
name: trader-budget
description: >-
  Budget Manager for NSE India. Sizes every position to your budget and your
  risk in rupees ("I can risk ₹30,000", or 1% of the budget), with Indian
  charges included (brokerage, STT, NSE, SEBI, stamp, GST, DP) and the stop
  from the plan never moved: only the number of shares changes. Reads the
  trade plan from trader-exit (entry, stop, target for a .NS stock such as
  M&M.NS or BAJAJ-AUTO.NS), finds the whole shares that fit inside four
  limits (max loss per trade with charges, position cap, max order, cash
  after your buffer), says which limit decided it, and writes ONE order to
  trader/orders.json in Zerodha Kite's shape (exchange NSE, tradingsymbol,
  transaction_type, quantity, product MIS or CNC, order_type, price,
  trigger_price) with its protective legs: intraday MIS = a marketable LIMIT
  buy, an SL sell right after the fill, the target and the flat-by (15:15
  IST, 15:05 before 7-Dec-2026) as modifies of that stop; swing CNC = the buy
  (or an AMO) plus a GTT OCO. A stop too far away for your risk is a plain
  refusal, not a smaller stop. Nothing is placed. Use when the user says "how
  many shares", "size this trade", "how much should I buy", "kitne share
  lun", "I have ₹1 lakh", "I can risk ₹30,000", "I only want to risk ₹500 a
  trade", "set my rules", "keep 10% in cash", or after /trader-exit writes a
  plan.
argument-hint: "[budget in rupees] [risk in rupees or %]"
---

# trader-budget

The Budget Manager turns a plan ("buy M&M.NS at ₹3,405.00, stop ₹3,378.10")
into an exact order ("buy 23 shares"), inside rules the user sets once. The
stop decides the size: the further away the stop, the fewer shares. It writes
a proposal only. trader-risk checks it and trader-broker asks the user yes or
no. Day trading loses most people money. Sizing to a max loss keeps each loss
small; it does not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py"                         # trader/plan.json + trader/config.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --write                 # write trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --risk 30000 --write    # "I can risk ₹30,000" (also "₹30,000", "30k", "Rs 30000")
python3 "${CLAUDE_SKILL_DIR}/size.py" --risk 1% --budget 5L   # risk as a % of the budget; 5L = ₹5,00,000
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit --write         # a plain LIMIT buy at the plan's entry (no buffer)
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit 3405.00 --json  # a LIMIT buy at ₹3,405.00
python3 "${CLAUDE_SKILL_DIR}/size.py" --product CNC --buy-above 2502 --amo --write   # swing: SL buy as an AMO
python3 "${CLAUDE_SKILL_DIR}/size.py" --quote                 # a fresh delayed quote through nsetrader.data
python3 "${CLAUDE_SKILL_DIR}/size.py" --weights RELIANCE.NS=40,TCS.NS=60 --quote    # weights mode, below
```

`--now "2026-11-19 09:36"` pins the clock (IST; `$NSETRADER_NOW` works too).
An intraday plan for another day, or past its `valid_until` time, is refused:
make a new one (trader-pick, or trader-exit). A swing (CNC) plan is good until
its `valid_until` (an AMO counts from the session it reaches NSE). A
provisional next-session plan from trader-pick is never sized: after 09:30 on
its session, re-run `/trader-pick` for levels the opening range confirmed.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/config.json` | the rules in rupees (start from `config.example.json` in this folder) |
| `trader/plan.json` | the trade: entry, stop, target, setup, flat-by, product (trader-exit writes it) |
| `trader/prices.json` | optional: a fresh price above the plan's entry means a bigger risk (trader-alerts writes it); or `--quote` |
| `trader/portfolio.json` | optional: its cash caps the size (trader-broker keeps it) |
| `trader/state/broker.json` | optional: today's tickets, for the order tag number (`tr26111901e`) |
| `trader/orders.json` | the one proposed order (entry + protective legs) it writes with `--write` |

## Step 1: set the rules once

If `trader/config.json` does not exist, copy `config.example.json` into
`trader/config.json` and ask the user for each value in plain words:

- **budget**: how many rupees this is for (default example ₹1,00,000). Only money they can afford to lose.
- **max_loss_per_trade**: the most one trade may lose at the stop, charges included (₹1,000 =
  1% of ₹1 lakh). When the user says "I can risk ₹30,000", this is the number: set it to 30000 (with
  their OK) or pass `--risk 30000` for one trade. Without it, `risk_pct` % of the budget (default 1%).
- **cash_buffer_pct**: how much always stays in cash (default 10).
- **max_position_pct**, **max_order**, **min_order**: the biggest position (90% of the budget), the
  biggest order (₹90,000) and the smallest (₹500).
- The day limits trader-risk enforces: **max_daily_loss** (₹3,000), **max_trades_per_day** (3),
  **max_orders_per_day** (20: each trade is up to four Kite calls), **min_reward_risk** (1.0),
  **require_stop** (true), **no_entries_before** / **no_entries_after** ("09:30" / "14:30") and
  **flat_by** ("15:15"; on sessions before 7-Dec-2026 every day trade is flat by 15:05), all IST.
- **product**: "MIS" (intraday, the default) or "CNC" (delivery, swing).
- **entry_buffer_pct** (0.1) and **stop_limit_gap_pct** (0.25): how far the buy limit sits above the
  entry and the stop's limit under its trigger.
- **blocked**: `.NS` symbols they never want to trade.
- Keep **paper** true and **broker** "paper" until they have watched it work on paper.

## Step 2: size the trade

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write
```

Whole shares only (NSE has no fractions). The size is the smallest of four limits:

| limit | shares |
| --- | --- |
| max loss | the largest qty whose loss at the stop's limit plus both legs' charges (`nsetrader.costs.size_position`) is at most the risk budget |
| position cap | budget x `max_position_pct` / entry limit |
| max order | `max_order` / entry limit |
| cash | (budget minus the cash buffer) / entry limit, never more than the cash in `trader/portfolio.json` |

The order it writes follows the research in `docs/research/brokers-india.md`
(Kite has no bracket orders, and MARKET / SL-M orders through the API need
market protection):

- **Entry**: a marketable LIMIT buy at the reference price + `entry_buffer_pct`, rounded UP to the
  NSE tick. `--limit` gives a plain LIMIT at your price; `--buy-above` (or a plan with
  `"entry_type": "stop"`) gives an SL buy: trigger at the level, limit just above it.
- **MIS (intraday)**: the stop is an SL sell (trigger = the plan's stop, limit `stop_limit_gap_pct`
  lower, rounded DOWN), placed only AFTER the entry fills (placed first it could open a short). The
  target and the flat-by each MODIFY that stop into a LIMIT sell, so there is only ever one exit order.
- **CNC (swing)**: after the fill, one GTT OCO (stop leg + target leg, both LIMIT, triggers at least
  0.25% from the last price). `--amo` queues the entry as an after-market order (16:00 to 08:58 IST).
- **Sized on the worst case**: from the entry's limit price to the stop's limit price, charges included.
- **Intraday short** (a plan with `"direction": "short"` from `/trader-pick --side short|both`; 2026-12-01,
  docs/design/shorts-zones.md): MIS only. The entry is a SELL first: a marketable LIMIT sell at the reference
  price - `entry_buffer_pct` rounded DOWN (`--limit`: a LIMIT sell at your price; a plan with `"entry_type":
  "stop"`: an SL sell, trigger at the level, limit just below). Then ONE SL BUY stop right after the sale fills
  (trigger = the plan's stop rounded UP, limit `stop_limit_gap_pct` higher, rounded UP); the target (`ltp <=
  target`) and the flat-by MODIFY that stop into a LIMIT buy / a marketable LIMIT buy. The loss from the sell
  limit up to the stop's buy limit, with both legs' charges (STT on the sale, stamp duty on the buy-back), fits
  the risk budget, and the sale value fits the cash (no leverage). A fresh price at or above the stop, or at or
  below the target, is a refusal. A CNC, AMO or swing short is refused: NSE cash shares can be sold short only
  for the day, and a short not covered goes to NSE's auction with a penalty.

The reference price: the limit with `--limit`. Otherwise the plan's entry, or
the price in `trader/prices.json` / `--quote` if it is fresh (under 15 minutes
old; with NSE shut, the last session's price) and higher. A price that ran up
since the plan means a bigger loss at the same stop, so fewer shares. A lower
price never shrinks the risk, but a price at or below the stop is a refusal:
the trade is already stopped out (the setup failed). So is a price at or above
the target (the move has happened).

It refuses, and writes no order, when: the size is zero shares (one share
already risks more than the budget), the order is under the minimum,
reward:risk is under `min_reward_risk`, the stop is not below the entry, the
target is not above it (the move already happened), an intraday plan is for
another day or past its `valid_until`, a swing plan is past its
`valid_until`, the plan is provisional (a next-session plan), the latest price
is already at the stop or the target, the symbol is blocked, the product is
NRML or MTF, or the plan is a short. Say the reason to the user in one line.
trader-risk blocks the same cases, so an order written earlier cannot slip
through later.

The order's `plan` block carries the plan's `date`, `valid_until`,
`hold_until`, `mode`, `provisional` flag and the `budget` it was sized with,
for trader-risk. Without a `trader/config.json` the lines say "the default"
(the plan's capital as the budget, 1% of it per trade), never "your config";
copy `config.example.json` to `trader/config.json` to set your own rules.

If `--risk` is more than the config's `max_loss_per_trade`, it still sizes
but warns that trader-risk will block it until the config says so.

## Step 3: show the user

Show the four limits, which one decided the size, the shares, the rupees, the
max loss at the stop including charges, and the legs. Say plainly that a stop
is an order, not a promise: in a fast market or a gap it can fill below the
stop. Then hand over to `/trader-risk`.

## Example: M&M.NS on Thu 2026-11-19

Opening-range breakout from real Moneycontrol 5-minute bars: the 09:15-09:30
range was ₹3,354.80-₹3,401.40 and the 09:30 bar closed at ₹3,405.00. trader-exit's
plan: entry ₹3,405.00 at 09:35 IST, stop ₹3,378.10 (the range midpoint), target
₹3,458.80 (2R), flat by 15:05. The example config: ₹1,00,000 budget, 10% cash
buffer, ₹1,000 max loss.

The buy limit is ₹3,405.00 + 0.1% = ₹3,408.50 (₹0.10 tick, up); the stop's
limit ₹3,378.10 - 0.25% = ₹3,369.60 (down). Worst-case risk ₹38.90 a share.

| limit | the math | shares |
| --- | --- | --- |
| max loss | ₹1,000 incl. charges / ₹38.90 | **23 (decides it)** |
| position cap | 90% of ₹1,00,000 = ₹90,000 / ₹3,408.50 | 26 |
| max order | ₹90,000 / ₹3,408.50 | 26 |
| cash | ₹1,00,000 minus ₹10,000 = ₹90,000 / ₹3,408.50 | 26 |

23 shares = ₹78,395.50. Max loss at the stop: 23 x ₹38.90 = ₹894.70 + ₹74.04
charges = ₹968.74. At the target about ₹1,081.79 after charges. It writes (the
US summary keys, then the Kite fields of the entry, then the legs):

```json
{"symbol": "M&M.NS", "side": "buy", "qty": "23", "type": "limit", "time_in_force": "day", "limit_price": "3408.50",
 "order_class": "bracket", "take_profit_limit_price": "3458.80", "stop_loss_stop_price": "3378.10",
 "stop_loss_limit_price": "3369.60",
 "variety": "regular", "exchange": "NSE", "tradingsymbol": "M&M", "transaction_type": "BUY", "quantity": 23,
 "product": "MIS", "order_type": "LIMIT", "price": 3408.5, "validity": "DAY", "tag": "tr26111901e",
 "mode": "place", "tool": "orders", "legacy_tool": "place_order",
 "legs": [{"role": "entry", "when": "now", "tool": "orders", "args": {"mode": "place", "...": "as above"}},
          {"role": "stop", "when": "after_entry_fill", "tool": "orders", "args": {"mode": "place", "variety": "regular",
           "exchange": "NSE", "tradingsymbol": "M&M", "transaction_type": "SELL", "quantity": 23, "product": "MIS",
           "order_type": "SL", "trigger_price": 3378.1, "price": 3369.6, "validity": "DAY", "tag": "tr26111901s"}},
          {"role": "target", "when": "ltp >= 3458.80", "tool": "orders", "legacy_tool": "modify_order",
           "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}", "order_type": "LIMIT", "price": 3458.8}},
          {"role": "flatten", "when": "at 14:55 IST (flat by 15:05 IST)", "tool": "orders", "legacy_tool": "modify_order",
           "args": {"mode": "modify", "variety": "regular", "order_id": "{stop.order_id}", "order_type": "LIMIT",
                    "price": "{ltp_x_0.995_rounded_down}"}}],
 "broker": "kite", "currency": "INR", "style": "intraday", "flat_by": "15:05",
 "why": "opening-range breakout on M&M.NS: 23 shares MIS, bound by your ₹1,000 max loss per trade (23 x ₹38.90 = ₹894.70 at the stop's limit + ₹74.04 charges = ₹968.74)",
 "plan": {"entry": 3405.0, "entry_limit": 3408.5, "stop": 3378.1, "stop_limit": 3369.6, "target": 3458.8,
          "risk_per_share": 38.9, "max_loss": 894.7, "max_loss_net": 968.74, "setup": "orb", "entry_time": "09:35",
          "flat_by": "15:05", "product": "MIS", "...": "..."}}
```

`why`, `plan` and `legs` are notes for trader-risk and trader-broker. They are
never sent to Kite; each leg's `args` is sent on its own, after its own yes.
With the stop at ₹3,300.00 instead and a ₹50 risk, one share would risk
₹120.43 with charges: no order. At 09:56 the quote was ₹3,452.00, so the same
plan sized from there has reward:risk 0.09: refused, the move has happened.

"I can risk ₹30,000" with a ₹10,00,000 budget (and `max_order` ₹9,00,000):
the risk alone would allow 747 shares, but the 90% position cap decides it:
264 shares = ₹8,99,844, max loss at the stop ₹10,269.60 + ₹363.14 charges =
₹10,632.74, 35.4% of the ₹30,000. If `max_loss_per_trade` in the config is
still ₹1,000, the report warns that trader-risk will block it.

A swing (CNC): TCS.NS, buy above the 23-Nov high (₹2,501.90): `--buy-above
2502 --product CNC --amo` at 20:00 on the 24-Nov holiday gives an SL buy AMO
(trigger ₹2,502.00, limit ₹2,504.60), stop ₹2,400.00 (limit ₹2,394.00),
target ₹2,655.00 (1.5R), 8 shares = ₹20,036.80, max loss ₹884.80 + ₹58.80
charges = ₹943.60, then a GTT OCO for the stop and the target.

## Weights mode (kept from the US pack)

`--weights RELIANCE.NS=30,TCS.NS=20` or `--targets FILE` (`targets.example.json`
here) splits a budget across a list of `.NS` stocks by weight: the cash buffer
comes off the top, weights are renormalised to 100, any stock over
`max_position_pct` is pinned at the cap and its excess shared out, slices under
the minimum order are dropped. NSE shares are whole, so every stock needs a
price (`--prices trader/prices.json` or `--quote`) and the money that whole
shares cannot use is shown as "left idle". The orders are CNC marketable LIMIT
buys with no stop: trader-risk blocks them while `require_stop` is true and
counts each one against `max_trades_per_day`. Use a separate config
(`--config`) for a long-term split.

## Rules

- Proposals only. This skill never calls a broker tool.
- Never size money the user has not said is for this. Ask for the budget and the risk in rupees.
- Every number comes from the config, the plan, the prices or `nsetrader` (ticks, charges). Nothing is guessed.
- No projections: never say what a trade will make. A target is a plan, not a forecast.
- Free delayed prices (Moneycontrol, NSE bhavcopy) are unofficial and can lag. The broker's price is the one that fills.
- Symbols stay exactly as given with `.NS`; only `tradingsymbol` (the Kite field) is the bare NSE code.

## What it never does

It never places, approves or schedules an order, never raises a limit on its
own, never moves a stop to fit more shares, and never sizes F&O, margin (MTF,
MIS leverage) or short positions.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation. Not a
  SEBI-registered adviser.
- Paper trading by default (`"paper": true`, `"broker": "paper"`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions; in Claude Code an `ask` rule). Never set an order tool to
  "Always allow".
- No F&O, margin (MTF, MIS leverage) or crypto unless the config allows it and the user confirms. Short selling only as an
  intraday (MIS) short from a short plan (SELL first, then ONE SL BUY stop); never a delivery or swing short.
- Broker logins happen in the broker's own page (Kite uses OAuth in the browser); passwords, TOTPs and
  API keys never go in the chat.
