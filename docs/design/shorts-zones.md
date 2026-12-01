# Intraday shorts and zones on every pick (UI contract)

Status: backend built 2026-12-01 (phase 3). `nsetrader/setups.py`, `simulate.py`, `costs.py`, `picker.py`,
`livecheck.py`, `symbols.py`, `app/server.py`, `nsetrader/cli.py`, the trader-risk / trader-budget / trader-broker
skills; tests in `tests/test_shorts.py` and `tests/test_zones.py`. The phase-3 UI is built from this file.

**The user's decisions (not re-opened here).**

1. **Intraday shorts.** A new input `side` = `"long"` (default) | `"short"` | `"both"`. NSE cash-market shares can
   be sold short only intraday (MIS) and must be bought back the same day, so shorts exist only in intraday mode
   (live, or as a next-session plan). Swing stays long-only, with no F&O and no leverage. The user's % is the
   target FALL. The stop is above the entry, from the chart. Every short is bought back by
   `market.flat_by(session date)` (15:05 until 4-Dec-2026, then 15:15; never later than 15:15). Probabilities still
   come only from simulation, read in the falling direction.
2. **Zones on every pick** (long and short, swing and intraday): a buy zone (a short: a sell zone) from the entry to
   the "do not chase" limit, and a target zone from the user's target to the chart's own target when that is
   further out, with a suggested partial exit. The stop stays ONE price, so sizing stays exact. Zones never change
   the odds, the size or the ranking.

## 1. Inputs

| where | name | values | errors |
| --- | --- | --- | --- |
| `picker.pick(..., side="long")` | `side` | `long`, `short`, `both` (also `buy`, `sell`) | `PickError` for any other value; `side="short"` with a swing period raises `PickError(picker.SWING_SHORT_REASON)` |
| `POST /api/pick`, `POST /api/news-picks` | `side` | as above, default `long` | 400 `{"error", "field": "side"}`; `short` with a swing period is a 400 whose text explains why (below) |
| CLI | `pick --side long\|short\|both`, `news-picks --side ...` | | exit 1 with the same text |

The swing-short message (server `SWING_SHORT_ERROR`, picker `SWING_SHORT_REASON`):

> Short selling is intraday only: NSE cash-market shares can be sold short only for the day (MIS) and must be
> bought back before the close; a delivery (CNC) short that is not covered goes to NSE's auction with a penalty,
> and this tool uses no F&O or leverage. Choose the intraday period for a short, or side long for a swing trade.

`side="both"` with a swing period runs long only and adds the result warning "Shorts are intraday only, so this
swing search ran long trades only: ..." (`inputs.side` = `"both"`, `inputs.side_used` = `"long"`).

