# Live check: re-reading a pick against today's session

Status: phase 1 built (`nsetrader/livecheck.py`, `tests/test_livecheck.py`, 45 offline tests). Phase 2
(2026-12-01) wired it into `picker.pick()` (`live_check=`, `picker.LiveCheckTest`), the CLI (`livecheck`,
`pick --no-live-check`) and the HTTP API (`POST /api/livecheck`, the pick results) as proposed in §6 below;
the as-built differences are listed at the end of §6.

**Shorts and zones (2026-12-01).** This page describes a long plan (stop < entry < target, a buy limit).
An intraday short plan (`side` short: target < entry < stop, a sell limit, MIS only) mirrors the rules below,
and every plan, long or short, also gets a `zone_status` (in the buy / sell zone, wait, missed, through the
stop, no price; informational, it never changes the verdict). Both are specified in
[shorts-zones.md §5](shorts-zones.md#5-the-live-check-live_check-post-apilivecheck).

**Why.** `pick()` builds swing plans on the last COMPLETED daily bar and live intraday plans on the last
completed 5-minute bar. By the time a pick is shown, the session may already have traded through its
stop, its target or its buy limit, or may be moving hard against it. The live check re-reads every pick
against the session's own 5-minute bars and the live quote, and says whether today's action still lets
the plan be taken as written.

**Honesty (non-negotiable, CLAUDE.md and DESIGN §10.1).** The live check is a same-day technical read, not
a forecast. It never changes a probability, a score, a level, a quantity or the ranking order. The only
effect it is allowed to have on a pick is mechanical: an "invalidated" plan cannot be the best pick (§6).
Every result carries `livecheck.NOTE` and `nsetrader.DISCLAIMER`.

## 1. API

```python
from nsetrader import livecheck

livecheck.check(symbol, plan, *, now=None, bars=None, daily=None, quote=None) -> dict      # §3
    # bars  = 5-minute data.Series (about 10 sessions; 1-minute is resampled), daily = daily Series (about
    # 400 days), quote = data.quote() dict. Anything left as None is fetched through data.get_series /
    # data.quote (5m: 16 calendar days, 1d: 400 days; the quote only when the judged session is today).
    # quote=False skips the quote. `now` = datetime or "YYYY-MM-DD HH:MM" IST (default market.now_ist());
    # when given and something must be fetched, $NSETRADER_NOW is pinned for the fetch (as pick() does).
    # Data failures -> verdict "no_live_data" with the reason. A plan that cannot be checked raises
    # livecheck.PlanError (a ValueError).

livecheck.check_many(items, *, now=None, workers=6, progress=None, budget_s=25.0) -> {symbol: dict}
    # NEVER raises. Input order. items: picks as pick() returns them, plans with a "symbol",
    # (symbol, plan) pairs, {symbol: plan}, or {"symbol", "plan" (plan or pick), "bars", "daily", "quote",
    # "result"} dicts that carry series the caller already holds (only what is missing is fetched).
    # budget_s = wall-clock budget for the whole batch (None = no limit): a symbol whose data has not
    # arrived in time gets "no_live_data" ("The live data for X did not arrive within 25 s, so today's
    # action was not checked"); a bad plan or a crash also becomes "no_live_data" with the reason.
    # progress(done, total, symbol) runs in the calling thread; a failing callback is ignored.

livecheck.plan_from_pick(pick, result=None) -> plan dict    # a Pick (DESIGN §6.1) -> plan; result adds horizon
livecheck.normalize_plan(plan, symbol=None) -> plan dict    # validates a hand-made plan, fills defaults
livecheck.session_to_judge(now=None) -> (session_state, session_date, holiday_name)
livecheck.summary(result) -> dict                           # the compact block a Pick carries (§6.1)
livecheck.format_text(result) -> str                        # CLI text
# constants: NOTE, VERDICTS, SESSION_STATES, STALE_MINUTES = 15, CAUTION_MIN = 2, RVOL_HIGH = 1.5,
#            RSI_LOW = 40, RSI_HIGH = 60, DEFAULT_BUDGET_S = 25.0, CAUTION_SIGNALS
```

## 2. The plan

```json
{"symbol": "HDFCBANK.NS", "mode": "intraday", "entry_type": "market", "entry": 818.95, "trigger": null,
 "buy_limit": 819.8, "stop": 812.6, "stop_limit": 810.55, "target": 827.1,
 "valid_until": "2026-11-17T10:20:00+05:30", "session_date": "2026-11-17", "flat_by": "15:05",
 "since": "2026-11-17T10:15:00+05:30", "provisional": false, "tick_ref_close": 692.8,
 "basis_price": 818.95, "basis_time": "2026-11-17T10:15:00+05:30", "setup": "Previous-day-high breakout"}
```

Required: `symbol`, `mode` ("intraday" | "swing"), `entry`, `stop`, `target` with stop < entry < target.
`entry_type` is picker's: "market" | "stop" (buy-stop; also accepts "buy-stop", "sl") | "limit"
(default "market"). `trigger` = `orders.trigger` for a buy-stop (the entry price; NOT `entry.trigger`, which
is setup meta). `buy_limit` defaults to `costs.order_prices(...)["buy_limit"]` (entry + 0.1%, the limit itself
for a dip buy). Swing plans also carry `start`/`end` (from `result.horizon`).

**`since`: where the level rules start looking.** `plan_from_pick` sets it to match the rules picker already
applied:

| pick | since | why |
| --- | --- | --- |
| live intraday | session date + `plan_meta.signal_bar_end` | `picker._live_setups` only counts bars after the signal bar; an ORB pick's opening range sits below its stop by design |
| next-session intraday (`plan_meta.provisional`) | 09:30 of `horizon.session_date` | the levels are confirmed after the 09:15-09:30 range; a buy-stop's trigger becomes max(entry, one tick above the range high), its buy limit follows (`costs.order_prices`) |
| swing | 09:15 of the session after the last COMPLETED daily bar (`pick.last_time`) | during a session that is today (the window `picker._swing_skip` checks on today's forming daily bar); after the close or on a holiday, the next session |

A hand-made plan without `since` uses 09:15 (09:30 if provisional) of `session_date` (intraday) or `start`
(swing), else 09:15 of the judged session.

## 3. The result (`check()`; JSON-ready)

```json
{
  "symbol": "HDFCBANK.NS",
  "verdict": "confirmed",                       // invalidated | no_live_data | caution | confirmed | neutral
  "verdict_label": "Confirmed",
  "reason": "Price ₹818.95 is above the session VWAP ₹814.53 and the 5-minute EMA9 ₹814.50 is above the EMA21 ₹813.89",
  "reasons": ["..."],                           // every invalidation reason, or the verdict's explanation
  "score": 3,                                   // -3 .. +3
  "signals": [{"name": "vwap", "value": 0.54, "bullish": true, "text": "above the session VWAP ₹814.53 (+0.54%)"}, "..."],
  "session_state": "live",                      // live | closed | pre_open | holiday
  "session_date": "2026-11-17",                 // the session judged
  "holiday_name": null,                         // or the NSE holiday name, or "weekend"
  "now": "2026-11-17T10:16:00+05:30",
  "as_of": "2026-11-17T10:15:00+05:30",         // end of the last completed 5-minute bar of the judged session
  "provider": "moneycontrol",                   // the 5-minute Series' provider (e.g. "moneycontrol", "fixture")
  "providers": {"5m": "moneycontrol", "1d": "moneycontrol", "quote": "moneycontrol"},
  "delayed": true,                              // the quote's flag; true without a quote
  "stale_minutes": 1,
  "continuous_end": "15:15",                    // market.continuous_end(session, is_fo)
  "plan": { "...": "the normalized plan (§2)" },
  "levels": {"since": "...", "in_play": true, "high_since": 818.95, "low_since": 818.95, "sources": ["..."],
             "trigger": null, "buy_limit": 819.8, "stop": 812.6, "target": 827.1,
             "latest_price": 818.95, "latest_in_window": true, "trigger_note": "(provisional plans only)"},
  "technicals": {"bars": 12, "first_bar": "09:15", "last_bar": "10:10",
                 "last_price": 818.95, "last_price_source": "last completed 5-minute bar",
                 "latest_price": 818.95, "latest_price_time": "...", "latest_price_source": "quote",
                 "prev_close": 816.5, "change_pct": 0.3, "open": 811.35, "high": 819.0, "low": 811.1, "gap_pct": -0.63,
                 "vwap": 814.53, "vs_vwap_pct": 0.54,
                 "opening_range": {"high": 816.2, "low": 811.2, "state": "complete", "position": "above"},
                 "ema9": 814.5, "ema21": 813.89, "ema_order": "9>21", "rsi14": 69.4,
                 "rel_volume": 0.74, "rel_volume_sessions": 10, "rel_volume_slot": "10:10",
                 "atr14_daily": 17.12, "atr_pct": 2.1, "range_atr": 0.46, "ema20_daily": 754.09, "vs_ema20_pct": 8.6},
  "forming_bar": null,                          // {"start","end","open","high","low","close","volume"} while live
  "quote": { "...": "data.quote() or null" },
  "badge": {"label": "Live: confirmed", "tone": "good", "title": "<reason>"},   // tone: good|warn|bad|neutral|muted
  "warnings": [], "notes": [], "data_notes": ["...the 5-minute Series' notes"],
  "note": "Live check: a same-day technical read of the session's own bars, not a forecast. ...",
  "disclaimer": "Educational tool, not investment advice. ..."
}
```

**Session judged** (`session_to_judge`): a trading day with 09:15 <= now < 15:30 is `live` (today);
now >= 15:30 is `closed` (today); before 09:15 is `pre_open` and a holiday / weekend / Muhurat day is
`holiday`, both judged on the last completed session (the reason then starts "Judged on the last session,
Mon 23 Nov, because ...").

**Bars that count.** Only bars that have ended by now feed the technicals; while `live` the forming bar is
reported in `forming_bar`. Bars starting after now are ignored. For a stock with derivatives, bars starting at
or after `market.continuous_end(d)` (15:15 on 2026-08-03 ... 2026-12-04: closing-auction placeholders) are
dropped here too, whatever the provider did, so such a session ends with the 15:10 bar.

**Prices.** `last_price` (what the signals use): live = the last completed 5-minute close; otherwise the
official close (the session's daily bar, else a quote of that session, else the last 5-minute close; a CAS
stock's close is the auction price). `latest_price` (what the level rules use): the quote when it is of the
judged session and not older than the last completed bar, else the forming bar's close, else `last_price`.
The level rules also count the forming bar's high and low: a traded price is a fact.

**Technicals.** change % vs the previous session's daily close; open / high / low (completed bars, merged with
the daily bar once the session is over); gap %; session VWAP (`indicators.vwap`) and price vs it; opening range
(09:15, 09:20, 09:25 bars; "forming" before 09:30) and the price's position; EMA9 / EMA21 and RSI(14)
(`indicators.ema` / `rsi` on the 5-minute closes of the last ~10 sessions); relative volume = cumulative
volume up to the last completed slot / the mean cumulative volume to the same slot over up to 10 earlier
sessions (sessions whose bars stop before that slot are left out, at least 3 needed); the session range as a
multiple of the daily ATR(14) of the sessions before it; price vs the daily EMA20 of the sessions before it.

**Freshness.** `stale_minutes` = minutes from `as_of` to min(now, continuous end) while live; for a session
that is over, minutes from `as_of` to its continuous end (0 for a full session; positive when the provider's
bars stopped early, e.g. M&M.NS on 23-Nov-2026 at 14:30, which is noted).

## 4. Verdict rules (mechanical, deterministic; first match wins)

1. **invalidated**, any of (all reasons are listed, in rupees):
   - the entry idea expired: now >= `valid_until` (ISO time for intraday; a swing date means 15:30 that
     day), or an intraday plan's session is over. *(picker `_live_setups` drops `valid_until <= now`;
     `_swing_skip` drops a `valid_until` before the start)*
   - the stop traded: low since `since` <= stop. *(`_live_setups`: no low has touched its stop since the
     signal; `_swing_skip`: "its stop already traded today")*
   - the target traded: high since `since` >= target (the move happened without the plan).
   - a market entry whose latest price is above its buy limit: the LIMIT buy would not fill; do not chase.
     *(`_live_setups` and `_swing_skip`, same words)*
   - a buy-stop whose trigger traded since `since`: a missed fill; "traded through its buy limit" when the
     latest price is also above the SL buy's limit. *(`_live_setups`: "a buy-stop has not already traded";
     `_swing_skip`: "its buy-stop already traded today")*
   - a provisional plan whose opening range pushes the trigger to or above the target ("no room left").
   - Deliberate difference from the task note "market/limit above the buy limit": a LIMIT (dip-buy) entry
     is not invalidated by a price above its limit, because a resting dip buy waits below the price by
     design (no setup produces one today; picker has no such rule either).
2. **no_live_data**: the judged session has no completed 5-minute bar (before 09:20, or the provider has
   none, or the fetch failed: the reason says which), or while live the last completed bar ended more than
   15 minutes ago (capped at the continuous end, so a CAS stock is not stale from 15:15 to 15:30). Also every
   symbol `check_many` could not finish within its budget. Invalidation from prices that did arrive still
   wins over this.
3. **caution**: at least 2 of the 6 bearish signals (`CAUTION_SIGNALS`): last price below the session VWAP;
   below the session's open; 5-minute EMA9 < EMA21; RSI(14) < 40; day change <= -1 x the daily ATR %
   (ATR(14) / previous close); a down day on relative volume >= 1.5. Two independent signs are required so
   one noisy reading cannot flag a pick; tested on flat, rising and falling synthetic sessions.
4. **confirmed**: last price above the session VWAP and EMA9 > EMA21 (and not caution).
5. **neutral**: anything else.

`score` = sum over the directional signals (+1 bullish, -1 bearish), clamped to -3..+3: vwap, open, ema,
rsi (>= 60 bullish, < 40 bearish), day_change_atr (bearish only), volume (rel. volume >= 1.5 up / down),
opening_range (above its high / below its low), daily_ema20. `gap` and `range_atr` are informational
(bullish null). The score summarises; it never decides the verdict.

The check judges a plan that has **not been entered yet** (the moment before a pick is shown). A buy-stop
that has filled reads "invalidated" here by design; open positions belong to trader-alerts.

## 5. Time cost

CPU: about 20 ms per check (4,800 five-minute bars). Network, measured 2026-12-01 17:17 IST through the
proxy with Yahoo rate-limited (Moneycontrol served everything), cold cache: one symbol 1.5 s (5-minute bars,
daily bars, quote); three symbols with `check_many(workers=6)` 1.4 s; warm 0.6 s. The daily series is served
from the pick's own 730-day disk cache (`data._cache_get` accepts a shorter lookback), and a live intraday
pick's 100-day 5-minute series is cached for 60 s, so inside `pick()` the extra cost is mostly the quote
(and, for swing, the 5-minute bars): **expect about +1.5 to +3 s per pick() call cold (8 symbols checked in
parallel, 6 workers), about +0.5 s warm**; under 0.1 s when the in-memory series are passed (§6) and only
the quote is fetched. On Vercel (300 s ceiling, Moneycontrol delayed) use
`budget_s = min(20, time left - 10)`: whatever has not arrived by then becomes "no_live_data" and the pick
is still returned.

## 6. Integration proposal (phase 2)

### 6.1 In `picker._pick` (after ranking, before `_pick_dict`)

1. `pool = elig[:top + LIVE_EXTRA] + inel[:top]` with `LIVE_EXTRA = 3` (spares so an invalidated best can be
   replaced without a second round).
2. Build each candidate's plan: `livecheck.plan_from_pick(_pick_dict(c, 0, ctx), {"horizon": horizon,
   "mode": mode})` inside `market.tick_reference(c["tick_ref"])` (or a small `_plan_for_check(c, ctx)`
   helper that fills the same keys from the candidate directly).
3. `checks = livecheck.check_many([{"symbol": c["symbol"], "plan": plan, "daily": c["daily"],
   "bars": c.get("m5")} ...], workers=WORKERS, budget_s=LIVE_BUDGET_S, progress=...)`. Pass the in-memory
   series; do **not** pass `now` (pick() has already pinned `$NSETRADER_NOW`, and a second pin would wait on a
   different lock). Show it as a sub-step of the "Ranking" stage (STAGES stay the same five).
4. Apply, mechanically:
   - **invalidated**: `c["eligible"] = False`, `c["ineligible_reason"] = "Not eligible for the best pick:
     today's prices invalidated it: " + check.reason`; it moves to the ineligible list (`_closest_key`
     order). Re-sort; the next eligible candidate becomes best. If none is left, `best` is null and
     `no_pick_reason` says "today's prices invalidated the N candidates that qualified (e.g. X: <reason>)".
   - **caution**: a pick warning "Live check (as of 10:15 IST, delayed): caution: <reason>". Only when
     `session_state` is "live" or "closed"; before the open and on holidays the judged session is the one the
     plan was built on, so the read is attached but not warned about.
   - **no_live_data**: a pick warning "Live check skipped: <reason>"; eligibility unchanged.
   - **confirmed / neutral**: no change.
   - Never touch `probability`, `scores`, `rank_score`, `position` or any level.
