"""End-to-end tests for TradingEngine safety behaviors & event-driven backtester."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backtest import generate_synthetic_eurgbp_m15, load_candles_csv, run_backtest, save_candles_csv
from brokers.paper_broker import PaperBroker
from config import load_config
from engine import SingleInstanceLock, TradingEngine
from models import Side
from news_filter import NewsFilter
from state_store import StateStore
from tests.test_strategy import _build_flat_h4, _build_m15_buy_setup


class TestEngineAndBacktest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(__file__).resolve().parent.parent

    def test_single_instance_lock_prevents_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lp = Path(tmp) / "bot.lock"
            lock1 = SingleInstanceLock(lp)
            lock2 = SingleInstanceLock(lp)
            lock1.acquire()
            with self.assertRaises(RuntimeError):
                lock2.acquire()
            lock1.release()
            lock2.acquire()
            lock2.release()

    def test_engine_opens_once_and_prevents_duplicate_bar_eval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg = load_config(
                overrides={
                    "DB_PATH": str(t / "state.db"),
                    "LOG_DIR": str(t / "logs"),
                    "KILL_SWITCH_FILE": str(t / "STOP_TRADING"),
                    "FLATTEN_FILE": str(t / "FLATTEN_ALL"),
                },
                base_dir=self.base,
            )
            dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
            broker = PaperBroker(fixed_spread_pips=0.3, commission_pips_roundturn=0.5)
            broker.feed_market_state(_build_m15_buy_setup(dt), _build_flat_h4(80), now_utc=dt, mid_price=0.85850)
            store = StateStore(cfg.db_path)
            eng = TradingEngine(cfg, broker, store, NewsFilter([]))

            self.assertEqual(eng.step_once(dt), "order_opened")
            self.assertEqual(len(broker.get_open_positions(cfg.symbol, cfg.magic_number)), 1)
            # Re-running on same closed bar must wait without opening another trade
            self.assertEqual(eng.step_once(dt + timedelta(seconds=10)), "waiting_next_bar")
            self.assertEqual(len(broker.get_open_positions(cfg.symbol, cfg.magic_number)), 1)
            store.close()

    def test_orphan_adoption_and_time_stop_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg = load_config(
                overrides={
                    "DB_PATH": str(t / "state.db"),
                    "LOG_DIR": str(t / "logs"),
                    "KILL_SWITCH_FILE": str(t / "STOP_TRADING"),
                    "FLATTEN_FILE": str(t / "FLATTEN_ALL"),
                },
                base_dir=self.base,
            )
            dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
            broker = PaperBroker()
            m15 = _build_m15_buy_setup(dt)
            h4 = _build_flat_h4(80)
            broker.feed_market_state(m15, h4, now_utc=dt, mid_price=0.85850)
            # Open directly on broker (simulating orphan after restart)
            res = broker.open_market_order("EURGBP", Side.BUY, 0.10, 0.85600, 0.86100, cfg.magic_number, "ORPH", 15)
            self.assertTrue(res.success)

            store = StateStore(cfg.db_path)
            eng = TradingEngine(cfg, broker, store, NewsFilter([]))
            # Advance 16 closed M15 bars -> must adopt & close via Time-Stop
            for step in range(1, 17):
                new_bar_dt = m15[-1].timestamp + timedelta(minutes=15 * step)
                m15.append(
                    m15[-1].__class__(new_bar_dt, 0.85850, 0.85870, 0.85830, 0.85855)
                )
                broker.feed_market_state(m15, h4, now_utc=new_bar_dt + timedelta(minutes=15), mid_price=0.85855)
                eng.step_once(new_bar_dt + timedelta(minutes=15))

            self.assertEqual(broker.get_open_positions(cfg.symbol, cfg.magic_number), [])
            stats = store.summary_stats()
            self.assertEqual(stats["total_trades"], 1)
            store.close()

    def test_kill_switch_and_flatten_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            kill_p = t / "STOP_TRADING"
            flat_p = t / "FLATTEN_ALL"
            cfg = load_config(
                overrides={
                    "DB_PATH": str(t / "state.db"),
                    "LOG_DIR": str(t / "logs"),
                    "KILL_SWITCH_FILE": str(kill_p),
                    "FLATTEN_FILE": str(flat_p),
                },
                base_dir=self.base,
            )
            dt = datetime(2025, 1, 15, 10, 0, tzinfo=timezone.utc)
            broker = PaperBroker()
            broker.feed_market_state(_build_m15_buy_setup(dt), _build_flat_h4(80), now_utc=dt, mid_price=0.85850)
            store = StateStore(cfg.db_path)
            eng = TradingEngine(cfg, broker, store, NewsFilter([]))

            kill_p.write_text("pause", encoding="utf-8")
            self.assertEqual(eng.step_once(dt), "paused_kill_switch")
            self.assertEqual(len(broker.get_open_positions(cfg.symbol, cfg.magic_number)), 0)

            kill_p.unlink()
            broker.open_market_order("EURGBP", Side.BUY, 0.1, 0.8560, 0.8610, cfg.magic_number, "X", 15)
            flat_p.write_text("flatten", encoding="utf-8")
            self.assertEqual(eng.step_once(dt + timedelta(seconds=10)), "flattened")
            self.assertEqual(len(broker.get_open_positions(cfg.symbol, cfg.magic_number)), 0)
            store.close()

    def test_circuit_breaker_after_two_losses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg = load_config(
                overrides={
                    "DB_PATH": str(t / "state.db"),
                    "LOG_DIR": str(t / "logs"),
                    "KILL_SWITCH_FILE": str(t / "STOP_TRADING"),
                    "FLATTEN_FILE": str(t / "FLATTEN_ALL"),
                },
                base_dir=self.base,
            )
            store = StateStore(cfg.db_path)
            broker = PaperBroker()
            eng = TradingEngine(cfg, broker, store, NewsFilter([]))
            now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
            eng._on_trade_closed(-50.0, 1, "sl", now)
            self.assertIsNone(store.get_cooldown_until())
            eng._on_trade_closed(-50.0, 2, "sl", now)
            self.assertIsNotNone(store.get_cooldown_until())
            store.close()

    def test_backtest_and_csv_roundtrip(self) -> None:
        candles = generate_synthetic_eurgbp_m15(days=60, seed=7)
        with tempfile.TemporaryDirectory() as tmp:
            csv_p = Path(tmp) / "sample.csv"
            save_candles_csv(candles, csv_p)
            loaded = load_candles_csv(csv_p)
            self.assertEqual(len(loaded), len(candles))
            cfg = load_config(overrides={"STRATEGY_MODE": "mode_a", "RISK_PROFILE": "standard"}, base_dir=self.base)
            report = run_backtest(cfg, loaded, label="UNIT")
            self.assertEqual(report.strategy_mode, "mode_a")
            self.assertGreater(report.bars_tested, 1000)
            self.assertIn("Backtest Report", report.format_text())

            # Verify H1 strategy backtests work causally from M15 CSV with OOS split
            cfg_h1 = load_config(overrides={"STRATEGY_MODE": "h1_mr", "RISK_PROFILE": "conservative"}, base_dir=self.base)
            rep_h1 = run_backtest(cfg_h1, loaded, label="H1_UNIT")
            self.assertEqual(rep_h1.strategy_mode, "h1_mr")
            self.assertGreater(rep_h1.bars_tested, 500)
            cfg_r2 = load_config(overrides={"STRATEGY_MODE": "h1_rsi2", "RISK_PROFILE": "conservative"}, base_dir=self.base)
            rep_r2 = run_backtest(cfg_r2, loaded, label="H1_R2_UNIT", start_bar_index=len(loaded) // 2)
            self.assertEqual(rep_r2.strategy_mode, "h1_rsi2")
            self.assertGreater(rep_r2.bars_tested, 200)

    def test_paper_broker_feed_mid_price_and_backtest_fill_accuracy(self) -> None:
        # Regression test: feed_market_state([], ...) MUST honor mid_price so backtest
        # entries/time-stops never freeze at PaperBroker's 0.86000 default.
        broker = PaperBroker(fixed_spread_pips=0.3, slippage_pips=0.1)
        dt = datetime(2025, 3, 3, 10, 0, tzinfo=timezone.utc)
        broker.feed_market_state([], [], now_utc=dt, mid_price=0.83123)
        q = broker.get_quote("EURGBP")
        self.assertAlmostEqual(q.mid, 0.83123, places=6)

        candles = generate_synthetic_eurgbp_m15(days=120, seed=42, start_price=0.83000)
        cfg = load_config(overrides={"STRATEGY_MODE": "h1_mr", "RISK_PROFILE": "conservative"}, base_dir=self.base)
        rep = run_backtest(cfg, candles, label="FILL_CHECK")
        self.assertGreater(rep.total_trades, 0)
        for tr in rep.trades:
            self.assertLess(float(tr["open_price"]), 0.85500, msg=f"Stale fill detected: {tr}")
            self.assertLess(float(tr["close_price"]), 0.85500, msg=f"Stale close detected: {tr}")


if __name__ == "__main__":
    unittest.main()
