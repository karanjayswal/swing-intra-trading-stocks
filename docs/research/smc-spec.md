# Smart Money Concepts (SMC): specification, calibration and evidence

Research note for the stock-details tab (type a name, get technical + SMC + fundamental + news analysis
and upside probabilities). Written 2026-11-24 (IST). Scope: the **SMC part of the technical analysis**:
exact, look-ahead-free rules, calibrated parameters, a JSON state and model features, how to draw it on
the existing Lightweight Charts v4.2.3 chart, and a measured answer to "does it predict anything?".

Companion code: [`smc_prototype.py`](smc_prototype.py), a stdlib reference engine that runs on
`tests/fixtures/market` and reproduces every number in this note:

```sh
python3 docs/research/smc_prototype.py selftest                 # no look-ahead (prints OK), ~2 s
python3 docs/research/smc_prototype.py state RELIANCE.NS        # the §8 state of the last bar (add --asof 2026-11-11)
python3 docs/research/smc_prototype.py mtf RELIANCE.NS          # daily + 60m + 15m, combined bias
python3 docs/research/smc_prototype.py drawables RELIANCE.NS    # the §9 chart JSON
python3 docs/research/smc_prototype.py counts --interval 1d [--grid]     # §11 calibration (also 60m, 15m)
python3 docs/research/smc_prototype.py evidence --split --nifty         # §10.3 daily study, ~10 s
python3 docs/research/smc_prototype.py evidence-intraday                # §10.3 15m and 60m study, ~30 s
python3 docs/research/smc_prototype.py evidence-levels --interval 1d    # §10.4 level tests (also 60m, 15m)
python3 docs/research/smc_prototype.py timing                           # §3.1, §4, §5 lags, sweep share, FVG touch speed
python3 docs/research/smc_prototype.py examples                         # §12 swing breaks and major sweeps
```

> Educational tool, not investment advice. SMC is a discretionary charting vocabulary; nothing here
> shows it predicts NSE prices, and §10 measures that it did not on our data.

## 0. Summary for the builder

1. **Build it as a descriptive layer.** Every SMC element below is defined mechanically, known only
   from the bar that confirms it, and drawable. The engine is a bar-by-bar state machine
   (`Engine.step(i)` reads bars `0..i` only). Running it on `series.upto(i)` gives exactly the same
   events and state as the full run stopped at `i`. `selftest` checks this on daily, 60m and 15m data,
   and checks that the pivots equal `nsetrader.indicators.swing_points`.
2. **Calibrated parameters** (§11, from event counts and chart readability only, never from forward
   returns). Daily: internal pivots 3 bars each side, swing pivots 10. 60m: 2 and 7. 15m: 3 and 10.
   Equal levels within 0.10 x ATR(14). FVG at least 0.10 x ATR. Displacement is a candle of at least
   1.5 x ATR, or an FVG, within 3 bars of the OB candle. OB height is capped at 2 x ATR. Zones expire
   after 250 daily bars. Per NIFTY 50 stock and year this gives about 3 swing CHoCH, 3 swing BOS,
   16 internal breaks, 12 order blocks, 46 FVGs, 2 equal-high/low pools and 18 liquidity sweeps
   (6 of them of equal or swing pools).
3. **Breaks are close-based.** When a level is first traded through, the bar closes back inside 49% of
   the time on daily bars (44-46% intraday, §3.1). A wick-based rule would therefore label half of all
   sweeps as breaks of structure.
4. **Evidence (§10): no SMC element moved the odds beyond chance.** On 50 NIFTY 50 stocks, daily
   (21,499 stock-days, Feb 2025 - Nov 2026), we tested 31 pre-declared events and states against
   same-stock base rates over 5 sessions (direction, +3% / +5% / +1 ATR run-up, -1 ATR draw-down, beat
   NIFTY). Week-block bootstrap CIs excluded zero in **8 of 186 cells, fewer than the 9 that chance
   alone gives**. The few "significant" cells flip sign between the two years. Examples:
   - Major sell-side sweep: 65.9% up in year 1, 43.5% in year 2.
   - First touch of a bullish swing OB: 64.2% up, then 36.2%.

   On 15m, structure breaks are followed by larger moves in both directions (volatility, not
   direction). Sell-side sweeps are followed by slightly *more* downside (55.8% vs 51.5% reach -1 ATR),
   the opposite of the stop-hunt-reversal story. Two 2026 working papers on FX and gold reach the same
   conclusions (§10.1). Level tests (§10.4): liquidity pools are reached no more often than any level
   at the same distance, and OB and FVG zones hold no better. The two exceptions are both on 60m only
   (equal highs as a magnet, FVG hold), as many as chance gives in 27 tests. They are candidates to
   re-test, not findings.
5. **So the probability model must not hard-code SMC boosts.** The headline "+5% in 1 week with N%
   probability" should come from the existing simulation (`simulate.first_passage`, blended with
   analogs). SMC features (§8.2) may enter a calibrated model only if they improve out-of-sample
   Brier score / log loss in walk-forward tests (§10.5). Until then their weight is zero. The UI says
   so in one line.

## 1. Conventions

| item | rule |
| --- | --- |
| bars | `nsetrader.data.Series` (split/bonus adjusted Moneycontrol bars; DESIGN §4.4). Daily `1d`; intraday `15m` and `60m` (the data layer builds 60m from 15m, buckets from 09:15: 09:15, 10:15 ... 15:15) |
| completed bars only | drop the last bar when `series.last_bar_complete` is False. Every event is stamped with the index `i` of the bar whose **close** confirms it (daily: after 15:30 IST; intraday: at bar end) |
| ATR | `indicators.atr(h, l, c, 14)` (Wilder, causal). A threshold at bar `i` uses `atr[i]`; a displacement candle `b` uses `atr[b-1]` |
| units | every tolerance is a multiple of ATR(14) of the same timeframe, so one parameter set fits ₹100 and ₹10,000 stocks |
| direction | `dir = +1` bullish, `-1` bearish; all rules below are written for the bullish side, the bearish side is the mirror (swap high/low, `>`/`<`, max/min) |
| time in output | ISO for the state (`2026-11-11`, `2026-03-23 10:30` IST); chart JSON uses the chart's own format (§9.2) |
| no look-ahead | `Engine` keeps every object with its confirmation index; nothing is revised after the fact. A pivot drawn at bar `j` is *known* at `j + L` |

## 2. Swing points and market structure

### 2.1 Pivots (two lengths)

A pivot high at bar `j` with length `L`:
`h[j] > max(h[j-L .. j-1])` **and** `h[j] >= max(h[j+1 .. j+L])`; pivot low mirrored
(`<` left, `<=` right). It is confirmed (known) at bar `j + L`. This is exactly
`indicators.swing_points(values, L, L, kind)` (strict on the left, so a flat top is one pivot at its
first bar), and the prototype asserts the equality.

| level | role | 1d | 60m | 15m |
| --- | --- | --- | --- | --- |
| internal | short-term structure, liquidity pools, inducement | L = 3 (known 3 sessions later) | 2 | 3 (45 min later) |
| swing | the bias, dealing range, swing OBs | L = 10 (two trading weeks) | 7 (about one session) | 10 (2.5 h) |

Edge cases:

- **Warm-up:** pivots need `2L + 1` bars; ATR needs 14.
- **Outside bars:** one bar can be both a pivot high and a pivot low; both are recorded.
- **Consecutive pivots:** symmetric pivots can give two highs in a row with no low between. Nothing is
  merged. The latest pivot becomes the reference level, and its label compares it with the previous
  high. So in a downtrend the last lower high is the CHoCH level.
- **Breaks inside the confirmation window cannot happen:** a confirmed pivot high is at least every
  high in its right window, hence every close in it. So a pivot is always unbroken when confirmed.
- **Gaps and holidays:** structure runs on bars, not calendar days. Intraday structure is not reset
  each session (an overnight gap is just a bar).

### 2.2 Labels and trend

- Each new pivot high is labelled `HH` if above the previous pivot high of the same level, else `LH`;
  lows are `HL` / `LL`. The first pivot has no label. Labels are cosmetic; the trend comes from breaks.
- `trend` per level: `0` until the first break, then `+1` after a bullish break and `-1` after a
  bearish one. The **bias** of a timeframe is the swing-level trend; the internal trend is secondary.

## 3. Break of Structure (BOS) and Change of Character (CHoCH)

**Rule (close-based).** At bar `i`, take the latest confirmed pivot high of a level that is not yet
broken. If `c[i] > level`, that is a bullish break: `CHoCH` if the level's trend was `-1`, else `BOS`
(the very first break of a series is a `BOS` flagged `first: true` and is left out of statistics). Set
`trend = +1`. Each pivot is broken at most once. The confirming bar is `i`; the line runs from the pivot
bar `j` to `i` at the pivot price.

- **Swing and internal at once:** when an internal break and a swing break hit the same pivot bar on
  the same bar (165 times in 100 stock-years), only the swing one is reported (`dup_of_swing`).
- **Gaps:** a gap that opens above the level counts at that bar's close. There is no minimum break
  margin. RELIANCE's 11 Nov 2026 CHoCH cleared ₹1,333.00 by ₹2.40 (0.08 ATR). An optional
  `break_min_atr` is easy to add, but not calibrated.
- **One direction per bar:** both directions cannot break on the same bar. A live low above a live
  high would need closes above that high, which would already have broken it.

### 3.1 Why close-based