5. `pick(..., live_check=True)` (CLI `--no-live-check`); `$NSETRADER_LIVECHECK=0` disables it. Existing
   picker tests that pin exact best picks either pass `live_check=False` or assert the new behaviour.

### 6.2 JSON additions (DESIGN §6.1)

- Pick: `"live_check": livecheck.summary(check)` = `{verdict, verdict_label, reason, reasons, score,
  signals, session_state, session_date, as_of, provider, delayed, stale_minutes, badge, note, last_price,
  latest_price, change_pct, vwap, levels}`; null when the check was off.
- Result: `"live_check": {"enabled": true, "checked": 8, "invalidated": 1, "caution": 2, "no_live_data": 0,
  "seconds": 1.9, "budget_s": 25, "session_state": "live", "as_of": "..."}` and one `data.notes` line, e.g.
  "Live check: 8 picks re-read against today's 5-minute bars (moneycontrol, delayed) as of 10:15 IST; 1
  invalidated".

### 6.3 CLI and UI

- CLI: `format_text` adds one line under each pick: `Live check: CONFIRMED (+3) as of 10:15 IST,
  moneycontrol delayed: <reason>`; `python3 -m nsetrader livecheck SYMBOL --entry --stop --target [--mode]
  [--entry-type]` prints `livecheck.format_text`.
