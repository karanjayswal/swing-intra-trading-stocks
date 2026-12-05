# Order flow on NSE from free data: which sectors and stocks are being bought (research)

Run 2026-12-05 by `scripts/research_orderflow.py` on today's NIFTY 500 (stocks with a median traded value of at least
₹5 crore a day, 492 of them; sectors with at least 3 such stocks). Window: the last 63 sessions, 2 Sep to 4 Dec 2026,
plus the latest session, Fri 4 Dec 2026. Descriptive: what happened, not a forecast, not investment advice.

## 1. What order flow is, and what we can and cannot see

Order flow is the stream of executed trades classified by who was the aggressor: a buyer lifting the offer or a seller
hitting the bid. Its tools (footprint charts, bid/ask delta, cumulative volume delta, absorption, imbalances) need
**tick-by-tick trades with the side, or the order book**. NSE sells that data; no free source gives it, and NSE's website
API answers 403 to automated clients (2026-12-03). So true order flow is out of reach here, and anything built on free
data is a **proxy**. These proxies are reachable from this network (checked 2026-12-05):

| Source (free, keyless) | What it gives | Order-flow use |
|---|---|---|
| NSE `sec_bhavdata_full` (daily, archives) | OHLC, volume, turnover, **delivery quantity and %** | delivery-weighted delta: positional money, not intraday round trips |
| Moneycontrol 1-minute bars (latest ~5 sessions) | price and volume per minute | bulk volume classification = an intraday delta and its cumulative curve |
| NSE `combineoi` (daily, archives) | futures-equivalent open interest of the 219 F&O stocks | long build-up / short covering / short build-up / long unwinding |
| NSE F&O UDiFF bhavcopy, participant-wise OI and volume | per contract OI; client / FII / DII / prop positions | finer F&O flow (not used yet) |
| NSE `bulk.csv`, `block.csv` (latest session) | large deals with the client and side | net big-ticket buying per stock |
| NSE FII / DII cash figures | market-wide net buy / sell | context only (not per sector) |

## 2. Method

- **Bulk volume classification** (Easley, López de Prado and O'Hara, 2012). A bar's buy share is Φ(ΔP / σ), so its
  signed value ("delta") = traded value × (2Φ(ΔP / σ) − 1). On daily bars σ is the stock's daily-return volatility in
  the window. On 1-minute bars σ is that session's minute-to-minute volatility, which makes it a fair stand-in for a tick-rule delta.
- **Delivery-weighted delta** (NSE only): the same sign on the delivered value (DELIV_QTY × average price). Delivery
  is what buyers took into demat, so this is the part of the flow that stayed, the closest free proxy for
  accumulation and distribution.
- **Net buying %** = Σ delta / Σ value, for a stock or a sector (value-weighted, so large caps weigh more). **vs market**
  subtracts the whole market's figure: up days carry more volume, so nearly every sector shows net buying in raw terms
  (market: +6.6% delivery, +9.8% traded value over the 3 months).
- **Breadth** = the share of a sector's stocks with positive delivery net buying (so one giant stock can't carry it).
- **F&O OI states** per day from price change × OI change; counted over the window and named for the latest session.
- Sectors are NSE's industries of NIFTY 500: every stock in exactly one.

## 3. Results: the last 3 months (2 Sep to 4 Dec 2026)

Ranked by delivery net buying. Today's columns are Fri 4 Dec: the day's delivery net and the 1-minute delta.

| Sector | Stocks | Delivery net | vs market | Traded-value net | Breadth | Median 3m return | 4 Dec delivery | 4 Dec 1-min |
|---|---|---|---|---|---|---|---|---|
| Telecommunication | 9 | +13.9% | **+7.3%** | +12.4% | 78% | −13.4% | −10.3% | +2.7% |
| Consumer Services | 23 | +11.0% | **+4.4%** | +13.8% | 74% | −2.1% | −7.4% | +0.2% |
| Financial Services | 97 | +10.8% | **+4.3%** | +11.0% | 62% | −3.5% | +26.1% | +3.9% |
| Services | 14 | +10.8% | **+4.2%** | +15.8% | 79% | +2.6% | +14.2% | −0.8% |
| Media | 4 | +9.4% | +2.9% | +16.4% | 50% | +9.6% | +26.5% | +1.5% |
| FMCG | 27 | +8.8% | +2.2% | +14.4% | 70% | +2.8% | +38.6% | +2.5% |
| Construction | 13 | +8.0% | +1.4% | +15.6% | 69% | −10.8% | −37.1% | −3.0% |
| Information Technology | 25 | +8.0% | +1.4% | +13.5% | 72% | −0.6% | +50.6% | +4.2% |
| Healthcare | 44 | +7.6% | +1.0% | +13.7% | 64% | +3.9% | −4.4% | +4.8% |
| Realty | 11 | +6.6% | 0.0% | +9.2% | 73% | +4.2% | +13.5% | +2.9% |
| Oil, Gas & Fuels | 19 | +5.0% | −1.6% | +9.0% | 74% | −1.8% | +19.8% | +4.9% |
| Auto & Components | 40 | +4.2% | −2.4% | +7.7% | 70% | +0.1% | −8.0% | +3.4% |
| Chemicals | 26 | +2.1% | −4.5% | +6.6% | 58% | −5.1% | −3.4% | +3.9% |
| Textiles | 5 | +1.0% | −5.5% | +21.6% | 60% | −0.5% | −56.2% | +12.5% |
| Construction Materials | 11 | +0.4% | **−6.2%** | +4.0% | 73% | −6.3% | −62.8% | −9.3% |
| Consumer Durables | 16 | +0.1% | **−6.5%** | +10.3% | 56% | −2.5% | −47.7% | −7.8% |
| Capital Goods | 68 | −0.9% | **−7.5%** | +5.2% | 51% | −9.3% | −30.9% | −0.3% |
| Metals & Mining | 20 | −4.1% | **−10.6%** | −2.6% | 35% | −12.6% | −11.2% | +1.5% |
| Power | 19 | −4.6% | **−11.2%** | +0.9% | 42% | −4.3% | −53.7% | −0.4% |

