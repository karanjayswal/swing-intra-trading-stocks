# Today's data with free, keyless sources: contract

Written 2026-12-01 (Tue, after the close). Code: `nsetrader/data.py`. Tests: `tests/test_data.py`
(`TestTodayBar`, plus the provider-order, health and freshness updates). Fixtures:
`tests/fixtures/today/` (Moneycontrol captures of 1-Dec-2026 17:38 IST).

Goal: picks are computed on current data, including today's session. Only free, keyless sources are
used. No broker token is read anywhere: an INDstocks / INDmoney integration was tried and removed on
2026-12-01, and no code reads a token file or calls api.indstocks.com.

## 1. Provider rules (final)

- `DEFAULT_PROVIDERS = ("moneycontrol",)`. It was `("yahoo", "moneycontrol")`; Yahoo answers HTTP 429
  from this network and the user does not want it. Yahoo stays available only when named:
  `providers=["yahoo", ...]` or `$NSETRADER_PROVIDERS=yahoo,moneycontrol`.
- Daily bars append `nse-bhavcopy` as the last resort when the list came from the default or the
  environment (unchanged). `$NSETRADER_FIXTURES` without `$NSETRADER_PROVIDERS` still means `fixture`
  alone (unchanged).
- `provider_health()` keys are unchanged (`yahoo, moneycontrol, nse-bhavcopy, nse`, plus `fixture`).
  `yahoo` stays a key so the CLI, server and tests that read it keep working. It reads `unknown`
  unless someone names Yahoo. Phase 2 may drop it from the display when it is not in the active list.
- Hosted (Vercel): no change. Every cache goes through `net.cache_path()`, and cache writes are
  best-effort (`_cache_put` and the state file already swallow `OSError`).

## 2. Today's bars

### Intraday (1m / 5m / 15m; 60m is built from 15m)
- Moneycontrol `techCharts/.../history` returns the last `countback` bars at or before `to=now`, so
  today's bars arrive during the session. `last_bar_complete` is False while the last bar is forming,
  computed from the clock (`bar_end > now`). The cache keeps intraday bars for 60 s in market hours.
- Verified 1-Dec (closed session): 5m today RELIANCE, M&M and BAJAJ-AUTO have 72 bars (09:15 ..
  15:10; the CAS rule drops the 15:15+ placeholders). IRCTC, which has no derivatives, has 75
  (09:15 .. 15:25). All are `last_bar_complete` True.
- **Delay: not measurable today (market closed).** What is known: the bars are stamped at the bar
  START, and the newest bar returned is the one containing `to`. A pinned-clock request at 11:02 came
  back with the 11:02 one-minute bar, but that is a replay after the fact, not a live delay.
  **Phase-2 check during market hours:** run
  `python3 -c "from nsetrader import data, market; s=data.get_series('RELIANCE.NS','1m',1,use_cache=False); print(market.now_ist(), s.ist(len(s)-1), s.last_bar_complete)"`
  a few times and compare the last bar's start with the clock.

### Daily: today's bar
`_run_moneycontrol(…, "1d")` (and `index_series` with Moneycontrol) does three things in order:

1. **Interior gaps:** `_fill_recent_gaps`. Sessions missing *inside* the last 30 calendar days (up
   to 5) are inserted from NSE's own daily file: the bhavcopy, or `ind_close_all` for an index. A row
   is used only when its previous close matches the bar before it within 0.5%. Found live on 1-Dec:
   Moneycontrol's NIFTY 50 1D series had 25-Nov and 1-Dec but **not 26, 27 or 30 Nov**. After filling:
   26-Nov 25,884.50, 27-Nov 25,607.20, 30-Nov 26,150.55, noted. Stocks were complete (RELIANCE, M&M,
   BAJAJ-AUTO and IRCTC: 492 of 492 sessions over 2 years).
2. **End gap (existing):** `_patch_daily` appends up to 3 completed sessions from the bhavcopy when
   the series stops before `market.last_completed_session(now)`.
