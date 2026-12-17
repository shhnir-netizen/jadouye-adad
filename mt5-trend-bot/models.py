"""Core data models for the multi-symbol H4/H1 trend & breakout MT5 bot."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional


class ExecutionMode(str, Enum):
    PAPER = "paper"
    MT5_DEMO = "mt5_demo"
    LIVE = "live"


class StrategyMode(str, Enum):
    DONCHIAN_ATR = "donchian_atr"
    EMA_PULLBACK = "ema_pullback"
    TSMOM_VOL = "tsmom_vol"
    BOLLINGER_BREAK = "bollinger_break"


class RiskProfileName(str, Enum):
    CONSERVATIVE = "conservative"
    STANDARD = "standard"
    MODERATE = "moderate"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class Candle:
    timestamp: datetime  # Bar open time in UTC
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def bar_range(self) -> float:
        return max(0.0, self.high - self.low)


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    digits: int
    point: float
    pip_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    contract_size: float
    trade_stops_level_points: int
    filling_mode_mask: int
    trade_execution_mode: int


@dataclass(frozen=True)
class Quote:
    timestamp: datetime
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    def spread_pips(self, pip_size: float) -> float:
        return (self.ask - self.bid) / pip_size if pip_size > 0 else 0.0


@dataclass(frozen=True)
class AccountState:
    balance: float
    equity: float
    currency: str
    free_margin: float
    is_demo: bool
    trade_allowed: bool
    login: int
    server: str


@dataclass(frozen=True)
class BrokerPosition:
    ticket: int
    symbol: str
    side: Side
    volume: float
    open_price: float
    sl: float
    tp: float
    open_time: datetime
    magic: int
    comment: str
    current_profit: float = 0.0


@dataclass(frozen=True)
class ClosedDeal:
    ticket: int
    position_ticket: int
    symbol: str
    side: Side
    volume: float
    open_price: float
    close_price: float
    sl: float
    tp: float
    open_time: datetime
    close_time: datetime
    profit_gross: float
    commission: float
    swap: float
    exit_reason: str

    @property
    def profit_net(self) -> float:
        return self.profit_gross + self.commission + self.swap


@dataclass(frozen=True)
class OrderResult:
    success: bool
    retcode: int
    message: str
    ticket: Optional[int] = None
    fill_price: Optional[float] = None
    fill_volume: Optional[float] = None
    sl_attached: Optional[float] = None
    tp_attached: Optional[float] = None


@dataclass(frozen=True)
class StrategySignal:
    symbol: str
    bar_time: datetime
    allowed: bool
    side: Optional[Side]
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    entry_ref_price: float = 0.0
    sl_pips: float = 0.0
    tp_pips: float = 0.0  # 0.0 means uncapped (managed via trailing stop)
    atr_value: float = 0.0
    note: str = ""
