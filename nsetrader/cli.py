"""Command line: python3 -m nsetrader <command> ...

  status                         NSE session state (IST), next open, holiday list coverage, data providers
  holidays [--year Y] [--refresh] the NSE cash-market holiday list (--refresh fetches it from NSE's API)
  universe [--name N] [--refresh] a NIFTY list (nifty50/100/200/500) or all EQ stocks (EQUITY_L)
  chart SYMBOL [--interval 1d] [--days N] [--bars 20] [--json]
                                 recent bars from the data layer ("NIFTY 50" etc. gives the index)
  quote SYMBOL                   delayed last price and change
  providers [--check]            provider health; --check makes one small live request to each provider in use
                                 (Moneycontrol, the NSE bhavcopy, NSE; Yahoo is not used by default)
  capture (--symbols A,B | --universe N) [--index "NIFTY 50"] --interval 1d --days 730 --out DIR
                                 writes fixture files <SYMBOL>_<interval>.json.gz (Series.to_dict())
  pick --capital 500000 --pct 3 --period 1w --risk 30000 [--universe nifty200] [--symbols A.NS,B.NS]
       [--top 5] [--min-rr 1.0] [--smc-filter] [--side long|short|both] [--strategies top5|classic|both]
       [--json] [--write-plan [PATH]]
       [--now "YYYY-MM-DD HH:MM"]
                                 the stock picker (nsetrader.picker): the best trade plan with entry, stop,
                                 target, duration, probability, quantity, worst case and exit steps.
                                 --risk takes rupees (30000, 30k, "Rs 30,000", "₹30,000") or "1%" of capital;
                                 the best pick needs reward:risk >= --min-rr (default 1.0) and a positive
                                 average simulated outcome, else NO PICK with the closest candidates;
                                 --smc-filter: the best pick also needs bullish SMC structure (a preference,
                                 not an edge); every pick carries its descriptive "smc" block
                                 --strategies (swing): top5 (default) = the 5 most reliable researched strategies
                                 (docs/research/swing-strategies.md), classic = the classic setups, both
                                 --no-live-check: skip re-reading the picks against today's session (also
                                 $NSETRADER_LIVECHECK=0); --no-news: skip the Economic Times headlines per pick
                                 --side short: intraday short sales (MIS) only, the %% is the target FALL; both:
                                 longs and shorts ranked together (a swing period runs long only); a swing
                                 period with --side short is an error (no swing shorts on NSE cash)
  livecheck SYMBOL (--plan JSON | --entry E --stop S --target T [--mode swing|intraday] [--entry-type market|stop|limit])
           [--session-date D] [--since ISO] [--valid-until V] [--now "YYYY-MM-DD HH:MM"] [--json]
                                 re-check a plan against today's 5-minute bars and quote (nsetrader.livecheck): a
                                 same-day technical read (invalidated / no live data / caution / confirmed /
                                 neutral), not a forecast; --plan takes JSON text or @file (a plan or a pick)
  news [--hours 24] [--json]     world and India headlines from The Economic Times with their sentiment (Gemini
                                 when GEMINI_API_KEY is set, else the lexicon) and the macro digest
  news-picks [--universe nifty100] [--symbols A.NS,B.NS] [--top 10] [pick inputs] [--no-pick] [--json]
                                 stocks the news points at (nsetrader.newspicks.suggest), then the picker on them
                                 with the same inputs as pick (live check included), so each idea is a trade plan
  us [pick|status] [--capital 10000 --pct 5 --horizon 2w --risk 100 ...]
                                 US stocks (NYSE / Nasdaq, dollars, ET): nsetrader.us.cli, the same flags as
                                 python3 -m nsetrader.us
  analyze NAME [--pct 5] [--horizon general|1w|...|1y|5y] [--json] [--now "YYYY-MM-DD HH:MM"]
                                 one stock in depth (nsetrader.analyze, DESIGN §10): price, upside odds from
                                 method V ("about N%" with the base rate), technical + SMC, fundamentals,
                                 news, big money and the verdict. NAME is a company name ("reliance",
                                 "tata motors", "m&m") or a .NS symbol; two or more equal matches list the
                                 choices (exit status 3) instead of guessing

Times are IST, money is ₹ with Indian digit grouping. Exit status: 0 ok, 1 error, 2 not available,
3 analyze found no single stock for the name.
"""

import argparse
import importlib
import json
import os
import sys
import time

from nsetrader import DISCLAIMER, __version__, market

DATA_NOTE = "Delayed, unofficial data (not from NSE in real time). Not investment advice."
_DEFAULT_DAYS = {"1d": 365, "60m": 30, "15m": 10, "5m": 5, "1m": 2}
_INDEX_WORDS = ("NIFTY", "SENSEX", "^")


def _out(text=""):
    sys.stdout.write(text + "\n")


def _err(text):
    sys.stderr.write(text + "\n")


