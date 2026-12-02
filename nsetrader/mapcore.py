"""Market-neutral heat map arithmetic (docs/design/heatmap.md §3). Imports nothing market-specific, so the NSE map
(nsetrader.heatmap) and the US map (nsetrader.us.heatmap) both use it, like analystcore.

    summarize(rows, *, bench_pct=None, bench_name=None, gap_scale=1, weight_key="mcap") -> dict
        rows: [{"symbol", "name", "sector", "change_pct", "mcap", optional "from_high_pct", "rvol"}]
        bench_pct None: the map's own size-weighted move is the benchmark ("this map, size-weighted").
        weight_key: the row field that weights the map ("mcap", or "index_weight_pct" for a sector index's members).
        Fills on every row: weight_pct (share of the map's market cap), contribution_pp (weight x move, in
        percentage points of the cap-weighted map), vs_group_pp (the move minus its sector group's cap-weighted
        move), vs_bench_pp (the move minus the benchmark's, when given).
        Answers {"groups", "breadth", "contributors", "lists", "insights"}.
    rotation(sectors, bench, long_key="1m", short_key="1w") -> list
        sectors / bench: {"name", "returns": {period: pct}}. Adds "rs_long_pp", "rs_short_pp" and "quadrant"
        (leading / weakening / lagging / improving): a simplified relative-rotation view, not the proprietary RRG.
    history_stats(closes, volumes, last=None) -> {"sma20", "above_sma20", "sigma_pct", "rvol"}
        closes / volumes: completed sessions, oldest first, already adjusted for splits and bonuses; the last
        is the latest session. rvol = its volume / the mean of the 20 before; sigma_pct = the standard
        deviation of the last 20 daily moves in %; above_sma20 compares `last` (default the last close).
    move_in_sigmas(change_pct, sigma_pct, sessions) -> float|None   the move as a multiple of the typical move
        over that many sessions (sigma x sqrt(sessions)): 2 or more is unusual for that stock
    clip(x) -> float|None, pct(a, b) -> float|None

Honesty: every number here describes the past. Nothing in this module produces or changes a probability;
the insight texts describe what happened and never say "buy" or "will".
"""

import math

__all__ = ["summarize", "rotation", "history_stats", "move_in_sigmas", "clip", "pct", "NEAR_HIGH_PCT", "UNUSUAL_RVOL", "NARROW_GAP_PP", "QUADRANTS"]

NEAR_HIGH_PCT = 3.0          # within 3% of the 52-week high counts as "near the high"
UNUSUAL_RVOL = 2.0           # volume at least twice the 20-session average
UNUSUAL_SIGMAS = 2.0         # a move at least twice the stock's typical move over the period
WINDOW = 20
NARROW_GAP_PP = 0.5          # cap-weighted vs typical stock gap that counts as a narrow move (scaled by period)
LIST_N = 5
QUADRANTS = {
    "leading": "ahead of the benchmark over both windows",
    "weakening": "ahead over the long window, behind over the short one",
    "lagging": "behind over both windows",
    "improving": "behind over the long window, ahead over the short one",
}


def clip(x, nd=2):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if math.isfinite(x) else None


def pct(a, b, nd=2):
    a, b = clip(a, 6), clip(b, 6)
    if a is None or not b:
        return None
    return round((a / b - 1) * 100, nd)


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _signed(x, nd=1):
    if x is None:
        return "n/a"
    s = ("%+." + str(nd) + "f") % x
    return s.replace("-", "−")


def history_stats(closes, volumes, last=None):
    """20-session statistics (module doc). Missing values answer None."""
    c = [float(x) for x in closes if x]
    out = {"sma20": None, "above_sma20": None, "sigma_pct": None, "rvol": None}
    if len(c) >= WINDOW:
        sma = sum(c[-WINDOW:]) / WINDOW
        ref = float(last) if last else c[-1]
        out["sma20"] = clip(sma)
        out["above_sma20"] = ref > sma
    if len(c) >= WINDOW + 1:
        rets = [math.log(c[i] / c[i - 1]) for i in range(len(c) - WINDOW, len(c)) if c[i - 1] > 0]
        if len(rets) >= WINDOW // 2:
            m = sum(rets) / len(rets)
            sd = math.sqrt(sum((x - m) ** 2 for x in rets) / max(1, len(rets) - 1))
            out["sigma_pct"] = clip(sd * 100, 3)
    v = [float(x or 0) for x in volumes]
    if len(v) >= WINDOW // 2 + 1 and v[-1] > 0:
        prior = [x for x in v[-WINDOW - 1:-1] if x > 0]
        if len(prior) >= WINDOW // 2:
            avg = sum(prior) / len(prior)
            out["rvol"] = clip(v[-1] / avg) if avg else None
    return out


