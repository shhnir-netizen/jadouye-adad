"""Unit tests for the EUR/GBP Z-Regime Mean Reversion strategy."""

from __future__ import annotations

import math
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import load_config
from models import Candle, Side
from news_filter import CalendarEvent, NewsFilter
from strategy import evaluate_h1_signal, evaluate_signal


def _build_flat_h4(count: int = 80, center: float = 0.86000, amp: float = 0.0030) -> list[Candle]:
    start = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    out = []
    for i in range(count):
        p = center + amp * math.sin(i * 0.7)
        o = center + amp * math.sin((i - 1) * 0.7) if i > 0 else p
        out.append(
            Candle(
                timestamp=start + timedelta(hours=4 * i),
                open=o,
                high=max(o, p, center + amp if i % 10 == 0 else p),
                low=min(o, p, center - amp if i % 10 == 5 else p),
                close=p,
            )
        )
    return out


def _build_m15_buy_setup(end_time_utc: datetime) -> list[Candle]:
    """Craft deterministic closed M15 series ending in a high-score BUY reversion."""
    count = 100
    start = end_time_utc - timedelta(minutes=15 * count)
    candles: list[Candle] = []
    center = 0.86000
    for i in range(count - 5):
        # Gentle oscillating range keeping ATR stable & ER low
        p = center + 0.0005 * math.sin(i * 1.1)
        o = candles[-1].close if candles else p
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=15 * i),
                open=o,
                high=max(o, p) + 0.00035,
                low=min(o, p) - 0.00035,
                close=p,
            )
        )
    # Realistic 4-bar push down into range support -> Wilder RSI(14) <= 30 & Z_prev <= -2.0
    for step_idx, target_close in enumerate([0.85940, 0.85880, 0.85820, 0.85710]):
        ts = start + timedelta(minutes=15 * (count - 5 + step_idx))
        o = candles[-1].close
        candles.append(Candle(ts, o, o + 0.0001, target_close - 0.0001, target_close))

    # Bar -1: bullish rejection candle closing back inside lower BB with strong lower wick
    ts_last = start + timedelta(minutes=15 * (count - 1))
    o_last = 0.85790
    c_last = 0.85810  # body = 2 pips
    l_last = 0.85700  # lower wick = 9 pips (>= 1.5 * 2 = 3 pips)
    h_last = 0.85820
    candles.append(Candle(ts_last, o_last, h_last, l_last, c_last))
    return candles


def _build_m15_sell_setup(end_time_utc: datetime) -> list[Candle]:
    """Mirror image deterministic M15 series ending in a high-score SELL reversion."""
    buy_bars = _build_m15_buy_setup(end_time_utc)
    center2 = 2.0 * 0.86000
    out: list[Candle] = []
    for c in buy_bars:
        out.append(
            Candle(
                timestamp=c.timestamp,
                open=center2 - c.open,
                high=center2 - c.low,
                low=center2 - c.high,
                close=center2 - c.close,
            )
        )
    return out


