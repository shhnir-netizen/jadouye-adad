"""Event-driven backtester with strict no-lookahead H4 resampling & IS/OOS metrics."""

from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from brokers.paper_broker import PaperBroker
from config import BotConfig
from engine import TradingEngine
from models import Candle, Side
from news_filter import NewsFilter
from risk import add_trading_days, check_account_risk_gates, compute_lot_size
from state_store import StateStore
from strategy import MIN_H1_BARS, MIN_H4_BARS, MIN_M15_BARS, evaluate_h1_signal, evaluate_signal


@dataclass
class BacktestReport:
    label: str
    strategy_mode: str
    risk_profile: str
    bars_tested: int
    initial_equity: float
    final_equity: float
    net_pnl: float
    return_pct: float
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    max_drawdown_pct: float
    expectancy_usd: float
    avg_win_usd: float
    avg_loss_usd: float
    exits_by_reason: Dict[str, int]
    trades: List[Dict[str, object]]

    def format_text(self) -> str:
        pf_str = "inf" if math.isinf(self.profit_factor) else f"{self.profit_factor:.2f}"
        lines = [
            f"=== Backtest Report ({self.label}) ===",
            f"Strategy: {self.strategy_mode} | Risk: {self.risk_profile} | Bars: {self.bars_tested}",
            f"Equity: {self.initial_equity:.2f} -> {self.final_equity:.2f} ({self.return_pct:+.2f}%, net {self.net_pnl:+.2f})",
            f"Trades: {self.total_trades} (W={self.wins} / L={self.losses}) | Win Rate: {self.win_rate_pct:.2f}%",
            f"Profit Factor: {pf_str} | Max Drawdown: {self.max_drawdown_pct:.2f}%",
            f"Expectancy/Trade: {self.expectancy_usd:+.2f} | AvgWin: {self.avg_win_usd:+.2f} | AvgLoss: {self.avg_loss_usd:+.2f}",
            f"Exits: {self.exits_by_reason}",
        ]
        return "\n".join(lines)


def _h4_bucket_start(ts: datetime) -> datetime:
    t = ts.astimezone(timezone.utc)
    return datetime(t.year, t.month, t.day, (t.hour // 4) * 4, tzinfo=timezone.utc)


def resample_h1_from_m15(m15_candles: Sequence[Candle]) -> List[Candle]:
    """Resample M15 candles into closed H1 bars sorted oldest -> newest."""
    out: List[Candle] = []
    cur: Optional[datetime] = None
    o = h = l = c = v = 0.0
    for bar in m15_candles:
        t = bar.timestamp.astimezone(timezone.utc)
        bk = datetime(t.year, t.month, t.day, t.hour, tzinfo=timezone.utc)
        if cur is None or bk != cur:
            if cur is not None:
                out.append(Candle(cur, o, h, l, c, v))
            cur, o, h, l, c, v = bk, bar.open, bar.high, bar.low, bar.close, bar.volume
        else:
            h = max(h, bar.high)
            l = min(l, bar.low)
            c = bar.close
            v += bar.volume
    if cur is not None:
        out.append(Candle(cur, o, h, l, c, v))
    return out


def load_candles_csv(csv_path: Path) -> List[Candle]:
    """Load M15 OHLC candles from CSV.

    Supports columns: timestamp (ISO UTC) OR time/date+time, open, high, low, close, [volume].
    """
    candles: List[Candle] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            raw_ts = (row.get("timestamp") or row.get("time") or "").strip()
            if not raw_ts and row.get("date"):
                raw_ts = f"{row['date'].strip()} {row.get('clock', '00:00')}".strip()
            if not raw_ts:
                continue
            raw_ts = raw_ts.replace("Z", "+00:00")
            if raw_ts.isdigit():
                dt = datetime.fromtimestamp(int(raw_ts), tz=timezone.utc)
            else:
                # Handle dot-separated MT5 export dates like 2025.01.02 07:15
                normalized = raw_ts.replace(".", "-") if len(raw_ts) >= 10 and raw_ts[4] == "." else raw_ts
                dt = datetime.fromisoformat(normalized)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                else:
                    dt = dt.astimezone(timezone.utc)
            candles.append(
                Candle(
                    timestamp=dt,
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row.get("volume") or row.get("tick_volume") or 0.0),
                )
            )
    candles.sort(key=lambda c: c.timestamp)
    # Deduplicate by timestamp preserving last
    dedup: Dict[datetime, Candle] = {}
    for c in candles:
        dedup[c.timestamp] = c
    return [dedup[k] for k in sorted(dedup.keys())]


def generate_synthetic_eurgbp_m15(
    days: int = 90,
    seed: int = 42,
    start_price: float = 0.86000,
) -> List[Candle]:
    """Generate realistic mean-reverting + occasional-trend EUR/GBP M15 bars (testing ONLY)."""
    rng = random.Random(seed)
    candles: List[Candle] = []
    start = datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc)
    price = start_price
    anchor = start_price
    regime = "range"
    regime_remaining = 96 * 6

    cur = start
    end = start + timedelta(days=days)
    while cur < end:
        if cur.weekday() >= 5:
            cur += timedelta(minutes=15)
            continue

        if regime_remaining <= 0:
            if rng.random() < 0.78:
                regime = "range"
                anchor = price
                regime_remaining = rng.randint(96 * 5, 96 * 12)
            else:
                regime = rng.choice(["trend_up", "trend_down"])
                regime_remaining = rng.randint(48, 96 * 2)
        regime_remaining -= 1

        # London session has slightly higher volatility than Asian session
        hour = cur.hour
        vol = 0.00042 if 7 <= hour < 17 else 0.00024
        if regime == "range":
            pull = (anchor - price) * 0.045
            shock = rng.gauss(0.0, vol)
            delta = pull + shock
        elif regime == "trend_up":
            delta = 0.00018 + rng.gauss(0.0, vol * 1.35)
        else:
            delta = -0.00018 + rng.gauss(0.0, vol * 1.35)

        o = price
        c = round(max(0.75, min(0.98, o + delta)), 5)
        wick_up = abs(rng.gauss(0.0, vol * 0.65))
        wick_dn = abs(rng.gauss(0.0, vol * 0.65))
        h = round(max(o, c) + wick_up, 5)
        l = round(min(o, c) - wick_dn, 5)
        candles.append(Candle(timestamp=cur, open=o, high=h, low=l, close=c, volume=float(rng.randint(80, 900))))
        price = c
        cur += timedelta(minutes=15)
    return candles