def _dt(iso):
    """'2026-11-25T09:15:00+05:30' -> 'Wed 25 Nov 2026 09:15 IST'."""
    try:
        import datetime
        d = market.as_ist(datetime.datetime.fromisoformat(iso))
        return d.strftime("%a %d %b %Y %H:%M IST")
    except (TypeError, ValueError):
        return str(iso)


def _day(d):
    return d.strftime("%a %d %b %Y")


def _json(obj):
    _out(json.dumps(obj, indent=1, ensure_ascii=False, default=str))


def _is_index(name):
    s = name.strip().upper()
    return s.startswith(_INDEX_WORDS) and not s.endswith(".NS")


# ------------------------------------------------------------------ commands

_STATE_LABEL = {"pre_open": "Pre-open (before 09:15)", "open": "Open", "closed": "Closed",
                "holiday": "Holiday", "weekend": "Weekend"}


def cmd_status(a):
    from nsetrader import data
    st = market.session_status()
    st["providers"] = data.provider_health()
    if a.json:
        _json(st)
        return 0
    label = _STATE_LABEL.get(st["state"], st["state"])
    if st["holiday_name"]:
        label += ": " + st["holiday_name"]
    _out("NSE cash market, %s" % _dt(st["now"]))
    _out("State:        %s" % label)
    _out("Session:      %s to %s IST, opening range 09:15-09:30, entries %s-%s, flat by %s"
         % (st["open"], st["close"], st["entry_window"][0], st["entry_window"][1], st["flat_by"]))
    if st["state"] == "open":
        _out("Entry window: %s" % ("open" if st["in_entry_window"] else "shut"))
        _out("Flat by %s in %d min" % (st["flat_by"], st["minutes_to_flat_by"]))
    _out("Next open:    %s" % _dt(st["next_open"]))
    _out("Last session: %s" % st["last_session_date"])
    _out("Holidays:     known through %s" % st["holidays_known_through"])
    det = data.provider_details()
    parts = []
    for n, d in det.items():
        s = d["state"]
        if d.get("skip_until"):
            s += " (skipped until %s)" % _dt(d["skip_until"])[-9:]
        parts.append("%s %s" % (n, s))
    _out("Providers:    %s" % ", ".join(parts))
    for w in st["warnings"]:
        _out("Warning:      %s" % w)
    return 0


def cmd_holidays(a):
    summary = None
    if a.refresh:
        summary = market.refresh_holidays()
    year = a.year if a.year else market.now_ist().year
    hol = market.holidays(year)
    known = year in market.known_years()
    if a.json:
        doc = {"year": year, "known": known,
               "holidays": [{"date": d.isoformat(), "name": n, "weekday": d.strftime("%A")} for d, n in hol.items()]}
        if summary:
            doc["refresh"] = summary
        _json(doc)
        return 0
    if summary:
        _out("Refreshed from NSE (%s): years %s; written to %s" % (
            summary["fetched"], ", ".join("%s (%d)" % kv for kv in summary["years"].items()), summary["path"]))
        if summary["added"] or summary["removed"]:
            _out("Changes: added %s; removed %s" % (", ".join(summary["added"]) or "none",
                                                     ", ".join(summary["removed"]) or "none"))
    if not known:
        _out(market.holiday_warning(year) + "; weekdays are treated as trading days.")
        return 0
    _out("NSE cash-market holidays %d (%d):" % (year, len(hol)))
    for d, n in hol.items():
        flag = "  (weekend)" if d.weekday() >= 5 else ""
        if market.is_muhurat(d):
            flag += "  (Muhurat evening session, treated as closed)"
        _out("  %s  %s%s" % (_day(d), n, flag))
    return 0


def cmd_universe(a):
    from nsetrader import symbols
    rows = symbols.universe(a.name, refresh=a.refresh)
    if a.json:
        _json(rows[: a.limit] if a.limit else rows)
        return 0
    shown = rows[: a.limit] if a.limit else rows
    _out("%s: %d symbols%s" % (a.name, len(rows), " (refreshed from NSE archives)" if a.refresh else ""))
    for r in shown:
        _out("  %-16s %-48s %s" % (r["symbol"], (r["name"] or "")[:48], r["industry"] or ""))
    if len(shown) < len(rows):
        _out("  ... %d more (use --limit 0 for all)" % (len(rows) - len(shown)))
    return 0


def _fmt_time(s, i):
    d = s.ist(i)
    return d.strftime("%a %d %b %Y") if s.interval == "1d" else d.strftime("%d %b %H:%M")


