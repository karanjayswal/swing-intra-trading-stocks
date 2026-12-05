# Swing strategies on NSE: which ones held up (research)

Built 2026-12-05 by `scripts/research_strategies.py` from the 23 strategies of https://github.com/sofus-nl/swing-trading-strategies/tree/main/strategies.

**What was tested.** Each strategy's published entry rules on daily bars (`nsetrader/strategies.py`; approximations listed below), entered at the next session's open and managed by the strategy's own exits: its stop, its first target and the share sold there, its second target or trailing stop, its own close-based exits and a time limit. One trade at a time per stock. Charges 0.25% of the entry per round trip (CNC). R = profit / initial risk, after charges.

**Data.** Moneycontrol daily bars 2015-05-18 to 2026-12-04 (signals from the 253rd bar of each stock), today's NIFTY 50 (50 stocks) for the ranking and today's NIFTY200 (192 stocks with 300+ bars) for the per-stock records.

**Reliability.** A strategy qualifies with at least 100 NIFTY 50 trades, a positive average R both before and from 2021-01-01, and a higher average R than random entry with the same exits (every 5th session, the strategy's median stop and targets). Qualifiers rank by the lower bound of the 95% interval of the average R (calendar months resampled), which rewards an average that is both large and steady.

**Honesty.** These are past results on today's index members: stocks that left the index are missing, which flatters every long rule and random entry alike (hence the comparison with random entry). A past record is not a probability; the picker's odds remain its simulation. Not investment advice.

## Top five

1. **#09 Anchored VWAP Bounce**: 1600 trades, 62% won, average +0.06 R (95% interval +0.01 to +0.12), random entry with the same exits +0.02 R, profit factor 1.207, positive on 65% of stocks with 5+ trades.
2. **#20 Frog in the Pan**: 943 trades, 51% won, average +0.12 R (95% interval -0.01 to +0.24), random entry with the same exits +0.09 R, profit factor 1.225, positive on 74% of stocks with 5+ trades.
3. **#12 Multi-Period Strength**: 809 trades, 47% won, average +0.07 R (95% interval -0.04 to +0.19), random entry with the same exits +0.02 R, profit factor 1.142, positive on 53% of stocks with 5+ trades.
4. **#13 MA Stack Confluence**: 1458 trades, 34% won, average +0.02 R (95% interval -0.12 to +0.17), random entry with the same exits +0.00 R, profit factor 1.026, positive on 51% of stocks with 5+ trades.
5. **#15 Residual Momentum**: 1147 trades, 48% won, average +0.08 R (95% interval -0.03 to +0.19), random entry with the same exits +0.10 R, profit factor 1.158, positive on 55% of stocks with 5+ trades. (filled: did not pass every check)

## Every strategy (NIFTY 50, ranked)

| Rank | Strategy | Trades | Won | Avg R | 95% interval | Before 2021 | From 2021 | Random entry | Edge | PF | Stocks positive | Qualifies |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | #09 Anchored VWAP Bounce | 1600 | 62% | +0.06 | +0.01 to +0.12 | +0.10 | +0.03 | +0.02 | +0.05 | 1.207 | 65% | yes |
| 2 | #20 Frog in the Pan | 943 | 51% | +0.12 | -0.01 to +0.24 | +0.12 | +0.11 | +0.09 | +0.03 | 1.225 | 74% | yes |
| 3 | #15 Residual Momentum | 1147 | 48% | +0.08 | -0.03 to +0.19 | +0.13 | +0.04 | +0.10 | -0.01 | 1.158 | 55% | no |
| 4 | #12 Multi-Period Strength | 809 | 47% | +0.07 | -0.04 to +0.19 | +0.03 | +0.10 | +0.02 | +0.06 | 1.142 | 53% | yes |
| 5 | #22 RSI(2) Reversion | 4236 | 56% | -0.03 | -0.06 to +0.00 | -0.03 | -0.02 | -0.05 | +0.02 | 0.901 | 34% | no |
| 6 | #17 Volume-Weighted Trend | 1828 | 36% | +0.01 | -0.08 to +0.10 | -0.03 | +0.04 | -0.04 | +0.05 | 1.012 | 41% | no |
| 7 | #13 MA Stack Confluence | 1458 | 34% | +0.02 | -0.12 to +0.17 | +0.02 | +0.02 | +0.00 | +0.01 | 1.026 | 51% | yes |
| 8 | #21 Proximity Pullback | 1221 | 43% | -0.08 | -0.15 to -0.00 | -0.08 | -0.07 | -0.02 | -0.06 | 0.856 | 39% | no |
| 9 | #16 Trend Template Fresh Pass | 337 | 35% | -0.01 | -0.18 to +0.20 | -0.02 | +0.00 | -0.06 | +0.05 | 0.98 | 38% | no |
| 10 | #19 HHV Breakout (Turtle 20-day) | 1250 | 29% | -0.05 | -0.19 to +0.08 | -0.09 | -0.02 | +0.03 | -0.08 | 0.922 | 29% | no |
| 11 | #14 ADX Trend Momentum | 1416 | 41% | -0.11 | -0.20 to -0.01 | -0.13 | -0.09 | -0.04 | -0.07 | 0.824 | 33% | no |
| 12 | #18 ROC Breakout | 957 | 31% | -0.08 | -0.22 to +0.06 | -0.04 | -0.11 | -0.09 | +0.01 | 0.898 | 33% | no |
| 13 | #03 EMA Crossover (9/21) | 87 | 46% | +0.02 | -0.24 to +0.32 | +0.12 | -0.04 | -0.07 | +0.10 | 1.041 | 0% | no |
| 14 | #23 Trend Pullback (RS 96+) | 160 | 42% | -0.03 | -0.26 to +0.23 | -0.31 | +0.10 | -0.02 | -0.02 | 0.945 | 50% | no |
| 15 | #06 Power Earnings Gap | 37 | 51% | -0.01 | -0.29 to +0.32 | -0.11 | +0.07 | +0.05 | -0.06 | 0.987 | - | no |
| 16 | #04 RSI Pullback | 90 | 47% | -0.09 | -0.31 to +0.13 | -0.25 | -0.00 | -0.01 | -0.08 | 0.818 | 0% | no |
| 17 | #01 VCP (Volatility Contraction Pattern) | 72 | 42% | -0.02 | -0.33 to +0.27 | +0.11 | -0.13 | +0.03 | -0.06 | 0.959 | 50% | no |
| 18 | #08 Bull Flag | 95 | 41% | -0.16 | -0.39 to +0.08 | -0.26 | -0.04 | +0.01 | -0.16 | 0.714 | 0% | no |
| 19 | #10 Triple RSI Divergence | 41 | 51% | -0.10 | -0.40 to +0.28 | -0.18 | -0.06 | -0.00 | -0.09 | 0.796 | - | no |
| 20 | #07 Stage 2 Breakout (Weinstein) | 29 | 41% | -0.07 | -0.45 to +0.37 | -0.06 | -0.09 | +0.12 | -0.19 | 0.856 | - | no |
| 21 | #02 Cup and Handle | 23 | 35% | -0.14 | -0.65 to +0.40 | -0.25 | -0.08 | +0.06 | -0.20 | 0.794 | - | no |
| 22 | #11 Qullamaggie Breakout | 24 | 38% | -0.36 | -0.90 to +0.13 | -0.41 | -0.25 | +0.04 | -0.40 | 0.497 | - | no |

Not tested: #05 VWAP Reclaim (needs years of 5-minute bars; free sources keep about 60 sessions, so it cannot be backtested here (the picker's intraday 'VWAP pullback and reclaim' setup is the live version)).

## How each rule was read on daily bars

- **#01 VCP (Volatility Contraction Pattern).** Exits: stop 1.5 x ATR; half at +2 x ATR, the rest at +4 x ATR; after the first target trail under the swing low; 20 sessions at most. Approximations: contractions read from 3-bar swing highs in the last 65 sessions.
- **#02 Cup and Handle.** Exits: stop 1.5 x ATR; 40% at +2.5 x ATR, the rest at +5 x ATR; trail under the swing low; 25 sessions at most. Approximations: the U shape is checked as a cup low in the middle 60% of the cup.
- **#03 EMA Crossover (9/21).** Exits: stop the tighter of the EMA21 and 1.5 x ATR; half at +1.5 x ATR, the rest at +3 x ATR; then trail 1.5 x ATR or exit when EMA9 falls back below EMA21; 15 sessions at most.
- **#04 RSI Pullback.** Exits: stop the tighter of the swing low and 2 x ATR; all out at +1.5 x ATR or when RSI(14) closes above 70; after 5 sessions trail 5% under the highest close; 15 sessions at most. Approximations: the 'no earnings within 3 days' rule is not checked (no historical results calendar).
- **#06 Power Earnings Gap.** Exits: stop under the gap day's low; half at 1.5x the gap day's range above its close, the rest at 3x; trail under the swing low; 20 sessions at most. Approximations: any gap of 5%+ on heavy volume, not only results days (no historical results calendar); the sector rule is not checked; 'gap range' is read as the gap day's high-low range.
- **#07 Stage 2 Breakout (Weinstein).** Exits: stop the closer of the SMA150 and the base low; half at +20%; the rest trails the SMA150 (close below it exits); 60 sessions at most. Approximations: the 'top 25% of its sector' rule uses the RS rank instead.
- **#08 Bull Flag.** Exits: stop the tighter of the flag low and 1.5 x ATR; half at the measured move, the rest at 1.5x it; trail under the swing low; 10 sessions at most. Approximations: the flag's upper trendline is read as the flag's highest high.
- **#09 Anchored VWAP Bounce.** Exits: stop 1 x ATR below the anchored VWAP; half at +1.5 x ATR, the rest at the prior swing high; trail 1.5 x ATR; 15 sessions at most. Approximations: the anchor is the highest-volume session of the last 6 months (at least 2.5x its 50-day average); earnings and IPO anchors are not used.
- **#10 Triple RSI Divergence.** Exits: stop under the pattern's lowest low; half at the first resistance, the rest at +2 x ATR; trail 5% under the highest close; 15 sessions at most. Approximations: long side only; the 'near a support level' rule is not checked.
- **#11 Qullamaggie Breakout.** Exits: stop the tighter of the consolidation low and 1.5 x ATR; half at +2 x ATR; the rest exits on a close below the EMA10; 25 sessions at most. Approximations: 'tight' is read as a consolidation range under 10% of the price.
- **#12 Multi-Period Strength.** Exits: stop 2 x ATR; half at +2.5 x ATR; trail under the swing low; exit if the 3-month return turns negative; 30 sessions at most.
- **#13 MA Stack Confluence.** Exits: stop the tighter of 1.5 x ATR and the EMA21; half at +2.5 x ATR; the rest until EMA10 falls below EMA21; a close below the SMA50 exits; 30 sessions at most.
- **#14 ADX Trend Momentum.** Exits: stop the tighter of 1.5 x ATR and the swing low; half at +2 x ATR; trail 1.5 x ATR or exit when ADX falls below 20; -DI over +DI before the target exits; 20 sessions at most.
- **#15 Residual Momentum.** Exits: stop 2 x ATR; half at +2.5 x ATR; trail under the swing low; 30 sessions at most. Approximations: no sector index: the residual is taken against NIFTY 50 only; 'top quartile' is the pooled history of the research universe.
- **#16 Trend Template Fresh Pass.** Exits: stop the tighter of 1.5 x ATR and the SMA50; a third at +2 x ATR; trail under the swing low; exit when the template breaks; 40 sessions at most.
- **#17 Volume-Weighted Trend.** Exits: stop the tighter of 1.5 x ATR and the 21-day VWAP; half at +2 x ATR; trail 1.5 x ATR; two closes below the VWAP exit; 20 sessions at most.
- **#18 ROC Breakout.** Exits: stop the tighter of the prior 20-day high and 1.5 x ATR; half at +2 x ATR; trail under the swing low; exit when ROC(21) turns negative; 20 sessions at most.
- **#19 HHV Breakout (Turtle 20-day).** Exits: stop the tighter of the breakout bar's low and 2 x ATR; no target: trail 2 x ATR under the highest close, or a close below the 10-day low; 40 sessions at most.
- **#20 Frog in the Pan.** Exits: stop 2 x ATR; half at +2.5 x ATR; then a close below the EMA21 exits; a gap of more than 5% exits; 30 sessions at most. Approximations: 'lowest tercile within the momentum cohort' uses a fixed threshold from the pooled history.
- **#21 Proximity Pullback.** Exits: stop the tighter of the pullback low and 1.5 x ATR; half at the prior high, the rest at twice the pullback depth above the entry; trail 1.5 x ATR; 15 sessions at most.
- **#22 RSI(2) Reversion.** Exits: stop 2 x ATR; exit on the close when RSI(2) rises above 70 or after 5 sessions; a close below the SMA200 exits. Approximations: 'gapped down on news' is read as a gap down of 3% or more.
- **#23 Trend Pullback (RS 96+).** Exits: stop the tighter of 1.5 x ATR and the EMA20; half at +2 x ATR; trail under the swing low; two closes below the SMA50 exit; 20 sessions at most. Approximations: EasySwing's proprietary grade-A confluence filter is not public and is left out.

## Wider list (NIFTY200), same rules

| Strategy | Trades | Won | Avg R | PF |
|---|---|---|---|---|
| #09 Anchored VWAP Bounce | 5791 | 59% | +0.03 | 1.082 |
| #20 Frog in the Pan | 2943 | 49% | +0.12 | 1.236 |
| #15 Residual Momentum | 4977 | 48% | +0.11 | 1.203 |
| #12 Multi-Period Strength | 3709 | 48% | +0.13 | 1.27 |
| #22 RSI(2) Reversion | 14720 | 56% | -0.01 | 0.939 |
| #17 Volume-Weighted Trend | 8340 | 35% | +0.03 | 1.045 |
| #13 MA Stack Confluence | 5700 | 33% | +0.09 | 1.128 |
| #21 Proximity Pullback | 3718 | 45% | -0.02 | 0.951 |
| #16 Trend Template Fresh Pass | 1324 | 32% | +0.05 | 1.095 |
| #19 HHV Breakout (Turtle 20-day) | 4836 | 30% | +0.03 | 1.048 |
| #14 ADX Trend Momentum | 5161 | 43% | -0.03 | 0.948 |
| #18 ROC Breakout | 4278 | 30% | -0.04 | 0.947 |
| #03 EMA Crossover (9/21) | 330 | 49% | +0.11 | 1.217 |
| #23 Trend Pullback (RS 96+) | 1094 | 42% | +0.12 | 1.2 |
| #06 Power Earnings Gap | 125 | 46% | -0.01 | 0.97 |
| #04 RSI Pullback | 355 | 48% | +0.02 | 1.045 |
| #01 VCP (Volatility Contraction Pattern) | 309 | 43% | -0.04 | 0.933 |
| #08 Bull Flag | 388 | 37% | -0.14 | 0.758 |
| #10 Triple RSI Divergence | 169 | 48% | -0.05 | 0.887 |
| #07 Stage 2 Breakout (Weinstein) | 102 | 49% | +0.22 | 1.472 |
| #02 Cup and Handle | 140 | 34% | -0.13 | 0.806 |
| #11 Qullamaggie Breakout | 196 | 48% | +0.17 | 1.309 |

Reproduce: `python3 scripts/research_strategies.py --fetch --report docs/research/swing-strategies.md`.
