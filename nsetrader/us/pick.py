"""nsetrader.us.pick: recommend(), the US stock pick (best + alternatives) for nsetrader.us. Contract: docs/design/us.md.

    recommend(capital_usd=10000, target_pct=5, horizon="2w", risk_usd=None, risk_pct=None, top=5,
              universe="sp100", symbols=None, now=None, progress=None, *, deadline_s=None,
              signals=("fundamentals", "copycat", "news"), offline=None, workers=12, sim_n=2000) -> dict
    format_text(result) -> str
    load_universe(name="sp100") -> list[{"ticker","name","sector","cik","sec_title"}]

Pipeline (each phase checks the time budget; when it runs out the result is partial, says so in
`warnings` and `data.partial`, and never raises for it):
  1. prices: daily bars for every ticker (prices.load: Nasdaq, then CNBC; cache), `workers` threads,
     up to 60% of the budget. The 13F copycat data loads in a background thread meanwhile.
  2. analysis: per stock, the swing setups (engine.detect) on the last completed bar, the
     first-passage simulation for each setup with the user's target and horizon, and a base-rate
     simulation (entry at the close, stop 2 ATR below, the same target and horizon).
  3. ranking, the NSE picker's rule (DESIGN §5 step 6): eligible when at least one share fits the risk
     budget, reward:risk >= 1, the average simulated outcome after fees is positive (ev_r_net > 0) and
     the odds counting the fill (p_target x p_fill, p_fill = 1 for a market entry) are at least 10%;
     ranked by rank_score = p_target x (0.75 + 0.25 x p_fill), then ev_r_net, setup score, ticker.
     best = the first, alternatives = the next top-1. With none eligible: best is None, `no_best_reason`
     says why, and the closest candidates (by ev_r_net) are listed as not recommended with the reason.
  4. signals for the picks only: SEC fundamentals, 13F copycat, Nasdaq headlines, the walk-forward
     history of the setup, and a verdict. Signals never change a probability.

Deadline: deadline_s (default 240 s when $VERCEL is set, the hosted function's ceiling being 300 s;
else 600 s). Times are ET with IST beside them. Money is dollars ($1,234.56); whole shares; long only.
"""

import concurrent.futures as cf
import csv
import datetime as _dt
import json
import os
import statistics
import threading
import time

from nsetrader import DISCLAIMER, net
from nsetrader.us import copycat as _copycat
from nsetrader.us import engine, market, prices
from nsetrader.us import fundamentals as _fund
from nsetrader.us import news as _news
from nsetrader.us.sources import Source, sec_headers

__all__ = ["recommend", "format_text", "load_universe", "universes", "DISCLAIMER_US", "LRS_NOTE", "FEES_NOTE",
           "US_DISCLAIMER", "default_deadline"]

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DISCLAIMER_US = ("US stocks: this is not a SEC- or FINRA-registered investment adviser or broker-dealer, and nothing "
                 "here is a recommendation to buy or sell a security.")
US_DISCLAIMER = DISCLAIMER + " " + DISCLAIMER_US
LRS_NOTE = ("For an India resident, buying US shares is an overseas investment under the RBI's Liberalised "
            "Remittance Scheme (LRS, up to USD 250,000 per financial year for all purposes together), through a bank "
            "or a platform that offers it; TCS can apply to the remittance, and Indian tax and disclosure rules "
            "apply to foreign holdings. Check the current rules with your bank or a tax adviser.")
FEES_NOTE = ("Commissions taken as $0 (most US online brokers; an India-based platform may add its own fees and a "
             "currency spread). On every sale the SEC Section 31 fee ($20.60 per $1 million sold since 2026-04-04) "
             "and FINRA's TAF ($0.000166 a share, at most $8.30) are passed on; both are included in the loss at "
             "the stop and the profit at the target.")
SIGNALS = ("fundamentals", "copycat", "news")
COMPANY_TICKERS = "https://www.sec.gov/files/company_tickers.json"


def default_deadline():
    return 240.0 if os.environ.get("VERCEL") else 600.0


# ------------------------------------------------------------------ universe

def universes():
    with open(os.path.join(DATA, "universes.json"), encoding="utf-8") as fh:
        return json.load(fh)


