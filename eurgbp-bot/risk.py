"""Institutional position sizing, rounding, and circuit-breaker risk engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Optional, Tuple

from config import BotConfig
from models import AccountState, SymbolSpec


def floor_to_step(value: float, step: float) -> float:
    """Floor a positive quantity strictly down to the broker's volume step."""
    if value <= 0.0 or step <= 0.0:
        return 0.0
    d_val = Decimal(str(value))
    d_step = Decimal(str(step))
    steps = (d_val / d_step).to_integral_value(rounding=ROUND_DOWN)
    return float(steps * d_step)


def pip_value_usd_per_lot(gbpusd_rate: float, contract_size: float = 100000.0, pip_size: float = 0.0001) -> float:
    """EUR/GBP pip value in USD for 1 standard lot: (contract_size * pip_size) * GBP/USD."""
    if gbpusd_rate <= 0:
        raise ValueError("gbpusd_rate must be positive")
    return (contract_size * pip_size) * gbpusd_rate


def compute_lot_size(
    equity: float,
    risk_pct: float,
    sl_pips: float,
    pip_value_per_lot: float,
    spec: SymbolSpec,
) -> Tuple[float, str]:
    """Compute conservative lot size rounded DOWN to volume_step.

    Never rounds up or bumps below volume_min above the risk budget.
    """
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
        return 0.0, (
            f"lot_below_min(raw={raw_lots:.4f}, floored={lots:.4f}, "
            f"min={spec.volume_min}, risk_money={risk_money:.2f})"
        )
    # Normalize float display decimals based on step
    step_str = f"{Decimal(str(spec.volume_step)):f}"
    decimals = len(step_str.split(".")[1]) if "." in step_str else 0
    return round(lots, decimals), "ok"


def add_trading_days(start_utc: datetime, trading_days: int) -> datetime:
    """Add N Mon-Fri trading days to a UTC timestamp."""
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
    trades_today: int,
    daily_realized_pnl: float,
    daily_start_equity: float,
    weekly_realized_pnl: float,
    weekly_start_equity: float,
    cooldown_until: Optional[datetime],
    now_utc: datetime,
) -> Tuple[bool, str]:
    """Return (allowed, reason) against daily/weekly loss caps and cooldown."""
    rp = cfg.risk_profile
    now = now_utc.astimezone(timezone.utc)

    if not account.trade_allowed:
        return False, "broker_trade_not_allowed"

    if cooldown_until is not None and now < cooldown_until.astimezone(timezone.utc):
        return False, f"circuit_breaker_cooldown_until_{cooldown_until.isoformat()}"

    if trades_today >= rp.max_trades_per_day:
        return False, f"max_trades_per_day_reached({trades_today}/{rp.max_trades_per_day})"

    if daily_start_equity > 0:
        daily_loss_pct = (-daily_realized_pnl / daily_start_equity) * 100.0
        if daily_loss_pct >= rp.max_daily_loss_pct:
            return False, f"daily_loss_cap_reached({daily_loss_pct:.2f}%>={rp.max_daily_loss_pct:.2f}%)"

    if weekly_start_equity > 0:
        weekly_loss_pct = (-weekly_realized_pnl / weekly_start_equity) * 100.0
        if weekly_loss_pct >= rp.max_weekly_drawdown_pct:
            return False, f"weekly_loss_cap_reached({weekly_loss_pct:.2f}%>={rp.max_weekly_drawdown_pct:.2f}%)"

    return True, "ok"
