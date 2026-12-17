"""Deterministic execution engine uniting broker, strategy, risk, news & state."""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from brokers.base import BrokerAdapter
from config import BotConfig
from models import Side
from news_filter import NewsFilter
from notifier import TelegramNotifier
from risk import add_trading_days, check_account_risk_gates, compute_lot_size
from state_store import StateStore
from strategy import evaluate_h1_signal, evaluate_signal

LOGGER = logging.getLogger("eurgbp_bot")


def configure_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    file_handler = RotatingFileHandler(
        log_dir / "bot.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)


def _append_jsonl(log_dir: Path, event_type: str, payload: dict) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "event": event_type,
        "data": payload,
    }
    with (log_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


class SingleInstanceLock:
    """Prevents two bot processes from accidentally trading the same account."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._acquired = False

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            self._acquired = True
        except FileExistsError as exc:
            raise RuntimeError(
                f"Another bot instance appears to be running (lock exists: {self.lock_path}). "
                "Stop the existing process or remove the stale lockfile manually."
            ) from exc

    def release(self) -> None:
        if self._acquired and self.lock_path.exists():
            try:
                self.lock_path.unlink()
            except OSError:
                pass
        self._acquired = False


class TradingEngine:
    """Core single-threaded deterministic trading engine."""

    def __init__(
        self,
        cfg: BotConfig,
        broker: BrokerAdapter,
        store: StateStore,
        news_filter: NewsFilter,
        notifier: Optional[TelegramNotifier] = None,
    ) -> None:
        self.cfg = cfg
        self.broker = broker
        self.store = store
        self.news_filter = news_filter
        self.notifier = notifier or TelegramNotifier()
        self._stop_requested = False

    def request_stop(self) -> None:
        self._stop_requested = True

    def reconcile_positions(self, now_utc: datetime) -> None:
        """Reconcile broker open positions with durable SQLite state."""
        broker_positions = self.broker.get_open_positions(self.cfg.symbol, self.cfg.magic_number)
        broker_by_ticket = {p.ticket: p for p in broker_positions}

        # Detect positions recorded in SQLite that have since closed on broker
        for row in self.store.list_active_positions():
            ticket = int(row["ticket"])
            if ticket not in broker_by_ticket:
                open_dt = datetime.fromisoformat(row["open_time_utc"]).astimezone(timezone.utc)
                deal = self.broker.get_closed_deal(ticket, open_dt)
                self.store.remove_active_position(ticket)
                if deal is not None:
                    inserted = self.store.record_closed_deal(deal)
                    if inserted:
                        self._on_trade_closed(deal.profit_net, deal.position_ticket, deal.exit_reason, now_utc)
                else:
                    LOGGER.warning(
                        "Position %d disappeared from broker but deal history not yet ready.", ticket
                    )
                    self.store.log_event(
                        "position_closed_history_missing", {"ticket": ticket}, now_utc
                    )

        # Adopt orphan positions opened by this magic number (e.g. after crash/restart)
        for p in broker_positions:
            if self.store.get_active_position(p.ticket) is None:
                LOGGER.warning("Adopting orphan open position ticket=%d (%s %s)", p.ticket, p.side.value, p.volume)
                # Anchor last_counted_bar to the bar BEFORE the bar in which the trade opened,
                # so the candle that closes after entry counts as bar #1 of Time-Stop.
                open_utc = p.open_time.astimezone(timezone.utc)
                tf_minutes = 60 if self.cfg.strategy_preset.timeframe == "H1" else 15
                open_bar_floor = datetime(
                    open_utc.year,
                    open_utc.month,
                    open_utc.day,
                    open_utc.hour,
                    (open_utc.minute // tf_minutes) * tf_minutes,
                    tzinfo=timezone.utc,
                )
                self.store.register_active_position(
                    ticket=p.ticket,
                    symbol=p.symbol,
                    side=p.side.value,
                    volume=p.volume,
                    open_price=p.open_price,
                    sl=p.sl,
                    tp=p.tp,
                    open_time_utc=p.open_time,
                    open_bar_utc=open_bar_floor - timedelta(minutes=tf_minutes),
                    max_bars_held=self.cfg.strategy_preset.max_bars_held,
                )
                self.notifier.send(
                    f"[EURGBP Bot] Orphan position adopted: #{p.ticket} {p.side.value} {p.volume} lots"
                )

    def _on_trade_closed(
        self, profit_net: float, ticket: int, exit_reason: str, now_utc: datetime
    ) -> None:
        if profit_net < 0:
            losses = self.store.get_consecutive_losses() + 1
            self.store.set_consecutive_losses(losses)
            if losses >= self.cfg.risk_profile.max_consecutive_losses:
                until = add_trading_days(now_utc, self.cfg.risk_profile.cooldown_trading_days)
                self.store.set_cooldown_until(until)
                msg = (
                    f"[CIRCUIT BREAKER] {losses} consecutive losses reached. "
                    f"Trading paused until {until.isoformat()}."
                )
                LOGGER.warning(msg)
                self.notifier.send(msg)
                self.store.log_event(
                    "circuit_breaker_triggered",
                    {"consecutive_losses": losses, "cooldown_until": until.isoformat()},
                    now_utc,
                )
        else:
            self.store.set_consecutive_losses(0)

        msg = (
            f"[CLOSED] #{ticket} reason={exit_reason} net_pnl={profit_net:+.2f} "
            f"consec_losses={self.store.get_consecutive_losses()}"
        )
        LOGGER.info(msg)
        self.notifier.send(msg)
        _append_jsonl(
            self.cfg.log_dir,
            "trade_closed",
            {"ticket": ticket, "exit_reason": exit_reason, "profit_net": round(profit_net, 2)},
        )

    def _flatten_all_positions(self, reason: str, now_utc: datetime) -> None:
        positions = self.broker.get_open_positions(self.cfg.symbol, self.cfg.magic_number)
        for pos in positions:
            res = self.broker.close_position(pos, self.cfg.max_slippage_points, reason)
            LOGGER.warning("Flatten ticket=%d success=%s msg=%s", pos.ticket, res.success, res.message)
            self.notifier.send(
                f"[FLATTEN] #{pos.ticket} reason={reason} success={res.success} ({res.message})"
            )
            if res.success:
                self.reconcile_positions(now_utc)

    def step_once(self, now_utc: Optional[datetime] = None) -> str:
        """Execute one deterministic poll cycle. Returns a short status code."""
        now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if not self.broker.ensure_connected():
            self.notifier.send("[ALERT] Broker connection lost and reconnect failed.")
            return "disconnected"

        # Operator manual emergency flatten file
        if self.cfg.flatten_file.exists():
            self._flatten_all_positions("flatten_file", now)
            return "flattened"

        # Reconcile broker & SQLite
        self.reconcile_positions(now)

        # Fetch strictly closed candles matching the active strategy timeframe
        tf = self.cfg.strategy_preset.timeframe
        if tf == "H1":
            primary_closed = self.broker.get_closed_candles(self.cfg.symbol, "H1", 200)
            h4_closed = []
            if not primary_closed:
                return "no_candles"
        else:
            primary_closed = self.broker.get_closed_candles(self.cfg.symbol, "M15", 250)
            h4_closed = self.broker.get_closed_candles(self.cfg.symbol, "H4", 200)
            if not primary_closed or not h4_closed:
                return "no_candles"

        latest_bar = primary_closed[-1].timestamp
        last_evaluated = self.store.get_last_evaluated_bar(tf)
        if last_evaluated is not None and latest_bar <= last_evaluated:
            return "waiting_next_bar"

        # Mark bar evaluated early after managing time-stops so we never double-process a bar
        self.store.set_last_evaluated_bar(latest_bar, tf)

        # Manage open positions (Time-Stop) before evaluating any new entry
        open_positions = self.broker.get_open_positions(self.cfg.symbol, self.cfg.magic_number)
        if open_positions:
            for pos in open_positions:
                bars_held = self.store.increment_bars_held(pos.ticket, latest_bar)
                meta = self.store.get_active_position(pos.ticket)
                max_bars = int(meta["max_bars_held"]) if meta else self.cfg.strategy_preset.max_bars_held
                if bars_held >= max_bars:
                    LOGGER.info(
                        "Time-Stop hit for ticket=%d (%d/%d %s bars). Closing at market.",
                        pos.ticket,
                        bars_held,
                        max_bars,
                        tf,
                    )
                    res = self.broker.close_position(pos, self.cfg.max_slippage_points, "time_stop")
                    if res.success:
                        self.reconcile_positions(now)
                    else:
                        self.notifier.send(
                            f"[CRITICAL] Time-Stop close failed for #{pos.ticket}: {res.message}"
                        )
            return "managing_open_position"

        # Manual kill-switch file blocks NEW entries while continuing management above
        if self.cfg.kill_switch_file.exists():
            self.store.log_event("paused_kill_switch_file", {"bar": latest_bar.isoformat(), "tf": tf}, now)
            return "paused_kill_switch"

        # Account & risk gates
        acct = self.broker.get_account_state()
        day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
        week_start = day_start - timedelta(days=day_start.weekday())
        day_key = f"day:{day_start.date().isoformat()}"
        week_key = f"week:{week_start.date().isoformat()}"
        daily_start_eq = self.store.get_or_create_period_equity(day_key, acct.equity, now)
        weekly_start_eq = self.store.get_or_create_period_equity(week_key, acct.equity, now)

        trades_today, _ = self.store.trades_and_pnl_since(day_start)
        daily_pnl = self.store.pnl_closed_since(day_start)
        weekly_pnl = self.store.pnl_closed_since(week_start)
        cooldown_until = self.store.get_cooldown_until()

        risk_ok, risk_reason = check_account_risk_gates(
            cfg=self.cfg,
            account=acct,
            trades_today=trades_today,
            daily_realized_pnl=daily_pnl,
            daily_start_equity=daily_start_eq,
            weekly_realized_pnl=weekly_pnl,
            weekly_start_equity=weekly_start_eq,
            cooldown_until=cooldown_until,
            now_utc=now,
        )
        if not risk_ok:
            self.store.log_event("risk_gate_blocked", {"reason": risk_reason, "bar": latest_bar.isoformat(), "tf": tf}, now)
            LOGGER.info("Risk gate blocked bar %s: %s", latest_bar.isoformat(), risk_reason)
            return f"blocked:{risk_reason}"

        # Evaluate quantitative formula on closed bar
        spec = self.broker.get_symbol_spec(self.cfg.symbol)
        quote = self.broker.get_quote(self.cfg.symbol)
        spread_pips = quote.spread_pips(spec.pip_size)

        if tf == "H1":
            sig = evaluate_h1_signal(
                cfg=self.cfg,
                h1_closed=primary_closed,
                pip_size=spec.pip_size,
                spread_pips=spread_pips,
                news_filter=self.news_filter,
                now_utc=now,
            )
        else:
            sig = evaluate_signal(
                cfg=self.cfg,
                m15_closed=primary_closed,
                h4_closed=h4_closed,
                pip_size=spec.pip_size,
                spread_pips=spread_pips,
                news_filter=self.news_filter,
                now_utc=now,
            )
        self.store.log_signal(sig)
        _append_jsonl(
            self.cfg.log_dir,
            "signal",
            {
                "bar": sig.bar_time.isoformat(),
                "allowed": sig.allowed,
                "side": sig.side.value if sig.side else None,
                "buy": sig.score_buy,
                "sell": sig.score_sell,
                "reasons": sig.kill_switch_reasons,
            },
        )

        if not sig.allowed or sig.side is None:
            return "no_signal"

        # Compute exact position size from live equity & broker pip value
        ref_entry = quote.ask if sig.side == Side.BUY else quote.bid
        pip_value = self.broker.calc_pip_value_per_lot(self.cfg.symbol, ref_entry, spec.pip_size)
        lots, size_reason = compute_lot_size(
            equity=acct.equity,
            risk_pct=self.cfg.risk_profile.risk_per_trade_pct,
            sl_pips=sig.sl_pips,
            pip_value_per_lot=pip_value,
            spec=spec,
        )
        if lots <= 0:
            LOGGER.warning("Signal skipped due to sizing: %s", size_reason)
            self.store.log_event("sizing_blocked", {"reason": size_reason}, now)
            return f"sizing_blocked:{size_reason}"

        if sig.side == Side.BUY:
            sl_price = ref_entry - sig.sl_pips * spec.pip_size
            tp_price = ref_entry + sig.tp_pips * spec.pip_size
        else:
            sl_price = ref_entry + sig.sl_pips * spec.pip_size
            tp_price = ref_entry - sig.tp_pips * spec.pip_size

        comment = f"ZREG_{self.cfg.strategy_mode.value.upper()}"
        order = self.broker.open_market_order(
            symbol=self.cfg.symbol,
            side=sig.side,
            volume=lots,
            sl=sl_price,
            tp=tp_price,
            magic=self.cfg.magic_number,
            comment=comment,
            max_slippage_points=self.cfg.max_slippage_points,
        )
        self.store.log_event(
            "order_submitted",
            {
                "side": sig.side.value,
                "lots": lots,
                "sl": sl_price,
                "tp": tp_price,
                "success": order.success,
                "retcode": order.retcode,
                "message": order.message,
                "ticket": order.ticket,
                "fill_price": order.fill_price,
            },
            now,
        )
        if not order.success or order.ticket is None:
            msg = f"[ORDER FAILED] {sig.side.value} {lots} lots ret={order.retcode} msg={order.message}"
            LOGGER.error(msg)
            self.notifier.send(msg)
            return "order_failed"

        self.store.register_active_position(
            ticket=order.ticket,
            symbol=self.cfg.symbol,
            side=sig.side.value,
            volume=order.fill_volume or lots,
            open_price=order.fill_price or ref_entry,
            sl=order.sl_attached or sl_price,
            tp=order.tp_attached or tp_price,
            open_time_utc=now,
            open_bar_utc=latest_bar,
            max_bars_held=sig.max_bars_held,
        )
        msg = (
            f"[OPENED] #{order.ticket} {self.cfg.symbol} {sig.side.value} {lots} lots "
            f"@ {order.fill_price or ref_entry:.5f} | SL={sig.sl_pips:.1f}p TP={sig.tp_pips:.1f}p "
            f"| mode={self.cfg.strategy_mode.value} risk={self.cfg.risk_profile.risk_per_trade_pct}%"
        )
        LOGGER.info(msg)
        self.notifier.send(msg)
        return "order_opened"

    def run_forever(self) -> None:
        lock = SingleInstanceLock(self.cfg.lock_file)
        lock.acquire()

        def _handle_sig(signum: int, _frame: object) -> None:
            LOGGER.info("Signal %d received; shutting down gracefully...", signum)
            self.request_stop()

        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)

        try:
            self.broker.connect()
            if self.news_filter.is_stale(datetime.now(timezone.utc)):
                warn = (
                    f"[WARNING] Economic calendar may be stale "
                    f"(coverage_end_date={self.news_filter.last_covered_date}). Update it before live trading!"
                )
                LOGGER.warning(warn)
                self.notifier.send(warn)

            start_msg = (
                f"[STARTED] EUR/GBP Bot | exec={self.cfg.execution_mode.value} "
                f"| strategy={self.cfg.strategy_mode.value} | risk={self.cfg.risk_profile.name.value} "
                f"({self.cfg.risk_profile.risk_per_trade_pct}%)"
            )
            LOGGER.info(start_msg)
            self.notifier.send(start_msg)

            while not self._stop_requested:
                try:
                    self.step_once()
                except Exception as exc:
                    LOGGER.exception("Unhandled error in polling cycle: %s", exc)
                    self.notifier.send(f"[ERROR] Bot loop error: {exc}")
                for _ in range(max(1, self.cfg.poll_interval_seconds)):
                    if self._stop_requested:
                        break
                    time.sleep(1.0)
        finally:
            self.broker.disconnect()
            lock.release()
            LOGGER.info("Bot stopped cleanly.")
