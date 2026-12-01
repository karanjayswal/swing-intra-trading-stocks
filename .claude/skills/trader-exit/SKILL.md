---
name: trader-exit
description: >-
  Exit Planner for NSE India. Sets your stop and your target before you enter,
  so you know when to get out. Reads the entry from trader-entry (or a rupee
  price you give) for a .NS stock, puts the stop at the opening-range midpoint
  of the 09:15-09:30 range by default (or the range low, your price, a
  percent, or a multiple of the ATR), rounds it down to the NSE tick, and sets
  the target at 2R (or 1R, or your price), also rounded down to the tick.
  Every day trade is flat by 15:15 IST (15:05 on sessions before 7-Dec-2026,
  while the closing auction cuts F&O stocks off at 15:15). Refuses a stop at
  or above the entry, a target at or below it, a stop too tight to survive
  the spread, a flat-by later than that or a day NSE is shut, and says why. Writes
  trader/plan.json for the Time Machine, the Budget Manager and Price Alerts.
  Long side only. Use when the user says "where's my stop", "set my stop and
  target", "stop loss kahan lagaun", "plan the exit", "when do I get out",
  "stop loss for RELIANCE.NS", "what's my R", "risk reward", "SL and target",
  or right after /trader-entry triggers, before /trader-timemachine.
argument-hint: "[--stop or-mid|or-low|price:X|pct:X|atr:K] [--target 2R|1R|price:X]"
---

# trader-exit

The Exit Planner decides how a trade ends before it starts. The stop is where
the setup has failed. The target is where you take what you came for. Both
are set BEFORE the entry, written down and handed on, so nobody has to decide
anything in the middle of a fast move. A stop is a plan, not a guarantee: a
gap or a fast market can fill past it, and a stock that hits its circuit
limit may not trade at all. Day trading loses most people money: SEBI's study
of FY2022-23 found that about 7 in 10 individual intraday traders in the cash
segment made a net loss, and a neat plan does not change that.

Everything here is the NSE cash market: India Standard Time (IST, UTC+05:30),
session 09:15 to 15:30, opening range 09:15 to 09:30, new entries 09:30 to
14:30, and every day trade flat by 15:15 (product MIS). Until Friday
4-Dec-2026 the flat-by is 15:05: stocks with derivatives stop continuous
trading at 15:15 for the closing auction and brokers square MIS positions off
from 15:05. The script reads the limit for the plan's date from
`nsetrader.market.flat_by`, so it switches to 15:15 on 7-Dec-2026 by itself. Prices are rupees
with Indian digit grouping (₹3,405.00, ₹1,23,456.70). Symbols are NSE
symbols with `.NS`, kept exactly as given (`M&M.NS`, `BAJAJ-AUTO.NS`); a bare
code gets `.NS`, a BSE `.BO` symbol is refused.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
The script imports the project's `nsetrader` package (three folders up) for
the IST clock, the NSE holiday calendar, the tick sizes, `.NS` symbols and
the 5-minute bars.

```bash
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan                          # trader/entry.json: midpoint stop, 2R target
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop or-mid --target 1R --write
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop atr:1.5           # needs the session's bars (nsetrader.data or --offline)
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol 'M&M.NS' --entry 3405 --or-high 3401.40 --or-low 3354.80 --time 09:35
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol SBIN.NS --entry 1149.80 --setup level --stop pct:1
python3 "${CLAUDE_SKILL_DIR}/exit.py" show                          # the current trader/plan.json
```

`show` also reads a `/trader-pick` swing plan (CNC, daily bars): it prints it
as a swing (first session to `hold_until`, the entry's `valid_until`, the time
exit on `hold_until`), not as a day trade.

