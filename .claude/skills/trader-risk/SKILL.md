---
name: trader-risk
description: >-
  Risk Manager for NSE India. Checks every trade against your limits and stops
  anything over them, before it can reach the broker. For a trade: a stop is
  required, the loss at the stop plus Indian charges (brokerage, STT, NSE,
  SEBI, stamp, GST) must fit your max loss per trade in rupees (measured from
  the order's limit price to the stop's limit, its worst fill), reward:risk
  must meet your minimum, the day's total risk must fit your daily loss limit,
  no more than your trades per day. Intraday (MIS) entries only 09:30-14:30
  IST and never at or after the flat-by (15:15; 15:05 before 7-Dec-2026);
  swing (CNC) entries need the market open (09:15-15:30 on an NSE trading
  day) or an AMO in Kite's AMO hours. Knows NSE holidays, keeps .NS symbols
  exactly (M&M.NS, BAJAJ-AUTO.NS), checks the Zerodha Kite order and its legs
  (SL stop after the fill, GTT OCO for CNC, no MARKET without protection, NSE
  tick sizes). Blocks a stale or expired entry (yesterday's intraday order, a
  plan past its valid_until, a provisional next-session plan) and one whose
  fresh price is already through the stop or the target. Also blocks
  margin/MTF/MIS leverage, delivery (CNC) or swing short sales, F&O, crypto
  and symbols not listed on NSE by default, duplicates and a daily order limit;
  an intraday (MIS) short passes only with its SL BUY stop above the entry,
  within the max loss and inside the 09:30-14:30 entry window. Getting
  out is never blocked by a day limit. Prints PASS or BLOCK with the reason
  and records the verdicts so trader-broker only shows an order that passed.
  Use when the user says "check my order", "is this safe", "risk check",
  "does this break my rules", "can I take this trade", "kitna risk hai",
  "how much have I risked today", or before /trader-broker, always.
argument-hint: "[path to orders.json]"
---

# trader-risk