def cmd_chart(a):
    from nsetrader import data
    iv = data.normalize_interval(a.interval)
    days = a.days or _DEFAULT_DAYS[iv]
    providers = a.providers or None
    if _is_index(a.symbol):
        s = data.index_series(a.symbol, iv, days, providers=providers, use_cache=not a.no_cache)
        if s is None:
            raise data.DataError(a.symbol, iv, [("all sources", "no index data")])
    else:
        s = data.get_series(a.symbol, iv, days, providers=providers, use_cache=not a.no_cache)
    if a.json:
        _json(s.to_dict())
        return 0
    n = len(s)
    _out("%s  %s bars  %d bars over %d session(s)  provider: %s" % (s.symbol, s.interval, n, len(s.sessions()), s.provider))
    if n:
        _out("From %s to %s IST; %s; last bar %s" % (
            _fmt_time(s, 0), _fmt_time(s, n - 1), "split/bonus adjusted" if s.adjusted else "NOT adjusted for splits/bonuses",
            "complete" if s.last_bar_complete else "still forming"))
    for note in s.notes:
        _out("Note: %s" % note)
    k = max(0, min(n, a.bars))
    if k:
        _out("")
        _out("  %-17s %12s %12s %12s %12s %14s" % ("time (IST)", "open", "high", "low", "close", "volume"))
        for i in range(n - k, n):
            _out("  %-17s %12s %12s %12s %12s %14s" % (
                _fmt_time(s, i), market.format_inr(s.o[i]), market.format_inr(s.h[i]), market.format_inr(s.l[i]),
                market.format_inr(s.c[i]), market.format_indian(s.v[i], 0)))
    _out("")
    _out(DATA_NOTE)
    return 0


def cmd_quote(a):
    from nsetrader import data
    q = data.quote(a.symbol)
    if a.json:
        _json(q)
        return 0
    chg = ""
    if q.get("change_pct") is not None:
        chg = "  %+.2f%% vs previous close %s" % (q["change_pct"], market.format_inr(q["prev_close"]))
    _out("%s  %s%s" % (q["symbol"], market.format_inr(q["price"]), chg))
    _out("As of %s from %s (delayed)" % (_dt(q["time"]), q["provider"]))
    for n in q.get("notes") or []:
        _out("Note: %s" % n)
    _out(DATA_NOTE)
    return 0


def _probe(name):
    from nsetrader import data, net
    t = time.time()
    try:
        if name == "nse":
            j = net.fetch_json(net.NSE_API + "marketStatus", session=net.nse_session())
            msg = (j.get("marketState") or [{}])[0].get("marketStatusMessage", "answered")
        elif name == "nse-bhavcopy":
            rows = data.latest_bhavcopy()
            msg = "%d stocks in the latest bhavcopy" % len(rows)
        else:
            s = data.get_series("RELIANCE.NS", "1d", 10, providers=[name], use_cache=False)
            msg = "%d bars, last %s" % (len(s), s.date(len(s) - 1).isoformat())
        if name == "nse":
            data._record("nse", "ok")
        return "ok", msg, time.time() - t
    except Exception as e:
        if name == "nse":
            data._record("nse", "rate_limited" if isinstance(e, net.RateLimited) else "error", str(e))
        return "error", str(e), time.time() - t


YAHOO_NOTE = "not used by default (HTTP 429 from this network); name it in NSETRADER_PROVIDERS to use it"


def cmd_providers(a):
    from nsetrader import data, net
    checks = {}
    order = (os.environ.get("NSETRADER_PROVIDERS") or ("fixture" if os.environ.get("NSETRADER_FIXTURES")
                                                         else ",".join(data.DEFAULT_PROVIDERS)))
    active = [x.strip() for x in order.split(",") if x.strip()]
    if a.check:
        for n in ("yahoo", "moneycontrol", "nse-bhavcopy", "nse"):
            if n == "yahoo" and "yahoo" not in active:
                continue                    # not used by default: no request is made
            checks[n] = _probe(n)
    det = data.provider_details()
    if "yahoo" not in active and "yahoo" in det:
        det = dict(det)
        det["yahoo"] = dict(det["yahoo"], state="not used", detail=YAHOO_NOTE)
    if a.json:
        _json({"order": order, "providers": det, "checks": {k: {"state": v[0], "detail": v[1], "seconds": round(v[2], 2)}
                                                             for k, v in checks.items()},
               "ca_bundle": net.ca_info()})
        return 0
    _out("Provider order: %s (daily bars fall back to nse-bhavcopy)" % order)
    _out("CA bundle: %s (%s)" % (net.ca_info().get("path") or "system default", net.ca_info().get("source")))
    for n, d in det.items():
        line = "  %-13s %-13s" % (n, d["state"])
        if d.get("skip_until"):
            line += " skipped until %s" % _dt(d["skip_until"])
        elif d.get("detail"):
            line += " %s" % d["detail"]
        if n in checks:
            st, msg, secs = checks[n]
            line += "\n  %-13s check: %s, %s (%.1f s)" % ("", st, msg, secs)
        _out(line)
    return 0


