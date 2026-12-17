"""Realistic paper/simulation broker for safe testing and event-driven backtesting."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

from brokers.base import BrokerAdapter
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
from risk import pip_value_usd_per_lot


def _resample_h1(m15_bars: List[Candle]) -> List[Candle]:
    """Derive closed H1 candles causally from M15 bars (dropping the latest open bucket if incomplete)."""
    if not m15_bars:
        return []
    out: List[Candle] = []
    cur = None
    o = h = l = c = v = 0.0
    for b in m15_bars:
        bk = b.timestamp.replace(minute=0, second=0, microsecond=0)
        if cur is None or bk != cur:
            if cur is not None:
                out.append(Candle(cur, o, h, l, c, v))
            cur, o, h, l, c, v = bk, b.open, b.high, b.low, b.close, b.volume
        else:
            h = max(h, b.high)
            l = min(l, b.low)
            c = b.close
            v += b.volume
    # Include the final bucket only if it closed on the :45 bar
    if cur is not None and m15_bars[-1].timestamp.minute == 45:
        out.append(Candle(cur, o, h, l, c, v))
    return out


class PaperBroker(BrokerAdapter):
    """Simulates execution with realistic spread, commission, slippage, and SL/TP hits."""

    def __init__(
        self,
        symbol: str = "EURGBP",
        initial_equity: float = 10000.0,
        account_currency: str = "USD",
        fixed_spread_pips: float = 0.3,
        commission_pips_roundturn: float = 0.5,
        slippage_pips: float = 0.1,
        gbpusd_rate: float = 1.34,
    ) -> None:
        self.symbol = symbol
        self.balance = initial_equity
        self.equity = initial_equity
        self.account_currency = account_currency
        self.fixed_spread_pips = fixed_spread_pips
        self.commission_pips_roundturn = commission_pips_roundturn
        self.slippage_pips = slippage_pips
        self.gbpusd_rate = gbpusd_rate

        self._spec = SymbolSpec(
            symbol=symbol,
            digits=5,
            point=0.00001,
            pip_size=0.0001,
            volume_min=0.01,
            volume_max=50.0,
            volume_step=0.01,
            contract_size=100000.0,
            trade_stops_level_points=10,
            filling_mode_mask=1,
            trade_execution_mode=2,
        )
        self._next_ticket = 1000
        self._positions: Dict[int, BrokerPosition] = {}
        self._closed_deals: Dict[int, ClosedDeal] = {}
        self._m15_history: List[Candle] = []
        self._h4_history: List[Candle] = []
        self._now_utc: datetime = datetime.now(timezone.utc)
        self._last_mid: float = 0.86000

    def feed_market_state(
        self,
        m15_closed: List[Candle],
        h4_closed: List[Candle],
        now_utc: Optional[datetime] = None,
        mid_price: Optional[float] = None,
    ) -> None:
        """Advance simulated market view (used by backtester and dry-run demos)."""
        self._m15_history = list(m15_closed)
        self._h4_history = list(h4_closed)
        if mid_price is not None:
            self._last_mid = mid_price
        elif m15_closed:
            self._last_mid = m15_closed[-1].close

        if now_utc is not None:
            self._now_utc = now_utc
        elif m15_closed:
            self._now_utc = m15_closed[-1].timestamp

    def process_bar_exits(self, bar: Candle) -> List[ClosedDeal]:
        """Check intra-bar SL/TP fills conservatively (SL checked first on dual-touch)."""
        pip = self._spec.pip_size
        half_spread = (self.fixed_spread_pips * pip) / 2.0
        slip = self.slippage_pips * pip
        closed: List[ClosedDeal] = []

        for ticket, pos in list(self._positions.items()):
            bid_high = bar.high - half_spread
            bid_low = bar.low - half_spread
            ask_high = bar.high + half_spread
            ask_low = bar.low + half_spread

            exit_price: Optional[float] = None
            reason = ""

            if pos.side == Side.BUY:
                # Conservative: SL tested before TP if both hit in same candle
                if bid_low <= pos.sl:
                    exit_price = pos.sl - slip
                    reason = "sl"
                elif bid_high >= pos.tp:
                    exit_price = pos.tp
                    reason = "tp"
            else:
                if ask_high >= pos.sl:
                    exit_price = pos.sl + slip
                    reason = "sl"
                elif ask_low <= pos.tp:
                    exit_price = pos.tp
                    reason = "tp"

            if exit_price is not None:
                deal = self._finalize_close(pos, exit_price, bar.timestamp, reason)
                closed.append(deal)

        return closed

    def _finalize_close(
        self, pos: BrokerPosition, close_price: float, close_time: datetime, reason: str
    ) -> ClosedDeal:
        pip = self._spec.pip_size
        pip_val = self.calc_pip_value_per_lot(pos.symbol, close_price, pip)
        direction = 1.0 if pos.side == Side.BUY else -1.0
        pips_gained = direction * (close_price - pos.open_price) / pip
        gross = pips_gained * pip_val * pos.volume
        comm = -self.commission_pips_roundturn * pip_val * pos.volume
        deal = ClosedDeal(
            ticket=self._next_ticket,
            position_ticket=pos.ticket,
            symbol=pos.symbol,
            side=pos.side,
            volume=pos.volume,
            open_price=pos.open_price,
            close_price=close_price,
            sl=pos.sl,
            tp=pos.tp,
            open_time=pos.open_time,
            close_time=close_time,
            profit_gross=gross,
            commission=comm,
            swap=0.0,
            exit_reason=reason,
        )
        self._next_ticket += 1
        self.balance += deal.profit_net
        self.equity = self.balance
        del self._positions[pos.ticket]
        self._closed_deals[pos.ticket] = deal
        return deal

    def connect(self) -> None:
        return None

    def disconnect(self) -> None:
        return None

    def ensure_connected(self) -> bool:
        return True

    def get_account_state(self) -> AccountState:
        return AccountState(
            balance=self.balance,
            equity=self.equity,
            currency=self.account_currency,
            free_margin=self.equity,
            is_demo=True,
            trade_allowed=True,
            login=0,
            server="PAPER_SIM",
        )

    def get_symbol_spec(self, symbol: str) -> SymbolSpec:
        return self._spec

    def get_quote(self, symbol: str) -> Quote:
        half = (self.fixed_spread_pips * self._spec.pip_size) / 2.0
        return Quote(timestamp=self._now_utc, bid=self._last_mid - half, ask=self._last_mid + half)

    def get_closed_candles(self, symbol: str, timeframe: str, count: int) -> List[Candle]:
        if timeframe == "M15":
            src = self._m15_history
        elif timeframe == "H4":
            src = self._h4_history
        elif timeframe == "H1":
            src = _resample_h1(self._m15_history)
        else:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        return src[-count:] if len(src) > count else list(src)

    def calc_pip_value_per_lot(self, symbol: str, ref_price: float, pip_size: float) -> float:
        if self.account_currency.upper() == "GBP":
            return self._spec.contract_size * pip_size
        return pip_value_usd_per_lot(self.gbpusd_rate, self._spec.contract_size, pip_size)

    def get_open_positions(self, symbol: str, magic: int) -> List[BrokerPosition]:
        return [p for p in self._positions.values() if p.symbol == symbol and p.magic == magic]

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
        q = self.get_quote(symbol)
        slip = self.slippage_pips * self._spec.pip_size
        fill = (q.ask + slip) if side == Side.BUY else (q.bid - slip)
        ticket = self._next_ticket
        self._next_ticket += 1
        pos = BrokerPosition(
            ticket=ticket,
            symbol=symbol,
            side=side,
            volume=volume,
            open_price=fill,
            sl=sl,
            tp=tp,
            open_time=self._now_utc,
            magic=magic,
            comment=comment,
        )
        self._positions[ticket] = pos
        return OrderResult(
            success=True,
            retcode=10009,
            message="paper_filled",
            ticket=ticket,
            fill_price=fill,
            fill_volume=volume,
            sl_attached=sl,
            tp_attached=tp,
        )

    def close_position(
        self,
        position: BrokerPosition,
        max_slippage_points: int,
        comment: str,
    ) -> OrderResult:
        pos = self._positions.get(position.ticket)
        if pos is None:
            return OrderResult(False, 10013, "position_not_found")
        q = self.get_quote(position.symbol)
        slip = self.slippage_pips * self._spec.pip_size
        close_px = (q.bid - slip) if pos.side == Side.BUY else (q.ask + slip)
        deal = self._finalize_close(pos, close_px, self._now_utc, comment or "manual_close")
        return OrderResult(
            True,
            10009,
            "paper_closed",
            ticket=position.ticket,
            fill_price=deal.close_price,
            fill_volume=deal.volume,
        )

    def get_closed_deal(self, position_ticket: int, open_time_hint: datetime) -> Optional[ClosedDeal]:
        return self._closed_deals.get(position_ticket)