**UI guidance for the form.** A three-way segmented control "Long / Short / Both" next to the period. When a swing
period is chosen, disable "Short" (with the reason as a tooltip, the text above shortened: "Shorts are intraday
only") and keep "Both" allowed (it runs long only; the warning says so). The % label reads "Target rise %" for
long, "Target fall %" for short and "Target move %" for both.

## 2. Result additions (`pick()` result, DESIGN §6.1)

- `inputs.side` (asked) and `inputs.side_used` (what ran).
- `scanned.by_side`: `{"long": n, "short": n}` sized candidates per side (only the sides that ran).
- `warnings` gain, when shorts ran: "Short sales are intraday (MIS) only: sold first and bought back (covered) by
  15:05 IST the same day. A short profits when the price FALLS: its target is below the entry and its stop above.
  No swing shorts, no F&O, no leverage." In a rising NIFTY 50 (regime "up") short setup scores are lowered by 15%
  (the mirror of the long rule) and a warning says so.
- `no_pick_reason` names the move as "-0.6% (a fall)" (short) or "a 0.6% move (up for a long, down for a short)"
  (both).

## 3. Pick additions (every pick, long and short)

```json
{
  "rank": 1,
  "side": "short",                                   // "long" | "short" (also setup.side, orders.side, position.side,
                                                     //  entry.side, plan_meta.side)
  "symbol": "BAJAJ-AUTO.NS",
  "setup": {"id": "vwap_rejection", "label": "Short: VWAP rejection in a downtrend", "score": 73, "style": "intraday",
            "side": "short"},
  "entry": {"type": "market", "price": 10816.0, "zone": null, "valid_until": "2026-11-20T12:15:00+05:30",
            "instruction": "Sell short now with a LIMIT sell at ₹10,805.00 (MIS; price about ₹10,816.00, do not chase below the limit); the idea expires at 12:15 IST; buy back (cover) by 15:05",
            "qty": 27, "limit": 10805.0, "side": "short"},
  "stop":   {"price": 10872.0, "pct": 0.52, "basis": "one tick above the bounce high ₹10,871.00"},
  "target": {"price": 10752.0, "pct": -0.59, "basis": "your 0.6% target (a fall: buy back below the entry)",
             "ta_target": 10766.0, "ta_basis": "today's low ₹10,766.00"},
  "reward_risk": 1.14,
  "orders": {"entry_type": "market", "trigger": null, "buy_limit": null, "sell_limit": 10805.0, "entry_limit": 10805.0,
             "stop_trigger": 10872.0, "stop_limit": 10900.0, "target": 10752.0, "entry_buffer_pct": 0.1,
             "stop_limit_gap_pct": 0.25, "exit_order": "one SL buy, modified to the target", "side": "short",
             "entry_transaction": "SELL", "exit_transaction": "BUY"},
  "position": {"qty": 27, "value": 291735.0, "product": "MIS", "side": "short", "sell_limit": 10805.0,
               "buy_limit": null, "stop_limit": 10900.0, "max_loss_net": 2716.12, "profit_at_target_net": 1280.03,
               "cash_needed": 291842.52, "...": "every costs.size_position key"},
  "texts": {"side_label": "Short (sell first, buy back later)", "action": "SELL",
            "entry": "Sell short at about ₹10,816.00",          // a sell-stop: "Sell short below ₹X"
            "target": "Buy back (cover) at the target ₹10,752.00",
            "stop": "Stop: buy back if price trades ₹10,872.00",
            "direction": "profits if the price FALLS"},
  "zones": { "...": "§4" },
  "exit_plan": {"target": {"price": 10752.0, "action": "Buy back (cover) at the target ₹10,752.00: when price gets there, modify the stop order into a LIMIT buy at ₹10,752.00 for all the shares (one exit order, never two)"},
                "stop": {"price": 10872.0, "action": "Stop: buy back if price trades ₹10,872.00 (SL buy order, trigger ₹10,872.00, limit ₹10,900.00), placed right after the short sale fills; it is the only exit order"},
                "time_exit": {"at": "2026-11-20 15:05", "action": "Buy back (cover) everything by 15:05 IST: ..."},
                "trail": "When price falls to ₹10,784.00 (halfway to the target), modify the stop order down to the entry ₹10,816.00; after that trail it above the high of the last completed 15-minute bar",
                "breakeven_at": 10784.0, "steps": ["Sell short 27 shares of BAJAJ-AUTO.NS (MIS, intraday) now with a LIMIT sell at ...", "Right after the short sale fills, place ONE stop-loss order: an SL BUY for all 27 shares ...", "..."]},
  "warnings": ["Intraday short (MIS): buy it back by 15:05 IST yourself. Brokers square off MIS positions automatically, Zerodha at 15:12 for this stock ... NSE buys in through its auction on T+1 with a penalty ...",
               "Upper-circuit risk: ...", "Not every stock can be shorted intraday: NSE's ASM / GSM / ESM ... (BE, BZ) ..."],
  "live_check": {"verdict": "confirmed", "side": "short", "score": -1, "score_for_plan": 1, "zone_status": { "...": "§5" }, "...": "..."}
}
```

A long pick carries the same keys with the long values: `side` "long", `orders.buy_limit` = `orders.entry_limit`,
no `sell_limit`, `entry_transaction` "BUY", `exit_order` "one SL sell, modified to the target" (intraday) or
"gtt_oco" (swing), `texts` "Long (buy first, sell later)" / "BUY" / "Buy above ₹X" (or "Buy at about ₹X", "Buy on
a dip to ₹X") / "Sell at the target ₹Y" / "Stop: sell if price trades ₹Z" / "profits if the price RISES".
`entry.zone` stays `null` (DESIGN §6.1); the zones are a separate block.

Unchanged meanings that matter for the UI: `stop.pct` and `target.pct` are the PRICE change from the entry (a
short's stop is positive, its target negative); `reward_risk` = |target - entry| / |entry - stop|; every
probability (`target_first`, `stop_first`, `neither`, `p_fill`) is the short's own simulation (target below
first); `realistic_target_pct` is the realistic FALL for a short; `duration` reads the same.

**Exit orders of a short (never two exit orders):** a SELL entry (a marketable LIMIT sell at the sell limit, or an
SL sell with trigger = entry and limit = the sell limit), then ONE SL BUY stop (trigger = stop, limit =
`stop_limit`) placed right after the sale fills; it is modified into a LIMIT buy at the target when price gets
there, or into a marketable LIMIT buy at the flat-by.

## 4. `zones` (every pick)

```json
"zones": {
  "side": "short",
  "entry_zone":  {"low": 10805.0, "high": 10816.0, "label": "Sell zone", "entry_type": "market",
                  "text": "Sell short from about ₹10,816.00 (the planned price) down to ₹10,805.00 (the LIMIT sell). Below ₹10,805.00 do not chase: skip the trade"},
  "target_zone": {"low": 10752.0, "high": 10752.0, "label": "Target", "kind": "single", "your_target": 10752.0,
                  "chart_target": 10766.0, "partial": null, "partial_note": "No partial exit: exit it all at your target",
                  "text": "Your -0.6% target ₹10,752.00, a single price: the chart's own target ₹10,766.00 (today's low ₹10,766.00) is closer than yours, so there is no target zone"},
  "stop": {"price": 10872.0, "text": "Stop: buy back if price trades ₹10,872.00"},
  "note": "Zones are guidance for placing the orders: they never change the odds, the size or the ranking. The stop stays one price, so the size and the worst case stay exact."
}
```

A long with a chart target beyond its own (INFY.NS in the same run):

```json
"target_zone": {"low": 1115.2, "high": 1116.8, "label": "Target zone", "kind": "zone", "your_target": 1115.2,
                "chart_target": 1116.8, "partial_note": null,
                "text": "From your +0.6% target ₹1,115.20 to the chart's own target ₹1,116.80 (swing high of ₹1,116.80 on Fri 17 Jul)",
                "partial": {"qty": 135, "price": 1115.2, "rest_qty": 135, "rest_toward": 1116.8,
                            "text": "Optional partial exit: when price reaches ₹1,115.20, first modify the stop order down to the other 135 shares and up to the entry ₹1,108.60, then sell 135 shares with a LIMIT at ₹1,115.20; trail the stop for the rest toward the chart's ₹1,116.80 under the low of the last completed 15-minute bar; everything is out by 15:05 IST"}}
```

Rules (`picker._zones`):

| | long | short |
| --- | --- | --- |
| entry_zone, buy-stop / sell-stop entry | low = the trigger (entry), high = the SL buy's limit | high = the trigger, low = the SL sell's limit |
| entry_zone, market entry | low = the planned price, high = the LIMIT buy (`buy_limit`) | high = the planned price, low = the LIMIT sell (`sell_limit`) |
| entry_zone, limit (dip) entry | low = high = the limit | low = high = the limit |
| target_zone "zone" | the chart target is ABOVE your target: low = your target, high = the chart target | the chart target is BELOW your target: high = your target, low = the chart target |
| target_zone "single" | no chart target, or one closer than yours: low = high = your target, `text` says why | the same, mirrored |
| partial | only for a "zone" with qty >= 2: `qty` = floor(qty / 2) at your target, `rest_qty` trailed toward the chart target by the existing trailing rule (intraday: under the last completed 15-minute bar's low / a short: above its high; swing: a new GTT OCO with its stop at the entry, trailed under the previous session's low) | |

The partial exit keeps the one-exit-order rule: the stop order is first modified down to the other shares, and
only then is the partial LIMIT placed, so the open orders never add up to more than the position. It does not
change `exit_plan.steps` (they still exit everything at your target).

## 5. The live check (`live_check`, `POST /api/livecheck`)

- A plan carries `side` (from the pick). A short plan must be intraday with target < entry < stop (`PlanError`
  otherwise); its limit is `sell_limit`; `levels` gains `sell_limit` and `entry_limit` (`buy_limit` is null).
- **invalidated** (short): the stop ABOVE has traded (high since >= stop); the target BELOW has traded (low since
  <= target); a market short whose latest price is below its sell limit ("the LIMIT sell would not fill; do not
  chase it"); a sell-stop whose trigger has traded (a missed fill; "traded through its sell limit" when the price is
  also below it); a next-session plan whose opening range pushes the trigger (the lower of the plan's and one tick
  below the 09:15-09:30 low) to or below the target. Expiry rules as for a long.
- **caution** (short): at least 2 of the six bullish signs: above VWAP, above the open, EMA9 > EMA21, RSI >= 60, day
  change >= +1 daily ATR %, an up day on relative volume >= 1.5 (reason: "2 of the bullish signs a short should not
  have: ..."). **confirmed** (short): below VWAP and EMA9 < EMA21. `score` keeps its meaning (+ = the session went
  up); `score_for_plan` = +score for a long, -score for a short (+ always leans with the plan).
- **zone_status** (every plan, long and short; also in the summary block a pick carries):

```json
"zone_status": {"status": "in_zone", "label": "In the sell zone", "tone": "good",
                "text": "₹10,816.00 is inside the sell zone ₹10,805.00-₹10,816.00: a SELL order placed now can fill",
                "price": 10816.0, "low": 10805.0, "high": 10816.0, "side": "short", "entry_type": "market", "in_play": true}
```

| status | long label | short label | tone |
| --- | --- | --- | --- |
| `in_zone` | In the buy zone | In the sell zone | good |
| `wait` | Not reached yet (wait) | Not reached yet (wait) | neutral |
| `missed` | Missed (ran past the limit) | Missed (fell past the limit) | bad |
| `past_stop` | Through the stop | Through the stop | bad |
| `no_price` | No price yet | No price yet | muted |

It is informational: it never changes the verdict. A buy-stop (sell-stop) that is `in_zone` has traded its
trigger, which still reads "invalidated" (a missed fill of the plan as written); the zone says an order placed now
could still fill inside the limit.

## 6. Mock mode

`--mock` answers `side` short / both with `app/mock/pick_intraday_short.json` when that file exists (the UI work
adds it), otherwise with the existing intraday sample (`pick_intraday.json`; next-session states keep
`pick_next_session.json`). `side` short with a swing period is a 400 in mock mode too. The mock result's
`inputs.side` is the requested side.

## 7. Colour and wording (UI)

- A short's target is BELOW its entry and its stop ABOVE. Do not colour a short's target or the falling price
  move like a long's gain without a label: every short card shows a "SHORT · intraday (MIS)" chip (use
  `texts.side_label`), the target tile says "Buy back at" (`texts.target`) with "price falls to" wording, and the
  stop tile says "Stop: buy back if price trades" (`texts.stop`). Keep green = the trade's gain and red = its loss
  (a short's target is still green), but always next to the words, never colour alone.
- The chart's price lines keep their roles (entry blue, stop red, target green, chart target grey dotted); for a
  short the red line sits above the blue one: add the label "stop (buy back)" so the order reads naturally.
- The entry zone is a shaded band between `entry_zone.low` and `.high` on the chart (the entry blue at low alpha)
  and a line "Buy zone ₹X-₹Y" / "Sell zone ₹X-₹Y" under the Entry tile with `entry_zone.text` as its tooltip. The
  target zone is a band between `target_zone.low` and `.high` (target green at low alpha) only when `kind` is
  "zone"; with "single" show one line and `target_zone.text` in small type. The partial exit is a sentence in the
  exit plan section ("Optional: ..."), not a second target tile.
- `zone_status` is a small chip next to the live-check badge (`label`, `tone`; `text` as its tooltip).
- In "both", every alternative row shows its side ("Long" / "Short") before the symbol; the ranking is the
  engine's (eligible first by the same rule), never re-sorted by side.
- Every short card repeats the three short warnings (square-off and auction, upper circuit, ASM / GSM / BE)
  from `warnings`; the not-investment-advice note stays in the footer as today.

## 8. Skills

- **trader-budget** (`size.py`): a plan with `"direction": "short"` (or side sell with the stop above the entry)
  sizes a short: the SELL entry (a marketable LIMIT sell = reference - 0.1% rounded down, a LIMIT sell at your
  price, or an SL sell below the level), ONE SL BUY stop after the fill (trigger rounded up, limit +0.25% rounded
  up), the target and the flat-by as modifies of that stop (a LIMIT buy at the target when `ltp <= target`; a
  marketable LIMIT buy `{ltp_x_1.005_rounded_up}`). The loss from the sell limit up to the stop's buy limit with
  both legs' charges fits the risk budget; the sale value is backed by cash. CNC, AMO or swing shorts are refused.
  The order carries `"position_side": "short"` and `plan.direction` "short" (part of the fingerprint).
- **trader-risk** (`check.py`): a SELL that opens a short passes only as a planned intraday MIS short with one SL
  BUY stop leg above the entry placed after the fill, then every entry rule mirrored (max loss with charges, the
  09:30-14:30 window before the flat-by, stopped out = a price at or above the stop, target = at or below it, cash
  behind the sale). A CNC short is always blocked, even with `allow_short`. A BUY that covers a short is an exit.
- **trader-broker** (`ticket.py`): the ticket says "SHORT SALE"; a yes may say short / sell, never buy; paper sells
  first, arms the SL BUY, and walks the bars mirrored (a bar touching both is the stop); protect / target / flatten
  write the BUY side for a short.
- **trader-entry, trader-exit, trader-timemachine**: long only. `exit.py show` refuses a short plan in plain words;
  the time machine refuses side sell.

## 9. Open points

- trader-alerts `add --from-plan` reads `direction` / `side` (added 2026-12-01): on an intraday short plan the stop
  alert rings at or above the stop and the target alert at or below the target, both saying "cover"; the flat-by
  alert keeps `market.flat_by(session)`. A swing short plan, or a short whose levels are not target < entry < stop,
  is refused. Long plans are unchanged (docs/skills/trader-alerts.md).
- There is no live ASM / GSM / ESM list in the pack; shorts warn generically and drop the BE / BZ series.
- The mock file `app/mock/pick_intraday_short.json` is the UI agent's to add.