- UI: a badge on each pick card from `live_check.badge` (`label`, `tone` good / warn / bad / neutral /
  muted, `title` = the reason as a tooltip) plus "as of HH:MM IST, <provider>, delayed"; an expandable list
  of `signals` (+ / - / neutral markers); an invalidated alternative is shown dimmed with its reason. An
  optional "Re-check now" button calls a new `POST /api/livecheck {"picks": [...]}` -> `check_many` (budget
  15 s), so the badge can be refreshed without a new scan.

### 6.4 Text to add to DESIGN.md

§5, new bullet under "Pinned with the implementation":

> - Live check (`nsetrader/livecheck.py`, docs/design/livecheck.md): after ranking, the top `top + 3`
>   eligible candidates and the listed ineligible ones are re-read against the session's own 5-minute bars and
>   the live quote (`livecheck.check_many`, budget 25 s, never raises). "invalidated" (the stop, the target, a
>   buy-stop's trigger or a market entry's buy limit has traded since the plan's start, or the entry idea
>   expired) makes a candidate ineligible with the reason, so the next eligible one becomes best; "caution"
>   (2+ of 6 bearish same-day signals) and "no_live_data" add a pick warning. It never changes a probability,
>   a score, a level or a quantity. Off with `live_check=False` / `--no-live-check`.

