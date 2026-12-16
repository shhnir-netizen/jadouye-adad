"""Unit tests for pure-Python technical indicators."""

from __future__ import annotations

import math
import unittest
from datetime import datetime, timedelta, timezone

from indicators import (
    adx_series,
    atr_series,
    efficiency_ratio_series,
    ema_series,
    range_position,
    rsi_series,
    sma_series,
    zscore_series,
)
from models import Candle


def _make_candles(closes: list[float], spread: float = 0.0005) -> list[Candle]:
    start = datetime(2025, 1, 6, 7, 0, tzinfo=timezone.utc)
    out = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i > 0 else c
        out.append(
            Candle(
                timestamp=start + timedelta(minutes=15 * i),
                open=o,
                high=max(o, c) + spread,
                low=min(o, c) - spread,
                close=c,
            )
        )
    return out


class TestIndicators(unittest.TestCase):
    def test_sma_and_ema(self) -> None:
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]
        sma = sma_series(vals, 3)
        self.assertIsNone(sma[0])
        self.assertIsNone(sma[1])
        self.assertAlmostEqual(sma[2], 2.0)
        self.assertAlmostEqual(sma[4], 4.0)

        ema = ema_series(vals, 3)
        self.assertAlmostEqual(ema[2], 2.0)
        self.assertAlmostEqual(ema[3], 3.0)
        self.assertAlmostEqual(ema[4], 4.0)

    def test_zscore_matches_population_std(self) -> None:
        vals = [10.0, 12.0, 8.0, 10.0, 14.0]
        zs = zscore_series(vals, 5)
        mean = sum(vals) / 5.0
        std = math.sqrt(sum((x - mean) ** 2 for x in vals) / 5.0)
        self.assertAlmostEqual(zs[-1], (14.0 - mean) / std)
        # Constant series produces 0.0 (no ZeroDivisionError)
        self.assertEqual(zscore_series([5.0] * 10, 5)[-1], 0.0)

    def test_rsi_extremes(self) -> None:
        up = [1.0 + i * 0.01 for i in range(40)]
        dn = [2.0 - i * 0.01 for i in range(40)]
        self.assertAlmostEqual(rsi_series(up, 14)[-1], 100.0)
        self.assertAlmostEqual(rsi_series(dn, 14)[-1], 0.0)

    def test_atr_positive(self) -> None:
        c = _make_candles([0.86 + 0.0002 * ((-1) ** i) for i in range(30)], spread=0.0004)
        atr = atr_series(c, 14)
        self.assertIsNone(atr[12])
        self.assertIsNotNone(atr[13])
        self.assertGreater(atr[-1], 0.0005)

    def test_adx_distinguishes_range_vs_trend(self) -> None:
        ranging = _make_candles([0.86 + 0.0004 * math.sin(i * 0.9) for i in range(100)], spread=0.0003)
        trending = _make_candles([0.85 + 0.0008 * i for i in range(100)], spread=0.0002)
        adx_r = adx_series(ranging, 14)[-1]
        adx_t = adx_series(trending, 14)[-1]
        self.assertIsNotNone(adx_r)
        self.assertIsNotNone(adx_t)
        self.assertLess(adx_r, 20.0)
        self.assertGreater(adx_t, 50.0)

    def test_efficiency_ratio(self) -> None:
        linear = [1.0 + 0.1 * i for i in range(30)]
        osc = [1.0 + (0.1 if i % 2 == 0 else -0.1) for i in range(30)]
        self.assertAlmostEqual(efficiency_ratio_series(linear, 20)[-1], 1.0)
        self.assertAlmostEqual(efficiency_ratio_series(osc, 20)[-1], 0.0)

    def test_range_position(self) -> None:
        c = _make_candles([0.86 + 0.0001 * i for i in range(50)], spread=0.0)
        rp = range_position(c, lookback=48, price=c[-1].close)
        self.assertAlmostEqual(rp, 1.0)
        rp_low = range_position(c, lookback=48, price=c[2].low)
        self.assertAlmostEqual(rp_low, 0.0)


if __name__ == "__main__":
    unittest.main()
