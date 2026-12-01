---
name: trader-alerts
description: >-
  Price Alerts for NSE India. Rings when a price, a stop or the opening bell
  hits. Turns the trade plan into three alerts in one go (a day trade: the
  stop, the target and "flat by close" at the plan's flat-by: 15:15 IST,
  15:05 before 7-Dec-2026; a swing: the stop and target every session to
  hold_until, plus the time exit on hold_until; an intraday short from
  trader-pick: the stop above, the target below, each saying cover), plus rupee levels, percent moves from the previous close, any
  IST time and the 09:15 opening bell, each ringing once. Knows NSE hours
  (09:15-15:30, entries 09:30-14:30) and NSE holidays, keeps .NS symbols
  exactly (M&M.NS, BAJAJ-AUTO.NS), fetches free delayed quotes through
  nsetrader (Moneycontrol, then the NSE bhavcopy) and writes
  trader/prices.json in rupees for sizing and the risk check. Use when the
  user says "alert me when", "tell me if TCS.NS hits 2,400", "watch my
  stop", "watch my trade", "remind me to square off by 3:05", "is NSE open
  today", "when does the market open", "aaj market khula hai", "get me a
  price", or right after /trader-exit writes a plan.
argument-hint: "[symbol.NS] [price in rupees]"
---

# trader-alerts

