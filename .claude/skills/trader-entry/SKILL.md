---
name: trader-entry
description: >-
  Entry Timer for NSE India. Watches a setup bar by bar and tells you the
  moment to get in. Reads delayed 1-minute or 5-minute bars of a .NS stock
  through nsetrader (Moneycontrol), builds the opening range from
  the 09:15 open (the 09:15, 09:20 and 09:25 five-minute bars, 09:15 to 09:30
  IST) and calls the entry on the first completed bar that CLOSES above the
  range high, or above a rupee level you give it (like the previous session's
  high from the scanner), with an optional volume check. Says waiting and how
  far, triggered with the IST time and the rupee price, expired (no new
  entries from 14:30 IST), or not open yet, knows NSE holidays and the
  session's flat-by, keeps symbols like M&M.NS and BAJAJ-AUTO.NS exactly as
  given, and writes trader/entry.json for /trader-exit. Long side only. It
  never places an order. Use when the user says "tell me when to get in",
  "watch TCS.NS", "has RELIANCE broken out", "did it break the opening range",
  "ORB entry", "entry signal", "time my entry", "check my watchlist", or after
  /trader-scanner and /trader-news, before /trader-exit.
argument-hint: "[SYMBOL.NS] [--setup orb|level] [--interval 5m|1m]"
---

# trader-entry

The Entry Timer turns a setup into one moment: the bar that confirms it. It
reads NSE bars, 1-minute or 5-minute, and waits for each one to finish. A
price that pokes above the high in the middle of a bar is not an entry. A bar
that CLOSES above it is. Then it says the time (IST) and the price (rupees),
writes them down for the Exit Planner, and stops. It never buys anything. Day
trading loses most people money, and a clean signal does not change that.

The NSE day it follows: the session opens at 09:15 IST (after the 09:00-09:08
pre-open auction), the opening range is 09:15 to 09:30, new entries are
allowed 09:30 to 14:30, every day trade is flat by the session's flat-by
(15:05 IST until 4-Dec-2026, when stocks with derivatives go into the closing
auction at 15:15 and brokers square off MIS from 15:05; 15:15 IST from
7-Dec-2026), and the session closes at 15:30. Weekends and every NSE holiday
(24-Nov-2026, 15-Jan-2026 and the rest of NSE's official list) are closed.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/entry.py" check TCS.NS                 # 15-minute opening range, 5-minute bars
python3 "${CLAUDE_SKILL_DIR}/entry.py" check TCS.NS --write         # also save trader/entry.json
python3 "${CLAUDE_SKILL_DIR}/entry.py" check 'M&M.NS' --setup level --level 3540
python3 "${CLAUDE_SKILL_DIR}/entry.py" check RELIANCE.NS --interval 1m --min-volume-x 1.5
python3 "${CLAUDE_SKILL_DIR}/entry.py" watch BAJAJ-AUTO.NS --until 14:30   # one line per closed bar, stops on the trigger
python3 "${CLAUDE_SKILL_DIR}/entry.py" watchlist                    # every hit in trader/watchlist.json
```

Quote a symbol with `&` in the shell (`'M&M.NS'`). A bare code gets `.NS`
(`tcs` is `TCS.NS`); a BSE `.BO` symbol is refused with the reason. Other
flags: `--or-minutes N` (default 15), `--json`, `--providers moneycontrol`,
`--offline PATH` (a saved nsetrader fixture, `<SYMBOL>_<interval>.json.gz`,
or a folder of them), `--now "2026-11-23 10:15"` (IST) to replay a day.
`watch` with `--now` or `--offline` runs on a simulated clock and replays the
day bar by bar without waiting.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/watchlist.json` | the scanner's hits (`hits[].symbol`, and `hits[].level` for `--setup level`), for `watchlist` |
| `trader/config.json` | `no_entries_before` (09:30), `no_entries_after` (14:30) and `flat_by` (15:15), IST. Optional. The flat-by is never later than the session's (15:05 until 4-Dec-2026) and no entry is allowed at or after it |
| bars | `nsetrader.data.get_series`: delayed, unofficial, can lag. Moneycontrol serves the bars (Yahoo is not used by default; `--providers` names another order) |
| `trader/entry.json` | with `check --write`, or when `watch` triggers: symbol, setup, status, time, bar, price, level, opening range, plus `currency` INR, `exchange` NSE, `product` MIS, `flat_by`, `entry_window` |

The full list of keys added for India is in `docs/skills/trader-entry.md`.

## The rule

- **Opening range (orb).** The high and low of the first 15 minutes from the
  09:15 open: the 09:15, 09:20 and 09:25 five-minute bars, or fifteen
  1-minute bars. The level to beat is the range high.
- **Level.** A rupee price you give, like the previous session's high from
  `/trader-scanner` (its `level`). It is rounded up to the NSE tick.
- **The trigger** is the first completed bar after the range that CLOSES
  above the level. A wick above is not a trigger. A close exactly at the
  level is not above it.
- **The time** is that bar's close time (the 09:40 bar closes at 9:45 AM
  IST). The price is its close, to the paisa.
- **Only closed bars count.** A bar is closed when the clock passes its start
  plus 5 (or 1) minutes; on live, delayed data the newest bar also needs a
  later bar or a minute after its close before it counts. A bar off the 09:15
  grid is never a bar, and after 15:15 a closing-auction stock's bars are
  auction placeholders (until 4-Dec-2026), not bars.
