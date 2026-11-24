# NSE stock finder: local web app

A single page served by a small Python standard-library server on `127.0.0.1`. You enter your capital,
the move you want, the time you can hold and the most you can lose; it answers with one stock, the entry,
the stop, the target, how long the move usually takes, the odds, the position size after Indian charges
and a step-by-step exit plan. Contracts: `docs/DESIGN.md` sections 6.1, 6.2 and 7.

## Run it

```
python3 app/server.py                  # live engine (nsetrader), opens http://127.0.0.1:8765/
python3 app/server.py --mock           # sample answers from app/mock/, no engine and no network needed
python3 app/server.py --mock --port 9000 --no-browser --mock-delay 1
```

In live mode the engine modules are imported on each request. While one is missing (for example
`nsetrader.picker`), the endpoint that needs it answers HTTP 503 with a JSON error naming the module, and
the page tells you to try `--mock`. Nothing else is needed: no pip, no build step, no Node.

## Demo pages (with `--mock`)

| URL | shows |
| --- | --- |
| `/?demo=swing` | 4% in 1 week on NIFTY 50, made on the 24 Nov 2026 holiday (BSE.NS pullback, reward:risk 1.25), its alternatives marked not recommended |
| `/?demo=intraday` | 0.8% intraday at 10:12 on Mon 23 Nov 2026, NSE open (BEL.NS VWAP reclaim; the other candidates are marked not recommended) |
| `/?demo=next` | 1% intraday after the close: a plan for Wed 25 Nov (DRREDDY.NS), every time with its day |
| `/?demo=none` | 10% in 2 days: no pick, the reason, the realistic %, and the closest candidates' full plans marked "Not recommended" |
| `?state=open\|closed\|holiday` | the market moment the mock reports (top bar, intraday vs next-session plan) |
| `?theme=light\|dark` | theme for this visit only; otherwise the page follows the OS and the Light / Dark switch remembers your choice in `localStorage` |

The mock results are fixed samples: your inputs do not change them (the page says "Sample result").

What the page does with a result (DESIGN.md section 7):

- **The answer first.** Under the Entry / Stop / Target / Duration tiles a one-line summary gives the
  quantity, the worst case against your risk budget, the chance of the target first and the ETA; the
  odds and the position come next, then the exit plan. A next-session plan puts the day on every time.
- **Only trades worth taking are recommended.** The engine's rule: a positive expected value,
  reward:risk of at least 1 (`inputs.min_rr`) and at least a 10% chance of the target first counting the
  odds the entry fills (a buy-above entry's odds are shown "if the entry fills", with the overall chance next
  to them). A pick
  with `"eligible": false` shows "Not recommended" and its `ineligible_reason` on its card, its row and
  a copied plan. With no eligible pick the page says why, gives the realistic % of the closest
  candidate, suggests what to change and shows the closest candidates' full plans, clearly marked.
- **No data** (`scanned.with_data == 0`) is an error card with the providers' notes and Retry, not a
  "no stock clears +3%" verdict. A chart that fails to load says so with Retry / Back to 1D.
- **Stale plans.** Once the entry window (`entry.valid_until`) or the session's flat-by has passed,
  the card says so and stops saying "Buy now"; a live intraday result older than 5 minutes says how old
  its prices are.
- **Rupee fields** (`static/money.js`) take `2,500.50`, `30k`, `5L`, `2.5 lakh`, `1cr`, like the CLI;
  plain digits are regrouped as you type, anything else is left alone and either understood when you
  leave the field ("30k" becomes "30,000") or flagged.

## Files

| path | what |
| --- | --- |
| `server.py` | `ThreadingHTTPServer`, endpoints, input validation, job registry (results kept 30 min), mock mode |
| `static/index.html`, `styles.css`, `app.js`, `theme.js` | the UI (plain ES2020, no build). Dark and light themes; the OS preference is the default |
| `static/money.js` | rupee text for the Capital and Max loss fields (no DOM; the tests run it under JavaScriptCore) |
| `static/vendor/lightweight-charts.standalone.production.js` | TradingView Lightweight Charts v4.2.3 (Apache-2.0); attribution logo kept on every chart |
| `mock/*.json` | `/api/status`, `/api/job` results and `/api/chart` answers for `--mock` and the tests |
| `mock/build_mock.py` | rebuilds every mock file from real Moneycontrol bars |
| `mock/ticker.json`, `mock/ticker_open.json`, `mock/build_ticker.py` | the `/api/ticker` samples (NSE closed / open), rebuilt offline from `tests/fixtures/market` through the server's own `build_ticker()` |

## Mock data