§6.1, in "Keys added by the picker":

> - Pick: `live_check` = `livecheck.summary()` (`verdict` invalidated | no_live_data | caution | confirmed |
>   neutral, `reason`, `score` -3..+3, `signals`, `session_state`, `as_of`, `provider`, `delayed`,
>   `stale_minutes`, `badge`, `note`, ...) or null; result: `live_check` {enabled, checked, invalidated,
>   caution, no_live_data, seconds, budget_s, session_state, as_of}.

§4 (package layout): `livecheck.py   same-day re-check of a pick against the session's bars and quote`.

### 6.5 As built (phase 2, 2026-12-01)

- `pick(..., live_check=None)`: on by default; off when `$NSETRADER_FIXTURES` alone picks the data (like
  `events`), with `$NSETRADER_LIVECHECK=0` or CLI `--no-live-check`; `True` / `False` force it.
  `picker.live_check_enabled()` gives `(enabled, reason)` for `/api/status`.
- Pool as proposed (`elig[:top + 3] + inel[:top]`); when the leaders were invalidated, a second round checks
  the eligible candidates of the new top that the first round did not reach (at most two rounds).
- Budget: `LIVE_BUDGET_S = 25` locally; on Vercel (`$VERCEL`) `min(20, 280 - elapsed - 10)` s from the
  start of `pick()`; under 1 s left the check is skipped and the block says so.