def save_candles_csv(candles: Sequence[Candle], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for c in candles:
            writer.writerow([c.timestamp.isoformat(), c.open, c.high, c.low, c.close, c.volume])


def run_backtest(
    cfg: BotConfig,
    m15_candles: Sequence[Candle],
    news_filter: Optional[NewsFilter] = None,
    gbpusd_rate: float = 1.34,
    label: str = "FULL",
    start_bar_index: int = 0,
) -> BacktestReport:
    """Run strictly causal bar-by-bar simulation using the exact live strategy & risk rules.

    Open entries fill at the NEXT bar open (+ spread + slippage), preventing same-bar fill bias.
    """
    broker = PaperBroker(
        symbol=cfg.symbol,
        initial_equity=cfg.paper_initial_equity,
        account_currency=cfg.paper_account_currency,
        fixed_spread_pips=cfg.paper_fixed_spread_pips,
        commission_pips_roundturn=cfg.commission_pips_roundturn,
        slippage_pips=cfg.paper_slippage_pips,
        gbpusd_rate=gbpusd_rate,
    )
    spec = broker.get_symbol_spec(cfg.symbol)
    nf = news_filter or NewsFilter(events=[], blackout_minutes=cfg.news_blackout_minutes)

    h4_closed: List[Candle] = []
    cur_h4_bucket: Optional[datetime] = None
    cur_h4_open = cur_h4_high = cur_h4_low = cur_h4_close = cur_h4_vol = 0.0

    pending_entry: Optional[Tuple[Side, float, float, float, int]] = None  # side, lots, sl_pips, tp_pips, max_bars
    bars_held = 0
    max_bars_for_open = cfg.strategy_preset.max_bars_held

    trades: List[Dict[str, object]] = []
    exits_by_reason: Dict[str, int] = {}
    peak_equity = cfg.paper_initial_equity
    max_dd_pct = 0.0

    consecutive_losses = 0
    cooldown_until: Optional[datetime] = None
    day_anchor_eq: Dict[str, float] = {}
    week_anchor_eq: Dict[str, float] = {}
    trades_by_day: Dict[str, int] = {}
    pnl_by_day: Dict[str, float] = {}
    pnl_by_week: Dict[str, float] = {}

    def _record_deal(deal_obj: object) -> None:
        nonlocal consecutive_losses, cooldown_until, peak_equity, max_dd_pct
        net = float(deal_obj.profit_net)  # type: ignore[attr-defined]
        reason = str(deal_obj.exit_reason)  # type: ignore[attr-defined]
        close_dt: datetime = deal_obj.close_time  # type: ignore[attr-defined]
        dk = close_dt.date().isoformat()
        wk = (close_dt.date() - timedelta(days=close_dt.weekday())).isoformat()
        pnl_by_day[dk] = pnl_by_day.get(dk, 0.0) + net
        pnl_by_week[wk] = pnl_by_week.get(wk, 0.0) + net
        exits_by_reason[reason] = exits_by_reason.get(reason, 0) + 1
        trades.append(
            {
                "side": deal_obj.side.value,  # type: ignore[attr-defined]
                "volume": deal_obj.volume,  # type: ignore[attr-defined]
                "open_time": deal_obj.open_time.isoformat(),  # type: ignore[attr-defined]
                "close_time": close_dt.isoformat(),
                "open_price": round(deal_obj.open_price, 5),  # type: ignore[attr-defined]
                "close_price": round(deal_obj.close_price, 5),  # type: ignore[attr-defined]
                "profit_net": round(net, 2),
                "exit_reason": reason,
            }
        )
        if net < 0:
            consecutive_losses += 1
            if consecutive_losses >= cfg.risk_profile.max_consecutive_losses:
                cooldown_until = add_trading_days(close_dt, cfg.risk_profile.cooldown_trading_days)
        else:
            consecutive_losses = 0

        if broker.equity > peak_equity:
            peak_equity = broker.equity
        if peak_equity > 0:
            dd = ((peak_equity - broker.equity) / peak_equity) * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd

    is_h1 = cfg.strategy_preset.timeframe == "H1"
    start_ts = m15_candles[start_bar_index].timestamp if (m15_candles and 0 <= start_bar_index < len(m15_candles)) else None
    sim_bars: Sequence[Candle] = resample_h1_from_m15(m15_candles) if is_h1 else m15_candles
    bar_duration = timedelta(hours=1) if is_h1 else timedelta(minutes=15)
    sim_start_idx = (
        next((i for i, b in enumerate(sim_bars) if start_ts is not None and b.timestamp >= start_ts), len(sim_bars))
        if is_h1
        else start_bar_index
    )

    for idx, bar in enumerate(sim_bars):
        # 1. Execute any pending signal from previous CLOSED bar at THIS bar's open
        if pending_entry is not None and idx >= sim_start_idx:
            side, lots, sl_pips, tp_pips, max_bars_for_open = pending_entry
            pending_entry = None
            broker.feed_market_state([], h4_closed, now_utc=bar.timestamp, mid_price=bar.open)
            q = broker.get_quote(cfg.symbol)
            ref = q.ask if side == Side.BUY else q.bid
            sl_px = ref - sl_pips * spec.pip_size if side == Side.BUY else ref + sl_pips * spec.pip_size
            tp_px = ref + tp_pips * spec.pip_size if side == Side.BUY else ref - tp_pips * spec.pip_size
            res = broker.open_market_order(
                cfg.symbol, side, lots, sl_px, tp_px, cfg.magic_number, "BT", cfg.max_slippage_points
            )
            if res.success:
                bars_held = 0
                dk_open = bar.timestamp.date().isoformat()
                trades_by_day[dk_open] = trades_by_day.get(dk_open, 0) + 1

        # 2. Check SL/TP fills conservatively on current bar
        closed_deals = broker.process_bar_exits(bar)
        for d in closed_deals:
            _record_deal(d)

        # 3. Roll H4 strictly from closed M15 bars (no future leakage!)
        if not is_h1:
            bucket = _h4_bucket_start(bar.timestamp)
            if cur_h4_bucket is None:
                cur_h4_bucket = bucket
                cur_h4_open, cur_h4_high, cur_h4_low, cur_h4_close, cur_h4_vol = (
                    bar.open, bar.high, bar.low, bar.close, bar.volume
                )
            elif bucket != cur_h4_bucket:
                h4_closed.append(
                    Candle(cur_h4_bucket, cur_h4_open, cur_h4_high, cur_h4_low, cur_h4_close, cur_h4_vol)
                )
                cur_h4_bucket = bucket
                cur_h4_open, cur_h4_high, cur_h4_low, cur_h4_close, cur_h4_vol = (
                    bar.open, bar.high, bar.low, bar.close, bar.volume
                )
            else:
                cur_h4_high = max(cur_h4_high, bar.high)
                cur_h4_low = min(cur_h4_low, bar.low)
                cur_h4_close = bar.close
                cur_h4_vol += bar.volume

        # 4. Time-Stop check at bar close
        open_pos = broker.get_open_positions(cfg.symbol, cfg.magic_number)
        if open_pos:
            bars_held += 1
            if bars_held >= max_bars_for_open:
                broker.feed_market_state([], h4_closed, now_utc=bar.timestamp + bar_duration, mid_price=bar.close)
                for p in open_pos:
                    res = broker.close_position(p, cfg.max_slippage_points, "time_stop")
                    if res.success:
                        deal = broker.get_closed_deal(p.ticket, p.open_time)
                        if deal is not None:
                            _record_deal(deal)
            continue

        # 5. Evaluate strategy strictly after warmup & sim_start_idx
        if is_h1:
            if idx < max(sim_start_idx, MIN_H1_BARS):
                continue
        else:
            if idx < max(sim_start_idx, MIN_M15_BARS) or len(h4_closed) < MIN_H4_BARS:
                continue

        decision_time = bar.timestamp + bar_duration
        dk = decision_time.date().isoformat()
        wk = (decision_time.date() - timedelta(days=decision_time.weekday())).isoformat()
        daily_start = day_anchor_eq.setdefault(dk, broker.equity)
        weekly_start = week_anchor_eq.setdefault(wk, broker.equity)

        risk_ok, _ = check_account_risk_gates(
            cfg=cfg,
            account=broker.get_account_state(),
            trades_today=trades_by_day.get(dk, 0),
            daily_realized_pnl=pnl_by_day.get(dk, 0.0),
            daily_start_equity=daily_start,
            weekly_realized_pnl=pnl_by_week.get(wk, 0.0),
            weekly_start_equity=weekly_start,
            cooldown_until=cooldown_until,
            now_utc=decision_time,
        )
        if not risk_ok:
            continue

        if is_h1:
            h1_window = sim_bars[max(0, idx - 199) : idx + 1]
            sig = evaluate_h1_signal(
                cfg=cfg,
                h1_closed=h1_window,
                pip_size=spec.pip_size,
                spread_pips=cfg.paper_fixed_spread_pips,
                news_filter=nf,
                now_utc=decision_time,
            )
        else:
            m15_window = sim_bars[max(0, idx - 249) : idx + 1]
            h4_window = h4_closed[-200:]
            sig = evaluate_signal(
                cfg=cfg,
                m15_closed=m15_window,
                h4_closed=h4_window,
                pip_size=spec.pip_size,
                spread_pips=cfg.paper_fixed_spread_pips,
                news_filter=nf,
                now_utc=decision_time,
            )
        if not sig.allowed or sig.side is None:
            continue

        pip_val = broker.calc_pip_value_per_lot(cfg.symbol, bar.close, spec.pip_size)
        lots, _ = compute_lot_size(
            equity=broker.equity,
            risk_pct=cfg.risk_profile.risk_per_trade_pct,
            sl_pips=sig.sl_pips,
            pip_value_per_lot=pip_val,
            spec=spec,
        )
        if lots > 0:
            pending_entry = (sig.side, lots, sig.sl_pips, sig.tp_pips, sig.max_bars_held)

    # Close any open position at end of sample for clean mark-to-market accounting
    if m15_candles:
        last = m15_candles[-1]
        broker.feed_market_state([], h4_closed, now_utc=last.timestamp + timedelta(minutes=15), mid_price=last.close)
        for p in broker.get_open_positions(cfg.symbol, cfg.magic_number):
            res = broker.close_position(p, cfg.max_slippage_points, "end_of_test")
            if res.success:
                deal = broker.get_closed_deal(p.ticket, p.open_time)
                if deal is not None:
                    _record_deal(deal)

    wins = [float(t["profit_net"]) for t in trades if float(t["profit_net"]) > 0]
    losses = [float(t["profit_net"]) for t in trades if float(t["profit_net"]) <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (math.inf if gross_win > 0 else 0.0)
    total = len(trades)
    net_pnl = broker.equity - cfg.paper_initial_equity

    return BacktestReport(
        label=label,
        strategy_mode=cfg.strategy_mode.value,
        risk_profile=cfg.risk_profile.name.value,
        bars_tested=max(0, len(sim_bars) - sim_start_idx),
        initial_equity=cfg.paper_initial_equity,
        final_equity=round(broker.equity, 2),
        net_pnl=round(net_pnl, 2),
        return_pct=round((net_pnl / cfg.paper_initial_equity) * 100.0, 2),
        total_trades=total,
        wins=len(wins),
        losses=len(losses),
        win_rate_pct=round((len(wins) / total) * 100.0, 2) if total > 0 else 0.0,
        profit_factor=pf,
        max_drawdown_pct=round(max_dd_pct, 2),
        expectancy_usd=round(net_pnl / total, 2) if total > 0 else 0.0,
        avg_win_usd=round(gross_win / len(wins), 2) if wins else 0.0,
        avg_loss_usd=round(sum(losses) / len(losses), 2) if losses else 0.0,
        exits_by_reason=exits_by_reason,
        trades=trades,
    )
