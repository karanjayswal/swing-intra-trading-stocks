# Stock analysis tab: the method (probabilities, fundamentals, news, big money, verdict)

Research note, 2026-11-24. Owner of this file: the method researcher. It is the evidence and the
recipe behind the planned **"Analyse a stock"** tab: the user types a company name and gets upside
probabilities, a technical view (including Smart Money Concepts), a fundamental scorecard, a news
reading, what institutions and brokerages are doing, and one overall verdict.

Every number below comes from a computation on real data (`tests/fixtures/market`, plus a 12-year
download made for this study), a live probe made today through `nsetrader.net`, or a hand check whose
size is stated. The scratch code lived in `/tmp/sa/` (not part of the repo). Section 7 describes each
script in enough detail to rebuild it.

> Educational tool, not investment advice. Not a SEBI-registered adviser. Probabilities are
> frequencies from the past, not promises.

---

## 0. Decisions in one page

| question | answer, with the evidence that decided it |
| --- | --- |
| How should the tab compute "chance of +X% within H"? | **Method V, "volatility-scaled pooled history".** Express the target in units of the stock's current ATR(14) (k = X% / ATR%), then read the share of past windows, pooled across many NSE stocks, whose high reached k ATRs within H sessions. Over 12 years and 152 stocks (walk-forward, 126 months), V beats every unconditional alternative (the stock's own bootstrap, its own history, a reflection model) on every touch target. Brier skill vs a constant base rate is +6% to +9%; the project's current per-stock block bootstrap scores +3% to +5% at short horizons and below zero at 3 months. State cells on top of V gain at most 0.5% of Brier (§1.4). |
| Does state (trend, RSI, SMC) improve it? | **Barely.** Trend × distance-from-52-week-high cells improve Brier by 0.0002 (about 0.1%), significant on 2 of 11 targets; adding RSI and volatility regime (C_full) gains up to 0.0013 (0.5%) at 3 months, also significant on 2 of 11, and is worse than V when the pooled history is short. The parallel SMC prototype's structure, sweep and CHoCH states add nothing (every CI includes 0) and make direction calls worse (§1.5). The one real effect: stocks in an uptrend near their 52-week high reach upside targets 2-3 points more often than their (lower) volatility implies. Ship V; the trend cells are an optional v1.1. |
| Can anyone call the direction ("closes higher in a month")? | **No.** No method beat the plain base rate for close >= 0 at 5, 21 or 63 sessions. The current bootstrap is overconfident: its 70-80% calls came true 53% of the time over 12 years and 40% in the fixture year (§1.4). The UI must show direction as "about a coin flip", using the base rate. |
| How rare is "80% chance of +5% in a week"? | **Almost never honest.** In 69,078 stock-weeks (152 stocks, 2016-2026) V said >= 80% only 83 times (0.12%), all at crash-level volatility (ATR >= 13% a day). In the 2-year NIFTY 50 fixtures: 0 of 11,499. For a typical NIFTY 50 stock the honest 80% level for one week is about **+0.7% to +1.0%** (§1.6). |
| Can news, fundamentals or brokerage calls move the probabilities? | **Not now.** They are untestable today: there is no archive of past scores, so nothing shows they add information. The one testable "big money" proxy, up/down volume plus relative strength, added nothing (§1.5). The probabilities stay purely price- and volatility-based, and the four pillars are shown beside them. §5.3 gives the logging plan that would allow the test in a year. |
| Fundamentals | 0-100 points rubric over what NSE filings give for sure: quarterly XBRL P&L, half-yearly balance sheet and cash flow, bank asset quality. Ownership comes from the shareholding-pattern XBRL and the pledge API (both probed today), and valuation from P/E against the sector index P/E (NSE `allIndices`, probed today). Score only on present items and always show coverage. Banks, NBFCs, insurers and companies that consolidate a lender each get their own rules (§2). |
| News | Explainable lexicon scorer: phrases first, then terms, with negation, concessive clauses, hedges, company-name masking and a broker-call hook. Same-story clustering, procedural-filing table, recency weights. Hand-labelled check on 216 real headlines: **83.3% on the held-out test split** (majority baseline 44%), 94.6% precision on positive/negative calls, no opposite-sign error (§3.7). |
| Big money | Brokerage-call extractor: 60 houses, rating map, ₹ target parser with sanity checks. Checked on 1,295 headlines: 96% of 100 NSE-relevant extractions fully right, recall about 94%. Bulk/block deals, insider (PIT) trades, SAST, the shareholding trend and the pledge come from NSE APIs probed today (§4). |
| Verdict | Bullish / Neutral / Bearish with a 0-100 **agreement** score. Weights depend on horizon: technical 55% for 1 week, fundamentals 40% for 3 months. The UI calls it agreement, never accuracy or probability (§5). |

---

## 1. Upside probabilities

### 1.1 Definitions (what the UI shows)

All from the **last completed daily close** C0 (the "entry" of the question, not a trade plan).

| name | definition | note |
| --- | --- | --- |
| P_touch(X, H) | probability that some daily **high** in the next H sessions is >= C0 × (1 + X) | includes a gap open above the level (the open is part of the high) |
| P_close(X, H) | probability that the **close** of session H is >= C0 × (1 + X) | X = 0 is "ends higher" |
| P_dip(X, H) | probability that some daily **low** in the next H sessions is <= C0 × (1 − X) | the downside mirror, shown next to every upside number |
| upside at confidence c | the X with P_touch(X, H) = c: the (1 − c) quantile of the maximum favourable excursion | c = 80%, 50%, 20%: "4 in 5 similar cases reached at least +a%, 1 in 2 reached +b%, 1 in 5 reached +c%" |

Horizons (sessions): **1** (next session), **5** (1 week), **10** (2 weeks), **21** (1 month), **63** (3
months). The threshold grid scales roughly with √H and covers the typical range at each horizon:

| H | thresholds X (touch, up and down) | close |
| --- | --- | --- |
| 1 | 1, 2, 3, 5 % | 0, +1 % |
| 5 | 2, 3, 5, 8, 10 % | 0, +2, +5 % |
| 10 | 3, 5, 8, 10, 15 % | 0, +3, +5 % |
| 21 | 5, 8, 10, 15, 20 % | 0, +5, +10 % |
| 63 | 10, 15, 20, 30 % | 0, +10, +20 % |

A user-typed X ("+7% in 2 weeks") is answered exactly; the grid is only for the table.

### 1.2 Data and test protocol

