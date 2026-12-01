---
name: trader-scanner
description: >-
  Chart Scanner for NSE India. Scans hundreds of NSE charts for setups:
  opening-range breakouts, flags, 20-day and 52-week breakouts, oversold
  bounces. Takes its list from NSE itself (NIFTY 50, NIFTY 100, NIFTY 200,
  NIFTY 500 or every EQ-series stock), keeps .NS symbols exactly as given
  (RELIANCE.NS, M&M.NS, BAJAJ-AUTO.NS), runs a pre-market scan of about 2
  years of daily bars and an intraday opening-range breakout scan on
  5-minute bars with the 09:15-09:30 IST range, says how many charts came
  back and which data provider served them, then writes
  trader/watchlist.json for trader-news and trader-entry. Delayed, free data
  through nsetrader (Moneycontrol, then the NSE bhavcopy), bar by
  bar, NSE holidays and IST built in. Use when the user says "scan the
  market", "scan NIFTY", "find me setups", "what is breaking out", "opening
  range breakouts", "ORB scan", "scan for bull flags", "oversold stocks",
  "52-week high stocks", "pre-market scan", "build my watchlist", "what
  should I look at today", or at the start of an NSE trading day before
  /trader-news.
argument-hint: "[universe | daily | orb] [--universe nifty200] [--at HH:MM]"
---

# trader-scanner

The Chart Scanner is the first step of a day trade on NSE. It reads the
charts of an NSE list (the NIFTY 200 by default) and lists the ones that
match a rule. That is all it does. A scan is a list of charts that match a
rule, not a list of stocks to buy, and a setup on a chart is not a
prediction. Most people who day trade lose money; the scanner does not change
that. It only saves you from flipping through 200 charts by hand.

