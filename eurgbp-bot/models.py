"""Core typed data models for the EUR/GBP quantitative trading bot."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class ExecutionMode(str, Enum):
    PAPER = "paper"
    MT5_DEMO = "mt5_demo"
    LIVE = "live"


class StrategyMode(str, Enum):
    MODE_A = "mode_a"
    MODE_B = "mode_b"
    CALIBRATED = "calibrated"
    CALIBRATED_WIDE = "calibrated_wide"
    H1_MR = "h1_mr"
    H1_RSI2 = "h1_rsi2"


class RiskProfileName(str, Enum):
    CONSERVATIVE = "conservative"
    STANDARD = "standard"
    MODERATE = "moderate"


@dataclass(frozen=True)
class Candle:
    """Single OHLC candle normalized to UTC timestamp."""

    timestamp: datetime  # timezone-aware UTC bar open time
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def upper_wick(self) -> float:
        return self.high - max(self.open, self.close)

    @property
    def lower_wick(self) -> float:
        return min(self.open, self.close) - self.low

    @property
    def bar_range(self) -> float:
        return self.high - self.low


@dataclass(frozen=True)
class Quote:
    """Latest executable bid/ask quote normalized to UTC."""

    timestamp: datetime
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    def spread_pips(self, pip_size: float) -> float:
        return (self.ask - self.bid) / pip_size


@dataclass(frozen=True)
class SymbolSpec:
    """Broker symbol specifications required for safe sizing & order checks."""

    symbol: str
    digits: int
    point: float
    pip_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    contract_size: float
    trade_stops_level_points: int = 0
    trade_freeze_level_points: int = 0
    filling_mode_mask: int = 0
    trade_execution_mode: int = 2  # SYMBOL_TRADE_EXECUTION_MARKET


@dataclass(frozen=True)
class AccountState:
    """Account snapshot in account currency."""

    balance: float
    equity: float
    currency: str
    free_margin: float
    is_demo: bool
    trade_allowed: bool = True
    login: Optional[int] = None
    server: str = ""


@dataclass(frozen=True)
class BrokerPosition:
    """Open position currently tracked on the broker/paper ledger."""

    ticket: int
    symbol: str
    side: Side
    volume: float
    open_price: float
    sl: float
    tp: float
    open_time: datetime
    magic: int
    comment: str = ""
    current_profit: float = 0.0


@dataclass(frozen=True)
class ClosedDeal:
    """Closed trade result retrieved from broker history or paper simulation."""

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
    exit_reason: str = "broker"

    @property
    def profit_net(self) -> float:
        return self.profit_gross + self.commission + self.swap


@dataclass(frozen=True)
class OrderResult:
    """Normalized broker order/modify/close outcome."""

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
    """Complete auditable evaluation of a closed M15 candle."""

    bar_time: datetime
    allowed: bool
    side: Optional[Side]
    score_buy: int
    score_sell: int
    kill_switch_reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    entry_ref_price: float = 0.0
    tp_pips: float = 0.0
    sl_pips: float = 0.0
    max_bars_held: int = 16
    note: str = ""