def move_in_sigmas(change_pct, sigma_pct, sessions):
    ch, sg = clip(change_pct), clip(sigma_pct, 4)
    if ch is None or not sg or not sessions or sessions < 1:
        return None
    return round(ch / (sg * math.sqrt(sessions)), 2)


def _brief(r, key="change_pct"):
    return {"symbol": r["symbol"], "name": r.get("name"), "sector": r.get("sector"), "change_pct": r.get("change_pct"),
            "value": r.get(key)}


def _counts(rs):
    adv = sum(1 for r in rs if r["change_pct"] > 0)
    dec = sum(1 for r in rs if r["change_pct"] < 0)
    return adv, dec, len(rs) - adv - dec


def summarize(rows, *, bench_pct=None, bench_name=None, gap_scale=1.0, weight_key="mcap"):
    """Groups, breadth, contributors, lists and insight lines for the map rows (see the module doc).
    gap_scale widens the "narrow move" threshold for longer periods (1 for a day)."""
    live = [r for r in rows if clip(r.get("change_pct")) is not None]
    total_cap = sum(max(0.0, float(r.get(weight_key) or 0)) for r in live)
    if bench_pct is None and total_cap:
        # no index number for this moment (a live US session): the map's own size-weighted move stands in
        bench_pct = sum(r["change_pct"] * max(0.0, float(r.get(weight_key) or 0)) for r in live) / total_cap
        bench_name = "this map, size-weighted"
    for r in rows:
        cap = max(0.0, float(r.get(weight_key) or 0))
        r["weight_pct"] = round(cap / total_cap * 100, 3) if total_cap else None
        ch = clip(r.get("change_pct"))
        r["contribution_pp"] = round(ch * cap / total_cap, 4) if (total_cap and ch is not None) else None
        r["vs_bench_pp"] = round(ch - bench_pct, 2) if (ch is not None and bench_pct is not None) else None

    # sector groups (cap-weighted, plus the plain mean)
    by = {}
    for r in live:
        by.setdefault(r.get("sector") or "Other", []).append(r)
    groups = []
    for name, rs in by.items():
        cap = sum(max(0.0, float(r.get(weight_key) or 0)) for r in rs)
        cw = (sum(r["change_pct"] * max(0.0, float(r.get(weight_key) or 0)) for r in rs) / cap) if cap else None
        eq = sum(r["change_pct"] for r in rs) / len(rs)
        adv, dec, unch = _counts(rs)
        best = max(rs, key=lambda r: r["change_pct"])
        worst = min(rs, key=lambda r: r["change_pct"])
        groups.append({"name": name, "count": len(rs), "mcap": round(cap, 2),
                       "weight_pct": round(cap / total_cap * 100, 2) if total_cap else None,
                       "change_pct": clip(cw if cw is not None else eq), "equal_pct": clip(eq),
                       "advances": adv, "declines": dec, "unchanged": unch,
                       "best": _brief(best), "worst": _brief(worst)})
        gch = clip(cw if cw is not None else eq)
        for r in rs:
            r["vs_group_pp"] = round(r["change_pct"] - gch, 2) if gch is not None else None
    groups.sort(key=lambda g: -(g["mcap"] or 0))
    for r in rows:
        r.setdefault("vs_group_pp", None)

    # breadth
    adv, dec, unch = _counts(live)
    cw = (sum(r["contribution_pp"] for r in live if r["contribution_pp"] is not None)) if total_cap else None
    eq = (sum(r["change_pct"] for r in live) / len(live)) if live else None
    med = _median([r["change_pct"] for r in live])
    breadth = {"advances": adv, "declines": dec, "unchanged": unch, "of": len(live),
               "pct_up": round(adv / len(live) * 100, 1) if live else None,
               "cap_weighted_pct": clip(cw), "equal_weighted_pct": clip(eq), "median_pct": clip(med),
               "gap_pp": clip(cw - med) if (cw is not None and med is not None) else None,
               "bench_pct": clip(bench_pct), "bench_name": bench_name}
    with_sma = [r for r in live if r.get("above_sma20") is not None]
    breadth["above_sma20"] = sum(1 for r in with_sma if r["above_sma20"]) if with_sma else None
    breadth["above_sma20_of"] = len(with_sma)
    breadth["above_sma20_pct"] = round(breadth["above_sma20"] / len(with_sma) * 100, 1) if with_sma else None

    # who moved the cap-weighted map
    contrib = sorted([r for r in live if r["contribution_pp"] is not None], key=lambda r: r["contribution_pp"])
    contributors = {"up": [dict(_brief(r, "contribution_pp"), weight_pct=r["weight_pct"]) for r in contrib[::-1][:LIST_N]
                           if r["contribution_pp"] > 0],
                    "down": [dict(_brief(r, "contribution_pp"), weight_pct=r["weight_pct"]) for r in contrib[:LIST_N]
                             if r["contribution_pp"] < 0]}

    ranked = sorted(live, key=lambda r: r["change_pct"])
    near = sorted([r for r in live if clip(r.get("from_high_pct")) is not None and r["from_high_pct"] >= -NEAR_HIGH_PCT],
                  key=lambda r: -r["from_high_pct"])
    unusual = sorted([r for r in live if (clip(r.get("rvol")) or 0) >= UNUSUAL_RVOL], key=lambda r: -r["rvol"])
    big = sorted([r for r in live if abs(clip(r.get("move_sigmas")) or 0) >= UNUSUAL_SIGMAS],
                 key=lambda r: -abs(r["move_sigmas"]))
    top_groups = [g["name"] for g in sorted(groups, key=lambda g: -(g["change_pct"] or 0))
                  if g["count"] >= 2 and (g["change_pct"] or 0) > 0][:2]
    strong = sorted([r for r in live if r.get("sector") in top_groups and (r.get("vs_group_pp") or 0) > 0],
                    key=lambda r: -r["change_pct"])
    lists = {"leaders": [_brief(r) for r in ranked[::-1][:LIST_N] if r["change_pct"] > 0],
             "laggards": [_brief(r) for r in ranked[:LIST_N] if r["change_pct"] < 0],
             "near_high": [_brief(r, "from_high_pct") for r in near[:8]], "near_high_count": len(near),
             "unusual_volume": [_brief(r, "rvol") for r in unusual[:8]], "unusual_volume_count": len(unusual),
             "unusual_moves": [_brief(r, "move_sigmas") for r in big[:8]], "unusual_moves_count": len(big),
             "strong_in_strong": [_brief(r, "vs_group_pp") for r in strong[:LIST_N]], "strong_groups": top_groups}

    return {"groups": groups, "breadth": breadth, "contributors": contributors, "lists": lists,
            "insights": _insights(breadth, groups, contributors, lists, gap_scale)}


