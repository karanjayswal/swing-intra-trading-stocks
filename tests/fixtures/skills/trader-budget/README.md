# trader-budget fixtures (real NSE data)

| file | what | how it was made (2026-11-24, IST, from the project root) |
| --- | --- | --- |
| `plan-mm.json` | trader-exit's plan for M&M.NS, Thu 2026-11-19: entry ₹3,405.00 at 09:35 (the 09:30 bar's close), stop ₹3,378.10 (midpoint of the real 09:15-09:30 range ₹3,354.80-₹3,401.40), target ₹3,458.80 (2R), flat by 15:05 | `python3 .claude/skills/trader-exit/exit.py plan --symbol 'M&M.NS' --entry 3405 --or-high 3401.40 --or-low 3354.80 --time 09:35 --entry-bar 3 --date 2026-11-19 --stop or-mid --target 2R --now "2026-11-19 09:36" --config /nonexistent --write` (then copied from `trader/plan.json`) |
| `plan-bajaj-auto.json` | trader-exit's plan for BAJAJ-AUTO.NS the same day (the ₹1 tick): range ₹10,440-₹10,532, the 09:35 bar closed ₹10,545 | `... exit.py plan --symbol BAJAJ-AUTO.NS --entry 10545 --or-high 10532 --or-low 10440 --time 09:40 --entry-bar 4 --date 2026-11-19 --stop or-mid --target 2R --now "2026-11-19 09:41" --config /nonexistent --write` |
| `plan-tcs-swing.json` | a CNC swing plan in trader-pick's shape: buy above TCS.NS's 23-Nov high (₹2,501.90 in the daily bars), stop ₹2,400.00 under the 23-Nov low (₹2,401.00), target 1.5R ₹2,655.00 | written by hand from `tests/fixtures/market/TCS.NS_1d.json.gz` |
| `tick_sizes_nse.json` | a copy of `nsetrader/data/tick_sizes.json` (NSE/CMTR/67133 price-band ticks) | `cp nsetrader/data/tick_sizes.json ...`; loaded with `market.reload_tick_sizes` |
| `charges_zerodha.json` | a copy of `nsetrader/data/charges.json` (Zerodha / NSE rates as of 2026-11-24) | `cp nsetrader/data/charges.json ...`; loaded with `costs.reload_charges` |

The two pinned tables keep the test numbers fixed when the bundled files are refreshed; the tests
restore the bundled tables afterwards.
