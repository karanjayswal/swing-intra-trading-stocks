"""Smart Money Concepts on a US stock's daily bars (docs/design/analysts.md §5.1). US ONLY: dollars, daily bars.

    analyze(bars, *, max_items=40) -> dict      the US analysis page's "smc" block

The engine is nsetrader.smc (the causal, bar-by-bar port of docs/research/smc-spec.md: pivots, BOS / CHoCH, order
blocks, fair value gaps, liquidity pools and sweeps, the dealing range with premium / discount and OTE). It is pure
price structure, so it runs unchanged on US bars; only the wording changes here: prices in dollars
(smc.money_format) and an evidence note that says what was and was not tested. US bars are daily only
(docs/design/us.md §1), so this is the 1D timeframe; no 60m / 15m.

Honesty: SMC is descriptive. It was checked on NSE history (no edge beyond chance) and never on US history. It
never changes a probability, the technical score or the verdict.
"""

import datetime as _dt

from nsetrader import smc as _smc
from nsetrader.us import market

__all__ = ["analyze", "EVIDENCE_NOTE_US", "BarsSeries"]

EVIDENCE_NOTE_US = ("SMC levels are descriptive. They have not been tested on US history; on NSE history they did "
                    "not improve the odds of a rise beyond chance (see docs/research/smc-spec.md). They never "
                    "change the chances above.")
CHART_BARS = 260      # = nsetrader.us.analyze.CHART_BARS: the overlay sits on the chart's bars


class BarsSeries(object):
    """nsetrader.us.prices.Bars as the series the SMC engine reads (t, o, h, l, c, v, interval, len, slice).
    Times are 12:00 UTC of each session date, so every date reads back as the same date."""

    def __init__(self, bars, lo=0, hi=None):
        hi = len(bars) if hi is None else hi
        self._bars = bars
        self.d = list(bars.d[lo:hi])
        self.t = [int(_dt.datetime(x.year, x.month, x.day, 12, tzinfo=_dt.timezone.utc).timestamp()) for x in self.d]
        self.o, self.h, self.l, self.c = (list(bars.o[lo:hi]), list(bars.h[lo:hi]), list(bars.l[lo:hi]),  # noqa: E741
                                          list(bars.c[lo:hi]))
        self.v = list(bars.v[lo:hi])
        self.interval = "1d"
        self.symbol = bars.ticker
        self.provider = bars.provider
        self.adjusted = True              # Nasdaq and CNBC bars are split-adjusted (prices.py)
        self.last_bar_complete = True     # prices.load keeps completed sessions only

    def __len__(self):
        return len(self.c)

    def date(self, i):
        return self.d[i]

    def slice(self, a, b=None):
        n = len(self.c)
        a = 0 if a is None else (a if a >= 0 else n + a)
        b = n if b is None else (b if b >= 0 else n + b)
        out = BarsSeries.__new__(BarsSeries)
        out._bars = self._bars
        for k in ("d", "t", "o", "h", "l", "c", "v"):
            setattr(out, k, getattr(self, k)[a:b])
        out.interval, out.symbol, out.provider = self.interval, self.symbol, self.provider
        out.adjusted, out.last_bar_complete = True, True
        return out

    def upto(self, i):
        return self.slice(0, i + 1)


def _usd(x):
    return market.format_usd(x)


def _us_text(t):
    if not isinstance(t, str):
        return t
    return t.replace(_smc.EVIDENCE_NOTE, EVIDENCE_NOTE_US)


def analyze(bars, *, max_items=40):
    """{"available", "reason", "timeframe": "1d", "bias", "structure", "last_event", "zones", "liquidity",
    "premium_discount", "recent_sweep", "inducement", "summary", "drawables": {"1d": [...]}, "events", "as_of",
    "bars", "notes", "evidence_note"} in dollars. Never raises for data problems."""
    base = {"available": False, "reason": None, "timeframe": "1d", "evidence_note": EVIDENCE_NOTE_US,
            "drawables": {"1d": []}, "summary": None, "notes": []}
    if bars is None or len(bars) == 0:
        base["reason"] = "no daily bars"
        return base
    try:
        with _smc.money_format(_usd):
            res = _smc.analyze_series(BarsSeries(bars), "1d")
            if not res.get("available"):
                base["reason"] = res.get("reason") or "not enough daily bars"
                base["notes"] = res.get("notes") or []
                return base
            tf = _smc._tf_block(res)
            draw = _smc.drawables(res, max_items=max_items, bars=CHART_BARS)
            summary = _smc.describe(res["state"], evidence=False)
    except Exception as exc:  # noqa: BLE001 - SMC is extra: the page stays up without it
        base["reason"] = "SMC could not be computed (%s)" % (str(exc) or type(exc).__name__)[:160]
        return base
    out = dict(tf)
    out.pop("summary", None)
    out.update({"available": True, "reason": None, "timeframe": "1d", "summary": summary + " " + EVIDENCE_NOTE_US,
                "drawables": {"1d": draw}, "events": [dict(e) for e in (res.get("events") or [])[-20:]],
                "evidence_note": EVIDENCE_NOTE_US, "structure": _us_text(res.get("structure")),
                "notes": [_us_text(n) for n in (res.get("notes") or [])]})
    return out
