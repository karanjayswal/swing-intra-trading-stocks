"""Technical indicators: pure functions on lists of floats (DESIGN.md §4.5).

Every function returns a list the same length as its input, with None where the value is not defined
yet (warm-up). Every value is CAUSAL: the value at index i depends only on inputs at indices <= i, so
``f(x[:i + 1])[i] == f(x)[i]`` exactly (same arithmetic in the same order). tests/test_indicators.py
checks that property on real NSE data for every function here.

None in the input
  A None is "missing". Leading None values (the warm-up of an upstream indicator, e.g. the MACD line
  fed to the signal EMA) are skipped; a None in the middle ends the current run and the indicator
  warms up again on the next run of values. This keeps chained indicators simple and never invents a
  number.

Conventions (the published ones, so values match charting platforms)
  sma(x, n)            arithmetic mean of the last n values; first value at index n-1.
  ema(x, n)            alpha = 2/(n+1), seeded with the SMA of the first n values (TA-Lib, StockCharts,
                       TradingView); first value at index n-1.
  wilder(x, n)         Wilder's smoothing (RMA, alpha = 1/n), seeded with the SMA of the first n values.
  rsi(c, n=14)         Wilder: the first average gain/loss is the plain mean of the first n changes,
                       then avg = (avg*(n-1) + x)/n; first value at index n. avg_loss == 0 gives 100
                       (50 when nothing moved at all). Checked against Wilder's/StockCharts' worked
                       example (70.53, 66.32, 66.55, ...).
  macd(c, 12, 26, 9)   line = EMA12 - EMA26 (from index 25), signal = EMA9 of the line (from index 33),
                       hist = line - signal.
  true_range(h, l, c)  TR[0] = h-l; TR[i] = max(h-l, |h-c[i-1]|, |l-c[i-1]|).
  atr(h, l, c, 14)     Wilder smoothing of TR seeded with the mean of TR[0..n-1] (Wilder; TradingView
                       ta.atr); first value at index n-1.
  bollinger(c, 20, 2)  mid = SMA, bands = mid +/- k * POPULATION standard deviation (Bollinger's
                       definition), bandwidth = (upper - lower) / mid * 100 (percent, as StockCharts).
  adx(h, l, c, 14)     Wilder: +DM = up move if up > down and up > 0, -DM likewise; TR, +DM, -DM are
                       Wilder-summed (first sum over bars 1..n, then s - s/n + x); +DI/-DI from index n;
                       DX = 100*|+DI - -DI|/(+DI + -DI); ADX = mean of the first n DX (index 2n-1), then
                       Wilder-smoothed. Returns (adx, plus_di, minus_di).
  supertrend(h, l, c, 10, 3)
                       TradingView's ta.supertrend: bands on hl2 +/- mult * ATR, the final lower band only
                       rises (unless the previous close fell below it) and the final upper band only falls
                       (unless the previous close rose above it). Direction is +1 (up, line = lower band)
                       or -1 (down, line = upper band); the first defined bar starts down, like Pine.
                       Returns (line, direction).
  vwap(h, l, c, v, t)  typical price (h+l+c)/3 weighted by volume, cumulative within each IST session
                       date, so it resets on the first bar of every session (09:15 IST). While the
                       session's cumulative volume is 0 (index data has v = 0) it is the plain running
                       mean of the typical price.
  obv(c, v)            0 on the first bar, then +v on an up close, -v on a down close, unchanged on a flat
                       close.
  rolling_max/min(x,n) max/min of the last n values INCLUDING the current one (monotonic deque, O(N)).
  relative_volume(v,n) v[i] / mean(v[i-n .. i-1]): today's volume against the n bars BEFORE it.
  slot_relative_volume(t, v, sessions=10)
                       intraday: v[i] / mean volume of the same time-of-day slot over the previous
                       `sessions` sessions (needs at least min_sessions of them), so the U-shaped
                       intraday volume curve does not fool the ratio.
  swing_highs/lows(x, left, right)
                       a pivot high at bar j has x[j] > every one of the `left` bars before it and
                       x[j] >= every one of the `right` bars after it (ties go to the earlier bar, so a
                       flat top is one pivot). A pivot needs its right-side bars, so it is only KNOWN at
                       bar j + right: the returned list holds the pivot's price at the CONFIRMATION index
                       j + right (None elsewhere). swing_points() gives (confirm_index, pivot_index,
                       price) tuples. Using the value at its pivot index would be look-ahead.
  donchian(h, l, n)    (upper, lower, mid) = rolling max of highs, rolling min of lows (current bar
                       included), and their midpoint. For a breakout test use upper[i-1] (the PRIOR n
                       bars).
  narrow_range(h,l,7)  NR7: bar i's range (h-l) is strictly the narrowest of the last 7 bars.
  inside_bar(h, l)     h[i] <= h[i-1] and l[i] >= l[i-1] with a strictly smaller range.
"""