- **Most bought (vs market):** Telecommunication, Consumer Services, Financial Services, Services.
- **Most sold:** Power, Metals & Mining, Capital Goods, Consumer Durables, Construction Materials.
- **Telecom is bought into a falling sector** (median −13.4%). Its value-weighted figure leans on Bharti Airtel
  (+19% delivery net, +9% in 3 months). This pattern is called absorption, and it is not a signal by itself.

### Stocks with the most delivery buying inside the top three sectors

| Sector | Stock | Delivery net | 3m return | Delivery % (3m → last 10 days) | F&O OI days (up / down) | 4 Dec delivery | 4 Dec 1-min | 4 Dec OI |
|---|---|---|---|---|---|---|---|---|
| Telecom | BHARTIARTL | +19.0% | +9.2% | 67.0 → 64.1 | 31 / 31 | −12.2% | +2.6% | long unwinding |
| Telecom | BHARTIHEXA | +13.0% | 0.0% | 56.2 → 56.4 | not F&O | −44.0% | −8.0% | |
| Telecom | INDUSTOWER | +6.7% | +0.3% | 57.2 → 58.5 | 28 / 34 | −17.6% | +20.6% | short build-up |
| Consumer Services | EIHOTEL | +36.9% | +19.3% | 48.8 → 47.2 | not F&O | −71.2% | +5.3% | |
| Consumer Services | ITCHOTELS | +35.5% | +22.9% | 51.3 → 49.9 | not F&O | −2.1% | +28.9% | |
| Consumer Services | PWL | +28.4% | +21.0% | 31.9 → 33.6 | not F&O | +14.2% | −0.1% | |
| Consumer Services | INDHOTEL | +27.6% | +26.2% | 61.1 → 62.6 | 37 / 25 | +22.4% | +2.6% | short covering |
| Consumer Services | MEESHO | +17.0% | +31.0% | 45.3 → 50.7 | not F&O | +42.2% | +9.2% | |
| Financial Services | PNB | +31.8% | +29.4% | 43.9 → 41.0 | 35 / 27 | +78.5% | +3.8% | short covering |
| Financial Services | ANGELONE | +29.8% | +38.3% | 34.3 → 33.8 | 37 / 25 | −32.6% | −0.8% | long unwinding |
| Financial Services | BSE | +27.9% | +27.1% | 39.0 → 37.6 | 38 / 24 | +35.4% | +9.3% | long build-up |
| Financial Services | CENTRALBK | +27.4% | +8.5% | 46.8 → 45.2 | not F&O | +60.8% | +8.4% | |
| Financial Services | KOTAKBANK | +25.1% | +24.7% | 66.1 → 61.4 | 33 / 29 | +91.1% | +6.1% | long build-up |

