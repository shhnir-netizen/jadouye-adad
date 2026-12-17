"""Abstract broker adapter interface for live MT5 & deterministic paper simulation."""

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
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def ensure_connected(self) -> bool: ...

    @abstractmethod
    def get_account_state(self) -> AccountState: ...

    @abstractmethod
    def get_symbol_spec(self, symbol: str) -> SymbolSpec: ...

    @abstractmethod
    def get_quote(self, symbol: str) -> Quote: ...

    @abstractmethod
    def get_closed_candles(self, symbol: str, timeframe: str, count: int) -> List[Candle]: ...

    @abstractmethod
    def calc_pip_value_per_lot(self, symbol: str, ref_price: float, pip_size: float) -> float: ...

    @abstractmethod
    def get_open_positions(self, symbol: Optional[str], magic: int) -> List[BrokerPosition]: ...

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
    ) -> OrderResult: ...

    @abstractmethod
    def modify_position_sltp(
        self,
        position: BrokerPosition,
        new_sl: float,
        new_tp: float,
    ) -> OrderResult: ...

    @abstractmethod
    def close_position(
        self,
        position: BrokerPosition,
        max_slippage_points: int,
        comment: str,
    ) -> OrderResult: ...

    @abstractmethod
    def get_closed_deal(self, position_ticket: int, open_time_hint: datetime) -> Optional[ClosedDeal]: ...
