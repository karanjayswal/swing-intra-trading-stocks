"""Monte Carlo first passage, buy-stop fill odds, historical analogs and trade duration
(DESIGN.md §4.7, §5 steps 5 and 7, §6.1 "duration").

Every number here is a simulation from the stock's own past bars. It is not a prediction and never a
promise: results, news and halts can do what the past never did.

first_passage(series, entry, stop, target, horizon_bars, *, n=3000, seed=None, block=5,
              lookback_bars=500, slot_aware=False, flat_by=None, start=None,
              lookback_sessions=60, carry_overnight=False) -> dict
  A long trade bought at `entry` with a stop below and a target above. Each of the n paths starts at
  the entry price and walks `horizon_bars` future bars built from the stock's own past bars, taken as
  ratios to the prior close: (open, high, low, close) / previous close.

  daily (slot_aware=False)  block bootstrap: the path is a chain of `block` consecutive past bars
      picked at random from the last `lookback_bars` bars (the last block is cut to fit), so a few
      days of momentum and volatility clustering survive. Any interval works; daily is the use.
  intraday (slot_aware=True)  same time of day: every future 5-minute slot from the start slot until
      flat_by is taken from that same slot of one of the stock's previous
      sessions (the last `lookback_sessions`, default 60, strictly before the simulated session), as
      in the pack's time machine. `block` consecutive slots come from the same past session (block=1
      is the time machine's slot-by-slot draw). A block with fewer than 10 past sessions that have all
      its slots falls back to slot-by-slot draws, widened to the neighbouring slots (+-1, +-2) when one
      slot has fewer than 10 samples. The last simulated bar is the one that ends at flat_by (the 15:10
      bar for 15:15); anything still open exits at its close. The 09:15 bar of a session is a ratio
      to the previous session's last close (the overnight gap).
      flat_by: default session_flat_by(session date) = market.flat_by(d) (DESIGN §3: 15:05 for
      session dates 2026-08-03 ... 2026-12-04, while the first closing-auction rules ran, else 15:15);
      a "HH:MM" / time may move it earlier, never later.
      start: the first simulated slot (an aware/naive-IST datetime or a datetime.time, rounded up to
      the 5-minute grid). Default: the slot after the last bar if that session is today and still
      before flat_by (market.now_ist() decides "today"), else 09:30 of the next trading session.
      horizon_bars caps the slots (None or 0 = until flat_by).
      carry_overnight=True (used only for the "typical time" estimate of duration_summary) lets the
      path run past 15:25 into later sessions, slot by slot, so a horizon longer than one session
      can be measured in trading minutes. Day trades never do this.

  Per bar, in this order (what a real order book would see):
    1. a bar that OPENS at or beyond a level exits at the open (a gap: worse than the stop, better
       than the target) and counts as that level;
    2. otherwise a bar whose low touches the stop is a STOP, even if its high also touched the
       target (the conservative call: inside one bar the order is unknown);
    3. otherwise a bar whose high touches the target is a TARGET, filled at the target.
  A path that hits neither exits at the close of its last bar.

  Each path is walked to the stop or the horizon end even after the target (the trade itself ends at
  the target), to measure how far price ran before the stop: that run-up is the MFE used by
  realistic_target_pct().

  -> {"p_target","p_stop","p_neither",                     fractions of n (4 decimals)
      "bars_to_target": {"p25","median","p75"} | None,     bars from the start among target hits
                                                           (1 = the first simulated bar/session)
      "bars_to_target_hist": [count per bar 1..horizon],   the time-to-target distribution among hits
      "p_target_by_bar": [cumulative P(target) by bar 1..horizon],
      "mfe_pct": {"p10","p25","median","p75","p90"},        max run-up above the entry, in %, before the
                                                           stop (or the horizon end), ignoring the target
      "mfe_grid": [21 values],                             MFE % quantiles at 0, 5, ... 100 %
      "close_pct": {"p5","p25","median","p75","p95","mean"}, % from entry where the trade closes
                                                           (target exit, stop exit or the time exit)
      "ev_r",                                              mean outcome in R, R = entry - stop,
                                                           before charges (gaps included)
      "r_at_target", "n", "seed",
      "mode": "daily"|"intraday", "horizon_bars", "block", "start", "end", "flat_by", "bar_minutes",
      "pool": {...}, "method": str, "inputs": {...}}       "inputs" lets duration_summary re-run it
  start/end: daily -> the first and last session dates of the horizon ("YYYY-MM-DD"; start = the
  next trading day after the last complete bar, or the last bar's own date while it is forming);
  intraday -> "YYYY-MM-DDTHH:MM:SS+05:30" of the first simulated slot and of flat_by.

  Seeds: seed=None (the default; DESIGN §4.7 first said 0) derives the seed from the symbol and the
  date of the last complete bar (seed_for), so the same data always gives the same answer. Nothing is
  time-based. An explicit int is used as given.

  Speed: each candidate block carries its own prefix max-high / min-low / close product, so a block
  that touches neither level costs one random draw and three multiplications; only the block where
  the stop or the first target touch happens is walked bar by bar. On this machine (Python 3.12) n=3000
  takes about 0.03-0.15 s per call for 126 daily bars or 70 slots (tests/test_simulate.py measures it).

p_fill(series, trigger, *, horizon_bars=None, n=3000, seed=None, block=5, lookback_bars=500,
       slot_aware=False, until=None, start=None, lookback_sessions=60) -> float
  Odds that a buy-stop at `trigger` trades (a high at or above it) within the first 2 sessions
  (swing; horizon_bars overrides) or before 14:30 (intraday, `until` overrides) starting from the
  last close. A trigger at or below the last close is 1.0 (it is already through). Intraday: from
  the slot after the last bar of a live session, or from the next session's 09:15 open (overnight
  gap included); bars before 09:30 move the price but cannot fill (no entries in the opening range).

analogs(series, setup_id, target_pct, horizon_bars, *, detector=None, history=None,
        max_events=200) -> dict
  Every past time the setup fired, walked forward with the same target % and the setup's own stop.
  history(series, setup_id) -> [(i, Setup), ...] gives the signals; or detector(series, i) ->
  [Setup, ...] (setups.detect_swing_at style, reading only bars <= i) is scanned bar by bar (see
  history_from_detector). Setups are read duck-typed: .id, .entry, .stop, .entry_type ("market" |
  "stop" | "limit", default "stop").
    swing (daily series): the period is the `horizon_bars` sessions after the signal bar. A "stop"
      entry fills only if a bar in the first 2 sessions of the period trades the trigger (at the open
      if it gaps above it); "limit" if a low reaches the limit (at the open if it gaps below it);
      "market" fills at the setup's entry (the signal close rounded up to the tick), like
      first_passage, and the next bar's gap is part of the outcome.
      Then the same bar rules as first_passage until the period's last close. On the fill bar a
      stop touch counts as the stop (conservative); a target touch counts only for a "stop" entry.
    intraday (intraday series): fills only before 14:30 of the signal's session, exits by that
      session's flat-by (session_flat_by) at the latest, horizon_bars caps the bars after the signal.
  Target = entry x (1 + target_pct/100) rounded down to the tick. One trade at a time: a signal on
  or before the exit bar of the previous filled trade is skipped, so the events never overlap and
  "n" counts each trade once (each event carries "exit_i", the bar it ended on). Signals whose
  period runs past the data are left out ("open"). The most recent max_events signals are used.
  -> {"n" (filled trades), "target_first", "stop_first", "neither", "hit_rate" (None when n == 0),
      "bars_to_target_median" (bars from the period start, None without hits),
      "bars_to_target": {"p25","median","p75"} | None, "dates": [signal dates of the filled trades],
      "signals", "filled", "not_filled", "open", "p_fill", "ev_r", "events": [...]}

realistic_target_pct(sim, odds=0.5) -> float
  The move (in %, rounded down to 0.1) that about `odds` of the simulated paths reach before the
  stop within the horizon: the (1 - odds) quantile of the MFE distribution.

duration_summary(sim, *, p_hit=None, analog=None, series=None, long_sim=None, start=None) -> dict
  The §6.1 "duration" dict: {"median","p25","p75","unit": "sessions"|"minutes","label","eta",
  "eta_label","likely_within_period"} plus "basis", "p_within_period", "note".
  Swing: sessions to the target among the hits (blended with the analog median, weight
  min(n/30, 0.5)); eta = market.add_trading_days(first session, median - 1), so a hit in the first
  session is due that day; NSE holidays and weekends are skipped; eta_label "by Fri 27 Nov".
  Intraday: minutes (bars x 5) from the first simulated slot; eta "HH:MM", never after flat_by;
  eta_label "by about 11:40 IST".
  When p_hit (default the simulation's p_target) is below 0.2 the period is called unlikely and the
  typical time comes from a 3x longer simulation (long_sim, or re-run here when `series` is given;
  intraday then carries over into later sessions), and the label says so. That typical time and its
  ETA are given only when the longer simulation reaches the target on at least 20% of its paths
  (LONG_MIN_P); with fewer hits they would just echo the longer horizon's end, so median, eta and
  eta_label are None and the label says the target is not reached in most paths even then.

Intraday short sales (side="short", added 2026-12-01; docs/design/shorts-zones.md)
  first_passage(..., side="short"), p_fill(..., side="short") and analogs(..., side="short") read the same
  past bars in the falling direction: the target is BELOW the entry, the stop ABOVE it.
  first_passage / p_fill walk the reciprocal mirror of the series (mirror_series: o' = K^2/o, h' = K^2/l,
  l' = K^2/h, c' = K^2/c, so every ratio to the prior close is inverted and a fall becomes a rise of the same
  log size), with the mirrored levels E^2/stop and E^2/target; the exits are mapped back. So the same rules
  hold mirrored: a bar that OPENS at or beyond a level exits at the open; a bar that touches both the stop
  (its high) and the target (its low) counts as the STOP (conservative); the intraday horizon still ends at
  the session's flat-by; same slots, same blocks, same seeds as the long side. A short on a series gives
  exactly the odds of the long on its mirror (tests/test_shorts.py). For a short: ev_r and r_at_target are in
  R = stop - entry; mfe_pct / mfe_grid are the FALL below the entry in % before the stop (positive = in the
  trade's favour; realistic_target_pct reads them as the realistic fall); close_pct stays the price change
  from the entry (negative = a gain for the short); the result carries "side". p_fill gives the odds that a
  SELL-stop at `trigger` trades (a low at or below it; 1.0 when it is at or above the last close).
  analogs(side="short"): a sell-stop fills when a low reaches the trigger (at the open if it gaps below it),
  a sell limit when a high reaches it, a market entry at the setup's entry; target = entry x (1 - pct/100)
  rounded UP to the tick (closer to the entry); a fill bar's high at the stop is the stop.
"""