3. **Today:** `_today_from_intraday`. When today is a trading day, `now >= 09:15`, the series ends on
   the previous session and has no bar for today (the bhavcopy is out only in the evening), the bar is
   built from today's Moneycontrol **1-minute** bars. That is one more request, to the same
   techCharts endpoint, no new endpoint:
   - open = the first 1-minute open; high and low = the extremes; volume = the sum of the session's
     continuous 1-minute bars after the CAS rule (for an F&O stock on 2026-08-03 .. 2026-12-04 this
     leaves out the closing auction, and the note says so);
   - **during the session:** close = the last 1-minute close, `last_bar_complete` False, note
     "still forming, as of HH:MM IST";
   - **after 15:30:** close = the official closing price from the closing-price bar (the 1-minute bar
     stamped at or after 15:30: 15:31 for RELIANCE and IRCTC, 15:58/15:59 for M&M and BAJAJ-AUTO), and
     `last_bar_complete` True. Until that bar exists the close is the last continuous trade and the
     bar stays incomplete ("the official close is not out yet");
   - not built before 09:15, on a closed day, when the series already has today, or when the series
     stops before the previous session (noted).
- **Cache:** a daily series whose last bar is forming or missing is re-fetched every 5 minutes in
  market hours (`DAILY_FORMING_FRESH_S = 300`), and every 30 minutes outside them while the latest
  session is missing or its bar is incomplete. A bar stored incomplete stays incomplete when read
  back. Before this change a cached daily series with a forming bar stayed "fresh" until 15:35.
- **Picker interaction (DESIGN §5, unchanged code):** `_last_complete()` skips a forming bar, so
  swing setups during the session still come from yesterday's completed bar. `_swing_skip` uses
  today's forming high, low and last to drop setups whose stop or buy-stop already traded. After the
  close (once the official close is in), today's bar is complete and setups are computed on it.

### Verified on 1-Dec-2026 (built from the real 1-minute bars with today's 1D bar removed)

| stock | built after close: O / H / L / C, volume | NSE bhavcopy: O / H / L / C, volume |
| --- | --- | --- |
| RELIANCE (F&O) | 1378.10 / 1388.00 / 1368.00 / **1369.10**, 19,251,750 | 1378.00 / 1388.00 / 1367.70 / 1369.10, 20,591,561 |
| M&M (F&O) | 3484.10 / 3516.50 / 3351.70 / **3422.00**, 3,166,682 | 3499.90 / 3516.60 / 3351.30 / 3422.00, 3,366,481 |
| BAJAJ-AUTO (F&O) | 10390 / 10468 / 10101 / **10234**, 634,356 | 10401 / 10470 / 10097 / 10234, 654,371 |
| IRCTC (no F&O) | 458.15 / 465.40 / 456.55 / **457.55**, 1,194,740 | 460.00 / 465.50 / 456.25 / 457.55, 1,194,911 |

- The close is exact. Highs and lows are within 0.04%. Moneycontrol's first-minute open is not NSE's
  official open (M&M is off by 0.45%). Volume is 93-95% of the official figure for CAS stocks (the
  auction is left out) and 99.99% for IRCTC.
- Pinned at 11:02: the bars are built as forming (RELIANCE 1378.10 / 1388.00 / 1375.20 / 1375.40,
  3,577,957), `last_bar_complete` False.
- Today, Moneycontrol's own 1D series already had 1-Dec at 17:05 and 17:34, equal to the bhavcopy
  (its stamp for the newest bar was 11:00 IST instead of the usual 05:30; data.py re-stamps by date).
  So the builder did not run for stocks today. It is the fallback for the lag seen on 24-Nov.
- NIFTY 50 1D: the interior gap above, filled. Its 1-Dec bar was present.

## 3. Second free source: researched, none added

Probed from this network on 2026-12-01 at about 17:45 IST, through `net.nse_session()` (cookies
primed):

