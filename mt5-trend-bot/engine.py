"""Multi-symbol live/demo/paper polling engine with trailing SL sync & safety locks."""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, List

from brokers.base import BrokerAdapter
from config import BotConfig
from models import Side
from notifier import TelegramNotifier
from risk import add_trading_days, check_account_risk_gates, compute_lot_size
from state_store import StateStore
from strategy import compute_trailing_stop, evaluate_signal, min_bars_required

LOGGER = logging.getLogger(__name__)


def configure_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    fh = RotatingFileHandler(log_dir / "trend_bot.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def _append_jsonl(log_dir: Path, name: str, payload: Dict[str, object]) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    p = log_dir / f"{name}.jsonl"
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, default=str) + "\n")


class SingleInstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._acquired = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            self._acquired = True
        except FileExistsError as exc:
            raise RuntimeError(f"Lock file exists ({self.path}). Is another bot instance running?") from exc

    def release(self) -> None:
        if self._acquired and self.path.exists():
            try:
                self.path.unlink()
            except OSError:
                pass
            self._acquired = False


class TradingEngine:
    def __init__(
        self,
        cfg: BotConfig,
        broker: BrokerAdapter,
        store: StateStore,
        notifier: TelegramNotifier | None = None,
    ) -> None:
        self.cfg = cfg
        self.broker = broker
        self.store = store
        self.notifier = notifier or TelegramNotifier()
        self._stop_requested = False

    def request_stop(self) -> None:
        self._stop_requested = True

    def _on_trade_closed(self, net_pnl: float, ticket: int, reason: str, now_utc: datetime) -> None:
        if net_pnl < 0:
            losses = self.store.get_consecutive_losses() + 1
            self.store.set_consecutive_losses(losses)
            if self.cfg.risk_profile.cooldown_trading_days > 0 and losses >= self.cfg.risk_profile.max_consecutive_losses:
                until = add_trading_days(now_utc, self.cfg.risk_profile.cooldown_trading_days)
                self.store.set_cooldown_until(until)
                msg = f"[CIRCUIT BREAKER] {losses} consecutive losses. Paused until {until.isoformat()}."
                LOGGER.warning(msg)
                self.notifier.send(msg)
        else:
            self.store.set_consecutive_losses(0)
        self.store.log_event("trade_closed", {"ticket": ticket, "net": round(net_pnl, 2), "reason": reason}, now_utc)

    def reconcile_positions(self, now_utc: datetime) -> None:
        open_pos = self.broker.get_open_positions(None, self.cfg.magic_number)
        open_tickets = {p.ticket for p in open_pos}
        known = self.store.all_active_positions()

        for row in known:
            tk = int(row["ticket"])
            if tk not in open_tickets:
                hint = datetime.fromisoformat(row["open_time_utc"])
                deal = self.broker.get_closed_deal(tk, hint)
                if deal is not None:
                    self.store.record_closed_deal(deal)
                    self._on_trade_closed(deal.profit_net, tk, deal.exit_reason, now_utc)
                    self.notifier.send(
                        f"[CLOSED] #{tk} {deal.symbol} {deal.side.value} net={deal.profit_net:+.2f} "
                        f"(swap={deal.swap:+.2f}, comm={deal.commission:+.2f}) reason={deal.exit_reason}"
                    )
                self.store.remove_active_position(tk)

        for p in open_pos:
            if self.store.get_active_position(p.ticket) is None:
                LOGGER.warning("Adopting orphan open position #%d (%s %s %.2f)", p.ticket, p.symbol, p.side.value, p.volume)
                self.store.register_active_position(
                    ticket=p.ticket,
                    symbol=p.symbol,
                    side=p.side.value,
                    volume=p.volume,
                    open_price=p.open_price,
                    sl=p.sl,
                    tp=p.tp,
                    open_time_utc=p.open_time,
                    open_bar_utc=p.open_time,
                )

    def flatten_all(self, now_utc: datetime) -> int:
        closed_cnt = 0
        for p in self.broker.get_open_positions(None, self.cfg.magic_number):
            res = self.broker.close_position(p, self.cfg.max_slippage_points, "FLATTEN_ALL")
            LOGGER.warning("Flatten #%d %s success=%s msg=%s", p.ticket, p.symbol, res.success, res.message)
            if res.success:
                closed_cnt += 1
        if closed_cnt > 0:
            self.reconcile_positions(now_utc)
        return closed_cnt

    def step_once(self, now_utc: datetime | None = None) -> Dict[str, str]:
        now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if not self.broker.ensure_connected():
            return {"_engine": "disconnected"}

        if self.cfg.flatten_file.exists():
            self.flatten_all(now)
            return {"_engine": "flattened"}

        self.reconcile_positions(now)
        tf = self.cfg.timeframe
        req = min_bars_required(self.cfg)
        results: Dict[str, str] = {}

        for sym in self.cfg.symbols:
            try:
                bars = self.broker.get_closed_candles(sym, tf, req + 60)
            except Exception as exc:
                LOGGER.error("Failed reading %s %s candles: %s", sym, tf, exc)
                results[sym] = "candle_error"
                continue
            if not bars:
                results[sym] = "no_bars"
                continue

            latest_bar = bars[-1].timestamp
            last_done = self.store.get_last_bar(sym, tf)
            if last_done is not None and latest_bar <= last_done:
                results[sym] = "waiting_next_bar"
                continue
            self.store.set_last_bar(sym, tf, latest_bar)

            spec = self.broker.get_symbol_spec(sym)
            sym_open = self.broker.get_open_positions(sym, self.cfg.magic_number)

            # 1. Manage trailing stops on open positions even if kill-switch pauses new entries!
            if sym_open:
                bar_obj = bars[-1]
                for pos in sym_open:
                    meta = self.store.get_active_position(pos.ticket)
                    hi_e = max(float(meta["highest_price"]) if meta else pos.open_price, bar_obj.high)
                    lo_e = min(float(meta["lowest_price"]) if meta else pos.open_price, bar_obj.low)
                    cur_sl = pos.sl
                    new_sl = compute_trailing_stop(self.cfg, pos.side, cur_sl, bars[-65:], spec.pip_size, hi_e, lo_e)
                    applied_sl = cur_sl
                    if new_sl is not None:
                        mod = self.broker.modify_position_sltp(pos, new_sl, pos.tp)
                        if mod.success:
                            applied_sl = mod.sl_attached or new_sl
                            LOGGER.info("Trailing SL updated #%d %s -> %.5f", pos.ticket, sym, applied_sl)
                        else:
                            LOGGER.warning("Trailing SL modify failed #%d %s: %s", pos.ticket, sym, mod.message)
                    self.store.update_extremes_and_sl(pos.ticket, hi_e, lo_e, applied_sl, latest_bar)
                results[sym] = "managing_open_position"
                continue

            # 2. Pause new entries if STOP_TRADING file exists
            if self.cfg.kill_switch_file.exists():
                results[sym] = "paused_kill_switch"
                continue

            # 3. Account & portfolio risk gates
            acct = self.broker.get_account_state()
            day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
            week_start = day_start - timedelta(days=day_start.weekday())
            d_eq = self.store.get_or_create_period_equity(f"day:{day_start.date().isoformat()}", acct.equity)
            w_eq = self.store.get_or_create_period_equity(f"week:{week_start.date().isoformat()}", acct.equity)
            trades_today, daily_pnl = self.store.trades_and_pnl_since(day_start)
            _, weekly_pnl = self.store.trades_and_pnl_since(week_start)
            total_open = len(self.broker.get_open_positions(None, self.cfg.magic_number))

            ok, reason = check_account_risk_gates(
                cfg=self.cfg,
                account=acct,
                open_positions_count=total_open,
                trades_today=trades_today,
                daily_realized_pnl=daily_pnl,
                daily_start_equity=d_eq,
                weekly_realized_pnl=weekly_pnl,
                weekly_start_equity=w_eq,
                cooldown_until=self.store.get_cooldown_until(),
                now_utc=now,
            )
            if not ok:
                results[sym] = f"blocked:{reason}"
                continue

            quote = self.broker.get_quote(sym)
            sig = evaluate_signal(self.cfg, sym, bars, spec.pip_size, quote.spread_pips(spec.pip_size), now_utc=now)
            self.store.log_signal(sig)
            _append_jsonl(
                self.cfg.log_dir,
                "signals",
                {"sym": sym, "bar": sig.bar_time.isoformat(), "allowed": sig.allowed, "side": sig.side.value if sig.side else None, "reasons": sig.reasons},
            )
            if not sig.allowed or sig.side is None:
                results[sym] = "no_signal"
                continue

            ref = quote.ask if sig.side == Side.BUY else quote.bid
            pip_val = self.broker.calc_pip_value_per_lot(sym, ref, spec.pip_size)
            lots, sz_reason = compute_lot_size(acct.equity, self.cfg.risk_profile.risk_per_trade_pct, sig.sl_pips, pip_val, spec)
            if lots <= 0:
                LOGGER.warning("Signal skipped %s sizing: %s", sym, sz_reason)
                results[sym] = f"sizing_blocked:{sz_reason}"
                continue

            sl_px = ref - sig.sl_pips * spec.pip_size if sig.side == Side.BUY else ref + sig.sl_pips * spec.pip_size
            tp_px = (ref + sig.tp_pips * spec.pip_size if sig.side == Side.BUY else ref - sig.tp_pips * spec.pip_size) if sig.tp_pips > 0 else 0.0
            order = self.broker.open_market_order(
                sym, sig.side, lots, sl_px, tp_px, self.cfg.magic_number, f"TREND_{self.cfg.strategy_mode.value.upper()}", self.cfg.max_slippage_points
            )
            if not order.success or order.ticket is None:
                msg = f"[ORDER FAILED] {sym} {sig.side.value} {lots} ret={order.retcode} msg={order.message}"
                LOGGER.error(msg)
                self.notifier.send(msg)
                results[sym] = "order_failed"
                continue

            fp = order.fill_price or ref
            self.store.register_active_position(
                ticket=order.ticket,
                symbol=sym,
                side=sig.side.value,
                volume=order.fill_volume or lots,
                open_price=fp,
                sl=order.sl_attached or sl_px,
                tp=order.tp_attached or tp_px,
                open_time_utc=now,
                open_bar_utc=latest_bar,
            )
            msg = f"[OPENED] #{order.ticket} {sym} {sig.side.value} {lots} lots @ {fp:.5f} | SL={sig.sl_pips:.1f}p TP={sig.tp_pips:.1f}p | {sig.note}"
            LOGGER.info(msg)
            self.notifier.send(msg)
            results[sym] = "order_opened"
        return results

    def run_forever(self) -> None:
        lock = SingleInstanceLock(self.cfg.lock_file)
        lock.acquire()

        def _handle(signum: int, _frame: object) -> None:
            LOGGER.info("Signal %d received; stopping...", signum)
            self.request_stop()

        signal.signal(signal.SIGINT, _handle)
        signal.signal(signal.SIGTERM, _handle)
        try:
            self.broker.connect()
            acct = self.broker.get_account_state()
            LOGGER.info(
                "Started mt5-trend-bot | exec=%s | strategy=%s | tf=%s | symbols=%s | risk=%s (%.2f%%) | balance=%.2f %s",
                self.cfg.execution_mode.value,
                self.cfg.strategy_mode.value,
                self.cfg.timeframe,
                ",".join(self.cfg.symbols),
                self.cfg.risk_profile.name.value,
                self.cfg.risk_profile.risk_per_trade_pct,
                acct.balance,
                acct.currency,
            )
            while not self._stop_requested:
                try:
                    self.step_once()
                except Exception as exc:
                    LOGGER.exception("Loop error: %s", exc)
                time.sleep(max(1, self.cfg.poll_interval_seconds))
        finally:
            self.broker.disconnect()
            lock.release()
