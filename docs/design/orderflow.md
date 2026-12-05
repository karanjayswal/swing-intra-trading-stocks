# Order flow: sectors and stocks being bought or sold (added 2026-12-05)

The owner asked how order flow can show which sectors are being bought and sold and which stocks inside the bought
sectors, over the last 3 months and the ongoing day. They also asked for an order-flow card on the Analyze page,
with Gemini asked whether each stock leans positive or negative for the next session, 3 sessions and 3 months. This
file is the contract. The owner then asked for a tab of its own with OrderBlock-style market depth, sector flow
lines and a bull / bear board (2026-12-05). The research and its numbers are in [docs/research/orderflow.md](../research/orderflow.md).

## 1. What is measured (proxies: no free source has each trade's buyer or seller)

- **Bulk volume classification** (Easley, López de Prado and O'Hara 2012): delta = value × (2Φ(ΔP / σ) − 1).
  Daily bars come from NSE's bhavcopy (σ = the stock's daily-return volatility over the 63 sessions). The
  session's 1-minute bars come from Moneycontrol (σ = that session's minute-to-minute volatility). This is the
  shape TradingView's cumulative volume delta takes without tick data.
- **Delivery-weighted delta:** the same sign applied to DELIV_QTY × average price. This is the main buying
  measure, because delivery is what stayed after intraday round trips.
- **F&O open-interest states** (NSE `combineoi`, futures-equivalent OI): long build-up, short covering, short
  build-up, long unwinding.
- **Context:** the latest bulk / block deals (net per stock) and NSE's market-wide FII / DII cash figures. The
  FII / DII endpoint is NSE's website API, which is often blocked; when it fails it is left out.
- **Windows:** the latest session ("today"), the last 3 sessions ("3d"), the last 63 sessions ("3m").
- **Net buying % per window:** Σ delta / Σ value. "vs market" subtracts the liquid market's own figure.
  "Rank" is the stock's percentile among the liquid stocks.
- **Sectors:** NSE's industries of NIFTY 500, at least 3 liquid stocks each, value-weighted, with breadth (the
  share of stocks net bought).
- **Liquid** = a median traded value of at least ₹5 crore a day.

## 2. The reading per time frame

- **Engine:** Gemini when `GEMINI_API_KEY` is set (`gemini.generate_json`, 20 stocks a call, the module's
  hourly cap and 24-hour cache), otherwise transparent rules. Each reading names its engine.
- **Gemini's inputs:** the flow numbers and, per time frame, the measured 12-year evidence
  (`nsetrader/data/orderflow_research.json`, built by `scripts/research_orderflow.py`).
- **Gemini's output:** for each time frame, direction positive / negative / unclear, strength weak / moderate
  (never strong) and a one-sentence reason. "will" is replaced by "may". Strength is capped at weak where the
  measured effect is small (not a continuation, or the most-bought fifth was less than 0.5 points apart).
- **Rules fallback:**
  - 3m: positive (weak) in the top fifth with the price up, negative (weak) in the bottom fifth with the price
    down, otherwise unclear.
  - today / 3d: unclear. On NSE history, heavy short-term buying was followed by a small reversal for a single
    stock, too small to lean on.
- **Wording:** "Leans positive (weak)", "Unclear". Every reading sits next to its time frame's measured evidence.
  It is a reading of the flow, not a forecast and not a probability. It never changes the odds (method V), the
  verdict, the agreement or the picker's ranking. The order-flow card does not vote in the verdict.

## 3. Modules and contracts

- **`nsetrader/orderflow.py`** (imports `data`, `market`, `net`, `symbols`; `gemini` when reading):
  - `snapshot(now=None)`: the market-wide windows. Cached in memory and in `<cache>/orderflow/snapshot_<date>.json.gz`
    per last completed session. It reads 64 bhavcopy files and 64 combineoi files, all cached.
  - `intraday(symbol, now=None)`: the live or latest session's 1-minute delta, the last hour, the VWAP side and a
    thinned CVD curve. Cached 5 minutes live. A Moneycontrol provider gap adds `gap_note`.
  - `stock_block(symbol)` and `market_view()`. Offline fixtures read nothing and return `available: false`.
- **Analyze result key `order_flow`** (DESIGN §10.3 KEYS; `CARD_ORDER` places it after the technical card):
  {available, symbol, session, window, sector, windows [{key, label, sessions, delivery_net_pct, vs_market,
  traded_net_pct, ret, rank_pct, sector, sector_rank, sectors, sector_vs_market, reading {direction, strength,
  reason, engine, horizon, label, text, evidence {key, text, stock_ic, t, top_fifth_excess_pct}}}], intraday,
  delivery_pct {3m, 10d, today}, fo {is_fo, counts_3m, last, last_label, change_pct} | null, deals | null, market,
  summary, engine, engine_reason, lean_note, note, sources}.
- **`GET /api/orderflow`** (`market_view`): {kind "orderflow", session, window, live, intraday_session, frames
  [{key, label, sessions, market, sectors [{sector, n, dnet_pct, net_pct, rel_dnet, breadth, median_ret, rank}],
  top [{sector, stocks [symbols]}], sold, evidence}], stocks {symbol: {name, sector, close, windows, deliv_pct_3m,
  deliv_pct_10d, oi_last, intraday, deals_cr, readings}}, intraday {stocks, of, market_net_pct, sectors, note},
  deals, fiidii, engine, engine_reason, lean_note, note, missing_sessions, seconds}.
  - Cached 5 minutes in a session and 30 minutes otherwise; one shared build at a time.
  - The mock server serves `app/mock/orderflow.json`.
  - The 1-minute part reads the 100 most traded liquid stocks.
