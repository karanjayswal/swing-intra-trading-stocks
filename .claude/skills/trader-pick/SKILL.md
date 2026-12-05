---
name: trader-pick
description: >-
  Stock Picker for NSE India. Finds the best NSE stock for your capital, the
  % move you want, the time you can hold (intraday, 2 days, 1 week, 2 weeks,
  1 month, 3 months or N sessions) and the most you can lose (rupees like
  ₹30,000, or a % of capital). Scans a NIFTY list (NIFTY 50/100/200/500) or
  your own .NS symbols on about 2 years of delayed daily bars (and 5-minute
  bars for intraday), finds the chart setups (breakouts, pullbacks, flags,
  squeezes, oversold bounces, opening-range and previous-day-high breakouts),
  simulates 3,000 paths per candidate from the stock's own history, and
  returns one trade plan: the entry and its condition, the stop from the
  chart, your target, how long it usually takes, the odds of target before
  stop, whole-share quantity sized to your rupee risk including Indian
  charges, the worst case, numbered exit steps in IST and rupees, plus up to
  4 alternatives and honest warnings. Each pick is re-checked against
  today's session (a live check of the 5-minute bars and quote: a plan whose
  stop, target or entry already traded cannot be the best pick) and carries
  its recent Economic Times headlines with their sentiment (Gemini when a
  key is set); neither changes a probability. Intraday outside 09:30-14:30 IST, on
  NSE holidays and weekends it plans the next session. Can write
  trader/plan.json for trader-budget, trader-risk, trader-alerts and
  trader-broker. Use when the user says "find me a stock", "which stock
  should I buy", "best stock for 3% this week", "I have 5 lakh and can risk
  30k", "intraday pick", "kaunsa share lun", "swing trade idea", "give me a
  trade plan", "what can make 2% in 2 days", or "pick a stock for me".
argument-hint: "[--capital 500000] [--pct 3] [--period 1w|intraday|2d|2w|1m|3m|Nd] [--risk 30000|1%]"
---

# trader-pick

The Stock Picker turns four numbers into one written trade plan. It is the
front door of the pack: it finds a stock, plans the whole trade (entry,
stop, target, size, exit), and hands the plan to the other skills. It never
places an order. A pick is the best-scoring chart setup on delayed, free
data, not a recommendation, and its probability is a simulation from the
stock's own past prices, not a promise. Most people who trade short term
lose money: SEBI's study of FY2022-23 found that about 7 in 10 individual
intraday traders in the cash segment made a net loss. Say this plainly when
the user seems to expect a sure thing.

Everything is the NSE cash market: India Standard Time (IST, UTC+05:30, no
daylight saving), session 09:15 to 15:30, opening range 09:15 to 09:30, new
intraday entries 09:30 to 14:30, and every day trade flat by the session's
flat-by (15:05 IST on sessions before 7-Dec-2026 while the closing-auction
rules run, 15:15 IST from then on; the engine reads it from
`nsetrader.market.flat_by`). Weekends and NSE holidays (24-Nov-2026 Prakash
Gurpurb Sri Guru Nanak Dev, 25-Dec-2026 Christmas and the rest of NSE's
official list) are closed days. Money is rupees with Indian grouping
(₹1,23,456.70). Symbols are `.NS`, kept exactly as given (`M&M.NS`,
`BAJAJ-AUTO.NS`); a bare code gets `.NS`; `.BO` is refused. Long by default,
no leverage: intraday is MIS (flat the same day), swing is CNC (delivery).
Intraday (MIS) short sales only when the user asks (`--side short`, or
`--side both` to rank longs and shorts together): a short is sold first, its
stop is ABOVE the entry, the % is the target FALL, and it is bought back by
the flat-by. There are no swing shorts: `--side short` with a swing period is
an error that says why (an uncovered short goes to NSE's auction with a
penalty), and `--side both` with a swing period runs long only with a warning.

`${CLAUDE_SKILL_DIR}` below is this skill's folder. `PROJECT_ROOT` is three
folders up from it (the folder that holds `nsetrader/`). Run commands from
`PROJECT_ROOT` so `trader/plan.json` lands where the other skills look.