def cmd_capture(a):
    from nsetrader import data, symbols
    iv = data.normalize_interval(a.interval)
    syms = []
    if a.symbols:
        for part in a.symbols:
            syms += [x for x in part.split(",") if x.strip()]
    if a.universe:
        syms += [r["symbol"] for r in symbols.universe(a.universe)]
    indices = a.index or []
    if not syms and not indices:
        _err("capture: give --symbols, --universe or --index")
        return 2
    seen, uniq = set(), []
    for s in syms:
        k = symbols.normalize(s)
        if k not in seen:
            seen.add(k)
            uniq.append(k)
    providers = a.providers or None
    t0 = time.time()

    def progress(done, total, sym):
        if not a.quiet:
            _err("  [%d/%d] %s" % (done, total, sym))

    res = data.get_many(uniq, iv, a.days, workers=a.workers, progress=progress, providers=providers,
                        use_cache=not a.no_cache)
    written, failed, total_bytes = [], [], 0
    for sym, s in res.items():
        if isinstance(s, data.Series) and len(s):
            p = data.write_fixture(s, a.out, gz=not a.no_gzip)
            written.append((sym, s, p))
            total_bytes += os.path.getsize(p)
        else:
            failed.append((sym, s))
    for name in indices:
        s = data.index_series(name, iv, a.days, providers=providers, use_cache=not a.no_cache)
        if s is None or not len(s):
            failed.append((name, "no index data"))
            continue
        p = data.write_fixture(s, a.out, gz=not a.no_gzip)
        written.append((name, s, p))
        total_bytes += os.path.getsize(p)
    secs = time.time() - t0
    if a.json:
        _json({"interval": iv, "days": a.days, "out": a.out, "seconds": round(secs, 1),
               "written": [{"symbol": k, "bars": len(s), "sessions": len(s.sessions()), "provider": s.provider,
                            "first": s.ist(0).isoformat(), "last": s.ist(len(s) - 1).isoformat(), "file": os.path.basename(p)}
                           for k, s, p in written],
               "failed": [{"symbol": k, "error": str(e)} for k, e in failed], "bytes": total_bytes})
    else:
        _out("Captured %d of %d series (%s, %d days) into %s in %.1f s, %s KB"
             % (len(written), len(written) + len(failed), iv, a.days, a.out, secs, market.format_indian(total_bytes / 1024.0, 0)))
        for k, s, p in written:
            _out("  %-16s %6d bars %4d sessions  %s .. %s  %s" % (
                k, len(s), len(s.sessions()), s.ist(0).strftime("%Y-%m-%d"), s.ist(len(s) - 1).strftime("%Y-%m-%d %H:%M"), s.provider))
        for k, e in failed:
            _out("  FAILED %s: %s" % (k, e))
    return 0 if not failed else 1


def cmd_pick(a):
    """pick: the best stock for capital, target %, period and the risk you can take (nsetrader.picker).
    --capital / --risk accept 500000, 5L, 30k, "Rs 30,000", "₹30,000"; --risk "1%" (or --risk-pct 1) is a
    percent of capital; rupees win when both are given; neither = 1% of capital (DESIGN §1)."""
    try:
        picker = importlib.import_module("nsetrader.picker")
    except ImportError as e:
        missing = getattr(e, "name", None) or str(e)
        if str(missing).startswith("nsetrader"):
            _err("The stock picker is not built yet (%s is missing). The data, calendar and symbol commands "
                 "work now: try 'python3 -m nsetrader status' or 'python3 -m nsetrader chart TCS.NS'." % missing)
            return 2
        raise
    try:
        capital = picker.parse_money(a.capital)
        pct = picker.parse_pct(a.pct)
        risk_amount, risk_pct = picker.parse_risk(a.risk)
        if a.risk_pct is not None:
            rp = picker.parse_pct(a.risk_pct)
            if risk_amount is None:
                risk_pct = rp
    except picker.PickError as e:
        _err("error: %s" % e)
        return 1
    syms = None
    if a.symbols:
        syms = [x.strip() for part in a.symbols for x in part.split(",") if x.strip()]
    if a.now:
        os.environ["NSETRADER_NOW"] = a.now
        market.parse_now(a.now)

    def progress(stage, done, total, message):
        if not a.quiet:
            _err("  %-10s %d/%d %s" % (stage, done, total, message or ""))

    t0 = time.time()
    try:
        res = picker.pick(capital, pct, a.period, risk_amount=risk_amount, risk_pct=risk_pct, universe=a.universe,
                          symbols=syms, top=a.top, progress=progress, workers=a.workers, min_rr=a.min_rr,
                          smc_filter=bool(getattr(a, "smc_filter", False)),
                          live_check=False if getattr(a, "no_live_check", False) else None,
                          news=False if getattr(a, "no_news", False) else None,
                          side=getattr(a, "side", None) or "long",
                          strategy_set=getattr(a, "strategies", None),
                          order_flow=False if getattr(a, "no_order_flow", False) else None)
    except picker.PickError as e:
        _err("error: %s" % e)
        return 1
    wrote = None
    if a.write_plan:
        if res.get("best"):
            wrote = picker.write_plan(res, a.write_plan)
        else:
            _err("No plan written: %s" % (res.get("no_pick_reason") or "there is no best pick"))
    if a.json:
        if wrote:
            res = dict(res, plan_written=wrote)
        _json(res)
    else:
        _out(picker.format_text(res))
        if wrote:
            _out("")
            hz = res.get("horizon") or {}
            if res["mode"] == "intraday" and hz.get("next_session_plan"):
                # trader-budget refuses and trader-risk blocks a provisional plan (DESIGN §8)
                _out("Wrote %s (trader-exit's plan.json shape) for %s. It is a provisional plan for %s: the levels "
                     "wait for the 09:15-09:30 opening range, so /trader-budget and /trader-risk refuse it until you "
                     "run this pick again after 09:30 IST that day. Nothing was placed."
                     % (wrote, res["best"]["symbol"], hz.get("session_date") or "the next session"))
            elif res["best"].get("side") == "short":
                _out("Wrote %s for the intraday SHORT on %s (side sell, direction short). Next: /trader-budget sizes "
                     "it (a SELL first, then the SL BUY stop), /trader-risk checks it as an intraday MIS short. "
                     "trader-entry, trader-exit and trader-timemachine plan longs only. Nothing was placed."
                     % (wrote, res["best"]["symbol"]))
            else:
                _out("Wrote %s (trader-exit's plan.json shape) for %s. Next: /trader-budget sizes it, /trader-risk "
                     "checks it, /trader-alerts watches the stop and target%s. Nothing was placed."
                     % (wrote, res["best"]["symbol"],
                        "; /trader-timemachine replays it once the entry has triggered" if res["mode"] == "intraday"
                        else ""))
    if not a.quiet:
        _err("  done in %.1f s" % (time.time() - t0))
    return 0