Everything is India: times are IST (UTC+05:30, no daylight saving), the
session is 09:15 to 15:30, the opening range is 09:15 to 09:30, new intraday
entries are allowed 09:30 to 14:30, and every day trade is flat by the
flat-by of that session (15:05 IST until 4-Dec-2026 under the closing-auction
rules, 15:15 IST from 7-Dec-2026). Prices are rupees with Indian grouping
(₹1,23,456.70). Weekends and NSE holidays (24-Nov-2026 Guru Nanak Jayanti,
15-Jan-2026 and the rest of NSE's official list) are closed days.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe                          # NIFTY 200 -> trader/universe.txt
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe --universe nifty500 --refresh   # fresh list from NSE archives
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily                             # before 09:15 IST -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily --universe nifty50          # nifty50/100/200/500, all, or a file
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily --symbols 'RELIANCE.NS,M&M.NS,BAJAJ-AUTO.NS'   # or --watchlist FILE
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb                               # after 09:35 IST, NIFTY 50 -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --universe nifty200 --at 10:15   # cut the clock at 10:15 IST
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --watchlist trader/watchlist.json --json
```

Quote a symbol with `&` in the shell: `--symbols 'M&M.NS,TCS.NS'`. A bare
code gets `.NS` (`reliance` is `RELIANCE.NS`); a BSE `.BO` symbol is refused
with the reason.

Flags: `--universe NAME|FILE`, `--min-price 50` (rupees), `--min-turnover 10`
(daily: 20-day median turnover in ₹ crore), `--min-volume` (shares, 0 = off),
`--or-minutes 15`, `--min-volume-x X` (orb: breakout bar volume against the
range bars' average), `--now "2026-11-23 10:15"` (IST) to pin the clock,
`--offline PATH` to read saved nsetrader fixtures, `--providers moneycontrol`,
`--workers 6`, `--limit N`, `--no-write`, `--show N`, `--quiet`, `--json`.
`--max-confirm` and `--pause` are still accepted. Exit code 0 when the scan
found something, 1 when it found nothing or could not run (the reason is one
plain line).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/universe.txt` | written by `universe`: one `SYMBOL\|Name` a line (`M&M.NS\|Mahindra & Mahindra Ltd.`); read with `--universe trader/universe.txt` |
| `trader/watchlist.json` | written by `daily` and `orb`: `mode`, `as_of`, `universe`, `scanned`, `failed`, `source`, `hits[]`, plus `currency` INR, `exchange` NSE, `providers`, `coverage_pct`. trader-news and trader-entry read `hits[].symbol`; trader-entry's level mode reads `hits[].level` |
| `trader/config.json` | read by `orb`: `no_entries_after` (default 14:30) and `flat_by` (default 15:15, never later than the session's flat-by) |

The full list of keys added for India is in `docs/skills/trader-scanner.md`.

## The universe

`universe` takes the list from `nsetrader.symbols.universe`: the NIFTY 50,
NIFTY 100, NIFTY 200 or NIFTY 500 constituents from NSE archives
(`ind_nifty200list.csv` and friends), or `all`, every EQ-series stock in
NSE's `EQUITY_L.csv`. The bundled copies were downloaded on 2026-11-24;
`--refresh` downloads a fresh one first (it took 1.3 seconds for the NIFTY 50
on 2026-11-24). NSE's placeholder rows (such as "Dummy HEG Ltd.") are left
out. `daily` defaults to the NIFTY 200 and `orb` to the NIFTY 50 (the most
liquid names, a fast answer during the session); `--universe` picks another
list or a file.

## The daily scan (before the open)

About 2 years of daily bars (730 calendar days) for every symbol, through
`nsetrader.data.get_many` with a progress line. Moneycontrol serves the bars
(Yahoo is not used by default: it answers HTTP 429 from this network; name it
with `--providers yahoo,moneycontrol` to try it); the NSE bhavcopy is the last
resort (unadjusted, 120 days). Live on 2026-11-24 at
01:59 IST, the NIFTY 200 took 72 seconds on a cold cache, with 200 of 200
charts back (coverage 100%), all from Moneycontrol. Daily bars stay cached
until the next session.

Filters: last close at least `--min-price` (₹50), 20-day median turnover
(close x volume) at least `--min-turnover` (₹10 crore), at least 30 sessions,
and a last bar no more than 3 sessions old. Today's bar is left out until the
session closes at 15:30 IST, so the scan reads the same before the open and
during the session.

| setup | the rule on daily closes |
| --- | --- |
| `breakout_20d` | the last close is above every close of the 20 sessions before it |
| `breakout_52w` | the last close is above every close of the 250 sessions before it |
| `bull_flag` | up more than 10 % over the 10 sessions before the last 5, then the last 5 closes inside a 5 % range |
| `reclaim_ma20` | the close before was under its 20-day average, the last close is above it |
| `oversold` | RSI 14 (Wilder) under 30 |
| `oversold_bounce` | RSI 14 was under 30 the session before and the last close is up |

Hits are listed most traded first (price times volume, in rupees). Each hit
also carries `level`, the last session's high rounded up to the NSE tick
(`nsetrader.market.round_to_tick`), for `/trader-entry --setup level`, plus
`high20`, `turnover_cr`, `name` and `industry`.

## The opening-range breakout scan (during the session)

The opening range is the first `--or-minutes` (15) of the NSE session: the
09:15, 09:20 and 09:25 five-minute bars, 09:15 to 09:30 IST. A hit is the
first completed 5-minute bar after the range to CLOSE above the range high,
at that bar's close time (the 09:30 bar closes at 09:35). Every chart comes
with real highs and lows, so there is one pass, no second stage.

A chart is usable only when every 5-minute bar from 09:15 to the cutoff is
there; a missing bar means a halt, a thin stock or a provider gap (on
23-Nov-2026 Moneycontrol's bars for 7 NIFTY 50 names stop at 13:35, and the
scan counts them as unusable instead of guessing). A bar off the 09:15 grid
is dropped, and a bar counts only once it is complete (start + 5 minutes).

Before 09:35 IST (the first bar after the range has not closed), on a weekend
or an NSE holiday, after the 15:30 close, or at or after `no_entries_after`
(14:30 IST, the end of the entry window: a breakout found then is expired) it
prints one plain line and writes nothing. Live on 2026-11-24 the NIFTY 50
replay of 23 Nov took 17 seconds.

## Data and limits

- Prices come through `nsetrader.data` (TLS through `nsetrader.net`, never
  with verification off). They are free, delayed and unofficial, and can lag.
  Bars are 5-minute or daily bars, read bar by bar, not single trades.
- Coverage is always said: "Fetched 197 of 200 charts (3 failed or had no
  data)", which provider served them, and when one was rate limited. Never
  round a partial scan up to "the whole market".
- NSE's official holiday list via `nsetrader.market` (2026 from NSE's API).
  For a year NSE has not published yet, weekdays count as sessions and the
  tools say so.