```bash
cd "${CLAUDE_SKILL_DIR}/../../.."      # PROJECT_ROOT
python3 -m nsetrader pick --capital 500000 --pct 3 --period 1w --risk 30000 --json
python3 -m nsetrader pick --capital 200000 --pct 1.5 --period intraday --risk 5000 --json
python3 -m nsetrader pick --capital 5L --pct 2 --period 2d --risk "Rs 10,000" --universe nifty50 --json
python3 -m nsetrader pick --capital 300000 --pct 5 --period 1m --risk 1% --symbols 'TCS.NS,M&M.NS,BAJAJ-AUTO.NS' --json
python3 -m nsetrader pick --capital 500000 --pct 3 --period 1w --risk 30000 --write-plan   # + trader/plan.json
python3 -m nsetrader pick --capital 200000 --pct 0.8 --period intraday --risk 5000 --side short --json   # intraday shorts
python3 -m nsetrader pick --capital 200000 --pct 0.8 --period intraday --risk 5000 --side both --json    # longs + shorts
python3 "${CLAUDE_SKILL_DIR}/pick.py" --capital 500000 --pct 3 --period 1w --risk 30000 --json   # same, from anywhere
```

Without `--json` it prints the same plan as plain text (best pick first,
then the alternatives). Progress (Universe, Prices, Setups, Simulation,
Ranking) goes to stderr; `--quiet` silences it. `--now "2026-11-25 10:16"`
(IST) pins the clock for a demo. `--top N` sets how many picks (default 5:
the best plus 4 alternatives).

## Step 1: collect the four inputs

Ask in one short message for whatever the user has not given. Do not guess
the risk.

| input | flag | accepts | default |
| --- | --- | --- | --- |
| capital (rupees for this trade) | `--capital` | `500000`, `5L`, `5,00,000`, `₹5,00,000`, `2.5 lakh` | ask |
| target move | `--pct` | `3`, `3%` (0 to 50) | ask |
| period | `--period` | `intraday`, `2d`, `1w`, `2w`, `1m`, `3m`, `Nd` (1-126 sessions), `Nw` | ask |
| most they can lose if the stop hits | `--risk` | rupees: `30000`, `30k`, `"Rs 30,000"`, `"₹30,000"`; or percent: `1%` | 1% of capital if they do not care |
| list (optional) | `--universe` / `--symbols` | `nifty50`, `nifty100`, `nifty200` (default), `nifty500`, `all`; or `.NS` symbols | NIFTY 200 |
| side (optional) | `--side` | `long`, `short` (intraday only), `both` | long; ask only if they mention shorting or "falling stocks" |
| swing setups (optional) | `--strategies` | `top5` (the 5 most reliable researched strategies), `classic` (the classic setups), `both` | top5; swing only |

Rupees win if both a rupee and a percent risk are given. A risk above 10% of
the capital is allowed but the result warns about it; repeat that warning.
Quote symbols with `&` in the shell: `--symbols 'M&M.NS,TCS.NS'`.

## Step 2: run it

Run `python3 -m nsetrader pick ... --json` from `PROJECT_ROOT` (a NIFTY 200
swing scan takes about 60 s on a cold cache through this network and about
3 s warm; intraday adds the 5-minute bars of the leading candidates). If
it exits 1, read stderr: it names the bad input (fix it with the user) or the
data problem. Data is delayed and free: Moneycontrol serves the bars, then the
NSE bhavcopy fills the latest daily session (Yahoo is not used by default);
`data.notes` says which. Never disable certificate checks. The live check and
the news per pick add a few seconds; `--no-live-check` and `--no-news` turn
them off (also `NSETRADER_LIVECHECK=0`). For ideas from the news, `python3 -m
nsetrader news-picks --capital ... --pct ... --period ... --risk ... --json`
runs the news suggestions through this same picker.

## Step 3: present the plan

Read these keys (DESIGN.md §6.1): `mode`, `horizon`, `best`, `alternatives`,
`no_pick_reason`, `warnings`, `regime`, `data`, `scanned`, `disclaimer`. For
`best`, present, in this order and in plain words:

1. **The stock and why**: `symbol` exactly as printed, `name`, `industry`,
   `setup.label`, and 2-3 of `reasons` (the chart facts with prices and
   dates). Mention `regime.trend` of NIFTY 50.
2. **Entry**: `entry.price` and its condition (`entry.type`: `stop` = buy
   only if price trades above it; `market` = buy at market now / at the
   open) and its validity (`entry.instruction`, `entry.valid_until`). For a
   stop entry add the fill odds (`probability.p_fill`).
3. **Stop loss**: `stop.price`, `stop.pct`, `stop.basis` (it comes from the
   chart and is never moved to fit the budget).
4. **Target**: `target.price` (your %), and the chart's own target
   `target.ta_target` / `ta_basis` for context. `reward_risk`, and say so
   when it is below 1.0.