def _plan_arg(text):
    if text.startswith("@"):
        with open(text[1:], encoding="utf-8") as f:
            text = f.read()
    try:
        return json.loads(text)
    except ValueError as e:
        raise ValueError("--plan must be JSON text or @file with JSON: %s" % e)


def cmd_livecheck(a):
    from nsetrader import livecheck
    if a.plan:
        obj = _plan_arg(a.plan)
        if not isinstance(obj, dict):
            raise ValueError("--plan must be a JSON object (a plan or a pick)")
        if "exit_plan" in obj or "orders" in obj:
            plan = livecheck.plan_from_pick(obj, obj.get("_result"))
        else:
            plan = livecheck.normalize_plan(obj, a.symbol)
    else:
        if a.entry is None or a.stop is None or a.target is None:
            _err("livecheck: give --plan, or --entry, --stop and --target")
            return 2
        plan = {"symbol": a.symbol, "mode": a.mode, "entry_type": a.entry_type, "entry": a.entry, "stop": a.stop,
                "target": a.target}
        for k in ("session_date", "since", "valid_until", "start", "end"):
            v = getattr(a, k, None)
            if v:
                plan[k] = v
        if a.mode == "intraday" and not plan.get("session_date"):
            plan["session_date"] = livecheck.session_to_judge(a.now or None)[1].isoformat()
        plan = livecheck.normalize_plan(plan, a.symbol)
    res = livecheck.check(a.symbol, plan, now=a.now or None)
    if a.json:
        _json(res)
    else:
        _out(livecheck.format_text(res))
    return 0


def cmd_news(a):
    from nsetrader import newspicks
    t0 = time.time()
    res = newspicks.market_news(hours=a.hours, budget_s=a.budget)
    if a.json:
        _json(res)
        return 0
    eng = "Gemini (%s)" % res.get("model") if res.get("engine") in ("gemini", "mixed") else "the lexicon"
    _out("News from %s, last %d hours, read by %s%s" % (res.get("source"), res.get("hours") or a.hours, eng,
                                                      ("; Gemini not used: %s" % res["engine_reason"])
                                                      if res.get("engine") == "lexicon" and res.get("engine_reason")
                                                      else ""))
    mac = res.get("macro") or {}
    if mac:
        _out("Macro: %s (risk score %+.2f)%s" % (mac.get("label"), mac.get("risk_score") or 0.0,
                                                 (": " + mac["summary"]) if mac.get("summary") else ""))
        for idx, t in sorted((mac.get("sector_tilts") or {}).items(), key=lambda kv: -abs(kv[1].get("tilt") or 0)):
            _out("  %-26s %+.2f  %s" % (idx, t.get("tilt") or 0.0, t.get("reason") or ""))
    for kind in ("world", "india"):
        blk = res.get(kind) or {}
        _out("")
        _out("%s: %d headlines, read %s (%+.2f)" % (kind.title(), blk.get("count") or 0, blk.get("label"),
                                                   blk.get("sentiment") or 0.0))
        for it in (blk.get("items") or [])[: a.limit]:
            _out("  %s  %-8s %+.2f  %s" % (_dt(it["published"])[4:-4] if it.get("published") else "?",
                                            it.get("label") or "", it.get("sentiment") or 0.0, it.get("title")))
    for n in res.get("notes") or []:
        _out("Note: %s" % n)
    _out("")
    _out(res.get("note") or "")
    _out(res.get("disclaimer") or DISCLAIMER)
    if not a.quiet:
        _err("  done in %.1f s" % (time.time() - t0))
    return 0


