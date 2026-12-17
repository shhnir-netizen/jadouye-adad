"""MT5 safety logic unit tests using fake MT5 module (runs cross-platform)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from brokers.mt5_broker import (
    MT5Broker,
    ORDER_FILLING_FOK,
    ORDER_FILLING_IOC,
    ORDER_FILLING_RETURN,
    resolve_filling_mode,
    validate_stops,
)
from config import load_config
from models import BrokerPosition, Side, SymbolSpec
from datetime import datetime, timezone


class _FakeMT5:
    def __init__(self, trade_mode: int = 0, already_visible: bool = True) -> None:
        self._trade_mode = trade_mode
        self._already_visible = already_visible
        self.select_calls = 0
        self.sent_requests = []

    def initialize(self, **kw):
        return True

    def shutdown(self):
        return None

    def last_error(self):
        return (-3, "Out of memory")

    def account_info(self):
        return SimpleNamespace(trade_mode=self._trade_mode, balance=10000.0, equity=10000.0, currency="USD", margin_free=10000.0, trade_allowed=True, login=1, server="DEMO")

    def terminal_info(self):
        return SimpleNamespace(trade_allowed=True)

    def symbol_info(self, symbol):
        return SimpleNamespace(visible=self._already_visible, digits=5, point=0.00001, volume_min=0.01, volume_max=50.0, volume_step=0.01, trade_contract_size=100000.0, trade_stops_level=10, filling_mode=1, trade_exemode=2)

    def symbol_select(self, symbol, enable):
        self.select_calls += 1
        return False

    def symbol_info_tick(self, symbol):
        return SimpleNamespace(time=1765900000, bid=1.08000, ask=1.08004)

    def order_send(self, req):
        self.sent_requests.append(req)
        return SimpleNamespace(retcode=10009, comment="ok", order=123, deal=123, price=1.08004, volume=0.1)


class TestMT5Logic(unittest.TestCase):
    def test_filling_mode_bitmask(self) -> None:
        self.assertEqual(resolve_filling_mode(1, 2), ORDER_FILLING_FOK)
        self.assertEqual(resolve_filling_mode(2, 2), ORDER_FILLING_IOC)
        self.assertEqual(resolve_filling_mode(0, 1), ORDER_FILLING_RETURN)
        self.assertIsNone(resolve_filling_mode(0, 2))

    def test_validate_stops_allows_zero_tp_but_rejects_zero_sl(self) -> None:
        spec = SymbolSpec("EURUSD", 5, 0.00001, 0.0001, 0.01, 50.0, 0.01, 100000.0, 10, 1, 2)
        self.assertIsNone(validate_stops(Side.BUY, 1.0800, 1.0750, 0.0, spec, allow_no_tp=True))
        self.assertEqual(validate_stops(Side.BUY, 1.0800, 0.0, 0.0, spec, allow_no_tp=True), "sl_must_be_positive")
        self.assertIsNotNone(validate_stops(Side.BUY, 1.0800, 1.07995, 0.0, spec))

    def test_demo_enforcement_and_visible_symbol_skip(self) -> None:
        cfg = load_config(overrides={"EXECUTION_MODE": "mt5_demo"})
        b_real = MT5Broker(cfg, mt5_module=_FakeMT5(trade_mode=2))
        with self.assertRaises(RuntimeError):
            b_real.connect()

        fake_demo = _FakeMT5(trade_mode=0, already_visible=True)
        b_demo = MT5Broker(cfg, mt5_module=fake_demo)
        b_demo.connect()
        spec = b_demo.get_symbol_spec("EURUSD")
        self.assertEqual(spec.digits, 5)
        self.assertEqual(fake_demo.select_calls, 0)

        pos = BrokerPosition(123, "EURUSD", Side.BUY, 0.1, 1.0750, 1.0700, 0.0, datetime.now(timezone.utc), 27022027, "T")
        mod = b_demo.modify_position_sltp(pos, 1.0760, 0.0)
        self.assertTrue(mod.success)
        self.assertEqual(mod.sl_attached, 1.0760)


if __name__ == "__main__":
    unittest.main()
