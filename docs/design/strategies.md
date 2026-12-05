# Researched swing strategies (added 2026-12-05)

The owner asked for the strategies of https://github.com/sofus-nl/swing-trading-strategies/tree/main/strategies to be
researched on NSE history (NIFTY 50 first), for the five most reliable to be applied to the swing search, and for each
pick to say whether the strategy has been reliable on that stock. This file is the contract; the numbers are in
[docs/research/swing-strategies.md](../research/swing-strategies.md).

## 1. Modules

- `nsetrader/strategies.py` (imports only `indicators`): the 23 strategies as causal rules on daily bars
  (`STRATEGIES`, slug -> `Strategy` with number, name, published rules, exits as tested, approximations), `Ctx`
  (the indicator arrays of one series; `index` = NIFTY 50), `signal(slug, ctx, i)`, the backtester
  (`simulate_trade`, `backtest`, `baseline`), `excursions` and the research file readers (`load_research`, `top5`,
  `record_for`). #05 VWAP Reclaim is `testable` False (intraday; free sources keep about 60 sessions of 5-minute
  bars). #23's proprietary "grade A" filter is left out.
- `scripts/research_strategies.py`: downloads ~12.5 years of daily bars (Moneycontrol, `.cache/strategy_series/`, never
  committed), builds the calibration, backtests every strategy and writes `nsetrader/data/strategy_research.json`
  (and the report with `--report`). Refresh yearly, like the excursion tables.
- `setups.py`: one swing detector per tested strategy, id `strat_<slug>` (`STRATEGY_DETECTORS`, `STRATEGY_SETUP_IDS`,
  `strategy_setup_id`, `is_strategy_setup`), label "Strategy #NN: Name". `detect_swing_at(daily, i, index=None,
  setup_ids=None)`: `setup_ids` None keeps the classic set exactly as before; `history()` resolves `strat_*` ids.

## 2. Rules

- **No look-ahead.** A rule at bar i reads bars <= i only (tests: the same Signal on the series cut at i, the same
  Setup from the detector).
- **RS rank** (IBD style) = the percentile of the stock's 12-month weighted return relative to NIFTY 50 (0.4 x 3m +
  0.2 x 6m + 0.2 x 9m + 0.2 x 12m) inside the pooled history of the research list (`calibration.rs_grid`, 101
  points), so a single stock can be ranked. Without NIFTY 50 data the RS rules fail (no signal).
- **Backtest.** Enter at the next session's open; exits by the strategy's own rules (stop = the tighter of its ATR
  stop and its structural stop, never closer than 0.5 x ATR; first target and the share sold there; second target or
  trailing stop; its close-based exits; a time limit). A bar opening through the stop exits at the open; a bar
  touching both the stop and a target is the stop; close-based exits fill at that close. Charges 0.25% of the entry
  per round trip. R = profit / initial risk, after charges. One trade at a time per stock and strategy.
- **Reliability and the top five.** On today's NIFTY 50: a strategy qualifies with at least 100 trades, a positive
  average R both before and from 2021-01-01 and a higher average R than random entry with the same exits (every 5th
  session, the strategy's median stop and target distances in ATR). Qualifiers rank by the lower bound of the 95%
  interval of the average R (calendar months resampled). If fewer than five qualify, the rest are filled in the same
  order (`top5_filled`) and every pick from a filler says so.
- **In the picker** a strategy setup enters at market near the signal close (valid 2 sessions), its stop is the
  strategy's own stop clamped like every swing stop ([0.5 x ATR, min(3 x ATR, 10%)]), the strategy's targets are
  chart-target candidates, the target is the user's %. Simulation, analogs, sizing, eligibility and ranking are the
  same as for every setup (DESIGN §5).

## 3. The per-stock record

`strategies.record_for(slug, symbol, target_pct, sessions)` counts the strategy's past signals on that stock (since
2015, the research list = today's NIFTY 200 with 300+ sessions): with its own exits (trades, wins, average R), and for
the user's target: how many reached +target_pct before the strategy's stop within the largest research horizon not
above the period (`HORIZONS` 1, 2, 3, 5, 10, 15, 21, 42, 63, 126 sessions); a bar touching the stop ends the count.
Verdict: `reliable` (8+ signals and at least half reached the target first), `unreliable`, `too_few` (under 8) or
`no_record` (not in the research list). It is a count of what happened, **never a probability**; it never changes a
probability, a score, the eligibility or the ranking. Survivorship (today's members only) is stated in its note.

## 4. Contracts

- `picker.pick(..., strategy_set=None)`: `"top5"` (the default for swing) runs the five strategies of
  `strategies.top5()` as the setups, `"classic"` the classic swing setups, `"both"` all of them; intraday ignores it.
  `picker.parse_strategy_set`. Without the research file `"top5"` falls back to the classic setups with a warning.
- Result: `inputs.strategy_set`, `inputs.strategy_set_used`; `strategies` {enabled, set, set_label, top5 [{slug,
  number, name, source, trades, win_rate, avg_r, ci95_avg_r, random_entry_avg_r, qualifies, filled}], reliable_picks,
  research {built, from, to, report, source}, note} (intraday: {enabled: false, reason}).
- Pick: `strategy` (null for a classic setup) {slug, number, name, source, top5_rank, research_rank, filled, rules,
  exits, approx, stop_rule, stop_rule_price, research {trades, win_rate, avg_r, profit_factor, ci95_avg_r,
  random_entry_avg_r, edge, qualifies, since, to}, own_exits, target_record {target_pct, sessions, sessions_used, n,
  hits, hit_rate, nifty50_n, nifty50_hits, nifty50_hit_rate, verdict, label}, verdict, reliable, label, window,
  summary, note}. An `unreliable` record and a filler add a pick warning. `Setup.meta.strategy` carries the rule's
  numbers.
- CLI `pick --strategies top5|classic|both`; `POST /api/pick` body `strategies` (optional, default top5; 400 field
  `strategies` otherwise).
- UI (the owner's call, 2026-12-05: the UI keeps its existing format, no new controls or sections). The web form sends
  no `strategies`, so swing searches run the top five. The strategy reaches the page through fields it already shows:
  the setup label ("Strategy #13: MA Stack Confluence"), a "Strategy record" row in `signals` (the "Why this stock"
  checklist; ok = reliable, the value starts RELIABLE / NOT RELIABLE / TOO FEW TO JUDGE / NO RECORD), a "Strategy
  research: ..." sentence in `reasons` ("In plain words") and the pick `warnings`.
- Tests: `tests/test_strategies.py`. The classic-setup suites (`test_picker`, `test_picker_smc`, `test_livecheck`)
  pin `strategy_set="classic"`.