| endpoint | status | result |
| --- | --- | --- |
| `www.nseindia.com/api/chart-databyindex?index=RELIANCEEQN` (also `M%26MEQN`, `&preopen=true`) | 200 | `{"closePrice":0,"grapthData":[],"identifier":null,"name":null}`: empty, unusable |
| `www.nseindia.com/api/quote-equity?symbol=RELIANCE` (and `&section=trade_info`) | 403 | Access Denied (as on 24-Nov) |
| `www.nseindia.com/api/equity-stockIndices?index=NIFTY%2050` | 404 | — |
| `www.nseindia.com/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolChartData&symbol=RELIANCEEQN&days=1D` | 200, 17 KB | a `grapthData` list of `[epoch_ms, price, "PO"/…, …]` points |
| `…/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol=RELIANCE` | 200, 3.4 KB | an `equityResponse` with an `orderBook` |

The `NextApi/GetQuoteApi` answers look usable, but this agent's permission layer stopped any further
inspection of that undocumented internal API. Its timestamps, completeness and terms were not
verified, so **no second source was added**. Today's fallback chain stays: Moneycontrol 1D →
Moneycontrol 1-minute build (today) → NSE bhavcopy (completed sessions, the evening of the session).
If phase 2 or the user wants it, verify `GetQuoteApi` explicitly: timestamps look like IST wall-clock
written as UTC epoch ms (the first point is 09:00:59 for pre-open), so check that, the points per
minute and whether the use is acceptable.

## 4. Text for DESIGN.md (phase 2 edits DESIGN.md; nothing here edits it)

**§2 Environment facts:** add under Moneycontrol:
> Verified 2026-12-01: the 1D series can have holes inside it, not only at the end (NIFTY 50 lacked
> 26, 27 and 30 Nov while having 1 Dec); its newest daily bar can be stamped 11:00 IST instead of 05:30.
> The 1-minute series carries closing-price bars after the session (stamped 15:31 and/or 15:58/15:59)
> whose close equals the bhavcopy CLOSE; the first 1-minute open is not NSE's official open. Yahoo is
> out of the default list (429 here). NSE `chart-databyindex` now answers an empty `grapthData`;
> `quote-equity` is still 403.

**§4.4 data.py:** replace the provider-order line and add the rules:
> `# provider order: $NSETRADER_PROVIDERS (default "moneycontrol"; Yahoo only when named); daily may
> fall back to nse-bhavcopy.`
>
> - **Today's daily bar.** When the daily series lacks today (trading day, now >= 09:15, the series
>   ends on the previous session), it is built from today's 1-minute bars: forming during the session
>   (`last_bar_complete` False, "still forming, as of HH:MM IST"), and after the close with the official
>   closing price from the closing-price bar (then complete); before that bar exists it stays
>   incomplete. Volume is continuous trading only (a CAS stock's auction is left out). Noted every time.
> - **Interior gaps.** Sessions missing inside the last 30 days (up to 5) are filled from the
>   bhavcopy / `ind_close_all` when the previous close matches, and noted.
> - **Freshness.** A daily series whose last bar is forming or missing is refreshed every 5 minutes in
>   market hours; an incomplete bar stays incomplete in the cache.

## 5. Phase 2 checklist
1. DESIGN.md §2 / §4.4 text above. The README's "Yahoo, then Moneycontrol" wording should become
   "Moneycontrol, then the NSE bhavcopy". Also the skill descriptions (trader-alerts, trader-entry,
   trader-scanner and others mention "Yahoo, then Moneycontrol"), and `picker.py`'s module docstring
   line 11.
2. `tests/skills/test_scanner.py` lines 512-513 still expect `"data layer: yahoo, moneycontrol,
   nse-bhavcopy"` / `"data layer: yahoo, moneycontrol"`. They must become `"data layer: moneycontrol,
   nse-bhavcopy"` / `"data layer: moneycontrol"`. This agent was not permitted to edit that file.
3. `cli.py providers --check` probes Yahoo; keep it or drop it (Yahoo is no longer used by default).
4. Live delay check of Moneycontrol intraday during market hours (§2).
5. Optional: decide on NSE `GetQuoteApi` (§3).
6. `.env` is untracked and not in `.gitignore` (it holds `GEMINI_API_KEY` and an
   `NSETRADER_INDMONEY_TOKEN_FILE` line that nothing reads any more). Add `.env` to `.gitignore`. The
   INDstocks lines in `.env.example`, the docstring of `nsetrader/env.py` and
   `docs/design/livecheck.md` belong to other work and still mention INDstocks.