import math
from collections import deque

__all__ = ["sma", "ema", "wilder", "rsi", "macd", "true_range", "atr", "stdev", "bollinger", "adx",
           "supertrend", "vwap", "obv", "rolling_max", "rolling_min", "relative_volume",
           "slot_relative_volume", "swing_points", "swing_highs", "swing_lows", "donchian",
           "narrow_range", "inside_bar", "close_location", "shift"]

IST_OFFSET_S = 19800  # +05:30
_OPEN_S = 9 * 3600 + 15 * 60  # 09:15 IST, seconds after midnight


# ------------------------------------------------------------------ helpers

def _runs(values):
    """(start, stop) of each run of consecutive non-None values."""
    out = []
    start = None
    for k, x in enumerate(values):
        if x is None:
            if start is not None:
                out.append((start, k))
                start = None
        elif start is None:
            start = k
    if start is not None:
        out.append((start, len(values)))
    return out


def _check_n(n):
    n = int(n)
    if n < 1:
        raise ValueError("period must be >= 1")
    return n


def shift(values, k=1):
    """values shifted right by k (out[i] = values[i-k]); the first k are None. Causal."""
    k = int(k)
    if k <= 0:
        return list(values)
    return [None] * min(k, len(values)) + list(values[:-k] if k < len(values) else [])


def close_location(h, l, c):
    """(c - l) / (h - l) per bar: 1.0 = closed at the high, 0.0 = at the low; 0.5 when h == l."""
    out = []
    for hi, lo, cl in zip(h, l, c):
        if hi is None or lo is None or cl is None:
            out.append(None)
            continue
        r = hi - lo
        out.append((cl - lo) / r if r > 0 else 0.5)
    return out


# ------------------------------------------------------------------ averages

def sma(values, n):
    """Simple moving average of the last n values; None for the first n-1 of each run."""
    n = _check_n(n)
    out = [None] * len(values)
    for a, b in _runs(values):
        s = 0.0
        for k in range(a, b):
            s += values[k]
            if k - a >= n:
                s -= values[k - n]
            if k - a >= n - 1:
                out[k] = s / n
    return out


def ema(values, n):
    """Exponential moving average, alpha = 2/(n+1), seeded with the SMA of the first n values."""
    n = _check_n(n)
    alpha = 2.0 / (n + 1)
    out = [None] * len(values)
    for a, b in _runs(values):
        if b - a < n:
            continue
        e = math.fsum(values[a:a + n]) / n
        out[a + n - 1] = e
        for k in range(a + n, b):
            e = e + alpha * (values[k] - e)
            out[k] = e
    return out


def wilder(values, n):
    """Wilder's smoothing (RMA, alpha 1/n), seeded with the SMA of the first n values."""
    n = _check_n(n)
    out = [None] * len(values)
    for a, b in _runs(values):
        if b - a < n:
            continue
        e = math.fsum(values[a:a + n]) / n
        out[a + n - 1] = e
        for k in range(a + n, b):
            e = (e * (n - 1) + values[k]) / n
            out[k] = e
    return out


def _rsi_value(g, lo):
    if lo == 0:
        return 100.0 if g > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + g / lo)


