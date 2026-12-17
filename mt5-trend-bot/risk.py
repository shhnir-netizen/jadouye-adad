"""Institutional Decimal-floored position sizing & portfolio risk circuit-breakers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Optional, Tuple

from config import BotConfig
from models import AccountState, SymbolSpec


def floor_to_step(value: float, step: float) -> float:
    if value <= 0.0 or step <= 0.0:
        return 0.0
    d_val = Decimal(str(value))
    d_step = Decimal(str(step))
    steps = (d_val / d_step).to_integral_value(rounding=ROUND_DOWN)
    return float(steps * d_step)


def compute_lot_size(
    equity: float,
    risk_pct: float,
    sl_pips: float,
    pip_value_per_lot: float,
    spec: SymbolSpec,
) -> Tuple[float, str]:
    """Floor lot size strictly downward; never round above risk budget."""
    if equity <= 0:
        return 0.0, "non_positive_equity"
    if sl_pips <= 0:
        return 0.0, "non_positive_sl"
    if pip_value_per_lot <= 0:
        return 0.0, "invalid_pip_value"

    risk_money = equity * (risk_pct / 100.0)
    raw_lots = risk_money / (sl_pips * pip_value_per_lot)
    capped_lots = min(raw_lots, spec.volume_max)
    lots = floor_to_step(capped_lots, spec.volume_step)
    if lots < spec.volume_min:
        return 0.0, f"lot_below_min(raw={raw_lots:.4f}, min={spec.volume_min}, risk=${risk_money:.2f})"
    step_str = f"{Decimal(str(spec.volume_step)):f}"
    decimals = len(step_str.split(".")[1]) if "." in step_str else 0
    return round(lots, decimals), "ok"


def add_trading_days(start_utc: datetime, trading_days: int) -> datetime:
    current = start_utc.astimezone(timezone.utc)
    added = 0
    while added < trading_days:
        current += timedelta(days=1)
        if current.weekday() < 5:
            added += 1
    return current


def check_account_risk_gates(
    cfg: BotConfig,
    account: AccountState,
    open_positions_count: int,
    trades_today: int,
    daily_realized_pnl: float,
    daily_start_equity: float,
    weekly_realized_pnl: float,
    weekly_start_equity: float,
    cooldown_until: Optional[datetime],
    now_utc: datetime,
) -> Tuple[bool, str]:
    rp = cfg.risk_profile
    now = now_utc.astimezone(timezone.utc)
    if not account.trade_allowed:
        return False, "broker_trade_not_allowed"
    if open_positions_count >= cfg.max_open_positions:
        return False, f"max_open_positions_reached({open_positions_count}/{cfg.max_open_positions})"
    if cooldown_until is not None and now < cooldown_until.astimezone(timezone.utc):
        return False, f"circuit_breaker_cooldown_until_{cooldown_until.isoformat()}"
    if trades_today >= rp.max_trades_per_day:
        return False, f"max_trades_per_day_reached({trades_today}/{rp.max_trades_per_day})"
    if daily_start_equity > 0:
        dl = (-daily_realized_pnl / daily_start_equity) * 100.0
        if dl >= rp.max_daily_loss_pct:
            return False, f"daily_loss_cap({dl:.2f}%>={rp.max_daily_loss_pct:.2f}%)"
    if weekly_start_equity > 0:
        wl = (-weekly_realized_pnl / weekly_start_equity) * 100.0
        if wl >= rp.max_weekly_drawdown_pct:
            return False, f"weekly_loss_cap({wl:.2f}%>={rp.max_weekly_drawdown_pct:.2f}%)"
    return True, "ok"
