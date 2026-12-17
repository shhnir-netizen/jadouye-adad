"""Production MetaTrader 5 Python API adapter (Windows VPS / Wine).

Highlights:
- Lazy imports MetaTrader5 so tests and paper mode run smoothly on Linux/CI.
- Correctly maps SYMBOL_FILLING_MODE bitmask to ENUM_ORDER_TYPE_FILLING enum.
- Enforces hard Demo-only lock when EXECUTION_MODE=mt5_demo.
- Verifies live SL/TP attachment after fill; retries SLTP attach or emergency closes.
- Aggregates IN+OUT deal commissions/swaps when reconciling closed positions.
- Handles broker server timezone offset cleanly -> normalized UTC timestamps.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, List, Optional

from brokers.base import BrokerAdapter
from config import LIVE_ACK_PHRASE, BotConfig
from models import (
    AccountState,
    BrokerPosition,
    Candle,
    ClosedDeal,
    ExecutionMode,
    OrderResult,
    Quote,
    Side,
    SymbolSpec,
)

LOGGER = logging.getLogger(__name__)

# Standard MQL5 constants (used when MT5 module is mocked or absent in unit tests)
SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2
SYMBOL_TRADE_EXECUTION_MARKET = 2

ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2

ACCOUNT_TRADE_MODE_DEMO = 0

TRADE_ACTION_DEAL = 1
TRADE_ACTION_SLTP = 6
ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
ORDER_TIME_GTC = 0

TRADE_RETCODE_REQUOTE = 10004
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_DONE_PARTIAL = 10010
TRADE_RETCODE_NO_PRICES = 10021
TRADE_RETCODE_TOO_MANY_REQUESTS = 10024
TRADE_RETCODE_FROZEN = 10029
TRADE_RETCODE_CONNECTION = 10031

RETRYABLE_RETCODES = {
    TRADE_RETCODE_REQUOTE,
    TRADE_RETCODE_NO_PRICES,
    TRADE_RETCODE_TOO_MANY_REQUESTS,
    TRADE_RETCODE_CONNECTION,
}


def resolve_filling_mode(filling_mode_mask: int, trade_execution_mode: int) -> Optional[int]:
    """Map MT5 SYMBOL_FILLING_MODE bitmask to ENUM_ORDER_TYPE_FILLING.

    Note: FOK bit is 1 -> enum 0; IOC bit is 2 -> enum 1.
    Under Market Execution, ORDER_FILLING_RETURN is prohibited by MQL5.
    """
    if filling_mode_mask & SYMBOL_FILLING_FOK:
        return ORDER_FILLING_FOK
    if filling_mode_mask & SYMBOL_FILLING_IOC:
        return ORDER_FILLING_IOC
    if trade_execution_mode == SYMBOL_TRADE_EXECUTION_MARKET:
        return None
    return ORDER_FILLING_RETURN


def round_price(price: float, digits: int) -> float:
    quant = Decimal("1").scaleb(-digits)
    return float(Decimal(str(price)).quantize(quant, rounding=ROUND_HALF_UP))


def validate_stops(
    side: Side,
    entry_price: float,
    sl: float,
    tp: float,
    spec: SymbolSpec,
) -> Optional[str]:
    """Validate SL/TP direction and broker minimum stops_level."""
    min_dist = max(spec.trade_stops_level_points, 1) * spec.point
    if side == Side.BUY:
        if sl >= entry_price or tp <= entry_price:
            return f"invalid_buy_stops(entry={entry_price}, sl={sl}, tp={tp})"
        if (entry_price - sl) < min_dist:
            return f"sl_too_close({entry_price - sl:.6f}<{min_dist:.6f})"
        if (tp - entry_price) < min_dist:
            return f"tp_too_close({tp - entry_price:.6f}<{min_dist:.6f})"
    else:
        if sl <= entry_price or tp >= entry_price:
            return f"invalid_sell_stops(entry={entry_price}, sl={sl}, tp={tp})"
        if (sl - entry_price) < min_dist:
            return f"sl_too_close({sl - entry_price:.6f}<{min_dist:.6f})"
        if (entry_price - tp) < min_dist:
            return f"tp_too_close({entry_price - tp:.6f}<{min_dist:.6f})"
    return None


def detect_server_offset_seconds(tick_time_sec: int, now_epoch_sec: float, config_offset: str) -> int:
    """Resolve MT5 broker server clock offset relative to UTC (in seconds)."""
    if config_offset.lower() != "auto":
        return int(round(float(config_offset) * 3600.0))
    diff = tick_time_sec - now_epoch_sec
    # If tick is stale (e.g. weekend closed > 12h old), fall back to 0 offset safely
    if abs(diff) > 15 * 3600:
        return 0
    # Round to nearest 15 minutes (900 seconds)
    return int(round(diff / 900.0) * 900)


class MT5Broker(BrokerAdapter):
    """Direct MetaTrader 5 API broker implementation."""

    def __init__(self, cfg: BotConfig, mt5_module: Any = None) -> None:
        self.cfg = cfg
        self._mt5 = mt5_module
        self._connected = False
        self._cached_offset_sec: Optional[int] = None

    def _load_mt5(self) -> Any:
        if self._mt5 is None:
            try:
                import MetaTrader5 as mt5  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "MetaTrader5 package is not installed. Run on Windows x64: "
                    "pip install -r requirements-mt5.txt"
                ) from exc
            self._mt5 = mt5
        return self._mt5

    def _ensure_symbol_visible(self, symbol: str) -> None:
        """Avoid redundant symbol_select() IPC calls when symbol is already visible."""
        mt5 = self._load_mt5()
        info = mt5.symbol_info(symbol)
        if info is not None and bool(getattr(info, "visible", False)):
            return
        if not mt5.symbol_select(symbol, True):
            err = mt5.last_error()
            # Re-check visibility in case select reported a transient buffer/memory error
            info_after = mt5.symbol_info(symbol)
            if info_after is not None and bool(getattr(info_after, "visible", False)):
                LOGGER.warning(
                    "symbol_select(%s, True) returned False (%s), but symbol is already visible.",
                    symbol,
                    err,
                )
                return
            raise RuntimeError(
                f"Failed to select symbol '{symbol}' in Market Watch: {err}"
            )

    def connect(self) -> None:
        mt5 = self._load_mt5()
        init_kwargs: dict[str, Any] = {}
        if self.cfg.mt5_terminal_path:
            init_kwargs["path"] = self.cfg.mt5_terminal_path
        if self.cfg.mt5_login is not None:
            init_kwargs["login"] = self.cfg.mt5_login
            init_kwargs["password"] = self.cfg.mt5_password
            init_kwargs["server"] = self.cfg.mt5_server

        if not mt5.initialize(**init_kwargs):
            raise RuntimeError(f"MT5 initialize() failed: {mt5.last_error()}")

        acct = mt5.account_info()
        term = mt5.terminal_info()
        if acct is None or term is None:
            raise RuntimeError(f"MT5 account/terminal info unavailable: {mt5.last_error()}")

        is_demo = getattr(acct, "trade_mode", -1) == ACCOUNT_TRADE_MODE_DEMO
        if self.cfg.execution_mode == ExecutionMode.MT5_DEMO and not is_demo:
            mt5.shutdown()
            raise RuntimeError(
                "SAFETY BLOCK: EXECUTION_MODE=mt5_demo refused to run on a non-DEMO account "
                f"(login={acct.login}, server={acct.server}, trade_mode={acct.trade_mode})."
            )
        if self.cfg.execution_mode == ExecutionMode.LIVE and self.cfg.live_trading_ack != LIVE_ACK_PHRASE:
            mt5.shutdown()
            raise RuntimeError("SAFETY BLOCK: LIVE_TRADING_ACK missing for live MT5 mode.")

        self._ensure_symbol_visible(self.cfg.symbol)

        if not getattr(term, "trade_allowed", False):
            LOGGER.warning("MT5 Algo Trading button is currently OFF; orders will be blocked by terminal.")
        if not getattr(acct, "trade_allowed", False):
            LOGGER.warning("MT5 account trade_allowed=False; check investor password or broker permissions.")

        self._connected = True
        LOGGER.info(
            "Connected to MT5 login=%s server=%s demo=%s currency=%s balance=%.2f",
            acct.login,
            acct.server,
            is_demo,
            acct.currency,
            acct.balance,
        )

    def disconnect(self) -> None:
        if self._mt5 is not None and self._connected:
            try:
                self._mt5.shutdown()
            except Exception as exc:
                LOGGER.warning("MT5 shutdown warning: %s", exc)
        self._connected = False

    def ensure_connected(self) -> bool:
        mt5 = self._load_mt5()
        term = mt5.terminal_info()
        if term is not None and getattr(term, "connected", False):
            return True
        LOGGER.warning("MT5 connection lost; attempting reconnect...")
        for attempt in range(1, 4):
            try:
                self.disconnect()
                time.sleep(min(2**attempt, 10))
                self.connect()
                return True
            except Exception as exc:
                LOGGER.error("MT5 reconnect attempt %d failed: %s", attempt, exc)
        return False

    def _assert_mode_safety(self, acct: Any) -> Optional[str]:
        is_demo = getattr(acct, "trade_mode", -1) == ACCOUNT_TRADE_MODE_DEMO
        if self.cfg.execution_mode == ExecutionMode.MT5_DEMO and not is_demo:
            return "safety_block_non_demo_account"
        if self.cfg.execution_mode == ExecutionMode.LIVE and self.cfg.live_trading_ack != LIVE_ACK_PHRASE:
            return "safety_block_missing_live_ack"
        return None

    def _server_offset_sec(self, symbol: str) -> int:
        if self.cfg.mt5_server_utc_offset.lower() != "auto":
            return int(round(float(self.cfg.mt5_server_utc_offset) * 3600.0))
        mt5 = self._load_mt5()
        tick = mt5.symbol_info_tick(symbol)
        if tick is not None and getattr(tick, "time", 0) > 0:
            diff = tick.time - time.time()
            if abs(diff) <= 15 * 3600:
                offset = int(round(diff / 900.0) * 900)
                self._cached_offset_sec = offset
                return offset
        return self._cached_offset_sec or 0

    def _server_ts_to_utc(self, server_ts: int, offset_sec: int) -> datetime:
        return datetime.fromtimestamp(server_ts - offset_sec, tz=timezone.utc)

    def get_account_state(self) -> AccountState:
        mt5 = self._load_mt5()
        acct = mt5.account_info()
        term = mt5.terminal_info()
        if acct is None:
            raise RuntimeError(f"MT5 account_info() returned None: {mt5.last_error()}")
        is_demo = getattr(acct, "trade_mode", -1) == ACCOUNT_TRADE_MODE_DEMO
        trade_ok = bool(getattr(acct, "trade_allowed", False)) and bool(
            getattr(term, "trade_allowed", True) if term is not None else True
        )
        return AccountState(
            balance=float(acct.balance),
            equity=float(acct.equity),
            currency=str(acct.currency),
            free_margin=float(acct.margin_free),
            is_demo=is_demo,
            trade_allowed=trade_ok,
            login=int(acct.login),
            server=str(acct.server),
        )

    def get_symbol_spec(self, symbol: str) -> SymbolSpec:
        mt5 = self._load_mt5()
        self._ensure_symbol_visible(symbol)
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"symbol_info({symbol}) returned None: {mt5.last_error()}")
        digits = int(info.digits)
        point = float(info.point)
        if point <= 0 or info.volume_min <= 0 or info.volume_step <= 0:
            raise RuntimeError(f"Invalid symbol spec received for {symbol}")
        pip_size = point * 10.0 if digits in (3, 5) else point
        return SymbolSpec(
            symbol=symbol,
            digits=digits,
            point=point,
            pip_size=pip_size,
            volume_min=float(info.volume_min),
            volume_max=float(info.volume_max),
            volume_step=float(info.volume_step),
            contract_size=float(info.trade_contract_size),
            trade_stops_level_points=int(getattr(info, "trade_stops_level", 0)),
            trade_freeze_level_points=int(getattr(info, "trade_freeze_level", 0)),
            filling_mode_mask=int(getattr(info, "filling_mode", 0)),
            trade_execution_mode=int(getattr(info, "trade_exemode", SYMBOL_TRADE_EXECUTION_MARKET)),
        )

    def get_quote(self, symbol: str) -> Quote:
        mt5 = self._load_mt5()
        tick = mt5.symbol_info_tick(symbol)
        if tick is None or tick.bid <= 0 or tick.ask <= 0:
            raise RuntimeError(f"Invalid tick for {symbol}: {mt5.last_error()}")
        offset_sec = self._server_offset_sec(symbol)
        return Quote(
            timestamp=self._server_ts_to_utc(int(tick.time), offset_sec),
            bid=float(tick.bid),
            ask=float(tick.ask),
        )

    def get_closed_candles(self, symbol: str, timeframe: str, count: int) -> List[Candle]:
        mt5 = self._load_mt5()
        tf_map = {
            "M15": getattr(mt5, "TIMEFRAME_M15", 15),
            "H1": getattr(mt5, "TIMEFRAME_H1", 16385),
            "H4": getattr(mt5, "TIMEFRAME_H4", 16388),
        }
        if timeframe not in tf_map:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        # start_pos=1 skips the currently forming candle (index 0) -> strictly CLOSED bars only!
        rates = mt5.copy_rates_from_pos(symbol, tf_map[timeframe], 1, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"copy_rates_from_pos({symbol}, {timeframe}) failed: {mt5.last_error()}")
        offset_sec = self._server_offset_sec(symbol)
        candles = [
            Candle(
                timestamp=self._server_ts_to_utc(int(r["time"]), offset_sec),
                open=float(r["open"]),
                high=float(r["high"]),
                low=float(r["low"]),
                close=float(r["close"]),
                volume=float(r["tick_volume"]) if "tick_volume" in r.dtype.names else 0.0,
            )
            for r in rates
        ]
        candles.sort(key=lambda c: c.timestamp)
        return candles

    def calc_pip_value_per_lot(self, symbol: str, ref_price: float, pip_size: float) -> float:
        mt5 = self._load_mt5()
        order_buy = getattr(mt5, "ORDER_TYPE_BUY", ORDER_TYPE_BUY)
        profit = mt5.order_calc_profit(order_buy, symbol, 1.0, ref_price, ref_price + pip_size)
        if profit is not None and abs(float(profit)) > 0:
            return abs(float(profit))
        info = mt5.symbol_info(symbol)
        if info is not None:
            tick_size = float(getattr(info, "trade_tick_size", 0.0))
            tick_val = float(getattr(info, "trade_tick_value_loss", 0.0)) or float(
                getattr(info, "trade_tick_value", 0.0)
            )
            if tick_size > 0 and tick_val > 0:
                return tick_val * (pip_size / tick_size)
        return 0.0

    def get_open_positions(self, symbol: str, magic: int) -> List[BrokerPosition]:
        mt5 = self._load_mt5()
        raw_positions = mt5.positions_get(symbol=symbol)
        if raw_positions is None:
            return []
        offset_sec = self._server_offset_sec(symbol)
        out: List[BrokerPosition] = []
        for p in raw_positions:
            if int(p.magic) != magic:
                continue
            side = Side.BUY if int(p.type) == ORDER_TYPE_BUY else Side.SELL
            out.append(
                BrokerPosition(
                    ticket=int(p.ticket),
                    symbol=str(p.symbol),
                    side=side,
                    volume=float(p.volume),
                    open_price=float(p.price_open),
                    sl=float(p.sl),
                    tp=float(p.tp),
                    open_time=self._server_ts_to_utc(int(p.time), offset_sec),
                    magic=int(p.magic),
                    comment=str(getattr(p, "comment", "")),
                    current_profit=float(getattr(p, "profit", 0.0)),
                )
            )
        return out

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
        mt5 = self._load_mt5()
        acct = mt5.account_info()
        if acct is None:
            return OrderResult(False, -1, "account_info_unavailable")
        safety_err = self._assert_mode_safety(acct)
        if safety_err is not None:
            return OrderResult(False, -1, safety_err)

        spec = self.get_symbol_spec(symbol)
        filling = resolve_filling_mode(spec.filling_mode_mask, spec.trade_execution_mode)
        if filling is None:
            return OrderResult(
                False,
                10030,
                f"MT5_INVALID_FILLING(mask={spec.filling_mode_mask}, exec={spec.trade_execution_mode})",
            )

        quote = self.get_quote(symbol)
        price = quote.ask if side == Side.BUY else quote.bid
        sl_r = round_price(sl, spec.digits)
        tp_r = round_price(tp, spec.digits)

        stop_err = validate_stops(side, price, sl_r, tp_r, spec)
        if stop_err is not None:
            return OrderResult(False, 10016, stop_err)

        request = {
            "action": getattr(mt5, "TRADE_ACTION_DEAL", TRADE_ACTION_DEAL),
            "symbol": symbol,
            "volume": float(volume),
            "type": (
                getattr(mt5, "ORDER_TYPE_BUY", ORDER_TYPE_BUY)
                if side == Side.BUY
                else getattr(mt5, "ORDER_TYPE_SELL", ORDER_TYPE_SELL)
            ),
            "price": price,
            "sl": sl_r,
            "tp": tp_r,
            "deviation": int(max_slippage_points),
            "magic": int(magic),
            "comment": comment[:31],
            "type_time": getattr(mt5, "ORDER_TIME_GTC", ORDER_TIME_GTC),
            "type_filling": filling,
        }

        last_res: Any = None
        for attempt in range(1, 4):
            last_res = mt5.order_send(request)
            if last_res is None:
                return OrderResult(False, -1, f"order_send returned None: {mt5.last_error()}")
            code = int(last_res.retcode)
            if code in (TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL):
                ticket = int(getattr(last_res, "order", 0) or getattr(last_res, "deal", 0))
                fill_price = float(getattr(last_res, "price", price) or price)
                fill_vol = float(getattr(last_res, "volume", volume) or volume)
                # Confirm actual SL/TP attached on broker side!
                verified_ticket, sl_ok, tp_ok = self._verify_or_attach_stops(
                    symbol, magic, ticket, sl_r, tp_r, filling, max_slippage_points
                )
                if not sl_ok or not tp_ok:
                    LOGGER.critical(
                        "EMERGENCY CLOSE: Position %s missing SL/TP after retries!", verified_ticket
                    )
                    self._emergency_close(symbol, side, fill_vol, verified_ticket, magic, max_slippage_points, filling)
                    return OrderResult(
                        False,
                        -2,
                        "emergency_closed_unprotected_position",
                        ticket=verified_ticket,
                        fill_price=fill_price,
                        fill_volume=fill_vol,
                    )
                return OrderResult(
                    True,
                    code,
                    str(getattr(last_res, "comment", "ok")),
                    ticket=verified_ticket,
                    fill_price=fill_price,
                    fill_volume=fill_vol,
                    sl_attached=sl_r,
                    tp_attached=tp_r,
                )
            if code in RETRYABLE_RETCODES and attempt < 3:
                LOGGER.warning("Order retcode=%d (%s), retry %d/3", code, last_res.comment, attempt)
                time.sleep(0.5 * attempt)
                q_retry = self.get_quote(symbol)
                request["price"] = q_retry.ask if side == Side.BUY else q_retry.bid
                continue
            return OrderResult(False, code, str(getattr(last_res, "comment", f"retcode={code}")))

        return OrderResult(False, -1, f"order_failed_after_retries: {last_res}")

    def _verify_or_attach_stops(
        self,
        symbol: str,
        magic: int,
        ticket_hint: int,
        sl: float,
        tp: float,
        filling: int,
        max_slippage_points: int,
    ) -> tuple[int, bool, bool]:
        mt5 = self._load_mt5()
        time.sleep(0.15)
        positions = self.get_open_positions(symbol, magic)
        pos = next((p for p in positions if p.ticket == ticket_hint), None)
        if pos is None and len(positions) == 1:
            pos = positions[0]
        if pos is None:
            # Position may have immediately hit SL/TP or broker index lag; report ticket_hint as unverified
            return ticket_hint, False, False

        if pos.sl > 0 and pos.tp > 0:
            return pos.ticket, True, True

        for attempt in range(1, 4):
            mod_req = {
                "action": getattr(mt5, "TRADE_ACTION_SLTP", TRADE_ACTION_SLTP),
                "symbol": symbol,
                "position": pos.ticket,
                "sl": sl,
                "tp": tp,
                "magic": magic,
            }
            res = mt5.order_send(mod_req)
            if res is not None and int(res.retcode) == TRADE_RETCODE_DONE:
                return pos.ticket, True, True
            LOGGER.warning("SLTP attach retry %d/3 failed for ticket %d: %s", attempt, pos.ticket, res)
            time.sleep(0.3 * attempt)
        return pos.ticket, False, False

    def _emergency_close(
        self,
        symbol: str,
        side: Side,
        volume: float,
        ticket: int,
        magic: int,
        max_slippage_points: int,
        filling: int,
    ) -> None:
        mt5 = self._load_mt5()
        opp_type = ORDER_TYPE_SELL if side == Side.BUY else ORDER_TYPE_BUY
        quote = self.get_quote(symbol)
        price = quote.bid if side == Side.BUY else quote.ask
        req = {
            "action": getattr(mt5, "TRADE_ACTION_DEAL", TRADE_ACTION_DEAL),
            "symbol": symbol,
            "position": ticket,
            "volume": volume,
            "type": opp_type,
            "price": price,
            "deviation": max(max_slippage_points * 2, 30),
            "magic": magic,
            "comment": "EMERGENCY_NO_SLTP",
            "type_time": getattr(mt5, "ORDER_TIME_GTC", ORDER_TIME_GTC),
            "type_filling": filling,
        }
        res = mt5.order_send(req)
        LOGGER.critical("Emergency close result for ticket %d: %s", ticket, res)

    def close_position(
        self,
        position: BrokerPosition,
        max_slippage_points: int,
        comment: str,
    ) -> OrderResult:
        mt5 = self._load_mt5()
        spec = self.get_symbol_spec(position.symbol)
        filling = resolve_filling_mode(spec.filling_mode_mask, spec.trade_execution_mode)
        if filling is None:
            return OrderResult(False, 10030, "MT5_INVALID_FILLING_ON_CLOSE")

        opp_type = (
            getattr(mt5, "ORDER_TYPE_SELL", ORDER_TYPE_SELL)
            if position.side == Side.BUY
            else getattr(mt5, "ORDER_TYPE_BUY", ORDER_TYPE_BUY)
        )

        for attempt in range(1, 4):
            quote = self.get_quote(position.symbol)
            price = quote.bid if position.side == Side.BUY else quote.ask
            req = {
                "action": getattr(mt5, "TRADE_ACTION_DEAL", TRADE_ACTION_DEAL),
                "symbol": position.symbol,
                "position": position.ticket,
                "volume": float(position.volume),
                "type": opp_type,
                "price": price,
                "deviation": int(max_slippage_points),
                "magic": position.magic,
                "comment": comment[:31],
                "type_time": getattr(mt5, "ORDER_TIME_GTC", ORDER_TIME_GTC),
                "type_filling": filling,
            }
            res = mt5.order_send(req)
            if res is None:
                return OrderResult(False, -1, f"close order_send returned None: {mt5.last_error()}")
            code = int(res.retcode)
            if code in (TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL):
                return OrderResult(
                    True,
                    code,
                    str(getattr(res, "comment", "closed")),
                    ticket=position.ticket,
                    fill_price=float(getattr(res, "price", price) or price),
                    fill_volume=float(getattr(res, "volume", position.volume) or position.volume),
                )
            if code in RETRYABLE_RETCODES and attempt < 3:
                LOGGER.warning("Close retcode=%d, retry %d/3", code, attempt)
                time.sleep(0.5 * attempt)
                continue
            return OrderResult(False, code, str(getattr(res, "comment", f"retcode={code}")))

        return OrderResult(False, -1, "close_failed_after_retries")

    def get_closed_deal(self, position_ticket: int, open_time_hint: datetime) -> Optional[ClosedDeal]:
        mt5 = self._load_mt5()
        deals = mt5.history_deals_get(position=position_ticket)
        if not deals:
            return None
        offset_sec = self._server_offset_sec(self.cfg.symbol)
        profit_gross = 0.0
        commission = 0.0
        swap = 0.0
        in_deal = None
        out_deal = None
        for d in deals:
            profit_gross += float(getattr(d, "profit", 0.0))
            commission += float(getattr(d, "commission", 0.0))
            swap += float(getattr(d, "swap", 0.0))
            entry_flag = int(getattr(d, "entry", -1))
            if entry_flag == 0:  # DEAL_ENTRY_IN
                in_deal = d
            elif entry_flag in (1, 2):  # DEAL_ENTRY_OUT / INOUT
                out_deal = d
        if out_deal is None:
            return None
        open_price = float(in_deal.price) if in_deal is not None else float(out_deal.price)
        side = Side.BUY if (in_deal is not None and int(in_deal.type) == ORDER_TYPE_BUY) else Side.SELL
        if in_deal is None:
            # OUT deal type is opposite of position side
            side = Side.SELL if int(out_deal.type) == ORDER_TYPE_BUY else Side.BUY
        open_dt = (
            self._server_ts_to_utc(int(in_deal.time), offset_sec)
            if in_deal is not None
            else open_time_hint
        )
        close_dt = self._server_ts_to_utc(int(out_deal.time), offset_sec)
        return ClosedDeal(
            ticket=int(out_deal.ticket),
            position_ticket=position_ticket,
            symbol=str(out_deal.symbol),
            side=side,
            volume=float(out_deal.volume),
            open_price=open_price,
            close_price=float(out_deal.price),
            sl=0.0,
            tp=0.0,
            open_time=open_dt,
            close_time=close_dt,
            profit_gross=profit_gross,
            commission=commission,
            swap=swap,
            exit_reason=str(getattr(out_deal, "comment", "broker")),
        )