Other flags: `--flat-by 14:45` (earlier only), `--json`, `--now "2026-11-19
09:36"` (IST; `$NSETRADER_NOW` works too), `--date 2026-11-19`, `--entry
PRICE` with a waiting entry.json to plan ahead, `--setup level`, `--offline
PATH` (a saved `nsetrader` bars fixture, or a folder of them, for an ATR
stop). Quote the symbol in a shell when it has `&`: `--symbol 'M&M.NS'`.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/entry.json` | the trigger from trader-entry: symbol (`.NS`), entry price, time (IST), bar, opening range |
| `trader/config.json` | `flat_by` (15:15, may only be earlier; on a 15:05 day a 15:15 moves up to 15:05 with a note), `no_entries_before` / `no_entries_after` (09:30 / 14:30) and `min_reward_risk` (1.0): warnings here, trader-risk enforces them |
| `nsetrader.data` | only for an `atr:K` stop: the session's 5-minute bars up to the entry bar (Moneycontrol; delayed and unofficial) |
| `trader/plan.json` | with `--write`: entry, stop and its rule, target and its R, risk a share, reward:risk, flat by, plus `"exchange": "NSE"`, `"currency": "INR"`, `"product": "MIS"`, `"tick_size"`. trader-timemachine, trader-budget and trader-alerts read it |

## Stops and targets

| stop | where it goes |
| --- | --- |
| `or-mid` | the midpoint of the 09:15-09:30 opening range (the default for an opening-range breakout) |
| `or-low` | the opening-range low: wider, so fewer shares for the same max loss |
| `price:X` | your price in rupees |
| `pct:X` | X percent under the entry |
| `atr:K` | K times the 14-bar ATR under the entry, on the session's bars up to the entry bar. With fewer than 14 bars by then it averages all of them and says so |

A level setup has no opening range to lean on, so it needs a stop you name.

- **The NSE tick.** Every price sits on NSE's tick for its price band (from
  `nsetrader/data/tick_sizes.json`: ₹0.01 under ₹250, ₹0.05 to ₹1,000, ₹0.10
  to ₹5,000, ₹0.50 to ₹10,000, ₹1 to ₹20,000, ₹5 above; ₹0.05 if the file is
  missing). The stop rounds DOWN to the tick, away from the entry. The target
  also rounds DOWN, so a sell order there is a price that can fill. The entry
  rounds UP (a buy-above trigger); a traded price is already on the tick.
  Risk = entry minus stop. Target = entry + R x risk. `2R` by default; `1R`,
  `1.5R` or `price:X` also work.
- **Refused, with the reason.** A stop at or above the entry. A target at or
  below it. A risk under 0.05% of the price: too tight to survive the
  spread, normal wiggle would stop you out. An entry.json that has not
  triggered (unless you give `--entry`). A short: this pack plans longs
  only. A date that is not an NSE session: a weekend, or an NSE holiday
  such as Tue 24-Nov-2026 (Prakash Gurpurb Sri Guru Nanak Dev) or Thu
  15-Jan-2026 (Municipal Corporation Election - Maharashtra).
- **Flat by.** 15:15 IST by default, and 15:05 on sessions before
  7-Dec-2026 (the closing-auction rule above). A config or `--flat-by` may
  make it earlier, never later: 15:20 or 15:55 is refused with the reason
  (an MIS day trade is out by then, win or lose, no overnight hold). On a
  15:05 day a config `flat_by` of 15:15 moves up to 15:05 and says so, the
  way the US pack moved it for a half day; a `--flat-by 15:15` you type is
  refused with the reason. An entry at or after the flat-by time is refused. An entry outside 09:30 to 14:30 is
  flagged (trader-risk blocks it). With no date and no session left today
  (a holiday, a weekend, or past the flat-by), the plan is for the next NSE
  session and says so. A year whose holiday list NSE has not published yet
  is flagged.

## Steps

1. Run it right after `/trader-entry` triggers. Before that, `--entry PRICE`
   plans ahead at the level you expect.
2. Use the default stop for an opening-range breakout unless the user names
   another. A level setup needs one: ask.
3. Run `exit.py plan --write`. Read back the entry, the stop and its rule,
   the target and its rule, the risk a share, reward:risk and flat by, in
   rupees and IST, with the symbol exactly as printed (`M&M.NS`).
4. If it refuses, say the reason and the fix (a wider stop, a farther
   target, an earlier flat-by, another session). Never loosen anything on
   your own.
5. Say once that the stop is a plan, not a guarantee.
6. Hand off to `/trader-timemachine` to replay the plan, then `/trader-budget`
   to size it to the max loss per trade in rupees. Offer `/trader-alerts` for
   the stop, the target and the flat-by time. Claude can keep `entry.py
   watch` running in the background or on a `/loop` until a setup triggers,
   then come here.

## Example: M&M.NS on Thursday 19-Nov-2026

Real Moneycontrol 5-minute bars (in `tests/fixtures/skills/trader-exit/`).
Mahindra & Mahindra, a NIFTY 50 stock. The 09:15-09:30 opening range is
₹3,354.80 to ₹3,401.40. The 09:30 bar (bar 3) closes at ₹3,405.00, above the
range high: entry ₹3,405.00 at 09:35 IST. `exit.py plan --stop or-mid
--target 1R --write`:

```
Exit plan: M&M.NS long on NSE (MIS intraday), Thu 2026-11-19, opening-range breakout on 5-minute bars
  Entry         ₹3,405.00 at 09:35 IST (bar 3)
  Stop          ₹3,378.10  opening-range midpoint: (₹3,401.40 + ₹3,354.80) / 2 = ₹3,378.10
  Target        ₹3,431.90  1R (one times the risk): ₹3,405.00 + 1 x ₹26.90 = ₹3,431.90
  Risk a share  ₹26.90 (0.79% of the entry)
  Reward:risk   1.0
  Flat by       15:05 IST, win or lose: no overnight hold
Note: Flat-by 15:05: not 15:15: on sessions before 7-Dec-2026 stocks with derivatives stop continuous trading at 15:15 for the closing auction and brokers square MIS off from 15:05, so day trades are flat by 15:05 IST.
```

At ₹3,405 the NSE tick is ₹0.10, and all three prices are already on it. The
default 2R target would be ₹3,405.00 + 2 x ₹26.90 = ₹3,458.80. An `atr:1.5`
stop on the same bars: the ATR over the 4 bars to the entry is ₹24.05, so
₹3,405.00 - ₹36.075 = ₹3,368.925, rounded down to the ₹0.10 tick: ₹3,368.90.
trader-budget then sizes it: a ₹1,000 max loss per trade allows at most
floor(1,000 / 26.90) = 37 shares before charges, and fewer once it counts
brokerage, STT and the other Indian charges on both legs, or your capital.

## Rules

- The stop and the target are set before the entry, never after.
- Never move a stop further from the entry once the trade is on.
- Plain numbers only: entry, stop, target, risk a share, reward:risk. It
  never prints a P&L or a return.
- Nothing here promises winning trades or money. A 1R target is not a
  prediction that the price gets there.
- Long side only. trader-exit plans longs only, no leverage. An intraday SHORT
  plan written by /trader-pick (`"direction": "short"`) is refused in plain words
  by `exit.py show` (its stop above the entry, target below and exit steps are
  already in the plan); send it to /trader-budget and /trader-risk instead.
- Day trades only: out by 15:15 IST at the latest (15:05 before 7-Dec-2026), never held overnight.
- Times are IST, money is rupees, symbols are `.NS` exactly as given.

## What it never does

It never places an order, never sizes a position, never widens a stop to
make a plan pass, never plans a session NSE is closed, never sets a flat-by
after the session's limit, and never calls a stop a guarantee.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
