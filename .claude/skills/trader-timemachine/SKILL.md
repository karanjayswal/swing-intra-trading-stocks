---
name: trader-timemachine
description: >-
  Time Machine for NSE India. Replays every possible outcome of a day trade
  before you risk a rupee: 10,000 simulated sessions plus every past time the
  setup fired. Takes the plan from trader-exit (entry, stop, target for a .NS
  stock), rebuilds the rest of the day from the entry to the flat-by (15:15
  IST, or 15:05 on sessions before 7-Dec-2026) 10,000 times from the stock's
  own 5-minute bars over its last 60 NSE sessions (75 slots a day, 09:15 to
  15:25), and re-runs the same opening-range rule on every past session.
  Prints the odds of target first, stop first, or neither by the flat-by,
  where the price sits then in rupees,
  the average R, the history, and one honest verdict, then hands off to
  /trader-budget. Use when the user says "run the time machine", "replay
  this trade", "what are the odds", "simulate this trade", "monte carlo",
  "backtest this setup", "how often does this hit the target", "is this a
  coin flip", "will M&M.NS hit my target", or after /trader-exit writes a
  plan, before /trader-budget.
argument-hint: "[path to plan.json, or an NSE symbol like M&M.NS]"
---

# trader-timemachine

The Time Machine sits between the plan and the money. trader-exit has set
the entry, the stop and the target. Before anything is sized or sent, this
skill asks one question: if today plays out like the stock's own last 60
NSE sessions, how often does this plan hit the target first, the stop first,
or neither by the time you must be out? It answers with 10,000 replays and with the real record
of the same rule on every past session. It is a simulation built from the
stock's own recent bars, not a prediction. Day trading loses most people
money (SEBI found about 7 in 10 individual intraday traders lost money in
FY2022-23), and a good-looking replay does not change that.

Everything is the NSE cash market: IST (UTC+05:30, no daylight saving),
session 09:15 to 15:30, opening range 09:15 to 09:30, entries 09:30 to 14:30,
every day trade flat by 15:15. Until Friday 4-Dec-2026 the flat-by is 15:05:
stocks with derivatives stop continuous trading at 15:15 for the closing
auction and brokers square MIS off from 15:05. The script reads the limit for
the plan's date from `nsetrader.market.flat_by`. Money is rupees (₹3,405.00),
symbols are `.NS` exactly as given (`M&M.NS`, `BAJAJ-AUTO.NS`).

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
The script imports the project's `nsetrader` package for the IST clock, the
NSE holiday calendar, tick sizes, `.NS` symbols and the 5-minute bars; the
simulation itself is this skill's own code.

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # trader/plan.json, 10,000 replays, seed 19
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --write            # also save trader/timemachine.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 15:00      # end each replay earlier than the flat-by
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --symbol 'M&M.NS' --date 2026-11-19 \
    --entry 3405 --stop 3378.10 --target 3431.90 --entry-time 09:35
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from           # ASCII fan chart of the saved run
```

Other flags: `--replays N`, `--seed N` (default 19), `--window N` (default 2
bars), `--sessions N` (default 60), `--offline PATH` (a saved `nsetrader`
bars fixture, `.json` or `.json.gz`, or a folder of them), `--now
"2026-11-19 09:40"` (IST; `$NSETRADER_NOW` works too) to pin the clock.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the plan from trader-exit: symbol, date, entry, entry_time (IST) / entry_bar, stop, stop_rule, target, target_r, opening range, flat_by |
| `nsetrader.data` | about 60 sessions of 5-minute bars (Moneycontrol), delayed and unofficial |
| `trader/timemachine.json` | with `--write`: `{plan, mc, history}` plus the verdict, `"exchange": "NSE"`, `"currency": "INR"`. `mc` holds the odds, percentiles, the fan-chart bands, 160 sample paths and a 24-bin histogram of the price at the flat-by |

## How it works

1. **The pool.** It looks at the last 60 NSE sessions before the plan's
   date and keeps the ones with EVERY five-minute bar from 09:15 up to the
   bar that ends at the flat-by (15:15, or 15:05). A session with a hole in its bars (a provider gap)
   is left out and listed. Holidays and weekends never appear. The plan's
   own day is never in the pool. Every bar becomes four ratios to the bar
   before it: open, high, low and close over the previous close.
2. **One replay.** Start at the entry price. For each bar left until the flat-by,
   pick a past bar from the same time of day (plus or minus 2 bars) at
   random, and scale it to the current price. Bar by bar, it checks the stop
   first, then the target. A bar that touches both counts as the stop.
3. **10,000 replays** give four odds. Target first. Stop first. Neither,
   which means the trade was still open at the flat-by time and is sold at
   the close of the bar that ends then (15:10-15:15, or 15:00-15:05), or at
   `--until`, which can be earlier, never later. Green, which means target
   first or above the entry at that time. R is +1 at a 1R target, -1 at the
   stop, and otherwise the distance from the entry at the flat-by divided by
   the risk. A gap through the stop
   still counts as -1R here. A real fill can be worse, and a stock stuck at
   its lower circuit may not let you out at all.
4. **The history.** The plan's own rule (the same 09:15-09:30 opening range,
   stop rule and target R, entries only on a bar that closes before 14:30,
   out by the flat-by, prices rounded to the NSE tick like trader-exit) runs again
   on every one of those past sessions. That is what really happened, not a
   simulation.
5. **The verdict** is one line from the numbers. It looks only at the
   replays that hit one side, and asks how often the target came first. A
   bigger target needs to win less often to break even: 1 in (1 + R). That
   is 50 % at 1R, 33 % at 2R, 25 % at 3R. Less than 5 points from break-even:
   "Close to a coin flip" at 1R, "Close to break-even" at any other R. 5 to
   15 points: "Leans toward the target" or "Leans toward the stop". 15 or
   more: "Strongly toward" one of them. So the M&M.NS 2R plan below, with
   target first 20.7 % and stop first 42.5 %, is close to break-even (it
   needs 33 % of the 63.2 % that hit a side, and got 33 %), not a loser.
6. **Below the verdict**, when it applies: a line when more than 40 % of the
   replays hit neither (the price at the flat-by decides those), and the average R
   when its sign goes against the lean. Those can only point the other way
   because of the replays that hit neither.

**The seed.** The draws come from Python's `random.Random(seed)`, seed 19 by
default. Same plan, same data, same seed: the same numbers, on any machine.
Say the seed with every result so the user can repeat it.

**5-minute bars only, long only.** It refuses, in one plain line, when there
are fewer than 20 full sessions, when the entry bar is not in the data (wrong
date, not closed yet, a future day), when the plan's date is not an NSE
session (a weekend, or a holiday such as 24-Nov-2026 or 15-Jan-2026), when the
plan is a short (it replays long day trades only, the long opening-range
rule; a trader-pick intraday short's odds are already in the picker's result,
so point the user there), or when the plan does not make sense (a stop above the
entry, an entry off the 5-minute grid, an entry that leaves no bar before
the flat-by), or when `--until` is later than the flat-by. An entry outside
09:30 to 14:30 is flagged. A bar still forming is never used. A **swing**
plan from `/trader-pick` (CNC, daily bars, `hold_until` after its date) is
refused with "the time machine replays day trades only": trader-pick already
simulated it on daily bars, so point the user to the pick's probability and
duration instead.

## Steps

1. Make sure `trader/plan.json` is today's plan from `/trader-exit`. If there
   is none, run that first, or pass the plan as flags.
2. Run `timemachine.py run --write`. The replays end at the plan's flat-by
   (15:15, or 15:05 before 7-Dec-2026, unless the plan says earlier), so
   "neither" means still open at the time you would get out.
3. Tell the user, in this order: the four odds, the median and the 5 to 95
   range of the price at the flat-by in rupees, the average R, the history line,
   then the verdict line and any line under it exactly as printed. Say the
   seed.
4. If the verdict is a coin flip or close to break-even, say so plainly. Do
   not dress it up. If the history and the replays disagree, say that too.
5. Say once that this is built from the last 60 sessions and is not a
   prediction. Results, board meetings, news and circuit limits can do
   things those sessions never did. Check `/trader-news` for the stock
   before going on.
6. If the user still wants the trade, hand off to `/trader-budget` to size it
   in rupees.

## Example: M&M.NS on Thursday 19-Nov-2026

Real Moneycontrol 5-minute bars (in `tests/fixtures/skills/trader-timemachine/`).
The 09:15-09:30 opening range is ₹3,354.80 to ₹3,401.40. The 09:30 bar closes
above it: entry ₹3,405.00 at 09:35 IST (bar 3), stop ₹3,378.10 (the range
midpoint), target ₹3,431.90 (1R, risk ₹26.90 a share). The session is before
7-Dec-2026, so the plan is flat by 15:05. Run at 09:40 IST:

```
10,000 replays of the rest of the session, 09:35 to 15:05 IST (66 five-minute bars), seed 19.
  target first   53.1 %
  stop first     36.5 %
  neither        10.5 %   still open at 15:05 IST, sold at that price
  green          57.8 %   target first, or above the entry at 15:05 IST
  Price at 15:05 IST: median ₹3,404.91, 90 % of replays between ₹3,345.84 and ₹3,468.15.
  Average R: +0.163
