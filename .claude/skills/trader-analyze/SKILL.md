---
name: trader-analyze
description: >-
  Stock Analyst for NSE India. Takes one company name or .NS symbol
  ("reliance", "tata motors", "m&m", "HDFCBANK.NS", "sula vineyards") and
  writes one honest page about it: the last price and its 52-week range; how
  far the stock could go, as "about N%" chances of touching +X% within 1 day,
  1 week, 2 weeks, 1 month or 3 months, measured from the pooled history of
  about 475 NSE stocks scaled by this stock's volatility (method V), with the
  base rate of a typical NIFTY 50 stock and how often such forecasts came
  true; the technical picture including Smart Money Concepts (order blocks,
  fair value gaps, BOS / CHoCH, liquidity on 1D, 60m and 15m); fundamentals
  from NSE XBRL filings (quarterly results, P/E against the sector index,
  ROE, debt, shareholding and pledge, a 0-100 score with its coverage); news
  (The Economic Times headlines, read by Gemini when a key is set, and NSE
  filings, scored and merged by story, upcoming results); what the big money did (broker calls with
  targets from headlines, FII / DII / mutual fund holding changes, bulk and
  block deals, insider and SAST filings); what analysts say (how many in
  favour / against, summed up); a summary; and a Bullish / Neutral / Bearish
  verdict with an agreement score. SMC, news, fundamentals, analysts and
  broker calls never change a probability. (US stocks: /us-trader-pick.) Use when the user says "analyze reliance",
  "tell me about TCS", "is HDFC Bank a buy", "what are the chances M&M goes
  up 5% this week", "will sula go up", "kya RELIANCE upar jayega", "SMC
  view on infosys", "fundamentals of dixon", "what are brokers saying about
  M&M", "stock analysis", or "deep dive on a stock".
argument-hint: "<company name or SYMBOL.NS> [--pct 5] [--horizon general|1d|1w|2w|1m|3m|6m|1y|3y|5y]"
---

# trader-analyze

The Stock Analyst looks at one NSE stock from five sides and says what each
side shows, in plain words. It is a description, not a recommendation: the
chances come from how stocks that moved like this one did in the past, and
the other readings describe the stock without changing those chances. It
never places an order and never sizes a trade (that is /trader-pick, then
/trader-budget and /trader-risk).