def rsi(close, n=14):
    """Wilder's RSI; first value at index n of each run (it needs n price changes)."""
    n = _check_n(n)
    out = [None] * len(close)
    for a, b in _runs(close):
        if b - a < n + 1:
            continue
        gains = losses = 0.0
        for k in range(a + 1, a + n + 1):
            ch = close[k] - close[k - 1]
            if ch > 0:
                gains += ch
            else:
                losses -= ch
        ag, al = gains / n, losses / n
        out[a + n] = _rsi_value(ag, al)
        for k in range(a + n + 1, b):
            ch = close[k] - close[k - 1]
            ag = (ag * (n - 1) + (ch if ch > 0 else 0.0)) / n
            al = (al * (n - 1) + (-ch if ch < 0 else 0.0)) / n
            out[k] = _rsi_value(ag, al)
    return out


def macd(close, fast=12, slow=26, signal=9):
    """(line, signal, hist): line = EMA(fast) - EMA(slow), signal = EMA(signal) of the line."""
    ef, es = ema(close, fast), ema(close, slow)
    line = [None if (x is None or y is None) else x - y for x, y in zip(ef, es)]
    sig = ema(line, signal)
    hist = [None if (x is None or y is None) else x - y for x, y in zip(line, sig)]
    return line, sig, hist


# ------------------------------------------------------------------ ranges

def true_range(h, l, c):
    """TR[0] = h-l; then max(h-l, |h-prev close|, |l-prev close|)."""
    out = []
    for i in range(len(c)):
        if h[i] is None or l[i] is None:
            out.append(None)
            continue
        r = h[i] - l[i]
        if i > 0 and c[i - 1] is not None:
            pc = c[i - 1]
            r = max(r, abs(h[i] - pc), abs(l[i] - pc))
        out.append(r)
    return out


def atr(h, l, c, n=14):
    """Average true range, Wilder smoothing; first value at index n-1."""
    return wilder(true_range(h, l, c), n)


def stdev(values, n):
    """Population standard deviation of the last n values (two-pass per window, no cancellation)."""
    n = _check_n(n)
    out = [None] * len(values)
    for a, b in _runs(values):
        for k in range(a + n - 1, b):
            w = values[k - n + 1:k + 1]
            m = math.fsum(w) / n
            out[k] = math.sqrt(math.fsum((x - m) * (x - m) for x in w) / n)
    return out


def bollinger(close, n=20, k=2.0):
    """(mid, upper, lower, bandwidth%): SMA(n) +/- k * population stdev; bandwidth = (u-l)/mid*100."""
    n = _check_n(n)
    mid = [None] * len(close)
    up = [None] * len(close)
    lo = [None] * len(close)
    bw = [None] * len(close)
    for a, b in _runs(close):
        for i in range(a + n - 1, b):
            w = close[i - n + 1:i + 1]
            m = math.fsum(w) / n
            sd = math.sqrt(math.fsum((x - m) * (x - m) for x in w) / n)
            mid[i] = m
            up[i] = m + k * sd
            lo[i] = m - k * sd
            bw[i] = (up[i] - lo[i]) / m * 100.0 if m else None
    return mid, up, lo, bw


def adx(h, l, c, n=14):
    """(adx, plus_di, minus_di), Wilder. DI from index n, ADX from index 2n-1."""
    n = _check_n(n)
    size = len(c)
    adx_out = [None] * size
    pdi = [None] * size
    mdi = [None] * size
    if size < n + 1:
        return adx_out, pdi, mdi
    s_tr = s_p = s_m = 0.0
    dx = [None] * size
    adx_v = None
    dx_sum = 0.0
    for i in range(1, size):
        up = h[i] - h[i - 1]
        dn = l[i - 1] - l[i]
        p = up if (up > dn and up > 0) else 0.0
        m = dn if (dn > up and dn > 0) else 0.0
        tr = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        if i <= n:
            s_tr += tr
            s_p += p
            s_m += m
            if i < n:
                continue
        else:
            s_tr = s_tr - s_tr / n + tr
            s_p = s_p - s_p / n + p
            s_m = s_m - s_m / n + m
        pd = 100.0 * s_p / s_tr if s_tr > 0 else 0.0
        md = 100.0 * s_m / s_tr if s_tr > 0 else 0.0
        pdi[i], mdi[i] = pd, md
        tot = pd + md
        dx[i] = 100.0 * abs(pd - md) / tot if tot > 0 else 0.0
        if i < 2 * n - 1:
            dx_sum += dx[i]
        elif i == 2 * n - 1:
            dx_sum += dx[i]
            adx_v = dx_sum / n
            adx_out[i] = adx_v
        else:
            adx_v = (adx_v * (n - 1) + dx[i]) / n
            adx_out[i] = adx_v
    return adx_out, pdi, mdi


