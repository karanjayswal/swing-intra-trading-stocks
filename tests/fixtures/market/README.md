# Market fixtures (real data)

Captured on **2026-11-24 (IST, a market holiday)** with the package's own capture command, from
Moneycontrol's chart API: the daily files at 01:36, the 5-minute files at 02:04 (re-captured after the
closing-auction rule went into the data layer). The latest session (2026-11-23) of every daily series
was filled from the NSE bhavcopy because Moneycontrol had not published that daily bar yet; each
file's `notes` says so. Prices are split/bonus adjusted (Moneycontrol adjusts daily and intraday bars).

```sh
cd <project root>
export NSETRADER_PROVIDERS=moneycontrol      # Yahoo answers HTTP 429 from the capture network
python3 -m nsetrader capture --universe nifty50 --index "NIFTY 50" --interval 1d --days 730 \
    --out tests/fixtures/market --no-cache --quiet --workers 8
python3 -m nsetrader capture --symbols RELIANCE.NS,HDFCBANK.NS,ICICIBANK.NS,INFY.NS,TCS.NS,SBIN.NS,BHARTIARTL.NS,AXISBANK.NS,KOTAKBANK.NS,LT.NS,ITC.NS,M\&M.NS,BAJFINANCE.NS,TATASTEEL.NS,BAJAJ-AUTO.NS \
    --index "NIFTY 50" --interval 5m --days 400 --out tests/fixtures/market --no-cache --quiet --workers 8
```

## What is here (about 4 MB)

| files | bars |
| --- | --- |
| `<SYMBOL>_1d.json.gz` for the 50 NIFTY 50 constituents (bundled list of 2026-11-24) | 2024-11-21 .. 2026-11-23, 495 sessions each (fewer for recent listings) |
| `NIFTY_50_1d.json.gz` | same span, index (v = 0) |
| `<SYMBOL>_5m.json.gz` for RELIANCE, HDFCBANK, ICICIBANK, INFY, TCS, SBIN, BHARTIARTL, AXISBANK, KOTAKBANK, LT, ITC, M&M, BAJFINANCE, TATASTEEL, BAJAJ-AUTO | 2025-11-24 .. 2026-11-23, 246 sessions (everything Moneycontrol keeps), about 18,200 bars each |
| `NIFTY_50_5m.json.gz` | same span |

Each file is `nsetrader.data.Series.to_dict()` as gzip JSON. File names are
`data.fixture_filename(symbol, interval)`: the `.NS` symbol as is (`M&M.NS_5m.json.gz`), an index with
spaces as underscores (`NIFTY_50_1d.json.gz`).

## Using them

```sh
NSETRADER_FIXTURES=tests/fixtures/market NSETRADER_NOW="2026-11-24 10:00" python3 -m nsetrader chart TCS.NS
```

`NSETRADER_FIXTURES` alone switches the default provider list to `fixture`, so nothing touches the
network. The fixture provider returns only bars that have **ended** by `market.now_ist()`, so pinning
`NSETRADER_NOW` inside a captured session (for example `"2026-11-20 11:02"`) replays that session up to
the 10:55 bar with no look-ahead. 15m/60m/1d requests are resampled from the 5-minute files when no
exact file exists.

Data quirks worth knowing (all real, see `nsetrader/data.py`):

- Up to 2026-07-31 a session has the full 75 five-minute bars (09:15 ... 15:25). From 2026-08-03 (the
  closing auction, DESIGN §3) all 15 names have derivatives, so continuous trading ends at 15:15 and the
  data layer drops the 15:15-15:25 auction placeholders: 72 bars, 09:15 ... 15:10. The bar Moneycontrol
  stamps 15:30 is the auction print and is dropped too; the official close is in the daily files.
- On 2026-11-23 INFY, ITC, M&M and BAJAJ-AUTO stop at 14:25 and KOTAKBANK at 14:55 (provider gap; the
  daily files carry the official close from the bhavcopy).
- KOTAKBANK split 5:1 on 2026-01-14 and the files are adjusted for it.