The full lists (8 per sector, every liquid stock, the latest session's figures) are in `.cache/orderflow/orderflow.json`
after a run.

## 4. The latest session (Fri 4 Dec 2026)

- **Market:** delivery net +7.3%, 1-minute net +2.5%. NSE cash figures: DII net **+₹743 crore**, FII / FPI net **−₹456 crore**.
- **Bought on the day:** IT (+50.6% delivery net, +4.2% 1-minute), FMCG (+38.6%), Financial Services (+26.1%, +3.9%);
  1-minute buying was strongest in Oil & Gas (+4.9%) and Healthcare (+4.8%).
- **Sold on the day:** Construction Materials (−62.8% delivery, −9.3% 1-minute, 9% breadth), Power (−53.7%), Consumer
  Durables (−47.7%, −7.8%), Construction (−37.1%), Capital Goods (−30.9%).
- **Bulk / block deals** that day were all small caps (STYLEBAAZA +₹30 crore, AIRPRO +₹20 crore, DCXINDIA +₹11 crore,
  AEROPLANE −₹10 crore). None touched the sectors above.
- One day's delivery figure is mostly that day's price direction weighted by delivery, so it swings hard. The
  3-month figure is the meaningful one. "Ongoing day" means the live session on a trading day; 5 Dec is a Saturday,
  so this is Friday's close. During market hours the same 1-minute measure runs on the bars so far.

## 5. Does it predict anything? (validation, 12 years)

Test: on 191 NIFTY 200 stocks, Jul 2015 to Nov 2026, every 21 sessions (133 dates), I rank sectors and stocks by their
3-month traded-value net (the daily-bar version above) and compare with the next 21 sessions' return. The measure is
the Spearman rank correlation (IC) per date, averaged. |t| above 2 would be meaningful.

| Test | Mean IC | t | Dates positive |
|---|---|---|---|
| Sector 3-month flow → next month | +0.033 | 1.36 | 59% |
| Sector 3-month momentum (price only) → next month | +0.026 | 0.92 | 57% |
| Sector flow after removing momentum → next month | +0.034 | 1.51 | 56% |
| Stock 3-month flow → next month | +0.006 | 0.56 | 58% |
| Stock 5-day flow → next 5 days | −0.018 | −1.80 | 45% |
| Top-third flow stocks inside the 3 top-flow sectors vs their sector, next month | −0.10 points | | 50% |

The honest reading:
- **Sector flow leans the right way** and does slightly better than price momentum, but at t = 1.4 to 1.5 it is
  **not statistically reliable**.
- **Picking stocks by flow added nothing:** the strongest-flow stocks inside the strongest sectors did no better than
  their sector the next month.
- **Very short-term flow tends to reverse a little:** heavy 5-day buying was followed by slightly weaker 5-day returns,
  t = −1.8.
- **The delivery-weighted measure could not be tested over 12 years**, because that needs one bhavcopy per session
  (about 3,000 files). The cache keeps every file read, so a 1 to 2 year test is possible later.

So order flow from free data is a good **description** of where money went: sectors and stocks under accumulation or
distribution. It is not shown to be a **forecast**. If it goes into the app, it should be presented like the heat map:
the past, never a chance, never changing a probability.

## 5b. The three time frames (12 years, same-length flow vs the same-length future)

Added 2026-12-05 for the app's readings (`nsetrader/data/orderflow_research.json`). Each date: flow over the last 1, 3
or 63 sessions against the return over the next 1, 3 or 63 sessions, 191 NIFTY 200 stocks, Jul 2015 to Dec 2026. The
3-month t is adjusted for overlapping windows (dates every 21 sessions, 63-session look-ahead: divided by √3).

| Time frame | Dates | Stock rank IC (t) | After removing momentum | Sector rank IC (t) | Most-bought fifth vs all stocks | Reading |
|---|---|---|---|---|---|---|
| Next session | 2,802 | −0.018 (−7.8) | −0.015 | +0.026 (4.9) | +0.02 points (51% of dates) | a small reversal, nil in practice |
| Next 3 sessions | 934 | −0.025 (−6.4) | −0.011 | +0.017 (1.8) | −0.07 points (46%) | a small reversal |
| Next 3 months | 131 | +0.029 (1.7 adjusted) | +0.022 | +0.050 (1.9) | +2.10 points (70%); +3.26 inside the top sectors | weak continuation |

So for a single stock, very short-term buying is followed by a slightly weaker move. That's the short-term reversal
known from many markets, and it's too small to use after costs. Three-month buying is followed by a slightly better
3 months, which is consistent with momentum, and it's weak. At the sector level, today's buying slightly continues
the next day. These are what the app shows next to every reading.

## 6. Limits

- **All proxies:** no tick data, no aggressor side, no order book. The bulk volume classification assumes up moves
  are buyer-driven, which is true on average but not trade by trade.
- **Delivery has caveats:** delivery % also rises on T2T / ASM stocks and on F&O expiry days, and part of delivery is
  hedged by F&O positions.
- **Large caps dominate the value-weighted sector figures.** Breadth is shown alongside to balance that.
- **Survivorship:** the sector lists are today's NIFTY 500.
- **F&O stocks stop at 15:15:** their 1-minute bars end there (closing auction, 3 Aug to 4 Dec 2026), so "last
  hour" is 14:15 to 15:15.
- **Sources not used yet:** NSE's participant-wise OI (client / FII / DII / prop) and the per-contract F&O
  bhavcopy would add who is long or short in derivatives.

Reproduce: `python3 scripts/research_orderflow.py` (about 4 minutes cold, 15 seconds warm; `--no-intraday`,
`--no-validate`, `--sessions N`).
