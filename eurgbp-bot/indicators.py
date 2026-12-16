"""Pure-Python quantitative technical indicators (zero external dependencies).

All Wilder-smoothed indicators (RSI, ATR, ADX) follow J. Welles Wilder's exact
definitions matching TradingView / standard institutional platforms.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence

from models import Candle


def sma_series(values: Sequence[float], period: int) -> List[Optional[float]]:
    if period <= 0:
        raise ValueError("period must be > 0")
    out: List[Optional[float]] = [None] * len(values)
    if len(values) < period:
        return out
    window_sum = sum(values[:period])
    out[period - 1] = window_sum / period
    for i in range(period, len(values)):
        window_sum += values[i] - values[i - period]
        out[i] = window_sum / period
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


def zscore_series(values: Sequence[float], period: int = 20) -> List[Optional[float]]:
    """Population std-dev Z-score matching Bollinger Bands(period, k)."""
    if period <= 1:
        raise ValueError("period must be > 1")
    out: List[Optional[float]] = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1 : i + 1]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        std = math.sqrt(var)
        if std == 0.0:
            out[i] = 0.0
        else:
            out[i] = (values[i] - mean) / std
    return out


def rsi_series(closes: Sequence[float], period: int = 14) -> List[Optional[float]]:
    """Wilder's RSI."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(closes)
    out: List[Optional[float]] = [None] * n
    if n <= period:
        return out

    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, period + 1):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    out[period] = 100.0 if avg_loss == 0.0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))

    for i in range(period + 1, n):
        delta = closes[i] - closes[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0.0:
            out[i] = 100.0 if avg_gain > 0.0 else 50.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def true_range_series(candles: Sequence[Candle]) -> List[float]:
    if not candles:
        return []
    tr = [candles[0].high - candles[0].low]
    for i in range(1, len(candles)):
        prev_close = candles[i - 1].close
        c = candles[i]
        tr.append(max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close)))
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
        up_move = candles[i].high - candles[i - 1].high
        down_move = candles[i - 1].low - candles[i].low
        plus_dm.append(up_move if (up_move > down_move and up_move > 0.0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0.0) else 0.0)
        prev_close = candles[i - 1].close
        tr_list.append(
            max(
                candles[i].high - candles[i].low,
                abs(candles[i].high - prev_close),
                abs(candles[i].low - prev_close),
            )
        )

    tr_s = sum(tr_list[1 : period + 1])
    pdm_s = sum(plus_dm[1 : period + 1])
    mdm_s = sum(minus_dm[1 : period + 1])

    dx_values: List[float] = []

    def _dx(tr_val: float, p_val: float, m_val: float) -> float:
        if tr_val == 0.0:
            return 0.0
        pdi = 100.0 * (p_val / tr_val)
        mdi = 100.0 * (m_val / tr_val)
        denom = pdi + mdi
        if denom == 0.0:
            return 0.0
        return 100.0 * abs(pdi - mdi) / denom

    dx_values.append(_dx(tr_s, pdm_s, mdm_s))

    for i in range(period + 1, n):
        tr_s = tr_s - (tr_s / period) + tr_list[i]
        pdm_s = pdm_s - (pdm_s / period) + plus_dm[i]
        mdm_s = mdm_s - (mdm_s / period) + minus_dm[i]
        dx_values.append(_dx(tr_s, pdm_s, mdm_s))

        if len(dx_values) == period:
            adx_val = sum(dx_values) / period
            out[i] = adx_val
        elif len(dx_values) > period:
            prev_adx = out[i - 1]
            assert prev_adx is not None
            out[i] = (prev_adx * (period - 1) + dx_values[-1]) / period

    return out


def efficiency_ratio_series(closes: Sequence[float], period: int = 20) -> List[Optional[float]]:
    """Kaufman Efficiency Ratio ER = |P_t - P_{t-period}| / sum(|P_i - P_{i-1}|)."""
    if period <= 0:
        raise ValueError("period must be > 0")
    n = len(closes)
    out: List[Optional[float]] = [None] * n
    if n <= period:
        return out
    for i in range(period, n):
        net_change = abs(closes[i] - closes[i - period])
        volatility = sum(abs(closes[j] - closes[j - 1]) for j in range(i - period + 1, i + 1))
        if volatility == 0.0:
            out[i] = 0.0
        else:
            out[i] = net_change / volatility
    return out


def range_position(candles_h4: Sequence[Candle], lookback: int = 48, price: Optional[float] = None) -> Optional[float]:
    """Normalized position in the last `lookback` closed H4 candles: [0, 1]."""
    if len(candles_h4) < lookback:
        return None
    window = candles_h4[-lookback:]
    low_n = min(c.low for c in window)
    high_n = max(c.high for c in window)
    if high_n <= low_n:
        return 0.5
    p = candles_h4[-1].close if price is None else price
    return (p - low_n) / (high_n - low_n)