import datetime
import hashlib
import math
import random
from datetime import date, time, timedelta

from nsetrader import market

__all__ = ["first_passage", "p_fill", "analogs", "history_from_detector", "realistic_target_pct",
           "duration_summary", "seed_for", "format_minutes", "SimulationError", "mirror_series", "SIDES",
           "UNLIKELY_P", "LONG_FACTOR", "LONG_MIN_P", "FILL_SESSIONS"]

DEFAULT_N = 3000
MIN_POOL = 10            # fewest past samples a block / slot draw may use before falling back
MIN_DAILY_BARS = 30      # fewest ratio bars for a daily simulation
MIN_SESSIONS = 20        # fewest past sessions for a slot-aware simulation (the time machine's rule)
LOOKBACK_SESSIONS = 60
UNLIKELY_P = 0.2         # below this the period is "unlikely" (DESIGN §5 step 7)
LONG_FACTOR = 3          # the "typical time" re-run uses a 3x longer horizon
LONG_MIN_P = 0.2         # ... and gives a typical time / ETA only when it hits on this share of paths
FILL_SESSIONS = 2        # a swing buy-stop must trade within this many sessions
HISTORY_WEIGHT_N = 30    # analog weight = min(n / 30, 0.5)
MAX_HISTORY_WEIGHT = 0.5

SIDES = ("long", "short")

_IST_OFF = 19800
_OPEN_MIN = market.OPEN.hour * 60 + market.OPEN.minute
_CLOSE_MIN = market.CLOSE.hour * 60 + market.CLOSE.minute
_EPS = 1e-9
_MFE_GRID_Q = [k / 20.0 for k in range(21)]
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class SimulationError(ValueError):
    """Not enough usable history, or levels that make no sense for a long trade."""


# ------------------------------------------------------------------ small helpers

def seed_for(symbol, as_of, salt=""):
    """A stable 48-bit seed from the symbol and a date (no time-based randomness)."""
    if isinstance(as_of, datetime.datetime):
        as_of = market.as_ist(as_of).date()
    key = "%s|%s|%s" % (str(symbol).strip().upper(), str(as_of)[:10], salt)
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:12], 16)


def _q(sorted_vals, q):
    """Nearest-rank quantile on a sorted list (the time machine's pct())."""
    n = len(sorted_vals)
    return sorted_vals[min(n - 1, max(0, int(q * n)))]


def _q_interp(sorted_vals, q):
    """Linearly interpolated quantile on a sorted list."""
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _clock(epoch):
    """(IST day number, IST minute of day) for an epoch second, without building datetimes."""
    x = int(epoch) + _IST_OFF
    return x // 86400, (x % 86400) // 60


def _day_date(day):
    return date(1970, 1, 1) + timedelta(days=int(day))


def _date_day(d):
    return (d - date(1970, 1, 1)).days


