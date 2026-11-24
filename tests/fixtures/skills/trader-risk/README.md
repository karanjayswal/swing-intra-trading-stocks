# trader-risk fixtures

Every `orders-*.json` here is exactly what `trader-budget/size.py` writes (the tests check that), so
the budget -> risk -> broker hand-off is tested on the real shape. Made on 2026-11-24 from the
project root with the bundled tick and charges tables (identical to the pinned copies in
`../trader-budget/`):

```sh
C=.claude/skills/trader-budget/config.example.json; B=tests/fixtures/skills/trader-budget; K=tests/fixtures/skills/trader-risk
python3 .claude/skills/trader-budget/size.py --plan $B/plan-mm.json --config $C --portfolio /nonexistent --state /nonexistent --now "2026-11-19 09:36" --write $K/orders-mm.json
python3 .claude/skills/trader-budget/size.py --plan $B/plan-bajaj-auto.json --config $C --portfolio /nonexistent --state /nonexistent --now "2026-11-19 09:41" --write $K/orders-bajaj-auto.json
python3 .claude/skills/trader-budget/size.py --plan $B/plan-tcs-swing.json --config $C --portfolio /nonexistent --state /nonexistent --now "2026-11-24 20:00" --amo --write $K/orders-tcs-amo.json
```

`prices-mm-0956.json` is trader-alerts' `prices.json` shape holding the real M&M.NS 09:50 bar close
(₹3,452.00, Moneycontrol 5-minute bars of 2026-11-19), quoted at the bar's end, 09:55 IST.