1. SMC's own vocabulary needs it. A *sweep* is "wick beyond, close back inside" (§6); if a wick broke
   structure, every sweep would also be a BOS. In our data the first trade through a pool level closed
   back inside **49% of 3,952 times (daily), 44% of 5,466 (60m), 46% of 14,452 (15m)** (the
   prototype's `timing` command counts `Engine.pools` ending `swept` against `taken`).
2. The reference Python implementation defaults to it: the `smartmoneyconcepts` package (v0.0.27 on
   PyPI) has `bos_choch(..., close_break=True)`.
3. The daily close is NSE's official closing price (for F&O stocks the closing-auction price since
   2026-08-03, DESIGN §3), the print a daily decision rule should use. An intraday wick can be one
   tick of noise.

How long a break takes (median bars from the pivot bar to its break): daily swing 20 (IQR 15-28),
internal 6; 60m swing 15, internal 5; 15m swing 21, internal 7.

Note on the `smartmoneyconcepts` package (read 2026-11-24 via the jsDelivr GitHub mirror,
`smartmoneyconcepts/smc.py`). It suits charting, not backtests:

- `swing_highs_lows` uses a centred window (`shift(-(swing_length // 2))`).
- `bos_choch` matches 4-pivot patterns, stamps the event at the pivot, and deletes events using later
  bars.
- `liquidity` sets its tolerance from the whole data set's high-low range.

All three use future data. Our engine does none of this.

## 4. Order blocks (OB)

**Trigger:** every reported BOS/CHoCH (swing or internal) at bar `i`, breaking the pivot at bar `j`.

1. **Origin bar `m`** is the lowest low in `[j+1, i-1]` (bullish; latest bar on ties), where the
   impulse started.
2. **OB candle `k`** is the latest down-close candle (`c < o`) in `[m-3, m+1]` within `[j+1, i-1]`.
   Intraday, `k` must be in the same session as `m`. If none qualifies, `k = m`.