class TestStrategy(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(__file__).resolve().parent.parent

    def test_buy_signal_mode_a_and_mode_b(self) -> None:
        # Wednesday 10:00 UTC -> active London session
        decision_dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        m15 = _build_m15_buy_setup(decision_dt)
        h4 = _build_flat_h4(80, center=0.86000, amp=0.0030)

        cfg_a = load_config(overrides={"STRATEGY_MODE": "mode_a", "MAX_SPREAD_PIPS": "1.2"}, base_dir=self.base)
        sig_a = evaluate_signal(cfg_a, m15, h4, pip_size=0.0001, spread_pips=0.3, now_utc=decision_dt)
        self.assertTrue(sig_a.allowed, f"Expected allowed BUY, got reasons={sig_a.kill_switch_reasons}, score={sig_a.score_buy}, metrics={sig_a.metrics}")
        self.assertEqual(sig_a.side, Side.BUY)
        self.assertGreaterEqual(sig_a.score_buy, 85)
        self.assertAlmostEqual(sig_a.sl_pips, sig_a.tp_pips * 2.0, places=1)

        cfg_b = load_config(overrides={"STRATEGY_MODE": "mode_b"}, base_dir=self.base)
        sig_b = evaluate_signal(cfg_b, m15, h4, pip_size=0.0001, spread_pips=0.3, now_utc=decision_dt)
        self.assertTrue(sig_b.allowed, f"Mode B reasons={sig_b.kill_switch_reasons}")
        self.assertAlmostEqual(sig_b.sl_pips, sig_b.tp_pips, places=1)

    def test_sell_signal_mode_a(self) -> None:
        decision_dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        m15 = _build_m15_sell_setup(decision_dt)
        h4 = _build_flat_h4(80, center=0.86000, amp=0.0030)
        cfg_a = load_config(overrides={"STRATEGY_MODE": "mode_a", "MAX_SPREAD_PIPS": "1.2"}, base_dir=self.base)
        sig = evaluate_signal(cfg_a, m15, h4, pip_size=0.0001, spread_pips=0.3, now_utc=decision_dt)
        self.assertTrue(sig.allowed, f"SELL failed: reasons={sig.kill_switch_reasons}, score={sig.score_sell}, metrics={sig.metrics}")
        self.assertEqual(sig.side, Side.SELL)
        self.assertGreaterEqual(sig.score_sell, 85)

    def test_kill_switches_block_outside_session_and_weekend(self) -> None:
        cfg = load_config(base_dir=self.base)
        h4 = _build_flat_h4(80)
        # Asian session 02:00 UTC
        dt_asian = datetime(2025, 1, 15, 2, 0, tzinfo=timezone.utc)
        sig_asian = evaluate_signal(cfg, _build_m15_buy_setup(dt_asian), h4, 0.0001, 0.3, now_utc=dt_asian)
        self.assertFalse(sig_asian.allowed)
        self.assertTrue(any("outside_session" in r for r in sig_asian.kill_switch_reasons))

        # Saturday
        dt_wknd = datetime(2025, 1, 18, 10, 0, tzinfo=timezone.utc)
        sig_wknd = evaluate_signal(cfg, _build_m15_buy_setup(dt_wknd), h4, 0.0001, 0.3, now_utc=dt_wknd)
        self.assertFalse(sig_wknd.allowed)
        self.assertIn("weekend_closed", sig_wknd.kill_switch_reasons)

    def test_cost_ratio_and_spread_kill_switches(self) -> None:
        cfg = load_config(overrides={"COMMISSION_PIPS_ROUNDTURN": "0.5", "MAX_SPREAD_PIPS": "2.0"}, base_dir=self.base)
        dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        # Spread 1.2 + Comm 0.5 = 1.7 pips > 8% of 12 pips (0.96)
        sig = evaluate_signal(cfg, _build_m15_buy_setup(dt), _build_flat_h4(80), 0.0001, spread_pips=1.2, now_utc=dt)
        self.assertFalse(sig.allowed)
        self.assertTrue(any("cost_ratio_too_high" in r for r in sig.kill_switch_reasons))

    def test_h4_trend_blocks_mean_reversion(self) -> None:
        cfg = load_config(base_dir=self.base)
        dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        # Strong uptrend on H4
        trending_h4 = []
        start = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
        for i in range(80):
            p = 0.84 + i * 0.0010
            trending_h4.append(Candle(start + timedelta(hours=4 * i), p - 0.0004, p + 0.0005, p - 0.0005, p))
        sig = evaluate_signal(cfg, _build_m15_buy_setup(dt), trending_h4, 0.0001, 0.3, now_utc=dt)
        self.assertFalse(sig.allowed)
        self.assertTrue(any("h4_trend_adx" in r for r in sig.kill_switch_reasons))

    def test_news_filter_blocks_entry(self) -> None:
        cfg = load_config(base_dir=self.base)
        dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        nf = NewsFilter(
            events=[CalendarEvent("UK CPI", "GBP", "HIGH", event_time_utc=dt + timedelta(minutes=30))],
            blackout_minutes=60,
        )
        sig = evaluate_signal(cfg, _build_m15_buy_setup(dt), _build_flat_h4(80), 0.0001, 0.3, news_filter=nf, now_utc=dt)
        self.assertFalse(sig.allowed)
        self.assertTrue(any("high_impact_news_blackout" in r for r in sig.kill_switch_reasons))

    def test_insufficient_bars_fails_safely(self) -> None:
        cfg = load_config(base_dir=self.base)
        sig = evaluate_signal(cfg, [], [], 0.0001, 0.3)
        self.assertFalse(sig.allowed)
        self.assertTrue(any("insufficient_bars" in r for r in sig.kill_switch_reasons))

    def test_calibrated_presets_apply_defaults_and_require_rejection(self) -> None:
        dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
        m15 = _build_m15_buy_setup(dt)
        h4 = _build_flat_h4(80, center=0.86000, amp=0.0030)

        cfg_cal = load_config(overrides={"STRATEGY_MODE": "calibrated"}, base_dir=self.base)
        self.assertEqual(cfg_cal.adx_h4_max, 25.0)
        self.assertEqual(cfg_cal.score_threshold, 70)
        self.assertEqual(cfg_cal.er_max, 0.45)
        self.assertEqual(cfg_cal.rsi_oversold, 35.0)
        sig_cal = evaluate_signal(cfg_cal, m15, h4, pip_size=0.0001, spread_pips=0.3, now_utc=dt)
        self.assertTrue(sig_cal.allowed, f"calibrated failed: {sig_cal.kill_switch_reasons}")
        self.assertEqual(sig_cal.tp_pips, 15.0)
        self.assertEqual(sig_cal.sl_pips, 15.0)
        self.assertEqual(sig_cal.max_bars_held, 24)

        cfg_wide = load_config(overrides={"STRATEGY_MODE": "calibrated_wide"}, base_dir=self.base)
        sig_wide = evaluate_signal(cfg_wide, m15, h4, pip_size=0.0001, spread_pips=0.3, now_utc=dt)
        self.assertTrue(sig_wide.allowed)
        self.assertEqual(sig_wide.tp_pips, 15.0)
        self.assertEqual(sig_wide.sl_pips, 25.0)
        self.assertEqual(sig_wide.max_bars_held, 20)

        # Strip lower wick on final candle -> calibrated MUST reject even if score >= 70
        no_wick = list(m15)
        last = no_wick[-1]
        no_wick[-1] = Candle(last.timestamp, last.open, last.high, last.open, last.close)
        sig_no_rej = evaluate_signal(cfg_cal, no_wick, h4, pip_size=0.0001, spread_pips=0.3, now_utc=dt)
        self.assertFalse(sig_no_rej.allowed)
        self.assertIsNone(sig_no_rej.side)

    def test_h1_mr_and_h1_rsi2_signals(self) -> None:
        decision_dt = datetime(2025, 1, 15, 2, 0, tzinfo=timezone.utc)  # Wed 02:00 UTC (24/5 allowed on H1)
        start = decision_dt - timedelta(hours=80)
        h1_bars: list[Candle] = []
        for i in range(75):
            p = 0.8600 + 0.0004 * math.sin(i * 1.1)
            o = h1_bars[-1].close if h1_bars else p
            h1_bars.append(Candle(start + timedelta(hours=i), o, max(o, p) + 0.0003, min(o, p) - 0.0003, p))
        for step_idx, target in enumerate([0.8594, 0.8588, 0.8582, 0.8573, 0.8570]):
            ts = start + timedelta(hours=75 + step_idx)
            o = h1_bars[-1].close
            h1_bars.append(Candle(ts, o, o + 0.0001, target - 0.0001, target))

        cfg_mr = load_config(overrides={"STRATEGY_MODE": "h1_mr"}, base_dir=self.base)
        self.assertEqual(cfg_mr.strategy_preset.timeframe, "H1")
        self.assertEqual(cfg_mr.risk_profile.max_trades_per_day, 4)
        sig_mr = evaluate_h1_signal(cfg_mr, h1_bars, pip_size=0.0001, spread_pips=0.5, now_utc=decision_dt)
        self.assertTrue(sig_mr.allowed, f"h1_mr failed: {sig_mr.kill_switch_reasons}, metrics={sig_mr.metrics}")
        self.assertEqual(sig_mr.side, Side.BUY)
        self.assertEqual(sig_mr.tp_pips, 25.0)
        self.assertEqual(sig_mr.sl_pips, 25.0)

        cfg_r2 = load_config(overrides={"STRATEGY_MODE": "h1_rsi2"}, base_dir=self.base)
        sig_r2 = evaluate_h1_signal(cfg_r2, h1_bars, pip_size=0.0001, spread_pips=0.5, now_utc=decision_dt)
        self.assertTrue(sig_r2.allowed, f"h1_rsi2 failed: {sig_r2.kill_switch_reasons}, metrics={sig_r2.metrics}")
        self.assertEqual(sig_r2.side, Side.BUY)
        self.assertEqual(sig_r2.tp_pips, 20.0)
        self.assertEqual(sig_r2.sl_pips, 20.0)

        # Weekend blocks H1 too
        wknd = datetime(2025, 1, 18, 10, 0, tzinfo=timezone.utc)
        self.assertFalse(evaluate_h1_signal(cfg_mr, h1_bars, 0.0001, 0.5, now_utc=wknd).allowed)


if __name__ == "__main__":
    unittest.main()