def cmd_news_picks(a):
    from nsetrader import newspicks, picker
    syms = None
    if a.symbols:
        syms = [x.strip() for part in a.symbols for x in part.split(",") if x.strip()]
    if a.now:
        os.environ["NSETRADER_NOW"] = a.now
        market.parse_now(a.now)
    t0 = time.time()
    sug = newspicks.suggest(a.universe, symbols=syms, top=a.top, budget_s=a.budget)
    found = sug.get("symbols") or []
    res = None
    if found and not a.no_pick:
        try:
            capital = picker.parse_money(a.capital)
            pct = picker.parse_pct(a.pct)
            risk_amount, risk_pct = picker.parse_risk(a.risk)
            if a.risk_pct is not None and risk_amount is None:
                risk_pct = picker.parse_pct(a.risk_pct)
        except picker.PickError as e:
            _err("error: %s" % e)
            return 1

        def progress(stage, done, total, message):
            if not a.quiet:
                _err("  %-10s %d/%d %s" % (stage, done, total, message or ""))
        try:
            res = picker.pick(capital, pct, a.period, risk_amount=risk_amount, risk_pct=risk_pct, symbols=found,
                              top=a.pick_top, progress=progress,
                              live_check=False if a.no_live_check else None,
                              side=getattr(a, "side", None) or "long")
        except picker.PickError as e:
            _err("error: %s" % e)
            return 1
    if a.json:
        _json({"kind": "news_picks", "news": sug, "pick": res,
               "reason": None if found else "the news does not point at any stock right now"})
        return 0
    eng = "Gemini" if sug.get("engine") in ("gemini", "mixed") else "the lexicon"
    _out("Stocks the news points at (%s, %s, last %d hours, read by %s)" % (sug.get("source"), sug.get("universe"),
                                                                         sug.get("hours") or 48, eng))
    if sug.get("engine") == "lexicon" and sug.get("engine_reason"):
        _out("  Gemini not used: %s" % sug["engine_reason"])
    for c in sug.get("candidates") or []:
        _out("  %-14s %-28s rank %.2f  %s" % (c["symbol"], ", ".join(c.get("basis") or []), c.get("rank_score") or 0,
                                             c.get("reason") or ""))
    if not found:
        _out("  none: no headline was positive and relevant enough and no sector was tilted far enough")
    _out(sug.get("note") or "")
    if res is not None:
        _out("")
        _out(picker.format_text(res))
    else:
        _out(sug.get("disclaimer") or DISCLAIMER)
    if not a.quiet:
        _err("  done in %.1f s" % (time.time() - t0))
    return 0


def _us_main(argv):
    """`python3 -m nsetrader us ...` = `python3 -m nsetrader.us ...`. Loaded by name only here: the NSE modules
    never import the US package (docs/design/us.md §1, tests/test_us_market.py::TestIsolation)."""
    return importlib.import_module("nsetrader.us.cli").main(list(argv))


def cmd_us(a):
    return _us_main(a.us_args)


def cmd_analyze(a):
    from nsetrader import analyze
    if a.now:
        market.parse_now(a.now)
    query = " ".join(a.name).strip()

    def progress(stage, done, total, message):
        if not a.quiet:
            _err("  %-12s %s" % (stage, (message or "")[:110]))

    t0 = time.time()
    try:
        res = analyze.analyze(query, target_pct=a.pct, horizon=a.horizon, now=a.now or None, progress=progress)
    except analyze.AnalyzeError as e:
        _err("error: %s" % e)
        return 1
    if a.json:
        _json(res)
    else:
        _out(analyze.format_text(res))
    if not a.quiet:
        _err("  done in %.1f s" % (time.time() - t0))
    return 0 if res.get("ok") else 3


# ------------------------------------------------------------------ parser