def _hhmm(minute):
    return "%02d:%02d" % (minute // 60, minute % 60)


def _as_time(x):
    if x is None:
        return None
    if isinstance(x, time):
        return x
    if isinstance(x, str):
        hh, mm = x.strip()[:5].split(":")
        return time(int(hh), int(mm))
    raise TypeError("expected a datetime.time or 'HH:MM', got %r" % (x,))


_CAS_FROM = date(2026, 8, 3)
_CAS_UNTIL = date(2026, 12, 7)
_CAS_FLAT_BY = time(15, 5)


def session_flat_by(d):
    """The effective flat-by for session date d: market.flat_by(d) (DESIGN §3, §4.2) when market.py
    has it, else the same rule here: 15:05 for 2026-08-03 <= d < 2026-12-07 (F&O stocks stopped
    continuous trading at 15:15 and brokers squared off from 15:05), 15:15 otherwise."""
    fn = getattr(market, "flat_by", None)
    if callable(fn):
        try:
            got = fn(d)
            if isinstance(got, time):
                return got
        except Exception:  # noqa: BLE001 (fall back to the documented rule)
            pass
    d = market._as_date(d)
    return _CAS_FLAT_BY if _CAS_FROM <= d < _CAS_UNTIL else market.FLAT_BY


def _flat_by_minute(flat_by, d):
    """Minutes after midnight of the flat-by for session d: the requested one, never later than
    session_flat_by(d) (configurable earlier, never later)."""
    cap_t = session_flat_by(d)
    fb = _as_time(flat_by) or cap_t
    return min(fb.hour * 60 + fb.minute, cap_t.hour * 60 + cap_t.minute)


def format_minutes(m):
    """75 -> "1h 15m", 45 -> "45m", 120 -> "2h"."""
    m = int(round(m))
    h, mm = divmod(m, 60)
    if h and mm:
        return "%dh %dm" % (h, mm)
    if h:
        return "%dh" % h
    return "%dm" % mm


def _day_label(d):
    return "%s %d %s" % (_WEEKDAYS[d.weekday()], d.day, _MONTHS[d.month - 1])


def _check_levels(entry, stop, target):
    entry, stop, target = float(entry), float(stop), float(target)
    if not (entry > 0 and stop > 0 and target > 0):
        raise SimulationError("entry, stop and target must be positive prices")
    if stop >= entry:
        raise SimulationError("the stop (%.2f) must be below the entry (%.2f) for a long trade" % (stop, entry))
    if target <= entry:
        raise SimulationError("the target (%.2f) must be above the entry (%.2f)" % (target, entry))
    return entry, stop, target


def _side(side):
    sd = str(side or "long").strip().lower()
    if sd not in SIDES:
        raise SimulationError("side must be long or short, not %r" % (side,))
    return sd


def _check_short_levels(entry, stop, target):
    entry, stop, target = float(entry), float(stop), float(target)
    if not (entry > 0 and stop > 0 and target > 0):
        raise SimulationError("entry, stop and target must be positive prices")
    if stop <= entry:
        raise SimulationError("the stop (%.2f) must be above the entry (%.2f) for a short sale" % (stop, entry))
    if target >= entry:
        raise SimulationError("the target (%.2f) must be below the entry (%.2f) for a short sale" % (target, entry))
    return entry, stop, target


def mirror_series(series, k=None):
    """The reciprocal mirror of a Series (a data.Series of the same symbol, interval, times and volumes): open'
    = k^2/open, high' = k^2/low, low' = k^2/high, close' = k^2/close, k = the last close by default. Every bar's
    ratios to the prior close are inverted, so a short on `series` is a long on the mirror (levels mirrored the
    same way). A non-positive price stays 0 (the bar is then skipped, as in the original)."""
    from nsetrader import data as _data
    if not len(series):
        return series
    if k is None:
        k = next((x for x in reversed(series.c) if x and x > 0), 1.0)
    k2 = float(k) * float(k)

    def inv(x):
        return k2 / x if (x is not None and x > 0) else 0.0
    return _data.Series(series.symbol, series.interval, getattr(series, "provider", "mirror"), list(series.t),
                        [inv(x) for x in series.o], [inv(x) for x in series.l], [inv(x) for x in series.h],
                        [inv(x) for x in series.c], list(series.v), adjusted=getattr(series, "adjusted", False),
                        fetched_at=getattr(series, "fetched_at", 0),
                        last_bar_complete=getattr(series, "last_bar_complete", True),
                        notes=list(getattr(series, "notes", []) or []))


def _last_complete(series):
    last = len(series) - 1
    if last >= 0 and not getattr(series, "last_bar_complete", True):
        last -= 1
    return last


def _ratio(pc, o, h, l, c):  # noqa: E741
    """(o, h, l, c) / prior close with a sane high/low, or None for a bad bar."""
    if not (pc and pc > 0 and o > 0 and h > 0 and l > 0 and c > 0):
        return None
    hh = max(h, o, c)
    ll = min(l, o, c)
    return (o / pc, hh / pc, ll / pc, c / pc)


# ------------------------------------------------------------------ path building blocks

def _candidate(bars):
    """A run of consecutive ratio bars -> arrays relative to the price before the run:
    (opens, highs, lows, closes, prefix max high, prefix min low)."""
    cum = 1.0
    mx = 0.0
    mn = float("inf")
    ro, rh, rl, rc, pmax, pmin = [], [], [], [], [], []
    for o, h, l, c in bars:  # noqa: E741
        ro.append(cum * o)
        hv = cum * h
        lv = cum * l
        rh.append(hv)
        rl.append(lv)
        cum *= c
        rc.append(cum)
        if hv > mx:
            mx = hv
        if lv < mn:
            mn = lv
        pmax.append(mx)
        pmin.append(mn)
    return (ro, rh, rl, rc, pmax, pmin)


def _segment(cands, r):
    """Candidates (from _candidate) used for the next r bars of a path."""
    r1 = r - 1
    return ([(c[0], c[1], c[2]) for c in cands],
            [c[5][r1] for c in cands],   # min low over the r bars
            [c[4][r1] for c in cands],   # max high over the r bars
            [c[3][r1] for c in cands],   # close after the r bars
            len(cands), r)


def _daily_pool(series, lookback_bars):
    last = _last_complete(series)
    first = max(1, last - int(lookback_bars) + 1)
    bars = []
    for i in range(first, last + 1):
        r = _ratio(series.c[i - 1], series.o[i], series.h[i], series.l[i], series.c[i])
        if r is not None:
            bars.append(r)
    return bars, last


def _daily_segments(bars, horizon, block):
    b = max(1, min(int(block), len(bars)))
    cands = [_candidate(bars[s:s + b]) for s in range(len(bars) - b + 1)]
    full, rem = divmod(int(horizon), b)
    segs = []
    if full:
        seg = _segment(cands, b)
        segs.extend([seg] * full)
    if rem:
        segs.append(_segment(cands, rem))
    return segs, b, len(cands)


class _Intraday:
    """Bars of an intraday series grouped by IST session day and slot, as ratios to the prior close."""

    def __init__(self, series):
        step = series.interval_seconds // 60
        if step <= 0 or series.interval == "1d":
            raise SimulationError("slot_aware needs intraday bars (5m), not %s" % series.interval)
        self.step = step
        self.n_slots = (_CLOSE_MIN - _OPEN_MIN) // step
        self.ratios = {}           # day -> {slot: (o, h, l, c)}
        self.days = []
        self.last_index = _last_complete(series)
        prev_day = None
        prev_close = None
        t, o, h, l, c = series.t, series.o, series.h, series.l, series.c  # noqa: E741
        for i in range(self.last_index + 1):
            day, minute = _clock(t[i])
            slot = (minute - _OPEN_MIN) // step
            if slot < 0 or slot >= self.n_slots:
                continue
            if day != prev_day:
                pc = prev_close if slot == 0 else None
                prev_day = day
                self.days.append(day)
                self.ratios[day] = {}
            else:
                pc = prev_close
            r = _ratio(pc, o[i], h[i], l[i], c[i])
            if r is not None:
                self.ratios[day][slot] = r
            prev_close = c[i]
        if self.last_index >= 0:
            self.last_day, m = _clock(t[self.last_index])
            self.last_slot = (m - _OPEN_MIN) // step
            self.last_close = c[self.last_index]
        else:
            self.last_day = self.last_slot = self.last_close = None
        self.forming = len(series) - 1 > self.last_index

    def slot_of(self, tm):
        m = tm.hour * 60 + tm.minute
        return max(0, -(-(m - _OPEN_MIN) // self.step))      # round up to the grid

    def pool_days(self, sim_day, lookback_sessions):
        days = [d for d in self.days if d < sim_day]
        return days[-int(lookback_sessions):]

    def segments(self, sequence, block, pool_days):
        """sequence = [(day_offset, slot), ...] in path order -> segments (block runs from one past
        session where enough sessions have every slot, else slot-by-slot with widening)."""
        segs = []
        i = 0
        b = max(1, int(block))
        n = len(sequence)
        min_pool = min(MIN_POOL, max(1, len(pool_days)))
        while i < n:
            j = i + 1
            while j < n and j - i < b and sequence[j][0] == sequence[i][0] and sequence[j][1] == sequence[j - 1][1] + 1:
                j += 1
            slots = [s for _, s in sequence[i:j]]
            cands = []
            for d in pool_days:
                rd = self.ratios[d]
                run = [rd.get(s) for s in slots]
                if all(x is not None for x in run):
                    cands.append(_candidate(run))
            if len(cands) >= min_pool:
                segs.append(_segment(cands, len(slots)))
            else:
                for s in slots:
                    segs.append(_segment(self._single(s, pool_days, min_pool), 1))
            i = j
        return segs

    def _single(self, s, pool_days, min_pool):
        cands = []
        for w in (0, 1, 2):
            for s2 in ((s,) if w == 0 else (s - w, s + w)):
                if s2 < 0 or s2 >= self.n_slots:
                    continue
                for d in pool_days:
                    r = self.ratios[d].get(s2)
                    if r is not None:
                        cands.append(_candidate([r]))
            if len(cands) >= min_pool:
                break
        if not cands:
            raise SimulationError("no past bars at %s in the last %d sessions"
                                  % (_hhmm(_OPEN_MIN + s * self.step), len(pool_days)))
        return cands

    def end_slot(self, end_minute):
        return (end_minute - _OPEN_MIN) // self.step

    def default_start(self, end_slot_for, earliest_slot):
        """(sim_day, start_slot, live) for the automatic start; end_slot_for(date) -> the first slot
        that is not simulated (flat-by, or 14:30 for fills)."""
        now = market.now_ist()
        last_date = _day_date(self.last_day)
        if now.date() == last_date and market.is_trading_day(last_date):
            nxt = self.last_slot if self.forming else self.last_slot + 1
            nxt = max(nxt, earliest_slot)
            if nxt < end_slot_for(last_date):
                return self.last_day, nxt, True
        return _date_day(market.next_trading_day(last_date)), earliest_slot, False


def _intraday_start(ix, start, end_slot_for, earliest):
    """(sim_day, start_slot) from start = None | datetime | time | date | "YYYY-MM-DD[ HH:MM]"."""
    if start is None:
        sim_day, s0, _live = ix.default_start(end_slot_for, earliest)
        return sim_day, s0
    if isinstance(start, datetime.datetime):
        st = market.as_ist(start)
        return _date_day(st.date()), ix.slot_of(st.time())
    if isinstance(start, time):
        auto_day, _s, _l = ix.default_start(end_slot_for, earliest)
        return auto_day, ix.slot_of(start)
    if isinstance(start, date):
        return _date_day(start), earliest
    text = str(start).strip()
    if len(text) <= 10:
        return _date_day(date.fromisoformat(text)), earliest
    st = market.parse_now(text)
    return _date_day(st.date()), ix.slot_of(st.time())


def _sequence(start_slot, count, n_slots, flat_slot, carry_overnight):
    """[(day_offset, slot), ...] for `count` bars from start_slot."""
    seq = []
    day, s = 0, start_slot
    end = n_slots if carry_overnight else flat_slot
    while len(seq) < count:
        if s >= end:
            if not carry_overnight:
                break
            day += 1
            s = 0
        seq.append((day, s))
        s += 1
    return seq


# ------------------------------------------------------------------ the kernel

def _walk(segs, entry, stop, target, n, seed, horizon):
    """n paths through `segs`. Returns counts, hit-bar histogram, exits and MFEs."""
    rng = random.Random()
    reseed, rand = rng.seed, rng.random
    base = int(seed) << 20
    stop_hi = stop * (1.0 + _EPS)     # a low at the stop touches it
    tgt_lo = target * (1.0 - _EPS)    # a high at the target touches it
    hist = [0] * (horizon + 1)
    exits = [0.0] * n
    mfes = [0.0] * n
    n_t = n_s = 0
    for path in range(n):
        reseed(base + path)         # one stream per path: a longer horizon extends the same paths
        p = entry
        mfe = entry
        k = 0
        hit = 0
        t_exit = 0.0
        stopped = False
        s_exit = 0.0
        for cands, mins, maxs, closes, nc, r in segs:
            j = int(rand() * nc)
            if p * mins[j] > stop_hi:
                hi = p * maxs[j]
                if hi > mfe:
                    if not hit and hi >= tgt_lo:
                        ro, rh, _rl = cands[j]
                        for m in range(r):
                            if p * rh[m] >= tgt_lo:
                                hit = k + m + 1
                                o = p * ro[m]
                                t_exit = o if o > target else target
                                break
                    mfe = hi
                p *= closes[j]
                k += r
                continue
            ro, rh, rl = cands[j]
            for m in range(r):
                o = p * ro[m]
                if p * rl[m] <= stop_hi:
                    # the stop bar: only its open (the first print) can still count as a run-up
                    if o > mfe:
                        mfe = o
                        if not hit and o >= tgt_lo:
                            hit = k + m + 1
                            t_exit = o
                    stopped = True
                    s_exit = o if o < stop else stop
                    k += m + 1
                    break
                hv = p * rh[m]
                if hv > mfe:
                    if not hit and hv >= tgt_lo:
                        hit = k + m + 1
                        t_exit = o if o > target else target
                    mfe = hv
            if stopped:
                break
            p *= closes[j]          # not reached: a stop touch is inside this block by construction
            k += r
        if hit:
            n_t += 1
            hist[hit] += 1
            exits[path] = t_exit
        elif stopped:
            n_s += 1
            exits[path] = s_exit
        else:
            exits[path] = p
        mfes[path] = mfe
    return n_t, n_s, hist, exits, mfes


def _fill_walk(pre, win, price, trigger, n, seed):
    rng = random.Random()
    reseed, rand = rng.seed, rng.random
    base = int(seed) << 20
    trig = trigger * (1.0 - _EPS)
    filled = 0
    for path in range(n):
        reseed(base + path)
        p = price
        for _c, _mn, _mx, closes, nc, _r in pre:
            p *= closes[int(rand() * nc)]
        for _c, _mn, maxs, closes, nc, _r in win:
            j = int(rand() * nc)
            if p * maxs[j] >= trig:
                filled += 1
                break
            p *= closes[j]
    return filled


# ------------------------------------------------------------------ first passage

def _plan(series, horizon_bars, *, block, lookback_bars, slot_aware, flat_by, start,
          lookback_sessions, carry_overnight):
    """Segments plus the descriptive fields for a simulation."""
    if not len(series):
        raise SimulationError("no bars for %s" % getattr(series, "symbol", "?"))
    if not slot_aware:
        horizon = int(horizon_bars or 0)
        if horizon < 1:
            raise SimulationError("horizon_bars must be at least 1")
        bars, last = _daily_pool(series, lookback_bars)
        if len(bars) < MIN_DAILY_BARS:
            raise SimulationError("%s has only %d usable bars; at least %d are needed"
                                  % (series.symbol, len(bars), MIN_DAILY_BARS))
        segs, b, ncand = _daily_segments(bars, horizon, block)
        last_date = series.date(last) if last >= 0 else None
        if start is not None:
            first = market.add_trading_days(market._as_date(start), 0)
        elif len(series) - 1 > last:
            first = series.date(len(series) - 1)      # today's bar is still forming
        else:
            first = market.next_trading_day(last_date)
        unit = "session" if series.interval == "1d" else "bar"
        end = market.add_trading_days(first, horizon - 1) if series.interval == "1d" else None
        return {
            "segs": segs, "horizon": horizon, "mode": "daily", "block": b, "as_of": last_date,
            "start": first.isoformat(), "end": end.isoformat() if end else None, "flat_by": None,
            "bar_minutes": None,
            "pool": {"bars": len(bars), "blocks": ncand, "from": series.date(max(1, last - len(bars) + 1)).isoformat(),
                     "to": last_date.isoformat()},
            "method": "%s simulated paths of %d %ss, built from blocks of %d consecutive bars of %s's last %d bars"
                      % ("{:,}", horizon, unit, b, series.symbol, len(bars)),
        }
    ix = _Intraday(series)
    if ix.last_day is None:
        raise SimulationError("no complete bars for %s" % series.symbol)
    earliest = ix.slot_of(market.ENTRY_START)
    sim_day, s0 = _intraday_start(ix, start, lambda d: ix.end_slot(_flat_by_minute(flat_by, d)), earliest)
    fmin = _flat_by_minute(flat_by, _day_date(sim_day))
    flat_slot = ix.end_slot(fmin)
    room = flat_slot - s0
    if carry_overnight:
        horizon = int(horizon_bars or room)
    else:
        horizon = room if not horizon_bars else min(int(horizon_bars), room)
    if horizon < 1:
        raise SimulationError("no 5-minute bars left between %s and the %s flat-by"
                              % (_hhmm(_OPEN_MIN + s0 * ix.step), _hhmm(fmin)))
    pool_days = ix.pool_days(sim_day, lookback_sessions)
    if len(pool_days) < MIN_SESSIONS:
        raise SimulationError("%s has only %d past sessions of %s bars; at least %d are needed"
                              % (series.symbol, len(pool_days), series.interval, MIN_SESSIONS))
    n_slots = ix.n_slots
    if carry_overnight:
        # a session ends at the last slot the pool has: for a closing-auction (F&O) stock before
        # 2026-12-07 the data layer drops the 15:15-15:25 bars, so carrying over runs 09:15 ... 15:10
        present = [max(ix.ratios[d]) for d in pool_days if ix.ratios.get(d)]
        if present:
            n_slots = min(n_slots, max(present) + 1)
    seq = _sequence(s0, horizon, n_slots, flat_slot, carry_overnight)
    segs = ix.segments(seq, block, pool_days)
    sim_date = _day_date(sim_day)
    start_dt = datetime.datetime.combine(sim_date, time(0, 0), market.IST) + timedelta(minutes=_OPEN_MIN + s0 * ix.step)
    end_dt = datetime.datetime.combine(sim_date, time(fmin // 60, fmin % 60), market.IST)
    return {
        "segs": segs, "horizon": len(seq), "mode": "intraday", "block": max(1, int(block)),
        "as_of": _day_date(ix.last_day), "start": start_dt.isoformat(), "end": end_dt.isoformat(),
        "flat_by": _hhmm(fmin), "bar_minutes": ix.step, "session_date": sim_date.isoformat(),
        "start_slot": s0, "carry_overnight": bool(carry_overnight),
        "pool": {"sessions": len(pool_days), "from": _day_date(pool_days[0]).isoformat(),
                 "to": _day_date(pool_days[-1]).isoformat(), "segments": len(segs)},
        "method": "%s simulated paths of the %d five-minute slots from %s to %s, each slot taken from the same "
                  "time of day in %s's last %d sessions"
                  % ("{:,}", len(seq), _hhmm(_OPEN_MIN + s0 * ix.step), _hhmm(fmin) if not carry_overnight else
                     "later sessions", series.symbol, len(pool_days)),
    }


def first_passage(series, entry, stop, target, horizon_bars, *, n=DEFAULT_N, seed=None, block=5,
                  lookback_bars=500, slot_aware=False, flat_by=None, start=None,
                  lookback_sessions=LOOKBACK_SESSIONS, carry_overnight=False, side="long"):
    """Odds of target first / stop first / neither within the horizon; see the module docstring.
    side="short": a short sale (stop above, target below), walked on the mirrored series."""
    side = _side(side)
    if side == "short":
        entry, stop, target = _check_short_levels(entry, stop, target)
        walk_series = mirror_series(series, entry)
        w_stop, w_target = entry * entry / stop, entry * entry / target
    else:
        entry, stop, target = _check_levels(entry, stop, target)
        walk_series, w_stop, w_target = series, stop, target
    n = int(n)
    if n < 1:
        raise SimulationError("n must be at least 1")
    plan = _plan(walk_series, horizon_bars, block=block, lookback_bars=lookback_bars, slot_aware=slot_aware,
                 flat_by=flat_by, start=start, lookback_sessions=lookback_sessions,
                 carry_overnight=carry_overnight)
    if seed is None:
        seed = seed_for(series.symbol, plan["as_of"])
    seed = int(seed)
    horizon = plan["horizon"]
    n_t, n_s, hist, exits, mfes = _walk(plan["segs"], entry, w_stop, w_target, n, seed, horizon)
    if side == "short":
        e2 = entry * entry
        exits = [e2 / x if x > 0 else x for x in exits]
        mfes = [e2 / x if x > 0 else x for x in mfes]            # the lowest price before the stop
        risk = stop - entry
        r_vals = [(entry - x) / risk for x in exits]
        mfe_pct = sorted((1.0 - x / entry) * 100.0 for x in mfes)
    else:
        risk = entry - stop
        r_vals = [(x - entry) / risk for x in exits]
        mfe_pct = sorted((x / entry - 1.0) * 100.0 for x in mfes)
    close_pct = sorted((x / entry - 1.0) * 100.0 for x in exits)
    bars_to = None
    if n_t:
        hits = []
        for k in range(1, horizon + 1):
            if hist[k]:
                hits.extend([k] * hist[k])
        bars_to = {"p25": _q(hits, 0.25), "median": _q(hits, 0.5), "p75": _q(hits, 0.75)}
    cum, by_bar = 0, []
    for k in range(1, horizon + 1):
        cum += hist[k]
        by_bar.append(round(cum / n, 4))
    out = {
        "p_target": round(n_t / n, 4),
        "p_stop": round(n_s / n, 4),
        "p_neither": round((n - n_t - n_s) / n, 4),
        "bars_to_target": bars_to,
        "bars_to_target_hist": hist[1:],
        "p_target_by_bar": by_bar,
        "mfe_pct": {"p10": round(_q(mfe_pct, 0.10), 3), "p25": round(_q(mfe_pct, 0.25), 3),
                    "median": round(_q(mfe_pct, 0.5), 3), "p75": round(_q(mfe_pct, 0.75), 3),
                    "p90": round(_q(mfe_pct, 0.90), 3)},
        "mfe_grid": [round(_q_interp(mfe_pct, q), 3) for q in _MFE_GRID_Q],
        "close_pct": {"p5": round(_q(close_pct, 0.05), 3), "p25": round(_q(close_pct, 0.25), 3),
                      "median": round(_q(close_pct, 0.5), 3), "p75": round(_q(close_pct, 0.75), 3),
                      "p95": round(_q(close_pct, 0.95), 3),
                      "mean": round(sum(close_pct) / n, 3)},
        "ev_r": round(sum(r_vals) / n, 4),
        "r_at_target": round(abs(target - entry) / risk, 4),
        "n": n,
        "seed": seed,
        "mode": plan["mode"],
        "horizon_bars": horizon,
        "block": plan["block"],
        "start": plan["start"],
        "end": plan["end"],
        "flat_by": plan["flat_by"],
        "bar_minutes": plan["bar_minutes"],
        "pool": plan["pool"],
        "method": plan["method"].replace("{:,}", "{:,}".format(n)) + (
            " (a short sale: the same bars read in the falling direction)" if side == "short" else ""),
        "side": side,
        "inputs": {"symbol": series.symbol, "entry": entry, "stop": stop, "target": target,
                   "horizon_bars": horizon, "n": n, "seed": seed, "block": block,
                   "lookback_bars": lookback_bars, "slot_aware": bool(slot_aware),
                   "flat_by": plan["flat_by"], "start": plan["start"],
                   "lookback_sessions": lookback_sessions, "carry_overnight": bool(carry_overnight),
                   "side": side},
    }
    if plan["mode"] == "intraday":
        out["session_date"] = plan["session_date"]
    return out


# ------------------------------------------------------------------ buy-stop fill odds

def p_fill(series, trigger, *, horizon_bars=None, n=DEFAULT_N, seed=None, block=5, lookback_bars=500,
           slot_aware=False, until=None, start=None, lookback_sessions=LOOKBACK_SESSIONS, side="long"):
    """Probability that a buy-stop at `trigger` trades in time; see the module docstring. side="short": a
    SELL-stop below the price (a low at or below the trigger), read on the mirrored series."""
    trigger = float(trigger)
    if not len(series):
        raise SimulationError("no bars for %s" % getattr(series, "symbol", "?"))
    if _side(side) == "short":
        if trigger <= 0:
            raise SimulationError("the trigger must be a positive price")
        last = _last_complete(series)
        if last < 0:
            raise SimulationError("no complete bars for %s" % series.symbol)
        k = series.c[last]
        if trigger >= k:
            return 1.0
        return p_fill(mirror_series(series, k), k * k / trigger, horizon_bars=horizon_bars, n=n, seed=seed,
                      block=block, lookback_bars=lookback_bars, slot_aware=slot_aware, until=until, start=start,
                      lookback_sessions=lookback_sessions)
    last = _last_complete(series)
    if last < 0:
        raise SimulationError("no complete bars for %s" % series.symbol)
    price = series.c[last]
    if trigger <= price:
        return 1.0
    if not slot_aware:
        horizon = int(horizon_bars or FILL_SESSIONS)
        bars, last = _daily_pool(series, lookback_bars)
        if len(bars) < MIN_DAILY_BARS:
            raise SimulationError("%s has only %d usable bars; at least %d are needed"
                                  % (series.symbol, len(bars), MIN_DAILY_BARS))
        segs, _b, _nc = _daily_segments(bars, horizon, block)
        as_of = series.date(last)
        pre, win = [], segs
    else:
        ix = _Intraday(series)
        earliest = ix.slot_of(market.ENTRY_START)

        def end_for(d):
            return ix.end_slot(_flat_by_minute(until or market.ENTRY_END, d))
        if start is not None:
            sim_day, s0 = _intraday_start(ix, start, end_for, earliest)
            if sim_day != ix.last_day and s0 <= earliest:
                s0 = 0                                  # a new session: walk from its 09:15 open
        else:
            sim_day, s0, live = ix.default_start(end_for, 0)
            if not live:
                s0 = 0                                  # from the next session's 09:15 open
        end_slot = end_for(_day_date(sim_day))
        if s0 >= end_slot:
            return 0.0
        pool_days = ix.pool_days(sim_day, lookback_sessions)
        if len(pool_days) < MIN_SESSIONS:
            raise SimulationError("%s has only %d past sessions of %s bars; at least %d are needed"
                                  % (series.symbol, len(pool_days), series.interval, MIN_SESSIONS))
        pre_slots = [(0, s) for s in range(s0, min(earliest, end_slot))]
        win_slots = [(0, s) for s in range(max(s0, earliest), end_slot)]
        pre = ix.segments(pre_slots, block, pool_days) if pre_slots else []
        win = ix.segments(win_slots, block, pool_days) if win_slots else []
        as_of = _day_date(ix.last_day)
    if not win:
        return 0.0
    if seed is None:
        seed = seed_for(series.symbol, as_of, "fill")
    filled = _fill_walk(pre, win, price, trigger, int(n), int(seed))
    return round(filled / int(n), 4)


# ------------------------------------------------------------------ historical analogs

def history_from_detector(detector, start=None, stop=None):
    """detector(series, i) -> [Setup, ...] becomes history(series, setup_id) -> [(i, Setup), ...].
    Scans bars start (default 50) to the last complete bar - 1. The detector must read bars <= i only."""
    def history(series, setup_id):
        out = []
        last = _last_complete(series)
        lo = 50 if start is None else int(start)
        hi = last if stop is None else min(int(stop), last)
        for i in range(max(0, lo), hi):
            found = detector(series, i)
            if found is None:
                continue
            if not isinstance(found, (list, tuple)):
                found = [found]
            for s in found:
                if getattr(s, "id", None) == setup_id:
                    out.append((i, s))
                    break
        return out
    return history


def _bar_outcome(o, h, l, stop, target):  # noqa: E741
    """Same rules as the simulation for one real bar after the fill: (outcome, exit) or None."""
    if o <= stop:
        return "stop", o
    if o >= target:
        return "target", o
    if l <= stop:
        return "stop", stop
    if h >= target:
        return "target", target
    return None


def _bar_outcome_short(o, h, l, stop, target):  # noqa: E741
    """The mirror of _bar_outcome for a short (stop above, target below)."""
    if o >= stop:
        return "stop", o
    if o <= target:
        return "target", o
    if h >= stop:
        return "stop", stop
    if l <= target:
        return "target", target
    return None


def analogs(series, setup_id, target_pct, horizon_bars, *, detector=None, history=None, max_events=200,
            side="long"):
    """Past signals of the setup walked forward; see the module docstring (side="short": a short sale)."""
    short = _side(side) == "short"
    if history is None:
        if detector is None:
            raise ValueError("analogs needs a detector(series, i) or a history(series, setup_id) callable")
        history = history_from_detector(detector)
    target_pct = float(target_pct)
    if target_pct <= 0:
        raise ValueError("target_pct must be positive")
    intraday = series.interval != "1d"
    horizon = int(horizon_bars or 0)
    if not intraday and horizon < 1:
        raise ValueError("horizon_bars must be at least 1 for a swing period")
    last = _last_complete(series)
    t, o, h, l, c = series.t, series.o, series.h, series.l, series.c  # noqa: E741
    signals = sorted(((int(i), s) for i, s in history(series, setup_id) if 0 <= int(i) < last),
                     key=lambda x: x[0])
    signals = signals[-int(max_events):] if max_events else signals
    step = series.interval_seconds // 60 if intraday else None
    entry_end = market.ENTRY_END.hour * 60 + market.ENTRY_END.minute
    flat_cache = {}

    def fmin_for(day):
        if day not in flat_cache:
            flat_cache[day] = _flat_by_minute(None, _day_date(day))
        return flat_cache[day]
    if intraday:
        day_of = [_clock(x)[0] for x in t[:last + 1]]
        min_of = [_clock(x)[1] for x in t[:last + 1]]
        last_day_complete = min_of[last] + step >= fmin_for(day_of[last]) if last >= 0 else False
    events = []
    counts = {"target": 0, "stop": 0, "neither": 0}
    not_filled = open_ = 0
    busy_until = -1
    for i, s in signals:
        if i <= busy_until:
            continue
        entry = float(getattr(s, "entry"))
        stop = float(getattr(s, "stop"))
        etype = getattr(s, "entry_type", None) or "stop"
        if short:
            if not (0 < entry < stop):
                continue
            target = market.round_to_tick(entry * (1.0 - target_pct / 100.0), "up")
            if not 0 < target < entry:
                continue
        else:
            if not (entry > 0 and 0 < stop < entry):
                continue
            target = market.round_to_tick(entry * (1.0 + target_pct / 100.0), "down")
            if target <= entry:
                continue
        # the bars of the period and the fill window
        if intraday:
            d = day_of[i]
            if d == day_of[last] and not last_day_complete:
                open_ += 1
                continue
            period = []
            j = i + 1
            fmin = fmin_for(d)
            while j <= last and day_of[j] == d and min_of[j] < fmin:
                period.append(j)
                j += 1
            if horizon:
                period = period[:horizon]
            fill_bars = [j for j in period if min_of[j] < entry_end]
            if not period:
                continue
        else:
            if i + horizon > last:
                open_ += 1
                continue
            period = list(range(i + 1, i + horizon + 1))
            fill_bars = period[:FILL_SESSIONS]
        # entry
        f = None
        fill = None
        if etype == "market":
            f, fill = i, entry          # the plan's price: the signal close rounded up to the tick
            walk = period
        else:
            for j in fill_bars:
                if short:
                    if etype == "limit":                 # a sell limit above: a high reaches it
                        if h[j] >= entry:
                            f, fill = j, (o[j] if o[j] > entry else entry)
                            break
                    elif l[j] <= entry:                  # a sell-stop below: a low reaches it
                        f, fill = j, (o[j] if o[j] < entry else entry)
                        break
                elif etype == "limit":
                    if l[j] <= entry:
                        f, fill = j, (o[j] if o[j] < entry else entry)
                        break
                elif h[j] >= entry:
                    f, fill = j, (o[j] if o[j] > entry else entry)
                    break
            if f is None:
                not_filled += 1
                continue
            walk = [j for j in period if j > f]
        outcome, exit_px, exit_bar = None, None, None
        if etype != "market":
            # the fill bar itself: a stop touch is the stop; a target touch counts after a buy-stop fill
            if short:
                if h[f] >= stop:
                    outcome, exit_px, exit_bar = "stop", max(stop, fill), f
                elif etype == "stop" and l[f] <= target:
                    outcome, exit_px, exit_bar = "target", min(target, fill), f
            elif l[f] <= stop:
                outcome, exit_px, exit_bar = "stop", min(stop, fill), f
            elif etype == "stop" and h[f] >= target:
                outcome, exit_px, exit_bar = "target", max(target, fill), f
        bar_rule = _bar_outcome_short if short else _bar_outcome
        if outcome is None:
            for j in walk:
                res = bar_rule(o[j], h[j], l[j], stop, target)
                if res:
                    outcome, exit_px = res
                    exit_bar = j
                    break
        if outcome is None:
            outcome = "neither"
            exit_bar = period[-1]
            exit_px = float(c[exit_bar])
        counts[outcome] += 1
        busy_until = exit_bar
        risk = (stop - fill) if short else (fill - stop)
        bar_no = period.index(exit_bar) + 1 if exit_bar in period else 0
        when = (market.to_ist(t[i]).strftime("%Y-%m-%d %H:%M") if intraday else series.date(i).isoformat())
        events.append({"date": when, "i": i, "entry_type": etype, "trigger": entry, "fill": round(fill, 4),
                       "stop": stop, "target": target, "outcome": outcome, "exit": round(exit_px, 4),
                       "bars": bar_no, "exit_i": exit_bar,
                       "r": round(((fill - exit_px) if short else (exit_px - fill)) / risk, 3)
                       if risk > 0 else None})
    n = len(events)
    hits = sorted(e["bars"] for e in events if e["outcome"] == "target")
    rs = [e["r"] for e in events if e["r"] is not None]
    tried = n + not_filled
    return {
        "n": n,
        "target_first": counts["target"],
        "stop_first": counts["stop"],
        "neither": counts["neither"],
        "hit_rate": round(counts["target"] / n, 4) if n else None,
        "bars_to_target_median": _q(hits, 0.5) if hits else None,
        "bars_to_target": {"p25": _q(hits, 0.25), "median": _q(hits, 0.5), "p75": _q(hits, 0.75)} if hits else None,
        "dates": [e["date"] for e in events],
        "signals": tried + open_,
        "filled": n,
        "not_filled": not_filled,
        "open": open_,
        "p_fill": round(n / tried, 4) if tried else None,
        "ev_r": round(sum(rs) / len(rs), 4) if rs else None,
        "unit": "bars" if intraday else "sessions",
        "side": "short" if short else "long",
        "events": events,
    }


# ------------------------------------------------------------------ realism and duration

def realistic_target_pct(sim, odds=0.5):
    """The % move with about `odds` chance of being reached before the stop within the horizon."""
    grid = sim.get("mfe_grid")
    q = min(1.0, max(0.0, 1.0 - float(odds)))
    if grid and len(grid) == len(_MFE_GRID_Q):
        pos = q * (len(grid) - 1)
        lo = int(math.floor(pos))
        hi = min(len(grid) - 1, lo + 1)
        val = grid[lo] + (grid[hi] - grid[lo]) * (pos - lo)
    else:
        val = (sim.get("mfe_pct") or {}).get("median") or 0.0
    val = max(0.0, float(val))
    return math.floor(val * 10.0 + 1e-6) / 10.0


def _blend(sim_bars, analog):
    """Blend the simulated median with the analog median (history weight min(n/30, 0.5))."""
    if not analog or not analog.get("n") or analog.get("bars_to_target_median") is None:
        return sim_bars, 0.0
    w = min(analog["n"] / float(HISTORY_WEIGHT_N), MAX_HISTORY_WEIGHT)
    if sim_bars is None:
        return analog["bars_to_target_median"], 1.0
    return (1.0 - w) * sim_bars + w * analog["bars_to_target_median"], w


def _sessions_label(med, p25, p75):
    word = "session" if med == 1 else "sessions"
    if p25 == p75 == med:
        return "about %d %s" % (med, word)
    return "about %d %s (%d to %d)" % (med, word, p25, p75)


def _minutes_label(med, p25, p75):
    if p25 == p75 == med:
        return "about %s" % format_minutes(med)
    return "about %s (%s to %s)" % (format_minutes(med), format_minutes(p25), format_minutes(p75))


def _pct_word(p):
    """0.001 -> "0.1", 0.0004 -> "under 0.1", 0.12 -> "12"."""
    v = p * 100.0
    if v <= 0:
        return "0"
    if v < 0.1:
        return "under 0.1"
    if v < 1:
        return "%.1f" % v
    return "%d" % round(v)


def duration_summary(sim, *, p_hit=None, analog=None, series=None, long_sim=None, start=None):
    """The §6.1 "duration" dict for a first_passage result; see the module docstring."""
    intraday = sim.get("mode") == "intraday"
    horizon = int(sim.get("horizon_bars") or 0)
    p = float(sim["p_target"] if p_hit is None else p_hit)
    unlikely = p < UNLIKELY_P
    src = sim
    basis = "simulation"
    note = None
    if unlikely:
        if long_sim is None and series is not None:
            inp = dict(sim.get("inputs") or {})
            kw = {"n": inp.get("n", DEFAULT_N), "seed": inp.get("seed"), "block": inp.get("block", 5),
                  "lookback_bars": inp.get("lookback_bars", 500), "slot_aware": inp.get("slot_aware", False),
                  "lookback_sessions": inp.get("lookback_sessions", LOOKBACK_SESSIONS),
                  "side": inp.get("side", "long")}
            if intraday:
                kw.update(flat_by=inp.get("flat_by"), start=datetime.datetime.fromisoformat(inp["start"]),
                          carry_overnight=True)
            elif inp.get("start"):
                kw["start"] = inp["start"]
            long_sim = first_passage(series, inp["entry"], inp["stop"], inp["target"],
                                     max(1, horizon) * LONG_FACTOR, **kw)
        if long_sim is not None:
            src = long_sim
            basis = "%dx longer simulation (%d %s)" % (
                LONG_FACTOR, long_sim.get("horizon_bars", 0),
                "five-minute bars" if intraday else "sessions")
    if unlikely and float(src.get("p_target") or 0.0) < LONG_MIN_P:
        # too few hits even over the longer run: their median would just echo its horizon end
        span = int(src.get("horizon_bars") or horizon)
        p_long = float(src.get("p_target") or 0.0)
        if intraday:
            fb = (_as_time(sim.get("flat_by")) or market.FLAT_BY).strftime("%H:%M")
            what = "%s of trading time" % format_minutes(span * int(sim.get("bar_minutes") or 5))
            label = ("unlikely before the %s flat-by (%d%% chance); not reached in most paths even over %s "
                     "(%s%% of paths)" % (fb, round(p * 100), what, _pct_word(p_long)))
        else:
            label = ("unlikely within %d session%s (%d%% chance); not reached in most paths even in %d sessions "
                     "(%s%% of paths)" % (horizon, "" if horizon == 1 else "s", round(p * 100), span,
                                          _pct_word(p_long)))
        return {"median": None, "p25": None, "p75": None, "unit": "minutes" if intraday else "sessions",
                "label": label, "eta": None, "eta_label": None, "likely_within_period": False,
                "basis": basis, "p_within_period": round(p, 4), "note": label}
    bt = src.get("bars_to_target")
    med_b = bt["median"] if bt else None
    used_analog = analog if not unlikely else None
    med_b, w = _blend(med_b, used_analog)
    if w:
        basis += ", blended with %d past setups" % analog["n"]
    if med_b is None:
        span = src.get("horizon_bars", horizon)
        what = ("%s five-minute bars" % span) if intraday else ("%s sessions" % span)
        label = ("unlikely within this period; the target was not reached in any of the %s simulated paths of %s"
                 % ("{:,}".format(src.get("n", 0)), what))
        return {"median": None, "p25": None, "p75": None, "unit": "minutes" if intraday else "sessions",
                "label": label, "eta": None, "eta_label": None, "likely_within_period": False,
                "basis": basis, "p_within_period": round(p, 4), "note": label}
    med_b = max(1, int(round(med_b)))
    p25_b = min(med_b, bt["p25"]) if bt else med_b
    p75_b = max(med_b, bt["p75"]) if bt else med_b
    if intraday:
        step = int(sim.get("bar_minutes") or 5)
        med, p25, p75 = med_b * step, p25_b * step, p75_b * step
        first = market.as_ist(datetime.datetime.fromisoformat(start if isinstance(start, str) else sim["start"])) \
            if not isinstance(start, datetime.datetime) else market.as_ist(start)
        fb = _as_time(sim.get("flat_by")) or market.FLAT_BY
        cap = datetime.datetime.combine(first.date(), fb, market.IST)
        eta_dt = first + timedelta(minutes=med)
        capped = eta_dt > cap
        eta_dt = min(eta_dt, cap)
        eta = eta_dt.strftime("%H:%M")
        eta_label = ("not before the %s flat-by" % fb.strftime("%H:%M")) if capped else ("by about %s IST" % eta)
        label = _minutes_label(med, p25, p75)
        unit = "minutes"
        if unlikely:
            label = ("unlikely before the %s flat-by (%d%% chance); when it gets there it typically takes %s of "
                     "trading time" % (fb.strftime("%H:%M"), round(p * 100), label[len("about "):]))
            if capped:
                label += ", longer than the time left in the session"
    else:
        med, p25, p75 = med_b, p25_b, p75_b
        first = market.add_trading_days(market._as_date(start or sim["start"]), 0)
        eta_d = market.add_trading_days(first, med - 1)
        eta = eta_d.isoformat()
        eta_label = "by %s" % _day_label(eta_d)
        label = _sessions_label(med, p25, p75)
        unit = "sessions"
        if unlikely:
            label = ("unlikely within %d session%s (%d%% chance); when it gets there it typically takes %s"
                     % (horizon, "" if horizon == 1 else "s", round(p * 100), label[len("about "):]))
    if unlikely:
        note = "Typical time from a %s; the period itself gives only a %d%% chance." % (basis, round(p * 100))
    return {"median": med, "p25": p25, "p75": p75, "unit": unit, "label": label, "eta": eta,
            "eta_label": eta_label, "likely_within_period": not unlikely, "basis": basis,
            "p_within_period": round(p, 4), "note": note}