- **`live_board(now=None)`** (`GET /api/orderflow/board`, cached like `/api/orderflow`; mock sample
  `app/mock/orderflow_board.json`), the Order flow tab's live part, over the liquid F&O stocks:
  - **Market depth:** the stocks by size of move from the previous close (0-1% … 5%+), up and down. The price is
    NSE's official close once the session's bhavcopy is out (Moneycontrol's 1-minute feed can stop early), else
    the last 1-minute bar.
  - **Sector flow:** each NSE industry's equal-weight average move of its F&O stocks from the previous close,
    every 5 minutes (75 marks, 09:20 to 15:30).
  - **Bull / Bear board:** `board_score` averages four readings, each clipped to −1..1: the move against the
    stock's usual move, the 1-minute delta, the last session's OI state (long build-up +1, short covering +0.5,
    long unwinding −0.5, short build-up −1) and 3-session delivery buying vs the market. A stock is listed only
    with at least 3 readings and a score beyond ±0.25 where at least 3 agree (`agree` = the dots). The top
    `BOARD_N` (6) each side get the nearest 15-minute order block (bullish for bulls, bearish for bears) and the
    nearest liquidity below / above as S1 / R1 (`smc.analyze_series` on 15-minute bars built from the 1-minute
    ones, descriptive), plus the Today and 3-day readings. The rest are counted: qualified per side and mixed
    ("choppy").
  - **OI is the last session's**, from NSE's end-of-day file; intraday OI is not free.
- **UI**, in the app's existing formats:
  - **The "Order flow" tab** (`#orderflow`, `app/static/orderflow.js`, between Heat map and US stocks):
    - Market depth (diverging bars and an up / down split).
    - Sector flow (an SVG line chart, the three strongest and weakest labelled, every sector as a chip).
    - The Bull / Bear board (cards with the agreement dots, OI state, 1-minute delta, delivery vs market, VWAP
      side, order block, S1 / R1 and the readings).
    - "Where money went": the Today / 3 days / 3 months sector table and the most-bought stocks of the top
      three sectors, with deals and FII / DII.
    - It refreshes every 5 minutes while the session is live and the tab is shown.
    - Until 2026-12-05 this lived in the heat map as a third view. The owner chose a tab of its own, so the
      heat map is back to Map / Table.
  - **Analyze page:** an "Order flow" card in the big-money card's style: a table by time frame, the reading with
    its reason and evidence, the session's CVD curve, delivery share, F&O OI states and deals.
- **Tests:** `tests/test_orderflow.py`.

## 4. Limits

- **No tick data:** every number here is a proxy.
- **Delivery caveats:** delivery % rises on T2T / ASM stocks and around expiry, and part of delivery is hedged in
  F&O.
- **Large caps weigh more** in the value-weighted sector figures; breadth is shown beside them.
- **Survivorship:** the lists are today's NIFTY 500.
- **Bhavcopy timing:** NSE publishes it in the evening. Before that, "today" in the daily windows is the previous
  session, and the 1-minute delta covers the live session.
- **Gemini isn't tested:** its readings are not backtested (it could know history), which is one more reason they
  sit beside the measured evidence and never change a number.

## 5. Find a trade: order-flow ideas (2026-12-05)

The owner asked for Find a trade to use order flow and Gemini to suggest trades. They chose a separate idea list (the
best pick and the alternatives unchanged) and a short Gemini take per trade, not Gemini choosing the trades.

- **`picker.pick(..., order_flow=None)`**:
  - on by default, off under offline fixtures alone or `$NSETRADER_PICK_ORDERFLOW=0`; CLI `--no-order-flow`;
  - adds `order_flow_ideas`.
  - Long trades only (a short search has none). Skipped when the main search already took
    `ORDER_FLOW_BUDGET_S` (150 s), so it fits Vercel's limit.
- **Window** (`flow_horizon`): the latest session for intraday or up to 2 sessions, 3 sessions up to 10, 3 months
  beyond.
- **Candidates** (`flow_candidates`, at most 40):
  - stocks of the searched list, minus the main picks, with positive delivery buying vs the market over the
    window and a price move that is not negative;
  - those in the window's top 5 bought sectors come first, then by buying.
- **Plans:** the candidates go through the same `_pick` pipeline (classic setups and the five strategies, the
  same sizing, simulation, live check and eligibility; news off). Up to `ORDER_FLOW_IDEAS_N` (3) ELIGIBLE plans
  become ideas, numbered 1..3. With none, `reason` says how many were checked, had a setup and qualified.
- **Each idea** is a Pick (DESIGN §6.1) plus:
  - `order_flow` {horizon, label, delivery_net, vs_market, rank_pct, price_move, sector, sector_rank, sectors,
    oi_last, deliv_pct_3m, reading};
  - `take` {text, engine "gemini" | "rules", note}. One Gemini call (`TAKE_SYSTEM`: only the given numbers, never
    "will", no advice, no new targets, numbers without quote marks) or the rules sentence.
- **Block:** {enabled, horizon, horizon_label, session, evidence, note, candidates, scanned {candidates,
  with_setup, eligible}, picks, engine, engine_reason, reading_engine, reason?}. `format_text` prints
  "ORDER-FLOW IDEAS".
- **UI:** a card after the candidates list in Find a trade ("Order-flow ideas · stocks money flowed into over
  …"), one row per idea:
  - entry, stop, target, quantity, worst case;
  - the order flow with its reading;
  - Gemini's take, and the measured evidence.
- **Honesty:** choosing stocks by flow is not a proven edge. Short windows showed no usable link, and 3 months a
  weak one. The odds are the simulation's. The ideas never change the best pick, the alternatives, a score or a
  probability; `tests/test_picker_orderflow.py` checks that the main result is identical with the ideas on and off.

