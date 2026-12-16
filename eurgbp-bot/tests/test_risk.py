"""Unit tests for position sizing, risk profiles, and safety locks."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from config import LIVE_ACK_PHRASE, load_config
from models import AccountState, SymbolSpec
from risk import (
    add_trading_days,
    check_account_risk_gates,
    compute_lot_size,
    floor_to_step,
    pip_value_usd_per_lot,
)


class TestRisk(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(__file__).resolve().parent.parent
        self.spec = SymbolSpec(
            symbol="EURGBP",
            digits=5,
            point=0.00001,
            pip_size=0.0001,
            volume_min=0.01,
            volume_max=50.0,
            volume_step=0.01,
            contract_size=100000.0,
        )

    def test_floor_to_step_uses_decimal_precision(self) -> None:
        self.assertEqual(floor_to_step(0.14, 0.01), 0.14)
        self.assertEqual(floor_to_step(0.1499, 0.01), 0.14)
        self.assertEqual(floor_to_step(0.009, 0.01), 0.0)

    def test_eurgbp_lot_sizing_and_below_min(self) -> None:
        pip_val = pip_value_usd_per_lot(gbpusd_rate=1.34)
        self.assertAlmostEqual(pip_val, 13.40)

        # $10,000 * 0.5% = $50 risk; SL=24 pips; $50 / (24 * $13.40) = 0.15547 -> 0.15 lots
        lots, reason = compute_lot_size(10000.0, 0.5, 24.0, pip_val, self.spec)
        self.assertEqual(reason, "ok")
        self.assertEqual(lots, 0.15)

        # Tiny account where raw < 0.01 must NOT round up to 0.01
        lots_small, r_small = compute_lot_size(500.0, 0.5, 24.0, pip_val, self.spec)
        self.assertEqual(lots_small, 0.0)
        self.assertIn("lot_below_min", r_small)

    def test_three_risk_profiles_selectable(self) -> None:
        c = load_config(overrides={"RISK_PROFILE": "conservative"}, base_dir=self.base)
        s = load_config(overrides={"RISK_PROFILE": "standard"}, base_dir=self.base)
        m = load_config(overrides={"RISK_PROFILE": "moderate"}, base_dir=self.base)
        self.assertEqual(c.risk_profile.risk_per_trade_pct, 0.25)
        self.assertEqual(s.risk_profile.risk_per_trade_pct, 0.50)
        self.assertEqual(m.risk_profile.risk_per_trade_pct, 1.00)

    def test_live_mode_requires_explicit_ack(self) -> None:
        with self.assertRaises(ValueError):
            load_config(overrides={"EXECUTION_MODE": "live", "LIVE_TRADING_ACK": ""}, base_dir=self.base)
        cfg = load_config(
            overrides={"EXECUTION_MODE": "live", "LIVE_TRADING_ACK": LIVE_ACK_PHRASE},
            base_dir=self.base,
        )
        self.assertEqual(cfg.execution_mode.value, "live")

    def test_add_trading_days_skips_weekend(self) -> None:
        friday = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)  # Friday
        res = add_trading_days(friday, 5)
        self.assertEqual(res.date().isoformat(), "2026-12-25")  # Next Friday
        one = add_trading_days(friday, 1)
        self.assertEqual(one.date().isoformat(), "2026-12-21")  # Monday

    def test_account_risk_gates(self) -> None:
        cfg = load_config(overrides={"RISK_PROFILE": "standard"}, base_dir=self.base)
        acct = AccountState(10000, 10000, "USD", 10000, is_demo=True, trade_allowed=True)
        now = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)

        ok, _ = check_account_risk_gates(cfg, acct, 0, 0.0, 10000, 0.0, 10000, None, now)
        self.assertTrue(ok)

        ok_trades, r1 = check_account_risk_gates(cfg, acct, 1, 0.0, 10000, 0.0, 10000, None, now)
        self.assertFalse(ok_trades)
        self.assertIn("max_trades_per_day", r1)

        ok_daily, r2 = check_account_risk_gates(cfg, acct, 0, -100.0, 10000, -100.0, 10000, None, now)
        self.assertFalse(ok_daily)
        self.assertIn("daily_loss_cap", r2)

        ok_cd, r3 = check_account_risk_gates(
            cfg, acct, 0, 0.0, 10000, 0.0, 10000, datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc), now
        )
        self.assertFalse(ok_cd)
        self.assertIn("cooldown", r3)


if __name__ == "__main__":
    unittest.main()