Everything is the NSE cash market: India Standard Time (IST, UTC+05:30, no
daylight saving), session 09:15 to 15:30, weekends and NSE holidays closed
(24-Nov-2026 Prakash Gurpurb Sri Guru Nanak Dev, 25-Dec-2026 Christmas,
15-Jan-2026 and the rest of NSE's official list). Money is rupees with
Indian grouping (₹1,23,456.70). Symbols are `.NS`, kept exactly as given
(`M&M.NS`, `BAJAJ-AUTO.NS`); quote `&` in the shell.

`${CLAUDE_SKILL_DIR}` below is this skill's folder. `PROJECT_ROOT` is three
folders up from it (the folder that holds `nsetrader/`).

```bash
cd "${CLAUDE_SKILL_DIR}/../../.."      # PROJECT_ROOT
python3 -m nsetrader analyze reliance --json
python3 -m nsetrader analyze "tata motors" --json            # two listings: exit 3, choose one
python3 -m nsetrader analyze 'M&M.NS' --pct 3 --horizon 2w --json
python3 -m nsetrader analyze "hdfc bank" --pct 8 --horizon 1m --json
python3 "${CLAUDE_SKILL_DIR}/analyze.py" sula vineyards --json   # same, from anywhere
```

A US company ("AAPL", "apple") is not an NSE stock: hand off to
/us-trader-pick, which analyzes US stocks the same way.

Without `--json` it prints the same analysis as plain text in the order
below. Progress (Search, Prices, Technical, SMC, Odds, Fundamentals, News,
Big money, Analysts, Verdict, Summary) goes to stderr; `--quiet` silences it. `--now
"2026-11-24 10:00"` (IST) pins the clock for a demo. The first look at a
stock takes about 10-25 s through this network (NSE's results filings are
slow to download); a second look within the cache lifetimes takes under a
second.

## Step 1: what to ask

Only the company is required. If the user asks about a move ("5% in a
week", "10% in a month"), pass `--pct` and `--horizon` (1d, 1w, 2w, 1m, 3m;
default 1w; the verdict's weights follow the horizon too). Without `--pct`
the question is +5% within the horizon (`odds.query.default` is true).
`--pct` must be more than 0 and at most 50.

If the user names a longer time frame ("for 6 months", "is it a 1-year
hold", "next 3 years", "good for 5 years?"), pass `--horizon 6m`, `1y`, `3y`
or `5y`; for an overall look with no time frame ("tell me everything",
"short and long term"), `--horizon general` (DESIGN.md §10.12). The odds stop
at 3 months: the question is then answered for 3 months (1 month for
general; `odds.query.asked_horizon` and `odds.horizon_note` say so). The
look ahead is `timeframe.scenarios`: bear / base / bull prices from the
company's profit growth and P/E, **stated assumptions, never a chance**.
Quote them with their assumptions (`scenarios.growth.basis`, the P/E) and
`scenarios.note`; never turn a scenario into a probability or a target.

## Step 2: run it and handle the three answers

Run `python3 -m nsetrader analyze <name> [--pct X --horizon H] --json` from
`PROJECT_ROOT`.

- Exit 0, `"ok": true`: an analysis (Step 3).
- Exit 3, `"ok": false, "reason": "ambiguous"`: the name fits several
  stocks about equally ("tata motors": Tata Motors demerged, so TMPV keeps
  the old listing and ISIN INE155A01022 and TMCV is the commercial-vehicle
  company listed 12-Nov-2025; "bajaj", "adani", "mahindra" are group
  names). Show `message` and the `alternatives` (symbol, name, note) and ask
  which one; then run again with the `.NS` symbol.
- Exit 3, `"reason": "not_found"`: say `message`, offer the
  `alternatives` (look-alike names) and ask for the NSE symbol.
- Exit 1: bad input (stderr names it) or no data at all.

## Step 3: write the analysis in this order (DESIGN.md §10.3)

1. **Header**: `name` (`symbol`), `industry`; `price.last`,
   `price.change` / `change_pct`, "close" or "as of" `price.as_of` (delayed),
   the 52-week range and `from_52w_high_pct`. If `alternatives` is not
   empty, mention the other matches in one line. Then the **summary**:
   `summary.about.text` (what the company does, with its source) and
   `summary.text`; say "summed up by Gemini" or "by rules" from
   `summary.engine`. Open the whole answer with the **final analysis**:
   `summary.conclusion` (by Gemini or the rules, `summary.conclusion_engine`)
   and `summary.conclusion_note`. Then **your time frame** (`timeframe.label`):
   `timeframe.text`, then its `points` in order ("+" good, "−" warn).
   Beyond 3 months (`timeframe.odds_cover` false) say that the page has no
   chance for that time frame and give the scenario table
   (`timeframe.scenarios.cases`: growth, P/E, price, change) with its
   drivers and `scenarios.note`. For general, the near term and the long
   term in turn (`points[].group`).
2. **Verdict**: `verdict.label` (with `verdict.lean` when set), "agreement
   `agreement_label` (`agreement`/100)", and the four pillar scores with their
   weights from `verdict.pillars`. Say which pillars had no data
   (`used: false`, `why_not`): their weight was spread over the rest. Name
   `verdict.conflict` if present. Always add `verdict.honesty` and explain
   that agreement is not a probability (`verdict.agreement_help`).
3. **How far could it go? (from history, not a forecast)**: quote
   `odds.query.text` exactly ("About 15% chance of touching +5% (₹1,418.55)
   within 1 week; about 7% of closing the week at or above it."), then
   `odds.query.headline`, `odds.query.came_true`, the base rate
   (`odds.query.base_rate.text`), `odds.query.confidence_row`, and
   `odds.query.direction` (about a coin flip). Add `odds.query.stretch`,
   `odds.query.warning` and `odds.query.note` when present. Offer one or two
   cells of the grid (`odds.touch_up[h]`, "about N%") and the 80 / 50 / 20%
   upside line (`odds.confidence_upside[h]`) if the user wants more. Every
   item in `odds.warnings` (results inside the horizon, new listing) goes
   next to the number.
4. **Technical + SMC**: `technical.score` / `label`, `trend`, the
   `signals` (Trend, Momentum, Relative strength, SMC structure, Volume)
   with their values, nearest `levels.support` / `levels.resistance` with
   their basis, any `technical.setups` (the picker's chart patterns at the
   last close). Then SMC: `smc.bias` (combined, 1d, 60m, 15m) and the daily
   `smc.timeframes["1d"].summary`. **Always add `smc.evidence_note`**: "SMC
   levels are descriptive. On NSE history they did not improve the odds of a
   rise beyond chance (see docs/research/smc-spec.md)."
5. **Fundamentals**: `fundamentals.score` / `label` and the coverage
   ("scored on N of 100 points"; no score below 50), the latest quarters
   (revenue and net profit with YoY), `valuation` (P/E vs `sector_pe` of
   `sector_index`, P/B, ROE, D/E, market cap, dividend yield),
   `shareholding` (promoter, FII, DII, MF, retail, pledge and the QoQ
   changes), 2-3 `reasons` and every `warnings` line (EPS gaps, a lending arm
   scored on the standalone filing).
6. **News**: `news.score` / `label`, `news.summary` ("N Economic Times
   headline(s) and M NSE filing(s)"), the top items with their tone and
   source (headlines come from one source, The Economic Times; NSE
   corporate announcements are labelled "NSE filing", the company's own
   disclosures, counted apart), `news.upcoming` (results dates). Say who
   read the headlines: `news.engine` ("gemini", "lexicon" or "mixed") with
   `news.engine_reason` when Gemini was not used, and `news.gemini.note`.
   The 0-100 score stays on the validated lexicon; Gemini's reading is
   shown beside it and never changes a probability or the score.
   Headlines are leads, not facts.
7. **Big money**: `big_money.score` / `label` with `coverage.text` ("2 of 4
   sources have something to say"), the broker calls (broker, rating,
   target, upside, date) and `consensus` with its note "From headlines in the
   last 30 days, not a full analyst consensus.", `holdings_change`,
   `deals` with `deals_coverage`, insider / SAST lines from `reasons`, and the
   market-wide FII / DII flow as context only.
   **Order flow** (`order_flow`, when available): `summary`, then each
   `windows` row (Today, 3 days, 3 months: delivery buying, vs market, rank,
   sector rank) with its `reading.text` ("Leans positive (weak)" or
   "Unclear"), `reading.reason` and `reading.evidence.text` (what 12 years of
   NSE data showed for that time frame), the session's `intraday` delta and
   any `gap_note`, and `lean_note`. Say it is a proxy (no tick data) and a
   reading, not a forecast: never "will", never a probability, and it does
   not change the odds or the verdict.
8. **What analysts say**: `analysts.indicator.label` and
   `analysts.indicator.text` (how many in favour, neutral, against, and
   whether that is the named views or a site's count: `basis`, `source`;
   say "fewer than 10" when `enough` is false), the median target and range
   (`analysts.targets`), each `analysts.consensus` row (S&P Global via
   StockAnalysis, Tickertape, Nasdaq), a few `analysts.views` (firm, rating,
   target, date, source), and `analysts.summary.text` with its engine.
   Always add `analysts.note` ("not a full consensus and not a forecast. It
   never changes a probability."). Sources that failed are in
   `analysts.sources`.
9. **Warnings**: every line of `warnings` (holiday, stale prices, a pillar
   that did not answer, results inside the horizon, pledges).
10. **The disclaimer**, verbatim from `disclaimer`.

## Example (live, Tue 24-Nov-2026, an NSE holiday, 23-Nov close)

`python3 -m nsetrader analyze reliance --json`: Reliance Industries Ltd.
(RELIANCE.NS), ₹1,351.00, -1.92%. Verdict Bullish, agreement Medium
(46/100): technical 81, news 55, big money 70, fundamentals 70. About 15%
chance of touching +5% (₹1,418.55) within 1 week; about 7% of closing the
week at or above it; forecasts like this came true 16-18% of the time
(2016-2026, 475 NSE stocks); a typical NIFTY 50 stock: about 16% for +5%
within a week; 4 in 5 similar cases reached at least +0.8%, 1 in 2 reached
+2.1%. Ending the week higher: about 51%, a coin flip. Same day: TCS.NS about
25%, M&M.NS about 22%, HDFCBANK.NS about 19%, SULA.NS (a small cap, ATR
3.4% a day) about 32% for +5% within 1 week. The numbers change with every
new bar.

## Honesty rules (never break these)

- Probabilities come from method V only. **Never** raise or lower a
  number because of SMC, the news, fundamentals, broker targets, deals or
  the verdict, and never imply they do. The verdict sits beside the odds.
- Say "about N%" with the horizon and the base rate. Under 3% is "under
  3%", above 97% "over 97%"; no decimals of a probability. Never "will",
  "sure", "guaranteed", "target hit".
- Direction ("will it close higher?") is about a coin flip: say so.
- An 80% chance of +5% in a week has appeared in about 1 in 1,000 past
  stock-weeks, all in crash-level volatility. If the user expects that,
  say it plainly.
- SMC text always carries the evidence note. Broker targets are opinions
  quoted in headlines, never a consensus or a promise. No paywalled or
  locked fields: the tool reads NSE filings and public headlines only.
- 3-month numbers are probably optimistic (built from stocks still listed
  today); results or a market fall can do what history never did.
- Never invent a number: copy rupees, dates and percentages from the JSON.

## What it never does

It never places an order, never sizes a trade, never calls the verdict a
recommendation or the agreement a probability, never hides a pillar that
had no data, and never shows a probability that did not come from the
JSON. For a trade plan with an entry, a stop and a size, hand off to
/trader-pick (then /trader-budget, /trader-risk, /trader-alerts); for live
headlines, /trader-news; for the full results table, /trader-analyst.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
