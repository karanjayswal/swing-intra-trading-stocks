---
name: us-trader-pick
description: >-
  US Stock Picker. US ONLY: NYSE and Nasdaq stocks (the S&P 100 large caps
  or your own US tickers like AAPL, MSFT, BRK.B), priced in US dollars, on
  New York time; not for NSE India or .NS symbols (use trader-pick for
  those). Finds the best US swing trade for your dollars, the % move you
  want, how long you can hold (2d, 1w, 2w, 1m, 3m or N sessions) and the
  most you can lose ($100, or a % of capital). Scans about two years of
  delayed daily bars (Nasdaq, CNBC as the fallback) for a 20-day breakout on
  volume or a pullback to the 20-day EMA in an uptrend, puts the stop under
  the chart structure (ATR-bounded), sets your target, sizes whole shares to
  your dollar risk (commissions $0, SEC and FINRA sell fees included) and
  simulates 2,000 paths from the stock's own history for the chance of
  target before stop, shown as "about N%" with a base rate. Beside it, never
  changing it: SEC fundamentals (a 0-100 score with coverage), what notable
  13F filers such as Berkshire Hathaway held more or less of last quarter,
  and recent headlines, with a Bullish / Neutral / Bearish verdict. Times in
  ET with IST next to them. Also analyzes one US stock in depth (summary,
  what analysts say with how many are in favour and against, odds, chart,
  SEC fundamentals, 13F, headlines). Use when the user says "US stock pick", "which
  US stock should I buy", "best S&P 100 stock for 5% in 2 weeks", "I have
  $10,000 and can risk $100", "American stock swing trade", "is NYSE open",
  "pick a Nasdaq stock", "analyze AAPL", or "what do analysts say about Nvidia".
argument-hint: "[--capital 10000] [--pct 5] [--horizon 2w] [--risk 100|--risk-pct 1] [--symbols AAPL MSFT]"
---

# us-trader-pick

**US only.** This skill is for US-listed stocks (NYSE, Nasdaq) in US
dollars on New York time. It does not know NSE rules, rupees or `.NS`
symbols; for an Indian stock use `/trader-pick`. The engine lives in
`nsetrader/us/` and shares nothing with the NSE rules except the HTTPS
layer and the indicator maths.

US rules it follows: America/New_York time, shown with IST beside it (the
user is in India); NYSE regular session 09:30-16:00 ET, 13:00 early closes
(day after Thanksgiving, Christmas Eve) and NYSE holidays from NYSE's
published list (2026-2028, bundled); daily bars only, so no intraday picks;
dollars as `$1,234.56`; whole shares; long only, no margin, no shorting.

`${CLAUDE_SKILL_DIR}` is this skill's folder; `PROJECT_ROOT` is three
folders up (the folder that holds `nsetrader/`).

```bash
cd "${CLAUDE_SKILL_DIR}/../../.."      # PROJECT_ROOT
python3 -m nsetrader.us --capital 10000 --pct 5 --horizon 2w --risk 100
python3 -m nsetrader.us --capital 25k --pct 3 --horizon 1m --risk-pct 0.5 --json
python3 -m nsetrader.us --capital 5000 --pct 4 --horizon 1w --risk 75 --symbols AAPL MSFT NVDA BRK.B
python3 -m nsetrader.us status                       # NYSE open / closed / holiday, in ET and IST
python3 "${CLAUDE_SKILL_DIR}/pick.py" --capital 10000 --pct 5 --horizon 2w --risk 100   # same, from anywhere
```

Flags: `--capital` (dollars: `10000`, `10k`, `$2,500.50`), `--pct` (target
move %), `--horizon` (`2d`, `1w`, `2w`, `1m`, `3m`, `Nd`/`Nw`/`Nm`, at most
126 sessions; `intraday` is refused), `--risk` dollars or `--risk-pct` of
capital (default 1%), `--top N` (default 5: the best plus 4 alternatives),
`--symbols` (your own US tickers; `BRK-B` becomes `BRK.B`), `--no-fundamentals`,
`--no-copycat`, `--no-news`, `--deadline S` (time budget, default 600 s, 240 s
on Vercel), `--now "YYYY-MM-DD HH:MM"` (ET, for demos), `--json`, `--quiet`.
Exit 0 = a best stock, 1 = none passed (the closest are shown, marked not
recommended), 2 = bad input or no data.