Real NIFTY 50 bars from Moneycontrol, captured on 24 Nov 2026 (NSE holiday), last session Mon 23 Nov.
Rebuild (network, through the CA bundle in `./cacert.pem`):

```
python3 app/mock/build_mock.py --raw /tmp/nsetrader-mock-raw     # keeps the raw answers there
python3 app/mock/build_mock.py --raw /tmp/nsetrader-mock-raw --offline
```

The picks come from a small stand-in for the engine inside `build_mock.py` (setups, bootstrap
first-passage simulation, historical analogs) run on exactly the bars written to the chart files, and it
uses `nsetrader.market` (calendar, ticks, flat-by), `nsetrader.symbols` (F&O list, closing-auction bars)
and `nsetrader.costs` (charges, risk-based sizing). So every level in a mock pick matches its chart.
It is not `nsetrader.picker`, but its exit plans use the picker's own rules and wording (breakeven at
+1R or halfway to the target, the session's flat-by, ONE exit order per position: an intraday SL sell
modified into the target or the flat-by sell, a swing GTT OCO; no SL-M), it sizes like the picker on the
orders' worst prices (`costs.order_prices`: the buy limit and the stop's limit), it applies the picker's
recommendation rule and wording (`"eligible"`, `"ineligible_reason"`; the 10% odds count the fill,
p_hit x p_fill; eligible candidates first by p_hit x (0.75 + 0.25 x p_fill), then the rest closest first
by expected value), and the tests check every mock position against `costs.size_position` at those prices. The sample
targets are `--intra-pct 0.8 --swing-pct 4 --next-pct 1.0` (the defaults), chosen so that each sample
except the no-result one has an eligible best pick; the page's `?demo=` presets use the same numbers.

```
python3 app/mock/build_ticker.py      # ticker.json + ticker_open.json from the market fixtures, offline
```

## Tests

```
python3 -m unittest tests.test_server -v
```

Starts the server in mock mode on a free port in a thread and checks every endpoint, the 400s, path
traversal, the Host/Origin/Sec-Fetch-Site checks, that a body left unread by an early error (403, 405,
411, 413, 415) closes the connection so it can never run as a smuggled second request, the job
lifecycle, the result keys of section 6.1, the periods (`Nd`, `Nw`, `Nm`) against `picker.parse_period`,
rupee text against `picker.parse_money`, the ticker, and that the mock picks agree with their own charts,
with `costs.size_position`, with the picker's exit-plan rules and with the recommendation rule. Real
mode runs `nsetrader.picker` through the server on the market fixtures, checks that the daily chart's
EMA 20/50/200 equal the picker's (same 730-day lookback), that chart errors carry no local paths, builds
the ticker from them, and checks the 503 when the picker cannot be imported. The JavaScript is
syntax-checked with JavaScriptCore's `jsc` when it is present, which also runs `money.js`; the colour
tokens in `styles.css` are checked for text >= 4.5:1 and marks >= 3:1 in both themes. Offline.

Screenshots (headless Chrome will not go below 500 px wide, so phone shots go through the DevTools
protocol with device-metrics emulation): `docs/screenshots/`.

## Design notes

- Trading-terminal look: a ticker strip (NSE status, NIFTY 50 with sparkline and breadth, a slow tape
  of the constituents), a candlestick mark, chart-paper grid texture, tabular numerals in tables and
  read-outs. Green / red are kept for up / down, target / stop and gains / losses; blue is the action
  and the entry line. Every text colour is >= 4.5:1 and every mark >= 3:1 on its surface in both themes
  (tested on the tokens: text on the accent uses `--accent-on`, warning-coloured marks `--warning-mark`,
  the "Neither" segment `--neutral-fill`).
- Chart: green hollow candles up, red filled down, volume tinted the same; EMA 20 / 50 / 200 are amber /
  magenta / teal and VWAP is neutral. Those three hues plus the entry blue pass the dataviz validator
  (`validate_palette.py --pairs all`) in light and dark, so at most three coloured lines are shown at
  once (EMA 200 starts hidden on 5-minute charts; the legend buttons toggle each line).
- The chance of the target first is the one hero figure, with a segmented outcome bar (target first /
  neither / stop first) rather than a ring; every chart has a table view.
- All money is shown with `Intl.NumberFormat('en-IN')` (₹1,00,000). All times are IST and say so.
- Keyboard: the tape and the outcome segments are not tab stops (the bar's label and the table carry the
  values); choosing an alternative moves focus to its card's heading; the chart's TradingView link is named.
- Educational tool, not investment advice. Probabilities are simulations from past prices, not promises.
