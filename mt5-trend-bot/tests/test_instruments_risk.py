"""Instrument metadata, pip value math & Decimal-floor lot sizing tests."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from config import load_config
from instruments import calc_usd_pip_value_per_lot, canonical_symbol, infer_pip_size_from_digits
from models import AccountState, SymbolSpec
from risk import check_account_risk_gates, compute_lot_size


class TestInstrumentsAndRisk(unittest.TestCase):
    def test_canonical_and_pip_values(self) -> None:
        self.assertEqual(canonical_symbol("EURUSD.m"), "EURUSD")
        self.assertEqual(canonical_symbol("GOLD_i"), "XAUUSD")
        self.assertEqual(infer_pip_size_from_digits("USDJPY.pro", 3), 0.01)
        self.assertEqual(infer_pip_size_from_digits("XAUUSD", 2), 0.10)
        self.assertEqual(infer_pip_size_from_digits("EURUSD", 5), 0.0001)
        self.assertAlmostEqual(calc_usd_pip_value_per_lot("EURUSD", 1.08, 100000, 0.0001), 10.0, places=4)
        self.assertAlmostEqual(calc_usd_pip_value_per_lot("XAUUSD", 2500.0, 100, 0.10), 10.0, places=4)
        self.assertAlmostEqual(calc_usd_pip_value_per_lot("USDJPY", 150.0, 100000, 0.01), 1000.0 / 150.0, places=4)

    def test_lot_size_floors_strictly_down(self) -> None:
        spec = SymbolSpec("EURUSD", 5, 0.00001, 0.0001, 0.01, 50.0, 0.01, 100000.0, 10, 1, 2)
        lots, msg = compute_lot_size(10000.0, 0.25, 45.0, 10.0, spec)
        # risk=$25, $25/(45*10) = 0.05555 -> floored to 0.05
        self.assertEqual(msg, "ok")
        self.assertEqual(lots, 0.05)
        tiny_lots, msg2 = compute_lot_size(100.0, 0.25, 50.0, 10.0, spec)
        self.assertEqual(tiny_lots, 0.0)
        self.assertIn("lot_below_min", msg2)

    def test_max_open_positions_gate(self) -> None:
        cfg = load_config(overrides={"MAX_OPEN_POSITIONS": "2"})
        acct = AccountState(10000.0, 10000.0, "USD", 10000.0, True, True, 1, "TEST")
        ok, reason = check_account_risk_gates(cfg, acct, 2, 0, 0, 10000, 0, 10000, None, datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc))
        self.assertFalse(ok)
        self.assertIn("max_open_positions", reason)


if __name__ == "__main__":
    unittest.main()
