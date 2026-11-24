# Odds calibration: the shipped method-V tables, reproduced and held out

Research note, 2026-11-24. Owner: the probability engine (`nsetrader/odds.py`,
`scripts/build_excursion_tables.py`, `nsetrader/data/excursion_tables.json`). This file holds the numbers
the analysis tab quotes (DESIGN.md §10.3 `odds.calibration`, the "came true A-B%" bands) and shows that the
build reproduces the method study (`docs/research/stock-analysis-method.md` §1, Appendix A and B).

> Educational tool, not investment advice. Not a SEBI-registered adviser. Every number below is a
> frequency from past prices, not a promise. Results, news or a market fall can do what history never did.

---

## 0. What the UI quotes

| field (`odds.calibration` / per-cell band) | value | where it comes from |
| --- | --- | --- |
| `brier_skill_pct.touch_3pct_1w` | **+5.9%** [90% CI +5.0, +6.8] | §3, held-out walk-forward, 475 stocks |
| `brier_skill_pct.touch_5pct_1w` | **+7.1%** [+6.2, +8.0] | §3 |
| `brier_skill_pct.touch_2pct_1d` | +8.7% [+7.7, +9.8] | §3 |
| `brier_skill_pct.dip_5pct_1w` | +5.7% [+4.3, +7.0] | §3 |
| `brier_skill_pct.touch_5pct_2w` / `touch_10pct_1m` / `touch_15pct_3m` | +5.8% / +6.6% / +6.0% | §3 |
| `brier_skill_pct.close_0pct_1w` / `close_0pct_1m` | 0.0% / 0.0% | direction: no skill, as designed (§3) |
| `note` | "When this method said 80%, it happened 79.5% of the time (1 week, 2016-2026, 475 NSE stocks)." | §4, coverage of the 80% upside level at 5 sessions |
| `years` | 2016-2026 (test predictions 2016-06-01 .. 2026-11-17) | §2 |
| `band` on every probability | p + the 90% interval of (observed - predicted) in p's reliability bucket for that target | §5 |
| `base_rate` | "A typical NIFTY 50 stock: about 16% for +5% within a week." (16.0%; 80% level +0.7%) | §6 |

The method doc's own numbers (152 stocks, a pool growing date by date) were +6.2% and +7.9% for the
first two rows and 79.9% for the note. The shipped tables use a wider universe, which runs slightly
lower; on the method doc's 152 stocks the build's protocol gives +6.2% / +8.0% / 79.9% (§3).

## 1. Data, universe and how to rebuild