History: the same rule on each of those 58 real sessions fired 34 times:
14 target, 11 stop, 9 neither. Average R +0.066.
Leans toward the target: target first 53.1 % vs stop first 36.5 %.
Left out 2 short session(s) (gaps in the bars before 15:05 IST): 2026-08-24, 2026-11-12.
```

At 1R the target has to come first in half of the replays that hit one
side. It did in 59 %, and the real history was a little better than even.
That is a lean, not a sure thing. With the default 2R target (₹3,458.80) the
same run says "Close to break-even": target first 20.7 %, stop first 42.5 %,
neither 36.8 %. The pool is 58 sessions, 2026-08-21 to 2026-11-18, because
two sessions had holes in their bars. The same bars replayed to 15:15 (the
rule from 7-Dec-2026) give target first 53.3 % and stop first 38.2 %. That
day the price did reach ₹3,434.50 in the next bar, but one day says nothing
about the odds. This is what the user should hear before `/trader-budget`
sizes it.

## Rules

- Every number comes from the run. Never round a coin flip up into an edge.
- The verdict line and the lines under it are printed by the tool. Repeat
  them, do not rewrite them. Never judge a 2R or 3R plan by target first vs
  stop first alone: the verdict already weighs the target's R.
- Simulated odds are not predictions and not promises. Say it once, plainly.
- Free data (Moneycontrol, NSE bhavcopy) is unofficial, delayed and can lag. Bars
  are 5-minute bars, checked bar by bar, never trade by trade and never live.
- Always say the seed, so any run can be repeated.
- One plan per run. A changed entry, stop, target or date is a new run.
- No replay runs past the flat-by: 15:15 IST, or 15:05 on sessions before
  7-Dec-2026. Times are IST, money is rupees, symbols are `.NS` exactly as
  given.

## What it never does

It never places an order, never sizes a position, never changes the plan,
and never calls a result a sure thing. It never prints a P&L or a profit.
It never uses a bar that has not closed yet, never mixes today's bars into
the pool, never replays a session NSE was shut, and never replays a short.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