- An invalidated candidate that was already ineligible keeps its reason plus "; today's prices also
  invalidated it: ...". With no eligible candidate left, `no_pick_reason` = "No pick right now: today's prices
  invalidated the N candidates that qualified for the best pick (for example X: <reason>). ...".
- Warnings: "caution" and "no_live_data" warn only while the judged session is live or closed (before the
  open and on holidays the badge says it, a warning would repeat that NSE is shut).
- Result block: `{enabled, checked, invalidated, caution, no_live_data, confirmed, neutral, seconds,
  budget_s, rounds, session_state, session_date, as_of, providers, note}`; off: `{enabled: false, reason,
  checked: 0}`. The note also goes into `data.notes`.
- `POST /api/livecheck` takes `{"pick"}`, `{"symbol", "plan"}` or `{"picks": [...]}` (at most 10; optional
  `horizon` / `mode` of the result) and answers `{symbol, live_check (summary), check (full), checks:
  {symbol: summary}, seconds, budget_s: 15, note, disclaimer}`; a plan that cannot be checked is a 400
  (`field` pick / picks / plan).
- CLI: `python3 -m nsetrader livecheck SYMBOL (--plan JSON|@file | --entry --stop --target [--mode]
  [--entry-type] [--session-date] [--since] [--valid-until]) [--now] [--json]`.
