"""Unit tests for MT5 adapter logic using a mocked MetaTrader5 module (runs on Linux)."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from brokers.mt5_broker import (
    MT5Broker,
    ORDER_FILLING_FOK,
    ORDER_FILLING_IOC,
    ORDER_FILLING_RETURN,
    SYMBOL_FILLING_FOK,
    SYMBOL_FILLING_IOC,
    SYMBOL_TRADE_EXECUTION_MARKET,
    TRADE_ACTION_SLTP,
    TRADE_RETCODE_DONE,
    detect_server_offset_seconds,
    resolve_filling_mode,
    validate_stops,
)
from config import load_config
from models import Side, SymbolSpec


class _FakeMT5:
    TIMEFRAME_M15 = 15
    TIMEFRAME_H4 = 16388
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = TRADE_ACTION_SLTP
    ORDER_TIME_GTC = 0

    def __init__(self, trade_mode: int = 0, drop_sl_on_send: bool = False, reject_sltp: bool = False) -> None:
        self.trade_mode = trade_mode
        self.drop_sl_on_send = drop_sl_on_send
        self.reject_sltp = reject_sltp
        self.sent_requests: list[dict] = []
        self._pos = None

    def initialize(self, **kwargs) -> bool:
        return True

    def shutdown(self) -> None:
        return None

    def last_error(self):
        return (0, "ok")

    def account_info(self):
        return SimpleNamespace(
            login=123456,
            server="DemoServer",
            currency="USD",
            balance=10000.0,
            equity=10000.0,
            margin_free=10000.0,
            trade_mode=self.trade_mode,
            trade_allowed=True,
        )

    def terminal_info(self):
        return SimpleNamespace(connected=True, trade_allowed=True)

    def symbol_select(self, symbol: str, enable: bool) -> bool:
        return True

    def symbol_info(self, symbol: str):
        return SimpleNamespace(
            digits=5,
            point=0.00001,
            volume_min=0.01,
            volume_max=50.0,
            volume_step=0.01,
            trade_contract_size=100000.0,
            trade_stops_level=10,
            trade_freeze_level=5,
            filling_mode=SYMBOL_FILLING_FOK,
            trade_exemode=SYMBOL_TRADE_EXECUTION_MARKET,
            trade_tick_size=0.00001,
            trade_tick_value_loss=1.34,
        )

    def symbol_info_tick(self, symbol: str):
        return SimpleNamespace(time=int(datetime.now(timezone.utc).timestamp()), bid=0.86000, ask=0.86004)

    def positions_get(self, symbol: str = ""):
        return [self._pos] if self._pos is not None else []

    def order_calc_profit(self, order_type, symbol, volume, price_open, price_close):
        return 13.40

    def order_send(self, req: dict):
        self.sent_requests.append(dict(req))
        if req["action"] == TRADE_ACTION_SLTP:
            if self.reject_sltp:
                return SimpleNamespace(retcode=10016, comment="sltp rejected")
            if self._pos is not None:
                self._pos.sl = req["sl"]
                self._pos.tp = req["tp"]
            return SimpleNamespace(retcode=TRADE_RETCODE_DONE, comment="sltp ok")

        if req.get("position"):  # close order
            self._pos = None
            return SimpleNamespace(retcode=TRADE_RETCODE_DONE, comment="closed", price=req["price"], volume=req["volume"])

        sl = 0.0 if self.drop_sl_on_send else req["sl"]
        tp = 0.0 if self.drop_sl_on_send else req["tp"]
        self._pos = SimpleNamespace(
            ticket=777,
            symbol=req["symbol"],
            type=req["type"],
            volume=req["volume"],
            price_open=req["price"],
            sl=sl,
            tp=tp,
            time=int(datetime.now(timezone.utc).timestamp()),
            magic=req["magic"],
            comment=req["comment"],
            profit=0.0,
        )
        return SimpleNamespace(retcode=TRADE_RETCODE_DONE, order=777, deal=888, price=req["price"], volume=req["volume"], comment="done")

    def history_deals_get(self, position: int):
        now_ts = int(datetime.now(timezone.utc).timestamp())
        return [
            SimpleNamespace(ticket=1, entry=0, symbol="EURGBP", type=0, volume=0.1, price=0.86000, profit=0.0, commission=-0.35, swap=0.0, time=now_ts - 600, comment="in"),
            SimpleNamespace(ticket=2, entry=1, symbol="EURGBP", type=1, volume=0.1, price=0.86120, profit=16.08, commission=-0.35, swap=-0.10, time=now_ts, comment="tp"),
        ]


class TestMT5Logic(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(__file__).resolve().parent.parent

    def test_filling_mode_bitmask_mapping(self) -> None:
        self.assertEqual(resolve_filling_mode(SYMBOL_FILLING_FOK, SYMBOL_TRADE_EXECUTION_MARKET), ORDER_FILLING_FOK)
        self.assertEqual(resolve_filling_mode(SYMBOL_FILLING_IOC, SYMBOL_TRADE_EXECUTION_MARKET), ORDER_FILLING_IOC)
        # Market execution forbids RETURN when neither FOK nor IOC bits are set
        self.assertIsNone(resolve_filling_mode(4, SYMBOL_TRADE_EXECUTION_MARKET))
        self.assertIsNone(resolve_filling_mode(0, SYMBOL_TRADE_EXECUTION_MARKET))
        # Non-market execution can fall back to RETURN
        self.assertEqual(resolve_filling_mode(0, 1), ORDER_FILLING_RETURN)

    def test_validate_stops(self) -> None:
        spec = SymbolSpec("EURGBP", 5, 0.00001, 0.0001, 0.01, 50.0, 0.01, 100000.0, trade_stops_level_points=15)
        self.assertIsNone(validate_stops(Side.BUY, 0.86000, 0.85800, 0.86120, spec))
        self.assertIsNotNone(validate_stops(Side.BUY, 0.86000, 0.86050, 0.86120, spec))
        self.assertIsNotNone(validate_stops(Side.BUY, 0.86000, 0.85990, 0.86120, spec))

    def test_server_offset_detection(self) -> None:
        now = 1_765_000_000.0
        self.assertEqual(detect_server_offset_seconds(int(now + 7200), now, "auto"), 7200)
        self.assertEqual(detect_server_offset_seconds(int(now), now, "3"), 10800)
        # Stale weekend tick (>15h old) falls back to 0
        self.assertEqual(detect_server_offset_seconds(int(now - 30 * 3600), now, "auto"), 0)

    def test_demo_mode_blocks_real_account(self) -> None:
        cfg = load_config(overrides={"EXECUTION_MODE": "mt5_demo"}, base_dir=self.base)
        broker = MT5Broker(cfg, mt5_module=_FakeMT5(trade_mode=2))  # 2 = real account
        with self.assertRaises(RuntimeError) as ctx:
            broker.connect()
        self.assertIn("non-DEMO", str(ctx.exception))

    def test_sltp_retry_and_emergency_close(self) -> None:
        cfg = load_config(overrides={"EXECUTION_MODE": "mt5_demo"}, base_dir=self.base)
        # Case 1: Broker drops SL/TP on initial fill, retry attaches it cleanly
        fake1 = _FakeMT5(trade_mode=0, drop_sl_on_send=True, reject_sltp=False)
        b1 = MT5Broker(cfg, mt5_module=fake1)
        b1.connect()
        res1 = b1.open_market_order("EURGBP", Side.BUY, 0.10, 0.85760, 0.86120, 123, "T", 15)
        self.assertTrue(res1.success)
        self.assertEqual(res1.ticket, 777)
        self.assertTrue(any(r["action"] == TRADE_ACTION_SLTP for r in fake1.sent_requests))

        # Case 2: Broker rejects SL/TP attach -> MUST emergency close
        fake2 = _FakeMT5(trade_mode=0, drop_sl_on_send=True, reject_sltp=True)
        b2 = MT5Broker(cfg, mt5_module=fake2)
        b2.connect()
        res2 = b2.open_market_order("EURGBP", Side.BUY, 0.10, 0.85760, 0.86120, 123, "T", 15)
        self.assertFalse(res2.success)
        self.assertEqual(res2.message, "emergency_closed_unprotected_position")
        self.assertEqual(fake2.positions_get("EURGBP"), [])

    def test_closed_deal_aggregates_in_and_out_commission(self) -> None:
        cfg = load_config(overrides={"EXECUTION_MODE": "mt5_demo"}, base_dir=self.base)
        b = MT5Broker(cfg, mt5_module=_FakeMT5(trade_mode=0))
        b.connect()
        deal = b.get_closed_deal(777, datetime.now(timezone.utc))
        self.assertIsNotNone(deal)
        # 16.08 - 0.35 - 0.35 - 0.10 = 15.28
        self.assertAlmostEqual(deal.profit_net, 15.28, places=2)

    def test_already_visible_symbol_skips_failing_symbol_select(self) -> None:
        class _OomSelectMT5(_FakeMT5):
            def symbol_info(self, symbol: str):
                info = super().symbol_info(symbol)
                info.visible = True
                return info

            def symbol_select(self, symbol: str, enable: bool) -> bool:
                raise AssertionError("symbol_select must not be called when symbol is already visible")

            def last_error(self):
                return (-3, "Terminal: Out of memory")

        cfg = load_config(overrides={"EXECUTION_MODE": "mt5_demo"}, base_dir=self.base)
        b = MT5Broker(cfg, mt5_module=_OomSelectMT5(trade_mode=0))
        b.connect()
        spec = b.get_symbol_spec("EURGBP")
        self.assertEqual(spec.symbol, "EURGBP")


if __name__ == "__main__":
    unittest.main()