Timing on this machine (2026-12-01): about 30-45 s for the whole S&P 100 with
an empty cache, under 1 s warm (prices and SEC data are cached under
`.cache/us/`).

## Step 1: collect the inputs

Ask in one short message for what is missing: dollars for this trade, the %
move wanted, how long they can hold, and the most they can lose (dollars or
% of capital). Do not guess the risk. If they give rupees, say this skill
works in dollars and ask for the dollar amount; do not convert silently.

## Step 2: run it and read the result

Run with `--json` when you need fields, else plain text. For each pick
report, in this order: ticker and name; the last close and its date; the
setup; the entry and how to place it (a buy-stop only fills if price trades
there, by `valid_until`); the stop and why it sits there; the target; whole
shares, dollars used, the loss at the stop and the profit at the target
with fees; the probability exactly as `probability.text` with its horizon
and base rate (`probability.statement`), and for a buy-stop the odds
counting the fill; the typical time to target; reward:risk; the signals
(fundamentals score and coverage, the 13F line with its quarter, headlines)
and the verdict; every warning.

When `best` is null, say so plainly with `no_best_reason` and show the
closest candidates as not recommended, with their reasons. Mention the time
zone: entries are for the next NYSE session, shown in ET with IST.

## Step 3: analyze one US stock (docs/design/analysts.md §5)

For "analyze AAPL", "tell me about Nvidia", "what do analysts say about
Apple": run `python3 -m nsetrader.us analyze <ticker or name> [--pct 5
--horizon 1w] --json` (horizons 1d, 1w, 2w, 1m, 3m). Exit 0 done, 2 bad
input, 3 the name matched no single US stock (show `message` and the
`alternatives`, then run again with the ticker). Report in this order:
`name` (`ticker`), `price` (last, change, `as_of_text` in ET with IST, the
52-week range); `summary.text` (and `summary.about.text`, from Nasdaq);
what analysts say: `analysts.indicator.label` and `.text` (how many in
favour, neutral, against; named views or a site's count), the median target
and range (`analysts.targets`), the `analysts.consensus` rows (Nasdaq, S&P
Global via StockAnalysis), a few `analysts.views` and `analysts.note`; the
`verdict.text` with `verdict.honesty`; the odds exactly as
`odds.query.text` with `odds.query.base_rate.text` (SPY) and
`odds.calibration.note` (not back-tested on US history: say so);
`technical.summary`; `fundamentals` (score, coverage); `copycat.text`;
`news.text`; every `warnings` line; `notes.lrs`; `disclaimer`. Analysts and
the verdict never change the odds.

## Honesty rules (non-negotiable)

- A probability is a simulation from the stock's own past daily bars: say
  "about N%" with the horizon and the base rate, never "will", never a
  promise. Fundamentals, 13F holdings, news and the verdict never change it.
- A 13F is a snapshot of the last day of a quarter, filed up to 45 days
  later, by the firm (Berkshire Hathaway, not Warren Buffett), long US
  positions only. Say "held more shares at 30 Sep than at 30 Jun", never
  "bought".
- Say the data is delayed and unofficial; check the live price and the next
  earnings date before acting.
- Every answer ends with the result's `disclaimer`: not investment advice,
  not a SEBI-registered adviser, not a SEC- or FINRA-registered adviser.
- For a user in India, add the result's `notes.lrs` line neutrally: buying
  US shares goes through the RBI's Liberalised Remittance Scheme; check the
  current rules with a bank or tax adviser. Do not advise on tax.
- Nothing here places an order. Do not hand a US pick to `/trader-budget`,
  `/trader-risk` or `/trader-broker`: those are NSE-only (rupees, Kite,
  Indian charges).

## Data sources (verified 2026-12-01 from this network)

Prices: `api.nasdaq.com` historical (primary), `ts-api.cnbc.com` 1Y daily
bars (fallback); Yahoo answers HTTP 429 and stooq serves a JavaScript check
page, so neither is used. Fundamentals: SEC XBRL company facts. Copycat: SEC
EDGAR 13F-HR filings of Berkshire Hathaway, Pershing Square, Appaloosa,
Duquesne, Baupost and Third Point. News: Nasdaq's per-symbol RSS. SEC calls
carry a generic declared User-Agent (`NSETRADER_SEC_USER_AGENT` overrides
it), never the user's name or email. Methods for the fundamentals, 13F and
news parts are ported from trader-skill (MIT, (c) 2026 Jake Schincariol;
`nsetrader/us/LICENSE-trader-skill.txt`).