Two datasets, both daily bars from Moneycontrol (split/bonus adjusted, nsetrader's data layer).

| dataset | stocks | bars | test dates | predictions per 5-day target |
| --- | --- | --- | --- | --- |
| **Fixtures** (`tests/fixtures/market`, offline, reproducible) | 50 NIFTY 50 | 2024-11-21 .. 2026-11-23 (495 sessions) | every session from 2025-12-01 (the first year is warm-up) | 10,850 (12 months, Dec 2025 - Nov 2026) |
| **Long** (downloaded today into `/tmp/sa/long` with `data.get_many(..., 4600 days, providers=["moneycontrol"])`, 160 requests, 97 s) | 152 with >= 300 bars: 97 of the NIFTY 100 plus 55 of 60 seeded-random other NIFTY 500 names (8 recent listings such as TMCV, PINELABS, URBANCO too short) | 2014-04-22 .. 2026-11-23 (up to 3,102 sessions) | every 5th session from 2016-06-01 | 68,630 (126 months) |

**Walk-forward, no look-ahead.** A prediction made at the close of date T uses only bars up to T. Pooled
training windows enter the pool only once their last bar is on or before T. Features are causal: ATR(14),
EMA20/50/200, RSI(14), 52-week high, the SMC prototype's streaming engine. The outcome uses bars T+1 .. T+H.

**Metrics.** Brier score, log loss (p clipped to [0.001, 0.999]), Brier skill score (BSS) against the
climatology K (the pooled base rate of every stock up to T), expected calibration error (ECE, 11 bins) and
reliability tables. **Uncertainty** comes from a month-block bootstrap (resample calendar months, 300-400
reps). It respects both overlapping windows and the fact that all stocks move together. Method
comparisons are **paired**: the same predictions per month, differences bootstrapped.

**Survivorship.** Both universes are today's index members, so stocks that fell out or were delisted
are missing. This biases upside base rates upwards, mostly at 63 sessions. In the 12-year tables the
3-month up-touch rate (P(+10%) 59%) is well above the down-touch rate (P(−10%) 41%). Treat the
3-month numbers as optimistic (§1.7).

### 1.3 Methods compared

| id | method | in the code |
| --- | --- | --- |
| K | climatology: pooled share of past windows (all stocks) with the outcome, same for every stock on a date | reference for skill scores |
| **A** | **block bootstrap** of the stock's own last 500 daily bars, block 5: the machinery of `nsetrader.simulate.first_passage` with no stop. For H <= 5 the expectation is computed exactly (H = 5 with block 5 is one random 5-bar window); for H > 5, 400 paths | what the picker does today |
| B | the stock's own full history: share of overlapping H-windows with the outcome | "this stock did it N% of the time" |
| G | reflection principle under zero-drift Brownian motion with EWMA(0.94) daily volatility: P_touch = 2(1 − Φ(ln(1+X)/(σ√H))) | parametric baseline |
| **V** | **volatility-scaled pooled history**: u = outcome / ATR%(start) for every past window of every stock; P = share of pooled u >= X / ATR%(now) | recommended |
| VO | V shrunk with the stock's own ATR-scaled history (pseudo-count 30 effective windows) | |
| C_* | V inside a **state cell**, shrunk toward VO with 30 effective windows (n_eff = n / H): C_trend = trend (close vs EMA50 vs EMA200) × distance from 52-week high in ATRs (<= 1.5, 1.5-5, > 5); C_full = C_trend × RSI band (< 40, 40-60, > 60) × volatility regime (ATR% vs its 1-year mean: < 0.8, 0.8-1.25, > 1.25); C_smc = placeholder SMC (3/3-pivot BOS/CHoCH in the last 10 bars × sell-side sweep in the last 5 × discount/premium); C_vol = 20-day up/down volume ratio band × 63-day relative strength vs NIFTY band; C_mix = trend × volatility regime × placeholder SMC | conditional analogs |
| S_* | the same with the **parallel SMC prototype** (`docs/research/smc_prototype.py`, causal `Engine.step`): S_struct = swing trend × internal trend × dealing-range zone; S_event = bullish CHoCH in the last 10 bars × sell-side sweep in the last 5 × swing trend; S_trend = EMA trend × SMC swing trend × zone | SMC features as specified in parallel |
| D_AC, D_AGC | equal-weight logit average of A and C_full (and G) | blends |
| R_A, R_G, R_C | walk-forward Platt recalibration of A, G, C_full (refit monthly on fixtures, quarterly on long, only on outcomes already known) | recalibration |
| S_stack | walk-forward logistic stack of logit A, G, VO, C_full | stacking |

### 1.4 Results

**The three targets the brief asked for** (bold = best; BSS vs K; ECE = expected calibration error):

| target | data | base rate | K Brier | A (bootstrap, today) | B (own history) | G (reflection) | **V** | C_full | D_AGC | R_C |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| touch +3% in 5 | long | 49.1% | 0.2502 | 0.2421 / +3.2% / ECE .018 | 0.2435 / +2.7% | 0.2389 / +4.5% / .033 | **0.2347 / +6.2% / .014** | 0.2343 / +6.3% / .010 | 0.2350 / +6.1% | 0.2357 / +5.8% |
| touch +3% in 5 | fixtures | 36.6% | 0.2336 | 0.2311 / +1.1% / .032 | 0.2312 / +1.0% | 0.2274 / +2.7% / .050 | **0.2216 / +5.1% / .017** | 0.2242 / +4.0% | 0.2240 / +4.1% | 0.2270 / +2.8% |
| touch +5% in 5 | long | 28.3% | 0.2033 | 0.1948 / +4.2% / .018 | 0.1961 / +3.6% | 0.1924 / +5.4% / .040 | **0.1874 / +7.9% / .014** | 0.1869 / +8.1% / .011 | 0.1879 / +7.6% | 0.1878 / +7.7% |
| touch +5% in 5 | fixtures | 17.6% | 0.1459 | 0.1445 / +1.0% / .034 | 0.1444 / +1.0% | 0.1426 / +2.2% / .038 | **0.1386 / +5.0% / .009** | 0.1405 / +3.7% | 0.1402 / +3.9% | 0.1424 / +2.4% |
| close >= 0 in 21 | long | 55.5% | **0.2478** | 0.2540 / −2.5% / .064 | 0.2498 / −0.8% | 0.2500 / −0.9% | 0.2481 / −0.1% / .005 | 0.2482 / −0.2% | 0.2484 / −0.2% | 0.2537 / −2.4% |
| close >= 0 in 21 | fixtures | 46.8% | 0.2547 | 0.2617 / −2.8% / .088 | 0.2617 / −2.8% | **0.2500 / +1.8%** (always 50%) | 0.2557 / −0.4% | 0.2579 / −1.3% | 0.2550 / −0.1% | 0.2613 / −2.6% |

Log loss ranks the methods the same way. Example, touch +5% in 5 (long): K 0.597, A 0.575, G 0.577,
**V 0.557**, C_full 0.556.

**Every target, 12-year data, BSS vs K (V / A):** touch +2% in 1: +9.0% / +5.1%; dip −5% in 5: +6.3% / +3.6%;
close >= 0 in 5: −0.0% / −0.5%; touch +5% in 10: +6.3% / +2.9%; touch +10% in 21: +7.3% / +3.2%; close >= +5% in
21: +1.1% / −2.1%; touch +15% in 63: +6.2% / −0.4%; close >= 0 in 63: −0.4% / −7.0%.

**Paired differences, Brier(method) − Brier(V), ×10⁻⁴, month-block 90% CI** (negative = better than V):

| target (long data) | A | B | G | VO | C_trend | C_full | C_vol | S_struct | S_event | S_trend |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| touch +2% / 1 | +84 [+55, +118] | +107 [+80, +141] | +45 [+36, +52] | +2.3 [+1.0, +3.6] | −2.8 [−5.5, −0.1] | −5.6 [−9.6, −1.5] | −1.4 [−2.9, +0.1] | −2.0 [−4.1, +0.3] | −1.5 [−3.2, +0.3] | −2.1 [−4.9, +0.7] |
| touch +3% / 5 | +75 [+52, +100] | +88 [+65, +114] | +42 [+35, +50] | +5.3 [+3.3, +7.3] | −2.3 [−4.9, +0.5] | −4.3 [−10.6, +2.0] | −0.7 [−2.1, +0.9] | −2.2 [−4.3, +0.1] | +0.2 [−1.1, +1.6] | −2.8 [−5.2, −0.1] |
| touch +5% / 5 | +75 [+52, +104] | +88 [+65, +115] | +50 [+42, +58] | +3.5 [+1.9, +5.0] | −2.3 [−4.3, −0.0] | −4.7 [−10.9, +1.2] | −0.8 [−2.0, +0.6] | −1.4 [−3.1, +0.5] | +0.2 [−1.0, +1.4] | −1.6 [−3.5, +0.6] |
| dip −5% / 5 | +48 [+24, +74] | +51 [+24, +82] | +53 [+43, +65] | +0.3 [−1.4, +2.2] | −0.5 [−1.5, +0.5] | −5.1 [−10.5, +0.2] | +0.4 [−0.4, +1.3] | +0.0 [−1.4, +1.6] | +0.8 [−0.3, +1.9] | +0.7 [−0.5, +2.1] |
| touch +10% / 21 | +87 [+47, +135] | +83 [+46, +127] | +74 [+58, +91] | +5.8 [+2.8, +8.8] | −0.5 [−4.8, +3.7] | −9.6 [−20.4, +1.0] | +0.6 [−2.3, +3.4] | −0.3 [−4.1, +3.8] | +0.4 [−2.1, +3.0] | −0.7 [−5.4, +3.9] |
| touch +15% / 63 | +147 [+78, +220] | +116 [+58, +176] | +115 [+80, +151] | +8.2 [+3.8, +12.6] | −0.3 [−6.8, +6.3] | −12.8 [−24.4, −1.0] | +1.2 [−2.9, +5.4] | +2.0 [−4.1, +7.9] | +1.6 [−3.0, +6.0] | +0.5 [−6.5, +7.4] |
| close >= 0 / 21 | +57 [+32, +81] | +15 [+5, +28] | +19 [−8, +46] | +4.3 [−1.4, +10.4] | +4.1 [+2.0, +6.7] | +3.0 [−3.9, +10.0] | +2.8 [+1.1, +4.9] | +3.8 [+1.2, +6.7] | +2.5 [+0.8, +4.6] | +5.2 [+1.7, +8.9] |
| close >= 0 / 63 | +159 [+116, +214] | +72 [+48, +98] | +52 [+9, +103] | +6.7 [+0.0, +13.7] | +6.1 [+0.7, +11.7] | +5.4 [−3.9, +13.2] | +3.0 [−0.9, +7.6] | +6.5 [+2.4, +11.2] | +6.2 [+2.8, +9.9] | +9.6 [+3.8, +15.7] |

For scale: V itself improves on K by about −160 ×10⁻⁴ on touch +5% in 5. A state cell moving Brier by
2 ×10⁻⁴ is about 0.1% of the score.

On the **fixtures** (one test year, training pool only months deep at the start) the conditional cells are
**worse** than V: C_full +18 [+4, +37] and S_event +6 [+3, +9] on touch +5% in 5, and C_full +30 [+10, +53]
on touch +5% in 10. Cells need a deep pool. In production the pool is a pre-built table (§1.7), not a few
months of history.

**Reliability, touch +5% in 5 sessions, long data** (predicted bucket: n, mean predicted → observed):

| bucket | V | A (bootstrap) | G (reflection) |
| --- | --- | --- | --- |
| 0-5% | 559: 4.0 → 8.6 | 29: 4.1 → 17.2 | 4,551: 2.8 → 11.2 |
| 5-10% | 4,573: 8.0 → 9.9 | 2,303: 8.2 → 11.4 | 6,721: 7.5 → 14.7 |
| 10-20% | 18,031: 15.3 → 16.5 | 14,518: 15.4 → 16.5 | 15,494: 15.1 → 19.8 |
| 20-30% | 19,376: 24.9 → 25.7 | 21,147: 25.0 → 25.5 | 15,156: 24.9 → 26.6 |
| 30-40% | 14,019: 34.6 → 36.0 | 17,297: 34.6 → 33.1 | 12,205: 34.7 → 34.1 |
| 40-50% | 8,064: 44.3 → 45.1 | 10,449: 44.4 → 40.3 | 8,239: 44.6 → 41.5 |
| 50-60% | 3,138: 54.1 → 51.1 | 3,164: 53.5 → 46.0 | 4,317: 54.3 → 47.7 |
| 60-70% | 916: 64.1 → 55.6 | 171: 61.7 → 54.4 | 1,784: 64.1 → 52.5 |
| 70-80% | 319: 74.1 → 69.6 | (none) | 531: 73.5 → 60.8 |
| 80-100% | 83: 83.4 → 83.1 | (none) | 80: 84.0 → 68.8 |

V is close to the diagonal everywhere. Its high buckets run a few points hot (60-70% came true 56% of
the time), and the UI band in §1.7 accounts for that. G's thin-tailed normal model under-predicts
small probabilities and over-predicts large ones.

**Touch +3% in 5 sessions, V, long data:** 20-30% → 29%, 30-40% → 37%, 40-50% → 46%, 50-60% → 56%,
60-70% → 64%, 70-80% → 72%, 80-90% (653 cases) → 78%. **Close >= 0 in 21, A (today's bootstrap):** 60-70%
(18,352 cases) → 55% observed, 70-80% (3,119) → 53%, 80-90% → 49%; on the fixtures 60-70% → 40%. The
bootstrap turns a stock's recent trend into false directional confidence. V puts every case in the
50-60% bucket, observed 55%: honest, and uninformative.

**Stability.** V beats K in every calendar year, 2016 to 2026 (BSS on touch +5% in 5 from +3.6% in 2017
to +12.6% in 2020). The 55 random non-NIFTY-100 names do as well (BSS +6.3%, mean predicted 33.8% vs 34.8%
observed). Scaling by ATR carries the pooled history across market caps.

**Overlap correction for B (the stock's own history).** Overlapping windows are not independent. Over 12
years on RELIANCE, TCS, HDFCBANK, TATASTEEL and IDEA, a moving-block bootstrap gives standard errors that
imply an effective sample of n/3.7 to n/4.6 windows for H = 5, n/12 to n/18 for H = 21 and n/25 to n/60 for
H = 63. **n_eff = n / H** is the slightly conservative rule (it gives larger intervals). With two years of
one stock's data a 3-month estimate rests on about **7** independent windows. That is why B and A fall
apart at long horizons, and why pooling is needed.

### 1.5 What state, SMC, volume and trend add (and do not add)

Hit rates **within** states, touch +5% in 5 sessions, long data (observed vs V's average prediction for
the same cases):

| state | n | observed | V predicted | observed − V |
| --- | --- | --- | --- | --- |
| all | 69,078 | 28.3% | 27.5% | +0.8 |
| SMC prototype: bullish CHoCH (swing or internal) in the last 10 bars | 15,146 | 27.5% | 26.5% | +0.9 |
| ... no recent bullish CHoCH | 53,932 | 28.5% | 27.7% | +0.8 |
| SMC prototype: sell-side liquidity sweep in the last 5 bars | 12,896 | 28.5% | 28.3% | +0.2 |
| SMC prototype: price in premium of the dealing range | 38,989 | 27.8% | 25.8% | +2.0 |
| SMC prototype: price in discount | 30,089 | 28.9% | 29.6% | −0.7 |
| EMA trend up (close > EMA50 > EMA200) | 31,702 | 27.8% | 25.6% | +2.2 |
| EMA trend down | 14,489 | 31.0% | 31.0% | 0.0 |
| within 1.5 ATR of the 52-week high | 10,726 | 27.8% | 24.7% | **+3.1** |

Read it this way:

- A recent **bullish CHoCH** or a **sell-side sweep** does not change the chance of a +5% week. The raw rates
  with and without are the same within a point. The same holds at 21 sessions (+10%: 32.7% with a CHoCH vs
  34.1% without).
- What looks like an SMC effect (premium zone +2.0) is a **trend / 52-week-high effect**: calm uptrending
  stocks near their highs have low ATR, so V predicts less, but they reach upside targets about 2-3 points
  more often than that. The C_trend cells capture exactly this (the small significant gains above).
- **Volume footprint and relative strength** (C_vol: up/down volume over 20 days, 63-day return vs NIFTY):
  no gain; every CI includes 0 or is worse.
- **Direction**: every state family makes close >= 0 forecasts slightly worse (positive deltas, mostly
  significant). Chart states describe the past; they did not forecast the sign of the next month.

Conclusion for the build: **the chart and SMC reading belong in the Technical pillar as description, with
the evidence stated; they do not move the probability**. The one exception worth considering is the trend
× 52-week-high correction (v1.1, §1.7), whose effect is up to about +3 points in uptrends near highs.

### 1.6 Base rates and the "80% for +5% in a week" question

**NIFTY 50, Nov 2024 - Nov 2026 (fixtures, all overlapping windows, median ATR 2.3%):**

| H | P(touch up) | P(touch down) | P(close >= 0) | 80% / 50% / 20% upside levels |
| --- | --- | --- | --- | --- |
| 1 | +1%: 43.3, +2%: 17.8, +3%: 7.7, +5%: 1.7 | −1%: 43.7, −2%: 16.6, −3%: 6.7 | 49.9% | +0.3 / +0.8 / +1.9 % |
| 5 | +2%: 50.7, +3%: 34.8, **+5%: 16.2**, +8%: 5.5, +10%: 2.5 | −2%: 51.2, −3%: 34.3, −5%: 14.2 | 50.4% | **+0.7 / +2.0 / +4.5 %** |
| 10 | +3%: 50.6, +5%: 30.1, +8%: 13.6, +10%: 8.0, +15%: 1.8 | −3%: 50.8, −5%: 27.6, −8%: 10.4 | 50.6% | +1.0 / +3.0 / +6.5 % |
| 21 | +5%: 46.8, +8%: 27.7, +10%: 18.7, +15%: 6.5, +20%: 2.2 | −5%: 45.9, −8%: 23.7, −10%: 15.0 | 51.5% | +1.6 / +4.6 / +9.7 % |
| 63 | +10%: 43.0, +15%: 24.0, +20%: 12.1, +30%: 3.6 | −10%: 37.1, −15%: 18.1, −20%: 8.0 | 53.7% | +3.3 / +8.5 / +16.3 % |

**NIFTY 100 (today's list, the 97 names with enough history), Apr 2014 - Nov 2026 (12 years incl. 2020, median ATR 3.0%):** touch +5% in 5 sessions
**25.5%**; +2% next session 27.7%; +10% in 21 sessions 30.5%; +15% in 63 sessions 42.1%; dip −5% in 5 sessions 21.0%;
close >= 0 after 5 / 21 / 63 sessions 52.8% / 55.9% / 59.6% (the last one inflated by survivorship). 80/50/20% upside
levels in 5 sessions: +1.0 / +2.7 / +5.8 %. The 55 other NIFTY 500 names: +5% in 5 sessions 35.3%, +10% in 21 sessions 41.2%.

**By volatility the rates transfer** across universes and years. Touch +5% in 5 sessions:

| ATR(14) % | NIFTY 50 2024-26 | NIFTY 100 2014-26 |
| --- | --- | --- |
| 1.25-1.75 | 5.2% | 9.0% |
| 1.75-2.50 | 13.1% | 15.3% |
| 2.50-3.50 | 24.1% | 25.4% |
| > 3.50 | 43.2% | 42.1% |

**How rare is an honest "80% for +5% in a week"?** Under V, P_touch(+5%, 5) = 80% needs k = 5/ATR% <= 0.38,
the 80% level of the pooled 5-session excursion in ATRs (Appendix A). That means an **ATR of at least about
13% a day**, which NIFTY 50 stocks essentially never have. 50% needs ATR of about 5.2%. In the 12-year walk-forward,
V said >= 80% in **83 of 69,078 stock-weeks (0.12%)** and those came true 83% of the time. A said >= 80% never,
G 80 times (true 69%). In the NIFTY 50 fixture year: **0 of 11,499**. Any page, tip or model that routinely shows "80%
chance of +5% this week" for large caps is overconfident by about four times: the honest figure for a typical NIFTY 50
stock is 13-25%. At the 23-Nov-2026 close, V gives RELIANCE (ATR 2.20%) 15.5%, BAJAJ-AUTO (2.26%) 16.5%, HDFCBANK
(2.41%) 18.5% and TCS (2.84%) 25.3% for +5% within one week. Their honest 80% levels are +0.8%, +0.9%, +0.9% and +1.1%.

**Upside-at-confidence is calibrated on average** (share of cases whose high reached the quoted level; should
equal c):

| H | data | V: c = 80% / 50% / 20% (mean level) | A | G |
| --- | --- | --- | --- | --- |
| 5 | long | 79.9% [78.8-80.9] / 51.1% / 21.1% (+1.24 / +3.10 / +6.29 %) | 78.9 / 48.9 / 19.6 | 80.8 / 50.0 / 22.6 |
| 21 | long | 80.4% / 51.6% / 22.0% (+2.70 / +7.10 / +13.98 %) | 77.6 / 46.8 / 18.9 | 82.2 / 54.1 / 25.7 |
| 5 | fixtures | 78.1% [74.7-81.0] / 48.0% / 19.7% (+0.80 / +2.26 / +4.63 %) | 78.8 / 50.5 / 21.9 | 75.5 / 45.0 / 19.8 |
| 21 | fixtures | 75.8% / 45.8% / 18.9% | 76.3 / 47.4 / 21.3 | 76.0 / 47.5 / 20.0 |

(Brackets: month-block 90% intervals. The fixture year was a falling-then-recovering market, so every method
ran a few points hot there.)

### 1.7 Recommendation: exactly what to build

**Method V** (v1):

1. ATR%(now) = `indicators.atr(h, l, c, 14)[-1] / c[-1]` on the last completed daily bar. Refuse with "not enough
   history" below 30 bars. Under 120 bars, warn "new listing: volatility may not be settled".
2. k = X / ATR%(now).
3. P_touch(X, H) = S_up,H(k), P_dip(X, H) = S_down,H(k) and P_close(X, H) = S_close,H(k), where S is the share
   of pooled reference windows whose ATR-scaled outcome is >= k. Upside at confidence c = ATR%(now) × Q_up,H(1 − c).
4. **The reference tables are pre-built offline** and shipped as a small JSON in `nsetrader/data/`: for each H
   and kind (up / down / close) a dense quantile grid of u. Lookup is a bisection. A build script regenerates them
   from `data.get_many(<NIFTY 500>, "1d", 4600, providers=["moneycontrol"])`: about 500 requests, about 5 minutes at
   nsetrader's rate limits. Refresh yearly. Appendix A has the 12-year tables computed today as reference values
   and test vectors.
5. Use windows that start after 200 bars of history (warm indicators). Drop bars on non-trading days, as the
   data layer already does.
6. **Survivorship mitigation:** build from the widest list available (the NIFTY 500, plus any former
   constituents still trading). Show the 3-month numbers with "probably optimistic: built from stocks that are
   still listed today".
7. **Corporate events.** If results or a board meeting fall inside the horizon (`data.corporate_events`), say
   so beside the probability. The past windows include result days in their natural proportion, but a known
   result date raises this window's variance. That is not modelled yet; it is a warning.
8. **Uncertainty band for the UI:** use the walk-forward reliability of V. Below 50% predicted, the observed
   rate was within about ±2 points; at 50-80% it was 3-9 points lower. Show "about P%" and, under it, "forecasts
   like this came true A-B% of the time (2016-2026)", taken from the stored reliability table for that target
   (Appendix B).
9. **Direction:** show P_close(0, H) from the table. It is always about 50-56%, shown as "about a coin flip".

**v1.1 (optional): trend × 52-week-high cells.** Store the same tables per cell (3 trends × 3 distance
bands) and shrink each toward the global table with 30 effective windows. Effect: up to about +3 points for
uptrending stocks near highs. Adopt it only if the shipped tables reproduce the walk-forward gain
(touch +5% in 5: ΔBrier −2.3 [−4.3, −0.0] ×10⁻⁴). **Do not** add SMC, RSI, volume or news cells to the
probability.

**What to retire for this tab:** the per-stock block bootstrap (A) as the source of the headline
probability. It stays right for the picker's question: target before stop, with the stop path-dependent.
For "how far can this stock go" it is beaten everywhere and overconfident on direction.

---

## 2. Fundamental scorecard

### 2.1 What NSE gives for sure (probed or read from fixtures today)

| data | source | frequency | fields used |
| --- | --- | --- | --- |
| P&L | integrated-filing XBRL (`trader-analyst`'s `facts.py`, fixtures `tests/fixtures/skills/trader-analyst/xbrl`) | quarterly | RevenueFromOperations, Income, FinanceCosts, DepreciationDepletionAndAmortisationExpense, OtherIncome, ExceptionalItemsBeforeTax, ProfitBeforeTax, net profit (owners of parent), diluted EPS; banks: InterestEarned, InterestExpended, OperatingProfitBeforeProvisionAndContingencies, ProvisionsOtherThanTaxAndContingencies |
| Balance sheet | same XBRL, instant context at the quarter end | **half-yearly** (Sep and Mar filings) | Equity, EquityAttributableToOwnersOfParent, BorrowingsCurrent, BorrowingsNoncurrent, CashAndCashEquivalents, Assets; banks: Capital, ReservesAndSurplus, Deposits, Advances, Borrowings |
| Cash flow | same XBRL, 6-month duration context | half-yearly | CashFlowsFromUsedInOperatingActivities, PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities |
| Bank asset quality | banking XBRL | quarterly | PercentageOfGrossNpa, PercentageOfNpa, CET1Ratio, ReturnOnAssets. HDFC Bank's **consolidated** filing carries **0** for all of them (not reported there); read the **standalone** filing for banks |
| Shares outstanding | PaidUpValueOfEquityShareCapital / FaceValueOfEquityShareCapital | quarterly | market cap = price × shares |
| Shareholding pattern | `GET /api/corporate-share-holdings-master?index=equities&symbol=TCS` (probed: 21 quarters, `pr_and_prgrp` 71.77, `public_val` 28.23, `xbrl` link) and the SHP XBRL (probed: archives, 1.3 MB) | quarterly | ShareholdingAsAPercentageOfTotalNumberOfShares per context: ShareholdingOfPromoterAndPromoterGroup_ContextI 0.7177, InstitutionsForeign_ContextI 0.0901 (FPI cat I 0.0824, cat II 0.0077), InstitutionsDomestic_ContextI 0.1357, MutualFundsOrUTI_ContextI 0.0565, InsuranceCompanies_ContextI 0.068, retail up to ₹2 lakh 0.0467 (TCS, 30-Sep-2026; values are fractions) |
| Pledge | `GET /api/corporate-pledgedata?index=equities&symbol=ADANIENT` (probed) | event / quarterly | percSharesPledged (pledged as % of promoter holding, 1.73), percPromoterHolding (71.97), percTotShares (0.57), shp (30-Sep-2026) |
| Sector valuation | `GET /api/allIndices` (probed, 139 indices) | daily | pe, pb, dy: NIFTY 50 20.65 / 3.11 / 1.35; NIFTY IT 19.36; NIFTY BANK 13.83 / 1.88; NIFTY AUTO 31.1; NIFTY FMCG 33.93; NIFTY PHARMA 45.51; NIFTY METAL 13.98 |

### 2.2 Rubric: companies outside finance (100 points)

| pillar | item | points | bands |
| --- | --- | --- | --- |
| Growth 30 | revenue YoY (latest quarter vs the same quarter a year earlier) | 8 | >= 20% 8, 10-20 6, 5-10 4, 0-5 2, < 0 0 |
| | net profit YoY | 8 | >= 25% 8, 12-25 6, 5-12 4, 0-5 2, < 0 or a loss 0 |
| | TTM revenue vs the previous TTM | 7 | >= 15% 7, 8-15 5, 3-8 3, 0-3 1, < 0 0 |
| | consistency: quarters of the last 4 with positive profit YoY | 7 | 4: 7, 3: 5, 2: 3, 1: 1, 0: 0 |
| Profitability 20 | EBITDA margin (ex other income) vs its own last-8-quarter median | 6 | >= +1 pt 6, ±1 4, −1 to −3 2, worse 0 (self-relative, so sector-neutral) |
| | net margin vs a year earlier | 4 | up >= 1 pt 4, ±1 2, down 0 |
| | ROE = TTM net profit / equity (latest half-year balance sheet) | 10 | >= 20% 10, 15-20 8, 10-15 5, 5-10 2, < 5 0 |
| Earnings quality 15 | operating cash flow / net profit (half-year) | 8 | >= 1.0 8, 0.8-1.0 6, 0.5-0.8 3, < 0.5 0 |
| | one-offs: exceptional items < 5% of PBT and other income < 25% of PBT | 4 | both 4, one 2, neither 0 |
| | net profit not above PBT (no tax-credit, associate or discontinued boost) | 3 | yes 3, no 0 |
| Balance sheet 15 | net debt / equity | 10 | net cash 10, < 0.3 8, 0.3-0.7 5, 0.7-1.5 2, > 1.5 0 |
| | interest cover = (PBT + finance costs) / finance costs | 5 | >= 8 5, 4-8 3, 2-4 1, < 2 0 |
| Valuation 10 | P/E (price / TTM diluted EPS) vs its sector index P/E | 10 | <= 0.8 × 10, 0.8-1.2 × 6, > 1.2 × 2, loss-making 0. When 3+ years of EPS history exist, add own-history P/E percentile (bottom third 10, middle 6, top 2) and average the two |
| Ownership 10 | promoter holding change QoQ | 3 | up 3, ±0.25 pt 2, down > 1 pt 0 |
| | pledged % of promoter holding | 4 | 0: 4, < 5%: 3, 5-20%: 1, > 20%: 0 (rising pledge −1 more, floor 0) |
| | FPI + DII (incl. MF, insurance) change QoQ | 3 | up >= 0.5 pt 3, ±0.5 2, down >= 0.5 pt 0 |

**Score = earned / available × 100**, shown with **coverage = available / 100 points**. Below 50 points of
coverage, show "not enough filed data for a fundamental score" and leave the pillar out of the verdict. Never
impute a missing item. Every item carries a plain sentence with the numbers, for example "Revenue +11.2% on the same quarter a
year earlier", "half-year operating cash flow ₹25,801 crore = 0.95 × net profit", "P/E 17.2 (₹2,460 / TTM EPS
₹142.64) vs NIFTY IT P/E 19.4 (0.89 ×)".

### 2.3 Sector rules

| kind | how to recognise it | what changes |
| --- | --- | --- |
| **Banks** | banking XBRL (`InterestEarned` present, no `RevenueFromOperations`; `facts.py` sets `bank`) | Growth on total income, NII (interest earned − expended) and net profit, plus advances and deposits YoY (half-yearly). Profitability: ROA (TTM PAT / assets; >= 1.5% top, 1-1.5 good, 0.5-1 weak, < 0.5 poor) and ROE (bands as above minus 3 points). **Asset quality replaces earnings quality and leverage:** gross NPA % (<= 1.5 8, 1.5-3 5, 3-5 2, > 5 0), net NPA %, credit cost = provisions / PPOP, CET1 (>= 13% top, 11-13 ok, < 11 weak), all from the **standalone** filing. No cash-flow or debt/equity items. Valuation: P/B vs NIFTY BANK P/B (P/E second) |
| **NBFCs / housing finance** | Ind AS XBRL, industry "Financial Services" and interest income >= 50% of revenue (or name with Finance / Financial / Capital / Credit / Housing / Fincorp) | Borrowing is the raw material: score leverage against NBFC norms (D/E <= 4: full, 4-7: half, > 7: 0) and **do not** score operating cash flow / profit, which is negative for a growing lender. Stage-3 / GNPA is often only in the results PDF, so mark it missing unless found |
| **Insurers** | name / industry "Insurance" | premium and PAT growth, ROE, ownership. VNB margin, solvency and combined ratio are not in the XBRL, so coverage is low; say so |
| **Companies that consolidate a lender** (M&M with Mahindra Finance, Bajaj Auto with its captive finance arm, Tata Motors, ...) | consolidated borrowings far above standalone, or a finance subsidiary named in the filing | score **leverage and cash-flow quality on the standalone filing** and say why. Worked example below: consolidated, M&M shows net debt / equity 1.44 and operating cash flow −0.07 × profit. That is the lending arm, not the auto business |
| **Bonus / split in the window** | `facts.py` `share_change` (> 15% share-count jump) | do not compare EPS across it; build TTM EPS as TTM net profit / current shares |

### 2.4 Worked examples (fixtures: filings to 30-Sep-2026, close of 23-Nov-2026)

| | TCS.NS | M&M.NS | BAJAJ-AUTO.NS | HDFCBANK.NS (bank rubric) |
| --- | --- | --- | --- | --- |
| Growth | 6+6+5+5 = 22/30 (rev +11.2%, profit +15.0%, TTM +9.9%, 3 of 4) | 8+6+7+7 = 28 (rev +24.8%, profit +24.9%, TTM +26.8%) | 8+8+7+7 = 30 (rev +59.7%, profit +61.9%, TTM +47.9%) | 4+4+3+7 = 18 (total income +9.1%, profit +5.6%) |
| Profitability | 4+2+10 = 16/20 (EBITDA 25.7% vs median 26.6%; ROE 43.4%) | 4+2+8 = 14 (ROE 19.8%) | 2+2+10 = 14 (EBITDA 19.5% vs 21.3%; ROE 35.7%) | 4+2+5 = 11 (PPOP margin 25.4%; ROE 13.3%) |
| Quality | 6+4+3 = 13/15 (CFO 0.95 × profit) | 0+4+3 = 7 (CFO −0.07 ×: the lending arm, see §2.3) | 3+4+3 = 10 (CFO 0.59 ×) | GNPA missing (consolidated filing reports 0); one-offs 7/7 |
| Balance sheet | 10+5 = 15/15 (net cash; cover 75 ×) | 2+1 = 3 (net debt / equity 1.44; cover 3.6 ×; consolidated) | 5+5 = 10 (net debt / equity 0.64; cover 10.7 ×) | n/a for banks |
| Valuation | 6/10 (P/E 17.2 vs NIFTY IT 19.4) | 10 (P/E 20.2 vs NIFTY AUTO 31.1) | 10 (P/E 22.7 vs 31.1) | missing (bonus: TTM EPS needs the share-count rule) |
| Ownership | missing (not fetched for fixtures) | missing | missing | missing |
| **Score (coverage)** | **80 (90 of 100)** | **69 (90)**; standalone leverage/CFO would lift it | **82 (90)** | **63 (57 of 85)** |

These scores rank sensibly, and they exposed the two sector rules above (finance subsidiaries, bank ratios
read from the standalone filing). They are descriptions of filed numbers, **not** predictions. No historical
fundamentals archive exists here to test whether the score forecasts returns. §5.3 explains why it does not
touch the probabilities.

---

## 3. News analysis

### 3.1 Sources (from `trader-news`)

Google News RSS, India edition (`"<Company Name>" NSE when:<d>d`, `hl=en-IN&gl=IN&ceid=IN:en`; works from this
network; 22 queries fetched today without a 429), and NSE corporate announcements
(`/api/corporate-announcements`, cookie session). Yahoo RSS answers 429 here. Headlines are **leads, not
facts**: the UI links every item and never paraphrases a story nobody opened. NSE filings win over headlines.

### 3.2 Scoring one headline (stdlib, explainable)

Rules, in order (reference implementation: `/tmp/sa/newsent.py`; every hit is returned with its phrase,
weight and reason, so the UI can show "why"):

1. **Mask the company's own name** ("HD Fire Protect" is not a fire; "Bajaj Finance" is not "finance").
2. **Drop concessive clauses**: "X despite Y" keeps X; "Despite Y, X" keeps X ("Vedanta Iron tumbles 5%
   despite Q2 loss reduction" is negative; "IREDA shares jump 7% despite 20% fall in one year" positive).
3. **Phrases first** (longest match, a span is used once), then single terms. Results lines: profit / EBITDA /
   margin up or down ±2 outweighs revenue ±1, so "Net profit declines 55%, revenue rises 75%" nets negative. "Loss
   narrows" +1.5; "loss widens", "deeper into red" −2; "record profit" +2; beat / miss ±2; guidance raised / cut ±2;
   margin pressure −1.
4. **Negation**: "not", "no", "fails to", "yet to", "without", "denies", "unlikely to" within the 3 tokens before
   a term flip its sign and halve it.
5. **Stock-reaction phrases** ("shares fall", "stock rises", "closes 8.68% lower") weigh ±1.5 to 2 in any clause.
   **Context moves** ("down 19% YTD", "fell 20% in one year", "up 140% from IPO price") weigh 0: old news.
6. **Clause weight**: the lead clause counts 1.0; clauses after ";", " | " or " - " count 0.6. A colon does not
   split ("Q2 results: Net profit declines 55%" is one statement).
7. **Hedges** ("may", "could", "reportedly", "likely", "eyes", "plans to", "considers", "in talks", "set to",
   "speculation") halve the score and mark it **unconfirmed**. **One-offs** ("one-time", "exceptional", "impairment",
   "write-off") halve a results-driven negative. **Questions** ("Why is ... rising?") halve a weak score.
8. **Broker calls**: when the extractor (§4.1) finds a rating in the headline, add ±2 unless the phrase list
   already scored it.
9. Label: P if the score is >= +1, N if <= −1, else U. Clip each item to [−4, +4].

### 3.3 Lexicon (India-specific core; weights)

| group | positive | negative |
| --- | --- | --- |
| results | profit/PAT/EBITDA jumps, surges, rises, beats (+2); revenue up (+1); loss narrows (+1.5); turnaround, turns profitable (+2); record quarter (+2); raises guidance (+2) | profit falls, plunges, misses (−2); revenue down (−1); loss widens, net loss, deeper into red (−2); cuts guidance (−2); margin pressure (−1) |
| orders / business | bags / wins / secures / receives ... order, contract, mandate; order win, order inflow; letter of award / intent, LoA, LoI (+2); order backlog grows (+1); MoU, pact, strategic partnership (+1); resumes operations (+1); USFDA / DCGI / CDSCO / RBI / SEBI / CCI nod, approval, clearance (+2); exchange or shareholder approval (0: procedural) | warning letter, import alert, Form 483, OAI, halt production (−2); partner pulls out (−1); delay (−1) |
| regulatory / legal | rating reaffirmed (0) | show-cause, SEBI notice/order/ban/probe, penalty, fine, GST demand, tax demand, income-tax raid, business disincentive (−2); fraud, default, insolvency, NCLT, forensic audit, auditor resigns (−2.5); CEO / CFO / MD / auditor resigns or quits (−1.5) |
| credit rating | upgrade, rating raised (+2) | downgrade, outlook negative (−2) |
| ownership / capital | promoter buys / raises stake (+2); pledge released / revoked (+1.5); insider buys (+1); buyback (+1.5); bonus, split (+1); dividend (+0.5); FII / MF / LIC raise stake (+1.5); holding crosses 5% (+1.5); index / MSCI inflows (+1) | promoter sells, OFS (−1.5); pledge, encumbrance (−1.5); stake sold (−1); FII / MF cut stake (−1.5) |
| capital raise | QIP, rights issue, preferential, warrants, fund-raise: **0** (dilution vs growth capital; the stated price reaction decides) | |
| analysts | target raised, initiate / maintain buy, upgrade, "N% upside", undervalued (+1.5 to +2) | target cut, sell / underperform / underweight / reduce, downgrade, "N% downside", overvalued (−1.5 to −2) |
| price facts | 52-week / all-time / multi-month high, upper circuit, "jumps 11%", winning streak (+1.5 to +2) | 52-week low, lower circuit, "falls 8.5%", losing streak, market-cap erosion (−1.5 to −2) |
| single terms | rally, surge, soar, jump (1.5); gain, rise, advance, rebound, recover, strong, leader, record, beat, upside, outperform (0.5-1.5) | plunge, crash, tumble, slump (−2); fall, drop, decline, slip, weak, concern, worried, headwinds, erosion, probe, lawsuit, recall (−0.5 to −1.5) |

### 3.4 Event tags and NSE filings

Tags reuse `trader-news`' `KEYWORDS` (results, dividend, board meeting, order win, deal, regulatory,
block/bulk deal, rating, analyst, legal, people, capital, risk, halt, macro). **NSE filings are scored by
category first, not by the lexicon.** The worked example below shows why: M&M's "Copy of Newspaper
Publication regarding Notice of Loss of Share Certificate(s)" scored −1 on the word "loss" until filings
were routed by category.

| NSE `desc` | treatment |
| --- | --- |
| Copy of Newspaper Publication; Updates (ESOP trust transfers, RTA address, IEPF); General Updates (address, schedule); Analysts/Institutional Investor Meet (schedule, participation, transcript links); Trading Window; Loss of share certificate | **procedural, weight 0** (listed, not scored) |
| Outcome of Board Meeting / Financial Results / Press Release on results | event "results": **sentiment from the filed numbers** (§2: revenue and profit YoY), not from the letter's wording |
| Award of Order / Receipt of Order / Bagging | lexicon on the text (usually +2), value vs TTM revenue shown |
| Credit Rating | upgrade +2 / downgrade −2 / reaffirmed 0, from the text |
| Acquisition / Amalgamation / Scheme of Arrangement | "deal", 0 unless the text states a value judgement |
| Change in Management / Cessation / Resignation | CEO / CFO / MD / auditor −1.5; independent directors and senior-management changes 0 |
| Clarification / Spurt in Volume / Price Movement | tag "halt / exchange query", 0, flagged as **important** |
| Insolvency / Default / Fraud | −2.5, important |
| Dividend / Buyback / Bonus / Split | +0.5 / +1.5 / +1 / +1 |

### 3.5 Same story, many outlets

Cluster **per company within 48 hours**: greedy single-link on content-word sets (stopwords, numbers kept,
company words masked), similarity max(Jaccard, 0.75 × overlap / smaller set) >= 0.42 (`/tmp/sa/dedup.py`). On the
273-headline sample, 22 Tata Steel / APL Apollo headlines became 8 clusters (one of 15: "to acquire 26.38%",
"₹28,000 crore deal", "Shares fall"...). The other 7 were distinct follow-ups (market-cap erosion, debt plan,
ArcelorMittal race). Without the per-company / 48-hour limit, template headlines from different days or
companies merge ("India shares higher/lower at close", "<X> Price Target 2026: Consensus"), so the limit is
required. A cluster scores the **median** of its members. Its weight grows with breadth: 1 + 0.25 log2(outlets),
capped at 1.5.

### 3.6 From items to a 0-100 news pillar

- weight per cluster w = recency × source × breadth × (0.3 if every member only narrates the price move, which
  the technical pillar already sees)
- recency = 0.5^(age / half-life). Half-life by horizon: 1 week 72 h, 2 weeks 5 days, 1 month 10 days,
  3 months 21 days. Window = 4 half-lives.
- source = 1.0 for NSE filings and established outlets; 0.5 for aggregators / SEO pages (Kalkine, Univest,
  Simply Wall St, MarketsMOJO, scanx, TradingView). Quote / chart / option-chain / "Share Price Prediction for
  Monday" pages are dropped, as `trader-news` already does.
- S = Σ w·s / (Σ w + 2). The +2 shrinks thin news to 0. **News pillar = 50 + 12.5 × S** (S ∈ [−4, 4]),
  with "N stories in the last D days" as coverage.

Worked example on the fixtures (as of 24-Nov 10:00 IST, half-life 72 h): RELIANCE 16 items → 11 clusters
→ S +0.46 → **56**. Main drivers: "Promoters buy 4.26 lakh shares" (+3.1, two outlets), "JPMorgan ₹1,675, 23%
upside" (+1.5), against "seems overvalued after biogas bet" (−1.5). TCS 11 → 8 → **55**. M&M **48 → 50** once
procedural filings are zeroed. BAJAJ-AUTO 3 procedural items → **50** (no news).

### 3.7 Validation on real headlines (hand-labelled)

**Set.** The 4 `trader-news` fixture feeds (83 headlines) plus 22 live Google News queries fetched today (15
companies across sectors, plus 7 thematic queries such as "target price", "block deal", "promoter stake sale OR
pledge", "bags order"): 1,361 raw → 80 quote pages dropped → 1,221 unique. A seeded sample of 273 (all 53 unique
fixture headlines + 220 live) was **labelled by hand before the scorer was run**: P 84, N 31, U 101, and X 57
(not single-company news: market wraps, holidays, multi-stock lists, non-NSE companies, all excluded). Written
labelling rules: a deal with no stated price reaction is U; a "price target" explainer without a rating is U;
a stated price move decides.

**Protocol.** Version 1 was written from domain knowledge. Then **one** tuning round used only the dev split
(fixture + live ids < 163). The test split (live ids 163-272) was scored before and after.

| | dev (n = 132) | **test (n = 84)** |
| --- | --- | --- |
| majority-class baseline (all U) | 48.5% | 44.0% |
| v1 accuracy | 81.1% | 75.0% |
| v1 precision of P/N calls / recall of true P/N | 92.0% / 67.6% | 96.4% / 57.4% |
| **after one dev-only round** (company masking, profit > revenue, stock-reaction phrases, context moves, MoU / resumes / crosses-a-high, colon no longer splits, broker-call hook) | 93.9% | **83.3%** |
| precision of P/N calls / recall of true P/N | 98.4% / 89.7% | **94.6% / 74.5%** |
| opposite-sign errors (P called N or N called P) | 0 | 0 |

Test confusion (rows truth, columns predicted, P / U / N): P 24 / 8 / 0; U 1 / 35 / 1; N 0 / 4 / 11. The
scorer is **conservative**: its misses are signed stories called neutral, not reversals. Known failure modes
left in on purpose, to keep the test honest:

- question headlines ("Why IREDA share price is rising");
- sales milestones without a growth word ("Victoris sales cross 1.5 lakh units");
- "despite" removing a trailing positive ("keeps rising despite a drop in profit, what's behind the rally");
- comparative multi-entity headlines ("Why Ambit prefers Pine Labs over Paytm": entity-level sentiment is out
  of scope, so these are labelled X).

Also: headline tone is not the market's verdict. The Tata Steel deal headlines read positive or neutral while
the stock fell 6-8%. That is one more reason news does not move the probabilities.

---

## 4. Big-money signals

### 4.1 Brokerage calls from headlines

**Extractor** (`/tmp/sa/brokers.py`):

- **60 houses.** Global houses active in India: Morgan Stanley, Goldman Sachs, JPMorgan, Jefferies, CLSA,
  Citi, Nomura, Macquarie, UBS, HSBC, BofA, Bernstein, Barclays, Deutsche, Investec, Daiwa, Mizuho, BNP
  Paribas, Cantor Fitzgerald. Indian houses: Kotak Institutional Equities, Motilal Oswal, ICICI Securities,
  HDFC Securities, Axis, IIFL, JM Financial, Nuvama / Edelweiss, Ambit, Emkay, Elara, Anand Rathi, Prabhudas
  Lilladher, Sharekhan / Mirae, Geojit, Centrum, Dolat, Equirus, Antique, Systematix, PhillipCapital, SBI
  Securities, Yes Securities, Choice, InCred, Nirmal Bang, BOB Capital, Religare, Ventura, LKP, Arihant,
  Monarch Networth, Spark, Asit C Mehta, B&K, Share India, SMC Global, Swastika, Mehta Equities, Bonanza.
  "Kotak" alone counts only before "raises / cuts / sees / maintains / target".
- **Rating map**: buy / strong buy / accumulate / add / outperform / overweight / positive → **buy**;
  hold / neutral / equal-weight / market-perform / sector-perform / in-line → **hold**; sell / reduce /
  underperform / underweight / negative → **sell**. Actions: target raised / cut, upgrade / downgrade,
  initiate.
- **Targets in rupees**: "target (price) (of / at / to / raised to / cut to) ₹ / Rs / Rs. / INR N", "₹N target",
  "TP / Tgt N", "<Broker> Rs N", "Buy, Rs N"; Indian digit grouping (1,23,456) parsed.
- **Not a rating**: purchases ("Fidelity, Morgan Stanley buy"; "promoters buy"; "to buy a stake"),
  "sell-off", question forms ("Should you buy?", "buy, sell or hold?"), "earnings upgrades".
- **Attribution**: each rating / target / upside goes to the nearest broker **in the same clause** (split on
  ";", "|", "but"). Brokers listed together share a verb ("Morgan Stanley, Goldman Sachs cut target prices").
  Unnamed sources ("brokerages", "analysts", "the Street") form a separate bucket.
- **Sanity checks**: drop a target outside 0.5-2.0 × the last price (wrong stock or typo, with the reason
  shown). Implied upside = target / last − 1. Weight 0.25 for multi-stock list headlines ("8 'Buy'
  recommendations"), rating sites (MarketsMOJO), TV "Stock of the day" tips with SL / Tgt; weight 0.5 for unnamed
  brokerages.

**Check on 1,295 unique headlines** (fixtures + today's 22 feeds): 107 rows extracted. 7 concern non-NSE
companies (Meta, Nvidia, Anthropic...), which production drops because the company must match. Of the
remaining **100, 96 are fully right** on broker, direction, target and upside. The 4 errors:

- a ₹390-430 range read as 390;
- "brokerages see 33% upside" credited to Citi;
- Bernstein's "84% upside in one stock" (Swiggy vs Zomato, ambiguous entity);
- "CLSA backs ..." read as an implied buy.

**Recall**: 6 genuine calls on NSE stocks missed (about 94%), each a one-line fix:

- "N% **more** upside" (2 cases);
- "Target price **set at** Rs";
- "brokerages maintain bullish **outlook**";
- "draws **four** downgrades" (number as a word);
- a no-broker "Target Rs 933: 37% Upside View".

**Consensus** (per company, last 90 days, one call per broker: its latest):

- recency weight 0.5^(age / 45 days) × source weight; rating value buy +1, hold 0, sell −1;
- upgrade or initiate-buy +0.5 and downgrade −0.5 on the event date; target raised +0.25, cut −0.25;
- show counts (Buy 7 · Hold 2 · Sell 1), the **median target** and its implied upside (only with >= 2 targets),
  the latest 3 calls with dates and links, and "n brokers in the last 90 days";
- consensus A = weighted mean in [−1, +1]. Headlines catch only the calls that make the news; the UI says so.

### 4.2 Bulk and block deals

`GET /api/snapshot-capital-market-largedeal` (probed, as on 23-Nov-2026): `BULK_DEALS_DATA` (89 rows), `BLOCK_DEALS_DATA`
(5), `SHORT_DEALS_DATA` (93). Each row has symbol, clientName, buySell, qty, watp (average price) and date, for example
"LENSKART, GOLDMAN SACHS INVESTMENTS MAURITIUS I LIMITED, BUY 6,176,351 @ 725". It is a **daily snapshot**: the
history endpoints (`/api/historical/bulk-deals`, `/block-deals`) returned an HTML page today, so the app must keep its
own daily log (one request a day, after 18:00 IST) to build a 30-day history.

Interpretation, per deal in the last 30 days:

- sign: buy +1 / sell −1;
- size factor: min(3, qty / 20-day average daily volume), from the bars already loaded;
- client weight: 1.0 for FPIs, mutual funds, insurers, pension or sovereign funds and promoter entities
  (a promoter sale −1.0); 0.1 for proprietary / market-making desks (names with "Trading", "Securities Pvt",
  or a maintained list such as Microcurves, Graviton, QE Securities, HRTI, Junomoneta, Tower Research,
  Citadel Securities). A desk buying and selling the same day nets to about 0;
- B = tanh(Σ / 2).

Text: "3 bulk deals in 30 days: Goldman Sachs bought 61.8 lakh shares (1.9 × average daily volume) at ₹725".

### 4.3 Promoter and insider trades (SEBI PIT) and takeovers (SAST)

`GET /api/corporates-pit?index=equities&symbol=RELIANCE` (probed: 20 rows) gives acqName, personCategory (Promoter,
Promoter Group, Director, KMP, Immediate relative, Other), secAcq, secVal, tdpTransactionType (Buy, Sell, Pledge Revoke,
...), acqMode (Market Purchase, Market Sale, Off Market, Revokation of Pledge, ESOP...), befAcqSharesPer /
afterAcqSharesPer, acqfromDt and intimDt. With `from_date` / `to_date` it returned 0 rows today; without them, the
latest 20. `GET /api/corporate-sast-reg29?index=equities&symbol=RELIANCE` (probed: 20 rows) gives Reg 29 acquisitions
and sales (acquirerName, acqSaleType, noOfShareSale / Acq, totAftShare...).

Score C, last 90 days:

- only **market** purchases and sales by Promoter / Promoter Group / Director / KMP count. ESOP, gifts,
  inter-se transfers and off-market moves between relatives count 0;
- pledge creation −, pledge revocation +;
- size as % of the person's holding and in rupees;
- C = tanh(Σ sign × min(1, value / ₹10 crore) / 2);
- immediate relatives and small values get half weight.

### 4.4 Shareholding trend

From the SHP XBRL (§2.1): promoter, FPI (cat I + II), MF, insurance and total DII, this quarter vs the last,
and vs 4 quarters ago (pp changes), plus the pledge API. D = 0.4·sign(Δpromoter) + 0.3·clip(Δ(FPI + DII)/1 pp)
+ 0.3·clip(ΔMF/0.5 pp), in [−1, 1]. A pledge above 20% of promoter holding gives −0.5. Text: "Mutual funds raised
their stake from 5.1% to 5.65% in the September quarter; FPIs cut from 9.4% to 9.0%".

### 4.5 Big-money pillar

**50 + 50 × (0.35·A + 0.15·B + 0.25·C + 0.25·D)**, over the available components with the weights
renormalised, plus a coverage line ("3 of 4 sources"). Evidence: the only part testable on price history,
volume accumulation, added no probability skill (C_vol in §1.5). No archive exists for the other three. The
pillar is a report of what institutions did, not a forecast.

---

## 5. Verdict

### 5.1 Pillars and weights by horizon

| pillar (0-100, 50 = neutral) | 1 week | 2 weeks | 1 month | 3 months |
| --- | --- | --- | --- | --- |
| Technical (trend, momentum, relative strength, SMC structure, volume) | 0.55 | 0.50 | 0.40 | 0.25 |
| News | 0.20 | 0.20 | 0.15 | 0.10 |
| Big money | 0.15 | 0.15 | 0.20 | 0.25 |
| Fundamentals | 0.10 | 0.15 | 0.25 | 0.40 |

The weights are a stated **design choice** reflecting what each kind of information is about (prices move on
flows and news short term, on earnings over quarters). They are **not fitted**: there is no outcome data to fit
them on (§5.3).

**Technical pillar** (descriptive), 100 points:

- trend 30: close vs EMA20 / 50 / 200 alignment;
- momentum 20: RSI 50-70 best; > 75 "stretched"; < 30 "oversold", neutral; MACD histogram sign;
- relative strength 15: 63-day return vs NIFTY 50;
- SMC structure 25, from the SMC module: daily swing and internal trend, last BOS / CHoCH and age,
  premium / discount in a bull or bear range, recent sweep, combined multi-timeframe bias;
- volume 10: 20-day up/down volume.

Each part gives a sentence, for example "Uptrend: close ₹2,460 above EMA20 > EMA50 > EMA200", "Bullish internal
CHoCH 4 sessions ago; price in the discount half of the bullish range".

### 5.2 Overall label and agreement

- overall = Σ w·pillar / Σ w over pillars with coverage (fundamentals need >= 50 points of coverage; news needs
  >= 2 clusters; big money >= 1 source). Bullish >= 60, Bearish <= 40, else Neutral (55-60 / 40-45 read "leaning").
- **agreement** (0-100, shown as "conviction" only with the explanation) = |overall − 50| × 2 × (share of pillar
  weight that points the same way as the overall, with neutral pillars counted half) × (weight with data / total
  weight). Low < 35, Medium 35-65, High > 65.
- When a pillar disagrees strongly (for example Technical 75 and Fundamentals 30), name the conflict in one
  sentence: "The chart is strong but the last results were weak."

### 5.3 The probabilities stay price-only (and how that could change)

| candidate adjustment | tested? | result |
| --- | --- | --- |
| trend, RSI, 52-week distance, volatility regime | yes, 12 years | trend cells: about 0.1% of Brier; with RSI and volatility regime up to 0.5% at 3 months; each significant on 2 of 11 targets, worse than V with a short pool; optional v1.1 trend cells only |
| SMC (placeholder and the parallel prototype's states) | yes, 12 years + fixtures | no gain on touch targets; worse on direction |
| volume accumulation, relative strength ("big money footprint") | yes | no gain |
| news score, fundamentals score, analyst consensus, deals, insider, shareholding | **no archive, untestable** | not used |

So the probability panel is V (Appendix A). The pillars sit beside it and **never change a probability**.

To make the test possible:

1. Log a nightly batch for the NIFTY 100 (not only user queries, which are self-selected) to
   `.cache/analysis_log.jsonl`: date, symbol, ATR%, V probabilities for the grid, each pillar score with its
   components, the news cluster count and the consensus.
2. After 12 months (about 25,000 stock-days), re-run this note's walk-forward. For each pillar, fit a logit shift
   (logit p' = logit p_V + β·(pillar − 50)/50) on past months only.
3. Adopt a pillar only if the paired month-block 90% CI of ΔBrier vs V excludes 0 on the touch targets and it
   does not worsen calibration.

### 5.4 UI wording (exact strings)

- Section title: **"How far could it go? (from history, not a forecast)"**
- Headline sentence: **"Stocks moving like {NAME} does now (about {ATR}% a day) traded at least +{X}% higher
  within {H_LABEL} in {P}% of {N_CASES} past cases."** Example, TCS at the 23-Nov-2026 close (ATR 2.84%, k = 1.76): "Stocks moving like Tata Consultancy
  Services does now (about 2.8% a day) traded at least +5% higher within 1 week in 25% of 383,000 past cases."
- Under it: **"Forecasts like this came true {A}-{B}% of the time (2016-2026, 152 NSE stocks)."**
- The confidence row: **"4 in 5 similar cases reached at least +{X80}% · 1 in 2 reached +{X50}% · 1 in 5
  reached +{X20}% · and 1 in 2 dipped at least −{D50}% along the way."**
- Direction: **"Ending {H_LABEL} higher: about {C}%, close to a coin flip. None of the methods we tested could
  call the direction better than that."**
- When the user's target is a stretch (P < 20%): **"+{X}% in {H_LABEL} is a stretch for this stock: it happened
  in about {P}% of similar cases. About +{X50}% is a 50/50 move."**
- When the user asks about a high-confidence big move: **"An 80% chance of +5% in one week has appeared in only
  about 1 in 1,000 past stock-weeks, all in crash-level volatility. Be wary of anyone promising it."**
- Pillars box footnote: **"These four readings describe the stock. They do not change the chances above: we found
  no evidence that they add to them."**
- Verdict: **"Overall: {Bullish / Neutral / Bearish} · agreement {Low / Medium / High} ({S}/100)"** with the
  tooltip **"Agreement measures how strongly and consistently the four readings point the same way. It is not a
  probability and has not been shown to predict returns."**
- Rounding: whole percent with "about"; below 3% show "under 3%"; above 97% show "over 97%". Never show decimals of a
  probability.
- Always present: **"Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed and
  unofficial. Results, news or a market fall can do what history never did."**

---

## 6. Limitations

- **Survivorship**: current index members only, so upside rates are flattered, mostly at 3 months.
- **Corporate actions**: the bars are split / bonus adjusted but not dividend adjusted. Ex-dividend gaps count
  as small down moves.
- **Market regime**: year-level base rates swing widely (touch +5% in 5: 20.7% in 2025, 43.5% in 2020). V tracks
  them through the stock's current ATR, but a market-wide shock is outside any history.
- **News validation** is 216 headlines labelled by one person, with a single dev/test split from one month of
  news. The live feeds will drift, so re-label a fresh sample of 100 every quarter.
- **Brokerage calls** come only from headlines that report them (no paid consensus feed).
- **Bulk-deal history** needs the app's own daily log.
- **Moneycontrol and NSE endpoints** are unofficial and can change. NSE's `www.nseindia.com/api/*` now redirects
  to `www.nseindia.in`, and `/api/quote-equity` is 403. Every number is delayed.

---

## 7. Reproduction (scratch code, `/tmp/sa/`, not in the repo)

| script | what it does |
| --- | --- |
| `fetch_long.py` | 160 × daily bars (4,600 days) + NIFTY 50 via `nsetrader.data.get_many(..., providers=["moneycontrol"])`, `NSETRADER_CACHE=/tmp/sa/cache`, written with `data.write_fixture` |
| `feat.py` | causal features (ATR, EMAs, RSI, 52-week high, volatility regime, 3/3 and 5/5 pivots, placeholder SMC, up/down volume, RS) and forward outcomes for H in 1, 5, 10, 21, 63 |
| `smc_feat.py` | per-bar SMC state from `docs/research/smc_prototype.py` (`Engine.step`): swing / internal trend, zone, sell-side sweep (5), bullish CHoCH (10) |
| `study.py <dir> <out> <start> <step>` | walk-forward predictions for K, A, B, G, V, VO, C_*, S_*; quantile coverage. Fixtures: `2025-12-01 1` (75 s); long: `2016-06-01 5` (571 s; `SKIP_BOOT=1` 196 s) |
| `evaluate.py <res> <step> [--refit 13 --maxtrain 12000]` | Brier, log loss, BSS, ECE, reliability, month-block CIs, blends, walk-forward Platt and stacking |
| `paired.py`, `coverage.py`, `rare.py`, `slices.py`, `smc_cells.py`, `neff.py`, `baserates.py`, `utables.py` | the tables in §1 |
| `fund.py` | §2.4 scorecards from `facts.py --offline tests/fixtures/skills/trader-analyst --json` + XBRL + fixture closes |
| `headlines.py`, `labels.py`, `newsent.py`, `eval_news.py`, `dedup.py`, `news_pillar.py` | §3 |
| `brokers.py`, `run_brokers.py`, `broker_recall.py` | §4.1 |
| `probe_nse.py`, `probe_nse2.py`, `probe_idx.py` | the NSE probes (one request each, NSE cookie session, `cacert.pem` verification) |

A builder who wants these as code should port `newsent.py` and `brokers.py` nearly as they are (stdlib). They
should rebuild Appendix A's tables with the procedure in §1.7, and add a unit test that reproduces these vectors
within ±0.5 points.

---

## Appendix A. Reference excursion tables (V), 152 NSE stocks, daily bars 2015-02 .. 2026-11

Unit: k = move / ATR(14)% at the start (ATR as a fraction of the close). Windows start after 200 bars of
history; n = 375k-384k overlapping windows per H. Entries: share of windows in which the **high** reached
+k ATR (up), the **low** reached −k ATR (down), or the **close after H** ended >= +k ATR (close).

| H | kind | k = 0.25 | 0.5 | 0.75 | 1 | 1.5 | 2 | 2.5 | 3 | 4 | 5 | 6 | 8 | 10 | k at 80% | 50% | 20% |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | up | 71.0 | 42.1 | 24.0 | 13.7 | 4.9 | 2.0 | 1.0 | 0.5 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 | 0.17 | 0.42 | 0.83 |
| 1 | down | 62.1 | 36.7 | 20.1 | 10.8 | 3.3 | 1.3 | 0.6 | 0.3 | 0.1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.08 | 0.36 | 0.75 |
| 1 | close | 31.8 | 19.1 | 11.1 | 6.3 | 2.2 | 0.9 | 0.4 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 | 0.0 | −0.44 | 0.00 | 0.48 |
| 5 | up | 87.4 | 73.0 | 60.1 | 48.9 | 31.4 | 19.6 | 12.2 | 7.7 | 3.3 | 1.5 | 0.8 | 0.2 | 0.1 | 0.38 | 0.97 | 1.98 |
| 5 | down | 81.8 | 67.5 | 54.4 | 42.9 | 25.8 | 15.1 | 8.7 | 5.0 | 1.8 | 0.7 | 0.4 | 0.1 | 0.0 | 0.28 | 0.84 | 1.74 |
| 5 | close | 44.0 | 36.7 | 30.2 | 24.3 | 15.4 | 9.5 | 5.9 | 3.7 | 1.5 | 0.7 | 0.3 | 0.1 | 0.0 | −1.01 | 0.06 | 1.22 |
| 10 | up | 91.5 | 81.8 | 72.5 | 64.0 | 48.7 | 36.0 | 26.2 | 18.9 | 9.9 | 5.3 | 2.9 | 1.0 | 0.4 | 0.55 | 1.45 | 2.92 |
| 10 | down | 87.0 | 76.6 | 66.5 | 57.2 | 41.0 | 28.6 | 19.5 | 13.0 | 5.8 | 2.7 | 1.3 | 0.4 | 0.2 | 0.42 | 1.21 | 2.47 |
| 10 | close | 47.8 | 42.6 | 37.5 | 32.9 | 24.7 | 18.0 | 13.0 | 9.3 | 4.7 | 2.5 | 1.3 | 0.4 | 0.2 | −1.40 | 0.15 | 1.84 |
| 21 | up | 94.5 | 88.3 | 82.2 | 76.4 | 65.3 | 54.8 | 45.4 | 37.2 | 24.3 | 15.6 | 10.1 | 4.3 | 2.0 | 0.84 | 2.25 | 4.44 |
| 21 | down | 90.9 | 83.6 | 76.2 | 69.2 | 56.1 | 44.5 | 34.6 | 26.5 | 15.0 | 8.4 | 4.7 | 1.8 | 0.8 | 0.62 | 1.75 | 3.50 |
| 21 | close | 51.6 | 48.0 | 44.5 | 41.1 | 34.7 | 28.8 | 23.7 | 19.2 | 12.3 | 7.8 | 5.0 | 2.1 | 1.0 | −1.95 | 0.36 | 2.90 |
| 63 | up | 97.3 | 94.3 | 91.2 | 88.3 | 82.4 | 76.4 | 70.5 | 64.8 | 53.7 | 43.8 | 35.4 | 22.8 | 14.7 | 1.70 | 4.36 | 8.59 |
| 63 | down | 94.1 | 89.4 | 84.6 | 80.0 | 71.0 | 62.7 | 54.7 | 47.4 | 35.0 | 25.2 | 18.0 | 9.2 | 4.8 | 1.00 | 2.82 | 5.69 |
| 63 | close | 56.5 | 54.6 | 52.7 | 50.7 | 47.0 | 43.3 | 39.7 | 36.2 | 29.7 | 24.1 | 19.5 | 12.5 | 8.0 | −3.01 | 1.09 | 5.89 |

Worked example: ATR 2.0% and +5% in 1 week gives k = 2.5, so P_touch = 12.2%. The 80 / 50 / 20% upside levels are
2.0 × (0.38 / 0.97 / 1.98) = +0.8 / +1.9 / +4.0 %. P(dip −2% at some point) = S_down,5(1.0) = 42.9%. P(close higher)
= S_close,5(0) ≈ 52%. The 63-session rows carry the survivorship caveat (up > down).

## Appendix B. Calibration bands for the UI (V, long walk-forward)

touch +5% in 5 sessions, predicted → observed: 5-10% → 9.9; 10-20% → 16.5; 20-30% → 25.7; 30-40% → 36.0; 40-50% → 45.1;
50-60% → 51.1; 60-70% → 55.6; 70-80% → 69.6; 80%+ → 83.1 (83 cases). touch +3% in 5: 10-20% → 26; 20-30% → 29; 30-40% → 37;
40-50% → 46; 50-60% → 56; 60-70% → 64; 70-80% → 72; 80-90% → 78. Store the table per target (H × X grid) from the
build script's own walk-forward run and print the observed range of the bucket under the headline number.
