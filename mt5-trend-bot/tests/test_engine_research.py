"""End-to-end tests for TradingEngine (multi-symbol, trailing SL, kill-switches) & research suite."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backtest import generate_synthetic_trend_bars, run_research_suite
from brokers.paper_broker import PaperBroker
from config import load_config
from engine import TradingEngine
from models import Side
from state_store import StateStore
from tests.test_strategy_trailing import _trend_bars


class TestEngineAndResearch(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(__file__).resolve().parent.parent

    def test_engine_opens_trails_and_flattens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            kill_p = t / "STOP"
            flat_p = t / "FLAT"
            cfg = load_config(
                overrides={
                    "SYMBOLS": "EURUSD",
                    "STRATEGY_MODE": "donchian_atr",
                    "TIMEFRAME": "H4",
                    "DB_PATH": str(t / "state.db"),
                    "LOG_DIR": str(t / "logs"),
                    "KILL_SWITCH_FILE": str(kill_p),
                    "FLATTEN_FILE": str(flat_p),
                },
                base_dir=self.base,
            )
            bars = _trend_bars(240, slope=0.0004, spike_last=True)
            broker = PaperBroker(initial_equity=10000.0)
            dec = datetime(2025, 6, 4, 12, 0, tzinfo=timezone.utc)
            broker.feed_market_state("EURUSD", bars, now_utc=dec, mid_price=bars[-1].close)
            store = StateStore(cfg.db_path)
            eng = TradingEngine(cfg, broker, store)

            res1 = eng.step_once(dec)
            self.assertEqual(res1["EURUSD"], "order_opened")
            self.assertEqual(len(broker.get_open_positions("EURUSD", cfg.magic_number)), 1)
            # Same bar -> wait
            self.assertEqual(eng.step_once(dec + timedelta(seconds=30))["EURUSD"], "waiting_next_bar")
            # Next rising bar -> updates trailing SL (even if STOP_TRADING exists!)
            kill_p.write_text("stop", encoding="utf-8")
            next_b = bars[-1].__class__(bars[-1].timestamp + timedelta(hours=4), bars[-1].close, bars[-1].close + 0.02, bars[-1].close, bars[-1].close + 0.018)
            bars.append(next_b)
            broker.feed_market_state("EURUSD", bars, now_utc=dec + timedelta(hours=4), mid_price=next_b.close)
            self.assertEqual(eng.step_once(dec + timedelta(hours=4))["EURUSD"], "managing_open_position")
            # Flatten
            flat_p.write_text("flat", encoding="utf-8")
            self.assertEqual(eng.step_once(dec + timedelta(hours=4, seconds=30))["_engine"], "flattened")
            self.assertEqual(broker.get_open_positions(None, cfg.magic_number), [])
            self.assertEqual(store.summary_stats()["total_trades"], 1)
            store.close()

    def test_research_suite_runs_end_to_end(self) -> None:
        bars_map = {
            "EURUSD": generate_synthetic_trend_bars("EURUSD", years=2.0, seed=5),
            "USDJPY": generate_synthetic_trend_bars("USDJPY", years=2.0, seed=9),
        }
        cfg = load_config(overrides={"SYMBOLS": "EURUSD,USDJPY", "TIMEFRAME": "H4"}, base_dir=self.base)
        rep = run_research_suite(cfg, bars_map, oos_split=0.6)
        self.assertIn("OFFICIAL CAUSAL RESEARCH REPORT", rep)
        self.assertIn("STRATEGY: DONCHIAN_ATR", rep)
        self.assertIn("STRATEGY: EMA_PULLBACK", rep)
        self.assertIn("STRATEGY: TSMOM_VOL", rep)
        self.assertIn("STRATEGY: BOLLINGER_BREAK", rep)
        self.assertIn(">>> VERDICT:", rep)


if __name__ == "__main__":
    unittest.main()