def _insights(b, groups, contributors, lists, gap_scale):
    out = []
    if not b["of"]:
        return out
    tone = "up" if b["pct_up"] >= 60 else "down" if b["pct_up"] <= 40 else "flat"
    out.append({"kind": "breadth", "tone": tone,
                "text": "%d of %d stocks rose (%s%%), %d fell." % (b["advances"], b["of"], _fmt(b["pct_up"], 0),
                                                                   b["declines"])})
    if b.get("above_sma20_pct") is not None:
        p = b["above_sma20_pct"]
        out.append({"kind": "trend", "tone": "up" if p >= 60 else "down" if p <= 40 else "flat",
                    "text": "%d of %d stocks (%s%%) are above their 20-day average." % (
                        b["above_sma20"], b["above_sma20_of"], _fmt(p, 0))})
    cw, med, gap = b["cap_weighted_pct"], b["median_pct"], b["gap_pp"]
    if cw is not None and med is not None:
        thr = NARROW_GAP_PP * gap_scale
        side = contributors["up"] if gap > 0 else contributors["down"]
        names = ", ".join("%s %s%%" % (_base(c["symbol"]), _signed(c["change_pct"])) for c in side[:3])
        if abs(gap) < thr:
            out.append({"kind": "broad", "tone": "flat",
                        "text": "Broad move: the typical stock (%s%%) moved about as much as the size-weighted map "
                                "(%s%%)." % (_signed(med), _signed(cw))})
        elif (cw > 0) != (med > 0) or abs(gap) >= 2 * thr:
            pts = sum(c["value"] for c in side[:3])
            out.append({"kind": "narrow", "tone": "warn",
                        "text": "Narrow move: weighted by size the map is %s%%, but the typical stock is %s%%. "
                                "A few large stocks set the colour%s." % (
                                    _signed(cw), _signed(med),
                                    ((" (%s added %s of the %s points)" if abs(pts) <= abs(cw) else
                                      " (%s together moved it %s points; the whole map's move is %s)")
                                     % (names, _signed(pts, 2), _signed(cw, 2))) if names else "")})
        else:
            out.append({"kind": "large", "tone": "flat",
                        "text": "Large stocks did %s than the typical stock: size-weighted %s%%, typical %s%%%s." % (
                            "better" if gap > 0 else "worse", _signed(cw), _signed(med),
                            (" (led by %s)" % names) if names else "")})
    ranked = [g for g in groups if g["count"] >= 2 and g["change_pct"] is not None]
    if len(ranked) >= 2:
        ranked.sort(key=lambda g: -g["change_pct"])
        hi, lo = ranked[0], ranked[-1]
        out.append({"kind": "groups", "tone": "flat",
                    "text": "Strongest group: %s %s%% (%d of %d up). Weakest: %s %s%% (%d of %d up)." % (
                        hi["name"], _signed(hi["change_pct"]), hi["advances"], hi["count"],
                        lo["name"], _signed(lo["change_pct"]), lo["advances"], lo["count"])})
    if lists["near_high_count"]:
        names = ", ".join(_base(r["symbol"]) for r in lists["near_high"][:5])
        out.append({"kind": "near_high", "tone": "flat",
                    "text": "%d within %s%% of their 52-week high: %s%s" % (
                        lists["near_high_count"], _fmt(NEAR_HIGH_PCT, 0), names,
                        " and %d more." % (lists["near_high_count"] - 5) if lists["near_high_count"] > 5 else ".")})
    if lists["unusual_moves_count"]:
        names = ", ".join("%s %s%% (%s×)" % (_base(r["symbol"]), _signed(r["change_pct"]), _fmt(abs(r["value"]), 1))
                          for r in lists["unusual_moves"][:4])
        out.append({"kind": "unusual", "tone": "flat",
                    "text": "Moves at least %s× the stock's own typical move for the period: %s." % (
                        _fmt(UNUSUAL_SIGMAS, 0), names)})
    if lists["unusual_volume_count"]:
        names = ", ".join("%s %s×" % (_base(r["symbol"]), _fmt(r["value"], 1)) for r in lists["unusual_volume"][:4])
        out.append({"kind": "volume", "tone": "flat",
                    "text": "Volume at least %s× the 20-session average: %s." % (_fmt(UNUSUAL_RVOL, 0), names)})
    return out


def _fmt(x, nd):
    return ("%." + str(nd) + "f") % x


def _base(sym):
    s = str(sym or "")
    return s[:-3] if s.endswith(".NS") else s


def rotation(sectors, bench, long_key="1m", short_key="1w"):
    """Quadrant of each sector against the benchmark (module doc). Sectors without both windows get None."""
    br = (bench or {}).get("returns") or {}
    bl, bs = clip(br.get(long_key)), clip(br.get(short_key))
    for s in sectors:
        r = s.get("returns") or {}
        sl, ss = clip(r.get(long_key)), clip(r.get(short_key))
        if None in (sl, ss, bl, bs):
            s["rs_long_pp"] = s["rs_short_pp"] = s["quadrant"] = None
            continue
        s["rs_long_pp"] = round(sl - bl, 2)
        s["rs_short_pp"] = round(ss - bs, 2)
        if s["rs_long_pp"] >= 0:
            s["quadrant"] = "leading" if s["rs_short_pp"] >= 0 else "weakening"
        else:
            s["quadrant"] = "improving" if s["rs_short_pp"] >= 0 else "lagging"
    return sectors