3. **Zone:** `bottom = l[m]` (the leg's low), `top = h[k]`. If `top - bottom > 2 x ATR`, `top` is the
   OB candle's body top (`max(o[k], c[k])`). If that is still too tall, `top = bottom + 2 x ATR`
   (`fit` = `range` | `body` | `capped`). The midpoint ("mean threshold") is drawn dotted.
4. **Displacement (required):** within bars `k+1 .. min(i, k+3)` there must be a candle closing in the
   break direction with range at least `1.5 x atr[b-1]`, **or** a 3-bar gap of at least `0.10 x ATR`
   whose middle candle lies in that window (`displacement` = `range` | `fvg`). Without displacement
   there is no OB. The break still counts and still sets the dealing range. With these settings 57.5%
   of daily OB candidates qualify (55% 60m, 53% 15m); see §11.
5. **One zone per candle:** if a live OB already has the same `(dir, k, m)`, it is reused and promoted
   to `scope = swing` when the new break is a swing break.

**Why full range, not body.**

- The OB's invalidation (a close below `bottom`) is then the leg's low. That is the structural stop
  the engine already uses (`setups`: structure minus 0.25 ATR, DESIGN §4.6), so an OB and a stop agree.
- The wick of the OB candle is where the pre-impulse orders traded; a body-only zone often misses the
  first touch by a few ticks.
- Bodies are used only when the range is unusable (more than 2 ATR). The measured height is median
  1.03 ATR, p90 1.78 ATR (daily). The body rule applies to 2.0% of daily OBs and the cap to 5.4%
  (60m 2.0% / 2.7%, 15m 4.0% / 5.5%).

**Lifecycle** (bars after `i` only; `ob_touch`, `ob_break` events):

| status | entered when (bullish) | means |
| --- | --- | --- |
| `fresh` | created at the close of the break bar `i` | unmitigated |
| `mitigated` | first bar `b > i` with `l[b] <= top` (event `ob_touch`, `held = c[b] >= bottom`) | tested; still valid |
| `breaker` | a close `c[b] < bottom` (event `ob_break`), from `fresh` or `mitigated` | invalidated; acts as a **bearish breaker block** (resistance) with the same zone |
| `breaker_failed` | while a breaker, a close `c[b] > top` | gone |
| `expired` | more than `max_age` bars after creation (daily 250, 60m 140, 15m 250) | gone |

A touch and a break can happen on the same bar (both events fire). Timing: an OB is known a median 4
bars after its candle (daily; IQR 3-6); its first touch comes a median 9 bars after that (IQR 3-27).

## 5. Fair Value Gaps (FVG, imbalance)

- **Bullish FVG at bar `i`:** `l[i] > h[i-2]`, `c[i-1] > h[i-2]` (the middle candle closes above the
  gap), and `l[i] - h[i-2] >= 0.10 x atr[i]`. Zone `[h[i-2], l[i]]`, drawn from the middle candle
  `i-1`, known at the close of `i`. Bearish mirrored.
- **Intraday:** the three bars must be in one session. An overnight gap is an opening gap, not an FVG.
- **Fill:** `fill = max penetration / size` (0..1). `open` becomes `partial` (any trade into the zone;
  first one fires `fvg_touch`), then `filled` (a wick reaches the far side; the box is done), or
  `inverse` (a close beyond the far side; event `fvg_invert`). An inverse FVG is an **IFVG** of the
  other side (a filled-through bullish gap becomes resistance) until a close back beyond its other
  edge (`inverse_failed`).
- **Consecutive same-side FVGs** are kept separate. The `smartmoneyconcepts` option `join_consecutive`
  can merge them for display.
- **Minimum size is only a clutter control.** Touch speed does not depend on gap size: on daily bars
  43-47% are touched the next bar and 68-74% within 5 bars in every size bucket from 0 to 1 ATR (39%
  and 65% above 1 ATR), and 92-96% are touched eventually. 60m and 15m are the same (the `timing`
  command, every gap with minimum 0). Nearly every gap gets visited, which is why "FVGs get filled"
  sounds true and predicts nothing.

## 6. Liquidity

- **Pools:** every confirmed *internal* pivot high is a buy-side liquidity pool (BSL; stops of shorts
  and breakout buys sit above it); every internal pivot low is sell-side (SSL). A pool is flagged
  `swing` when the same bar is also a swing pivot.
- **Equal highs / lows (EQH/EQL):** when a new internal pivot is within `0.10 x ATR` of an active
  same-side pool whose last pivot is at most `eq_max_bars` earlier (daily 60, 60m 70, 15m 100), it
  joins that pool: `count + 1`, level = the higher high (BSL) or the lower low (SSL), event `eq`. An
  active pool has by definition not been traded through, so "no trade beyond in between" holds.
  Known at the second pivot's confirmation.
- **Sweep / stop hunt:** the first bar after a pool's confirmation with `h[b] > level` (BSL) and
  `c[b] <= level` sweeps it (`swept`, event `sweep`, bearish signal); `c[b] > level` takes it instead
  (`taken`, a run). Either way the pool is gone. One `sweep` event per bar and side lists every pool
  swept, names the most significant (`equal`, then `swing`, then the farthest), and sets
  `major = any(equal or swing)` and `depth_atr`. SSL mirrored (bullish signal).
- **Inducement (IDM):** after a swing break, the first internal pivot against it (bullish: the first
  internal low confirmed after the break) is the inducement. It is `taken` when price trades through
  it (event `idm_taken`). It is reported only; we did not test it (3.7 events per stock-year).
- **Edge cases:**
  - One bar can sweep one pool and break structure at another. RELIANCE on 11 Nov 2026 swept the
    ₹1,345.90 BSL and closed above the ₹1,333.00 swing high (§12.1). The state reports both; the UI
    shows both markers. No precedence is invented.
  - Two-bar sweeps (close beyond, next bar back inside) are not modelled.

## 7. Premium, discount, equilibrium, OTE

- **Dealing range** comes from the latest swing break. Bullish: `low = l[m]` (the origin of the leg
  that broke structure, the "strong low"); `high` = the highest high from `m` to the break, then
  trailing (it extends with every new high while the range is current). Bearish mirrored. A new swing
  break replaces the range.
- `position = (close - low) / (high - low)`. `discount` below 0.5, `premium` above,
  `equilibrium` within 0.45-0.55; `below range` / `above range` when outside 0..1 (the strong low
  broke; a swing CHoCH usually follows).
- **OTE (optimal trade entry)** is a 62%-79% retracement of the leg: `high - 0.79 x span .. high -
  0.62 x span` (positions 0.21-0.38), with a sweet spot at 70.5%. A long-only tool shows OTE only for
  a bullish range. For a bearish range it says "price in the premium of a down leg".

## 8. Multi-timeframe and the compact state

### 8.1 Timeframes and combination

| timeframe | data call (nsetrader.data) | lookback | role |
| --- | --- | --- | --- |
| 1d | `get_series(sym, "1d", 730)` | 2 years (495 bars) | bias, dealing range, swing OBs, liquidity targets |
| 60m | `get_series(sym, "60m", 120)` (built from 15m) | ~80 sessions | refinement, intermediate structure |
| 15m | `get_series(sym, "15m", 60)` | ~40 sessions (Moneycontrol keeps one year) | entry-timing context, sweeps of the day |

- **No look-ahead across timeframes.** At an intraday time `t`:
  - The daily state comes from the last completed daily bar, i.e. the previous session. Never
    today's forming daily bar.
  - 60m and 15m states use only bars ended by `t`.
  - The fixture provider already enforces this with `NSETRADER_NOW`.
- **60m bars:** buckets start 09:15. The 15:15 bucket is 15 minutes long. On closing-auction sessions
  (2026-08-03 to 2026-12-04) the last bucket is 14:15-15:15 (5-minute bars end 15:10). ATR barely
  notices.
- **Combined bias:** `score = 0.5 x bias_1d + 0.3 x bias_60m + 0.2 x bias_15m` (each -1/0/+1).
  - Label `aligned` when all three are equal and non-zero.
  - Otherwise the daily sign leads, with wording such as "bullish daily, lower timeframes pulling
    back" (`combine_bias`).
  - Example, RELIANCE on 23 Nov 2026: 1d +1, 60m +1, 15m -1, so score 0.60, "bullish".
  - Our data does **not** show that alignment helps. A 15m swing bullish CHoCH with a bullish daily
    bias reached +1 ATR 50.3% of the time against a 50.9% matched base; against a non-bullish daily
    bias, 56.5% against 49.3% (§10.3).

### 8.2 State JSON (per timeframe; `Engine.state()`)

```json
{"interval": "1d", "as_of": "2026-11-23", "close": 1351.0, "atr": 29.68,
 "bias": 1, "internal_trend": 1,
 "last_swing_break": {"kind": "CHoCH", "dir": 1, "level": 1333.0, "time": "2026-11-11",
                      "pivot_time": "2026-09-04", "bars_ago": 8, "scope": "swing"},
 "last_internal_break": {"kind": "CHoCH", "dir": 1, "level": 1234.3, "time": "2026-11-02", ...},
 "swing_high": {"level": 1333.0, "time": "2026-09-04", "confirmed_time": "2026-09-21", "label": "LH", "broken": true},
 "swing_low":  {"level": 1152.5, "time": "2026-10-30", "confirmed_time": "2026-11-16", "label": "HL", "broken": false},
 "dealing_range": {"dir": 1, "low": 1152.2, "high": 1390.0, "low_time": "2026-10-13", "high_time": "2026-11-23",
                   "equilibrium": 1271.1, "position": 0.836, "zone": "premium", "ote": [1202.14, 1242.56], "in_ote": false},
 "bull_ob":  [{"kind": "ob", "dir": 1, "scope": "swing", "top": 1185.5, "bottom": 1152.2, "from_time": "2026-10-12",
               "created_time": "2026-11-11", "status": "fresh", "dist_atr": -5.58, "inside": false}, ...],
 "bear_ob":  [...], "breaker_above": [...], "breaker_below": [...],
 "bull_fvg": [{"kind": "fvg", "top": 1327.0, "bottom": 1320.0, "status": "partial", "fill": 0.43, "dist_atr": -0.81, ...}],
 "bear_fvg": [{"top": 1417.5, "bottom": 1393.5, "status": "open", "dist_atr": 1.43, ...}],
 "bsl": [{"side": "bsl", "level": 1473.4, "kind": "swing", "count": 1, "from_time": "2026-05-05", "dist_atr": 4.12}, ...],
 "ssl": [{"side": "ssl", "level": 1152.2, "kind": "equal", "count": 2, "from_time": "2026-10-13", "dist_atr": -6.7}],
 "recent_sweep": {"side": "bsl", "level": 1371.1, "time": "2026-11-17", "bars_ago": 4, "major": false, "depth_atr": 0.1},
 "inducement": null,
 "features": {...}}
```

- **Lists:** nearest first, at most 3. `bull_ob` / `bull_fvg` are live zones at or below the close
  (their bottom at or below it); `bear_*` are at or above it. `dist_atr` is signed (level minus close,
  in ATR).
- **Pool kind:** `equal` (count >= 2), `swing` or `internal`.
- **Plain-language line for the UI** (rupees, dates as the UI writes them): "Daily structure bullish
  since Wed 11 Nov (CHoCH above ₹1,333.00). ₹1,351.00 is in the premium half of the ₹1,152.20 -
  ₹1,390.00 range. Nearest bullish order block ₹1,152.20 - ₹1,185.50 (5.6 ATR below). Liquidity
  below: equal lows ₹1,152.20. Above: ₹1,473.40. Buy-side ₹1,371.10 swept Tue 17 Nov." Then the
  honest line: "SMC levels are descriptive: in our test on NIFTY 50 stocks (2025-26) none of them
  changed the 1-week odds by more than chance."

### 8.3 Features for a probability model (`features()`)

| feature | definition |
| --- | --- |
| `smc_bias`, `smc_internal_trend` | swing / internal trend, -1/0/+1 |
| `smc_swing_break_dir`, `smc_swing_break_is_choch`, `smc_bars_since_swing_break` | last swing break |
| `smc_internal_break_dir`, `smc_internal_break_is_choch`, `smc_bars_since_internal_break` | last internal break |
| `smc_range_position` | position in the dealing range (0 = strong low, 1 = high; can be < 0 or > 1) |
| `smc_in_discount`, `smc_in_ote` | 0/1 |
| `smc_dist_bull_ob_atr`, `smc_in_bull_ob`, `smc_dist_bear_ob_atr` | distance (ATR, capped at 10) to the nearest live bullish OB below / bearish OB above; inside flag |
| `smc_dist_bull_fvg_atr`, `smc_dist_bear_fvg_atr` | same for FVGs |
| `smc_dist_bsl_atr`, `smc_dist_ssl_atr`, `smc_bsl_is_equal` | nearest pools above / below |
| `smc_ssl_swept_recent`, `smc_bsl_swept_recent` | a sweep within `sweep_recent` bars (daily 5) |
| `smc_inducement_taken` | 0/1 |
| MTF | the same set from 60m and 15m prefixed `h1_` / `m15_`, plus `combine_bias()["score"]` |

Use them as **candidate** inputs (§10.5). The trend features (`smc_bias`, `smc_internal_trend`)
behave mainly as volatility proxies: bearish structure goes with larger moves both ways (§10.3), and
ATR already carries that.

## 9. Drawing on the chart (Lightweight Charts v4.2.3, vendored)

### 9.1 API used (checked in `app/static/vendor/lightweight-charts.standalone.production.js`)

| API | how it is used |
| --- | --- |
| `series.attachPrimitive(p)` / `detachPrimitive(p)` | one overlay primitive per chart on the candlestick series; the library calls `p.attached({chart, series, requestUpdate})`, `p.detached()` |
| primitive `updateAllViews()`, `paneViews()` | each pane view has `zOrder()` (`"bottom"` / `"normal"` / `"top"`) and `renderer()` returning `{draw(target), drawBackground?(target)}` |
| `target.useBitmapCoordinateSpace(({context, bitmapSize, horizontalPixelRatio, verticalPixelRatio}) => ...)` | crisp drawing on HiDPI: multiply media coordinates by the ratios |
| `chart.timeScale().timeToCoordinate(time)` | x of a bar; returns `null` for a time not on the scale, so clip `from` to the first loaded bar |
| `chart.timeScale().width()` | the right edge, for zones that are still live (`to: null`) |
| `series.priceToCoordinate(price)` | y of a price (`null` before data) |
| `series.setMarkers([{time, position: "aboveBar"/"belowBar"/"inBar", shape: "arrowUp"/"arrowDown"/"circle"/"square", color, text}])` | sweeps; markers must be sorted by time |
| `series.createPriceLine({price, color, lineWidth, lineStyle, axisLabelVisible, title})` | optional axis tags for the nearest BSL/SSL; `lineStyle` 0 solid, 1 dotted, 2 dashed, 3 large dashed, 4 sparse dotted |

### 9.2 Chart JSON (`drawables(engine, bars=130)`)

Times use the server's convention (`app/server.py` `chart_from_series`): daily `"YYYY-MM-DD"`,
intraday `epoch + 19800` so IST wall-clock shows on the UTC axis (`lwc_time()`).

```json
{"interval": "1d", "as_of": "2026-11-23",
 "zones": [{"kind": "ob|breaker|fvg|ifvg", "dir": 1, "scope": "swing", "colour": "up|down",
            "top": 1185.5, "bottom": 1152.2, "mid": 1168.85, "from": "2026-10-12", "created": "2026-11-11",
            "to": null, "status": "fresh"}],
 "lines": [{"kind": "CHoCH", "scope": "swing", "dir": 1, "level": 1333.0, "from": "2026-09-04", "to": "2026-11-11"}],
 "liquidity": [{"side": "ssl", "level": 1152.2, "label": "EQL", "from": "2026-10-13", "to": null, "status": "active"},
               {"side": "bsl", "level": 1345.9, "label": "BSL", "from": "2026-07-20", "to": "2026-11-11", "status": "swept"}],
 "markers": [{"time": "2026-11-11", "side": "bsl", "major": true, "level": 1345.9, "text": "BSL swept"}],
 "pivots": [{"time": "2026-10-30", "price": 1152.5, "label": "HL", "kind": "low", "confirmed": "2026-11-16"}],
 "range": {"dir": 1, "low": 1152.2, "high": 1390.0, "equilibrium": 1271.1, "ote": [1202.14, 1242.56], "from": "2026-10-13"}}
```

Selection keeps the chart readable:

- **Zones:** live ones containing the close, plus the nearest 3 above and 3 below. A partly filled
  FVG is drawn only over its unfilled part.
- **Lines:** every BOS/CHoCH confirmed in the window.
- **Liquidity:** the nearest 3 active pools per side, plus equal or swing pools swept or taken in the
  window, drawn up to the bar that ended them.

On average a daily chart has 2.6 bullish and 1.7 bearish OBs, 3.7 and 2.6 FVGs, and 3.5 BSL and 4.4
SSL pools alive at once (§11).

### 9.3 How each element looks

| element | drawing | colour role (DESIGN §7 tokens) |
| --- | --- | --- |
| bullish OB / bearish breaker | filled box from `from` to `to` (or right edge), 1 px border; dashed border once mitigated; mean-threshold dotted line | `--up` border, `--up-wash` fill |
| bearish OB / bullish breaker | same | `--down`, `--down-wash` |
| FVG / IFVG | box, lighter than an OB (half the fill alpha), no border, from the middle candle | up / down by role |
| BOS / CHoCH | horizontal segment pivot bar to break bar at the level; swing 2 px solid, internal 1 px dashed; text "BOS" / "CHoCH" centred above (`zOrder` top) | `--up` bullish, `--down` bearish |
| liquidity pool | 1 px dashed line from the pivot to the right edge (or to the sweep bar); label "BSL" / "SSL" / "EQH" / "EQL" at the right | neutral `--ink-3` (not green/red: a pool is not a direction) |
| sweep | `setMarkers` arrow at the sweeping bar: SSL sweep `belowBar arrowUp` "SSL swept", BSL sweep `aboveBar arrowDown` "BSL swept" | `--ink-3` |
| swing labels | small text HH/HL/LH/LL at the pivot (top pane view) | `--ink-3` |
| dealing range | equilibrium as a dashed line from the range start; optional OTE band (bullish range only) as a 6% alpha box at the right 20% of the pane | `--ink-3`; OTE `--ink-3` at about 6% alpha (not `--accent`, which is the reserved blue) |

- **Blue stays reserved** for the entry line and actions (DESIGN §7).
- **Legend:** add one toggle button "SMC" and keep the dataviz cap of three coloured lines. SMC boxes
  sit behind the candles (`zOrder "bottom"`); labels sit on top.
- **Phones:** under 560 px wide, draw zones and lines but no text labels; put the plain-language line
  (§8.2) under the chart.
- **Table view:** the chart's table view lists the same objects with prices and dates, for screen
  readers.

A working primitive (about 90 lines, plain ES2020) is in Appendix A. It was syntax-checked with
JavaScriptCore (`jsc`, the DESIGN §2 tool) and exercised against a fake chart, series and canvas: two
pane views, bottom and top, drawing boxes, dashed lines and labels. Its shape:

```js
class SmcOverlay {
  constructor(data, colours) { this._data = data; this._c = colours; this._views = [new SmcPaneView(this, "bottom"), new SmcPaneView(this, "top")]; }
  attached({ chart, series, requestUpdate }) { this._chart = chart; this._series = series; this._req = requestUpdate; }
  detached() { this._chart = this._series = this._req = null; }
  setData(d) { this._data = d; if (this._req) this._req(); }
  updateAllViews() { this._views.forEach((v) => v.update()); }   // recompute x/y from timeToCoordinate / priceToCoordinate
  paneViews() { return this._views; }
}
class SmcPaneView {             // zOrder "bottom": zones + equilibrium; "top": BOS/CHoCH lines, pools, labels
  zOrder() { return this._layer; }
  renderer() { const items = this._items; return { draw(target) {
    target.useBitmapCoordinateSpace(({ context: ctx, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
      /* fillRect / strokeRect boxes; moveTo/lineTo lines with setLineDash; fillText labels */ }); } }; }
}
candles.attachPrimitive(new SmcOverlay(drawables, { up: tok("--up"), upWash: ..., down: tok("--down"), downWash: ..., neutral: tok("--ink-3") }));
candles.setMarkers(smcMarkers(drawables));
```

The overlay must be re-created on theme change, as the chart already is, and detached in
`destroyChart()`.

## 10. Evidence

### 10.1 What is known

- **The definitions come from retail education, not research.** The ideas come from the "Inner
  Circle Trader" (ICT) course material and retail forums. A widely used open implementation, LuxAlgo's
  "Smart Money Concepts (SMC)" TradingView indicator (published 11 Oct 2022; page read 2026-11-24),
  ends its own description with: *"These concepts, with or without this indicator do not guarantee a
  trader to be trading within the presence of institutional or 'bank-level' liquidity, there is no
  supporting data regarding the validity of these teachings."*
- **No peer-reviewed test exists.** A Crossref search on 2026-11-24 (generic query, no personal
  data) found no peer-reviewed article. It found two 2026 SSRN working papers, which are not
  peer-reviewed:
  - Mahadzva, S. (2026), *Smart Money or Costly Folklore? A Systematic Evaluation of ICT/Smart-Money-
    Concepts Trading Rules in G10 FX*, doi:10.2139/ssrn.7430998. Walk-forward, bootstrap, permutation
    and holdout tests on EURUSD, GBPUSD, AUDUSD and USDJPY intraday. They "find no evidence that
    ICT/SMC concepts work as literally taught". Liquidity sweeps "predict continuation, not the
    textbook reversal" (65 of 66 fold-selections). CHoCH+FVG reversals were better faded than traded.
  - Babayans, K. (2026), *Is There Timing in Smart Money? A Pre-Registered Decomposition of
    Structure-Based Intraday Trading Returns*, doi:10.2139/ssrn.7608245. Spot gold, 1-minute,
    2012-2026, every SMC signal paired with random entries sharing side, stop and target. "Timing
    contributes nothing"; what returns exist come from a slow trend filter and the exit rule.
- **Adjacent peer-reviewed work:**
  - Osler (2003), *Journal of Finance* 58(5) 1791-1819, doi:10.1111/1540-6261.00588 ("Currency Orders
    and Exchange Rate Dynamics: An Explanation for the Predictive Success of Technical Analysis"). In
    FX order books, take-profit orders cluster at round numbers and stop-loss orders just beyond them.
    That explains why trends tend to reverse at support/resistance and run faster once through it. It
    is the closest documented mechanism for "liquidity pools", but it is about round numbers, not
    swing pivots.
  - Lo, Mamaysky & Wang (2000), *JF* 55(4) 1705-1765, doi:10.1111/0022-1082.00265: algorithmic chart
    patterns carry some incremental information, small in size.
  - Sullivan, Timmermann & White (1999), *JF* 54(5) 1647-1691, doi:10.1111/0022-1082.00163, and
    Bajgrowicz & Scaillet (2012), *JFE* 106(3) 473-491, doi:10.1016/j.jfineco.2012.06.001: once data
    snooping and costs are accounted for, apparent technical-rule profits mostly vanish.
  - Park & Irwin (2007), *Journal of Economic Surveys* 21(4) 786-826,
    doi:10.1111/j.1467-6419.2007.00519.x: a survey with mixed, era-dependent results.
  - Short-term (1-week) return reversal in individual stocks: Jegadeesh (1990), *JF* 45(3) 881-898,
    doi:10.1111/j.1540-6261.1990.tb05110.x; Lehmann (1990), *QJE* 105(1), doi:10.2307/2937816. This
    is relevant to our "bullish BOS then underperform NIFTY" cell.

### 10.2 Our protocol

- **Data:** the 50 NIFTY 50 constituents, daily, 2024-11-21 .. 2026-11-23. Event bars run
  2025-02-14 .. 2026-11-16 after a 60-bar warm-up and the 5-session horizon (21,499 stock-days). The
  15 names with 5-minute bars, 2025-11-24 .. 2026-11-23, were resampled to 15m and 60m. All are
  `tests/fixtures/market`.
- **Events and metrics were declared before looking at outcomes.** Parameters come from §11 (counts
  only), so the study is not fitted to its own answer.
- **Outcome from the close of the event bar** (when it is first known):

  | metric | definition |
  | --- | --- |
  | `up5` | the close 5 sessions later is higher |
  | `hit3`, `hit5` | the highest high within 5 sessions is at least +3% / +5% (the user's "5% in a week") |
  | `up1atr`, `dn1atr` | a run-up / draw-down of at least 1 x ATR(14), the volatility-neutral pair |
  | `beat_nifty` | the 5-session return beats NIFTY 50's |

  Intraday: 15m uses 8 bars (2 h) inside the session with `hitA` +0.5% and `hitB` +1.0%; 60m uses 7
  bars (about one session, crossing the night) with +1% and +2%.
- **Base rate matched per event:**
  - Daily: the same stock's rate over all its bars, so a volatile stock with many FVGs cannot pose as
    an FVG effect.
  - Intraday: the same stock **and** the same time-of-day slot, because structure breaks cluster
    after the open when ranges are wide.
- **Uncertainty:** a 95% CI of mean(event - matched base) by block bootstrap over calendar weeks
  (Künsch 1989, *Annals of Statistics* 17(3) 1217-1241, doi:10.1214/aos/1176347265; 2,000 reps
  daily, 1,000 intraday). Resampling weeks keeps the cross-sectional correlation (one market fall
  sweeps many stocks' lows on the same day). We report how many cells exclude zero against the 5%
  expected by chance, and split the daily sample into its two years.

### 10.3 Results: events (rate %, matched base %, [95% CI of the difference, points]; * excludes 0)

**Daily, 5 sessions, 50 stocks** (pooled base: `up5` 50.6, `hit5` 16.1, `up1atr` 47.4, `dn1atr` 46.6,
`beat_nifty` 49.3):

| event | n | per stock-year (of 87.6 in the window) | up5 | hit5 (+5%) | up1atr | dn1atr | beat NIFTY |
| --- | --- | --- | --- | --- | --- | --- | --- |
| swing CHoCH bull | 150 | 1.71 | 56.7 / 50.5 [-2.0, +14.1] | 18.7 / 16.2 [-4.6, +10.0] | 51.3 / 47.2 [-6.0, +14.7] | 44.0 / 46.6 [-11.2, +6.7] | 44.7 / 49.2 [-11.9, +3.2] |
| swing BOS bull | 156 | 1.78 | 48.7 / 52.0 [-11.2, +5.5] | 14.7 / 17.1 [-8.1, +4.4] | 50.6 / 48.6 [-8.9, +12.0] | 46.2 / 45.7 [-8.6, +9.4] | 41.0 / 50.7 [-16.5, -2.7]* |
| internal CHoCH bull | 387 | 4.42 | 53.7 / 50.5 [-4.8, +10.3] | 21.2 / 15.8 [-1.3, +11.9] | 52.7 / 47.2 [-2.9, +12.5] | 41.3 / 46.6 [-12.2, +2.4] | 46.3 / 49.3 [-8.8, +2.5] |
| internal BOS bull | 341 | 3.89 | 49.3 / 51.6 [-9.8, +5.1] | 15.2 / 16.7 [-5.7, +2.9] | 50.4 / 48.2 [-5.9, +10.6] | 48.4 / 45.9 [-5.6, +10.6] | 42.8 / 50.3 [-13.0, -2.2]* |
| swing CHoCH bear | 143 | 1.63 | 48.3 / 50.7 [-9.6, +5.2] | 11.2 / 16.1 [-10.4, +1.8] | 42.0 / 47.3 [-14.4, +3.6] | 52.4 / 46.4 [-3.9, +15.8] | 51.0 / 49.4 [-6.6, +10.3] |
| sweep of sell-side liquidity | 801 | 9.14 | 52.3 / 50.4 [-4.9, +8.7] | 18.6 / 15.9 [-2.6, +9.0] | 49.6 / 47.1 [-2.8, +7.9] | 50.2 / 46.8 [-2.8, +9.3] | 52.8 / 49.2 [-0.6, +7.4] |
| ... of a major pool (equal or swing) | 276 | 3.15 | 50.4 / 50.1 [-7.2, +8.6] | 18.1 / 16.0 [-4.3, +9.4] | 48.6 / 46.9 [-5.7, +8.4] | 52.2 / 47.2 [-3.7, +12.4] | 51.1 / 48.7 [-3.8, +9.4] |
| sweep of buy-side liquidity | 816 | 9.31 | 52.0 / 51.0 [-4.0, +5.8] | 17.2 / 16.2 [-2.9, +5.1] | 49.4 / 47.7 [-3.3, +6.3] | 46.8 / 46.4 [-4.6, +5.9] | 50.1 / 49.7 [-3.0, +3.9] |
| SSL sweep, then internal CHoCH bull within 5 bars | 65 | 0.74 | 58.5 / 50.6 [-5.2, +21.3] | 20.0 / 15.9 [-5.2, +14.5] | 47.7 / 47.3 [-12.8, +13.0] | 36.9 / 46.8 [-23.0, +4.5] | 40.0 / 49.7 [-22.2, +4.0] |
| first touch, bullish swing OB | 147 | 1.68 | 46.3 / 50.7 [-14.1, +6.0] | 19.0 / 15.8 [-4.5, +12.6] | 53.1 / 47.4 [-3.8, +15.4] | 50.3 / 46.4 [-6.6, +15.2] | 46.9 / 49.4 [-13.2, +8.3] |
| first touch, bullish internal OB | 324 | 3.70 | 52.2 / 50.5 [-7.6, +11.0] | 18.8 / 16.0 [-3.5, +10.7] | 48.5 / 47.4 [-7.1, +9.7] | 48.5 / 46.6 [-7.1, +11.2] | 50.0 / 49.3 [-4.7, +6.6] |
| first touch, bullish OB in discount of a bullish range | 129 | 1.47 | 48.8 / 50.9 [-13.4, +10.0] | 24.0 / 15.8 [-1.2, +19.1] | 56.6 / 47.5 [-1.8, +20.2] | 48.8 / 46.3 [-8.9, +13.8] | 49.6 / 49.6 [-8.4, +8.7] |
| first touch, bullish FVG | 1856 | 21.2 | 52.0 / 50.9 [-3.2, +5.6] | 15.1 / 16.7 [-4.6, +2.0] | 48.3 / 47.7 [-3.6, +4.7] | 46.1 / 46.5 [-5.2, +4.4] | 51.1 / 49.7 [-1.1, +3.9] |
| state: bullish range, in discount (every bar) | 2352 | 26.9 | 50.7 / 51.2 [-5.9, +5.1] | 15.8 / 16.4 [-3.7, +3.0] | 48.1 / 47.8 [-4.4, +5.5] | 45.6 / 46.2 [-6.4, +4.7] | 47.6 / 49.8 [-5.7, +1.3] |
| state: bullish range, in OTE | 818 | 9.3 | 50.0 / 50.9 [-7.7, +6.4] | 15.0 / 16.6 [-5.2, +2.4] | 48.7 / 47.7 [-4.9, +7.3] | 43.9 / 46.2 [-9.6, +4.5] | 47.6 / 49.5 [-7.3, +3.4] |
| state: bullish range, in premium | 8637 | 98.6 | 49.5 / 51.4 [-5.5, +1.8] | 13.2 / 16.4 [-5.5, -0.7]* | 46.0 / 48.0 [-5.5, +1.8] | 47.1 / 46.1 [-3.2, +5.1] | 48.6 / 50.1 [-3.8, +0.7] |
| state: swing + internal both bullish | 7736 | 88.3 | 49.1 / 51.5 [-6.0, +1.4] | 13.4 / 16.7 [-5.7, -0.7]* | 45.9 / 48.1 [-5.5, +1.3] | 47.7 / 46.0 [-2.4, +5.7] | 48.5 / 50.2 [-3.9, +0.7] |

The full table (31 events x 6 metrics) is printed by `evidence`. In it, **8 of 186 cells exclude
zero, fewer than the 9 expected by chance.** The count comes from the same CIs as the table. The
excluded cells:

- Bullish BOS underperforms NIFTY over the next week (swing 41.0% vs 50.7%, internal 42.8% vs 50.3%).
  That fits the short-term reversal of individual stocks, not SMC.
- The "bullish range, premium" state (`hit3`, `hit5`) and the "swing + internal bullish" state
  (`hit5`) reach +3% / +5% less often. These are low-volatility regimes; the volatility-neutral
  `up1atr` / `dn1atr` cells are not significant.
- Internal BOS bear `hit5` (24.0% vs 16.3%), bearish internal OB touch `hit3`, and bearish FVG touch
  `beat_nifty` (lower).

**Stability: the same events, year 1 (event bars before 2025-11-24) against year 2:**

| event | year 1 up5 (n) | year 2 up5 (n) |
| --- | --- | --- |
| sweep of a major sell-side pool | 65.9 vs 53.3 base [+1.7, +24.6]* (85) | 43.5 vs 47.2 [-12.1, +6.4] (191) |
| first touch, bullish swing OB | 64.2 vs 52.7 [-3.5, +24.4] (53) | 36.2 vs 48.4 [-21.5, -0.1]* (94) |
| state: bullish range, discount | 59.8 vs 54.4 [-2.5, +13.3] (995) | 44.0 vs 48.5 [-11.3, +2.3] (1357) |
| swing CHoCH bull | 54.9 vs 53.3 (71) | 58.2 vs 48.2 [-3.3, +21.5] (79) |
| swing BOS bull, beat NIFTY | 34.1 vs 50.8 [-25.1, -9.4]* (88) | 50.0 vs 51.6 (68) |

Effects that flip sign between years are what noise and regime look like. Year 1 was a rising market
(base `up5` 53.8%) and year 2 a falling one (48.1%). Year 1 alone has 10 of 76 cells excluding zero
(about 4 by chance), mostly "bearish structure, then up": mean reversion in a rising market. Year 2
has 3 of 76. Only swing CHoCH bull keeps its sign in both years; with n = 150 its pooled CI still
includes zero.

**15m, 8 bars inside the session, 15 names** (base matched by stock and time slot; pooled `up5` 47.1,
`hitB` (+1%) 9.5, `up1atr` 45.3, `dn1atr` 49.5):

| event | n | up5 | hitB (+1% in 2 h) | up1atr | dn1atr |
| --- | --- | --- | --- | --- | --- |
| swing CHoCH bull | 444 | 50.9 / 48.0 [-2.2, +8.0] | 17.3 / 13.0 [+0.3, +8.9]* | 54.1 / 49.9 [-0.5, +8.3] | 54.7 / 52.7 [-3.9, +7.8] |
| swing CHoCH bear | 453 | 42.6 / 47.8 [-9.6, -0.4]* | 10.8 / 12.6 [-4.8, +1.3] | 47.7 / 49.2 [-6.2, +2.8] | 55.0 / 52.3 [-2.6, +7.7] |
| internal CHoCH bull | 1008 | 46.3 / 47.5 [-5.2, +2.6] | 13.8 / 12.3 [-1.2, +4.2] | 50.4 / 48.8 [-2.5, +5.3] | 53.3 / 52.4 [-3.2, +5.4] |
| swing CHoCH bull, daily bias bullish | 173 | 45.7 / 48.4 [-9.1, +4.2] | 12.7 / 13.9 [-5.8, +4.5] | 50.3 / 50.9 [-7.1, +4.8] | 60.1 / 53.4 [-2.3, +15.0] |
| swing CHoCH bull, daily bias not bullish | 271 | 54.2 / 47.7 [-1.1, +13.4] | 20.3 / 12.5 [+2.4, +13.6]* | 56.5 / 49.3 [+0.6, +12.9]* | 51.3 / 52.2 [-7.5, +5.9] |
| sweep of sell-side liquidity | 1981 | 45.1 / 47.6 [-4.9, -0.1]* | 9.8 / 11.3 [-3.2, +0.5] | 47.1 / 47.7 [-3.2, +2.0] | 55.8 / 51.5 [+1.5, +7.1]* |
| ... with daily bias bullish | 779 | 46.7 / 48.1 [-5.2, +2.2] | 8.5 / 12.0 [-5.4, -1.5]* | 48.7 / 48.1 [-3.1, +4.4] | 54.9 / 51.2 [+0.1, +7.7]* |
| sweep of buy-side liquidity | 1958 | 46.5 / 47.6 [-3.7, +1.6] | 11.5 / 11.7 [-2.2, +2.0] | 49.9 / 48.3 [-0.9, +4.1] | 52.2 / 51.8 [-2.2, +3.2] |
| first touch, bullish swing OB | 404 | 43.6 / 47.5 [-8.7, +1.0] | 13.6 / 12.9 [-2.3, +3.9] | 47.3 / 49.5 [-7.7, +2.6] | 56.2 / 52.9 [-2.6, +9.4] |
| first touch, bullish FVG | 3627 | 46.7 / 47.1 [-2.6, +1.7] | 10.4 / 10.1 [-1.3, +1.9] | 47.1 / 46.1 [-1.2, +3.1] | 49.8 / 50.4 [-2.9, +1.8] |

**13 of 115 15m cells exclude zero (about 6 by chance).** The pattern is not the SMC one:

- A swept sell-side level leads to slightly *more* downside. This is continuation, matching
  Mahadzva (2026).
- A bearish 15m CHoCH leads to slightly lower prices.
- Bullish 15m CHoCH work better *against* the daily bias than with it.

All these effects are 3-8 points on one year of 15 large caps. They are not usable before an
out-of-sample re-test.

**60m, 7 bars (about one session): 5 of 115 cells exclude zero (about 6 by chance).** Nothing there.

### 10.4 Results: do SMC levels behave differently from any level?

- **Magnet test:** from every bar whose nearest active pool is 0.25-3 ATR away, is it reached within
  the horizon more often than the same stock reaches the same ATR distance from any bar?
- **Hold test:** at the first touch of a bullish OB or FVG (close still above its bottom), does price
  avoid a close below the bottom more often than the same stock avoids a close that many ATR lower
  from any bar?

| test (rate / distance-matched base, [95% CI]) | daily, 5 sessions | 60m, 7 bars | 15m, 8 bars |
| --- | --- | --- | --- |
| nearest BSL above reached, any pool | 33.4 / 32.7 [-2.2, +3.9] (n 14,209) | 41.8 / 42.8 [-4.0, +2.1] | 29.8 / 30.5 [-2.0, +0.5] |
| ... equal highs | 34.2 / 32.0 [-3.9, +8.0] (658) | **54.5 / 44.0 [+3.5, +18.6]*** (916) | 28.2 / 28.9 [-4.2, +3.0] (1,718) |
| nearest SSL below reached, any pool | 31.9 / 31.5 [-2.9, +3.7] | 44.6 / 44.7 [-3.3, +3.1] | 34.1 / 34.2 [-1.7, +1.5] |
| ... equal lows | 32.0 / 31.6 [-5.1, +5.6] (725) | 42.6 / 43.1 [-5.8, +5.0] | 35.0 / 33.5 [-2.5, +5.7] |
| bullish swing OB holds after first touch | 72.5 / 75.3 [-11.2, +6.3] (138) | 57.9 / 60.0 [-9.4, +5.6] (126) | 63.7 / 67.9 [-10.4, +1.6] (336) |
| bullish internal OB holds | 66.2 / 69.9 [-10.8, +3.5] (302) | 51.7 / 54.3 [-8.4, +2.9] (358) | 62.7 / 64.9 [-5.5, +1.0] (716) |
| bullish FVG holds | 56.6 / 56.6 [-3.8, +3.8] (1,663) | 50.7 / 46.0 [+0.6, +8.9]* (840) | 50.2 / 49.2 [-1.1, +3.0] (2,976) |

- Liquidity is not a magnet, and order blocks are not better support than an arbitrary price the
  same distance away. On every timeframe they hold slightly *worse*, though not significantly.
- 2 of 27 cells exclude zero: equal highs on 60m and FVG hold on 60m. That is about what chance gives
  (1.4), and neither repeats on daily or 15m. Of the two, **equal highs on 60m as a magnet** (+10.5
  points, n = 916) is the one worth a pre-registered re-test on new data.

### 10.5 What this means for the probability model

1. Keep the headline probabilities from the simulation (`simulate.first_passage`), which already
   measures, from the stock's own bars:
   - "+X% within N sessions" (first passage, `mfe_pct`);
   - "with 80% probability at least +Y%": the **20th percentile of the simulated maximum run-up**
     within the horizon. `mfe_pct` returns p10/p25 today, measured before the stop; add p20, and for
     a statement without a stop use the run-up of the paths with no stop applied.
2. SMC features may only *condition* those probabilities through a model that is fitted and
   validated out of sample:
   - logistic regression with L2 shrinkage on top of the stock's base-rate log-odds as an offset;
   - walk-forward by month; rolling-origin evaluation;
   - Brier score and log loss against the unconditional base;
   - reliability (calibration) curve, plus a block bootstrap of the score difference.
   A feature stays at zero weight unless it improves the score in every one of at least two
   non-overlapping test years. With today's evidence, none would pass.
3. Use SMC levels as **context and targets**: the nearest BSL / bearish OB / bearish FVG above is a
   natural "chart target", like `ta_target` (DESIGN §4.6), and the nearest bullish OB bottom / SSL
   below is a natural invalidation. Show the simulated odds of reaching those levels; never add a
   bonus for them.
4. Re-run `evidence` whenever the fixtures are refreshed. The protocol is fixed in code, so the
   numbers are reproducible and cannot be tuned quietly.

## 11. Calibration on the fixtures (event counts, not returns)

Criterion: on the UI's default view (130 daily bars desktop, 70 phone; 150 / 80 intraday), the chart
should show 2-4 swing labels and under about 10 internal labels. Zones should be few enough to read,
and every count stable across stocks. Counts are per stock and year (daily, 50 stocks, 100.2
stock-years) or per stock and session (intraday, 15 names, 3,690 stock-sessions).

**Pivot lengths (daily, per stock-year):**

| internal, swing | swing BOS | swing CHoCH | internal BOS | internal CHoCH | sweeps SSL / BSL |
| --- | --- | --- | --- | --- | --- |
| 2, 5 | 5.52 | 5.72 | 9.22 | 9.38 | 12.43 / 12.69 |
| 3, 7 | 4.08 | 4.02 | 6.66 | 7.07 | 8.92 / 9.00 |
| **3, 10 (chosen)** | **2.98** | **3.00** | **7.86** | **8.18** | **8.92 / 9.00** |
| 5, 10 | 2.98 | 3.00 | 3.70 | 3.92 | 5.45 / 5.65 |
| 3, 15 | 1.82 | 2.09 | 8.58 | 8.81 | 8.92 / 9.00 |
| 5, 20 | 1.32 | 1.44 | 5.30 | 5.31 | 5.45 / 5.65 |

- **Daily, 3 and 10:** about 6 swing breaks per year means about 3 swing labels in a 130-bar view,
  and 16 internal breaks means about 8. A swing pivot is known two weeks after it formed.
- **Rejected:** the `smartmoneyconcepts` default `swing_length=50` gives 0.53 swing breaks per
  stock-year on daily bars (measured), too few to describe a 6-month chart.
- **60m: 2 and 7.** Swing BOS 0.12, CHoCH 0.11 per session (about one swing break a week); internal
  0.58 per session.
- **15m: 3 and 10.** Swing BOS 0.34 + CHoCH 0.32 per session; internal 0.80 + 0.79 per session.

**FVG minimum (x ATR):**

| | 0 | 0.05 | 0.10 | 0.15 | 0.20 | 0.30 |
| --- | --- | --- | --- | --- | --- | --- |
| daily, per stock-year | 55.5 | 50.7 | **46.2** | 42.1 | 38.5 | 30.9 |
| 60m, per session | 0.97 | 0.86 | **0.76** | 0.66 | 0.58 | 0.43 |
| 15m, per session | 4.40 | 3.96 | **3.47** | 3.04 | 2.65 | 1.98 |

0.10 drops the sub-tick-like gaps. Size does not change touch behaviour (§5), so nothing is gained by
going higher.

**Equal-level tolerance (x ATR), equal highs + lows:**

| | 0.05 | 0.10 | 0.20 | 0.30 |
| --- | --- | --- | --- | --- |
| daily, per stock-year | 1.06 | **2.04** | 3.98 | 5.90 |
| 60m, per session | 0.06 | **0.10** | 0.18 | 0.25 |
| 15m, per session | 0.14 | **0.24** | 0.43 | 0.60 |

0.10 ATR on a ₹1,351 stock with a ₹29.68 ATR is ₹2.97, about 0.2%: "equal" to the eye on a daily
chart.

**Displacement (share of OB candidates that become OBs, daily):**

| window \ range | 1.00 x ATR | 1.25 | 1.50 | 2.00 |
| --- | --- | --- | --- | --- |
| 1 bar | 44% | 32% | 25% | 20% |
| 2 bars | 66% | 54% | 46% | 39% |
| **3 bars** | 79% | 66% | **58%** | 49% |
| 5 bars | 88% | 76% | 67% | 57% |

- The first draft (any candle of at least 1 x ATR or any FVG anywhere in the leg) passed 95%, so it
  filtered nothing. Window 3 with 1.5 x ATR keeps a little over half: on daily bars, 12.0 OBs per
  stock-year (3.2 swing, 8.8 internal). 60m: 55%, 0.42 per session. 15m: 53%, 1.10 per session.
- **OB height (x ATR):** daily median 1.03 (p10 0.63, p90 1.78); 60m 0.88; 15m 0.98. The body rule
  and the 2 x ATR cap apply to 2.0% and 5.4% of daily OBs.
- **Live objects per bar on average (what the overlay could show):**
  - daily: bullish OB 2.6, bearish OB 1.7, bullish FVG 3.7, bearish FVG 2.6, BSL 3.5, SSL 4.4;
  - 60m: 1.9, 2.2, 1.4, 1.4, 4.5, 3.7;
  - 15m: 2.3, 2.4, 2.6, 2.6, 4.8, 4.3.

  This is why §9.2 keeps the nearest 3 per side.

**Final event rates with the chosen parameters:**

| event | daily per stock-year | 60m per stock-session | 15m per stock-session |
| --- | --- | --- | --- |
| swing BOS / CHoCH | 2.99 / 3.01 | 0.12 / 0.11 | 0.34 / 0.32 |
| internal BOS / CHoCH (excl. same-pivot duplicates) | 7.86 / 8.18 | 0.31 / 0.28 | 0.80 / 0.79 |
| order blocks (with displacement) | 12.0 | 0.42 | 1.10 |
| OB first touches / OB breaks | 10.1 / 8.7 | 0.34 / 0.29 | 0.91 / 0.80 |
| FVGs / FVG touches / inversions | 46.2 / 43.6 / 27.2 | 0.76 / 0.71 / 0.43 | 3.47 / 3.30 / 2.01 |
| equal highs + lows | 2.04 | 0.10 | 0.24 |
| sweep events (SSL + BSL) / of which major (equal or swing pool) | 17.9 / 5.97 | 0.58 / 0.19 | 1.62 / 0.54 |
| inducement taken | 3.67 | 0.12 | 0.33 |

NIFTY 50 index, daily, 495 sessions:

- swing: BOS bull 5, BOS bear 2, CHoCH bull 4, CHoCH bear 3;
- internal: BOS 7 bull / 10 bear, CHoCH 10 / 10;
- sweeps: 17 SSL, 17 BSL.

The rules work on an index too (volume is not used).

## 12. Worked examples (check them on any chart; prices are split-adjusted Moneycontrol bars)

### 12.1 RELIANCE.NS daily, October-November 2026: equal lows, two CHoCHs, an OB, premium

| date | O | H | L | C | what the engine records (known at that close) |
| --- | --- | --- | --- | --- | --- |
| Fri 4 Sep 2026 | 1,304.10 | **1,333.00** | 1,304.10 | 1,322.00 | swing pivot high ₹1,333.00, label LH, confirmed 21 Sep (10 sessions later) |
| Mon 12 Oct | 1,180.30 | 1,185.50 | 1,153.20 | 1,158.90 | down candle: the future swing OB candle |
| Tue 13 Oct | 1,158.90 | 1,168.30 | **1,152.20** | 1,166.70 | swing low (LL, confirmed 28 Oct; 20 Oct is a holiday) and internal low |
| Wed 21 Oct | 1,212.00 | **1,234.30** | 1,199.30 | 1,209.00 | internal pivot high ₹1,234.30 |
| Fri 30 Oct | 1,170.40 | 1,174.60 | **1,152.50** | 1,164.90 | internal low ₹1,152.50, within 0.10 ATR of ₹1,152.20: **equal lows (EQL) at ₹1,152.20**, event on Wed 4 Nov (3 sessions later) |
| Mon 2 Nov | 1,228.10 | 1,300.00 | 1,214.20 | **1,300.00** | **internal CHoCH bull** (close above ₹1,234.30); internal OB ₹1,152.50 - ₹1,174.60 (30 Oct candle) |
| Wed 11 Nov | 1,333.50 | 1,349.40 | 1,327.00 | **1,335.40** | **swing CHoCH bull** (close above ₹1,333.00 of 4 Sep, by 0.08 ATR); swing OB ₹1,152.20 - ₹1,185.50 (12 Oct candle, origin 13 Oct, range displacement). Same bar: the high traded above the ₹1,345.90 BSL (20 Jul 2026 swing high) and closed back below: a **BSL sweep on the CHoCH bar** (§6 edge case) |
| Tue 17 Nov | 1,339.00 | 1,374.00 | 1,335.00 | 1,367.00 | BSL ₹1,371.10 swept (minor) |
| Mon 23 Nov | 1,381.00 | 1,390.00 | 1,346.90 | 1,351.00 | state §8.2: bullish; dealing range ₹1,152.20 - ₹1,390.00, position 0.84 **premium**, OTE ₹1,202.14 - ₹1,242.56; SSL = EQL ₹1,152.20 (6.7 ATR below); BSL ₹1,473.40 |

After the swing CHoCH, the next 5 sessions closed +2.07% (₹1,363.00 on 18 Nov), with a high of +3.08%
and a low of -0.85%. A good outcome, but one example proves nothing; §10.3 has the averages.

### 12.2 HDFCBANK.NS daily, late October-November 2026: BOS down, then a V-shaped CHoCH

| date | O | H | L | C | engine |
| --- | --- | --- | --- | --- | --- |
| Fri 11 Sep 2026 | 683.90 | 709.00 | **681.90** | 708.25 | swing pivot low ₹681.90 |
| Fri 16 Oct | 727.90 | **734.90** | 724.30 | 728.85 | swing pivot high ₹734.90 |
| Mon 26 Oct | 692.10 | 693.80 | 684.00 | 688.05 | internal CHoCH bear (close below ₹690.50 of 8 Oct) |
| Tue 27 Oct | 689.70 | 690.25 | 678.65 | **680.20** | **swing BOS bear** (close below ₹681.90); the down candle becomes the OB candle |
| Wed 28 Oct | 674.15 | 687.10 | **669.20** | 685.30 | the leg's low (origin) |
| Wed 4 Nov | 722.80 | 741.30 | 719.25 | **736.70** | **swing CHoCH bull** (close above ₹734.90); the internal CHoCH on the same pivot is folded in; swing OB ₹669.20 - ₹690.25 (27 Oct candle, FVG displacement); bullish FVGs ₹700.75 - ₹719.25 (the 4 Nov gap) and ₹695.50 - ₹706.05; range ₹669.20 - ₹741.30, position 0.94 premium, OTE ₹684.34 - ₹696.60 |

- Five sessions later (12 Nov; 10 Nov was a holiday) the close was ₹812.30 (+10.26%), and by 23 Nov
  the high was ₹859.70. The OB was never revisited and is still `fresh`.
- This is the kind of chart SMC teaching shows. Across all 150 bullish swing CHoCH in the sample, the
  5-session up rate was 56.7% against a 50.5% base, CI -2.0 to +14.1 points.

### 12.3 TCS.NS 15-minute, Mon 23 Mar 2026: a textbook "sweep, CHoCH, OB" that did not pay

- **Daily context, as of Fri 20 Mar close:** swing bias bearish (swing CHoCH bear on 6 Feb 2026 below
  ₹2,960.50); price at position 0.04 of the down range, deep discount.

| bar (IST) | O | H | L | C | engine (15m: internal 3, swing 10) |
| --- | --- | --- | --- | --- | --- |
| Thu 19 Mar 15:00 | 2,352.20 | 2,359.00 | **2,350.70** | 2,353.60 | 15m swing low: sell-side pool ₹2,350.70 |
| Fri 20 Mar 09:15 | 2,401.30 | **2,401.30** | 2,376.90 | 2,388.00 | 15m swing pivot high ₹2,401.30 |
| Mon 23 Mar 09:15 | 2,367.70 | 2,375.70 | **2,349.60** | 2,371.20 | **major SSL sweep** of ₹2,350.70 (gap down, wick below, close back above) |
| 09:30 | 2,370.80 | 2,402.80 | 2,370.00 | 2,397.70 | traded above ₹2,401.30 but closed below: a BSL **sweep**, not a break (close-based rule) |
| 10:30 | 2,393.40 | 2,405.00 | 2,392.20 | **2,403.80** | **15m swing CHoCH bull** (close above ₹2,401.30); OB ₹2,349.60 - ₹2,375.70 = the 09:15 candle (it closed up, and the same-session rule stops the search at the open) |
| 11:30 | 2,376.70 | 2,384.20 | 2,374.30 | 2,377.80 | first OB touch, held |

- **Next 8 bars (to 12:30):** high ₹2,406.80 (+0.12%), low ₹2,374.30 (-1.23%), close ₹2,393.00
  (-0.45%).
- **Later:** the OB broke on 30 Mar 14:15 (close below ₹2,349.60) and became a bearish breaker; the
  breaker failed on 1 Apr 09:15.
- **Edge cases shown:** a same-bar sweep and break on opposite sides; a gap-open origin; an OB candle
  confined to its session.

## 13. Edge cases and data quirks (checklist)

- **Forming bar:** drop it (`last_bar_complete` False). A daily bar is complete after 15:30 IST.
- **Closing auction 2026-08-03 .. 2026-12-04:**
  - 5-minute bars end 15:10 (72 per session);
  - the last 15m bar is 15:00, the last 60m bucket 14:15-15:15;
  - the daily close is the auction price;
  - from 2026-12-07 sessions run to 15:30 again (DESIGN §3).
- **Provider gaps:** on 2026-11-23, 5-minute data for INFY, ITC, M&M and BAJAJ-AUTO stops at 14:25
  (KOTAKBANK at 14:55). The engine just sees fewer bars. Do not invent bars.
- **Corporate actions:** the engine needs adjusted bars (`Series.adjusted` True). An unadjusted split
  (e.g. a raw bhavcopy series around KOTAKBANK's 5:1 split on 2026-01-14) would create a fake FVG and
  a fake BOS. If a series is unadjusted, start the engine after the action date.
- **Special sessions** (Budget Saturday 2025-02-01, Sunday 2026-02-01, Muhurat) are dropped by the
  data layer. Their move shows as a gap, which can be a legitimate daily FVG.
- **Holidays** need no handling, because structure counts bars (13 Oct 2026 pivot confirmed 28 Oct
  because 20 Oct was Dussehra).
- **Index series** have volume 0; nothing in SMC uses volume.
- **Expiry:** `max_age` (daily 250 bars) removes zones and pools. Old untouched levels remain in the
  data but are not drawn.
- **A zone already overlapping price when created** (top above the break close after the 2 x ATR cap)
  is touched on the next bar.
- **Same-bar events are processed in this order:**
  1. touches and breaks of older zones;
  2. sweeps of older pools;
  3. new pivots;
  4. swing breaks, then internal breaks;
  5. OBs;
  6. FVGs;
  7. dealing range;
  8. inducement.

  Objects created on bar `i` are only tested from bar `i+1`.

## 14. Builder checklist

1. **`nsetrader/smc.py`:** port `Engine`, `features`, `combine_bias`, `drawables`, `lwc_time` and
   `PARAMS` from the prototype. They need nothing beyond `nsetrader.indicators` and the standard
   library. Accept `Series`; refuse non-adjusted series with a note.
2. **Tests (`tests/test_smc.py`, offline, fixtures):**
   - The no-look-ahead equality on several cuts for 1d / 60m / 15m (`selftest` logic).
   - Pivots equal `indicators.swing_points`.
   - Known answers from §12:
     - RELIANCE swing CHoCH bull at the 2026-11-11 close, level 1333.0, OB 1152.2-1185.5;
     - EQL 1152.2 confirmed 2026-11-04;
     - HDFCBANK swing BOS bear 2026-10-27 at 681.9 and swing CHoCH bull 2026-11-04 at 734.9;
     - TCS 15m swing CHoCH 2026-03-23 10:30.
   - JSON shapes of `state()` and `drawables()`.
   - Daily state at an intraday `NSETRADER_NOW` uses only earlier sessions.
3. **Server:** include `smc: {"1d": state, "60m": state, "15m": state, "bias": combine_bias(...),
   "drawables": {...}}` in the stock-details response. Compute lazily: the daily engine takes a few
   ms per stock (495 bars), 15m about 0.5 s per stock-year of bars.
4. **UI:** the overlay in §9, a legend toggle, the plain-language line and the honesty line (§8.2),
   and the table view.
5. **Evidence:** keep `docs/research/smc_prototype.py` (`evidence`, `evidence-intraday`,
   `evidence-levels`, `timing`) runnable against the same fixtures. Do not let the model use SMC
   weights that fail §10.5.

## Appendix A. Chart overlay primitive (Lightweight Charts v4.2.3, plain ES2020)

Checked on 2026-11-24 with
`jsc -e 'checkSyntax("smc_primitives.js")'` and a fake chart / series / 2x canvas (it issued `fillRect`,
`strokeRect`, `moveTo` / `lineTo` / `stroke`, `fillText` as expected). `colours` comes from the CSS
tokens, e.g. `{up: tok("--up"), upWash: <--up at 12% alpha>, down: tok("--down"), downWash: ..., neutral:
tok("--ink-3")}`. Swing labels (`pivots`), the OB mean-threshold line and the OTE band are left to the
builder; they follow the same pattern.

```js
// SMC overlay for TradingView Lightweight Charts v4.2.3 (series primitives). Plain ES2020, no build step.
// One primitive draws every SMC object of one chart; attach it to the candlestick series:
//   const smc = new SmcOverlay(drawables, colours); candles.attachPrimitive(smc);   // later: smc.setData(next)
// `drawables` is the JSON of spec §9.2 (times already in the chart's time format).
class SmcOverlay {
  constructor(data, colours) { this._data = data; this._c = colours; this._chart = null; this._series = null; this._req = null; this._views = [new SmcPaneView(this, "bottom"), new SmcPaneView(this, "top")]; }
  attached({ chart, series, requestUpdate }) { this._chart = chart; this._series = series; this._req = requestUpdate; }
  detached() { this._chart = this._series = this._req = null; }
  setData(data) { this._data = data; if (this._req) this._req(); }
  updateAllViews() { this._views.forEach((v) => v.update()); }
  paneViews() { return this._views; }
  // x of a bar time; null when the time is not on the scale (drawables() clips `from` to the first bar)
  x(time) { return time == null ? null : this._chart.timeScale().timeToCoordinate(time); }
}

class SmcPaneView {
  constructor(src, layer) { this._src = src; this._layer = layer; this._items = []; }
  zOrder() { return this._layer; }   // zones behind the candles ("bottom"), labels on top ("top")
  update() {
    const s = this._src, d = s._data || {}, out = [];
    if (!s._series) { this._items = out; return; }
    const y = (p) => s._series.priceToCoordinate(p);
    const right = s._chart.timeScale().width();
    const xr = (t) => (t == null ? right : (s.x(t) ?? right));
    if (this._layer === "bottom") {
      (d.zones || []).forEach((z) => {
        const x1 = s.x(z.from), x2 = xr(z.to), y1 = y(z.top), y2 = y(z.bottom);
        if (x1 == null || y1 == null || y2 == null) return;
        out.push({ t: "box", x1, x2, y1, y2, fill: s._c[z.colour + "Wash"], edge: s._c[z.colour], dash: z.status !== "fresh" && z.status !== "open" });
      });
      if (d.range) {
        const r = d.range, x1 = s.x(r.from) ?? 0, ye = y(r.equilibrium);
        if (ye != null) out.push({ t: "line", x1, x2: right, y1: ye, y2: ye, edge: s._c.neutral, dash: true, w: 1 });
      }
    } else {
      (d.lines || []).forEach((l) => {
        const x1 = s.x(l.from), x2 = s.x(l.to), yy = y(l.level);
        if (x1 == null || x2 == null || yy == null) return;
        out.push({ t: "line", x1, x2, y1: yy, y2: yy, edge: s._c[l.dir > 0 ? "up" : "down"], dash: l.scope === "internal", w: l.scope === "swing" ? 2 : 1, label: l.kind });
      });
      (d.liquidity || []).forEach((q) => {
        const x1 = s.x(q.from), x2 = xr(q.to), yy = y(q.level);
        if (x1 == null || yy == null) return;
        out.push({ t: "line", x1, x2, y1: yy, y2: yy, edge: s._c.neutral, dash: true, w: 1, label: q.label });
      });
    }
    this._items = out;
  }
  renderer() {
    const items = this._items;
    return {
      draw(target) {
        target.useBitmapCoordinateSpace(({ context: ctx, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
          items.forEach((it) => {
            const x1 = Math.round(it.x1 * hr), x2 = Math.round(it.x2 * hr);
            if (it.t === "box") {
              const top = Math.round(Math.min(it.y1, it.y2) * vr), h = Math.max(1, Math.round(Math.abs(it.y2 - it.y1) * vr));
              ctx.fillStyle = it.fill; ctx.fillRect(x1, top, Math.max(1, x2 - x1), h);
              ctx.strokeStyle = it.edge; ctx.lineWidth = Math.max(1, Math.floor(hr));
              ctx.setLineDash(it.dash ? [4 * hr, 3 * hr] : []); ctx.strokeRect(x1 + 0.5, top + 0.5, Math.max(1, x2 - x1), h);
            } else {
              const yy = Math.round(it.y1 * vr) + 0.5;
              ctx.strokeStyle = it.edge; ctx.lineWidth = Math.max(1, Math.floor((it.w || 1) * hr));
              ctx.setLineDash(it.dash ? [5 * hr, 4 * hr] : []);
              ctx.beginPath(); ctx.moveTo(x1, yy); ctx.lineTo(x2, yy); ctx.stroke();
              if (it.label) {
                ctx.setLineDash([]); ctx.fillStyle = it.edge; ctx.font = Math.round(10 * vr) + "px system-ui, sans-serif";
                ctx.textAlign = "center"; ctx.textBaseline = "bottom"; ctx.fillText(it.label, (x1 + x2) / 2, yy - 2 * vr);
              }
            }
          });
          ctx.setLineDash([]);
        });
      },
    };
  }
}

// Sweeps and CHoCH points as series markers (sorted by time, as setMarkers requires):
function smcMarkers(drawables, c) {
  return (drawables.markers || []).slice().sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0)).map((m) => ({
    time: m.time,
    position: m.side === "ssl" ? "belowBar" : "aboveBar",
    shape: m.side === "ssl" ? "arrowUp" : "arrowDown",
    color: c.neutral,
    text: m.text,   // "SSL swept" / "BSL swept"
  }));
}
```