The Risk Manager is the gate between a proposal and the broker. Every order
written by trader-budget or by trader-broker's protect / target / flatten
passes through it. A BLOCK is final for that order: it does not go to the user
for a yes, and it does not go to the broker. Most people who day trade lose
money (SEBI's own studies of intraday traders say so). These limits keep each
loss and each day's losses small. They do not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/check.py"                           # trader/ files; writes trader/state/risk.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --json
python3 "${CLAUDE_SKILL_DIR}/check.py" --quote                   # fresh delayed quotes through nsetrader.data
python3 "${CLAUDE_SKILL_DIR}/check.py" --no-write                # look without recording
python3 "${CLAUDE_SKILL_DIR}/check.py" --now "2026-11-19 09:36"  # pin the clock (IST)
```

The clock, the NSE calendar (holidays from `nsetrader/data/nse_holidays.json`),
the session (09:15-15:30, opening range 09:15-09:30, entries 09:30-14:30, the
flat-by from `market.flat_by`), the tick sizes, the `.NS` symbols and the
charges all come from the project's `nsetrader` package. `$NSETRADER_NOW`
pins the clock too.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the proposed orders in the Kite shape (trader-budget, or trader-broker's protect / target / flatten) |
| `trader/config.json` | the limits in rupees (trader-budget ships `config.example.json`) |
| `trader/portfolio.json` | cash and holdings; if missing, a fresh account funded with the budget |
| `trader/prices.json` | a fresh price raises the entry it measures risk from; also values holdings (trader-alerts writes it) |
| `trader/state/broker.json` | what was placed today (live or paper): duplicates, trades per day, daily loss |
| `trader/state/risk.json` | the verdicts it writes, with a fingerprint of each exact order |

## Entries and exits

An **entry** opens or adds to a position: a buy, or a sell that would go
short. An **exit** only reduces what you already hold: the stop-loss leg, the
target, the flatten. Getting out must always be possible, so an exit is
checked for format, asset and short sales only. Every other rule (day limits,
entry window, loss, reward:risk, blocked list, size, duplicates) turns into a
warning for an exit, never a BLOCK.

## The checks

Orders are checked in file order, as if each passed order had filled, so a
batch that is fine order by order but breaks a limit together is caught.

| check | blocks when |
| --- | --- |
| format | no symbol or side; not a whole number of shares; a rupee `notional` (NSE takes shares); LIMIT / SL without a price, SL / SL-M without a trigger; an SL buy with trigger above its limit, an SL sell with trigger below it; a price off the NSE tick; MARKET or SL-M without `market_protection`; the Kite fields and the US fields disagreeing (qty / quantity, type / order_type, ...); variety `co`, `bo`, `iceberg` or `auction`; `autoslice`; no product; an AMO on MIS; a GTT on MIS; a bracket missing its stop or target, or legs that disagree with it; a stop leg sent before the entry fills (it would open a short) |
| asset | `.BO`, an index, crypto or junk; a code not in NSE's EQ-series list (`nsetrader/data/equity_list.csv`, e.g. `AAPL` read as `AAPL.NS`; refresh with `python3 -m nsetrader universe --name all --refresh`; for an exit only a warning); F&O (exchange NFO/BFO, `...CE` / `...PE` / `...FUT`) while `allow_options` is false; product NRML; another exchange |
| short | a sell of more than you hold, unless it is a planned **intraday short** (2026-12-01, docs/design/shorts-zones.md): product MIS, ONE SL BUY stop leg above the entry placed after the sale fills (`"when": "after_entry_fill"`), not a swing / AMO plan (trader-budget writes it from a short plan: `plan.direction` "short"). Then every entry rule applies mirrored: the loss from the sell limit up to the stop's buy limit plus both legs' charges within the max loss, the entry window and flat-by, "stopped out" = a fresh price at or ABOVE the stop, "target" = at or BELOW it, and the sale value backed by cash (no leverage). A CNC (delivery) or swing short is always blocked, even with `allow_short`. A BUY that only covers a short you hold is an exit |
| stale | (entries) an intraday (MIS) order planned for another session: the order's `plan.date`, else the orders file's `created_at`, is not today |
| expired | (entries) now at or past the plan's `valid_until` time (an intraday idea, e.g. "expires at 09:45"); a swing (CNC) order that would reach NSE (today, or an AMO's session) after the plan's `valid_until` date (else its date) or after `hold_until` |
| provisional | (entries) a next-session plan (`provisional`, or `next_session_plan` on MIS): its levels wait for the 09:15-09:30 opening range; re-run `/trader-pick` after 09:30 |
| stopped out | (entries) a fresh price (`trader/prices.json` or `--quote`, under 15 minutes old; with NSE shut, the last session's price) at or below the stop trigger: the setup failed, and an SL sell cannot sit under the market |
| target | (entries) that price already at or above the target: the move has happened |
| blocked | (entries) the symbol is on the `blocked` list |
| size | (entries) under `min_order` or over `max_order` (rupees) |
| position | (entries) the stock would be over `max_position_pct` of the account |
| cash | (entries) the buy would leave less than the cash buffer, or need margin: MTF, or MIS leverage beyond your cash (`allow_margin` false) |
| stop | (entries) no stop while `require_stop` is true; a stop on the wrong side of the entry |
| loss | (entries) qty x (entry minus the stop's limit) plus the charges of both legs, over `max_loss_per_trade` (else `risk_pct` % of the budget, default 1%) |
| reward:risk | (entries) (target minus expected entry) / (expected entry minus the stop trigger) under `min_reward_risk` |
| daily loss | (entries) the max losses (with charges) of today's entries, plus this one, over `max_daily_loss` (default 3 x the per-trade limit) |
| trades | (entries) `max_trades_per_day` entries already placed today |
| window | (entries) see below |
| flat-by | (MIS entries) a `flat_by` later than 15:15 IST |
| duplicate | (entries) the same symbol and side twice in one batch, or already placed today |
| daily limit | (entries) `max_orders_per_day` orders already placed today (an entry, its stop, the target modify and the flatten are four) |

**The window, IST, by product:**

- **MIS (intraday)**: NSE must be open (a trading day, 09:15 to 15:30), the
  time inside `no_entries_before` / `no_entries_after` (09:30 / 14:30,
  half-open: 09:30 passes, 14:30 is shut; 09:15-09:30 is the opening range),
  and before the flat-by. The flat-by is the earliest of your `flat_by`, the
  order's and `market.flat_by(today)`: 15:15, but **15:05 for sessions before
  7-Dec-2026** (until 4-Dec-2026 stocks with derivatives stop continuous
  trading at 15:15 for the closing auction, and brokers square MIS off from
  15:05 to 15:12). A config "15:15" on such a day moves up to 15:05, with a note.
- **CNC (swing, delivery)**: not bound by the intraday 09:30-14:30 window. A
  regular order needs NSE open, and for a stock with derivatives continuous
  trading ends at 15:15 until 4-Dec-2026. Outside the session it must be an
  **AMO** (`"variety": "amo"`, trader-budget `--amo`) placed in Kite's AMO
  hours, 16:00 to 08:58 IST, not 01:00 to 05:30; it reaches NSE at 09:00
  (LIMIT) or 09:15 (SL) on the next session. An AMO during market hours is
  blocked.
- Weekends and NSE holidays (24-Nov-2026 Prakash Gurpurb Sri Guru Nanak Dev,
  15-Jan-2026 Municipal Corporation Election - Maharashtra, ...) are closed.
  A year NSE has not published a list for is treated as weekdays open, with a
  warning. Set both `no_entries_*` to null to switch the intraday window off
  (the market must still be open).

How the numbers work:

- **The entry it measures the loss from**: the order's limit price (a
  marketable LIMIT, an SL buy's limit), its worst fill. A MARKET order (only
  with market protection) uses the HIGHER of the plan's entry and a fresh
  price from `trader/prices.json` or `--quote` (under 15 minutes old).
- **The stop it measures to**: the stop order's limit price when it has one
  (an SL sell's limit, a GTT stop leg's limit), else its trigger.
- **Charges** come from `nsetrader.costs` (Zerodha's NSE rates by default:
  MIS brokerage 0.03% capped at ₹20 an order, STT 0.025% on the sell; CNC STT
  0.1% each side plus the DP charge). They count toward the loss limit.
- **Reward:risk** is measured from the expected fill (the plan's entry or a
  fresh higher price, never above the limit) to the stop trigger, the same way
  trader-exit set it. The **worst case** is printed next to it: filled at the
  limit and stopped at the stop's limit (the same prices the loss uses). When
  that is under `min_reward_risk` it is a warning, not a block: tell the user
  (for example "reward:risk 1.23, worst case 0.77").
- **No config budget and no portfolio**: the budget trader-budget sized the
  order with (`plan.budget`, the plan's capital) is the account, with a
  warning; the per-trade limit is then 1% of it unless the config sets
  `max_loss_per_trade`.
- **Daily loss** counts the full max loss (with charges) of every entry placed
  today, win or lose, as trader-broker logged it. Three full-size trades use
  up a ₹3,000 day with a ₹1,000 limit.
- **No pattern-day-trader rule.** The US pack's `pdt_guard` (FINRA's old
  $25,000 rule) does not exist on NSE; if a config still has it, it is ignored
  with a warning. The daily loss, trades-per-day and order limits do that job.

Warnings do not block, but say them to the user: a LIVE account, a quantity
sent as text, a stop that lives only in the plan and not in the order's legs,
a price too old to use, a year without NSE's holiday list, an AMO's send time.

## Steps

1. If the price may have moved since the plan, refresh it first
   (trader-alerts: `alerts.py quote 'M&M.NS' --write`, or `check.py --quote`).
2. Run `check.py`. Exit code 0 means every order passed, 1 means at least one
   was blocked.
3. Tell the user the result in plain words, order by order: the max loss at
   the stop in rupees including charges, reward:risk, and how much of today's
   limits it uses. For a BLOCK, give the reason and the fix (fewer shares, a
   closer stop from trader-exit, wait for 09:30, an AMO for a swing order after
   16:00, or skip the trade). A stale, expired, provisional, stopped-out or
   target block means a new plan (`/trader-pick`, or trader-entry and
   trader-exit) and a new size, not a re-check. Never change a limit yourself.
4. If the order changes in any way, run the check again. trader-broker matches
   each order to its verdict by fingerprint, so an edited order is not ready
   until it passes again, and a verdict from yesterday does not count today.

## Example: M&M.NS on Thu 2026-11-19

The order trader-budget wrote from trader-exit's plan (real 5-minute bars:
opening range ₹3,354.80-₹3,401.40, the 09:30 bar closed at ₹3,405.00), on a
fresh ₹1,00,000 paper account with the example config, at 09:36 IST:

```
PASS  #1 buy M&M.NS 23 shares, entry (MIS intraday)
          entry ₹3,408.50 (the limit price), expected ₹3,405.00 (the plan's entry), stop ₹3,378.10 (limit ₹3,369.60), target ₹3,458.80: risk ₹38.90 a share to the stop's limit
          max loss ₹894.70 + ₹74.04 charges = ₹968.74 (limit ₹1,000), reward:risk 2.00 (min 1), worst case 1.29 (the limit to the target vs to the stop's limit)
          today before this: 0 of 3 trades, ₹0 of ₹3,000 daily loss
          MIS (intraday): flat by 15:05 IST today, win or lose (not 15:15: the closing-auction rule until 4-Dec-2026)

1 passed, 0 blocked at Thu 2026-11-19 09:36 IST. Cash after the passed orders: ₹21,604.50 (paper account).
```

One more share and it is blocked:

```
BLOCK #1 buy M&M.NS 24 shares, entry (MIS intraday)
        - loss: 24 shares x ₹38.90 risk a share = ₹933.60 at the stop, plus ₹75.28 charges = ₹1,008.88, over your ₹1,000 max loss per trade
```

At 09:29 the same order is blocked by the window ("no new intraday entries
before 09:30 IST ... the 09:15-09:30 opening range is still forming"); at
14:30 too ("no new intraday entries from 14:30 IST"); at 15:15 the market has
moved to the closing auction for M&M.NS. On Tue 2026-11-24 (Prakash Gurpurb)
NSE is closed all day. The 14:55 flatten (a sell of the 23 shares held) passes
at any of those times: it is an exit.

A swing example: TCS.NS CNC, buy above ₹2,502.00 (SL trigger, limit
₹2,504.60), stop ₹2,400.00 below the 23-Nov low, target ₹2,655.00 (1.5R),
8 shares, max loss ₹884.80 + ₹58.80 charges = ₹943.60. Checked at 10:15 on
the 24-Nov holiday it is blocked (NSE closed; an AMO only from 16:00); as an
AMO at 20:00 it passes, with the note that it reaches NSE at 09:15 on Wed
2026-11-25. At 15:20 on 25-Nov a regular CNC buy is blocked: TCS has
derivatives, so its continuous trading ends at 15:15 until 4-Dec-2026.

A stale example: TCS.NS on Fri 2026-11-13, trader-pick's 09:40 opening-range
breakout (entry ₹2,441.70, stop ₹2,421.80, target ₹2,466.10, valid until
09:45), sized to 184 shares with a ₹30,000 risk. It passes at 09:43
(reward:risk 1.23, worst case 0.77, a warning). At 12:00 with `--quote` it is
blocked twice: "expired: the plan's entry idea expired at 09:45 IST" and
"stopped out: TCS.NS last ₹2,415.40 is at or below the stop ₹2,421.80". On
Mon 16-Nov it is "stale: this intraday (MIS) order was planned for Fri
2026-11-13".

## Rules

- A PASS only means the order is allowed to be shown to the user. It is not a yes.
- Every number comes from the config, the order, the portfolio, the prices, `nsetrader` or the broker log.
- Free delayed prices (Moneycontrol, then the NSE bhavcopy) are unofficial and can lag;
  the broker's price is the one that fills, and a stop can fill worse than its price in a fast market.
- Symbols stay exactly as given with `.NS` (`M&M.NS`, `BAJAJ-AUTO.NS`); only the Kite fields use the
  bare NSE code (`tradingsymbol` "M&M").

## What it never does

It never places an order, never edits an order to make it pass, never
loosens a limit, never blocks a sell that only gets the user out, and never
treats a PASS as the user's yes.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation. Not a
  SEBI-registered adviser.
- Paper trading by default (`"paper": true`, `"broker": "paper"`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions; in Claude Code an `ask` rule). Never set an order tool to
  "Always allow". Kite may ask for its own approval on top; that cannot be given in chat.
- No F&O, margin (MTF, MIS leverage) or crypto unless the config allows it and the user confirms. Short selling only as an
  intraday (MIS) short with its SL BUY stop (never a delivery or swing short).
- Broker logins happen in the broker's own page (Kite uses OAuth in the browser); passwords, TOTPs and
  API keys never go in the chat.
