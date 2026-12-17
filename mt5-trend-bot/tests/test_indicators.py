"""Indicator correctness & no-lookahead channel tests."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from indicators import adx_series, atr_series, bollinger_series, ema_series, percentile_rank, prior_donchian, trailing_donchian
from models import Candle


def _mk_bars(prices):
    t0 = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    return [Candle(t0 + timedelta(hours=4 * i), p, p + 0.0020, p - 0.0020, p) for i, p in enumerate(prices)]


class TestIndicators(unittest.TestCase):
    def test_prior_donchian_excludes_current_bar(self) -> None:
        bars = _mk_bars([1.00, 1.01, 1.02, 1.03, 1.04, 1.50])
        hh, ll = prior_donchian(bars, 4)
        self.assertAlmostEqual(hh, 1.04 + 0.0020, places=5)
        self.assertAlmostEqual(ll, 1.01 - 0.0020, places=5)
        th, tl = trailing_donchian(bars, 4)
        self.assertAlmostEqual(th, 1.50 + 0.0020, places=5)
        self.assertAlmostEqual(tl, 1.02 - 0.0020, places=5)

    def test_ema_atr_adx_bollinger_and_percentile(self) -> None:
        bars = _mk_bars([1.05 + i * 0.0005 for i in range(60)])
        closes = [b.close for b in bars]
        self.assertIsNotNone(ema_series(closes, 20)[-1])
        self.assertGreater(atr_series(bars, 14)[-1], 0.0)
        self.assertGreater(adx_series(bars, 14)[-1], 20.0)
        mid, up, lo, bw = bollinger_series(closes, 20, 2.0)
        self.assertGreater(up[-1], mid[-1])
        self.assertLess(lo[-1], mid[-1])
        self.assertGreater(bw[-1], 0.0)
        self.assertAlmostEqual(percentile_rank([1, 2, 3, 4], 2), 0.5)


if __name__ == "__main__":
    unittest.main()
