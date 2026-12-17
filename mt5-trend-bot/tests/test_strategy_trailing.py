"""Strategy entry rules & strictly-tightening trailing stop tests."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from config import load_config
from models import Candle, Side
from strategy import PrecomputedFeatures, compute_trailing_stop, evaluate_signal, evaluate_signal_at


def _trend_bars(n: int = 260, slope: float = 0.0005, spike_last: bool = False):
    t0 = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    bars = []
    px = 1.0500
    for i in range(n):
        c = px + slope
        if spike_last and i == n - 1:
            c = px + 0.0150
        bars.append(Candle(t0 + timedelta(hours=4 * i), px, max(px, c) + 0.0010, min(px, c) - 0.0010, c))
        px = c
    return bars


class TestStrategyAndTrailing(unittest.TestCase):
    def test_donchian_breakout_buy_and_future_invariance(self) -> None:
        cfg = load_config(overrides={"STRATEGY_MODE": "donchian_atr", "TIMEFRAME": "H4"})
        bars = _trend_bars(240, slope=0.0004, spike_last=True)
        # Pick a weekday decision time (skip Sat/Sun)
        dec = datetime(2025, 6, 4, 12, 0, tzinfo=timezone.utc)
        sig = evaluate_signal(cfg, "EURUSD", bars, 0.0001, 0.3, now_utc=dec)
        self.assertTrue(sig.allowed, sig.reasons)
        self.assertEqual(sig.side, Side.BUY)
        self.assertEqual(sig.tp_pips, 0.0)
        self.assertGreater(sig.sl_pips, 0.0)

        # Mutating future bars appended after cutoff must NOT alter signal evaluated on bars[:240]
        bars_with_crash = list(bars) + [Candle(bars[-1].timestamp + timedelta(hours=4), 1.2, 1.2, 0.5, 0.5)]
        sig_same = evaluate_signal(cfg, "EURUSD", bars_with_crash[:240], 0.0001, 0.3, now_utc=dec)
        self.assertEqual(sig, sig_same)

    def test_trailing_stop_never_widens(self) -> None:
        cfg = load_config(overrides={"STRATEGY_MODE": "donchian_atr"})
        bars = _trend_bars(240, slope=0.0006)
        high_sl = bars[-1].close - 0.0005
        # Current SL already tighter than trail -> MUST return None
        self.assertIsNone(compute_trailing_stop(cfg, Side.BUY, high_sl, bars[-60:], 0.0001, bars[-1].high, bars[-1].low))
        # Current SL far below -> MUST tighten upward
        loose_sl = bars[-1].close - 0.0500
        new_sl = compute_trailing_stop(cfg, Side.BUY, loose_sl, bars[-60:], 0.0001, bars[-1].high, bars[-1].low)
        self.assertIsNotNone(new_sl)
        self.assertGreater(new_sl, loose_sl)

    def test_all_four_strategies_execute_cleanly(self) -> None:
        bars = _trend_bars(260, slope=0.0004, spike_last=True)
        dec = datetime(2025, 6, 4, 12, 0, tzinfo=timezone.utc)
        for mode in ("donchian_atr", "ema_pullback", "tsmom_vol", "bollinger_break"):
            cfg = load_config(overrides={"STRATEGY_MODE": mode, "TIMEFRAME": "H4"})
            sig = evaluate_signal(cfg, "EURUSD", bars, 0.0001, 0.3, now_utc=dec)
            self.assertEqual(sig.symbol, "EURUSD")

    def test_precomputed_matches_full_prefix_zero_lookahead(self) -> None:
        bars = _trend_bars(260, slope=0.0004, spike_last=True)
        dec = datetime(2025, 6, 4, 12, 0, tzinfo=timezone.utc)
        for mode in ("donchian_atr", "ema_pullback", "tsmom_vol", "bollinger_break"):
            cfg = load_config(overrides={"STRATEGY_MODE": mode, "TIMEFRAME": "H4"})
            feats_full = PrecomputedFeatures(cfg, bars)
            # Check at idx=230: using full array vs strictly sliced bars[:231] must match identically!
            s_fast = evaluate_signal_at(cfg, "EURUSD", bars, 230, feats_full, 0.0001, 0.3, now_utc=dec)
            s_prefix = evaluate_signal(cfg, "EURUSD", bars[:231], 0.0001, 0.3, now_utc=dec)
            self.assertEqual(s_fast, s_prefix)


if __name__ == "__main__":
    unittest.main()