def build_parser():
    p = argparse.ArgumentParser(prog="python3 -m nsetrader",
                                description="NSE stock finder: market clock, data and picks (IST, ₹).")
    p.add_argument("--version", action="version", version="nsetrader " + __version__)
    sub = p.add_subparsers(dest="cmd", metavar="command")

    s = sub.add_parser("status", help="NSE session state, next open, providers")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("holidays", help="NSE cash-market holidays")
    s.add_argument("--year", type=int)
    s.add_argument("--refresh", action="store_true", help="fetch the list from NSE's API into .cache/")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_holidays)

    s = sub.add_parser("universe", help="NIFTY lists / all EQ stocks")
    s.add_argument("--name", default="nifty200", help="nifty50, nifty100, nifty200, nifty500 or all")
    s.add_argument("--refresh", action="store_true", help="download a fresh copy from NSE archives")
    s.add_argument("--limit", type=int, default=0, help="show only the first N (0 = all)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_universe)

    s = sub.add_parser("chart", help="recent bars for a symbol or index")
    s.add_argument("symbol")
    s.add_argument("--interval", default="1d", help="1d, 60m, 15m, 5m or 1m")
    s.add_argument("--days", type=int, default=0, help="calendar days of history (default by interval)")
    s.add_argument("--bars", type=int, default=20, help="how many of the latest bars to print")
    s.add_argument("--providers", help="comma-separated provider order, e.g. moneycontrol,nse-bhavcopy")
    s.add_argument("--no-cache", action="store_true")
    s.add_argument("--json", action="store_true", help="print Series.to_dict()")
    s.set_defaults(fn=cmd_chart)

    s = sub.add_parser("quote", help="delayed last price")
    s.add_argument("symbol")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_quote)

    s = sub.add_parser("providers", help="data provider health")
    s.add_argument("--check", action="store_true", help="make one small live request to each provider")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_providers)

    s = sub.add_parser("capture", help="snapshot real data into fixture files")
    s.add_argument("--symbols", action="append", help="comma-separated symbols (repeatable)")
    s.add_argument("--universe", help="nifty50, nifty100, nifty200, nifty500 or all")
    s.add_argument("--index", action="append", help='an index to capture too, e.g. "NIFTY 50" (repeatable)')
    s.add_argument("--interval", default="1d")
    s.add_argument("--days", type=int, default=730)
    s.add_argument("--out", required=True, help="folder for <SYMBOL>_<interval>.json.gz files")
    s.add_argument("--workers", type=int, default=6)
    s.add_argument("--providers", help="comma-separated provider order")
    s.add_argument("--no-cache", action="store_true")
    s.add_argument("--no-gzip", action="store_true")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_capture)

    s = sub.add_parser("pick", help="find the best stock for capital, target %%, period and the risk you can take")
    s.add_argument("--capital", default="100000", help="rupees: 500000, 5L, 5,00,000")
    s.add_argument("--pct", default="3", help="target price move in %%, e.g. 3")
    s.add_argument("--period", default="1w", help="intraday, 2d, 1w, 2w, 1m, 3m or Nd")
    s.add_argument("--risk", default=None,
                   help='max loss at the stop: rupees (30000, 30k, "Rs 30,000", "₹30,000") or "1%%" of capital; '
                        'default 1%% of capital')
    s.add_argument("--risk-pct", default=None, help="max loss as %% of capital (used when --risk is not rupees)")
    s.add_argument("--universe", default="nifty200", help="nifty50, nifty100, nifty200, nifty500 or all")
    s.add_argument("--symbols", action="append", help="comma-separated .NS symbols instead of a universe")
    s.add_argument("--top", type=int, default=5, help="best pick + alternatives (default 5)")
    s.add_argument("--min-rr", type=float, default=None, metavar="R",
                   help="lowest reward:risk the best pick may have (default 1.0); the best pick also needs a "
                        "positive average simulated outcome")
    s.add_argument("--smc-filter", action="store_true",
                   help="only a candidate with bullish Smart Money Concepts structure can be the best pick (a "
                        "preference, not an edge: SMC did not improve the odds on NSE history); others stay listed")
    s.add_argument("--strategies", default=None, choices=["top5", "classic", "both"],
                   help="swing setups: top5 (default) = the 5 most reliable strategies of the swing-strategies "
                        "research, classic = the classic setups, both = all of them")
    s.add_argument("--no-order-flow", action="store_true",
                   help="skip the order-flow ideas (up to 3 more plans from the stocks money flowed into; also "
                        "$NSETRADER_PICK_ORDERFLOW=0)")
    s.add_argument("--no-live-check", action="store_true",
                   help="do not re-read the picks against today's session (the live check; also $NSETRADER_LIVECHECK=0)")
    s.add_argument("--no-news", action="store_true", help="do not read the Economic Times headlines per pick")
    s.add_argument("--side", default="long", choices=("long", "short", "both"),
                   help="long (default); short = intraday (MIS) short sales only, the %% is the target fall; both = "
                        "longs and intraday shorts ranked together (a swing period runs long only)")
    s.add_argument("--workers", type=int, default=None, help="download threads (default 10)")
    s.add_argument("--now", help='pretend it is this IST time, e.g. "2026-11-25 10:16" (sets $NSETRADER_NOW)')
    s.add_argument("--write-plan", nargs="?", const=os.path.join("trader", "plan.json"), metavar="PATH",
                   help="write the best pick to trader/plan.json (trader-exit's shape) for the rest of the pack")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_pick)

    s = sub.add_parser("livecheck", help="re-check a plan against today's session (a same-day read, not a forecast)")
    s.add_argument("symbol")
    s.add_argument("--plan", help="the plan or a pick as JSON text, or @file")
    s.add_argument("--entry", type=float)
    s.add_argument("--stop", type=float)
    s.add_argument("--target", type=float)
    s.add_argument("--mode", default="swing", choices=("swing", "intraday"))
    s.add_argument("--entry-type", default="market", choices=("market", "stop", "limit"))
    s.add_argument("--session-date", help="intraday: the session the plan is for (default: the session judged)")
    s.add_argument("--since", help="ISO time the level rules start looking (default 09:15 of the session)")
    s.add_argument("--valid-until", help="the entry's expiry: an ISO time (intraday) or a date (swing)")
    s.add_argument("--start", help="swing: the plan's first session (YYYY-MM-DD)")
    s.add_argument("--end", help="swing: the plan's last session (YYYY-MM-DD)")
    s.add_argument("--now", help='pretend it is this IST time, e.g. "2026-11-17 10:16"')
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_livecheck)

    s = sub.add_parser("news", help="world and India headlines from The Economic Times with their sentiment")
    s.add_argument("--hours", type=int, default=24, help="how far back (default 24)")
    s.add_argument("--budget", type=float, default=20.0, help="time budget in seconds (default 20)")
    s.add_argument("--limit", type=int, default=12, help="headlines shown per column (default 12)")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_news)

    s = sub.add_parser("news-picks", help="stocks the news points at, confirmed by the picker and the live check")
    s.add_argument("--universe", default="nifty100", help="nifty50, nifty100 (default), nifty200 or nifty500")
    s.add_argument("--symbols", action="append", help="comma-separated .NS symbols instead of a universe")
    s.add_argument("--top", type=int, default=10, help="news candidates (default 10)")
    s.add_argument("--budget", type=float, default=60.0, help="time budget for the news in seconds (default 60)")
    s.add_argument("--capital", default="100000", help="rupees: 500000, 5L, 5,00,000")
    s.add_argument("--pct", default="3", help="target price move in %%, e.g. 3")
    s.add_argument("--period", default="1w", help="intraday, 2d, 1w, 2w, 1m, 3m or Nd")
    s.add_argument("--risk", default=None, help='max loss at the stop: rupees or "1%%" of capital')
    s.add_argument("--risk-pct", default=None, help="max loss as %% of capital")
    s.add_argument("--pick-top", type=int, default=5, help="best pick + alternatives (default 5)")
    s.add_argument("--no-pick", action="store_true", help="only the news candidates, no trade plans")
    s.add_argument("--no-live-check", action="store_true", help="skip the live check of the plans")
    s.add_argument("--side", default="long", choices=("long", "short", "both"),
                   help="long (default), short (intraday short sales only) or both")
    s.add_argument("--now", help='pretend it is this IST time (sets $NSETRADER_NOW)')
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_news_picks)

    s = sub.add_parser("us", help="US stocks (NYSE / Nasdaq, dollars, ET): python3 -m nsetrader us --help",
                       add_help=False)
    s.add_argument("us_args", nargs=argparse.REMAINDER, help="the flags of python3 -m nsetrader.us")
    s.set_defaults(fn=cmd_us)

    s = sub.add_parser("analyze", help="one stock in depth: odds, technical + SMC, fundamentals, news, big money")
    s.add_argument("name", nargs="+", help='company name or .NS symbol, e.g. reliance, "tata motors", M&M.NS')
    s.add_argument("--pct", type=float, default=None,
                   help="the rise you ask about, in %% (default 5): 'chance of touching +X%% within the horizon'")
    s.add_argument("--horizon", default="1w", choices=("general", "1d", "1w", "2w", "1m", "3m", "6m", "1y", "3y", "5y"),
                   help="the time frame: general (near and long term together), 1d, 1w (default), 2w, 1m, 3m, "
                        "6m, 1y, 3y or 5y. It sets the verdict's weights, the time-frame reading, the summary and "
                        "the final analysis; the odds answer for it up to 3m, for 3m beyond (they stop at 3 "
                        "months: 6m and longer get scenarios, never a chance) and for 1m in the general view")
    s.add_argument("--now", help='pretend it is this IST time, e.g. "2026-11-24 10:00" (sets $NSETRADER_NOW)')
    s.add_argument("--quiet", action="store_true", help="no progress lines on stderr")
    s.add_argument("--json", action="store_true", help="print the DESIGN §10.3 JSON")
    s.set_defaults(fn=cmd_analyze)
    return p


def main(argv=None):
    try:
        if (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "") != "utf8":
            sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "us":
        # US stocks: everything after "us" goes to nsetrader.us.cli unchanged (its own --help too)
        return _us_main(args[1:])
    parser = build_parser()
    a = parser.parse_args(args)
    if not getattr(a, "fn", None):
        parser.print_help()
        return 2
    from nsetrader import data, net
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        _err("interrupted")
        return 130
    except data.DataError as e:
        _err("No data: %s" % e)
        return 1
    except net.NetError as e:
        _err("Network problem: %s" % e)
        return 1
    except ValueError as e:
        _err("error: %s" % e)
        return 1
    except OSError as e:
        _err("error: %s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