def load_universe(name="sp100"):
    meta = universes().get(name)
    if not meta:
        raise ValueError("unknown universe %r (known: %s)" % (name, ", ".join(sorted(universes()))))
    with open(os.path.join(DATA, meta["file"]), encoding="utf-8", newline="") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def _cik_rows(tickers, source):
    """SEC CIK and title for tickers outside the bundled universe (company_tickers.json, cached 7 days)."""
    holder = {}

    def produce():
        b = source.get(COMPANY_TICKERS, headers=sec_headers(), name="sec/company_tickers.json", timeout=30)
        holder["b"] = b
        return b

    try:
        if source.offline:
            raw = produce()
        else:
            try:
                raw = net.cached("us/sec/company_tickers.json", 7 * 86400, produce, stale_on_error=True)
            except OSError:
                raw = holder.get("b") or produce()
        data = json.loads(raw.decode("utf-8"))
    except (net.NetError, ValueError):
        return {}
    by = {}
    for v in data.values():
        by.setdefault(str(v["ticker"]).upper().replace("-", "."), v)
    out = {}
    for t in tickers:
        v = by.get(t)
        if v:
            out[t] = {"cik": str(v["cik_str"]).zfill(10), "sec_title": v["title"]}
    return out


# ------------------------------------------------------------------ helpers

class _Clock:
    def __init__(self, budget):
        self.t0 = time.time()
        self.budget = float(budget)
        self.end = self.t0 + self.budget

    def left(self):
        return self.end - time.time()

    def at(self, frac):
        return self.t0 + self.budget * frac

    def elapsed(self):
        return round(time.time() - self.t0, 2)


def _prog(progress, stage, done, total, msg=""):
    if progress:
        try:
            progress(stage, done, total, msg)
        except Exception:
            pass


def _et_ist(dt):
    e = market.as_et(dt)
    return {"et": e.isoformat(timespec="minutes"), "ist": market.to_ist(e).isoformat(timespec="minutes"),
            "text": market.format_et_ist(e)}


def _close_dt(d):
    s = market.session(d)
    return _dt.datetime.combine(d, s[1] if s else market.CLOSE, market.ET)


# ------------------------------------------------------------------ per-stock analysis

