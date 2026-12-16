"""Abstract BrokerAdapter contract so strategy/engine stay broker-independent."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import List, Optional

from models import (
    AccountState,
    BrokerPosition,
    Candle,
    ClosedDeal,
    OrderResult,
    Quote,
    Side,
    SymbolSpec,
)


class BrokerAdapter(ABC):
    @abstractmethod
    def connect(self) -> None:
        """Initialize connection and validate permissions/safety locks."""

    @abstractmethod
    def disconnect(self) -> None:
        """Release broker resources cleanly."""

    @abstractmethod
    def ensure_connected(self) -> bool:
        """Verify health and attempt reconnect if needed."""

    @abstractmethod
    def get_account_state(self) -> AccountState:
        """Fetch latest balance/equity/margin/permissions."""

    @abstractmethod
    def get_symbol_spec(self, symbol: str) -> SymbolSpec:
        """Fetch authoritative broker trading constraints for symbol."""

    @abstractmethod
    def get_quote(self, symbol: str) -> Quote:
        """Fetch latest executable bid/ask quote (UTC timestamp)."""

    @abstractmethod
    def get_closed_candles(self, symbol: str, timeframe: str, count: int) -> List[Candle]:
        """Fetch strictly CLOSED candles sorted oldest -> newest (UTC bar open time)."""

    @abstractmethod
    def calc_pip_value_per_lot(self, symbol: str, ref_price: float, pip_size: float) -> float:
        """Return value of 1 pip for 1.0 standard lot in account currency."""

    @abstractmethod
    def get_open_positions(self, symbol: str, magic: int) -> List[BrokerPosition]:
        """Return open positions belonging to this bot's magic number."""

    @abstractmethod
    def open_market_order(
        self,
        symbol: str,
        side: Side,
        volume: float,
        sl: float,
        tp: float,
        magic: int,
        comment: str,
        max_slippage_points: int,
    ) -> OrderResult:
        """Submit market order with mandatory SL/TP protection."""

    @abstractmethod
    def close_position(
        self,
        position: BrokerPosition,
        max_slippage_points: int,
        comment: str,
    ) -> OrderResult:
        """Close an open position at market."""

    @abstractmethod
    def get_closed_deal(self, position_ticket: int, open_time_hint: datetime) -> Optional[ClosedDeal]:
        """Aggregate exact realized gross PnL, commission, and swap for a closed position."""