## Steps

1. Once a week or so: `scan.py universe` (add `--refresh` after an index
   rebalance).
2. Before 09:15 IST: `scan.py daily`. Tell the user the counts (fetched,
   coverage, provider, liquid, scanned, hits) and the top few by setup.
3. After 09:35 IST (10:15 is the classic): `scan.py orb`. Tell the user how
   many usable charts broke their range and when, and that a later hit is
   closer to the price now. No new entries from 14:30 IST.
4. The user picks one chart. Hand it on: `/trader-news SYMBOL.NS` (what is
   moving it), then `/trader-entry SYMBOL.NS` (the entry bar by bar). Never
   pick for them.

## Example: Monday 23-Nov-2026, NIFTY 50 at 10:15 IST

Real Moneycontrol bars, saved in `tests/fixtures/skills/trader-scanner/`
(the same answer came back live on 2026-11-24 with `--now "2026-11-23 10:15"`):

```
python3 scan.py orb --universe nifty50 --now "2026-11-23 10:15"
Opening-range breakout scan, Mon 2026-11-23 10:15 AM IST: 15-minute range (9:15 to 9:30), 5-minute bars, NIFTY 50.
Fetched 50 of 50 charts; 50 usable.
Data: Moneycontrol 50 (coverage 100.0%; delayed, unofficial).
  Yahoo rate limited (HTTP 429), so Moneycontrol served the data.
5 of 50 charts closed above their opening-range high by 10:15 AM:
   9:40 AM  TECHM.NS         ₹1,788.80  range 1,760.40 to 1,784.80  +0.22% over
   9:45 AM  HINDUNILVR.NS    ₹2,076.90  range 2,057.20 to 2,073.50  +0.16% over
   9:45 AM  TCS.NS           ₹2,443.50  range 2,405.00 to 2,433.70  +0.40% over
   9:50 AM  INFY.NS          ₹1,123.00  range 1,107.70 to 1,120.50  +0.22% over
  10:10 AM  HCLTECH.NS       ₹1,367.70  range 1,351.10 to 1,364.90  +0.21% over
No new entries from 14:30 IST; every day trade is flat by 15:05 IST.
```

TCS.NS's range is the 09:15, 09:20 and 09:25 bars: high ₹2,433.70, low
₹2,405.00. The 09:40 bar (bar 5) closed at ₹2,443.50, 0.40 % over the high,
at 9:45 AM IST. M&M.NS and BAJAJ-AUTO.NS were usable but stayed under their
ranges. With `--min-volume-x 1.2` three remain (HINDUNILVR.NS and TECHM.NS at
9:45 AM, TCS.NS at 9:55 AM on 1.22x the range's volume). The user picks
TCS.NS and Claude hands it to `/trader-news TCS.NS`, then
`/trader-entry TCS.NS`.

The pre-market scan for Wed 25 Nov (closes through Mon 23 Nov; 24 Nov was a
holiday) matched 19 of the NIFTY 50: APOLLOHOSP.NS a 20-day and a 52-week
closing-high breakout at ₹9,257.00, EICHERMOT.NS and MAXHEALTH.NS a 20-day
breakout, TCS.NS a reclaim of the 20-day average at ₹2,460.00, and 15 bull
flags after the early-November rally (HDFCBANK.NS, ICICIBANK.NS,
RELIANCE.NS and others). The same scan over the NIFTY 200, live, matched 71
of 197 liquid charts.

## Rules

- Say what was scanned: how many symbols, how many charts came back, the
  coverage, which provider served them, how many were usable, and the time of
  the data in IST.
- Say "matched a rule", never "a buy", "a winner" or "a good trade".
- Never print a P&L, a return or a profit figure.
- A hit is stale once the price has moved on. Re-run before acting on it.
- Keep `.NS` symbols exactly as the user gave them; rupees with Indian
  grouping; times in IST.

## What it never does

It never places, sizes or checks an order, never says which stock to buy,
never calls data live or exchange-grade, never moves the 09:15-09:30 range,
and never promises that a setup works.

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
