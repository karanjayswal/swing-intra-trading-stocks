# Indian market rules for the NSE cash market (research notes)

**As of 2026-11-24** (a trading holiday: Prakash Gurpurb). This file backs the numbers in
`nsetrader/data/charges.json`, `nsetrader/data/tick_sizes.json` and DESIGN.md §3. Every row names a
source (list at the end, `[Sn]`), the date it was read and a confidence level:

- **High**: read today from the primary document (SEBI, NSE, Budget, the Act, the broker's own page).
- **Medium**: the broker's page conflicts with itself or with another of its pages, or only a
  secondary source was available.
- **Low**: inferred, and not yet published by anyone.

Educational notes, not tax or investment advice.

## Summary

| topic | in force on 2026-11-24 | coming / changed | conf. | src |
| --- | --- | --- | --- | --- |
| Intraday (MIS) charges, Zerodha | brokerage lower of 0.03% or ₹20 per order; STT 0.025% on the sell; NSE 0.00307% each side; SEBI ₹10/crore; stamp 0.003% on the buy; GST 18% on brokerage + NSE + SEBI | none announced | High | S1 S4 S5 S6 S7 |
| Delivery (CNC) charges, Zerodha | brokerage ₹0; STT 0.1% on the buy and the sell; NSE 0.00307% each side; SEBI ₹10/crore; stamp 0.015% on the buy; DP ₹13 + GST = ₹15.34 per scrip on the sell; GST 18% | none announced | High | S1 S4 S5 S6 S7 |
| ₹1,00,000 round trip, flat price (Zerodha) | intraday **₹82.68** (0.083%); delivery **₹237.82** (0.238%) | | High | §1.4 |
| Budget 2026 (1-Feb-2026) | equity cash STT **unchanged**. Futures STT 0.02% → 0.05%; options 0.1% → 0.15% (premium) and 0.125% → 0.15% (exercise), from 1-Apr-2026 | | High | S1 S2 S3 |
| NSE transaction charge | ₹306.99 + ₹0.01 IPFT = ₹307 per crore each side (0.00307%), from 1-Mar-2026 | | High | S4 |
| Tick size, equity cash | <₹250: 0.01; ₹250–1,000: 0.05; >1,000–5,000: 0.10; >5,000–10,000: 0.50; >10,000–20,000: 1.00; >20,000: 5.00. Set **monthly** from the previous month-end close; all stocks, F&O or not; ETFs excluded | | High | S12 S13 S14 S16 |
| Pre-open (call auction) | 09:00–09:05 limit and market orders; 09:05–09:10 limit only (random close 09:08–09:10); 09:10–09:12 matching; 09:12–09:15 buffer | changed 7-Sep-2026 | High | S17 S22 |
| Continuous trading | **F&O stocks ("CAS stocks") 09:15–15:15**; all other stocks 09:15–15:30 | **from 7-Dec-2026 every stock 09:15–15:30** | High | S17 S19 S20 S21 |
| Closing Auction Session (CAS stocks) | 15:15–15:35 (orders 15:20–15:30, random close 15:28–15:30) | from 7-Dec-2026: 15:30–15:40 (orders 15:31–15:40, random close 15:38–15:40, matching 15:40–15:45) | High | S17 S20 S21 |
| Post-close session | 15:50–16:00 at the closing price | unchanged | High | S17 S21 |
| Equity F&O close | 15:40 | 15:45 from 7-Dec-2026 (expiring index contracts stop at 15:30 on expiry day) | High | S17 S20 |
| Muhurat 2026 | Sun 8-Nov-2026 (past): pre-open 14:05–14:20, continuous trading from 14:20, closing 15:15 (CAS stocks) / 15:30 (others) | | High | S24 |
| 2027 holiday list | **not published** (NSE holiday API has only 2026; no NSE CM circular up to 24-Nov). The 2026 list came out on 12-Dec-2025 | expect mid-December | High | S25 S26 |
| MIS auto square-off | Zerodha 15:12 (CAS stocks) / 15:25 (others); Upstox 15:10 / 15:25; Angel One 15:10 (equity); Groww 15:05 / 15:20 | after 7-Dec-2026: not announced yet | Medium | S27–S31 |
| Square-off penalty | Zerodha ₹50 + GST per order; Upstox ₹75 + GST (Plus plan: ₹50); Groww ₹50 + GST per position; Angel One normal brokerage only | | High | S7 S9 S10 S11 |
| Intraday leverage | at most 5x: at least 20% upfront margin (VaR + ELM) | | High | S32 S27 |
| Price bands | 2 / 5 / 10 / 20% per stock (from NSE's `sec_list.csv`); F&O stocks have no fixed band but a dynamic 10% operating range; ±3% inside CAS; index circuit breakers at 10 / 15 / 20% | | High | S33 S17 |
| Surveillance | ASM (long and short term), GSM, ESM: 100% margin, trade-for-trade, smaller bands. The scanner should exclude these stocks | | High | S34 |
| Settlement | T+1 rolling for everything; optional T+0 (09:15–13:30) for an eligible list | | High | S35 |
| Taxes | intraday = speculative business income at slab rates; delivery held ≤ 12 months: STCG 20%; > 12 months: LTCG 12.5% above ₹1.25 lakh. STT is deductible from business income but not in computing capital gains (Income-tax Act 2025, in force 1-Apr-2026) | | High | S38 S3 |

## 1. Charges: equity cash on NSE

### 1.1 Statutory and exchange levies (same at every broker)

| levy | intraday (MIS) | delivery (CNC) | since | conf. | src |
| --- | --- | --- | --- | --- | --- |
| STT | 0.025% of the **sell** value | 0.1% of the buy **and** of the sell | rates unchanged by Budget 2026 (NSE table "w.e.f. 1-Apr-2026" shows the same rates for both periods) | High | S1 S2 S3 |
| NSE transaction charge | 0.00307% each side (₹307/crore) | same | 1-Mar-2026: ₹306.99 charge + ₹0.01 IPFT. Before that, ₹297 + ₹10 IPFT = the same ₹307 total | High | S4 |
| NSE IPFT | ₹0.01/crore, **inside** the 0.00307% | same | 1-Mar-2026 (it was ₹10/crore 2023–Feb 2026) | High | S4 |
| SEBI turnover fee | ₹10/crore (0.0001%) each side | same | SEBI (Stock Brokers) Regulations 2026 schedule | High | S5 S1 |
| Stamp duty | 0.003% (₹300/crore), **buy** side only | 0.015% (₹1,500/crore), buy side only | 1-Jul-2020 (Finance Act 2019 amendment of the Indian Stamp Act) | High | S6 S1 |
| GST | 18% of brokerage + NSE charge + SEBI fee (+ DP charge and square-off fee). Never on STT or stamp | same | | High | S1 S7 |

BSE differs (transaction charge 0.00375% for groups A/B). We trade NSE only.

### 1.2 Brokers (Zerodha is the reference)

| | Zerodha | Upstox | Groww | Angel One |
| --- | --- | --- | --- | --- |
| Intraday brokerage | lower of 0.03% or ₹20 per executed order | lower of 0.1% or ₹20 | lower of 0.1% or ₹20, min ₹5 | lower of 0.1% or ₹20, min ₹5 |
| Delivery brokerage | ₹0 | ₹20 per executed order | lower of 0.1% or ₹20, min ₹5 | lower of 0.1% or ₹20, min ₹5 (₹0 for the first 30 days, up to ₹500) |
| DP charge (delivery sell, per scrip per day) | ₹13 + GST = **₹15.34** (CDSL ₹3.50 + Zerodha ₹9.50) | ₹20 + GST = ₹23.60 (CDSL ₹3.50 + ₹16.50) | ₹20 + GST (CDSL ₹3.50 + ₹16.50; Groww part ₹0 under ₹100 debit) | ₹20 + GST (CDSL ₹3.50 + ₹16.50) |
| Auto square-off fee | ₹50 + GST per order | ₹75 + GST (Plus: ₹50) | ₹50 + GST per position | none beyond brokerage |
| Page read 2026-11-24 | S7 | S9 | S10 | S11 |
| Confidence | High | High. The page omits SEBI from its GST list; NSE says GST applies to it | Medium. The page still lists IPFT 0.0001% separately, which is stale since 1-Mar-2026 | Medium. Shows NSE 0.0030699% + IPFT 0.0000001%, which totals 0.00307% |

Women first holders get ₹0.25 off the CDSL fee everywhere. Zerodha charges ₹20 extra per order on
accounts in debit (ignored).

### 1.3 How `charges.json` is laid out

`charges.json` documents itself in its `_doc` field. In short:

- `products.MIS|CNC` holds the levies: `stt`, `exchange_txn`, `stamp` (each `{buy, sell}` rates) and `gst_on`.
- `brokers.<name>.MIS|CNC` holds `brokerage` (`rate`, `min_per_order`, `max_per_order`,
  `flat_per_order`), `dp_per_scrip_sell` (before GST) and `auto_square_off_fee`.
- `broker` is the default (`zerodha`). `gst_rate` and `sebi_fee_rate` are global.

The formula is the one Zerodha's own calculator uses [S8]:

```
brokerage = per leg: 0 if no leg, else flat, or clamp(value*rate, min, max); round to paise
stt       = round_rupee(buy*stt.buy + sell*stt.sell)
exchange  = round_paise((buy+sell)*0.0000307)
sebi      = round_paise((buy+sell)*0.000001)
stamp     = round_rupee(buy*stamp.buy)
dp        = dp_per_scrip_sell if sell > 0 (CNC only)
gst       = round_paise(0.18 * sum(gst_on components))
total     = brokerage + stt + exchange + sebi + stamp + gst + dp
```

STT and stamp duty round to the rupee (half up). Everything else rounds to paise.
`worked_examples` in the file are test vectors produced with exactly this formula.

### 1.4 Worked examples (NSE, Zerodha)

**₹1,00,000 intraday round trip** (buy ₹1,00,000, sell ₹1,00,000, product MIS):

| component | buy side | sell side | total |
| --- | ---: | ---: | ---: |
| brokerage (0.03% = ₹30, capped at ₹20) | 20.00 | 20.00 | 40.00 |
| STT 0.025% on the sell | – | 25.00 | 25.00 |
| NSE transaction 0.00307% | 3.07 | 3.07 | 6.14 |
| SEBI ₹10/crore | 0.10 | 0.10 | 0.20 |
| stamp 0.003% on the buy | 3.00 | – | 3.00 |
| GST 18% of (40 + 6.14 + 0.20 = 46.34) | | | 8.34 |
| **total** | | | **₹82.68** (0.083% of ₹1 lakh; break-even move about 0.0827%) |

**₹1,00,000 delivery round trip** (product CNC):

| component | buy side | sell side | total |
| --- | ---: | ---: | ---: |
| brokerage | 0 | 0 | 0.00 |
| STT 0.1% each side | 100.00 | 100.00 | 200.00 |
| NSE transaction 0.00307% | 3.07 | 3.07 | 6.14 |
| SEBI ₹10/crore | 0.10 | 0.10 | 0.20 |
| stamp 0.015% on the buy | 15.00 | – | 15.00 |
| DP charge (before GST) | – | 13.00 | 13.00 |
| GST 18% of (0 + 6.14 + 0.20 + 13.00 = 19.34) | | | 3.48 |
| **total** | | | **₹237.82** (0.238%) |

With a 3% move (sell ₹1,03,000): intraday ₹83.79, delivery ₹240.93.

The same ₹1,00,000 trades at the other brokers: intraday ₹82.68 everywhere (₹1 lakh is over the ₹20
cap at every broker); delivery ₹293.28 at Upstox, Groww and Angel One (₹40 brokerage, ₹20 DP and
their GST). The brokers differ on small orders. ₹10,000 intraday costs ₹10.82 at Zerodha and ₹27.34
at the others; ₹10,000 delivery costs ₹38.08 at Zerodha, ₹69.94 at Groww and Angel One, and ₹93.54
at Upstox.

## 2. Tick size

- **Rule:** the price-linked tick from NSE/CMTR/62174 (24-May-2024, effective 10-Jun-2024: ₹0.01
  below ₹250). It was extended by **NSE/CMTR/67133** (13-Mar-2025, effective 15-Apr-2025) to:

  | price | below 250 | ≥ 250 to 1,000 | > 1,000 to 5,000 | > 5,000 to 10,000 | > 10,000 to 20,000 | > 20,000 |
  | --- | --- | --- | --- | --- | --- | --- |
  | tick ₹ | 0.01 | 0.05 | 0.10 | 0.50 | 1.00 | 5.00 |

  The table is restated in the CM Consolidated Circular NSE/CMTR/73927 (28-Apr-2026, ch. 3.3).
  NSE/CMTR/76441 (21-Sep-2026) shows it unchanged while moving only the block-deal window to ₹0.01
  [S12 S13 S14]. **High.**
- **Determined by the month-end close, not the live price.** NSE reviews every security monthly. The
  closing price on the last trading day of the previous month fixes the tick for the next month. New
  issues use the IPO price or the close three days before listing. Splits and bonuses keep the old
  tick until the next review. The authoritative per-stock tick is in NSE's daily security file.
  Because the ticks nest (each divides the next), rounding with the coarser tick near a band edge is
  always valid.
- **Scope:** every security in series EQ, T0, BE, BZ, BO, RL, AF (and their BL series), whether or
  not it is in F&O. Stock futures use their underlying's tick. ETFs are excluded: they use ₹0.01, and
  new gold ETFs ₹0.05 (NSE/CMTR/76101). The CAS uses the normal tick (NSE/CMTR/77355).
- **Verified empirically:** in the 23-Nov-2026 bhavcopy, every open, high, low and last price of all
  2,314 EQ-series stocks in `EQUITY_L` sits on the grid this table gives for their 30-Oct-2026 close.
  There are 0 exceptions [S16].
- **`tick_sizes.json`** uses the §4.2 schema. NSE's upper limits 1,000 / 5,000 / 10,000 / 20,000 are
  inclusive, but `max_price` is exclusive, so the file uses 1000.01 / 5000.01 / 10000.01 / 20000.01.
  That is exact for prices in paise. The loader in `market.py` reads it; I checked the boundaries
  with `tick_size()`.

## 3. Sessions, auctions, Muhurat, holidays

### 3.1 Normal day, now (until Friday 4-Dec-2026)

"CAS stocks" are securities with derivatives on any exchange, i.e. the F&O list, which covers most of
NIFTY 100/200. The closing auction started on **3-Aug-2026** (SEBI circular 16-Jan-2026; NSE SOP
NSE/CMTR/73362) [S17 S18 S19].

| time (IST) | CAS stocks | other stocks |
| --- | --- | --- |
| 08:45–09:00 | block deal window 1 | same |
| 09:00–09:15 | pre-open call auction (new structure since 7-Sep-2026, see 3.3) | same |
| 09:15 | continuous trading opens | same |
| 15:00–15:15 | VWAP here is the CAS reference price | – |
| **15:15** | **continuous trading ends**; 15:15–15:20 reference price and transition, no orders | continuous trading continues |
| 15:20–15:25 | CAS order entry, limit and market | |
| 15:25–15:30 | limit only, market orders locked; random close 15:28–15:30 | |
| 15:30–15:35 | matching; the equilibrium price is the official close (±3% band around the reference) | **15:30** close = VWAP of 15:00–15:30 |
| 15:40 | F&O closes | |
| 15:50–16:00 | post-close session at the closing price | same |

Stop-loss, iceberg and disclosed-quantity orders are not allowed in CAS. Stop-loss orders pending at
15:15 are **cancelled**, not carried over. Zerodha says GTT and alerts stop triggering after 15:15 for
CAS stocks [S28].

### 3.2 From Monday 7-Dec-2026 (SEBI circular 15-Oct-2026; NSE/CMTR/77355 of 6-Nov-2026)

Continuous trading runs **09:15–15:30 for every stock** again. For CAS stocks, the auction follows:

- 15:30–15:31: reference price (VWAP of 15:15–15:30) and transition.
- 15:31–15:36: limit and market orders.
- 15:36–15:40: limit only, random close 15:38–15:40.
- 15:40–15:45: matching.
- 15:50–16:00: post-close.

Index and stock F&O trade to 15:45. Expiring index contracts stop at 15:30 on expiry day. F&O expiry
settlement returns to the VWAP of the last 30 minutes of continuous trading. Carrying pending iceberg
orders into the CAS starts later, on 8-Feb-2027 [S20 S21]. **High.**

### 3.3 Pre-open (since 7-Sep-2026)

- 09:00–09:05: limit and market orders.
- 09:05–09:10: limit only, with no change or cancel for market orders; random close 09:08–09:10.
- 09:10–09:12: matching. The opening price is set here.
- 09:12–09:15: buffer.

Before 7-Sep-2026 it was 09:00–09:08 for order entry, then matching from 09:08 [S22]. NSE's own
"market timings" web page (updated 11-Nov-2026) still shows the old 09:08 close and a 15:40–16:00
closing session. It is stale, so don't scrape it; the circulars are the authority [S23]. **High.**

### 3.4 Muhurat 2026, holidays

- **Muhurat 2026** (Diwali Laxmi Pujan, Sunday 8-Nov-2026, already past) [S24]:
  - 13:50–14:05: block deals.
  - 14:05–14:20: pre-open.
  - 14:20: continuous trading opens.
  - Close at 15:15 for CAS stocks (then CAS 15:15–15:35) and 15:30 for others.
  - 15:50–16:00: post-close.

  Trades settle normally. It was an afternoon session in 2026, not an evening one.
- **2026 holidays:** NSE/CMTR/71775 (12-Dec-2025) plus NSE/CMTR/72260 (12-Jan-2026), which added
  15-Jan-2026 for the Maharashtra municipal elections. Together they match the 20 CM rows in NSE's
  API and DESIGN §3 [S25].
- **2027 holidays: not published as of 2026-11-24.** NSE's holiday-master API returns only 2026 rows
  for CM, and NSE's circulars API lists no CM holiday circular up to 24-Nov-2026 [S26]. Last year's
  list came on 12-Dec-2025, so expect mid-December. **Do not edit `nse_holidays.json` from here.**
  This is for the foundation owner: refresh when the circular appears, and until then the "not
  published" warning applies (DESIGN §3).

### 3.5 What this means for data and bars

- Since 3-Aug-2026 the official close of a CAS stock (bhavcopy `CLOSE_PRICE`) is the auction price.
  Example: RELIANCE on 23-Nov-2026 closed at 1,351.00 in both the bhavcopy and the auction print.
- Moneycontrol 5-minute bars for a CAS stock between 15:15 and 15:25 are placeholders until 4-Dec.
  They are flat OHLC, and one RELIANCE bar showed **negative volume** (−12,666,176). A bar stamped
  15:30 then carries the auction print (11.3 M shares). Non-CAS stocks show normal bars to 15:25,
  then a zero-volume 15:30 stamp.
- Recommendation for `data.py`: for CAS stocks on dates before 7-Dec-2026, drop the 15:15–15:25
  bars. Treat the 15:30 stamp as the closing auction print, not as a continuous bar.
- From 7-Dec-2026 the auction print will come about 15:40–15:45, outside 09:15–15:30.

## 4. Intraday specifics

### 4.1 MIS auto square-off and penalties

| broker | CAS (F&O) stocks | other stocks | F&O | penalty | conf. | src |
| --- | --- | --- | --- | --- | --- | --- |
| Zerodha | **15:12** | 15:25 | 15:26 | ₹50 + GST per order | High (support page and bulletin of 23-Nov-2026) | S27 |
| Upstox | 15:10 | 15:25 | 15:25 | ₹75 + GST (Plus ₹50) | High (announcement, effective 11-Sep-2026) | S29 S9 |
| Angel One | 15:10 (equity MIS), 15:05 robo | 15:10 (no split given) | 15:20 | none beyond brokerage | Medium. The SmartAPI notice from 3-Aug-2026 says 15:10; the support page still says 15:15 | S31 S11 |
| Groww | 15:05 | 15:20 | 15:20 | ₹50 + GST per position | Medium. The CAS blog (29-Jul-2026) gives 15:05 / 15:20; the help page still says 15:20 for all | S30 |

- After 7-Dec-2026 no broker has announced new times yet. Brokers will probably go back to about
  15:20–15:25 for every stock once continuous trading runs to 15:30 (**Low**; recheck the week
  before).
- With the brokers' current times, **an intraday plan in a CAS stock must be out by 15:05** until
  4-Dec-2026. The contract change for this is in §6.
- After a broker's square-off time you cannot open new MIS positions or convert to MIS.

### 4.2 Leverage

SEBI requires upfront collection of VaR + ELM in the cash segment. Under SEBI circular
SEBI/HO/MIRSD/DOP/CIR/P/2020/173 (15-Sep-2020), "if TM / CM collects minimum 20% upfront margin in
lieu of VaR and ELM … penalty … shall not be applicable". Peak-margin rules have been fully in force
since 1-Sep-2021. So intraday equity leverage is **at most 5x** (20% margin, higher for volatile
stocks); Zerodha's bulletin of 23-Nov-2026 says "5X (20% … VaR+ELM+Adhoc)" [S32 S27]. **High.** We
use no leverage: position size is capped at the capital.

### 4.3 Price bands and circuit breakers

- Daily price bands are 2%, 5%, 10% or 20% either way. Stocks with derivatives have **no fixed
  band**, only a 10% operating range that is flexed dynamically [S33].
- NSE revises bands through surveillance circulars (e.g. 3,561 securities effective 8-Oct-2026). The
  current band per stock is in `https://archives.nseindia.com/content/equities/sec_list.csv`
  (columns Symbol, Series, Security Name, Band, Remarks). On 2026-11-24 it lists 2,199 at 20%, 599
  at 5%, 209 at 10%, 41 at 2% and 562 "No Band".
- Inside the CAS the band is ±3% of the reference price.
- Index (market-wide) circuit breakers trigger at 10%, 15% and 20% of NIFTY 50 or Sensex. A 10% move
  before 13:00 halts trading for 45 minutes; 15% after 14:00, or 20% at any time, halts it for the
  rest of the day. On such a day the CAS is skipped and closes are the 30-minute VWAP [S33 S21].
- **Scanner rule:** a stock in a 2% or 5% band cannot make a bigger move in one session. Cap the
  achievable intraday move at the band, or skip the stock.

### 4.4 Surveillance lists (ASM, GSM, ESM): what a scanner should do

| framework | who | effect | src |
| --- | --- | --- | --- |
| Long-term ASM, stages I–IV | price and volume criteria, plus concentration in the top 25 clients | 100% margin from T+3; band cut one level at II and III; IV = trade-for-trade (gross) with a 5% band | S34 |
| Short-term ASM, stages I–II | sharp close-to-close moves | 50% margin, then 100% | S34 |
| GSM, stages I–IV | weak fundamentals with price action not justified by them | I: 100% margin, band ≤ 5%; II: trade-for-trade plus a 50% additional deposit; III–IV: trading only on Mondays, 100% deposit, IV with no upward move | S34 |
| ESM, stages I–II | main-board companies with market cap under ₹1,000 crore | I: 100% margin from T+2, trade-for-trade with a 5% band (2% if already there); II: trade-for-trade, 2% band, periodic call auction | S34 |

Trade-for-trade (series BE/BZ) cannot be squared off intraday; every trade settles by delivery.
**Exclude ASM, GSM and ESM stocks, and series other than EQ, from both scans.** The NIFTY 200
universe already filters most of them out. NSE publishes the lists under Reports → ASM / GSM / ESM.
**High.**

### 4.5 Settlement, BTST / STBT, short selling

- **T+1** rolling settlement for all equity cash. NSE Clearing finalises obligations by 08:30 on T+1.
  A short delivery is bought in through an auction on T+1 and settled on T+2 [S35].
- **T+0** remains optional for an eligible list (beta since 28-Mar-2024, scope widened by SEBI on
  10-Dec-2024). T+0 trades 09:15–13:30, and NSE still issues "scrips not available in T+0" circulars
  (e.g. NSE/CMTR/76609, 29-Sep-2026) [S35]. **High** that it exists; **Medium** on the exact list
  size. We don't use T+0.
- **BTST** means buy on T as CNC and sell on T+1 before the shares reach your demat.
  - It is a delivery trade: STT 0.1% on both legs, stamp 0.015%, and the DP charge still applies at
    Zerodha. Tax treatment is delivery (capital gains), not speculative.
  - Risk: if your seller short-delivers, your own sale becomes a short delivery. You then face the
    auction, with a penalty Zerodha puts at up to 20% of the value [S36].
  - A swing plan whose exit can come on T+1 (a `2d` horizon or an early target hit) is a BTST. It
    should carry that warning.
- **STBT** is not possible in the cash market for retail. A cash short must be squared off the same
  day; overnight shorts need F&O or SLB.
- **Short selling:** "all classes of investors, viz., retail and institutional investors, shall be
  permitted to short sell", but "naked short selling shall not be permitted". Retail must disclose
  short sales by the end of the day (SEBI circular of 5-Jan-2024, restating the 2007 framework)
  [S37]. We stay long-only.

## 5. Taxes (individual resident, tax year 2026-27, Income-tax Act 2025)

The Income-tax Act 2025 (in force 1-Apr-2026, "tax year" replaces previous year / assessment year)
treats **intraday equity** profits as **speculative business income**. A "speculative transaction" is
a contract "settled otherwise than by the actual delivery" (s.66(31), formerly s.43(5)). It is taxed
at slab rates. Speculation losses can be set off only against speculation profits and carried forward
four tax years (s.113, formerly s.73).

**Delivery** shares held 12 months or less give short-term capital gains at **20%** when the sale
paid STT (s.196, formerly s.111A; 20% since 23-Jul-2024). Held longer than 12 months, they give
long-term gains taxed at **12.5% on the part above ₹1,25,000** a year, without indexation (s.198,
formerly s.112A). Surcharge and 4% cess come on top.

**STT is not deductible in computing capital gains** (s.72(3)(b), formerly the s.48 proviso). It
**is deductible from business income**, including intraday speculative income, when that income is
taxed under business (s.32(k), formerly s.36(1)(xv)).

Budget 2026 changed no equity-cash rate. Its tax changes were F&O STT and taxing buybacks as capital
gains [S38 S3]. **High** on the rates; **Medium** on the new section numbers, which are taken from the
Income-tax (No. 2) Bill 2025 text and the Budget memorandum because the CBDT section pages refuse
automated fetches.

## 6. What changed in the contract (DESIGN.md) and notes for other owners

- **DESIGN.md §3 / §4.2 (edited):**
  - New rule: until 4-Dec-2026, CAS stocks stop continuous trading at 15:15 and brokers square off
    from 15:05.
  - The effective flat-by is therefore **15:05 for session dates before 2026-12-07** and 15:15 from
    then on, via a new `market.flat_by(d)`.
  - Pre-open and CAS timings are added to the table.
- **Foundation (`market.py`):**
  - Add `flat_by(d)`.
  - `session_status()["flat_by"]` should use it.
  - The 2027 holiday list is not out yet.
  - `tick_sizes.json` is in place and loads.
  - CLAUDE.md still says "flat by 15:15" without the exception; its owner should add it.
- **Data (`data.py`):** drop the CAS placeholder bars (§3.5). The daily close of an F&O stock is the
  auction price.
- **Costs (`costs.py`):** follow `charges.json` → `_doc.formula`. The worked examples are test
  vectors. DP is reported before GST; its GST is inside `gst`.
- **Scanner and picker:**
  - Exclude ASM, GSM, ESM and non-EQ series.
  - Cap intraday targets at the price band.
  - Warn on a BTST exit for `2d`.

## Sources (all read 2026-11-24 unless noted)

1. **S1** NSE, "SEBI Turnover Fees, STT and Other levies" (STT table w.e.f. 1-Apr-2026, GST, stamp,
   SEBI fee; updated 17-Apr-2026):
   https://www.nseindia.com/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies
2. **S2** Budget speech 2026-27, 1-Feb-2026, para 140: https://www.indiabudget.gov.in/doc/budget_speech.pdf
3. **S3** Memorandum explaining the Finance Bill 2026 ("Increase in tax rates of STT", clause 143;
   buyback): https://www.indiabudget.gov.in/doc/memo.pdf
4. **S4** NSE/FA/73061, 27-Feb-2026, "Revision in Transaction Charges" (effective 1-Mar-2026):
   https://nsearchives.nseindia.com/content/circulars/FA73061.pdf (earlier: NSE/FA/61137, 14-Mar-2024)
5. **S5** SEBI (Stock Brokers) Regulations 2026, fee schedule (₹10/crore):
   https://www.sebi.gov.in/legal/regulations/jan-2026/securities-and-exchange-board-of-india-stock-brokers-regulations-2026_98974.html
6. **S6** NSE stamp duty table (updated 03-Oct-2023):
   https://www.nseindia.com/static/invest/first-time-investor-stamp-duty-charges-taxes
7. **S7** Zerodha charges: https://zerodha.com/charges/
8. **S8** Zerodha brokerage calculator source (rounding): https://zerodha.com/static/js/brokerage.js
9. **S9** Upstox charges: https://upstox.com/brokerage-charges/
10. **S10** Groww pricing: https://groww.in/pricing
11. **S11** Angel One charges: https://www.angelone.in/exchange-transaction-charges
12. **S12** NSE/CMTR/62174, 24-May-2024: https://nsearchives.nseindia.com/content/circulars/CMTR62174.pdf
13. **S13** NSE/CMTR/67133, 13-Mar-2025: https://nsearchives.nseindia.com/content/circulars/CMTR67133.pdf
14. **S14** NSE/CMTR/76441, 21-Sep-2026 (block-window tick; cites consolidated circular NSE/CMTR/73927
    ch. 3.3): https://nsearchives.nseindia.com/content/circulars/CMTR76441.pdf; ETFs: NSE/CMTR/76101,
    1-Sep-2026: https://nsearchives.nseindia.com/content/circulars/CMTR76101.pdf
15. **S16** NSE bhavcopies `sec_bhavdata_full_30102026.csv` and `sec_bhavdata_full_23112026.csv`, and
    `EQUITY_L.csv` from https://archives.nseindia.com/ (my check; see §2)
16. **S17** SEBI circular HO/47/11/11(3)2025-MRD-POD2/I/2765/2026, 16-Jan-2026 (CAS and pre-open):
    https://www.sebi.gov.in/legal/circulars/jan-2026/introduction-of-closing-auction-session-cas-in-the-equity-cash-segment-and-certain-modifications-in-the-pre-open-auction-session_99122.html
17. **S18** NSE/CMTR/73362, 18-Mar-2026 (CAS SOP): https://nsearchives.nseindia.com/content/circulars/CMTR73362.pdf
18. **S19** NSE press release, 3-Aug-2026 (CAS go-live):
    https://nsearchives.nseindia.com/web/pressrelease/2026-08/PR_cc_03082026_20260803232411.pdf
19. **S20** SEBI circular HO/47/11/11(3)2025-MRD-POD2/I/23843/2026, 15-Oct-2026 (CAS 15:30–15:40,
    F&O to 15:45, from 7-Dec-2026):
    https://www.sebi.gov.in/legal/circulars/oct-2026/review-of-certain-aspects-of-the-closing-auction-session-market-timings-and-settlement-methodology-for-derivatives-contracts_105293.html
20. **S21** NSE/CMTR/77355, 6-Nov-2026 (revised CAS modalities from 7-Dec-2026):
    https://nsearchives.nseindia.com/content/circulars/CMTR77355.zip
21. **S22** NSE/CMTR/74969, 1-Jul-2026 (pre-open changes):
    https://nsearchives.nseindia.com/content/circulars/CMTR74969.zip; go-live NSE/CMTR/76187,
    4-Sep-2026: https://nsearchives.nseindia.com/content/circulars/CMTR76187.pdf
22. **S23** NSE market timings page (stale, updated 11-Nov-2026): https://www.nseindia.com/static/market-data/market-timings
23. **S24** NSE/CMTR/76941, 19-Oct-2026 (Muhurat 2026): https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf
24. **S25** NSE/CMTR/71775, 12-Dec-2025 (2026 holidays): https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf;
    NSE/CMTR/72260, 12-Jan-2026: https://nsearchives.nseindia.com/content/circulars/CMTR72260.pdf
25. **S26** NSE APIs (with cookies): `https://www.nseindia.com/api/holiday-master?type=trading` (CM: 2026
    only) and `https://www.nseindia.com/api/circulars?fromDate=01-01-2026&toDate=24-11-2026&dept=CMTR`
26. **S27** Zerodha square-off timings:
    https://support.zerodha.com/category/trading-and-markets/trading-faqs/market-sessions/articles/intraday-auto-square-off-timings;
    bulletin of 23-Nov-2026: https://zerodha.com/marketintel/bulletin/249809/latest-intraday-leverages-mis-bo-co
27. **S28** Zerodha on CAS: https://zerodha.com/z-connect/general/everything-you-need-to-know-about-closing-auction-session-cas;
    7-Dec changes: https://zerodha.com/marketintel/bulletin/461085/changes-to-closing-auction-session-cas-from-december-7-2026
28. **S29** Upstox, 4-Sep-2026: https://upstox.com/announcements/revised-timings/important-update-intraday-square-off-timings-are-changing/
29. **S30** Groww CAS blog, 29-Jul-2026: https://groww.in/blog/closing-auction-session; Groww help:
    https://groww.in/help/stocks,-f&o,-ipo-&-mtf/sx-margin/what-are-intraday-square-off-charges-1
30. **S31** Angel One SmartAPI notice: https://smartapi.angelbroking.com/smartapi/forum/topic/5633/closing-auction-session-cas-upcoming-changes-from-03-aug-2026;
    support page (stale): https://www.angelone.in/support/your-orders/square-off
31. **S32** SEBI circular SEBI/HO/MIRSD/DOP/CIR/P/2020/173, 15-Sep-2020:
    https://www.sebi.gov.in/sebi_data/attachdocs/sep-2020/1600169348822.pdf
32. **S33** NSE price bands: https://www.nseindia.com/static/products-services/equity-market-price-bands;
    circuit breakers: https://www.nseindia.com/static/products-services/equity-market-circuit-breakers;
    band file: https://archives.nseindia.com/content/equities/sec_list.csv
33. **S34** NSE ASM FAQ: https://nsearchives.nseindia.com/web/sites/default/files/inline-files/FAQs%20-%20Additional%20Surveillance%20Measure%20%28ASM%29_14.4.25_NEWTEMP.pdf;
    GSM FAQ: https://nsearchives.nseindia.com/web/sites/default/files/inline-files/FAQs%20-%20Graded%20Surveillance%20Measure%20%28GSM%29_15.4.25_NEWTEMP.pdf;
    ESM: https://nsearchives.nseindia.com/content/circulars/SURV69315.pdf
34. **S35** NSE settlement cycle: https://www.nseindia.com/static/products-services/equity-market-settlement-cycle;
    T+0 (updated 18-Nov-2026): https://www.nseindia.com/static/products-services/t0-settlement-cycle
35. **S36** Zerodha BTST risk: https://support.zerodha.com/category/trading-and-markets/trading-faqs/general/articles/btst-risk
36. **S37** SEBI short-selling framework, 5-Jan-2024: https://www.sebi.gov.in/legal/circulars/jan-2024/framework-for-short-selling_80448.html
37. **S38** Income-tax (No. 2) Bill 2025 text, as enacted as the Income-tax Act 2025 (ss. 32(k), 66(31),
    72(3)(b), 113, 196, 198):
    https://prsindia.org/files/bills_acts/bills_parliament/2025/Bill_Text-Income-tax(No.2)_Bill_2025.pdf;
    CBDT pages (blocked to automated fetch): https://incometaxindia.gov.in/w/section-196-78