5. **Duration / ETA**: `duration.label` and `duration.eta_label` ("about 3
   sessions (2 to 4), by Fri 27 Nov"; intraday "about 55m, by about 10:25
   IST"). If `likely_within_period` is false, say the target is unlikely
   within the period.
6. **Probability**: "about 36% of 3,000 simulated paths reach the target
   before the stop within 5 sessions; 22% hit the stop first; 42% neither"
   from `probability.target_first / stop_first / neither`, with
   `probability.method` in one line (simulation plus how many past setups on
   this stock). **Never present it as certainty**: no "will", "sure",
   "guaranteed". Use "about N% of simulated paths", "in the past".
7. **Quantity**: `position.qty` shares, `position.value`,
   `position.capital_used_pct`, `position.product` (CNC / MIS) and
   `position.limit_note` (which limit decided the size: the rupee risk
   budget or the capital).
8. **Worst case vs the risk budget**: `position.max_loss_net` including
   charges = `position.budget_used_pct`% of the `position.risk_budget` budget;
   a gap through the stop can lose more. Also the best case
   `position.profit_at_target_net`.
9. **Exit steps**: `exit_plan.steps` as a numbered list, exactly (they hold
   the rupee levels, the trailing rule and the time exit: swing "If neither
   has hit by the close of Tue 1 Dec, sell at market"; intraday "Exit
   everything by 15:05 IST").
10. **Live check**: `live_check.verdict_label` with `live_check.reason`, "as
    of" `live_check.as_of` (IST) and `live_check.provider` (delayed). It is a
    same-day technical read, not a forecast: "invalidated" means today's
    prices already traded through the stop, the target or the entry (that
    pick is not eligible; say why), "caution" means 2 or more bearish
    same-day signs, "no live data" means it could not be checked. The
    result's `live_check` block says how many were checked. Never present a
    "confirmed" as better odds: the probability is unchanged.
11. **News**: `news.count` Economic Times headlines in `news.days` days, the
    `news.latest` titles with their `label`, and who read them
    (`news.engine`: Gemini or the lexicon, `news.note`). A "News check"
    warning means the headlines read clearly bearish. News never changes the
    odds or the ranking.
12. **Strategy record** (swing, when `strategy` is set): the strategy that
    fired (`strategy.number`, `strategy.name`, its place in the top five),
    its research numbers on NIFTY 50 since 2015 (`strategy.research`: trades,
    won, average R after charges with its own exits, random entry with the
    same exits) and its record on this stock for the user's % and period
    (`strategy.summary`, `strategy.verdict`: reliable / unreliable / too few
    / no record). Say it is a count of past signals with the strategy's own
    stop on today's index members (survivorship), **not a probability**; it
    never changes the odds or the ranking. The result's
    `strategies.reliable_picks` lists the picks with a reliable record; if a
    pick says `strategy.filled`, say that strategy is in the top five only to
    fill it. Research: docs/research/swing-strategies.md.
13. **Alternatives**: one line each from `alternatives` (symbol, setup,
    entry / stop / target, `probability.target_first`, `duration.eta_label`,
    `reward_risk`, and the strategy verdict when there is one).
14. **Order-flow ideas** (`order_flow_ideas`, when enabled): up to 3 more
    plans from the stocks money flowed into over `horizon_label`, each in
    one line like the alternatives plus its `order_flow` (delivery vs
    market, OI state, `reading.text`) and `take.text` with its engine. Add
    `evidence.text` and say choosing by flow is not a proven edge; the odds
    are the simulation's. With no picks, give `reason`.
15. **Warnings**: every item in `best.warnings` and the top-level
    `warnings` (holiday, next-session plan, stretch target, budget above 10%,
    regime). If the top-level warnings say the target is a stretch, give the
    realistic % (`realistic_target_pct`).
16. **The disclaimer**, verbatim from `disclaimer`.

If `best` is null, say `no_pick_reason` in one sentence (it may say that
today's prices invalidated the candidates that qualified), show the closest
candidates from `alternatives` for context only (not as a pick), and offer a
smaller target, a longer period or a different list.

**Intraday next-session plans** (`horizon.next_session_plan` true: outside
09:30-14:30, before 09:30, after the close, on holidays and weekends): say
it is a plan for `horizon.session_date`, that the levels are provisional
until the 09:15-09:30 opening range is known, and that the user should run
the pick again after 09:30 that day to confirm. trader-budget refuses to size
a provisional plan (before the session, before 09:30 and after it) and
trader-risk blocks one, so there is nothing to size until the re-run. During
the live window an intraday pick is good for minutes (`entry.valid_until`);
re-run it rather than acting on an old one: trader-budget and trader-risk
refuse an entry past its `valid_until`, an intraday plan from another day,
and a price already at the stop or the target.

## Step 4: offer the hand-off

Offer `--write-plan` (run the same command again with `--write-plan`; it
writes `trader/plan.json` for the best pick in trader-exit's shape, plus
`qty`, `hold_until`, `time_exit`, `exit_steps`, `mode`, `product`). Then:

- `/trader-budget` to re-size it against the user's saved rules (`size.py
  --product CNC` for a swing plan), and `/trader-risk` to check it (always
  before any order). Both refuse a reward:risk under the config's
  `min_reward_risk` (default 1.0): if the pick's `reward_risk` is below that,
  say so up front and offer an alternative with reward:risk of 1.0 or more.
- `/trader-alerts` for the stop and the target (`alerts.py add --from-plan`).
  For a **swing** plan it does the right thing by itself: the stop and target
  are watched every session from the first one to `hold_until`, and the time
  exit rings on `hold_until` (no same-day flat-by).
- `/trader-timemachine` replays **intraday** plans only (5-minute bars), once
  the entry has triggered; swing plans (`interval` 1d) are already simulated
  here, and the time machine says so if asked. `exit.py show` prints a swing
  plan as a swing (to `hold_until`, CNC).
- `/trader-news` for headlines and NSE announcements on the stock;
  `/trader-entry` to watch the trigger bar by bar for an intraday plan.
- `/trader-broker` only after trader-risk passes and the user says yes.

Mention the local app too: `python3 app/server.py` (from `PROJECT_ROOT`)
opens the same picker in the browser at http://127.0.0.1:8765/ with a chart,
dark and light themes (`--mock` shows sample answers without network).

## Example (live, Tue 24-Nov-2026, an NSE holiday)

`python3 -m nsetrader pick --capital 500000 --pct 3 --period 1w --risk 30000
--universe nifty50` on Moneycontrol bars to the 23 Nov close: a plan for Wed
25 Nov to Tue 1 Dec. Best: TITAN.NS, oversold bounce in a long-term uptrend:
buy above ₹4,686.80 (stop-limit, CNC) until Thu 26 Nov; stop ₹4,493.00
(-4.14%, below the 20 Nov selloff low minus 0.25 x ATR); target ₹4,827.40
(+3%); about 36% target first, 22% stop first within 5 sessions; about 3
sessions, by Fri 27 Nov; 106 shares (capital decided); worst case about
₹21,643 including charges = 72% of the ₹30,000 budget. Reward:risk 0.73,
flagged. The numbers change with every new bar.

## Rules

- Never invent a stock, a price or a probability: everything comes from the
  JSON. Copy symbols, rupees and dates exactly.
- Probabilities are simulations from past prices, never promises. Say "about
  N% of simulated paths" or "in the past", never "will".
- The stop comes from the chart. Never move it to fit the budget; the
  quantity changes instead. If one share risks more than the budget the
  stock is skipped (see `scanned.skip_reasons`).
- Long by default; intraday (MIS) shorts only when asked (`--side short` or
  `both`); never swing shorts, never leverage, no F&O. Intraday is MIS and
  flat by the flat-by; swing is CNC. For a short pick (`"side": "short"`) say
  it plainly: sell first, buy back (cover) at the target BELOW the entry, the
  stop ABOVE it, and repeat its three warnings (the broker's auto square-off and
  NSE's auction penalty for a short not covered, upper-circuit risk, ASM / GSM /
  BE stocks cannot be shorted). Every pick has `zones` (the buy or sell zone up
  to the "do not chase" limit, the target zone and an optional half-out
  partial exit); they never change the odds or the size. A short plan.json goes
  to /trader-budget and /trader-risk; trader-entry, trader-exit and
  trader-timemachine plan longs only (docs/design/shorts-zones.md).
- Times are IST, money is rupees with Indian grouping, symbols `.NS`.
- Always end with the disclaimer.

## What it never does

It never places an order, never calls a pick a recommendation or a sure
thing, never hides a low probability, a reward:risk below 1.0 or a warning,
never sizes past the capital or the rupee risk budget, and never plans a
session NSE is closed.

## Safety

- Education and tooling, not financial advice. Not a SEBI-registered adviser.
- Data is delayed and unofficial (Moneycontrol, then NSE archives; Yahoo only when named in NSETRADER_PROVIDERS).
- Paper trading by default (`"paper": true`). Nothing here places an order; only trader-broker can,
  and only after trader-risk passes that exact order, the user types an explicit yes for it, and the
  user clicks Allow once on Claude's own approval card.
