"""MetaTrader 5 live/demo Windows broker adapter with institutional safety checks.

Features:
- Bitmask -> enum conversion for SYMBOL_FILLING_MODE (prevents retcode 10030).
- _ensure_symbol_visible skips symbol_select when already visible (avoids MT5 -3 errors).
- Mandatory Demo enforcement when EXECUTION_MODE=mt5_demo.
- Mandatory SL validation (TP=0.0 permitted for uncapped trailing-exit trend trades).
- Post-fill SL/TP verification with 3x retry + emergency close if unprotected.
- Live trailing-stop modification via TRADE_ACTION_SLTP with stop-level validation.
- Multi-symbol pip value via order_calc_profit() with tick-value fallback.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from brokers.base import BrokerAdapter
from config import BotConfig
from instruments import infer_pip_size_from_digits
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

SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2
ORDER_FILLING_FOK = 0
ORDER_FILLING_IOC = 1
ORDER_FILLING_RETURN = 2
SYMBOL_TRADE_EXECUTION_MARKET = 2
ACCOUNT_TRADE_MODE_DEMO = 0
TRADE_ACTION_DEAL = 1
TRADE_ACTION_SLTP = 6
ORDER_TYPE_BUY = 0
ORDER_TYPE_SELL = 1
ORDER_TIME_GTC = 0
TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_DONE_PARTIAL = 10010
TRADE_RETCODE_NO_CHANGES = 10025
RETRYABLE_RETCODES = {10004, 10020, 10021, 10031}


def resolve_filling_mode(filling_mask: int, execution_mode: int) -> Optional[int]:
    if filling_mask & SYMBOL_FILLING_FOK:
        return ORDER_FILLING_FOK
    if filling_mask & SYMBOL_FILLING_IOC:
        return ORDER_FILLING_IOC
    if execution_mode != SYMBOL_TRADE_EXECUTION_MARKET:
        return ORDER_FILLING_RETURN
    return None


def round_price(price: float, digits: int) -> float:
    return round(price, digits)


def validate_stops(
    side: Side,
    entry_price: float,
    sl: float,
    tp: float,
    spec: SymbolSpec,
    allow_no_tp: bool = True,
) -> Optional[str]:
    min_dist = max(spec.trade_stops_level_points, 1) * spec.point
    if sl <= 0:
        return "sl_must_be_positive"
    if tp < 0 or (tp == 0 and not allow_no_tp):
        return "invalid_tp"
    if side == Side.BUY:
        if entry_price - sl < min_dist:
            return f"buy_sl_too_close({entry_price - sl:.6f}<{min_dist:.6f})"
        if tp > 0 and tp - entry_price < min_dist:
            return f"buy_tp_too_close({tp - entry_price:.6f}<{min_dist:.6f})"
    else:
        if sl - entry_price < min_dist:
            return f"sell_sl_too_close({sl - entry_price:.6f}<{min_dist:.6f})"
        if tp > 0 and entry_price - tp < min_dist:
            return f"sell_tp_too_close({entry_price - tp:.6f}<{min_dist:.6f})"
    return None


class MT5Broker(BrokerAdapter):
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
                    "MetaTrader5 package not installed. On Windows run scripts\\install_windows.bat."
                ) from exc
            self._mt5 = mt5
        return self._mt5

    def _ensure_symbol_visible(self, symbol: str) -> Any:
        mt5 = self._load_mt5()
        info = mt5.symbol_info(symbol)
        if info is not None and bool(getattr(info, "visible", False)):
            return info
        if not mt5.symbol_select(symbol, True):
            if info is None:
                raise RuntimeError(f"symbol_select({symbol}) failed: {mt5.last_error()}")
            LOGGER.warning("symbol_select(%s) returned False (%s); using existing symbol_info", symbol, mt5.last_error())
            return info
        refreshed = mt5.symbol_info(symbol)
        if refreshed is None:
            raise RuntimeError(f"symbol_info({symbol}) returned None after symbol_select")
        return refreshed

    def _assert_mode_safety(self, acct_info: Any) -> Optional[str]:
        trade_mode = int(getattr(acct_info, "trade_mode", -1))
        if self.cfg.execution_mode == ExecutionMode.MT5_DEMO and trade_mode != ACCOUNT_TRADE_MODE_DEMO:
            return f"SAFETY_BLOCK: EXECUTION_MODE=mt5_demo refused non-demo account (trade_mode={trade_mode})."
        return None

    def connect(self) -> None:
        mt5 = self._load_mt5()
        kwargs: Dict[str, Any] = {}
        if self.cfg.mt5_terminal_path:
            kwargs["path"] = self.cfg.mt5_terminal_path
        if self.cfg.mt5_login is not None:
            kwargs["login"] = self.cfg.mt5_login
            kwargs["password"] = self.cfg.mt5_password
            kwargs["server"] = self.cfg.mt5_server
        if not mt5.initialize(**kwargs):
            raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
        acct = mt5.account_info()
        if acct is None:
            mt5.shutdown()
            raise RuntimeError(f"MT5 account_info() returned None: {mt5.last_error()}")
        err = self._assert_mode_safety(acct)
        if err:
            mt5.shutdown()
            raise RuntimeError(err)
        self._connected = True
        self._cached_offset_sec = None

    def disconnect(self) -> None:
        if self._mt5 is not None and self._connected:
            self._mt5.shutdown()
        self._connected = False

    def ensure_connected(self) -> bool:
        if not self._connected:
            try:
                self.connect()
                return True
            except Exception as exc:
                LOGGER.error("MT5 reconnect failed: %s", exc)
                return False
        mt5 = self._load_mt5()
        if mt5.terminal_info() is None:
            self._connected = False
            return self.ensure_connected()
        return True

    def _server_offset_sec(self, symbol: str) -> int:
        if self.cfg.mt5_server_utc_offset.lower() != "auto":
            return int(round(float(self.cfg.mt5_server_utc_offset) * 3600))
        if self._cached_offset_sec is not None:
            return self._cached_offset_sec
        mt5 = self._load_mt5()
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return 0
        now_epoch = time.time()
        raw_diff = float(tick.time) - now_epoch
        offset_hours = round(raw_diff / 3600.0)
        self._cached_offset_sec = int(offset_hours * 3600)
        return self._cached_offset_sec

    @staticmethod
    def _server_ts_to_utc(server_epoch: int, offset_sec: int) -> datetime:
        return datetime.fromtimestamp(server_epoch - offset_sec, tz=timezone.utc)

    def get_account_state(self) -> AccountState:
        mt5 = self._load_mt5()
        acct = mt5.account_info()
        if acct is None:
            raise RuntimeError("MT5 account_info() unavailable")
        err = self._assert_mode_safety(acct)
        if err:
            raise RuntimeError(err)
        ti = mt5.terminal_info()
        term_allowed = bool(getattr(ti, "trade_allowed", True)) if ti is not None else False
        return AccountState(
            balance=float(acct.balance),
            equity=float(acct.equity),
            currency=str(acct.currency),
            free_margin=float(acct.margin_free),
            is_demo=(int(acct.trade_mode) == ACCOUNT_TRADE_MODE_DEMO),
            trade_allowed=bool(acct.trade_allowed) and term_allowed,
            login=int(acct.login),
            server=str(acct.server),
        )

    def get_symbol_spec(self, symbol: str) -> SymbolSpec:
        info = self._ensure_symbol_visible(symbol)
        digits = int(info.digits)
        point = float(info.point)
        return SymbolSpec(
            symbol=symbol,
            digits=digits,
            point=point,
            pip_size=infer_pip_size_from_digits(symbol, digits),
            volume_min=float(info.volume_min),
            volume_max=float(info.volume_max),
            volume_step=float(info.volume_step),
            contract_size=float(info.trade_contract_size),
            trade_stops_level_points=int(getattr(info, "trade_stops_level", 0) or 0),
            filling_mode_mask=int(getattr(info, "filling_mode", 0) or 0),
            trade_execution_mode=int(getattr(info, "trade_exemode", SYMBOL_TRADE_EXECUTION_MARKET)),
        )

    def get_quote(self, symbol: str) -> Quote:
        mt5 = self._load_mt5()
        self._ensure_symbol_visible(symbol)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"symbol_info_tick({symbol}) returned None")
        offset = self._server_offset_sec(symbol)
        return Quote(
            timestamp=self._server_ts_to_utc(int(tick.time), offset),
            bid=float(tick.bid),
            ask=float(tick.ask),
        )

    def get_closed_candles(self, symbol: str, timeframe: str, count: int) -> List[Candle]:
        mt5 = self._load_mt5()
        self._ensure_symbol_visible(symbol)
        tf_map = {
            "M15": getattr(mt5, "TIMEFRAME_M15", 15),
            "H1": getattr(mt5, "TIMEFRAME_H1", 16385),
            "H4": getattr(mt5, "TIMEFRAME_H4", 16388),
        }
        if timeframe not in tf_map:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        # start_pos=1 strictly excludes the currently forming candle!
        rates = mt5.copy_rates_from_pos(symbol, tf_map[timeframe], 1, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"copy_rates_from_pos({symbol}, {timeframe}, {count}) failed: {mt5.last_error()}")
        offset = self._server_offset_sec(symbol)
        candles = [
            Candle(
                timestamp=self._server_ts_to_utc(int(r["time"]), offset),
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
            ts = float(getattr(info, "trade_tick_size", 0.0))
            tv = float(getattr(info, "trade_tick_value_loss", 0.0)) or float(getattr(info, "trade_tick_value", 0.0))
            if ts > 0 and tv > 0:
                return tv * (pip_size / ts)
        return 0.0

    def get_open_positions(self, symbol: Optional[str], magic: int) -> List[BrokerPosition]:
        mt5 = self._load_mt5()
        raw = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
        if raw is None:
            return []
        out: List[BrokerPosition] = []
        for p in raw:
            if int(p.magic) != magic:
                continue
            sym = str(p.symbol)
            offset = self._server_offset_sec(sym)
            side = Side.BUY if int(p.type) == ORDER_TYPE_BUY else Side.SELL
            out.append(
                BrokerPosition(
                    ticket=int(p.ticket),
                    symbol=sym,
                    side=side,
                    volume=float(p.volume),
                    open_price=float(p.price_open),
                    sl=float(p.sl),
                    tp=float(p.tp),
                    open_time=self._server_ts_to_utc(int(p.time), offset),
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
        err = self._assert_mode_safety(acct)
        if err:
            return OrderResult(False, -1, err)

        spec = self.get_symbol_spec(symbol)
        filling = resolve_filling_mode(spec.filling_mode_mask, spec.trade_execution_mode)
        if filling is None:
            return OrderResult(False, 10030, f"MT5_INVALID_FILLING(mask={spec.filling_mode_mask})")

        quote = self.get_quote(symbol)
        price = quote.ask if side == Side.BUY else quote.bid
        sl_r = round_price(sl, spec.digits)
        tp_r = round_price(tp, spec.digits) if tp > 0 else 0.0
        stop_err = validate_stops(side, price, sl_r, tp_r, spec, allow_no_tp=True)
        if stop_err:
            return OrderResult(False, 10016, stop_err)

        request: Dict[str, Any] = {
            "action": getattr(mt5, "TRADE_ACTION_DEAL", TRADE_ACTION_DEAL),
            "symbol": symbol,
            "volume": float(volume),
            "type": getattr(mt5, "ORDER_TYPE_BUY", ORDER_TYPE_BUY) if side == Side.BUY else getattr(mt5, "ORDER_TYPE_SELL", ORDER_TYPE_SELL),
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
                fill_px = float(getattr(last_res, "price", price) or price)
                fill_vol = float(getattr(last_res, "volume", volume) or volume)
                vt, sl_ok = self._verify_or_attach_sl(symbol, magic, ticket, sl_r, tp_r)
                if not sl_ok:
                    LOGGER.critical("EMERGENCY CLOSE: %s #%s missing mandatory SL!", symbol, vt)
                    self._emergency_close(symbol, side, fill_vol, vt, magic, max_slippage_points, filling)
                    return OrderResult(False, -2, "emergency_closed_missing_sl", ticket=vt, fill_price=fill_px, fill_volume=fill_vol)
                return OrderResult(True, code, str(getattr(last_res, "comment", "ok")), ticket=vt, fill_price=fill_px, fill_volume=fill_vol, sl_attached=sl_r, tp_attached=tp_r)
            if code in RETRYABLE_RETCODES and attempt < 3:
                time.sleep(0.5 * attempt)
                continue
            break
        return OrderResult(False, int(getattr(last_res, "retcode", -1)), str(getattr(last_res, "comment", "order_failed")))

    def _verify_or_attach_sl(self, symbol: str, magic: int, ticket: int, sl: float, tp: float):
        mt5 = self._load_mt5()
        positions = self.get_open_positions(symbol, magic)
        match = next((p for p in positions if p.ticket == ticket), positions[-1] if positions else None)
        if match is None:
            return ticket, False
        if match.sl > 0:
            return match.ticket, True
        req = {
            "action": getattr(mt5, "TRADE_ACTION_SLTP", TRADE_ACTION_SLTP),
            "symbol": symbol,
            "position": match.ticket,
            "sl": sl,
            "tp": tp,
        }
        for attempt in range(1, 4):
            res = mt5.order_send(req)
            if res is not None and int(res.retcode) in (TRADE_RETCODE_DONE, TRADE_RETCODE_NO_CHANGES):
                return match.ticket, True
            LOGGER.warning("SL attach retry %d/3 failed for #%d: %s", attempt, match.ticket, res)
            time.sleep(0.4 * attempt)
        return match.ticket, False

    def _emergency_close(
        self, symbol: str, side: Side, volume: float, ticket: int, magic: int, deviation: int, filling: int
    ) -> None:
        mt5 = self._load_mt5()
        quote = self.get_quote(symbol)
        close_type = getattr(mt5, "ORDER_TYPE_SELL", ORDER_TYPE_SELL) if side == Side.BUY else getattr(mt5, "ORDER_TYPE_BUY", ORDER_TYPE_BUY)
        close_px = quote.bid if side == Side.BUY else quote.ask
        mt5.order_send(
            {
                "action": getattr(mt5, "TRADE_ACTION_DEAL", TRADE_ACTION_DEAL),
                "symbol": symbol,
                "volume": float(volume),
                "type": close_type,
                "position": ticket,
                "price": close_px,
                "deviation": int(deviation),
                "magic": int(magic),
                "comment": "EMERG_CLOSE",
                "type_time": getattr(mt5, "ORDER_TIME_GTC", ORDER_TIME_GTC),
                "type_filling": filling,
            }
        )

    def modify_position_sltp(self, position: BrokerPosition, new_sl: float, new_tp: float) -> OrderResult:
        mt5 = self._load_mt5()
        acct = mt5.account_info()
        if acct is None:
            return OrderResult(False, -1, "account_info_unavailable")
        err = self._assert_mode_safety(acct)
        if err:
            return OrderResult(False, -1, err)
        spec = self.get_symbol_spec(position.symbol)
        quote = self.get_quote(position.symbol)
        cur_px = quote.bid if position.side == Side.BUY else quote.ask
        sl_r = round_price(new_sl, spec.digits)
        tp_r = round_price(new_tp, spec.digits) if new_tp > 0 else 0.0
        stop_err = validate_stops(position.side, cur_px, sl_r, tp_r, spec, allow_no_tp=True)
        if stop_err:
            return OrderResult(False, 10016, stop_err)
        req = {
            "action": getattr(mt5, "TRADE_ACTION_SLTP", TRADE_ACTION_SLTP),
            "symbol": position.symbol,
            "position": position.ticket,
            "sl": sl_r,
            "tp": tp_r,
        }
        for attempt in range(1, 3):
            res = mt5.order_send(req)
            if res is not None and int(res.retcode) in (TRADE_RETCODE_DONE, TRADE_RETCODE_NO_CHANGES):
                return OrderResult(True, int(res.retcode), str(getattr(res, "comment", "ok")), ticket=position.ticket, sl_attached=sl_r, tp_attached=tp_r)
            if res is not None and int(res.retcode) in RETRYABLE_RETCODES and attempt < 2:
                time.sleep(0.4)
                continue
            return OrderResult(False, int(getattr(res, "retcode", -1)), str(getattr(res, "comment", "sltp_failed")))
        return OrderResult(False, -1, "sltp_failed")

    def close_position(self, position: BrokerPosition, max_slippage_points: int, comment: str) -> OrderResult:
        mt5 = self._load_mt5()
        spec = self.get_symbol_spec(position.symbol)
        filling = resolve_filling_mode(spec.filling_mode_mask, spec.trade_execution_mode)
        if filling is None:
            return OrderResult(False, 10030, "MT5_INVALID_FILLING")
        quote = self.get_quote(position.symbol)
        close_type = getattr(mt5, "ORDER_TYPE_SELL", ORDER_TYPE_SELL) if position.side == Side.BUY else getattr(mt5, "ORDER_TYPE_BUY", ORDER_TYPE_BUY)
        close_px = quote.bid if position.side == Side.BUY else quote.ask
        res = mt5.order_send(
            {
                "action": getattr(mt5, "TRADE_ACTION_DEAL", TRADE_ACTION_DEAL),
                "symbol": position.symbol,
                "volume": float(position.volume),
                "type": close_type,
                "position": position.ticket,
                "price": close_px,
                "deviation": int(max_slippage_points),
                "magic": int(position.magic),
                "comment": comment[:31],
                "type_time": getattr(mt5, "ORDER_TIME_GTC", ORDER_TIME_GTC),
                "type_filling": filling,
            }
        )
        if res is None:
            return OrderResult(False, -1, f"close returned None: {mt5.last_error()}")
        code = int(res.retcode)
        ok = code in (TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL)
        return OrderResult(ok, code, str(getattr(res, "comment", "")), ticket=position.ticket, fill_price=float(getattr(res, "price", close_px) or close_px), fill_volume=float(getattr(res, "volume", position.volume) or position.volume))

    def get_closed_deal(self, position_ticket: int, open_time_hint: datetime) -> Optional[ClosedDeal]:
        mt5 = self._load_mt5()
        start = open_time_hint - timedelta(days=2)
        end = datetime.now(timezone.utc) + timedelta(days=2)
        deals = mt5.history_deals_get(start, end)
        if not deals:
            return None
        pos_deals = [d for d in deals if int(getattr(d, "position_id", 0)) == position_ticket]
        if not pos_deals:
            return None
        entries = [d for d in pos_deals if int(getattr(d, "entry", -1)) == 0]
        exits = [d for d in pos_deals if int(getattr(d, "entry", -1)) in (1, 2, 3)]
        if not exits:
            return None
        in_d = entries[0] if entries else pos_deals[0]
        out_d = exits[-1]
        sym = str(out_d.symbol)
        offset = self._server_offset_sec(sym)
        side = Side.BUY if int(in_d.type) == ORDER_TYPE_BUY else Side.SELL
        # Sum commission + swap across BOTH entry and exit legs!
        total_comm = sum(float(getattr(d, "commission", 0.0)) for d in pos_deals)
        total_swap = sum(float(getattr(d, "swap", 0.0)) for d in pos_deals)
        total_gross = sum(float(getattr(d, "profit", 0.0)) for d in exits)
        reason_code = int(getattr(out_d, "reason", -1))
        reason_map = {4: "sl", 5: "tp"}
        return ClosedDeal(
            ticket=int(out_d.ticket),
            position_ticket=position_ticket,
            symbol=sym,
            side=side,
            volume=float(out_d.volume),
            open_price=float(in_d.price),
            close_price=float(out_d.price),
            sl=0.0,
            tp=0.0,
            open_time=self._server_ts_to_utc(int(in_d.time), offset),
            close_time=self._server_ts_to_utc(int(out_d.time), offset),
            profit_gross=total_gross,
            commission=total_comm,
            swap=total_swap,
            exit_reason=reason_map.get(reason_code, f"exit_{reason_code}"),
        )