def _analyse(bars, row, target_pct, horizon, capital, budget, sim_n):
    """(candidate | None, base_p | None, skip_reason | None)."""
    if len(bars) < engine.MIN_BARS:
        return None, None, "only %d daily bars (at least %d needed)" % (len(bars), engine.MIN_BARS)
    i = len(bars) - 1
    tech = engine.technical_summary(bars, i)
    c = bars.c[i]
    atr = tech["atr_pct"] * c / 100 if tech["atr_pct"] else None
    base_p = None
    if atr:
        try:
            bstop = engine.round_down(c - 2 * atr)
            btgt = engine.round_down(c * (1 + target_pct / 100.0))
            if bstop < c < btgt:
                base_p = engine.simulate(bars, c, bstop, btgt, horizon, n=max(400, sim_n // 3),
                                         seed=engine.seed_for(bars.ticker, bars.last_date, "base"))["p_target"]
        except ValueError:
            base_p = None
    setups = engine.detect(bars, i)
    if not setups:
        return None, base_p, "no setup on %s" % bars.last_date
    best = None
    for s in setups:
        entry, stop = s["entry"], s["stop"]
        target = engine.round_down(entry * (1 + target_pct / 100.0))
        if target <= entry:
            continue
        try:
            sim = engine.simulate(bars, entry, stop, target, horizon, n=sim_n)
        except ValueError:
            continue
        pos = engine.size(capital, entry, stop, budget, target=target)
        rr = round((target - entry) / (entry - stop), 2)
        at_risk = pos["qty"] * (entry - stop) if pos["qty"] else 0.0
        fees = (pos["fees"]["at_stop"]["total"] + pos["fees"]["at_target"]["total"]) / 2.0 if pos["fees"] else 0.0
        ev_r_net = round(sim["ev_r"] - (fees / at_risk if at_risk else 0.0), 4)
        pf = 1.0 if s["entry_type"] == "market" else engine.p_fill(bars, entry, 2, n=max(500, sim_n // 2))
        pf = 1.0 if pf is None else pf
        cand = {"ticker": bars.ticker, "row": row, "bars": bars, "setup": s, "entry": entry, "stop": stop,
                "target": target, "sim": sim, "pos": pos, "rr": rr, "ev_r_net": ev_r_net, "p_fill": pf,
                "overall": round(sim["p_target"] * pf, 4),
                "rank_score": round(sim["p_target"] * (0.75 + 0.25 * pf), 4),
                "ev_usd": round(ev_r_net * at_risk, 2), "tech": tech}
        if best is None or (cand["rank_score"], cand["ev_r_net"]) > (best["rank_score"], best["ev_r_net"]):
            best = cand
    if best is None:
        return None, base_p, "setup found but the target is not above the entry"
    return best, base_p, None


MIN_OVERALL = 0.10


def _passes(c):
    """The NSE picker's eligibility rule (DESIGN §5 step 6), in dollars."""
    if c["pos"]["qty"] < 1:
        return False, c["pos"]["skip_reason"]
    if c["rr"] < 1:
        return False, "reward:risk %.2f is under 1 (the stop is further away than the target)" % c["rr"]
    if c["ev_r_net"] <= 0:
        return False, ("the simulation's average outcome after fees is not positive (%.2f R): the stop is hit more "
                       "often than the target pays for" % c["ev_r_net"])
    if c["overall"] < MIN_OVERALL:
        return False, ("the odds counting the fill are %s (target first %s x the buy-stop trading within 2 sessions %s), "
                       "under 10%%" % (engine.about(c["overall"]), engine.about(c["sim"]["p_target"]),
                                       engine.about(c["p_fill"])))
    return True, None


# ------------------------------------------------------------------ the pick dict

def _duration(sim, start):
    bt = sim.get("bars_to_target")
    if not bt:
        return {"median_sessions": None, "p25": None, "p75": None, "eta_date": None,
                "text": "the target was not reached in the simulated paths"}
    med, p25, p75 = bt["median"], bt["p25"], bt["p75"]
    eta = market.add_trading_days(start, med - 1)
    return {"median_sessions": med, "p25": p25, "p75": p75, "eta_date": eta.isoformat(),
            "text": "when the target is hit, typically in %d session%s (%d-%d), around %s" % (
                med, "" if med == 1 else "s", p25, p75, market.format_date(eta))}


def _verdict(tech_sig, fund, copy, newsig):
    parts = {}
    t = 1 if (tech_sig["setup_score"] >= 60 and tech_sig["trend"] in ("strong_up", "up")) else \
        (-1 if tech_sig["trend"] == "down" else 0)
    parts["technical"] = t
    if fund and fund.get("available") and (fund.get("coverage") or 0) >= 0.5:
        parts["fundamentals"] = 1 if fund["score"] >= 60 else (-1 if fund["score"] < 40 else 0)
    else:
        parts["fundamentals"] = None
    if copy and copy.get("available"):
        sc = copy.get("score") or 0
        parts["copycat"] = 1 if sc > 0 else (-1 if sc < 0 else 0)
    else:
        parts["copycat"] = None
    if newsig and newsig.get("available"):
        parts["news"] = -1 if newsig.get("caution") else 0
    else:
        parts["news"] = None
    have = {k: v for k, v in parts.items() if v is not None}
    total = sum(have.values())
    label = "Bullish" if total >= 2 else ("Bearish" if total <= -1 else "Neutral")
    sign = 1 if total > 0 else (-1 if total < 0 else 0)
    agree = sum(1 for v in have.values() if v == sign and v != 0) if sign else sum(1 for v in have.values() if v == 0)
    words = {1: "supports", 0: "neutral", -1: "against"}
    text = "%s: %d of %d signals with data agree (%s). It never changes the probability." % (
        label, agree, len(have), ", ".join("%s %s" % (k, words[v]) for k, v in have.items()))
    return {"label": label, "score": total, "agreement": "%d/%d" % (agree, len(have)), "parts": parts, "text": text}


def _pick_dict(c, rank, target_pct, horizon, horizon_label, base_rate, start, end, recommended, why_not):
    s, sim, pos, bars, row = c["setup"], c["sim"], c["pos"], c["bars"], c["row"]
    p = sim["p_target"]
    base_txt = engine.about(base_rate) if base_rate is not None else None
    statement = ("%s chance of reaching the target %s before the stop %s within %s, if the entry fills (%s; a "
                 "simulation from %s's own history, not a promise)." % (
                     engine.about(p).capitalize(), market.format_usd(c["target"]), market.format_usd(c["stop"]),
                     horizon_label, sim["method"], c["ticker"]))
    if s["entry_type"] == "stop":
        statement += (" The buy-stop trades within 2 sessions in %s of paths, so the odds counting the fill are %s."
                      % (engine.about(c["p_fill"]), engine.about(c["overall"])))
    if base_txt:
        statement += " Base rate: a typical stock in this scan, bought at its close with a 2-ATR stop, %s." % base_txt
    warnings = []
    if s["entry_type"] == "stop":
        warnings.append("Entry is a buy-stop at %s: if price never trades there by %s, there is no trade (the "
                        "simulation gives the stop order %s odds of filling within 2 sessions)."
                        % (market.format_usd(c["entry"]), market.format_date(s["valid_until"]), engine.about(c["p_fill"])))
    warnings.append("Check the next earnings date: a report inside the holding period can gap the price through "
                    "the stop (the loss can then exceed the planned %s)." % market.format_usd(pos["max_loss"]))
    if s.get("stop_clamp") == "max":
        warnings.append("The chart stop was further than 3 ATR / 10%; it was tightened to that limit.")
    if s.get("chart_resistance") and s["chart_resistance"] < c["target"]:
        warnings.append("The 52-week high %s sits below the target %s." % (
            market.format_usd(s["chart_resistance"]), market.format_usd(c["target"])))
    if p < 0.25:
        warnings.append("Low odds: %s in %s is a big move for this stock." % (
            "+%g%%" % target_pct, horizon_label))
    if bars.note:
        warnings.append("Prices: " + bars.note)
    tech_sig = {"setup": s["id"], "setup_score": s["score"], "trend": c["tech"]["trend"],
                "trend_text": c["tech"]["trend_text"], "rsi": c["tech"]["rsi"], "atr_pct": c["tech"]["atr_pct"],
                "rvol": c["tech"]["rvol"], "ema20": c["tech"]["ema20"], "ema50": c["tech"]["ema50"],
                "ema200": c["tech"]["ema200"], "high_52w": c["tech"]["high_52w"], "low_52w": c["tech"]["low_52w"],
                "score_parts": s["score_parts"]}
    fees = pos.get("fees") or {}
    return {
        "rank": rank, "ticker": c["ticker"], "name": row.get("name") or c["ticker"], "sector": row.get("sector"),
        "cik": row.get("cik") or None,
        "last": {"price": round(bars.c[-1], 2), "date": bars.last_date.isoformat(),
                 "text": "%s at the %s close" % (market.format_usd(bars.c[-1]), market.format_date(bars.last_date)),
                 "provider": bars.provider},
        "setup": {"id": s["id"], "label": s["label"], "score": s["score"], "mode": s["mode"]},
        "entry": {"price": c["entry"], "type": s["entry_type"], "how": s["how"], "valid_until": s["valid_until"],
                  "text": market.format_usd(c["entry"])},
        "stop": {"price": c["stop"], "basis": s["stop_basis"], "pct": round((c["entry"] - c["stop"]) / c["entry"] * 100, 2),
                 "text": market.format_usd(c["stop"])},
        "target": {"price": c["target"], "pct": target_pct, "text": market.format_usd(c["target"]),
                   "chart_resistance": s.get("chart_resistance")},
        "qty": pos["qty"],
        "position": {"qty": pos["qty"], "value": pos["value"], "capital_used_pct": pos["capital_used_pct"],
                     "limited_by": pos["limited_by"], "limit_note": pos["limit_note"], "risk_budget": pos["risk_budget"],
                     "risk_per_share": pos["risk_per_share"], "max_loss": pos["max_loss"],
                     "profit_at_target": pos["profit_at_target"], "skip_reason": pos["skip_reason"],
                     "fees": {"at_stop": fees.get("at_stop"), "at_target": fees.get("at_target"),
                              "commission": 0.0, "note": FEES_NOTE}},
        "probability": {"p": p, "text": engine.about(p), "p_stop": sim["p_stop"], "p_neither": sim["p_neither"],
                        "p_fill": c["p_fill"], "p_fill_text": engine.about(c["p_fill"]),
                        "overall": c["overall"], "overall_text": engine.about(c["overall"]),
                        "rank_score": c["rank_score"], "ev_r_net": c["ev_r_net"],
                        "horizon": horizon_label, "horizon_sessions": horizon, "start": start.isoformat(),
                        "end": end.isoformat(), "base_rate": base_rate, "base_rate_text": base_txt,
                        "base_rate_basis": "median over the scanned stocks: entry at the last close, stop 2 ATR below, "
                                           "the same target % and horizon", "ev_r": sim["ev_r"],
                        "method": sim["method"], "n": sim["n"], "seed": sim["seed"], "statement": statement,
                        "conditional_on_fill": s["entry_type"] == "stop"},
        "duration": _duration(sim, start),
        "reward_risk": c["rr"],
        "expected_usd": c["ev_usd"],
        "expected_usd_note": "the simulation's average outcome after fees, in dollars at this size; an average over "
                             "paths, not a forecast",
        "reasons": list(s["reasons"]) + ["Setup score %s/100" % s["score"]],
        "signals": {"technical": tech_sig, "fundamentals": None, "copycat": None, "news": None},
        "verdict": None,
        "history": None,
        "warnings": warnings,
        "recommended": recommended,
        "not_recommended_reason": why_not,
    }


# ------------------------------------------------------------------ recommend

def recommend(capital_usd=10000, target_pct=5, horizon="2w", risk_usd=None, risk_pct=None, top=5,
              universe="sp100", symbols=None, now=None, progress=None, *, deadline_s=None,
              signals=SIGNALS, offline=None, workers=12, sim_n=2000):
    clock = _Clock(deadline_s if deadline_s else default_deadline())
    capital = engine.parse_money(capital_usd)
    if not capital or capital <= 0:
        raise ValueError("capital must be a positive dollar amount")
    target_pct = float(target_pct)
    if not (0 < target_pct <= 100):
        raise ValueError("target_pct must be between 0 and 100 (a % move, like 5)")
    hz, hz_label = engine.parse_horizon(horizon)
    if risk_usd is not None:
        budget, budget_src = engine.parse_money(risk_usd), "amount"
    else:
        budget, budget_src = capital * (float(risk_pct) if risk_pct is not None else 1.0) / 100.0, "pct"
    if not budget or budget <= 0:
        raise ValueError("the risk budget must be positive")
    top = max(1, int(top))
    signals = tuple(signals or ())
    source = Source(offline=offline)
    warnings = []
    if budget > capital * 0.10:
        warnings.append("Your risk budget %s is more than 10%% of your capital %s." % (
            market.format_usd(budget), market.format_usd(capital)))

    n_et = market.now_et(now)
    status = market.market_status(n_et)
    last_session = market.last_completed_session(n_et)
    start = market.next_trading_day(last_session)
    end = market.add_trading_days(start, hz - 1)
    for d in (n_et.date(), end):
        w = market.calendar_warning(d)
        if w and w not in warnings:
            warnings.append(w)

    # universe
    if symbols:
        uni = {r["ticker"]: r for r in load_universe(universe)} if universe else {}
        tickers = []
        for s in symbols if not isinstance(symbols, str) else symbols.replace(",", " ").split():
            t = prices.normalize_ticker(s)
            if t and t not in tickers:
                tickers.append(t)
        if not tickers:
            raise ValueError("no symbols given")
        rows = {t: dict(uni.get(t) or {"ticker": t, "name": t, "sector": None, "cik": "", "sec_title": ""}) for t in tickers}
        missing = [t for t in tickers if not rows[t].get("cik")]
        if missing and any(x in signals for x in ("fundamentals", "copycat")):
            for t, extra in _cik_rows(missing, source).items():
                rows[t].update(extra)
                if rows[t]["name"] == t:
                    rows[t]["name"] = extra["sec_title"]
        uni_label = "your %d symbol%s" % (len(tickers), "" if len(tickers) == 1 else "s")
    else:
        rows = {r["ticker"]: r for r in load_universe(universe)}
        tickers = list(rows)
        uni_label = universes()[universe]["label"]
    _prog(progress, "Universe", len(tickers), len(tickers), uni_label)

    # copycat in the background
    copy_box = {}
    copy_thread = None
    if "copycat" in signals:
        def _copy():
            try:
                copy_box["v"] = _copycat.load(source=source, universe_rows=list(rows.values()),
                                              deadline=clock.at(0.85))
            except Exception as e:  # never fatal
                copy_box["err"] = str(e)[:200]
        copy_thread = threading.Thread(target=_copy, name="us-copycat", daemon=True)
        copy_thread.start()

    # 1. prices
    t_prices = time.time()
    breaker = prices.Breaker()
    got, failed = {}, []
    ex = cf.ThreadPoolExecutor(max_workers=max(1, int(workers)), thread_name_prefix="us-prices")
    futs = {ex.submit(prices.load, t, now=n_et, source=source, breaker=breaker): t for t in tickers}
    done_n = 0
    partial_prices = False
    try:
        for f in cf.as_completed(futs, timeout=max(1.0, clock.at(0.60) - time.time())):
            t = futs[f]
            done_n += 1
            try:
                got[t] = f.result()
            except Exception as e:
                failed.append({"ticker": t, "reason": str(e)[:200]})
            _prog(progress, "Prices", done_n, len(tickers), t)
    except cf.TimeoutError:
        partial_prices = True
        for f, t in futs.items():
            if not f.done():
                f.cancel()
                failed.append({"ticker": t, "reason": "not fetched: out of time"})
    ex.shutdown(wait=False, cancel_futures=True)
    t_prices = round(time.time() - t_prices, 2)
    if partial_prices:
        warnings.append("Out of time while loading prices: %d of %d stocks were scanned." % (len(got), len(tickers)))

    # 2. analysis
    t_an = time.time()
    cands, base_ps, skipped = [], [], []
    stale = {}
    analysed_n = 0
    for k, t in enumerate(sorted(got)):
        b = got[t]
        if b.last_date < last_session:
            stale[t] = b.last_date.isoformat()
        try:
            c, bp, why = _analyse(b, rows.get(t, {"ticker": t}), target_pct, hz, capital, budget, sim_n)
        except Exception as e:  # one bad series must not sink the scan
            c, bp, why = None, None, "analysis failed: %s" % str(e)[:120]
        analysed_n += 1
        if bp is not None:
            base_ps.append(bp)
        if c:
            cands.append(c)
        elif why:
            skipped.append({"ticker": t, "reason": why})
        _prog(progress, "Setups", k + 1, len(got), t)
        if time.time() > clock.at(0.80):
            warnings.append("Out of time while analysing: %d of %d loaded stocks were analysed." % (k + 1, len(got)))
            partial_prices = True
            break
    if stale:
        warnings.append("%d stock%s had no bar for %s (last bars: %s)." % (
            len(stale), "" if len(stale) == 1 else "s", market.format_date(last_session),
            ", ".join("%s %s" % kv for kv in sorted(stale.items())[:6])))
    base_rate = round(statistics.median(base_ps), 4) if base_ps else None
    t_an = round(time.time() - t_an, 2)

    # 3. ranking
    passing, closest = [], []
    for c in cands:
        ok, why = _passes(c)
        (passing if ok else closest).append((c, why))
    passing.sort(key=lambda cw: (cw[0]["rank_score"], cw[0]["ev_r_net"], cw[0]["setup"]["score"], cw[0]["ticker"]),
                 reverse=True)
    closest.sort(key=lambda cw: (cw[0]["ev_r_net"], cw[0]["rank_score"]), reverse=True)
    picks = []
    no_best = None
    if passing:
        for r, (c, _) in enumerate(passing[:top]):
            picks.append(_pick_dict(c, r + 1, target_pct, hz, hz_label, base_rate, start, end, True, None))
    else:
        if not got:
            no_best = "No prices could be loaded, so nothing was scanned."
        elif not cands:
            no_best = "None of the %d scanned stocks has a breakout or pullback setup on %s." % (
                len(got), market.format_date(last_session))
        else:
            why = {}
            for _, w in closest:
                k = ("reward:risk under 1" if w.startswith("reward:risk") else
                     "average outcome after fees not positive" if w.startswith("the simulation's average") else
                     "odds counting the fill under 10%" if w.startswith("the odds counting") else
                     "one share over the risk budget or capital")
                why[k] = why.get(k, 0) + 1
            no_best = ("No candidate passes the rule (at least one share within your %s risk budget, reward:risk at "
                       "least 1, a positive average outcome after fees, odds counting the fill at least 10%%): %d "
                       "setups were found and all failed it (%s). A bigger target %% raises reward:risk; a longer "
                       "horizon gives the move more time." % (
                           market.format_usd(budget), len(cands),
                           "; ".join("%s: %d" % kv for kv in sorted(why.items(), key=lambda kv: -kv[1]))))
        for r, (c, why) in enumerate(closest[:top]):
            picks.append(_pick_dict(c, r + 1, target_pct, hz, hz_label, base_rate, start, end, False, why))

    # 4. signals for the picks
    t_sig = time.time()
    by_t = {p["ticker"]: p for p in picks}
    cand_by_t = {c["ticker"]: c for c in cands}
    jobs = {}
    sx = cf.ThreadPoolExecutor(max_workers=4, thread_name_prefix="us-signals")
    for p in picks:
        if "fundamentals" in signals and p.get("cik"):
            jobs[sx.submit(_fund.for_cik, p["cik"], source, p["last"]["price"],
                           (p.get("sector") or "") == "Financials")] = (p["ticker"], "fundamentals")
        if "news" in signals:
            jobs[sx.submit(_news.headlines, p["ticker"], source, n_et)] = (p["ticker"], "news")
    for p in picks:
        c = cand_by_t[p["ticker"]]
        if time.time() < clock.at(0.92):
            try:
                h = engine.history(c["bars"], c["setup"]["id"], target_pct, hz)
                h["text"] = ("this setup on %s since %s: %d past trades, target first in %s" % (
                    p["ticker"], h["from"], h["n"], engine.about(h["hit_rate"])) if h["n"] else
                    "this setup has no closed past trades on %s in the data" % p["ticker"])
                h["note"] = "a record of the past, beside the simulation; it does not change it"
                p["history"] = h
            except Exception:
                p["history"] = None
    try:
        for f in cf.as_completed(jobs, timeout=max(1.0, clock.at(0.95) - time.time())):
            t, kind = jobs[f]
            try:
                res = f.result()
            except Exception as e:
                res = {"available": False, "score": None, "coverage": 0.0, "text": "not available (%s)" % str(e)[:160]}
            by_t[t]["signals"][kind] = res
    except cf.TimeoutError:
        warnings.append("Out of time while reading fundamentals and news for the picks.")
    sx.shutdown(wait=False, cancel_futures=True)
    copy = None
    if copy_thread is not None:
        copy_thread.join(timeout=max(0.0, clock.at(0.97) - time.time()))
        copy = copy_box.get("v")
        if copy_thread.is_alive():
            warnings.append("Out of time while reading 13F filings; the copycat signal is missing.")
        elif copy_box.get("err"):
            warnings.append("13F filings could not be read: %s" % copy_box["err"])
    for p in picks:
        sig = p["signals"]
        if "fundamentals" in signals and sig["fundamentals"] is None:
            sig["fundamentals"] = {"available": False, "score": None, "coverage": 0.0,
                                   "text": "not available (no SEC CIK)" if not p.get("cik") else "not available (out of time)"}
        if "copycat" in signals:
            sig["copycat"] = _copycat.signal(copy, p["ticker"])
        if "news" in signals and sig["news"] is None:
            sig["news"] = {"available": False, "items": [], "text": "not available (out of time)"}
        p["verdict"] = _verdict(sig["technical"], sig["fundamentals"], sig["copycat"], sig["news"])
        f = sig.get("fundamentals") or {}
        if f.get("available"):
            p["reasons"].append("Fundamentals: " + f["text"])
        cc = sig.get("copycat") or {}
        if cc.get("available") and cc.get("items"):
            p["reasons"].append("13F: " + cc["text"])
    t_sig = round(time.time() - t_sig, 2)

    if base_rate is not None and base_rate < 0.2:
        warnings.append("+%g%% within %s is a big move for these stocks: a typical one reaches it before a 2-ATR stop "
                        "%s of the time." % (target_pct, hz_label, engine.about(base_rate)))
    if status["state"] == "open":
        warnings.append("NYSE is open now: the levels come from the %s close. Check the live price before acting: a "
                        "buy-stop already passed or a price already under the stop voids the plan." % (
                            market.format_date(last_session)))
    else:
        warnings.append("%s. Entries are for the next session, %s." % (
            status["text"], market.format_et_ist(_dt.datetime.combine(start, market.OPEN, market.ET))))
    br = breaker.state()
    if br:
        warnings.append("Price provider skipped for the rest of the scan: %s." % "; ".join(
            "%s (%s)" % kv for kv in br.items()))

    prov = {}
    for b in got.values():
        prov[b.provider] = prov.get(b.provider, 0) + 1
    partial = partial_prices or any(w.startswith("Out of time") for w in warnings)
    best = picks[0] if picks and picks[0]["recommended"] else None
    alternatives = picks[1:] if best else picks
    result = {
        "kind": "us-pick", "market": "US",
        "query": {"capital_usd": capital, "target_pct": target_pct, "horizon": str(horizon), "horizon_sessions": hz,
                  "horizon_label": hz_label, "risk_usd": round(budget, 2), "risk_source": budget_src,
                  "risk_pct_of_capital": round(budget / capital * 100, 2), "top": top, "universe": universe,
                  "symbols": list(tickers) if symbols else None, "signals": list(signals)},
        "best": best,
        "alternatives": alternatives,
        "no_best_reason": no_best,
        "candidates_found": len(cands),
        "candidates_passing": len(passing),
        "base_rate": {"p": base_rate, "text": engine.about(base_rate) if base_rate is not None else None,
                      "n": len(base_ps), "basis": "median simulated chance over the scanned stocks of +%g%% before a "
                                                 "2-ATR stop within %s, entry at the last close" % (target_pct, hz_label)},
        "market_status": status,
        "plan_window": {"start": start.isoformat(), "end": end.isoformat(),
                        "first_open": _et_ist(_dt.datetime.combine(start, market.OPEN, market.ET)),
                        "last_close": _et_ist(_close_dt(end))},
        "data": {
            "universe": uni_label, "requested": len(tickers), "loaded": len(got), "analysed": analysed_n,
            "failed": failed[:30], "failed_count": len(failed), "skipped_count": len(skipped),
            "skipped": skipped[:30], "providers": prov,
            "cached": sum(1 for b in got.values() if getattr(b, "cached", False)),
            "breaker": br,
            "as_of": dict(_et_ist(_close_dt(last_session)), session=last_session.isoformat()),
            "generated_at": _et_ist(n_et),
            "sources": {"prices": "api.nasdaq.com historical (primary), ts-api.cnbc.com 1Y (fallback)",
                        "fundamentals": "data.sec.gov XBRL companyfacts", "copycat": "SEC EDGAR 13F-HR",
                        "news": "nasdaq.com RSS", "calendar": market.calendar_info()},
            "timings": {"prices_s": t_prices, "analysis_s": t_an, "signals_s": t_sig, "total_s": clock.elapsed()},
            "deadline_s": clock.budget, "partial": partial, "offline": bool(offline),
            "copycat_filers": (copy or {}).get("filers"),
        },
        "warnings": warnings,
        "notes": {"lrs": LRS_NOTE, "fees": FEES_NOTE, "copycat": _copycat.CAVEAT,
                  "probability": "Probabilities are simulations from each stock's own daily history, shown as "
                                 "\"about N%\" with the horizon and the base rate; never a promise. Fundamentals, 13F "
                                 "and news are shown beside them and never change them."},
        "disclaimer": US_DISCLAIMER,
        "disclaimer_us": DISCLAIMER_US,
    }
    result["data"]["timings"]["total_s"] = clock.elapsed()
    _prog(progress, "Done", 1, 1, "")
    return result


# ------------------------------------------------------------------ text

def _pick_text(p, L, best=False):
    head = "BEST" if best else ("#%d" % p["rank"] if p["recommended"] else "#%d (not recommended)" % p["rank"])
    L.append("%s  %s  %s  (%s)" % (head, p["ticker"], p["name"], p["sector"] or "sector n/a"))
    L.append("  Last: %s. Setup: %s (score %s/100)." % (p["last"]["text"], p["setup"]["label"], p["setup"]["score"]))
    if p.get("not_recommended_reason"):
        L.append("  Not recommended: %s" % p["not_recommended_reason"])
    L.append("  Entry: %s. %s; valid until %s." % (p["entry"]["text"], p["entry"]["how"],
                                                   market.format_date(p["entry"]["valid_until"])))
    L.append("  Stop: %s (%.2f%% below, %s).  Target: %s (+%g%%).  Reward:risk %.2f." % (
        p["stop"]["text"], p["stop"]["pct"], p["stop"]["basis"], p["target"]["text"], p["target"]["pct"],
        p["reward_risk"]))
    pos = p["position"]
    if pos["qty"]:
        L.append("  Size: %d shares = %s. Loss at the stop %s; profit at the target %s (fees included). %s." % (
            pos["qty"], market.format_usd(pos["value"]), market.format_usd(pos["max_loss"]),
            market.format_usd(pos["profit_at_target"]), pos["limit_note"]))
    else:
        L.append("  Size: 0 shares (%s)." % pos["skip_reason"])
    pr = p["probability"]
    L.append("  Odds: %s" % pr["statement"])
    L.append("  Duration: %s." % p["duration"]["text"])
    if p.get("history"):
        L.append("  History: %s (%s)." % (p["history"]["text"], p["history"]["note"]))
    sig = p["signals"]
    if sig.get("fundamentals"):
        L.append("  Fundamentals: %s." % sig["fundamentals"].get("text"))
    if sig.get("copycat"):
        L.append("  13F: %s." % sig["copycat"].get("text"))
    if sig.get("news"):
        L.append("  News: %s." % (sig["news"].get("text") or "n/a"))
        for it in (sig["news"].get("items") or [])[:3]:
            L.append("    - %s%s" % (it["title"], " (%s)" % ", ".join(it["tags"]) if it.get("tags") else ""))
    if p.get("verdict"):
        L.append("  Verdict: %s" % p["verdict"]["text"])
    for w in p["warnings"]:
        L.append("  ! %s" % w)


def format_text(res):
    q = res["query"]
    L = []
    L.append("US stock pick (NYSE/Nasdaq): %s capital, +%g%% within %s, risk %s (%s%% of capital)" % (
        market.format_usd(q["capital_usd"]), q["target_pct"], q["horizon_label"], market.format_usd(q["risk_usd"]),
        q["risk_pct_of_capital"]))
    d = res["data"]
    L.append("Market: %s. Data: %d of %d %s loaded (%s), as of the %s close, %s." % (
        res["market_status"]["text"], d["loaded"], d["requested"], d["universe"],
        ", ".join("%s %d" % kv for kv in sorted(d["providers"].items())) or "none",
        market.format_date(d["as_of"]["session"]), d["as_of"]["text"]))
    pw = res["plan_window"]
    L.append("Plan window: %s to %s." % (pw["first_open"]["text"], pw["last_close"]["text"]))
    L.append("")
    if res["best"]:
        _pick_text(res["best"], L, best=True)
    else:
        L.append("No best stock: %s" % res["no_best_reason"])
    for p in res["alternatives"]:
        L.append("")
        _pick_text(p, L)
    L.append("")
    if res["base_rate"]["p"] is not None:
        L.append("Base rate: %s (%s, %d stocks)." % (res["base_rate"]["text"], res["base_rate"]["basis"],
                                                     res["base_rate"]["n"]))
    for w in res["warnings"]:
        L.append("! %s" % w)
    L.append("Timing: %.1f s (prices %.1f s, analysis %.1f s, signals %.1f s; budget %d s)%s." % (
        d["timings"]["total_s"], d["timings"]["prices_s"], d["timings"]["analysis_s"], d["timings"]["signals_s"],
        d["deadline_s"], ", PARTIAL" if d["partial"] else ""))
    L.append("")
    L.append("Fees: " + res["notes"]["fees"])
    L.append("India residents: " + res["notes"]["lrs"])
    L.append(res["disclaimer"])
    return "\n".join(L)