def supertrend(h, l, c, n=10, mult=3.0, bands=False):
    """(line, direction): TradingView's Supertrend; direction +1 = up (line is the lower band).
    With bands=True: (line, direction, final_upper, final_lower)."""
    a = atr(h, l, c, n)
    size = len(c)
    line = [None] * size
    dirn = [None] * size
    upper = [None] * size
    lower = [None] * size
    fu = fl = None
    prev_line = None
    for i in range(size):
        if a[i] is None:
            fu = fl = prev_line = None
            continue
        hl2 = (h[i] + l[i]) / 2.0
        bu = hl2 + mult * a[i]
        bl = hl2 - mult * a[i]
        if fu is None:
            nu, nl, d = bu, bl, -1
        else:
            pc = c[i - 1]
            nl = bl if (bl > fl or pc < fl) else fl
            nu = bu if (bu < fu or pc > fu) else fu
            if prev_line == fu:
                d = 1 if c[i] > nu else -1
            else:
                d = -1 if c[i] < nl else 1
        fu, fl = nu, nl
        line[i] = fl if d == 1 else fu
        dirn[i] = d
        upper[i], lower[i] = fu, fl
        prev_line = line[i]
    if bands:
        return line, dirn, upper, lower
    return line, dirn


# ------------------------------------------------------------------ volume

def _session_key(t):
    return (int(t) + IST_OFFSET_S) // 86400


def vwap(h, l, c, v, t):
    """Session VWAP of the typical price; resets on the first bar of each IST session date."""
    out = [None] * len(c)
    key = None
    pv = vol = tp_sum = 0.0
    cnt = 0
    for i in range(len(c)):
        k = _session_key(t[i])
        if k != key:
            key = k
            pv = vol = tp_sum = 0.0
            cnt = 0
        tp = (h[i] + l[i] + c[i]) / 3.0
        w = float(v[i] or 0)
        pv += tp * w
        vol += w
        tp_sum += tp
        cnt += 1
        out[i] = pv / vol if vol > 0 else tp_sum / cnt
    return out


def obv(c, v):
    """On-balance volume: 0 on the first bar, +v on an up close, -v on a down close."""
    out = []
    run = 0.0
    for i in range(len(c)):
        if i > 0:
            if c[i] > c[i - 1]:
                run += v[i] or 0
            elif c[i] < c[i - 1]:
                run -= v[i] or 0
        out.append(run)
    return out


def _rolling_extreme(values, n, is_max):
    n = _check_n(n)
    out = [None] * len(values)
    for a, b in _runs(values):
        dq = deque()
        for k in range(a, b):
            x = values[k]
            if is_max:
                while dq and values[dq[-1]] <= x:
                    dq.pop()
            else:
                while dq and values[dq[-1]] >= x:
                    dq.pop()
            dq.append(k)
            if dq[0] <= k - n:
                dq.popleft()
            if k - a >= n - 1:
                out[k] = values[dq[0]]
    return out


def rolling_max(values, n):
    """Max of the last n values including the current one."""
    return _rolling_extreme(values, n, True)


def rolling_min(values, n):
    """Min of the last n values including the current one."""
    return _rolling_extreme(values, n, False)


