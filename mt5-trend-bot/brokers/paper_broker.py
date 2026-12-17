"""Multi-symbol simulation broker (strictly honors mid_price, gaps, swaps & trailing SL)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from brokers.base import BrokerAdapter
from instruments import calc_usd_pip_value_per_lot, get_instrument_profile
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


class PaperBroker(BrokerAdapter):
    """Deterministic multi-symbol paper broker for causal backtests and live dry-runs."""

    def __init__(
        self,
        initial_equity: float = 10000.0,
        account_currency: str = "USD",
        commission_pips_roundturn: float = 0.5,
        slippage_pips: float = 0.15,
        spread_overrides: Optional[Dict[str, float]] = None,
        swap_pips_per_day_overrides: Optional[Dict[str, float]] = None,
        cost_multiplier: float = 1.0,
    ) -> None:
        self.balance = initial_equity
        self.equity = initial_equity
        self.account_currency = account_currency
        self.commission_pips_roundturn = commission_pips_roundturn
        self.slippage_pips = slippage_pips
        self.spread_overrides = dict(spread_overrides or {})
        self.swap_overrides = dict(swap_pips_per_day_overrides or {})
        self.cost_multiplier = max(0.0, cost_multiplier)

        self._specs: Dict[str, SymbolSpec] = {}
        self._last_mid: Dict[str, float] = {}
        self._history: Dict[str, List[Candle]] = {}
        self._positions: Dict[int, BrokerPosition] = {}
        self._accrued_swap: Dict[int, float] = {}
        self._last_swap_date: Dict[int, date] = {}
        self._closed_deals: Dict[int, ClosedDeal] = {}
        self._next_ticket = 1000
        self._now_utc = datetime.now(timezone.utc)

    def _profile(self, symbol: str):
        return get_instrument_profile(symbol)

    def _spread_pips(self, symbol: str) -> float:
        base = self.spread_overrides.get(symbol, self._profile(symbol).default_spread_pips)
        return base * self.cost_multiplier

    def _comm_pips(self, symbol: str) -> float:
        return self.commission_pips_roundturn * self.cost_multiplier

    def _slip_pips(self, symbol: str) -> float:
        prof = self._profile(symbol)
        base = self.slippage_pips if self.slippage_pips >= 0 else prof.default_slippage_pips
        return base * self.cost_multiplier

    def _swap_pips_day(self, symbol: str) -> float:
        base = self.swap_overrides.get(symbol, self._profile(symbol).default_swap_pips_per_day)
        return base * self.cost_multiplier

    def get_symbol_spec(self, symbol: str) -> SymbolSpec:
        if symbol not in self._specs:
            p = self._profile(symbol)
            self._specs[symbol] = SymbolSpec(
                symbol=symbol,
                digits=p.digits,
                point=p.point,
                pip_size=p.pip_size,
                volume_min=0.01,
                volume_max=50.0,
                volume_step=0.01,
                contract_size=p.contract_size,
                trade_stops_level_points=10,
                filling_mode_mask=1,
                trade_execution_mode=2,
            )
        return self._specs[symbol]

    def feed_market_state(
        self,
        symbol: str,
        closed_bars: List[Candle],
        now_utc: Optional[datetime] = None,
        mid_price: Optional[float] = None,
    ) -> None:
        """Advance simulated market view. ALWAYS honors mid_price and now_utc even if closed_bars is empty."""
        self._history[symbol] = list(closed_bars)
        if mid_price is not None:
            self._last_mid[symbol] = mid_price
        elif closed_bars:
            self._last_mid[symbol] = closed_bars[-1].close
        if now_utc is not None:
            self._now_utc = now_utc
        elif closed_bars:
            self._now_utc = closed_bars[-1].timestamp

    def accrue_swap_if_new_day(self, symbol: str, bar: Candle) -> None:
        """Charge conservative negative overnight carry proxy once per UTC day crossed."""
        bar_date = bar.timestamp.astimezone(timezone.utc).date()
        spec = self.get_symbol_spec(symbol)
        swap_pips = self._swap_pips_day(symbol)
        if swap_pips <= 0:
            return
        for ticket, pos in list(self._positions.items()):
            if pos.symbol != symbol:
                continue
            last_d = self._last_swap_date.get(ticket, pos.open_time.astimezone(timezone.utc).date())
            days = (bar_date - last_d).days
            if days > 0:
                pip_val = self.calc_pip_value_per_lot(symbol, bar.open, spec.pip_size)
                # Negative carry proxy (conservative; triple-swap Wed approx absorbed into daily avg)
                self._accrued_swap[ticket] = self._accrued_swap.get(ticket, 0.0) - (swap_pips * days * pip_val * pos.volume)
                self._last_swap_date[ticket] = bar_date

    def process_bar_exits(self, symbol: str, bar: Candle) -> List[ClosedDeal]:
        """Check SL/TP fills conservatively: opening gaps first, then SL before TP."""
        spec = self.get_symbol_spec(symbol)
        pip = spec.pip_size
        half_spread = (self._spread_pips(symbol) * pip) / 2.0
        slip = self._slip_pips(symbol) * pip
        closed: List[ClosedDeal] = []

        bid_open = bar.open - half_spread
        bid_high = bar.high - half_spread
        bid_low = bar.low - half_spread
        ask_open = bar.open + half_spread
        ask_high = bar.high + half_spread
        ask_low = bar.low + half_spread

        for ticket, pos in list(self._positions.items()):
            if pos.symbol != symbol:
                continue
            exit_price: Optional[float] = None
            reason = ""
            if pos.side == Side.BUY:
                if pos.sl > 0 and bid_open <= pos.sl:
                    exit_price = bid_open - slip
                    reason = "sl_gap"
                elif pos.tp > 0 and bid_open >= pos.tp:
                    exit_price = pos.tp
                    reason = "tp"
                elif pos.sl > 0 and bid_low <= pos.sl:
                    exit_price = pos.sl - slip
                    reason = "sl"
                elif pos.tp > 0 and bid_high >= pos.tp:
                    exit_price = pos.tp
                    reason = "tp"
            else:
                if pos.sl > 0 and ask_open >= pos.sl:
                    exit_price = ask_open + slip
                    reason = "sl_gap"
                elif pos.tp > 0 and ask_open <= pos.tp:
                    exit_price = pos.tp
                    reason = "tp"
                elif pos.sl > 0 and ask_high >= pos.sl:
                    exit_price = pos.sl + slip
                    reason = "sl"
                elif pos.tp > 0 and ask_low <= pos.tp:
                    exit_price = pos.tp
                    reason = "tp"

            if exit_price is not None:
                closed.append(self._finalize_close(pos, exit_price, bar.timestamp, reason))
        return closed

    def _finalize_close(
        self, pos: BrokerPosition, close_price: float, close_time: datetime, reason: str
    ) -> ClosedDeal:
        spec = self.get_symbol_spec(pos.symbol)
        pip = spec.pip_size
        pip_val = self.calc_pip_value_per_lot(pos.symbol, close_price, pip)
        direction = 1.0 if pos.side == Side.BUY else -1.0
        pips_gained = direction * (close_price - pos.open_price) / pip
        gross = pips_gained * pip_val * pos.volume
        comm = -self._comm_pips(pos.symbol) * pip_val * pos.volume
        swap = self._accrued_swap.pop(pos.ticket, 0.0)
        self._last_swap_date.pop(pos.ticket, None)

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
            swap=swap,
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

    def get_quote(self, symbol: str) -> Quote:
        if symbol not in self._last_mid:
            raise RuntimeError(f"PaperBroker has no market price fed yet for {symbol}")
        spec = self.get_symbol_spec(symbol)
        half = (self._spread_pips(symbol) * spec.pip_size) / 2.0
        mid = self._last_mid[symbol]
        return Quote(timestamp=self._now_utc, bid=mid - half, ask=mid + half)

    def get_closed_candles(self, symbol: str, timeframe: str, count: int) -> List[Candle]:
        src = self._history.get(symbol, [])
        return src[-count:] if len(src) > count else list(src)

    def calc_pip_value_per_lot(self, symbol: str, ref_price: float, pip_size: float) -> float:
        spec = self.get_symbol_spec(symbol)
        return calc_usd_pip_value_per_lot(symbol, ref_price, spec.contract_size, pip_size)

    def get_open_positions(self, symbol: Optional[str], magic: int) -> List[BrokerPosition]:
        return [
            p for p in self._positions.values()
            if p.magic == magic and (symbol is None or p.symbol == symbol)
        ]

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
        spec = self.get_symbol_spec(symbol)
        q = self.get_quote(symbol)
        slip = self._slip_pips(symbol) * spec.pip_size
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
        self._last_swap_date[ticket] = self._now_utc.astimezone(timezone.utc).date()
        self._accrued_swap[ticket] = 0.0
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

    def modify_position_sltp(
        self, position: BrokerPosition, new_sl: float, new_tp: float
    ) -> OrderResult:
        pos = self._positions.get(position.ticket)
        if pos is None:
            return OrderResult(False, 10013, "position_not_found")
        updated = BrokerPosition(
            ticket=pos.ticket,
            symbol=pos.symbol,
            side=pos.side,
            volume=pos.volume,
            open_price=pos.open_price,
            sl=new_sl,
            tp=new_tp,
            open_time=pos.open_time,
            magic=pos.magic,
            comment=pos.comment,
            current_profit=pos.current_profit,
        )
        self._positions[pos.ticket] = updated
        return OrderResult(
            True, 10009, "paper_sltp_modified", ticket=pos.ticket, sl_attached=new_sl, tp_attached=new_tp
        )

    def close_position(
        self, position: BrokerPosition, max_slippage_points: int, comment: str
    ) -> OrderResult:
        pos = self._positions.get(position.ticket)
        if pos is None:
            return OrderResult(False, 10013, "position_not_found")
        spec = self.get_symbol_spec(position.symbol)
        q = self.get_quote(position.symbol)
        slip = self._slip_pips(position.symbol) * spec.pip_size
        close_px = (q.bid - slip) if pos.side == Side.BUY else (q.ask + slip)
        deal = self._finalize_close(pos, close_px, self._now_utc, comment or "manual_close")
        return OrderResult(
            True, 10009, "paper_closed", ticket=position.ticket, fill_price=deal.close_price, fill_volume=deal.volume
        )

    def get_closed_deal(self, position_ticket: int, open_time_hint: datetime) -> Optional[ClosedDeal]:
        return self._closed_deals.get(position_ticket)
