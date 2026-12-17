"""Strict causality, multi-symbol fill accuracy, gap SL, and overnight swap tests."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from backtest import generate_synthetic_trend_bars, run_portfolio_backtest
from brokers.paper_broker import PaperBroker
from config import load_config
from instruments import get_instrument_profile
from models import Candle, Side


class TestPaperBacktestCausality(unittest.TestCase):
    def test_feed_market_state_always_honors_mid_price_when_empty(self) -> None:
        b = PaperBroker()
        t = datetime(2025, 2, 10, 8, 0, tzinfo=timezone.utc)
        b.feed_market_state("USDJPY", [], now_utc=t, mid_price=154.321)
        self.assertAlmostEqual(b.get_quote("USDJPY").mid, 154.321, places=5)
        b.feed_market_state("XAUUSD", [], now_utc=t, mid_price=2648.75)
        self.assertAlmostEqual(b.get_quote("XAUUSD").mid, 2648.75, places=3)

    def test_gap_open_past_sl_fills_conservatively_at_gap(self) -> None:
        b = PaperBroker(commission_pips_roundturn=0.0, slippage_pips=0.2)
        t0 = datetime(2025, 2, 10, 0, 0, tzinfo=timezone.utc)
        b.feed_market_state("EURUSD", [], now_utc=t0, mid_price=1.0800)
        res = b.open_market_order("EURUSD", Side.BUY, 0.10, 1.0750, 1.0950, 1, "T", 10)
        self.assertTrue(res.success)
        gap_bar = Candle(t0 + timedelta(hours=4), 1.0700, 1.0740, 1.0690, 1.0720)
        deals = b.process_bar_exits("EURUSD", gap_bar)
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0].exit_reason, "sl_gap")
        self.assertLess(deals[0].close_price, 1.0700)

    def test_overnight_swap_accrues_once_per_day_crossed(self) -> None:
        b = PaperBroker(commission_pips_roundturn=0.0, slippage_pips=0.0, swap_pips_per_day_overrides={"EURUSD": 1.0})
        t0 = datetime(2025, 2, 10, 20, 0, tzinfo=timezone.utc)
        b.feed_market_state("EURUSD", [], now_utc=t0, mid_price=1.0800)
        b.open_market_order("EURUSD", Side.BUY, 0.10, 1.0500, 1.1200, 1, "S", 10)
        # Same day bar -> no swap
        b.accrue_swap_if_new_day("EURUSD", Candle(t0 + timedelta(hours=2), 1.08, 1.081, 1.079, 1.08))
        # Next day -> 1 day swap (-$1.00 for 0.10 lot)
        b.accrue_swap_if_new_day("EURUSD", Candle(t0 + timedelta(hours=8), 1.08, 1.081, 1.079, 1.08))
        # Second bar same next day -> NO extra swap!
        b.accrue_swap_if_new_day("EURUSD", Candle(t0 + timedelta(hours=12), 1.08, 1.081, 1.079, 1.08))
        b.feed_market_state("EURUSD", [], now_utc=t0 + timedelta(hours=12), mid_price=1.0800)
        pos = b.get_open_positions("EURUSD", 1)[0]
        b.close_position(pos, 10, "end")
        deal = b.get_closed_deal(pos.ticket, t0)
        self.assertIsNotNone(deal)
        self.assertAlmostEqual(deal.swap, -1.00, places=2)

    def test_multi_symbol_backtest_fill_prices_match_actual_bar_opens(self) -> None:
        bars_map = {
            "EURUSD": generate_synthetic_trend_bars("EURUSD", years=2.0, seed=11),
            "USDJPY": generate_synthetic_trend_bars("USDJPY", years=2.0, seed=22),
            "XAUUSD": generate_synthetic_trend_bars("XAUUSD", years=2.0, seed=33),
        }
        bar_lookup = {
            (sym, b.timestamp.isoformat()): b.open for sym, bl in bars_map.items() for b in bl
        }
        cfg = load_config(overrides={"STRATEGY_MODE": "donchian_atr", "RISK_PROFILE": "conservative", "SYMBOLS": "EURUSD,USDJPY,XAUUSD"})
        rep = run_portfolio_backtest(cfg, bars_map, label="MULTI")
        self.assertGreater(rep.total_trades, 10)
        for tr in rep.trades:
            sym = str(tr["symbol"])
            pip = get_instrument_profile(sym).pip_size
            actual_open = bar_lookup[(sym, str(tr["open_time"]))]
            diff_pips = abs(float(tr["open_price"]) - actual_open) / pip
            self.assertLessEqual(diff_pips, 3.0, msg=f"Bad fill on {tr} vs actual bar open {actual_open}")


if __name__ == "__main__":
    unittest.main()