- **Volume, if you want it.** `--min-volume-x 1.5` also needs the trigger
  bar's volume at 1.5 times the range bars' average. The 09:15 bar carries
  the opening print after the pre-open auction, so 1.0 is already strict.
- **Time limits.** No entries before 09:30 or from 14:30 IST (config): a bar
  closing at 14:25 can trigger, a bar closing at 14:30 cannot, the same
  half-open window as `nsetrader.market`.
- **What it says.** Waiting (and how far the last close is from the level),
  triggered, expired, or no data. Before 09:15: not open yet. 09:15 to
  09:30: the range is still forming. Weekends and NSE holidays: the market is
  closed, with the next session's open.

## Steps

1. Get the symbol from the user, or run `entry.py watchlist` after
   `/trader-scanner`. Check `/trader-news` for it first.
2. Run `entry.py check SYMBOL.NS`. Tell the user the status in one line:
   waiting and how far, triggered at what IST time and rupee price, or
   expired.
3. To wait for it, Claude can run `entry.py watch SYMBOL.NS --until 14:30`
   in the background, or `entry.py check SYMBOL.NS --write` on a `/loop`
   every 5 minutes. `watch` wakes just after each bar closes, prints one line
   per bar, and exits 0 on the trigger (it writes `trader/entry.json`) or 1
   when the setup expires at 14:30. Keep the computer awake while it watches:
   a sleeping laptop pauses it, and it catches up, late, when it wakes.
4. When it triggers, say the time and the price, and that nothing was placed.
   If the trigger is more than a bar old, say that too: a late entry is a
   different trade. After the flat-by it is history, not an entry.
5. Hand off to `/trader-exit` to set the stop and the target BEFORE anything
   is bought.

## Example: TCS.NS on Monday 23-Nov-2026

Real Moneycontrol 5-minute bars (saved in `tests/fixtures/skills/trader-entry/`).
The opening range is ₹2,405.00 to ₹2,433.70. At 09:44 the 09:40 bar is still
open, so it waits:

```
TCS.NS  Mon 2026-11-23 09:44 IST  opening-range breakout (15-minute range) on 5-minute bars (...), bars to 09:40
Opening range 9:15-9:30: high ₹2,433.70, low ₹2,405.00 (3 of 3 bars).
WAITING  last close ₹2,429.00 (9:35 bar), ₹4.70 under the range high ₹2,433.70 (-0.19%).
```

At 09:45 the bar has closed:

```
TCS.NS  Mon 2026-11-23 09:45 IST  opening-range breakout (15-minute range) on 5-minute bars (...), bars to 09:45
Opening range 9:15-9:30: high ₹2,433.70, low ₹2,405.00 (3 of 3 bars).
TRIGGERED 9:45 AM IST at ₹2,443.50: the 9:40 bar (bar 5) closed above the range high ₹2,433.70 (+0.40%).
This is the moment to get in, if you take the trade. Nothing was placed.
Next: set the stop and target BEFORE you buy: /trader-exit (exit.py plan --from trader/entry.json). Intraday (MIS): flat by 15:05 IST (closing-auction rules until 4-Dec-2026).
```

With `--min-volume-x 1.2` the 09:45 bar is too thin (1.17x the range's
volume) and the trigger moves to 9:55 AM at ₹2,455.30 (the 09:50 bar, bar 7,
1.22x). On 1-minute bars the same range triggers at
9:43 AM at ₹2,436.50 (the 09:42 bar, bar 27). The same day M&M.NS stayed
under its ₹3,568.00 range high and expired at 14:30; on Fri 20-Nov
RELIANCE.NS triggered at 2:25 PM at ₹1,369.20, the last 5-minute bar that
can (the 14:20 bar closes before 14:30). Run on Tue 24-Nov, it says
`MARKET CLOSED  NSE is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev).`
and gives the next session, Wed 25-Nov at 09:15 IST.

`/trader-exit` then plans TCS.NS from `trader/entry.json`: stop at the range
midpoint, rounded down to the tick, ₹2,419.30, target 2R at ₹2,491.90.

## Rules

- Bar by bar, on delayed 1-minute or 5-minute bars through `nsetrader`. They
  are unofficial and can lag. Say so when a minute matters.
- A signal is information, not an order, and not a promise. Nothing here
  promises winning trades or money.
- Long side only: this pack's entry timer watches longs only (an intraday short from
  /trader-pick `--side short` is timed by its own plan: sell below its trigger
  between 09:30 and 14:30; this script does not watch it). If the user
  wants a short, say that.
- One trigger per setup per day: the first close above. Later closes do not
  reset it.
- Never call an entry early because a bar looks like it will close above.
- Times in IST, prices in rupees with Indian grouping, `.NS` symbols exactly
  as given.

## What it never does

It never places an order, never sizes a position, never sets the stop (that
is `/trader-exit`), never moves the level after the fact, never counts a bar
that has not closed, and never calls an entry at or after 14:30 IST. It never
runs `/trader-broker` from a background watch: nobody is there to say yes.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
- Not a SEBI-registered adviser. Data is delayed and unofficial.