Price Alerts watches the numbers so the user does not have to stare at a
chart. An alert is information, never an order: when a stop alert rings,
nothing is sold by this skill. What sits at the broker depends on the trade:
an intraday (MIS) trade from trader-budget has only its SL sell (placed after
the fill); its **target is not resting anywhere**, it is a modify of that stop
the user sends when the target alert rings (trader-broker `ticket.py target`).
A swing (CNC) trade has its stop and target on one GTT OCO. The alerts tell
the user what happened, what to send now, and when it is time to be flat.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
The script imports `nsetrader` from the project root (three folders up) for
the IST clock, the NSE calendar, `.NS` symbols, TLS through the proxy CA
bundle, and prices.

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" clock                           # NSE open or closed, next open, flat-by countdown
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan                 # stop, target, flat by close (swing: to hold_until + time exit)
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --opening-bell              # rings at 09:15 IST
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol TCS.NS --stop 2356
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol TCS.NS --target 2483.20
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --at 15:05 --label "flat by close" --symbol TCS.NS
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol "M&M.NS" --pct 2
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                           # exit 0 = something rang
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote TCS.NS --write            # -> trader/prices.json (rupees)
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote --holdings --write        # portfolio + plan symbols
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset 'tcs-plan-stop'
```

`--now "2026-11-20 15:05"` pins the clock (IST; a time ending in `Z` is UTC
and is converted). Without it the clock is `nsetrader.market.now_ist()`,
which honours `NSETRADER_NOW`. `--offline DIR` reads saved nsetrader price
fixtures instead of the network; `--source moneycontrol` (or `yahoo`,
`nse-bhavcopy`) pins one quote provider. Quote `M&M.NS` in the shell: the `&`
is special there. Rule ids are shell-safe: the `&` is dropped (`M&M.NS` gives
`mm-plan-stop`, `BAJAJ-AUTO.NS` `bajaj-auto-plan-stop`); quote ids anyway, as in
`alerts.py reset 'mm-plan-stop'`. `reset` also takes an old `m&m-...` id.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the trade from trader-exit, for `add --from-plan` |
| `trader/config.json` | `flat_by`, when the plan has none |
| `trader/alerts.json` | the rules (`alerts.example.json` in this folder) |
| `trader/state/alerts.json` | which rules rang and when (IST), so each rings once |
| `trader/prices.json` | the latest quotes in rupees, merged in, for trader-budget and trader-risk |
| `trader/portfolio.json` | the symbols held, for `quote --holdings` |

`trader/prices.json` keeps the shape the pack already uses (`as_of` and
`detail.<SYM>.fetched` / `.time` in UTC `Z`, `prices.<SYM>` the price) and
adds `currency: "INR"`, `exchange: "NSE"` and IST copies (`as_of_ist`,
`time_ist`, `fetched_ist`). Prices are keyed by the `.NS` symbol exactly as
nsetrader writes it, so `M&M.NS` stays `M&M.NS`.

## Rule types

| type | rings when | rings again |
| --- | --- | --- |
| `above` / `target` | price at or above `price` (₹) | after `reset`, or on its own if `"rearm": true` and the price fell back |
| `below` / `stop` | price at or below `price` (₹) | same |
| `pct_move` | moved `pct` percent from the previous close (or `ref`), optional `direction` up or down | once per day at most |
| `time` | the IST clock passed `at` ("15:05") on an NSE trading day | once per trading day |
| `opening_bell` | NSE is open (from 09:15 IST) | once per trading day |

A rule with `"date"` is watched on that IST date only; `--from-plan` rules
of a day trade carry the plan's date, so yesterday's stop never rings today.
A rule with `"date"` and `"until"` is watched on every IST date in between,
and only a quote from a session in that range rings it: that is how a swing
plan's stop and target are watched from its first session to `hold_until`. While NSE is
open no price rule rings on a quote from an earlier session: a delayed quote
is the close of the last finished bar, so between 09:15 and about 09:20 it is
still yesterday's close. A `pct_move` only counts a quote from today, so a
holiday never replays the last session's move.

## Swing plans (CNC, from trader-pick)

`add --from-plan` recognises a swing plan (`product` CNC, `mode` swing,
`interval` 1d, or a `hold_until` after its `date`) and writes:

- `<code>-plan-stop` and `<code>-plan-target` with `"date"` = the first
  session and `"until"` = `hold_until`, `"product": "CNC"`;
- `<code>-time-exit`: a time alert on `hold_until` at the plan's
  `time_exit.at` (else `market.flat_by(hold_until)`): if neither level has
  hit by then, sell (trader-broker `flatten --symbol ... --product CNC`).

No "flat by close" alert on the entry day: a CNC position is held overnight
by design and is never squared off by the broker.

## Intraday short plans (MIS, from trader-pick)

`add --from-plan` reads the plan's `direction` ("short") or `side` ("sell"),
docs/design/shorts-zones.md. For an intraday short it writes the same three
ids (`<code>-plan-stop`, `<code>-plan-target`, `<code>-flat-by`) for the plan's
day, each with `"side": "short"`, and mirrors the levels:

- the **stop** rings when the price rises to or above the stop (it sits above
  the entry); the **target** when it falls to or below the target;
- the rings say **cover** ("Cover the short: buy the shares back"), and the
  advice under them is the short's: the SL BUY placed after the sale filled,
  `ticket.py target` modifying that SL BUY into a LIMIT buy at the target,
  `ticket.py flatten` writing the BUY that covers it;
- the **flat-by** alert is at the same time as a long's,
  `market.flat_by(<plan date>)` (15:05 before 7-Dec-2026, then 15:15), and says
  to cover a short still open.

A swing short plan (CNC, swing mode, daily bars or a `hold_until` after its
date) is refused: NSE cash shares can be sold short only intraday. So is a
short plan whose levels point the wrong way (it needs target < entry < stop)
or whose `direction` and `side` disagree. Long plans (no `direction`, or
"long", `side` "buy") work exactly as before.

## Flat by close

The flat-by alert from a day-trade plan rings at the plan's `flat_by`, never
later than `nsetrader.market.flat_by(<plan date>)`:

- **15:05 IST for sessions before 7-Dec-2026.** Until 4-Dec-2026 stocks with
  derivatives stop continuous trading at 15:15 for the closing auction, and
  brokers start squaring off intraday (MIS) positions from about 15:05.
- **15:15 IST from 7-Dec-2026**, when every stock trades continuously to
  15:30 again.

An earlier `flat_by` (from the plan or `trader/config.json`) is kept. A later
one (a US-era "15:55", or "15:15" on a closing-auction day) is pulled back to
the limit, and `add --from-plan` says so. `before_close` is accepted for old
rules and does nothing: NSE has no early closes.

## Quotes

- `nsetrader.data.quote()`: Moneycontrol's 1-minute bars (with the previous
  close from daily bars), then the NSE bhavcopy (the last session's close).
  Yahoo is not used by default (it answers HTTP 429 from Indian networks);
  `--source yahoo` or `NSETRADER_PROVIDERS` names it. A provider that fails
  is skipped for 15 minutes by every call (a shared circuit breaker).
- All HTTPS goes through `nsetrader.net` with the proxy's CA bundle
  (`$NSETRADER_CA_BUNDLE`, `$SSL_CERT_FILE`, then `./cacert.pem`).
  Certificate checks are never turned off.
- Free quotes are unofficial, delayed and can lag. They are fine for alerts
  and for checking a size, not for timing an order. The broker's price is the
  one that fills. Each price in `trader/prices.json` keeps its quote time, and
  trader-risk only uses one under 15 minutes old.
- If every provider is down, read the price from the broker (the Kite
  connector's quote or LTP tool, or the broker app) and write it into
  `trader/prices.json` as `{"as_of": "...Z", "prices": {"TCS.NS": 2407.0}}`.

## The NSE clock

India Standard Time (UTC+05:30, no daylight saving). Pre-open call auction
09:00 to 09:15, normal session 09:15 to 15:30, opening range 09:15 to 09:30,
new intraday entries 09:30 to 14:30, flat by 15:15 (15:05 before 7-Dec-2026).
Closed on weekends and on NSE's cash-market holidays from
`nsetrader/data/nse_holidays.json` (NSE's official list, refreshed from
`/api/holiday-master`). In 2026 these include 15-Jan (Municipal Corporation
Election, Maharashtra), 26-Jan, 03-Mar, 26-Mar, 31-Mar, 03-Apr, 14-Apr,
01-May, 28-May, 26-Jun, 14-Sep, 02-Oct, 20-Oct, 10-Nov, 24-Nov (Prakash
Gurpurb Sri Guru Nanak Dev) and 25-Dec. The Diwali Muhurat evening session
counts as closed. For a year NSE has not published yet, weekdays count as
trading days and `clock` says the list is not out.

## Steps

1. Right after trader-exit (or trader-pick) writes the plan, run
   `add --from-plan`. Confirm the three alerts back to the user: the stop,
   the target and the flat-by time (a swing: the time exit on `hold_until`),
   all in rupees and IST, and the days they are for.
2. Run `check` while the trade is open: every few minutes from a Claude
   scheduled task or `/loop 5m`. Each run fetches only the symbols in today's
   rules and rings each alert once. A check reads the latest delayed quote;
   it is not a live feed, and a price can pass a level between two checks.
3. Tell the user what rang in one line each, with the next step `check`
   prints under it:
   - **MIS target**: move the exit now. Nothing rests at the broker: trader-broker
     `ticket.py target --symbol 'M&M.NS' --stop-order-id <stop's order_id>`
     modifies the SL sell into a LIMIT sell at the target, then trader-risk and
     the user's yes (paper: `ticket.py paper` checks the paper trade).
   - **MIS stop**: the SL sell placed after the fill should have triggered:
     check the position and record the fill; if it did not fill, `flatten`.
   - **Short stop or target** (an intraday short): cover. The stop is the SL
     BUY placed after the sale filled; the target is `ticket.py target`, which
     modifies that SL BUY into a LIMIT buy; `flatten` writes the covering BUY.
   - **CNC stop or target**: that leg of the GTT OCO should have fired (the
     shares must be in the demat, T+1, and authorised): check the holding and
     record the fill; if it did not fire, sell by hand with `flatten --product CNC`.
   - **Flat by close / time exit**: close anything still open: trader-broker
     `flatten`, then trader-risk, then the user's yes.
   Never act for them.

