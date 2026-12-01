# trader-alerts fixtures

Real NSE bars captured on 2026-11-24 (IST) from Moneycontrol through `nsetrader.data` (provider
"moneycontrol"; Yahoo answered HTTP 429 from this network), stored as `nsetrader` fixture Series
(`<SYMBOL>_<interval>.json.gz`, read with `NSETRADER_FIXTURES=<this folder>`):

- `<SYMBOL>_1d.json.gz`: 42 daily bars, 2026-09-22 to 2026-11-23 (the 23-Nov bar from the NSE bhavcopy)
- `<SYMBOL>_5m.json.gz`: 5-minute bars, sessions 2026-11-16 to 2026-11-23
- symbols: TCS.NS, M&M.NS, BAJAJ-AUTO.NS, RELIANCE.NS

Capture command (run from the project root):

```
NSETRADER_PROVIDERS=moneycontrol python3 -c "import sys; from nsetrader import data; [data.write_fixture(data.get_series(s, iv, lb, use_cache=False), sys.argv[1]) for s in sys.argv[2:] for iv, lb in (('1d', 60), ('5m', 8))]" tests/fixtures/skills/trader-alerts TCS.NS 'M&M.NS' BAJAJ-AUTO.NS RELIANCE.NS
```

`plan-*.json` are trader-exit plans worked out by hand from these bars (opening range 09:15-09:30,
entry on the first 5-minute close above the range high, stop at the range midpoint, target 2R):

| plan | day | range | entry | stop | target | what happened |
| --- | --- | --- | --- | --- | --- | --- |
| plan-tcs.json | Fri 20-Nov-2026 | 2,320.00-2,392.00 | 2,398.40 (10:15 bar) | 2,356.00 | 2,483.20 | neither by 15:15 (15:10 bar closed 2,379.50) |
| plan-mm.json | Thu 19-Nov-2026 | 3,354.80-3,401.40 | 3,405.00 (09:30 bar) | 3,378.10 | 3,458.80 | target: the 09:55 bar closed 3,464.00 |
| plan-bajaj-auto.json | Mon 16-Nov-2026 | 10,772.00-10,850.00 | 10,858.00 (09:30 bar) | 10,811.00 | 10,952.00 | stop: the 09:40 bar closed 10,804.00 |

`plan-mm-swing.json` is a trader-pick swing plan (CNC, daily bars, `mode` swing) written on Thu
19-Nov-2026 16:40 IST from `tests/fixtures/market` (the `probability`, `duration`, `source` and
`exit_steps` keys left out): buy above ₹3,526.00 from Fri 20-Nov (valid until Mon 23-Nov), stop
₹3,290.30, target ₹3,596.50, held until Fri 27-Nov (time exit 15:05). Command (project root):

```
NSETRADER_FIXTURES=tests/fixtures/market python3 -m nsetrader pick --capital 500000 --pct 2 --period 1w --risk 30000 --symbols 'M&M.NS,BAJAJ-AUTO.NS' --now "2026-11-19 16:40" --quiet --write-plan /tmp/plan.json
```

`plan-short-mm.json` is a trader-pick intraday SHORT plan (MIS, `direction` short, `side` sell,
docs/design/shorts-zones.md) worked out by hand from the M&M.NS 5-minute bars of Wed 18-Nov-2026 the
same way, mirrored: opening range ₹3,388.30-₹3,422.80; the 09:55 bar closed ₹3,387.70, below the range
low (the entry, `entry_time` 10:00); stop at the range midpoint ₹3,405.55 rounded UP to the ₹0.10 tick,
₹3,405.60; target 2R below, ₹3,351.90; `entry_limit` ₹3,384.30 and `stop_limit` ₹3,414.20 from
`costs.order_prices(3387.7, 3405.6, side="short")`; flat by 15:05. What happened: target. No close
reached the stop; the 12:20 bar closed ₹3,352.50 and the 12:25 bar ₹3,345.00, at or below the target.
