# trader-broker fixtures (real Moneycontrol bars)

`nsetrader.data.Series` files (`data.write_fixture`), read through the `fixture` provider with
`NSETRADER_FIXTURES=tests/fixtures/skills/trader-broker`, so `data.quote` and `data.get_series` work
offline and only bars that have ended by `NSETRADER_NOW` are returned (no look-ahead):

| file | bars |
| --- | --- |
| `M&M.NS_5m.json.gz`, `BAJAJ-AUTO.NS_5m.json.gz` | the 2026-11-19 session, 72 five-minute bars 09:15 ... 15:10 (the 15:15-15:25 closing-auction placeholders are dropped by the data layer) |
| `M&M.NS_1d.json.gz`, `BAJAJ-AUTO.NS_1d.json.gz` | daily bars 2026-09-21 ... 2026-11-19 (for the previous close of a quote) |

Cut on 2026-11-24 from `tests/fixtures/market/` (Moneycontrol, captured the same day; see its README):

```sh
NSETRADER_FIXTURES=tests/fixtures/market NSETRADER_NOW="2026-11-19 15:31" python3 - <<'PY'
import datetime
from nsetrader import data
out = "tests/fixtures/skills/trader-broker"
for sym in ("M&M.NS", "BAJAJ-AUTO.NS"):
    s = data.get_series(sym, "5m", 10)
    keep = [i for i in range(len(s)) if s.date(i) == datetime.date(2026, 11, 19)]
    data.write_fixture(s.slice(keep[0], keep[-1] + 1), out)
    data.write_fixture(data.get_series(sym, "1d", 60), out)
PY
```

What the paper-journal tests replay: M&M.NS's 09:30 bar closed at ₹3,405.00 (the 09:36 quote), the
09:55 bar's high ₹3,464.50 reached the 2R target ₹3,458.80, and the 15:00 bar (ending at the 15:05
flat-by) closed at ₹3,506.40.