def relative_volume(v, n=20):
    """v[i] / mean(v[i-n .. i-1]); None for i < n or when that mean is 0."""
    n = _check_n(n)
    out = [None] * len(v)
    s = 0.0
    for i in range(len(v)):
        if i >= n:
            out[i] = (float(v[i]) / (s / n)) if s > 0 else None
        s += float(v[i] or 0)
        if i >= n:
            s -= float(v[i - n] or 0)
    return out


def slot_relative_volume(t, v, sessions=10, min_sessions=5):
    """Intraday: v[i] / mean volume at the same IST time-of-day slot over the previous `sessions`
    sessions (at least `min_sessions` needed, else None)."""
    out = [None] * len(v)
    hist = {}
    pending = []
    cur = None
    for i in range(len(v)):
        k = _session_key(t[i])
        if k != cur:
            # the previous session is complete: add its volumes to the slot history
            for slot, vol in pending:
                dq = hist.setdefault(slot, deque(maxlen=int(sessions)))
                dq.append(vol)
            pending = []
            cur = k
        slot = (int(t[i]) + IST_OFFSET_S) % 86400
        dq = hist.get(slot)
        if dq and len(dq) >= min_sessions:
            m = math.fsum(dq) / len(dq)
            out[i] = float(v[i]) / m if m > 0 else None
        pending.append((slot, float(v[i] or 0)))
    return out


# ------------------------------------------------------------------ structure

def swing_points(values, left=5, right=5, kind="high"):
    """Confirmed pivots as (confirm_index, pivot_index, price), in confirmation order.

    kind "high": x[j] > max(x[j-left:j]) and x[j] >= max(x[j+1:j+right+1]).
    kind "low":  x[j] < min(x[j-left:j]) and x[j] <= min(x[j+1:j+right+1]).
    The pivot at j is confirmed (known) at bar j + right."""
    left, right = int(left), int(right)
    if left < 1 or right < 0:
        raise ValueError("left must be >= 1 and right >= 0")
    hi = kind == "high"
    out = []
    size = len(values)
    for j in range(left, size - right):
        x = values[j]
        if x is None:
            continue
        before = values[j - left:j]
        after = values[j + 1:j + right + 1]
        if any(y is None for y in before) or any(y is None for y in after):
            continue
        if hi:
            if x > max(before) and (not after or x >= max(after)):
                out.append((j + right, j, x))
        else:
            if x < min(before) and (not after or x <= min(after)):
                out.append((j + right, j, x))
    return out


def swing_highs(high, left=5, right=5):
    """Pivot-high price at its CONFIRMATION index (pivot bar + right), None elsewhere."""
    out = [None] * len(high)
    for ci, _j, p in swing_points(high, left, right, "high"):
        out[ci] = p
    return out


def swing_lows(low, left=5, right=5):
    """Pivot-low price at its CONFIRMATION index (pivot bar + right), None elsewhere."""
    out = [None] * len(low)
    for ci, _j, p in swing_points(low, left, right, "low"):
        out[ci] = p
    return out


def donchian(h, l, n=20):
    """(upper, lower, mid) over the last n bars including the current one."""
    up = rolling_max(h, n)
    lo = rolling_min(l, n)
    mid = [None if (a is None or b is None) else (a + b) / 2.0 for a, b in zip(up, lo)]
    return up, lo, mid


def narrow_range(h, l, n=7):
    """NR-n: True when bar i's range is strictly the narrowest of the last n bars; None in warm-up."""
    n = _check_n(n)
    rng = [hi - lo for hi, lo in zip(h, l)]
    out = [None] * len(rng)
    for i in range(n - 1, len(rng)):
        out[i] = rng[i] < min(rng[i - n + 1:i])
    return out


def inside_bar(h, l):
    """True when bar i sits inside bar i-1 (h <= prev h, l >= prev l, smaller range)."""
    out = [None] * len(h)
    for i in range(1, len(h)):
        out[i] = (h[i] <= h[i - 1] and l[i] >= l[i - 1] and (h[i] - l[i]) < (h[i - 1] - l[i - 1]))
    return out
