"""Pure-Python quantitative technical indicators (Wilder-exact, zero external deps)."""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from models import Candle


def sma_series(values: Sequence[float], period: int) -> List[Optional[float]]:
    if period <= 0:
        raise ValueError("period must be > 0")
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    ws = sum(values[:period])
    out[period - 1] = ws / period
    for i in range(period, len(values)):
        ws += values[i] - values[i - period]
        out[i] = ws / period
    return out


def ema_series(values: Sequence[float], period: int) -> List[Optional[float]]:
    if period <= 0:
        raise ValueError("period must be > 0")
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1.0)
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev = alpha * values[i] + (1.0 - alpha) * prev
        out[i] = prev
    return out


def true_range_series(candles: Sequence[Candle]) -> List[float]:
    if not candles:
        return []
    tr = [candles[0].high - candles[0].low]
    for i in range(1, len(candles)):
        prev_c = candles[i - 1].close
        c = candles[i]
        tr.append(max(c.high - c.low, abs(c.high - prev_c), abs(c.low - prev_c)))
    return tr


def atr_series(candles: Sequence[Candle], period: int = 14) -> List[Optional[float]]:
    """Wilder's ATR."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(candles)
    out: List[Optional[float]] = [None] * n
    if n < period:
        return out
    tr = true_range_series(candles)
    prev = sum(tr[:period]) / period
    out[period - 1] = prev
    for i in range(period, n):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return out


def adx_series(candles: Sequence[Candle], period: int = 14) -> List[Optional[float]]:
    """Wilder's ADX(period)."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(candles)
    out: List[Optional[float]] = [None] * n
    if n < 2 * period:
        return out

    tr_list: List[float] = [0.0]
    plus_dm: List[float] = [0.0]
    minus_dm: List[float] = [0.0]
    for i in range(1, n):
        up = candles[i].high - candles[i - 1].high
        dn = candles[i - 1].low - candles[i].low
        plus_dm.append(up if (up > dn and up > 0.0) else 0.0)
        minus_dm.append(dn if (dn > up and dn > 0.0) else 0.0)
        pc = candles[i - 1].close
        tr_list.append(max(candles[i].high - candles[i].low, abs(candles[i].high - pc), abs(candles[i].low - pc)))

    tr_s = sum(tr_list[1 : period + 1])
    pdm_s = sum(plus_dm[1 : period + 1])
    mdm_s = sum(minus_dm[1 : period + 1])

    def _dx(tr_v: float, p_v: float, m_v: float) -> float:
        if tr_v == 0.0:
            return 0.0
        pdi = 100.0 * (p_v / tr_v)
        mdi = 100.0 * (m_v / tr_v)
        d = pdi + mdi
        return 0.0 if d == 0.0 else 100.0 * abs(pdi - mdi) / d

    dx_vals = [_dx(tr_s, pdm_s, mdm_s)]
    for i in range(period + 1, n):
        tr_s = tr_s - (tr_s / period) + tr_list[i]
        pdm_s = pdm_s - (pdm_s / period) + plus_dm[i]
        mdm_s = mdm_s - (mdm_s / period) + minus_dm[i]
        dx_vals.append(_dx(tr_s, pdm_s, mdm_s))
        if len(dx_vals) == period:
            out[i] = sum(dx_vals) / period
        elif len(dx_vals) > period:
            prev_adx = out[i - 1]
            assert prev_adx is not None
            out[i] = (prev_adx * (period - 1) + dx_vals[-1]) / period
    return out


def bollinger_series(
    values: Sequence[float], period: int = 20, num_std: float = 2.0
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """Return (mid, upper, lower, bandwidth) using population std-dev."""
    n = len(values)
    mid: List[Optional[float]] = [None] * n
    upper: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n
    bw: List[Optional[float]] = [None] * n
    if n < period or period <= 1:
        return mid, upper, lower, bw
    for i in range(period - 1, n):
        w = values[i - period + 1 : i + 1]
        m = sum(w) / period
        var = sum((x - m) ** 2 for x in w) / period
        sd = math.sqrt(var)
        mid[i] = m
        upper[i] = m + num_std * sd
        lower[i] = m - num_std * sd
        bw[i] = (2.0 * num_std * sd) / m if m > 0 else 0.0
    return mid, upper, lower, bw


def prior_donchian(candles: Sequence[Candle], length: int) -> Tuple[Optional[float], Optional[float]]:
    """Return (highest_high, lowest_low) strictly from the `length` bars BEFORE the last bar."""
    if len(candles) < length + 1 or length <= 0:
        return None, None
    window = candles[-(length + 1) : -1]
    return max(c.high for c in window), min(c.low for c in window)


def trailing_donchian(candles: Sequence[Candle], length: int) -> Tuple[Optional[float], Optional[float]]:
    """Return (highest_high, lowest_low) over the last `length` CLOSED bars (for exit stops)."""
    if len(candles) < length or length <= 0:
        return None, None
    window = candles[-length:]
    return max(c.high for c in window), min(c.low for c in window)


def percentile_rank(values: Sequence[float], current: float) -> float:
    """Fraction of values <= current in [0.0, 1.0]."""
    if not values:
        return 0.5
    count = sum(1 for v in values if v <= current)
    return count / len(values)