## Example: TCS.NS on Friday 20-Nov-2026

Real Moneycontrol 5-minute bars. TCS opened at ₹2,320.00 against a previous
close of ₹2,342.70 and made its opening range ₹2,320.00 to ₹2,392.00. The
10:15 bar closed at ₹2,398.40, above the range high, so trader-exit planned:
entry ₹2,398.40, stop ₹2,356.00 (the range midpoint), target ₹2,483.20 (2R),
flat by 15:05. `add --from-plan` writes `tcs-plan-stop`, `tcs-plan-target`
and `tcs-flat-by` for 2026-11-20; with `add --opening-bell` and
`add --symbol TCS.NS --pct 2` there are five rules.

At 09:15 only the bell rings. The delayed quote is still Thursday's close,
₹2,342.70, which is below the stop, and the tool does not ring the stop on
it. At 10:20:

```
NSE OPEN (2026-11-20 10:20 IST, regular session). Flat by 15:05 (in 285 min). New entries until 14:30.
ALERT TCS.NS moved +2.38% to ₹2,398.40 (from ₹2,342.70, the previous close).
```

At 10:25:

```
NSE OPEN (2026-11-20 10:25 IST, regular session). Flat by 15:05 (in 280 min). New entries until 14:30.
Nothing hit. 5 rule(s) watched today, TCS.NS ₹2,407.00.
```

TCS peaked at ₹2,414.50 and never reached the stop or the target. At 15:05:

```
ALERT Flat by close: it is 15:05 IST (set for 15:05), the market closes at 15:30. Until 4-Dec-2026 stocks
with derivatives stop continuous trading at 15:15 for the closing auction. If TCS.NS is still open, close
it: trader-broker flatten --symbol 'TCS.NS' builds the sell ticket, then trader-risk and your yes. An
intraday (MIS) position left open is squared off by the broker near the close, often with an extra charge.
```

It rings once. On Tuesday 24-Nov the check says
`NSE closed (2026-11-24 09:30 IST, NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev). Next open 2026-11-25 09:15 IST.`
and the bell stays quiet.

The same bars hold a stop day and a target day. BAJAJ-AUTO.NS on 16-Nov: its
09:40 bar closed at ₹10,804.00, below the ₹10,811.00 stop. M&M.NS on 19-Nov:
its 09:55 bar closed at ₹3,464.00, above the ₹3,458.80 target, and `check`
says to move the exit now (`ticket.py target --symbol 'M&M.NS' ...`): the MIS
target is a modify of the stop, not an order already at the broker. After
15:05 the status line says the flat-by has passed: every day trade should
already be closed.

## Rules

- An alert is a fact about a price or the clock. Say it as a fact.
- Never present a quote as live. Free quotes are delayed and unofficial.
- Confirm every new rule back to the user: symbol (`.NS`), type, level in ₹,
  day, IST time.
- Money in rupees with Indian grouping (₹1,23,456.70). Times in IST.

## What it never does

It never places, cancels or changes an order, never claims a quote is
live, and never predicts where a price is going.

## Safety

- Education and tooling, not financial advice. Not a SEBI-registered adviser. A PASS is a rules check,
  not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms. Long
  by default; intraday trades are MIS and flat by the flat-by time, swing trades CNC. An intraday (MIS)
  short only when the user asked trader-pick for one (side short / both); never a swing short.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
