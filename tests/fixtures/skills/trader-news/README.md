# trader-news fixtures

Real captures made on 2026-11-24 (IST) from this network through `nsetrader.net`:

| file | source |
| --- | --- |
| `google-<CODE>.xml` | Google News RSS, India edition: `https://news.google.com/rss/search?q="<Company Name>"+NSE+when:7d&hl=en-IN&gl=IN&ceid=IN:en` for TCS ("Tata Consultancy Services"), M&M ("Mahindra & Mahindra"), BAJAJ-AUTO ("Bajaj Auto"), RELIANCE ("Reliance Industries") |
| `nse-<CODE>.json` | NSE `https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<CODE>&from_date=09-11-2026&to_date=23-11-2026` (NSE cookie session) |
| `results/nse-TCS.json` | the same API, 07-10-2026 to 10-10-2026 (TCS's Q2 FY27 results day, 8-Oct) |
| `results/nse-M&M.json` | the same API, 01-11-2026 to 08-11-2026 (M&M's Q2 FY27 results day, 5-Nov) |
| `<SYMBOL>_1d.json.gz`, `<SYMBOL>_5m.json.gz` | nsetrader price fixtures (Moneycontrol), copies of `../trader-alerts/` |

Yahoo's RSS (`feeds.finance.yahoo.com`) answered HTTP 429 from this network, so there is no Yahoo
capture; the RSS parser is shared with Google News and the 429 path is tested with a stubbed fetch.

Capture (from the project root):

```
python3 - <<'PY'
import urllib.parse
from nsetrader import net
names = {"TCS": "Tata Consultancy Services", "M&M": "Mahindra & Mahindra", "BAJAJ-AUTO": "Bajaj Auto",
         "RELIANCE": "Reliance Industries"}
out = "tests/fixtures/skills/trader-news/"
for code, name in names.items():
    q = urllib.parse.quote_plus('"%s" NSE when:7d' % name)
    open(out + "google-%s.xml" % code, "wb").write(
        net.fetch("https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en" % q))
    open(out + "nse-%s.json" % code, "wb").write(net.fetch(
        net.NSE_API + "corporate-announcements?index=equities&symbol=%s&from_date=09-11-2026&to_date=23-11-2026"
        % urllib.parse.quote(code, safe="-"), session=net.nse_session()))
PY
```