| item | value |
| --- | --- |
| universe | today's **NIFTY 500** list (`nsetrader/data/nifty500.csv`, bundled 2026-11-24): 500 of 500 names downloaded |
| used | **475 stocks** with at least 300 daily bars. 25 recent listings had fewer: BAGMANE, BHARATCOAL, CANHLIFE, CLEANMAX, CMPDI, EMMVEE, FRACTAL, GROWW, ICICIAMC, JAINREC, LENSKART, LGEINDIA, MEESHO, PINELABS, PIRAMALFIN, PWL, RUBICON, TATACAP, TENNIND, TMCV, URBANCO, VAML, VEDPOWER, VISL, VOGL (listed in the JSON's `source.excluded`) |
| bars | Moneycontrol daily bars through `nsetrader.data.get_many(..., "1d", 4600, providers=["moneycontrol"], use_cache=False)`, split/bonus adjusted, not dividend adjusted; **2014-04-22 .. 2026-11-23** (shorter for later listings) |
| windows | every bar from bar 200 on (warm indicators) with a full H-session future: first window 2015-02-16, last 2026-11-20 (1 session) |
| windows per table | 1,102,205 (1 session), 1,100,305 (5), 1,097,930 (10), 1,092,705 (21), 1,072,755 (63) |
| download used for the shipped file | 160 series from the method study's scratch download (`/tmp/sa/long`, same call, 24-Nov-2026) + **340 fetched for this build** (4 workers, 214 s, 0 failures). Scratch only, never committed |
| build run time | **58 s** (tables 18 s, walk-forward 40 s, 12.0 million predictions) on a laptop, Python 3.12, about 0.5 GB peak |
| full rebuild from scratch | `python3 scripts/build_excursion_tables.py --fetch`: about 5-6 minutes of downloading for 500 symbols, then about 1 minute of building. Series go to `.cache/excursion_series/` (gitignored) |
| shipped file | `nsetrader/data/excursion_tables.json`, 188 KB: per H and kind a quantile grid of u = move / ATR(14)% at 1,091 probability levels (every 0.001 to 0.99, then every 0.0001 to 0.9999, then the maximum), the NIFTY 50 base-rate grids, and the calibration block |
| refresh | **yearly** (each January): rerun with `--fetch` after refreshing the NIFTY 500 list, then re-pin the known values in `tests/test_odds.py` if they moved more than 0.5 points |

**Survivorship.** Every stock in the pool is in the NIFTY 500 today. Names that fell out of the index or
were delisted are missing, and so are their losses. This flatters the upside rates, mostly at 63 sessions:
the 3-month touch-up table is well above touch-down (+10% in 3 months: 63.6% vs -10%: 48.7% in the
walk-forward base rates). The walk-forward cannot remove the bias, because its outcomes come from the same
survivors, so the 3-month bands in §5 carry it too. The UI shows every 3-month number with "probably
optimistic: built from stocks that are still listed today".

## 2. Protocol

- **Tables (method V).** For each window starting after the close of bar j: u_up = (max high[j+1..j+H] /
  close[j] - 1) / ATR%[j], u_down = (1 - min low[j+1..j+H] / close[j]) / ATR%[j], u_close = (close[j+H] /
  close[j] - 1) / ATR%[j], ATR%[j] = `indicators.atr(h, l, c, 14)[j] / close[j]`. P(touch +X% within H) for a
  stock with ATR% a = the share of pooled u_up >= X / a, read from the quantile grid by bisection.
- **Held-out walk-forward.** The tables are rebuilt on 2016-06-01 and on every 1 January after it (11
  builds), each from the windows whose **last** bar is in an earlier month, and used unchanged until the next
  rebuild. That is the app's yearly refresh. Predictions are made at the close of every 5th session from
  2016-06-01, for every stock with at least 200 bars on that date. A test (`tests/test_odds.py`) checks
  that each rebuild's pool equals a direct count of the windows that ended before it.
- **Targets.** The full UI grid: touch up and dip at 1, 2, 3, 5% (1 session); 2, 3, 5, 8, 10% (5); 3, 5, 8,
  10, 15% (10); 5, 8, 10, 15, 20% (21); 10, 15, 20, 30% (63); close-after-H at 0 and the close thresholds of
  the method doc §1.1. That is 60 targets, about 200,000 predictions each (201,030 stock-dates).
- **Reference.** Climatology K is the constant base rate of the same training windows (all stocks pooled,
  raw outcome >= X), refitted on the same schedule. Brier skill = 1 - Brier(V) / Brier(K).
- **Uncertainty.** Month-block bootstrap (calendar months resampled, 400 replicates). It respects both the
  overlapping windows and the fact that all stocks move together.
- **Same rules as the runtime.** The walk-forward reads its probabilities with the same grid and bisection
  as `nsetrader.odds` (`tests/test_odds.py` checks the two readers agree to 1e-12).

## 3. Results: Brier skill vs the constant base rate

**Reproduction of the method doc (same 152 stocks, `--only-dir /tmp/sa/long`).** The port reproduces
Appendix A within **0.012 points** in every cell. The walk-forward with yearly rebuilds gives the doc's
numbers within 0.4 points, although the doc grew its pool date by date:

| target | method doc §1.4 (152 stocks, growing pool) | this build's protocol, same 152 stocks | **shipped: 475 stocks** |
| --- | --- | --- | --- |
| touch +2% in 1 | +9.0% | +9.1% [+7.9, +10.5] | **+8.7%** [+7.7, +9.8] |
| touch +3% in 5 | +6.2% | +6.2% [+5.2, +7.3] | **+5.9%** [+5.0, +6.8] |
| touch +5% in 5 | +7.9% | +8.0% [+6.8, +9.3] | **+7.1%** [+6.2, +8.0] |
| dip -5% in 5 | +6.3% | +6.7% [+5.1, +8.2] | **+5.7%** [+4.3, +7.0] |
| touch +5% in 10 | +6.3% | +6.3% [+5.0, +7.6] | **+5.8%** [+4.7, +6.9] |
| touch +10% in 21 | +7.3% | +7.2% [+5.6, +8.9] | **+6.6%** [+5.3, +8.1] |
| touch +15% in 63 | +6.2% | +6.0% [+4.1, +7.9] | **+6.0%** [+4.1, +7.7] |
| close >= 0 in 5 | -0.0% | 0.0% | **0.0%** |
| close >= 0 in 21 | -0.1% | 0.0% | **0.0%** |
| close >= +5% in 21 | +1.1% | +1.0% [+0.0, +2.0] | **+1.1%** [+0.3, +1.9] |

V's direction call P(close >= 0) does not depend on the stock (k = 0 for every ATR), so it equals the base
rate and its skill is exactly zero. That is the honest answer "about a coin flip".

**Every grid target, shipped tables (475 stocks, 2016-06 .. 2026-11, n ≈ 200,000 each):**

| target | base rate | Brier K | Brier V | BSS | 90% CI | ECE |
| --- | --- | --- | --- | --- | --- | --- |
| touch +1% / 1 | 62.8% | 0.2348 | 0.2206 | +6.1% | [+5.3, +6.8] | 0.020 |
| touch +2% / 1 | 34.3% | 0.2265 | 0.2069 | +8.7% | [+7.7, +9.8] | 0.010 |
| touch +3% / 1 | 19.4% | 0.1567 | 0.1438 | +8.2% | [+7.1, +9.4] | 0.004 |
| touch +5% / 1 | 6.6% | 0.0616 | 0.0590 | +4.2% | [+3.1, +5.4] | 0.006 |
| dip -1% / 1 | 55.9% | 0.2470 | 0.2384 | +3.5% | [+2.6, +4.3] | 0.020 |
| dip -2% / 1 | 29.9% | 0.2101 | 0.1958 | +6.8% | [+5.4, +8.2] | 0.015 |
| dip -3% / 1 | 15.8% | 0.1335 | 0.1235 | +7.5% | [+5.5, +9.7] | 0.009 |
| dip -5% / 1 | 4.6% | 0.0435 | 0.0417 | +4.3% | [+1.8, +7.2] | 0.007 |
| close >= +1% / 1 | 27.0% | 0.1974 | 0.1947 | +1.4% | [+1.0, +1.8] | 0.003 |
| touch +2% / 5 | 67.0% | 0.2215 | 0.2116 | +4.5% | [+3.7, +5.3] | 0.010 |
| touch +3% / 5 | 52.8% | 0.2498 | 0.2352 | +5.9% | [+5.0, +6.8] | 0.012 |
| touch +5% / 5 | 32.4% | 0.2198 | 0.2042 | +7.1% | [+6.2, +8.0] | 0.014 |
| touch +8% / 5 | 16.2% | 0.1365 | 0.1267 | +7.2% | [+6.1, +8.4] | 0.010 |
| touch +10% / 5 | 10.4% | 0.0936 | 0.0875 | +6.5% | [+5.3, +8.1] | 0.006 |
| dip -2% / 5 | 61.6% | 0.2373 | 0.2302 | +3.0% | [+2.1, +3.9] | 0.025 |
| dip -3% / 5 | 47.0% | 0.2502 | 0.2392 | +4.4% | [+3.2, +5.5] | 0.029 |
| dip -5% / 5 | 26.4% | 0.1952 | 0.1841 | +5.7% | [+4.3, +7.0] | 0.022 |
| dip -8% / 5 | 10.9% | 0.0977 | 0.0924 | +5.4% | [+3.9, +7.1] | 0.011 |
| dip -10% / 5 | 6.1% | 0.0576 | 0.0551 | +4.5% | [+2.6, +6.4] | 0.008 |
| close >= +2% / 5 | 32.6% | 0.2200 | 0.2180 | +0.9% | [+0.6, +1.3] | 0.012 |
| close >= +5% / 5 | 15.5% | 0.1313 | 0.1275 | +2.9% | [+2.4, +3.4] | 0.009 |
| touch +3% / 10 | 66.6% | 0.2228 | 0.2138 | +4.0% | [+3.1, +5.0] | 0.012 |
| touch +5% / 10 | 48.4% | 0.2505 | 0.2361 | +5.8% | [+4.7, +6.9] | 0.018 |
| touch +8% / 10 | 29.5% | 0.2089 | 0.1937 | +7.2% | [+6.1, +8.4] | 0.015 |
| touch +10% / 10 | 21.2% | 0.1680 | 0.1558 | +7.3% | [+6.1, +8.5] | 0.013 |
| touch +15% / 10 | 9.9% | 0.0896 | 0.0836 | +6.7% | [+5.3, +8.5] | 0.008 |
| dip -3% / 10 | 60.7% | 0.2397 | 0.2331 | +2.8% | [+1.6, +3.9] | 0.032 |
| dip -5% / 10 | 41.2% | 0.2436 | 0.2335 | +4.1% | [+2.9, +5.2] | 0.033 |
| dip -8% / 10 | 21.8% | 0.1713 | 0.1626 | +5.1% | [+3.8, +6.2] | 0.022 |
| dip -10% / 10 | 14.0% | 0.1209 | 0.1152 | +4.8% | [+3.4, +6.0] | 0.016 |
| dip -15% / 10 | 4.8% | 0.0457 | 0.0443 | +3.0% | [+0.5, +5.2] | 0.011 |
| close >= +3% / 10 | 33.4% | 0.2231 | 0.2212 | +0.9% | [+0.4, +1.4] | 0.017 |
| close >= +5% / 10 | 24.0% | 0.1828 | 0.1792 | +2.0% | [+1.3, +2.7] | 0.016 |
| touch +5% / 21 | 64.0% | 0.2312 | 0.2227 | +3.7% | [+2.5, +4.9] | 0.016 |
| touch +8% / 21 | 47.0% | 0.2504 | 0.2363 | +5.6% | [+4.4, +7.0] | 0.022 |
| touch +10% / 21 | 37.9% | 0.2365 | 0.2210 | +6.6% | [+5.3, +8.1] | 0.021 |
| touch +15% / 21 | 21.8% | 0.1718 | 0.1587 | +7.6% | [+6.2, +9.4] | 0.016 |
| touch +20% / 21 | 12.9% | 0.1131 | 0.1048 | +7.3% | [+5.6, +9.4] | 0.011 |
| dip -5% / 21 | 56.2% | 0.2480 | 0.2424 | +2.3% | [+0.7, +3.7] | 0.045 |
| dip -8% / 21 | 36.8% | 0.2345 | 0.2268 | +3.3% | [+1.6, +4.7] | 0.044 |
| dip -10% / 21 | 27.0% | 0.1987 | 0.1915 | +3.6% | [+1.9, +5.1] | 0.038 |
| dip -15% / 21 | 11.9% | 0.1059 | 0.1030 | +2.8% | [+0.8, +4.5] | 0.026 |
| dip -20% / 21 | 5.2% | 0.0496 | 0.0493 | +0.6% | [-2.8, +2.9] | 0.021 |
| close >= +5% / 21 | 33.5% | 0.2240 | 0.2216 | +1.1% | [+0.3, +1.9] | 0.021 |
| close >= +10% / 21 | 19.2% | 0.1557 | 0.1514 | +2.8% | [+1.9, +3.9] | 0.019 |
| touch +10% / 63 | 63.6% | 0.2345 | 0.2250 | +4.1% | [+2.6, +5.6] | 0.025 |
| touch +15% / 63 | 48.7% | 0.2538 | 0.2387 | +6.0% | [+4.1, +7.7] | 0.031 |
| touch +20% / 63 | 36.9% | 0.2370 | 0.2201 | +7.1% | [+5.3, +9.1] | 0.032 |
| touch +30% / 63 | 21.1% | 0.1696 | 0.1560 | +8.0% | [+6.1, +10.2] | 0.025 |
| dip -10% / 63 | 48.7% | 0.2545 | 0.2526 | +0.8% | [-1.4, +2.8] | 0.066 |
| dip -15% / 63 | 30.8% | 0.2170 | 0.2158 | +0.6% | [-1.6, +2.7] | 0.064 |
| dip -20% / 63 | 18.3% | 0.1517 | 0.1526 | -0.6% | [-3.4, +1.7] | 0.054 |
| dip -30% / 63 | 6.2% | 0.0592 | 0.0622 | **-5.0%** | [-10.9, -1.4] | 0.041 |
| close >= +10% / 63 | 35.3% | 0.2332 | 0.2295 | +1.6% | [+0.6, +2.7] | 0.037 |
| close >= +20% / 63 | 20.1% | 0.1638 | 0.1583 | +3.4% | [+2.0, +5.0] | 0.030 |
| close >= 0 / 1, 5, 10, 21, 63 | 48.7 / 51.1 / 52.3 / 53.9 / 57.0% | | | 0.0% each | | |

Read it this way:

- Every **touch-up** target beats the constant base rate, at every horizon (+3.7% to +8.7%).
- **Dips** beat it up to 1 month. At 3 months the downside numbers have **no skill**, and for -30% they are
  worse than the base rate (V over-predicts deep 3-month falls among stocks that survived into today's
  index; survivorship again). The UI should show the 3-month dip row as context only. Its band (§5) already
  pulls it towards what happened.
- **Close-at** thresholds above 0 have small skill (+0.9% to +3.4%). The sign of the move has none.

**Stability, touch +5% in 5 sessions, by test year:** 2016 +5.0% (base rate 33.3%), 2017 +4.0% (30.9%),
2018 +3.7% (29.8%), 2019 +6.2% (29.5%), 2020 +11.7% (46.0%), 2021 +5.9% (38.7%), 2022 +7.0% (31.9%), 2023
+6.3% (28.9%), 2024 +6.1% (33.1%), 2025 +9.8% (25.0%), 2026 +9.0% (31.6%). Positive in every year.

## 4. Reliability (predicted bucket -> how often it happened)

**Touch +3% within 5 sessions** (shipped tables, held out):

| predicted | n | mean predicted | observed | observed, 90% CI |
| --- | --- | --- | --- | --- |
| 10-20% | 1,384 | 17.0% | 24.8% | 22.3-27.0% |
| 20-30% | 9,369 | 26.1% | 28.9% | 27.2-30.5% |
| 30-40% | 26,104 | 35.6% | 37.6% | 36.0-39.1% |
| 40-50% | 49,741 | 45.4% | 46.5% | 44.9-48.0% |
| 50-60% | 57,984 | 54.9% | 55.8% | 54.1-57.3% |
| 60-70% | 40,194 | 64.4% | 64.8% | 63.1-66.5% |
| 70-80% | 13,139 | 73.7% | 71.5% | 69.4-73.5% |
| 80-90% | 2,386 | 83.7% | 79.6% | 75.5-83.3% |
| 90-100% | 201 | 91.5% | 89.1% | 69.6-94.0% |

(0-10%: 53 cases.) Method doc on 152 stocks: 20-30% -> 29, 30-40% -> 37, 40-50% -> 46, 50-60% -> 56,
60-70% -> 64, 70-80% -> 72, 80-90% -> 78.

**Touch +5% within 5 sessions:**

| predicted | n | mean predicted | observed | observed, 90% CI |
| --- | --- | --- | --- | --- |
| 0-5% | 625 | 3.8% | 8.0% | 6.1-9.8% |
| 5-10% | 5,997 | 8.1% | 10.3% | 9.1-11.3% |
| 10-20% | 34,416 | 15.7% | 17.0% | 16.0-18.0% |
| 20-30% | 55,056 | 25.2% | 26.2% | 25.0-27.3% |
| 30-40% | 52,155 | 34.8% | 36.0% | 34.5-37.3% |
| 40-50% | 33,662 | 44.5% | 45.4% | 43.6-47.2% |
| 50-60% | 13,753 | 54.0% | 51.2% | 49.2-53.3% |
| 60-70% | 3,638 | 63.9% | 57.3% | 54.9-59.9% |
| 70-80% | 990 | 74.1% | 71.1% | 65.2-73.5% |
| 80-90% | 254 | 83.1% | 80.7% | 61.3-85.8% |
| 90-100% | 9 | 92.4% | 77.8% | - |

The same build on the method doc's 152 stocks reproduces Appendix B: 5-10% -> 10.1 (doc 9.9), 10-20% -> 16.7
(16.5), 20-30% -> 25.9 (25.7), 30-40% -> 36.1 (36.0), 40-50% -> 45.3 (45.1), 50-60% -> 50.8 (51.1), 60-70% ->
55.8 (55.6), 70-80% -> 69.3 (69.6), 80%+ -> 83.3 (90 cases; doc 83.1, 83 cases).

As in the study, V is close to the diagonal below 50%. It runs a point or two cold there (more in the 0-5%
bucket: 3.8% predicted, 8.0% observed), so it under-predicts small probabilities. Above 50% it runs hot: by up
to 7 points for +5% in a week (60-70% came true 57%), and by 2-4 points for +3% above 70%. The bands in §5
carry exactly this correction.

**"80% for +5% in a week" stays rare.** V said >= 80% in **263 of 200,555** held-out stock-weeks (0.13%), and
those came true 80.6% of the time. An honest 80% needs ATR(14) >= 13.3% a day; 50% needs 5.2% (the shipped
tables; the doc said about 13% and 5.2%).

**Upside at confidence** (share of held-out cases whose high reached the quoted level; it should equal c;
mean quoted level in brackets):

| H | c = 80% | c = 50% | c = 20% |
| --- | --- | --- | --- |
| 1 | 78.4% [77.2-79.5] (+0.68%) | 48.6% [47.4-49.7] (+1.54%) | 19.8% [19.0-20.5] (+2.98%) |
| 5 | **79.5%** [78.3-80.5] (+1.39%) | 50.8% [49.4-52.2] (+3.41%) | 21.0% [20.0-22.0] (+7.03%) |
| 10 | 80.0% [78.7-81.2] (+1.96%) | 51.1% [49.3-53.0] (+5.05%) | 21.5% [20.2-22.8] (+10.29%) |
| 21 | 80.0% [78.1-81.5] (+2.95%) | 51.3% [48.6-53.6] (+7.76%) | 21.9% [19.9-23.5] (+15.57%) |
| 63 | 80.5% [78.4-82.3] (+5.70%) | 52.5% [49.6-55.2] (+14.66%) | 23.4% [20.9-25.5] (+29.36%) |

On the 152 stocks: 5 sessions 79.9% / 51.3% / 21.3% (+1.24 / +3.09 / +6.26 %) and 21 sessions 80.5% /
51.9% / 22.4%, against the doc's 79.9% / 51.1% / 21.1% (+1.24 / +3.10 / +6.29 %) and 80.4% / 51.6% / 22.0%.
The mean levels are higher on 475 stocks because the wider NIFTY 500 is more volatile (median ATR(14) 3.4%
across the held-out stock-dates).

## 5. The uncertainty band behind "about N%"

For a probability p of a target (kind, H, X), `odds.band()` takes that target's stored reliability table
(columns `lo_p, hi_p, n, mean_pred, observed, delta_lo, delta_hi`), finds the bucket p falls in and returns
**[p + delta_lo, p + delta_hi]**: the 90% month-block interval of how far "observed" sat from "predicted"
there, applied to p. A threshold off the grid (a user's +7.5%) uses the table pooled over the horizon's
thresholds. A bucket needs at least 300 held-out forecasts; with fewer the band is `null` and the UI shows
no "came true" line. Examples at the 23-Nov-2026 close (fixtures):

| stock | ATR(14) | about P (+5% in 1 week) | "came true A-B%" | close >= +5% after 1 week | dip -5% within 1 week | 80 / 50 / 20% upside levels |
| --- | --- | --- | --- | --- | --- | --- |
| RELIANCE | 2.20% | 15.5% | 16-18% | 7.1% | 10.6% | +0.8 / +2.1 / +4.4 % |
| BAJAJ-AUTO | 2.26% | 16.5% | 17-19% | 7.6% | 11.4% | +0.8 / +2.2 / +4.5 % |
| HDFCBANK | 2.41% | 18.6% | 19-21% | 8.6% | 13.3% | +0.9 / +2.3 / +4.8 % |
| ADANIENT | 2.80% | 24.1% | 24-26% | 11.3% | 18.3% | +1.1 / +2.7 / +5.6 % |
| TCS | 2.84% | 24.7% | 25-27% | 11.6% | 18.9% | +1.1 / +2.7 / +5.7 % |
| INFY | 3.11% | 28.3% | 28-30% | 13.4% | 22.2% | +1.2 / +3.0 / +6.2 % |
| TATASTEEL | 3.52% | 33.6% | 33-36% | 15.9% | 27.3% | +1.3 / +3.4 / +7.0 % |

The method doc quoted RELIANCE 15.5%, BAJAJ-AUTO 16.5%, HDFCBANK 18.5% and TCS 25.3% from its 152-stock
tables, with 80% levels of +0.8 / +0.9 / +0.9 / +1.1 %. `tests/test_odds.py` pins these within 1 point.

At 3 months the bands mostly sit above p, by up to about 10 points for calm stocks (RELIANCE +20% in 3
months: about 18%, came true 22-27%; TATASTEEL, ATR 3.5%: about 37%, came true 36-42%). That is the
survivorship bias of §1 showing up in the outcomes as well. It is not extra skill, and the UI's "probably
optimistic" note applies to it.

## 6. Base rate: "a typical NIFTY 50 stock"

Raw outcomes (not ATR-scaled) of today's 50 NIFTY 50 members, every overlapping window starting
2024-11-23 .. 2026-11-23, median ATR(14) at the last close 2.43%. These are the method doc's §1.6 fixture
numbers (in brackets where they differ):

| H | P(touch up) | P(dip) | P(close >= 0) | 80% / 50% / 20% upside levels |
| --- | --- | --- | --- | --- |
| 1 | +1%: 43.2 (43.3), +2%: 17.7 (17.8), +3%: 7.7, +5%: 1.7 | -1%: 43.8 (43.7), -2%: 16.6, -3%: 6.6 (6.7) | 49.8% (49.9) | +0.3 / +0.8 / +1.9 % |
| 5 | +2%: 50.4 (50.7), +3%: 34.6 (34.8), **+5%: 16.0 (16.2)**, +8%: 5.4 (5.5), +10%: 2.5 | -2%: 51.4 (51.2), -3%: 34.4 (34.3), -5%: 14.3 (14.2) | 50.2% (50.4) | **+0.7 / +2.0 / +4.4 %** (+4.5) |
| 10 | +3%: 50.2 (50.6), +5%: 29.8 (30.1), +8%: 13.4 (13.6), +10%: 7.9 (8.0), +15%: 1.8 | -3%: 51.1 (50.8), -5%: 27.9 (27.6), -8%: 10.5 (10.4) | 50.1% (50.6) | +1.0 / +3.0 / +6.5 % |
| 21 | +5%: 46.4 (46.8), +8%: 27.1 (27.7), +10%: 18.3 (18.7), +15%: 6.3 (6.5), +20%: 2.2 | -5%: 46.5 (45.9), -8%: 24.2 (23.7), -10%: 15.3 (15.0) | 50.7% (51.5) | +1.6 / +4.5 / +9.6 % (+4.6 / +9.7) |
| 63 | +10%: 42.2 (43.0), +15%: 23.6 (24.0), +20%: 11.9 (12.1), +30%: 3.5 (3.6) | -10%: 38.5 (37.1), -15%: 19.3 (18.1), -20%: 8.6 (8.0) | 52.3% (53.7) | +3.2 / +8.3 / +16.2 % |

The small gaps come from the window set: these windows start two years before the last bar of the
12-year download, while the doc's start on the first fixture bar (2024-11-21). A direct count on
`tests/fixtures/market` gives 16.05% for +5% in a week against the shipped 16.01% (a unit test).

## 7. Shipped tables (475 stocks), Appendix-A layout

Share of windows (%) whose high reached +k ATR (up), whose low reached -k ATR (down), or whose close after
H ended >= +k ATR (close); k at 80 / 50 / 20% are the quantiles the "upside at confidence" levels use.

| H | kind | k = 0.25 | 0.5 | 0.75 | 1 | 1.5 | 2 | 2.5 | 3 | 4 | 5 | 6 | 8 | 10 | k at 80% | 50% | 20% |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | up | 71.2 | 42.1 | 24.1 | 14.0 | 5.2 | 2.3 | 1.1 | 0.6 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 | 0.18 | 0.42 | 0.84 |
| 1 | down | 61.9 | 36.2 | 19.5 | 10.2 | 3.1 | 1.1 | 0.5 | 0.3 | 0.1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.08 | 0.36 | 0.74 |
| 1 | close | 30.6 | 18.2 | 10.7 | 6.2 | 2.2 | 0.9 | 0.4 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 | 0.0 | -0.44 | -0.01 | 0.46 |
| 5 | up | 87.5 | 72.8 | 59.6 | 48.4 | 31.2 | 19.9 | 12.7 | 8.2 | 3.7 | 1.7 | 0.9 | 0.3 | 0.1 | 0.38 | 0.96 | 1.99 |
| 5 | down | 81.9 | 67.4 | 53.9 | 42.3 | 25.1 | 14.4 | 8.2 | 4.7 | 1.6 | 0.6 | 0.3 | 0.1 | 0.0 | 0.28 | 0.83 | 1.71 |
| 5 | close | 42.7 | 35.3 | 28.9 | 23.3 | 14.8 | 9.3 | 5.8 | 3.7 | 1.6 | 0.7 | 0.4 | 0.1 | 0.0 | -1.00 | 0.02 | 1.17 |
| 10 | up | 91.6 | 81.6 | 72.1 | 63.4 | 48.1 | 35.7 | 26.3 | 19.2 | 10.3 | 5.7 | 3.2 | 1.2 | 0.5 | 0.54 | 1.43 | 2.93 |
| 10 | down | 87.1 | 76.7 | 66.4 | 56.9 | 40.5 | 28.0 | 18.9 | 12.4 | 5.4 | 2.4 | 1.1 | 0.3 | 0.1 | 0.42 | 1.20 | 2.43 |
| 10 | close | 46.4 | 41.0 | 36.1 | 31.5 | 23.6 | 17.3 | 12.5 | 9.0 | 4.7 | 2.5 | 1.4 | 0.5 | 0.2 | -1.39 | 0.09 | 1.77 |
| 21 | up | 94.5 | 88.1 | 81.8 | 75.7 | 64.4 | 54.0 | 44.8 | 36.8 | 24.3 | 15.9 | 10.4 | 4.7 | 2.3 | 0.82 | 2.21 | 4.46 |
| 21 | down | 91.0 | 83.7 | 76.4 | 69.2 | 55.9 | 44.1 | 34.1 | 25.9 | 14.5 | 7.9 | 4.3 | 1.5 | 0.6 | 0.63 | 1.74 | 3.45 |
| 21 | close | 50.0 | 46.3 | 42.8 | 39.4 | 33.1 | 27.4 | 22.5 | 18.3 | 11.9 | 7.7 | 4.9 | 2.2 | 1.0 | -1.96 | 0.25 | 2.79 |
| 63 | up | 97.3 | 94.1 | 90.9 | 87.7 | 81.4 | 75.2 | 69.2 | 63.4 | 52.4 | 42.8 | 34.7 | 22.7 | 14.8 | 1.61 | 4.24 | 8.58 |
| 63 | down | 94.3 | 89.7 | 85.0 | 80.4 | 71.4 | 62.9 | 55.0 | 47.6 | 35.0 | 24.9 | 17.4 | 8.5 | 4.2 | 1.02 | 2.83 | 5.62 |
| 63 | close | 54.5 | 52.5 | 50.6 | 48.6 | 44.8 | 41.1 | 37.6 | 34.2 | 28.1 | 22.9 | 18.6 | 12.0 | 7.8 | -3.12 | 0.82 | 5.65 |

Against Appendix A (152 stocks) the up and down rows up to 21 sessions differ by at most 0.9 points, the
3-month up row by up to 1.4 and the close rows by up to 2.2 (the wider NIFTY 500 drifted up less than the
NIFTY 100-heavy study sample). `tests/test_odds.py` holds these tolerances. Worked example (Appendix A's):
ATR 2.0% and +5% in 1 week is k = 2.5, about 12.7% here (12.2% in Appendix A).

## 8. Reproduce

```bash
# from the project root; every request goes through nsetrader.net with cacert.pem
python3 scripts/build_excursion_tables.py --fetch \
    --report /tmp/odds.md --json-report /tmp/odds_report.json       # download + tables + walk-forward
python3 scripts/build_excursion_tables.py --only-dir <dir of daily fixtures> --no-calibration --out /tmp/t.json
python3 -m unittest tests.test_odds                                # offline checks of the shipped file
```

`--report` prints the tables of §3, §4 and §7 from one build. `--json-report` writes everything, including
per-year skill, the refit pool sizes and per-stock bar counts. The shipped file was built with
`--series-dir <scratch> --extra-dir /tmp/sa/long` (the 160 series of the method study plus 340 fetched
today), defaults otherwise: `--calib-start 2016-06-01 --step 5`.

## 9. Limits

- **Survivorship** (§1): today's index members only. The upside rates and the 3-month bands are flattered.
- **Dividends**: bars are split/bonus adjusted, not dividend adjusted. Ex-dividend gaps count as small down
  moves.
- **Known events**: a results date inside the horizon raises that window's variance. The tables hold result
  days only in their natural share. `odds(..., events=data.corporate_events(sym))` adds a warning, and the
  probability does not change.
- **New listings**: below 30 daily bars there are no odds; below 120 the block warns that the volatility may
  not be settled. Such stocks are not in the pool (it needs 300 bars).
- **Regime**: the base rate of +5% in a week moved from 25.0% (2025) to 46.0% (2020) across test years. V
  follows it only through the stock's current ATR.
